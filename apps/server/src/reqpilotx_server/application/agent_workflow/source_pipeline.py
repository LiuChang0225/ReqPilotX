"""Current document work and final coverage from the existing stage artifacts."""

from reqpilotx_server.ports.job_queue import NonRetryableJobError

PHASE_BY_OPERATION = {
    "capture": "PARSER",
    "capture-pdf-text": "PARSER",
    "read-pdf-visual": "PARSER",
    "revise-visual-text": "PARSER",
    "compile-map": "STRUCTURE",
    "compile-items": "SOURCE_ITEMS",
    "compile-images": "SOURCE_ITEMS",
    "decomposition-packet": "DECOMPOSITION",
    "compile-decomposition": "DECOMPOSITION",
    "analysis-packet": "ASSESSMENT",
    "compile-assessments": "ASSESSMENT",
    "deliver": "DELIVERY",
}


def reject_failed_agent_attempt(result):
    """Terminate a failed model attempt without promoting it to a successful job."""
    if result.status != "FAILED":
        return
    reason = result.receipt.get("reason_code")
    details = {
        "PROVIDER_LOOP_STEP_LIMIT": "本轮达到工具步数上限。已保存的成果可以接续。",
        "PROVIDER_LOOP_TIMEOUT": "本轮达到运行时限。已保存的成果可以接续。",
    }
    raise NonRetryableJobError(
        error_code=reason if reason in details else "source_agent_attempt_failed",
        message=details.get(reason, "本轮文档处理未完成。已保存的成果可以接续。"),
    )


def requirement_parents(baseline):
    return {
        record["source_record_id"] for record in baseline["records"]
        if record["requirementness"] == "REQUIREMENT"
    }


def undecided_parents(requirements, decomposition):
    decided = set((decomposition or {}).get("review_scope", {}).get("decided_source_item_ids", []))
    return requirements - decided


def source_pipeline_outcome(*, baseline, decomposition, assessments, analysis_policy, remaining_scopes):
    requirements = requirement_parents(baseline)
    missing_decomposition = len(undecided_parents(requirements, decomposition))
    if not requirements:
        analysis_state = "NOT_APPLICABLE"
    elif analysis_policy.get("status") == "SKIPPED":
        analysis_state = "SKIPPED"
    elif assessments is None:
        analysis_state = "NOT_STARTED"
    else:
        analysis_state = "COMPLETE" if assessments.get("status") == "COMPLETE" else "PARTIAL"

    phase = "DELIVERY"
    if remaining_scopes:
        phase = "SOURCE_ITEMS"
    elif missing_decomposition:
        phase = "DECOMPOSITION"
    elif analysis_state in {"NOT_STARTED", "PARTIAL"}:
        phase = "ASSESSMENT"
    return {
        "phase": phase,
        "complete": phase == "DELIVERY",
        "remaining_source_scopes": len(remaining_scopes),
        "remaining_decomposition_parents": missing_decomposition,
        "analysis_state": analysis_state,
        "analysis_skip_reason": analysis_policy.get("reason") if analysis_state == "SKIPPED" else None,
        "pending_evidence_units": (assessments or {}).get("pending_unit_count", 0),
    }
