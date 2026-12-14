//! Claim identity laws: test the actual typed input boundary, not PG or Git.
use super::*;
use proptest::prelude::*;
use proptest::test_runner::{Config, TestCaseResult, TestRunner};

fn check_claim_key(schema: u32, principal: (&str, bool), request: (&str, bool)) -> TestCaseResult {
    let expected = if schema != 1 {
        Some("schemaVersion")
    } else if !principal.1 {
        Some("principal")
    } else if !request.1 {
        Some("clientRequestId")
    } else {
        None
    };
    match (validate_key(schema, principal.0, request.0), expected) {
        (Ok(()), None) => (),
        (Err(e), Some(field)) => {
            prop_assert_eq!(e.code, RuntimeErrorCode::InvalidRequest);
            prop_assert_eq!(e.field.as_deref(), Some(field));
            prop_assert!(!e.retryable);
            prop_assert!(e.operation_id.is_none());
        }
        (actual, expected) => prop_assert!(false, "actual={:?}, expected={:?}", actual, expected),
    }
    Ok(())
}

fn identity_cases() -> Vec<(String, bool)> {
    vec![
        ("a".into(), true),
        ("𐀀".repeat(256), true),
        ("a b".into(), true),
        (String::new(), false),
        ("中".repeat(257), false),
        (" a".into(), false),
        ("a ".into(), false),
        ("a\nb".into(), false),
        ("a\u{0085}b".into(), false),
    ]
}

#[test]
fn invalid_identity_cannot_reach_pg_or_git() {
    // Exact historical regressions, expressed using the shared typed oracle.
    for (s, p, r) in [
        (2, ("principal", true), ("request", true)),
        (1, ("", false), ("request", true)),
        (1, ("principal", true), ("bad\nrequest", false)),
    ] {
        check_claim_key(s, p, r).unwrap();
    }
    // Exhaustive finite interaction coverage of declared identity classes.
    let cases = identity_cases();
    for schema in [0, 1, 2, u32::MAX] {
        for (p, valid_p) in &cases {
            for (r, valid_r) in &cases {
                check_claim_key(schema, (p, *valid_p), (r, *valid_r)).unwrap();
            }
        }
    }
    // Generate different scalar lengths and Unicode content; no byte-length assumption.
    let legal = prop::collection::vec(prop::sample::select(vec!['a', 'é', '中', '𐀀']), 1..=256)
        .prop_map(|chars| (chars.into_iter().collect::<String>(), true));
    let ids = prop_oneof![legal, prop::sample::select(cases)];
    let strategy = (prop_oneof![Just(1u32), any::<u32>()], ids.clone(), ids);
    let mut runner = TestRunner::new(Config {
        cases: 256,
        failure_persistence: None,
        ..Config::default()
    });
    runner
        .run(&strategy, |(schema, (p, vp), (r, vr))| {
            check_claim_key(schema, (&p, vp), (&r, vr))
        })
        .unwrap();
}
