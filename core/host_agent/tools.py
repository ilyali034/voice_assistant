"""Restricted host-side tools. All file access stays inside one workspace root."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from ..main_engine.task_engine import ToolRegistry, ToolSpec, TaskValidationError
from .windows_tools import register_windows_tools

MAX_READ_BYTES = 1_000_000
MAX_WRITE_CHARS = 500_000


class Workspace:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def resolve(self, relative_path: str) -> Path:
        candidate = Path(relative_path)
        if candidate.is_absolute():
            raise TaskValidationError("Absolute paths are not allowed")
        unresolved = self.root / candidate
        current = self.root
        for part in candidate.parts:
            if part in {"", "."}:
                continue
            if part == "..":
                current = current.parent
                continue
            current = current / part
            if current.is_symlink():
                raise TaskValidationError("Symbolic links are not allowed in workspace paths")
        resolved = unresolved.resolve()
        if not resolved.is_relative_to(self.root):
            raise TaskValidationError("Path escapes the configured workspace")
        return resolved

    def list_files(self, path: str = ".") -> dict[str, Any]:
        directory = self.resolve(path)
        if not directory.is_dir():
            raise TaskValidationError("Requested path is not a directory")
        entries = []
        for item in sorted(directory.iterdir(), key=lambda p: p.name.casefold())[:200]:
            entries.append({
                "name": item.name,
                "type": "directory" if item.is_dir() else "file",
                "size": item.stat().st_size if item.is_file() else None,
            })
        return {"path": str(directory.relative_to(self.root)), "entries": entries}

    def read_file(self, path: str) -> dict[str, str]:
        target = self.resolve(path)
        if not target.is_file():
            raise TaskValidationError("File does not exist")
        if target.stat().st_size > MAX_READ_BYTES:
            raise TaskValidationError(f"File exceeds the {MAX_READ_BYTES}-byte read limit")
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise TaskValidationError("Only UTF-8 text files can be read") from exc
        return {"path": str(target.relative_to(self.root)), "content": content}

    def write_file(self, path: str, content: str, overwrite: bool = False) -> dict[str, Any]:
        target = self.resolve(path)
        if len(content) > MAX_WRITE_CHARS:
            raise TaskValidationError(f"Content exceeds the {MAX_WRITE_CHARS}-character write limit")
        if target.exists() and not overwrite:
            raise TaskValidationError("File already exists; set overwrite=true to replace it")
        if not target.parent.is_dir():
            raise TaskValidationError("Parent directory does not exist; create it first")
        if target.exists() and not target.is_file():
            raise TaskValidationError("Target is not a regular file")
        temporary_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary_path = stream.name
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            # Re-check immediately before replacement to reduce symlink/TOCTOU exposure.
            self.resolve(path)
            if target.exists() and not overwrite:
                raise TaskValidationError("File already exists; set overwrite=true to replace it")
            os.replace(temporary_path, target)
            temporary_path = None
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)
        return {"path": str(target.relative_to(self.root)), "bytes_written": target.stat().st_size}

    def create_directory(self, path: str) -> dict[str, str]:
        target = self.resolve(path)
        target.mkdir(parents=True, exist_ok=True)
        return {"path": str(target.relative_to(self.root))}


def build_workspace_registry(root: str | Path) -> ToolRegistry:
    workspace = Workspace(root)
    registry = ToolRegistry()
    registry.register(ToolSpec(
        name="workspace.list_files",
        description="List files and directories inside the assistant workspace.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string", "maxLength": 500}},
            "required": [],
            "additionalProperties": False,
        },
        handler=workspace.list_files,
    ))
    registry.register(ToolSpec(
        name="workspace.read_file",
        description="Read a UTF-8 text file inside the assistant workspace (maximum 1 MB).",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string", "maxLength": 500}},
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=workspace.read_file,
    ))
    registry.register(ToolSpec(
        name="workspace.create_directory",
        description="Create a directory inside the assistant workspace.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string", "maxLength": 500}},
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=workspace.create_directory,
    ))
    registry.register(ToolSpec(
        name="workspace.write_file",
        description="Create or replace a UTF-8 text file inside the workspace.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "maxLength": 500},
                "content": {"type": "string", "maxLength": MAX_WRITE_CHARS},
                "overwrite": {"type": "boolean"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        handler=workspace.write_file,
        requires_approval=True,
    ))
    register_windows_tools(registry)
    return registry
