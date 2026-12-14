"""Interpret archived Nautilus events without an execution client."""


def standing_from_events(events: list[str]) -> str:
    facts = set(events)
    if "event=OrderFilled" in facts:
        if "event=OrderCanceled" in facts:
            return "PARTIAL_EXECUTION_CANCELED"
        return "FILLED_DURING_SMOKE"
    if "event=OrderCanceled" in facts:
        return "SUBMITTED_AND_CANCELED"
    if "event=OrderRejected" in facts:
        return "REJECTED_BY_VENUE"
    if "event=OrderAccepted" in facts:
        return "SUBMITTED_CANCEL_UNCONFIRMED"
    if "event=OrderSubmitted" in facts or any(x.startswith("client_order_id=") for x in facts):
        return "UNKNOWN"
    return "NOT_SUBMITTED"
