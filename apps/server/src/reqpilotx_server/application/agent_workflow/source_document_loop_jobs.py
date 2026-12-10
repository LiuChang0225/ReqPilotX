"""Run a source document task and persist its validated stage artifacts."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess as subprocess  # Exposed for tests asserting task creation never launches a process.
from tempfile import TemporaryDirectory
import time
from functools import partial
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from reqpilotx_server.adapters.agents.native_task_runtime import (
    NativeLoopToolSpec,
    _write_json,
    native_loop_skill_paths,
)
from reqpilotx_server.adapters.agents.provider_tool_loop import (
    ProviderToolLoopError,
    build_provider_tool_loop_driver,
    is_retryable_provider_transport_failure,
    provider_loop_ready,
    provider_task_supported,
    TRANSPORT_KIND,
    verified_provider_terminal_state,
)
from reqpilotx_server.application.agent_workflow.native_loop_tools import NativeLoopToolHost
from reqpilotx_server.application.agent_workflow.native_loop_progress import native_tool_activity
from reqpilotx_server.application.agent_workflow.source_evidence_lookup import evidence_search_spec, lookup_frozen_evidence
from reqpilotx_server.application.agent_workflow.source_document_item_batches import (
    next_source_item_batch,
    run_source_item_batches,
)
from reqpilotx_server.application.agent_workflow.source_parser_plan import inspect_source_parser
from reqpilotx_server.application.agent_workflow.source_ir_audit import audit_source_ir, source_ir_audit_receipt_path
from reqpilotx_server.application.agent_workflow.source_pipeline import (
    PHASE_BY_OPERATION,
    reject_failed_agent_attempt,
    source_pipeline_outcome,
)
from reqpilotx_server.application.agent_workflow.native_loop_workspace import (
    export_registered_knowledge,
)
from reqpilotx_server.application.agent_workflow.native_source_graph import (
    EXTRACTION_JOB_KIND,
    load_native_source_graph,
    seal_native_source_graph,
)
from reqpilotx_server.application.agent_workflow.native_structure_bridge import (
    _document_source_sha256,
    _no_store_headers,
    _require_project_document,
)
from reqpilotx_server.application.agent_workflow.source_item_loop_jobs import (
    ACTIVE,
    ENTRYPOINT,
    LoopControlRequestV1,
    LoopResumeRequestV1,
    LoopSteerRequestV1,
    _existing,
    _locked,
    _portable,
    _read,
    _task_root,
    get_source_item_loop_events,
)
from reqpilotx_server.application.agent_workflow.source_item_agent_jobs import (
    _container,
    _source_context,
    _write_private,
)
from reqpilotx_server.application.agent_workflow.source_requirement_baseline import (
    canonical_json_sha256,
)
from reqpilotx_server.application.errors import ApplicationError
from reqpilotx_server.application.source_runtime import resolve_source_record_path
from reqpilotx_server.application.transport import ResponseSink
from reqpilotx_server.ports.job_queue import NonRetryableJobError


SCHEMA = "source-document-loop-task/v1"


class SourceDocumentLoopStartV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str = Field(min_length=1, max_length=160)
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    goal: str = Field(min_length=1, max_length=12000)
    origin: Literal["USER_REQUEST", "AGENT_SELF_REVIEW"] = "USER_REQUEST"
    analysis_mode: Literal["AUTO", "SKIP"] = "AUTO"
    full_workflow: bool = Field(default=False, exclude_if=lambda value: not value)
    require_map_confirmation: bool = False
    model_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$", exclude_if=lambda value: value is None)


def _raw_existing(project_id, document_id, task_id):
    container, root, meta = _existing(project_id, document_id, task_id)
    if meta.get("job_kind") != EXTRACTION_JOB_KIND:
        raise ApplicationError(
            status_code=404, detail="当前文档没有这个原文件提取任务。"
        )
    return container, root, meta


def _head(root):
    path = root / "workspace/review/workspace-manifest.json"
    return _read(path) if path.exists() else None


def saved_source_pins(root):
    """Identify the exact working review or paired staged artifacts in this task."""
    head = _head(root)
    if head is not None:
        if canonical_json_sha256({k: v for k, v in head.items() if k != "review_sha256"}) != head["review_sha256"]:
            raise ValueError("Saved review identity changed")
        current = head["current"]
        return {key: current[key] for key in ("document_map_sha256", "baseline_sha256")}
    from reqpilotx_server.application.agent_workflow.source_document_stages import read_stage, stage_index

    stages = stage_index(root)
    pins = {"document_map_sha256": None, "baseline_sha256": None}
    if "MAP" in stages:
        pointer, _ = read_stage(root, "MAP")
        pins["document_map_sha256"] = pointer["artifact_sha256"]
    if "ITEMS" in stages:
        pointer, _ = read_stage(root, "ITEMS")
        pins["baseline_sha256"] = pointer["artifact_sha256"]
    return pins


def _completion_workflow(meta):
    return bool(meta.get("request", {}).get("full_workflow") or meta.get("workflow_continuation"))


def _public(container, root, meta):
    job = (
        container.jobs.get(meta["latest_job_id"]) if meta.get("latest_job_id") else None
    )
    runtime_path = root / "runtime/run-state.json"
    runtime = _read(runtime_path) if runtime_path.exists() else {}
    supported = provider_task_supported(meta, runtime)
    head = _head(root)
    status = job.status.value if job else "PREPARING"
    non_cancellable = bool(job and job.progress.get("non_cancellable"))
    from reqpilotx_server.application.agent_workflow.source_document_stages import stage_inventory, public_stage
    inventory = stage_inventory(root)
    stages = inventory['current']
    confirmed = _read(root / "map-confirmation.json") if (root / "map-confirmation.json").exists() else {}
    confirmation_required = bool(meta.get("request", {}).get("require_map_confirmation") and stages.get("MAP")
        and confirmed.get("map_sha256") != stages["MAP"]["artifact_sha256"])
    workflow = None
    if _completion_workflow(meta):
        phase_path = root / "workflow-phase.json"
        workflow = (job.result or {}).get("workflow") if status == "SUCCEEDED" else None
        if workflow is None:
            phase = _read(phase_path)["phase"] if phase_path.is_file() else "PARSER"
            workflow = {"phase": "STRUCTURE" if confirmation_required else phase, "complete": False}
        audit_summary = root / "source-ir-audit-summary.json"
        if workflow["phase"] == "PARSER" and status != "SUCCEEDED" and audit_summary.is_file():
            audit = _read(audit_summary)
            if audit["source_sha256"] == meta["source_sha256"]:
                workflow = {**workflow, "source_ir_pages_checked": audit["pages_checked"],
                            "source_ir_unreadable_pages": audit["unreadable_pages"]}
    return {
        "schema_version": SCHEMA,
        "stages": [public_stage(item) for item in stages.values()],
        "retained_stages": [public_stage(item) for item in inventory['retained']],
        "analysis_policy": meta.get("analysis_policy"),
        "requested_model_id": meta.get("request", {}).get("model_id"),
        "map_confirmation_required": confirmation_required,
        **({"workflow": workflow} if workflow else {}),
        "task_id": meta["task_id"],
        "goal": meta.get("request", {}).get("goal", ""),
        "updated_at": job.updated_at.isoformat() if job else None,
        "job_id": job.job_id if job else None,
        "job_status": status,
        "runtime_status": runtime.get("status", "NOT_STARTED"),
        "thread_id": runtime.get("thread_id"),
        "turn_id": runtime.get("turn_id"),
        "source_sha256": meta["source_sha256"],
        "origin": meta["origin"],
        "working_baseline_sha256": head["current"]["baseline_sha256"] if head else None,
        "review_sha256": head["review_sha256"] if head else None,
        "progress": job.progress if job else {},
        "result": job.result if job and status == "SUCCEEDED" else None,
        "business_status": (job.result or {}).get("status")
        if job and status == "SUCCEEDED"
        else None,
        "error_code": job.error_code if job else "",
        "error_message": job.error_message if job else "",
        "can_steer": supported and not (status in ACTIVE and non_cancellable),
        "can_interrupt": status in ACTIVE and not non_cancellable,
        "can_resume": supported and status not in ACTIVE,
        "is_human_accepted": False,
        "prior_answers_provided": False,
        "plugin_bundle_sha256": meta["plugin_bundle_sha256"],
        "configured_plugin_bundle_sha256": meta.get("active_plugin_bundle_sha256")
        or meta["plugin_bundle_sha256"],
        "active_capability_epoch_id": (runtime.get("capability_epoch") or {}).get(
            "epoch_id"
        ),
        "configured_capability_epoch_id": (meta.get("capability_epoch") or {}).get(
            "epoch_id"
        ),
    }


def _enqueue(container, root, meta, *, command_id, goal, origin):
    identity = canonical_json_sha256(
        {
            "task_id": meta["task_id"],
            "command_id": command_id,
            "goal": goal,
            "origin": origin,
        }
    )
    existing = container.jobs.get_by_idempotency(
        kind=EXTRACTION_JOB_KIND, idempotency_key=identity
    )
    if existing:
        return existing
    graph = load_native_source_graph(
        meta["project_id"],
        meta["document_id"],
        meta["source_sha256"],
        container=container,
    )
    baseline_sha, map_sha, graph_predecessor = None, None, None
    if graph is not None:
        _, bundle, _, _ = _source_context(meta["project_id"], meta["document_id"], ())
        baseline_sha = bundle["baseline"].artifact_sha256
        map_sha = bundle["document_map"].artifact_sha256
        publication = getattr(graph, "publication", None)
        if not publication:
            raise ValueError(
                "Current source graph lacks its actual publication pointer"
            )
        graph_predecessor = {
            "graph_pointer": publication["graph_pointer"],
            "artifact_sha256": graph["artifact_sha256"],
            "review_sha256": graph["host_verification"]["review"]["review_sha256"],
            "baseline_sha256": baseline_sha,
            "document_map_sha256": map_sha,
        }
        try:
            _require_review_predecessor(root, graph_predecessor)
        except ValueError as exc:
            raise ApplicationError(
                status_code=409,
                detail="当前任务的 review 未包含最新应用版本；已保留现有结果，未启动 Agent。",
            ) from exc
    repository = getattr(container, "agent_structure_loop_repository", None)
    structure_head = (
        repository.get_working_revision_head(
            project_id=meta["project_id"],
            document_id=meta["document_id"],
            source_sha256=meta["source_sha256"],
        )
        if repository is not None
        else None
    )
    job = container.jobs.enqueue(
        kind=EXTRACTION_JOB_KIND,
        aggregate_type="sor-document",
        aggregate_id=meta["document_id"],
        idempotency_key=identity,
        priority=24,
        max_attempts=1,
        payload={
            "application_entrypoint": ENTRYPOINT,
            "project_id": meta["project_id"],
            "document_id": meta["document_id"],
            "source_sha256": meta["source_sha256"],
            "task_id": meta["task_id"],
            "command_id": command_id,
            "goal": goal,
            "origin": origin,
            "phase": "REVIEW" if graph is not None else "INITIAL_SOURCE",
            "baseline_sha256": baseline_sha,
            "document_map_artifact_sha256": map_sha,
            "native_graph_predecessor": graph_predecessor,
            "structure_head_revision_sha256": structure_head.revision_sha256
            if structure_head
            else None,
            "operation_namespace": "working",
            "publication_mode": "WORKING_PROPOSAL",
            "capability_epoch": meta.get("capability_epoch"),
            **(
                {
                    "plugin_bundle_sha256": meta.get(
                        "active_plugin_bundle_sha256"
                    )
                    or meta.get("plugin_bundle_sha256")
                }
                if meta.get("active_plugin_bundle_sha256")
                or meta.get("plugin_bundle_sha256")
                else {}
            ),
        },
    )
    meta["latest_job_id"] = job.job_id
    _write_json(root / "task.json", meta)
    return job


def _require_review_predecessor(root, predecessor):
    """A retained task must descend from the actual published source graph."""
    review = root / "workspace/review"
    head, seen = _head(root), set()
    graph_found, baseline_found = False, False
    while head and head["review_sha256"] not in seen:
        digest = head["review_sha256"]
        if (
            canonical_json_sha256(
                {k: v for k, v in head.items() if k != "review_sha256"}
            )
            != digest
        ):
            raise ValueError("Review history changed before publication continuation")
        seen.add(digest)
        graph_found |= digest == predecessor["review_sha256"]
        current = head["current"]
        baseline_found |= (
            current["baseline_sha256"] == predecessor["baseline_sha256"]
            and current["document_map_sha256"] == predecessor["document_map_sha256"]
        )
        previous = head.get("predecessor_review_sha256")
        head = _read(review / "reviews" / (previous + ".json")) if previous else None
    if not graph_found or not baseline_found:
        raise ValueError(
            "Task review does not contain the actual application predecessor; preserve external revisions before continuing"
        )


def _record_review_feedback(root, entries):
    head = _head(root)
    if head is None:
        return None
    # The original authorization is already bound to the task. Later steering is review feedback.
    pending = [entry for index, entry in enumerate(entries) if not entry.get("review_recorded")
               and not (index == 0 and entry["status"] == "INCLUDED_IN_GOAL" and not entry.get("source_item_ids"))]
    if not pending:
        return None
    baseline_sha256 = head["current"]["baseline_sha256"]

    def key(entry):
        return (entry["origin"], entry["text"], tuple(sorted(entry.get("source_item_ids", []))))

    known = {key(item): item["feedback_id"] for item in head.get("feedback", [])
             if item.get("bound_baseline_sha256") == baseline_sha256}
    by_key = {}
    for entry in pending:
        item = {"origin": "USER" if entry["origin"] == "USER_REQUEST" else "AGENT_SELF_REVIEW",
                "text": entry["text"], "source_item_ids": entry.get("source_item_ids", [])}
        by_key.setdefault(key(item), {"item": item, "entries": []})["entries"].append(entry)
    new_items = {value: group["item"] for value, group in by_key.items() if value not in known}
    result = None
    if new_items:
        path = root / ("host-feedback-" + uuid4().hex + ".json")
        _write_json(path, {"expected_review_sha256": head["review_sha256"], "feedback": list(new_items.values())})
        result = _portable(root, "review-feedback", review_dir=root / "workspace/review", input=path)
        known.update(zip(new_items, result["added_feedback_ids"], strict=True))
    for value, group in by_key.items():
        for entry in group["entries"]:
            entry.update(review_recorded=True, feedback_id=known[value])
    return result


def start_source_document_loop(
    project_id: str,
    document_id: str,
    payload: SourceDocumentLoopStartV1,
    response: ResponseSink,
):
    response.headers.update(_no_store_headers())
    container = _container()
    document = _require_project_document(project_id, document_id)
    if _document_source_sha256(document) != payload.expected_source_sha256:
        raise ApplicationError(status_code=409, detail="上传的原文件版本已改变。")
    if not provider_loop_ready(container.settings):
        raise ApplicationError(status_code=503, detail="自主 Agent 运行环境尚未配置。")
    task_id = (
        "loop-"
        + canonical_json_sha256(
            {
                "mode": "RAW_SOURCE",
                "project_id": project_id,
                "document_id": document_id,
                **payload.model_dump(mode="json"),
            }
        )[:32]
    )
    root = _task_root(container, project_id, document_id, task_id)
    if (root / "task.json").exists():
        return _public(container, root, _read(root / "task.json"))
    if 'require_map_confirmation' not in payload.model_fields_set:
        # Replaying an old omitted-policy creation command must find its original
        # task, whose request hash was formed under the former True default.
        legacy_task_id='loop-'+canonical_json_sha256({
            'mode':'RAW_SOURCE','project_id':project_id,'document_id':document_id,
            **payload.model_dump(mode='json'),'require_map_confirmation':True})[:32]
        legacy_root=_task_root(container,project_id,document_id,legacy_task_id)
        if (legacy_root/'task.json').exists():
            return _public(container,legacy_root,_read(legacy_root/'task.json'))
    if (
        load_native_source_graph(
            project_id, document_id, payload.expected_source_sha256, container=container
        )
        is not None
    ):
        raise ApplicationError(
            status_code=409,
            detail="当前原文件已经形成工作图谱，请继续原任务或使用已有版本修订入口。",
        )
    repository = getattr(container, "agent_structure_loop_repository", None)
    if (
        repository is not None
        and repository.get_working_revision_head(
            project_id=project_id,
            document_id=document_id,
            source_sha256=payload.expected_source_sha256,
        )
        is not None
    ):
        raise ApplicationError(
            status_code=409,
            detail="当前文档已有原文结构工作版，请使用同源版本修订入口。",
        )
    latest = container.jobs.get_latest(
        kind=EXTRACTION_JOB_KIND,
        aggregate_type="sor-document",
        aggregate_id=document_id,
    )
    if (
        latest
        and latest.status.value in ACTIVE
        and latest.payload.get("task_id") != task_id
    ):
        raise ApplicationError(
            status_code=409,
            detail={
                "message": "当前原文件已有执行中的自主任务。",
                "task_id": latest.payload.get("task_id"),
            },
        )
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _locked(root):
        if (root / "task.json").exists():
            return _public(container, root, _read(root / "task.json"))
        if (root / "workspace").exists() or (root / "plugin").exists():
            raise ApplicationError(
                status_code=409,
                detail="这个任务的准备过程未完成，保留现场供恢复；请勿重复覆盖。",
            )
        return _prepare_source_document_loop(
            container, root, task_id, project_id, document_id, document, payload
        )


def _prepare_source_document_loop(
    container,
    root: Path,
    task_id: str,
    project_id: str,
    document_id: str,
    document: dict,
    payload: SourceDocumentLoopStartV1,
):
    workspace = root / "workspace"
    (workspace / "source").mkdir(parents=True, mode=0o700)
    source = resolve_source_record_path(document).resolve(strict=True)
    source_name = Path(document.get("file_name") or source.name).name
    target = workspace / "source" / source_name
    shutil.copyfile(source, target)
    target.chmod(0o600)
    if (
        hashlib.sha256(target.read_bytes()).hexdigest()
        != payload.expected_source_sha256
    ):
        raise ValueError("Uploaded source changed while creating the native task")
    from reqpilotx_server.application.agent_workflow.native_loop_capabilities import (
        prepare_native_loop_capability,
    )

    try:
        capability = prepare_native_loop_capability(root, container.settings)
    except (OSError, ValueError) as exc:
        raise ApplicationError(
            status_code=503,
            detail=f"原生任务能力包准备失败：{exc}",
        ) from exc
    from reqpilotx_server.application.knowledge_facts import build_project_knowledge_catalog

    knowledge = workspace / "knowledge"
    knowledge.mkdir(mode=0o700)
    catalog = build_project_knowledge_catalog(project_id)
    from reqpilotx_server.application.agent_workflow.source_document_stages import analysis_policy
    policy = analysis_policy(catalog, payload.analysis_mode)
    _write_json(knowledge / "knowledge-catalog.json", catalog)
    export_registered_knowledge(catalog, knowledge)
    meta = {
        "schema_version": SCHEMA,
        "runtime_kind": TRANSPORT_KIND,
        "job_kind": EXTRACTION_JOB_KIND,
        "task_id": task_id,
        "project_id": project_id,
        "document_id": document_id,
        "source_sha256": payload.expected_source_sha256,
        "source_path": str(target.relative_to(workspace)),
        "origin": payload.origin,
        "plugin_bundle_sha256": capability["bundle_sha256"],
        "plugin_capability_source": capability["capability_source"],
        "engine_core_identity": (capability.get("engine_release") or {}).get(
            "core_identity"
        ),
        "request": payload.model_dump(mode="json"),
        "workflow_version": 3 if payload.full_workflow else 1,
        "analysis_policy": policy,
        "latest_job_id": None,
        "resume_commands": {},
    }
    _write_json(
        workspace / "task-input.json",
        {
            "source": {"path": meta["source_path"], "sha256": meta["source_sha256"]},
            "knowledge_catalog": "knowledge/knowledge-catalog.json",
            "analysis_policy": policy,
            **({"full_workflow": True} if payload.full_workflow else {}),
            "require_map_confirmation": payload.require_map_confirmation,
            "prior_answers_provided": False,
            "review_directory": "review",
            "authority": "HOST_BOUND_UPLOAD_AND_REGISTERED_PROJECT_KNOWLEDGE",
        },
    )
    _write_json(root / "task.json", meta)
    _write_json(
        root / "controls.json",
        {
            "steering": [
                {
                    "command_id": payload.command_id,
                    "text": payload.goal,
                    "origin": payload.origin,
                    "source_item_ids": [],
                    "status": "INCLUDED_IN_GOAL",
                    "review_recorded": False,
                }
            ],
            "interrupt_commands": [],
        },
    )
    _enqueue(
        container,
        root,
        meta,
        command_id=payload.command_id,
        goal=payload.goal,
        origin=payload.origin,
    )
    return _public(container, root, meta)


def get_source_document_loop(
    project_id: str, document_id: str, task_id: str, response: ResponseSink
):
    response.headers.update(_no_store_headers())
    container, root, meta = _raw_existing(project_id, document_id, task_id)
    return _public(container, root, meta)


def get_latest_source_document_loop(
    project_id: str, document_id: str, response: ResponseSink
):
    response.headers.update(_no_store_headers())
    _require_project_document(project_id, document_id)
    container = _container()
    job = container.jobs.get_latest(
        kind=EXTRACTION_JOB_KIND,
        aggregate_type="sor-document",
        aggregate_id=document_id,
    )
    if not job or job.payload.get("project_id") != project_id:
        return {"schema_version": SCHEMA, "task_id": None, "job_status": "NOT_STARTED"}
    _, root, meta = _raw_existing(project_id, document_id, job.payload["task_id"])
    return _public(container, root, meta)


def get_source_document_loop_events(
    project_id: str,
    document_id: str,
    task_id: str,
    response: ResponseSink,
    after: int = 0,
    limit: int = 100,
):
    _raw_existing(project_id, document_id, task_id)
    return get_source_item_loop_events(
        project_id, document_id, task_id, response, after=after, limit=limit
    )


def steer_source_document_loop(
    project_id: str,
    document_id: str,
    task_id: str,
    payload: LoopSteerRequestV1,
    response: ResponseSink,
):
    response.headers.update(_no_store_headers())
    container, root, meta = _raw_existing(project_id, document_id, task_id)
    with _locked(root):
        state_path = root / "runtime/run-state.json"
        if not provider_task_supported(_read(root / "task.json"), _read(state_path) if state_path.is_file() else {}):
            raise ApplicationError(status_code=409, detail="此任务的运行时已移除。请从原文发起新任务。")
        job = container.jobs.get(meta["latest_job_id"])
        if job.status.value in ACTIVE and job.progress.get("non_cancellable"):
            raise ApplicationError(
                status_code=409, detail="正在保存本轮图谱，请在保存后继续反馈。"
            )
        controls = _read(root / "controls.json")
        digest = canonical_json_sha256(payload.model_dump(mode="json"))
        previous = next(
            (
                item
                for item in controls["steering"]
                if item["command_id"] == payload.command_id
            ),
            None,
        )
        if previous:
            if previous.get("request_sha256") != digest:
                raise ApplicationError(
                    status_code=409, detail="相同反馈命令不能更换内容。"
                )
            return _public(container, root, meta)
        if payload.source_item_ids and _head(root) is None:
            from reqpilotx_server.application.agent_workflow.source_document_stages import read_stage

            try:
                _, draft = read_stage(root, "ITEMS")
            except (KeyError, OSError, ValueError) as exc:
                raise ApplicationError(status_code=422, detail="当前没有可核对的条目草稿。") from exc
            if set(payload.source_item_ids) - {item["source_record_id"] for item in draft["records"]}:
                raise ApplicationError(status_code=409, detail="所选条目已改变，请刷新当前草稿后再反馈。")
        entry = {
            "command_id": payload.command_id,
            "text": payload.feedback,
            "origin": payload.origin,
            "source_item_ids": list(payload.source_item_ids),
            "status": "PENDING",
            "review_recorded": False,
            "request_sha256": digest,
        }
        controls["steering"].append(entry)
        _record_review_feedback(root, controls["steering"])
        _write_json(root / "controls.json", controls)
        return _public(container, root, meta)


def interrupt_source_document_loop(
    project_id: str,
    document_id: str,
    task_id: str,
    payload: LoopControlRequestV1,
    response: ResponseSink,
):
    response.headers.update(_no_store_headers())
    container, root, meta = _raw_existing(project_id, document_id, task_id)
    with _locked(root):
        controls = _read(root / "controls.json")
        if payload.command_id not in controls["interrupt_commands"]:
            container.jobs.request_cancel(meta["latest_job_id"])
            controls["interrupt_commands"].append(payload.command_id)
            _write_json(root / "controls.json", controls)
        return _public(container, root, meta)


def resume_source_document_loop(
    project_id: str,
    document_id: str,
    task_id: str,
    payload: LoopResumeRequestV1,
    response: ResponseSink,
):
    return _resume_source_document_loop(project_id, document_id, task_id, payload, response)


def _resume_source_document_loop(
    project_id: str,
    document_id: str,
    task_id: str,
    payload: LoopResumeRequestV1,
    response: ResponseSink,
    *,
    continuation_pins: dict | None = None,
):
    response.headers.update(_no_store_headers())
    container, root, _ = _raw_existing(project_id, document_id, task_id)
    with _locked(root):
        state_path = root / "runtime/run-state.json"
        if not provider_task_supported(_read(root / "task.json"), _read(state_path) if state_path.is_file() else {}):
            raise ApplicationError(status_code=409, detail="此任务的运行时已移除。请从原文发起新任务。")
        meta = _read(root / "task.json")
        latest = container.jobs.get(meta["latest_job_id"])
        if latest and latest.status.value in ACTIVE:
            if latest.payload["command_id"] == payload.command_id:
                return _public(container, root, meta)
            raise ApplicationError(
                status_code=409, detail="任务仍在执行，可补充反馈或先停止。"
            )
        document = _require_project_document(project_id, document_id)
        if _document_source_sha256(document) != meta["source_sha256"]:
            raise ApplicationError(
                status_code=409, detail="原文件已改变，不能恢复到另一份来源。"
            )
        command = payload.model_dump(mode="json")
        if continuation_pins is not None:
            command["continuation"] = continuation_pins
        digest = canonical_json_sha256(command)
        previous = meta["resume_commands"].get(payload.command_id)
        if previous and previous != digest:
            raise ApplicationError(status_code=409, detail="相同恢复命令不能更换目标。")
        if not previous:
            if continuation_pins is not None:
                try:
                    actual = saved_source_pins(root)
                except (KeyError, OSError, ValueError) as exc:
                    raise ApplicationError(status_code=409, detail="无法校验已保存的结构或条目，请重新同步。") from exc
                if any(actual[key] != continuation_pins[key] for key in actual):
                    raise ApplicationError(status_code=409, detail="已保存的结构或工作版刚刚更新，请刷新后继续。")
                if meta.get("request", {}).get("require_map_confirmation"):
                    confirmation = root / "map-confirmation.json"
                    confirmed = _read(confirmation) if confirmation.is_file() else {}
                    if confirmed.get("map_sha256") != actual["document_map_sha256"]:
                        raise ApplicationError(status_code=409, detail="请先核对并确认当前结构版本。")
            controls = _read(root / "controls.json")
            controls["steering"].append(
                {
                    "command_id": payload.command_id,
                    "text": payload.goal,
                    "origin": payload.origin,
                    "source_item_ids": list(payload.source_item_ids),
                    "status": "INCLUDED_IN_GOAL",
                    "review_recorded": False,
                }
            )
            _record_review_feedback(root, controls["steering"])
            _write_json(root / "controls.json", controls)
            meta["resume_commands"][payload.command_id] = digest
            if continuation_pins is not None:
                meta["workflow_continuation"] = True
                phase_path = root / "workflow-phase.json"
                previous_phase = _read(phase_path).get("phase") if phase_path.is_file() else None
                if previous_phase in {None, "PARSER", "STRUCTURE"}:
                    from reqpilotx_server.application.agent_workflow.source_document_stages import read_stage, stage_index

                    phase = "DECOMPOSITION" if actual["baseline_sha256"] else "SOURCE_ITEMS"
                    if "MAP" in stage_index(root):
                        _, saved_map = read_stage(root, "MAP")
                        if saved_map.get("evidence_state") == "INSUFFICIENT":
                            phase = "STRUCTURE"
                    _write_json(phase_path, {"phase": phase})
            _write_json(root / "task.json", meta)
        _enqueue(
            container,
            root,
            meta,
            command_id=payload.command_id,
            goal=payload.goal,
            origin=payload.origin,
        )
        return _public(container, root, meta)


class MapConfirmationV1(LoopControlRequestV1):
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_map_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def get_source_document_stage(project_id: str, document_id: str, task_id: str,
        stage: str, response: ResponseSink, offset: int = 0, limit: int = 100,
        artifact_sha256: str | None = None, stage_version_id: str | None = None):
    from reqpilotx_server.application.agent_workflow.source_document_stages import (
        STAGE_NAMES,
        public_stage,
        read_stage,
        stage_rows,
    )

    response.headers.update(_no_store_headers())
    _, root, meta = _raw_existing(project_id, document_id, task_id)
    if stage not in STAGE_NAMES or offset < 0 or not 1 <= limit <= 100:
        raise ApplicationError(status_code=400, detail="阶段或分页参数无效。")
    try:
        pointer, artifact = read_stage(root, stage, artifact_sha256=artifact_sha256,
            stage_version_id=stage_version_id)
    except (ValueError, OSError) as exc:
        raise ApplicationError(status_code=409, detail="阶段成果不可用或已变化，请同步任务。") from exc
    if pointer["source_sha256"] != meta["source_sha256"]:
        raise ApplicationError(status_code=409, detail="阶段来源不一致。")
    rows = stage_rows(stage, artifact)
    return {**public_stage(pointer), "stage": stage, "source_sha256": meta["source_sha256"], "artifact_sha256": pointer["artifact_sha256"],
        "total": len(rows), "offset": offset, "rows": rows[offset:offset+limit],
        "next_offset": offset+limit if offset+limit < len(rows) else None,
        "status": "DRAFT", "human_acceptance": "NOT_CLAIMED"}


def confirm_source_document_map(project_id: str, document_id: str, task_id: str,
        payload: MapConfirmationV1, response: ResponseSink):
    response.headers.update(_no_store_headers())
    container, root, meta = _raw_existing(project_id, document_id, task_id)
    from reqpilotx_server.application.agent_workflow.source_document_stages import read_stage
    with _locked(root):
        document = _require_project_document(project_id, document_id)
        if payload.expected_source_sha256 != meta["source_sha256"] or _document_source_sha256(document) != meta["source_sha256"]:
            raise ApplicationError(status_code=409, detail="原文件已变化，请核对当前来源。")
        pointer, _ = read_stage(root, "MAP")
        if pointer["artifact_sha256"] != payload.expected_map_sha256:
            raise ApplicationError(status_code=409, detail="结构已更新，请查看新结构后再确认。")
        _write_json(root / "map-confirmation.json", {"source_sha256": meta["source_sha256"],
            "map_sha256": payload.expected_map_sha256, "command_id": payload.command_id,
            "scope": "STRUCTURE_ONLY", "origin": "USER_REQUEST"})
        latest = container.jobs.get(meta["latest_job_id"])
    goal = "用户已确认当前文档结构，继续形成完整原文条目、分类和必要拆分；按本任务内部依据分支执行，保留阶段成果并完成同版程序导出。"
    if latest.status.value in ACTIVE:
        return steer_source_document_loop(project_id, document_id, task_id,
            LoopSteerRequestV1(command_id=payload.command_id, feedback=goal), response)
    return resume_source_document_loop(project_id, document_id, task_id,
        LoopResumeRequestV1(command_id=payload.command_id, goal=goal), response)


def source_document_goal(user_goal, *, origin, phase, reading_v1, brief=None):
    """One task renderer for production and evaluation, atop the mounted mission skill."""
    from reqpilotx_server.application.agent_workflow.native_task_brief import build_task_brief, render_task_goal
    if brief is None:
        brief = build_task_brief(goal=user_goal,origin=origin,mode=phase)
    if not brief.get("full_workflow"):
        return render_task_goal(user_goal, origin=origin, brief=brief, reading_v1=reading_v1)

    lines = ["# 本轮请求（完整原话）", user_goal, f"目标来源：{origin}", "按已提供的 ReqPilotX 主 Skill 执行本轮授权。"]
    saved_audit = brief.get("latest_source_ir_audit", {}).get("source_ir")
    saved = brief.get("saved_artifacts", [])
    if saved or brief.get("from_saved_artifacts"):
        lines.append("从已保存的结构或条目接续。复用原编制输出，保留此前判断和人工意见。")
        for artifact in saved:
            path = artifact.get("producer_path") or artifact.get("path")
            if path:
                lines.append(f"已保存 {artifact['stage']}：{path}")
                if artifact.get("producer_path") and artifact["stage"] in {"MAP", "ITEMS"}:
                    argument = "map_dir" if artifact["stage"] == "MAP" else "baseline_dir"
                    lines.append(f"{argument}：{Path(path).parent}")
    elif saved_audit:
        lines.append(f"从已核对的 SourceIR {saved_audit} 接续，沿用解析计划。")
    else:
        lines.append("先用 reqpilot_inspect_parser 检查原件并选择解析工具。")
    if brief.get("source_ir_audit") and not brief.get("from_saved_artifacts"):
        lines.append("用当前 SourceIR 索引了解结构，按页或引用精读。疑点回原页或用第二解析器查证。缺失正文补读，错读用 revise-visual-text 修订（传 source_ir 和 changes 数组，每项含 ref、text 或 cells、以及依据 reason）。编制结构时采用核对过的版本，修订后用 reqpilot_audit_source_ir 复核。只将已回看原页且实际采用 OCR 证据的缺页登记到 reviewed_visual_pages。")
    if brief.get("map_confirmation") in {"REQUIRED_AFTER_MAP", "REQUIRED_BEFORE_ITEMS"}:
        lines.append("保存并核对结构草稿，收到对当前版本的确认后再编制条目。")
    if not brief.get("from_saved_artifacts"):
        lines.append("逐步保存结构和原文条目。")
    if review := brief.get("map_coverage_review"):
        review_priority = "处理当前已定位的条目，并保留结构缺项。" if brief.get("next_item_batch") else "先补核对结构。"
        lines.append(f"{review_priority}当前 Map 尚有 {review['uncovered']} 个来源记录未归位，"
                     f"{review['unresolved']} 个未决。用 {review['audit_path']} 按页定位并核对。"
                     "以现有 map_dir 为基线保存有依据的局部 Map 修订。保留正文、原表和图像，不把它们当作页眉页脚。")
    if batch := brief.get("next_item_batch"):
        lines.append("先处理此批并保存。含 records 的范围已提供完整文字；其余范围按 read 指针查阅。需要核对版面时打开原页。\n"
                     + json.dumps(batch, ensure_ascii=False, separators=(",", ":")))
    if brief.get("source_items_by_host") and (not review or any(a["stage"] == "ITEMS" for a in saved)):
        lines.append("应用从当前已核验结构直接编制并保存待处理的正文与表格批次。若 Map 还有独立图像范围，按原页核对并用 compile-images 保存图像条目。")
    else:
        lines.append("按 scope-requests.json 逐批判定并保存未处理的条目。compile-items 使用 reqpilot-item-decisions/v1，可省略两个绑定哈希和初次条目的 item_key/record_key。全文用 text_spans: [{content_ref: 0}] 引用 scope 内的第一个文本；局部加原文唯一的 quote，或 start/end_before。retain_map_structure 可保留已声明的标题和前置资料。")
    lines.append("逐个记录需求父项的 KEEP 或 SPLIT。只拆分有独立判据的要求，保留共同条件。")
    policy = brief.get("analysis_policy") or {}
    if policy.get("status") == "SKIPPED":
        lines.append(f"按任务策略跳过符合性分析（{policy.get('reason', 'SKIPPED')}），继续保存原文与草稿。")
    elif brief.get("evidence_search"):
        lines.append("用 reqpilot_find_evidence 查本任务冻结的依据，核对型号、版本、工况和引用。保存有依据的建议或证据不足状态。")
    else:
        lines.append("按本任务的内部依据策略执行符合性分析，缺项要显式记录。")
    lines.append("核对原文与缺项，用程序生成同版 Excel。依据实际保存的工件报告完成范围和审阅事项。")
    return "\n\n".join(lines)


def _source_stage_progress(root):
    from reqpilotx_server.application.agent_workflow.source_document_stages import stage_index

    current = stage_index(root)
    return tuple(current.get(stage, {}).get("count", 0)
                 for stage in ("ASSESSMENT", "DECOMPOSITION", "ITEMS", "MAP"))


class SourceDocumentToolHost(NativeLoopToolHost):
    """Only adds actual producer receipts and feedback import at review creation."""

    def __init__(self, *, task_root, meta, **kwargs):
        self.task_root, self.meta = task_root, meta
        super().__init__(review_dir=kwargs["workspace"] / "review", **kwargs)

    @property
    def full_workflow(self):
        return self.meta.get("request", {}).get("full_workflow") is True

    @property
    def evidence_search(self):
        return self.meta.get("workflow_version") in {2, 3} and self.full_workflow

    @property
    def source_ir_audit(self):
        return self.meta.get("workflow_version") == 3 and self.full_workflow

    def specs(self):
        specs = super().specs()
        if self.full_workflow:
            specs.append(NativeLoopToolSpec(
                "reqpilot_inspect_parser",
                "Inspect the original document format and PDF page evidence to select a source capture tool.",
                {"type": "object", "properties": {}, "additionalProperties": False},
            ))
        if self.evidence_search:
            specs.append(evidence_search_spec())
        if self.source_ir_audit:
            specs.append(NativeLoopToolSpec(
                "reqpilot_audit_source_ir",
                "Check the exact SourceIR against the original and parser plan. Optionally compare one page with a second PDF parser.",
                {"type": "object", "properties": {"source_ir": {"type": "string"},
                    "comparison_page": {"type": "integer", "minimum": 1}},
                 "required": ["source_ir"], "additionalProperties": False},
            ))
        return specs

    def _pipeline_phase(self, phase):
        if _completion_workflow(self.meta) and phase:
            path = self.task_root / "workflow-phase.json"
            if not path.is_file() or _read(path).get("phase") != phase:
                _write_json(path, {"phase": phase})

    def _next_item_batch(self, current):
        producer = current.get("MAP", {}).get("producer_path")
        if not producer:
            return None
        request_path = Path(producer).parent / "scope-requests.json"
        path = self._path(str(request_path), exists=False)
        if not path.is_file():
            return None
        self._trusted_input(path)
        request_set = _read(path)
        covered = set()
        if baseline := current.get("ITEMS", {}).get("path"):
            covered.update(_read(self._path(baseline))["covered_scope_ids"])
        reads = []
        remaining_bytes = 14_000
        for section, field in (("text_requests", "scope_id"), ("table_requests", "logical_table_scope_id")):
            for index, request in enumerate(request_set[section]):
                if request[field] in covered:
                    continue
                entry = {"scope_id": request[field], "json_pointer": f"/{section}/{index}"}
                if section == "text_requests" and request.get("source_content"):
                    compact = {
                        key: request[key] for key in ("node_title", "node_label", "ancestor_path", "structural_role")
                        if request.get(key)
                    }
                    compact["records"] = [
                        {"content_ref": i, "page": content.get("page"), "is_title": content.get("is_title", False),
                         "text": content["text"]}
                        for i, content in enumerate(request["source_content"])
                    ]
                    size = len(json.dumps(compact, ensure_ascii=False, separators=(",", ":")).encode())
                    if size <= remaining_bytes:
                        entry.update(compact)
                        remaining_bytes -= size
                    elif reads:
                        return {"path": str(request_path), "reads": reads}
                reads.append(entry)
                if len(reads) == 8 or "records" not in entry:
                    return {"path": str(request_path), "reads": reads}
        return {"path": str(request_path), "reads": reads} if reads else None

    def _map_coverage_review(self, current):
        producer = current.get("MAP", {}).get("producer_path")
        if not producer:
            return None
        directory = Path(producer).parent
        path = self._path(str(directory / "map-compilation-receipt.json"), exists=False)
        if not path.is_file():
            return None
        self._trusted_input(path)
        receipt = _read(path)
        if receipt.get("evidence_state") != "INSUFFICIENT":
            return None
        return {
            "audit_path": str(directory / "map-audit.json"),
            "uncovered": len(receipt.get("uncovered_source_node_ids", [])),
            "unresolved": len(receipt.get("unresolved_source_node_ids", [])),
        }

    def task_brief(self):
        if not self.task_context:
            return None
        from reqpilotx_server.application.agent_workflow.native_task_brief import build_task_brief
        from reqpilotx_server.application.agent_workflow.source_document_stages import stage_inventory
        inputs = _read(self.workspace/'task-input.json') if (self.workspace/'task-input.json').is_file() else {}
        confirmation = _read(self.task_root/'map-confirmation.json') if (self.task_root/'map-confirmation.json').is_file() else {}
        manifest = _read(self.review_dir/'workspace-manifest.json') if (self.review_dir/'workspace-manifest.json').is_file() else {}
        context = {**self.task_context,
            'source':inputs.get('source') or {'path':self.meta.get('source_path'),'sha256':self.meta.get('source_sha256')},
            'initial_goal':self.meta.get('request',{}).get('goal'),
            'analysis_policy':self.meta.get('analysis_policy') or inputs.get('analysis_policy'),
            'project_id':self.meta.get('project_id'),'document_id':self.meta.get('document_id')}
        inventory = stage_inventory(self.task_root)
        brief = build_task_brief(**context,stages=inventory['current'],retained_stages=inventory['retained'],review=manifest.get('current'),
            require_map_confirmation=self.meta.get('request',{}).get('require_map_confirmation',inputs.get('require_map_confirmation')),
            confirmed_map_sha256=confirmation.get('map_sha256'))
        if _completion_workflow(self.meta):
            brief["full_workflow"] = True
            brief["from_saved_artifacts"] = bool(self.meta.get("workflow_continuation"))
            current = inventory["current"]
            review = self._map_coverage_review(current)
            if review:
                brief["map_coverage_review"] = review
            if not review or current.get("ITEMS"):
                if next_batch := self._next_item_batch(current):
                    brief["next_item_batch"] = next_batch
        if self.evidence_search:
            brief["evidence_search"] = True
        if self.source_ir_audit:
            brief["source_ir_audit"] = True
            summary_path = self.task_root / "source-ir-audit-summary.json"
            if summary_path.is_file():
                summary = _read(summary_path)
                if summary.get("source_sha256") == self.meta["source_sha256"]:
                    brief["latest_source_ir_audit"] = summary
        return brief

    def _uses_saved_map_edit(self, arguments, directory):
        if not directory or not isinstance(arguments, dict) or arguments.get("map_dir") != directory or not arguments.get("input"):
            return False
        edit = _read(self._path(arguments["input"]))
        return isinstance(edit, dict) and edit.get("schema_version") == "reqpilot-map-edit/v1" and "outline" not in edit

    def _finish_review_open(self, opened):
        with _locked(self.task_root):
            controls = _read(self.task_root / "controls.json")
            imported = _record_review_feedback(self.task_root, controls["steering"])
            _write_json(self.task_root / "controls.json", controls)
            head = _head(self.task_root)
        self._record_artifacts()
        if head and head["review_sha256"] != opened.get("review_sha256"):
            opened = {**opened, "opened_review_sha256": opened.get("review_sha256"),
                      "review_sha256": head["review_sha256"]}
        if imported:
            opened = {**opened, "host_feedback_import": imported}
        return self._text(opened)

    def recover_invoked(self, name, arguments, identity):
        # review-open can write its manifest before its host feedback import or
        # final tool receipt. A fresh private replay must prove every initial
        # byte before adopting the real, already committed work.
        if name != "reqpilot_run" or not isinstance(arguments, dict) or arguments.get("operation") != "review-open":
            return None
        args = arguments.get("arguments")
        allowed = {"baseline_dir", "source", "annotations", "decomposition", "assessments", "analysis_packet", "knowledge_catalog"}
        if not isinstance(args, dict) or set(args) - allowed or not {"baseline_dir", "source"} <= args.keys():
            return None
        try:
            inputs = {key: self._path(value) for key, value in args.items()}
            for path in inputs.values():
                self._trusted_input(path)
            with TemporaryDirectory(prefix="review-open-check-", dir=self.task_root) as temporary:
                expected_root = Path(temporary) / "review"
                opened = _portable(self.task_root, "review-open", review_dir=expected_root, **inputs)
                expected = _read(expected_root / "workspace-manifest.json")
                initial = self.review_dir / "reviews" / (expected["review_sha256"] + ".json")
                head = _head(self.task_root)
                if not head or _read(initial) != expected or head["current"] != expected["current"]:
                    return None
                for root in (expected_root / "source", expected_root / "versions" / "initial"):
                    for file in root.iterdir():
                        existing = self._path(str((self.review_dir / file.relative_to(expected_root)).relative_to(self.workspace)))
                        if file.is_file() and existing.read_bytes() != file.read_bytes():
                            return None
            opened["review_dir"] = str(self.review_dir.relative_to(self.workspace))
            cli_result = self._text(opened)
            result = self._finish_review_open(opened)
            runtime = _read(self.task_root / "runtime/run-state.json")
            with (self.task_root / "producer-events.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({
                    "operation": "review-open", "arguments": args, "success": True,
                    "cli_result_sha256": canonical_json_sha256(cli_result), "result_sha256": canonical_json_sha256(result),
                    "attempt_id": runtime.get("attempt_id"), "turn_id": identity["turn_id"], "thread_id": identity["thread_id"],
                    "bundle_sha256": self.meta.get("active_plugin_bundle_sha256") or self.meta["plugin_bundle_sha256"],
                    "recovered_from_verified_initial_review": True,
                }, ensure_ascii=False) + "\n")
            return result
        except (OSError, KeyError, ValueError, TypeError):
            return None

    def _record_producer(self, args, tool_result, result, started, identity=None):
        if identity is None:
            runtime_path = self.task_root / "runtime/run-state.json"
            runtime = _read(runtime_path) if runtime_path.exists() else {}
            identity = {key: runtime.get(key) for key in ("attempt_id", "thread_id", "turn_id")}
        receipt = {
            "operation": args["operation"], "arguments": args["arguments"], "success": True,
            "cli_result_sha256": canonical_json_sha256(tool_result),
            "elapsed_milliseconds": round((time.monotonic() - started) * 1000),
            "result_sha256": canonical_json_sha256(result),
            "bundle_sha256": self.meta.get("active_plugin_bundle_sha256") or self.meta["plugin_bundle_sha256"],
            **identity,
        }
        with (self.task_root / "producer-events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(receipt, ensure_ascii=False) + "\n")

    def invoke(self, name, args, *, batch_commit=None, batch_identity=None):
        from reqpilotx_server.application.agent_workflow.source_document_stages import stage_index, publish_stage
        if name == "reqpilot_find_evidence" and self.evidence_search:
            policy = self.meta.get("analysis_policy", {})
            if policy.get("status") == "SKIPPED":
                return self._text({"status": "SKIPPED", "reason": policy.get("reason")})
            try:
                path = self._path("knowledge/knowledge-catalog.json")
                self._trusted_input(path)
                return self._text(lookup_frozen_evidence(path, args))
            except (OSError, ValueError, TypeError, KeyError) as exc:
                return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
        if name == "reqpilot_inspect_parser" and self.full_workflow:
            path = self.task_root / "parser-plan.json"
            try:
                source = self._path(self.meta["source_path"])
                self._trusted_input(source)
                if path.is_file():
                    return self._text(_read(path))
                self._pipeline_phase("PARSER")
                plan = inspect_source_parser(source, self.meta["source_sha256"], operations=self.operations)
                _write_json(path, plan)
                return self._text(plan)
            except (OSError, RuntimeError, ValueError) as exc:
                return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
        if name == "reqpilot_audit_source_ir" and self.source_ir_audit:
            plan_path = self.task_root / "parser-plan.json"
            if not plan_path.is_file():
                return self._text({"status": "PARSER_INSPECTION_REQUIRED", "next": "Use reqpilot_inspect_parser first."})
            try:
                source = self._path(self.meta["source_path"])
                snapshot = self._path(args["source_ir"])
                self._trusted_input(source)
                self._trusted_input(snapshot)
                self._pipeline_phase("PARSER")
                _, lineage = _verified_capture_chain(self.task_root, _producers(self.task_root), snapshot, source)
                audit = audit_source_ir(source, snapshot, _read(plan_path), operations=self.operations,
                                        comparison_page=args.get("comparison_page"))
                audit["capture_lineage"] = lineage
                receipt = source_ir_audit_receipt_path(self.task_root, snapshot)
                receipt.parent.mkdir(exist_ok=True, mode=0o700)
                _write_json(receipt, {k: v for k, v in audit.items() if k != "comparison"})
                _write_json(self.task_root / "source-ir-audit-summary.json", {"source_sha256": audit["source_sha256"],
                    "source_ir": args["source_ir"], "source_ir_sha256": audit["source_ir_sha256"],
                    "pages_checked": len(audit["pages"]), "unreadable_pages": len(audit["unreadable_pages"])})
                return self._text(audit)
            except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
                return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
        if name == "reqpilot_run" and self.meta.get("workflow_version") in {1, 2, 3}:
            operation = args.get("operation")
            arguments = args.get("arguments")
            if operation in {"capture", "capture-pdf-text", "read-pdf-visual", "revise-visual-text", "compile-map"} and isinstance(arguments, dict):
                arguments = dict(arguments)
                if self.meta.get("source_path"):
                    arguments.setdefault("source", self.meta["source_path"])
                if operation in {"read-pdf-visual", "revise-visual-text"}:
                    inline_fields = {"changes"} if operation == "revise-visual-text" else {"profile", "table_regions"}
                    inline = {key: arguments.pop(key) for key in inline_fields & arguments.keys()}
                    if inline and arguments.get("input"):
                        return {"success": False, "content_items": [{"type": "inputText", "text": "Supply inline visual options or the input file path."}]}
                    reference = f"{operation}-{uuid4().hex[:12]}"
                    if inline:
                        input_path = f"inputs/{reference}.json"
                        try:
                            path = self._path(input_path, exists=False)
                            path.parent.mkdir(mode=0o700, exist_ok=True)
                            _write_json(path, inline)
                        except (OSError, ValueError, TypeError) as exc:
                            return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
                        arguments["input"] = input_path
                    arguments.setdefault("output_dir", reference)
                args = {**args, "arguments": arguments}
            if self.meta.get("workflow_continuation") and operation in {"capture", "compile-map"}:
                current = stage_index(self.task_root)
                producer_path = (current.get("MAP") or {}).get("producer_path")
                directory = str(Path(producer_path).parent) if producer_path else None
                try:
                    editing = operation == "compile-map" and not current.get("ITEMS") and self._uses_saved_map_edit(arguments, directory)
                except (OSError, ValueError, TypeError) as exc:
                    return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
                if not editing:
                    return self._text({"status": "SAVED_MAP_ALREADY_AVAILABLE",
                        **({"map_dir": directory, "scope_requests": str(Path(directory) / "scope-requests.json")} if directory else {}),
                        "next": ("Read the saved scope requests and compile only the missing SourceItems. "
                            "For a source-backed Map correction, use a reqpilot-map-edit/v1 patch with this map_dir before Items exist, "
                            "or use the current review's scoped revision once Items exist.")})
            if self.full_workflow and operation == "capture" and not (self.task_root / "parser-plan.json").is_file():
                return self._text({"status": "PARSER_INSPECTION_REQUIRED", "next": "Use reqpilot_inspect_parser first."})
            if self.source_ir_audit and operation == "compile-map":
                try:
                    snapshot = self._path(args["arguments"]["source_ir"])
                    self._trusted_input(snapshot)
                    receipt = source_ir_audit_receipt_path(self.task_root, snapshot)
                    if not receipt.is_file():
                        return self._text({"status": "SOURCE_IR_AUDIT_REQUIRED", "next": "Audit this exact SourceIR revision before compiling the Map."})
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
            if operation in {"analysis-packet", "compile-assessments"} and self.meta.get("analysis_policy", {}).get("status") == "SKIPPED":
                return self._text({"status": "SKIPPED", "reason": self.meta["analysis_policy"]["reason"],
                    "next": "Skip automatic compliance analysis; preserve extraction, decomposition and manual response work, then export a draft."})
            if _completion_workflow(self.meta) and operation == "analysis-packet":
                arguments = args.get("arguments", {})
                try:
                    remaining = self._undecided_analysis_parents(arguments)
                    if remaining:
                        return self._text({"status": "WAITING_FOR_DECOMPOSITION", "remaining_count": len(remaining),
                            "source_item_ids": sorted(remaining)[:20],
                            "next": "Save KEEP or SPLIT for the current requirements, then pass that artifact to analysis-packet."})
                    args = {**args, "arguments": {**arguments, "knowledge_catalog": "knowledge/knowledge-catalog.json"}}
                except (KeyError, ValueError, OSError, TypeError) as exc:
                    return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
            if operation in {"compile-items", "compile-images", "review-open"} and self.meta.get("request", {}).get("require_map_confirmation"):
                stages = stage_index(self.task_root)
                path = self.task_root / "map-confirmation.json"
                confirmed = _read(path) if path.exists() else {}
                if not stages.get("MAP") or confirmed.get("map_sha256") != stages["MAP"]["artifact_sha256"]:
                    return self._text({"status": "WAITING_FOR_MAP_CONFIRMATION", "next": "The structure is available in the workbench. End this turn with a concise handoff; do not poll or manufacture source items before confirmation."})
            if operation in {"compile-items", "compile-images"} and self.meta.get("request", {}).get("require_map_confirmation"):
                field, filename = ("map_dir", "document-map.json") if operation == "compile-items" else ("baseline_dir", "source-requirement-baseline.json")
                try:
                    input_artifact = _read(self._path(args["arguments"][field]) / filename)
                    actual_map = input_artifact["artifact_sha256"] if operation == "compile-items" else input_artifact["document_map_artifact_sha256"]
                    if actual_map != confirmed.get("map_sha256"):
                        return self._text({"status": "WAITING_FOR_MAP_CONFIRMATION", "next": "Use the confirmed Map, or publish the changed Map for review."})
                except (OSError, KeyError, ValueError) as exc:
                    return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
        if name == "reqpilot_run":
            phase = PHASE_BY_OPERATION.get(args.get("operation"))
            if phase == "DELIVERY" and _completion_workflow(self.meta) and self._next_item_batch(stage_index(self.task_root)):
                phase = "SOURCE_ITEMS"
            self._pipeline_phase(phase)
        started = time.monotonic()
        result = super().invoke(name, args)
        if name == "reqpilot_run" and result.get("success") is True:
            if self.full_workflow and args["operation"] == "capture-pdf-text" and not args["arguments"].get("query"):
                value = json.loads(result["content_items"][0]["text"])
                if value.get("status") == "NO_MATCH":
                    result = self._text({**value, "next": "No drawing text stream matched on these pages. Keep the input SourceIR and use OCR or inspect the original pages. A text query cannot recover an absent stream."})
            if args["operation"] in {"compile-items", "compile-images"} and self.meta.get("analysis_policy"):
                directory = self._path(args["arguments"]["output_dir"])
                _write_json(directory / "analysis-policy.json", {"source_sha256": self.meta["source_sha256"], **self.meta["analysis_policy"]})
                self._record_artifacts()
            tool_result = result
            with _locked(self.task_root):
                if batch_commit is not None:
                    if not batch_commit():
                        return self._text({"status": "ITEM_BATCH_NOT_COMMITTED"})
                    # Publication must never point to a batch without its compiler receipt.
                    self._record_producer(args, tool_result, result, started, batch_identity)
                stage = publish_stage(self.task_root, self.workspace, args["operation"], args["arguments"], self.meta["source_sha256"])
            if stage:
                from reqpilotx_server.application.agent_workflow.source_document_stages import public_stage
                self._record_artifacts()
                value = json.loads(result["content_items"][0]["text"])
                if not stage["current"]:
                    next_action = "This draft is retained. Check its lineage and retention reason in stage_result before using it."
                elif stage["stage"] == "MAP":
                    next_action = "The structure draft is saved. Finish source checks and wait for confirmation if this task requires it."
                else:
                    next_action = "This stage draft is saved for review. Continue the authorized work with its exact source and version."
                next_batch = None
                map_review = None
                if batch_commit is None and stage["current"] and _completion_workflow(self.meta) and stage["stage"] in {"MAP", "ITEMS"}:
                    current = stage_index(self.task_root)
                    map_review = self._map_coverage_review(current)
                    if not map_review or current.get("ITEMS"):
                        next_batch = self._next_item_batch(current)
                result = self._text({**value, "published_stage": stage["stage"],
                    "stage_artifact_sha256": stage["artifact_sha256"],
                    "stage_result": public_stage(stage),
                    **({"map_coverage_review": map_review} if map_review else {}),
                    **({"next_item_batch": next_batch} if next_batch else {}),
                    "next": next_action})
            # Existing tool call receipts include the stage metadata handed back to the agent.
            tool_result = result
            if args["operation"] == "review-open":
                result = self._finish_review_open(json.loads(result["content_items"][0]["text"]))
            if batch_commit is None:
                self._record_producer(args, tool_result, result, started)
        return result

def _producers(root):
    path = root / "producer-events.jsonl"
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def _initial_item_receipt_from_producers(workspace, producers, initial_baseline):
    """Recover the actual text compiler receipt across image-only successors.

    Early portable image output did not copy the text receipt. Its predecessor
    and host-owned producer chain remain authoritative; never select an unrelated
    receipt merely because it exists somewhere in the workspace.
    """
    workspace = workspace.resolve(strict=True)

    def directory(value):
        path = (workspace / value).resolve(strict=True)
        if not path.is_relative_to(workspace):
            raise ValueError("Initial item producer path escaped task workspace")
        return path

    def baseline(path):
        value = _read(path / "source-requirement-baseline.json")
        if any(
            value[key] != initial_baseline[key]
            for key in ("source_sha256", "document_map_artifact_sha256")
        ):
            raise ValueError("Initial item producer source or Map binding changed")
        return value

    openings = []
    for event in producers:
        if event.get("success") is not True or event["operation"] != "review-open":
            continue
        path = directory(event["arguments"]["baseline_dir"])
        value = _read(path / "source-requirement-baseline.json")
        if value["artifact_sha256"] == initial_baseline["artifact_sha256"]:
            if value != initial_baseline:
                raise ValueError(
                    "Initial review differs from its actual opened baseline"
                )
            openings.append(path)
    if not openings:
        raise ValueError("No actual review-open produced the selected initial baseline")
    current_dir, current = openings[-1], initial_baseline
    chain, seen = [], set()
    while current_dir not in seen:
        seen.add(current_dir)
        matching = [
            event
            for event in producers
            if event.get("success") is True
            and event["operation"] in {"compile-items", "compile-images"}
            and directory(event["arguments"]["output_dir"]) == current_dir
        ]
        if not matching:
            raise ValueError("Initial baseline lost its actual item producer chain")
        event = matching[-1]
        map_dir = directory(event["arguments"]["map_dir"])
        if (
            _read(map_dir / "document-map.json")["artifact_sha256"]
            != initial_baseline["document_map_artifact_sha256"]
        ):
            raise ValueError("Initial item producer used a different Map")
        chain.append(
            {
                "operation": event["operation"],
                "output_dir": str(current_dir.relative_to(workspace)),
                "baseline_sha256": current["artifact_sha256"],
                "result_sha256": event.get("result_sha256"),
                "thread_id": event.get("thread_id"),
                "turn_id": event.get("turn_id"),
            }
        )
        if event["operation"] == "compile-items":
            receipt = _read(current_dir / "item-compilation-receipt.json")
            if (
                receipt.get("schema_version") != "reqpilot-item-compilation/v1"
                or receipt.get("source_sha256") != initial_baseline["source_sha256"]
                or receipt.get("baseline_artifact_sha256") != current["artifact_sha256"]
                or receipt.get("baseline_artifact_id") != current["artifact_id"]
            ):
                raise ValueError("Initial item compilation receipt binding mismatch")
            return receipt, list(reversed(chain))
        previous_dir = directory(event["arguments"]["baseline_dir"])
        previous = baseline(previous_dir)
        if current.get("predecessor_artifact_sha256") != previous["artifact_sha256"]:
            raise ValueError("Initial image producer predecessor does not match")
        current_dir, current = previous_dir, previous
    raise ValueError("Initial item producer chain contains a cycle")


def _source_page_return_receipts(root, source_sha256, thread_id):
    """Project successful image bytes, not file existence or model self-report."""
    workspace = (root / "workspace").resolve(strict=True)
    source_hashes, receipts = {}, []
    for path in sorted((root / "runtime/calls").glob("*.json")):
        call = _read(path)
        identity, arguments, response = (
            call.get("identity", {}),
            call.get("arguments", {}),
            call.get("response", {}),
        )
        page = arguments.get("page")
        if (
            call.get("status") != "RETURNED"
            or response.get("success") is not True
            or identity.get("name") != "reqpilot_read"
            or identity.get("thread_id") != thread_id
            or type(page) is not int
            or page < 1
            or not str(arguments.get("path", "")).lower().endswith(".pdf")
        ):
            continue
        source = (workspace / arguments["path"]).resolve(strict=True)
        if not source.is_relative_to(workspace):
            raise ValueError("Page image return source escaped task workspace")
        if source not in source_hashes:
            source_hashes[source] = hashlib.sha256(source.read_bytes()).hexdigest()
        if source_hashes[source] != source_sha256:
            continue
        if identity.get("arguments_sha256") != canonical_json_sha256(arguments):
            raise ValueError("Page image return arguments changed")
        items = response.get("contentItems", [])
        images = [item for item in items if item.get("type") == "inputImage"]
        if not images:
            continue
        metadata = [
            json.loads(item["text"])
            for item in items
            if item.get("type") == "inputText"
        ]
        if len(images) != 1 or len(metadata) != 1:
            raise ValueError("Page image return lacks exact source metadata")
        prefix, separator, encoded = images[0].get("imageUrl", "").partition(",")
        if (
            not separator
            or not prefix.startswith("data:image/")
            or not prefix.endswith(";base64")
        ):
            raise ValueError("Page image return is not an embedded source image")
        image_sha = hashlib.sha256(base64.b64decode(encoded, validate=True)).hexdigest()
        expected_metadata = {
            "path": arguments["path"],
            "page": page,
            "image_sha256": image_sha,
        }
        rich = 'source_sha256' in metadata[0]
        if rich:
            import pymupdf
            with pymupdf.open(source) as pdf:
                box = arguments.get('bbox', list(pdf[page-1].rect))
            expected_metadata.update(source_sha256=source_sha256, bbox=box,
                scale=arguments.get('scale',2.0), annotations=arguments.get('annotations',False))
        if metadata[0] != expected_metadata:
            raise ValueError("Page image return bytes differ from source metadata")
        receipts.append(
            {
                "evidence_kind": "TOOL_IMAGE_RETURNED",
                "source_sha256": source_sha256,
                "source_path": arguments["path"],
                "page": page,
                "image_sha256": image_sha,
                "thread_id": thread_id,
                "turn_id": identity["turn_id"],
                "call_id": identity["call_id"],
                "call_receipt_path": str(path.relative_to(root)),
                "call_receipt_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "semantic_verification": "NOT_CLAIMED",
                **({'view_kind':'CROP' if 'bbox' in arguments else 'PAGE',
                    'scale':metadata[0]['scale'], 'annotations':metadata[0]['annotations']} if rich else {}),
            }
        )
    return sorted(
        receipts, key=lambda item: (item["page"], item["turn_id"], item["call_id"])
    )


def _verified_capture_chain(root, producers, source_ir_path, source):
    """Verify exact native and visual evidence used by the initial Map."""
    workspace = (root/'workspace').resolve()
    source = Path(source).resolve(strict=True)
    if not source.is_relative_to(workspace):
        raise ValueError('Source capture original leaves the task workspace')
    current = source_ir_path.resolve(strict=True)
    chain, seen = [], set()
    while True:
        if current in seen or not current.is_relative_to(workspace):
            raise ValueError('Source capture chain cycles or leaves the task workspace')
        seen.add(current)
        matches = [e for e in producers if e['operation'] in {'capture', 'capture-pdf-text', 'read-pdf-visual', 'revise-visual-text'}
            and (workspace/e['arguments']['output_dir']/'source_ir.json').resolve() == current]
        if not matches:
            raise ValueError('Initial Map does not resolve to an actual source capture tool call')
        event = matches[-1]; arguments = event['arguments']
        if (workspace/arguments['source']).resolve(strict=True) != source:
            raise ValueError('Source capture producer used a different original')
        item = {'operation':event['operation'],'source_ir_path':str(current.relative_to(workspace)),
            'source_ir_sha256':hashlib.sha256(current.read_bytes()).hexdigest()}
        chain.append(item)
        if event['operation'] == 'capture':
            return current.parent, list(reversed(chain))
        parent = (workspace/arguments['source_ir']).resolve(strict=True)
        if not parent.is_relative_to(workspace):
            raise ValueError('Source capture parent leaves the task workspace')
        if event['operation'] == 'read-pdf-visual':
            from reqpilotx.application.project_visual_source import project_visual_source
            from reqpilotx.domain.extraction.source_ir import SourceIRSnapshot
            from reqpilotx.domain.source_visual_text import VisualTextSnapshot

            saved = _read(current.parent / "visual-snapshots.json")
            snapshots = tuple(VisualTextSnapshot.model_validate(value) for value in saved)
            # The trusted tool retained exactly the original raster used for each OCR observation.
            for snapshot in snapshots:
                image = current.parent / f"page-{snapshot.page_number:04d}.png"
                if image.is_symlink() or hashlib.sha256(image.read_bytes()).hexdigest() != snapshot.page_image_sha256:
                    raise ValueError("OCR source page image changed")
            original = SourceIRSnapshot.model_validate_json(parent.read_bytes())
            reproduced = project_visual_source(original, snapshots).model_dump(mode="json")
        else:
            output = workspace / '.host-validation' / uuid4().hex
            replay = {key: arguments[key] for key in ('page', 'query') if key in arguments}
            if event['operation'] == 'revise-visual-text':
                replay['input'] = (workspace / arguments['input']).resolve(strict=True)
                if not replay['input'].is_relative_to(workspace):
                    raise ValueError('Visual correction input leaves the task workspace')
            _portable(root, event['operation'], source=source, source_ir=parent, output_dir=output, **replay)
            reproduced = _read(output / 'source_ir.json')
        if reproduced != _read(current):
            raise ValueError('Source capture extension could not be reproduced from its recorded original and parent')
        item['original_replay_verified'] = True
        current = parent


def _verified_initial_inputs(root, meta, review_sha):
    workspace, review = root / "workspace", root / "workspace/review"
    verified = _portable(root, "review-verify", review_dir=review)
    if (
        verified["review_sha256"] != review_sha
        or verified["source_sha256"] != meta["source_sha256"]
    ):
        raise ValueError(
            "Initial publication request does not match current review or original source"
        )
    head = _head(root)
    current = review / head["current"]["version_path"]
    producers = _producers(root)
    version_chain = verified.get("version_chain") or [head["current"]]
    original_map_sha = version_chain[0]["document_map_sha256"]
    matching = []
    for event in producers:
        if event["operation"] != "compile-map":
            continue
        directory = (workspace / event["arguments"]["output_dir"]).resolve(strict=True)
        if not directory.is_relative_to(workspace.resolve()):
            raise ValueError("Map producer path escaped task workspace")
        if (
            _read(directory / "document-map.json")["artifact_sha256"]
            == original_map_sha
        ):
            matching.append((event, directory))
    if not matching:
        raise ValueError(
            "No actual Agent compile-map call produced the selected initial Map"
        )
    map_event, map_dir = matching[-1]
    source = (workspace / meta["source_path"]).resolve(strict=True)
    if (workspace / map_event["arguments"]["source"]).resolve(strict=True) != source:
        raise ValueError(
            "Initial Map was not compiled from the authorized uploaded original"
        )
    source_ir_path = (workspace / map_event["arguments"]["source_ir"]).resolve(
        strict=True
    )
    if hashlib.sha256(source.read_bytes()).hexdigest() != meta['source_sha256']:
        raise ValueError('Original source changed before publication')
    capture_dir, capture_chain = _verified_capture_chain(root,producers,source_ir_path,source)
    # Re-run the same frozen deterministic Map compiler on the Agent's original
    # decisions. This is validation of actual decisions, not a semantic stage.
    output = workspace / ".host-validation" / uuid4().hex
    args = {
        key: workspace / value
        for key, value in map_event["arguments"].items()
        if key in {"source", "source_ir", "input", "map_dir"}
    }
    _portable(root, "compile-map", **args, output_dir=output)
    for name in (
        "document-map.json",
        "native-structure-reference.json",
        "table-previews.json",
    ):
        if _read(output / name) != _read(map_dir / name):
            raise ValueError(
                "Frozen Map compiler could not reproduce its actual source projection"
            )
    map_history = []
    effective_map_dir = map_dir
    previous_map_sha = original_map_sha
    final_reference = _read(map_dir / "native-structure-reference.json")
    initial_baseline = _read(
        review / version_chain[0]["version_path"] / "source-requirement-baseline.json"
    )
    original_item_receipt, item_producer_chain = _initial_item_receipt_from_producers(
        workspace, producers, initial_baseline
    )
    for version in version_chain:
        version_dir = review / version["version_path"]
        if version["document_map_sha256"] == previous_map_sha:
            continue
        revision_input = _read(version_dir / "revision-input.json")
        candidate_dir = (
            review / revision_input["map_revision"]["candidate_map_path"]
        ).resolve(strict=True)
        if not candidate_dir.is_relative_to(review.resolve()):
            raise ValueError(
                "Map transition candidate leaves its verified review workspace"
            )
        transition = {
            "candidate_map": _read(candidate_dir / "document-map.json"),
            "document_map": _read(version_dir / "document-map.json"),
            "native_reference": _read(version_dir / "native-structure-reference.json"),
            "receipt": _read(version_dir / "map-revision-receipt.json"),
        }
        map_history.append(transition)
        effective_map_dir = candidate_dir
        final_reference = transition["native_reference"]
        previous_map_sha = version["document_map_sha256"]
    return {
        "head": head,
        "current": current,
        "map_dir": map_dir,
        "effective_map_dir": effective_map_dir,
        "capture_dir": capture_dir,
        "source_capture_chain": capture_chain,
        "source_ir_path": source_ir_path,
        "producers": producers,
        "initial_document_map": _read(map_dir / "document-map.json"),
        "initial_native_reference": _read(map_dir / "native-structure-reference.json"),
        "native_reference": final_reference,
        "map_history": map_history,
        "original_item_receipt": original_item_receipt,
        "item_producer_chain": item_producer_chain,
        "verified": verified,
        "map_recompilation": {
            "status": "MATCHED",
            "document_map_sha256": original_map_sha,
        },
    }


def run_durable_source_document_loop(job, context):
    container, root, meta = _raw_existing(
        job.payload["project_id"], job.aggregate_id, job.payload["task_id"]
    )
    if (
        meta["latest_job_id"] != job.job_id
        or job.payload.get("application_entrypoint") != ENTRYPOINT
    ):
        raise NonRetryableJobError(
            error_code="source_loop_job_superseded",
            message="The source-only task delivery is no longer current.",
        )
    state_path = root / "runtime/run-state.json"
    if not provider_task_supported(meta, _read(state_path) if state_path.is_file() else {}):
        raise NonRetryableJobError(
            error_code="agent_task_runtime_retired",
            message="Start a new task with the configured provider. This task has no supported runtime binding.",
        )
    request_path = root / ("publish-request-" + job.job_id + ".json")
    if job.payload.get("finalization"):
        from reqpilotx_server.application.agent_workflow.native_loop_finalization import (
            run_native_loop_finalization,
        )

        return run_native_loop_finalization(container, root, meta, job, context)

    def publish_request(review_sha):
        _verified_initial_inputs(root, meta, review_sha)
        if job.payload.get("native_graph_predecessor"):
            _require_review_predecessor(root, job.payload["native_graph_predecessor"])
        _write_json(request_path, {"review_sha256": review_sha, "job_id": job.job_id})
        return {
            "status": "PUBLICATION_REQUEST_RECORDED",
            "application_saved": False,
            "next": "Finish this Agent turn; the host saves only after actual completion and revalidation.",
        }

    from reqpilotx_server.application.agent_workflow.native_loop_capabilities import (
        native_loop_plugin_for_job,
    )

    plugin_root = native_loop_plugin_for_job(root, meta, job.payload)
    host = SourceDocumentToolHost(
        task_root=root,
        meta=meta,
        workspace=root / "workspace",
        plugin_root=plugin_root,
        publish_request=publish_request,
    )

    def steer_requested():
        with _locked(root):
            controls = _read(root / "controls.json")
            item = next(
                (item for item in controls["steering"] if item["status"] == "PENDING"),
                None,
            )
            if item:
                return item["command_id"], "新增已保存的反馈（" + item[
                    "origin"
                ] + "）：" + item["text"] + "。如review已经形成，请重新读取最新反馈。"

    def acknowledge(command, reason=None):
        with _locked(root):
            controls = _read(root / "controls.json")
            item = next(
                item for item in controls["steering"] if item["command_id"] == command
            )
            item["status"] = "FAILED" if reason else "DELIVERED"
            if reason:
                item["reason_code"] = reason
            _write_json(root / "controls.json", controls)

    def activity(event):
        if event["type"] in {"tool_started", "agent_message", "turn/started"}:
            message = event.get("text") or native_tool_activity(event) or "正在处理当前文档"
            context.heartbeat(
                progress={
                    "stage": "NATIVE_SOURCE_AGENT",
                    "task_id": meta["task_id"],
                    "message": message[:1000],
                    "thread_id": event.get("thread_id"),
                    "turn_id": event.get("turn_id"),
                }
            )

    timeout_seconds = 3600
    host.set_task_context(goal=job.payload['goal'],origin=job.payload['origin'],mode=job.payload['phase'],timeout_seconds=timeout_seconds)
    from reqpilotx_server.application.agent_workflow.source_document_stages import stage_index
    batch_items = _completion_workflow(meta) and Path(meta.get("source_path", "")).suffix.lower() == ".pdf"
    planned_batch = None
    planned_completion = None
    idle_version = None

    def feedback_pending():
        return any(item["status"] == "PENDING" for item in _read(root / "controls.json")["steering"])

    def request_batch_checkpoint():
        nonlocal planned_batch, planned_completion, idle_version
        if feedback_pending():
            return False
        current = stage_index(root)
        version = tuple(current.get(stage, {}).get("stage_version_id") for stage in ("MAP", "ITEMS"))
        if version == idle_version:
            return False
        planned_batch = next_source_item_batch(host, current)
        planned_completion = None if planned_batch else _source_completion_baseline(host, current)
        if planned_batch is None and planned_completion is None:
            idle_version = version
        return planned_batch is not None or planned_completion is not None

    brief = host.task_brief()
    brief["source_items_by_host"] = batch_items
    goal = source_document_goal(job.payload["goal"], origin=job.payload["origin"],
                                phase=job.payload["phase"], reading_v1=host.reading_v1, brief=brief)
    from reqpilotx_server.application.agent_workflow.native_task_brief import save_task_brief
    save_task_brief(root, brief, goal)
    recover_from_artifacts = bool(host.source_ir_audit and (root / "source-ir-audits").is_dir()
                                  and not saved_source_pins(root)["document_map_sha256"])
    requested_model = meta.get("request", {}).get("model_id")
    if state_path.is_file() and getattr(container.settings, "agent_provider", None) == "opencode-go":
        previous = _read(state_path).get("identity", {})
        if previous.get("provider") == "opencode-go" or (previous.get("provider") == "aliyun" and recover_from_artifacts):
            requested_model = None
    driver = build_provider_tool_loop_driver(container.settings, model_id=requested_model)
    run_arguments = dict(
        session_dir=root / "runtime",
        skill_paths=native_loop_skill_paths(plugin_root, include_pdf=Path(meta.get('source_path', '')).suffix.lower() == '.pdf'),
        skill_bundle_root=plugin_root,
        capability_epoch=job.payload.get("capability_epoch"),
        tool_host=host,
        binding={
            "task_id": meta["task_id"],
            "project_id": meta["project_id"],
            "document_id": meta["document_id"],
            "source_sha256": meta["source_sha256"],
            "mode": "RAW_SOURCE",
        },
        cancellation_requested=context.cancellation_requested,
        steer_requested=steer_requested,
        steer_delivered=acknowledge,
        steer_failed=lambda command, reason: acknowledge(command, reason),
        event_sink=activity,
    )
    deadline = time.monotonic() + timeout_seconds
    progress = _source_stage_progress(root)
    connection_retries = 0
    continuing = bool(meta.get("workflow_continuation") and brief.get("saved_artifacts"))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise NonRetryableJobError(error_code="PROVIDER_LOOP_TIMEOUT",
                                       message="本轮达到运行时限。已保存的成果可以接续。")
        try:
            result = driver.run(
                **run_arguments, goal=goal, timeout_seconds=remaining,
                recover_from_artifacts=recover_from_artifacts,
                continue_from_saved_stage=continuing,
                checkpoint_requested=request_batch_checkpoint if batch_items else None,
            )
        except ProviderToolLoopError as exc:
            if (not _completion_workflow(meta) or not is_retryable_provider_transport_failure(exc)
                    or connection_retries >= 2 or time.monotonic() >= deadline):
                raise
            delay = min((5, 15)[connection_retries], max(0, deadline - time.monotonic()))
            connection_retries += 1
            context.heartbeat(progress={"stage": "NATIVE_SOURCE_AGENT", "task_id": meta["task_id"],
                                       "message": "模型连接暂时中断，正在从已保存成果自动接续。"})
            if not context.cancellation_requested():
                time.sleep(delay)
        else:
            if result.status == "CHECKPOINT":
                if planned_batch is not None:
                    run_source_item_batches(host, driver, context, planned_batch, goal=job.payload["goal"],
                                            deadline=deadline, feedback_pending=feedback_pending)
                    if not context.cancellation_requested() and not feedback_pending():
                        planned_completion = _source_completion_baseline(host, stage_index(root))
                if planned_completion is not None:
                    completed = _finish_source_document_from_stages(
                        container, root, meta, job, context, host, driver, result.receipt,
                        planned_completion, deadline=deadline, feedback_pending=feedback_pending,
                    )
                    if completed is not None:
                        return completed
                progress = _source_stage_progress(root)
                connection_retries = 0
            elif (not _completion_workflow(meta) or result.status != "FAILED"
                    or result.receipt.get("reason_code") != "PROVIDER_LOOP_STEP_LIMIT"
                    or time.monotonic() >= deadline or context.cancellation_requested()):
                break
            else:
                updated = _source_stage_progress(root)
                if updated <= progress:
                    break
                progress = updated
                connection_retries = 0
                context.heartbeat(progress={"stage": "NATIVE_SOURCE_AGENT", "task_id": meta["task_id"],
                                           "message": "已保存本批成果，正在自动接续剩余范围。"})
        brief = host.task_brief()
        brief["source_items_by_host"] = batch_items
        continuing = bool(brief.get("saved_artifacts"))
        if continuing:
            brief["from_saved_artifacts"] = True
        goal = source_document_goal(job.payload["goal"], origin=job.payload["origin"],
                                    phase=job.payload["phase"], reading_v1=host.reading_v1, brief=brief)
        save_task_brief(root, brief, goal)
    reject_failed_agent_attempt(result)
    if result.status != "COMPLETED" or not request_path.exists():
        return {
            "schema_version": "source-document-loop-result/v1",
            "status": result.status
            if result.status != "COMPLETED"
            else "NEEDS_CONTINUATION",
            "task_id": meta["task_id"],
            "runtime_receipt": dict(result.receipt),
            "application_saved": False,
            "message": result.final_message,
        }
    with _locked(root):
        if any(
            item["status"] == "PENDING"
            for item in _read(root / "controls.json")["steering"]
        ):
            raise NonRetryableJobError(
                error_code="source_loop_feedback_arrived",
                message="New feedback arrived before publication; continue the same source task.",
            )
        request = _read(request_path)
        return _publish_initial_graph(
            container, root, meta, job, context, result.receipt, request
        )


def _source_completion_baseline(host, current):
    """Select a fully covered pair without bypassing structural review or feedback."""
    from reqpilotx_server.application.agent_workflow.source_document_stages import read_stage

    if not current.get("MAP") or not current.get("ITEMS", {}).get("producer_path"):
        return None
    if host.full_workflow and not (host.task_root / "parser-plan.json").is_file():
        return None
    _, document_map = read_stage(host.task_root, "MAP")
    if document_map["evidence_state"] != "SUFFICIENT":
        return None
    map_pin = document_map["artifact_sha256"]
    if host.meta.get("request", {}).get("require_map_confirmation"):
        path = host.task_root / "map-confirmation.json"
        if not path.is_file() or _read(path).get("map_sha256") != map_pin:
            return None
    if host.source_ir_audit:
        map_path = host._path(current["MAP"]["producer_path"])
        audit = source_ir_audit_receipt_path(host.task_root, map_path.parent / "map-source-ir.json")
        if not audit.is_file():
            return None
        value = _read(audit)
        if value.get("source_sha256") != host.meta["source_sha256"] or value.get("unreadable_pages"):
            return None
    pointer, _ = read_stage(host.task_root, "ITEMS")
    baseline = _read(host._path(pointer["path"]))
    baseline_dir = host._path(pointer["producer_path"]).parent
    if _remaining_source_scopes(document_map, baseline, _read(baseline_dir / "table-previews.json")):
        return None
    head = _head(host.task_root)
    if head and (head["current"]["baseline_sha256"] != baseline["artifact_sha256"] or
                 any(item["status"] in {"OPEN", "UNRESOLVED"} for item in head["feedback"])):
        return None
    return baseline_dir


def _remaining_source_scopes(document_map, baseline, table_previews):
    from reqpilotx_server.application.agent_workflow.document_map_jobs import remaining_document_map_scope_ids
    from reqpilotx_server.application.agent_workflow.source_requirement_baseline import (
        DocumentMapArtifactV1,
        SourceRequirementBaselineArtifactV1,
    )

    return remaining_document_map_scope_ids(DocumentMapArtifactV1.model_validate(document_map),
        SourceRequirementBaselineArtifactV1.model_validate(baseline), table_previews)


def _finish_source_document_from_stages(container, root, meta, job, context, host, driver, runtime_receipt,
                                        baseline_dir, *, deadline, feedback_pending):
    from reqpilotx_server.application.agent_workflow.source_document_reasoning import run_source_document_reasoning
    from reqpilotx_server.application.agent_workflow.source_document_stages import STAGES, publish_stage, stage_index

    if context.cancellation_requested() or feedback_pending():
        return None
    state = _read(root / "runtime/run-state.json")
    if state.get("last_receipt") != runtime_receipt or not verified_provider_terminal_state(root / "runtime", state):
        raise ValueError("Host completion requires an actual retained provider checkpoint")
    current = stage_index(root)
    pins = {stage: current[stage]["artifact_sha256"] for stage in ("MAP", "ITEMS")}
    workspace = host.workspace
    head = _head(root)
    reviewed = host.review_dir / head["current"]["version_path"] if head else None
    phase_started = time.monotonic()

    def phase_tool(operation, **arguments):
        nonlocal phase_started
        host._pipeline_phase(PHASE_BY_OPERATION.get(operation))
        phase_started = time.monotonic()
        return _portable(root, operation, **arguments)

    def stage_artifact(stage, comparison):
        path = current.get(stage, {}).get("producer_path")
        produced = host._path(path) if path else None
        committed = reviewed / STAGES[{"DECOMPOSITION": "compile-decomposition",
                                      "ASSESSMENT": "compile-assessments"}[stage]][1] if reviewed else None
        if not committed or not committed.is_file():
            return produced
        if not produced:
            return committed
        saved_artifact, produced_artifact = _read(committed), _read(produced)
        compared_key = comparison if comparison in saved_artifact else "records"
        saved = saved_artifact[compared_key]
        generated = produced_artifact.get(compared_key, {})
        # Keep the review's effective judgments. A later stage checkpoint is
        # reusable only when it extends those same judgments.
        return produced if all(generated.get(key) == value for key, value in saved.items()) else committed

    def save_reasoning_stage(operation, arguments, identity):
        with _locked(root):
            if context.cancellation_requested() or feedback_pending():
                return False
            live = stage_index(root)
            if any(live.get(stage, {}).get("artifact_sha256") != pin for stage, pin in pins.items()):
                raise ValueError("Source evidence versions changed while reasoning was running")
            relative = {key: str(value.relative_to(workspace)) for key, value in arguments.items() if value is not None}
            artifact = _read(arguments["output_dir"] / STAGES[operation][1])
            evidence = {"artifact_sha256": artifact["artifact_sha256"]}
            host._record_producer({"operation": operation, "arguments": relative},
                                  evidence, evidence, phase_started, identity)
            pointer = publish_stage(root, workspace, operation, arguments, meta["source_sha256"])
            if not pointer or not pointer["current"]:
                raise ValueError("Reasoning output does not bind the current source items")
        return True

    source = host._path(meta["source_path"])
    artifacts = run_source_document_reasoning(workspace=workspace, baseline_dir=reviewed or baseline_dir,
        source_path=source, catalog_path=workspace / "knowledge/knowledge-catalog.json", policy=meta["analysis_policy"],
        goal=job.payload["goal"], driver=driver, context=context, deadline=deadline, feedback_pending=feedback_pending,
        run_tool=phase_tool, stage_saved=save_reasoning_stage, decomposition=stage_artifact("DECOMPOSITION", "dispositions"),
        assessments=stage_artifact("ASSESSMENT", "records"))
    if artifacts is None or context.cancellation_requested() or feedback_pending():
        return None
    arguments = {key: str(value.relative_to(workspace)) for key, value in
                 {"source": source, "baseline_dir": baseline_dir, **artifacts}.items()}
    open_review = {"operation": "review-open", "arguments": arguments}
    with _locked(root):
        if context.cancellation_requested() or feedback_pending():
            return None
        head = _head(root)
        interrupted_open = head is not None and not any(
            event["operation"] == "review-open" and event["arguments"].get("baseline_dir") == arguments["baseline_dir"]
            for event in _producers(root))
        if head is None or interrupted_open:
            host._record_artifacts()
    if head is None:
        response = host.invoke("reqpilot_run", open_review)
        if not response.get("success"):
            raise ValueError("Could not open the validated source review")
    elif interrupted_open and host.recover_invoked("reqpilot_run", open_review, runtime_receipt) is None:
        raise ValueError("Could not recover the original review opening")

    def export(review, version):
        host._pipeline_phase("DELIVERY")
        context.heartbeat(progress={"stage": "NATIVE_SOURCE_AGENT", "task_id": meta["task_id"],
                                    "message": "正在生成并校验与当前工作底稿同版的 Excel。"})
        output = review / "deliveries" / ("host-" + uuid4().hex)
        started = time.monotonic()
        delivery = _portable(root, "deliver", source=source, baseline_dir=version, output_dir=output)
        identity = {"origin": "HOST_VERIFIED_WORKFLOW", "thread_id": runtime_receipt["thread_id"],
                    "turn_id": runtime_receipt["turn_id"]}
        host._record_producer({"operation": "deliver", "arguments": {
            "source": str(source.relative_to(workspace)), "baseline_dir": str(version.relative_to(workspace)),
            "output_dir": str(output.relative_to(workspace))}}, delivery, delivery, started, identity)
        return output

    with _locked(root):
        if context.cancellation_requested() or feedback_pending():
            return None
        head = _head(root)
        if head is None:
            raise ValueError("The validated source review was not saved")
        if any(item["status"] in {"OPEN", "UNRESOLVED"} for item in head["feedback"]):
            return None
        review = workspace / "review"
        reviewed = review / head["current"]["version_path"]
        if head["current"]["baseline_sha256"] != pins["ITEMS"]:
            raise ValueError("Review baseline changed during completion")
        effective_changed = any(not (reviewed / path.name).is_file() or
                                _read(reviewed / path.name) != _read(path) for path in artifacts.values())
        old_policy_path = reviewed / "analysis-policy.json"
        old_policy = _read(old_policy_path) if old_policy_path.is_file() else {}
        policy_changed = any(old_policy.get(key) != meta["analysis_policy"][key] for key in ("status", "reason"))
        if effective_changed or policy_changed:
            stamp = uuid4().hex
            input_path = root / ("source-post-review-" + stamp + ".json")
            _write_json(input_path, {"schema_version": "reqpilot-review-revision/v1",
                       "expected_review_sha256": head["review_sha256"],
                       "expected_baseline_sha256": pins["ITEMS"]})
            updates = dict(artifacts)
            if policy_changed:
                policy_path = root / ("source-post-policy-" + stamp + ".json")
                _write_json(policy_path, {"source_sha256": meta["source_sha256"], **meta["analysis_policy"]})
                updates["analysis_policy"] = policy_path
            candidate = review / "candidates" / ("host-" + stamp)
            _portable(root, "review-revise", review_dir=review, input=input_path, output_dir=candidate, **updates)
            output = export(review, candidate)
            close_path = root / ("source-post-close-" + stamp + ".json")
            _write_json(close_path, {"expected_review_sha256": head["review_sha256"],
                "candidate_path": str(candidate.relative_to(review)), "delivery_path": str(output.relative_to(review))})
            _portable(root, "review-close", review_dir=review, input=close_path)
            head = _head(root)
        elif not head.get("delivery"):
            output = export(review, reviewed)
            _portable(root, "review-attach-delivery", review_dir=review,
                      delivery_dir=output, expected_review_sha256=head["review_sha256"])
            head = _head(root)
        if context.cancellation_requested():
            return None
        return _publish_initial_graph(container, root, meta, job, context, runtime_receipt,
            {"review_sha256": head["review_sha256"], "authority": "HOST_VERIFIED_WORKFLOW"})


def _publish_initial_graph(
    container, root, meta, job, context, runtime_receipt, request
):
    inputs = _verified_initial_inputs(root, meta, request["review_sha256"])
    from reqpilotx_server.application.agent_workflow.source_item_manual_publication import (
        current_manual_publication_context,
        attach_manual_publication_contexts,
    )

    predecessor = job.payload.get("native_graph_predecessor")
    manual_before = (
        current_manual_publication_context(
            container, meta["project_id"], meta["document_id"]
        )
        if predecessor
        else None
    )
    if job.payload["phase"] == "REVIEW":
        if not predecessor:
            raise ValueError(
                "Graph continuation requires its pinned application predecessor"
            )
        _require_review_predecessor(root, predecessor)
        live_graph = load_native_source_graph(
            meta["project_id"],
            meta["document_id"],
            meta["source_sha256"],
            container=container,
        )
        _, live_bundle, _, _ = _source_context(
            meta["project_id"], meta["document_id"], ()
        )
        if (
            live_graph is None
            or (getattr(live_graph, "publication", None) or {}).get("graph_pointer")
            != predecessor["graph_pointer"]
            or live_bundle["baseline"].artifact_sha256 != predecessor["baseline_sha256"]
            or live_bundle["document_map"].artifact_sha256
            != predecessor["document_map_sha256"]
        ):
            raise ValueError(
                "Application source graph or baseline changed before publication"
            )
    current, map_dir, capture_dir = (
        inputs["current"],
        inputs["map_dir"],
        inputs["capture_dir"],
    )
    values = {
        "source_sha256": meta["source_sha256"],
        "document_map": _read(current / "document-map.json"),
        "baseline": _read(current / "source-requirement-baseline.json"),
        "validation_receipt": _read(current / "validation-receipt.json"),
        "native_reference": inputs["native_reference"],
        "initial_document_map": inputs["initial_document_map"],
        "initial_native_reference": inputs["initial_native_reference"],
        "map_history": inputs["map_history"],
        "table_previews": _read(current / "table-previews.json"),
        "capture_receipt": _read(capture_dir / "manifest.json"),
        "map_compilation_receipt": _read(map_dir / "map-compilation-receipt.json"),
        "item_compilation_receipt": inputs["original_item_receipt"],
        "runtime_receipt": dict(runtime_receipt),
        "producer_receipts": inputs["producers"],
        "host_verification": {
            "review": inputs["verified"],
            "map_recompilation": inputs["map_recompilation"],
            "initial_item_producer_chain": inputs["item_producer_chain"],
            "source_page_returns": _source_page_return_receipts(
                root, meta["source_sha256"], runtime_receipt["thread_id"]
            ),
            **({'source_capture_chain':inputs['source_capture_chain']} if len(inputs.get('source_capture_chain',[])) > 1 else {}),
        },
        "plugin_bundle_sha256": meta.get("active_plugin_bundle_sha256")
        or meta["plugin_bundle_sha256"],
        "initial_plugin_bundle_sha256": meta["plugin_bundle_sha256"],
        "capability_epoch": meta.get("capability_epoch"),
        "predecessor_publication": predecessor,
    }
    expected_scopes = {
        "text:" + node["node_id"]
        for node in values["document_map"]["nodes"]
        if node.get("source_content")
    }
    expected_scopes.update(
        table["scope_id"] for table in values["document_map"]["logical_tables"]
    )
    values["final_scope_coverage"] = {
        "unprocessed_scope_ids": sorted(
            expected_scopes - set(values["baseline"]["covered_scope_ids"])
        )
    }
    if _completion_workflow(meta):
        values["final_scope_coverage"] = {
            "independent_image_scopes_checked": True,
            "unprocessed_scope_ids": sorted(_remaining_source_scopes(values["document_map"],
                values["baseline"], values["table_previews"])),
        }
    for key, name in (
        ("analysis_policy", "analysis-policy.json"),
        ("annotations", "image-annotations.json"),
        ("decomposition", "source-item-decomposition.json"),
        ("assessments", "source-item-assessments.json"),
        ("analysis_packet", "analysis-packet.json"),
        ("knowledge_catalog", "knowledge-catalog.json"),
    ):
        if (current / name).exists():
            values[key] = _read(current / name)
    workflow = None
    if _completion_workflow(meta):
        if meta.get("request", {}).get("full_workflow"):
            plan = _read(root / "parser-plan.json")
            if plan.get("source_sha256") != meta["source_sha256"]:
                raise ValueError("Parser inspection belongs to another original")
            values["host_verification"]["parser_plan"] = plan
        if "assessments" in values:
            catalog = _read(root / "workspace/knowledge/knowledge-catalog.json")
            if values["assessments"].get("catalog_sha256") != catalog["catalog_sha256"]:
                raise ValueError("Compliance assessment used a different project evidence catalog")
        workflow = source_pipeline_outcome(
            baseline=values["baseline"], decomposition=values.get("decomposition"),
            assessments=values.get("assessments"), analysis_policy=meta["analysis_policy"],
            remaining_scopes=values["final_scope_coverage"]["unprocessed_scope_ids"],
        )
        if values["document_map"]["evidence_state"] != "SUFFICIENT":
            workflow.update(phase="STRUCTURE", complete=False)
        if meta.get("workflow_version") == 3 and meta.get("request", {}).get("full_workflow"):
            map_source_ir = inputs["effective_map_dir"] / "map-source-ir.json"
            audit = _read(source_ir_audit_receipt_path(root, map_source_ir))
            if audit["source_sha256"] != meta["source_sha256"]:
                raise ValueError("SourceIR audit belongs to another original")
            values["host_verification"]["source_ir_audit"] = audit
            unreadable = audit["unreadable_pages"]
            if unreadable:
                workflow.update(phase="PARSER", complete=False, source_ir_unreadable_pages=len(unreadable))
    delivery = root / "workspace/review" / inputs["head"]["delivery"]["path"]
    values["delivery_receipt"] = _read(delivery / "delivery-receipt.json")
    values["matrix_snapshot"] = _read(delivery / "matrix-snapshot.json")
    values["matrix_snapshot_sha256"] = canonical_json_sha256(values["matrix_snapshot"])
    if request.get("authority") == "HOST_VERIFIED_WORKFLOW":
        if not workflow or not workflow["complete"]:
            raise ValueError("Host completion requires complete structural, source and reasoning coverage")
        values["host_verification"]["host_publication"] = {
            "authority": "HOST_VERIFIED_WORKFLOW",
            "provider_checkpoint_sha256": runtime_receipt["run_state_sha256"],
            "review_sha256": inputs["verified"]["review_sha256"],
            "baseline_sha256": values["baseline"]["artifact_sha256"],
            "workbook_sha256": values["delivery_receipt"]["xlsx_sha256"],
        }
    graph = seal_native_source_graph(**values)
    document = _require_project_document(meta["project_id"], meta["document_id"])
    if _document_source_sha256(document) != meta["source_sha256"]:
        raise ValueError("Uploaded source changed before initial graph publication")
    context.begin_publication()
    pointer = _write_private(
        container,
        project_id=meta["project_id"],
        document_id=meta["document_id"],
        namespace="working",
        stage="native-source-graph",
        value=graph,
    )
    result = {
        "schema_version": "source-document-loop-result/v1",
        "status": "SOURCE_GRAPH_READY"
        if graph["document_map"]["evidence_state"] == "SUFFICIENT"
        and not graph["final_scope_coverage"].get("unprocessed_scope_ids")
        and (workflow is None or workflow["complete"])
        else "SOURCE_GRAPH_PARTIAL",
        **({"workflow": workflow} if workflow else {}),
        "task_id": meta["task_id"],
        "source_sha256": meta["source_sha256"],
        "document_map_artifact_sha256": graph["document_map"]["artifact_sha256"],
        "baseline_sha256": graph["baseline"]["artifact_sha256"],
        "baseline_revision": graph["baseline"]["revision"],
        "native_source_graph_artifact": pointer,
        "expected_no_source_graph": predecessor is None,
        "expected_structure_head_verified": True,
        "expected_structure_head_revision_sha256": job.payload.get(
            "structure_head_revision_sha256"
        ),
        "application_saved": True,
        "transport_kind": runtime_receipt["transport_kind"],
        "is_human_accepted": False,
        "runtime_receipt": dict(runtime_receipt),
        "record_count": len(graph["baseline"]["records"]),
        "delivery_receipt": values["delivery_receipt"],
    }
    for key, result_key in (
        ("annotations", "annotations_artifact"),
        ("decomposition", "decomposition_artifact"),
        ("assessments", "assessments_artifact"),
    ):
        if values.get(key) is not None:
            result[result_key] = _write_private(
                container,
                project_id=meta["project_id"],
                document_id=meta["document_id"],
                namespace="working",
                stage="native-source-" + key,
                value=values[key],
            )
    if values.get("analysis_packet") is not None:
        result["analysis_input_artifact"] = _write_private(
            container,
            project_id=meta["project_id"],
            document_id=meta["document_id"],
            namespace="working",
            stage="native-source-analysis-input",
            value={
                "packet": values["analysis_packet"],
                "knowledge_catalog": values["knowledge_catalog"],
            },
        )
    result["source_ir_artifact"] = _write_private(
        container,
        project_id=meta["project_id"],
        document_id=meta["document_id"],
        namespace="working",
        stage="native-source-ir",
        value=_read(inputs["source_ir_path"]),
    )
    if predecessor:
        result.update(
            expected_live_baseline_sha256=predecessor["baseline_sha256"],
            expected_document_map_artifact_sha256=predecessor["document_map_sha256"],
            expected_native_source_graph_object_sha256=predecessor["graph_pointer"][
                "object_sha256"
            ],
            predecessor_native_source_graph_artifact=predecessor["graph_pointer"],
        )
    attach_manual_publication_contexts(
        result,
        container=container,
        project_id=meta["project_id"],
        document_id=meta["document_id"],
        previous_context=manual_before,
        document_map=values["document_map"],
        baseline=values["baseline"],
        table_previews=values["table_previews"],
        decomposition=values.get("decomposition"),
        annotations=values.get("annotations"),
    )
    return result
