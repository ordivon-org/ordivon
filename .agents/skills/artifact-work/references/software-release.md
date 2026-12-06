# Software release reference

Select the bounded profile ID using the native ProfileRegistry:

- `software-release-oci-image-r1` — OCI image
- `software-release-linux-elf-executable-r1` — Linux ELF executable

Both are shadow profiles, not production release authority. For exact required evidence, resolve the selected ID against the current authorized repository checkout's `capabilities/artifact/artifact-delivery/` registry. Its taxonomy is `taxonomy-v1.json`, canonical profiles are under `shadow-v2/examples/`, and prior local tool/read-back evidence is under `shadow-bindings/`. These are repository locators, not paths inside the Skills MCP package. Use the existing Artifact/Runtime consumer to read the source; if unavailable, report the missing evidence rather than treating the Skill as authority.

Artifact verifies final release bytes, not software construction, deployment authorization or complete security. Verify current provider identity and the selected object contract; compose separate trust/policy evidence when required.

Historical OCI family evidence: `capabilities/artifact/docs/ARTIFACT_FAMILY_SOFTWARE_RELEASE_R1.md` (repository-relative).
