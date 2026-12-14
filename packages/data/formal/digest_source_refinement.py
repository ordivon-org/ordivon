"""Exhaust the equality quotient of the admitted Python digest classifier.

Only exact built-in str/None are in scope. The grammar cannot observe strings
except through equality, so renaming distinct present values preserves every
branch and return. The native Python compiler executes the actual source.
"""
import argparse
import ast
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from types import CodeType, FunctionType

NAMES = {"declared", "observed"}
type Pair = tuple[str | None, str | None]
PREFIX = "DIGEST_QUOTIENT:"
CASES: dict[Pair, str] = {
    (None, None): "UNKNOWN",
    (None, ""): "UNKNOWN",
    ("", None): "UNKNOWN",
    ("", ""): "VERIFIED",
    ("", "x"): "FALSIFIED",
}
VERDICTS = frozenset(CASES.values())


class ObservationError(ValueError):
    def __init__(self, reason: str, **details):
        super().__init__(reason)
        self.reason = reason
        self.details = details


def condition(node: ast.expr) -> bool:
    match node:
        case ast.Compare(left=ast.Name(id=l), ops=[ast.Is()], comparators=[ast.Constant(value=None)]):
            return l in NAMES
        case ast.Compare(left=ast.Name(id=l), ops=[ast.Eq()], comparators=[ast.Name(id=r)]):
            return l in NAMES and r in NAMES
        case ast.BoolOp(op=ast.And() | ast.Or(), values=values):
            return all(map(condition, values))
        case ast.UnaryOp(op=ast.Not(), operand=value):
            return condition(value)
        case _:
            return False


def verdict(node: ast.expr | None) -> bool:
    match node:
        case ast.Constant(value=str() as value):
            return value in VERDICTS
        case ast.IfExp(test=test, body=body, orelse=other):
            return condition(test) and verdict(body) and verdict(other)
        case _:
            return False


def suite(nodes: list[ast.stmt]) -> bool:
    return all(
        verdict(n.value) if isinstance(n, ast.Return) else
        condition(n.test) and suite(n.body) and suite(n.orelse) if isinstance(n, ast.If) else
        False for n in nodes
    )


def qualify(source: str) -> dict[Pair, str]:
    module = ast.parse(source)
    functions = [n for n in module.body if isinstance(n, ast.FunctionDef)]
    if len(functions) != 1 or functions[0].name != "digest_verdict":
        raise ValueError("unsupported classifier module")
    fn = functions[0]
    required = [
        ast.dump(n) for n in ast.parse(
            'from __future__ import annotations\nfrom typing import Literal\n'
            'DigestVerdict = Literal["UNKNOWN", "VERIFIED", "FALSIFIED"]'
        ).body
    ]
    preamble = [ast.dump(n) for n in module.body if not (
        isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
        and isinstance(n.value.value, str)
    )]
    signature = ast.parse("def f(declared: str | None, observed: str | None) -> DigestVerdict: ...").body[0]
    if (ast.dump(fn.args) != ast.dump(signature.args)
            or ast.dump(fn.returns) != ast.dump(signature.returns)
            or fn.decorator_list or fn.type_params
            or preamble != required + [ast.dump(fn)]):
        raise ValueError("unsupported classifier boundary")
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    if not suite(body):
        raise ValueError("unsupported equality fragment")

    # Execute only the admitted function's native code object, not module
    # initialization, annotations, imports or arbitrary top-level statements.
    codes = [c for c in compile(module, "<digest-source>", "exec").co_consts
             if isinstance(c, CodeType) and c.co_name == fn.name]
    if len(codes) != 1 or codes[0].co_freevars:
        raise ValueError("unsupported compiled classifier")
    classify = FunctionType(codes[0], {"__builtins__": {}})
    results = {}
    for (declared, observed), expected in CASES.items():
        result = classify(declared, observed)
        if result != expected:
            raise ObservationError(
                "python_disagreement",
                inputs=(declared, observed),
                expected=expected,
                python=result,
            )
        results[declared, observed] = result
    return results


def parse_model_verdicts(stdout: str) -> dict[Pair, str]:
    """Require one Lean observation per actual input, irrespective of print order."""
    rows = {}
    for number, line in enumerate(stdout.splitlines(), 1):
        if not line.startswith(PREFIX):
            continue
        try:
            row = json.loads(line.removeprefix(PREFIX))
        except json.JSONDecodeError as exc:
            raise ObservationError("invalid_observation", line=number) from exc
        match row:
            case [str() | None, str() | None, str() as value] if value in VERDICTS:
                key = row[0], row[1]
            case _:
                raise ObservationError("invalid_observation", line=number)
        if key not in CASES:
            raise ObservationError("unexpected_input", line=number, inputs=key)
        if key in rows:
            reason = "duplicate_input" if rows[key] == value else "conflicting_input"
            raise ObservationError(reason, line=number, inputs=key)
        rows[key] = value
    if missing := [key for key in CASES if key not in rows]:
        raise ObservationError("missing_input", missing=missing)
    return rows


def model_verdicts(model: str) -> dict[Pair, str]:
    """Lean tags the values it actually classified, not a caller's row number."""

    def term(value: str | None) -> str:
        return "none" if value is None else f"(some {json.dumps(value)})"

    probes = """
def observeDigest (d o : Option String) : IO Unit := do
  let verdict := match OrdivonData.digestVerdict d o with
    | .unknown => "UNKNOWN"
    | .verified => "VERIFIED"
    | .falsified => "FALSIFIED"
  let row := Lean.Json.arr #[Lean.toJson d, Lean.toJson o, Lean.toJson verdict]
  IO.println ("DIGEST_QUOTIENT:" ++ row.compress)
"""
    for declared, observed in CASES:
        probes += f"#eval observeDigest {term(declared)} {term(observed)}\n"
    with tempfile.TemporaryDirectory(prefix="data-digest-model-") as directory:
        path = Path(directory) / "DataProduct.lean"
        path.write_text("import Lean.Data.Json\n" + model + "\n" + probes, encoding="utf-8")
        result = subprocess.run(
            ["lean", str(path)], capture_output=True, text=True, timeout=60, check=False
        )
    for line in result.stdout.splitlines():
        if not line.startswith(PREFIX):
            print(line, file=sys.stderr)
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")
    result.check_returncode()
    return parse_model_verdicts(result.stdout)


def qualify_model(source: str, model: str) -> dict:
    actual = qualify(source)
    lean = model_verdicts(model)
    cases = []
    for key, result in actual.items():
        if result != lean[key]:
            raise ObservationError("model_disagreement", inputs=key, python=result, lean=lean[key])
        cases.append(
            {
                "declared": key[0],
                "observed": key[1],
                "python": result,
                "lean": lean[key],
            }
        )
    # A readback, not a self-issued demand. Consumers independently pin the
    # expected source, execution context and exact sample.
    binding = {
        "owner": "data",
        "operation": "digest-source-refinement",
        "subject": "digest_verdict",
        "source": "sha256:" + hashlib.sha256(source.encode()).hexdigest(),
        "context": f"{sys.platform}:{platform.machine()}:{sys.implementation.name}:{platform.python_version()}",
    }
    sample = {
        "kind": "ordivon.interface-readback",
        "schemaVersion": 1,
        "binding": binding,
        "effects": ["read"],
        "facts": {"digestQuotientAgreement": "supported"},
        "values": {
            "modelSha256": hashlib.sha256(model.encode()).hexdigest(),
            "expectedCount": len(CASES),
            "matchedCount": len(cases),
            "cases": cases,
            "scope": "exact built-in str/None equality quotient; not physical digest verification",
        },
    }
    wire = json.dumps(sample, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    binding["sample"] = "sha256:" + hashlib.sha256(wire.encode()).hexdigest()
    return sample


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-model", action="store_true")
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        source = (root / "src/ordivon_data/verification.py").read_bytes().decode("utf-8")
        if not args.check_model:
            qualify(source)
            print("digest source refinement: all five equality quotient classes qualified")
            return 0
        model = (root / "formal/DataProduct.lean").read_bytes().decode("utf-8")
        report = qualify_model(source, model)
    except ObservationError as exc:
        print(json.dumps({"error": exc.reason, "expectedCount": len(CASES), **exc.details}))
        return 2
    except (ValueError, SyntaxError, subprocess.SubprocessError, OSError) as exc:
        print(
            json.dumps(
                {
                    "error": type(exc).__name__,
                    "detail": str(exc),
                    "expectedCount": len(CASES),
                }
            )
        )
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
