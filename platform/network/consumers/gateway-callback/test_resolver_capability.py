from __future__ import annotations

import json
import socket
import time
from contextlib import contextmanager
import unittest

from resolver_capability import (
    HOST, Refused, SocketIdentity, OwnerEpoch, LocalPeer, issue, peer_credential,
)


@contextmanager
def pair():
    a, b = socket.socketpair()
    with a,b:
        yield a,b


class Contract(unittest.TestCase):
    def decisions(self, before, after, lookup):
        with pair() as (client, accepted):
            peer = LocalPeer(*peer_credential(accepted), "gateway.scope")
            checks = iter((before, after))
            return issue(accepted, lambda _: next(checks), lambda epoch: (*lookup(epoch), 45), peer)

    def setUp(self):
        self.transport = SocketIdentity(20, 173)
        self.resolver = SocketIdentity(20, 174)
        self.base = OwnerEpoch("f"*64, self.transport, self.resolver, 12)
        self.wrong = OwnerEpoch("a"*64, self.transport, self.resolver, 13)

    def test_native_peer_can_be_checked(self):
        import os
        with pair() as (client, accepted):
            self.assertEqual(peer_credential(accepted), (os.getpid(), os.geteuid(), os.getegid()))

    def test_order_checked_envelope(self):
        wire = self.decisions(self.base, self.base, lambda _: (["8.8.4.4", "8.8.8.8"], ["2606:4700:4700::1111"]))
        self.assertTrue(wire.endswith(b"\n"))
        self.assertEqual(set(json.loads(wire)), {"v","host","family","generation","transport","ipv4","ipv6","validThroughMonotonicNs"})
        self.assertEqual(json.loads(wire)["host"], HOST)
        self.assertEqual(json.loads(wire)["family"], "ipv4-only")
        self.assertLess(0, json.loads(wire)["validThroughMonotonicNs"] - time.monotonic_ns())
        self.assertLessEqual(json.loads(wire)["validThroughMonotonicNs"] - time.monotonic_ns(), 5_000_000_000)
        self.assertEqual(json.loads(wire)["transport"], {"device":20,"inode":173})
        self.assertEqual(json.loads(wire)["ipv4"], ["8.8.4.4", "8.8.8.8"])

    def test_owner_changed_after_native_answers(self):
        with self.assertRaisesRegex(Refused, "OwnerGenerationChanged"):
            self.decisions(self.base, self.wrong, lambda _: (["8.8.8.8"], ["2606:4700:4700::1111"]))

    def test_unavailable_does_not_create_answer(self):
        def dns_down(_):
            raise Refused("ProviderDnsUnavailable")
        with self.assertRaisesRegex(Refused, "ProviderDnsUnavailable"):
            self.decisions(self.base, self.base, dns_down)

    def test_bad_answers(self):
        for answers in [([],["2606:4700:4700::1111"]), (["10.1.1.1"],[]),
                        (["224.0.0.1"],[]), (["8.8.8.8"],["::ffff:8.8.8.8"]),
                        (["8.8.8.8","8.8.8.8"],[]), (["8.8.8.8"],[9])]:
            with self.subTest(answers=answers):
                with self.assertRaisesRegex(Refused, "ProviderDnsInvalid"):
                    self.decisions(self.base,self.base, lambda _: answers)

    def test_no_input_socket_with_send_timeout_does_not_wait_for_bytes(self):
        started=time.monotonic()
        with pair() as (client, accepted):
            accepted.settimeout(0.5)
            peer=LocalPeer(*peer_credential(accepted), 'gateway.scope')
            self.assertTrue(issue(accepted, lambda _: self.base, lambda _:(['8.8.8.8'], ['2606:4700:4700::1111'],45), peer))
        self.assertLess(time.monotonic()-started, 0.1)

    def test_ttl_zero_and_expired_wait_no_frame(self):
        for ttl,clock in ((0,iter((100,100,100))),(1,iter((100,2_000_000_000)))):
            with pair() as (client, accepted):
                peer=LocalPeer(*peer_credential(accepted), "gateway.scope")
                with self.assertRaisesRegex(Refused, "ProviderDnsExpired"):
                    issue(accepted, lambda _: self.base, lambda _:(["8.8.8.8"], ["2606:4700:4700::1111"], ttl), peer, clock=lambda:next(clock))

    def test_wrong_peer_fails_before_dns(self):
        with pair() as (client, accepted):
            pid, uid, gid = peer_credential(accepted)
            with self.assertRaisesRegex(Refused, "PeerNotGateway"):
                issue(accepted, lambda _: self.fail("should not read owner"),
                      lambda _: self.fail("should not resolve"), LocalPeer(pid,uid+1,gid,"gateway.scope"))

    def test_client_cannot_supply_another_host(self):
        with pair() as (client, accepted):
            client.sendall(b"other.example\\n")
            peer = LocalPeer(*peer_credential(accepted), "gateway.scope")
            with self.assertRaisesRegex(Refused, "UnexpectedQueryBytes"):
                issue(accepted, lambda _: self.fail("should not read owner"),
                      lambda _: self.fail("should not resolve"), peer)


if __name__ == "__main__":
    unittest.main()
