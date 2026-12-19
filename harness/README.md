# 观察表研究与历史检验

日常研究用 `harness/stock-harness.sh`。它从 [观察表](../references/watchlist.json) 读取公司，按市场核对收盘，汇总行业和业绩线索，列出估值变化与待复核原因。默认流程不读取持仓、不下单、不自动调整模型，也不会自动安装依赖。详细时点、数据缺口与恢复方式见 [运行手册](../references/research-operations.md)。

## 运行

在仓库根目录执行。先确认当前环境中的 Python 和 Longbridge CLI 可用，且行情、财报等数据具备读取权限。脚本可从其他工作目录通过绝对路径启动。

```bash
cd "$HOME/.agents/skills/stock-analysis"

# 计划任务入口。无当日应处理的新收盘时跳过
./harness/stock-harness.sh
./harness/stock-harness.sh --market HK

# 手动检查最近一个已完成的交易日
./harness/stock-harness.sh --latest
./harness/stock-harness.sh --market HK --latest

# 手动检查事件和周度研究问题。两者均可指定 --market HK
./harness/stock-harness.sh --mode events
./harness/stock-harness.sh --mode weekly

# 查看 Python 入口支持的其余参数
python3 -m harness.research_run --help
```

`harness/harness-run.sh`、`harness/daily-summary.sh` 与上述入口等价。为兼容原有调用，`--daily`、`--research` 走默认收盘流程，可与 `--latest` 组合。美股默认执行 `python3 -m harness.research_run --market US --scheduled`。手动补跑省略 `--scheduled`。事件和周度模式请各自单独运行。

## 调度与解读

- 美股建议在北京时间周二至周六 09:40 运行，周六检查纽约周五收盘。港股按香港交易日收盘后单独运行。调度器需明确使用北京时间。交易日历决定休市和提前收市，星期仅控制唤醒时间。
- 检查 `harness/data/research/US/` 或 `harness/data/research/HK/`。收盘报告在 `close/交易所日期/`，事件和周度报告在 `events/北京日期/`、`weekly/北京日期/`。核对市场、收盘日期、采集时间和缺失来源。周末补跑能看到收盘之后发布的资料，不能据此重建当时可见的信息。
- 计划任务成功后保存 `completed.json` 和同名 Markdown。重复运行复用该版本。手动检查保存为 `manual-*.json`。出现 `partial-*.json` 或非零退出码时检查缺失来源并重试。离线查看任一研究快照用 `python3 -m harness.research_run --replay FILE.json`，传入该次运行输出的 JSON 路径。
- [跟踪配置](../references/research-monitor.json) 保存主题与已核实事件。公告、新闻和异常价格是复核线索。先确认政策、订单或业绩如何影响现金流、盈利及股数，再决定是否修订公司假设。价格穿过某一档只触发复核。
- 仓位上限只约束风险。港股缺少独立的仓位模型。实际持仓、现金和期权方案按 [三阶段研究流程](../references/investment-research.md) 单独核实。

运行脚本不会创建定时任务。升级已有任务时，只保留每个市场所需的入口，检查是否仍有旧版回测或调参计划。旧 `config.yaml` 的 `summary.schedule` 不控制新流程。

## 历史检验

| 要回答的问题 | 入口与数据 | 解读限制 |
|---|---|---|
| 通过研究条件的估值表现如何 | `python3 harness/value_backtest.py --reviewed` | 限同日完整复核的美股收盘，按收盘日去重。可用样本为零时无法评估收益。 |
| 当时的公司估值之后表现如何 | `python3 harness/value_backtest.py` 读取 `harness/data/valuation-history/` 中的美股估值版本 | 按实际信息日期、股票与模型版本取样，从下一交易日收盘起比较 6、12、24 个月相对 SPY 的表现。只评估原始估值。分开记录未到期和缺数据。 |
| 如果用当时已提交的财报复原筛选会怎样 | `python3 -m harness.watchlist_backtest CACHE OUT`，按 [数据准备与回测说明](../references/watchlist-backtest.md) 指定冻结数据和输出目录 | 限定当前观察表，存在选样偏差。重建筛选与真实历史信号分开呈现。没有历史期权报价时不能报告期权成交收益。 |
| 旧日报的次日策略表现如何 | `python3 -m harness.strategy_backtest` 读取旧 `data/predictions/` 和 `data/daily/` | 有采集时间的信号按下一合格交易日开盘至收盘评估，缺时间戳的存量样本另列。此入口不读取新研究目录。 |

需要查看某天实际保存的估值时，使用 `python3 harness/generate_valuation.py --date YYYY-MM-DD NVDA.US` 回放过去的信息日。没有覆盖该标的的原始版本时保留缺口。不要把今天获得的财务数据标成过去可见。

## 旧版工具

以下命令只供手动复查旧数据。旧方向模型把偏离估值 ±5% 的信号映射为短期涨跌。其胜率无法说明长期估值或期权策略的可靠性。

| 显式命令 | 行为 |
|---|---|
| `./harness/legacy-daily-summary.sh --latest --research` | 复现旧版美股日报。写入旧日报、估值及历史指标文件，可能覆盖同日旧报告。已移除持仓请求。 |
| `./harness/stock-harness.sh --legacy --report` | 列出旧报告和指标文件路径，避免打印历史持仓内容。 |
| `./harness/stock-harness.sh --legacy --backtest` | 更新旧版方向回测及累计指标。 |
| `./harness/stock-harness.sh --legacy --adjust` | 输出旧指标建议。入口不接受 `--apply`，不会应用权重。 |

旧的 `--report`、`--backtest`、`--adjust` 仍可分别单独调用，均有警示。历史项目状态、审计和优化报告仅记录其生成时的实验。

## 验证

```bash
python3 -m pytest -q harness/tests/unit/test_shell_entrypoints.py
python3 -m pytest -q harness/tests/unit
```

入口测试使用临时脚本模拟 Python、Longbridge 和依赖安装命令，检查参数、工作目录、退出码和旧版隔离。真实数据权限及调度器运行情况需单独核对。
