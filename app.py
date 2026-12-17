"""
FinSight：上市公司财报与行业研究 SQL 智能分析平台
运行方式：streamlit run app.py
"""
from __future__ import annotations

import base64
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
from core.charts import SECTORS, build_auto_echarts_option, render_echarts, style_plotly
from core.db import (
    DB_PATH,
    SQL_LIBRARY_META,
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
ASSETS = Path(__file__).parent / "assets"
LOGO = (ASSETS / "logo.svg").read_text(encoding="utf-8")

st.set_page_config(
    page_title="FinSight｜上市公司财报与行研 SQL 智能分析平台",
    page_icon=LOGO,
    layout="wide",
    initial_sidebar_state="expanded",
)

st.html(ASSETS / "style.css")


def svg_image(svg):
    data = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f'<img alt="" src="data:image/svg+xml;base64,{data}">'


def metric(tone, path, label, value, badge, detail):
    icon = svg_image(f"""
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
             stroke="{tone}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
          <path d="{path}"/>
        </svg>
    """)
    st.html(f"""
        <div class="metric" style="--tone:{tone}">
          <div class="metric-head">
            {icon}
            {label}
          </div>
          <strong>{value}</strong>
          <div class="metric-detail"><span>{badge}</span>{detail}</div>
        </div>
    """)


def significance(frame, column, test):
    hits = frame[column].str.startswith("**").sum()
    st.badge(f"{test} · {hits} / {len(frame)} 项显著（p < 0.05）",
             color="green" if hits else "gray", icon=":material/science:")
    fields = frame.columns.tolist()
    fields.remove(column)
    fields.insert(1, column)
    frame = frame[fields]
    formats = {name: "{:.4f}" if "_p" in name else "{:,.3f}" for name in frame.select_dtypes("float")}
    styled = frame.style.format(formats, na_rep="—").map(
        lambda value: "color:#047857;background-color:#ECFDF5" if value.startswith("**") else "",
        subset=[column],
    )
    st.dataframe(styled, width="stretch", hide_index=True)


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
        st.html(f'<div class="brand">{svg_image(LOGO)}<div>FinSight<small>Equity & SQL Research</small></div></div>')
        with st.container(border=True, key="filters"):
            st.markdown("#### :material/tune: 研究范围")
            sector_choice = st.selectbox("赛道筛选", ["全部赛道", "互联网", "消费"], index=0)
            target_year = st.selectbox("核心对比年度", [2025, 2024, 2023, 2022, 2021], index=0)

        with st.container(border=True, key="engine"):
            st.markdown("#### :material/memory: 问数引擎")
            provider = st.selectbox(
                "推理引擎",
                ["本地 · 免 Key", "DeepSeek API", "通义千问 (DashScope)", "OpenAI / 自定义兼容接口"],
            )

            api_key = ""
            base_url = "https://api.deepseek.com"
            model_name = "deepseek-chat"

            if provider != "本地 · 免 Key":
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

        st.badge("只读保护 · SELECT / WITH", icon=":material/verified_user:", color="green")
        with st.expander("DuckDB · 5 张数据表", icon=":material/database:"):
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

    st.html(f"""
        <header class="mast">
          <div><h1>财报研究工作台</h1><small>上市公司经营与估值分析 · 2021–2025</small></div>
          <div class="scope">{sector_choice} <b>FY {target_year}</b></div>
        </header>
    """)
    panel = cached_panel()
    df_val = cached_query(load_sql_file("04_valuation_percentile.sql"))
    df_anom = cached_query(load_sql_file("05_financial_anomalies.sql"))

    # 顶栏 4 个核心 KPI
    yr_panel = panel[panel["fiscal_year"] == target_year]
    if sector_choice != "全部赛道":
        yr_panel = yr_panel[yr_panel["sector"] == sector_choice]

    con_gm = panel[(panel["fiscal_year"] == target_year) & (panel["sector"] == "消费")]["gross_margin_pct"].mean()
    int_gm = panel[(panel["fiscal_year"] == target_year) & (panel["sector"] == "互联网")]["gross_margin_pct"].mean()
    valuations = df_val.dropna(subset=["pe_percentile_5y"])
    alerts = df_anom[df_anom["fiscal_year"] == target_year]
    if sector_choice != "全部赛道":
        valuations = valuations[valuations["sector"] == sector_choice]
        alerts = alerts[alerts["sector"] == sector_choice]
    low_count = (valuations["pe_percentile_5y"] < 25).sum()

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        metric("#1D4ED8", "M3 3v18h18M8 16v-4m5 4V5m5 11V9", "营业收入",
               f'{yr_panel["revenue"].sum():,.0f} <em>亿元</em>', f"{len(yr_panel)} 家", "样本合计")
    with k2:
        metric("#D97706", "M3 9h12m-4-4 4 4-4 4m10 2H9m4 4-4-4 4-4", "平均毛利率",
               f"{con_gm:.1f}% <em>/</em> {int_gm:.1f}%", "跨赛道", "消费 / 互联网")
    with k3:
        metric("#059669", "M3 5v15h18M6 8l5 5 4-4 6 6m-5 0h5v-5", "PE 历史低估",
               f"{low_count} <em>/ {len(valuations)} 家</em>", "最新", "有效样本 · 分位 &lt;25%")
    with k4:
        metric("#DC2626", "M12 3 2 21h20L12 3ZM12 9v5m0 3v.2", "财务预警",
               f'{alerts["company_name"].nunique()} <em>家</em>', "关注", "经营与现金流异常")

    tab1, tab2, tab3, tab4 = st.tabs([
        ":material/space_dashboard: 经营与估值",
        ":material/terminal: SQL 工作台",
        ":material/query_stats: 统计检验",
        ":material/forum: AI 问数",
    ])

    with tab1:
        col_l, col_r = st.columns([1.05, 0.95])

        # 1. 杜邦 ROE 拆解柱状图
        with col_l, st.container(border=True, key="profit"):
            st.markdown(f"#### 盈利能力对比 · {target_year}")
            df_dupont = cached_query(load_sql_file("01_dupont_roe.sql"))
            d_yr = df_dupont[df_dupont["fiscal_year"] == target_year]
            if sector_choice != "全部赛道":
                d_yr = d_yr[d_yr["sector"] == sector_choice]
            d_yr = d_yr.sort_values("dupont_roe_pct", ascending=False)

            opt_roe = {
                "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
                "legend": {"top": 2},
                "grid": {"left": "5%", "right": "4%", "top": 48, "bottom": 14, "containLabel": True},
                "xAxis": {"type": "category", "data": d_yr["company_name"].tolist(), "axisLabel": {"rotate": 32, "fontSize": 11}},
                "yAxis": {"type": "value", "name": "%", "splitLine": {"lineStyle": {"type": "dashed"}}},
                "series": [
                    {
                        "name": "杜邦 ROE (%)",
                        "type": "bar",
                        "data": d_yr["dupont_roe_pct"].round(2).tolist(),
                    },
                    {
                        "name": "销售净利率 (%)",
                        "type": "bar",
                        "data": d_yr["net_margin_pct"].round(2).tolist(),
                    },
                ],
            }
            render_echarts(opt_roe, height=390)

        # 2. 近 5 年 PE 历史分位数水平条形图
        with col_r, st.container(border=True, key="valuation"):
            st.markdown("#### PE (TTM) · 五年历史分位")
            st.html('<div class="zones"><span>低估 &lt;25%</span><span>合理 25–75%</span><span>高估 &gt;75%</span></div>')
            v_show = valuations.sort_values("pe_percentile_5y")

            bar_items = []
            for pct in v_show["pe_percentile_5y"].tolist():
                color = "#059669" if pct < 25 else ("#1D4ED8" if pct <= 75 else "#DC2626")
                bar_items.append({"value": round(float(pct), 1), "itemStyle": {"color": color, "borderRadius": [0, 4, 4, 0]}})

            opt_val = {
                "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
                "grid": {"left": "5%", "right": 42, "top": 6, "bottom": 12, "containLabel": True},
                "xAxis": {"type": "value", "min": 0, "max": 100,  "splitLine": {"lineStyle": {"type": "dashed"}}},
                "yAxis": {"type": "category", "data": v_show["company_name"].tolist(), "axisLabel": {"fontSize": 11, "interval": 0}},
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
            render_echarts(opt_val, height=352)

        with st.container(border=True, key="growth"):
            st.markdown("#### 季度营收同比增速")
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
                    "tooltip": {"trigger": "axis"},
                    "legend": {"top": 2, "type": "scroll"},
                    "grid": {"left": "5%", "right": "4%", "top": 68, "bottom": 36, "containLabel": True},
                    "xAxis": {"type": "category", "data": periods},
                    "yAxis": {"type": "value", "name": "YoY (%)", "splitLine": {"lineStyle": {"type": "dashed"}}},
                    "series": series_list,
                }
                render_echarts(opt_trend, height=360)

        with st.expander(f"{target_year} 年财务预警清单", icon=":material/warning:", expanded=True):
            st.dataframe(alerts, width="stretch", hide_index=True)

    # =========================================================================
    # TAB 2: SQL 指标库与在线工作台
    # =========================================================================
    with tab2, st.container(border=True, key="editor"):
        st.markdown("#### SQL 专题库")
        options_map = {m["title"]: m for m in SQL_LIBRARY_META}
        chosen_title = st.selectbox("选择专题 SQL 脚本", list(options_map.keys()))
        meta = options_map[chosen_title]
        st.caption(f"{meta['desc']} · {meta['skills']}")

        default_sql = load_sql_file(meta["file"])
        with st.form("query", border=False):
            edited_sql = st.text_area(meta["file"], value=default_sql, height=280, key=meta["file"])
            with st.container(horizontal=True, vertical_alignment="center"):
                run_btn = st.form_submit_button("运行查询", icon=":material/play_arrow:", type="primary")
                st.caption("Ctrl + Enter")
                st.badge("DuckDB · 只读", color="green", icon=":material/lock:")
        if run_btn or edited_sql == default_sql:
            ok, msg, safe_sql = validate_readonly_sql(edited_sql)
            if not ok:
                st.error(msg)
            else:
                t0 = time.perf_counter()
                try:
                    res_df = run_query(safe_sql)
                    elapsed_ms = (time.perf_counter() - t0) * 1000
                    st.caption(f"{msg} ｜ 耗时 **{elapsed_ms:.1f} ms** ｜ 返回 **{len(res_df)}** 行")
                    st.dataframe(res_df, width="stretch", hide_index=True)
                    st.download_button(
                        "导出 CSV", icon=":material/download:",
                        data=res_df.to_csv(index=False).encode("utf-8-sig"),
                        file_name=f"{meta['id']}.csv",
                        mime="text/csv", on_click="ignore",
                    )
                except Exception as exc:
                    st.error(f"SQL 执行报错：{exc}")

    # =========================================================================
    # TAB 3: Python 统计检验与赛道对比
    # =========================================================================
    with tab3, st.container(border=True, key="tests"):
        st.markdown("#### 消费与互联网 · 双样本检验（2021–2025）")
        df_tests = run_sector_hypothesis_tests(panel)
        df_corr = run_valuation_correlation_tests(panel)

        significance(df_tests.drop(columns=["指标字段"]), "显著性(U检验)", "Mann–Whitney U")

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
                color_discrete_map=SECTORS,
                title=f"消费 vs 互联网：{metric_opt[1]} 分布箱线图",
            )
            fig_box.update_layout(showlegend=False, height=400, margin=dict(t=45, b=20, l=20, r=20))
            st.plotly_chart(style_plotly(fig_box), width="stretch", theme=None)

        with c2:
            st.caption("气泡面积代表年度市值中位数")
            sub_q = panel[panel["fiscal_year"] == target_year].dropna(subset=["roe_pct", "median_pe"])
            fig_sc = px.scatter(
                sub_q,
                x="roe_pct",
                y="median_pe",
                size="median_mcap",
                color="sector",
                text="company_name",
                hover_data=["sub_sector", "gross_margin_pct", "ocf_to_ni_ratio"],
                color_discrete_map=SECTORS,
                title=f"{target_year} 年 ROE 与 PE (TTM)",
            )
            fig_sc.update_traces(textposition="top center", textfont_size=10)
            fig_sc.update_layout(height=400, margin=dict(t=45, b=20, l=20, r=20))
            st.plotly_chart(style_plotly(fig_sc), width="stretch", theme=None)

        st.markdown("#### 基本面与估值 · Pearson 和 Spearman 相关性")
        significance(df_corr, "显著性", "Spearman")

    # =========================================================================
    # TAB 4: AI 自然语言问数（Text-to-SQL）与行业简报导出
    # =========================================================================
    with tab4, st.container(border=True, key="research"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown("#### 研究助手")
            st.badge("SQL 只读保护", color="green", icon=":material/verified_user:")

        prompts = ["营收与净利增速", "ROE 前五名", "低分位 PE", "赛道指标对比", "财务异常", "消费股盈利能力"]
        submit = False
        with st.container(horizontal=True, key="suggestions"):
            for idx, question in enumerate(EXAMPLE_QUESTIONS):
                if st.button(prompts[idx], help=question, key=f"ex_q_{idx}"):
                    st.session_state.nl_question = question
                    submit = True
        with st.form("ask", border=False):
            user_q = st.text_input("研究问题", key="nl_question", label_visibility="collapsed",
                                   placeholder="输入公司、年度和想比较的财务指标…")
            ask = st.form_submit_button("发送问题", type="primary", icon=":material/arrow_upward:")
        with st.expander("查看模型提示词与指标口径", icon=":material/code:"):
            st.code(build_system_prompt(), language="text")

        if submit or ask:
            if user_q.strip():
                with st.spinner("解析问题并校验 SQL…"):
                    st.session_state.answer = ask_finsight(
                        question=user_q, api_key=api_key, base_url=base_url, model=model_name,
                    )
            else:
                st.warning("请输入研究问题。")
        if "answer" in st.session_state:
            qr = st.session_state.answer
            with st.chat_message("user", avatar=":material/person:"):
                st.text(qr.question)
            with st.chat_message("assistant", avatar=":material/analytics:"):
                st.caption(qr.mode + (" · 已自动纠错一次" if qr.repaired else ""))
                if qr.error:
                    st.error(qr.error)
                    if qr.raw_sql:
                        st.code(qr.raw_sql, language="sql")
                else:
                    st.badge(qr.guard_message, color="green", icon=":material/lock:")
                    st.markdown(qr.insight)

                    with st.expander("查看只读 SQL", icon=":material/code:"):
                        st.code(qr.validated_sql, language="sql")

                    if qr.df is not None and not qr.df.empty:
                        auto_opt = build_auto_echarts_option(qr.df, qr.chart_type, title="AI 问数自动可视化")
                        if auto_opt:
                            render_echarts(auto_opt, height=370)
                        st.dataframe(qr.df, width="stretch", hide_index=True)

        st.divider()
        st.markdown("#### 行业对比简报")
        all_names = sorted(panel["company_name"].unique().tolist())
        brief_companies = st.multiselect(
            "选择纳入简报的公司（留空则输出全部 20 家公司对比简报）",
            all_names,
            default=[], placeholder="全部公司",
        )
        brief_md = generate_industry_brief(brief_companies or None, target_year=target_year)
        st.download_button(
            f"下载 {target_year} 年度简报 (.md)", icon=":material/download:",
            data=brief_md.encode("utf-8"),
            file_name=f"FinSight_行业对比简报_{target_year}.md",
            mime="text/markdown", on_click="ignore",
            type="primary",
        )
        with st.expander("预览简报内容", expanded=False):
            st.markdown(brief_md)


if __name__ == "__main__":
    main()
