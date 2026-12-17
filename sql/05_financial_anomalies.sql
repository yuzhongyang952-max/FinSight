-- =============================================================================
-- 专题 05：财务异常预警筛选（现金流背离 / 应收异常扩张 / 存货激增 / 连续降速）
-- SQL 考察点：四表关联（companies + income + balance + cash_flow）、
--            多条件风险打分与结构化预警标签生成
-- =============================================================================

WITH annual_fin AS (
    SELECT
        c.ticker,
        c.company_name,
        c.sector,
        i.fiscal_year,
        SUM(i.revenue) AS revenue,
        SUM(i.net_income) AS net_income,
        SUM(cf.operating_cash_flow) AS ocf,
        SUM(cf.free_cash_flow) AS fcf
    FROM income_statements i
    INNER JOIN cash_flows cf
        ON i.ticker = cf.ticker AND i.report_date = cf.report_date
    INNER JOIN companies c ON i.ticker = c.ticker
    GROUP BY c.ticker, c.company_name, c.sector, i.fiscal_year
    HAVING COUNT(*) = 4
),
year_end_working_cap AS (
    SELECT
        ticker,
        EXTRACT(YEAR FROM report_date)::INTEGER AS fiscal_year,
        accounts_receivable,
        inventory,
        total_assets,
        total_liabilities
    FROM balance_sheets
    WHERE EXTRACT(MONTH FROM report_date) = 12
),
joined AS (
    SELECT
        af.*,
        wc.accounts_receivable,
        wc.inventory,
        wc.total_liabilities / NULLIF(wc.total_assets, 0) * 100 AS debt_to_asset_pct,
        LAG(af.revenue) OVER (PARTITION BY af.ticker ORDER BY af.fiscal_year) AS prev_revenue,
        LAG(wc.accounts_receivable) OVER (PARTITION BY af.ticker ORDER BY af.fiscal_year) AS prev_ar,
        LAG(wc.inventory) OVER (PARTITION BY af.ticker ORDER BY af.fiscal_year) AS prev_inv
    FROM annual_fin af
    INNER JOIN year_end_working_cap wc
        ON af.ticker = wc.ticker AND af.fiscal_year = wc.fiscal_year
),
scored AS (
    SELECT
        fiscal_year,
        sector,
        ticker,
        company_name,
        ROUND(revenue, 2) AS revenue_cny,
        ROUND((revenue - prev_revenue) / NULLIF(ABS(prev_revenue), 0) * 100, 2) AS rev_yoy_pct,
        ROUND(net_income, 2) AS net_income_cny,
        ROUND(ocf, 2) AS ocf_cny,
        ROUND(ocf / NULLIF(net_income, 0), 2) AS ocf_to_ni_ratio,
        ROUND((accounts_receivable - prev_ar) / NULLIF(ABS(prev_ar), 0) * 100, 2) AS ar_yoy_pct,
        ROUND((inventory - prev_inv) / NULLIF(ABS(prev_inv), 0) * 100, 2) AS inv_yoy_pct,
        ROUND(debt_to_asset_pct, 1) AS debt_to_asset_pct,
        -- 风险规则 1：盈利但净现比 < 0.70（利润含金量不足 / 现金流背离）
        CASE WHEN net_income > 0 AND (ocf / NULLIF(net_income, 0)) < 0.70 THEN 1 ELSE 0 END AS flag_cash_divergence,
        -- 风险规则 2：应收账款增速高于营收增速 15 个百分点以上（放宽账期冲收入风险）
        CASE
            WHEN prev_ar > 5
             AND ((accounts_receivable - prev_ar) / NULLIF(ABS(prev_ar), 0) * 100)
                 - ((revenue - prev_revenue) / NULLIF(ABS(prev_revenue), 0) * 100) > 15
            THEN 1 ELSE 0
        END AS flag_ar_surge,
        -- 风险规则 3：存货增速高于营收增速 20 个百分点以上（库存积压风险）
        CASE
            WHEN prev_inv > 5
             AND ((inventory - prev_inv) / NULLIF(ABS(prev_inv), 0) * 100)
                 - ((revenue - prev_revenue) / NULLIF(ABS(prev_revenue), 0) * 100) > 20
            THEN 1 ELSE 0
        END AS flag_inv_surge,
        -- 风险规则 4：年度营收负增长或净利润亏损
        CASE WHEN revenue < prev_revenue OR net_income < 0 THEN 1 ELSE 0 END AS flag_growth_stress
    FROM joined
    WHERE prev_revenue IS NOT NULL
)
SELECT
    fiscal_year,
    sector,
    ticker,
    company_name,
    rev_yoy_pct,
    ocf_to_ni_ratio,
    ar_yoy_pct,
    inv_yoy_pct,
    debt_to_asset_pct,
    (flag_cash_divergence + flag_ar_surge + flag_inv_surge + flag_growth_stress) AS risk_flag_count,
    TRIM(BOTH '；' FROM
        CASE WHEN flag_cash_divergence = 1 THEN '现金流背离(净现比<0.7)；' ELSE '' END ||
        CASE WHEN flag_ar_surge = 1 THEN '应收增速显著高于营收；' ELSE '' END ||
        CASE WHEN flag_inv_surge = 1 THEN '存货增速显著高于营收；' ELSE '' END ||
        CASE WHEN flag_growth_stress = 1 THEN '营收负增或净利润亏损；' ELSE '' END
    ) AS risk_labels
FROM scored
WHERE (flag_cash_divergence + flag_ar_surge + flag_inv_surge + flag_growth_stress) > 0
ORDER BY fiscal_year DESC, risk_flag_count DESC, sector, ticker;
