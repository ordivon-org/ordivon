"""Qualify the digest classifier's pure equality-only Python fragment.

The carrier is exact built-in str or None, not arbitrary Python objects.
Equality on digest values is abstracted by an uninterpreted SMT sort.
Unsupported syntax is not a proof. No implementation or result is cached.
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = {"declared", "observed"}
VERDICTS = {"UNKNOWN", "VERIFIED", "FALSIFIED"}
PRELUDE = """(declare-sort Digest 0)
(declare-datatypes ((OptionalDigest 0)) (((missing) (present (value Digest)))))
(declare-datatypes ((Verdict 0)) (((UNKNOWN) (VERIFIED) (FALSIFIED))))
(declare-const declared OptionalDigest)
(declare-const observed OptionalDigest)
"""
MISSING = "(or (= declared missing) (= observed missing))"
EQUAL = "(= declared observed)"


def term(node: ast.expr) -> str:
    match node:
        case ast.Name(id=name) if name in NAMES:
            return name
        case ast.Constant(value=None):
            return "missing"
        case ast.Constant(value=str() as value) if value in VERDICTS:
            return value
        case ast.Compare(left=left, ops=[ast.Is()], comparators=[ast.Constant(value=None)]):
            if not isinstance(left, ast.Name) or left.id not in NAMES:
                raise ValueError("unsupported identity comparison")
            return f"(= {term(left)} missing)"
        case ast.Compare(left=ast.Name(id=l), ops=[ast.Eq()], comparators=[ast.Name(id=r)]) if l in NAMES and r in NAMES:
            return f"(= {l} {r})"
        case ast.BoolOp(op=ast.Or(), values=values):
            return "(or " + " ".join(map(term, values)) + ")"
        case ast.BoolOp(op=ast.And(), values=values):
            return "(and " + " ".join(map(term, values)) + ")"
        case ast.IfExp(test=test, body=body, orelse=other):
            return f"(ite {term(test)} {term(body)} {term(other)})"
        case _:
            raise ValueError(f"unsupported expression: {ast.dump(node)}")


def result(statements: list[ast.stmt]) -> str:
    match statements:
        case [ast.Return(value=ast.expr() as value)]:
            return term(value)
        case [ast.If(test=test, body=body, orelse=[]), *rest] if rest:
            return f"(ite {term(test)} {result(body)} {result(rest)})"
        case [ast.If(test=test, body=body, orelse=other)] if other:
            return f"(ite {term(test)} {result(body)} {result(other)})"
        case _:
            raise ValueError("unsupported control flow")


def source_expression(source: str) -> str:
    module = ast.parse(source)
    functions = [n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == "digest_verdict"]
    if len(functions) != 1:
        raise ValueError("expected exactly one digest classifier")
    fn = functions[0]
    # The admitted module must not redefine the classifier after its definition.
    preamble = [
        n for n in module.body if n is not fn
        and not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
                 and isinstance(n.value.value, str))
    ]
    allowed = (
        ast.parse("from __future__ import annotations").body
        + ast.parse('from typing import Literal\nDigestVerdict = Literal["UNKNOWN", "VERIFIED", "FALSIFIED"]').body
    )
    if any(not any(ast.dump(n) == ast.dump(a) for a in allowed) for n in preamble):
        raise ValueError("unsupported module-level statement")
    args = fn.args
    if ([a.arg for a in args.args] != ["declared", "observed"] or args.posonlyargs
            or args.kwonlyargs or args.vararg or args.kwarg or args.defaults or fn.decorator_list):
        raise ValueError("unsupported classifier signature")
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    return result(body)


def proof_script(expression: str) -> str:
    # Three independent partition obligations; the Verdict datatype enforces
    # the former fourth obligation (legal output domain).
    obligations = (
        f"(= (= actual UNKNOWN) {MISSING})",
        f"(= (= actual VERIFIED) (and (not {MISSING}) {EQUAL}))",
        f"(= (= actual FALSIFIED) (and (not {MISSING}) (not {EQUAL})))",
    )
    return PRELUDE + f"(define-fun actual () Verdict {expression})\n" + "".join(
        f"(push)\n(assert (not {p}))\n(check-sat)\n(pop)\n" for p in obligations
    )


def solve(source: str) -> list[str]:
    script = proof_script(source_expression(source))
    check = subprocess.run(
        ["mise", "exec", "--", "z3", "-in"],
        cwd=ROOT.parents[1] / "tools/formal",
        input=script, text=True, capture_output=True, check=True,
    )
    if check.stderr:
        raise RuntimeError(check.stderr)
    return check.stdout.splitlines()


if __name__ == "__main__":
    outcomes = solve((ROOT / "src/ordivon_data/verification.py").read_text())
    if outcomes != ["unsat"] * 3:
        raise SystemExit(f"digest source refinement not established: {outcomes}")
    print("digest source refinement: three universal equality-fragment obligations UNSAT")
