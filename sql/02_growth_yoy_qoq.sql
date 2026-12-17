-- =============================================================================
-- 专题 02：营收与扣非净利润同环比增速（YoY / QoQ）与 TTM 滚动趋势
-- SQL 考察点：CTE、窗口函数 LAG(col, 1) 环比、LAG(col, 4) 同比、
--            ROWS BETWEEN 3 PRECEDING AND CURRENT ROW 滚动 4 季度 TTM 汇总
-- =============================================================================

WITH quarterly_base AS (
    SELECT
        c.ticker,
        c.company_name,
        c.sector,
        i.report_date,
        i.fiscal_period,
        i.fiscal_year,
        i.fiscal_quarter,
        i.revenue,
        i.net_income,
        i.non_gaap_net_income,
        LAG(i.revenue, 1) OVER (PARTITION BY i.ticker ORDER BY i.report_date) AS prev_q_revenue,
        LAG(i.revenue, 4) OVER (PARTITION BY i.ticker ORDER BY i.report_date) AS prev_y_revenue,
        LAG(i.non_gaap_net_income, 1) OVER (PARTITION BY i.ticker ORDER BY i.report_date) AS prev_q_non_gaap,
        LAG(i.non_gaap_net_income, 4) OVER (PARTITION BY i.ticker ORDER BY i.report_date) AS prev_y_non_gaap,
        SUM(i.revenue) OVER (
            PARTITION BY i.ticker
            ORDER BY i.report_date
            ROWS BETWEEN 3 PRECEDING AND CURRENT ROW
        ) AS revenue_ttm,
        SUM(i.non_gaap_net_income) OVER (
            PARTITION BY i.ticker
            ORDER BY i.report_date
            ROWS BETWEEN 3 PRECEDING AND CURRENT ROW
        ) AS non_gaap_ni_ttm
    FROM income_statements i
    INNER JOIN companies c ON i.ticker = c.ticker
)
SELECT
    ticker,
    company_name,
    sector,
    fiscal_period,
    report_date,
    ROUND(revenue, 2) AS revenue_cny,
    ROUND((revenue - prev_y_revenue) / NULLIF(ABS(prev_y_revenue), 0) * 100, 2) AS revenue_yoy_pct,
    ROUND((revenue - prev_q_revenue) / NULLIF(ABS(prev_q_revenue), 0) * 100, 2) AS revenue_qoq_pct,
    ROUND(non_gaap_net_income, 2) AS non_gaap_ni_cny,
    ROUND((non_gaap_net_income - prev_y_non_gaap) / NULLIF(ABS(prev_y_non_gaap), 0) * 100, 2) AS non_gaap_yoy_pct,
    ROUND((non_gaap_net_income - prev_q_non_gaap) / NULLIF(ABS(prev_q_non_gaap), 0) * 100, 2) AS non_gaap_qoq_pct,
    ROUND(revenue_ttm, 2) AS revenue_ttm_cny,
    ROUND(non_gaap_ni_ttm, 2) AS non_gaap_ni_ttm_cny
FROM quarterly_base
WHERE fiscal_year >= 2022
ORDER BY report_date DESC, sector, revenue_yoy_pct DESC;
