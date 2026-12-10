#!/usr/bin/env python3
"""Read-only two-cut Git history LEGO projection. Never grants merge/delete authority.

Keep the Git DAG, exact native stable patch equivalence, owner mapping and
opposite-tip file relation separate. Path/blobs are NOT consumer equivalence.
"""

from __future__ import annotations

import argparse
import collections
from collections.abc import Iterator
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryFile

if __package__:
    from .affected_owners import Owner, parse_owners
else:
    from affected_owners import Owner, parse_owners

HEADER = "__ORDIVON_HISTORY_RECORD__"


def _source_git_env() -> dict[str, str]:
    # .git/info/grafts alters Git ancestry even with --no-replace-objects.
    # Bind source-history reads to the literal commit DAG, never this local overlay.
    # The CLI accepts an explicit --repo. An inherited GIT_DIR or object
    # directory from an Agent's parent process must not redirect native Git
    # away from that repository or spoof the source/consumer DAG.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_")}
    env["GIT_GRAFT_FILE"] = os.devnull
    # A source-history projection is observational: a promisor/partial clone
    # must fail closed on missing objects instead of fetching them implicitly.
    env["GIT_NO_LAZY_FETCH"] = "1"
    return env


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        text=True,
        errors="surrogateescape",
        stderr=subprocess.PIPE,
        env=_source_git_env(),
    )


def source_owners(repo: Path, canonical_revision: str) -> tuple[Owner, ...]:
    """Read the canonical typed Owner manifest from the exact source cut."""
    exact_manifest = git(repo, "--no-replace-objects", "show", canonical_revision + ":tools/repo/owners.toml")
    # Git text uses surrogateescape for filenames; the manifest itself is UTF-8.
    return parse_owners(exact_manifest.encode("utf-8", errors="surrogateescape").decode("utf-8"))


def owner_regions(registered: tuple[Owner, ...]) -> list[tuple[str, str]]:
    # Repo mechanics is a source-navigation fallback, not a registered owner.
    return [(owner.root, owner.name) for owner in registered] + [("tools/repo/", "tools/repo")]


def owners(repo: Path, canonical_revision: str) -> list[tuple[str, str]]:
    return owner_regions(source_owners(repo, canonical_revision))


def current_tree(
    repo: Path, revision: str, *, prefix: str | None = None,
    paths: tuple[str, ...] | None = None,
) -> dict[str, str]:
    if paths is not None and prefix is not None:
        raise ValueError("exact member paths and directory prefix are exclusive")
    # A bounded literal pathspec is a projection, not a namespace query.
    # Retain the complete-tree fallback for noncanonical or oversized input.
    scoped = paths is not None and bool(paths) and all(
        "\0" not in path and path == "/".join(Path(path).parts)
        and not path.startswith("/") and ".." not in Path(path).parts
        for path in paths
    ) and sum(len(os.fsencode(path)) + 1 for path in paths) <= 32768
    command = ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(repo),
               "ls-tree", "-z", "--full-tree"]
    raw = subprocess.check_output(
        [*command, "-r", revision, *(["--", *paths] if scoped else
                                  ["--", prefix] if prefix is not None else [])],
        env=_source_git_env(),
    )
    result = _tree_members(raw)
    if paths is not None:
        return {path: result[path] for path in paths if path in result}
    if prefix is not None:
        # Git can return the gitlink itself for a directory pathspec.
        # An empty result can mean absence OR a non-directory ancestor.
        parts = prefix[:-1].split("/")
        ancestors = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
        boundary = result or _tree_members(subprocess.check_output(
            [*command, revision, "--", *ancestors], env=_source_git_env(),
        ))
        for ancestor in ancestors:
            if ancestor in boundary:
                raise ValueError(f"query crosses a non-directory source boundary: {ancestor}")
    return result


def _tree_members(raw: bytes) -> dict[str, str]:
    result = {}
    for entry in raw.split(b"\x00"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode, kind, oid = metadata.decode("ascii").split()
        if kind in ("blob", "commit"):
            result[name.decode("utf-8", errors="surrogateescape")] = (
                mode + ":" + kind + ":" + oid
            )
    return result



def _exact_git_trees(
    repo: Path, cuts: tuple[str, ...], *, scopes: tuple[str, ...] = (),
) -> tuple[tuple[str, dict[str, str | None]], ...]:
    """Resolve exact root and eligible scoped tree identities in one Git batch."""
    import re

    object_format = git(repo, "rev-parse", "--show-object-format=storage").strip()
    width = {"sha1": 40, "sha256": 64}.get(object_format)
    if width is None:
        raise ValueError(f"unsupported native Git object format: {object_format}")
    pattern = r"[0-9a-f]{" + str(width) + r"}"
    for cut in cuts:
        if not isinstance(cut, str) or re.fullmatch(pattern, cut) is None:
            raise ValueError(f"sourceCut must be an exact {width}-hex Git commit")
    # Keep the existing LF-framed Git batch protocol. A path containing a
    # framing byte is ineligible for this shortcut, never for the full query.
    eligible = tuple(dict.fromkeys(
        scope for scope in scopes if not any(c in scope for c in "\n\r\0")
    ))
    queries = []
    for cut in cuts:
        queries.extend((cut, cut + "^{tree}"))
        queries.extend(cut + ":" + scope for scope in eligible)
    try:
        rows = subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo),
             "cat-file", "--batch-check=%(objectname) %(objecttype)"],
            input=("\n".join(queries) + "\n").encode("utf-8", "surrogateescape"),
            stderr=subprocess.PIPE, env=_source_git_env(),
        ).decode("utf-8", "surrogateescape").split("\n")
        if rows and rows[-1] == "":
            rows.pop()
    except subprocess.CalledProcessError as exc:
        raise ValueError("sourceCut is not an exact existing Git commit") from exc
    stride = 2 + len(eligible)
    if len(rows) != stride * len(cuts):
        raise ValueError("sourceCut exact commit/tree batch incomplete")

    def tree_identity(row: str) -> str | None:
        fields = row.split()
        if len(fields) == 2 and fields[1] == "tree" and re.fullmatch(pattern, fields[0]):
            return fields[0]
        return None

    trees = []
    for i, cut in enumerate(cuts):
        offset = stride * i
        if rows[offset] != cut + " commit":
            raise ValueError("sourceCut is not an exact existing Git commit")
        tree = tree_identity(rows[offset + 1])
        if tree is None:
            raise ValueError("sourceCut exact commit tree unavailable")
        scoped = {scope: tree_identity(rows[offset + 2 + j])
                  for j, scope in enumerate(eligible)}
        trees.append((tree, scoped))
    return tuple(trees)


def source_membership_query(
    repo: Path, source_cut: str, prefix: str, *, max_members: int = 10000
) -> dict:
    """Exact Git subtree membership and mode/blob fingerprint, never proof reuse.

    In particular, additions/absence are queries about the *set of paths*.
    Merely recording the old members' content hashes misses negative
    dependencies such as "all providers in this namespace satisfy P".
    This query's closed domain is only one immutable Git source tree.
    """
    ((tree_oid, _),) = _exact_git_trees(repo, (source_cut,))
    return _source_membership_at_tree(repo, source_cut, tree_oid, prefix, max_members)


def _source_membership_at_tree(
    repo: Path, source_cut: str, tree_oid: str, prefix: str, max_members: int,
    *, containing_members: list[dict[str, str]] | None = None,
) -> dict:
    import hashlib

    if (
        not isinstance(prefix, str)
        or not prefix.endswith("/")
        or (
            prefix.startswith("/")
            or chr(92) in prefix
            or any(part in {"", ".", ".."} for part in prefix[:-1].split("/"))
        )
    ):
        raise ValueError("query prefix must be a canonical non-root directory")
    if type(max_members) is not int or max_members < 1:
        raise ValueError("max_members must be a positive integer")

    if containing_members is None:
        tree = current_tree(repo, source_cut, prefix=prefix)
    else:
        # A previously qualified enclosing subtree is complete at this exact
        # cut. Preserve the native non-directory ancestor rejection, including
        # symlinks and gitlinks, before projecting its child membership.
        parts = prefix[:-1].split("/")
        ancestors = {"/".join(parts[:i]) for i in range(1, len(parts) + 1)}
        tree = {}
        for member in containing_members:
            path = member["path"]
            if path in ancestors:
                raise ValueError(f"query crosses a non-directory source boundary: {path}")
            if path.startswith(prefix):
                tree[path] = member["gitIdentity"]
    if any(not path.startswith(prefix) for path in tree):
        raise ValueError("Git returned a member outside the exact query prefix")
    matches = sorted(tree.items())
    if len(matches) > max_members:
        raise ValueError("query membership bound exceeded; result is UNKNOWN")

    def digest(value: object) -> str:
        data = json.dumps(
            value, ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )
        return "sha256:" + hashlib.sha256(data.encode("ascii")).hexdigest()

    paths = [path for path, _ in matches]
    return {
        "kind": "ordivon.git-source-membership-query",
        "truthRole": "exact-immutable-sourcecut-projection-not-consumer-authority",
        "sourceCut": source_cut,
        "treeOid": tree_oid,
        "queryPrefix": prefix,
        "memberCount": len(matches),
        "memberSetDigest": digest({"queryPrefix": prefix, "paths": paths}),
        "memberValuesDigest": digest({"queryPrefix": prefix, "members": matches}),
        "members": [{"path": path, "gitIdentity": ident} for path, ident in matches],
        "gitSourceQueryComplete": True,
        "proofReuseAdmissible": False,
        "nonClaims": [
            "Complete means only named Git paths under exact immutable SourceCut.",
            "It does not qualify Skills visibility or any installed/runtime consumer.",
            "Source membership/value equality is not semantic or proof equivalence.",
        ],
    }


def require_ancestral_source_cuts(repo: Path, previous_cut: str, current_cut: str) -> None:
    """Require a temporal Git DAG relation for sound incremental proof impact.

    Comparing sibling tips belongs to history analysis or an exact merge-tree
    candidate, not a before/after proof-evolution claim.
    """
    _require_ancestral_source_trees(repo, previous_cut, current_cut)


def _require_ancestral_source_trees(
    repo: Path, previous_cut: str, current_cut: str, *, scopes: tuple[str, ...] = (),
) -> tuple[tuple[str, dict[str, str | None]], tuple[str, dict[str, str | None]]]:
    try:
        if previous_cut == current_cut:
            (tree,) = _exact_git_trees(repo, (previous_cut,), scopes=scopes)
            return tree, tree
        before, after = _exact_git_trees(repo, (previous_cut, current_cut), scopes=scopes)
    except ValueError as exc:
        raise ValueError(f"sourceCut ancestry requires exact Git commits: {exc}") from exc
    relation = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo), "merge-base", "--is-ancestor", previous_cut, current_cut],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False,
        env=_source_git_env(),
    )
    if relation.returncode != 0:
        raise ValueError("sourceCut ancestry not established for proof-impact evolution")
    return before, after


def source_membership_delta(
    repo: Path, previous_cut: str, current_cut: str, prefix: str, *,
    max_members: int = 10000
) -> dict:
    """Exact Git owner evidence for task-local proof impact, never proof approval.

    A proof may depend on one member's bytes/mode, or on the *complete set* of
    paths in a namespace. Treat these as different dependencies so adding a
    new provider cannot silently reuse a proof about "all providers" while
    unrelated neighboring source changes need not invalidate a file-specific
    proof. Both cuts must be immutable Git commits in the same repository.

    No runtime/configuration/installed/consumer dependency is discovered here.
    """
    return source_membership_deltas(
        repo, previous_cut, current_cut, [prefix], max_members=max_members,
    )[0]


def source_membership_deltas(
    repo: Path, previous_cut: str, current_cut: str, prefixes: list[str], *,
    max_members: int = 10000,
) -> list[dict]:
    """Observe exact source deltas for one stable repository and cut pair.

    One native Git batch qualifies the roots and all eligible scoped trees.
    Ancestry and repository identity are shared only within this call.
    Missing/non-tree scopes still use the native membership boundary checks.
    """
    if not prefixes:
        raise ValueError("source membership batch requires at least one prefix")
    scopes = tuple(
        prefix[:-1] for prefix in prefixes
        if isinstance(prefix, str) and prefix.endswith("/")
        and not prefix.startswith("/") and chr(92) not in prefix
        and all(part not in {"", ".", ".."} for part in prefix[:-1].split("/"))
    )
    (before_tree, before_scopes), (after_tree, after_scopes) = _require_ancestral_source_trees(
        repo, previous_cut, current_cut, scopes=scopes,
    )
    result = []
    scope_ref = None
    before_members: dict[str, list[dict[str, str]]] = {}
    after_members: dict[str, list[dict[str, str]]] = {}

    def observe(cut: str, tree: str, prefix: str, observed: dict) -> dict:
        parent = None
        if isinstance(prefix, str) and not any(c in prefix for c in "\n\r\0"):
            parent = max((scope for scope in observed if prefix.startswith(scope)),
                         key=len, default=None)
        return _source_membership_at_tree(
            repo, cut, tree, prefix, max_members,
            containing_members=observed[parent] if parent is not None else None,
        )

    for prefix in prefixes:
        before = observe(previous_cut, before_tree, prefix, before_members)
        before_scope = before_scopes.get(prefix[:-1])
        after_scope = after_scopes.get(prefix[:-1])
        unchanged = before_tree == after_tree or (
            before_scope is not None and before_scope == after_scope
        )
        after = before if unchanged else observe(
            current_cut, after_tree, prefix, after_members,
        )
        before_members[prefix] = before["members"]
        after_members[prefix] = after["members"]
        if scope_ref is None:
            scope_ref = _source_scope_ref(repo)
        result.append(_source_membership_delta_from_facts(
            previous_cut, current_cut, prefix, scope_ref, before, after,
        ))
    return result


def _source_scope_ref(repo: Path) -> str:
    import hashlib

    # A detached Runtime Workspace is a Git *worktree*, not a new source
    # authority. Use the common Git metadata root shared by all worktrees
    # of the same local repository, not --show-toplevel (an ephemeral path).
    # Distinct clones still remain conservatively distinct authorities.
    # Consume exact Git path bytes; .strip() would corrupt legitimate
    # Git repository paths with leading/trailing whitespace/newlines.
    raw_common = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        stderr=subprocess.PIPE,
        env=_source_git_env(),
    )
    if not raw_common.endswith(b"\n"):
        raise ValueError("Git common repository path is not newline-delimited")
    git_common_dir = Path(raw_common[:-1].decode("utf-8", "surrogateescape")).resolve(
        strict=True
    )
    if not git_common_dir.is_dir():
        raise ValueError("Git common repository path is not a directory")
    return "git:repo:" + hashlib.sha256(
        str(git_common_dir).encode("utf-8", "surrogateescape")
    ).hexdigest()



def _source_membership_delta_from_facts(
    previous_cut: str, current_cut: str, prefix: str, source_scope_ref: str,
    before: dict, after: dict,
) -> dict:
    from urllib.parse import quote_from_bytes

    def ref(kind: str, name: str) -> str:
        # Git path identities preserve arbitrary native bytes via surrogateescape.
        encoded = quote_from_bytes(name.encode("utf-8", "surrogateescape"), safe="/")
        return f"{source_scope_ref}:{kind}:{encoded}"

    old = {item["path"]: item["gitIdentity"] for item in before["members"]}
    new = {item["path"]: item["gitIdentity"] for item in after["members"]}
    added = []
    removed = []
    changed = []
    membership_ref = ref("members", prefix)
    authority_refs = [membership_ref]
    changed_refs = []

    for path, identity in old.items():
        if path not in new:
            removed.append(path)
            path_changed = True
        else:
            path_changed = identity != new[path]
            if path_changed:
                changed.append(path)
        path_ref = ref("path", path)
        authority_refs.append(path_ref)
        if path_changed:
            changed_refs.append(path_ref)

    for path in new:
        if path not in old:
            added.append(path)
            path_ref = ref("path", path)
            authority_refs.append(path_ref)
            changed_refs.append(path_ref)

    added.sort()
    removed.sort()
    changed.sort()
    member_set_changed = bool(added or removed)
    values_changed = bool(member_set_changed or changed)
    if member_set_changed:
        changed_refs.append(membership_ref)
    changed_refs.sort()
    authority_refs.sort()

    if member_set_changed != (before["memberSetDigest"] != after["memberSetDigest"]):
        raise ValueError("Git membership digest contradicts exact native paths")
    if values_changed != (before["memberValuesDigest"] != after["memberValuesDigest"]):
        raise ValueError("Git value digest contradicts exact native objects")

    return {
        "kind": "ordivon.git-source-membership-delta",
        "truthRole": "exact-git-source-delta-no-proof-acceptance",
        "queryPrefix": prefix,
        "sourceScopeRef": source_scope_ref,
        "sourceCuts": {"previous": previous_cut, "current": current_cut},
        "membershipRef": membership_ref,
        "authorityRefs": authority_refs,
        "addedPaths": added,
        "removedPaths": removed,
        "changedValuePaths": changed,
        "membershipChanged": member_set_changed,
        "changedRefs": changed_refs,
        "memberSetDigests": {
            "previous": before["memberSetDigest"],
            "current": after["memberSetDigest"],
        },
        "memberValuesDigests": {
            "previous": before["memberValuesDigest"],
            "current": after["memberValuesDigest"],
        },
        "gitSourceQueryComplete": True,
        "proofReuseAdmissible": False,
        "nonClaims": [
            "Complete only for Git path membership and blob/mode under one prefix.",
            "Previous SourceCut must be a Git ancestor of current SourceCut.",
            "A gitlink is an opaque source member; its internals are not observed.",
            (
                "The caller must still qualify proof readsets, relevant configuration, "
                "runtime consumers, dynamic edges and all non-Git assumptions."
            ),
            "changedRefs feeds a selector, never certifies REUSE_CANDIDATE as PASS.",
        ],
    }


def compact_source_impact(delta: dict) -> dict:
    """Agent-oriented bounded SOURCE answer without unnecessary graph expansion.

    Reduce the already-qualified immutable-Git query to the exact changed
    frontier and source fingerprints. Do not turn absence of Git changes into
    proof reuse, implementation equivalence, installation or consumer truth.
    This is a read-only projection of source_membership_delta, not a registry.
    """
    if (
        delta.get("kind") != "ordivon.git-source-membership-delta"
        or delta.get("gitSourceQueryComplete") is not True
        or delta.get("proofReuseAdmissible") is not False
    ):
        raise ValueError("compact impact requires a qualified non-admitting source delta")
    changed = bool(
        delta["addedPaths"] or delta["removedPaths"]
        or delta["changedValuePaths"] or delta["membershipChanged"]
        or delta["changedRefs"]
    )
    if changed != (
        delta["memberValuesDigests"]["previous"]
        != delta["memberValuesDigests"]["current"]
    ):
        raise ValueError("source delta identity is inconsistent")
    return {
        "kind": "ordivon.git-source-impact-agent-view",
        "truthRole": "exact-git-source-only-no-proof-reuse",
        "sourceCuts": delta["sourceCuts"],
        "sourceScopeRef": delta["sourceScopeRef"],
        "queryPrefix": delta["queryPrefix"],
        "sourceDisposition": (
            "SOURCE_CHANGE_RECHECK" if changed else "SOURCE_SCOPE_UNCHANGED"
        ),
        "sourceSetDigest": delta["memberSetDigests"],
        "sourceValueDigest": delta["memberValuesDigests"],
        "addedPaths": delta["addedPaths"],
        "removedPaths": delta["removedPaths"],
        "changedValuePaths": delta["changedValuePaths"],
        "changedRefs": delta["changedRefs"],
        "gitSourceQueryComplete": True,
        "proofReuseAdmissible": False,
        "missingQualification": [
            "public_contract_and_consumer_compatibility",
            "transitive_source_readset_closure",
            "runtime_configuration_and_dynamic_dependencies",
            "installed_release_and_environment_currentness",
            "authorization_and_external_effects",
            "formal_evidence_and_proof_checker_assumptions",
        ],
        "nonClaims": [
            "UNCHANGED qualifies ONLY this named Git subtree at two exact commits.",
            "Source equality is not installed/provider/consumer/proof equivalence.",
            "The Agent may omit implementation re-reading only under separately qualified consumer obligations.",
        ],
    }


def literal_patch_ids(repo: Path, spec: str, expected: set[str]) -> dict[str, str]:
    """Native stable patch IDs from a literal, non-merge Git patch stream.

    The revision walk used by --cherry-mark computes internal patch IDs
    independently of the displayed diff options. Explicitly produce the
    patch bytes first, so a submodule's ignore preference cannot hide a
    changed Gitlink from the identity calculation. Stream rather than
    buffering the complete patch history in Python. Stable patch identity
    still ignores whitespace and is not behavioral equivalence.
    """
    prefix = ["git", "-c", "core.quotePath=true", "--no-replace-objects",
              "-C", str(repo)]
    command = [
        *prefix, "log", "--no-merges", "--format=%H", "-p",
        "--no-renames", "--no-ext-diff", "--no-textconv",
        "--ignore-submodules=none", "--no-relative", "--submodule=short",
        "--full-index", "--binary", "--no-color", "--no-notes",
        "--no-show-signature", "--no-decorate", "--no-abbrev-commit",
        "--src-prefix=a/", "--dst-prefix=b/", "--diff-algorithm=myers",
        "--no-indent-heuristic", "--unified=3", "--inter-hunk-context=0",
        spec,
    ]
    env = _source_git_env()
    with (
        TemporaryFile() as diagnostics,
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=diagnostics,
                         env=env) as producer,
    ):
        assert producer.stdout is not None
        try:
            with subprocess.Popen(
                [*prefix, "patch-id", "--stable"],
                stdin=producer.stdout, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=env,
            ) as consumer:
                # Close the parent's copy; an early consumer failure must
                # not leave the producer blocked on an unread pipe.
                producer.stdout.close()
                output, error = consumer.communicate()
        finally:
            producer.stdout.close()
        if producer.wait() or consumer.returncode:
            diagnostics.seek(0)
            raise ValueError(
                "native patch identity pipeline failed: "
                + (diagnostics.read(1000) + error[:1000]).decode(
                    "utf-8", errors="replace")
            )
    import re

    result: dict[str, str] = {}
    for row in output.splitlines():
        fields = row.decode("ascii").split()
        if len(fields) != 2:
            raise ValueError("malformed native patch identity row")
        digest, commit = fields
        if (commit not in expected or commit in result
                or re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", digest) is None):
            raise ValueError("unqualified native patch identity")
        result[commit] = digest
    if set(result) != expected:
        raise ValueError("native patch identity coverage mismatch")
    return result


def merge_parent_paths(repo: Path, pairs: list[tuple[str, str]]) -> Iterator[set[str]]:
    """Native batched parent diffs, in input order, including empty changes."""
    for start in range(0, len(pairs), 256):
        batch = pairs[start:start + 256]
        raw = subprocess.check_output(
            [
                "git", "--no-replace-objects", "-C", str(repo), "diff-tree",
                "--stdin", "--always", "--format=%x00" + HEADER + "%H%x00",
                "-r", "--name-only", "--no-renames", "--ignore-submodules=none",
                "--no-relative", "--no-ext-diff", "--no-textconv", "-z",
            ],
            input="".join(f"{child} {parent}\n" for child, parent in batch).encode("ascii"),
            stderr=subprocess.PIPE, env=_source_git_env(),
        )
        fields = raw.split(b"\x00")
        pos = 0
        for child, _ in batch:
            if fields[pos:pos + 3] != [b"", (HEADER + child).encode("ascii"), b""]:
                raise ValueError("missing or mismatched native merge parent record")
            pos += 3
            result = set()
            first_path = True
            while pos < len(fields) and fields[pos]:
                path = fields[pos]
                if first_path:
                    if not path.startswith(b"\n"):
                        raise ValueError("missing Git path separator")
                    path = path[1:]
                    first_path = False
                if not path:
                    raise ValueError("empty Git merge path")
                result.add(path.decode("utf-8", errors="surrogateescape"))
                pos += 1
            yield result
        if fields[pos:] != [b""]:
            raise ValueError("unexpected native merge parent records")


def history(repo: Path, left: str, right: str) -> dict:
    left_oid = git(repo, "--no-replace-objects", "rev-parse", "--verify", left + "^{commit}").strip()
    right_oid = git(repo, "--no-replace-objects", "rev-parse", "--verify", right + "^{commit}").strip()
    bases = git(repo, "--no-replace-objects", "merge-base", "--all", left_oid, right_oid).splitlines()
    if len(bases) != 1:
        raise ValueError(
            f"ambiguous merge bases: expected one best common ancestor, got {len(bases)}"
        )
    base = bases[0]

    spec = left_oid + "..." + right_oid
    # The full DAG includes merge connectors, which have no single patch ID.
    all_commits: dict[str, dict] = {}
    raw = git(repo, "--no-replace-objects", "log", "--left-right", "--format=%m %H %P", spec)
    for line in raw.splitlines():
        mark, oid, *parents = line.split()
        if mark not in ("<", ">"):
            raise ValueError("unexpected Git side marker")
        all_commits[oid] = {
            "commit": oid,
            "side": "local" if mark == "<" else "remote",
            "kind": "merge-provenance" if len(parents) > 1 else "patch",
            "parents": parents,
            "patchRelation": "NOT_APPLICABLE" if len(parents) > 1 else "UNCLASSIFIED",
            "changedPaths": [],
        }

    # Git pathnames are NUL-delimited byte strings, not lines. Leading NUL
    # records and an explicit NUL after each header produce a structural
    # boundary that a valid Git filename cannot counterfeit (filenames cannot
    # contain NUL); paths may contain newlines or look exactly like HEADER.
    raw_paths = subprocess.check_output(
        [
            "git",
            "--no-replace-objects",
            "-C",
            str(repo),
            "log",
            "-z",
            "--left-right",
            "--no-merges",
            "--no-renames",
            "--ignore-submodules=none",
            "--no-relative",
            "--no-ext-diff",
            "--no-textconv",
            "--format=%x00" + HEADER + "%m %H%x00",
            "--name-only",
            spec,
        ],
        stderr=subprocess.PIPE,
        env=_source_git_env(),
    )
    if raw_paths and (
        not raw_paths.startswith(b"\x00") or not raw_paths.endswith(b"\x00")
    ):
        raise ValueError("malformed NUL-delimited Git history")
    fields = raw_paths.split(b"\x00") if raw_paths else []
    pos = 0
    while pos < len(fields) - 1:
        if fields[pos] != b"" or pos + 2 >= len(fields):
            raise ValueError("malformed Git commit record boundary")
        header = fields[pos + 1].decode("ascii")
        if not header.startswith(HEADER) or fields[pos + 2] != b"":
            raise ValueError("missing Git commit record delimiter")
        marker, oid = header[len(HEADER) :].split()
        if oid not in all_commits or all_commits[oid]["kind"] != "patch":
            raise ValueError("invalid patch marker reference")
        record = all_commits[oid]
        if not (
            marker == "<" and record["side"] == "local"
            or marker == ">" and record["side"] == "remote"
        ):
            raise ValueError("unexpected Git patch side")
        if record["patchRelation"] != "UNCLASSIFIED":
            raise ValueError("duplicate Git patch record")
        # Path enumeration alone does not establish patch equivalence.
        record["patchRelation"] = "PATCH_DISTINCT_UNQUALIFIED"
        pos += 3
        first_path = True
        while pos < len(fields) and fields[pos] != b"":
            path = fields[pos]
            # Git inserts one LF between the header and the first name.
            # Remove *only* that separator; a genuine leading LF survives.
            if first_path:
                if not path.startswith(b"\n"):
                    raise ValueError("missing Git path separator")
                path = path[1:]
                first_path = False
            if not path:
                raise ValueError("empty Git path")
            record["changedPaths"].append(
                path.decode("utf-8", errors="surrogateescape")
            )
            pos += 1

    # A merge is not a single patch, but it still changes the checked-out
    # source tree. Project its exact first-parent path transition so downstream
    # owner/consumer qualification never silently drops merge-only effects.
    # Do not treat this diff as patch-ID or behavioral equivalence evidence.
    merges = [r for r in all_commits.values() if r["kind"] == "merge-provenance"]
    pairs = [(r["commit"], parent) for r in merges for parent in r["parents"]]
    paths = iter(merge_parent_paths(repo, pairs))
    for record in merges:
        first = next(paths)
        record["changedPaths"] = sorted(first)
        distinct_from_all = first.copy()
        for _ in record["parents"][1:]:
            distinct_from_all.intersection_update(next(paths))
        record["resultDistinctFromAllParentsPaths"] = sorted(distinct_from_all)
    # Exhaust the final batch so its trailing-record check also runs.
    if next(paths, None) is not None:
        raise ValueError("unexpected native merge parent record")

    missing = [
        r["commit"]
        for r in all_commits.values()
        if r["patchRelation"] == "UNCLASSIFIED"
    ]
    if missing:
        raise ValueError("missing exact patch classification: " + ",".join(missing[:5]))

    # Empty commits have no native patch ID; conservatively leave them
    # unqualified. Match nonempty IDs across the two sides, not within one
    # side. Both the DAG membership and every emitted ID must be complete.
    expected_ids = {
        oid for oid, record in all_commits.items()
        if record["kind"] == "patch" and record["changedPaths"]
    }
    patch_ids = literal_patch_ids(repo, spec, expected_ids)
    by_side: dict[str, set[str]] = {"local": set(), "remote": set()}
    for oid, digest in patch_ids.items():
        by_side[all_commits[oid]["side"]].add(digest)
    for oid, digest in patch_ids.items():
        side = all_commits[oid]["side"]
        opposite = "remote" if side == "local" else "local"
        if digest in by_side[opposite]:
            all_commits[oid]["patchRelation"] = "PATCH_ID_EQUIVALENT"

    mappings = owners(repo, right_oid)
    left_tree, right_tree = current_tree(repo, left_oid), current_tree(repo, right_oid)

    # Identity is the *exact* Git Blob plus file mode, not a guessed rename.
    # Preserve duplicates as ambiguous: identical content could belong to
    # unrelated consumers, and relocating source does not relocate its callers.
    def unique_blob_paths(tree: dict[str, str]) -> dict[str, str]:
        paths: dict[str, list[str]] = collections.defaultdict(list)
        for path, identity in tree.items():
            if ":blob:" in identity:
                paths[identity].append(path)
        return {
            identity: entries[0] for identity, entries in paths.items()
            if len(entries) == 1
        }

    unique_left = unique_blob_paths(left_tree)
    unique_right = unique_blob_paths(right_tree)
    counts: collections.Counter[str] = collections.Counter()
    owner_counts: collections.Counter[str] = collections.Counter()
    for record in all_commits.values():
        counts[record["side"] + ":" + record["patchRelation"]] += 1
        paths = record["changedPaths"]
        # An unmatched historical path is a missing owner binding, not
        # authority assigned to the repository root. Keep that distinction
        # while projecting its exact presence at both immutable Git tips.
        path_owners = {
            path: next(
                (owner for root, owner in mappings if path.startswith(root)),
                "ROOT_UNOWNED",
            )
            for path in paths
        }
        record["owners"] = sorted(set(path_owners.values()))
        unmapped_presence: collections.Counter[str] = collections.Counter()
        for path, owner in path_owners.items():
            if owner != "ROOT_UNOWNED":
                continue
            in_local, in_remote = path in left_tree, path in right_tree
            if in_local and in_remote:
                label = "BOTH_PRESENT"
            elif in_local:
                label = "LOCAL_ONLY"
            elif in_remote:
                label = "REMOTE_ONLY"
            else:
                label = "BOTH_ABSENT"
            unmapped_presence[label] += 1
        record["unmappedPathTipPresence"] = dict(unmapped_presence)
        for owner in record["owners"]:
            owner_counts[record["side"] + ":" + owner] += 1
        opposite = right_tree if record["side"] == "local" else left_tree
        own = left_tree if record["side"] == "local" else right_tree
        unique_own = unique_left if record["side"] == "local" else unique_right
        unique_opposite = unique_right if record["side"] == "local" else unique_left
        states = collections.Counter()
        exact_cross_paths = []
        for path in paths:
            own_blob, opposite_blob = own.get(path), opposite.get(path)
            if own_blob is None and opposite_blob is None:
                states["BOTH_TIPS_ABSENT"] += 1
            elif own_blob is not None and own_blob == opposite_blob:
                states["SAME_BLOB_AND_MODE"] += 1
            elif (
                opposite_blob is None
                and own_blob is not None
                and unique_own.get(own_blob) == path
                and (other_path := unique_opposite.get(own_blob)) is not None
                and other_path != path
            ):
                # Proves byte/mode identity across *unique final-tree paths*.
                # Does not prove historical move intent or consumer equivalence.
                states["CROSS_PATH_EXACT_BLOB_AND_MODE"] += 1
                exact_cross_paths.append(
                    {"sourcePath": path, "oppositePath": other_path}
                )
            elif opposite_blob is None:
                states["OPPOSITE_TIP_ABSENT"] += 1
            else:
                states["DIFFERENT_OR_OWN_TIP_ABSENT"] += 1
        record["pathRelations"] = dict(states)
        record["exactCrossPathMatches"] = exact_cross_paths
        record["consumerQualification"] = "UNKNOWN_REQUIRES_OWNER_CDC"

    actual = collections.Counter(r["side"] for r in all_commits.values())
    expected_left, expected_right = [
        int(n) for n in git(repo, "--no-replace-objects", "rev-list", "--left-right", "--count", spec).split()
    ]
    if actual["local"] != expected_left or actual["remote"] != expected_right:
        raise ValueError("DAG coverage mismatch")
    return {
        "kind": "ordivon.source-history-lego-projection",
        "truthRole": "derived-readonly-no-retirement-authority",
        "sourceCut": {"local": left_oid, "remote": right_oid, "commonAncestor": base},
        "counts": {"local": expected_left, "remote": expected_right},
        "ownerMappingSourceCut": right_oid,
        # Presence is defined by the source-bound Owner manifest, not by
        # whether a responsibility happens to have commits in this DAG.
        "ownerUniverse": sorted({name for _, name in mappings} | {"ROOT_UNOWNED"}),
        "patchClasses": dict(counts),
        "ownerMembership": dict(owner_counts),
        "warning": "Patch IDs, equal blobs and unique cross-path byte/mode matches do not prove consumer behavior, rename intent or safe retirement.",
        "commits": list(all_commits.values()),
    }


def owner_slice(projection: dict, owner: str) -> dict:
    """Project one current Owner without inventing retirement authority.

    Owner membership overlaps for commits touching several Owners. Therefore
    a collection of Owner views is a cover, not a disjoint Git partition.
    """
    records = projection["commits"]
    declared = projection["ownerUniverse"]
    if not isinstance(declared, list) or not all(
        isinstance(name, str) for name in declared
    ) or declared != sorted(set(declared)):
        raise ValueError("invalid source-bound Owner universe")
    if owner not in declared:
        raise ValueError(f"unknown Owner in source history: {owner!r}")

    bound = (
        set(declared)
        if type(declared) is list and all(type(name) is str for name in declared)
        else None
    )
    if any(
        name not in (bound if bound is not None and type(name) is str else declared)
        for item in records
        for name in item["owners"]
    ):
        raise ValueError("unbound historical Owner membership")
    global_counts = collections.Counter(item["side"] for item in records)
    if {side: global_counts[side] for side in ("local", "remote")} != projection["counts"]:
        raise ValueError("source-history global DAG coverage mismatch")

    picked = [item for item in records if owner in item["owners"]]
    counts = collections.Counter(item["side"] for item in picked)
    per_side = {side: counts[side] for side in ("local", "remote")}
    for side, count in per_side.items():
        expected = projection["ownerMembership"].get(side + ":" + owner, 0)
        if count != expected:
            raise ValueError("source-history Owner membership mismatch")

    return {
        "kind": "ordivon.source-history-lego-owner-view",
        "truthRole": projection["truthRole"],
        "sourceCut": projection["sourceCut"],
        "ownerMappingSourceCut": projection["ownerMappingSourceCut"],
        "owner": owner,
        "counts": per_side,
        "unfilteredCounts": projection["counts"],
        "warning": projection["warning"]
        + " Owner views overlap; they are not a disjoint partition.",
        "commits": picked,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--left", default="main")
    parser.add_argument("--right", default="origin/main")
    parser.add_argument("--owner", help="Restrict output to one natural Owner")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--impact-prefix",
        help="Compute task-local Git source impact for this exact directory; never proof PASS",
    )
    parser.add_argument(
        "--compact-impact",
        action="store_true",
        help="Agent-native short Git source delta; never certifies proof/installed reuse",
    )
    parser.add_argument("--max-members", type=int, default=10000)
    args = parser.parse_args()
    repo = args.repo.resolve()
    if args.compact_impact and args.impact_prefix is None:
        parser.error("--compact-impact requires --impact-prefix")
    if args.impact_prefix is not None:
        if args.owner is not None:
            parser.error("--owner is only supported for history, not source-impact queries")
        try:
            previous = git(repo, "--no-replace-objects", "rev-parse", "--verify", args.left + "^{commit}").strip()
            current = git(repo, "--no-replace-objects", "rev-parse", "--verify", args.right + "^{commit}").strip()
            report = source_membership_delta(
                repo, previous, current, args.impact_prefix, max_members=args.max_members
            )
            if args.compact_impact:
                report = compact_source_impact(report)
        except (subprocess.CalledProcessError, ValueError) as exc:
            parser.error(f"Git source impact is unqualified: {exc}")
    else:
        report = history(repo, args.left, args.right)
        if args.owner:
            report = owner_slice(report, args.owner)
    payload = json.dumps(report, ensure_ascii=True, separators=(",", ":")) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
