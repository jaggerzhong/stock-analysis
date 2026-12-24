---
name: stock-analysis
description: '研究美股与港股的产业链、公司商业模式、观察表筛选、估值与上车区间、持仓与风险预算。适用于 AI 产业链、昨晚股市、行业周检、财报追踪、估值变化、历史回测，以及按需比较现金担保 Sell Put 和 LEAPS 替股。也支持单独查询市场情绪、股票或加密资产支撑阻力及缺口。'
---

# 股票投资研究

按用户问题从对应环节开始。完整研究沿行业、公司、估值、组合、跟踪、回测展开。单项问题只检查会影响答案的前提。先给结论、证据截止时间和最大不确定性，再列关键假设、反证与下次检查。区分研究优先级、估值、账户可承担的风险和已验证的结果。

从 Skill 根目录运行命令。全表收盘研究与历史重放用[统一工作流](references/investment-workflow.md)。[观察名单](references/watchlist.json)由 `watchlist_utils` 读取。默认不改名单、不访问账户、不安装定时任务、不下单。

## 1. 行业探索

- 从可证伪的需求假设和替代路径出发，沿采购、生产、部署、使用和回款找瓶颈。逐环节写出谁出钱、数量、单价或成本占比、交付周期、审批、替代方案和受益公司。标明数据日期、来源及未知比例。
- 按[行业筛选标准](references/investment-research.md)和[证据分级](references/serenity-chokepoint-framework.md)，从客户披露、供应商名录、合同和监管文件主动找表外公司。列出入选与排除理由、缺少的证据及下一项验证。新增观察项时用[扩表检查](references/sector-models.md#扩充观察表)。
- AI 先运行 `python3 -m harness.investment_lab map --theme ai`，对照 [AI 基础设施周期](references/ai-infrastructure-cycle.md)检查算力替代、存储、互联、供电与燃料、并网许可、机房建设、模型和终端应用。区分资本开支计划、订单、交付、利用率和回款。核对扩产、库存、毛利、客户集中和拥挤风险。单一新闻、跌幅或一季开支变化都不足以确认或推翻假设。

<a name="required-workflow"></a>

## 2. 公司研究

- 先核发行人、证券单位、拆股、币种、财期与披露日。问“谁在买”时区分产品客户和证券持有人。用最新财报、公告、监管原文核对客户付款能力、业务份额、定价权、政策生效日和竞争变化。
- 把新增销量和单位利润推到税后经营利润、再投资、净债务与稀释后每股现金流。比较增量资本回报和资本成本。按[行业模型](references/sector-models.md)核对本期及前期滚动四季经营现金、现金资本开支与自由现金流。高投入阶段单列融资风险和现金质量，禁止机械加回支出或据此提高倍数。
- 结合[逐公司假设](references/investment-theses.json)记录预期兑现时间、反证、复查日和资金的替代用途。可用 `python3 -m harness.investment_lab cases BOOK.json --as-of YYYY-MM-DD` 复盘[有日期的研究案例](references/investment-decisions.md#case-format)。历史分析只使用当时已知信息。

<a name="company-research-baselines-v54"></a>

## 3. 估值与上车条件

请求完整观察表时，按交易所分别取得最新完整收盘。已有合格原始快照可直接复用。将 US.json 和 HK.json 替换为命令打印的快照路径，指定新输出目录。

```bash
# 一次采集并汇总两个市场
python3 -m harness.investment_workflow refresh --out NEW_DIR

# 或分别采集并指定快照复算
python3 -m harness.research_run --market US
python3 -m harness.research_run --market HK
python3 -m harness.investment_workflow close --us US.json --hk HK.json --out NEW_DIR

# A 股独立白盒估值流水线（严格独立于美/港股观察名单，默认要求 15:05 CST 收盘后采集）
python3 -m harness.cn_valuation close --out NEW_CN_DIR
```

- 检查交易日、采集时间、常规收盘、公司行动、财务质量及收盘后公告。每个市场单列日期和币种。仅问单一市场时可直接用该市场原始报告。缺资料要说明缺口，禁止用另一市场或盘中报价填补。
- 从 `current.json` 的 `thesis.industry` 查行业节点和缺口，`thesis.companies` 查盈利假设与反证，`rows` 查每项结果（含 `implied_growth_5y` 反向 DCF 隐含五年营收增速及只读 `z_hybrid_ref` 赔率参考）。追溯原快照的 `changes`、`continuity`、`valuation_coverage` 和交易冻结。全表列出每个标的的收盘价、区间、来源、状态与下一次复核条件，含缺数和只跟踪行情的项目。按[复核规则](references/valuation-coverage.md)解释输出。
- 展示低、中、高情景，解释三至五年收入、利润率、再投资、增长持续期和折现率。反向 DCF 标明解的是收入还是自由现金流/盈利增长。将行业交叉估值与公司登记假设分开。`z_hybrid_ref` 与个股席勒估值 CAPE 仅作赔率/风险参考，不解除任何交易冻结或授权执行。
- 仅 `conditional` 且有明确研究区时展示条件上车区，触及或跌穿先复核。对 `review` 列阻碍，对 `scenario` 注明单项假设，`missing` 留空，`tracking` 只报行情。模型候选、技术支撑、历史折扣、单一估值或原始买入信号都不能解除交易冻结。禁止二次折价和为填满表格推算买点。
- 回答“为什么估值变了”时对齐财期和每股口径，对照历史登记、前次快照和本次结果。分解价格、业绩、假设、方法与拆股影响。缺历史快照时，用户记忆中的区间只能列为待核参考。详见[登记与诊断](references/legacy-workflows.md#company-research-baselines-v54)。

<a name="position-management"></a>

## 4. 组合与资金

- 只在用户要求账户分析时用 `python3 analysis/analyze.py --portfolio`。脚本自动核对长桥持仓、结算现金/净资产、无 OPRA 权限时的期权净值反推估算，并计算 60/252 日协方差矩阵、Euler 风险贡献、日度 VaR/CVaR 与情景压测。未知项保留，缺少账户依据时只做标明假设的测算。
- 按[市场环境](references/market-regime.md)和[仓位约束](references/position-management.md)比较维持现状、持币等待、分批买股和减仓。检查行业相关性、集中度、个股和组合回撤风险。新增额度取账户、市场和分档余量的最小值，可以为零。情绪影响风险预算，技术位仅辅助时机。
- 常规账户建议按[现行配置](analysis/config.yaml)测算。默认周度复查，目标变化不足 5 个百分点时维持，通常调整差额的 35%，硬上限优先。最低现金 5%，总仓上限 95%，单一发行人 15%，行业 30%。七二一方案将现金底线提高到 20%，70% 底仓目标受限，10% 机动上限可闲置。
- 盘中报价无时间戳或超过五分钟、数据不可用或财务质量未通过时暂停新增建议，列明原因。单股与名单诊断可用 `python3 analysis/analyze.py NVDA.US` 或 `--watchlist`，原始信号与实际风险约束分列。
- 仅按需研究[现金担保卖沽](references/cash-secured-put.md)或 [LEAPS 替股](references/leaps-replacement.md)。同一账户先预留全部接货、行权及已有义务，再算整张合约、成本和最坏损失。卖沽占用现金，替股释放的钱来自卖出可用正股，单买看涨期权消耗现金。不同方案不能重复使用同一笔资金。

## 5. 持续跟踪

- 比较两期时在 `close` 命令加 `--previous PREV_DIR`，传上一次完整工作流输出目录。保留原始披露、估值版本和当时结论。每日核对报价与新增证据，重大财报、政策或股本变化触发复核，每季检查预测误差。相同快照重跑只算一次。
- 按[运行手册](references/research-operations.md)分别跑市场。`python3 -m harness.research_run --market US --mode events` 核对公告、业绩与指引，`--mode weekly` 提供周检查清单。按[事件复核](references/research-monitor.md)核实原始披露，待核事件维持暂停。周检要实际核对行业指标和反证。
- 收盘定时任务运行 `python3 -m harness.investment_workflow scheduled --market US` 或 `--market HK`。市场参数只决定触发日历，每次都汇总两市全表并对比上一份成功归档。用 `changes.md` 或 `changes.csv` 逐项列出上期与本期收盘、估值和条件区，注明未变、无新收盘、不可比和复核限制。休市或重复触发时跳过。分市场事件和周检继续用 `research_run` 加 `--scheduled`，复读原始归档用 `python3 -m harness.research_run --replay FILE.json`。
- 市场和技术面单项问题见[长桥数据](references/longbridge-cli.md)、[支撑阻力与成交量](references/support-resistance.md)及[缺口](references/gap-theory.md)，无需读取账户。用 `scripts/volume_profile.py --input-format longbridge`（可直接读取 `longbridge kline history --format json`）结合多窗口成交量、拐点和已完成 K 线区分近期与主要阻力。注明窗口和数据截止日。

## 6. 历史回测

```bash
python3 -m harness.investment_workflow replay --archive ARCHIVE --previous V210_RESULTS --baseline V211_RESULTS --out NEW_DIR
```

- 保留 [V2.11 冻结选股基准](references/v211-baseline.json) 与原日常交易保护。按[预设标准](references/investment-acceptance.md)核验输入和控制组，以剔除 SNDK 的同池结果为主，同时列原池、满仓等权、同加仓日历等权、等现金对照、费用压力、分段表现与日度最大回撤。
- 先锁定可用信息、股票池与规则，再关联后续结果。分别说明预测误差、首次入区样本与有资金约束的组合收益。区分存档决定、重建区间与事后探索。报告覆盖、未成熟样本、缺价、漏选、名单偏差和重复使用历史。零样本记为缺证据。未验证的行业发现、买点、仓位和期权策略不升级。
- 专项问题按需读[产业爆发前筛选](references/industry-hindsight.md)、[观察表历史检验](references/watchlist-backtest.md)或[旧版本与兼容命令](references/legacy-workflows.md)。研究结论不保证未来回报。
