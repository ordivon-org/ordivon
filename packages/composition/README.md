# Ordivon Composition

This package is the bounded source owner for Ordivon's generic task-local composition
mechanics.

## Public responsibilities

- Cognitive Circuit manifest validation and deterministic compilation.
- Generic verifier-owned Composition Gate result validation/evaluation.
- Interface compatibility, currentness, and evidence-admissibility evaluation.
- Deterministic Composition Gate → verification-obligation projection.
- Exact task-local verifier-binding validation without discovery or ranking.
- Successor Contract predecessor/candidate binding and verifier-owned succession-gate
  evaluation.
- Public JSON Schemas for those contracts.

## Non-claims

This package is not a planner, scheduler, capability registry, workflow engine, permission
system, credential store, domain verifier, verifier registry/ranker, generic verifier
executor, RSI controller, universal evaluator, promotion authority, or truth owner.
A mechanically closed circuit or resolved verifier binding does not establish domain
acceptance. Successor gate records are currently caller-declared: even if all reported
statuses agree, neither verifier execution nor evidence authenticity is established.
A declared successor is not globally better or authorized for promotion.

## Consumer boundary

Successor Contract R1 adds a generic representation for an exact predecessor/candidate
transition without moving candidate generation, domain metrics, evaluation semantics,
promotion, release, or Git authority into this package.

## Verification

Run `mise run verify` from this directory.

## Bounded OPA policy example

The mature OPA/Rego example at `policies/research-adopted-r1/` models an
explicitly adopted domain decision composed with current provider delegation.
It is a non-authoritative reference, not a global policy engine or a new
Research-to-permission API. Native `mise run verify` runs its OPA tests.
