"""
ECharts 交互式图表组件封装（通过 Streamlit HTML 组件原生渲染 ECharts 5），
支持柱状图、折线图、散点象限图及水平分位条形图，提供自适应尺寸与悬浮提示。
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List

import pandas as pd
import streamlit.components.v1 as components


def render_echarts(option: Dict[str, Any], height: int = 400) -> None:
    """在 Streamlit 中渲染原生 ECharts 5 交互图表。"""
    dom_id = f"echarts_{uuid.uuid4().hex[:10]}"
    option_json = json.dumps(option, ensure_ascii=False, default=str)
    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8" />
      <script src="https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js"></script>
      <style>
        html, body {{ margin: 0; padding: 0; background: transparent; }}
        #{dom_id} {{ width: 100%; height: {height}px; }}
      </style>
    </head>
    <body>
      <div id="{dom_id}"></div>
      <script>
        (function() {{
          var el = document.getElementById("{dom_id}");
          if (typeof echarts === "undefined") {{
            el.innerHTML = '<div style="padding:20px;color:#666;font-size:13px;">图表脚本加载中或处于离线环境，请查看下方数据表。</div>';
            return;
          }}
          var chart = echarts.init(el);
          var option = {option_json};
          chart.setOption(option);
          window.addEventListener("resize", function() {{ chart.resize(); }});
        }})();
      </script>
    </body>
    </html>
    """
    components.html(html, height=height + 8, scrolling=False)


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
        if group_col:
            for name, grp in df.groupby(group_col):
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
            "title": {"text": f"{title}（指标：{val_col}）", "left": "left", "textStyle": {"fontSize": 14, "color": "#1E3A5F"}},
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
    palette = ["#2E6B9E", "#D97736", "#2A9D8F", "#6C757D"]
    series = []
    for idx, col in enumerate(val_cols):
        series.append(
            {
                "name": col,
                "type": "bar",
                "barMaxWidth": 34,
                "itemStyle": {"color": palette[idx % len(palette)], "borderRadius": [4, 4, 0, 0]},
                "data": [None if pd.isna(v) else round(float(v), 2) for v in plot_df[col].tolist()],
            }
        )
    return {
        "title": {"text": title, "left": "left", "textStyle": {"fontSize": 14, "color": "#1E3A5F"}},
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
        "legend": {"top": 28},
        "grid": {"left": "5%", "right": "4%", "top": 68, "bottom": 55, "containLabel": True},
        "xAxis": {"type": "category", "data": x_data, "axisLabel": {"rotate": 25 if len(x_data) > 6 else 0, "fontSize": 11}},
        "yAxis": {"type": "value", "splitLine": {"lineStyle": {"type": "dashed"}}},
        "series": series,
    }
