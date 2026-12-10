"""Advance decomposition and frozen-catalog assessments from sealed source items."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import time
from uuid import uuid4

from reqpilotx.application.agent_workflow.source_item_analysis import (
    build_source_item_analysis_packet,
    source_item_analysis_output_schema,
    validate_knowledge_catalog,
    validate_source_item_assessments,
)
from reqpilotx.application.agent_workflow.source_item_decomposition import (
    build_source_item_decomposition_packet,
    validate_source_item_decomposition,
)
from reqpilotx_server.adapters.agents.native_task_runtime import _write_json
from reqpilotx_server.adapters.agents.provider_structured_stage import (
    ProviderStructuredStageError,
    ProviderStructuredStageInvocation,
    ProviderStructuredStageTransport,
)
from reqpilotx_server.application.agent_workflow.source_evidence_lookup import lookup_source_evidence
from reqpilotx_server.application.agent_workflow.source_item_agent_jobs import (
    bind_decomposition_quotes,
    decomposition_output_schema,
)
from reqpilotx_server.application.agent_workflow.source_pipeline import requirement_parents, undecided_parents
from reqpilotx_server.ports.job_queue import NonRetryableJobError


_BATCH_LIMIT = 8
_TEMPORARY_FAILURES = {"PROVIDER_STAGE_APICONNECTIONERROR", "PROVIDER_STAGE_APITIMEOUTERROR"}
_INVALID_OUTPUT = {"PROVIDER_STAGE_JSON_INVALID", "PROVIDER_STAGE_OUTPUT_SCHEMA_INVALID"}
_DECOMPOSITION_GUIDE = (
    "For each selected SourceItem decide KEEP or SPLIT. Separate only independently verifiable "
    "obligations. Keep a complete BOM, test, or condition with its original parent when splitting "
    "would change its meaning. Use exact unique quotes from the indicated source segments. Preserve "
    "limits, comparators, method, units, conditional and alternative logic. KEEP has no children "
    "or context quotes. Do not include SourceItems outside this batch."
)
_ASSESSMENT_GUIDE = (
    "Judge each selected unit using only its supplied frozen project evidence. Check document "
    "version, eligibility, product, applicability, conditions, and the exact limit before making "
    "a compliance or scope claim. Cite the registered fact ID and an exact substring of its quote. "
    "If evidence is missing or inapplicable, use PENDING_EVIDENCE and say exactly what internal "
    "evidence is needed. Use NEEDS_CLARIFICATION when customer intent requires clarification. "
    "A search hit alone does not support any compliance conclusion."
)


def _read(path):
    return json.loads(path.read_bytes())


def _active(context, deadline, feedback_pending):
    if context.cancellation_requested() or feedback_pending():
        return False
    if time.monotonic() >= deadline:
        raise NonRetryableJobError(error_code="PROVIDER_LOOP_TIMEOUT",
            message="本轮达到运行时限。已保存的处置与分析可以接续。")
    return True


def _product_failure(code, message):
    return NonRetryableJobError(error_code=code, message=message)


def _candidate(driver, context, deadline, feedback_pending, invocation):
    for attempt in range(2):
        if not _active(context, deadline, feedback_pending):
            return None
        transport = ProviderStructuredStageTransport(
            provider=driver.provider, model_id=driver.model_id, client_factory=driver.client_factory,
            timeout_seconds=min(deadline - time.monotonic(), 180),
            cancellation_requested=context.cancellation_requested, owns_client=False, max_model_steps=6,
        )
        try:
            result = transport.invoke(invocation)
        except ProviderStructuredStageError as exc:
            if not _active(context, deadline, feedback_pending):
                return None
            if attempt == 0 and str(exc) in _TEMPORARY_FAILURES:
                continue
            if attempt == 0 and str(exc) in _INVALID_OUTPUT:
                invocation = replace(invocation, instructions=invocation.instructions +
                    "\nThe previous answer did not match the schema. Return exactly one structure covering the selected IDs.")
                continue
            raise _product_failure(str(exc), "本批需求处置未完成。可从已保存版本接续。") from None
        if driver.provider == "opencode-go" and result.tool_activity_summary["response_models"] != [driver.model_id]:
            raise _product_failure("source_reasoning_model_mismatch", "模型响应与本任务配置不一致。")
        return result


def _evidence_query(unit):
    statements = [unit.get("derived_statement"), *(part.get("text") for part in unit["source_segments"])]
    return " ".join(value for value in statements if value).strip()[:512]


def _missing_evidence(unit):
    return {
        "unit_id": unit["unit_id"], "decision": "PENDING_EVIDENCE", "evidence": [],
        "reason": "本次冻结的内部资料检索没有返回可核对的事实。",
        "clarification_question": f"请提供可核对 {unit['requirement_display_id']} 适用产品、版本和工况的内部依据。",
    }


def run_source_document_reasoning(*, workspace, baseline_dir, source_path, catalog_path,
                                  policy, goal, driver, context, deadline, feedback_pending, run_tool,
                                  stage_saved=None, decomposition=None, assessments=None):
    """Compile batches against one original and baseline; return exact delivery inputs."""
    workspace, baseline_dir, source_path = Path(workspace), Path(baseline_dir), Path(source_path)
    baseline = _read(baseline_dir / "source-requirement-baseline.json")
    source_sha = baseline["source_sha256"]
    tables = _read(baseline_dir / "table-previews.json")
    eligible = requirement_parents(baseline)
    stages = workspace / ".source-reasoning"
    stages.mkdir(parents=True, exist_ok=True, mode=0o700)

    def compile_stage(operation, identity, **arguments):
        if not _active(context, deadline, feedback_pending):
            return False
        try:
            run_tool(operation, **arguments)
        except (KeyError, ValueError) as exc:
            raise _product_failure("source_reasoning_candidate_invalid",
                "本批没有通过来源或依据校验。已保存的处置与分析可以接续。") from exc
        if not _active(context, deadline, feedback_pending):
            return False
        if stage_saved is not None and stage_saved(operation, arguments, identity) is False:
            return False
        return True

    def decide(mode, records, schema, guide):
        invocation = ProviderStructuredStageInvocation(
            source_path=source_path, source_sha256=source_sha,
            execution_mode=mode, output_schema=schema,
            binding={"baseline_sha256": baseline["artifact_sha256"]},
            files=(("batch.json", {"goal": goal, "record_files": [name for name, _ in records]}), *records),
            instructions=guide,
        )
        return _candidate(driver, context, deadline, feedback_pending, invocation)

    previous = _read(decomposition) if decomposition else None
    if previous is not None:
        validate_source_item_decomposition(baseline, previous, table_previews=tables)
    missing = undecided_parents(eligible, previous)
    pending = [record["source_record_id"] for record in baseline["records"] if record["source_record_id"] in missing]
    for index in range(0, len(pending), _BATCH_LIMIT):
        if not _active(context, deadline, feedback_pending):
            return None
        selected = pending[index:index + _BATCH_LIMIT]
        try:
            parents = [build_source_item_decomposition_packet(baseline, sid, table_previews=tables) for sid in selected]
        except ValueError as exc:
            raise _product_failure("source_reasoning_parent_unreadable",
                "有需求父项缺少可核对的原文，补齐来源阅读后可接续。") from exc
        context.heartbeat(progress={"stage": "NATIVE_SOURCE_AGENT",
            "message": f"正在核对本批 {len(selected)} 个需求父项的保留与拆分。"})
        readable = [parent for parent in parents if parent["segments"]]
        visual = [parent["source_item_id"] for parent in parents if not parent["segments"]]
        decisions = [{"source_item_id": sid, "action": "KEEP",
                      "reason": "保留图像原文父项。当前没有可逐字定位的来源范围支持拆分。"} for sid in visual]
        result = None
        if readable:
            result = decide("SOURCE_DOCUMENT_DECOMPOSITION",
                tuple((f"parent-{i}.json", parent) for i, parent in enumerate(readable)),
                decomposition_output_schema([parent["source_item_id"] for parent in readable]), _DECOMPOSITION_GUIDE)
            if result is None:
                return None
        try:
            if result:
                decisions.extend(bind_decomposition_quotes({"parents": readable}, result.structured_output))
        except ValueError as exc:
            raise _product_failure("source_reasoning_decomposition_quotes_invalid",
                "本批拆分引用与原文不匹配。已保存的处置可以接续。") from exc
        key = uuid4().hex
        input_path = stages / f"decomposition-input-{key}.json"
        _write_json(input_path, {"schema_version": "reqpilot-decomposition-decisions/v1",
            "baseline_sha256": baseline["artifact_sha256"],
            "authorization": {"request": goal, "source_item_ids": sorted(eligible)}, "decisions": decisions})
        output = stages / f"decomposition-{key}"
        identity = {**(_identity(result) if result else {}), "kept_image_only_source_item_ids": visual}
        if not compile_stage("compile-decomposition", identity, input=input_path,
                             baseline_dir=baseline_dir, previous_decomposition=decomposition, output_dir=output):
            return None
        decomposition = output / "source-item-decomposition.json"
    artifacts = {"decomposition": decomposition} if decomposition else {}
    if not eligible or policy["status"] == "SKIPPED":
        return artifacts

    catalog = validate_knowledge_catalog(_read(catalog_path))
    previous = _read(decomposition) if decomposition else None
    full_packet = build_source_item_analysis_packet(_read(baseline_dir / "document-map.json"),
        baseline, tables, catalog, decomposition=previous,
        image_annotations=_read(baseline_dir / "image-annotations.json")
        if (baseline_dir / "image-annotations.json").is_file() else None)
    existing = _read(assessments) if assessments else None
    if existing and all(existing.get(key) == full_packet[key] for key in (
            "baseline_sha256", "source_sha256", "decomposition_sha256", "knowledge_base_version", "catalog_sha256")):
        validate_source_item_assessments(_read(assessments.with_name("analysis-packet.json")), existing)
        inputs = existing["unit_input_receipts"]
        reusable = {unit_id for unit_id, entry in full_packet["unit_registry"].items()
                    if unit_id in existing["records"] and inputs.get(unit_id, {}).get("unit_sha256") == entry["unit_sha256"]}
        pending_units = [unit for unit in full_packet["units"] if unit["unit_id"] not in reusable]
    else:
        assessments = None
        pending_units = full_packet["units"]
    for index in range(0, len(pending_units), _BATCH_LIMIT):
        if not _active(context, deadline, feedback_pending):
            return None
        units = pending_units[index:index + _BATCH_LIMIT]
        context.heartbeat(progress={"stage": "NATIVE_SOURCE_AGENT",
            "message": f"正在使用冻结的内部依据核对本批 {len(units)} 项需求。"})
        key = uuid4().hex
        packet_dir = stages / f"analysis-packet-{key}"
        run_tool("analysis-packet", baseline_dir=baseline_dir, decomposition=decomposition,
                 knowledge_catalog=catalog_path, unit_id=tuple(unit["unit_id"] for unit in units), output_dir=packet_dir)
        packet = _read(packet_dir / "analysis-packet.json")
        if packet["catalog_sha256"] != catalog["catalog_sha256"]:
            raise _product_failure("source_reasoning_catalog_changed", "冻结的依据版本已变化，请重新接续当前任务。")
        frozen_catalog = _read(packet_dir / "knowledge-catalog.json")
        decisions, files, selected = [], [], []
        for unit in packet["units"]:
            query = _evidence_query(unit)
            try:
                matches = lookup_source_evidence(frozen_catalog, query=query)["matches"] if query else []
            except ValueError:
                matches = []
            if not matches:
                decisions.append(_missing_evidence(unit))
                continue
            files.append((f"unit-{len(files)}.json", {"unit": unit, "registered_evidence": matches}))
            selected.append(unit["unit_id"])
        result = None
        if selected:
            result = decide("SOURCE_DOCUMENT_ASSESSMENT", tuple(files),
                source_item_analysis_output_schema(selected), _ASSESSMENT_GUIDE)
            if result is None:
                return None
            selected_results = result.structured_output["decisions"]
            sent = {entry["unit"]["unit_id"]: {fact["fact_id"]: fact["quote"] for fact in entry["registered_evidence"]}
                    for _, entry in files}
            if any(not citation["quote"] or citation["quote"] not in sent.get(decision["unit_id"], {}).get(citation["fact_id"], "")
                   for decision in selected_results for citation in decision["evidence"]):
                raise _product_failure("source_reasoning_assessment_quote_invalid",
                    "本批符合性引用与本轮检索到的冻结依据不匹配。已有结果已保留。")
            decisions.extend(selected_results)
        if not _active(context, deadline, feedback_pending):
            return None
        input_path = stages / f"assessment-input-{key}.json"
        _write_json(input_path, {"decisions": decisions})
        output = stages / f"assessment-{key}"
        if not compile_stage("compile-assessments", _identity(result) if result else {"origin": "FROZEN_SEARCH_MISS"},
                             input=input_path, analysis_packet=packet_dir / "analysis-packet.json",
                             previous_assessments=assessments, output_dir=output):
            return None
        assessments = output / "source-item-assessments.json"
    return {**artifacts, "assessments": assessments, "analysis_packet": assessments.with_name("analysis-packet.json"),
            "knowledge_catalog": assessments.with_name("knowledge-catalog.json")}


def _identity(result):
    return {"thread_id": result.runtime_thread_id, "turn_id": result.runtime_turn_id,
            "structured_stage": {"candidate_sha256": result.response_sha256,
                                 "tool_receipt_sha256": result.tool_receipt_sha256,
                                 "activity": result.tool_activity_summary}}
