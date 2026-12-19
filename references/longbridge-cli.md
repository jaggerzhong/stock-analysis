# Longbridge CLI workflow

Validated with CLI 0.32.0. Use `longbridge COMMAND --help` to check arguments and `--schema` to inspect the advertised response. Scripts use `--format json` and check the exit code and expected fields. Permission and throttling errors can carry a business code and trace ID.

## Exchange close research

```bash
python3 harness/close_session.py
./harness/daily-summary.sh
./harness/daily-summary.sh --latest --research
python3 -m harness.research_run --market HK
python3 -m harness.research_run --market US --mode events
```

See [the operating guide](research-operations.md) for schedules, recovery, evidence and report paths. The trading calendar selects the completed local session, including half days. US and HK reports run independently. Regular closing prices use unadjusted daily bars and daily returns use comparable forward-adjusted bars. The comparison table identifies its own prior snapshot. Fundamentals, market temperature and estimates are snapshots at capture time. Events may postdate the close. A scheduled close skips dates without a newly completed session in Beijing. A missing close stays unavailable. Check the US breadth source against the corresponding SPX close.

## Financial statements and options

```bash
longbridge financial-report CEG.US --kind ALL --report qf --format json
longbridge financial-statement CEG.US --kind CF --report qf --format json
longbridge filing SPCX.US --count 20 --format json
longbridge option chain NVDA.US
longbridge option quote CONTRACT.US --format json
```

The aggregate financial report is tried first. Alternate statements fill explicitly mapped, comparable fields and record the report period, disclosure date, currency and source. Check the actual response shape when a US-region account returns a summary. A missing quarter stays missing until a comparable disclosure or an independently verified derivation supplies it. To derive a missing fourth quarter, verify that full-year and nine-month totals use the same consolidation and field definitions. Option chain access and contract quote access can differ. Both option report entry points preserve unavailable market value and P/L when a quote is missing. An accessible option quote can be supplemented with implied volatility, delta and open interest from calculated indexes.

## Optional research inputs

```bash
python3 harness/generate_valuation.py NVDA.US SNDK.US --research --output valuation.json
longbridge compare NVDA.US AMD.US --currency USD --format json
longbridge valuation-rank NVDA.US --start 20261101 --end 20261125 --format json
longbridge corp-action SNDK.US --format json
```

`--research` archives provider EPS forecast history, consensus by fiscal period and corporate actions with their capture times. With closing-session inputs it also captures facts between the previous and current regular closes, along with recent industry valuation ranks. The archive compares EPS estimates for matching fiscal periods, currency and EPS definitions. A reported split between snapshots flags a share-basis review. Check whether the provider's EPS already reflects any listed split before adjusting it. The provider's PE percentile and a percentile calculated from monthly observations use different sample sets. Industry ranks describe a cross-section of peers.

For an explicitly requested account suitability review, use `longbridge risk-assessment --format json`. [Longbridge release notes](https://open.longbridge.com/docs/cli/release-notes)

## Data quality and optional position metadata

The portfolio report converts to USD using the Longbridge exchange-rate snapshot when available. Review native subtotals and missing rates before using the combined value. Intraday quote timestamps must describe the regular session. Extended-hours timestamps cannot certify a regular quote.

Short-option collateral defaults to unverified. An enriched positions JSON file may include an account_id on each leg, unencumbered_shares on matching stock rows, and unencumbered_cash_usd as the account-wide free cash amount. These optional fields must already exclude other committed collateral. They are additional user-supplied inputs. No standard CLI response is presumed to include them. The report consumes collateral once per account in file order. Partial coverage does not remove single-leg risk. Maximum loss for an uncovered short call has a null numeric value and an explicit unbounded_loss flag.
