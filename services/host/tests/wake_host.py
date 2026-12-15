"""Disposable Host Owner fixture. Invoked in the locked Host interpreter only."""

import json
import os
import re
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

from ordivon_host_v2 import ConflictError, HostV2
from ordivon_host_v2.attention_store import AttentionStore
from ordivon_host_v2.canonical_json import canonical_digest
from ordivon_host_v2.collaboration_inputs import MessageInput, MessageKind, SpaceInput, TopicInput
from ordivon_host_v2.references.actor_store import ActorReferenceStore
from ordivon_host_v2.social_errors import MessageNotFound
from ordivon_host_v2.social_message_records import message_content
from ordivon_host_v2.social_store import SocialStore
from ordivon_host_v2.work_inputs import ActorKind, ActorRefInput

OPERATOR = "actor:agent:wake-test-owner"
OBSERVER = "actor:agent:wake-test-reader"
SPACE = "space:isolated-wake-test"


def main(directory: str, topic: str, action: str) -> None:
    root = Path(directory).resolve(strict=True)
    if root.parent != Path("/var/tmp") or not root.name.startswith("ordivon-gateway-pg-e2e-"):
        raise ValueError("disposable PG required")
    if topic != "topic:gateway:attention":
        raise ValueError("fixed fixture topic required")
    user = "wake_reader" if action in {"observe", "verify"} else "postgres"
    dsn = f"host={root} port=5432 user={user} dbname=wake_host"
    social, attention = SocialStore(dsn), AttentionStore(dsn)
    if action == "prepare":
        os.environ.pop("ORDIVON_HOST_V2_SQLALCHEMY_URL", None)
        os.environ["ORDIVON_HOST_V2_DSN"] = dsn
        command.upgrade(Config("alembic.ini"), "head")
        HostV2(dsn).initialize()
        for actor in [OPERATOR, OBSERVER]:
            ActorReferenceStore(dsn).declare_actor(
                ActorRefInput(actor_ref=actor, actor_kind=ActorKind.AGENT),
                client_request_id=f"declare:{actor}",
            )
        social.create_space(
            SpaceInput(space_ref=SPACE, purpose="isolated wake test", actor_ref=OPERATOR),
            client_request_id="space:test",
        )
        # Follow before creation: a late subscription cannot prove an earlier revision.
        attention.follow(
            actor_ref=OBSERVER,
            target_kind="space",
            target_ref=SPACE,
            client_request_id="follow:test",
        )
        social.create_topic(
            TopicInput(topic_ref=topic, space_ref=SPACE, title="Wake canary", actor_ref=OPERATOR),
            client_request_id="create:test",
        )
        # Unrelated change makes the global high-water mark a wrong revision.
        social.create_topic(
            TopicInput(
                topic_ref=topic + ":other", space_ref=SPACE, title="Noise", actor_ref=OPERATOR
            ),
            client_request_id="create:other",
        )
    elif action in {"closed", "open"}:
        social.set_topic_state(
            topic_ref=topic,
            actor_ref=OPERATOR,
            state=action,
            expected_state="open" if action == "closed" else "closed",
            expected_high_sequence=0,
            client_request_id=f"state:{action}",
        )
    elif action in {"owner-record", "verify"}:
        # Test-only independent Owner command, not a callback handler.
        # Immutable preimage is derived from the approved fixture request.
        event, version = json.load(sys.stdin)
        if (
            not re.fullmatch(r"runtime/linux-pg/job-[0-9a-f-]{36}/[1-9][0-9]*", event)
            or type(version) is not int
            or version < 1
        ):
            raise ValueError("invalid fixture evidence")
        content = dict(
            message_ref="message:isolated-wake",
            space_ref=SPACE,
            topic_ref=topic,
            author_actor_ref=OPERATOR,
            message_kind=MessageKind.FINDING.value,
            body=json.dumps({"request": "wake-owner-receipt", "event": event, "revision": version}),
            recorded_at_ms=1,
        )
        if action == "owner-record":
            social.post_message(MessageInput(**content, client_request_id="owner:receipt"))
        else:
            digest = canonical_digest(message_content(**content))
            try:
                message = social.get_message(content["message_ref"], expected_digest=digest)
            except MessageNotFound, ConflictError:
                print("null")
            else:
                print(json.dumps(message["messageRef"] + ":" + message["messageDigest"]))
    elif action == "observe":

        def revision():
            delta = attention.delta(OBSERVER, after_sequence=0)
            if delta["actorRef"] != OBSERVER or delta["hasMore"]:
                raise ValueError("incomplete Host read")
            (event,) = (
                e
                for e in delta["events"]
                if e["eventKind"] == "topic_change"
                and e["sourceRef"] == topic
                and e["contextRef"] == SPACE
                and e["navigationRef"] == topic
                and "followed_space" in e["reasons"]
            )
            return event["changeSequence"]

        before = revision()
        observed = social.resume_topic(topic, limit=1)["topic"]
        if observed["topicRef"] != topic or observed["spaceRef"] != SPACE or revision() != before:
            raise ValueError("unqualified topic observation")
        print(json.dumps([before, observed["state"]]))
    else:
        raise ValueError("unsupported test setup")


if __name__ == "__main__":
    main(*sys.argv[1:])
