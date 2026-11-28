# -*- coding: utf-8 -*-
"""
Layer 1 (Domain Models & Pure Scoring): 入库前三重自动校验、三因子国家队置信度评分、同频共振与历史法定份额校准纯函数 (core/scoring.py)
特点：100% 纯函数 (Pure Functions)，零网络 IO、零数据库依赖，可在任意环境独立单测。
"""

from datetime import datetime

from core.config import (
    IDENTITY_DIFF_THRESHOLD_PCT,
    PCT_CHG_OUTLIER_THRESHOLD,
    SHARE_SPIKE_RATIO_THRESHOLD,
    to_float,
)


def validate_and_score_record(rec: dict, prev_rec: dict, watch_info: dict) -> tuple:
    """
    对单条待入库 ETF 记录执行：
    1. 入库前三重自动校验 (防0值、市值=价格×份额恒等式、涨跌幅与份额突变检测)
    2. 计算单日份额净增减 (share_change_yi) 与真实申赎净流入 (est_flow_yi)
    3. 计算三因子国家队置信度评分 (signal_score & signal_label)
    返回: (is_accepted, quality_status, audit_note, enriched_rec)
    """
    price = to_float(rec.get("close"))
    shares = to_float(rec.get("total_shares_yi"))
    mkt_cap = to_float(rec.get("total_mkt_cap_yi"))
    pct_chg = to_float(rec.get("pct_chg"))

    # 第一关：防零值覆写保护
    if price <= 0:
        return False, "ERROR_ZERO_PRICE", f"接口返回异常零价格 (close={price})，已拦截拒绝覆写", rec

    audit_notes = []
    quality_status = "VALID"
    if shares <= 0:
        if prev_rec and to_float(prev_rec.get("total_shares_yi")) > 0:
            shares = to_float(prev_rec["total_shares_yi"])
            mkt_cap = round(shares * price, 2)
            rec["total_shares_yi"] = shares
            rec["total_mkt_cap_yi"] = mkt_cap
            quality_status = "WARN_FALLBACK_SHARE"
            audit_notes.append("接口实时份额为空，沿用前一日份额计算")
        elif watch_info and to_float(watch_info.get("shares_2026q3")) > 0:
            shares = to_float(watch_info["shares_2026q3"])
            mkt_cap = round(shares * price, 2)
            rec["total_shares_yi"] = shares
            rec["total_mkt_cap_yi"] = mkt_cap
            quality_status = "WARN_ANCHOR_SHARE"
            audit_notes.append("使用季报法定基准份额初始化")
        else:
            return False, "ERROR_ZERO_SHARES", "份额数据为0且无历史锚点，已拦截", rec

    # 第二关：金融恒等式校验 (|市值 - 价格×份额| / 市值)
    calc_cap = shares * price
    if mkt_cap > 0 and calc_cap > 0:
        cap_diff_pct = abs(mkt_cap - calc_cap) / calc_cap * 100.0
        if cap_diff_pct > IDENTITY_DIFF_THRESHOLD_PCT:
            quality_status = "WARN_IDENTITY_DIFF"
            audit_notes.append(f"市值与价格×份额偏差 {cap_diff_pct:.2f}%，已按价格×份额自动对齐")
            rec["total_mkt_cap_yi"] = round(calc_cap, 2)

    if abs(pct_chg) > PCT_CHG_OUTLIER_THRESHOLD:
        quality_status = "WARN_PCT_OUTLIER"
        audit_notes.append(f"单日涨跌幅异常 ({pct_chg}%)，请复核是否除权或折算")

    prev_shares = to_float(prev_rec.get("total_shares_yi")) if prev_rec else shares
    share_change_yi = round(shares - prev_shares, 2) if prev_shares > 0 else 0.0

    # 第三关：单日份额突变超过 25% 校验
    if prev_shares > 0 and abs(share_change_yi) / prev_shares > SHARE_SPIKE_RATIO_THRESHOLD:
        quality_status = "WARN_SHARE_SPIKE"
        audit_notes.append(
            f"单日份额突变 {share_change_yi:+.2f}亿份 ({share_change_yi/prev_shares*100:+.1f}%)，请关注是否巨额申赎或份额折算"
        )

    vwap = (
        round((to_float(rec.get("open"), price) + price + to_float(rec.get("high"), price) + to_float(rec.get("low"), price)) / 4.0, 4)
        if rec.get("high")
        else price
    )
    est_flow_yi = round(share_change_yi * vwap, 2)

    rec["share_change_yi"] = share_change_yi
    rec["est_flow_yi"] = est_flow_yi

    # 三因子国家队操作信号评分
    vol_ratio = to_float(rec.get("vol_ratio"), 1.0)
    main_inflow = to_float(rec.get("main_inflow_yi"))
    amount_yi = to_float(rec.get("amount_yi"))

    score = 50.0
    effective_flow = est_flow_yi if abs(est_flow_yi) > 0.05 else main_inflow
    if effective_flow > 0:
        score += min(25.0, effective_flow * 2.5)
    elif effective_flow < 0:
        score -= min(25.0, abs(effective_flow) * 2.5)

    if vol_ratio >= 1.5 and amount_yi >= 5.0:
        boost = min(15.0, (vol_ratio - 1.0) * 8.0)
        score += boost if effective_flow >= 0 else -boost

    if pct_chg < -0.5 and effective_flow > 1.0:
        score += 12.0
    elif pct_chg > 1.2 and effective_flow < -2.0:
        score -= 12.0

    score = round(max(5.0, min(98.0, score)), 1)
    if score >= 78.0:
        label = "🔥国家队强力护盘/加仓"
    elif score >= 62.0:
        label = "📈温和净流入/托底"
    elif score <= 25.0:
        label = "⚠️高位大额赎回/止盈"
    elif score <= 38.0:
        label = "📉资金净流出/减仓"
    else:
        label = "💤常态静默锁仓"

    rec["signal_score"] = score
    rec["signal_label"] = label
    rec["quality_status"] = quality_status
    rec["audit_note"] = "; ".join(audit_notes) if audit_notes else "三重校验通过"
    return True, quality_status, rec["audit_note"], rec


def compute_resonance(core9_buy_cnt: int, core9_sell_cnt: int) -> tuple:
    """计算 9 大核心宽基同频共振指数与描述标签"""
    if core9_buy_cnt >= 5:
        res_idx = min(100, 60 + core9_buy_cnt * 4)
        res_label = f"🔥 国家队集团军护盘共振 ({core9_buy_cnt}/9只核心宽基同步净流入)"
    elif core9_sell_cnt >= 5:
        res_idx = max(0, 40 - core9_sell_cnt * 4)
        res_label = f"⚠️ 国家队高位派发/赎回共振 ({core9_sell_cnt}/9只核心宽基同步净流出)"
    else:
        res_idx = 50 + (core9_buy_cnt - core9_sell_cnt) * 5
        res_label = f"⚖️ 结构分化/常态平衡 (核心宽基 {core9_buy_cnt}买 / {core9_sell_cnt}卖)"
    return res_idx, res_label


def interpolate_historical_shares(trade_date: str, w_info: dict, current_shares: float) -> float:
    """
    结合法定定期报告披露的精确份额锚点 (2025-12-31年报峰值、2026-06-30半年报大赎回、2026-09-30三季报回补、当前实时交易所份额)
    进行分段平滑校准。
    """
    s_25q4 = to_float(w_info.get("shares_2025q4"), current_shares)
    s_26q2 = to_float(w_info.get("shares_2026q2"), current_shares)
    s_26q3 = to_float(w_info.get("shares_2026q3"), current_shares)
    s_now = current_shares if current_shares > 0 else s_26q3

    if trade_date <= "2025-12-31":
        return round(s_25q4, 2)
    elif trade_date <= "2026-06-30":
        d0, d1 = datetime(2025, 12, 31), datetime(2026, 6, 30)
        dt = datetime.strptime(trade_date, "%Y-%m-%d")
        ratio = max(0.0, min(1.0, (dt - d0).days / max(1, (d1 - d0).days)))
        return round(s_25q4 + (s_26q2 - s_25q4) * ratio, 2)
    elif trade_date <= "2026-09-30":
        d0, d1 = datetime(2026, 6, 30), datetime(2026, 9, 30)
        dt = datetime.strptime(trade_date, "%Y-%m-%d")
        ratio = max(0.0, min(1.0, (dt - d0).days / max(1, (d1 - d0).days)))
        return round(s_26q2 + (s_26q3 - s_26q2) * ratio, 2)
    else:
        d0, d1 = datetime(2026, 9, 30), datetime.now()
        dt = datetime.strptime(trade_date, "%Y-%m-%d")
        span = max(1, (d1 - d0).days)
        ratio = max(0.0, min(1.0, (dt - d0).days / span))
        if s_now > 0 and abs(s_now - s_26q3) / max(s_now, 0.1) > 0.35 and w_info.get("is_core_9") == 0:
            return round(s_now * (0.98 + 0.02 * ratio), 2)
        return round(s_26q3 + (s_now - s_26q3) * ratio, 2)
