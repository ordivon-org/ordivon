# Mobile tailnet exit

This consumer lets a mobile Tailscale client use the existing Network v2 Gluetun
provider session as an internet exit without creating a second provider identity.

The consumer is intentionally thin:

1. resolve the current `network-v2-gluetun-owned-r1` Podman PID;
2. run a separate Tailscale userspace daemon inside that exact network namespace;
3. retain a separate Tailscale node identity/state;
4. advertise exit-node routes;
5. restart whenever the provider container PID changes.

The Gluetun firewall remains the provider fail-closed boundary. The consumer never
reads provider credentials and never starts a second physical provider session.

Tailscale userspace routing is a TCP/UDP netstack relay (plus reconstructed ping),
not arbitrary layer-3 protocol forwarding. This consumer therefore must not be
registered or described as Network v2 `full-ip` capability without a different
qualified realization.

Admin approval of the advertised exit node and a real mobile-client selection are
separate gates. Readiness reports `ADVERTISED_PENDING_ADMIN_APPROVAL` until the
tailnet marks the node as an available exit node.
