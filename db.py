# -*- coding: utf-8 -*-
"""
National Team Radar - 数据库持久化、WAL高可用、每日自动快照备份与基准种子层 (db.py)
架构铁律：
1. 开启 SQLite WAL 并发模式，确保后台采集入库与前端毫秒级只读查询互不阻塞。
2. 维护 system_meta 全局状态表，精确记录 last_fetch_success_time (秒级) 与 data_version (自增版本号)。
3. 内置 43 只国家队御用 ETF (汇金24只宽基 + 汇金10只专项行业 + 国新/诚通9只定制央企ETF) 及 2025Q4/2026Q2/2026Q3 法定披露份额锚点。
4. 内置全梯队国家队 (汇金/证金/外管局/国新诚通/大基金/社保/险资/公募) 季度持仓与资金流向对比底库。
"""

import glob
import json
import os
import shutil
import sqlite3
import threading
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "radar.db")
BACKUP_DIR = os.path.join(BASE_DIR, "backups")

_db_lock = threading.RLock()


def get_conn() -> sqlite3.Connection:
    """获取开启了 WAL 模式与 Row 字典工厂的 SQLite 连接"""
    conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


# ==============================================================================
# 43只国家队核心 ETF 监控池定义 (含 2025年末峰值 / 2026.6末大赎回 / 2026Q3 法定基准份额锚点，单位：亿份)
# ==============================================================================
INITIAL_WATCHLIST = [
    # 第一梯队：中央汇金“类平准基金”核心宽基 ETF 池 (24只)
    {"code": "510300", "name": "华泰柏瑞沪深300ETF", "group_name": "1_汇金宽基_沪深300", "index_group": "沪深300", "holder_type": "汇金投资+汇金资管+易方达专项", "huijin_ratio_pct": 82.76, "shares_2025q4": 888.27, "huijin_2025q4": 735.13, "shares_2026q2": 189.15, "shares_2026q3": 265.40, "is_core_9": 1, "note": "头号风向标：2025末汇金持735.13亿份(占82.76%)，2026.6末总份额缩至189.15亿份(仅剩25.73%)"},
    {"code": "510310", "name": "易方达沪深300ETF", "group_name": "1_汇金宽基_沪深300", "index_group": "沪深300", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 78.50, "shares_2025q4": 685.40, "huijin_2025q4": 538.04, "shares_2026q2": 111.70, "shares_2026q3": 168.20, "is_core_9": 1, "note": "核心主力：2026.6末剩余份额相当于2025末汇金持有量的20.76%"},
    {"code": "510330", "name": "华夏沪深300ETF", "group_name": "1_汇金宽基_沪深300", "index_group": "沪深300", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 81.20, "shares_2025q4": 517.58, "huijin_2025q4": 420.28, "shares_2026q2": 74.89, "shares_2026q3": 118.50, "is_core_9": 1, "note": "核心主力：2025末汇金持420.28亿份；2026.6末剩余份额仅剩17.82%"},
    {"code": "159919", "name": "嘉实沪深300ETF", "group_name": "1_汇金宽基_沪深300", "index_group": "沪深300", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 74.60, "shares_2025q4": 392.10, "huijin_2025q4": 292.50, "shares_2026q2": 57.18, "shares_2026q3": 92.40, "is_core_9": 1, "note": "深市300主力：2026.6末剩余份额仅剩2025末汇金持有量的19.55%"},
    {"code": "510050", "name": "华夏上证50ETF", "group_name": "1_汇金宽基_上证50/180", "index_group": "上证50/180", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 76.40, "shares_2025q4": 612.80, "huijin_2025q4": 468.18, "shares_2026q2": 158.40, "shares_2026q3": 215.60, "is_core_9": 1, "note": "大金融压舱石：2026H1曾出现原备案持仓大于实时总份额倒挂，顺势大额赎回"},
    {"code": "510100", "name": "易方达上证50ETF", "group_name": "1_汇金宽基_上证50/180", "index_group": "上证50/180", "holder_type": "汇金投资", "huijin_ratio_pct": 52.00, "shares_2025q4": 48.50, "huijin_2025q4": 25.22, "shares_2026q2": 22.10, "shares_2026q3": 28.40, "is_core_9": 0, "note": "辅助上证50护盘品种"},
    {"code": "510180", "name": "华安上证180ETF", "group_name": "1_汇金宽基_上证50/180", "index_group": "上证50/180", "holder_type": "汇金投资", "huijin_ratio_pct": 68.50, "shares_2025q4": 62.30, "huijin_2025q4": 42.68, "shares_2026q2": 45.20, "shares_2026q3": 49.80, "is_core_9": 0, "note": "历史长线底仓品种(2015年起即重仓)"},
    {"code": "510230", "name": "国泰上证180金融ETF", "group_name": "1_汇金宽基_上证50/180", "index_group": "上证50/180", "holder_type": "汇金投资", "huijin_ratio_pct": 61.20, "shares_2025q4": 38.60, "huijin_2025q4": 23.62, "shares_2026q2": 29.50, "shares_2026q3": 32.10, "is_core_9": 0, "note": "金融权重定向护盘工具"},
    {"code": "510500", "name": "南方中证500ETF", "group_name": "1_汇金宽基_中证500/800", "index_group": "中证500/800", "holder_type": "汇金投资+汇金资管+易方达专项", "huijin_ratio_pct": 69.80, "shares_2025q4": 218.50, "huijin_2025q4": 152.51, "shares_2026q2": 82.40, "shares_2026q3": 116.80, "is_core_9": 1, "note": "中盘第一风向标：中盘宽基规模最大，汇金救中小盘首选"},
    {"code": "512500", "name": "华夏中证500ETF", "group_name": "1_汇金宽基_中证500/800", "index_group": "中证500/800", "holder_type": "汇金投资+华夏专项", "huijin_ratio_pct": 58.40, "shares_2025q4": 68.20, "huijin_2025q4": 39.83, "shares_2026q2": 31.50, "shares_2026q3": 42.10, "is_core_9": 0, "note": "汇金系多账户交叉持有"},
    {"code": "159922", "name": "嘉实中证500ETF", "group_name": "1_汇金宽基_中证500/800", "index_group": "中证500/800", "holder_type": "汇金投资", "huijin_ratio_pct": 54.10, "shares_2025q4": 56.40, "huijin_2025q4": 30.51, "shares_2026q2": 26.80, "shares_2026q3": 35.20, "is_core_9": 0, "note": "深市中证500核心代表"},
    {"code": "515800", "name": "汇添富中证800ETF", "group_name": "1_汇金宽基_中证500/800", "index_group": "中证500/800", "holder_type": "汇金资管", "huijin_ratio_pct": 62.30, "shares_2025q4": 74.60, "huijin_2025q4": 46.48, "shares_2026q2": 38.20, "shares_2026q3": 46.90, "is_core_9": 0, "note": "汇金资管15只名单中的特色大中盘品种"},
    {"code": "560050", "name": "汇添富MSCI中国A50ETF", "group_name": "1_汇金宽基_中证500/800", "index_group": "中证500/800", "holder_type": "汇金资管", "huijin_ratio_pct": 48.50, "shares_2025q4": 52.10, "huijin_2025q4": 25.27, "shares_2026q2": 29.40, "shares_2026q3": 34.80, "is_core_9": 0, "note": "汇金资管15只名单互联互通核心宽基"},
    {"code": "512100", "name": "南方中证1000ETF", "group_name": "1_汇金宽基_中证1000", "index_group": "中证1000", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 71.50, "shares_2025q4": 312.40, "huijin_2025q4": 223.37, "shares_2026q2": 98.60, "shares_2026q3": 145.20, "is_core_9": 1, "note": "小盘第一风向标：微盘流动性危机时汇金主买标的，2026H1亦大幅止盈赎回"},
    {"code": "159845", "name": "华夏中证1000ETF", "group_name": "1_汇金宽基_中证1000", "index_group": "中证1000", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 66.80, "shares_2025q4": 168.90, "huijin_2025q4": 112.83, "shares_2026q2": 58.20, "shares_2026q3": 86.40, "is_core_9": 0, "note": "深市中证1000主力"},
    {"code": "560010", "name": "广发中证1000ETF", "group_name": "1_汇金宽基_中证1000", "index_group": "中证1000", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 64.20, "shares_2025q4": 142.30, "huijin_2025q4": 91.36, "shares_2026q2": 49.80, "shares_2026q3": 72.10, "is_core_9": 0, "note": "沪市中证1000第二梯队主力"},
    {"code": "159629", "name": "富国中证1000ETF", "group_name": "1_汇金宽基_中证1000", "index_group": "中证1000", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 59.50, "shares_2025q4": 96.40, "huijin_2025q4": 57.36, "shares_2026q2": 36.50, "shares_2026q3": 52.80, "is_core_9": 0, "note": "四大中证1000ETF之一"},
    {"code": "159915", "name": "易方达创业板ETF", "group_name": "1_汇金宽基_双创成长", "index_group": "创业板/科创50", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 58.60, "shares_2025q4": 435.20, "huijin_2025q4": 255.03, "shares_2026q2": 218.40, "shares_2026q3": 328.60, "is_core_9": 1, "note": "双创第一风向标：2026H2国家队回补双创(占比升至32%+)的头号载体"},
    {"code": "159952", "name": "广发创业板ETF", "group_name": "1_汇金宽基_双创成长", "index_group": "创业板/科创50", "holder_type": "汇金投资", "huijin_ratio_pct": 46.20, "shares_2025q4": 86.50, "huijin_2025q4": 39.96, "shares_2026q2": 52.10, "shares_2026q3": 74.30, "is_core_9": 0, "note": "创业板辅助持仓"},
    {"code": "159977", "name": "天弘创业板ETF", "group_name": "1_汇金宽基_双创成长", "index_group": "创业板/科创50", "holder_type": "汇金投资", "huijin_ratio_pct": 49.80, "shares_2025q4": 64.20, "huijin_2025q4": 31.97, "shares_2026q2": 39.80, "shares_2026q3": 55.40, "is_core_9": 0, "note": "创业板辅助持仓"},
    {"code": "588000", "name": "华夏上证科创板50ETF", "group_name": "1_汇金宽基_双创成长", "index_group": "创业板/科创50", "holder_type": "汇金投资(及被动资金主力)", "huijin_ratio_pct": 42.50, "shares_2025q4": 892.40, "huijin_2025q4": 379.27, "shares_2026q2": 645.20, "shares_2026q3": 812.50, "is_core_9": 1, "note": "硬科技宽基旗舰：2026H2国家队与机构被动资金重点回流方向"},
    {"code": "588080", "name": "易方达上证科创板50ETF", "group_name": "1_汇金宽基_双创成长", "index_group": "创业板/科创50", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 55.40, "shares_2025q4": 468.30, "huijin_2025q4": 259.44, "shares_2026q2": 312.60, "shares_2026q3": 418.90, "is_core_9": 0, "note": "汇金母子公司双重重仓的科创板核心标的"},
    {"code": "588050", "name": "工银瑞信科创板50ETF", "group_name": "1_汇金宽基_双创成长", "index_group": "创业板/科创50", "holder_type": "汇金投资", "huijin_ratio_pct": 44.10, "shares_2025q4": 115.60, "huijin_2025q4": 50.98, "shares_2026q2": 82.40, "shares_2026q3": 106.20, "is_core_9": 0, "note": "科创50辅助持仓"},
    {"code": "159901", "name": "易方达深证100ETF", "group_name": "1_汇金宽基_双创成长", "index_group": "深证100", "holder_type": "汇金投资+汇金资管", "huijin_ratio_pct": 51.20, "shares_2025q4": 42.80, "huijin_2025q4": 21.91, "shares_2026q2": 28.90, "shares_2026q3": 36.40, "is_core_9": 0, "note": "深市核心蓝筹成长宽基"},

    # 第二梯队：汇金资管两大专项计划行业/跨境 ETF 池 (10只)
    {"code": "159995", "name": "华夏国证半导体芯片ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "华夏-汇金资管单一计划", "huijin_ratio_pct": 22.40, "shares_2025q4": 268.50, "huijin_2025q4": 60.14, "shares_2026q2": 235.10, "shares_2026q3": 282.40, "is_core_9": 0, "note": "硬科技芯片行业波段工具，2026Q3被动资金持续流入"},
    {"code": "159852", "name": "嘉实中证软件服务ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "华夏-汇金资管单一计划", "huijin_ratio_pct": 24.80, "shares_2025q4": 35.60, "huijin_2025q4": 8.83, "shares_2026q2": 29.80, "shares_2026q3": 38.20, "is_core_9": 0, "note": "信创与软件服务低位配置载体"},
    {"code": "515050", "name": "华夏中证5G通信主题ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "易方达-汇金资管单一计划", "huijin_ratio_pct": 21.50, "shares_2025q4": 68.40, "huijin_2025q4": 14.71, "shares_2026q2": 58.90, "shares_2026q3": 66.50, "is_core_9": 0, "note": "光模块/算力通信产业链机动配置"},
    {"code": "513050", "name": "易方达中概互联50ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "易方达-汇金资管单一计划", "huijin_ratio_pct": 18.60, "shares_2025q4": 315.20, "huijin_2025q4": 58.63, "shares_2026q2": 298.40, "shares_2026q3": 312.80, "is_core_9": 0, "note": "港股/中概科技龙头配置"},
    {"code": "159605", "name": "广发海外中国互联网30ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "易方达-汇金资管单一计划", "huijin_ratio_pct": 31.20, "shares_2025q4": 82.40, "huijin_2025q4": 25.71, "shares_2026q2": 75.60, "shares_2026q3": 79.80, "is_core_9": 0, "note": "易方达汇金专项计划曾居该基金第一大持有人"},
    {"code": "510900", "name": "易方达恒生中国企业ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "易方达-汇金资管单一计划", "huijin_ratio_pct": 26.40, "shares_2025q4": 24.50, "huijin_2025q4": 6.47, "shares_2026q2": 22.10, "shares_2026q3": 25.60, "is_core_9": 0, "note": "港股红利与国企权重配置"},
    {"code": "512400", "name": "南方申万有色金属ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "华夏-汇金资管单一计划", "huijin_ratio_pct": 19.80, "shares_2025q4": 46.80, "huijin_2025q4": 9.27, "shares_2026q2": 52.30, "shares_2026q3": 58.90, "is_core_9": 0, "note": "顺周期资源品配置工具"},
    {"code": "512690", "name": "鹏华中证酒ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "易方达-汇金资管单一计划", "huijin_ratio_pct": 17.50, "shares_2025q4": 185.60, "huijin_2025q4": 32.48, "shares_2026q2": 168.20, "shares_2026q3": 176.40, "is_core_9": 0, "note": "白酒消费板块逆周期波段工具"},
    {"code": "512800", "name": "华宝中证银行ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "汇金专项关联行业", "huijin_ratio_pct": 21.00, "shares_2025q4": 72.40, "huijin_2025q4": 15.20, "shares_2026q2": 68.50, "shares_2026q3": 75.20, "is_core_9": 0, "note": "银行高股息补充配置"},
    {"code": "159865", "name": "国泰中证畜牧养殖ETF", "group_name": "2_汇金专项_行业与跨境", "index_group": "汇金专项行业", "holder_type": "华夏-汇金资管单一计划", "huijin_ratio_pct": 23.10, "shares_2025q4": 54.20, "huijin_2025q4": 12.52, "shares_2026q2": 48.60, "shares_2026q3": 51.80, "is_core_9": 0, "note": "农业防御与猪周期逆向配置"},

    # 第三梯队：中国国新 & 中国诚通定制央企 ETF 池 (9只)
    {"code": "560170", "name": "南方国新央企科技引领ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国国新(国新投资)定制认购", "huijin_ratio_pct": 38.50, "shares_2025q4": 32.40, "huijin_2025q4": 12.47, "shares_2026q2": 34.80, "shares_2026q3": 46.20, "is_core_9": 0, "note": "国新定制硬科技旗舰，2026Q3国新千亿增持计划重点加码"},
    {"code": "563050", "name": "易方达国新央企科技ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国国新(国新投资)定制认购", "huijin_ratio_pct": 35.20, "shares_2025q4": 24.60, "huijin_2025q4": 8.66, "shares_2026q2": 26.10, "shares_2026q3": 35.80, "is_core_9": 0, "note": "国新定制央企科技引领系列"},
    {"code": "562380", "name": "银华国新央企科技引领ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国国新(国新投资)定制认购", "huijin_ratio_pct": 34.80, "shares_2025q4": 19.80, "huijin_2025q4": 6.89, "shares_2026q2": 21.40, "shares_2026q3": 29.50, "is_core_9": 0, "note": "国新定制央企科技引领系列"},
    {"code": "159335", "name": "融通诚通央企科技创新ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国诚通(诚通金控)定制认购", "huijin_ratio_pct": 42.00, "shares_2025q4": 28.50, "huijin_2025q4": 11.97, "shares_2026q2": 31.20, "shares_2026q3": 42.60, "is_core_9": 0, "note": "诚通控股融通基金发行，聚焦央企半导体/特高压/新材料"},
    {"code": "560070", "name": "汇添富国新央企股东回报ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国国新(国新投资)定制认购", "huijin_ratio_pct": 36.40, "shares_2025q4": 36.20, "huijin_2025q4": 13.18, "shares_2026q2": 38.90, "shares_2026q3": 48.40, "is_core_9": 0, "note": "国新定制高股息市值管理核心ETF"},
    {"code": "560700", "name": "广发国新央企股东回报ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国国新(国新投资)定制认购", "huijin_ratio_pct": 33.90, "shares_2025q4": 29.40, "huijin_2025q4": 9.97, "shares_2026q2": 31.80, "shares_2026q3": 39.60, "is_core_9": 0, "note": "国新定制央企分红股东回报系列"},
    {"code": "561960", "name": "招商国新央企股东回报ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国国新(国新投资)定制认购", "huijin_ratio_pct": 34.50, "shares_2025q4": 25.10, "huijin_2025q4": 8.66, "shares_2026q2": 27.20, "shares_2026q3": 34.90, "is_core_9": 0, "note": "国新定制央企分红股东回报系列"},
    {"code": "159336", "name": "融通诚通央企红利ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国诚通(诚通金控)定制认购", "huijin_ratio_pct": 41.50, "shares_2025q4": 26.80, "huijin_2025q4": 11.12, "shares_2026q2": 29.50, "shares_2026q3": 38.70, "is_core_9": 0, "note": "诚通定制央企高股息红利核心载体"},
    {"code": "520900", "name": "南方国新港股通央企红利ETF", "group_name": "3_国新诚通_定制央企ETF", "index_group": "国新诚通央企", "holder_type": "中国国新(国新投资)定制认购", "huijin_ratio_pct": 37.20, "shares_2025q4": 31.50, "huijin_2025q4": 11.72, "shares_2026q2": 34.20, "shares_2026q3": 43.80, "is_core_9": 0, "note": "国新定制跨境港股通央企高股息载体"},
]


# ==============================================================================
# 各梯队国家队 2025Q4 ~ 2026Q3 季度底牌与资金流向量化矩阵
# ==============================================================================
INITIAL_QUARTERLY_HOLDINGS = [
    {
        "tier": "1. 狭义国家队 (指数平准主力)",
        "institution": "中央汇金 (汇金投资 + 汇金资管 + 2大专项计划)",
        "search_keywords": "中央汇金投资有限责任公司,中央汇金资产管理有限责任公司,华夏基金-汇金资管单一资产管理计划,易方达基金-汇金资管单一资产管理计划",
        "scale_2025q4": "个股约 3.37 万亿元 + ETF 1.53~1.55 万亿元 (历史峰值)",
        "scale_2026q2": "个股约 3.42 万亿元 + ETF 大幅缩水 (全市场ETF较年初缩水1.28万亿，300系缩水9235.51亿)",
        "scale_2026q3": "个股 3.56 万亿元 (占狭义国家队81.14%) + 下半年ETF回补净流入 4500~5500 亿元",
        "q3_net_flow": "个股 0增减 (死锁底仓) | 下半年宽基ETF净回补 +4500~5500 亿元 (双创占比升至32%+)",
        "core_targets": "【个股0变动】建设银行(1428.58亿股/1.38万亿)、农业银行(1404.89亿股/1.40万亿)、中国银行(1887.92亿股/1.10万亿)、工商银行(1240.05亿股/近1万亿)；【ETF波段】2026H1高位赎回四大沪深300ETF(份额缩减74%~82%)，H2逢低回补沪深300+科创50+创业板ETF。",
        "strategy_style": "真·平准大庄：3.56万亿金融股权做永久底仓；1.5万亿宽基ETF做逆周期托底与高位止盈波段(2026.11.27国常会正式定调优化其类平准基金功能)。"
    },
    {
        "tier": "1. 狭义国家队 (协同护盘)",
        "institution": "中国证金 (证金公司 + 10大中证金融资管计划 + 5只公募)",
        "search_keywords": "中国证券金融股份有限公司,中证金融资产管理计划,001683,001620,001769,001772,001773",
        "scale_2025q4": "个股约 0.75 万亿元",
        "scale_2026q2": "个股约 0.77 万亿元",
        "scale_2026q3": "个股约 0.82 万亿元 (与汇金合计持有647只个股，总市值 4.38 万亿元)",
        "q3_net_flow": "个股主动净流入 0 元 (存量冻结，随估值修复市值环比被动增加)",
        "core_targets": "【100%零变动锁仓】国电电力(8.97亿股)、中国神华(4.37亿股)、中煤能源(2.04亿股)、中国平安、格力电器、五粮液、特变电工等。",
        "strategy_style": "冻结式压舱石：重仓电力、煤炭、金融、消费大蓝筹，季度持股数量基本100%保持不变。"
    },
    {
        "tier": "1. 狭义国家队 (外汇储备平台)",
        "institution": "外管局三大平台 (梧桐树投资、凤山投资、坤藤投资)",
        "search_keywords": "梧桐树投资平台有限责任公司,北京凤山投资有限责任公司,北京坤藤投资有限责任公司",
        "scale_2025q4": "公开十大流通股东显性持仓极低 (账户归并隐蔽)",
        "scale_2026q2": "公开十大流通股东显性持仓极低",
        "scale_2026q3": "无新增显性前十大流通股东披露",
        "q3_net_flow": "0 元 (隐身静默状态)",
        "core_targets": "早年曾现身工行、中行、交行、浦发及部分工业蓝筹，近年已降至前十大流通股东门槛下或进行账户归并。",
        "strategy_style": "隐身战略底仓：不参与二级市场高频波段与短期护盘。"
    },
    {
        "tier": "2. 广义国家战略盘 (国资运营平台)",
        "institution": "中国国新 + 中国诚通 (国新投资/国新宏盛/诚通金控)",
        "search_keywords": "国新投资有限公司,北京国新宏盛,北京诚通金控投资有限公司,中国诚通控股集团有限公司",
        "scale_2025q4": "A股十大流通股东持仓约 1280 亿元",
        "scale_2026q2": "A股十大流通股东持仓约 1390 亿元 (7月宣布千亿级增持计划)",
        "scale_2026q3": "现身 83 家(去重)A股十大流通股东，总市值 1627.07 亿元 (国新约为诚通8倍)",
        "q3_net_flow": "Q3调仓触达 955.07 亿元(50条记录)：新进 24 家(150.19亿元) + 增持 25 家(800.84亿元)",
        "core_targets": "【国新新进/增持】新进中国船舶(25.5亿元，最大单笔)、长电科技、华润微、中船特气、东方钽业；增持中国石油(+3.73亿股)、有研新材(+1209.01万股)、海光信息(+618.58万股)、北方华创、光迅科技；【诚通新进/增持】新进中国动力(2730万股)、国博电子(1241.02万股)、华大九天(1020万股)、中瓷电子(415.33万股)、华能蒙电(8040万股)；增持中材国际(+3060万股)、云路股份(+185万股)、时代电气。",
        "strategy_style": "央企估值修复 + 硬科技攻坚主力：2026Q3全场最积极做加法的国家队，一边拿央企能源高股息，一边重仓半导体/EDA/军工电子。"
    },
    {
        "tier": "2. 广义国家战略盘 (定向产业资本)",
        "institution": "国家大基金 (一期 1387亿 + 二期 2041.5亿 + 三期 3440亿)",
        "search_keywords": "国家集成电路产业投资基金股份有限公司,国家集成电路产业投资基金二期股份有限公司,国投集新,华芯鼎新",
        "scale_2025q4": "三期总注册资本 6868.5 亿元 (一二期A股显性持仓超千亿元)",
        "scale_2026q2": "一二期坚守半导体设备材料龙头，三期启动子基金投放",
        "scale_2026q3": "一期回收微调+锁死设备底座；二期重仓制造与设备；三期3440亿主攻一级半直投",
        "q3_net_flow": "一期局部滚动回收；二期稳守；三期通过国投集新/华芯鼎新向未上市卡脖子项目持续投放",
        "core_targets": "【一期重仓】北方华创(超百亿市值长线锁仓)、沪硅产业、拓荆科技、盛科通信；【二期重仓】华虹宏力(持6.84亿股/市值超110亿元，占3.55%)、中微公司(持股2.96%)、中芯国际、佰维存储、慧智微(占流通股7.19%)、臻宝科技(2.95%)；【三期】投向AI算力芯片、HBM高端存储及光刻配套一级半市场。",
        "strategy_style": "纯半导体产业政策工具：绝不护盘宽基指数，专注解决半导体设备、硅片、先进制程与HBM自主可控。"
    },
    {
        "tier": "3. 压舱与跟随盘 (超中长线价投)",
        "institution": "社保基金 & 基本养老金 (全国社保基金理事会)",
        "search_keywords": "全国社保基金理事会,全国社保基金一,全国社保基金四,全国社保基金五,基本养老保险基金",
        "scale_2025q4": "A股十大流通股东持仓约 5120 亿元",
        "scale_2026q2": "A股十大流通股东持仓约 5361 亿元",
        "scale_2026q3": "现身 600~605 只个股十大流通股东，总持股 595.57~609.36 亿股，总市值 5571.39 亿元",
        "q3_net_flow": "Q3持仓市值环比 +3.91% (约 +210 亿元) | 新进 146~148 只、增持 190~195 只、减持 138~139 只、不变 125~126 只(>3300亿)",
        "core_targets": "【六成底仓锁死】农业银行(235.21亿股/1639.41亿元)、工商银行(123.32亿股/1021.06亿元)、交通银行、中国人保；【Q3新进/增持】聚焦业绩高增的电子、机械、有色(比亚迪持仓约46亿、三一重工、紫金矿业、洛阳钼业、恒玄科技、萤石网络、芯朋微)；【Q3减持】高位周期、地产链及部分化工(万华化学、山东黄金、招商蛇口部分组合调减)。",
        "strategy_style": "超长线价投+季度基本面调仓：60%仓位死锁红利大金融吃分红，40%仓位严格按三季报净利润增速做逆向调仓。"
    },
    {
        "tier": "3. 压舱与跟随盘 (中长线/考核受限)",
        "institution": "险资 / 保险资金 (传统/分红账户 + FVOCI高股息 + 鸿鹄私募)",
        "search_keywords": "鸿鹄志远(上海)私募证券投资基金有限公司,中国人寿保险股份有限公司,中国平安人寿保险股份有限公司,新华人寿保险股份有限公司",
        "scale_2025q4": "资金运用余额约 38.5 万亿，股票+基金约 5.82 万亿元",
        "scale_2026q2": "资金运用余额约 40.8 万亿，股票+基金 6.39 万亿元 (股票 4.10万亿 + 基金 2.29万亿)",
        "scale_2026q3": "资金运用总余额 41.63 万亿元；核心权益(股票+基金) 6.54 万亿元 (占比 16.3% 创历史新高)",
        "q3_net_flow": "Q3权益单季净增 +1435 亿元：其中【股票单季净流入 +1464 亿元(余额4.25万亿/占10.56%新高)】，【基金单季净流出 -29~30 亿元(余额2.29万亿)】。(对照：Q3债券单季猛增 >8000 亿元至20.73万亿)",
        "core_targets": "【增量主攻方向】赎回基金改为自己直投股票！通过FVOCI账户和鸿鹄志远私募持续锁仓高股息红利(国有大行、优质城商行、电力、煤炭、公用事业)；【科技赛道缩圈】上半年追涨科技，Q3科技回调时因偿付能力与季度利润考核约束迅速“缩圈聚焦”，砍掉纯概念股，仅留算力与半导体硬龙头。",
        "strategy_style": "有钱但绝不在股市倾巢而出(51.5%买债券)：红利股做FVOCI锁仓压舱，科技股上跟随政策但也存在明显的波段止盈与被动止损。"
    },
    {
        "tier": "4. 市场主战场 (科技股真正主导者)",
        "institution": "公募基金 (主动权益基金 + 被动行业/科创半导体ETF)",
        "search_keywords": "中际旭创,新易盛,长鑫科技,寒武纪,科创半导体ETF,半导体材料设备ETF",
        "scale_2025q4": "算力光模块与传统半导体设计/设备抱团期",
        "scale_2026q2": "上半年科技全线普涨追高，算力硬件仓位达极致",
        "scale_2026q3": "仅前四大硬科技重仓股公募合计持仓即达 4512.14 亿元，内部上演史诗级大腾挪",
        "q3_net_flow": "【爆买新存储】长鑫科技(688825)单季获959~1136家公募净买入 9.18~9.92 亿股(流入市值 543.28 亿元)！| 【逢高砍老算力】寒武纪单季砍仓 -888.09万股(-9.71%)，中际旭创主动口径减持 -1199.43万股(全口径-318.26万股/-1.48%)。",
        "core_targets": "【公募科技TOP4】1.中际旭创(总持仓1704.84亿/主动954亿，Q3逢高减持)；2.新易盛(总持仓1431.49亿/主动868亿，主动微减78.74万股/被动微增)；3.寒武纪(总持仓832.83亿/主动312亿，Q3减持888万股)；4.长鑫科技(7月底上市即空降前十，总持仓543.28亿/主动428亿)；【被踢出主动前十】兆易创新、中微公司、三环集团退出主动权益前十，但被动半导体ETF逆势买到安集科技等触及5%举牌线。",
        "strategy_style": "2026Q3科技股暴涨暴跌与极致内卷的真正推手：主动基金“砍老算力/旧白马、抽血543亿狂买长鑫科技”，与被动ETF机械扫货、险资缩圈、国新抄底形成同池互割对手盘！"
    },
]


def init_db():
    """初始化 SQLite 数据库表结构与初始基准数据"""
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
        # 覆盖：上证指数(1.000001)、深证成指(0.399001)、创业板指(0.399006)、科创50(1.000688)、北证50(0.899050)、沪深300(1.000300)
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

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 初始化 system_meta 默认键值
        default_meta = {
            "data_version": "1",
            "last_fetch_success_time": "尚未执行首次采集",
            "last_fetch_attempt_time": now_str,
            "last_fetch_status": "INIT",
            "last_fetch_source": "eastmoney",
            "latest_trade_date": "",
            "resonance_index": "0",
            "resonance_label": "等待首次同步落库",
        }
        for k, v in default_meta.items():
            cur.execute(
                "INSERT OR IGNORE INTO system_meta (key, value, updated_at) VALUES (?, ?, ?)",
                (k, v, now_str),
            )

        # 写入/更新 43只国家队 ETF 监控池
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
                item["is_core_9"], item["note"], now_str
            ))

        # 写入/更新 全梯队国家队季度持仓底牌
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
                q["q3_net_flow"], q["core_targets"], q["strategy_style"], now_str
            ))

        conn.commit()
        conn.close()


def get_meta_dict() -> dict:
    """从本地数据库读取全局元数据与最新数据获取时间"""
    conn = get_conn()
    rows = conn.execute("SELECT key, value, updated_at FROM system_meta").fetchall()
    conn.close()
    res = {r["key"]: r["value"] for r in rows}
    res["data_version"] = int(res.get("data_version") or 1)
    return res


def update_meta(updates: dict, bump_version: bool = False):
    """更新全局元数据，若 bump_version=True 则自增 data_version 通知前端自动刷新"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _db_lock:
        conn = get_conn()
        cur = conn.cursor()
        for k, v in updates.items():
            cur.execute(
                "INSERT INTO system_meta (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(k), str(v), now_str),
            )
        if bump_version:
            cur.execute(
                "UPDATE system_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT), updated_at = ? "
                "WHERE key = 'data_version'",
                (now_str,),
            )
        conn.commit()
        conn.close()


def create_daily_backup(force: bool = False) -> str:
    """创建数据库快照备份，保留最近 10 份快照"""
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

    # 清理超出10份的旧备份
    backups = sorted(glob.glob(os.path.join(BACKUP_DIR, "radar_backup_*.db")), reverse=True)
    for old_b in backups[10:]:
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
