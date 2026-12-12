from __future__ import annotations

from pathlib import Path

import pytest

from tools.repo import check_architecture_docs as module

ROOT = Path(__file__).resolve().parents[2]


def test_git_qualified_harness_syntax_importers_are_real_source_edges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from tools.repo.source_history_legos import current_tree

    rev = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    target = "services/harness/src/ordivon_harness/ordivon/events.py"
    result = module.project_python_import_syntax(
        source_revision=rev,
        source_root="services/harness/src",
        target_source=target,
    )
    assert result["targetGitBlobIdentity"] == current_tree(ROOT, rev)[target]
    assert result["targetPythonModule"] == "ordivon_harness.ordivon.events"
    imports = {row["sourcePath"]: row for row in result["candidateImporters"]}
    assert {
        "services/harness/src/ordivon_harness/ordivon/loop.py",
        "services/harness/src/ordivon_harness/domain_tools.py",
        "services/harness/src/ordivon_harness/independent_result.py",
        "services/harness/tests/test_trace_type_refinement.py",
    } <= set(imports)
    assert all(
        row["gitBlobIdentity"] == current_tree(ROOT, rev)[path]
        for path, row in imports.items()
    )
    trace = imports["services/harness/src/ordivon_harness/ordivon/loop.py"]
    assert {entry["name"] for entry in trace["importSyntax"]} == {
        "HarnessRunEvent", "TraceRecorder",
    }
    assert all(
        entry["targetDefinitionStanding"] == "SOURCE_TOP_LEVEL_DEFINED"
        for entry in trace["importSyntax"]
    )
    # The H01 run representation moved out of Loop: actual Git-qualified
    # syntax edges must follow the new natural Owner, not preserve a ghost
    # HarnessTrace import only to make the old assertion pass.
    contract_path = "services/harness/src/ordivon_harness/ordivon/run_contract.py"
    contract = imports[contract_path]
    assert {entry["name"] for entry in contract["importSyntax"]} == {
        "HarnessTrace",
    }
    assert all(
        entry["targetDefinitionStanding"] == "SOURCE_TOP_LEVEL_DEFINED"
        for entry in contract["importSyntax"]
    )
    contract_projection = module.project_python_import_syntax(
        source_revision=rev,
        source_root="services/harness/src",
        target_source=contract_path,
    )
    assert contract_projection["targetGitBlobIdentity"] == current_tree(ROOT, rev)[contract_path]
    contract_consumers = {
        row["sourcePath"]: row for row in contract_projection["candidateImporters"]
    }
    loop_contract = contract_consumers[
        "services/harness/src/ordivon_harness/ordivon/loop.py"
    ]
    assert {entry["name"] for entry in loop_contract["importSyntax"]} == {
        "AgentLoopResult", "RunBudget", "RunStopCode",
    }
    assert all(
        entry["targetDefinitionStanding"] == "SOURCE_TOP_LEVEL_DEFINED"
        for entry in loop_contract["importSyntax"]
    )
    assert "externalConsumersCovered" in result["scanBoundary"]
    assert result["scanBoundary"]["externalConsumersCovered"] is False
    assert "NOT_RUNTIME_CONSUMER_TRUTH" in result["truthRole"]

    # Immutable Git source qualification cannot be replaced with current
    # mutable checkout bytes or an attractive Agent-generated source snippet.
    def reject_worktree(*_args, **_kwargs):
        raise AssertionError("source importer scan attempted mutable worktree read")
    monkeypatch.setattr(module, "_source_bound_file", reject_worktree)
    assert module.project_python_import_syntax(
        source_revision=rev,
        source_root="services/harness/src",
        target_source=target,
    ) == result


def test_ast_imports_reject_comments_strings_dynamic_and_unresolved_symbols(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from tools.repo.source_history_legos import current_tree

    root = tmp_path
    source = root / "services/harness/src/pkg"
    source.mkdir(parents=True)
    (source / "target.py").write_text("class Real: pass\n", encoding="utf-8")
    (source / "consumer.py").write_text("from .target import Real\n", encoding="utf-8")
    (source / "__init__.py").write_text("from .target import Real\n", encoding="utf-8")
    (source / "dead.py").write_text("if False:\n    from .target import Real\n", encoding="utf-8")
    (source / "comment.py").write_text(
        "# from .target import Real\n"
        "comment = 'from .target import Real'\n",
        encoding="utf-8",
    )
    (source / "dynamic.py").write_text(
        "import importlib\nname='pkg.target'\nimportlib.import_module(name)\n",
        encoding="utf-8",
    )
    (source / "missing.py").write_text("from .target import NotDefined\n", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(root), *args], text=True,
        ).strip()
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "source")
    rev = git("rev-parse", "HEAD")
    target = "services/harness/src/pkg/target.py"
    result = module.project_python_import_syntax(
        source_revision=rev, source_root="services/harness/src", target_source=target, root=root,
    )
    got = {row["sourcePath"].rsplit("/", 1)[1]: row for row in result["candidateImporters"]}
    assert set(got) == {"__init__.py", "consumer.py", "dead.py", "missing.py"}
    assert got["consumer.py"]["importSyntax"][0]["targetDefinitionStanding"] == "SOURCE_TOP_LEVEL_DEFINED"
    assert got["missing.py"]["importSyntax"][0]["targetDefinitionStanding"] == "UNRESOLVED_OR_REEXPORTED"
    # Dead imports are still only *syntax*, never EXECUTED consumers.
    assert got["dead.py"]["qualification"] == "PYTHON_AST_IMPORT_SYNTAX_ONLY_NOT_EXECUTION"
    assert result["scanBoundary"]["dynamicImportsResolved"] is False
    with pytest.raises(module.ArchitectureDocsError, match="not a tracked regular"):
        module.project_python_import_syntax(
            source_revision=rev, source_root="services/harness/src",
            target_source="services/harness/src/pkg/nonexistent.py", root=root,
        )


def test_exact_git_python_importer_evidence_ignores_mutable_git_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same immutable commit may not produce different consumer edges."""
    import subprocess
    from tools.repo.source_history_legos import current_tree

    root = tmp_path
    pkg = root / "services/harness/src/pkg"
    pkg.mkdir(parents=True)
    target = pkg / "target.py"
    importer = pkg / "consumer.py"
    target.write_text("class Real: pass\n", encoding="utf-8")
    importer.write_text("from .target import Real\n", encoding="utf-8")

    def git(*args: str, input_bytes: bytes | None = None) -> str:
        return subprocess.check_output(
            ["git", "-C", str(root), *args],
            input=input_bytes, stderr=subprocess.PIPE,
        ).decode("ascii").strip()

    git("init", "-q", "-b", "main")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "source consumer")
    cut = git("rev-parse", "HEAD")
    source_path = "services/harness/src/pkg/target.py"
    consumer_path = "services/harness/src/pkg/consumer.py"
    original_blob = current_tree(root, cut)[consumer_path].split(":")[-1]
    initial = module.project_python_import_syntax(
        source_revision=cut, source_root="services/harness/src", target_source=source_path, root=root,
    )
    assert [row["sourcePath"] for row in initial["candidateImporters"]] == [consumer_path]
    replacement = git("hash-object", "-w", "--stdin",
                      input_bytes=b"answer = 'not an importer'\n")
    git("replace", original_blob, replacement)
    # Show the negative control is real: ambient Git can see new bytes.
    assert git("cat-file", "blob", original_blob) != (
        "from .target import Real"
    )
    after = module.project_python_import_syntax(
        source_revision=cut, source_root="services/harness/src", target_source=source_path, root=root,
    )
    assert after == initial


def test_python_import_delta_real_git_separates_source_and_relation_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A consumer can change while its import edge remains byte-for-byte."""
    import subprocess
    from tools.repo.source_history_legos import current_tree

    root = tmp_path
    pkg = root / "services/harness/src/pkg"
    pkg.mkdir(parents=True)
    target = pkg / "target.py"
    consumer = pkg / "consumer.py"
    unrelated = pkg / "unrelated.py"
    target.write_text("class Real: pass\n", encoding="utf-8")
    consumer.write_text("from .target import Real\nanswer = 1\n", encoding="utf-8")
    unrelated.write_text("answer = 1\n", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(root), *args], text=True,
        ).strip()
    git("init", "-q")
    def record(label: str) -> str:
        git("add", ".")
        git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
            "commit", "-qm", label)
        return git("rev-parse", "HEAD")
    base = record("base")
    consumer.write_text("from .target import Real\nanswer = 2\n", encoding="utf-8")
    body_changed = record("consumer body changed")
    consumer.write_text("answer = 2\n", encoding="utf-8")
    import_removed = record("removed import")
    consumer.write_text("from .target import Real\nanswer = 2\n", encoding="utf-8")
    import_added = record("reintroduced import")
    target.write_text("class Replaced: pass\n", encoding="utf-8")
    target_changed = record("target contract changed")
    unrelated.write_text("answer = 3\n", encoding="utf-8")
    unrelated_changed = record("unrelated source changed")
    target_rel = "services/harness/src/pkg/target.py"


    def change(before: str, after: str) -> dict:
        return module.project_python_import_delta(
            before_revision=before, after_revision=after,
            source_root="services/harness/src", target_source=target_rel, root=root,
        )

    body = change(base, body_changed)
    assert body["targetBlobChanged"] is False
    assert body["sourceRelationStanding"] == "RECHECK_REQUIRED"
    assert body["changedCandidateImporters"][0]["sourceChangeStanding"] == (
        "IMPORTER_BYTES_CHANGED_RELATION_STABLE"
    )
    assert body["changedCandidateImporters"][0]["addedImportSyntax"] == []
    assert body["changedCandidateImporters"][0]["removedImportSyntax"] == []

    removed = change(body_changed, import_removed)
    assert removed["afterCandidateImporterCount"] == 0
    assert removed["sourceRelationStanding"] == "RECHECK_REQUIRED"
    assert removed["changedCandidateImporters"][0]["removedImportSyntax"][0]["name"] == "Real"

    added = change(import_removed, import_added)
    assert added["changedCandidateImporters"][0]["addedImportSyntax"][0]["name"] == "Real"

    target_delta = change(import_added, target_changed)
    assert target_delta["targetBlobChanged"] is True
    assert target_delta["sourceRelationStanding"] == "RECHECK_REQUIRED"
    assert target_delta["changedCandidateImporters"][0]["addedImportSyntax"][0][
        "targetDefinitionStanding"
    ] == "UNRESOLVED_OR_REEXPORTED"

    unrelated_delta = change(target_changed, unrelated_changed)
    assert unrelated_delta["sourceRelationStanding"] == "NO_DECLARED_SOURCE_RELATION_CHANGE"
    assert unrelated_delta["changedCandidateImporters"] == []
    assert unrelated_delta["proofReuseAdmissible"] is False

    same = change(target_changed, target_changed)
    assert same["sourceRelationStanding"] == "NO_DECLARED_SOURCE_RELATION_CHANGE"


def test_python_import_delta_lost_target_is_unknown_not_no_consumer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    from tools.repo.source_history_legos import current_tree
    root = tmp_path
    folder = root / "services/harness/src/pkg"
    folder.mkdir(parents=True)
    source = folder / "target.py"
    source.write_text("class Real: pass\n", encoding="utf-8")
    consumer = folder / "consumer.py"
    consumer.write_text("from .target import Real\n", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "base")
    before = git("rev-parse", "HEAD")
    source.unlink()
    git("add", "-A")
    git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "target removed")
    after = git("rev-parse", "HEAD")
    path = "services/harness/src/pkg/target.py"
    result = module.project_python_import_delta(
        before_revision=before, after_revision=after,
        source_root="services/harness/src", target_source=path, root=root,
    )
    assert result["sourceRelationStanding"] == "UNKNOWN"
    assert result["unresolvedCut"] == "after"
    assert result["proofReuseAdmissible"] is False


def test_real_harness_upstream_static_readset_is_git_qualified() -> None:
    import subprocess
    from tools.repo.source_history_legos import current_tree
    sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    result = module.project_python_import_syntax(
        source_revision=sha,
        source_root="services/harness/src",
        target_source="services/harness/src/ordivon_harness/ordivon/events.py",
    )
    tree = current_tree(ROOT, sha)
    upstream = {row["sourcePath"]: row for row in result["upstreamLocalSourceFiles"]}
    for path in (
        "services/harness/src/anc_canonical/__init__.py",
        "services/harness/src/anc_canonical/canonical.py",
        "services/harness/src/ordivon_harness/__init__.py",
        "services/harness/src/ordivon_harness/ordivon/__init__.py",
    ):
        assert upstream[path]["gitBlobIdentity"] == tree[path]
    assert result["upstreamInvalidSyntaxPaths"] == []
    assert result["upstreamStaticReadsetQualification"].startswith("PARTIAL_GIT_STATIC")
    assert "dataclasses" in result["externalImportAssumptions"]
    assert "collections" in result["externalImportAssumptions"]
    assert "ACTUAL_CONSUMER" not in result["truthRole"]


def test_upstream_local_import_dependency_change_invalidates_with_stable_target_and_consumer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    from tools.repo.source_history_legos import current_tree
    root = tmp_path
    src = root / "services/harness/src"
    pkg = src / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .canonical import pack\n", encoding="utf-8")
    (pkg / "canonical.py").write_text("def pack(x): return x\n", encoding="utf-8")
    (pkg / "events.py").write_text("from pkg import pack\nclass Event: pass\n", encoding="utf-8")
    (pkg / "consumer.py").write_text("from .events import Event\n", encoding="utf-8")
    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()
    git("init", "-q")
    def commit(msg: str) -> str:
        git("add", ".")
        git("-c", "user.name=GraphTest", "-c", "user.email=test@example.invalid",
            "commit", "-qm", msg)
        return git("rev-parse", "HEAD")
    before = commit("baseline")
    (pkg / "canonical.py").write_text("def pack(x): return (x,)\n", encoding="utf-8")
    upstream_changed = commit("same event source upstream implementation changes")
    (pkg / "__init__.py").write_text("from .canonical import pack\n# init source changes\n", encoding="utf-8")
    init_changed = commit("parent init bytes change")
    target = "services/harness/src/pkg/events.py"
    def inspect(old: str, new: str) -> dict:
        return module.project_python_import_delta(
            before_revision=old, after_revision=new,
            source_root="services/harness/src", target_source=target, root=root,
        )
    impacted = inspect(before, upstream_changed)
    assert impacted["targetBlobChanged"] is False
    assert impacted["changedCandidateImporters"] == []
    assert impacted["sourceRelationStanding"] == "RECHECK_REQUIRED"
    assert [r["sourcePath"] for r in impacted["changedUpstreamLocalSourceFiles"]] == [
        "services/harness/src/pkg/canonical.py",
    ]
    assert impacted["proofReuseAdmissible"] is False
    initializer = inspect(upstream_changed, init_changed)
    assert initializer["sourceRelationStanding"] == "RECHECK_REQUIRED"
    assert [r["sourcePath"] for r in initializer["changedUpstreamLocalSourceFiles"]] == [
        "services/harness/src/pkg/__init__.py",
    ]
    same = inspect(init_changed, init_changed)
    assert same["sourceRelationStanding"] == "NO_DECLARED_SOURCE_RELATION_CHANGE"
    assert same["changedUpstreamLocalSourceFiles"] == []
    assert same["proofReuseAdmissible"] is False


def test_native_python_cli_no_registry_and_rejects_legacy_flags(capsys, monkeypatch):
    import json
    import subprocess
    cut = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    source_root = "services/harness/src"
    target = source_root + "/ordivon_harness/ordivon/events.py"
    def forbidden(*args, **kwargs):
        pytest.fail("native Python import inspection must not construct a LEGO graph")
    monkeypatch.setattr(module, "project_owner_lego_source_graph", forbidden)
    args = ["--source-revision", cut, "--python-source-root", source_root, "--python-target-source", target]
    assert module.main(args) == 0
    native = json.loads(capsys.readouterr().out)
    assert native == module.project_python_import_syntax(source_revision=cut, source_root=source_root, target_source=target)
    assert native["sourceRoot"] == source_root
    assert "declaredNodeRef" not in native
    for flag in ("--inspect-owner-lego", "--inspect-python-node", "--project-owner-graphs", "--agent-impact"):
        with pytest.raises(SystemExit) as exc:
            module.main([flag])
        assert exc.value.code == 2
    with pytest.raises(module.ArchitectureDocsError, match="within explicit src root"):
        module.project_python_import_syntax(source_revision=cut, source_root="services/host/src", target_source=target)
