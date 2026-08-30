use serde::{Deserialize, Serialize};

#[derive(Debug, Serialize)]
pub struct JobRequest<'a> {
    pub schema: &'a str,
    pub job_id: &'a str,
    pub request_id: &'a str,
    pub attempt_id: &'a str,
    pub fence_generation: i64,
    pub config_generation: u64,
    pub adapter_schema: &'a str,
    pub result_schema: &'a str,
    pub capabilities: &'a [String],
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct JobReceipt {
    pub schema: String,
    pub job_id: String,
    pub request_id: String,
    pub attempt_id: String,
    pub outcome: ReceiptOutcome,
    pub result_sha256: String,
}

#[derive(Debug, Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ReceiptOutcome {
    Succeeded,
    Failed,
}

impl ReceiptOutcome {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Succeeded => "succeeded",
            Self::Failed => "failed",
        }
    }
}

#[derive(Debug, Serialize)]
pub struct ResidentRequest<'a> {
    pub schema: &'a str,
    pub operation: &'a str,
    pub agent_id: &'a str,
    pub request_id: &'a str,
    pub attempt_id: &'a str,
    pub desired_generation: i64,
    pub enabled: bool,
    pub presence: &'a str,
    pub role: &'a str,
    pub owner: &'a str,
    pub provider: &'a str,
    pub provider_agent_ref: &'a str,
    pub prompt_ref: &'a str,
    pub prompt_sha256: &'a str,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ResidentReceipt {
    pub schema: String,
    pub agent_id: String,
    pub request_id: String,
    pub attempt_id: String,
    pub outcome: ReceiptOutcome,
    pub observed_binding: String,
    pub healthy: bool,
}
