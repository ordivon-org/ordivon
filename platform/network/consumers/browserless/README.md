# Browserless consumer profile

Browserless is a consumer-specific Network v2 profile. It is **not** the owner of shared provider-egress and is not part of generic Network graduation.

## Current boundary

The active physical provider realization is Gluetun. Provider-bound consumers use the stable Network seam at `10.252.246.2:19680`; consumer policy remains consumer-owned.

Browserless retains several historical physical identifiers as a **compatibility implementation**:

- namespace `nv2-browserless-prod`;
- compatibility substrate target `network-v2-browserless.target`;
- rollback-only units such as `network-v2-browserless-wireguard.service`, `network-v2-browserless-dns.service`, and `network-v2-browserless-provider-carrier.service`;
- the provider-switch helper used only by legacy/rollback material.

Those names do not grant Browserless provider authority and must not appear in new consumer semantic authority metadata. The provider-egress definition and realization registry own the semantic-to-physical binding.

## Browserless-owned concerns

Browserless owns browser-specific network composition and readiness for its workload. Browser process readiness, browser control, provider challenge state, and application semantic completion remain separate claims from Network provider readiness.

Inside the compatibility namespace, Linux NSS remains reduced to `hosts: files dns` so host `systemd-resolved` cannot bypass namespace DNS policy.

## Provider readiness and rollback

`provider-carrier-ready.sh` is mechanism-neutral: it can report the currently admitted mechanism and provider consequences without treating historical service names as ownership. Gluetun is the production default; Legacy WireGuard/DNS/carrier assets remain rollback-only until an explicit retirement decision.

The immutable Browserless cutover receipt and Git history remain provenance. They do not restore retired migration authority or redefine the current provider owner.
