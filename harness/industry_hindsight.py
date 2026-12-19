"""Replay a dated, manually coded industry screen before joining outcomes."""

import argparse
import json
import os
import subprocess
from datetime import date
from pathlib import Path
from statistics import median

from watchlist_utils import load_valuation_watchlist

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "harness/data/sector-study/industry"
CUTOFF = "2022-11-29"
# Source date, accession, original filing, FY label. EVIDENCE stores supplier role and
# commercial evidence. Empty product means no direct externally sold AI computing link.
BASE = {
    "AAPL.US": ("2022-10-28", "0000320193-22-000108", "aapl-20220924.htm", 2022),
    "BABA.US": ("2022-07-26", "0001104659-22-082622", "baba-20220331x20f.htm", 2022),
    "BE.US": ("2022-02-25", "0001664703-22-000034", "be-20211231.htm", 2021),
    "CEG.US": ("2022-02-25", "0001868275-22-000020", "ceg-20211231.htm", 2021),
    "COIN.US": ("2022-02-25", "0001679788-22-000031", "coin-20211231.htm", 2021),
    "DUK.US": ("2022-02-24", "0001326160-22-000072", "duk-20211231.htm", 2021),
    "GOOGL.US": ("2022-02-02", "0001652044-22-000019", "goog-20211231.htm", 2021),
    "MRVL.US": ("2022-03-10", "0001835632-22-000016", "mrvl-20220129.htm", 2022),
    "MSFT.US": ("2022-07-28", "0001564590-22-026876", "msft-10k_20220630.htm", 2022),
    "NVDA.US": ("2022-03-18", "0001045810-22-000036", "nvda-20220130.htm", 2022),
    "SBSW.US": ("2022-04-22", "0001786909-22-000026", "sbsw-20211231.htm", 2021),
    "SMCI.US": ("2022-08-29", "0001375365-22-000103", "smci-20220630.htm", 2022),
    "TSLA.US": ("2022-02-07", "0000950170-22-000796", "tsla-20211231.htm", 2021),
}
EVIDENCE = {
    "NVDA.US": (
        "训练与推理 GPU",
        "MD&A 的 Data Center 增长归因于云和 AI 客户购买 Ampere，明确涉及训练、推理。",
    ),
    "MRVL.US": (
        "数据中心互连芯片",
        "Business 将云端及本地 AI 系统、以太网交换列为数据中心终端市场，另有该市场销售披露。",
    ),
    "SMCI.US": (
        "服务器与存储",
        "Business 的服务器产品及客户覆盖企业机房、云与 AI，披露服务器和存储销售。",
    ),
    "MSFT.US": (
        "Azure 机器学习工具",
        "Business 中 Azure 为开发者提供模型开发工具，云服务已贡献收入。",
    ),
    "GOOGL.US": (
        "Google Cloud 机器学习服务",
        "Business 对企业提供机器学习工具，MD&A 单列 Google Cloud 收入。",
    ),
    "BABA.US": (
        "阿里云 AI 基础设施",
        "20-F 的 Cloud 将云计算与 AI 结合，抵销后云分部收入 745.68 亿元，包含钉钉。",
    ),
    "BE.US": (
        "",
        "Business 以数据中心举例说明供电品质需求。供电是相邻环节，仍需客户签约、投运和回款证明。",
    ),
    "CEG.US": (
        "",
        "发电和售电可以受益于新增负荷，未据此认定提供模型计算。基期是分拆前业务的合并口径。",
    ),
    "DUK.US": ("", "电力及燃气业务已有客户，尚需核查新增机房负荷、并网和费率审批。"),
    "TSLA.US": (
        "",
        "汽车与能源业务以及自动驾驶研发，使用机器学习不等于向第三方出售算力。",
    ),
    "AAPL.US": (
        "",
        "Cloud Services 描述跨设备内容存储与同步，未据此推断企业模型训练服务。",
    ),
    "COIN.US": (
        "",
        "Transaction revenue 来自加密资产买卖手续费，未建立对外算力交付关系。",
    ),
    "SBSW.US": ("", "PGM 采矿业务距模型部署较远，未建立直接供货与算力需求的对应关系。"),
}
LATER = {
    "2513.HK": (
        "2026 年港股发行",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0107/2026010701799_c.pdf",
    ),
    "SPCX.US": (
        "2026 年纳斯达克上市",
        "https://www.nasdaq.com/newsroom/spacex-ipo-rocket-company-launches-historic-ipo",
    ),
    "SNDK.US": (
        "2025 年分拆上市，不回填前身",
        "https://investor.sandisk.com/news-releases/news-release-details/sandisk-celebrates-nasdaq-listing-after-completing-separation",
    ),
}
FY25 = {
    "0000320193-25-000079": "aapl-20250927.htm",
    "0000950170-25-090161": "baba-20250331.htm",
    "0001628280-26-006516": "be-20251231.htm",
    "0001868275-26-000032": "ceg-20251231.htm",
    "0001679788-26-000015": "coin-20251231.htm",
    "0001326160-26-000014": "duk-20251231.htm",
    "0001652044-26-000018": "goog-20251231.htm",
    "0001835632-25-000057": "mrvl-20250201.htm",
    "0000950170-25-100235": "msft-20250630.htm",
    "0001045810-25-000023": "nvda-20250126.htm",
    "0001628280-26-026991": "sbsw-20251231.htm",
    "0001375365-25-000027": "smci-20250630.htm",
    "0001628280-26-003952": "tsla-20251231.htm",
}
CIKS = {
    s: v["ciks"][-1]
    for s, v in json.loads(
        (ROOT / "references/history-issuers.json").read_text()
    ).items()
    if v.get("ciks")
}


def url(symbol, accession, filename):
    return f"https://www.sec.gov/Archives/edgar/data/{CIKS[symbol]}/{accession.replace('-', '')}/{filename}"


def screen(symbol):
    if symbol not in BASE or BASE[symbol][0] > CUTOFF:
        reason, source = LATER.get(symbol, ("无截止日前证据", None))
        return {
            "symbol": symbol,
            "status": "unavailable",
            "reason": reason,
            "source": source,
        }
    filed, acc, file, fy = BASE[symbol]
    product, reason = EVIDENCE[symbol]
    return {
        "symbol": symbol,
        "status": "selected" if product and reason else "excluded",
        "role": product,
        "reason": reason,
        "source": url(symbol, acc, file),
        "filed": filed,
        "fy": fy,
    }


def annual(facts, fy, ccy, accession=None):
    def get(tags):
        for tag in tags:
            values = [
                x
                for x in facts.get(tag, {}).get("units", {}).get(ccy, [])
                if x.get("fy") == fy
                and x["form"] in ("10-K", "20-F")
                and x.get("start")
                and x["end"][:4] == str(fy)
                and (not accession or x["accn"] == accession and x["filed"] <= CUTOFF)
                and 350
                <= (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days
                <= 375
            ]
            if values:
                return min(values, key=lambda x: x["filed"]), tag
        return None, None

    r, rt = get(
        [
            "Revenues",
            "RegulatedAndUnregulatedOperatingRevenue",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenue",
        ]
    )
    c, ct = get(
        [
            "NetCashProvidedByUsedInOperatingActivities",
            "CashFlowsFromUsedInOperatingActivities",
        ]
    )
    if not r or not c or any(r[k] != c[k] for k in ("accn", "start", "end", "filed")):
        return None
    op, tag = get(["OperatingIncomeLoss"])
    has_op = op and all(r[k] == op[k] for k in ("accn", "start", "end", "filed"))
    return {
        "operating_income": op["val"] / 1e6 if has_op else None,
        "end": r["end"],
        "filed": r["filed"],
        "accession": r["accn"],
        "revenue": r["val"] / 1e6,
        "cfo": c["val"] / 1e6,
        "tags": [rt, ct] + ([tag] if has_op else []),
    }


def read_facts(cache, symbol):
    name = f"CIK{CIKS[symbol]:010d}.json"
    path = cache / name
    if not path.exists():
        path = OUT / "raw" / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            data = subprocess.check_output(
                [
                    "curl",
                    "-fsSL",
                    "--max-time",
                    "45",
                    "-A",
                    os.getenv(
                        "SEC_USER_AGENT",
                        "stock-analysis/1.0 historical equity research",
                    ),
                    "https://data.sec.gov/api/xbrl/companyfacts/" + name,
                ]
            )
            if int(json.loads(data)["cik"]) != CIKS[symbol]:
                raise ValueError(symbol)
            path.write_bytes(data)
    doc = json.loads(path.read_text())
    if int(doc["cik"]) != CIKS[symbol]:
        raise ValueError(symbol)
    return doc["facts"].get("us-gaap") or doc["facts"]["ifrs-full"]


def study(cache):
    rows = [screen(s) for s in load_valuation_watchlist()]
    for row in rows:
        if row["status"] == "unavailable":
            continue
        s = row["symbol"]
        ccy = {"BABA.US": "CNY", "SBSW.US": "ZAR"}.get(s, "USD")
        try:
            facts = read_facts(Path(cache), s)
            base = annual(facts, row["fy"], ccy, BASE[s][1])
            end = annual(facts, 2025, ccy)
        except (
            subprocess.SubprocessError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            row["gap"] = f"SEC 数据不可用 ({type(exc).__name__})"
            continue
        if s == "CEG.US":
            base = {
                "end": "2021-12-31",
                "filed": row["filed"],
                "accession": BASE[s][1],
                "revenue": 19649,
                "cfo": -1338,
                "operating_income": -346,
                "tags": ["10-K 合并经营报表、现金流量表人工核录"],
            }
        if s == "SBSW.US":
            end = {
                "end": "2025-12-31",
                "filed": "2026-04-24",
                "accession": "0001628280-26-026991",
                "revenue": 129677,
                "cfo": 21407,
                "operating_income": None,
                "tags": ["20-F Four-year financial performance 人工核录"],
            }
        row.update(currency=ccy, base=base, outcome=end)
        if not base or not end or base["revenue"] <= 0 or end["revenue"] < 0:
            row["gap"] = "缺同口径年度配对"
            continue
        row["outcome_url"] = url(
            s,
            end["accession"],
            FY25.get(end["accession"], end["accession"] + "-index.html"),
        )
        row["growth_pct"] = 100 * (end["revenue"] / base["revenue"] - 1)
        row["cagr_pct"] = 100 * (
            (end["revenue"] / base["revenue"]) ** (1 / (2025 - row["fy"])) - 1
        )
        row["cfo_change"] = end["cfo"] - base["cfo"]
    summary = {}
    for status in ("selected", "excluded", "unavailable"):
        bucket = [r for r in rows if r["status"] == status]
        pairs = [r for r in bucket if "growth_pct" in r]
        summary[status] = {
            "count": len(bucket),
            "paired": len(pairs),
            "both_up": sum(r["growth_pct"] > 0 and r["cfo_change"] > 0 for r in pairs),
            "median_cagr_pct": median(r["cagr_pct"] for r in pairs) if pairs else None,
        }
    return {"cutoff": CUTOFF, "summary": summary, "rows": rows}


def render(report):
    labels = {"selected": "入选", "excluded": "未入选", "unavailable": "不可评价"}
    rows = report["rows"]
    lines = [
        "# AI 算力供应商回看｜2022-11-29 至各公司 FY2025",
        "",
        "以 [ChatGPT 公开发布](https://openai.com/index/chatgpt/)前一天为观察截止。当时 AI 和云产业已存在。今天的观察表和题目都有事后选择偏差，无法据此推算当年全市场发现率、因果效应或投资收益。",
        "",
        "按截止日前已披露的年度报告人工编码。需同时有对外出售的 AI 计算、互连、服务器或机器学习云产品，及该产品所属业务的客户或收入证据。无需单列 AI 收入。仅自用、通用电力和远端原材料不入选。",
        "",
    ]
    for status in ["selected", "excluded", "unavailable"]:
        g = report["summary"][status]
        lines.append(
            f"- {labels[status]} {g['count']} 家"
            + (
                f"，其中 {g['both_up']}/{g['paired']} 营收和经营现金流均增加。营收年复合增速中位数 {g['median_cagr_pct']:.1f}%。"
                if g["paired"]
                else "。"
            )
        )
    paired = {r["symbol"]: r for r in rows if "growth_pct" in r}
    if {"BE.US", "MRVL.US"} <= paired.keys():
        bloom = paired["BE.US"]
        marvell = paired["MRVL.US"]
        lines += [
            "",
            "## 需要追查的反例",
            "",
            f"- BE 没有直接出售算力，营收仍增长 {bloom['growth_pct']:.1f}%。应另追踪供电合同、实际投运和回款。只有机房供电的应用描述，无法归因到 AI。",
            "- MRVL 的客户和产品使它进入名单。经营现金流增长后，仍要核对营业利润、研发支出和并购摊销。",
        ]
        op = [marvell[p]["operating_income"] for p in ("base", "outcome")]
        if all(n is not None for n in op) and op[1] < op[0] < 0:
            lines[-1] += f"营业亏损从 {-op[0]:.1f} 扩大到 {-op[1]:.1f} 百万美元。"
    lines += [
        "",
        "## 逐股判据",
        "",
        "| 标的 | 结论 | 披露依据 | 产品、客户和反证 |",
        "|---|---|---|---|",
    ]
    for r in rows:
        ref = (
            "[" + r.get("filed", "上市资料") + "](" + r["source"] + ")"
            if r.get("source")
            else "缺证"
        )
        lines.append(
            f"| {r['symbol']} | {labels[r['status']]} | {ref} | {r.get('role', '')} {r['reason']} |"
        )
    lines += [
        "",
        "## 事后经营业绩",
        "",
        "金额为原币百万。按公司财年标签比较，基期为截止前已披露的最近年报。FY2025 的实际期末各不相同。CFO 为经营活动现金净流量，现金流转正直接比较金额。SBSW 未取得同口径营业利润，留空。",
        "",
        "| 标的 | 币种 | 基期末 → FY2025 期末 | 营收 | 累计变化 | 年复合 | CFO | 营业利润 |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        s = r["symbol"]
        if "growth_pct" not in r:
            lines.append(
                f"| {s} | — | {r.get('gap', r['reason'])} | — | — | — | — | — |"
            )
            continue
        a, b = r["base"], r["outcome"]
        op = (
            f"{a['operating_income']:,.1f} → {b['operating_income']:,.1f}"
            if all(x["operating_income"] is not None for x in (a, b))
            else "—"
        )
        lines.append(
            f"| {s} | {r['currency']} | {a['end']} → [{b['end']}]({r['outcome_url']}) | {a['revenue']:,.1f} → {b['revenue']:,.1f} | {r['growth_pct']:+.1f}% | {r['cagr_pct']:+.1f}% | {a['cfo']:,.1f} → {b['cfo']:,.1f} | {op} |"
        )
    lines += [
        "",
        "经营现金流受库存、回款和预收款影响，未扣资本开支。合并营收还包含其他业务，应继续追踪分部和利润率。CEG 基期采用 2021 年报原表，SBSW 终期采用 2025 年报四年财务摘要，均为人工核录。其余取 SEC Companyfacts，原始标签、申报编号及日期保留在 JSON。",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    result = study(parser.parse_args().cache)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "industry.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
    (OUT / "industry.md").write_text(render(result))
