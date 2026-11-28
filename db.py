# -*- coding: utf-8 -*-
"""
Layer 2 (Repository & Persistence): SQLite WAL 高可用存储、Schema 初始化、元数据管理与每日快照备份层 (db.py)
所有静态种子数据统一由 core.catalog (SSOT) 提供，全局配置统一由 core.config 提供。
"""

import glob
import os
import sqlite3
import threading
from datetime import datetime

from core.catalog import INITIAL_QUARTERLY_HOLDINGS, INITIAL_WATCHLIST
from core.config import BACKUP_DIR, BASE_DIR, DB_PATH, MAX_BACKUP_COUNT, now_str

_db_lock = threading.RLock()


def get_conn() -> sqlite3.Connection:
    """获取开启了 WAL 并发模式与 Row 字典工厂的 SQLite 连接"""
    conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db():
    """初始化 SQLite 数据库 7 张核心表结构并幂等同步 core.catalog 主数据种子"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    with _db_lock:
        conn = get_conn()
        cur = conn.cursor()

        # 1. 全局系统元数据与时间戳表 (system_meta)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS system_meta (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT
            )
        """)

        # 2. 国家队 ETF 监控池字典表 (etf_watchlist)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS etf_watchlist (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                group_name TEXT NOT NULL,
                index_group TEXT NOT NULL,
                holder_type TEXT,
                huijin_ratio_pct REAL DEFAULT 0.0,
                shares_2025q4 REAL DEFAULT 0.0,
                huijin_2025q4 REAL DEFAULT 0.0,
                shares_2026q2 REAL DEFAULT 0.0,
                shares_2026q3 REAL DEFAULT 0.0,
                is_core_9 INTEGER DEFAULT 0,
                note TEXT,
                created_at TEXT
            )
        """)

        # 3. ETF 日度历史与实时落库表 (etf_daily_history)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS etf_daily_history (
                code TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                open REAL DEFAULT 0.0,
                close REAL DEFAULT 0.0,
                high REAL DEFAULT 0.0,
                low REAL DEFAULT 0.0,
                pct_chg REAL DEFAULT 0.0,
                amount_yi REAL DEFAULT 0.0,
                vol_ratio REAL DEFAULT 1.0,
                total_shares_yi REAL DEFAULT 0.0,
                total_mkt_cap_yi REAL DEFAULT 0.0,
                share_change_yi REAL DEFAULT 0.0,
                est_flow_yi REAL DEFAULT 0.0,
                main_inflow_yi REAL DEFAULT 0.0,
                super_inflow_yi REAL DEFAULT 0.0,
                signal_score REAL DEFAULT 50.0,
                signal_label TEXT DEFAULT '💤常态静默',
                data_source TEXT DEFAULT 'eastmoney',
                quality_status TEXT DEFAULT 'VALID',
                audit_note TEXT DEFAULT '',
                raw_payload TEXT DEFAULT '',
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (code, trade_date)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_daily_date ON etf_daily_history(trade_date);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_daily_code ON etf_daily_history(code);")

        # 4. 全梯队国家队季度持仓与资金流向对比表 (institution_quarterly_holdings)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS institution_quarterly_holdings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tier TEXT NOT NULL,
                institution TEXT NOT NULL UNIQUE,
                search_keywords TEXT,
                scale_2025q4 TEXT,
                scale_2026q2 TEXT,
                scale_2026q3 TEXT,
                q3_net_flow TEXT,
                core_targets TEXT,
                strategy_style TEXT,
                updated_at TEXT
            )
        """)

        # 5. 数据同步执行日志表 (sync_logs)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS sync_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sync_type TEXT NOT NULL,
                source_used TEXT NOT NULL,
                status TEXT NOT NULL,
                total_count INTEGER DEFAULT 0,
                success_count INTEGER DEFAULT 0,
                warn_count INTEGER DEFAULT 0,
                error_count INTEGER DEFAULT 0,
                duration_ms INTEGER DEFAULT 0,
                message TEXT,
                started_at TEXT,
                finished_at TEXT
            )
        """)

        # 6. 数据质量审计与异常拦截/双源对账表 (data_audit_logs)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS data_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                audit_time TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT,
                trade_date TEXT,
                audit_type TEXT NOT NULL,
                severity TEXT NOT NULL,
                primary_source TEXT,
                primary_val TEXT,
                backup_source TEXT,
                backup_val TEXT,
                diff_pct REAL DEFAULT 0.0,
                detail TEXT,
                raw_json TEXT
            )
        """)

        # 7. 全市场各大板块/指数每日成交额与点位历史表 (market_turnover_daily)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS market_turnover_daily (
                trade_date TEXT PRIMARY KEY,
                sh_amount_yi REAL DEFAULT 0.0,
                sz_amount_yi REAL DEFAULT 0.0,
                cyb_amount_yi REAL DEFAULT 0.0,
                kc_amount_yi REAL DEFAULT 0.0,
                bj_amount_yi REAL DEFAULT 0.0,
                hs300_amount_yi REAL DEFAULT 0.0,
                total_amount_yi REAL DEFAULT 0.0,
                sh_close REAL DEFAULT 0.0,
                sh_pct REAL DEFAULT 0.0,
                sz_close REAL DEFAULT 0.0,
                sz_pct REAL DEFAULT 0.0,
                cyb_close REAL DEFAULT 0.0,
                cyb_pct REAL DEFAULT 0.0,
                kc_close REAL DEFAULT 0.0,
                kc_pct REAL DEFAULT 0.0,
                bj_close REAL DEFAULT 0.0,
                bj_pct REAL DEFAULT 0.0,
                data_source TEXT DEFAULT 'eastmoney',
                fetched_at TEXT NOT NULL
            )
        """)

        cur_time = now_str()

        default_meta = {
            "data_version": "1",
            "last_fetch_success_time": "尚未执行首次采集",
            "last_fetch_attempt_time": cur_time,
            "last_fetch_status": "INIT",
            "last_fetch_source": "eastmoney",
            "latest_trade_date": "",
            "resonance_index": "0",
            "resonance_label": "等待首次同步落库",
            "last_cross_check_json": "",
        }
        for k, v in default_meta.items():
            cur.execute(
                "INSERT OR IGNORE INTO system_meta (key, value, updated_at) VALUES (?, ?, ?)",
                (k, v, cur_time),
            )

        for item in INITIAL_WATCHLIST:
            cur.execute("""
                INSERT INTO etf_watchlist (
                    code, name, group_name, index_group, holder_type, huijin_ratio_pct,
                    shares_2025q4, huijin_2025q4, shares_2026q2, shares_2026q3,
                    is_core_9, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name=excluded.name,
                    group_name=excluded.group_name,
                    index_group=excluded.index_group,
                    holder_type=excluded.holder_type,
                    huijin_ratio_pct=excluded.huijin_ratio_pct,
                    shares_2025q4=excluded.shares_2025q4,
                    huijin_2025q4=excluded.huijin_2025q4,
                    shares_2026q2=excluded.shares_2026q2,
                    shares_2026q3=excluded.shares_2026q3,
                    is_core_9=excluded.is_core_9,
                    note=excluded.note
            """, (
                item["code"], item["name"], item["group_name"], item["index_group"],
                item["holder_type"], item["huijin_ratio_pct"],
                item["shares_2025q4"], item["huijin_2025q4"],
                item["shares_2026q2"], item["shares_2026q3"],
                item["is_core_9"], item["note"], cur_time
            ))

        for q in INITIAL_QUARTERLY_HOLDINGS:
            cur.execute("""
                INSERT INTO institution_quarterly_holdings (
                    tier, institution, search_keywords, scale_2025q4, scale_2026q2,
                    scale_2026q3, q3_net_flow, core_targets, strategy_style, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(institution) DO UPDATE SET
                    tier=excluded.tier,
                    search_keywords=excluded.search_keywords,
                    scale_2025q4=excluded.scale_2025q4,
                    scale_2026q2=excluded.scale_2026q2,
                    scale_2026q3=excluded.scale_2026q3,
                    q3_net_flow=excluded.q3_net_flow,
                    core_targets=excluded.core_targets,
                    strategy_style=excluded.strategy_style,
                    updated_at=excluded.updated_at
            """, (
                q["tier"], q["institution"], q["search_keywords"],
                q["scale_2025q4"], q["scale_2026q2"], q["scale_2026q3"],
                q["q3_net_flow"], q["core_targets"], q["strategy_style"], cur_time
            ))

        conn.commit()
        conn.close()


def get_meta_dict() -> dict:
    """从本地数据库读取全局元数据与最新数据获取时间（剔除大体积内部缓存键）"""
    conn = get_conn()
    rows = conn.execute("SELECT key, value, updated_at FROM system_meta WHERE key != 'last_cross_check_json'").fetchall()
    conn.close()
    res = {r["key"]: r["value"] for r in rows}
    res["data_version"] = int(res.get("data_version") or 1)
    return res


def get_meta_value(key: str, default: str = "") -> str:
    """获取单个 system_meta 键值"""
    conn = get_conn()
    row = conn.execute("SELECT value FROM system_meta WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row and row["value"] is not None else default


def update_meta(updates: dict, bump_version: bool = False):
    """更新全局元数据，若 bump_version=True 则原子自增 data_version 通知前端自动刷新"""
    cur_time = now_str()
    with _db_lock:
        conn = get_conn()
        cur = conn.cursor()
        for k, v in updates.items():
            cur.execute(
                "INSERT INTO system_meta (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(k), str(v), cur_time),
            )
        if bump_version:
            cur.execute(
                "UPDATE system_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT), updated_at = ? "
                "WHERE key = 'data_version'",
                (cur_time,),
            )
        conn.commit()
        conn.close()


def create_daily_backup(force: bool = False) -> str:
    """创建数据库快照备份，保留最近 MAX_BACKUP_COUNT 份快照"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    if not os.path.exists(DB_PATH):
        return ""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S") if force else datetime.now().strftime("%Y%m%d")
    backup_file = os.path.join(BACKUP_DIR, f"radar_backup_{stamp}.db")
    if not force and os.path.exists(backup_file):
        return backup_file

    with _db_lock:
        src = get_conn()
        dst = sqlite3.connect(backup_file)
        src.backup(dst)
        dst.close()
        src.close()

    backups = sorted(glob.glob(os.path.join(BACKUP_DIR, "radar_backup_*.db")), reverse=True)
    for old_b in backups[MAX_BACKUP_COUNT:]:
        try:
            os.remove(old_b)
        except Exception:
            pass
    return os.path.basename(backup_file)


def list_backups() -> list:
    """列出所有可用数据库备份快照"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    files = sorted(glob.glob(os.path.join(BACKUP_DIR, "radar_backup_*.db")), reverse=True)
    result = []
    for f in files:
        st = os.stat(f)
        result.append({
            "filename": os.path.basename(f),
            "size_kb": round(st.st_size / 1024.0, 1),
            "created_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return result


def rollback_from_backup(filename: str) -> bool:
    """一键从指定的数据库备份快照回滚恢复"""
    safe_name = os.path.basename(filename)
    src_path = os.path.join(BACKUP_DIR, safe_name)
    if not os.path.exists(src_path):
        return False
    with _db_lock:
        src = sqlite3.connect(src_path)
        dst = get_conn()
        src.backup(dst)
        dst.close()
        src.close()
    update_meta({"last_fetch_status": f"已回滚至快照 {safe_name}"}, bump_version=True)
    return True
