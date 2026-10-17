# Bootstrap Contract v5.2

This file is the smallest automation-facing contract.

## 1. Resolve protocol

At run start:

1. Check Ordivon Runtime availability.
2. If Runtime is healthy, resolve the local current/active Daily World-Model Brief protocol package.
3. Prefer a successor explicitly marked current/active by the natural local owner. Do not choose by filename recency alone.
4. Verify the selected package is readable and internally complete enough to run.
5. If current package verification succeeds, it is the only method contract for the run.

Do not use chat memory, cached prompt text, an old detached candidate or the automation fallback as if it were current local authority.

## 2. Resolve prior state independently

Protocol availability and prior-state availability are different questions.

Attempt to load a verified prior edition and/or ThreadState from the current state owner. Bind each prior-state claim to an identity/revision/digest when the owner exposes one.

If prior state cannot be verified, enter SNAPSHOT mode even when the full local protocol is available.

## 3. Fallback

Fallback is permitted only when Runtime/current local protocol cannot be verified. Fallback must still determine whether prior state exists; do not infer it from memory.

If the method fallback itself is used, complete the brief rather than aborting, but do not claim the local protocol was read.

## 4. Failure separation

Keep these independent:
- `protocolStatus = VERIFIED | FALLBACK`
- `stateStatus = VERIFIED | UNAVAILABLE | PARTIAL`
- `researchStatus = NORMAL | DEGRADED`

A healthy protocol does not imply statefulness. A healthy state store does not imply sufficient external evidence.

## 5. Product boundary

Runtime/Ordivon discovery is operational scaffolding. Do not place internal status in the external-world brief unless explicitly requested.