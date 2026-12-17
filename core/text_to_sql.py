"""
Text-to-SQL 自然语言问数引擎与行业简报生成器：
- 注入 5 张核心表 Schema + 业务指标口径词典（metrics_dict.json）+ Few-shot 示例
- 强制经过 sql_guard 只读安全校验
- LLM 模式支持 SQL 执行报错自动自愈重试（1 次 Self-Correction）
- 无 API Key 时自动启用本地意图解析 + 动态 SQL 组装，保证开箱即用
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import pandas as pd

from core.db import load_metrics_dict, run_query
from core.sql_guard import extract_sql_from_text, validate_readonly_sql


EXAMPLE_QUESTIONS: List[str] = [
    "对比腾讯控股、阿里巴巴、拼多多和美团近 5 年的营收与扣非净利增速趋势",
    "2025 年互联网和消费赛道中，哪些公司的杜邦 ROE 排名前 5？",
    "列出当前滚动 PE 处于近 5 年历史低估区（分位数 < 30%）的公司",
    "对比消费与互联网两大赛道近 5 年的毛利率、研发费用率、净现比和估值中枢",
    "2025 年哪些公司触发了现金流背离或应收/存货异常预警？",
    "查询贵州茅台、五粮液、农夫山泉、泡泡玛特近 5 年毛利率和净利率对比",
]


@dataclass
class QueryResult:
    question: str
    mode: str  # "LLM API" or "Local Rule Engine (Demo)"
    raw_sql: str
    validated_sql: str
    guard_ok: bool
    guard_message: str
    df: Optional[pd.DataFrame]
    chart_type: str  # "bar" | "line" | "scatter" | "table"
    insight: str
    error: Optional[str] = None
    repaired: bool = False


def build_system_prompt() -> str:
    """将数据库 Schema 与业务指标口径词典动态注入 System Prompt。"""
    md = load_metrics_dict()
    schema_lines = [
        "你是 FinSight 金融数据分析与行业研究 SQL 专家，精通 DuckDB SQL。",
        f"所有财务报表金额单位统一为：{md['currency_unit']}。",
        "\n【数据库 5 张核心表 Schema】",
    ]
    for tbl, info in md["tables"].items():
        schema_lines.append(f"\n表名: {tbl}（{info['description']}）")
        for col, desc in info["columns"].items():
            schema_lines.append(f"  - {col}: {desc}")

    schema_lines.append("\n【统一业务指标计算口径（必须严格遵守）】")
    for k, v in md["metrics"].items():
        schema_lines.append(f"  - {k}: {v}")

    schema_lines.append(
        """
【严格输出规则】
1. 只能生成单条 DuckDB 只读 SELECT 或 WITH ... SELECT 查询，严禁使用 INSERT/UPDATE/DELETE/DROP/ALTER 等任何写操作。
2. 严禁编造不存在的表名、列名或财务数字，所有结果必须来自数据库查询。
3. 比率类指标统一乘以 100 并保留 2 位小数（ROUND(..., 2)），除法务必使用 NULLIF(分母, 0) 防止除零。
4. 仅返回一个 JSON 对象，格式如下（不要附加多余解释）：
{
  "sql": "可执行 DuckDB SQL 语句",
  "chart_type": "bar 或 line 或 scatter 或 table",
  "analysis_focus": "一句话说明该 SQL 的分析逻辑"
}
"""
    )
    return "\n".join(schema_lines)


def _call_llm(
    messages: List[Dict[str, str]],
    api_key: str,
    base_url: str,
    model: str,
) -> str:
    from openai import OpenAI

    client = OpenAI(api_key=api_key, base_url=base_url, timeout=45.0)
    resp = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=0.1,
    )
    return resp.choices[0].message.content or ""


def _parse_llm_json(text: str) -> Tuple[str, str, str]:
    """解析 LLM 返回的 JSON，若非标准 JSON 则降级提取 SQL 代码块。"""
    cleaned = text.strip()
    json_match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if json_match:
        try:
            obj = json.loads(json_match.group(0))
            return (
                str(obj.get("sql", "")).strip(),
                str(obj.get("chart_type", "bar")).strip().lower(),
                str(obj.get("analysis_focus", "")).strip(),
            )
        except json.JSONDecodeError:
            pass
    return extract_sql_from_text(cleaned), "bar", ""


def _extract_mentioned_companies(question: str) -> List[str]:
    """从自然语言问题中识别提及的上市公司名称。"""
    df_c = run_query("SELECT ticker, company_name FROM companies")
    aliases = {
        "腾讯": "腾讯控股",
        "阿里": "阿里巴巴",
        "淘宝": "阿里巴巴",
        "拼多多": "拼多多",
        "美团": "美团",
        "京东": "京东集团",
        "网易": "网易",
        "百度": "百度集团",
        "快手": "快手",
        "哔哩哔哩": "哔哩哔哩",
        "b站": "哔哩哔哩",
        "B站": "哔哩哔哩",
        "携程": "携程集团",
        "茅台": "贵州茅台",
        "五粮液": "五粮液",
        "伊利": "伊利股份",
        "农夫山泉": "农夫山泉",
        "美的": "美的集团",
        "海尔": "海尔智家",
        "安踏": "安踏体育",
        "泡泡玛特": "泡泡玛特",
        "海天": "海天味业",
        "青啤": "青岛啤酒",
        "青岛啤酒": "青岛啤酒",
    }
    matched: List[str] = []
    q_low = question.lower()
    for name in df_c["company_name"].tolist():
        if name in question and name not in matched:
            matched.append(name)
    for alias, full_name in aliases.items():
        if alias.lower() in q_low and full_name not in matched:
            matched.append(full_name)
    return matched


def _extract_year(question: str) -> Optional[int]:
    m = re.search(r"(202[1-5])", question)
    return int(m.group(1)) if m else None


def _build_local_sql(question: str) -> Tuple[str, str, str]:
    """
    无 API Key 时的本地自然语言意图解析 + 动态 SQL 组装引擎。
    确保任何克隆仓库的用户都能完整体验“提问 → 生成规范 SQL → 校验 → 查库 → 绘图表”全链路。
    """
    companies = _extract_mentioned_companies(question)
    year = _extract_year(question)
    q = question.lower()

    comp_filter = ""
    if companies:
        quoted = ", ".join(f"'{c}'" for c in companies)
        comp_filter = f"AND c.company_name IN ({quoted})"

    sector_filter = ""
    if "互联网" in question and "消费" not in question:
        sector_filter = "AND c.sector = '互联网'"
    elif "消费" in question and "互联网" not in question:
        sector_filter = "AND c.sector = '消费'"

    # 1. 异常财务 / 现金流背离 / 应收存货预警
    if any(k in q for k in ["异常", "预警", "背离", "风险", "应收", "存货", "净现比"]):
        yr_cond = f"AND fiscal_year = {year}" if year else "AND fiscal_year >= 2024"
        sql = f"""
WITH annual_fin AS (
    SELECT c.ticker, c.company_name, c.sector, i.fiscal_year,
           SUM(i.revenue) AS revenue, SUM(i.net_income) AS net_income,
           SUM(cf.operating_cash_flow) AS ocf
    FROM income_statements i
    JOIN cash_flows cf ON i.ticker = cf.ticker AND i.report_date = cf.report_date
    JOIN companies c ON i.ticker = c.ticker
    WHERE 1=1 {comp_filter} {sector_filter}
    GROUP BY c.ticker, c.company_name, c.sector, i.fiscal_year
    HAVING COUNT(*) = 4
),
wc AS (
    SELECT ticker, EXTRACT(YEAR FROM report_date)::INT AS fiscal_year,
           accounts_receivable, inventory
    FROM balance_sheets WHERE EXTRACT(MONTH FROM report_date) = 12
),
base AS (
    SELECT a.*, w.accounts_receivable, w.inventory,
           LAG(a.revenue) OVER (PARTITION BY a.ticker ORDER BY a.fiscal_year) AS prev_rev,
           LAG(w.accounts_receivable) OVER (PARTITION BY a.ticker ORDER BY a.fiscal_year) AS prev_ar,
           LAG(w.inventory) OVER (PARTITION BY a.ticker ORDER BY a.fiscal_year) AS prev_inv
    FROM annual_fin a JOIN wc w ON a.ticker = w.ticker AND a.fiscal_year = w.fiscal_year
)
SELECT fiscal_year, sector, company_name,
       ROUND((revenue - prev_rev) / NULLIF(ABS(prev_rev), 0) * 100, 2) AS rev_yoy_pct,
       ROUND(ocf / NULLIF(net_income, 0), 2) AS ocf_to_ni_ratio,
       ROUND((accounts_receivable - prev_ar) / NULLIF(ABS(prev_ar), 0) * 100, 2) AS ar_yoy_pct,
       ROUND((inventory - prev_inv) / NULLIF(ABS(prev_inv), 0) * 100, 2) AS inv_yoy_pct,
       TRIM(BOTH '；' FROM
           CASE WHEN net_income > 0 AND ocf / NULLIF(net_income, 0) < 0.7 THEN '现金流背离；' ELSE '' END ||
           CASE WHEN prev_ar > 5 AND ((accounts_receivable - prev_ar)/NULLIF(prev_ar,0) - (revenue - prev_rev)/NULLIF(prev_rev,0)) > 0.15 THEN '应收异常扩张；' ELSE '' END ||
           CASE WHEN prev_inv > 5 AND ((inventory - prev_inv)/NULLIF(prev_inv,0) - (revenue - prev_rev)/NULLIF(prev_rev,0)) > 0.20 THEN '存货激增；' ELSE '' END ||
           CASE WHEN revenue < prev_rev OR net_income < 0 THEN '营收负增或亏损；' ELSE '' END
       ) AS risk_labels
FROM base
WHERE prev_rev IS NOT NULL {yr_cond}
  AND (
      (net_income > 0 AND ocf / NULLIF(net_income, 0) < 0.7)
      OR (prev_ar > 5 AND ((accounts_receivable - prev_ar)/NULLIF(prev_ar,0) - (revenue - prev_rev)/NULLIF(prev_rev,0)) > 0.15)
      OR (prev_inv > 5 AND ((inventory - prev_inv)/NULLIF(prev_inv,0) - (revenue - prev_rev)/NULLIF(prev_rev,0)) > 0.20)
      OR revenue < prev_rev OR net_income < 0
  )
ORDER BY fiscal_year DESC, ocf_to_ni_ratio ASC;
""".strip()
        return sql, "bar", "基于四表关联筛选现金流背离、应收/存货异常扩张与业绩承压公司。"

    # 2. 估值分位数 / PE / PB 低估筛选
    if any(k in q for k in ["估值", "分位", "低估", "高估", "pe", "pb", "市盈率", "市净率"]):
        pct_thresh = 100
        m_pct = re.search(r"(\d+)\s*%", question)
        if m_pct and ("<" in question or "低于" in question or "小于" in question or "低估" in question):
            pct_thresh = int(m_pct.group(1))
        elif "低估" in question:
            pct_thresh = 30
        sql = f"""
WITH v_rank AS (
    SELECT v.ticker, c.company_name, c.sector, v.trade_date, v.market_cap_cny, v.pe_ttm, v.pb,
           CASE WHEN v.pe_ttm > 0 THEN PERCENT_RANK() OVER (PARTITION BY v.ticker, (v.pe_ttm > 0) ORDER BY v.pe_ttm) * 100 END AS pe_pct_5y,
           PERCENT_RANK() OVER (PARTITION BY v.ticker ORDER BY v.pb) * 100 AS pb_pct_5y,
           MEDIAN(CASE WHEN v.pe_ttm > 0 THEN v.pe_ttm END) OVER (PARTITION BY v.ticker) AS pe_5y_median,
           ROW_NUMBER() OVER (PARTITION BY v.ticker ORDER BY v.trade_date DESC) AS rn
    FROM valuations v
    JOIN companies c ON v.ticker = c.ticker
    WHERE 1=1 {comp_filter} {sector_filter}
)
SELECT sector, company_name, trade_date AS latest_date,
       ROUND(market_cap_cny, 1) AS market_cap_cny,
       ROUND(pe_ttm, 2) AS latest_pe_ttm,
       ROUND(pe_5y_median, 2) AS pe_5y_median,
       ROUND(pe_pct_5y, 1) AS pe_percentile_5y,
       ROUND(pb, 2) AS latest_pb,
       ROUND(pb_pct_5y, 1) AS pb_percentile_5y
FROM v_rank
WHERE rn = 1 AND pe_pct_5y IS NOT NULL AND pe_pct_5y <= {pct_thresh}
ORDER BY pe_percentile_5y ASC;
""".strip()
        return sql, "bar", f"基于近 5 年日度估值测算最新 PE(TTM) 与 PB 历史分位数（阈值 <= {pct_thresh}%）。"

    # 3. 杜邦 ROE
    if any(k in q for k in ["roe", "杜邦", "净资产收益率"]):
        target_year = year or 2025
        limit_n = 5 if any(k in q for k in ["前 5", "前5", "top5", "top 5"]) else 20
        sql = f"""
WITH ai AS (
    SELECT ticker, fiscal_year, SUM(revenue) AS rev, SUM(net_income) AS ni
    FROM income_statements
    WHERE fiscal_year = {target_year}
    GROUP BY ticker, fiscal_year HAVING COUNT(*) = 4
),
bs AS (
    SELECT ticker, EXTRACT(YEAR FROM report_date)::INT AS fiscal_year,
           total_assets, total_equity,
           LAG(total_assets) OVER (PARTITION BY ticker ORDER BY report_date) AS prev_assets,
           LAG(total_equity) OVER (PARTITION BY ticker ORDER BY report_date) AS prev_equity
    FROM balance_sheets WHERE EXTRACT(MONTH FROM report_date) = 12
)
SELECT c.sector, c.company_name, ai.fiscal_year,
       ROUND(ai.ni / NULLIF(ai.rev, 0) * 100, 2) AS net_margin_pct,
       ROUND(ai.rev / NULLIF(COALESCE((bs.total_assets + bs.prev_assets)/2.0, bs.total_assets), 0), 3) AS asset_turnover,
       ROUND(COALESCE((bs.total_assets + bs.prev_assets)/2.0, bs.total_assets) / NULLIF(COALESCE((bs.total_equity + bs.prev_equity)/2.0, bs.total_equity), 0), 3) AS equity_multiplier,
       ROUND(ai.ni / NULLIF(COALESCE((bs.total_equity + bs.prev_equity)/2.0, bs.total_equity), 0) * 100, 2) AS dupont_roe_pct
FROM ai
JOIN bs ON ai.ticker = bs.ticker AND ai.fiscal_year = bs.fiscal_year
JOIN companies c ON ai.ticker = c.ticker
WHERE 1=1 {comp_filter} {sector_filter}
ORDER BY dupont_roe_pct DESC
LIMIT {limit_n};
""".strip()
        return sql, "bar", f"按杜邦三因子口径拆解 {target_year} 年 ROE 并排序。"

    # 4. 消费 vs 互联网两大赛道对比
    if "互联网" in question and "消费" in question and not companies:
        sql = """
WITH cy AS (
    SELECT c.ticker, c.sector, i.fiscal_year,
           SUM(i.gross_profit) / NULLIF(SUM(i.revenue), 0) * 100 AS gross_margin_pct,
           SUM(i.rd_expense) / NULLIF(SUM(i.revenue), 0) * 100 AS rd_ratio_pct,
           SUM(i.selling_expense) / NULLIF(SUM(i.revenue), 0) * 100 AS selling_ratio_pct,
           CASE WHEN SUM(i.net_income) > 0 THEN SUM(cf.operating_cash_flow) / SUM(i.net_income) END AS ocf_to_ni
    FROM income_statements i
    JOIN cash_flows cf ON i.ticker = cf.ticker AND i.report_date = cf.report_date
    JOIN companies c ON i.ticker = c.ticker
    GROUP BY c.ticker, c.sector, i.fiscal_year HAVING COUNT(*) = 4
),
vy AS (
    SELECT ticker, EXTRACT(YEAR FROM trade_date)::INT AS fiscal_year,
           MEDIAN(CASE WHEN pe_ttm > 0 AND pe_ttm < 200 THEN pe_ttm END) AS med_pe
    FROM valuations GROUP BY ticker, EXTRACT(YEAR FROM trade_date)::INT
)
SELECT cy.fiscal_year, cy.sector,
       ROUND(AVG(cy.gross_margin_pct), 2) AS avg_gross_margin_pct,
       ROUND(AVG(cy.rd_ratio_pct), 2) AS avg_rd_ratio_pct,
       ROUND(AVG(cy.selling_ratio_pct), 2) AS avg_selling_ratio_pct,
       ROUND(MEDIAN(cy.ocf_to_ni), 2) AS median_ocf_to_ni,
       ROUND(MEDIAN(vy.med_pe), 2) AS sector_median_pe
FROM cy LEFT JOIN vy ON cy.ticker = vy.ticker AND cy.fiscal_year = vy.fiscal_year
GROUP BY cy.fiscal_year, cy.sector
ORDER BY cy.fiscal_year ASC, cy.sector;
""".strip()
        return sql, "line", "按年度汇总对比消费与互联网两大赛道的毛利率、研发/销售费用率、净现比与估值中枢。"

    # 5. 研发 / 销售费用率排名
    if any(k in q for k in ["研发", "销售费用", "费用率"]):
        target_year = year or 2025
        order_col = "rd_ratio_pct" if "研发" in q else "selling_ratio_pct"
        sql = f"""
SELECT c.sector, c.company_name, i.fiscal_year,
       ROUND(SUM(i.revenue), 2) AS annual_revenue,
       ROUND(SUM(i.rd_expense) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS rd_ratio_pct,
       ROUND(SUM(i.selling_expense) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS selling_ratio_pct,
       ROUND(SUM(i.gross_profit) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS gross_margin_pct
FROM income_statements i
JOIN companies c ON i.ticker = c.ticker
WHERE i.fiscal_year = {target_year} {comp_filter} {sector_filter}
GROUP BY c.sector, c.company_name, i.fiscal_year
ORDER BY {order_col} DESC;
""".strip()
        return sql, "bar", f"汇总 {target_year} 年研发费用率、销售费用率与毛利率横向对比。"

    # 6. 毛利率 / 净利率对比（含指定公司）
    if any(k in q for k in ["毛利率", "净利率", "盈利能力"]):
        sql = f"""
SELECT i.fiscal_year, c.company_name, c.sector,
       ROUND(SUM(i.revenue), 2) AS annual_revenue,
       ROUND(SUM(i.gross_profit) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS gross_margin_pct,
       ROUND(SUM(i.net_income) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS net_margin_pct
FROM income_statements i
JOIN companies c ON i.ticker = c.ticker
WHERE 1=1 {comp_filter} {sector_filter}
GROUP BY i.fiscal_year, c.company_name, c.sector
ORDER BY i.fiscal_year ASC, gross_margin_pct DESC;
""".strip()
        return sql, "line", "按年度追踪目标公司的毛利率与净利率走势。"

    # 7. 默认：营收与扣非净利同比增速趋势
    sql = f"""
WITH ann AS (
    SELECT c.company_name, c.sector, i.fiscal_year,
           SUM(i.revenue) AS annual_revenue,
           SUM(i.non_gaap_net_income) AS annual_non_gaap_ni
    FROM income_statements i
    JOIN companies c ON i.ticker = c.ticker
    WHERE 1=1 {comp_filter} {sector_filter}
    GROUP BY c.company_name, c.sector, i.fiscal_year
    HAVING COUNT(*) = 4
),
g AS (
    SELECT *,
           LAG(annual_revenue) OVER (PARTITION BY company_name ORDER BY fiscal_year) AS prev_rev,
           LAG(annual_non_gaap_ni) OVER (PARTITION BY company_name ORDER BY fiscal_year) AS prev_ni
    FROM ann
)
SELECT fiscal_year, sector, company_name,
       ROUND(annual_revenue, 2) AS annual_revenue_cny,
       ROUND((annual_revenue - prev_rev) / NULLIF(ABS(prev_rev), 0) * 100, 2) AS revenue_yoy_pct,
       ROUND(annual_non_gaap_ni, 2) AS annual_non_gaap_ni_cny,
       ROUND((annual_non_gaap_ni - prev_ni) / NULLIF(ABS(prev_ni), 0) * 100, 2) AS non_gaap_yoy_pct
FROM g
WHERE prev_rev IS NOT NULL
ORDER BY fiscal_year ASC, revenue_yoy_pct DESC;
""".strip()
    return sql, "line", "按年度汇总目标公司的营业收入、扣非净利润及其同比增速趋势。"


def _summarize_dataframe(question: str, df: pd.DataFrame, focus: str) -> str:
    """基于真实查询结果自动生成简明业务洞察（绝不编造数字）。"""
    if df is None or df.empty:
        return "查询执行成功，但当前筛选条件下未命中记录，建议放宽年份或阈值条件。"

    n_rows = len(df)
    num_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and c != "fiscal_year"]
    lines = [f"**分析口径**：{focus or '按自然语言意图自动生成的 DuckDB 只读查询'}（共返回 **{n_rows}** 条记录）。"]

    if "company_name" in df.columns and num_cols:
        # 挑选最后一个业务核心指标做 Top/Bottom 速览
        key_col = next(
            (
                c
                for c in [
                    "dupont_roe_pct",
                    "pe_percentile_5y",
                    "revenue_yoy_pct",
                    "gross_margin_pct",
                    "rd_ratio_pct",
                    "ocf_to_ni_ratio",
                ]
                if c in df.columns
            ),
            num_cols[-1],
        )
        valid = df.dropna(subset=[key_col])
        if not valid.empty:
            top_row = valid.iloc[0]
            lines.append(
                f"- 排序首位：**{top_row['company_name']}**（`{key_col}` = **{top_row[key_col]}**）；"
                f"样本该指标均值 **{valid[key_col].mean():.2f}**、中位数 **{valid[key_col].median():.2f}**。"
            )
    elif "sector" in df.columns and num_cols:
        latest_yr = df["fiscal_year"].max() if "fiscal_year" in df.columns else None
        sub = df[df["fiscal_year"] == latest_yr] if latest_yr is not None else df
        for _, r in sub.iterrows():
            summary_pairs = "，".join(f"{c}={r[c]}" for c in num_cols[:4] if pd.notna(r[c]))
            prefix = f"{int(latest_yr)} 年 " if latest_yr is not None else ""
            lines.append(f"- **{prefix}{r['sector']}赛道**：{summary_pairs}。")

    return "\n".join(lines)


def ask_finsight(
    question: str,
    api_key: str = "",
    base_url: str = "https://api.deepseek.com",
    model: str = "deepseek-chat",
) -> QueryResult:
    """
    核心 Text-to-SQL 入口：
    1. 传入 API Key 时调用 OpenAI 兼容 LLM 生成 SQL，报错时自动携带错误信息自愈 1 次；
    2. 未传 API Key 时走本地意图路由引擎生成真实 DuckDB SQL；
    3. 两种模式均强制通过只读安全校验后查询 DuckDB。
    """
    use_llm = bool(api_key and api_key.strip())
    mode = f"LLM API ({model})" if use_llm else "本地意图解析引擎（免 API Key 演示模式）"
    repaired = False

    if use_llm:
        sys_prompt = build_system_prompt()
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": f"请为以下行业研究/财务分析问题生成 DuckDB SQL：\n{question}"},
        ]
        try:
            llm_out = _call_llm(messages, api_key.strip(), base_url.strip(), model.strip())
            raw_sql, chart_type, focus = _parse_llm_json(llm_out)
        except Exception as exc:
            return QueryResult(
                question=question,
                mode=mode,
                raw_sql="",
                validated_sql="",
                guard_ok=False,
                guard_message="LLM 调用失败",
                df=None,
                chart_type="table",
                insight="",
                error=f"大模型接口调用失败：{exc}",
            )
    else:
        raw_sql, chart_type, focus = _build_local_sql(question)

    guard_ok, guard_msg, safe_sql = validate_readonly_sql(raw_sql)
    if not guard_ok:
        return QueryResult(
            question=question,
            mode=mode,
            raw_sql=raw_sql,
            validated_sql="",
            guard_ok=False,
            guard_message=guard_msg,
            df=None,
            chart_type="table",
            insight="",
            error=guard_msg,
        )

    try:
        df = run_query(safe_sql)
    except Exception as sql_err:
        # LLM 模式下触发 1 次自动错误修复
        if use_llm:
            try:
                repair_messages = messages + [
                    {"role": "assistant", "content": raw_sql},
                    {
                        "role": "user",
                        "content": f"上述 SQL 在 DuckDB 执行报错：{sql_err}\n请修正字段名或语法并重新返回 JSON。",
                    },
                ]
                repaired_out = _call_llm(repair_messages, api_key.strip(), base_url.strip(), model.strip())
                raw_sql, chart_type, focus = _parse_llm_json(repaired_out)
                guard_ok, guard_msg, safe_sql = validate_readonly_sql(raw_sql)
                if not guard_ok:
                    return QueryResult(
                        question=question,
                        mode=mode,
                        raw_sql=raw_sql,
                        validated_sql="",
                        guard_ok=False,
                        guard_message=guard_msg,
                        df=None,
                        chart_type="table",
                        insight="",
                        error=guard_msg,
                        repaired=True,
                    )
                df = run_query(safe_sql)
                repaired = True
            except Exception as exc2:
                return QueryResult(
                    question=question,
                    mode=mode,
                    raw_sql=raw_sql,
                    validated_sql=safe_sql,
                    guard_ok=True,
                    guard_message=guard_msg,
                    df=None,
                    chart_type="table",
                    insight="",
                    error=f"SQL 执行失败（自动修复后仍失败）：{exc2}",
                    repaired=True,
                )
        else:
            return QueryResult(
                question=question,
                mode=mode,
                raw_sql=raw_sql,
                validated_sql=safe_sql,
                guard_ok=True,
                guard_message=guard_msg,
                df=None,
                chart_type="table",
                insight="",
                error=f"DuckDB 执行报错：{sql_err}",
            )

    insight = _summarize_dataframe(question, df, focus)
    return QueryResult(
        question=question,
        mode=mode,
        raw_sql=raw_sql,
        validated_sql=safe_sql,
        guard_ok=True,
        guard_message=guard_msg,
        df=df,
        chart_type=chart_type if chart_type in {"bar", "line", "scatter", "table"} else "bar",
        insight=insight,
        repaired=repaired,
    )


def generate_industry_brief(
    selected_companies: Optional[List[str]] = None,
    target_year: int = 2025,
) -> str:
    """基于 DuckDB 实时计算结果一键导出标准化 Markdown 公司/行业对比简报。"""
    comp_filter = ""
    scope_label = "全样本 20 家互联网与消费代表上市公司"
    if selected_companies:
        quoted = ", ".join(f"'{c}'" for c in selected_companies)
        comp_filter = f"AND c.company_name IN ({quoted})"
        scope_label = "、".join(selected_companies)

    df_summary = run_query(
        f"""
        WITH ai AS (
            SELECT ticker, fiscal_year,
                   SUM(revenue) AS rev,
                   SUM(gross_profit) AS gp,
                   SUM(rd_expense) AS rd,
                   SUM(selling_expense) AS sell,
                   SUM(net_income) AS ni,
                   SUM(non_gaap_net_income) AS non_gaap_ni
            FROM income_statements
            WHERE fiscal_year IN ({target_year - 1}, {target_year})
            GROUP BY ticker, fiscal_year HAVING COUNT(*) = 4
        ),
        curr AS (SELECT * FROM ai WHERE fiscal_year = {target_year}),
        prev AS (SELECT * FROM ai WHERE fiscal_year = {target_year - 1}),
        cf AS (
            SELECT ticker, SUM(operating_cash_flow) AS ocf, SUM(free_cash_flow) AS fcf
            FROM cash_flows WHERE EXTRACT(YEAR FROM report_date) = {target_year}
            GROUP BY ticker
        ),
        bs AS (
            SELECT ticker, AVG(total_equity) AS avg_eq
            FROM balance_sheets WHERE EXTRACT(YEAR FROM report_date) = {target_year}
            GROUP BY ticker
        ),
        val AS (
            SELECT ticker, pe_ttm, pb, market_cap_cny,
                   CASE WHEN pe_ttm > 0 THEN PERCENT_RANK() OVER (PARTITION BY ticker, (pe_ttm > 0) ORDER BY pe_ttm) * 100 END AS pe_pct,
                   ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY trade_date DESC) AS rn
            FROM valuations
        )
        SELECT c.sector AS 赛道,
               c.company_name AS 公司,
               ROUND(curr.rev, 1) AS "营收(亿)",
               ROUND((curr.rev - prev.rev) / NULLIF(ABS(prev.rev), 0) * 100, 1) AS "营收YoY(%)",
               ROUND(curr.gp / NULLIF(curr.rev, 0) * 100, 1) AS "毛利率(%)",
               ROUND(curr.rd / NULLIF(curr.rev, 0) * 100, 1) AS "研发费率(%)",
               ROUND(curr.ni / NULLIF(bs.avg_eq, 0) * 100, 1) AS "ROE(%)",
               ROUND(cf.ocf / NULLIF(curr.ni, 0), 2) AS "净现比",
               ROUND(v.pe_ttm, 1) AS "最新PE",
               ROUND(v.pe_pct, 1) AS "PE五年分位(%)"
        FROM curr
        LEFT JOIN prev ON curr.ticker = prev.ticker
        LEFT JOIN cf ON curr.ticker = cf.ticker
        LEFT JOIN bs ON curr.ticker = bs.ticker
        LEFT JOIN val v ON curr.ticker = v.ticker AND v.rn = 1
        JOIN companies c ON curr.ticker = c.ticker
        WHERE 1=1 {comp_filter}
        ORDER BY c.sector, "营收(亿)" DESC;
        """
    )

    lines = [
        f"# FinSight 行业与上市公司基本面对比简报（{target_year} 年度）",
        "",
        f"- **覆盖范围**：{scope_label}",
        "- **口径说明**：所有财务金额已统一折算为亿元人民币；PE 分位数基于近 5 年日度估值测算。",
        "",
        "## 一、核心财务与估值对比表",
        "",
    ]

    if df_summary.empty:
        lines.append("当前筛选条件下暂无完整年度数据。")
        return "\n".join(lines)

    # Markdown 表格
    headers = list(df_summary.columns)
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("| " + " | ".join(["---"] * len(headers)) + " |")
    for _, row in df_summary.iterrows():
        vals = ["-" if pd.isna(row[h]) else str(row[h]) for h in headers]
        lines.append("| " + " | ".join(vals) + " |")

    lines.append("")
    lines.append("## 二、赛道结构性观察")
    lines.append("")
    for sector, grp in df_summary.groupby("赛道"):
        lines.append(
            f"- **{sector}赛道（{len(grp)} 家）**："
            f"平均毛利率 **{grp['毛利率(%)'].mean():.1f}%**，"
            f"平均研发费用率 **{grp['研发费率(%)'].mean():.1f}%**，"
            f"平均 ROE **{grp['ROE(%)'].mean():.1f}%**，"
            f"净现比中位数 **{grp['净现比'].median():.2f}**，"
            f"最新 PE 中位数 **{grp['最新PE'].dropna().median():.1f}x**。"
        )

    low_val = df_summary.dropna(subset=["PE五年分位(%)"]).query("`PE五年分位(%)` < 30")
    lines.append("")
    lines.append("## 三、估值分位与现金流关注点")
    lines.append("")
    if not low_val.empty:
        names = "、".join(
            f"{r['公司']}（PE {r['最新PE']}x，分位 {r['PE五年分位(%)']}%）"
            for _, r in low_val.iterrows()
        )
        lines.append(f"- **处于近 5 年低估区（PE 分位 < 30%）**：{names}。")
    else:
        lines.append("- 当前所选样本中暂无 PE 低于历史 30% 分位的公司。")

    weak_cf = df_summary.dropna(subset=["净现比"]).query("`净现比` < 0.7")
    if not weak_cf.empty:
        w_names = "、".join(f"{r['公司']}（净现比 {r['净现比']}）" for _, r in weak_cf.iterrows())
        lines.append(f"- **现金流转化偏弱提醒（净现比 < 0.7）**：{w_names}，建议进一步排查应收账款与营运资金占用。")
    else:
        lines.append("- 所选样本整体利润含金量良好，未发现净现比低于 0.7 的现金流背离样本。")

    lines.append("")
    lines.append("> *本简报由 FinSight 基于 DuckDB 多表财务库自动计算生成，仅用于行业研究与数据分析演示，不构成投资建议。*")
    return "\n".join(lines)
