"""Fixed observer site configuration: synthetic data only."""

import importlib.machinery
import importlib.util
import json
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
    def setUp(self):
        self.cfg = {
            "requestId": "c" * 32,
            "carrierGeneration": "b" * 32,
            "workerRelease": "sha256:" + "f" * 64,
        }
        self.intent = dict(
            self.cfg,
            principalId="principal:cf-access:" + "c" * 64,
            issuer="https://fixture.invalid",
            validFrom=1000,
            validUntil=1120,
        )
        self.data = {
            "ordivon": {
                "security": {
                    "gateway_artifact_config": {"cf_issuer": "https://fixture.invalid"},
                    "another_domain": {"remains": True},
                }
            }
        }

    def test_new_and_repeated_grant(self):
        self.assertTrue(subject.configure_grant(self.data, self.cfg, self.intent, 1001, False))
        snapshot = json.dumps(self.data, sort_keys=True)
        self.assertFalse(subject.configure_grant(self.data, self.cfg, self.intent, 1100, True))
        self.assertEqual(json.dumps(self.data, sort_keys=True), snapshot)
        self.assertEqual(self.data["ordivon"]["security"]["another_domain"], {"remains": True})

    def test_expiry_revocation_conflict_do_not_mutate(self):
        subject.configure_grant(self.data, self.cfg, self.intent, 1001, False)
        gs = self.data["ordivon"]["security"][subject.GRANTS]
        for g, t, reason in (
            (dict(gs[0], active=False), 1100, "GRANT_REVOKED"),
            (dict(gs[0], carrierGeneration="0" * 32), 1100, "BINDING_CONFLICT"),
            (dict(gs[0]), 1120, "GRANT_NOT_CURRENT"),
        ):
            gs[:] = [g]
            snapshot = json.dumps(self.data)
            with self.assertRaisesRegex(subject.Blocked, reason):
                subject.configure_grant(self.data, self.cfg, self.intent, t, True)
            self.assertEqual(snapshot, json.dumps(self.data))
        gs.clear()
        with self.assertRaisesRegex(subject.Blocked, "GRANT_REMOVED_OR_NOT_COMMITTED"):
            subject.configure_grant(self.data, self.cfg, self.intent, 1100, True)

    def test_different_scope_or_unbound_issuer(self):
        for k, v in (
            ("requestId", "0" * 32),
            ("issuer", "https://other.invalid"),
            ("validUntil", 1121),
            ("principalId", "principal:local-service:gateway"),
        ):
            with self.subTest(k=k), self.assertRaises(subject.Blocked):
                subject.configure_grant(
                    self.data, self.cfg, dict(self.intent, **{k: v}), 1001, False
                )
