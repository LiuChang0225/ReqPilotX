"""Durable orchestration of SourceItem jobs for an existing Document Map.

The queue stores operational state; source evidence and driver checkpoints use
the existing ObjectStore.  This module does not classify or rewrite source items.
"""

from __future__ import annotations

from reqpilotx_server.resource_paths import development_path

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from reqpilotx_server.application.errors import ApplicationError
from reqpilotx_server.application.transport import ResponseSink
from reqpilotx_server.ports.job_queue import DurableJob

DOCUMENT_MAP_JOB_KIND = "agent.document-map"
ROOT = development_path()


class DocumentMapStartRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["document-map-start-request/v1"] = (
        "document-map-start-request/v1"
    )
    command_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    resume_job_id: str | None = Field(default=None, pattern=r"^job-[0-9a-f]{32}$")
    timeout_seconds: int = Field(default=1200, ge=60, le=7200)
    auto_source_items: bool = False


class SourceItemDocumentStartRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_artifact_id: str = Field(min_length=1, max_length=200)
    expected_document_map_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def _document_map_scopes(document_map):
    text_ids = [node.node_id for node in document_map.nodes if any(content.text.strip() for content in node.source_content)]
    tables = [table.scope_id for table in document_map.logical_tables]
    image_ids = [node.node_id for node in document_map.nodes
                 if any(anchor.anchor_kind in {"IMAGE", "FIGURE"} for anchor in node.source_anchors)]
    return text_ids, tables, image_ids


def document_map_scope_ids(document_map) -> list[str]:
    text_ids, tables, image_ids = _document_map_scopes(document_map)
    return [*(f"text:{node_id}" for node_id in text_ids), *tables, *(f"image:{node_id}" for node_id in image_ids)]


def remaining_document_map_scope_ids(document_map, baseline, table_previews) -> set[str]:
    from reqpilotx_server.application.agent_workflow.source_item_visual import (
        SourceItemVisualError,
        build_source_item_image_scope_packet,
        image_node_table_scope_ids,
    )

    _, _, image_ids = _document_map_scopes(document_map)
    covered = set(baseline.covered_scope_ids)
    remaining = set(document_map_scope_ids(document_map)) - covered
    for node_id in image_ids:
        scope = f"image:{node_id}"
        if scope not in remaining:
            continue
        related = set(image_node_table_scope_ids(document_map, node_id))
        if not related or not related.issubset(covered):
            continue
        try:
            packet = build_source_item_image_scope_packet(document_map, node_id=node_id,
                baseline=baseline, table_previews=table_previews)
        except SourceItemVisualError:
            continue
        if not packet["images"] and packet.get("table_image_relations"):
            remaining.remove(scope)
    return remaining


def start_document_source_items(
    project_id: str,
    document_id: str,
    payload: SourceItemDocumentStartRequestV1,
    response: ResponseSink,
) -> dict[str, Any]:
    from reqpilotx_server.application.agent_workflow.native_structure_bridge import (
        get_native_structure_reference,
    )
    from reqpilotx_server.application.agent_workflow.source_requirement_reference_bridge import (
        _load_effective_reference,
    )
    from reqpilotx_server.application.agent_workflow.source_requirement_jobs import (
        SourceItemTextBaselineStartRequestV1,
        SourceRequirementBaselineStartRequestV1,
        start_source_item_text_baseline,
        start_source_requirement_baseline,
    )
    from reqpilotx_server.application.agent_workflow.source_item_image_jobs import SourceItemImagesStartRequestV1, start_source_item_images
    from reqpilotx_server.application.agent_workflow.source_item_visual import image_node_table_scope_ids

    reference = get_native_structure_reference(project_id, document_id, response)
    if (
        reference["source_sha256"] != payload.expected_source_sha256
        or reference["artifact_id"] != payload.expected_artifact_id
    ):
        raise ApplicationError(
            status_code=409,
            detail={
                "code": "document_source_items_map_changed",
                "message": "The source or Document Map changed before extraction.",
            },
        )
    bundle = _load_effective_reference(
        project_id=project_id,
        document_id=document_id,
        source_sha256=payload.expected_source_sha256,
    )
    document_map = bundle["document_map"]
    if payload.expected_document_map_sha256 and document_map.artifact_sha256 != payload.expected_document_map_sha256:
        raise ApplicationError(status_code=409, detail="已校验的文档结构已改变，请刷新后继续。")
    covered = set(bundle["baseline"].covered_scope_ids)
    text_ids, tables, image_ids = _document_map_scopes(document_map)
    expected = document_map_scope_ids(document_map)
    missing_nodes = [node_id for node_id in text_ids if f"text:{node_id}" not in covered]
    jobs = []
    table_jobs = {}
    for index in range(0, len(missing_nodes), 32):
        jobs.append(
            start_source_item_text_baseline(
                project_id,
                document_id,
                SourceItemTextBaselineStartRequestV1(
                    command_id=f"{payload.command_id}:text:{index // 32 + 1}",
                    expected_source_sha256=payload.expected_source_sha256,
                    expected_artifact_id=payload.expected_artifact_id,
                    node_ids=tuple(missing_nodes[index : index + 32]),
                ),
                response,
            )
        )
    for scope in tables:
        if scope not in covered:
            job = start_source_requirement_baseline(
                project_id,
                document_id,
                SourceRequirementBaselineStartRequestV1(
                    command_id=f"{payload.command_id}:table:{_digest(scope)[:16]}",
                    expected_source_sha256=payload.expected_source_sha256,
                    expected_artifact_id=payload.expected_artifact_id,
                    logical_table_scope_id=scope,
                ),
                response,
            )
            jobs.append(job)
            if job.get("job_id"):
                table_jobs[scope] = job["job_id"]
    missing_images = [node_id for node_id in image_ids if f"image:{node_id}" not in covered]
    for index in range(0, len(missing_images), 32):
        selected = tuple(missing_images[index:index + 32])
        related = {scope for node_id in selected for scope in image_node_table_scope_ids(document_map, node_id)} if table_jobs else set()
        job = start_source_item_images(project_id, document_id,
            SourceItemImagesStartRequestV1(command_id=f"{payload.command_id}:image:{index // 32 + 1}",
                expected_source_sha256=payload.expected_source_sha256, expected_artifact_id=payload.expected_artifact_id,
                node_ids=selected, dependency_job_ids=tuple(table_jobs[scope] for scope in sorted(related & table_jobs.keys()))), response)
        if job.get("job_id"):
            jobs.append(job)
        elif job.get("status") == "SOURCE_ALREADY_OWNED_BY_TABLE":
            covered.update(set(job["covered_image_scope_ids"]) & {f"image:{node_id}" for node_id in selected})
    return {
        "schema_version": "document-source-items-start/v1",
        "status": "QUEUED" if jobs else "CURRENT_SCOPES_PROCESSED",
        "source_sha256": payload.expected_source_sha256,
        "document_map_artifact_id": document_map.artifact_id,
        "baseline_sha256": bundle["baseline"].artifact_sha256,
        "expected_scope_ids": expected,
        "already_covered_scope_ids": sorted(set(expected) & covered),
        "remaining_scope_ids": sorted(set(expected) - covered),
        "jobs": jobs,
    }


def _container():
    from reqpilotx_server.application.runtime import RUNTIME_STATE

    value = RUNTIME_STATE.container
    if (
        value is None
        or value.jobs is None
        or value.agent_structure_loop_repository is None
    ):
        raise ApplicationError(
            status_code=503,
            detail={
                "code": "document_map_runtime_unavailable",
                "message": "Document Map requires the durable PostgreSQL runtime.",
            },
        )
    return value


def _projection(job: DurableJob | None) -> dict[str, Any]:
    if job is None:
        return {"schema_version": "document-map-job-status/v1", "status": "NOT_STARTED"}
    return {
        "schema_version": "document-map-job-status/v1"
        if job.kind == DOCUMENT_MAP_JOB_KIND
        else "agent-workflow-job-status/v1",
        "kind": job.kind,
        "job_id": job.job_id,
        "status": job.status.value,
        "attempts": job.attempts,
        "source_sha256": job.payload.get("source_sha256"),
        "run_id": job.payload.get("run_id"),
        "progress": job.progress,
        "result": job.result,
        "error_code": job.error_code,
        "error_message": job.error_message,
    }






def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
