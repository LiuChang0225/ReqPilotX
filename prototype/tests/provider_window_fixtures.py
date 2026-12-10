"""Invented input and deterministic candidates for windowed Agent tests."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace

from tests.synthetic_pdf_fixture import build_synthetic_pdf
from tests.test_source_requirement_baseline import _fragment, _node, _public_reference, _table_preview
from reqpilotx_server.adapters.agents.provider_window_executors import ProviderSourceItemTextExecutor
from reqpilotx_server.adapters.agents.stage_result import CanonicalStageTransportResult, canonical_sha256
from app.application.agent_workflow.extraction_runtime import AgentExtractionStage
from app.application.agent_workflow.source_requirement_baseline import (
    compile_document_map_artifact, build_source_requirement_scope_request, build_source_item_text_scope_request,
)
from app.ports.source_item_text_executor import SourceItemTextTaskV1


def _source_bound_windowed_fixture(source_sha256: str):  # type: ignore[no-untyped-def]
    public_reference = _public_reference()
    public_reference["source_sha256"] = source_sha256
    public_reference["logical_tables"][0]["fragments"][0]["row_range"] = [0, 7]
    document_map = compile_document_map_artifact(public_reference)
    preview = _table_preview(
        scope_id="lt-bom",
        title="产品信息",
        fragments=(
            _fragment(
                "bom-fragment",
                "T0001",
                page=2,
                rows=(
                    ("编号", "项目"),
                    ("1", "记录一"),
                    ("2", "记录二"),
                    ("3", "记录三"),
                    ("4", "记录四"),
                    ("5", "记录五"),
                    ("6", "记录六"),
                ),
            ),
        ),
    )
    preview["source_sha256"] = source_sha256
    request = build_source_requirement_scope_request(document_map, preview)
    return document_map, request


def _windowed_fixture():  # type: ignore[no-untyped-def]
    public_reference = _public_reference()
    public_reference["logical_tables"][0]["fragments"][0]["row_range"] = [0, 7]
    document_map = compile_document_map_artifact(public_reference)
    request = build_source_requirement_scope_request(
        document_map,
        _table_preview(
            scope_id="lt-bom",
            title="产品信息",
            fragments=(
                _fragment(
                    "bom-fragment",
                    "T0001",
                    page=2,
                    rows=(
                        ("编号", "项目"),
                        ("1", "记录一"),
                        ("2", "记录二"),
                        ("3", "记录三"),
                        ("4", "记录四"),
                        ("5", "记录五"),
                        ("6", "记录六"),
                    ),
                ),
            ),
        ),
    )
    return document_map, request


def _boundary_candidate() -> dict[str, object]:
    return {
        "schema_version": "source-requirement-boundary-agent-candidate/v1",
        "records": [
            {
                "label": f"{index} 记录{index}",
                "source_form": "TABLE_RECORD",
                "row_groups": [
                    {
                        "fragment_id": "bom-fragment",
                        "row_start": index,
                        "row_count": 1,
                    }
                ],
                "shared_source_content_ids": [],
            }
            for index in range(1, 7)
        ],
        "context_row_groups": [
            {
                "role": "HEADER",
                "row_group": {
                    "fragment_id": "bom-fragment",
                    "row_start": 0,
                    "row_count": 1,
                },
                "reason_codes": ["shared_table_header"],
            }
        ],
        "diagnostic_codes": [],
    }


def _classification_candidate(record_keys: list[str]) -> dict[str, object]:
    return {
        "schema_version": ("source-requirement-classification-window-candidate/v1"),
        "decisions": [
            {
                "record_key": key,
                "requirementness": "REQUIREMENT",
                "requirement_kinds": ["QUALITY", "CONSTRAINT"],
                "non_requirement_role": None,
                "confidence": 0.95,
                "decision_summary": "来源记录规定必须执行的事项。",
                "reason_codes": [
                    "product_characteristic",
                    "normative_source_record",
                ],
            }
            for key in record_keys
        ],
        "diagnostic_codes": [],
    }


class _WindowedTextTransportFactory:
    def __init__(
        self,
        *,
        always_invalid_boundary_scope: str = "",
        always_invalid_window: str = "",
        missing_key_once_window: str = "",
    ) -> None:
        self.always_invalid_boundary_scope = always_invalid_boundary_scope
        self.always_invalid_window = always_invalid_window
        self.missing_key_once_window = missing_key_once_window
        self.boundary_call_counts: dict[str, int] = {}
        self.classification_call_counts: dict[str, int] = {}
        self.invocations = []
        self.revision_guidance_payloads: list[dict[str, object]] = []
        self.active_classification_calls = 0
        self.peak_classification_calls = 0
        self._lock = threading.Lock()

    @property
    def total_calls(self) -> int:
        return sum(self.boundary_call_counts.values()) + sum(
            self.classification_call_counts.values()
        )

    def __call__(self, _timeout, _cancelled):  # type: ignore[no-untyped-def]
        return _WindowedTextTransport(self)


class _WindowedTextTransport:
    def __init__(self, owner: _WindowedTextTransportFactory) -> None:
        self._owner = owner

    def invoke(self, invocation):  # type: ignore[no-untyped-def]
        files = dict(invocation.files)
        phase = files["phase-input.json"]
        scope = files["scope.full.json"]
        if "revision-guidance.json" in files:
            with self._owner._lock:
                self._owner.revision_guidance_payloads.append(files["revision-guidance.json"])
        mode = invocation.runner_output_execution_mode
        with self._owner._lock:
            self._owner.invocations.append(invocation)
        if mode == "SOURCE_ITEM_TEXT_BOUNDARY_PLAN":
            scope_id = str(phase["scope_id"])
            with self._owner._lock:
                self._owner.boundary_call_counts[scope_id] = (
                    self._owner.boundary_call_counts.get(scope_id, 0) + 1
                )
            payload = _boundary_payload(scope)
            if scope_id == self._owner.always_invalid_boundary_scope:
                payload["records"] = []
                payload["structure_only_spans"] = []
        elif mode == "SOURCE_ITEM_TEXT_CLASSIFICATION_WINDOW":
            window_input = phase["classification_window"]
            window_id = str(window_input["window"]["window_id"])
            with self._owner._lock:
                self._owner.classification_call_counts[window_id] = (
                    self._owner.classification_call_counts.get(window_id, 0) + 1
                )
                call_number = self._owner.classification_call_counts[window_id]
                self._owner.active_classification_calls += 1
                self._owner.peak_classification_calls = max(
                    self._owner.peak_classification_calls,
                    self._owner.active_classification_calls,
                )
            try:
                # Session preparation is intentionally serialized so that one
                # Evidence Workspace is materialized. Keep the first transport
                # turn open long enough for the sibling to enter the bounded pool.
                time.sleep(0.25)
                record_keys = [
                    str(item["record_key"])
                    for item in window_input["records"]
                ]
                if (
                    window_id == self._owner.always_invalid_window
                    or (
                        window_id == self._owner.missing_key_once_window
                        and call_number == 1
                    )
                ):
                    record_keys = record_keys[:-1]
                payload = _classification_payload(record_keys)
            finally:
                with self._owner._lock:
                    self._owner.active_classification_calls -= 1
        else:
            raise AssertionError(f"unexpected execution mode: {mode}")
        return CanonicalStageTransportResult(
            stage=AgentExtractionStage.PARENT_PROVISION_RECOGNITION,
            structured_output=payload,
            output_schema_sha256=invocation.turn_output_schema_sha256,
            response_sha256=canonical_sha256(payload),
            tool_receipt_sha256="3" * 64,
            runtime_thread_id="thread-1",
            runtime_turn_id="turn-1",
            tool_activity_summary={
                "event_counts": {"turn.completed": 1},
                "dynamic_tools": {"tool_call_counts": {}},
            },
        )


class _Scenario:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.state = root / "runtime"
        self.state.mkdir()
        corpus = root / "corpus"
        corpus.mkdir()
        self.source = corpus / "source.pdf"
        build_synthetic_pdf(self.source)
        self.source_sha256 = hashlib.sha256(self.source.read_bytes()).hexdigest()
        reference = _text_reference(self.source_sha256)
        self.document_map = compile_document_map_artifact(reference)
        self.requests = tuple(
            build_source_item_text_scope_request(
                self.document_map,
                node_id=f"clause-{index + 1}",
            )
            for index in range(2)
        )
        self.task = SourceItemTextTaskV1(
            project_id="project-1",
            document_id="document-1",
            source_path=self.source,
            document_map=self.document_map.model_dump(mode="json"),
            scope_requests=tuple(
                item.model_dump(mode="json") for item in self.requests
            ),
            timeout_seconds=1200,
            max_concurrency=2,
        )

    def executor(self, transport: _WindowedTextTransportFactory) -> ProviderSourceItemTextExecutor:
        class Executor(ProviderSourceItemTextExecutor):
            def _invoke_phase(self, *, execution_mode, files, **_kwargs):
                return transport(0, lambda: False).invoke(SimpleNamespace(
                    runner_output_execution_mode=execution_mode,
                    turn_output_schema_sha256="1" * 64,
                    files=files,
                ))

        return Executor(
            provider="azure", model_id="synthetic", client_factory=lambda: None,
            kit_root=Path(__file__).resolve().parents[2] / "agent-kit",
            customer_data_enabled=True,
        )


@contextmanager
def _scenario():  # type: ignore[no-untyped-def]
    with tempfile.TemporaryDirectory() as raw:
        yield _Scenario(Path(raw))


def _text_reference(source_sha256: str, *, suffix: str = "") -> dict[str, object]:
    reference = _public_reference()
    reference["source_sha256"] = source_sha256
    tree = reference["document_tree"]
    assert isinstance(tree, dict)
    nodes = tree["nodes"]
    assert isinstance(nodes, list)
    for scope_index in range(2):
        node_id = f"clause-{scope_index + 1}{('-' + suffix) if suffix else ''}"
        source_content = []
        for record_index in range(2):
            content_id = f"content-{scope_index + 1}-{record_index + 1}{('-' + suffix) if suffix else ''}"
            text = (
                f"供应商应提交第{scope_index + 1}-{record_index + 1}份验证报告。"
            )
            source_content.append(
                {
                    "content_id": content_id,
                    "page": scope_index + 1,
                    "bbox": [
                        0.0,
                        float(record_index * 30),
                        200.0,
                        float(record_index * 30 + 20),
                    ],
                    "source_bounds": [0.0, 0.0, 595.0, 842.0],
                    "source_handles": [f"source-{content_id}"],
                    "text": text,
                    "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    "precision": "EXACT_NATIVE_SPAN_RANGE",
                    "is_title": False,
                }
            )
        nodes.append(
            _node(
                node_id,
                "root",
                len(nodes),
                f"验证范围 {scope_index + 1}{suffix}",
                f"2.{scope_index + 1}",
                (scope_index + 1,),
                (),
                source_content=tuple(source_content),
            )
        )
    return reference


def _boundary_payload(scope: dict[str, object]) -> dict[str, object]:
    records = []
    for index, content in enumerate(scope["source_content"]):
        assert isinstance(content, dict)
        text = str(content["text"])
        records.append(
            {
                "label": f"{scope['node_label']} {scope['node_title']} · {index + 1}",
                "source_form": "NUMBERED_CLAUSE",
                "text_spans": [
                    {
                        "content_id": content["content_id"],
                        "start_offset": 0,
                        "end_offset": len(text),
                    }
                ],
                "shared_source_content_ids": [],
            }
        )
    return {
        "schema_version": "source-item-text-boundary-agent-candidate/v1",
        "scope_id": scope["scope_id"],
        "records": records,
        "structure_only_spans": [],
    }


def _classification_payload(record_keys: list[str]) -> dict[str, object]:
    return {
        "schema_version": "source-item-text-classification-window-candidate/v1",
        "decisions": [
            {
                "record_key": record_key,
                "requirementness": "REQUIREMENT",
                "requirement_kinds": ["CONSTRAINT"],
                "non_requirement_role": None,
                "confidence": 0.98,
                "decision_summary": "完整条款规定供应商提交验证报告。",
                "reason_codes": ["supplier_deliverable_constraint"],
            }
            for record_key in record_keys
        ],
        "diagnostic_codes": [],
    }
