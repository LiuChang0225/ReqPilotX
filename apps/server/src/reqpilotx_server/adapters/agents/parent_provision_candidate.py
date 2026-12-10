"""Structured parent-provision decision returned by an Agent."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from reqpilotx_server.application.agent_workflow.d3_parent_provision_attestation import D3_PARENT_PROVISION_DECISION_CANDIDATE_SCHEMA_VERSION
from reqpilotx_server.application.agent_workflow.extraction_runtime import AgentKitIdentityV1
from reqpilotx_server.application.agent_workflow.d3_parent_provisions import ParentProvisionEntryV3, ParentProvisionStatus, parent_provision_decision_sha256


class _StrictFrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class D3ParentProvisionDecisionCandidateV1(_StrictFrozenModel):
    """Runner wire output; professional policy identity is Host-injected later."""

    schema_version: Literal["d3-parent-provision-decision-candidate/v1"] = (
        D3_PARENT_PROVISION_DECISION_CANDIDATE_SCHEMA_VERSION
    )
    run_id: str = Field(pattern=r"^agent-run-[0-9a-f]{32}$")
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    kit_identity: AgentKitIdentityV1
    predecessor_d2_artifact_id: str = Field(pattern=r"^agent-artifact-[0-9a-f]{32}$")
    predecessor_d2_artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: ParentProvisionStatus
    declared_logical_object_ids: tuple[str, ...] = Field(
        default=(),
        max_length=8192,
    )
    unresolved_logical_object_ids: tuple[str, ...] = Field(
        default=(),
        max_length=8192,
    )
    entries: tuple[ParentProvisionEntryV3, ...] = Field(
        default=(),
        max_length=65536,
    )
    diagnostic_codes: tuple[str, ...] = Field(default=(), max_length=256)

    @field_validator(
        "declared_logical_object_ids",
        "unresolved_logical_object_ids",
    )
    @classmethod
    def validate_scope_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)) or any(not item.strip() for item in value):
            raise ValueError("D3 candidate scopes must be unique and non-empty")
        return value

    @field_validator("diagnostic_codes")
    @classmethod
    def validate_diagnostics(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if value != tuple(sorted(set(value))) or any(
            re.fullmatch(r"[A-Z][A-Z0-9_]{0,119}", item) is None for item in value
        ):
            raise ValueError("D3 candidate diagnostics must be sorted machine codes")
        return value

    @model_validator(mode="after")
    def validate_decision_shape(self) -> D3ParentProvisionDecisionCandidateV1:
        if set(self.declared_logical_object_ids) & set(
            self.unresolved_logical_object_ids
        ):
            raise ValueError("declared and unresolved D3 candidate scopes overlap")
        if tuple(entry.source_order for entry in self.entries) != tuple(
            range(len(self.entries))
        ):
            raise ValueError("D3 candidate entries require contiguous source order")
        if len({entry.parent_provision_id for entry in self.entries}) != len(
            self.entries
        ):
            raise ValueError("D3 candidate parent provision IDs must be unique")
        if self.status is ParentProvisionStatus.COMPLETE and (
            self.unresolved_logical_object_ids or self.diagnostic_codes
        ):
            raise ValueError("COMPLETE D3 candidate cannot hide unresolved scope")
        if self.status is ParentProvisionStatus.PARTIAL and not (
            self.unresolved_logical_object_ids or self.diagnostic_codes
        ):
            raise ValueError("PARTIAL D3 candidate requires explicit diagnostics")
        return self

    @property
    def decision_sha256(self) -> str:
        return parent_provision_decision_sha256(
            run_id=self.run_id,
            source_sha256=self.source_sha256,
            kit_identity=self.kit_identity,
            predecessor_d2_artifact_id=self.predecessor_d2_artifact_id,
            predecessor_d2_artifact_sha256=self.predecessor_d2_artifact_sha256,
            status=self.status,
            declared_logical_object_ids=self.declared_logical_object_ids,
            unresolved_logical_object_ids=self.unresolved_logical_object_ids,
            entries=self.entries,
            diagnostic_codes=self.diagnostic_codes,
        )
