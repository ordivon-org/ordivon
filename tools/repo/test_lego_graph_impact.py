from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.repo import check_architecture_docs as module


def test_declared_graph_impact_refuses_sibling_and_reversed_git_source_cuts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sibling branch comparison cannot be a temporal proof-impact Delta."""
    import subprocess

    repo = tmp_path
    source = repo / "source.txt"
    source.write_text("base\n", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True,
        ).strip()

    def commit(message: str) -> str:
        git("add", ".")
        git("-c", "user.name=GraphProof", "-c",
            "user.email=test@example.invalid", "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    base = commit("base")
    git("checkout", "-qb", "sibling-a")
    source.write_text("sibling a\n", encoding="utf-8")
    a = commit("sibling a")
    git("checkout", "-qb", "sibling-b", base)
    source.write_text("sibling b\n", encoding="utf-8")
    b = commit("sibling b")

    def no_projection(*_args, **_kwargs):
        raise AssertionError("projecting planning graph before temporal Git guard")
    monkeypatch.setattr(module, "project_owner_lego_source_graph", no_projection)
    for before, after in ((a, b), (b, a), (a, base), ("HEAD", b)):
        with pytest.raises(ValueError, match="sourceCut ancestry"):
            module.project_owner_lego_source_change(
                before_revision=before, after_revision=after, root=repo,
            )


def test_graph_source_delta_reads_literal_git_paths_not_replacement_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A replace-ref must not hide changed paths in a planning proof delta."""
    import subprocess

    repo = tmp_path
    path = repo / "contract.txt"
    path.write_text("old", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True,
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Proof")
    git("config", "user.email", "proof@example.invalid")
    git("add", ".")
    git("-c", "user.name=Proof", "-c", "user.email=proof@example.invalid",
        "commit", "-qm", "before")
    before = git("rev-parse", "HEAD")
    path.write_text("new", encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=Proof", "-c", "user.email=proof@example.invalid",
        "commit", "-qm", "after")
    after = git("rev-parse", "HEAD")

    tree = git("rev-parse", after + "^{tree}")
    forged = subprocess.check_output(
        ["git", "-C", str(repo), "commit-tree", tree],
        input=b"same as after, different source object\n",
    ).decode("ascii").strip()
    git("replace", before, forged)
    assert git("diff", "--name-only", before, after) == ""
    assert git("--no-replace-objects", "diff", "--name-only", before, after) == "contract.txt"

    def bounded_graph(root: Path, *, source_revision: str):
        return {
            "kind": "ordivon.owner-lego-planning-source-projection",
            "sourceCut": source_revision,
            "sourcePlans": [], "vertices": [], "relations": [],
        }
    monkeypatch.setattr(module, "project_owner_lego_source_graph", bounded_graph)
    result = module.project_owner_lego_source_change(
        before_revision=before, after_revision=after, root=repo,
    )
    assert result["changedGitPaths"] == ["contract.txt"]
    assert result["unindexedChangedPaths"] == ["contract.txt"]
    assert result["proofReuseAdmissible"] is False


def test_declared_source_delta_is_real_git_diff_with_dependency_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from tools.repo.source_history_legos import current_tree

    repo = tmp_path
    code = repo / "services/runtime/docs/runtime.md"
    code.parent.mkdir(parents=True)
    code.write_text("original contract\n", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True
        ).strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "base")
    before = git("rev-parse", "HEAD")
    original = current_tree(repo, before)["services/runtime/docs/runtime.md"]
    code.write_text("revised contract\n", encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "changed")
    after = git("rev-parse", "HEAD")
    current = current_tree(repo, after)["services/runtime/docs/runtime.md"]
    assert original != current

    refs = [f"services/runtime/planning/lego-plan-r1.json#{i}" for i in ("R01", "R02", "R03", "R04")]
    def graph(sha: str):
        return {
            "kind": "ordivon.owner-lego-planning-source-projection",
            "sourceCut": sha,
            "sourcePlans": [{"path": "services/runtime/planning/lego-plan-r1.json",
                             "sha256": "sha256:" + "1" * 64}],
            "vertices": [
                {"ref": refs[0], "declaredKind": "capacity",
                 "declaredEvidence": ["docs/runtime.md"],
                 "sourceAnchors": [{"path": "services/runtime/docs/runtime.md",
                                    "sourceIdentity": original if sha == before else current,
                                    "qualification": "GIT_BLOB_MEMBERSHIP_ONLY"}]},
                {"ref": refs[1], "declaredKind": "consumer",
                 "declaredEvidence": [], "sourceAnchors": []},
                {"ref": refs[2], "declaredKind": "independent",
                 "declaredEvidence": [], "sourceAnchors": []},
                {"ref": refs[3], "declaredKind": "compatibilityPeer",
                 "declaredEvidence": [], "sourceAnchors": []},
            ],
            "relations": [
                {"from": refs[0], "type": "DEPENDENCY", "to": refs[1],
                 "declaredBy": ["NODE_DEPENDENCIES"]},
                {"from": refs[1], "type": "DATA", "to": refs[2],
                 "declaredBy": ["TYPED_EDGE"]},
                # Compatibility has no formally established source-influence
                # polarity. Source changes in target must conservatively
                # invalidate the candidate on the "from" end as UNKNOWN.
                {"from": refs[3], "type": "COMPATIBILITY", "to": refs[0],
                 "declaredBy": ["TYPED_EDGE"]},
            ],
        }
    monkeypatch.setattr(
        module, "project_owner_lego_source_graph",
        lambda _root, *, source_revision: graph(source_revision),
    )
    result = module.project_owner_lego_source_change(
        before_revision=before, after_revision=after, root=repo,
    )
    assert result["changedGitPaths"] == ["services/runtime/docs/runtime.md"]
    assert result["directChangedRefs"] == [refs[0]]
    assert result["unindexedChangedPaths"] == []
    assert {x["ref"]: x["sourceImpactStanding"] for x in result["standingByDeclaredNode"]} == {
        refs[0]: "RECHECK_REQUIRED",
        refs[1]: "RECHECK_REQUIRED",
        refs[2]: "UNKNOWN",
        refs[3]: "UNKNOWN",
    }
    assert result["potentialRelationInfluenceRefs"] == [refs[2], refs[3]]
    assert result["proofReuseAdmissible"] is False


def test_declared_graph_relation_deletion_invalidates_both_old_and_new_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    repo = tmp_path
    (repo / "plans").mkdir()
    record = repo / "plans/graph.json"
    record.write_text("old", encoding="utf-8")
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True,
        ).strip()
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "base")
    before = git("rev-parse", "HEAD")
    record.write_text("new", encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "new")
    after = git("rev-parse", "HEAD")
    refs = ["services/runtime/planning/lego-plan-r1.json#" + name for name in ("A", "B", "C")]
    def graph(sha: str):
        return {
            "sourceCut": sha,
            "sourcePlans": [],
            "vertices": [
                {"ref": ref, "declaredKind": "source", "declaredEvidence": [],
                 "sourceAnchors": []}
                for ref in refs
            ],
            "relations": (
                [{"from": refs[0], "to": refs[1], "type": "DEPENDENCY",
                  "declaredBy": ["TYPED_EDGE"]}]
                if sha == before else []
            ),
        }
    monkeypatch.setattr(
        module, "project_owner_lego_source_graph",
        lambda _root, *, source_revision: graph(source_revision),
    )
    result = module.project_owner_lego_source_change(
        before_revision=before, after_revision=after, root=repo,
    )
    # Graph-only change: no source anchor can conceal a removed prerequisite.
    assert result["changedDeclaredRelationCount"] == 1
    assert refs[0] in result["directChangedRefs"] and refs[1] in result["directChangedRefs"]
    assert result["proofReuseAdmissible"] is False
    assert result["unindexedChangedPaths"] == ["plans/graph.json"]


def test_graph_delta_preserves_native_non_utf8_path_and_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import subprocess

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args], text=True,
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Graph test")
    git("config", "user.email", "graph@example.invalid")
    git("commit", "--allow-empty", "-qm", "before")
    before = git("rev-parse", "HEAD")
    owner = tmp_path / "example"
    owner.mkdir()
    raw_path = b"example/non-utf8-\xff"
    with open(os.fsencode(tmp_path) + b"/" + raw_path, "wb") as stream:
        stream.write(b"new")
    git("add", ".")
    git("commit", "-qm", "after")
    after = git("rev-parse", "HEAD")
    refs = [
        "exam/planning/lego-plan-r1.json#A",
        "example/planning/lego-plan-r1.json#A",
        "example/planning/lego-plan-r1.json#B",
        "example-other/planning/lego-plan-r1.json#A",
    ]
    monkeypatch.setattr(
        module, "project_owner_lego_source_graph",
        lambda root, *, source_revision: {
            "sourcePlans": [], "relations": [],
            "vertices": [{"ref": ref, "sourceAnchors": []} for ref in refs],
        },
    )
    result = module.project_owner_lego_source_change(
        root=tmp_path, before_revision=before, after_revision=after,
    )
    assert [os.fsencode(path) for path in result["changedGitPaths"]] == [raw_path]
    assert result["unindexedChangedPaths"] == result["changedGitPaths"]
    assert result["standingByDeclaredNode"] == [
        {"ref": ref, "sourceImpactStanding": standing}
        for ref, standing in (
            (refs[0], "NO_DECLARED_HIT"),
            (refs[3], "NO_DECLARED_HIT"),
            (refs[1], "UNKNOWN"),
            (refs[2], "UNKNOWN"),
        )
    ]
    assert result["proofReuseAdmissible"] is False
    assert json.loads(json.dumps(result)) == result
