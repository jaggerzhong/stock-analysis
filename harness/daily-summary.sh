#!/bin/bash
# Daily summary script for stock analysis harness
# Run at 9:40 AM Beijing Time to analyze the latest completed US trading session

set -e
LATEST=false
RESEARCH=()
for arg in "$@"; do
    case "$arg" in
        --latest) LATEST=true ;;
        --research) RESEARCH=(--research) ;;
        *) echo "Usage: $0 [--latest] [--research]" >&2; exit 2 ;;
    esac
done

# Get script directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="$(dirname "$SCRIPT_DIR")"
DATA_DIR="$SCRIPT_DIR/data"  # Correct: stock-analysis/harness/data/

# Load configuration
CONFIG_FILE="$SCRIPT_DIR/config.yaml"
if [ ! -f "$CONFIG_FILE" ]; then
    echo "Configuration file not found: $CONFIG_FILE"
    exit 1
fi

# Parse YAML (simple approach)
get_config() {
    grep "^$1:" "$CONFIG_FILE" | cut -d: -f2- | sed 's/#.*$//' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | sed 's/^"//;s/"$//'
}

DATA_DIR="$SCRIPT_DIR/$(get_config data_dir)"
DAILY_REPORTS_DIR="$DATA_DIR/$(get_config daily_reports_dir)"
PREDICTIONS_DIR="$DATA_DIR/$(get_config predictions_dir)"
METRICS_DIR="$DATA_DIR/$(get_config metrics_dir)"
RELIABILITY_HELPER="$SCRIPT_DIR/reliability_cockpit.py"

# Create directories if they don't exist
mkdir -p "$DAILY_REPORTS_DIR" "$PREDICTIONS_DIR" "$METRICS_DIR"

# Get current date
TODAY=$(TZ=Asia/Shanghai date +%Y-%m-%d)
MANIFEST_FILE="$DAILY_REPORTS_DIR/run-manifest-$TODAY.json"
TRUST_SECTIONS_FILE="$DAILY_REPORTS_DIR/trust-sections-$TODAY.md"

python3 "$RELIABILITY_HELPER" init-manifest \
    --date "$TODAY" \
    --mode daily \
    --manifest "$MANIFEST_FILE"

run_capture_command() {
    local label="$1"
    local output_file="$2"
    shift 2
    local stderr_file="$DAILY_REPORTS_DIR/${label}-$TODAY.err"

    set +e
    "$@" > "$output_file" 2> "$stderr_file"
    local status=$?
    set -e

    python3 "$RELIABILITY_HELPER" record-command \
        --manifest "$MANIFEST_FILE" \
        --label "$label" \
        --command "$*" \
        --exit-code "$status" \
        --output "$output_file" \
        --stderr "$stderr_file"

    return $status
}

run_artifact_command() {
    local label="$1"
    local artifact_file="$2"
    shift 2
    local stderr_file="$DAILY_REPORTS_DIR/${label}-$TODAY.err"
    local stdout_file="$DAILY_REPORTS_DIR/${label}-$TODAY.out"

    set +e
    "$@" > "$stdout_file" 2> "$stderr_file"
    local status=$?
    set -e

    python3 "$RELIABILITY_HELPER" record-command \
        --manifest "$MANIFEST_FILE" \
        --label "$label" \
        --command "$*" \
        --exit-code "$status" \
        --output "$artifact_file" \
        --stderr "$stderr_file"

    return $status
}

# Use the latest completed US session, including half days.
if ! SESSION_CLOSE=$(python3 "$SCRIPT_DIR/close_session.py"); then
    echo "Could not determine the latest US regular-session close" >&2
    exit 1
fi
PRICE_DATE=${SESSION_CLOSE%%T*}
CLOSE_BEIJING_DATE=$(python3 -c 'from datetime import datetime; from zoneinfo import ZoneInfo; import sys; print(datetime.fromisoformat(sys.argv[1]).astimezone(ZoneInfo("Asia/Shanghai")).date())' "$SESSION_CLOSE")
if [ "$CLOSE_BEIJING_DATE" != "$TODAY" ] && [ "$LATEST" = false ]; then
    SKIP_REASON="No new US regular-session close for Beijing $TODAY (latest is $PRICE_DATE)"
    python3 "$RELIABILITY_HELPER" init-manifest \
        --date "$TODAY" \
        --mode daily \
        --manifest "$MANIFEST_FILE" \
        --skip-reason "$SKIP_REASON"
    echo "$SKIP_REASON"
    exit 0
fi

echo "Generating daily summary for $TODAY"
echo "====================================="

# Step 1: Get market sentiment
echo "1. Fetching market sentiment..."
MARKET_SENTIMENT_FILE="$DAILY_REPORTS_DIR/market-temp-$TODAY.json"
run_capture_command market_sentiment_json "$MARKET_SENTIMENT_FILE" longbridge market-temp US --format json || true
MARKET_SENTIMENT=$(python3 -c '
import json, sys
try:
    rows = json.load(open(sys.argv[1]))
    print(" | ".join("{} {}".format(row["field"], row["value"]) for row in rows))
except (ValueError, KeyError, TypeError):
    print("N/A")
' "$MARKET_SENTIMENT_FILE")
echo "Market sentiment: $MARKET_SENTIMENT"

# Fetch the same completed session for the index and watchlist rows.
echo "2. Fetching regular-session closes for $PRICE_DATE..."
WATCHLIST=($(PYTHONPATH="$SKILL_DIR" python3 -c 'from watchlist_utils import load_watchlist; print(" ".join(s for s in load_watchlist() if s.endswith(".US")))'))
QUOTES_FILE="$DAILY_REPORTS_DIR/quotes-$TODAY.json"
echo "[]" > "$QUOTES_FILE"
run_artifact_command watchlist_quotes "$QUOTES_FILE" python3 "$SCRIPT_DIR/close_session.py" \
    --price-date "$PRICE_DATE" --output "$QUOTES_FILE" .SPX.US .DJI.US .IXIC.US "${WATCHLIST[@]}" || {
    echo "Some regular-session closes are unavailable" >&2
    [ -s "$QUOTES_FILE" ] || echo "[]" > "$QUOTES_FILE"
}

MAJOR_INDICES=$(python3 -c '
import json, sys
quotes = {row["symbol"]: row for row in json.load(open(sys.argv[1]))}
for symbol in (".SPX.US", ".DJI.US", ".IXIC.US"):
    row = quotes.get(symbol)
    change = row.get("change_percentage") if row else None
    label = "{:+.2f}%".format(change) if change is not None else "N/A"
    print("{} {:,.2f} ({})".format(symbol, row["last"], label) if row else symbol + " N/A")
' "$QUOTES_FILE")

# Step 3: Get news for each symbol
echo "3. Fetching news for watchlist..."
NEWS_DIR="$DAILY_REPORTS_DIR/news-$TODAY"
mkdir -p "$NEWS_DIR"
for symbol in "${WATCHLIST[@]}"; do
    echo "  - $symbol"
    run_capture_command "news_${symbol}_json" "$NEWS_DIR/${symbol}.json" \
        longbridge news "$symbol" --count 3 --format json || echo "News request failed for $symbol" >&2
done

# Step 4: Generate structured market environment assessment
echo "5. Generating market environment assessment..."
MARKET_ENV_FILE="$DAILY_REPORTS_DIR/market-environment-$TODAY.json"
run_artifact_command market_environment "$MARKET_ENV_FILE" python3 "$SCRIPT_DIR/market_environment.py" --quotes "$QUOTES_FILE" --price-date "$PRICE_DATE" --output "$MARKET_ENV_FILE" || {
    echo "Warning: Market environment generation failed"
    MARKET_ENV_FILE="$DAILY_REPORTS_DIR/failed-environment-$TODAY.json"
    echo "{}" > "$MARKET_ENV_FILE"
}

# Step 5: Generate value assessment (MUST be before report, so valuation data is available)
echo "5. Generating value assessment..."
PREDICTION_FILE="$PREDICTIONS_DIR/assessment-$TODAY.json"

run_artifact_command valuation "$PREDICTION_FILE" python3 "$SCRIPT_DIR/generate_valuation.py" --close-quotes "$QUOTES_FILE" --price-date "$PRICE_DATE" --output "$PREDICTION_FILE" "${RESEARCH[@]}" "${WATCHLIST[@]}" || {
    echo "Valuation failed. Retaining earlier successful assessment." >&2
    PREDICTION_FILE="$DAILY_REPORTS_DIR/failed-assessment-$TODAY.json"
    echo "{}" > "$PREDICTION_FILE"
}

echo "Assessment input: $PREDICTION_FILE"

# Step 6: Generate summary report with valuation ranges
echo "7. Generating summary report..."
REPORT_FILE="$DAILY_REPORTS_DIR/report-$TODAY.md"

# Fetch positions data (includes options)
echo "  Fetching portfolio positions..."
POSITIONS_FILE="$DAILY_REPORTS_DIR/positions-$TODAY.json"
OPTION_REPORT_FILE=""
if run_capture_command positions "$POSITIONS_FILE" longbridge positions --format json; then
    echo "  Running option analysis..."
    OPTION_REPORT_FILE="$DAILY_REPORTS_DIR/options-$TODAY.md"
    run_artifact_command option_analysis "$OPTION_REPORT_FILE" python3 "$SCRIPT_DIR/option-analysis.py" \
        --positions "$POSITIONS_FILE" --output "$OPTION_REPORT_FILE" || {
        echo "  Warning: Option analysis failed, will include raw data"
        OPTION_REPORT_FILE=""
    }
else
    POSITIONS_FILE=""
fi

python3 "$RELIABILITY_HELPER" finalize-manifest \
    --date "$TODAY" \
    --manifest "$MANIFEST_FILE" \
    --quotes "$QUOTES_FILE" \
    --assessment "$PREDICTION_FILE" \
    --market-environment "$MARKET_ENV_FILE" \
    --positions "$POSITIONS_FILE" \
    --options "$OPTION_REPORT_FILE" \
    --report "$REPORT_FILE" \
    --predictions-dir "$PREDICTIONS_DIR"

python3 "$RELIABILITY_HELPER" render-sections \
    --manifest "$MANIFEST_FILE" \
    --output "$TRUST_SECTIONS_FILE"

# Helper to extract valuation range for a symbol from the prediction JSON
get_valuation_for_symbol() {
    local sym="$1"
    local pred_file="$2"
    if [ -f "$pred_file" ] && [ -s "$pred_file" ]; then
        python3 -c "
import json, sys
try:
    with open('$pred_file') as f:
        data = json.load(f)
    for a in data.get('watchlist_assessments', []):
        if a['symbol'] == '$sym':
            v = a.get('valuation_range', {}) or {}
            lo = v.get('valuation_lower', '')
            hi = v.get('valuation_upper', '')
            cv = a.get('core_value') or ''
            src = a.get('core_value_source', '')
            act = a.get('action', '')
            dev = a.get('deviation_pct') if a.get('deviation_pct') is not None else ''
            ts = a.get('value_trap_score', 0)
            mw = a.get('moat_width', 'None')
            # Format: lower|upper|core|source|action|deviation|trap_score|moat
            print(f'{lo}|{hi}|{cv}|{src}|{act}|{dev}|{ts}|{mw}')
            sys.exit(0)
    print('|||||||')
except Exception:
    print('|||||||')
" 2>/dev/null
    else
        echo '|||||||'
    fi
}

MARKET_ENV_SUMMARY=$(python3 -c "
import json
try:
    with open('$MARKET_ENV_FILE') as f:
        data = json.load(f)
    a = data.get('assessment', {})
    caps = ', '.join(a.get('position_caps_applied') or []) or 'none'
    dims = a.get('dimension_breakdown', {})
    dim_text = ', '.join('{}:{}'.format(k, v.get('score', 'N/A')) for k, v in dims.items() if isinstance(v, dict) and k != 'sentiment_modifier')
    print('Score {} | {} | Position cap {} | Caps: {} | Dimensions: {}'.format(a.get('environment_score', 'N/A'), a.get('environment', 'UNKNOWN'), a.get('position_cap', 'N/A'), caps, dim_text))
except Exception:
    print('N/A')
" 2>/dev/null)

cat > "$REPORT_FILE" << EOF
# 📊 Daily Stock Analysis Summary
Date: $TODAY
US regular session: $PRICE_DATE
Generated: $(date)

$(cat "$TRUST_SECTIONS_FILE")

## Market Overview
- **Market Sentiment:** $MARKET_SENTIMENT
- **Major Indices:** $MAJOR_INDICES
- **Five-Factor Environment:** $MARKET_ENV_SUMMARY
- **Environment Data:** $MARKET_ENV_FILE

## Watchlist Performance
| Symbol | Price | Chg% | Volume | Valuation Range | Core Value | Deviation | Moat | Action | Data |
|--------|-------|------|--------|-----------------|------------|-----------|------|--------|------|
EOF

# Parse quotes and valuation JSON and add rows
for symbol in "${WATCHLIST[@]}"; do
    PRICE="N/A"
    CHANGE="N/A"
    VOLUME="N/A"

    if [ -f "$QUOTES_FILE" ]; then
        if command -v jq &> /dev/null; then
            PRICE=$(jq -r ".[] | select(.symbol == \"$symbol\") | .last_done // .last // \"N/A\"" "$QUOTES_FILE" 2>/dev/null || echo "N/A")
            CHANGE=$(jq -r ".[] | select(.symbol == \"$symbol\") | .change_percentage // .change_rate // \"N/A\"" "$QUOTES_FILE" 2>/dev/null || echo "N/A")
            VOLUME=$(jq -r ".[] | select(.symbol == \"$symbol\") | .volume // \"N/A\"" "$QUOTES_FILE" 2>/dev/null || echo "N/A")
        fi
    fi

    # Get valuation range from prediction JSON
    VAL_DATA=$(get_valuation_for_symbol "$symbol" "$PREDICTION_FILE")
    VAL_LOWER=$(echo "$VAL_DATA" | cut -d'|' -f1)
    VAL_UPPER=$(echo "$VAL_DATA" | cut -d'|' -f2)
    CORE_VALUE=$(echo "$VAL_DATA" | cut -d'|' -f3)
    VAL_SOURCE=$(echo "$VAL_DATA" | cut -d'|' -f4)
    VAL_ACTION=$(echo "$VAL_DATA" | cut -d'|' -f5)
    VAL_DEV=$(echo "$VAL_DATA" | cut -d'|' -f6)
    TRAP_SCORE=$(echo "$VAL_DATA" | cut -d'|' -f7)
    MOAT=$(echo "$VAL_DATA" | cut -d'|' -f8)

    # Format valuation range display
    if [ -n "$VAL_LOWER" ] && [ "$VAL_LOWER" != "" ]; then
        VAL_RANGE_DISPLAY="\$$VAL_LOWER - \$$VAL_UPPER"
    else
        VAL_RANGE_DISPLAY="N/A"
    fi

    if [ -n "$CORE_VALUE" ] && [ "$CORE_VALUE" != "" ]; then
        CORE_DISPLAY="\$$CORE_VALUE"
    else
        CORE_DISPLAY="N/A"
    fi

    if [ -n "$VAL_DEV" ] && [ "$VAL_DEV" != "" ]; then
        DEV_DISPLAY="${VAL_DEV}%"
    else
        DEV_DISPLAY="N/A"
    fi

    # Format action with emoji
    case "$VAL_ACTION" in
        GET_ON_BOARD) ACTION_DISPLAY="🚀 Buy" ;;
        BUY) ACTION_DISPLAY="✅ Buy" ;;
        BUY_SMALL) ACTION_DISPLAY="➕ Add" ;;
        HOLD) ACTION_DISPLAY="➡️ Hold" ;;
        WAIT) ACTION_DISPLAY="⏳ Wait" ;;
        AVOID) ACTION_DISPLAY="❌ Avoid" ;;
        *) ACTION_DISPLAY="$VAL_ACTION" ;;
    esac
    DATA_BADGE=$(python3 "$RELIABILITY_HELPER" data-badge --manifest "$MANIFEST_FILE" --symbol "$symbol")

    echo "| $symbol | $PRICE | ${CHANGE}% | $VOLUME | $VAL_RANGE_DISPLAY | $CORE_DISPLAY | $DEV_DISPLAY | $MOAT | $ACTION_DISPLAY | $DATA_BADGE |" >> "$REPORT_FILE"
done

cat >> "$REPORT_FILE" << EOF

$(python3 "$SCRIPT_DIR/valuation_continuity.py" "$PREDICTION_FILE")

## Key Observations

### Market Sentiment Analysis
- **Raw Data:** $MARKET_SENTIMENT

### Individual Stock Analysis
EOF

for symbol in "${WATCHLIST[@]}"; do
    PRICE="N/A"
    CHANGE="N/A"
    VOLUME="N/A"

    if [ -f "$QUOTES_FILE" ]; then
        if command -v jq &> /dev/null; then
            PRICE=$(jq -r ".[] | select(.symbol == \"$symbol\") | .last_done // .last // \"N/A\"" "$QUOTES_FILE" 2>/dev/null || echo "N/A")
            CHANGE=$(jq -r ".[] | select(.symbol == \"$symbol\") | .change_percentage // .change_rate // \"N/A\"" "$QUOTES_FILE" 2>/dev/null || echo "N/A")
            VOLUME=$(jq -r ".[] | select(.symbol == \"$symbol\") | .volume // \"N/A\"" "$QUOTES_FILE" 2>/dev/null || echo "N/A")
        fi
    fi

    # Get valuation data for this symbol
    VAL_DATA=$(get_valuation_for_symbol "$symbol" "$PREDICTION_FILE")
    VAL_LOWER=$(echo "$VAL_DATA" | cut -d'|' -f1)
    VAL_UPPER=$(echo "$VAL_DATA" | cut -d'|' -f2)
    CORE_VALUE=$(echo "$VAL_DATA" | cut -d'|' -f3)
    VAL_SOURCE=$(echo "$VAL_DATA" | cut -d'|' -f4)
    VAL_ACTION=$(echo "$VAL_DATA" | cut -d'|' -f5)
    VAL_DEV=$(echo "$VAL_DATA" | cut -d'|' -f6)
    TRAP_SCORE=$(echo "$VAL_DATA" | cut -d'|' -f7)
    MOAT=$(echo "$VAL_DATA" | cut -d'|' -f8)

    # Format valuation display
    VALUATION_SECTION=""
    if [ -n "$VAL_LOWER" ] && [ "$VAL_LOWER" != "" ]; then
        VALUATION_SECTION="
- **估值区间:** \$${VAL_LOWER} - \$${VAL_UPPER} (核心价值: \$${CORE_VALUE})
- **偏离度:** ${VAL_DEV}%
- **估值方法:** ${VAL_SOURCE}
- **护城河:** ${MOAT}
- **价值陷阱评分:** ${TRAP_SCORE}/100
- **估值建议:** ${VAL_ACTION}"
    else
        VALUATION_SECTION="
- **估值数据:** 暂不可用（请验证财务数据或等待下次更新）"
    fi

    cat >> "$REPORT_FILE" << EOF

#### $symbol
- **Price:** $PRICE
- **Change:** $CHANGE%
- **Volume:** $VOLUME${VALUATION_SECTION}
- **Catalysts:** See news snapshot in ${NEWS_DIR}/${symbol}.json
EOF
done

cat >> "$REPORT_FILE" << EOF

## Option Positions

EOF

# Append option analysis if available
if [ -z "$POSITIONS_FILE" ]; then
    echo "Option holdings unavailable (positions request failed)" >> "$REPORT_FILE"
elif [ -f "$OPTION_REPORT_FILE" ] && [ -s "$OPTION_REPORT_FILE" ]; then
    cat "$OPTION_REPORT_FILE" >> "$REPORT_FILE"
else
    # Fallback: include raw option positions from JSON
    if command -v jq &> /dev/null && [ -f "$POSITIONS_FILE" ]; then
        OPTION_COUNT=$(jq '[.[] | select(.symbol | test("^[A-Z]+[0-9]{6}[CP][0-9]+\\.US$"))]' "$POSITIONS_FILE" 2>/dev/null | jq 'length' 2>/dev/null || echo "0")
        if [ "$OPTION_COUNT" -gt 0 ]; then
            echo "Detected $OPTION_COUNT option position(s) - detailed analysis pending" >> "$REPORT_FILE"
            jq -r '.[] | select(.symbol | test("^[A-Z]+[0-9]{6}[CP][0-9]+\\.US$")) | "- \(.symbol): \(.quantity) contracts @ \(.cost_price)"' "$POSITIONS_FILE" 2>/dev/null >> "$REPORT_FILE" || true
        else
            echo "No option positions found" >> "$REPORT_FILE"
        fi
    else
        echo "Option analysis unavailable (install jq for basic option detection)" >> "$REPORT_FILE"
    fi
fi

cat >> "$REPORT_FILE" << EOF

## Valuation snapshot
See predictions file: $PREDICTIONS_DIR/assessment-$TODAY.json
See run manifest: $MANIFEST_FILE

## Notes
- This report is generated automatically for review purposes.
- Decision support only, not financial advice.
- Always conduct your own research before making investment decisions.
EOF

echo "Summary report saved to: $REPORT_FILE"

python3 "$RELIABILITY_HELPER" finalize-manifest \
    --date "$TODAY" \
    --manifest "$MANIFEST_FILE" \
    --quotes "$QUOTES_FILE" \
    --assessment "$PREDICTION_FILE" \
    --market-environment "$MARKET_ENV_FILE" \
    --positions "$POSITIONS_FILE" \
    --options "$OPTION_REPORT_FILE" \
    --report "$REPORT_FILE" \
    --predictions-dir "$PREDICTIONS_DIR"

# Step 7: Update metrics
echo "7. Updating performance metrics..."
METRICS_FILE="$METRICS_DIR/metrics-$TODAY.json"
python3 - "$MANIFEST_FILE" "$METRICS_FILE" "$PREDICTION_FILE" "$MARKET_ENV_FILE" "$REPORT_FILE" <<'PYMETRICS'
import json, sys
from pathlib import Path
manifest, target, predictions, env, report = map(Path, sys.argv[1:])
run = json.loads(manifest.read_text())
rows = json.loads(predictions.read_text()).get("watchlist_assessments", [])
count = sum(row.get("status") != "data_error" for row in rows)
metrics = dict(report_generated=report.is_file(), predictions_saved=bool(count),
               market_environment_saved=bool(json.loads(env.read_text()).get("assessment")),
               symbols_analyzed=count)
target.write_text(json.dumps(dict(date=run["date"], status=run["status"], metrics=metrics), indent=2))
print("Daily summary status", run["status"])
if run["status"] == "failed":
    sys.exit(1)
PYMETRICS
echo "====================================="
echo "Next steps:"
echo "1. Review report: $REPORT_FILE"
echo "2. Review run manifest: $MANIFEST_FILE"
echo "3. Run backtest after daily artifacts exist: ./harness-run.sh --backtest"
echo "4. Adjust tracking metrics after enough history exists"
