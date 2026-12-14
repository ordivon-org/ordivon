//! Real consumer tests: ingress, contained Jobs, protected Claims and catalog behavior.
use super::*;

#[cfg(test)]
mod pg_catalog_consumer_tests {
    use super::PgRuntimeServer;

    #[test]
    fn workspace_close_discovery_preserves_the_consumer_release_input() {
        let tool = PgRuntimeServer::catalog()
            .into_iter()
            .find(|item| item.name.as_ref() == "workspace.close")
            .expect("PG must expose workspace close");
        let schema = serde_json::to_value(&tool.input_schema).unwrap();
        assert_eq!(schema.pointer("/properties/consumerReleased/type"), Some(&serde_json::json!("boolean")));
        assert_eq!(schema.pointer("/properties/consumerReleased/default"), Some(&serde_json::json!(false)));
        assert!(!schema["required"].as_array().unwrap().contains(&serde_json::json!("consumerReleased")));
        assert!(tool.description.unwrap().contains("consumerReleased=true"));
    }

    #[test]
    fn job_observe_discovery_describes_the_real_gateway_wait_mode() {
        // The actual Gateway consumer calls change_or_terminal; the PG19
        // native HTTP MCP integration test executes that exact mode.
        let tool = PgRuntimeServer::catalog()
            .into_iter()
            .find(|item| item.name.as_ref() == "job.observe")
            .expect("PG must expose the consumed observation tool");
        let description = tool.description.expect("Agent-visible behavior contract");
        assert!(description.contains("change_or_terminal"), "{description}");
        assert!(!description.contains("not supported"), "{description}");
    }
}


#[cfg(test)]
mod claim_release_route_authority_tests {
    use super::*;

    #[test]
    fn standalone_claim_finalizer_cannot_admit_jobs_or_close_workspaces() {
        assert!(!ClaimReleaseIngress::DedicatedClaimOnly.may_release());
        assert!(!ClaimReleaseIngress::Ordinary.may_release());
        for name in CLAIM_ONLY_TOOL_NAMES {
            assert!(claim_only_route_guard(ClaimReleaseIngress::DedicatedClaimOnly, name).is_ok());
        }
        for forbidden in [
            "workspace.exec", "workspace.execPlan", "workspace.open",
            "workspace.close", "workspace.mutate", "job.cancel", "job.observe",
            "release.apply", "release.get", "artifact.content",
        ] {
            assert!(claim_only_route_guard(
                ClaimReleaseIngress::DedicatedClaimOnly, forbidden
            ).is_err(), "{forbidden}");
            assert!(claim_only_route_guard(
                ClaimReleaseIngress::DedicatedFinalizer, forbidden
            ).is_ok(), "existing same-PG Harness issuer mode must retain {forbidden}");
        }
        assert!(claim_release_route_guard(
            ClaimReleaseIngress::Ordinary.may_release(), "workspace.claim.release"
        ).is_err());
    }

    #[test]
    fn ordinary_ingress_must_never_inherit_finalizer_release_capability() {
        // Production may boot with no dedicated Harness profile at all. The
        // ordinary /mcp constructor must not silently permit raw Claim release.
        assert!(!ClaimReleaseIngress::Ordinary.may_release());
        assert!(!ClaimReleaseIngress::DedicatedFinalizer.may_release());
        assert!(claim_release_route_guard(
            ClaimReleaseIngress::Ordinary.may_release(),
            "workspace.claim.release"
        ).is_err());
        for (route, expected) in [
            (ClaimReleaseIngress::Ordinary, false),
            (ClaimReleaseIngress::DedicatedFinalizer, false),
            (ClaimReleaseIngress::DedicatedClaimOnly, false),
        ] {
            let catalog = PgRuntimeServer::catalog_for_route(false, route.may_release());
            assert_eq!(
                catalog.iter().any(|tool| tool.name.as_ref() == "workspace.claim.release"),
                expected,
            );
            assert_eq!(
                claim_release_route_guard(route.may_release(), "workspace.claim.release").is_ok(),
                expected,
            );
        }
    }

    #[test]
    fn raw_tool_dispatch_blocks_normal_known_key_but_not_claim_readback() {
        assert!(claim_release_route_guard(false, "workspace.claim.release").is_err());
        assert!(claim_release_route_guard(true, "workspace.claim.release").is_err());
        assert!(claim_release_route_guard(false, "workspace.claim.get").is_ok());
        assert!(claim_release_route_guard(false, "workspace.claim.reserve").is_ok());
        // Tool-name obfuscation cannot become an alternate release API.
        assert!(!PgRuntimeServer::catalog().iter().any(|t|
            t.name.as_ref() == "workspace.claim.release"));
        assert!(!PgRuntimeServer::catalog().iter().any(|t|
            t.name.as_ref() == "workspace.claim.release.legacy"));
        let isolated = PgRuntimeServer::catalog_for_route(false, false);
        let dedicated = PgRuntimeServer::catalog_for_route(false, true);
        assert!(!dedicated.iter().any(|t| t.name.as_ref() == "workspace.claim.release"));
        assert!(!isolated.iter().any(|t| t.name.as_ref() == "workspace.claim.release"));
        assert_eq!(dedicated.len(), isolated.len());
        assert!(isolated.iter().any(|t| t.name.as_ref() == "workspace.claim.reserve"));
        assert!(isolated.iter().any(|t| t.name.as_ref() == "workspace.claim.get"));
    }

    #[test]
    fn privileged_route_without_independent_domain_and_all_issued_os_receipt_cannot_release() {
        // This is the original real two-PG negative: a bearer/key/RunRef is
        // NOT an independently delivered complete original output set, nor
        // the OS manager's proof of no future spawn. Do not invent a false
        // authorization bit until an actual original finalizer exists.
        for ingress in [
            ClaimReleaseIngress::Ordinary,
            ClaimReleaseIngress::DedicatedFinalizer,
            ClaimReleaseIngress::DedicatedClaimOnly,
        ] {
            assert!(!ingress.may_release(), "{ingress:?}");
            assert!(claim_release_route_guard(
                ingress.may_release(), "workspace.claim.release"
            ).is_err(), "raw route {ingress:?} must hold original Claim");
            let catalog = PgRuntimeServer::catalog_for_route(false, ingress.may_release());
            assert!(!catalog.iter().any(|tool| tool.name.as_ref() == "workspace.claim.release"));
            for name in ["workspace.claim.reserve", "workspace.claim.get"] {
                assert!(catalog.iter().any(|tool| tool.name.as_ref() == name));
                assert!(claim_release_route_guard(ingress.may_release(), name).is_ok());
            }
        }
    }
}

#[cfg(test)]
mod authenticated_execution_profile_projection_tests {
    use super::*;

    #[test]
    fn only_bound_contained_profile_is_advertised_to_normal_agents() {
        let mut description=json!({
            "targets":[
                {"target":"local_linux","executionProfiles":["trusted_local","contained_local"]},
                {"target":"windows_native","executionProfiles":["trusted_local"]}
            ]
        });
        project_ingress_execution_profiles(&mut description,Some(ExecutionProfile::ContainedLocal));
        assert_eq!(description["targets"][0]["executionProfiles"],json!(["contained_local"]));
        assert_eq!(description["targets"][1]["executionProfiles"],json!(["trusted_local"]));
        let unchanged=description.clone();
        project_ingress_execution_profiles(&mut description,None);
        assert_eq!(description,unchanged);
    }

    #[test]
    fn root_release_qualified_catalog_count_differs_from_no_root_fixture() {
        // R62 real production release rolled back before acceptance because
        // the disposable/no-Root integration profile advertised 22 tools but
        // Root-qualified ordinary /mcp advertised 23 (release.apply added).
        // Keep these exact *route/identity/config* contracts distinct.
        let ordinary_without_release = PgRuntimeServer::catalog_for_route(false, false);
        let ordinary_with_release = PgRuntimeServer::catalog_for_route(true, false);
        assert_eq!(ordinary_without_release.len(), 22);
        assert_eq!(ordinary_with_release.len(), 23);
        assert!(!ordinary_without_release.iter().any(|t| t.name.as_ref() == "release.apply"));
        assert!(ordinary_with_release.iter().any(|t| t.name.as_ref() == "release.apply"));
        assert!(!ordinary_with_release
            .iter()
            .any(|t| t.name.as_ref() == "workspace.claim.release"));
        assert!(ordinary_with_release
            .iter()
            .any(|t| t.name.as_ref() == "release.get"));

        let dedicated_finalizer = PgRuntimeServer::catalog_for_route(true, true);
        assert_eq!(dedicated_finalizer.len(), 23);
        assert!(!dedicated_finalizer
            .iter()
            .any(|t| t.name.as_ref() == "workspace.claim.release"));

        // An authenticated ordinary contained-only profile cannot admit a
        // new Root release even when the operator's timer is configured.
        let mut ordinary_contained = ordinary_with_release;
        restrict_new_effect_catalog(
            &mut ordinary_contained,
            Some(ExecutionProfile::ContainedLocal),
        );
        assert_eq!(ordinary_contained.len(), 22);
        assert!(!ordinary_contained
            .iter()
            .any(|t| t.name.as_ref() == "release.apply"));

        // Claim-only is a third identity, NOT a finalization proof; only the
        // original pin reserve/get remain callable before independent Domain/OS.
        let mut claim_only = dedicated_finalizer;
        claim_only.retain(|t| CLAIM_ONLY_TOOL_NAMES.contains(&t.name.as_ref()));
        // workspace.get + Claim reserve/get remain available read-only;
        // the former raw release slot has been retired for every route.
        assert_eq!(claim_only.len(), 3);
        assert!(!claim_only.iter().any(|t| t.name.as_ref() == "release.apply"));
    }

    #[test]
    fn contained_ordinary_catalog_hides_new_operator_release_but_keeps_readback() {
        let mut catalog=PgRuntimeServer::catalog_for_route(true,false);
        assert!(catalog.iter().any(|tool|tool.name.as_ref()=="release.apply"));
        restrict_new_effect_catalog(&mut catalog,Some(ExecutionProfile::ContainedLocal));
        assert!(!catalog.iter().any(|tool|tool.name.as_ref()=="release.apply"));
        assert!(catalog.iter().any(|tool|tool.name.as_ref()=="release.get"));
        let exec=catalog.iter().find(|tool|tool.name.as_ref()=="workspace.exec").unwrap();
        assert!(exec.description.as_ref().unwrap().contains("contained_local-only"));
    }
}

#[cfg(test)]
mod direct_implicit_execution_profile_tests {
    use super::*;

    #[test]
    fn explicit_trusted_or_present_null_can_never_be_auto_reinterpreted() {
        assert!(profile_omitted_from_raw_tool_arguments(&json!({
            "execution":{"workspaceId":"ws-direct","executable":"/usr/bin/true"}
        })));
        for explicit in [
            json!({"execution":{"executionProfile":"trusted_local"}}),
            json!({"execution":{"executionProfile":"contained_local"}}),
            json!({"execution":{"executionProfile":null}}),
            json!({"notExecution":{}}),
        ] {
            assert!(!profile_omitted_from_raw_tool_arguments(&explicit));
        }
    }
}

#[cfg(test)]
mod pg_operation_contract_tests {
    use super::PgRuntimeServer;

    #[test]
    fn missing_key_options_equal_exhaustive_replay() {
        use super::super::{PgEffect, PgEffectMatch, PgInputKeyCompletion};
        use std::collections::{BTreeMap, BTreeSet};
        let names = ["a", "b", "c"];
        let keys = |mask: u8| {
            ["x", "y", "z"]
                .into_iter()
                .enumerate()
                .filter(|(bit, _)| mask & (1 << bit) != 0)
                .map(|(_, key)| key)
                .collect::<BTreeSet<_>>()
        };
        let mut counts = [0; 4];
        // Independent oracle: execute the coverage rule on every possible input
        // supplement, without using the producer's set grouping algorithm.
        for a in 1u8..8 {
            for b in 1u8..8 {
                for c in 1u8..8 {
                    let need = [a, b, c];
                    let covered = |s: u8| {
                        (0..3)
                            .filter(|&i| need[i] & !s == 0)
                            .map(|i| names[i])
                            .collect::<BTreeSet<_>>()
                    };
                    let mut want = BTreeMap::new();
                    for s in 1u8..8 {
                        let matches = covered(s);
                        if !matches.is_empty()
                            && (0..3).all(|i| s & (1 << i) == 0 || covered(s & !(1 << i)).is_empty())
                        {
                            want.insert(keys(s), matches);
                        }
                    }
                    let mut rows: Vec<_> = names
                        .iter()
                        .zip(need)
                        .map(|(name, mask)| {
                            let required_inputs: Vec<_> =
                                keys(mask).into_iter().map(str::to_owned).collect();
                            PgEffectMatch {
                                tool: name.to_string(),
                                effects: vec![PgEffect::Read],
                                missing_inputs: Some(required_inputs.clone()),
                                required_inputs,
                                non_null_input_by_success_key: Default::default(),
                            }
                        })
                        .collect();
                    let unique = want.values().filter(|set| set.len() == 1).count();
                    counts[unique] += 1;
                    for _ in 0..2 {
                        let got = PgInputKeyCompletion::alternatives(&rows).unwrap();
                        assert_eq!(got.len(), want.len());
                        assert_eq!(
                            got.into_iter()
                                .map(|entry| (entry.add_input_keys, entry.matching_tools))
                                .collect::<BTreeMap<_, _>>(),
                            want,
                            "{need:?}"
                        );
                        rows.reverse();
                    }
                }
            }
        }
        assert_eq!(counts, [43, 144, 144, 12]);
    }

    #[test]
    fn key_selection_agrees_with_finite_input_coverage() {
        use super::super::{pg_effect_matches, PgEffect, PgInputKeySelection as Choice};
        use serde_json::json;
        use std::collections::BTreeSet;
        use std::sync::Arc;

        let mut base = PgRuntimeServer::catalog_for_route(true, false)
            .into_iter()
            .find(|t| t.name == "workspace.get")
            .unwrap();
        base.description = None;
        base.annotations = None;
        let keys = |mask: usize| {
            ["x", "y"]
                .into_iter()
                .enumerate()
                .filter(|(bit, _)| mask & (1 << bit) != 0)
                .map(|(_, name)| name.to_owned())
                .collect::<BTreeSet<_>>()
        };
        let names = ["a", "b", "c", "d"];
        let tools: Vec<_> = names
            .iter()
            .enumerate()
            .map(|(mask, name)| {
                let mut tool = base.clone();
                tool.name = (*name).into();
                tool.input_schema = Arc::new(
                    json!({"type":"object","required":keys(mask)})
                        .as_object()
                        .unwrap()
                        .clone(),
                );
                tool
            })
            .collect();
        let budget = BTreeSet::from([PgEffect::Read]);
        let mut classes = [0; 5];
        for visible in 0usize..16 {
            let mut route: Vec<_> = (0..4)
                .filter(|i| visible & (1 << i) != 0)
                .map(|i| tools[i].clone())
                .collect();
            for available in [None, Some(0usize), Some(1), Some(2), Some(3)] {
                let bindings = available.map(keys);
                let expected: Vec<_> = (0usize..4)
                    .filter(|i| visible & (1 << i) != 0 && available.is_some_and(|k| i & !k == 0))
                    .map(|i| names[i])
                    .collect();
                let (index, choice) = match expected.as_slice() {
                    _ if visible == 0 => (0, Choice::NoVisibleMatch),
                    _ if available.is_none() => (1, Choice::KeysUnspecified),
                    [] => (2, Choice::MissingKeys),
                    [tool] => (3, Choice::UniqueKeyMatch { tool }),
                    _ => (
                        4,
                        Choice::AmbiguousKeyMatches {
                            tools: expected.clone(),
                        },
                    ),
                };
                classes[index] += 1;
                for _ in 0..2 {
                    let rows = pg_effect_matches(&route, &budget, None, bindings.as_ref(), None, None);
                    assert_eq!(
                        Choice::from_matches(&rows),
                        choice,
                        "{visible} {available:?}"
                    );
                    route.reverse();
                }
            }
        }
        assert_eq!(classes, [5, 15, 13, 28, 19]);
    }

    #[test]
    fn pg_effect_contract_survives_rmcp_without_prose() {
        let tools = PgRuntimeServer::catalog_for_route(true, false);
        let wire =
            serde_json::to_vec(&rmcp::model::ListToolsResult::with_all_items(tools)).unwrap();
        let listed: rmcp::model::ListToolsResult = serde_json::from_slice(&wire).unwrap();
        let mut contracts = std::collections::BTreeMap::new();
        for mut tool in listed.tools {
            tool.title = None;
            tool.description = None;
            tool.annotations = None;
            let row = serde_json::to_value(&tool).unwrap();
            let bound = &row["_meta"]["org.ordivon/operation"];
            assert_eq!(bound["version"], 1, "{}", tool.name);
            assert_eq!(bound["backend"], "postgres");
            let effects = bound["effects"].as_array().expect("nonempty effect bound");
            assert!(!effects.is_empty());
            assert!(
                contracts
                    .insert(tool.name.to_string(), effects.clone())
                    .is_none()
            );
        }
        assert_eq!(contracts["job.get"], ["read"]);
        assert_eq!(contracts["release.get"], ["read"]);
        assert!(contracts["job.observe"].iter().any(|v| v == "reconcile"));
        assert!(!contracts["job.observe"].iter().any(|v| v == "mayDispatch"));
        assert_ne!(contracts["job.cancel"], contracts["workspace.close"]);
        assert_ne!(contracts["job.observe"], contracts["release.apply"]);
        for name in ["workspace.exec", "workspace.execPlan"] {
            assert!(contracts[name].iter().any(|v| v == "opaque"));
        }
    }

    #[test]
    fn effect_budget_is_closed_and_scoped_to_visible_tools() {
        use super::super::{
            ExecutionProfile, PG_OPERATION, PgDescribeRequest, PgEffect, pg_effect_matches,
            restrict_new_effect_catalog,
        };
        use serde_json::json;
        use std::collections::BTreeSet;

        let within = |tools: &[rmcp::model::Tool], budget: &BTreeSet<PgEffect>| {
            pg_effect_matches(tools, budget, None, None, None, None)
        };
        let mut tools = PgRuntimeServer::catalog_for_route(true, false);
        let read = BTreeSet::from([PgEffect::Read]);
        assert!(within(&tools, &BTreeSet::new()).is_empty());
        let candidates = within(&tools, &read);
        let get = candidates.iter().find(|row| row.tool == "job.get").unwrap();
        assert_eq!(get.required_inputs, ["jobId"]);
        assert!(!candidates.iter().any(|row| row.tool == "job.observe"));

        // Each finite bound must fit itself but fail after removing any member.
        // A delegated program is not bounded even by a budget naming opaque.
        for tool in &tools {
            let op = &tool.meta.as_ref().unwrap().0[PG_OPERATION];
            let budget: BTreeSet<PgEffect> = serde_json::from_value(op["effects"].clone()).unwrap();
            let one = std::slice::from_ref(tool);
            assert_eq!(
                within(one, &budget).len(),
                usize::from(!budget.contains(&PgEffect::Opaque)),
                "{}",
                tool.name
            );
            for e in &budget {
                let mut less = budget.clone();
                less.remove(e);
                assert!(within(one, &less).is_empty(), "{}", tool.name);
            }
        }
        let deploy = BTreeSet::from([
            PgEffect::Read,
            PgEffect::Write,
            PgEffect::AdmitRelease,
            PgEffect::MayDeploy,
        ]);
        assert!(
            within(&tools, &deploy)
                .iter()
                .any(|r| r.tool == "release.apply")
        );
        restrict_new_effect_catalog(&mut tools, Some(ExecutionProfile::ContainedLocal));
        let constrained = within(&tools, &deploy);
        assert!(!constrained.iter().any(|r| r.tool == "release.apply"));
        assert!(constrained.iter().any(|r| r.tool == "release.get"));

        let tool = tools.iter_mut().find(|t| t.name == "job.get").unwrap();
        for bad in [
            json!([]),
            json!(["read", "read"]),
            json!(["future"]),
            json!(["read", "opaque"]),
            json!(null),
        ] {
            tool.meta.as_mut().unwrap().0.get_mut(PG_OPERATION).unwrap()["effects"] = bad;
            assert!(within(std::slice::from_ref(tool), &read).is_empty());
        }
        tool.meta = None;
        assert!(within(std::slice::from_ref(tool), &read).is_empty());

        for invalid in [
            json!({"effectBudget":["read","read"]}),
            json!({"unexpected": true}),
            json!({"effectBudget":["future"]}),
            json!({"schemaVersion":1,"effectBudget":"read"}),
        ] {
            assert!(serde_json::from_value::<PgDescribeRequest>(invalid).is_err());
        }
    }

    #[test]
    fn success_key_selection_uses_the_visible_contract_not_its_name_or_branch_order() {
        use super::super::{pg_effect_matches, PgEffect};
        use std::collections::BTreeSet;
        use std::sync::Arc;

        let read = BTreeSet::from([PgEffect::Read]);
        let mut tool = PgRuntimeServer::catalog_for_route(true, false)
            .into_iter()
            .find(|t| t.name == "workspace.get")
            .unwrap();
        let matches = |entry: &rmcp::model::Tool, field: &str| {
            !pg_effect_matches(
                std::slice::from_ref(entry),
                &read,
                None,
                None,
                Some(&BTreeSet::from([field.to_owned()])),
                None,
            )
            .is_empty()
        };
        tool.name = "operation_1".into();
        tool.description = None;
        tool.annotations = None;
        let mut schema = tool.output_schema.as_deref().unwrap().clone();
        schema
            .get_mut("oneOf")
            .unwrap()
            .as_array_mut()
            .unwrap()
            .reverse();
        tool.output_schema = Some(Arc::new(schema.clone()));
        assert!(matches(&tool, "closeObservation"));
        assert!(!matches(&tool, "error"));
        assert!(!matches(&tool, "blockers"));
        let result = schema
            .get_mut("$defs")
            .unwrap()
            .as_object_mut()
            .unwrap()
            .values_mut()
            .find(|entry| entry["properties"]["closeObservation"].is_object())
            .unwrap();
        result["required"]
            .as_array_mut()
            .unwrap()
            .retain(|field| field != "closeObservation");
        tool.output_schema = Some(Arc::new(schema));
        assert!(!matches(&tool, "closeObservation"));
        assert!(matches(&tool, "sourceStateDigest"));
        tool.output_schema = None;
        assert!(!matches(&tool, "sourceStateDigest"));
    }

    #[test]
    fn every_single_key_refinement_and_only_those_keys_yield_a_single_candidate() {
        use super::super::{pg_effect_matches, PgEffect, PgInputKeySelection as Choice};
        use serde_json::json;
        use std::collections::BTreeSet;
        use std::sync::Arc;
        let mut base = PgRuntimeServer::catalog_for_route(false, false)
            .into_iter()
            .find(|tool| tool.name == "workspace.get")
            .unwrap();
        base.description = None;
        base.annotations = None;
        let mut route = Vec::new();
        for (name, outputs) in [
            ("a", vec!["x", "y"]),
            ("b", vec!["y", "z"]),
            ("c", vec!["x", "z"]),
        ] {
            let mut tool = base.clone();
            tool.name = name.into();
            tool.output_schema = Some(Arc::new(
                json!({
                    "oneOf":[{"type":"object","required":outputs},{"$ref":"#/$defs/ToolErrorEnvelope"}]
                })
                .as_object()
                .unwrap()
                .clone(),
            ));
            route.push(tool);
        }
        let read = BTreeSet::from([PgEffect::Read]);
        let keys = BTreeSet::from(["workspaceId".to_owned()]);
        for visible in 0usize..8 {
            let surface: Vec<_> = route
                .iter()
                .enumerate()
                .filter(|(bit, _)| visible & (1 << bit) != 0)
                .map(|(_, tool)| tool.clone())
                .collect();
            let run = |success: &BTreeSet<String>| {
                pg_effect_matches(&surface, &read, None, Some(&keys), Some(success), None)
            };
            let rows = run(&BTreeSet::new());
            let choice = Choice::from_matches(&rows);
            let suggestions = choice.unique_by_additional_success_key(&surface);
            assert_eq!(suggestions.is_some(), visible.count_ones() > 1);
            if let Some(suggestions) = suggestions {
                for key in ["x", "y", "z", "error", "absent"] {
                    let refined = run(&BTreeSet::from([key.to_owned()]));
                    let actual = match refined.as_slice() {
                        [one] => Some(one.tool.as_str()),
                        _ => None,
                    };
                    assert_eq!(suggestions.get(key).copied(), actual, "{visible} {key}");
                }
            }
        }
    }
}

#[test]
fn pg_ceiling_has_no_implicit_fallback_or_opaque_grant() {
    use serde_json::json;
    for invalid in [
        json!(null),
        json!({}),
        json!("read"),
        json!(["read", "read"]),
        json!(["future"]),
    ] {
        assert!(serde_json::from_value::<PgEffectCeiling>(invalid).is_err());
    }
    let cap: PgEffectCeiling = serde_json::from_value(json!(["read", "opaque"])).unwrap();
    let mut tool = PgRuntimeServer::catalog()
        .into_iter()
        .find(|t| t.name == "job.get")
        .unwrap();
    assert!(pg_bounded_effects(&tool, &cap.0).is_ok());
    let op = &mut tool.meta.as_mut().unwrap().0;
    let original = op[PG_OPERATION].clone();
    for (k, value) in [
        ("version", json!(2)),
        ("backend", json!("other")),
        ("effects", json!([])),
        ("effects", json!(["read", "read"])),
        ("effects", json!(["read", "future"])),
        ("effects", json!(["read", "opaque"])),
    ] {
        let mut changed = original.clone();
        changed[k] = value;
        let mut altered = tool.clone();
        altered
            .meta
            .as_mut()
            .unwrap()
            .0
            .insert(PG_OPERATION.into(), changed);
        assert!(pg_bounded_effects(&altered, &cap.0).is_err());
    }
    tool.meta = None;
    assert!(pg_bounded_effects(&tool, &cap.0).is_err());
}

#[test]
fn stable_templates_do_not_share_caller_or_route_mutations() {
    let first = PgRuntimeServer::unscoped_catalog();
    let next = PgRuntimeServer::unscoped_catalog();
    assert!(
        std::ptr::eq(&first[0], &next[0]),
        "rebuilding static schemas on every call"
    );
    let mut local = PgRuntimeServer::catalog_for_route(false, false);
    let find = |t: &&Tool| t.name.as_ref() == "job.get";
    let old = first.iter().find(find).unwrap();
    local.iter_mut().find(|t| t.name == "job.get").unwrap().meta = None;
    let ready = PgRuntimeServer::catalog_for_route(true, false);
    assert!(ready.iter().any(|t| t.name == "release.apply"));
    assert!(!local.iter().any(|t| t.name == "release.apply"));
    assert_eq!(ready.iter().find(find).unwrap().meta, old.meta);
    assert!(old.meta.is_some());
}

#[test]
fn describe_preserves_every_query_key_in_one_mcp_object() {
    use serde_json::json;
    let tools = PgRuntimeServer::catalog_for_route(false, false);
    let input = &tools
        .iter()
        .find(|t| t.name == "runtime.describe")
        .unwrap()
        .input_schema;
    assert_eq!(input["type"], "object");
    assert_eq!(input["additionalProperties"], false);
    for union in ["anyOf", "oneOf"] {
        assert!(
            !input.contains_key(union),
            "root union loses sibling inputs"
        );
    }
    let mut q = json!({
        "schemaVersion":1, "projection":"selection", "effectBudget":["read"],
        "requiredEffects":["read"], "availableInputKeys":["workspaceId"],
        "requiredSuccessKeys":["sourceStateDigest"], "goalSuccessKeys":["closeProposal"]
    });
    let parse = |q| serde_json::from_value::<super::PgDescribeRequest>(q);
    let properties = input["properties"].as_object().unwrap();
    assert_eq!(
        properties.keys().collect::<Vec<_>>(),
        q.as_object().unwrap().keys().collect::<Vec<_>>()
    );
    parse(q.clone()).expect("conditional goal and required success are independent");
    for key in [
        "effectBudget",
        "requiredEffects",
        "availableInputKeys",
        "requiredSuccessKeys",
        "goalSuccessKeys",
    ] {
        let value = q[key].clone();
        q[key] = json!([value[0], value[0]]);
        assert!(parse(q.clone()).is_err(), "{key}: duplicate");
        q[key] = json!([true]);
        assert!(parse(q.clone()).is_err(), "{key}: invalid type");
        q[key] = value;
    }
}

#[test]
fn goal_key_coverage_is_derived_from_visible_typed_schemas() {
    use super::{pg_effect_matches, PgEffect, PgInputKeyCompletion, PgInputKeySelection};
    use std::collections::BTreeSet;
    let read = BTreeSet::from([PgEffect::Read]);
    let keyset = |k: &str| BTreeSet::from([k.to_owned()]);
    for (operation, base, input, goal) in [
        (
            "workspace.get",
            "workspaceId",
            "closeIntent",
            "closeProposal",
        ),
        ("job.get", "jobId", "artifactRead", "artifactRead"),
    ] {
        let mut tool = PgRuntimeServer::catalog()
            .into_iter()
            .find(|t| t.name == operation)
            .unwrap();
        tool.name = "operation_0".into();
        tool.description = None;
        tool.annotations = None;
        let required = keyset(goal);
        let route = std::slice::from_ref(&tool);
        assert!(pg_effect_matches(route, &read, None, None, Some(&required), None).is_empty());
        assert!(
            pg_effect_matches(route, &read, None, None, Some(&required), Some(&required))
                .is_empty()
        );
        assert!(pg_effect_matches(&[], &read, None, None, None, Some(&required)).is_empty());
        assert!(
            pg_effect_matches(route, &BTreeSet::new(), None, None, None, Some(&required))
                .is_empty()
        );
        assert!(
            pg_effect_matches(route, &read, None, None, None, Some(&keyset("error"))).is_empty()
        );
        assert!(
            pg_effect_matches(route, &read, None, None, None, Some(&keyset("kind"))).is_empty()
        );
        for mask in 0u8..4 {
            let (have, missing): (BTreeSet<_>, BTreeSet<_>) = [base, input]
                .into_iter()
                .map(str::to_owned)
                .partition(|s| mask & if s == base { 1 } else { 2 } != 0);
            let old = pg_effect_matches(route, &read, None, Some(&have), None, None);
            assert!(!serde_json::to_value(&old[0])
                .unwrap()
                .as_object()
                .unwrap()
                .contains_key("nonNullInputBySuccessKey"));
            let rows = pg_effect_matches(route, &read, None, Some(&have), None, Some(&required));
            let [m] = rows.as_slice() else {
                panic!("{operation} {mask}")
            };
            assert_eq!(
                m.non_null_input_by_success_key.as_ref().unwrap()[goal],
                input
            );
            assert_eq!(
                m.missing_inputs
                    .as_ref()
                    .unwrap()
                    .iter()
                    .cloned()
                    .collect::<BTreeSet<_>>(),
                missing
            );
            if mask == 3 {
                assert!(matches!(
                    PgInputKeySelection::from_matches(&rows),
                    PgInputKeySelection::UniqueKeyMatch { .. }
                ));
            } else {
                let alternatives = PgInputKeyCompletion::alternatives(&rows).unwrap();
                assert_eq!(alternatives.len(), 1);
                assert_eq!(
                    alternatives[0].add_input_keys,
                    missing.iter().map(String::as_str).collect::<BTreeSet<_>>()
                );
            }
        }
        std::sync::Arc::make_mut(&mut tool.input_schema)
            .get_mut("properties")
            .unwrap()
            .as_object_mut()
            .unwrap()
            .remove(input);
        assert!(pg_effect_matches(&[tool], &read, None, None, None, Some(&required)).is_empty());
    }
}

#[test]
fn goal_key_schema_accepts_plain_legacy_rows() {
    let desc = PgRuntimeServer::catalog()
        .into_iter()
        .find(|t| t.name == "runtime.describe")
        .unwrap();
    let schema = desc.output_schema.unwrap();
    let item = &schema["properties"]["effectMatches"]["items"];
    let field = "nonNullInputBySuccessKey";
    assert!(item["properties"].get(field).is_some());
    assert!(!item["required"]
        .as_array()
        .unwrap()
        .iter()
        .any(|k| k == field));
}

#[test]
fn goal_key_conjunction_respects_empty_and_malformed_required() {
    use super::{pg_effect_matches, PgEffect};
    use serde_json::json;
    use std::collections::BTreeSet;
    let mut t = PgRuntimeServer::catalog()
        .into_iter()
        .find(|t| t.name == "job.get")
        .unwrap();
    let matches = |t: &rmcp::model::Tool, keys: &[&str]| {
        pg_effect_matches(
            std::slice::from_ref(t),
            &BTreeSet::from([PgEffect::Read]),
            None,
            None,
            None,
            Some(&keys.iter().map(|s| s.to_string()).collect()),
        )
    };
    let rows = matches(&t, &["job", "artifactRead"]);
    assert_eq!(rows.len(), 1);
    let bindings = rows[0].non_null_input_by_success_key.as_ref().unwrap();
    assert_eq!(bindings.len(), 1);
    assert_eq!(bindings["artifactRead"], "artifactRead");
    assert!(matches(&t, &["job", "artifactRead", "unknown"]).is_empty());
    let mut schema = json!({"oneOf":[{"$ref":"#/$defs/ToolErrorEnvelope"}, {
        "type":"object","properties":{"artifactRead":{"x-ordivon-if-non-null-input":"artifactRead"}}
    }]});
    t.output_schema = Some(std::sync::Arc::new(schema.as_object().unwrap().clone()));
    assert_eq!(matches(&t, &["artifactRead"]).len(), 1);
    assert!(matches(&t, &["job", "artifactRead"]).is_empty());
    for invalid in [json!(false), json!([1]), json!(["job", "job"])] {
        schema["oneOf"][1]["required"] = invalid;
        t.output_schema = Some(std::sync::Arc::new(schema.as_object().unwrap().clone()));
        assert!(matches(&t, &["artifactRead"]).is_empty());
    }
}
