"""Private session records and tool contracts for document Agent tasks."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Protocol, Sequence
from uuid import uuid4

from jsonschema import Draft202012Validator

from reqpilotx_server.infrastructure.storage_lock import StorageLockError, acquire_file_lease


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            os.chmod(temporary, 0o600)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


@dataclass(frozen=True, slots=True)
class NativeLoopToolSpec:
    name: str
    description: str
    input_schema: Mapping[str, Any]

    def tool_identity(self) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", self.name):
            raise ValueError("Invalid native-loop tool name")
        if not self.description.strip():
            raise ValueError("Native-loop tools need a description")
        Draft202012Validator.check_schema(dict(self.input_schema))
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "inputSchema": dict(self.input_schema),
            "deferLoading": False,
        }


class NativeLoopToolHost(Protocol):
    def specs(self) -> Sequence[NativeLoopToolSpec]: ...

    def invoke(self, name: str, args: Mapping[str, Any]) -> Mapping[str, Any]:
        """Return success plus content_items (inputText / inputImage data URLs)."""
        ...


@dataclass(frozen=True, slots=True)
class NativeLoopResult:
    status: str
    final_message: str | None
    receipt: Mapping[str, Any]


def _tool_failure(code: str, *, argument_errors=None) -> dict[str, Any]:
    payload = {"error": code}
    if argument_errors:
        payload["argument_errors"] = argument_errors
    return {
        "success": False,
        "contentItems": [{"type": "inputText", "text": json.dumps(payload)}],
    }


@contextmanager
def _session_lock(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink():
        raise ValueError("Native-loop state cannot be a symlink")
    try:
        lease = acquire_file_lease(root / "session.lock", blocking=False)
    except StorageLockError as exc:
        raise RuntimeError("NATIVE_LOOP_SESSION_ALREADY_RUNNING") from exc
    with lease:
        yield


def native_loop_skill_paths(plugin_root: Path, *, include_pdf: bool):
    paths = {'reqpilot': plugin_root / 'skills/reqpilot/SKILL.md'}
    cap = plugin_root / 'capabilities/pdf'
    if include_pdf and (cap / 'manifest.json').is_file():
        paths['pdf'] = cap / '.agents/skills/pdf/SKILL.md'
    return paths
