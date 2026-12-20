"""V2.9 month-local recovery signals. No execution marks enter the decisions."""

from math import fsum, isfinite


def _above(tape, dates):
    values = [tape[day][1] for day in dates]
    if not all(isfinite(v) and v > 0 for v in values):
        raise ValueError("Expected valid adjusted closes")
    return values[-1] > fsum(values) / len(values) + 1e-12


def signals(tapes, sessions, first, stop, members):
    """First and stop are positions of the entry and last close of this month.

    Only closes after the reserve has been created count toward confirmation.
    A month end is always handled by the next regular allocation.
    """
    if (
        first < 19
        or first > stop
        or stop >= len(sessions)
        or any(sessions[j - 1] >= sessions[j] for j in range(first - 18, stop + 1))
        or sessions[first][:7] != sessions[stop][:7]
        or not members
        or len(set(members)) != len(members)
        or "SPY.US" in members
    ):
        raise ValueError("Incomplete calendar or recovery pool")
    streak = {10: 0, 20: 0}
    events = []
    for i in range(first, stop):
        record = {"asof": sessions[i], "entry": sessions[i + 1]}
        for span, cut in ((10, 0.50), (20, 0.60)):
            days = sessions[i - span + 1 : i + 1]
            index = _above(tapes["SPY.US"], days)
            breadth = sum(_above(tapes[s], days) for s in members) / len(members)
            streak[span] = streak[span] + 1 if index and breadth >= cut else 0
            record.update(
                {
                    f"spy{span}": index,
                    f"breadth{span}": breadth,
                    f"streak{span}": streak[span],
                }
            )
        if streak[20 if events else 10] >= 2:
            events.append({**record, "stage": len(events) + 1})
            if len(events) == 2:
                break
    return events


def release(weights, opening_relatives, stage, fee):
    """Convert a fixed cash order to the simulator's post-trade weights.

    Mark the original positions at this open. Unit proportions are unchanged
    by the first buy. Stage two spends all remaining cash, so only the drifted
    stock proportions matter then. No return is used to select the order.
    """
    if (
        not weights
        or set(weights) != set(opening_relatives)
        or not all(isfinite(r) and r > 0 for r in opening_relatives.values())
        or not all(isfinite(v) and v > 0 for v in weights.values())
        or abs(fsum(weights.values()) - 0.90) > 1e-10
        or type(stage) is not int
        or stage not in (1, 2)
        or not 0 <= fee < 1
    ):
        raise ValueError("Invalid defensive basket, price, fee or stage")
    marks = {s: v * opening_relatives[s] for s, v in weights.items()}
    stocks = fsum(marks.values())
    gross = 1.0
    if stage == 1:
        remaining = (1 - fsum(weights.values())) / 2
        after = stocks + remaining / (1 + fee)
        gross = after / (after + remaining)
    return {s: gross * v / stocks for s, v in marks.items()}
