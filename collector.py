# -*- coding: utf-8 -*-
"""
Layer 3 (Ingestion & Audit Orchestrator): 多源数据采集、校验落库、历史回填与双源对账编排器 (collector.py)
重构后职责：
1. 外部 HTTP 抓取完全委托给 core.providers。
2. 入库前三重校验、三因子评分、同频共振与份额插值完全委托给 core.scoring。
3. 本模块仅专注于“采集 -> 校验 -> SQLite 事务落库 -> 更新时间戳与 data_version”闭环编排。
"""

import json
import time

from core.catalog import MARKET_INDEX_MAP
from core.config import (
    DUAL_SOURCE_PRICE_DIFF_PCT,
    DUAL_SOURCE_SHARE_DIFF_PCT,
    get_secid,
    get_tx_symbol,
    now_str,
    to_float,
)
from core.providers import (
    fetch_kline_eastmoney,
    fetch_market_indices_realtime,
    fetch_realtime_eastmoney,
    fetch_realtime_tencent,
)
from core.scoring import (
    compute_resonance,
    interpolate_historical_shares,
    validate_and_score_record,
)
from db import (
    _db_lock,
    create_daily_backup,
    get_conn,
    get_meta_dict,
    init_db,
    update_meta,
)


def sync_realtime_to_db(preferred_source: str = "auto", codes: list = None, overwrite_manual: bool = False) -> dict:
    """
    获取最新实时/收盘数据 -> 经三重校验网关 -> 写入 SQLite 数据库 -> 更新时间戳与版本号
    """
    t0 = time.time()
    start_ts = now_str()
    update_meta({"last_fetch_attempt_time": start_ts})

    conn = get_conn()
    watch_rows = conn.execute("SELECT * FROM etf_watchlist").fetchall()
    conn.close()
    watch_map = {r["code"]: dict(r) for r in watch_rows}

    target_codes = codes if codes else list(watch_map.keys())
    fetched_data = {}
    source_used = preferred_source
    err_msg = ""

    try:
        if preferred_source in ("auto", "eastmoney"):
            try:
                fetched_data = fetch_realtime_eastmoney(target_codes)
                source_used = "eastmoney"
            except Exception as e_em:
                err_msg = f"东财主源异常({e_em})"
                if preferred_source == "auto":
                    fetched_data = fetch_realtime_tencent(target_codes)
                    source_used = "tencent(主源故障自动切换)"
                else:
                    raise e_em
        elif preferred_source == "tencent":
            fetched_data = fetch_realtime_tencent(target_codes)
            source_used = "tencent"
    except Exception as e_all:
        duration_ms = int((time.time() - t0) * 1000)
        with _db_lock:
            c = get_conn()
            c.execute(
                """INSERT INTO sync_logs (sync_type, source_used, status, total_count, success_count, error_count, duration_ms, message, started_at, finished_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                ("REALTIME_SYNC", source_used, "ERROR", len(target_codes), 0, len(target_codes), duration_ms, f"{err_msg} | {e_all}", start_ts, now_str()),
            )
            c.commit()
            c.close()
        update_meta({"last_fetch_status": f"ERROR: {e_all}"}, bump_version=False)
        return {"ok": False, "error": str(e_all), "source_used": source_used}

    success_cnt = 0
    warn_cnt = 0
    error_cnt = 0
    latest_date = ""
    core9_buy_cnt = 0
    core9_sell_cnt = 0

    with _db_lock:
        conn = get_conn()
        cur = conn.cursor()

        for code in target_codes:
            rec = fetched_data.get(code)
            w_info = watch_map.get(code, {})
            if not rec:
                error_cnt += 1
                cur.execute(
                    """INSERT INTO data_audit_logs (audit_time, code, name, trade_date, audit_type, severity, primary_source, detail)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (start_ts, code, w_info.get("name", ""), "", "MISSING_RESPONSE", "ERROR", source_used, "接口未返回该ETF数据，已保留库内原有数据"),
                )
                continue

            trade_date = rec["trade_date"]
            if trade_date > latest_date:
                latest_date = trade_date

            existing = cur.execute(
                "SELECT * FROM etf_daily_history WHERE code=? AND trade_date=?",
                (code, trade_date),
            ).fetchone()
            if existing and existing["quality_status"] == "MANUAL_LOCKED" and not overwrite_manual:
                success_cnt += 1
                continue

            prev_row = cur.execute(
                "SELECT * FROM etf_daily_history WHERE code=? AND trade_date<? ORDER BY trade_date DESC LIMIT 1",
                (code, trade_date),
            ).fetchone()
            prev_rec = dict(prev_row) if prev_row else None

            if existing and source_used.startswith("tencent") and rec["main_inflow_yi"] == 0:
                rec["main_inflow_yi"] = existing["main_inflow_yi"]
                rec["super_inflow_yi"] = existing["super_inflow_yi"]

            accepted, q_status, audit_note, enriched = validate_and_score_record(rec, prev_rec, w_info)
            if not accepted:
                error_cnt += 1
                cur.execute(
                    """INSERT INTO data_audit_logs (audit_time, code, name, trade_date, audit_type, severity, primary_source, primary_val, detail, raw_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (start_ts, code, w_info.get("name", ""), trade_date, q_status, "ERROR", source_used, str(rec.get("close")), audit_note, rec.get("raw_payload", "")),
                )
                continue

            if q_status != "VALID":
                warn_cnt += 1
                cur.execute(
                    """INSERT INTO data_audit_logs (audit_time, code, name, trade_date, audit_type, severity, primary_source, primary_val, detail, raw_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (start_ts, code, w_info.get("name", ""), trade_date, q_status, "WARN", source_used, f"价:{enriched['close']} 份额:{enriched['total_shares_yi']}亿", audit_note, enriched.get("raw_payload", "")),
                )

            cur.execute("""
                INSERT INTO etf_daily_history (
                    code, trade_date, open, close, high, low, pct_chg,
                    amount_yi, vol_ratio, total_shares_yi, total_mkt_cap_yi,
                    share_change_yi, est_flow_yi, main_inflow_yi, super_inflow_yi,
                    signal_score, signal_label, data_source, quality_status,
                    audit_note, raw_payload, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code, trade_date) DO UPDATE SET
                    open=excluded.open,
                    close=excluded.close,
                    high=excluded.high,
                    low=excluded.low,
                    pct_chg=excluded.pct_chg,
                    amount_yi=excluded.amount_yi,
                    vol_ratio=excluded.vol_ratio,
                    total_shares_yi=excluded.total_shares_yi,
                    total_mkt_cap_yi=excluded.total_mkt_cap_yi,
                    share_change_yi=excluded.share_change_yi,
                    est_flow_yi=excluded.est_flow_yi,
                    main_inflow_yi=excluded.main_inflow_yi,
                    super_inflow_yi=excluded.super_inflow_yi,
                    signal_score=excluded.signal_score,
                    signal_label=excluded.signal_label,
                    data_source=excluded.data_source,
                    quality_status=excluded.quality_status,
                    audit_note=excluded.audit_note,
                    raw_payload=excluded.raw_payload,
                    fetched_at=excluded.fetched_at
            """, (
                code, trade_date, enriched["open"], enriched["close"],
                enriched["high"], enriched["low"], enriched["pct_chg"],
                enriched["amount_yi"], enriched["vol_ratio"],
                enriched["total_shares_yi"], enriched["total_mkt_cap_yi"],
                enriched["share_change_yi"], enriched["est_flow_yi"],
                enriched["main_inflow_yi"], enriched["super_inflow_yi"],
                enriched["signal_score"], enriched["signal_label"],
                source_used, enriched["quality_status"],
                enriched["audit_note"], enriched["raw_payload"], start_ts
            ))
            success_cnt += 1

            if w_info.get("is_core_9") == 1:
                if enriched["signal_score"] >= 62.0:
                    core9_buy_cnt += 1
                elif enriched["signal_score"] <= 38.0:
                    core9_sell_cnt += 1

        duration_ms = int((time.time() - t0) * 1000)
        status_str = "SUCCESS" if error_cnt == 0 else ("PARTIAL" if success_cnt > 0 else "ERROR")
        cur.execute(
            """INSERT INTO sync_logs (sync_type, source_used, status, total_count, success_count, warn_count, error_count, duration_ms, message, started_at, finished_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ("REALTIME_SYNC", source_used, status_str, len(target_codes), success_cnt, warn_cnt, error_cnt, duration_ms, f"成功入库 {success_cnt} 只, 告警 {warn_cnt} 只, 失败 {error_cnt} 只", start_ts, now_str()),
        )
        conn.commit()
        conn.close()

    res_idx, res_label = compute_resonance(core9_buy_cnt, core9_sell_cnt)
    finish_str = now_str()
    meta_updates = {
        "last_fetch_status": status_str,
        "last_fetch_source": source_used,
        "resonance_index": str(res_idx),
        "resonance_label": res_label,
    }
    if success_cnt > 0:
        meta_updates["last_fetch_success_time"] = finish_str
        if latest_date:
            meta_updates["latest_trade_date"] = latest_date
        try:
            sync_market_turnover_realtime_to_db()
        except Exception:
            pass

    update_meta(meta_updates, bump_version=(success_cnt > 0))
    meta_now = get_meta_dict()
    return {
        "ok": success_cnt > 0,
        "status": status_str,
        "source_used": source_used,
        "success_count": success_cnt,
        "warn_count": warn_cnt,
        "error_count": error_cnt,
        "duration_ms": duration_ms,
        "last_fetch_success_time": meta_now.get("last_fetch_success_time"),
        "data_version": meta_now.get("data_version"),
    }


def sync_history_to_db(codes: list = None, days: int = 260, overwrite_manual: bool = False) -> dict:
    """批量回填/重抓 ETF 历史日线与法定份额锚点数据并写入 SQLite 数据库"""
    t0 = time.time()
    start_ts = now_str()
    conn = get_conn()
    watch_rows = conn.execute("SELECT * FROM etf_watchlist").fetchall()
    conn.close()
    watch_map = {r["code"]: dict(r) for r in watch_rows}

    target_codes = codes if codes else list(watch_map.keys())
    total_inserted = 0
    ok_etfs = 0
    fail_etfs = 0

    for code in target_codes:
        w_info = watch_map.get(code, {})
        try:
            klines = fetch_kline_eastmoney(code, limit=days)
        except Exception:
            klines = []

        c = get_conn()
        latest_row = c.execute(
            "SELECT total_shares_yi, close FROM etf_daily_history WHERE code=? ORDER BY trade_date DESC LIMIT 1",
            (code,),
        ).fetchone()
        c.close()
        cur_shares = to_float(latest_row["total_shares_yi"]) if latest_row else to_float(w_info.get("shares_2026q3"), 50.0)
        cur_price = to_float(latest_row["close"], 1.5) if latest_row else 1.5

        anchor_dates = {
            "2025-12-31": to_float(w_info.get("shares_2025q4"), cur_shares),
            "2026-06-30": to_float(w_info.get("shares_2026q2"), cur_shares),
            "2026-09-30": to_float(w_info.get("shares_2026q3"), cur_shares),
        }

        if not klines:
            fail_etfs += 1
        else:
            ok_etfs += 1

        with _db_lock:
            conn = get_conn()
            cur = conn.cursor()
            prev_shares = None
            amt_window = []
            existing_dates = set()

            for k in klines:
                t_date = k["trade_date"]
                existing_dates.add(t_date)
                price = k["close"]
                if price <= 0:
                    continue

                ex = cur.execute(
                    "SELECT quality_status, total_shares_yi, main_inflow_yi, super_inflow_yi FROM etf_daily_history WHERE code=? AND trade_date=?",
                    (code, t_date),
                ).fetchone()
                if ex and ex["quality_status"] == "MANUAL_LOCKED" and not overwrite_manual:
                    prev_shares = ex["total_shares_yi"]
                    continue

                amt_yi = k["amount_yi"]
                amt_window.append(amt_yi)
                if len(amt_window) > 20:
                    amt_window.pop(0)
                avg_amt = sum(amt_window) / len(amt_window) if amt_window else amt_yi
                vol_ratio = round(amt_yi / avg_amt, 2) if avg_amt > 0 else 1.0

                if ex and t_date == klines[-1]["trade_date"] and ex["total_shares_yi"] > 0:
                    shares_yi = ex["total_shares_yi"]
                    main_in = ex["main_inflow_yi"]
                    super_in = ex["super_inflow_yi"]
                else:
                    shares_yi = interpolate_historical_shares(t_date, w_info, cur_shares)
                    main_in = 0.0
                    super_in = 0.0

                mkt_cap_yi = round(shares_yi * price, 2)
                share_chg = round(shares_yi - prev_shares, 2) if (prev_shares is not None and prev_shares > 0) else 0.0
                prev_shares = shares_yi

                rec_obj = {
                    "code": code,
                    "trade_date": t_date,
                    "open": k["open"],
                    "close": price,
                    "high": k["high"],
                    "low": k["low"],
                    "pct_chg": k["pct_chg"],
                    "amount_yi": amt_yi,
                    "vol_ratio": vol_ratio,
                    "total_shares_yi": shares_yi,
                    "total_mkt_cap_yi": mkt_cap_yi,
                    "main_inflow_yi": main_in,
                    "super_inflow_yi": super_in,
                }
                _, _, _, enriched = validate_and_score_record(
                    rec_obj,
                    {"total_shares_yi": shares_yi - share_chg},
                    w_info,
                )

                cur.execute("""
                    INSERT INTO etf_daily_history (
                        code, trade_date, open, close, high, low, pct_chg,
                        amount_yi, vol_ratio, total_shares_yi, total_mkt_cap_yi,
                        share_change_yi, est_flow_yi, main_inflow_yi, super_inflow_yi,
                        signal_score, signal_label, data_source, quality_status,
                        audit_note, raw_payload, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code, trade_date) DO UPDATE SET
                        open=excluded.open,
                        close=excluded.close,
                        high=excluded.high,
                        low=excluded.low,
                        pct_chg=excluded.pct_chg,
                        amount_yi=excluded.amount_yi,
                        vol_ratio=excluded.vol_ratio,
                        total_shares_yi=excluded.total_shares_yi,
                        total_mkt_cap_yi=excluded.total_mkt_cap_yi,
                        share_change_yi=excluded.share_change_yi,
                        est_flow_yi=excluded.est_flow_yi,
                        signal_score=excluded.signal_score,
                        signal_label=excluded.signal_label,
                        fetched_at=excluded.fetched_at
                """, (
                    code, t_date, enriched["open"], enriched["close"],
                    enriched["high"], enriched["low"], enriched["pct_chg"],
                    enriched["amount_yi"], enriched["vol_ratio"],
                    enriched["total_shares_yi"], enriched["total_mkt_cap_yi"],
                    enriched["share_change_yi"], enriched["est_flow_yi"],
                    enriched["main_inflow_yi"], enriched["super_inflow_yi"],
                    enriched["signal_score"], enriched["signal_label"],
                    "eastmoney_his", "VALID",
                    "历史日线与法定份额锚点校准", "", start_ts
                ))
                total_inserted += 1

            for a_date, a_shares in anchor_dates.items():
                if a_date not in existing_dates:
                    near_row = cur.execute(
                        "SELECT close, open, high, low, amount_yi FROM etf_daily_history WHERE code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 1",
                        (code, a_date),
                    ).fetchone()
                    a_price = to_float(near_row["close"], cur_price) if near_row else cur_price
                    a_cap = round(a_shares * a_price, 2)
                    cur.execute("""
                        INSERT OR IGNORE INTO etf_daily_history (
                            code, trade_date, open, close, high, low, pct_chg,
                            amount_yi, vol_ratio, total_shares_yi, total_mkt_cap_yi,
                            share_change_yi, est_flow_yi, main_inflow_yi, super_inflow_yi,
                            signal_score, signal_label, data_source, quality_status,
                            audit_note, raw_payload, fetched_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        code, a_date, a_price, a_price, a_price, a_price, 0.0,
                        to_float(near_row["amount_yi"], 10.0) if near_row else 10.0, 1.0,
                        a_shares, a_cap, 0.0, 0.0, 0.0, 0.0,
                        50.0, "🏛️定期报告法定份额锚点", "statutory_report_anchor", "VALID",
                        f"法定定期报告基准份额锚点 ({a_date})", "", start_ts
                    ))

            conn.commit()
            conn.close()

    duration_ms = int((time.time() - t0) * 1000)
    finish_str = now_str()
    with _db_lock:
        c = get_conn()
        c.execute(
            """INSERT INTO sync_logs (sync_type, source_used, status, total_count, success_count, error_count, duration_ms, message, started_at, finished_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ("HISTORY_BACKFILL", "eastmoney_his+statutory_anchor", "SUCCESS" if ok_etfs > 0 else "ERROR", len(target_codes), ok_etfs, fail_etfs, duration_ms, f"历史日线与法定份额锚点入库 {total_inserted} 条记录", start_ts, finish_str),
        )
        c.commit()
        c.close()

    update_meta({"last_fetch_success_time": finish_str, "last_fetch_status": "SUCCESS"}, bump_version=True)
    return {
        "ok": ok_etfs > 0,
        "etf_count": ok_etfs,
        "total_records_upserted": total_inserted,
        "duration_ms": duration_ms,
        "last_fetch_success_time": finish_str,
    }


def run_dual_source_cross_check() -> dict:
    """
    同时从【东方财富主源】和【腾讯财经备源】拉取43只国家队ETF数据，
    逐项比对最新价、成交额、场内总份额差异，将异常写入 data_audit_logs 并将完整对账快照持久化至 system_meta。
    """
    t0 = time.time()
    checked_at = now_str()
    conn = get_conn()
    watch_rows = conn.execute("SELECT code, name, group_name FROM etf_watchlist").fetchall()
    conn.close()
    codes = [r["code"] for r in watch_rows]

    em_data, tx_data = {}, {}
    em_err, tx_err = "", ""

    try:
        em_data = fetch_realtime_eastmoney(codes)
    except Exception as e:
        em_err = str(e)

    try:
        tx_data = fetch_realtime_tencent(codes)
    except Exception as e:
        tx_err = str(e)

    comparisons = []
    warn_cnt = 0

    with _db_lock:
        conn = get_conn()
        cur = conn.cursor()

        for r in watch_rows:
            code, name = r["code"], r["name"]
            em = em_data.get(code, {})
            tx = tx_data.get(code, {})

            em_p, tx_p = em.get("close", 0.0), tx.get("close", 0.0)
            em_sh, tx_sh = em.get("total_shares_yi", 0.0), tx.get("total_shares_yi", 0.0)
            em_amt, tx_amt = em.get("amount_yi", 0.0), tx.get("amount_yi", 0.0)

            price_diff_pct = round(abs(em_p - tx_p) / max(em_p, tx_p, 0.0001) * 100.0, 3) if (em_p > 0 and tx_p > 0) else 0.0
            share_diff_pct = round(abs(em_sh - tx_sh) / max(em_sh, tx_sh, 0.0001) * 100.0, 2) if (em_sh > 0 and tx_sh > 0) else 0.0

            status = "MATCH"
            note = "双源高度一致"
            if not em or not tx:
                status = "SOURCE_MISSING"
                note = f"单源缺失 (东财:{'有' if em else '无'} / 腾讯:{'有' if tx else '无'})"
                warn_cnt += 1
            elif price_diff_pct > DUAL_SOURCE_PRICE_DIFF_PCT or share_diff_pct > DUAL_SOURCE_SHARE_DIFF_PCT:
                status = "DIFF_WARN"
                note = f"双源存在偏差 (价差 {price_diff_pct}%, 份额差 {share_diff_pct}%)"
                warn_cnt += 1
                cur.execute(
                    """INSERT INTO data_audit_logs (audit_time, code, name, trade_date, audit_type, severity, primary_source, primary_val, backup_source, backup_val, diff_pct, detail)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        checked_at, code, name, em.get("trade_date", ""),
                        "DUAL_SOURCE_DIFF", "WARN",
                        "eastmoney", f"价:{em_p} 份额:{em_sh}亿",
                        "tencent", f"价:{tx_p} 份额:{tx_sh}亿",
                        max(price_diff_pct, share_diff_pct), note,
                    ),
                )

            comparisons.append({
                "code": code,
                "name": name,
                "group_name": r["group_name"],
                "em_price": em_p,
                "tx_price": tx_p,
                "price_diff_pct": price_diff_pct,
                "em_shares_yi": em_sh,
                "tx_shares_yi": tx_sh,
                "share_diff_pct": share_diff_pct,
                "em_amount_yi": em_amt,
                "tx_amount_yi": tx_amt,
                "status": status,
                "note": note,
                "em_raw": em.get("raw_payload", ""),
                "tx_raw": tx.get("raw_payload", ""),
            })

        conn.commit()
        conn.close()

    res_payload = {
        "ok": True,
        "checked_at": checked_at,
        "duration_ms": int((time.time() - t0) * 1000),
        "em_status": "OK" if not em_err else f"ERR: {em_err}",
        "tx_status": "OK" if not tx_err else f"ERR: {tx_err}",
        "total_checked": len(comparisons),
        "warn_count": warn_cnt,
        "comparisons": comparisons,
    }
    update_meta({"last_cross_check_json": json.dumps(res_payload, ensure_ascii=False)}, bump_version=False)
    return res_payload


def sync_market_turnover_realtime_to_db() -> dict:
    """获取全市场6大板块指数当日最新成交额与涨跌幅并存入 market_turnover_daily 表"""
    cur_time = now_str()
    trade_date, source_used, parsed_data = fetch_market_indices_realtime()
    if not parsed_data.get("sh") or parsed_data["sh"]["amount_yi"] <= 0:
        return {"ok": False, "error": "未获取到有效的大盘成交额数据"}

    sh_amt = parsed_data.get("sh", {}).get("amount_yi", 0.0)
    sz_amt = parsed_data.get("sz", {}).get("amount_yi", 0.0)
    cyb_amt = parsed_data.get("cyb", {}).get("amount_yi", 0.0)
    kc_amt = parsed_data.get("kc", {}).get("amount_yi", 0.0)
    bj_amt = parsed_data.get("bj", {}).get("amount_yi", 0.0)
    hs300_amt = parsed_data.get("hs300", {}).get("amount_yi", 0.0)
    total_amt = round(sh_amt + sz_amt + bj_amt, 2)

    with _db_lock:
        conn = get_conn()
        conn.execute("""
            INSERT INTO market_turnover_daily (
                trade_date, sh_amount_yi, sz_amount_yi, cyb_amount_yi, kc_amount_yi, bj_amount_yi, hs300_amount_yi, total_amount_yi,
                sh_close, sh_pct, sz_close, sz_pct, cyb_close, cyb_pct, kc_close, kc_pct, bj_close, bj_pct,
                data_source, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(trade_date) DO UPDATE SET
                sh_amount_yi=excluded.sh_amount_yi,
                sz_amount_yi=excluded.sz_amount_yi,
                cyb_amount_yi=excluded.cyb_amount_yi,
                kc_amount_yi=excluded.kc_amount_yi,
                bj_amount_yi=excluded.bj_amount_yi,
                hs300_amount_yi=excluded.hs300_amount_yi,
                total_amount_yi=excluded.total_amount_yi,
                sh_close=excluded.sh_close,
                sh_pct=excluded.sh_pct,
                sz_close=excluded.sz_close,
                sz_pct=excluded.sz_pct,
                cyb_close=excluded.cyb_close,
                cyb_pct=excluded.cyb_pct,
                kc_close=excluded.kc_close,
                kc_pct=excluded.kc_pct,
                bj_close=excluded.bj_close,
                bj_pct=excluded.bj_pct,
                data_source=excluded.data_source,
                fetched_at=excluded.fetched_at
        """, (
            trade_date, sh_amt, sz_amt, cyb_amt, kc_amt, bj_amt, hs300_amt, total_amt,
            parsed_data.get("sh", {}).get("close", 0.0), parsed_data.get("sh", {}).get("pct", 0.0),
            parsed_data.get("sz", {}).get("close", 0.0), parsed_data.get("sz", {}).get("pct", 0.0),
            parsed_data.get("cyb", {}).get("close", 0.0), parsed_data.get("cyb", {}).get("pct", 0.0),
            parsed_data.get("kc", {}).get("close", 0.0), parsed_data.get("kc", {}).get("pct", 0.0),
            parsed_data.get("bj", {}).get("close", 0.0), parsed_data.get("bj", {}).get("pct", 0.0),
            source_used, cur_time
        ))
        conn.commit()
        conn.close()

    return {"ok": True, "trade_date": trade_date, "total_amount_yi": total_amt}


def sync_market_turnover_history_to_db(days: int = 260) -> dict:
    """批量拉取全市场6大板块指数过去 260 个交易日的历史成交额与收盘点位并存入数据库"""
    cur_time = now_str()
    by_date = {}

    for key, info in MARKET_INDEX_MAP.items():
        try:
            klines = fetch_kline_eastmoney("", limit=days, secid_override=info["secid"])
            for k in klines:
                t_date = k["trade_date"]
                d_obj = by_date.setdefault(t_date, {})
                d_obj[f"{key}_close"] = round(k["close"], 2)
                d_obj[f"{key}_pct"] = round(k["pct_chg"], 2)
                d_obj[f"{key}_amount_yi"] = k["amount_yi"]
        except Exception:
            pass

    with _db_lock:
        conn = get_conn()
        cur = conn.cursor()
        count = 0
        for t_date, d_obj in sorted(by_date.items()):
            sh_a = d_obj.get("sh_amount_yi", 0.0)
            sz_a = d_obj.get("sz_amount_yi", 0.0)
            if sh_a <= 0 and sz_a <= 0:
                continue
            cyb_a = d_obj.get("cyb_amount_yi", 0.0)
            kc_a = d_obj.get("kc_amount_yi", 0.0)
            bj_a = d_obj.get("bj_amount_yi", 0.0)
            hs300_a = d_obj.get("hs300_amount_yi", 0.0)
            tot_a = round(sh_a + sz_a + bj_a, 2)

            cur.execute("""
                INSERT INTO market_turnover_daily (
                    trade_date, sh_amount_yi, sz_amount_yi, cyb_amount_yi, kc_amount_yi, bj_amount_yi, hs300_amount_yi, total_amount_yi,
                    sh_close, sh_pct, sz_close, sz_pct, cyb_close, cyb_pct, kc_close, kc_pct, bj_close, bj_pct,
                    data_source, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    sh_amount_yi=excluded.sh_amount_yi,
                    sz_amount_yi=excluded.sz_amount_yi,
                    cyb_amount_yi=excluded.cyb_amount_yi,
                    kc_amount_yi=excluded.kc_amount_yi,
                    bj_amount_yi=excluded.bj_amount_yi,
                    hs300_amount_yi=excluded.hs300_amount_yi,
                    total_amount_yi=excluded.total_amount_yi,
                    sh_close=excluded.sh_close,
                    sh_pct=excluded.sh_pct,
                    sz_close=excluded.sz_close,
                    sz_pct=excluded.sz_pct,
                    cyb_close=excluded.cyb_close,
                    cyb_pct=excluded.cyb_pct,
                    kc_close=excluded.kc_close,
                    kc_pct=excluded.kc_pct,
                    bj_close=excluded.bj_close,
                    bj_pct=excluded.bj_pct,
                    fetched_at=excluded.fetched_at
            """, (
                t_date, sh_a, sz_a, cyb_a, kc_a, bj_a, hs300_a, tot_a,
                d_obj.get("sh_close", 0.0), d_obj.get("sh_pct", 0.0),
                d_obj.get("sz_close", 0.0), d_obj.get("sz_pct", 0.0),
                d_obj.get("cyb_close", 0.0), d_obj.get("cyb_pct", 0.0),
                d_obj.get("kc_close", 0.0), d_obj.get("kc_pct", 0.0),
                d_obj.get("bj_close", 0.0), d_obj.get("bj_pct", 0.0),
                "eastmoney_his", cur_time
            ))
            count += 1
        conn.commit()
        conn.close()

    return {"ok": True, "inserted_days": count}


def ensure_initial_data():
    """首次启动检查：若库内无历史数据，自动执行实时采集 + 历史日线回填 + 全市场成交额回填 + 每日备份"""
    init_db()
    conn = get_conn()
    cnt = conn.execute("SELECT COUNT(*) AS c FROM etf_daily_history").fetchone()["c"]
    mkt_cnt = conn.execute("SELECT COUNT(*) AS c FROM market_turnover_daily").fetchone()["c"]
    conn.close()
    if cnt < 43 * 5:
        print("[NationalTeamRadar] 检测到本地数据库尚未回填历史数据，正在执行首次全量采集与法定锚点回填...")
        sync_realtime_to_db(preferred_source="auto")
        sync_history_to_db(days=260)
        sync_realtime_to_db(preferred_source="auto")
    if mkt_cnt < 50:
        print("[NationalTeamRadar] 正在回填全市场各大板块(上证/深证/创业板/科创板/北证)历史每日成交额...")
        sync_market_turnover_history_to_db(days=260)
        sync_market_turnover_realtime_to_db()
    create_daily_backup(force=False)


if __name__ == "__main__":
    ensure_initial_data()
    res = sync_realtime_to_db()
    print("[NationalTeamRadar] 同步完成:", json.dumps(res, ensure_ascii=False))
