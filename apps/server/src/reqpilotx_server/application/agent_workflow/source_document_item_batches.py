"""Resolve independent source-item batches and commit in Map order."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
import hashlib
from itertools import chain, islice
import json
from pathlib import Path
import time
from uuid import uuid4

from reqpilotx_server.adapters.agents.native_task_runtime import _write_json
from reqpilotx_server.adapters.agents.provider_structured_stage import (
    PROVIDER_STRUCTURED_STAGE_VERSION,
    ProviderStructuredStageError,
    ProviderStructuredStageInvocation,
    ProviderStructuredStageTransport,
)
from reqpilotx_server.adapters.agents.stage_result import CanonicalStageTransportResult, canonical_sha256
from reqpilotx_server.application.agent_workflow.source_document_stages import stage_index
from reqpilotx_server.ports.job_queue import NonRetryableJobError


_MAX_BATCH_CHARACTERS = 24_000
_MAX_BATCH_NODES = 8
_MAX_PARALLEL_BATCHES = 2
_MAX_MODEL_STEPS = 6
_BATCH_TIMEOUT_SECONDS = 180
_TRANSIENT_ERRORS = {
    "PROVIDER_STAGE_APICONNECTIONERROR", "PROVIDER_STAGE_APITIMEOUTERROR",
}
_INVALID_OUTPUT = {"PROVIDER_STAGE_JSON_INVALID", "PROVIDER_STAGE_OUTPUT_SCHEMA_INVALID"}
_DIRECTIVE = (
    "Decide the source-item boundaries, requirementness and categories of the listed scopes. "
    "Return one text or table decision for each listed scope and omit all other scopes. "
    "Use only source selectors, never rewrite the source. A content_ref or fragment_ref is the "
    "zero-based index in that scope. Table row ranges are half-open. Preserve units, qualifiers, "
    "shared conditions, table headers and merged cells. Keep an original provision with its conditions. "
    "A line break alone does not establish an item boundary. Use structure_only_spans with exact "
    "selectors for actual headings and declared front matter. Keep substantive notes with their correct role. "
    "Use shared_source_content_ids only for separate context records. A record used by an item's own "
    "text_spans cannot also be in that item's shared_source_content_ids. "
    "Scope IDs and record keys are opaque identifiers. Decide table meaning and boundaries from "
    "the visible heading, governing wording and cells. If table guidance is supplied, apply its "
    "business-unit and countercase rules to that evidence. "
    "A table's source_content_from points to the same ordered source_content in the named text scope. "
    "If a lead sentence governs one complete list such as a bill of materials, keep the sentence "
    "and its rows in one table requirement. Claim the sentence once in the table record's "
    "owning_text_spans and give that record an explicit record_key. The host creates the mirror "
    "in the text scope. Omit table_owned_spans from the response. Leave unrelated prose "
    "in its text scope. Read each .full.json evidence file before deciding its scope. "
    "Use the inline evidence when it is sufficient. Read the original page to resolve a specific "
    "uncertainty about source layout or wording. "
    "Treat compiler feedback as diagnostics for correcting the same batch. "
    "The application compiles and saves this batch. Return decisions only."
)


@dataclass(frozen=True)
class SourceItemBatch:
    map_pointer: dict
    baseline_pointer: dict
    covered_scope_ids: frozenset[str]
    files: tuple[tuple[str, dict], ...]
    scope_ids: tuple[str, ...]


@dataclass(frozen=True)
class _BatchProposal:
    result: CanonicalStageTransportResult
    model_milliseconds: int
    attempt: int


def _read(path):
    return json.loads(path.read_bytes())


def _scope_packet(request, scope_field):
    evidence = {
        key: request[key] for key in (
            scope_field, "node_id", "node_label", "node_title", "structural_role", "ancestor_path",
            "logical_table_title", "logical_table_role", "logical_table_presentation",
        ) if key in request
    }
    evidence["source_content"] = [
        {key: part[key] for key in ("content_id", "page", "is_title", "text") if key in part}
        for part in request.get("source_content", ())
    ]
    if "fragments" in request:
        evidence["fragments"] = [
            {key: fragment[key] for key in ("fragment_id", "page", "row_range", "row_count", "column_count", "cells")}
            for fragment in request["fragments"]
        ]
    return evidence


def _node_packet(group):
    scopes = [_scope_packet(request, field) for field, request in group]
    text = next((scope for scope in scopes if "scope_id" in scope), None)
    if text:
        for table in scopes:
            if "logical_table_scope_id" in table and table["source_content"] == text["source_content"]:
                del table["source_content"]
                table["source_content_from"] = text["scope_id"]
    return {"scopes": scopes}


def _pending_source_item_batches(host, current):
    mapping = current.get("MAP", {})
    previous = current.get("ITEMS", {})
    if not mapping.get("producer_path") or (previous and not previous.get("producer_path")):
        return
    if host.meta.get("request", {}).get("require_map_confirmation"):
        confirmation = host.task_root / "map-confirmation.json"
        if not confirmation.is_file() or _read(confirmation).get("map_sha256") != mapping["artifact_sha256"]:
            return
    if not previous and host._map_coverage_review(current):
        return

    request_path = host._path(str(Path(mapping["producer_path"]).with_name("scope-requests.json")), exists=False)
    if not request_path.is_file():
        return
    host._trusted_input(request_path)
    requests = _read(request_path)
    covered = frozenset()
    if previous:
        raw = host._path(previous["path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != previous["file_sha256"]:
            raise ValueError("Saved item stage digest changed")
        covered = frozenset(json.loads(raw)["covered_scope_ids"])
    by_node = defaultdict(list)
    for key, field in (("text_requests", "scope_id"), ("table_requests", "logical_table_scope_id")):
        for request in requests[key]:
            if request[field] not in covered:
                by_node[request["node_id"]].append((field, request))

    if not by_node:
        return
    raw_map = host._path(mapping["path"]).read_bytes()
    if hashlib.sha256(raw_map).hexdigest() != mapping["file_sha256"]:
        raise ValueError("Saved Map stage digest changed")
    node_order = {node["node_id"]: node["order"] for node in json.loads(raw_map)["nodes"]}
    scope_ids, files, characters = [], [], 0
    for node in sorted(by_node, key=node_order.__getitem__):
        group = by_node[node]
        # Keep the table and its own node's text in one compile, even when the
        # combined evidence has to be read in chunks by the model.
        packet = _node_packet(group)
        size = len(json.dumps(packet, ensure_ascii=False, separators=(",", ":")))
        if files and (len(files) >= _MAX_BATCH_NODES or characters + size > _MAX_BATCH_CHARACTERS):
            yield SourceItemBatch(mapping, previous, covered, tuple(files), tuple(scope_ids))
            scope_ids, files, characters = [], [], 0
        suffix = ".full.json" if size > _MAX_BATCH_CHARACTERS else ".json"
        files.append((f"node-{len(files) + 1}{suffix}", packet))
        scope_ids.extend(request[field] for field, request in group)
        characters += size
    if files:
        yield SourceItemBatch(mapping, previous, covered, tuple(files), tuple(scope_ids))


def next_source_item_batch(host, current):
    return next(_pending_source_item_batches(host, current), None)


def _validate_batch_decisions(candidate, batch):
    actual = [item["scope_id"] for item in candidate.get("text_decisions", ())]
    actual.extend(item["logical_table_scope_id"] for item in candidate.get("table_decisions", ()))
    if candidate.get("retain_map_structure") or sorted(actual) != sorted(batch.scope_ids):
        raise ValueError("Return exactly the listed scopes, including explicit structure-only decisions.")
    decisions = deepcopy({"schema_version": "reqpilot-item-decisions/v1", **candidate})
    text_by_id = {item["scope_id"]: item for item in decisions.get("text_decisions", ())}
    tables = {scope["logical_table_scope_id"]: scope for _, packet in batch.files
              for scope in packet["scopes"] if "logical_table_scope_id" in scope}
    for table in decisions.get("table_decisions", ()):
        scope_id = table["logical_table_scope_id"]
        text_scope_id = tables[scope_id].get("source_content_from")
        for record in table["records"]:
            spans = record.get("owning_text_spans", ())
            if not spans:
                continue
            if text_scope_id not in text_by_id or not record.get("record_key"):
                raise ValueError("Table-owned text requires its paired text scope and an explicit record_key.")
            # The same ordered evidence backs both selectors. The compiler still
            # resolves the original ranges and verifies ownership and coverage.
            text_by_id[text_scope_id].setdefault("table_owned_spans", []).extend(
                {"logical_table_scope_id": scope_id, "record_key": record["record_key"], "text_span": span}
                for span in spans
            )
    return decisions


def _batch_schema(schema, batch):
    selected = [scope for _, packet in batch.files for scope in packet["scopes"]]
    bound = deepcopy(schema)
    bound["properties"].pop("retain_map_structure", None)
    bound["required"] = ["text_decisions", "table_decisions"]
    bound["$defs"]["TextDecisionInput"]["properties"].pop("table_owned_spans", None)
    bound["$defs"]["TableRecordInput"].setdefault("allOf", []).append({
        "if": {"required": ["owning_text_spans"], "properties": {"owning_text_spans": {"minItems": 1}}},
        "then": {"required": ["record_key"], "properties": {"record_key": {"type": "string"}}},
    })
    for output, scope_field in (("text_decisions", "scope_id"), ("table_decisions", "logical_table_scope_id")):
        ids = [scope[scope_field] for scope in selected if scope_field in scope]
        array = bound["properties"][output]
        array.update(minItems=len(ids), maxItems=len(ids))
        if ids:
            decision = array["items"]["$ref"].rsplit("/", 1)[-1]
            bound["$defs"][decision]["properties"][scope_field]["enum"] = ids
    return bound


def _proposal_checkpoint(invocation, *, provider, model_id, directory):
    digest = canonical_sha256({
        "binding": invocation.binding,
        "source_sha256": invocation.source_sha256,
        "schema": invocation.output_schema,
        "instructions": invocation.instructions,
        "files": invocation.files,
        "provider": provider,
        "model_id": model_id,
        "transport_version": PROVIDER_STRUCTURED_STAGE_VERSION,
    })
    return directory / f"{digest}.json"


def _read_batch_proposal(path, schema):
    try:
        stored = _read(path)
        payload = stored["proposal"]
        if stored["checkpoint"] != path.stem or stored["proposal_sha256"] != canonical_sha256(payload):
            return None
        result = CanonicalStageTransportResult(**payload["result"])
        if (result.output_schema_sha256 != canonical_sha256(schema) or
                result.tool_receipt_sha256 != canonical_sha256(result.tool_activity_summary)):
            return None
        if type(payload["attempt"]) is not int or payload["attempt"] not in (0, 1):
            return None
        if type(payload["model_milliseconds"]) is not int or payload["model_milliseconds"] < 0:
            return None
        return _BatchProposal(result, payload["model_milliseconds"], payload["attempt"])
    except (OSError, TypeError, ValueError, KeyError):
        return None


def _save_batch_proposal(path, proposal):
    payload = asdict(proposal)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_json(path, {"checkpoint": path.stem, "proposal": payload, "proposal_sha256": canonical_sha256(payload)})


def run_source_item_batches(host, driver, context, batch, *, goal, deadline, feedback_pending):
    """Use up to two model proposals concurrently and grow the baseline in source order."""
    pending = _pending_source_item_batches(host, {"MAP": batch.map_pointer, "ITEMS": batch.baseline_pointer})
    if next(pending, None) != batch:
        raise NonRetryableJobError(error_code="source_item_batch_input_changed",
            message="结构或条目版本已变化，请从当前版本接续。")
    pending = chain((batch,), pending)
    source = host._path(host.meta["source_path"])
    schema = host._run("schemas", {})["ItemDecisionsRequest"]
    progress = {"stage": "NATIVE_SOURCE_AGENT", "task_id": host.meta["task_id"]}
    table_guide = host.plugin_root / "skills/reqpilot/references/tables-and-relations.md"
    table_guidance = table_guide.read_text(encoding="utf-8") if table_guide.is_file() else ""
    checkpoint_dir = host.task_root / "source-item-proposals"
    controls = host.task_root / "controls.json"
    steering = _read(controls).get("steering", ()) if controls.is_file() else ()
    stop = lambda: context.cancellation_requested() or feedback_pending()

    def prepare(current):
        binding = {
            "task_id": host.meta["task_id"],
            "map_sha256": current.map_pointer["artifact_sha256"],
            "scope_ids": list(current.scope_ids),
            "steering_sha256": canonical_sha256(steering),
        }
        task = {"goal": goal, "scope_ids": list(current.scope_ids),
                "evidence": [name for name, _ in current.files]}
        output_schema = _batch_schema(schema, current)
        instructions = _DIRECTIVE
        if output_schema["properties"]["table_decisions"]["minItems"] and table_guidance:
            instructions = (table_guidance +
                "\n\nUse the table guide for semantic judgments. The batch interface below governs the response.\n" +
                _DIRECTIVE)
        invocation = ProviderStructuredStageInvocation(
            source_path=source, source_sha256=host.meta["source_sha256"],
            execution_mode="SOURCE_DOCUMENT_ITEM_BATCH", output_schema=output_schema, binding=binding,
            files=(("batch.json", task), *current.files), instructions=instructions,
        )
        return invocation, _proposal_checkpoint(invocation, provider=driver.provider, model_id=driver.model_id,
                                                directory=checkpoint_dir)

    def query(invocation, checkpoint, *, start_attempt=0, compiler_feedback=None):
        if stop():
            return None
        if start_attempt == 0:
            cached = _read_batch_proposal(checkpoint, invocation.output_schema)
            if cached is not None:
                return cached
        task = dict(invocation.files[0][1])
        if compiler_feedback:
            task["compiler_feedback"] = compiler_feedback
        for attempt in range(start_attempt, 2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise NonRetryableJobError(error_code="PROVIDER_LOOP_TIMEOUT",
                    message="本轮达到运行时限。已保存的条目可以接续。")
            transport = ProviderStructuredStageTransport(
                provider=driver.provider, model_id=driver.model_id, client_factory=driver.client_factory,
                timeout_seconds=min(remaining, _BATCH_TIMEOUT_SECONDS),
                cancellation_requested=stop, owns_client=False, max_model_steps=_MAX_MODEL_STEPS,
            )
            try:
                model_started = time.monotonic()
                result = transport.invoke(replace(invocation, files=(("batch.json", task), *invocation.files[1:])))
            except ProviderStructuredStageError as exc:
                if stop():
                    return None
                if attempt == 0 and str(exc) in _TRANSIENT_ERRORS:
                    continue
                if attempt == 0 and str(exc) in _INVALID_OUTPUT:
                    task["compiler_feedback"] = "Return one JSON object matching the batch schema, with every scope explicitly decided."
                    continue
                raise NonRetryableJobError(error_code=str(exc),
                    message="本批模型判断未完成。已保存的条目可以接续。") from None
            if driver.provider == "opencode-go" and result.tool_activity_summary["response_models"] != [driver.model_id]:
                raise NonRetryableJobError(error_code="source_item_batch_model_mismatch",
                    message="模型响应与本任务配置不一致。已保存的条目可以接续。")
            proposal = _BatchProposal(result, round((time.monotonic() - model_started) * 1000), attempt)
            _save_batch_proposal(checkpoint, proposal)
            return proposal

    previous, covered = batch.baseline_pointer, batch.covered_scope_ids
    with ThreadPoolExecutor(max_workers=_MAX_PARALLEL_BATCHES) as executor:
        while not stop() and (window := tuple(islice(pending, _MAX_PARALLEL_BATCHES))):
            host._pipeline_phase("SOURCE_ITEMS")
            count = sum(len(current.scope_ids) for current in window)
            context.heartbeat(progress={**progress, "message": f"正在判定 {len(window)} 批、共 {count} 个原文范围。"})
            work = []
            for current in window:
                invocation, checkpoint = prepare(current)
                work.append((current, invocation, checkpoint, executor.submit(query, invocation, checkpoint)))
            for current, invocation, checkpoint, future in work:
                if stop():
                    return
                proposal = future.result()
                if proposal is None or stop():
                    return
                rebased = replace(current, baseline_pointer=previous, covered_scope_ids=covered)
                while proposal is not None and not stop():
                    try:
                        candidate = _validate_batch_decisions(proposal.result.structured_output, rebased)
                        compiled = _compile_batch(host, context, rebased, candidate, proposal.result,
                            proposal.model_milliseconds, feedback_pending, deadline)
                    except ValueError as exc:
                        checkpoint.unlink(missing_ok=True)
                        if proposal.attempt:
                            raise NonRetryableJobError(error_code="source_item_batch_validation_failed",
                                message="本批条目未通过原文校验。前批已保存，可接续本批。") from None
                        context.heartbeat(progress={**progress, "message": "正在修正本批的原文校验问题。"})
                        proposal = query(invocation, checkpoint, start_attempt=1, compiler_feedback=str(exc)[-3000:])
                        continue
                    if not compiled:
                        return
                    stage = stage_index(host.task_root).get("ITEMS", {})
                    if stage.get("artifact_sha256") != compiled["stage_result"]["artifact_sha256"]:
                        raise NonRetryableJobError(error_code="source_item_batch_input_changed",
                            message="条目版本已变化，请从当前版本接续。")
                    previous = stage
                    covered = covered.union(rebased.scope_ids)
                    checkpoint.unlink(missing_ok=True)
                    context.heartbeat(progress={**progress,
                        "message": f"已保存 {compiled['source_item_count']} 条原文条目，剩余 {compiled['unprocessed_scope_count']} 个范围。"})
                    break
                else:
                    return


def _compile_batch(host, context, batch, candidate, result, model_milliseconds, feedback_pending, deadline):
    suffix = uuid4().hex
    input_path = f"inputs/source-items-{suffix}.json"
    output_dir = f"source-items-{suffix}"
    path = host._path(input_path, exists=False)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_json(path, candidate)
    arguments = {"map_dir": str(Path(batch.map_pointer["producer_path"]).parent),
                 "input": input_path, "output_dir": output_dir}
    if batch.baseline_pointer:
        arguments["baseline_dir"] = str(Path(batch.baseline_pointer["producer_path"]).parent)

    def commit():
        if context.cancellation_requested() or feedback_pending():
            return False
        if time.monotonic() >= deadline:
            raise NonRetryableJobError(error_code="PROVIDER_LOOP_TIMEOUT",
                message="本轮达到运行时限。已保存的条目可以接续。")
        current = stage_index(host.task_root)
        if current.get("MAP") != batch.map_pointer or current.get("ITEMS", {}) != batch.baseline_pointer:
            raise NonRetryableJobError(error_code="source_item_batch_input_changed",
                message="本批的结构或条目版本已变化，请从当前版本接续。")
        output = _read(host.workspace / output_dir / "source-requirement-baseline.json")
        if set(output["covered_scope_ids"]) != batch.covered_scope_ids.union(batch.scope_ids):
            raise ValueError("Compiled coverage does not match the selected source scopes.")
        return True

    identity = {
        "thread_id": result.runtime_thread_id, "turn_id": result.runtime_turn_id,
        "structured_stage": {
            "scope_ids": list(batch.scope_ids),
            "candidate_sha256": result.response_sha256,
            "compiler_input_sha256": canonical_sha256(candidate),
            "tool_receipt_sha256": result.tool_receipt_sha256,
            "model_stage_milliseconds": model_milliseconds,
            "activity": result.tool_activity_summary,
        },
    }
    response = host.invoke("reqpilot_run", {"operation": "compile-items", "arguments": arguments},
                           batch_commit=commit, batch_identity=identity)
    value = json.loads(response["content_items"][0]["text"])
    if not response["success"]:
        raise ValueError(value["error"])
    if value["status"] in {"ITEM_BATCH_NOT_COMMITTED", "WAITING_FOR_MAP_CONFIRMATION"}:
        return None
    if not value["stage_result"]["current"]:
        raise NonRetryableJobError(error_code="source_item_batch_input_changed",
            message="本批的结构或条目版本已变化，请从当前版本接续。")
    return value
