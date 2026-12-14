"""Resolve research work to its original local release, never to caller-provided code."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from ordivon_capital.trading.usdm_protocol import require

RELEASES = Path("/opt/ordivon/capital-agent/releases")


def frozen_root(spec):
    revision = spec["revision"]
    require(re.fullmatch("[a-f0-9]{40}", revision), "INVALID_REVISION")
    root = RELEASES / revision / "domains/capital"
    require(
        root.resolve() == root
        and (root / "REVISION").is_file()
        and (root / "REVISION").read_text().strip() == revision,
        "FROZEN_RELEASE_MISSING",
    )
    sources = spec["contract"]["sources"]
    for required in (
        "uv.lock",
        "src/ordivon_capital/applications/research_lab.py",
        "src/ordivon_capital/research/perp_experiment.py",
    ):
        require(required in sources, "MISSING_FROZEN_SOURCE")
    for name, expected in sources.items():
        path = root / name
        require(
            path.resolve().is_relative_to(root)
            and path.is_file()
            and hashlib.sha256(path.read_bytes()).hexdigest() == expected,
            "FROZEN_SOURCE_CHANGED",
        )
    return root


def run_frozen(spec, operation, request):
    require(
        operation in {"status", "advance", "replay"} and request.get("action") != "REVIEW_LIVE",
        "CURRENT_LIVE_REVIEW_REQUIRED",
    )
    root = frozen_root(spec)
    # No inherited account or broker environment. Identity and CAS are checked by the
    # archived worker in its own transaction. The parent must not hold its advisory lock.
    env = dict(
        PATH="/usr/bin:/bin",
        PYTHONPATH=str(root / "src"),
        PYTHONDONTWRITEBYTECODE="1",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        ORDIVON_RESEARCH_DSN=os.environ["ORDIVON_RESEARCH_DSN"],
        ORDIVON_RESEARCH_PINNED=spec["revision"],
    )
    result = subprocess.run(
        [str(root / ".venv/bin/python"), "-m", "ordivon_capital.applications.research_lab"],
        cwd=root,
        env=env,
        timeout=72,
        capture_output=True,
        check=True,
        input=json.dumps([operation, request]),
        text=True,
    )
    response = json.loads(result.stdout)
    if "error" in response:
        raise ValueError(response["error"])
    require(response["experiment"] == request["experiment"], "WRONG_FROZEN_EXPERIMENT")
    require("CONTRACT_CHANGED" not in response.get("reasons", []), "FROZEN_CONTRACT_CHANGED")
    return response
