"""Cash-flow pricing and independent evidence checks by report vintage."""

import math
from statistics import mean

from analysis.engine import ValuationMetricsCalculator, material_valuation_disagreement
from analysis.longbridge_data import MARKET_CURRENCIES
from harness.valuation_continuity import positive

PREVIOUS = "5.5-cape-risk"
VERSION = "5.6-reported-earnings"
RISK_ONLY = (PREVIOUS, VERSION)


def uses_current_policy(report, row):
    """A version mismatch may never downgrade a new record to legacy validation."""
    return (
        report.get("engine_version") in RISK_ONLY
        or "valuation_policy" in row
        or "earnings_check" in row
    )


def earnings_check(inputs, multiple, price):
    """Use unadjusted reported EPS and the same issuer's historical P/E, never P/S."""
    eps = inputs.get("eps")
    if not positive(eps):
        return {"verified": False, "reason": "已报每股收益非正或缺失"}
    if not multiple or not positive(multiple.get("pe_median")):
        return {"verified": False, "reason": "缺同股历史市盈率"}
    median = multiple.get("pe_median")
    current = multiple.get("pe_current")
    if (
        multiple.get("multiple_family") != "earnings"
        or multiple.get("no_pe_anchor") is not False
        or (multiple.get("core_value_method") or "").split("+")[0]
        != "pe_history_median"
        or not all(map(positive, (current, median, price, eps)))
        or inputs.get("eps_basis") != "four reported quarters"
        or not inputs.get("statement_currency")
        or inputs["statement_currency"] != inputs.get("eps_currency")
    ):
        return {"verified": False, "reason": "缺同股历史市盈率或同币种四季已报盈利"}
    # Accounting bases and corporate actions can make vendor PE unsuitable.
    if not math.isclose(price / eps, current, rel_tol=0.05):
        return {"verified": False, "reason": "已报盈利与行情市盈率偏差超过 5%"}
    value = round(eps * median, 2)
    if not positive(value) or value != multiple.get("layer1_value"):
        return {"verified": False, "reason": "盈利参照与原始倍数不符"}
    return {
        "verified": True,
        "method": "reported_ttm_eps_x_historical_pe",
        "reported_eps": eps,
        "pe_median": median,
        "value": value,
    }


def verified_pricing(row, version):
    """Reconcile the recorded evidence instead of trusting model and family labels."""
    try:
        inputs = row["inputs"]
        dcf, multiple = row["models"]["dcf"], row["models"]["multiple"]
        check = earnings_check(inputs, multiple, row["current_price"])
        if not (
            version == row["valuation_policy"] and version in RISK_ONLY
            and row["pricing_models"] == ["dcf"]
            and row["independent_pricing_families"] == ["cash_flow"]
            and row["core_value_source"] == "dcf"
            and check["verified"]
            and check == row["earnings_check"]
            and inputs["statement_currency"]
            == MARKET_CURRENCIES[row["symbol"].rsplit(".", 1)[-1]]
            and inputs["price_source"] == "regular_session_close"
            and positive(inputs["free_cash_flow"])
            and positive(inputs["shares_outstanding"])
        ):
            return False
        values = [dcf["dcf_value"], check["value"]]
        if not positive(multiple["core_value"]):
            return False
        if version == PREVIOUS:
            values.append(multiple["core_value"])
        if not all(map(positive, values)) or material_valuation_disagreement(values):
            return False
        candidates = row["candidate_values"]
        diag = row["model_diagnostics"]["dcf"]
        band = row["valuation_range"]
        if diag["base_basis"] == "trailing four quarters":
            cash = inputs["free_cash_flow"]
        elif (
            diag["base_basis"]
            == "mean of five consecutive fiscal years including losses"
        ):
            history = inputs["annual_fcf_history"][:5]
            if len(history) != 5 or any(
                item["currency"] != inputs["statement_currency"] for item in history
            ):
                return False
            cash = mean(item["value"] for item in history)
        else:
            return False
        if (
            diag.get("cycle_sensitive")
            or not positive(diag["base_fcf"])
            or cash != diag["base_fcf"]
            or candidates["dcf"] != row["core_value"]
            or candidates["dcf"] != dcf["dcf_value"]
            or candidates["multiple"] != multiple["core_value"]
            or band["weights"] != {"dcf": 1.0}
            or dcf["discount_rate_basis"] != "cost_of_equity"
            or not positive(dcf["cost_of_equity"])
            or abs(diag["growth_rate"]) > 0.20
            or dcf["growth_high_used"] != diag["growth_rate"]
            or dcf["growth_transition_used"] != diag["growth_rate"] / 2
            or dcf["terminal_growth_used"] != 0.025
        ):
            return False
        expected = ValuationMetricsCalculator.calculate_dcf_intrinsic_value(
            diag["base_fcf"],
            inputs["shares_outstanding"],
            growth_rate_high=diag["growth_rate"],
            growth_rate_transition=diag["growth_rate"] / 2,
            wacc=dcf["cost_of_equity"],
        )
        return all(
            positive(expected[key])
            and expected[key] == dcf[key] == band["valuation_" + side]
            for side, key in (
                ("lower", "dcf_lower"),
                ("mid", "dcf_value"),
                ("upper", "dcf_upper"),
            )
        )
    except (KeyError, TypeError, AttributeError, ValueError, ArithmeticError):
        return False
