# Workstation authority boundary

Workstation v2 owns the execution node's **physical realization layer**: exact node-local
materialization/binding, generic host desired state, maintained local provider lifecycle,
physical recovery substrate, evidence binding, and bounded cross-owner handoff.

It does not acquire another owner's semantic authority merely because bytes, services,
providers, or compatibility carriers live under `platform/workstation/`.

## Canonical ownership rules

| Question | Authority |
| --- | --- |
| What exact software/device/provider materialization exists on this node? | Workstation / the natural inventory source |
| What exact caller-selected executable or provider binding is present? | Workstation |
| Should that capability be used for this task? | Consuming domain/agent |
| Was physical execution admitted and what happened to the Job/Attempt? | Runtime |
| Is a local service process active? | systemd/provider-native observation |
| Is a remote provider operation committed? | provider-native authoritative state |
| Is the result semantically correct for Host/Game/Research/Capital/etc.? | That consuming owner |
| Which network path/provider is valid? | Network |

## Non-equivalences

Agents MUST keep these distinctions explicit:

- file location != semantic ownership;
- declaration != physical availability;
- physical availability != task suitability;
- binding != execution admission;
- execution success != domain success;
- service active != semantic health;
- backup/restore completion != owner recovery acceptance;
- local provider maintenance != provider-native remote truth;
- historical migration acceptance != current live state.

## Current-state rule

Architecture and migration documents describe contracts and historical decisions. They are
not live probes. A question about current node state must reread the relevant natural source
(systemd/provider API/osquery/pacman/WinGet/Runtime/etc.) or run the owner-scoped consequence
verification. Dated inventory snapshots remain evidence only.

## Verification rule

- `workstation:ci` is the portable/queue-safe source verification path.
- `workstation:verify` includes `workstation:ci` and the current node consequence tests.
- Passing either proves only the assertions encoded by that verifier; neither grants consumer
  domain acceptance.

## Carrier and compatibility rule

A stable Workstation carrier may fence and delegate to another owner's immutable release, but
must not duplicate that owner's evolving domain semantics. Unknown Agent Automation actions are
therefore treated as effectful for release-admission fencing unless explicitly classified as
read-only.

Compatibility projections may remain while real consumers exist, but new consumers should bind
to the current Workstation v2 contract and legacy projections should be retired only after a
consumer census proves they are no longer required.

## Legacy implementation identifiers

Lower-case internal identifiers such as `operations_local`, `operations_*`, legacy file names,
metric labels, datasource UIDs, durable smoke/workflow identities such as `ordivon.operations.*`,
or **legacy persistent state locators** such as `/var/lib/ordivon/operations-v2/...` may remain where
renaming would require needless or risky migration. They are compatibility identities/locators only.
Human-facing current ownership is Workstation, and they must never be used to infer a separate
Operations authority.
