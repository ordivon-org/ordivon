# Ordivon

Ordivon is a modular, human-directed and Agent-assisted system for verified
research, engineering and other practical work. Specialized owners handle
execution, collaboration, domain facts and controlled effects; agents combine
their capabilities without inheriting authority from the repository.

**New here?** Start with [the two audience-specific entry paths](docs/start/README.md):
[for people](docs/start/human-first-run.md) (a runnable, read-only example) and
[for Agents](docs/start/agent-first-run.md) (owner discovery, evidence and
native verification). Find a concrete task in the
[task/owner guide](docs/start/tasks.md). The web product is a tested canary,
not a generally available production application.

## Engineering repository and ownership

This repository is the primary source monorepo for Ordivon.

Repository co-location does not merge authority. Runtime, Host, Harness, platform capabilities, domain owners, and scientific studies retain their own state, environment, release, and semantic acceptance boundaries.

The root owns repository mechanics only. It does not define a Universal Task, State, Evidence, Gate, Registry, Workflow, or Domain Model.

The physical primary checkout at /root/projects/ordivon is a shared integration surface, not an agent scratch workspace. Candidate work belongs in detached/branch worktrees. Main integration must be serialized through tools/repo/migration/integrate-main.sh; the helper fails closed if the primary index/worktree is stale or dirty and never auto-stashes or resets shared bytes. Owner-native verification remains outside this Git integration helper.

The dated `docs/architecture/CURRENT_ARCHITECTURE.md` is a historical deployment snapshot, not current production truth. Use the current Owner contracts, installed service observations, and Git history for exact source/installation lineage; the superseded standalone migration receipts are no longer an active reference layer.

The non-deployed source-layout transition target is `docs/architecture/STRUCTURE_R2.md`. It does not override current owner paths until each relocation wave is independently accepted.

## Where to start

Choose the Owner responsible for the fact or effect. Query [owners.toml](tools/repo/owners.toml) for roots and verification tasks, then inspect the task definitions with Mise.

~~~bash
python3 tools/repo/affected_owners.py --all --format json
mise tasks ls --all --json
~~~

The canonical advisory [method router](.agents/skills/method-router/SKILL.md) and [Ordivon LEGO (OL)](.agents/skills/recursive-lego-calculus/SKILL.md) are separate from executable owner tools.

### For Humans: from a goal to a verified outcome

1. State the desired outcome, current evidence and **final consumer**; choose the Owner that owns the fact or effect, then inspect its entrypoints and consumers.
2. Distinguish a source commit, a merged PR, a running installed release, a Runtime Job, a Host Work and the actual user/domain outcome. One is not a substitute for another. Prefer live Owner observations to dates in historical plans.
3. For improvements, first check whether the OS, Git, PostgreSQL, uv, pnpm, Cargo, native provider API or current Ordivon Owner already supplies the needed operation. Treat a Skill as method guidance, not authority to execute an effect.
4. For removal, trace real downstream consumers and replay/recovery obligations. Use Owner-native close, Git worktree removal, native cache prune or PostgreSQL/Alembic rather than deleting files and rows with guessed path or age rules.

Existing commands to start with:

~~~bash
mise run host:queue                        # Host native queue; live PG tests require a test DSN
mise run gateway:verify                    # Gateway native source/contract verification
mise run repo:ci                           # Repository mechanics, not domain acceptance
git worktree list --porcelain              # Inspect live and closed Git worktree registrations
git worktree prune --dry-run --verbose     # Stale Git metadata only
~~~

### For Agents: no second playbook

Read [AGENTS.md](AGENTS.md), then any scoped AGENTS.md and the selected Owner's entrypoints. For architecture, use the existing [DSM Skill](.agents/skills/design-structure-matrix/SKILL.md). For external Skill candidates, use the existing [supply-chain audit Skill](.agents/skills/skill-supply-chain-audit/SKILL.md); use the [Ordivon LEGO mathematical guidance](.agents/skills/recursive-lego-calculus/SKILL.md) when it helps solve the actual problem, without imposing a universal declaration format. A Tool, Skill, code file or Agent is **not** automatically an independently admitted LEGO. Reuse source/native methods before composing or inventing an adapter.

A useful handoff is brief and concrete: current SourceCut, selected Owner, final consumer, verified invariant/contract, commit and published/deployed state, removed redundant bytes if any, and remaining UNKNOWN. Avoid duplicate report files when native receipts or the PR already record the evidence.

For historical source-vs-deployment context, use [`CURRENT_ARCHITECTURE.md`](docs/architecture/CURRENT_ARCHITECTURE.md). For the **proposed, only partially deployed** physical package layout and migration gates, read [`STRUCTURE_R2.md`](docs/architecture/STRUCTURE_R2.md). Do not move source solely to match that target: first identify its real consumers, public seam, deployment files and native verification, and keep source relocation separate from semantic changes.

## Verify, contribute, report

- Verify repository mechanics with `mise install && mise run repo:ci`; CI runs the same tasks (see `mise.toml`).
- Contributing: [`CONTRIBUTING.md`](CONTRIBUTING.md).
- License: [Apache-2.0](LICENSE).
- Security: [private vulnerability reporting and policy](SECURITY.md).
- Architecture decisions: [current and superseded decision index](docs/architecture/DECISIONS.md).
