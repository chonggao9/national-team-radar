# -*- coding: utf-8 -*-
"""
National Team Radar - 读写解耦高可用 Web 后端服务 (server.py)
端口: 8788

核心架构铁律：
1. 【只读数据库查询 API (DB-First Read)】：
   - /api/heartbeat, /api/overview, /api/compare, /api/etf_history, /api/quarterly_matrix, /api/audit/status
   - 100% 仅从本地 SQLite 数据库 (radar.db) 读取，绝不请求任何外部网络接口！
   - 哪怕断网或外部接口崩溃，页面也能在 <5ms 内秒开并展示库内最新完好数据及精确落库时间戳。
2. 【采集落库触发 API (Write -> Bump Version -> Notify UI)】：
   - /api/sync, /api/audit/refetch, /api/audit/cross_check, /api/audit/manual_fix, /api/audit/rollback
   - 先获取新数据 -> 过三重校验网关 -> 写入本地 SQLite 库 -> 更新 last_fetch_success_time 与 data_version+1 -> 前端随后从库内查询最新数据刷新页面。
"""

import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from collector import (
    ensure_initial_data,
    run_dual_source_cross_check,
    sync_history_to_db,
    sync_market_turnover_history_to_db,
    sync_market_turnover_realtime_to_db,
    sync_realtime_to_db,
)
from generate_report import build_period_report, list_saved_reports
from db import (
    BASE_DIR,
    DB_PATH,
    _db_lock,
    create_daily_backup,
    get_conn,
    get_meta_dict,
    list_backups,
    rollback_from_backup,
    update_meta,
)

PORT = 8788
_last_cross_check_cache = None


# ==============================================================================
# 只读本地数据库查询逻辑 (100% 不调外部网络)
# ==============================================================================
def query_overview_from_db() -> dict:
    """从本地 SQLite 数据库查询 43 只国家队 ETF 最新落库快照、按组/按指数归集汇总与可用日期列表"""
    meta = get_meta_dict()
    conn = get_conn()

    # 获取每只 ETF 在库内的最新一条交易日记录 + 前一交易日份额与2025Q4/2026Q2基准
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

    # 获取库内所有可选历史日期 (用于前端跨期对比日期选择器)
    date_rows = conn.execute(
        "SELECT DISTINCT trade_date FROM etf_daily_history ORDER BY trade_date DESC"
    ).fetchall()
    available_dates = [r["trade_date"] for r in date_rows]

    # 获取全市场各板块当日成交额、前一交易日成交额、5日均额与20日均额 (100%只读本地库 market_turnover_daily)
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

        # 计算相比 2025年末峰值 及 2026.6末 的份额留存/增减比例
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


def query_market_turnover_from_db(days: int = 120, cmp_date1: str = "", cmp_date2: str = "") -> dict:
    """
    100% 从本地数据库查询全市场各板块(上证/深证/创业板/科创50/北证50/沪深300/全市场汇总)历史每日成交额与跨日/跨期对比
    """
    conn = get_conn()
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM market_turnover_daily ORDER BY trade_date DESC LIMIT ?",
            (days,),
        ).fetchall()
    ]
    # 同时关联每天 43 只国家队 ETF 的总成交额与估算净申赎，直观看出“国家队成交占全市场比重”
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

    # 若传入了对比日期 cmp_date1 与 cmp_date2，计算两日/两区间的各市场成交额对比
    comparison = None
    if rows:
        d2_target = cmp_date2 if cmp_date2 else rows[0]["trade_date"]
        d1_target = cmp_date1 if cmp_date1 else (rows[min(1, len(rows) - 1)]["trade_date"])
        r1 = conn.execute("SELECT * FROM market_turnover_daily WHERE trade_date<=? ORDER BY trade_date DESC LIMIT 1", (d1_target,)).fetchone()
        r2 = conn.execute("SELECT * FROM market_turnover_daily WHERE trade_date<=? ORDER BY trade_date DESC LIMIT 1", (d2_target,)).fetchone()
        if r1 and r2:
            d1_dict = dict(r1)
            d2_dict = dict(r2)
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


def query_compare_from_db(start_date: str, end_date: str) -> dict:
    """
    跨期数据对比引擎 (100%只读本地数据库)：
    对比任意两个日期 (如 2025-12-31 vs 2026-06-30 或 2026-06-30 vs 最新日) 之间：
    每只 ETF 及各指数分组的 份额增减(亿份)、份额变动百分比(%)、市值规模增减(亿元)、区间估算净申赎资金(亿元)
    """
    conn = get_conn()
    all_dates = [
        r["trade_date"]
        for r in conn.execute("SELECT DISTINCT trade_date FROM etf_daily_history ORDER BY trade_date ASC").fetchall()
    ]
    if not all_dates:
        conn.close()
        return {"ok": False, "error": "本地数据库中暂无历史数据"}

    # 自动对齐到库内最接近的有效日期 (<= target_date，若早于最早日期则取最早日期)
    def resolve_date(target: str, default_idx: int) -> str:
        if not target:
            return all_dates[default_idx]
        le_dates = [d for d in all_dates if d <= target]
        return le_dates[-1] if le_dates else all_dates[0]

    d1 = resolve_date(start_date, max(0, len(all_dates) - 21))
    d2 = resolve_date(end_date, -1)
    if d1 > d2:
        d1, d2 = d2, d1

    watch_rows = conn.execute("SELECT * FROM etf_watchlist ORDER BY group_name ASC, code ASC").fetchall()

    items = []
    index_agg = {}
    total_share_diff = 0.0
    total_cap_diff = 0.0
    total_est_flow = 0.0

    for w in watch_rows:
        code = w["code"]
        # 取 d1 或之前最近一条
        r1 = conn.execute(
            "SELECT * FROM etf_daily_history WHERE code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 1",
            (code, d1),
        ).fetchone()
        # 取 d2 或之前最近一条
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

        # 计算区间平均成交价与区间真实申赎净流入金额 (剥离价格波动后的纯份额申赎资金)
        avg_p_row = conn.execute(
            "SELECT AVG(close) AS avg_p, SUM(amount_yi) AS sum_amt FROM etf_daily_history WHERE code=? AND trade_date>? AND trade_date<=?",
            (code, r1["trade_date"], r2["trade_date"]),
        ).fetchone()
        avg_price = float(avg_p_row["avg_p"] or ((p1 + p2) / 2.0)) if avg_p_row else ((p1 + p2) / 2.0)
        period_amount_yi = round(float(avg_p_row["sum_amt"] or 0.0), 2) if avg_p_row else 0.0
        period_est_flow_yi = round(share_diff_yi * avg_price, 2)

        total_share_diff += share_diff_yi
        total_cap_diff += cap_diff_yi
        total_est_flow += period_est_flow_yi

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
        ag["period_amount_yi"] = round(ag["period_amount_yi"] + period_amount_yi, 2)

        items.append({
            "code": code,
            "name": w["name"],
            "group_name": w["group_name"],
            "index_group": idx_grp,
            "holder_type": w["holder_type"],
            "huijin_ratio_pct": w["huijin_ratio_pct"],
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
            "period_amount_yi": period_amount_yi,
        })

    for ag in index_agg.values():
        s1 = ag["start_shares_yi"]
        ag["share_diff_pct"] = round(ag["share_diff_yi"] / s1 * 100.0, 2) if s1 > 0 else 0.0

    conn.close()
    items.sort(key=lambda x: x["period_est_flow_yi"], reverse=True)

    return {
        "ok": True,
        "meta": get_meta_dict(),
        "start_date": d1,
        "end_date": d2,
        "summary": {
            "total_share_diff_yi": round(total_share_diff, 2),
            "total_cap_diff_yi": round(total_cap_diff, 2),
            "total_est_flow_yi": round(total_est_flow, 2),
        },
        "index_agg": list(index_agg.values()),
        "items": items,
    }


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
    history.reverse()  # 按时间正序供前端画 K线+份额申赎对齐图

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


def query_audit_status_from_db() -> dict:
    """从本地数据库查询数据质量审计状态、同步日志、异常拦截记录与备份快照列表"""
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
        "last_cross_check": _last_cross_check_cache,
    }


# ==============================================================================
# HTTP 请求处理器
# ==============================================================================
class RadarRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # 抑制高频 heartbeat 日志刷屏
        if "/api/heartbeat" in (args[0] if args else ""):
            return
        sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), format % args))

    def _send_json(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, filepath: str, content_type: str = "text/html; charset=utf-8"):
        if not os.path.exists(filepath):
            self.send_error(404, "File Not Found")
            return
        with open(filepath, "rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                self._send_file(os.path.join(BASE_DIR, "index.html"))
            elif path == "/api/heartbeat":
                # 100% 只读本地库 system_meta (<1ms)，供前端自动感知数据更新
                self._send_json({"ok": True, "meta": get_meta_dict()})
            elif path == "/api/overview":
                # 100% 只读本地库
                self._send_json(query_overview_from_db())
            elif path == "/api/compare":
                # 100% 只读本地库
                start_d = (qs.get("start_date") or [""])[0]
                end_d = (qs.get("end_date") or [""])[0]
                self._send_json(query_compare_from_db(start_d, end_d))
            elif path == "/api/etf_history":
                # 100% 只读本地库
                code = (qs.get("code") or ["510300"])[0]
                limit = int((qs.get("limit") or ["180"])[0])
                self._send_json(query_etf_history_from_db(code, limit))
            elif path == "/api/quarterly_matrix":
                # 100% 只读本地库
                self._send_json(query_quarterly_matrix_from_db())
            elif path == "/api/audit/status":
                # 100% 只读本地库
                self._send_json(query_audit_status_from_db())
            elif path == "/api/report":
                # 100% 从本地数据库生成指定时间段国家队流入流出报告（并自动落盘至 reports/ 目录）
                start_d = (qs.get("start_date") or [""])[0]
                end_d = (qs.get("end_date") or [""])[0]
                sync_first = ((qs.get("sync_first") or ["0"])[0]) == "1"
                self._send_json(build_period_report(start_date=start_d, end_date=end_d, sync_first=sync_first, save_file=True))
            elif path == "/api/reports_list":
                self._send_json({"ok": True, "reports": list_saved_reports()})
            elif path == "/api/market_turnover":
                # 100% 只读本地库：查询各市场(上证/深证/创业板/科创/北证/汇总)每日成交额历史与跨日对比
                days = int((qs.get("days") or ["120"])[0])
                d1 = (qs.get("d1") or [""])[0]
                d2 = (qs.get("d2") or [""])[0]
                self._send_json(query_market_turnover_from_db(days=days, cmp_date1=d1, cmp_date2=d2))
            else:
                self.send_error(404, "Not Found")
        except Exception as e:
            traceback.print_exc()
            self._send_json({"ok": False, "error": str(e)}, status=500)

    def do_POST(self):
        global _last_cross_check_cache
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        try:
            payload = json.loads(raw_body) if raw_body else {}
        except Exception:
            payload = {}

        try:
            if path == "/api/sync":
                # 触发外部获取 -> 校验 -> 存库 -> 更新时间戳与 data_version
                source = payload.get("preferred_source", "auto")
                res = sync_realtime_to_db(preferred_source=source)
                self._send_json(res)

            elif path == "/api/audit/refetch":
                # 精细化重新获取并存库 (单只/多只ETF、实时或历史日线、指定数据源、是否覆盖人工校准)
                codes_raw = payload.get("codes")
                codes = [c.strip() for c in codes_raw.split(",") if c.strip()] if isinstance(codes_raw, str) and codes_raw.strip() else (codes_raw if isinstance(codes_raw, list) else None)
                scope = payload.get("scope", "realtime")  # 'realtime' | 'history_30' | 'history_260'
                source = payload.get("preferred_source", "auto")
                overwrite = bool(payload.get("overwrite_manual", False))

                if scope == "realtime":
                    res = sync_realtime_to_db(preferred_source=source, codes=codes, overwrite_manual=overwrite)
                elif scope == "history_30":
                    res = sync_history_to_db(codes=codes, days=35, overwrite_manual=overwrite)
                    sync_realtime_to_db(preferred_source=source, codes=codes, overwrite_manual=overwrite)
                else:
                    res = sync_history_to_db(codes=codes, days=260, overwrite_manual=overwrite)
                    sync_market_turnover_history_to_db(days=260)
                    sync_realtime_to_db(preferred_source=source, codes=codes, overwrite_manual=overwrite)
                self._send_json(res)

            elif path == "/api/audit/cross_check":
                # 触发东方财富 vs 腾讯财经 双源实时对账并存入审计表
                res = run_dual_source_cross_check()
                _last_cross_check_cache = res
                self._send_json(res)

            elif path == "/api/audit/manual_fix":
                # 手工修正某只 ETF 某日的份额或收盘价，并打上 MANUAL_LOCKED 标签防止自动覆盖
                code = str(payload.get("code") or "").strip()
                trade_date = str(payload.get("trade_date") or "").strip()
                new_shares = float(payload.get("total_shares_yi") or 0.0)
                new_price = float(payload.get("close") or 0.0)
                note = str(payload.get("note") or "用户手工校准锁定").strip()

                if not code or not trade_date or new_shares <= 0:
                    self._send_json({"ok": False, "error": "请输入有效的 ETF 代码、日期和大于 0 的份额(亿份)"}, status=400)
                    return

                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with _db_lock:
                    conn = get_conn()
                    cur = conn.cursor()
                    row = cur.execute("SELECT * FROM etf_daily_history WHERE code=? AND trade_date=?", (code, trade_date)).fetchone()
                    prev = cur.execute("SELECT total_shares_yi FROM etf_daily_history WHERE code=? AND trade_date<? ORDER BY trade_date DESC LIMIT 1", (code, trade_date)).fetchone()
                    p = new_price if new_price > 0 else (float(row["close"]) if row else 1.0)
                    prev_sh = float(prev["total_shares_yi"]) if prev else new_shares
                    sh_chg = round(new_shares - prev_sh, 2)
                    est_flow = round(sh_chg * p, 2)
                    cap = round(new_shares * p, 2)

                    if row:
                        cur.execute("""
                            UPDATE etf_daily_history
                            SET close=?, total_shares_yi=?, total_mkt_cap_yi=?, share_change_yi=?, est_flow_yi=?,
                                data_source='manual_verified', quality_status='MANUAL_LOCKED', audit_note=?, fetched_at=?
                            WHERE code=? AND trade_date=?
                        """, (p, new_shares, cap, sh_chg, est_flow, f"[手工锁定] {note}", now_str, code, trade_date))
                    else:
                        cur.execute("""
                            INSERT INTO etf_daily_history (
                                code, trade_date, open, close, high, low, pct_chg, amount_yi, vol_ratio,
                                total_shares_yi, total_mkt_cap_yi, share_change_yi, est_flow_yi,
                                signal_score, signal_label, data_source, quality_status, audit_note, fetched_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, 1, ?, ?, ?, ?, 50, '🔒人工校准锁定', 'manual_verified', 'MANUAL_LOCKED', ?, ?)
                        """, (code, trade_date, p, p, p, p, new_shares, cap, sh_chg, est_flow, f"[手工锁定] {note}", now_str))

                    cur.execute(
                        """INSERT INTO data_audit_logs (audit_time, code, trade_date, audit_type, severity, primary_source, primary_val, detail)
                           VALUES (?, ?, ?, 'MANUAL_CALIBRATION', 'INFO', 'manual_verified', ?, ?)""",
                        (now_str, code, trade_date, f"价:{p} 份额:{new_shares}亿", f"手工校准并加锁: {note}"),
                    )
                    conn.commit()
                    conn.close()

                update_meta({"last_fetch_success_time": now_str, "last_fetch_status": "MANUAL_CALIBRATED"}, bump_version=True)
                self._send_json({"ok": True, "message": f"已手工校准 {code} ({trade_date}) 份额为 {new_shares} 亿份并加锁保护"})

            elif path == "/api/audit/backup":
                fname = create_daily_backup(force=True)
                self._send_json({"ok": True, "filename": fname})

            elif path == "/api/audit/rollback":
                fname = str(payload.get("filename") or "")
                ok = rollback_from_backup(fname)
                self._send_json({"ok": ok, "message": f"已回滚至 {fname}" if ok else "备份文件不存在"})

            else:
                self.send_error(404, "Not Found")
        except Exception as e:
            traceback.print_exc()
            self._send_json({"ok": False, "error": str(e)}, status=500)


# ==============================================================================
# 后台定时自动采集入库守护线程 (盘中每3分钟自动采集存库 -> 递增版本号通知前端)
# ==============================================================================
def background_sync_daemon():
    """后台守护线程：交易时段自动定期从外部获取最新数据存入本地数据库"""
    while True:
        time.sleep(180)
        try:
            now = datetime.now()
            # 工作日 09:15 ~ 15:35 自动定时采集入库
            if now.weekday() < 5 and (9 <= now.hour <= 15):
                sync_realtime_to_db(preferred_source="auto")
        except Exception:
            pass


def run_server():
    ensure_initial_data()
    t = threading.Thread(target=background_sync_daemon, daemon=True)
    t.start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), RadarRequestHandler)
    print("=" * 80)
    print(f"🚀 [National Team Radar] A股国家队资金全景监控与历史对比系统已启动!")
    print(f"👉 本地访问地址: http://localhost:{PORT}")
    print(f"📂 本地数据库路径: {DB_PATH} (WAL高可用模式 | 页面100%只读本地库)")
    print("=" * 80)
    server.serve_forever()


if __name__ == "__main__":
    run_server()
