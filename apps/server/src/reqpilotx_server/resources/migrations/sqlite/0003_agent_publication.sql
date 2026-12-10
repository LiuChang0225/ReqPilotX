-- Agent repositories and extraction object ownership under the local writer transaction.
CREATE UNIQUE INDEX IF NOT EXISTS idx_sor_documents_asset_ownership_identity
    ON sor_documents(id, project_id, source_sha256);

CREATE TABLE IF NOT EXISTS table_projection_revisions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL,
    structure_snapshot_id TEXT NOT NULL,
    logical_table_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    action TEXT NOT NULL,
    projection_id TEXT NOT NULL DEFAULT '',
    projection_sha256 TEXT NOT NULL DEFAULT '',
    projection_json TEXT NOT NULL DEFAULT '',
    evidence_bindings_json TEXT NOT NULL DEFAULT '[]',
    supersedes_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (
        sor_document_id,
        source_sha256,
        structure_snapshot_id,
        logical_table_id,
        revision
    )
);

CREATE INDEX IF NOT EXISTS idx_table_projection_revisions_scope
    ON table_projection_revisions (
        sor_document_id,
        source_sha256,
        structure_snapshot_id,
        logical_table_id,
        revision
    );

CREATE TABLE IF NOT EXISTS source_asset_references (
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    storage_key TEXT NOT NULL
        REFERENCES stored_objects(storage_key) ON DELETE RESTRICT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    PRIMARY KEY (document_id, source_sha256, storage_key),
    FOREIGN KEY (document_id, project_id, source_sha256)
        REFERENCES sor_documents(id, project_id, source_sha256)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_source_asset_references_storage_key
    ON source_asset_references(storage_key);

CREATE TABLE IF NOT EXISTS source_asset_staging_references (
    job_id TEXT NOT NULL REFERENCES runtime_jobs(id) ON DELETE CASCADE,
    attempt_generation INTEGER NOT NULL CHECK(attempt_generation > 0),
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    storage_key TEXT NOT NULL
        REFERENCES stored_objects(storage_key) ON DELETE RESTRICT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    PRIMARY KEY (job_id, attempt_generation, storage_key),
    FOREIGN KEY (document_id, project_id, source_sha256)
        REFERENCES sor_documents(id, project_id, source_sha256)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_source_asset_staging_storage_key
    ON source_asset_staging_references(storage_key);

CREATE INDEX IF NOT EXISTS idx_source_asset_staging_document
    ON source_asset_staging_references(document_id, source_sha256);
-- Durable ownership for document-extraction result artifacts.
--
-- Managed objects remain in this inventory after their last reference is
-- released.  Object-store deletion and removal of this row are one fenced
-- application operation, so a transient object-store failure remains
-- discoverable and retryable.
CREATE TABLE IF NOT EXISTS extraction_result_artifact_managed_objects (
    storage_key TEXT PRIMARY KEY,
    artifact_sha256 TEXT NOT NULL CHECK(length(artifact_sha256) = 64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes > 0),
    media_type TEXT NOT NULL DEFAULT 'application/json',
    legacy_protected BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))
);

CREATE TABLE IF NOT EXISTS extraction_result_artifact_references (
    job_id TEXT PRIMARY KEY REFERENCES runtime_jobs(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    storage_key TEXT NOT NULL REFERENCES
        extraction_result_artifact_managed_objects(storage_key) ON DELETE RESTRICT,
    artifact_sha256 TEXT NOT NULL CHECK(length(artifact_sha256) = 64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes > 0),
    media_type TEXT NOT NULL DEFAULT 'application/json',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    FOREIGN KEY (document_id, project_id, source_sha256)
        REFERENCES sor_documents(id, project_id, source_sha256)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_extraction_result_artifact_storage_key
    ON extraction_result_artifact_references(storage_key);

CREATE TABLE IF NOT EXISTS extraction_result_artifact_staging_references (
    job_id TEXT NOT NULL REFERENCES runtime_jobs(id) ON DELETE CASCADE,
    attempt_generation INTEGER NOT NULL CHECK(attempt_generation > 0),
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    storage_key TEXT NOT NULL REFERENCES
        extraction_result_artifact_managed_objects(storage_key) ON DELETE RESTRICT,
    artifact_sha256 TEXT NOT NULL CHECK(length(artifact_sha256) = 64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes > 0),
    media_type TEXT NOT NULL DEFAULT 'application/json',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    PRIMARY KEY (job_id, attempt_generation),
    FOREIGN KEY (document_id, project_id, source_sha256)
        REFERENCES sor_documents(id, project_id, source_sha256)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_extraction_result_artifact_staging_key
    ON extraction_result_artifact_staging_references(storage_key);

-- A Structure-workspace CAS writes bytes before it can atomically replace the
-- job result.  This operation row is the durable owner for that interval.  A
-- recovery scan can determine success from runtime_jobs.result and either
-- finish the reference swap or release the new object.
CREATE TABLE IF NOT EXISTS extraction_result_artifact_cas_operations (
    operation_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES runtime_jobs(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    expected_storage_key TEXT NOT NULL,
    new_storage_key TEXT NOT NULL REFERENCES
        extraction_result_artifact_managed_objects(storage_key) ON DELETE RESTRICT,
    new_artifact_sha256 TEXT NOT NULL CHECK(length(new_artifact_sha256) = 64),
    new_size_bytes INTEGER NOT NULL CHECK(new_size_bytes > 0),
    media_type TEXT NOT NULL DEFAULT 'application/json',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    expires_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now', '+15 minutes')),
    FOREIGN KEY (document_id, project_id, source_sha256)
        REFERENCES sor_documents(id, project_id, source_sha256)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_extraction_result_artifact_cas_new_key
    ON extraction_result_artifact_cas_operations(new_storage_key);

CREATE INDEX IF NOT EXISTS idx_extraction_result_artifact_cas_expiry
    ON extraction_result_artifact_cas_operations(expires_at);

-- Job-generation scoped, read-only completed-page artifacts.
--
-- These rows are intentionally staging references, not formal SourceIR or
-- Structure publication. Readers must join the exact live runtime_jobs lease;
-- terminal, cancelled, expired, and retried generations are therefore hidden.
CREATE TABLE IF NOT EXISTS document_extraction_page_staging_references (
    job_id TEXT NOT NULL REFERENCES runtime_jobs(id) ON DELETE CASCADE,
    attempt_generation INTEGER NOT NULL CHECK(attempt_generation > 0),
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    processing_plan_sha256 TEXT NOT NULL
        CHECK(length(processing_plan_sha256) = 64),
    result_runtime_sha256 TEXT NOT NULL
        CHECK(length(result_runtime_sha256) = 64),
    adapter_id TEXT NOT NULL CHECK(length(adapter_id) > 0),
    adapter_version TEXT NOT NULL CHECK(length(adapter_version) > 0),
    page_number INTEGER NOT NULL CHECK(page_number > 0),
    total_pages INTEGER NOT NULL CHECK(total_pages >= page_number),
    completed_at_utc TEXT NOT NULL,
    storage_key TEXT NOT NULL
        REFERENCES source_asset_managed_objects(storage_key) ON DELETE RESTRICT,
    artifact_sha256 TEXT NOT NULL CHECK(length(artifact_sha256) = 64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes > 0),
    media_type TEXT NOT NULL DEFAULT 'application/json',
    confirmed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    PRIMARY KEY (job_id, attempt_generation, page_number),
    FOREIGN KEY (document_id, project_id, source_sha256)
        REFERENCES sor_documents(id, project_id, source_sha256)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_document_extraction_page_staging_document
    ON document_extraction_page_staging_references(
        project_id, document_id, source_sha256, job_id,
        attempt_generation, page_number
    );

CREATE INDEX IF NOT EXISTS idx_document_extraction_page_staging_storage_key
    ON document_extraction_page_staging_references(storage_key);

CREATE VIEW IF NOT EXISTS source_asset_reference_counts AS
SELECT
    managed.storage_key,
    managed.legacy_protected,
    (
        SELECT count(*) FROM source_asset_references AS committed
        WHERE committed.storage_key = managed.storage_key
    ) + (
        SELECT count(*) FROM source_capture_asset_references AS committed
        WHERE committed.storage_key = managed.storage_key
    ) AS committed_refcount,
    (
        SELECT count(*) FROM source_asset_staging_references AS staging
        WHERE staging.storage_key = managed.storage_key
    ) + (
        SELECT count(*) FROM source_capture_asset_staging_references AS staging
        WHERE staging.storage_key = managed.storage_key
    ) AS staging_refcount
FROM source_asset_managed_objects AS managed;

-- Durable, immutable Agent Structure proposals.
--
-- These rows are orchestration artifacts only. They never grant Apply authority;
-- Structure mutation still goes through the existing validator/CAS use case.
CREATE TABLE IF NOT EXISTS agent_structure_proposals (
    id TEXT PRIMARY KEY
        CHECK((length(id) = 57 AND substr(id, 1, 25) = 'agent-structure-proposal-' AND substr(id, 26) NOT GLOB '*[^0-9a-f]*')),
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    facts_sha256 TEXT NOT NULL CHECK(length(facts_sha256) = 64),
    proposal_revision INTEGER NOT NULL CHECK(proposal_revision > 0),
    supersedes_proposal_id TEXT REFERENCES agent_structure_proposals(id),
    structure_patch_proposal_id TEXT NOT NULL
        CHECK((length(structure_patch_proposal_id) = 51 AND substr(structure_patch_proposal_id, 1, 19) = 'structure-proposal-' AND substr(structure_patch_proposal_id, 20) NOT GLOB '*[^0-9a-f]*')),
    proposal_payload_sha256 TEXT NOT NULL CHECK(length(proposal_payload_sha256) = 64),
    proposal_payload TEXT NOT NULL
        CHECK(json_type(proposal_payload) = 'object'),
    runtime_receipt TEXT NOT NULL
        CHECK(json_type(runtime_receipt) = 'object'),
    runtime_thread_id TEXT NOT NULL DEFAULT ''
        CHECK(length(runtime_thread_id) <= 200),
    status TEXT NOT NULL
        CHECK(status IN ('READY', 'REJECTED', 'APPLIED', 'STALE', 'EXPIRED')),
    status_reason_code TEXT NOT NULL DEFAULT ''
        CHECK(length(status_reason_code) <= 120),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    applied_structure_revision_id TEXT NOT NULL DEFAULT ''
        CHECK(length(applied_structure_revision_id) <= 160),
    applied_structure_revision_number INTEGER NOT NULL DEFAULT 0
        CHECK(applied_structure_revision_number >= 0),
    applied_effective_snapshot_id TEXT NOT NULL DEFAULT ''
        CHECK(length(applied_effective_snapshot_id) <= 160),
    applied_command_id TEXT NOT NULL DEFAULT ''
        CHECK(length(applied_command_id) <= 200),
    applied_at TEXT,
    CHECK(expires_at > created_at),
    CHECK(
        (status = 'APPLIED'
            AND applied_structure_revision_id <> ''
            AND applied_structure_revision_number > 0
            AND applied_effective_snapshot_id <> ''
            AND applied_command_id <> ''
            AND applied_at IS NOT NULL)
        OR
        (status <> 'APPLIED'
            AND applied_structure_revision_id = ''
            AND applied_structure_revision_number = 0
            AND applied_effective_snapshot_id = ''
            AND applied_command_id = ''
            AND applied_at IS NULL)
    ),
    UNIQUE(sor_document_id, proposal_revision),
    UNIQUE(sor_document_id, structure_patch_proposal_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_structure_proposals_document_latest
    ON agent_structure_proposals(sor_document_id, proposal_revision DESC);

CREATE INDEX IF NOT EXISTS idx_agent_structure_proposals_status_expiry
    ON agent_structure_proposals(status, expires_at);

CREATE TABLE IF NOT EXISTS agent_structure_proposal_events (
    id INTEGER PRIMARY KEY,
    proposal_id TEXT NOT NULL
        REFERENCES agent_structure_proposals(id) ON DELETE CASCADE,
    command_id TEXT NOT NULL CHECK(length(command_id) BETWEEN 1 AND 200),
    event_type TEXT NOT NULL
        CHECK(event_type IN ('CREATED', 'REJECTED', 'APPLIED', 'STALE', 'EXPIRED')),
    from_status TEXT,
    to_status TEXT NOT NULL
        CHECK(to_status IN ('READY', 'REJECTED', 'APPLIED', 'STALE', 'EXPIRED')),
    event_payload_sha256 TEXT NOT NULL CHECK(length(event_payload_sha256) = 64),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    UNIQUE(proposal_id, command_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_structure_proposal_events_proposal
    ON agent_structure_proposal_events(proposal_id, id);

-- Cross-process, structured steering inbox for one active Agent Structure turn.
-- No free-form customer text is persisted; delivery has no business Apply authority.
CREATE TABLE IF NOT EXISTS agent_structure_steer_commands (
    id TEXT PRIMARY KEY
        CHECK((length(id) = 54 AND substr(id, 1, 22) = 'agent-structure-steer-' AND substr(id, 23) NOT GLOB '*[^0-9a-f]*')),
    job_id TEXT NOT NULL REFERENCES runtime_jobs(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    command_id TEXT NOT NULL CHECK(length(command_id) BETWEEN 1 AND 200),
    expected_job_generation INTEGER NOT NULL CHECK(expected_job_generation > 0),
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    expected_revision_number INTEGER NOT NULL CHECK(expected_revision_number >= 0),
    expected_effective_snapshot_id TEXT NOT NULL,
    intent TEXT NOT NULL CHECK(intent IN (
        'REVIEW_PARENTAGE', 'REVIEW_ORDER', 'REVIEW_BOUNDARY', 'REVIEW_RELATIONS'
    )),
    focus_structure_node_ids TEXT NOT NULL
        CHECK(json_type(focus_structure_node_ids) = 'array'),
    suggested_operations TEXT NOT NULL
        CHECK(json_type(suggested_operations) = 'array'),
    suggested_operations_authority TEXT NOT NULL
        CHECK(suggested_operations_authority IN (
            'NONE', 'USER_REQUESTED', 'DETERMINISTIC_FINDING'
        )),
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
    status TEXT NOT NULL
        CHECK(status IN ('PENDING', 'DELIVERING', 'DELIVERED', 'REJECTED')),
    status_reason_code TEXT NOT NULL DEFAULT ''
        CHECK(length(status_reason_code) <= 120),
    runtime_thread_id TEXT NOT NULL DEFAULT '' CHECK(length(runtime_thread_id) <= 200),
    runtime_turn_id TEXT NOT NULL DEFAULT '' CHECK(length(runtime_turn_id) <= 200),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(job_id, command_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_structure_steers_job_pending
    ON agent_structure_steer_commands(job_id, expected_job_generation, status, created_at);

-- Immutable Agent-owned table parent/materialization lineage.  The output
-- projection revision and this artifact are committed in one transaction.
CREATE TABLE IF NOT EXISTS agent_table_materializations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    effective_structure_snapshot_id TEXT NOT NULL,
    materializer_logical_table_id TEXT NOT NULL,
    boundary_artifact_id TEXT NOT NULL,
    boundary_artifact_sha256 TEXT NOT NULL
        CHECK(length(boundary_artifact_sha256) = 64),
    agent_logical_table_id TEXT NOT NULL,
    logical_table_scope_sha256 TEXT NOT NULL
        CHECK(length(logical_table_scope_sha256) = 64),
    d1_table_map_artifact_id TEXT NOT NULL,
    d1_table_map_artifact_sha256 TEXT NOT NULL
        CHECK(length(d1_table_map_artifact_sha256) = 64),
    logical_table_scope_payload TEXT NOT NULL,
    materialization_sha256 TEXT NOT NULL
        CHECK(length(materialization_sha256) = 64),
    base_projection_id TEXT NOT NULL,
    base_projection_revision INTEGER NOT NULL
        CHECK(base_projection_revision >= 0),
    base_projection_sha256 TEXT NOT NULL
        CHECK(length(base_projection_sha256) = 64),
    output_projection_id TEXT NOT NULL,
    output_projection_revision INTEGER NOT NULL
        CHECK(output_projection_revision > base_projection_revision),
    output_projection_sha256 TEXT NOT NULL
        CHECK(length(output_projection_sha256) = 64),
    table_projection_revision_id TEXT NOT NULL
        REFERENCES table_projection_revisions(id) ON DELETE CASCADE,
    table_projection_head_revision INTEGER NOT NULL
        CHECK(table_projection_head_revision > 0),
    materialization_payload TEXT NOT NULL,
    evidence_bindings TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (
        sor_document_id,
        source_sha256,
        effective_structure_snapshot_id,
        materializer_logical_table_id,
        materialization_sha256
    ),
    UNIQUE (table_projection_revision_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_table_materializations_scope
    ON agent_table_materializations (
        sor_document_id,
        source_sha256,
        effective_structure_snapshot_id,
        materializer_logical_table_id,
        table_projection_head_revision DESC
    );

CREATE TABLE IF NOT EXISTS agent_table_materialization_commands (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    effective_structure_snapshot_id TEXT NOT NULL,
    materializer_logical_table_id TEXT NOT NULL,
    command_id TEXT NOT NULL,
    materialization_id TEXT NOT NULL
        REFERENCES agent_table_materializations(id) ON DELETE CASCADE,
    command_payload_sha256 TEXT NOT NULL
        CHECK(length(command_payload_sha256) = 64),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    PRIMARY KEY (
        project_id,
        sor_document_id,
        source_sha256,
        effective_structure_snapshot_id,
        materializer_logical_table_id,
        command_id
    )
);

-- Durable structure-loop attempts and public Agent Activity.
-- Source content remains in canonical evidence/artifacts; these tables store
-- immutable request/receipt envelopes and content-safe public events only.
CREATE TABLE IF NOT EXISTS agent_structure_handoff_attempts (
    attempt_id TEXT PRIMARY KEY
        CHECK((length(attempt_id) = 65 AND substr(attempt_id, 1, 33) = 'native-structure-handoff-attempt-' AND substr(attempt_id, 34) NOT GLOB '*[^0-9a-f]*')),
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    artifact_id TEXT NOT NULL CHECK(length(artifact_id) BETWEEN 1 AND 200),
    handoff_id TEXT NOT NULL CHECK(length(handoff_id) BETWEEN 1 AND 200),
    command_id TEXT NOT NULL CHECK(length(command_id) BETWEEN 1 AND 200),
    attempt_ordinal INTEGER NOT NULL CHECK(attempt_ordinal BETWEEN 1 AND 64),
    previous_attempt_receipt_sha256 TEXT
        CHECK(previous_attempt_receipt_sha256 IS NULL OR length(previous_attempt_receipt_sha256) = 64),
    status TEXT NOT NULL
        CHECK(status IN ('VERIFIED', 'VERIFICATION_REQUIRED', 'REVISION_REQUIRED')),
    request_sha256 TEXT NOT NULL CHECK(length(request_sha256) = 64),
    receipt_sha256 TEXT NOT NULL CHECK(length(receipt_sha256) = 64),
    request_payload TEXT NOT NULL CHECK(json_type(request_payload) = 'object'),
    receipt_payload TEXT NOT NULL CHECK(json_type(receipt_payload) = 'object'),
    created_at TEXT NOT NULL,
    UNIQUE(project_id, sor_document_id, source_sha256, artifact_id, handoff_id, command_id),
    UNIQUE(project_id, sor_document_id, source_sha256, artifact_id, handoff_id, attempt_ordinal),
    UNIQUE(receipt_sha256)
);

CREATE INDEX IF NOT EXISTS idx_agent_structure_handoff_attempts_stream
    ON agent_structure_handoff_attempts (
        project_id,
        sor_document_id,
        source_sha256,
        artifact_id,
        handoff_id,
        attempt_ordinal
    );

CREATE TABLE IF NOT EXISTS agent_structure_activity_events (
    event_id TEXT PRIMARY KEY
        CHECK((length(event_id) = 47 AND substr(event_id, 1, 15) = 'agent-activity-' AND substr(event_id, 16) NOT GLOB '*[^0-9a-f]*')),
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    artifact_id TEXT NOT NULL CHECK(length(artifact_id) BETWEEN 1 AND 200),
    handoff_id TEXT NOT NULL CHECK(length(handoff_id) BETWEEN 1 AND 200),
    run_id TEXT NOT NULL CHECK((length(run_id) = 42 AND substr(run_id, 1, 10) = 'agent-run-' AND substr(run_id, 11) NOT GLOB '*[^0-9a-f]*')),
    sequence INTEGER NOT NULL CHECK(sequence > 0),
    command_id TEXT NOT NULL CHECK(length(command_id) BETWEEN 1 AND 200),
    command_payload_sha256 TEXT NOT NULL CHECK(length(command_payload_sha256) = 64),
    event_payload_sha256 TEXT NOT NULL CHECK(length(event_payload_sha256) = 64),
    event_payload TEXT NOT NULL CHECK(json_type(event_payload) = 'object'),
    occurred_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    UNIQUE(project_id, sor_document_id, source_sha256, artifact_id, handoff_id, sequence),
    UNIQUE(project_id, sor_document_id, source_sha256, artifact_id, handoff_id, command_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_structure_activity_events_stream
    ON agent_structure_activity_events (
        project_id,
        sor_document_id,
        source_sha256,
        artifact_id,
        handoff_id,
        sequence
    );

-- Immutable Host-verified D2 navigation-tree revisions.
-- Full customer-bearing projections live in the private object store; PostgreSQL
-- keeps only immutable identities/object receipts and the current CAS head.
CREATE TABLE IF NOT EXISTS agent_structure_working_revisions (
    revision_id TEXT PRIMARY KEY
        CHECK((length(revision_id) = 66 AND substr(revision_id, 1, 34) = 'native-structure-working-revision-' AND substr(revision_id, 35) NOT GLOB '*[^0-9a-f]*')),
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL CHECK((length(run_id) = 42 AND substr(run_id, 1, 10) = 'agent-run-' AND substr(run_id, 11) NOT GLOB '*[^0-9a-f]*')),
    handoff_id TEXT CHECK(handoff_id IS NULL OR length(handoff_id) BETWEEN 1 AND 200),
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    base_artifact_id TEXT NOT NULL CHECK(length(base_artifact_id) BETWEEN 1 AND 200),
    base_projection_sha256 TEXT NOT NULL CHECK(length(base_projection_sha256) = 64),
    evidence_artifact_id TEXT NOT NULL CHECK(length(evidence_artifact_id) BETWEEN 1 AND 200),
    revision INTEGER NOT NULL CHECK(revision BETWEEN 1 AND 100000),
    previous_revision_sha256 TEXT
        CHECK(previous_revision_sha256 IS NULL OR length(previous_revision_sha256) = 64),
    revision_sha256 TEXT NOT NULL CHECK(length(revision_sha256) = 64),
    validator_kind TEXT NOT NULL
        CHECK(validator_kind IN ('ACCEPTED_REFERENCE_REPLAY', 'D2_HOST_COMPILER')),
    validator_receipt_sha256 TEXT NOT NULL CHECK(length(validator_receipt_sha256) = 64),
    d2_compiler_receipt_sha256 TEXT
        CHECK(d2_compiler_receipt_sha256 IS NULL OR (length(d2_compiler_receipt_sha256) = 64 AND substr(d2_compiler_receipt_sha256, 1) NOT GLOB '*[^0-9a-f]*')),
    validation_status TEXT NOT NULL CHECK(validation_status = 'PASS'),
    state TEXT NOT NULL CHECK(state IN ('WORKING', 'ACCEPTED')),
    quality_claim TEXT NOT NULL
        CHECK(quality_claim IN ('TRANSPORT_REPLAY_ONLY', 'D2_HOST_VERIFIED')),
    object_key TEXT NOT NULL CHECK(length(object_key) BETWEEN 1 AND 1000),
    object_sha256 TEXT NOT NULL CHECK(length(object_sha256) = 64),
    object_size INTEGER NOT NULL CHECK(object_size > 0),
    media_type TEXT NOT NULL
        CHECK(media_type = 'application/vnd.reqpilotx.native-structure-working-revision+json'),
    created_at TEXT NOT NULL,
    UNIQUE(project_id, sor_document_id, run_id, revision),
    UNIQUE(project_id, sor_document_id, revision_sha256),
    UNIQUE(object_key)
);

CREATE INDEX IF NOT EXISTS idx_agent_structure_working_revisions_lineage
    ON agent_structure_working_revisions (
        project_id,
        sor_document_id,
        source_sha256,
        base_artifact_id,
        base_projection_sha256,
        run_id,
        revision
    );

CREATE TABLE IF NOT EXISTS agent_structure_working_revision_heads (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    base_artifact_id TEXT NOT NULL CHECK(length(base_artifact_id) BETWEEN 1 AND 200),
    base_projection_sha256 TEXT NOT NULL CHECK(length(base_projection_sha256) = 64),
    revision_id TEXT NOT NULL
        REFERENCES agent_structure_working_revisions(revision_id) ON DELETE CASCADE,
    run_id TEXT NOT NULL CHECK((length(run_id) = 42 AND substr(run_id, 1, 10) = 'agent-run-' AND substr(run_id, 11) NOT GLOB '*[^0-9a-f]*')),
    revision INTEGER NOT NULL CHECK(revision BETWEEN 1 AND 100000),
    revision_sha256 TEXT NOT NULL CHECK(length(revision_sha256) = 64),
    state TEXT NOT NULL CHECK(state IN ('WORKING', 'ACCEPTED')),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (
        project_id,
        sor_document_id,
        source_sha256,
        base_artifact_id,
        base_projection_sha256
    )
);

CREATE INDEX IF NOT EXISTS idx_agent_structure_working_revision_heads_current
    ON agent_structure_working_revision_heads (
        project_id,
        sor_document_id,
        source_sha256,
        updated_at DESC
    );

-- User-entered working opinions, separate from AI/classification and source heads.
CREATE TABLE IF NOT EXISTS source_item_manual_decision_versions (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision > 0),
    artifact_sha256 TEXT NOT NULL CHECK(length(artifact_sha256) = 64),
    artifact_json TEXT NOT NULL,
    command_id TEXT NOT NULL,
    request_sha256 TEXT NOT NULL CHECK(length(request_sha256) = 64),
    operation TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(project_id, sor_document_id, revision),
    UNIQUE(project_id, sor_document_id, command_id)
);
CREATE INDEX IF NOT EXISTS idx_source_item_manual_decisions_current
    ON source_item_manual_decision_versions(project_id, sor_document_id, revision DESC);

-- Immutable native delivery snapshots. Never use native baseline IDs as legacy set IDs.
CREATE TABLE IF NOT EXISTS source_item_delivery_versions (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sor_document_id TEXT NOT NULL REFERENCES sor_documents(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision > 0),
    command_id TEXT NOT NULL,
    request_sha256 TEXT NOT NULL CHECK(length(request_sha256) = 64),
    artifact_json TEXT NOT NULL,
    artifact_sha256 TEXT NOT NULL CHECK(length(artifact_sha256) = 64),
    created_at TEXT NOT NULL,
    PRIMARY KEY(project_id, sor_document_id, revision),
    UNIQUE(project_id, sor_document_id, command_id)
);
