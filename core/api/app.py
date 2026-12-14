import asyncio
import hmac
import json
import logging
import re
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
from ..main_engine.llm.provider_config import (
    PROVIDER_PRESETS, delete_provider_api_key, get_provider_api_key,
    list_provider_presets, list_provider_profiles, provider_connection_status,
    save_provider_api_key, save_provider_profile, delete_provider_profile,
    save_llm_routing_config,
)
from ..main_engine.llm.provider_engine import ProviderError

logger = logging.getLogger(__name__)
MAX_REQUEST_CHARS = 1800
SSE_PING_S = 15


class AssistantRequest(BaseModel):
    request: str = Field(min_length=1, max_length=MAX_REQUEST_CHARS)


class AssistantResponse(BaseModel):
    response: str


class SettingsPatch(BaseModel):
    mode: Literal["hybrid", "llm", "actions", "agent_memory"] | None = None
    model: str | None = Field(default=None, min_length=1, max_length=100)
    lang: Literal["ru", "en"] | None = None
    wake: str | None = Field(default=None, min_length=1, max_length=40)
    tts: bool | None = None
    performance_profile: Literal["balanced", "low-resource"] | None = None


class ListenRequest(BaseModel):
    enabled: bool


class TaskPlanRequest(BaseModel):
    request: str = Field(min_length=1, max_length=MAX_REQUEST_CHARS)


class TaskApprovalRequest(BaseModel):
    step_id: str = Field(min_length=1, max_length=64)


class LLMProviderPatch(BaseModel):
    provider: str = Field(min_length=1, max_length=40)
    model: str = Field(min_length=1, max_length=160)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, min_length=1, max_length=4096)
    timeout: float = Field(default=120.0, ge=5.0, le=600.0)
    profile_id: str = Field(default="default", min_length=1, max_length=40)


class LLMProfileRequest(BaseModel):
    api_key: str = Field(min_length=1, max_length=4096)
    label: str | None = Field(default=None, max_length=80)


class LLMRoutingPatch(BaseModel):
    routes: dict[str, dict[str, str]] = Field(default_factory=dict)
    fallbacks: list[dict[str, str]] = Field(default_factory=list, max_length=3)


class LLMProviderTestRequest(BaseModel):
    provider: str = Field(min_length=1, max_length=40)
    model: str = Field(min_length=1, max_length=160)
    base_url: str | None = Field(default=None, max_length=500)
    profile_id: str = Field(default="default", min_length=1, max_length=40)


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


    @app.get("/v1/llm/providers", dependencies=auth)
    async def llm_providers() -> dict:
        return {
            "providers": [
                {"id": "ollama", "label": "Ollama (local)", "base_url": "http://127.0.0.1:11434", "configured": True, "credential_source": None},
                *[
                    {**item, **provider_connection_status(item["id"])}
                    for item in list_provider_presets()
                ],
            ],
            "active": controller.settings.get("provider", "ollama") if controller else "ollama",
            "model": controller.settings.get("model") if controller else None,
        }

    @app.put("/v1/llm/provider", dependencies=auth)
    async def set_llm_provider(payload: LLMProviderPatch) -> dict:
        ctl = need_controller()
        provider = payload.provider.casefold()
        if provider not in PROVIDER_PRESETS and provider != "ollama":
            raise HTTPException(status_code=422, detail="Unsupported LLM provider")
        if provider == "custom" and not payload.base_url:
            raise HTTPException(status_code=422, detail="A base URL is required for a custom provider")
        if provider != "ollama" and payload.api_key is not None:
            try:
                if payload.profile_id == "default":
                    save_provider_api_key(provider, payload.api_key, payload.profile_id)
                else:
                    save_provider_profile(provider, payload.profile_id, payload.api_key)
            except (ValueError, RuntimeError) as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
        if provider not in {"ollama", "custom"} and not get_provider_api_key(provider, payload.profile_id):
            raise HTTPException(status_code=422, detail="Add an API key before selecting this provider")
        previous = dict(ctl.settings)
        patch = {
            "provider": provider,
            "model": payload.model,
            "base_url": payload.base_url or "",
            "timeout": payload.timeout,
            "profile_id": payload.profile_id,
        }
        try:
            result = await ctl.update_settings(patch)
            if payload.api_key is not None and (
                previous.get("provider") == provider
                and previous.get("base_url", "") == (payload.base_url or "")
            ):
                await ctl._reload()
            return {
                "status": "configured",
                "provider": provider,
                "model": result["model"],
                "base_url": result.get("base_url") or None,
                "api_key_saved": payload.api_key is not None,
                "ready": ctl.ready,
            }
        except (ValueError, RuntimeError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/v1/llm/profiles", dependencies=auth)
    async def llm_profiles() -> dict:
        return {
            "profiles": {
                provider: [{"id": "default", "label": "Default"}, *[p for p in list_provider_profiles(provider) if p["id"] != "default"]]
                for provider in PROVIDER_PRESETS
            }
        }

    @app.put("/v1/llm/profiles/{provider}/{profile_id}", dependencies=auth)
    async def put_llm_profile(provider: str, profile_id: str, payload: LLMProfileRequest) -> dict:
        provider = provider.casefold()
        if provider not in PROVIDER_PRESETS:
            raise HTTPException(status_code=404, detail="Unknown provider")
        try:
            save_provider_profile(provider, profile_id, payload.api_key, payload.label)
        except (ValueError, RuntimeError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"provider": provider, "profile_id": profile_id, "saved": True}

    @app.delete("/v1/llm/profiles/{provider}/{profile_id}", dependencies=auth)
    async def remove_llm_profile(provider: str, profile_id: str) -> dict:
        provider = provider.casefold()
        if provider not in PROVIDER_PRESETS:
            raise HTTPException(status_code=404, detail="Unknown provider")
        try:
            delete_provider_profile(provider, profile_id)
        except (ValueError, RuntimeError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"provider": provider, "profile_id": profile_id, "deleted": True}

    @app.put("/v1/llm/routing", dependencies=auth)
    async def put_llm_routing(payload: LLMRoutingPatch) -> dict:
        ctl = need_controller()
        valid_roles = {"chat", "code", "planner"}
        def validate_config(item: dict, allow_role: bool = False) -> dict:
            allowed = {"provider", "model", "base_url", "profile_id"}
            if allow_role:
                allowed.add("role")
            if set(item) - allowed:
                raise HTTPException(status_code=422, detail="Unknown LLM routing fields")
            provider = str(item.get("provider", "")).casefold()
            model = str(item.get("model", "")).strip()
            if provider not in {"ollama", *PROVIDER_PRESETS.keys()} or not model or len(model) > 160:
                raise HTTPException(status_code=422, detail="Each route requires a supported provider and model (max 160 chars)")
            profile_id = str(item.get("profile_id", "default"))
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}", profile_id):
                raise HTTPException(status_code=422, detail="Profile ID must contain 1-40 letters, digits, '_' or '-'")
            if provider not in {"ollama", "custom"}:
                try:
                    configured_key = get_provider_api_key(provider, profile_id)
                except ValueError as error:
                    raise HTTPException(status_code=422, detail=str(error)) from error
                if not configured_key:
                    raise HTTPException(status_code=422, detail=f"No API key configured for {provider}/{profile_id}")
            normalized = {"provider": provider, "model": model}
            for key in ("base_url", "profile_id", "role"):
                if key in item:
                    normalized[key] = str(item[key]).strip()
            return normalized
        routes = {}
        for role, config in payload.routes.items():
            if role not in valid_roles:
                raise HTTPException(status_code=422, detail=f"Unknown LLM role: {role}")
            routes[role] = validate_config(config)
        fallbacks = [validate_config(item, allow_role=True) for item in payload.fallbacks]
        if any(item.get("role") not in (None, *valid_roles) for item in fallbacks):
            raise HTTPException(status_code=422, detail="Fallback role must be chat, code, or planner")
        try:
            await ctl.update_settings({"llm_routes": routes, "llm_fallbacks": fallbacks})
            save_llm_routing_config(routes, fallbacks)
        except (NotReadyError, ValueError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return {"routes": routes, "fallbacks": fallbacks, "ready": ctl.ready}

    @app.post("/v1/llm/test", dependencies=auth)
    async def test_llm_provider(payload: LLMProviderTestRequest) -> dict:
        ctl = need_controller()
        provider = payload.provider.casefold()
        if provider not in PROVIDER_PRESETS and provider != "ollama":
            raise HTTPException(status_code=422, detail="Unsupported LLM provider")
        try:
            from ..main_engine.llm.provider_config import build_response_engine
            engine = build_response_engine({
                **ctl.settings,
                "provider": provider,
                "model": payload.model,
                "base_url": payload.base_url or "",
                "profile_id": payload.profile_id,
            })
            answer = await engine.handle("Reply with OK.", web_search=False)
            return {"ok": bool(answer.strip()), "provider": provider, "model": payload.model}
        except (ValueError, RuntimeError, ProviderError) as error:
            raise HTTPException(status_code=502, detail=str(error)[:300]) from error

    @app.delete("/v1/llm/provider/{provider}/key", dependencies=auth)
    async def remove_llm_provider_key(provider: str) -> dict:
        provider = provider.casefold()
        if provider not in PROVIDER_PRESETS:
            raise HTTPException(status_code=404, detail="Unknown provider")
        try:
            delete_provider_api_key(provider)
            ctl = controller
            if ctl is not None and ctl.settings.get("provider") == provider:
                await ctl.update_settings({"provider": "ollama", "base_url": ""})
        except (RuntimeError, ValueError) as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return {"provider": provider, "keyring_key_removed": True}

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