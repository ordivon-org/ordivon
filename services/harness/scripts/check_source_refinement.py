#!/usr/bin/env python3
"""Check every declared source refinement obligation through CrossHair states."""
from __future__ import annotations

import crosshair.core_and_libs  # noqa: F401 -- register CrossHair's symbolic models
from crosshair.core import MessageType, analyze_function, run_checkables
from crosshair.options import AnalysisKind, AnalysisOptionSet

from ordivon_harness.plugin_gateway_effect import _forward_granted_timeout


def verify_source(function) -> bool:
    options = AnalysisOptionSet(
        analysis_kind=[AnalysisKind.PEP316], per_condition_timeout=20, report_all=True
    )
    obligations = analyze_function(function, options)
    if not obligations:
        print("source refinement: no proof obligations")
        return False
    # Analyze independently: a diagnostic for another obligation must never
    # be merged with or hide this obligation's failure/unknown state.
    confirmed = True
    for obligation in obligations:
        messages = run_checkables([obligation])
        if not messages or any(message.state != MessageType.CONFIRMED for message in messages):
            confirmed = False
        for message in messages:
            print(f"{message.filename}:{message.line}: {message.state.name}: {message.message}")
    return confirmed


def main() -> int:
    return 0 if verify_source(_forward_granted_timeout) else 1


if __name__ == "__main__":
    raise SystemExit(main())
