import pytest


@pytest.fixture
def host_reads():
    """Synthetic wire replies, independent of the generated contract."""
    return {
        "message.get": {
            "schemaVersion": 1,
            "kind": "ordivon.host-message-read",
            "spaceRef": "space:demo:one",
            "topicRef": "topic:demo:one",
            "messageRef": "message:demo:one",
            "messageDigest": "sha256:" + "a" * 64,
            "authorActorRef": "actor:demo:one",
            "messageKind": "note",
            "sequence": (1 << 53) - 1,
            "body": "Original Host message",
            "recordedAtMs": 1,
            "createdAt": "2026-12-01T00:00:00Z",
            "truthBoundary": "fixture",
        },
        "work.list": {
            "schemaVersion": 1,
            "kind": "ordivon.host-work-list",
            "works": [{"workRef": "work:demo:one", "revision": 7}],
            "hasMore": True,
            "nextCursor": {
                "beforeUpdatedAt": "2026-12-01T00:00:00Z",
                "beforeWorkRef": "work:demo:one",
            },
            "rankingApplied": False,
            "truthBoundary": "fixture",
        },
    }
