# Surfshark provider profile

This directory contains provider-specific material only. It is not part of generic Network graduation.

Current responsibilities:

- pinned `gluetun-servers` snapshot as reproducible endpoint/public-key catalog metadata;
- protected standard WireGuard client profiles under `/etc/network-v2/providers/`;
- reusable provider capability acceptance retained separately from production consumers;
- historical provider discovery/admission evidence under `history/`.

Private WireGuard credentials remain outside Git in root-owned files under `/etc/network-v2/providers/`. A protected WireGuard client identity is a **single-session physical authority**: the same client identity/address must not be instantiated concurrently by multiple consumers or by multiple provider endpoints. WireGuard roaming semantics let a peer move the authenticated client endpoint to the most recently observed UDP source, so duplicated sessions can steal the same provider identity from one another while every local process still appears healthy.

Current production therefore has one semantic shared provider egress (provider-egress). Gluetun owns the active physical provider session; network-v2-gluetun-owned-adapter.service projects that realization onto the stable 10.252.246.2:19680 seam inside the nv2-browserless-prod compatibility namespace. Legacy Browserless WireGuard/DNS/provider-carrier units are rollback-only physical identifiers, not semantic ownership. Finance, Supply-Chain, Claude and ChatIngress retain their own destination/policy authorities and do not materialize provider credentials.

Cross-consumer recovery qualification on 2026-09-26 selected the current `th-bkk` catalog profile for the shared carrier because one serialized session carried OpenAI/ChatGPT network consequences, Anthropic, Docker/Google/Elastic registries, OKX and Binance in the same observation window. This is a current deployment choice, not a claim that one site is universally superior. Destination consequence remains separate from provider-carrier liveness.

`th-bkk` is the provider/catalog-advertised site identity from the pinned Surfshark metadata. It is not an independently verified physical geolocation claim; external IP geolocation databases may disagree and belong to observation evidence rather than ProviderProfile identity.

The former live Gluetun updater + custom qualification lane was retired after consumer census showed that no current production authority consumed `latest.json` or `qualified-*.json`. Reusable WireGuard implementation/lifecycle support lives under `capabilities/wireguard/`; consumer destination/fail-closed policy belongs under `consumers/`.

OpenAI/ChatGPT reachability and Chromium navigation remain Browserless consumer acceptance. Finance venue semantics and OCI registry semantics remain their consumer owners.


## ProviderProfile and ClientIdentity

Canonical source now represents provider/site metadata separately from the client identity.
provider-profile.json contains only provider-side public/catalog projection.
client-identity-linux-shared.json names the opaque client identity owner and its single-session
concurrency contract; it never contains a private key or assigned client address.
wireguard-materialization-linux.json binds the two to the current Linux realization. The current
compatibility mode still consumes the protected combined WireGuard profile set; this preserves live
behavior while making the target separation explicit. A Windows physical carrier must use a distinct
provider-issued ClientIdentity rather than copying the Linux identity.
