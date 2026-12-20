# Stock Analysis Skill

当前选股研究基线为 [V2.11](references/v211-selection.md)，固定在 Git 标签 `v2.11-baseline`。新方案以剔除 SNDK 的同池等权、同日加仓等权和 V2.11 为对照，另列原池表现。历史对照、复算包和结果校验值见[冻结清单](references/v211-baseline.json)。日常美股估值保留 V2.8 与 V2.7 的并行研究，条件上车区和原交易复核独立展示。V1 仍可通过 `v1-baseline` 找回。

按[行业探索、公司估值、买卖策略](references/investment-research.md)开展研究。日常使用[收盘与事件运行手册](references/research-operations.md)，完整约束见 [SKILL.md](SKILL.md)。旧版示例仅说明各工具的历史输出，当前仓位与操作条件以最新证据和复核状态为准。

| 需要回答的问题 | 从仓库根目录运行 |
|---|---|
| 美股、港股最近一次收盘发生了什么 | `python3 -m harness.research_run --market US` 和 `python3 -m harness.research_run --market HK` |
| 哪些行业、财报和政策线索需要核实 | `python3 -m harness.research_run --market US --mode events` |
| 周末逐条检查行业假设 | `python3 -m harness.research_run --market US --mode weekly` |
| 当时发布的研究内容是什么 | `python3 -m harness.research_run --replay FILE.json` |
| 通过复核的收盘样本表现如何 | `python3 harness/value_backtest.py --reviewed` |

每个市场分开运行，计划任务加 `--scheduled`。默认不读取账户、不下单、不自动改研究基准或自选股。研究归档位于 `harness/data/research/`。没有通过复核的模型时只展示诊断。资金操作需另外检查账户和义务。参见[担保卖沽](references/cash-secured-put.md)、[长期看涨期权](references/leaps-replacement.md)、[历史观察表研究](references/watchlist-backtest.md)。

[分行业情景与入场检验](references/sector-models.md)覆盖分行业参数、估值公式、重跑、样本限制和模拟观察带。[产业爆发前筛选](references/industry-hindsight.md)以当时披露的年报建立候选，再对比业绩和股价。

## 文件结构

```
stock-analysis/
├── SKILL.md                          # 主文档 - 完整的分析流程
├── README.md                         # 本文件
├── CHANGELOG.md                      # 更新日志
├── analysis/                         # 分析引擎
│   ├── engine.py                     # 核心分析引擎
│   ├── analyze.py                    # 命令行分析脚本
│   ├── serenity_chokepoint.py        # 架构卡口/Serenity-style 研究覆盖层
│   └── requirements.txt              # Python依赖
├── harness/                          # 持续改进系统
│   ├── stock-harness.sh              # 独立命名的 harness 入口
│   ├── harness-run.sh                # 主运行脚本
│   ├── daily-summary.sh              # 每日总结
│   ├── backtest.py                   # 回测脚本
│   ├── market_environment.py         # 五维市场环境采集与评分
│   ├── strategy_rules.py             # 策略执行规则：市场过滤 + 信号权重
│   ├── strategy_backtest.py          # 策略组合回测与新旧规则对比
│   └── adjust-metrics.py             # 指标调整
├── data/                             # 数据存储
│   ├── daily/                        # 每日报告
│   ├── predictions/                  # 预测记录
│   ├── backtests/                    # 回测结果
│   └── metrics/                      # 性能指标
└── references/                       # 参考文档
    ├── watchlist.json                # 固定自选股列表
    ├── gap-theory.md                 # 缺口理论详细说明
    ├── value-zone.md                 # 价值区间分析方法
    ├── position-management.md        # 仓位管理策略
    ├── risk-metrics.md               # 风险指标详解 (v2.0新增)
    ├── valuation-metrics.md          # 估值指标详解 (v2.0新增)
    ├── technical-indicators.md       # 技术指标详解 (v2.0新增)
    ├── multi-factor-model.md         # 多因子模型详解 (v2.0新增)
    ├── moat-analysis.md              # 护城河分析
    ├── roic-analysis.md              # ROIC分析
    ├── value-trap-detection.md       # 价值陷阱检测
    ├── multi-factor-sentiment.md     # 多因子市场情绪
    ├── market-regime.md              # 市场状态分析
    ├── conflict-resolution.md        # 策略冲突解决
    └── serenity-chokepoint-framework.md # 架构卡口研究框架
```

## 当前观察名单

[watchlist.json](references/watchlist.json) 是唯一名单来源。按公司选择[行业主题](references/research-monitor.md)，主题配置不增删观察表成员。

```bash
python3 -c "from watchlist_utils import load_watchlist; print(*load_watchlist())"
```

## 快速开始

### 1. 确保已安装 Longbridge CLI

```bash
# 检查是否安装
longbridge --version

# 如果未安装，请访问：https://open.longbridge.com
```

### 2. 配置参数（可选）

模型参数由 YAML 管理。主题、事件、研究基准分别维护在 references 目录的 JSON 中。

- `analysis/config.yaml`: 风险、估值、技术、多因子、护城河、价值陷阱、综合仓位映射
- `harness/config.yaml`: 回测阈值、每日复盘、市场环境上限

旧的 `~/.config/stock-analysis/config.json` 已废弃，不再作为配置来源。

### 3. 使用 Skill

在任何支持 AI 的环境中，使用以下触发词：

**按问题选择工具**

| 你想做什么 | 可以这样说 | 对应工具 |
|------------|------------|----------|
| 常规股票/持仓分析 | `分析自选股` / `分析我的持仓` / `分析 NVDA.US` / `给我仓位建议` | `python3 analysis/analyze.py --watchlist` / `--portfolio` / `SYMBOL` |
| Serenity 架构卡口分析 | `用 Serenity 框架看 NVDA.US` / `用架构卡口框架分析自选股` / `找自选股里最像 chokepoint 的标的` | `python3 analysis/serenity_chokepoint.py --watchlist` / `SYMBOL` |
| 收盘复盘 | `生成日报` | `./harness/stock-harness.sh --latest` |

**推荐组合用法：**

```text
先用 Serenity 架构卡口框架筛选自选股，再对排名靠前的标的做常规股票分析和仓位建议
```

**🎯 快速自选股分析（推荐）：**
- "分析自选股"
- "analyze watchlist"
- "我的自选股"

**中文触发词：**
- "分析我的持仓"
- "大盘怎么样"
- "这个股票能买吗"
- "要不要减仓"
- "缺口在哪里"
- "自选股分析"

**英文触发词：**
- "Analyze my portfolio"
- "Market sentiment"
- "Should I buy [SYMBOL]"
- "Position sizing"
- "Gap analysis"
- "Watchlist review"

**架构卡口 / Serenity 触发词：**
- "用 Serenity 框架看 NVDA.US"
- "用架构卡口框架分析自选股"
- "分析 CEG.US 是不是 AI 电力 chokepoint"
- "帮我找自选股里最像 chokepoint 的标的"
- "判断 PLTR.US 有没有被市场错分类"
- "用 Serenity 框架分析 AI infrastructure 受益股"

## 核心功能

### 0. 架构卡口研究覆盖层
- 独立工具：`python3 analysis/serenity_chokepoint.py --watchlist`
- 适用场景：AI infrastructure、供应链瓶颈、产业架构迁移、市场错分类、主题重估
- 核心方法：架构位置 → chokepoint 稀缺性 → 证据分层 → 分类纠错 → 财务验证 → 资金流解锁 → 负面筛选
- 输出定位：研究优先级和 thesis 压力测试，不直接替代估值、技术面或仓位管理
- 新输出字段：
  - `research_priority`: 标的或主题是否值得继续研究
  - `investment_confidence`: 当前证据和财务验证是否足以进入估值/仓位判断
  - `evidence_tier`: 当前 thesis 主要证据等级；Tier 3/4 只能提高研究优先级，不能直接形成高投资置信度
- `--thesis` 只作为用户研究上下文，不再直接参与每只候选股的关键词分类，避免把无关标的误重分类为 AI、power 或 compute 节点
- 后续动作：再运行 `python3 analysis/analyze.py ...` 进行市场环境、估值、技术和仓位分析

### 1. 动态仓位管理 🎯 **核心创新**
- **根据五维综合市场分数动态调整总仓位**
- 极度贪婪 → 总仓位10-25%，现金75-90%
- 贪婪 → 总仓位25-40%，现金60-75%
- 中性偏多 → 总仓位40-55%，现金45-60%
- 中性 → 总仓位50-65%，现金35-50%
- 恐惧 → 总仓位65-80%，现金20-35%
- 极度恐惧 → 总仓位80-95%，现金5-20%
- **默认周频调仓，5个百分点以内不交易，避免每日阶梯信号导致高换手**
- **逆向投资原则：在他人贪婪时恐惧，在他人恐惧时贪婪**

### 2. 市场情绪分析
- 获取市场情绪指数（0-100）
- 分析主要指数走势
- 汇总市场关键新闻
- **作为仓位调整的核心依据**

### 3. 自选股分析（固定列表）
- 分析 `references/watchlist.json` 中的固定自选股（当前11只）
- 批量获取实时 quote，并发执行单股分析，避免逐只串行等待
- 获取实时行情和最新新闻
- 分析技术形态和催化剂
- 提供买入/持有/卖出建议

### 4. 持仓价值区间分析
- 技术面：支撑/阻力/公允价值
- 基本面：P/E、P/B估值区间
- 综合分析当前价格位置

### 5. 缺口理论分析
- 自动识别≥1%的缺口
- 分类缺口类型（突破/中继/衰竭/普通）
- 判断缺口支撑/阻力作用
- 计算缺口填充概率

### 6. 风险管理
- 严格止损纪律
- 分批建仓/减仓策略
- 行业分散化
- 单股仓位限制（≤15%）

---

## 🎯 动态仓位管理详解

### 核心理念

**传统问题：** 固定仓位比例（如80%）不适应市场变化，在极端环境下风险极高。

**解决方案：** 根据五维综合市场分数动态调整总仓位，实践逆向投资原则，并通过周频调仓降低换手。

### 综合分数-仓位映射表

| 市场状态 | 综合分数 | 总仓位 | 现金储备 | 操作策略 |
|---------|---------|--------|---------|---------|
| 🔴 **极度贪婪** | 80-100 | **10-25%** | 75-90% | 激进卖出，保留最高质量股票 |
| 🟡 **贪婪** | 70-80 | **25-40%** | 60-75% | 选择性卖出，逐步减仓 |
| 🟡 **中性偏多** | 60-70 | **40-55%** | 45-60% | 持有为主，少量减仓 |
| ⚪ **中性** | 40-60 | **50-65%** | 35-50% | 持有观望，择机调整 |
| 🟢 **恐惧** | 30-40 | **65-80%** | 20-35% | 选择性买入，逢低布局 |
| 🟢 **极度恐惧** | 0-30 | **80-95%** | 5-20% | 激进买入，抓住机会 |

### 调仓纪律

- 默认周频调仓，不因每日分数波动来回交易
- 目标仓位变化小于5个百分点时不交易
- 每次只移动目标差额的约35%，避免一次性从满仓打到低仓或反向满仓
- 估值极高、指数新高、市场环境恶化时先应用仓位上限，再计算交易金额
- 高波动股票不直接判死刑，改用更小单股仓位和更宽止损

### 实战案例

#### 案例1：市场从中性转向恐惧

**场景：**
- 当前综合分数：48（中性）
- 当前持仓：57.5%（$90,402）
- 当前现金：42.5%（$66,818）

**市场转弱：综合分数跌至35（恐惧）**

**分析：**
```
分数变化：48 → 35
原始目标仓位：57.5% → 72.5%
目标差额：增加15.0个百分点
周频执行：15.0% × 35% = 5.25%

本周买入：$157,220 × 5.25% = $8,254
执行后仓位：62.75%
```

**操作步骤：**
1. 本周只买入约$8,254，不一次性打满目标
2. 优先买入高评分、接近支撑、基本面质量高的股票
3. 下周重新评估市场分数和估值上限
4. 若目标差额小于5个百分点，停止调仓

#### 案例2：市场从中性转向极度贪婪

**场景：**
- 当前综合分数：48（中性）
- 当前持仓：80%（$125,776）
- 当前现金：20%（$31,444）

**市场升温：综合分数涨至82（极度贪婪）**

**分析：**
```
分数变化：48 → 82
原始目标仓位：57.5% → 17.5%
当前仓位：80%
目标差额：减少62.5个百分点
周频执行：62.5% × 35% = 21.9%

本周卖出：$157,220 × 21.9% = $34,428
执行后仓位：58.1%
```

**操作步骤：**
1. 本周优先卖出低评分、接近阻力、仓位超限的股票
2. 不一次性卖到17.5%，避免被趋势行情反复打脸
3. 下周继续复核综合分数、估值、ATH和市场环境
4. 若风险上限触发，可以加快减仓，但需写明原因

### 关键原则

**1. 渐进式调整**
- 不要一次性完成所有调整
- 默认每周执行一次目标仓位更新
- 减少市场冲击成本

**2. 多重确认**
- 不要仅凭单一情绪指数决策
- 结合情绪、技术、估值、宏观、资金流
- 等待多个信号共振

**3. 风险硬约束**
- 即使在极度恐惧时，也保持5%现金
- 即使在极度贪婪时，也保持至少5%持仓
- 永远保留应急储备金

**4. 情绪纪律**
- 严格遵守规则，不被情绪左右
- 记录每次决策理由，定期复盘
- 相信系统，不要试图择时

---

## 📊 快速自选股分析示例

**使用方法：** 说"分析自选股"或"analyze watchlist"

**示例输出：**

```markdown
# 📊 自选股快速分析报告
日期: 2026-04-20

## 市场概况
- 情绪指数: 48 (中性)
- 主要指数: S&P 500 +1.2%, NASDAQ +1.8%

## 自选股概览
| 股票 | 价格 | 涨跌 | 成交量 | 区间 | 建议 | 评分 |
|------|------|------|--------|------|------|------|
| BABA.US | $141.01 | +1.7% | 12.8M | 支撑区 | 买入 | 8/10 |
| NVDA.US | $875.32 | +2.3% | 45.2M | 阻力区 | 持有 | 7/10 |
| TSLA.US | $175.89 | -0.8% | 98.5M | 公允价值 | 持有 | 6/10 |
| CEG.US | $245.67 | +1.2% | 3.2M | 支撑区 | 买入 | 8/10 |
| COIN.US | $215.34 | +3.5% | 15.7M | 超买区 | 减持 | 5/10 |
| PLTR.US | $22.45 | +0.5% | 28.9M | 支撑区 | 买入 | 7/10 |

## 详细分析

### BABA.US - 阿里巴巴 ⭐⭐⭐⭐
**价格状态:** $141.01 (+1.7%)
- 52周区间: $66 - $125
- 成交量: 12.8M (高于均值)

**催化剂:**
- AI大模型密集发布（Qwen3.6-Max, Fun-ASR1.5）
- 蚂蚁消金年报超预期
- 4月22日重要消息待公布

**建议:** 🟢 买入
- 理由: 基本面改善，AI布局领先，催化剂密集
- 入场价: $138-142
- 止损: $130
- 目标价: $150-155

---

### NVDA.US - 英伟达 ⭐⭐⭐⭐
[详细分析...]

---

[其他股票分析...]
```

**分析时间：** 约3-5分钟
**数据来源：** Longbridge CLI实时数据

## 完整持仓分析示例

```
# 投资组合分析报告
日期: 2026-04-20 15:30

## 市场概况
- 情绪指数: 45 (谨慎乐观)
- 主要指数: 标普500 +1.2%, 纳指 +1.8%, 道指 +0.9%
- 关键催化剂: 美联储维持利率不变，科技股财报超预期

## 持仓概览
| 股票 | 数量 | 价值 | 盈亏 | 仓位% | 区间 | 建议 |
|------|------|------|------|-------|------|------|
| AAPL.US | 100 | $18,500 | +12% | 12.3% | 阻力区 | 减持 |
| TSLA.US | 50 | $12,000 | -5% | 8.0% | 支撑区 | 持有 |
| NVDA.US | 30 | $9,500 | +25% | 6.3% | 公允价值 | 持有 |

## 详细分析

### AAPL.US
**当前状态：**
- 价格: $185.50 (+0.8%)
- 52周区间: $164 - $199
- 成交量: 52M (20日均值 48M)

**价值区间：**
- 支撑: $170-175 (成交量聚集区)
- 公允价值: $175-182 (均线交汇)
- 阻力: $188-195 (前高区域)

**缺口分析：**
- 最近缺口: $182-$185 (向上，突破型，未填补)
- 距离: 当前价格已超过缺口
- 作用: 支撑
- 缺口类型: 突破缺口
- 填补概率: 低

**估值：**
- 市盈率: 28.5 (行业均值 25.2)
- 市净率: 47.8
- EPS增长: +8%

**新闻催化剂：**
1. [04-18] 苹果发布AI新功能，市场反应积极
2. [04-15] 供应链报告显示iPhone销量稳定

**建议：**
- 操作: 减持
- 目标仓位: $12,000 (8% of 组合)
- 行动: 卖出约 $6,500 (35股)
- 理由: 接近阻力区，市盈率略高，建议部分获利了结
- 止损: 不适用（减仓而非清仓）

---

## 组合层面建议

1. **风险评估：**
   - 集中度风险: 中等
   - 行业敞口: 科技 70%, 消费 20%, 金融 10%
   - 现金仓位: 15%

2. **建议再平衡：**
   - 卖出: AAPL $6,500 (接近阻力，估值偏高)
   - 买入: 可考虑增加防御性股票（现金充足）
   - 保留现金: $15,000 (等待机会)

3. **自选股关注：**
   - MSFT.US: 技术面形成支撑，基本面稳健
   - GOOGL.US: 回调至公允价值区间，可考虑建仓
```

## 技术细节

### 工具边界
- `analysis/analyze.py`: 当前主工具，负责 Longbridge 数据、估值、技术、多因子和仓位建议
- `analysis/serenity_chokepoint.py`: 研究覆盖层，只做架构卡口 thesis 评分、证据分层、研究优先级和投资置信度分离
- `harness/stock-harness.sh`: 收盘复盘的兼容入口，旧方向指标单独保留

### 数据来源
- **市场数据：** Longbridge CLI (`longbridge quote`, `longbridge kline history`)
- **持仓数据：** Longbridge CLI (`longbridge positions`, `longbridge portfolio`)
- **新闻资讯：** Longbridge CLI (`longbridge news`, `longbridge topic`)
- **情绪指数：** Longbridge CLI (`longbridge market-temp US`)

### 缺口识别算法
详见 [references/gap-theory.md](references/gap-theory.md)

### 价值区间计算
详见 [references/value-zone.md](references/value-zone.md)

### 产业溢价口径

三层估值模型区分两套 premium：

- `raw_growth_premium` / `raw_moat_premium`: 来自产业配置、护城河覆盖或人工 override 的原始解释值
- `effective_growth_premium` / `effective_moat_premium` / `effective_total_premium`: 经过总上限和风险门槛处理后的生效值

下游动作、偏离度判断和报告结论使用 effective premium；raw premium 只用于解释为什么某个主题或护城河可能值得研究。这样可以避免热门产业叙事在证据不足时直接推高估值和买入信号。

### 仓位管理规则
详见 [references/position-management.md](references/position-management.md)

## 输出口径

系统内部仍保留 `STRONG BUY` / `BUY` / `HOLD` / `SELL` 等模型信号，方便回测和机器读取；用户报告默认显示更保守的动作标签：

| 模型信号 | 用户动作 |
|----------|----------|
| STRONG BUY | 小仓位试探 / 等待确认 |
| BUY | 观察买点 / 分批小仓位 |
| HOLD / WEAK HOLD | 持有观察 |
| SELL / STRONG SELL | 减仓 / 避免新增 |

如果财报数据质量校验失败，系统会把激进买入信号降级为 `HOLD`，降低置信度，并在报告中展示数据质量警告。

## 注意事项

1. **教育用途：** 本skill提供的分析和建议仅供参考，不构成投资建议
2. **数据延迟：** Longbridge数据可能有延迟，请以券商实际数据为准
3. **风险提示：** 投资有风险，决策需谨慎
4. **配置调整：** 请根据个人风险承受能力调整配置参数

## 🚀 高级分析引擎 (v2.0新增)

### 概述

v2.0版本新增完整的量化分析引擎，提供专业级的风险、估值、技术和多因子分析。

### 安装

```bash
cd "$HOME/.agents/skills/stock-analysis/analysis"
pip install -r requirements.txt
```

### 快速使用

**命令行：**
```bash
# 分析单个股票
python analyze.py AAPL.US

# 分析自选股
python analyze.py --watchlist

# 分析持仓
python analyze.py --portfolio

# 保存报告
python analyze.py NVDA.US -o report.md
```

**Python API：**
```python
from analysis.engine import StockData, StockAnalysisEngine

stock_data = StockData(
    symbol="AAPL.US",
    prices=[150, 152, 151, 153, 155],  # 历史价格
    current_price=155,
    market_cap=2500000000000,
    sector="Technology",
    eps=6.5
)

engine = StockAnalysisEngine()
analysis = engine.analyze_stock(stock_data)
report = engine.generate_report(analysis, format='markdown')
```

### 新增功能

#### 1. 风险指标
- **Sharpe Ratio** - 风险调整后收益
- **Maximum Drawdown** - 最大回撤
- **Sortino Ratio** - 下行风险调整收益
- **Beta Coefficient** - 市场敏感性
- **Value at Risk (VaR)** - 风险价值
- **Historical Volatility** - 历史波动率
- **Calmar Ratio** - 回撤调整收益

#### 2. 估值指标
- **P/E Ratio** - 市盈率（行业调整）
- **PEG Ratio** - 市盈增长比
- **EV/EBITDA** - 企业价值倍数
- **P/FCF** - 自由现金流倍数
- **FCF Yield** - 自由现金流收益率
- **Graham Intrinsic Value** - 格雷厄姆内在价值
- **Valuation Score** - 综合估值评分

#### 3. 技术指标
- **Moving Averages** - 移动平均线（SMA/EMA）
- **RSI** - 相对强弱指标
- **MACD** - 指数平滑异同移动平均线
- **Bollinger Bands** - 布林带
- **Stochastic Oscillator** - 随机指标
- **ATR** - 平均真实波幅
- **Technical Score** - 技术评分

#### 4. 多因子模型
- **Quality Factor** - 质量因子（ROE、毛利率、盈利稳定性）
- **Value Factor** - 价值因子（P/E、EV/EBITDA、FCF Yield）
- **Growth Factor** - 成长因子（营收增长、EPS增长）
- **Momentum Factor** - 动量因子（价格动量、盈利动量）
- **Low Volatility Factor** - 低波动因子
- **Composite Factor Score** - 综合因子评分

### 分析报告示例

```markdown
# Stock Analysis Report: NVDA.US

## Overall Assessment
**Recommendation:** BUY (MEDIUM-HIGH confidence)
**Overall Score:** 72.5/100

### Score Breakdown:
- Risk Score: 65/100 (Moderate-High Risk)
- Valuation Score: 45/100 (Undervalued)
- Technical Score: 78/100 (Bullish)
- Factor Score: 82/100 (Strong)

## Risk Analysis
- Sharpe Ratio: 1.85 (Good)
- Maximum Drawdown: -22.5%
- Historical Volatility: 35.2%
- Beta: 1.45 (Aggressive)
- 95% VaR: -3.2%

## Valuation Analysis
- P/E Ratio: 39.2x (High for sector)
- PEG Ratio: 0.49 (Undervalued given growth)
- FCF Yield: 1.5%

## Technical Analysis
- RSI: 62.5 (Bullish momentum)
- MACD: Bullish crossover
- Price above 50-day and 200-day MA

## Multi-Factor Analysis
- Quality: 85/100 (Excellent ROE and margins)
- Value: 55/100 (Fair given growth)
- Growth: 95/100 (Exceptional growth)
- Momentum: 88/100 (Strong price momentum)
- Low Volatility: 45/100 (Higher volatility)
```

### 投资策略支持

| Strategy | Best For | Key Characteristics |
|----------|----------|---------------------|
| **Quality-Value** | Long-term investors | Focus on quality and value, conservative |
| **Growth-Momentum** | Growth investors | High growth focus, trend following |
| **Balanced** | Most investors | Diversified factor exposure |
| **Defensive** | Risk-averse | Low volatility, quality focus |
| **Aggressive Growth** | High-risk tolerance | Maximum growth exposure |

### 文件结构

```
stock-analysis/
├── analysis/
│   ├── engine.py           # 核心分析引擎
│   ├── analyze.py          # 命令行分析脚本
│   └── requirements.txt    # Python依赖
├── references/
│   ├── risk-metrics.md     # 风险指标详解
│   ├── valuation-metrics.md # 估值指标详解
│   ├── technical-indicators.md # 技术指标详解
│   └── multi-factor-model.md # 多因子模型详解
├── SKILL.md                # 主文档
└── README.md               # 本文件
```

### 性能指标

- **单股分析时间：** ~1-2秒
- **自选股分析（当前11只）：** quote 批量获取，单股完整分析并发执行；实际耗时主要取决于 Longbridge 财报和 K 线接口响应
- **数据要求：** 200天历史数据最佳
- **计算方法：** NumPy向量化计算

### API参考

详细API文档请参考：
- [references/risk-metrics.md](references/risk-metrics.md)
- [references/valuation-metrics.md](references/valuation-metrics.md)
- [references/technical-indicators.md](references/technical-indicators.md)
- [references/multi-factor-model.md](references/multi-factor-model.md)

---

## 扩展建议

### 添加更多指标
可以在 `SKILL.md` 中添加：
- RSI/MACD等技术指标
- 期权PCR比率
- 机构持仓变化

### 集成其他数据源
- 财报数据（SEC filings）
- 社交媒体情绪
- 宏观经济指标

### 自动化执行
- 连接交易API自动下单
- 设置价格提醒
- 生成定期报告
- **每日harness系统** - 自动复盘和指标调整 (见SKILL.md中Harness部分)

## 更新日志

- **v3.8.0** (2026-06-28): 🧭 产业 thesis 证据门 + premium 生效口径
  - ✨ `analysis/serenity_chokepoint.py` 将 `research_priority` 与 `investment_confidence` 拆开，低证据 thesis 可以提高研究优先级，但不能自动变成高投资置信度
  - 🔧 `--thesis` 不再进入候选股分类文本池，避免用户输入的 AI/power/compute 关键词污染所有标的的架构层级评分
  - ✨ `harness/generate_valuation.py` 新增 raw/effective premium 字段，并让下游估值动作使用 cap 后的 effective premium
  - 🧪 新增 `harness/tests/unit/test_industry_framework.py`，覆盖 thesis 污染、低证据置信度和 premium cap 口径
  - 📚 更新 README、SKILL 和 Serenity 框架参考，明确证据等级、研究优先级、投资置信度和产业溢价边界
  - ✅ 验证：`python3 -m pytest harness/tests/unit -q` 107 passed；`python3 -m compileall analysis harness watchlist_utils.py` 通过；skill quick validate 通过

- **v3.7.0** (2026-06-28): 🧠 策略轮动优化 + 回测日期修复
  - ✨ `harness/strategy_rules.py` 新增科技退潮识别：当 `QQQ/SPY` 和 `SMH/SPY` 同时转弱时，自动降级 AI、半导体、crypto、fintech 和高 beta 标的买入信号
  - ✨ 新增防御轮动袖珍仓：当科技转弱且 `XLU/XLP` 走强时，允许 `DUK` 等受监管公用事业标的以小权重进入防守配置
  - ✨ 新增估值跳变保护：核心价值相对上一期变化超过 30% 且无基本面更新时，买入类信号转为 `HOLD_REVIEW`
  - ✨ 新增价值信号确认门：低估但技术未确认的 `BUY_SMALL` 信号转为 `WAIT_FOR_CONFIRMATION`
  - 🔧 `strategy_backtest.py` 读取结构化市场相对强弱字段，并为 assessment 注入上一期 `core_value` 以支持估值稳定性检查
  - 🔧 `backtest.py` 改为解析最近有效 prediction/quotes 数据对，避免周末机械寻找不存在的日历日期
  - ✅ 验证：`python3 -m pytest harness/tests/unit -q` 104 passed；`python3 -m compileall harness analysis -q` 通过；`stock-harness.sh --backtest` 成功生成 2026-06-26 回测

- **v3.6.0** (2026-06-22): 🧭 Serenity 架构卡口覆盖层 + 工具隔离
  - ✨ 新增 `analysis/serenity_chokepoint.py`，用架构迁移、chokepoint 稀缺性、证据分层、分类纠错、财务验证、资金流解锁和负面筛选做 thesis 压力测试
  - ✨ 新增 `references/serenity-chokepoint-framework.md`，沉淀 Serenity-style 投资框架并说明和主分析流程的边界
  - ✨ 新增 `harness/stock-harness.sh`，把日报、回测和指标调整 harness 独立命名，避免和主分析工具混用
  - 📚 更新 README 和 SKILL 入口说明，明确常规分析、架构卡口分析、持续复盘三类调用方式
  - ✅ 验证：`serenity_chokepoint.py` 编译通过，示例 JSON 输出通过，`stock-harness.sh --help` 通过

- **v3.5.0** (2026-06-21): 🌡️ 五维市场环境 + Daily Harness 接入
  - ✨ `MarketEnvironmentAnalyzer` 升级为五维评分：估值、趋势、市场宽度、风险偏好、流动性
  - ✨ 新增硬性仓位上限：高估值、ATH、窄宽度、流动性收紧会直接限制总仓位
  - ✨ 新增 `harness/market_environment.py`，采集 `SPY/QQQ/RSP/SMH/XLU/XLP/HYG/JNK/UUP/VIXM` 并生成结构化环境 JSON
  - ✨ `daily-summary.sh` 自动输出 `market-environment-YYYY-MM-DD.json`，日报展示环境评分、仓位上限和触发的 cap
  - 🔧 `strategy_backtest.py` 优先读取结构化市场环境数据，旧 Markdown 解析保留为 fallback
  - ✅ 验证：`test_engine.py` 78 passed，`test_backtest.py` 21 passed，`market_environment.py` smoke test 通过

- **v3.4.0** (2026-06-21): 🧪 Harness 策略规则 + 组合回测
  - ✨ 新增 `harness/strategy_rules.py`，把市场环境过滤、买入信号降级、护城河和价值陷阱权重分层抽成可复用规则
  - ✨ 新增 `harness/strategy_backtest.py`，对比原始策略、优化策略和等权自选股，输出收益、回撤、胜率和近期持仓明细
  - 🔧 在高估值低情绪环境下降级 `GET_ON_BOARD/BUY/BUY_SMALL`，降低风险偏好急转时的买入强度
  - ✅ 验证：`python3 -m pytest harness/tests/unit/test_backtest.py -q` 18 passed；优化策略最大回撤从 -6.50% 降至 -4.45%

- **v3.3.0** (2026-06-21): 🔧 Skill 入口优化 + 报告口径同步
  - ✨ `SKILL.md` 精简为可执行入口文档，保留权威命令、强制工作流、推荐措辞和仓位纪律
  - ✨ `analysis/analyze.py` 支持权威自选股和持仓分析入口，统一 watchlist、portfolio、JSON 输出流程
  - ✨ 报告输出补充数据质量、业务质量、估值、技术和仓位建议字段，和 Skill 工作流保持一致
  - 🔧 `analysis/engine.py` 增强个股仓位建议、数据质量门控和保守推荐口径

- **v3.2.0** (2026-06-21): 📊 DCF/Shiller估值区间 + 日报估值集成
  - ✨ 新增 DCF 估值模型，基于 FCF、WACC、净债务和股本数计算每股内在价值
  - ✨ 新增 Shiller/CAPE 估值框架，作为有足够历史 EPS 时的周期调整估值锚
  - ✨ Graham 估值降级为参考锚，不再进入综合估值，避免高增长股票系统性高估
  - ✨ `daily-summary.sh` 先生成估值 assessment，再把估值区间、核心价值、偏离度、护城河和价值陷阱评分写入日报
  - 🔧 修复 `calc-index` 市值字段 `mktcap` 未映射导致 DCF 永远不触发的问题
  - 🔧 修复单模型估值时 DCF 权重未归一化导致核心价值被错误压低的问题
  - ✅ 验证：`python3 -m pytest` 93 passed，`generate_valuation.py MSFT.US` 成功走 DCF 路径

- **v3.1.0** (2026-06-21): 🎯 周频动态仓位 + Skill 口径同步
  - ✨ 动态仓位更新为“五维综合市场分数 + 周频调仓 + 5个百分点 no-trade band”
  - ✨ 根据本地 Longbridge 回测，默认每次只移动目标差额的约35%，避免每日阶梯调仓高换手
  - 📚 同步 `SKILL.md`、`README.md`、`references/position-management.md`、`references/market-regime.md` 的仓位区间和示例
  - 🔧 修复 `harness.tests.unit.test_backtest` 从仓库根目录运行时的 `backtest` 导入失败
  - 🔧 Markdown 分析报告补充 `Conflict Resolution` 区块，保持报告和分析结果一致
  - ✅ 全量测试：`93 passed`

- **v3.0** (2026-05-12): 🎯 三层估值引擎 + 行业调整 + 回测修复
  - ✨ 三层估值模型：PE百分位锚点 + 增长溢价 + 护城河溢价（加法，25%上限）
  - ✨ 增长/护城河溢价从乘法(+56%)改为加法(+25%上限)，消除系统性高估
  - ✨ PE锚点缺失时P/S比率→行业PE中位数fallback链
  - ✨ PE百分位逻辑修正：高PE历史=谨慎信号，非"便宜"信号
  - ✨ watchlist.json添加`moat_override`字段：NVDA(8.5)、AAPL(9.0)、MSFT(9.5)
  - ✨ 公用事业(DUK)行业调整：PE百分位-15点，价值陷阱阈值+20
  - ✨ backtest.py支持assessment格式回测，回测准确率83.3%/91.7%
  - 🔧 修复4个P0系统性Bug，回测方向准确率41.7%→83.3%
  - 📊 industry_config.yaml扩展至11个行业+6种护城河类型

- **v2.3.0** (2026-05-09): 🎯 财报数据集成 + 自迭代校验层
  - ✨ 真实财报数据集成 — 从 `longbridge financial-report` 获取利润表/资产负债表/现金流量表
  - ✨ 新增 `fetch_financials()` 财报拉取、`_validate_financial_data()` 数据质量校验层
  - ✨ 非干净数据（error）自动降级买入信号为 HOLD
  - ✨ 新增 `watchlist_utils.py` — 统一看板加载模块，所有模块动态加载
  - 🔧 修复循环 EPS 推导问题，修复季度数据缺失导致的 FCF 误判
  - 🔧 修复 PE 分位 N/A 时虚假买入信号

- **v2.1.2** (2026-04-21): 🔧 修正 VIX 符号
  - `.^VIX.US` 无法获取数据，改用 `VIXM.US`（VIX Mid-Term Futures ETF）

- **v2.1.1** (2026-04-21): 🔴 严重Bug修复：缺口检测逻辑错误
  - 修复 Open-Close 误判为缺口的问题，改用 High/Low 区间无重叠判定
  - 所有缺口分析报告需重新运行验证

- **v2.1.0** (2026-04-21): 🔧 系统化缺口检测
  - 新增缺口检测检查清单（5步强制流程）
  - 新增系统化检测函数和表格输出模板
  - 新增 jq 查询验证模板

- **v2.0** (2026-04-21): 重大升级 - 量化分析引擎
  - ✨ 新增风险指标计算（Sharpe Ratio、最大回撤、Beta、VaR等）
  - ✨ 新增估值指标体系（P/E、PEG、EV/EBITDA、Graham内在价值等）
  - ✨ 扩展技术指标（RSI、MACD、布林带、随机指标、ATR等）
  - ✨ 实现多因子模型（Quality、Value、Growth、Momentum、Low Volatility）
  - ✨ 创建综合分析引擎和Python API
  - ✨ 支持命令行和Python两种使用方式
  - ✨ 生成专业级Markdown分析报告
  - 📚 新增4个详细参考文档
  - 🎯 综合评分系统（0-100分）和投资建议

- **v1.1** (2026-04-21): 增加Harness系统
  - 每日总结和复盘机制
  - 预测准确率回测
  - 跟踪指标自动调整
  - 持续改进框架

- **v1.0** (2026-04-20): 初始版本
  - 实现完整分析流程
  - 缺口理论支持
  - 价值区间分析
  - 仓位管理建议

## 反馈与贡献

如有问题或建议，请联系开发者或提交issue。

---

**免责声明：** 本工具仅供教育和研究目的，不构成任何投资建议。投资决策应基于个人情况并咨询专业顾问。过往表现不代表未来收益。市场有风险，投资需谨慎。
