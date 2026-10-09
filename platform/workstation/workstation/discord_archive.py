from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "discord_archive" / "migrations"

COMPLETE_STANDINGS = {"SNAPSHOT_COMPLETE", "TEMPORALLY_COMPLETE"}
VALID_STANDINGS = COMPLETE_STANDINGS | {"PARTIAL", "UNKNOWN"}
THREAD_TYPES = {10, 11, 12}
THREAD_TYPE_NAMES = {
    "GuildNewsThread",
    "GuildPublicThread",
    "GuildPrivateThread",
    "AnnouncementThread",
    "PublicThread",
    "PrivateThread",
}
CHANNEL_KIND_BY_NAME = {
    "GuildTextChat": 0,
    "DirectTextChat": 1,
    "GuildVoiceChat": 2,
    "DirectGroupTextChat": 3,
    "GroupDirectTextChat": 3,
    "GuildCategory": 4,
    "GuildNews": 5,
    "GuildStore": 6,
    "GuildNewsThread": 10,
    "GuildPublicThread": 11,
    "GuildPrivateThread": 12,
    "news_thread": 10,
    "public_thread": 11,
    "private_thread": 12,
    "GuildStageVoice": 13,
    "GuildForum": 15,
    "GuildMedia": 16,
}
MESSAGE_TYPE_BY_NAME = {
    "Default": 0,
    "RecipientAdd": 1,
    "RecipientRemove": 2,
    "Call": 3,
    "ChannelNameChange": 4,
    "ChannelIconChange": 5,
    "ChannelPinnedMessage": 6,
    "UserJoin": 7,
    "GuildBoost": 8,
    "GuildBoostTier1": 9,
    "GuildBoostTier2": 10,
    "GuildBoostTier3": 11,
    "ChannelFollowAdd": 12,
    "GuildDiscoveryDisqualified": 14,
    "GuildDiscoveryRequalified": 15,
    "GuildDiscoveryGracePeriodInitialWarning": 16,
    "GuildDiscoveryGracePeriodFinalWarning": 17,
    "ThreadCreated": 18,
    "Reply": 19,
    "ChatInputCommand": 20,
    "ThreadStarterMessage": 21,
    "GuildInviteReminder": 22,
    "ContextMenuCommand": 23,
    "AutoModerationAction": 24,
    "RoleSubscriptionPurchase": 25,
    "InteractionPremiumUpsell": 26,
    "StageStart": 27,
    "StageEnd": 28,
    "StageSpeaker": 29,
    "StageTopic": 31,
    "GuildApplicationPremiumSubscription": 32,
}
TRUTH_BOUNDARY = (
    "local canonical conversation archive projection; no live Discord read and no "
    "credential authority"
)


class ArchiveIntegrityError(ValueError):
    """Canonical archive evidence contradicts a new observation."""


class AttachmentIdentityConflict(ArchiveIntegrityError):
    """A known attachment ID contradicts its verified local blob."""


class HistoricalRecordError(ValueError):
    """A normalized historical record cannot be admitted to canonical messages."""


class HistoricalRecordUnsupported(HistoricalRecordError):
    """The historical record is intentionally search-only / identity-lossy."""


class GatewayEventError(ValueError):
    """A normalized Gateway event cannot be admitted."""


class GatewayEventIdentityConflict(ArchiveIntegrityError):
    """One Gateway event ID was rebound to different bytes."""


def _now_ms() -> int:
    return int(datetime.now(tz=UTC).timestamp() * 1000)


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_text(value: str) -> str:
    return _sha256_bytes(value.encode("utf-8"))


def _parse_timestamp_ms(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


def _snowflake(value: Any, field: str) -> str:
    text = str(value).strip()
    if not text or not text.isdecimal():
        raise ValueError(f"{field} must be an exact decimal Discord snowflake string")
    if len(text) > 20:
        raise ValueError(f"{field} exceeds uint64 decimal width")
    return text


def _snowflake_order_key(value: str) -> str:
    value = _snowflake(value, "snowflake")
    return value.zfill(20)


def _channel_kind(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value)
    if text.isdecimal():
        return int(text)
    return CHANNEL_KIND_BY_NAME.get(text)


def _message_type_code(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("message type must not be boolean")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("message type must be non-negative")
        return value
    text = str(value).strip()
    if text.isdecimal():
        return int(text)
    exact = MESSAGE_TYPE_BY_NAME.get(text)
    if exact is not None:
        return exact
    folded = text.casefold()
    for name, code in MESSAGE_TYPE_BY_NAME.items():
        if name.casefold() == folded:
            return code
    return None


def _attachment_size(attachment: dict[str, Any]) -> int | None:
    value = (
        attachment.get("fileSizeBytes")
        if attachment.get("fileSizeBytes") is not None
        else attachment.get("size")
    )
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("attachment size must not be boolean")
    try:
        size = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("attachment size must be an integer") from exc
    if size < 0:
        raise ValueError("attachment size must be non-negative")
    return size


def _is_thread_kind(raw_value: Any, normalized: int | None) -> bool:
    if normalized in THREAD_TYPES:
        return True
    return str(raw_value) in THREAD_TYPE_NAMES


def _redact_remote_locator(value: Any) -> tuple[str | None, str]:
    if not value:
        return None, "NOT_PRESENT"
    text = str(value)
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return None, "UNKNOWN"
    redacted = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    if parts.query or parts.fragment:
        return redacted, "REDACTED"
    return redacted, "CANONICAL_UNSIGNED"


def _encode_cursor(payload: dict[str, Any]) -> str:
    raw = _json_dumps(payload).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(value: str) -> dict[str, Any]:
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(decoded)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("INVALID_CURSOR: malformed cursor") from exc
    if not isinstance(payload, dict):
        raise ValueError("INVALID_CURSOR: cursor payload must be an object")
    return payload


class DiscordArchive:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self._migrate()
        self._ensure_fts_current()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> DiscordArchive:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _migrate(self) -> None:
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_at_ms INTEGER NOT NULL)"
        )
        applied = {
            int(row[0])
            for row in self.conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
        for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
            version = int(migration.name.split("_", 1)[0])
            if version in applied:
                continue
            script = migration.read_text(encoding="utf-8")
            self.conn.executescript(script)
            self.conn.execute(
                "INSERT INTO schema_migrations(version, applied_at_ms) VALUES (?, ?)",
                (version, _now_ms()),
            )
            self.conn.commit()

    def _state(self) -> tuple[int, int]:
        row = self.conn.execute(
            "SELECT archive_high_sequence, index_high_sequence "
            "FROM archive_state WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise RuntimeError("archive_state missing")
        return int(row[0]), int(row[1])

    def _bump_high_sequence(self, cursor: sqlite3.Cursor) -> int:
        row = cursor.execute(
            "SELECT archive_high_sequence FROM archive_state WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise RuntimeError("archive_state missing")
        value = int(row[0]) + 1
        cursor.execute(
            "UPDATE archive_state SET archive_high_sequence = ?, index_high_sequence = ? "
            "WHERE singleton = 1",
            (value, value),
        )
        return value

    def fts_integrity(self) -> bool:
        try:
            self.conn.execute(
                "INSERT INTO message_versions_fts(message_versions_fts, rank) "
                "VALUES ('integrity-check', 1)"
            )
            return True
        except sqlite3.DatabaseError:
            return False

    def rebuild_fts(self) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO message_versions_fts(message_versions_fts) VALUES ('rebuild')"
            )
            archive_high, _ = self._state()
            self.conn.execute(
                "UPDATE archive_state SET index_high_sequence = ? WHERE singleton = 1",
                (archive_high,),
            )

    def _ensure_fts_current(self) -> None:
        archive_high, index_high = self._state()
        if archive_high != index_high or not self.fts_integrity():
            self.rebuild_fts()

    def _ensure_ingest_run(
        self,
        cursor: sqlite3.Cursor,
        *,
        source_kind: str,
        source_identity: str,
        source_version: str | None,
        source_digest: str,
        observed_at_ms: int,
        coverage_manifest: dict[str, Any] | None,
        filter_applied: bool,
        filter_spec: str | None,
        content_representation: str,
        evidence_fidelity: str,
    ) -> tuple[str, bool]:
        existing = cursor.execute(
            "SELECT ingest_run_id FROM ingest_runs WHERE source_digest = ?",
            (source_digest,),
        ).fetchone()
        if existing is not None:
            return str(existing[0]), False
        run_id = f"ingest:{source_kind.lower()}:{source_digest[:24]}"
        cursor.execute(
            """
            INSERT INTO ingest_runs(
                ingest_run_id, source_kind, source_identity, source_version,
                source_digest, started_at_ms, status, coverage_manifest_json,
                filter_applied, filter_spec, content_representation, evidence_fidelity
            ) VALUES (?, ?, ?, ?, ?, ?, 'RUNNING', ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                source_kind,
                source_identity,
                source_version,
                source_digest,
                observed_at_ms,
                _json_dumps(coverage_manifest) if coverage_manifest is not None else None,
                int(filter_applied),
                filter_spec,
                content_representation,
                evidence_fidelity,
            ),
        )
        return run_id, True

    def _insert_raw_event(
        self,
        cursor: sqlite3.Cursor,
        *,
        ingest_run_id: str,
        parent_event_pk: int | None,
        event_kind: str,
        evidence_kind: str,
        guild_id: str | None,
        channel_id: str | None,
        message_id: str | None,
        observed_at_ms: int,
        payload_json: str,
        dedupe_key: str,
    ) -> tuple[int, bool]:
        existing = cursor.execute(
            "SELECT raw_event_pk FROM raw_events WHERE dedupe_key = ?",
            (dedupe_key,),
        ).fetchone()
        if existing is not None:
            return int(existing[0]), False
        cursor.execute(
            """
            INSERT INTO raw_events(
                ingest_run_id, parent_event_pk, event_kind, evidence_kind,
                guild_id, channel_id, message_id, observed_at_ms,
                payload_json, payload_sha256, dedupe_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ingest_run_id,
                parent_event_pk,
                event_kind,
                evidence_kind,
                guild_id,
                channel_id,
                message_id,
                observed_at_ms,
                payload_json,
                _sha256_text(payload_json),
                dedupe_key,
            ),
        )
        return int(cursor.lastrowid), True

    def _upsert_guild(
        self,
        cursor: sqlite3.Cursor,
        guild: dict[str, Any] | None,
        observed_at_ms: int,
    ) -> str | None:
        if not guild or guild.get("id") in {None, ""}:
            return None
        guild_id = _snowflake(guild["id"], "guild.id")
        cursor.execute(
            """
            INSERT INTO guilds(guild_id, name, first_seen_at_ms, last_seen_at_ms)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                name = COALESCE(excluded.name, guilds.name),
                last_seen_at_ms = MAX(guilds.last_seen_at_ms, excluded.last_seen_at_ms)
            """,
            (guild_id, guild.get("name"), observed_at_ms, observed_at_ms),
        )
        return guild_id

    def _upsert_channel(
        self,
        cursor: sqlite3.Cursor,
        channel: dict[str, Any],
        guild_id: str | None,
        observed_at_ms: int,
    ) -> tuple[str, bool]:
        channel_id = _snowflake(channel["id"], "channel.id")
        raw_kind = channel.get("type")
        kind = _channel_kind(raw_kind)
        parent_container = channel.get("categoryId")
        parent_container_id = (
            _snowflake(parent_container, "channel.categoryId")
            if parent_container not in {None, ""}
            else None
        )
        cursor.execute(
            """
            INSERT INTO channels(
                channel_id, guild_id, parent_container_id, kind, name, topic,
                position, nsfw, first_seen_at_ms, last_seen_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET
                guild_id = COALESCE(excluded.guild_id, channels.guild_id),
                parent_container_id = COALESCE(
                    excluded.parent_container_id, channels.parent_container_id
                ),
                kind = COALESCE(excluded.kind, channels.kind),
                name = COALESCE(excluded.name, channels.name),
                topic = COALESCE(excluded.topic, channels.topic),
                position = COALESCE(excluded.position, channels.position),
                nsfw = COALESCE(excluded.nsfw, channels.nsfw),
                last_seen_at_ms = MAX(channels.last_seen_at_ms, excluded.last_seen_at_ms)
            """,
            (
                channel_id,
                guild_id,
                parent_container_id,
                kind,
                channel.get("name"),
                channel.get("topic"),
                channel.get("position"),
                int(bool(channel["isNsfw"])) if "isNsfw" in channel else None,
                observed_at_ms,
                observed_at_ms,
            ),
        )
        is_thread = _is_thread_kind(raw_kind, kind)
        if is_thread and parent_container_id is not None:
            cursor.execute(
                """
                INSERT INTO threads(
                    thread_id, parent_channel_id, archived, locked,
                    archive_timestamp_ms, auto_archive_duration, discovered_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    parent_channel_id = excluded.parent_channel_id,
                    archived = COALESCE(excluded.archived, threads.archived),
                    locked = COALESCE(excluded.locked, threads.locked),
                    archive_timestamp_ms = COALESCE(
                        excluded.archive_timestamp_ms, threads.archive_timestamp_ms
                    ),
                    auto_archive_duration = COALESCE(
                        excluded.auto_archive_duration, threads.auto_archive_duration
                    )
                """,
                (
                    channel_id,
                    parent_container_id,
                    int(bool(channel["isArchived"])) if "isArchived" in channel else None,
                    int(bool(channel["isLocked"])) if "isLocked" in channel else None,
                    _parse_timestamp_ms(channel.get("archiveTimestamp")),
                    channel.get("autoArchiveDuration"),
                    observed_at_ms,
                ),
            )
        return channel_id, is_thread

    def _upsert_user(
        self,
        cursor: sqlite3.Cursor,
        user: dict[str, Any] | None,
        observed_at_ms: int,
    ) -> str | None:
        if not user or user.get("id") in {None, ""}:
            return None
        user_id = _snowflake(user["id"], "user.id")
        cursor.execute(
            """
            INSERT INTO users(
                user_id, username, display_name, discriminator, avatar_url,
                is_bot, first_seen_at_ms, last_seen_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = COALESCE(excluded.username, users.username),
                display_name = COALESCE(excluded.display_name, users.display_name),
                discriminator = COALESCE(excluded.discriminator, users.discriminator),
                avatar_url = COALESCE(excluded.avatar_url, users.avatar_url),
                is_bot = COALESCE(excluded.is_bot, users.is_bot),
                last_seen_at_ms = MAX(users.last_seen_at_ms, excluded.last_seen_at_ms)
            """,
            (
                user_id,
                user.get("name") or user.get("username"),
                user.get("nickname") or user.get("globalName") or user.get("displayName"),
                user.get("discriminator"),
                user.get("avatarUrl") or user.get("avatar"),
                int(bool(user["isBot"])) if "isBot" in user else None,
                observed_at_ms,
                observed_at_ms,
            ),
        )
        return user_id

    def _normalized_message(self, message: dict[str, Any]) -> dict[str, Any]:
        attachments = []
        for attachment in message.get("attachments") or []:
            attachments.append(
                {
                    "id": str(attachment.get("id", "")),
                    "fileName": attachment.get("fileName") or attachment.get("filename"),
                    "fileSizeBytes": _attachment_size(attachment),
                    "contentType": attachment.get("contentType") or attachment.get("content_type"),
                    "width": attachment.get("width"),
                    "height": attachment.get("height"),
                }
            )
        reactions = []
        for reaction in message.get("reactions") or []:
            emoji = reaction.get("emoji") or {}
            reactions.append(
                {
                    "emojiId": str(emoji.get("id")) if emoji.get("id") is not None else None,
                    "emojiName": emoji.get("name") or emoji.get("code"),
                    "count": reaction.get("count", 0),
                }
            )
        mentions = []
        for mention in message.get("mentions") or []:
            if mention.get("id") is not None:
                mentions.append(str(mention["id"]))
        return {
            "id": str(message.get("id")),
            "type": message.get("type"),
            "timestamp": message.get("timestamp"),
            "timestampEdited": message.get("timestampEdited"),
            "isPinned": bool(message.get("isPinned", False)),
            "content": message.get("content") or "",
            "authorId": str((message.get("author") or {}).get("id", "")),
            "attachments": attachments,
            "reactions": reactions,
            "mentions": mentions,
            "reference": message.get("reference"),
            "embeds": message.get("embeds") or [],
            "stickers": message.get("stickers") or [],
            "forwardedMessage": message.get("forwardedMessage"),
            "interaction": message.get("interaction"),
        }

    def _project_relations(
        self,
        cursor: sqlite3.Cursor,
        *,
        message_pk: int,
        message: dict[str, Any],
        source_event_pk: int,
    ) -> None:
        cursor.execute(
            "UPDATE attachments SET is_current = 0 WHERE message_pk = ?",
            (message_pk,),
        )
        for attachment in message.get("attachments") or []:
            attachment_id = _snowflake(attachment["id"], "attachment.id")
            incoming_size = _attachment_size(attachment)
            existing = cursor.execute(
                """
                SELECT a.blob_sha256, b.byte_size
                FROM attachments a
                LEFT JOIN blobs b ON b.sha256 = a.blob_sha256
                WHERE a.message_pk = ? AND a.attachment_id = ?
                """,
                (message_pk, attachment_id),
            ).fetchone()
            if (
                existing is not None
                and existing["blob_sha256"] is not None
                and incoming_size is not None
            ):
                if existing["byte_size"] is None:
                    raise RuntimeError(
                        "verified attachment blob relation is missing blob metadata"
                    )
                if int(existing["byte_size"]) != incoming_size:
                    raise AttachmentIdentityConflict(
                        "ATTACHMENT_BLOB_SIZE_CONFLICT: "
                        f"attachment {attachment_id} reports {incoming_size} bytes "
                        f"but archived blob has {int(existing['byte_size'])} bytes"
                    )

            remote, remote_standing = _redact_remote_locator(attachment.get("url"))
            cursor.execute(
                """
                INSERT INTO attachments(
                    attachment_id, message_pk, filename, expected_size, reported_mime,
                    width, height, content_standing, is_current, remote_locator_redacted,
                    remote_locator_standing, source_event_pk
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'METADATA_ONLY', 1, ?, ?, ?)
                ON CONFLICT(message_pk, attachment_id) DO UPDATE SET
                    filename = COALESCE(excluded.filename, attachments.filename),
                    expected_size = COALESCE(
                        excluded.expected_size, attachments.expected_size
                    ),
                    reported_mime = COALESCE(
                        excluded.reported_mime, attachments.reported_mime
                    ),
                    width = COALESCE(excluded.width, attachments.width),
                    height = COALESCE(excluded.height, attachments.height),
                    is_current = 1,
                    remote_locator_redacted = COALESCE(
                        excluded.remote_locator_redacted,
                        attachments.remote_locator_redacted
                    ),
                    remote_locator_standing = excluded.remote_locator_standing,
                    source_event_pk = excluded.source_event_pk
                """,
                (
                    attachment_id,
                    message_pk,
                    attachment.get("fileName") or attachment.get("filename"),
                    incoming_size,
                    attachment.get("contentType") or attachment.get("content_type"),
                    attachment.get("width"),
                    attachment.get("height"),
                    remote,
                    remote_standing,
                    source_event_pk,
                ),
            )

        cursor.execute("DELETE FROM reactions WHERE message_pk = ?", (message_pk,))
        for reaction in message.get("reactions") or []:
            emoji = reaction.get("emoji") or {}
            emoji_id = str(emoji["id"]) if emoji.get("id") is not None else None
            emoji_name = emoji.get("name") or emoji.get("code") or "unknown"
            emoji_key = emoji_id or f"name:{emoji_name}"
            cursor.execute(
                """
                INSERT INTO reactions(
                    message_pk, emoji_key, emoji_id, emoji_name, reaction_count, source_event_pk
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    message_pk,
                    emoji_key,
                    emoji_id,
                    emoji_name,
                    int(reaction.get("count", 0)),
                    source_event_pk,
                ),
            )

        cursor.execute("DELETE FROM mentions WHERE message_pk = ?", (message_pk,))
        for ordinal, mention in enumerate(message.get("mentions") or []):
            if mention.get("id") is None:
                continue
            target_id = _snowflake(mention["id"], "mention.id")
            cursor.execute(
                """
                INSERT INTO mentions(
                    message_pk, mention_type, target_id, ordinal, source_event_pk
                ) VALUES (?, 'USER', ?, ?, ?)
                """,
                (message_pk, target_id, ordinal, source_event_pk),
            )

        cursor.execute("DELETE FROM reply_edges WHERE source_message_pk = ?", (message_pk,))
        reference = message.get("reference")
        if isinstance(reference, dict) and reference.get("messageId") not in {None, ""}:
            target_message_id = _snowflake(reference["messageId"], "reference.messageId")
            target = cursor.execute(
                "SELECT message_pk FROM messages WHERE message_id = ?",
                (target_message_id,),
            ).fetchone()
            target_channel_id = reference.get("channelId")
            target_guild_id = reference.get("guildId")
            cursor.execute(
                """
                INSERT INTO reply_edges(
                    source_message_pk, target_message_id, target_channel_id,
                    target_guild_id, reference_type, resolved_target_pk, source_event_pk
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_pk,
                    target_message_id,
                    _snowflake(target_channel_id, "reference.channelId")
                    if target_channel_id not in {None, ""}
                    else None,
                    _snowflake(target_guild_id, "reference.guildId")
                    if target_guild_id not in {None, ""}
                    else None,
                    str(reference.get("type") or "REPLY"),
                    int(target[0]) if target is not None else None,
                    source_event_pk,
                ),
            )

    def _upsert_message(
        self,
        cursor: sqlite3.Cursor,
        *,
        ingest_run_id: str,
        root_event_pk: int,
        guild_id: str | None,
        channel_id: str,
        message: dict[str, Any],
        observed_at_ms: int,
        message_event_kind: str = "MESSAGE_OBSERVATION",
        message_evidence_kind: str = "DCE_MESSAGE_DERIVED",
        message_dedupe_prefix: str = "dce-message",
        prefer_current_by_validated_order: bool = False,
    ) -> tuple[bool, bool, bool]:
        message_id = _snowflake(message["id"], "message.id")
        author_id = self._upsert_user(cursor, message.get("author"), observed_at_ms)
        created_at_ms = _parse_timestamp_ms(message.get("timestamp"))
        if created_at_ms is None:
            raise ValueError(f"message {message_id} missing timestamp")

        raw_message = _json_dumps(message)
        raw_digest = _sha256_text(raw_message)
        message_event_pk, _ = self._insert_raw_event(
            cursor,
            ingest_run_id=ingest_run_id,
            parent_event_pk=root_event_pk,
            event_kind=message_event_kind,
            evidence_kind=message_evidence_kind,
            guild_id=guild_id,
            channel_id=channel_id,
            message_id=message_id,
            observed_at_ms=observed_at_ms,
            payload_json=raw_message,
            dedupe_key=(
                f"{message_dedupe_prefix}:{ingest_run_id}:{message_id}:{raw_digest}"
            ),
        )

        existing_message = cursor.execute(
            "SELECT message_pk FROM messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        message_created = existing_message is None
        if message_created:
            cursor.execute(
                """
                INSERT INTO messages(
                    message_id, message_order_key, guild_id, channel_id, author_id,
                    message_type, flags, created_at_ms, first_seen_at_ms,
                    last_seen_at_ms, state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PRESENT')
                """,
                (
                    message_id,
                    _snowflake_order_key(message_id),
                    guild_id,
                    channel_id,
                    author_id,
                    _message_type_code(message.get("type")),
                    message.get("flags"),
                    created_at_ms,
                    observed_at_ms,
                    observed_at_ms,
                ),
            )
            message_pk = int(cursor.lastrowid)
        else:
            message_pk = int(existing_message[0])
            cursor.execute(
                """
                UPDATE messages SET
                    guild_id = COALESCE(?, guild_id),
                    channel_id = ?,
                    author_id = COALESCE(?, author_id),
                    message_type = COALESCE(?, message_type),
                    flags = COALESCE(?, flags),
                    last_seen_at_ms = MAX(last_seen_at_ms, ?)
                WHERE message_pk = ?
                """,
                (
                    guild_id,
                    channel_id,
                    author_id,
                    _message_type_code(message.get("type")),
                    message.get("flags"),
                    observed_at_ms,
                    message_pk,
                ),
            )

        normalized = self._normalized_message(message)
        normalized_json = _json_dumps(normalized)
        state_hash = _sha256_text(normalized_json)
        version = cursor.execute(
            "SELECT version_pk FROM message_versions WHERE message_pk = ? AND state_hash = ?",
            (message_pk, state_hash),
        ).fetchone()
        version_created = version is None
        if version_created:
            version_ref = f"message-version:{message_id}:{state_hash[:24]}"
            cursor.execute(
                """
                INSERT INTO message_versions(
                    version_ref, message_pk, observed_at_ms, edited_at_ms,
                    is_pinned, content, state_hash, normalized_json, source_event_pk
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version_ref,
                    message_pk,
                    observed_at_ms,
                    _parse_timestamp_ms(message.get("timestampEdited")),
                    int(bool(message.get("isPinned", False))),
                    message.get("content") or "",
                    state_hash,
                    normalized_json,
                    message_event_pk,
                ),
            )
            version_pk = int(cursor.lastrowid)
        else:
            version_pk = int(version[0])

        cursor.execute(
            """
            INSERT OR IGNORE INTO message_version_observations(
                version_pk, source_event_pk, observed_at_ms
            ) VALUES (?, ?, ?)
            """,
            (version_pk, message_event_pk, observed_at_ms),
        )

        pending_tombstone = (
            cursor.execute(
                """
                SELECT observed_at_ms, source_event_pk
                FROM message_tombstones
                WHERE message_id = ?
                """,
                (message_id,),
            ).fetchone()
            if message_created
            else None
        )

        current = cursor.execute(
            """
            SELECT m.current_observed_at_ms, m.deleted_at_ms, v.state_hash
            FROM messages m
            LEFT JOIN message_versions v ON v.version_pk = m.current_version_pk
            WHERE m.message_pk = ?
            """,
            (message_pk,),
        ).fetchone()
        current_observed = int(current[0]) if current and current[0] is not None else -1
        current_hash = str(current[2]) if current and current[2] is not None else ""
        may_become_current = current is None or current[1] is None
        newer = prefer_current_by_validated_order or observed_at_ms > current_observed or (
            observed_at_ms == current_observed
            and state_hash > current_hash
        )
        became_current = False
        if pending_tombstone is not None:
            cursor.execute(
                """
                UPDATE messages SET
                    current_version_pk = ?,
                    current_observed_at_ms = ?,
                    author_id = COALESCE(?, author_id),
                    deleted_at_ms = ?,
                    tombstone_event_pk = ?,
                    state = 'DELETED'
                WHERE message_pk = ?
                """,
                (
                    version_pk,
                    observed_at_ms,
                    author_id,
                    int(pending_tombstone["observed_at_ms"]),
                    int(pending_tombstone["source_event_pk"]),
                    message_pk,
                ),
            )
            self._project_relations(
                cursor,
                message_pk=message_pk,
                message=message,
                source_event_pk=message_event_pk,
            )
        elif may_become_current and newer:
            cursor.execute(
                """
                UPDATE messages SET
                    current_version_pk = ?,
                    current_observed_at_ms = ?,
                    author_id = COALESCE(?, author_id),
                    state = 'PRESENT'
                WHERE message_pk = ?
                """,
                (version_pk, observed_at_ms, author_id, message_pk),
            )
            self._project_relations(
                cursor,
                message_pk=message_pk,
                message=message,
                source_event_pk=message_event_pk,
            )
            became_current = True

        cursor.execute(
            """
            UPDATE reply_edges SET resolved_target_pk = ?
            WHERE target_message_id = ? AND resolved_target_pk IS NULL
            """,
            (message_pk, message_id),
        )
        return message_created, version_created, became_current

    def _derive_coverage_standing(self, manifest: dict[str, Any] | None) -> str:
        if manifest is None:
            return "UNKNOWN"
        requested = str(manifest.get("standing") or manifest.get("status") or "UNKNOWN").upper()
        if requested not in VALID_STANDINGS:
            return "UNKNOWN"
        gaps = manifest.get("gaps") or []
        if any(not bool(gap.get("bounded", False)) for gap in gaps if isinstance(gap, dict)):
            return "UNKNOWN"
        discovery_complete = bool(manifest.get("scopeDiscoveryComplete", False))
        discovered = int(manifest.get("discoveredThreads", 0) or 0)
        completed = int(manifest.get("completedThreads", 0) or 0)
        bounded_failures = sum(
            int(manifest.get(key, 0) or 0)
            for key in ("skippedContainers", "deniedContainers", "failedContainers")
        )
        boundaries = all(
            bool(manifest.get(key, False))
            for key in ("lowerTerminalProven", "upperFenceProven", "paginationTerminalProven")
        )
        attachments_required = bool(manifest.get("attachmentsRequired", False))
        attachments_closed = int(manifest.get("attachmentExpected", 0) or 0) == int(
            manifest.get("attachmentStored", 0) or 0
        )
        if requested in COMPLETE_STANDINGS:
            if not discovery_complete or not boundaries or completed != discovered:
                return "UNKNOWN"
            if bounded_failures or gaps:
                return "PARTIAL"
            if attachments_required and not attachments_closed:
                return "PARTIAL"
            if requested == "TEMPORALLY_COMPLETE" and not bool(
                manifest.get("continuityProven", False)
            ):
                return "UNKNOWN"
            return requested
        if requested == "PARTIAL":
            return "PARTIAL" if discovery_complete else "UNKNOWN"
        return "UNKNOWN"

    def _apply_coverage(
        self,
        cursor: sqlite3.Cursor,
        *,
        manifest: dict[str, Any] | None,
        guild_id: str | None,
        channel_id: str,
        is_thread: bool,
        observed_count: int,
        run_id: str,
        proof_digest: str,
        observed_at_ms: int,
        source_version: str | None,
        content_representation: str,
    ) -> str:
        manifest = dict(manifest or {})
        scope_type = "thread" if is_thread else "channel"
        scope_id = channel_id
        verified_attachment_count = int(
            cursor.execute(
                """
                SELECT count(*)
                FROM attachments a
                JOIN messages m ON m.message_pk = a.message_pk
                WHERE m.channel_id = ?
                  AND a.is_current = 1
                  AND a.content_standing = 'ARCHIVED'
                """,
                (channel_id,),
            ).fetchone()[0]
        )
        manifest["attachmentStored"] = verified_attachment_count
        standing = self._derive_coverage_standing(manifest)
        archive_high, index_high = self._state()
        cursor.execute(
            """
            INSERT INTO coverage(
                scope_type, scope_id, guild_id, channel_id, thread_id, standing,
                scope_discovery_complete, requested_lower_message_id,
                requested_upper_message_id, oldest_observed_message_id,
                newest_observed_message_id, observed_message_count, fetched_page_count,
                discovered_threads, completed_threads, skipped_containers,
                denied_containers, failed_containers, lower_terminal_proven,
                upper_fence_proven, pagination_terminal_proven, filter_applied,
                content_representation, message_fidelity_standing, raw_evidence_kind,
                version_observation_standing, attachment_expected, attachment_stored,
                continuity_start_ms, continuity_end_ms, continuity_proven,
                last_backfill_at_ms, last_incremental_at_ms, last_reconciliation_at_ms,
                source_api_version, ingest_impl_version,
                archive_high_sequence, index_high_sequence
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            ON CONFLICT(scope_type, scope_id) DO UPDATE SET
                guild_id = excluded.guild_id,
                channel_id = excluded.channel_id,
                thread_id = excluded.thread_id,
                standing = excluded.standing,
                scope_discovery_complete = excluded.scope_discovery_complete,
                requested_lower_message_id = excluded.requested_lower_message_id,
                requested_upper_message_id = excluded.requested_upper_message_id,
                oldest_observed_message_id = excluded.oldest_observed_message_id,
                newest_observed_message_id = excluded.newest_observed_message_id,
                observed_message_count = excluded.observed_message_count,
                fetched_page_count = excluded.fetched_page_count,
                discovered_threads = excluded.discovered_threads,
                completed_threads = excluded.completed_threads,
                skipped_containers = excluded.skipped_containers,
                denied_containers = excluded.denied_containers,
                failed_containers = excluded.failed_containers,
                lower_terminal_proven = excluded.lower_terminal_proven,
                upper_fence_proven = excluded.upper_fence_proven,
                pagination_terminal_proven = excluded.pagination_terminal_proven,
                filter_applied = excluded.filter_applied,
                content_representation = excluded.content_representation,
                message_fidelity_standing = excluded.message_fidelity_standing,
                raw_evidence_kind = excluded.raw_evidence_kind,
                version_observation_standing = excluded.version_observation_standing,
                attachment_expected = excluded.attachment_expected,
                attachment_stored = excluded.attachment_stored,
                continuity_start_ms = excluded.continuity_start_ms,
                continuity_end_ms = excluded.continuity_end_ms,
                continuity_proven = excluded.continuity_proven,
                last_backfill_at_ms = excluded.last_backfill_at_ms,
                last_incremental_at_ms = excluded.last_incremental_at_ms,
                last_reconciliation_at_ms = excluded.last_reconciliation_at_ms,
                source_api_version = excluded.source_api_version,
                ingest_impl_version = excluded.ingest_impl_version,
                archive_high_sequence = excluded.archive_high_sequence,
                index_high_sequence = excluded.index_high_sequence
            """,
            (
                scope_type,
                scope_id,
                guild_id,
                channel_id,
                channel_id if is_thread else None,
                standing,
                int(bool(manifest.get("scopeDiscoveryComplete", False))),
                manifest.get("requestedLowerMessageId"),
                manifest.get("requestedUpperMessageId"),
                manifest.get("oldestObservedMessageId"),
                manifest.get("newestObservedMessageId"),
                int(manifest.get("messageCount", observed_count) or 0),
                int(manifest.get("pageCount", 0) or 0),
                int(manifest.get("discoveredThreads", 0) or 0),
                int(manifest.get("completedThreads", 0) or 0),
                int(manifest.get("skippedContainers", 0) or 0),
                int(manifest.get("deniedContainers", 0) or 0),
                int(manifest.get("failedContainers", 0) or 0),
                int(bool(manifest.get("lowerTerminalProven", False))),
                int(bool(manifest.get("upperFenceProven", False))),
                int(bool(manifest.get("paginationTerminalProven", False))),
                int(bool(manifest.get("filterApplied", False))),
                str(manifest.get("contentRepresentation") or content_representation),
                str(manifest.get("messageFidelityStanding") or "UNKNOWN"),
                str(manifest.get("rawEvidenceKind") or "DCE_EXPORT_JSON"),
                str(manifest.get("versionObservationStanding") or "OBSERVED_ONLY"),
                int(manifest.get("attachmentExpected", 0) or 0),
                int(manifest.get("attachmentStored", 0) or 0),
                _parse_timestamp_ms(manifest.get("continuityStart")),
                _parse_timestamp_ms(manifest.get("continuityEnd")),
                int(bool(manifest.get("continuityProven", False))),
                observed_at_ms,
                _parse_timestamp_ms(manifest.get("lastIncremental")),
                _parse_timestamp_ms(manifest.get("lastReconciliation")),
                manifest.get("sourceApiVersion"),
                source_version,
                archive_high,
                index_high,
            ),
        )
        cursor.execute(
            "UPDATE coverage SET current_proof_digest = ? "
            "WHERE scope_type = ? AND scope_id = ?",
            (proof_digest, scope_type, scope_id),
        )
        cursor.execute(
            "DELETE FROM coverage_gaps WHERE scope_type = ? AND scope_id = ? "
            "AND evidence_run_id = ?",
            (scope_type, scope_id, run_id),
        )
        for gap in manifest.get("gaps") or []:
            if not isinstance(gap, dict):
                continue
            cursor.execute(
                """
                INSERT INTO coverage_gaps(
                    scope_type, scope_id, gap_kind, lower_message_id, upper_message_id,
                    affected_predicate, bounded, discovered_at_ms, reason, evidence_run_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scope_type,
                    scope_id,
                    str(gap.get("kind") or "UNKNOWN"),
                    gap.get("lowerMessageId"),
                    gap.get("upperMessageId"),
                    gap.get("affectedPredicate"),
                    int(bool(gap.get("bounded", False))),
                    observed_at_ms,
                    gap.get("reason"),
                    run_id,
                ),
            )
        return standing

    def import_dce_text(
        self,
        text: str,
        *,
        coverage_manifest: dict[str, Any] | None = None,
        source_identity: str = "Tyrrrz/DiscordChatExporter",
        source_version: str | None = None,
        content_representation: str = "UNKNOWN",
    ) -> dict[str, Any]:
        document = json.loads(text)
        if not isinstance(document, dict):
            raise ValueError("DCE export root must be an object")
        messages = document.get("messages")
        if not isinstance(messages, list):
            raise ValueError("DCE export messages must be an array")
        channel = document.get("channel")
        if not isinstance(channel, dict) or channel.get("id") is None:
            raise ValueError("DCE export requires channel.id")
        observed_at_ms = _parse_timestamp_ms(document.get("exportedAt")) or _now_ms()
        source_digest = _sha256_text(text)
        guild = document.get("guild") if isinstance(document.get("guild"), dict) else None

        with self.conn:
            cursor = self.conn.cursor()
            guild_id = self._upsert_guild(cursor, guild, observed_at_ms)
            channel_id, is_thread = self._upsert_channel(
                cursor, channel, guild_id, observed_at_ms
            )
            filter_applied = bool((coverage_manifest or {}).get("filterApplied", False))
            run_id, run_created = self._ensure_ingest_run(
                cursor,
                source_kind="DCE_EXPORT_JSON",
                source_identity=source_identity,
                source_version=source_version,
                source_digest=source_digest,
                observed_at_ms=observed_at_ms,
                coverage_manifest=coverage_manifest,
                filter_applied=filter_applied,
                filter_spec=(coverage_manifest or {}).get("filterSpec"),
                content_representation=content_representation,
                evidence_fidelity="DERIVED_EXPORT",
            )
            scope_type = "thread" if is_thread else "channel"
            manifest_json = _json_dumps(coverage_manifest or {})
            coverage_manifest_digest = _sha256_text(manifest_json)
            coverage_proof_digest = _sha256_text(
                _json_dumps(
                    {
                        "sourceDigest": source_digest,
                        "scopeType": scope_type,
                        "scopeId": channel_id,
                        "coverageManifestDigest": coverage_manifest_digest,
                    }
                )
            )
            cursor.execute(
                """
                INSERT OR IGNORE INTO coverage_proofs(
                    proof_digest, coverage_manifest_digest, source_digest,
                    scope_type, scope_id, ingest_run_id, observed_at_ms, manifest_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    coverage_proof_digest,
                    coverage_manifest_digest,
                    source_digest,
                    scope_type,
                    channel_id,
                    run_id,
                    observed_at_ms,
                    manifest_json,
                ),
            )
            proof_created = cursor.rowcount > 0
            root_event_pk, root_event_created = self._insert_raw_event(
                cursor,
                ingest_run_id=run_id,
                parent_event_pk=None,
                event_kind="DCE_EXPORT_ARTIFACT",
                evidence_kind="DCE_EXPORT_JSON",
                guild_id=guild_id,
                channel_id=channel_id,
                message_id=None,
                observed_at_ms=observed_at_ms,
                payload_json=text,
                dedupe_key=f"dce-export:{source_digest}",
            )
            message_created = 0
            version_created = 0
            for message in messages:
                if not isinstance(message, dict):
                    raise ValueError("DCE messages must contain objects")
                created, versioned, _became_current = self._upsert_message(
                    cursor,
                    ingest_run_id=run_id,
                    root_event_pk=root_event_pk,
                    guild_id=guild_id,
                    channel_id=channel_id,
                    message=message,
                    observed_at_ms=observed_at_ms,
                )
                message_created += int(created)
                version_created += int(versioned)

            mutated = (
                run_created
                or root_event_created
                or message_created > 0
                or version_created > 0
                or proof_created
            )
            if mutated:
                high = self._bump_high_sequence(cursor)
            else:
                high, _ = self._state()
            standing = self._apply_coverage(
                cursor,
                manifest=coverage_manifest,
                guild_id=guild_id,
                channel_id=channel_id,
                is_thread=is_thread,
                observed_count=len(messages),
                run_id=run_id,
                proof_digest=coverage_proof_digest,
                observed_at_ms=observed_at_ms,
                source_version=source_version,
                content_representation=content_representation,
            )
            cursor.execute(
                "UPDATE ingest_runs SET finished_at_ms = ?, status = 'COMPLETE' "
                "WHERE ingest_run_id = ?",
                (_now_ms(), run_id),
            )
            cursor.execute(
                "UPDATE coverage SET archive_high_sequence = ?, index_high_sequence = ? "
                "WHERE scope_type = ? AND scope_id = ?",
                (high, high, "thread" if is_thread else "channel", channel_id),
            )

        return {
            "schemaVersion": 1,
            "kind": "ordivon.discord-archive-import",
            "ingestRunId": run_id,
            "sourceDigest": source_digest,
            "messageCount": len(messages),
            "messagesCreated": message_created,
            "versionsCreated": version_created,
            "coverageStanding": standing,
            "coverageManifestDigest": coverage_manifest_digest,
            "coverageProofDigest": coverage_proof_digest,
            "coverageProofCreated": proof_created,
            "idempotentReplay": not mutated,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def import_dce_file(
        self,
        path: str | Path,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.import_dce_text(Path(path).read_text(encoding="utf-8"), **kwargs)

    @staticmethod
    def _validate_historical_record(
        record: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], int]:
        if record.get("kind") != "ordivon.discord.historical.message.r1":
            raise HistoricalRecordError(
                "historical record kind must be ordivon.discord.historical.message.r1"
            )
        fidelity = str(record.get("fidelity") or "")
        if fidelity == "DCE_CSV_LOSSY_NO_MESSAGE_ID":
            raise HistoricalRecordUnsupported(
                "DCE_CSV_LOSSY_NO_MESSAGE_ID cannot enter canonical messages "
                "because Discord message identity is absent"
            )
        if fidelity != "DCE_JSON_RICH_TRANSFORMED":
            raise HistoricalRecordError(
                f"unsupported historical record fidelity: {fidelity or 'missing'}"
            )

        message_id = _snowflake(record.get("messageId"), "historical.messageId")
        channel_type = record.get("channelType")
        channel_kind = _channel_kind(channel_type)
        has_dm_marker = "isDm" in record
        is_dm = record.get("isDm")
        if has_dm_marker and not isinstance(is_dm, bool):
            raise HistoricalRecordError("historical isDm must be boolean when present")

        guild_value = record.get("guildId")
        if has_dm_marker and is_dm:
            if channel_kind not in {1, 3}:
                raise HistoricalRecordError(
                    "historical isDm=true requires a direct-message channel type"
                )
            if guild_value not in {None, ""}:
                raise HistoricalRecordError(
                    "historical isDm=true requires guildId=null"
                )
            guild_id = None
        else:
            if has_dm_marker and guild_value in {None, ""}:
                raise HistoricalRecordError(
                    "historical isDm=false requires an exact guildId"
                )
            guild_id = _snowflake(guild_value, "historical.guildId")
            if has_dm_marker and channel_kind in {1, 3}:
                raise HistoricalRecordError(
                    "historical isDm=false cannot use a direct-message channel type"
                )

        channel_id = _snowflake(record.get("channelId"), "historical.channelId")
        parent = record.get("parentId")
        parent_id = (
            _snowflake(parent, "historical.parentId")
            if parent not in {None, ""}
            else None
        )

        raw = record.get("rawMessage")
        if not isinstance(raw, Mapping):
            raise HistoricalRecordError("rich historical record requires rawMessage object")
        raw_message = dict(raw)
        if _snowflake(raw_message.get("id"), "historical.rawMessage.id") != message_id:
            raise HistoricalRecordError("historical messageId/rawMessage.id mismatch")

        record_content = record.get("content")
        normalized_content = "" if record_content is None else str(record_content)
        raw_content = raw_message.get("content")
        raw_content_text = "" if raw_content is None else str(raw_content)
        if normalized_content != raw_content_text:
            raise HistoricalRecordError("historical content/rawMessage.content mismatch")

        record_author_id = record.get("authorId")
        raw_author = (
            raw_message.get("author")
            if isinstance(raw_message.get("author"), Mapping)
            else {}
        )
        raw_author_id = raw_author.get("id")
        if record_author_id not in {None, ""}:
            if _snowflake(record_author_id, "historical.authorId") != _snowflake(
                raw_author_id,
                "historical.rawMessage.author.id",
            ):
                raise HistoricalRecordError(
                    "historical authorId/rawMessage.author.id mismatch"
                )

        timestamp = record.get("timestamp")
        raw_timestamp = raw_message.get("timestamp")
        if timestamp not in {None, ""} and raw_timestamp not in {None, ""}:
            if str(timestamp) != str(raw_timestamp):
                raise HistoricalRecordError(
                    "historical timestamp/rawMessage.timestamp mismatch"
                )
        observed_at_ms = (
            _parse_timestamp_ms((record.get("export") or {}).get("exportedAt"))
            if isinstance(record.get("export"), Mapping)
            else None
        )
        observed_at_ms = (
            observed_at_ms
            or _parse_timestamp_ms(timestamp)
            or _parse_timestamp_ms(raw_timestamp)
            or _now_ms()
        )

        export = record.get("export")
        if not isinstance(export, Mapping):
            raise HistoricalRecordError("historical record requires export provenance")
        source_file_sha256 = str(export.get("sourceFileSha256") or "")
        if not source_file_sha256.startswith("sha256:"):
            raise HistoricalRecordError("sourceFileSha256 must use sha256:<hex>")
        digest_hex = source_file_sha256.removeprefix("sha256:")
        if len(digest_hex) != 64 or any(
            char not in "0123456789abcdefABCDEF" for char in digest_hex
        ):
            raise HistoricalRecordError("sourceFileSha256 must contain 64 hex digits")
        ordinal = export.get("sourceOrdinal")
        if isinstance(ordinal, bool):
            raise HistoricalRecordError("sourceOrdinal must be a non-negative integer")
        try:
            ordinal_int = int(ordinal)
        except (TypeError, ValueError) as exc:
            raise HistoricalRecordError(
                "sourceOrdinal must be a non-negative integer"
            ) from exc
        if ordinal_int < 0:
            raise HistoricalRecordError("sourceOrdinal must be non-negative")

        guild = {
            "id": guild_id,
            "name": record.get("guildName"),
        }
        channel = {
            "id": channel_id,
            "type": record.get("channelType"),
            "name": record.get("channelName"),
            "categoryId": parent_id,
        }
        provenance = {
            "recordId": str(record.get("recordId") or ""),
            "fidelity": fidelity,
            "sourceFileSha256": source_file_sha256,
            "sourceFile": export.get("sourceFile"),
            "sourceOrdinal": ordinal_int,
            "exporterVersion": export.get("exporterVersion"),
            "exporterSourceRevision": export.get("exporterSourceRevision"),
        }
        if not provenance["recordId"]:
            raise HistoricalRecordError("historical recordId is required")
        return guild, channel, raw_message, observed_at_ms

    def import_historical_records(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        source_contract: str = "ordivon.discord.historical.message.r1",
    ) -> dict[str, Any]:
        record_count = 0
        source_files: set[str] = set()
        messages_created = 0
        versions_created = 0
        mutated = False
        run_ids: set[str] = set()

        with self.conn:
            cursor = self.conn.cursor()
            for record in records:
                if not isinstance(record, Mapping):
                    raise HistoricalRecordError("historical records must be objects")
                guild, channel, raw_message, observed_at_ms = (
                    self._validate_historical_record(record)
                )
                export = record["export"]
                source_file_sha256 = str(export["sourceFileSha256"])
                source_files.add(source_file_sha256)
                source_digest = _sha256_text(
                    f"{source_contract}:{source_file_sha256}"
                )
                source_version = (
                    str(export.get("exporterVersion"))
                    if export.get("exporterVersion") is not None
                    else None
                )
                run_id, run_created = self._ensure_ingest_run(
                    cursor,
                    source_kind="DCE_HISTORICAL_JSON_R1",
                    source_identity=source_contract,
                    source_version=source_version,
                    source_digest=source_digest,
                    observed_at_ms=observed_at_ms,
                    coverage_manifest=None,
                    filter_applied=False,
                    filter_spec=None,
                    content_representation="DCE_TRANSFORMED_JSON",
                    evidence_fidelity="DCE_JSON_RICH_TRANSFORMED",
                )
                run_ids.add(run_id)
                guild_id = self._upsert_guild(cursor, guild, observed_at_ms)
                channel_id, _is_thread = self._upsert_channel(
                    cursor,
                    channel,
                    guild_id,
                    observed_at_ms,
                )

                record_json = _json_dumps(dict(record))
                record_id = str(record["recordId"])
                ordinal = int(export["sourceOrdinal"])
                root_event_pk, root_created = self._insert_raw_event(
                    cursor,
                    ingest_run_id=run_id,
                    parent_event_pk=None,
                    event_kind="DCE_HISTORICAL_RECORD",
                    evidence_kind="DCE_NORMALIZED_RECORD_R1",
                    guild_id=guild_id,
                    channel_id=channel_id,
                    message_id=str(record["messageId"]),
                    observed_at_ms=observed_at_ms,
                    payload_json=record_json,
                    dedupe_key=(
                        "dce-historical-record:"
                        f"{source_file_sha256}:{ordinal}:{record_id}:"
                        f"{_sha256_text(record_json)}"
                    ),
                )
                message_created, version_created, _became_current = self._upsert_message(
                    cursor,
                    ingest_run_id=run_id,
                    root_event_pk=root_event_pk,
                    guild_id=guild_id,
                    channel_id=channel_id,
                    message=raw_message,
                    observed_at_ms=observed_at_ms,
                )
                record_count += 1
                messages_created += int(message_created)
                versions_created += int(version_created)
                mutated = (
                    mutated
                    or run_created
                    or root_created
                    or message_created
                    or version_created
                )

            if record_count == 0:
                raise HistoricalRecordError("historical record batch is empty")

            high, _ = self._state()
            if mutated:
                high = self._bump_high_sequence(cursor)
            for run_id in run_ids:
                cursor.execute(
                    "UPDATE ingest_runs SET finished_at_ms = ?, status = 'COMPLETE' "
                    "WHERE ingest_run_id = ?",
                    (_now_ms(), run_id),
                )

        return {
            "schemaVersion": 1,
            "kind": "ordivon.discord-historical-index-import.r1",
            "sourceContract": source_contract,
            "recordCount": record_count,
            "sourceFileCount": len(source_files),
            "messagesCreated": messages_created,
            "versionsCreated": versions_created,
            "archiveHighSequence": high,
            "idempotentReplay": not mutated,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def import_historical_jsonl(
        self,
        path: str | Path,
        *,
        source_contract: str = "ordivon.discord.historical.message.r1",
    ) -> dict[str, Any]:
        path = Path(path)

        def records() -> Iterable[Mapping[str, Any]]:
            try:
                with path.open("r", encoding="utf-8") as stream:
                    for line_no, line in enumerate(stream, 1):
                        if not line.strip():
                            continue
                        try:
                            value = json.loads(line)
                        except json.JSONDecodeError as exc:
                            raise HistoricalRecordError(
                                f"invalid historical JSONL at line {line_no}"
                            ) from exc
                        if not isinstance(value, Mapping):
                            raise HistoricalRecordError(
                                f"historical JSONL line {line_no} is not an object"
                            )
                        yield value
            except OSError as exc:
                raise HistoricalRecordError(
                    f"cannot read historical JSONL: {path}"
                ) from exc

        return self.import_historical_records(
            records(),
            source_contract=source_contract,
        )


    @staticmethod
    def _validate_gateway_event(record: Mapping[str, Any]) -> dict[str, Any]:
        if record.get("kind") != "ordivon.discord.gateway-event":
            raise GatewayEventError(
                "gateway event kind must be ordivon.discord.gateway-event"
            )
        event_id = str(record.get("eventId") or "").strip()
        event_type = str(record.get("eventType") or "").strip()
        if not event_id or not event_type:
            raise GatewayEventError("gateway event requires eventId and eventType")
        observed_at_ms = _parse_timestamp_ms(record.get("observedAt"))
        if observed_at_ms is None:
            raise GatewayEventError("gateway event requires observedAt")
        normalized = dict(record)
        normalized["eventId"] = event_id
        normalized["eventType"] = event_type
        normalized["observedAtMs"] = observed_at_ms
        for key in ("guildId", "channelId", "threadId", "messageId", "userId"):
            value = record.get(key)
            normalized[key] = (
                _snowflake(value, f"gateway.{key}") if value not in {None, ""} else None
            )
        sequence = record.get("gatewaySequence")
        if sequence is not None:
            if isinstance(sequence, bool):
                raise GatewayEventError("gatewaySequence must be an integer or null")
            try:
                sequence = int(sequence)
            except (TypeError, ValueError) as exc:
                raise GatewayEventError(
                    "gatewaySequence must be an integer or null"
                ) from exc
            if sequence < 0:
                raise GatewayEventError("gatewaySequence must be non-negative")
        normalized["gatewaySequence"] = sequence
        session_digest = record.get("sessionDigest")
        if session_digest not in {None, ""}:
            session_digest = str(session_digest)
            digest_hex = session_digest.removeprefix("sha256:")
            if not session_digest.startswith("sha256:") or len(digest_hex) != 64:
                raise GatewayEventError("sessionDigest must use sha256:<64 hex>")
            if any(char not in "0123456789abcdefABCDEF" for char in digest_hex):
                raise GatewayEventError("sessionDigest must use sha256:<64 hex>")
            normalized["sessionDigest"] = session_digest.lower()
        else:
            normalized["sessionDigest"] = None
        if record.get("payload") is not None and not isinstance(
            record.get("payload"), (Mapping, list, str, int, float, bool)
        ):
            raise GatewayEventError("gateway payload is not JSON-compatible")
        if record.get("raw") is not None and not isinstance(record.get("raw"), Mapping):
            raise GatewayEventError("gateway raw must be an object or null")
        return normalized

    @staticmethod
    def _gateway_message_payload(
        event: Mapping[str, Any],
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        message_id = payload.get("id") or event.get("messageId")
        channel_id = payload.get("channelId") or event.get("channelId")
        if message_id in {None, ""} or channel_id in {None, ""}:
            raise GatewayEventError("message.create requires messageId and channelId")
        author = payload.get("author")
        if isinstance(author, Mapping):
            author = dict(author)
            if "bot" in author and "isBot" not in author:
                author["isBot"] = bool(author.get("bot"))
        else:
            author = None

        attachments = []
        for item in payload.get("attachments") or []:
            if not isinstance(item, Mapping):
                continue
            attachments.append(dict(item))

        reactions = []
        for item in payload.get("reactions") or []:
            if not isinstance(item, Mapping):
                continue
            emoji = item.get("emoji")
            if isinstance(emoji, Mapping):
                emoji_value = dict(emoji)
            else:
                emoji_value = {"name": str(emoji)} if emoji not in {None, ""} else {}
            reactions.append(
                {
                    "emoji": emoji_value,
                    "count": int(item.get("count", 0) or 0),
                }
            )

        mentions = []
        for item in payload.get("mentions") or []:
            if isinstance(item, Mapping):
                if item.get("id") not in {None, ""}:
                    mentions.append(dict(item))
            elif item not in {None, ""}:
                mentions.append({"id": str(item)})

        return {
            "id": str(message_id),
            "type": payload.get("type"),
            "timestamp": payload.get("createdAt"),
            "timestampEdited": payload.get("editedAt"),
            "isPinned": bool(payload.get("pinned", False)),
            "content": payload.get("content") or "",
            "author": author,
            "attachments": attachments,
            "reactions": reactions,
            "mentions": mentions,
            "reference": payload.get("reference"),
            "embeds": payload.get("embeds") or [],
            "stickers": payload.get("stickers") or [],
            "forwardedMessage": payload.get("forwardedMessage"),
            "interaction": payload.get("interaction"),
        }

    @staticmethod
    def _normalized_to_message(
        normalized: Mapping[str, Any],
        *,
        author_id: str | None,
    ) -> dict[str, Any]:
        reactions = []
        for item in normalized.get("reactions") or []:
            if not isinstance(item, Mapping):
                continue
            reactions.append(
                {
                    "emoji": {
                        "id": item.get("emojiId"),
                        "name": item.get("emojiName"),
                    },
                    "count": int(item.get("count", 0) or 0),
                }
            )
        mentions = [
            {"id": str(item)}
            for item in (normalized.get("mentions") or [])
            if item not in {None, ""}
        ]
        return {
            "id": str(normalized.get("id") or ""),
            "type": normalized.get("type"),
            "timestamp": normalized.get("timestamp"),
            "timestampEdited": normalized.get("timestampEdited"),
            "isPinned": bool(normalized.get("isPinned", False)),
            "content": normalized.get("content") or "",
            "author": {"id": author_id} if author_id else None,
            "attachments": [
                dict(item)
                for item in (normalized.get("attachments") or [])
                if isinstance(item, Mapping)
            ],
            "reactions": reactions,
            "mentions": mentions,
            "reference": normalized.get("reference"),
            "embeds": normalized.get("embeds") or [],
            "stickers": normalized.get("stickers") or [],
            "forwardedMessage": normalized.get("forwardedMessage"),
            "interaction": normalized.get("interaction"),
        }

    def _gateway_patch_message(
        self,
        cursor: sqlite3.Cursor,
        event: Mapping[str, Any],
    ) -> tuple[str | None, str | None, dict[str, Any]] | None:
        message_id = event.get("messageId")
        if message_id in {None, ""}:
            return None
        row = cursor.execute(
            """
            SELECT m.guild_id, m.channel_id, m.author_id, v.normalized_json
            FROM messages m
            LEFT JOIN message_versions v ON v.version_pk = m.current_version_pk
            WHERE m.message_id = ?
            """,
            (message_id,),
        ).fetchone()
        if row is None or row["normalized_json"] is None:
            return None
        normalized = json.loads(str(row["normalized_json"]))
        message = self._normalized_to_message(
            normalized,
            author_id=str(row["author_id"]) if row["author_id"] else None,
        )
        raw = event.get("raw")
        if not isinstance(raw, Mapping):
            return str(row["guild_id"]) if row["guild_id"] else None, str(row["channel_id"]), message

        if raw.get("id") not in {None, ""}:
            raw_id = _snowflake(raw["id"], "gateway.raw.id")
            if raw_id != str(message_id):
                raise GatewayEventError("message.update raw id/messageId mismatch")
        if "content" in raw:
            message["content"] = raw.get("content") or ""
        if "edited_timestamp" in raw:
            message["timestampEdited"] = raw.get("edited_timestamp")
        elif "editedAt" in raw:
            message["timestampEdited"] = raw.get("editedAt")
        if "timestamp" in raw and raw.get("timestamp") not in {None, ""}:
            message["timestamp"] = raw.get("timestamp")
        if "type" in raw:
            message["type"] = raw.get("type")
        if "pinned" in raw:
            message["isPinned"] = bool(raw.get("pinned"))
        if isinstance(raw.get("author"), Mapping):
            author = dict(raw["author"])
            if "bot" in author and "isBot" not in author:
                author["isBot"] = bool(author.get("bot"))
            message["author"] = author
        if isinstance(raw.get("attachments"), list):
            message["attachments"] = [
                dict(item) for item in raw["attachments"] if isinstance(item, Mapping)
            ]
        if isinstance(raw.get("mentions"), list):
            message["mentions"] = [
                dict(item)
                for item in raw["mentions"]
                if isinstance(item, Mapping) and item.get("id") not in {None, ""}
            ]
        if isinstance(raw.get("reactions"), list):
            message["reactions"] = [
                dict(item) for item in raw["reactions"] if isinstance(item, Mapping)
            ]
        if isinstance(raw.get("embeds"), list):
            message["embeds"] = list(raw["embeds"])
        reference = raw.get("message_reference")
        if isinstance(reference, Mapping):
            message["reference"] = {
                "messageId": reference.get("message_id"),
                "channelId": reference.get("channel_id"),
                "guildId": reference.get("guild_id"),
            }
        return (
            str(row["guild_id"]) if row["guild_id"] else None,
            str(row["channel_id"]),
            message,
        )

    @staticmethod
    def _gateway_thread_channel(
        event: Mapping[str, Any],
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        thread_id = payload.get("id") or event.get("threadId")
        parent_id = payload.get("parentId") or event.get("channelId")
        if thread_id in {None, ""} or parent_id in {None, ""}:
            raise GatewayEventError("thread event requires threadId and parent channelId")
        return {
            "id": str(thread_id),
            "type": payload.get("type"),
            "name": payload.get("name"),
            "categoryId": str(parent_id),
            "isArchived": payload.get("archived"),
            "isLocked": payload.get("locked"),
            "autoArchiveDuration": payload.get("autoArchiveDuration"),
        }

    @staticmethod
    def _gateway_emoji(event: Mapping[str, Any]) -> tuple[str, str | None, str]:
        raw = event.get("raw")
        payload = event.get("payload")
        emoji: Any = None
        if isinstance(raw, Mapping):
            emoji = raw.get("emoji")
        if emoji is None and isinstance(payload, Mapping):
            emoji = payload.get("emoji")
        if isinstance(emoji, Mapping):
            emoji_id = (
                str(emoji.get("id")) if emoji.get("id") not in {None, ""} else None
            )
            emoji_name = str(emoji.get("name") or emoji_id or "unknown")
        else:
            emoji_id = None
            emoji_name = str(emoji or "unknown")
        return emoji_id or f"name:{emoji_name}", emoji_id, emoji_name

    def _apply_gateway_tombstone(
        self,
        cursor: sqlite3.Cursor,
        *,
        message_id: str,
        guild_id: str | None,
        channel_id: str | None,
        observed_at_ms: int,
        source_event_pk: int,
    ) -> bool:
        message_id = _snowflake(message_id, "gateway.messageId")
        cursor.execute(
            """
            INSERT INTO message_tombstones(
                message_id, guild_id, channel_id, observed_at_ms, source_event_pk
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO UPDATE SET
                guild_id = COALESCE(excluded.guild_id, message_tombstones.guild_id),
                channel_id = COALESCE(
                    excluded.channel_id, message_tombstones.channel_id
                ),
                observed_at_ms = MIN(
                    excluded.observed_at_ms, message_tombstones.observed_at_ms
                ),
                source_event_pk = CASE
                    WHEN excluded.observed_at_ms < message_tombstones.observed_at_ms
                    THEN excluded.source_event_pk
                    ELSE message_tombstones.source_event_pk
                END
            """,
            (message_id, guild_id, channel_id, observed_at_ms, source_event_pk),
        )
        row = cursor.execute(
            "SELECT message_pk, deleted_at_ms FROM messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        if row is None:
            return False
        deleted_at_ms = (
            observed_at_ms
            if row["deleted_at_ms"] is None
            else min(int(row["deleted_at_ms"]), observed_at_ms)
        )
        cursor.execute(
            """
            UPDATE messages SET
                deleted_at_ms = ?,
                tombstone_event_pk = ?,
                state = 'DELETED',
                last_seen_at_ms = MAX(last_seen_at_ms, ?)
            WHERE message_pk = ?
            """,
            (deleted_at_ms, source_event_pk, observed_at_ms, int(row["message_pk"])),
        )
        return True

    def _apply_gateway_reaction(
        self,
        cursor: sqlite3.Cursor,
        *,
        event: Mapping[str, Any],
        source_event_pk: int,
    ) -> bool:
        message_id = event.get("messageId")
        if message_id in {None, ""}:
            return False
        row = cursor.execute(
            "SELECT message_pk FROM messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        if row is None:
            return False
        message_pk = int(row["message_pk"])
        event_type = str(event["eventType"])
        if event_type == "reaction.clear":
            cursor.execute("DELETE FROM reactions WHERE message_pk = ?", (message_pk,))
            return True
        emoji_key, emoji_id, emoji_name = self._gateway_emoji(event)
        if event_type == "reaction.clear_emoji":
            cursor.execute(
                "DELETE FROM reactions WHERE message_pk = ? AND emoji_key = ?",
                (message_pk, emoji_key),
            )
            return True
        current = cursor.execute(
            """
            SELECT reaction_count FROM reactions
            WHERE message_pk = ? AND emoji_key = ?
            """,
            (message_pk, emoji_key),
        ).fetchone()
        current_count = int(current[0]) if current is not None else 0
        if event_type == "reaction.add":
            new_count = current_count + 1
        elif event_type == "reaction.remove":
            new_count = max(current_count - 1, 0)
        else:
            return False
        if new_count == 0:
            cursor.execute(
                "DELETE FROM reactions WHERE message_pk = ? AND emoji_key = ?",
                (message_pk, emoji_key),
            )
        else:
            cursor.execute(
                """
                INSERT INTO reactions(
                    message_pk, emoji_key, emoji_id, emoji_name,
                    reaction_count, source_event_pk
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(message_pk, emoji_key) DO UPDATE SET
                    emoji_id = COALESCE(excluded.emoji_id, reactions.emoji_id),
                    emoji_name = excluded.emoji_name,
                    reaction_count = excluded.reaction_count,
                    source_event_pk = excluded.source_event_pk
                """,
                (
                    message_pk,
                    emoji_key,
                    emoji_id,
                    emoji_name,
                    new_count,
                    source_event_pk,
                ),
            )
        return True

    def import_gateway_events(
        self,
        events: Iterable[Mapping[str, Any]],
        *,
        source_contract: str = "ordivon.discord.gateway-event",
    ) -> dict[str, Any]:
        normalized_events = [
            self._validate_gateway_event(event)
            for event in events
        ]
        if not normalized_events:
            raise GatewayEventError("gateway event batch is empty")

        identities: list[dict[str, Any]] = []
        last_sequence_by_session: dict[str, int] = {}
        for ordinal, event in enumerate(normalized_events):
            payload_json = _json_dumps(
                {key: value for key, value in event.items() if key != "observedAtMs"}
            )
            session_digest = event.get("sessionDigest")
            gateway_sequence = event.get("gatewaySequence")
            if session_digest is not None and gateway_sequence is not None:
                previous = last_sequence_by_session.get(str(session_digest))
                if previous is not None and int(gateway_sequence) < previous:
                    raise GatewayEventError(
                        "gateway event batch sequence moved backwards within session"
                    )
                last_sequence_by_session[str(session_digest)] = int(gateway_sequence)
            identities.append(
                {
                    "ordinal": ordinal,
                    "eventId": str(event["eventId"]),
                    "payloadSha256": _sha256_text(payload_json),
                }
            )
        source_digest = _sha256_text(
            _json_dumps(
                {
                    "sourceContract": source_contract,
                    "events": identities,
                }
            )
        )

        applied_count = 0
        evidence_only_count = 0
        replay_count = 0
        refresh_required: list[dict[str, str]] = []
        mutated = False
        qualified_message_current: dict[str, tuple[str, int]] = {}

        with self.conn:
            cursor = self.conn.cursor()
            started_at_ms = min(int(event["observedAtMs"]) for event in normalized_events)
            run_id, _run_created = self._ensure_ingest_run(
                cursor,
                source_kind="GATEWAY_EVENTS",
                source_identity=source_contract,
                source_version=None,
                source_digest=source_digest,
                observed_at_ms=started_at_ms,
                coverage_manifest=None,
                filter_applied=False,
                filter_spec=None,
                content_representation="GATEWAY_NORMALIZED_JSON",
                evidence_fidelity="GATEWAY_EVENT_OBSERVATION",
            )

            for event in normalized_events:
                event_id = str(event["eventId"])
                event_type = str(event["eventType"])
                observed_at_ms = int(event["observedAtMs"])
                payload_json = _json_dumps(
                    {key: value for key, value in event.items() if key != "observedAtMs"}
                )
                payload_digest = _sha256_text(payload_json)
                dedupe_key = f"gateway-event:{event_id}"
                existing = cursor.execute(
                    """
                    SELECT raw_event_pk, payload_sha256
                    FROM raw_events
                    WHERE dedupe_key = ?
                    """,
                    (dedupe_key,),
                ).fetchone()
                if existing is not None:
                    if str(existing["payload_sha256"]) != payload_digest:
                        raise GatewayEventIdentityConflict(
                            f"gateway eventId rebound to different payload: {event_id}"
                        )
                    replay_count += 1
                    continue

                root_event_pk, _ = self._insert_raw_event(
                    cursor,
                    ingest_run_id=run_id,
                    parent_event_pk=None,
                    event_kind=event_type.upper().replace(".", "_"),
                    evidence_kind="GATEWAY_EVENT_ENVELOPE",
                    guild_id=event.get("guildId"),
                    channel_id=event.get("channelId"),
                    message_id=event.get("messageId"),
                    observed_at_ms=observed_at_ms,
                    payload_json=payload_json,
                    dedupe_key=dedupe_key,
                )
                mutated = True
                applied = False

                if event_type == "message.create":
                    payload = event.get("payload")
                    if not isinstance(payload, Mapping):
                        raise GatewayEventError("message.create requires object payload")
                    message = self._gateway_message_payload(event, payload)
                    guild_id = self._upsert_guild(
                        cursor,
                        {"id": event["guildId"]} if event.get("guildId") else None,
                        observed_at_ms,
                    )
                    channel_id, _ = self._upsert_channel(
                        cursor,
                        {
                            "id": event.get("channelId") or payload.get("channelId"),
                            "type": None,
                        },
                        guild_id,
                        observed_at_ms,
                    )
                    message_id = str(message["id"])
                    session_digest = event.get("sessionDigest")
                    gateway_sequence = event.get("gatewaySequence")
                    previous_order = qualified_message_current.get(message_id)
                    prefer_current = (
                        previous_order is not None
                        and session_digest is not None
                        and gateway_sequence is not None
                        and previous_order[0] == str(session_digest)
                        and int(gateway_sequence) >= previous_order[1]
                    )
                    _created, _versioned, became_current = self._upsert_message(
                        cursor,
                        ingest_run_id=run_id,
                        root_event_pk=root_event_pk,
                        guild_id=guild_id,
                        channel_id=channel_id,
                        message=message,
                        observed_at_ms=observed_at_ms,
                        message_event_kind="GATEWAY_MESSAGE_OBSERVATION",
                        message_evidence_kind="GATEWAY_MESSAGE_SERIALIZED",
                        message_dedupe_prefix="gateway-message",
                        prefer_current_by_validated_order=prefer_current,
                    )
                    if (
                        became_current
                        and session_digest is not None
                        and gateway_sequence is not None
                    ):
                        qualified_message_current[message_id] = (
                            str(session_digest),
                            int(gateway_sequence),
                        )
                    applied = True

                elif event_type == "message.update":
                    patched = self._gateway_patch_message(cursor, event)
                    if patched is None:
                        refresh_required.append(
                            {
                                "eventId": event_id,
                                "reason": "message.update target is not indexed",
                            }
                        )
                    else:
                        guild_id, channel_id, message = patched
                        message_id = str(message["id"])
                        session_digest = event.get("sessionDigest")
                        gateway_sequence = event.get("gatewaySequence")
                        previous_order = qualified_message_current.get(message_id)
                        prefer_current = (
                            previous_order is not None
                            and session_digest is not None
                            and gateway_sequence is not None
                            and previous_order[0] == str(session_digest)
                            and int(gateway_sequence) >= previous_order[1]
                        )
                        _created, _versioned, became_current = self._upsert_message(
                            cursor,
                            ingest_run_id=run_id,
                            root_event_pk=root_event_pk,
                            guild_id=guild_id,
                            channel_id=channel_id,
                            message=message,
                            observed_at_ms=observed_at_ms,
                            message_event_kind="GATEWAY_MESSAGE_OBSERVATION",
                            message_evidence_kind="GATEWAY_MESSAGE_PARTIAL_MERGE",
                            message_dedupe_prefix="gateway-message",
                            prefer_current_by_validated_order=prefer_current,
                        )
                        if (
                            became_current
                            and session_digest is not None
                            and gateway_sequence is not None
                        ):
                            qualified_message_current[message_id] = (
                                str(session_digest),
                                int(gateway_sequence),
                            )
                        applied = True

                elif event_type == "message.delete":
                    message_id = event.get("messageId")
                    if message_id in {None, ""}:
                        raise GatewayEventError("message.delete requires messageId")
                    self._apply_gateway_tombstone(
                        cursor,
                        message_id=str(message_id),
                        guild_id=event.get("guildId"),
                        channel_id=event.get("channelId"),
                        observed_at_ms=observed_at_ms,
                        source_event_pk=root_event_pk,
                    )
                    applied = True

                elif event_type == "message.bulk_delete":
                    payload = event.get("payload")
                    if not isinstance(payload, Mapping):
                        raise GatewayEventError(
                            "message.bulk_delete requires object payload"
                        )
                    message_ids = payload.get("messageIds")
                    if not isinstance(message_ids, list):
                        raise GatewayEventError(
                            "message.bulk_delete payload requires messageIds"
                        )
                    for message_id in message_ids:
                        self._apply_gateway_tombstone(
                            cursor,
                            message_id=_snowflake(
                                message_id,
                                "gateway.bulk_delete.messageId",
                            ),
                            guild_id=event.get("guildId"),
                            channel_id=event.get("channelId"),
                            observed_at_ms=observed_at_ms,
                            source_event_pk=root_event_pk,
                        )
                    applied = True

                elif event_type.startswith("reaction."):
                    if self._apply_gateway_reaction(
                        cursor,
                        event=event,
                        source_event_pk=root_event_pk,
                    ):
                        applied = True
                    else:
                        refresh_required.append(
                            {
                                "eventId": event_id,
                                "reason": "reaction target is not indexed",
                            }
                        )

                elif event_type in {
                    "thread.create",
                    "thread.update",
                    "thread.join",
                    "thread.remove",
                }:
                    payload = event.get("payload")
                    if event_type == "thread.update" and isinstance(payload, Mapping):
                        payload = payload.get("after")
                    if not isinstance(payload, Mapping):
                        refresh_required.append(
                            {
                                "eventId": event_id,
                                "reason": "thread event lacks current thread payload",
                            }
                        )
                    else:
                        guild_id = self._upsert_guild(
                            cursor,
                            {"id": event["guildId"]} if event.get("guildId") else None,
                            observed_at_ms,
                        )
                        channel = self._gateway_thread_channel(event, payload)
                        self._upsert_channel(
                            cursor,
                            channel,
                            guild_id,
                            observed_at_ms,
                        )
                        applied = True

                elif event_type == "thread.delete":
                    refresh_required.append(
                        {
                            "eventId": event_id,
                            "reason": "thread deletion retained as evidence; "
                            "thread deleted-state projection is not modeled",
                        }
                    )

                if applied:
                    applied_count += 1
                else:
                    evidence_only_count += 1

            high, _ = self._state()
            if mutated:
                high = self._bump_high_sequence(cursor)
            cursor.execute(
                """
                UPDATE ingest_runs SET finished_at_ms = ?, status = 'COMPLETE'
                WHERE ingest_run_id = ?
                """,
                (_now_ms(), run_id),
            )

        return {
            "schemaVersion": 1,
            "kind": "ordivon.discord-gateway-index-import.r1",
            "sourceContract": source_contract,
            "eventCount": len(normalized_events),
            "appliedCount": applied_count,
            "evidenceOnlyCount": evidence_only_count,
            "replayCount": replay_count,
            "refreshRequired": refresh_required,
            "archiveHighSequence": high,
            "idempotentReplay": replay_count == len(normalized_events),
            "truthBoundary": TRUTH_BOUNDARY,
        }


    def observe_gateway_checkpoint(
        self,
        checkpoint: Mapping[str, Any],
        *,
        source_identity: str = "agent4-gateway",
        observed_at_ms: int | None = None,
    ) -> dict[str, Any]:
        if checkpoint.get("kind") != "ordivon.discord.gateway-checkpoint":
            raise GatewayEventError(
                "gateway checkpoint kind must be ordivon.discord.gateway-checkpoint"
            )
        source_identity = str(source_identity).strip()
        if not source_identity:
            raise GatewayEventError("gateway checkpoint source_identity is required")

        def non_negative_int(*names: str, default: int | None = None) -> int | None:
            value: Any = None
            for name in names:
                if name in checkpoint:
                    value = checkpoint.get(name)
                    break
            if value is None:
                return default
            if isinstance(value, bool):
                raise GatewayEventError(f"{names[0]} must be a non-negative integer")
            try:
                value = int(value)
            except (TypeError, ValueError) as exc:
                raise GatewayEventError(
                    f"{names[0]} must be a non-negative integer"
                ) from exc
            if value < 0:
                raise GatewayEventError(f"{names[0]} must be non-negative")
            return value

        dropped = non_negative_int(
            "dropped_event_count",
            "droppedEventCount",
            default=0,
        )
        assert dropped is not None
        sequence = non_negative_int(
            "last_gateway_sequence",
            "lastGatewaySequence",
            default=None,
        )
        session_digest = checkpoint.get(
            "last_session_digest",
            checkpoint.get("lastSessionDigest"),
        )
        if session_digest not in {None, ""}:
            session_digest = str(session_digest)
            digest_hex = session_digest.removeprefix("sha256:")
            if not session_digest.startswith("sha256:") or len(digest_hex) != 64:
                raise GatewayEventError(
                    "last_session_digest must use sha256:<64 hex>"
                )
            if any(char not in "0123456789abcdefABCDEF" for char in digest_hex):
                raise GatewayEventError(
                    "last_session_digest must use sha256:<64 hex>"
                )
            session_digest = session_digest.lower()
        else:
            session_digest = None

        if observed_at_ms is None:
            observed_at_ms = (
                _parse_timestamp_ms(
                    checkpoint.get("closed_at", checkpoint.get("closedAt"))
                )
                or _parse_timestamp_ms(
                    checkpoint.get("last_event_at", checkpoint.get("lastEventAt"))
                )
                or _parse_timestamp_ms(
                    checkpoint.get("opened_at", checkpoint.get("openedAt"))
                )
                or _now_ms()
            )
        if isinstance(observed_at_ms, bool) or int(observed_at_ms) < 0:
            raise GatewayEventError("observed_at_ms must be non-negative")
        observed_at_ms = int(observed_at_ms)

        last_event_at_ms = _parse_timestamp_ms(
            checkpoint.get("last_event_at", checkpoint.get("lastEventAt"))
        )
        ready = bool(checkpoint.get("ready", False))
        checkpoint_json = _json_dumps(dict(checkpoint))
        source_digest = _sha256_text(
            _json_dumps(
                {
                    "sourceIdentity": source_identity,
                    "checkpoint": dict(checkpoint),
                }
            )
        )
        standing = "GAP_DETECTED" if dropped > 0 else "OBSERVED_NO_GAP"

        with self.conn:
            cursor = self.conn.cursor()
            run_id, _ = self._ensure_ingest_run(
                cursor,
                source_kind="GATEWAY_CHECKPOINT",
                source_identity=source_identity,
                source_version=None,
                source_digest=source_digest,
                observed_at_ms=observed_at_ms,
                coverage_manifest=None,
                filter_applied=False,
                filter_spec=None,
                content_representation="GATEWAY_CHECKPOINT_JSON",
                evidence_fidelity="GATEWAY_CHECKPOINT_OBSERVATION",
            )
            source_event_pk, created = self._insert_raw_event(
                cursor,
                ingest_run_id=run_id,
                parent_event_pk=None,
                event_kind="GATEWAY_CHECKPOINT",
                evidence_kind="GATEWAY_CHECKPOINT_OBSERVATION",
                guild_id=None,
                channel_id=None,
                message_id=None,
                observed_at_ms=observed_at_ms,
                payload_json=checkpoint_json,
                dedupe_key=f"gateway-checkpoint:{source_identity}:{source_digest}",
            )
            if created:
                cursor.execute(
                    """
                    INSERT INTO gateway_stream_state(
                        source_identity, observed_at_ms, dropped_event_count,
                        last_gateway_sequence, session_digest, last_event_id,
                        last_event_type, last_event_at_ms, ready, gap_standing,
                        checkpoint_json, source_event_pk
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_identity) DO UPDATE SET
                        observed_at_ms = excluded.observed_at_ms,
                        dropped_event_count = excluded.dropped_event_count,
                        last_gateway_sequence = excluded.last_gateway_sequence,
                        session_digest = excluded.session_digest,
                        last_event_id = excluded.last_event_id,
                        last_event_type = excluded.last_event_type,
                        last_event_at_ms = excluded.last_event_at_ms,
                        ready = excluded.ready,
                        gap_standing = excluded.gap_standing,
                        checkpoint_json = excluded.checkpoint_json,
                        source_event_pk = excluded.source_event_pk
                    WHERE excluded.observed_at_ms >= gateway_stream_state.observed_at_ms
                    """,
                    (
                        source_identity,
                        observed_at_ms,
                        dropped,
                        sequence,
                        session_digest,
                        checkpoint.get(
                            "last_event_id",
                            checkpoint.get("lastEventId"),
                        ),
                        checkpoint.get(
                            "last_event_type",
                            checkpoint.get("lastEventType"),
                        ),
                        last_event_at_ms,
                        int(ready),
                        standing,
                        checkpoint_json,
                        source_event_pk,
                    ),
                )
            high, _ = self._state()
            cursor.execute(
                """
                UPDATE ingest_runs SET finished_at_ms = ?, status = 'COMPLETE'
                WHERE ingest_run_id = ?
                """,
                (_now_ms(), run_id),
            )

        result = self.gateway_freshness(source_identity=source_identity)
        result["archiveHighSequence"] = high
        result["idempotentReplay"] = not created
        return result

    def gateway_freshness(
        self,
        *,
        source_identity: str | None = None,
    ) -> dict[str, Any]:
        if source_identity is None:
            row = self.conn.execute(
                """
                SELECT * FROM gateway_stream_state
                ORDER BY observed_at_ms DESC, source_identity
                LIMIT 1
                """
            ).fetchone()
        else:
            source_identity = str(source_identity).strip()
            row = self.conn.execute(
                """
                SELECT * FROM gateway_stream_state
                WHERE source_identity = ?
                """,
                (source_identity,),
            ).fetchone()
        if row is None:
            return {
                "schemaVersion": 1,
                "kind": "ordivon.discord-gateway-freshness.r1",
                "sourceIdentity": source_identity,
                "standing": "UNKNOWN",
                "gapDetected": None,
                "droppedEventCount": None,
                "lastGatewaySequence": None,
                "sessionDigest": None,
                "lastEventId": None,
                "lastEventType": None,
                "lastEventAtMs": None,
                "ready": None,
                "observedAtMs": None,
                "truthBoundary": (
                    "local Gateway queue/checkpoint freshness signal only; "
                    "not a completeness claim"
                ),
            }
        return {
            "schemaVersion": 1,
            "kind": "ordivon.discord-gateway-freshness.r1",
            "sourceIdentity": str(row["source_identity"]),
            "standing": str(row["gap_standing"]),
            "gapDetected": str(row["gap_standing"]) == "GAP_DETECTED",
            "droppedEventCount": int(row["dropped_event_count"]),
            "lastGatewaySequence": (
                int(row["last_gateway_sequence"])
                if row["last_gateway_sequence"] is not None
                else None
            ),
            "sessionDigest": row["session_digest"],
            "lastEventId": row["last_event_id"],
            "lastEventType": row["last_event_type"],
            "lastEventAtMs": (
                int(row["last_event_at_ms"])
                if row["last_event_at_ms"] is not None
                else None
            ),
            "ready": bool(row["ready"]),
            "observedAtMs": int(row["observed_at_ms"]),
            "truthBoundary": (
                "local Gateway queue/checkpoint freshness signal only; "
                "not a completeness claim"
            ),
        }

    def _upsert_checkpoint(
        self,
        cursor: sqlite3.Cursor,
        checkpoint: dict[str, Any],
        ingest_run_id: str,
        observed_at_ms: int,
    ) -> None:
        scope_type = str(checkpoint["scopeType"])
        scope_id = str(checkpoint["scopeId"])
        stream_kind = str(checkpoint["streamKind"])
        oldest = checkpoint.get("oldestSeenMessageId")
        newest = checkpoint.get("newestSeenMessageId")
        oldest_text = _snowflake(oldest, "checkpoint.oldest") if oldest is not None else None
        newest_text = _snowflake(newest, "checkpoint.newest") if newest is not None else None
        cursor.execute(
            """
            INSERT INTO checkpoints(
                scope_type, scope_id, stream_kind,
                oldest_seen_message_id, oldest_seen_order_key,
                newest_seen_message_id, newest_seen_order_key,
                next_cursor_json, reached_boundary, last_success_at_ms, ingest_run_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope_type, scope_id, stream_kind) DO UPDATE SET
                oldest_seen_message_id = excluded.oldest_seen_message_id,
                oldest_seen_order_key = excluded.oldest_seen_order_key,
                newest_seen_message_id = excluded.newest_seen_message_id,
                newest_seen_order_key = excluded.newest_seen_order_key,
                next_cursor_json = excluded.next_cursor_json,
                reached_boundary = excluded.reached_boundary,
                last_success_at_ms = excluded.last_success_at_ms,
                ingest_run_id = excluded.ingest_run_id
            """,
            (
                scope_type,
                scope_id,
                stream_kind,
                oldest_text,
                _snowflake_order_key(oldest_text) if oldest_text else None,
                newest_text,
                _snowflake_order_key(newest_text) if newest_text else None,
                _json_dumps(checkpoint.get("nextCursor"))
                if checkpoint.get("nextCursor") is not None
                else None,
                int(bool(checkpoint.get("reachedBoundary", False))),
                observed_at_ms,
                ingest_run_id,
            ),
        )

    def observe_delete(
        self,
        *,
        message_id: str,
        observed_at_ms: int,
        source_payload: dict[str, Any],
        checkpoint: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        message_id = _snowflake(message_id, "message_id")
        payload_json = _json_dumps(source_payload)
        source_digest = _sha256_text(
            _json_dumps(
                {
                    "kind": "MESSAGE_DELETE",
                    "messageId": message_id,
                    "observedAtMs": observed_at_ms,
                    "payload": source_payload,
                }
            )
        )
        with self.conn:
            cursor = self.conn.cursor()
            run_id, _ = self._ensure_ingest_run(
                cursor,
                source_kind="INCREMENTAL_EVENT",
                source_identity="discord-read-transport",
                source_version=None,
                source_digest=source_digest,
                observed_at_ms=observed_at_ms,
                coverage_manifest=None,
                filter_applied=False,
                filter_spec=None,
                content_representation="DISCORD_MARKDOWN",
                evidence_fidelity="EVENT_OBSERVATION",
            )
            row = cursor.execute(
                "SELECT message_pk, channel_id, guild_id FROM messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            raw_event_pk, _ = self._insert_raw_event(
                cursor,
                ingest_run_id=run_id,
                parent_event_pk=None,
                event_kind="MESSAGE_DELETE",
                evidence_kind="GATEWAY_EVENT",
                guild_id=str(row["guild_id"]) if row and row["guild_id"] else None,
                channel_id=str(row["channel_id"]) if row else None,
                message_id=message_id,
                observed_at_ms=observed_at_ms,
                payload_json=payload_json,
                dedupe_key=f"delete:{message_id}:{observed_at_ms}:{_sha256_text(payload_json)}",
            )
            resolved = row is not None
            self._apply_gateway_tombstone(
                cursor,
                message_id=message_id,
                guild_id=str(row["guild_id"]) if row and row["guild_id"] else None,
                channel_id=str(row["channel_id"]) if row else None,
                observed_at_ms=observed_at_ms,
                source_event_pk=raw_event_pk,
            )
            if checkpoint is not None:
                self._upsert_checkpoint(cursor, checkpoint, run_id, observed_at_ms)
            high = self._bump_high_sequence(cursor)
            cursor.execute(
                "UPDATE ingest_runs SET finished_at_ms = ?, status = 'COMPLETE' "
                "WHERE ingest_run_id = ?",
                (_now_ms(), run_id),
            )
        return {
            "schemaVersion": 1,
            "kind": "ordivon.discord-archive-delete-observation",
            "messageId": message_id,
            "resolvedTombstone": resolved,
            "archiveHighSequence": high,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def archive_attachment_bytes(
        self,
        *,
        message_id: str,
        attachment_id: str,
        data: bytes,
        blob_root: str | Path,
        detected_mime: str | None = None,
    ) -> dict[str, Any]:
        message_id = _snowflake(message_id, "message_id")
        attachment_id = _snowflake(attachment_id, "attachment_id")
        row = self.conn.execute(
            """
            SELECT a.attachment_pk, a.expected_size, m.channel_id
            FROM attachments a
            JOIN messages m ON m.message_pk = a.message_pk
            WHERE m.message_id = ? AND a.attachment_id = ?
            """,
            (message_id, attachment_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown attachment {attachment_id} on message {message_id}")
        if row["expected_size"] is not None and int(row["expected_size"]) != len(data):
            with self.conn:
                self.conn.execute(
                    "UPDATE attachments SET content_standing = 'FAILED', last_error = ? "
                    "WHERE attachment_pk = ?",
                    ("SIZE_MISMATCH", int(row["attachment_pk"])),
                )
            return {
                "contentStanding": "FAILED",
                "reason": "SIZE_MISMATCH",
                "truthBoundary": TRUTH_BOUNDARY,
            }

        digest = _sha256_bytes(data)
        relpath = Path("sha256") / digest[:2] / digest[2:4] / digest
        root = Path(blob_root)
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if _sha256_bytes(target.read_bytes()) != digest:
                raise RuntimeError("content-addressed blob path contains mismatched bytes")
        else:
            fd, temp_name = tempfile.mkstemp(prefix=".part-", dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, target)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)

        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute(
                """
                INSERT INTO blobs(sha256, byte_size, detected_mime, storage_relpath, verified_at_ms)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(sha256) DO UPDATE SET
                    detected_mime = COALESCE(excluded.detected_mime, blobs.detected_mime),
                    verified_at_ms = MAX(blobs.verified_at_ms, excluded.verified_at_ms)
                """,
                (digest, len(data), detected_mime, str(relpath), _now_ms()),
            )
            cursor.execute(
                """
                UPDATE attachments SET
                    blob_sha256 = ?, content_standing = 'ARCHIVED', last_error = NULL
                WHERE attachment_pk = ?
                """,
                (digest, int(row["attachment_pk"])),
            )
            channel_id = str(row["channel_id"])
            archived_count = int(
                cursor.execute(
                    """
                    SELECT count(*)
                    FROM attachments a
                    JOIN messages m ON m.message_pk = a.message_pk
                    WHERE m.channel_id = ?
                      AND a.is_current = 1
                      AND a.content_standing = 'ARCHIVED'
                    """,
                    (channel_id,),
                ).fetchone()[0]
            )
            cursor.execute(
                """
                UPDATE coverage SET attachment_stored = MIN(attachment_expected, ?)
                WHERE scope_id = ? AND scope_type IN ('channel', 'thread')
                """,
                (archived_count, channel_id),
            )
            high = self._bump_high_sequence(cursor)
            cursor.execute(
                """
                UPDATE coverage
                SET archive_high_sequence = ?, index_high_sequence = ?
                WHERE scope_id = ? AND scope_type IN ('channel', 'thread')
                """,
                (high, high, channel_id),
            )
        return {
            "contentStanding": "ARCHIVED",
            "sha256": digest,
            "localBlobRef": str(relpath),
            "archiveHighSequence": high,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def message(self, message_id: str, version_scope: str = "CURRENT") -> dict[str, Any] | None:
        message_id = _snowflake(message_id, "message_id")
        if version_scope not in {"CURRENT", "ALL_OBSERVED"}:
            raise ValueError("version_scope must be CURRENT or ALL_OBSERVED")
        row = self.conn.execute(
            """
            SELECT m.*, v.version_ref, v.content, v.observed_at_ms AS version_observed_at_ms,
                   v.edited_at_ms, v.is_pinned, v.normalized_json
            FROM messages m
            LEFT JOIN message_versions v ON v.version_pk = m.current_version_pk
            WHERE m.message_id = ?
            """,
            (message_id,),
        ).fetchone()
        if row is None:
            return None
        result = self._message_row(row)
        if version_scope == "ALL_OBSERVED":
            versions = self.conn.execute(
                """
                SELECT version_ref, observed_at_ms, edited_at_ms, is_pinned, content, state_hash
                FROM message_versions
                WHERE message_pk = ?
                ORDER BY observed_at_ms, version_pk
                """,
                (int(row["message_pk"]),),
            ).fetchall()
            result["versions"] = [dict(version) for version in versions]
        return result

    def _message_row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "messageId": str(row["message_id"]),
            "guildId": str(row["guild_id"]) if row["guild_id"] is not None else None,
            "channelId": str(row["channel_id"]),
            "authorId": str(row["author_id"]) if row["author_id"] is not None else None,
            "createdAtMs": int(row["created_at_ms"]),
            "messageType": (
                int(row["message_type"]) if row["message_type"] is not None else None
            ),
            "isDm": row["guild_id"] is None,
            "state": str(row["state"]),
            "deletedAtMs": int(row["deleted_at_ms"]) if row["deleted_at_ms"] else None,
            "versionRef": str(row["version_ref"]) if row["version_ref"] else None,
            "content": str(row["content"]) if row["content"] is not None else "",
            "observedAtMs": (
                int(row["version_observed_at_ms"])
                if "version_observed_at_ms" in row.keys()
                and row["version_observed_at_ms"] is not None
                else None
            ),
        }

    def _coverage_for_scope(self, scope_type: str, scope_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM coverage WHERE scope_type = ? AND scope_id = ?",
            (scope_type, scope_id),
        ).fetchone()
        if row is None:
            return None
        gaps = self.conn.execute(
            """
            SELECT gap_kind, lower_message_id, upper_message_id,
                   affected_predicate, bounded, reason
            FROM coverage_gaps
            WHERE scope_type = ? AND scope_id = ? AND resolved_at_ms IS NULL
            ORDER BY gap_pk
            """,
            (scope_type, scope_id),
        ).fetchall()
        proof = None
        if row["current_proof_digest"] is not None:
            proof = self.conn.execute(
                """
                SELECT proof_digest, coverage_manifest_digest
                FROM coverage_proofs
                WHERE proof_digest = ?
                """,
                (str(row["current_proof_digest"]),),
            ).fetchone()
        return {
            "scopeType": scope_type,
            "scopeId": scope_id,
            "standing": str(row["standing"]),
            "scopeDiscoveryComplete": bool(row["scope_discovery_complete"]),
            "observedMessageCount": int(row["observed_message_count"]),
            "oldestObservedMessageId": row["oldest_observed_message_id"],
            "newestObservedMessageId": row["newest_observed_message_id"],
            "attachmentExpected": int(row["attachment_expected"]),
            "attachmentStored": int(row["attachment_stored"]),
            "contentRepresentation": str(row["content_representation"]),
            "messageFidelityStanding": str(row["message_fidelity_standing"]),
            "rawEvidenceKind": str(row["raw_evidence_kind"]),
            "versionObservationStanding": str(row["version_observation_standing"]),
            "archiveHighSequence": int(row["archive_high_sequence"]),
            "indexHighSequence": int(row["index_high_sequence"]),
            "coverageProofDigest": (
                str(proof["proof_digest"]) if proof is not None else None
            ),
            "coverageManifestDigest": (
                str(proof["coverage_manifest_digest"]) if proof is not None else None
            ),
            "knownGaps": [
                {
                    "kind": str(gap["gap_kind"]),
                    "lowerMessageId": gap["lower_message_id"],
                    "upperMessageId": gap["upper_message_id"],
                    "affectedPredicate": gap["affected_predicate"],
                    "bounded": bool(gap["bounded"]),
                    "reason": gap["reason"],
                }
                for gap in gaps
            ],
            "_proof": {
                "lowerTerminalProven": bool(row["lower_terminal_proven"]),
                "upperFenceProven": bool(row["upper_fence_proven"]),
                "paginationTerminalProven": bool(row["pagination_terminal_proven"]),
                "filterApplied": bool(row["filter_applied"]),
            },
        }

    def coverage(
        self,
        *,
        channel_id: str | None = None,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        if channel_id is not None and thread_id is not None:
            raise ValueError("provide channel_id or thread_id, not both")
        if thread_id is not None:
            scope_type = "thread"
            scope_id = _snowflake(thread_id, "thread_id")
        elif channel_id is not None:
            scope_type = "channel"
            scope_id = _snowflake(channel_id, "channel_id")
        else:
            raise ValueError("channel_id or thread_id is required")
        item = self._coverage_for_scope(scope_type, scope_id)
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-coverage",
            "coverage": item
            or {
                "scopeType": scope_type,
                "scopeId": scope_id,
                "standing": "UNKNOWN",
                "knownGaps": [],
            },
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def _supports_negative(
        self,
        coverage: dict[str, Any] | None,
        *,
        index_current: bool,
        coverage_current: bool,
        version_scope: str,
    ) -> bool:
        if coverage is None or not index_current or not coverage_current:
            return False
        proof = coverage.get("_proof") or {}
        if coverage.get("standing") not in COMPLETE_STANDINGS:
            return False
        if not coverage.get("scopeDiscoveryComplete"):
            return False
        if not all(
            proof.get(key)
            for key in (
                "lowerTerminalProven",
                "upperFenceProven",
                "paginationTerminalProven",
            )
        ):
            return False
        if proof.get("filterApplied"):
            return False
        if coverage.get("messageFidelityStanding") not in {"COMPLETE", "TEXT_COMPLETE"}:
            return False
        if coverage.get("contentRepresentation") != "DISCORD_MARKDOWN":
            return False
        if coverage.get("knownGaps"):
            return False
        if version_scope == "ALL_OBSERVED":
            return coverage.get("versionObservationStanding") in {
                "OBSERVED_ONLY",
                "OBSERVED_COMPLETE_FOR_CUT",
            }
        return True

    def search(
        self,
        query: str | None = None,
        *,
        guild_id: str | None = None,
        channel_id: str | None = None,
        thread_id: str | None = None,
        parent_channel_id: str | None = None,
        author_id: str | None = None,
        message_type: int | str | None = None,
        has_attachments: bool | None = None,
        mentioned_user_id: str | None = None,
        replies_to_message_id: str | None = None,
        is_dm: bool | None = None,
        since_ms: int | None = None,
        until_ms: int | None = None,
        state: str = "PRESENT",
        version_scope: str = "CURRENT",
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        if version_scope not in {"CURRENT", "ALL_OBSERVED"}:
            raise ValueError("version_scope must be CURRENT or ALL_OBSERVED")
        if state not in {"PRESENT", "DELETED", "ANY"}:
            raise ValueError("state must be PRESENT, DELETED, or ANY")
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        if channel_id is not None and thread_id is not None:
            raise ValueError("provide channel_id or thread_id, not both")
        scope_id = None
        scope_type = None
        if thread_id is not None:
            scope_id = _snowflake(thread_id, "thread_id")
            scope_type = "thread"
        elif channel_id is not None:
            scope_id = _snowflake(channel_id, "channel_id")
            scope_type = "channel"
        if guild_id is not None:
            guild_id = _snowflake(guild_id, "guild_id")
        if parent_channel_id is not None:
            parent_channel_id = _snowflake(parent_channel_id, "parent_channel_id")
        if author_id is not None:
            author_id = _snowflake(author_id, "author_id")
        if mentioned_user_id is not None:
            mentioned_user_id = _snowflake(mentioned_user_id, "mentioned_user_id")
        if replies_to_message_id is not None:
            replies_to_message_id = _snowflake(
                replies_to_message_id,
                "replies_to_message_id",
            )
        message_type_code = _message_type_code(message_type)
        if message_type is not None and message_type_code is None:
            raise ValueError(f"unknown message_type: {message_type!r}")
        if has_attachments is not None and not isinstance(has_attachments, bool):
            raise ValueError("has_attachments must be bool or None")
        if is_dm is not None and not isinstance(is_dm, bool):
            raise ValueError("is_dm must be bool or None")
        if guild_id is not None and is_dm is True:
            raise ValueError("guild_id cannot be combined with is_dm=True")

        archive_high, index_high = self._state()
        query_fingerprint = _sha256_text(
            _json_dumps(
                {
                    "query": query,
                    "guildId": guild_id,
                    "scopeType": scope_type,
                    "scopeId": scope_id,
                    "parentChannelId": parent_channel_id,
                    "authorId": author_id,
                    "messageType": message_type_code,
                    "hasAttachments": has_attachments,
                    "mentionedUserId": mentioned_user_id,
                    "repliesToMessageId": replies_to_message_id,
                    "isDm": is_dm,
                    "sinceMs": since_ms,
                    "untilMs": until_ms,
                    "state": state,
                    "versionScope": version_scope,
                    "limit": limit,
                }
            )
        )
        offset = 0
        if cursor is not None:
            cursor_payload = _decode_cursor(cursor)
            if cursor_payload.get("queryFingerprint") != query_fingerprint:
                raise ValueError("INVALID_CURSOR: query fingerprint mismatch")
            if (
                cursor_payload.get("archiveHighSequence") != archive_high
                or cursor_payload.get("indexHighSequence") != index_high
            ):
                raise ValueError("CURSOR_STALE")
            try:
                offset = int(cursor_payload["offset"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("INVALID_CURSOR: missing offset") from exc
            if offset < 0:
                raise ValueError("INVALID_CURSOR: negative offset")

        where = []
        params: list[Any] = []
        if version_scope == "CURRENT":
            where.append("m.current_version_pk = v.version_pk")
        if guild_id is not None:
            where.append("m.guild_id = ?")
            params.append(guild_id)
        if scope_id is not None:
            where.append("m.channel_id = ?")
            params.append(scope_id)
        if parent_channel_id is not None:
            where.append(
                "EXISTS ("
                "SELECT 1 FROM channels c "
                "WHERE c.channel_id = m.channel_id "
                "AND c.parent_container_id = ?"
                ")"
            )
            params.append(parent_channel_id)
        if author_id is not None:
            where.append("m.author_id = ?")
            params.append(author_id)
        if message_type_code is not None:
            where.append("m.message_type = ?")
            params.append(message_type_code)
        if has_attachments is not None:
            attachment_predicate = "EXISTS" if has_attachments else "NOT EXISTS"
            where.append(
                f"{attachment_predicate} ("
                "SELECT 1 FROM attachments a "
                "WHERE a.message_pk = m.message_pk AND a.is_current = 1"
                ")"
            )
        if mentioned_user_id is not None:
            where.append(
                "EXISTS ("
                "SELECT 1 FROM mentions mn "
                "WHERE mn.message_pk = m.message_pk "
                "AND mn.mention_type = 'USER' AND mn.target_id = ?"
                ")"
            )
            params.append(mentioned_user_id)
        if replies_to_message_id is not None:
            where.append(
                "EXISTS ("
                "SELECT 1 FROM reply_edges re "
                "WHERE re.source_message_pk = m.message_pk "
                "AND re.target_message_id = ?"
                ")"
            )
            params.append(replies_to_message_id)
        if is_dm is True:
            where.append("m.guild_id IS NULL")
        elif is_dm is False:
            where.append("m.guild_id IS NOT NULL")
        if since_ms is not None:
            where.append("m.created_at_ms >= ?")
            params.append(since_ms)
        if until_ms is not None:
            where.append("m.created_at_ms < ?")
            params.append(until_ms)
        if state != "ANY":
            where.append("m.state = ?")
            params.append(state)

        rank_expr = "0.0 AS score"
        from_sql = "message_versions v JOIN messages m ON m.message_pk = v.message_pk"
        if query:
            from_sql = (
                "message_versions_fts f "
                "JOIN message_versions v ON v.version_pk = f.rowid "
                "JOIN messages m ON m.message_pk = v.message_pk"
            )
            where.insert(0, "message_versions_fts MATCH ?")
            params.insert(0, query)
            rank_expr = "bm25(message_versions_fts) AS score"
        where_sql = " AND ".join(where) if where else "1=1"
        order_sql = "score, m.created_at_ms, m.message_order_key" if query else (
            "m.created_at_ms, m.message_order_key"
        )
        try:
            rows = self.conn.execute(
                f"""
                SELECT m.*, v.version_ref, v.content,
                       v.observed_at_ms AS version_observed_at_ms,
                       v.edited_at_ms, v.is_pinned, {rank_expr}
                FROM {from_sql}
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                (*params, limit + 1, offset),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            raise ValueError(f"invalid lexical query: {exc}") from exc

        after_archive_high, after_index_high = self._state()
        if (after_archive_high, after_index_high) != (archive_high, index_high):
            raise ValueError("CURSOR_STALE")
        integrity = self.fts_integrity()
        index_current = integrity and archive_high == index_high
        coverage = (
            self._coverage_for_scope(scope_type, scope_id)
            if scope_type is not None and scope_id is not None
            else None
        )
        coverage_current = (
            coverage is not None
            and int(coverage.get("archiveHighSequence", -1)) == archive_high
            and int(coverage.get("indexHighSequence", -1)) == index_high
        )
        supports_absence = self._supports_negative(
            coverage,
            index_current=index_current,
            coverage_current=coverage_current,
            version_scope=version_scope,
        )
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = (
            _encode_cursor(
                {
                    "queryFingerprint": query_fingerprint,
                    "archiveHighSequence": archive_high,
                    "indexHighSequence": index_high,
                    "offset": offset + limit,
                }
            )
            if has_more
            else None
        )

        if rows:
            absence = {"classification": "NOT_APPLICABLE"}
        elif not index_current and query:
            absence = {"classification": "UNKNOWN_DUE_TO_INDEX"}
        elif supports_absence:
            absence = {
                "classification": (
                    "NO_MATCH_IN_CURRENT_COMPLETE_SCOPE"
                    if version_scope == "CURRENT"
                    else "NO_MATCH_IN_ALL_OBSERVED_COMPLETE_SCOPE"
                )
            }
        else:
            absence = {"classification": "NO_MATCH_IN_INCOMPLETE_OR_UNKNOWN_SCOPE"}

        messages = []
        for row in rows:
            item = self._message_row(row)
            item["matchedVersionRef"] = str(row["version_ref"])
            item["score"] = float(row["score"])
            messages.append(item)

        public_coverage = None
        if coverage is not None:
            public_coverage = {key: value for key, value in coverage.items() if key != "_proof"}
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-search",
            "query": query,
            "filters": {
                "guildId": guild_id,
                "channelId": channel_id,
                "threadId": thread_id,
                "parentChannelId": parent_channel_id,
                "authorId": author_id,
                "messageType": message_type_code,
                "hasAttachments": has_attachments,
                "mentionedUserId": mentioned_user_id,
                "repliesToMessageId": replies_to_message_id,
                "isDm": is_dm,
                "sinceMs": since_ms,
                "untilMs": until_ms,
                "state": state,
                "versionScope": version_scope,
            },
            "messages": messages,
            "hasMore": has_more,
            "nextCursor": next_cursor,
            "ordering": "relevance" if query else "chronological",
            "rankingApplied": bool(query),
            "retrieval": {
                "strategy": ["structured", "fts5"] if query else ["structured"],
                "ranking": "bm25" if query else None,
                "exhaustiveForPredicate": supports_absence,
                "supportsAbsenceClaim": supports_absence,
                "indexStanding": "CURRENT" if index_current else "STALE_OR_UNKNOWN",
                "coverageStanding": (
                    "CURRENT"
                    if coverage_current
                    else ("STALE" if coverage is not None else "UNKNOWN")
                ),
                "corpusView": version_scope,
                "indexedFields": ["content"],
                "querySyntax": "sqlite-fts5",
                "supportsPhrase": True,
                "supportsPrefix": True,
                "archiveHighSequence": archive_high,
                "indexHighSequence": index_high,
                "gatewayLive": self.gateway_freshness(),
            },
            "coverage": public_coverage,
            "absence": absence,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def context(
        self,
        message_id: str,
        *,
        before: int = 2,
        after: int = 2,
        include_reply_ancestors: bool = True,
    ) -> dict[str, Any]:
        target = self.message(message_id)
        if target is None:
            raise KeyError(message_id)
        rows = self.conn.execute(
            """
            SELECT m.*, v.version_ref, v.content,
                   v.observed_at_ms AS version_observed_at_ms,
                   v.edited_at_ms, v.is_pinned
            FROM messages m
            LEFT JOIN message_versions v ON v.version_pk = m.current_version_pk
            WHERE m.channel_id = ?
            ORDER BY m.created_at_ms, m.message_order_key
            """,
            (target["channelId"],),
        ).fetchall()
        index = next(i for i, row in enumerate(rows) if str(row["message_id"]) == message_id)
        lo = max(0, index - max(before, 0))
        hi = min(len(rows), index + max(after, 0) + 1)
        window = [self._message_row(row) for row in rows[lo:hi]]
        ancestors: list[dict[str, Any]] = []
        if include_reply_ancestors:
            seen = {message_id}
            current_id = message_id
            for _ in range(32):
                edge = self.conn.execute(
                    """
                    SELECT target_message_id
                    FROM reply_edges re
                    JOIN messages m ON m.message_pk = re.source_message_pk
                    WHERE m.message_id = ?
                    """,
                    (current_id,),
                ).fetchone()
                if edge is None or edge[0] is None:
                    break
                current_id = str(edge[0])
                if current_id in seen:
                    break
                seen.add(current_id)
                ancestor = self.message(current_id)
                if ancestor is None:
                    ancestors.append(
                        {"messageId": current_id, "state": "UNRESOLVED_REFERENCE"}
                    )
                    break
                ancestors.append(ancestor)
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-context",
            "messageId": message_id,
            "messages": window,
            "replyAncestors": ancestors,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def attachments(
        self,
        message_id: str,
        include_missing: bool = True,
        *,
        include_historical: bool = False,
    ) -> dict[str, Any]:
        message_id = _snowflake(message_id, "message_id")
        clauses = []
        if not include_historical:
            clauses.append("a.is_current = 1")
        if not include_missing:
            clauses.append("a.content_standing = 'ARCHIVED'")
        where = ("AND " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(
            f"""
            SELECT a.*, b.storage_relpath, b.detected_mime
            FROM attachments a
            JOIN messages m ON m.message_pk = a.message_pk
            LEFT JOIN blobs b ON b.sha256 = a.blob_sha256
            WHERE m.message_id = ? {where}
            ORDER BY a.attachment_pk
            """,
            (message_id,),
        ).fetchall()
        items = []
        for row in rows:
            items.append(
                {
                    "attachmentId": str(row["attachment_id"]),
                    "filename": row["filename"],
                    "mediaType": row["reported_mime"],
                    "detectedMediaType": row["detected_mime"],
                    "sizeBytes": row["expected_size"],
                    "digest": row["blob_sha256"],
                    "localBlobRef": row["storage_relpath"],
                    "contentStanding": str(row["content_standing"]),
                    "remoteLocator": row["remote_locator_redacted"],
                    "remoteLocatorStanding": str(row["remote_locator_standing"]),
                }
            )
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-attachments",
            "messageId": message_id,
            "attachments": items,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def source(self, message_id: str) -> dict[str, Any]:
        message_id = _snowflake(message_id, "message_id")
        rows = list(
            self.conn.execute(
                """
                SELECT v.version_ref, re.raw_event_pk, re.event_kind, re.evidence_kind,
                       re.payload_sha256, re.observed_at_ms, ir.ingest_run_id,
                       ir.source_kind, ir.source_identity, ir.source_version,
                       ir.source_digest
                FROM messages m
                JOIN message_versions v ON v.message_pk = m.message_pk
                JOIN message_version_observations mvo ON mvo.version_pk = v.version_pk
                JOIN raw_events re ON re.raw_event_pk = mvo.source_event_pk
                JOIN ingest_runs ir ON ir.ingest_run_id = re.ingest_run_id
                WHERE m.message_id = ?
                """,
                (message_id,),
            ).fetchall()
        )
        rows.extend(
            self.conn.execute(
                """
                SELECT NULL AS version_ref, re.raw_event_pk, re.event_kind,
                       re.evidence_kind, re.payload_sha256, re.observed_at_ms,
                       ir.ingest_run_id, ir.source_kind, ir.source_identity,
                       ir.source_version, ir.source_digest
                FROM raw_events re
                JOIN ingest_runs ir ON ir.ingest_run_id = re.ingest_run_id
                WHERE re.message_id = ?
                  AND NOT EXISTS (
                      SELECT 1
                      FROM message_version_observations mvo
                      WHERE mvo.source_event_pk = re.raw_event_pk
                  )
                """,
                (message_id,),
            ).fetchall()
        )
        rows.sort(key=lambda row: (int(row["observed_at_ms"]), int(row["raw_event_pk"])))
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-source",
            "messageId": message_id,
            "evidence": [
                {
                    "versionRef": (
                        str(row["version_ref"])
                        if row["version_ref"] is not None
                        else None
                    ),
                    "rawEventRef": f"raw-event:{int(row['raw_event_pk'])}",
                    "eventKind": str(row["event_kind"]),
                    "evidenceKind": str(row["evidence_kind"]),
                    "payloadSha256": str(row["payload_sha256"]),
                    "observedAtMs": int(row["observed_at_ms"]),
                    "ingestRunId": str(row["ingest_run_id"]),
                    "sourceKind": str(row["source_kind"]),
                    "sourceIdentity": str(row["source_identity"]),
                    "sourceVersion": row["source_version"],
                    "sourceDigest": str(row["source_digest"]),
                }
                for row in rows
            ],
            "rawPayloadIncluded": False,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def resolve(self, locator: str) -> dict[str, Any]:
        candidate = locator.rsplit(":", 1)[-1]
        if not candidate.isdecimal():
            raise ValueError("locator must end in an exact decimal message snowflake")
        message = self.message(candidate)
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-resolve",
            "locator": locator,
            "message": message,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def thread(
        self,
        thread_id: str,
        limit: int = 100,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        result = self.search(
            thread_id=thread_id,
            state="ANY",
            limit=limit,
            cursor=cursor,
        )
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-thread",
            "threadId": _snowflake(thread_id, "thread_id"),
            "messages": result["messages"],
            "coverage": result["coverage"],
            "hasMore": result["hasMore"],
            "nextCursor": result["nextCursor"],
            "retrieval": result["retrieval"],
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def timeline(
        self,
        *,
        channel_id: str | None = None,
        thread_id: str | None = None,
        author_id: str | None = None,
        since_ms: int | None = None,
        until_ms: int | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        result = self.search(
            channel_id=channel_id,
            thread_id=thread_id,
            author_id=author_id,
            since_ms=since_ms,
            until_ms=until_ms,
            state="ANY",
            limit=limit,
            cursor=cursor,
        )
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-timeline",
            "messages": result["messages"],
            "coverage": result["coverage"],
            "hasMore": result["hasMore"],
            "nextCursor": result["nextCursor"],
            "retrieval": result["retrieval"],
            "ordering": "chronological",
            "rankingApplied": False,
            "truthBoundary": TRUTH_BOUNDARY,
        }

    def neighbors(self, message_id: str) -> dict[str, Any]:
        message_id = _snowflake(message_id, "message_id")
        row = self.conn.execute(
            "SELECT message_pk, channel_id FROM messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        if row is None:
            raise KeyError(message_id)
        message_pk = int(row["message_pk"])
        reply_to = self.conn.execute(
            "SELECT target_message_id FROM reply_edges WHERE source_message_pk = ?",
            (message_pk,),
        ).fetchone()
        replies = self.conn.execute(
            "SELECT m.message_id FROM reply_edges re "
            "JOIN messages m ON m.message_pk = re.source_message_pk "
            "WHERE re.target_message_id = ? ORDER BY m.created_at_ms, m.message_order_key",
            (message_id,),
        ).fetchall()
        mentions = self.conn.execute(
            "SELECT target_id FROM mentions WHERE message_pk = ? ORDER BY ordinal",
            (message_pk,),
        ).fetchall()
        return {
            "schemaVersion": 1,
            "kind": "ordivon.conversation-neighbors",
            "messageId": message_id,
            "replyTo": str(reply_to[0]) if reply_to else None,
            "replies": [str(item[0]) for item in replies],
            "mentions": [str(item[0]) for item in mentions],
            "truthBoundary": TRUTH_BOUNDARY,
        }
