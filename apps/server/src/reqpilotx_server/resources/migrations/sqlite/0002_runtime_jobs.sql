CREATE TABLE runtime_jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    aggregate_type TEXT NOT NULL,
    aggregate_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_type(payload) = 'object'),
    payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN ('PENDING', 'RUNNING', 'CANCEL_REQUESTED', 'SUCCEEDED', 'FAILED', 'CANCELLED')
    ),
    priority INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 20),
    generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0),
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1)),
    available_at TEXT NOT NULL,
    lease_owner TEXT NOT NULL DEFAULT '',
    lease_expires_at TEXT,
    progress TEXT NOT NULL DEFAULT '{}' CHECK (json_type(progress) = 'object'),
    result TEXT CHECK (result IS NULL OR json_type(result) = 'object'),
    error_code TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (kind, idempotency_key)
);

CREATE INDEX idx_runtime_jobs_claim ON runtime_jobs(status, available_at, priority DESC, created_at);
CREATE INDEX idx_runtime_jobs_aggregate ON runtime_jobs(aggregate_type, aggregate_id, created_at DESC);
CREATE INDEX idx_runtime_jobs_lease ON runtime_jobs(lease_expires_at)
    WHERE status IN ('RUNNING', 'CANCEL_REQUESTED');
CREATE UNIQUE INDEX idx_runtime_jobs_one_active_aggregate ON runtime_jobs(kind, aggregate_type, aggregate_id)
    WHERE status IN ('PENDING', 'RUNNING', 'CANCEL_REQUESTED');

CREATE TABLE runtime_worker_fleet (
    worker_id TEXT PRIMARY KEY,
    slot TEXT NOT NULL CHECK (length(slot) BETWEEN 1 AND 64),
    claim_profile TEXT NOT NULL CHECK (length(claim_profile) BETWEEN 1 AND 64),
    accepted_kinds TEXT NOT NULL CHECK (json_type(accepted_kinds) = 'array'),
    connection_revision INTEGER NOT NULL CHECK (connection_revision >= 0),
    source_revision TEXT NOT NULL CHECK (length(source_revision) BETWEEN 1 AND 128),
    runtime_instance_id TEXT NOT NULL CHECK (length(runtime_instance_id) BETWEEN 1 AND 128),
    state TEXT NOT NULL CHECK (state IN ('IDLE', 'ACTIVE', 'DRAINING')),
    registered_at TEXT NOT NULL,
    last_heartbeat_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_runtime_worker_fleet_heartbeat ON runtime_worker_fleet(last_heartbeat_at DESC);
