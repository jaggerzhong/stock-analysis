#!/usr/bin/env python3
"""
Option Analysis Script for Harness
Analyzes option positions from longbridge positions JSON.
"""

import sys
import json
import argparse
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from datetime import datetime

# Standardized import path
SKILL_DIR = Path(__file__).parent.parent.resolve()
sys.path.insert(0, str(SKILL_DIR))

from analysis.analyze import StockAnalyzer
from analysis.engine import OptionAnalyzer
from analysis.portfolio import check_collateral


def main():
    parser = argparse.ArgumentParser(description='Analyze option positions')
    parser.add_argument('--positions', '-p', required=True, help='Path to positions JSON file')
    parser.add_argument('--output', '-o', help='Output markdown file path')
    parser.add_argument('--json', action='store_true', help='Output JSON instead of markdown')
    args = parser.parse_args()

    # Load positions
    positions_file = Path(args.positions)
    if not positions_file.exists():
        print(f"Error: Positions file not found: {positions_file}")
        return 1

    with open(positions_file) as f:
        positions = json.load(f)

    # Parse option positions
    options = OptionAnalyzer.parse_positions(positions)

    analyzer = StockAnalyzer()
    with redirect_stdout(sys.stderr) if args.json else nullcontext():
        analyses = [analyzer.analyze_option_position(option) for option in options]
    check_collateral(positions, options, analyses)
    priced = [item for item in analyses if item['market_value'] is not None]

    # Output
    if args.json:
        output_data = {
            'analysis_date': datetime.now().isoformat(),
            'option_positions': analyses,
            'summary': {
                'total_options': len(analyses),
                'priced_options': len(priced),
                'total_market_value': sum(a['market_value'] for a in priced) if len(priced) == len(analyses) else None,
                'total_pnl': sum(a['pnl'] for a in priced) if len(priced) == len(analyses) else None,
            }
        }
        print(json.dumps(output_data, indent=2, allow_nan=False))
        return 0

    # Generate markdown report
    lines = []
    lines.append(f"### 期权持仓分析\n\n有合约报价 {len(priced)}/{len(analyses)}。\n")

    if not analyses:
        lines.append("无期权持仓\n")
    else:
        # Summary table
        lines.append("| 期权 | 类型 | 方向 | 行权价 | 到期日 | 盈亏 | 盈利概率 | 建议 |")
        lines.append("|------|------|------|--------|--------|------|----------|------|")

        for a in analyses:
            symbol = a['symbol'].replace('.US', '')
            opt_type = 'Put' if a['option_type'] == 'put' else 'Call'
            direction = '卖出' if a['direction'] == 'short' else '买入'
            pnl_str = f"${a['pnl']:.0f}" if a.get('pnl') is not None else 'N/A'
            probability = a['risk_metrics'].get('prob_of_profit')
            prob = f"{probability:.0%}" if probability is not None else "N/A"
            action = a['recommendation']['action']
            lines.append(f"| {symbol} | {opt_type} | {direction} | ${a['strike']:.0f} | {a['expiry']} | {pnl_str} | {prob} | {action} |")

        lines.append("")

        # Detailed analysis for each option
        for a in analyses:
            lines.append(OptionAnalyzer.generate_option_report(a))
            lines.append("")

    report = "\n".join(lines)

    if args.output:
        with open(args.output, 'w') as f:
            f.write(report)
        print(f"Option analysis saved to: {args.output}")
    else:
        print(report)

    return 0


if __name__ == '__main__':
    sys.exit(main())