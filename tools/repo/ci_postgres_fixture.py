"""Start only the selected, disposable PostgreSQL fixture on GitHub Hosted."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys


VERSION = "18.7"
VERSION_NUM = "180007"
BIN = Path("/usr/lib/postgresql/18/bin")
RUNTIME_SOCKET = Path("/var/tmp/ordivon-runtime-ci-pg")
RUNTIME_DATABASES = ("ordivon_reclaim_test", "ordivon_buildcache_test")


def native(argv, *, credentials=None, timeout=50):
    env = {"PATH": os.defpath, "LC_ALL": "C"} | (credentials or {})
    return subprocess.run(
        [str(arg) for arg in argv], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=timeout, check=True,
    ).stdout.strip()


def preinstalled_bin():
    release = platform.freedesktop_os_release()
    if (
        (release.get("ID"), release.get("VERSION_ID"), release.get("VERSION_CODENAME"))
        != ("ubuntu", "26.04", "resolute") or platform.machine() != "x86_64"
    ):
        raise ValueError("CI_PG_HOSTED_IMAGE_NOT_QUALIFIED")
    for package in ("postgresql-18", "postgresql-client-18"):
        installed, arch, version = native((
            "/usr/bin/dpkg-query", "-W", "-f=${Status}\t${Architecture}\t${Version}", package,
        )).split("\t")
        if installed != "install ok installed" or arch != "amd64" or not re.fullmatch(
            re.escape(VERSION) + r"(?:[-+~].+)?", version,
        ):
            raise ValueError(f"CI_PG_INSTALLED_PACKAGE_NOT_QUALIFIED: {package}")
    for name, package in (
        ("postgres", "postgresql-18"), ("initdb", "postgresql-18"),
        ("pg_ctl", "postgresql-18"), ("psql", "postgresql-client-18"),
    ):
        path = BIN / name
        metadata = path.lstat()
        owners = native(("/usr/bin/dpkg-query", "-S", path))
        if (
            not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
            or metadata.st_mode & 0o022 or path.resolve(strict=True) != path
            or owners != f"{package}: {path}"
            or not re.fullmatch(
                rf"{name} \(PostgreSQL\) {re.escape(VERSION)}(?: .*)?",
                native((path, "--version")),
            )
        ):
            raise ValueError(f"CI_PG_BINARY_IDENTITY_MISMATCH: {name}")
    return BIN


def private_identity(path):
    metadata = path.lstat()
    if (
        path.resolve(strict=True) != path or not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700
    ):
        raise ValueError("CI_PG_NOT_OWNED_PRIVATE_DIRECTORY")
    return [metadata.st_dev, metadata.st_ino]


def fixture_identity(root, socket_dir):
    return {"root": private_identity(root),
            "socket": private_identity(socket_dir) if socket_dir is not None else None}


def query(bin_dir, host, port, database, sql, *, credentials=None):
    return native((
        bin_dir / "psql", "-X", "-w", "-v", "ON_ERROR_STOP=1",
        "-h", host, "-p", port, "-U", "postgres", "-d", database, "-Atc", sql,
    ), credentials=credentials)


def stop_fixture(bin_dir, root, socket_dir):
    if not os.path.lexists(root):
        return  # Never inspect or claim a fixed socket without our lease.
    private_identity(root)
    marker = root / "fixture.json"
    meta = marker.lstat()
    if (
        not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
        or meta.st_mode & 0o077 or json.loads(marker.read_text()) != fixture_identity(root, socket_dir)
    ):
        raise ValueError("CI_PG_FIXTURE_LEASE_MISMATCH")
    data = root / "data"
    pidfile = data / "postmaster.pid"
    if os.path.lexists(pidfile):
        if pidfile.is_symlink() or not pidfile.is_file():
            raise ValueError("CI_PG_POSTMASTER_PIDFILE_INVALID")
        lines = pidfile.read_text().splitlines()
        if len(lines) < 2 or not re.fullmatch(r"[1-9][0-9]*", lines[0]) or lines[1] != str(data):
            raise ValueError("CI_PG_POSTMASTER_PIDFILE_INVALID")
        process = Path("/proc") / lines[0]
        if process.exists():
            if (
                process.stat().st_uid != os.geteuid()
                or (process / "cwd").resolve(strict=True) != data
                or (process / "exe").resolve(strict=True) != (bin_dir / "postgres").resolve(strict=True)
            ):
                raise ValueError("CI_PG_POSTMASTER_NOT_OWNED")
            native((bin_dir / "pg_ctl", "-D", data, "-m", "fast", "-w", "-t", "25", "stop"))
    if socket_dir is not None:
        shutil.rmtree(socket_dir)
    shutil.rmtree(root)
    print("CI_PG_FIXTURE_STOPPED_AND_REMOVED")


def claim_fixture(root, socket_dir):
    root.mkdir(mode=0o700)
    root_id = private_identity(root)
    socket_id = None
    pending = root / ".fixture.json.pending"
    try:
        if socket_dir is not None:
            socket_dir.mkdir(mode=0o700)
            socket_id = private_identity(socket_dir)
        with pending.open("x", encoding="utf-8") as stream:
            json.dump({"root": root_id, "socket": socket_id}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(root / "fixture.json")
    except BaseException:
        # No postmaster has been attempted yet. Do not infer ownership from
        # path names when an exclusive creation or identity proof failed.
        if socket_id is not None and private_identity(socket_dir) == socket_id:
            socket_dir.rmdir()
        if private_identity(root) == root_id:
            pending.unlink(missing_ok=True)
            root.rmdir()
        raise


def initdb(bin_dir, data, socket_dir=None, password_file=None):
    is_runtime = socket_dir is not None
    auth = ("--auth-local=trust", "--auth-host=reject") if is_runtime else (
        "--auth-local=scram-sha-256", "--auth-host=scram-sha-256", f"--pwfile={password_file}",
    )
    native((
        bin_dir / "initdb", "-D", data, "-U", "postgres", "--no-locale",
        "--encoding=UTF8", "--no-instructions", *auth,
    ), timeout=75)


def launch_postgres(bin_dir, root, data, *, listen, port, socket_dir=None):
    with (data / "postgresql.conf").open("a", encoding="utf-8") as cfg:
        cfg.write(
            f"\nlisten_addresses = '{listen}'\nport = {port}\n"
            f"unix_socket_directories = '{socket_dir or ''}'\nunix_socket_permissions = 0700\n"
        )
    native((bin_dir / "pg_ctl", "-D", data, "-l", root / "postgres.log", "-w", "-t", "30", "start"))


def start_runtime(bin_dir, root, socket_dir):
    if os.geteuid() == 0 or not re.fullmatch(r"/[-A-Za-z0-9._/]+", str(socket_dir)):
        raise ValueError("CI_PG_START_REQUIRES_UNPRIVILEGED_OWNER_AND_SAFE_PATH")
    # Local trust is restricted by the job-private 0700 directory and
    # file socket; the existing suite opens multiple database roles.
    claim_fixture(root, socket_dir)
    data = root / "data"
    try:
        initdb(bin_dir, data, socket_dir=socket_dir)
        launch_postgres(bin_dir, root, data, listen="", port=5432, socket_dir=socket_dir)
        endpoint = (socket_dir / ".s.PGSQL.5432").lstat()
        if (
            not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != os.geteuid()
            or stat.S_IMODE(endpoint.st_mode) != 0o700
        ):
            raise ValueError("CI_PG_SOCKET_NOT_OWNED")
        standing = query(bin_dir, socket_dir, "5432", "postgres", """
            SELECT current_setting('server_version_num'), inet_server_addr() IS NULL,
                   current_setting('listen_addresses')='', current_user, current_database(),
                   (SELECT rolsuper FROM pg_roles WHERE rolname=current_user), current_setting('data_directory')
        """)
        if standing != f"{VERSION_NUM}|t|t|postgres|postgres|t|{data}":
            raise ValueError("CI_PG_RUNTIME_SQL_IDENTITY_MISMATCH")
        for database in RUNTIME_DATABASES:
            query(bin_dir, socket_dir, "5432", "postgres", f"CREATE DATABASE {database}")
        print(f"CI_PG_RUNTIME_READY version={VERSION_NUM} private_unix=true databases=3")
    except Exception:
        stop_fixture(bin_dir, root, socket_dir)
        raise


def start_paper(bin_dir, root, password):
    if os.geteuid() == 0 or not re.fullmatch(r"[1-9][0-9]*", password):
        raise ValueError("CI_PG_PAPER_REQUIRES_UNPRIVILEGED_OWNER_AND_JOB_ID")
    claim_fixture(root, None)
    data = root / "data"
    credentials = {"PGPASSWORD": password}
    try:
        scratch = root / "bootstrap-password"
        try:
            with scratch.open("x", encoding="utf-8") as stream:
                stream.write(password + "\n")
            initdb(bin_dir, data, password_file=scratch)
        finally:
            scratch.unlink(missing_ok=True)
        # Preserve the existing loopback DSN. A lost port race fails, it does
        # not connect to another process: identity includes physical data_dir.
        with socket.socket(socket.AF_INET) as selected:
            selected.bind(("127.0.0.1", 0))
            port = selected.getsockname()[1]
        launch_postgres(bin_dir, root, data, listen="127.0.0.1", port=port)
        standing = query(bin_dir, "127.0.0.1", port, "postgres", """
            SELECT current_setting('server_version_num'), inet_server_addr(),
                   current_setting('listen_addresses'), current_setting('unix_socket_directories'),
                   current_user, current_setting('data_directory')
        """, credentials=credentials)
        if standing != f"{VERSION_NUM}|127.0.0.1|127.0.0.1||postgres|{data}":
            raise ValueError("CI_PG_PAPER_SQL_IDENTITY_MISMATCH")
        query(bin_dir, "127.0.0.1", port, "postgres", "CREATE DATABASE ordivon_paper",
              credentials=credentials)
        print(f"CI_PG_PAPER_READY version={VERSION_NUM} loopback=true")
        return port
    except Exception:
        stop_fixture(bin_dir, root, None)
        raise


def main():
    if (
        len(sys.argv) != 3 or sys.argv[1] not in ("start", "stop")
        or sys.argv[2] not in ("runtime", "paper")
        or os.geteuid() == 0 or os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise ValueError("CI_PG_REQUIRES_HOSTED_UNPRIVILEGED_OWNER")
    os.umask(0o077)
    temp = Path(os.environ["RUNNER_TEMP"])
    if not temp.is_absolute() or temp.resolve(strict=True) != temp or temp.stat().st_uid != os.geteuid():
        raise ValueError("CI_PG_RUNNER_TEMP_NOT_OWNED")
    operation, mode = sys.argv[1:]
    root = temp / f"ordivon-ci-pg-{mode}"
    socket_dir = RUNTIME_SOCKET if mode == "runtime" else None
    if operation == "stop":
        if os.path.lexists(root):
            stop_fixture(preinstalled_bin(), root, socket_dir)
    elif mode == "runtime":
        start_runtime(preinstalled_bin(), root, socket_dir)
    else:
        output = Path(os.environ["GITHUB_OUTPUT"])
        port = start_paper(preinstalled_bin(), root, os.environ["PAPER_PG_PASSWORD"])
        with output.open("a", encoding="utf-8") as stream:
            stream.write(f"port={port}\n")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        print(exc.stderr, file=sys.stderr, end="")
        print(f"CI_PG_NATIVE_COMMAND_FAILED: {Path(exc.cmd[0]).name} exit={exc.returncode}", file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"CI_PG_FIXTURE_FAILURE: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
