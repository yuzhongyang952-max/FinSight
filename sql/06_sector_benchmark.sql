-- =============================================================================
-- 专题 06：消费 vs 互联网两大赛道核心基本面与估值中枢年度对比
-- SQL 考察点：五表综合聚合、赛道均值与中位数（MEDIAN）双口径对比
-- =============================================================================

WITH company_year AS (
    SELECT
        c.ticker,
        c.sector,
        i.fiscal_year,
        SUM(i.revenue) AS revenue,
        SUM(i.gross_profit) / NULLIF(SUM(i.revenue), 0) * 100 AS gross_margin_pct,
        SUM(i.net_income) / NULLIF(SUM(i.revenue), 0) * 100 AS net_margin_pct,
        SUM(i.rd_expense) / NULLIF(SUM(i.revenue), 0) * 100 AS rd_ratio_pct,
        SUM(i.selling_expense) / NULLIF(SUM(i.revenue), 0) * 100 AS selling_ratio_pct,
        CASE WHEN SUM(i.net_income) > 0
             THEN SUM(cf.operating_cash_flow) / SUM(i.net_income)
             ELSE NULL END AS ocf_to_ni_ratio,
        SUM(i.net_income) / NULLIF(AVG(bs.total_equity), 0) * 100 AS roe_pct
    FROM income_statements i
    INNER JOIN balance_sheets bs
        ON i.ticker = bs.ticker AND i.report_date = bs.report_date
    INNER JOIN cash_flows cf
        ON i.ticker = cf.ticker AND i.report_date = cf.report_date
    INNER JOIN companies c ON i.ticker = c.ticker
    GROUP BY c.ticker, c.sector, i.fiscal_year
    HAVING COUNT(*) = 4
),
val_year AS (
    SELECT
        ticker,
        EXTRACT(YEAR FROM trade_date)::INTEGER AS fiscal_year,
        MEDIAN(CASE WHEN pe_ttm > 0 AND pe_ttm < 200 THEN pe_ttm END) AS median_pe,
        MEDIAN(pb) AS median_pb
    FROM valuations
    GROUP BY ticker, EXTRACT(YEAR FROM trade_date)::INTEGER
)
SELECT
    cy.fiscal_year,
    cy.sector,
    COUNT(*) AS company_cnt,
    ROUND(AVG(cy.gross_margin_pct), 2) AS avg_gross_margin_pct,
    ROUND(MEDIAN(cy.gross_margin_pct), 2) AS median_gross_margin_pct,
    ROUND(AVG(cy.net_margin_pct), 2) AS avg_net_margin_pct,
    ROUND(AVG(cy.rd_ratio_pct), 2) AS avg_rd_ratio_pct,
    ROUND(AVG(cy.selling_ratio_pct), 2) AS avg_selling_ratio_pct,
    ROUND(MEDIAN(cy.ocf_to_ni_ratio), 2) AS median_ocf_to_ni,
    ROUND(AVG(cy.roe_pct), 2) AS avg_roe_pct,
    ROUND(MEDIAN(vy.median_pe), 2) AS sector_median_pe,
    ROUND(MEDIAN(vy.median_pb), 2) AS sector_median_pb
FROM company_year cy
LEFT JOIN val_year vy
    ON cy.ticker = vy.ticker AND cy.fiscal_year = vy.fiscal_year
GROUP BY cy.fiscal_year, cy.sector
ORDER BY cy.fiscal_year DESC, cy.sector;
