from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .production_source_io import claims_source_path, local_source_path, read_bound_object
from .production_validation import _validate_cognition_record, _validate_production_semantics
from .runtime_receipt_validation import _validate_receipt_envelope, _validate_runtime_receipt
from .timed_text import iter_cues

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIRECTORY = Path(__file__).resolve().parent / "schemas"
if not SCHEMA_DIRECTORY.is_dir():
    SCHEMA_DIRECTORY = ROOT / "schemas"

DOCUMENT_SCHEMAS = {
    "production.json": "production.schema.json",
    "claims.json": "claims.schema.json",
}
RUNTIME_RECEIPT_KIND = "ordivon-runtime-demo-receipt"


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path}: root must be an object")
    return value


def _validator(schema_name: str) -> Draft202012Validator:
    schema = _load(SCHEMA_DIRECTORY / schema_name)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _declared_local_file(
    root: Path, relative: str, role: str, errors: list[str]
) -> Path | None:
    try:
        path = local_source_path(root, relative)
        if not path.is_file():
            raise ValueError("declared source is not an accessible regular file")
    except (OSError, ValueError, TypeError) as exc:
        errors.append(f"{root}: invalid {role} source {relative!r}: {exc}")
        return None
    return path


def _read_document(path: Path, errors: list[str]) -> dict[str, Any] | None:
    try:
        value, _ = read_bound_object(path)
    except (OSError, ValueError, TypeError) as exc:
        errors.append(f"{path}: invalid production document: {exc}")
        return None
    return value


def validate_repository(media_root: Path | None = None) -> list[str]:
    """Validate an explicit Media corpus with the installed model implementation."""
    media_root = ROOT if media_root is None else media_root.resolve()
    production_directory_root = media_root / "productions"
    if not production_directory_root.is_dir():
        return [f"{production_directory_root}: production source directory is missing; select the Media source tree"]
    errors: list[str] = []
    validators = {name: _validator(schema) for name, schema in DOCUMENT_SCHEMAS.items()}
    timed_text_validator = _validator("timed-text.schema.json")
    receipt_validator = _validator("runtime-demo-receipt.schema.json")

    for production_directory in sorted(path for path in production_directory_root.iterdir() if path.is_dir()):
        documents: dict[str, dict[str, Any]] = {}
        for document_name, validator in validators.items():
            if document_name == "claims.json":
                try:
                    path = claims_source_path(production_directory, documents.get("production.json", {}))
                except (TypeError, ValueError) as exc:
                    errors.append(f"{production_directory}: invalid claims source: {exc}")
                    continue
            else:
                path = production_directory / document_name
            if not path.is_file():
                errors.append(f"{path}: required production document is missing")
                continue
            document = _read_document(path, errors)
            if document is None:
                continue
            documents[document_name] = document
            for error in sorted(validator.iter_errors(document), key=lambda item: list(item.path)):
                location = "/".join(str(part) for part in error.path)
                errors.append(f"{path}:{location}: {error.message}")

        production = documents.get("production.json")
        assets: dict[str, Any] | None = None
        if isinstance(production, dict):
            sources = production.get("sources", {})
            asset_reference = sources.get("assets") if isinstance(sources, dict) else None
            if isinstance(asset_reference, str):
                asset_path = _declared_local_file(production_directory, asset_reference, "assets", errors)
                if asset_path is not None:
                    assets = _read_document(asset_path, errors)
                if assets is not None:
                    asset_validator = _validator("asset.schema.json")
                    for error in sorted(asset_validator.iter_errors(assets), key=lambda item: list(item.path)):
                        location = "/".join(str(part) for part in error.path)
                        errors.append(f"{asset_path}:{location}: {error.message}")

        if set(documents) == set(DOCUMENT_SCHEMAS) and isinstance(production, dict):
            errors.extend(
                _validate_production_semantics(
                    production_directory / "production.json",
                    production,
                    documents["claims.json"],
                    assets,
                    media_root=media_root,
                )
            )

        timed_text_directory = production_directory / "timed-text"
        if timed_text_directory.is_dir():
            for path in sorted(timed_text_directory.glob("*.json")):
                document = _read_document(path, errors)
                if document is None:
                    continue
                for error in sorted(timed_text_validator.iter_errors(document), key=lambda item: list(item.path)):
                    location = "/".join(str(part) for part in error.path)
                    errors.append(f"{path}:{location}: {error.message}")
                try:
                    tuple(iter_cues(document))
                except ValueError as error:
                    errors.append(f"{path}:semantic: {error}")

        if isinstance(production, dict):
            sources = production.get("sources", {})
            cognition_path = sources.get("cognition") if isinstance(sources, dict) else None
            if isinstance(cognition_path, str):
                selected = _declared_local_file(production_directory, cognition_path, "cognition", errors)
                if selected is not None:
                    try:
                        errors.extend(_validate_cognition_record(selected))
                    except (OSError, UnicodeError) as exc:
                        errors.append(f"{selected}: invalid cognition document: {exc}")
            receipt_paths = sources.get("receipts", []) if isinstance(sources, dict) else []
            for relative_path in receipt_paths if isinstance(receipt_paths, list) else ():
                if not isinstance(relative_path, str):
                    continue
                path = _declared_local_file(production_directory, relative_path, "receipt", errors)
                if path is None:
                    continue
                receipt = _read_document(path, errors)
                if receipt is None:
                    continue
                errors.extend(_validate_receipt_envelope(path, receipt))
                if receipt.get("kind") == RUNTIME_RECEIPT_KIND:
                    schema_errors = sorted(receipt_validator.iter_errors(receipt), key=lambda item: list(item.path))
                    for error in schema_errors:
                        location = "/".join(str(part) for part in error.path)
                        errors.append(f"{path}:{location}: {error.message}")
                    if not schema_errors:
                        errors.extend(_validate_runtime_receipt(path, receipt))
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Media production models")
    parser.add_argument("--media-root", type=Path, help="Media corpus directory containing productions")
    args = parser.parse_args()
    errors = validate_repository(args.media_root)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        raise SystemExit(1)
    print("Studio production models are valid.")


if __name__ == "__main__":
    main()
