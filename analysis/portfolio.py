"""Portfolio accounting for a single report snapshot. Never add unlike currencies."""

from collections import defaultdict
from datetime import datetime, timezone
import json

from analysis.longbridge_data import MARKET_CURRENCIES, number, parse_cli_json


def stock_values(position, quote):
    symbol = position["symbol"]
    currency = position.get("currency") or MARKET_CURRENCIES.get(
        symbol.rsplit(".", 1)[-1], "UNKNOWN"
    )
    price = number(quote.get("last")) or number(quote.get("last_done"))
    if not price or price <= 0:
        price = None
    qty = number(position.get("quantity"))
    cost = number(position.get("cost_price"))
    value = price * qty if price is not None and qty is not None else None
    pnl = (price - cost) * qty if value is not None and cost is not None else None
    pct = 100 * pnl / abs(cost * qty) if pnl is not None and cost and qty else None
    return dict(
        currency=currency,
        quantity=qty,
        cost_price=cost,
        current_price=price,
        market_value=value,
        profit_loss=pnl,
        pnl_percent=pct,
    )


def rates_in_usd(fetcher, currencies):
    rates = {"USD": 1.0}
    if currencies - {"USD"}:
        raw = fetcher.run_command(["longbridge", "exchange-rate", "--format", "json"])
        try:
            parsed = parse_cli_json(raw or "{}")
            rows = parsed.get("exchanges", []) if isinstance(parsed, dict) else []
            for row in rows:
                # average_rate is base currency per unit of other currency.
                rate = number(row.get("average_rate"))
                base, other = row.get("base_currency"), row.get("other_currency")
                if rate and rate > 0:
                    if base == "USD" and other in currencies:
                        rates[other] = rate
                    elif other == "USD" and base in currencies:
                        rates[base] = 1 / rate
        except (AttributeError, TypeError, ValueError):
            return {"USD": 1.0}
    return rates


def summarize(stocks, options, fetcher):
    legs = [(s["symbol"], s["position_details"]) for s in stocks]
    legs.extend(
        (
            o["symbol"],
            dict(currency="USD", market_value=o["market_value"], profit_loss=o["pnl"]),
        )
        for o in options
    )
    currencies = {leg["currency"] for _, leg in legs}
    rates = rates_in_usd(fetcher, currencies)
    totals = defaultdict(lambda: dict(priced_market_value=0.0, priced_profit_loss=0.0))
    missing_prices, missing_pnl = [], []
    value = pnl = 0.0
    for symbol, leg in legs:
        ccy = leg["currency"]
        native = totals[ccy]
        rate = rates.get(ccy)
        for field, target, missing in [
            ("market_value", "priced_market_value", missing_prices),
            ("profit_loss", "priced_profit_loss", missing_pnl),
        ]:
            amount = leg[field]
            if amount is None:
                missing.append(symbol)
            else:
                native[target] += amount
            leg[field + "_usd"] = amount * rate if amount is not None and rate else None
        value += leg["market_value_usd"] or 0.0
        pnl += leg["profit_loss_usd"] or 0.0
    missing_fx = sorted(currencies - rates.keys())
    scores = [
        s["overall_assessment"]["overall_score"]
        for s in stocks
        if "overall_score" in s.get("overall_assessment", {})
    ]
    return dict(
        total_positions=len(legs),
        stock_positions=len(stocks),
        option_positions=len(options),
        base_currency="USD",
        rates_to_usd=rates,
        fx_checked_at=datetime.now(timezone.utc).isoformat(),
        by_currency=dict(totals),
        missing_fx=missing_fx,
        missing_pnl=missing_pnl,
        unpriced_options=[o["symbol"] for o in options if o["market_value"] is None],
        unpriced_stocks=[
            s["symbol"] for s in stocks if s["position_details"]["market_value"] is None
        ],
        total_market_value=None if missing_prices or missing_fx else value,
        total_profit_loss=None if missing_pnl or missing_fx else pnl,
        priced_market_value=value,
        priced_profit_loss=pnl,
        total_return_percent=100 * pnl / (value - pnl)
        if not (missing_fx or missing_pnl or missing_prices) and value > pnl
        else None,
        average_score=sum(scores) / len(scores) if scores else None,
    )


def equity_risk(stocks):
    """Only report a combined beta if the entire long-equity sleeve was measured."""
    result = dict(
        scope="long equities only; options excluded",
        weighted_beta=None,
        weighted_volatility=None,
        risk_level="Unknown",
        beta_coverage=None,
    )
    rows = []
    for s in stocks:
        pos = s["position_details"]
        value = pos.get("market_value_usd", pos.get("market_value"))
        if value is None or value < 0:
            return result
        if value:
            rows.append((value, s.get("risk_analysis", {})))
    total = sum(v for v, _ in rows)
    if total:
        covered = sum(v for v, r in rows if number(r.get("beta")) is not None)
        result["beta_coverage"] = covered / total
        if covered == total:
            beta = sum(v * r["beta"] for v, r in rows) / total
            result.update(
                weighted_beta=beta,
                risk_level="Low" if beta < 0.8 else "Medium" if beta < 1.2 else "High",
            )
        if all(number(r.get("historical_volatility")) is not None for _, r in rows):
            result["weighted_volatility"] = (
                sum(v * r["historical_volatility"] for v, r in rows) / total
            )
    return result


def constrain_targets(rows):
    """Apply caps to model targets, without treating unknown cash as investable."""
    limits = [r.get("market_environment", {}).get("target_exposure") for r in rows]
    remaining = min([0.95] + [limit for limit in limits if limit is not None])
    sectors = defaultdict(float)
    symbols = set()
    for row in sorted(
        rows,
        key=lambda r: r.get("overall_assessment", {}).get("overall_score", 0),
        reverse=True,
    ):
        overall = row.get("overall_assessment", {})
        sizing = overall.get("position_sizing")
        if not sizing:
            continue
        symbol = row["symbol"]
        sector = row.get("valuation_inputs", {}).get("sector") or "Unknown"
        size = sizing["recommended_position_size"]
        if "BUY" not in overall.get("recommendation", "") or symbol in symbols:
            size = 0
        size = round(max(0, min(size, 0.15, 0.30 - sectors[sector], remaining)), 6)
        sizing["model_position_size"] = sizing["recommended_position_size"]
        sizing["recommended_position_size"] = size
        sectors[sector] += size
        remaining -= size
        symbols.add(symbol)
    return dict(
        proposed_exposure=sum(sectors.values()),
        by_sector=dict(sectors),
        scope="model allocation only, before existing holdings and cash reconciliation",
    )


def check_collateral(positions, contracts, options):
    """Consume explicitly verified free collateral once, never infer it from gross positions."""
    pool = {}
    for row in positions:
        account = row.get("account_id")
        if not account:
            continue
        # Optional enriched positions files. The standard broker response does
        # not establish how much collateral other legs already encumber.
        shares = number(row.get("unencumbered_shares"))
        if shares is not None:
            key = (account, row.get("symbol"))
            pool[key] = pool.get(key, 0.0) + max(
                0.0, min(shares, number(row.get("quantity")) or 0.0)
            )
        cash = number(row.get("unencumbered_cash_usd"))
        if cash is not None:
            key = (account, "USD")
            pool[key] = min(pool.get(key, cash), max(0.0, cash))
    for contract, option in zip(contracts, options):
        if option["direction"] != "short":
            continue
        call = option["option_type"] == "call"
        key = (contract.account_id, option["underlying"] + ".US" if call else "USD")
        if key not in pool:
            continue
        strategy = option["strategy"]
        need = strategy["required_shares" if call else "required_cash_usd"]
        if need <= 0:
            continue
        used = min(need, pool[key])
        pool[key] -= used
        state = "full" if used == need else "partial" if used else "none"
        strategy.update(
            coverage=state,
            collateral_allocated=used,
            collateral_source="supplied free collateral snapshot",
        )
        label = {"full": "担保充足", "partial": "部分担保", "none": "担保不足"}[state]
        strategy["name"] = ("Short Call" if call else "Short Put") + f"（{label}）"
