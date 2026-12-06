# Software release reference

Select the bounded profile from the [software-release taxonomy](../../../../capabilities/artifact/artifact-delivery/taxonomy-v1.json). The native ProfileRegistry resolves the exact canonical profile and its required evidence:

- [OCI image](../../../../capabilities/artifact/artifact-delivery/shadow-v2/examples/software-release-oci-image-r1-v2.json)
- [Linux ELF executable](../../../../capabilities/artifact/artifact-delivery/shadow-v2/examples/software-release-linux-elf-executable-r1-v2.json)

Both are shadow profiles, not production release authority. Prior local tool and read-back evidence is recorded in the [OCI binding](../../../../capabilities/artifact/artifact-delivery/shadow-bindings/software-release-oci-image-local-r1.json) and [ELF binding](../../../../capabilities/artifact/artifact-delivery/shadow-bindings/software-release-linux-elf-executable-local-r1.json); verify current provider identity and the selected object contract.

Artifact verifies final release bytes, not software construction, deployment authorization or complete security. Compose separate trust/policy evidence when required.

[Historical OCI family evidence](../../../../capabilities/artifact/docs/ARTIFACT_FAMILY_SOFTWARE_RELEASE_R1.md)
