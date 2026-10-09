from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from workstation.discord_dce_adapter import (
    DCE_PRIME_COMMIT,
    DCE_RELEASE_COMMIT,
    DCE_RELEASE_VERSION,
    DceExportError,
    DceExportRequest,
    DceFormat,
    DceThreadMode,
    ProcessResult,
    build_dce_argv,
    run_dce_export,
)
from workstation.discord_dce_importer import (
    DceCsvContext,
    DceImportError,
    iter_dce_csv_records,
    iter_dce_json_records,
    iter_export_records,
    write_jsonl,
)

FIXTURES = Path(__file__).parent / "fixtures" / "discord_dce_historical_r2"


class FixtureRunner:
    def __init__(self, source: Path, *, returncode: int = 0) -> None:
        self.source = source
        self.returncode = returncode
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], *, cwd: Path | None = None) -> ProcessResult:
        del cwd
        self.calls.append(list(argv))
        output = Path(argv[argv.index("--output") + 1])
        output.mkdir(parents=True, exist_ok=True)
        if self.returncode == 0:
            shutil.copy2(self.source, output / self.source.name)
        return ProcessResult(
            returncode=self.returncode,
            stdout="fixture stdout",
            stderr="" if self.returncode == 0 else "fixture failure",
        )


def request(**overrides: object) -> DceExportRequest:
    data: dict[str, object] = {
        "jobId": "channel-history-r1",
        "targetKind": "channel",
        "targetId": "1505183172474699827",
        "format": "Json",
        "after": "1500000000000000000",
        "before": "1600000000000000000",
        "includeThreads": "None",
        "includeVoice": False,
        "media": False,
        "reuseMedia": False,
        "parallel": 1,
        "reverse": False,
        "markdown": False,
        "utc": True,
    }
    data.update(overrides)
    return DceExportRequest.from_dict(data)


def test_upstream_execution_identity_is_exact_release_plus_current_prime() -> None:
    assert DCE_RELEASE_VERSION == "2.48"
    assert DCE_RELEASE_COMMIT == "905489b01b5523719082275c34c232fc47f827c6"
    assert DCE_PRIME_COMMIT == "6cfcae57356a9d8f50e2d5397802c16826afec75"


def test_channel_command_is_practical_and_credential_free_in_argv(tmp_path: Path) -> None:
    argv = build_dce_argv(request(), tmp_path / "out", executable="dce")
    material = " ".join(argv)
    assert argv[:2] == ["dce", "export"]
    assert argv[argv.index("--channel") + 1] == "1505183172474699827"
    assert argv[argv.index("--format") + 1] == "Json"
    assert argv[argv.index("--after") + 1] == "1500000000000000000"
    assert argv[argv.index("--before") + 1] == "1600000000000000000"
    assert argv[argv.index("--include-threads") + 1] == "None"
    assert argv[argv.index("--markdown") + 1] == "false"
    assert "--utc" in argv
    assert "--token" not in argv
    assert "DISCORD_TOKEN" not in material
    assert argv[argv.index("--output") + 1].endswith(os.sep)


def test_thread_uses_single_channel_export_without_recursive_thread_expansion(tmp_path: Path) -> None:
    argv = build_dce_argv(
        request(targetKind="thread", targetId="1505183172474699999"),
        tmp_path / "out",
    )
    assert argv[1] == "export"
    assert argv[argv.index("--channel") + 1] == "1505183172474699999"
    assert argv[argv.index("--include-threads") + 1] == "None"


def test_guild_command_can_bulk_export_threads_media_and_voice_choice(tmp_path: Path) -> None:
    req = request(
        jobId="guild-r1",
        targetKind="guild",
        targetId="1134557553011998840",
        includeThreads="All",
        includeVoice=False,
        media=True,
        reuseMedia=True,
        parallel=4,
        after=None,
        before=None,
    )
    argv = build_dce_argv(req, tmp_path / "out")
    assert argv[1] == "exportguild"
    assert argv[argv.index("--guild") + 1] == "1134557553011998840"
    assert argv[argv.index("--include-threads") + 1] == "All"
    assert argv[argv.index("--include-vc") + 1] == "false"
    assert argv[argv.index("--parallel") + 1] == "4"
    assert "--media" in argv
    assert "--reuse-media" in argv


def test_resume_reuses_verified_export_and_tamper_forces_rerun(tmp_path: Path) -> None:
    runner = FixtureRunner(FIXTURES / "channel.json")
    first = run_dce_export(request(), state_dir=tmp_path, runner=runner, executable="dce")
    second = run_dce_export(request(), state_dir=tmp_path, runner=runner, executable="dce")
    assert first["reused"] is False
    assert second["reused"] is True
    assert len(runner.calls) == 1
    assert first["requestDigest"] == second["requestDigest"]
    assert first["outputs"][0]["sha256"].startswith("sha256:")

    committed = tmp_path / first["outputs"][0]["path"]
    committed.write_text("tampered", encoding="utf-8")
    third = run_dce_export(request(), state_dir=tmp_path, runner=runner, executable="dce")
    assert third["reused"] is False
    assert len(runner.calls) == 2
    assert json.loads(committed.read_text(encoding="utf-8"))["messageCount"] == 2


def test_failed_export_never_commits_output(tmp_path: Path) -> None:
    runner = FixtureRunner(FIXTURES / "channel.json", returncode=3)
    with pytest.raises(DceExportError, match="exit code 3"):
        run_dce_export(request(), state_dir=tmp_path, runner=runner, executable="dce")
    assert not list(tmp_path.rglob("export/*.json"))


def test_json_import_maps_rich_dce_projection_for_search_and_agent_use() -> None:
    records = list(iter_dce_json_records(FIXTURES / "channel.json"))
    assert [record["messageId"] for record in records] == [
        "1505183172474699901",
        "1505183172474699902",
    ]
    first = records[0]
    assert first["recordId"] == "discord:1505183172474699827:1505183172474699901"
    assert first["guildId"] == "1134557553011998840"
    assert first["channelId"] == "1505183172474699827"
    assert first["threadId"] is None
    assert first["authorId"] == "900000000000000001"
    assert first["content"] == "hello **world**"
    assert first["hasAttachments"] is True
    assert first["attachmentCount"] == 1
    assert first["reference"]["messageId"] == "1505183172474699800"
    assert first["reactions"][0]["count"] == 1
    assert first["fidelity"] == "DCE_JSON_RICH_TRANSFORMED"
    assert first["export"]["exporterVersion"] == DCE_RELEASE_VERSION
    assert first["rawMessage"]["id"] == first["messageId"]


def test_thread_json_maps_native_thread_identity() -> None:
    [record] = list(iter_dce_json_records(FIXTURES / "thread.json"))
    assert record["channelId"] == "1505183172474699999"
    assert record["threadId"] == "1505183172474699999"
    assert record["parentId"] == "1505183172474699827"
    assert record["channelType"] == "GuildPublicThread"


def test_json_message_count_mismatch_is_rejected(tmp_path: Path) -> None:
    raw = json.loads((FIXTURES / "channel.json").read_text(encoding="utf-8"))
    raw["messageCount"] = 999
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(DceImportError, match="messageCount"):
        list(iter_dce_json_records(path))


def test_csv_import_is_explicitly_lossy_but_deterministic() -> None:
    context = DceCsvContext(
        guild_id="1134557553011998840",
        channel_id="1505183172474699827",
        guild_name="Fixture Guild",
        channel_name="history",
        channel_type="GuildTextChat",
        parent_id="1400000000000000000",
    )
    one = list(iter_dce_csv_records(FIXTURES / "channel.csv", context=context))
    two = list(iter_dce_csv_records(FIXTURES / "channel.csv", context=context))
    assert len(one) == 2
    assert [item["recordId"] for item in one] == [item["recordId"] for item in two]
    assert one[0]["messageId"] is None
    assert one[0]["authorId"] == "900000000000000001"
    assert one[0]["content"] == "csv hello"
    assert one[0]["attachmentCount"] == 2
    assert one[0]["fidelity"] == "DCE_CSV_LOSSY_NO_MESSAGE_ID"
    assert one[0]["rawCsv"]["Reactions"] == "✅ (2),🔥 (1)"


def test_export_tree_and_jsonl_are_deterministic(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    shutil.copy2(FIXTURES / "thread.json", tree / "z-thread.json")
    shutil.copy2(FIXTURES / "channel.json", tree / "a-channel.json")
    records = list(iter_export_records(tree))
    assert len(records) == 3
    assert records[0]["channelId"] == "1505183172474699827"
    assert records[-1]["threadId"] == "1505183172474699999"

    out = tmp_path / "messages.jsonl"
    result = write_jsonl(records, out)
    lines = out.read_text(encoding="utf-8").splitlines()
    assert result["recordCount"] == 3
    assert result["sha256"].startswith("sha256:")
    assert len(lines) == 3
    assert json.loads(lines[0])["kind"] == "ordivon.discord.historical.message.r1"


def test_request_rejects_ambiguous_or_unsafe_job_shape() -> None:
    with pytest.raises(ValueError, match="targetKind"):
        request(targetKind="category")
    with pytest.raises(ValueError, match="jobId"):
        request(jobId="../escape")
    with pytest.raises(ValueError, match="includeThreads"):
        request(includeThreads="Everything")
    with pytest.raises(ValueError, match="parallel"):
        request(parallel=0)


def test_format_and_thread_enums_match_release_cli_names() -> None:
    assert DceFormat.JSON.value == "Json"
    assert DceFormat.CSV.value == "Csv"
    assert DceThreadMode.NONE.value == "None"
    assert DceThreadMode.ACTIVE.value == "Active"
    assert DceThreadMode.ALL.value == "All"
