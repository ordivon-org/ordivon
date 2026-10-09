"""Practical DiscordChatExporter historical bulk adapter.

This module owns only DCE process orchestration and resumable local job receipts.
Credential provisioning is external: DCE 2.48 natively accepts DISCORD_TOKEN from
its environment, so the adapter never needs to serialize a token into argv or a
job receipt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

DCE_RELEASE_VERSION = "2.48"
DCE_RELEASE_COMMIT = "905489b01b5523719082275c34c232fc47f827c6"
DCE_PRIME_COMMIT = "6cfcae57356a9d8f50e2d5397802c16826afec75"

_JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_SNOWFLAKE = re.compile(r"^[0-9]{1,20}$")


class DceFormat(StrEnum):
    JSON = "Json"
    CSV = "Csv"


class DceThreadMode(StrEnum):
    NONE = "None"
    ACTIVE = "Active"
    ALL = "All"


class DceExportError(RuntimeError):
    def __init__(self, message: str, *, result: ProcessResult | None = None) -> None:
        super().__init__(message)
        self.result = result


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class DceRunner(Protocol):
    def run(self, argv: list[str], *, cwd: Path | None = None) -> ProcessResult: ...


@dataclass(frozen=True)
class SubprocessDceRunner:
    """Execute DCE while inheriting the caller environment.

    Agent 8 owns credential/bootstrap policy.  In normal use, DISCORD_TOKEN is
    provisioned before this runner starts; it is not copied into the request,
    command line, or receipt.
    """

    extra_env: Mapping[str, str] | None = None

    def run(self, argv: list[str], *, cwd: Path | None = None) -> ProcessResult:
        env = os.environ.copy()
        if self.extra_env:
            env.update(self.extra_env)
        proc = subprocess.run(
            argv,
            cwd=cwd,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        return ProcessResult(proc.returncode, proc.stdout, proc.stderr)


@dataclass(frozen=True)
class DceExportRequest:
    job_id: str
    target_kind: str
    target_id: str
    format: DceFormat = DceFormat.JSON
    after: str | None = None
    before: str | None = None
    include_threads: DceThreadMode = DceThreadMode.NONE
    include_voice: bool = False
    media: bool = False
    reuse_media: bool = False
    media_dir: str | None = None
    parallel: int = 1
    reverse: bool = False
    markdown: bool = False
    utc: bool = True
    partition: str | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> DceExportRequest:
        job_id = _required_text(raw.get("jobId"), "jobId")
        if not _JOB_ID.fullmatch(job_id):
            raise ValueError("jobId must match [A-Za-z0-9][A-Za-z0-9._-]{0,95}")

        target_kind = _required_text(raw.get("targetKind"), "targetKind")
        if target_kind not in {"channel", "thread", "guild"}:
            raise ValueError("targetKind must be channel, thread, or guild")

        target_id = _required_text(raw.get("targetId"), "targetId")
        if not _SNOWFLAKE.fullmatch(target_id):
            raise ValueError("targetId must be a decimal Discord snowflake")

        try:
            export_format = DceFormat(str(raw.get("format", DceFormat.JSON.value)))
        except ValueError as exc:
            raise ValueError("format must be Json or Csv") from exc
        try:
            thread_mode = DceThreadMode(
                str(raw.get("includeThreads", DceThreadMode.NONE.value))
            )
        except ValueError as exc:
            raise ValueError("includeThreads must be None, Active, or All") from exc

        if target_kind == "thread" and thread_mode is not DceThreadMode.NONE:
            raise ValueError("thread targets must use includeThreads=None")

        parallel_raw = raw.get("parallel", 1)
        if (
            not isinstance(parallel_raw, int)
            or isinstance(parallel_raw, bool)
            or parallel_raw < 1
        ):
            raise ValueError("parallel must be a positive integer")

        media = bool(raw.get("media", False))
        reuse_media = bool(raw.get("reuseMedia", False))
        media_dir = _optional_text(raw.get("mediaDir"))
        if reuse_media and not media:
            raise ValueError("reuseMedia requires media=true")
        if media_dir is not None and not media:
            raise ValueError("mediaDir requires media=true")

        return cls(
            job_id=job_id,
            target_kind=target_kind,
            target_id=target_id,
            format=export_format,
            after=_optional_text(raw.get("after")),
            before=_optional_text(raw.get("before")),
            include_threads=thread_mode,
            include_voice=bool(raw.get("includeVoice", False)),
            media=media,
            reuse_media=reuse_media,
            media_dir=media_dir,
            parallel=parallel_raw,
            reverse=bool(raw.get("reverse", False)),
            markdown=bool(raw.get("markdown", False)),
            utc=bool(raw.get("utc", True)),
            partition=_optional_text(raw.get("partition")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "jobId": self.job_id,
            "targetKind": self.target_kind,
            "targetId": self.target_id,
            "format": self.format.value,
            "after": self.after,
            "before": self.before,
            "includeThreads": self.include_threads.value,
            "includeVoice": self.include_voice,
            "media": self.media,
            "reuseMedia": self.reuse_media,
            "mediaDir": self.media_dir,
            "parallel": self.parallel,
            "reverse": self.reverse,
            "markdown": self.markdown,
            "utc": self.utc,
            "partition": self.partition,
        }


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be non-empty text")
    return value


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _sha256_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(_canonical_bytes(payload) + b"\n")
    os.replace(temp, path)


def _request_digest(request: DceExportRequest) -> str:
    return _sha256_bytes(
        _canonical_bytes(
            {
                "request": request.to_dict(),
                "executionContract": {
                    "releaseVersion": DCE_RELEASE_VERSION,
                    "releaseCommit": DCE_RELEASE_COMMIT,
                },
            }
        )
    )


def _directory_arg(path: Path) -> str:
    text = str(path.resolve())
    return text if text.endswith(os.sep) else text + os.sep


def build_dce_argv(
    request: DceExportRequest,
    output_dir: Path,
    *,
    executable: str = "DiscordChatExporter.Cli",
) -> list[str]:
    """Build the exact DCE 2.48 command for one historical job."""

    command = "exportguild" if request.target_kind == "guild" else "export"
    argv = [executable, command]

    if request.target_kind == "guild":
        argv += ["--guild", request.target_id]
    else:
        argv += ["--channel", request.target_id]

    argv += [
        "--format",
        request.format.value,
        "--output",
        _directory_arg(output_dir),
        "--include-threads",
        request.include_threads.value,
        "--parallel",
        str(request.parallel),
        "--markdown",
        str(request.markdown).lower(),
    ]

    if request.target_kind == "guild":
        argv += ["--include-vc", str(request.include_voice).lower()]

    if request.after is not None:
        argv += ["--after", request.after]
    if request.before is not None:
        argv += ["--before", request.before]
    if request.partition is not None:
        argv += ["--partition", request.partition]
    if request.reverse:
        argv.append("--reverse")
    if request.media:
        argv.append("--media")
    if request.reuse_media:
        argv.append("--reuse-media")
    if request.media_dir is not None:
        argv += ["--media-dir", request.media_dir]
    if request.utc:
        argv.append("--utc")

    return argv


def _data_suffix(request: DceExportRequest) -> str:
    return ".json" if request.format is DceFormat.JSON else ".csv"


def _discover_outputs(directory: Path, request: DceExportRequest) -> list[Path]:
    suffix = _data_suffix(request)
    return sorted(
        (path for path in directory.rglob(f"*{suffix}") if path.is_file()),
        key=lambda path: path.as_posix(),
    )


def _receipt_is_reusable(
    receipt: Mapping[str, Any],
    *,
    state_dir: Path,
    request_digest: str,
) -> bool:
    if receipt.get("requestDigest") != request_digest:
        return False
    outputs = receipt.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        return False
    for item in outputs:
        if not isinstance(item, Mapping):
            return False
        relative = item.get("path")
        digest = item.get("sha256")
        size = item.get("sizeBytes")
        if not isinstance(relative, str) or not isinstance(digest, str):
            return False
        path = state_dir / relative
        if not path.is_file():
            return False
        if path.stat().st_size != size or _sha256_file(path) != digest:
            return False
    return True


def run_dce_export(
    request: DceExportRequest,
    *,
    state_dir: Path,
    runner: DceRunner | None = None,
    executable: str = "DiscordChatExporter.Cli",
) -> dict[str, Any]:
    """Run or resume one DCE historical job.

    Resume is deliberately job-granular: a prior export is reused only when the
    request digest matches and every committed output file still matches its
    recorded SHA-256.  This is enough for practical Agent jobs without trying to
    reproduce DCE's internal page cursor.
    """

    state_dir = Path(state_dir)
    runner = runner or SubprocessDceRunner()
    digest = _request_digest(request)
    job_dir = state_dir / "dce-jobs" / request.job_id
    receipt_path = job_dir / "receipt.json"
    final_dir = job_dir / "export"
    staging_dir = job_dir / "staging"

    if receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            receipt = None
        if isinstance(receipt, Mapping) and _receipt_is_reusable(
            receipt,
            state_dir=state_dir,
            request_digest=digest,
        ):
            return {**dict(receipt), "reused": True}

    shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)
    argv = build_dce_argv(request, staging_dir, executable=executable)
    result = runner.run(argv, cwd=job_dir)

    if result.returncode != 0:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise DceExportError(
            f"DiscordChatExporter failed with exit code {result.returncode}",
            result=result,
        )

    outputs = _discover_outputs(staging_dir, request)
    if not outputs:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise DceExportError(
            f"DiscordChatExporter produced no {_data_suffix(request)} export files",
            result=result,
        )

    shutil.rmtree(final_dir, ignore_errors=True)
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staging_dir, final_dir)

    committed_outputs = _discover_outputs(final_dir, request)
    output_rows = [
        {
            "path": str(path.relative_to(state_dir)),
            "sha256": _sha256_file(path),
            "sizeBytes": path.stat().st_size,
        }
        for path in committed_outputs
    ]
    receipt = {
        "schemaVersion": 1,
        "kind": "ordivon.discord.dce-historical-export-receipt.r2",
        "requestDigest": digest,
        "request": request.to_dict(),
        "exporter": {
            "name": "DiscordChatExporter",
            "releaseVersion": DCE_RELEASE_VERSION,
            "releaseCommit": DCE_RELEASE_COMMIT,
            "currentPrimeCommitAtAudit": DCE_PRIME_COMMIT,
        },
        "argv": build_dce_argv(request, final_dir, executable=executable),
        "outputs": output_rows,
    }
    _atomic_json(receipt_path, receipt)
    return {**receipt, "reused": False}


def _load_request(path: Path) -> DceExportRequest:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("request JSON must be an object")
    return DceExportRequest.from_dict(raw)


def main() -> int:
    parser = argparse.ArgumentParser(description="DiscordChatExporter historical bulk adapter")
    sub = parser.add_subparsers(dest="command", required=True)

    command_parser = sub.add_parser("command", help="render a DCE argv contract")
    command_parser.add_argument("--request", required=True)
    command_parser.add_argument("--output-dir", required=True)
    command_parser.add_argument("--executable", default="DiscordChatExporter.Cli")

    export_parser = sub.add_parser("export", help="run/resume one DCE export job")
    export_parser.add_argument("--request", required=True)
    export_parser.add_argument("--state-dir", required=True)
    export_parser.add_argument("--executable", default="DiscordChatExporter.Cli")

    args = parser.parse_args()
    request = _load_request(Path(args.request))
    if args.command == "command":
        print(
            json.dumps(
                build_dce_argv(
                    request,
                    Path(args.output_dir),
                    executable=args.executable,
                ),
                ensure_ascii=False,
            )
        )
        return 0

    receipt = run_dce_export(
        request,
        state_dir=Path(args.state_dir),
        executable=args.executable,
    )
    print(json.dumps(receipt, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
