"""Normalize DiscordChatExporter exports for local Agent search/index ingestion."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workstation.discord_dce_adapter import DCE_RELEASE_COMMIT, DCE_RELEASE_VERSION

_THREAD_TYPES = {
    "GuildNewsThread",
    "GuildPublicThread",
    "GuildPrivateThread",
    "AnnouncementThread",
    "PublicThread",
    "PrivateThread",
    "10",
    "11",
    "12",
}
_DIRECT_TYPES = {
    "DirectTextChat",
    "DirectGroupTextChat",
    "GroupDirectTextChat",
    "1",
    "3",
}
_REQUIRED_CSV_HEADERS = {
    "AuthorID",
    "Author",
    "Date",
    "Content",
    "Attachments",
    "Reactions",
}


class DceImportError(ValueError):
    pass


@dataclass(frozen=True)
class DceCsvContext:
    guild_id: str
    channel_id: str
    guild_name: str | None = None
    channel_name: str | None = None
    channel_type: str | None = None
    parent_id: str | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> DceCsvContext:
        guild_id = str(raw.get("guildId") or "")
        channel_id = str(raw.get("channelId") or "")
        if not guild_id.isdecimal() or not channel_id.isdecimal():
            raise DceImportError("CSV context guildId/channelId must be decimal strings")
        parent = raw.get("parentId")
        if parent is not None and not str(parent).isdecimal():
            raise DceImportError("CSV context parentId must be decimal when present")
        return cls(
            guild_id=guild_id,
            channel_id=channel_id,
            guild_name=_optional_text(raw.get("guildName")),
            channel_name=_optional_text(raw.get("channelName")),
            channel_type=_optional_text(raw.get("channelType")),
            parent_id=None if parent is None else str(parent),
        )


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _sha256_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _thread_id(channel_id: str, channel_type: str | None) -> str | None:
    return channel_id if channel_type in _THREAD_TYPES else None


def _base_record(
    *,
    record_id: str,
    message_id: str | None,
    guild_id: str | None,
    guild_name: str | None,
    is_dm: bool,
    channel_id: str,
    channel_name: str | None,
    channel_type: str | None,
    parent_id: str | None,
    author_id: str | None,
    author_name: str | None,
    timestamp: str | None,
    content: str,
    fidelity: str,
    source_path: Path,
    source_sha256: str,
    source_ordinal: int,
) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.discord.historical.message.r1",
        "source": "discord",
        "transport": "DiscordChatExporter",
        "fidelity": fidelity,
        "recordId": record_id,
        "messageId": message_id,
        "guildId": guild_id,
        "guildName": guild_name,
        "isDm": is_dm,
        "channelId": channel_id,
        "channelName": channel_name,
        "channelType": channel_type,
        "parentId": parent_id,
        "threadId": _thread_id(channel_id, channel_type),
        "authorId": author_id,
        "authorName": author_name,
        "timestamp": timestamp,
        "content": content,
        "export": {
            "exporterVersion": DCE_RELEASE_VERSION,
            "exporterSourceRevision": DCE_RELEASE_COMMIT,
            "sourceFile": source_path.name,
            "sourceFileSha256": source_sha256,
            "sourceOrdinal": source_ordinal,
        },
    }


def iter_dce_json_records(path: str | Path) -> Iterator[dict[str, Any]]:
    path = Path(path)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise DceImportError(f"invalid DCE JSON export: {path}") from exc
    if not isinstance(document, dict):
        raise DceImportError("DCE JSON root must be an object")

    guild = document.get("guild")
    channel = document.get("channel")
    messages = document.get("messages")
    if not isinstance(guild, Mapping) or not isinstance(channel, Mapping):
        raise DceImportError("DCE JSON requires guild and channel objects")
    if not isinstance(messages, list):
        raise DceImportError("DCE JSON messages must be an array")
    if document.get("messageCount") != len(messages):
        raise DceImportError("DCE JSON messageCount does not match messages length")

    dce_guild_id = str(guild.get("id") or "")
    channel_id = str(channel.get("id") or "")
    if not dce_guild_id.isdecimal() or not channel_id.isdecimal():
        raise DceImportError("DCE JSON guild/channel IDs must be decimal strings")
    channel_type = _optional_text(channel.get("type"))
    is_dm = channel_type in _DIRECT_TYPES
    if dce_guild_id == "0" and not is_dm:
        raise DceImportError(
            "DCE pseudo-guild 0 is valid only for direct-message channel types"
        )
    if is_dm and dce_guild_id != "0":
        raise DceImportError(
            "DCE direct-message channel must use the Direct Messages pseudo-guild 0"
        )
    guild_id = None if is_dm else dce_guild_id
    guild_name = None if is_dm else _optional_text(guild.get("name"))
    parent_id = _optional_text(channel.get("categoryId"))
    source_digest = _sha256_file(path)
    seen_ids: set[str] = set()

    for ordinal, raw in enumerate(messages):
        if not isinstance(raw, Mapping):
            raise DceImportError("DCE JSON message must be an object")
        message_id = str(raw.get("id") or "")
        if not message_id.isdecimal():
            raise DceImportError("DCE JSON message id must be a decimal string")
        if message_id in seen_ids:
            raise DceImportError(f"duplicate DCE JSON message id: {message_id}")
        seen_ids.add(message_id)

        author = raw.get("author") if isinstance(raw.get("author"), Mapping) else {}
        author_id = str(author.get("id") or "") or None
        attachments = raw.get("attachments", [])
        if not isinstance(attachments, list):
            raise DceImportError("DCE JSON attachments must be an array")
        content = raw.get("content")
        if not isinstance(content, str):
            content = "" if content is None else str(content)

        record = _base_record(
            record_id=f"discord:{channel_id}:{message_id}",
            message_id=message_id,
            guild_id=guild_id,
            guild_name=guild_name,
            is_dm=is_dm,
            channel_id=channel_id,
            channel_name=_optional_text(channel.get("name")),
            channel_type=channel_type,
            parent_id=parent_id,
            author_id=author_id,
            author_name=_optional_text(author.get("name")),
            timestamp=_optional_text(raw.get("timestamp")),
            content=content,
            fidelity="DCE_JSON_RICH_TRANSFORMED",
            source_path=path,
            source_sha256=source_digest,
            source_ordinal=ordinal,
        )
        record.update(
            {
                "messageType": raw.get("type"),
                "editedTimestamp": raw.get("timestampEdited"),
                "callEndedTimestamp": raw.get("callEndedTimestamp"),
                "isPinned": bool(raw.get("isPinned", False)),
                "author": dict(author),
                "hasAttachments": bool(attachments),
                "attachmentCount": len(attachments),
                "attachments": attachments,
                "embeds": raw.get("embeds", []),
                "stickers": raw.get("stickers", []),
                "reactions": raw.get("reactions", []),
                "mentions": raw.get("mentions", []),
                "reference": raw.get("reference"),
                "forwardedMessage": raw.get("forwardedMessage"),
                "interaction": raw.get("interaction"),
                "inlineEmojis": raw.get("inlineEmojis", []),
                "rawMessage": dict(raw),
            }
        )
        record["export"].update(
            {
                "format": "Json",
                "exportedAt": document.get("exportedAt"),
                "dateRange": document.get("dateRange"),
                "dceGuildId": dce_guild_id,
                "dceGuildName": _optional_text(guild.get("name")),
            }
        )
        yield record


def iter_dce_csv_records(
    path: str | Path,
    *,
    context: DceCsvContext,
) -> Iterator[dict[str, Any]]:
    """Normalize DCE CSV.

    DCE 2.48 CSV intentionally omits message IDs and channel metadata, so the
    result is suitable for text search but is explicitly marked lossy and uses a
    deterministic local record ID rather than inventing a Discord message ID.
    """

    path = Path(path)
    source_digest = _sha256_file(path)
    csv_is_dm = context.channel_type in _DIRECT_TYPES or context.guild_id == "0"
    normalized_guild_id = None if csv_is_dm else context.guild_id
    normalized_guild_name = None if csv_is_dm else context.guild_name
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        headers = set(reader.fieldnames or [])
        if not _REQUIRED_CSV_HEADERS <= headers:
            raise DceImportError("DCE CSV headers do not match the 2.48 export schema")

        for ordinal, row in enumerate(reader):
            author_id = (row.get("AuthorID") or "").strip() or None
            attachments_text = row.get("Attachments") or ""
            attachment_urls = [
                part.strip() for part in attachments_text.split(",") if part.strip()
            ]
            stable_payload = {
                "guildId": context.guild_id,
                "channelId": context.channel_id,
                "sourceFileSha256": source_digest,
                "ordinal": ordinal,
                "row": row,
            }
            record_hash = _sha256_bytes(_canonical_bytes(stable_payload)).split(":", 1)[1]
            record = _base_record(
                record_id=f"dce-csv:{record_hash}",
                message_id=None,
                guild_id=normalized_guild_id,
                guild_name=normalized_guild_name,
                is_dm=csv_is_dm,
                channel_id=context.channel_id,
                channel_name=context.channel_name,
                channel_type=context.channel_type,
                parent_id=context.parent_id,
                author_id=author_id,
                author_name=(row.get("Author") or "").strip() or None,
                timestamp=(row.get("Date") or "").strip() or None,
                content=row.get("Content") or "",
                fidelity="DCE_CSV_LOSSY_NO_MESSAGE_ID",
                source_path=path,
                source_sha256=source_digest,
                source_ordinal=ordinal,
            )
            record.update(
                {
                    "messageType": None,
                    "editedTimestamp": None,
                    "callEndedTimestamp": None,
                    "isPinned": None,
                    "author": {
                        "id": author_id,
                        "name": (row.get("Author") or "").strip() or None,
                    },
                    "hasAttachments": bool(attachment_urls),
                    "attachmentCount": len(attachment_urls),
                    "attachments": [{"url": url} for url in attachment_urls],
                    "embeds": [],
                    "stickers": [],
                    "reactions": [],
                    "reactionSummary": row.get("Reactions") or "",
                    "mentions": [],
                    "reference": None,
                    "forwardedMessage": None,
                    "interaction": None,
                    "inlineEmojis": [],
                    "rawCsv": dict(row),
                }
            )
            record["export"].update({"format": "Csv", "exportedAt": None, "dateRange": None})
            yield record


def _looks_like_dce_json(path: Path) -> bool:
    """Cheaply distinguish DCE data JSON from downloaded JSON attachments.

    DCE writes guild/channel/messages in the preamble before the potentially
    large message array.  Reading only a bounded prefix avoids parsing a large
    export twice while filtering ordinary media JSON deterministically.
    """

    try:
        with path.open("r", encoding="utf-8") as stream:
            prefix = stream.read(131072)
    except (OSError, UnicodeDecodeError):
        return False
    return (
        prefix.lstrip().startswith("{")
        and '"guild"' in prefix
        and '"channel"' in prefix
        and '"messages"' in prefix
    )


def _looks_like_dce_csv(path: Path) -> bool:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream)
            headers = set(next(reader))
    except (OSError, UnicodeDecodeError, StopIteration, csv.Error):
        return False
    return _REQUIRED_CSV_HEADERS <= headers


def iter_export_records(
    path: str | Path,
    *,
    csv_context: DceCsvContext | None = None,
    csv_contexts: Mapping[str, DceCsvContext] | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield deterministic records from one DCE file or an export directory.

    Directory mode filters extension-matching media assets by the DCE data
    schema.  A single global CSV context is accepted only for one CSV data file;
    multi-file CSV requires an explicit relative-path -> context mapping.
    """

    if csv_context is not None and csv_contexts is not None:
        raise DceImportError("use csv_context or csv_contexts, not both")

    path = Path(path)
    directory_mode = path.is_dir()
    if path.is_file():
        candidates = [path]
    elif directory_mode:
        raw_candidates = sorted(
            (
                candidate
                for candidate in path.rglob("*")
                if candidate.is_file() and candidate.suffix.lower() in {".json", ".csv"}
            ),
            key=lambda candidate: candidate.as_posix(),
        )
        candidates = [
            candidate
            for candidate in raw_candidates
            if (
                candidate.suffix.lower() == ".json"
                and _looks_like_dce_json(candidate)
            )
            or (
                candidate.suffix.lower() == ".csv"
                and _looks_like_dce_csv(candidate)
            )
        ]
    else:
        raise DceImportError(f"DCE export path does not exist: {path}")

    csv_candidates = [
        candidate for candidate in candidates if candidate.suffix.lower() == ".csv"
    ]
    if len(csv_candidates) > 1 and csv_context is not None:
        raise DceImportError(
            "multiple CSV export files require explicit per-file DceCsvContext mapping"
        )

    for candidate in candidates:
        suffix = candidate.suffix.lower()
        if suffix == ".json":
            yield from iter_dce_json_records(candidate)
            continue

        if csv_contexts is not None:
            key = (
                candidate.relative_to(path).as_posix()
                if directory_mode
                else candidate.name
            )
            context = csv_contexts.get(key)
            if context is None:
                raise DceImportError(f"missing CSV context for export file: {key}")
        else:
            context = csv_context

        if context is None:
            raise DceImportError(
                "CSV import requires DceCsvContext because DCE CSV omits channel identity"
            )
        yield from iter_dce_csv_records(candidate, context=context)


def write_jsonl(records: Iterable[Mapping[str, Any]], output: str | Path) -> dict[str, Any]:
    """Atomically materialize normalized history.

    Iterator failure must never leave a plausible partial final artifact.  The
    complete stream is written and fsynced to a sibling temporary file first;
    only successful iteration commits the new final path with os.replace().
    """

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=output.name + ".",
            suffix=".tmp",
            dir=output.parent,
            delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            for record in records:
                stream.write(
                    json.dumps(
                        dict(record),
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    )
                )
                stream.write("\n")
                count += 1
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, output)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

    return {
        "path": str(output),
        "recordCount": count,
        "sha256": _sha256_file(output),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Normalize DiscordChatExporter historical data")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--csv-context",
        help="JSON file containing one guildId/channelId context for a single CSV export",
    )
    parser.add_argument(
        "--csv-context-map",
        help=(
            "JSON object mapping relative CSV export paths to per-file "
            "guildId/channelId context objects"
        ),
    )
    args = parser.parse_args()

    if args.csv_context and args.csv_context_map:
        raise DceImportError("--csv-context and --csv-context-map are mutually exclusive")

    context = None
    if args.csv_context:
        raw = json.loads(Path(args.csv_context).read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise DceImportError("CSV context file must contain an object")
        context = DceCsvContext.from_dict(raw)

    contexts = None
    if args.csv_context_map:
        raw_map = json.loads(Path(args.csv_context_map).read_text(encoding="utf-8"))
        if not isinstance(raw_map, Mapping):
            raise DceImportError("CSV context map file must contain an object")
        contexts = {}
        for key, raw_context in raw_map.items():
            if not isinstance(key, str) or not isinstance(raw_context, Mapping):
                raise DceImportError(
                    "CSV context map must map relative path strings to context objects"
                )
            contexts[key] = DceCsvContext.from_dict(raw_context)

    result = write_jsonl(
        iter_export_records(
            args.input,
            csv_context=context,
            csv_contexts=contexts,
        ),
        args.output,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
