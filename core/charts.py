"""
ECharts 交互式图表组件封装（通过 Streamlit HTML 组件原生渲染 ECharts 5），
支持柱状图、折线图、散点象限图及水平分位条形图，提供自适应尺寸与悬浮提示。
"""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any, Dict

import pandas as pd
import streamlit as st


FONT = 'Inter, "Noto Sans SC", "Microsoft YaHei", sans-serif'
BLUE, TEAL = "#1D4ED8", "#0D9488"
PALETTE = [BLUE, TEAL, "#D97706", "#7956CB", "#DC526B", "#0284C7",
           "#475569", "#65A30D", "#A855F7", "#C2410C"]
SECTORS = {"消费": BLUE, "互联网": TEAL}


def style_plotly(fig):
    fig.update_layout(
        template="plotly_white", font=dict(family=FONT, color="#475569", size=12),
        title_font=dict(size=15, color="#0F172A"), legend_title_text="",
        legend=dict(orientation="h", y=-0.2), paper_bgcolor="white",
        hoverlabel=dict(bgcolor="rgba(255,255,255,.94)", bordercolor="#E5EAF0",
                        font=dict(family=FONT, color="#0F172A")),
    )
    for axis in (fig.update_xaxes, fig.update_yaxes):
        axis(gridcolor="#E5EAF0", griddash="dash", zerolinecolor="#CBD5E1", automargin=True)
    fig.update_traces(marker_opacity=0.78, marker_line_width=1, marker_line_color="white")
    return fig


def gradient(color, fade):
    return dict(type="linear", x=0, y=0, x2=0, y2=1, colorStops=[
        dict(offset=0, color=color), dict(offset=1, color=color + fade)
    ])


def themed_option(source):
    option = deepcopy(source)
    option.update(color=PALETTE, animationDuration=450, textStyle=dict(fontFamily=FONT, color="#475569"))
    option.setdefault("tooltip", {}).update(
        confine=True, backgroundColor="rgba(255,255,255,.91)", borderColor="#E5EAF0",
        textStyle=dict(fontSize=12, color="#0F172A"),
        extraCssText="backdrop-filter:blur(12px);border-radius:12px;box-shadow:0 8px 26px #0f172a12",
    )
    if "title" in option:
        option["title"].update(textStyle=dict(fontSize=14, color="#0F172A"))
    if "legend" in option:
        option["legend"].update(type="scroll", itemWidth=12, itemHeight=8, itemGap=18,
                                textStyle=dict(fontSize=12, color="#475569"))
    for axis in (option["xAxis"], option["yAxis"]):
        axis.update(axisTick=dict(show=False), axisLine=dict(lineStyle=dict(color="#CBD5E1")))
        axis.setdefault("axisLabel", {}).update(color="#64748B")
        if axis["type"] == "value":
            axis["splitLine"] = dict(lineStyle=dict(type="dashed", color="#E5EAF0"))
    for index, series in enumerate(option["series"]):
        color = PALETTE[index % len(PALETTE)]
        if series["type"] == "line":
            series.update(lineStyle=dict(width=2.5), emphasis=dict(focus="series"),
                          areaStyle=dict(color=gradient(color, "00"), opacity=0.09))
        elif series["type"] == "bar" and option["xAxis"]["type"] == "category":
            series.update(itemStyle=dict(color=gradient(color, "BC"), borderRadius=[4, 4, 0, 0]))
    return option


def render_echarts(option: Dict[str, Any], height: int = 400) -> None:
    # Keep query output inside the data literal even when a label contains HTML.
    option_json = json.dumps(themed_option(option), ensure_ascii=False, default=str).replace("<", r"\u003c")
    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8" />

      <style>
        html, body {{ margin: 0; padding: 0; background: transparent; font-variant-numeric: tabular-nums; }}
        #chart {{ width: 100%; height: {height}px; }}
      </style>
    </head>
    <body>
      <div id="chart"></div>
      <script>
        (async function() {{
          for (const url of [
            "https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js",
            "https://cdnjs.cloudflare.com/ajax/libs/echarts/5.5.1/echarts.min.js"
          ]) {{
            await new Promise(resolve => {{
              const script = document.createElement("script");
              script.onload = script.onerror = resolve;
              script.src = url;
              document.head.appendChild(script);
              setTimeout(resolve, 6000);
            }});
            if (window.echarts) break;
          }}
          var el = document.getElementById("chart");
          if (typeof echarts === "undefined") {{
            el.innerHTML = '<div style="padding:20px;color:#666;font-size:13px;">图表资源加载失败，请检查网络并刷新。</div>';
            return;
          }}
          var chart = echarts.init(el);
          var option = {option_json};
          chart.setOption(option);
          new ResizeObserver(() => chart.resize()).observe(el);
        }})();
      </script>
    </body>
    </html>
    """
    st.iframe(html, height=height, alt=option.get("title", {}).get("text", "财务指标图表"))


def build_auto_echarts_option(df: pd.DataFrame, chart_type: str, title: str = "查询结果可视化") -> Dict[str, Any] | None:
    """根据 Text-to-SQL 返回的 DataFrame 自动构造美观的 ECharts 配置。"""
    if df is None or df.empty or len(df.columns) < 2:
        return None

    num_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and c != "fiscal_year"]
    if not num_cols:
        return None

    # 折线图：多公司/多赛道年度趋势
    if chart_type == "line" and "fiscal_year" in df.columns:
        group_col = "company_name" if "company_name" in df.columns else ("sector" if "sector" in df.columns else None)
        val_col = next(
            (c for c in ["revenue_yoy_pct", "gross_margin_pct", "avg_gross_margin_pct", "dupont_roe_pct", "annual_revenue_cny"] if c in num_cols),
            num_cols[0],
        )
        years = sorted(df["fiscal_year"].dropna().unique().tolist())
        x_labels = [str(int(y)) for y in years]
        series = []
        groups = df.groupby(group_col) if group_col else [(val_col, df)]
        for name, grp in groups:
            y_map = dict(zip(grp["fiscal_year"], grp[val_col]))
            series.append(
                {
                    "name": str(name),
                    "type": "line",
                    "smooth": True,
                    "symbolSize": 7,
                    "data": [None if pd.isna(y_map.get(y)) else round(float(y_map.get(y)), 2) for y in years],
                }
            )
        return {
            "title": {"text": f"{title}（指标：{val_col}）", "left": "left"},
            "tooltip": {"trigger": "axis"},
            "legend": {"top": 30, "type": "scroll"},
            "grid": {"left": "6%", "right": "4%", "top": 72, "bottom": 36, "containLabel": True},
            "xAxis": {"type": "category", "data": x_labels},
            "yAxis": {"type": "value", "splitLine": {"lineStyle": {"type": "dashed"}}},
            "series": series[:10],
        }

    # 默认柱状图：按公司或赛道横向对比
    label_col = next((c for c in ["company_name", "sector", "sub_sector", "fiscal_period"] if c in df.columns), df.columns[0])
    plot_df = df.head(20).copy()
    val_cols = num_cols[:2]
    x_data = [str(v) for v in plot_df[label_col].tolist()]
    series = []
    for col in val_cols:
        series.append(
            {
                "name": col,
                "type": "bar",
                "barMaxWidth": 34,
                "data": [None if pd.isna(v) else round(float(v), 2) for v in plot_df[col].tolist()],
            }
        )
    return {
        "title": {"text": title, "left": "left"},
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
        "legend": {"top": 28},
        "grid": {"left": "5%", "right": "4%", "top": 68, "bottom": 55, "containLabel": True},
        "xAxis": {"type": "category", "data": x_data, "axisLabel": {"rotate": 25 if len(x_data) > 6 else 0, "fontSize": 11}},
        "yAxis": {"type": "value", "splitLine": {"lineStyle": {"type": "dashed"}}},
        "series": series,
    }
