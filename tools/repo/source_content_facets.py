#!/usr/bin/env python3
"""Phase 1 source CONTENT-facet probe, complementary to source locator census.

Reads exact immutable Git objects. No working-tree search, eval, imports,
executions, filesystem moves, owner admission, or semantic/proof claims.
"""
from __future__ import annotations

import argparse
import ast
import collections
import hashlib
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path, PurePosixPath

if __package__:
    from .selector_source_contract import deployed_source_moves, matches_source_path
else:
    from selector_source_contract import deployed_source_moves, matches_source_path

SEED_PATH = "docs/architecture/evidence/ORDIVON_PHASE1_NAME_SEEDS_20261027_R4.json"
MAX_READ_BYTES = 98304
BINARY_EXTENSIONS = frozenset({".png",".jpg",".jpeg",".gif",".webp",".svgz",".ico",".wav",".mp3",".mp4",".mkv",".mov",".ogg",".flac",".pdf",".woff",".woff2",".ttf",".otf",".zip",".gz",".tar",".exe",".dll",".so",".bin",".wasm",".jar",".pkl",".sqlite",".db"})
SOURCE_EXTENSIONS = frozenset({".py",".rs",".ts",".tsx",".js",".mjs",".sh",".ps1",".gd",".lean",".sql",".rego",".cpp",".c",".h"})
TOPIC_HINTS = frozenset({"kind","schemaVersion","id","name","type","status","subjectRef","sourceCut","sourceRevision"})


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


def _local_git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    """Read exact local Git objects; acquisition is a distinct effect.

    Neither missing objects nor command diagnostics qualify a projection.
    Ambient Git selectors cannot redirect this explicit observation subject.
    """
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")
    p = subprocess.run(["git", "--no-replace-objects", "-C", str(repo), *args],
                       input=data, capture_output=True, check=False, env=env)
    if p.returncode or p.stderr:
        raise ValueError(f"Git local observation incomplete at {args[:2]}: {p.stderr[:280]!r}")
    return p.stdout


def git(*args: str, repo: Path) -> bytes:
    return _local_git(repo, *args)


def exact_git_commit(repo: Path, oid: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{40}",oid):
        raise ValueError("subject SourceCut must be exact 40-char lowercase OID")
    v=git("rev-parse","--verify",oid+"^{commit}",repo=repo).decode().strip()
    if oid!=v: raise ValueError("sourceCut does not identify an exact Git commit")
    return oid


def exact_tree(repo: Path, cut: str) -> list[dict]:
    cut=exact_git_commit(repo,cut)
    rows=[]
    for raw in git("ls-tree","-r","-z",cut,repo=repo).split(b"\0"):
        if not raw: continue
        header,name=raw.split(b"\t",1)
        mode,typ,oid=header.decode("ascii").split()
        rows.append({"path":name.decode("utf8","surrogateescape"),"mode":mode,
                     "objectType":typ,"blobOid":oid})
    if len(rows)!=len({x["path"] for x in rows}):
        raise ValueError("duplicate path in Git cut")
    return sorted(rows,key=lambda x:x["path"])


def _batch_input(oids: list[str]) -> bytes:
    if (any(not isinstance(oid, str) or not re.fullmatch(r"[a-f0-9]{40}", oid)
            for oid in oids) or len(set(oids)) != len(oids)):
        raise ValueError("Git batch requires distinct exact source blob OIDs")
    return "".join(s+"\n" for s in oids).encode("ascii")


def batch_sizes(repo: Path, oids: list[str]) -> dict[str,int]:
    raw = _local_git(repo, "cat-file", "--batch-check", data=_batch_input(oids))
    lines = raw.decode("ascii").splitlines()
    if len(lines) != len(oids):
        raise ValueError("incomplete Git object sizes")
    result = {}
    for oid, line in zip(oids, lines, strict=True):
        parts = line.split()
        if len(parts)!=3 or parts[0]!=oid or parts[1]!="blob" or not parts[2].isdigit():
            raise ValueError("incomplete or unexpected Git object identity")
        result[oid] = int(parts[2])
    return result


def batch_contents(repo: Path, oids: list[str], sizes: dict[str,int]) -> dict[str,bytes]:
    data_in = _batch_input(oids)
    if any(type(sizes.get(oid)) is not int or not 0 <= sizes[oid] <= MAX_READ_BYTES
           for oid in oids):
        raise ValueError("Git batch content requires qualified bounded blob sizes")
    data = _local_git(repo, "cat-file", "--batch", data=data_in)
    result={}; pos=0
    for oid in oids:
        nl=data.find(b"\n",pos)
        if nl < 0:
            raise ValueError("incomplete Git object header")
        header=data[pos:nl].decode("ascii").split()
        if (len(header)!=3 or header[0]!=oid or header[1]!="blob"
                or not header[2].isdigit()):
            raise ValueError("incomplete or wrong Git object returned")
        n=int(header[2])
        if n != sizes[oid]:
            raise ValueError("Git object size differs from qualified size")
        start=nl+1;stop=start+n
        if stop>=len(data) or data[stop:stop+1]!=b"\n":
            raise ValueError("missing complete blob delimiter")
        result[oid]=data[start:stop]
        pos=stop+1
    if pos!=len(data): raise ValueError("trailing bytes in Git batch")
    return result


def content_probe(path: str, mode: str, size: int, content: bytes | None) -> dict:
    ext=PurePosixPath(path).suffix.lower()
    if ext in BINARY_EXTENSIONS:
        return {"contentForm":"BINARY_OR_MEDIA_FILE","readStanding":"SKIPPED_BINARY"}
    if content is None:
        return {"contentForm":"LARGE_OR_UNREAD_FILE","readStanding":"SKIPPED_SIZE_BOUND",
                "bytes":size}
    try:
        text=content.decode("utf8")
    except UnicodeDecodeError:
        return {"contentForm":"OPAQUE_NON_UTF8","readStanding":"OPAQUE_ENCODING"}
    if "\x00" in text:
        return {"contentForm":"OPAQUE_BINARY_BYTES","readStanding":"OPAQUE_ENCODING"}
    if ext in (".json",".jsonl"):
        try:
            doc=json.loads(content if ext==".json" else text.splitlines()[0])
        except (ValueError,IndexError) as e:
            return {"contentForm":"JSON_SYNTAX_UNQUALIFIED","readStanding":"PARSE_FAILURE",
                    "errorClass":type(e).__name__}
        if isinstance(doc,dict):
            wanted={k:doc[k] for k in TOPIC_HINTS if k in doc and isinstance(doc[k],(str,int,bool))}
            return {"contentForm":"JSON_OBJECT_DECLARATION","readStanding":"SYNTAX_PARSED",
                    "claimedFields":dict(sorted(wanted.items()))}
        return {"contentForm":"JSON_"+type(doc).__name__.upper(),"readStanding":"SYNTAX_PARSED"}
    if ext==".py":
        try: mod=ast.parse(text)
        except SyntaxError:
            return {"contentForm":"PYTHON_SOURCE","readStanding":"SYNTAX_INVALID_OR_INCOMPATIBLE"}
        symbols=[n.name for n in mod.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))]
        return {"contentForm":"PYTHON_TEST_SOURCE" if path.split("/")[-1].startswith("test_") else "PYTHON_SOURCE",
                "readStanding":"SYNTAX_PARSED","topSymbols":symbols[:6]}
    if ext==".toml":
        try: config=tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return {"contentForm":"TOML_CONFIGURATION","readStanding":"PARSE_FAILURE"}
        return {"contentForm":"TOML_CONFIGURATION","readStanding":"SYNTAX_PARSED",
                "topKeys":list(config)[:8]}
    if ext==".md":
        heads=re.findall(r"(?m)^#{1,3}\s+(.+)$",text)
        return {"contentForm":"MARKDOWN_DOCUMENT","readStanding":"HEADING_EXTRACTED" if heads else "TEXT_ONLY",
                "headings":heads[:3]}
    if ext in SOURCE_EXTENSIONS:
        syntax={" .lean":"Lean"}.get(" "+ext,ext[1:].upper())
        matches=re.findall(r"(?m)^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|def|theorem|lemma|function|class|interface|export\s+(?:function|class|const)|CREATE\s+(?:TABLE|INDEX))\s+([A-Za-z_][\w]*)",text)
        return {"contentForm":"SOURCE_"+syntax,"readStanding":"LEXICAL_ONLY",
                "declaredSymbols":matches[:6]}
    if text.startswith("#!"):
        return {"contentForm":"SHEBANG_SCRIPT","readStanding":"SHEBANG_OBSERVED",
                "shebangInterpreter":text.splitlines()[0][:110]}
    if ext in (".yaml",".yml",".xml",".lock",".cfg",".ini",".service",".target",".timer"):
        return {"contentForm":"STRUCTURED_TEXT_OR_CONFIG","readStanding":"TEXT_OBSERVED"}
    if not ext and mode=="100755":
        return {"contentForm":"EXECUTABLE_TEXT_UNKNOWN_LANGUAGE","readStanding":"TEXT_OBSERVED"}
    return {"contentForm":"TEXT_OTHER_UNKNOWN_FUNCTION","readStanding":"TEXT_OBSERVED"}


def candidate_zone(path: str,zones: list[dict]) -> str:
    hits=[z for z in zones if z.get("sourcePrefix") and matches_source_path(path, z["sourcePrefix"])]
    if hits:
        # An explicitly narrower source region (the LEGO method Skill)
        # overrides the broad .agents/skills navigation region. This is
        # lexical source placement only; it does not confer ownership.
        specificity=max(len(z["sourcePrefix"]) for z in hits)
        specific=[z for z in hits if len(z["sourcePrefix"])==specificity]
        if len(specific)==1:return specific[0]["sourceRef"]
        raise ValueError("equally-specific source zones for "+path)
    roots=[z["sourceRef"] for z in zones if z.get("sourcePrefix")==""
           and "repository-root" in z.get("sourceRef","")]
    if len(roots)==1 and "/" not in path:
        return roots[0]
    raise ValueError("Unclassified physical source path: "+path)


def add_current_owner_source_zones(zones: list[dict], owner_manifest: dict,
                                   current_paths: set[str]) -> None:
    """Classify new *physical* owner roots without rewriting frozen 2026 seeds.

    The same exact Git SourceCut supplies the existing mechanical owner map.
    Source labels are not semantic ownership, deployment or LEGO admission.
    Unregistered/uncovered source paths must still fail closed.
    """
    if owner_manifest.get("truth_role") != "repository-mechanics-only-not-domain-authority":
        raise ValueError("source partition requires the mechanical owner manifest")
    for owner in owner_manifest.get("owners", []):
        root, name = owner["root"], owner["name"]
        if (not isinstance(root, str) or not root.endswith("/")
            or root.startswith("/") or ".." in root.split("/")
            or "\\" in root or "//" in root
            or not isinstance(name, str)
            or (name != "//" + root[:-1] and not re.fullmatch(r"[a-z][a-z0-9-]*", name))):
            raise ValueError("noncanonical source owner root/name")
        # Only add a source-only label if existing historical/migration
        # regions leave an actual tracked file under this owner unclassified.
        uncovered = any(path.startswith(root) and not any(
            zone.get("sourcePrefix") and matches_source_path(path, zone["sourcePrefix"])
            for zone in zones
        ) for path in current_paths)
        if uncovered:
            label = root[:-1] if name.startswith("//") else "registered-source-owner-" + name
            zones.append({"legacyName": None, "sourcePrefix": root, "sourceRef": "zone/" + label})


def validate_specific_aliases(specific: list[dict]) -> None:
    if len({v["candidateName"] for v in specific})!=len(specific):
        raise ValueError("duplicate scoped source display aliases")
    for v in specific:
        prefix=v.get("sourcePrefix")
        if (not isinstance(prefix,str) or not prefix.endswith("/")
                or prefix.startswith("/") or ".." in prefix.split("/")
                or chr(92) in prefix):
            raise ValueError("specific alias requires canonical Git source directory")
        if v.get("semanticQualification")!="UNQUALIFIED" or v.get("canRenamePhysicalPath") is not False:
            raise ValueError("source-only aliases cannot qualify meaning or authorize renames")


def compile_projection(repo: Path, cut: str) -> dict:
    if __package__:
        from .affected_owners import verification_manifest
    else:
        from affected_owners import verification_manifest

    rows=exact_tree(repo,cut)
    # The bounded source naming seeds are part of the same exact Git cut.
    # Avoid a private unmerged local commit as an implicit dependency.
    seed=json.loads(git("show",cut+":"+SEED_PATH,repo=repo))
    if seed.get("truthRole")!="NON_AUTHORITATIVE_SOURCE_LABEL_EVIDENCE_NOT_IMPLEMENTATION":
        raise ValueError("source naming seed cannot grant functional authority")
    # Source naming seeds are historical, content-addressed observations.
    # Reuse the Structure R2 relocation contract at this exact Git cut to
    # project a retired physical prefix onto its current location. The source
    # region identity remains unchanged: a move is not a semantic renaming.
    zones=[dict(zone) for zone in seed["sourceRegions"]]
    relocation=json.loads(git("show",cut+":docs/architecture/structure-r2-transition-r1.json",repo=repo))
    current_paths={row["path"] for row in rows}
    moves={}
    # Several historical paths can converge on one package. Apply exact seed
    # matches before deriving a fallback label from any broader parent.
    seeded = {zone.get("sourcePrefix") for zone in zones}
    pairs = (pair for row in relocation["mappings"] for pair in deployed_source_moves(row))
    for old, new in sorted(pairs, key=lambda pair: pair[0] not in seeded):
        if any(matches_source_path(path, old) for path in current_paths) or not any(
            matches_source_path(path, new) for path in current_paths
        ):
            raise ValueError("Deployed source relocation contradicts Git SourceCut: "+old)
        moves[old]=new
        exact=[z for z in zones if z.get("sourcePrefix")==old]
        if exact:
            for zone in exact:zone["sourcePrefix"]=new
        elif not any(z.get("sourcePrefix")==new for z in zones):
            # One nested S5 catalog moved out of a still-populated historical
            # region. Reuse the narrowest existing lexical label, not a new
            # semantic zone, Owner, or routing registry. A current target that
            # already has a lexical zone must not be duplicated.
            parents=[z for z in zones if z.get("sourcePrefix")
                     and matches_source_path(old, z["sourcePrefix"])]
            if parents:
                parent=max(parents,key=lambda z:len(z["sourcePrefix"]))
                zones.append({**parent,"sourcePrefix":new})

    dense=seed["denseCellAliases"]
    specific=seed["specificPathDisplayAliases"]
    def current_prefix(historical: str) -> str:
        for old,new in sorted(moves.items(),key=lambda pair:len(pair[0]),reverse=True):
            if matches_source_path(historical, old):
                return new+historical[len(old):]
        return historical

    # Split relocation aliases only map physical paths onto an EXISTING source
    # region. They cannot invent semantic Owner identities or modify the frozen
    # name seeds. Both mapping and current files come from the exact Git cut.
    for mapping in relocation["mappings"]:
        if mapping.get("mode")!="split" or mapping.get("standing") not in {
            "DEPLOYED","PARTIALLY_DEPLOYED"
        }:
            continue
        if len(mapping.get("sourcePaths",[]))!=1:
            continue
        old=mapping["sourcePaths"][0]
        seeds=[z for z in zones if z.get("sourcePrefix")==old]
        if not seeds:
            # A split can outlive its original source directory after retirement.
            # Reuse the nearest seeded parent for both partial and fully deployed
            # placements: lexical classification is not Owner admission.
            parents=[z for z in zones if z.get("sourcePrefix")
                     and matches_source_path(old, z["sourcePrefix"])]
            if parents:
                specificity=max(len(z["sourcePrefix"]) for z in parents)
                seeds=[z for z in parents if len(z["sourcePrefix"])==specificity]
        if len(seeds)!=1:
            continue
        old_still_present=any(matches_source_path(path, old) for path in current_paths)
        if mapping.get("standing")=="DEPLOYED" and old_still_present:
            raise ValueError("deployed source split retains old tracked SourceCut: "+old)
        if mapping.get("standing")=="PARTIALLY_DEPLOYED" and not old_still_present:
            raise ValueError("partial source split has no current source: "+old)
        placements=mapping.get("currentPlacementPaths")
        if not isinstance(placements,list) or not placements:
            raise ValueError("deployed source split missing placed prefixes: "+old)
        for placed in placements:
            if (not isinstance(placed,str) or not placed.endswith("/")
                or placed.startswith("/") or ".." in placed.split("/")
                or not any(matches_source_path(placed, t) for t in mapping["targetPaths"])
                or not any(path.startswith(placed) for path in current_paths)):
                raise ValueError("deployed source split placement not grounded: "+str(placed))
            if any(z["sourcePrefix"]==placed for z in zones):
                # Reuse an exact existing source region. For Research,
                # profiles/research already has a historically seeded label;
                # adding a duplicate would make the classification ambiguous.
                continue
            alias=dict(seeds[0])
            alias["sourcePrefix"]=placed
            zones.append(alias)
    # Post-seed owner additions use the existing mechanical manifest at this
    # exact SourceCut. Do not edit historical naming evidence to add a path.
    current_owner_manifest = tomllib.loads(git(
        "show", cut+":tools/repo/owners.toml", repo=repo
    ).decode("utf8"))
    add_current_owner_source_zones(zones, verification_manifest(repo, cut, current_owner_manifest), current_paths)
    validate_specific_aliases(specific)
    oids=sorted({x["blobOid"] for x in rows if x["objectType"]=="blob"})
    sizes=batch_sizes(repo,oids)
    eligible=[oid for oid in oids if sizes[oid]<=MAX_READ_BYTES]
    content=batch_contents(repo,eligible,sizes)
    content_counts=collections.Counter(); zones_count=collections.Counter()
    inspected=collections.Counter(); ambiguity=collections.Counter()
    path_rows=[];dense_hits=collections.defaultdict(list); maxsize=0
    for entry in rows:
        path=entry["path"]; zone=candidate_zone(path,zones)
        sz=sizes[entry["blobOid"]]; maxsize=max(maxsize,sz)
        content_info=content_probe(path,entry["mode"],sz,content.get(entry["blobOid"]))
        content_counts[content_info["contentForm"]]+=1;zones_count[zone]+=1
        inspected[content_info["readStanding"]]+=1
        match=[]
        for label in dense:
            prefix=current_prefix(label["sourcePrefix"])
            direct=label["directOnly"]
            if matches_source_path(path, prefix) and (not direct or "/" not in path[len(prefix):]):
                match.append(label["proposedName"])
        if len(match)>1: ambiguity["DENSE_GROUP_OVERLAP"]+=1
        for name in match:dense_hits[name].append(path)
        observed={"path":path,"sourceIdentity":entry["mode"]+":"+entry["objectType"]+":"+entry["blobOid"],
                  "sourceZone":zone,"contentProbe":content_info,
                  "denseCandidateLabels":match,"functionalIdentity":"UNKNOWN",
                  "actualConsumers":"UNKNOWN","installedState":"UNKNOWN",
                  "lifecycleCurrentness":"SOURCECUT_ONLY","semanticProof":"NOT_EVALUATED"}
        path_rows.append(observed)
    # Source-level proposed rename labels are *data*, not a second resolver.
    # The existing affected_owners/source lookup remains the sole exact-cut
    # identity selector. These rows add observed *contents* at specific prefixes.
    scoped_summary=[]
    for alias in specific:
        prefix=alias["sourcePrefix"]
        active_prefix=current_prefix(prefix)
        members=[row for row in path_rows if matches_source_path(row["path"], active_prefix)]
        contents=collections.Counter(row["contentProbe"]["contentForm"] for row in members)
        # A kind field is a syntactic self-description, not verification
        # of a live authority, producer, consumer or executable behavior.
        claimed=collections.Counter(
            str(kind) for row in members
            if isinstance((kind := row["contentProbe"].get("claimedFields",{}).get("kind")),str)
        )
        scoped_summary.append({
            "oldSourcePrefix":prefix,
            "currentSourcePrefix":active_prefix,
            "proposedAgentDisplayName":alias["candidateName"],
            "priorSourceCutCount":alias["priorTrackedCount"],
            "observedCurrentCount":len(members),
            "sourceCutCountDelta":len(members)-alias["priorTrackedCount"],
            "observedFileContentForms":dict(sorted(contents.items())),
            "observedSelfDeclaredKinds":dict(sorted(claimed.items())),
            "agentNameStanding":"ADVISORY_LEXICAL_AND_SYNTAX_ONLY",
            "sourceIdentityStanding":"PHYSICAL_GIT_PREFIX_ONLY",
            "semanticStanding":"UNKNOWN",
            "consumerStanding":"UNKNOWN",
            "installedStanding":"UNKNOWN",
            "mayPhysicallyRename":False
        })
    # Independent peer's 12 exact Git blob + literal marker counterexamples
    # constrain naming errors; they do NOT prove actual runtime consumption.
    peer_counterexamples=seed["contentObservedNameCounterexamples"]
    pathindex={row["path"]:row for row in rows}
    peer_summary=[]
    for witness in peer_counterexamples:
        original=witness["witnessPath"]
        entry=pathindex.get(original)
        prior_oid=witness["baselineWitnessGitBlob"]
        present_oid=entry["blobOid"] if entry is not None else None
        marker=witness["expectedLiteralContentMarker"].encode("utf8")
        blob=content.get(present_oid) if present_oid is not None else None
        status=("WITNESS_NOT_IN_GIT_CUT" if entry is None else
                "WITNESS_BLOB_CHANGED" if present_oid!=prior_oid else
                "WITNESS_CONTENT_NOT_READ" if blob is None else
                "WITNESS_GIT_BLOB_AND_LITERAL_MATCH" if marker in blob else
                "WITNESS_MARKER_MISSING")
        prefix=witness["sourcePrefix"]
        source_count=sum(matches_source_path(x["path"], prefix) for x in rows)
        other=[x["candidateName"] for x in specific if
               x["sourcePrefix"]==prefix]
        peer_summary.append({
           "sourcePrefix":prefix,
           "displayCandidate":witness["proposedDisplayName"],
           "otherDisplayCandidatesSamePrefix":sorted(other),
           "semanticFalseFriend":witness["misleadingLegacyConflation"],
           "witnessSourcePath":original,
           "witnessSourceIdentity":None if entry is None else
                                   entry["mode"]+":"+entry["blobOid"],
           "baselineWitnessBlob":prior_oid,
           "witnessStatus":status,
           "priorMemberCount":witness["priorPrefixFileCount"],
           "currentMemberCount":source_count,
           "consumerStanding":"UNKNOWN",
           "formalSemanticStanding":"NOT_PROVED",
           "physicalRenameAllowed":False,
        })
    dense_summary=[]
    for label in dense:
        name=label["proposedName"];paths=sorted(dense_hits[name])
        # Historical naming seeds are not an active-path authority. Source
        # relocation or retirement can legitimately leave a lexical seed
        # with no current physical members; report zero instead of requiring
        # an obsolete directory or inventing a second relocation registry.
        byform=collections.Counter(r["contentProbe"]["contentForm"] for r in path_rows if r["path"] in set(paths))
        dense_summary.append({"cellRef":label["sourceCell"],"label":name,
                              "oldCount":label["baselineCount"],"newCount":len(paths),
                              "sourceCutDrift":len(paths)-label["baselineCount"],
                              "observedForms":dict(sorted(byform.items())),
                              "scopeStanding":"DENSE_LABEL_CONTENT_SYNTAX_REFINEMENT_ONLY" if paths
                              else "HISTORICAL_LABEL_NO_CURRENT_PHYSICAL_MATCH"})
    payload={
      "kind":"ordivon.phase1.source-content-facets-r4",
      "sourceCut":cut,"sourceTree":git("rev-parse",cut+"^{tree}",repo=repo).decode().strip(),
      "baselinePeerSourceCut":seed["baseGitSourceCut"],
      "r2PeerObservationGitCut":seed["priorR2ObservationGitCut"],
      "r3PeerObservationGitCut":seed["priorR3ObservationGitCut"],
      "namingSeedFile":SEED_PATH,
      "namingSeedBlob":next((r["blobOid"] for r in rows if r["path"]==SEED_PATH),None),
      "truthRole":"ADVISORY_REPRODUCIBLE_SOURCE_CONTENT_NOT_SEMANTIC_OWNER_OR_PROOF",
      "summary":{
       "tracked":len(rows),"accountedFor":len(path_rows),"zones":len(zones),
       "registeredSourceAreas":len([z for z in zones if z["sourceRef"].startswith("zone/")]),
       "allZones":dict(sorted(zones_count.items())),"contentForms":dict(sorted(content_counts.items())),
       "readStandings":dict(sorted(inspected.items())),"maxBlobSize":maxsize,
       "denseAliases":dense_summary,
       "specificAliases":scoped_summary,
       "contentObservedCounterexamples":peer_summary,
       "scopedNameSyntaxOnly":True,
       "denseGroupOverlap":dict(ambiguity),
       "r2RecursiveCellClaimsFromPriorSurvey":718,
       "nestedCellsAreNotDisjoint":True,
       "allFunctionalIdentitiesQualified":0,
       "sourcePathMoves":0},
      "paths":path_rows
    }
    payload["sourcePathSetHash"]="sha256:"+hashlib.sha256(
        "\n".join(x["path"]+" "+x["sourceIdentity"] for x in path_rows).encode("utf8","surrogateescape")
    ).hexdigest()
    if len(path_rows)!=len({x["path"] for x in path_rows}):
        raise AssertionError("nonunique source path")
    return payload


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source-cut",required=True)
    p.add_argument("--summary",action="store_true")
    p.add_argument("--output")
    p.add_argument("--repo",type=Path,default=Path.cwd())
    args=p.parse_args()
    doc=compile_projection(args.repo, args.source_cut)
    if args.summary:doc={k:v for k,v in doc.items() if k!="paths"}
    body=json.dumps(doc,ensure_ascii=False,sort_keys=True,indent=2)+"\n"
    if args.output:Path(args.output).write_text(body,encoding="utf8")
    else:print(body,end="")


if __name__=="__main__":main()
