"""Exhaust the equality quotient of the admitted Python digest classifier.

Only exact built-in str/None are in scope. The grammar cannot observe strings
except through equality, so renaming distinct present values preserves every
branch and return. The native Python compiler executes the actual source.
"""
import ast
from pathlib import Path
from types import CodeType, FunctionType

NAMES = {"declared", "observed"}
VERDICTS = {"UNKNOWN", "VERIFIED", "FALSIFIED"}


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


def qualify(source: str) -> None:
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
    for declared, observed, expected in (
        (None, None, "UNKNOWN"), (None, "", "UNKNOWN"), ("", None, "UNKNOWN"),
        ("", "", "VERIFIED"), ("", "x", "FALSIFIED"),
    ):
        if classify(declared, observed) != expected:
            raise ValueError(f"digest quotient counterexample: {declared!r}, {observed!r}")


if __name__ == "__main__":
    qualify((Path(__file__).resolve().parents[1] / "src/ordivon_data/verification.py").read_text())
    print("digest source refinement: all five equality quotient classes qualified")
