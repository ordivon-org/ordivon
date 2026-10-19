#!/usr/bin/env python3
import argparse, datetime as dt, hashlib, json, os, platform, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MATRIX = ROOT / "evidence/capability-matrix.json"
CURRENT = ROOT / "evidence/current-capabilities.json"
SOURCE_ROOTS = ["Taskfile.yml", "config", "systemd", "acceptance", "scripts/capability-report.py", "evidence/capability-matrix.json"]

def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()

def source_fingerprint() -> str:
    """Fingerprint tracked behavior inputs using Git mode plus current tracked bytes.

    Git mode is the source semantic (100644/100755), not the filesystem mode chosen by
    a worktree creator or umask. Current bytes are read from the worktree so tracked
    dirty content still invalidates evidence. Untracked/generated files are excluded.
    """
    h = hashlib.sha256()
    raw = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--", *SOURCE_ROOTS]
    )
    rels = [x.decode() for x in raw.split(b"\0") if x]
    for rel in sorted(rels):
        p = ROOT / rel
        if not p.is_file():
            raise RuntimeError(f"tracked source input missing or not a regular file: {rel}")
        stage = subprocess.check_output(
            ["git", "-C", str(ROOT), "ls-files", "-s", "--", rel], text=True
        ).strip()
        if not stage:
            raise RuntimeError(f"tracked source input missing from index: {rel}")
        mode = stage.split()[0]
        digest = sha256_bytes(p.read_bytes())
        h.update(f"{rel}\0{mode}\0{digest}\n".encode())
    return "sha256:" + h.hexdigest()


def source_fingerprint_at_revision(revision: str) -> str:
    if not isinstance(revision, str) or not revision:
        raise ValueError("source revision missing")
    top = Path(subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "--show-toplevel"], text=True
    ).strip())
    prefix = ROOT.resolve().relative_to(top.resolve())
    subprocess.check_output(
        ["git", "-C", str(top), "rev-parse", "--verify", f"{revision}^{{commit}}"],
        stderr=subprocess.DEVNULL,
    )
    pathspecs = [str(prefix / rel) for rel in SOURCE_ROOTS]
    raw = subprocess.check_output(
        ["git", "-C", str(top), "ls-tree", "-r", "-z", revision, "--", *pathspecs]
    )
    entries = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        header, full_path = item.split(b"\t", 1)
        mode, object_type, object_id = header.split()
        if object_type != b"blob":
            raise RuntimeError(f"non-blob source input at revision: {full_path.decode()}")
        rel = str(Path(full_path.decode()).relative_to(prefix))
        blob = subprocess.check_output(
            ["git", "-C", str(top), "cat-file", "blob", object_id.decode()]
        )
        entries.append((rel, mode.decode(), sha256_bytes(blob)))
    h = hashlib.sha256()
    for rel, mode, digest in sorted(entries):
        h.update(f"{rel}\0{mode}\0{digest}\n".encode())
    return "sha256:" + h.hexdigest()

def os_release():
    vals = {}
    p = Path("/etc/os-release")
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k] = v.strip().strip('"')
    return {"id": vals.get("ID", "unknown"), "versionId": vals.get("VERSION_ID", "unknown")}

def platform_info():
    kernel = platform.release()
    info = {
        "system": platform.system(),
        "architecture": platform.machine(),
        "kernelRelease": kernel,
        "os": os_release(),
        "wsl": "microsoft" in kernel.lower() or bool(os.environ.get("WSL_INTEROP")),
    }
    stable = json.dumps(info, sort_keys=True, separators=(",", ":")).encode()
    return info, "sha256:" + sha256_bytes(stable)

def git_revision():
    try:
        return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        return "UNKNOWN"

def build_local_report():
    matrix = json.loads(MATRIX.read_text())
    plat, plat_digest = platform_info()
    local = matrix["localWsl"]
    return {
        "schemaVersion": 2,
        "platform": "current-wsl",
        "standing": local["standing"],
        "authority": {
            "entryPoint": local["entryPoint"],
            "acceptedAt": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
            "sourceRevision": git_revision(),
            "sourceFingerprint": source_fingerprint(),
            "platformFingerprint": plat_digest
        },
        "platformEvidence": plat,
        "generic": local["capabilities"],
        "historicalEvidence": local.get("historicalEvidence", {}),
        "externalFidelity": local["externalFidelity"],
        "outsideNetworkBoundary": {
            "windowsHostRebootWslAutolaunch": "WORKSTATION_BOOTSTRAP",
            "consumerCutover": "CONSUMER_MIGRATION",
            "legacyRetirement": "CONSUMER_MIGRATION"
        }
    }

def write_local(path: Path):
    report = build_local_report()
    path.write_text(json.dumps(report, indent=2, sort_keys=False) + "\n")
    print(path)

def git_top() -> Path:
    return Path(subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "--show-toplevel"], text=True
    ).strip())


def committed_evidence_failures(path: Path, report: dict) -> list[str]:
    failures = []
    if path.resolve() != CURRENT.resolve():
        return ["canonicalEvidencePath"]

    top = git_top()
    rel = str(CURRENT.resolve().relative_to(top.resolve()))
    status = subprocess.check_output(
        ["git", "-C", str(top), "status", "--porcelain=v1", "--untracked-files=all", "--", rel],
        text=True,
    ).strip()
    if status:
        failures.append("evidenceWorktreeDirty")
        return failures

    evidence_commit = subprocess.check_output(
        ["git", "-C", str(top), "log", "-1", "--format=%H", "--", rel], text=True
    ).strip()
    if not evidence_commit:
        return failures + ["evidenceCommitMissing"]

    lineage = subprocess.check_output(
        ["git", "-C", str(top), "rev-list", "--parents", "-n", "1", evidence_commit],
        text=True,
    ).split()
    if len(lineage) != 2:
        failures.append("evidenceCommitParents")
        return failures

    changed = subprocess.check_output(
        ["git", "-C", str(top), "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", evidence_commit],
        text=True,
    ).splitlines()
    if changed != [rel]:
        failures.append("evidenceCommitScope")

    source_revision = report.get("authority", {}).get("sourceRevision")
    if lineage[1] != source_revision:
        failures.append("evidenceCommitParent")
    return failures


def verify_local(path: Path, *, require_committed: bool):
    report = json.loads(path.read_text())
    _, plat_digest = platform_info()
    failures = []
    expected_source = source_fingerprint()
    expected = build_local_report()
    if report.get("schemaVersion") != 2: failures.append("schemaVersion")
    authority = report.get("authority", {})
    if authority.get("sourceFingerprint") != expected_source: failures.append("sourceFingerprint")
    if authority.get("platformFingerprint") != plat_digest: failures.append("platformFingerprint")
    if authority.get("entryPoint") != "task accept:local": failures.append("entryPoint")
    source_revision = authority.get("sourceRevision")
    try:
        subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--verify", f"{source_revision}^{{commit}}"],
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError, TypeError):
        failures.append("sourceRevision")
    else:
        ancestor = subprocess.run(
            ["git", "-C", str(ROOT), "merge-base", "--is-ancestor", source_revision, "HEAD"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if ancestor.returncode != 0:
            failures.append("sourceRevisionAncestry")
        if require_committed:
            try:
                revision_fingerprint = source_fingerprint_at_revision(source_revision)
            except (OSError, subprocess.CalledProcessError, RuntimeError, ValueError):
                failures.append("sourceRevision")
            else:
                if revision_fingerprint != authority.get("sourceFingerprint"):
                    failures.append("sourceRevisionBinding")
    if report.get("standing") != "LOCAL_WSL_GRADUATED": failures.append("standing")
    stable_fields = (
        "platform",
        "platformEvidence",
        "generic",
        "historicalEvidence",
        "externalFidelity",
        "outsideNetworkBoundary",
    )
    if any(report.get(field) != expected.get(field) for field in stable_fields):
        failures.append("reportProjection")
    if require_committed:
        failures.extend(committed_evidence_failures(path, report))
    if failures:
        raise SystemExit("stale/invalid capability report: " + ",".join(dict.fromkeys(failures)))
    print("evidence-local-current=PASS" if require_committed else "evidence-local-candidate=PASS")

ap = argparse.ArgumentParser()
ap.add_argument("command", choices=["write-local", "verify-local-candidate", "verify-local"])
ap.add_argument("--output", default=str(CURRENT))
a = ap.parse_args()
out = Path(a.output)
if a.command == "write-local":
    write_local(out)
elif a.command == "verify-local-candidate":
    verify_local(out, require_committed=False)
else:
    verify_local(out, require_committed=True)
