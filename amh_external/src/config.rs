use std::{collections::HashSet, fs, path::Path};

use anyhow::{Context, Result, bail, ensure};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub generation: u64,
    #[serde(default)]
    pub jobs: Vec<JobConfig>,
    #[serde(default)]
    pub residents: Vec<ResidentConfig>,
    pub routing: RoutingConfig,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct JobConfig {
    pub id: String,
    #[serde(default = "yes")]
    pub enabled: bool,
    pub argv: Vec<String>,
    pub every_seconds: u64,
    pub timeout_seconds: u64,
    #[serde(default = "default_grace_seconds")]
    pub lease_grace_seconds: u64,
    pub adapter_schema: String,
    pub result_schema: String,
    #[serde(default)]
    pub capabilities: Vec<String>,
    #[serde(default)]
    pub dependencies: Vec<String>,
    pub executable_sha256: Option<String>,
    #[serde(default)]
    pub retry: RetryPolicy,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ResidentConfig {
    pub id: String,
    #[serde(default = "yes")]
    pub enabled: bool,
    pub presence: Presence,
    pub role: String,
    pub owner: String,
    pub provider: String,
    pub provider_agent_ref: String,
    pub reconcile_argv: Vec<String>,
    pub executable_sha256: Option<String>,
    pub prompt_ref: String,
    pub prompt_sha256: String,
    pub timeout_seconds: u64,
    pub health_interval_seconds: u64,
    #[serde(default)]
    pub restart: RetryPolicy,
}

#[derive(Debug, Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Presence {
    OnDemand,
    Always,
}

impl Presence {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::OnDemand => "on_demand",
            Self::Always => "always",
        }
    }
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct RoutingConfig {
    pub human_email: HumanEmailRouting,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct HumanEmailRouting {
    pub default_agent: String,
    pub fallback_agent: String,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct RetryPolicy {
    pub initial_seconds: u64,
    pub max_seconds: u64,
    pub max_attempts: u32,
}

impl Default for RetryPolicy {
    fn default() -> Self {
        Self {
            initial_seconds: 5,
            max_seconds: 300,
            max_attempts: 5,
        }
    }
}

impl RetryPolicy {
    pub fn delay_ms(&self, retry_count: u32) -> i64 {
        let shift = retry_count.saturating_sub(1).min(31);
        let seconds = self
            .initial_seconds
            .saturating_mul(1_u64 << shift)
            .min(self.max_seconds);
        i64::try_from(seconds.saturating_mul(1_000)).unwrap_or(i64::MAX)
    }
}

const fn yes() -> bool {
    true
}

const fn default_grace_seconds() -> u64 {
    30
}

impl Config {
    pub fn load(path: &Path) -> Result<Self> {
        let bytes = fs::read(path).with_context(|| format!("read config {}", path.display()))?;
        let text = std::str::from_utf8(&bytes).context("config is not UTF-8")?;
        let config: Self = toml::from_str(text).context("parse config TOML")?;
        config.validate()?;
        Ok(config)
    }

    pub fn validate(&self) -> Result<()> {
        ensure!(self.generation > 0, "config generation must be positive");
        let mut ids = HashSet::new();
        for job in &self.jobs {
            validate_id("job", &job.id)?;
            ensure!(ids.insert(job.id.as_str()), "duplicate job id `{}`", job.id);
            ensure!(!job.argv.is_empty(), "job `{}` argv is empty", job.id);
            ensure!(
                Path::new(&job.argv[0]).is_absolute(),
                "job `{}` executable must be an absolute path",
                job.id
            );
            ensure!(job.every_seconds > 0, "job `{}` interval is zero", job.id);
            ensure!(job.timeout_seconds > 0, "job `{}` timeout is zero", job.id);
            ensure!(
                !job.adapter_schema.is_empty(),
                "job `{}` adapter schema is empty",
                job.id
            );
            ensure!(
                !job.result_schema.is_empty(),
                "job `{}` result schema is empty",
                job.id
            );
            validate_retry(&job.id, &job.retry)?;
            if let Some(digest) = &job.executable_sha256 {
                validate_sha256("executable_sha256", digest)?;
            }
        }
        for job in &self.jobs {
            for dependency in &job.dependencies {
                ensure!(
                    ids.contains(dependency.as_str()),
                    "job `{}` has unknown dependency `{dependency}`",
                    job.id
                );
                ensure!(dependency != &job.id, "job `{}` depends on itself", job.id);
            }
        }

        let mut resident_ids = HashSet::new();
        for resident in &self.residents {
            validate_id("resident", &resident.id)?;
            ensure!(
                resident_ids.insert(resident.id.as_str()),
                "duplicate resident id `{}`",
                resident.id
            );
            ensure!(
                !resident.reconcile_argv.is_empty(),
                "resident `{}` reconcile argv is empty",
                resident.id
            );
            ensure!(
                Path::new(&resident.reconcile_argv[0]).is_absolute(),
                "resident `{}` executable must be an absolute path",
                resident.id
            );
            ensure!(
                resident.timeout_seconds > 0,
                "resident `{}` timeout is zero",
                resident.id
            );
            ensure!(
                resident.health_interval_seconds > 0,
                "resident `{}` health interval is zero",
                resident.id
            );
            ensure!(
                !resident.owner.is_empty(),
                "resident `{}` owner is empty",
                resident.id
            );
            ensure!(
                !resident.role.is_empty(),
                "resident `{}` role is empty",
                resident.id
            );
            ensure!(
                !resident.provider.is_empty(),
                "resident `{}` provider is empty",
                resident.id
            );
            ensure!(
                !resident.provider_agent_ref.is_empty(),
                "resident `{}` provider agent reference is empty",
                resident.id
            );
            ensure!(
                resident.provider != "tmux" || !resident.provider_agent_ref.starts_with('h'),
                "resident `{}` targets a Human-owned tmux session",
                resident.id
            );
            ensure!(
                !resident.prompt_ref.is_empty(),
                "resident `{}` prompt ref is empty",
                resident.id
            );
            validate_sha256("prompt_sha256", &resident.prompt_sha256)?;
            if let Some(digest) = &resident.executable_sha256 {
                validate_sha256("executable_sha256", digest)?;
            }
            validate_retry(&resident.id, &resident.restart)?;
        }
        self.validate_route_agent(
            "routing.human_email.default_agent",
            &self.routing.human_email.default_agent,
            true,
        )?;
        self.validate_route_agent(
            "routing.human_email.fallback_agent",
            &self.routing.human_email.fallback_agent,
            true,
        )?;
        self.validate_dependency_cycles()?;
        Ok(())
    }

    fn validate_dependency_cycles(&self) -> Result<()> {
        fn visit<'a>(
            config: &'a Config,
            id: &'a str,
            active: &mut HashSet<&'a str>,
            complete: &mut HashSet<&'a str>,
        ) -> Result<()> {
            if complete.contains(id) {
                return Ok(());
            }
            ensure!(active.insert(id), "job dependency cycle includes `{id}`");
            for dependency in &config.job(id)?.dependencies {
                visit(config, dependency, active, complete)?;
            }
            active.remove(id);
            complete.insert(id);
            Ok(())
        }
        let mut active = HashSet::new();
        let mut complete = HashSet::new();
        for job in &self.jobs {
            visit(self, &job.id, &mut active, &mut complete)?;
        }
        Ok(())
    }

    fn validate_route_agent(&self, field: &str, id: &str, require_always: bool) -> Result<()> {
        let resident = self
            .residents
            .iter()
            .find(|resident| resident.id == id)
            .with_context(|| format!("{field} names unknown resident `{id}`"))?;
        ensure!(resident.enabled, "{field} names disabled resident `{id}`");
        ensure!(
            resident.role == "manager",
            "{field} resident `{id}` is not a manager"
        );
        ensure!(
            resident.owner == "Human",
            "{field} resident `{id}` is not owned by the Human"
        );
        if require_always {
            ensure!(
                resident.presence == Presence::Always,
                "{field} resident `{id}` is not always-present"
            );
        }
        Ok(())
    }

    pub fn job(&self, id: &str) -> Result<&JobConfig> {
        self.jobs
            .iter()
            .find(|job| job.id == id)
            .with_context(|| format!("unknown job `{id}`"))
    }

    pub fn resident(&self, id: &str) -> Result<&ResidentConfig> {
        self.residents
            .iter()
            .find(|resident| resident.id == id)
            .with_context(|| format!("unknown resident `{id}`"))
    }
}

fn validate_id(kind: &str, id: &str) -> Result<()> {
    if id.is_empty()
        || !id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
    {
        bail!("{kind} id `{id}` contains unsupported characters");
    }
    Ok(())
}

fn validate_sha256(field: &str, digest: &str) -> Result<()> {
    ensure!(
        digest.len() == 64 && digest.bytes().all(|byte| byte.is_ascii_hexdigit()),
        "{field} must be a 64-character SHA-256 hex digest"
    );
    Ok(())
}

fn validate_retry(id: &str, retry: &RetryPolicy) -> Result<()> {
    ensure!(
        retry.initial_seconds > 0,
        "`{id}` retry initial interval is zero"
    );
    ensure!(
        retry.max_seconds >= retry.initial_seconds,
        "`{id}` retry maximum is below its initial interval"
    );
    ensure!(retry.max_attempts > 0, "`{id}` retry attempts is zero");
    Ok(())
}
