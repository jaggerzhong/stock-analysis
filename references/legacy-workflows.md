# 旧版研究与诊断索引

普通研究先看 [Skill 入口](../SKILL.md) 和 [完整流程](investment-workflow.md)。以下命令从 Skill 根目录运行，用于指定版本复算、专项验证或单项诊断。历史假设、阈值与输出只解释各自版本。当前交易状态始终以当期完整快照和后续事件复核为准。

| 需求 | 入口 |
|---|---|
| 固定版本复算、周报对照 | [选股和估值实验](#版本对照) |
| 历史行业筛选、拐点、订单与融资研究 | [分行业研究](#sector-scenarios-and-pre-event-industry-studies)、[增长及风险实验](#dcf-cape-and-model-comparison) |
| 观察表和账户诊断、指定日期的模型估值 | [兼容命令](#兼容命令) |
| 公司登记假设、旧估值差异、现金流纠偏 | [历史登记](#company-research-baselines-v54)、[模型诊断](#model-diagnostics) |
| 原模型措辞和仓位纪律 | [信号](#recommendation-wording)、[仓位](#position-management) |

## 版本对照

复现旧实验时按原计划选取输入和对照组。同一段历史重复用于开发时要披露。若只想阅读已归档的原始收盘报告，用 `python3 -m harness.research_run --replay FILE.json`。

Use [V2.11](v211-baseline.json) at tag `v2.11-baseline` as the frozen stock selection research benchmark. Keep the V1 execution checks, conditional valuation coverage and daily forecast models separate. Evaluate future challengers against the frozen controls and label reused history.

For V2.12, 估值分歧 or 上车区间过于保守, use the [valuation and entry study](v212-valuation.md). Keep V2.11 frozen. Report the paired valuation gap, realized three-year forecasts, funded replay and first-touch samples separately. Label reconstructed historical entry levels and post-study tests. Use the full reviewed watchlist for current research and preserve every execution gate.

For V2.11, 盈利预期修订与增长兑现, 剔除 SNDK 后的选股能力 or the 2022 watchlist stability study, follow the [V2.11 comparison](v211-selection.md). Lead with the ex-SNDK pool. Compare V1, V2.10, full and matched-calendar equal weights. Distinguish the issuer operating-profit model from dated analyst EPS revisions. Report forecast errors, selection quality, drawdown and stability separately. Identify post-study checks and keep daily decisions unchanged.

For V2.10, 补齐经营数据 or 第二档加仓确认, use the [V2.10 comparison](v210-recovery.md). Explain coverage changes, separate the earnings repair from the timing change, and compare against V1, V2.9 and equal weight. Report the main and stability decisions separately. The end-of-study reporting panel cannot supply historical trades. Keep daily research defaults and trading safeguards unchanged.

For the original V2.9 controls and 估值与后续收益, use the [V2.9 offline study](v29-selection.md). Report the frozen V1, V2.8 and equal-weight controls, separate the stock weights from the recovery calendar, and show the rolling, stress and valuation checks. Distinguish the two-stage primary rule from the retrospective first-stage check. Keep archived decisions, daily research defaults and execution safeguards unchanged.

For the archived V2.8 study of 三至五年收入增速与利润率、盈利上限 and 风险预算, follow the [V2.8 comparison](v28-growth.md). New US closes save `v28_research` alongside `v27_research` using the same inputs. Lead with coverage, model disagreements and the 3/5-year assumptions behind any large changes. State which issuers retain V2.7. Keep V1 decision safeguards in force. The V2.8B and cash-smoothing tests are exploratory. Do not choose a model based on repeated historical tests.

For V2.7, 市场计入增长、兑现能力与选股 or 行业集中度 see the [V2.7 workflow](v27-rollout.md). To disable the parallel study for a new run use `--research-model v27`. Show coverage, assumptions, absolute price position and execution evidence separately from benchmark-relative simulation. Preserve conditional V1 review, event holds and market limits. If blocked, state why and use the labeled controls. Use `--research-model v1` for a manual rollback. Historical replays always use the original archive.

For the V2.6 control use the [operating scenarios and portfolio replay](v26-research.md). Keep the price-independent 3/5-year operating forecasts, inverse hurdles, and position limits separate. Give the actual frequency of exceeding upside scenarios. Label research weights and any diagnostics added after observing outcomes. Preserve V1 daily decisions.

For 指引兑现、分析师预期修订、动态仓位、等权组合回撤 or V2.5 use the [delivery and portfolio study](v25-delivery.md). Distinguish management's initial guidance from same-quarter analyst revisions. Separate earnings, subsequent returns, portfolio risk and weekly valuation distance. Report the same-exposure control and the earlier test separately. V2.5 is research-only. Keep V1 as the decision control.

For 业绩超预期、预期差、公告前预警、买入后回撤 or V2.4 follow [the dated surprise study](v24-surprise.md). Separate the earnings event, price path after entry, and portfolio NAV. Historical Longbridge consensus has no frozen estimate timestamp and serves as an outcome label only. Keep predeclared and exploratory checks separate. No V2.4 signal or risk tilt is active by default.

For MRVL or BE valuation across 3, 5 and 7 years, reverse DCF, cash conversion or V2.3 weekly checks, use the [V2.3 duration and cash-flow study](v23-horizons.md). Show each duration, the matching earnings control, dated cash evidence and price-implied operating requirements. Keep targets and prices out of the operating forecast. Retain V2.2 as a control and V1 as the decision control. Never promote a horizon after viewing test errors.

For MRVL or BE three-year earnings, operating capacity, storage-cycle revisions or V2.2 weekly comparisons, follow the [V2.2 operating scenarios and replay](v22-operations.md). Keep V2.0 and V2.1 as frozen controls. Distinguish order commitments from supplier reservations, market opportunity, partnership ceilings and modeled new wins. Report the newly scored and previously reviewed issues separately, including misses.

For reverse engineering Z 先生's implied earnings, dynamic P/E or high-growth duration, run the [V2.1 historical comparison](v2-duration.md). Freeze the calibration before scoring. Report the matched V2 control, official-guidance control, flat P/E, coverage gaps and failed inversions. Keep the V2.1 overlay research-only.

For V2, Z 先生估值表, 闪迪拐点复盘 or comparisons of V1 and V2, use the [V2 research workflow](v2.md). Keep the V1 historical baseline. Produce the entire watchlist with V1 conditional levels, V2 research bands, missing-data reasons and risk flags. Distinguish an early alert, a price touch, a simulated position and an approved decision. Report both misses and improvements. A closer match to a published table does not establish performance.

## Sector scenarios and pre-event industry studies

When adding a company, follow the [watchlist expansion checks](sector-models.md#扩充观察表). Verify the dated forecast, industry assumptions, event coverage and issuer history together. Keep historical tests separate from the newly registered operating forecasts.

For 分行业估值、上车区间 and sector backtests read [sector methods](sector-models.md). Report both the primary gate and the separate sector scenarios saved by the close run. Show a paper observation band only with its sensitivity assumptions and limitations. A scenario is never an approved trade. If either basis is invalid, explain the missing evidence. For 产业爆发前的选股与后来业绩 read [the dated industry screen](industry-hindsight.md). Lock the eligible universe, announcement dates and criteria before joining outcomes. Include misses, operating cash flow, profitability and drawdowns separately from price returns. Never present a retrospective watchlist as a contemporaneous open-universe selection.

## DCF, CAPE and model comparison

For A+B、最大回撤、等权对照 or 剔除英伟达和超微电脑 follow [A+B portfolio risk tests](ab-risk.md). Use `python3 -m harness.ab_validation SOURCE OUTPUT` on a frozen monthly study for the net-trade comparison. Re-rank after both exclusions. Report the original test, filing corrections, stricter exploratory rule and same-cash control separately. Require higher net CAGR and a smaller daily maximum drawdown versus the same eligible equal-weight pool for a historical pass. Report concentration, coverage, resampling and recent partial periods separately. In US close reviews, read `leading_signals` for alerts and `ab_review` for research priorities. Even after a historical pass, preserve all live valuation holds. Never promote a tested allocation to trading on these results.

For 上调业绩指引、客户资本开支、订单爆发、提前识别机会 or tests excluding a winner, follow [leading indicators and controlled replays](leading-research.md). Inspect `leading_signals` in the US close. Distinguish same-period revisions, sequential guidance, comparable customer investment, new bookings and contract balances. Report missing coverage and persistence. Compare against the quarterly model and equal weight after re-ranking without the focus issuer. These experimental signals prompt review only.

For 增长拐点、成长拐点、能否抓住机会 or 漏选 read [growth inflections](inflection.md). Use `inflection_review` in a US close and `python3 -m harness.inflection_backtest SOURCE OUTPUT` on the same frozen A+B study. Preserve the existing portfolio and all execution holds. Report new alerts, confirmations, pricing, simulated weights, actual discount tests and adverse examples separately. Only `valuation_coverage.conditional` supports a conditional reassessment zone. Never present stress discounts as entries.

For 订单、产能、供需、现金流兑现前的盈利 or a comparison with the growth-inflection model, read [forward earnings](forward-earnings.md). Use `forward_review` alongside the two existing reviews. Run `python3 -m harness.forward_backtest SOURCE OUTPUT` on the identical frozen inputs. Compare common data and extra issuer disclosures separately. Distinguish absent cash history from negative cash. Check the full universe, exclusions, lead time, forecast errors and conditional discount fills before drawing conclusions. No tracking position or forward scenario is an order.

For 增长持续性、未来三至五年 or 剔除 SNDK, use [growth duration](growth-duration.md), the US close’s `duration_review` and `python3 -m harness.duration_backtest SOURCE OUTPUT`. Keep the forward model as the reference. Separate research alerts, operating evidence, model pricing and fills. Compare against all priced watchlist companies with usable history and the narrower eligible pools. Stop after the locked test, preserve holds and report insufficient evidence.

For underlying growth attribution, 预测偏差 or cross-version tests use the [quarterly and annual comparison](valuation-experiment.md). Run `python3 -m harness.growth_backtest` on frozen annual, SEC quarterly and daily price inputs. Separate alert dates, next-open simulated holdings, reviewed entry decisions and realized outcomes. Show both the fixed comparison pool and the independent pool, equal weight, costs, concentration, missed upside, drawdowns and results excluding the focal company. Report opportunities outside the portfolio and losing signals.

In current reports, stock CAPE is **risk context only**. Its absence, level, stability, percentile or disagreement must never change pricing, eligibility, ranking, discount calculations or execution checks. Read `valuation_lab.rows[].growth` for accelerated revenue and improving margins. Refresh assumptions from evidence on a change, never raise value automatically. Use `forecast_monitor` to evaluate each locked forecast against first comparable statements. Keep pending periods separate.

For 现金流折现加席勒估值、反向 DCF、新旧估值对比 or matched valuation backtests, follow [the comparison workflow](valuation-experiment.md). Use the current watchlist and the latest completed US and HK sessions. Report the primary review result first. The US close adds `valuation_lab` with a versioned operating forecast, same-company CAPE diagnostics, reverse growth and an annual comparison. Keep missing estimates blank with the reason. Treat any `paper_discount` only as a hypothetical sensitivity and never as a suggested entry, sizing input or options trigger.

Show coverage, same-pool ranking, equal-weight benchmark, actual discount hits and reviewed historical decisions separately. A zero-signal strategy has no measured return. Never assign historical performance from the annual model to the new quarterly forecasts. Preserve older snapshots on replay.

## Historical watchlist research

For watchlist strategy backtests, follow [the historical research workflow](watchlist-backtest.md) before the live workflow. Run `python3 -m harness.watchlist_backtest CACHE OUT` on frozen data. Keep actual archived recommendations, reconstructed annual financial screens and option sizing studies separate. Include every watchlist row with its coverage. Disclose current-list selection bias, unpriced contracts and any missing or inactive model. Compare the same holdings with and without a tactical sleeve and test timing at comparable average exposure. Do not adopt a new live threshold based on a backtest alone.

## 兼容命令

单项诊断只核对所需的指标。账户访问只用于用户要求的持仓分析。下面的旧估值参数按归档版本解释，当前复核请读 [研究覆盖与交易约束](valuation-coverage.md)。

Use the analyzer below for stock diagnostics and explicitly requested portfolio analysis. Only use position or account commands when required for the requested account work.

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

For stand-alone model diagnostics or a dated valuation replay, use the lower-level valuation entry point. Check the latest event scan before applying any live diagnostic. A live run records the New York information date, regular-session quote date, financial period, model inputs, candidates and headline range.

```bash
python3 harness/generate_valuation.py NVDA.US AAPL.US --output valuation.json
python3 harness/generate_valuation.py --date YYYY-MM-DD NVDA.US --output replay.json
python3 harness/value_backtest.py --as-of YYYY-MM-DD
```

A past date replays an immutable local vintage from `harness/data/valuation-history`. When no vintage covers the requested stocks, report the gap. Keep the capture date distinct from the most recent close. Inspect `candidate_values` and `revision` before explaining any change. In 5.5 a missing earnings check or wide disagreement between DCF and earnings estimates (smaller below 55% of larger) withholds reviewed entry levels. The threshold is a review convention. An interval based on one model is a sensitivity range. For the configured cyclical stocks, DCF uses mean FCF from five consecutive fiscal years including losses, with flat first-stage growth. Compare its trailing-cash-flow scenario and discount-rate sensitivities. Withhold the headline range if normalized and trailing scenarios trigger the same 55% disagreement threshold. For other stocks use trailing FCF and a three-year FCF CAGR capped at ±20%, with an explicit flat-growth assumption if the history cannot support CAGR. CAPE needs ten real annual EPS observations. For historical risk context, compare the interquartile range of at least 36 stable prior monthly same-stock CAPEs in five years. Retain it as a diagnostic if either five-year earnings mean is nonpositive or one exceeds twice the other. These settings are research assumptions.

### Company research baselines (v5.4)

For valuation, revision and buy-zone questions read `continuity` before interpreting model outputs. Keep the documented company range, model estimates and hypothetical discounts on separate lines. Run `python3 harness/generate_valuation.py --continuity-report comparison.md --output valuation.json GOOGL.US NVDA.US` with the appropriate close file and price date for a close-based comparison. The daily report includes this section automatically.

- [Versioned research assumptions](valuation-baselines.json) are maintained independently of the live price and the valuation engine. Identify the source and date explicitly. A remembered range is a user-supplied hypothesis. Never represent it as recovered historical evidence or a model consensus. If unassigned, leave the research range blank and report any supported model estimates separately.
- Compare the previous archived baseline, current range and midpoint change, daily quote return, and same-fiscal-quarter normalized EPS change since registration. Show any older forecast comparison separately with its date. The first capture has no previous version. A new model version or a different forecast horizon cannot by itself justify a change in company value.
- Compute hypothetical discount levels once from the research midpoint. Never subtract a second safety margin from a stress case or use a discount as a buy signal. For `review_due`, list the evidence requiring review and suppress discount levels. For `incomparable`, withhold valuation comparisons and discount calculations. Always respect pricing, market and quality gates.
- Compare against the fixed reference rather than yesterday's values so gradual drift accumulates. Default review conventions are a new financial period, a 10% absolute change in same-quarter forecast EPS, 20% in TTM FCF or capex, 100 bp in the engine's cost of equity, or 100 days elapsed. The last rate is distinct from any company model WACC. These are configurable review thresholds, not backtested optimal parameters.
- Review company-specific `watch` items manually, including competitive position, policy and industry changes. Log verified material events under `review_events` as objects with `symbol`, ISO `as_of` and a sourced `reason`. Events effective since registration pause the discount ladder until a later dated review. Do not infer an absence of risks from an empty event list.
- To establish or revise an assumption, append a dated version under the symbol, using the existing records as a schema. Include the reason, sources, financial period, currency and share basis, baseline inputs and review points. Never rewrite an old version or change the range automatically. After a split establish a new share basis. Only use positive, verified financial inputs for this screening policy. Historical replays rely exclusively on their archived data.

### Model diagnostics

Read `valuation_review` on live reports before quoting a range. Keep each of these checks separate from pricing votes.

- Verify issuer, close and currency. For separate US/HK closes run `python3 harness/close_session.py --output hk.json 2513.HK` or the corresponding US list. Pass the resulting file and its exchange-local date to `generate_valuation.py --close-quotes FILE --price-date YYYY-MM-DD`. Allow for the HK closing auction through 16:10 or 12:10 on half days. Match Longbridge static names against the watchlist names or explicit issuer_aliases.
- Explain `implied_growth` as the first five years of FCF growth that reproduce the price under the same discount and transition assumptions. The solver brackets −50% through +100%. Show the starting FCF, especially when the base is a five-year mean. Report the five-year median and trailing scenarios for cyclical stocks. A nonpositive median has no positive-FCF DCF value.
- For `earnings_bridge` use three reported quarters plus one consensus quarter. Verify currency, released flags and contiguous periods. Reconcile four baseline quarters of EPS (5% or 0.02 absolute tolerance) and revenue (2%) separately. The 15/20/25 times normalized EPS grid is a sensitivity exercise. Do not present it as an issuer-specific fair multiple or four future quarters.
- Suppress headline valuations when trailing FCF is nonpositive or a loss in the growth history forced a flat DCF. For turnarounds disclose the rolling sales proxy for year one, FCF margin and growth for years 2–5 in each scenario. For capex at least half of operating cash flow, retaining 100/75/50% of current capex models hypothetical reinvestment levels at unchanged operating cash flow and flat initial growth. This provides no observed maintenance/growth split. All grids are research conventions.
- SEC cash-flow records in `references/sec-cash-flows.json` are manually verified USD millions from consolidated annual and interim filings. Each triplet is prior fiscal year, current YTD and comparable prior YTD. Apply only to the exact issuer and fiscal period on or after verification. Refresh from new filings before extending coverage. Retain a discrepancy warning when the provider differs by more than both $2m and 0.5%. Keep missing data visible and never overwrite a historical vintage.

Check `pricing_models` for the methods actually setting the interval. For 5.5, DCF sets the range and a verified `earnings_check` uses four reported quarters of EPS and the same company's historical P/E. A positive decision still requires clean statements, agreement, a valid close and all other review checks. Preserve the original dual-family check when replaying 5.4. Inspect `model_diagnostics`, `data_quality_warnings` and `filing_check` for missing inputs. When US statements are empty the engine checks issuer filings and records whether a periodic filing is available for manual extraction. Use the full returned S&P 500 constituent set for US market breadth, and report watchlist breadth separately. Record the sign convention for PE percentiles (cheaper than 99% of history corresponds to the 1st percentile).

Keep analyst base and stress ranges on separate rows with explicit EPS, multiples, share/split basis, fiscal period and source. Supply them with `--scenarios PATH` as a JSON list of `symbol, name, as_of, valid_until, fiscal_period, eps_basis, currency, eps, multiple, source, author`; both numeric intervals have two endpoints. Compare the same scenario and share basis across dates. For US equity valuation validation, inspect 6-, 12- and 24-month forward adjusted returns relative to SPY and report pending and missing observations separately. Compare like model versions. For dividend-reinvested returns supply `--total-return-csv PATH` with dated positive total-return indices for each stock and SPY.US.

For architecture shifts, read [the AI framework](ai-infrastructure-cycle.md) when applicable. Prefer the structured opportunity map and dated evidence. The legacy `analysis/serenity_chokepoint.py` text score is only for reproducing old outputs. Its keyword matches, fixed evidence scores and theme argument cannot establish relevance, discovery or conviction.

Use only the requested market diagnostic. The positions command requires an account request.

```bash
longbridge market-temp US --format json
longbridge quote SPY.US QQQ.US .VIX.US VIXM.US --format json
longbridge positions --format json
python3 -c "from watchlist_utils import load_watchlist; print(' '.join(load_watchlist()))"
```

## Input and report checks

- Check the exchange session, price source, and the data-quality warnings. During trading, an undated quote or a quote older than five minutes cannot support an entry. After the close the regular price must match the latest completed daily bar. A missing comparable prior session leaves the change unavailable.
- On `UNAVAILABLE` withhold trading actions. Treat the raw score and the model signal as diagnostics. Keep valuation-only signals separate from the overall assessment. Report excluded symbols, failed symbols and model disagreements separately.
- Use each statement field only on a verified currency basis. For positions use the USD summary plus original-currency subtotals. Unknown prices, costs and exchange rates must remain visible. Read equity Beta together with its market-value coverage. The metric excludes derivatives.
- US options use a single New York expiry instant for pricing and sensitivities. The standard close assumption is 16:00, with calendar half days checked for near expiries. Verify special settlements separately. Short legs have unverified collateral by default. Never infer cover from a contract symbol.
- The offline architecture overlay assigns research priority from descriptive text. Investment confidence stays low until independent evidence is reviewed.
- The daily strategy backtest aligns by US trading sessions. For timestamped signals, measure the next available eligible session from open to close. Older dated sessions without capture times are labeled separately. A zero sample count is unavailable evidence.

## Recommendation Wording

Only after every research and account check passes, translate the raw signal for the reader using the table below.

| Model Signal | User-Facing Action |
|--------------|--------------------|
| STRONG BUY | 小仓位试探 / 等待确认 |
| BUY | 观察买点 / 分批小仓位 |
| HOLD / WEAK HOLD | 持有观察 |
| SELL / STRONG SELL | 减仓 / 避免新增 |

If `data_quality.is_clean == false`, downgrade buy-style signals to `HOLD`, lower confidence, and show the data-quality warnings.

For valuation reports, distinguish raw theme/moat premiums from effective premiums after caps and evidence adjustments. Downstream action logic should use effective premiums only. Raw premiums are explanatory context.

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

Apply the following constraints when assessing a proposed change.

- Rebalance weekly by default, not daily.
- Ignore target changes below 5 percentage points.
- Move about 35% of the gap toward target per rebalance unless hard risk caps are breached.
- Keep at least 5% cash and never exceed 95% total position.
- Default targets cap one issuer at 15% and a sector at 30%. The protected core plan and option checks enforce these limits on full share exposure, including pending purchases and possible assignment. A research thesis cannot waive them. Show any separately requested alternative limits only as a distinct scenario.

### Protected core and tactical capital

When the user requests a 70/20/10 plan, treat 70% as the core target subject to normal caps, 20% as a protected cash floor and 10% as an optional ceiling. Verify the account and subtract existing commitments first. Limit additions to the smallest remaining cash, issuer, sector, market and tranche allowance. A full sector can leave the entire tactical budget idle. Show any rotation that sells existing shares separately. Never silently fund the overlay from the core. For option requests report how many whole contracts fit before comparing premiums.

### Optional cash-secured Sell Put

For Sell Put or discounted stock acquisition requests, read [the cash-secured put workflow](cash-secured-put.md). First confirm the current stock buy zone, business quality, intended share count and willingness to accept assignment even after bad news. Compare buying shares now, waiting with cash and selling a fully funded put. Run `python3 -m analysis.cash_secured_put PLAN.json --valuation valuation.json` for dated research. Without a valuation file report hypothetical illustrations only. No naked puts, margin funding or orders in this workflow.

When comparing with LEAPS, check both workflows. Selling a put commits cash. A call confers a right and cannot secure the put. Use one settled account snapshot with outstanding assignments, exercise reserves and lower purchase budgets counted once. Never combine results from independent hypothetical transactions into a funded plan.

### Optional LEAPS stock replacement

For requests about freeing cash with long calls, replacing shares, or funding lower-price purchases, read [the replacement workflow](leaps-replacement.md). Run `python3 -m analysis.leaps_replacement PLAN.json` for hypothetical comparisons. For account research, supply the dated valuation files described there. Keep this separate from the stock-only strategy and its performance. Do not introduce derivatives into ordinary portfolio recommendations by default.

The cash comes from reducing existing shares. Buying a call alone consumes cash. Check unencumbered shares outside the protected core, quality, valuation, market exposure and loss budget before comparing the alternatives. Reassess a lower purchase independently using fresh evidence and remaining settled proceeds. Never count a premium as income or use hypothetical proceeds as available cash.

## Historical validation

Check the raw model with `python3 harness/value_backtest.py` and eligible, timely close observations separately with `python3 harness/value_backtest.py --reviewed`. Neither measures a funded portfolio or option strategy. See [the harness guide](../harness/README.md). Do not run legacy direction backtests, calibration or account checks as part of daily research.
