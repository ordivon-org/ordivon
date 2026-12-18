#!/usr/bin/env python3
"""Native PG verification with one test-set acceptance check for all three lanes.

Default and focused stage: disposable /var/tmp cluster, no operator DSN
or TCP listener. Explicit physical lanes require their own test DSN and
never start a cluster.
"""

from __future__ import annotations

import os
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from enum import Enum
from pathlib import Path

if __package__:
    from . import verify_formal_trace as native
else:
    import verify_formal_trace as native

ROOT = Path(__file__).resolve().parents[1]
# One native Cargo build profile for every PG lane. Selection uses native inventory.
CARGO_ARGS = (
    "test",
    "--locked",
    "--lib",
    "-p",
    "ordivon-runtime-core",
    "--no-default-features",
    "--features",
    "postgres-registry-admission",
)
# Independent Windows PG witness consumer; same disposable PG18 fixture, not
# a Windows production Writer or a second persistent test authority.
WINDOWS_PG_WITNESS_CASE = "windows_pg_bundle_consumer_reads_real_admission_without_claiming_process"
STAGE_CASE = "historical_pg_stage_is_not_an_admission_authority"
QUINT_CASE = "pg18_quint_connect_native_refinement"

# Distinct native capability lanes, not an allowlist of PG test names.
# Every other ignored test in the compiled PG-only Core is part of the
# disposable PG portfolio, even when its module or business name changes.
SYSTEMD_ONLY_CASE = "native_systemctl_missing_unit_is_explicit_negative_evidence"
ROOT_RUNNER_CASE = "pg_native_runner_cancel_wins_after_step_preparation_before_spawn"
CACHE_CASE = "runtime_owned_pin_prevents_close_and_rejects_postclose_birth"
SEPARATE_LANES = frozenset({WINDOWS_PG_WITNESS_CASE, SYSTEMD_ONLY_CASE})


# The CLI's Rust backend otherwise does a second, anonymous download at
# execution time. Only the two Quint lanes provision this verified asset.
QUINT_CLI_SHA256 = "97168714b661bda7383383f1104e1482d2fc5bda245ac8f49d292c17464c0b39"
QUINT_EVALUATOR_SHA256 = "e9ddf0b63e9275b8684fb5b3a12f1f3e960851610260853ece9ffdea6c0857c0"


@contextmanager
def quint_environment(env: dict[str, str]):
    cli = shutil.which("quint", path=env.get("PATH"))
    evaluator = shutil.which("quint_evaluator", path=env.get("PATH"))
    if not cli or native.sha256(Path(cli)) != QUINT_CLI_SHA256:
        raise RuntimeError("QUINT_CLI_UNQUALIFIED")
    if not evaluator:
        raise RuntimeError("QUINT_EVALUATOR_UNAVAILABLE")
    with tempfile.TemporaryDirectory(prefix="ordivon-quint-") as home:
        binary = Path(home) / "rust-evaluator-v0.8.0/quint_evaluator"
        binary.parent.mkdir()
        shutil.copyfile(evaluator, binary)
        if native.sha256(binary) != QUINT_EVALUATOR_SHA256:
            raise RuntimeError("QUINT_EVALUATOR_UNQUALIFIED")
        binary.chmod(0o555)
        print(f"QUINT_RUST_EVALUATOR=v0.8.0 sha256:{QUINT_EVALUATOR_SHA256}", flush=True)
        yield {**env, "QUINT_HOME": home}


def quint_failure_class(output: str) -> str:
    if "QUINT_NATIVE_PG_STEP" in output:
        return "REFINEMENT"
    if "Quint returned non-zero code." in output or "Failed to execute Quint command" in output:
        return "EVALUATOR"
    return "UNCLASSIFIED"


def failure_diagnostics(stdout: str) -> list[str]:
    """Bounded failure observation, never a successful execution receipt."""
    result = []
    for line in stdout.splitlines():
        if "panicked at " in line and len(line) <= 500:
            result.append("PG_FAILURE_LOCATION: " + line)
        elif re.fullmatch(
            r"PG_CACHE_RETIRE_AFTER_DROP_FAILURE: "
            r"(REGISTRY_UNAVAILABLE|REGISTRY_BUSY|WORKSPACE_BUSY|IO_ERROR|OTHER|"
            r"CACHE_OS_OBSERVATION_PERMISSION_DENIED|CACHE_OS_OBSERVATION_IO)",
            line,
        ):
            result.append(line)
    return result


def fixture_environment(original: dict[str, str], socket_dir: Path, port: int) -> dict[str, str]:
    """Override even an inherited production DSN; never propagate stage authority."""
    result = dict(original)
    result["ORDIVON_PG_TEST_DSN"] = f"host={socket_dir} port={port} user=postgres dbname=postgres"
    result.pop("ORDIVON_PG_STAGE_TEST_DSN", None)
    return cargo_environment(result)


def cargo_environment(original: dict[str, str]) -> dict[str, str]:
    result = dict(original)
    # Runtime passes an FD-backed Cargo cache to the native tool invocation.
    # Python's subprocess closes unrelated FDs; resolve only this compiler
    # cache to the *same* actual directory before spawning a child Cargo.
    cargo_dir = result.get("CARGO_TARGET_DIR", "")
    if cargo_dir.startswith("/proc/self/fd/"):
        actual = Path(cargo_dir).resolve(strict=True)
        if not actual.is_dir():
            raise RuntimeError("FD-backed Cargo target is not an existing directory")
        result["CARGO_TARGET_DIR"] = str(actual)
    return result


def listed_pg18_tests(output: str) -> frozenset[str]:
    """Partition the compiled ignored inventory, not a test-name prefix.

    PG-only Core has explicit historical-stage, Windows database witness,
    and systemd-only lanes. New ordinary ignored tests cannot silently
    escape by changing their names. Duplicate separate lanes fail closed.
    """
    cases = native.listed_native_tests(output)
    excluded = [case for case in cases if case.rsplit("::", 1)[-1] in SEPARATE_LANES]
    if len(excluded) != len({case.rsplit("::", 1)[-1] for case in excluded}):
        raise ValueError("physical PG18 separate lane identity is ambiguous")
    expected = frozenset(cases) - set(excluded)
    if not expected:
        raise ValueError("physical PG18 native inventory contains no PG portfolio tests")
    return expected


def listed_single_case(output: str, identity: str) -> frozenset[str]:
    cases = frozenset(case for case in native.listed_native_tests(output) if case.rsplit("::", 1)[-1] == identity)
    if len(cases) != 1:
        raise ValueError("physical native Cargo inventory must contain exactly the named witness")
    return cases


def required_pg_physical_witnesses(inventory: frozenset[str]) -> frozenset[str]:
    """Bind the physical lane to the same named formal conditional obligations.

    The general inventory remains dynamic; removing one required witness
    must not look green merely because the remaining selected tests pass.
    """
    trace = json.loads(native.TRACE.read_text(encoding="utf-8"))
    errors = native.validate_pg_witnesses(trace)
    if errors:
        raise ValueError("PG formal physical obligations unqualified: " + "; ".join(errors))
    return frozenset(
        native._native_witness_name(row, inventory)
        for row in native.native_profile_trace(trace, "pg")["conditionalAcceptanceTests"]
    )


def compile_pg_test_binary(cargo: str, env: dict[str, str], *, quint: bool = False) -> tuple[Path, str]:
    """Build once using Cargo's original artifact identity; no test DSN at build time."""
    build_env = dict(env)
    build_env.pop("ORDIVON_PG_TEST_DSN", None)
    build_env.pop("ORDIVON_PG_STAGE_TEST_DSN", None)
    args = (*CARGO_ARGS[:-1], "quint-model-trace") if quint else CARGO_ARGS
    built = subprocess.run(
        [cargo, *args, "--no-run", "--message-format=json"], cwd=ROOT,
        env=build_env, capture_output=True, text=True, timeout=400,
    )
    if built.returncode:
        raise RuntimeError(f"native Cargo compilation failed (exit={built.returncode})")
    artifact = native._native_cargo_test_artifact(built.stdout, "pg")
    expected_source = ROOT / "crates/ordivon-runtime-core/src/lib.rs"
    if Path(artifact["target"]["src_path"]).resolve() != expected_source.resolve():
        raise ValueError("Cargo emitted an unexpected PG artifact source module")
    binary = Path(artifact["executable"])
    target = Path(env.get("CARGO_TARGET_DIR", str(ROOT / "target")))
    if not target.is_absolute():
        target = ROOT / target
    if (
        not binary.is_absolute() or not binary.is_file() or binary.is_symlink()
        or not binary.resolve().is_relative_to(target.resolve())
    ):
        raise ValueError("Cargo emitted PG artifact outside qualified build target")
    return binary, native.sha256(binary)


class SystemdPartition(Enum):
    DIRECT = ()
    DISPOSABLE = (("root", ROOT_RUNNER_CASE),)
    HOSTED = (("root", ROOT_RUNNER_CASE), ("cache", CACHE_CASE))


def run_systemd_witness(
    binary: Path, case: str, env: dict[str, str], *, partition: SystemdPartition,
) -> subprocess.CompletedProcess[str]:
    """Keep the privileged Runner and the unprivileged private PID fixture distinct."""
    witness = case.rsplit("::", 1)[-1]
    if not any(witness == name for _, name in partition.value):
        raise ValueError("unexpected native systemd witness for partition")
    properties = []
    if witness == CACHE_CASE:
        # The fixture creates all consumers inside this PID namespace. A
        # complete negative must not depend on reading other hosted services.
        uid, gid = os.geteuid(), os.getegid()
        dsn = env.get("ORDIVON_PG_TEST_DSN")
        if (not uid or not gid or dsn !=
                "dbname=postgres user=postgres host=/var/tmp/ordivon-runtime-ci-pg port=5432 connect_timeout=10"):
            raise ValueError("cache fixture requires ordinary hosted identity and disposable PG socket")
        properties = [f"--property=User={uid}", f"--property=Group={gid}", "--property=PrivatePIDs=yes",
                      f"--setenv=ORDIVON_TEST_PRIVATE_PID_UID={uid}", f"--setenv=ORDIVON_PG_TEST_DSN={dsn}"]
    systemd = shutil.which("systemd-run")
    if not systemd:
        raise RuntimeError("native systemd carrier unavailable")
    if __package__:
        from .verify_formal_trace import sha256
    else:
        from verify_formal_trace import sha256
    with tempfile.TemporaryDirectory(prefix="ordivon-native-runner-", dir="/var/tmp") as raw:
        root = Path(raw)
        # The ordinary hosted user owns the immutable presentation, while
        # the manager gives each witness a separate private scratch directory.
        root.chmod(0o755)
        staged = root / "libtest"
        runtime_name = root.name
        scratch = Path("/run") / runtime_name
        shutil.copyfile(binary, staged)
        staged.chmod(0o555)
        if sha256(staged) != sha256(binary):
            raise ValueError("native systemd witness artifact differs from Cargo bytes")
        # Authorization is provided by the existing system manager, not by
        # this adapter. Failure is not a skipped witness or an alternate path.
        manager = [systemd]
        if (partition is SystemdPartition.HOSTED and os.geteuid() != 0
                and os.environ.get("GITHUB_ACTIONS") == "true"
                and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"):
            native_admin = shutil.which("sudo")
            if not native_admin:
                raise RuntimeError("hosted native system manager authorization unavailable")
            manager = [native_admin, "-n", "--", systemd]
        result = subprocess.run(
            [*manager, "--no-ask-password", "--wait", "--pipe", "--collect", "--quiet",
             "--property=Type=exec", "--property=PrivateNetwork=yes",
             "--property=ProtectSystem=strict", "--property=ProtectHome=yes",
             "--property=NoNewPrivileges=yes", "--property=CapabilityBoundingSet=",
             f"--property=RuntimeDirectory={runtime_name}", "--property=RuntimeDirectoryMode=0700",
             *properties, f"--setenv=HOME={scratch}", f"--setenv=TMPDIR={scratch}", "--property=WorkingDirectory=/tmp", "--",
             str(staged), case, "--exact", "--ignored", "--test-threads=1"],
            capture_output=True, text=True, timeout=90,
        )
        if sha256(staged) != sha256(binary):
            raise ValueError("native systemd witness artifact changed")
        if result.returncode:
            print("PG_SYSTEMD_CARRIER_FAILURE:", witness, result.stderr[-1200:], file=sys.stderr)
        return result


def verify_native_selection(
    compiled: tuple[Path, str], env: dict[str, str],
    *, identity: str | None = None, partition: SystemdPartition = SystemdPartition.DIRECT,
) -> int:
    """List and execute one Cargo-selected libtest artifact without rebuilding."""
    binary, digest = compiled
    # Keep upstream libtest capture enabled: test-body diagnostics are
    # not execution receipts. Ignore inherited opt-out as well as explicit flags.
    test_env = dict(env)
    test_env.pop("RUST_TEST_NOCAPTURE", None)

    def unchanged() -> None:
        if binary.is_symlink() or native.sha256(binary) != digest:
            raise ValueError("PG native artifact changed after compilation")

    def run(*libtest_args: str) -> subprocess.CompletedProcess[str]:
        unchanged()
        quint = identity == QUINT_CASE and "--list" not in libtest_args
        with (quint_environment(test_env) if quint else nullcontext(test_env)) as runtime_env:
            result = subprocess.run(
                [str(binary), *libtest_args],
                cwd=ROOT / "crates/ordivon-runtime-core", env=runtime_env,
                capture_output=True, text=True, timeout=400,
            )
        unchanged()
        return result

    # Discover all ignored cases of this exact binary before partitioning.
    # Focused cases run only their exact selected test.
    listed = run("--ignored", "--list")
    if listed.returncode:
        raise RuntimeError(f"native libtest inventory failed (exit={listed.returncode})")
    expected = (
        listed_pg18_tests(listed.stdout) if identity is None
        else listed_single_case(listed.stdout, identity)
    )
    required = required_pg_physical_witnesses(expected) if identity is None else frozenset()
    def accept(result: subprocess.CompletedProcess[str], cases: frozenset[str]) -> int:
        # Diagnostics are not receipts: count native libtest stdout only.
        for line in result.stdout.splitlines():
            if line.startswith("test ") or line.startswith("test result:"):
                print(line[:230])
        if result.returncode:
            if identity == QUINT_CASE:
                category = quint_failure_class(result.stdout + "\n" + result.stderr)
                print(f"QUINT_NATIVE_PG_FAILURE={category}", file=sys.stderr)
            for line in failure_diagnostics(result.stdout):
                print(line, file=sys.stderr)
            raise RuntimeError(f"native PostgreSQL test failed (exit={result.returncode})")
        return native.exact_test_count(result.stdout, cases)

    if partition is not SystemdPartition.DIRECT:
        if identity is not None:
            raise ValueError("native systemd partition belongs to the full inventory")
        # The Runner requires a real manager invocation even in a local shell.
        # Only the hosted cache test needs a private PID namespace and CI DSN.
        managed = {
            lane: frozenset(case for case in expected if case.rsplit("::", 1)[-1] == name)
            for lane, name in partition.value
        }
        ordinary = expected.difference(*managed.values())
        if not ordinary or any(len(cases) != 1 for cases in managed.values()):
            raise ValueError("missing or ambiguous native systemd witness")
        # A completed test failure must not hide another carrier's verdict.
        # Artifact drift or an execution exception still stops qualification.
        failures = []

        def observe(lane: str, result: subprocess.CompletedProcess[str], cases: frozenset[str]) -> int:
            try:
                return accept(result, cases)
            except (RuntimeError, ValueError) as exc:
                failures.append(f"{lane}: {exc}")
                return 0

        count = observe("ordinary", run(*sorted(ordinary), "--exact", "--ignored", "--test-threads=1"), ordinary)
        for lane, cases in managed.items():
            unchanged()
            result = run_systemd_witness(binary, next(iter(cases)), test_env, partition=partition)
            unchanged()
            count += observe(lane, result, cases)
        if failures:
            raise RuntimeError("; ".join(failures))
    else:
        count = accept(run(*sorted(expected), "--exact", "--ignored", "--test-threads=1"), expected)
    print(f"PG_LIBTEST_ARTIFACT_SHA256={digest}")
    if required:
        print(f"PG_FORMAL_CONDITIONAL_WITNESSES_PASS={len(required)}/{len(required)}")
    return count


def explicit_lane(lane: str) -> int:
    quint = lane == "--quint-physical"
    if not os.environ.get("ORDIVON_PG_TEST_DSN", "").strip():
        print("ORDIVON_PG_TEST_DSN is required for PostgreSQL qualification", file=sys.stderr)
        return 2
    cargo = shutil.which("cargo")
    if cargo is None:
        raise RuntimeError("cargo must be installed")
    env = cargo_environment(os.environ)
    env.pop("ORDIVON_PG_STAGE_TEST_DSN", None)
    if quint and not shutil.which("quint", path=env.get("PATH")):
        raise RuntimeError("Quint must be provided by the existing pinned formal toolchain")
    # The full native inventory includes the original Harness source consumer.
    # Reuse the same locked fixture as the existing disposable lane.
    context = (nullcontext(None) if quint else
               tempfile.TemporaryDirectory(prefix="ordivon-pg18-harness-", dir="/var/tmp"))
    with context as private:
        if private is not None:
            env = prepare_harness_python(env, Path(private))
        count = verify_native_selection(
            compile_pg_test_binary(cargo, env, quint=quint),
            env,
            identity=QUINT_CASE if quint else None,
            partition=SystemdPartition.HOSTED if lane == "--physical-hosted" else SystemdPartition.DIRECT,
        )
    label = "QUINT_PHYSICAL" if quint else "PHYSICAL"
    print(f"{label}_PG18_PASS={count}/{count}")
    return 0


def run_checked(command: list[str], *, timeout: int = 90) -> None:
    process = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if process.returncode != 0:
        raise RuntimeError(
            f"disposable PostgreSQL fixture command failed ({command[0]},"
            f" exit={process.returncode}): {process.stderr[-1500:]}"
        )


def prepare_harness_python(original: dict[str, str], private_root: Path) -> dict[str, str]:
    """Resolve the real Harness source fixture without using a global Python site."""
    env = dict(original)
    harness = ROOT.parent / "harness"
    python = env.get("HARNESS_PG_PYTHON", "").strip()
    if not python:
        uv = shutil.which("uv", path=env.get("PATH"))
        if uv is None:
            raise RuntimeError("Harness fixture requires uv or explicit HARNESS_PG_PYTHON")
        project_env = private_root / "venv"
        sync_env = {**env, "UV_PROJECT_ENVIRONMENT": str(project_env)}
        result = subprocess.run(
            [uv, "sync", "--project", str(harness), "--locked",
             "--no-default-groups", "--no-install-project"],
            env=sync_env, capture_output=True, text=True, timeout=120,
        )
        if result.returncode:
            raise RuntimeError(
                f"Harness locked fixture environment unavailable (exit={result.returncode}): "
                f"{result.stderr[-1500:]}"
            )
        python = str(project_env / "bin" / "python")
    # Match issuer_cases.rs source resolution. Load the actual imports without
    # invoking the issuer's __main__ or inheriting an operator test DSN.
    probe_env = {k: v for k, v in env.items() if k not in ("ORDIVON_PG_TEST_DSN", "ORDIVON_PG_STAGE_TEST_DSN")}
    result = subprocess.run(
        [python, "-I", "-B", "-c", "import runpy, sys; sys.path[:0] = sys.argv[1:3]; runpy.run_path(sys.argv[3])",
         str(harness / "src"), str(harness), str(harness / "tests/original_pg_issuer_native_fixture.py")],
        env=probe_env, capture_output=True, text=True, timeout=20,
    )
    if result.returncode:
        raise RuntimeError(
            f"Harness fixture interpreter dependencies unavailable (exit={result.returncode}): "
            f"{result.stderr[-1500:]}"
        )
    env["HARNESS_PG_PYTHON"] = python
    return env


@contextmanager
def disposable_postgres():
    if sys.platform != "linux":
        raise RuntimeError("disposable PG18 fixture supports Linux only")
    initdb = shutil.which("initdb")
    pg_ctl = shutil.which("pg_ctl")
    if not initdb or not pg_ctl:
        raise RuntimeError("initdb and pg_ctl must be installed")
    prefix: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ordivon-pg18-", dir="/var/tmp") as raw:
        root = Path(raw)
        if os.geteuid() == 0:
            import pwd

            account = pwd.getpwnam("nobody")
            os.chown(root, account.pw_uid, account.pw_gid)
            runuser = shutil.which("runuser")
            if not runuser:
                raise RuntimeError("root cannot start PostgreSQL without runuser")
            prefix = [runuser, "-u", "nobody", "--"]
        data_dir = root / "data"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        started = False
        try:
            run_checked(
                prefix
                + [
                    initdb,
                    "-D",
                    str(data_dir),
                    "-A",
                    "trust",
                    "-U",
                    "postgres",
                    "--no-locale",
                    "--encoding=UTF8",
                ],
                timeout=90,
            )
            run_checked(
                prefix
                + [
                    pg_ctl,
                    "-D",
                    str(data_dir),
                    "-o",
                    f"-k {root} -h '' -p {port} -c fsync=off",
                    "-l",
                    str(root / "postgres.log"),
                    "-w",
                    "start",
                ],
                timeout=60,
            )
            started = True
            yield root, port
        finally:
            if started:
                run_checked(
                    prefix + [pg_ctl, "-D", str(data_dir), "-m", "immediate", "-w", "stop"],
                    timeout=45,
                )
    print("DISPOSABLE_POSTGRESQL_STOPPED_AND_REMOVED=1")


def reclaim_tests() -> int:
    """Consume the existing socket-only native Python tests, never an external DSN."""
    createdb = shutil.which("createdb")
    if not createdb:
        raise RuntimeError("createdb must be installed")
    # The invoking Owner Python is already hash-locked by owner-environment.
    with disposable_postgres() as (root, port):
        # Do not let libpq environment defaults redirect either native consumer.
        clean = {key: value for key, value in os.environ.items()
                 if not key.startswith("PG")}
        env = fixture_environment(clean, root, port)
        for variable, database in (
            ("ORDIVON_PG_RECLAIM_TEST_DSN", "ordivon_reclaim_test"),
            ("ORDIVON_PG_BUILDCACHE_TEST_DSN", "ordivon_buildcache_test"),
        ):
            env[variable] = f"host={root} port={port} user=postgres dbname={database}"
            subprocess.run([createdb, "-h", str(root), "-p", str(port), "-U", "postgres",
                            "--maintenance-db=postgres", database],
                           env=env, timeout=30, check=True)
        return verify_operator_tests(env)


def verify_operator_tests(env: dict[str, str]) -> int:
    # Validate both existing named test databases before invoking native tests.
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    for variable, database in (
        ("ORDIVON_PG_RECLAIM_TEST_DSN", "ordivon_reclaim_test"),
        ("ORDIVON_PG_BUILDCACHE_TEST_DSN", "ordivon_buildcache_test"),
    ):
        dsn = env.get(variable, "")
        if not dsn or not Path(conninfo_to_dict(dsn).get("host", "")).is_absolute():
            raise ValueError("native Operator requires an explicit socket-only test database")
        with psycopg.connect(dsn, autocommit=True) as conn:
            observed = conn.execute(
                "SELECT current_database(), inet_server_addr() IS NULL, current_setting('listen_addresses')=''"
            ).fetchone()
            if observed != (database, True, True):
                raise ValueError("native Operator test database identity differs")
    # The existing owner-environment materializes the exact PG executable.
    # Keep native unittest discovery and the zero-skip qualification.
    command = [sys.executable, "-c", (
        "import sys, unittest; "
        "from pathlib import Path; "
        "sys.path.insert(0, str(Path('scripts/tests').resolve())); "
        "from test_pg_workspace_activity_generation import NativeWorkspaceActivityGenerationTests; "
        "from test_pg_workspace_reclaim import NativeReclaimerWriterTests; "
        "from test_pg_buildcache_eviction_contract import NativePgReclamationRootTests; "
        "from test_pg_buildcache_eviction_physical import NativeBuildCacheEvictionTests; "
        "loader=unittest.defaultTestLoader; "
        "suite=unittest.TestSuite(loader.loadTestsFromTestCase(cls) for cls in "
        "(NativeWorkspaceActivityGenerationTests, NativeReclaimerWriterTests, NativePgReclamationRootTests, NativeBuildCacheEvictionTests)); "
        "expected=suite.countTestCases(); "
        "result=unittest.TextTestRunner(verbosity=2).run(suite); "
        "sys.exit(0 if expected and result.testsRun==expected and result.wasSuccessful() "
        "and not result.skipped and not result.expectedFailures and not result.unexpectedSuccesses else 1)"
    )]
    result = subprocess.run(command, cwd=ROOT, env=env, timeout=120, check=False)
    if result.returncode:
        raise RuntimeError(f"native PG Operator verification failed (exit={result.returncode})")
    return 0


def main(*, quint: bool = False, stage: bool = False) -> int:
    cargo = shutil.which("cargo")
    if not cargo:
        raise RuntimeError("cargo must be installed")
    if quint and not shutil.which("quint"):
        raise RuntimeError("Quint must be provided by the existing pinned formal toolchain")
    context = (nullcontext(None) if stage else
               tempfile.TemporaryDirectory(prefix="ordivon-pg18-harness-", dir="/var/tmp"))
    with context as python_root:
        qualified_env = dict(os.environ)
        if python_root is not None:
            qualified_env = prepare_harness_python(qualified_env, Path(python_root))
        with disposable_postgres() as (root, port):
            source = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
            dirty = bool(subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"], text=True).strip())
            print(f"sourceCut={source} standing={'DIRTY_UNQUALIFIED' if dirty else 'CLEAN'}")
            fixture_env = fixture_environment(qualified_env, root, port)
            compiled = compile_pg_test_binary(cargo, fixture_env, quint=quint)
            if stage:
                n = verify_native_selection(compiled, fixture_env, identity=STAGE_CASE)
                print(f"DISPOSABLE_PG_STAGE_PASS={n}/{n}")
            elif quint:
                n = verify_native_selection(compiled, fixture_env, identity=QUINT_CASE)
                print(f"DISPOSABLE_QUINT_PG18_PASS={n}/{n}")
            else:
                n = verify_native_selection(compiled, fixture_env, partition=SystemdPartition.DISPOSABLE)
                print(f"DISPOSABLE_PG18_PASS={n}/{n}")
                n = verify_native_selection(
                    compiled, fixture_env, identity=WINDOWS_PG_WITNESS_CASE
                )
                print(f"DISPOSABLE_WINDOWS_PG_WITNESS_PASS={n}/{n}")
    return 0


if __name__ == "__main__":
    try:
        args = sys.argv[1:]
        if not args:
            raise SystemExit(main())
        if args == ["--reclaim"]:
            raise SystemExit(reclaim_tests())
        if args == ["--reclaim-physical"]:
            raise SystemExit(verify_operator_tests(dict(os.environ)))
        if args == ["--quint"]:
            raise SystemExit(main(quint=True))
        if args == ["--stage"]:
            raise SystemExit(main(stage=True))
        if args in (["--physical"], ["--physical-hosted"], ["--quint-physical"]):
            raise SystemExit(explicit_lane(args[0]))
        print("usage: pg_disposable_physical.py [--physical | --physical-hosted | --stage | --quint | --quint-physical | --reclaim | --reclaim-physical]", file=sys.stderr)
        raise SystemExit(2)
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"PG18_VERIFICATION_UNQUALIFIED: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
