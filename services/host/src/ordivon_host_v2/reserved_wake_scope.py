"""Host's singleton system wake resource. It is never a Social MCP audience.

Stock Host requests (including the protected transport) use the public shape.
The standing system source is metadata-only: no Messages or additional Topics.
Native DB administration remains trusted and separate from the MCP audience.
Public business projections are filtered; the shared change clock is not private.
"""

from __future__ import annotations

import re
from typing import Any, TypedDict

import psycopg

from .errors import InvalidArgumentError
from .postgres_bounds import HOST_WIRE_INT_MAX
from .social_errors import SpaceNotFound, TopicNotFound

WAKE_SPACE = "space:gateway:attention-system"
WAKE_TOPIC = "topic:gateway:attention"
WAKE_SUBJECT = "subject:gateway:attention-system"
WAKE_MESSAGE_PREFIX = "message:gateway:attention-system:"
_HIDDEN = (WAKE_SPACE, WAKE_TOPIC, WAKE_SUBJECT)
_SQL_IDENTIFIER = re.compile(r"(?:[a-z][a-z_]*\.)?[a-z][a-z_]*\Z")


def reject_reserved(
    *, space: str | None = None, topic: str | None = None, subject: str | None = None
) -> None:
    if space == WAKE_SPACE:
        raise SpaceNotFound(space)
    if topic == WAKE_TOPIC:
        raise TopicNotFound(topic)
    if subject is not None and (subject in _HIDDEN or subject.startswith(WAKE_MESSAGE_PREFIX)):
        raise InvalidArgumentError("reserved Host system reference is unavailable")


def reject_reserved_target(kind: str, ref: str) -> None:
    if kind == "space":
        reject_reserved(space=ref)
    elif kind == "topic":
        reject_reserved(topic=ref)


def _column(name: str) -> str:
    # SQL column selectors come only from Host source, not from an MCP request.
    if not _SQL_IDENTIFIER.fullmatch(name):
        raise ValueError("invalid Host scope column")
    return name


def visible_space(column: str = "space_ref") -> str:
    return f"{_column(column)} IS DISTINCT FROM '{WAKE_SPACE}'"


def visible_topic(column: str = "topic_ref") -> str:
    return f"{_column(column)} IS DISTINCT FROM '{WAKE_TOPIC}'"


def visible_scope(space: str = "space_ref", topic: str = "topic_ref") -> str:
    return f"({visible_space(space)} AND {visible_topic(topic)})"


def visible_reference(column: str) -> str:
    refs = ", ".join(f"'{ref}'" for ref in _HIDDEN)
    name = _column(column)
    return (
        f"({name} IS NULL OR ({name} NOT IN ({refs}) "
        f"AND left({name},{len(WAKE_MESSAGE_PREFIX)}) <> '{WAKE_MESSAGE_PREFIX}'))"
    )


def visible_message_relation(source: str, target: str, relation: str = "relation") -> str:
    source, target, relation = _column(source), _column(target), _column(relation)
    # An opaque reference is never an existence check. Suppress the private
    # namespace even before it exists, rather than branching on a hidden row.
    return (
        f"({visible_reference(target)} AND NOT EXISTS (SELECT 1 FROM messages private_message "
        f"WHERE (private_message.message_ref={source} OR "
        f"({relation} IN ('reply_to','acknowledges','supersedes') AND private_message.message_ref={target})) "
        f"AND NOT {visible_scope('private_message.space_ref', 'private_message.topic_ref')}))"
    )


class OwnerWakeMetadata(TypedDict):
    spaceRef: str
    subjectRef: str
    topicRef: str
    state: str
    generation: int


def read_owner_wake_metadata(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    space: str,
    subject: str,
    topic: str,
    generation: int,
) -> OwnerWakeMetadata | None:
    """Qualify standing Owner metadata after provisioning or restore, before use.

    Return only Space, Subject, Topic, state and generation from one snapshot.
    None refuses use; no rows or repairs are attempted for an unqualified scope.
    Disallow every Message in scope and any reserved Message prefix in the
    shared store, including captured/imported data. Synthetic high-coverage
    receipt fixtures are not eligible standing sources.

    The trusted native caller binds actor, issuer and audience independently.
    SQL checks the data and transaction, not an identity signature or grant.
    Not a Tool; do not expose through either stock service bearer. The trusted
    DB administrator and restore path remain inside the trust boundary.
    """
    if (
        (space, subject, topic) != (WAKE_SPACE, WAKE_SUBJECT, WAKE_TOPIC)
        or type(generation) is not int
        or not 1 <= generation <= HOST_WIRE_INT_MAX
    ):
        return None
    guard = conn.execute(
        "SELECT current_setting('transaction_read_only') AS read_only, "
        "inet_client_addr() IS NULL AS native_unix"
    ).fetchone()
    if guard is None or guard["read_only"] != "on" or not guard["native_unix"]:
        return None
    row = conn.execute(
        """
        SELECT t.space_ref,t.topic_ref,t.state,t.change_sequence
        FROM topics t
        WHERE t.space_ref=%(space)s AND t.topic_ref=%(topic)s AND t.change_sequence=%(generation)s
          AND EXISTS (SELECT 1 FROM space_subjects s
                      WHERE s.space_ref=t.space_ref AND s.subject_ref=%(subject)s)
          AND NOT EXISTS (SELECT 1 FROM space_subjects s
                          WHERE (s.space_ref=t.space_ref AND s.subject_ref<>%(subject)s)
                             OR (s.space_ref<>t.space_ref AND s.subject_ref=%(subject)s))
          AND NOT EXISTS (SELECT 1 FROM topics other
                          WHERE other.space_ref=t.space_ref AND other.topic_ref<>t.topic_ref)
          AND NOT EXISTS (SELECT 1 FROM messages m
                          WHERE m.space_ref=t.space_ref OR m.topic_ref=t.topic_ref
                             OR starts_with(m.message_ref,%(message_prefix)s))
        """,
        {
            "space": space,
            "topic": topic,
            "generation": generation,
            "subject": subject,
            "message_prefix": WAKE_MESSAGE_PREFIX,
        },
    ).fetchone()
    if row is None:
        return None
    return {
        "spaceRef": row["space_ref"],
        "subjectRef": subject,
        "topicRef": row["topic_ref"],
        "state": row["state"],
        "generation": int(row["change_sequence"]),
    }
