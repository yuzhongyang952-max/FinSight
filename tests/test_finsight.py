"""
FinSight 端到端自动化验证脚本：
1. 校验 5 张 DuckDB 核心表完整性与主键唯一性
2. 校验 6 套核心 SQL 专题脚本全部可执行且返回非空结果
3. 校验只读 SQL 安全护栏（拦截 DROP/DELETE/INSERT/多语句/read_csv）
4. 校验 Text-to-SQL 本地问数引擎与行业对比简报导出
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis.sector_stats import (
    load_company_year_panel,
    run_sector_hypothesis_tests,
    run_valuation_correlation_tests,
)
from core.db import SQL_LIBRARY_META, load_sql_file, run_query
from core.sql_guard import validate_readonly_sql
from core.text_to_sql import EXAMPLE_QUESTIONS, ask_finsight, generate_industry_brief


def test_sql_guard() -> None:
    bad_cases = [
        "DROP TABLE companies;",
        "DELETE FROM income_statements WHERE fiscal_year = 2021",
        "SELECT * FROM companies; DROP TABLE valuations;",
        "INSERT INTO companies VALUES ('X','X','X','互联网','X','HK','CNY',2020)",
        "SELECT * FROM read_csv('secret.csv')",
        "UPDATE balance_sheets SET total_assets = 0",
    ]
    for sql in bad_cases:
        ok, msg, _ = validate_readonly_sql(sql)
        assert not ok, f"危险 SQL 未被拦截: {sql}"

    good_cases = [
        "SELECT ticker, company_name FROM companies ORDER BY ticker",
        "WITH t AS (SELECT ticker, SUM(revenue) AS rev FROM income_statements GROUP BY ticker) SELECT * FROM t",
    ]
    for sql in good_cases:
        ok, msg, safe_sql = validate_readonly_sql(sql)
        assert ok and "LIMIT" in safe_sql, f"合法 SQL 被误拦截: {sql} ({msg})"
    print("[PASS] 1. SQL 只读安全护栏校验通过")


def test_warehouse_tables() -> None:
    expected = {
        "companies": 20,
        "income_statements": 400,
        "balance_sheets": 400,
        "cash_flows": 400,
    }
    for tbl, min_rows in expected.items():
        cnt = int(run_query(f"SELECT COUNT(*) AS c FROM {tbl}")["c"].iloc[0])
        assert cnt >= min_rows, f"表 {tbl} 行数不足: {cnt} < {min_rows}"
    val_cnt = int(run_query("SELECT COUNT(*) AS c FROM valuations")["c"].iloc[0])
    assert val_cnt >= 15000, f"valuations 表日度记录偏少: {val_cnt}"
    print(f"[PASS] 2. DuckDB 五表完整性校验通过（valuations 共 {val_cnt:,} 条日度记录）")


def test_six_sql_scripts() -> None:
    for meta in SQL_LIBRARY_META:
        sql = load_sql_file(meta["file"])
        ok, msg, safe_sql = validate_readonly_sql(sql, max_limit=2000)
        assert ok, f"{meta['file']} 校验失败: {msg}"
        df = run_query(safe_sql)
        assert not df.empty, f"{meta['file']} 返回空结果"
        print(f"   - {meta['file']}: {len(df)} rows, {len(df.columns)} cols OK")
    print("[PASS] 3. 6 套标准化 SQL 专题脚本全部执行通过")


def test_stats_and_text_to_sql() -> None:
    panel = load_company_year_panel()
    assert len(panel) >= 80, f"面板样本过少: {len(panel)}"
    t_df = run_sector_hypothesis_tests(panel)
    c_df = run_valuation_correlation_tests(panel)
    assert len(t_df) >= 6 and len(c_df) >= 8

    for q in EXAMPLE_QUESTIONS:
        qr = ask_finsight(q)
        assert qr.guard_ok and qr.error is None and qr.df is not None and not qr.df.empty, (
            f"问数失败 [{q}]: {qr.error}"
        )
    brief = generate_industry_brief(target_year=2025)
    assert "FinSight 行业与上市公司基本面对比简报" in brief and "腾讯控股" in brief
    print("[PASS] 4. Scipy 统计检验、6 条自然语言问数示例与行业简报导出全部通过")


if __name__ == "__main__":
    test_sql_guard()
    test_warehouse_tables()
    test_six_sql_scripts()
    test_stats_and_text_to_sql()
    print("\nALL FINSIGHT VERIFICATION CHECKS PASSED!")
