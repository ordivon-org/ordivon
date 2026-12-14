"""Durable hourly signal cursor, using the existing spot Paper signal policy."""

import json

from ordivon_capital.applications.paper_hourly_history import catch_up, replay_policy


class SignalHistory:
    def __init__(self, journal, *, signed=False):
        self.journal = journal
        rows = journal.rows()
        self.state = replay_policy(rows, signed=signed)
        self.targets = {}
        for _, _, _, raw, _ in rows:
            document = json.loads(raw)
            self.targets[document["close_ms"]] = document["state"]["target"]

    def advance(self, now, page):
        def commit(close, price, state, reason):
            self.journal.append(
                f"bar:{close}",
                {
                    "kind": "closed_hour",
                    "close_ms": close,
                    "price": str(price),
                    "state": state.document(),
                    "reason": reason,
                },
            )
            self.targets[close] = state.target

        self.state = catch_up(self.state, now, page, commit)
