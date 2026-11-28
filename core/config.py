# -*- coding: utf-8 -*-
"""
Layer 1 (SSOT): 全局配置、路径常量、阈值规则与通用纯函数工具集 (core/config.py)
所有模块统一从此处获取路径、端口、校验阈值与证券代码转换规则，严禁各模块重复定义。
"""

import math
import os
from datetime import datetime

# ==============================================================================
# 1. 全局目录与文件路径 (支持环境变量覆盖)
# ==============================================================================
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("RADAR_DB_PATH") or os.path.join(BASE_DIR, "radar.db")
BACKUP_DIR = os.environ.get("RADAR_BACKUP_DIR") or os.path.join(BASE_DIR, "backups")
REPORTS_DIR = os.environ.get("RADAR_REPORTS_DIR") or os.path.join(BASE_DIR, "reports")
STATIC_DIR = os.path.join(BASE_DIR, "static")

# ==============================================================================
# 2. 服务运行与采集调度常量
# ==============================================================================
SERVER_HOST = os.environ.get("RADAR_HOST", "0.0.0.0")
SERVER_PORT = int(os.environ.get("RADAR_PORT", "8788"))
HTTP_TIMEOUT_SEC = int(os.environ.get("RADAR_HTTP_TIMEOUT", "12"))
DAEMON_SYNC_INTERVAL_SEC = int(os.environ.get("RADAR_SYNC_INTERVAL", "180"))
MAX_BACKUP_COUNT = 10

# ==============================================================================
# 3. 数据质量审计与三因子评分阈值常量
# ==============================================================================
IDENTITY_DIFF_THRESHOLD_PCT = 2.5       # 市值 vs 价格×份额 允许最大偏差百分比
PCT_CHG_OUTLIER_THRESHOLD = 21.0        # 单日涨跌幅异常阈值 (%)
SHARE_SPIKE_RATIO_THRESHOLD = 0.25      # 单日份额剧烈突变告警阈值 (25%)
DUAL_SOURCE_PRICE_DIFF_PCT = 0.25       # 双源对账价格偏差告警阈值 (%)
DUAL_SOURCE_SHARE_DIFF_PCT = 1.50       # 双源对账份额偏差告警阈值 (%)

HTTP_HEADERS_EASTMONEY = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://quote.eastmoney.com/",
}
HTTP_HEADERS_TENCENT = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
}


# ==============================================================================
# 4. 唯一权威的通用纯函数 (Canonical Utility Functions)
# ==============================================================================
def now_str() -> str:
    """返回标准秒级时间戳字符串 YYYY-MM-DD HH:MM:SS"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def to_float(val, default: float = 0.0) -> float:
    """安全将任意接口返回值转换为浮点数，过滤 None / '-' / NaN / Inf"""
    if val in (None, "-", "", "null", "NaN"):
        return default
    try:
        v = float(val)
        return default if (math.isnan(v) or math.isinf(v)) else v
    except Exception:
        return default


def get_secid(code: str) -> str:
    """将6位证券代码转换为东方财富 secid (沪市 1.XXXXXX, 深市/北证 0.XXXXXX)"""
    c = str(code).strip()
    if c.startswith(("5", "6")):
        return f"1.{c}"
    return f"0.{c}"


def get_tx_symbol(code: str) -> str:
    """将6位证券代码转换为腾讯财经 symbol (sh510300 / sz159915 / bj899050)"""
    c = str(code).strip()
    if c.startswith(("5", "6")):
        return f"sh{c}"
    if c.startswith("8"):
        return f"bj{c}"
    return f"sz{c}"
