# -*- coding: utf-8 -*-
"""
Layer 2 (External Data Providers): 多源外部行情与场内份额 HTTP 适配器深模块 (core/providers.py)
职责：
1. 封装东方财富 (主源) 与腾讯财经 (备源) 的 URL 构造、HTTP 超时控制、字符编码解析与字段映射。
2. 隐藏外部接口晦涩的底层字段编号 (f2, f38, f62, parts[37] 等)，向上层统一输出标准化的领域字典 DTO。
3. 零数据库依赖，不直接读写 SQLite。
"""

import json
import urllib.request
from datetime import datetime

from core.catalog import MARKET_INDEX_MAP
from core.config import (
    HTTP_HEADERS_EASTMONEY,
    HTTP_HEADERS_TENCENT,
    HTTP_TIMEOUT_SEC,
    get_secid,
    get_tx_symbol,
    to_float,
)


def fetch_realtime_eastmoney(codes: list) -> dict:
    """
    批量从东方财富获取 ETF 实时行情、场内流通总份额与超大单/大单主力净流入
    """
    secids = ",".join(get_secid(c) for c in codes)
    url = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get?"
        "fltt=2&invt=2&fields=f2,f3,f5,f6,f10,f12,f14,f15,f16,f17,f18,f20,f38,f62,f66,f124"
        f"&secids={secids}"
    )
    req = urllib.request.Request(url, headers=HTTP_HEADERS_EASTMONEY)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    diff = (data.get("data") or {}).get("diff") or []
    result = {}
    for row in diff:
        code = str(row.get("f12") or "")
        if not code:
            continue
        price = to_float(row.get("f2"))
        prev_close = to_float(row.get("f18"))
        if price <= 0 and prev_close > 0:
            price = prev_close
        open_p = to_float(row.get("f17"), price)
        high_p = to_float(row.get("f15"), price)
        low_p = to_float(row.get("f16"), price)
        pct_chg = to_float(row.get("f3"))
        amount_yi = to_float(row.get("f6")) / 1e8
        vol_ratio = to_float(row.get("f10"), 1.0)
        mkt_cap_yi = to_float(row.get("f20")) / 1e8
        shares_yi = to_float(row.get("f38")) / 1e8
        if shares_yi <= 0 and price > 0 and mkt_cap_yi > 0:
            shares_yi = mkt_cap_yi / price
        if mkt_cap_yi <= 0 and price > 0 and shares_yi > 0:
            mkt_cap_yi = shares_yi * price

        main_inflow_yi = to_float(row.get("f62")) / 1e8
        super_inflow_yi = to_float(row.get("f66")) / 1e8

        ts = row.get("f124")
        if ts and int(ts) > 1000000000:
            trade_date = datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d")
        else:
            trade_date = datetime.now().strftime("%Y-%m-%d")

        result[code] = {
            "code": code,
            "name": str(row.get("f14") or ""),
            "trade_date": trade_date,
            "open": round(open_p, 4),
            "close": round(price, 4),
            "high": round(high_p, 4),
            "low": round(low_p, 4),
            "pct_chg": round(pct_chg, 2),
            "amount_yi": round(amount_yi, 2),
            "vol_ratio": round(vol_ratio, 2),
            "total_shares_yi": round(shares_yi, 2),
            "total_mkt_cap_yi": round(mkt_cap_yi, 2),
            "main_inflow_yi": round(main_inflow_yi, 2),
            "super_inflow_yi": round(super_inflow_yi, 2),
            "data_source": "eastmoney",
            "raw_payload": json.dumps(row, ensure_ascii=False),
        }
    return result


def fetch_realtime_tencent(codes: list) -> dict:
    """
    批量从腾讯财经接口 (qt.gtimg.cn) 获取 ETF 实时盘口与场内总市值/总份额
    """
    symbols = ",".join(get_tx_symbol(c) for c in codes)
    url = f"http://qt.gtimg.cn/q={symbols}"
    req = urllib.request.Request(url, headers=HTTP_HEADERS_TENCENT)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
        raw_text = resp.read().decode("gbk", errors="ignore")

    result = {}
    for line in raw_text.strip().split(";"):
        line = line.strip()
        if not line or "~" not in line:
            continue
        parts = line.split("~")
        if len(parts) < 46:
            continue
        code = parts[2].strip()
        name = parts[1].strip()
        price = to_float(parts[3])
        prev_close = to_float(parts[4])
        if price <= 0 and prev_close > 0:
            price = prev_close
        open_p = to_float(parts[5], price)
        high_p = to_float(parts[33], price)
        low_p = to_float(parts[34], price)
        pct_chg = to_float(parts[32])
        amount_yi = to_float(parts[37]) / 10000.0
        vol_ratio = to_float(parts[49], 1.0) if len(parts) > 49 else 1.0
        mkt_cap_yi = to_float(parts[45])
        shares_yi = (mkt_cap_yi / price) if (price > 0 and mkt_cap_yi > 0) else 0.0
        raw_time = parts[30].strip()
        if len(raw_time) >= 8 and raw_time[:8].isdigit():
            trade_date = f"{raw_time[:4]}-{raw_time[4:6]}-{raw_time[6:8]}"
        else:
            trade_date = datetime.now().strftime("%Y-%m-%d")

        result[code] = {
            "code": code,
            "name": name,
            "trade_date": trade_date,
            "open": round(open_p, 4),
            "close": round(price, 4),
            "high": round(high_p, 4),
            "low": round(low_p, 4),
            "pct_chg": round(pct_chg, 2),
            "amount_yi": round(amount_yi, 2),
            "vol_ratio": round(vol_ratio, 2),
            "total_shares_yi": round(shares_yi, 2),
            "total_mkt_cap_yi": round(mkt_cap_yi, 2),
            "main_inflow_yi": 0.0,
            "super_inflow_yi": 0.0,
            "data_source": "tencent",
            "raw_payload": json.dumps(
                {"code": code, "price": price, "pct": pct_chg, "amount_yi": round(amount_yi, 2), "mkt_cap_yi": mkt_cap_yi, "time": raw_time},
                ensure_ascii=False,
            ),
        }
    return result


def fetch_kline_eastmoney(code: str, limit: int = 260, secid_override: str = "") -> list:
    """从东方财富拉取单只证券/指数历史日 K 线"""
    secid = secid_override if secid_override else get_secid(code)
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
        f"secid={secid}&fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
        f"&klt=101&fqt=1&end=20500101&lmt={limit}"
    )
    req = urllib.request.Request(url, headers=HTTP_HEADERS_EASTMONEY)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    klines = ((data.get("data") or {}).get("klines")) or []
    rows = []
    for k in klines:
        parts = k.split(",")
        if len(parts) < 9:
            continue
        rows.append({
            "trade_date": parts[0],
            "open": to_float(parts[1]),
            "close": to_float(parts[2]),
            "high": to_float(parts[3]),
            "low": to_float(parts[4]),
            "amount_yi": round(to_float(parts[6]) / 1e8, 2),
            "pct_chg": to_float(parts[8]),
        })
    return rows


def fetch_market_indices_realtime() -> tuple:
    """
    获取全市场 6 大核心指数 (上证/深证/创业板/科创50/北证50/沪深300) 实时成交额与点位
    支持东方财富主源自动降级至腾讯财经备源
    返回: (trade_date, source_used, parsed_data_dict)
    """
    secids = ",".join(v["secid"] for v in MARKET_INDEX_MAP.values())
    url = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get?"
        "fltt=2&invt=2&fields=f2,f3,f6,f12,f14,f18,f124"
        f"&secids={secids}"
    )
    parsed_data = {}
    trade_date = datetime.now().strftime("%Y-%m-%d")
    source_used = "eastmoney"
    code_to_key = {v["secid"].split(".")[1]: k for k, v in MARKET_INDEX_MAP.items()}

    try:
        req = urllib.request.Request(url, headers=HTTP_HEADERS_EASTMONEY)
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        diff = (data.get("data") or {}).get("diff") or []
        for row in diff:
            c = str(row.get("f12") or "")
            k = code_to_key.get(c)
            if not k:
                continue
            p = to_float(row.get("f2"), to_float(row.get("f18")))
            pct = to_float(row.get("f3"))
            amt_yi = round(to_float(row.get("f6")) / 1e8, 2)
            parsed_data[k] = {"close": round(p, 2), "pct": round(pct, 2), "amount_yi": amt_yi}
            ts = row.get("f124")
            if ts and int(ts) > 1000000000:
                trade_date = datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d")
    except Exception:
        source_used = "tencent"
        tx_syms = ",".join(v["tx"] for v in MARKET_INDEX_MAP.values())
        req = urllib.request.Request(f"http://qt.gtimg.cn/q={tx_syms}", headers=HTTP_HEADERS_TENCENT)
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            raw_tx = resp.read().decode("gbk", errors="ignore")
        for line in raw_tx.strip().split(";"):
            if "~" not in line:
                continue
            pts = line.split("~")
            if len(pts) < 38:
                continue
            c = pts[2].strip()
            k = code_to_key.get(c)
            if not k:
                continue
            p = to_float(pts[3], to_float(pts[4]))
            pct = to_float(pts[32])
            amt_yi = round(to_float(pts[37]) / 10000.0, 2)
            parsed_data[k] = {"close": round(p, 2), "pct": round(pct, 2), "amount_yi": amt_yi}
            if len(pts[30]) >= 8 and pts[30][:8].isdigit():
                trade_date = f"{pts[30][:4]}-{pts[30][4:6]}-{pts[30][6:8]}"

    return trade_date, source_used, parsed_data
