use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    process::{Command, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant},
};

use anyhow::{Context, Result, bail, ensure};

use crate::{
    config::{Config, JobConfig, Presence, ResidentConfig},
    now_ms,
    protocol::{JobReceipt, JobRequest, ResidentReceipt, ResidentRequest},
    sha256_hex, stable_id,
    store::{Attempt, Claim, ResidentAttempt, ResidentClaim, StaleAttempt, Store},
};

const MAX_CAPTURE_BYTES: u64 = 1_048_576;

pub struct Engine<'a> {
    pub config: &'a Config,
    pub store: &'a mut Store,
    pub state_dir: &'a Path,
}

#[derive(Debug, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub enum RunResult {
    Succeeded,
    Failed,
    Busy,
    Unknown,
    AlreadySucceeded,
    RetryExhausted,
    DependenciesPending,
}

#[derive(Debug, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ReconcileResult {
    Healthy,
    Absent,
    Failed,
    NotDue,
    Busy,
    Unknown,
    RetryExhausted,
}

struct Paths {
    request: PathBuf,
    receipt: PathBuf,
    stdout: PathBuf,
    stderr: PathBuf,
}

impl<'a> Engine<'a> {
    pub fn initialize(&mut self, now_ms: i64) -> Result<()> {
        create_private_dir(self.state_dir)?;
        create_private_dir(&self.state_dir.join("attempts"))?;
        create_private_dir(&self.state_dir.join("residents"))?;
        self.store.migrate_up(now_ms)?;
        self.store.sync_config(self.config, now_ms)?;
        self.recover_jobs(now_ms)?;
        self.recover_residents(now_ms)?;
        self.store.mark_stale_residents_unknown(now_ms)?;
        Ok(())
    }

    pub fn run_due(&mut self, now_ms: i64) -> Result<Vec<(String, RunResult)>> {
        let ids = self.store.due_job_ids(now_ms)?;
        ids.into_iter()
            .map(|id| {
                let result = self.run_job(&id, None, now_ms)?;
                Ok((id, result))
            })
            .collect()
    }

    pub fn run_job(
        &mut self,
        job_id: &str,
        expected_due_generation: Option<i64>,
        now_ms: i64,
    ) -> Result<RunResult> {
        let job = self.config.job(job_id)?.clone();
        if let Some(recovered) = self.recover_job(&job, now_ms)? {
            return Ok(recovered);
        }
        let status = self.store.job(job_id)?;
        if let Some(generation) = expected_due_generation {
            ensure!(
                status.due_generation == generation,
                "job `{job_id}` due generation changed from {generation} to {}",
                status.due_generation
            );
        }
        if !status.enabled {
            bail!("job `{job_id}` is disabled");
        }
        if !self.store.dependencies_ready(&job)? {
            return Ok(RunResult::DependenciesPending);
        }
        let request_id = stable_id(&[
            "job-request-v1",
            &job.id,
            &status.due_generation.to_string(),
            &self.config.generation.to_string(),
        ]);
        let attempt_id = stable_id(&[
            "job-attempt-v1",
            &request_id,
            &(status.lease_generation + 1).to_string(),
        ]);
        let deadline_ms = now_ms
            .saturating_add(seconds_ms(job.timeout_seconds))
            .saturating_add(seconds_ms(job.lease_grace_seconds));
        match self.store.claim_job(
            self.config,
            &job,
            &request_id,
            &attempt_id,
            now_ms,
            deadline_ms,
        )? {
            Claim::Started(attempt) => self.execute_job(&job, &attempt),
            Claim::Busy => Ok(RunResult::Busy),
            Claim::Unknown => Ok(RunResult::Unknown),
            Claim::AlreadySucceeded => Ok(RunResult::AlreadySucceeded),
            Claim::RetryExhausted => Ok(RunResult::RetryExhausted),
        }
    }

    fn recover_job(&mut self, job: &JobConfig, now_ms: i64) -> Result<Option<RunResult>> {
        let stale = self.store.stale_job_attempts(&job.id, now_ms)?;
        let Some(stale) = stale.into_iter().next() else {
            return Ok(None);
        };
        let attempt = Attempt {
            attempt_id: stale.attempt_id,
            request_id: stale.request_id,
            config_generation: stale.config_generation,
            result_schema: stale.result_schema,
            fence_generation: stale.fence_generation,
            deadline_ms: stale.deadline_ms,
        };
        let paths = job_paths(self.state_dir, &attempt.attempt_id);
        if paths.receipt.is_file() {
            let receipt = match read_job_receipt(&paths.receipt, &job.id, &attempt) {
                Ok(receipt) => receipt,
                Err(error) => {
                    self.store.mark_job_unknown(
                        &job.id,
                        &attempt.attempt_id,
                        now_ms,
                        "invalid_receipt_after_restart",
                    )?;
                    drop(error);
                    return Ok(Some(RunResult::Unknown));
                }
            };
            let stdout = read_capped(&paths.stdout)?;
            let stderr = read_capped(&paths.stderr)?;
            self.store.finish_job(
                job,
                &attempt,
                receipt.outcome,
                &receipt,
                now_ms,
                None,
                &sha256_hex(&stdout),
                &sha256_hex(&stderr),
            )?;
            cleanup_completed(&paths)?;
            return Ok(Some(match receipt.outcome {
                crate::protocol::ReceiptOutcome::Succeeded => RunResult::Succeeded,
                crate::protocol::ReceiptOutcome::Failed => RunResult::Failed,
            }));
        }
        self.store.mark_job_unknown(
            &job.id,
            &attempt.attempt_id,
            now_ms,
            "missing_receipt_after_restart",
        )?;
        Ok(Some(RunResult::Unknown))
    }

    fn recover_jobs(&mut self, now_ms: i64) -> Result<()> {
        for stale in self.store.all_stale_job_attempts(now_ms)? {
            if let Ok(job) = self.config.job(&stale.job_id).cloned() {
                self.recover_job(&job, now_ms)?;
            } else {
                self.recover_removed_job(stale, now_ms)?;
            }
        }
        Ok(())
    }

    fn recover_removed_job(&mut self, stale: StaleAttempt, now_ms: i64) -> Result<()> {
        let job_id = stale.job_id.clone();
        let attempt = Attempt {
            attempt_id: stale.attempt_id,
            request_id: stale.request_id,
            config_generation: stale.config_generation,
            result_schema: stale.result_schema,
            fence_generation: stale.fence_generation,
            deadline_ms: stale.deadline_ms,
        };
        let paths = job_paths(self.state_dir, &attempt.attempt_id);
        if !paths.receipt.is_file() {
            self.store.mark_job_unknown(
                &job_id,
                &attempt.attempt_id,
                now_ms,
                "missing_receipt_after_removal",
            )?;
            return Ok(());
        }
        let receipt = match read_job_receipt(&paths.receipt, &job_id, &attempt) {
            Ok(receipt) => receipt,
            Err(error) => {
                self.store.mark_job_unknown(
                    &job_id,
                    &attempt.attempt_id,
                    now_ms,
                    "invalid_receipt_after_removal",
                )?;
                drop(error);
                return Ok(());
            }
        };
        let stdout = read_capped(&paths.stdout)?;
        let stderr = read_capped(&paths.stderr)?;
        self.store.finish_removed_job(
            &job_id,
            &attempt,
            &receipt,
            now_ms,
            &sha256_hex(&stdout),
            &sha256_hex(&stderr),
        )?;
        cleanup_completed(&paths)?;
        Ok(())
    }

    fn execute_job(&mut self, job: &JobConfig, attempt: &Attempt) -> Result<RunResult> {
        let paths = job_paths(self.state_dir, &attempt.attempt_id);
        if let Err(error) = create_private_dir(
            paths
                .request
                .parent()
                .context("attempt path has no parent")?,
        ) {
            drop(error);
            return self.fail_job_pre_spawn(job, attempt, &paths, "attempt_directory_failed");
        }
        if let Err(error) = verify_executable(job) {
            drop(error);
            return self.fail_job_pre_spawn(job, attempt, &paths, "adapter_verification_failed");
        }
        let request = JobRequest {
            schema: "amh.external.job-request/v1",
            job_id: &job.id,
            request_id: &attempt.request_id,
            attempt_id: &attempt.attempt_id,
            fence_generation: attempt.fence_generation,
            config_generation: self.config.generation,
            adapter_schema: &job.adapter_schema,
            result_schema: &job.result_schema,
            capabilities: &job.capabilities,
        };
        if let Err(error) = write_private_json(&paths.request, &request) {
            drop(error);
            return self.fail_job_pre_spawn(job, attempt, &paths, "request_write_failed");
        }
        let started = now_ms()?;
        let execution = execute_adapter(&job.argv, &paths, job.timeout_seconds);
        let finished = now_ms()?;
        let status = match execution {
            AdapterRun::Exited(status) => Some(status),
            AdapterRun::TimedOut => None,
            AdapterRun::SpawnFailed(error) => {
                self.store
                    .fail_before_spawn(job, attempt, finished, "adapter_spawn_failed")?;
                let _ = cleanup_completed(&paths);
                drop(error);
                return Ok(RunResult::Failed);
            }
            AdapterRun::OutcomeUnknown(error) => {
                self.store.mark_job_unknown(
                    &job.id,
                    &attempt.attempt_id,
                    finished,
                    "adapter_process_state_unknown",
                )?;
                drop(error);
                return Ok(RunResult::Unknown);
            }
        };
        let stdout = read_capped(&paths.stdout)?;
        let stderr = read_capped(&paths.stderr)?;
        if !paths.receipt.is_file() {
            let class = if status.is_none() {
                "adapter_timeout_without_receipt"
            } else {
                "adapter_exit_without_receipt"
            };
            self.store
                .mark_job_unknown(&job.id, &attempt.attempt_id, finished, class)?;
            return Ok(RunResult::Unknown);
        }
        let receipt = match read_job_receipt(&paths.receipt, &job.id, attempt) {
            Ok(receipt) => receipt,
            Err(error) => {
                self.store.mark_job_unknown(
                    &job.id,
                    &attempt.attempt_id,
                    finished,
                    "invalid_adapter_receipt",
                )?;
                drop(error);
                return Ok(RunResult::Unknown);
            }
        };
        self.store.finish_job(
            job,
            attempt,
            receipt.outcome,
            &receipt,
            finished.max(started),
            status.and_then(|status| status.code()),
            &sha256_hex(&stdout),
            &sha256_hex(&stderr),
        )?;
        cleanup_completed(&paths)?;
        Ok(match receipt.outcome {
            crate::protocol::ReceiptOutcome::Succeeded => RunResult::Succeeded,
            crate::protocol::ReceiptOutcome::Failed => RunResult::Failed,
        })
    }

    fn fail_job_pre_spawn(
        &mut self,
        job: &JobConfig,
        attempt: &Attempt,
        paths: &Paths,
        error_class: &str,
    ) -> Result<RunResult> {
        self.store
            .fail_before_spawn(job, attempt, now_ms()?, error_class)?;
        let _ = cleanup_completed(paths);
        Ok(RunResult::Failed)
    }

    pub fn reconcile_resident(
        &mut self,
        agent_id: &str,
        force: bool,
        now_ms: i64,
    ) -> Result<ReconcileResult> {
        let resident = self.config.resident(agent_id)?.clone();
        let status = self.store.resident(agent_id)?;
        let request_id = stable_id(&[
            "resident-request-v1",
            agent_id,
            &status.desired_generation.to_string(),
        ]);
        let attempt_id = stable_id(&[
            "resident-attempt-v1",
            &request_id,
            &(status.retry_count + 1).to_string(),
            &now_ms.to_string(),
        ]);
        let deadline_ms = now_ms.saturating_add(seconds_ms(resident.timeout_seconds));
        match self.store.claim_resident(
            self.config,
            &resident,
            &request_id,
            &attempt_id,
            now_ms,
            deadline_ms,
            force,
        )? {
            ResidentClaim::Started(attempt) => self.execute_resident(&resident, &attempt),
            ResidentClaim::NotDue => Ok(ReconcileResult::NotDue),
            ResidentClaim::Busy => Ok(ReconcileResult::Busy),
            ResidentClaim::Unknown => Ok(ReconcileResult::Unknown),
            ResidentClaim::RetryExhausted => Ok(ReconcileResult::RetryExhausted),
        }
    }

    pub fn reconcile_all(
        &mut self,
        force: bool,
        now_ms: i64,
    ) -> Result<Vec<(String, ReconcileResult)>> {
        let ids = self
            .config
            .residents
            .iter()
            .map(|resident| resident.id.clone())
            .collect::<Vec<_>>();
        ids.into_iter()
            .map(|id| {
                let result = self.reconcile_resident(&id, force, now_ms)?;
                Ok((id, result))
            })
            .collect()
    }

    fn recover_residents(&mut self, now_ms: i64) -> Result<()> {
        for stale in self.store.stale_resident_attempts(now_ms)? {
            let Ok(resident) = self.config.resident(&stale.agent_id).cloned() else {
                continue;
            };
            let attempt = ResidentAttempt {
                attempt_id: stale.attempt_id,
                request_id: stale.request_id,
                desired_generation: stale.desired_generation,
                deadline_ms: stale.deadline_ms,
            };
            let paths = resident_paths(self.state_dir, &attempt.attempt_id);
            if !paths.receipt.is_file() {
                self.store.mark_resident_unknown(
                    &resident.id,
                    &attempt.attempt_id,
                    now_ms,
                    "missing_receipt_after_restart",
                )?;
                continue;
            }
            let receipt = match read_resident_receipt(&paths.receipt, &resident, &attempt) {
                Ok(receipt) => receipt,
                Err(error) => {
                    self.store.mark_resident_unknown(
                        &resident.id,
                        &attempt.attempt_id,
                        now_ms,
                        "invalid_receipt_after_restart",
                    )?;
                    drop(error);
                    continue;
                }
            };
            let binding_sha256 = sha256_hex(receipt.observed_binding.as_bytes());
            if self
                .store
                .finish_resident(&resident, &attempt, &receipt, &binding_sha256, now_ms)?
            {
                cleanup_completed(&paths)?;
            }
        }
        Ok(())
    }

    fn execute_resident(
        &mut self,
        resident: &ResidentConfig,
        attempt: &ResidentAttempt,
    ) -> Result<ReconcileResult> {
        let paths = resident_paths(self.state_dir, &attempt.attempt_id);
        if let Err(error) = create_private_dir(
            paths
                .request
                .parent()
                .context("resident path has no parent")?,
        ) {
            drop(error);
            return self.fail_resident_pre_spawn(
                resident,
                attempt,
                &paths,
                "attempt_directory_failed",
            );
        }
        let desired_present = resident.enabled && resident.presence == Presence::Always;
        if let Err(error) = verify_adapter(
            &resident.id,
            &resident.reconcile_argv,
            resident.executable_sha256.as_deref(),
        ) {
            drop(error);
            return self.fail_resident_pre_spawn(
                resident,
                attempt,
                &paths,
                "adapter_verification_failed",
            );
        }
        let request = ResidentRequest {
            schema: "amh.external.resident-request/v1",
            operation: if desired_present { "ensure" } else { "stop" },
            agent_id: &resident.id,
            request_id: &attempt.request_id,
            attempt_id: &attempt.attempt_id,
            desired_generation: attempt.desired_generation,
            enabled: resident.enabled,
            presence: resident.presence.as_str(),
            role: &resident.role,
            owner: &resident.owner,
            provider: &resident.provider,
            provider_agent_ref: &resident.provider_agent_ref,
            prompt_ref: &resident.prompt_ref,
            prompt_sha256: &resident.prompt_sha256,
        };
        if let Err(error) = write_private_json(&paths.request, &request) {
            drop(error);
            return self.fail_resident_pre_spawn(resident, attempt, &paths, "request_write_failed");
        }
        let status = execute_adapter(&resident.reconcile_argv, &paths, resident.timeout_seconds);
        let finished = now_ms()?;
        let status = match status {
            AdapterRun::Exited(status) => Some(status),
            AdapterRun::TimedOut => None,
            AdapterRun::SpawnFailed(error) => {
                self.store.fail_resident_before_spawn(
                    resident,
                    attempt,
                    finished,
                    "adapter_spawn_failed",
                )?;
                let _ = cleanup_completed(&paths);
                drop(error);
                return Ok(ReconcileResult::Failed);
            }
            AdapterRun::OutcomeUnknown(error) => {
                self.store.mark_resident_unknown(
                    &resident.id,
                    &attempt.attempt_id,
                    finished,
                    "adapter_process_state_unknown",
                )?;
                drop(error);
                return Ok(ReconcileResult::Unknown);
            }
        };
        if !paths.receipt.is_file() {
            self.store.mark_resident_unknown(
                &resident.id,
                &attempt.attempt_id,
                finished,
                if status.is_none() {
                    "adapter_timeout_without_receipt"
                } else {
                    "adapter_exit_without_receipt"
                },
            )?;
            return Ok(ReconcileResult::Unknown);
        }
        let receipt = match read_resident_receipt(&paths.receipt, resident, attempt) {
            Ok(receipt) => receipt,
            Err(error) => {
                self.store.mark_resident_unknown(
                    &resident.id,
                    &attempt.attempt_id,
                    finished,
                    "invalid_adapter_receipt",
                )?;
                drop(error);
                return Ok(ReconcileResult::Unknown);
            }
        };
        let binding_sha256 = sha256_hex(receipt.observed_binding.as_bytes());
        if !self
            .store
            .finish_resident(resident, attempt, &receipt, &binding_sha256, finished)?
        {
            return Ok(ReconcileResult::Unknown);
        }
        cleanup_completed(&paths)?;
        if status.is_none() || receipt.outcome == crate::protocol::ReceiptOutcome::Failed {
            return Ok(ReconcileResult::Failed);
        }
        if desired_present {
            Ok(ReconcileResult::Healthy)
        } else {
            Ok(ReconcileResult::Absent)
        }
    }

    fn fail_resident_pre_spawn(
        &mut self,
        resident: &ResidentConfig,
        attempt: &ResidentAttempt,
        paths: &Paths,
        error_class: &str,
    ) -> Result<ReconcileResult> {
        self.store
            .fail_resident_before_spawn(resident, attempt, now_ms()?, error_class)?;
        let _ = cleanup_completed(paths);
        Ok(ReconcileResult::Failed)
    }
}

enum AdapterRun {
    Exited(ExitStatus),
    TimedOut,
    SpawnFailed(io::Error),
    OutcomeUnknown(anyhow::Error),
}

fn execute_adapter(argv: &[String], paths: &Paths, timeout_seconds: u64) -> AdapterRun {
    let Some(executable) = argv.first() else {
        return AdapterRun::OutcomeUnknown(anyhow::anyhow!("adapter argv is empty"));
    };
    let child = Command::new(executable)
        .args(&argv[1..])
        .env_clear()
        .env("AMH_REQUEST_PATH", &paths.request)
        .env("AMH_RECEIPT_PATH", &paths.receipt)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
    let mut child = match child {
        Ok(child) => child,
        Err(error) => return AdapterRun::SpawnFailed(error),
    };
    let timeout = Duration::from_secs(timeout_seconds);
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return AdapterRun::Exited(status),
            Ok(None) => {}
            Err(error) => return AdapterRun::OutcomeUnknown(error.into()),
        }
        if start.elapsed() >= timeout {
            if let Err(error) = child.kill() {
                return AdapterRun::OutcomeUnknown(error.into());
            }
            if let Err(error) = child.wait() {
                return AdapterRun::OutcomeUnknown(error.into());
            }
            return AdapterRun::TimedOut;
        }
        thread::sleep(Duration::from_millis(10));
    }
}

fn verify_executable(job: &JobConfig) -> Result<()> {
    verify_adapter(&job.id, &job.argv, job.executable_sha256.as_deref())
}

fn verify_adapter(id: &str, argv: &[String], expected_sha256: Option<&str>) -> Result<()> {
    let executable = Path::new(argv.first().context("adapter argv is empty")?);
    ensure!(
        executable.is_absolute(),
        "adapter `{id}` executable must be an absolute path"
    );
    let metadata = fs::metadata(executable)
        .with_context(|| format!("inspect executable for adapter `{id}`"))?;
    ensure!(
        metadata.is_file(),
        "adapter `{id}` executable is not a file"
    );
    ensure!(
        metadata.permissions().mode() & 0o111 != 0,
        "adapter `{id}` executable is not executable"
    );
    if let Some(expected) = expected_sha256 {
        let actual = sha256_hex(&fs::read(executable)?);
        ensure!(
            actual == expected,
            "adapter `{id}` executable digest mismatch"
        );
    }
    Ok(())
}

fn read_job_receipt(path: &Path, job_id: &str, attempt: &Attempt) -> Result<JobReceipt> {
    let receipt: JobReceipt = read_private_json(path)?;
    ensure!(
        receipt.schema == attempt.result_schema,
        "job receipt schema mismatch"
    );
    ensure!(receipt.job_id == job_id, "job receipt id mismatch");
    ensure!(
        receipt.request_id == attempt.request_id,
        "job receipt request mismatch"
    );
    ensure!(
        receipt.attempt_id == attempt.attempt_id,
        "job receipt attempt mismatch"
    );
    ensure!(
        is_sha256(&receipt.result_sha256),
        "job receipt result digest is invalid"
    );
    Ok(receipt)
}

fn read_resident_receipt(
    path: &Path,
    resident: &ResidentConfig,
    attempt: &ResidentAttempt,
) -> Result<ResidentReceipt> {
    let receipt: ResidentReceipt = read_private_json(path)?;
    ensure!(
        receipt.schema == "amh.external.resident-receipt/v1",
        "resident receipt schema mismatch"
    );
    ensure!(
        receipt.agent_id == resident.id,
        "resident receipt id mismatch"
    );
    ensure!(
        receipt.request_id == attempt.request_id,
        "resident receipt request mismatch"
    );
    ensure!(
        receipt.attempt_id == attempt.attempt_id,
        "resident receipt attempt mismatch"
    );
    ensure!(
        receipt.observed_binding.len() <= 4_096,
        "resident binding is too large"
    );
    Ok(receipt)
}

fn write_private_json(path: &Path, value: &impl serde::Serialize) -> Result<()> {
    let bytes = serde_json::to_vec(value)?;
    let mut options = OpenOptions::new();
    options.write(true).create_new(true).mode(0o600);
    let file = options
        .open(path)
        .with_context(|| format!("create {}", path.display()))?;
    serde_json::to_writer(file, value)?;
    ensure!(!bytes.is_empty(), "serialized request is empty");
    Ok(())
}

fn read_private_json<T: serde::de::DeserializeOwned>(path: &Path) -> Result<T> {
    let metadata =
        fs::symlink_metadata(path).with_context(|| format!("inspect {}", path.display()))?;
    ensure!(
        metadata.file_type().is_file(),
        "receipt is not a regular file"
    );
    ensure!(
        metadata.permissions().mode() & 0o077 == 0,
        "receipt permissions expose private state"
    );
    ensure!(
        metadata.len() <= MAX_CAPTURE_BYTES,
        "receipt exceeds one MiB"
    );
    let file = File::open(path)?;
    serde_json::from_reader(file).with_context(|| format!("parse receipt {}", path.display()))
}

fn read_capped(path: &Path) -> Result<Vec<u8>> {
    let Some(metadata) = fs::metadata(path).ok() else {
        return Ok(Vec::new());
    };
    let mut bytes = Vec::new();
    File::open(path)?
        .take(metadata.len().min(MAX_CAPTURE_BYTES))
        .read_to_end(&mut bytes)?;
    Ok(bytes)
}

fn create_private_dir(path: &Path) -> Result<()> {
    fs::create_dir_all(path)
        .with_context(|| format!("create private directory {}", path.display()))?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
    Ok(())
}

fn cleanup_completed(paths: &Paths) -> Result<()> {
    for path in [&paths.request, &paths.receipt, &paths.stdout, &paths.stderr] {
        match fs::remove_file(path) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error).with_context(|| format!("remove {}", path.display())),
        }
    }
    Ok(())
}

fn job_paths(state_dir: &Path, attempt_id: &str) -> Paths {
    paths(state_dir.join("attempts").join(attempt_id))
}

fn resident_paths(state_dir: &Path, attempt_id: &str) -> Paths {
    paths(state_dir.join("residents").join(attempt_id))
}

fn paths(root: PathBuf) -> Paths {
    Paths {
        request: root.with_extension("request.json"),
        receipt: root.with_extension("receipt.json"),
        stdout: root.with_extension("stdout"),
        stderr: root.with_extension("stderr"),
    }
}

const fn seconds_ms(seconds: u64) -> i64 {
    if seconds > i64::MAX as u64 / 1_000 {
        i64::MAX
    } else {
        seconds as i64 * 1_000
    }
}

fn is_sha256(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
}
