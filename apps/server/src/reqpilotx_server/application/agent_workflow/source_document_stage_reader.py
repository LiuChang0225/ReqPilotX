"""Read retained native drafts through the same source workbench as working results."""

from reqpilotx_server.application.agent_workflow import source_document_loop_jobs as tasks
from reqpilotx_server.application.agent_workflow.source_document_stages import read_workbench_stage
from reqpilotx_server.application.agent_workflow.source_item_review_context import project_review_context
from reqpilotx_server.application.agent_workflow.source_item_workbench_metadata import project_workbench_metadata
from reqpilotx_server.application.agent_workflow.source_requirement_reference_bridge import (
    project_source_requirement_outline,
    project_source_requirement_record,
)
from reqpilotx_server.application.agent_workflow.source_workbench_projection import (
    project_workbench_reference,
    project_workbench_tables,
)
from reqpilotx_server.application.source_runtime import resolve_source_record_path
from reqpilotx_server.application.errors import ApplicationError
from reqpilotx_server.application.transport import ResponseSink


def _inputs(project_id, document_id, task_id, stage, artifact_sha256, stage_version_id):
    _, root, meta = tasks._raw_existing(project_id, document_id, task_id)
    document = tasks._require_project_document(project_id, document_id)
    try:
        pointer, mapping, baseline, previews, reasoning = read_workbench_stage(
            root, stage, artifact_sha256=artifact_sha256, stage_version_id=stage_version_id,
        )
    except (OSError, ValueError, KeyError) as exc:
        raise ApplicationError(status_code=409, detail="阶段成果不可用或已变化，请同步任务。") from exc
    if mapping.source_sha256 != meta["source_sha256"] or mapping.source_sha256 != tasks._document_source_sha256(document):
        raise ApplicationError(status_code=409, detail="阶段来源不一致。")
    bundle = {"document_map": mapping, "baseline": baseline, "run_receipts": [],
              "manifest": {"authority": "NATIVE_TASK_STAGE"}}
    return pointer, bundle, previews, document, reasoning


def get_stage_reader(project_id: str, document_id: str, task_id: str, stage: str, response: ResponseSink,
                     artifact_sha256: str | None = None, stage_version_id: str | None = None):
    response.headers.update(tasks._no_store_headers())
    pointer, bundle, previews, document, reasoning = _inputs(
        project_id, document_id, task_id, stage, artifact_sha256, stage_version_id,
    )
    mapping, baseline = bundle["document_map"], bundle["baseline"]
    reference = project_workbench_reference(mapping, page_count=document.get("page_count"))
    metadata = project_workbench_metadata(mapping, baseline, table_previews=previews) if baseline else None
    if reasoning:
        assessments = reasoning["assessments"]
        parents = [record for record in baseline.records if record.requirementness == "REQUIREMENT"]
        derived = (reasoning["decomposition"] or {}).get("records", {})
        unit_count = sum(max(1, len(derived.get(record.source_record_id, []))) for record in parents)
        reasoning.update(
            baseline_sha256=baseline.artifact_sha256, baseline_revision=baseline.revision,
            source_sha256=mapping.source_sha256, source_item_count=len(baseline.records),
            requirement_count=len(parents), non_requirement_count=len(baseline.records) - len(parents),
            analysis_unit_count=unit_count, assessed_unit_count=len(assessments["records"]),
            pending_unit_count=unit_count - len(assessments["records"]),
            decomposition_job_id=None, analysis_job_id=None, notices=[], active_jobs=[],
        )
    return {
        "revision_id": pointer["stage_version_id"],
        "artifact_sha256": pointer["artifact_sha256"],
        "source_sha256": mapping.source_sha256,
        "reference": reference,
        "outline": project_source_requirement_outline(bundle, metadata=metadata) if baseline else None,
        "tables": project_workbench_tables(mapping, previews),
        "reasoning": reasoning,
        "review": project_review_context(mapping, baseline, previews, project_id=project_id, document_id=document_id)
        if baseline else None,
        "source_findings": metadata["source_findings"] if metadata else reference["source_findings"],
    }


def get_stage_record(project_id: str, document_id: str, task_id: str, stage: str, source_record_id: str,
                     response: ResponseSink, artifact_sha256: str | None = None, stage_version_id: str | None = None):
    response.headers.update(tasks._no_store_headers())
    _, bundle, previews, document, _ = _inputs(
        project_id, document_id, task_id, stage, artifact_sha256, stage_version_id,
    )
    if not bundle["baseline"]:
        raise ApplicationError(status_code=404, detail="这一阶段尚无原文条目。")
    record = project_source_requirement_record(bundle, source_record_id,
        source_path=resolve_source_record_path(document), table_preview=previews.__getitem__)
    metadata = project_workbench_metadata(bundle["document_map"], bundle["baseline"], table_previews=previews)
    record["record"].update(metadata["numbers"].get(source_record_id, {}))
    return record
