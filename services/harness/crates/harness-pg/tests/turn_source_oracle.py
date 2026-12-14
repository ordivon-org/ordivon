"""Differential corpus from the original Python constructors and decoders.

Labels identify semantic mutations, not implementation file layout. No PG,
network, external effects, or dependencies beyond the locked source package.
"""

from copy import deepcopy
import itertools
import json
from anc_canonical import canonical_bytes, canonical_digest
from ordivon_harness.ordivon.model import AgentTurnRequest, AgentTurnResult
from turn_extension_fixture import extend_request, extend_result, pin
from ordivon_harness.ordivon.model import AgentRunConclusion, AgentTurnCapabilities
from ordivon_harness.tool_program_contract import observation_ref

digest = canonical_digest({"fixture": "r7"})
request = AgentTurnRequest(
    "harness-run:r7",
    "turn:r7",
    1,
    "assignment:r7",
    digest,
    digest,
    ({"role": "user", "content": "synthetic"}, {"role": "user", "content": "next"}),
    (),
    {"wallTimeMs": 10, "modelRetries": 2, "maxTurns": 3},
)
result = AgentTurnResult(
    "model-call:r7",
    "model:test",
    None,
    (),
    AgentRunConclusion("candidate_completed", "synthetic"),
    {},
    "stop",
    digest,
)
n = 0


def emit(kind, label, raw, expected_valid):
    global n
    try:
        decoded = (AgentTurnRequest if kind == "request" else AgentTurnResult).from_dict(raw)
        expected = decoded.dispatch_digest if kind == "request" else decoded.digest
    except ValueError, TypeError, KeyError:
        expected = None
    assert (expected is not None) == expected_valid, (kind, label)
    print(
        json.dumps(
            {
                "kind": kind,
                "label": label,
                "wire": canonical_bytes(raw).decode(),
                "digest": expected,
            },
            ensure_ascii=True,
        )
    )
    n += 1


def mutated(kind, label, base, change, valid):
    raw = deepcopy(base)
    change(raw)
    emit(kind, label, raw, valid)


# Capability truth table: current and historical shape. The promotion
# capability requires an actual ingress reference, so provide one here.
for flags in itertools.product((False, True), repeat=4):
    for legacy in (False, True):
        if legacy and flags[3]:
            continue
        raw = request.to_dict()
        raw["capabilities"] = dict(
            zip(
                (
                    "workingSetTransition",
                    "callerIngressPromotion",
                    "workingSetHistory",
                    "toolProgram",
                ),
                flags,
            )
        )
        raw["capabilities"]["conclusion"] = True
        if legacy:
            raw["capabilities"].pop("toolProgram")
        if flags[1]:
            raw["callerIngressRefs"] = [{"callerMessageIndex": 10**40, "requestMessageIndex": 1}]
        emit("request", f"caps-{flags}-{legacy}", raw, True)
for label in ("ext-working", "ext-promotion", "ext-program"):
    emit("request", label, extend_request(request, label).to_dict(), True)
    emit("result", label, extend_result(result, label).to_dict(), True)

raw = request.to_dict()
raw.update(capabilities=None, callerIngressRefs=[], workingSetRefs=[])
emit("request", "explicit-defaults", raw, True)
for field in ("wallTimeMs", "modelRetries"):
    mutated(
        "request",
        f"budget-{field}",
        raw,
        lambda x, f=field: x["remainingBudget"].update({f: 1234}),
        True,
    )
for field in (
    "conclusion",
    "workingSetTransition",
    "callerIngressPromotion",
    "workingSetHistory",
    "toolProgram",
):
    base = request.to_dict()
    base["capabilities"] = AgentTurnCapabilities().to_dict()
    mutated(
        "request",
        "nonboolean-" + field,
        base,
        lambda x, f=field: x["capabilities"].update({f: 1}),
        False,
    )
mutated(
    "request", "false-conclusion", base, lambda x: x["capabilities"].update(conclusion=False), False
)
mutated(
    "request",
    "promotion-without-refs",
    base,
    lambda x: x["capabilities"].update(callerIngressPromotion=True),
    False,
)
mutated(
    "request", "unknown-capability", base, lambda x: x["capabilities"].update(other=True), False
)
base = extend_request(request, "ext-promotion").to_dict()
for indexes, valid in [
    ([(0, 0), (1, 1)], True),
    ([(9, 1), (10, 0)], True),
    ([(10, 0), (9, 1)], False),
    ([(0, 0), (0, 1)], False),
    ([(0, 0), (1, 0)], False),
    ([(0, 2)], False),
    ([(-1, 0)], False),
    ([(True, 0)], False),
    ([(10**100, 1)], True),
]:
    mutated(
        "request",
        f"ingress-{indexes}",
        base,
        lambda x, i=indexes: x.update(
            callerIngressRefs=[{"callerMessageIndex": c, "requestMessageIndex": r} for c, r in i]
        ),
        valid,
    )
base = extend_request(request, "ext-working").to_dict()
for slots, ranges, valid in [
    (("a", "b"), ((0, 1), (1, 2)), True),
    (("a", "b"), ((0, 1), (0, 2)), False),
    (("a", "b"), ((0, 1), (2, 3)), False),
    (("b", "a"), ((0, 1), (1, 2)), False),
    (("a", "a"), ((0, 1), (1, 2)), False),
    (("a",), ((0, 3),), False),
    (("a",), ((1, 2),), False),
    (("a",), ((0, 0),), False),
    (("a",), ((True, 2),), False),
]:
    mutated(
        "request",
        f"ranges-{slots}-{ranges}",
        base,
        lambda x, s=slots, r=ranges: x.update(
            workingSetRefs=[
                {
                    "pin": pin(slot).to_dict(),
                    "requestMessageStartIndex": a,
                    "requestMessageEndIndex": b,
                }
                for slot, (a, b) in zip(s, r)
            ]
        ),
        valid,
    )
for length in (0, 1, 32, 33):
    base = extend_result(result, "ext-promotion").to_dict()
    mutated(
        "result",
        f"promotion-count-{length}",
        base,
        lambda x, n=length: x["callerIngressPromotion"].update(callerMessageIndexes=list(range(n))),
        1 <= length <= 32,
    )
for indexes, valid in [
    ([0, 1], True),
    ([9, 10], True),
    ([10, 9], False),
    ([1, 1], False),
    ([False], False),
    ([-1], False),
    ([10**90], True),
]:
    mutated(
        "result",
        f"promotion-index-{indexes}",
        base,
        lambda x, i=indexes: x["callerIngressPromotion"].update(callerMessageIndexes=i),
        valid,
    )
base = extend_result(result, "ext-working").to_dict()
for slots, valid in [
    ((), True),
    (("a", "b"), True),
    (("b", "a"), False),
    (("a", "a"), False),
    (("é", "🧩"), True),
]:
    mutated(
        "result",
        f"transition-{slots}",
        base,
        lambda x, s=slots: x["workingSetTransition"].update(pins=[pin(v).to_dict() for v in s]),
        valid,
    )
base = extend_result(result, "ext-program").to_dict()
for count in (0, 1, 2, 32, 33):

    def steps(x, n=count):
        p = x["toolProgramAction"]
        p["program"]["steps"] = [
            {"stepId": str(i), "toolName": "read", "arguments": {}} for i in range(n)
        ]
        p["program"]["outputs"] = {}
        p["physicalToolCalls"] = n

    mutated("result", f"steps-{count}", base, steps, 1 <= count <= 32)
for count in (0, 1, 32, 33):
    mutated(
        "result",
        f"outputs-{count}",
        base,
        lambda x, n=count: x["toolProgramAction"]["program"].update(
            outputs={str(i): 0 for i in range(n)}
        ),
        count <= 32,
    )
for path, valid in [
    ([], False),
    (["data"], True),
    ([0], True),
    (["a"] * 16, True),
    (["a"] * 17, False),
    ([True], False),
    ([-1], False),
    ([" "], False),
    ([10**70], True),
]:
    mutated(
        "result",
        f"path-{path}",
        base,
        lambda x, p=path: x["toolProgramAction"]["program"]["steps"][1].update(
            arguments={"ref": {"$harnessObservationRef": {"stepId": "a", "path": p}}}
        ),
        valid,
    )
for target, valid in [("a", True), ("b", False), ("later", False)]:
    mutated(
        "result",
        "ref-" + target,
        base,
        lambda x, t=target: x["toolProgramAction"]["program"]["steps"][1].update(
            arguments={"nested": [observation_ref(t, "data")]}
        ),
        valid,
    )
mutated(
    "result",
    "literal-marker",
    base,
    lambda x: x["toolProgramAction"]["program"]["steps"][0].update(
        arguments={"$harnessObservationRef": {"stepId": "unknown", "path": []}, "ordinary": True}
    ),
    True,
)
mutated(
    "result",
    "duplicate-step",
    base,
    lambda x: x["toolProgramAction"]["program"]["steps"][1].update(stepId="a"),
    False,
)
mutated(
    "result",
    "count-mismatch",
    base,
    lambda x: x["toolProgramAction"].update(physicalToolCalls=3),
    False,
)
mutated(
    "result",
    "count-bool",
    base,
    lambda x: x["toolProgramAction"].update(physicalToolCalls=True),
    False,
)
mutated(
    "result",
    "double-action",
    base,
    lambda x: x.update(conclusion=result.to_dict()["conclusion"]),
    False,
)
mutated("result", "no-action", base, lambda x: x.pop("toolProgramAction"), False)
mutated(
    "result",
    "unresolved-output",
    base,
    lambda x: x["toolProgramAction"]["program"].update(
        outputs={"ref": observation_ref("unknown", "data")}
    ),
    False,
)
# Exact canonical program byte boundary, including structural overhead.
base = deepcopy(base)
p = base["toolProgramAction"]["program"]
p["steps"][0]["arguments"] = {"padding": ""}
delta = 131072 - len(canonical_bytes(p))
for extra in (-1, 0, 1):
    mutated(
        "result",
        f"program-bytes-{extra}",
        base,
        lambda x, n=delta + extra: x["toolProgramAction"]["program"]["steps"][0][
            "arguments"
        ].update(padding="x" * n),
        extra <= 0,
    )
raw = result.to_dict()
raw.update(
    effectiveModelId=None,
    workingSetTransition=None,
    callerIngressPromotion=None,
    toolProgramAction=None,
)
emit("result", "legacy-explicit-nulls", raw, True)
raw = result.to_dict()
raw["conclusion"] = None
raw["toolCalls"] = [
    {
        "toolCallId": "tool:1",
        "name": "read",
        "arguments": {},
        "providerArguments": {"error": None, "rawDigest": None, "preview": None},
    }
]
emit("result", "legacy-tool-null-diagnostics", raw, True)
mutated(
    "result",
    "partial-diagnostics",
    raw,
    lambda x: x["toolCalls"][0]["providerArguments"].update(error="bad"),
    False,
)
mutated(
    "result",
    "duplicate-call-id",
    raw,
    lambda x: x["toolCalls"].append(deepcopy(x["toolCalls"][0])),
    False,
)
assert n >= 90, n
