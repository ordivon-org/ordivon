# Host numeric representation and stable Gateway ABI

Host source PR #2624 establishes the exact JCS coordinate domain. Gateway
PR #2634 propagated the range into public tools/list, breaking compatibility
with installed 0.10.20. The production native SDK accepted a search ceiling
of 2^53 and a relation-list selector of 2^53; topic.resume returned the
natural cursor-ahead conflict. These are not persisted mutation operands.

Keep the original integer/nullable integer syntax, strict type validation
and native domain validators. The Gateway rejects non-integer values and
invalid mutation operands before forwarding. It forwards exact read selectors
without duplicating lower-bound checks; the installed and candidate Host
reject invalid read values at their own boundary. Work read and message search use their historic
PostgreSQL BIGINT selector bounds. Host owns persistence, horizon and CAS.
The ABI comparator distinguishes proved integer interval compatibility from
unknown or incompatible changes; release and authorization gates remain in place. The digest
describes the actual native tools/list, not the validator implementation.

Mutation coordinates remain in the Host V1 safe integer range; CAS leaves
room for its successor. No integer is rounded, clamped or recast. Legacy
bool, numeric text and float coercion is not a supported integer identity.

A relation-list empty page can echo its input cursor. The currently installed
Host accepts values above the safe integer range in this path, but the newer
Host canonical response budget cannot promise a lossless JCS/JS result for
those values. Gateway retains the installed Host behavior and does not
invent a second pagination contract. Future Host rollout must independently
qualify this compatibility boundary; consumers should use returned native
cursors rather than unsafe arbitrary cursor sentinels.

The native SDK tests exercise exact forwarding, negative cases, and the
full installed-vs-candidate ABI. These source witnesses do not qualify
installed Security or Host production release.
