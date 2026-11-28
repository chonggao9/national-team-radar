# -*- coding: utf-8 -*-
"""
Layer 3 (Canonical Read-Only Analytics & Comparison Engine):
唯一权威的本地数据库只读查询、跨期对比 (Diff Engine)、全市场成交额分析与多维聚合深模块 (core/analytics.py)

架构铁律：
1. 100% 仅从本地 SQLite 数据库读取，绝不发起任何外部 HTTP 请求。
2. 统一承载 /api/compare 与 /api/report 的底层跨期核算逻辑 (compute_period_comparison)，彻底消除平行重复代码。
"""

import json
import os

from core.config import DB_PATH
from db import get_conn, get_meta_dict, get_meta_value, list_backups


def query_overview_from_db() -> dict:
    """从本地 SQLite 数据库查询 43 只国家队 ETF 最新落库快照、按组/按指数归集汇总与顶部全市场成交额横条"""
    meta = get_meta_dict()
    conn = get_conn()

    sql = """
        SELECT
            w.code, w.name, w.group_name, w.index_group, w.holder_type,
            w.huijin_ratio_pct, w.shares_2025q4, w.huijin_2025q4,
            w.shares_2026q2, w.shares_2026q3, w.is_core_9, w.note,
            d.trade_date, d.open, d.close, d.high, d.low, d.pct_chg,
            d.amount_yi, d.vol_ratio, d.total_shares_yi, d.total_mkt_cap_yi,
            d.share_change_yi, d.est_flow_yi, d.main_inflow_yi, d.super_inflow_yi,
            d.signal_score, d.signal_label, d.data_source, d.quality_status,
            d.audit_note, d.fetched_at
        FROM etf_watchlist w
        LEFT JOIN etf_daily_history d
            ON d.code = w.code
            AND d.trade_date = (
                SELECT MAX(trade_date) FROM etf_daily_history WHERE code = w.code
            )
        ORDER BY w.group_name ASC, d.total_mkt_cap_yi DESC
    """
    rows = conn.execute(sql).fetchall()

    date_rows = conn.execute(
        "SELECT DISTINCT trade_date FROM etf_daily_history ORDER BY trade_date DESC"
    ).fetchall()
    available_dates = [r["trade_date"] for r in date_rows]

    mkt_rows = conn.execute(
        "SELECT * FROM market_turnover_daily ORDER BY trade_date DESC LIMIT 20"
    ).fetchall()
    conn.close()

    market_bar = None
    if mkt_rows:
        cur_m = dict(mkt_rows[0])
        prev_m = dict(mkt_rows[1]) if len(mkt_rows) > 1 else cur_m
        avg5_tot = round(sum(float(r["total_amount_yi"] or 0) for r in mkt_rows[:5]) / min(5, len(mkt_rows)), 2)
        avg20_tot = round(sum(float(r["total_amount_yi"] or 0) for r in mkt_rows[:20]) / min(20, len(mkt_rows)), 2)

        def _diff(k):
            v_now = float(cur_m.get(k) or 0.0)
            v_prev = float(prev_m.get(k) or 0.0)
            d_val = round(v_now - v_prev, 2)
            d_pct = round(d_val / v_prev * 100.0, 2) if v_prev > 0 else 0.0
            return d_val, d_pct

        tot_d, tot_p = _diff("total_amount_yi")
        sh_d, sh_p = _diff("sh_amount_yi")
        sz_d, sz_p = _diff("sz_amount_yi")
        cyb_d, cyb_p = _diff("cyb_amount_yi")
        kc_d, kc_p = _diff("kc_amount_yi")
        bj_d, bj_p = _diff("bj_amount_yi")
        hs300_d, hs300_p = _diff("hs300_amount_yi")

        market_bar = {
            **cur_m,
            "prev_trade_date": prev_m.get("trade_date", ""),
            "total_diff_yi": tot_d, "total_diff_pct": tot_p,
            "sh_diff_yi": sh_d, "sh_diff_pct": sh_p,
            "sz_diff_yi": sz_d, "sz_diff_pct": sz_p,
            "cyb_diff_yi": cyb_d, "cyb_diff_pct": cyb_p,
            "kc_diff_yi": kc_d, "kc_diff_pct": kc_p,
            "bj_diff_yi": bj_d, "bj_diff_pct": bj_p,
            "hs300_diff_yi": hs300_d, "hs300_diff_pct": hs300_p,
            "avg5_total_yi": avg5_tot,
            "avg20_total_yi": avg20_tot,
        }

    etfs = []
    group_summary = {}
    index_summary = {}
    alerts = []

    total_mkt_cap = 0.0
    total_amount = 0.0
    total_est_flow = 0.0
    total_main_inflow = 0.0

    for r in rows:
        item = dict(r)
        cap = float(item.get("total_mkt_cap_yi") or 0.0)
        amt = float(item.get("amount_yi") or 0.0)
        est_f = float(item.get("est_flow_yi") or 0.0)
        main_f = float(item.get("main_inflow_yi") or 0.0)
        sh_now = float(item.get("total_shares_yi") or 0.0)
        sh_25q4 = float(item.get("shares_2025q4") or 0.0)
        sh_26q2 = float(item.get("shares_2026q2") or 0.0)

        item["vs_2025q4_diff_yi"] = round(sh_now - sh_25q4, 2) if sh_25q4 > 0 else 0.0
        item["vs_2025q4_pct"] = round((sh_now - sh_25q4) / sh_25q4 * 100.0, 2) if sh_25q4 > 0 else 0.0
        item["vs_2026q2_diff_yi"] = round(sh_now - sh_26q2, 2) if sh_26q2 > 0 else 0.0
        item["vs_2026q2_pct"] = round((sh_now - sh_26q2) / sh_26q2 * 100.0, 2) if sh_26q2 > 0 else 0.0

        total_mkt_cap += cap
        total_amount += amt
        total_est_flow += est_f
        total_main_inflow += main_f

        grp = item["group_name"]
        g_st = group_summary.setdefault(grp, {
            "group_name": grp,
            "count": 0,
            "total_mkt_cap_yi": 0.0,
            "amount_yi": 0.0,
            "est_flow_yi": 0.0,
            "main_inflow_yi": 0.0,
        })
        g_st["count"] += 1
        g_st["total_mkt_cap_yi"] = round(g_st["total_mkt_cap_yi"] + cap, 2)
        g_st["amount_yi"] = round(g_st["amount_yi"] + amt, 2)
        g_st["est_flow_yi"] = round(g_st["est_flow_yi"] + est_f, 2)
        g_st["main_inflow_yi"] = round(g_st["main_inflow_yi"] + main_f, 2)

        idx_grp = item["index_group"]
        i_st = index_summary.setdefault(idx_grp, {
            "index_group": idx_grp,
            "count": 0,
            "total_mkt_cap_yi": 0.0,
            "amount_yi": 0.0,
            "est_flow_yi": 0.0,
            "main_inflow_yi": 0.0,
            "shares_now_yi": 0.0,
            "shares_2025q4_yi": 0.0,
            "shares_2026q2_yi": 0.0,
        })
        i_st["count"] += 1
        i_st["total_mkt_cap_yi"] = round(i_st["total_mkt_cap_yi"] + cap, 2)
        i_st["amount_yi"] = round(i_st["amount_yi"] + amt, 2)
        i_st["est_flow_yi"] = round(i_st["est_flow_yi"] + est_f, 2)
        i_st["main_inflow_yi"] = round(i_st["main_inflow_yi"] + main_f, 2)
        i_st["shares_now_yi"] = round(i_st["shares_now_yi"] + sh_now, 2)
        i_st["shares_2025q4_yi"] = round(i_st["shares_2025q4_yi"] + sh_25q4, 2)
        i_st["shares_2026q2_yi"] = round(i_st["shares_2026q2_yi"] + sh_26q2, 2)

        score = float(item.get("signal_score") or 50.0)
        if score >= 68.0 or score <= 32.0 or abs(est_f) >= 3.0 or abs(main_f) >= 3.0:
            alerts.append({
                "code": item["code"],
                "name": item["name"],
                "signal_score": score,
                "signal_label": item["signal_label"],
                "est_flow_yi": est_f,
                "main_inflow_yi": main_f,
                "vol_ratio": item.get("vol_ratio", 1.0),
                "pct_chg": item.get("pct_chg", 0.0),
            })

        etfs.append(item)

    alerts.sort(key=lambda x: abs(x["signal_score"] - 50.0), reverse=True)

    return {
        "ok": True,
        "meta": meta,
        "kpi": {
            "etf_count": len(etfs),
            "total_mkt_cap_yi": round(total_mkt_cap, 2),
            "total_amount_yi": round(total_amount, 2),
            "total_est_flow_yi": round(total_est_flow, 2),
            "total_main_inflow_yi": round(total_main_inflow, 2),
        },
        "group_summary": list(group_summary.values()),
        "index_summary": list(index_summary.values()),
        "alerts": alerts[:12],
        "etfs": etfs,
        "available_dates": available_dates,
        "market_bar": market_bar,
    }


def compute_period_comparison(start_date: str = "", end_date: str = "", include_extended: bool = False) -> dict:
    """
    【唯一权威的跨期对比分析引擎 (Canonical Diff Engine)】
    同时服务于 query_compare_from_db (/api/compare) 与 build_period_report (/api/report)。
    100% 从本地 SQLite 数据库计算任意 [start_date, end_date] 的份额增减、估算净申赎资金、梯队/指数归集；
    当 include_extended=True 时，一并返回逐日累计曲线 daily_series 与 5大标准时间窗口速览 multi_periods。
    """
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
        if target.isdigit():
            offset = int(target)
            return all_dates[max(0, len(all_dates) - 1 - offset)]
        le_dates = [d for d in all_dates if d <= target]
        return le_dates[-1] if le_dates else all_dates[0]

    d1 = resolve_date(start_date, max(0, len(all_dates) - 21))
    d2 = resolve_date(end_date, -1)
    if d1 > d2:
        d1, d2 = d2, d1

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

    for ag in index_agg.values():
        s1 = ag["start_shares_yi"]
        ag["share_diff_pct"] = round(ag["share_diff_yi"] / s1 * 100.0, 2) if s1 > 0 else 0.0
    for tg in tier_agg.values():
        s1 = tg["start_shares_yi"]
        tg["share_diff_pct"] = round(tg["share_diff_yi"] / s1 * 100.0, 2) if s1 > 0 else 0.0

    items.sort(key=lambda x: x["period_est_flow_yi"], reverse=True)

    result = {
        "ok": True,
        "meta": get_meta_dict(),
        "start_date": d1,
        "end_date": d2,
        "trading_days": trading_days_cnt,
        "summary": {
            "total_share_diff_yi": round(total_share_diff, 2),
            "total_cap_diff_yi": round(total_cap_diff, 2),
            "total_est_flow_yi": round(total_est_flow, 2),
            "total_nt_weighted_flow_yi": round(total_huijin_weighted_flow, 2),
            "total_period_amount_yi": round(total_period_amount, 2),
            "inflow_etf_count": inflow_etf_cnt,
            "outflow_etf_count": outflow_etf_cnt,
        },
        "tier_agg": list(tier_agg.values()),
        "index_agg": list(index_agg.values()),
        "items": items,
    }

    if include_extended:
        daily_rows = conn.execute(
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

        def quick_window_flow(s_d: str, e_d: str) -> dict:
            row_s = conn.execute(
                """SELECT
                     w.code, w.huijin_ratio_pct,
                     (SELECT total_shares_yi FROM etf_daily_history WHERE code=w.code AND trade_date<=? ORDER BY trade_date DESC LIMIT 1) AS sh1,
                     (SELECT total_shares_yi FROM etf_daily_history WHERE code=w.code AND trade_date<=? ORDER BY trade_date DESC LIMIT 1) AS sh2,
                     (SELECT AVG(close) FROM etf_daily_history WHERE code=w.code AND trade_date>? AND trade_date<=?) AS avg_p,
                     (SELECT close FROM etf_daily_history WHERE code=w.code AND trade_date<=? ORDER BY trade_date DESC LIMIT 1) AS p2
                   FROM etf_watchlist w""",
                (s_d, e_d, s_d, e_d, e_d),
            ).fetchall()
            tot_f, nt_f, sh_diff = 0.0, 0.0, 0.0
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

        result["multi_periods"] = [
            {"key": "1d", "title": "最新单日动向", "sub": f"{d_prev1} ➔ {latest_d}", **quick_window_flow(d_prev1, latest_d)},
            {"key": "5d", "title": "近 1 周 (5交易日)", "sub": f"{d_prev5} ➔ {latest_d}", **quick_window_flow(d_prev5, latest_d)},
            {"key": "20d", "title": "近 1 月 (20交易日)", "sub": f"{d_prev20} ➔ {latest_d}", **quick_window_flow(d_prev20, latest_d)},
            {"key": "h1", "title": "2026上半年 (6月高点离场)", "sub": "2025-12-31 ➔ 2026-06-30", **quick_window_flow("2025-12-31", "2026-06-30")},
            {"key": "h2", "title": "2026下半年 (逆周期回补)", "sub": f"2026-06-30 ➔ {latest_d}", **quick_window_flow("2026-06-30", latest_d)},
        ]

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
        result["daily_series"] = daily_series

    conn.close()
    return result


def query_compare_from_db(start_date: str, end_date: str) -> dict:
    """跨期数据对比接口查询 (直接委托给唯一权威引擎 compute_period_comparison)"""
    return compute_period_comparison(start_date=start_date, end_date=end_date, include_extended=False)


def query_etf_history_from_db(code: str, limit: int = 180) -> dict:
    """从本地数据库查询单只 ETF 的历史日线、场内总份额、申赎净流入及每条记录的数据源与获取时间戳"""
    conn = get_conn()
    w_row = conn.execute("SELECT * FROM etf_watchlist WHERE code=?", (code,)).fetchone()
    if not w_row:
        conn.close()
        return {"ok": False, "error": f"未找到 ETF 代码 {code}"}

    rows = conn.execute(
        """SELECT * FROM etf_daily_history
           WHERE code=?
           ORDER BY trade_date DESC
           LIMIT ?""",
        (code, limit),
    ).fetchall()
    conn.close()

    history = [dict(r) for r in rows]
    history.reverse()

    return {
        "ok": True,
        "meta": get_meta_dict(),
        "info": dict(w_row),
        "history": history,
    }


def query_quarterly_matrix_from_db() -> dict:
    """从本地数据库查询各梯队国家队 2025Q4~2026Q3 季度持仓与资金流向对比矩阵"""
    conn = get_conn()
    rows = conn.execute("SELECT * FROM institution_quarterly_holdings ORDER BY id ASC").fetchall()
    conn.close()
    return {
        "ok": True,
        "meta": get_meta_dict(),
        "rows": [dict(r) for r in rows],
    }


def query_market_turnover_from_db(days: int = 120, cmp_date1: str = "", cmp_date2: str = "") -> dict:
    """100% 从本地数据库查询全市场各板块历史每日成交额与跨日/跨期对比"""
    conn = get_conn()
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM market_turnover_daily ORDER BY trade_date DESC LIMIT ?",
            (days,),
        ).fetchall()
    ]
    etf_daily_map = {
        r["trade_date"]: dict(r)
        for r in conn.execute(
            """SELECT trade_date, SUM(amount_yi) AS nt_etf_amount_yi, SUM(est_flow_yi) AS nt_est_flow_yi
               FROM etf_daily_history GROUP BY trade_date"""
        ).fetchall()
    }
    for r in rows:
        ed = etf_daily_map.get(r["trade_date"], {})
        nt_amt = round(float(ed.get("nt_etf_amount_yi") or 0.0), 2)
        tot_amt = float(r.get("total_amount_yi") or 0.0)
        r["nt_etf_amount_yi"] = nt_amt
        r["nt_etf_ratio_pct"] = round(nt_amt / tot_amt * 100.0, 2) if tot_amt > 0 else 0.0
        r["nt_est_flow_yi"] = round(float(ed.get("nt_est_flow_yi") or 0.0), 2)

    comparison = None
    if rows:
        d2_target = cmp_date2 if cmp_date2 else rows[0]["trade_date"]
        d1_target = cmp_date1 if cmp_date1 else (rows[min(1, len(rows) - 1)]["trade_date"])
        r1 = conn.execute("SELECT * FROM market_turnover_daily WHERE trade_date<=? ORDER BY trade_date DESC LIMIT 1", (d1_target,)).fetchone()
        r2 = conn.execute("SELECT * FROM market_turnover_daily WHERE trade_date<=? ORDER BY trade_date DESC LIMIT 1", (d2_target,)).fetchone()
        if r1 and r2:
            d1_dict, d2_dict = dict(r1), dict(r2)
            fields = ["total_amount_yi", "sh_amount_yi", "sz_amount_yi", "cyb_amount_yi", "kc_amount_yi", "bj_amount_yi", "hs300_amount_yi"]
            diff_map = {}
            for f in fields:
                v1 = float(d1_dict.get(f) or 0.0)
                v2 = float(d2_dict.get(f) or 0.0)
                diff_map[f + "_d1"] = v1
                diff_map[f + "_d2"] = v2
                diff_map[f + "_diff"] = round(v2 - v1, 2)
                diff_map[f + "_pct"] = round((v2 - v1) / v1 * 100.0, 2) if v1 > 0 else 0.0
            comparison = {
                "date1": d1_dict["trade_date"],
                "date2": d2_dict["trade_date"],
                **diff_map,
            }
    conn.close()

    return {
        "ok": True,
        "meta": get_meta_dict(),
        "comparison": comparison,
        "history": rows,
    }


def query_audit_status_from_db() -> dict:
    """从本地数据库查询数据质量审计状态、同步日志、异常拦截记录、持久化双源对账快照与备份列表"""
    conn = get_conn()
    sync_logs = [
        dict(r)
        for r in conn.execute("SELECT * FROM sync_logs ORDER BY id DESC LIMIT 25").fetchall()
    ]
    audit_logs = [
        dict(r)
        for r in conn.execute("SELECT * FROM data_audit_logs ORDER BY id DESC LIMIT 50").fetchall()
    ]
    stats_row = conn.execute(
        """SELECT
            COUNT(*) AS total_rows,
            COUNT(DISTINCT code) AS etf_cnt,
            MIN(trade_date) AS min_date,
            MAX(trade_date) AS max_date,
            SUM(CASE WHEN quality_status='VALID' THEN 1 ELSE 0 END) AS valid_rows,
            SUM(CASE WHEN quality_status='MANUAL_LOCKED' THEN 1 ELSE 0 END) AS locked_rows,
            SUM(CASE WHEN quality_status LIKE 'WARN%' THEN 1 ELSE 0 END) AS warn_rows
           FROM etf_daily_history"""
    ).fetchone()
    conn.close()

    db_size_kb = round(os.path.getsize(DB_PATH) / 1024.0, 1) if os.path.exists(DB_PATH) else 0.0
    raw_cc = get_meta_value("last_cross_check_json", "")
    last_cc = None
    if raw_cc:
        try:
            last_cc = json.loads(raw_cc)
        except Exception:
            last_cc = None

    return {
        "ok": True,
        "meta": get_meta_dict(),
        "db_stats": {
            "db_size_kb": db_size_kb,
            **(dict(stats_row) if stats_row else {}),
        },
        "sync_logs": sync_logs,
        "audit_logs": audit_logs,
        "backups": list_backups(),
        "last_cross_check": last_cc,
    }
