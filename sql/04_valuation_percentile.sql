-- =============================================================================
-- 专题 04：滚动 PE(TTM) 与 PB 历史 5 年分位数测算
-- SQL 考察点：PERCENT_RANK()、QUALIFY / ROW_NUMBER() 取最新交易日估值状态、
--            MEDIAN() / QUANTILE_CONT() 计算历史估值中枢
-- =============================================================================

WITH valid_val AS (
    SELECT
        v.ticker,
        c.company_name,
        c.sector,
        c.sub_sector,
        v.trade_date,
        v.adj_close,
        v.market_cap_cny,
        v.pe_ttm,
        v.pb,
        v.ps_ttm,
        CASE
            WHEN v.pe_ttm > 0 THEN
                PERCENT_RANK() OVER (
                    PARTITION BY v.ticker, (v.pe_ttm > 0)
                    ORDER BY v.pe_ttm
                ) * 100
            ELSE NULL
        END AS pe_hist_pct,
        PERCENT_RANK() OVER (
            PARTITION BY v.ticker
            ORDER BY v.pb
        ) * 100 AS pb_hist_pct,
        MEDIAN(CASE WHEN v.pe_ttm > 0 THEN v.pe_ttm END) OVER (PARTITION BY v.ticker) AS pe_5y_median,
        MEDIAN(v.pb) OVER (PARTITION BY v.ticker) AS pb_5y_median,
        ROW_NUMBER() OVER (PARTITION BY v.ticker ORDER BY v.trade_date DESC) AS rn
    FROM valuations v
    INNER JOIN companies c ON v.ticker = c.ticker
)
SELECT
    sector,
    ticker,
    company_name,
    sub_sector,
    trade_date AS latest_date,
    ROUND(market_cap_cny, 1) AS market_cap_cny,
    ROUND(pe_ttm, 2) AS latest_pe_ttm,
    ROUND(pe_5y_median, 2) AS pe_5y_median,
    ROUND(pe_hist_pct, 1) AS pe_percentile_5y,
    ROUND(pb, 2) AS latest_pb,
    ROUND(pb_5y_median, 2) AS pb_5y_median,
    ROUND(pb_hist_pct, 1) AS pb_percentile_5y,
    ROUND(ps_ttm, 2) AS latest_ps_ttm,
    CASE
        WHEN pe_hist_pct IS NULL THEN '盈利波动/亏损'
        WHEN pe_hist_pct < 25 THEN '历史低估区 (<25%)'
        WHEN pe_hist_pct <= 75 THEN '历史合理区 (25%-75%)'
        ELSE '历史高估区 (>75%)'
    END AS valuation_zone
FROM valid_val
WHERE rn = 1
ORDER BY sector, pe_percentile_5y ASC NULLS LAST;
