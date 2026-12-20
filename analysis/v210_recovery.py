"""Delayed second cash release. Every signal uses completed closes only."""

from math import fsum, isfinite

from analysis.v29_recovery import _above

RULES = ("original", "first_only", "wait", "rising", "confirmed")


def calendars(tapes, sessions, first, stop, members, original):
    """The V2.9 first buy is fixed. Recheck each later close up to month end.

    'original' is used only as a validation path. Its second trigger cannot
    select or suppress any candidate trade. The four new paths can be replayed
    directly from the first fill and the current prefix of price history.
    """
    if not original:
        return {rule: [] for rule in RULES}
    if (
        not members
        or len(set(members)) != len(members)
        or "SPY.US" in members
        or not 24 <= first < stop < len(sessions)
        or sessions[first][:7] != sessions[stop][:7]
        or any(sessions[i - 1] >= sessions[i] for i in range(first - 23, stop + 1))
    ):
        raise ValueError("Unexpected recovery dates or pool")
    buy = original[0]
    entry = sessions.index(buy["entry"], first, stop + 1)
    if entry < first + 2 or sessions[entry - 1] != buy["asof"] or buy["stage"] != 1:
        raise ValueError("Invalid first fill")
    paths = {rule: [buy] for rule in RULES}
    spy = tapes["SPY.US"]
    streak = 0
    for i in range(entry - 1, stop):
        window = sessions[i - 19 : i + 1]
        breadth = sum(_above(tapes[s], window) for s in members) / len(members)
        healthy = _above(spy, window) and breadth >= 0.60
        streak = streak + 1 if healthy else 0
        if i < entry or streak < 2:
            continue
        # MA20(t) - MA20(t-5) cancels the 15 shared closes.
        old = [spy[d][1] for d in sessions[i - 24 : i - 19]]
        if not all(isfinite(x) and x > 0 for x in old):
            raise ValueError("Invalid earlier index close")
        slope = (fsum(spy[d][1] for d in window[-5:]) - fsum(old)) / 20
        waited = i - entry + 1
        for rule, passed in (
            ("original", True),
            ("wait", waited >= 5),
            ("rising", slope > 1e-12),
            ("confirmed", waited >= 5 and slope > 1e-12),
        ):
            if passed and len(paths[rule]) == 1:
                paths[rule].append(
                    {
                        "stage": 2,
                        "asof": sessions[i],
                        "entry": sessions[i + 1],
                        "held_sessions": waited,
                        "ma20_change": slope,
                        "breadth20": breadth,
                        "streak20": streak,
                    }
                )
    if [(x["asof"], x["entry"], x["stage"]) for x in original] != [
        (x["asof"], x["entry"], x["stage"]) for x in paths["original"]
    ]:
        raise ValueError("V2.9 confirmation dates changed")
    return paths
