# Network → Security DW01 observation bridge R1

Status: source-only, read-only utility; no daemon, scanner, credential reader, network-controller or effect authority.

## Natural-owner composition

Network owns its consumer source bytes and local TCP observation. Security
already owns DW01 normalization, digests and coverage standing. Network emits
an existing DW01 **input** structure; Security recomputes the real snapshot.
This is not a new security finding schema, asset registry or risk score.

## Evidence boundary

- Only explicitly allowlisted consumer/kind pairs are supported:
  `model-provider` and `claude`. Do not infer consumer identity from a prefix.
- Source is the exact tracked authority JSON file at
  `platform/network/consumers/<consumer>/config/authority.json`.
  Read bytes once and compare with `git show <pinned-revision>:<path>`.
  A changed/invalid/untracked file fails closed.
- A source-config projection uses **only** kind, loopback host, TCP port,
  protocol and `directFallback`. Its SHA-256 is a digest of those allowlisted
  fields, not a digest of the full document (which may include secrets).
  The Git revision is separate full-source provenance; it does NOT prove
  live installed bytes match that revision.
- By default no TCP probe runs: `UNKNOWN` +
  `CURRENTNESS_UNKNOWN` cannot mechanically certify current exposure.
- With `--probe-loopback`, the collector itself timestamps one bounded
  no-payload TCP handshake to the configured literal loopback address.
  `REACHABLE` means the handshake succeeded; `UNREACHABLE` means the
  single TCP connect was refused. Timeout/OS errors mean `UNKNOWN`.
- The source-config identity is a point-in-time Git observation. The exposure
  observation is a point-in-time host-namespace TCP observation. Mixed or
  unresolved evidence must not be promoted to global or installed truth.
- A self-digest on the Network assertion binds the record but is **not
  independent attestation**. Runtime Job and installed-configuration owners
  must independently witness any stronger guarantee.

No VPN configuration, firewall, systemd service, DNS setting, credential,
outbound provider connection or application HTTP request is touched.

## Bounded repeatable workflow

From the Ordivon repo root in an authorized Linux Runtime workspace:

```sh
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
python3 platform/network/scripts/export_dw01_observations.py \
  --consumer model-provider --case-ref case:network-readonly \
  --epoch-ref epoch:manual --probe-loopback --output "$tmp/network.json"
PYTHONPATH=platform/security/src python3 \
  platform/security/scripts/build_subject_exposure_snapshot.py \
  --input "$tmp/network.json" --output "$tmp/dw01.json"
```

Omit `--probe-loopback` for source-only UNKNOWN.
The Security output is `ordivon.security.dwc-subject-exposure-snapshot`.
A snapshot may be mechanically COMPLETE without proving application-level
function, VPN readiness, configured route, security admission, protection,
credential safety, absence of other listeners, or internet exposure.

## Source/test contract

```sh
PYTHONPATH=platform/security/src python3 -m pytest -q \
  platform/network/tests/test_security_dw01_observations.py \
  platform/security/tests/test_subject_exposure.py
```

The regression suite uses disposable test Git repositories, not production
configuration. It covers source mutation between Git HEAD and the observation,
committed source drift, exact consumer kind, loopback/TCP-only, invalid ports,
unprobed unknown, timeout unknown, actual probe invocation, absence of arbitrary
timestamp/revision/standing inputs, secret/destination nonprojection and
integration into real DW01.

## Not yet proven

Deployment-byte parity, external/Windows/WebRTC/DNS exposure, effective
firewall protection, provider tunnel behavior, and credential-bearing business
consequence all remain independent natural-owner tests. Security DW02 may
reuse these DW01 identities only subject to DW02's own independent applicability
and admission requirements.
