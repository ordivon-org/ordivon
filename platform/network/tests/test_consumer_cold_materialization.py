"""Exercise both Go Task file consumers on a fresh root, without contacting systemd or a provider."""
import os
from pathlib import Path
import stat
import subprocess

import pytest

NETWORK = Path(__file__).resolve().parents[1]


def materialize(name, root):
    env = dict(os.environ)
    env.pop("DESTDIR", None)
    if root is not None:
        env["DESTDIR"] = str(root)
    return subprocess.run(
        ["task", "--silent", f"consumer:{name}:materialize"], cwd=NETWORK,
        env=env, text=True, capture_output=True, timeout=30, check=False,
    )


@pytest.mark.parametrize("name", ["discord", "model-provider"])
def test_cold_materialization_matches_every_input_of_installed_consumer(tmp_path, name):
    source = NETWORK / "consumers" / name
    expected = {
        Path("etc/network-v2") / name / config.name: (config, 0o644)
        for config in (source / "config").glob("*.json")
    }
    expected.update({
        Path("etc/systemd/system") / unit.name: (unit, 0o644)
        for unit in (source / "systemd").iterdir()
    })
    ready = Path("usr/local/libexec/network-v2") / f"{name}-ready"
    expected[ready] = source / "ready.sh", 0o755
    assert len(expected) == 5
    result = materialize(name, tmp_path)
    assert result.returncode == 0, result.stderr
    assert {p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file()} == set(expected)
    for dest, (src, mode) in expected.items():
        assert (tmp_path / dest).read_bytes() == src.read_bytes()
        assert stat.S_IMODE((tmp_path / dest).stat().st_mode) == mode
    stamps = [(tmp_path / file).stat().st_mtime_ns for file in expected]
    assert materialize(name, tmp_path).returncode == 0
    assert stamps == [(tmp_path / file).stat().st_mtime_ns for file in expected]
    # An interrupted projection resumes without disturbing already-correct data.
    (tmp_path / ready).unlink()
    assert materialize(name, tmp_path).returncode == 0
    assert (tmp_path / ready).read_bytes() == (source / "ready.sh").read_bytes()
    assert stat.S_IMODE((tmp_path / ready).stat().st_mode) == 0o755


@pytest.mark.parametrize("root", [None, "relative", "/"])
def test_packaging_target_never_defaults_to_the_running_system(root):
    result = materialize("discord", root)
    assert result.returncode != 0
    assert "DESTDIR" in result.stderr
