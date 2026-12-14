//! Offline projection, not an Operator or an admission/settlement API. The input
//! is a join of independently collected facts for ONE release. The caller must
//! supply the original PG intent, fenced Operator trace, SCM and Session 1 reads.
//! No evidence here authorizes mutation or establishes a unique PG writer.
use super::{decide, DispatcherAction, EffectSnapshot, ReceiptStanding};
use crate::runtime::{
    runtime_release_effect_id, runtime_release_request_identity_digest,
    types::{is_sha256_digest, validate_logical_id},
    ReleaseStateContract, RuntimeNodeIdentity, RuntimeNodePlatform, RuntimeReleaseRequest,
};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Debug, Copy, Clone, Eq, PartialEq, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
enum Service {
    OldAuto,
    /// Disabled, stopped and prior process exited, not merely stop requested.
    OldStopped,
    NewStopped,
    NewManual,
    NewAuto,
}

// [Runtime, Broker]. Stop dependents first. Both must be down before changing
// either image. Start the dependency first, and restore Auto only after health.
const PATH: [[Service; 2]; 9] = {
    use Service::*;
    [
        [OldAuto, OldAuto],
        [OldStopped, OldAuto],
        [OldStopped, OldStopped],
        [NewStopped, OldStopped],
        [NewStopped, NewStopped],
        [NewStopped, NewManual],
        [NewManual, NewManual],
        [NewManual, NewAuto],
        [NewAuto, NewAuto],
    ]
};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
enum Operator {
    Unclaimed,
    Draining,
    /// Continuous original claim; drain complete, admission fenced, preimage saved.
    Fenced,
    /// Same fence, plus independent positive health for the staged pair.
    Healthy,
    /// Lost ACK, lost fence or uncertain ownership. Never resume from a prefix.
    Interrupted,
}

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Target {
    runtime_service: String,
    broker_service: String,
    node_id: String,
    // Only known after the independent canary has been admitted.
    job_id: Option<String>,
    attempt_id: Option<String>,
}

#[derive(PartialEq, Eq, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Instance {
    service: String,
    pid: std::num::NonZeroU32,
    start_utc_ticks: std::num::NonZeroU64,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Live {
    runtime: Instance,
    broker: Instance,
}

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Pair {
    source_commit: String,
    manifest_sha256: String,
    runtime: Instance,
    broker: Instance,
}

// Wire shape of windows-native-runtime-pg-acceptance PgSession1Readback.
// The original reader owns the launcher, listener, image, account, dependency,
// fresh Job and artifact checks. A bare SCM Running observation is insufficient.
#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Readback {
    schema_version: u32,
    mode: String,
    node: RuntimeNodeIdentity,
    job_id: String,
    attempt_id: String,
    stdout_digest: String,
    pg_projection_qualified: bool,
    session1_artifact_qualified: bool,
    unique_writer_qualified: bool,
    cutover_accepted: bool,
    service_pair: Pair,
}

/// Windows-specific descriptor for the *existing* V1 candidate digest. Not the
/// builder manifest; introducing this projection does not publish a candidate.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct WindowsDeploymentManifest {
    schema_version: u32,
    kind: String,
    commit: String,
    repository_commit: String,
    runtime_tree: String,
    windows_archive_sha256: String,
    windows_builder_manifest_sha256: String,
}

/// Exact sourceBinding shape from the existing Stage helper.
#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct StagedSourceBinding {
    schema_version: u32,
    repository_commit: String,
    owner_commit: String,
    runtime_tree: String,
    builder_manifest_sha256: String,
    dispatch_authorized: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct WindowsSourceEvidence {
    /// From the immutable PG execution plan, not current Workspace HEAD.
    workspace_source_revision: String,
    /// Exact UTF-8 candidate bytes, not a reserialization. The CLI limits the
    /// whole input to 64 KiB before parsing.
    deployment_manifest_json: String,
    /// Digest observed by the separate archive consumer. Not a signature.
    observed_archive_sha256: String,
    staged_source_binding: StagedSourceBinding,
}

fn lowercase_hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

impl WindowsSourceEvidence {
    fn qualify(&self, request: &RuntimeReleaseRequest) -> Option<WindowsDeploymentManifest> {
        let raw = self.deployment_manifest_json.as_bytes();
        if request.candidate_manifest_digest
            != format!("sha256:{}", hex::encode(Sha256::digest(raw)))
        {
            return None;
        }
        let d: WindowsDeploymentManifest = serde_json::from_slice(raw).ok()?;
        let s = &self.staged_source_binding;
        (d.schema_version == 1
            && d.kind == "ordivon.windows-pg-deployment-manifest"
            && s.schema_version == 1
            && !s.dispatch_authorized
            && lowercase_hex(&d.commit, 40)
            && lowercase_hex(&d.repository_commit, 40)
            && lowercase_hex(&d.runtime_tree, 40)
            && lowercase_hex(&d.windows_archive_sha256, 64)
            && lowercase_hex(&d.windows_builder_manifest_sha256, 64)
            && d.commit == request.commit
            && d.commit == s.owner_commit
            && d.repository_commit == s.repository_commit
            && d.repository_commit == self.workspace_source_revision
            && d.runtime_tree == s.runtime_tree
            && d.windows_archive_sha256 == self.observed_archive_sha256
            && d.windows_builder_manifest_sha256 == s.builder_manifest_sha256)
            .then_some(d)
    }
}

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Evidence {
    request: RuntimeReleaseRequest,
    effect_id: String,
    request_digest: String,
    effect: EffectSnapshot,
    operator: Operator,
    /// Distinct committed observations in order, not a list of requests.
    #[schemars(length(min = 1, max = 9))]
    trace: Vec<[Service; 2]>,
    target: Target,
    live: Option<Live>,
    readback: Option<Readback>,
    windows_source_evidence: Option<WindowsSourceEvidence>,
}

/// What evidence remains to be observed, never an instruction to execute.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum Obligation {
    Idle,
    RejectBinding,
    RejectTrace,
    RejectWitness,
    ReconcileOriginal,
    ObserveDispatch,
    WaitForFenceAndDrain,
    ObserveRuntimeStopped,
    ObserveBrokerStopped,
    ObserveRuntimeBound,
    ObserveBrokerBound,
    ObserveBrokerManual,
    ObserveRuntimeManual,
    VerifyHealth,
    ObserveBrokerAuto,
    ObserveRuntimeAuto,
    ReadConsumer,
    ReadReceipt,
    VerifySettlement,
    VerifyRestoration,
    VerifyNoEffect,
}

// The existing pair reader accepts only these SCM names for both roles.
fn reader_service_name(name: &str) -> bool {
    (1..=96).contains(&name.len())
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
}

impl Evidence {
    fn bound(&self) -> bool {
        let t = &self.target;
        let r = &self.request;
        ReleaseStateContract::validate_request(r).is_ok()
            && [&r.principal, &r.workspace_id, &t.node_id]
                .into_iter()
                .chain(t.job_id.iter())
                .chain(t.attempt_id.iter())
                .all(|id| validate_logical_id(id, "identity").is_ok())
            && t.job_id.is_some() == t.attempt_id.is_some()
            && reader_service_name(&t.runtime_service)
            && reader_service_name(&t.broker_service)
            && !t.runtime_service.eq_ignore_ascii_case(&t.broker_service)
            && runtime_release_effect_id(r) == self.effect_id
            && runtime_release_request_identity_digest(r).is_ok_and(|d| d == self.request_digest)
    }

    fn witnessed(&self, w: &Readback, windows: Option<&WindowsDeploymentManifest>) -> bool {
        let Some(live) = &self.live else { return false };
        let t = &self.target;
        let pair = &w.service_pair;
        // Existing same-identity traces retain the old narrow comparison;
        // distinct repo/owner or builder/deployment must use the typed join.
        let source_matches = match windows {
            Some(d) => {
                pair.source_commit == d.repository_commit
                    && pair.manifest_sha256 == d.windows_builder_manifest_sha256
            }
            None => {
                pair.source_commit == self.request.commit
                    && self
                        .request
                        .candidate_manifest_digest
                        .strip_prefix("sha256:")
                        == Some(&pair.manifest_sha256)
            }
        };
        w.schema_version == 1
            && w.mode == "PgSession1Readback"
            && w.node.native
            && w.node.platform == RuntimeNodePlatform::Windows
            && w.node.node_id == t.node_id
            && Some(&w.job_id) == t.job_id.as_ref()
            && Some(&w.attempt_id) == t.attempt_id.as_ref()
            && is_sha256_digest(&w.stdout_digest)
            && w.pg_projection_qualified
            && w.session1_artifact_qualified
            && !w.unique_writer_qualified
            && !w.cutover_accepted
            && source_matches
            && pair.runtime == live.runtime
            && pair.broker == live.broker
            && pair.runtime.service == t.runtime_service
            && pair.broker.service == t.broker_service
            && pair.runtime.pid != pair.broker.pid
    }

    pub fn inspect(&self) -> Obligation {
        use DispatcherAction as D;
        use Obligation::*;
        use Operator::*;
        if !self.bound() {
            return RejectBinding;
        }
        let windows = match &self.windows_source_evidence {
            None => None,
            Some(source) => match source.qualify(&self.request) {
                Some(manifest) => Some(manifest),
                None => return RejectBinding,
            },
        };
        let action = decide(self.effect);
        if action == D::Idle {
            return Idle;
        }
        if self.operator == Interrupted {
            return ReconcileOriginal;
        }
        let n = self.trace.len();
        if n == 0 || !PATH.starts_with(&self.trace) {
            return RejectTrace;
        }
        let original = n == 1 && self.readback.is_none();
        match action {
            D::Idle => Idle,
            D::ClaimAndDispatch if original && self.operator == Unclaimed => ObserveDispatch,
            D::SettleRolledBack if original => VerifyRestoration,
            D::SettleNotCommitted if original => VerifyNoEffect,
            D::SettleDeployed if n == PATH.len() && self.operator == Healthy => {
                self.consumer(true, windows.as_ref())
            }
            // ReconcileOnly is still the dispatcher verdict. The original
            // live Operator can observe its work, never claim a second time.
            D::ReconcileOnly
                if self.effect.dispatch_issued
                    && self.effect.reservation_active
                    && self.effect.receipt == ReceiptStanding::Unobserved =>
            {
                match (self.operator, n) {
                    (_, 1..=8) if self.readback.is_some() => RejectWitness,
                    (Draining, 1) => WaitForFenceAndDrain,
                    (Fenced, 1) => ObserveRuntimeStopped,
                    (Fenced, 2) => ObserveBrokerStopped,
                    (Fenced, 3) => ObserveRuntimeBound,
                    (Fenced, 4) => ObserveBrokerBound,
                    (Fenced, 5) => ObserveBrokerManual,
                    (Fenced, 6) => ObserveRuntimeManual,
                    (Fenced, 7) => VerifyHealth,
                    (Healthy, 7) => ObserveBrokerAuto,
                    (Healthy, 8) => ObserveRuntimeAuto,
                    (Healthy, 9) => self.consumer(false, windows.as_ref()),
                    _ => ReconcileOriginal,
                }
            }
            _ => ReconcileOriginal,
        }
    }

    fn consumer(&self, deployed: bool, windows: Option<&WindowsDeploymentManifest>) -> Obligation {
        use Obligation::*;
        match &self.readback {
            None => ReadConsumer,
            Some(w) if !self.witnessed(w, windows) => RejectWitness,
            Some(_) if deployed => VerifySettlement,
            Some(_) => ReadReceipt,
        }
    }
}
