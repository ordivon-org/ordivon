//! Typed release-dispatch decision core and platform-neutral dispatcher probe.
//!
//! The ReleaseEffect is modelled as a coalgebra over durable PostgreSQL facts:
//! admission creates the intent, a claimed dispatch event marks the physical
//! boundary, and an immutable receipt is the only witness of an external
//! outcome.  `decide` is the unique pure transition function over those facts;
//! it can never redispatch a claimed effect and can never turn an unobserved or
//! ambiguous receipt into success.
//!
//! This module deliberately contains no SQL, no process spawning and no
//! filesystem mutation.  The future hosted dispatcher binds these typed
//! decisions to PostgreSQL and to the platform deployer.
pub mod windows_pair;

use serde::Deserialize;
use std::path::PathBuf;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// How the Runtime proves that a durable release consumer is actually alive.
///
/// Linux keeps its native systemd timer.  Platforms without systemd use a
/// heartbeat written by the dispatcher itself; liveness is then a file
/// observation, never an invocation of another platform's service manager.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum DispatcherProbe {
    SystemdTimer(String),
    HeartbeatFile {
        path: PathBuf,
        max_age: Duration,
        future_skew: Duration,
    },
}

impl DispatcherProbe {
    pub fn systemd_timer(name: impl Into<String>) -> Self {
        Self::SystemdTimer(name.into())
    }

    /// Reject a non-absolute or parent-escaping heartbeat path before it is
    /// used.  The caller decides the default age bound.
    pub fn heartbeat(path: PathBuf, max_age: Duration) -> Option<Self> {
        if !path.is_absolute()
            || path
                .components()
                .any(|c| matches!(c, std::path::Component::ParentDir))
        {
            return None;
        }
        if max_age.is_zero() {
            return None;
        }
        Some(Self::HeartbeatFile {
            path,
            max_age,
            future_skew: Duration::from_secs(30),
        })
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ProbeStanding {
    Alive,
    Stale,
    Missing,
    Malformed,
    Unreadable,
    FutureDated,
}

impl ProbeStanding {
    pub fn alive(self) -> bool {
        matches!(self, Self::Alive)
    }
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Heartbeat {
    schema_version: u32,
    pid: u32,
    image_sha256: String,
    observed_at_ms: u64,
    generation: u64,
}

fn valid_sha256(value: &str) -> bool {
    value
        .strip_prefix("sha256:")
        .is_some_and(|hex| hex.len() == 64 && hex.bytes().all(|b| b.is_ascii_hexdigit()))
}

/// Evaluate one heartbeat file at `now`.  Every failure mode is a distinct
/// typed standing; callers must treat all of them as not alive.
pub fn inspect_heartbeat(probe: &DispatcherProbe, now: SystemTime) -> ProbeStanding {
    let DispatcherProbe::HeartbeatFile {
        path,
        max_age,
        future_skew,
    } = probe
    else {
        return ProbeStanding::Missing;
    };
    let Ok(bytes) = std::fs::read(path) else {
        return ProbeStanding::Unreadable;
    };
    let Ok(now_ms) = now.duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64) else {
        return ProbeStanding::Malformed;
    };
    evaluate_heartbeat(
        &bytes,
        now_ms,
        max_age.as_millis() as u64,
        future_skew.as_millis() as u64,
    )
}

/// Pure heartbeat evaluation, separated from the filesystem so the parser can
/// be exercised with generated and adversarial bytes.
fn evaluate_heartbeat(
    bytes: &[u8],
    now_ms: u64,
    max_age_ms: u64,
    future_skew_ms: u64,
) -> ProbeStanding {
    let Ok(heartbeat) = serde_json::from_slice::<Heartbeat>(bytes) else {
        return ProbeStanding::Malformed;
    };
    if heartbeat.schema_version != 1
        || heartbeat.pid == 0
        || heartbeat.generation == 0
        || !valid_sha256(&heartbeat.image_sha256)
    {
        return ProbeStanding::Malformed;
    }
    if heartbeat.observed_at_ms > now_ms.saturating_add(future_skew_ms) {
        return ProbeStanding::FutureDated;
    }
    if now_ms.saturating_sub(heartbeat.observed_at_ms) > max_age_ms {
        return ProbeStanding::Stale;
    }
    ProbeStanding::Alive
}

/// Outcome evidence read from the immutable operator receipt.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum ReceiptDisposition {
    Deployed,
    RolledBack,
    /// Qualified zero-dispatch no-effect receipt.
    NotCommittedBeforeDispatch,
    /// Qualified no-commit receipt after the durable dispatch boundary.
    NotCommittedAfterDispatch,
    RollbackFailed,
    ReconciliationRequired,
}

/// Receipt readback is three-valued on purpose: absence and ambiguity are not
/// failure, and neither may be coerced into a terminal success.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum ReceiptStanding {
    Unobserved,
    Ambiguous,
    Observed(ReceiptDisposition),
}

/// Durable facts for exactly one ReleaseEffect Job.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, schemars::JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct EffectSnapshot {
    /// The Job has a terminal resolution.
    pub terminal: bool,
    /// A `RELEASE_OPERATOR_DISPATCH_ISSUED` event was durably committed.
    pub dispatch_issued: bool,
    /// The admission-created reservation is still active (not held or released).
    pub reservation_active: bool,
    /// Immutable receipt readback, if any.
    pub receipt: ReceiptStanding,
}

/// The only actions the dispatcher may take.  Each is a semantics-bearing
/// transition, not a free-form procedure.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum DispatcherAction {
    Idle,
    ClaimAndDispatch,
    SettleDeployed,
    SettleRolledBack,
    SettleNotCommitted,
    ReconcileOnly,
}

/// The unique pure transition function over durable facts.
///
/// Safety properties are structural rather than tested only:
/// * a terminal effect is never acted on again;
/// * a claimed effect without an observable receipt is never redispatched;
/// * `Deployed` without dispatch evidence is contradictory and never settled;
/// * ambiguity never yields a terminal settlement.
pub fn decide(snapshot: EffectSnapshot) -> DispatcherAction {
    if snapshot.terminal {
        return DispatcherAction::Idle;
    }
    if !snapshot.reservation_active {
        return DispatcherAction::ReconcileOnly;
    }
    match (snapshot.dispatch_issued, snapshot.receipt) {
        (true, ReceiptStanding::Observed(ReceiptDisposition::Deployed)) => {
            DispatcherAction::SettleDeployed
        }
        (true, ReceiptStanding::Observed(ReceiptDisposition::RolledBack)) => {
            DispatcherAction::SettleRolledBack
        }
        (true, ReceiptStanding::Observed(ReceiptDisposition::NotCommittedAfterDispatch)) => {
            DispatcherAction::SettleNotCommitted
        }
        // A durable dispatch boundary was already crossed: absence, ambiguity and
        // pre-dispatch outcomes can only be reconciled, never re-executed.
        (true, ReceiptStanding::Unobserved | ReceiptStanding::Ambiguous) => {
            DispatcherAction::ReconcileOnly
        }
        (
            true,
            ReceiptStanding::Observed(
                ReceiptDisposition::NotCommittedBeforeDispatch
                | ReceiptDisposition::RollbackFailed
                | ReceiptDisposition::ReconciliationRequired,
            ),
        ) => DispatcherAction::ReconcileOnly,
        // No dispatch boundary was crossed.  An authoritative pre-dispatch
        // receipt may settle the Job without any host effect.
        (false, ReceiptStanding::Observed(ReceiptDisposition::NotCommittedBeforeDispatch)) => {
            DispatcherAction::SettleNotCommitted
        }
        // A receipt requiring dispatch without that boundary is contradictory,
        // and ambiguity is
        // never authority.
        (
            false,
            ReceiptStanding::Observed(
                ReceiptDisposition::Deployed
                | ReceiptDisposition::RolledBack
                | ReceiptDisposition::NotCommittedAfterDispatch
                | ReceiptDisposition::RollbackFailed
                | ReceiptDisposition::ReconciliationRequired,
            )
            | ReceiptStanding::Ambiguous,
        ) => DispatcherAction::ReconcileOnly,
        // A missing durable reservation is corruption, not a dispatch grant.
        (false, ReceiptStanding::Unobserved) => DispatcherAction::ClaimAndDispatch,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn snapshot(
        terminal: bool,
        dispatch: bool,
        reserved: bool,
        receipt: ReceiptStanding,
    ) -> EffectSnapshot {
        EffectSnapshot {
            terminal,
            dispatch_issued: dispatch,
            reservation_active: reserved,
            receipt,
        }
    }

    #[test]
    fn terminal_effects_are_never_acted_on_again() {
        for receipt in [
            ReceiptStanding::Unobserved,
            ReceiptStanding::Ambiguous,
            ReceiptStanding::Observed(ReceiptDisposition::Deployed),
        ] {
            for dispatch in [true, false] {
                assert_eq!(
                    decide(snapshot(true, dispatch, true, receipt)),
                    DispatcherAction::Idle
                );
            }
        }
    }

    #[test]
    fn claimed_effects_are_never_redispatched() {
        for receipt in [
            ReceiptStanding::Unobserved,
            ReceiptStanding::Ambiguous,
            ReceiptStanding::Observed(ReceiptDisposition::NotCommittedBeforeDispatch),
            ReceiptStanding::Observed(ReceiptDisposition::RollbackFailed),
            ReceiptStanding::Observed(ReceiptDisposition::ReconciliationRequired),
        ] {
            assert_eq!(
                decide(snapshot(false, true, true, receipt)),
                DispatcherAction::ReconcileOnly
            );
        }
    }

    #[test]
    fn deployed_without_dispatch_is_contradictory_and_never_settled() {
        assert_eq!(
            decide(snapshot(
                false,
                false,
                true,
                ReceiptStanding::Observed(ReceiptDisposition::Deployed)
            )),
            DispatcherAction::ReconcileOnly
        );
    }

    #[test]
    fn pre_dispatch_no_effect_receipt_settles_without_dispatch() {
        assert_eq!(
            decide(snapshot(
                false,
                false,
                true,
                ReceiptStanding::Observed(ReceiptDisposition::NotCommittedBeforeDispatch)
            )),
            DispatcherAction::SettleNotCommitted
        );
        assert_eq!(
            decide(snapshot(
                false,
                false,
                true,
                ReceiptStanding::Observed(ReceiptDisposition::RolledBack)
            )),
            DispatcherAction::ReconcileOnly
        );
    }

    #[test]
    fn settlement_requires_dispatch_for_rollback() {
        assert_eq!(
            decide(snapshot(
                false,
                false,
                true,
                ReceiptStanding::Observed(ReceiptDisposition::RolledBack)
            )),
            DispatcherAction::ReconcileOnly
        );
    }

    #[test]
    fn settlement_requires_active_reservation() {
        assert_eq!(
            decide(snapshot(
                false,
                true,
                false,
                ReceiptStanding::Observed(ReceiptDisposition::Deployed)
            )),
            DispatcherAction::ReconcileOnly
        );
    }

    #[test]
    fn qualified_not_committed_receipts_require_their_exact_dispatch_boundary() {
        for (receipt, dispatch) in [
            (ReceiptDisposition::NotCommittedBeforeDispatch, false),
            (ReceiptDisposition::NotCommittedAfterDispatch, true),
        ] {
            assert_eq!(
                decide(snapshot(
                    false,
                    dispatch,
                    true,
                    ReceiptStanding::Observed(receipt)
                )),
                DispatcherAction::SettleNotCommitted
            );
            assert_eq!(
                decide(snapshot(
                    false,
                    !dispatch,
                    true,
                    ReceiptStanding::Observed(receipt)
                )),
                DispatcherAction::ReconcileOnly
            );
        }
    }

    #[test]
    fn only_a_live_reservation_without_boundary_can_dispatch() {
        assert_eq!(
            decide(snapshot(false, false, true, ReceiptStanding::Unobserved)),
            DispatcherAction::ClaimAndDispatch
        );
        assert_eq!(
            decide(snapshot(false, false, false, ReceiptStanding::Unobserved)),
            DispatcherAction::ReconcileOnly
        );
    }

    #[test]
    fn observed_terminal_receipts_settle_by_disposition() {
        assert_eq!(
            decide(snapshot(
                false,
                true,
                true,
                ReceiptStanding::Observed(ReceiptDisposition::Deployed)
            )),
            DispatcherAction::SettleDeployed
        );
        assert_eq!(
            decide(snapshot(
                false,
                true,
                true,
                ReceiptStanding::Observed(ReceiptDisposition::RolledBack)
            )),
            DispatcherAction::SettleRolledBack
        );
    }

    fn write_heartbeat(body: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!(
            "ordivon-heartbeat-{}-{}.json",
            std::process::id(),
            body.len()
        ));
        let mut file = std::fs::File::create(&path).unwrap();
        file.write_all(body.as_bytes()).unwrap();
        path
    }

    fn heartbeat_json(observed_at_ms: u64) -> String {
        format!(
            r#"{{"schemaVersion":1,"pid":42,"imageSha256":"sha256:{}","observedAtMs":{},"generation":7}}"#,
            "a".repeat(64),
            observed_at_ms
        )
    }

    fn probe(path: PathBuf) -> DispatcherProbe {
        DispatcherProbe::heartbeat(path, Duration::from_secs(90)).unwrap()
    }

    #[test]
    fn heartbeat_freshness_is_bounded_and_typed() {
        let now = UNIX_EPOCH + Duration::from_millis(1_000_000);
        let fresh = write_heartbeat(&heartbeat_json(999_000));
        assert_eq!(
            inspect_heartbeat(&probe(fresh.clone()), now),
            ProbeStanding::Alive
        );
        let stale = write_heartbeat(&heartbeat_json(800_000));
        assert_eq!(
            inspect_heartbeat(&probe(stale.clone()), now),
            ProbeStanding::Stale
        );
        let future = write_heartbeat(&heartbeat_json(1_200_000));
        assert_eq!(
            inspect_heartbeat(&probe(future.clone()), now),
            ProbeStanding::FutureDated
        );
        let malformed = write_heartbeat("{not-json");
        assert_eq!(
            inspect_heartbeat(&probe(malformed.clone()), now),
            ProbeStanding::Malformed
        );
        let missing = std::env::temp_dir().join("ordivon-heartbeat-does-not-exist.json");
        assert_eq!(
            inspect_heartbeat(&probe(missing), now),
            ProbeStanding::Unreadable
        );
        let _ = std::fs::remove_file(fresh);
        let _ = std::fs::remove_file(stale);
        let _ = std::fs::remove_file(future);
        let _ = std::fs::remove_file(malformed);
    }

    #[test]
    fn heartbeat_path_must_be_absolute_and_bounded() {
        let absolute = std::env::temp_dir().join("ordivon-heartbeat-path-probe.json");
        assert!(
            DispatcherProbe::heartbeat(PathBuf::from("relative.json"), Duration::from_secs(9))
                .is_none()
        );
        assert!(DispatcherProbe::heartbeat(absolute.clone(), Duration::ZERO).is_none());
        assert!(DispatcherProbe::heartbeat(
            absolute.join("..").join("escape.json"),
            Duration::from_secs(9)
        )
        .is_none());
        assert!(DispatcherProbe::heartbeat(absolute, Duration::from_secs(9)).is_some());
    }
}

#[cfg(test)]
mod property_tests {
    use super::*;
    use proptest::prelude::*;

    const MAX_AGE_MS: u64 = 90_000;
    const FUTURE_SKEW_MS: u64 = 30_000;

    fn valid_heartbeat(observed_at_ms: u64) -> String {
        format!(
            r#"{{"schemaVersion":1,"pid":42,"imageSha256":"sha256:{}","observedAtMs":{},"generation":7}}"#,
            "a".repeat(64),
            observed_at_ms
        )
    }

    proptest! {
        /// A parser in the readiness path must not panic on adversarial bytes.
        #[test]
        fn arbitrary_heartbeat_bytes_never_panic(
            bytes in proptest::collection::vec(any::<u8>(), 0..2048),
            now_ms in any::<u64>(),
        ) {
            let standing = evaluate_heartbeat(&bytes, now_ms, MAX_AGE_MS, FUTURE_SKEW_MS);
            prop_assert!(matches!(
                standing,
                ProbeStanding::Alive
                    | ProbeStanding::Stale
                    | ProbeStanding::Missing
                    | ProbeStanding::Malformed
                    | ProbeStanding::Unreadable
                    | ProbeStanding::FutureDated
            ));
        }

        /// Freshness is exactly the closed interval [now - max, now + skew].
        #[test]
        fn freshness_matches_the_closed_interval(observed in any::<u64>(), now_ms in any::<u64>()) {
            let body = valid_heartbeat(observed);
            let standing = evaluate_heartbeat(body.as_bytes(), now_ms, MAX_AGE_MS, FUTURE_SKEW_MS);
            let expected = if observed > now_ms.saturating_add(FUTURE_SKEW_MS) {
                ProbeStanding::FutureDated
            } else if now_ms.saturating_sub(observed) > MAX_AGE_MS {
                ProbeStanding::Stale
            } else {
                ProbeStanding::Alive
            };
            prop_assert_eq!(standing, expected);
        }

        /// A torn write (any strict prefix) is never liveness.
        #[test]
        fn every_strict_prefix_is_never_alive(observed in any::<u64>(), now_ms in any::<u64>()) {
            let body = valid_heartbeat(observed);
            let bytes = body.as_bytes();
            for cut in 0..bytes.len() {
                let standing = evaluate_heartbeat(&bytes[..cut], now_ms, MAX_AGE_MS, FUTURE_SKEW_MS);
                prop_assert_ne!(standing, ProbeStanding::Alive);
            }
        }

        /// Structural corruption is rejected regardless of timestamp.
        #[test]
        fn malformed_fields_are_never_alive(
            observed in any::<u64>(),
            now_ms in any::<u64>(),
            schema in 0u32..4,
            pid in 0u32..4,
            generation in 0u64..4,
            digest_hex in proptest::collection::vec(any::<u8>(), 0..64),
        ) {
            let digest: String = digest_hex.iter().map(|b| format!("{b:02x}")).collect();
            let body = format!(
                r#"{{"schemaVersion":{},"pid":{},"imageSha256":"sha256:{}","observedAtMs":{},"generation":{}}}"#,
                schema, pid, digest, observed, generation
            );
            let structurally_valid = schema == 1
                && pid != 0
                && generation != 0
                && digest.len() == 64;
            let standing = evaluate_heartbeat(body.as_bytes(), now_ms, MAX_AGE_MS, FUTURE_SKEW_MS);
            if !structurally_valid {
                prop_assert_ne!(standing, ProbeStanding::Alive);
            }
        }

        /// Exactly one corrupted field is enough to deny liveness. This pins
        /// the OR structure of the structural check, not only the all-bad case.
        #[test]
        fn single_field_corruption_is_rejected(kind in 0u8..4, observed in any::<u64>()) {
            let digest = "a".repeat(64);
            let body = match kind {
                0 => format!(
                    r#"{{"schemaVersion":2,"pid":42,"imageSha256":"sha256:{}","observedAtMs":{},"generation":7}}"#,
                    digest, observed
                ),
                1 => format!(
                    r#"{{"schemaVersion":1,"pid":0,"imageSha256":"sha256:{}","observedAtMs":{},"generation":7}}"#,
                    digest, observed
                ),
                2 => format!(
                    r#"{{"schemaVersion":1,"pid":42,"imageSha256":"sha256:{}","observedAtMs":{},"generation":0}}"#,
                    digest, observed
                ),
                _ => format!(
                    r#"{{"schemaVersion":1,"pid":42,"imageSha256":"sha256:{}","observedAtMs":{},"generation":7}}"#,
                    "a".repeat(63),
                    observed
                ),
            };
            let standing = evaluate_heartbeat(body.as_bytes(), observed, MAX_AGE_MS, FUTURE_SKEW_MS);
            prop_assert_ne!(standing, ProbeStanding::Alive);
        }

        /// The future-skew bound is inclusive; one millisecond beyond is not.
        #[test]
        fn future_skew_boundary_is_inclusive(now_ms in any::<u64>()) {
            let observed = now_ms.saturating_add(FUTURE_SKEW_MS);
            prop_assert_eq!(
                evaluate_heartbeat(
                    valid_heartbeat(observed).as_bytes(),
                    now_ms,
                    MAX_AGE_MS,
                    FUTURE_SKEW_MS
                ),
                ProbeStanding::Alive
            );
            let beyond = observed.saturating_add(1);
            prop_assume!(beyond > observed);
            prop_assert_eq!(
                evaluate_heartbeat(
                    valid_heartbeat(beyond).as_bytes(),
                    now_ms,
                    MAX_AGE_MS,
                    FUTURE_SKEW_MS
                ),
                ProbeStanding::FutureDated
            );
        }

        /// The staleness bound is inclusive; one millisecond beyond is not.
        #[test]
        fn staleness_boundary_is_inclusive(observed in any::<u64>()) {
            let now_ms = observed.saturating_add(MAX_AGE_MS);
            prop_assert_eq!(
                evaluate_heartbeat(
                    valid_heartbeat(observed).as_bytes(),
                    now_ms,
                    MAX_AGE_MS,
                    FUTURE_SKEW_MS
                ),
                ProbeStanding::Alive
            );
            let later = now_ms.saturating_add(1);
            prop_assume!(later > now_ms);
            prop_assert_eq!(
                evaluate_heartbeat(
                    valid_heartbeat(observed).as_bytes(),
                    later,
                    MAX_AGE_MS,
                    FUTURE_SKEW_MS
                ),
                ProbeStanding::Stale
            );
        }
    }
}

#[cfg(kani)]
mod kani_proofs {
    use super::*;

    fn receipt_from_id(id: u8) -> ReceiptStanding {
        match id {
            0 => ReceiptStanding::Unobserved,
            1 => ReceiptStanding::Ambiguous,
            2 => ReceiptStanding::Observed(ReceiptDisposition::Deployed),
            3 => ReceiptStanding::Observed(ReceiptDisposition::RolledBack),
            4 => ReceiptStanding::Observed(ReceiptDisposition::NotCommittedBeforeDispatch),
            5 => ReceiptStanding::Observed(ReceiptDisposition::RollbackFailed),
            6 => ReceiptStanding::Observed(ReceiptDisposition::ReconciliationRequired),
            _ => ReceiptStanding::Observed(ReceiptDisposition::NotCommittedAfterDispatch),
        }
    }

    /// Symbolic proof over the actual `decide` implementation: every boolean
    /// fact and all eight receipt standings (2^3 * 8 = 64 cases).
    #[kani::proof]
    fn proof_release_dispatch_safety_envelope() {
        let terminal: bool = kani::any();
        let dispatch_issued: bool = kani::any();
        let reservation_active: bool = kani::any();
        let receipt_id: u8 = kani::any();
        kani::assume(receipt_id < 8);
        let receipt = receipt_from_id(receipt_id);
        let action = decide(EffectSnapshot {
            terminal,
            dispatch_issued,
            reservation_active,
            receipt,
        });

        if terminal {
            assert_eq!(action, DispatcherAction::Idle);
        }
        if action == DispatcherAction::ClaimAndDispatch {
            assert!(!terminal);
            assert!(!dispatch_issued);
            assert!(reservation_active);
            assert!(matches!(receipt, ReceiptStanding::Unobserved));
        }
        if dispatch_issued
            && matches!(
                receipt,
                ReceiptStanding::Unobserved | ReceiptStanding::Ambiguous
            )
        {
            assert_ne!(action, DispatcherAction::ClaimAndDispatch);
        }
        if action == DispatcherAction::SettleDeployed {
            assert!(dispatch_issued);
            assert!(matches!(
                receipt,
                ReceiptStanding::Observed(ReceiptDisposition::Deployed)
            ));
        }
        if !terminal && !reservation_active {
            assert_eq!(action, DispatcherAction::ReconcileOnly);
        }
        if action == DispatcherAction::SettleRolledBack {
            assert!(dispatch_issued);
            assert!(matches!(
                receipt,
                ReceiptStanding::Observed(ReceiptDisposition::RolledBack)
            ));
        }
        if action == DispatcherAction::SettleNotCommitted {
            assert!(matches!(
                (dispatch_issued, receipt),
                (
                    false,
                    ReceiptStanding::Observed(ReceiptDisposition::NotCommittedBeforeDispatch)
                ) | (
                    true,
                    ReceiptStanding::Observed(ReceiptDisposition::NotCommittedAfterDispatch)
                )
            ));
        }
        if matches!(receipt, ReceiptStanding::Ambiguous) {
            assert!(matches!(
                action,
                DispatcherAction::Idle | DispatcherAction::ReconcileOnly
            ));
        }
    }
}
