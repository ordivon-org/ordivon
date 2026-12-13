"""Exercise the real archive commands without running any deployment steps."""

import shutil
import subprocess
from pathlib import Path

import pytest

from ordivon_capital.applications import research_lab, research_release

DOMAIN = Path(__file__).resolve().parents[1]
EGRESS = Path("platform/network/consumers/finance/config/egress.json")
CATALOG = "ordivon-capital-binance-catalog"


@pytest.fixture(scope="module")
def source_tree(tmp_path_factory):
    repo = tmp_path_factory.mktemp("finance-source")
    source = repo / "domains/finance"
    (repo / EGRESS).parent.mkdir(parents=True)
    shutil.copyfile(DOMAIN.parents[1] / EGRESS, repo / EGRESS)
    for directory in ("src", "scripts", "tools", "infra/systemd", "config/equity_perp_paper"):
        shutil.copytree(
            DOMAIN / directory,
            source / directory,
            ignore=shutil.ignore_patterns("__pycache__", ".venv", "node_modules", "target"),
        )
    for file in ("uv.lock", "pyproject.toml", "config/network_v2_public_data.json"):
        shutil.copyfile(DOMAIN / file, source / file)
    (source / "contracts").mkdir()
    (source / "contracts/example.json").write_text("{}")

    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=repo, text=True, env={"PATH": "/usr/bin:/bin"}
        ).strip()

    git("init", "-q", "--object-format=sha1")
    git("add", "-f", "domains/finance", str(EGRESS))
    return repo, git("write-tree")


@pytest.mark.parametrize(
    "installer,unit,end",
    [
        ("finance-agent", "ordivon-capital-usdm-observe.service", "chmod 0755"),
        ("binance-catalog-worker", CATALOG + ".service", "uv venv"),
        ("equity-perp-paper", "ordivon-capital-equity-perp-paper@.service", "runtime="),
    ],
)
def test_archive_release_layout(source_tree, tmp_path, monkeypatch, installer, unit, end):
    repo, revision = source_tree
    script = (DOMAIN / "scripts" / ("install-" + installer)).read_text()
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    # Only extract the staging block. Never execute service, credential or environment setup.
    block = script[script.index("    git -C ") :]
    block = block[: block.index("\n    " + end)]
    assert " archive " in block and "/etc/" not in block and "/opt/" not in block
    stage = tmp_path / revision
    release = stage if installer == "finance-agent" else stage / "release"
    release.mkdir(parents=True)
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", f"units=({CATALOG}.service {CATALOG}.timer)\n" + block],
        cwd=repo,
        env=dict(
            PATH="/usr/bin:/bin",
            root=str(repo),
            repo=str(repo),
            rev=revision,
            commit=revision,
            stage=str(stage),
            unit=unit,
        ),
        check=True,
    )
    domain = release / "domains/capital"
    assert not (release / "domains/finance").exists()
    assert (domain / "infra/systemd" / unit).is_file()
    if installer == "finance-agent":
        monkeypatch.setattr(research_release, "RELEASES", tmp_path)
        spec = dict(revision=revision, contract=research_lab.contract())
        assert research_release.frozen_root(spec) == domain
        assert (domain / "scripts/run-finance-agent-mcp").is_file()
        (domain / "uv.lock").write_bytes(b"changed")
        with pytest.raises(ValueError, match="FROZEN_SOURCE_CHANGED"):
            research_release.frozen_root(spec)
    elif installer == "binance-catalog-worker":
        assert "$commit:domains/finance/config/private_reality_policy.json" in script
        assert (domain / "infra/systemd/binance-catalog-requirements.lock").is_file()
        assert (domain / "tools/finance_catalog_refresh.py").is_file()
        assert not (domain / "src").exists()
    else:
        assert "$commit:domains/finance/config/equity_perp_paper/$symbol.json" in script
        assert (domain / "config/equity_perp_paper/QQQUSDT.json").is_file()
        assert (domain / "tools/nautilus_rc9/equity_perp_paper_service.py").is_file()
    if installer == "equity-perp-paper":
        assert not (release / EGRESS).exists()
    else:
        assert (release / EGRESS).read_bytes() == (DOMAIN.parents[1] / EGRESS).read_bytes()
