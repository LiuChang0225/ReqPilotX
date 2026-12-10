"""Promote SQLite job references and working opinions in the queue transaction."""

from __future__ import annotations

from .postgres_jobs import (
    _publish_document_source_asset_references,
    _publish_extraction_result_artifact_reference,
    _rebind_manual_opinions_after_publication,
    _replace_succeeded_extraction_result_artifact_reference,
)
from .sqlite_agent_repositories import SQLiteAgentConnection


def publish_job_result_sqlite(connection, row, result):
    manual = _rebind_manual_opinions_after_publication(connection, row, result)
    transaction = SQLiteAgentConnection(connection)
    _publish_document_source_asset_references(transaction, row)
    _publish_extraction_result_artifact_reference(transaction, row)
    if manual and manual.get("status") not in {"NO_MANUAL_STORAGE", "NO_MANUAL_DECISIONS"}:
        return {"manual_decision_rebind": manual}
    return None


def replace_extraction_artifact_sqlite(connection, row, expected_result, result, operation_id):
    _replace_succeeded_extraction_result_artifact_reference(
        SQLiteAgentConnection(connection), row, expected_result, result, operation_id,
    )
