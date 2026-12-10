"""Durable single-host queue with short transactional claims and publication."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from sqlite3 import Connection, Row
from typing import Any, TYPE_CHECKING
from uuid import uuid4

from reqpilotx_server.adapters.persistence.postgres_jobs import (
    JobConflictError,
    _canonical_json,
    _claim_profile_accepts_plan,
    _job_from_row,
    _plan_requires_connection_revision,
    _SHA256_RE,
    _validated_revision,
    _validated_token,
    _validated_worker_identity,
)
from reqpilotx_server.ports.job_queue import DurableJob, JobLeaseLostError, JobStatus, WorkerFleetState

if TYPE_CHECKING:
    from reqpilotx_server.infrastructure.sqlite import SQLiteDatabase


_ACTIVE = ("RUNNING", "CANCEL_REQUESTED")
_SERIAL_DOCUMENT_KINDS = (
    "document.extract",
    "document.restore",
    "structure.optimize",
    "agent.source-requirement.baseline",
    "agent.source-item-text.baseline",
    "agent.source-item.scope-revision",
    "agent.source-item.decompose",
    "agent.source-item.classify",
    "agent.source-item.images",
)
_BASELINE_PUBLICATIONS = {
    "agent.source-requirement.baseline",
    "agent.source-item-text.baseline",
    "agent.source-item.scope-revision",
    "agent.source-item.classify",
    "agent.source-item.images",
    "agent.source-item.direct-revision",
    "agent.source-item.loop",
    "agent.source-item.extract-loop",
}
_WORKBENCH = "source-item-workbench-v1"


def _stamp(now: datetime) -> str:
    return now.isoformat(timespec="microseconds")


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _decode(row: Row) -> DurableJob:
    job = _job_from_row(row)
    return replace(
        job,
        lease_expires_at=_time(row["lease_expires_at"]) if row["lease_expires_at"] else None,
        available_at=_time(row["available_at"]),
        created_at=_time(row["created_at"]),
        updated_at=_time(row["updated_at"]),
    )


def _row(connection: Connection, job_id: str) -> Row | None:
    return connection.execute("SELECT * FROM runtime_jobs WHERE id = ?", (job_id,)).fetchone()


def _update(connection: Connection, job_id: str, **values: Any) -> Row:
    assignments = ", ".join(f"{name} = ?" for name in values)
    return connection.execute(
        f"UPDATE runtime_jobs SET {assignments} WHERE id = ? RETURNING *",
        (*values.values(), job_id),
    ).fetchone()


def _leased(connection: Connection, job_id: str, worker_id: str, now: datetime) -> Row:
    job_id = _validated_token(job_id, "job_id")
    worker_id = _validated_token(worker_id, "worker_id")
    record = _row(connection, job_id)
    if (
        record is None or record["lease_owner"] != worker_id or record["status"] not in _ACTIVE
        or not record["lease_expires_at"] or _time(record["lease_expires_at"]) < now
    ):
        raise JobLeaseLostError("The job lease is missing, expired, or owned by another worker.")
    return record


def _can_claim_extraction(payload: dict[str, Any], revision: int) -> bool:
    requirements = payload.get("execution_requirements")
    if isinstance(requirements, dict):
        if requirements.get("schema_version") != "document-extraction-execution-requirements/v1":
            return False
        required = requirements.get("connection_revision_required")
        return required is False or (
            required is True and str(requirements.get("required_connection_revision")) == str(revision)
        )
    plan = payload.get("processing_plan")
    return isinstance(plan, dict) and (
        (bool(plan) and not _plan_requires_connection_revision(plan))
        or str(plan.get("connection_revision")) == str(revision)
    )


def _reap(connection: Connection, now: datetime, *, job_id: str = "", entrypoint: str = "") -> None:
    stamp = _stamp(now)
    connection.execute(
        """
        UPDATE runtime_jobs
        SET status = CASE WHEN cancel_requested OR status = 'CANCEL_REQUESTED'
                          THEN 'CANCELLED' ELSE 'FAILED' END,
            error_code = CASE WHEN cancel_requested OR status = 'CANCEL_REQUESTED'
                              THEN '' ELSE 'job_attempts_exhausted' END,
            error_message = CASE WHEN cancel_requested OR status = 'CANCEL_REQUESTED'
                                 THEN '' ELSE 'The worker lease expired after the final delivery attempt.' END,
            lease_owner = '', lease_expires_at = NULL,
            finished_at = COALESCE(finished_at, ?), updated_at = ?,
            generation = generation + 1
        WHERE status IN ('RUNNING', 'CANCEL_REQUESTED')
          AND julianday(lease_expires_at) < julianday(?)
          AND attempts >= max_attempts
          AND (? = '' OR id = ?)
          AND (? = '' OR json_extract(payload, '$.application_entrypoint') = ?)
        """,
        (stamp, stamp, stamp, job_id, job_id, entrypoint, entrypoint),
    )


class SQLiteJobQueue:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def enqueue(self, *, kind, aggregate_type, aggregate_id, idempotency_key, payload,
                priority=0, max_attempts=3) -> DurableJob:
        kind = _validated_token(kind, "kind")
        aggregate_type = _validated_token(aggregate_type, "aggregate_type")
        aggregate_id = _validated_token(aggregate_id, "aggregate_id")
        idempotency_key = _validated_token(idempotency_key, "idempotency_key")
        if not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20.")
        body = _canonical_json(payload)
        digest = hashlib.sha256(body.encode()).hexdigest()
        with self.database.connection(immediate=True) as connection:
            now = datetime.now(UTC)
            stamp = _stamp(now)
            entrypoint = _WORKBENCH if payload.get("application_entrypoint") == _WORKBENCH else ""
            _reap(connection, now, entrypoint=entrypoint)
            record = connection.execute(
                "SELECT * FROM runtime_jobs WHERE kind = ? AND idempotency_key = ?",
                (kind, idempotency_key),
            ).fetchone()
            if record is not None:
                if record["payload_sha256"] != digest:
                    raise JobConflictError("Job idempotency key is already bound to different input.")
                return _decode(record)
            active = connection.execute(
                """
                SELECT 1 FROM runtime_jobs WHERE kind = ? AND aggregate_type = ? AND aggregate_id = ?
                  AND status IN ('PENDING', 'RUNNING', 'CANCEL_REQUESTED')
                """,
                (kind, aggregate_type, aggregate_id),
            ).fetchone()
            if active is not None:
                raise JobConflictError("Another active job already owns this aggregate.")
            record = connection.execute(
                """
                INSERT INTO runtime_jobs(id, kind, aggregate_type, aggregate_id, idempotency_key,
                    payload, payload_sha256, priority, max_attempts, available_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *
                """,
                (f"job-{uuid4().hex}", kind, aggregate_type, aggregate_id, idempotency_key, body,
                 digest, int(priority), max_attempts, stamp, stamp, stamp),
            ).fetchone()
        return _decode(record)

    def claim(self, *, worker_id, lease_seconds, accepted_kinds=(), claim_profile="general",
              observed_connection_revision=0, job_id="", required_entrypoint="") -> DurableJob | None:
        worker_id = _validated_token(worker_id, "worker_id")
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600.")
        kinds = tuple(_validated_token(item, "accepted_kind") for item in accepted_kinds)
        claim_profile = _validated_token(claim_profile, "claim_profile")
        if claim_profile not in {"general", "local-extraction-no-llm"}:
            raise ValueError("Unsupported durable worker claim profile.")
        revision = _validated_revision(observed_connection_revision)
        job_id = _validated_token(job_id, "job_id") if job_id else ""
        entrypoint = _validated_token(required_entrypoint, "required_entrypoint") if required_entrypoint else ""
        with self.database.connection(immediate=True) as connection:
            now = datetime.now(UTC)
            stamp = _stamp(now)
            _reap(connection, now, job_id=job_id, entrypoint=entrypoint)
            rows = connection.execute(
                """
                SELECT * FROM runtime_jobs WHERE attempts < max_attempts
                AND ((status = 'PENDING' AND julianday(available_at) <= julianday(?))
                   OR (status IN ('RUNNING', 'CANCEL_REQUESTED') AND julianday(lease_expires_at) < julianday(?)))
                AND (? = '' OR id = ?)
                AND (? = '' OR json_extract(payload, '$.application_entrypoint') = ?)
                AND (? = '[]' OR kind IN (SELECT value FROM json_each(?)))
                ORDER BY priority DESC, created_at, id
                """,
                (stamp, stamp, job_id, job_id, entrypoint, entrypoint, json.dumps(kinds), json.dumps(kinds)),
            )
            for record in rows:
                job = _decode(record)
                if job.kind == "document.extract" and not _can_claim_extraction(job.payload, revision):
                    continue
                if claim_profile != "general" and (
                    job.kind != "document.extract"
                    or not isinstance(job.payload.get("processing_plan"), dict)
                    or job.payload["processing_plan"].get("llm_provider") != "none"
                ):
                    continue
                if job.kind == "agent.source-item.images" and job.payload.get("application_entrypoint") == _WORKBENCH:
                    dependencies = job.payload.get("dependency_job_ids", [])
                    if not isinstance(dependencies, list) or any(
                        not isinstance(dep, str) or not connection.execute(
                            "SELECT 1 FROM runtime_jobs WHERE id = ? AND status = 'SUCCEEDED'", (dep,),
                        ).fetchone() for dep in dependencies
                    ):
                        continue
                if _claim_blocked(connection, job, stamp):
                    continue
                rows.close()
                return _decode(_update(
                    connection, job.job_id, lease_owner=worker_id, attempts=job.attempts + 1,
                    status=JobStatus.CANCEL_REQUESTED if job.cancel_requested else JobStatus.RUNNING,
                    generation=job.generation + 1, lease_expires_at=_stamp(now + timedelta(seconds=lease_seconds)),
                    started_at=record["started_at"] or stamp, updated_at=stamp,
                ))
        return None

    def release_claim(self, *, job_id, worker_id) -> DurableJob:
        with self.database.connection(immediate=True) as connection:
            now = datetime.now(UTC)
            record = _leased(connection, job_id, worker_id, now)
            cancelled = record["cancel_requested"]
            return _decode(_update(
                connection, job_id, status=JobStatus.CANCELLED if cancelled else JobStatus.PENDING,
                attempts=max(0, record["attempts"] - 1), lease_owner="", lease_expires_at=None,
                started_at=record["started_at"] if record["attempts"] > 1 else None,
                finished_at=_stamp(now) if cancelled else None, updated_at=_stamp(now),
            ))

    def heartbeat(self, *, job_id, worker_id, lease_seconds, progress=None) -> DurableJob:
        if not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 5 and 3600.")
        with self.database.connection(immediate=True) as connection:
            now = datetime.now(UTC)
            record = _leased(connection, job_id, worker_id, now)
            progress_json = record["progress"]
            if progress is not None:
                sealed = json.loads(progress_json)
                if sealed.get("non_cancellable") is True:
                    progress = {**progress, "non_cancellable": True}
                    if "source_asset_publication_generation" in sealed:
                        progress["source_asset_publication_generation"] = sealed["source_asset_publication_generation"]
                progress_json = _canonical_json(progress)
            return _decode(_update(
                connection, job_id, lease_expires_at=_stamp(now + timedelta(seconds=lease_seconds)),
                progress=progress_json, updated_at=_stamp(now),
                status=JobStatus.CANCEL_REQUESTED if record["cancel_requested"] else record["status"],
            ))

    def mark_non_cancellable(self, *, job_id, worker_id) -> DurableJob:
        with self.database.connection(immediate=True) as connection:
            now = datetime.now(UTC)
            record = _leased(connection, job_id, worker_id, now)
            if record["status"] != JobStatus.RUNNING or record["cancel_requested"]:
                raise JobLeaseLostError("The job was cancelled before publication.")
            progress = {**json.loads(record["progress"]), "non_cancellable": True}
            return _decode(_update(connection, job_id, progress=_canonical_json(progress), updated_at=_stamp(now)))

    def succeed(self, *, job_id, worker_id, result) -> DurableJob:
        from reqpilotx_server.adapters.persistence.sqlite_agent_publication import publish_job_result_sqlite

        body = {key: value for key, value in result.items() if key != "_manual_decision_contexts"}
        with self.database.connection(immediate=True) as connection:
            now = datetime.now(UTC)
            record = _leased(connection, job_id, worker_id, now)
            progress = json.loads(record["progress"])
            fields = {"lease_owner": "", "lease_expires_at": None, "finished_at": _stamp(now),
                      "updated_at": _stamp(now)}
            if record["cancel_requested"]:
                progress = _with_last_failure(record, progress)
                return _decode(_update(connection, job_id, status=JobStatus.CANCELLED, result=None,
                                       error_code="", error_message="", progress=_canonical_json(progress), **fields))
            conflict = _source_item_publication_conflict(connection, record, result)
            if conflict is not None:
                progress["unpublished_result"] = body
                return _decode(_update(connection, job_id, status=JobStatus.FAILED, result=None,
                    error_code="source_item_publication_conflict", error_message=conflict,
                    progress=_canonical_json(progress), **fields))
            progress = _with_last_failure(record, progress)
            published = _update(connection, job_id, status=JobStatus.SUCCEEDED, result=_canonical_json(body),
                error_code="", error_message="", progress=_canonical_json(progress), **fields)
            extra = publish_job_result_sqlite(connection, published, result)
            if extra:
                published = _update(connection, job_id, result=_canonical_json({**body, **extra}))
            return _decode(published)

    def fail(self, *, job_id, worker_id, error_code, error_message, retry_delay_seconds) -> DurableJob:
        error_code = _validated_token(error_code, "error_code")
        if retry_delay_seconds is not None and not 0 <= retry_delay_seconds <= 86400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400.")
        with self.database.connection(immediate=True) as connection:
            now = datetime.now(UTC)
            record = _leased(connection, job_id, worker_id, now)
            cancelled = record["cancel_requested"]
            retry = not cancelled and retry_delay_seconds is not None and record["attempts"] < record["max_attempts"]
            status = JobStatus.CANCELLED if cancelled else JobStatus.PENDING if retry else JobStatus.FAILED
            return _decode(_update(
                connection, job_id, status=status, lease_owner="", lease_expires_at=None,
                error_code=error_code, error_message=str(error_message or "")[:4000], updated_at=_stamp(now),
                available_at=_stamp(now + timedelta(seconds=retry_delay_seconds)) if retry else record["available_at"],
                finished_at=None if retry else _stamp(now),
            ))

    def request_cancel(self, job_id) -> DurableJob | None:
        job_id = _validated_token(job_id, "job_id")
        with self.database.connection(immediate=True) as connection:
            now = datetime.now(UTC)
            _reap(connection, now, job_id=job_id)
            record = _row(connection, job_id)
            if (record is None or record["status"] not in ("PENDING", *_ACTIVE)
                    or json.loads(record["progress"]).get("non_cancellable") is True):
                return None
            pending = record["status"] == JobStatus.PENDING
            return _decode(_update(connection, job_id, cancel_requested=1,
                status=JobStatus.CANCELLED if pending else JobStatus.CANCEL_REQUESTED,
                finished_at=_stamp(now) if pending else record["finished_at"], updated_at=_stamp(now)))

    def supersede_pending(self, job_id, *, reason_code) -> DurableJob | None:
        job_id = _validated_token(job_id, "job_id")
        reason_code = _validated_token(reason_code, "reason_code")
        with self.database.connection(immediate=True) as connection:
            record = _row(connection, job_id)
            if record is None or record["status"] != JobStatus.PENDING or record["lease_owner"]:
                return None
            stamp = _stamp(datetime.now(UTC))
            return _decode(_update(connection, job_id, status=JobStatus.CANCELLED, cancel_requested=1,
                error_code=reason_code, error_message="", finished_at=stamp, updated_at=stamp))

    def get(self, job_id) -> DurableJob | None:
        job_id = _validated_token(job_id, "job_id")
        with self.database.connection() as connection:
            record = _row(connection, job_id)
        return self._read_job(record)

    def _read_job(self, record):
        if record is None:
            return None
        job = _decode(record)
        if (job.status in _ACTIVE and job.attempts >= job.max_attempts and job.lease_expires_at
                and job.lease_expires_at < datetime.now(UTC)):
            with self.database.connection(immediate=True) as connection:
                _reap(connection, datetime.now(UTC), job_id=job.job_id)
                current = _row(connection, job.job_id)
                return _decode(current) if current is not None else None
        return job

    def get_by_idempotency(self, *, kind, idempotency_key) -> DurableJob | None:
        kind = _validated_token(kind, "kind")
        key = _validated_token(idempotency_key, "idempotency_key")
        with self.database.connection() as connection:
            record = connection.execute(
                "SELECT * FROM runtime_jobs WHERE kind = ? AND idempotency_key = ?", (kind, key),
            ).fetchone()
        return _decode(record) if record is not None else None

    def get_latest(self, *, kind, aggregate_type, aggregate_id) -> DurableJob | None:
        args = _aggregate_args(kind, aggregate_type, aggregate_id)
        with self.database.connection() as connection:
            record = connection.execute(
                """SELECT * FROM runtime_jobs WHERE kind = ? AND aggregate_type = ? AND aggregate_id = ?
                   ORDER BY created_at DESC, id DESC LIMIT 1""", args,
            ).fetchone()
        return self._read_job(record)

    def get_latest_succeeded(self, *, kind, aggregate_type, aggregate_id, payload_filters=None,
                             require_result_key="") -> DurableJob | None:
        args = _aggregate_args(kind, aggregate_type, aggregate_id)
        key = _validated_token(require_result_key, "require_result_key") if require_result_key else ""
        order = _BASELINE_REVISION_ORDER + ", " if kind in _BASELINE_PUBLICATIONS else ""
        with self.database.connection() as connection:
            rows = connection.execute(
                f"""SELECT * FROM runtime_jobs WHERE kind = ? AND aggregate_type = ? AND aggregate_id = ?
                    AND status = 'SUCCEEDED' ORDER BY {order}created_at DESC, id DESC""", args,
            )
            for row in rows:
                job = _decode(row)
                if key and key not in (job.result or {}):
                    continue
                if all(job.payload.get(name) == value and name in job.payload
                       for name, value in (payload_filters or {}).items()):
                    return job
        return None

    def compare_and_set_succeeded_result(self, *, job_id, expected_result, result,
                                          artifact_operation_id="") -> DurableJob | None:
        from reqpilotx_server.adapters.persistence.sqlite_agent_publication import replace_extraction_artifact_sqlite

        job_id = _validated_token(job_id, "job_id")
        operation_id = _validated_token(artifact_operation_id, "artifact_operation_id")
        with self.database.connection(immediate=True) as connection:
            row = _row(connection, job_id)
            if (row is None or row["status"] != JobStatus.SUCCEEDED or row["result"] is None
                    or json.loads(row["result"]) != expected_result):
                return None
            updated = _update(connection, job_id, result=_canonical_json(result),
                progress=_canonical_json(_with_last_failure(row, json.loads(row["progress"]))),
                error_code="", error_message="", updated_at=_stamp(datetime.now(UTC)),
                generation=row["generation"] + 1)
            replace_extraction_artifact_sqlite(connection, updated, expected_result, result, operation_id)
            return _decode(updated)

    def queue_diagnostics(self, job_id) -> dict[str, int | None]:
        job_id = _validated_token(job_id, "job_id")
        with self.database.connection() as connection:
            record = _row(connection, job_id)
            if record is None:
                return {"position": None, "ahead_count": 0, "running_count": 0}
            job = _decode(record)
            plan = job.payload.get("processing_plan")
            local = (job.kind == "document.extract" and isinstance(plan, dict)
                     and plan.get("llm_provider") == "none")
            stamp = _stamp(datetime.now(UTC))
            ahead = connection.execute(
                """SELECT COUNT(*) FROM runtime_jobs
                   WHERE status = 'PENDING' AND julianday(available_at) <= julianday(?) AND id <> ?
                     AND (? = 0 OR (kind = 'document.extract' AND json_extract(payload, '$.processing_plan.llm_provider') = 'none'))
                     AND (priority > ? OR (priority = ? AND (created_at, id) < (?, ?)))""",
                (stamp, job_id, local, job.priority, job.priority, record["created_at"], job_id),
            ).fetchone()[0] if job.status == JobStatus.PENDING else 0
            running = connection.execute(
                """SELECT COUNT(*) FROM runtime_jobs WHERE status IN ('RUNNING', 'CANCEL_REQUESTED')
                   AND julianday(lease_expires_at) >= julianday(?)
                   AND (? = 1 OR lease_owner NOT LIKE 'local-%-slot-2-%')""", (stamp, local),
            ).fetchone()[0]
        return {"position": ahead + 1 if job.status == JobStatus.PENDING else None,
                "ahead_count": ahead, "running_count": running}

    def register_worker(self, *, worker_id, slot, claim_profile, accepted_kinds, connection_revision,
                        source_revision, runtime_instance_id, state) -> None:
        self._write_worker_presence(reset_registration=True, worker_id=worker_id, slot=slot,
            claim_profile=claim_profile, accepted_kinds=accepted_kinds, connection_revision=connection_revision,
            source_revision=source_revision, runtime_instance_id=runtime_instance_id, state=state)

    def heartbeat_worker(self, *, worker_id, slot, claim_profile, accepted_kinds, connection_revision,
                         source_revision, runtime_instance_id, state) -> None:
        self._write_worker_presence(reset_registration=False, worker_id=worker_id, slot=slot,
            claim_profile=claim_profile, accepted_kinds=accepted_kinds, connection_revision=connection_revision,
            source_revision=source_revision, runtime_instance_id=runtime_instance_id, state=state)

    def _write_worker_presence(self, *, reset_registration: bool, **worker) -> None:
        identity = _validated_worker_identity(**worker)
        identity["accepted_kinds"] = json.dumps(identity["accepted_kinds"])
        stamp = _stamp(datetime.now(UTC))
        registered_at = "registered_at = excluded.registered_at," if reset_registration else ""
        with self.database.connection(immediate=True) as connection:
            connection.execute(
                f"""
                INSERT INTO runtime_worker_fleet(worker_id, slot, claim_profile, accepted_kinds,
                   connection_revision, source_revision, runtime_instance_id, state,
                   registered_at, last_heartbeat_at, updated_at)
                VALUES (:worker_id, :slot, :claim_profile, :accepted_kinds, :connection_revision,
                   :source_revision, :runtime_instance_id, :state, :stamp, :stamp, :stamp)
                ON CONFLICT (worker_id) DO UPDATE SET slot = excluded.slot, claim_profile = excluded.claim_profile,
                   accepted_kinds = excluded.accepted_kinds, connection_revision = excluded.connection_revision,
                   source_revision = excluded.source_revision, runtime_instance_id = excluded.runtime_instance_id,
                   state = excluded.state, {registered_at}
                   last_heartbeat_at = excluded.last_heartbeat_at, updated_at = excluded.updated_at
                """, {**identity, "stamp": stamp},
            )

    def unregister_worker(self, *, worker_id) -> None:
        worker_id = _validated_token(worker_id, "worker_id")
        with self.database.connection(immediate=True) as connection:
            connection.execute("DELETE FROM runtime_worker_fleet WHERE worker_id = ?", (worker_id,))

    def worker_fleet_status(self, *, desired_revision, required_kind, plan=None, require_connection_revision=None):
        desired_revision = _validated_revision(desired_revision)
        required_kind = _validated_token(required_kind, "required_kind")
        plan = dict(plan or {})
        if require_connection_revision is not None and type(require_connection_revision) is not bool:
            raise ValueError("require_connection_revision must be a boolean or null.")
        revision_required = (
            _plan_requires_connection_revision(plan) if require_connection_revision is None else require_connection_revision
        )
        source = str(plan.get("source_revision") or plan.get("runtime_source_revision")
                     or os.getenv("REQPILOT_RUNTIME_SOURCE_REVISION") or "").strip()
        instance = str(plan.get("runtime_instance_id") or os.getenv("REQPILOT_LOCAL_RUNTIME_INSTANCE_ID") or "").strip()
        now = datetime.now(UTC)
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM runtime_worker_fleet ORDER BY slot, claim_profile, registered_at"
            ).fetchall()
        workers = []
        for row in rows:
            kinds = json.loads(row["accepted_kinds"])
            age = max(0, (now - _time(row["last_heartbeat_at"])).total_seconds())
            fresh, revision = age <= 15, row["connection_revision"] == desired_revision
            profile = _claim_profile_accepts_plan(
                claim_profile=row["claim_profile"], required_kind=required_kind, plan=plan,
            )
            source_matches = not source or row["source_revision"] == source
            instance_matches = not instance or row["runtime_instance_id"] == instance
            eligible = (fresh and required_kind in kinds and row["state"] != WorkerFleetState.DRAINING
                        and (not revision_required or revision) and source_matches and instance_matches and profile)
            workers.append({
                "slot": row["slot"], "claim_profile": row["claim_profile"], "accepted_kinds": kinds,
                "connection_revision": row["connection_revision"], "state": row["state"], "fresh": fresh,
                "revision_match": revision, "eligible": eligible, "last_seen_age_seconds": int(age),
                "source_revision_match": source_matches, "runtime_instance_match": instance_matches,
                "claim_profile_match": profile,
            })
        live = [worker for worker in workers if worker["fresh"]]
        eligible_count = sum(worker["eligible"] for worker in live)
        syncing = any(required_kind in worker["accepted_kinds"] and worker["state"] != WorkerFleetState.DRAINING
                      and worker["claim_profile_match"] for worker in live)
        return {
            "schema_version": "runtime-worker-fleet-status/v1",
            "state": "READY" if eligible_count else "SYNCING" if syncing else "UNAVAILABLE",
            "desired_connection_revision": desired_revision, "required_kind": required_kind,
            "revision_required": revision_required, "registered_worker_count": len(workers),
            "live_worker_count": len(live), "eligible_worker_count": eligible_count,
            "idle_worker_count": sum(worker["state"] == WorkerFleetState.IDLE for worker in live),
            "active_worker_count": sum(worker["state"] == WorkerFleetState.ACTIVE for worker in live),
            "draining_worker_count": sum(worker["state"] == WorkerFleetState.DRAINING for worker in live),
            "stale_revision_worker_count": sum(revision_required and required_kind in worker["accepted_kinds"]
                and worker["claim_profile_match"] and not worker["revision_match"] for worker in live),
            "workers": workers,
        }


def _aggregate_args(kind: str, aggregate_type: str, aggregate_id: str) -> tuple[str, str, str]:
    return (_validated_token(kind, "kind"), _validated_token(aggregate_type, "aggregate_type"),
            _validated_token(aggregate_id, "aggregate_id"))


def _with_last_failure(row: Row, progress: dict) -> dict:
    if row["error_code"]:
        progress["last_failure"] = {"error_code": row["error_code"], "error_message": row["error_message"]}
    return progress


def _claim_blocked(connection: Connection, job: DurableJob, now: str) -> bool:
    if job.kind in _SERIAL_DOCUMENT_KINDS:
        selectors = """aggregate_type = ? AND aggregate_id = ?
            AND kind IN (SELECT value FROM json_each(?))"""
        parameters = (job.aggregate_type, job.aggregate_id, json.dumps(_SERIAL_DOCUMENT_KINDS))
    elif job.kind == "knowledge.sync":
        selectors, parameters = "kind = 'knowledge.sync'", ()
    else:
        return False
    return connection.execute(
        f"""SELECT 1 FROM runtime_jobs WHERE id <> ? AND status IN ('RUNNING', 'CANCEL_REQUESTED')
            AND julianday(lease_expires_at) >= julianday(?) AND {selectors} LIMIT 1""",
        (job.job_id, now, *parameters),
    ).fetchone() is not None


_BASELINE_REVISION_ORDER = """COALESCE(CAST(json_extract(result, '$.baseline_revision_artifact.baseline_revision')
    AS INTEGER), CAST(json_extract(result, '$.baseline_revision') AS INTEGER), 0) DESC"""
_PUBLISHED_SOURCE = """FROM runtime_jobs WHERE status = 'SUCCEEDED' AND aggregate_type = 'sor-document'
    AND aggregate_id = ? AND json_extract(payload, '$.project_id') = ?"""
_PUBLISHED_BASELINE = """AND (json_type(result, '$.baseline_revision_artifact') = 'object'
    OR json_type(result, '$.native_source_graph_artifact') = 'object')"""


def source_item_semantic_head_job_id_sqlite(connection, project_id, document_id, source_sha256):
    record = connection.execute(
        f"""SELECT id {_PUBLISHED_SOURCE} AND json_extract(result, '$.source_sha256') = ?
            AND (json_type(result, '$.baseline_revision_artifact') IS NOT NULL
                 OR json_type(result, '$.native_source_graph_artifact') IS NOT NULL
                 OR json_type(result, '$.annotations_artifact') IS NOT NULL
                 OR json_type(result, '$.image_annotations_artifact') IS NOT NULL
                 OR json_type(result, '$.decomposition_artifact') IS NOT NULL
                 OR (kind = 'agent.source-item.decompose'
                     AND json_extract(result, '$.publication_mode') = 'WORKING_PROPOSAL'))
            ORDER BY updated_at DESC, id DESC LIMIT 1""",
        (document_id, project_id, source_sha256),
    ).fetchone()
    return record["id"] if record else None


def _source_item_publication_conflict(connection: Connection, job: Row, result: dict[str, Any]) -> str | None:
    if not str(job["kind"]).startswith("agent.source-") or not (
        result.get("baseline_revision_artifact") or result.get("expected_live_baseline_sha256")
        or result.get("native_source_graph_artifact")
    ):
        return None
    payload = json.loads(job["payload"])
    project_id, document_id = str(payload.get("project_id") or ""), str(job["aggregate_id"])
    source_sha = str(result.get("source_sha256") or "")
    map_sha = str(result.get("document_map_artifact_sha256") or "")
    if not project_id or not _SHA256_RE.fullmatch(source_sha) or not _SHA256_RE.fullmatch(map_sha):
        return "原文发布的项目、来源或文档组织身份缺失。"
    document = connection.execute("SELECT source_sha256 FROM sor_documents WHERE id = ? AND project_id = ?",
                                  (document_id, project_id)).fetchone()
    if document is None or document["source_sha256"] != source_sha or payload.get("source_sha256") != source_sha:
        return "原文件已改变，本轮候选保留为未发布工件。"
    if "expected_source_item_semantic_head_job_id" in result:
        actual_head = source_item_semantic_head_job_id_sqlite(connection, project_id, document_id, source_sha)
        if actual_head != result["expected_source_item_semantic_head_job_id"]:
            return "原文、派生或图片释读已有更新，本轮候选保留为未发布工件。"
    if result.get("expected_structure_head_verified") is True:
        head = connection.execute(
            """SELECT revision_sha256 FROM agent_structure_working_revision_heads
               WHERE project_id = ? AND sor_document_id = ? AND source_sha256 = ?
               ORDER BY updated_at DESC, revision DESC LIMIT 1""", (project_id, document_id, source_sha),
        ).fetchone()
        if (head["revision_sha256"] if head else None) != result.get("expected_structure_head_revision_sha256"):
            return "原文组织已改变，本轮候选保留为未发布工件。"
    if result.get("expected_no_source_graph") is True:
        existing = connection.execute(
            f"""SELECT 1 {_PUBLISHED_SOURCE} {_PUBLISHED_BASELINE}
                AND json_extract(result, '$.source_sha256') = ? LIMIT 1""",
            (document_id, project_id, source_sha),
        ).fetchone()
        if existing is not None:
            return "原文件已有另一份工作图谱，本轮初始候选保留为未发布工件。"
    expected_graph = result.get("expected_native_source_graph_object_sha256")
    if expected_graph is not None:
        if not isinstance(expected_graph, str) or not _SHA256_RE.fullmatch(expected_graph):
            return "图谱发布缺少有效的前版对象绑定。"
        graph = connection.execute(
            f"""SELECT json_extract(result, '$.native_source_graph_artifact.object_sha256') AS object_sha256
                {_PUBLISHED_SOURCE} AND json_extract(result, '$.source_sha256') = ?
                AND json_type(result, '$.native_source_graph_artifact') = 'object'
                ORDER BY updated_at DESC LIMIT 1""",
            (document_id, project_id, source_sha),
        ).fetchone()
        if graph is None or graph["object_sha256"] != expected_graph:
            return "原文图谱已被另一轮更新，本轮候选保留为未发布工件。"
    expected = result.get("expected_live_baseline_sha256") or (result.get("predecessor_baseline_revision_artifact") or {}).get("baseline_artifact_sha256")
    if expected is None:
        return None
    if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
        return "原文发布缺少有效的前版绑定。"
    expected_map = result.get("expected_document_map_artifact_sha256") or map_sha
    if not isinstance(expected_map, str) or not _SHA256_RE.fullmatch(expected_map):
        return "原文发布缺少有效的组织前版绑定。"
    latest = connection.execute(
        f"""SELECT json_extract(result, '$.source_sha256') AS source_sha256,
                   json_extract(result, '$.document_map_artifact_sha256') AS map_sha256,
                   COALESCE(json_extract(result, '$.baseline_revision_artifact.baseline_artifact_sha256'),
                            json_extract(result, '$.baseline_sha256')) AS baseline_sha256
            {_PUBLISHED_SOURCE} {_PUBLISHED_BASELINE}
            AND kind LIKE 'agent.source-%'
            ORDER BY {_BASELINE_REVISION_ORDER}, updated_at DESC LIMIT 1""", (document_id, project_id),
    ).fetchone()
    if expected_graph is not None and latest is None:
        return "原文图谱的工作基线前版已不存在。"
    if latest is not None and (latest["source_sha256"], latest["map_sha256"], latest["baseline_sha256"]) != (
        source_sha, expected_map, expected
    ):
        return "原文工作版已被另一轮修订更新，本轮候选保留为未发布工件。"
    return None
