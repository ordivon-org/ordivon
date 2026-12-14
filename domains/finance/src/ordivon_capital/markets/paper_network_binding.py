"""Read-only provenance verification shared by Paper market adapters."""

import hashlib
import json
from pathlib import Path


def _require(condition, error):
    if not condition:
        raise RuntimeError(error)


def load_public_binding(path: Path, authorities: tuple[tuple[str, str, str], ...]) -> dict:
    d = json.loads(path.read_text())
    _require(
        d.get("kind") == "ordivon.capital.markets.network-v2-public-data-binding"
        and d.get("publicReadOnly") is True
        and d.get("directFallback") is False,
        "invalid public binding",
    )
    body = {k: v for k, v in d.items() if k != "bindingDigest"}
    digest = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    _require(d["bindingDigest"] == digest, "public binding digest mismatch")
    for name, host, profile in authorities:
        a = d["authorities"][name]
        _require(
            a["host"] == host and a["profile"] == profile and a["port"] == 443,
            "unexpected public authority",
        )
        _require(a["proxy"].startswith("http://127.0.0.1:"), "non-loopback authority")
        _require(
            "sha256:" + hashlib.sha256(Path(a["authorityFile"]).read_bytes()).hexdigest()
            == a["authorityDigest"],
            "installed public authority changed",
        )
    transport = d["transportConfig"]
    _require(
        "sha256:" + hashlib.sha256(Path(transport["file"]).read_bytes()).hexdigest()
        == transport["digest"],
        "installed Network transport changed",
    )
    return d
