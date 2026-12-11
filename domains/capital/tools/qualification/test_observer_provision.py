"""Fixed observer site configuration: synthetic data only."""

import importlib.machinery
import importlib.util
import os
import sys
import unittest
from pathlib import Path

path = Path(__file__).resolve().parents[2] / "packaging/binance-observer/provision"
loader = importlib.machinery.SourceFileLoader("observer_provision", str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
subject = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = subject
spec.loader.exec_module(subject)


class ObserverProvision(unittest.TestCase):
    def test_immutable_expiry_subject_and_revocation(self):
        cfg = dict(
            requestId="c" * 32, carrierGeneration="b" * 32, workerRelease="sha256:" + "f" * 64
        )
        subject_id = "principal:cf-access:" + "a" * 64
        g = subject.grant_for(cfg, subject_id, "https://fixture.invalid", 1000, 1120)
        for now in (1000, 1050, 1119):
            subject.check_grant(dict(g), g, now)
        for actual, now, reason in [
            (None, 1050, "GRANT_REMOVED"),
            (dict(g, active=False), 1050, "GRANT_REVOKED"),
            (dict(g, carrierGeneration="d" * 32), 1050, "BINDING_CONFLICT"),
            (dict(g), 1120, "GRANT_NOT_CURRENT"),
        ]:
            with self.assertRaisesRegex(subject.Blocked, reason):
                subject.check_grant(actual, g, now)
        with self.assertRaises(subject.Blocked):
            subject.grant_for(cfg, subject_id, "https://fixture.invalid", 1000, 1121)


class AtomicBundleTest(unittest.TestCase):
    def test_interrupted_preparation_never_publishes_prefix_and_retries(self):
        import tempfile

        for fail_after in range(1, 4):
            with self.subTest(fail_after=fail_after), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                target = root / "bundle"
                names = ["api_key", "private.pem", "generation"]

                def emit(stage, count):
                    for i, name in enumerate(names, 1):
                        (stage / name).write_bytes(b"synthetic opaque test value")
                        if i == count:
                            raise InterruptedError()

                pid = os.fork()
                if pid == 0:

                    def interrupt(stage):
                        try:
                            emit(stage, fail_after)
                        except InterruptedError:
                            os._exit(73)

                    subject.publish_bundle(target, interrupt)
                    os._exit(74)
                _, status = os.waitpid(pid, 0)
                self.assertEqual(os.waitstatus_to_exitcode(status), 73)
                self.assertFalse(target.exists())
                subject.publish_bundle(target, lambda stage: emit(stage, 9))
                self.assertEqual(set(p.name for p in target.iterdir()), set(names))
                with self.assertRaises((subject.Blocked, FileExistsError)):
                    subject.publish_bundle(target, lambda stage: emit(stage, 9))
