"""Read local metadata or native JSON snapshots without running a package manager."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tomllib
from email.parser import BytesHeaderParser
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError


def digest(value):
    raw = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate field")
    return result


def require(valid):
    if not valid:
        raise ValueError("invalid native evidence")


def text(value):
    require(isinstance(value, str) and value and value.strip() == value and value.isprintable())
    return value


def status(flag):
    require(type(flag) is bool)
    return "supported" if flag else "refuted"


def load(path):
    raw = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
    row = json.loads(raw.decode(), object_pairs_hook=unique)
    digest(row)  # Validate finite numbers and UTF-8 even in fields omitted by the projection.
    return row


def source(root, *files):
    return digest({file: hashlib.sha256((root / file).read_bytes()).hexdigest() for file in files})


def mise(root, name, version, row):
    require(
        row["kind"] == "ordivon.workstation.executable-path-observation"
        and type(row["schemaVersion"]) is int
        and row["schemaVersion"] == 1
    )
    require(row["miseScope"]["cwd"] == str(root))
    commands = [c for c in row["commands"] if c["name"] == name]
    require(len(commands) == 1)
    resolution = commands[0]["mise"]
    inventory = row["miseInventory"]
    values = {
        "observedAt": text(row["observedAt"]),
        "node": text(row["node"]),
        "pathSha256": text(row["pathSha256"]),
        "resolution": text(resolution["resolution"]),
    }
    facts = {
        "installed": "unknown",
        "active": "unknown",
        "commandNameResolved": "unknown",
        "loaded": "unsupported",
    }
    if resolution["resolution"] == "resolved":
        values["path"] = text(resolution["executablePath"])
        facts["commandNameResolved"] = "supported"
    if inventory["state"] == "observed" and name in inventory["providerKeys"]:
        installed = inventory["installedVersions"][name]
        active = inventory["activeVersions"][name]
        require(isinstance(installed, list) and all(text(x) for x in installed))
        facts["installed"] = status(version in installed)
        if active is not None:
            require(isinstance(active, list) and all(text(x) for x in active))
            facts["active"] = (
                status(version in active) if set(active) <= set(installed) else "conflict"
            )
        values.update(
            provider=text(inventory["providerKeys"][name]), installed=installed, active=active
        )
    return digest(values), facts, values


def cargo(root, name, version, row):
    require(
        type(row["version"]) is int and row["version"] == 1 and row["workspace_root"] == str(root)
    )
    members = row["workspace_members"]
    require(isinstance(members, list) and all(text(x) for x in members))
    packages = row["packages"]
    require(isinstance(packages, list))
    ids = [text(p["id"]) for p in packages]
    require(
        len(set(ids)) == len(ids) and len(set(members)) == len(members) and set(members) <= set(ids)
    )
    matches = [
        p["id"]
        for p in packages
        if p["id"] in members and p["name"] == name and p["version"] == version
    ]
    require(len(matches) <= 1)
    graph = row["resolve"]
    if graph is not None:
        require(isinstance(graph, dict) and isinstance(graph["nodes"], list))
        nodes = [text(n["id"]) for n in graph["nodes"]]
        require(len(nodes) == len(set(nodes)) and set(nodes) <= set(ids))
    facts = {
        "workspaceMember": status(bool(matches)),
        "graphObserved": "unsupported"
        if graph is None
        else status(bool(matches) and matches[0] in nodes),
        "closureComplete": "unsupported",
    }
    return digest(row), facts, {"memberIds": matches, "resolvePresent": graph is not None}


def pnpm(root, name, version, rows):
    require(re.fullmatch(r"(@[A-Za-z0-9_-][A-Za-z0-9_.-]*/)?[A-Za-z0-9_-][A-Za-z0-9_.-]*", name))
    require(isinstance(rows, list))
    roots = [r for r in rows if r["path"] == str(root)]
    require(len(roots) == 1)
    listed = set()
    for group in ("dependencies", "devDependencies", "optionalDependencies"):
        entries = roots[0].get(group, {})
        require(isinstance(entries, dict))
        if name in entries:
            listed.add(text(entries[name]["version"]))
    facts = {
        "packageListed": status(version in listed) if len(listed) <= 1 else "conflict",
        "manifestMatches": "unknown",
    }
    values = {"listedVersions": sorted(listed)}
    # Never traverse paths supplied by a manager snapshot.
    path = root / "node_modules" / name / "package.json"
    if path.resolve().is_relative_to(root):
        try:
            local = load(path)
        except FileNotFoundError:
            facts["manifestMatches"] = "refuted"
        else:
            values.update(observedName=text(local["name"]), observedVersion=text(local["version"]))
            facts["manifestMatches"] = status(local["name"] == name and local["version"] == version)
    return digest(roots[0]), facts, values


def wheel_root(
    path: Path, name: str, version: str, site: Path | None, metadata: str
) -> tuple[str, dict]:
    # Compare only declared root files. Installers rewrite RECORD and relocate .data.
    info = f"{name.replace('-', '_')}-{version}.dist-info"
    with path.open("rb") as stream:
        artifact = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
        with ZipFile(stream) as archive:
            files = {}
            keys = set()
            for entry in archive.infolist():
                member = text(entry.filename)
                parts = member.removesuffix("/").split("/")
                require(entry.orig_filename == member and "\\" not in member)
                require(
                    all(
                        p not in ("", ".", "..") and ":" not in p and p.rstrip(" .") == p
                        for p in parts
                    )
                )
                key = os.path.normcase(member.removesuffix("/"))
                require(key not in keys)
                keys.add(key)
                if not entry.is_dir():
                    files[member] = entry
            require(
                {m.split("/")[0] for m in files if m.split("/")[0].endswith(".dist-info")} == {info}
            )
            headers = BytesHeaderParser().parsebytes(archive.read(files[info + "/METADATA"]))
            require(len(headers.get_all("Name", [])) == len(headers.get_all("Version", [])) == 1)
            require(
                re.sub(r"[-_.]+", "-", text(headers["Name"]).lower()) == name
                and text(headers["Version"]) == version
            )
            flags = BytesHeaderParser().parsebytes(archive.read(files[info + "/WHEEL"]))
            require(flags.get_all("Wheel-Version") == ["1.0"])
            pure = flags.get_all("Root-Is-Purelib")
            require(pure in (["true"], ["false"]))
            del files[info + "/RECORD"]
            values = {"sha256": artifact, "memberCount": len(files)}
            if pure != ["true"] or any(m.split("/")[0].endswith(".data") for m in files):
                return "unsupported", values
            if metadata != "supported":
                return metadata, values
            require(site is not None)
            expected = {}
            for member in sorted(files):
                with archive.open(files[member]) as content:
                    expected[member] = hashlib.file_digest(content, "sha256").hexdigest()
        stream.seek(0)
        require(artifact == "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest())
    actual = {}
    changed = []
    missing = []
    for member, want in expected.items():
        target = (site / member).resolve()
        require(target.is_relative_to(site))
        if not target.is_file():
            missing.append(member)
            continue
        with target.open("rb") as content:
            actual[member] = hashlib.file_digest(content, "sha256").hexdigest()
        if actual[member] != want:
            changed.append(member)
    values.update(
        expectedDigest=digest(expected),
        observedDigest=digest(actual),
        changed=changed,
        missing=missing,
    )
    return status(actual == expected), values


def metadata_record(path: Path, environment: Path, name: str) -> dict[str, str]:
    record = {"path": path.relative_to(environment).as_posix()}
    if not path.resolve().is_relative_to(environment):
        return record | {"issue": "outside_environment"}
    try:
        if not stat.S_ISDIR(path.parent.stat().st_mode):
            return record | {"issue": "not_directory"}
        if not stat.S_ISREG(path.stat().st_mode):
            return record | {"issue": "not_regular"}
        data = path.read_bytes()
    except FileNotFoundError:
        return record | {"issue": "missing"}
    except OSError:
        return record | {"issue": "unreadable"}
    record["sha256"] = "sha256:" + hashlib.sha256(data).hexdigest()
    headers = BytesHeaderParser().parsebytes(data)
    for field in ("Name", "Version"):
        if len(headers.get_all(field, [])) > 1:
            return record | {"issue": f"duplicate_{field.lower()}"}
    if headers.defects:
        return record | {"issue": "incomplete"}
    try:
        observed = re.sub(r"[-_.]+", "-", text(headers["Name"]).lower())
        version = text(headers["Version"])
    except ValueError:
        return record | {"issue": "incomplete"}
    if observed != name:
        return record | {"issue": "name_mismatch"}
    return record | {"version": version}


def read_metadata(
    site: Path, environment: Path, name: str, version: str
) -> tuple[list[dict[str, str]], str, str]:
    records = []
    for entry in sorted(site.iterdir(), key=lambda path: path.name):
        if not entry.name.endswith(".dist-info"):
            continue
        package, _, suffix = entry.name.removesuffix(".dist-info").rpartition("-")
        if suffix and re.sub(r"[-_.]+", "-", package.lower()) == name:
            records.append(metadata_record(entry / "METADATA", environment, name))
    issues = {r["issue"] for r in records if "issue" in r}
    versions = [r["version"] for r in records if "version" in r]
    present = status(any("sha256" in r for r in records))
    if present == "refuted" and issues - {"missing"}:
        present = "unknown"
    matches = "unknown"
    if len(versions) > 1 or issues & {"duplicate_name", "duplicate_version", "name_mismatch"}:
        matches = "conflict"
    # The predicate concerns a single readable METADATA. An empty directory
    # contributes no competing headers. An unreadable record leaves doubt.
    elif len(versions) == 1 and not issues - {"missing"}:
        matches = status(versions == [version])
    return records, present, matches


def uv(root, name, version, environment, wheel=None):
    # Exact lock entry and dist-info metadata are weaker than solver or sync receipts.
    lock = (root / "uv.lock").read_bytes()
    data = tomllib.loads(lock.decode())
    require(type(data["version"]) is int and data["version"] == 1)
    require(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name))
    locked = sorted(
        {text(p["version"]) for p in data["package"] if p["name"] == name and "version" in p}
    )
    facts = {
        "lockEntry": status(version in locked),
        "lockCurrent": "unsupported",
        "environmentPresent": "unknown",
        "metadataPresent": "unknown",
        "distributionMatches": "unknown",
        "envSynchronized": "unknown",
    }
    values = {
        "lockedVersions": locked,
        "requiresPython": data.get("requires-python"),
        "environment": str(environment),
        "metadata": {"sites": [], "records": []},
    }
    site = None
    try:
        config = (environment / "pyvenv.cfg").read_bytes()
    except FileNotFoundError:
        facts.update(environmentPresent="refuted", envSynchronized="refuted")
    else:
        facts["environmentPresent"] = "supported"
        values["configDigest"] = "sha256:" + hashlib.sha256(config).hexdigest()
        sites = [
            p
            for p in [
                environment / "Lib/site-packages",
                *environment.glob("lib/python*/site-packages"),
            ]
            if p.is_dir()
        ]
        values["metadata"]["sites"] = sorted(p.relative_to(environment).as_posix() for p in sites)
        if len(sites) == 1:
            site = sites[0].resolve()
            if site.is_relative_to(environment):
                records, present, matches = read_metadata(site, environment, name, version)
                values["metadata"]["records"] = records
                values["versions"] = sorted(r["version"] for r in records if "version" in r)
                facts.update(metadataPresent=present, distributionMatches=matches)
            else:
                require(wheel is None)
    inputs = {"lock": hashlib.sha256(lock).hexdigest(), "project": source(root, "pyproject.toml")}
    if wheel is not None:
        facts["wheelRootMatches"], values["wheel"] = wheel_root(
            wheel, name, version, site, facts["distributionMatches"]
        )
        inputs["wheel"] = values["wheel"]["sha256"]
    return digest(inputs), facts, values


def project(manager, root, name, version, capture, receipt=None, environment=None, *, wheel=None):
    root = root.resolve(strict=True)
    require(root.is_dir())
    text(name)
    text(version)
    if manager == "uv":
        require(receipt is None and environment is not None)
        identity, facts, values = uv(root, name, version, environment.resolve(), wheel)
    else:
        require(wheel is None and environment is None and receipt is not None)
        identity, facts, values = {"mise": mise, "cargo": cargo, "pnpm": pnpm}[manager](
            root, name, version, receipt
        )
    values.update(captureRef=text(capture), root=str(root), name=name, version=version)
    facts["consumerPassed"] = "unsupported"
    binding = dict(
        owner="workstation",
        operation=manager + ".inventory",
        subject=f"{name}@{version}",
        source=identity,
        context=digest([str(root), values.get("environment"), values.get("node")]),
    )
    result = dict(
        kind="ordivon.interface-readback",
        schemaVersion=1,
        binding=binding,
        effects=["read"],
        facts=facts,
        values=values,
    )
    binding["sample"] = digest(result)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manager", choices=["mise", "cargo", "pnpm", "uv"])
    parser.add_argument("name")
    parser.add_argument("version")
    parser.add_argument("--root", type=Path, action="append", default=[])
    parser.add_argument("--capture", required=True, action="append")
    parser.add_argument("--wheel", type=Path, action="append", default=[], help="uv only")
    parser.add_argument("--environment", type=Path, action="append", default=[], help="uv only")
    parser.add_argument(
        "--receipt",
        action="append",
        default=[],
        help="mise/cargo/pnpm UTF-8 JSON path or - for stdin",
    )
    args = parser.parse_args()
    uv_mode = args.manager == "uv"
    valid = (
        len(args.environment) == 1 and not args.receipt and len(args.wheel) <= 1
        if uv_mode
        else len(args.receipt) == 1 and not args.environment and not args.wheel
    )
    if not valid:
        print(
            json.dumps(
                {
                    "error": "INVALID_INVENTORY_READBACK",
                    "reason": "invalid_manager_inputs",
                    "manager": args.manager,
                    "required": ["--environment" if uv_mode else "--receipt"],
                    "optional": ["--wheel"] if uv_mode else [],
                }
            )
        )
        return 2
    try:
        require(len(args.capture) == 1 and len(args.root) <= 1)
        result = project(
            args.manager,
            args.root[0] if args.root else Path.cwd(),
            args.name,
            args.version,
            args.capture[0],
            receipt=load(args.receipt[0]) if args.receipt else None,
            environment=args.environment[0] if args.environment else None,
            wheel=args.wheel[0] if args.wheel else None,
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        RuntimeError,
        AttributeError,
        BadZipFile,
        ZlibError,
        EOFError,
    ):
        print(json.dumps({"error": "INVALID_INVENTORY_READBACK"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
