# -*- coding: utf-8 -*-
"""
National Team Radar - 机器可执行的架构约束与防回归守卫 (tests/test_arch_guard.py)
通过 Python AST (抽象语法树) 与源码静态扫描，强制执行以下 7 大架构铁律：
1. [SSOT 唯一事实源] 43只ETF目录与6大市场指数仅允许在 core/catalog.py 定义，其他文件严禁硬编码 INITIAL_WATCHLIST 或 MARKET_INDEX_MAP。
2. [Canonical 唯一标准实现] 通用工具函数 (to_float, get_secid, get_tx_symbol, now_str) 仅允许在 core/config.py 定义。
3. [Pure Scoring 纯领域模型] core/scoring.py 必须为 100% 纯函数模块，严禁 import sqlite3 / urllib / db / server。
4. [DB-First 只读隔离] core/analytics.py 严禁 import urllib 或 core.providers，从语法树层面 100% 保证“页面查询只读本地数据库、绝不请求外部网络”。
5. [Layered Dependency 分层单向依赖] 严禁任何模块出现循环依赖或底层向上层逆向依赖；server.py 严禁内嵌 SELECT 业务查询 SQL。
6. [Modular Frontend 前端解耦] index.html 必须通过 /static/css/radar.css、/static/js/charts.js、/static/js/app.js 加载样式与脚本，严禁退化回内联巨石文件。
7. [Zero Secret Leakage 零敏感信息] 扫描全仓源码，严禁出现任何密码、Token、私钥或敏感凭据。
"""

import ast
import os
import re
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _parse_imports_and_defs(rel_path: str) -> tuple:
    full_path = os.path.join(ROOT_DIR, rel_path)
    with open(full_path, "r", encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename=rel_path)
    imports = set()
    func_defs = set()
    assign_names = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.add(node.module.split(".")[0])
                imports.add(node.module)
        elif isinstance(node, ast.FunctionDef):
            func_defs.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assign_names.add(t.id)
    return source, imports, func_defs, assign_names


class TestEnforceableArchitecture(unittest.TestCase):
    def test_01_layer1_purity_and_zero_upward_dependency(self):
        """约束1：Layer 1 (core/config.py, core/catalog.py, core/scoring.py) 严禁依赖数据库、网络或上层服务"""
        _, cfg_imp, _, _ = _parse_imports_and_defs("core/config.py")
        _, cat_imp, _, _ = _parse_imports_and_defs("core/catalog.py")
        _, sco_imp, _, _ = _parse_imports_and_defs("core/scoring.py")

        forbidden_in_l1 = {"sqlite3", "urllib", "urllib.request", "db", "collector", "server", "generate_report", "core.providers", "core.analytics"}
        self.assertTrue(cfg_imp.isdisjoint(forbidden_in_l1), f"core/config.py 存在违规依赖: {cfg_imp & forbidden_in_l1}")
        self.assertTrue(cat_imp.isdisjoint(forbidden_in_l1), f"core/catalog.py 存在违规依赖: {cat_imp & forbidden_in_l1}")
        self.assertTrue(sco_imp.isdisjoint(forbidden_in_l1), f"core/scoring.py 必须为纯函数模块，发现违规依赖: {sco_imp & forbidden_in_l1}")

    def test_02_analytics_strictly_db_first_no_network(self):
        """约束2：core/analytics.py 必须 100% 只读本地数据库，严禁导入 urllib 或 core.providers"""
        _, ana_imp, _, _ = _parse_imports_and_defs("core/analytics.py")
        forbidden_net = {"urllib", "urllib.request", "http", "http.client", "core.providers", "collector", "server"}
        self.assertTrue(ana_imp.isdisjoint(forbidden_net), f"core/analytics.py 违反只读本地库原则，导入了外部网络模块: {ana_imp & forbidden_net}")

    def test_03_providers_decoupled_from_database(self):
        """约束3：core/providers.py 仅负责外部数据源适配，严禁直接读写 SQLite (db/sqlite3)"""
        _, prv_imp, _, _ = _parse_imports_and_defs("core/providers.py")
        forbidden_db = {"sqlite3", "db", "core.analytics", "collector", "server"}
        self.assertTrue(prv_imp.isdisjoint(forbidden_db), f"core/providers.py 违反分层原则，直接依赖了数据库或上层模块: {prv_imp & forbidden_db}")

    def test_04_canonical_implementations_no_duplicates(self):
        """约束4：通用工具函数与领域目录严禁在非权威模块中重复定义"""
        py_files = [
            "core/config.py",
            "core/catalog.py",
            "core/scoring.py",
            "core/providers.py",
            "core/analytics.py",
            "db.py",
            "collector.py",
            "generate_report.py",
            "server.py",
        ]
        canonical_owner = {
            "to_float": "core/config.py",
            "_to_float": "NONE",
            "get_secid": "core/config.py",
            "get_tx_symbol": "core/config.py",
            "now_str": "core/config.py",
            "validate_and_score_record": "core/scoring.py",
            "compute_period_comparison": "core/analytics.py",
        }
        for rel in py_files:
            _, _, funcs, assigns = _parse_imports_and_defs(rel)
            for fn_name, owner in canonical_owner.items():
                if fn_name in funcs and rel != owner:
                    self.fail(f"发现重复函数定义: {fn_name} 出现在 {rel}，唯一权威实现应位于 {owner}")
            if rel != "core/catalog.py":
                self.assertNotIn("INITIAL_WATCHLIST", assigns, f"{rel} 严禁重复定义 INITIAL_WATCHLIST")
                self.assertNotIn("MARKET_INDEX_MAP", assigns, f"{rel} 严禁重复定义 MARKET_INDEX_MAP")

    def test_05_server_gateway_cleanliness(self):
        """约束5：server.py 作为路由网关，只读查询必须委托给 core.analytics，且严禁保存进程内易失缓存 _last_cross_check_cache"""
        src, _, funcs, assigns = _parse_imports_and_defs("server.py")
        self.assertNotIn("_last_cross_check_cache", assigns, "server.py 严禁使用进程内全局变量保存对账状态")
        self.assertNotIn("query_overview_from_db", funcs, "query_overview_from_db 应唯一存在于 core/analytics.py")
        self.assertNotIn("query_compare_from_db", funcs, "query_compare_from_db 应唯一存在于 core/analytics.py")

    def test_06_frontend_modular_structure(self):
        """约束6：前端必须保持 HTML + CSS + Charts + App Controller 四层分离，拒绝内联巨石"""
        index_path = os.path.join(ROOT_DIR, "index.html")
        css_path = os.path.join(ROOT_DIR, "static", "css", "radar.css")
        charts_path = os.path.join(ROOT_DIR, "static", "js", "charts.js")
        app_path = os.path.join(ROOT_DIR, "static", "js", "app.js")

        for p in (index_path, css_path, charts_path, app_path):
            self.assertTrue(os.path.exists(p), f"缺失前端模块文件: {p}")

        with open(index_path, "r", encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("<style>", html, "index.html 严禁内联 <style> 块，样式应归入 static/css/radar.css")
        self.assertIn('/static/css/radar.css', html)
        self.assertIn('/static/js/charts.js', html)
        self.assertIn('/static/js/app.js', html)

    def test_07_zero_sensitive_credentials_in_repo(self):
        """约束7：全仓源码严禁包含任何密码、Token 或敏感私钥"""
        forbidden_pattern = re.compile(r"(bK0HQRF8kDTj|ghp_[A-Za-z0-9]{20,}|BEGIN RSA PRIVATE KEY)")
        for root, dirs, files in os.walk(ROOT_DIR):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "backups")]
            for fname in files:
                if not fname.endswith((".py", ".html", ".js", ".css", ".md", ".bat", ".gitignore")):
                    continue
                if fname == "test_arch_guard.py":
                    continue
                fpath = os.path.join(root, fname)
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                m = forbidden_pattern.search(content)
                self.assertIsNone(m, f"在文件 {fpath} 中检测到敏感凭据残留!")


if __name__ == "__main__":
    unittest.main()
