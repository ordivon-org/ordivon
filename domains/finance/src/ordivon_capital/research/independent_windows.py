from typing import Literal, TypedDict

from ordivon_capital.research import strategy_oracle
from ordivon_capital.research.perp_experiment import HOUR_MS, digest
from ordivon_capital.trading.usdm_protocol import require


class Attestation(TypedDict):
    matched: Literal[True]
    scope: Literal["FULL", "FROZEN_MODEL"]
    windows: dict[str, str]
    digest: str


def check(spec, panel, metrics, model):
    end = metrics["endMs"] + 1
    prefix = {s: [r for r in rows if r[0] + HOUR_MS <= end] for s, rows in panel.items()}
    result = strategy_oracle.verify(spec, prefix, metrics, model)
    require(
        result["matched"] is True
        and result["scope"] in ("FULL", "FROZEN_MODEL")
        and result["digest"],
        "INDEPENDENT_VERIFICATION_FAILED",
    )
    return result


def attest(rows) -> Attestation:
    require(len(rows) >= 4, "TEST_REQUIRED")
    data = [event["data"] for _, _, event in rows]
    spec = data[0]
    panel = {s: list(series) for s, series in data[1]["panel"].items()}
    windows = {}
    scopes = set()
    trace = []
    for i, record in enumerate(data[2:], 2):
        if i >= 4 and "forward" not in record:
            continue
        if i >= 5:
            for s in panel:
                panel[s].extend(record["forward"][s])
        name = {2: "validation", 3: "historicalOOS"}.get(i, "forwardPaper")
        result = check(spec, panel, record["metrics"], data[2]["model"])
        scopes.add(result["scope"])
        windows[name] = result["digest"]
        trace.append([rows[i][1], name, result])
    require(len(scopes) == 1, "INDEPENDENT_SCOPE_CHANGED")
    return Attestation(
        matched=True,
        scope=scopes.pop(),
        windows=windows,
        digest=digest([rows[0][2]["experiment"], rows[-1][1], trace]),
    )
