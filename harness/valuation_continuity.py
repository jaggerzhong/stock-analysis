"""Compare versioned per-share research assumptions without modifying model signals."""
from datetime import date
import json
import math
from pathlib import Path

BASELINES = Path(__file__).resolve().parents[1] / 'references' / 'valuation-baselines.json'


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def load_baselines(path=BASELINES):
    book = json.loads(path.read_text(encoding='utf-8'))
    try:
        policy = book['review_policy']
        for key in ('forecast_change_pct', 'fcf_change_pct', 'capex_change_pct', 'rate_change_bps', 'max_age_days'):
            if not positive(policy[key]):
                raise ValueError(f'Invalid review threshold: {key}')
        discounts = policy['discounts_pct']
        if not discounts or discounts != sorted(set(discounts)) or not all(positive(d) and d < 100 for d in discounts):
            raise ValueError('Invalid valuation discounts')
        for event in book.get('review_events', []):
            if event['symbol'] not in book['companies'] or not event['reason']:
                raise ValueError('Missing baseline or reason for review event')
            date.fromisoformat(event['as_of'])
        for symbol, versions in book['companies'].items():
            previous = date.min
            for index, record in enumerate(versions, 1):
                effective = date.fromisoformat(record['as_of'])
                low, high = record['range']
                if (record['version'] != index or effective <= previous or
                        not positive(low) or not positive(high) or high < low):
                    raise ValueError(f'Invalid range or version order: {symbol}')
                if not all(record[k] for k in ('currency', 'share_basis', 'source', 'reason', 'assumptions',
                                               'watch', 'reported_period')):
                    raise ValueError(f'Incomplete baseline: {symbol}')
                if not all(positive(record[k]) for k in ('ttm_fcf', 'ttm_capex', 'engine_cost_of_equity')):
                    raise ValueError(f'Invalid reference inputs: {symbol}')
                for key in ('forecast', 'historical_forecast'):
                    if key == 'historical_forecast' and key not in record:
                        continue
                    point = record[key]
                    if (not point['source'] or not point['period'] or not positive(point['normalized_eps'])
                            or date.fromisoformat(point.get('as_of', record['as_of'])) > effective):
                        raise ValueError(f'Invalid forecast: {symbol}')
                previous = effective
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f'Invalid valuation baseline file: {exc}') from exc
    return book


def pct(current, initial):
    if current is None or not positive(initial):
        return None
    return round(100 * (current / initial - 1), 4)


def split_dates(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('items'), list):
        return None
    dates = set()
    for event in payload['items']:
        if not isinstance(event, dict) or not event.get('action'):
            return None
        if event['action'] == 'StockSplit':
            stamp = str(event.get('date', '')).replace('-', '')
            try:
                dates.add(date.fromisoformat(f'{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}').isoformat())
            except ValueError:
                return None
    return sorted(dates)


def compare_baseline(row, record, policy, today, splits, events=()):
    """Thresholds flag review against the fixed reference, never reset at each close."""
    issues = []
    inputs = row.get('inputs') or {}
    review = row.get('valuation_review') or {}
    bridge = review.get('earnings_bridge') or {}
    result = dict(reference=record, policy=policy, diagnostic_only=True, review_reasons=issues,
                  split_dates=splits, price_change_pct=row.get('change_pct'))
    if not (review.get('issuer_check') or {}).get('matched'):
        issues.append('证券身份未确认')
    if inputs.get('statement_currency') != record['currency']:
        issues.append('币种未确认')
    if not positive(row.get('current_price')) or inputs.get('price_warning') or row.get('status') == 'data_error':
        issues.append('行情或数据不可用')
    if splits is None:
        issues.append('拆股记录不可用')
    elif any(record['as_of'] < day <= today for day in splits):
        issues.append('发生拆股，需重建每股口径')
    if issues:
        return dict(result, state='incomparable')
    lower, upper = record['range']
    mid = (lower + upper) / 2
    result.update(midpoint=mid, discount_pct=round(100*(1-row['current_price']/mid), 4))
    if row.get('financial_period') != record['reported_period']:
        issues.append('财报期变化或缺失')
    if (date.fromisoformat(today)-date.fromisoformat(record['as_of'])).days >= policy['max_age_days']:
        issues.append('已到定期复核日')
    if not row.get('data_quality_clean') or review.get('hold_reason'):
        issues.append('数据质量或现金流需复核')
    for event in events:
        if event['symbol'] == row['symbol'] and record['as_of'] <= event['as_of'] <= today:
            issues.append(f"{event['as_of']} {event['reason']}")
    for name, original, live, label in (
        ('fcf', record['ttm_fcf'], inputs.get('free_cash_flow'), '自由现金流'),
        ('capex', record['ttm_capex'], (inputs.get('cash_components') or {}).get('capex'), '资本开支')):
        delta = pct(live, original)
        result[name+'_change_pct'] = delta
        if delta is None or abs(delta) >= policy[name+'_change_pct']:
            issues.append(label+'变动达到阈值或缺失')
    cost = review.get('cost_of_equity')
    rate_delta = round(10000*(cost-record['engine_cost_of_equity']), 4) if positive(cost) else None
    result['engine_rate_change_bps'] = rate_delta
    if rate_delta is None or abs(rate_delta) >= policy['rate_change_bps']:
        issues.append('引擎折现率变化或缺失')

    for key in ('forecast', 'historical_forecast'):
        point = record.get(key)
        if not point:
            continue
        start = point.get('as_of', record['as_of'])
        current = bridge.get('next_normalized_eps')
        matched = (bridge.get('currency') == record['currency'] and
                   bridge.get('forecast_period') == point['period'] and current is not None
                   and not any(start < day <= today for day in splits))
        delta = pct(current, point['normalized_eps']) if matched else None
        result[key] = dict(as_of=start, period=point['period'], previous=point['normalized_eps'],
                           current=current if matched else None, change_pct=delta)
        if key == 'forecast':
            if delta is None:
                issues.append('缺少同一财季可比的调整后 EPS')
            elif abs(delta) >= policy['forecast_change_pct']:
                issues.append('同季调整后 EPS 变化达到阈值')
    result['state'] = 'review_due' if issues else 'tracking'
    if not issues:
        result['discount_levels'] = {str(d): round(mid*(1-d/100), 2) for d in policy['discounts_pct']}
    return result


def attach_baselines(report, fetch, book=None):
    book = load_baselines() if book is None else book
    today = report['date']
    for row in report['watchlist_assessments']:
        records = book['companies'].get(row['symbol'], [])
        record = next((r for r in reversed(records) if r['as_of'] <= today), None)
        if not record:
            row['continuity'] = dict(state='unassigned', diagnostic_only=True,
                                     price_change_pct=row.get('change_pct'))
            continue
        actions = fetch('corp-action', row['symbol'], '--all')
        row['continuity'] = compare_baseline(row, record, book['review_policy'], today, split_dates(actions),
                                             book.get('review_events', []))


def compare_previous(current, old, captured):
    """Compare archived assumptions, even when the generic engine has changed."""
    previous = old['reference']
    reference = current['reference']
    current.update(previous_range=previous['range'], previous_version=previous['version'],
                   previous_capture=captured, previous_as_of=previous['as_of'])
    if previous['version'] == reference['version'] and previous != reference:
        raise ValueError('Baseline edited in place. Restore the prior version and append a new dated version.')
    if previous['version'] > reference['version']:
        raise ValueError('Baseline version rollback would discard a recorded revision')
    if (current['state'] == 'incomparable' or previous['currency'] != reference['currency']
            or previous['share_basis'] != reference['share_basis']
            or any(previous['as_of'] < d <= reference['as_of'] for d in current['split_dates'])):
        current['revision_status'] = 'incomparable'
        return
    current.update(revision_status='unchanged' if previous == reference else 'revised',
                   midpoint_change_pct=pct(sum(reference['range']), sum(previous['range'])),
                   revision_reason='沿用同一版研究假设' if previous == reference else reference['reason'])


def render_continuity(report):
    """Render only persisted evidence. Replays must never consult today's assumptions."""
    def percent(value):
        return '—' if value is None else f'{value:+.2f}%'

    def eps_change(forecast):
        if forecast.get('as_of') == report['date'] and forecast.get('change_pct') == 0:
            return '登记值'
        return percent(forecast.get('change_pct'))

    def band(values):
        return '–'.join(f'{v:g}' for v in values) if values else '—'

    if not report.get('watchlist_assessments'):
        return '## 研究基准跟踪\n\n没有可用的估值快照，本次未比较。\n'
    heading = '## 研究基准跟踪 · ' + report['date']
    lines = [heading, '', '区间来自有日期的研究假设。折价按中枢计算，负值表示溢价。观察价仅作敏感性测算。', '',
             '| 标的 | 收盘日或报价日 | 价格 | 当日涨跌 | 上次区间 | 本次假设 | 中枢变化 | 同季 EPS 变化¹ | 中枢折价 | 状态 |',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|---|']
    notes, missing = [], []
    states = {'tracking': '跟踪中', 'review_due': '待复核', 'incomparable': '暂停比较'}
    for row in report['watchlist_assessments']:
        info = row.get('continuity') or {}
        symbol = row['symbol']
        if not info.get('reference'):
            missing.append(symbol)
            continue
        ref = info['reference']
        currency = ref['currency']
        forecast = info.get('forecast') or {}
        status = states[info['state']]
        if 'previous_version' not in info:
            status += ' · 首次登记'
        price = row.get('current_price')
        values = [symbol, row.get('price_date') or '—', f'{price:.2f}' if price else '—',
                  percent(info.get('price_change_pct')), band(info.get('previous_range')),
                  f"{currency} {band(ref['range'])}", percent(info.get('midpoint_change_pct')),
                  eps_change(forecast), percent(info.get('discount_pct')), status]
        lines.append('| ' + ' | '.join(values) + ' |')
        notes += ['', f"### {symbol} · v{ref['version']} · {ref['as_of']}", '',
                  f"- {ref['source']}。", '- ' + info.get('revision_reason', ref['reason']),
                  '- ' + ref['assumptions']]
        for key in ('forecast', 'historical_forecast'):
            point = info.get(key)
            if point and eps_change(point) == '登记值':
                notes.append(f"- {point['period']} 调整后 EPS 登记值为 {point['previous']:.4f}。")
            elif point and point['change_pct'] is not None:
                notes.append(f"- {point['period']} 调整后 EPS 相对 {point['as_of']} 从 "
                             f"{point['previous']:.4f} 变为 {point['current']:.4f}（{percent(point['change_pct'])}）。")
        if info.get('discount_levels'):
            levels = '，'.join(f'{k}% 折价 {v:.2f}' for k, v in info['discount_levels'].items())
            notes.append(f"- 中枢 {info['midpoint']:.2f} {currency}，{levels}。")
        if info['review_reasons']:
            notes.append('- 暂停折价阶梯，' + '、'.join(info['review_reasons']) + '。')
        notes.append('- 需人工核对 ' + '、'.join(ref['watch']) + '。')
    if not notes:
        lines = [heading, '', '本次快照没有已登记的研究区间。']
    else:
        lines += ['', '¹ 相对本版登记日的同季调整后预测。首次登记没有可比较的历史版本。', *notes]
    if missing:
        lines += ['', '未登记研究基准的标的包括 ' + '、'.join(missing) + '。']
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    import sys
    print(render_continuity(json.loads(Path(sys.argv[1]).read_text())))
