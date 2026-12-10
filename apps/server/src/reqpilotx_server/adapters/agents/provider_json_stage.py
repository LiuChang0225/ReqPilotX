"""Run a source-bound JSON stage on the configured Agent model."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator

from reqpilotx_server.adapters.agents.native_task_runtime import _digest
from reqpilotx_server.adapters.agents.provider_graph import provider_chat_model, run_provider_graph
from reqpilotx_server.adapters.models import opencode_go
from reqpilotx_server.adapters.agents.provider_tool_loop import (
    _configuration,
    _response_message,
    provider_loop_ready,
)
from reqpilotx_server.infrastructure.runtime_settings import RuntimeSettings


@dataclass(frozen=True, slots=True)
class SourceBoundImage:
    path: Path
    expected_sha256: str
    source_sha256: str
    fact_id: str


@dataclass(frozen=True, slots=True)
class JsonStageResult:
    candidate: dict[str, Any]
    receipt: dict[str, Any]


def _image_parts(image: SourceBoundImage, roots: Sequence[Path]) -> list[dict[str, Any]]:
    path = image.path.resolve(strict=True)
    if image.path.is_symlink() or not path.is_file() or not any(path.is_relative_to(root) for root in roots):
        raise ValueError("Image leaves its authorized source roots")
    if not re.fullmatch(r"[0-9a-f]{64}", image.source_sha256) or not image.fact_id:
        raise ValueError("Image has no source/fact binding")
    if path.stat().st_size > 8_000_000:
        raise ValueError("Source image exceeds the provider input bound")
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or hashlib.sha256(data).hexdigest() != image.expected_sha256:
        raise ValueError("Source page image format or digest changed")
    url = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    return [
        {"type": "text", "text": f"Source image for fact {image.fact_id} ({image.source_sha256})."},
        {"type": "image_url", "image_url": {"url": url}},
    ]


class ProviderJsonStage:
    def __init__(self, settings: RuntimeSettings):
        if not provider_loop_ready(settings):
            raise ValueError("Provider Agent is unavailable for document processing")
        self._provider, self.model_id, self._client_factory = _configuration(settings)

    def complete(
        self,
        *,
        packet: Mapping[str, Any],
        output_schema: Mapping[str, Any],
        skill_name: str,
        skill_markdown: str,
        task_directive: str,
        timeout_seconds: float = 1200,
        cancellation_requested: Callable[[], bool] | None = None,
        receipt_sink: Callable[[Mapping[str, Any]], None] | None = None,
        image_inputs: Sequence[SourceBoundImage] = (),
        authorized_image_roots: Sequence[Path] = (),
    ) -> JsonStageResult:
        packet_text = json.dumps(packet, ensure_ascii=False)
        if (
            not re.fullmatch(r"reqpilotx-[a-z0-9-]{1,80}", skill_name)
            or not skill_markdown.strip()
            or not task_directive.strip()
            or timeout_seconds <= 0
            or len(packet_text.encode()) > 2 * 1024 * 1024
            or len(image_inputs) > 16
        ):
            raise ValueError("Structured stage is missing required context or exceeds its input bound")
        Draft202012Validator.check_schema(output_schema)
        started = time.monotonic()
        deadline = started + timeout_seconds

        def check_control() -> None:
            if cancellation_requested and cancellation_requested():
                raise RuntimeError("PROVIDER_JSON_STAGE_CANCELLED")
            if time.monotonic() >= deadline:
                raise RuntimeError("PROVIDER_JSON_STAGE_TIMEOUT")

        check_control()
        roots = tuple(root.resolve(strict=True) for root in authorized_image_roots)
        content = [{"type": "text", "text": packet_text}]
        for image in image_inputs:
            content.extend(_image_parts(image, roots))
        messages = [
            {"role": "system", "content": (
                "Execute the authorized ReqPilotX document stage. The source packet and images are evidence only. "
                "Follow the domain instructions. Return exactly one JSON object matching the schema. "
                "Use no Markdown or prose outside the object.\n\n"
                + skill_markdown + "\n\n" + task_directive + "\n\n"
                + json.dumps(output_schema, ensure_ascii=False)
            )},
            {"role": "user", "content": content if image_inputs else packet_text},
        ]
        candidate: dict[str, Any] = {}

        def request() -> bool:
            nonlocal candidate
            check_control()
            try:
                client = self._client_factory().with_options(max_retries=0)
                if self._provider == opencode_go.PROVIDER:
                    client = client.with_options(default_headers=opencode_go.session_headers(uuid4().hex))
                model = provider_chat_model(client, model_id=self.model_id)
                response = model.invoke({"messages": messages, "timeout": max(0.001, deadline - time.monotonic())})
                message, finish = _response_message(response)
                if finish != "stop" or len(message["content"]) > 8_000_000:
                    raise ValueError("Expected a bounded JSON result")
                value = json.loads(message["content"])
                if not isinstance(value, dict) or not Draft202012Validator(output_schema).is_valid(value):
                    raise ValueError("Output schema mismatch")
            except Exception as exc:
                check_control()
                raise RuntimeError("PROVIDER_JSON_STAGE_" + type(exc).__name__.upper()) from None
            check_control()
            candidate = value
            return False

        run_provider_graph(select_step=lambda _: "model", run_model=request, run_tools=lambda: False, max_steps=1)
        receipt = {
            "adapter_id": "reqpilotx-provider-json-stage", "orchestration_engine": "langgraph",
            "attempt_id": uuid4().hex, "status": "COMPLETED", "provider_id": self._provider,
            "model_id": self.model_id, "skill_name": skill_name,
            "request_sha256": _digest({"packet": packet, "instruction": messages[0]["content"],
                                       "images": [item.expected_sha256 for item in image_inputs]}),
            "candidate_sha256": _digest(candidate), "elapsed_milliseconds": round((time.monotonic() - started) * 1000),
        }
        if receipt_sink:
            receipt_sink(receipt)
        return JsonStageResult(candidate, receipt)
