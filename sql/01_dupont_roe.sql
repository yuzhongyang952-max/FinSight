-- =============================================================================
-- 专题 01：杜邦 ROE 三因子拆解（年度口径）
-- 核心公式：ROE = 销售净利率 × 总资产周转率 × 权益乘数
-- SQL 考察点：多表 JOIN、年度聚合 CTE、窗口函数 LAG() 计算期初期末平均资产/净资产
-- =============================================================================

WITH annual_income AS (
    SELECT
        ticker,
        fiscal_year,
        SUM(revenue) AS annual_revenue,
        SUM(net_income) AS annual_net_income,
        SUM(non_gaap_net_income) AS annual_non_gaap_ni,
        COUNT(*) AS quarter_cnt
    FROM income_statements
    GROUP BY ticker, fiscal_year
    HAVING COUNT(*) = 4
),
year_end_bs AS (
    SELECT
        ticker,
        EXTRACT(YEAR FROM report_date)::INTEGER AS fiscal_year,
        total_assets,
        total_equity,
        LAG(total_assets) OVER (PARTITION BY ticker ORDER BY report_date) AS prev_total_assets,
        LAG(total_equity) OVER (PARTITION BY ticker ORDER BY report_date) AS prev_total_equity
    FROM balance_sheets
    WHERE EXTRACT(MONTH FROM report_date) = 12
),
dupont_base AS (
    SELECT
        c.ticker,
        c.company_name,
        c.sector,
        c.sub_sector,
        ai.fiscal_year,
        ROUND(ai.annual_revenue, 2) AS annual_revenue_cny,
        ROUND(ai.annual_net_income, 2) AS annual_net_income_cny,
        COALESCE((bs.total_assets + bs.prev_total_assets) / 2.0, bs.total_assets) AS avg_total_assets,
        COALESCE((bs.total_equity + bs.prev_total_equity) / 2.0, bs.total_equity) AS avg_total_equity
    FROM annual_income ai
    INNER JOIN year_end_bs bs
        ON ai.ticker = bs.ticker AND ai.fiscal_year = bs.fiscal_year
    INNER JOIN companies c
        ON ai.ticker = c.ticker
)
SELECT
    fiscal_year,
    sector,
    ticker,
    company_name,
    sub_sector,
    annual_revenue_cny,
    annual_net_income_cny,
    ROUND(annual_net_income_cny / NULLIF(annual_revenue_cny, 0) * 100, 2) AS net_margin_pct,
    ROUND(annual_revenue_cny / NULLIF(avg_total_assets, 0), 3) AS asset_turnover,
    ROUND(avg_total_assets / NULLIF(avg_total_equity, 0), 3) AS equity_multiplier,
    ROUND(
        (annual_net_income_cny / NULLIF(annual_revenue_cny, 0))
        * (annual_revenue_cny / NULLIF(avg_total_assets, 0))
        * (avg_total_assets / NULLIF(avg_total_equity, 0)) * 100,
        2
    ) AS dupont_roe_pct,
    RANK() OVER (
        PARTITION BY fiscal_year, sector
        ORDER BY (annual_net_income_cny / NULLIF(avg_total_equity, 0)) DESC
    ) AS sector_roe_rank
FROM dupont_base
ORDER BY fiscal_year DESC, sector, sector_roe_rank;
