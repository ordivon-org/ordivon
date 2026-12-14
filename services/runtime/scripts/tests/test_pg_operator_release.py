"""Native disposable PG release-operator tests (never touch production)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import psycopg

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
try:
    import ordivon_runtime_pg_operator as op
finally:
    sys.path.remove(str(SCRIPTS))


def binary(name: str) -> str:
    from shutil import which
    found = which(name)
    if not found:
        raise unittest.SkipTest(f"{name} not installed")
    return found


def unprivileged():
    if os.geteuid() == 0:
        os.setgid(65534)
        os.setuid(65534)


class OperatorBinaryProfileGuards(unittest.TestCase):
    def test_offline_operator_pins_three_exact_subjects_and_only_independent_material(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "services/runtime"
            target = op.DEPLOY["pg_release_candidate_path"](source, "1"*40)
            target.mkdir(parents=True)
            names = sorted(op._REQUIRED_NATIVE_RELEASE_BINARIES)
            subjects = ["candidate-manifest.json", *names]
            raw = {name: name.encode() for name in subjects}
            for name, data in raw.items():
                (target / name).write_bytes(data)
            ref = "refs/tags/runtime-v0.3.6"
            proof = {"manifestDigest": op.digest(raw[subjects[0]]), "sourceRef": ref,
                     "workflow": "https://github.com/ordivon-org/ordivon/.github/workflows/runtime-release.yml@" + ref,
                     "repositoryCommit": "2"*40}
            manifest = target / "ordivon-deployment-manifest.json"
            manifest.write_text(json.dumps({
                "releaseProvenance": proof,
                "artifacts": [{"name": n, "digest": op.digest(raw[n]), "mode": 0o755,
                               "bytes": len(raw[n]), "kind": "binary"} for n in names],
            }))
            args = Namespace(source_repo=source, commit="1"*40, binaries=names,
                             candidate_dir=target, candidate_manifest=manifest)
            commitment = op.digest(manifest.read_bytes())
            commands = []

            def run(argv, **kwargs):
                commands.append(argv)
                self.assertEqual(argv[:3], ["/usr/bin/gh", "attestation", "verify"])
                subject = Path(argv[3])
                self.assertEqual(subject.read_bytes(), raw[subject.name])
                self.assertFalse(subject.is_relative_to(target))
                options = {o: argv[argv.index(o)+1] for o in (
                    "--custom-trusted-root", "--bundle", "--source-ref", "--source-digest",
                    "--signer-digest", "--cert-identity", "--cert-oidc-issuer", "--repo",
                )}
                self.assertEqual(options["--cert-identity"], proof["workflow"])
                self.assertEqual(options["--cert-oidc-issuer"], "https://token.actions.githubusercontent.com")
                self.assertEqual(options["--repo"], "ordivon-org/ordivon")
                self.assertIn("--deny-self-hosted-runners", argv)
                self.assertEqual(options["--source-ref"], ref)
                for key in ("--source-digest", "--signer-digest"):
                    self.assertEqual(options[key], proof["repositoryCommit"])
                self.assertEqual(Path(options["--custom-trusted-root"]).read_bytes(), b"operator root")
                self.assertEqual(Path(options["--bundle"]).read_text(), op.digest(raw[subject.name]) + ".jsonl")
                self.assertEqual(set(kwargs["env"]), {"PATH", "HOME", "GH_CONFIG_DIR", "GH_NO_UPDATE_NOTIFIER"})
                if mutate and subject.name == subjects[-1]:
                    mutate.write_bytes(b"changed during final verification")
                return subprocess.CompletedProcess(argv, int(subject.name == reject))

            def material(path):
                if path == op.RUNTIME_TRUSTED_ROOT:
                    return b"operator root"
                self.assertEqual(path.parent, op.RUNTIME_PROVENANCE)
                return path.name.encode()

            with patch.dict(op.DEPLOY, {"require_attested_projection": lambda *_: None}), (
                patch.object(op, "read_operator_material", side_effect=material)
            ), (
                patch.object(op.subprocess, "run", side_effect=run)
            ):
                mutate = reject = None
                op.verify_package_attestations(args, commitment)
                self.assertEqual([Path(c[3]).name for c in commands], subjects)
                self.assertTrue(all(not Path(c[3]).exists() for c in commands))
                for reject in subjects:
                    with self.assertRaises(op.PreDispatchNoPhysicalEffect):
                        op.verify_package_attestations(args, commitment)
                reject = None
                for name in subjects:
                    (target / name).write_bytes(b"changed")
                    with self.assertRaises(op.PreDispatchNoPhysicalEffect):
                        op.verify_package_attestations(args, commitment)
                    (target / name).write_bytes(raw[name])
                for mutate in [*(target / name for name in subjects), manifest]:
                    original = mutate.read_bytes()
                    with self.assertRaises(op.PreDispatchNoPhysicalEffect):
                        op.verify_package_attestations(args, commitment)
                    mutate.write_bytes(original)
                manifest.write_bytes(manifest.read_bytes() + b" ")
                with self.assertRaises(op.PreDispatchNoPhysicalEffect):
                    op.verify_package_attestations(args, commitment)

    def test_local_alias_and_writable_material_are_never_operator_trust(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "operator.jsonl"
            path.write_bytes(b"caller material")
            path.chmod(0o666)
            link = path.with_suffix(".link")
            link.symlink_to(path)
            for item in (path, link):
                with self.assertRaises(RuntimeError):
                    op.read_operator_material(item)

    def test_owned_package_rechecks_each_installed_preimage_before_cutover(self) -> None:
        # Substitute ALPM/archives, not the plan or the second check at dispatch.
        package = op.NATIVE_PAYLOAD
        binaries = {"ordivon-runtime-pg", "ordivon-runtime-runner"}
        installed = {
            path: (0o755 if path.name in binaries else 0o644, op.digest(path.name.encode()))
            for path in op.native_package_files(package)
        }
        candidate = {path: (mode, op.digest(b"next:" + path.name.encode())) if path.name in binaries
                     else (mode, digest) for path, (mode, digest) in installed.items()}
        expected = {path.name: ("binary", mode, 1, digest) for path, (mode, digest) in candidate.items()
                    if path.name in binaries}
        self.assertEqual(set(expected), binaries)
        archives = {"old": ("1-1", installed), "new": ("2-1", candidate)}
        observations = dict(installed)

        def archive(record, name):
            self.assertEqual(name, package)
            return (Path(record["path"]), *archives[record["path"]])

        original_run = op.DEPLOY["run"]

        def read_only(argv):
            if Path(argv[0]).name == "git":
                return original_run(argv)
            # No write or other command is authorized, including in the positive control.
            if argv[:2] == ["/usr/bin/pacman", "-U"]:
                self.fail("package write reached after drift")
            return Namespace(stdout={
                ("/usr/bin/pacman", "-Q", package): f"{package} 1-1",
                ("/usr/bin/vercmp", "2-1", "1-1"): "1",
            }[tuple(argv)])

        with tempfile.TemporaryDirectory() as root, \
                patch.dict(op.DEPLOY, {"installed_package_owner": lambda _: package, "run": read_only,
                                       "sha256": lambda path: op.digest(path.name.encode())}), \
                patch.object(op, "native_archive", side_effect=archive), \
                patch.object(op, "native_file_identity", side_effect=observations.__getitem__):
            manifest = Path(root) / "candidate.json"
            manifest.write_text(json.dumps({"nativePackages": [{
                "name": package, "previous": {"path": "old", "digest": op.digest(b"old")},
                "candidate": {"path": "new", "digest": op.digest(b"new")},
            }]}), encoding="utf-8")
            args = Namespace(install_dir=op.NATIVE_INSTALL, candidate_manifest=manifest,
                             candidate_manifest_digest=op.digest(manifest.read_bytes()))
            plan = op.native_package_plan(args, expected)
            self.assertEqual([(x["oldVersion"], x["newVersion"]) for x in plan], [("1-1", "2-1")])
            for path, (mode, digest) in installed.items():
                for changed in ((mode, op.digest(b"diverged")), (mode ^ 0o100, digest)):
                    with self.subTest(path=path.name, mode=changed[0]), patch.dict(observations, {path: changed}):
                        with self.assertRaisesRegex(RuntimeError, "preimage differs"):
                            op.native_package_plan(args, expected)
                        with self.assertRaisesRegex(RuntimeError, "unqualified native package cutover file"):
                            op.apply_native_packages(plan)

            # The package includes a shared probe, absent from the ELF inventory.
            # A changed probe must be declared and match the committed source,
            # never the mutable checkout or arbitrary new archive bytes.
            probe = op.NATIVE_INSTALL / "mcp_probe.py"
            candidate[probe] = (0o644, op.digest(b"new probe\n"))
            with self.assertRaisesRegex(RuntimeError, "unselected consumer"):
                op.native_package_plan(args, expected)
            repo = Path(root) / "source"
            source = repo / "services/runtime/scripts/mcp_probe.py"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"new probe\n")
            git = [binary("git"), "-C", str(repo)]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "-c", "user.name=Test", "-c", "user.email=test@local.invalid",
                            "commit", "-qm", "bind probe"], check=True)
            args.git = Path(git[0])
            args.commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            args.source_repo = source.parents[1]
            source.write_bytes(b"not the committed probe\n")
            support = {"name": probe.name, "sourcePath": "services/runtime/scripts/mcp_probe.py",
                       "sourceBlobOid": subprocess.check_output(
                           [*git, "rev-parse", "HEAD:services/runtime/scripts/mcp_probe.py"], text=True,
                       ).strip(), "sourceSha256": candidate[probe][1]}
            record = {**json.loads(manifest.read_bytes()), "commit": args.commit}

            def select(selection):
                record["nativePackages"][0]["support"] = selection
                manifest.write_text(json.dumps(record), encoding="utf-8")
                args.candidate_manifest_digest = op.digest(manifest.read_bytes())
                return op.native_package_plan(args, expected)

            # Exercise the actual preflight -> receipt projection with the Git-bound
            # helper. ALPM records the package transaction without copying support.
            receipt = select(support)
            self.assertNotIn("support", receipt[0])

            def deployed(argv):
                if argv[:2] == ["/usr/bin/pacman", "-Q"]:
                    return Namespace(stdout=f"{package} 2-1")
                return read_only(argv)

            with patch.dict(op.DEPLOY, {"run": deployed}), patch.dict(observations, candidate):
                op.verify_native_package_receipt(args, record, receipt)
                for field in ("name", "previous", "candidate", "newVersion"):
                    with self.subTest(field=field), self.assertRaises(RuntimeError):
                        op.verify_native_package_receipt(args, record, [{**receipt[0], field: "changed"}])
                for field in support:
                    bad = {**record["nativePackages"][0], "support": {**support, field: "changed"}}
                    with self.subTest(field=field), self.assertRaises(RuntimeError):
                        op.verify_native_package_receipt(args, {**record, "nativePackages": [bad]}, receipt)
                with patch.dict(observations, {probe: installed[probe]}), self.assertRaises(RuntimeError):
                    op.verify_native_package_receipt(args, record, receipt)
                with patch.dict(candidate, {probe: installed[probe]}), self.assertRaises(RuntimeError):
                    op.verify_native_package_receipt(args, record, receipt)

            with patch.dict(record, {"commit": "d" * 40}), self.assertRaises(RuntimeError):
                select(support)
            with patch.dict(candidate, {probe: installed[probe]}), self.assertRaises(RuntimeError):
                select({**support, "sourceSha256": installed[probe][1]})
            for field in support:
                with self.subTest(field=field), self.assertRaises(RuntimeError):
                    select({**support, field: "wrong"})
            for identity in ((0o755, support["sourceSha256"]), (0o644, op.digest(source.read_bytes())),
                             installed[probe]):
                with self.subTest(identity=identity), patch.dict(candidate, {probe: identity}):
                    with self.assertRaises(RuntimeError):
                        select(support)

    def test_direct_entrypoints_reject_incomplete_native_profile_before_pg(self) -> None:
        invalid = (
            ["ordivon-runtime-pg"],
            ["ordivon-runtime-runner"],
            ["ordivon-runtime-pg", "ordivon-runtime-pg"],
            ["ordivon-runtime-pg", "ordivon-runtime-runner", "ordivon-runtime-runner"],
            ["ordivon-runtime-pg", "ordivon-runtime-runner", "/usr/bin/sh"],
            [],
            None,
            "ordivon-runtime-pg",
        )
        for binaries in invalid:
            with self.subTest(binaries=binaries):
                args = Namespace(
                    binaries=binaries,
                    install_dir=Path("/var/tmp/no-real-release"),
                    action="inspect",
                )
                with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                    op.expected_runner_path(args)
                with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                    op.apply_release(args)
                with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                    op.physical_preflight(args, {})
                with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                    op.pg_mcp_readiness(args)
                with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                    op.finalize_receipted_release(None, args, {})
                with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                    op.verified_release_consumer(args, {})
                with patch.object(op, "arguments", return_value=args), \
                     patch.object(op, "pg_connection") as pg_connection:
                    with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                        op.main()
                    pg_connection.assert_not_called()

    def test_direct_apply_rejects_invalid_release_duration_before_pg(self) -> None:
        for name in ("drain_seconds", "wait_seconds"):
            for value in (True, "90", 0, -1, float("nan"), float("inf"), 10**400):
                with self.subTest(name=name, value=value):
                    args = Namespace(
                        binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
                        drain_seconds=90., wait_seconds=60.,
                    )
                    setattr(args, name, value)
                    with patch.object(op, "pg_connection") as connect:
                        with self.assertRaisesRegex(RuntimeError, name):
                            op.apply_release(args)
                        connect.assert_not_called()

    def test_native_cli_rejects_nonfinite_or_nonpositive_release_durations(self) -> None:
        import contextlib
        import io
        import sys

        for flag in ("--drain-seconds", "--wait-seconds"):
            for value in ("nan", "inf", "-inf", "0", "-1"):
                with self.subTest(flag=flag, value=value):
                    stderr = io.StringIO()
                    with patch.object(sys, "argv", ["operator", "apply", flag + "=" + value]), \
                         contextlib.redirect_stderr(stderr):
                        with self.assertRaises(SystemExit) as raised:
                            op.arguments()
                    self.assertEqual(raised.exception.code, 2)
                    self.assertIn(flag, stderr.getvalue())
                    self.assertIn(f"argument {flag}: value must be finite and positive", stderr.getvalue())

    def test_direct_profile_accepts_both_required_native_consumers(self) -> None:
        args = Namespace(
            binaries=["ordivon-runtime-runner", "ordivon-runtime-pg"],
            install_dir=Path("/var/tmp/no-real-release"),
        )
        self.assertEqual(
            op.expected_runner_path(args),
            args.install_dir / "ordivon-runtime-runner",
        )

    def test_cache_pressure_consumer_binding_rejects_old_carrier_and_live_timer(self) -> None:
        args = Namespace(install_dir=Path("/usr/local/libexec/ordivon"), include_pg_cache_pressure=True)
        python = "/opt/ordivon/runtime-cache-pressure/current/.venv/bin/python"
        script = args.install_dir / "ordivon-runtime-pg-cache-pressure"
        command = (f"{{ path={python} ; argv[]={python} -B {script} "
                   "--policy-file /opt/ordivon/runtime-cache-pressure/current/policy.json "
                   "--state-file /var/lib/ordivon/pg-candidate/cache-pressure-observation.json "
                   "--lock-file /run/ordivon-pg-cache-pressure.lock --apply ; ignore_errors=no ; }}")
        timer = op.CACHE_PRESSURE_TIMER
        service = op.CACHE_PRESSURE_SERVICE
        values = {(service, "ExecStart"): command, (timer, "Unit"): service,
                  (timer, "UnitFileState"): "disabled", (timer, "ActiveState"): "inactive",
                  (service, "ActiveState"): "inactive", (service, "SubState"): "dead",
                  (service, "MainPID"): "0", (service, "KillMode"): "control-group",
                  (service, "Type"): "oneshot", (service, "User"): "root"}
        with patch.object(op, "systemd_property", side_effect=lambda unit, prop: values[(unit.service, prop)]):
            op.qualified_cache_pressure_binding(args)
            values[(service, "ExecStart")] = command.replace(str(script),
                "/opt/ordivon/runtime-cache-pressure/current/ordivon-runtime-pg-cache-pressure")
            with self.assertRaisesRegex(RuntimeError, "same installed payload"):
                op.qualified_cache_pressure_binding(args)
            values[(service, "ExecStart")] = command
            values[(timer, "UnitFileState")] = "enabled"
            with self.assertRaisesRegex(RuntimeError, "persistently quiesced"):
                op.qualified_cache_pressure_binding(args)
            values[(timer, "UnitFileState")] = "disabled"
            values[(service, "MainPID")] = "1"
            with self.assertRaisesRegex(RuntimeError, "persistently quiesced"):
                op.qualified_cache_pressure_binding(args)
            args.include_pg_cache_pressure = False
            op.qualified_cache_pressure_binding(args)

    def test_backend_neutral_restore_prefers_explicit_pg_probe(self) -> None:
        # PG-only service environment has no legacy ORDIVON_BIND. Reusing
        # generic restore_previous must NOT invoke the SQLite probe.
        with tempfile.TemporaryDirectory(prefix="pg-rollback-probe-") as root:
            directory = Path(root)
            previous = directory / "previous"
            installed = directory / "installed"
            previous.mkdir()
            installed.mkdir()
            (previous / "ordivon-runtime-pg").write_bytes(b"previous-native-pg")
            (installed / "ordivon-runtime-pg").write_bytes(b"new-native-pg")
            env = directory / "pg.env"
            env.write_text("ORDIVON_PG_BIND=127.0.0.1:65501\n")
            original = op.DEPLOY["restore_previous"]
            command_calls: list[tuple[str, ...]] = []
            probe_calls: list[str] = []

            def physical(command, **_kwargs):
                command_calls.append(tuple(str(part) for part in command))
                return None

            def native_probe(slice_seconds):
                self.assertGreater(slice_seconds, 0)
                probe_calls.append("pg")
                self.assertEqual(
                    (installed / "ordivon-runtime-pg").read_bytes(),
                    b"previous-native-pg",
                )
                if len(probe_calls) == 1:
                    raise RuntimeError("PG listener not ready yet")
                return {"toolCount": 21, "nativePg": True}

            # Reuse the ORIGINAL bounded wait, but invoke the PG-native
            # callback instead of legacy ORDIVON_BIND/SQLite inspection.
            ready = op.DEPLOY["wait_for_service_mcp_ready"]
            with patch.dict(original.__globals__, {"run": physical}), patch.dict(
                ready.__globals__, {
                    "service_active": lambda *_a: True,
                    "wait_service_active": lambda *_a: None,
                    "probe_mcp": lambda *_a, **_kw: self.fail(
                        "PG rollback must not invoke SQLite ORDIVON_BIND probe"
                    ),
                },
            ):
                result = original(
                    previous,
                    installed,
                    [{"name": "ordivon-runtime-pg", "mode": 0o755}],
                    Path("/usr/bin/true"),
                    "ordivon-runtime.service",
                    env,
                    1.0,
                    readiness_probe=native_probe,
                )
                self.assertEqual(
                    [cmd[1] for cmd in command_calls], ["stop", "start"]
                )
                self.assertEqual(probe_calls, ["pg", "pg"])
                self.assertEqual(result["probe"]["toolCount"], 21)
                with self.assertRaisesRegex(
                    RuntimeError, "no qualified evidence"
                ):
                    original(
                        previous,
                        installed,
                        [{"name": "ordivon-runtime-pg", "mode": 0o755}],
                        Path("/usr/bin/true"),
                        "ordivon-runtime.service",
                        env,
                        1.0,
                        readiness_probe=lambda _slice: {},
                    )

    def test_restored_pg_catalog_accepts_prior_count_but_checks_runner(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pg-catalog-") as root:
            installed = Path(root)
            runner = installed / "ordivon-runtime-runner"
            runner.write_bytes(b"previous-runner")
            provider_digest = op.DEPLOY["sha256"](runner)
            calls = []

            def catalog(_url, _token, **kwargs):
                calls.append(kwargs)
                return {"toolCount": 21, "toolCatalogDigest": "sha256:" + "a" * 64}

            class NativeMcp:
                def __init__(self, *_a, **_kw):
                    pass

                def call_tool(self, name, _arguments):
                    if name != "runtime.describe":
                        raise AssertionError(name)
                    return {"targets": [{
                        "target": "local_linux",
                        "executionProvider": {
                            "contract": "local_linux_runner_v1",
                            "executableDigest": provider_digest,
                        },
                    }]}

            args = Namespace(
                binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
                install_dir=installed,
                env_file=installed / "pg.env",
                systemctl=Path("/usr/bin/true"),
                service="ordivon-runtime.service",
                expected_tool_count=24,
                required_tools=["job.exec"],
                wait_seconds=1.0,
            )
            with patch.dict(op.DEPLOY, {
                "load_environment_file": lambda _p: {
                    "ORDIVON_PG_BIND": "127.0.0.1:65501",
                    "ORDIVON_PG_TOKEN": "x" * 32,
                },
                "service_active": lambda *_a: True,
                "probe_catalog": catalog,
            }), patch.object(op, "McpClient", NativeMcp), patch.object(
                op, "verified_live_service_executable",
                return_value={"path": str(installed / "ordivon-runtime-pg")},
            ):
                previous = op.pg_mcp_readiness(args, previous_image=True)
                self.assertEqual(previous["toolCount"], 21)
                self.assertEqual(
                    previous["activeRuntimeImage"]["runnerDigest"],
                    provider_digest,
                )
                self.assertIsNone(calls[-1]["expected_tool_count"])
                self.assertEqual(calls[-1]["required_tools"], ())
                bounded = op.pg_mcp_readiness(
                    args, previous_image=True, probe_wait_seconds=0.4
                )
                self.assertEqual(bounded["toolCount"], 21)
                self.assertEqual(calls[-1]["wait_seconds"], 0.4)
                current = op.pg_mcp_readiness(args)
                self.assertEqual(current["toolCount"], 21)
                self.assertEqual(calls[-1]["expected_tool_count"], 24)
                self.assertEqual(calls[-1]["required_tools"], ("job.exec",))


class NativePgReleaseOperator(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(tempfile.mkdtemp(prefix="pg-operator-native-",dir="/var/tmp"))
        cls.root.chmod(0o777)
        cls.source_sha = "a" * 64
        env = dict(os.environ)
        env["HOME"] = str(cls.root)
        init = subprocess.run([
            binary("initdb"),"-A","trust","-U","postgres","--no-locale",
            "--encoding=UTF8","-D",str(cls.root / "data"),
        ],preexec_fn=unprivileged if os.geteuid()==0 else None,
        env=env,capture_output=True,text=True)
        if init.returncode != 0:
            raise RuntimeError("initdb failed: "+init.stderr)
        log = (cls.root/"postgres.log").open("wb")
        cls.postgres = subprocess.Popen([
            binary("postgres"),"-D",str(cls.root/"data"),
            "-k",str(cls.root),"-h","","-p","5432","-c",
            "fsync=on" if os.environ.get("ORDIVON_RUN_NATIVE_PG_SYSTEMD_RELEASE") == "1" else "fsync=off",
            # Match pg_vertical.rs: isolate this disposable PG from shared POSIX DSM.
            "-c","dynamic_shared_memory_type=mmap",
        ],preexec_fn=unprivileged if os.geteuid()==0 else None,
        stdout=log,stderr=log,env=env)
        cls.log=log
        cls.dsn=f"host={cls.root} user=postgres dbname=postgres"
        for i in range(150):
            try:
                cls.db=op.pg_connection(cls.dsn,"fresh")
                break
            except Exception:
                # Before CREATE SCHEMA fresh, use bare PG connection.
                try:
                    cls.db=psycopg.connect(cls.dsn,autocommit=True)
                    cls.db.execute("CREATE SCHEMA fresh")
                    cls.db.close()
                except Exception:
                    pass
                time.sleep(.06)
        else:
            raise RuntimeError("disposable postgres did not start")
        if cls.db.execute("SHOW dynamic_shared_memory_type").fetchone()["dynamic_shared_memory_type"] != "mmap":
            raise RuntimeError("disposable PG must not share POSIX DSM lifetime")
        cls.db.execute(
            (SCRIPTS.parent / "crates" /
             "ordivon-runtime-core/sql/pg_fresh_epoch.sql").read_text()
        )
        physical = cls.db.execute(
            "SELECT (SELECT system_identifier::text FROM pg_control_system()) AS system_id,"
            " (SELECT timeline_id FROM pg_control_checkpoint()) AS timeline"
        ).fetchone()
        cls.epoch = hashlib.sha256(
            ("ordivon-pg-writer-epoch-v1\0" + cls.source_sha + "\0" +
             physical["system_id"] + "\0" + str(physical["timeline"])).encode()
        ).hexdigest()
        cls.db.execute(
            "INSERT INTO _stage_control(id,state,source_sha256,promotion_allowed) "
            "VALUES('source','QUALIFIED_WRITER',%s,true),"
            "('release','QUALIFIED_RELEASE',%s,true),"
            "('epoch','QUALIFIED_EPOCH',%s,true)",
            (cls.source_sha,cls.source_sha,cls.epoch),
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls,"db",None):
            cls.db.close()
        if getattr(cls,"postgres",None):
            cls.postgres.terminate()
            cls.postgres.wait(timeout=12)
        if getattr(cls,"log",None):
            cls.log.close()
        import shutil
        if getattr(cls,"root",None):
            shutil.rmtree(cls.root,ignore_errors=True)

    def setUp(self) -> None:
        self.work=Path(tempfile.mkdtemp(prefix="effect-",dir=self.root))
        self.repo=self.work/"source"
        self.repo.mkdir()
        subprocess.run([binary("git"),"init",str(self.repo)],check=True,
                       capture_output=True)
        subprocess.run([binary("git"),"-C",str(self.repo),"-c",
                        "user.name=Operator Test","-c",
                        "user.email=operator@test.invalid","commit","--allow-empty",
                        "-m","init"],check=True,capture_output=True)
        commit=subprocess.check_output([binary("git"),"-C",str(self.repo),
                                        "rev-parse","HEAD"],text=True).strip()
        self.candidate=self.work/"release"
        self.candidate.mkdir()
        self.install=self.work/"installed"
        self.install.mkdir()
        (self.candidate/"ordivon-runtime-pg").write_bytes(b"new-pg-runtime")
        (self.install/"ordivon-runtime-pg").write_bytes(b"old-pg-runtime")
        (self.candidate/"ordivon-runtime-runner").write_bytes(b"new-runner")
        (self.install/"ordivon-runtime-runner").write_bytes(b"old-runner")
        qualified_helper = self._testMethodName in {
            "test_pg_reclaimer_helper_installs_with_native_pair_and_receipt",
            "test_pg_reclaimer_helper_rolls_back_with_native_pair",
            "test_pg_reclaimer_helper_candidate_digest_fails_before_dispatch",
            "test_actual_systemd_pg_binary_replacement_and_http_mcp_readback",
            "test_pg_lifecycle_bundle_installs_and_replays",
            "test_pg_lifecycle_bundle_rolls_back",
        }
        qualified_evictor = self._testMethodName in {
            "test_pg_lifecycle_bundle_installs_and_replays",
            "test_pg_lifecycle_bundle_rolls_back",
            "test_actual_systemd_pg_binary_replacement_and_http_mcp_readback",
        }
        if qualified_helper:
            (self.candidate/"ordivon-runtime-pg-reclaim").write_bytes(
                b"new-qualified-pg-reclaimer"
            )
            (self.install/"ordivon-runtime-pg-reclaim").write_bytes(
                b"old-qualified-pg-reclaimer"
            )
        if qualified_evictor:
            (self.candidate/"ordivon-runtime-pg-buildcache-evict").write_bytes(
                b"new-qualified-pg-evictor"
            )
            (self.install/"ordivon-runtime-pg-buildcache-evict").write_bytes(
                b"old-qualified-pg-evictor"
            )
        installed_names = ("ordivon-runtime-pg", "ordivon-runtime-runner")
        if qualified_helper:
            installed_names += ("ordivon-runtime-pg-reclaim",)
        if qualified_evictor:
            installed_names += ("ordivon-runtime-pg-buildcache-evict",)
        for name in installed_names:
            (self.candidate/name).chmod(0o755)
            (self.install/name).chmod(0o755)
        self.manifest=self.work/"candidate.json"
        self.env_file=self.work/"runtime.env"
        self.env_file.write_text("ORDIVON_PG_BIND=127.0.0.1:65500\n")
        artifacts=[
            op.DEPLOY["artifact_description"](
                self.candidate/name,
                {"name":name,"kind":"binary","mode":0o755},
            )
            for name in ("ordivon-runtime-pg", "ordivon-runtime-runner")
        ]
        if qualified_helper:
            artifacts.append(
                op.DEPLOY["artifact_description"](
                    self.candidate/"ordivon-runtime-pg-reclaim",
                    {"name": "ordivon-runtime-pg-reclaim",
                     "kind": "operator", "mode": 0o755},
                )
            )
        if qualified_evictor:
            artifacts.append(
                op.DEPLOY["artifact_description"](
                    self.candidate/"ordivon-runtime-pg-buildcache-evict",
                    {"name": "ordivon-runtime-pg-buildcache-evict",
                     "kind": "operator", "mode": 0o755},
                )
            )
        first_pressure = self._testMethodName in {
            "test_first_cache_pressure_payload_installs_and_replays",
            "test_first_cache_pressure_payload_rolls_back_exact_absence",
            "test_first_cache_pressure_payload_refuses_unknown_cutover",
            "test_first_cache_pressure_payload_pre_replace_recovery",
        }
        if first_pressure:
            profile = Namespace(binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
                                include_pg_cache_pressure=True, candidate_dir=self.candidate)
            op.DEPLOY["stage_operator_artifacts"](profile, SCRIPTS.parent)
            specs = [x for x in op.DEPLOY["release_artifact_specs"](profile) if x["kind"] != "binary"]
            for spec in specs:
                artifacts.append(op.DEPLOY["artifact_description"](self.candidate/spec["name"], spec))
            # Real mixed preimage: existing support with different bytes and
            # mode, while the rest of the fixed pressure closure is absent.
            existing = self.install/"ordivon-runtime-pg-buildcache-evict"
            existing.write_bytes(b"original pressure helper")
            existing.chmod(0o700)
        tool={"version":"test","resolvedPath":"/usr/bin/true",
              "digest":"sha256:"+"b"*64}
        candidate_json={
            "schemaVersion":2,
            "commit":commit,
            "sourceRepo":str(self.repo.resolve()),
            "sourceOwnerPrefix":"",
            "sourceMaterialization":"detached_git_checkout",
            "candidateDir":str(self.candidate.resolve()),
            "builtAtMs":1234,
            "toolchain":{"cargo":tool,"rustc":tool,"host":"x86_64-unknown-linux-gnu"},
            "artifacts":artifacts,
            "binaries":[item for item in artifacts if item["kind"] == "binary"],
        }
        self.manifest.write_text(json.dumps(candidate_json),encoding="utf-8")
        request_id="native-operator-"+uuid.uuid4().hex[:20]
        principal="pg-operator-test"
        effect=hashlib.sha256(
            ("runtime-release-effect-v1\0"+principal+"\0"+request_id).encode()
        ).hexdigest()
        manifest_digest=op.DEPLOY["sha256"](self.manifest)
        self.args=Namespace(
            pg_dsn=self.dsn,pg_schema="fresh",
            source_sha256=self.source_sha,principal=principal,
            client_request_id=request_id,effect_id=effect,
            commit=commit,confirm_commit=commit,
            candidate_manifest_digest=manifest_digest,expected_tool_count=20,
            source_repo=self.repo,candidate_dir=self.candidate,
            candidate_manifest=self.manifest,install_dir=self.install,
            receipt_root=self.work/"receipts",env_file=self.env_file,
            service="ordivon-test-runtime.service",
            allowed_services=["ordivon-test-runtime.service"],
            required_tools=["runtime.describe","release.get"],
            binaries=["ordivon-runtime-pg","ordivon-runtime-runner"],
            include_pg_reclaimer=qualified_helper,
            include_pg_buildcache_evictor=qualified_evictor,
            include_pg_cache_pressure=first_pressure,
            require_ref="HEAD",
            drain_seconds=3.,wait_seconds=2.,
            lock_file=self.work/"operator.lock",
            systemctl=Path("/usr/bin/systemctl"),git=Path(binary("git")),
        )
        self.args.receipt_root.mkdir()
        if self._testMethodName != (
            "test_actual_systemd_pg_binary_replacement_and_http_mcp_readback"
        ):
            # Most unit tests substitute systemd mutations; only the dedicated
            # native acceptance test exercises the *real* effective ExecStart.
            service=patch.object(op,"qualified_service_executable_path",
                                 return_value=self.install/"ordivon-runtime-pg")
            service.start()
            self.addCleanup(service.stop)
            runner_binding=patch.object(op,"qualified_runner_binding")
            runner_binding.start()
            self.addCleanup(runner_binding.stop)
        # Production approval comes from privileged operator environment, not
        # caller-controlled CLI arguments. Test-scoped patch is fully restored.
        approved=patch.dict(os.environ, {
            "ORDIVON_PG_RELEASE_ALLOWED_SERVICES_JSON":
                json.dumps([self.args.service])
        })
        approved.start()
        self.addCleanup(approved.stop)
        identity={
            "schemaVersion":1,"principal":principal,
            "workspaceId":"ws-test-release",
            "commit":commit,"candidateManifestDigest":manifest_digest,
            "expectedToolCount":20,
        }
        request_digest="runtime-release-v1:"+op.digest(op.canonical_json(identity).encode())
        receipt=str(self.args.receipt_root / f"effect-{effect}")
        binding={
            "contract":"runtime_release_v1","effectId":effect,
            "requestDigest":request_digest,"workspaceId":"ws-test-release",
            "commit":commit,"candidateManifestDigest":manifest_digest,
            "expectedToolCount":20,"receiptPath":receipt,
        }
        binding_digest=op.digest(op.canonical_json(binding).encode())
        self.job_id="job-test-"+uuid.uuid4().hex
        self.attempt_id="attempt-test-"+uuid.uuid4().hex
        plan=op.canonical_json({
            "schemaVersion":1,
            "workspaceId":"ws-test-release",
            "workspacePath":str(self.work),
            "sourceRevision":commit,
            "executable":"/usr/bin/true",
            "executableDigest":"sha256:"+"f"*64,
            "cwd":str(self.work),
            "timeoutMs":5000,
            "stdoutLimitBytes":4096,
            "stderrLimitBytes":4096,
            "principal":principal,
        })
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,"
                "operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,"
                "execution_plan_digest,created_at_ms,desired_state,current_attempt_id)"
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,123,'run',%s)",
                (self.job_id,principal,request_id,request_digest,
                 "sha256:"+"c"*64,"ws-test-release",
                 json.dumps({"runtimeReleaseEffectDigest":binding_digest}),
                 plan,op.digest(plan.encode()),self.attempt_id),
            )
            self.db.execute(
                "INSERT INTO attempts(attempt_id,job_id,attempt_number,state,"
                "termination_intent,launch_token_digest,bundle_path,unit_name,created_at_ms)"
                "VALUES(%s,%s,1,'accepted','natural',%s,%s,%s,123)",
                (self.attempt_id,self.job_id,"sha256:"+"d"*64,
                 str(self.work/"pg-store"/"pg-attempts"/self.attempt_id),
                 "operator-test-"+uuid.uuid4().hex+".service"),
            )
            self.db.execute(
                "INSERT INTO concurrency_reservations(reservation_id,attempt_id,"
                "global_limit,state,acquired_at_ms,state_observed_at_ms)"
                "VALUES(%s,%s,1,'active',123,123)",
                ("reservation-"+uuid.uuid4().hex,self.attempt_id),
            )
            self.db.execute(
                "INSERT INTO job_runtime_release_effects(job_id,effect_id,contract,"
                "request_digest,workspace_id,commit_revision,candidate_manifest_digest,"
                "expected_tool_count,receipt_path,binding_digest)"
                "VALUES(%s,%s,'runtime_release_v1',%s,%s,%s,%s,20,%s,%s)",
                (self.job_id,effect,request_digest,"ws-test-release",
                 commit,manifest_digest,receipt,binding_digest),
            )
        self.calls=[]

    def tearDown(self) -> None:
        # Each operator test owns one disposable PG Job. Do not allow its
        # accepted or unknown state to contaminate another test's drain.
        for table in ("job_events","concurrency_reservations",
                      "job_runtime_release_effects","idempotency_keys",
                      "attempts","jobs"):
            key = "attempt_id" if table=="concurrency_reservations" else "job_id"
            if table=="idempotency_keys":
                key="job_id"
            self.db.execute(f"DELETE FROM {table} WHERE {key}=%s",
                            (self.attempt_id if key=="attempt_id" else self.job_id,))
        import shutil
        shutil.rmtree(self.work,ignore_errors=True)


    def test_release_consumer_rejects_foreign_effect_and_inconclusive_mcp(self) -> None:
        # The Operator does not infer terminal Standing from a physical
        # receipt if the canonical authenticated release.get disagrees.
        receipt=self.args.receipt_root/f"effect-{self.args.effect_id}"
        receipt.mkdir()
        op.DEPLOY["write_json_atomic"](receipt/"result.json",{
            "schemaVersion":2,"status":"deployed",
        })
        terminal={"status":"deployed","pgTerminal":"succeeded"}
        environment={
            "ORDIVON_PG_BIND":"127.0.0.1:65500",
            "ORDIVON_PG_TOKEN":"p"*32,
        }
        with patch.dict(op.DEPLOY,{"load_environment_file":lambda path:environment}),\
             patch.object(op,"McpClient") as client:
            client.return_value.call_tool.return_value={
                "effectId":"foreign-or-unverified",
            }
            with self.assertRaisesRegex(RuntimeError,"RECONCILIATION_REQUIRED"):
                op.verified_release_consumer(self.args,terminal)
            client.return_value.call_tool.side_effect=TimeoutError(
                "injected canonical consumer outage"
            )
            with self.assertRaisesRegex(RuntimeError,"RECONCILIATION_REQUIRED"):
                op.verified_release_consumer(self.args,terminal)
            self.assertEqual(client.return_value.call_tool.call_count,2)
            self.assertEqual(
                client.return_value.call_tool.call_args.args[0],"release.get"
            )

    def test_release_drain_does_not_hold_source_lock_while_waiting(self) -> None:
        """Native PG proof: a terminal writer must progress during Release drain.

        The active-job projection is simulated, but a second *real* PG session
        must acquire the production source row lock to clear that condition.
        Holding FOR UPDATE while waiting creates a self-inflicted timeout.
        """
        from threading import Event, Thread

        cleared = Event()
        started = Event()
        worker_errors: list[str] = []
        workers: list[Thread] = []
        self.args.drain_seconds = 0.8

        def terminal_writer() -> None:
            try:
                with op.pg_connection(self.dsn, "fresh") as other:
                    with other.transaction():
                        other.execute(
                            "SELECT state FROM _stage_control WHERE id='source' FOR UPDATE"
                        )
                    cleared.set()
            except Exception as error:
                worker_errors.append(str(error))
                cleared.set()

        def observed_active(conn, release_job_id):
            if not started.is_set():
                started.set()
                thread = Thread(target=terminal_writer, daemon=True)
                workers.append(thread)
                thread.start()
            return [] if cleared.is_set() else ["agent-finishing-in-pg"]

        try:
            with patch.object(op, "active_executions", side_effect=observed_active), \
                 patch.object(op, "pg_mcp_readiness", return_value={
                     "toolCount": 20,
                     "toolCatalogDigest": "sha256:" + "f" * 64,
                 }), patch.dict(op.DEPLOY, {"run": lambda _args: None}), \
                 patch.object(op, "verified_release_consumer"):
                outcome = op.apply_release(self.args)
            self.assertEqual(outcome["status"], "deployed")
            self.assertTrue(cleared.is_set(), "PG terminal writer must progress during drain")
            self.assertFalse(worker_errors, worker_errors)
        finally:
            for thread in workers:
                thread.join(timeout=3)

    def test_release_cutover_fence_has_transaction_scoped_admission_exclusion(self) -> None:
        # A distinct real PG session is the independent lock observer. A
        # failed physical consumer must not strand the admission lock.
        with op.pg_connection(self.dsn, "fresh") as other:
            def lock_available():
                with other.transaction():
                    row = other.execute(
                        "SELECT pg_try_advisory_xact_lock(%s) AS acquired",
                        (op.ADMISSION_LOCK,),
                    ).fetchone()
                    return row["acquired"]

            self.assertTrue(lock_available())
            with self.assertRaisesRegex(RuntimeError, "physical consumer failed"):
                with op.release_cutover_fence(self.db, self.args, self.job_id) as epoch:
                    self.assertEqual(epoch, self.epoch)
                    self.assertFalse(lock_available())
                    raise RuntimeError("physical consumer failed")
            self.assertTrue(lock_available())
            with op.release_cutover_fence(self.db, self.args, self.job_id) as epoch:
                self.assertEqual(epoch, self.epoch)
                self.assertFalse(lock_available())
            self.assertTrue(lock_available())

    def test_release_cutover_fence_refuses_new_consumer_after_drain(self) -> None:
        # The unlocked empty observation alone is insufficient. Model a new
        # consumer becoming visible at the actual locked PG observation.
        with patch.object(op, "active_executions", side_effect=[[], ["new-job"]]):
            with self.assertRaisesRegex(RuntimeError, "new PG Job appeared"):
                with op.release_cutover_fence(self.db, self.args, self.job_id):
                    self.fail("physical consumer must not run")
        with op.pg_connection(self.dsn, "fresh") as other:
            with other.transaction():
                row = other.execute(
                    "SELECT pg_try_advisory_xact_lock(%s) AS acquired",
                    (op.ADMISSION_LOCK,),
                ).fetchone()
                self.assertTrue(row["acquired"])

    def _windows_release_boundary_fixture(self):
        # Only the native OS/MCP and signed-package boundary are substituted.
        # Dispatch, lock, receipt, replay and terminal settlement use the real
        # disposable PostgreSQL database from this existing fixture.
        self.args.service = "OrdivonRuntimePgFixture"
        self.args.binaries = sorted(op._WINDOWS_RELEASE_BINARIES)
        previous_image = '"C:\\fixture\\old.exe" --windows-service --env-file "C:\\fixture\\old.env"'
        next_image = '"C:\\fixture\\next.exe" --windows-service --env-file "C:\\fixture\\next.env"'
        profile = {
            "service": self.args.service, "account": "NT SERVICE\\" + self.args.service,
            "nodeId": "fixture-windows-pg", "previousStartMode": "Manual",
            "previousPid": 123, "previousStartTicks": 111,
            "previousImagePath": previous_image, "previousBinarySha256": "sha256:" + "a"*64,
            "previousLauncherSha256": "sha256:" + "b"*64,
            "previousEnvironmentSha256": "sha256:" + "c"*64,
            "candidateEnvironment": str(self.env_file),
            "candidateEnvironmentSha256": "sha256:" + "d"*64,
            "archiveSha256": "sha256:" + "e"*64,
            "sourceRef": "refs/tags/runtime-v0.2.0",
        }
        members = {name: {"path": name, "size": 1, "sha256": "1"*64}
                   for name in op._WINDOWS_PACKAGE_FILES}
        probe = {"toolCount": self.args.expected_tool_count, "toolCatalogDigest": "sha256:" + "f"*64,
                 "activeRuntimeImage": {"service": self.args.service, "account": profile["account"],
                                        "image": next_image, "mode": "Manual", "pid": 456,
                                        "startTicks": 222}}
        row = self.db.execute("SELECT execution_plan_json FROM jobs WHERE job_id=%s",
                              (self.job_id,)).fetchone()
        plan = json.loads(row["execution_plan_json"])
        plan["executionTarget"] = "windows_native"
        encoded = op.canonical_json(plan)
        self.db.execute("UPDATE jobs SET execution_plan_json=%s,execution_plan_digest=%s WHERE job_id=%s",
                        (encoded, op.digest(encoded.encode()), self.job_id))
        for name, value in (("native_windows", True), ("windows_profile", profile),
                            ("windows_package_proof", members), ("windows_live_readback", probe)):
            patcher = patch.object(op, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        standing = patch.object(op, "verified_release_consumer")
        standing.start()
        self.addCleanup(standing.stop)
        return profile, members, probe

    def _windows_fixture_dispatch_count(self, conn):
        return conn.execute(
            "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
            (self.job_id, op.DISPATCH_EVENT),
        ).fetchone()["n"]

    def test_windows_real_pg_dispatch_fence_and_receipt_settlement(self) -> None:
        profile, _, probe = self._windows_release_boundary_fixture()
        calls = []
        receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"

        def physical(_args, _profile, _members, root, *, apply, conn=None, release_job_id=None):
            calls.append(apply)
            with op.pg_connection(self.dsn, "fresh") as other:
                self.assertEqual(self._windows_fixture_dispatch_count(other), int(apply))
                with other.transaction():
                    available = other.execute(
                        "SELECT pg_try_advisory_xact_lock(%s) AS acquired", (op.ADMISSION_LOCK,),
                    ).fetchone()["acquired"]
                    self.assertEqual(available, not apply)
            if not apply:
                return {"effect": False, "fullCutoverAccepted": False}
            self.assertEqual(root, receipt)
            self.assertEqual(release_job_id, self.job_id)
            self.assertEqual(conn.info.transaction_status, op.psycopg.pq.TransactionStatus.INTRANS)
            preimage = {
                "schemaVersion": 1, "kind": "ordivon.windows-pg-same-service-preimage",
                "service": self.args.service, "image": profile["previousImagePath"],
                "account": profile["account"], "mode": "Manual", "pid": profile["previousPid"],
                "startTimeUtcTicks": profile["previousStartTicks"],
                "runtimeSha256": profile["previousBinarySha256"][7:],
                "launcherSha256": profile["previousLauncherSha256"][7:],
                "environmentSha256": profile["previousEnvironmentSha256"][7:],
                "candidateImage": probe["activeRuntimeImage"]["image"],
                "candidateManifestSha256": self.args.candidate_manifest_digest[7:],
                "sourceCommitClaim": self.args.commit,
            }
            observed = {
                "schemaVersion": 1, "kind": "ordivon.windows-pg-same-service-transition",
                "service": self.args.service, "account": profile["account"],
                "image": probe["activeRuntimeImage"]["image"], "mode": "Manual",
                "pid": probe["activeRuntimeImage"]["pid"], "originalMode": "Manual",
                "manifestSha256": self.args.candidate_manifest_digest[7:],
                "scmTransitionObserved": True, "fullCutoverAccepted": False,
                "consumerQualificationEvaluated": False, "ingressReopened": False,
            }
            op.DEPLOY["write_json_atomic"](root / "scm-preimage.json", preimage)
            op.DEPLOY["write_json_atomic"](root / "scm-observed.json", observed)
            return observed

        with patch.object(op, "windows_scm_update", side_effect=physical):
            result = op.apply_release(self.args)
            self.assertEqual(result["pgTerminal"], "succeeded")
            self.assertEqual(result["pgSourceEpoch"], self.epoch)
            self.assertEqual(calls, [False, True])
            self.assertEqual(self._windows_fixture_dispatch_count(self.db), 1)
            self.assertEqual(self.db.execute(
                "SELECT state FROM concurrency_reservations WHERE attempt_id=%s",
                (self.attempt_id,),
            ).fetchone()["state"], "released")
            saved = (receipt / "result.json").read_bytes()
            replay = op.apply_release(self.args)
            self.assertTrue(replay["replayed"])
            self.assertEqual((receipt / "result.json").read_bytes(), saved)
            self.assertEqual(calls, [False, True])
            # A changed physical receipt must fail even after successful
            # terminal settlement; it does not cause physical replay.
            native = json.loads((receipt / "scm-observed.json").read_bytes())
            native["pid"] += 1
            op.DEPLOY["write_json_atomic"](receipt / "scm-observed.json", native)
            with self.assertRaisesRegex(RuntimeError, "SCM transition does not match"):
                op.apply_release(self.args)
            self.assertEqual(calls, [False, True])

    def test_windows_package_rechecks_exact_signed_subject_manifest_and_files(self) -> None:
        import zipfile

        # Actual ZIP bytes and installed helper files, not a made-up proof.
        # The successful attestation path is intentionally not substituted.
        # This exercises the repeated byte checks and failed verifier path.
        root = self.work / "windows-package"
        root.mkdir()
        self.args.candidate_dir = root
        members = []
        for name in sorted(op._WINDOWS_PACKAGE_FILES):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
            members.append({"path": name, "size": path.stat().st_size,
                            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        self.args.candidate_manifest = root / "manifest.json"
        raw = json.dumps({"schemaVersion": 1, "kind": "ordivon.windows-pg-release",
                          "source": {"commit": self.args.commit},
                          "build": {"target": "x86_64-pc-windows-msvc"},
                          "files": members}).encode()
        self.args.candidate_manifest.write_bytes(raw)
        self.args.candidate_manifest_digest = op.digest(raw)
        archive = self.work / "fixture.zip"
        with zipfile.ZipFile(archive, "x") as package:
            for item in members:
                package.write(root / item["path"], item["path"])
            package.writestr("manifest.json", raw)
        operator = self.work / "trusted-operator"
        operator.mkdir()
        for name in (op._WINDOWS_OPERATOR, op._WINDOWS_PROVENANCE):
            (operator / Path(name).name).write_bytes((root / name).read_bytes())
        gh = Path("/usr/bin/true")
        profile = {"archive": str(archive), "archiveSha256": op.DEPLOY["sha256"](archive),
                   "operatorScript": str(operator / Path(op._WINDOWS_OPERATOR).name),
                   "gh": str(gh), "ghSha256": op.DEPLOY["sha256"](gh),
                   "sourceRef": "refs/tags/runtime-v0.2.0"}
        proof = op.windows_package_proof(self.args, profile, attest=False)
        self.assertEqual(set(proof), op._WINDOWS_PACKAGE_FILES)
        broker = root / "ordivon-windows-privileged-broker.exe"
        initial = broker.read_bytes()
        broker.write_bytes(b"wrong staged member")
        with self.assertRaisesRegex(RuntimeError, "staged package member differs"):
            op.windows_package_proof(self.args, profile, attest=False)
        broker.write_bytes(initial)
        helper = operator / Path(op._WINDOWS_PROVENANCE).name
        old = helper.read_bytes()
        helper.write_bytes(b"wrong trusted helper")
        with self.assertRaisesRegex(RuntimeError, "operator differs from signed release"):
            op.windows_package_proof(self.args, profile, attest=False)
        helper.write_bytes(old)
        # The real Git tag points to the exact commit; a failed verifier must
        # never authorize the physical path, even with valid file bytes.
        subprocess.run([str(self.args.git), "-C", str(self.repo), "tag", "runtime-v0.2.0"],
                       check=True, capture_output=True)
        actual_run = subprocess.run
        commands = []

        def failed_attestation(command, **kwargs):
            if command[0] == str(gh):
                commands.append(command)
                return subprocess.CompletedProcess(command, 1, b"", b"fixture verifier refusal")
            return actual_run(command, **kwargs)

        with patch.object(op.subprocess, "run", side_effect=failed_attestation):
            with self.assertRaisesRegex(RuntimeError, "attestation did not verify"):
                op.windows_package_proof(self.args, profile, attest=True)
        self.assertEqual(len(commands), 1)
        self.assertIn(self.args.commit, commands[0])
        self.assertIn("refs/tags/runtime-v0.2.0", commands[0])

    def test_windows_real_pg_failed_native_response_stays_unsettled(self) -> None:
        self._windows_release_boundary_fixture()
        calls = []

        def physical(_args, _profile, _members, _root, *, apply, **_kwargs):
            calls.append(apply)
            if apply:
                raise RuntimeError("fixture physical result unknown")
            return {"effect": False, "fullCutoverAccepted": False}

        with patch.object(op, "windows_scm_update", side_effect=physical):
            with self.assertRaisesRegex(RuntimeError, "independent reconciliation"):
                op.apply_release(self.args)
            receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"
            result = json.loads((receipt / "result.json").read_bytes())
            self.assertEqual(result["status"], "reconciliation_required")
            self.assertIsNone(self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                                              (self.job_id,)).fetchone()["resolution"])
            self.assertEqual(self.db.execute(
                "SELECT state FROM concurrency_reservations WHERE attempt_id=%s",
                (self.attempt_id,),
            ).fetchone()["state"], "active")
            self.assertEqual(self._windows_fixture_dispatch_count(self.db), 1)
            with self.assertRaisesRegex(RuntimeError, "RECONCILIATION_REQUIRED"):
                op.apply_release(self.args)
            self.assertEqual(calls, [False, True])

    def test_windows_real_pg_physical_flags_alone_never_grant_authority(self) -> None:
        self._windows_release_boundary_fixture()
        with patch.object(op, "windows_powershell") as command:
            with self.assertRaisesRegex(RuntimeError, "live PG cutover transaction"):
                op.windows_scm_update(self.args, {}, {}, self.args.receipt_root, apply=True)
            with self.assertRaisesRegex(RuntimeError, "independently committed dispatch"):
                with op.release_cutover_fence(self.db, self.args, self.job_id):
                    op.windows_scm_update(self.args, {}, {}, self.args.receipt_root,
                                          apply=True, conn=self.db, release_job_id=self.job_id)
            command.assert_not_called()
            self.assertEqual(self._windows_fixture_dispatch_count(self.db), 0)

    def test_windows_real_pg_wrong_platform_or_tool_count_refuses_before_dispatch(self) -> None:
        self._windows_release_boundary_fixture()
        with patch.object(op, "windows_scm_update") as physical:
            self.args.expected_tool_count += 1
            with self.assertRaisesRegex(RuntimeError, "Tool count differs"):
                op.apply_release(self.args)
            self.args.expected_tool_count -= 1
            row = self.db.execute("SELECT execution_plan_json FROM jobs WHERE job_id=%s",
                                  (self.job_id,)).fetchone()
            plan = json.loads(row["execution_plan_json"])
            plan["executionTarget"] = "local_linux"
            encoded = op.canonical_json(plan)
            self.db.execute("UPDATE jobs SET execution_plan_json=%s,execution_plan_digest=%s WHERE job_id=%s",
                            (encoded, op.digest(encoded.encode()), self.job_id))
            with self.assertRaisesRegex(RuntimeError, "not Windows-native"):
                op.apply_release(self.args)
            physical.assert_not_called()
            self.assertEqual(self._windows_fixture_dispatch_count(self.db), 0)

    def test_release_drain_preserves_orphaned_reservation(self) -> None:
        """A resolved orphan is not a quiescent Job while its reservation is held."""
        seeded = []
        try:
            with self.db.transaction():
                for state, reservation_state in (
                    ("orphaned", "held_orphaned"), ("succeeded", "released"),
                ):
                    job = "job-test-drain-" + uuid.uuid4().hex
                    attempt = "attempt-test-drain-" + uuid.uuid4().hex
                    seeded.append((job, attempt))
                    self.db.execute(
                        "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,"
                        "operation_digest,workspace_id,workspace_snapshot_json,"
                        "execution_plan_json,execution_plan_digest,created_at_ms,"
                        "desired_state,resolution,current_attempt_id) "
                        "SELECT %s,principal,%s,request_digest,operation_digest,workspace_id,"
                        "'{}',execution_plan_json,execution_plan_digest,created_at_ms,"
                        "'run',%s,NULL FROM jobs WHERE job_id=%s",
                        (job, job, state, self.job_id),
                    )
                    self.db.execute(
                        "INSERT INTO attempts(attempt_id,job_id,attempt_number,state,"
                        "termination_intent,launch_token_digest,bundle_path,unit_name,"
                        "created_at_ms,finished_at_ms) "
                        "VALUES(%s,%s,1,%s,'natural',%s,%s,%s,123,124)",
                        (attempt, job, state, "sha256:" + "e" * 64,
                         str(self.work / attempt), attempt + ".service"),
                    )
                    self.db.execute(
                        "INSERT INTO concurrency_reservations(reservation_id,attempt_id,"
                        "global_limit,state,acquired_at_ms,state_observed_at_ms,released_at_ms) "
                        "VALUES(%s,%s,1,%s,123,124,%s)",
                        ("reservation-" + uuid.uuid4().hex, attempt, reservation_state,
                         124 if reservation_state == "released" else None),
                    )
            held_job, held_attempt = seeded[0]
            self.assertEqual(op.active_executions(self.db, self.job_id), [held_job])
            self.args.drain_seconds = 0.3
            calls = []
            with patch.dict(op.DEPLOY, {"run": lambda command: calls.append(command)}), \
                 patch.object(op, "verified_release_consumer"):
                with self.assertRaisesRegex(RuntimeError, "PG execution drain timed out"):
                    op.apply_release(self.args)
            self.assertEqual(calls, [], "held orphan must prevent service stop")
            self.assertEqual((self.install / "ordivon-runtime-pg").read_bytes(),
                             b"old-pg-runtime")
            self.assertEqual((self.install / "ordivon-runtime-runner").read_bytes(),
                             b"old-runner")
            self.assertEqual(self.db.execute(
                "SELECT state FROM concurrency_reservations WHERE attempt_id=%s",
                (held_attempt,),
            ).fetchone()["state"], "held_orphaned")
            self.assertEqual(self.db.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
                (self.job_id, op.DISPATCH_EVENT),
            ).fetchone()["n"], 1)
            self.assertEqual(self.db.execute(
                "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,),
            ).fetchone()["resolution"], "failed")
            receipt = json.loads(
                (self.args.receipt_root / f"effect-{self.args.effect_id}" /
                 "result.json").read_text()
            )
            self.assertEqual(receipt["status"], "not_committed")
            self.assertFalse(receipt.get("preDispatchNoPhysicalEffect", False))
        finally:
            for job, attempt in seeded:
                self.db.execute("DELETE FROM concurrency_reservations WHERE attempt_id=%s",
                                (attempt,))
                self.db.execute("DELETE FROM attempts WHERE attempt_id=%s", (attempt,))
                self.db.execute("DELETE FROM jobs WHERE job_id=%s", (job,))

    def test_native_package_binding_preserves_prepared_manifest_and_new_output(self) -> None:
        source = self.repo / "scripts/mcp_probe.py"
        source.parent.mkdir()
        source.write_bytes(b"probe from Git\n")
        git = [binary("git"), "-C", str(self.repo)]
        subprocess.run([*git, "add", "scripts/mcp_probe.py"], check=True)
        subprocess.run([*git, "-c", "user.name=Test", "-c", "user.email=test@local.invalid",
                        "commit", "-qm", "probe source"], check=True)
        commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        self.manifest.write_text(json.dumps({**json.loads(self.manifest.read_bytes()), "commit": commit}))
        source.write_bytes(b"uncommitted")
        previous = self.work / "previous.pkg.tar.zst"
        candidate = self.work / "next.pkg.tar.zst"
        previous.write_bytes(b"archive commitment fixture: previous")
        candidate.write_bytes(b"archive commitment fixture: next")
        before = self.manifest.read_bytes()
        output = self.work / "native-candidate.json"
        args = Namespace(**{**vars(self.args), "commit": commit, "prepared_manifest": self.manifest,
                           "prepared_manifest_digest": op.digest(before),
                           "candidate_manifest": output,
                           "native_package": [(op.NATIVE_PAYLOAD, str(previous), str(candidate))]})
        result = op.DEPLOY["bind_native_package_manifest"](args)
        self.assertEqual(self.manifest.read_bytes(), before)
        bound = json.loads(output.read_bytes())
        self.assertEqual({k: v for k, v in bound.items() if k != "nativePackages"}, json.loads(before))
        self.assertEqual(result["nativePackages"][0]["previous"]["digest"], op.DEPLOY["sha256"](previous))
        self.assertEqual(result["nativePackages"][0]["candidate"]["digest"], op.DEPLOY["sha256"](candidate))
        support = result["nativePackages"][0]["support"]
        self.assertEqual(support["sourceSha256"], op.digest(b"probe from Git\n"))
        self.assertEqual(support["sourcePath"], "scripts/mcp_probe.py")
        output_bytes = output.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "new immutable output"):
            op.DEPLOY["bind_native_package_manifest"](args)
        self.assertEqual(output.read_bytes(), output_bytes)

    def test_package_commitment_without_provenance_never_dispatches(self) -> None:
        plan = [{"name": op.NATIVE_PAYLOAD, "previous": {}, "candidate": {},
                 "oldVersion": "1", "newVersion": "2"}]
        with patch.object(op, "native_package_plan", return_value=plan), (
            patch.object(op, "dispatch_claim", side_effect=AssertionError("unverified dispatch"))
        ), patch.object(op, "verified_release_consumer"):
            result = op.apply_release(self.args)
        self.assertEqual(result["status"], "not_committed")
        self.assertTrue(result["preDispatchNoPhysicalEffect"])
        self.assertEqual(self.db.execute(
            "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
            (self.job_id, op.DISPATCH_EVENT),
        ).fetchone()["n"], 0)
        self.assertEqual((self.install / "ordivon-runtime-pg").read_bytes(), b"old-pg-runtime")

    def test_package_authority_routes_existing_effect_and_replay(self) -> None:
        names = ("ordivon-runtime-pg", "ordivon-runtime-runner")
        plan = [{"name": op.NATIVE_PAYLOAD, "previous": {}, "candidate": {},
                 "oldVersion": "1", "newVersion": "2"}]
        transactions = []
        def native_backend(value, *, previous=False):
            self.assertEqual(value, plan)
            transactions.append(previous)
            for name in names:
                self.assertFalse((self.install / (name + ".next")).exists())
                (self.install / name).write_bytes((self.candidate / name).read_bytes())
        calls = []
        with patch.object(op, "native_package_plan", return_value=plan), \
             patch.object(op, "verify_package_attestations") as verified, \
             patch.object(op, "apply_native_packages", side_effect=native_backend), \
             patch.object(op, "pg_mcp_readiness", return_value={
                 "toolCount": 20, "toolCatalogDigest": "sha256:" + "f"*64,
             }), patch.dict(op.DEPLOY, {
                 "run": lambda cmd: calls.append(tuple(cmd)),
                 "require_unmanaged_artifacts": lambda *_a: self.fail("direct writer selected"),
             }), patch.object(op, "verified_release_consumer"):
            result = op.apply_release(self.args)
            self.assertEqual(result["status"], "deployed")
            self.assertEqual(result["pgTerminal"], "succeeded")
            self.assertEqual(result["nativePackages"], plan)
            self.assertTrue(op.apply_release(self.args)["replayed"])
        verified.assert_called_once_with(self.args, self.args.candidate_manifest_digest)
        self.assertEqual(transactions, [False])
        self.assertEqual(len(calls), 2)

    def test_package_authority_rollback_uses_same_native_backend(self) -> None:
        names = ("ordivon-runtime-pg", "ordivon-runtime-runner")
        old = {name: (self.install / name).read_bytes() for name in names}
        plan = [{"name": op.NATIVE_PAYLOAD, "previous": {}, "candidate": {},
                 "oldVersion": "1", "newVersion": "2"}]
        transactions = []
        def native_backend(value, *, previous=False):
            self.assertEqual(value, plan)
            transactions.append(previous)
            for name in names:
                self.assertFalse((self.install / (name + ".next")).exists())
                (self.install / name).write_bytes(old[name] if previous else
                                                  (self.candidate / name).read_bytes())
        def readiness(_args, *, previous_image=False):
            if not previous_image:
                raise RuntimeError("new native package failed readiness")
            return {"toolCount": 20, "toolCatalogDigest": "sha256:" + "f"*64}
        with patch.object(op, "native_package_plan", return_value=plan), \
             patch.object(op, "verify_package_attestations") as verified, \
             patch.object(op, "apply_native_packages", side_effect=native_backend), \
             patch.object(op, "pg_mcp_readiness", side_effect=readiness), \
             patch.dict(op.DEPLOY, {
                 "run": lambda cmd: None,
                 "restore_previous": lambda *_a, **_kw: self.fail("direct rollback selected"),
             }), patch.object(op, "verified_release_consumer"):
            with self.assertRaisesRegex(RuntimeError, "rolled_back"):
                op.apply_release(self.args)
        verified.assert_called_once_with(self.args, self.args.candidate_manifest_digest)
        self.assertEqual(transactions, [False, True])
        self.assertEqual({n: (self.install / n).read_bytes() for n in names}, old)
        result = json.loads((self.args.receipt_root / f"effect-{self.args.effect_id}" /
                             "result.json").read_text())
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual(self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                                        (self.job_id,)).fetchone()["resolution"], "failed")

    def test_pg_reclaimer_helper_installs_with_native_pair_and_receipt(self) -> None:
        """The same PG ReleaseEffect must own every installed consumer byte."""
        self.args.include_pg_reclaimer = True
        calls = []
        with patch.object(op, "pg_mcp_readiness", return_value={
            "toolCount": 20, "toolCatalogDigest": "sha256:" + "f" * 64,
        }), patch.dict(op.DEPLOY, {"run": lambda command: calls.append(tuple(command))}), (
            patch.object(op, "verified_release_consumer")
        ):
            result = op.apply_release(self.args)
            self.assertEqual(result["status"], "deployed")
            self.assertEqual(result["pgTerminal"], "succeeded")
            self.assertEqual((self.install / "ordivon-runtime-pg-reclaim").read_bytes(),
                             b"new-qualified-pg-reclaimer")
            self.assertEqual((self.install / "ordivon-runtime-pg").read_bytes(),
                             b"new-pg-runtime")
            self.assertEqual((self.install / "ordivon-runtime-runner").read_bytes(),
                             b"new-runner")
            self.assertEqual(len(calls), 2)
            receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"
            previous = json.loads((receipt / "manifest.json").read_text())
            self.assertEqual(
                {record["name"] for record in previous["previous"]},
                {"ordivon-runtime-pg", "ordivon-runtime-runner",
                 "ordivon-runtime-pg-reclaim"},
            )
            self.assertEqual((receipt / "previous" /
                              "ordivon-runtime-pg-reclaim").read_bytes(),
                             b"old-qualified-pg-reclaimer")
            self.assertEqual(
                {record["name"] for record in result["installed"]},
                {"ordivon-runtime-pg", "ordivon-runtime-runner",
                 "ordivon-runtime-pg-reclaim"},
            )
            replay = op.apply_release(self.args)
            self.assertTrue(replay["replayed"])
            self.assertEqual(len(calls), 2, "receipt replay must not reinstall helper")

    def test_pg_reclaimer_helper_rolls_back_with_native_pair(self) -> None:
        """Systemd start failure must roll back the helper, not just binaries."""
        self.args.include_pg_reclaimer = True
        calls = []

        def failed_start(command):
            calls.append(tuple(command))
            if command[-2:] == ["start", self.args.service]:
                raise RuntimeError("injected start failure")

        def restore(previous, install_dir, records, systemctl, service, env_file, wait_seconds, *, readiness_probe=None):
            self.assertEqual(
                {item["name"] for item in records},
                {"ordivon-runtime-pg", "ordivon-runtime-runner",
                 "ordivon-runtime-pg-reclaim"},
            )
            for item in records:
                op.DEPLOY["atomic_copy"](
                    previous / item["name"], install_dir / item["name"],
                    mode=item["mode"],
                )
            return {"serviceActive": True, "probe": {"recovered": True}}

        with patch.dict(op.DEPLOY, {
            "run": failed_start,
            "restore_previous": restore,
        }):
            with self.assertRaisesRegex(RuntimeError, "rolled_back"):
                op.apply_release(self.args)
        self.assertEqual((self.install / "ordivon-runtime-pg-reclaim").read_bytes(),
                         b"old-qualified-pg-reclaimer")
        self.assertEqual((self.install / "ordivon-runtime-pg").read_bytes(),
                         b"old-pg-runtime")
        self.assertEqual((self.install / "ordivon-runtime-runner").read_bytes(),
                         b"old-runner")
        self.assertEqual(len(calls), 2)
        receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"
        result = json.loads((receipt / "result.json").read_text())
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual(
            self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                            (self.job_id,)).fetchone()["resolution"], "failed",
        )

    def test_pg_lifecycle_bundle_installs_and_replays(self) -> None:
        names = {"ordivon-runtime-pg", "ordivon-runtime-runner",
                 "ordivon-runtime-pg-reclaim", "ordivon-runtime-pg-buildcache-evict"}
        calls = []
        old = {name: (self.install/name).read_bytes() for name in names}
        with patch.object(op, "pg_mcp_readiness", return_value={
            "toolCount": 20, "toolCatalogDigest": "sha256:" + "f" * 64,
        }), patch.dict(op.DEPLOY, {"run": lambda command: calls.append(tuple(command))}), (
            patch.object(op, "verified_release_consumer")
        ):
            result = op.apply_release(self.args)
            self.assertEqual(result["status"], "deployed")
            self.assertEqual(result["pgTerminal"], "succeeded")
            self.assertEqual({record["name"] for record in result["installed"]}, names)
            receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"
            for name in names:
                self.assertEqual((self.install/name).read_bytes(),
                                 (self.candidate/name).read_bytes())
                self.assertEqual((receipt/"previous"/name).read_bytes(), old[name])
            replay = op.apply_release(self.args)
            self.assertTrue(replay["replayed"])
            self.assertEqual(len(calls), 2)

    def test_pg_lifecycle_bundle_rolls_back(self) -> None:
        names = {"ordivon-runtime-pg", "ordivon-runtime-runner",
                 "ordivon-runtime-pg-reclaim", "ordivon-runtime-pg-buildcache-evict"}
        old = {name: (self.install/name).read_bytes() for name in names}
        calls = []

        def fail_start(command):
            calls.append(tuple(command))
            if command[-2:] == ["start", self.args.service]:
                raise RuntimeError("injected start failure")

        def restore(previous, install_dir, records, systemctl, service, env_file,
                    wait_seconds, *, readiness_probe=None):
            self.assertEqual({record["name"] for record in records}, names)
            for record in records:
                op.DEPLOY["atomic_copy"](previous/record["name"],
                                        install_dir/record["name"], mode=record["mode"])
            return {"serviceActive": True, "probe": {"recovered": True}}

        with patch.dict(op.DEPLOY, {"run": fail_start, "restore_previous": restore}):
            with self.assertRaisesRegex(RuntimeError, "rolled_back"):
                op.apply_release(self.args)
        self.assertEqual({name: (self.install/name).read_bytes() for name in names}, old)
        self.assertEqual(len(calls), 2)
        receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"
        self.assertEqual(json.loads((receipt/"result.json").read_text())["status"],
                         "rolled_back")
        self.assertEqual(
            self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                            (self.job_id,)).fetchone()["resolution"], "failed"
        )

    def test_first_cache_pressure_payload_installs_and_replays(self) -> None:
        old = {p.name: (p.read_bytes(), p.stat().st_mode & 0o777) for p in self.install.iterdir()}
        specs = op.DEPLOY["release_artifact_specs"](self.args)
        names = {x["name"] for x in specs}
        absent = names - old.keys()
        self.assertTrue(absent)
        with patch.object(op, "qualified_cache_pressure_binding"), patch.object(
            op, "CACHE_PRESSURE_LOCK", self.work/"cycle.lock"
        ), patch.object(op, "pg_mcp_readiness", return_value={
            "toolCount": 20, "toolCatalogDigest": "sha256:"+"f"*64,
        }), patch.object(op, "verified_release_consumer"), patch.dict(
            op.DEPLOY, {"run": lambda cmd: self.calls.append(tuple(cmd))}
        ):
            result = op.apply_release(self.args)
            self.assertEqual(result["pgTerminal"], "succeeded")
            receipt = self.args.receipt_root/f"effect-{self.args.effect_id}"
            baseline = json.loads((receipt/"manifest.json").read_text())["previous"]
            records = {r["name"]: r for r in baseline}
            self.assertEqual(set(records), names)
            self.assertEqual({n for n,r in records.items() if not r["present"]}, absent)
            self.assertEqual({p.name for p in (receipt/"previous").iterdir()}, set(old))
            for name in absent:
                self.assertEqual(set(records[name]), {"name", "kind", "present"})
            for name, (data,mode) in old.items():
                self.assertEqual((receipt/"previous"/name).read_bytes(), data)
                self.assertEqual(records[name]["mode"], mode)
            for spec in specs:
                self.assertEqual((self.install/spec["name"]).read_bytes(),
                                 (self.candidate/spec["name"]).read_bytes())
            replay = op.apply_release(self.args)
            self.assertTrue(replay["replayed"])
            self.assertEqual(len(self.calls), 2)
        print("FIRST_PRESSURE_PROFILE_MIXED_PREIMAGE_INSTALL_PASS", flush=True)

    def test_first_cache_pressure_payload_rolls_back_exact_absence(self) -> None:
        old = {p.name: (p.read_bytes(), p.stat().st_mode & 0o777) for p in self.install.iterdir()}
        names = {x["name"] for x in op.DEPLOY["release_artifact_specs"](self.args)}
        absent = names - old.keys()
        restore = op.DEPLOY["restore_previous"]
        real_run = restore.__globals__["run"]
        starts = 0

        def physical(cmd, **kwargs):
            nonlocal starts
            if cmd[0] != str(self.args.systemctl):
                return real_run(cmd, **kwargs)
            self.calls.append(tuple(cmd))
            if cmd[-2:] == ["start", self.args.service]:
                starts += 1
                if starts == 1:
                    self.assertTrue(all((self.install/name).is_file() for name in names))
                    raise RuntimeError("injected candidate start failure")

        def native_ready(*_args, **kwargs):
            self.assertTrue(kwargs["previous_image"])
            self.assertEqual({p.name for p in self.install.iterdir()}, set(old))
            for name, (data,mode) in old.items():
                self.assertEqual((self.install/name).read_bytes(), data)
                self.assertEqual((self.install/name).stat().st_mode & 0o777, mode)
            return {"toolCount": 19, "toolCatalogDigest": "sha256:"+"e"*64}

        def wait_ready(*_args, **kwargs):
            return kwargs["readiness_probe"](0.25)

        with patch.object(op, "qualified_cache_pressure_binding"), patch.object(
            op, "CACHE_PRESSURE_LOCK", self.work/"cycle.lock"
        ), patch.object(op, "pg_mcp_readiness", side_effect=native_ready), patch.dict(
            op.DEPLOY, {"run": physical}
        ), patch.dict(restore.__globals__, {"run": physical, "wait_for_service_mcp_ready": wait_ready}):
            with self.assertRaisesRegex(RuntimeError, "rolled_back"):
                op.apply_release(self.args)
        self.assertEqual(starts, 2)
        self.assertEqual({p.name for p in self.install.iterdir()}, set(old))
        receipt = self.args.receipt_root/f"effect-{self.args.effect_id}"
        result = json.loads((receipt/"result.json").read_text())
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual(set(result["rollback"]["removedArtifacts"]), absent)
        self.assertEqual(self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                                        (self.job_id,)).fetchone()["resolution"], "failed")
        print("FIRST_PRESSURE_PROFILE_EXACT_ABSENCE_ROLLBACK_PASS", flush=True)

    def test_first_cache_pressure_payload_refuses_unknown_cutover(self) -> None:
        name = "ordivon-runtime-pg-cache-pressure"
        target = self.install/name
        self.assertFalse(target.exists())
        spec = next(x for x in op.DEPLOY["release_artifact_specs"](self.args) if x["name"] == name)
        # Neither a dangling symlink nor a directory is an absent preimage.
        target.symlink_to(self.work/"not-present")
        with self.assertRaisesRegex(RuntimeError, "missing/unsafe"):
            op.observe_artifact_preimage(self.install, spec, op.first_install_artifacts(self.args))
        target.unlink()
        target.mkdir()
        with self.assertRaisesRegex(RuntimeError, "missing/unsafe"):
            op.observe_artifact_preimage(self.install, spec, op.first_install_artifacts(self.args))
        target.rmdir()

        def external_write(cmd):
            self.calls.append(tuple(cmd))
            if cmd[-2:] == ["start", self.args.service]:
                target.write_bytes(b"external unique content")
                raise RuntimeError("injected start failure with unexpected content")

        with patch.object(op, "qualified_cache_pressure_binding"), patch.object(
            op, "CACHE_PRESSURE_LOCK", self.work/"cycle.lock"
        ), patch.dict(op.DEPLOY, {"run": external_write}), patch.object(
            op, "pg_mcp_readiness"
        ) as readiness:
            with self.assertRaisesRegex(RuntimeError, "reconciliation_required"):
                op.apply_release(self.args)
            readiness.assert_not_called()
        self.assertEqual(target.read_bytes(), b"external unique content")
        self.assertIsNone(self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                                         (self.job_id,)).fetchone()["resolution"])
        self.assertEqual(len(self.calls), 2)
        print("FIRST_PRESSURE_PROFILE_UNKNOWN_CUTOVER_PRESERVED_PASS", flush=True)

    def test_pg_reclaimer_helper_candidate_digest_fails_before_dispatch(self) -> None:
        """A changed helper cannot borrow an older two-binary ReleaseEffect."""
        self.args.include_pg_reclaimer = True
        (self.candidate / "ordivon-runtime-pg-reclaim").write_bytes(
            b"candidate-changed-after-manifest"
        )
        with patch.object(op, "verified_release_consumer") as consumer:
            result = op.apply_release(self.args)
        consumer.assert_called_once()
        self.assertEqual(result["status"], "not_committed")
        self.assertEqual(result["pgTerminal"], "failed")
        self.assertIn("release artifact", result["deploymentError"])
        self.assertEqual((self.install / "ordivon-runtime-pg-reclaim").read_bytes(),
                         b"old-qualified-pg-reclaimer")
        receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"
        self.assertTrue((receipt / "result.json").is_file())
        self.assertEqual(self.db.execute(
            "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,)
        ).fetchone()["resolution"], "failed")
        self.assertEqual(self.db.execute(
            "SELECT state FROM concurrency_reservations WHERE attempt_id=%s",
            (self.attempt_id,)
        ).fetchone()["state"], "released")
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s "
                "AND event_type=%s", (self.job_id, op.DISPATCH_EVENT),
            ).fetchone()["n"], 0,
        )

    def test_release_exactly_once_and_terminal_receipt(self) -> None:
        def run(args):
            self.calls.append(tuple(args))
        with patch.object(op,"pg_mcp_readiness",return_value={
            "toolCount":20,"toolCatalogDigest":"sha256:"+"f"*64,
        }),patch.dict(op.DEPLOY, {"run":run}),\
             patch.object(op,"verified_release_consumer") as consumer:
            result=op.apply_release(self.args)
            self.assertEqual(result["status"],"deployed")
            self.assertEqual(result["pgTerminal"],"succeeded")
            path=self.args.receipt_root/f"effect-{self.args.effect_id}"/"result.json"
            self.assertEqual(result["resultDigest"],op.digest(path.read_bytes()))
            self.assertNotIn("replayed",result)
            self.assertEqual((self.install/"ordivon-runtime-pg").read_bytes(),b"new-pg-runtime")
            self.assertEqual(len(self.calls),2)
            replay=op.apply_release(self.args)
            self.assertTrue(replay["replayed"])
            self.assertEqual(replay["pgTerminal"],"succeeded")
            self.assertEqual(len(self.calls),2,
                             "exact release replay cannot invoke systemd again")
            # Even after a real terminal PG receipt, a forged partial native
            # profile must not bypass Runner qualification on replay.
            partial = Namespace(**vars(self.args))
            partial.binaries = ["ordivon-runtime-pg"]
            with patch.object(op, "pg_connection") as connect:
                with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                    op.apply_release(partial)
                connect.assert_not_called()
            self.assertEqual(len(self.calls),2, "rejected replay must not touch systemd")
            # Do not requalify the physical effect just to replay its exact
            # previously terminal admission after operator revocation.
            self.db.execute(
                "UPDATE _stage_control SET promotion_allowed=false WHERE id='release'"
            )
            try:
                revoked_replay=op.apply_release(self.args)
                self.assertTrue(revoked_replay["replayed"])
                self.assertEqual(len(self.calls),2)
                self.assertEqual(consumer.call_count,3)
            finally:
                self.db.execute(
                    "UPDATE _stage_control SET promotion_allowed=true WHERE id='release'"
                )
        self.assertEqual(
            self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                            (self.job_id,)).fetchone()["resolution"],"succeeded")
        self.assertEqual(
            self.db.execute("SELECT state FROM concurrency_reservations WHERE attempt_id=%s",
                            (self.attempt_id,)).fetchone()["state"],"released")
        self.assertEqual(
            self.db.execute("SELECT count(*) AS n FROM job_events WHERE job_id=%s "
                            "AND event_type=%s",(self.job_id,op.DISPATCH_EVENT)
                            ).fetchone()["n"],1)

    def test_candidate_drift_during_staging_never_publishes_unapproved_bytes(self) -> None:
        copy = op.DEPLOY["atomic_copy"]
        name = "ordivon-runtime-pg"
        def drift(source, destination, *, mode=0o755):
            if destination == self.install / (name + ".next"):
                source.write_bytes(b"unapproved-drift")
            return copy(source, destination, mode=mode)
        with patch.dict(op.DEPLOY, {"atomic_copy": drift, "run": lambda cmd: None}), patch.object(
            op, "pg_mcp_readiness", return_value={
                "toolCount": 20, "toolCatalogDigest": "sha256:" + "f" * 64,
            },
        ), patch.object(op, "verified_release_consumer"):
            with self.assertRaises(RuntimeError):
                op.apply_release(self.args)
        self.assertEqual((self.install / name).read_bytes(), b"old-pg-runtime")
        self.assertNotEqual(self.db.execute(
            "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,),
        ).fetchone()["resolution"], "succeeded")

    def test_settlement_rejects_matching_drifted_files_and_receipt(self) -> None:
        with op.pg_connection(self.dsn, "fresh") as conn:
            _, bound = op.dispatch_claim(conn, self.args)
        request = op.effect_request(self.args, bound)
        receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"
        receipt.mkdir()
        for spec in op.DEPLOY["release_artifact_specs"](self.args):
            name = spec["name"]
            (self.candidate / name).write_bytes(b"unapproved-" + name.encode())
            op.DEPLOY["atomic_copy"](
                self.candidate / name, self.install / name, mode=spec["mode"],
            )
        op.DEPLOY["write_json_atomic"](receipt / "effect-request.json", request)
        op.DEPLOY["write_json_atomic"](receipt / "result.json", {
            "schemaVersion": 2, "status": "deployed", "commit": self.args.commit,
            "serviceActive": True,
            "probe": {"toolCount": 20, "toolCatalogDigest": "sha256:" + "f" * 64},
            "installed": [
                op.DEPLOY["artifact_description"](self.install / spec["name"], spec)
                for spec in op.DEPLOY["release_artifact_specs"](self.args)
            ],
            "releaseEffect": request,
        })
        with patch.object(op, "pg_mcp_readiness", return_value={
            "toolCount": 20, "toolCatalogDigest": "sha256:" + "f" * 64,
        }), patch.object(op, "verified_release_consumer"):
            with self.assertRaisesRegex(RuntimeError, "differ from candidate"):
                op.apply_release(self.args)
        self.assertIsNone(self.db.execute(
            "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,),
        ).fetchone()["resolution"])

    def test_late_candidate_drift_does_not_invalidate_correct_installed_bytes(self) -> None:
        def run(cmd):
            if cmd[-2:] == ["start", self.args.service]:
                (self.candidate / "ordivon-runtime-pg").write_bytes(b"late-drift")
        with patch.dict(op.DEPLOY, {"run": run}), patch.object(
            op, "pg_mcp_readiness", return_value={
                "toolCount": 20, "toolCatalogDigest": "sha256:" + "f" * 64,
            },
        ), patch.object(op, "verified_release_consumer"):
            result = op.apply_release(self.args)
        self.assertEqual(result["pgTerminal"], "succeeded")
        self.assertEqual((self.install / "ordivon-runtime-pg").read_bytes(), b"new-pg-runtime")

    def test_drain_preimage_drift_never_stops_or_overwrites_service(self) -> None:
        original_active = op.active_executions
        name = "ordivon-runtime-pg"
        def drift(conn, job_id):
            (self.install / name).write_bytes(b"external-new-preimage")
            return original_active(conn, job_id)
        with patch.object(op, "active_executions", side_effect=drift), patch.dict(
            op.DEPLOY, {"run": lambda cmd: self.calls.append(tuple(cmd))},
        ), patch.object(op, "pg_mcp_readiness", return_value={
            "toolCount": 20, "toolCatalogDigest": "sha256:" + "f" * 64,
        }), patch.object(op, "verified_release_consumer"):
            with self.assertRaisesRegex(RuntimeError, "preimage"):
                op.apply_release(self.args)
        self.assertEqual(self.calls, [])
        self.assertEqual((self.install / name).read_bytes(), b"external-new-preimage")

    def test_post_stop_preimage_drift_holds_without_unqualified_restart(self) -> None:
        name = "ordivon-runtime-pg"
        def run(cmd):
            self.calls.append(tuple(cmd))
            if cmd[-2:] == ["stop", self.args.service]:
                (self.install / name).write_bytes(b"external-post-stop")
        with patch.dict(op.DEPLOY, {"run": run}), patch.object(
            op, "pg_mcp_readiness", return_value={
                "toolCount": 20, "toolCatalogDigest": "sha256:" + "f" * 64,
            },
        ), patch.object(op, "verified_release_consumer"):
            with self.assertRaisesRegex(RuntimeError, "reconciliation_required"):
                op.apply_release(self.args)
        self.assertEqual([cmd[-2] for cmd in self.calls], ["stop"])
        self.assertEqual((self.install / name).read_bytes(), b"external-post-stop")
        self.assertIsNone(self.db.execute(
            "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,),
        ).fetchone()["resolution"])

    def test_stop_response_loss_requires_reconciliation_not_terminal_failure(self) -> None:
        def run(cmd):
            self.calls.append(tuple(cmd))
            if cmd[-2:] == ["stop", self.args.service]:
                raise RuntimeError("injected uncertain stop response")

        with patch.dict(op.DEPLOY, {"run": run}), patch.object(
            op, "verified_release_consumer"
        ):
            with self.assertRaisesRegex(RuntimeError, "reconciliation_required"):
                op.apply_release(self.args)
        result = json.loads((self.args.receipt_root /
                             f"effect-{self.args.effect_id}" / "result.json").read_text())
        self.assertEqual(result["status"], "reconciliation_required")
        self.assertEqual([cmd[-2] for cmd in self.calls], ["stop"])
        self.assertIsNone(self.db.execute(
            "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,),
        ).fetchone()["resolution"])

    def test_pre_replace_recovery_requires_old_image_readiness(self) -> None:
        original_active = op.active_executions
        def active(conn, job_id):
            if self.calls:
                raise RuntimeError("injected post-stop observation failure")
            return original_active(conn, job_id)

        with patch.dict(op.DEPLOY, {"run": lambda cmd: self.calls.append(tuple(cmd))}), \
             patch.object(op, "active_executions", side_effect=active), \
             patch.object(op, "pg_mcp_readiness", side_effect=RuntimeError("old image not ready")) as probe, \
             patch.object(op, "verified_release_consumer"):
            with self.assertRaisesRegex(RuntimeError, "reconciliation_required"):
                op.apply_release(self.args)
        probe.assert_called_once_with(self.args, previous_image=True)
        self.assertEqual([cmd[-2] for cmd in self.calls], ["stop", "start"])
        self.assertIsNone(self.db.execute(
            "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,),
        ).fetchone()["resolution"])

    def test_pre_replace_recovery_accepts_verified_old_image(self) -> None:
        self.assert_pre_replace_recovery_accepts_verified_old_image()

    def test_first_cache_pressure_payload_pre_replace_recovery(self) -> None:
        before = {p.name: (p.read_bytes(), p.stat().st_mode & 0o777)
                  for p in self.install.iterdir()}
        specs = op.DEPLOY["release_artifact_specs"](self.args)
        self.assertTrue({x["name"] for x in specs} - before.keys())
        with patch.object(op, "qualified_cache_pressure_binding"), patch.object(
            op, "CACHE_PRESSURE_LOCK", self.work/"cycle.lock"
        ):
            self.assert_pre_replace_recovery_accepts_verified_old_image()
        self.assertEqual(
            {p.name: (p.read_bytes(), p.stat().st_mode & 0o777)
             for p in self.install.iterdir()}, before,
        )

    def assert_pre_replace_recovery_accepts_verified_old_image(self) -> None:
        original_active = op.active_executions
        def active(conn, job_id):
            if self.calls:
                raise RuntimeError("injected post-stop observation failure")
            return original_active(conn, job_id)

        with patch.dict(op.DEPLOY, {"run": lambda cmd: self.calls.append(tuple(cmd))}), \
             patch.object(op, "active_executions", side_effect=active), \
             patch.object(op, "pg_mcp_readiness", return_value={"toolCount": 20}) as probe, \
             patch.object(op, "verified_release_consumer"):
            with self.assertRaisesRegex(RuntimeError, "not_committed"):
                op.apply_release(self.args)
        probe.assert_called_once_with(self.args, previous_image=True)
        self.assertEqual([cmd[-2] for cmd in self.calls], ["stop", "start"])
        self.assertEqual((self.install / "ordivon-runtime-pg").read_bytes(), b"old-pg-runtime")
        result = json.loads((self.args.receipt_root /
                             f"effect-{self.args.effect_id}" / "result.json").read_text())
        self.assertEqual(result["status"], "not_committed")
        self.assertEqual(result["rollback"]["probe"]["toolCount"], 20)

    def test_systemd_start_failure_restores_preimage_and_terminal_failure(self) -> None:
        calls=[]
        def failed_start(cmd):
            calls.append(tuple(cmd))
            if cmd[-2:]==["start",self.args.service]:
                raise RuntimeError("injected systemd start failure")
        def restore(previous,install_dir,records,systemctl,service,env_file,wait_seconds,*,readiness_probe=None):
            for record in records:
                op.DEPLOY["atomic_copy"](
                    previous/record["name"], install_dir/record["name"],
                    mode=record["mode"],
                )
            self.assertTrue(callable(readiness_probe))
            return {"serviceActive":True,"probe":{"recovered":True}}
        with patch.dict(op.DEPLOY,{
            "run":failed_start,
            "restore_previous":restore,
        }):
            with self.assertRaisesRegex(RuntimeError,"rolled_back"):
                op.apply_release(self.args)
        self.assertEqual((self.install/"ordivon-runtime-pg").read_bytes(),
                         b"old-pg-runtime")
        result=json.loads((self.args.receipt_root/
             f"effect-{self.args.effect_id}"/"result.json").read_text())
        self.assertEqual(result["status"],"rolled_back")
        self.assertEqual(
            self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                            (self.job_id,)).fetchone()["resolution"],"failed")
        self.assertEqual(len(calls),2)

    def test_atomic_replace_failure_is_not_marked_not_committed(self) -> None:
        original_replace=op.os.replace
        def fail_one(source,target):
            if str(target)==str(self.install/"ordivon-runtime-pg") and str(source).endswith(".next"):
                raise OSError("injected mid-rename failure")
            return original_replace(source,target)
        def restore(previous,install_dir,records,systemctl,service,env_file,wait_seconds,*,readiness_probe=None):
            op.DEPLOY["atomic_copy"](
                previous/"ordivon-runtime-pg",
                install_dir/"ordivon-runtime-pg",mode=0o755,
            )
            return {"serviceActive":True}
        with patch.object(op.os,"replace",side_effect=fail_one),patch.dict(op.DEPLOY,{
            "run":lambda cmd: None,
            "restore_previous":restore,
        }):
            with self.assertRaisesRegex(RuntimeError,"rolled_back"):
                op.apply_release(self.args)
        result=json.loads((self.args.receipt_root/
             f"effect-{self.args.effect_id}"/"result.json").read_text())
        self.assertNotEqual(result["status"],"not_committed",
                            "rename attempt is already a physical effect boundary")

    def test_receipt_substitution_during_readiness_holds_pg_resolution(self) -> None:
        receipt=self.args.receipt_root/f"effect-{self.args.effect_id}"/"result.json"
        ready={"toolCount":20,"toolCatalogDigest":"sha256:"+"f"*64}

        def readiness(_args):
            if receipt.is_file():
                changed=json.loads(receipt.read_text())
                changed["status"]="rolled_back"
                op.DEPLOY["write_json_atomic"](receipt,changed)
            return ready

        with patch.object(op,"pg_mcp_readiness",side_effect=readiness), \
             patch.dict(op.DEPLOY,{"run":lambda _command:None}), \
             patch.object(op,"verified_release_consumer") as consumer:
            with self.assertRaisesRegex(RuntimeError,"RECONCILIATION_REQUIRED"):
                op.apply_release(self.args)
            consumer.assert_not_called()
        self.assertIsNone(self.db.execute(
            "SELECT resolution FROM jobs WHERE job_id=%s",(self.job_id,)
        ).fetchone()["resolution"])
        self.assertEqual(self.db.execute(
            "SELECT state FROM concurrency_reservations WHERE attempt_id=%s",
            (self.attempt_id,)
        ).fetchone()["state"],"active")

    def test_consumer_cannot_replace_settled_result_digest_with_current_path(self) -> None:
        receipt=self.args.receipt_root/f"effect-{self.args.effect_id}"
        receipt.mkdir()
        path=receipt/"result.json"
        op.DEPLOY["write_json_atomic"](path,{"status":"deployed"})
        settled=op.digest(path.read_bytes())
        op.DEPLOY["write_json_atomic"](path,{"status":"deployed","changed":True})
        projection={
            "effectId":self.args.effect_id,
            "clientRequestId":self.args.client_request_id,
            "commit":self.args.commit,
            "candidateManifestDigest":self.args.candidate_manifest_digest,
            "expectedToolCount":20,"effectDisposition":"deployed",
            "executionDisposition":"succeeded",
            "receiptDigest":op.digest(path.read_bytes()),
            "effectTerminal":True,"executionTerminal":True,
            "receiptAvailable":True,"recoveryRequired":False,
            "semanticCompletionEvaluated":False,"deployedToolCount":20,
        }
        terminal={"status":"deployed","pgTerminal":"succeeded","resultDigest":settled}
        environment={"ORDIVON_PG_BIND":"127.0.0.1:65500","ORDIVON_PG_TOKEN":"p"*32}
        with patch.dict(op.DEPLOY,{"load_environment_file":lambda _path:environment}), \
             patch.object(op,"McpClient") as client:
            client.return_value.call_tool.return_value=projection
            with self.assertRaisesRegex(RuntimeError,"RECONCILIATION_REQUIRED"):
                op.verified_release_consumer(self.args,terminal)

    def test_forged_terminal_receipt_cannot_finalize_pg_success(self) -> None:
        with op.pg_connection(self.dsn,"fresh") as conn:
            _,bound=op.dispatch_claim(conn,self.args)
        request=op.effect_request(self.args,bound)
        receipt=self.args.receipt_root/f"effect-{self.args.effect_id}"
        receipt.mkdir()
        op.DEPLOY["write_json_atomic"](receipt/"effect-request.json",request)
        op.DEPLOY["write_json_atomic"](receipt/"result.json",{
            "schemaVersion":2,"status":"deployed","commit":self.args.commit,
            "serviceActive":True,
            "probe":{"toolCount":999,"toolCatalogDigest":"sha256:"+"a"*64},
            "releaseEffect":request,
        })
        with self.assertRaisesRegex(RuntimeError,"no qualified deployed MCP receipt"):
            op.apply_release(self.args)
        self.assertEqual(
            self.db.execute("SELECT resolution FROM jobs WHERE job_id=%s",
                            (self.job_id,)).fetchone()["resolution"],None)
        self.assertEqual((self.install/"ordivon-runtime-pg").read_bytes(),b"old-pg-runtime")

    def test_required_ref_no_go_terminalizes_same_effect_without_dispatch(self) -> None:
        """A deterministic protected-ref rejection must not become a permanent cordon."""
        subprocess.run(
            [
                binary("git"), "-C", str(self.repo),
                "-c", "user.name=operator-test",
                "-c", "user.email=operator@test.invalid",
                "commit", "--allow-empty", "-m", "protected-ref-advanced",
            ],
            check=True,
            capture_output=True,
        )
        self.args.require_ref = "HEAD"
        with patch.object(op, "verified_release_consumer"):
            result = op.apply_release(self.args)
        self.assertEqual(result["status"], "not_committed")
        self.assertEqual(result["pgTerminal"], "failed")
        self.assertIs(result["preDispatchNoPhysicalEffect"], True)
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
                (self.job_id, op.DISPATCH_EVENT),
            ).fetchone()["n"],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,)
            ).fetchone()["resolution"],
            "failed",
        )
        self.assertEqual(
            self.db.execute(
                "SELECT state FROM attempts WHERE attempt_id=%s", (self.attempt_id,)
            ).fetchone()["state"],
            "failed",
        )
        reservation = self.db.execute(
            "SELECT state,release_reason FROM concurrency_reservations WHERE attempt_id=%s",
            (self.attempt_id,),
        ).fetchone()
        self.assertEqual(reservation["state"], "released")
        self.assertEqual(
            reservation["release_reason"],
            "RELEASE_EFFECT_PRE_DISPATCH_NOT_COMMITTED",
        )
        self.assertEqual((self.install / "ordivon-runtime-pg").read_bytes(), b"old-pg-runtime")
        self.assertEqual((self.install / "ordivon-runtime-runner").read_bytes(), b"old-runner")
        receipt = self.args.receipt_root / f"effect-{self.args.effect_id}"
        recorded = json.loads((receipt / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["status"], "not_committed")
        self.assertIs(recorded["preDispatchNoPhysicalEffect"], True)
        pending = self.db.execute(
            "SELECT count(*) AS n FROM job_runtime_release_effects r "
            "JOIN jobs j ON j.job_id=r.job_id "
            "JOIN attempts a ON a.job_id=j.job_id "
            "JOIN concurrency_reservations c ON c.attempt_id=a.attempt_id "
            "WHERE r.job_id=%s AND (j.resolution IS NULL OR c.state IN ('active','held_orphaned'))",
            (self.job_id,),
        ).fetchone()["n"]
        self.assertEqual(pending, 0, "terminal zero-effect release must clear the admission cordon")
        with patch.object(op, "verified_release_consumer"):
            replay = op.apply_release(self.args)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["pgTerminal"], "failed")
        before = (receipt / "result.json").read_bytes()
        with patch.object(op, "verified_release_consumer", side_effect=RuntimeError(
            "RECONCILIATION_REQUIRED: independent consumer unavailable"
        )):
            with self.assertRaisesRegex(RuntimeError, "independent consumer unavailable"):
                op.apply_release(self.args)
        self.assertEqual((receipt / "result.json").read_bytes(), before)

    def test_zero_effect_receipt_cannot_override_committed_dispatch(self) -> None:
        """After dispatch ownership exists, missing physical evidence remains reconciliation."""
        with op.pg_connection(self.dsn, "fresh") as conn:
            row, bound = op.inspect_effect(
                conn,
                principal=self.args.principal,
                client_request_id=self.args.client_request_id,
                effect_id=self.args.effect_id,
                commit=self.args.commit,
                candidate_manifest_digest=self.args.candidate_manifest_digest,
                receipt_root=self.args.receipt_root,
            )
            request = op.effect_request(self.args, bound)
            op.dispatch_claim(conn, self.args)
            op.write_pre_dispatch_no_go_receipt(
                self.args,
                request,
                op.PreDispatchNoPhysicalEffect("injected forged pre-dispatch marker"),
            )
            with self.assertRaisesRegex(
                RuntimeError,
                "pre-dispatch not-committed receipt conflicts with operator dispatch evidence",
            ):
                op.finalize_receipted_release(conn, self.args, request)
        self.assertEqual(
            self.db.execute(
                "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,)
            ).fetchone()["resolution"],
            None,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT state FROM concurrency_reservations WHERE attempt_id=%s",
                (self.attempt_id,),
            ).fetchone()["state"],
            "active",
        )
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
                (self.job_id, op.DISPATCH_EVENT),
            ).fetchone()["n"],
            1,
        )

    def test_release_qualification_revocation_blocks_dispatch(self) -> None:
        self.db.execute(
            "UPDATE _stage_control SET promotion_allowed=false WHERE id='release'"
        )
        try:
            with self.assertRaisesRegex(RuntimeError,"qualification absent"):
                op.apply_release(self.args)
            self.assertEqual((self.install/"ordivon-runtime-pg").read_bytes(),b"old-pg-runtime")
        finally:
            self.db.execute(
                "UPDATE _stage_control SET promotion_allowed=true WHERE id='release'"
            )

    def test_post_commit_dispatch_loss_never_reinstalls(self) -> None:
        with op.pg_connection(self.dsn,"fresh") as conn:
            op.dispatch_claim(conn,self.args)
        with self.assertRaisesRegex(RuntimeError,"RECONCILIATION_REQUIRED"):
            op.apply_release(self.args)
        self.assertEqual((self.install/"ordivon-runtime-pg").read_bytes(),b"old-pg-runtime")
        self.assertFalse((self.args.receipt_root/f"effect-{self.args.effect_id}").exists())
        subprocess.run([
            binary("git"), "-C", str(self.repo), "-c", "user.name=Operator Test",
            "-c", "user.email=operator@test.invalid", "commit", "--allow-empty",
            "-m", "protected-ref-advanced-after-dispatch"
        ], check=True, capture_output=True)
        self.args.require_ref = "HEAD"
        with self.assertRaisesRegex(RuntimeError, "RECONCILIATION_REQUIRED"):
            op.apply_release(self.args)
        self.assertFalse((self.args.receipt_root/f"effect-{self.args.effect_id}").exists())

    def test_pre_dispatch_receipt_interrupted_publication_is_not_authoritative(self) -> None:
        with op.pg_connection(self.dsn, "fresh") as conn:
            _, bound = op.inspect_effect(
                conn, principal=self.args.principal,
                client_request_id=self.args.client_request_id,
                effect_id=self.args.effect_id, commit=self.args.commit,
                candidate_manifest_digest=self.args.candidate_manifest_digest,
                receipt_root=self.args.receipt_root,
            )
        request = op.effect_request(self.args, bound)
        write = op.DEPLOY["write_json_atomic"]
        def interrupted(path, value):
            if path.name == "result.json":
                raise OSError("injected test publication interruption")
            write(path, value)
        with patch.dict(op.DEPLOY, {"write_json_atomic": interrupted}):
            with self.assertRaisesRegex(OSError, "publication interruption"):
                op.write_pre_dispatch_no_go_receipt(
                    self.args, request, op.PreDispatchNoPhysicalEffect("fixture NO-GO")
                )
        self.assertFalse((self.args.receipt_root / f"effect-{self.args.effect_id}").exists())
        self.assertEqual(list(self.args.receipt_root.glob(".pre-dispatch-*")), [])
        self.assertIsNone(self.db.execute(
            "SELECT resolution FROM jobs WHERE job_id=%s", (self.job_id,)
        ).fetchone()["resolution"])

    def test_wrong_manifest_and_receipt_root_fail_before_dispatch(self) -> None:
        bad=Namespace(**vars(self.args))
        bad.candidate_manifest_digest="sha256:"+"f"*64
        with self.assertRaisesRegex(RuntimeError,"intent does not match"):
            op.apply_release(bad)
        bad=Namespace(**vars(self.args))
        bad.receipt_root=self.work/"wrong"
        bad.receipt_root.mkdir()
        with self.assertRaisesRegex(RuntimeError,"receipt path differs"):
            op.apply_release(bad)
        self.assertEqual(
            self.db.execute("SELECT count(*) AS n FROM job_events "
                            "WHERE job_id=%s AND event_type=%s",
                            (self.job_id,op.DISPATCH_EVENT)).fetchone()["n"],0)

    @unittest.skipUnless(
        os.environ.get("ORDIVON_RUN_NATIVE_PG_SYSTEMD_RELEASE") == "1",
        "requires explicitly built native PG Runtime and Runner",
    )
    def test_actual_native_predispatch_rejection_mcp_readback(self) -> None:
        """A real Rust receipt consumer verifies deterministic refusal without installation."""
        import socket

        target = Path(os.environ.get("CARGO_TARGET_DIR", str(SCRIPTS.parent / "target"))).resolve()
        pg_binary = target / "debug/ordivon-runtime-pg"
        runner = target / "debug/ordivon-runtime-runner"
        if not pg_binary.is_file() or not runner.is_file():
            raise RuntimeError("build native PG Runner and MCP binaries before test")

        # Only the existing disposable fixture owns this role, database and store.
        self.db.execute("CREATE ROLE runtime_reader_app LOGIN")
        self.db.execute("GRANT USAGE ON SCHEMA fresh TO runtime_reader_app")
        self.db.execute("GRANT ALL ON ALL TABLES IN SCHEMA fresh TO runtime_reader_app")
        self.db.execute("REVOKE ALL ON fresh._stage_control FROM runtime_reader_app")
        self.db.execute("GRANT SELECT,UPDATE(id) ON fresh._stage_control TO runtime_reader_app")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            bind = f"127.0.0.1:{sock.getsockname()[1]}"
        token = "p" * 32  # disposable loopback fixture only
        config = {
            "ORDIVON_PG_DSN": f"host={self.root} user=runtime_reader_app dbname=postgres",
            "ORDIVON_PG_SCHEMA": "fresh",
            "ORDIVON_PG_SOURCE_SHA256": self.source_sha,
            "ORDIVON_PG_STORE_ROOT": str(self.work / "pg-store"),
            "ORDIVON_PG_RUNNER": str(runner),
            "ORDIVON_PG_EXECUTABLE_ROOTS_JSON": '["/usr/bin","/bin"]',
            "ORDIVON_PG_BIND": bind,
            "ORDIVON_PG_TOKEN": token,
            "ORDIVON_PG_PRINCIPAL": self.args.principal,
        }
        self.env_file.write_text(
            f"ORDIVON_PG_BIND={bind}\nORDIVON_PG_TOKEN={token}\n", encoding="utf-8"
        )
        self.args.wait_seconds = 10.
        environment = {"PATH": "/usr/bin:/bin", "HOME": str(self.work), "LANG": "C.UTF-8", **config}
        log = self.work / "native-reader.log"
        with log.open("wb") as output:
            process = subprocess.Popen(
                [str(pg_binary)], env=environment, stdout=output, stderr=output,
            )
            try:
                client = op.McpClient(
                    f"http://{bind}/mcp", token, "isolated-predispatch-receipt-test", timeout=2.,
                )
                deadline = time.monotonic() + 12
                last = None
                while time.monotonic() < deadline:
                    try:
                        if process.poll() is not None:
                            raise RuntimeError(f"native reader exited: {process.returncode}")
                        client.discover()
                        client.call_tool("runtime.describe", {"schemaVersion": 1})
                        break
                    except Exception as error:
                        last = error
                        if process.poll() is not None:
                            raise
                        time.sleep(.1)
                else:
                    raise RuntimeError(f"native reader not ready: {last}")
                key = {"clientRequestId": self.args.client_request_id}
                before = client.call_tool("release.get", key)
                self.assertEqual(before["effectDisposition"], "admitted")
                self.assertFalse(before["receiptAvailable"])
                subprocess.run([
                    binary("git"), "-C", str(self.repo), "-c", "user.name=Operator Test",
                    "-c", "user.email=operator@test.invalid", "commit", "--allow-empty",
                    "-m", "protected-ref-advanced",
                ], check=True, capture_output=True)
                self.args.require_ref = "HEAD"
                # No mocked release.get: apply_release itself requires this native consumer.
                result = op.apply_release(self.args)
                after = client.call_tool("release.get", key)
                self.assertEqual(result["status"], "not_committed")
                self.assertEqual(after["effectDisposition"], "not_committed")
                self.assertEqual(after["executionDisposition"], "failed")
                self.assertEqual(after["deliveryDisposition"], "committed")
                self.assertTrue(after["effectTerminal"])
                self.assertTrue(after["receiptAvailable"])
                self.assertEqual(after["receiptDigest"], result["resultDigest"])
                self.assertFalse(after["recoveryRequired"])
                self.assertFalse(after["semanticCompletionEvaluated"])
                replay = op.apply_release(self.args)
                self.assertEqual(replay["resultDigest"], result["resultDigest"])
                self.assertEqual(self.db.execute(
                    "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
                    (self.job_id, op.DISPATCH_EVENT),
                ).fetchone()["n"], 0)
                self.assertEqual(self.db.execute(
                    "SELECT state FROM concurrency_reservations WHERE attempt_id=%s",
                    (self.attempt_id,),
                ).fetchone()["state"], "released")
                self.assertEqual((self.install / "ordivon-runtime-pg").read_bytes(), b"old-pg-runtime")
                op.qualified_service_executable_path.assert_not_called()
                op.qualified_runner_binding.assert_not_called()
                print(json.dumps({
                    "before": before["effectDisposition"], "after": after["effectDisposition"],
                    "receiptDigest": after["receiptDigest"], "terminal": after["effectTerminal"],
                    "dispatches": 0, "reservation": "released", "replayExact": True,
                }), flush=True)
            except Exception:
                print(log.read_text(errors="replace")[-4000:], file=sys.stderr)
                raise
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)

    @unittest.skipUnless(
        os.environ.get("ORDIVON_RUN_NATIVE_PG_SYSTEMD_RELEASE")=="1",
        "requires explicitly selected disposable real systemd/PG release acceptance",
    )
    def test_actual_systemd_pg_binary_replacement_and_http_mcp_readback(self) -> None:
        """Real disposable PG cluster + systemd unit + network MCP release.

        No production service, unit, database, binary path or environment file
        is modified. The source Git checkout is test-only, so this proves
        physical systemd/PG refinement, not signed production supply chain.
        """
        from shutil import copy2
        import socket
        # The default-deny ordinary PG route removes the dangerous direct
        # Claim release tool even without a dedicated Harness issuer:
        # 21 portable + 3 Claim - release.apply - claim.release = 22.
        # Preserve an exact source-bound catalog assertion in native E2E.
        native_tool_count = 22
        self.assertEqual(self.db.execute("SHOW fsync").fetchone()["fsync"], "on")
        self.assertEqual(self.db.execute("SHOW synchronous_commit").fetchone()["synchronous_commit"], "on")
        self.args.expected_tool_count = native_tool_count
        target = Path(os.environ.get("CARGO_TARGET_DIR", str(SCRIPTS.parent / "target"))).resolve()
        runner = target / "debug/ordivon-runtime-runner"
        pg_binary = target / "debug/ordivon-runtime-pg"
        if not runner.is_file() or not pg_binary.is_file():
            raise RuntimeError("build native PG Runner and MCP binaries before test")
        original=(self.install/"ordivon-runtime-pg")
        original.write_text(
            "#!/usr/bin/python3\n"
            "import time\n"
            "while True: time.sleep(0.5)\n",encoding="utf-8"
        )
        original.chmod(0o755)
        copy2(pg_binary,self.candidate/"ordivon-runtime-pg")
        (self.candidate/"ordivon-runtime-pg").chmod(0o755)
        copy2(runner,self.candidate/"ordivon-runtime-runner")
        copy2(runner,self.install/"ordivon-runtime-runner")
        for path in (self.candidate/"ordivon-runtime-runner",
                     self.install/"ordivon-runtime-runner"):
            path.chmod(0o755)
        self.args.binaries=["ordivon-runtime-pg","ordivon-runtime-runner"]
        obj=json.loads(self.manifest.read_text())
        obj["artifacts"]=[
            op.DEPLOY["artifact_description"](
                self.candidate/name,
                {"name":name,"kind":"binary","mode":0o755},
            ) for name in self.args.binaries
        ]
        self.args.include_pg_cache_pressure = True
        lifecycle_specs = [item for item in op.DEPLOY["release_artifact_specs"](self.args)
                           if item["kind"] != "binary"]
        lifecycle_helpers = tuple(item["name"] for item in lifecycle_specs)
        op.DEPLOY["stage_operator_artifacts"](self.args, SCRIPTS.parent)
        for spec in lifecycle_specs:
            name = str(spec["name"])
            installed = self.install / name
            if not installed.exists():
                installed.write_bytes(b"disposable previous support artifact")
                installed.chmod(int(spec["mode"]))
            obj["artifacts"].append(op.DEPLOY["artifact_description"](self.candidate / name, spec))
        obj["binaries"]=[item for item in obj["artifacts"]
                         if item["kind"]=="binary"]
        self.manifest.write_text(json.dumps(obj),encoding="utf-8")
        fresh_manifest=op.DEPLOY["sha256"](self.manifest)
        self.args.candidate_manifest_digest=fresh_manifest
        identity={
            "schemaVersion":1,"principal":self.args.principal,
            "workspaceId":"ws-test-release","commit":self.args.commit,
            "candidateManifestDigest":fresh_manifest,
            "expectedToolCount":self.args.expected_tool_count,
        }
        request_digest="runtime-release-v1:"+op.digest(op.canonical_json(identity).encode())
        binding={
            "contract":"runtime_release_v1","effectId":self.args.effect_id,
            "requestDigest":request_digest,"workspaceId":"ws-test-release",
            "commit":self.args.commit,"candidateManifestDigest":fresh_manifest,
            "expectedToolCount":native_tool_count,"receiptPath":
                str(self.args.receipt_root/f"effect-{self.args.effect_id}"),
        }
        bd=op.digest(op.canonical_json(binding).encode())
        self.db.execute(
            "UPDATE jobs SET request_digest=%s,workspace_snapshot_json=%s "
            "WHERE job_id=%s",
            (request_digest,json.dumps({"runtimeReleaseEffectDigest":bd}),self.job_id),
        )
        self.db.execute(
            "UPDATE job_runtime_release_effects SET request_digest=%s,"
            "candidate_manifest_digest=%s,binding_digest=%s,"
            "expected_tool_count=%s WHERE job_id=%s",
            (request_digest,fresh_manifest,bd,native_tool_count,self.job_id),
        )
        self.db.execute(
            "CREATE ROLE runtime_app LOGIN"
        )
        self.db.execute("GRANT USAGE ON SCHEMA fresh TO runtime_app")
        self.db.execute("GRANT ALL ON ALL TABLES IN SCHEMA fresh TO runtime_app")
        self.db.execute("REVOKE ALL ON fresh._stage_control FROM runtime_app")
        self.db.execute(
            "GRANT SELECT,UPDATE(id) ON fresh._stage_control TO runtime_app"
        )
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1",0))
            bind=f"127.0.0.1:{sock.getsockname()[1]}"
        service=f"ordivon-pg-release-acceptance-{uuid.uuid4().hex[:13]}.service"
        unit=Path("/run/systemd/system")/service
        self.args.service=service
        os.environ["ORDIVON_PG_RELEASE_ALLOWED_SERVICES_JSON"]=json.dumps([service])
        self.args.wait_seconds=20.
        self.args.required_tools=["runtime.describe","release.get"]
        # PG contract and older Runtime's probe identity are not conflated.
        self.env_file.write_text(
            f'ORDIVON_PG_DSN="host={self.root} user=runtime_app dbname=postgres"\n'
            "ORDIVON_PG_SCHEMA=fresh\n"
            f"ORDIVON_PG_SOURCE_SHA256={self.source_sha}\n"
            f"ORDIVON_PG_STORE_ROOT={self.work/'pg-store'}\n"
            f"ORDIVON_PG_RUNNER={self.install/'ordivon-runtime-runner'}\n"
            'ORDIVON_PG_EXECUTABLE_ROOTS_JSON=["/usr/bin","/bin"]\n'
            f"ORDIVON_PG_BIND={bind}\n"
            f"ORDIVON_PG_TOKEN={'p'*32}\n"
            f"ORDIVON_PG_PRINCIPAL={self.args.principal}\n",
            encoding="utf-8",
        )
        unit.write_text(
            "[Unit]\nDescription=Ordivon temporary PG Release acceptance\n"
            "[Service]\nType=simple\n"
            f"EnvironmentFile={self.env_file}\n"
            f"ExecStart={original}\n"
            "Restart=no\nKillMode=control-group\n",
            encoding="utf-8",
        )
        systemctl=binary("systemctl")
        # Real but completely private systemd consumers. Never stop or
        # reconfigure the actual production cache timer in a test.
        prefix = f"ordivon-pg-pressure-acceptance-{uuid.uuid4().hex[:13]}"
        pressure_service, pressure_timer = prefix + ".service", prefix + ".timer"
        pressure_unit = Path("/run/systemd/system") / pressure_service
        timer_unit = Path("/run/systemd/system") / pressure_timer
        pressure_lock = self.work / "private-pressure.lock"
        policy = self.work / "private-policy.json"
        observation = self.work / "private-pressure-state.json"
        for field, value in (
            ("CACHE_PRESSURE_SERVICE", pressure_service),
            ("CACHE_PRESSURE_TIMER", pressure_timer),
            ("CACHE_PRESSURE_LOCK", pressure_lock),
            ("CACHE_PRESSURE_PYTHON", sys.executable),
            ("CACHE_PRESSURE_POLICY", str(policy)),
            ("CACHE_PRESSURE_STATE", str(observation)),
        ):
            patcher = patch.object(op, field, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        pressure_argv = (f"{sys.executable} -B {self.install/'ordivon-runtime-pg-cache-pressure'} "
                         f"--policy-file {policy} --state-file {observation} "
                         f"--lock-file {pressure_lock} --apply")
        def write_pressure_unit(argv):
            # This test observes the exact service binding, never starts it.
            # Its private missing condition makes accidental start harmless.
            pressure_unit.write_text(
                "[Unit]\nDescription=Private cache pressure release witness\n"
                f"ConditionPathExists={self.work/'never-created'}\n"
                "[Service]\nType=oneshot\nUser=root\nKillMode=control-group\n"
                f"ExecStart={argv}\n", encoding="utf-8")
        write_pressure_unit(pressure_argv.replace(str(self.install), str(self.candidate)))
        timer_unit.write_text(
            "[Unit]\nDescription=Private cache pressure timer witness\n"
            f"[Timer]\nOnBootSec=1h\nUnit={pressure_service}\n"
            "[Install]\nWantedBy=timers.target\n", encoding="utf-8")
        try:
            subprocess.run([systemctl,"daemon-reload"],check=True,capture_output=True)
            with self.assertRaisesRegex(RuntimeError, "same installed payload"):
                op.qualified_cache_pressure_binding(self.args)
            write_pressure_unit(pressure_argv)
            subprocess.run([systemctl,"daemon-reload"],check=True,capture_output=True)
            op.qualified_cache_pressure_binding(self.args)
            print("PRIVATE_REAL_SYSTEMD_CACHE_CONSUMER_BINDING_PASS", flush=True)
            subprocess.run([systemctl,"start",service],check=True,capture_output=True)
            # Real consumer misbinding: the unit can execute a totally
            # different ELF while the operator installs a candidate into
            # installDir, and the MCP tool catalog remains identical.
            shadow=self.work/"shadow-active-ordivon-runtime-pg"
            copy2(pg_binary,shadow)
            with shadow.open("ab") as stream:
                stream.write(b"\nshadow-distinct-active-binary-20261111\n")
            shadow.chmod(0o755)
            self.assertNotEqual(op.DEPLOY["sha256"](shadow),
                                op.DEPLOY["sha256"](self.candidate/"ordivon-runtime-pg"))
            def switch_unit(path, runner_override=None):
                subprocess.run([systemctl,"stop",service],check=True,capture_output=True)
                extra=(f"EnvironmentFile={runner_override}\n"
                       if runner_override is not None else "")
                unit.write_text(
                    "[Unit]\nDescription=Ordivon temporary PG Release acceptance\n"
                    "[Service]\nType=simple\n"
                    f"EnvironmentFile={self.env_file}\n"
                    + extra
                    + f"ExecStart={path}\n"
                    "Restart=no\nKillMode=control-group\n",encoding="utf-8",
                )
                subprocess.run([systemctl,"daemon-reload"],check=True,capture_output=True)
                subprocess.run([systemctl,"start",service],check=True,capture_output=True)
            switch_unit(shadow)
            shadow_catalog=op.DEPLOY["probe_catalog"](
                f"http://{bind}/mcp","p"*32,
                client_name="independent-shadow-process-probe",
                expected_tool_count=native_tool_count,
                required_tools=("runtime.describe","release.get"),
                wait_seconds=10.,require_modern=True,allow_legacy_fallback=False,
            )
            self.assertEqual(shadow_catalog["toolCount"],native_tool_count,
                             "unrelated executable also offers a healthy MCP catalog")
            with self.assertRaisesRegex(RuntimeError,"PG release preflight rejected"):
                op.apply_release(self.args)
            count=self.db.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s "
                "AND event_type=%s",(self.job_id,op.DISPATCH_EVENT),
            ).fetchone()["n"]
            self.assertEqual(count,0,"mismatched systemd binary cannot dispatch a ReleaseEffect")
            self.assertEqual(original.read_bytes()[:2],b"#!",
                             "mismatched unit must not install candidate")
            # The operator's base envFile says the correct installed Runner,
            # but a *later* systemd EnvironmentFile can silently override it.
            # This is the second production-relevant consumer binding.
            runner_shadow=self.work/"shadow-runner-binary"
            copy2(runner,runner_shadow)
            with runner_shadow.open("ab") as stream:
                stream.write(b"\nshadow-distinct-runner-digest-20261111\n")
            runner_shadow.chmod(0o755)
            self.assertNotEqual(op.DEPLOY["sha256"](runner_shadow),
                                op.DEPLOY["sha256"](self.candidate/"ordivon-runtime-runner"))
            runner_override=self.work/"shadow-runner.env"
            runner_override.write_text(
                f"ORDIVON_PG_RUNNER={runner_shadow}\n",encoding="utf-8",
            )
            switch_unit(original,runner_override=runner_override)
            self.assertEqual(
                op.effective_systemd_runner_binding(self.args),str(runner_shadow),
                "late systemd EnvironmentFile must supersede base Runner path",
            )
            with self.assertRaisesRegex(RuntimeError,"PG release preflight rejected"):
                op.apply_release(self.args)
            count=self.db.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s "
                "AND event_type=%s",(self.job_id,op.DISPATCH_EVENT),
            ).fetchone()["n"]
            self.assertEqual(count,0,"effective Runner mismatch cannot dispatch")
            switch_unit(original)
            observed=op.apply_release(self.args)
            self.assertEqual(observed["status"],"deployed")
            self.assertEqual(observed["pgTerminal"],"succeeded")
            self.assertEqual(original.read_bytes(),pg_binary.read_bytes())
            op.qualified_cache_pressure_binding(self.args)
            print("PRIVATE_PG_SYSTEMD_RELEASE_WITH_CACHE_PAYLOAD_PASS", flush=True)
            for name in lifecycle_helpers:
                self.assertEqual((self.install / name).read_bytes(), (SCRIPTS / name).read_bytes())
            self.assertEqual(
                {entry["name"] for entry in observed["installed"]},
                set(self.args.binaries) | set(lifecycle_helpers),
            )
            self.assertEqual(observed["probe"]["toolCount"],native_tool_count)
            active=observed["probe"]["activeRuntimeImage"]
            self.assertEqual(active["path"],str(original))
            self.assertEqual(active["digest"],op.DEPLOY["sha256"](original))
            self.assertGreater(active["mainPid"],1)
            self.assertEqual(active["runnerWitness"],"authenticated_runtime_describe")
            self.assertEqual(active["runnerDigest"],
                             op.DEPLOY["sha256"](self.install/"ordivon-runtime-runner"))
            replay=op.apply_release(self.args)
            self.assertTrue(replay["replayed"])
            self.assertEqual(replay["pgTerminal"],"succeeded")
            # A historical positive receipt cannot legitimize a new caller
            # bypassing the complete two-binary profile. Fail before PG/OS.
            partial=Namespace(**vars(self.args))
            partial.binaries=["ordivon-runtime-pg"]
            current_pid=op.systemd_property(self.args,"MainPID")
            with patch.object(op,"pg_connection") as connect:
                with self.assertRaisesRegex(RuntimeError,"complete native PG and Runner"):
                    op.apply_release(partial)
                connect.assert_not_called()
            self.assertEqual(op.systemd_property(self.args,"MainPID"),current_pid)
            # The PG binary remains the live MCP client target, unlike mocked
            # readiness. Query from a fresh independent transport session.
            from mcp_probe import McpClient
            client=McpClient(f"http://{bind}/mcp","p"*32,"pg-release-acceptance")
            discovered=client.discover()
            self.assertIsNotNone(discovered)
            observed_release=client.call_tool("release.get", {
                "clientRequestId":self.args.client_request_id
            })
            self.assertEqual(observed_release["effectId"],self.args.effect_id)
            self.assertEqual(observed_release["effectDisposition"],"deployed")
            self.assertEqual(observed_release["receiptAvailable"],True)
            self.assertEqual(observed_release["executionDisposition"],"succeeded")
            self.assertEqual(observed_release["deliveryDisposition"],"committed")
            self.assertEqual(observed_release["deployedToolCount"],native_tool_count)
            self.assertEqual(observed_release["semanticCompletionEvaluated"],False)
            self.assertEqual(observed_release["commit"],self.args.commit)
            # Direct consumer readback must bind the *same* qualified PG
            # Attempt digest, even when no Python release operator is called.
            # These mutations are confined to the disposable native receipt.
            from mcp_probe import McpToolError
            receipt=self.args.receipt_root/f"effect-{self.args.effect_id}"
            result_path=receipt/"result.json"
            original_bytes=result_path.read_bytes()
            self.assertEqual(observed_release["receiptDigest"],op.digest(original_bytes))
            for variant in ("different_bytes_same_status","uncommitted_rollback"):
                with self.subTest(receipt_mutation=variant):
                    auxiliary=receipt/"rollback-result.json"
                    try:
                        if variant=="different_bytes_same_status":
                            result=json.loads(original_bytes)
                            result["uncommittedObservation"]="not-the-settled-bytes"
                            op.DEPLOY["write_json_atomic"](result_path,result)
                            self.assertNotEqual(op.digest(result_path.read_bytes()),
                                                observed_release["receiptDigest"])
                        else:
                            op.DEPLOY["write_json_atomic"](auxiliary,
                                                          {"status":"restored_previous"})
                            self.assertEqual(result_path.read_bytes(),original_bytes)
                        with self.assertRaisesRegex(McpToolError,"RECONCILIATION_REQUIRED"):
                            client.call_tool("release.get",{
                                "clientRequestId":self.args.client_request_id})
                    finally:
                        result_path.write_bytes(original_bytes)
                        auxiliary.unlink(missing_ok=True)
                    restored=client.call_tool("release.get",{
                        "clientRequestId":self.args.client_request_id})
                    self.assertEqual(restored,observed_release)
                    self.assertEqual(self.db.execute(
                        "SELECT resolution FROM jobs WHERE job_id=%s",(self.job_id,)
                    ).fetchone()["resolution"],"succeeded")
            # After a valid deployment, drift only the effective systemd
            # ExecStart. A release replay MUST NOT turn a matching MCP catalog
            # and disk copy into proof that a different process was installed.
            switch_unit(shadow)
            shadow_catalog=op.DEPLOY["probe_catalog"](
                f"http://{bind}/mcp","p"*32,
                client_name="replay-shadow-process-probe",
                expected_tool_count=native_tool_count,
                required_tools=("runtime.describe","release.get"),
                wait_seconds=10.,require_modern=True,allow_legacy_fallback=False,
            )
            self.assertEqual(shadow_catalog["toolCount"],native_tool_count)
            with self.assertRaisesRegex(RuntimeError,"RECONCILIATION_REQUIRED"):
                op.apply_release(self.args)
            # MainPID now executes the *correct* installed ELF but a fresh
            # systemd restart points only the Runner at an external binary.
            switch_unit(original,runner_override=runner_override)
            self.assertEqual(
                op.effective_systemd_runner_binding(self.args),str(runner_shadow),
            )
            # The systemd start command is a submission, not an HTTP-ready
            # witness. Wait for the independent modern MCP catalog before
            # reading the restarted native Rust execution provider.
            runner_catalog=op.DEPLOY["probe_catalog"](
                f"http://{bind}/mcp","p"*32,
                client_name="independent-runner-drift-process-probe",
                expected_tool_count=native_tool_count,
                required_tools=("runtime.describe","release.get"),
                wait_seconds=10.,require_modern=True,allow_legacy_fallback=False,
            )
            self.assertEqual(runner_catalog["toolCount"],native_tool_count)
            # Read the *actual* Runner provider, not a manifest declaration.
            live_provider=client.call_tool("runtime.describe",{"schemaVersion":1})
            self.assertEqual(
                live_provider["targets"][0]["executionProvider"]["executableDigest"],
                op.DEPLOY["sha256"](runner_shadow),
            )
            with self.assertRaisesRegex(RuntimeError,"RECONCILIATION_REQUIRED"):
                op.apply_release(self.args)
            switch_unit(original)
            # Physical release is immutable, but terminal event standing is
            # independently qualified by the canonical Rust release.get.
            # Tamper ONLY with this disposable PG test schema.
            deleted=self.db.execute(
                "DELETE FROM job_events WHERE job_id=%s AND event_type='JOB_TERMINAL'",
                (self.job_id,),
            ).rowcount
            self.assertEqual(deleted,1)
            with self.assertRaisesRegex(RuntimeError,"RECONCILIATION_REQUIRED"):
                op.apply_release(self.args)
            count=self.db.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s "
                "AND event_type=%s",(self.job_id,op.DISPATCH_EVENT),
            ).fetchone()["n"]
            self.assertEqual(count,1,"terminal readback failure cannot dispatch again")
        finally:
            subprocess.run([systemctl,"stop",pressure_timer,pressure_service,service],capture_output=True)
            timer_unit.unlink(missing_ok=True)
            pressure_unit.unlink(missing_ok=True)
            unit.unlink(missing_ok=True)
            subprocess.run([systemctl,"daemon-reload"],capture_output=True)

    def test_staged_cache_pressure_observer_qualifies_actual_pg_without_source_imports(self) -> None:
        # Real staging and PostgreSQL, not an import from the source tree.
        # No production service/config or cache is used.
        stage = self.work / "pressure-payload"
        stage.mkdir()
        args = Namespace(**vars(self.args))
        args.include_pg_cache_pressure = True
        args.candidate_dir = stage
        op.DEPLOY["stage_operator_artifacts"](args, SCRIPTS.parent)
        env_file = self.work / "pressure-fixture.env"
        env_file.write_text(
            f'ORDIVON_PG_DSN="{self.dsn}"\n'
            f"ORDIVON_PG_SOURCE_SHA256={self.source_sha}\n"
            "ORDIVON_PG_SCHEMA=fresh\n",
            encoding="utf-8",
        )
        env_file.chmod(0o600)
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        code = (
            "import json,runpy,sys; from pathlib import Path; "
            "from ordivon_runtime_pg_operator import __file__ as operator_file; "
            "assert Path(operator_file).parent == Path.cwd(); "
            "p=runpy.run_path('ordivon-runtime-pressure-control'); "
            "print(json.dumps(p['pg_registry_signal'](Path(sys.argv[1]), [])))"
        )
        result = subprocess.run([sys.executable, "-B", "-c", code, str(env_file)],
                                cwd=stage, env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        observation = json.loads(result.stdout)
        self.assertEqual(observation["backend"], "postgresql")
        self.assertEqual(observation["writerEpoch"], self.epoch)
        self.assertEqual(observation["jobsTotal"], 1)
        self.assertEqual(observation["activeReservations"], 1)
        print("STAGED_OBSERVER_REAL_PG_QUALIFICATION_PASS", flush=True)

    def test_physical_epoch_drift_fails_closed_before_dispatch(self) -> None:
        self.db.execute(
            "UPDATE _stage_control SET source_sha256=%s WHERE id='epoch'",
            ("f"*64,)
        )
        try:
            with self.assertRaisesRegex(RuntimeError, "physical PostgreSQL writer epoch"):
                op.apply_release(self.args)
            self.assertEqual((self.install/"ordivon-runtime-pg").read_bytes(),
                             b"old-pg-runtime")
            issued=self.db.execute(
                "SELECT count(*) AS n FROM job_events WHERE job_id=%s AND event_type=%s",
                (self.job_id,op.DISPATCH_EVENT),
            ).fetchone()["n"]
            self.assertEqual(issued,0)
        finally:
            self.db.execute(
                "UPDATE _stage_control SET source_sha256=%s WHERE id='epoch'",
                (self.epoch,)
            )

    def test_role_without_operator_authority_is_rejected(self) -> None:
        self.db.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='runtime_release_denied') THEN CREATE ROLE runtime_release_denied LOGIN; END IF; END $$")
        self.db.execute("GRANT USAGE ON SCHEMA fresh TO runtime_release_denied")
        self.db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA fresh TO runtime_release_denied")
        with op.pg_connection(f"host={self.root} user=runtime_release_denied dbname=postgres","fresh") as conn:
            with self.assertRaisesRegex(RuntimeError,"operator authority"):
                op.qualified_operator(conn,self.source_sha,lock=False)


if __name__=="__main__":
    unittest.main()
