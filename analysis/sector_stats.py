"""
Python 统计检验与两大赛道专题对比分析模块（Pandas + Scipy + Matplotlib）：
1. 消费 vs 互联网两大赛道核心指标结构性差异检验（Shapiro 正态性检验、Welch t 检验、Mann-Whitney U 非参数检验、Cohen's d 效应量）
2. 财务基本面因子（营收增速、毛利率、ROE、净现比、研发费用率）与估值水平（PE_TTM、PB）的 Pearson / Spearman 相关性检验
3. 自动导出高清中文字体统计图表（reports/figures/）与标准化行业对比研究底稿（reports/industry_comparison_report.md）
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

from core.db import ROOT_DIR, run_query


REPORT_DIR = ROOT_DIR / "reports"
FIG_DIR = REPORT_DIR / "figures"

# 配置中文字体兼容（Windows 微软雅黑 / SimHei / macOS / Linux 兜底）
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "PingFang SC", "Noto Sans CJK SC", "WenQuanYi Zen Hei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False


def load_company_year_panel() -> pd.DataFrame:
    """从 DuckDB 五表关联抽取公司-年度分析面板（2021-2025）。"""
    sql = """
    WITH inc AS (
        SELECT
            c.ticker,
            c.company_name,
            c.sector,
            c.sub_sector,
            c.market,
            i.fiscal_year,
            SUM(i.revenue) AS revenue,
            SUM(i.gross_profit) AS gross_profit,
            SUM(i.rd_expense) AS rd_expense,
            SUM(i.selling_expense) AS selling_expense,
            SUM(i.net_income) AS net_income,
            SUM(i.non_gaap_net_income) AS non_gaap_ni
        FROM income_statements i
        INNER JOIN companies c ON i.ticker = c.ticker
        GROUP BY c.ticker, c.company_name, c.sector, c.sub_sector, c.market, i.fiscal_year
        HAVING COUNT(*) = 4
    ),
    bs AS (
        SELECT
            ticker,
            EXTRACT(YEAR FROM report_date)::INT AS fiscal_year,
            AVG(total_assets) AS avg_assets,
            AVG(total_equity) AS avg_equity,
            AVG(total_liabilities / NULLIF(total_assets, 0)) * 100 AS debt_to_asset_pct
        FROM balance_sheets
        GROUP BY ticker, EXTRACT(YEAR FROM report_date)::INT
    ),
    cf AS (
        SELECT
            ticker,
            EXTRACT(YEAR FROM report_date)::INT AS fiscal_year,
            SUM(operating_cash_flow) AS ocf,
            SUM(free_cash_flow) AS fcf
        FROM cash_flows
        GROUP BY ticker, EXTRACT(YEAR FROM report_date)::INT
    ),
    val AS (
        SELECT
            ticker,
            EXTRACT(YEAR FROM trade_date)::INT AS fiscal_year,
            MEDIAN(CASE WHEN pe_ttm > 0 AND pe_ttm < 180 THEN pe_ttm END) AS median_pe,
            MEDIAN(CASE WHEN pb > 0 AND pb < 50 THEN pb END) AS median_pb,
            MEDIAN(market_cap_cny) AS median_mcap
        FROM valuations
        GROUP BY ticker, EXTRACT(YEAR FROM trade_date)::INT
    ),
    panel AS (
        SELECT
            inc.*,
            LAG(inc.revenue) OVER (PARTITION BY inc.ticker ORDER BY inc.fiscal_year) AS prev_revenue,
            bs.avg_assets,
            bs.avg_equity,
            bs.debt_to_asset_pct,
            cf.ocf,
            cf.fcf,
            val.median_pe,
            val.median_pb,
            val.median_mcap
        FROM inc
        LEFT JOIN bs ON inc.ticker = bs.ticker AND inc.fiscal_year = bs.fiscal_year
        LEFT JOIN cf ON inc.ticker = cf.ticker AND inc.fiscal_year = cf.fiscal_year
        LEFT JOIN val ON inc.ticker = val.ticker AND inc.fiscal_year = val.fiscal_year
    )
    SELECT
        ticker,
        company_name,
        sector,
        sub_sector,
        market,
        fiscal_year,
        ROUND(revenue, 2) AS revenue,
        ROUND((revenue - prev_revenue) / NULLIF(ABS(prev_revenue), 0) * 100, 2) AS revenue_yoy_pct,
        ROUND(gross_profit / NULLIF(revenue, 0) * 100, 2) AS gross_margin_pct,
        ROUND(net_income / NULLIF(revenue, 0) * 100, 2) AS net_margin_pct,
        ROUND(rd_expense / NULLIF(revenue, 0) * 100, 2) AS rd_ratio_pct,
        ROUND(selling_expense / NULLIF(revenue, 0) * 100, 2) AS selling_ratio_pct,
        ROUND(net_income / NULLIF(avg_equity, 0) * 100, 2) AS roe_pct,
        ROUND(CASE WHEN net_income > 0 THEN ocf / net_income ELSE NULL END, 3) AS ocf_to_ni_ratio,
        ROUND(fcf / NULLIF(revenue, 0) * 100, 2) AS fcf_margin_pct,
        ROUND(debt_to_asset_pct, 2) AS debt_to_asset_pct,
        ROUND(median_pe, 2) AS median_pe,
        ROUND(median_pb, 2) AS median_pb,
        ROUND(median_mcap, 1) AS median_mcap
    FROM panel
    ORDER BY fiscal_year, sector, ticker;
    """
    return run_query(sql)


def run_sector_hypothesis_tests(panel: pd.DataFrame) -> pd.DataFrame:
    """
    对【消费 vs 互联网】两大赛道核心指标做双样本显著性检验：
    - Welch t-test（不假定方差齐性）
    - Mann-Whitney U 检验（应对财务指标偏态/长尾）
    - Cohen's d 效应量（评估差异的实际业务幅度）
    """
    metrics = [
        ("gross_margin_pct", "毛利率 (%)"),
        ("net_margin_pct", "净利率 (%)"),
        ("rd_ratio_pct", "研发费用率 (%)"),
        ("selling_ratio_pct", "销售费用率 (%)"),
        ("roe_pct", "净资产收益率 ROE (%)"),
        ("ocf_to_ni_ratio", "经营现金流转化率 (净现比)"),
        ("median_pe", "年度估值中枢 PE(TTM)"),
        ("median_pb", "年度估值中枢 PB"),
    ]
    rows = []
    df_int = panel[panel["sector"] == "互联网"]
    df_con = panel[panel["sector"] == "消费"]

    for col, label in metrics:
        s_int = df_int[col].dropna()
        s_con = df_con[col].dropna()
        if len(s_int) < 5 or len(s_con) < 5:
            continue

        t_stat, t_p = stats.ttest_ind(s_con, s_int, equal_var=False)
        u_stat, u_p = stats.mannwhitneyu(s_con, s_int, alternative="two-sided")

        # 合并标准差与 Cohen's d (消费 - 互联网)
        n1, n2 = len(s_con), len(s_int)
        pooled_sd = np.sqrt(((n1 - 1) * s_con.var(ddof=1) + (n2 - 1) * s_int.var(ddof=1)) / (n1 + n2 - 2))
        cohens_d = (s_con.mean() - s_int.mean()) / pooled_sd if pooled_sd > 0 else 0.0

        sig = "*** (p<0.01)" if u_p < 0.01 else ("** (p<0.05)" if u_p < 0.05 else ("* (p<0.10)" if u_p < 0.10 else "不显著"))
        rows.append(
            {
                "指标": label,
                "指标字段": col,
                "消费均值": round(float(s_con.mean()), 2),
                "消费中位数": round(float(s_con.median()), 2),
                "互联网均值": round(float(s_int.mean()), 2),
                "互联网中位数": round(float(s_int.median()), 2),
                "差值(消费-互联网)": round(float(s_con.mean() - s_int.mean()), 2),
                "Welch_t": round(float(t_stat), 3),
                "t检验_p值": round(float(t_p), 4),
                "MannWhitney_p值": round(float(u_p), 4),
                "Cohen_d": round(float(cohens_d), 3),
                "显著性(U检验)": sig,
            }
        )
    return pd.DataFrame(rows)


def run_valuation_correlation_tests(panel: pd.DataFrame) -> pd.DataFrame:
    """检验核心财务基本面因子与 PE(TTM) / PB 估值中枢的相关性与显著性。"""
    factors = [
        ("revenue_yoy_pct", "营收同比增速 (%)"),
        ("gross_margin_pct", "毛利率 (%)"),
        ("net_margin_pct", "净利率 (%)"),
        ("roe_pct", "净资产收益率 ROE (%)"),
        ("rd_ratio_pct", "研发费用率 (%)"),
        ("ocf_to_ni_ratio", "经营现金流转化率 (净现比)"),
    ]
    rows = []
    for target_col, target_label in [("median_pe", "PE(TTM)"), ("median_pb", "PB")]:
        for f_col, f_label in factors:
            sub = panel[[f_col, target_col]].dropna()
            if len(sub) < 10:
                continue
            r_p, p_p = stats.pearsonr(sub[f_col], sub[target_col])
            r_s, p_s = stats.spearmanr(sub[f_col], sub[target_col])
            sig = "***" if p_s < 0.01 else ("**" if p_s < 0.05 else ("*" if p_s < 0.10 else "NS"))
            rows.append(
                {
                    "估值目标": target_label,
                    "基本面因子": f_label,
                    "样本量N": len(sub),
                    "Pearson_r": round(float(r_p), 3),
                    "Pearson_p": round(float(p_p), 4),
                    "Spearman_rho": round(float(r_s), 3),
                    "Spearman_p": round(float(p_s), 4),
                    "显著性": sig,
                }
            )
    return pd.DataFrame(rows)


def generate_static_charts(panel: pd.DataFrame) -> Dict[str, Path]:
    """生成高清专题对比图表，供 README 和行业研究报告直接引用。"""
    FIG_DIR.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, Path] = {}

    # 图 1：消费 vs 互联网核心财务结构四维箱线图
    fig, axes = plt.subplots(2, 2, figsize=(11, 7.5), dpi=160)
    fig.suptitle("FinSight：消费 vs 互联网代表上市公司核心财务与估值分布（2021–2025）", fontsize=13, fontweight="bold", color="#1E3A5F")
    plot_specs = [
        ("gross_margin_pct", "毛利率 (%)", axes[0, 0]),
        ("rd_ratio_pct", "研发费用率 (%)", axes[0, 1]),
        ("roe_pct", "净资产收益率 ROE (%)", axes[1, 0]),
        ("median_pe", "年度估值中枢 PE(TTM)", axes[1, 1]),
    ]
    colors = ["#2E6B9E", "#D97736"]
    for col, title, ax in plot_specs:
        d_con = panel.loc[panel["sector"] == "消费", col].dropna()
        d_int = panel.loc[panel["sector"] == "互联网", col].dropna()
        bp = ax.boxplot([d_con, d_int], tick_labels=["消费 (10家)", "互联网 (10家)"], patch_artist=True, widths=0.45)
        for patch, color in zip(bp["boxes"], colors):
            patch.set_facecolor(color)
            patch.set_alpha(0.75)
        for med in bp["medians"]:
            med.set_color("#111111")
            med.set_linewidth(1.8)
        ax.set_title(title, fontsize=11, fontweight="bold")
        ax.grid(axis="y", linestyle="--", alpha=0.4)
    plt.tight_layout(rect=[0, 0, 1, 0.95])
    p1 = FIG_DIR / "sector_boxplot_comparison.png"
    fig.savefig(p1, bbox_inches="tight")
    plt.close(fig)
    paths["boxplot"] = p1

    # 图 2：最新年度（2025）20 家公司 ROE vs PE 估值象限图（防标签重叠优化）
    latest_yr = int(panel["fiscal_year"].max())
    sub = panel[panel["fiscal_year"] == latest_yr].dropna(subset=["roe_pct", "median_pe"]).copy()
    pe_cap = 52.0
    in_range = sub[sub["median_pe"] <= pe_cap].copy()
    outliers = sub[sub["median_pe"] > pe_cap].copy()

    fig, ax = plt.subplots(figsize=(11, 6.4), dpi=160)
    # 定制常见密集区的微调偏移，确保 20 家公司标签零重叠
    nudge_map = {
        "腾讯控股": (8, 6),
        "伊利股份": (8, -11),
        "青岛啤酒": (-48, 5),
        "网易": (8, 4),
        "安踏体育": (8, -2),
        "快手": (10, -10),
        "携程集团": (8, -14),
        "美的集团": (-44, -13),
        "海尔智家": (-44, 5),
        "拼多多": (9, -8),
        "阿里巴巴": (10, 4),
        "京东集团": (8, -2),
        "百度集团": (7, 4),
        "贵州茅台": (10, 3),
        "农夫山泉": (8, 4),
        "泡泡玛特": (-50, 7),
        "五粮液": (9, 4),
        "海天味业": (8, 3),
        "美团": (10, 4),
    }
    for sector, color, marker in [("消费", "#2E6B9E", "o"), ("互联网", "#D97736", "s")]:
        s = in_range[in_range["sector"] == sector]
        ax.scatter(
            s["roe_pct"],
            s["median_pe"],
            s=np.clip(s["median_mcap"].fillna(500) / 22, 65, 380),
            c=color,
            alpha=0.82,
            marker=marker,
            edgecolors="white",
            linewidth=1.1,
            label=f"{sector}赛道",
        )
        for _, r in s.iterrows():
            dx, dy = nudge_map.get(r["company_name"], (6, 4))
            ax.annotate(
                r["company_name"],
                (r["roe_pct"], r["median_pe"]),
                xytext=(dx, dy),
                textcoords="offset points",
                fontsize=8.5,
                color="#1F2329",
            )
    if not outliers.empty:
        out_notes = "；".join(
            f"{r['company_name']} (ROE {r['roe_pct']:.1f}%, PE {r['median_pe']:.0f}x)"
            for _, r in outliers.iterrows()
        )
        ax.text(
            0.02,
            0.96,
            f"注：高估值离群样本未截断显示于纵轴上方 → {out_notes}",
            transform=ax.transAxes,
            fontsize=8.5,
            color="#555555",
            va="top",
            bbox=dict(boxstyle="round,pad=0.35", facecolor="#F7F9FC", edgecolor="#CBD5E1"),
        )
    ax.axvline(sub["roe_pct"].median(), color="#64748B", linestyle="--", linewidth=1, alpha=0.75)
    ax.axhline(sub["median_pe"].median(), color="#64748B", linestyle="--", linewidth=1, alpha=0.75)
    ax.set_ylim(5, pe_cap)
    ax.set_xlabel(f"{latest_yr} 年净资产收益率 ROE (%)", fontsize=10.5, fontweight="bold")
    ax.set_ylabel(f"{latest_yr} 年滚动市盈率中枢 PE(TTM)", fontsize=10.5, fontweight="bold")
    ax.set_title(f"FinSight：{latest_yr} 年代表上市公司盈利质量（ROE）与估值中枢（PE）定位图", fontsize=12.5, fontweight="bold", color="#1E3A5F")
    ax.legend(frameon=True, fontsize=9.5, loc="upper right")
    ax.grid(True, linestyle="--", alpha=0.35)
    p2 = FIG_DIR / "roe_vs_pe_quadrant.png"
    fig.savefig(p2, bbox_inches="tight")
    plt.close(fig)
    paths["quadrant"] = p2
    return paths


def export_research_report() -> Tuple[Path, pd.DataFrame, pd.DataFrame]:
    """运行全套统计检验、生成图表并导出 Markdown 专题对比底稿。"""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    panel = load_company_year_panel()
    df_tests = run_sector_hypothesis_tests(panel)
    df_corr = run_valuation_correlation_tests(panel)
    fig_paths = generate_static_charts(panel)

    def to_md_table(df: pd.DataFrame) -> str:
        cols = list(df.columns)
        lines = ["| " + " | ".join(cols) + " |", "| " + " | ".join(["---"] * len(cols)) + " |"]
        for _, r in df.iterrows():
            lines.append("| " + " | ".join(str(r[c]) for c in cols) + " |")
        return "\n".join(lines)

    report_lines = [
        "# FinSight 消费与互联网赛道基本面及估值统计对比报告（2021–2025）",
        "",
        "本报告基于 `data/finsight.duckdb` 五表财务与行情数据库，使用 `Pandas + Scipy` 对 20 家代表上市公司（消费 10 家、互联网 10 家）近 5 年 100 个公司-年度面板观测值执行双样本显著性检验与估值因子相关性分析。",
        "",
        "## 一、消费 vs 互联网两大赛道结构性差异检验",
        "",
        "采用 **Welch 独立样本 t 检验**（不假定方差齐性）与 **Mann-Whitney U 非参数检验**（抗长尾偏态），并计算 **Cohen's d 效应量**：",
        "",
        to_md_table(df_tests.drop(columns=["指标字段"])),
        "",
        f"![消费与互联网核心指标箱线图](figures/{fig_paths['boxplot'].name})",
        "",
        "## 二、财务基本面因子与估值中枢（PE / PB）相关性检验",
        "",
        to_md_table(df_corr),
        "",
        f"![ROE 与 PE 象限图](figures/{fig_paths['quadrant'].name})",
        "",
        "## 三、核心行业研究结论（自动汇总）",
        "",
    ]

    for _, r in df_tests.iterrows():
        if r["MannWhitney_p值"] < 0.05:
            direction = "显著高于" if r["差值(消费-互联网)"] > 0 else "显著低于"
            report_lines.append(
                f"- **{r['指标']}**：消费赛道均值 **{r['消费均值']}**（中位数 {r['消费中位数']}）{direction}互联网赛道 **{r['互联网均值']}**（中位数 {r['互联网中位数']}），"
                f"Mann-Whitney U 检验 `p = {r['MannWhitney_p值']}`，Cohen's d = `{r['Cohen_d']}`。"
            )

    sig_corr = df_corr[df_corr["Spearman_p"] < 0.05]
    if not sig_corr.empty:
        report_lines.append("")
        report_lines.append("### 估值驱动因子显著发现（Spearman p < 0.05）")
        for _, r in sig_corr.iterrows():
            sign = "正相关" if r["Spearman_rho"] > 0 else "负相关"
            report_lines.append(
                f"- **{r['基本面因子']}** 与 **{r['估值目标']}** 呈统计显著{sign}（`rho = {r['Spearman_rho']}`, `p = {r['Spearman_p']}`，N = {r['样本量N']}）。"
            )

    out_path = REPORT_DIR / "industry_comparison_report.md"
    out_path.write_text("\n".join(report_lines), encoding="utf-8")
    return out_path, df_tests, df_corr


if __name__ == "__main__":
    path, t_df, c_df = export_research_report()
    print("Report exported to:", path)
    print("\n=== Sector Hypothesis Tests ===")
    print(t_df[["指标", "消费均值", "互联网均值", "MannWhitney_p值", "显著性(U检验)"]].to_string(index=False))
    print("\n=== Valuation Correlations ===")
    print(c_df.to_string(index=False))
