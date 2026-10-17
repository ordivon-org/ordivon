# Observability composition

Workstation deliberately contains no Ordivon collector implementation.

Selected desired composition:

```text
node_exporter -> Prometheus
journald -> Vector -> Loki
OTel SDK/Collector -> standard telemetry path when admitted
Gatus -> black-box endpoint contracts
Grafana -> visualization when explicitly admitted
Tempo -> trace storage during explicit trace acceptance
```

## Currentness boundary

This document describes the selected composition and desired-state ownership; it is **not a live probe**.
The default Workstation service profile keeps the shared/heavy observability services cold unless an
explicit acceptance or operating mode activates them. Historical acceptance documents may record
earlier active slices and must not be promoted to present-tense service state.

For a live question, read the natural source directly: systemd for local unit state, the relevant
provider endpoint for provider state, and the owner verifier for semantic acceptance.

Legacy lower-case identifiers such as `operations-v2.conf`, `operations-prometheus`, or historical
metric labels may remain as compatibility identities. They do not create an Operations owner.

## Rules

1. every collector is an upstream component;
2. monitoring configuration is version-controlled desired state;
3. labels/attributes identify Ordivon owner/e2e/job/attempt only when the source can support that identity truthfully;
4. an availability probe must state exactly what path it proves;
5. no black-box probe, metric or log line is promoted into an owner semantic-success or root-cause verdict;
6. alerting should be actionable and SLO-oriented rather than one alert per low-level check;
7. downstream components with readiness windows must converge before dependent native health checks are admitted; health checks are not disabled to hide ordering bugs.
