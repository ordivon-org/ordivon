# Discord Gateway / Live Provider R1

Status: Agent 4 implementation candidate.

Composition base:
`git:c5fdf99fa4994f4e474c0da5742e172e79318e6b`
(Primary Provider R4 / Agent7 PASS_EXACT).

Preferred integrated runtime dependency:
`discord.py-self @ git+https://github.com/dolfies/discord.py-self@2ba64a9a997e151a9c259984e0a179b1fdf4aff4`.

Rollback dependency:
`discord.py-self==2.1.0`.

## Purpose

This module adds an on-demand Gateway/event lane next to the primary REST/user provider.
It does not replace the primary provider, local search, or DiscordChatExporter.

The live lane is intentionally practical:

- start only when an Agent/task needs live events;
- let discord.py-self own Gateway heartbeat/reconnect/resume behavior;
- normalize the event families most useful to Agent tasks;
- keep a lightweight local checkpoint for diagnostics and resumption awareness;
- stop cleanly after the capture/query window;
- no permanent daemon is required.

## Event surface

Normalized event families:

- `gateway.connect`
- `gateway.ready`
- `gateway.disconnect`
- `gateway.resumed`
- `message.create`
- `message.update` (raw event)
- `message.delete` (raw event)
- `message.bulk_delete`
- `reaction.add`
- `reaction.remove`
- `reaction.clear`
- `reaction.clear_emoji`
- `thread.create`
- `thread.update`
- `thread.delete` (raw)
- `thread.join`
- `thread.remove`
- thread member join/remove events.

Discord forum posts are represented by Discord threads, so thread create/update/delete covers the
core forum-post lifecycle. Provider-specific data remains available in the event `raw` field
when discord.py-self exposes it.


## Primary Provider R4 attachment

The adapter has two lifecycle modes.

Standalone mode creates its own `discord.Client`, logs in and runs
`client.start(token, reconnect=True)`.

Provider-attached mode accepts the existing Agent-3 `DiscordUserProvider`.
It registers event handlers on that exact client, calls
`provider.open_gateway(timeout=...)`, and reuses the provider's login/cache/Gateway session.

Closing an attached adapter only removes Agent-4 handlers. It does not close the primary provider
or perform a second login. This is the preferred composition path for Agent 6 when a task needs
direct REST/cache operations and live events in one process.

## Raw Gateway extension

`capture_raw_gateway=True` constructs a client with debug events enabled and listens for
`on_socket_raw_receive`.

Only opcode 0 dispatch packets are emitted as `gateway.raw_dispatch`; heartbeat/control packets
are ignored. This extension is off by default because standard normalized listeners already cover
common events and emitting both would duplicate traffic.

It is intended for newly introduced Discord dispatch types that discord.py-self has not modeled
yet.

R7 raw-debug compatibility: pinned discord.py-self invokes the raw receive hook before JSON decoding, so the callback may carry a mapping, JSON text, or JSON bytes. The adapter normalizes those forms to one object representation and emits only opcode-0 dispatches. Malformed or non-object input and control opcodes are ignored. This closes Agent7 P7-GW-01.


### Attached-provider raw capture

Agent 3 constructs its provider client with ordinary `discord.Client()`, whose exact pinned
2.1.0 default is `enable_debug_events=False`.

In provider-attached mode, requesting `capture_raw_gateway=True` therefore temporarily enables
the existing client's debug-event flag. If a Gateway websocket already exists, the adapter also
temporarily switches only that websocket's receive logger to `debug_log_receive` so raw dispatches
become observable immediately. If the adapter starts the Gateway, the upstream websocket factory
uses the temporary flag when constructing the socket.

Detach restores the provider's previous debug setting and removes only debug websocket hooks that
were introduced by this adapter. A provider that already had debug events enabled remains enabled.

This closes the R4 defect where attached status reported raw capture enabled while the primary
provider client could not actually dispatch `socket_raw_receive`.

## Reconnect and checkpoint behavior

The adapter calls:

`client.start(token, reconnect=True)`

and therefore delegates in-process Gateway reconnect/resume to discord.py-self.

The upstream discord.py-self Gateway implementation retains session ID and sequence for RESUME and
dispatches socket raw receive data when debug events are enabled. Ordivon records:

- connection count;
- disconnect count;
- resume count;
- last Gateway sequence;
- SHA-256 digest of session ID (not the session ID itself);
- last normalized event ID/type/time;
- total emitted event count.

The checkpoint is an Agent-task convenience, not a claim that a new process can restore an old
Discord Gateway session. A process restart may start a fresh Discord session; historical gaps can
be reconciled through the primary REST/history provider or DCE when a task needs that.

## Queue behavior

The Gateway callback must not stall Discord heartbeat/dispatch processing because an Agent is slow.
The event queue is bounded. When full, the oldest queued event is dropped and newer events remain
available.

For tasks that require lossless durable capture, the Agent-facing integration should drain events
into Agent 5's storage/index layer or another durable sink quickly enough; the live adapter itself
does not pretend its in-memory queue is a durable event journal.

### Event identity / deduplication

A Gateway sequence is not assumed to identify exactly one normalized event. A single Discord
dispatch can fan out into multiple same-type semantic events, for example multiple thread-member
joins under one sequence.

The event ID therefore binds:
- session digest;
- Gateway sequence;
- event type;
- entity IDs;
- normalized payload/raw fingerprint.

Exact duplicate callbacks collapse, while distinct same-sequence events remain distinct.

This rule closes the executable R2 CEX where two `thread.member_join` events under sequence 100
kept only the first member.


Gateway lifecycle transitions are intentionally excluded from semantic deduplication. Two
`gateway.disconnect` (or connect/ready/resumed) callbacks can be distinct lifecycle episodes even
when no Discord dispatch advanced the Gateway sequence between them. Each lifecycle callback gets
a unique local transition event ID.

This closes the R3 CEX where two disconnect callbacks at one session/sequence incremented
`disconnect_count` to 2 while the event stream exposed only one transition.

## On-demand CLI

After the Discord dependency group is installed:

```bash
python -m workstation.discord_gateway_live \
  --seconds 15 \
  --max-events 200 \
  --checkpoint ~/.local/state/ordivon/discord-gateway.json
```

Credential source is the same practical loader as the primary provider:
explicit token file, configured token file env, token env, or the default local config path.

Optional raw dispatch diagnostics:

```bash
python -m workstation.discord_gateway_live --seconds 15 --raw-gateway
```


## Exact library compatibility

Pinned stable source was inspected from the Provider-compatible pinned environment:

- package: `discord.py-self==2.1.0`;
- metadata digest:
  `sha256:292d754098fba685eb4d59ae80510f9c5cf84b77f5051b405d2298e55409de5f`;
- installed `discord/client.py` digest:
  `sha256:028edc589b929f4da2bcf23d800d67f5ac77e1a1438aaaf7fd73814ad931e169`.

The exact state parser dispatches all normalized event names used by this adapter.
Source audit also found that `raw_thread_member_remove` has two valid provider signatures:
one raw event argument, or `(thread, member_id)`. The adapter explicitly supports both.

The stable source confirms:

- `Client.dispatch` looks up `on_<event>` instance attributes;
- `connect(reconnect=True)` carries session ID and sequence into provider RESUME;
- debug events expose `socket_raw_receive`;
- guild subscriptions materially affect message/reaction/thread event delivery;
- startup chunking can delay READY.

Therefore the adapter installs reversible `on_<event>` wrappers rather than assuming an
`add_listener` API.

### Upstream-current candidate

Agent 1 bound current upstream head to exact SHA:

`2ba64a9a997e151a9c259984e0a179b1fdf4aff4`

with source version `2.2.0a`, 65 commits ahead of the 2.1.0 release at that review.

The final-closure matrix executable-qualified this exact SHA with Provider R4 + Gateway R7.

Receipt:
`job-01a121bf-f118-7b23-b880-48504ba22d0a`
-> Provider R4 + Gateway R7 focused suite PASS (38/38).

Agent 1 also established full predecessor Provider/Gateway/API/Workstation execution against the
same exact SHA. The integrated dependency recommendation is therefore the immutable
`2ba64a9...` head, with released `discord.py-self==2.1.0` retained as rollback. Do not float
against mutable `master`.

The local Gateway fixes remain necessary under exact head: upstream still dispatches raw receive
data before JSON decode, so R7's string/bytes normalization is not made obsolete by the upgrade.

## Integration handoff

Agent 5 is the storage owner for incremental materialization. Its current successor provides
`import_gateway_events(...)` plus `observe_gateway_checkpoint(...)` and has executable evidence
for Agent4 message/event ingestion and dropped-event freshness projection. Agent4 therefore emits
the normalized event/checkpoint contract and does not duplicate canonical SQLite/FTS logic.

Agent 6 should keep live capture explicit and route historical/search-heavy questions to the local
index. Gateway remains live/event acquisition support, not a third generic query backend.

The normalized event envelope includes stable IDs, common guild/channel/thread/message/user IDs,
Gateway sequence when observable, a session digest, structured payload, and raw provider payload.

No custom client-session bridge or canary mailbox is required for the primary path under the
current Human baseline.

## Final-closure process evidence

Matt skills used for this closure:
- `user-agents/diagnosing-bugs` for the Agent7 raw-wire CEX loop;
- `user-agents/tdd` for the public raw-receive -> normalized-event regression seam;
- `user-agents/code-review` for the Provider-R4 fixed-point Standards/Spec review.

Fixed point: Provider R4 `c5fdf99fa4994f4e474c0da5742e172e79318e6b`.
Spec sources: canonical Work rev15, final-closure packet seq12278, and P7-GW-01.
