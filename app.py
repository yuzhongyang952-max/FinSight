"""
FinSight：上市公司财报与行业研究 SQL 智能分析平台
运行方式：streamlit run app.py
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st
from dotenv import load_dotenv

from analysis.sector_stats import (
    load_company_year_panel,
    run_sector_hypothesis_tests,
    run_valuation_correlation_tests,
)
from core.charts import build_auto_echarts_option, render_echarts
from core.db import (
    DB_PATH,
    SQL_LIBRARY_META,
    load_metrics_dict,
    load_sql_file,
    run_query,
)
from core.sql_guard import validate_readonly_sql
from core.text_to_sql import (
    EXAMPLE_QUESTIONS,
    ask_finsight,
    build_system_prompt,
    generate_industry_brief,
)

load_dotenv()

st.set_page_config(
    page_title="FinSight｜上市公司财报与行研 SQL 智能分析平台",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# 简洁清爽的商务蓝灰定制样式
st.markdown(
    """
    <style>
      .main-header {
        background: linear-gradient(135deg, #1E3A5F 0%, #2E6B9E 100%);
        padding: 1.15rem 1.5rem;
        border-radius: 10px;
        color: #ffffff;
        margin-bottom: 1rem;
      }
      .main-header h2 { margin: 0 0 0.25rem 0; font-size: 1.55rem; color: #ffffff; }
      .main-header p { margin: 0; font-size: 0.92rem; opacity: 0.92; }
      .kpi-box {
        background: #F7F9FC;
        border: 1px solid #E2E8F0;
        border-left: 4px solid #2E6B9E;
        border-radius: 8px;
        padding: 0.8rem 1rem;
      }
      .kpi-label { font-size: 0.82rem; color: #556270; margin-bottom: 0.2rem; }
      .kpi-val { font-size: 1.45rem; font-weight: 700; color: #1E3A5F; }
      .kpi-sub { font-size: 0.78rem; color: #6B7280; margin-top: 0.15rem; }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_data(ttl=600)
def cached_query(sql: str) -> pd.DataFrame:
    return run_query(sql)


@st.cache_data(ttl=600)
def cached_panel() -> pd.DataFrame:
    return load_company_year_panel()


def main() -> None:
    if not DB_PATH.exists():
        st.error("未检测到 DuckDB 数据库文件 `data/finsight.duckdb`，请先运行 `python etl/build_warehouse.py`。")
        st.stop()

    # ======================== 侧边栏：全局筛选与 AI 配置 ========================
    with st.sidebar:
        st.markdown("### 📊 FinSight 控制台")
        st.caption("DuckDB 五表财务数仓 · 20 家互联网/消费代表公司（2021–2025）")

        sector_choice = st.selectbox("赛道筛选", ["全部赛道", "互联网", "消费"], index=0)
        target_year = st.selectbox("核心对比年度", [2025, 2024, 2023, 2022, 2021], index=0)

        st.divider()
        st.markdown("#### 🤖 Text-to-SQL 大模型配置")
        provider = st.selectbox(
            "推理引擎",
            ["免 Key 本地规则引擎（演示模式）", "DeepSeek API", "通义千问 (DashScope)", "OpenAI / 自定义兼容接口"],
        )

        api_key = ""
        base_url = "https://api.deepseek.com"
        model_name = "deepseek-chat"

        if provider != "免 Key 本地规则引擎（演示模式）":
            if provider == "DeepSeek API":
                default_url = "https://api.deepseek.com"
                default_model = "deepseek-chat"
                env_key = os.getenv("DEEPSEEK_API_KEY", "")
            elif provider == "通义千问 (DashScope)":
                default_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
                default_model = "qwen-plus"
                env_key = os.getenv("DASHSCOPE_API_KEY", "")
            else:
                default_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
                default_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
                env_key = os.getenv("OPENAI_API_KEY", "")

            api_key = st.text_input("API Key", value=env_key, type="password", placeholder="留空自动退回本地演示模式")
            base_url = st.text_input("Base URL", value=default_url)
            model_name = st.text_input("模型名称", value=default_model)

        st.success("🔒 只读 SQL 安全护栏：仅允许单条 SELECT/WITH 查询")

        with st.expander("📦 查看 5 张 DuckDB 核心表行数"):
            stats_df = cached_query(
                """
                SELECT 'companies' AS table_name, COUNT(*) AS row_cnt FROM companies
                UNION ALL SELECT 'income_statements', COUNT(*) FROM income_statements
                UNION ALL SELECT 'balance_sheets', COUNT(*) FROM balance_sheets
                UNION ALL SELECT 'cash_flows', COUNT(*) FROM cash_flows
                UNION ALL SELECT 'valuations', COUNT(*) FROM valuations
                """
            )
            st.dataframe(stats_df, width="stretch", hide_index=True)

    # ======================== 顶部横幅 ========================
    st.markdown(
        """
        <div class="main-header">
          <h2>FinSight｜上市公司财报与行业研究 SQL 智能分析平台</h2>
          <p>DuckDB 多表财务数仓（5 张关联表） · 6 套标准化财务/估值 SQL 专题 · Scipy 统计学检验 · Text-to-SQL 自然语言问数</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    panel = cached_panel()
    df_val = cached_query(load_sql_file("04_valuation_percentile.sql"))
    df_anom = cached_query(load_sql_file("05_financial_anomalies.sql"))

    # 顶栏 4 个核心 KPI
    yr_panel = panel[panel["fiscal_year"] == target_year]
    if sector_choice != "全部赛道":
        yr_panel = yr_panel[yr_panel["sector"] == sector_choice]

    con_gm = panel[(panel["fiscal_year"] == target_year) & (panel["sector"] == "消费")]["gross_margin_pct"].mean()
    int_gm = panel[(panel["fiscal_year"] == target_year) & (panel["sector"] == "互联网")]["gross_margin_pct"].mean()
    low_val_cnt = int((df_val["pe_percentile_5y"].dropna() < 25).sum())
    latest_anom_cnt = int((df_anom["fiscal_year"] == target_year).sum())

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.markdown(
            f'<div class="kpi-box"><div class="kpi-label">{target_year} 年覆盖公司与总营收</div>'
            f'<div class="kpi-val">{yr_panel["revenue"].sum():,.0f} 亿元</div>'
            f'<div class="kpi-sub">样本数 {len(yr_panel)} 家 · 统一人民币亿元口径</div></div>',
            unsafe_allow_html=True,
        )
    with k2:
        st.markdown(
            f'<div class="kpi-box"><div class="kpi-label">{target_year} 年消费 vs 互联网毛利率</div>'
            f'<div class="kpi-val">{con_gm:.1f}% vs {int_gm:.1f}%</div>'
            f'<div class="kpi-sub">跨赛道盈利结构对比（年度均值）</div></div>',
            unsafe_allow_html=True,
        )
    with k3:
        st.markdown(
            f'<div class="kpi-box"><div class="kpi-label">PE 处于近 5 年低估区 (&lt;25%)</div>'
            f'<div class="kpi-val">{low_val_cnt} / 20 家</div>'
            f'<div class="kpi-sub">基于近 5 年日度 PE(TTM) 滚动分位数</div></div>',
            unsafe_allow_html=True,
        )
    with k4:
        st.markdown(
            f'<div class="kpi-box"><div class="kpi-label">{target_year} 年触发财务预警公司</div>'
            f'<div class="kpi-val">{latest_anom_cnt} 家</div>'
            f'<div class="kpi-sub">净现比背离 / 应收存货异常 / 营收承压</div></div>',
            unsafe_allow_html=True,
        )

    st.write("")
    tab1, tab2, tab3, tab4 = st.tabs(
        [
            "📈 经营与估值总览看板",
            "🗄️ SQL 指标库与工作台",
            "📐 统计检验与赛道对比",
            "🤖 AI 自然语言问数 & 简报",
        ]
    )

    # =========================================================================
    # TAB 1: 经营与估值总览看板（ECharts）
    # =========================================================================
    with tab1:
        col_l, col_r = st.columns([1.05, 0.95])

        # 1. 杜邦 ROE 拆解柱状图
        with col_l:
            df_dupont = cached_query(load_sql_file("01_dupont_roe.sql"))
            d_yr = df_dupont[df_dupont["fiscal_year"] == target_year]
            if sector_choice != "全部赛道":
                d_yr = d_yr[d_yr["sector"] == sector_choice]
            d_yr = d_yr.sort_values("dupont_roe_pct", ascending=False)

            opt_roe = {
                "title": {"text": f"{target_year} 年杜邦 ROE 与销售净利率横向对比", "textStyle": {"fontSize": 14, "color": "#1E3A5F"}},
                "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
                "legend": {"top": 28},
                "grid": {"left": "5%", "right": "4%", "top": 68, "bottom": 58, "containLabel": True},
                "xAxis": {"type": "category", "data": d_yr["company_name"].tolist(), "axisLabel": {"rotate": 32, "fontSize": 11}},
                "yAxis": {"type": "value", "name": "%", "splitLine": {"lineStyle": {"type": "dashed"}}},
                "series": [
                    {
                        "name": "杜邦 ROE (%)",
                        "type": "bar",
                        "itemStyle": {"color": "#2E6B9E", "borderRadius": [3, 3, 0, 0]},
                        "data": d_yr["dupont_roe_pct"].round(2).tolist(),
                    },
                    {
                        "name": "销售净利率 (%)",
                        "type": "bar",
                        "itemStyle": {"color": "#D97736", "borderRadius": [3, 3, 0, 0]},
                        "data": d_yr["net_margin_pct"].round(2).tolist(),
                    },
                ],
            }
            render_echarts(opt_roe, height=390)

        # 2. 近 5 年 PE 历史分位数水平条形图
        with col_r:
            v_show = df_val.dropna(subset=["pe_percentile_5y"]).copy()
            if sector_choice != "全部赛道":
                v_show = v_show[v_show["sector"] == sector_choice]
            v_show = v_show.sort_values("pe_percentile_5y", ascending=True)

            bar_items = []
            for pct in v_show["pe_percentile_5y"].tolist():
                color = "#2A9D8F" if pct < 25 else ("#2E6B9E" if pct <= 75 else "#E76F51")
                bar_items.append({"value": round(float(pct), 1), "itemStyle": {"color": color, "borderRadius": [0, 4, 4, 0]}})

            opt_val = {
                "title": {"text": "最新滚动 PE(TTM) 近 5 年历史分位数（绿=低估 / 红=高估）", "textStyle": {"fontSize": 14, "color": "#1E3A5F"}},
                "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
                "grid": {"left": "5%", "right": "8%", "top": 46, "bottom": 24, "containLabel": True},
                "xAxis": {"type": "value", "min": 0, "max": 100, "name": "分位(%)", "splitLine": {"lineStyle": {"type": "dashed"}}},
                "yAxis": {"type": "category", "data": v_show["company_name"].tolist(), "axisLabel": {"fontSize": 11}},
                "series": [
                    {
                        "name": "PE 5年分位数(%)",
                        "type": "bar",
                        "barMaxWidth": 18,
                        "label": {"show": True, "position": "right", "formatter": "{c}%", "fontSize": 10},
                        "data": bar_items,
                    }
                ],
            }
            render_echarts(opt_val, height=390)

        st.divider()
        # 3. 多公司季度营收同比增速折线趋势
        all_names = sorted(panel["company_name"].unique().tolist())
        default_picks = [n for n in ["腾讯控股", "阿里巴巴", "拼多多", "美团", "贵州茅台"] if n in all_names]
        picked = st.multiselect("选择公司对比季度营收同比增速（YoY %）", all_names, default=default_picks)
        if picked:
            df_growth = cached_query(load_sql_file("02_growth_yoy_qoq.sql"))
            g_sub = df_growth[df_growth["company_name"].isin(picked)].sort_values("report_date")
            periods = sorted(g_sub["fiscal_period"].unique().tolist())
            series_list = []
            for name in picked:
                grp = g_sub[g_sub["company_name"] == name]
                pmap = dict(zip(grp["fiscal_period"], grp["revenue_yoy_pct"]))
                series_list.append(
                    {
                        "name": name,
                        "type": "line",
                        "smooth": True,
                        "symbolSize": 6,
                        "data": [None if pd.isna(pmap.get(p)) else round(float(pmap.get(p)), 2) for p in periods],
                    }
                )
            opt_trend = {
                "title": {"text": "单季营业收入同比增速趋势（2022Q1–2025Q4）", "textStyle": {"fontSize": 14, "color": "#1E3A5F"}},
                "tooltip": {"trigger": "axis"},
                "legend": {"top": 28, "type": "scroll"},
                "grid": {"left": "5%", "right": "4%", "top": 68, "bottom": 36, "containLabel": True},
                "xAxis": {"type": "category", "data": periods},
                "yAxis": {"type": "value", "name": "YoY (%)", "splitLine": {"lineStyle": {"type": "dashed"}}},
                "series": series_list,
            }
            render_echarts(opt_trend, height=360)

        with st.expander(f"⚠️ 查看 {target_year} 年财务异常预警清单（现金流背离 / 应收存货异动）", expanded=True):
            anom_yr = df_anom[df_anom["fiscal_year"] == target_year]
            if sector_choice != "全部赛道":
                anom_yr = anom_yr[anom_yr["sector"] == sector_choice]
            st.dataframe(anom_yr, width="stretch", hide_index=True)

    # =========================================================================
    # TAB 2: SQL 指标库与在线工作台
    # =========================================================================
    with tab2:
        st.markdown("#### 6 套标准化财务与行业研究 SQL 专题（DuckDB）")
        options_map = {m["title"]: m for m in SQL_LIBRARY_META}
        chosen_title = st.selectbox("选择专题 SQL 脚本", list(options_map.keys()))
        meta = options_map[chosen_title]
        st.info(f"**考察点**：{meta['skills']}　｜　**业务说明**：{meta['desc']}")

        default_sql = load_sql_file(meta["file"])
        edited_sql = st.text_area("在线 SQL 编辑器（支持自由改写，只读安全校验已启用）", value=default_sql, height=260)

        run_btn = st.button("▶ 执行只读 SQL 查询", type="primary")
        if run_btn or edited_sql == default_sql:
            ok, msg, safe_sql = validate_readonly_sql(edited_sql)
            if not ok:
                st.error(msg)
            else:
                t0 = time.perf_counter()
                try:
                    res_df = run_query(safe_sql)
                    elapsed_ms = (time.perf_counter() - t0) * 1000
                    st.caption(f"✅ {msg} ｜ 耗时 **{elapsed_ms:.1f} ms** ｜ 返回 **{len(res_df)}** 行")
                    st.dataframe(res_df, width="stretch", hide_index=True)
                    st.download_button(
                        "⬇️ 导出查询结果 CSV",
                        data=res_df.to_csv(index=False).encode("utf-8-sig"),
                        file_name=f"{meta['id']}.csv",
                        mime="text/csv",
                    )
                except Exception as exc:
                    st.error(f"SQL 执行报错：{exc}")

    # =========================================================================
    # TAB 3: Python 统计检验与赛道对比
    # =========================================================================
    with tab3:
        st.markdown("#### 消费 vs 互联网两大赛道双样本假设检验（Pandas + Scipy，2021–2025 面板）")
        df_tests = run_sector_hypothesis_tests(panel)
        df_corr = run_valuation_correlation_tests(panel)

        st.dataframe(df_tests.drop(columns=["指标字段"]), width="stretch", hide_index=True)

        c1, c2 = st.columns(2)
        with c1:
            metric_opt = st.selectbox(
                "选择分布对比指标",
                [
                    ("gross_margin_pct", "毛利率 (%)"),
                    ("rd_ratio_pct", "研发费用率 (%)"),
                    ("selling_ratio_pct", "销售费用率 (%)"),
                    ("roe_pct", "净资产收益率 ROE (%)"),
                    ("ocf_to_ni_ratio", "经营现金流转化率 (净现比)"),
                    ("median_pe", "年度 PE(TTM) 中枢"),
                ],
                format_func=lambda x: x[1],
            )
            fig_box = px.box(
                panel.dropna(subset=[metric_opt[0]]),
                x="sector",
                y=metric_opt[0],
                color="sector",
                points="all",
                hover_data=["company_name", "fiscal_year"],
                color_discrete_map={"消费": "#2E6B9E", "互联网": "#D97736"},
                title=f"消费 vs 互联网：{metric_opt[1]} 分布箱线图",
            )
            fig_box.update_layout(showlegend=False, height=400, margin=dict(t=45, b=20, l=20, r=20))
            st.plotly_chart(fig_box, width="stretch")

        with c2:
            sub_q = panel[panel["fiscal_year"] == target_year].dropna(subset=["roe_pct", "median_pe"])
            fig_sc = px.scatter(
                sub_q,
                x="roe_pct",
                y="median_pe",
                size="median_mcap",
                color="sector",
                text="company_name",
                hover_data=["sub_sector", "gross_margin_pct", "ocf_to_ni_ratio"],
                color_discrete_map={"消费": "#2E6B9E", "互联网": "#D97736"},
                title=f"{target_year} 年 20 家公司 ROE 与估值中枢 PE(TTM) 象限图",
            )
            fig_sc.update_traces(textposition="top center", textfont_size=10)
            fig_sc.update_layout(height=400, margin=dict(t=45, b=20, l=20, r=20))
            st.plotly_chart(fig_sc, width="stretch")

        st.markdown("#### 基本面因子与估值中枢（PE / PB）Pearson & Spearman 相关性检验")
        st.dataframe(df_corr, width="stretch", hide_index=True)

    # =========================================================================
    # TAB 4: AI 自然语言问数（Text-to-SQL）与行业简报导出
    # =========================================================================
    with tab4:
        st.markdown("#### 💬 自然语言问数（Text-to-SQL + Schema/指标词典注入 + 只读校验）")
        st.caption("点击下方示例问题或自由输入中文行研问题，系统自动生成 DuckDB SQL、完成安全校验并出图。")

        # 示例快捷按钮
        btn_cols = st.columns(3)
        if "nl_question" not in st.session_state:
            st.session_state["nl_question"] = EXAMPLE_QUESTIONS[0]

        for idx, q_sample in enumerate(EXAMPLE_QUESTIONS):
            if btn_cols[idx % 3].button(q_sample, key=f"ex_q_{idx}", width="stretch"):
                st.session_state["nl_question"] = q_sample

        user_q = st.text_input("输入你的财务/行业研究问题：", key="nl_question")

        with st.expander("🔍 查看注入大模型的 Schema 与业务指标口径 System Prompt"):
            st.code(build_system_prompt(), language="text")

        if st.button("🚀 生成 SQL 并查询", type="primary"):
            with st.spinner("正在解析意图、生成并校验只读 SQL..."):
                qr = ask_finsight(
                    question=user_q,
                    api_key=api_key,
                    base_url=base_url,
                    model=model_name,
                )
            st.markdown(f"**执行引擎**：`{qr.mode}`" + ("（触发 1 次自动纠错修复）" if qr.repaired else ""))
            if qr.error:
                st.error(qr.error)
                if qr.raw_sql:
                    st.code(qr.raw_sql, language="sql")
            else:
                st.success(f"🔒 {qr.guard_message}")
                st.markdown(qr.insight)

                with st.expander("📄 展开查看生成的只读 SQL（支持人工核验）", expanded=True):
                    st.code(qr.validated_sql, language="sql")

                if qr.df is not None and not qr.df.empty:
                    auto_opt = build_auto_echarts_option(qr.df, qr.chart_type, title="AI 问数自动可视化")
                    if auto_opt:
                        render_echarts(auto_opt, height=370)
                    st.dataframe(qr.df, width="stretch", hide_index=True)

        st.divider()
        st.markdown("#### 📝 一键导出公司 / 行业对比分析简报（Markdown）")
        all_names = sorted(panel["company_name"].unique().tolist())
        brief_companies = st.multiselect(
            "选择纳入简报的公司（留空则输出全部 20 家公司对比简报）",
            all_names,
            default=[],
        )
        brief_md = generate_industry_brief(brief_companies or None, target_year=target_year)
        st.download_button(
            f"⬇️ 下载 {target_year} 年度行业对比简报 (.md)",
            data=brief_md.encode("utf-8"),
            file_name=f"FinSight_行业对比简报_{target_year}.md",
            mime="text/markdown",
            type="primary",
        )
        with st.expander("预览简报内容", expanded=False):
            st.markdown(brief_md)


if __name__ == "__main__":
    main()
