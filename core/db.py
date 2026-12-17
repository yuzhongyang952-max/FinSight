"""
核心数据库访问模块：只读连接 DuckDB，加载 Schema 与 SQL 专题脚本。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

import duckdb
import pandas as pd


ROOT_DIR = Path(__file__).resolve().parent.parent
DB_PATH = ROOT_DIR / "data" / "finsight.duckdb"
SQL_DIR = ROOT_DIR / "sql"
METRICS_DICT_PATH = ROOT_DIR / "config" / "metrics_dict.json"


SQL_LIBRARY_META: List[Dict[str, str]] = [
    {
        "id": "01_dupont_roe",
        "file": "01_dupont_roe.sql",
        "title": "01. 杜邦 ROE 三因子拆解与赛道排名",
        "skills": "多表 JOIN + 年度聚合 CTE + LAG() 平均资产/净资产 + RANK()",
        "desc": "将 ROE 拆解为销售净利率、总资产周转率与权益乘数，透视消费高净利与互联网高周转/杠杆差异。",
    },
    {
        "id": "02_growth_yoy_qoq",
        "file": "02_growth_yoy_qoq.sql",
        "title": "02. 营收与扣非净利同环比增速（YoY / QoQ）与 TTM",
        "skills": "LAG(col, 1/4) 同环比 + ROWS BETWEEN 3 PRECEDING 滚动 TTM",
        "desc": "追踪各季度营收及扣非/Non-GAAP净利润同比、环比增速及滚动 4 季度 TTM 规模趋势。",
    },
    {
        "id": "03_expense_ratio_ranking",
        "file": "03_expense_ratio_ranking.sql",
        "title": "03. 毛利率、研发与销售费用率横向排名",
        "skills": "DENSE_RANK() + AVG() OVER() 同赛道超额偏离测算",
        "desc": "对比研发投入强度与营销投放效率，识别“技术研发驱动型”与“品牌营销驱动型”公司。",
    },
    {
        "id": "04_valuation_percentile",
        "file": "04_valuation_percentile.sql",
        "title": "04. 滚动 PE(TTM) 与 PB 近 5 年历史分位数",
        "skills": "PERCENT_RANK() + MEDIAN() OVER() + ROW_NUMBER() 最新估值状态",
        "desc": "基于近 5 年日度估值序列计算当前 PE/PB 历史分位与估值中枢，自动划分低估/合理/高估区间。",
    },
    {
        "id": "05_financial_anomalies",
        "file": "05_financial_anomalies.sql",
        "title": "05. 财务异常预警筛选（现金流背离 / 应收存货异动）",
        "skills": "四表关联 + 多维度风险打分 + 动态拼接风险标签",
        "desc": "自动扫描净现比 < 0.7、应收增速超营收 15pct、存货增速超营收 20pct 或业绩承压信号。",
    },
    {
        "id": "06_sector_benchmark",
        "file": "06_sector_benchmark.sql",
        "title": "06. 消费 vs 互联网两大赛道核心指标中枢对比",
        "skills": "五表综合聚合 + 均值/中位数双口径对照",
        "desc": "逐年对照两大赛道毛利率、净现比、费用率、ROE 及 PE/PB 估值中枢演变。",
    },
]


def get_connection(read_only: bool = True) -> duckdb.DuckDBPyConnection:
    if not DB_PATH.exists() and read_only:
        raise FileNotFoundError(
            f"未找到数据库文件 {DB_PATH}，请先运行 `python etl/build_warehouse.py` 构建数仓。"
        )
    return duckdb.connect(str(DB_PATH), read_only=read_only)


def run_query(sql: str) -> pd.DataFrame:
    with get_connection(read_only=True) as con:
        return con.execute(sql).df()


def load_sql_file(filename: str) -> str:
    path = SQL_DIR / filename
    return path.read_text(encoding="utf-8")


def load_metrics_dict() -> dict:
    return json.loads(METRICS_DICT_PATH.read_text(encoding="utf-8"))
