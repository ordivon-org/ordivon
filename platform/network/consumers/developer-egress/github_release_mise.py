"""Verified official GitHub REST API release acquisition for the pinned mise CI tool."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = "jdx/mise"
VERSION = "2026.9.12"
ASSET_ID = 576717062
ASSET_NAME = "mise-v2026.9.12-linux-x64.tar.zst"
ASSET_SIZE = 31356996
ASSET_SHA256 = "e302176806b007f63eacaa22f10418a651c25a9d98a606d9ea40fe7198af3bf2"
BINARY_SHA256 = "e79ae57945034903aee8aa2ea66b4c7ca9cd4f4edd5a8a78a589cbae6d0f428a"
BUNDLE_ID = 576723325
BUNDLE_NAME = "packslip.sigstore.json"
BUNDLE_SIZE = 40866
BUNDLE_SHA256 = "9b07e65a96e17d1e5eae2b5c4adc17c747c1952adc726baec7f370cf3470c648"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_metadata(row: dict[str, object]) -> None:
    if (
        row.get("id") != ASSET_ID
        or row.get("name") != ASSET_NAME
        or row.get("size") != ASSET_SIZE
        or row.get("digest") != "sha256:" + ASSET_SHA256
        or row.get("state") != "uploaded"
    ):
        raise ValueError("official asset identity/size/digest mismatch")


def mise_dir() -> Path:
    if value := os.environ.get("MISE_DATA_DIR"):
        return Path(value)
    if value := os.environ.get("XDG_DATA_HOME"):
        return Path(value) / "mise"
    return Path.home() / ".local" / "share" / "mise"


def acquire_pinned_asset(path: Path, asset_id: int, size: int, digest: str) -> None:
    endpoint = f"repos/{REPO}/releases/assets/{asset_id}"
    row = json.loads(subprocess.run(
        ["gh", "api", endpoint], check=True, capture_output=True,
        text=True, timeout=35,
    ).stdout)
    if asset_id == ASSET_ID:
        verify_metadata(row)
    elif (
        row.get("id") != asset_id or row.get("name") != path.name
        or row.get("size") != size or row.get("digest") != "sha256:" + digest
        or row.get("state") != "uploaded"
    ):
        raise ValueError("official signature bundle identity/size/digest mismatch")
    for attempt in range(1, 4):
        try:
            with path.open("wb") as out:
                subprocess.run(
                    ["gh", "api", "-H", "Accept: application/octet-stream", endpoint],
                    stdout=out, check=True, timeout=150,
                )
            break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt == 3:
                raise
            time.sleep(attempt)
    if path.stat().st_size != size or file_sha256(path) != digest:
        raise ValueError("official asset mismatch or partial download")


def verify_release_signature(archive: Path, bundle: Path) -> None:
    """Delegate signature and artifact binding to the already required native gh."""
    subprocess.run(
        ["gh", "attestation", "verify", str(archive), "--bundle", str(bundle),
         "--repo", REPO, "--signer-workflow", f"{REPO}/.github/workflows/release.yml",
         "--source-ref", f"refs/tags/v{VERSION}",
         "--cert-oidc-issuer", "https://token.actions.githubusercontent.com",
         "--predicate-type", "https://packslip.dev/release/v1"],
        check=True, timeout=90,
    )


def mise_release_material() -> tuple[tuple[str, int, str], ...]:
    return (
        (ASSET_NAME, ASSET_SIZE, ASSET_SHA256),
        (BUNDLE_NAME, BUNDLE_SIZE, BUNDLE_SHA256),
    )


def restore_release_material(
    cache: Path | None, base: Path, material: tuple[tuple[str, int, str], ...],
) -> bool:
    """Materialize untrusted cache bytes into the private verification directory."""
    if cache is None:
        return False
    if not cache.is_absolute() or cache.is_symlink():
        raise ValueError("invalid release material cache directory")
    if not cache.exists():
        return False
    if not cache.is_dir():
        raise ValueError("invalid release material cache directory")
    members = {entry.name for entry in cache.iterdir()}
    if not members:
        return False
    if members != {name for name, _, _ in material}:
        raise ValueError("incomplete or unexpected release material cache")
    for name, size, digest in material:
        src = cache / name
        if src.is_symlink() or not src.is_file():
            raise ValueError("invalid release material cache member")
        dst = base / name
        shutil.copyfile(src, dst)
        if dst.stat().st_size != size or file_sha256(dst) != digest:
            raise ValueError("release material cache content mismatch")
    return True


def publish_release_material(
    cache: Path, base: Path, material: tuple[tuple[str, int, str], ...],
) -> None:
    """Publish complete upstream material atomically; never cache a receipt."""
    cache.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".release-material-", dir=cache.parent) as tmp:
        staged = Path(tmp) / "pair"
        staged.mkdir()
        for name, _, _ in material:
            shutil.copyfile(base / name, staged / name)
        # A nonempty competing cache cannot be replaced by this rename.
        os.replace(staged, cache)


def provision() -> Path:
    target = mise_dir() / "bin" / "mise"
    cache_value = os.environ.get("ORDIVON_MISE_SIGNED_PAIR_CACHE_DIR")
    cache = Path(cache_value) if cache_value else None
    with tempfile.TemporaryDirectory(prefix="ordivon-ci-mise-") as tmp:
        base = Path(tmp)
        archive = base / ASSET_NAME
        bundle = base / BUNDLE_NAME
        restored = restore_release_material(cache, base, mise_release_material())
        if not restored:
            acquire_pinned_asset(archive, ASSET_ID, ASSET_SIZE, ASSET_SHA256)
            acquire_pinned_asset(bundle, BUNDLE_ID, BUNDLE_SIZE, BUNDLE_SHA256)
        verify_release_signature(archive, bundle)
        print("NETWORK_GH_API_MISE_SIGNED_PAIR_RESTORED" if restored else
              "NETWORK_GH_API_MISE_SIGNED_PAIR_ACQUIRED", VERSION)
        subprocess.run(
            ["tar", "--zstd", "-xf", str(archive), "-C", str(base), "mise/bin/mise"],
            check=True, timeout=45,
        )
        binary = base / "mise/bin/mise"
        if not binary.is_file() or file_sha256(binary) != BINARY_SHA256:
            raise ValueError("extracted mise binary does not match pinned identity")
        if target.is_file() and not target.is_symlink() and file_sha256(target) == BINARY_SHA256:
            if cache is not None and not restored:
                publish_release_material(cache, base, mise_release_material())
            print("NETWORK_GH_API_MISE_SIGNED_REUSED", VERSION)
            return target
        binary.chmod(0o755)
        actual = subprocess.run(
            [str(binary), "version"], check=True, capture_output=True,
            text=True, timeout=15,
            env={**os.environ, "MISE_NO_UPDATE_NOTIFIER": "1"},
        ).stdout.split()[0]
        if actual != VERSION:
            raise ValueError("executable version does not match pin")
        if cache is not None and not restored:
            publish_release_material(cache, base, mise_release_material())
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(f".mise-{os.getpid()}.new")
        try:
            shutil.copyfile(binary, staged)
            staged.chmod(0o755)
            if file_sha256(staged) != BINARY_SHA256:
                raise ValueError("staged binary changed")
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
    print("NETWORK_GH_API_MISE_SIGNED_VERIFIED", VERSION, ASSET_SIZE)
    return target


# Official standalone Python bundle reused by native mise core backend.
PYTHON_REPO = "astral-sh/python-build-standalone"
PYTHON_ASSET_ID = 663549456
PYTHON_ASSET_NAME = (
    "cpython-3.15.1+20261021-x86_64-unknown-linux-gnu-"
    "install_only_stripped.tar.gz"
)
PYTHON_ASSET_SIZE = 38075450
PYTHON_ASSET_SHA256 = "01d901e09ca673c99a6c9bd9ec2cfbd58dbe8813d07514c36cb73cfd20b18bd8"
PYTHON_EXECUTABLE_SHA256 = "00e3569b62ae453b0e9000b9a0957f210a2d1de0fad7c439cabd61360ea87228"


def provision_python() -> Path:
    """Place the exact verified upstream distribution in mise's own install prefix."""
    target = mise_dir() / "installs" / "python" / "3.15.1"
    interpreter = target / "bin" / "python3.15"
    if interpreter.is_file():
        if (
            file_sha256(interpreter) != PYTHON_EXECUTABLE_SHA256
            or not (target / "bin" / "python").is_symlink()
            or (target / "bin" / "python").resolve() != interpreter
        ):
            raise ValueError("cached Python executable does not match pinned upstream")
        version = subprocess.run(
            [str(interpreter), "--version"], capture_output=True, check=True,
            text=True, timeout=12,
        ).stdout.strip()
        if version == "Python 3.15.1":
            print("NETWORK_GH_API_PYTHON_REUSED", version)
            return target
        raise ValueError("existing mise python version mismatches pinned release")

    cache_value = os.environ.get("ORDIVON_PYTHON_ARCHIVE_CACHE_DIR")
    cache = Path(cache_value) if cache_value else None
    material = ((PYTHON_ASSET_NAME, PYTHON_ASSET_SIZE, PYTHON_ASSET_SHA256),)
    with tempfile.TemporaryDirectory(prefix="ordivon-ci-python-") as tmp:
        root = Path(tmp)
        archive = root / PYTHON_ASSET_NAME
        restored = restore_release_material(cache, root, material)
        if not restored:
            response = subprocess.run(
                ["gh", "api", f"repos/{PYTHON_REPO}/releases/assets/{PYTHON_ASSET_ID}"],
                check=True, capture_output=True, text=True, timeout=35,
            )
            row = json.loads(response.stdout)
            if (
                row.get("id") != PYTHON_ASSET_ID
                or row.get("name") != PYTHON_ASSET_NAME
                or row.get("size") != PYTHON_ASSET_SIZE
                or row.get("digest") != "sha256:" + PYTHON_ASSET_SHA256
                or row.get("state") != "uploaded"
            ):
                raise ValueError("official Python release metadata disagrees with pin")
            for attempt in range(1, 4):
                try:
                    with archive.open("wb") as out:
                        subprocess.run(
                            ["gh", "api", "-H", "Accept: application/octet-stream",
                             f"repos/{PYTHON_REPO}/releases/assets/{PYTHON_ASSET_ID}"],
                            stdout=out, check=True, timeout=150,
                        )
                    break
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    if attempt == 3:
                        raise
                    time.sleep(attempt)
            if (
                archive.stat().st_size != PYTHON_ASSET_SIZE
                or file_sha256(archive) != PYTHON_ASSET_SHA256
            ):
                raise ValueError("official Python release asset partial or digest mismatched")
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.parent / f".python-3.15.1-{os.getpid()}.new"
        staging.mkdir(parents=True, exist_ok=False)
        try:
            subprocess.run(
                ["tar", "-xzf", str(archive), "--strip-components=1",
                 "--no-same-owner", "-C", str(staging)],
                check=True, timeout=90,
            )
            staged_interpreter = staging / "bin" / "python3.15"
            if (
                not staged_interpreter.is_file()
                or file_sha256(staged_interpreter) != PYTHON_EXECUTABLE_SHA256
            ):
                raise ValueError("Python executable fails pinned upstream digest")
            version = subprocess.run(
                [str(staged_interpreter), "--version"], capture_output=True,
                text=True, check=True, timeout=12,
            ).stdout.strip()
            if version != "Python 3.15.1":
                raise ValueError("Python interpreter does not satisfy mise pin")
            if target.exists():
                raise ValueError("concurrent mise Python materialization detected")
            if cache is not None and not restored:
                publish_release_material(cache, root, material)
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    print("NETWORK_GH_API_PYTHON_VERIFIED", "3.15.1", PYTHON_ASSET_SIZE)
    return target


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--python"]:
            provision_python()
        elif len(sys.argv) == 1:
            provision()
        else:
            raise ValueError("usage: github_release_mise.py [--python]")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print("NETWORK_GH_API_MISE_NOT_VERIFIED", type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from error
