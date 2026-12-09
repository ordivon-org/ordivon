# Ordivon Preservation capability

This is a thin, standard-native source/evidence package extracted from the historical
workstation-lab repository. It is not a preservation runtime framework.

External owners retain preservation semantics:

- ISO 14721:2025 (OAIS) provides the archival reference model.
- Archivematica 1.18.0 and its Storage Service own local AIP/transfer/storage workflows.
- Artefactual Fixity owns scheduled/bulk fixity client behavior.
- PREMIS/METS, PRONOM and E-ARK profiles retain their native semantics.
- systemd owns timer/process scheduling; Docker Compose owns local container composition.

## Host Fixity consumer binding LEGO (source profile only)

[PV03](planning/lego-plan-r1.json) · [verify_fixity_consumer_binding](scripts/fixity_consumer_contract.py) · [test_verify_source.py](scripts/test_verify_source.py)

## Source-boundary acceptance LEGO

[PV00–PV02](planning/lego-plan-r1.json) · [SOURCE_BOUNDARY.json](SOURCE_BOUNDARY.json) · [verify_source.py](scripts/verify_source.py) · [preservation:verify](../../mise.toml)
