-- =============================================================================
-- 专题 03：毛利率、研发费用率与销售费用率赛道横向排名
-- SQL 考察点：年度汇总、窗口函数 DENSE_RANK() / AVG() OVER() 计算同赛道超额偏离
-- =============================================================================

WITH annual_ratios AS (
    SELECT
        c.ticker,
        c.company_name,
        c.sector,
        c.sub_sector,
        i.fiscal_year,
        ROUND(SUM(i.revenue), 2) AS annual_revenue,
        ROUND(SUM(i.gross_profit) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS gross_margin_pct,
        ROUND(SUM(i.rd_expense) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS rd_ratio_pct,
        ROUND(SUM(i.selling_expense) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS selling_ratio_pct,
        ROUND(SUM(i.admin_expense) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS admin_ratio_pct,
        ROUND(SUM(i.operating_income) / NULLIF(SUM(i.revenue), 0) * 100, 2) AS op_margin_pct
    FROM income_statements i
    INNER JOIN companies c ON i.ticker = c.ticker
    GROUP BY c.ticker, c.company_name, c.sector, c.sub_sector, i.fiscal_year
    HAVING COUNT(*) = 4
)
SELECT
    fiscal_year,
    sector,
    ticker,
    company_name,
    sub_sector,
    annual_revenue,
    gross_margin_pct,
    ROUND(gross_margin_pct - AVG(gross_margin_pct) OVER (PARTITION BY fiscal_year, sector), 2) AS gm_vs_sector_avg,
    rd_ratio_pct,
    DENSE_RANK() OVER (PARTITION BY fiscal_year, sector ORDER BY rd_ratio_pct DESC) AS rd_rank_in_sector,
    selling_ratio_pct,
    DENSE_RANK() OVER (PARTITION BY fiscal_year, sector ORDER BY selling_ratio_pct DESC) AS selling_rank_in_sector,
    op_margin_pct
FROM annual_ratios
ORDER BY fiscal_year DESC, sector, rd_rank_in_sector;
