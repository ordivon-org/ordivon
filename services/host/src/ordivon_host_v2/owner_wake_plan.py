"""Read-only Owner planning for Host's singleton Runtime wake metadata."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from typing import Any, Literal

import psycopg

from .postgres_bounds import HOST_WIRE_INT_MAX
from .reserved_wake_scope import (
    WAKE_MESSAGE_PREFIX,
    WAKE_SPACE,
    WAKE_SUBJECT,
    WAKE_TOPIC,
    read_owner_wake_metadata,
)

_SCOPE = (WAKE_SPACE, WAKE_SUBJECT, WAKE_TOPIC)
_NO_GRANT_VERIFIER = "HOST_OWNER_GRANT_VERIFIER_UNAVAILABLE"
_COUNTS = ("space", "topic", "children", "aliases", "bindings", "exact", "prefix", "messages")
_ACTIVE = (1, 1, 1, 1, 1, 1, 0, 0)
_EMPTY = (0,) * len(_COUNTS)
PlanStanding = Literal["EXPECTED_ABSENCE", "EXPECTED_GENERATION"]


class PlanRefused(ValueError):
    """A bounded, non-secret planning outcome."""


@dataclass(frozen=True, slots=True)
class StoreAnchor:
    system_id: str
    database_oid: int
    postmaster_start_micros: int

    def __post_init__(self) -> None:
        if not (
            type(self.system_id) is str
            and self.system_id.isascii()
            and self.system_id.isdecimal()
            and 1 <= len(self.system_id) <= 20
            and self.system_id == str(int(self.system_id))
            and 0 < int(self.system_id) < 2**64
            and type(self.database_oid) is int
            and 0 < self.database_oid < 2**32
            and type(self.postmaster_start_micros) is int
            and 0 < self.postmaster_start_micros <= HOST_WIRE_INT_MAX
        ):
            raise PlanRefused("INVALID_STORE_ANCHOR")


@dataclass(frozen=True, slots=True)
class OwnerWakePlan:
    scope: tuple[str, str, str]
    expected_store: StoreAnchor
    expected_generation: int | None  # None means the caller explicitly expects absence.

    def __post_init__(self) -> None:
        if self.scope != _SCOPE:
            raise PlanRefused("SCOPE_NOT_APPROVED")
        if type(self.expected_store) is not StoreAnchor:
            raise PlanRefused("INVALID_STORE_ANCHOR")
        if self.expected_generation is not None and (
            type(self.expected_generation) is not int
            or not 1 <= self.expected_generation <= HOST_WIRE_INT_MAX
        ):
            raise PlanRefused("INVALID_EXPECTED_GENERATION")


def inspect_native_plan(
    conn: psycopg.Connection[dict[str, Any]], plan: OwnerWakePlan
) -> PlanStanding:
    """Inspect a caller-supplied native Owner session; never manufacture its authority.

    This is a read-only preimage proof, not a holder/issuer/audience attestation.
    The Owner supplies a session in a repeatable, read-only transaction.
    """
    guard = conn.execute(
        """SELECT pg_catalog.inet_client_addr() IS NULL AS native_unix,
           pg_catalog.current_setting('transaction_read_only') = 'on' AS read_only,
           pg_catalog.current_setting('transaction_isolation') IN ('repeatable read','serializable')
               AS stable_snapshot,
           session_user = current_user AS original_role,
           pg_catalog.current_schemas(true) = ARRAY['pg_catalog', 'public']::name[]
               AS exact_host_namespace"""
    ).fetchone()
    if guard is None or not all(
        guard[key] for key in ("native_unix", "read_only", "stable_snapshot", "original_role")
    ):
        raise PlanRefused("NATIVE_OWNER_READ_SNAPSHOT_REQUIRED")
    if not guard["exact_host_namespace"]:
        raise PlanRefused("HOST_NAMESPACE_UNBOUND")

    row = conn.execute(
        """SELECT system_identifier::text AS system_id,
           (SELECT oid::int8 FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database())
               AS database_oid,
           (EXTRACT(EPOCH FROM pg_catalog.pg_postmaster_start_time()) * 1000000)::int8
               AS postmaster_start_micros
           FROM pg_catalog.pg_control_system()"""
    ).fetchone()
    if row is None or StoreAnchor(**row) != plan.expected_store:
        raise PlanRefused("DATABASE_STANDING_CHANGED")

    pair = {
        "space": WAKE_SPACE,
        "subject": WAKE_SUBJECT,
        "topic": WAKE_TOPIC,
        "prefix": WAKE_MESSAGE_PREFIX,
    }
    found = conn.execute(
        """SELECT
           (SELECT count(*) FROM public.spaces WHERE space_ref=%(space)s) AS space,
           (SELECT count(*) FROM public.topics WHERE topic_ref=%(topic)s) AS topic,
           (SELECT count(*) FROM public.topics WHERE space_ref=%(space)s) AS children,
           (SELECT count(*) FROM public.space_subjects WHERE subject_ref=%(subject)s) AS aliases,
           (SELECT count(*) FROM public.space_subjects WHERE space_ref=%(space)s) AS bindings,
           (SELECT count(*) FROM public.space_subjects
                      WHERE space_ref=%(space)s AND subject_ref=%(subject)s) AS exact,
           (SELECT count(*) FROM public.messages
                      WHERE pg_catalog.starts_with(message_ref,%(prefix)s)) AS prefix,
           (SELECT count(*) FROM public.messages
                      WHERE space_ref=%(space)s OR topic_ref=%(topic)s) AS messages""",
        pair,
    ).fetchone()
    if found is None:
        raise PlanRefused("NAMESPACE_UNOBSERVED")
    counts = tuple(found[key] for key in _COUNTS)
    if plan.expected_generation is None:
        if counts != _EMPTY:
            raise PlanRefused("EXPECTED_ABSENCE_MISMATCH")
        return "EXPECTED_ABSENCE"
    if counts != _ACTIVE:
        raise PlanRefused("EXPECTED_NAMESPACE_MISMATCH")
    meta = read_owner_wake_metadata(
        conn,
        space=WAKE_SPACE,
        subject=WAKE_SUBJECT,
        topic=WAKE_TOPIC,
        generation=plan.expected_generation,
    )
    if meta is None or meta["state"] != "open":
        raise PlanRefused("EXPECTED_GENERATION_MISMATCH")
    return "EXPECTED_GENERATION"


def main(argv: list[str] | None = None) -> int:
    """Package-Owner planning entry, deliberately neither an MCP Tool nor an issuer."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--space")
    parser.add_argument("--subject")
    parser.add_argument("--topic")
    parser.add_argument("--store-system-id")
    parser.add_argument("--database-oid", type=int)
    parser.add_argument("--postmaster-start-micros", type=int)
    expected = parser.add_mutually_exclusive_group()
    expected.add_argument("--expect-absent", action="store_true")
    expected.add_argument("--expect-generation", type=int)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    def emit(status: str, reason: str) -> None:
        print(
            json.dumps(
                {
                    "status": status,
                    "reason": reason,
                    "applyAllowed": False,
                    "productionMutated": False,
                },
                sort_keys=True,
            )
        )

    # The product has no trusted cross-owner grant verifier. A caller's CLI,
    # local root, PostgreSQL role, or copied grant is not an authorization.
    # No connection or write operation precedes this refusal.
    if args.apply:
        emit("REFUSED", _NO_GRANT_VERIFIER)
        return 3
    try:
        if not args.expect_absent and args.expect_generation is None:
            raise PlanRefused("EXPLICIT_PREIMAGE_REQUIRED")
        if not all((args.space, args.subject, args.topic)):
            raise PlanRefused("SCOPE_NOT_APPROVED")
        if (
            args.store_system_id is None
            or args.database_oid is None
            or args.postmaster_start_micros is None
        ):
            raise PlanRefused("INVALID_STORE_ANCHOR")
        OwnerWakePlan(
            (args.space, args.subject, args.topic),
            StoreAnchor(args.store_system_id, args.database_oid, args.postmaster_start_micros),
            args.expect_generation,
        )
    except PlanRefused as error:
        emit("REFUSED", str(error))
        return 3
    emit("READ_ONLY_PLAN", "NATIVE_OWNER_READ_SESSION_REQUIRED")
    return 0
