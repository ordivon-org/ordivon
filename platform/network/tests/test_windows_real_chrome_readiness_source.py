from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_windows_projected_owner_verify_binds_readiness_helper_bytes():
    taskfile = (ROOT / "Taskfile.yml").read_text()

    assert (
        "cmp -s consumers/windows-real-chrome/ready.sh "
        "/usr/local/libexec/network-v2/windows-real-chrome-ready"
    ) in taskfile
