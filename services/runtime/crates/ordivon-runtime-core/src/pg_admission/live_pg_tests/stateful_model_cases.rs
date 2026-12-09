//! Generated, shrinkable traces against a real private PG writer and independent reader.
//! This models only admission, accepted cancellation, and durable terminal receipt
//! commits; it does not simulate or prove native process effects.
use super::*;
use crate::PgJobReadback;
use proptest::test_runner::{Config, RngSeed, TestRunner};
use std::cell::Cell;

const CASES: u32 = 32;
const SEED: u64 = 0x2026_1126_0014;

#[derive(Clone, Debug, Default)]
struct Model {
    cancel_at: Option<i64>,
    outcome: Option<&'static str>,
}

impl Model {
    fn version(&self) -> i64 {
        i64::from(self.cancel_at.is_some()) + i64::from(self.outcome.is_some())
    }

    fn reservation(&self) -> &'static str {
        match self.outcome {
            None => "active",
            Some("orphaned") => "held_orphaned",
            Some(_) => "released",
        }
    }

    fn events(&self) -> i64 {
        3 + i64::from(self.cancel_at.is_some()) + 2 * i64::from(self.outcome.is_some())
    }
}

const OUTCOMES: [&str; 4] = ["failed", "cancelled", "lost", "orphaned"];

fn receipt(input: &PgAdmissionInput, model: &Model, outcome: &str) -> PgTerminalNoArtifacts {
    PgTerminalNoArtifacts {
        attempt_id: input.attempt_id.clone(),
        expected_row_version: model.version(),
        terminal_state: outcome.into(),
        result_digest: format!("sha256:fixture-{outcome}"),
        reason_code: "MODEL_TEST_RECEIPT".into(),
        exit_code: None,
        finished_at_ms: input.created_at_ms + 100,
        expected_source_sha256: input.expected_source_sha256.clone(),
    }
}

fn check(
    scratch: &mut Scratch,
    reader: &mut PgAdmissionStore,
    input: &PgAdmissionInput,
    model: &Model,
) -> (bool, i64) {
    let PgJobReadback::Observed(snapshot) = reader
        .observe_job_readonly(&input.job_id, &input.expected_source_sha256)
        .unwrap()
    else {
        panic!("valid model state must be readable: {model:?}");
    };
    assert_eq!(snapshot.job_id, input.job_id);
    assert_eq!(snapshot.attempt_id, input.attempt_id);
    assert_eq!(snapshot.resolution.as_deref(), model.outcome);
    assert_eq!(snapshot.attempt_state, model.outcome.unwrap_or("accepted"));
    assert_eq!(
        snapshot.current_attempt_id.as_deref(),
        model.outcome.is_none().then_some(input.attempt_id.as_str())
    );
    assert_eq!(
        snapshot.desired_state,
        if model.cancel_at.is_some() {
            "cancelled"
        } else {
            "run"
        }
    );
    assert_eq!(
        snapshot.termination_intent,
        if model.cancel_at.is_some() {
            "stop_requested"
        } else {
            "natural"
        }
    );
    assert_eq!(snapshot.reservation_state, model.reservation());
    assert_eq!(snapshot.attempt_row_version, model.version());
    assert_eq!(snapshot.job_row_version, model.version());
    assert_eq!(snapshot.started_at_ms, None);
    assert_eq!(
        snapshot.finished_at_ms,
        model.outcome.map(|_| input.created_at_ms + 100)
    );
    assert_eq!(
        snapshot.result_digest,
        model
            .outcome
            .map(|outcome| format!("sha256:fixture-{outcome}"))
    );
    let events = scratch.admin.query(
        "SELECT event_sequence,event_type FROM job_events WHERE job_id=$1 ORDER BY event_sequence",
        &[&input.job_id],
    ).unwrap();
    assert_eq!(events.len() as i64, model.events());
    for (i, row) in events.iter().enumerate() {
        assert_eq!(row.get::<_, i64>(0), i as i64 + 1);
    }
    let kinds: Vec<String> = events.iter().map(|row| row.get(1)).collect();
    assert_eq!(
        kinds.iter().filter(|k| *k == "STOP_REQUESTED").count(),
        usize::from(model.cancel_at.is_some())
    );
    for kind in ["PROCESS_EXITED", "JOB_TERMINAL"] {
        assert_eq!(
            kinds.iter().filter(|k| k.as_str() == kind).count(),
            usize::from(model.outcome.is_some())
        );
    }
    let outcome = snapshot.resolution.as_deref().map_or(-1, |o| {
        OUTCOMES
            .iter()
            .position(|&v| v == o)
            .expect("model outcome") as i64
    });
    (snapshot.desired_state == "cancelled", outcome)
}

struct TraceFixture {
    dsn: String,
    scratch: Scratch,
    writer: PgAdmissionStore,
    reader: PgAdmissionStore,
    inputs: Vec<PgAdmissionInput>,
    models: [Model; 3],
    first_observed: (bool, i64),
}
impl TraceFixture {
    fn new(dsn: &str) -> Self {
        let mut scratch = Scratch::new(dsn);
        scratch.qualify();
        let mut writer = PgAdmissionStore::connect(dsn, &scratch.name).unwrap();
        let mut reader = PgAdmissionStore::connect(dsn, &scratch.name).unwrap();
        let inputs: Vec<_> = (0..3)
            .map(|i| {
                payload(
                    &format!("model-key-{i}"),
                    &format!("model-job-{i}"),
                    "model-workspace",
                    3,
                )
            })
            .collect();
        let models = [Model::default(), Model::default(), Model::default()];
        for input in &inputs {
            assert_eq!(
                writer.admit(input).unwrap(),
                PgAdmissionOutcome::Created(input.job_id.clone())
            );
        }
        let first_observed = check(&mut scratch, &mut reader, &inputs[0], &models[0]);
        Self {
            dsn: dsn.into(),
            scratch,
            writer,
            reader,
            inputs,
            models,
            first_observed,
        }
    }

    fn advance(&mut self, step: usize, index: usize, action: u8, variant: usize) {
        let Self {
            dsn,
            scratch,
            writer,
            reader,
            inputs,
            models,
            first_observed,
        } = self;
        let input = &inputs[index];
        let model = &mut models[index];
        let outcome = OUTCOMES[variant];
        let context = (step, index, action, variant);
        match action {
            0 => assert_eq!(
                writer.admit(input).unwrap(),
                PgAdmissionOutcome::Existing(input.job_id.clone()),
                "{context:?}"
            ),
            1 => {
                let mut conflict = input.clone();
                conflict.request_digest = "sha256:different-request".into();
                assert!(
                    matches!(
                        writer.admit(&conflict),
                        Err(PgAdmissionError::IdempotencyConflict)
                    ),
                    "{context:?}"
                );
            }
            2 => {
                let time = input.created_at_ms + step as i64 + 1;
                let cancel = PgCancelIntent {
                    job_id: input.job_id.clone(),
                    observed_at_ms: time,
                    expected_source_sha256: input.expected_source_sha256.clone(),
                };
                let first =
                    model.cancel_at.is_none() && matches!(model.outcome, None | Some("orphaned"));
                let actual = writer.request_cancel_intent(&cancel).unwrap();
                if first {
                    assert_eq!(
                        actual,
                        PgCancelOutcome::IntentRecorded(input.job_id.clone()),
                        "{context:?}"
                    );
                    model.cancel_at = Some(time);
                } else {
                    assert_eq!(
                        actual,
                        PgCancelOutcome::Existing(input.job_id.clone()),
                        "{context:?}"
                    );
                }
                let expected = if model.cancel_at == Some(time) {
                    PgCancelObservation::Confirmed(input.job_id.clone())
                } else {
                    PgCancelObservation::Inconclusive
                };
                assert_eq!(
                    reader.observe_cancel_intent(&cancel).unwrap(),
                    expected,
                    "{context:?}"
                );
            }
            3 => {
                let result = writer.commit_terminal_no_artifacts(&receipt(input, model, outcome));
                match model.outcome {
                    None => {
                        assert_eq!(
                            result.unwrap(),
                            PgTerminalOutcome::Committed(input.job_id.clone()),
                            "{context:?}"
                        );
                        model.outcome = Some(outcome);
                    }
                    Some(existing) if existing == outcome => assert_eq!(
                        result.unwrap(),
                        PgTerminalOutcome::Existing(input.job_id.clone()),
                        "{context:?}"
                    ),
                    Some(_) => assert!(
                        matches!(result, Err(PgAdmissionError::IdempotencyConflict)),
                        "{context:?}"
                    ),
                }
            }
            4 => {
                // Only unresolved Jobs have a fresh CAS to reject.
                if model.outcome.is_none() {
                    let mut stale = receipt(input, model, outcome);
                    stale.expected_row_version += 1;
                    assert!(
                        matches!(
                            writer.commit_terminal_no_artifacts(&stale),
                            Err(PgAdmissionError::Blocked)
                        ),
                        "{context:?}"
                    );
                }
            }
            5 => {
                if let Some(winner) = model.outcome {
                    let mut replay = receipt(input, model, winner);
                    replay.expected_row_version = 0;
                    assert_eq!(
                        writer.commit_terminal_no_artifacts(&replay).unwrap(),
                        PgTerminalOutcome::Existing(input.job_id.clone()),
                        "{context:?}"
                    );
                    replay.result_digest = "sha256:foreign-receipt".into();
                    assert!(
                        matches!(
                            writer.commit_terminal_no_artifacts(&replay),
                            Err(PgAdmissionError::IdempotencyConflict)
                        ),
                        "{context:?}"
                    );
                }
            }
            6 => {
                // Reconnect; never reissue an ambiguous physical command.
                *writer = PgAdmissionStore::connect(dsn, &scratch.name).unwrap();
                *reader = PgAdmissionStore::connect(dsn, &scratch.name).unwrap();
            }
            _ => unreachable!(),
        }
        for (i, (input, model)) in inputs.iter().zip(models.iter()).enumerate() {
            let observed = check(scratch, reader, input, model);
            if i == 0 {
                *first_observed = observed;
            }
        }
        for table in [
            "jobs",
            "attempts",
            "idempotency_keys",
            "concurrency_reservations",
        ] {
            assert_eq!(scratch.count(table), 3, "{context:?} {table}");
        }
    }

    fn observed(&self) -> (bool, i64) {
        self.first_observed
    }
}

fn run_trace(
    dsn: &str,
    trace: &[(usize, u8, usize)],
    expected: Option<&[(bool, i64)]>,
    capture_final: bool,
) -> Vec<(PgJobReadback, Vec<(i64, String)>)> {
    let mut fixture = TraceFixture::new(dsn);
    // Every trace has a cancellation before resolution, a stale CAS, and a
    // replay. Generated actions then explore orderings across three Jobs.
    let prefix = [(0, 2, 0), (1, 4, 0), (1, 3, 3), (1, 2, 0), (2, 0, 0)];
    // Complete/replay terminal branches even for a shrunk trace.
    let suffix = [(1, 3, 3), (1, 2, 0), (0, 3, 1), (2, 3, 0), (2, 5, 0)];
    let (before, after): (&[_], &[_]) = if expected.is_some() {
        (&[], &[])
    } else {
        (&prefix, &suffix)
    };
    for (step, &(index, action, variant)) in before.iter().chain(trace).chain(after).enumerate() {
        fixture.advance(step, index, action, variant);
        if let Some(states) = expected {
            assert_eq!(fixture.observed(), states[step], "Quint step {step}");
        }
    }
    if !capture_final {
        return Vec::new();
    }
    fixture.inputs.iter().map(|input| {
        let snapshot = fixture.reader.observe_job_readonly(&input.job_id, &input.expected_source_sha256).unwrap();
        let events = fixture.scratch.admin.query(
            "SELECT event_sequence,event_type FROM job_events WHERE job_id=$1 ORDER BY event_sequence",
            &[&input.job_id],
        ).unwrap().iter().map(|row| (row.get(0), row.get(1))).collect();
        (snapshot, events)
    }).collect()
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_stateful_admission_cancel_terminal_matches_independent_reference() {
    let dsn = physical_pg_test_dsn();
    let completed = Cell::new(0u32);
    let config = Config {
        cases: CASES,
        rng_seed: RngSeed::Fixed(SEED),
        failure_persistence: None,
        ..Config::default()
    };
    let mut runner = TestRunner::new(config);
    let actions = proptest::collection::vec((0usize..3, 0u8..7, 0usize..4), 8..20);
    runner
        .run(&actions, |trace| {
            run_trace(&dsn, &trace, None, false);
            completed.set(completed.get() + 1);
            Ok(())
        })
        .unwrap();
    assert_eq!(completed.get(), CASES, "no empty or partial property run");
    eprintln!(
        "PG_STATEFUL_REFERENCE_PASS cases={} seed={SEED:#x}",
        completed.get()
    );
}

// Native ITF replay of the narrow existing PG reference model. The initial
// state is after admission; all subsequent states are checked against PG.
#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_quint_itf_refines_admission_cancel_terminal() {
    let dsn = physical_pg_test_dsn();
    let traces: Vec<serde_json::Value> = serde_json::from_str(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../formal/PgAdmissionTrace.itf.json"
    )))
    .unwrap();
    assert!(!traces.is_empty());
    let trace_count = traces.len();
    let mut steps = 0;
    let mut covered = std::collections::BTreeSet::new();
    let int = |v: &serde_json::Value, key: &str| -> i64 {
        v[key]["#bigint"].as_str().unwrap().parse().unwrap()
    };
    for trace in traces {
        let states = trace["states"].as_array().unwrap();
        assert!(states.len() > 1);
        assert_eq!(states[0]["cancelled"].as_bool(), Some(false));
        assert_eq!(int(&states[0], "outcome"), -1);
        let actions: Vec<_> = states[1..]
            .iter()
            .map(|v| {
                (
                    0,
                    u8::try_from(int(v, "actionCode")).unwrap(),
                    usize::try_from(int(v, "outcomeCode")).unwrap(),
                )
            })
            .collect();
        let expected: Vec<_> = states[1..]
            .iter()
            .map(|v| (v["cancelled"].as_bool().unwrap(), int(v, "outcome")))
            .collect();
        steps += actions.len();
        // Count only enabled stale/replay operations. Other requests are
        // genuine no-ops in this model; do not let them inflate coverage.
        for (previous, &(_, action, variant)) in states.iter().zip(&actions) {
            let outcome = int(previous, "outcome");
            if (action == 4 && outcome != -1) || (action == 5 && outcome == -1) {
                continue;
            }
            let requested = if matches!(action, 3 | 4) {
                i64::try_from(variant).unwrap()
            } else {
                -1
            };
            covered.insert((
                outcome,
                previous["cancelled"].as_bool().unwrap(),
                action,
                requested,
            ));
        }
        run_trace(&dsn, &actions, Some(&expected), false);
    }
    // Independent finite cross-product oracle, not a generator or count
    // pinned to the sampled corpus. Irrelevant request variants collapse.
    let mut required = std::collections::BTreeSet::new();
    for outcome in -1i64..i64::try_from(OUTCOMES.len()).unwrap() {
        for cancelled in [false, true] {
            for action in 0u8..7 {
                if (action == 4 && outcome != -1) || (action == 5 && outcome == -1) {
                    continue;
                }
                if matches!(action, 3 | 4) {
                    for requested in 0..i64::try_from(OUTCOMES.len()).unwrap() {
                        required.insert((outcome, cancelled, action, requested));
                    }
                } else {
                    required.insert((outcome, cancelled, action, -1));
                }
            }
        }
    }
    assert_eq!(covered, required, "enabled lifecycle matrix differs");
    eprintln!("PG_QUINT_MATRIX_PASS combinations={}", covered.len());
    eprintln!("PG_QUINT_ITF_PASS traces={trace_count} steps={steps}");
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_r4_independent_terminal_operations_commute_with_causal_controls() {
    let dsn = physical_pg_test_dsn();
    // Cancel intents have fixed positions in both runs. Only disjoint Job
    // terminal receipts are swapped; no physical dispatch or shared capacity admission.
    for a in 0..4 {
        for b in 0..4 {
            let aa = a as i64;
            let left = run_trace(
                &dsn,
                &[
                    (0, 2, 0),
                    (1, 2, 0),
                    (0, 3, a),
                    (1, 3, b),
                    (0, 5, 0),
                    (1, 5, 0),
                ],
                Some(&[
                    (true, -1),
                    (true, -1),
                    (true, aa),
                    (true, aa),
                    (true, aa),
                    (true, aa),
                ]),
                true,
            );
            let right = run_trace(
                &dsn,
                &[
                    (0, 2, 0),
                    (1, 2, 0),
                    (1, 3, b),
                    (0, 3, a),
                    (0, 5, 0),
                    (1, 5, 0),
                ],
                Some(&[
                    (true, -1),
                    (true, -1),
                    (true, -1),
                    (true, aa),
                    (true, aa),
                    (true, aa),
                ]),
                true,
            );
            assert_eq!(left, right, "disjoint terminal receipts a={a} b={b}");
        }
    }
    // Same Job: order changes durable cancellation standing (or, for orphan,
    // at least the event ordering). These operations must not be identified.
    for a in 0..4 {
        let aa = a as i64;
        let left = run_trace(
            &dsn,
            &[(0, 2, 0), (0, 3, a)],
            Some(&[(true, -1), (true, aa)]),
            true,
        );
        let right = run_trace(
            &dsn,
            &[(0, 3, a), (0, 2, 0)],
            Some(&[(false, aa), (a == 3, aa)]),
            true,
        );
        assert_ne!(left, right, "dependent cancel/terminal order a={a}");
    }
    eprintln!("PG_R4_TRACE_PASS independent_pairs=16 dependent_controls=4 traces=40 steps=208");
}

#[cfg(feature = "quint-model-trace")]
mod dynamic_trace {
    use super::*;
    // Dynamic upstream trace qualification uses the existing transaction fixture
    // and the existing PgAdmissionTrace model, not a second lifecycle oracle.
    #[derive(Debug, PartialEq, Eq, serde::Deserialize)]
    #[serde(rename_all = "camelCase")]
    struct QuintPgObservation {
        cancelled: bool,
        outcome: i64,
        action_code: i64,
        outcome_code: i64,
    }

    struct QuintPgDriver {
        fixture: Option<TraceFixture>,
        steps: usize,
        action_code: i64,
        outcome_code: i64,
    }

    impl Default for QuintPgDriver {
        fn default() -> Self {
            Self {
                fixture: None,
                steps: 0,
                action_code: -1,
                outcome_code: 0,
            }
        }
    }
    impl quint_connect::State<QuintPgDriver> for QuintPgObservation {
        fn from_driver(driver: &QuintPgDriver) -> quint_connect::Result<Self> {
            let (mut cancelled, outcome) = driver
                .fixture
                .as_ref()
                .expect("init must admit original jobs")
                .observed();
            if driver.steps > 0 && std::env::var_os("ORDIVON_QUINT_PG_NEGATIVE_CONTROL").is_some() {
                cancelled = !cancelled;
            }
            Ok(Self {
                cancelled,
                outcome,
                action_code: driver.action_code,
                outcome_code: driver.outcome_code,
            })
        }
    }
    impl quint_connect::Driver for QuintPgDriver {
        type State = QuintPgObservation;
        fn step(&mut self, step: &quint_connect::Step) -> quint_connect::Result {
            quint_connect::switch!(step {
                init => {
                    self.fixture = Some(TraceFixture::new(&physical_pg_test_dsn()));
                    self.steps = 0;
                    self.action_code = -1;
                    self.outcome_code = 0;
                }
                step(a: i64, v: i64) => {
                    self.fixture.as_mut().expect("initialized trace")
                        .advance(self.steps, 0, u8::try_from(a)?, usize::try_from(v)?);
                    self.steps += 1;
                    self.action_code = a;
                    self.outcome_code = v;
                    eprintln!("QUINT_NATIVE_PG_STEP");
                }
            })
        }
    }
    #[quint_connect::quint_run(
        spec = "../../formal/PgAdmissionTrace.qnt",
        max_samples = 12,
        max_steps = 20
    )]
    #[ignore = "requires explicit disposable PostgreSQL and Quint"]
    fn pg18_quint_connect_native_refinement() -> impl quint_connect::Driver {
        QuintPgDriver::default()
    }
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_mixed_cancel_terminal_observe_replay_history() {
    use std::time::Instant;
    let dsn = physical_pg_test_dsn();
    for (round, outcome) in ["failed", "orphaned"]
        .into_iter()
        .cycle()
        .take(12)
        .enumerate()
    {
        let mut scratch = Scratch::new(&dsn);
        scratch.qualify();
        let input = payload("mixed-key", "mixed-job", "mixed-workspace", 2);
        let mut setup = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
        assert_eq!(
            setup.admit(&input).unwrap(),
            PgAdmissionOutcome::Created(input.job_id.clone())
        );
        let cancel = PgCancelIntent {
            job_id: input.job_id.clone(),
            observed_at_ms: input.created_at_ms + 1,
            expected_source_sha256: input.expected_source_sha256.clone(),
        };
        let term = receipt(&input, &Model::default(), outcome);
        let clock = Instant::now();
        let gate = Arc::new(Barrier::new(5));
        let workers: Vec<_> = ["cancel","terminal","observe","terminal"].into_iter().enumerate().map(|(client, action)| {
            let mut store = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
            let (input,cancel,term,gate) = (input.clone(),cancel.clone(),term.clone(),gate.clone());
            thread::spawn(move || {
                gate.wait();
                let call = clock.elapsed().as_nanos() as u64;
                let response = match action {
                    "cancel" => match store.request_cancel_intent(&cancel) {
                        Ok(PgCancelOutcome::IntentRecorded(id)) => { assert_eq!(id,input.job_id); "recorded".into() },
                        Ok(PgCancelOutcome::Existing(id)) => { assert_eq!(id,input.job_id); "existing".into() },
                        Err(PgAdmissionError::Database(e)) if e.code()==Some(&postgres::error::SqlState::T_R_SERIALIZATION_FAILURE) => "aborted".into(),
                        other => panic!("cancel {other:?}"),
                    },
                    "terminal" => match store.commit_terminal_no_artifacts(&term) {
                        Ok(PgTerminalOutcome::Committed(id)) => { assert_eq!(id,input.job_id); "committed".into() },
                        Ok(PgTerminalOutcome::Existing(id)) => { assert_eq!(id,input.job_id); "existing".into() },
                        Err(PgAdmissionError::Blocked) => "blocked".into(),
                        Err(PgAdmissionError::Database(e)) if e.code()==Some(&postgres::error::SqlState::T_R_SERIALIZATION_FAILURE) => "aborted".into(),
                        other => panic!("terminal {other:?}"),
                    },
                    _ => match store.observe_job_readonly(&input.job_id,&input.expected_source_sha256).unwrap() {
                        PgJobReadback::Observed(s) => format!("{}:{}:{}:{}",s.desired_state,s.resolution.as_deref().unwrap_or("pending"),s.attempt_row_version,s.reservation_state),
                        other => panic!("observe {other:?}"),
                    },
                };
                serde_json::json!({"client":client,"call":call,"returned":clock.elapsed().as_nanos() as u64,"action":action,"response":response})
            })
        }).collect();
        gate.wait();
        let mut history: Vec<_> = workers.into_iter().map(|w| w.join().unwrap()).collect();
        drop(setup);
        let mut observer = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
        let call = clock.elapsed().as_nanos() as u64;
        let PgJobReadback::Observed(s) = observer
            .observe_job_readonly(&input.job_id, &input.expected_source_sha256)
            .unwrap()
        else {
            panic!("final read")
        };
        let returned = clock.elapsed().as_nanos() as u64;
        history.push(serde_json::json!({"client":4,"call":call,"returned":returned,"action":"observe","response":format!("{}:{}:{}:{}",s.desired_state,s.resolution.as_deref().unwrap_or("pending"),s.attempt_row_version,s.reservation_state)}));
        let model = Model {
            cancel_at: (s.desired_state == "cancelled").then_some(cancel.observed_at_ms),
            outcome: s
                .resolution
                .as_ref()
                .map(|o| OUTCOMES.into_iter().find(|x| *x == o).unwrap()),
        };
        check(&mut scratch, &mut observer, &input, &model);
        for table in [
            "jobs",
            "attempts",
            "idempotency_keys",
            "concurrency_reservations",
        ] {
            assert_eq!(scratch.count(table), 1);
        }
        let call = clock.elapsed().as_nanos() as u64;
        let response = match observer.commit_terminal_no_artifacts(&term) {
            Ok(PgTerminalOutcome::Existing(id)) => {
                assert_eq!(id, input.job_id);
                "existing"
            }
            Err(PgAdmissionError::Blocked) => "blocked",
            Ok(PgTerminalOutcome::Committed(id)) => {
                assert_eq!(id, input.job_id);
                "committed"
            }
            other => panic!("replay {other:?}"),
        };
        history.push(serde_json::json!({"client":5,"call":call,"returned":clock.elapsed().as_nanos() as u64,"action":"terminal","response":response}));
        let call = clock.elapsed().as_nanos() as u64;
        let PgJobReadback::Observed(s) = observer
            .observe_job_readonly(&input.job_id, &input.expected_source_sha256)
            .unwrap()
        else {
            panic!("replay read")
        };
        history.push(serde_json::json!({"client":5,"call":call,"returned":clock.elapsed().as_nanos() as u64,"action":"observe","response":format!("{}:{}:{}:{}",s.desired_state,s.resolution.as_deref().unwrap_or("pending"),s.attempt_row_version,s.reservation_state)}));
        let model = Model {
            cancel_at: (s.desired_state == "cancelled").then_some(cancel.observed_at_ms),
            outcome: s
                .resolution
                .as_ref()
                .map(|o| OUTCOMES.into_iter().find(|x| *x == o).unwrap()),
        };
        check(&mut scratch, &mut observer, &input, &model);
        // A new qualified read, not an automatic replay of a failed CAS,
        // supplies the fresh version if the Job remains unresolved.
        let fresh = receipt(&input, &model, outcome);
        let call = clock.elapsed().as_nanos() as u64;
        let fresh_outcome = observer.commit_terminal_no_artifacts(&fresh).unwrap();
        let response = match fresh_outcome {
            PgTerminalOutcome::Committed(id) => {
                assert_eq!(id, input.job_id);
                "committed"
            }
            PgTerminalOutcome::Existing(id) => {
                assert_eq!(id, input.job_id);
                "existing"
            }
        };
        assert_eq!(
            response,
            if model.outcome.is_none() {
                "committed"
            } else {
                "existing"
            }
        );
        history.push(serde_json::json!({"client":5,"call":call,"returned":clock.elapsed().as_nanos() as u64,"action":"fresh_terminal","response":response}));
        // Lose the local receipt, reconnect, observe, then exact replay.
        drop(observer);
        let mut observer = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
        let call = clock.elapsed().as_nanos() as u64;
        let PgJobReadback::Observed(s) = observer
            .observe_job_readonly(&input.job_id, &input.expected_source_sha256)
            .unwrap()
        else {
            panic!("recovery read")
        };
        history.push(serde_json::json!({"client":6,"call":call,"returned":clock.elapsed().as_nanos() as u64,"action":"observe","response":format!("{}:{}:{}:{}",s.desired_state,s.resolution.as_deref().unwrap_or("pending"),s.attempt_row_version,s.reservation_state)}));
        let expected = Model {
            outcome: Some(outcome),
            ..model
        };
        check(&mut scratch, &mut observer, &input, &expected);
        let call = clock.elapsed().as_nanos() as u64;
        assert_eq!(
            observer.commit_terminal_no_artifacts(&fresh).unwrap(),
            PgTerminalOutcome::Existing(input.job_id.clone())
        );
        history.push(serde_json::json!({"client":6,"call":call,"returned":clock.elapsed().as_nanos() as u64,"action":"fresh_terminal","response":"existing"}));
        check(&mut scratch, &mut observer, &input, &expected);
        eprintln!(
            "MIXED_HISTORY {}",
            serde_json::json!({"round":round,"outcome":outcome,"operations":history})
        );
    }
}
