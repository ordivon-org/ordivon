from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Annotated, Literal, TypedDict, get_args

from ordivon_capital.research.paper_hourly_policy import HOUR_MS
from ordivon_capital.trading.usdm_protocol import require

MAX_HOURS = 168
MAX_STEP = 24
MAX_CODE = 32


@dataclass(frozen=True)
class _Range:
    lower: int
    upper: int | None = None

    def __get_pydantic_core_schema__(self, source_type, handler):
        from pydantic import Field

        constraint = (
            Field(strict=True, ge=self.lower, le=self.upper)
            if source_type is int
            else Field(strict=True, min_length=self.lower, max_length=self.upper)
        )
        return handler.generate_schema(Annotated[source_type, constraint])


CompareOp = Literal["ABOVE", "BELOW", "BREAK_HIGH", "BREAK_LOW"]
ZOp = Literal["Z_ABOVE", "Z_BELOW"]
LogicOp = Literal["NOT", "AND", "OR"]


class Comparison(TypedDict):
    op: CompareOp
    hours: Annotated[int, _Range(1, MAX_HOURS)]


class Deviation(TypedDict):
    op: ZOp
    hours: Annotated[int, _Range(2, MAX_HOURS)]
    sigma: Annotated[int, _Range(1)]


class Logic(TypedDict):
    op: LogicOp


Instruction = Comparison | Deviation | Logic
Expr = Annotated[list[Instruction], _Range(1, MAX_CODE)]


class Program(TypedDict):
    version: Literal[1]
    rebalanceHours: Annotated[int, _Range(1, MAX_STEP)]
    long: Expr
    short: Expr
    conflict: Literal["FLAT"]
    neutral: Literal["FLAT", "HOLD"]


for _record in (Comparison, Deviation, Logic, Program):
    _record.__pydantic_config__ = {"extra": "forbid", "strict": True}


def _expression(code) -> Expr:
    require(type(code) is list and 1 <= len(code) <= MAX_CODE, "INVALID_PROGRAM_LENGTH")
    depth = 0
    result = []
    for inst in code:
        require(type(inst) is dict and type(inst.get("op")) is str, "INVALID_PROGRAM_INSTRUCTION")
        op = inst["op"]
        if op in get_args(LogicOp):
            require(inst.keys() == Logic.__required_keys__, "INVALID_PROGRAM_OPERANDS")
            arity = 1 if op == "NOT" else 2
            require(depth >= arity, "PROGRAM_STACK_UNDERFLOW")
            depth += 1 - arity
            result.append(Logic(op=op))
            continue
        z = op in get_args(ZOp)
        require(z or op in get_args(CompareOp), "UNKNOWN_PROGRAM_OPCODE")
        require(
            inst.keys() == (Deviation if z else Comparison).__required_keys__,
            "INVALID_PROGRAM_OPERANDS",
        )
        h = inst["hours"]
        require(type(h) is int and (2 if z else 1) <= h <= MAX_HOURS, "INVALID_PROGRAM_WINDOW")
        if z:
            sigma = inst["sigma"]
            require(type(sigma) is int and sigma >= 1, "INVALID_PROGRAM_SIGMA")
            result.append(Deviation(op=op, hours=h, sigma=sigma))
        else:
            result.append(Comparison(op=op, hours=h))
        depth += 1
    require(depth == 1, "PROGRAM_STACK_REMAINDER")
    return result


def normalize(program: dict) -> Program:
    require(
        type(program) is dict and program.keys() == Program.__required_keys__,
        "INVALID_PROGRAM_SHAPE",
    )
    require(type(program["version"]) is int and program["version"] == 1, "INVALID_PROGRAM_VERSION")
    step = program["rebalanceHours"]
    require(type(step) is int and 1 <= step <= MAX_STEP, "INVALID_PROGRAM_STEP")
    require(
        type(program["conflict"]) is str and program["conflict"] == "FLAT",
        "INVALID_PROGRAM_CONFLICT",
    )
    neutral = program["neutral"]
    require(type(neutral) is str and neutral in ("FLAT", "HOLD"), "INVALID_PROGRAM_NEUTRAL")
    return Program(
        version=1,
        rebalanceHours=step,
        long=_expression(program["long"]),
        short=_expression(program["short"]),
        conflict="FLAT",
        neutral=neutral,
    )


def _warmup(p: Program) -> int:
    return max(
        instr["hours"] - ("sigma" in instr)
        for side in ("long", "short")
        for instr in p[side]
        if "hours" in instr
    )


def warmup(program: dict) -> int:
    return _warmup(normalize(program))


def _predicate(inst, prices, sums, squares):
    h = inst["hours"]
    px = prices[-1]
    op = inst["op"]
    if op == "ABOVE":
        return px > prices[-1 - h]
    if op == "BELOW":
        return px < prices[-1 - h]
    if op == "BREAK_HIGH":
        return px > max(prices[-h - 1 : -1])
    if op == "BREAK_LOW":
        return px < min(prices[-h - 1 : -1])
    # Center first, compare signed squares over population moments. No sqrt rounding.
    sigma = inst["sigma"]
    if sigma * sigma >= h - 1:
        return False
    partial = sums[-1] - sums[-1 - h]
    delta = h * Fraction(px) - partial
    if not (delta > 0 if op == "Z_ABOVE" else delta < 0):
        return False
    variance = h * (squares[-1] - squares[-1 - h]) - partial * partial
    return delta * delta > sigma * sigma * variance


def _evaluate(code, prices, sums, squares):
    stack = []
    for inst in code:
        op = inst["op"]
        if op == "NOT":
            stack[-1] = not stack[-1]
        elif op in ("AND", "OR"):
            right = stack.pop()
            stack[-1] = (stack[-1] and right) if op == "AND" else (stack[-1] or right)
        else:
            stack.append(_predicate(inst, prices, sums, squares))
    return stack[0]


def targets(program: dict, rows) -> list[int]:
    p = normalize(program)
    first = _warmup(p)
    moments = any("sigma" in k for k in p["long"] + p["short"])
    prices = []
    sums, squares = [Fraction(0)], [Fraction(0)]
    last = None
    position = 0
    result = []
    for i, row in enumerate(rows):
        require(isinstance(row, (list, tuple)) and len(row) == 4, "INVALID_PROGRAM_BAR")
        ts, _, close, _ = row
        require(
            type(ts) is int
            and ts >= 0
            and ts % HOUR_MS == 0
            and (last is None or ts == last + HOUR_MS),
            "PROGRAM_HOURLY_GAP",
        )
        last = ts
        require(type(close) is str, "INVALID_PROGRAM_PRICE")
        try:
            value = Decimal(close)
        except InvalidOperation:
            raise ValueError("INVALID_PROGRAM_PRICE") from None
        require(value.is_finite() and value > 0, "INVALID_PROGRAM_PRICE")
        prices.append(value)
        if moments:
            current = Fraction(value)
            sums.append(sums[-1] + current)
            squares.append(squares[-1] + current * current)
        if i >= first and (i + 1) % p["rebalanceHours"] == 0:
            long = _evaluate(p["long"], prices, sums, squares)
            short = _evaluate(p["short"], prices, sums, squares)
            if long or short or p["neutral"] == "FLAT":
                position = int(long) - int(short)
        result.append(position)
    return result
