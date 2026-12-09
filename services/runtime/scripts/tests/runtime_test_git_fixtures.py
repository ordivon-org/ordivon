from __future__ import annotations

import subprocess
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]


def initialize_git_repository(path: Path, *, remote: bool) -> str:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    # Disposable Git fixtures must not spawn asynchronous auto-gc/maintenance:
    # it can keep writing remote.git while TemporaryDirectory is removing it.
    for key, value in (("maintenance.auto", "false"), ("gc.auto", "0")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    (path / "README.md").write_text("baseline\n", encoding="utf-8")
    (path / ".gitignore").write_text("target/\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "baseline"], check=True)
    subprocess.run(["git", "-C", str(path), "branch", "-M", "main"], check=True)
    if remote:
        remote_path = path.parent / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(remote_path)], check=True)
        for key, value in (("maintenance.auto", "false"), ("gc.auto", "0")):
            subprocess.run(["git", "-C", str(remote_path), "config", key, value], check=True)
        subprocess.run(
            ["git", "-C", str(path), "remote", "add", "origin", str(remote_path)],
            check=True,
        )
        subprocess.run(["git", "-C", str(path), "push", "-qu", "origin", "main"], check=True)
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()


def write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
