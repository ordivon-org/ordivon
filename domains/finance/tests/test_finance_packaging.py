"""Exercise the real archive commands without running any deployment steps."""

import json
import runpy
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from ordivon_capital.applications import research_lab, research_release

DOMAIN = Path(__file__).resolve().parents[1]
CONFIG = Path("platform/network/consumers/finance/config/")
UNITS = Path("platform/network/consumers/finance/systemd/")
TASKFILE = Path("platform/network/consumers/finance/Taskfile.yml")
READY = Path("platform/network/consumers/finance/ready.sh")
CLASSIFIER = Path("platform/network/scripts/native-sourcecut.py")
TOOLS = Path("platform/network/mise.toml")
EGRESS = CONFIG / "egress.json"
CATALOG = "ordivon-capital-binance-catalog"


@pytest.fixture(scope="module")
def source_tree(tmp_path_factory):
    repo = tmp_path_factory.mktemp("finance-source")
    source = repo / "domains/finance"
    for directory in (CONFIG, UNITS):
        shutil.copytree(DOMAIN.parents[1] / directory, repo / directory)
    (repo / TASKFILE.parent / "README.md").write_text("not an installed input")
    for path in (TASKFILE, READY, CLASSIFIER, TOOLS):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DOMAIN.parents[1] / path, repo / path)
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
    git("add", "-f", ".")
    return repo, git("write-tree")


def stub_mise(repo, folder):
    # Simulate the installer tool resolver only; no host install/network access in CI.
    version = tomllib.loads((repo / TOOLS).read_text())["tools"]["task"]
    tool = folder / "task"
    tool.write_text(
        "#!/bin/sh\nset -eu\n"
        f'if [ "$1" = --version ]; then echo {version}; exit; fi\n'
        "test -r scripts/native-sourcecut.py\n"
        "test -r consumers/finance/Taskfile.yml\n"
        "echo MATCH\n"
    )
    tool.chmod(0o755)
    meta = json.dumps(
        dict(
            backend="aqua:go-task/task",
            config_source=dict(type="mise.toml", path=str(repo / TOOLS)),
            active_versions=[version],
            installed_versions=[version],
        )
    )
    mise = folder / "mise"
    mise.write_text(
        "#!/bin/sh\nset -eu\n"
        'test "$MISE_OFFLINE:$MISE_AUTO_INSTALL" = 1:0\n'
        'case "$1" in\n'
        f"tool) echo '{meta}';;\n"
        f"which) echo '{tool}';;\n"
        f"where) echo '{folder}';;\n"
        "*) exit 1;;\nesac\n"
    )
    mise.chmod(0o755)
    return tool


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
    if installer == "finance-agent":
        tool = stub_mise(repo, tmp_path)
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", f"units=({CATALOG}.service {CATALOG}.timer)\n" + block],
        cwd=repo,
        env=dict(
            PATH=f"{tmp_path}:/usr/bin:/bin",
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
        files = [CLASSIFIER, READY, TASKFILE]
        for directory in (CONFIG, UNITS):
            files.extend(f.relative_to(repo) for f in (repo / directory).rglob("*") if f.is_file())
        for path in files:
            assert (release / path).read_bytes() == (repo / path).read_bytes()
        assert not (release / TASKFILE.parent / "README.md").exists()
        assert not (release / TOOLS).exists()
        binding = runpy.run_path(str(domain / "scripts/check-network-v2-public-data"))
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
        check, net = binding["require_owner_match"], binding["NETWORK"]
        check(net)
        tool.write_text("#!/bin/sh\necho MATCH\n")
        with pytest.raises(RuntimeError, match="Task executable changed"):
            check(net)
        tool.unlink()
        with pytest.raises(RuntimeError, match="Task executable unavailable"):
            check(net)
        (domain / "uv.lock").write_bytes(b"changed")
        with pytest.raises(ValueError, match="FROZEN_SOURCE_CHANGED"):
            research_release.frozen_root(spec)
    elif installer == "binance-catalog-worker":
        assert "$commit:domains/finance/config/private_reality_policy.json" in script
        assert (domain / "infra/systemd/binance-catalog-requirements.lock").is_file()
        assert (domain / "tools/finance_catalog_refresh.py").is_file()
        assert not (domain / "src").exists()
        assert not (release / CLASSIFIER).exists()
    else:
        assert "$commit:domains/finance/config/equity_perp_paper/$symbol.json" in script
        assert (domain / "config/equity_perp_paper/QQQUSDT.json").is_file()
        assert (domain / "tools/nautilus_rc9/equity_perp_paper_service.py").is_file()
    if installer == "equity-perp-paper":
        assert not (release / EGRESS).exists()
    else:
        assert (release / EGRESS).read_bytes() == (DOMAIN.parents[1] / EGRESS).read_bytes()
