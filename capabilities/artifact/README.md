# Ordivon Artifact Build & Delivery E2E v2

Independent natural owner for Artifact Build & Delivery inside the modular monorepo.

This owner subtree was split from the historical Workstation responsibility surface because artifact construction, format-specific validation, package assembly and Artifact workflow semantics are not Workstation responsibilities. Repository co-location under `/root/projects/ordivon` does not merge Artifact authority with Workstation, Runtime, or consuming domains.

The architecture is standards-first and external-first: native formats and mature validators/writers remain replaceable implementation selections. Ordivon retains only thin contracts, format-specific orchestration, evidence binding, trust gates and durable-workflow integration specific to Artifact Build & Delivery.

Artifact does not own generic external byte transport, provider credentials, destination identity, or upload/download effect reconciliation. The historical Cloudflare R2 mailbox implementation was physically retired from this owner on 2026-09-26; future transport requires a separate natural provider/distribution owner and demonstrated consumer pressure.

See `docs/artifact-build-delivery-e2e-v1.md` and `docs/artifact-build-delivery-e2e-toolchain-v1.md` for the accepted responsibility boundary and current external tool selections.

## Current standing

The owner subtree is the accepted forward Artifact Build & Delivery source authority. Historical 2026-09-12 acceptance proved that the then-live Temporal worker, Artifact Python stable runtime and OpenXML stable validator had been converged from this owner source. That receipt is source/deployment history, not unconditional present-tense health; current deployment or worker availability must be revalidated through the natural runtime/provider authority. See `docs/SOURCE_AUTHORITY_ACCEPTANCE_20260912.md`.
