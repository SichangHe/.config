use std::{
    fs,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::Command,
    sync::{Arc, Barrier, mpsc},
    thread,
    time::{Duration, Instant},
};

use amh_external::{
    config::{
        Config, HumanEmailRouting, JobConfig, Presence, ResidentConfig, RetryPolicy, RoutingConfig,
    },
    engine::{Engine, ReconcileResult, RunResult},
    now_ms,
    protocol::{JobReceipt, ReceiptOutcome, ResidentReceipt},
    store::{Claim, JobStatus, ResidentClaim, Store},
};
use anyhow::{Context, Result, ensure};
use tempfile::TempDir;

fn retry() -> RetryPolicy {
    RetryPolicy {
        initial_seconds: 1,
        max_seconds: 8,
        max_attempts: 4,
    }
}

fn job(script: &Path, mode: &str) -> JobConfig {
    JobConfig {
        id: "periodic.example".to_owned(),
        enabled: true,
        argv: vec![script.display().to_string(), mode.to_owned()],
        every_seconds: 60,
        timeout_seconds: 10,
        lease_grace_seconds: 0,
        adapter_schema: "example.request/v1".to_owned(),
        result_schema: "example.receipt/v1".to_owned(),
        capabilities: vec!["example.read".to_owned()],
        dependencies: Vec::new(),
        executable_sha256: None,
        retry: retry(),
    }
}

fn resident(script: &Path, id: &str) -> ResidentConfig {
    ResidentConfig {
        id: id.to_owned(),
        enabled: true,
        presence: Presence::Always,
        role: "manager".to_owned(),
        owner: "Human".to_owned(),
        provider: "test-provider".to_owned(),
        provider_agent_ref: format!("provider-{id}"),
        reconcile_argv: vec![script.display().to_string(), "resident".to_owned()],
        executable_sha256: None,
        prompt_ref: "prompts/manager.txt".to_owned(),
        prompt_sha256: "0".repeat(64),
        timeout_seconds: 10,
        health_interval_seconds: 30,
        restart: retry(),
    }
}

fn config(script: &Path) -> Config {
    Config {
        generation: 1,
        jobs: vec![job(script, "success")],
        residents: vec![resident(script, "human-contact"), resident(script, "main")],
        routing: RoutingConfig {
            human_email: HumanEmailRouting {
                default_agent: "human-contact".to_owned(),
                fallback_agent: "main".to_owned(),
            },
        },
    }
}

fn setup() -> Result<(TempDir, PathBuf, Config)> {
    let temp = tempfile::tempdir()?;
    let script = temp.path().join("adapter.py");
    fs::write(
        &script,
        r#"#!/usr/bin/python3
import hashlib, json, os, pathlib, sys, time
request = json.loads(pathlib.Path(os.environ["AMH_REQUEST_PATH"]).read_text())
mode = sys.argv[1]
if mode == "unknown":
    effect = pathlib.Path(os.environ["AMH_REQUEST_PATH"]).with_suffix(".effect")
    with effect.open("a") as stream:
        stream.write("effect\n")
    sys.exit(0)
if "job_id" in request:
    receipt = {
        "schema": request["result_schema"],
        "job_id": request["job_id"],
        "request_id": request["request_id"],
        "attempt_id": request["attempt_id"],
        "outcome": "failed" if mode == "failed" else "succeeded",
        "result_sha256": hashlib.sha256(b"bounded-result").hexdigest(),
    }
else:
    receipt = {
        "schema": "amh.external.resident-receipt/v1",
        "agent_id": request["agent_id"],
        "request_id": request["request_id"],
        "attempt_id": request["attempt_id"],
        "outcome": "failed" if mode == "failed" else "succeeded",
        "observed_binding": "runtime-binding-" + request["agent_id"],
        "healthy": request["operation"] == "ensure",
    }
target = pathlib.Path(os.environ["AMH_RECEIPT_PATH"])
if len(sys.argv) > 2:
    with pathlib.Path(sys.argv[2]).open("a") as stream:
        stream.write(request["request_id"] + "\n")
temporary = target.with_suffix(".tmp")
temporary.write_text(json.dumps(receipt))
temporary.chmod(0o600)
os.replace(temporary, target)
if mode == "sleep":
    time.sleep(2)
"#,
    )?;
    let mut permissions = fs::metadata(&script)?.permissions();
    permissions.set_mode(0o700);
    fs::set_permissions(&script, permissions)?;
    let config = config(&script);
    Ok((temp, script, config))
}

fn initialized_store(path: &Path, config: &Config, now: i64) -> Result<Store> {
    let mut store = Store::open(path)?;
    store.migrate_up(now)?;
    store.sync_config(config, now)?;
    Ok(store)
}

#[test]
fn real_adapter_success_and_failure_receipts_drive_retry_state() -> Result<()> {
    let (temp, script, mut config) = setup()?;
    let state = temp.path().join("state");
    let database = state.join("control-plane.sqlite3");
    let now = now_ms()?;
    {
        let mut store = Store::open(&database)?;
        let mut engine = Engine {
            config: &config,
            store: &mut store,
            state_dir: &state,
        };
        engine.initialize(now)?;
        ensure!(matches!(
            engine.run_job("periodic.example", Some(1), now)?,
            RunResult::Succeeded
        ));
        ensure!(engine.store.job("periodic.example")?.due_generation == 2);
    }

    config.generation = 2;
    config.jobs[0] = job(&script, "failed");
    let later = now + 61_000;
    let mut store = Store::open(&database)?;
    store.sync_config(&config, later)?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    ensure!(matches!(
        engine.run_job("periodic.example", Some(2), later)?,
        RunResult::Failed
    ));
    let status = engine.store.job("periodic.example")?;
    ensure!(status.retry_count == 1 && status.last_state == "failed");
    Ok(())
}

#[test]
fn concurrent_claim_has_one_active_run() -> Result<()> {
    let (temp, script, config) = setup()?;
    let database = temp.path().join("state.sqlite3");
    let now = now_ms()?;
    initialized_store(&database, &config, now)?;
    let barrier = Arc::new(Barrier::new(2));
    let mut threads = Vec::new();
    for suffix in ["a", "b"] {
        let barrier = Arc::clone(&barrier);
        let database = database.clone();
        let config = config.clone();
        let job = job(&script, "success");
        threads.push(thread::spawn(move || -> Result<bool> {
            let mut store = Store::open(&database)?;
            barrier.wait();
            Ok(matches!(
                store.claim_job(
                    &config,
                    &job,
                    1,
                    "same-request",
                    &format!("attempt-{suffix}"),
                    now,
                    now + 10_000,
                )?,
                Claim::Started(_)
            ))
        }));
    }
    let started = threads
        .into_iter()
        .map(|thread| thread.join().expect("claim thread panicked"))
        .collect::<Result<Vec<_>>>()?;
    ensure!(started.into_iter().filter(|started| *started).count() == 1);
    Ok(())
}

fn two_supervisor_stale_due_snapshot(
    mode: &str,
) -> Result<(RunResult, RunResult, JobStatus, usize, i64)> {
    let (temp, script, mut config) = setup()?;
    let state = temp.path().join("state");
    let database = state.join("control-plane.sqlite3");
    let effects = temp.path().join("effects");
    config.jobs[0] = job(&script, mode);
    config.jobs[0].argv.push(effects.display().to_string());
    let now = now_ms()?;
    initialized_store(&database, &config, now)?;

    let (ready_tx, ready_rx) = mpsc::channel();
    let mut turns = Vec::new();
    let mut supervisors = Vec::new();
    for _ in 0..2 {
        let database = database.clone();
        let config = config.clone();
        let state = state.clone();
        let ready_tx = ready_tx.clone();
        let (turn_tx, turn_rx) = mpsc::channel();
        turns.push(turn_tx);
        supervisors.push(thread::spawn(move || -> Result<RunResult> {
            let mut store = Store::open(&database)?;
            let due = store.due_jobs(now)?;
            ensure!(due.len() == 1);
            ready_tx.send(())?;
            turn_rx.recv()?;
            let mut engine = Engine {
                config: &config,
                store: &mut store,
                state_dir: &state,
            };
            engine.run_job(&due[0].0, Some(due[0].1), now)
        }));
    }
    ready_rx.recv()?;
    ready_rx.recv()?;
    turns[0].send(())?;
    let first = supervisors.remove(0).join().expect("supervisor panicked")?;
    turns[1].send(())?;
    let second = supervisors.remove(0).join().expect("supervisor panicked")?;
    let status = Store::open(&database)?.job("periodic.example")?;
    let effect_count = fs::read_to_string(effects)?.lines().count();
    Ok((first, second, status, effect_count, now))
}

#[test]
fn stale_two_supervisor_snapshot_after_success_is_not_claimed() -> Result<()> {
    let (first, second, status, effect_count, now) = two_supervisor_stale_due_snapshot("success")?;
    ensure!(matches!(first, RunResult::Succeeded));
    ensure!(matches!(second, RunResult::NotDue));
    ensure!(status.due_generation == 2 && status.retry_count == 0);
    ensure!(status.next_due_ms.is_some_and(|due_ms| due_ms > now));
    ensure!(effect_count == 1);
    Ok(())
}

#[test]
fn stale_two_supervisor_snapshot_during_failure_backoff_is_not_claimed() -> Result<()> {
    let (first, second, status, effect_count, now) = two_supervisor_stale_due_snapshot("failed")?;
    ensure!(matches!(first, RunResult::Failed));
    ensure!(matches!(second, RunResult::NotDue));
    ensure!(status.due_generation == 1 && status.retry_count == 1);
    ensure!(status.next_due_ms.is_some_and(|due_ms| due_ms > now));
    ensure!(effect_count == 1);
    Ok(())
}

#[test]
fn unknown_external_effect_is_not_repeated() -> Result<()> {
    let (temp, script, mut config) = setup()?;
    config.jobs[0] = job(&script, "unknown");
    let state = temp.path().join("state");
    let mut store = Store::open(&state.join("control-plane.sqlite3"))?;
    let now = now_ms()?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    engine.initialize(now)?;
    ensure!(matches!(
        engine.run_job("periodic.example", None, now)?,
        RunResult::Unknown
    ));
    ensure!(matches!(
        engine.run_job("periodic.example", None, now + 60_000)?,
        RunResult::Unknown
    ));
    let effects = fs::read_dir(state.join("attempts"))?
        .filter_map(Result::ok)
        .filter(|entry| entry.path().extension().is_some_and(|ext| ext == "effect"))
        .collect::<Vec<_>>();
    ensure!(effects.len() == 1);
    ensure!(fs::read_to_string(effects[0].path())?.lines().count() == 1);
    Ok(())
}

#[test]
fn killed_supervisor_recovers_durable_receipt_without_rerun() -> Result<()> {
    let (temp, script, mut config) = setup()?;
    config.jobs[0] = job(&script, "sleep");
    let state = temp.path().join("state");
    let config_path = temp.path().join("config.toml");
    fs::write(&config_path, toml::to_string(&config)?)?;
    let binary = env!("CARGO_BIN_EXE_amh-external");
    let mut child = Command::new(binary)
        .args([
            "--config",
            config_path.to_str().context("config path is not UTF-8")?,
            "--state",
            state.to_str().context("state path is not UTF-8")?,
            "job",
            "run",
            "periodic.example",
        ])
        .spawn()?;
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        let receipt_exists = state
            .join("attempts")
            .read_dir()
            .ok()
            .into_iter()
            .flatten()
            .filter_map(Result::ok)
            .any(|entry| {
                entry.path().extension().is_some_and(|ext| ext == "json")
                    && entry.file_name().to_string_lossy().contains("receipt")
            });
        if receipt_exists {
            break;
        }
        ensure!(Instant::now() < deadline, "adapter did not write receipt");
        thread::sleep(Duration::from_millis(10));
    }
    child.kill()?;
    child.wait()?;
    thread::sleep(Duration::from_millis(2_100));
    fs::remove_file(&script)?;

    let future = now_ms()?.saturating_add(60_000);
    let mut store = Store::open(&state.join("control-plane.sqlite3"))?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    engine.initialize(future)?;
    let recovered = engine.store.job("periodic.example")?;
    ensure!(recovered.due_generation == 2);
    ensure!(recovered.last_state == "succeeded");
    Ok(())
}

#[test]
fn killed_resident_reconcile_cannot_observe_new_generation() -> Result<()> {
    let (temp, _script, mut config) = setup()?;
    config.residents[0].reconcile_argv[1] = "sleep".to_owned();
    let state = temp.path().join("state");
    let config_path = temp.path().join("config.toml");
    fs::write(&config_path, toml::to_string(&config)?)?;
    let binary = env!("CARGO_BIN_EXE_amh-external");
    let mut child = Command::new(binary)
        .args([
            "--config",
            config_path.to_str().context("config path is not UTF-8")?,
            "--state",
            state.to_str().context("state path is not UTF-8")?,
            "resident",
            "reconcile",
            "human-contact",
            "--force",
        ])
        .spawn()?;
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        let receipt_exists = state
            .join("residents")
            .read_dir()
            .ok()
            .into_iter()
            .flatten()
            .filter_map(Result::ok)
            .any(|entry| entry.file_name().to_string_lossy().contains("receipt"));
        if receipt_exists {
            break;
        }
        ensure!(
            Instant::now() < deadline,
            "resident adapter did not write receipt"
        );
        thread::sleep(Duration::from_millis(10));
    }
    child.kill()?;
    child.wait()?;
    thread::sleep(Duration::from_millis(2_100));

    config.generation = 2;
    let future = now_ms()?.saturating_add(60_000);
    let mut store = Store::open(&state.join("control-plane.sqlite3"))?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    engine.initialize(future)?;
    let status = engine.store.resident("human-contact")?;
    ensure!(status.observed_state == "pending");
    ensure!(status.observed_generation.is_none());
    ensure!(status.desired_generation == 2);
    Ok(())
}

#[test]
fn concurrent_route_commit_returns_one_preserved_decision() -> Result<()> {
    let (temp, _script, config) = setup()?;
    let state = temp.path().join("state");
    let database = state.join("control-plane.sqlite3");
    let now = now_ms()?;
    {
        let mut store = Store::open(&database)?;
        let mut engine = Engine {
            config: &config,
            store: &mut store,
            state_dir: &state,
        };
        engine.initialize(now)?;
        ensure!(matches!(
            engine.reconcile_resident("human-contact", true, now)?,
            ReconcileResult::Healthy
        ));
    }
    let barrier = Arc::new(Barrier::new(2));
    let mut threads = Vec::new();
    for explicit in [None, Some("main".to_owned())] {
        let barrier = Arc::clone(&barrier);
        let database = database.clone();
        let config = config.clone();
        threads.push(thread::spawn(move || -> Result<String> {
            let mut store = Store::open(&database)?;
            barrier.wait();
            Ok(store
                .commit_route(&config, "same-source", explicit.as_deref(), now)?
                .selected_agent)
        }));
    }
    let selected = threads
        .into_iter()
        .map(|thread| thread.join().expect("route thread panicked"))
        .collect::<Result<Vec<_>>>()?;
    ensure!(selected[0] == selected[1]);
    Ok(())
}

#[test]
fn new_config_generation_reopens_exhausted_job_and_resident() -> Result<()> {
    let (temp, script, mut config) = setup()?;
    config.jobs[0] = job(&script, "failed");
    config.residents[0].reconcile_argv[1] = "failed".to_owned();
    let state = temp.path().join("state");
    let database = state.join("control-plane.sqlite3");
    let now = now_ms()?;
    {
        let mut store = Store::open(&database)?;
        let mut engine = Engine {
            config: &config,
            store: &mut store,
            state_dir: &state,
        };
        engine.initialize(now)?;
        let mut due_ms = now;
        for attempt in 0..4 {
            ensure!(matches!(
                engine.run_job("periodic.example", None, due_ms)?,
                RunResult::Failed
            ));
            due_ms = engine
                .store
                .job("periodic.example")?
                .next_due_ms
                .context("failed job has no retry due time")?;
            ensure!(matches!(
                engine.reconcile_resident("human-contact", true, now + attempt)?,
                ReconcileResult::Failed
            ));
        }
        ensure!(matches!(
            engine.run_job("periodic.example", None, due_ms)?,
            RunResult::RetryExhausted
        ));
        ensure!(matches!(
            engine.reconcile_resident("human-contact", true, now + 5)?,
            ReconcileResult::RetryExhausted
        ));
    }

    config.generation = 2;
    config.jobs[0] = job(&script, "success");
    config.residents[0].reconcile_argv[1] = "resident".to_owned();
    let mut store = Store::open(&database)?;
    store.sync_config(&config, now + 16_000)?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    ensure!(matches!(
        engine.run_job("periodic.example", None, now + 16_000)?,
        RunResult::Succeeded
    ));
    ensure!(matches!(
        engine.reconcile_resident("human-contact", true, now + 10)?,
        ReconcileResult::Healthy
    ));
    Ok(())
}

#[test]
fn late_resident_receipt_cannot_overwrite_unknown() -> Result<()> {
    let (temp, script, config) = setup()?;
    let database = temp.path().join("state.sqlite3");
    let now = now_ms()?;
    let mut store = initialized_store(&database, &config, now)?;
    let resident = resident(&script, "human-contact");
    let attempt = match store.claim_resident(
        &config,
        &resident,
        "request-late",
        "attempt-late",
        now,
        now + 1,
        true,
    )? {
        ResidentClaim::Started(attempt) => attempt,
        other => anyhow::bail!("unexpected resident claim: {other:?}"),
    };
    let mut second = Store::open(&database)?;
    second.mark_resident_unknown(
        "human-contact",
        "attempt-late",
        now + 2,
        "expired_by_other_supervisor",
    )?;
    let receipt = ResidentReceipt {
        schema: "amh.external.resident-receipt/v1".to_owned(),
        agent_id: "human-contact".to_owned(),
        request_id: "request-late".to_owned(),
        attempt_id: "attempt-late".to_owned(),
        outcome: ReceiptOutcome::Succeeded,
        observed_binding: "late-binding".to_owned(),
        healthy: true,
    };
    ensure!(!store.finish_resident(&resident, &attempt, &receipt, &"1".repeat(64), now + 3,)?);
    ensure!(store.resident("human-contact")?.observed_state == "unknown");
    Ok(())
}

#[test]
fn new_generation_preserves_resident_unknown_until_resolution() -> Result<()> {
    let (temp, script, mut config) = setup()?;
    let database = temp.path().join("state.sqlite3");
    let now = now_ms()?;
    let mut store = initialized_store(&database, &config, now)?;
    let resident = resident(&script, "human-contact");
    let attempt = match store.claim_resident(
        &config,
        &resident,
        "request-unknown",
        "attempt-unknown",
        now,
        now + 1,
        true,
    )? {
        ResidentClaim::Started(attempt) => attempt,
        other => anyhow::bail!("unexpected resident claim: {other:?}"),
    };
    ensure!(store.mark_resident_unknown(
        "human-contact",
        &attempt.attempt_id,
        now + 2,
        "effect_unknown",
    )?);
    config.generation = 2;
    store.sync_config(&config, now + 3)?;
    ensure!(store.resident("human-contact")?.observed_state == "unknown");
    let state = temp.path().join("runtime");
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    ensure!(matches!(
        engine.reconcile_resident("human-contact", true, now + 4)?,
        ReconcileResult::Unknown
    ));
    Ok(())
}

#[test]
fn stale_markers_cannot_overwrite_completed_job_or_resident() -> Result<()> {
    let (temp, script, config) = setup()?;
    let database = temp.path().join("state.sqlite3");
    let now = now_ms()?;
    let mut store = initialized_store(&database, &config, now)?;
    let job = job(&script, "success");
    let attempt = match store.claim_job(
        &config,
        &job,
        1,
        "request-complete",
        "attempt-complete",
        now,
        now + 1,
    )? {
        Claim::Started(attempt) => attempt,
        other => anyhow::bail!("unexpected job claim: {other:?}"),
    };
    let receipt = JobReceipt {
        schema: "example.receipt/v1".to_owned(),
        job_id: job.id.clone(),
        request_id: attempt.request_id.clone(),
        attempt_id: attempt.attempt_id.clone(),
        outcome: ReceiptOutcome::Succeeded,
        result_sha256: "1".repeat(64),
    };
    store.finish_job(
        &job,
        &attempt,
        ReceiptOutcome::Succeeded,
        &receipt,
        now + 2,
        Some(0),
        &"2".repeat(64),
        &"2".repeat(64),
    )?;
    let mut second = Store::open(&database)?;
    ensure!(!second.mark_job_unknown(
        &job.id,
        &attempt.attempt_id,
        now + 3,
        "late_stale_marker",
    )?);
    ensure!(second.job(&job.id)?.last_state == "succeeded");

    let resident = resident(&script, "human-contact");
    let resident_attempt = match store.claim_resident(
        &config,
        &resident,
        "resident-request-complete",
        "resident-attempt-complete",
        now,
        now + 1,
        true,
    )? {
        ResidentClaim::Started(attempt) => attempt,
        other => anyhow::bail!("unexpected resident claim: {other:?}"),
    };
    let resident_receipt = ResidentReceipt {
        schema: "amh.external.resident-receipt/v1".to_owned(),
        agent_id: resident.id.clone(),
        request_id: resident_attempt.request_id.clone(),
        attempt_id: resident_attempt.attempt_id.clone(),
        outcome: ReceiptOutcome::Succeeded,
        observed_binding: "binding".to_owned(),
        healthy: true,
    };
    ensure!(store.finish_resident(
        &resident,
        &resident_attempt,
        &resident_receipt,
        &"3".repeat(64),
        now + 2,
    )?);
    ensure!(!second.mark_resident_unknown(
        &resident.id,
        &resident_attempt.attempt_id,
        now + 3,
        "late_stale_marker",
    )?);
    ensure!(second.resident(&resident.id)?.observed_state == "healthy");
    Ok(())
}

#[test]
fn concurrent_fresh_migrations_are_idempotent() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let database = temp.path().join("state.sqlite3");
    let barrier = Arc::new(Barrier::new(2));
    let mut threads = Vec::new();
    for _ in 0..2 {
        let database = database.clone();
        let barrier = Arc::clone(&barrier);
        threads.push(thread::spawn(move || -> Result<u32> {
            let mut store = Store::open(&database)?;
            barrier.wait();
            store.migrate_up(now_ms()?)?;
            store.schema_version()
        }));
    }
    for thread in threads {
        ensure!(thread.join().expect("migration thread panicked")? == 1);
    }
    Ok(())
}

#[test]
fn stale_supervisor_cannot_run_or_downgrade_new_config() -> Result<()> {
    let (temp, _script, old_config) = setup()?;
    let mut new_config = old_config.clone();
    new_config.generation = 2;
    new_config.residents[0].provider_agent_ref = "provider-human-contact-v2".to_owned();
    let state = temp.path().join("state");
    let database = state.join("control-plane.sqlite3");
    let now = now_ms()?;
    let mut old_store = initialized_store(&database, &old_config, now)?;
    let mut new_store = Store::open(&database)?;
    new_store.sync_config(&new_config, now + 1)?;

    ensure!(old_store.sync_config(&old_config, now + 2).is_err());
    let mut old_engine = Engine {
        config: &old_config,
        store: &mut old_store,
        state_dir: &state,
    };
    ensure!(
        old_engine
            .run_job("periodic.example", None, now + 2)
            .is_err()
    );
    ensure!(
        old_engine
            .reconcile_resident("human-contact", true, now + 2)
            .is_err()
    );
    ensure!(
        old_engine
            .store
            .commit_route(&old_config, "stale-source", Some("main"), now + 2)
            .is_err()
    );
    ensure!(old_engine.store.route("stale-source")?.is_none());
    Ok(())
}

#[test]
fn same_generation_different_config_cannot_claim() -> Result<()> {
    let (temp, _script, durable_config) = setup()?;
    let mut impostor = durable_config.clone();
    impostor.jobs[0].argv[1] = "unknown".to_owned();
    impostor.residents[0].provider_agent_ref = "different-provider-ref".to_owned();
    impostor.validate()?;
    let state = temp.path().join("state");
    let database = state.join("control-plane.sqlite3");
    let now = now_ms()?;
    let mut store = initialized_store(&database, &durable_config, now)?;
    let mut engine = Engine {
        config: &impostor,
        store: &mut store,
        state_dir: &state,
    };
    ensure!(engine.run_job("periodic.example", None, now).is_err());
    ensure!(
        engine
            .reconcile_resident("human-contact", true, now)
            .is_err()
    );
    ensure!(engine.store.job("periodic.example")?.last_state == "never");
    ensure!(engine.store.resident("human-contact")?.observed_state == "absent");
    Ok(())
}

#[test]
fn validation_rejects_relative_job_executable() -> Result<()> {
    let (_temp, _script, mut config) = setup()?;
    config.jobs[0].argv[0] = "relative-adapter".to_owned();
    ensure!(config.validate().is_err());
    Ok(())
}

#[test]
fn stale_job_receipts_reconcile_when_disabled_or_removed() -> Result<()> {
    for remove in [false, true] {
        let (temp, _script, old_config) = setup()?;
        let state = temp.path().join("state");
        let database = state.join("control-plane.sqlite3");
        fs::create_dir_all(&state)?;
        let now = now_ms()?;
        let mut store = initialized_store(&database, &old_config, now)?;
        let old_job = old_config.job("periodic.example")?;
        let attempt = match store.claim_job(
            &old_config,
            old_job,
            1,
            "stale-request",
            "stale-attempt",
            now,
            now + 1,
        )? {
            Claim::Started(attempt) => attempt,
            other => anyhow::bail!("unexpected job claim: {other:?}"),
        };
        let attempts = state.join("attempts");
        fs::create_dir_all(&attempts)?;
        let receipt_path = attempts.join(format!("{}.receipt.json", attempt.attempt_id));
        let receipt = JobReceipt {
            schema: attempt.result_schema.clone(),
            job_id: old_job.id.clone(),
            request_id: attempt.request_id.clone(),
            attempt_id: attempt.attempt_id.clone(),
            outcome: ReceiptOutcome::Succeeded,
            result_sha256: "1".repeat(64),
        };
        fs::write(&receipt_path, serde_json::to_vec(&receipt)?)?;
        let mut permissions = fs::metadata(&receipt_path)?.permissions();
        permissions.set_mode(0o600);
        fs::set_permissions(&receipt_path, permissions)?;

        let mut new_config = old_config.clone();
        new_config.generation = 2;
        if remove {
            new_config.jobs.clear();
        } else {
            new_config.jobs[0].enabled = false;
        }
        let mut engine = Engine {
            config: &new_config,
            store: &mut store,
            state_dir: &state,
        };
        engine.initialize(now + 2)?;
        let status = engine.store.job("periodic.example")?;
        ensure!(!status.enabled);
        ensure!(status.open_request_id.is_none());
        ensure!(status.last_state == if remove { "succeeded" } else { "pending" });
        ensure!(!receipt_path.exists());
    }
    Ok(())
}

#[test]
fn known_pre_spawn_failures_back_off_and_remove_artifacts() -> Result<()> {
    let (temp, script, mut config) = setup()?;
    let invalid = temp.path().join("invalid-executable");
    fs::write(&invalid, b"not an executable format")?;
    let mut permissions = fs::metadata(&invalid)?.permissions();
    permissions.set_mode(0o700);
    fs::set_permissions(&invalid, permissions)?;
    config.jobs[0].argv = vec![temp.path().join("missing-executable").display().to_string()];
    let mut healthy_job = job(&script, "success");
    healthy_job.id = "periodic.healthy".to_owned();
    config.jobs.push(healthy_job);
    config.residents[0].reconcile_argv = vec![invalid.display().to_string()];
    config.validate()?;
    let state = temp.path().join("state");
    let mut store = Store::open(&state.join("control-plane.sqlite3"))?;
    let now = now_ms()?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    engine.initialize(now)?;
    let job_results = engine.run_due(now)?;
    ensure!(
        job_results
            .iter()
            .any(|(id, result)| id == "periodic.example" && matches!(result, RunResult::Failed))
    );
    ensure!(
        job_results
            .iter()
            .any(|(id, result)| id == "periodic.healthy" && matches!(result, RunResult::Succeeded))
    );
    let job = engine.store.job("periodic.example")?;
    ensure!(job.last_state == "failed");
    ensure!(job.retry_count == 1);
    ensure!(job.next_due_ms.is_some_and(|due| due > now));
    ensure!(fs::read_dir(state.join("attempts"))?.next().is_none());
    let resident_results = engine.reconcile_all(true, now)?;
    ensure!(
        resident_results
            .iter()
            .any(|(id, result)| id == "human-contact" && matches!(result, ReconcileResult::Failed))
    );
    ensure!(
        resident_results
            .iter()
            .any(|(id, result)| id == "main" && matches!(result, ReconcileResult::Healthy))
    );
    let resident = engine.store.resident("human-contact")?;
    ensure!(resident.observed_state == "failed");
    ensure!(resident.retry_count == 1);
    ensure!(resident.next_reconcile_ms.is_some_and(|due| due > now));
    ensure!(fs::read_dir(state.join("residents"))?.next().is_none());
    Ok(())
}

#[test]
fn stale_resident_failure_does_not_consume_new_generation_retry() -> Result<()> {
    let (temp, script, old_config) = setup()?;
    let mut new_config = old_config.clone();
    new_config.generation = 2;
    new_config.residents[0].restart.max_attempts = 1;
    let database = temp.path().join("state.sqlite3");
    let now = now_ms()?;
    let mut store = initialized_store(&database, &old_config, now)?;
    let old_resident = resident(&script, "human-contact");
    let old_attempt = match store.claim_resident(
        &old_config,
        &old_resident,
        "old-request",
        "old-attempt",
        now,
        now + 10,
        true,
    )? {
        ResidentClaim::Started(attempt) => attempt,
        other => anyhow::bail!("unexpected resident claim: {other:?}"),
    };
    store.sync_config(&new_config, now + 1)?;
    let failed = ResidentReceipt {
        schema: "amh.external.resident-receipt/v1".to_owned(),
        agent_id: old_resident.id.clone(),
        request_id: old_attempt.request_id.clone(),
        attempt_id: old_attempt.attempt_id.clone(),
        outcome: ReceiptOutcome::Failed,
        observed_binding: "old-failed-binding".to_owned(),
        healthy: false,
    };
    ensure!(store.finish_resident(
        &old_resident,
        &old_attempt,
        &failed,
        &"4".repeat(64),
        now + 2,
    )?);
    let status = store.resident("human-contact")?;
    ensure!(status.retry_count == 0 && status.observed_state == "pending");
    let new_resident = new_config.resident("human-contact")?;
    ensure!(matches!(
        store.claim_resident(
            &new_config,
            new_resident,
            "new-request",
            "new-attempt",
            now + 3,
            now + 13,
            true,
        )?,
        ResidentClaim::Started(_)
    ));
    Ok(())
}

#[test]
fn stale_unknown_resolution_only_unblocks_new_generation() -> Result<()> {
    let (temp, script, old_config) = setup()?;
    let mut new_config = old_config.clone();
    new_config.generation = 2;
    let database = temp.path().join("state.sqlite3");
    let now = now_ms()?;
    let mut store = initialized_store(&database, &old_config, now)?;
    let job = job(&script, "success");
    let job_attempt = match store.claim_job(
        &old_config,
        &job,
        1,
        "old-job-request",
        "old-job-attempt",
        now,
        now + 1,
    )? {
        Claim::Started(attempt) => attempt,
        other => anyhow::bail!("unexpected job claim: {other:?}"),
    };
    ensure!(store.mark_job_unknown(&job.id, &job_attempt.attempt_id, now + 2, "old_unknown",)?);
    let resident = resident(&script, "human-contact");
    let resident_attempt = match store.claim_resident(
        &old_config,
        &resident,
        "old-resident-request",
        "old-resident-attempt",
        now,
        now + 1,
        true,
    )? {
        ResidentClaim::Started(attempt) => attempt,
        other => anyhow::bail!("unexpected resident claim: {other:?}"),
    };
    ensure!(store.mark_resident_unknown(
        &resident.id,
        &resident_attempt.attempt_id,
        now + 2,
        "old_unknown",
    )?);
    store.sync_config(&new_config, now + 3)?;
    store.resolve_job_unknown(
        &new_config,
        new_config.job(&job.id)?,
        &job_attempt.request_id,
        true,
        now + 4,
    )?;
    store.resolve_resident_unknown(
        &new_config,
        new_config.resident(&resident.id)?,
        &resident_attempt.request_id,
        true,
        now + 4,
    )?;
    let job_status = store.job(&job.id)?;
    ensure!(job_status.last_state == "pending" && job_status.due_generation == 1);
    let resident_status = store.resident(&resident.id)?;
    ensure!(resident_status.observed_state == "pending");
    ensure!(resident_status.observed_generation.is_none());
    Ok(())
}

#[test]
fn migration_commands_do_not_require_runtime_config() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let state = temp.path().join("state");
    let binary = env!("CARGO_BIN_EXE_amh-external");
    let output = Command::new(binary)
        .args([
            "--state",
            state.to_str().context("state path is not UTF-8")?,
            "migrate",
            "status",
        ])
        .output()?;
    ensure!(output.status.success());
    ensure!(String::from_utf8(output.stdout)?.trim() == "0");
    Ok(())
}

#[test]
fn human_mail_fallback_must_be_always_present() -> Result<()> {
    let (_temp, _script, mut config) = setup()?;
    config.residents[1].presence = Presence::OnDemand;
    ensure!(config.validate().is_err());
    Ok(())
}

#[test]
fn new_generation_invalidates_dependency_success() -> Result<()> {
    let (temp, script, mut config) = setup()?;
    config.jobs[0].id = "prerequisite".to_owned();
    let mut dependent = job(&script, "success");
    dependent.id = "dependent".to_owned();
    dependent.dependencies = vec!["prerequisite".to_owned()];
    config.jobs.push(dependent);
    config.validate()?;
    let state = temp.path().join("state");
    let database = state.join("control-plane.sqlite3");
    let now = now_ms()?;
    {
        let mut store = Store::open(&database)?;
        let mut engine = Engine {
            config: &config,
            store: &mut store,
            state_dir: &state,
        };
        engine.initialize(now)?;
        ensure!(matches!(
            engine.run_job("prerequisite", None, now)?,
            RunResult::Succeeded
        ));
    }
    config.generation = 2;
    let mut store = Store::open(&database)?;
    store.sync_config(&config, now + 1)?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    ensure!(matches!(
        engine.run_job("dependent", None, now + 1)?,
        RunResult::DependenciesPending
    ));
    Ok(())
}

#[test]
fn resident_removal_requires_observed_stop() -> Result<()> {
    let (temp, script, mut config) = setup()?;
    let mut removable = resident(&script, "removable-worker");
    removable.role = "worker".to_owned();
    config.residents.push(removable);
    config.validate()?;
    let state = temp.path().join("state");
    let database = state.join("control-plane.sqlite3");
    let now = now_ms()?;
    let mut store = Store::open(&database)?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    engine.initialize(now)?;

    let mut disabled = config.clone();
    disabled.generation = 2;
    disabled
        .residents
        .iter_mut()
        .find(|resident| resident.id == "removable-worker")
        .context("removable resident missing")?
        .enabled = false;
    engine.store.sync_config(&disabled, now + 1)?;
    let mut removed = disabled.clone();
    removed.generation = 3;
    removed
        .residents
        .retain(|resident| resident.id != "removable-worker");
    ensure!(engine.store.sync_config(&removed, now + 2).is_err());

    let mut disabled_engine = Engine {
        config: &disabled,
        store: engine.store,
        state_dir: &state,
    };
    ensure!(matches!(
        disabled_engine.reconcile_resident("removable-worker", true, now + 2)?,
        ReconcileResult::Absent
    ));
    disabled_engine.store.sync_config(&removed, now + 3)?;
    Ok(())
}

#[test]
fn resident_observation_and_human_route_are_durable() -> Result<()> {
    let (temp, _script, config) = setup()?;
    let state = temp.path().join("state");
    let mut store = Store::open(&state.join("control-plane.sqlite3"))?;
    let now = now_ms()?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &state,
    };
    engine.initialize(now)?;
    ensure!(matches!(
        engine.reconcile_resident("main", true, now)?,
        ReconcileResult::Healthy
    ));
    let fallback = engine
        .store
        .commit_route(&config, "opaque-source-fallback", None, now)?;
    ensure!(fallback.selected_agent == "main" && fallback.reason == "precommit_fallback");
    ensure!(matches!(
        engine.reconcile_resident("human-contact", true, now)?,
        ReconcileResult::Healthy
    ));
    let route = engine
        .store
        .commit_route(&config, "opaque-source-1", None, now)?;
    ensure!(route.selected_agent == "human-contact" && route.reason == "configured_default");
    engine
        .store
        .record_delivery("opaque-source-1", "delivery-receipt-1")?;
    let repeated = engine
        .store
        .commit_route(&config, "opaque-source-1", Some("main"), now + 1)?;
    ensure!(repeated.selected_agent == "human-contact");
    ensure!(repeated.delivery_receipt.as_deref() == Some("delivery-receipt-1"));
    let observed = engine.store.resident("human-contact")?;
    ensure!(observed.observed_state == "healthy");
    ensure!(observed.observed_binding_sha256.is_some());
    Ok(())
}

#[test]
fn migration_rolls_back_to_empty_schema() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let mut store = Store::open(&temp.path().join("state.sqlite3"))?;
    ensure!(store.schema_version()? == 0);
    store.migrate_up(now_ms()?)?;
    ensure!(store.schema_version()? == 1);
    store.migrate_down()?;
    ensure!(store.schema_version()? == 0);
    Ok(())
}

#[test]
fn killed_uncommitted_migration_leaves_no_partial_schema() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let database = temp.path().join("state.sqlite3");
    let ready = temp.path().join("ready");
    let code = r#"import pathlib, sqlite3, sys, time
connection = sqlite3.connect(sys.argv[1])
connection.execute("BEGIN IMMEDIATE")
connection.execute("CREATE TABLE schema_meta(version INTEGER PRIMARY KEY, applied_ms INTEGER NOT NULL)")
pathlib.Path(sys.argv[2]).write_text("ready")
time.sleep(30)
"#;
    let mut child = Command::new("/usr/bin/python3")
        .args([
            "-c",
            code,
            database.to_str().context("database path is not UTF-8")?,
            ready.to_str().context("ready path is not UTF-8")?,
        ])
        .spawn()?;
    let deadline = Instant::now() + Duration::from_secs(5);
    while !ready.is_file() {
        ensure!(
            Instant::now() < deadline,
            "migration process did not enter transaction"
        );
        thread::sleep(Duration::from_millis(10));
    }
    child.kill()?;
    child.wait()?;

    let mut store = Store::open(&database)?;
    ensure!(store.schema_version()? == 0);
    store.migrate_up(now_ms()?)?;
    ensure!(store.schema_version()? == 1);
    Ok(())
}
