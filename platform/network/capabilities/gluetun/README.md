# Gluetun capability

Gluetun v3.41.3 is the **production default** physical provider realization for the shared Surfshark Linux ClientIdentity.

## Current standing

- Active realization: `gluetun-v3.41.3-r1`.
- Rollback realization: `legacy-wireguard-r1`; it has no production authority while Gluetun owns provider mode.
- Stable consumer seam: `http://10.252.246.2:19680`.
- Durable owned-mode selector: `/etc/network-v2/gluetun/m4-owned-mode.selected`.
- One ClientIdentity may have at most one concurrent physical provider session.

Gluetun owns the physical VPN mechanism lifecycle behind the provider-egress seam: WireGuard/firewall/DNS/HTTP-proxy behavior and restart-in-place. It does **not** own consumer destination policy, ProviderProfile semantics, ClientIdentity authority, credential material, browser control, or consumer consequence semantics.

The source realization registry describes admitted and rollback roles, but it does not prove live process state. Present-tense readiness comes from the mechanism-neutral provider readiness command and runtime read-back.

## Source and acceptance surfaces

- `m4-source/` is the current owned production lifecycle source.
- `external/gluetun.lock` and `external/gluetun-image.lock` pin upstream source and OCI artifact identity.
- `acceptance/local-wireguard-real-sandbox.sh` remains the nonproduction mechanism/failure acceptance lane and never grants production identity authority.
- `consumers/browserless/config/provider-carrier-gluetun-candidate.json` retains its historical filename as a compatibility adapter source; the filename does not make Gluetun a candidate today.
- `docs/UPSTREAM_FIRST_CONVERGENCE_R1.md` and Git history retain the pre-adoption qualification/canary record.

## Compatibility rule

Historical Browserless namespace/service names may remain where required by the installed compatibility topology or rollback source. They are implementation identifiers, not provider semantic ownership. New consumer authority metadata must bind to `provider-egress` and the ProviderProfile, not to Browserless, WireGuard, or Gluetun service names.
