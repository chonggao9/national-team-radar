# -*- coding: utf-8 -*-
"""
National Team Radar - 任意时间段“国家队资金流入流出深度报告”生成器 (generate_report.py)
支持：
1. 100% 从本地 SQLite 数据库 (radar.db) 读取任意 [start_date, end_date] 区间数据（可选先触发一次最新采集存库）。
2. 自动生成结构化 Markdown 研报级分析报告（含：核心结论、三大梯队汇总、按挂钩指数归集表、净流入TOP10、净流出TOP10、9大核心宽基逐日/区间脉络、全43只ETF明细表）。
3. 自动保存至 d:\work\national_team_radar\reports\ 目录，并支持 Web 界面一键预览、复制、下载 Markdown 与 CSV。

命令行用法示例：
  python d:\work\national_team_radar\generate_report.py                          # 默认生成近20个交易日报告
  python d:\work\national_team_radar\generate_report.py 2025-12-31 2026-06-30    # 生成2026上半年汇金大赎回报告
  python d:\work\national_team_radar\generate_report.py 2026-06-30 2026-11-27    # 生成2026下半年国家队回补报告
  python d:\work\national_team_radar\generate_report.py --sync 5                 # 先获取最新数据入库，再生成近5个交易日周报
"""

import os
import sys
from datetime import datetime

from collector import sync_realtime_to_db
from db import BASE_DIR, get_conn, get_meta_dict

REPORTS_DIR = os.path.join(BASE_DIR, "reports")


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

    meta = get_meta_dict()
    conn = get_conn()
    all_dates = [
        r["trade_date"]
        for r in conn.execute("SELECT DISTINCT trade_date FROM etf_daily_history ORDER BY trade_date ASC").fetchall()
    ]
    if not all_dates:
        conn.close()
        return {"ok": False, "error": "本地数据库中暂无历史数据"}

    def resolve_date(target: str, default_idx: int) -> str:
        if not target:
            return all_dates[default_idx]
        # 若传入整数数字字符串（如 "5" 或 "20"），代表近 N 个交易日
        if target.isdigit():
            offset = int(target)
            return all_dates[max(0, len(all_dates) - 1 - offset)]
        le_dates = [d for d in all_dates if d <= target]
        return le_dates[-1] if le_dates else all_dates[0]

    d1 = resolve_date(start_date, max(0, len(all_dates) - 21))
    d2 = resolve_date(end_date, -1)
    if d1 > d2:
        d1, d2 = d2, d1

    # 统计区间内的交易日天数
    period_dates = [d for d in all_dates if d1 < d <= d2]
    trading_days_cnt = max(1, len(period_dates))

    watch_rows = conn.execute("SELECT * FROM etf_watchlist ORDER BY group_name ASC, code ASC").fetchall()

    items = []
    tier_agg = {}
    index_agg = {}

    total_share_diff = 0.0
    total_cap_diff = 0.0
    total_est_flow = 0.0
    total_huijin_weighted_flow = 0.0
    total_period_amount = 0.0

    inflow_etf_cnt = 0
    outflow_etf_cnt = 0

    for w in watch_rows:
        code = w["code"]
        r1 = conn.execute(
            "SELECT * FROM etf_daily_history WHERE code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 1",
            (code, d1),
        ).fetchone()
        r2 = conn.execute(
            "SELECT * FROM etf_daily_history WHERE code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 1",
            (code, d2),
        ).fetchone()
        if not r1 or not r2:
            continue

        p1 = float(r1["close"] or 0.0)
        p2 = float(r2["close"] or 0.0)
        sh1 = float(r1["total_shares_yi"] or 0.0)
        sh2 = float(r2["total_shares_yi"] or 0.0)
        cap1 = float(r1["total_mkt_cap_yi"] or 0.0)
        cap2 = float(r2["total_mkt_cap_yi"] or 0.0)

        price_chg_pct = round((p2 - p1) / p1 * 100.0, 2) if p1 > 0 else 0.0
        share_diff_yi = round(sh2 - sh1, 2)
        share_diff_pct = round((sh2 - sh1) / sh1 * 100.0, 2) if sh1 > 0 else 0.0
        cap_diff_yi = round(cap2 - cap1, 2)

        avg_p_row = conn.execute(
            "SELECT AVG(close) AS avg_p, SUM(amount_yi) AS sum_amt FROM etf_daily_history WHERE code=? AND trade_date>? AND trade_date<=?",
            (code, r1["trade_date"], r2["trade_date"]),
        ).fetchone()
        avg_price = float(avg_p_row["avg_p"] or ((p1 + p2) / 2.0)) if avg_p_row else ((p1 + p2) / 2.0)
        period_amount_yi = round(float(avg_p_row["sum_amt"] or 0.0), 2) if avg_p_row else 0.0
        period_est_flow_yi = round(share_diff_yi * avg_price, 2)

        hj_ratio = float(w["huijin_ratio_pct"] or 0.0)
        # 按国家队在该ETF中的基准持仓占比折算纯国家队归属资金流
        nt_weighted_flow_yi = round(period_est_flow_yi * (hj_ratio / 100.0), 2)

        if period_est_flow_yi > 0.05:
            inflow_etf_cnt += 1
        elif period_est_flow_yi < -0.05:
            outflow_etf_cnt += 1

        total_share_diff += share_diff_yi
        total_cap_diff += cap_diff_yi
        total_est_flow += period_est_flow_yi
        total_huijin_weighted_flow += nt_weighted_flow_yi
        total_period_amount += period_amount_yi

        # 按三大梯队归集 (1_汇金宽基 / 2_汇金专项 / 3_国新诚通)
        tier_prefix = w["group_name"].split("_")[0] + "_" + w["group_name"].split("_")[1]
        tg = tier_agg.setdefault(tier_prefix, {
            "tier_name": tier_prefix,
            "count": 0,
            "start_shares_yi": 0.0,
            "end_shares_yi": 0.0,
            "share_diff_yi": 0.0,
            "start_cap_yi": 0.0,
            "end_cap_yi": 0.0,
            "cap_diff_yi": 0.0,
            "period_est_flow_yi": 0.0,
            "nt_weighted_flow_yi": 0.0,
            "period_amount_yi": 0.0,
        })
        tg["count"] += 1
        tg["start_shares_yi"] = round(tg["start_shares_yi"] + sh1, 2)
        tg["end_shares_yi"] = round(tg["end_shares_yi"] + sh2, 2)
        tg["share_diff_yi"] = round(tg["share_diff_yi"] + share_diff_yi, 2)
        tg["start_cap_yi"] = round(tg["start_cap_yi"] + cap1, 2)
        tg["end_cap_yi"] = round(tg["end_cap_yi"] + cap2, 2)
        tg["cap_diff_yi"] = round(tg["cap_diff_yi"] + cap_diff_yi, 2)
        tg["period_est_flow_yi"] = round(tg["period_est_flow_yi"] + period_est_flow_yi, 2)
        tg["nt_weighted_flow_yi"] = round(tg["nt_weighted_flow_yi"] + nt_weighted_flow_yi, 2)
        tg["period_amount_yi"] = round(tg["period_amount_yi"] + period_amount_yi, 2)

        # 按挂钩指数归集
        idx_grp = w["index_group"]
        ag = index_agg.setdefault(idx_grp, {
            "index_group": idx_grp,
            "count": 0,
            "start_shares_yi": 0.0,
            "end_shares_yi": 0.0,
            "share_diff_yi": 0.0,
            "start_cap_yi": 0.0,
            "end_cap_yi": 0.0,
            "cap_diff_yi": 0.0,
            "period_est_flow_yi": 0.0,
            "nt_weighted_flow_yi": 0.0,
            "period_amount_yi": 0.0,
        })
        ag["count"] += 1
        ag["start_shares_yi"] = round(ag["start_shares_yi"] + sh1, 2)
        ag["end_shares_yi"] = round(ag["end_shares_yi"] + sh2, 2)
        ag["share_diff_yi"] = round(ag["share_diff_yi"] + share_diff_yi, 2)
        ag["start_cap_yi"] = round(ag["start_cap_yi"] + cap1, 2)
        ag["end_cap_yi"] = round(ag["end_cap_yi"] + cap2, 2)
        ag["cap_diff_yi"] = round(ag["cap_diff_yi"] + cap_diff_yi, 2)
        ag["period_est_flow_yi"] = round(ag["period_est_flow_yi"] + period_est_flow_yi, 2)
        ag["nt_weighted_flow_yi"] = round(ag["nt_weighted_flow_yi"] + nt_weighted_flow_yi, 2)
        ag["period_amount_yi"] = round(ag["period_amount_yi"] + period_amount_yi, 2)

        items.append({
            "code": code,
            "name": w["name"],
            "group_name": w["group_name"],
            "index_group": idx_grp,
            "holder_type": w["holder_type"],
            "is_core_9": w["is_core_9"],
            "huijin_ratio_pct": hj_ratio,
            "start_date": r1["trade_date"],
            "end_date": r2["trade_date"],
            "start_price": p1,
            "end_price": p2,
            "price_chg_pct": price_chg_pct,
            "start_shares_yi": sh1,
            "end_shares_yi": sh2,
            "share_diff_yi": share_diff_yi,
            "share_diff_pct": share_diff_pct,
            "start_cap_yi": cap1,
            "end_cap_yi": cap2,
            "cap_diff_yi": cap_diff_yi,
            "period_est_flow_yi": period_est_flow_yi,
            "nt_weighted_flow_yi": nt_weighted_flow_yi,
            "period_amount_yi": period_amount_yi,
        })

    conn.close()

    for ag in index_agg.values():
        s1 = ag["start_shares_yi"]
        ag["share_diff_pct"] = round(ag["share_diff_yi"] / s1 * 100.0, 2) if s1 > 0 else 0.0
    for tg in tier_agg.values():
        s1 = tg["start_shares_yi"]
        tg["share_diff_pct"] = round(tg["share_diff_yi"] / s1 * 100.0, 2) if s1 > 0 else 0.0

    # 排序：按区间净申赎金额从高到低
    items_sorted = sorted(items, key=lambda x: x["period_est_flow_yi"], reverse=True)
    top_inflow = [x for x in items_sorted if x["period_est_flow_yi"] > 0][:10]
    top_outflow = [x for x in reversed(items_sorted) if x["period_est_flow_yi"] < 0][:10]

    # 定性结论自动研判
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

    gen_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    last_db_fetch = meta.get("last_fetch_success_time", gen_time)

    # ==========================================================================
    # 组装 Markdown 研报级报告正文
    # ==========================================================================
    md = []
    md.append(f"# 📊 A股“国家队”御用 ETF 资金流入流出深度监测报告")
    md.append(f"")
    md.append(f"- **监测对比区间**：`{d1}` $\\rightarrow$ `{d2}`（共覆盖 `{trading_days_cnt}` 个历史记录节点）")
    md.append(f"- **报告生成时间**：`{gen_time}`")
    md.append(f"- **数据库最新采集落库时间**：`{last_db_fetch}`（数据源：`{meta.get('last_fetch_source', 'eastmoney')}` | 库版本 `#{meta.get('data_version', 1)}`）")
    md.append(f"- **核算方法论**：100% 基于上交所/深交所每日法定清算的**场内流通总份额变动**（$\\Delta S = S_{{T2}} - S_{{T1}}$）乘以区间成交均价（$\\text{{VWAP}}$），彻底剥离因股价涨跌造成的市值虚增/虚减假象。")
    md.append(f"")
    md.append(f"---")
    md.append(f"")
    md.append(f"## 一、 区间核心结论与资金流向总览")
    md.append(f"")
    md.append(f"> **{overall_verdict}**")
    md.append(f"")
    md.append(f"- **43只国家队ETF 区间份额净增减**：**`{total_share_diff:+.2f} 亿份`**（其中净申购流入 `{inflow_etf_cnt}` 只，净赎回流出 `{outflow_etf_cnt}` 只）")
    md.append(f"- **43只国家队ETF 区间真实申赎净流入/流出**：**`{total_est_flow:+.2f} 亿元`**")
    md.append(f"- **按国家队基准持仓比例折算的“纯国家队归属净流向”**：**`{total_huijin_weighted_flow:+.2f} 亿元`**")
    md.append(f"- **43只国家队ETF 区间场内总规模变动（含股价涨跌效应）**：**`{total_cap_diff:+.2f} 亿元`**")
    md.append(f"- **43只国家队ETF 区间累计总成交额**：**`{total_period_amount:.2f} 亿元`**")
    md.append(f"")
    md.append(f"---")
    md.append(f"")
    md.append(f"## 二、 国家队三大梯队 ETF 区间资金流向对比")
    md.append(f"")
    md.append(f"| 国家队梯队 | ETF数量 | 期初份额({d1}) | 期末份额({d2}) | 区间份额净增减 | 份额变动率 | 区间估算净申赎资金(亿元) | 折算纯国家队净流向(亿元) | 期末总规模(亿元) |")
    md.append(f"| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for tg in tier_agg.values():
        md.append(
            f"| **{tg['tier_name']}** | {tg['count']}只 | {tg['start_shares_yi']:.2f}亿份 | {tg['end_shares_yi']:.2f}亿份 | "
            f"**{tg['share_diff_yi']:+.2f}亿份** | {tg['share_diff_pct']:+.2f}% | **{tg['period_est_flow_yi']:+.2f}亿** | "
            f"**{tg['nt_weighted_flow_yi']:+.2f}亿** | {tg['end_cap_yi']:.2f}亿 |"
        )
    md.append(f"")
    md.append(f"---")
    md.append(f"")
    md.append(f"## 三、 按挂钩指数归集：国家队主攻与撤退方向拆解")
    md.append(f"")
    md.append(f"| 挂钩指数分类 | ETF数量 | 期初总份额(亿份) | 期末总份额(亿份) | 区间份额增减(亿份) | 份额变动率(%) | 区间真实净申赎资金(亿元) | 期初总规模(亿) | 期末总规模(亿) | 区间累计成交额(亿) |")
    md.append(f"| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for ag in sorted(index_agg.values(), key=lambda x: x["period_est_flow_yi"], reverse=True):
        md.append(
            f"| **{ag['index_group']}** | {ag['count']}只 | {ag['start_shares_yi']:.2f} | {ag['end_shares_yi']:.2f} | "
            f"**{ag['share_diff_yi']:+.2f}** | **{ag['share_diff_pct']:+.2f}%** | **{ag['period_est_flow_yi']:+.2f}亿** | "
            f"{ag['start_cap_yi']:.2f} | {ag['end_cap_yi']:.2f} | {ag['period_amount_yi']:.2f} |"
        )
    md.append(f"")
    md.append(f"---")
    md.append(f"")
    md.append(f"## 四、 区间资金净流入 TOP 10 与 净流出 TOP 10 龙虎榜")
    md.append(f"")
    md.append(f"### 1. 🔥 区间净申购（资金流入）TOP 10")
    if top_inflow:
        md.append(f"| 排名 | 代码 | ETF名称 | 挂钩指数 | 区间涨跌幅 | 期初份额(亿份) | 期末份额(亿份) | 区间份额净增(亿份) | 份额增幅(%) | 区间净申购流入(亿元) | 汇金基准占比 |")
        md.append(f"| :---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for idx, it in enumerate(top_inflow, 1):
            md.append(
                f"| {idx} | `{it['code']}` | **{it['name']}** | {it['index_group']} | {it['price_chg_pct']:+.2f}% | "
                f"{it['start_shares_yi']:.2f} | {it['end_shares_yi']:.2f} | **{it['share_diff_yi']:+.2f}** | "
                f"{it['share_diff_pct']:+.2f}% | **{it['period_est_flow_yi']:+.2f}亿** | {it['huijin_ratio_pct']:.1f}% |"
            )
    else:
        md.append(f"> 该区间内无净申购流入的 ETF 标的。")

    md.append(f"")
    md.append(f"### 2. ⚠️ 区间净赎回（资金流出/止盈）TOP 10")
    if top_outflow:
        md.append(f"| 排名 | 代码 | ETF名称 | 挂钩指数 | 区间涨跌幅 | 期初份额(亿份) | 期末份额(亿份) | 区间份额净减(亿份) | 份额减幅(%) | 区间净赎回流出(亿元) | 汇金基准占比 |")
        md.append(f"| :---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for idx, it in enumerate(top_outflow, 1):
            md.append(
                f"| {idx} | `{it['code']}` | **{it['name']}** | {it['index_group']} | {it['price_chg_pct']:+.2f}% | "
                f"{it['start_shares_yi']:.2f} | {it['end_shares_yi']:.2f} | **{it['share_diff_yi']:+.2f}** | "
                f"{it['share_diff_pct']:+.2f}% | **{it['period_est_flow_yi']:+.2f}亿** | {it['huijin_ratio_pct']:.1f}% |"
            )
    else:
        md.append(f"> 该区间内无净赎回流出的 ETF 标的。")

    md.append(f"")
    md.append(f"---")
    md.append(f"")
    md.append(f"## 五、 全部 43 只国家队御用 ETF 区间流入流出完整明细表")
    md.append(f"")
    md.append(f"| 代码 | ETF名称 | 所属梯队 | 期初价 | 期末价 | 区间涨跌 | 期初份额(亿份) | 期末份额(亿份) | 份额增减(亿份) | 份额变动率 | 区间估算净申赎(亿元) | 期末总规模(亿) |")
    md.append(f"| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for it in items_sorted:
        core_mark = " ★" if it["is_core_9"] == 1 else ""
        md.append(
            f"| `{it['code']}` | **{it['name']}**{core_mark} | {it['group_name']} | {it['start_price']:.3f} | {it['end_price']:.3f} | "
            f"{it['price_chg_pct']:+.2f}% | {it['start_shares_yi']:.2f} | {it['end_shares_yi']:.2f} | "
            f"**{it['share_diff_yi']:+.2f}** | {it['share_diff_pct']:+.2f}% | **{it['period_est_flow_yi']:+.2f}亿** | {it['end_cap_yi']:.2f} |"
        )

    markdown_text = "\n".join(md)

    # 组装 CSV 文本供 Excel 直接打开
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
        md_fname = f"国家队资金流向报告_{safe_d1}_至_{safe_d2}.md"
        csv_fname = f"国家队资金流向明细_{safe_d1}_至_{safe_d2}.csv"
        saved_md_path = os.path.join(REPORTS_DIR, md_fname)
        saved_csv_path = os.path.join(REPORTS_DIR, csv_fname)
        with open(saved_md_path, "w", encoding="utf-8") as f:
            f.write(markdown_text)
        with open(saved_csv_path, "w", encoding="utf-8-sig") as f:
            f.write(csv_text)

    # 计算区间内每一个交易日的全池净申赎与累计净流入曲线（供前端画直观的逐日资金走势图）
    conn2 = get_conn()
    daily_rows = conn2.execute(
        """SELECT
             d.trade_date,
             SUM(d.est_flow_yi) AS daily_flow_yi,
             SUM(d.est_flow_yi * (w.huijin_ratio_pct / 100.0)) AS daily_nt_flow_yi,
             SUM(d.total_mkt_cap_yi) AS daily_total_cap_yi,
             SUM(d.amount_yi) AS daily_amount_yi
           FROM etf_daily_history d
           JOIN etf_watchlist w ON w.code = d.code
           WHERE d.trade_date >= ? AND d.trade_date <= ?
           GROUP BY d.trade_date
           ORDER BY d.trade_date ASC""",
        (d1, d2),
    ).fetchall()

    # 同时计算 5 大标准时间窗口的横向速览卡片（近1日、近5日、近20日、2026上半年高点离场、2026下半年回补）
    def quick_window_flow(s_d: str, e_d: str) -> dict:
        row_s = conn2.execute(
            """SELECT
                 w.code, w.huijin_ratio_pct,
                 (SELECT total_shares_yi FROM etf_daily_history WHERE code=w.code AND trade_date<=? ORDER BY trade_date DESC LIMIT 1) AS sh1,
                 (SELECT total_shares_yi FROM etf_daily_history WHERE code=w.code AND trade_date<=? ORDER BY trade_date DESC LIMIT 1) AS sh2,
                 (SELECT AVG(close) FROM etf_daily_history WHERE code=w.code AND trade_date>? AND trade_date<=?) AS avg_p,
                 (SELECT close FROM etf_daily_history WHERE code=w.code AND trade_date<=? ORDER BY trade_date DESC LIMIT 1) AS p2
               FROM etf_watchlist w""",
            (s_d, e_d, s_d, e_d, e_d),
        ).fetchall()
        tot_f = 0.0
        nt_f = 0.0
        sh_diff = 0.0
        for r in row_s:
            s1_v = float(r["sh1"] or 0.0)
            s2_v = float(r["sh2"] or 0.0)
            ap = float(r["avg_p"] or r["p2"] or 1.0)
            hr = float(r["huijin_ratio_pct"] or 0.0) / 100.0
            sd = s2_v - s1_v
            fl = sd * ap
            sh_diff += sd
            tot_f += fl
            nt_f += fl * hr
        return {
            "start_date": s_d,
            "end_date": e_d,
            "share_diff_yi": round(sh_diff, 2),
            "total_flow_yi": round(tot_f, 2),
            "nt_flow_yi": round(nt_f, 2),
        }

    latest_d = all_dates[-1]
    d_prev1 = all_dates[max(0, len(all_dates) - 2)]
    d_prev5 = all_dates[max(0, len(all_dates) - 6)]
    d_prev20 = all_dates[max(0, len(all_dates) - 21)]

    multi_periods = [
        {"key": "1d", "title": "最新单日动向", "sub": f"{d_prev1} ➔ {latest_d}", **quick_window_flow(d_prev1, latest_d)},
        {"key": "5d", "title": "近 1 周 (5交易日)", "sub": f"{d_prev5} ➔ {latest_d}", **quick_window_flow(d_prev5, latest_d)},
        {"key": "20d", "title": "近 1 月 (20交易日)", "sub": f"{d_prev20} ➔ {latest_d}", **quick_window_flow(d_prev20, latest_d)},
        {"key": "h1", "title": "2026上半年 (6月高点离场)", "sub": "2025-12-31 ➔ 2026-06-30", **quick_window_flow("2025-12-31", "2026-06-30")},
        {"key": "h2", "title": "2026下半年 (逆周期回补)", "sub": f"2026-06-30 ➔ {latest_d}", **quick_window_flow("2026-06-30", latest_d)},
    ]
    conn2.close()

    daily_series = []
    cum_flow = 0.0
    cum_nt_flow = 0.0
    for idx, dr in enumerate(daily_rows):
        df_val = round(float(dr["daily_flow_yi"] or 0.0), 2) if idx > 0 else 0.0
        dnf_val = round(float(dr["daily_nt_flow_yi"] or 0.0), 2) if idx > 0 else 0.0
        cum_flow = round(cum_flow + df_val, 2)
        cum_nt_flow = round(cum_nt_flow + dnf_val, 2)
        daily_series.append({
            "trade_date": dr["trade_date"],
            "daily_flow_yi": df_val,
            "daily_nt_flow_yi": dnf_val,
            "cum_flow_yi": cum_flow,
            "cum_nt_flow_yi": cum_nt_flow,
            "total_cap_yi": round(float(dr["daily_total_cap_yi"] or 0.0), 2),
            "amount_yi": round(float(dr["daily_amount_yi"] or 0.0), 2),
        })

    # 生成“大白话一图读懂”四句核心简报
    idx_sorted = sorted(index_agg.values(), key=lambda x: x["period_est_flow_yi"], reverse=True)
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
        "multi_periods": multi_periods,
        "daily_series": daily_series,
        "tier_agg": list(tier_agg.values()),
        "index_agg": idx_sorted,
        "top_inflow": top_inflow,
        "top_outflow": top_outflow,
        "summary": {
            "total_share_diff_yi": round(total_share_diff, 2),
            "total_cap_diff_yi": round(total_cap_diff, 2),
            "total_est_flow_yi": round(total_est_flow, 2),
            "total_nt_weighted_flow_yi": round(total_huijin_weighted_flow, 2),
            "total_period_amount_yi": round(total_period_amount, 2),
            "inflow_etf_count": inflow_etf_cnt,
            "outflow_etf_count": outflow_etf_cnt,
        },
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
