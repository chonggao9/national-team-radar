# -*- coding: utf-8 -*-
"""
Layer 4 (HTTP Gateway & Background Daemon): 读写解耦高可用 Web 后端路由服务 (server.py)
重构后职责：
1. 所有只读查询 100% 委托给 core.analytics 深模块，本文件零 SQL 查询拼接、零进程内易失缓存。
2. 所有数据采集、重抓与双源对账触发 100% 委托给 collector 与 generate_report 模块。
3. 支持 / 及 /static/* 静态资源服务。
"""

import json
import mimetypes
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
    sync_realtime_to_db,
)
from core.analytics import (
    query_audit_status_from_db,
    query_compare_from_db,
    query_etf_history_from_db,
    query_market_turnover_from_db,
    query_overview_from_db,
    query_quarterly_matrix_from_db,
)
from core.config import (
    BASE_DIR,
    DAEMON_SYNC_INTERVAL_SEC,
    DB_PATH,
    SERVER_HOST,
    SERVER_PORT,
    STATIC_DIR,
    now_str,
)
from db import (
    _db_lock,
    create_daily_backup,
    get_conn,
    get_meta_dict,
    rollback_from_backup,
    update_meta,
)
from generate_report import build_period_report, list_saved_reports

PORT = SERVER_PORT


def apply_manual_calibration(code: str, trade_date: str, new_shares: float, new_price: float, note: str) -> dict:
    """手工校准某只 ETF 某日的份额或收盘价，并打上 MANUAL_LOCKED 标签防止自动采集覆盖"""
    if not code or not trade_date or new_shares <= 0:
        return {"ok": False, "error": "请输入有效的 ETF 代码、日期和大于 0 的份额(亿份)", "status_code": 400}

    cur_time = now_str()
    with _db_lock:
        conn = get_conn()
        cur = conn.cursor()
        row = cur.execute("SELECT * FROM etf_daily_history WHERE code=? AND trade_date=?", (code, trade_date)).fetchone()
        prev = cur.execute(
            "SELECT total_shares_yi FROM etf_daily_history WHERE code=? AND trade_date<? ORDER BY trade_date DESC LIMIT 1",
            (code, trade_date),
        ).fetchone()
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
            """, (p, new_shares, cap, sh_chg, est_flow, f"[手工锁定] {note}", cur_time, code, trade_date))
        else:
            cur.execute("""
                INSERT INTO etf_daily_history (
                    code, trade_date, open, close, high, low, pct_chg, amount_yi, vol_ratio,
                    total_shares_yi, total_mkt_cap_yi, share_change_yi, est_flow_yi,
                    signal_score, signal_label, data_source, quality_status, audit_note, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, 1, ?, ?, ?, ?, 50, '🔒人工校准锁定', 'manual_verified', 'MANUAL_LOCKED', ?, ?)
            """, (code, trade_date, p, p, p, p, new_shares, cap, sh_chg, est_flow, f"[手工锁定] {note}", cur_time))

        cur.execute(
            """INSERT INTO data_audit_logs (audit_time, code, trade_date, audit_type, severity, primary_source, primary_val, detail)
               VALUES (?, ?, ?, 'MANUAL_CALIBRATION', 'INFO', 'manual_verified', ?, ?)""",
            (cur_time, code, trade_date, f"价:{p} 份额:{new_shares}亿", f"手工校准并加锁: {note}"),
        )
        conn.commit()
        conn.close()

    update_meta({"last_fetch_success_time": cur_time, "last_fetch_status": "MANUAL_CALIBRATED"}, bump_version=True)
    return {"ok": True, "message": f"已手工校准 {code} ({trade_date}) 份额为 {new_shares} 亿份并加锁保护"}


class RadarRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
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

    def _send_file(self, filepath: str, content_type: str = ""):
        if not os.path.exists(filepath) or not os.path.isfile(filepath):
            self.send_error(404, "File Not Found")
            return
        if not content_type:
            guessed, _ = mimetypes.guess_type(filepath)
            content_type = (guessed or "application/octet-stream") + "; charset=utf-8"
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
                self._send_file(os.path.join(BASE_DIR, "index.html"), "text/html; charset=utf-8")
            elif path.startswith("/static/"):
                rel = os.path.normpath(path[len("/static/"):]).lstrip("\\/")
                target_path = os.path.abspath(os.path.join(STATIC_DIR, rel))
                if not target_path.startswith(os.path.abspath(STATIC_DIR)):
                    self.send_error(403, "Forbidden")
                    return
                self._send_file(target_path)
            elif path == "/api/heartbeat":
                self._send_json({"ok": True, "meta": get_meta_dict()})
            elif path == "/api/overview":
                self._send_json(query_overview_from_db())
            elif path == "/api/compare":
                start_d = (qs.get("start_date") or [""])[0]
                end_d = (qs.get("end_date") or [""])[0]
                self._send_json(query_compare_from_db(start_d, end_d))
            elif path == "/api/etf_history":
                code = (qs.get("code") or ["510300"])[0]
                limit = int((qs.get("limit") or ["180"])[0])
                self._send_json(query_etf_history_from_db(code, limit))
            elif path == "/api/quarterly_matrix":
                self._send_json(query_quarterly_matrix_from_db())
            elif path == "/api/audit/status":
                self._send_json(query_audit_status_from_db())
            elif path == "/api/report":
                start_d = (qs.get("start_date") or [""])[0]
                end_d = (qs.get("end_date") or [""])[0]
                sync_first = ((qs.get("sync_first") or ["0"])[0]) == "1"
                self._send_json(build_period_report(start_date=start_d, end_date=end_d, sync_first=sync_first, save_file=True))
            elif path == "/api/reports_list":
                self._send_json({"ok": True, "reports": list_saved_reports()})
            elif path == "/api/market_turnover":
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
                source = payload.get("preferred_source", "auto")
                self._send_json(sync_realtime_to_db(preferred_source=source))

            elif path == "/api/audit/refetch":
                codes_raw = payload.get("codes")
                codes = (
                    [c.strip() for c in codes_raw.split(",") if c.strip()]
                    if isinstance(codes_raw, str) and codes_raw.strip()
                    else (codes_raw if isinstance(codes_raw, list) else None)
                )
                scope = payload.get("scope", "realtime")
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
                self._send_json(run_dual_source_cross_check())

            elif path == "/api/audit/manual_fix":
                res = apply_manual_calibration(
                    code=str(payload.get("code") or "").strip(),
                    trade_date=str(payload.get("trade_date") or "").strip(),
                    new_shares=float(payload.get("total_shares_yi") or 0.0),
                    new_price=float(payload.get("close") or 0.0),
                    note=str(payload.get("note") or "用户手工校准锁定").strip(),
                )
                status_code = res.pop("status_code", 200)
                self._send_json(res, status=status_code)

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


def background_sync_daemon():
    """后台守护线程：交易时段自动定期从外部获取最新数据存入本地数据库"""
    while True:
        time.sleep(DAEMON_SYNC_INTERVAL_SEC)
        try:
            now = datetime.now()
            if now.weekday() < 5 and (9 <= now.hour <= 15):
                sync_realtime_to_db(preferred_source="auto")
        except Exception:
            pass


def run_server():
    ensure_initial_data()
    t = threading.Thread(target=background_sync_daemon, daemon=True)
    t.start()
    server = ThreadingHTTPServer((SERVER_HOST, PORT), RadarRequestHandler)
    print("=" * 80)
    print("🚀 [National Team Radar] A股国家队资金全景监控与历史对比系统已启动!")
    print(f"👉 本地访问地址: http://localhost:{PORT}")
    print(f"📂 本地数据库路径: {DB_PATH} (WAL高可用模式 | 页面100%只读本地库)")
    print("=" * 80)
    server.serve_forever()


if __name__ == "__main__":
    run_server()
