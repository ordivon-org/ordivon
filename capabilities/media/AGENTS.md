# Ordivon Media — Agent entry

Scope: `capabilities/media/`. Inherit the monorepo `AGENTS.md`; follow this Owner's actual source and interfaces. Media owns medium-specific projection and Studio creative/technical semantics. It **does not** own Runtime Jobs, Workstation installations, source facts, Artifact bytes, external publication or human preference.

## Start from the consumer, not the tool

1. Name the final consumer, source revision/SourceCut, intended audience and what outcome needs to change. Decide if this is an ordinary source-native projection or an authored Media responsibility. If Media adds no needed semantic transformation, stop and use the source Owner directly.
2. If Studio work is needed, discover the current action schema with `python3 scripts/studio-agent-surface.py` from this directory. This imports only `agent_surface_contracts.py` (the one authoritative schema), not the implementation adapters; it needs no `.venv` or `node_modules`. Import the `agent_surface.py` executor only after a selected action names a real consumer.
3. For production-specific work call `studio_production_standing` and ground **one** `productionId` in caller/owner intent before `studio_production_context`. Never infer current intent from directory sort, Git timestamps or Output status.
4. A selected `studio_*` action enters `agent_surface.py`, which validates its JSON Schema **before** importing its natural capability owner. Do not import every Media implementation to call one action, and do not add a parallel dispatcher or registry. An invalid action must not load the equipment, Production or processing implementation.
5. Select existing capabilities by required postcondition, exact inputs, tool read-back and source/version. Use the actual action schemas, package entrypoints, `processing/profiles/*.json`, selected Production/Claims, native tests and formal models directly; **do not** duplicate them into a new registry or invent an extra broker.
6. Only after selection, materialize relevant dependencies or submit the compiled physical effect through Runtime. Parameterized Python-only context queries may use `mise exec -- python3 scripts/materialize-python.py` and `.venv/bin/python scripts/studio-agent-surface.py`; do not install renderer dependencies for discovery. Bind resulting receipt/bytes to the **real consuming Production/Output/Claim** before declaring a result.

## Mature media engines first: build production capability, not filler output

When changing Studio architecture, the deliverable is a **more capable real
consumer workflow**, not a larger number of demo videos, experiments, assets,
or custom abstractions. Read the existing
[external-capability-evaluation Skill](../../.agents/skills/external-capability-evaluation/SKILL.md)
and the [compositional-contracts Skill](../../.agents/skills/compositional-contracts/SKILL.md)
when a proposed replacement crosses an actual implementation boundary.

1. Select a real existing Production/Agent workflow, its editable source,
   intended Output, and the smallest missing capability. If the existing
   source Owner or native tool can solve it directly, do not open a new Media
   Production or build a wrapper.
2. Before writing new effects, timeline models, renderers or provider APIs,
   inspect the official mature implementation at an exact upstream commit,
   including source files, advertised interface, license, limitations, and
   the relevant native consumer. Use a **bounded/sparse checkout** when
   source inspection helps; avoid vendoring complete engines by default.
3. Reuse the appropriate native operator: FFmpeg/FFprobe for AV mechanics and
   technical observations; OpenTimelineIO for **editorial interchange**, not
   media rendering; Remotion for TypeScript/React programmatic motion; MLT
   only when an actual multitrack nonlinear-editing consumer needs its engine;
   OBS/libobs only for a real capture/live pipeline; Resolve through its
   supported native API for editable professional finishing. These are
   capability candidates, **not** mandatory dependencies or a new unified
   Studio engine. Remotion is source-available with license-specific terms,
   not an unrestricted OSI-open-source component.
4. Compare KEEP / DELETE-CUSTOM / DIRECT-REUSE / COMPOSE / MINIMAL-ADAPTER
   against exact local files and consumers. State what existing code or
   operational steps the adoption **removes**; reject a new abstraction
   that merely wraps a working mature tool without discharging a consumer
   obligation. Do not turn Creative Index, Asset, Runtime or Provider state
   into a second registry.
5. Check substitution at both boundaries: editable source and exact native
   result. Preserve timebase/ranges, media-reference identity, selected
   profile/adapter versions, tool effects, receipts, technical QC and the
   final consumer's ability to open, edit and use the Output. A native tool
   PASS is not a Production acceptance or publication claim.
6. Use an existing real Production for positive/read-back verification and
   only the minimal negative fixture necessary to falsify a changed
   contract. Do **not** create placeholder Productions, toy artworks, or
   repetitive media experiments to inflate capability or coverage counts.
   Keep source/licensing qualification, Git adoption, native execution and
   real downstream consumption as distinct evidence stages.

Prioritize changes that remove custom maintenance, increase editability,
shorten Agent workflows or prevent real delivery failures. Keep unqualified
external engines at REFERENCE_ONLY rather than installing speculative stacks.

## Route to existing capability

| Consumer needs | Existing Media entry / Owner boundary |
| --- | --- |
| Representation for an observer, no creative Production | `research/media/engineering-consumption/OMPC-v0.md`, source Owner retains truth |
| Existing Production and allowed source claims | `studio_production_standing` → selected `studio_production_context`; `production_context.py` |
| Existing creative assets and works | `studio_creative_index_query` / `creative_index.py`; derived navigation only; historical Library acceptance requires `selectedCatalogRelation` readback |
| Native inspection: video, audio, OTIO or timed text | `studio_processing_profiles` → `studio_processing_probe_plan` → Runtime → raw evidence; use `media-native-processing` Skill |
| Physical editing/render/capture capability | `studio_equipment_propose`; `equipment_discovery.py` → `equipment_capabilities.py` → `equipment_plan.py` (creative) / `equipment_plan_delivery.py` (cross-domain native producers); Workstation/Runtime own readiness/effect |
| Reuse empirical creative judgment | `studio_learning_context` and `research/expression/`; hypotheses do not become human-response facts |
| Installed dependencies | `studio_dependencies_status` → `studio_dependencies_propose`; no implicit installation |
| Selected bytes and recovery | `assets.py`, Production Asset/Blob records and Artifact/byte authority; no automatic second store |
| External distribution | Destination/provider Owner; output approval and physical publication are distinct |

The [consumer-grounded directory audit](docs/directory-audit.md) records current directory responsibilities, retention boundaries, naming decisions, and implementation seams. It is navigation, not a substitute for real source/consumer inspection.

The [per-LEGO capability reference](docs/capability-reference.md) maps current implementations, Human tasks, Agent inputs and evidence boundaries. It is navigation only, never a new registry.

The `agent_surface_contracts.tool_definitions()` schema is the wire contract; directory names, doc prose, `README` tables and Skill descriptions are discovery aids, not alternate API authorities. Don't parse arbitrary narrative files to reconstruct existing action contracts.

## Composition and evidence

Use OL with the mathematical structure needed by the selected media property; no universal declaration is required. For formal-first change selection, inspect `formal/README.md` and `tools/formal/verify.py` first. Use existing Lean and Z3 sources; name source-bound SPECIFICATION, MODEL, PROOF, implementation-refinement witness and actual consumer separately. A formal model result alone does not authorize deletion of an external-effect or unrefined Python regression. For an actual selected composition, check at least: For selected caption delivery, source ticks remain canonical while SRT/WebVTT has only millisecond precision. Call `timed_text.validate_timed_text_delivery`, reject collapsed output intervals, preserve source cues, and keep Lean model proof distinct from native FFprobe/ttconv and semantic caption evidence.

- `pre`: source identity/currentness, chosen input bytes, compatible profile and installed tool or explicitly UNKNOWN readiness.
- `post`: exact output/receipt observed by the selected consumer; do not upgrade process exit to consumer acceptance.
- `inv`: source facts stay with source Owner; Production/Claim/Output identities remain distinct; derived projections do not mutate the Owner.
- `eff`: read-only discovery, physical Runtime effect, retained evidence and destination publication are separate authorities.
- `prov`: exact source/profile/adapter/tool identity and content digests; distinguish OBSERVED, DECLARED, DERIVED, VERIFIED, FALSIFIED and UNKNOWN.
- `c,epsilon,unfold`: real resource/uncertainty cost and decomposition obligations; use typed UNKNOWN where not measured.

Use existing `.agents/skills/design-structure-matrix` for observed coupling and `.agents/skills/compositional-contracts` for actual substitution seams. Prefer deleting unconsumed code over renaming public wire identifiers. A module split is useful only if it gives a replaceable contract without breaking actual consumers.

## Output byte identity: exact consumer readback

Use the existing `production-context` operation, not a second asset registry.
The projection exposes `outputByteIdentity.observations` next to owner-declared
Output metadata. The source-owned `sourceCarrier` names a declared source
that is byte-identical to the Output. A different opt-in field,
`outputCarrier`, names a Production-relative materialized output (e.g.
`render/master.wav`), never its original source or Artifact storage owner.
The consumer checks actual bytes in both cases at read time.

For rendered outputs without a declared local carrier (notably external
Resolve/R2 carriers), select the *actual final file* explicitly:

```bash
cd capabilities/media
uv run --frozen ordivon-studio production-context \
  productions/runtime-introduction \
  --output-file runtime-film-en-landscape=/absolute/path/to/selected-film.mp4
```

`MATCHES_DECLARED_DIGEST` means the observed file bytes matched the
Production's declared Output digest at inspection. `DIFFERS_FROM_DECLARED_DIGEST`
is a falsifying byte observation. `UNKNOWN_*` means missing file/binding or
unavailable evidence; it is not a failed Production or evidence of currentness.
`INVALID_*` describes a malformed or unsafe carrier binding.

**Human:** compare the selected Output ID, source binding/Claim, inspected file
and digest. Confirm any technical QC independently; assess quality, rights and
audience fit; then make a separate decision about publication with the owning
destination. Never infer publication authorization from `approved`.

**Agent:** first select the Production by caller intent. Read
`studio_production_context` with optional typed `outputFiles` (Output ID
to selected absolute file path), or use the CLI with `--output-file`.
Both check declared source and local output carriers by default and compare
explicitly selected transformed outputs when requested. An inaccessible
`outputCarrier` returns `UNKNOWN_SELECTED_FILE_UNAVAILABLE`, rather than
revoking historical Output status. Require exact `MATCHES_DECLARED_DIGEST`
on the selected output before
asserting local byte identity; preserve `UNKNOWN` and `DIFFERS` and name
the actual bound path and SourceCut in the decision. Do not infer physical
availability from Creative Index, or trust a historical Runtime receipt as
proof of a file's current bytes. A digest match is **not** technical quality,
legal permission, semantic acceptance, editorial approval, persistent
immutability, or external publication evidence. This comparison is a
non-atomic filesystem observation, not a continuous watch.

**Formal boundary:** `formal/ProductionOutputByteIdentity.lean` proves only
the abstract Option-digest equality model and non-promotion of Output status.
`tests/test_production_context.py` covers the Python integration and real
selected Production source carrier. Neither proves SHA-256, atomic file
readback, provider authority or end-to-end publication. Preserve native
consumer tests. The formal proof is registered in the existing Formal CI gate.

## Operation dependency impact: source-only, no cache or executor

The selected Sonic Ident Production now declares one bounded native
`sources.sourceDocuments` entry: `operation-lineage.json`, with five
source-owned steps. `studio_production_context` exposes the
`operationLineage` read-only projection automatically when this exact
document is explicitly declared. No generic repo scan, provider state,
implicit agent execution, or new scheduler is involved.

The projection verifies selected source/intermediate/final-file digests.
Every declared predecessor edge must name a downstream `inputFiles` carrier
whose **path and SHA-256** match an explicitly retained file or declared
Output carrier of that predecessor. `dependencyByteLinks` reports these
exact local declarations; `historicalExecutionUseProven=false` deliberately
does not claim those bytes were read by a historical provider. This is
stricter than merely trusting `dependsOn`. Distinguish
`REVALIDATE_REQUIRED` (a byte changed in a dependency closure),
`UNKNOWN_UPSTREAM` (insufficient evidence), and
`NO_BYTE_DRIFT_OBSERVED` (only the explicitly declared byte cut matched).
Do **not** treat the last state as reproducible execution, cache authorization,
semantic quality, or a licence to skip work. Every row has `actionKey=null`,
`cacheReuseAuthorized=false`. The projection-wide `qualificationScope`
identifies the unevaluated tool/environment/recipe evidence and what an
action-qualification consumer would need.

**Agent:** read the selected production, inspect the 5-step `operationLineage`
and `revalidateStepIds`/`unresolvedStepIds` independently; both may contain
the same step. Follow `unresolvedByteEvidenceStepIds` to each root's
`unresolvedByteEvidence` and its concrete next observation. On a changed source, propose
only the downstream checks to the human or Runtime planner; do not invoke
SoX/FFmpeg or accept cache results without separately qualified invocation,
tool and environment evidence. On missing bytes, follow the explicit
observation cause rather than discarding it. On local
file-match observations, do not infer historical Runtime Job recovery or
publication. Use `tests/test_operation_impact.py` for independent falsifiers.

**Human:** use `uv run --frozen ordivon-studio production-context
productions/convergence-sonic-ident` and inspect `operationLineage`. Change
one source in an isolated test workspace to see the scoped effects. The
current `generate.py` can reproduce `render/convergence-source.wav` in a
temporary directory under the owner-selected Python environment, but
historical SoX/FLAC/Vorbis/FFmpeg invocation parameter closure is not yet
qualified. See `productions/convergence-sonic-ident/README.md`.

## Selected processing example

```bash
cd capabilities/media
python3 scripts/studio-agent-surface.py studio_processing_profiles --arguments '{}'
```

For actual Blob identity, the existing `assets.hash_file` computes size
and hash from one opened stream and rejects observed changes during the
read; it does not prove a hostile concurrent writer cannot mutate bytes
without visible metadata changes. Freeze selected source media before
durable admission, and read back a recovered CAS object under the
actual Artifact/Production consumer. Do not add a Media-private CAS
registry; see `docs/storage-layout.md`.

Choose the returned `id` plus **both** exact `profileDigest` and `adapterDigest`. Call `studio_processing_probe_plan` with those digests, a real `inputPath` and `evidenceDirectory`; execute the returned plan using Runtime, then read the emitted native evidence. The profile `id` may differ from its filename. FFprobe/FFmpeg, OTIO and ttconv are replaceable native providers; never copy their parsers, or treat QC PASS as rights/aesthetic/publication acceptance. See `../../.agents/skills/media-native-processing/SKILL.md` from the repository root.

## Video perception timing and actual evidence

Source video frame identity is a decoded-frame index. Do not recover it
by multiplying presentation time by average FPS: VFR media may have
arbitrary PTS gaps. The existing
`perception_video_io.analyze_temporal_change` uses the selected FFmpeg
filter index and native PTS, while `perception_timing.video_timing`
interprets rate as a rational from FFprobe; if the container omits
`nb_frames`, native `ffprobe -count_frames` is the current observed
frame count. The result distinguishes `native-ffmpeg-filter-pts`
from `average-rate-estimate-not-source-pts`. Do not use estimated
selected-frame times for exact edit-point, subtitle or sync claims. See
`docs/artifact-perception.md` and keep native VFR counterexample
testing when this filter graph or its parsing changes.

## Test, publishing and retirement

For source or contract changes use affected Owner tests (`scripts/owner-environment test`, specific `processing/tests/*-smoke.sh` for changed providers). Use standard Git branch/PR/CI/merge queue; don't replace the repository's release system. Verify current consumers before deleting data; native Git GC/worktree removal and existing cache mechanisms supersede custom cleanup frameworks. Retain selected masters, unique source, rights and actual read-back evidence, not speculative historical copies. A local test PASS is not end-to-end Production publication.

Human-facing orientation is `docs/human-guide.md`; technical source authority remains `MEDIA.md`, `STUDIO.md`, `docs/media-model.md` and live tool schemas.

## Optional DaVinci Resolve equipment

Use [the native API and consumer acceptance contract](docs/resolve-native.md).
Do not rebuild the retired embedded Ordivon menu Runner or staged-operation
protocol. Prefer the installed official API and existing OTIO/FFmpeg LEGO.
Live Windows session, source binding, native readback and Production acceptance
are distinct from fake-Resolve unit tests and historical Free 21 receipts.
## Native Resolve production action

For a real Windows editing consumer, source files and the intended Output
directory are exact task inputs. The source-owned
`scripts/resolve-native-produce.py` is a one-shot official Resolve API
operation for visual cuts, a separate audio track, optional CDL grading,
editable `.drp` and MP4 export. Use Windows Runtime `windowsAuthority=active_user`
and a supported Python API interpreter. Do not write to the selected
user project or bring back the retired menu Runner. Read the resulting
`.receipt.json` and render in a separate native Processing profile.
The installed scripting README is the API authority; the semantic
`studio_equipment_propose` action alone does not perform the physical edit.

## Agent: typed composition of existing Media LEGO

1. Resolve an explicit `productionId`, Claim source revision and
   Asset/Blob identities via existing Studio actions. Never guess from
   most-recent files or rebuild an action registry.
2. Pick the native editorial path: consecutive visual inputs or `--otio`
   with optional native media relinking. On Windows use the existing
   interactive-session Runtime authority and Blackmagic's installed API,
   not an embedded menu Runner. Supply `--min-timeline-frames` from a real
   consumer acceptance requirement, not an arbitrary universal threshold.
3. Read back the Resolve project/timeline and the .drp/.mp4 digest receipt.
   For OTIO, the receipt's `otioMediaReferencesIndependentlyVerified=false`
   requires independent Asset/Blob reconciliation before fidelity claims.
4. Compose existing providers by contract: Remotion renders a selected
   animation, FFprobe/FFmpeg verifies video and Fairlight audio exports,
   `otiotool` inspects editorial structure, `ttconv` handles TTML/SRT/VTT.
   An ASR/translation provider is selected only when a named language/audio
   consumer and real installed provider exist; it is never simulated by QC.
5. Match the delivered bytes to the selected Output and actual consumer
   review. Send publication through the named destination provider only,
   then verify its returned identity/readback. `UNKNOWN` is not `PASS`.
6. Garbage-collect only unreachable disposable workspace/cache bytes after
   checking current source, Production and Output consumers; use native Git
   and provider GC. Preserve selected editable masters and unique evidence.

Each operation is a R2.1 LEGO with an externally owned effect, specific
pre/post/invariants, content digests and observable result. A successful
Runtime process does not establish semantic acceptance or release.

## Native grade and actual media proof obligations

For color edits supply only the non-neutral parameters justified by
the caller, using `--grade-slope R,G,B`,
`--grade-offset R,G,B`, `--grade-power R,G,B`, and/or
`--grade-saturation N`. The producer delegates to Resolve's
`SetCDL` with neutral defaults, and emits `gradeCDL` in its
versioned receipt. Never infer target look or display correctness
from successful API dispatch.

Consume `nativeTimelineMediaReadback` as evidence of what Resolve
actually loaded. `nativeTimelineMediaReadbackComplete=true` proves
only that observed native timeline items resolved to readable,
digest-verified files at execution time. Compare each `sourceDigest`
with the selected Production's authorized Blob sources; preserve
`UNKNOWN` when inaccessible. This observation does not elevate the
OTIO file's own reference semantics to independent proof and does
not approve the film or publish it.

## Agent: parameterized Remotion without duplicate templates

For a selected `runtime-flow` animation, supply `eyebrow` and
`headline` in exact JSON `--props=/path/to/props.json` via the
existing Remotion CLI. The defaults and typed component stay in
`apps/motion-remotion/src/runtime-flow-composition.tsx`; Root advertises
the same `defaultProps`. This is the native Remotion `inputProps` contract,
not a new Ordivon animation schema. Bind the props-file digest and source
revision to the actual rendered MP4, then verify native media bytes
with FFprobe and the selected Production's Claim/Output evidence.
Keep editing only the consuming medium; do not treat render success
as creative acceptance or external publication.
