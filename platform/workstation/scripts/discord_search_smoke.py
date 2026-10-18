from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

from workstation.discord_archive import DiscordArchive

GUILD_ID = "100000000000000001"
CHANNEL_ID = "100000000000000010"
AUTHOR_A = "100000000000000201"
AUTHOR_B = "100000000000000202"


def _manifest(count: int) -> dict:
    return {
        "standing": "UNKNOWN",
        "scopeDiscoveryComplete": False,
        "messageCount": count,
        "pageCount": 1,
        "filterApplied": False,
        "contentRepresentation": "DISCORD_MARKDOWN",
        "messageFidelityStanding": "TEXT_COMPLETE",
        "rawEvidenceKind": "SYNTHETIC_SMOKE",
        "versionObservationStanding": "OBSERVED_ONLY",
        "attachmentExpected": 0,
        "attachmentStored": 0,
        "attachmentsRequired": False,
        "continuityProven": False,
        "gaps": [],
    }


def _document(count: int) -> dict:
    messages = []
    for i in range(count):
        message_id = str(100000000000001000 + i)
        messages.append(
            {
                "id": message_id,
                "type": "Reply" if i % 7 == 0 else "Default",
                "timestamp": f"2026-10-09T14:{(i // 60) % 60:02d}:{i % 60:02d}+00:00",
                "content": f"search-smoke needle group{i % 10} message{i}",
                "author": {
                    "id": AUTHOR_A if i % 2 == 0 else AUTHOR_B,
                    "name": "alice" if i % 2 == 0 else "bob",
                },
                "attachments": [],
                "mentions": (
                    [{"id": AUTHOR_B, "name": "bob"}] if i % 11 == 0 else []
                ),
                "reactions": [],
                "reference": None,
            }
        )
    return {
        "guild": {"id": GUILD_ID, "name": "Search Smoke"},
        "channel": {
            "id": CHANNEL_ID,
            "type": "GuildTextChat",
            "name": "search-smoke",
        },
        "exportedAt": "2026-10-09T15:00:00+00:00",
        "messageCount": count,
        "messages": messages,
    }


def run(count: int) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        archive_path = Path(tmp) / "search-smoke.sqlite"
        with DiscordArchive(archive_path) as archive:
            started = time.perf_counter()
            archive.import_dce_text(
                json.dumps(_document(count)),
                coverage_manifest=_manifest(count),
                content_representation="DISCORD_MARKDOWN",
                source_identity="synthetic-search-smoke",
            )
            import_ms = (time.perf_counter() - started) * 1000

            started = time.perf_counter()
            fts = archive.search("needl*", guild_id=GUILD_ID, limit=50)
            fts_ms = (time.perf_counter() - started) * 1000

            started = time.perf_counter()
            structured = archive.search(
                guild_id=GUILD_ID,
                author_id=AUTHOR_A,
                message_type="Reply",
                limit=50,
            )
            structured_ms = (time.perf_counter() - started) * 1000

            return {
                "schemaVersion": 1,
                "messages": count,
                "importMs": round(import_ms, 3),
                "ftsQueryMs": round(fts_ms, 3),
                "structuredQueryMs": round(structured_ms, 3),
                "ftsReturned": len(fts["messages"]),
                "ftsHasMore": fts["hasMore"],
                "structuredReturned": len(structured["messages"]),
                "ftsIntegrity": archive.fts_integrity(),
            }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--messages", type=int, default=2000)
    args = parser.parse_args()
    if not 1 <= args.messages <= 100_000:
        parser.error("--messages must be between 1 and 100000")
    print(json.dumps(run(args.messages), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
