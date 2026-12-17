"""
只读 SQL 安全校验器：
防止 LLM 生成的 SQL 出现写库、删表、多语句注入或系统文件读取风险。
"""
from __future__ import annotations

import re
from typing import Tuple

import sqlparse


FORBIDDEN_KEYWORDS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "REPLACE",
    "TRUNCATE",
    "ATTACH",
    "DETACH",
    "COPY",
    "EXPORT",
    "IMPORT",
    "PRAGMA",
    "CALL",
    "EXEC",
    "EXECUTE",
    "GRANT",
    "REVOKE",
    "LOAD",
    "INSTALL",
    "VACUUM",
    "SET",
}

FORBIDDEN_FUNCTIONS = (
    "read_csv",
    "read_parquet",
    "read_json",
    "read_text",
    "read_blob",
    "glob(",
    "httpfs",
)


def extract_sql_from_text(raw_text: str) -> str:
    """从 LLM 输出中提取纯 SQL 代码块。"""
    text = raw_text.strip()
    fence_match = re.search(r"```(?:sql)?\s*(.*?)```", text, flags=re.IGNORECASE | re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()
    return text


def validate_readonly_sql(sql: str, max_limit: int = 500) -> Tuple[bool, str, str]:
    """
    校验 SQL 是否为合法的单条只读 SELECT/WITH 查询。
    返回: (is_valid, message, normalized_sql)
    """
    cleaned = extract_sql_from_text(sql).strip()
    if not cleaned:
        return False, "SQL 语句为空。", ""

    # 去除尾部多余分号后检查多语句
    cleaned_no_trailing = cleaned.rstrip(";").strip()
    statements = [s for s in sqlparse.split(cleaned_no_trailing) if s.strip()]
    if len(statements) != 1:
        return False, "安全校验未通过：仅允许执行单条 SELECT/WITH 查询，禁止多语句执行。", ""

    stmt = statements[0].strip()

    # 去除注释后检查首词与关键字
    stripped_no_comments = sqlparse.format(stmt, strip_comments=True).strip()
    if not stripped_no_comments:
        return False, "SQL 仅包含注释，无有效查询。", ""

    first_token = re.split(r"\s+", stripped_no_comments, maxsplit=1)[0].upper()
    if first_token not in {"SELECT", "WITH"}:
        return False, f"安全校验未通过：仅允许 SELECT / WITH 只读查询，检测到非法语句头 '{first_token}'。", ""

    # 剔除单引号字符串字面量后再扫危险关键词，防止字段值误报
    without_strings = re.sub(r"'[^']*'", "''", stripped_no_comments)
    tokens = set(re.findall(r"\b[A-Z_]+\b", without_strings.upper()))
    hit_forbidden = sorted(tokens.intersection(FORBIDDEN_KEYWORDS))
    if hit_forbidden:
        return False, f"安全校验未通过：检测到禁止的写操作/系统关键字 {', '.join(hit_forbidden)}。", ""

    lower_sql = without_strings.lower()
    for fn in FORBIDDEN_FUNCTIONS:
        if fn in lower_sql:
            return False, f"安全校验未通过：禁止在问数查询中调用外部文件函数 '{fn}'。", ""

    # 自动补充安全 LIMIT 上限，避免前端渲染超大结果集卡顿
    final_sql = stmt
    if not re.search(r"\bLIMIT\s+\d+\b", without_strings, flags=re.IGNORECASE):
        final_sql = f"{stmt}\nLIMIT {max_limit}"

    return True, "只读安全校验通过（单条 SELECT/WITH 查询）", final_sql
