# National Team Radar — 架构地图、状态所有权与降熵治理台账 (ARCHITECTURE.md)

## 一、 理想目标架构（Day-1 Ideal Architecture）

假设今天是 **National Team Radar** 诞生的第一天，且我们已经完全掌握了所有业务约束（43只国家队ETF日度份额与大单追踪、全市场6大指数成交额追踪、8大国家队梯队季度底牌、三因子与共振评分、跨期Diff对比、一图读懂可视化简报、主备多源采集与入库前三重校验、100%先存库后只读本地库、秒级获取时间戳与版本心跳联动刷新）。

理想状态下，系统应当由 **5 个职责正交、单向依赖的深模块（Deep Modules）** 组成，适合大量 Agent 并行独立开发而互不冲突：

```mermaid
flowchart TD
    subgraph L4_Presentation ["Layer 4: 表现与接入层 (Presentation & Entrypoints)"]
        UI["static/ (index.html + css/radar.css + js/app.js)\n纯前端展示与心跳订阅，零业务逻辑耦合"]
        HTTP["server.py\n轻量 HTTP 路由网关 + 后台守护调度器"]
        CLI["generate_report.py / collector.py (__main__)\n命令行入口"]
    end

    subgraph L3_Application ["Layer 3: 应用服务与分析引擎层 (Application & Analytics)"]
        ANALYTICS["core/analytics.py\n唯一权威的只读查询、跨期Diff对比、多周期汇总与简报生成引擎"]
        COLLECTOR["core/ ingestion (collector.py)\n多源采集调度、入库前三重校验网关、双源实时对账"]
    end

    subgraph L2_Infrastructure ["Layer 2: 数据访问与外部适配器层 (Repository & Providers)"]
        REPO["core/repository.py (db.py)\nSQLite WAL 事务封装、Schema 演进、快照备份与回滚"]
        PROVIDERS["core/providers.py\n东方财富主源 / 腾讯财经备源 HTTP 适配器 (统一输出标准 DTO)"]
    end

    subgraph L1_Domain ["Layer 1: 领域模型与单一事实源层 (Domain & SSOT)"]
        CATALOG["core/catalog.py\n唯一权威的 43只ETF目录、6大市场指数目录、8大机构季度底牌种子"]
        MODELS["core/scoring.py\n纯函数金融核算、三因子评分模型、同频共振算法、三重校验规则"]
        CONFIG["core/config.py\n全局路径、端口、阈值常量、环境变量与通用工具函数"]
    end

    UI --> HTTP
    HTTP --> ANALYTICS & COLLECTOR
    CLI --> ANALYTICS & COLLECTOR
    ANALYTICS --> REPO & MODELS & CATALOG & CONFIG
    COLLECTOR --> PROVIDERS & REPO & MODELS & CATALOG & CONFIG
    REPO --> CATALOG & CONFIG
    PROVIDERS --> CATALOG & CONFIG
    MODELS --> CONFIG
```

---

## 二、 现有代码库“架构熵、重复实现与规范偏离”全量扫描清单

通过对当前代码库的全面扫描，识别出以下 **7 项核心架构熵与重复实现**：

| 编号 | 架构熵类别 | 现状与问题定位 | 违反原则 | 治理目标（收敛方案） |
| :--- | :--- | :--- | :--- | :--- |
| **E-01** | **领域目录多处硬编码**<br/>*(Duplicate Domain Catalog)* | 43只国家队 ETF 清单同时硬编码在 `d:\work\track_national_team_etf.py` 和 `d:\work\national_team_radar\db.py` (`INITIAL_WATCHLIST`)；6大市场指数定义散落在 `collector.py` (`MARKET_INDEX_MAP`)。 | **1. Single Source of Truth**<br/>**5. Locality of Change** | 抽取 `core/catalog.py` 作为 **43只ETF、6大市场指数、8大国家队季度底牌** 的唯一权威事实源（SSOT）。删除所有平行硬编码副本。 |
| **E-02** | **跨期对比 (Diff) 逻辑严重重复**<br/>*(Duplicate Diff Engine)* | `server.py::query_compare_from_db()` (约135行) 与 `generate_report.py::build_period_report()` (约180行) 几乎逐行重复了：日期对齐 `resolve_date`、逐只 ETF 查询 `r1/r2`、区间均价 `AVG(close)`、份额增减 `share_diff_yi`、净申赎 `period_est_flow_yi`、按指数归集 `index_agg` 等全部计算逻辑！ | **2. Canonical Implementation**<br/>**5. Locality of Change** | 建立唯一权威的跨期分析引擎 `core/analytics.py::compute_period_comparison()`。`/api/compare` 与 `/api/report` 共享同一套底层核算结果，彻底消除两套平行计算代码。 |
| **E-03** | **工具函数与证券代码转换重复**<br/>*(Duplicate Helpers)* | `_to_float` / `to_float`、`get_secid`、`get_tx_symbol` 在 `collector.py` 与外部脚本中重复定义；`db.py` 既包含 300 行静态业务种子字典，又包含 SQLite 连接与备份逻辑。 | **2. Canonical Implementation**<br/>**4. High Cohesion, Low Coupling** | 将配置常量与基础纯函数统一收敛至 `core/config.py`；将 `db.py` 瘦身为纯粹的存储与备份模块（从 `core/catalog.py` 读取种子）。 |
| **E-04** | **采集器职责过载（浅模块耦合）**<br/>*(Overloaded Collector)* | `collector.py` 混合了：① 东方财富/腾讯 HTTP 报文解析、② 入库前三重数学校验与三因子评分纯逻辑、③ SQLite 原始 SQL `INSERT/UPDATE` 语句拼装。 | **3. Deep Modules**<br/>**4. High Cohesion, Low Coupling** | 拆分为：① `core/providers.py`（纯外部数据源抓取与标准化）、② `core/scoring.py`（纯函数三重校验、三因子评分与共振计算，零IO依赖，极易单测）、③ `collector.py`（编排同步工作流）。 |
| **E-05** | **服务端耦合 SQL 查询与全局可变状态**<br/>*(Server God File & Mutable State)* | `server.py` 既负责 HTTP 协议解析与路由分发，又内嵌了 300 多行复杂 SQL 查询，且使用模块级全局变量 `_last_cross_check_cache` 存储双源对账状态（进程重启即丢失）。 | **4. High Cohesion, Low Coupling**<br/>**1. Single Source of Truth** | 将所有只读查询聚合逻辑迁入 `core/analytics.py`；将 `_last_cross_check_cache` 持久化至 SQLite `system_meta` 表中，彻底消除进程内易失可变状态；`server.py` 仅保留纯净的 HTTP 路由与守护线程。 |
| **E-06** | **前端 1400 行单文件 HTML 巨石**<br/>*(Monolithic Frontend HTML)* | `index.html` 将 250 行 CSS 设计系统、HTML 结构与 900 行 JavaScript（API 请求、状态管理、3个 Canvas 绘图引擎、DOM 渲染）混写在一个 95KB 的单文件中，不利于多 Agent 并行开发 UI。 | **4. High Cohesion, Low Coupling**<br/>**5. Locality of Change** | 拆分为清晰的静态资源模块化结构：`static/css/radar.css`（设计系统与布局样式）、`static/js/charts.js`（纯 Canvas 可视化渲染引擎）、`static/js/app.js`（状态管理与交互控制器）与语义化 `index.html`，同时后端保持 `/` 及 `/static/*` 兼容服务。 |
| **E-07** | **缺乏自动化架构约束与防回归测试**<br/>*(Missing Enforceable Architecture)* | 缺少自动化契约测试、金融恒等式单元测试以及模块依赖方向 AST 静态检查。 | **7. Enforceable Architecture** | 建立 `tests/test_contracts.py`（覆盖全部 REST API 契约、三重校验网关、跨期核算一致性）与 `tests/test_arch_guard.py`（基于 Python `ast` 的模块分层依赖方向、禁循环依赖、禁重复定义、禁敏感词泄漏强制检查）。 |

---

## 三、 状态所有权地图 (State Ownership Map)

| 状态名称 | 唯一权威宿主 (SSOT) | 读写契约 |
| :--- | :--- | :--- |
| **43只国家队ETF元数据与法定基准份额** | `core/catalog.py` $\rightarrow$ 入库同步至 `etf_watchlist` 表 | 启动时由 `init_db()` 幂等同步；运行时查询只读 `etf_watchlist` |
| **ETF 日度行情、场内份额与三因子得分** | SQLite `etf_daily_history` 表 | 仅 `collector.py`（经 `core/scoring.py` 校验后）与手工校准接口可写；所有 GET API 100% 只读 |
| **全市场6大指数每日成交额与汇总** | SQLite `market_turnover_daily` 表 | 仅 `collector.py` 可写；`/api/overview` 与 `/api/market_turnover` 100% 只读 |
| **8大国家队梯队季度持仓底牌** | `core/catalog.py` $\rightarrow$ 入库同步至 `institution_quarterly_holdings` 表 | 启动时幂等同步；`/api/quarterly_matrix` 100% 只读 |
| **最新获取时间戳、库版本号、共振指数、最近双源对账快照** | SQLite `system_meta` 表 | 每次写库事务成功后通过 `update_meta(bump_version=True)` 原子递增；前端通过 `/api/heartbeat` 轮询 |
| **采集流水与异常拦截审计台账** | SQLite `sync_logs` & `data_audit_logs` 表 | 采集与校验过程追加写入；`/api/audit/status` 只读展示 |

---

## 四、 渐进式重构与闭环治理日志 (Governance Execution Log)

- **[Round 0] 建立行为基线与契约测试套件 (`tests/test_contracts.py`)**：锁定全部 API 响应结构、数据库 Schema 与核心核算结果。
- **[Round 1] 单一事实源 (SSOT) 归一 (`core/config.py`, `core/catalog.py`)**：抽离全局配置、工具函数与 43 只 ETF / 6 大指数 / 8 大机构种子数据，瘦身 `db.py`。
- **[Round 2] 纯函数领域模型与唯一权威跨期分析引擎 (`core/scoring.py`, `core/analytics.py`)**：彻底消除 `server.py` 与 `generate_report.py` 中 150+ 行重复的跨期对比代码。
- **[Round 3] 多源采集适配器解耦与消除进程内易失状态 (`core/providers.py`, `collector.py`, `server.py`)**：分离 HTTP 数据源适配器，将双源对账快照持久化至 `system_meta`，将 `server.py` 降熵为纯净的路由网关。
- **[Round 4] 前端模块化拆分 (`static/css/radar.css`, `static/js/charts.js`, `static/js/app.js`, `index.html`)**：解耦样式系统、Canvas 图表引擎与应用控制器。
- **[Round 5] 架构约束自动化守卫 (`tests/test_arch_guard.py`)**：使用 AST 静态分析强制检查分层依赖方向、无循环依赖、无重复函数定义、无敏感凭证残留。
