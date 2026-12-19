# AI Infrastructure Cycle Framework

Use this reference for AI infrastructure and applications, capital spending, storage, compute, optical networking, semiconductor equipment, data centers and power. For an industry-only request, finish with the candidate table in [the three-stage workflow](investment-research.md). Apply valuation and execution sections only when those stages are in scope.

## 先识别谁出钱，谁收钱

平台和数据中心运营商重点核实现金资本支出、租赁义务、投产率及增量回报。设备商重点核实订单转验收、存货、应收和回款。按[现金流复核规则](sector-models.md)把经营现金流与自由现金流拆开。扩建期仍有充足自由现金流可作为正面证据。经营现金流为负、应收增长失控或依赖再融资要单独标记，不能单凭 AI 主题豁免。

## 从用户需求反推，再沿交付过程验证

先定义时间、地域、工作负载和计量单位。例如把“AI 会发展”拆成付费请求数、每次请求的计算量、缓存命中率和单位算力效率。用训练与推理两张表。一次模型更新和持续在线服务的容量需求不同。先比较同等质量、延时和可用性下的几种方案，再选一条有证据的路线走到底，说明其他路线会削弱谁的收入。

| 环节 | 要调查的具体问题 | 建议核对的证据或单位 |
|---|---|---|
| 需求与替代 | 训练、后训练、批量推理、低延时在线和端侧推理分别需要什么？比较通用 GPU、定制加速器、CPU 或端侧芯片，以及小模型、量化、蒸馏和缓存 | 任务成功率、首字延迟、每秒输出、每项成功任务成本、峰值并发、迁移软件的工程代价 |
| 设计与制造 | 谁设计，谁提供工具、IP、晶圆代工、设备和材料？从晶圆到可用裸片损耗在哪里？ | 设计冻结、流片、晶圆月产、每片良品、良率变化、代工和设备交期 |
| 内存、封装与板卡 | 需要多少 HBM、硅中介层、基板、先进封装、测试、PCB、供电器件及散热部件？兼容与认证由谁控制？ | 逐型号物料表、每套数量、单价、已认证供应商、封装可交付良品及备选路线 |
| 买家及整机 | 谁提出需求、签约、付款、组装、拥有设备、租用算力？芯片厂、整机代工厂、服务器品牌、云厂、模型团队之间如何结算？ | 采购标书、预付款、不可撤销订单、渠道库存、实际交付和收入确认。区分采购服务器、自建、托管与租云 |
| 集群部署 | 谁负责机柜上架、供配电、散热、互联、光模块、交换机、存储和软件集成？验收卡在哪里？ | 机柜功率、互联拓扑及端口数、光铜方案、存储吞吐、单机测试、集群压测、故障率、可用加速卡小时 |
| 场地与能源 | 土地、供电、水、网络和设备到货，哪条路径决定实际开机日？谁承担电网改造、延期或最低用量成本？ | 按下方项目表核对合同容量、实际送电、已装和已验收负载。并行路径取最晚完成时间，串行工程才相加 |
| 模型迭代 | 数据授权及清洗、预训练、微调或对齐、评测、安全审查、推理优化、灰度发布、线上监控和反馈迭代分别在哪一环消耗资源？ | 每次有效训练时长、利用率、重试、同质量推理成本、模型更新周期、线上付费工作量。注明算力归属及租赁方式 |
| 个人用户 | 入口是独立应用、搜索、社交还是终端？谁付钱？ | 付费转化、留存、广告增量毛利、推理补贴。免费使用量单列 |
| 企业 | 调用 API、购买软件席位或私有化部署？能否接入企业数据和工作流、通过权限与安全验收？ | 从试点到生产、付费活跃席位、续费、任务完成成本、部署运维、可量化节省。区分客户节省和供应商收入 |
| 政府 | 谁负责预算、采购、数据分级、云或本地部署审批、评测验收及后续审计？ | 按司法辖区查预算、框架协议、授标、实际任务订单、验收和拨款。框架上限不计作已实现收入 |
| 反馈到下一轮 | 使用量、价格和续费能否支付电费、租赁及折旧，并支持下一轮资本开支？ | 单位贡献、现金回收期、增量投入资本回报、下一轮采购或取消。比较效率提高令总需求上升与下降的两种情况 |

## 每张卡成本和利润归属

明确型号、版本、内存容量、形态、币种、报价时间、批量和资料层级。分别建立下列分母，客户的整机价不能当作制造商的物料成本。

1. **单颗封装芯片的制造成本**。从逻辑裸片、HBM、先进封装、基板、测试和损耗分项计算。已包含良率的良品报价不再扣损耗。若来源只给其中一项，就计算该项占比，其余合并列为未拆分。
2. **单张板卡或模组**。以封装芯片为一项，加外部供电、板材、连接、散热和组装等。标明哪些已含在供应商成交价内。区分物料成本、出厂价、渠道价和客户实付。
3. **每张已上线卡的投资额**。按实际架构分摊主机、网络、机柜、建筑、供配电和冷却等，记录已购买与已验收数量。若整机报价包含加速器，不重复加裸卡价格。
4. **每小时可用算力或每个成功任务成本**。在相同计量期内把折旧或租金、电费、运维等分摊到实际可用卡小时或已完成任务。避免把整笔资本开支和同一资产折旧重复算入。

每张表列分项、数量、单价或区间、分项金额、分母、占比、来源日期、可信度和受益企业。占比用同一口径的分项除以总额。可比区间用成套情景重算。可用总额与已知分项之差列残余，负残余先查口径。总额未知时只报用量或有依据的区间。成本权重、供货份额和毛利率各自独立。

## 能源、资质与项目审批

先锁定项目、地址或县市、国家或州、供电公司及电网区域。资料不够时写明示范辖区，项目与示范规则分开。对比电网新增供电、专用线路、现场发电或热电联产、购电协议及储能。分别说明电力从哪里物理送达、谁付电费、合同覆盖什么时段、备用多久、燃料和可靠性约束。购电合同与可通电容量分列，电池功率和储能时长分列。

- 写出从电源、输变电、配电、备用和不间断供电到机柜的路径。平均设施功率约为平均 IT 功率乘同口径 PUE。用实际负载曲线估算电量，区分铭牌峰值、平均负载与可用兆瓦。若已知设施总功率，不重复乘 PUE。
- 每个项目给出「事项、申请方、主管机构或合同方、适用条件、规则或案号、申请与获批日期、剩余步骤、预计送电或投产日、延期对收入的影响」。分开核对土地用途与建设、消防、取水排水、环保和备用机组排放、用电接入及输电扩建、自建电源和燃料安排。区分新增负荷接电与发电侧并网。明确哪些是法定许可、合同条件、客户认证或待查事项。
- 核实最新有效原文、生效及过渡安排。追踪芯片出口许可、能源费率、隐私、数据跨境、模型上线和政府采购限制。不得把某县规定推广到整个国家，或把另一厂商的设备配置套用到客户项目。
- 项目卡点要落实到谁能多交付、谁有议价权、何时验收、谁承担延期损失。用上游供货与下游项目进展交叉核对，列出催化事件、替代路线和可证伪条件。

## Non-Negotiable Principle

CapEx is necessary but not sufficient. Rising capital expenditure can validate demand while the stock still underperforms because valuation, competition, capacity expansion, inventory, customer concentration, or free cash flow deteriorates.

Map the complete causal chain:

`end usage and monetization -> hyperscaler CapEx -> supplier orders/backlog -> shipments -> revenue -> gross margin -> free cash flow`

Do not skip a link. Label missing evidence explicitly and lower investment confidence.

## Research Order

1. Identify the architecture layer and physical bottleneck.
2. Classify the cycle as accelerating, digesting, decelerating, or contracting.
3. Determine where revenue capture occurs now: infrastructure payee, platform payer, or downstream application.
4. Verify demand through CapEx, orders, backlog, pricing, utilization, and customer qualification.
5. Test the supply response through qualified capacity, yields, lead times, inventory, and delivery schedules.
6. Check whether revenue converts into gross margin, operating cash flow, and free cash flow.
7. Apply cycle-appropriate valuation and an explicit bear/base/bull range.
8. Measure crowding, liquidity, leverage, ETF/ADR premiums, and portfolio concentration.
9. For a portfolio request, separate the action for new money, existing core holdings, oversized winners, and impaired positions.
10. Define add, hold, trim, and exit triggers before presenting an action. Stop at the requested stage.

## Cycle States

| State | Operating Evidence | Default Interpretation |
|-------|--------------------|------------------------|
| Accelerating | CapEx, orders, backlog, pricing, and margins rise together | Thesis strengthening; valuation and crowding determine entry |
| Digesting | CapEx remains high while order growth or utilization pauses | Hold/selective entry; distinguish digestion from structural decline |
| Decelerating | CapEx growth, orders, pricing, or margins slow across multiple indicators | Reduce confidence and trim weak or expensive exposure |
| Contracting | CapEx cuts combine with cancellations, inventory build, price declines, and margin compression | Thesis break candidate; prioritize capital protection |

Do not classify the cycle from a single quarter or headline. Require at least two independent operating indicators, preferably across customer and supplier data.

## Revenue Capture

Separate the stack by who pays and who receives cash:

| Role | Examples | What Must Be Proven |
|------|----------|---------------------|
| Infrastructure payee | Compute, memory, networking, equipment, power | Orders, backlog, ASP, capacity, yield, margins, cash conversion |
| Platform payer | Hyperscalers and model platforms | AI revenue, utilization, incremental ROIC, FCF after CapEx |
| Downstream application | Enterprise and consumer AI products | Paid usage, retention, unit economics, distribution, inference cost |

Infrastructure payees can monetize earlier, but they also face cyclicality and capacity expansion. Platform payers may look worse during the build phase and improve when monetization inflects. Do not permanently prefer one layer; identify the current revenue-capture stage.

## Layer-Specific Checks

| Layer | Primary Evidence | Structural Risks |
|-------|------------------|------------------|
| Storage/HBM/DRAM/NAND | Bit demand/supply, contract and spot pricing, inventory days, mix, yields | Peak-cycle earnings, oversupply, customer qualification, rapid capacity expansion |
| Optical networking | 800G/1.6T shipments, backlog, yields, customer validation, product mix | Route substitution, customer concentration, delayed platforms, price competition |
| Compute/accelerators | Cloud demand, utilization, platform transitions, supply, ecosystem lock-in | Custom silicon, export controls, customer concentration, multiple compression |
| Semiconductor equipment | Orders, book-to-bill, fab schedules, service revenue | Project delays, export restrictions, double ordering, long lead-time reversal |
| Data-center power | Contracted backlog, interconnection, delivery timing, financing cost, project returns | Permitting, grid constraints, capital intensity, commodity exposure |
| Hyperscalers/platforms | AI revenue run rate, paid usage, attach rate, utilization, incremental ROIC | CapEx without monetization, margin dilution, stranded or obsolete capacity |

Treat technically uncertain claims as hypotheses. For example, optical networking relieves bandwidth, latency, and power bottlenecks; do not present it as literal storage replacement without confirmed technical evidence.

## Confirmation Stack

Use four evidence levels:

1. Demand intent: budgets, CapEx guidance, management commentary.
2. Commercial proof: orders, backlog, prepayments, contracts, customer qualification.
3. Delivery proof: shipments, utilization, yields, lead times, inventory movement.
4. Economic proof: revenue, gross margin, operating cash flow, and free cash flow.

Cap aggressive actions when only demand intent exists. Raise confidence as evidence progresses from intent to economic proof.

## Supply Response And Expansion Risk

Distinguish announced, installed, qualified, and productive capacity. Compare the timing of productive supply with expected demand rather than comparing headline expansion totals.

Flag the thesis when:

- productive capacity growth exceeds demand growth;
- lead times shorten while inventory rises;
- spot or contract prices weaken despite shipment growth;
- yields improve faster than demand, creating unexpected supply;
- customers qualify substitutes or bring critical components in-house;
- supplier CapEx rises while downstream CapEx or usage slows.

## Valuation

Use bear/base/bull scenarios and show which assumptions drive the range.

- Cyclical suppliers: use cycle-normalized earnings, mid-cycle margins, EV/EBITDA, P/B, and FCF across the cycle. Do not rely on peak earnings P/E.
- Secular infrastructure growers: connect revenue growth, margins, reinvestment, and FCF to a defensible multiple.
- Hyperscalers: assess incremental ROIC, AI revenue, utilization, and FCF after CapEx rather than treating CapEx as pure value creation.
- Thematic ETFs: use look-through valuation based on weighted holdings, normalized earnings, concentration, fees, and market-price premium/discount.

If price exceeds the optimistic scenario without new operating evidence, mark the position as extended even when the industry thesis remains intact.

## Crowding And Liquidity

Check:

- ETF or ADR premium/discount and creation/redemption liquidity;
- leveraged ETF and short-dated option activity;
- turnover relative to the underlying shares;
- concentration in the same customers and CapEx factor;
- index inclusion, new listings, float unlocks, and competing vehicles;
- one-way positioning after large gains or gap moves.

Crowding is not a standalone sell signal. It lowers entry quality, raises drawdown risk, and requires smaller staged entries or wider valuation margins of safety.

## Execution Matrix

| Investor State | Default Action |
|----------------|----------------|
| New money after a large run | Start with 10-20% of the planned position; add only on operating confirmation or a valuation reset |
| Existing core holding within risk limits | Hold while the causal chain remains intact; review on earnings, not daily price noise |
| Oversized winner | Rebalance leverage, premium vehicles, duplicate exposure, and lower-quality names first |
| High-cost impaired position | Re-underwrite from current price; never average down solely because price fell |

Use a staged entry by default. Rebalance weekly, respect the normal 15% single-stock and 30% sector caps, and avoid leverage as a substitute for a missed entry.

## Add, Hold, Trim, Exit

| Action | Required Evidence |
|--------|-------------------|
| Add | Valuation offers margin of safety and at least two demand/delivery/economic indicators improve |
| Hold | Thesis and cycle evidence remain intact, valuation is within the base range, and position risk is acceptable |
| Trim | Position or sector exceeds limits, price exceeds the bull case, premiums are excessive, or cycle evidence decelerates |
| Exit | Multiple independent indicators show a broken causal chain: CapEx cuts, cancellations, inventory build, pricing weakness, margin compression, or structural substitution |

Do not exit from one large down day. Do not wait for a formal CapEx cut when leading orders, inventory, pricing, and margins already corroborate deterioration.

## Cross-Asset Roles

Treat cash as optionality and gold as a hedge against monetary or geopolitical risk, not as substitutes for verified growth. Set total exposure from the market-regime model before sizing the AI theme. Avoid making rate-sensitive metals or crypto a core AI position without a separate thesis.

## Common Mistakes

- Buying a theme because the label is attractive without inspecting holdings or valuation.
- Treating CapEx guidance as guaranteed supplier revenue.
- Ignoring capacity expansion because end demand is strong.
- Using current peak earnings to call a cyclical supplier cheap.
- Calling every correction a buying opportunity without checking inventory and margins.
- Confusing understanding with permission to exceed portfolio risk limits.
- Switching repeatedly between sectors based on short-term price leadership.
