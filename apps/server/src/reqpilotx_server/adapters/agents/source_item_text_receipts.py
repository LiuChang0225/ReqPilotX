from __future__ import annotations

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    model_validator,
)
from reqpilotx_server.application.agent_workflow.source_requirement_baseline import (
    SourceItemTextSliceCandidateV1,
)


NATIVE_SOURCE_ITEM_TEXT_RUNNER_VERSION = "1.1.0"


SOURCE_ITEM_TEXT_BATCH_CANDIDATE_SCHEMA_VERSION = "source-item-text-batch-candidate/v1"


NATIVE_SOURCE_ITEM_TEXT_RECEIPT_SCHEMA_VERSION = (
    "native-source-item-text-run-receipt/v1"
)


class _StrictFrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class SourceItemTextBatchCandidateV1(_StrictFrozenModel):
    schema_version: str = SOURCE_ITEM_TEXT_BATCH_CANDIDATE_SCHEMA_VERSION
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_map_artifact_id: str = Field(pattern=r"^document-map-[0-9a-f]{32}$")
    document_map_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidates: tuple[SourceItemTextSliceCandidateV1, ...] = Field(
        min_length=1, max_length=128
    )

    @model_validator(mode="after")
    def validate_batch(self) -> SourceItemTextBatchCandidateV1:
        scope_ids = tuple(item.scope_id for item in self.candidates)
        if len(scope_ids) != len(set(scope_ids)):
            raise ValueError("source-item text batch scopes must be unique")
        return self


class NativeSourceItemTextRunReceiptV1(_StrictFrozenModel):
    schema_version: str = NATIVE_SOURCE_ITEM_TEXT_RECEIPT_SCHEMA_VERSION
    runner_version: str = NATIVE_SOURCE_ITEM_TEXT_RUNNER_VERSION
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_map_artifact_id: str = Field(pattern=r"^document-map-[0-9a-f]{32}$")
    document_map_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_set_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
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
    scope_count: StrictInt = Field(ge=1)
    scope_ids: tuple[str, ...] = Field(min_length=1, max_length=128)
    source_item_count: StrictInt = Field(ge=0)
    structure_only_span_count: StrictInt = Field(ge=0)
    candidate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    is_human_gold: bool = False
    is_serving_activation_gate: bool = False

    @model_validator(mode="after")
    def validate_receipt(self) -> NativeSourceItemTextRunReceiptV1:
        if self.scope_ids != tuple(sorted(set(self.scope_ids))):
            raise ValueError("native source-item text scope IDs must be sorted")
        if self.visual_page_numbers != tuple(
            sorted(set(self.visual_page_numbers))
        ) or any(page < 1 for page in self.visual_page_numbers):
            raise ValueError("native source-item text visual pages must be sorted")
        return self
