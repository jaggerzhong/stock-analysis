---
name: stock-analysis
description: 'Test an investment thesis against alternatives, discover suppliers beyond the watchlist and connect unit economics, reverse DCF, risk capacity and evidence-based reviews. Use for 行业探索、产业链与卡点、观察表筛选、分析自选股、公司商业模式、估值与买卖区间、持仓及仓位建议, including 收盘复盘、行业周检、财报追踪、估值变化, AI infrastructure, cash-secured Sell Put and LEAPS stock replacement. Also covers market sentiment, watchlist backtests and focused stock or crypto technical levels (支撑阻力、缺口).'
---

# Stock Analysis

## Default US research and valuation comparisons

Use [V2.11](references/v211-baseline.json) at tag `v2.11-baseline` as the frozen stock selection research benchmark. Keep the V1 execution checks, conditional valuation coverage and daily forecast models separate. Evaluate future challengers against the frozen controls and label reused history.

For V2.11, 盈利预期修订与增长兑现, 剔除 SNDK 后的选股能力 or the 2022 watchlist stability study, follow the [V2.11 comparison](references/v211-selection.md). Lead with the ex-SNDK pool. Compare V1, V2.10, full and matched-calendar equal weights. Distinguish the issuer operating-profit model from dated analyst EPS revisions. Report forecast errors, selection quality, drawdown and stability separately. Identify post-study checks and keep daily decisions unchanged.

For V2.10, 补齐经营数据 or 第二档加仓确认, use the [V2.10 comparison](references/v210-recovery.md). Explain coverage changes, separate the earnings repair from the timing change, and compare against V1, V2.9 and equal weight. Report the main and stability decisions separately. The end-of-study reporting panel cannot supply historical trades. Keep daily research defaults and trading safeguards unchanged.

For the original V2.9 controls and 估值与后续收益, use the [V2.9 offline study](references/v29-selection.md). Report the frozen V1, V2.8 and equal-weight controls, separate the stock weights from the recovery calendar, and show the rolling, stress and valuation checks. Distinguish the two-stage primary rule from the retrospective first-stage check. Keep archived decisions, daily research defaults and execution safeguards unchanged.

For 美股收盘、观察表估值、三至五年收入增速与利润率、盈利上限、替换 V1、风险预算 or V2.8, follow the [V2.8 comparison](references/v28-growth.md). New US closes save `v28_research` alongside `v27_research` using the same inputs. Lead with coverage, model disagreements and the 3/5-year assumptions behind any large changes. State which issuers retain V2.7. Keep V1 decision safeguards in force. The V2.8B and cash-smoothing tests are exploratory. Do not choose a model based on repeated historical tests.

For V2.7, 市场计入增长、兑现能力与选股 or 行业集中度 see the [V2.7 workflow](references/v27-rollout.md). To disable the parallel study for a new run use `--research-model v27`. Show coverage, assumptions, absolute price position and execution evidence separately from benchmark-relative simulation. Preserve conditional V1 review, event holds and market limits. If blocked, state why and use the labeled controls. Use `--research-model v1` for a manual rollback. Historical replays always use the original archive.

For the V2.6 control use the [operating scenarios and portfolio replay](references/v26-research.md). Keep the price-independent 3/5-year operating forecasts, inverse hurdles, and position limits separate. Give the actual frequency of exceeding upside scenarios. Label research weights and any diagnostics added after observing outcomes. Preserve V1 daily decisions.

For 指引兑现、分析师预期修订、动态仓位、等权组合回撤 or V2.5 use the [delivery and portfolio study](references/v25-delivery.md). Distinguish management's initial guidance from same-quarter analyst revisions. Separate earnings, subsequent returns, portfolio risk and weekly valuation distance. Report the same-exposure control and the earlier test separately. V2.5 is research-only. Keep V1 as the decision control.

For 业绩超预期、预期差、公告前预警、买入后回撤 or V2.4 follow [the dated surprise study](references/v24-surprise.md). Separate the earnings event, price path after entry, and portfolio NAV. Historical Longbridge consensus has no frozen estimate timestamp and serves as an outcome label only. Keep predeclared and exploratory checks separate. No V2.4 signal or risk tilt is active by default.

For MRVL or BE valuation across 3, 5 and 7 years, reverse DCF, cash conversion or V2.3 weekly checks, use the [V2.3 duration and cash-flow study](references/v23-horizons.md). Show each duration, the matching earnings control, dated cash evidence and price-implied operating requirements. Keep targets and prices out of the operating forecast. Retain V2.2 as a control and V1 as the decision control. Never promote a horizon after viewing test errors.

For MRVL or BE three-year earnings, operating capacity, storage-cycle revisions or V2.2 weekly comparisons, follow the [V2.2 operating scenarios and replay](references/v22-operations.md). Keep V2.0 and V2.1 as frozen controls. Distinguish order commitments from supplier reservations, market opportunity, partnership ceilings and modeled new wins. Report the newly scored and previously reviewed issues separately, including misses.

For reverse engineering Z 先生's implied earnings, dynamic P/E or high-growth duration, run the [V2.1 historical comparison](references/v2-duration.md). Freeze the calibration before scoring. Report the matched V2 control, official-guidance control, flat P/E, coverage gaps and failed inversions. Keep the V2.1 overlay research-only.

For V2, Z 先生估值表, 闪迪拐点复盘 or comparisons of V1 and V2, use the [V2 research workflow](references/v2.md). Keep the V1 historical baseline. Produce the entire watchlist with V1 conditional levels, V2 research bands, missing-data reasons and risk flags. Distinguish an early alert, a price touch, a simulated position and an approved decision. Report both misses and improvements. A closer match to a published table does not establish performance.

## Investment decisions and learning

For a strategy, industry, candidate selection or complete investment case, use [the decision framework](references/investment-decisions.md). Start with the owner’s objective, alternative use of cash, holding period and loss constraint. Trace the causal path from demand through delivery to incremental cash per diluted share. Show where the market expectation could be wrong in either direction. Write the falsifier and next check before looking at outcomes. Separate research priority, valuation, account capacity and evidence of actual performance.

- AI industry or weekly coverage review: run `python3 -m harness.investment_lab map --theme ai` from the Skill root. Check gaps against primary customer, supplier and permitting evidence. The map is a starting inventory. Investigate alternatives and new companies outside it.
- For a dated screen, use `python3 -m harness.investment_lab cases BOOK.json --as-of YYYY-MM-DD`. Record inputs and unknowns according to [the case format](references/investment-decisions.md#case-format). The reinvestment DCF is an independent research diagnostic. Its implied **revenue** growth differs from the legacy implied **FCF** growth. No research mark changes a live valuation, sizing limit or watchlist by itself.
- For annual cash quality use `python3 -m harness.decision_replay CACHE --start YYYY-MM-DD --end YYYY-MM-DD` on the frozen archive. Prefer this strict first-disclosure test over the sector report’s first-observed-month summary. Distinguish synthetic examples, reconstructions and dated paper observations.
- For actual account comparisons require the latest full close snapshot and recheck newer events. A bare valuation file is a diagnostic only. Keep the stricter account or market limit, even when a model implies upside.

## Research entry points

Follow [the three-stage workflow](references/investment-research.md) for investment research. Choose the starting point from the user's question. For a complete request connect all three stages. For a focused request answer just that stage, checking any prerequisites that affect the conclusion.

| Request | Deliverable | Boundary |
|---|---|---|
| 1. 行业探索 · a theme, technology, project or bottleneck | Trace the physical chain, buyers, costs, regulation and end use. Propose named candidates with evidence, exclusions and the next check. | Stop at a proposed research watchlist unless more was requested. Research scores do not authorize edits, valuation calls or trades. |
| 2. 公司估值 · a company, thesis, valuation or price zone | Explain how it earns money, policy changes, intrinsic value, market expectations and conditional buy, hold, trim or exit criteria. | Verify company evidence even for direct ticker requests. Never invent actionable ranges to fill the table. |
| 3. 买卖策略 · an account, sizing, capital allocation or option plan | Recheck the thesis, valuation and market before comparing shares, cash, cash-secured puts and stock replacement within one account. | Use confirmed holdings or labeled scenarios. Show the binding constraint and permit zero additional exposure. No order placement. |

A requested full study should still report unresolved downstream steps and the specific evidence needed. Reuse dated evidence across stages and refresh only what has changed. Preserve current membership in [the watchlist](references/watchlist.json) unless the user asks to change it. A discovery request may look beyond existing names. Separate a product buyer from a shareholder buying securities.

Keep the following focused tools available independently. A market-only, chart-only or historical request does not require a full study or account access. Use current primary sources for operating, regulatory and financial claims. Identify assumptions, missing evidence and the decision date. All results are research support.

## Daily research and follow-up

For 收盘复盘、昨晚股市、自选股估值、行业变化、业绩更新、买卖点变化 or scheduling questions, follow [the operating guide](references/research-operations.md) and [the event review process](references/research-monitor.md). Start at the Skill root. Run each requested market separately. Include US and HK when the user asks for the entire current watchlist.

```bash
python3 -m harness.research_run --market US
python3 -m harness.research_run --market HK
python3 -m harness.research_run --market US --mode events
python3 -m harness.research_run --market US --mode weekly
python3 -m harness.research_run --replay /path/to/completed.json
```

- The default manual close uses the latest completed session, records current evidence and checks for post-close releases. Use `--scheduled` only for a scheduled slot. Suggest US Tuesday–Saturday 09:40 and HK Monday–Friday 16:40 Beijing time. The exchange calendar decides eligibility. No schedule is installed by the Skill.
- For an event check, scan new filings, earnings and news. Match the primary disclosure against the newly available statement and guidance. Keep unresolved releases on hold until reviewed. A policy or industry headline needs primary evidence. The weekly mode supplies a review checklist. Research the named indicators and falsifiers before claiming a change.
- Lead with market, exchange price date, collection time and coverage. Use the archived `changes`, latest event holds and market gaps. Report every name including missing and excluded entries. Separate price movement from changes in financial inputs, pricing models and dated assumptions. For frozen rows withhold executable levels, name the blocker and the next check. A raw model action cannot reverse a hold.
- For a full valuation list read [research coverage](references/valuation-coverage.md) and the close's `valuation_coverage`. Report the original execution gate separately. Only `conditional` rows support a non-executable price range for reassessment. Distinguish `review`, `scenario` and `missing` explicitly. Never invent an entry from a diagnostic, a historical P/E, or a raw discount. Never backfill old decisions.
- These commands do not access the account. For an account request recheck current data, most recent events and the user's actual limits separately. For direct company work use the same safeguards. Use the lower-level tools below for diagnostics.

## Sector scenarios and pre-event industry studies

When adding a company, follow the [watchlist expansion checks](references/sector-models.md#扩充观察表). Verify the dated forecast, industry assumptions, event coverage and issuer history together. Keep historical tests separate from the newly registered operating forecasts.

For 分行业估值、上车区间 and sector backtests read [sector methods](references/sector-models.md). Report both the primary gate and the separate sector scenarios saved by the close run. Show a paper observation band only with its sensitivity assumptions and limitations. A scenario is never an approved trade. If either basis is invalid, explain the missing evidence. For 产业爆发前的选股与后来业绩 read [the dated industry screen](references/industry-hindsight.md). Lock the eligible universe, announcement dates and criteria before joining outcomes. Include misses, operating cash flow, profitability and drawdowns separately from price returns. Never present a retrospective watchlist as a contemporaneous open-universe selection.

## DCF, CAPE and model comparison

For A+B、最大回撤、等权对照 or 剔除英伟达和超微电脑 follow [A+B portfolio risk tests](references/ab-risk.md). Use `python3 -m harness.ab_validation SOURCE OUTPUT` on a frozen monthly study for the net-trade comparison. Re-rank after both exclusions. Report the original test, filing corrections, stricter exploratory rule and same-cash control separately. Require higher net CAGR and a smaller daily maximum drawdown versus the same eligible equal-weight pool for a historical pass. Report concentration, coverage, resampling and recent partial periods separately. In US close reviews, read `leading_signals` for alerts and `ab_review` for research priorities. Even after a historical pass, preserve all live valuation holds. Never promote a tested allocation to trading on these results.

For 上调业绩指引、客户资本开支、订单爆发、提前识别机会 or tests excluding a winner, follow [leading indicators and controlled replays](references/leading-research.md). Inspect `leading_signals` in the US close. Distinguish same-period revisions, sequential guidance, comparable customer investment, new bookings and contract balances. Report missing coverage and persistence. Compare against the quarterly model and equal weight after re-ranking without the focus issuer. These experimental signals prompt review only.

For 增长拐点、成长拐点、能否抓住机会 or 漏选 read [growth inflections](references/inflection.md). Use `inflection_review` in a US close and `python3 -m harness.inflection_backtest SOURCE OUTPUT` on the same frozen A+B study. Preserve the existing portfolio and all execution holds. Report new alerts, confirmations, pricing, simulated weights, actual discount tests and adverse examples separately. Only `valuation_coverage.conditional` supports a conditional reassessment zone. Never present stress discounts as entries.

For 订单、产能、供需、现金流兑现前的盈利 or a comparison with the growth-inflection model, read [forward earnings](references/forward-earnings.md). Use `forward_review` alongside the two existing reviews. Run `python3 -m harness.forward_backtest SOURCE OUTPUT` on the identical frozen inputs. Compare common data and extra issuer disclosures separately. Distinguish absent cash history from negative cash. Check the full universe, exclusions, lead time, forecast errors and conditional discount fills before drawing conclusions. No tracking position or forward scenario is an order.

For 增长持续性、未来三至五年 or 剔除 SNDK, use [growth duration](references/growth-duration.md), the US close’s `duration_review` and `python3 -m harness.duration_backtest SOURCE OUTPUT`. Keep the forward model as the reference. Separate research alerts, operating evidence, model pricing and fills. Compare against all priced watchlist companies with usable history and the narrower eligible pools. Stop after the locked test, preserve holds and report insufficient evidence.

For underlying growth attribution, 预测偏差 or cross-version tests use the [quarterly and annual comparison](references/valuation-experiment.md). Run `python3 -m harness.growth_backtest` on frozen annual, SEC quarterly and daily price inputs. Separate alert dates, next-open simulated holdings, reviewed entry decisions and realized outcomes. Show both the fixed comparison pool and the independent pool, equal weight, costs, concentration, missed upside, drawdowns and results excluding the focal company. Report opportunities outside the portfolio and losing signals.

In current reports, stock CAPE is **risk context only**. Its absence, level, stability, percentile or disagreement must never change pricing, eligibility, ranking, discount calculations or execution checks. Read `valuation_lab.rows[].growth` for accelerated revenue and improving margins. Refresh assumptions from evidence on a change, never raise value automatically. Use `forecast_monitor` to evaluate each locked forecast against first comparable statements. Keep pending periods separate.

For 现金流折现加席勒估值、反向 DCF、新旧估值对比 or matched valuation backtests, follow [the comparison workflow](references/valuation-experiment.md). Use the current watchlist and the latest completed US and HK sessions. Report the primary review result first. The US close adds `valuation_lab` with a versioned operating forecast, same-company CAPE diagnostics, reverse growth and an annual comparison. Keep missing estimates blank with the reason. Treat any `paper_discount` only as a hypothetical sensitivity and never as a suggested entry, sizing input or options trigger.

Show coverage, same-pool ranking, equal-weight benchmark, actual discount hits and reviewed historical decisions separately. A zero-signal strategy has no measured return. Never assign historical performance from the annual model to the new quarterly forecasts. Preserve older snapshots on replay.

## Historical watchlist research

For watchlist strategy backtests, follow [the historical research workflow](references/watchlist-backtest.md) before the live workflow. Run `python3 -m harness.watchlist_backtest CACHE OUT` on frozen data. Keep actual archived recommendations, reconstructed annual financial screens and option sizing studies separate. Include every watchlist row with its coverage. Disclose current-list selection bias, unpriced contracts and any missing or inactive model. Compare the same holdings with and without a tactical sleeve and test timing at comparable average exposure. Do not adopt a new live threshold based on a backtest alone.

## Canonical Commands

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

- [Versioned research assumptions](references/valuation-baselines.json) are maintained independently of the live price and the valuation engine. Identify the source and date explicitly. A remembered range is a user-supplied hypothesis. Never represent it as recovered historical evidence or a model consensus. If unassigned, leave the research range blank and report any supported model estimates separately.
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

For architecture shifts, read [the AI framework](references/ai-infrastructure-cycle.md) when applicable. Prefer the structured opportunity map and dated evidence. The legacy `analysis/serenity_chokepoint.py` text score is only for reproducing old outputs. Its keyword matches, fixed evidence scores and theme argument cannot establish relevance, discovery or conviction.

Quick data commands are allowed for lightweight user questions:

```bash
longbridge market-temp US --format json
longbridge quote SPY.US QQQ.US .VIX.US VIXM.US --format json
longbridge positions --format json
python3 -c "from watchlist_utils import load_watchlist; print(' '.join(load_watchlist()))"
```

## Required Workflow

For a focused stock or crypto support/resistance request, read [references/support-resistance.md](references/support-resistance.md). State the horizon and data cutoff; combine multi-window volume profiles with swings, former platforms and completed-bar moving averages. Distinguish nearest resistance from the major zone within the stated window. Use `scripts/volume_profile.py` for reproducible candle-based estimates and sensitivity checks. Historical volume is not current holdings or guaranteed selling pressure; technical zones are separate from intrinsic valuation. A levels-only request does not require account access or a full equity valuation run.

### Industry exploration

Use [the industry screening criteria](references/investment-research.md) when deciding whom to track. For bottlenecks, use [the evidence tiers](references/serenity-chokepoint-framework.md). The offline text overlay only scores entries already on the watchlist. Discover other names separately from customer disclosures, filings, procurement records and verified supplier lists. Confirm their identity, product, economics and commercial evidence independently. For AI, read [the full lifecycle and cycle checks](references/ai-infrastructure-cycle.md). Distinguish announced demand from orders, delivery, productive use and operating cash. Check competing architectures, customer qualification, expansion, substitutes and concentration.

### Company valuation and account decisions

1. Verify issuer, session, financial periods, share basis, currency and data quality. Trace business economics, customer and supplier relationships, moat, ROIC versus cost of capital, free cash flow, leverage, dilution and structural risks. Check policy changes with effective dates.
2. Use the valuation entry point and review gates above. Compare intrinsic estimates, reverse DCF and conditional price zones. Keep overlays and technical levels separate. For multi-company summaries cover every requested name, including missing or excluded rows.
3. Before proposing an account action, apply market regime and total exposure constraints, then issuer, sector and account limits. Review SPY/QQQ, spot VIX, temperature, market valuation and material divergences as relevant. Use technical levels only for timing. A risk cap can reduce size to zero. Sentiment cannot repair a broken business thesis or set intrinsic value.
4. Run `analysis/analyze.py` for additional risk, technical and sizing diagnostics when those are requested. Preserve the distinction between its raw scores and approved valuation evidence. For sizing, report existing core, additional cash, pending obligations and risk after adverse outcomes.

### AI research safeguards

- For AI infrastructure distinguish spending by platform operators from equipment suppliers’ collections. Read the cash-flow section in [the sector workflow](references/sector-models.md). Reconcile rolling operating cash, cash capital spending and free cash flow with the prior four quarters. Report short-term deterioration, funding risk and the cash-quality bonus separately. A low FCF caused by higher investment alone does not invalidate the business thesis. Do not add back investment, increase the multiple or relax execution gates for the bonus.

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

Only after every research and account check passes, keep the model signal internally compatible (`STRONG BUY`, `BUY`, `HOLD`, `SELL`), but present user-facing actions conservatively:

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
- Default targets cap one issuer at 15% and a sector at 30%. The protected core plan and option checks enforce these limits on full share exposure, including pending purchases and possible assignment. A research thesis cannot waive them. Show any separately requested alternative limits only as a distinct scenario.

### Protected core and tactical capital

When the user requests a 70/20/10 plan, treat 70% as the core target subject to normal caps, 20% as a protected cash floor and 10% as an optional ceiling. Verify the account and subtract existing commitments first. Limit additions to the smallest remaining cash, issuer, sector, market and tranche allowance. A full sector can leave the entire tactical budget idle. Show any rotation that sells existing shares separately. Never silently fund the overlay from the core. For option requests report how many whole contracts fit before comparing premiums.

### Optional cash-secured Sell Put

For Sell Put or discounted stock acquisition requests, read [the cash-secured put workflow](references/cash-secured-put.md). First confirm the current stock buy zone, business quality, intended share count and willingness to accept assignment even after bad news. Compare buying shares now, waiting with cash and selling a fully funded put. Run `python3 -m analysis.cash_secured_put PLAN.json --valuation valuation.json` for dated research. Without a valuation file report hypothetical illustrations only. No naked puts, margin funding or orders in this workflow.

When comparing with LEAPS, check both workflows. Selling a put commits cash. A call confers a right and cannot secure the put. Use one settled account snapshot with outstanding assignments, exercise reserves and lower purchase budgets counted once. Never combine results from independent hypothetical transactions into a funded plan.

### Optional LEAPS stock replacement

For requests about freeing cash with long calls, replacing shares, or funding lower-price purchases, read [the replacement workflow](references/leaps-replacement.md). Run `python3 -m analysis.leaps_replacement PLAN.json` for hypothetical comparisons. For account research, supply the dated valuation files described there. Keep this separate from the stock-only strategy and its performance. Do not introduce derivatives into ordinary portfolio recommendations by default.

The cash comes from reducing existing shares. Buying a call alone consumes cash. Check unencumbered shares outside the protected core, quality, valuation, market exposure and loss budget before comparing the alternatives. Reassess a lower purchase independently using fresh evidence and remaining settled proceeds. Never count a premium as income or use hypothetical proceeds as available cash.

## Output Structure

Lead with the answer, as-of date and most important uncertainty. Use the requested sections from [the three-stage report](references/investment-research.md). Keep the evidence next to each claim. For a portfolio summary include market context, data quality, per-symbol prices, changes, scores, risk flags and conditional adjustments. Show raw model signals separately from user-facing actions. Include a next checkpoint or invalidation condition for each thesis. A theme-only answer should conclude with candidates and gaps.

## Longbridge CLI

See [the Longbridge CLI workflow](references/longbridge-cli.md) for regular-session closes, alternate financial statements, permission failures and optional research snapshots. Run separate close reports for US and HK. Do not combine exchange dates or currencies.

## Data Sources

- Market, quote, k-line, positions, news: Longbridge CLI.
- Watchlist source of truth: `references/watchlist.json` via `watchlist_utils.load_watchlist()`.
- Engine config: `analysis/config.yaml`.
- Harness config: `harness/config.yaml`.
- Generated reports and data: `harness/data/` and `data/` are ignored by git.

## Tool Boundaries

- `analysis/analyze.py`: primary value-aware stock and portfolio analyzer.
- `analysis/serenity_chokepoint.py`: isolated architecture/chokepoint research overlay. It does not run portfolio sizing, Longbridge fetches, or harness jobs.
- `harness/stock-harness.sh`: compatibility wrapper for the close workflow. Legacy direction backtests and adjustments require separate explicit commands. It is separate from both analysis tools.

## Reference Files

- Market regime and position sizing: `references/market-regime.md`, `references/position-management.md`.
- Value framework: `references/moat-analysis.md`, `references/roic-analysis.md`, `references/value-trap-detection.md`, `references/value-zone.md`.
- Architecture/chokepoint overlay: `references/serenity-chokepoint-framework.md`.
- AI infrastructure and capital-expenditure cycle: `references/ai-infrastructure-cycle.md`.
- Technical framework: `references/support-resistance.md` (stock/crypto zones and volume-profile calculation), `references/gap-theory.md`, `references/technical-indicators.md`.
- Quant engine details: `analysis/README.md`, `references/risk-metrics.md`, `references/valuation-metrics.md`, `references/multi-factor-model.md`.
- Validation and harness: `harness/README.md`, `harness/FINAL_OPTIMIZATION_REPORT.md`.

## Historical validation

Check the raw model with `python3 harness/value_backtest.py` and eligible, timely close observations separately with `python3 harness/value_backtest.py --reviewed`. Neither measures a funded portfolio or option strategy. See [the harness guide](harness/README.md). Do not run legacy direction backtests, calibration or account checks as part of daily research.

## Disclaimer

This skill is for education and research. It does not provide personalized financial advice. Market data can be delayed or incomplete, and past performance does not imply future returns.
