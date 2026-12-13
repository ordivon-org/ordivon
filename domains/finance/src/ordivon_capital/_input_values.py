from decimal import Decimal, InvalidOperation
from typing import Any


def finite_decimal(value: Any, label: str, error: type[ValueError]) -> Decimal:
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise error(f"invalid decimal for {label}") from exc
    if not out.is_finite():
        raise error(f"non-finite decimal for {label}")
    return out


def unique_json_pairs(pairs: list[tuple[str, Any]], error: type[ValueError], message: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise error(message)
        result[key] = value
    return result
