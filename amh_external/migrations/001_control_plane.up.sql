PRAGMA foreign_keys = ON;

CREATE TABLE schema_meta (
    version INTEGER PRIMARY KEY,
    applied_ms INTEGER NOT NULL
);

CREATE TABLE control_meta (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    config_generation INTEGER NOT NULL,
    config_sha256 TEXT NOT NULL
);

CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    config_generation INTEGER NOT NULL,
    enabled INTEGER NOT NULL,
    due_generation INTEGER NOT NULL DEFAULT 1,
    next_due_ms INTEGER,
    lease_generation INTEGER NOT NULL DEFAULT 0,
    open_request_id TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_state TEXT NOT NULL DEFAULT 'never',
    last_error_class TEXT
);

CREATE TABLE job_attempts (
    attempt_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    request_id TEXT NOT NULL,
    config_generation INTEGER NOT NULL,
    result_schema TEXT NOT NULL,
    fence_generation INTEGER NOT NULL,
    started_ms INTEGER NOT NULL,
    deadline_ms INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('running', 'succeeded', 'failed', 'unknown')),
    finished_ms INTEGER,
    exit_code INTEGER,
    stdout_sha256 TEXT,
    stderr_sha256 TEXT,
    result_sha256 TEXT,
    error_class TEXT
);

CREATE UNIQUE INDEX one_running_attempt_per_job
ON job_attempts(job_id) WHERE state = 'running';
CREATE INDEX job_attempt_request ON job_attempts(job_id, request_id);

CREATE TABLE job_receipts (
    request_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    outcome TEXT NOT NULL,
    result_sha256 TEXT NOT NULL,
    observed_ms INTEGER NOT NULL
);

CREATE TABLE residents (
    agent_id TEXT PRIMARY KEY,
    config_generation INTEGER NOT NULL,
    enabled INTEGER NOT NULL,
    presence TEXT NOT NULL,
    role TEXT NOT NULL,
    owner TEXT NOT NULL,
    desired_generation INTEGER NOT NULL DEFAULT 1,
    observed_generation INTEGER,
    observed_binding_sha256 TEXT,
    observed_state TEXT NOT NULL DEFAULT 'absent',
    retry_count INTEGER NOT NULL DEFAULT 0,
    next_reconcile_ms INTEGER,
    active_request_id TEXT,
    last_error_class TEXT
);

CREATE TABLE resident_attempts (
    attempt_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES residents(agent_id) ON DELETE CASCADE,
    request_id TEXT NOT NULL,
    desired_generation INTEGER NOT NULL,
    started_ms INTEGER NOT NULL,
    deadline_ms INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('running', 'succeeded', 'failed', 'unknown')),
    finished_ms INTEGER,
    result_sha256 TEXT,
    error_class TEXT
);

CREATE UNIQUE INDEX one_running_attempt_per_resident
ON resident_attempts(agent_id) WHERE state = 'running';

CREATE TABLE human_mail_routes (
    source_id TEXT PRIMARY KEY,
    config_generation INTEGER NOT NULL,
    selected_agent TEXT NOT NULL,
    reason TEXT NOT NULL,
    committed_ms INTEGER NOT NULL,
    delivery_receipt TEXT
);
