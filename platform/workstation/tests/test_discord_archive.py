from __future__ import annotations

import json
from pathlib import Path

import pytest

from workstation.discord_archive import DiscordArchive

FIXTURES = Path(__file__).parent / "fixtures" / "discord_archive"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def complete_manifest(*, message_count: int = 2, attachments: int = 2) -> dict:
    return {
        "standing": "SNAPSHOT_COMPLETE",
        "scopeDiscoveryComplete": True,
        "requestedLowerMessageId": None,
        "requestedUpperMessageId": "100000000000000999",
        "oldestObservedMessageId": "100000000000000101",
        "newestObservedMessageId": "100000000000000102",
        "messageCount": message_count,
        "pageCount": 1,
        "discoveredThreads": 0,
        "completedThreads": 0,
        "skippedContainers": 0,
        "deniedContainers": 0,
        "failedContainers": 0,
        "lowerTerminalProven": True,
        "upperFenceProven": True,
        "paginationTerminalProven": True,
        "filterApplied": False,
        "contentRepresentation": "DISCORD_MARKDOWN",
        "messageFidelityStanding": "TEXT_COMPLETE",
        "rawEvidenceKind": "DCE_EXPORT_JSON",
        "versionObservationStanding": "OBSERVED_ONLY",
        "attachmentExpected": attachments,
        "attachmentStored": 0,
        "attachmentsRequired": False,
        "continuityProven": False,
        "gaps": [],
    }


def partial_manifest() -> dict:
    data = complete_manifest(message_count=1, attachments=1)
    data.update(
        {
            "standing": "PARTIAL",
            "failedContainers": 1,
            "gaps": [
                {
                    "kind": "EXPORT_FAILURE",
                    "bounded": True,
                    "reason": "synthetic known channel failure",
                    "affectedPredicate": "message-content",
                }
            ],
        }
    )
    return data


@pytest.fixture
def archive(tmp_path: Path) -> DiscordArchive:
    store = DiscordArchive(tmp_path / "archive.sqlite")
    yield store
    store.close()


def import_v1(archive: DiscordArchive) -> dict:
    return archive.import_dce_text(
        read_fixture("dce_v1.json"),
        coverage_manifest=complete_manifest(),
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )


def test_schema_contains_required_tables_and_single_version_fts(archive: DiscordArchive) -> None:
    names = {
        row[0]
        for row in archive.conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
        )
    }
    required = {
        "guilds",
        "channels",
        "threads",
        "users",
        "messages",
        "message_versions",
        "attachments",
        "reactions",
        "mentions",
        "reply_edges",
        "ingest_runs",
        "checkpoints",
        "coverage",
        "coverage_proofs",
        "coverage_gaps",
        "raw_events",
        "blobs",
        "ingest_pages",
        "message_versions_fts",
    }
    assert required <= names
    assert "messages_fts" not in names


def test_dce_import_preserves_exact_snowflake_and_raw_export_evidence(
    archive: DiscordArchive,
) -> None:
    result = import_v1(archive)
    assert result["coverageStanding"] == "SNAPSHOT_COMPLETE"
    message = archive.message("100000000000000101")
    assert message is not None
    assert message["messageId"] == "100000000000000101"
    assert message["authorId"] == "100000000000000201"

    root = archive.conn.execute(
        "SELECT evidence_kind, payload_json, payload_sha256 "
        "FROM raw_events WHERE event_kind='DCE_EXPORT_ARTIFACT'"
    ).fetchone()
    assert root is not None
    assert root["evidence_kind"] == "DCE_EXPORT_JSON"
    assert root["payload_json"] == read_fixture("dce_v1.json")
    assert len(root["payload_sha256"]) == 64

    source = archive.source("100000000000000101")
    assert source["rawPayloadIncluded"] is False
    assert source["evidence"][0]["evidenceKind"] == "DCE_MESSAGE_DERIVED"
    assert "payload_json" not in source["evidence"][0]


def test_identical_reimport_is_idempotent_without_duplicate_version(
    archive: DiscordArchive,
) -> None:
    first = import_v1(archive)
    second = import_v1(archive)
    assert first["versionsCreated"] == 2
    assert second["versionsCreated"] == 0
    assert second["messagesCreated"] == 0
    assert second["idempotentReplay"] is True
    assert archive.conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 2
    assert archive.conn.execute("SELECT count(*) FROM message_versions").fetchone()[0] == 2
    assert (
        archive.conn.execute("SELECT count(*) FROM message_version_observations").fetchone()[0]
        == 2
    )


def test_edit_creates_new_observed_version_current_and_history_search_split(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    archive.import_dce_text(
        read_fixture("dce_v2_edited_partial.json"),
        coverage_manifest=partial_manifest(),
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )
    message = archive.message("100000000000000101", version_scope="ALL_OBSERVED")
    assert message is not None
    assert message["content"] == "new deployment gate gamma"
    assert len(message["versions"]) == 2

    current_old = archive.search(
        "old", channel_id="100000000000000010", version_scope="CURRENT"
    )
    assert current_old["messages"] == []
    assert current_old["absence"]["classification"] == (
        "NO_MATCH_IN_INCOMPLETE_OR_UNKNOWN_SCOPE"
    )

    history_old = archive.search(
        "old",
        channel_id="100000000000000010",
        version_scope="ALL_OBSERVED",
        state="ANY",
    )
    assert [item["messageId"] for item in history_old["messages"]] == [
        "100000000000000101"
    ]
    assert "old release gate alpha" == history_old["messages"][0]["content"]

    current_new = archive.search(
        "deployment", channel_id="100000000000000010", version_scope="CURRENT"
    )
    assert [item["messageId"] for item in current_new["messages"]] == [
        "100000000000000101"
    ]


def test_missing_from_later_partial_dce_export_does_not_tombstone(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    archive.import_dce_text(
        read_fixture("dce_v2_edited_partial.json"),
        coverage_manifest=partial_manifest(),
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )
    message = archive.message("100000000000000102")
    assert message is not None
    assert message["state"] == "PRESENT"
    assert message["deletedAtMs"] is None


def test_explicit_delete_tombstones_without_destroying_version_and_later_snapshot_does_not_revive(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    archive.observe_delete(
        message_id="100000000000000101",
        observed_at_ms=1791536400000,
        source_payload={"id": "100000000000000101", "kind": "MESSAGE_DELETE"},
        checkpoint={
            "scopeType": "channel",
            "scopeId": "100000000000000010",
            "streamKind": "incremental",
            "newestSeenMessageId": "100000000000000101",
            "reachedBoundary": False,
        },
    )
    deleted = archive.message("100000000000000101", version_scope="ALL_OBSERVED")
    assert deleted is not None
    assert deleted["state"] == "DELETED"
    assert len(deleted["versions"]) == 1

    default_search = archive.search(
        "release", channel_id="100000000000000010", version_scope="ALL_OBSERVED"
    )
    assert default_search["messages"] == []

    audit_search = archive.search(
        "release",
        channel_id="100000000000000010",
        version_scope="ALL_OBSERVED",
        state="ANY",
    )
    assert audit_search["messages"][0]["state"] == "DELETED"

    import_v1(archive)
    assert archive.message("100000000000000101")["state"] == "DELETED"


def test_delete_event_and_checkpoint_are_atomic_on_failure(
    archive: DiscordArchive,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import_v1(archive)
    before_events = archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0]

    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("synthetic checkpoint failure")

    monkeypatch.setattr(archive, "_upsert_checkpoint", explode)
    with pytest.raises(RuntimeError, match="checkpoint failure"):
        archive.observe_delete(
            message_id="100000000000000101",
            observed_at_ms=1791536401000,
            source_payload={"id": "100000000000000101", "kind": "MESSAGE_DELETE"},
            checkpoint={
                "scopeType": "channel",
                "scopeId": "100000000000000010",
                "streamKind": "incremental",
            },
        )

    assert archive.message("100000000000000101")["state"] == "PRESENT"
    assert archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == before_events
    assert archive.conn.execute("SELECT count(*) FROM checkpoints").fetchone()[0] == 0


def test_attachment_metadata_is_not_blob_and_signed_query_is_not_projected(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    result = archive.attachments("100000000000000101")
    attachment = result["attachments"][0]
    assert attachment["contentStanding"] == "METADATA_ONLY"
    assert attachment["digest"] is None
    assert attachment["localBlobRef"] is None
    assert attachment["remoteLocatorStanding"] == "REDACTED"
    assert attachment["remoteLocator"] == (
        "https://cdn.discordapp.com/attachments/100/301/file.txt"
    )
    rendered = json.dumps(result)
    assert "sig=" not in rendered
    assert "?ex=" not in rendered
    assert "not-a-secret" not in rendered

    source = json.dumps(archive.source("100000000000000101"))
    assert "cdn.discordapp.com" not in source
    assert "not-a-secret" not in source


def test_content_addressed_attachment_store_deduplicates_bytes(
    archive: DiscordArchive, tmp_path: Path
) -> None:
    import_v1(archive)
    blob_root = tmp_path / "blobs"
    first = archive.archive_attachment_bytes(
        message_id="100000000000000101",
        attachment_id="100000000000000301",
        data=b"hello",
        blob_root=blob_root,
        detected_mime="text/plain",
    )
    second = archive.archive_attachment_bytes(
        message_id="100000000000000102",
        attachment_id="100000000000000302",
        data=b"hello",
        blob_root=blob_root,
        detected_mime="text/plain",
    )
    assert first["contentStanding"] == "ARCHIVED"
    assert archive.coverage(channel_id="100000000000000010")["coverage"][
        "attachmentStored"
    ] == 2
    assert second["sha256"] == first["sha256"]
    assert archive.conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 1
    assert (blob_root / first["localBlobRef"]).read_bytes() == b"hello"


def test_attachment_size_mismatch_fails_closed(
    archive: DiscordArchive, tmp_path: Path
) -> None:
    import_v1(archive)
    result = archive.archive_attachment_bytes(
        message_id="100000000000000101",
        attachment_id="100000000000000301",
        data=b"wrong-size",
        blob_root=tmp_path / "blobs",
    )
    assert result["contentStanding"] == "FAILED"
    assert result["reason"] == "SIZE_MISMATCH"
    assert archive.attachments("100000000000000101")["attachments"][0][
        "contentStanding"
    ] == "FAILED"


def test_negative_search_complete_vs_partial_coverage(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    complete = archive.search("definitelyabsent", channel_id="100000000000000010")
    assert complete["messages"] == []
    assert complete["retrieval"]["supportsAbsenceClaim"] is True
    assert complete["absence"]["classification"] == "NO_MATCH_IN_CURRENT_COMPLETE_SCOPE"

    archive.import_dce_text(
        read_fixture("dce_v2_edited_partial.json"),
        coverage_manifest=partial_manifest(),
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )
    partial = archive.search("definitelyabsent", channel_id="100000000000000010")
    assert partial["retrieval"]["supportsAbsenceClaim"] is False
    assert partial["absence"]["classification"] == "NO_MATCH_IN_INCOMPLETE_OR_UNKNOWN_SCOPE"
    assert partial["coverage"]["standing"] == "PARTIAL"


def test_unknown_discovery_dominates_claimed_complete(
    archive: DiscordArchive,
) -> None:
    manifest = complete_manifest()
    manifest["scopeDiscoveryComplete"] = False
    result = archive.import_dce_text(
        read_fixture("dce_v1.json"),
        coverage_manifest=manifest,
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )
    assert result["coverageStanding"] == "UNKNOWN"
    search = archive.search("absent", channel_id="100000000000000010")
    assert search["absence"]["classification"] == "NO_MATCH_IN_INCOMPLETE_OR_UNKNOWN_SCOPE"


def test_filter_or_noncanonical_text_representation_blocks_absence_claim(
    archive: DiscordArchive,
) -> None:
    manifest = complete_manifest()
    manifest["filterApplied"] = True
    manifest["filterSpec"] = "content:needle"
    archive.import_dce_text(
        read_fixture("dce_v1.json"),
        coverage_manifest=manifest,
        source_version="2.48",
        content_representation="FORMATTED_TEXT",
    )
    result = archive.search("absent", channel_id="100000000000000010")
    assert result["retrieval"]["supportsAbsenceClaim"] is False


def test_fts_desync_blocks_negative_and_rebuild_restores_results(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    assert archive.fts_integrity() is True
    archive.conn.execute("DELETE FROM message_versions_fts")
    archive.conn.commit()

    broken = archive.search("release", channel_id="100000000000000010")
    assert broken["messages"] == []
    assert broken["retrieval"]["indexStanding"] == "STALE_OR_UNKNOWN"
    assert broken["absence"]["classification"] == "UNKNOWN_DUE_TO_INDEX"

    archive.rebuild_fts()
    repaired = archive.search("release", channel_id="100000000000000010")
    assert [item["messageId"] for item in repaired["messages"]] == [
        "100000000000000101"
    ]
    assert repaired["retrieval"]["indexStanding"] == "CURRENT"


def test_reopen_repairs_missing_initial_fts_projection(tmp_path: Path) -> None:
    db_path = tmp_path / "archive.sqlite"
    first = DiscordArchive(db_path)
    import_v1(first)
    first.conn.execute("DELETE FROM message_versions_fts")
    first.conn.execute(
        "UPDATE archive_state SET index_high_sequence = 0 WHERE singleton = 1"
    )
    first.conn.commit()
    first.close()

    reopened = DiscordArchive(db_path)
    try:
        result = reopened.search("release", channel_id="100000000000000010")
        assert [item["messageId"] for item in result["messages"]] == [
            "100000000000000101"
        ]
        assert result["retrieval"]["indexStanding"] == "CURRENT"
    finally:
        reopened.close()


def test_decimal_snowflake_order_key_avoids_lexical_length_trap(
    archive: DiscordArchive,
) -> None:
    document = {
        "guild": {"id": "100000000000000001", "name": "Synthetic Guild"},
        "channel": {"id": "100000000000000010", "type": "GuildTextChat", "name": "archive"},
        "exportedAt": "2026-10-09T11:00:00+00:00",
        "messages": [
            {
                "id": "100000000000000000",
                "timestamp": "2026-10-09T11:00:00+00:00",
                "content": "eighteen",
                "author": {"id": "100000000000000201", "name": "alice"},
            },
            {
                "id": "99999999999999999",
                "timestamp": "2026-10-09T11:00:00+00:00",
                "content": "seventeen",
                "author": {"id": "100000000000000201", "name": "alice"},
            },
        ],
    }
    manifest = complete_manifest(message_count=2, attachments=0)
    manifest["oldestObservedMessageId"] = "99999999999999999"
    manifest["newestObservedMessageId"] = "100000000000000000"
    archive.import_dce_text(
        json.dumps(document),
        coverage_manifest=manifest,
        content_representation="DISCORD_MARKDOWN",
    )
    timeline = archive.timeline(channel_id="100000000000000010")
    ordered = [
        item["messageId"]
        for item in timeline["messages"]
        if item["messageId"] in {"99999999999999999", "100000000000000000"}
    ]
    assert ordered == ["99999999999999999", "100000000000000000"]


def test_reply_target_can_arrive_later_and_context_resolves_ancestor(
    archive: DiscordArchive,
) -> None:
    child = {
        "guild": {"id": "100000000000000001", "name": "Synthetic Guild"},
        "channel": {"id": "100000000000000010", "type": "GuildTextChat", "name": "archive"},
        "exportedAt": "2026-10-09T12:00:00+00:00",
        "messages": [
            {
                "id": "100000000000000500",
                "timestamp": "2026-10-09T12:00:00+00:00",
                "content": "child first",
                "author": {"id": "100000000000000202", "name": "bob"},
                "reference": {
                    "type": "Reply",
                    "messageId": "100000000000000400",
                    "channelId": "100000000000000010",
                    "guildId": "100000000000000001",
                },
            }
        ],
    }
    archive.import_dce_text(json.dumps(child), coverage_manifest=partial_manifest())
    assert archive.neighbors("100000000000000500")["replyTo"] == "100000000000000400"
    unresolved = archive.context("100000000000000500")
    assert unresolved["replyAncestors"] == [
        {"messageId": "100000000000000400", "state": "UNRESOLVED_REFERENCE"}
    ]

    parent = {
        "guild": child["guild"],
        "channel": child["channel"],
        "exportedAt": "2026-10-09T12:01:00+00:00",
        "messages": [
            {
                "id": "100000000000000400",
                "timestamp": "2026-10-09T11:59:00+00:00",
                "content": "parent later",
                "author": {"id": "100000000000000201", "name": "alice"},
            }
        ],
    }
    archive.import_dce_text(json.dumps(parent), coverage_manifest=partial_manifest())
    resolved = archive.context("100000000000000500")
    assert resolved["replyAncestors"][0]["messageId"] == "100000000000000400"
    edge = archive.conn.execute(
        "SELECT resolved_target_pk FROM reply_edges WHERE target_message_id = ?",
        ("100000000000000400",),
    ).fetchone()
    assert edge is not None and edge[0] is not None


def test_null_reference_message_id_does_not_fabricate_reply_edge(
    archive: DiscordArchive,
) -> None:
    document = json.loads(read_fixture("dce_v1.json"))
    document["messages"] = [document["messages"][0]]
    document["messages"][0]["reference"] = {
        "type": "Reply",
        "messageId": None,
        "channelId": "100000000000000010",
        "guildId": "100000000000000001",
    }
    archive.import_dce_text(
        json.dumps(document),
        coverage_manifest=complete_manifest(message_count=1, attachments=1),
    )
    assert archive.conn.execute("SELECT count(*) FROM reply_edges").fetchone()[0] == 0


def test_thread_parent_mapping_uses_category_id_as_parent_container_not_category_semantics(
    archive: DiscordArchive,
) -> None:
    manifest = complete_manifest(message_count=1, attachments=0)
    result = archive.import_dce_text(
        read_fixture("dce_thread.json"),
        coverage_manifest=manifest,
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )
    assert result["coverageStanding"] == "SNAPSHOT_COMPLETE"
    thread = archive.conn.execute(
        "SELECT parent_channel_id FROM threads WHERE thread_id = ?",
        ("100000000000000020",),
    ).fetchone()
    assert thread is not None
    assert thread["parent_channel_id"] == "100000000000000010"
    coverage = archive.coverage(thread_id="100000000000000020")
    assert coverage["coverage"]["scopeType"] == "thread"


def test_malformed_import_rolls_back_without_partial_ingest_run(
    archive: DiscordArchive,
) -> None:
    with pytest.raises(ValueError, match="messages"):
        archive.import_dce_text(read_fixture("dce_malformed.json"))
    assert archive.conn.execute("SELECT count(*) FROM ingest_runs").fetchone()[0] == 0
    assert archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 0


def test_no_replace_semantics_in_archive_source_or_migration() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "workstation" / "discord_archive.py").read_text(encoding="utf-8")
    migration = (
        root / "discord_archive" / "migrations" / "001_initial.sql"
    ).read_text(encoding="utf-8")
    assert "INSERT OR REPLACE" not in source.upper()
    assert "INSERT OR REPLACE" not in migration.upper()


def test_fts_external_content_integrity_and_foreign_key_check(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    assert archive.fts_integrity() is True
    assert archive.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    integrity = archive.conn.execute("PRAGMA integrity_check").fetchone()[0]
    assert integrity == "ok"


def test_all_public_snowflake_ids_are_strings(archive: DiscordArchive) -> None:
    import_v1(archive)
    message = archive.resolve(
        "discord:guild:100000000000000001:channel:100000000000000010:"
        "message:100000000000000101"
    )["message"]
    assert isinstance(message["messageId"], str)
    assert isinstance(message["channelId"], str)
    assert isinstance(message["authorId"], str)


def test_source_projection_does_not_return_root_export_payload(archive: DiscordArchive) -> None:
    import_v1(archive)
    result = archive.source("100000000000000101")
    serialized = json.dumps(result)
    assert "Authorization" not in serialized
    assert "sig=" not in serialized
    assert "rawPayloadIncluded" in serialized
    assert result["rawPayloadIncluded"] is False



def test_semantically_identical_new_export_adds_observation_not_version(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    document = json.loads(read_fixture("dce_v1.json"))
    document["exportedAt"] = "2026-10-09T08:05:00+00:00"
    result = archive.import_dce_text(
        json.dumps(document),
        coverage_manifest=complete_manifest(),
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )
    assert result["versionsCreated"] == 0
    assert archive.conn.execute("SELECT count(*) FROM message_versions").fetchone()[0] == 2
    assert (
        archive.conn.execute("SELECT count(*) FROM message_version_observations").fetchone()[0]
        == 4
    )


def test_phrase_author_and_time_filters_compose_with_fts(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    phrase = archive.search(
        '"release gate"',
        channel_id="100000000000000010",
        author_id="100000000000000201",
        since_ms=1791528000000,
        until_ms=1791532800000,
    )
    assert [item["messageId"] for item in phrase["messages"]] == [
        "100000000000000101"
    ]
    wrong_author = archive.search(
        '"release gate"',
        channel_id="100000000000000010",
        author_id="100000000000000202",
    )
    assert wrong_author["messages"] == []
    assert wrong_author["retrieval"]["supportsAbsenceClaim"] is True




def test_guild_attachment_mention_and_reply_filters_compose(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)

    result = archive.search(
        guild_id="100000000000000001",
        channel_id="100000000000000010",
        author_id="100000000000000202",
        has_attachments=True,
        mentioned_user_id="100000000000000201",
        replies_to_message_id="100000000000000101",
    )

    assert [item["messageId"] for item in result["messages"]] == [
        "100000000000000102"
    ]
    assert result["filters"] == {
        "guildId": "100000000000000001",
        "channelId": "100000000000000010",
        "threadId": None,
        "parentChannelId": None,
        "authorId": "100000000000000202",
        "messageType": None,
        "hasAttachments": True,
        "mentionedUserId": "100000000000000201",
        "repliesToMessageId": "100000000000000101",
        "isDm": None,
        "sinceMs": None,
        "untilMs": None,
        "state": "PRESENT",
        "versionScope": "CURRENT",
    }

    wrong_guild = archive.search(guild_id="100000000000000999")
    assert wrong_guild["messages"] == []

    without_attachments = archive.search(
        channel_id="100000000000000010",
        has_attachments=False,
    )
    assert without_attachments["messages"] == []


def test_search_cursor_pages_and_terminal_full_page_are_exact(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)

    page1 = archive.search(channel_id="100000000000000010", limit=1)
    assert len(page1["messages"]) == 1
    assert page1["hasMore"] is True
    assert isinstance(page1["nextCursor"], str) and page1["nextCursor"]

    page2 = archive.search(
        channel_id="100000000000000010",
        limit=1,
        cursor=page1["nextCursor"],
    )
    assert len(page2["messages"]) == 1
    assert page2["hasMore"] is False
    assert page2["nextCursor"] is None
    assert {
        item["messageId"] for item in page1["messages"] + page2["messages"]
    } == {"100000000000000101", "100000000000000102"}

    terminal_full_page = archive.search(
        channel_id="100000000000000010",
        limit=2,
    )
    assert len(terminal_full_page["messages"]) == 2
    assert terminal_full_page["hasMore"] is False
    assert terminal_full_page["nextCursor"] is None


def test_search_cursor_fails_closed_after_archive_mutation(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    page1 = archive.search(channel_id="100000000000000010", limit=1)
    assert page1["nextCursor"]

    archive.observe_delete(
        message_id="100000000000000102",
        observed_at_ms=1791540000000,
        source_payload={"id": "100000000000000102", "kind": "MESSAGE_DELETE"},
    )

    with pytest.raises(ValueError, match="CURSOR_STALE"):
        archive.search(
            channel_id="100000000000000010",
            limit=1,
            cursor=page1["nextCursor"],
        )


def test_search_cursor_is_bound_to_query_fingerprint(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    page1 = archive.search(channel_id="100000000000000010", limit=1)
    assert page1["nextCursor"]

    with pytest.raises(ValueError, match="query fingerprint mismatch"):
        archive.search(
            "beta",
            channel_id="100000000000000010",
            limit=1,
            cursor=page1["nextCursor"],
        )


def test_verified_attachment_survives_same_id_message_edit(
    archive: DiscordArchive,
    tmp_path: Path,
) -> None:
    import_v1(archive)
    stored = archive.archive_attachment_bytes(
        message_id="100000000000000101",
        attachment_id="100000000000000301",
        data=b"hello",
        blob_root=tmp_path / "blobs",
        detected_mime="text/plain",
    )

    archive.import_dce_text(
        read_fixture("dce_v2_edited_partial.json"),
        coverage_manifest=partial_manifest(),
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )

    attachment = archive.attachments("100000000000000101")["attachments"][0]
    assert attachment["contentStanding"] == "ARCHIVED"
    assert attachment["digest"] == stored["sha256"]
    assert attachment["localBlobRef"] == stored["localBlobRef"]
    assert archive.coverage(channel_id="100000000000000010")["coverage"][
        "attachmentStored"
    ] == 1


def test_removed_attachment_remains_historical_and_archived(
    archive: DiscordArchive,
    tmp_path: Path,
) -> None:
    import_v1(archive)
    stored = archive.archive_attachment_bytes(
        message_id="100000000000000101",
        attachment_id="100000000000000301",
        data=b"hello",
        blob_root=tmp_path / "blobs",
    )
    document = json.loads(read_fixture("dce_v2_edited_partial.json"))
    document["messages"][0]["attachments"] = []

    archive.import_dce_text(
        json.dumps(document),
        coverage_manifest=partial_manifest(),
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )

    assert archive.attachments("100000000000000101")["attachments"] == []
    historical = archive.attachments(
        "100000000000000101",
        include_historical=True,
    )["attachments"]
    assert len(historical) == 1
    assert historical[0]["contentStanding"] == "ARCHIVED"
    assert historical[0]["digest"] == stored["sha256"]
    assert archive.coverage(channel_id="100000000000000010")["coverage"][
        "attachmentStored"
    ] == 0


def test_changed_coverage_proof_is_new_evidence_not_idempotent_artifact_replay(
    archive: DiscordArchive,
) -> None:
    unknown = complete_manifest()
    unknown.update(
        {
            "standing": "UNKNOWN",
            "scopeDiscoveryComplete": False,
            "lowerTerminalProven": False,
            "upperFenceProven": False,
            "paginationTerminalProven": False,
            "messageFidelityStanding": "UNKNOWN",
            "gaps": [
                {
                    "kind": "DISCOVERY_UNKNOWN",
                    "bounded": False,
                    "reason": "synthetic",
                    "affectedPredicate": "message-content",
                }
            ],
        }
    )

    first = archive.import_dce_text(
        read_fixture("dce_v1.json"),
        coverage_manifest=unknown,
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )
    first_cov = archive.coverage(channel_id="100000000000000010")["coverage"]
    first_high = first_cov["archiveHighSequence"]

    second = import_v1(archive)
    second_cov = archive.coverage(channel_id="100000000000000010")["coverage"]

    assert first["idempotentReplay"] is False
    assert first_cov["standing"] == "UNKNOWN"
    assert second["idempotentReplay"] is False
    assert second["coverageProofCreated"] is True
    assert second_cov["standing"] == "SNAPSHOT_COMPLETE"
    assert second_cov["coverageProofDigest"] == second["coverageProofDigest"]
    assert second_cov["coverageManifestDigest"] == second["coverageManifestDigest"]
    assert second_cov["archiveHighSequence"] > first_high
    assert first["coverageProofDigest"] != second["coverageProofDigest"]

    proof_rows = archive.conn.execute(
        """
        SELECT proof_digest, coverage_manifest_digest, manifest_json
        FROM coverage_proofs
        ORDER BY observed_at_ms, proof_digest
        """
    ).fetchall()
    assert len(proof_rows) == 2
    assert {row["proof_digest"] for row in proof_rows} == {
        first["coverageProofDigest"],
        second["coverageProofDigest"],
    }

    trusted = archive.search(
        "definitelyabsent",
        channel_id="100000000000000010",
    )
    assert trusted["retrieval"]["supportsAbsenceClaim"] is True
    assert trusted["coverage"]["coverageProofDigest"] == second["coverageProofDigest"]

    third = import_v1(archive)
    assert third["idempotentReplay"] is True
    assert third["coverageProofCreated"] is False
    assert third["coverageProofDigest"] == second["coverageProofDigest"]


def test_coverage_attachment_stored_is_derived_from_verified_f2_blobs(
    archive: DiscordArchive,
) -> None:
    manifest = complete_manifest()
    manifest["attachmentStored"] = manifest["attachmentExpected"]
    manifest["attachmentsRequired"] = False

    archive.import_dce_text(
        read_fixture("dce_v1.json"),
        coverage_manifest=manifest,
        source_version="2.48",
        content_representation="DISCORD_MARKDOWN",
    )

    coverage = archive.coverage(channel_id="100000000000000010")["coverage"]
    assert coverage["attachmentStored"] == 0
    assert all(
        item["contentStanding"] == "METADATA_ONLY"
        for message_id in ("100000000000000101", "100000000000000102")
        for item in archive.attachments(message_id)["attachments"]
    )



def test_wave3_migration_upgrades_existing_r1_database(tmp_path: Path) -> None:
    db_path = tmp_path / "r1.sqlite"
    import sqlite3

    conn = sqlite3.connect(db_path)
    conn.executescript(
        (Path(__file__).parents[1] / "discord_archive" / "migrations" / "001_initial.sql")
        .read_text(encoding="utf-8")
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, applied_at_ms) VALUES (1, 1)"
    )
    conn.commit()
    conn.close()

    upgraded = DiscordArchive(db_path)
    try:
        columns = {
            row["name"]
            for row in upgraded.conn.execute("PRAGMA table_info(attachments)").fetchall()
        }
        coverage_columns = {
            row["name"]
            for row in upgraded.conn.execute("PRAGMA table_info(coverage)").fetchall()
        }
        assert "is_current" in columns
        assert "current_proof_digest" in coverage_columns
        assert (
            upgraded.conn.execute(
                "SELECT count(*) FROM sqlite_master "
                "WHERE type='table' AND name='coverage_proofs'"
            ).fetchone()[0]
            == 1
        )
        assert {
            int(row[0])
            for row in upgraded.conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        } == {1, 2, 3, 4, 5}
    finally:
        upgraded.close()


def test_attachment_size_conflict_rolls_back_entire_import_and_preserves_archive(
    archive: DiscordArchive, tmp_path: Path
) -> None:
    import_v1(archive)
    stored = archive.archive_attachment_bytes(
        message_id="100000000000000101",
        attachment_id="100000000000000301",
        data=b"hello",
        blob_root=tmp_path / "blobs",
        detected_mime="text/plain",
    )
    before_message = archive.message("100000000000000101", version_scope="ALL_OBSERVED")
    before_attachment = archive.attachments("100000000000000101")["attachments"][0]
    before_coverage = archive.coverage(channel_id="100000000000000010")["coverage"]
    before_raw_events = archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0]
    before_versions = archive.conn.execute("SELECT count(*) FROM message_versions").fetchone()[0]

    document = json.loads(read_fixture("dce_v2_edited_partial.json"))
    document["messages"][0]["attachments"][0]["fileSizeBytes"] = 99
    document["messages"][0]["attachments"][0]["contentType"] = "application/x-drift"

    with pytest.raises(ValueError, match="ATTACHMENT_BLOB_SIZE_CONFLICT"):
        archive.import_dce_text(
            json.dumps(document),
            coverage_manifest=partial_manifest(),
            source_version="2.48",
            content_representation="DISCORD_MARKDOWN",
        )

    after_message = archive.message("100000000000000101", version_scope="ALL_OBSERVED")
    after_attachment = archive.attachments("100000000000000101")["attachments"][0]
    after_coverage = archive.coverage(channel_id="100000000000000010")["coverage"]

    assert after_message == before_message
    assert after_attachment["contentStanding"] == "ARCHIVED"
    assert after_attachment["digest"] == stored["sha256"] == before_attachment["digest"]
    assert after_attachment["sizeBytes"] == 5
    assert after_attachment["mediaType"] == "text/plain"
    assert after_coverage["coverageProofDigest"] == before_coverage["coverageProofDigest"]
    assert archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == before_raw_events
    assert (
        archive.conn.execute("SELECT count(*) FROM message_versions").fetchone()[0]
        == before_versions
    )


def test_zero_byte_attachment_size_is_preserved_exactly(archive: DiscordArchive) -> None:
    document = json.loads(read_fixture("dce_v1.json"))
    document["messageCount"] = 1
    document["messages"] = [document["messages"][0]]
    document["messages"][0]["attachments"][0]["fileSizeBytes"] = 0
    archive.import_dce_text(
        json.dumps(document),
        coverage_manifest=complete_manifest(message_count=1, attachments=1),
        content_representation="DISCORD_MARKDOWN",
    )
    attachment = archive.attachments("100000000000000101")["attachments"][0]
    assert attachment["sizeBytes"] == 0


def test_verified_attachment_accepts_unknown_or_equal_size_on_edit(
    archive: DiscordArchive, tmp_path: Path
) -> None:
    import_v1(archive)
    stored = archive.archive_attachment_bytes(
        message_id="100000000000000101",
        attachment_id="100000000000000301",
        data=b"hello",
        blob_root=tmp_path / "blobs",
    )

    equal_size = json.loads(read_fixture("dce_v2_edited_partial.json"))
    equal_size["messages"][0]["attachments"][0]["fileSizeBytes"] = 5
    archive.import_dce_text(
        json.dumps(equal_size),
        coverage_manifest=partial_manifest(),
        content_representation="DISCORD_MARKDOWN",
    )
    after_equal = archive.attachments("100000000000000101")["attachments"][0]
    assert after_equal["contentStanding"] == "ARCHIVED"
    assert after_equal["digest"] == stored["sha256"]
    assert after_equal["sizeBytes"] == 5

    unknown_size = json.loads(read_fixture("dce_v2_edited_partial.json"))
    unknown_size["exportedAt"] = "2026-10-09T09:05:00+00:00"
    unknown_size["messages"][0]["content"] = "new deployment gate gamma delta"
    unknown_size["messages"][0]["attachments"][0].pop("fileSizeBytes", None)
    unknown_size["messages"][0]["attachments"][0].pop("size", None)
    archive.import_dce_text(
        json.dumps(unknown_size),
        coverage_manifest=partial_manifest(),
        content_representation="DISCORD_MARKDOWN",
    )
    after_unknown = archive.attachments("100000000000000101")["attachments"][0]
    assert after_unknown["contentStanding"] == "ARCHIVED"
    assert after_unknown["digest"] == stored["sha256"]
    assert after_unknown["sizeBytes"] == 5


def test_practical_structured_filters_and_prefix_search_compose(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)

    result = archive.search(
        "cont*",
        guild_id="100000000000000001",
        channel_id="100000000000000010",
        parent_channel_id="100000000000000009",
        author_id="100000000000000202",
        message_type="Reply",
        has_attachments=True,
        mentioned_user_id="100000000000000201",
        replies_to_message_id="100000000000000101",
        is_dm=False,
    )
    assert [item["messageId"] for item in result["messages"]] == [
        "100000000000000102"
    ]
    assert result["messages"][0]["messageType"] == 19
    assert result["messages"][0]["isDm"] is False
    assert result["retrieval"]["supportsPrefix"] is True
    assert result["retrieval"]["querySyntax"] == "sqlite-fts5"
    assert result["filters"] == {
        "guildId": "100000000000000001",
        "channelId": "100000000000000010",
        "threadId": None,
        "parentChannelId": "100000000000000009",
        "authorId": "100000000000000202",
        "messageType": 19,
        "hasAttachments": True,
        "mentionedUserId": "100000000000000201",
        "repliesToMessageId": "100000000000000101",
        "isDm": False,
        "sinceMs": None,
        "untilMs": None,
        "state": "PRESENT",
        "versionScope": "CURRENT",
    }

    no_attachments = archive.search(
        channel_id="100000000000000010",
        has_attachments=False,
    )
    assert no_attachments["messages"] == []

    defaults = archive.search(
        channel_id="100000000000000010",
        message_type="Default",
    )
    assert [item["messageId"] for item in defaults["messages"]] == [
        "100000000000000101"
    ]


def test_dm_filter_and_guild_filter_are_distinct(archive: DiscordArchive) -> None:
    dm = {
        "guild": None,
        "channel": {
            "id": "100000000000000050",
            "type": "DirectTextChat",
            "name": "dm",
        },
        "exportedAt": "2026-10-09T14:00:00+00:00",
        "messageCount": 1,
        "messages": [
            {
                "id": "100000000000000700",
                "type": "Default",
                "timestamp": "2026-10-09T14:00:00+00:00",
                "content": "private direct needle",
                "author": {"id": "100000000000000201", "name": "alice"},
                "attachments": [],
                "mentions": [],
                "reactions": [],
                "reference": None,
            }
        ],
    }
    archive.import_dce_text(
        json.dumps(dm),
        coverage_manifest=complete_manifest(message_count=1, attachments=0),
        content_representation="DISCORD_MARKDOWN",
    )
    dm_result = archive.search("private", is_dm=True)
    assert [item["messageId"] for item in dm_result["messages"]] == [
        "100000000000000700"
    ]
    assert dm_result["messages"][0]["guildId"] is None
    assert dm_result["messages"][0]["isDm"] is True

    guild_result = archive.search("private", is_dm=False)
    assert guild_result["messages"] == []

    with pytest.raises(ValueError, match="guild_id cannot be combined"):
        archive.search(
            guild_id="100000000000000001",
            is_dm=True,
        )


def test_structured_filter_change_invalidates_cursor_fingerprint(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    first = archive.search(
        channel_id="100000000000000010",
        limit=1,
        has_attachments=True,
    )
    assert first["nextCursor"] is not None

    with pytest.raises(ValueError, match="query fingerprint mismatch"):
        archive.search(
            channel_id="100000000000000010",
            limit=1,
            has_attachments=False,
            cursor=first["nextCursor"],
        )

def test_unknown_message_type_filter_fails_explicitly(archive: DiscordArchive) -> None:
    import_v1(archive)
    with pytest.raises(ValueError, match="unknown message_type"):
        archive.search(message_type="NotARealDiscordMessageType")


def historical_record(
    *,
    message_index: int = 0,
    source_digest_hex: str = "a" * 64,
    source_ordinal: int = 0,
) -> dict:
    document = json.loads(read_fixture("dce_v1.json"))
    raw = dict(document["messages"][message_index])
    message_id = str(raw["id"])
    channel_id = str(document["channel"]["id"])
    return {
        "schemaVersion": 1,
        "kind": "ordivon.discord.historical.message.r1",
        "source": "discord",
        "transport": "DiscordChatExporter",
        "fidelity": "DCE_JSON_RICH_TRANSFORMED",
        "recordId": f"discord:{channel_id}:{message_id}",
        "messageId": message_id,
        "guildId": str(document["guild"]["id"]),
        "guildName": document["guild"]["name"],
        "channelId": channel_id,
        "channelName": document["channel"]["name"],
        "channelType": document["channel"]["type"],
        "parentId": document["channel"].get("categoryId"),
        "threadId": None,
        "authorId": str(raw["author"]["id"]),
        "authorName": raw["author"]["name"],
        "timestamp": raw["timestamp"],
        "content": raw["content"],
        "messageType": raw.get("type"),
        "editedTimestamp": raw.get("timestampEdited"),
        "isPinned": bool(raw.get("isPinned", False)),
        "author": raw["author"],
        "hasAttachments": bool(raw.get("attachments")),
        "attachmentCount": len(raw.get("attachments") or []),
        "attachments": raw.get("attachments") or [],
        "embeds": raw.get("embeds") or [],
        "stickers": raw.get("stickers") or [],
        "reactions": raw.get("reactions") or [],
        "mentions": raw.get("mentions") or [],
        "reference": raw.get("reference"),
        "forwardedMessage": raw.get("forwardedMessage"),
        "interaction": raw.get("interaction"),
        "inlineEmojis": raw.get("inlineEmojis") or [],
        "rawMessage": raw,
        "export": {
            "exporterVersion": "2.48",
            "exporterSourceRevision": "905489b01b5523719082275c34c232fc47f827c6",
            "sourceFile": "channel.json",
            "sourceFileSha256": f"sha256:{source_digest_hex}",
            "sourceOrdinal": source_ordinal,
            "format": "Json",
            "exportedAt": document["exportedAt"],
            "dateRange": document.get("dateRange"),
        },
    }


def test_historical_rich_record_import_is_searchable_and_provenanced(
    archive: DiscordArchive,
) -> None:
    record = historical_record()
    result = archive.import_historical_records([record])

    assert result["recordCount"] == 1
    assert result["sourceFileCount"] == 1
    assert result["messagesCreated"] == 1
    assert result["versionsCreated"] == 1
    assert result["idempotentReplay"] is False

    search = archive.search(
        '"release gate"',
        channel_id="100000000000000010",
    )
    assert [item["messageId"] for item in search["messages"]] == [
        "100000000000000101"
    ]
    assert search["retrieval"]["coverageStanding"] == "UNKNOWN"

    source = archive.source("100000000000000101")
    assert source["evidence"][0]["sourceKind"] == "DCE_HISTORICAL_JSON_R1"
    root = archive.conn.execute(
        """
        SELECT event_kind, evidence_kind, payload_json
        FROM raw_events
        WHERE event_kind = 'DCE_HISTORICAL_RECORD'
        """
    ).fetchone()
    assert root is not None
    assert root["evidence_kind"] == "DCE_NORMALIZED_RECORD_R1"
    assert json.loads(root["payload_json"])["recordId"] == record["recordId"]


def test_historical_record_replay_is_idempotent(archive: DiscordArchive) -> None:
    record = historical_record()
    first = archive.import_historical_records([record])
    raw_events = archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0]
    versions = archive.conn.execute("SELECT count(*) FROM message_versions").fetchone()[0]

    second = archive.import_historical_records([record])
    assert first["idempotentReplay"] is False
    assert second["idempotentReplay"] is True
    assert second["messagesCreated"] == 0
    assert second["versionsCreated"] == 0
    assert archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == raw_events
    assert archive.conn.execute("SELECT count(*) FROM message_versions").fetchone()[0] == versions


def test_historical_edit_creates_version_without_duplicate_message(
    archive: DiscordArchive,
) -> None:
    first = historical_record()
    archive.import_historical_records([first])

    edited = historical_record(source_digest_hex="b" * 64)
    edited["content"] = "historical edited deployment omega"
    edited["rawMessage"]["content"] = edited["content"]
    edited["rawMessage"]["timestampEdited"] = "2026-10-09T08:45:00+00:00"
    edited["editedTimestamp"] = edited["rawMessage"]["timestampEdited"]

    result = archive.import_historical_records([edited])
    assert result["messagesCreated"] == 0
    assert result["versionsCreated"] == 1
    message = archive.message("100000000000000101", version_scope="ALL_OBSERVED")
    assert message is not None
    assert message["content"] == "historical edited deployment omega"
    assert len(message["versions"]) == 2
    old = archive.search(
        "release",
        channel_id="100000000000000010",
        version_scope="ALL_OBSERVED",
        state="ANY",
    )
    assert [item["messageId"] for item in old["messages"]] == [
        "100000000000000101"
    ]


def test_historical_jsonl_batch_rolls_back_on_bad_second_record(
    archive: DiscordArchive, tmp_path: Path
) -> None:
    path = tmp_path / "history.jsonl"
    path.write_text(
        json.dumps(historical_record()) + "\n" + "{not-json}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="line 2"):
        archive.import_historical_jsonl(path)

    assert archive.conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    assert archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 0
    assert archive.conn.execute("SELECT count(*) FROM ingest_runs").fetchone()[0] == 0


def test_historical_csv_lossy_record_is_not_admitted_to_canonical_messages(
    archive: DiscordArchive,
) -> None:
    record = historical_record()
    record["fidelity"] = "DCE_CSV_LOSSY_NO_MESSAGE_ID"
    record["messageId"] = None
    record.pop("rawMessage", None)

    with pytest.raises(ValueError, match="cannot enter canonical messages"):
        archive.import_historical_records([record])

    assert archive.conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    assert archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 0


def test_historical_ingest_preserves_coverage_row_but_marks_it_stale(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    before = archive.coverage(channel_id="100000000000000010")["coverage"]

    record = historical_record(source_digest_hex="c" * 64)
    record["messageId"] = "100000000000000150"
    record["recordId"] = "discord:100000000000000010:100000000000000150"
    record["content"] = "late historical search needle"
    record["rawMessage"]["id"] = record["messageId"]
    record["rawMessage"]["content"] = record["content"]
    record["rawMessage"]["timestamp"] = "2026-10-09T07:30:00+00:00"
    record["timestamp"] = record["rawMessage"]["timestamp"]

    archive.import_historical_records([record])

    after = archive.coverage(channel_id="100000000000000010")["coverage"]
    assert after["standing"] == before["standing"]
    assert after["coverageProofDigest"] == before["coverageProofDigest"]
    assert after["archiveHighSequence"] == before["archiveHighSequence"]

    found = archive.search(
        "historical",
        channel_id="100000000000000010",
    )
    assert [item["messageId"] for item in found["messages"]] == [
        "100000000000000150"
    ]

    missing = archive.search(
        "definitelyabsentterm",
        channel_id="100000000000000010",
    )
    assert missing["retrieval"]["coverageStanding"] == "STALE"
    assert missing["retrieval"]["supportsAbsenceClaim"] is False


def gateway_event(
    event_type: str,
    *,
    event_id: str,
    message_id: str | None = None,
    channel_id: str | None = "100000000000000010",
    guild_id: str | None = "100000000000000001",
    payload: object = None,
    raw: dict | None = None,
    sequence: int = 1,
) -> dict:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.discord.gateway-event",
        "eventId": event_id,
        "eventType": event_type,
        "observedAt": "2026-10-09T15:30:00+00:00",
        "gatewaySequence": sequence,
        "sessionDigest": "sha256:" + "d" * 64,
        "guildId": guild_id,
        "channelId": channel_id,
        "threadId": None,
        "messageId": message_id,
        "userId": None,
        "payload": payload,
        "raw": raw,
    }


def gateway_message_payload(
    message_id: str = "100000000000000801",
) -> dict:
    return {
        "id": message_id,
        "guildId": "100000000000000001",
        "channelId": "100000000000000010",
        "author": {
            "id": "100000000000000201",
            "name": "alice",
            "displayName": "Alice",
            "bot": False,
        },
        "content": "gateway live alpha",
        "createdAt": "2026-10-09T15:29:59+00:00",
        "editedAt": None,
        "type": "default",
        "pinned": False,
        "attachments": [
            {
                "id": "100000000000000901",
                "filename": "live.txt",
                "size": 5,
                "contentType": "text/plain",
                "height": None,
                "width": None,
            }
        ],
        "embeds": [],
        "reactions": [{"emoji": "spark", "count": 1, "me": False}],
        "mentions": ["100000000000000202"],
        "reference": None,
    }


def test_gateway_message_create_enters_canonical_search(archive: DiscordArchive) -> None:
    event = gateway_event(
        "message.create",
        event_id="gw-create-1",
        message_id="100000000000000801",
        payload=gateway_message_payload(),
    )
    result = archive.import_gateway_events([event])

    assert result["eventCount"] == 1
    assert result["appliedCount"] == 1
    assert result["refreshRequired"] == []
    found = archive.search(
        "gateway",
        channel_id="100000000000000010",
        message_type="Default",
        has_attachments=True,
        mentioned_user_id="100000000000000202",
    )
    assert [item["messageId"] for item in found["messages"]] == [
        "100000000000000801"
    ]
    assert archive.fts_integrity() is True
    attachment = archive.attachments("100000000000000801")["attachments"][0]
    assert attachment["sizeBytes"] == 5
    source = archive.source("100000000000000801")
    assert {item["evidenceKind"] for item in source["evidence"]} >= {
        "GATEWAY_EVENT_ENVELOPE",
        "GATEWAY_MESSAGE_SERIALIZED",
    }


def test_gateway_partial_update_versions_message_without_erasing_relations(
    archive: DiscordArchive,
) -> None:
    archive.import_gateway_events(
        [
            gateway_event(
                "message.create",
                event_id="gw-create-2",
                message_id="100000000000000801",
                payload=gateway_message_payload(),
                sequence=2,
            )
        ]
    )
    event = gateway_event(
        "message.update",
        event_id="gw-update-2",
        message_id="100000000000000801",
        payload={"cachedMessage": gateway_message_payload()},
        raw={
            "id": "100000000000000801",
            "content": "gateway edited omega",
            "edited_timestamp": "2026-10-09T15:30:01+00:00",
        },
        sequence=3,
    )
    result = archive.import_gateway_events([event])
    assert result["appliedCount"] == 1

    message = archive.message("100000000000000801", version_scope="ALL_OBSERVED")
    assert message is not None
    assert message["content"] == "gateway edited omega"
    assert len(message["versions"]) == 2
    assert len(archive.attachments("100000000000000801")["attachments"]) == 1
    assert archive.conn.execute(
        "SELECT reaction_count FROM reactions WHERE message_pk = "
        "(SELECT message_pk FROM messages WHERE message_id = ?)",
        ("100000000000000801",),
    ).fetchone()[0] == 1
    assert archive.search(
        "omega",
        mentioned_user_id="100000000000000202",
        has_attachments=True,
    )["messages"]


def test_gateway_delete_before_historical_backfill_never_revives_message(
    archive: DiscordArchive,
) -> None:
    delete = gateway_event(
        "message.delete",
        event_id="gw-delete-before-backfill",
        message_id="100000000000000101",
        sequence=4,
        payload=None,
        raw={
            "id": "100000000000000101",
            "channel_id": "100000000000000010",
            "guild_id": "100000000000000001",
        },
    )
    result = archive.import_gateway_events([delete])
    assert result["appliedCount"] == 1
    assert archive.conn.execute(
        "SELECT count(*) FROM messages"
    ).fetchone()[0] == 0
    assert archive.conn.execute(
        "SELECT count(*) FROM message_tombstones WHERE message_id = ?",
        ("100000000000000101",),
    ).fetchone()[0] == 1

    archive.import_historical_records([historical_record()])
    message = archive.message("100000000000000101", version_scope="ALL_OBSERVED")
    assert message is not None
    assert message["state"] == "DELETED"
    assert archive.search(
        "release",
        channel_id="100000000000000010",
    )["messages"] == []
    deleted = archive.search(
        "release",
        channel_id="100000000000000010",
        state="DELETED",
    )
    assert [item["messageId"] for item in deleted["messages"]] == [
        "100000000000000101"
    ]


def test_gateway_bulk_delete_and_reactions_update_existing_projection(
    archive: DiscordArchive,
) -> None:
    create = gateway_event(
        "message.create",
        event_id="gw-create-reaction",
        message_id="100000000000000801",
        payload=gateway_message_payload(),
        sequence=5,
    )
    add = gateway_event(
        "reaction.add",
        event_id="gw-reaction-add",
        message_id="100000000000000801",
        payload={"emoji": "spark", "eventType": "REACTION_ADD"},
        raw={"emoji": {"id": None, "name": "spark"}},
        sequence=6,
    )
    remove = gateway_event(
        "reaction.remove",
        event_id="gw-reaction-remove",
        message_id="100000000000000801",
        payload={"emoji": "spark", "eventType": "REACTION_REMOVE"},
        raw={"emoji": {"id": None, "name": "spark"}},
        sequence=7,
    )
    result = archive.import_gateway_events([create, add, remove])
    assert result["appliedCount"] == 3
    count = archive.conn.execute(
        """
        SELECT reaction_count FROM reactions
        WHERE message_pk = (
            SELECT message_pk FROM messages WHERE message_id = ?
        ) AND emoji_key = ?
        """,
        ("100000000000000801", "name:spark"),
    ).fetchone()[0]
    assert count == 1

    bulk = gateway_event(
        "message.bulk_delete",
        event_id="gw-bulk-delete",
        message_id=None,
        payload={
            "messageIds": [
                "100000000000000801",
                "100000000000000899",
            ]
        },
        raw=None,
        sequence=8,
    )
    archive.import_gateway_events([bulk])
    assert archive.message("100000000000000801")["state"] == "DELETED"
    assert archive.conn.execute(
        "SELECT count(*) FROM message_tombstones WHERE message_id = ?",
        ("100000000000000899",),
    ).fetchone()[0] == 1


def test_gateway_thread_create_updates_thread_metadata(archive: DiscordArchive) -> None:
    event = gateway_event(
        "thread.create",
        event_id="gw-thread-create",
        message_id=None,
        payload={
            "id": "100000000000000880",
            "guildId": "100000000000000001",
            "parentId": "100000000000000010",
            "name": "live-thread",
            "type": "public_thread",
            "archived": False,
            "locked": False,
            "autoArchiveDuration": 1440,
            "appliedTagIds": [],
        },
        sequence=9,
    )
    event["threadId"] = "100000000000000880"
    result = archive.import_gateway_events([event])
    assert result["appliedCount"] == 1
    row = archive.conn.execute(
        """
        SELECT c.name, c.parent_container_id, t.parent_channel_id, t.archived
        FROM channels c JOIN threads t ON t.thread_id = c.channel_id
        WHERE c.channel_id = ?
        """,
        ("100000000000000880",),
    ).fetchone()
    assert tuple(row) == (
        "live-thread",
        "100000000000000010",
        "100000000000000010",
        0,
    )


def test_gateway_unknown_partial_update_is_evidence_only_and_requests_refresh(
    archive: DiscordArchive,
) -> None:
    event = gateway_event(
        "message.update",
        event_id="gw-update-unknown",
        message_id="100000000000000999",
        payload={"cachedMessage": None},
        raw={"content": "unknown update"},
        sequence=10,
    )
    result = archive.import_gateway_events([event])
    assert result["appliedCount"] == 0
    assert result["evidenceOnlyCount"] == 1
    assert result["refreshRequired"] == [
        {
            "eventId": "gw-update-unknown",
            "reason": "message.update target is not indexed",
        }
    ]
    assert archive.conn.execute(
        "SELECT count(*) FROM raw_events WHERE dedupe_key = ?",
        ("gateway-event:gw-update-unknown",),
    ).fetchone()[0] == 1


def test_gateway_event_replay_is_idempotent_and_event_id_rebind_is_rejected(
    archive: DiscordArchive,
) -> None:
    event = gateway_event(
        "gateway.ready",
        event_id="gw-ready-replay",
        payload={"currentUserId": "100000000000000201"},
        sequence=11,
    )
    first = archive.import_gateway_events([event])
    high = first["archiveHighSequence"]
    second = archive.import_gateway_events([event])
    assert second["idempotentReplay"] is True
    assert second["replayCount"] == 1
    assert second["archiveHighSequence"] == high

    rebound = dict(event)
    rebound["payload"] = {"currentUserId": "100000000000000202"}
    with pytest.raises(ValueError, match="eventId rebound"):
        archive.import_gateway_events([rebound])
    assert archive.conn.execute(
        "SELECT count(*) FROM raw_events WHERE dedupe_key = ?",
        ("gateway-event:gw-ready-replay",),
    ).fetchone()[0] == 1


def gateway_checkpoint(*, dropped: int, sequence: int = 123) -> dict:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.discord.gateway-checkpoint",
        "run_count": 1,
        "connection_count": 1,
        "resume_count": 0,
        "disconnect_count": 0,
        "event_count": 12,
        "dropped_event_count": dropped,
        "last_gateway_sequence": sequence,
        "last_session_digest": "sha256:" + "e" * 64,
        "last_event_id": "gateway-event-last",
        "last_event_type": "message.create",
        "last_event_at": "2026-10-09T15:40:00+00:00",
        "ready": True,
        "opened_at": "2026-10-09T15:39:00+00:00",
        "closed_at": None,
    }


def test_gateway_freshness_unknown_before_checkpoint(archive: DiscordArchive) -> None:
    import_v1(archive)
    result = archive.search(
        "release",
        channel_id="100000000000000010",
    )
    assert result["retrieval"]["gatewayLive"]["standing"] == "UNKNOWN"
    assert result["retrieval"]["gatewayLive"]["gapDetected"] is None


def test_gateway_checkpoint_drop_count_is_visible_without_blocking_search(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    before = archive.search(
        "release",
        channel_id="100000000000000010",
    )
    high_before = before["retrieval"]["archiveHighSequence"]

    observed = archive.observe_gateway_checkpoint(
        gateway_checkpoint(dropped=3),
        observed_at_ms=1791560400000,
    )
    assert observed["standing"] == "GAP_DETECTED"
    assert observed["gapDetected"] is True
    assert observed["droppedEventCount"] == 3
    assert observed["lastGatewaySequence"] == 123
    assert observed["archiveHighSequence"] == high_before

    after = archive.search(
        "release",
        channel_id="100000000000000010",
    )
    assert [item["messageId"] for item in after["messages"]] == [
        "100000000000000101"
    ]
    assert after["retrieval"]["archiveHighSequence"] == high_before
    assert after["retrieval"]["gatewayLive"]["standing"] == "GAP_DETECTED"
    assert after["retrieval"]["gatewayLive"]["droppedEventCount"] == 3
    assert after["retrieval"]["supportsAbsenceClaim"] is True


def test_gateway_checkpoint_zero_drop_reports_observed_no_gap(
    archive: DiscordArchive,
) -> None:
    result = archive.observe_gateway_checkpoint(
        gateway_checkpoint(dropped=0),
        observed_at_ms=1791560400000,
    )
    assert result["standing"] == "OBSERVED_NO_GAP"
    assert result["gapDetected"] is False
    assert result["droppedEventCount"] == 0


def test_gateway_checkpoint_replay_is_idempotent_and_does_not_move_highwater(
    archive: DiscordArchive,
) -> None:
    import_v1(archive)
    checkpoint = gateway_checkpoint(dropped=2)
    first = archive.observe_gateway_checkpoint(
        checkpoint,
        observed_at_ms=1791560400000,
    )
    second = archive.observe_gateway_checkpoint(
        checkpoint,
        observed_at_ms=1791560400000,
    )
    assert first["idempotentReplay"] is False
    assert second["idempotentReplay"] is True
    assert second["archiveHighSequence"] == first["archiveHighSequence"]


def test_older_gateway_checkpoint_cannot_replace_newer_freshness(
    archive: DiscordArchive,
) -> None:
    newer = gateway_checkpoint(dropped=4, sequence=200)
    older = gateway_checkpoint(dropped=0, sequence=100)
    archive.observe_gateway_checkpoint(
        newer,
        observed_at_ms=1791560500000,
    )
    archive.observe_gateway_checkpoint(
        older,
        observed_at_ms=1791560400000,
    )
    state = archive.gateway_freshness()
    assert state["standing"] == "GAP_DETECTED"
    assert state["droppedEventCount"] == 4
    assert state["lastGatewaySequence"] == 200
    assert state["observedAtMs"] == 1791560500000


def test_timeline_cursor_pages_without_false_terminal_and_binds_filters(
    archive: DiscordArchive,
) -> None:
    document = json.loads(read_fixture("dce_v1.json"))
    for message in document["messages"]:
        message["author"] = {
            "id": "100000000000000201",
            "name": "alice",
        }
    archive.import_dce_text(
        json.dumps(document),
        coverage_manifest=complete_manifest(message_count=2, attachments=1),
        content_representation="DISCORD_MARKDOWN",
    )

    since_ms = 0
    until_ms = 9_999_999_999_999
    first = archive.timeline(
        channel_id="100000000000000010",
        author_id="100000000000000201",
        since_ms=since_ms,
        until_ms=until_ms,
        limit=1,
    )
    assert [item["messageId"] for item in first["messages"]] == [
        "100000000000000101"
    ]
    assert first["hasMore"] is True
    assert isinstance(first["nextCursor"], str) and first["nextCursor"]

    second = archive.timeline(
        channel_id="100000000000000010",
        author_id="100000000000000201",
        since_ms=since_ms,
        until_ms=until_ms,
        limit=1,
        cursor=first["nextCursor"],
    )
    assert [item["messageId"] for item in second["messages"]] == [
        "100000000000000102"
    ]
    assert second["hasMore"] is False
    assert second["nextCursor"] is None

    with pytest.raises(ValueError, match="query fingerprint mismatch"):
        archive.timeline(
            channel_id="100000000000000010",
            author_id="100000000000000202",
            since_ms=since_ms,
            until_ms=until_ms,
            limit=1,
            cursor=first["nextCursor"],
        )


def test_thread_cursor_pages_all_rows(archive: DiscordArchive) -> None:
    document = json.loads(read_fixture("dce_v1.json"))
    document["channel"]["id"] = "100000000000000880"
    document["channel"]["type"] = "GuildPublicThread"
    document["channel"]["name"] = "pagination-thread"
    document["channel"]["categoryId"] = "100000000000000010"
    archive.import_dce_text(
        json.dumps(document),
        coverage_manifest=complete_manifest(message_count=2, attachments=1),
        content_representation="DISCORD_MARKDOWN",
    )

    first = archive.thread("100000000000000880", limit=1)
    assert [item["messageId"] for item in first["messages"]] == [
        "100000000000000101"
    ]
    assert first["hasMore"] is True
    assert isinstance(first["nextCursor"], str) and first["nextCursor"]

    second = archive.thread(
        "100000000000000880",
        limit=1,
        cursor=first["nextCursor"],
    )
    assert [item["messageId"] for item in second["messages"]] == [
        "100000000000000102"
    ]
    assert second["hasMore"] is False
    assert second["nextCursor"] is None

    with pytest.raises(ValueError, match="query fingerprint mismatch"):
        archive.timeline(
            channel_id="100000000000000880",
            limit=1,
            cursor=first["nextCursor"],
        )


def historical_dm_record(
    *,
    channel_type: str = "DirectTextChat",
    is_dm: object = True,
    guild_id: str | None = None,
) -> dict:
    record = historical_record(source_digest_hex="d" * 64)
    message_id = "1600000000000000101"
    channel_id = "1600000000000000001"
    raw = dict(record["rawMessage"])
    raw["id"] = message_id
    raw["content"] = "private historical dm needle"
    record.update(
        {
            "recordId": f"discord:{channel_id}:{message_id}",
            "messageId": message_id,
            "guildId": guild_id,
            "guildName": None if guild_id is None else "unexpected guild",
            "isDm": is_dm,
            "channelId": channel_id,
            "channelName": "alice",
            "channelType": channel_type,
            "parentId": None,
            "threadId": None,
            "content": raw["content"],
            "rawMessage": raw,
        }
    )
    record["export"] = dict(record["export"])
    record["export"].update(
        {
            "sourceFile": "dm.json",
            "dceGuildId": "0",
            "dceGuildName": "Direct Messages",
        }
    )
    return record


def test_historical_dm_record_admits_nullable_guild_and_is_searchable(
    archive: DiscordArchive,
) -> None:
    record = historical_dm_record()
    result = archive.import_historical_records([record])

    assert result["recordCount"] == 1
    message = archive.message(record["messageId"])
    assert message is not None
    assert message["guildId"] is None
    assert message["isDm"] is True

    channel = archive.conn.execute(
        "SELECT guild_id, kind FROM channels WHERE channel_id = ?",
        (record["channelId"],),
    ).fetchone()
    assert channel is not None
    assert channel["guild_id"] is None
    assert channel["kind"] == 1

    dm = archive.search("private", is_dm=True)
    assert [item["messageId"] for item in dm["messages"]] == [record["messageId"]]
    assert archive.search("private", is_dm=False)["messages"] == []

    root = archive.conn.execute(
        """
        SELECT payload_json
        FROM raw_events
        WHERE event_kind = 'DCE_HISTORICAL_RECORD'
        """
    ).fetchone()
    assert root is not None
    payload = json.loads(root["payload_json"])
    assert payload["export"]["dceGuildId"] == "0"
    assert payload["export"]["dceGuildName"] == "Direct Messages"


@pytest.mark.parametrize("channel_type", ["DirectGroupTextChat", "GroupDirectTextChat"])
def test_historical_group_dm_aliases_project_channel_kind_three(
    archive: DiscordArchive,
    channel_type: str,
) -> None:
    record = historical_dm_record(channel_type=channel_type)
    archive.import_historical_records([record])
    row = archive.conn.execute(
        "SELECT guild_id, kind FROM channels WHERE channel_id = ?",
        (record["channelId"],),
    ).fetchone()
    assert row is not None
    assert row["guild_id"] is None
    assert row["kind"] == 3


@pytest.mark.parametrize(
    ("updates", "error"),
    [
        (
            {"isDm": True, "guildId": "100000000000000001"},
            "isDm=true requires guildId=null",
        ),
        (
            {"isDm": False, "guildId": None, "channelType": "GuildTextChat"},
            "isDm=false requires an exact guildId",
        ),
        (
            {"isDm": True, "guildId": None, "channelType": "GuildTextChat"},
            "isDm=true requires a direct-message channel type",
        ),
        (
            {
                "isDm": False,
                "guildId": "100000000000000001",
                "channelType": "DirectTextChat",
            },
            "isDm=false cannot use a direct-message channel type",
        ),
        (
            {"isDm": "true", "guildId": None},
            "isDm must be boolean",
        ),
    ],
)
def test_historical_dm_shape_contradictions_fail_closed(
    updates: dict,
    error: str,
) -> None:
    record = historical_dm_record()
    record.update(updates)
    with pytest.raises(ValueError, match=error):
        DiscordArchive._validate_historical_record(record)


def test_historical_record_without_is_dm_marker_retains_legacy_admission(
    archive: DiscordArchive,
) -> None:
    record = historical_record()
    assert "isDm" not in record
    result = archive.import_historical_records([record])
    assert result["recordCount"] == 1
    assert archive.message(record["messageId"])["guildId"] == record["guildId"]


def gateway_create_update_pair() -> tuple[dict, dict]:
    message_id = "100000000000000811"
    payload = gateway_message_payload(message_id)
    payload["content"] = "old gateway batch content"
    create = gateway_event(
        "message.create",
        event_id="gw-batch-create",
        message_id=message_id,
        payload=payload,
        sequence=1,
    )
    update = gateway_event(
        "message.update",
        event_id="gw-batch-update",
        message_id=message_id,
        payload={"cachedMessage": payload},
        raw={
            "id": message_id,
            "content": "new gateway batch content",
            "edited_timestamp": "2026-10-09T15:31:00+00:00",
        },
        sequence=2,
    )
    return create, update


def test_gateway_batch_ordered_create_update_ends_at_new_state(
    archive: DiscordArchive,
) -> None:
    create, update = gateway_create_update_pair()
    result = archive.import_gateway_events([create, update])

    assert result["appliedCount"] == 2
    assert result["evidenceOnlyCount"] == 0
    assert result["refreshRequired"] == []
    message = archive.message(
        "100000000000000811",
        version_scope="ALL_OBSERVED",
    )
    assert message is not None
    assert message["content"] == "new gateway batch content"
    assert len(message["versions"]) == 2


def test_gateway_batch_reverse_sequence_fails_before_any_mutation(
    archive: DiscordArchive,
) -> None:
    create, update = gateway_create_update_pair()

    with pytest.raises(ValueError, match="sequence moved backwards within session"):
        archive.import_gateway_events([update, create])

    assert archive.conn.execute("SELECT count(*) FROM ingest_runs").fetchone()[0] == 0
    assert archive.conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 0
    assert archive.conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    assert archive._state() == (0, 0)


def test_gateway_batch_same_sequence_distinct_events_are_preserved(
    archive: DiscordArchive,
) -> None:
    message_id = "100000000000000811"
    create = gateway_event(
        "message.create",
        event_id="gw-same-seq-create",
        message_id=message_id,
        payload=gateway_message_payload(message_id),
        sequence=5,
    )
    reaction = gateway_event(
        "reaction.add",
        event_id="gw-same-seq-reaction",
        message_id=message_id,
        payload={"emoji": "spark", "eventType": "REACTION_ADD"},
        raw={"emoji": {"id": None, "name": "spark"}},
        sequence=5,
    )

    result = archive.import_gateway_events([create, reaction])

    assert result["appliedCount"] == 2
    count = archive.conn.execute(
        """
        SELECT reaction_count
        FROM reactions
        WHERE message_pk = (
            SELECT message_pk FROM messages WHERE message_id = ?
        ) AND emoji_key = ?
        """,
        (message_id, "name:spark"),
    ).fetchone()[0]
    assert count == 2
    assert archive.conn.execute(
        """
        SELECT count(*)
        FROM raw_events
        WHERE dedupe_key IN (?, ?)
        """,
        (
            "gateway-event:gw-same-seq-create",
            "gateway-event:gw-same-seq-reaction",
        ),
    ).fetchone()[0] == 2


def test_gateway_batch_without_sequence_binds_caller_order_into_source_digest(
    tmp_path: Path,
) -> None:
    first_event = gateway_event(
        "gateway.connect",
        event_id="gw-no-seq-connect",
        payload={"runCount": 1},
        sequence=None,
    )
    second_event = gateway_event(
        "gateway.ready",
        event_id="gw-no-seq-ready",
        payload={"currentUserId": "100000000000000201"},
        sequence=None,
    )

    first = DiscordArchive(tmp_path / "first.sqlite")
    second = DiscordArchive(tmp_path / "second.sqlite")
    try:
        first.import_gateway_events([first_event, second_event])
        second.import_gateway_events([second_event, first_event])
        digest_a = first.conn.execute(
            """
            SELECT source_digest
            FROM ingest_runs
            WHERE source_kind = 'GATEWAY_EVENTS'
            """
        ).fetchone()[0]
        digest_b = second.conn.execute(
            """
            SELECT source_digest
            FROM ingest_runs
            WHERE source_kind = 'GATEWAY_EVENTS'
            """
        ).fetchone()[0]
        assert digest_a != digest_b
    finally:
        first.close()
        second.close()


def test_gateway_batch_equal_observed_time_uses_validated_event_order(
    archive: DiscordArchive,
) -> None:
    message_id = "100000000000000812"
    payload = {
        "id": message_id,
        "guildId": "100000000000000001",
        "channelId": "100000000000000010",
        "author": {
            "id": "100000000000000201",
            "name": "alice",
            "displayName": "Alice",
            "bot": False,
        },
        "content": "old gateway hash-adversarial content",
        "createdAt": "2026-10-09T15:29:59+00:00",
        "editedAt": None,
        "type": "default",
        "pinned": False,
        "attachments": [],
        "embeds": [],
        "reactions": [],
        "mentions": [],
        "reference": None,
    }
    create = gateway_event(
        "message.create",
        event_id="gw-equal-time-create",
        message_id=message_id,
        payload=payload,
        sequence=20,
    )
    update = gateway_event(
        "message.update",
        event_id="gw-equal-time-update",
        message_id=message_id,
        payload={"cachedMessage": payload},
        raw={
            "id": message_id,
            "content": "new gateway hash-adversarial content",
            "edited_timestamp": "2026-10-09T15:31:00+00:00",
        },
        sequence=21,
    )

    archive.import_gateway_events([create, update])

    current = archive.message(message_id, version_scope="ALL_OBSERVED")
    assert current is not None
    assert current["content"] == "new gateway hash-adversarial content"
    assert len(current["versions"]) == 2


def test_gateway_batch_sequence_beats_regressing_observed_time(
    archive: DiscordArchive,
) -> None:
    message_id = "100000000000000920"
    payload = gateway_message_payload(message_id)
    payload["content"] = "old sequence-authoritative content"

    create = gateway_event(
        "message.create",
        event_id="gw-clock-order-create",
        message_id=message_id,
        payload=payload,
        sequence=20,
    )
    create["observedAt"] = "2026-10-10T00:00:02+00:00"

    update = gateway_event(
        "message.update",
        event_id="gw-clock-order-update",
        message_id=message_id,
        payload={"cachedMessage": payload},
        raw={
            "id": message_id,
            "content": "new sequence-authoritative content",
            "edited_timestamp": "2026-10-10T00:00:01+00:00",
        },
        sequence=21,
    )
    update["observedAt"] = "2026-10-10T00:00:01+00:00"

    result = archive.import_gateway_events([create, update])

    assert result["appliedCount"] == 2
    assert result["refreshRequired"] == []
    current = archive.message(message_id, version_scope="ALL_OBSERVED")
    assert current is not None
    assert current["content"] == "new sequence-authoritative content"
    assert len(current["versions"]) == 2


def test_gateway_batch_does_not_invent_cross_session_sequence_order(
    archive: DiscordArchive,
) -> None:
    message_id = "100000000000000921"
    payload = gateway_message_payload(message_id)
    payload["content"] = "old cross-session content"

    create = gateway_event(
        "message.create",
        event_id="gw-cross-session-create",
        message_id=message_id,
        payload=payload,
        sequence=20,
    )
    create["observedAt"] = "2026-10-10T00:00:02+00:00"
    create["sessionDigest"] = "sha256:" + "1" * 64

    update = gateway_event(
        "message.update",
        event_id="gw-cross-session-update",
        message_id=message_id,
        payload={"cachedMessage": payload},
        raw={
            "id": message_id,
            "content": "new cross-session content",
            "edited_timestamp": "2026-10-10T00:00:01+00:00",
        },
        sequence=21,
    )
    update["observedAt"] = "2026-10-10T00:00:01+00:00"
    update["sessionDigest"] = "sha256:" + "2" * 64

    archive.import_gateway_events([create, update])

    current = archive.message(message_id, version_scope="ALL_OBSERVED")
    assert current is not None
    assert current["content"] == "old cross-session content"
    assert len(current["versions"]) == 2


def test_gateway_sequence_authority_does_not_cross_ingest_batches(
    archive: DiscordArchive,
) -> None:
    message_id = "100000000000000922"
    payload = gateway_message_payload(message_id)
    payload["content"] = "old prior-batch content"

    create = gateway_event(
        "message.create",
        event_id="gw-prior-batch-create",
        message_id=message_id,
        payload=payload,
        sequence=30,
    )
    create["observedAt"] = "2026-10-10T00:00:03+00:00"

    update = gateway_event(
        "message.update",
        event_id="gw-next-batch-update",
        message_id=message_id,
        payload={"cachedMessage": payload},
        raw={
            "id": message_id,
            "content": "new next-batch content",
            "edited_timestamp": "2026-10-10T00:00:01+00:00",
        },
        sequence=31,
    )
    update["observedAt"] = "2026-10-10T00:00:01+00:00"

    archive.import_gateway_events([create])
    archive.import_gateway_events([update])

    current = archive.message(message_id, version_scope="ALL_OBSERVED")
    assert current is not None
    assert current["content"] == "old prior-batch content"
    assert len(current["versions"]) == 2
