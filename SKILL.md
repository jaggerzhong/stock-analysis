---
name: stock-analysis
description: 'Comprehensive stock portfolio analyzer with watchlist. TRIGGER on ANY of: (1) watchlist analysis: "分析自选股" / "analyze watchlist" / "my watchlist"; (2) portfolio analysis: "分析我的持仓" / "portfolio analysis" / "stock review"; (3) market sentiment: "大盘情绪" / "market outlook"; (4) stock or crypto technical levels: "缺口分析" / "压力位" / "最大阻力" / "支撑位" / "support/resistance levels"; (5) position sizing: "仓位建议" / "should I buy/sell"; (6) AI infrastructure, capital-expenditure cycles, storage, optical networking, power, or supply bottlenecks. Watchlist is defined in references/watchlist.json.'
---

# Stock Portfolio Analyzer

## Operating Principle

This skill is decision support, not financial advice. Do not present outputs as certainty or direct instructions to trade.

Default philosophy: value-aware, risk-first investing.

1. Assess business quality and value.
2. Measure price deviation from intrinsic value and technical zones.
3. Check market regime before individual stock signals.
4. Size positions conservatively and rebalance weekly by default.
5. Show data gaps and confidence before any action label.

## Canonical Commands

Use the Python entrypoint when possible. It keeps the watchlist source, Longbridge fetches, scoring, data-quality gate, and report format aligned.

```bash
cd "$HOME/.agents/skills/stock-analysis"

# Analyze the authoritative watchlist from references/watchlist.json
python3 analysis/analyze.py --watchlist

# Analyze current Longbridge positions, including option positions when present
python3 analysis/analyze.py --portfolio

# Analyze specific symbols
python3 analysis/analyze.py BABA.US NVDA.US TSLA.US

# JSON output for downstream processing
python3 analysis/analyze.py AAPL.US --format json -o analysis.json
```

For per-share valuation ranges, use the valuation entry point. A live run records the New York information date, regular-session quote date, financial period, model inputs, candidates and headline range.

```bash
python3 harness/generate_valuation.py NVDA.US AAPL.US --output valuation.json
python3 harness/generate_valuation.py --date YYYY-MM-DD NVDA.US --output replay.json
python3 harness/value_backtest.py --as-of YYYY-MM-DD
```

A past date replays an immutable local vintage from `harness/data/valuation-history`. When no vintage covers the requested stocks, report the gap. Keep the capture date distinct from the most recent close. Inspect `candidate_values` and `revision` before explaining any change. A wide disagreement (smaller estimate below 55% of the larger) or missing anchor leaves the automatic range blank. The threshold is a review convention. An interval based on one model is a sensitivity range. For the configured cyclical stocks, DCF uses mean FCF from five consecutive fiscal years including losses, with flat first-stage growth. Compare its trailing-cash-flow scenario and discount-rate sensitivities. Withhold the headline range if normalized and trailing scenarios trigger the same 55% disagreement threshold. For other stocks use trailing FCF and a three-year FCF CAGR capped at ±20%, with an explicit flat-growth assumption if the history cannot support CAGR. CAPE needs ten real annual EPS observations. To price a range, use the interquartile range of at least 36 prior monthly same-stock CAPEs in five years. Retain it as a diagnostic if either five-year earnings mean is nonpositive or one exceeds twice the other. These settings are research assumptions.

### Company research baselines (v5.4)

For valuation, revision and buy-zone questions read `continuity` before interpreting model outputs. Keep the documented company range, model estimates and hypothetical discounts on separate lines. Run `python3 harness/generate_valuation.py --continuity-report comparison.md --output valuation.json GOOGL.US NVDA.US` with the appropriate close file and price date for a close-based comparison. The daily report includes this section automatically.

- [Versioned research assumptions](references/valuation-baselines.json) are maintained independently of the live price and the valuation engine. Identify the source and date explicitly. A remembered range is a user-supplied hypothesis. Never represent it as recovered historical evidence or a model consensus. If unassigned, leave the research range blank and report any supported model estimates separately.
- Compare the previous archived baseline, current range and midpoint change, daily quote return, and same-fiscal-quarter normalized EPS change since registration. Show any older forecast comparison separately with its date. The first capture has no previous version. A new model version or a different forecast horizon cannot by itself justify a change in company value.
- Compute hypothetical discount levels once from the research midpoint. Never subtract a second safety margin from a stress case or use a discount as a buy signal. For `review_due`, list the evidence requiring review and suppress discount levels. For `incomparable`, withhold valuation comparisons and discount calculations. Always respect pricing, market and quality gates.
- Compare against the fixed reference rather than yesterday's values so gradual drift accumulates. Default review conventions are a new financial period, a 10% absolute change in same-quarter forecast EPS, 20% in TTM FCF or capex, 100 bp in the engine's cost of equity, or 100 days elapsed. The last rate is distinct from any company model WACC. These are configurable review thresholds, not backtested optimal parameters.
- Review company-specific `watch` items manually, including competitive position, policy and industry changes. Log verified material events under `review_events` as objects with `symbol`, ISO `as_of` and a sourced `reason`. Events effective since registration pause the discount ladder until a later dated review. Do not infer an absence of risks from an empty event list.
- To establish or revise an assumption, append a dated version under the symbol, using the existing records as a schema. Include the reason, sources, financial period, currency and share basis, baseline inputs and review points. Never rewrite an old version or change the range automatically. After a split establish a new share basis. Only use positive, verified financial inputs for this screening policy. Historical replays rely exclusively on their archived data.

### Model diagnostics

Read `valuation_review` on live v5.3 reports before quoting a range. Keep each of these checks separate from pricing votes.

- Verify issuer, close and currency. For separate US/HK closes run `python3 harness/close_session.py --output hk.json 2513.HK` or the corresponding US list. Pass the resulting file and its exchange-local date to `generate_valuation.py --close-quotes FILE --price-date YYYY-MM-DD`. Allow for the HK closing auction through 16:10 or 12:10 on half days. Match Longbridge static names against the watchlist names or explicit issuer_aliases.
- Explain `implied_growth` as the first five years of FCF growth that reproduce the price under the same discount and transition assumptions. The solver brackets −50% through +100%. Show the starting FCF, especially when the base is a five-year mean. Report the five-year median and trailing scenarios for cyclical stocks. A nonpositive median has no positive-FCF DCF value.
- For `earnings_bridge` use three reported quarters plus one consensus quarter. Verify currency, released flags and contiguous periods. Reconcile four baseline quarters of EPS (5% or 0.02 absolute tolerance) and revenue (2%) separately. The 15/20/25 times normalized EPS grid is a sensitivity exercise. Do not present it as an issuer-specific fair multiple or four future quarters.
- Suppress headline valuations when trailing FCF is nonpositive or a loss in the growth history forced a flat DCF. For turnarounds disclose the rolling sales proxy for year one, FCF margin and growth for years 2–5 in each scenario. For capex at least half of operating cash flow, retaining 100/75/50% of current capex models hypothetical reinvestment levels at unchanged operating cash flow and flat initial growth. This provides no observed maintenance/growth split. All grids are research conventions.
- SEC cash-flow records in `references/sec-cash-flows.json` are manually verified USD millions from consolidated annual and interim filings. Each triplet is prior fiscal year, current YTD and comparable prior YTD. Apply only to the exact issuer and fiscal period on or after verification. Refresh from new filings before extending coverage. Retain a discrepancy warning when the provider differs by more than both $2m and 0.5%. Keep missing data visible and never overwrite a historical vintage.

Check `pricing_models` for the methods actually setting the interval. Positive valuation signals require two independent pricing families and clean statement checks. Inspect `model_diagnostics`, `data_quality_warnings` and `filing_check` for missing inputs. When US statements are empty the engine checks issuer filings and records whether a periodic filing is available for manual extraction. Use the full returned S&P 500 constituent set for US market breadth, and report watchlist breadth separately. Record the sign convention for PE percentiles (cheaper than 99% of history corresponds to the 1st percentile).

Keep analyst base and stress ranges on separate rows with explicit EPS, multiples, share/split basis, fiscal period and source. Supply them with `--scenarios PATH` as a JSON list of `symbol, name, as_of, valid_until, fiscal_period, eps_basis, currency, eps, multiple, source, author`; both numeric intervals have two endpoints. Compare the same scenario and share basis across dates. For US equity valuation validation, inspect 6-, 12- and 24-month forward adjusted returns relative to SPY and report pending and missing observations separately. Compare like model versions. For dividend-reinvested returns supply `--total-return-csv PATH` with dated positive total-return indices for each stock and SPY.US.

Use the isolated Serenity-style chokepoint overlay when the user asks about architecture shifts, AI infrastructure, supply-chain bottlenecks, thematic re-rating, or whether the market is misclassifying a company:

```bash
cd "$HOME/.agents/skills/stock-analysis"

# Score the full watchlist through the architecture/chokepoint lens
python3 analysis/serenity_chokepoint.py --watchlist

# Score selected symbols and include a user thesis/theme
python3 analysis/serenity_chokepoint.py NVDA.US CEG.US --thesis "AI infrastructure power and compute bottlenecks"

# JSON output for downstream review
python3 analysis/serenity_chokepoint.py NVDA.US --format json
```

For AI infrastructure or capital-expenditure cycle requests, read `references/ai-infrastructure-cycle.md` before interpreting the overlay. Use it to distinguish architecture relevance from cycle timing, revenue capture, supply response, crowding, and execution risk.

Quick data commands are allowed for lightweight user questions:

```bash
longbridge market-temp US --format json
longbridge quote SPY.US QQQ.US .VIX.US VIXM.US --format json
longbridge positions --format json
python3 -c "from watchlist_utils import load_watchlist; print(' '.join(load_watchlist()))"
```

## Required Workflow

For a focused stock or crypto support/resistance request, read [references/support-resistance.md](references/support-resistance.md). State the horizon and data cutoff; combine multi-window volume profiles with swings, former platforms and completed-bar moving averages. Distinguish nearest resistance from the major zone within the stated window. Use `scripts/volume_profile.py` for reproducible candle-based estimates and sensitivity checks. Historical volume is not current holdings or guaranteed selling pressure; technical zones are separate from intrinsic valuation. A levels-only request does not require account access or a full equity valuation run.

For watchlist, portfolio, or buy/sell requests, follow this order:

1. Market regime: sentiment, temperature, valuation, SPY/QQQ, spot VIX (.VIX.US), major divergences.
2. Data quality: quote freshness, k-line availability, financial statement completeness, EPS/FCF reliability.
3. Business quality: moat, ROIC/WACC, recurring revenue or sector fallback, quality trend.
4. Value trap detection: FCF, leverage, earnings quality, dividend sustainability, structural risk.
5. Valuation: DCF and Shiller/CAPE when data exists; PE/PEG/P-FCF/EV-EBITDA as fallbacks; Graham is reference-only.
6. Technical timing: RSI, MA trend, momentum, support/resistance, gap analysis, ATR stop.
7. Conflict resolution: market regime > business quality > valuation > technicals > short-term news.
8. Position management: total exposure target first, then individual symbol sizing.

For architecture/chokepoint requests, run this overlay before the normal workflow:

1. Architecture shift: identify the stack layer: storage/memory, optical/networking, compute, cloud/platform, power, AI application, financial rails, consumer/device, or unclassified.
2. Chokepoint test: supply tightness, substitution difficulty, and whether the market still misunderstands the node.
3. Evidence tiering: confirmed, reported, ecosystem mapping, or inference. Never promote inference to confirmed fact.
4. Category correction: state whether the company is being priced as the wrong type of business.
5. Validation path: identify the financial or operating evidence needed: capacity, prepayment, guidance, qualification, orders, pipeline growth, margins.
6. Capital-flow unlock: index inclusion, coverage, large holders, ADR/Nasdaq access, or liquidity path.
7. Negative screen: dilution, float unlocks, weak contracts, logo-only partnerships, or retail-exit financing.
8. Separate `research_priority` from `investment_confidence`. Low evidence can raise research priority, but it must not become high investment confidence.
9. Then run `analysis/analyze.py` for market regime, valuation, technical timing, and position sizing. The chokepoint overlay can raise research priority, but it does not override data-quality gates or risk limits.

For AI infrastructure and capital-expenditure cycle requests, add these gates after the chokepoint overlay and before the normal workflow:

1. Causal chain: map end usage and monetization to hyperscaler CapEx, supplier orders, shipments, revenue, margins, and FCF.
2. Cycle state: classify CapEx and demand as accelerating, digesting, decelerating, or contracting.
3. Revenue capture: distinguish direct infrastructure payees from platform payers and downstream applications; do not assume the same timing or valuation method.
4. Confirmation stack: require evidence beyond CapEx, including orders/backlog, pricing, inventory, utilization, gross margin, and FCF.
5. Supply response: compare qualified capacity and delivery timing with demand; announced capacity alone is not available supply.
6. Crowding: check ETF/ADR premiums, leverage, flows, concentration, positioning, and whether price has outrun the optimistic valuation case.
7. Valuation: use cycle-normalized earnings for cyclical suppliers and look-through valuation for ETFs; do not treat a theme label as valuation evidence.
8. Execution: separate new money from existing holdings, use staged entries, rebalance oversized winners, and define fundamental trim/exit triggers before acting.

Hard gates:

- CapEx is necessary but not sufficient. Never issue an aggressive buy-style action from CapEx growth alone.
- Do not promote a theme when orders, backlog, margins, inventory, or FCF contradict the thesis.
- Do not treat a single price decline, headline, or one-quarter CapEx change as a thesis break; require corroborating independent indicators.
- The AI cycle overlay can change research priority and timing, but it cannot bypass the normal data-quality, valuation, market-regime, or portfolio-risk gates.

## Input and report checks

- Check the exchange session, price source, and the data-quality warnings. During trading, an undated quote or a quote older than five minutes cannot support an entry. After the close the regular price must match the latest completed daily bar. A missing comparable prior session leaves the change unavailable.
- On `UNAVAILABLE` withhold trading actions. Treat the raw score and the model signal as diagnostics. Keep valuation-only signals separate from the overall assessment. Report excluded symbols, failed symbols and model disagreements separately.
- Use each statement field only on a verified currency basis. For positions use the USD summary plus original-currency subtotals. Unknown prices, costs and exchange rates must remain visible. Read equity Beta together with its market-value coverage. The metric excludes derivatives.
- US options use a single New York expiry instant for pricing and sensitivities. The standard close assumption is 16:00, with calendar half days checked for near expiries. Verify special settlements separately. Short legs have unverified collateral by default. Never infer cover from a contract symbol.
- The offline architecture overlay assigns research priority from descriptive text. Investment confidence stays low until independent evidence is reviewed.
- The daily strategy backtest aligns by US trading sessions. For timestamped signals, measure the next available eligible session from open to close. Older dated sessions without capture times are labeled separately. A zero sample count is unavailable evidence.

## Recommendation Wording

Keep the model signal internally compatible (`STRONG BUY`, `BUY`, `HOLD`, `SELL`), but present user-facing actions conservatively:

| Model Signal | User-Facing Action |
|--------------|--------------------|
| STRONG BUY | 小仓位试探 / 等待确认 |
| BUY | 观察买点 / 分批小仓位 |
| HOLD / WEAK HOLD | 持有观察 |
| SELL / STRONG SELL | 减仓 / 避免新增 |

If `data_quality.is_clean == false`, cap aggressive entries: downgrade buy-style signals to `HOLD`, lower confidence, and show the data-quality warnings.

For valuation reports, distinguish raw theme/moat premiums from effective premiums after caps and evidence adjustments. Downstream action logic should use effective premiums only; raw premiums are explanatory context.

## Position Management

The authoritative score-to-position mapping is `analysis/config.yaml` under `overall.score_to_position` and is implemented by `comprehensive_score_to_position()`.

| Comprehensive Score | Market State | Raw Target Position | Target Cash | Default Action |
|---------------------|--------------|---------------------|-------------|----------------|
| 80-100 | Extreme Greed | 10-25% | 75-90% | Reduce risk aggressively |
| 70-80 | Greed | 25-40% | 60-75% | Selective sell |
| 60-70 | Neutral-Bullish | 40-55% | 45-60% | Hold, trim weak names |
| 40-60 | Neutral | 50-65% | 35-50% | Hold / selective buy |
| 30-40 | Fear | 65-80% | 20-35% | Selective buy |
| 0-30 | Extreme Fear | 80-95% | 5-20% | Buy high-conviction names gradually |

The live model uses the local market temperature as a proxy for the table score, capped by the environment assessment. US inputs include the market-wide model. Other exchanges use available local sentiment and valuation. Allocation targets are model weights. Check cash, existing positions, option obligations and sector exposure before proposing account changes.

Execution discipline:

- Rebalance weekly by default, not daily.
- Ignore target changes below 5 percentage points.
- Move about 35% of the gap toward target per rebalance unless hard risk caps are breached.
- Keep at least 5% cash and never exceed 95% total position.
- Single stock max target is 15%; sector concentration target max is 30% unless explicitly justified.

## Output Structure

Use this structure for user-facing reports:

```markdown
# 股票分析报告
日期: YYYY-MM-DD HH:MM

## 结论
- 用户动作: 持有观察 / 分批小仓位 / 减仓 / 避免新增
- 模型信号: BUY / HOLD / SELL
- 置信度: HIGH / MEDIUM / LOW
- 数据质量: Clean / Incomplete, with warnings

## 市场环境
- 综合分数 / 市场状态 / 目标总仓位
- 关键风险: 估值、ATH、VIXM、情绪背离

## 标的概览
| Symbol | Price | Change | Score | Action | Risk | Data |
|--------|-------|--------|-------|--------|------|------|

## 重点分析
- 业务质量 / 护城河
- 估值区间 / 安全边际
- 技术位置 / 支撑阻力 / 缺口
- 风险和触发条件

## 仓位建议
- 当前总仓位 vs 目标总仓位
- 本周调整金额
- 优先买入、持有、减仓列表
```

## Longbridge CLI

See [the Longbridge CLI workflow](references/longbridge-cli.md) for regular-session closes, alternate financial statements, permission failures and optional research snapshots. The daily harness covers US entries. The watchlist entry point covers the configured markets.

## Data Sources

- Market, quote, k-line, positions, news: Longbridge CLI.
- Watchlist source of truth: `references/watchlist.json` via `watchlist_utils.load_watchlist()`.
- Engine config: `analysis/config.yaml`.
- Harness config: `harness/config.yaml`.
- Generated reports and data: `harness/data/` and `data/` are ignored by git.

## Tool Boundaries

- `analysis/analyze.py`: primary value-aware stock and portfolio analyzer.
- `analysis/serenity_chokepoint.py`: isolated architecture/chokepoint research overlay. It does not run portfolio sizing, Longbridge fetches, or harness jobs.
- `harness/stock-harness.sh`: isolated continuous review harness for daily reports, backtests, and metric adjustment. It is separate from both analysis tools.

## Reference Files

- Market regime and position sizing: `references/market-regime.md`, `references/position-management.md`.
- Value framework: `references/moat-analysis.md`, `references/roic-analysis.md`, `references/value-trap-detection.md`, `references/value-zone.md`.
- Architecture/chokepoint overlay: `references/serenity-chokepoint-framework.md`.
- AI infrastructure and capital-expenditure cycle: `references/ai-infrastructure-cycle.md`.
- Technical framework: `references/support-resistance.md` (stock/crypto zones and volume-profile calculation), `references/gap-theory.md`, `references/technical-indicators.md`.
- Quant engine details: `analysis/README.md`, `references/risk-metrics.md`, `references/valuation-metrics.md`, `references/multi-factor-model.md`.
- Validation and harness: `harness/README.md`, `harness/FINAL_OPTIMIZATION_REPORT.md`.

## Daily Harness

```bash
cd "$HOME/.agents/skills/stock-analysis/harness"
./stock-harness.sh --daily
./stock-harness.sh --backtest
./stock-harness.sh --adjust
./stock-harness.sh --report
```

Use the harness for continuous review, not as an auto-trading system. Review generated reports before making portfolio decisions.

## Disclaimer

This skill is for education and research. It does not provide personalized financial advice. Market data can be delayed or incomplete, and past performance does not imply future returns.
