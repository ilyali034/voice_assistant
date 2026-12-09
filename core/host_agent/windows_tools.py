"""Allowlisted Windows desktop tools exposed to the structured task engine.

The pack deliberately avoids arbitrary command execution. Applications and process
names are sourced from the existing assistant YAML configuration.
"""
from __future__ import annotations

import asyncio
import os
import webbrowser
from urllib.parse import quote_plus, urlparse
from typing import Any

import psutil

from ..config_manager import load_assistant_config
from ..main_engine.task_engine import TaskValidationError, ToolRegistry, ToolSpec


SEARCH_TEMPLATES = {
    "google": "https://www.google.com/search?q={query}",
    "duckduckgo": "https://duckduckgo.com/?q={query}",
    "bing": "https://www.bing.com/search?q={query}",
}


def _normalize(value: str) -> str:
    return " ".join(value.casefold().split())


def _validate_http_url(value: str) -> str:
    url = value.strip()
    if not url:
        raise TaskValidationError("URL must not be empty")
    if "://" not in url:
        url = f"https://{url}"
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        parsed.port
    except ValueError as exc:
        raise TaskValidationError("Invalid HTTP(S) URL") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(character.isspace() for character in parsed.netloc)
    ):
        raise TaskValidationError("Only public-form HTTP(S) URLs without credentials are allowed")
    return url


class WindowsToolPack:
    """Handlers for explicitly configured desktop apps, browser and processes."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        resolved = config if config is not None else load_assistant_config()
        shell = resolved.get("shell", {}) if isinstance(resolved, dict) else {}
        web = resolved.get("web", {}) if isinstance(resolved, dict) else {}
        self.apps = {
            _normalize(str(alias)): str(command).strip()
            for alias, command in (shell.get("apps", {}) or {}).items()
            if str(alias).strip() and str(command).strip()
        }
        self.processes = {
            _normalize(str(alias)): str(process_name).strip()
            for alias, process_name in (shell.get("processes", {}) or {}).items()
            if str(alias).strip() and str(process_name).strip()
        }
        self.search_engine = str(web.get("search_engine", "google")).casefold()

    async def launch_app(self, app: str) -> dict[str, str]:
        alias = _normalize(app)
        command = self.apps.get(alias)
        if command is None:
            raise TaskValidationError(f"Application is not allowlisted: {alias}")
        if os.name != "nt":
            raise TaskValidationError("Application launching is available only on Windows")
        from ..main_engine.response_engine import ActionEngine

        await asyncio.to_thread(ActionEngine._launch_configured_app, command)
        return {"application": alias, "status": "launch_requested"}

    async def open_url(self, url: str) -> dict[str, str]:
        safe_url = _validate_http_url(url)
        opened = await asyncio.to_thread(webbrowser.open_new_tab, safe_url)
        if not opened:
            raise RuntimeError("The default browser could not open the URL")
        return {"url": safe_url, "status": "opened"}

    async def search_web(self, query: str) -> dict[str, str]:
        text = query.strip()
        if not text:
            raise TaskValidationError("Search query must not be empty")
        template = SEARCH_TEMPLATES.get(self.search_engine)
        if template is None:
            raise TaskValidationError(f"Unsupported search engine: {self.search_engine}")
        url = template.format(query=quote_plus(text))
        opened = await asyncio.to_thread(webbrowser.open_new_tab, url)
        if not opened:
            raise RuntimeError("The default browser could not open the search page")
        return {"query": text, "url": url, "status": "opened"}

    def list_processes(self) -> dict[str, Any]:
        allowed = {name.casefold() for name in self.processes.values()}
        matches = []
        for process in psutil.process_iter(["pid", "name", "status"]):
            try:
                info = process.info
                name = str(info.get("name") or "")
                if name.casefold() in allowed:
                    matches.append({
                        "pid": info.get("pid"),
                        "name": name,
                        "status": info.get("status"),
                    })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if len(matches) >= 100:
                break
        return {"processes": matches, "count": len(matches)}

    def terminate_process(self, process: str) -> dict[str, Any]:
        alias = _normalize(process)
        executable = self.processes.get(alias)
        if executable is None:
            raise TaskValidationError(f"Process is not allowlisted: {alias}")
        terminated = []
        for item in psutil.process_iter(["pid", "name"]):
            try:
                info = item.info
                if str(info.get("name") or "").casefold() == executable.casefold():
                    item.terminate()
                    terminated.append(info.get("pid"))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return {
            "process": alias,
            "executable": executable,
            "termination_requested": terminated,
            "count": len(terminated),
        }


def register_windows_tools(
    registry: ToolRegistry,
    config: dict[str, Any] | None = None,
) -> WindowsToolPack:
    """Register the Windows pack and return its handler object."""
    pack = WindowsToolPack(config)
    registry.register(ToolSpec(
        name="windows.launch_app",
        description="Launch an application by its configured alias from the trusted apps.yaml allowlist. Windows only.",
        parameters={
            "type": "object",
            "properties": {"app": {"type": "string", "maxLength": 100}},
            "required": ["app"],
            "additionalProperties": False,
        },
        handler=pack.launch_app,
    ))
    registry.register(ToolSpec(
        name="windows.open_url",
        description="Open an HTTP or HTTPS website in the default browser. URL credentials and non-web schemes are rejected.",
        parameters={
            "type": "object",
            "properties": {"url": {"type": "string", "maxLength": 2048}},
            "required": ["url"],
            "additionalProperties": False,
        },
        handler=pack.open_url,
    ))
    registry.register(ToolSpec(
        name="windows.search_web",
        description="Open a web search page using the configured Google, DuckDuckGo or Bing search engine.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "maxLength": 500}},
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=pack.search_web,
    ))
    registry.register(ToolSpec(
        name="windows.list_processes",
        description="List at most 100 running processes whose executable names are present in the trusted processes.yaml allowlist.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
        handler=pack.list_processes,
    ))
    registry.register(ToolSpec(
        name="windows.terminate_process",
        description="Request termination of processes matching a configured alias from processes.yaml. Always requires explicit user approval.",
        parameters={
            "type": "object",
            "properties": {"process": {"type": "string", "maxLength": 100}},
            "required": ["process"],
            "additionalProperties": False,
        },
        handler=pack.terminate_process,
        requires_approval=True,
    ))
    return pack
