"""Local host agent API for policy-controlled task execution.

Run with python -m core.host_agent.server. Bind to loopback unless Docker-to-host
connectivity is explicitly configured and protected by a firewall.
"""
from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from ..main_engine.task_engine import TaskExecutionEngine, TaskValidationError, task_to_dict
from .tools import build_workspace_registry

logger = logging.getLogger(__name__)


class TaskStepInput(BaseModel):
    id: str | None = Field(default=None, min_length=1, max_length=64)
    tool: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="", max_length=300)


class TaskInput(BaseModel):
    objective: str = Field(min_length=1, max_length=1000)
    steps: list[TaskStepInput] = Field(min_length=1, max_length=20)


class ApprovalInput(BaseModel):
    step_id: str = Field(min_length=1, max_length=64)


def create_host_app(api_token: str | None = None, workspace: str | None = None) -> FastAPI:
    token = api_token or os.environ.get("ASSISTANT_HOST_AGENT_TOKEN", "")
    if len(token) < 32:
        raise ValueError("ASSISTANT_HOST_AGENT_TOKEN must contain at least 32 characters")
    workspace_root = workspace or os.environ.get(
        "ASSISTANT_WORKSPACE", str(Path.home() / "VoiceAssistantWorkspace")
    )
    registry = build_workspace_registry(workspace_root)
    engine = TaskExecutionEngine(
        registry,
        audit_path=os.environ.get(
            "ASSISTANT_TASK_AUDIT",
            str(Path(workspace_root) / ".assistant" / "audit.jsonl"),
        ),
    )
    app = FastAPI(title="Voice Assistant Host Agent", version="0.1.0")
    app.state.task_engine = engine
    app.state.workspace = str(Path(workspace_root).expanduser().resolve())

    def authenticate(authorization: str | None = Header(default=None)) -> None:
        scheme, _, supplied = (authorization or "").partition(" ")
        if scheme.casefold() != "bearer" or not secrets.compare_digest(supplied, token):
            raise HTTPException(status_code=401, detail="A valid host-agent Bearer token is required")

    auth = [Depends(authenticate)]

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/tools", dependencies=auth)
    async def tools() -> dict[str, Any]:
        return {"workspace": app.state.workspace, "tools": registry.describe()}

    @app.post("/v1/tasks", dependencies=auth)
    async def create_task(payload: TaskInput) -> dict[str, Any]:
        try:
            task = engine.create_task(
                payload.objective,
                [step.model_dump(exclude_none=True) for step in payload.steps],
            )
            task = await engine.execute(task.id)
            return task_to_dict(task)
        except TaskValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/v1/tasks/{task_id}", dependencies=auth)
    async def get_task(task_id: str) -> dict[str, Any]:
        try:
            return task_to_dict(engine.get_task(task_id))
        except TaskValidationError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/tasks/{task_id}/approve", dependencies=auth)
    async def approve_task(task_id: str, payload: ApprovalInput) -> dict[str, Any]:
        try:
            task = await engine.approve(task_id, payload.step_id)
            return task_to_dict(task)
        except TaskValidationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    app = create_host_app()
    host = os.environ.get("ASSISTANT_HOST_AGENT_HOST", "127.0.0.1")
    port = int(os.environ.get("ASSISTANT_HOST_AGENT_PORT", "8766"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
