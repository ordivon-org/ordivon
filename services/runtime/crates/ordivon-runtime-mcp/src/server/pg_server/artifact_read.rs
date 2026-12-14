//! Current-attempt selection on the existing read-only Job projection.
use super::{ArtifactReadRequest, JobGetRequest, RuntimeJobInspection, ToolError};
use ordivon_runtime_core::{PgArtifactMatch, PgRuntime, RUNTIME_SCHEMA_VERSION};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

const MIN_TEXT_PAGE: u64 = char::MAX.len_utf8() as u64;
const MAX_PAGE: u64 = PgRuntime::MAX_ARTIFACT_READ_BYTES;

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct PgJobGet {
    #[serde(flatten)]
    base: JobGetRequest,
    artifact_read: Option<ReadGoal>,
}

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct ReadGoal {
    kind: Stream,
    #[schemars(range(min = MIN_TEXT_PAGE, max = MAX_PAGE))]
    max_bytes: u64,
}

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
enum Stream {
    Stdout,
    Stderr,
    ExecutionResult,
    ResourceReceipt,
    WorkspaceSourceObservation,
    NativeStopEvidence,
}

impl Stream {
    fn kind(&self) -> &'static str {
        match self {
            Self::Stdout => "stdout",
            Self::Stderr => "stderr",
            Self::ExecutionResult => "execution_result",
            Self::ResourceReceipt => "resource_receipt",
            Self::WorkspaceSourceObservation => "workspace_source_observation",
            Self::NativeStopEvidence => "native_stop_evidence",
        }
    }
}

#[derive(Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
#[schemars(rename = "RuntimeJobInspection")]
pub(super) struct PgInspection {
    #[serde(flatten)]
    inspection: RuntimeJobInspection,
    #[serde(skip_serializing_if = "Option::is_none")]
    #[schemars(extend("x-ordivon-if-non-null-input" = "artifactRead"))]
    artifact_read: Option<Selection>,
}

#[derive(Serialize, JsonSchema)]
#[serde(
    tag = "kind",
    rename_all = "camelCase",
    rename_all_fields = "camelCase",
    deny_unknown_fields
)]
enum Selection {
    Pending,
    Missing,
    Ambiguous,
    Proposed {
        attempt_id: String,
        retained_bytes: u64,
        truncated: bool,
        name: ReadTool,
        arguments: BoundRead,
    },
}

#[derive(Serialize, JsonSchema)]
enum ReadTool {
    #[serde(rename = "artifact.read")]
    ArtifactRead,
}

#[derive(Serialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
#[schemars(transform = pg_page)]
struct BoundRead {
    #[serde(flatten)]
    request: ArtifactReadRequest,
    #[schemars(regex(pattern = "^sha256:[a-fA-F0-9]{64}$"))]
    expected_digest: String,
}

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct PgRead {
    #[serde(flatten)]
    pub request: ArtifactReadRequest,
    #[serde(
        default,
        deserialize_with = "digest_if_present",
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(with = "String", regex(pattern = "^sha256:[a-fA-F0-9]{64}$"))]
    pub expected_digest: Option<String>,
}

// Omission keeps the original unbound operation. An explicit null cannot
// silently erase a supplied precondition.
fn digest_if_present<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<String>, D::Error> {
    String::deserialize(d).map(Some)
}

fn pg_page(schema: &mut schemars::Schema) {
    let fields = schema
        .get_mut("properties")
        .expect("typed Artifact read properties");
    fields["maxBytes"]["minimum"] = serde_json::json!(MIN_TEXT_PAGE);
    fields["maxBytes"]["maximum"] = serde_json::json!(MAX_PAGE);
    fields["offset"]["const"] = serde_json::json!(0);
}

impl PgJobGet {
    pub(super) fn inspect(
        self,
        runtime: &PgRuntime,
        principal: &str,
    ) -> Result<PgInspection, ToolError> {
        if self.base.schema_version != RUNTIME_SCHEMA_VERSION {
            return Err(ToolError::invalid(
                "schemaVersion must be 1",
                "schemaVersion",
            ));
        }
        if self
            .artifact_read
            .as_ref()
            .is_some_and(|g| !(MIN_TEXT_PAGE..=MAX_PAGE).contains(&g.max_bytes))
        {
            return Err(ToolError::invalid(
                "invalid page limit",
                "artifactRead.maxBytes",
            ));
        }
        let (inspection, selected) = runtime.get_with_artifact(
            principal,
            &self.base.job_id,
            self.base.event_limit,
            self.artifact_read.as_ref().map(|g| g.kind.kind()),
        )?;
        let artifact_read = match (self.artifact_read, selected) {
            (None, None) => None,
            (Some(_), Some(PgArtifactMatch::Pending)) => Some(Selection::Pending),
            (Some(_), Some(PgArtifactMatch::Missing)) => Some(Selection::Missing),
            (Some(_), Some(PgArtifactMatch::Ambiguous)) => Some(Selection::Ambiguous),
            (Some(goal), Some(PgArtifactMatch::Unique(a))) => Some(Selection::Proposed {
                name: ReadTool::ArtifactRead,
                attempt_id: a.attempt_id,
                retained_bytes: a.retained_bytes,
                truncated: a.truncated,
                arguments: BoundRead {
                    request: ArtifactReadRequest {
                        schema_version: RUNTIME_SCHEMA_VERSION,
                        job_id: inspection.job.job_id.clone(),
                        artifact_id: a.artifact_id,
                        offset: 0,
                        max_bytes: goal.max_bytes,
                    },
                    expected_digest: a.digest,
                },
            }),
            _ => {
                return Err(ToolError::internal(
                    "inconsistent Artifact selection".to_owned(),
                ))
            }
        };
        Ok(PgInspection {
            inspection,
            artifact_read,
        })
    }
}
