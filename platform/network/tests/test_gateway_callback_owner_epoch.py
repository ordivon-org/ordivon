"""Hosted, dependency-free regression for owner/claimant boundaries."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

CONSUMER = Path(__file__).resolve().parents[1] / "consumers/gateway-callback"
if not CONSUMER.is_dir():
    CONSUMER = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("gateway_callback_capability", CONSUMER / "resolver_capability.py")
assert spec is not None and spec.loader is not None
resolver = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = resolver
spec.loader.exec_module(resolver)


class OwnerSourceCut(unittest.TestCase):
    def test_native_owner_epoch_has_no_claimant_and_shared_hash(self):
        facts = {"ActiveState":"active","LoadState":"loaded", "NeedDaemonReload":"no",
                 "InvocationID":"a"*32,"Names":"","Id":"","MainPID":"2",
                 "NetworkNamespacePath":str(resolver.UPSTREAM_NET)}

        def mock_systemd(unit):
            role = facts | {"Id":unit}
            if unit == resolver.ALIAS:
                role |= {"Id":resolver.ALIAS_NAME,"Names":resolver.ALIAS}
            if unit in ("network-v2-browserless-wireguard.service",
                        "network-v2-browserless-provider-carrier.service"):
                role["ActiveState"]="inactive"
            return role

        def project_inode(path):
            return resolver.SocketIdentity(5, {
                "/proc/1/ns/net":13,
                "/proc/2/ns/net":14,
                str(resolver.UPSTREAM_NET):14,
                "/proc/3/ns/net":15,
            }[str(path)])

        transport = resolver.SocketIdentity(29,70)
        dns = resolver.SocketIdentity(29,71)
        with (
            patch.object(resolver,"systemd",mock_systemd),
            patch.object(resolver,"container_authority",return_value=(3,("native-epoch",))),
            patch.object(resolver,"formal_dns_owner"),
            patch.object(resolver,"checked_path",project_inode),
        ):
            root_scope = resolver.owner_epoch(transport,dns)
            gateway_scope = resolver.owner_epoch(transport,dns)
            self.assertEqual(root_scope, resolver.verified_epoch(gateway_scope, resolver.payload(root_scope)))
            changed = resolver.owner_epoch(resolver.SocketIdentity(29,72),dns)
            with self.assertRaisesRegex(resolver.Refused,"OwnerGenerationChanged"):
                resolver.verified_epoch(changed, resolver.payload(root_scope))

    def test_executable_gateway_dropin_binds_only_the_stable_read_only_owner_view(self):
        fragment = (CONSUMER / "gateway-dns-mount.candidate.conf").read_text().splitlines()
        owner_view = "/run/private/ordivon-network-v2-gateway-callback/view"
        dest = "/run/ordivon-gateway-callback/"
        mount_directives = {"BindReadOnlyPaths", "BindPaths", "ReadWritePaths", "TemporaryFileSystem"}
        self.assertEqual(
            [line for line in fragment if line.partition("=")[0].strip() in mount_directives],
            [f"BindReadOnlyPaths=-{owner_view}:{dest.rstrip('/')}"],
        )
        self.assertIn("Environment=ORDIVON_GATEWAY_EVENTS_CALLBACK_PROXY_SOCKET="+dest+"connect.sock",fragment)
        self.assertFalse(any("ENABLE" in line or "EVENTS_PILOT" in line for line in fragment if line.startswith("Environment=")))
