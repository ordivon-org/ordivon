"""Disposable Host Owner fixture. Invoked in the locked Host interpreter only."""

import json
import os
import re
import sys
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from psycopg.rows import dict_row

from ordivon_host_v2 import HostV2
from ordivon_host_v2.canonical_json import canonical_digest
from ordivon_host_v2.collaboration_inputs import MessageKind, SpaceInput, TopicInput
from ordivon_host_v2.references.actor_store import ActorReferenceStore
from ordivon_host_v2.reserved_wake_scope import (
    WAKE_MESSAGE_PREFIX,
    WAKE_SPACE,
    WAKE_SUBJECT,
    WAKE_TOPIC,
    read_owner_wake_metadata,
)
from ordivon_host_v2.social_message_records import message_content, verified_message_wire
from ordivon_host_v2.social_store import SocialStore
from ordivon_host_v2.work_inputs import ActorKind, ActorRefInput

OPERATOR = "actor:agent:wake-test-owner"
NOISE_SPACE = "space:isolated-wake-test"


def main(directory: str, topic: str, action: str) -> None:
    root = Path(directory).resolve(strict=True)
    if root.parent != Path("/var/tmp") or not root.name.startswith("ordivon-gateway-pg-e2e-"):
        raise ValueError("disposable PG required")
    if topic != WAKE_TOPIC:
        raise ValueError("fixed fixture topic required")
    user = (
        "wake_reader" if action in {"observe", "verify", "observe-fixture-receipt"} else "postgres"
    )
    dsn = f"host={root} port=5432 user={user} dbname=wake_host"
    if action == "prepare":
        os.environ.pop("ORDIVON_HOST_V2_SQLALCHEMY_URL", None)
        os.environ["ORDIVON_HOST_V2_DSN"] = dsn
        command.upgrade(Config("alembic.ini"), "head")
        HostV2(dsn).initialize()
        ActorReferenceStore(dsn).declare_actor(
            ActorRefInput(actor_ref=OPERATOR, actor_kind=ActorKind.AGENT),
            client_request_id=f"declare:{OPERATOR}",
        )
        # Only the separately owned disposable DB setup speaks for the reserved
        # root. Generic Host Social tools cannot create or update these rows.
        with psycopg.connect(dsn) as db:
            db.execute(
                "INSERT INTO spaces(space_ref,purpose,created_by_actor_ref) VALUES (%s,%s,%s)",
                (WAKE_SPACE, "disposable owner fixture", OPERATOR),
            )
            db.execute(
                "INSERT INTO space_subjects(space_ref,subject_ref) VALUES (%s,%s)",
                (WAKE_SPACE, WAKE_SUBJECT),
            )
            db.execute(
                "INSERT INTO topics(topic_ref,space_ref,title,state,created_by_actor_ref) "
                "VALUES (%s,%s,'Wake canary','open',%s)",
                (WAKE_TOPIC, WAKE_SPACE, OPERATOR),
            )
            db.execute("GRANT SELECT (space_ref,subject_ref) ON space_subjects TO wake_reader")
        # A later ordinary change means the global high-water mark is not the
        # reserved Topic generation, even with no stock Attention disclosure.
        social = SocialStore(dsn)
        social.create_space(
            SpaceInput(
                space_ref=NOISE_SPACE, purpose="isolated wake test noise", actor_ref=OPERATOR
            ),
            client_request_id="space:test-noise",
        )
        social.create_topic(
            TopicInput(
                topic_ref=topic + ":other", space_ref=NOISE_SPACE, title="Noise", actor_ref=OPERATOR
            ),
            client_request_id="create:other",
        )
    elif action in {"closed", "open"}:
        expected = "open" if action == "closed" else "closed"
        with psycopg.connect(dsn) as db:
            updated = db.execute(
                "UPDATE topics SET state=%s,updated_at=clock_timestamp(),"
                "change_sequence=swf_next_change_sequence() "
                "WHERE topic_ref=%s AND space_ref=%s AND state=%s "
                "AND NOT EXISTS (SELECT 1 FROM messages WHERE topic_ref=%s)",
                (action, WAKE_TOPIC, WAKE_SPACE, expected, WAKE_TOPIC),
            )
            if updated.rowcount != 1:
                raise ValueError("unqualified fixture lifecycle transition")
    elif action in {"owner-record", "verify", "observe-fixture-receipt"}:
        event, version = json.load(sys.stdin)
        if (
            not re.fullmatch(r"runtime/linux-pg/job-[0-9a-f-]{36}/[1-9][0-9]*", event)
            or type(version) is not int
            or version < 1
        ):
            raise ValueError("invalid fixture evidence")
        content = dict(
            message_ref=f"{WAKE_MESSAGE_PREFIX}isolated-wake",
            space_ref=WAKE_SPACE,
            topic_ref=WAKE_TOPIC,
            author_actor_ref=OPERATOR,
            message_kind=MessageKind.FINDING.value,
            body=json.dumps({"request": "wake-owner-receipt", "event": event, "revision": version}),
            recorded_at_ms=1,
        )
        digest = canonical_digest(message_content(**content))
        with psycopg.connect(dsn, row_factory=dict_row) as db:
            if action == "owner-record":
                locked = db.execute(
                    "SELECT 1 FROM topics WHERE topic_ref=%s AND space_ref=%s "
                    "AND state='open' AND change_sequence=%s FOR NO KEY UPDATE",
                    (WAKE_TOPIC, WAKE_SPACE, version),
                ).fetchone()
                if locked is None:
                    raise ValueError("fixture receipt requires the current open generation")
                db.execute(
                    "INSERT INTO messages(message_ref,client_request_id,space_ref,topic_ref,author_actor_ref,"
                    "message_kind,body,message_digest,recorded_at_ms) VALUES (%s,'owner:receipt',%s,%s,%s,%s,%s,%s,%s) "
                    "ON CONFLICT (message_ref) DO NOTHING",
                    (
                        content["message_ref"],
                        WAKE_SPACE,
                        WAKE_TOPIC,
                        OPERATOR,
                        content["message_kind"],
                        content["body"],
                        digest,
                        content["recorded_at_ms"],
                    ),
                )
            else:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            row = db.execute(
                "SELECT sequence,message_ref,space_ref,topic_ref,author_actor_ref,message_kind,"
                "body,message_digest,recorded_at_ms,created_at FROM messages "
                "WHERE message_ref=%s AND space_ref=%s AND topic_ref=%s",
                (content["message_ref"], WAKE_SPACE, WAKE_TOPIC),
            ).fetchone()
            qualified = row is not None and verified_message_wire(row)["messageDigest"] == digest
            if action == "owner-record" and not qualified:
                raise ValueError("conflicting immutable disposable Owner receipt")
            if action == "verify":
                print(json.dumps(f"{content['message_ref']}:{digest}" if qualified else None))
            elif action == "observe-fixture-receipt":
                # This test-only recovery has already written its synthetic
                # receipt. The standing Owner gate deliberately cannot admit it.
                native = db.execute(
                    "SELECT t.change_sequence,t.state FROM topics t "
                    "WHERE t.topic_ref=%s AND t.space_ref=%s AND t.change_sequence=%s "
                    "AND t.state='open' AND EXISTS (SELECT 1 FROM space_subjects s "
                    "WHERE s.space_ref=t.space_ref AND s.subject_ref=%s) "
                    "AND (SELECT count(*) FROM messages WHERE space_ref=t.space_ref)=1",
                    (WAKE_TOPIC, WAKE_SPACE, version, WAKE_SUBJECT),
                ).fetchone()
                if not qualified or native is None:
                    raise ValueError("unqualified synthetic receipt recovery")
                print(json.dumps([native["change_sequence"], native["state"]]))
    elif action == "observe":
        with psycopg.connect(dsn, row_factory=dict_row) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            current = db.execute(
                "SELECT change_sequence FROM topics WHERE topic_ref=%s AND space_ref=%s",
                (WAKE_TOPIC, WAKE_SPACE),
            ).fetchone()
            if current is None:
                raise ValueError("unqualified topic observation")
            meta = read_owner_wake_metadata(
                db,
                space=WAKE_SPACE,
                subject=WAKE_SUBJECT,
                topic=WAKE_TOPIC,
                generation=current["change_sequence"],
            )
            if meta is None:
                raise ValueError("unqualified topic observation")
            print(json.dumps([meta["generation"], meta["state"]]))
    else:
        raise ValueError("unsupported test setup")


if __name__ == "__main__":
    main(*sys.argv[1:])
