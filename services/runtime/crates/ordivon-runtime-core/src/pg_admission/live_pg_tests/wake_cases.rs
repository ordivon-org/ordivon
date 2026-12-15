//! Native terminal writer plus the opt-in, additive PostgreSQL wake projection.
use super::*;

const EVENT: &str = "runtime/linux-pg/job-wake/5";
const OBSERVE: &str = "SELECT wake_observe('topic:wake',7,false)";
const BIND: &str = "SELECT wake_bind('linux-pg','job-wake','topic:wake',7)";
const CLAIM: &str = "SELECT lease_token::text FROM wake_claim('topic:wake',30000)";
const SETTLE: &str = "SELECT wake_settle($1,'topic:wake',7,'host:receipt:1')";

fn setup() -> (Scratch, PgAdmissionStore, PgTerminalNoArtifacts) {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let db = &mut scratch.admin;
    let migration = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../sql/pg_wake_v1.sql"
    ));
    db.batch_execute(migration).unwrap();
    let mut store = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    let input = payload("wake", "job-wake", "workspace-wake", 2);
    store.admit(&input).unwrap();
    let terminal = PgTerminalNoArtifacts {
        attempt_id: input.attempt_id.clone(),
        expected_row_version: 0,
        terminal_state: "failed".into(),
        result_digest: "sha256:result".into(),
        reason_code: "NATIVE_PG_TEST".into(),
        exit_code: Some(3),
        finished_at_ms: 1234578,
        expected_source_sha256: input.expected_source_sha256.clone(),
    };
    (scratch, store, terminal)
}

fn commit(store: &mut PgAdmissionStore, terminal: &PgTerminalNoArtifacts) {
    assert_eq!(
        store.commit_terminal_no_artifacts(terminal).unwrap(),
        PgTerminalOutcome::Committed("job-wake".to_owned())
    );
}

fn yes(db: &mut Client, sql: &str) -> bool {
    db.query_one(sql, &[]).unwrap().get(0)
}

#[test]
#[ignore = "requires isolated ORDIVON_PG_TEST_DSN"]
fn pg18_wake_terminal_replay_late_enrollment_and_transport_separation() {
    let (mut scratch, mut store, terminal) = setup();
    let db = &mut scratch.admin;
    commit(&mut store, &terminal);
    assert_eq!(
        store.commit_terminal_no_artifacts(&terminal).unwrap(),
        PgTerminalOutcome::Existing("job-wake".to_owned())
    );
    assert!(db.query("TABLE wake_outbox", &[]).unwrap().is_empty());
    assert!(yes(db, OBSERVE) && yes(db, BIND) && yes(db, BIND));
    assert!(!yes(
        db,
        "SELECT wake_bind('windows','job-wake','topic:wake',7)"
    ));
    assert!(db
        .query("SELECT * FROM wake_claim('topic:other',30000)", &[])
        .unwrap()
        .is_empty());
    let claim = db
        .query_one(
            "SELECT event_id,status,lease_token::text FROM wake_claim('topic:wake',30000)",
            &[],
        )
        .unwrap();
    let event = claim.get::<_, String>(0);
    assert_eq!(event, EVENT);
    assert_eq!(claim.get::<_, String>(1), "failed");
    let token = claim.get::<_, String>(2);
    assert!(db
        .query_one("SELECT wake_accept($1,$2::text::uuid)", &[&event, &token])
        .unwrap()
        .get::<_, bool>(0));
    assert!(yes(
        db,
        "SELECT accepted_at IS NOT NULL AND business_status='pending' FROM wake_outbox"
    ));
    assert!(db.query(CLAIM, &[]).unwrap().is_empty());
    for expected in ["applied", "duplicate"] {
        assert_eq!(
            db.query_one(SETTLE, &[&event]).unwrap().get::<_, String>(0),
            expected
        );
    }
    for sql in [
        "SELECT wake_settle($1,'topic:other',7,'host:receipt:1')",
        "SELECT wake_settle($1,'topic:wake',8,'host:receipt:1')",
        "SELECT wake_settle($1,'topic:wake',7,'host:conflict')",
    ] {
        assert_eq!(
            db.query_one(sql, &[&event]).unwrap().get::<_, String>(0),
            "rejected"
        );
    }
    assert!(db
        .execute("UPDATE wake_receipts SET outcome='stale'", &[])
        .is_err());
    assert!(db.execute("DELETE FROM wake_watch", &[]).is_err());
    assert_eq!(scratch.count("wake_receipts"), 1);
}

// Each worker reconnects independently, with no inherited lease/state.
fn race(schema: &str, sql: &str) -> Vec<String> {
    let barrier = Barrier::new(6);
    thread::scope(|scope| {
        let workers: Vec<_> = (0..6)
            .map(|_| {
                scope.spawn(|| {
                    let mut c = Client::connect(&physical_pg_test_dsn(), NoTls).unwrap();
                    c.batch_execute(&format!(
                        "SET search_path TO {schema};SET statement_timeout='8s'"
                    ))
                    .unwrap();
                    barrier.wait();
                    c.query_opt(sql, &[]).unwrap().map(|r| r.get(0))
                })
            })
            .collect();
        workers
            .into_iter()
            .filter_map(|w| w.join().unwrap())
            .collect()
    })
}

#[test]
#[ignore = "requires isolated ORDIVON_PG_TEST_DSN"]
fn pg18_wake_terminal_crash_retry_and_competing_consumers() {
    let (mut scratch, mut store, terminal) = setup();
    assert!(yes(&mut scratch.admin, OBSERVE) && yes(&mut scratch.admin, BIND));
    let interrupted = super::crash_cut_cases::interrupt_commit(
        &mut scratch,
        &physical_pg_test_dsn(),
        "JOB_TERMINAL",
        |writer| writer.commit_terminal_no_artifacts(&terminal),
        |s| assert_eq!(s.count("wake_outbox"), 0),
    );
    assert!(matches!(interrupted, Err(PgAdmissionError::UnknownCommit)));
    assert_eq!(scratch.count("wake_outbox"), 0);
    // Only the fixture knows the blocked backend died before commit.
    commit(&mut store, &terminal);
    let winners = race(&scratch.name, CLAIM);
    assert_eq!(winners.len(), 1);
    let db = &mut scratch.admin;
    db.execute(
        "UPDATE wake_delivery SET lease_until=clock_timestamp()-interval '1 second'",
        &[],
    )
    .unwrap();
    for sql in [
        "SELECT wake_accept($1,$2::text::uuid)",
        "SELECT wake_pause($1,$2::text::uuid,'timeout')",
    ] {
        assert!(!db
            .query_one(sql, &[&EVENT, &winners[0]])
            .unwrap()
            .get::<_, bool>(0));
    }
    let renewed = db.query_one(CLAIM, &[]).unwrap().get::<_, String>(0);
    assert_ne!(winners[0], renewed);
    assert!(!db
        .query_one(
            "SELECT wake_accept($1,$2::text::uuid)",
            &[&EVENT, &winners[0]]
        )
        .unwrap()
        .get::<_, bool>(0));
    assert!(db
        .query_one(
            "SELECT wake_pause($1,$2::text::uuid,'http_410')",
            &[&EVENT, &renewed]
        )
        .unwrap()
        .get::<_, bool>(0));
    assert!(yes(db,"SELECT pause_reason='http_410' AND accepted_at IS NULL AND business_status='pending' FROM wake_outbox"));
    let results = race(
        &scratch.name,
        "SELECT wake_settle(event_id,topic_id,revision,'host:receipt:1') FROM wake_outbox",
    );
    assert_eq!(results.iter().filter(|s| *s == "applied").count(), 1);
    assert_eq!(results.iter().filter(|s| *s == "duplicate").count(), 5);
    assert_eq!(scratch.count("wake_receipts"), 1);
}

#[test]
#[ignore = "requires isolated ORDIVON_PG_TEST_DSN"]
fn pg18_wake_projection_rejects_invalid_evidence_and_unsafe_integers() {
    for state in [
        "failed",
        "timed_out",
        "orphaned",
        "lost",
        "cancelled",
        "succeeded",
    ] {
        let (mut scratch, mut store, mut terminal) = setup();
        // Accepted -> timeout/success is correctly blocked by the native writer.
        // Advance the normal PG dispatch fence in the disposable fixture,
        // without calling the launcher or claiming a physical process ran.
        if matches!(state, "timed_out" | "succeeded") {
            let input = payload("wake", "job-wake", "workspace-wake", 2);
            allocate_fixture(&mut scratch, &input);
            let bundle = format!("sha256:{}", "b".repeat(64));
            store
                .commit_bundle_ready_pg(&PgBundleReady {
                    attempt_id: input.attempt_id.clone(),
                    expected_row_version: 0,
                    bundle_digest: bundle.clone(),
                    observed_at_ms: input.created_at_ms + 1,
                    expected_source_sha256: input.expected_source_sha256.clone(),
                })
                .unwrap();
            store
                .mark_dispatch_issued_pg(
                    &PgDispatchIssued {
                        attempt_id: input.attempt_id,
                        expected_row_version: 1,
                        expected_bundle_digest: bundle,
                        observed_at_ms: input.created_at_ms + 2,
                        expected_source_sha256: input.expected_source_sha256,
                    },
                    None,
                    None,
                )
                .unwrap();
            terminal.expected_row_version = 2;
        }
        terminal.terminal_state = state.into();
        terminal.exit_code = if state == "succeeded" { Some(0) } else { None };
        let db = &mut scratch.admin;
        assert!(yes(db, OBSERVE) && yes(db, BIND));
        commit(&mut store, &terminal);
        assert_eq!(
            scratch.count("wake_outbox"),
            i64::from(!matches!(state, "cancelled" | "succeeded"))
        );
    }
    let (mut scratch, mut store, terminal) = setup();
    commit(&mut store, &terminal);
    let db = &mut scratch.admin;
    assert!(yes(db, OBSERVE) && yes(db, BIND));
    assert!(yes(
        db,
        "SELECT wake_observe('topic:edge',9007199254740991,false)"
    ));
    assert!(db
        .query(
            "SELECT wake_observe('topic:edge',9007199254740992,false)",
            &[]
        )
        .is_err());
    for sql in [
        "UPDATE job_events SET event_sequence=9007199254740992 WHERE event_type='JOB_TERMINAL'",
        "UPDATE job_events SET detail_digest='sha256:bad' WHERE event_type='JOB_TERMINAL'",
        "UPDATE jobs SET resolution='succeeded'",
        "UPDATE attempts SET state='orphaned'",
    ] {
        let mut tx = db.transaction().unwrap();
        tx.execute(sql, &[]).unwrap();
        assert!(tx.query("TABLE wake_outbox", &[]).unwrap().is_empty());
        tx.rollback().unwrap();
    }
    assert!(yes(db, "SELECT wake_observe('topic:wake',7,true)"));
    assert!(!yes(db, OBSERVE));
    assert_eq!(
        db.query_one(SETTLE, &[&EVENT]).unwrap().get::<_, String>(0),
        "stale"
    );
    assert!(db.query(CLAIM, &[]).unwrap().is_empty());
}

// Bounded refinement: every length-4 word over claim, accept, pause,
// supersede and settle, including retries. Check every prefix against
// an independent in-memory state. No wall-clock expiry in this model.
#[test]
#[ignore = "requires isolated ORDIVON_PG_TEST_DSN"]
fn pg18_wake_all_four_step_traces_refine_delivery_and_receipt_model() {
    let (mut scratch, mut store, terminal) = setup();
    commit(&mut store, &terminal);
    let db = &mut scratch.admin;
    assert!(yes(db, OBSERVE) && yes(db, BIND));
    for mut trace in 0..5_u32.pow(4) {
        let mut tx = db.transaction().unwrap();
        let (mut leased, mut accepted, mut paused, mut stale) = (false, false, false, false);
        let mut receipt = None;
        for _ in 0..4 {
            let action = trace % 5;
            trace /= 5;
            match action {
                0 => {
                    let can_claim = !leased && !stale && receipt.is_none();
                    assert_eq!(tx.query_opt(CLAIM, &[]).unwrap().is_some(), can_claim);
                    leased |= can_claim;
                }
                1 | 2 => {
                    let sql = if action == 1 {
                        "SELECT wake_accept(event_id,lease_token) FROM wake_delivery"
                    } else {
                        "SELECT wake_pause(event_id,lease_token,'timeout') FROM wake_delivery"
                    };
                    let can_commit = leased && !accepted && !paused;
                    assert_eq!(
                        tx.query_opt(sql, &[])
                            .unwrap()
                            .is_some_and(|row| row.get::<_, bool>(0)),
                        can_commit
                    );
                    accepted |= can_commit && action == 1;
                    paused |= can_commit && action == 2;
                }
                3 => {
                    tx.query_one("SELECT wake_observe('topic:wake',8,false)", &[])
                        .unwrap();
                    assert!(!tx.query_one(OBSERVE, &[]).unwrap().get::<_, bool>(0));
                    stale = true;
                }
                _ => {
                    let outcome = if stale { "stale" } else { "applied" };
                    let expected = if receipt.is_some() {
                        "duplicate"
                    } else {
                        outcome
                    };
                    assert_eq!(
                        tx.query_one(SETTLE, &[&EVENT]).unwrap().get::<_, String>(0),
                        expected
                    );
                    receipt.get_or_insert(outcome);
                }
            }
            let row=tx.query_one("SELECT accepted_at IS NOT NULL,pause_reason IS NOT NULL,business_status,(SELECT count(*) FROM wake_receipts) FROM wake_outbox",&[]).unwrap();
            assert_eq!(row.get::<_, bool>(0), accepted);
            assert_eq!(row.get::<_, bool>(1), paused);
            assert_eq!(
                row.get::<_, String>(2),
                receipt.unwrap_or(if stale { "stale" } else { "pending" })
            );
            assert_eq!(row.get::<_, i64>(3), i64::from(receipt.is_some()));
        }
        tx.rollback().unwrap();
    }
}
