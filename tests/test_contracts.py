# -*- coding: utf-8 -*-
"""
National Team Radar - 行为基线与对外契约回归测试套件 (tests/test_contracts.py)
验证所有现有功能、数据兼容性、数据库 Schema、三重校验网关及所有对外 API 数据契约 100% 保持完整。
"""

import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import collector
import db
import generate_report
import server


class TestBaselineContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()

    def test_01_database_schema_and_watchlist_ssot(self):
        """契约1：数据库必须包含7张核心表，且监控池精确包含43只国家队ETF（其中核心宽基9只）"""
        conn = db.get_conn()
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        expected_tables = {
            "system_meta",
            "etf_watchlist",
            "etf_daily_history",
            "institution_quarterly_holdings",
            "sync_logs",
            "data_audit_logs",
            "market_turnover_daily",
        }
        self.assertTrue(expected_tables.issubset(tables), f"缺失表: {expected_tables - tables}")

        etf_cnt = conn.execute("SELECT COUNT(*) AS c FROM etf_watchlist").fetchone()["c"]
        core9_cnt = conn.execute("SELECT COUNT(*) AS c FROM etf_watchlist WHERE is_core_9=1").fetchone()["c"]
        q_cnt = conn.execute("SELECT COUNT(*) AS c FROM institution_quarterly_holdings").fetchone()["c"]
        conn.close()

        self.assertEqual(etf_cnt, 43, "国家队ETF监控池必须为43只")
        self.assertEqual(core9_cnt, 9, "汇金核心宽基风向标必须为9只")
        self.assertEqual(q_cnt, 8, "全梯队季度持仓矩阵必须包含8大主体")

    def test_02_validation_gate_anti_zero_and_identity(self):
        """契约2：入库前三重校验网关必须拦截零价格脏数据，并自动对齐市值=价格×份额恒等式"""
        bad_zero = {"code": "510300", "trade_date": "2026-11-27", "close": 0.0, "total_shares_yi": 200.0}
        accepted, status, _, _ = collector.validate_and_score_record(bad_zero, None, {})
        self.assertFalse(accepted)
        self.assertEqual(status, "ERROR_ZERO_PRICE")

        mismatch_rec = {
            "code": "510300",
            "trade_date": "2026-11-27",
            "open": 4.0,
            "close": 4.0,
            "high": 4.1,
            "low": 3.9,
            "pct_chg": -1.2,
            "amount_yi": 60.0,
            "vol_ratio": 2.2,
            "total_shares_yi": 250.0,
            "total_mkt_cap_yi": 500.0,  # 故意偏离 250*4.0 = 1000.0
            "main_inflow_yi": 15.0,
            "super_inflow_yi": 10.0,
        }
        prev_rec = {"total_shares_yi": 240.0}
        accepted2, status2, _, enriched = collector.validate_and_score_record(mismatch_rec, prev_rec, {})
        self.assertTrue(accepted2)
        self.assertEqual(status2, "WARN_IDENTITY_DIFF")
        self.assertEqual(enriched["total_mkt_cap_yi"], 1000.0)
        self.assertEqual(enriched["share_change_yi"], 10.0)
        self.assertEqual(enriched["est_flow_yi"], 40.0)
        self.assertGreaterEqual(enriched["signal_score"], 78.0)

    def test_03_overview_contract(self):
        """契约3：/api/overview 只读库查询结构与字段完整性"""
        res = server.query_overview_from_db()
        self.assertTrue(res["ok"])
        self.assertIn("meta", res)
        self.assertIn("last_fetch_success_time", res["meta"])
        self.assertIn("data_version", res["meta"])
        self.assertEqual(res["kpi"]["etf_count"], 43)
        self.assertEqual(len(res["etfs"]), 43)
        self.assertGreaterEqual(len(res["index_summary"]), 5)
        self.assertIsNotNone(res.get("market_bar"))
        self.assertGreater(res["market_bar"]["total_amount_yi"], 0)

    def test_04_compare_and_report_consistency_contract(self):
        """契约4：/api/compare 与 /api/report 对同一时间区间的份额增减与净申赎核算结果必须 100% 一致"""
        cmp_res = server.query_compare_from_db("2025-12-31", "2026-06-30")
        rep_res = generate_report.build_period_report("2025-12-31", "2026-06-30", sync_first=False, save_file=False)

        self.assertTrue(cmp_res["ok"])
        self.assertTrue(rep_res["ok"])
        self.assertEqual(cmp_res["start_date"], rep_res["start_date"])
        self.assertEqual(cmp_res["end_date"], rep_res["end_date"])
        self.assertEqual(cmp_res["summary"]["total_share_diff_yi"], rep_res["summary"]["total_share_diff_yi"])
        self.assertEqual(cmp_res["summary"]["total_est_flow_yi"], rep_res["summary"]["total_est_flow_yi"])
        self.assertEqual(cmp_res["summary"]["total_cap_diff_yi"], rep_res["summary"]["total_cap_diff_yi"])
        self.assertIn("plain_brief", rep_res)
        self.assertEqual(len(rep_res["multi_periods"]), 5)
        self.assertGreater(len(rep_res["daily_series"]), 10)

    def test_05_etf_history_and_market_turnover_contract(self):
        """契约5：/api/etf_history、/api/market_turnover、/api/quarterly_matrix、/api/audit/status 契约验证"""
        h_res = server.query_etf_history_from_db("510300", 30)
        self.assertTrue(h_res["ok"])
        self.assertEqual(h_res["info"]["code"], "510300")
        self.assertGreater(len(h_res["history"]), 5)

        m_res = server.query_market_turnover_from_db(days=15, cmp_date1="2026-11-26", cmp_date2="2026-11-27")
        self.assertTrue(m_res["ok"])
        self.assertIsNotNone(m_res["comparison"])
        self.assertGreater(len(m_res["history"]), 5)

        q_res = server.query_quarterly_matrix_from_db()
        self.assertTrue(q_res["ok"])
        self.assertEqual(len(q_res["rows"]), 8)

        a_res = server.query_audit_status_from_db()
        self.assertTrue(a_res["ok"])
        self.assertGreater(a_res["db_stats"]["total_rows"], 1000)


if __name__ == "__main__":
    unittest.main()
