from __future__ import annotations

from typing import Literal
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
)
from reqpilotx_server.application.agent_workflow.source_requirement_baseline import (
    DocumentMapArtifactV1,
    SourceRequirementRowGroupV1,
    SourceRequirementScopeRequestV1,
    canonical_json_sha256,
)


NATIVE_SOURCE_REQUIREMENT_REFERENCE_RUNNER_VERSION = "1.10.0"


NATIVE_SOURCE_REQUIREMENT_RUN_RECEIPT_SCHEMA_VERSION = (
    "native-source-requirement-run-receipt/v1"
)


class _StrictFrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class NativeSourceRequirementRunReceiptV1(_StrictFrozenModel):
    schema_version: str = NATIVE_SOURCE_REQUIREMENT_RUN_RECEIPT_SCHEMA_VERSION
    runner_version: str = NATIVE_SOURCE_REQUIREMENT_REFERENCE_RUNNER_VERSION
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_map_artifact_id: str = Field(pattern=r"^document-map-[0-9a-f]{32}$")
    document_map_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    logical_table_scope_id: str = Field(min_length=1, max_length=200)
    model_id: str = Field(min_length=1, max_length=160)
    reasoning_effort: str = Field(min_length=1, max_length=40)
    codex_version: str = Field(min_length=1, max_length=160)
    kit_version: str = Field(default="UNBOUND_LEGACY", min_length=1, max_length=80)
    kit_bundle_sha256: str = Field(default="0" * 64, pattern=r"^[0-9a-f]{64}$")
    visual_source_sha256: str = Field(default="", pattern=r"^$|^[0-9a-f]{64}$")
    visual_page_numbers: tuple[StrictInt, ...] = Field(default=())
    elapsed_milliseconds: StrictInt = Field(ge=0)
    event_counts: tuple[str, ...]
    tool_names: tuple[str, ...]
    record_count: StrictInt = Field(ge=1)
    context_row_group_count: StrictInt = Field(ge=0)
    normalized_machine_key_count: StrictInt = Field(default=0, ge=0)
    host_assigned_machine_key_count: StrictInt = Field(default=0, ge=0)
    execution_profile: Literal[
        "legacy-full-context", "compact-adaptive"
    ] = "legacy-full-context"
    requested_reasoning_effort: str = Field(default="high", min_length=1, max_length=40)
    attempt_reasoning_efforts: tuple[str, ...] = ()
    attempt_count: StrictInt = Field(default=1, ge=1)
    evidence_context_bytes: StrictInt = Field(default=0, ge=0)
    output_schema_bytes: StrictInt = Field(default=0, ge=0)
    raw_candidate_bytes: StrictInt = Field(default=0, ge=0)
    evidence_delivery: Literal["FILES", "INLINE_AND_FILES"] = "FILES"
    initial_prompt_bytes: StrictInt = Field(default=0, ge=0)
    on_demand_evidence_resources: tuple[str, ...] = ()
    reasoning_selection: Literal[
        "REQUESTED", "COMPACT_LOW_RISK_MEDIUM", "COMPACT_RISK_PRESERVED"
    ] = "REQUESTED"
    reasoning_risk_signals: tuple[str, ...] = ()
    execution_strategy: Literal["SINGLE_TURN", "BOUNDARY_WINDOWS"] = (
        "SINGLE_TURN"
    )
    boundary_plan_sha256: str = Field(default="", pattern=r"^$|^[0-9a-f]{64}$")
    boundary_identity_sha256: str = Field(
        default="", pattern=r"^$|^[0-9a-f]{64}$"
    )
    boundary_elapsed_milliseconds: StrictInt = Field(default=0, ge=0)
    classification_window_count: StrictInt = Field(default=0, ge=0)
    classification_attempt_count: StrictInt = Field(default=0, ge=0)
    classification_elapsed_milliseconds: StrictInt = Field(default=0, ge=0)
    candidate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    is_human_gold: bool = False
    is_serving_activation_gate: bool = False

    @field_validator(
        "event_counts",
        "tool_names",
        "on_demand_evidence_resources",
        "reasoning_risk_signals",
    )
    @classmethod
    def validate_sorted_values(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if value != tuple(sorted(set(value))):
            raise ValueError("native source-requirement receipt values must be sorted")
        return value

    @field_validator("visual_page_numbers")
    @classmethod
    def validate_visual_pages(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if value != tuple(sorted(set(value))) or any(page < 1 for page in value):
            raise ValueError("native source-requirement visual pages must be sorted")
        return value


def _compact_document_context(
    document_map: DocumentMapArtifactV1,
    request: SourceRequirementScopeRequestV1,
) -> dict[str, object]:
    """Project the accepted Map into the smallest sufficient semantic context.

    The Host validates the complete Map before this projection. The Agent receives
    enough document and neighboring-scope context to interpret the selected table,
    while exact source cells remain exclusively in ``scope.json``.
    """

    table_ids = tuple(item.scope_id for item in document_map.logical_tables)
    table_index = table_ids.index(request.logical_table_scope_id)
    adjacent = document_map.logical_tables[
        max(0, table_index - 1) : min(len(table_ids), table_index + 2)
    ]
    from reqpilotx_server.application.agent_workflow.classification_context import build_classification_context
    return {
        "schema_version": "source-requirement-document-context/v1",
        "source_sha256": document_map.source_sha256,
        "document_map_artifact_id": document_map.artifact_id,
        "document_map_artifact_sha256": document_map.artifact_sha256,
        "document_map_revision": document_map.revision,
        "document_summary": document_map.document_summary,
        "semantic_context": build_classification_context(document_map, node_ids=(request.node_id,), table_previews={request.logical_table_scope_id: {
            "logical_table_scope_id": request.logical_table_scope_id, "title": request.logical_table_title,
            "source_sha256": request.source_sha256, "fragments": [item.model_dump(mode="json") for item in request.fragments]}}),
        "current_node": {
            "node_id": request.node_id,
            "node_label": request.node_label,
            "node_title": request.node_title,
            "ancestor_path": request.ancestor_path,
        },
        "current_scope": {
            "scope_id": request.logical_table_scope_id,
            "title": request.logical_table_title,
            "role": request.logical_table_role,
            "source_numbering_anomaly": document_map.logical_tables[
                table_index
            ].source_numbering_anomaly,
            "capture_gap": document_map.logical_tables[table_index].capture_gap,
        },
        "adjacent_logical_scopes": [
            {
                "scope_id": item.scope_id,
                "title": item.title,
                "role": item.role,
                "pages": item.pages,
                "source_numbering_anomaly": item.source_numbering_anomaly,
                "capture_gap": item.capture_gap,
            }
            for item in adjacent
        ],
    }


def _compact_scope_evidence(
    request: SourceRequirementScopeRequestV1,
) -> dict[str, object]:
    """Remove Host-only cell identity and geometry from the semantic payload."""

    return {
        "schema_version": "source-requirement-agent-scope/v1",
        "node_id": request.node_id,
        "node_label": request.node_label,
        "node_title": request.node_title,
        "ancestor_path": request.ancestor_path,
        "logical_table_scope_id": request.logical_table_scope_id,
        "logical_table_title": request.logical_table_title,
        "logical_table_role": request.logical_table_role,
        "source_content": [
            {
                "content_id": item.content_id,
                "text": item.text,
                "page": item.page,
                "precision": item.precision,
                "is_title": item.is_title,
            }
            for item in request.source_content
        ],
        "fragments": [
            {
                "fragment_id": fragment.fragment_id,
                "table_token": fragment.table_token,
                "page": fragment.page,
                "row_count": fragment.row_count,
                "column_count": fragment.column_count,
                "cells": [
                    {
                        "row": cell.row,
                        "column": cell.column,
                        "row_span": cell.row_span,
                        "column_span": cell.column_span,
                        "text": cell.text,
                    }
                    for cell in fragment.cells
                ],
            }
            for fragment in request.fragments
        ],
    }


def _reasoning_risk_signals(
    *,
    document_map: DocumentMapArtifactV1,
    request: SourceRequirementScopeRequestV1,
) -> tuple[str, ...]:
    table = next(
        item
        for item in document_map.logical_tables
        if item.scope_id == request.logical_table_scope_id
    )
    owner = next(
        item
        for item in document_map.nodes
        if item.node_id == request.node_id
    )
    signals: set[str] = set()
    page_count = len({fragment.page for fragment in request.fragments})
    row_count = sum(fragment.row_count for fragment in request.fragments)
    if len(request.fragments) > 1:
        signals.add("multi_fragment_scope")
    if page_count > 1:
        signals.add("multi_page_scope")
    if row_count > 32:
        signals.add("large_scope")
    if table.source_numbering_anomaly:
        signals.add("source_numbering_anomaly")
    if table.capture_gap:
        signals.add("capture_gap")
    if document_map.evidence_state != "SUFFICIENT":
        signals.add("document_evidence_not_sufficient")
    if any(
        cell.row_span > 1
        for fragment in request.fragments
        for cell in fragment.cells
    ):
        signals.add("row_spanning_cell")
    if any(
        anchor.asset_id or anchor.placement_id
        for anchor in owner.source_anchors
        if anchor.logical_table_scope_id in {"", request.logical_table_scope_id}
    ):
        signals.add("visual_asset_evidence")
    if any(not item.precision.startswith("EXACT") for item in request.source_content):
        signals.add("non_exact_source_content")
    return tuple(sorted(signals))


def _effective_reasoning_effort(
    *,
    request: SourceRequirementScopeRequestV1,
    requested: str,
    execution_profile: Literal["legacy-full-context", "compact-adaptive"],
    risk_signals: tuple[str, ...],
) -> tuple[str, str]:
    if execution_profile == "legacy-full-context":
        return requested, "REQUESTED"
    page_count = len({fragment.page for fragment in request.fragments})
    row_count = sum(fragment.row_count for fragment in request.fragments)
    if risk_signals:
        return requested, "COMPACT_RISK_PRESERVED"
    if len(request.fragments) == 1 and page_count == 1 and row_count <= 32:
        effort = (
            "medium"
            if requested in {"high", "xhigh", "max", "ultra"}
            else requested
        )
        return effort, (
            "COMPACT_LOW_RISK_MEDIUM" if effort == "medium" else "REQUESTED"
        )
    return requested, "REQUESTED"


def _host_record_key(
    *,
    request: SourceRequirementScopeRequestV1,
    row_groups: tuple[SourceRequirementRowGroupV1, ...],
    reserved_keys: set[str],
) -> str:
    digest = canonical_json_sha256(
        {
            "logical_table_scope_id": request.logical_table_scope_id,
            "row_groups": [item.model_dump(mode="json") for item in row_groups],
        }
    )
    base = f"record-{digest[:16]}"
    value = base
    suffix = 2
    while value in reserved_keys:
        value = f"{base}-{suffix}"
        suffix += 1
    return value
