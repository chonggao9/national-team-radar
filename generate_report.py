# -*- coding: utf-8 -*-
"""
Layer 3/4 (Report Formatter & CLI): 任意时间段“国家队资金流入流出深度报告”生成器 (generate_report.py)
重构后职责：
1. 底层跨期核算 100% 委托给唯一权威分析引擎 core.analytics.compute_period_comparison(include_extended=True)，彻底消除重复计算代码。
2. 专注于生成大白话简报 (plain_brief)、格式化 Markdown 研报文本与 Excel CSV 明细，并管理 reports/ 落盘文件。
"""

import os
import sys
from datetime import datetime

from collector import sync_realtime_to_db
from core.analytics import compute_period_comparison
from core.config import REPORTS_DIR, now_str


def build_period_report(start_date: str = "", end_date: str = "", sync_first: bool = False, save_file: bool = True) -> dict:
    """
    从本地数据库生成指定时间段 [start_date, end_date] 的国家队资金流入流出完整报告
    """
    os.makedirs(REPORTS_DIR, exist_ok=True)
    if sync_first:
        try:
            sync_realtime_to_db(preferred_source="auto")
        except Exception:
            pass

    cmp_data = compute_period_comparison(start_date=start_date, end_date=end_date, include_extended=True)
    if not cmp_data.get("ok"):
        return cmp_data

    meta = cmp_data["meta"]
    d1 = cmp_data["start_date"]
    d2 = cmp_data["end_date"]
    trading_days_cnt = cmp_data["trading_days"]
    summary = cmp_data["summary"]

    total_share_diff = summary["total_share_diff_yi"]
    total_cap_diff = summary["total_cap_diff_yi"]
    total_est_flow = summary["total_est_flow_yi"]
    total_huijin_weighted_flow = summary["total_nt_weighted_flow_yi"]
    total_period_amount = summary["total_period_amount_yi"]
    inflow_etf_cnt = summary["inflow_etf_count"]
    outflow_etf_cnt = summary["outflow_etf_count"]

    tier_agg = cmp_data["tier_agg"]
    idx_sorted = sorted(cmp_data["index_agg"], key=lambda x: x["period_est_flow_yi"], reverse=True)
    items_sorted = cmp_data["items"]

    top_inflow = [x for x in items_sorted if x["period_est_flow_yi"] > 0][:10]
    top_outflow = [x for x in reversed(items_sorted) if x["period_est_flow_yi"] < 0][:10]

    if total_est_flow >= 300.0:
        overall_verdict = f"🔥 【大规模净流入 / 逆周期护盘加仓】区间全池净申购 +{total_est_flow:.2f} 亿元（按国家队持仓占比折算纯国家队约 +{total_huijin_weighted_flow:.2f} 亿元）"
    elif total_est_flow >= 20.0:
        overall_verdict = f"📈 【温和净流入 / 结构性托底】区间全池净申购 +{total_est_flow:.2f} 亿元（折算纯国家队约 +{total_huijin_weighted_flow:.2f} 亿元）"
    elif total_est_flow <= -300.0:
        overall_verdict = f"⚠️ 【大规模净赎回 / 波段高位止盈离场】区间全池净赎回 {total_est_flow:.2f} 亿元（折算纯国家队约 {total_huijin_weighted_flow:.2f} 亿元）"
    elif total_est_flow <= -20.0:
        overall_verdict = f"📉 【小幅净流出 / 局部减仓调结构】区间全池净赎回 {total_est_flow:.2f} 亿元（折算纯国家队约 {total_huijin_weighted_flow:.2f} 亿元）"
    else:
        overall_verdict = f"💤 【存量锁仓 / 按兵不动】区间全池净申赎仅 {total_est_flow:+.2f} 亿元，国家队整体维持底仓不动"

    gen_time = now_str()
    last_db_fetch = meta.get("last_fetch_success_time", gen_time)

    # 组装 Markdown 研报级报告正文
    md = [
        "# 📊 A股“国家队”御用 ETF 资金流入流出深度监测报告",
        "",
        f"- **监测对比区间**：`{d1}` $\\rightarrow$ `{d2}`（共覆盖 `{trading_days_cnt}` 个历史记录节点）",
        f"- **报告生成时间**：`{gen_time}`",
        f"- **数据库最新采集落库时间**：`{last_db_fetch}`（数据源：`{meta.get('last_fetch_source', 'eastmoney')}` | 库版本 `#{meta.get('data_version', 1)}`）",
        "- **核算方法论**：100% 基于上交所/深交所每日法定清算的**场内流通总份额变动**（$\\Delta S = S_{T2} - S_{T1}$）乘以区间成交均价（$\\text{VWAP}$），彻底剥离因股价涨跌造成的市值虚增/虚减假象。",
        "",
        "---",
        "",
        "## 一、 区间核心结论与资金流向总览",
        "",
        f"> **{overall_verdict}**",
        "",
        f"- **43只国家队ETF 区间份额净增减**：**`{total_share_diff:+.2f} 亿份`**（其中净申购流入 `{inflow_etf_cnt}` 只，净赎回流出 `{outflow_etf_cnt}` 只）",
        f"- **43只国家队ETF 区间真实申赎净流入/流出**：**`{total_est_flow:+.2f} 亿元`**",
        f"- **按国家队基准持仓比例折算的“纯国家队归属净流向”**：**`{total_huijin_weighted_flow:+.2f} 亿元`**",
        f"- **43只国家队ETF 区间场内总规模变动（含股价涨跌效应）**：**`{total_cap_diff:+.2f} 亿元`**",
        f"- **43只国家队ETF 区间累计总成交额**：**`{total_period_amount:.2f} 亿元`**",
        "",
        "---",
        "",
        "## 二、 国家队三大梯队 ETF 区间资金流向对比",
        "",
        f"| 国家队梯队 | ETF数量 | 期初份额({d1}) | 期末份额({d2}) | 区间份额净增减 | 份额变动率 | 区间估算净申赎资金(亿元) | 折算纯国家队净流向(亿元) | 期末总规模(亿元) |",
        "| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for tg in tier_agg:
        md.append(
            f"| **{tg['tier_name']}** | {tg['count']}只 | {tg['start_shares_yi']:.2f}亿份 | {tg['end_shares_yi']:.2f}亿份 | "
            f"**{tg['share_diff_yi']:+.2f}亿份** | {tg['share_diff_pct']:+.2f}% | **{tg['period_est_flow_yi']:+.2f}亿** | "
            f"**{tg['nt_weighted_flow_yi']:+.2f}亿** | {tg['end_cap_yi']:.2f}亿 |"
        )

    md.extend([
        "",
        "---",
        "",
        "## 三、 按挂钩指数归集：国家队主攻与撤退方向拆解",
        "",
        "| 挂钩指数分类 | ETF数量 | 期初总份额(亿份) | 期末总份额(亿份) | 区间份额增减(亿份) | 份额变动率(%) | 区间真实净申赎资金(亿元) | 期初总规模(亿) | 期末总规模(亿) | 区间累计成交额(亿) |",
        "| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for ag in idx_sorted:
        md.append(
            f"| **{ag['index_group']}** | {ag['count']}只 | {ag['start_shares_yi']:.2f} | {ag['end_shares_yi']:.2f} | "
            f"**{ag['share_diff_yi']:+.2f}** | **{ag['share_diff_pct']:+.2f}%** | **{ag['period_est_flow_yi']:+.2f}亿** | "
            f"{ag['start_cap_yi']:.2f} | {ag['end_cap_yi']:.2f} | {ag['period_amount_yi']:.2f} |"
        )

    md.extend([
        "",
        "---",
        "",
        "## 四、 区间资金净流入 TOP 10 与 净流出 TOP 10 龙虎榜",
        "",
        "### 1. 🔥 区间净申购（资金流入）TOP 10",
    ])
    if top_inflow:
        md.append("| 排名 | 代码 | ETF名称 | 挂钩指数 | 区间涨跌幅 | 期初份额(亿份) | 期末份额(亿份) | 区间份额净增(亿份) | 份额增幅(%) | 区间净申购流入(亿元) | 汇金基准占比 |")
        md.append("| :---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for idx, it in enumerate(top_inflow, 1):
            md.append(
                f"| {idx} | `{it['code']}` | **{it['name']}** | {it['index_group']} | {it['price_chg_pct']:+.2f}% | "
                f"{it['start_shares_yi']:.2f} | {it['end_shares_yi']:.2f} | **{it['share_diff_yi']:+.2f}** | "
                f"{it['share_diff_pct']:+.2f}% | **{it['period_est_flow_yi']:+.2f}亿** | {it['huijin_ratio_pct']:.1f}% |"
            )
    else:
        md.append("> 该区间内无净申购流入的 ETF 标的。")

    md.extend(["", "### 2. ⚠️ 区间净赎回（资金流出/止盈）TOP 10"])
    if top_outflow:
        md.append("| 排名 | 代码 | ETF名称 | 挂钩指数 | 区间涨跌幅 | 期初份额(亿份) | 期末份额(亿份) | 区间份额净减(亿份) | 份额减幅(%) | 区间净赎回流出(亿元) | 汇金基准占比 |")
        md.append("| :---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for idx, it in enumerate(top_outflow, 1):
            md.append(
                f"| {idx} | `{it['code']}` | **{it['name']}** | {it['index_group']} | {it['price_chg_pct']:+.2f}% | "
                f"{it['start_shares_yi']:.2f} | {it['end_shares_yi']:.2f} | **{it['share_diff_yi']:+.2f}** | "
                f"{it['share_diff_pct']:+.2f}% | **{it['period_est_flow_yi']:+.2f}亿** | {it['huijin_ratio_pct']:.1f}% |"
            )
    else:
        md.append("> 该区间内无净赎回流出的 ETF 标的。")

    md.extend([
        "",
        "---",
        "",
        "## 五、 全部 43 只国家队御用 ETF 区间流入流出完整明细表",
        "",
        "| 代码 | ETF名称 | 所属梯队 | 期初价 | 期末价 | 区间涨跌 | 期初份额(亿份) | 期末份额(亿份) | 份额增减(亿份) | 份额变动率 | 区间估算净申赎(亿元) | 期末总规模(亿) |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for it in items_sorted:
        core_mark = " ★" if it["is_core_9"] == 1 else ""
        md.append(
            f"| `{it['code']}` | **{it['name']}**{core_mark} | {it['group_name']} | {it['start_price']:.3f} | {it['end_price']:.3f} | "
            f"{it['price_chg_pct']:+.2f}% | {it['start_shares_yi']:.2f} | {it['end_shares_yi']:.2f} | "
            f"**{it['share_diff_yi']:+.2f}** | {it['share_diff_pct']:+.2f}% | **{it['period_est_flow_yi']:+.2f}亿** | {it['end_cap_yi']:.2f} |"
        )

    markdown_text = "\n".join(md)

    csv_lines = [
        "代码,ETF名称,所属梯队,挂钩指数,持仓主体,期初日期,期末日期,期初收盘价,期末收盘价,区间涨跌幅(%),期初总份额(亿份),期末总份额(亿份),区间份额净增减(亿份),份额变动率(%),区间估算净申赎资金(亿元),折算纯国家队净流向(亿元),期初总规模(亿元),期末总规模(亿元),区间规模变动(亿元),区间累计成交额(亿元),2025末汇金持仓占比(%)"
    ]
    for it in items_sorted:
        csv_lines.append(
            f"{it['code']},{it['name']},{it['group_name']},{it['index_group']},{it['holder_type']},"
            f"{it['start_date']},{it['end_date']},{it['start_price']},{it['end_price']},{it['price_chg_pct']},"
            f"{it['start_shares_yi']},{it['end_shares_yi']},{it['share_diff_yi']},{it['share_diff_pct']},"
            f"{it['period_est_flow_yi']},{it['nt_weighted_flow_yi']},{it['start_cap_yi']},{it['end_cap_yi']},"
            f"{it['cap_diff_yi']},{it['period_amount_yi']},{it['huijin_ratio_pct']}"
        )
    csv_text = "\n".join(csv_lines)

    saved_md_path = ""
    saved_csv_path = ""
    if save_file:
        safe_d1 = d1.replace("-", "")
        safe_d2 = d2.replace("-", "")
        saved_md_path = os.path.join(REPORTS_DIR, f"国家队资金流向报告_{safe_d1}_至_{safe_d2}.md")
        saved_csv_path = os.path.join(REPORTS_DIR, f"国家队资金流向明细_{safe_d1}_至_{safe_d2}.csv")
        with open(saved_md_path, "w", encoding="utf-8") as f:
            f.write(markdown_text)
        with open(saved_csv_path, "w", encoding="utf-8-sig") as f:
            f.write(csv_text)

    best_idx = idx_sorted[0] if idx_sorted else None
    worst_idx = idx_sorted[-1] if idx_sorted else None
    top1_in = top_inflow[0] if top_inflow else None
    top1_out = top_outflow[0] if top_outflow else None

    plain_brief = {
        "headline": overall_verdict,
        "direction_tag": "净买入 / 托底加仓" if total_est_flow > 20 else ("净卖出 / 高位止盈赎回" if total_est_flow < -20 else "存量锁仓 / 观望不动"),
        "direction_color": "up" if total_est_flow > 20 else ("down" if total_est_flow < -20 else "calm"),
        "bullet_1_total": f"在【{d1} 至 {d2}】期间，国家队监控池 43 只 ETF 场内总份额净变动 {total_share_diff:+.2f} 亿份，对应真金白银净申赎 {total_est_flow:+.2f} 亿元（按汇金/国新持仓占比折算，纯国家队资金净流向约 {total_huijin_weighted_flow:+.2f} 亿元）。",
        "bullet_2_sector": (
            f"资金主攻板块为【{best_idx['index_group']}】（净流向 {best_idx['period_est_flow_yi']:+.2f} 亿元，份额 {best_idx['share_diff_pct']:+.2f}%）；"
            f"资金撤退/最小板块为【{worst_idx['index_group']}】（净流向 {worst_idx['period_est_flow_yi']:+.2f} 亿元，份额 {worst_idx['share_diff_pct']:+.2f}%）。"
        ) if (best_idx and worst_idx) else "",
        "bullet_3_top_buy": (
            f"单品加仓王：{top1_in['name']}({top1_in['code']})，区间被净申购 +{top1_in['share_diff_yi']:.2f} 亿份（增幅 +{top1_in['share_diff_pct']:.2f}%），吸金 +{top1_in['period_est_flow_yi']:.2f} 亿元。"
        ) if top1_in else "区间内无明显净申购单品。",
        "bullet_4_top_sell": (
            f"单品赎回王：{top1_out['name']}({top1_out['code']})，区间被净赎回 {top1_out['share_diff_yi']:.2f} 亿份（缩水 {top1_out['share_diff_pct']:.2f}%），流出 {top1_out['period_est_flow_yi']:.2f} 亿元。"
        ) if top1_out else "区间内无明显净赎回单品。",
    }

    return {
        "ok": True,
        "start_date": d1,
        "end_date": d2,
        "trading_days": trading_days_cnt,
        "generated_at": gen_time,
        "last_fetch_success_time": last_db_fetch,
        "verdict": overall_verdict,
        "plain_brief": plain_brief,
        "multi_periods": cmp_data.get("multi_periods", []),
        "daily_series": cmp_data.get("daily_series", []),
        "tier_agg": tier_agg,
        "index_agg": idx_sorted,
        "top_inflow": top_inflow,
        "top_outflow": top_outflow,
        "summary": summary,
        "saved_md_path": saved_md_path,
        "saved_csv_path": saved_csv_path,
        "markdown": markdown_text,
        "csv": csv_text,
    }


def list_saved_reports() -> list:
    os.makedirs(REPORTS_DIR, exist_ok=True)
    files = sorted(os.listdir(REPORTS_DIR), reverse=True)
    res = []
    for fname in files:
        if not (fname.endswith(".md") or fname.endswith(".csv")):
            continue
        fpath = os.path.join(REPORTS_DIR, fname)
        st = os.stat(fpath)
        res.append({
            "filename": fname,
            "path": fpath,
            "size_kb": round(st.st_size / 1024.0, 1),
            "updated_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return res


if __name__ == "__main__":
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    args = [a for a in sys.argv[1:] if a != "--sync"]
    do_sync = "--sync" in sys.argv[1:]
    s_date = args[0] if len(args) >= 1 else "20"
    e_date = args[1] if len(args) >= 2 else ""

    rep = build_period_report(start_date=s_date, end_date=e_date, sync_first=do_sync, save_file=True)
    if not rep.get("ok"):
        print("报告生成失败:", rep.get("error"))
        sys.exit(1)

    print(rep["markdown"])
    print("\n" + "=" * 90)
    print(f"✅ Markdown 报告已保存至: {rep['saved_md_path']}")
    print(f"✅ Excel CSV 明细已保存至: {rep['saved_csv_path']}")
    print("=" * 90)
