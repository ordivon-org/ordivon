from __future__ import annotations

import json
import subprocess
import sys
from itertools import product

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError
from ordivon_composition.effect_reconciliation_r1 import (
    main,
    qualify_execution_effect_frontier,
)

OP = "ordivon-exec:v1:runtime.windows:operation-one"
EFFECT = f"effect:{OP}"


def gateway_observation(
    *,
    state="reconcile_required",
    terminal=False,
    delivery="unknown",
    recovery=True,
):
    return {
        "schema_version": 1,
        "kind": "ordivon.gateway-execution-observation",
        "operation_ref": OP,
        "owner_id": "runtime.windows",
        "native_id": "operation-one",
        "capability": "muse.shell.echo",
        "state": state,
        "terminal": terminal,
        "delivery_disposition": delivery,
        "execution_disposition": "succeeded" if terminal else "unknown",
        "recovery_required": recovery,
        "exit_code": 0 if terminal else None,
    }


def graph(*, indexed=True):
    return {
        "authorityRefs": [EFFECT, "source:media"] if indexed else ["source:media"],
        "obligations": [
            {
                "id": "proof:write",
                "dependsOn": [EFFECT] if indexed else ["source:media"],
                "dependenciesComplete": True,
            },
            {
                "id": "proof:consumer",
                "dependsOn": ["proof:write"],
                "dependenciesComplete": True,
            },
            {
                "id": "proof:media",
                "dependsOn": ["source:media"],
                "dependenciesComplete": True,
            },
        ],
    }


def qualify(obs=None, *, indexed=True):
    return qualify_execution_effect_frontier(
        observation=gateway_observation() if obs is None else obs,
        expected_operation_ref=OP,
        proof_graph=graph(indexed=indexed),
    )


def standings(value):
    return {r["id"]: r["standing"] for r in value["selection"]["standingByObligation"]}


@pytest.mark.parametrize(
    "owner", ["runtime.linux", "runtime.windows", "runtime.harness", "external.pull"]
)
def test_native_owner_retirement_contract(owner, tmp_path):
    """Current route admission, not authentication of a historical record."""
    op = f"ordivon-exec:v1:{owner}:operation-one"
    obs = {**gateway_observation(), "owner_id": owner, "operation_ref": op}
    g = graph()
    g["authorityRefs"][0] = f"effect:{op}"
    g["obligations"][0]["dependsOn"] = [f"effect:{op}"]
    ob, gr = tmp_path / "ob.json", tmp_path / "gr.json"
    ob.write_text(json.dumps(obs))
    gr.write_text(json.dumps(g))
    cmd = [
        sys.executable,
        "-m",
        "ordivon_composition.effect_reconciliation_r1",
        str(ob),
        str(gr),
        "--expected-operation-ref",
        op,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if owner == "external.pull":
        assert proc.returncode != 0
        assert "identity mismatch" in proc.stderr and not proc.stdout
        with pytest.raises(CircuitContractError, match="identity mismatch"):
            qualify_execution_effect_frontier(
                observation=obs, expected_operation_ref=op, proof_graph=g
            )
    else:
        assert proc.returncode == 0, proc.stderr
        result = qualify_execution_effect_frontier(
            observation=obs, expected_operation_ref=op, proof_graph=g
        )
        assert json.loads(proc.stdout) == result
        assert result["recommendedNextRead"] == "RECONCILE_ORIGINAL_OPERATION"
        assert result["automaticRetryAdmissible"] is False
        assert result["providerEffectEstablished"] is False
        assert result["proofReuseAdmissible"] is False
        assert standings(result) == {
            "proof:write": "UNKNOWN",
            "proof:consumer": "UNKNOWN",
            "proof:media": "REUSE_CANDIDATE",
        }


@pytest.mark.parametrize("owner_id", ["runtime.linux", "runtime.windows", "runtime.harness"])
@pytest.mark.parametrize("terminal", [False, True])
def test_gateway_native_reconciliation_required_is_actionable_not_a_protocol_error(
    owner_id, terminal
):
    """Runtime/Gateway may report a committed decision needing effect reconciliation.

    All three native Gateway execution owner routes must preserve the same
    causal identity and the Composition operator must not invent a retry.
    """
    native_id = "job-native-bound"
    op = f"ordivon-exec:v1:{owner_id}:{native_id}"
    effect = f"effect:{op}"
    observation = {
        **gateway_observation(
            state="succeeded" if terminal else "started",
            terminal=terminal,
            recovery=False,
            delivery="reconciliation_required",
        ),
        "owner_id": owner_id,
        "native_id": native_id,
        "operation_ref": op,
    }
    result = qualify_execution_effect_frontier(
        observation=observation,
        expected_operation_ref=op,
        proof_graph={
            "authorityRefs": [effect, "source:unrelated"],
            "obligations": [
                {"id": "proof:effect", "dependsOn": [effect], "dependenciesComplete": True},
                {
                    "id": "proof:outside",
                    "dependsOn": ["source:unrelated"],
                    "dependenciesComplete": True,
                },
            ],
        },
    )
    assert result["recommendedNextRead"] == "RECONCILE_ORIGINAL_OPERATION"
    assert result["operationRef"] == op
    assert result["effectRef"] == effect
    assert result["automaticRetryAdmissible"] is False
    assert result["providerEffectEstablished"] is False
    assert result["proofReuseAdmissible"] is False
    assert standings(result) == {"proof:effect": "UNKNOWN", "proof:outside": "REUSE_CANDIDATE"}


@pytest.mark.parametrize("delivery", ["committed", "unknown"])
def test_actual_pg_native_stop_lost_is_not_a_verified_terminal_effect(delivery):
    """Live PG cancellation yielded lost+committed and no runner result.

    Consumer must not mistake a mechanically converged control record for
    conclusive process delivery; a prior partial file effect remains possible.
    """
    operation = "ordivon-exec:v1:runtime.linux:job-native-stop-lost"
    effect = f"effect:{operation}"
    obs = {
        **gateway_observation(state="lost", terminal=True, delivery=delivery, recovery=False),
        "owner_id": "runtime.linux",
        "native_id": "job-native-stop-lost",
        "operation_ref": operation,
        "execution_disposition": "lost",
        "exit_code": None,
    }
    result = qualify_execution_effect_frontier(
        observation=obs,
        expected_operation_ref=operation,
        proof_graph={
            "authorityRefs": [effect, "source:independent"],
            "obligations": [
                {
                    "id": "proof:depends-on-effect",
                    "dependsOn": [effect],
                    "dependenciesComplete": True,
                },
                {
                    "id": "proof:independent",
                    "dependsOn": ["source:independent"],
                    "dependenciesComplete": True,
                },
            ],
        },
    )
    assert result["recommendedNextRead"] == "RECONCILE_ORIGINAL_OPERATION"
    assert result["automaticRetryAdmissible"] is False
    assert result["providerEffectEstablished"] is False
    assert {row["id"]: row["standing"] for row in result["selection"]["standingByObligation"]} == {
        "proof:depends-on-effect": "UNKNOWN",
        "proof:independent": "REUSE_CANDIDATE",
    }


@pytest.mark.parametrize("owner", ["runtime.linux", "runtime.windows", "runtime.harness"])
def test_c06_concrete_decision_matches_formal_policy_over_complete_finite_abstraction(owner):
    """Exhaust model inputs plus concrete disposition and nullable recovery."""
    op = f"ordivon-exec:v1:{owner}:operation-one"
    effect = f"effect:{op}"
    ordinary = {"started", "completed", "succeeded", "failed", "timed_out", "cancelled"}
    # Specify admissible non-reconciliation relations, not the production branch order.
    actions = {False: "OBSERVE_ORIGINAL_OPERATION", True: "VERIFY_DOMAIN_EFFECT_WITH_OWNER"}
    conclusive = {"succeeded", "failed", "timed_out", "cancelled"}
    for state, terminal, recovery, delivery, indexed, disposition in product(
        sorted(ordinary | {"reconcile_required", "lost", "orphaned"}),
        (False, True),
        (None, False, True),
        (None, "unknown", "in_progress", "committed", "reconciliation_required"),
        (False, True),
        (None, "succeeded", "failed", "timed_out", "cancelled", "lost", "orphaned"),
    ):
        obs = gateway_observation(
            state=state, terminal=terminal, recovery=recovery, delivery=delivery
        )
        obs.update(owner_id=owner, operation_ref=op, execution_disposition=disposition)
        g = graph(indexed=indexed)
        if indexed:
            g["authorityRefs"][0] = effect
            g["obligations"][0]["dependsOn"] = [effect]
        eligible = recovery is False and (
            (terminal and state in conclusive and disposition == state and delivery == "committed")
            or (
                not terminal
                and state in ordinary
                and disposition is None
                and delivery == "in_progress"
            )
        )
        expected = actions[terminal] if eligible else "RECONCILE_ORIGINAL_OPERATION"
        result = qualify_execution_effect_frontier(
            observation=obs, expected_operation_ref=op, proof_graph=g
        )
        assert isinstance(result["nonClaims"], list) and result["nonClaims"]
        assert all(isinstance(item, str) and item.strip() for item in result["nonClaims"])
        assert result["kind"] == "ordivon.task-local-external-effect-reconciliation-frontier"
        assert result["truthRole"] == "caller-supplied-gateway-shape-not-owner-authenticated"
        assert result["recommendedNextRead"] == expected
        assert result["operationRef"] == op
        assert result["effectRef"] == effect
        assert all(
            result[key] is False
            for key in (
                "automaticRetryAdmissible",
                "providerEffectEstablished",
                "proofReuseAdmissible",
            )
        )
        assert standings(result) == {
            "proof:write": "UNKNOWN",
            "proof:consumer": "UNKNOWN",
            "proof:media": "REUSE_CANDIDATE" if indexed else "UNKNOWN",
        }
        assert result["selection"]["unindexedChangeRefs"] == ([] if indexed else [effect])


@settings(max_examples=80, derandomize=True, database=None, deadline=None)
@given(
    observation=st.one_of(
        st.none(),
        st.booleans(),
        st.integers(),
        st.text(),
        st.lists(st.integers()),
        st.dictionaries(st.text(), st.integers(), max_size=4),
    )
)
@example(observation=None)
@example(observation=[])
@example(observation={"kind": "ordivon.gateway-execution-observation"})
def test_invalid_observation_envelope_is_typed_refusal(observation):
    with pytest.raises(CircuitContractError):
        qualify_execution_effect_frontier(
            observation=observation, expected_operation_ref=OP, proof_graph=graph()
        )


# Each representative belongs to a rejected equivalence class of the public
# envelope contract; correlate identity changes rather than relying on stale refs.
INVALID_FIELDS = {
    "kind": ("ordivon.fake-observation", None),
    "schema_version": (True, 0, 2, "1", None),
    "owner_id": (["external.pull"], {"id": "external.pull"}, True, 1, "external.pull"),
    "native_id": (None, 1, [], "", " padded", "x\n", "a:b"),
    "operation_ref": ("other", None),
    "terminal": ("false", 0, None),
    "recovery_required": ("false", 0, []),
    "delivery_disposition": ("maybe_committed", ["unknown"], {"state": "unknown"}, False, 0),
    "state": (None, 1, [], "", " started"),
    "capability": (None, 1, [], "", " echo"),
    "execution_disposition": (False, [], "", " "),
    "exit_code": (True, "0", 1.5, []),
}


@pytest.mark.parametrize("field,values", INVALID_FIELDS.items())
def test_invalid_field_equivalence_classes_are_typed_refusals(field, values):
    for value in values:
        obs = gateway_observation()
        obs[field] = value
        expected = OP
        if field in ("owner_id", "native_id") and isinstance(value, str):
            expected = f"ordivon-exec:v1:{obs['owner_id']}:{obs['native_id']}"
            obs["operation_ref"] = expected
        # Preserve the existing diagnostic contract for the two historical domains.
        match = {
            "owner_id": "Gateway observation identity mismatch",
            "delivery_disposition": "Gateway delivery disposition is unqualified",
        }.get(field)
        with pytest.raises(CircuitContractError, match=match):
            qualify_execution_effect_frontier(
                observation=obs, expected_operation_ref=expected, proof_graph=graph()
            )


@pytest.mark.parametrize(
    "proof_graph",
    [None, [], {}, {"authorityRefs": []}, {"authorityRefs": [], "obligations": [], "extra": True}],
)
def test_graph_requires_exact_shape(proof_graph):
    with pytest.raises(CircuitContractError):
        qualify_execution_effect_frontier(
            observation=gateway_observation(), expected_operation_ref=OP, proof_graph=proof_graph
        )


def test_operation_identity_must_match_the_expected_operation():
    obs = gateway_observation()
    obs["native_id"] = "other-attempt"
    with pytest.raises(CircuitContractError):
        qualify(obs)


@pytest.mark.parametrize(
    "case,change",
    [
        ("ok", {}),
        ("wrong_ref", {}),
        ("invalid", {"owner_id": ["external.pull"]}),
        ("invalid", {"owner_id": {"id": "external.pull"}}),
        ("invalid", {"delivery_disposition": ["unknown"]}),
        ("invalid", {"delivery_disposition": {"value": "unknown"}}),
        ("missing", {}),
        ("bad_json", {}),
        ("missing_graph", {}),
        ("missing_option", {}),
    ],
)
@pytest.mark.parametrize("entry", ["direct", "process"])
def test_cli_consumer_contract(case, change, entry, tmp_path, monkeypatch, capsys):
    """The same consumer relation applies to the callable and native CLI."""
    ob, gr = tmp_path / "gateway.json", tmp_path / "graph.json"
    ob.write_text(json.dumps({**gateway_observation(), **change}))
    gr.write_text(json.dumps(graph()))
    args = [str(ob), str(gr), "--expected-operation-ref", OP]
    if case == "wrong_ref":
        args[-1] += "-forged"
    elif case == "missing":
        ob.unlink()
    elif case == "bad_json":
        ob.write_text("{")
    elif case == "missing_graph":
        gr.unlink()
    elif case == "missing_option":
        args = args[:-2]
    if entry == "process":
        proc = subprocess.run(
            [sys.executable, "-m", "ordivon_composition.effect_reconciliation_r1", *args],
            capture_output=True,
            text=True,
        )
        status, out, err = proc.returncode, proc.stdout, proc.stderr
    else:
        monkeypatch.setattr(sys, "argv", ["effect-reconciliation", *args])
        try:
            status = main()
        except SystemExit as exc:
            status = exc.code if isinstance(exc.code, int) else 1
            if isinstance(exc.code, str):
                print(exc.code, file=sys.stderr)
        out, err = capsys.readouterr()
    if case == "ok":
        assert status == 0 and not err
        assert json.loads(out) == qualify()
    else:
        assert status != 0 and not out and "Traceback" not in err
        if case == "missing_option":
            assert status == 2
        else:
            assert "effect reconciliation refused:" in err
        if case == "wrong_ref":
            assert "identity mismatch" in err


@pytest.mark.parametrize("exit_code", [None, 7])
def test_succeeded_requires_zero_before_verification(exit_code):
    obs = gateway_observation(
        state="succeeded", terminal=True, recovery=False, delivery="committed"
    )
    obs["exit_code"] = exit_code
    result = qualify_execution_effect_frontier(
        observation=obs, expected_operation_ref=OP, proof_graph=graph()
    )
    assert result["recommendedNextRead"] == "RECONCILE_ORIGINAL_OPERATION"
