"""Resume all due precommitted forward panels. No account, broker, or review capability."""

import json
import os
import re
from pathlib import Path

import psycopg

from ordivon_capital.applications.research_lab import execute
from ordivon_capital.research.perp_experiment import Action, Phase
from ordivon_capital.trading.usdm_protocol import require


def sweep(db, revision):
    heads = db.execute("""SELECT experiment,receipt FROM
          (SELECT DISTINCT ON (experiment) experiment,receipt,body->>'phase' AS phase
           FROM public.research_events ORDER BY experiment,seq DESC) h
          WHERE phase='PAPER' ORDER BY experiment""").fetchall()
    results = []
    for experiment, receipt in heads:
        try:
            with db.transaction():
                db.execute("SET LOCAL lock_timeout='5s'")
                status = execute(
                    db,
                    "advance",
                    dict(experiment=experiment, expected=receipt, action=Action.OBSERVE_PAPER),
                    revision,
                )
                results.append(
                    {
                        k: status.get(k)
                        for k in (
                            "experiment",
                            "phase",
                            "paperDays",
                            "receipt",
                            "nextObservationMs",
                            "reasons",
                        )
                    }
                )
        except Exception as exc:
            reason = (
                str(exc)
                if isinstance(exc, ValueError) and re.fullmatch("[A-Z_]{3,64}", str(exc))
                else type(exc).__name__
            )
            results.append(dict(experiment=experiment, phase=Phase.PAPER, error=reason))
    return results


if __name__ == "__main__":
    revision = (Path(__file__).resolve().parents[1] / "REVISION").read_text().strip()
    with psycopg.connect(
        os.environ["ORDIVON_RESEARCH_DSN"], autocommit=True, connect_timeout=3
    ) as db:
        require(
            db.info.dbname == "ordivon_research" and db.info.user == "ordivon_research",
            "WRONG_STORE",
        )
        result = sweep(db, revision)
        print(json.dumps(dict(forward=result, financialWrites=False)))
        raise SystemExit(int(any("error" in row for row in result)))
