"""Real protocol objects only: no external dispatch or WorkingSet mutation."""

from dataclasses import replace
from anc_canonical import canonical_digest
from ordivon_harness.ordivon.model import (
    AgentCallerIngressRef,
    AgentTurnCapabilities,
    AgentToolCall,
)
from ordivon_harness.working_view import (
    HarnessWorkingSetPin,
    HarnessWorkingSetSourceRef,
    AgentWorkingSetTransitionProposal,
    AgentCallerIngressPromotionProposal,
)
from ordivon_harness.tool_program_contract import (
    HarnessToolProgramAction,
    HarnessToolProgram,
    HarnessToolProgramStep,
    observation_ref,
)

POSITIVE = (
    "ext-working",
    "ext-promotion",
    "ext-program",
    "ext-legacy-cap",
    "ext-default-cap",
    "ext-null-result",
    "ext-null-diagnostics",
)
NEGATIVE = (
    "invalid-ext-gap",
    "invalid-ext-promotion",
    "invalid-ext-forward",
    "invalid-ext-double",
    "invalid-ext-count",
    "invalid-ext-raw-result",
)


def pin(slot="a"):
    return HarnessWorkingSetPin(
        slot, "source:fixture", "generation:1", canonical_digest({"slot": slot})
    )


def extend_request(request, label):
    if label == "invalid-ext-gap":
        request = replace(
            request, messages=request.messages + ({"role": "user", "content": "gap target"},)
        )
    if label in {"ext-working", "invalid-ext-gap", "ext-legacy-cap"}:
        return replace(
            request,
            capabilities=AgentTurnCapabilities(working_set_transition=True),
            working_set_refs=(HarnessWorkingSetSourceRef(pin(), 0, 1),),
        )
    if label in {"ext-promotion", "invalid-ext-promotion"}:
        return replace(
            request,
            capabilities=AgentTurnCapabilities(caller_ingress_promotion=True),
            caller_ingress_refs=(AgentCallerIngressRef(0, 0),),
        )
    if label in {"ext-program", "invalid-ext-forward", "invalid-ext-count", "invalid-ext-double"}:
        return replace(request, capabilities=AgentTurnCapabilities(tool_program=True))
    return request


def extend_result(result, label):
    if label == "ext-null-diagnostics":
        return replace(
            result,
            conclusion=None,
            tool_calls=(AgentToolCall("call:r7", "workspace.read", {"path": "PRIVATE_R6_DIAG"}),),
        )

    if label in {"ext-working", "invalid-ext-gap", "ext-legacy-cap"}:
        return replace(
            result,
            conclusion=None,
            working_set_transition=AgentWorkingSetTransitionProposal(
                "attempt:next", (pin(),), "PRIVATE_R6_WORKING"
            ),
        )
    if label in {"ext-promotion", "invalid-ext-promotion"}:
        return replace(
            result,
            conclusion=None,
            caller_ingress_promotion=AgentCallerIngressPromotionProposal(
                "attempt:next", "caller", (0, 2), "PRIVATE_R6_PROMOTION"
            ),
        )
    if label in {"ext-program", "invalid-ext-forward", "invalid-ext-count", "invalid-ext-double"}:
        return replace(
            result,
            conclusion=None,
            tool_program_action=HarnessToolProgramAction(
                "action:fixture",
                HarnessToolProgram(
                    (
                        HarnessToolProgramStep("a", "workspace.read", {"path": "PRIVATE_R6_PATH"}),
                        HarnessToolProgramStep(
                            "b", "workspace.read", {"nested": [observation_ref("a", "data", 0)]}
                        ),
                    ),
                    {"result": observation_ref("b", "result")},
                ),
            ),
        )
    return result


def rewrite_extension(store, run, label, rewrite):
    if label in {"ext-null-result", "ext-null-diagnostics", "invalid-ext-raw-result"}:
        from ordivon_harness.ordivon.model import AgentTurnResult

        last = store.list_run_events(run)[-1]
        raw = store.get_object(last.data["resultObjectDigest"], expected_kind="agent-turn-result")
        original = AgentTurnResult.from_dict(raw)
        if label == "ext-null-diagnostics":
            raw["toolCalls"][0]["providerArguments"] = {
                "error": None,
                "rawDigest": None,
                "preview": None,
            }
        else:
            raw.update(
                effectiveModelId=None,
                workingSetTransition=None,
                callerIngressPromotion=None,
                toolProgramAction=None,
            )
        normalized = AgentTurnResult.from_dict(raw)
        assert normalized.digest == original.digest
        ref = store.put_object(raw, kind="agent-turn-result")
        assert ref.digest != original.digest
        rewrite(
            store,
            last,
            resultObjectDigest=ref.digest,
            resultDigest=ref.digest if label == "invalid-ext-raw-result" else normalized.digest,
        )
        return

    from ordivon_harness.ordivon.model import AgentTurnRequest

    if label in {"ext-legacy-cap", "ext-default-cap", "invalid-ext-gap", "invalid-ext-promotion"}:
        history = store.list_run_events(run)[1:]
        raw = store.get_object(
            history[0].data["requestObjectDigest"], expected_kind="agent-turn-request"
        )
        if label == "ext-legacy-cap":
            raw["capabilities"].pop("toolProgram")
        elif label == "ext-default-cap":
            raw["capabilities"] = AgentTurnCapabilities().to_dict()
            raw["callerIngressRefs"] = []
            raw["workingSetRefs"] = []
        elif label == "invalid-ext-gap":
            raw["workingSetRefs"][0]["requestMessageStartIndex"] = 1
            raw["workingSetRefs"][0]["requestMessageEndIndex"] = 2
        else:
            raw["callerIngressRefs"] = []
        ref = store.put_object(raw, kind="agent-turn-request")
        # Historical wire may differ, but source semantic dispatch digest is
        # the reconstructed current value, not the raw wire object digest.
        if not label.startswith("invalid-"):
            original = AgentTurnRequest.from_dict(raw)
            assert (
                original.dispatch_digest
                == store.get_object(
                    history[0].data["providerCallRecordObjectDigest"],
                    expected_kind="harness-provider-call-record",
                )["requestDigest"]
            )
        prev = None
        for event in history:
            prev = rewrite(store, event, requestObjectDigest=ref.digest, previousRecordDigest=prev)
    elif label in {"invalid-ext-forward", "invalid-ext-count", "invalid-ext-double"}:
        last = store.list_run_events(run)[-1]
        raw = store.get_object(last.data["resultObjectDigest"], expected_kind="agent-turn-result")
        if label == "invalid-ext-forward":
            raw["toolProgramAction"]["program"]["steps"][0]["arguments"] = observation_ref(
                "b", "data"
            )
        elif label == "invalid-ext-count":
            raw["toolProgramAction"]["physicalToolCalls"] = 3
        else:
            raw["conclusion"] = {
                "status": "candidate_completed",
                "summary": "conflicting action",
                "artifactRefs": [],
                "evidenceRefs": [],
                "unresolvedUnknowns": [],
            }
        ref = store.put_object(raw, kind="agent-turn-result")
        rewrite(store, last, resultObjectDigest=ref.digest, resultDigest=ref.digest)
