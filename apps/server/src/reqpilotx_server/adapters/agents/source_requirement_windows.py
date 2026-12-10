from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)
from reqpilotx_server.adapters.agents.source_requirement_receipts import (
    NATIVE_SOURCE_REQUIREMENT_REFERENCE_RUNNER_VERSION,
    _host_record_key,
)
from reqpilotx_server.application.agent_workflow.runner_output_schema import (
    compile_strict_runner_output_schema,
)
from reqpilotx_server.application.agent_workflow.source_requirement_baseline import (
    ContextRowRole,
    DocumentMapArtifactV1,
    NonRequirementRole,
    RequirementKind,
    Requirementness,
    SourceRecordForm,
    SourceItemTextSpanV1,
    SourceRequirementBaselineError,
    SourceRequirementBoundaryCandidateV1,
    SourceRequirementContextRowGroupV1,
    SourceRequirementRowGroupV1,
    SourceRequirementScopeRequestV1,
    SourceRequirementSliceCandidateV1,
    canonical_json_sha256,
    validate_source_requirement_row_partition,
)


BOUNDARY_PLAN_SCHEMA_VERSION = "source-requirement-boundary-plan/v1"


BOUNDARY_AGENT_SCHEMA_VERSION = "source-requirement-boundary-agent-candidate/v1"


CLASSIFICATION_WINDOW_SCHEMA_VERSION = "source-requirement-classification-window/v1"


CLASSIFICATION_AGENT_SCHEMA_VERSION = (
    "source-requirement-classification-window-candidate/v1"
)


class _StrictFrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class _AgentRowGroupV1(_StrictFrozenModel):
    fragment_id: str = Field(min_length=1, max_length=200)
    row_start: StrictInt = Field(ge=0)
    row_count: StrictInt = Field(ge=1)


class _AgentContextRowGroupV1(_StrictFrozenModel):
    role: ContextRowRole
    row_group: _AgentRowGroupV1
    reason_codes: tuple[str, ...] = Field(min_length=1, max_length=16)

    @field_validator("reason_codes")
    @classmethod
    def validate_reasons(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_machine_codes(value)


class _BoundaryAgentRecordV1(_StrictFrozenModel):
    label: str = Field(min_length=1, max_length=1000)
    source_form: SourceRecordForm
    row_groups: tuple[_AgentRowGroupV1, ...] = Field(min_length=1, max_length=512)
    shared_source_content_ids: tuple[str, ...] = Field(default=(), max_length=256)
    owning_text_spans: tuple[SourceItemTextSpanV1, ...] = Field(
        default=(), max_length=4096, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def validate_table_form(self) -> _BoundaryAgentRecordV1:
        if self.source_form not in {
            SourceRecordForm.TABLE_RECORD,
            SourceRecordForm.TABLE_BRANCH,
        }:
            raise ValueError("table boundary plan requires a table source form")
        return self


class SourceRequirementBoundaryAgentCandidateV1(_StrictFrozenModel):
    schema_version: Literal["source-requirement-boundary-agent-candidate/v1"] = (
        BOUNDARY_AGENT_SCHEMA_VERSION
    )
    records: tuple[_BoundaryAgentRecordV1, ...] = Field(min_length=1, max_length=8192)
    context_row_groups: tuple[_AgentContextRowGroupV1, ...] = Field(
        default=(), max_length=1024
    )
    diagnostic_codes: tuple[str, ...] = Field(default=(), max_length=64)

    @field_validator("diagnostic_codes")
    @classmethod
    def validate_diagnostics(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_machine_codes(value, allow_empty=True)


class SourceRequirementBoundaryPlanRecordV1(_StrictFrozenModel):
    record_key: str = Field(pattern=r"^[a-z][a-z0-9._:-]{0,199}$")
    label: str = Field(min_length=1, max_length=1000)
    source_form: SourceRecordForm
    row_groups: tuple[SourceRequirementRowGroupV1, ...] = Field(
        min_length=1, max_length=512
    )
    shared_source_content_ids: tuple[str, ...] = Field(default=(), max_length=256)
    owning_text_spans: tuple[SourceItemTextSpanV1, ...] = Field(
        default=(), max_length=4096, exclude_if=lambda value: not value
    )


class SourceRequirementBoundaryPlanV1(_StrictFrozenModel):
    schema_version: Literal["source-requirement-boundary-plan/v1"] = (
        BOUNDARY_PLAN_SCHEMA_VERSION
    )
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_map_artifact_id: str = Field(pattern=r"^document-map-[0-9a-f]{32}$")
    document_map_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    logical_table_scope_id: str = Field(min_length=1, max_length=200)
    records: tuple[SourceRequirementBoundaryPlanRecordV1, ...] = Field(
        min_length=1, max_length=8192
    )
    context_row_groups: tuple[SourceRequirementContextRowGroupV1, ...] = Field(
        default=(), max_length=1024
    )
    diagnostic_codes: tuple[str, ...] = Field(default=(), max_length=64)
    boundary_identity_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_plan(self) -> SourceRequirementBoundaryPlanV1:
        keys = tuple(record.record_key for record in self.records)
        if len(keys) != len(set(keys)):
            raise ValueError("boundary-plan record keys must be unique")
        expected = canonical_json_sha256(
            self.model_dump(
                mode="json",
                exclude={"boundary_identity_sha256", "plan_sha256"},
            )
        )
        if self.plan_sha256 != expected:
            raise ValueError("boundary-plan SHA drifted")
        if self.boundary_identity_sha256 != _boundary_identity_sha256(self):
            raise ValueError("boundary semantic identity drifted")
        return self


class SourceRequirementClassificationDecisionV1(_StrictFrozenModel):
    record_key: str = Field(pattern=r"^[a-z][a-z0-9._:-]{0,199}$")
    requirementness: Requirementness
    requirement_kinds: tuple[RequirementKind, ...] = Field(default=(), max_length=5)
    non_requirement_role: NonRequirementRole | None = None
    confidence: StrictFloat = Field(ge=0.0, le=1.0)
    decision_summary: str = Field(min_length=1, max_length=1000)
    reason_codes: tuple[str, ...] = Field(min_length=1, max_length=16)

    @field_validator("requirement_kinds")
    @classmethod
    def validate_kinds(
        cls, value: tuple[RequirementKind, ...]
    ) -> tuple[RequirementKind, ...]:
        if value != tuple(sorted(set(value), key=lambda item: item.value)):
            raise ValueError("classification kinds must be unique and sorted")
        return value

    @field_validator("reason_codes")
    @classmethod
    def validate_reasons(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_machine_codes(value)

    @model_validator(mode="after")
    def validate_abf(self) -> SourceRequirementClassificationDecisionV1:
        if self.requirementness is Requirementness.REQUIREMENT:
            if not self.requirement_kinds or self.non_requirement_role is not None:
                raise ValueError("A=REQUIREMENT requires B and forbids F")
        elif self.requirement_kinds or self.non_requirement_role is None:
            raise ValueError("A=NON_REQUIREMENT requires F and forbids B")
        return self


class SourceRequirementClassificationAgentCandidateV1(_StrictFrozenModel):
    schema_version: Literal["source-requirement-classification-window-candidate/v1"] = (
        CLASSIFICATION_AGENT_SCHEMA_VERSION
    )
    decisions: tuple[SourceRequirementClassificationDecisionV1, ...] = Field(
        min_length=1, max_length=8192
    )
    diagnostic_codes: tuple[str, ...] = Field(default=(), max_length=64)

    @field_validator("diagnostic_codes")
    @classmethod
    def validate_diagnostics(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_machine_codes(value, allow_empty=True)

    @model_validator(mode="after")
    def validate_candidate(self) -> SourceRequirementClassificationAgentCandidateV1:
        keys = tuple(item.record_key for item in self.decisions)
        if len(keys) != len(set(keys)):
            raise ValueError("classification-window record keys must be unique")
        return self


class SourceRequirementClassificationWindowV1(_StrictFrozenModel):
    schema_version: Literal["source-requirement-classification-window/v1"] = (
        CLASSIFICATION_WINDOW_SCHEMA_VERSION
    )
    window_id: str = Field(pattern=r"^window-[0-9]{2,}$")
    boundary_plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    boundary_identity_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    record_keys: tuple[str, ...] = Field(min_length=1, max_length=8192)
    estimated_weight: StrictInt = Field(ge=1)
    risk_signals: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _WindowRunResult:
    window: SourceRequirementClassificationWindowV1
    decisions: tuple[SourceRequirementClassificationDecisionV1, ...]
    stdout_values: tuple[str, ...]
    attempt_efforts: tuple[str, ...]
    raw_candidate_bytes: int
    elapsed_milliseconds: int
    input_payload: dict[str, object]
    diagnostic_codes: tuple[str, ...]


class NativeSourceRequirementWindowResultCheckpointV1(_StrictFrozenModel):
    """One Host-accepted classification window saved for exact resume."""

    schema_version: Literal["native-source-requirement-window-result-checkpoint/v1"] = (
        "native-source-requirement-window-result-checkpoint/v1"
    )
    window: SourceRequirementClassificationWindowV1
    decisions: tuple[SourceRequirementClassificationDecisionV1, ...] = Field(
        min_length=1,
        max_length=8192,
    )
    stdout_values: tuple[str, ...] = Field(default=(), max_length=2)
    attempt_efforts: tuple[str, ...] = Field(min_length=1, max_length=2)
    raw_candidate_bytes: StrictInt = Field(ge=1)
    elapsed_milliseconds: StrictInt = Field(ge=0)
    input_payload: dict[str, object]
    diagnostic_codes: tuple[str, ...] = Field(default=(), max_length=128)
    checkpoint_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_checkpoint(
        self,
    ) -> NativeSourceRequirementWindowResultCheckpointV1:
        if tuple(item.record_key for item in self.decisions) != self.window.record_keys:
            raise ValueError("classification result checkpoint record order drifted")
        expected = canonical_json_sha256(
            self.model_dump(mode="json", exclude={"checkpoint_sha256"})
        )
        if self.checkpoint_sha256 != expected:
            raise ValueError("classification result checkpoint SHA drifted")
        return self


class NativeSourceRequirementWindowedCheckpointV1(_StrictFrozenModel):
    """Cumulative private checkpoint for one resumable Boundary Plan run."""

    schema_version: Literal["native-source-requirement-windowed-checkpoint/v1"] = (
        "native-source-requirement-windowed-checkpoint/v1"
    )
    content_bearing: Literal[True] = True
    private_object_store_only: Literal[True] = True
    runner_version: str = Field(min_length=1, max_length=80)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_map_artifact_id: str = Field(pattern=r"^document-map-[0-9a-f]{32}$")
    document_map_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    logical_table_scope_id: str = Field(min_length=1, max_length=200)
    model_id: str = Field(min_length=1, max_length=200)
    requested_reasoning_effort: str = Field(min_length=1, max_length=20)
    codex_version: str = Field(min_length=1, max_length=200)
    kit_version: str = Field(min_length=1, max_length=80)
    kit_bundle_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    visual_source_sha256: str = Field(default="", pattern=r"^$|^[0-9a-f]{64}$")
    visual_page_numbers: tuple[StrictInt, ...] = Field(default=(), max_length=4096)
    boundary_plan: SourceRequirementBoundaryPlanV1
    windows: tuple[SourceRequirementClassificationWindowV1, ...] = Field(
        min_length=1,
        max_length=4,
    )
    boundary_stdout: str = ""
    boundary_attempt_efforts: tuple[str, ...] = Field(min_length=1, max_length=2)
    boundary_raw_candidate_bytes: StrictInt = Field(ge=1)
    boundary_elapsed_milliseconds: StrictInt = Field(ge=0)
    classification_elapsed_milliseconds: StrictInt = Field(ge=0)
    accepted_windows: tuple[NativeSourceRequirementWindowResultCheckpointV1, ...] = ()
    checkpoint_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_checkpoint(self) -> NativeSourceRequirementWindowedCheckpointV1:
        if (
            self.boundary_plan.source_sha256 != self.source_sha256
            or self.boundary_plan.document_map_artifact_id
            != self.document_map_artifact_id
            or self.boundary_plan.document_map_artifact_sha256
            != self.document_map_artifact_sha256
            or self.boundary_plan.request_sha256 != self.request_sha256
            or self.boundary_plan.logical_table_scope_id != self.logical_table_scope_id
        ):
            raise ValueError("windowed checkpoint boundary lineage drifted")
        window_ids = tuple(item.window_id for item in self.windows)
        if len(window_ids) != len(set(window_ids)):
            raise ValueError("windowed checkpoint window IDs must be unique")
        if any(
            item.boundary_identity_sha256 != self.boundary_plan.boundary_identity_sha256
            for item in self.windows
        ):
            raise ValueError("windowed checkpoint boundary identity drifted")
        expected_windows = {item.window_id: item for item in self.windows}
        accepted_ids = tuple(item.window.window_id for item in self.accepted_windows)
        if (
            len(accepted_ids) != len(set(accepted_ids))
            or accepted_ids
            != tuple(item for item in window_ids if item in set(accepted_ids))
            or any(
                expected_windows.get(item.window.window_id) != item.window
                for item in self.accepted_windows
            )
        ):
            raise ValueError("windowed checkpoint accepted window scope drifted")
        expected = canonical_json_sha256(
            self.model_dump(mode="json", exclude={"checkpoint_sha256"})
        )
        if self.checkpoint_sha256 != expected:
            raise ValueError("windowed checkpoint SHA drifted")
        return self


def _window_result_checkpoint(
    result: _WindowRunResult,
) -> NativeSourceRequirementWindowResultCheckpointV1:
    values = {
        "window": result.window,
        "decisions": result.decisions,
        "stdout_values": result.stdout_values,
        "attempt_efforts": result.attempt_efforts,
        "raw_candidate_bytes": result.raw_candidate_bytes,
        "elapsed_milliseconds": result.elapsed_milliseconds,
        "input_payload": result.input_payload,
        "diagnostic_codes": result.diagnostic_codes,
    }
    draft = NativeSourceRequirementWindowResultCheckpointV1.model_construct(
        **values,
        checkpoint_sha256="0" * 64,
    )
    return NativeSourceRequirementWindowResultCheckpointV1(
        **values,
        checkpoint_sha256=canonical_json_sha256(
            draft.model_dump(mode="json", exclude={"checkpoint_sha256"})
        ),
    )


def _window_result_from_checkpoint(
    checkpoint: NativeSourceRequirementWindowResultCheckpointV1,
) -> _WindowRunResult:
    return _WindowRunResult(
        window=checkpoint.window,
        decisions=checkpoint.decisions,
        stdout_values=checkpoint.stdout_values,
        attempt_efforts=checkpoint.attempt_efforts,
        raw_candidate_bytes=checkpoint.raw_candidate_bytes,
        elapsed_milliseconds=checkpoint.elapsed_milliseconds,
        input_payload=checkpoint.input_payload,
        diagnostic_codes=checkpoint.diagnostic_codes,
    )


def _build_windowed_checkpoint(
    *,
    request: SourceRequirementScopeRequestV1,
    model_id: str,
    reasoning_effort: str,
    runtime_identity: str,
    kit_version: str,
    kit_bundle_sha256: str,
    visual_source_sha256: str,
    visual_page_numbers: tuple[int, ...],
    boundary_plan: SourceRequirementBoundaryPlanV1,
    windows: tuple[SourceRequirementClassificationWindowV1, ...],
    boundary_stdout: str,
    boundary_attempt_efforts: tuple[str, ...],
    boundary_raw_candidate_bytes: int,
    boundary_elapsed_milliseconds: int,
    classification_elapsed_milliseconds: int,
    window_results: dict[str, _WindowRunResult],
    runner_version: str = NATIVE_SOURCE_REQUIREMENT_REFERENCE_RUNNER_VERSION,
) -> NativeSourceRequirementWindowedCheckpointV1:
    accepted_windows = tuple(
        _window_result_checkpoint(window_results[item.window_id])
        for item in windows
        if item.window_id in window_results
    )
    values = {
        "runner_version": runner_version,
        "source_sha256": request.source_sha256,
        "document_map_artifact_id": request.document_map_artifact_id,
        "document_map_artifact_sha256": request.document_map_artifact_sha256,
        "request_sha256": request.request_sha256,
        "logical_table_scope_id": request.logical_table_scope_id,
        "model_id": model_id,
        "requested_reasoning_effort": reasoning_effort,
        "codex_version": runtime_identity,
        "kit_version": kit_version,
        "kit_bundle_sha256": kit_bundle_sha256,
        "visual_source_sha256": visual_source_sha256,
        "visual_page_numbers": visual_page_numbers,
        "boundary_plan": boundary_plan,
        "windows": windows,
        "boundary_stdout": boundary_stdout,
        "boundary_attempt_efforts": boundary_attempt_efforts,
        "boundary_raw_candidate_bytes": boundary_raw_candidate_bytes,
        "boundary_elapsed_milliseconds": boundary_elapsed_milliseconds,
        "classification_elapsed_milliseconds": (classification_elapsed_milliseconds),
        "accepted_windows": accepted_windows,
    }
    draft = NativeSourceRequirementWindowedCheckpointV1.model_construct(
        **values,
        checkpoint_sha256="0" * 64,
    )
    return NativeSourceRequirementWindowedCheckpointV1(
        **values,
        checkpoint_sha256=canonical_json_sha256(
            draft.model_dump(mode="json", exclude={"checkpoint_sha256"})
        ),
    )


def _validate_resume_checkpoint_identity(
    checkpoint: NativeSourceRequirementWindowedCheckpointV1,
    *,
    request: SourceRequirementScopeRequestV1,
    model_id: str,
    reasoning_effort: str,
    runtime_identity: str,
    kit_version: str,
    kit_bundle_sha256: str,
    visual_source_sha256: str,
    visual_page_numbers: tuple[int, ...],
    runner_version: str = NATIVE_SOURCE_REQUIREMENT_REFERENCE_RUNNER_VERSION,
) -> None:
    observed = (
        checkpoint.runner_version,
        checkpoint.source_sha256,
        checkpoint.document_map_artifact_id,
        checkpoint.document_map_artifact_sha256,
        checkpoint.request_sha256,
        checkpoint.logical_table_scope_id,
        checkpoint.model_id,
        checkpoint.requested_reasoning_effort,
        checkpoint.codex_version,
        checkpoint.kit_version,
        checkpoint.kit_bundle_sha256,
        checkpoint.visual_source_sha256,
        checkpoint.visual_page_numbers,
    )
    expected = (
        runner_version,
        request.source_sha256,
        request.document_map_artifact_id,
        request.document_map_artifact_sha256,
        request.request_sha256,
        request.logical_table_scope_id,
        model_id,
        reasoning_effort,
        runtime_identity,
        kit_version,
        kit_bundle_sha256,
        visual_source_sha256,
        visual_page_numbers,
    )
    if observed != expected:
        raise ValueError("windowed source-requirement resume identity drifted")


def _compile_boundary_plan(
    *,
    document_map: DocumentMapArtifactV1,
    request: SourceRequirementScopeRequestV1,
    candidate: SourceRequirementBoundaryAgentCandidateV1,
) -> SourceRequirementBoundaryPlanV1:
    fragment_order = {
        fragment.fragment_id: index for index, fragment in enumerate(request.fragments)
    }

    def canonical_groups(
        groups: tuple[_AgentRowGroupV1, ...],
    ) -> tuple[SourceRequirementRowGroupV1, ...]:
        return tuple(
            sorted(
                (
                    SourceRequirementRowGroupV1(
                        fragment_id=group.fragment_id,
                        row_start=group.row_start,
                        row_end=group.row_start + group.row_count,
                    )
                    for group in groups
                ),
                key=lambda group: (
                    fragment_order.get(group.fragment_id, len(fragment_order)),
                    group.row_start,
                    group.row_end,
                ),
            )
        )

    available_content_ids = {item.content_id for item in request.source_content}
    content_by_id = {item.content_id: item for item in request.source_content}
    reserved_keys: set[str] = set()
    records: list[SourceRequirementBoundaryPlanRecordV1] = []
    for item in candidate.records:
        groups = canonical_groups(item.row_groups)
        if not set(item.shared_source_content_ids).issubset(available_content_ids):
            raise SourceRequirementBaselineError(
                "SOURCE_REQUIREMENT_SHARED_CONTENT_UNKNOWN"
            )
        if {span.content_id for span in item.owning_text_spans} - available_content_ids:
            raise SourceRequirementBaselineError("SOURCE_REQUIREMENT_OWNED_TEXT_UNKNOWN")
        if {span.content_id for span in item.owning_text_spans}.intersection(
            item.shared_source_content_ids
        ):
            raise SourceRequirementBaselineError("SOURCE_REQUIREMENT_OWNED_TEXT_SHARED")
        for span in item.owning_text_spans:
            content = content_by_id[span.content_id]
            if span.end_offset > len(content.text) or not content.text[span.start_offset:span.end_offset].strip():
                raise SourceRequirementBaselineError("SOURCE_REQUIREMENT_OWNED_TEXT_RANGE_INVALID")
        key = _host_record_key(
            request=request,
            row_groups=groups,
            reserved_keys=reserved_keys,
        )
        reserved_keys.add(key)
        records.append(
            SourceRequirementBoundaryPlanRecordV1(
                record_key=key,
                label=item.label,
                source_form=item.source_form,
                row_groups=groups,
                shared_source_content_ids=tuple(
                    dict.fromkeys(item.shared_source_content_ids)
                ),
                owning_text_spans=item.owning_text_spans,
            )
        )
    records.sort(
        key=lambda item: (
            fragment_order[item.row_groups[0].fragment_id],
            item.row_groups[0].row_start,
            item.row_groups[0].row_end,
            item.record_key,
        )
    )
    context_groups = _merge_adjacent_context_groups(
        tuple(
            sorted(
                (
                    SourceRequirementContextRowGroupV1(
                        role=item.role,
                        row_group=SourceRequirementRowGroupV1(
                            fragment_id=item.row_group.fragment_id,
                            row_start=item.row_group.row_start,
                            row_end=(
                                item.row_group.row_start + item.row_group.row_count
                            ),
                        ),
                        reason_codes=tuple(sorted(set(item.reason_codes))),
                    )
                    for item in candidate.context_row_groups
                ),
                key=lambda item: (
                    fragment_order[item.row_group.fragment_id],
                    item.row_group.row_start,
                    item.row_group.row_end,
                    item.role.value,
                ),
            )
        )
    )
    validate_source_requirement_row_partition(
        request,
        record_row_groups=tuple(item.row_groups for item in records),
        context_row_groups=context_groups,
    )
    values = {
        "source_sha256": request.source_sha256,
        "document_map_artifact_id": request.document_map_artifact_id,
        "document_map_artifact_sha256": request.document_map_artifact_sha256,
        "request_sha256": request.request_sha256,
        "logical_table_scope_id": request.logical_table_scope_id,
        "records": tuple(records),
        "context_row_groups": context_groups,
        "diagnostic_codes": tuple(sorted(set(candidate.diagnostic_codes))),
    }
    draft = SourceRequirementBoundaryPlanV1.model_construct(
        **values,
        boundary_identity_sha256="0" * 64,
        plan_sha256="0" * 64,
    )
    digest = canonical_json_sha256(
        draft.model_dump(
            mode="json",
            exclude={"boundary_identity_sha256", "plan_sha256"},
        )
    )
    boundary_identity_sha256 = _boundary_identity_sha256(draft)
    return SourceRequirementBoundaryPlanV1(
        **values,
        boundary_identity_sha256=boundary_identity_sha256,
        plan_sha256=digest,
    )


def _partition_boundary_plan(
    boundary_plan: SourceRequirementBoundaryPlanV1,
    *,
    request: SourceRequirementScopeRequestV1,
    document_map: DocumentMapArtifactV1,
    max_concurrency: int,
) -> tuple[SourceRequirementClassificationWindowV1, ...]:
    record_weights = tuple(
        _record_weight(record, request=request) for record in boundary_plan.records
    )
    desired_windows = min(max_concurrency, len(boundary_plan.records))
    groups: list[list[int]] = []
    start = 0
    remaining_weight = sum(record_weights)
    for window_index in range(desired_windows):
        remaining_windows = desired_windows - window_index
        if remaining_windows == 1:
            groups.append(list(range(start, len(record_weights))))
            break
        target = remaining_weight / remaining_windows
        current: list[int] = []
        current_weight = 0
        while start < len(record_weights):
            remaining_records = len(record_weights) - start
            if current and remaining_records == remaining_windows - 1:
                break
            current.append(start)
            current_weight += record_weights[start]
            start += 1
            if current_weight >= target:
                break
        groups.append(current)
        remaining_weight -= current_weight
    windows = []
    for index, record_indices in enumerate(groups, start=1):
        records = tuple(boundary_plan.records[item] for item in record_indices)
        risk_signals = _classification_window_risk_signals(
            records=records,
            request=request,
            document_map=document_map,
        )
        windows.append(
            SourceRequirementClassificationWindowV1(
                window_id=f"window-{index:02d}",
                boundary_plan_sha256=boundary_plan.plan_sha256,
                boundary_identity_sha256=boundary_plan.boundary_identity_sha256,
                record_keys=tuple(item.record_key for item in records),
                estimated_weight=sum(record_weights[item] for item in record_indices),
                risk_signals=risk_signals,
            )
        )
    return tuple(windows)


def _record_weight(
    record: SourceRequirementBoundaryPlanRecordV1,
    *,
    request: SourceRequirementScopeRequestV1,
) -> int:
    fragment_by_id = {item.fragment_id: item for item in request.fragments}
    cells = set()
    character_count = 0
    for group in record.row_groups:
        fragment = fragment_by_id[group.fragment_id]
        for cell in fragment.cells:
            if cell.row < group.row_end and cell.row + cell.row_span > group.row_start:
                cells.add(cell.cell_id)
                character_count += len(cell.text)
    return max(1, len(cells) + character_count // 160)


def _classification_window_risk_signals(
    *,
    records: tuple[SourceRequirementBoundaryPlanRecordV1, ...],
    request: SourceRequirementScopeRequestV1,
    document_map: DocumentMapArtifactV1,
) -> tuple[str, ...]:
    selected_rows = {
        (group.fragment_id, row)
        for record in records
        for group in record.row_groups
        for row in range(group.row_start, group.row_end)
    }
    signals: set[str] = set()
    if document_map.evidence_state != "SUFFICIENT":
        signals.add("document_evidence_not_sufficient")
    table = next(
        item
        for item in document_map.logical_tables
        if item.scope_id == request.logical_table_scope_id
    )
    if table.capture_gap:
        signals.add("capture_gap")
    if any(not item.precision.startswith("EXACT") for item in request.source_content):
        signals.add("non_exact_source_content")
    if any(len(record.row_groups) > 1 for record in records):
        signals.add("cross_fragment_record")
    if any(
        cell.row_span > 1
        and any(
            (fragment.fragment_id, row) in selected_rows
            for row in range(cell.row, cell.row + cell.row_span)
        )
        for fragment in request.fragments
        for cell in fragment.cells
    ):
        signals.add("row_spanning_cell")
    owner = next(item for item in document_map.nodes if item.node_id == request.node_id)
    for anchor in owner.source_anchors:
        if anchor.logical_table_scope_id not in {"", request.logical_table_scope_id}:
            continue
        if not (anchor.asset_id or anchor.placement_id):
            continue
        if anchor.row_range is None:
            signals.add("visual_asset_evidence")
            break
        fragment_ids = {
            fragment.fragment_id
            for fragment in request.fragments
            if fragment.table_token == anchor.table_token
        }
        if any(
            (fragment_id, row) in selected_rows
            for fragment_id in fragment_ids
            for row in range(anchor.row_range[0], anchor.row_range[1])
        ):
            signals.add("visual_asset_evidence")
            break
    return tuple(sorted(signals))


def _classification_window_payload(
    *,
    window: SourceRequirementClassificationWindowV1,
    boundary_plan: SourceRequirementBoundaryPlanV1,
    request: SourceRequirementScopeRequestV1,
    context_payload: dict[str, object],
) -> dict[str, object]:
    record_by_key = {item.record_key: item for item in boundary_plan.records}
    fragment_by_id = {item.fragment_id: item for item in request.fragments}

    def cells_for(
        record: SourceRequirementBoundaryPlanRecordV1,
    ) -> list[dict[str, object]]:
        values: dict[tuple[str, str], dict[str, object]] = {}
        for group in record.row_groups:
            fragment = fragment_by_id[group.fragment_id]
            for cell in fragment.cells:
                if (
                    cell.row < group.row_end
                    and cell.row + cell.row_span > group.row_start
                ):
                    values[(fragment.fragment_id, cell.cell_id)] = {
                        "fragment_id": fragment.fragment_id,
                        "page": fragment.page,
                        "row": cell.row,
                        "column": cell.column,
                        "row_span": cell.row_span,
                        "column_span": cell.column_span,
                        "text": cell.text,
                    }
        return list(values.values())

    records = []
    for key in window.record_keys:
        record = record_by_key[key]
        records.append(
            {
                "record_key": record.record_key,
                "label": record.label,
                "source_form": record.source_form.value,
                "row_groups": [
                    item.model_dump(mode="json") for item in record.row_groups
                ],
                "shared_source_content_ids": record.shared_source_content_ids,
                "owning_text_spans": [
                    {**span.model_dump(mode="json"),
                     "text": next(content.text for content in request.source_content
                                  if content.content_id == span.content_id)[span.start_offset:span.end_offset]}
                    for span in record.owning_text_spans
                ],
                "cells": cells_for(record),
            }
        )
    return {
        "schema_version": CLASSIFICATION_WINDOW_SCHEMA_VERSION,
        "window": window.model_dump(mode="json"),
        "document_context": context_payload,
        "source_content": [
            {
                "content_id": item.content_id,
                "page": item.page,
                "text": item.text,
                "precision": item.precision,
                "is_title": item.is_title,
            }
            for item in request.source_content
        ],
        "records": records,
        "shared_context_row_groups": [
            item.model_dump(mode="json") for item in boundary_plan.context_row_groups
        ],
    }


def _aggregate_candidate(
    *,
    request: SourceRequirementScopeRequestV1,
    boundary_plan: SourceRequirementBoundaryPlanV1,
    window_results: dict[str, _WindowRunResult],
) -> SourceRequirementSliceCandidateV1:
    decisions = {
        item.record_key: item
        for result in window_results.values()
        for item in result.decisions
    }
    expected = {item.record_key for item in boundary_plan.records}
    if set(decisions) != expected:
        raise ValueError("CLASSIFICATION_AGGREGATE_KEY_SET_INVALID")
    records = tuple(
        SourceRequirementBoundaryCandidateV1(
            record_key=boundary.record_key,
            label=boundary.label,
            source_form=boundary.source_form,
            row_groups=boundary.row_groups,
            shared_source_content_ids=boundary.shared_source_content_ids,
            owning_text_spans=boundary.owning_text_spans,
            requirementness=decisions[boundary.record_key].requirementness,
            requirement_kinds=decisions[boundary.record_key].requirement_kinds,
            non_requirement_role=decisions[boundary.record_key].non_requirement_role,
            confidence=decisions[boundary.record_key].confidence,
            decision_summary=decisions[boundary.record_key].decision_summary,
            reason_codes=decisions[boundary.record_key].reason_codes,
        )
        for boundary in boundary_plan.records
    )
    return SourceRequirementSliceCandidateV1(
        source_sha256=request.source_sha256,
        document_map_artifact_id=request.document_map_artifact_id,
        document_map_artifact_sha256=request.document_map_artifact_sha256,
        request_sha256=request.request_sha256,
        logical_table_scope_id=request.logical_table_scope_id,
        records=records,
        context_row_groups=boundary_plan.context_row_groups,
        diagnostic_codes=tuple(
            sorted(
                set(boundary_plan.diagnostic_codes).union(
                    *(
                        set(result.diagnostic_codes)
                        for result in window_results.values()
                    )
                )
            )
        ),
    )


def _boundary_output_schema() -> dict[str, object]:
    return compile_strict_runner_output_schema(
        SourceRequirementBoundaryAgentCandidateV1
    )


def _classification_output_schema() -> dict[str, object]:
    return compile_strict_runner_output_schema(
        SourceRequirementClassificationAgentCandidateV1
    )


def _boundary_validation_feedback(
    exc: Exception,
    *,
    request: SourceRequirementScopeRequestV1,
) -> dict[str, object]:
    return {
        "schema_version": "boundary-plan-validation-feedback/v1",
        "logical_table_scope_id": request.logical_table_scope_id,
        "fragment_row_counts": {
            item.fragment_id: item.row_count for item in request.fragments
        },
        "failure_code": _safe_windowed_validation_error(exc),
        "instruction": (
            "Return one complete business boundary plan with exact row ownership. Use "
            "row_start + positive row_count; do not add A/B/F."
        ),
    }


def _safe_windowed_validation_error(exc: Exception | None) -> str:
    if exc is None:
        return "WINDOWED_CANDIDATE_INVALID"
    if isinstance(exc, SourceRequirementBaselineError):
        value = str(exc).strip()
        if value:
            return value[:160]
    if isinstance(exc, ValidationError):
        return "WINDOWED_SCHEMA_INVALID"
    value = str(exc).strip()
    if value and value.replace("_", "").isalnum() and value.upper() == value:
        return value[:160]
    return "WINDOWED_CANDIDATE_INVALID"


def _boundary_identity_sha256(plan: SourceRequirementBoundaryPlanV1) -> str:
    return canonical_json_sha256(
        {
            "source_sha256": plan.source_sha256,
            "document_map_artifact_id": plan.document_map_artifact_id,
            "document_map_artifact_sha256": plan.document_map_artifact_sha256,
            "request_sha256": plan.request_sha256,
            "logical_table_scope_id": plan.logical_table_scope_id,
            "records": [
                {
                    "record_key": record.record_key,
                    "source_form": record.source_form.value,
                    "row_groups": [
                        item.model_dump(mode="json") for item in record.row_groups
                    ],
                    "shared_source_content_ids": record.shared_source_content_ids,
                    **({"owning_text_spans": [
                        span.model_dump(mode="json") for span in record.owning_text_spans
                    ]} if record.owning_text_spans else {}),
                }
                for record in plan.records
            ],
            "context_row_groups": [
                {
                    "role": item.role.value,
                    "row_group": item.row_group.model_dump(mode="json"),
                }
                for item in plan.context_row_groups
            ],
        }
    )


def _merge_adjacent_context_groups(
    values: tuple[SourceRequirementContextRowGroupV1, ...],
) -> tuple[SourceRequirementContextRowGroupV1, ...]:
    merged: list[SourceRequirementContextRowGroupV1] = []
    for value in values:
        if (
            merged
            and merged[-1].role is value.role
            and merged[-1].row_group.fragment_id == value.row_group.fragment_id
            and merged[-1].row_group.row_end == value.row_group.row_start
        ):
            previous = merged.pop()
            merged.append(
                SourceRequirementContextRowGroupV1(
                    role=value.role,
                    row_group=SourceRequirementRowGroupV1(
                        fragment_id=value.row_group.fragment_id,
                        row_start=previous.row_group.row_start,
                        row_end=value.row_group.row_end,
                    ),
                    reason_codes=tuple(
                        sorted(set(previous.reason_codes).union(value.reason_codes))
                    ),
                )
            )
        else:
            merged.append(value)
    return tuple(merged)


def _validate_machine_codes(
    value: tuple[str, ...],
    *,
    allow_empty: bool = False,
) -> tuple[str, ...]:
    if not allow_empty and not value:
        raise ValueError("machine codes cannot be empty")
    if value != tuple(sorted(set(value))) or any(
        re.fullmatch(r"[a-z][a-z0-9_]{0,79}", item) is None for item in value
    ):
        raise ValueError("machine codes must be sorted lowercase identifiers")
    return value


def _normalize_boundary_payload(payload: object) -> object:
    if not isinstance(payload, dict):
        return payload
    normalized = dict(payload)
    diagnostics = normalized.get("diagnostic_codes")
    if isinstance(diagnostics, list):
        normalized["diagnostic_codes"] = sorted(
            {item for item in diagnostics if isinstance(item, str)}
        )
    records = normalized.get("records")
    if isinstance(records, list):
        normalized_records = []
        for value in records:
            if not isinstance(value, dict):
                normalized_records.append(value)
                continue
            item = dict(value)
            shared = item.get("shared_source_content_ids")
            if isinstance(shared, list):
                item["shared_source_content_ids"] = list(
                    dict.fromkeys(entry for entry in shared if isinstance(entry, str))
                )
            normalized_records.append(item)
        normalized["records"] = normalized_records
    context = normalized.get("context_row_groups")
    if isinstance(context, list):
        normalized_context = []
        for value in context:
            if not isinstance(value, dict):
                normalized_context.append(value)
                continue
            item = dict(value)
            reasons = item.get("reason_codes")
            if isinstance(reasons, list):
                item["reason_codes"] = sorted(
                    {entry for entry in reasons if isinstance(entry, str)}
                )
            normalized_context.append(item)
        normalized["context_row_groups"] = normalized_context
    return normalized


def _normalize_classification_payload(payload: object) -> object:
    if not isinstance(payload, dict):
        return payload
    normalized = dict(payload)
    diagnostics = normalized.get("diagnostic_codes")
    if isinstance(diagnostics, list):
        normalized["diagnostic_codes"] = sorted(
            {item for item in diagnostics if isinstance(item, str)}
        )
    decisions = normalized.get("decisions")
    if isinstance(decisions, list):
        normalized_decisions = []
        for value in decisions:
            if not isinstance(value, dict):
                normalized_decisions.append(value)
                continue
            item = dict(value)
            kinds = item.get("requirement_kinds")
            if isinstance(kinds, list):
                item["requirement_kinds"] = sorted(
                    {entry for entry in kinds if isinstance(entry, str)}
                )
            reasons = item.get("reason_codes")
            if isinstance(reasons, list):
                item["reason_codes"] = sorted(
                    {entry for entry in reasons if isinstance(entry, str)}
                )
            normalized_decisions.append(item)
        normalized["decisions"] = normalized_decisions
    return normalized
