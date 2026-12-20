#!/usr/bin/env python3
"""
Generate VALUE ASSESSMENT for stocks using the analysis engine.

Core Philosophy:
- We do NOT predict stock prices (speculation)
- We assess CORE VALUE and measure how much price deviates from it
- Decision: WAIT (overvalued) vs GET ON BOARD (undervalued vs fair)

Three-Layer Valuation Model:
1. Current Value (PE Percentile): Historical估值锚点
2. Growth Premium (Industry Trend): 行业趋势溢价
3. Moat Premium (Competitive Barrier): 护城河溢价
"""

import sys
import json
import re
import yaml
from pathlib import Path
from datetime import date, datetime, timedelta
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent.parent))

from harness.valuation_history import HISTORY, MARKET_TIME, vintage, compare_and_archive, write_json, scenario_values
from analysis.analyze import StockAnalyzer
from harness.close_session import latest_close, read_command
from harness.valuation_review import apply_review, issuer_check
from harness.valuation_continuity import attach_baselines, render_continuity
from harness.research_inputs import research_snapshot
from harness.pe_history import supplement_pe
from analysis.longbridge_data import number
from analysis.engine import ValuationMetricsCalculator, material_valuation_disagreement
from analysis.valuation_policy import VERSION, earnings_check
from watchlist_utils import load_valuation_disabled_symbols, load_watchlist, load_watchlist_full


# Load industry configuration
def load_industry_config():
    config_path = Path(__file__).parent.parent / 'analysis' / 'industry_config.yaml'
    if config_path.exists():
        with open(config_path) as f:
            return yaml.safe_load(f)
    return {}


def get_symbol_premiums(symbol: str, industry_config: dict) -> dict:
    """
    Get growth and moat premiums for a symbol.
    Returns dict with growth_premium, moat_premium, and thesis.
    """
    result = {
        'growth_premium': 0.0,
        'moat_premium': 0.0,
        'thesis': [],
        'matched_industries': []
    }

    # Strip market suffix (e.g., '.US', '.HK')
    clean_symbol = symbol.split('.')[0].upper()

    industries = industry_config.get('industries', {})

    for industry_key, industry_data in industries.items():
        if industry_key.startswith('_'):
            continue  # Skip comments/anchors

        symbols = industry_data.get('symbols', [])
        if clean_symbol in [s.upper().split('.')[0] for s in symbols]:
            growth = industry_data.get('growth_premium', 0.0)
            moat = industry_data.get('moat_premium', 0.0)

            if growth > 0:
                result['growth_premium'] += growth
                result['matched_industries'].append(industry_data.get('name', industry_key))
                result['thesis'].append(industry_data.get('thesis', ''))

            if moat > 0:
                result['moat_premium'] = max(result['moat_premium'], moat)

    return result


def _get_moat_override(symbol: str) -> dict:
    """Get moat override from watchlist.json if available."""
    try:
        wl_path = Path(__file__).parent.parent / 'references' / 'watchlist.json'
        with open(wl_path) as f:
            wl = json.load(f)
        for item in wl.get('watchlist', []):
            if item.get('symbol', '').upper() == symbol.upper():
                moat = item.get('moat_override')
                if moat:
                    return moat
    except Exception:
        pass
    return None


def _calculate_fallback_value(analysis: dict, current_price: float, calc_metrics: dict, industry_config: dict) -> tuple:
    """
    Calculate fallback value when PE anchor is unavailable.
    Try P/S ratio first, then industry PE median as last resort.
    """
    # Method 1: P/S ratio (price-to-sales)
    ttm = analysis.get('financial_data', {}).get('ttm_data', {})
    revenue = ttm.get('revenue')
    inputs = analysis.get('valuation_inputs') or {}
    shares = inputs.get('shares_outstanding')
    market_cap = inputs.get('market_cap')
    if not shares and market_cap and inputs.get('price_source') != 'regular_session_close':
        shares = market_cap / current_price
    if shares and shares > 0 and revenue and revenue > 0:
        industry_ps = _get_industry_ps_ratio(analysis.get('symbol', ''), industry_config)
        if industry_ps and industry_ps > 0:
            return revenue / shares * industry_ps, 'sales'

    # Method 2: Industry PE median from industry_config
    industry_pe = _get_industry_pe_median(analysis.get('symbol', ''), industry_config)
    eps = ttm.get('eps')
    if industry_pe and industry_pe > 0 and eps and eps > 0:
        return eps * industry_pe, 'earnings'
    return None, None


def _get_industry_ps_ratio(symbol: str, industry_config: dict) -> float:
    """Get industry-average P/S ratio for a symbol."""
    clean = symbol.split('.')[0].upper()
    ps_map = {
        'NVDA': 10.0, 'AMD': 5.0, 'AVGO': 8.0,
        'TSLA': 5.0, 'RIVN': 2.5,
        'BABA': 1.0, 'AMZN': 2.5, 'JD': 0.4,
        'MSFT': 8.0, 'AAPL': 5.0, 'GOOGL': 4.0, 'GOOG': 4.0,
        'PLTR': 10.0, 'COIN': 4.0, 'HOOD': 4.0,
        'DUK': 2.0, 'CEG': 2.5,
    }
    return ps_map.get(clean)


def _get_industry_pe_median(symbol: str, industry_config: dict) -> float:
    """Get industry median PE from config or defaults."""
    config_path = Path(__file__).parent.parent / 'analysis' / 'config.yaml'
    try:
        with open(config_path) as f:
            config = yaml.safe_load(f)
        benchmarks = config.get('valuation', {}).get('sector_pe_benchmarks', {})
        clean = symbol.split('.')[0].upper()
        industry_map = {
            'NVDA': 'Technology', 'AMD': 'Technology', 'AVGO': 'Technology',
            'MSFT': 'Technology', 'AAPL': 'Technology', 'GOOGL': 'Technology',
            'PLTR': 'Technology', 'TSLA': 'Consumer_Discretionary',
            'BABA': 'Technology', 'COIN': 'Financials', 'HOOD': 'Financials',
            'DUK': 'Utilities', 'CEG': 'Utilities',
        }
        sector = industry_map.get(clean)
        if sector in benchmarks:
            return benchmarks[sector].get('median', 16.0)
    except Exception:
        pass
    return None


def calculate_core_value(analysis: dict, valuation_data: dict = None, industry_config: dict = None) -> dict:
    """
    Calculate core value using Three-Layer Model.

    Layer 1: Current Value (PE Percentile) - 40% weight
    Layer 2: Growth Premium (Industry Trend) - 35% weight
    Layer 3: Moat Premium (Competitive Barrier) - 25% weight

    Returns:
        {
            'pe_percentile': float or None,
            'pe_median': float or None,
            'pe_current': float or None,
            'layer1_value': float,      # PE percentile based value
            'layer2_growth_premium': float,
            'layer2_growth_value': float,
            'layer3_moat_premium': float,
            'layer3_moat_value': float,
            'core_value': float,
            'core_value_method': str,
            'thesis': list,
        }
    """
    symbol = analysis.get('symbol', '')
    current_price = analysis.get('current_price', 0)
    calc_metrics = analysis.get('quote_details', {}).get('calc_index', {})
    moat_data = analysis.get('moat_analysis', {})

    # Get premiums from industry config
    premiums = get_symbol_premiums(symbol, industry_config or {})
    growth_premium = premiums['growth_premium']
    moat_premium = premiums['moat_premium']
    raw_growth_premium = growth_premium

    # ============================================================
    # LAYER 1: Current Value (PE Percentile) - 40% weight
    # ============================================================
    pe_percentile = None
    pe_median = None
    pe_current = None
    layer1_value = current_price  # Default to current price

    if valuation_data:
        pe_data = valuation_data.get('history', {}).get('metrics', {}).get('pe', {})
        overview_pe = valuation_data.get('overview', {}).get('metrics', {}).get('pe', {})

        pe_current = number(str(overview_pe.get('metric', '')).rstrip('xX'))
        pe_median = number(pe_data.get('median'))

        description = re.sub(r'<[^>]+>', '', pe_data.get('desc') or '')
        zh = re.search(r'比近.*?年\s*([\d.]+)%\s*的时间(便宜|贵|昂贵)', description)
        en = re.search(r'(cheaper|more expensive) than\s+([\d.]+)% of the time', description, re.I)
        if zh or en:
            direction, share = (zh[2], number(zh[1])) if zh else (en[1].lower(), number(en[2]))
            if share is not None and 0 <= share <= 100:
                pe_percentile = round(100 - share if direction in ('便宜', 'cheaper') else share, 2)

        if pe_current and pe_current > 0 and pe_median and pe_median > 0:
            reported_eps = analysis.get('financial_data', {}).get('ttm_data', {}).get('eps')
            layer1_value = reported_eps * pe_median if reported_eps is not None else 0

    # ============================================================
    # LAYER 2: Growth Premium (Industry Trend) - ADDITIVE, not multiplicative
    # ============================================================
    # FIX: Previous version used multiplication (layer1 * 1.25 * 1.20 = +50%)
    # This caused systematic overvaluation. Now use ADDITIVE premiums capped at 25%.
    MAX_TOTAL_PREMIUM = 0.15
    growth_additive = growth_premium
    layer2_growth_value = layer1_value * (1 + growth_additive)

    # ============================================================
    # LAYER 3: Moat Premium (Competitive Barrier) - ADDITIVE, not multiplicative
    # ============================================================
    moat_width = moat_data.get('moat_width')
    moat_score = moat_data.get('moat_score', 5)

    # Apply watchlist moat overrides if available
    moat_override = _get_moat_override(symbol)
    if moat_override:
        moat_width = moat_override.get('moat_width', moat_width)
        moat_score = moat_override.get('moat_score', moat_score)
        moat_premium = moat_override.get('moat_premium', moat_premium)

    if moat_width == 'Wide':
        moat_premium = max(moat_premium, 0.15)
    elif moat_width == 'Narrow':
        moat_premium = max(moat_premium, 0.08)
    elif moat_width == 'Minimal':
        moat_premium = max(moat_premium, 0.03)

    raw_moat_premium = moat_premium
    moat_additive = moat_premium
    layer3_moat_value = layer1_value * (1 + growth_additive + moat_additive)

    # Cap total premium to prevent overvaluation
    total_premium = growth_additive + moat_additive
    if total_premium > MAX_TOTAL_PREMIUM:
        scale = MAX_TOTAL_PREMIUM / total_premium
        growth_additive *= scale
        moat_additive *= scale
        total_premium = MAX_TOTAL_PREMIUM
        layer2_growth_value = layer1_value * (1 + growth_additive)
        layer3_moat_value = layer1_value * (1 + total_premium)

    # ============================================================
    # FALLBACK: P/S ratio or Industry PE median when PE anchor unavailable
    # ============================================================
    no_pe_anchor = not (layer1_value > 0 and pe_current and pe_current > 0 and pe_median and pe_median > 0)
    multiple_family = 'earnings'
    core_value_method = 'pe_history_median'

    if no_pe_anchor:
        fallback_value, multiple_family = _calculate_fallback_value(analysis, current_price, calc_metrics, industry_config)
        if fallback_value and fallback_value > 0:
            layer1_value = fallback_value
            layer2_growth_value = layer1_value * (1 + min(growth_additive, MAX_TOTAL_PREMIUM * 0.6))
            layer3_moat_value = layer1_value * (1 + min(growth_additive + moat_additive, MAX_TOTAL_PREMIUM))
            no_pe_anchor = False
            core_value_method = 'industry_multiple'
        else:
            core_value = None
            core_value_method = 'unavailable'

    if not no_pe_anchor:
        # Weighted average of three layers
        weight1 = 0.50
        weight2 = 0.30 if total_premium > 0 else 0.20
        weight3 = 0.20
        total_w = weight1 + weight2 + weight3
        weight1 /= total_w
        weight2 /= total_w
        weight3 /= total_w

        core_value = (
            layer1_value * weight1 +
            layer2_growth_value * weight2 +
            layer3_moat_value * weight3
        )
        if growth_additive > 0:
            core_value_method += f'+growth{int(growth_additive*100)}%'
        if moat_additive > 0:
            core_value_method += f'+moat{int(moat_additive*100)}%'

    return {
        'pe_percentile': pe_percentile,
        'pe_median': pe_median,
        'pe_current': pe_current,
        'layer1_value': None if no_pe_anchor else round(layer1_value, 2),
        'raw_growth_premium': raw_growth_premium,
        'raw_moat_premium': raw_moat_premium,
        'effective_growth_premium': growth_additive,
        'effective_moat_premium': moat_additive,
        'effective_total_premium': total_premium,
        'layer2_growth_premium': growth_additive,
        'layer2_growth_value': None if no_pe_anchor else round(layer2_growth_value, 2),
        'layer3_moat_premium': moat_additive,
        'layer3_moat_value': None if no_pe_anchor else round(layer3_moat_value, 2),
        'core_value': round(core_value, 2) if core_value is not None else None,
        'core_value_method': core_value_method,
        'multiple_family': multiple_family,
        'no_pe_anchor': no_pe_anchor,
        'moat_width': moat_width,
        'moat_score': moat_score,
        'thesis': premiums.get('thesis', []),
        'matched_industries': premiums.get('matched_industries', []),
    }


def _is_stable_sector(symbol: str) -> bool:
    """Check if a symbol is in a stable/regulated sector where high PE percentile is normal."""
    stable_symbols = {
        'DUK': 'Utilities', 'NEE': 'Utilities', 'SO': 'Utilities',
        'EXC': 'Utilities', 'AEP': 'Utilities', 'XEL': 'Utilities',
        'CEG': 'Utilities', 'VST': 'Utilities', 'NRG': 'Utilities',
        'JPM': 'Financials', 'BAC': 'Financials', 'WFC': 'Financials',
        'GS': 'Financials', 'MS': 'Financials',
    }
    clean = symbol.split('.')[0].upper()
    return clean in stable_symbols


def _get_sector_for_symbol(symbol: str) -> str:
    """Get sector classification for a symbol."""
    clean = symbol.split('.')[0].upper()
    sector_map = {
        'NVDA': 'Technology', 'AMD': 'Technology', 'AVGO': 'Technology',
        'MSFT': 'Technology', 'AAPL': 'Technology', 'GOOGL': 'Technology', 'GOOG': 'Technology',
        'PLTR': 'Technology', 'HOOD': 'Financials', 'COIN': 'Financials',
        'TSLA': 'Consumer_Discretionary', 'BABA': 'Technology',
        'DUK': 'Utilities', 'CEG': 'Utilities', 'VST': 'Utilities', 'NEE': 'Utilities',
    }
    return sector_map.get(clean, 'Technology')


def _classify_price_vs_range(price: float, lower: float, upper: float, mid: float) -> str:
    """Classify where current price falls relative to valuation range."""
    if price < lower:
        return 'Below Range (Undervalued)'
    elif price < mid:
        return 'Within Range (Undervalued)'
    elif price <= upper:
        return 'Within Range (Fair/Overvalued)'
    else:
        return 'Above Range (Overvalued)'


def _build_three_layer_range(value_data: dict, current_price: float, source: str = None,
                             suppressed_reason: str = None, original_range: dict = None) -> tuple:
    """Build a valuation range from the PE/growth/moat model."""
    core_value = value_data['core_value']
    core_value_source = source or value_data.get('core_value_method', 'three_layer')
    l1 = value_data.get('layer1_value', core_value)
    l3 = value_data.get('layer3_moat_value', core_value * 1.2)

    if l1 and l3:
        valuation_lower = round(min(l1, core_value * 0.85), 2)
        valuation_upper = round(max(l3, core_value * 1.15), 2)
    else:
        valuation_lower = round(core_value * 0.85, 2)
        valuation_upper = round(core_value * 1.15, 2)

    valuation_range = {
        'valuation_lower': valuation_lower,
        'valuation_mid': core_value,
        'valuation_upper': valuation_upper,
        'margin_of_safety': round((core_value - current_price) / core_value, 4) if core_value > 0 else 0,
        'price_vs_range': _classify_price_vs_range(current_price, valuation_lower, valuation_upper, core_value),
        'source': core_value_source,
    }
    if suppressed_reason:
        valuation_range['suppressed_primary_anchor'] = suppressed_reason
        valuation_range['suppressed_models'] = (original_range or {}).get('models', {})
        valuation_range['graham_reference'] = (original_range or {}).get('graham_reference')

    return core_value, valuation_lower, valuation_upper, core_value_source, valuation_range


def _low_confidence_dcf_reason(symbol: str, analysis: dict, value_data: dict,
                               dcf_result: dict, shiller_result: dict,
                               current_price: float) -> Optional[str]:
    """Flag large differences in either direction against the unadjusted multiple anchor."""
    if not dcf_result or value_data.get('no_pe_anchor'):
        return None
    reference = value_data.get('layer1_value')
    dcf = dcf_result.get('dcf_value')
    if reference and dcf and min(reference, dcf) > 0 and min(reference, dcf) / max(reference, dcf) < 0.55:
        return f'dcf_only_low_confidence: DCF={dcf:.2f}, independent multiple={reference:.2f}'
    return None


def calculate_value_deviation(current_price: float, core_value: float, pe_percentile: float = None,
                               growth_premium: float = 0.0, moat_premium: float = 0.0,
                               symbol: str = '') -> dict:
    """
    Calculate how much price deviates from core value.

    Balance between:
    - PE percentile (historical valuation anchor)
    - Deviation (current price vs adjusted core value)
    - Growth/Moat premiums (future potential)

    For stocks with strong growth/moat premiums:
    - Give more weight to the adjusted core value
    - PE percentile serves as a warning signal, not a hard rule

    Returns:
        {
            'deviation_pct': float,
            'status': str,
            'action': str,
        }
    """
    if core_value <= 0 or current_price <= 0:
        return {
            'deviation_pct': 0,
            'status': 'unknown',
            'action': 'HOLD',
        }

    deviation_pct = (current_price - core_value) / core_value

    # Determine if we have strong forward-looking premiums
    has_strong_premium = growth_premium >= 0.20 or moat_premium >= 0.15

    # When PE percentile is N/A, we lack a valuation anchor.
    # Growth premiums without a PE anchor are speculative — cap buy signals at HOLD.
    no_pe_anchor = pe_percentile is None

    # Industry-specific PE percentile adjustment:
    # Utilities and stable financials have naturally high PE percentiles because
    # they're dividend stocks with predictable earnings. A PE percentile of 94%
    # for DUK is NORMAL (it's always that high), not a red flag.
    is_stable = _is_stable_sector(symbol)
    if is_stable and pe_percentile is not None:
        # For stable sectors, shift PE percentile bands up by 15 points
        # This means a utility at PE percentile 94% acts like a normal stock at 79%
        effective_pe = max(0, min(100, pe_percentile - 15))
    else:
        effective_pe = pe_percentile

    # Calculate base action from deviation
    if deviation_pct < -0.30:
        dev_status = 'deep_discount'
        dev_action = 'GET_ON_BOARD'
    elif deviation_pct < -0.15:
        dev_status = 'discount'
        dev_action = 'BUY'
    elif deviation_pct < -0.05:
        dev_status = 'slight_discount'
        dev_action = 'BUY_SMALL'
    elif deviation_pct <= 0.05:
        dev_status = 'fair'
        dev_action = 'HOLD'
    elif deviation_pct <= 0.15:
        dev_status = 'premium'
        dev_action = 'WAIT'
    else:
        dev_status = 'significant_premium'
        dev_action = 'AVOID'

    # Adjust based on PE percentile and premiums
    # FIX: High PE percentile means the stock is EXPENSIVE relative to its history,
    # NOT cheap. So high percentile should make us MORE cautious, not less.
    # NOTE: We use effective_pe which adjusts for stable sectors (utilities etc.)
    # where naturally high PE percentiles are normal.
    if pe_percentile is not None:
        if effective_pe >= 80:
            # PE at historical high — VERY expensive. Use deviation as primary signal
            # but require stronger evidence (higher discount) to recommend buying
            if deviation_pct < -0.20:
                # Even at high PE, if stock is >20% below adjusted value, consider buying
                status = 'discount'
                action = 'BUY_SMALL'
            elif deviation_pct < -0.05:
                status = 'slight_discount'
                action = 'HOLD'  # Downgrade from BUY_SMALL — PE too high for aggressive buying
            elif deviation_pct <= 0.10:
                status = 'premium'
                action = 'WAIT'
            else:
                status = 'significant_premium'
                action = 'AVOID'
        elif effective_pe >= 60:
            # Above-average PE — somewhat expensive
            if deviation_pct < -0.15:
                status = 'discount'
                action = 'BUY'
            elif deviation_pct < -0.05:
                status = 'slight_discount'
                action = 'BUY_SMALL'
            elif deviation_pct <= 0.05:
                status = 'fair'
                action = 'HOLD'
            elif deviation_pct <= 0.10:
                status = 'premium'
                action = 'WAIT'
            else:
                status = 'significant_premium'
                action = 'AVOID'
        elif effective_pe >= 40:
            # Normal PE range
            if deviation_pct < -0.15:
                status = 'deep_discount'
                action = 'GET_ON_BOARD'
            elif deviation_pct < -0.05:
                status = 'slight_discount'
                action = 'BUY_SMALL'
            elif deviation_pct <= 0.05:
                status = 'fair'
                action = 'HOLD'
            elif deviation_pct <= 0.15:
                status = 'premium'
                action = 'WAIT'
            else:
                status = 'significant_premium'
                action = 'AVOID'
        elif effective_pe >= 20:
            # Below-average PE — potentially undervalued
            if deviation_pct < -0.10:
                status = 'deep_discount'
                action = 'GET_ON_BOARD'
            elif deviation_pct < -0.05:
                status = 'discount'
                action = 'BUY'
            elif deviation_pct <= 0.05:
                status = 'slight_discount'
                action = 'BUY_SMALL'
            elif deviation_pct <= 0.15:
                status = 'fair'
                action = 'HOLD'
            else:
                status = 'premium'
                action = 'WAIT'
        else:
            # Very low PE percentile (<20) — historically cheap, potential deep value
            # but also could be value trap
            if has_strong_premium and deviation_pct < -0.05:
                status = 'discount'
                action = 'BUY'
            elif deviation_pct < -0.15:
                status = 'deep_discount'
                action = 'GET_ON_BOARD'
            elif deviation_pct < -0.05:
                status = 'discount'
                action = 'BUY'
            elif deviation_pct <= 0.05:
                status = 'fair'
                action = 'HOLD'
            else:
                status = 'premium'
                action = 'WAIT'
    else:
        # No PE data — no valuation anchor. Cap buy signals at HOLD.
        # Growth premiums without a PE anchor are speculative;
        # we can identify overvaluation but cannot confirm undervaluation.
        if dev_action in ('GET_ON_BOARD', 'BUY', 'BUY_SMALL'):
            status = 'fair'
            action = 'HOLD'
        else:
            status = dev_status
            action = dev_action

    return {
        'deviation_pct': round(deviation_pct * 100, 1),
        'status': status,
        'action': action,
    }


def generate_value_assessment(date_str: str, watchlist: list, *, close_quotes=None, price_date=None, research=False) -> dict:
    """
    Generate value assessment for watchlist symbols.

    Uses Three-Layer Valuation Model:
    1. Current Value (PE Percentile): Historical估值锚点
    2. Growth Premium (Industry Trend): 行业趋势溢价
    3. Moat Premium (Competitive Barrier): 护城河溢价

    Args:
        date_str: Date string YYYY-MM-DD
        watchlist: List of symbol strings

    Returns:
        Value assessment dict
    """
    if date_str != datetime.now(MARKET_TIME).date().isoformat():
        return vintage(HISTORY, date_str, watchlist)
    if watchlist is None:
        watchlist = load_watchlist()
    analyzer = StockAnalyzer()
    assessments = []
    valuation_disabled = load_valuation_disabled_symbols()
    configs = {entry['symbol']: entry for entry in load_watchlist_full()['watchlist']}

    static_by_symbol = None
    # Load industry configuration
    industry_config = load_industry_config()

    session_window = None
    if research and price_date:
        markets = {symbol.rsplit('.', 1)[-1] for symbol in watchlist}
        if len(markets) != 1:
            raise ValueError('Use one exchange per research close')
        market = markets.pop()
        close = latest_close(market=market)
        if close.date().isoformat() == price_date:
            session_window = (latest_close(close - timedelta(seconds=1), market=market), close)
        else:
            raise ValueError('Research quotes must match the latest completed session')

    for symbol in watchlist:
        if symbol.upper() in valuation_disabled:
            print(f"  ⏭️  Skipping {symbol}: valuation disabled for ETF/index/watch-only entry")
            continue
        try:
            if close_quotes is not None:
                quote = close_quotes.get(symbol)
                if not quote or quote.get('price_date') != price_date or quote.get('price_source') != 'regular_session_close':
                    raise ValueError(f'Missing verified closing quote for {price_date}')
                analysis = analyzer.analyze_symbol(symbol, include_market=False, prefetched_quote=quote)
            else:
                analysis = analyzer.analyze_symbol(symbol, include_market=False)

            price_issue = analysis.get('quote_details', {}).get('price_warning')
            if price_issue:
                raise ValueError(price_issue)
            current_price = analysis.get('current_price', 0)
            if not current_price:
                raise ValueError(analysis.get('error', 'missing price'))

            # Fetch valuation data (PE percentile, historical range)
            print("Fetching valuation data...")
            valuation_data, pe_evidence = supplement_pe(
                symbol, analyzer.fetcher.fetch_valuation(symbol), read_command,
                analysis['quote_details'].get('price_date'),
            )

            # Calculate core value with three-layer model (fallback)
            value_data = calculate_core_value(analysis, valuation_data, industry_config)
            core_value_layer = value_data['core_value']

            # Derive a fresh DCF-only range even when consuming an older analyzer.
            valuation_analysis = analysis.get('valuation_analysis', {})
            dcf_result = valuation_analysis.get('dcf_result')
            valuation_range = ValuationMetricsCalculator.calculate_valuation_range(
                dcf_result=dcf_result, graham_value=valuation_analysis.get('graham_intrinsic_value'),
                current_price=current_price,
            )
            shiller_result = valuation_analysis.get('shiller_result')
            # CAPE is stored separately and has no vote in either direction.
            anchors = {}
            if not value_data['no_pe_anchor']:
                anchors['multiple'] = core_value_layer
            if dcf_result:
                anchors['dcf'] = dcf_result['dcf_value']
            check = earnings_check(analysis.get('valuation_inputs', {}), value_data, current_price)
            # The premium-adjusted multiple and a P/S fallback are diagnostics.
            # Only a reconciled, unadjusted reported earnings value can disagree.
            disagreement = check['verified'] and 'dcf' in anchors and material_valuation_disagreement(
                [anchors['dcf'], check['value']]
            )
            provenance = {
                'valuation_policy': VERSION, 'earnings_check': check,
                'inputs': analysis.get('valuation_inputs', {}),
                'financial_period': analysis.get('financial_data', {}).get('latest_period'),
                'price_date': analysis['quote_details'].get('price_date'),
                'change_pct': analysis['quote_details'].get('change_rate'),
                'models': {'dcf': dcf_result, 'multiple': value_data if 'multiple' in anchors else None},
                'risk_references': {'cape': shiller_result},
                'candidate_values': anchors,
                'model_count': len(anchors),
                'pricing_models': [], 'cross_check_models': list(anchors),
                'independent_pricing_families': [], 'pricing_model_count': 0,
                'model_diagnostics': {'dcf': valuation_analysis.get('dcf_diagnostics'),
                                      'cape': valuation_analysis.get('cape_diagnostics')},
                'filing_check': analysis.get('financial_data', {}).get('filing_check'),
                'statement_fallback': analysis.get('financial_data', {}).get('statement_fallback', []),
            }
            if pe_evidence:
                provenance['pe_history_evidence'] = pe_evidence
            cycle_sensitive = (valuation_analysis.get('dcf_diagnostics') or {}).get('cycle_sensitive')
            if research:
                provenance['research_evidence'] = research_snapshot(symbol, session_window)
                provenance['research_evidence']['reported_share_basis'] = {
                    'price_date': provenance['price_date'], 'forecast_basis': 'provider as supplied',
                    'reported_eps_basis': provenance['inputs'].get('eps_basis'),
                    'reported_eps_currency': provenance['inputs'].get('eps_currency'),
                    'shares_outstanding': provenance['inputs'].get('shares_outstanding'),
                }
            consensus = provenance.get('research_evidence', {}).get('consensus_by_fiscal_period')
            if consensus is None and provenance['inputs'].get('statement_currency'):
                consensus = dict(source='consensus', data=read_command('consensus', symbol),
                                 captured_at=datetime.now(MARKET_TIME).isoformat())
            config = configs.get(symbol, {})
            identity = None
            if config and provenance['inputs'].get('statement_currency'):
                if static_by_symbol is None:
                    targets = [s for s in watchlist if s in configs and s not in valuation_disabled]
                    static = read_command('static', *targets, '--lang', 'en') or []
                    static_by_symbol = {v['symbol']: v for v in static if isinstance(v, dict) and v.get('symbol')}
                identity = issuer_check(config, static_by_symbol.get(symbol, {}))
            if not anchors or disagreement or cycle_sensitive:
                status = 'model_disagreement' if anchors else 'insufficient_data'
                if cycle_sensitive:
                    status = 'cycle_sensitive'
                assessment = {
                    'symbol': symbol, 'current_price': current_price, 'core_value': None,
                    'core_value_source': status, 'action': 'HOLD', 'status': status,
                    'valuation_range': {}, 'deviation_pct': None, **provenance,
                    'data_quality_clean': analysis.get('financial_data', {}).get('data_quality', {}).get('is_clean', False),
                    'data_quality_warnings': analysis.get('financial_data', {}).get('data_quality', {}).get('warnings', []),
                }
                apply_review(assessment, consensus or {}, identity)
                assessments.append(assessment)
                continue
            elif valuation_range and valuation_range.get('valuation_mid'):
                core_value = valuation_range['valuation_mid']
                valuation_lower = valuation_range.get('valuation_lower', core_value * 0.8)
                valuation_upper = valuation_range.get('valuation_upper', core_value * 1.2)
                core_value_source = 'dcf'
            else:
                core_value, valuation_lower, valuation_upper, core_value_source, valuation_range = _build_three_layer_range(
                    value_data, current_price
                )

            pricing = ['dcf'] if core_value_source == 'dcf' else ['multiple']
            families = {'dcf': 'cash_flow', 'multiple': value_data['multiple_family']}
            provenance.update(pricing_models=pricing, cross_check_models=[a for a in anchors if a not in pricing],
                              independent_pricing_families=sorted({families[a] for a in pricing}), pricing_model_count=len(pricing))

            # Calculate deviation using PE percentile + premiums
            deviation = calculate_value_deviation(
                current_price,
                core_value,
                value_data.get('pe_percentile'),
                value_data.get('layer2_growth_premium', 0),
                value_data.get('layer3_moat_premium', 0),
                symbol=symbol
            )

            # Override deviation with valuation_range bounds if available
            if valuation_lower and valuation_upper:
                if current_price < valuation_lower:
                    deviation['status'] = 'below_range'
                    deviation['action'] = 'GET_ON_BOARD' if not _is_stable_sector(symbol) else 'BUY'
                elif current_price < valuation_lower * 1.05:
                    deviation['status'] = 'near_lower_bound'
                    deviation['action'] = 'BUY'
                elif current_price < core_value:
                    deviation['status'] = 'undervalued'
                    deviation['action'] = 'BUY_SMALL'
                elif current_price <= core_value * 1.05:
                    deviation['status'] = 'fair'
                    deviation['action'] = 'HOLD'
                elif current_price <= valuation_upper:
                    deviation['status'] = 'slight_premium'
                    deviation['action'] = 'WAIT'
                elif current_price <= valuation_upper * 1.10:
                    deviation['status'] = 'premium'
                    deviation['action'] = 'WAIT'
                else:
                    deviation['status'] = 'above_range'
                    deviation['action'] = 'AVOID'
                deviation['deviation_pct'] = round((current_price - core_value) / core_value * 100, 1)

            # Value trap check
            trap = analysis.get('value_trap_analysis', {})
            trap_score = trap.get('trap_score', 0)

            # Industry-specific value trap exemption:
            # Utilities and stable financials rarely have value traps — their
            # business model is inherently stable (regulated monopolies).
            # High trap_score for these sectors is usually a false positive.
            is_stable = _is_stable_sector(symbol)
            effective_trap_threshold = 50 if is_stable else 30

            # Adjust action based on value trap
            if trap_score >= effective_trap_threshold and deviation['action'] in ('GET_ON_BOARD', 'BUY', 'BUY_SMALL'):
                deviation['action'] = 'AVOID'
                deviation['status'] = 'value_trap'

            # Data quality check — if financial data has warnings, flag them
            financial_data = analysis.get('financial_data', {})
            data_quality = financial_data.get('data_quality', {})
            dq_warnings = data_quality.get('warnings', [])
            dq_is_clean = data_quality.get('is_clean', False)

            if not dq_is_clean and deviation['action'] in ('GET_ON_BOARD', 'BUY', 'BUY_SMALL'):
                deviation['action'] = 'HOLD'
                deviation['status'] = 'data_warning'

            if (deviation['action'] in ('GET_ON_BOARD', 'BUY', 'BUY_SMALL')
                    and (pricing != ['dcf'] or not check['verified'] or current_price >= check['value'])):
                deviation['action'] = 'HOLD'

            # Format PE percentile for display
            pe_pct_display = f"{value_data['pe_percentile']:.0f}%" if value_data['pe_percentile'] is not None else 'N/A'

            # Include the historical multiple and CAPE for audit.
            assessment = {
                **provenance,
                'symbol': symbol,
                'current_price': current_price,
                'core_value': round(core_value, 2) if core_value is not None else None,
                'core_value_source': core_value_source,
                'value_methods': value_data['core_value_method'],
                'deviation_pct': deviation['deviation_pct'],
                'status': deviation['status'],
                'action': deviation['action'],
                'no_pe_anchor': value_data.get('no_pe_anchor', False),
                'data_quality_clean': dq_is_clean,
                'data_quality_warnings': dq_warnings,
                'moat_width': value_data.get('moat_width', 'None'),
                'moat_score': value_data.get('moat_score', 5),
                'value_trap_score': trap_score,
                'valuation_range': valuation_range,
                'valuation_details': {
                    'pe_percentile': value_data.get('pe_percentile'),
                    'pe_median': value_data.get('pe_median'),
                    'pe_current': value_data.get('pe_current'),
                    'layer1_value': value_data.get('layer1_value'),
                    'raw_growth_premium': value_data.get('raw_growth_premium'),
                    'raw_moat_premium': value_data.get('raw_moat_premium'),
                    'effective_growth_premium': value_data.get('effective_growth_premium'),
                    'effective_moat_premium': value_data.get('effective_moat_premium'),
                    'effective_total_premium': value_data.get('effective_total_premium'),
                    'layer2_growth_premium': value_data.get('layer2_growth_premium'),
                    'layer2_growth_value': value_data.get('layer2_growth_value'),
                    'layer3_moat_premium': value_data.get('layer3_moat_premium'),
                    'layer3_moat_value': value_data.get('layer3_moat_value'),
                    'no_pe_anchor': value_data.get('no_pe_anchor', False),
                    'dcf_value': dcf_result.get('dcf_value') if dcf_result else None,
                    'dcf_upper': dcf_result.get('dcf_upper') if dcf_result else None,
                    'dcf_lower': dcf_result.get('dcf_lower') if dcf_result else None,
                    'shiller_pe': shiller_result.get('shiller_pe') if shiller_result else None,
                    'shiller_intrinsic_mid': shiller_result.get('shiller_intrinsic_mid') if shiller_result else None,
                },
                'thesis': value_data.get('thesis', []),
                'matched_industries': value_data.get('matched_industries', []),
            }
            apply_review(assessment, consensus or {}, identity)
            assessments.append(assessment)
            if assessment['core_value'] is None:
                print(f"  {symbol}: headline withheld ({assessment['status']})")
                continue

            # Print summary with three-layer breakdown
            action_emoji = {
                'GET_ON_BOARD': '🚀',
                'BUY': '✅',
                'BUY_SMALL': '➕',
                'HOLD': '➡️',
                'WAIT': '⏳',
                'AVOID': '❌',
            }
            emoji = action_emoji.get(deviation['action'], '➡️')

            dq_flag = ' ⚠️' if not dq_is_clean else ''

            if core_value_source == 'dcf':
                vr = valuation_range or {}
                layer_info = f"DCF: ${core_value:.0f}"
                if vr.get('valuation_lower') and vr.get('valuation_upper'):
                    layer_info += f" Range: ${vr['valuation_lower']:.0f}-${vr['valuation_upper']:.0f}"
            else:
                layer_info = f"L1: ${value_data.get('layer1_value', current_price):.0f}"
                if value_data.get('layer2_growth_premium', 0) > 0:
                    layer_info += f" → L2: ${value_data.get('layer2_growth_value', 0):.0f} (+{int(value_data['layer2_growth_premium']*100)}%)"
                if value_data.get('layer3_moat_premium', 0) > 0:
                    layer_info += f" → L3: ${value_data.get('layer3_moat_value', 0):.0f} (+{int(value_data['layer3_moat_premium']*100)}%)"

            print(f"  {emoji} {symbol}: ${current_price:.2f} | Core: ${core_value:.2f} | "
                  f"PE Hist: {pe_pct_display} | {deviation['action']}{dq_flag}")
            print(f"      {layer_info}")
            if dq_warnings:
                for w in dq_warnings[:2]:
                    print(f"      ⚠️ Data: {w}")

        except Exception as e:
            print(f"  ⚠️  Failed to assess {symbol}: {e}", file=sys.stderr)
            assessments.append({'symbol': symbol, 'status': 'data_error', 'error': str(e),
                                'action': 'HOLD', 'core_value': None, 'valuation_range': {},
                                'data_quality_clean': False, 'deviation_pct': None})

    # Sort by deviation (most undervalued first)
    assessments.sort(key=lambda x: (x['deviation_pct'] is None, x['deviation_pct']))

    report = {
        'date': date_str,
        'requested_symbols': watchlist,
        'skipped_symbols': [s for s in watchlist if s.upper() in valuation_disabled],
        'assessment_date': datetime.now().astimezone().isoformat(),
        'engine_version': VERSION,
        'price_date': price_date,
        'information_timezone': 'America/New_York',
        'philosophy': 'DCF with a reported earnings check. CAPE is a risk reference only.',
        'watchlist_assessments': assessments,
    }
    attach_baselines(report, read_command)
    return report


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Stock Value Assessment Tool')
    parser.add_argument('--date', default=datetime.now(MARKET_TIME).date().isoformat())
    parser.add_argument('--close-quotes', type=Path, help='Regular-session closing quotes from close_session.py')
    parser.add_argument('--price-date', type=date.fromisoformat, help='Exchange-local regular session date for those quotes')
    parser.add_argument('--research', action='store_true', help='Capture dated Longbridge research inputs')
    parser.add_argument('--scenarios', type=Path, help='Explicit dated analyst EPS/multiple assumptions (JSON list)')
    parser.add_argument('--continuity-report', type=Path, help='Write a research baseline comparison in Markdown')
    parser.add_argument('--output', '-o', help='Output JSON file path')
    parser.add_argument('symbols', nargs='*', default=None)
    args = parser.parse_args()

    print("=" * 70)
    print("VALUE ASSESSMENT ENGINE v5")
    print("=" * 70)
    print("Independent valuation candidates and dated research scenarios")
    print("-" * 70)

    symbols = [s.upper() for s in args.symbols] or None

    live = args.date == datetime.now(MARKET_TIME).date().isoformat()
    if bool(args.close_quotes) != bool(args.price_date):
        parser.error('--close-quotes requires --price-date and vice versa')
    if not live and (args.scenarios or args.close_quotes or args.research):
        parser.error('Historical runs replay the archived vintage and its recorded inputs')
    try:
        quotes = None
        if args.close_quotes:
            rows = json.loads(args.close_quotes.read_text())
            if not isinstance(rows, list):
                raise ValueError('Expected a list of closing quotes')
            quotes = {q['symbol']: q for q in rows}
        result = generate_value_assessment(
            args.date, symbols, close_quotes=quotes, price_date=args.price_date.isoformat() if args.price_date else None,
            research=args.research)
        rows = result['watchlist_assessments']
        failed = bool(rows) and all(row.get('status') == 'data_error' for row in rows)
        if live and not failed:
            entries = json.loads(args.scenarios.read_text()) if args.scenarios else []
            for row in result['watchlist_assessments']:
                row['research_scenarios'] = scenario_values(entries, row['symbol'], args.date)
            compare_and_archive(result)
    except ValueError as exc:
        parser.error(str(exc))

    print("-" * 70)
    if failed:
        parser.exit(1, 'All requested valuations failed. Keeping previous snapshots.\n')
    print(f"\n📊 Summary ({len(result['watchlist_assessments'])} stocks assessed)")

    comparison = render_continuity(result)
    if args.continuity_report:
        args.continuity_report.parent.mkdir(parents=True, exist_ok=True)
        args.continuity_report.write_text(comparison, encoding='utf-8')
    if any((r.get('continuity') or {}).get('reference') for r in rows):
        print(comparison)

    # Categorize
    onboard = [a for a in result['watchlist_assessments'] if a['action'] == 'GET_ON_BOARD']
    buy = [a for a in result['watchlist_assessments'] if a['action'] == 'BUY']
    wait = [a for a in result['watchlist_assessments'] if a['action'] in ('WAIT', 'AVOID')]

    if onboard:
        print(f"\n🚀 GET ON BOARD ({len(onboard)}):")
        for a in onboard:
            print(f"   {a['symbol']}: {a['deviation_pct']:.1f}% below core value")

    if buy:
        print(f"\n✅ BUY ({len(buy)}):")
        for a in buy:
            print(f"   {a['symbol']}: {a['deviation_pct']:.1f}% below core value")

    if wait:
        print(f"\n⏳ WAIT/AVOID ({len(wait)}):")
        for a in wait:
            print(f"   {a['symbol']}: {a['deviation_pct']:+.1f}% vs core value")

    if args.output:
        write_json(args.output, result)
        print(f"\n💾 Assessment saved to: {args.output}")


if __name__ == '__main__':
    main()
