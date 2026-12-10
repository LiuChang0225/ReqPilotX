"""Continue a document from its saved, source-bound work instead of re-extracting it."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reqpilotx_server.adapters.agents.native_task_runtime import _write_json
from reqpilotx_server.adapters.agents.provider_tool_loop import provider_loop_ready, provider_task_supported
from reqpilotx_server.application.agent_workflow.document_map_jobs import (
    SourceItemDocumentStartRequestV1,
    _container,
    document_map_scope_ids,
    start_document_source_items,
)
from reqpilotx_server.application.agent_workflow.native_source_graph import EXTRACTION_JOB_KIND, load_native_source_graph
from reqpilotx_server.application.agent_workflow.native_structure_bridge import (
    _document_source_sha256,
    _no_store_headers,
    _require_project_document,
)
from reqpilotx_server.application.agent_workflow.source_document_loop_jobs import (
    _raw_existing,
    _require_review_predecessor,
    _resume_source_document_loop,
    saved_source_pins,
)
from reqpilotx_server.application.agent_workflow.source_item_loop_jobs import (
    ACTIVE,
    LOOP_JOB_KIND,
    LoopResumeRequestV1,
    LoopStartRequestV1,
    _locked,
    _read,
    _task_root,
    start_source_item_loop,
)
from reqpilotx_server.application.agent_workflow.source_requirement_baseline import canonical_json_sha256
from reqpilotx_server.application.agent_workflow.source_requirement_jobs import (
    SOURCE_ITEM_TEXT_BASELINE_JOB_KIND,
    SOURCE_REQUIREMENT_BASELINE_JOB_KIND,
)
from reqpilotx_server.application.agent_workflow.source_item_image_jobs import IMAGE_JOB_KIND
from reqpilotx_server.application.errors import ApplicationError
from reqpilotx_server.application.transport import ResponseSink


_CONTINUATION_GOAL = (
    "从已校验的原文结构和工作成果继续完整处理。保留已经保存的来源、结构、条目和人工判断，"
    "补齐缺失的条目和分类，对当前需求作必要拆分，再用本任务冻结的项目依据完成符合性建议。"
    "仅更新剩余工作与受影响的结论，保存未决事项和同版 Matrix 草稿。"
)


class SourceWorkflowContinueRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str = Field(min_length=1, max_length=160)
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_artifact_id: str | None = Field(default=None, min_length=1, max_length=200)
    expected_task_id: str | None = Field(default=None, pattern=r"^loop-[0-9a-f]{32}$")
    expected_document_map_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_predecessor(self):
        if self.expected_artifact_id and not self.expected_task_id and not self.expected_document_map_sha256:
            return self
        if not self.expected_artifact_id and self.expected_task_id and self.expected_document_map_sha256:
            return self
        raise ValueError("Select the saved Map or an exact native task and Map version")


def _resume_plan(container, project_id, document_id, payload, *, bundle=None):
    if payload.expected_task_id:
        task_id = payload.expected_task_id
    else:
        job = container.jobs.get_latest(
            kind=EXTRACTION_JOB_KIND, aggregate_type="sor-document", aggregate_id=document_id
        )
        if not job or job.payload.get("project_id") != project_id or job.payload.get("source_sha256") != payload.expected_source_sha256:
            return None
        task_id = job.payload.get("task_id")
        if not task_id:
            return None

    try:
        _, root, meta = _raw_existing(project_id, document_id, task_id)
    except ApplicationError as exc:
        if exc.status_code == 404 and not payload.expected_task_id:
            return None
        raise
    state = root / "runtime/run-state.json"
    if meta["source_sha256"] != payload.expected_source_sha256 or not provider_task_supported(meta, _read(state) if state.is_file() else {}):
        return None
    try:
        pins = saved_source_pins(root)
    except (KeyError, OSError, ValueError) as exc:
        raise ApplicationError(status_code=409, detail="无法校验任务里已保存的结构或条目。") from exc
    map_sha256 = pins["document_map_sha256"]
    if payload.expected_task_id:
        if map_sha256 != payload.expected_document_map_sha256:
            raise ApplicationError(status_code=409, detail="当前任务的结构已改变，请刷新后继续。")
    graph = load_native_source_graph(project_id, document_id, payload.expected_source_sha256, container=container)
    if bundle is None:
        from reqpilotx_server.application.agent_workflow.source_requirement_reference_bridge import _load_effective_reference
        try:
            bundle = _load_effective_reference(project_id=project_id, document_id=document_id, source_sha256=payload.expected_source_sha256)
        except ApplicationError as exc:
            if exc.status_code != 404 or graph is not None:
                raise
    if bundle is not None and map_sha256 != bundle["document_map"].artifact_sha256:
        return None
    if graph is not None:
        live = bundle["baseline"]
        predecessor = {"review_sha256": graph["host_verification"]["review"]["review_sha256"],
                       "baseline_sha256": live.artifact_sha256,
                       "document_map_sha256": bundle["document_map"].artifact_sha256}
        try:
            _require_review_predecessor(root, predecessor)
        except ValueError:
            return None
    elif bundle is not None:
        live = bundle["baseline"]
        if live.covered_scope_ids and pins["baseline_sha256"] != live.artifact_sha256:
            return None
    return {"mode": "NATIVE_TASK", "task_id": task_id, **pins}


def _plan(container, project_id, document_id, payload, response):
    if payload.expected_task_id:
        plan = _resume_plan(container, project_id, document_id, payload)
        if plan is not None:
            return plan
        raise ApplicationError(status_code=409, detail="此任务无法从所选结构接续，请使用当前工作版。")

    from reqpilotx_server.application.agent_workflow.native_structure_bridge import get_native_structure_reference
    from reqpilotx_server.application.agent_workflow.source_requirement_reference_bridge import _load_effective_reference

    reference = get_native_structure_reference(project_id, document_id, response)
    if reference["source_sha256"] != payload.expected_source_sha256 or reference["artifact_id"] != payload.expected_artifact_id:
        raise ApplicationError(status_code=409, detail="原文件或已保存的文档结构已改变，请刷新后继续。")
    bundle = _load_effective_reference(project_id=project_id, document_id=document_id, source_sha256=payload.expected_source_sha256)
    if plan := _resume_plan(container, project_id, document_id, payload, bundle=bundle):
        return plan
    baseline, document_map = bundle["baseline"], bundle["document_map"]
    missing = set(document_map_scope_ids(document_map)) - set(baseline.covered_scope_ids)
    return {"mode": "FILL_SOURCE_ITEMS" if missing else "WORKING_BASELINE",
            "document_map_sha256": document_map.artifact_sha256,
            "baseline_sha256": baseline.artifact_sha256}


def _start_working_baseline(project_id, document_id, payload, response, command, plan):
    task = start_source_item_loop(project_id, document_id, LoopStartRequestV1(
        command_id=f"continuation:{command}", expected_source_sha256=payload.expected_source_sha256,
        expected_baseline_sha256=plan["baseline_sha256"], expected_document_map_sha256=plan["document_map_sha256"],
        full_workflow=True, goal=_CONTINUATION_GOAL,
    ), response)
    return {"schema_version": "source-workflow-continuation/v1", "mode": "WORKING_BASELINE",
            "task": task, "job_kind": LOOP_JOB_KIND}


def continue_source_workflow(project_id: str, document_id: str, payload: SourceWorkflowContinueRequestV1, response: ResponseSink):
    response.headers.update(_no_store_headers())
    document = _require_project_document(project_id, document_id)
    container = _container()
    command = canonical_json_sha256({"command_id": payload.command_id, "operation": "continue-source-workflow"})
    root = _task_root(container, project_id, document_id, f"loop-{command[:32]}").parent / "continuation" / command
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    receipt_path = root / "command.json"
    request_sha256 = canonical_json_sha256(payload.model_dump(mode="json"))
    with _locked(root.parent):
        if receipt_path.is_file():
            receipt = _read(receipt_path)
            if receipt["request_sha256"] != request_sha256:
                raise ApplicationError(status_code=409, detail="相同接续命令不能更换来源或结构。")
            if "result" in receipt:
                return receipt["result"]
        else:
            if _document_source_sha256(document) != payload.expected_source_sha256:
                raise ApplicationError(status_code=409, detail="原文件版本已改变，请刷新后继续。")
            if not provider_loop_ready(container.settings):
                raise ApplicationError(status_code=503, detail="自主 Agent 运行环境尚未配置。")
            for kind in (EXTRACTION_JOB_KIND, LOOP_JOB_KIND, SOURCE_ITEM_TEXT_BASELINE_JOB_KIND,
                         SOURCE_REQUIREMENT_BASELINE_JOB_KIND, IMAGE_JOB_KIND):
                active = container.jobs.get_latest(kind=kind, aggregate_type="sor-document", aggregate_id=document_id)
                if (active and active.payload.get("project_id") == project_id
                        and active.payload.get("source_sha256") == payload.expected_source_sha256
                        and active.status.value in ACTIVE):
                    raise ApplicationError(status_code=409, detail="当前文档已有执行中的 Agent 任务。")
            receipt = {"request_sha256": request_sha256, "plan": _plan(container, project_id, document_id, payload, response)}
            _write_json(receipt_path, receipt)

        if _document_source_sha256(document) != payload.expected_source_sha256:
            raise ApplicationError(status_code=409, detail="原文件版本已改变，请刷新后继续。")
        plan = receipt["plan"]
        common = {"schema_version": "source-workflow-continuation/v1", "mode": plan["mode"]}
        if plan["mode"] == "NATIVE_TASK":
            task = _resume_source_document_loop(project_id, document_id, plan["task_id"],
                LoopResumeRequestV1(command_id=f"continuation:{command}", goal=_CONTINUATION_GOAL), response,
                continuation_pins=plan)
            result = {**common, "task": task, "job_kind": EXTRACTION_JOB_KIND}
        elif plan["mode"] == "WORKING_BASELINE":
            result = _start_working_baseline(project_id, document_id, payload, response, command, plan)
        else:
            scopes = start_document_source_items(project_id, document_id, SourceItemDocumentStartRequestV1(
                command_id=f"continuation:{command}", expected_source_sha256=payload.expected_source_sha256,
                expected_artifact_id=payload.expected_artifact_id,
                expected_document_map_sha256=plan["document_map_sha256"],
            ), response)
            if not scopes["jobs"] and scopes.get("remaining_scope_ids") == []:
                if scopes["baseline_sha256"] != plan["baseline_sha256"]:
                    raise ApplicationError(status_code=409, detail="原文工作版刚刚更新，请刷新后继续。")
                result = _start_working_baseline(project_id, document_id, payload, response, command, plan)
            else:
                result = {**scopes, **common}
        receipt["result"] = result
        _write_json(receipt_path, receipt)
        return result
