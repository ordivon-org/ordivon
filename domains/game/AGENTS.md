# Ordivon Game Factory — current Agent contract (2026-11-08)

Follow root AGENTS.md. The current Game direction is the source-to-playable-artifact factory in docs/factory-pipeline.md. **Do not resume pre-November Game Profile/PC01-PC03 plans or polish the Room Encounter fixture without a real consuming need.**

Every Game work unit should bind a real product/consumer brief, the selected native engine and component sources, exact assembly seams, a whole-game outcome, an executable acceptance and the deliverable. If none exists, SKIP or DELETE the unconsumed custom work.

For a consequential G11 Agent episode or acceptance-entry change, use [the source-bound execution contract](docs/agent-execution-contract-spec.md) and its [exact implementation plan](docs/agent-execution-implementation-plan.md) **only for the affected consumer**. The Game-native `mise` task and existing G11 R2.1 remain the implementation and acceptance carriers; the documents are not a new gate for unrelated work.

**Default order: DELETE custom without consumers → REUSE mature source/engine skills → COMPOSE through native interfaces → implement only the missing game-specific glue.** Godot owns Scenes/Resources/Signals/Input/ConfigFile/export; Bevy owns App/Plugin/ECS and Rust builds. Media, Artifact, Runtime, Harness, Distribution and Security retain their natural effects. Do not create a universal Game engine, workflow scheduler, registry, or test-farm service.

## Conveyor

1. Intake one small playable composition: named player-visible goal, action loop, target platform and acceptance. Genre and historic product-thesis rankings are not prerequisites.
2. Select actual upstream capabilities, code, art/audio with source version, native compatibility and license. Advisory knowledge retrieval is not execution evidence.
3. Compose gameplay, action, world state, feedback, progression and content in **one chosen engine**. Prefer direct native replaceable scenes/assets/plugins. Show that the completed loop works, not only that every part is installed.
4. Verify whole-composition transitions, failed/alternate compositions when relevant and target game runtime. Apply Z3/Kani only to explicit models or source claims; do not call a model proof a playable game.
5. Package with native source-bound lockfile, export templates, asset license and digest. Make an actual binary/archive and smoke it on supported platforms.
6. Deliver through protected GitHub PR/merge queue and the Game factory build artifact workflow. Do not claim an uploaded preview is a store release.
7. Learn from consumers: a rejected build or observed playable outcome guides replacement, deletion or the next brief. Do not iterate endlessly on local LEGO quality once contract is met.

Native stations are mise run factory:validate:godot, factory:package:room, factory:package:beacon, test:beacon and the established full owner mise run verify. Retired Orbit Collector Bevy/G07 is preserved at archive/orbit-collector/ARCHIVE.md, without any current Game build or CI gate. Project examples remain disposable consumers; they do not determine product selection.

The remaining planning/lego-plan-r1.json records native scene consumer evidence (G06, G08–G11). For knowledge retrieval, use the existing package.json scripts, datasets and TypeScript consumer tests directly. Knowledge datasets and their current TypeScript reader interfaces stay only because they have active consumers. No new ontology/registry replaces retired archives.

Isolated pre-generation autonomous-interest R7 protocol and schema remain intact because actual research code consumes their exact bytes. Its freeze/audit prohibition is study-local, not a Game factory workflow gate. Retired historical Game docs and the old composition:inspect query remain recoverable from Git, never silently imported back into current owner instructions.

**Optional Human-study evidence (Room):** The consent-gated offline observer kit is `research/room_encounter_playtest.py` with its source-bound protocol in `docs/room-encounter-playtest.md`. Actual Human play requires independent consenting participants; empty AB/BA assignments, G11 Agent episodes, screenshots and synthetic tests remain UNKNOWN for Human experience. Never infer participants, enjoyment or statistical efficacy from generated CSV. Run `mise run test:human-playtest-protocol` on changes to this kit.
