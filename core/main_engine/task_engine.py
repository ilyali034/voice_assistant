"""Policy-driven execution engine for structured assistant tasks."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)


class TaskValidationError(ValueError):
    """Raised when a plan or tool arguments violate the execution contract."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]
    requires_approval: bool = False


@dataclass
class TaskStep:
    id: str
    tool: str
    arguments: dict[str, Any]
    reason: str = ""
    status: str = "pending"
    result: Any = None
    error: str | None = None


@dataclass
class Task:
    id: str
    objective: str
    steps: list[TaskStep]
    status: str = "pending"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


class ToolRegistry:
    """Registry with a deliberately small JSON-schema validation subset."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if not spec.name or spec.name in self._tools:
            raise TaskValidationError(f"Tool name is empty or already registered: {spec.name!r}")
        if not isinstance(spec.parameters, dict) or spec.parameters.get("type") != "object":
            raise TaskValidationError("Tool parameters must use an object schema")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise TaskValidationError(f"Unknown tool: {name}") from exc

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": item.name, "description": item.description,
             "parameters": item.parameters, "requires_approval": item.requires_approval}
            for item in self._tools.values()
        ]

    def validate(self, name: str, arguments: dict[str, Any]) -> ToolSpec:
        spec = self.get(name)
        if not isinstance(arguments, dict):
            raise TaskValidationError("Tool arguments must be a JSON object")
        schema = spec.parameters
        properties = schema.get("properties", {})
        missing = set(schema.get("required", [])) - set(arguments)
        unknown = set(arguments) - set(properties)
        if missing:
            raise TaskValidationError(f"Missing argument(s): {', '.join(sorted(missing))}")
        if schema.get("additionalProperties", False) is False and unknown:
            raise TaskValidationError(f"Unexpected argument(s): {', '.join(sorted(unknown))}")
        validators = {
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
            "array": lambda v: isinstance(v, list),
            "object": lambda v: isinstance(v, dict),
        }
        for key, value in arguments.items():
            rule = properties[key]
            expected = rule.get("type")
            if expected in validators and not validators[expected](value):
                raise TaskValidationError(f"Argument {key!r} must be {expected}")
            maximum = rule.get("maxLength")
            if maximum is not None and isinstance(value, str) and len(value) > maximum:
                raise TaskValidationError(f"Argument {key!r} exceeds {maximum} characters")
        return spec


class TaskExecutionEngine:
    """Execute ordered plans, pausing at steps that require user approval."""

    def __init__(
        self,
        registry: ToolRegistry,
        audit_path: str | Path | None = None,
        persistence_path: str | Path | None = None,
    ) -> None:
        self.registry = registry
        self.audit_path = Path(audit_path).expanduser() if audit_path else None
        self.persistence_path = (
            Path(persistence_path).expanduser()
            if persistence_path
            else (self.audit_path.parent / "tasks.sqlite3" if self.audit_path else None)
        )
        self.tasks: dict[str, Task] = {}
        self._approved: set[tuple[str, str]] = set()
        self._locks: dict[str, asyncio.Lock] = {}
        self._restore()

    def create_task(self, objective: str, steps: list[dict[str, Any]]) -> Task:
        objective = objective.strip()
        if not objective or len(objective) > 1000:
            raise TaskValidationError("Task objective must contain 1–1000 characters")
        if not steps or len(steps) > 20:
            raise TaskValidationError("A task must contain between 1 and 20 steps")
        parsed: list[TaskStep] = []
        seen: set[str] = set()
        for index, raw in enumerate(steps, start=1):
            if not isinstance(raw, dict):
                raise TaskValidationError(f"Step {index} must be an object")
            step_id = str(raw.get("id") or f"step-{index}").strip()
            tool = raw.get("tool")
            arguments = raw.get("arguments", {})
            if not step_id or len(step_id) > 64 or step_id in seen:
                raise TaskValidationError(f"Invalid or duplicate step id: {step_id!r}")
            if not isinstance(tool, str) or not isinstance(arguments, dict):
                raise TaskValidationError(f"Step {step_id} requires a tool and object arguments")
            self.registry.validate(tool, arguments)
            seen.add(step_id)
            parsed.append(TaskStep(step_id, tool, dict(arguments), str(raw.get("reason", ""))[:300]))
        task = Task(uuid.uuid4().hex, objective, parsed)
        self.tasks[task.id] = task
        self._locks[task.id] = asyncio.Lock()
        self._persist(task)
        self._audit("task_created", task_id=task.id, objective=objective, steps=len(parsed))
        return task

    async def execute(self, task_id: str) -> Task:
        task = self._get_task(task_id)
        async with self._locks[task_id]:
            if task.status in {"completed", "failed", "cancelled"}:
                return task
            task.status = "running"
            self._persist(task)
            for step in task.steps:
                if step.status == "completed":
                    continue
                spec = self.registry.validate(step.tool, step.arguments)
                if spec.requires_approval and (task.id, step.id) not in self._approved:
                    step.status = "awaiting_approval"
                    task.status = "awaiting_approval"
                    task.updated_at = time.time()
                    self._persist(task)
                    self._audit("approval_required", task_id=task.id, step_id=step.id, tool=step.tool)
                    return task
                step.status = "running"
                task.updated_at = time.time()
                self._persist(task)
                self._audit("tool_started", task_id=task.id, step_id=step.id, tool=step.tool)
                try:
                    result = spec.handler(**step.arguments)
                    if inspect.isawaitable(result):
                        result = await result
                    step.result = result
                    step.status = "completed"
                    task.updated_at = time.time()
                    self._persist(task)
                    self._audit("tool_completed", task_id=task.id, step_id=step.id)
                except Exception as exc:
                    logger.exception("Task tool failed: %s", step.tool)
                    step.status = "failed"
                    step.error = str(exc)[:500]
                    task.status = "failed"
                    task.updated_at = time.time()
                    self._persist(task)
                    self._audit("tool_failed", task_id=task.id, step_id=step.id, error=step.error)
                    break
            else:
                task.status = "completed"
            task.updated_at = time.time()
            self._persist(task)
            return task

    async def approve(self, task_id: str, step_id: str) -> Task:
        task = self._get_task(task_id)
        step = next((item for item in task.steps if item.id == step_id), None)
        if step is None or step.status != "awaiting_approval":
            raise TaskValidationError("This task step is not waiting for approval")
        if not self.registry.get(step.tool).requires_approval:
            raise TaskValidationError("This step does not require approval")
        self._approved.add((task_id, step_id))
        self._persist(task)
        self._audit("approval_granted", task_id=task_id, step_id=step_id, tool=step.tool)
        return await self.execute(task_id)

    def get_task(self, task_id: str) -> Task:
        return self._get_task(task_id)

    def _get_task(self, task_id: str) -> Task:
        try:
            return self.tasks[task_id]
        except KeyError as exc:
            raise TaskValidationError("Task not found") from exc

    def _restore(self) -> None:
        """Restore task snapshots without replaying work interrupted by a crash."""
        if self.persistence_path is None or not self.persistence_path.exists():
            return
        with sqlite3.connect(self.persistence_path) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            rows = connection.execute("SELECT task_id, payload FROM tasks").fetchall()

        for task_id, payload in rows:
            try:
                raw = json.loads(payload)
                steps = [TaskStep(**step) for step in raw["steps"]]
                task = Task(
                    id=raw["id"],
                    objective=raw["objective"],
                    steps=steps,
                    status=raw["status"],
                    created_at=raw["created_at"],
                    updated_at=raw["updated_at"],
                )
                interrupted = False
                for step in task.steps:
                    if step.status == "running":
                        step.status = "failed"
                        step.error = "Execution interrupted by process restart; result is unknown."
                        interrupted = True
                if task.status == "running" or interrupted:
                    task.status = "failed"
                    task.updated_at = time.time()
                self.tasks[task.id] = task
                self._locks[task.id] = asyncio.Lock()
                for step_id in raw.get("approved_steps", []):
                    if any(step.id == step_id for step in task.steps):
                        self._approved.add((task.id, step_id))
                if interrupted:
                    self._persist(task)
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                logger.exception("Skipping invalid persisted task record %s", task_id)

    def _persist(self, task: Task) -> None:
        """Persist task state and approvals in a small local SQLite database."""
        if self.persistence_path is None:
            return
        self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
        payload = task_to_dict(task)
        payload["approved_steps"] = [
            step_id for approved_task, step_id in self._approved if approved_task == task.id
        ]
        serialized = json.dumps(payload, ensure_ascii=False, default=str)
        with sqlite3.connect(self.persistence_path, timeout=10) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO tasks(task_id, payload) VALUES(?, ?) "
                "ON CONFLICT(task_id) DO UPDATE SET payload=excluded.payload",
                (task.id, serialized),
            )
        # Keep the in-memory approval cache synchronized with durable state.
        for step_id in payload["approved_steps"]:
            self._approved.add((task.id, step_id))

    def _audit(self, event: str, **fields: Any) -> None:
        record = {"timestamp": time.time(), "event": event, **fields}
        logger.info("task_audit %s", json.dumps(record, ensure_ascii=False, default=str))
        if self.audit_path is not None:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def task_to_dict(task: Task) -> dict[str, Any]:
    """Return a JSON-serializable snapshot."""
    return asdict(task)
