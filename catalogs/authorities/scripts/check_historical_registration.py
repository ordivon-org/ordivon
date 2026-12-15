"""Reject retroactive edits to registered Authority provenance across a Git change.

Registration is a historical witness, not a live checkout-navigation pointer.
This is a change-level invariant; ordinary source/schema validators cannot
establish it from a single tree. New records and unrelated edits are allowed.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RECORDS = "catalogs/authorities/records/"
REVISION = re.compile(r"[0-9a-f]{7,64}\Z")
GIT = shutil.which("git")


# Per-object raw payload budget, not a bound on the whole parsed catalogue.
MAX_RECORD_BYTES = 8 * 1024 * 1024
# Optional cross-cut memo only; exhaustion must never reject a valid record.
# Charge the raw source size and a fixed metadata allowance per entry.
MAX_REUSE_BYTES = 8 * 1024 * 1024
MEMO_ENTRY_OVERHEAD = 256


def git(*args: str) -> bytes:
    if GIT is None:
        raise RuntimeError("Git is required for historic registration checking")
    return subprocess.check_output([GIT, "--no-replace-objects", *args], cwd=ROOT)


def read_projections(oids: list[bytes], cache: dict[bytes, tuple]) -> None:
    if not oids:
        return
    if GIT is None:
        raise RuntimeError("Git is required for historic registration checking")
    # Request one exact immutable object at a time through one native process.
    # Never allocate an entire batch or trust an unbounded size header.
    with subprocess.Popen(
        [GIT, "--no-replace-objects", "cat-file", "--batch"],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as child:
        try:
            if child.stdin is None or child.stdout is None:
                raise RuntimeError("Authority Git batch pipes unavailable")
            for oid in oids:
                child.stdin.write(oid + b"\n")
                child.stdin.flush()
                header = child.stdout.readline(128)
                fields = header.split()
                if (
                    not header.endswith(b"\n")
                    or len(fields) != 3
                    or fields[:2] != [oid, b"blob"]
                    or not fields[2].isdigit()
                ):
                    raise ValueError("Unexpected Authority Git batch object")
                size = int(fields[2])
                if size > MAX_RECORD_BYTES:
                    raise ValueError("Authority record exceeds raw byte budget")
                body = child.stdout.read(size)
                if len(body) != size or child.stdout.read(1) != b"\n":
                    raise ValueError("Incomplete Authority Git batch body")
                record = json.loads(body.decode("utf-8"))
                cache[oid] = (
                    record["id"],
                    record["provenance"]["registeredDate"],
                    record["provenance"]["registrationBasis"],
                    size,
                )
            child.stdin.close()
            if child.stdout.read(1):
                raise ValueError("Unexpected trailing Authority Git batch bytes")
            if child.wait():
                raise ValueError("Authority Git batch process failed")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def record_tree(revision: str) -> bytes:
    if not REVISION.fullmatch(revision):
        raise ValueError("Git source revision must be an explicit hexadecimal commit")
    # Compare the exact Git entry, including mode and tree identity. A failed
    # lookup raises. An absent directory is distinct from an existing entry.
    return git("ls-tree", "-z", revision, "--", RECORDS.rstrip("/"))


def registered_at(
    revision: str, *, cache: dict[bytes, tuple] | None = None
) -> dict[str, dict]:
    if not REVISION.fullmatch(revision):
        raise ValueError("Git source revision must be an explicit hexadecimal commit")
    entries = []
    for row in git("ls-tree", "-r", "-z", revision, "--", RECORDS).split(b"\0"):
        if not row:
            continue
        metadata, name = row.split(b"\t", 1)
        if not name.endswith(b".json"):
            continue
        _, kind, oid = metadata.split()
        if kind != b"blob" or not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", oid):
            raise ValueError("Authority record is not a Git blob")
        entries.append((name.decode("utf-8"), oid))
    # Required output is proportional to the catalogue. The optional
    # cross-cut memo may retain only a bounded raw-source charge.
    ids = list(dict.fromkeys(oid for _, oid in entries))
    projections = {oid: cache[oid] for oid in ids if cache is not None and oid in cache}
    missing = [oid for oid in ids if oid not in projections]
    read_projections(missing, projections)
    if cache is not None:
        charged = sum(value[3] + MEMO_ENTRY_OVERHEAD for value in cache.values())
        for oid in missing:
            value = projections[oid]
            cost = value[3] + MEMO_ENTRY_OVERHEAD
            if charged + cost <= MAX_REUSE_BYTES:
                cache[oid] = value
                charged += cost
    records = {}
    for path, oid in entries:
        identifier, date, basis, _ = projections[oid]
        if identifier in records:
            raise ValueError(f"duplicate Authority identity: {identifier}")
        records[identifier] = {
            "path": path,
            "registeredDate": date,
            "registrationBasis": basis,
        }
    return records


def changed_history(before: dict[str, dict], after: dict[str, dict]) -> list[str]:
    violations = []
    for identifier in sorted(before):
        if identifier not in after:
            violations.append(f"{identifier}: registered Authority identity removed")
            continue
        old, new = before[identifier], after[identifier]
        for field in ("registeredDate", "registrationBasis"):
            if old[field] != new[field]:
                violations.append(f"{identifier}: historic provenance.{field} changed")
    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    if record_tree(args.base) == record_tree(args.head):
        print("Authority registration tree unchanged")
        return 0
    cache: dict[bytes, tuple] = {}
    before = registered_at(args.base, cache=cache)
    after = registered_at(args.head, cache=cache)
    violations = changed_history(before, after)
    if violations:
        raise SystemExit(
            "Authority historical registration must not be rewritten as current "
            "navigation. Preserve the recorded witness; represent a correction "
            "as a separately evidenced replacement, not an in-place migration:\n"
            + "\n".join(violations)
        )
    print(
        f"Authority registration history preserved: {len(before.keys() & after.keys())} existing records"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
