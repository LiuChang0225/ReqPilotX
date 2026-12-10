"""Structured stage result and receipt digests."""
from dataclasses import dataclass, field
import re
from typing import Any, Mapping

from reqpilotx_server.application.agent_workflow.extraction_runtime import AgentExtractionStage
from reqpilotx_server.application.agent_workflow.source_requirement_baseline import canonical_json_sha256 as canonical_sha256

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class CanonicalStageTransportResult:
    stage: AgentExtractionStage
    structured_output: Mapping[str, Any]
    output_schema_sha256: str
    response_sha256: str
    tool_receipt_sha256: str
    runtime_thread_id: str
    runtime_turn_id: str
    tool_activity_summary: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if (
            not _SHA256_PATTERN.fullmatch(self.output_schema_sha256)
            or not _SHA256_PATTERN.fullmatch(self.response_sha256)
            or not _SHA256_PATTERN.fullmatch(self.tool_receipt_sha256)
            or not self.runtime_thread_id.strip()
            or not self.runtime_turn_id.strip()
        ):
            raise ValueError("canonical stage transport receipt is incomplete")
        if self.response_sha256 != canonical_sha256(dict(self.structured_output)):
            raise ValueError("canonical stage response digest drifted")
