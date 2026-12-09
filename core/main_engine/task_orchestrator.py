"""Provider-neutral bridge between LLM tool calling and the authenticated Host Agent."""
from __future__ import annotations

from typing import Any

import httpx


class TaskOrchestrationError(RuntimeError):
    """Raised when planning or host-agent execution cannot be completed."""


class HostTaskOrchestrator:
    def __init__(
        self,
        host_agent_url: str,
        host_agent_token: str,
        timeout: float = 60.0,
    ) -> None:
        self.base_url = host_agent_url.rstrip("/")
        self.token = host_agent_token
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def _get_tools(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        response = await client.get(
            f"{self.base_url}/v1/tools",
            headers=self._headers(),
        )
        response.raise_for_status()
        payload = response.json()
        tools = payload.get("tools")
        if not isinstance(tools, list) or not tools:
            raise TaskOrchestrationError("Host Agent returned no available tools")
        return tools

    async def plan_and_submit(self, llm_engine: Any, request: str) -> dict[str, Any]:
        """Ask the selected LLM to plan using the registered Host Agent tools."""
        if not self.base_url or len(self.token) < 32:
            raise TaskOrchestrationError("Host Agent integration is not configured")
        if not callable(getattr(llm_engine, "handle_with_tools", None)):
            raise TaskOrchestrationError(
                "The selected LLM provider does not implement tool calling"
            )

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            try:
                available = await self._get_tools(client)
                provider_tools = []
                for item in available:
                    name = item.get("name")
                    parameters = item.get("parameters")
                    if not isinstance(name, str) or not isinstance(parameters, dict):
                        continue
                    description = str(item.get("description", ""))
                    if item.get("requires_approval"):
                        description += " This operation requires explicit user approval before execution."
                    provider_tools.append({
                        "type": "function",
                        "function": {
                            "name": name,
                            "description": description,
                            "parameters": parameters,
                        },
                    })
                if not provider_tools:
                    raise TaskOrchestrationError("Host Agent did not expose valid tool schemas")

                planned = await llm_engine.handle_with_tools(request, provider_tools)
                if not isinstance(planned, dict):
                    raise TaskOrchestrationError("LLM provider returned an invalid planning result")
                calls = planned.get("tool_calls") or []
                if not calls:
                    return {
                        "status": "no_action",
                        "response": str(planned.get("content") or "No executable action was proposed."),
                    }

                steps: list[dict[str, Any]] = []
                allowed_names = {item["function"]["name"] for item in provider_tools}
                for index, call in enumerate(calls, start=1):
                    name = call.get("name")
                    arguments = call.get("arguments", {})
                    if (
                        not isinstance(name, str)
                        or name not in allowed_names
                        or not isinstance(arguments, dict)
                    ):
                        raise TaskOrchestrationError("LLM returned an invalid or unregistered tool call")
                    steps.append({
                        "id": f"step-{index}",
                        "tool": name,
                        "arguments": arguments,
                        "reason": "Planned by the selected language model",
                    })

                submit = await client.post(
                    f"{self.base_url}/v1/tasks",
                    headers=self._headers(),
                    json={"objective": request[:1000], "steps": steps},
                )
                if submit.status_code >= 400:
                    detail = submit.text[:500]
                    raise TaskOrchestrationError(
                        f"Host Agent rejected the generated plan ({submit.status_code}): {detail}"
                    )
                task = submit.json()
                return {
                    "status": task.get("status", "unknown"),
                    "task": task,
                    "response": str(planned.get("content") or ""),
                }
            except httpx.HTTPError as exc:
                raise TaskOrchestrationError(f"Could not reach Host Agent: {exc}") from exc
            except (ValueError, KeyError, TypeError) as exc:
                raise TaskOrchestrationError(f"Invalid planning response: {exc}") from exc
            except RuntimeError as exc:
                raise TaskOrchestrationError(f"LLM planning failed: {exc}") from exc

    async def get_task(self, task_id: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            try:
                response = await client.get(
                    f"{self.base_url}/v1/tasks/{task_id}",
                    headers=self._headers(),
                )
                response.raise_for_status()
                return response.json()
            except httpx.HTTPError as exc:
                raise TaskOrchestrationError(f"Could not retrieve task: {exc}") from exc

    async def approve(self, task_id: str, step_id: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            try:
                response = await client.post(
                    f"{self.base_url}/v1/tasks/{task_id}/approve",
                    headers=self._headers(),
                    json={"step_id": step_id},
                )
                response.raise_for_status()
                return response.json()
            except httpx.HTTPError as exc:
                detail = response.text[:500] if "response" in locals() else str(exc)
                raise TaskOrchestrationError(f"Could not approve task step: {detail}") from exc
