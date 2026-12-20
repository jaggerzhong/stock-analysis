# 从一份收盘研究开始

在 Skill 根目录运行下列命令。实时采集需要 Python 3.9 或以上版本、项目依赖及已登录的 [Longbridge CLI](references/longbridge-cli.md)。使用现有完整快照或历史档案时可跳过实时报价采集。

```bash
python3 -m pip install -r analysis/requirements.txt
longbridge --version
```

## 1. 取各市场最新完整快照

```bash
# 一次采集并汇总两个市场
python3 -m harness.investment_workflow refresh --out NEW_DIR

# 或分别采集并指定快照复算
python3 -m harness.research_run --market US
python3 -m harness.research_run --market HK
```

分别记下命令打印的 JSON 路径。核对每个市场的交易日期、采集时间与数据质量。休市时两地日期可能不同。只用该市场最近一次完成的收盘，保留原始币种。美国快照需包含 `v28_research`，使用默认模型即可。跳过 `partial-*`、事件报告和周检报告。若数据不完整，按[运行手册](references/research-operations.md)排查后重试。

## 2. 生成或比较全表

将 `US.json`、`HK.json` 换成上一步的快照路径，用新目录保存本次结果。

```bash
python3 -m harness.investment_workflow close --us US.json --hk HK.json --out NEW_DIR
```

| 文件 | 用途 |
|---|---|
| `NEW_DIR/report.html` | 先看结论、证据和待核问题 |
| `NEW_DIR/current.csv` | 筛选全表，核对报价、估值和条件上车区 |
| `NEW_DIR/current.json` | 读取研究假设 `thesis` 和逐项记录 `rows` |

下次取得新快照后用上一期的**完整输出目录**作对照。两个输出目录要分开。

```bash
python3 -m harness.investment_workflow close --us NEXT_US.json --hk NEXT_HK.json --previous NEW_DIR --out NEXT_DIR
```

看一家公司时，先核对[研究假设](references/investment-decisions.md)，再看[复核状态](references/valuation-coverage.md)。条件区只用于触发再评估。单项情景、待复核、缺资料和仅跟踪行情的项目没有可执行买点。任何研究结果都不会解除原交易冻结。

## 3. 按需追踪或复读

```bash
python3 -m harness.investment_lab map --theme ai
python3 -m harness.research_run --market US --mode events
python3 -m harness.research_run --market US --mode weekly
python3 -m harness.research_run --replay FILE.json
```

前一条生成行业地图，接下来两条分别检查事件和生成周检清单。港股将市场参数改为 `HK`。最后一条只复读一次原始收盘、事件或周检快照。事件变化需核对一手披露和失效条件。

全表收盘定时任务使用 `python3 -m harness.investment_workflow scheduled --market US` 或 `--market HK`。交易日和时段见[运行手册](references/research-operations.md)。每次自动对比最近一份成功归档，逐股变化见 `changes.md` 和 `changes.csv`。

## 4. 重放历史研究

```bash
python3 -m harness.investment_workflow replay --archive ARCHIVE --previous V210_RESULTS --baseline V211_RESULTS --out HISTORY_DIR
```

- `ARCHIVE` 传冻结的 2022 年起历史数据目录。运行前按[工作流说明](references/investment-workflow.md)确认版本和来源。
- 此处 `--previous` 传 V2.10 原始结果目录，需含同批 `observations.csv`。`--baseline` 传 [V2.11 冻结结果](references/v211-baseline.json)所在目录。缺失的输入须从同版本归档恢复，不能把本次收盘资料带回过去。
- 在新目录中先看 `report.html` 和 `summary.csv`。用 `results.json` 及各股票池的净值、事件、观察记录 CSV 复核。分别报告模型误差、入区样本与有资金约束的组合表现。保留未通过的规则作为研究候选。

更多用法见 [Skill 路由](SKILL.md)、[方法说明](references/investment-workflow.md)和[兼容命令](references/legacy-workflows.md)。
