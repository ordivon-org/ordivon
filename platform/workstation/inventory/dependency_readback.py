"""Read local metadata or native JSON snapshots without running a package manager."""

import argparse
import hashlib
import json
import re
import tomllib
from email.parser import BytesHeaderParser
from pathlib import Path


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
    return json.loads(path.read_bytes().decode(), object_pairs_hook=unique)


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


def uv(root, name, version, environment):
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
        "distributionMatches": "unknown",
        "envSynchronized": "unknown",
    }
    values = {
        "lockedVersions": locked,
        "requiresPython": data.get("requires-python"),
        "environment": str(environment),
    }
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
        if len(sites) == 1:
            found = []
            for path in sites[0].glob(name.replace("-", "_") + "-*.dist-info/METADATA"):
                if not path.resolve().is_relative_to(environment):
                    continue
                headers = BytesHeaderParser().parsebytes(path.read_bytes())
                if re.sub(r"[-_.]+", "-", text(headers["Name"]).lower()) == name:
                    found.append(text(headers["Version"]))
            values["versions"] = sorted(found)
            if found:
                facts["distributionMatches"] = (
                    status(found == [version]) if len(found) == 1 else "conflict"
                )
    return (
        digest(
            {"lock": hashlib.sha256(lock).hexdigest(), "project": source(root, "pyproject.toml")}
        ),
        facts,
        values,
    )


def project(manager, root, name, version, capture, receipt=None, environment=None):
    root = root.resolve(strict=True)
    require(root.is_dir())
    text(name)
    text(version)
    if manager == "uv":
        require(receipt is None and environment is not None)
        identity, facts, values = uv(root, name, version, environment.resolve())
    else:
        require(environment is None and receipt is not None)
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
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--capture", required=True)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--receipt", type=Path)
    inputs.add_argument("--environment", type=Path)
    args = parser.parse_args()
    try:
        row = load(args.receipt) if args.receipt else None
        result = project(
            args.manager, args.root, args.name, args.version, args.capture, row, args.environment
        )
    except ValueError, KeyError, TypeError, OSError, RecursionError, AttributeError:
        print(json.dumps({"error": "INVALID_INVENTORY_READBACK"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
