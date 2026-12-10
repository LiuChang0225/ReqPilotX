"""Durable autonomous ReqPilotX review tasks using the portable tool workspace."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from reqpilotx_server.adapters.agents.native_task_runtime import (
    _write_json,
    native_loop_skill_paths,
)
from reqpilotx_server.adapters.agents.provider_tool_loop import (
    build_provider_tool_loop_driver,
    provider_loop_ready,
    provider_task_supported,
    TRANSPORT_KIND,
)
from reqpilotx_server.application.agent_workflow.document_map_jobs import _container, remaining_document_map_scope_ids
from reqpilotx_server.application.agent_workflow.native_loop_tools import NativeLoopToolHost
from reqpilotx_server.application.agent_workflow.native_loop_workspace import (
    export_current_review_input,
)
from reqpilotx_server.application.agent_workflow.native_structure_bridge import (
    _no_store_headers,
    _require_project_document,
)
from reqpilotx_server.application.agent_workflow.source_item_agent_jobs import (
    _source_context,
    _write_private,
    _read_private,
)
from reqpilotx_server.application.agent_workflow.source_item_classification_jobs import (
    _bound_review_feedback,
    _carry_review_feedback,
)
from reqpilotx_server.application.agent_workflow.source_requirement_baseline import (
    DocumentMapArtifactV1,
    SourceRequirementBaselineArtifactV1,
    SourceRequirementBaselineValidationReceiptV1,
    _record_scope_id,
    canonical_json_sha256,
)
from reqpilotx_server.application.agent_workflow.source_requirement_jobs import (
    publish_agent_source_item_revision,
    _load_product_baseline_artifact,
)
from reqpilotx_server.application.agent_workflow.source_pipeline import (
    PHASE_BY_OPERATION,
    reject_failed_agent_attempt,
    source_pipeline_outcome,
)
from reqpilotx_server.application.agent_workflow.source_evidence_lookup import (
    evidence_search_spec,
    lookup_frozen_evidence,
)
from reqpilotx_server.application.errors import ApplicationError
from reqpilotx_server.application.transport import ResponseSink
from reqpilotx_server.ports.job_queue import NonRetryableJobError
from reqpilotx_server.infrastructure.storage_lock import acquire_file_lease

LOOP_JOB_KIND = "agent.source-item.loop"
ENTRYPOINT = "source-item-workbench-v1"
TASK_SCHEMA = "source-item-loop-task/v1"
ACTIVE = {"PENDING", "RUNNING", "CANCEL_REQUESTED"}


class LoopStartRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str = Field(min_length=1, max_length=160)
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_baseline_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_document_map_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None)
    full_workflow: bool = Field(default=False, exclude_if=lambda value: not value)
    goal: str = Field(min_length=1, max_length=12000)
    origin: Literal["USER_REQUEST", "AGENT_SELF_REVIEW"] = "USER_REQUEST"
    source_item_ids: tuple[str, ...] = Field(default=(), max_length=512)
    feedback_ids: tuple[str, ...] = Field(default=(), max_length=128)


class LoopSteerRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str = Field(min_length=1, max_length=160)
    feedback: str = Field(min_length=1, max_length=12000)
    origin: Literal["USER_REQUEST", "AGENT_SELF_REVIEW"] = "USER_REQUEST"
    source_item_ids: tuple[str, ...] = Field(default=(), max_length=512)


class LoopControlRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str = Field(min_length=1, max_length=160)


class LoopResumeRequestV1(LoopControlRequestV1):
    goal: str = Field(
        default="继续读取当前反馈和已保存工件，完成剩余修订、自查、导出与保存。",
        min_length=1,
        max_length=12000,
    )
    origin: Literal["USER_REQUEST", "AGENT_SELF_REVIEW"] = "USER_REQUEST"
    source_item_ids: tuple[str, ...] = Field(default=(), max_length=512)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _task_root(container, project_id, document_id, task_id):
    if not re.fullmatch(r"loop-[0-9a-f]{32}", task_id):
        raise ApplicationError(status_code=404, detail="未找到这个 Agent 任务。")
    scope = canonical_json_sha256(
        {"project_id": project_id, "document_id": document_id}
    )
    return (
        container.settings.object_root / "runtime/native-loop-tasks" / scope / task_id
    )


@contextmanager
def _locked(root):
    with acquire_file_lease(root / "task.lock"):
        yield


def _existing(project_id, document_id, task_id):
    _require_project_document(project_id, document_id)
    container = _container()
    root = _task_root(container, project_id, document_id, task_id)
    if not (root / "task.json").is_file():
        raise ApplicationError(status_code=404, detail="当前文档没有这个 Agent 任务。")
    meta = _read(root / "task.json")
    if (meta["project_id"], meta["document_id"], meta["task_id"]) != (
        project_id,
        document_id,
        task_id,
    ):
        raise ApplicationError(status_code=409, detail="任务来源身份不一致。")
    return container, root, meta


def _portable(root, operation, **arguments):
    from reqpilotx_server.application.agent_workflow.native_loop_capabilities import (
        active_native_loop_plugin,
    )

    command = [
        sys.executable,
        str(active_native_loop_plugin(root) / "scripts/reqpilot.py"),
        operation,
    ]
    for name, value in arguments.items():
        if value is not None:
            for item in value if isinstance(value, (list, tuple)) else [value]:
                flag = '--' + name.replace('_', '-')
                command += [flag + '=' + str(item)] if name == 'query' else [flag, str(item)]
    child_environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    child_environment.pop("REQPILOT_OPENCODE_GO_API_KEY", None)
    if getattr(sys, "frozen", False):
        child_environment.update({
            "REQPILOT_FROZEN_PYTHON_CHILD": "1",
            "REQPILOT_FROZEN_PYTHON_SCRIPT_ROOT": str(active_native_loop_plugin(root)),
        })
    result = subprocess.run(
        command,
        cwd=root,
        text=True,
        capture_output=True,
        timeout=300,
        env=child_environment,
    )
    if result.returncode:
        raise ValueError((result.stderr or result.stdout)[-12000:])
    return json.loads(result.stdout)


def _record_feedback(root, entries, command_id):
    review = root / "review"
    head = _read(review / "workspace-manifest.json")
    path = root / ("feedback-" + canonical_json_sha256(command_id)[:24] + ".json")
    value = {"expected_review_sha256": head["review_sha256"], "feedback": entries}
    _write_json(path, value)
    return _portable(root, "review-feedback", review_dir=review, input=path)


def _enqueue(
    container,
    root,
    meta,
    *,
    command_id,
    goal,
    expected_baseline_sha256,
    origin=None,
    native_publication=None,
):
    identity = canonical_json_sha256(
        {
            "task_id": meta["task_id"],
            "command_id": command_id,
            "goal": goal,
            "origin": origin or meta["origin"],
        }
    )
    existing = container.jobs.get_by_idempotency(
        kind=LOOP_JOB_KIND, idempotency_key=identity
    )
    if existing:
        return existing
    job = container.jobs.enqueue(
        kind=LOOP_JOB_KIND,
        aggregate_type="sor-document",
        aggregate_id=meta["document_id"],
        idempotency_key=identity,
        priority=24,
        max_attempts=1,
        payload={
            "application_entrypoint": ENTRYPOINT,
            "project_id": meta["project_id"],
            "document_id": meta["document_id"],
            "task_id": meta["task_id"],
            "source_sha256": meta["source_sha256"],
            "baseline_sha256": expected_baseline_sha256,
            "expected_native_source_graph_object_sha256": (
                (native_publication or {}).get("graph_pointer") or {}
            ).get("object_sha256"),
            "goal": goal,
            "command_id": command_id,
            "origin": origin or meta["origin"],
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


def _public(container, root, meta):
    job = (
        container.jobs.get(meta["latest_job_id"]) if meta.get("latest_job_id") else None
    )
    runtime_path = root / "runtime/run-state.json"
    runtime = _read(runtime_path) if runtime_path.exists() else {}
    supported = provider_task_supported(meta, runtime)
    controls = _read(root / "controls.json")
    head = _read(root / "review/workspace-manifest.json")
    status = job.status.value if job else "PREPARING"
    active = status in ACTIVE
    non_cancellable = bool(job and job.progress.get("non_cancellable"))
    workflow = None
    if meta.get("request", {}).get("full_workflow"):
        phase = root / "workflow-phase.json"
        workflow = (job.result or {}).get("workflow") if status == "SUCCEEDED" else None
        workflow = workflow or {"phase": _read(phase)["phase"] if phase.is_file() else "DECOMPOSITION", "complete": False}
    return {
        "schema_version": TASK_SCHEMA,
        "task_id": meta["task_id"],
        "goal": meta.get("request", {}).get("goal", ""),
        "updated_at": job.updated_at.isoformat() if job else None,
        "job_id": job.job_id if job else None,
        "job_status": status,
        "runtime_status": runtime.get("status", "NOT_STARTED"),
        "thread_id": runtime.get("thread_id"),
        "turn_id": runtime.get("turn_id"),
        "source_sha256": meta["source_sha256"],
        "initial_baseline_sha256": meta["initial_baseline_sha256"],
        "working_baseline_sha256": head["current"]["baseline_sha256"],
        "review_sha256": head["review_sha256"],
        **({"workflow": workflow, "analysis_policy": meta["analysis_policy"], "task_mode": "WORKING_BASELINE"} if workflow else {}),
        "origin": meta["origin"],
        "progress": job.progress if job else {},
        "result": job.result if job and status == "SUCCEEDED" else None,
        "business_status": (job.result or {}).get("status")
        if job and status == "SUCCEEDED"
        else None,
        "error_code": job.error_code if job else "",
        "error_message": job.error_message if job else "",
        "pending_feedback_count": sum(
            item["status"] == "PENDING" for item in controls["steering"]
        ),
        "open_review_feedback_count": sum(
            item["status"] != "ADDRESSED" for item in head["feedback"]
        ),
        "can_steer": supported and not (active and non_cancellable),
        "can_interrupt": active and not non_cancellable,
        "can_resume": supported and not active,
        "is_human_accepted": False,
        "configured_plugin_bundle_sha256": meta.get("active_plugin_bundle_sha256")
        or meta.get("plugin_bundle_sha256"),
        "active_capability_epoch_id": (runtime.get("capability_epoch") or {}).get(
            "epoch_id"
        ),
        "configured_capability_epoch_id": (meta.get("capability_epoch") or {}).get(
            "epoch_id"
        ),
    }


def start_source_item_loop(
    project_id: str,
    document_id: str,
    payload: LoopStartRequestV1,
    response: ResponseSink,
):
    response.headers.update(_no_store_headers())
    container = _container()
    if not provider_loop_ready(container.settings):
        raise ApplicationError(
            status_code=503, detail="当前自主 Agent 执行器尚未配置。"
        )
    task_id = (
        "loop-"
        + canonical_json_sha256(
            {
                "project_id": project_id,
                "document_id": document_id,
                **payload.model_dump(mode="json"),
            }
        )[:32]
    )
    root = _task_root(container, project_id, document_id, task_id)
    _require_project_document(project_id, document_id)
    if (root / "task.json").exists():
        return _public(container, root, _read(root / "task.json"))
    _, bundle, _, _ = _source_context(project_id, document_id, payload.source_item_ids)
    baseline = bundle["baseline"]
    if (
        baseline.source_sha256 != payload.expected_source_sha256
        or baseline.artifact_sha256 != payload.expected_baseline_sha256
        or (payload.expected_document_map_sha256 is not None
            and bundle["document_map"].artifact_sha256 != payload.expected_document_map_sha256)
    ):
        raise ApplicationError(
            status_code=409, detail="原文工作版已改变，请刷新后提出修改。"
        )
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _locked(root):
        if (root / "task.json").exists():
            return _public(container, root, _read(root / "task.json"))
        if (
            (root / "import").exists()
            or (root / "review").exists()
            or (root / "plugin").exists()
        ):
            raise ApplicationError(
                status_code=409,
                detail="这个任务的准备过程未完成，保留现场供恢复；请勿重复覆盖。",
            )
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
        exported = export_current_review_input(
            project_id,
            document_id,
            root / "import",
            expected_baseline_sha256=baseline.artifact_sha256,
            native_publication=bundle.get("native_publication"),
            **({"full_workflow": True} if payload.full_workflow else {}),
        )
        _portable(
            root,
            "review-open",
            review_dir=root / "review",
            baseline_dir=root / "import",
            source=exported["source_path"],
        )
        initial_feedback = [] if payload.full_workflow else [
            {
                "origin": "USER"
                if payload.origin == "USER_REQUEST"
                else "AGENT_SELF_REVIEW",
                "text": payload.goal,
                "source_item_ids": list(payload.source_item_ids),
                "rationale": "Application task goal; no human acceptance is claimed.",
            }
        ]
        for feedback in _bound_review_feedback(
            project_id,
            document_id,
            baseline,
            set(payload.source_item_ids)
            or {r.source_record_id for r in baseline.records},
            payload.feedback_ids,
        ):
            initial_feedback.append(
                {
                    "origin": "USER",
                    "text": feedback.get("message")
                    or feedback.get("feedback")
                    or feedback.get("text")
                    or json.dumps(feedback, ensure_ascii=False),
                    "source_item_ids": [feedback["source_record_id"]],
                    "rationale": "Existing source-bound feedback "
                    + feedback["feedback_id"],
                }
            )
        if initial_feedback:
            _record_feedback(root, initial_feedback, payload.command_id)
        meta = {
            "schema_version": TASK_SCHEMA,
            "runtime_kind": TRANSPORT_KIND,
            "task_id": task_id,
            "project_id": project_id,
            "document_id": document_id,
            "source_sha256": baseline.source_sha256,
            "document_map_sha256": bundle["document_map"].artifact_sha256,
            "initial_baseline_sha256": baseline.artifact_sha256,
            "origin": payload.origin,
            "plugin_bundle_sha256": capability["bundle_sha256"],
            "plugin_capability_source": capability["capability_source"],
            "engine_core_identity": (
                capability.get("engine_release") or {}
            ).get("core_identity"),
            "source_item_ids": list(payload.source_item_ids),
            "feedback_ids": list(payload.feedback_ids),
            "request": payload.model_dump(mode="json"),
            **({"analysis_policy": exported["analysis_policy"], "knowledge_catalog_sha256": exported["knowledge_catalog_sha256"]}
               if payload.full_workflow else {}),
            "latest_job_id": None,
        }
        _write_json(root / "controls.json", {"steering": [], "interrupt_commands": []})
        _write_json(root / "task.json", meta)
        _enqueue(
            container,
            root,
            meta,
            command_id=payload.command_id,
            goal=payload.goal,
            expected_baseline_sha256=baseline.artifact_sha256,
            **({"native_publication": bundle["native_publication"]} if bundle.get("native_publication") else {}),
        )
        return _public(container, root, meta)


def get_source_item_loop(
    project_id: str, document_id: str, task_id: str, response: ResponseSink
):
    response.headers.update(_no_store_headers())
    container, root, meta = _existing(project_id, document_id, task_id)
    if meta.get("job_kind") == "agent.source-item.extract-loop":
        from reqpilotx_server.application.agent_workflow.source_document_loop_jobs import (
            _public as raw_public,
        )

        return _generic_task_view(raw_public(container, root, meta))
    return _public(container, root, meta)


def get_latest_source_item_loop(
    project_id: str, document_id: str, response: ResponseSink
):
    response.headers.update(_no_store_headers())
    _require_project_document(project_id, document_id)
    container = _container()
    candidates = [
        container.jobs.get_latest(
            kind=kind, aggregate_type="sor-document", aggregate_id=document_id
        )
        for kind in (LOOP_JOB_KIND, "agent.source-item.extract-loop")
    ]
    candidates = [
        job for job in candidates if job and job.payload.get("project_id") == project_id
    ]
    job = (
        max(candidates, key=lambda item: getattr(item, "created_at", item.updated_at))
        if candidates
        else None
    )
    if not job or job.payload.get("project_id") != project_id:
        return {
            "schema_version": TASK_SCHEMA,
            "task_id": None,
            "job_status": "NOT_STARTED",
        }
    _, root, meta = _existing(project_id, document_id, job.payload["task_id"])
    if meta.get("job_kind") == "agent.source-item.extract-loop":
        from reqpilotx_server.application.agent_workflow.source_document_loop_jobs import (
            _public as raw_public,
        )

        return _generic_task_view(raw_public(container, root, meta))
    return _public(container, root, meta)


def _generic_task_view(value):
    return {
        **value,
        "schema_version": TASK_SCHEMA,
        "task_mode": "RAW_SOURCE",
        "initial_baseline_sha256": value.get("initial_baseline_sha256"),
    }


def get_source_item_loop_events(
    project_id: str,
    document_id: str,
    task_id: str,
    response: ResponseSink,
    after: int = 0,
    limit: int = 100,
    include_message_deltas: bool = False,
):
    response.headers.update(_no_store_headers())
    _, root, _ = _existing(project_id, document_id, task_id)
    if after < 0 or not 1 <= limit <= 500:
        raise ApplicationError(status_code=422, detail="运行记录游标或数量无效。")
    path = root / "runtime/events.jsonl"
    if not path.exists():
        return {
            "schema_version": "source-item-loop-events/v1",
            "events": [],
            "next_cursor": 0,
        }
    events = []
    with path.open("rb") as stream:
        if after > path.stat().st_size:
            raise ApplicationError(status_code=409, detail="运行记录游标超出当前范围。")
        stream.seek(after)
        while len(events) < limit:
            position = stream.tell()
            line = stream.readline()
            if not line or not line.endswith(b"\n"):
                stream.seek(position)
                break
            event = json.loads(line)
            allowed_types = {
                "thread/started",
                "turn/started",
                "turn/completed",
                "agent_message",
                "tool_started",
                "tool_completed",
                "steering_delivered",
                "steering_failed",
                "runtime_error",
                "runtime_service_error",
                "runtime_service_status",
                "context_compaction",
                "capability_activated",
            }
            if include_message_deltas:
                allowed_types.update({"agent_message_start", "agent_message_delta"})
            if event.get("type", "").startswith("agent_message") and event.get("phase") not in {None, "commentary", "final", "final_answer", "reply"}:
                continue
            if event.get("type") not in allowed_types:
                continue
            fields = {
                "attempt_id",
                "time_unix",
                "type",
                "thread_id",
                "turn_id",
                "status",
                "phase",
                "message_id",
                "version",
                "delta",
                "text",
                "call_id",
                "name",
                "arguments_sha256",
                "response_sha256",
                "success",
                "command_sha256",
                "reason_code",
                "will_retry",
                "error_sha256",
                "epoch_id",
                "previous_bundle_sha256",
                "bundle_sha256",
                "origin",
                "authorization_reference",
            }
            from reqpilotx_server.application.agent_workflow.native_loop_progress import native_tool_activity
            activity_message = native_tool_activity(event)
            events.append({**{key: value for key, value in event.items() if key in fields},
                **({"message": activity_message} if activity_message else {}), "event_cursor": stream.tell()})
        cursor = stream.tell()
    return {
        "schema_version": "source-item-loop-events/v1",
        "events": events,
        "next_cursor": cursor,
    }


def steer_source_item_loop(
    project_id: str,
    document_id: str,
    task_id: str,
    payload: LoopSteerRequestV1,
    response: ResponseSink,
):
    response.headers.update(_no_store_headers())
    container, root, initial_meta = _existing(project_id, document_id, task_id)
    if initial_meta.get("job_kind") == "agent.source-item.extract-loop":
        from reqpilotx_server.application.agent_workflow.source_document_loop_jobs import (
            steer_source_document_loop,
        )

        return _generic_task_view(
            steer_source_document_loop(
                project_id, document_id, task_id, payload, response
            )
        )
    with _locked(root):
        state_path = root / "runtime/run-state.json"
        if not provider_task_supported(_read(root / "task.json"), _read(state_path) if state_path.is_file() else {}):
            raise ApplicationError(status_code=409, detail="此任务的运行时已移除。请从原文发起新任务。")
        meta, controls = _read(root / "task.json"), _read(root / "controls.json")
        previous = next(
            (
                item
                for item in controls["steering"]
                if item["command_id"] == payload.command_id
            ),
            None,
        )
        value = payload.model_dump(mode="json")
        if previous:
            if previous["request_sha256"] != canonical_json_sha256(value):
                raise ApplicationError(
                    status_code=409, detail="相同反馈命令不能替换成不同内容。"
                )
            return _public(container, root, meta)
        job = container.jobs.get(meta["latest_job_id"])
        if job and job.status.value in ACTIVE and job.progress.get("non_cancellable"):
            raise ApplicationError(
                status_code=409, detail="正在保存本轮结果，请待保存完成后继续提出修改。"
            )
        receipt = _record_feedback(
            root,
            [
                {
                    "origin": "USER"
                    if payload.origin == "USER_REQUEST"
                    else "AGENT_SELF_REVIEW",
                    "text": payload.feedback,
                    "source_item_ids": list(payload.source_item_ids),
                }
            ],
            payload.command_id,
        )
        controls["steering"].append(
            {
                "command_id": payload.command_id,
                "request_sha256": canonical_json_sha256(value),
                "status": "PENDING",
                "text": payload.feedback,
                "origin": payload.origin,
                "source_item_ids": list(payload.source_item_ids),
                "feedback_ids": receipt["added_feedback_ids"],
                "review_sha256": receipt["review_sha256"],
            }
        )
        _write_json(root / "controls.json", controls)
        return _public(container, root, meta)


def interrupt_source_item_loop(
    project_id: str,
    document_id: str,
    task_id: str,
    payload: LoopControlRequestV1,
    response: ResponseSink,
):
    response.headers.update(_no_store_headers())
    container, root, initial_meta = _existing(project_id, document_id, task_id)
    if initial_meta.get("job_kind") == "agent.source-item.extract-loop":
        from reqpilotx_server.application.agent_workflow.source_document_loop_jobs import (
            interrupt_source_document_loop,
        )

        return _generic_task_view(
            interrupt_source_document_loop(
                project_id, document_id, task_id, payload, response
            )
        )
    with _locked(root):
        meta, controls = _read(root / "task.json"), _read(root / "controls.json")
        job = container.jobs.get(meta["latest_job_id"])
        if payload.command_id not in controls["interrupt_commands"]:
            if job and job.status.value in ACTIVE:
                container.jobs.request_cancel(job.job_id)
            controls["interrupt_commands"].append(payload.command_id)
            _write_json(root / "controls.json", controls)
        return _public(container, root, meta)


def resume_source_item_loop(
    project_id: str,
    document_id: str,
    task_id: str,
    payload: LoopResumeRequestV1,
    response: ResponseSink,
):
    response.headers.update(_no_store_headers())
    container, root, initial_meta = _existing(project_id, document_id, task_id)
    if initial_meta.get("job_kind") == "agent.source-item.extract-loop":
        from reqpilotx_server.application.agent_workflow.source_document_loop_jobs import (
            resume_source_document_loop,
        )

        return _generic_task_view(
            resume_source_document_loop(
                project_id, document_id, task_id, payload, response
            )
        )
    with _locked(root):
        state_path = root / "runtime/run-state.json"
        if not provider_task_supported(_read(root / "task.json"), _read(state_path) if state_path.is_file() else {}):
            raise ApplicationError(status_code=409, detail="此任务的运行时已移除。请从原文发起新任务。")
        meta = _read(root / "task.json")
        latest = (
            container.jobs.get(meta["latest_job_id"])
            if meta.get("latest_job_id")
            else None
        )
        if latest and latest.status.value in ACTIVE:
            if latest.payload["command_id"] == payload.command_id:
                return _public(container, root, meta)
            raise ApplicationError(
                status_code=409, detail="当前任务仍在执行，请直接补充反馈或先停止。"
            )
        _, bundle, _, _ = _source_context(project_id, document_id, ())
        baseline = bundle["baseline"]
        if (
            baseline.source_sha256 != meta["source_sha256"]
            or bundle["document_map"].artifact_sha256 != meta["document_map_sha256"]
        ):
            raise ApplicationError(
                status_code=409, detail="来源或原文组织已改变，请建立同源的新任务。"
            )
        known = {meta["initial_baseline_sha256"]}
        known.update(
            _read(path)["current"]["baseline_sha256"]
            for path in (root / "review/reviews").glob("*.json")
        )
        if baseline.artifact_sha256 not in known:
            raise ApplicationError(
                status_code=409, detail="应用已出现其它修订，请基于最新工作版创建任务。"
            )
        command_log = meta.setdefault("resume_commands", {})
        request_sha = canonical_json_sha256(payload.model_dump(mode="json"))
        if (
            payload.command_id in command_log
            and command_log[payload.command_id] != request_sha
        ):
            raise ApplicationError(
                status_code=409, detail="相同接续命令不能替换为不同内容。"
            )
        if payload.command_id not in command_log:
            if not meta.get("request", {}).get("full_workflow") or "goal" in payload.model_fields_set or payload.source_item_ids:
                _record_feedback(
                    root,
                    [{
                        "origin": "USER" if payload.origin == "USER_REQUEST" else "AGENT_SELF_REVIEW",
                        "text": payload.goal, "source_item_ids": list(payload.source_item_ids),
                    }],
                    payload.command_id,
                )
            command_log[payload.command_id] = request_sha
            if meta.get("source_item_ids"):
                meta["source_item_ids"] = sorted(set(meta["source_item_ids"]) | set(payload.source_item_ids))
            _write_json(root / "task.json", meta)
        _enqueue(
            container,
            root,
            meta,
            command_id=payload.command_id,
            goal=payload.goal,
            expected_baseline_sha256=baseline.artifact_sha256,
            origin=payload.origin,
            native_publication=bundle.get("native_publication"),
        )
        return _public(container, root, meta)


def _revision_scope_ids(previous, successor, diff):
    affected = set(diff.get("affected_scope_ids", ()))
    changed = set(diff.get("created_source_item_ids", ())) | set(diff.get("retired_source_item_ids", ())) | set(diff.get("restored_source_item_ids", ()))
    changes = diff.get("changes", [])
    if isinstance(changes, list):
        changed.update(change["source_item_id"] for change in changes)
    else:
        changed.update(diff.get("source_rebinding", {}).get("rebound_source_item_ids", ()))
    changed.update(change["source_item_id"] for change in diff.get("annotation_changes", ()))
    for record in (*previous.records, *successor.records):
        if record.source_record_id in changed:
            affected.add(_record_scope_id(record))
    if isinstance(changes, dict):
        for node_id in changes.get("changed_node_ids", ()):
            affected.add(f"text:{node_id}")
    return tuple(sorted(affected))


def _addressed_application_feedback(meta, head):
    prefix = "Existing source-bound feedback "
    known = set(meta.get("feedback_ids", []))
    return tuple(sorted({
        item["rationale"].removeprefix(prefix)
        for item in head.get("feedback", [])
        if item["status"] == "ADDRESSED" and item.get("rationale", "").startswith(prefix)
        and item["rationale"].removeprefix(prefix) in known
    }))


class _FocusedReviewToolHost(NativeLoopToolHost):
    def __init__(self, *, task_root, focus_ids, **kwargs):
        super().__init__(**kwargs)
        self.task_root = task_root
        self.focus_ids = frozenset(focus_ids)
        self.original = SourceRequirementBaselineArtifactV1.model_validate(
            _read(task_root / "import/source-requirement-baseline.json")
        )

    def _selection(self):
        head = _read(self.workspace / "workspace-manifest.json")
        current_dir = self._path(head["current"]["version_path"])
        baseline = SourceRequirementBaselineArtifactV1.model_validate(_read(current_dir / "source-requirement-baseline.json"))
        steering = _read(self.task_root / "controls.json")["steering"]
        focus = self.focus_ids | {sid for entry in steering for sid in entry.get("source_item_ids", ())}
        records = {r.source_record_id: r for r in (*self.original.records, *baseline.records)}
        scopes = {_record_scope_id(records[sid]) for sid in focus if sid in records}
        nodes = {records[sid].node_id for sid in focus if sid in records}
        mixed = [(r.logical_table_scope_id, f"text:{r.node_id}")
                 for r in records.values() if r.logical_table_scope_id and r.text_bindings and not r.image_bindings]
        scopes.update(text for table, text in mixed if table in scopes)
        scopes.update(table for table, text in mixed if text in scopes)
        active = {r.source_record_id for r in baseline.records if r.source_record_id in focus}
        retired_scopes = {_record_scope_id(records[sid]) for sid in focus - active if sid in records}
        active.update(r.source_record_id for r in baseline.records if _record_scope_id(r) in retired_scopes)
        return baseline, active, scopes, nodes

    def invoke(self, name, args):
        if name != "reqpilot_run" or args.get("operation") not in {"review-packet", "review-revise", "review-close"}:
            return super().invoke(name, args)
        operation = args["operation"]
        arguments = args.get("arguments", {})
        try:
            baseline, ids, scopes, nodes = self._selection()
            if operation == "review-packet":
                if not arguments.get("source_item_id") and ids:
                    args = {**args, "arguments": {**arguments, "source_item_id": sorted(ids)}}
            else:
                value = _read(self._path(arguments["input"]))
                if operation == "review-revise":
                    changed_items = {item["source_record_id"] for item in value.get("decisions", [])}
                    for field in ("visual_readings", "annotation_updates"):
                        changed_items.update(item["source_item_id"] for item in value.get(field, []))
                    affected = set((value.get("scope_revision") or {}).get("affected_scope_ids", ()))
                    if changed_items - ids or affected - scopes:
                        raise ValueError("本次反馈只授权修改所选条目及其关联原文范围。其它内容可读取供核对。")
                else:
                    directory = self._path(value["candidate_path"])
                    diff = _read(directory / "revision-diff.json")
                    successor = SourceRequirementBaselineArtifactV1.model_validate(_read(directory / "source-requirement-baseline.json"))
                    affected = set(_revision_scope_ids(baseline, successor, diff))
                    if affected - scopes - {f"text:{node_id}" for node_id in nodes}:
                        raise ValueError("候选工作版超出反馈范围，请保持其它原文条目及结构。")
        except (OSError, TypeError, KeyError, ValueError) as exc:
            return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
        return super().invoke(name, args)


class _SavedBaselineToolHost(NativeLoopToolHost):
    _catalog = "versions/initial/knowledge-catalog.json"

    def __init__(self, *, task_root, analysis_policy, **kwargs):
        super().__init__(**kwargs)
        self.task_root = task_root
        self.analysis_policy = analysis_policy

    def specs(self):
        return [*super().specs(), evidence_search_spec()]

    def invoke(self, name, args):
        if name == "reqpilot_find_evidence":
            if self.analysis_policy["status"] == "SKIPPED":
                return self._text({"status": "SKIPPED", "reason": self.analysis_policy["reason"]})
            try:
                catalog = self._path(self._catalog)
                self._trusted_input(catalog)
                return self._text(lookup_frozen_evidence(catalog, args))
            except (KeyError, OSError, TypeError, ValueError) as exc:
                return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
        if name != "reqpilot_run":
            return super().invoke(name, args)
        operation = args.get("operation")
        if PHASE_BY_OPERATION.get(operation) in {"PARSER", "STRUCTURE", "SOURCE_ITEMS"}:
            return self._text({"status": "SAVED_BASELINE_ALREADY_AVAILABLE",
                "next": "Read the existing review bundle and continue with decomposition and assessment."})
        if operation in {"analysis-packet", "compile-assessments"} and self.analysis_policy["status"] == "SKIPPED":
            return self._text({"status": "SKIPPED", "reason": self.analysis_policy["reason"],
                "next": "Save the decomposition and deliver the draft without automatic compliance analysis."})
        if operation == "analysis-packet":
            arguments = args.get("arguments", {})
            try:
                if remaining := self._undecided_analysis_parents(arguments):
                    return self._text({"status": "WAITING_FOR_DECOMPOSITION", "remaining_count": len(remaining),
                        "source_item_ids": sorted(remaining)[:20],
                        "next": "Save KEEP or SPLIT for the current requirements before analysis."})
            except (KeyError, ValueError, OSError, TypeError) as exc:
                return {"success": False, "content_items": [{"type": "inputText", "text": str(exc)}]}
            args = {**args, "arguments": {**arguments, "knowledge_catalog": self._catalog}}
        if phase := PHASE_BY_OPERATION.get(operation):
            path = self.task_root / "workflow-phase.json"
            if not path.is_file() or _read(path).get("phase") != phase:
                _write_json(path, {"phase": phase})
        return super().invoke(name, args)


def _saved_baseline_for_reasoning(host):
    head = _read(host.workspace / "workspace-manifest.json")
    if (host._path(head["source"]["path"]).suffix.lower() != ".pdf"
            or any(item["status"] in {"OPEN", "UNRESOLVED"} for item in head["feedback"])):
        return None
    directory = host._path(head["current"]["version_path"])
    document_map = DocumentMapArtifactV1.model_validate(_read(directory / "document-map.json"))
    baseline = SourceRequirementBaselineArtifactV1.model_validate(_read(directory / "source-requirement-baseline.json"))
    if document_map.evidence_state != "SUFFICIENT" or remaining_document_map_scope_ids(
            document_map, baseline, _read(directory / "table-previews.json")):
        return None
    return head, directory


def _finish_saved_baseline(container, root, meta, job, context, host, driver, head, baseline_dir):
    from reqpilotx_server.application.agent_workflow.source_document_reasoning import run_source_document_reasoning

    workspace = host.workspace
    source = host._path(head["source"]["path"])
    catalog = baseline_dir / "knowledge-catalog.json"
    binding = {"baseline_sha256": head["current"]["baseline_sha256"],
               "catalog_sha256": meta["knowledge_catalog_sha256"]}
    if _read(catalog)["catalog_sha256"] != binding["catalog_sha256"]:
        raise ValueError("Frozen project catalog changed before saved-baseline reasoning")
    checkpoint = root / "reasoning-checkpoint.json"
    saved = _read(checkpoint) if checkpoint.is_file() else {}
    if saved.get("binding") != binding:
        saved = {"binding": binding, "stages": {}}
    names = {"compile-decomposition": "source-item-decomposition.json",
             "compile-assessments": "source-item-assessments.json"}

    def pending_feedback():
        controls = _read(root / "controls.json")
        return any(item["status"] == "PENDING" for item in controls["steering"])

    def saved_artifact(operation):
        entry = saved["stages"].get(operation)
        if entry:
            path = host._path(entry["path"])
            if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError("Saved reasoning stage changed")
            return path
        path = baseline_dir / names[operation]
        return path if path.is_file() else None

    def run_tool(operation, **arguments):
        if phase := PHASE_BY_OPERATION.get(operation):
            _write_json(root / "workflow-phase.json", {"phase": phase})
        return _portable(root, operation, **arguments)

    def persist_stage(operation, arguments, identity):
        with _locked(root):
            if context.cancellation_requested() or pending_feedback():
                return False
            if _read(workspace / "workspace-manifest.json")["review_sha256"] != head["review_sha256"]:
                raise ValueError("Review changed during saved-baseline reasoning")
            path = arguments["output_dir"] / names[operation]
            saved["stages"][operation] = {"path": str(path.relative_to(workspace)),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "evidence": identity}
            _write_json(checkpoint, saved)
        return True

    artifacts = run_source_document_reasoning(workspace=workspace, baseline_dir=baseline_dir,
        source_path=source, catalog_path=catalog, policy=meta["analysis_policy"],
        goal=job.payload["goal"], driver=driver, context=context, deadline=time.monotonic() + 1800,
        feedback_pending=pending_feedback, run_tool=run_tool, stage_saved=persist_stage,
        decomposition=saved_artifact("compile-decomposition"), assessments=saved_artifact("compile-assessments"))
    with _locked(root):
        if artifacts is None or context.cancellation_requested() or pending_feedback():
            return {"schema_version": "source-item-loop-result/v1", "task_id": meta["task_id"],
                    "status": "NEEDS_CONTINUATION", "application_saved": False}
        if _read(workspace / "workspace-manifest.json")["review_sha256"] != head["review_sha256"]:
            raise ValueError("Saved review is no longer current")
        if head.get("delivery") and all((baseline_dir / path.name).is_file()
                and (baseline_dir / path.name).read_bytes() == path.read_bytes() for path in artifacts.values()):
            current, output = head, host._path(head["delivery"]["path"])
        else:
            revision_input = workspace / ("host-revision-" + uuid4().hex + ".json")
            _write_json(revision_input, {"schema_version": "reqpilot-review-revision/v1",
                "expected_review_sha256": head["review_sha256"], "expected_baseline_sha256": binding["baseline_sha256"]})
            candidate = workspace / ("host-candidate-" + uuid4().hex)
            _portable(root, "review-revise", review_dir=workspace, input=revision_input, output_dir=candidate,
                      analysis_policy=baseline_dir / "analysis-policy.json", **artifacts)
            output = workspace / "deliveries" / ("host-" + uuid4().hex)
            run_tool("deliver", source=source, baseline_dir=candidate, output_dir=output)
            close = workspace / ("host-close-" + uuid4().hex + ".json")
            _write_json(close, {"expected_review_sha256": head["review_sha256"],
                "candidate_path": str(candidate.relative_to(workspace)), "delivery_path": str(output.relative_to(workspace))})
            current = _portable(root, "review-close", review_dir=workspace, input=close)
        if context.cancellation_requested():
            return {"schema_version": "source-item-loop-result/v1", "task_id": meta["task_id"],
                    "status": "INTERRUPTED", "application_saved": False}
        proof = {"transport_kind": "HOST_VERIFIED_WORKFLOW", "source_sha256": meta["source_sha256"],
                 "baseline_sha256": binding["baseline_sha256"], "catalog_sha256": binding["catalog_sha256"],
                 "review_sha256": current["review_sha256"], "stages": saved["stages"],
                 "workbook_sha256": _read(output / "delivery-receipt.json")["xlsx_sha256"]}
        return _publish_loop(container, root, meta, job, context, proof, {"review_sha256": current["review_sha256"]})


def run_durable_source_item_loop(job, context):
    container, root, meta = _existing(
        job.payload["project_id"], job.aggregate_id, job.payload["task_id"]
    )
    if (
        meta["latest_job_id"] != job.job_id
        or job.payload.get("application_entrypoint") != ENTRYPOINT
    ):
        raise NonRetryableJobError(
            error_code="native_loop_job_superseded",
            message="The native task delivery is no longer current.",
        )
    state_path = root / "runtime/run-state.json"
    if not provider_task_supported(meta, _read(state_path) if state_path.is_file() else {}):
        raise NonRetryableJobError(
            error_code="agent_task_runtime_retired",
            message="Start a new task with the configured provider. This task has no supported runtime binding.",
        )
    publish_path = root / ("publish-request-" + job.job_id + ".json")
    if job.payload.get("finalization"):
        from reqpilotx_server.application.agent_workflow.native_loop_finalization import (
            run_native_loop_finalization,
        )

        return run_native_loop_finalization(container, root, meta, job, context)

    def publication_request(review_sha):
        verified = _portable(root, "review-verify", review_dir=root / "review")
        if verified["review_sha256"] != review_sha:
            raise ValueError("The review changed before publication request")
        _write_json(publish_path, {"review_sha256": review_sha, "job_id": job.job_id})
        return {
            "status": "PUBLICATION_REQUEST_RECORDED",
            "review_sha256": review_sha,
            "application_saved": False,
            "next": "Finish this Agent turn. Host validates and saves after terminal completion.",
        }

    from reqpilotx_server.application.agent_workflow.native_loop_capabilities import (
        native_loop_plugin_for_job,
    )

    plugin_root = native_loop_plugin_for_job(root, meta, job.payload)
    full_workflow = meta.get("request", {}).get("full_workflow") is True
    focus_ids = meta.get("source_item_ids", ()) or meta.get("request", {}).get("source_item_ids", ())
    if full_workflow:
        host_type, options = _SavedBaselineToolHost, {"task_root": root, "analysis_policy": meta["analysis_policy"]}
    elif focus_ids:
        host_type, options = _FocusedReviewToolHost, {"task_root": root, "focus_ids": focus_ids}
    else:
        host_type, options = NativeLoopToolHost, {}
    host = host_type(
        workspace=root / "review",
        plugin_root=plugin_root,
        publish_request=publication_request,
        **options,
    )

    def pending_steer():
        with _locked(root):
            controls = _read(root / "controls.json")
            pending = next(
                (item for item in controls["steering"] if item["status"] == "PENDING"),
                None,
            )
            if not pending:
                return None
            return (
                pending["command_id"],
                "新增已保存反馈（"
                + pending["origin"]
                + "）："
                + pending["text"]
                + "。请重新读取review-packet和最新反馈，避免覆盖新反馈。",
            )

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
        if event["type"] in {
            "tool_started",
            "agent_message",
            "turn/started",
            "steering_delivered",
        }:
            from reqpilotx_server.application.agent_workflow.native_loop_progress import native_tool_activity
            message = event.get("text") or native_tool_activity(event) or "正在处理当前文档"
            context.heartbeat(
                progress={
                    "stage": "NATIVE_AGENT",
                    "message": message[:1000],
                    "task_id": meta["task_id"],
                    "thread_id": event.get("thread_id"),
                    "turn_id": event.get("turn_id"),
                }
            )

    driver = build_provider_tool_loop_driver(container.settings)
    if full_workflow and (saved := _saved_baseline_for_reasoning(host)):
        return _finish_saved_baseline(container, root, meta, job, context, host, driver, *saved)
    from reqpilotx_server.application.agent_workflow.native_task_brief import render_task_goal, save_task_brief
    timeout_seconds = 1800
    host.set_task_context(goal=job.payload['goal'],origin=job.payload['origin'],mode='REVIEW',
        timeout_seconds=timeout_seconds,source={'sha256':meta['source_sha256']},
        initial_goal=meta.get('request',{}).get('goal'),
        project_id=meta['project_id'],document_id=meta['document_id'],
        focus_ids=focus_ids)
    brief = host.task_brief()
    goal = render_task_goal(job.payload['goal'],origin=job.payload['origin'],brief=brief,reading_v1=host.reading_v1)
    if full_workflow:
        goal += (
            "\n\n使用当前 review 里已校验的原文结构与工作基线。保留原件、已存条目及人工判断。"
            "完成 KEEP 或 SPLIT 处置，复用仍符合当前版本的处置。使用 reqpilot_find_evidence 按需求、版本和工况查证，"
            "再根据本任务冻结的资料形成带引用或缺项的建议。没有依据则按已登记策略跳过。保留未决范围并生成同版草稿。"
        )
    save_task_brief(root, brief, goal)
    result = driver.run(
        session_dir=root / "runtime",
        goal=goal,
        skill_paths=native_loop_skill_paths(plugin_root, include_pdf=any(host.workspace.rglob('original.pdf'))),
        skill_bundle_root=plugin_root,
        capability_epoch=job.payload.get("capability_epoch"),
        tool_host=host,
        binding={
            "task_id": meta["task_id"],
            "project_id": meta["project_id"],
            "document_id": meta["document_id"],
            "source_sha256": meta["source_sha256"],
            "document_map_sha256": meta["document_map_sha256"],
        },
        timeout_seconds=timeout_seconds,
        cancellation_requested=context.cancellation_requested,
        steer_requested=pending_steer,
        steer_delivered=acknowledge,
        steer_failed=lambda command, reason: acknowledge(command, reason),
        event_sink=activity,
    )
    reject_failed_agent_attempt(result)
    if result.status != "COMPLETED":
        return {
            "schema_version": "source-item-loop-result/v1",
            "status": result.status,
            "task_id": meta["task_id"],
            "runtime_receipt": dict(result.receipt),
            "application_saved": False,
        }
    if not publish_path.exists():
        return {
            "schema_version": "source-item-loop-result/v1",
            "status": "NEEDS_CONTINUATION",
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
                error_code="native_loop_feedback_arrived",
                message="New feedback arrived before publication; resume the same task.",
            )
        return _publish_loop(
            container, root, meta, job, context, result.receipt, _read(publish_path)
        )


def _publish_loop(
    container, root, meta, job, context, runtime_receipt, request, *, review_path=None
):
    review = review_path or root / "review"
    from reqpilotx_server.application.agent_workflow.source_item_manual_publication import (
        current_manual_publication_context,
        attach_manual_publication_contexts,
    )

    manual_before = current_manual_publication_context(
        container, meta["project_id"], meta["document_id"]
    )
    verified = _portable(root, "review-verify", review_dir=review)
    if verified["review_sha256"] != request["review_sha256"]:
        raise ValueError(
            "Review or feedback changed after the Agent publication request"
        )
    head = _read(review / "workspace-manifest.json")
    repository = getattr(container, "agent_structure_loop_repository", None)
    expected_structure_head = (
        repository.get_working_revision_head(
            project_id=meta["project_id"],
            document_id=meta["document_id"],
            source_sha256=meta["source_sha256"],
        )
        if repository is not None
        else None
    )
    _, previous_bundle, _, _ = _source_context(
        meta["project_id"], meta["document_id"], ()
    )
    previous = previous_bundle["baseline"]
    expected_graph = job.payload.get("expected_native_source_graph_object_sha256")
    current_graph = (
        (previous_bundle.get("native_publication") or {}).get("graph_pointer") or {}
    ).get("object_sha256")
    if expected_graph is not None and current_graph != expected_graph:
        raise ValueError("The live native source graph changed while Agent was working")
    if previous.artifact_sha256 != job.payload["baseline_sha256"]:
        raise ValueError(
            "The live application baseline changed while Agent was working"
        )
    final_dir = review / head["current"]["version_path"]
    workflow = None
    if meta.get("request", {}).get("full_workflow"):
        document_map = DocumentMapArtifactV1.model_validate(_read(final_dir / "document-map.json"))
        if document_map.artifact_sha256 != meta["document_map_sha256"]:
            raise ValueError("Completion from a saved baseline must retain its exact Document Map")
        baseline = _read(final_dir / "source-requirement-baseline.json")
        decomp_path = final_dir / "source-item-decomposition.json"
        assessments_path = final_dir / "source-item-assessments.json"
        assessments = _read(assessments_path) if assessments_path.is_file() else None
        if assessments is not None and assessments.get("catalog_sha256") != meta["knowledge_catalog_sha256"]:
            raise ValueError("Compliance assessment used a different project evidence catalog")
        workflow = source_pipeline_outcome(
            baseline=baseline, decomposition=_read(decomp_path) if decomp_path.is_file() else None,
            assessments=assessments, analysis_policy=meta["analysis_policy"],
            remaining_scopes=remaining_document_map_scope_ids(document_map,
                SourceRequirementBaselineArtifactV1.model_validate(baseline), _read(final_dir / "table-previews.json")),
        )
    heads, cursor, visited = [], head, set()
    while cursor["review_sha256"] not in visited:
        visited.add(cursor["review_sha256"])
        if (
            canonical_json_sha256(
                {k: v for k, v in cursor.items() if k != "review_sha256"}
            )
            != cursor["review_sha256"]
        ):
            raise ValueError("Review history hash changed")
        heads.append(cursor)
        predecessor = cursor.get("predecessor_review_sha256")
        if not predecessor:
            break
        cursor = _read(review / "reviews" / (predecessor + ".json"))
    chain, seen = [], set()
    for entry in reversed(heads):
        sha = entry["current"]["baseline_sha256"]
        if sha in seen:
            continue
        seen.add(sha)
        if sha == previous.artifact_sha256:
            chain = []
            continue
        chain.append(entry)
    if previous.artifact_sha256 not in seen:
        raise ValueError(
            "Review history does not contain the live application predecessor"
        )
    products = []
    final_result = None
    host_verified = runtime_receipt.get("transport_kind") == "HOST_VERIFIED_WORKFLOW"
    if host_verified:
        if (workflow is None or not workflow["complete"] or chain
                or runtime_receipt["source_sha256"] != meta["source_sha256"]
                or runtime_receipt["baseline_sha256"] != previous.artifact_sha256
                or runtime_receipt["catalog_sha256"] != meta["knowledge_catalog_sha256"]
                or runtime_receipt["review_sha256"] != head["review_sha256"]
                or runtime_receipt["workbook_sha256"] != head["delivery"]["xlsx_sha256"]):
            raise ValueError("Host reasoning publication must bind completed review and workbook on the saved baseline")
    if not chain:
        from reqpilotx_server.application.agent_workflow.source_requirement_jobs import (
            SourceItemNativeLoopRunReceiptV1,
        )

        provenance = None if host_verified else SourceItemNativeLoopRunReceiptV1.model_validate(
            {
                "source_sha256": previous.source_sha256,
                "document_map_artifact_id": previous.document_map_artifact_id,
                "document_map_artifact_sha256": previous.document_map_artifact_sha256,
                "predecessor_sha256": previous.artifact_sha256,
                "model_id": runtime_receipt["identity"]["model_id"],
                "runtime_thread_id": runtime_receipt["thread_id"],
                "runtime_turn_id": runtime_receipt["turn_id"],
                "review_sha256": head["review_sha256"],
                "operation": "NATIVE_LOOP_REVIEW",
                "request_sha256": job.idempotency_key,
                "candidate_sha256": previous.artifact_sha256,
                "runtime_receipt": runtime_receipt,
            }
        )
        context.begin_publication()
        final_result = {
            "schema_version": "source-item-loop-result/v1",
            "status": "REVIEW_COMPLETE",
            "source_sha256": previous.source_sha256,
            "document_map_artifact_id": previous.document_map_artifact_id,
            "document_map_artifact_sha256": previous.document_map_artifact_sha256,
            "baseline_sha256": previous.artifact_sha256,
            "expected_live_baseline_sha256": previous.artifact_sha256,
            "transport_kind": runtime_receipt["transport_kind"],
            **({"native_loop_provenance": provenance.model_dump(mode="json")} if provenance else
               {"host_workflow_provenance": runtime_receipt}),
            "is_human_accepted": False,
        }
        native_publication = previous_bundle.get("native_publication") or {}
        if (native_publication.get("graph_pointer") or {}).get("object_sha256"):
            final_result["expected_native_source_graph_object_sha256"] = (
                native_publication["graph_pointer"]["object_sha256"]
            )
        if previous_bundle.get("product_baseline_pointer"):
            final_result["baseline_revision_artifact"] = previous_bundle[
                "product_baseline_pointer"
            ]
        if repository is not None:
            final_result.update(
                expected_structure_head_verified=True,
                expected_structure_head_revision_sha256=expected_structure_head.revision_sha256
                if expected_structure_head
                else None,
            )
    for entry in chain:
        candidate = (review / entry["current"]["version_path"]).resolve(strict=True)
        if not candidate.is_relative_to(review.resolve()) or candidate.is_symlink():
            raise ValueError("Review version is outside the authorized workspace")
        for name, digest in entry["current"]["files"].items():
            path = (candidate / name).resolve(strict=True)
            if (
                not path.is_relative_to(candidate)
                or hashlib.sha256(path.read_bytes()).hexdigest() != digest
            ):
                raise ValueError("Closed version artifact changed")
        baseline = SourceRequirementBaselineArtifactV1.model_validate(
            _read(candidate / "source-requirement-baseline.json")
        )
        document_map = DocumentMapArtifactV1.model_validate(
            _read(candidate / "document-map.json")
        )
        validation = SourceRequirementBaselineValidationReceiptV1.model_validate(
            _read(candidate / "validation-receipt.json")
        )
        annotations = (
            _read(candidate / "image-annotations.json")
            if (candidate / "image-annotations.json").exists()
            else None
        )
        proof = _read(candidate / "revision-receipt.json")
        affected_scopes = _revision_scope_ids(
            previous_bundle["baseline"], baseline, _read(candidate / "revision-diff.json")
        ) if (candidate / "revision-diff.json").is_file() else ()
        final_result = publish_agent_source_item_revision(
            project_id=meta["project_id"],
            document_id=meta["document_id"],
            document_map=document_map,
            previous_bundle=previous_bundle,
            baseline=baseline,
            validation_receipt=validation,
            operation="NATIVE_LOOP_REVISION",
            affected_scope_ids=affected_scopes or tuple(sorted(baseline.covered_scope_ids)),
            runtime_receipts=(),
            request_sha256=job.idempotency_key,
            candidate_sha256=baseline.artifact_sha256,
            domain_proof={
                "review_sha256": head["review_sha256"],
                "revision": proof,
                "portable_verification": verified,
            },
            context=context,
            container=container,
            image_annotations=annotations,
            expected_live_baseline_sha256=job.payload["baseline_sha256"],
            native_provenance={
                "transport_kind": runtime_receipt["transport_kind"],
                "model_id": runtime_receipt["identity"]["model_id"],
                "runtime_thread_id": runtime_receipt["thread_id"],
                "runtime_turn_id": runtime_receipt["turn_id"],
                "review_sha256": head["review_sha256"],
                "runtime_receipt": dict(runtime_receipt),
            },
        )
        pointer = final_result["baseline_revision_artifact"]
        products.append(pointer)
        product = _load_product_baseline_artifact(
            container.object_store,
            pointer,
            project_id=meta["project_id"],
            document_id=meta["document_id"],
        )
        previous_bundle = {
            **previous_bundle,
            "baseline": baseline,
            "receipt": validation,
            "product_run_receipts": product.product_run_receipts,
            "product_baseline_pointer": pointer,
        }
    for filename, key, stage in (
        (
            "source-item-decomposition.json",
            "decomposition_artifact",
            "native-loop-decomposition",
        ),
        (
            "source-item-assessments.json",
            "assessments_artifact",
            "native-loop-assessments",
        ),
        ("image-annotations.json", "annotations_artifact", "native-loop-annotations"),
    ):
        if (final_dir / filename).exists():
            final_result[key] = _write_private(
                container,
                project_id=meta["project_id"],
                document_id=meta["document_id"],
                namespace="working",
                stage=stage,
                value=_read(final_dir / filename),
            )
    if (final_dir / "analysis-packet.json").exists():
        final_result["analysis_input_artifact"] = _write_private(
            container,
            project_id=meta["project_id"],
            document_id=meta["document_id"],
            namespace="working",
            stage="native-loop-analysis-input",
            value={
                "packet": _read(final_dir / "analysis-packet.json"),
                "knowledge_catalog": _read(final_dir / "knowledge-catalog.json"),
            },
        )
    final_result.update(
        task_id=meta["task_id"],
        application_saved=True,
        runtime_receipt=dict(runtime_receipt),
        baseline_sha256=previous_bundle["baseline"].artifact_sha256,
        baseline_revision=previous_bundle["baseline"].revision,
        baseline_chain_artifacts=products,
        review_sha256=head["review_sha256"],
        delivery_receipt=_read(
            review / head["delivery"]["path"] / "delivery-receipt.json"
        ),
    )
    if workflow is not None:
        final_result.update(workflow=workflow, status="REVIEW_COMPLETE" if workflow["complete"] else "REVIEW_PARTIAL")
    _carry_review_feedback(
        meta["project_id"],
        meta["document_id"],
        previous,
        previous_bundle["baseline"],
        _addressed_application_feedback(meta, head),
    )
    if manual_before is not None:
        attach_manual_publication_contexts(
            final_result,
            container=container,
            project_id=meta["project_id"],
            document_id=meta["document_id"],
            previous_context=manual_before,
            document_map=_read(final_dir / "document-map.json"),
            baseline=_read(final_dir / "source-requirement-baseline.json"),
            table_previews=_read(final_dir / "table-previews.json"),
            decomposition=_read(final_dir / "source-item-decomposition.json")
            if (final_dir / "source-item-decomposition.json").exists()
            else None,
            annotations=_read(final_dir / "image-annotations.json")
            if (final_dir / "image-annotations.json").exists()
            else None,
        )
    return final_result


def load_native_loop_artifact(container, project_id, document_id, baseline, key):
    candidates = [
        container.jobs.get_latest_succeeded(
            kind=kind,
            aggregate_type="sor-document",
            aggregate_id=document_id,
            require_result_key=key,
        )
        for kind in (LOOP_JOB_KIND, "agent.source-item.extract-loop")
    ]
    candidates = [
        job
        for job in candidates
        if job
        and job.payload.get("project_id") == project_id
        and job.result
        and (
            job.result.get("baseline_sha256")
            or (job.result.get("baseline_revision_artifact") or {}).get(
                "baseline_artifact_sha256"
            )
        )
        == baseline.artifact_sha256
        and job.result.get(key)
    ]
    if not candidates:
        return None, None
    job = max(candidates, key=lambda value: value.updated_at)
    value = _read_private(
        container,
        job.result[key],
        project_id=project_id,
        document_id=document_id,
        namespace="working",
    )
    if (
        value.get("baseline_sha256") != baseline.artifact_sha256
        or value.get("source_sha256") != baseline.source_sha256
    ):
        raise ValueError("Native-loop reasoning source baseline changed")
    return value, job.job_id
