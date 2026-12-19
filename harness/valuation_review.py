"""Auditable sensitivities. None of the scenarios are additional pricing votes."""
from statistics import median
import math
import re

from analysis.engine import ValuationMetricsCalculator
from analysis.longbridge_data import number


def quarterly_bridge(payload, latest, inputs, price):
    """Roll one quarter forward. Never annualize a single quarter or fill gaps."""
    data = payload.get('data') or {}
    if not isinstance(data, dict) or data.get('current_period') != 'qf':
        return {'reason': 'quarterly consensus unavailable'}
    currency = inputs.get('statement_currency')
    if not currency or currency != data.get('currency'):
        return {'reason': 'unverified consensus currency'}
    match = re.fullmatch(r'Q([1-4]) (\d{4})', latest or '')
    if not match:
        return {'reason': 'unknown fiscal quarter'}
    end = 4 * int(match[2]) + int(match[1]) - 1
    rows = {}
    for row in data.get('list') or []:
        if not isinstance(row, dict):
            continue
        period = f"Q{row.get('fiscal_period')} {row.get('fiscal_year')}"
        if period in rows:
            return {'reason': 'duplicate consensus period'}
        rows[period] = row.get('details') or []
    periods = [f'Q{i%4+1} {i//4}' for i in range(end-3, end+2)]

    def series(key):
        values = []
        for period in periods:
            fields = [d for d in rows.get(period, []) if isinstance(d, dict) and d.get('key') == key]
            actual = period != periods[-1]
            if len(fields) != 1 or fields[0].get('is_released') is not actual:
                return None
            value = number(fields[0].get('actual' if actual else 'estimate'))
            if value is None:
                return None
            values.append(value)
        return values

    result = dict(source='Longbridge consensus', captured_at=payload.get('captured_at'), currency=currency,
                  actual_periods=periods[1:4], forecast_period=periods[-1], basis='three actuals + one estimate')
    revenue = series('revenue')
    if (revenue and min(revenue) > 0 and inputs.get('revenue') and
            math.isclose(sum(revenue[:4]), inputs['revenue'], rel_tol=.02)):
        result['rolling_revenue'] = sum(revenue[1:])
    eps, normalized = series('eps'), series('normalized_eps')
    if (not eps or not normalized or inputs.get('eps_basis') != 'four reported quarters'
            or number(inputs.get('eps')) is None
            or not math.isclose(sum(eps[:4]), inputs['eps'], rel_tol=.05, abs_tol=.02)):
        result['eps_gap'] = 'missing quarters or provider EPS does not reconcile to reported TTM'
        return result
    result.update(normalized_ttm_eps=round(sum(normalized[:4]), 5),
                  rolling_normalized_eps=round(sum(normalized[1:]), 5), next_normalized_eps=normalized[-1])
    if sum(normalized[1:]) > 0:
        result['rolling_normalized_pe'] = round(price / sum(normalized[1:]), 2)
        result['pe_sensitivity'] = {str(pe): round(sum(normalized[1:])*pe, 2) for pe in (15, 20, 25)}
    return result


def dcf_price(fcf, shares, growth, rate):
    case = ValuationMetricsCalculator.calculate_dcf_intrinsic_value(
        fcf, shares, growth_rate_high=growth, growth_rate_transition=growth/2, wacc=rate)
    return case['dcf_value'] if case else None


def implied_growth(fcf, shares, price, rate):
    """Solve the same 5+5 year path used by the engine, subject to a finite bracket."""
    if not all(number(x) is not None and x > 0 for x in (fcf, shares, price, rate)):
        return None
    lo, hi = -.5, 1.
    low, high = [dcf_price(fcf, shares, g, rate) for g in (lo, hi)]
    if low is None or high is None or not low <= price <= high:
        return None
    for _ in range(36):
        mid = (lo + hi)/2
        if dcf_price(fcf, shares, mid, rate) < price:
            lo = mid
        else:
            hi = mid
    return round((lo + hi)/2, 6)


def issuer_check(config, static):
    aliases = config.get('issuer_aliases') or [config[k] for k in ('name', 'name_en') if config.get(k)]
    if not aliases:
        return None
    def normalize(s):
        return re.sub(r'[\W_]+', '', s.casefold())
    name = static.get('name') or ''
    return dict(provider_name=name, expected=aliases, matched=bool(name) and
                normalize(name) in {normalize(a) for a in aliases})


def review(row, consensus, identity=None):
    inputs = row['inputs']
    diag = row['model_diagnostics'].get('dcf') or {}
    dcf = row['models'].get('dcf') or {}
    price = row['current_price']
    result = dict(diagnostic_only=True)
    if identity:
        result['issuer_check'] = identity
        if not identity['matched']:
            result['hold_reason'] = 'issuer_unverified'
            return result
    bridge = quarterly_bridge(consensus, row['financial_period'], inputs, price)
    result['earnings_bridge'] = bridge
    trailing = inputs.get('free_cash_flow')
    if trailing is not None and trailing <= 0:
        result['hold_reason'] = 'nonpositive_cash_flow'
    if not dcf:
        return result
    fcf, shares = diag.get('base_fcf'), inputs.get('shares_outstanding')
    if not fcf or not shares or min(fcf, shares) <= 0:
        return result
    rate = dcf['cost_of_equity']
    result.update(cost_of_equity=rate, terminal_growth=dcf['terminal_growth_used'],
                  base_basis=diag['base_basis'], implied_growth=implied_growth(fcf, shares, price, rate),
                  growth_sensitivity={str(g): dcf_price(fcf, shares, g, rate) for g in (0, .10, .15, .20)})
    if diag['base_basis'].startswith('mean of five'):
        amounts = [y['value'] for y in inputs['annual_fcf_history'][:5]]
        mid = median(amounts)
        result['cycle'] = dict(median_fcf=mid, median_dcf=dcf_price(mid, shares, 0, rate),
                               trailing_dcf=diag.get('trailing_fcf_scenario'), mean_dcf=dcf['dcf_value'])
        return result
    components = inputs.get('cash_components') or {}
    capex = components.get('capex')
    if capex and capex > 0 and components.get('operating') and capex >= .5 * components['operating']:
        # Keep cash from operations unchanged, reset cash capex. No growth premium for lower investment.
        result['capex_sensitivity'] = [
            dict(capex_retained=ratio, fcf=fcf+capex*(1-ratio),
                 flat_dcf=dcf_price(fcf+capex*(1-ratio), shares, 0, rate))
            for ratio in (1., .75, .5)]
    history = inputs.get('annual_fcf_history') or []
    if diag.get('growth_basis') == 'flat growth assumption' and any(y['value'] <= 0 for y in history[:4]):
        result.setdefault('hold_reason', 'unstable_growth_base')
        revenue = bridge.get('rolling_revenue')
        if revenue:
            # Explicit proxy for year-one sales, then a constant margin with growth in years 2-5.
            # Undo one growth step because the engine grows the starting FCF in year one.
            result['margin_sensitivity'] = [
                dict(year_one_revenue_proxy=revenue, fcf_margin=m, growth_years_2_to_5=g,
                     value=dcf_price(revenue*m/(1+g), shares, g, rate))
                for g in (.10, .20, .30) for m in (.10, .15, .20)]
    return result


def apply_review(row, consensus, identity=None):
    if row.get('status') == 'data_error':
        return
    findings = review(row, consensus, identity)
    row['valuation_review'] = findings
    reason = findings.get('hold_reason')
    if not reason:
        return
    if reason == 'issuer_unverified':
        row.update(models={}, candidate_values={}, model_count=0, model_diagnostics={},
                   valuation_range={}, data_quality_clean=False)
        row.pop('risk_references', None)
        row.pop('earnings_check', None)
        row.setdefault('data_quality_warnings', []).append('Issuer not verified against watchlist')
    if row.get('valuation_range'):
        findings['withheld_range'] = row['valuation_range']
    findings['original_status'] = row['status']
    row.update(status=reason, core_value=None, core_value_source=reason, valuation_range={},
               deviation_pct=None, action='HOLD', pricing_models=[], pricing_model_count=0,
               independent_pricing_families=[], cross_check_models=list(row['candidate_values']))
