"""Capture timestamped research inputs alongside a valuation."""

from datetime import datetime, timedelta, timezone

from analysis.longbridge_data import number
from harness.close_session import read_command


def research_snapshot(symbol, session_window=None):
    result = {}
    requests = {
        'forecast_eps': ('forecast-eps', symbol),
        'consensus_by_fiscal_period': ('consensus', symbol),
        'corporate_actions': ('corp-action', symbol),
    }
    if session_window:
        before, close = session_window
        requests['session_facts'] = ('facts', symbol, '--begin', before.isoformat(), '--end', close.isoformat(), '--limit', '20')
        requests['industry_valuation_rank'] = (
            'valuation-rank', symbol, '--start', (close.date() - timedelta(days=14)).strftime('%Y%m%d'),
            '--end', close.strftime('%Y%m%d'),
        )
    for kind, command in requests.items():
        payload = read_command(*command)
        if kind == 'session_facts' and isinstance(payload, list):
            events = []
            for row in payload:
                try:
                    occurred = datetime.fromisoformat(row['occur_time'].replace('Z', '+00:00'))
                    if before < occurred <= close:
                        events.append(row)
                except (TypeError, ValueError, KeyError, AttributeError):
                    continue
            payload = events
        result[kind] = {'source': command[0], 'captured_at': datetime.now(timezone.utc).isoformat(),
                        'status': 'available' if payload is not None else 'unavailable', 'data': payload}
    consensus = result['consensus_by_fiscal_period']['data']
    if isinstance(consensus, dict):
        result['forward_eps'] = [
            {'fiscal_year': period.get('fiscal_year'), 'fiscal_period': period.get('fiscal_period'),
             'report_type': consensus.get('current_period'), 'currency': consensus.get('currency'),
             'basis': field['key'], 'estimate': number(field['estimate'])}
            for period in consensus.get('list', []) for field in period.get('details', [])
            if field.get('key') in ('eps', 'normalized_eps') and field.get('is_released') is False
            and number(field.get('estimate')) is not None
        ]
    splits = result['corporate_actions']['data']
    if isinstance(splits, dict):
        result['stock_splits'] = [
            {'date': row.get('date'), 'description': row.get('act_desc')}
            for row in splits.get('items', []) if row.get('action') == 'StockSplit'
        ]
    return result
