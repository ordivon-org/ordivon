//! Original stable ResourceScheduling/WorkspaceAccess/NodeResources API.
//! Separate caller contracts, workspace lease conflicts, native OS supply.
mod node_supply;
mod request;
mod workspace_access;
pub use node_supply::NodeResources;
#[cfg(feature = "postgres-registry-admission")]
pub use node_supply::{CapacityBlocker, PressureBlocker, PressureDimension};

#[cfg(feature = "postgres-registry-admission")]
#[derive(
    Clone, Copy, Debug, PartialEq, serde::Serialize, serde::Deserialize, schemars::JsonSchema,
)]
#[serde(
    rename_all = "snake_case",
    tag = "kind",
    content = "detail",
    deny_unknown_fields
)]
pub enum PreflightBlocker {
    Pressure(PressureBlocker),
    Capacity(CapacityBlocker),
    WorkspaceLease,
    GpuLease,
    GpuBusy,
    GpuSupplyUnavailable,
}

#[cfg(feature = "postgres-registry-admission")]
#[derive(Clone, Debug, PartialEq, serde::Serialize, serde::Deserialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case", tag = "kind", deny_unknown_fields)]
pub enum PlacementOutcome {
    FeasibleAdvisory,
    Blocked {
        blocker: PreflightBlocker,
    },
    ObservationFailed {
        error_code: String,
        field: Option<String>,
    },
    SubjectChanged,
}

#[cfg(feature = "postgres-registry-admission")]
#[derive(Clone, Debug, PartialEq, serde::Serialize, serde::Deserialize, schemars::JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PlacementObservation {
    pub attempt_id: String,
    pub started_at_ms: i64,
    pub finished_at_ms: i64,
    pub outcome: PlacementOutcome,
}
pub use request::{ResourceRequest, ResourceScheduling, ResourceSchedulingProposal};
pub use workspace_access::WorkspaceAccess;
