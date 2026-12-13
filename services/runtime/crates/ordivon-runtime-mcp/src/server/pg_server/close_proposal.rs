use super::{RuntimeWorkspaceGetRequest, ToolError, WorkspaceCloseRequest};
use ordivon_runtime_core::{
    PgCloseBinding, PgRuntime, PgWorkspaceGetResult, RUNTIME_SCHEMA_VERSION,
};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::json;

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct PgWorkspaceGet {
    #[serde(flatten)]
    base: RuntimeWorkspaceGetRequest,
    #[serde(default, deserialize_with = "intent_if_present")]
    #[schemars(with = "CloseIntent")]
    close_intent: Option<CloseIntent>,
}

fn intent_if_present<'de, D: serde::Deserializer<'de>>(
    d: D,
) -> Result<Option<CloseIntent>, D::Error> {
    let intent = CloseIntent::deserialize(d)?;
    if let CloseIntent::ReleasedExactSource { binding } = &intent {
        ReleasedClose::bound(binding).map_err(serde::de::Error::custom)?;
    }
    Ok(Some(intent))
}

#[derive(Deserialize, JsonSchema)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum CloseIntent {
    Inspect {},
    ReleasedExactSource { binding: PgCloseBinding },
}

#[derive(Serialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
#[schemars(transform = proposal_laws)]
pub(super) struct WorkspaceInspection {
    #[serde(flatten)]
    observation: PgWorkspaceGetResult,
    #[serde(skip_serializing_if = "Option::is_none")]
    #[schemars(with = "CloseProposal")]
    #[schemars(extend("x-ordivon-if-non-null-input" = "closeIntent"))]
    close_proposal: Option<CloseProposal>,
}

#[derive(Serialize, JsonSchema)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum CloseProposal {
    NotVisible {},
    Blocked {},
    StaleBinding {},
    RequiresConsumerRelease {
        binding: PgCloseBinding,
    },
    Proposed {
        name: CloseName,
        arguments: ReleasedClose,
    },
}

#[derive(Serialize, JsonSchema)]
enum CloseName {
    #[serde(rename = "workspace.close")]
    Close,
}

#[derive(Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
#[schemars(transform = exact_request)]
struct ReleasedClose {
    #[serde(flatten)]
    request: WorkspaceCloseRequest,
}

impl ReleasedClose {
    fn bound(binding: &PgCloseBinding) -> Result<Self, &'static str> {
        let request = WorkspaceCloseRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            workspace_id: binding.workspace_id.clone(),
            consumer_released: true,
            expected_source_state_digest: Some(binding.source_state_digest.clone()),
            age24_fence: Some(binding.age24_fence.clone()),
            force: false,
        };
        request
            .validate_shape()
            .map_err(|_| "invalid close binding")?;
        Ok(Self { request })
    }
}

fn exact_request(s: &mut schemars::Schema) {
    let props = s.get_mut("properties").expect("close request fields");
    props["force"]["const"] = json!(false);
    props["consumerReleased"]["const"] = json!(true);
    props["expectedSourceStateDigest"]["type"] = json!("string");
    props["age24Fence"]["type"] = json!("object");
    s.insert(
        "required".into(),
        json!([
            "workspaceId",
            "schemaVersion",
            "force",
            "consumerReleased",
            "expectedSourceStateDigest",
            "age24Fence"
        ]),
    );
}

fn proposal_laws(s: &mut schemars::Schema) {
    let clean = json!({"properties":{"dirty":{"const":false},"closeObservation":{"properties":{"kind":{"const":"recheck_at_close"}}}}});
    let proposal_is = |kinds: &[&str]| json!({"required":["closeProposal"],"properties":{"closeProposal":{"properties":{"kind":{"enum":kinds}}}}});
    let laws = json!([
        {"if":proposal_is(&["proposed","requires_consumer_release","stale_binding"]),"then":clean},
        {"if":proposal_is(&["blocked"]),"then":{"not":clean}}
    ]);
    s.insert("allOf".into(), laws);
}

impl CloseIntent {
    fn project(
        self,
        visible: bool,
        current: Option<PgCloseBinding>,
    ) -> Result<CloseProposal, ToolError> {
        if !visible {
            return Ok(CloseProposal::NotVisible {});
        }
        let Some(current) = current else {
            return Ok(CloseProposal::Blocked {});
        };
        let Self::ReleasedExactSource { binding } = self else {
            return Ok(CloseProposal::RequiresConsumerRelease { binding: current });
        };
        if current != binding {
            return Ok(CloseProposal::StaleBinding {});
        }
        Ok(CloseProposal::Proposed {
            name: CloseName::Close,
            arguments: ReleasedClose::bound(&current)
                .map_err(|e| ToolError::invalid(e, "closeIntent"))?,
        })
    }
}

impl PgWorkspaceGet {
    pub(super) fn inspect(
        self,
        runtime: &PgRuntime,
        visible: bool,
    ) -> Result<WorkspaceInspection, ToolError> {
        let observation = runtime
            .observe_workspace(&self.base, visible && self.close_intent.is_some())
            .map_err(ToolError::from)?;
        let close_proposal = self
            .close_intent
            .map(|intent| intent.project(visible, observation.close_binding()))
            .transpose()?;
        Ok(WorkspaceInspection {
            observation,
            close_proposal,
        })
    }
}

#[test]
#[ignore = "requires pinned Lean"]
fn exact_close_matches_lean() {
    use std::{path::Path, process::Command};
    let project = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../..")
        .canonicalize()
        .unwrap();
    let output = tempfile::NamedTempFile::new().unwrap();
    let status = Command::new("mise")
        .current_dir(project.join("../../tools/formal"))
        .args(["exec", "--", "lean", "-DwarningAsError=true", "--run"])
        .arg(project.join("formal/WorkspaceCloseProposal.lean"))
        .arg(output.path())
        .status()
        .unwrap();
    assert!(status.success());
    let oracle = std::fs::read_to_string(output.path()).unwrap();
    let mut expected = oracle.lines();
    let binding = |bits: u8| PgCloseBinding {
        workspace_id: format!("ws-{}", bits & 1),
        age24_fence: ordivon_runtime_core::WorkspaceAge24Fence {
            created_ms: 10 + u128::from((bits >> 1) & 1),
            activity_generation: 1 + i64::from((bits >> 3) & 1),
            last_created_ms: Some(20 + i64::from((bits >> 4) & 1)),
        },
        source_state_digest: format!(
            "sha256:{}",
            if bits & 4 == 0 { "a" } else { "b" }.repeat(64)
        ),
    };
    for visible in [false, true] {
        for c in 0..=32 {
            for r in 0..=32 {
                let intent = if r == 32 {
                    CloseIntent::Inspect {}
                } else {
                    CloseIntent::ReleasedExactSource {
                        binding: binding(r),
                    }
                };
                let result = json!(intent
                    .project(visible, (c < 32).then(|| binding(c)))
                    .unwrap());
                let kind = expected.next().unwrap();
                assert_eq!(result["kind"], kind, "visible={visible} c={c} r={r}");
                if kind == "proposed" {
                    let args: WorkspaceCloseRequest =
                        serde_json::from_value(result["arguments"].clone()).unwrap();
                    args.validate_shape().unwrap();
                    assert_eq!(args.workspace_id, binding(c).workspace_id);
                    assert_eq!(
                        args.expected_source_state_digest,
                        Some(binding(c).source_state_digest)
                    );
                    assert!(!args.force && args.consumer_released);
                    assert_eq!(args.age24_fence, Some(binding(c).age24_fence));
                } else {
                    assert!(result.get("arguments").is_none() && result.get("name").is_none());
                }
            }
        }
    }
    assert!(expected.next().is_none());
}
