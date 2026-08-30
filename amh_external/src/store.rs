use std::{fs, os::unix::fs::PermissionsExt, path::Path, time::Duration};

use anyhow::{Context, Result, bail, ensure};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde::Serialize;

use crate::{
    config::{Config, JobConfig, Presence, ResidentConfig},
    protocol::{JobReceipt, ReceiptOutcome, ResidentReceipt},
    sha256_hex,
};

const UP: &str = include_str!("../migrations/001_control_plane.up.sql");
const DOWN: &str = include_str!("../migrations/001_control_plane.down.sql");

pub struct Store {
    connection: Connection,
}

#[derive(Debug, Serialize)]
pub struct JobStatus {
    pub id: String,
    pub enabled: bool,
    pub due_generation: i64,
    pub next_due_ms: Option<i64>,
    pub lease_generation: i64,
    pub open_request_id: Option<String>,
    pub retry_count: u32,
    pub last_state: String,
    pub last_error_class: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct ResidentStatus {
    pub agent_id: String,
    pub desired_generation: i64,
    pub observed_generation: Option<i64>,
    pub observed_binding_sha256: Option<String>,
    pub observed_state: String,
    pub retry_count: u32,
    pub next_reconcile_ms: Option<i64>,
    pub active_request_id: Option<String>,
    pub last_error_class: Option<String>,
}

#[derive(Debug)]
pub enum Claim {
    Started(Attempt),
    NotDue,
    Busy,
    Unknown,
    AlreadySucceeded,
    RetryExhausted,
    DependenciesPending,
}

#[derive(Debug)]
pub struct Attempt {
    pub attempt_id: String,
    pub request_id: String,
    pub config_generation: u64,
    pub result_schema: String,
    pub fence_generation: i64,
    pub deadline_ms: i64,
}

#[derive(Debug)]
pub struct StaleAttempt {
    pub job_id: String,
    pub attempt_id: String,
    pub request_id: String,
    pub config_generation: u64,
    pub result_schema: String,
    pub fence_generation: i64,
    pub deadline_ms: i64,
}

#[derive(Debug)]
pub enum ResidentClaim {
    Started(ResidentAttempt),
    NotDue,
    Busy,
    Unknown,
    RetryExhausted,
}

#[derive(Debug)]
pub struct ResidentAttempt {
    pub attempt_id: String,
    pub request_id: String,
    pub desired_generation: i64,
    pub deadline_ms: i64,
}

#[derive(Debug)]
pub struct StaleResidentAttempt {
    pub agent_id: String,
    pub attempt_id: String,
    pub request_id: String,
    pub desired_generation: i64,
    pub deadline_ms: i64,
}

#[derive(Debug, Serialize)]
pub struct Route {
    pub source_id: String,
    pub config_generation: i64,
    pub selected_agent: String,
    pub reason: String,
    pub committed_ms: i64,
    pub delivery_receipt: Option<String>,
}

impl Store {
    pub fn open(path: &Path) -> Result<Self> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)
                .with_context(|| format!("create state directory {}", parent.display()))?;
            fs::set_permissions(parent, fs::Permissions::from_mode(0o700))?;
        }
        let connection = Connection::open(path)
            .with_context(|| format!("open state database {}", path.display()))?;
        fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
        connection.busy_timeout(Duration::from_secs(5))?;
        connection.pragma_update(None, "foreign_keys", true)?;
        Ok(Self { connection })
    }

    pub fn migrate_up(&mut self, now_ms: i64) -> Result<()> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        match schema_version_in(&transaction)? {
            0 => {}
            1 => {
                transaction.commit()?;
                return Ok(());
            }
            version => bail!("unsupported database schema version {version}"),
        }
        transaction.execute_batch(UP)?;
        transaction.execute(
            "INSERT OR IGNORE INTO schema_meta(version, applied_ms) VALUES (1, ?1)",
            [now_ms],
        )?;
        transaction.commit()?;
        Ok(())
    }

    pub fn migrate_down(&mut self) -> Result<()> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        transaction.execute_batch(DOWN)?;
        transaction.commit()?;
        Ok(())
    }

    pub fn schema_version(&self) -> Result<u32> {
        schema_version_in(&self.connection)
    }

    pub fn sync_config(&mut self, config: &Config, now_ms: i64) -> Result<()> {
        ensure!(
            self.schema_version()? == 1,
            "database schema is not migrated to version 1"
        );
        let config_sha256 = config_sha256(config)?;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let current: Option<(u64, String)> = transaction
            .query_row(
                "SELECT config_generation, config_sha256 FROM control_meta WHERE singleton=1",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        if let Some((generation, digest)) = &current {
            ensure!(
                config.generation >= *generation,
                "stale config generation {}; durable generation is {generation}",
                config.generation
            );
            if config.generation == *generation {
                ensure!(
                    config_sha256 == *digest,
                    "config generation {} has different semantic bytes",
                    config.generation
                );
            }
        }
        transaction.execute(
            "INSERT INTO control_meta(singleton, config_generation, config_sha256)
             VALUES (1, ?1, ?2) ON CONFLICT(singleton) DO UPDATE SET
                config_generation=excluded.config_generation,
                config_sha256=excluded.config_sha256",
            params![config.generation, config_sha256],
        )?;
        let resident_removal = {
            let mut statement = transaction.prepare(
                "SELECT r.agent_id, r.enabled=0 AND r.observed_state='absent'
                    AND r.observed_generation=r.desired_generation
                    AND NOT EXISTS(SELECT 1 FROM resident_attempts a
                        WHERE a.agent_id=r.agent_id AND a.state IN ('running', 'unknown'))
                 FROM residents r",
            )?;
            let rows = statement.query_map([], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, bool>(1)?))
            })?;
            rows.collect::<rusqlite::Result<Vec<_>>>()?
        };
        for (agent_id, removal_safe) in resident_removal {
            if !config
                .residents
                .iter()
                .any(|resident| resident.id == agent_id)
            {
                ensure!(
                    removal_safe,
                    "resident `{agent_id}` cannot be removed before its disabled desired state is durably observed absent"
                );
            }
        }
        transaction.execute("UPDATE jobs SET enabled=0", [])?;
        transaction.execute("UPDATE residents SET enabled=0", [])?;
        for job in &config.jobs {
            transaction.execute(
                "INSERT INTO jobs(id, config_generation, enabled, next_due_ms)
                 VALUES (?1, ?2, ?3, ?4)
                 ON CONFLICT(id) DO UPDATE SET config_generation=excluded.config_generation,
                    enabled=excluded.enabled,
                    retry_count=CASE WHEN config_generation != excluded.config_generation
                        THEN 0 ELSE retry_count END,
                    last_state=CASE WHEN config_generation != excluded.config_generation
                        AND last_state != 'unknown' THEN 'pending' ELSE last_state END,
                    next_due_ms=CASE WHEN config_generation != excluded.config_generation
                        AND last_state != 'unknown' THEN excluded.next_due_ms ELSE next_due_ms END",
                params![job.id, config.generation, job.enabled, now_ms],
            )?;
        }
        for resident in &config.residents {
            let changed: Option<(i64, String, String, String)> = transaction
                .query_row(
                    "SELECT config_generation, presence, role, owner FROM residents WHERE agent_id=?1",
                    [&resident.id],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
                )
                .optional()?;
            let desired_delta = i64::from(changed.as_ref().is_some_and(|old| {
                old.0 != i64::try_from(config.generation).unwrap_or(i64::MAX)
                    || old.1 != resident.presence.as_str()
                    || old.2 != resident.role
                    || old.3 != resident.owner
            }));
            transaction.execute(
                "INSERT INTO residents(agent_id, config_generation, enabled, presence, role, owner,
                    next_reconcile_ms)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
                 ON CONFLICT(agent_id) DO UPDATE SET config_generation=excluded.config_generation,
                    enabled=excluded.enabled, presence=excluded.presence, role=excluded.role,
                    owner=excluded.owner, desired_generation=desired_generation + ?8,
                    observed_state=CASE WHEN ?8=1 AND observed_state != 'unknown'
                        THEN 'pending' ELSE observed_state END,
                    retry_count=CASE WHEN ?8=1 THEN 0 ELSE retry_count END,
                    next_reconcile_ms=CASE WHEN ?8=1 THEN excluded.next_reconcile_ms
                        ELSE next_reconcile_ms END",
                params![
                    resident.id,
                    config.generation,
                    resident.enabled,
                    resident.presence.as_str(),
                    resident.role,
                    resident.owner,
                    now_ms,
                    desired_delta
                ],
            )?;
        }
        transaction.commit()?;
        Ok(())
    }

    pub fn jobs(&self) -> Result<Vec<JobStatus>> {
        let mut statement = self.connection.prepare(
            "SELECT id, enabled, due_generation, next_due_ms, lease_generation, open_request_id,
                retry_count, last_state, last_error_class FROM jobs ORDER BY id",
        )?;
        let rows = statement.query_map([], job_status_from_row)?;
        rows.collect::<rusqlite::Result<Vec<_>>>()
            .context("list jobs")
    }

    pub fn job(&self, id: &str) -> Result<JobStatus> {
        self.connection
            .query_row(
                "SELECT id, enabled, due_generation, next_due_ms, lease_generation, open_request_id,
                    retry_count, last_state, last_error_class FROM jobs WHERE id=?1",
                [id],
                job_status_from_row,
            )
            .with_context(|| format!("job `{id}` has not been synchronized"))
    }

    pub fn due_jobs(&self, now_ms: i64) -> Result<Vec<(String, i64)>> {
        let mut statement = self.connection.prepare(
            "SELECT id, due_generation FROM jobs
             WHERE enabled=1 AND next_due_ms IS NOT NULL AND next_due_ms<=?1
             ORDER BY next_due_ms, id",
        )?;
        let rows = statement.query_map([now_ms], |row| Ok((row.get(0)?, row.get(1)?)))?;
        rows.collect::<rusqlite::Result<Vec<_>>>()
            .context("list due jobs")
    }

    pub fn stale_job_attempts(&self, job_id: &str, now_ms: i64) -> Result<Vec<StaleAttempt>> {
        let mut statement = self.connection.prepare(
            "SELECT job_id, attempt_id, request_id, config_generation, result_schema, fence_generation,
                deadline_ms
             FROM job_attempts
             WHERE job_id=?1 AND state='running' AND deadline_ms<?2",
        )?;
        let rows = statement.query_map(params![job_id, now_ms], |row| {
            Ok(StaleAttempt {
                job_id: row.get(0)?,
                attempt_id: row.get(1)?,
                request_id: row.get(2)?,
                config_generation: row.get(3)?,
                result_schema: row.get(4)?,
                fence_generation: row.get(5)?,
                deadline_ms: row.get(6)?,
            })
        })?;
        rows.collect::<rusqlite::Result<Vec<_>>>()
            .context("list stale job attempts")
    }

    pub fn all_stale_job_attempts(&self, now_ms: i64) -> Result<Vec<StaleAttempt>> {
        let mut statement = self.connection.prepare(
            "SELECT job_id, attempt_id, request_id, config_generation, result_schema,
                fence_generation, deadline_ms
             FROM job_attempts WHERE state='running' AND deadline_ms<?1
             ORDER BY job_id, started_ms",
        )?;
        let rows = statement.query_map([now_ms], |row| {
            Ok(StaleAttempt {
                job_id: row.get(0)?,
                attempt_id: row.get(1)?,
                request_id: row.get(2)?,
                config_generation: row.get(3)?,
                result_schema: row.get(4)?,
                fence_generation: row.get(5)?,
                deadline_ms: row.get(6)?,
            })
        })?;
        rows.collect::<rusqlite::Result<Vec<_>>>()
            .context("list all stale job attempts")
    }

    // 🧑 “Make them have parity”
    #[allow(clippy::too_many_arguments)]
    pub fn claim_job(
        &mut self,
        config: &Config,
        job: &JobConfig,
        expected_due_generation: i64,
        request_id: &str,
        attempt_id: &str,
        now_ms: i64,
        deadline_ms: i64,
    ) -> Result<Claim> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        assert_config(&transaction, config)?;
        let status: (bool, i64, Option<i64>, i64, String, u32) = transaction.query_row(
            "SELECT enabled, due_generation, next_due_ms, lease_generation, last_state, retry_count
             FROM jobs WHERE id=?1",
            [&job.id],
            |row| {
                Ok((
                    row.get(0)?,
                    row.get(1)?,
                    row.get(2)?,
                    row.get(3)?,
                    row.get(4)?,
                    row.get(5)?,
                ))
            },
        )?;
        ensure!(status.0, "job `{}` is disabled", job.id);
        if status.1 != expected_due_generation {
            return Ok(Claim::NotDue);
        }
        let running: bool = transaction.query_row(
            "SELECT EXISTS(SELECT 1 FROM job_attempts WHERE job_id=?1 AND state='running')",
            [&job.id],
            |row| row.get(0),
        )?;
        if running {
            return Ok(Claim::Busy);
        }
        let previous: Option<String> = transaction
            .query_row(
                "SELECT state FROM job_attempts WHERE job_id=?1 AND request_id=?2
                 ORDER BY started_ms DESC LIMIT 1",
                params![job.id, request_id],
                |row| row.get(0),
            )
            .optional()?;
        if previous.as_deref() == Some("unknown") || status.4 == "unknown" {
            return Ok(Claim::Unknown);
        }
        if status.2.is_none_or(|next_due_ms| next_due_ms > now_ms) {
            return Ok(Claim::NotDue);
        }
        for dependency in &job.dependencies {
            let state: String = transaction.query_row(
                "SELECT last_state FROM jobs WHERE id=?1",
                [dependency],
                |row| row.get(0),
            )?;
            if state != "succeeded" {
                return Ok(Claim::DependenciesPending);
            }
        }
        if previous.as_deref() == Some("succeeded") {
            return Ok(Claim::AlreadySucceeded);
        }
        if status.5 >= job.retry.max_attempts {
            return Ok(Claim::RetryExhausted);
        }
        let fence_generation = status.3 + 1;
        transaction.execute(
            "INSERT INTO job_attempts(attempt_id, job_id, request_id, config_generation,
                result_schema, fence_generation, started_ms, deadline_ms, state)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, 'running')",
            params![
                attempt_id,
                job.id,
                request_id,
                config.generation,
                job.result_schema,
                fence_generation,
                now_ms,
                deadline_ms
            ],
        )?;
        transaction.execute(
            "UPDATE jobs SET lease_generation=?2, open_request_id=?3, last_state='running',
                last_error_class=NULL WHERE id=?1",
            params![job.id, fence_generation, request_id],
        )?;
        transaction.commit()?;
        Ok(Claim::Started(Attempt {
            attempt_id: attempt_id.to_owned(),
            request_id: request_id.to_owned(),
            config_generation: config.generation,
            result_schema: job.result_schema.clone(),
            fence_generation,
            deadline_ms,
        }))
    }

    #[allow(clippy::too_many_arguments)]
    pub fn finish_job(
        &mut self,
        job: &JobConfig,
        attempt: &Attempt,
        outcome: ReceiptOutcome,
        receipt: &JobReceipt,
        now_ms: i64,
        exit_code: Option<i32>,
        stdout_sha256: &str,
        stderr_sha256: &str,
    ) -> Result<()> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        ensure_fence(
            &transaction,
            &job.id,
            &attempt.attempt_id,
            attempt.fence_generation,
        )?;
        let durable_config_generation: u64 = transaction.query_row(
            "SELECT config_generation FROM jobs WHERE id=?1",
            [&job.id],
            |row| row.get(0),
        )?;
        let is_current = durable_config_generation == attempt.config_generation;
        transaction.execute(
            "INSERT INTO job_receipts(request_id, attempt_id, job_id, schema_version, outcome,
                result_sha256, observed_ms) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
             ON CONFLICT(request_id) DO UPDATE SET attempt_id=excluded.attempt_id,
                schema_version=excluded.schema_version, outcome=excluded.outcome,
                result_sha256=excluded.result_sha256, observed_ms=excluded.observed_ms",
            params![
                attempt.request_id,
                attempt.attempt_id,
                job.id,
                receipt.schema,
                outcome.as_str(),
                receipt.result_sha256,
                now_ms
            ],
        )?;
        transaction.execute(
            "UPDATE job_attempts SET state=?2, finished_ms=?3, exit_code=?4, stdout_sha256=?5,
                stderr_sha256=?6, result_sha256=?7 WHERE attempt_id=?1",
            params![
                attempt.attempt_id,
                outcome.as_str(),
                now_ms,
                exit_code,
                stdout_sha256,
                stderr_sha256,
                receipt.result_sha256
            ],
        )?;
        if !is_current {
            transaction.execute(
                "UPDATE jobs SET next_due_ms=?2, open_request_id=NULL, retry_count=0,
                    last_state='pending', last_error_class=NULL WHERE id=?1",
                params![job.id, now_ms],
            )?;
        } else {
            match outcome {
                ReceiptOutcome::Succeeded => {
                    let next_due = now_ms.saturating_add(seconds_ms(job.every_seconds));
                    transaction.execute(
                        "UPDATE jobs SET due_generation=due_generation+1, next_due_ms=?2,
                        open_request_id=NULL, retry_count=0, last_state='succeeded',
                        last_error_class=NULL WHERE id=?1",
                        params![job.id, next_due],
                    )?;
                }
                ReceiptOutcome::Failed => {
                    let retry_count: u32 = transaction.query_row(
                        "SELECT retry_count + 1 FROM jobs WHERE id=?1",
                        [&job.id],
                        |row| row.get(0),
                    )?;
                    let next_due = now_ms.saturating_add(job.retry.delay_ms(retry_count));
                    transaction.execute(
                        "UPDATE jobs SET next_due_ms=?2, retry_count=?3, last_state='failed',
                        last_error_class='adapter_failed' WHERE id=?1",
                        params![job.id, next_due, retry_count],
                    )?;
                }
            }
        }
        transaction.commit()?;
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    pub fn finish_removed_job(
        &mut self,
        job_id: &str,
        attempt: &Attempt,
        receipt: &JobReceipt,
        now_ms: i64,
        stdout_sha256: &str,
        stderr_sha256: &str,
    ) -> Result<()> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        ensure_fence(
            &transaction,
            job_id,
            &attempt.attempt_id,
            attempt.fence_generation,
        )?;
        let changed = transaction.execute(
            "UPDATE job_attempts SET state=?2, finished_ms=?3, stdout_sha256=?4,
                stderr_sha256=?5, result_sha256=?6
             WHERE attempt_id=?1 AND state='running'",
            params![
                attempt.attempt_id,
                receipt.outcome.as_str(),
                now_ms,
                stdout_sha256,
                stderr_sha256,
                receipt.result_sha256
            ],
        )?;
        ensure!(changed == 1, "removed job attempt is no longer running");
        transaction.execute(
            "INSERT INTO job_receipts(request_id, attempt_id, job_id, schema_version, outcome,
                result_sha256, observed_ms) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
             ON CONFLICT(request_id) DO UPDATE SET attempt_id=excluded.attempt_id,
                schema_version=excluded.schema_version, outcome=excluded.outcome,
                result_sha256=excluded.result_sha256, observed_ms=excluded.observed_ms",
            params![
                attempt.request_id,
                attempt.attempt_id,
                job_id,
                receipt.schema,
                receipt.outcome.as_str(),
                receipt.result_sha256,
                now_ms
            ],
        )?;
        transaction.execute(
            "UPDATE jobs SET open_request_id=NULL, next_due_ms=NULL, retry_count=0,
                last_state=?2, last_error_class='receipt_recovered_after_removal'
             WHERE id=?1 AND enabled=0",
            params![job_id, receipt.outcome.as_str()],
        )?;
        transaction.commit()?;
        Ok(())
    }

    pub fn fail_before_spawn(
        &mut self,
        job: &JobConfig,
        attempt: &Attempt,
        now_ms: i64,
        error_class: &str,
    ) -> Result<()> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        ensure_fence(
            &transaction,
            &job.id,
            &attempt.attempt_id,
            attempt.fence_generation,
        )?;
        let retry_count: u32 = transaction.query_row(
            "SELECT retry_count + 1 FROM jobs WHERE id=?1",
            [&job.id],
            |row| row.get(0),
        )?;
        let durable_config_generation: u64 = transaction.query_row(
            "SELECT config_generation FROM jobs WHERE id=?1",
            [&job.id],
            |row| row.get(0),
        )?;
        transaction.execute(
            "UPDATE job_attempts SET state='failed', finished_ms=?2, error_class=?3
             WHERE attempt_id=?1",
            params![attempt.attempt_id, now_ms, error_class],
        )?;
        if durable_config_generation == attempt.config_generation {
            transaction.execute(
                "UPDATE jobs SET retry_count=?2, next_due_ms=?3, last_state='failed',
                    last_error_class=?4 WHERE id=?1",
                params![
                    job.id,
                    retry_count,
                    now_ms.saturating_add(job.retry.delay_ms(retry_count)),
                    error_class
                ],
            )?;
        } else {
            transaction.execute(
                "UPDATE jobs SET retry_count=0, next_due_ms=?2, last_state='pending',
                    last_error_class=NULL WHERE id=?1",
                params![job.id, now_ms],
            )?;
        }
        transaction.commit()?;
        Ok(())
    }

    pub fn mark_job_unknown(
        &mut self,
        job_id: &str,
        attempt_id: &str,
        now_ms: i64,
        error_class: &str,
    ) -> Result<bool> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let claimed = transaction.execute(
            "UPDATE job_attempts SET state='unknown', finished_ms=?2, error_class=?3
             WHERE attempt_id=?1 AND state='running'",
            params![attempt_id, now_ms, error_class],
        )?;
        if claimed == 1 {
            transaction.execute(
                "UPDATE jobs SET next_due_ms=NULL, last_state='unknown', last_error_class=?2
                 WHERE id=?1",
                params![job_id, error_class],
            )?;
        }
        transaction.commit()?;
        Ok(claimed == 1)
    }

    pub fn resolve_job_unknown(
        &mut self,
        config: &Config,
        job: &JobConfig,
        request_id: &str,
        succeeded: bool,
        now_ms: i64,
    ) -> Result<()> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        assert_config(&transaction, config)?;
        let attempt_generation: u64 = transaction
            .query_row(
                "SELECT config_generation FROM job_attempts
                 WHERE job_id=?1 AND request_id=?2 AND state='unknown'
                 ORDER BY started_ms DESC LIMIT 1",
                params![job.id, request_id],
                |row| row.get(0),
            )
            .context("unknown job attempt not found")?;
        let changed = transaction.execute(
            "UPDATE job_attempts SET state=?3, finished_ms=?4, error_class='operator_resolved'
             WHERE job_id=?1 AND request_id=?2 AND state='unknown'",
            params![
                job.id,
                request_id,
                if succeeded { "succeeded" } else { "failed" },
                now_ms
            ],
        )?;
        ensure!(changed > 0, "no unknown attempt for request `{request_id}`");
        if attempt_generation != config.generation {
            transaction.execute(
                "UPDATE jobs SET next_due_ms=?2, open_request_id=NULL, retry_count=0,
                    last_state='pending', last_error_class='operator_resolved_stale'
                 WHERE id=?1",
                params![job.id, now_ms],
            )?;
        } else if succeeded {
            transaction.execute(
                "UPDATE jobs SET due_generation=due_generation+1, next_due_ms=?2,
                    open_request_id=NULL, retry_count=0, last_state='succeeded',
                    last_error_class='operator_resolved' WHERE id=?1",
                params![job.id, now_ms.saturating_add(seconds_ms(job.every_seconds))],
            )?;
        } else {
            transaction.execute(
                "UPDATE jobs SET next_due_ms=?2, last_state='failed',
                    last_error_class='operator_resolved' WHERE id=?1",
                params![job.id, now_ms],
            )?;
        }
        transaction.commit()?;
        Ok(())
    }

    pub fn residents(&self) -> Result<Vec<ResidentStatus>> {
        let mut statement = self.connection.prepare(
            "SELECT agent_id, desired_generation, observed_generation, observed_binding_sha256,
                observed_state, retry_count, next_reconcile_ms, active_request_id, last_error_class
             FROM residents ORDER BY agent_id",
        )?;
        let rows = statement.query_map([], resident_status_from_row)?;
        rows.collect::<rusqlite::Result<Vec<_>>>()
            .context("list residents")
    }

    pub fn resident(&self, id: &str) -> Result<ResidentStatus> {
        self.connection
            .query_row(
                "SELECT agent_id, desired_generation, observed_generation, observed_binding_sha256,
                    observed_state, retry_count, next_reconcile_ms, active_request_id,
                    last_error_class FROM residents WHERE agent_id=?1",
                [id],
                resident_status_from_row,
            )
            .with_context(|| format!("resident `{id}` has not been synchronized"))
    }

    #[allow(clippy::too_many_arguments)]
    pub fn claim_resident(
        &mut self,
        config: &Config,
        resident: &ResidentConfig,
        request_id: &str,
        attempt_id: &str,
        now_ms: i64,
        deadline_ms: i64,
        force: bool,
    ) -> Result<ResidentClaim> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        assert_config(&transaction, config)?;
        let row: (i64, String, u32, Option<i64>) = transaction.query_row(
            "SELECT desired_generation, observed_state, retry_count, next_reconcile_ms
             FROM residents WHERE agent_id=?1",
            [&resident.id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
        )?;
        let running: bool = transaction.query_row(
            "SELECT EXISTS(SELECT 1 FROM resident_attempts WHERE agent_id=?1 AND state='running')",
            [&resident.id],
            |row| row.get(0),
        )?;
        if running {
            return Ok(ResidentClaim::Busy);
        }
        if row.1 == "unknown" {
            return Ok(ResidentClaim::Unknown);
        }
        if row.2 >= resident.restart.max_attempts {
            return Ok(ResidentClaim::RetryExhausted);
        }
        if !force && row.3.is_some_and(|due| due > now_ms) {
            return Ok(ResidentClaim::NotDue);
        }
        transaction.execute(
            "INSERT INTO resident_attempts(attempt_id, agent_id, request_id, desired_generation,
                started_ms, deadline_ms, state) VALUES (?1, ?2, ?3, ?4, ?5, ?6, 'running')",
            params![
                attempt_id,
                resident.id,
                request_id,
                row.0,
                now_ms,
                deadline_ms
            ],
        )?;
        transaction.execute(
            "UPDATE residents SET active_request_id=?2, observed_state='reconciling',
                last_error_class=NULL WHERE agent_id=?1",
            params![resident.id, request_id],
        )?;
        transaction.commit()?;
        Ok(ResidentClaim::Started(ResidentAttempt {
            attempt_id: attempt_id.to_owned(),
            request_id: request_id.to_owned(),
            desired_generation: row.0,
            deadline_ms,
        }))
    }

    pub fn finish_resident(
        &mut self,
        resident: &ResidentConfig,
        attempt: &ResidentAttempt,
        receipt: &ResidentReceipt,
        binding_sha256: &str,
        now_ms: i64,
    ) -> Result<bool> {
        let desired_present = resident.enabled && resident.presence == Presence::Always;
        let observation_matches =
            receipt.outcome == ReceiptOutcome::Succeeded && receipt.healthy == desired_present;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let current: (i64, u32) = transaction.query_row(
            "SELECT desired_generation, retry_count FROM residents WHERE agent_id=?1",
            [&resident.id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )?;
        let observed_state = if observation_matches {
            if resident.enabled && resident.presence == Presence::Always {
                "healthy"
            } else {
                "absent"
            }
        } else {
            "failed"
        };
        let is_current = current.0 == attempt.desired_generation;
        let state = if is_current {
            observed_state
        } else {
            "pending"
        };
        let succeeded = observation_matches && is_current;
        let retry_count = if observation_matches {
            0
        } else {
            current.1.saturating_add(1)
        };
        let delay_ms = if !is_current {
            0
        } else if succeeded {
            seconds_ms(resident.health_interval_seconds)
        } else {
            resident.restart.delay_ms(retry_count)
        };
        let claimed = transaction.execute(
            "UPDATE resident_attempts SET state=?2, finished_ms=?3, result_sha256=?4,
                error_class=?5 WHERE attempt_id=?1 AND state='running'",
            params![
                attempt.attempt_id,
                if observation_matches {
                    "succeeded"
                } else {
                    "failed"
                },
                now_ms,
                binding_sha256,
                if observation_matches {
                    None::<&str>
                } else {
                    Some("adapter_failed")
                }
            ],
        )?;
        if claimed != 1 {
            return Ok(false);
        }
        if !is_current {
            transaction.execute(
                "UPDATE residents SET active_request_id=NULL
                 WHERE agent_id=?1 AND active_request_id=?2",
                params![resident.id, attempt.request_id],
            )?;
            transaction.commit()?;
            return Ok(true);
        }
        transaction.execute(
            "UPDATE residents SET observed_generation=?2, observed_binding_sha256=?3,
                observed_state=?4, retry_count=?5, next_reconcile_ms=?6,
                active_request_id=NULL, last_error_class=?7 WHERE agent_id=?1",
            params![
                resident.id,
                attempt.desired_generation,
                binding_sha256,
                state,
                retry_count,
                now_ms.saturating_add(delay_ms),
                if observation_matches {
                    None::<&str>
                } else {
                    Some("adapter_failed")
                }
            ],
        )?;
        transaction.commit()?;
        Ok(true)
    }

    pub fn fail_resident_before_spawn(
        &mut self,
        resident: &ResidentConfig,
        attempt: &ResidentAttempt,
        now_ms: i64,
        error_class: &str,
    ) -> Result<bool> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let current: (i64, u32) = transaction.query_row(
            "SELECT desired_generation, retry_count FROM residents WHERE agent_id=?1",
            [&resident.id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )?;
        let claimed = transaction.execute(
            "UPDATE resident_attempts SET state='failed', finished_ms=?2, error_class=?3
             WHERE attempt_id=?1 AND state='running'",
            params![attempt.attempt_id, now_ms, error_class],
        )?;
        if claimed != 1 {
            return Ok(false);
        }
        if current.0 == attempt.desired_generation {
            let retry_count = current.1.saturating_add(1);
            transaction.execute(
                "UPDATE residents SET observed_state='failed', retry_count=?2,
                    next_reconcile_ms=?3, active_request_id=NULL, last_error_class=?4
                 WHERE agent_id=?1",
                params![
                    resident.id,
                    retry_count,
                    now_ms.saturating_add(resident.restart.delay_ms(retry_count)),
                    error_class
                ],
            )?;
        } else {
            transaction.execute(
                "UPDATE residents SET active_request_id=NULL
                 WHERE agent_id=?1 AND active_request_id=?2",
                params![resident.id, attempt.request_id],
            )?;
        }
        transaction.commit()?;
        Ok(true)
    }

    pub fn stale_resident_attempts(&self, now_ms: i64) -> Result<Vec<StaleResidentAttempt>> {
        let mut statement = self.connection.prepare(
            "SELECT a.agent_id, a.attempt_id, a.request_id, a.desired_generation, a.deadline_ms
             FROM resident_attempts a
             WHERE a.state='running' AND a.deadline_ms<?1 ORDER BY a.agent_id",
        )?;
        let rows = statement.query_map([now_ms], |row| {
            Ok(StaleResidentAttempt {
                agent_id: row.get(0)?,
                attempt_id: row.get(1)?,
                request_id: row.get(2)?,
                desired_generation: row.get(3)?,
                deadline_ms: row.get(4)?,
            })
        })?;
        rows.collect::<rusqlite::Result<Vec<_>>>()
            .context("list stale resident attempts")
    }

    pub fn mark_stale_residents_unknown(&mut self, now_ms: i64) -> Result<()> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut statement = transaction.prepare(
            "SELECT attempt_id, agent_id FROM resident_attempts
             WHERE state='running' AND deadline_ms<?1",
        )?;
        let stale = statement
            .query_map([now_ms], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        drop(statement);
        for (attempt_id, agent_id) in stale {
            let claimed = transaction.execute(
                "UPDATE resident_attempts SET state='unknown', finished_ms=?2,
                    error_class='missing_receipt_after_restart' WHERE attempt_id=?1",
                params![attempt_id, now_ms],
            )?;
            if claimed == 1 {
                transaction.execute(
                    "UPDATE residents SET observed_state='unknown', next_reconcile_ms=NULL,
                        last_error_class='missing_receipt_after_restart' WHERE agent_id=?1",
                    [agent_id],
                )?;
            }
        }
        transaction.commit()?;
        Ok(())
    }

    pub fn mark_resident_unknown(
        &mut self,
        agent_id: &str,
        attempt_id: &str,
        now_ms: i64,
        error_class: &str,
    ) -> Result<bool> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let claimed = transaction.execute(
            "UPDATE resident_attempts SET state='unknown', finished_ms=?2, error_class=?3
             WHERE attempt_id=?1 AND state='running'",
            params![attempt_id, now_ms, error_class],
        )?;
        if claimed == 1 {
            transaction.execute(
                "UPDATE residents SET observed_state='unknown', next_reconcile_ms=NULL,
                    last_error_class=?2 WHERE agent_id=?1",
                params![agent_id, error_class],
            )?;
        }
        transaction.commit()?;
        Ok(claimed == 1)
    }

    pub fn resolve_resident_unknown(
        &mut self,
        config: &Config,
        resident: &ResidentConfig,
        request_id: &str,
        succeeded: bool,
        now_ms: i64,
    ) -> Result<()> {
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        assert_config(&transaction, config)?;
        let attempt_generation: i64 = transaction
            .query_row(
                "SELECT desired_generation FROM resident_attempts
                 WHERE agent_id=?1 AND request_id=?2 AND state='unknown'
                 ORDER BY started_ms DESC LIMIT 1",
                params![resident.id, request_id],
                |row| row.get(0),
            )
            .context("unknown resident attempt not found")?;
        let changed = transaction.execute(
            "UPDATE resident_attempts SET state=?2, finished_ms=?3,
                error_class='operator_resolved' WHERE agent_id=?1 AND request_id=?4
                AND state='unknown'",
            params![
                resident.id,
                if succeeded { "succeeded" } else { "failed" },
                now_ms,
                request_id
            ],
        )?;
        ensure!(
            changed > 0,
            "resident `{}` has no unknown attempt",
            resident.id
        );
        let current_generation: i64 = transaction.query_row(
            "SELECT desired_generation FROM residents WHERE agent_id=?1",
            [&resident.id],
            |row| row.get(0),
        )?;
        transaction.execute(
            "UPDATE residents SET observed_state=?2, next_reconcile_ms=?3,
                observed_generation=CASE WHEN ?4=1 THEN desired_generation
                    ELSE observed_generation END,
                active_request_id=NULL, last_error_class='operator_resolved'
             WHERE agent_id=?1",
            params![
                resident.id,
                if attempt_generation != current_generation {
                    "pending"
                } else if succeeded {
                    if resident.enabled && resident.presence == Presence::Always {
                        "healthy"
                    } else {
                        "absent"
                    }
                } else {
                    "failed"
                },
                now_ms,
                i64::from(attempt_generation == current_generation && succeeded)
            ],
        )?;
        transaction.commit()?;
        Ok(())
    }

    pub fn commit_route(
        &mut self,
        config: &Config,
        source_id: &str,
        explicit_agent: Option<&str>,
        now_ms: i64,
    ) -> Result<Route> {
        validate_opaque_id("source_id", source_id)?;
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        assert_config(&transaction, config)?;
        if let Some(existing) = route_in(&transaction, source_id)? {
            return Ok(existing);
        }
        let (selected_agent, reason) = if let Some(id) = explicit_agent {
            let resident = config.resident(id)?;
            ensure!(resident.enabled, "explicit route agent `{id}` is disabled");
            (id.to_owned(), "explicit_addressee")
        } else {
            let default = &config.routing.human_email.default_agent;
            if resident_available_in(&transaction, default)? {
                (default.clone(), "configured_default")
            } else {
                let fallback = &config.routing.human_email.fallback_agent;
                ensure!(
                    resident_available_in(&transaction, fallback)?,
                    "default and fallback Human-mail managers are unavailable"
                );
                (fallback.clone(), "precommit_fallback")
            }
        };
        transaction.execute(
            "INSERT INTO human_mail_routes(source_id, config_generation, selected_agent, reason,
                committed_ms) VALUES (?1, ?2, ?3, ?4, ?5)",
            params![source_id, config.generation, selected_agent, reason, now_ms],
        )?;
        let route = route_in(&transaction, source_id)?.context("route disappeared after commit")?;
        transaction.commit()?;
        Ok(route)
    }

    pub fn record_delivery(&mut self, source_id: &str, receipt: &str) -> Result<()> {
        validate_opaque_id("source_id", source_id)?;
        validate_opaque_id("delivery receipt", receipt)?;
        let changed = self.connection.execute(
            "UPDATE human_mail_routes SET delivery_receipt=?2 WHERE source_id=?1",
            params![source_id, receipt],
        )?;
        ensure!(changed == 1, "unknown route source `{source_id}`");
        Ok(())
    }

    pub fn route(&self, source_id: &str) -> Result<Option<Route>> {
        self.connection
            .query_row(
                "SELECT source_id, config_generation, selected_agent, reason, committed_ms,
                    delivery_receipt FROM human_mail_routes WHERE source_id=?1",
                [source_id],
                |row| {
                    Ok(Route {
                        source_id: row.get(0)?,
                        config_generation: row.get(1)?,
                        selected_agent: row.get(2)?,
                        reason: row.get(3)?,
                        committed_ms: row.get(4)?,
                        delivery_receipt: row.get(5)?,
                    })
                },
            )
            .optional()
            .context("read Human-mail route")
    }
}

fn resident_available_in(connection: &Connection, id: &str) -> Result<bool> {
    connection
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM residents WHERE agent_id=?1 AND enabled=1
                AND observed_state='healthy' AND observed_generation=desired_generation)",
            [id],
            |row| row.get(0),
        )
        .context("check resident availability")
}

fn config_sha256(config: &Config) -> Result<String> {
    Ok(sha256_hex(&serde_json::to_vec(config)?))
}

fn assert_config(connection: &Connection, config: &Config) -> Result<()> {
    let durable: (u64, String) = connection.query_row(
        "SELECT config_generation, config_sha256 FROM control_meta WHERE singleton=1",
        [],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )?;
    ensure!(
        durable.0 == config.generation && durable.1 == config_sha256(config)?,
        "configuration does not match durable generation and identity"
    );
    Ok(())
}

fn schema_version_in(connection: &Connection) -> Result<u32> {
    let exists: bool = connection.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta')",
        [],
        |row| row.get(0),
    )?;
    if !exists {
        return Ok(0);
    }
    connection
        .query_row(
            "SELECT COALESCE(MAX(version), 0) FROM schema_meta",
            [],
            |row| row.get(0),
        )
        .context("read schema version")
}

fn route_in(connection: &Connection, source_id: &str) -> Result<Option<Route>> {
    connection
        .query_row(
            "SELECT source_id, config_generation, selected_agent, reason, committed_ms,
                delivery_receipt FROM human_mail_routes WHERE source_id=?1",
            [source_id],
            |row| {
                Ok(Route {
                    source_id: row.get(0)?,
                    config_generation: row.get(1)?,
                    selected_agent: row.get(2)?,
                    reason: row.get(3)?,
                    committed_ms: row.get(4)?,
                    delivery_receipt: row.get(5)?,
                })
            },
        )
        .optional()
        .context("read Human-mail route")
}

fn ensure_fence(
    transaction: &rusqlite::Transaction<'_>,
    job_id: &str,
    attempt_id: &str,
    fence_generation: i64,
) -> Result<()> {
    let current: (String, i64, String) = transaction.query_row(
        "SELECT attempt_id, fence_generation, state FROM job_attempts WHERE attempt_id=?1",
        [attempt_id],
        |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
    )?;
    ensure!(current.0 == attempt_id && current.1 == fence_generation && current.2 == "running");
    let job_fence: i64 = transaction.query_row(
        "SELECT lease_generation FROM jobs WHERE id=?1",
        [job_id],
        |row| row.get(0),
    )?;
    if job_fence != fence_generation {
        bail!("stale fence generation for job `{job_id}`");
    }
    Ok(())
}

fn job_status_from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<JobStatus> {
    Ok(JobStatus {
        id: row.get(0)?,
        enabled: row.get(1)?,
        due_generation: row.get(2)?,
        next_due_ms: row.get(3)?,
        lease_generation: row.get(4)?,
        open_request_id: row.get(5)?,
        retry_count: row.get(6)?,
        last_state: row.get(7)?,
        last_error_class: row.get(8)?,
    })
}

fn resident_status_from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<ResidentStatus> {
    Ok(ResidentStatus {
        agent_id: row.get(0)?,
        desired_generation: row.get(1)?,
        observed_generation: row.get(2)?,
        observed_binding_sha256: row.get(3)?,
        observed_state: row.get(4)?,
        retry_count: row.get(5)?,
        next_reconcile_ms: row.get(6)?,
        active_request_id: row.get(7)?,
        last_error_class: row.get(8)?,
    })
}

fn seconds_ms(seconds: u64) -> i64 {
    i64::try_from(seconds.saturating_mul(1_000)).unwrap_or(i64::MAX)
}

fn validate_opaque_id(field: &str, value: &str) -> Result<()> {
    ensure!(
        !value.is_empty()
            && value.len() <= 256
            && value
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-')),
        "{field} must be an opaque safe identifier"
    );
    Ok(())
}
