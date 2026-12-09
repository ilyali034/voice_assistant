
import asyncio
import hmac
import json
import logging
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import psutil
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..main_engine.assistant_service import AssistantService
from .controller import AssistantController, NotReadyError, VoiceUnavailableError
from ..main_engine.task_orchestrator import HostTaskOrchestrator, TaskOrchestrationError

logger = logging.getLogger(__name__)
MAX_REQUEST_CHARS = 1800
SSE_PING_S = 15


class AssistantRequest(BaseModel):
    request: str = Field(min_length=1, max_length=MAX_REQUEST_CHARS)


class AssistantResponse(BaseModel):
    response: str


class SettingsPatch(BaseModel):
    mode: Literal["hybrid", "llm", "actions"] | None = None
    model: str | None = Field(default=None, min_length=1, max_length=100)
    lang: Literal["ru", "en"] | None = None
    wake: str | None = Field(default=None, min_length=1, max_length=40)
    tts: bool | None = None


class ListenRequest(BaseModel):
    enabled: bool


class TaskPlanRequest(BaseModel):
    request: str = Field(min_length=1, max_length=MAX_REQUEST_CHARS)


class TaskApprovalRequest(BaseModel):
    step_id: str = Field(min_length=1, max_length=64)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(
    service: AssistantService | None,
    api_key: str,
    controller: AssistantController | None = None,
    task_orchestrator: HostTaskOrchestrator | None = None,
) -> FastAPI:

    expected_api_key = api_key.strip()
    if not expected_api_key:
        raise ValueError("An API key is required to expose the assistant backend")
    if controller is None and service is None:
        raise ValueError("Pass a service or a controller")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if controller:
            asyncio.create_task(controller.load())  
        yield
        if controller:
            await controller.shutdown()

    app = FastAPI(title="Voice Assistant API", version="2.0.0", lifespan=lifespan)
    started = time.monotonic()
    psutil.cpu_percent(None)  

    def require_key(authorization: Annotated[str | None, Header()] = None) -> None:
        scheme, separator, supplied = (authorization or "").partition(" ")
        if (
            not separator
            or scheme.casefold() != "bearer"
            or not hmac.compare_digest(supplied.strip().encode(), expected_api_key.encode())
        ):
            raise HTTPException(
                status_code=401,
                detail="A valid Bearer API key is required.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    auth = [Depends(require_key)]

    def need_controller() -> AssistantController:
        if controller is None:
            raise HTTPException(status_code=404, detail="Not available in text-only mode.")
        return controller

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "ready": controller.ready if controller else True}

    @app.get("/v1/status", dependencies=auth)
    async def status() -> dict:
        ctl = need_controller()
        return ctl.snapshot()

    @app.get("/v1/stats", dependencies=auth)
    async def stats() -> dict:
        disk = shutil.disk_usage(Path.home().anchor or "/")
        ram = psutil.virtual_memory()
        gb = 1024**3
        return {
            "cpu_percent": psutil.cpu_percent(None),
            "ram_percent": ram.percent,
            "ram_used_gb": round(ram.used / gb, 1),
            "disk_used_gb": round(disk.used / gb),
            "disk_total_gb": round(disk.total / gb),
            "uptime_s": int(time.monotonic() - started),
            "requests": controller.requests if controller else 0,
        }

    @app.get("/v1/events", dependencies=auth)
    async def events(request: Request) -> StreamingResponse:
        """Server-Sent Events: status, state, ready, message, latency, listening, settings, error."""
        ctl = need_controller()
        queue = ctl.subscribe()

        async def stream():
            try:
                yield _sse("status", ctl.snapshot())
                while not await request.is_disconnected():
                    try:
                        item = await asyncio.wait_for(queue.get(), SSE_PING_S)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    if item is None:
                        return
                    yield _sse(*item)
            finally:
                ctl.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.put("/v1/settings", dependencies=auth)
    async def put_settings(patch: SettingsPatch) -> dict:
        ctl = need_controller()
        try:
            return await ctl.update_settings(patch.model_dump(exclude_none=True))
        except NotReadyError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:  # noqa: BLE001
            logger.exception("Could not apply settings")
            raise HTTPException(status_code=502, detail=str(error)[:300]) from error

    @app.post("/v1/voice/listen", dependencies=auth)
    async def voice_listen(payload: ListenRequest) -> dict:
        ctl = need_controller()
        try:
            return {"listening": await ctl.set_listening(payload.enabled)}
        except NotReadyError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except VoiceUnavailableError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/v1/history", dependencies=auth)
    async def history(limit: int = Query(50, ge=1, le=500)) -> list[dict]:
        ctl = need_controller()
        try:
            return await ctl.history(limit)
        except NotReadyError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error


    @app.post("/v1/tasks", dependencies=auth)
    async def create_task(payload: TaskPlanRequest) -> dict:
        ctl = need_controller()
        if task_orchestrator is None:
            raise HTTPException(status_code=503, detail="Host Agent integration is not configured.")
        try:
            await asyncio.sleep(0)
            ctl._require_ready()
            llm_engine = getattr(ctl.engine, "llm_engine", None)
            if llm_engine is None:
                raise HTTPException(status_code=503, detail="The active engine does not expose an Ollama model.")
            return await task_orchestrator.plan_and_submit(llm_engine, payload.request)
        except NotReadyError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except TaskOrchestrationError as error:
            logger.warning("Task orchestration failed: %s", error)
            raise HTTPException(status_code=502, detail=str(error)[:500]) from error

    @app.get("/v1/tasks/{task_id}", dependencies=auth)
    async def get_task(task_id: str) -> dict:
        if task_orchestrator is None:
            raise HTTPException(status_code=503, detail="Host Agent integration is not configured.")
        try:
            return await task_orchestrator.get_task(task_id)
        except TaskOrchestrationError as error:
            raise HTTPException(status_code=502, detail=str(error)[:500]) from error

    @app.post("/v1/tasks/{task_id}/approve", dependencies=auth)
    async def approve_task(task_id: str, payload: TaskApprovalRequest) -> dict:
        if task_orchestrator is None:
            raise HTTPException(status_code=503, detail="Host Agent integration is not configured.")
        try:
            return await task_orchestrator.approve(task_id, payload.step_id)
        except TaskOrchestrationError as error:
            raise HTTPException(status_code=409, detail=str(error)[:500]) from error

    @app.post("/v1/requests", response_model=AssistantResponse, dependencies=auth)
    async def handle_request(payload: AssistantRequest) -> AssistantResponse:
        try:
            if controller:
                response = await controller.handle_text(payload.request)
            else:
                response = await service.handle_request(payload.request)
        except NotReadyError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except Exception as error:
            logger.exception("Assistant backend failed to process a request")
            raise HTTPException(
                status_code=502,
                detail="The assistant backend failed to process the request.",
            ) from error
        return AssistantResponse(response=response)

    return app