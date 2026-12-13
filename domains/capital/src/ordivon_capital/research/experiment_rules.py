"""Finite decision program shared by discovery and historical adjudication."""

from decimal import Decimal
from typing import Literal, TypedDict

Left = Literal["VALIDATION_NET", "OOS_CHANGES", "OOS_NET", "OOS_STRESSED_NET"]
Right = Literal["ZERO", "OOS_HOLD_NET", "OOS_DIRECTIONAL_NET"]
Reason = Literal[
    "VALIDATION_NONPOSITIVE",
    "NO_TRADES",
    "NET_NONPOSITIVE",
    "DOUBLE_COST_FAILURE",
    "HOLD_NOT_BEATEN",
    "BELOW_DIRECTIONAL",
]


class Gate(TypedDict):
    left: Left
    operator: Literal["GT", "GE"]
    right: Right
    failure: Reason


GATES = (
    Gate(left="VALIDATION_NET", operator="GT", right="ZERO", failure="VALIDATION_NONPOSITIVE"),
    Gate(left="OOS_CHANGES", operator="GT", right="ZERO", failure="NO_TRADES"),
    Gate(left="OOS_NET", operator="GT", right="ZERO", failure="NET_NONPOSITIVE"),
    Gate(left="OOS_STRESSED_NET", operator="GT", right="ZERO", failure="DOUBLE_COST_FAILURE"),
    Gate(left="OOS_NET", operator="GT", right="OOS_HOLD_NET", failure="HOLD_NOT_BEATEN"),
    Gate(left="OOS_NET", operator="GE", right="OOS_DIRECTIONAL_NET", failure="BELOW_DIRECTIONAL"),
)


def failures(validation, test):
    candidate = test["candidate"]
    values = {
        "VALIDATION_NET": Decimal(validation["candidate"]["netUSDT"]),
        "OOS_CHANGES": Decimal(candidate["trades"]),
        "OOS_NET": Decimal(candidate["netUSDT"]),
        "OOS_STRESSED_NET": Decimal(candidate["stressedNetUSDT"]),
        "ZERO": Decimal(0),
        "OOS_HOLD_NET": Decimal(test["hold"]["netUSDT"]),
        "OOS_DIRECTIONAL_NET": Decimal(test["directional"]["netUSDT"]),
    }
    reasons = []
    for gate in GATES:
        left, right = values[gate["left"]], values[gate["right"]]
        if left < right or (left == right and gate["operator"] == "GT"):
            reasons.append(gate["failure"])
    return reasons


REBALANCE_HOURS = 6
CHANNEL_ENTRY = 72
CHANNEL_EXIT = 24
REVERSAL_WINDOW = 24
REVERSAL_SIGMA = 2
SIGNAL_LAG = 2
CLIP_MULTIPLIER = 2
