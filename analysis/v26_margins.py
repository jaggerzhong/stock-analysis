"""Alternative operating-margin assumptions, separate from target construction."""

from math import fsum

from analysis.v26_ceiling import TAX


def margin_bridge(model, path, price, scenario):
    """Hold annual sales, capital turns, terminal growth and dilution fixed.

    Required margins are unbounded algebraic diagnostics. Values above 100%
    mean that changing the margin alone cannot reconcile the assumed path.
    """
    start = model["reported_margin"]
    expected = path[scenario + "_margin"]
    sales = model["annual_sales"]
    steps = path[scenario + "_steps"]
    value = path[scenario + "_value"]
    discount = (1 + model["discount"]) * (1 + model["dilution"])
    coeff = []
    for i, step in enumerate(steps, 1):
        sales *= 1 + step
        coeff.append(sales * (1 - TAX) / model["shares"] / discount**i)
    g = path[scenario + "_terminal_growth"]
    # One point of margin affects projected income and terminal income.
    terminal = coeff[-1] * (1 + g) / (model["discount"] - g)
    required = expected + (price - value) / (fsum(coeff) + terminal)
    spread = start - expected
    fade = fsum(x * spread * (1 - i / len(steps)) for i, x in enumerate(coeff, 1))
    return {
        "required_margin": required,
        "possible_by_margin_alone": 0 <= required <= 1,
        "margin_fade_value": value + fade,
        "hold_then_normalize_value": value + spread * fsum(coeff),
        "terminal_margin": expected,
        "operating_income": sales * expected,
    }


def current_bridges(rows):
    for x in rows:
        m = x["model"]
        for p in m["horizons"].values():
            for case in ("base", "upper"):
                p[case + "_bridge"] = margin_bridge(m, p, x["price"], case)
