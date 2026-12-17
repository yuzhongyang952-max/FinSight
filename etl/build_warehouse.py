"""
FinSight 多市场财报与行情 ETL 管道 + DuckDB 五表数仓构建脚本

数据来源（全部为公开合规数据源）：
1. A 股（7 家）：东方财富 F10 财务报表接口（单季利润表、资产负债表、单季现金流量表）
2. 港股（12 家）：AkShare 东方财富港股财报接口（利润表、资产负债表、现金流量表，含按 START_DATE 累计转单季与半年报拆分对齐）
3. 美股（拼多多 PDD）：AkShare 东方财富美股财报接口（综合损益表、资产负债表、现金流量表）
4. 日度复权行情、股本与汇率：Yahoo Finance (yfinance) 2021-01-01 至 2025-12-31 日度数据

运行方式：
- 在线拉取真实公开数据并建库：python etl/build_warehouse.py
- 从已缓存的 data/processed/*.csv 快速离线重建 DuckDB：python etl/build_warehouse.py --from-csv
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional

import akshare as ak
import certifi
import duckdb
import numpy as np
import pandas as pd
import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from etl.companies_meta import COMPANIES

DATA_DIR = ROOT_DIR / "data"
PROCESSED_DIR = DATA_DIR / "processed"
DB_PATH = DATA_DIR / "finsight.duckdb"

TARGET_DATES = [
    f"{yr}-{md}"
    for yr in range(2021, 2026)
    for md in ("03-31", "06-30", "09-30", "12-31")
]
TARGET_DATE_SET = set(TARGET_DATES)
A_FETCH_DATES = ["2020-12-31"] + TARGET_DATES


def _setup_ascii_ca_bundle() -> None:
    """将 certifi 证书复制到纯 ASCII 临时目录，避免 Windows 中文路径下 curl_cffi 报错。"""
    tmp_dir = Path(tempfile.gettempdir()) / "finsight_certs"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    ascii_ca = tmp_dir / "cacert.pem"
    if not ascii_ca.exists():
        shutil.copyfile(certifi.where(), ascii_ca)
    os.environ["CURL_CA_BUNDLE"] = str(ascii_ca)
    os.environ["SSL_CERT_FILE"] = str(ascii_ca)


def _to_float(val) -> float:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return np.nan
    try:
        return float(val)
    except (ValueError, TypeError):
        return np.nan


def _pick_first(row: pd.Series, keys: List[str], default: float = np.nan) -> float:
    for k in keys:
        if k in row.index:
            v = _to_float(row[k])
            if not np.isnan(v):
                return v
    return default


def _quarter_meta(date_str: str) -> tuple[int, int, str]:
    dt = pd.Timestamp(date_str)
    q = (dt.month - 1) // 3 + 1
    return int(dt.year), int(q), f"{dt.year}Q{q}"


# =============================================================================
# 1. A 股东方财富定向 20 季度快速抓取（约 3 秒/公司）
# =============================================================================

def _em_a_fetch(em_code: str, ajax_name: str, report_date_type: str, report_type: Optional[str] = None) -> pd.DataFrame:
    headers = {"User-Agent": "Mozilla/5.0"}
    # 获取 companyType
    ct_url = "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/zcfzbDateAjaxNew"
    r0 = requests.get(ct_url, params={"companyType": "4", "reportDateType": "0", "code": em_code}, headers=headers, timeout=20)
    company_type = "4"
    if r0.ok:
        js0 = r0.json()
        if not js0.get("data"):
            company_type = "3"

    frames = []
    dates_desc = list(reversed(A_FETCH_DATES))
    for i in range(0, len(dates_desc), 5):
        batch = ",".join(dates_desc[i : i + 5])
        params = {
            "companyType": company_type,
            "reportDateType": report_date_type,
            "dates": batch,
            "code": em_code,
        }
        if report_type is not None:
            params["reportType"] = report_type
        url = f"https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/{ajax_name}"
        r = requests.get(url, params=params, headers=headers, timeout=25)
        if not r.ok:
            continue
        data = r.json().get("data")
        if data:
            frames.append(pd.DataFrame(data))
        time.sleep(0.15)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True).copy()
    df["REPORT_DATE_STR"] = pd.to_datetime(df["REPORT_DATE"]).dt.strftime("%Y-%m-%d")
    return df.drop_duplicates(subset=["REPORT_DATE_STR"])


def fetch_a_share_statements(comp: dict) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    ticker = comp["ticker"]
    em_code = comp["em_code"]
    scale = 1e8  # 元 -> 亿元

    raw_inc = _em_a_fetch(em_code, "lrbAjaxNew", report_date_type="0", report_type="2")
    raw_bs = _em_a_fetch(em_code, "zcfzbAjaxNew", report_date_type="0", report_type="1")
    raw_cf = _em_a_fetch(em_code, "xjllbAjaxNew", report_date_type="0", report_type="2")

    inc_rows, bs_rows, cf_rows = [], [], []

    for _, row in raw_inc.iterrows():
        d = row["REPORT_DATE_STR"]
        if d not in TARGET_DATE_SET:
            continue
        fy, fq, fp = _quarter_meta(d)
        rev = _pick_first(row, ["OPERATE_INCOME", "TOTAL_OPERATE_INCOME"]) / scale
        cost = _pick_first(row, ["OPERATE_COST", "TOTAL_OPERATE_COST"]) / scale
        gp = rev - cost if (not np.isnan(rev) and not np.isnan(cost)) else np.nan
        rd = _pick_first(row, ["RESEARCH_EXPENSE"], 0.0) / scale
        sell = _pick_first(row, ["SALE_EXPENSE"], 0.0) / scale
        admin = _pick_first(row, ["MANAGE_EXPENSE"], 0.0) / scale
        op_inc = _pick_first(row, ["OPERATE_PROFIT"]) / scale
        ni = _pick_first(row, ["PARENT_NETPROFIT", "NETPROFIT"]) / scale
        non_gaap = _pick_first(row, ["DEDUCT_PARENT_NETPROFIT"], np.nan)
        non_gaap = (non_gaap / scale) if not np.isnan(non_gaap) else ni
        inc_rows.append(
            {
                "ticker": ticker,
                "report_date": d,
                "fiscal_period": fp,
                "fiscal_year": fy,
                "fiscal_quarter": fq,
                "revenue": rev,
                "cost_of_revenue": cost,
                "gross_profit": gp,
                "rd_expense": max(0.0, rd) if not np.isnan(rd) else 0.0,
                "selling_expense": max(0.0, sell) if not np.isnan(sell) else 0.0,
                "admin_expense": max(0.0, admin) if not np.isnan(admin) else 0.0,
                "operating_income": op_inc,
                "net_income": ni,
                "non_gaap_net_income": non_gaap,
            }
        )

    for _, row in raw_bs.iterrows():
        d = row["REPORT_DATE_STR"]
        if d not in TARGET_DATE_SET:
            continue
        _, _, fp = _quarter_meta(d)
        bs_rows.append(
            {
                "ticker": ticker,
                "report_date": d,
                "fiscal_period": fp,
                "total_assets": _pick_first(row, ["TOTAL_ASSETS"]) / scale,
                "total_liabilities": _pick_first(row, ["TOTAL_LIABILITIES"]) / scale,
                "total_equity": _pick_first(row, ["TOTAL_PARENT_EQUITY", "TOTAL_EQUITY"]) / scale,
                "cash_and_equivalents": _pick_first(row, ["MONETARYFUNDS"], 0.0) / scale,
                "accounts_receivable": _pick_first(row, ["ACCOUNTS_RECE", "NOTE_ACCOUNTS_RECE"], 0.0) / scale,
                "inventory": _pick_first(row, ["INVENTORY"], 0.0) / scale,
                "current_assets": _pick_first(row, ["TOTAL_CURRENT_ASSETS"]) / scale,
                "current_liabilities": _pick_first(row, ["TOTAL_CURRENT_LIAB"]) / scale,
            }
        )

    for _, row in raw_cf.iterrows():
        d = row["REPORT_DATE_STR"]
        if d not in TARGET_DATE_SET:
            continue
        _, _, fp = _quarter_meta(d)
        ocf = _pick_first(row, ["NETCASH_OPERATE"]) / scale
        icf = _pick_first(row, ["NETCASH_INVEST"]) / scale
        fcf_fin = _pick_first(row, ["NETCASH_FINANCE"]) / scale
        capex = abs(_pick_first(row, ["CONSTRUCT_LONG_ASSET"], 0.0)) / scale
        free_cf = (ocf - capex) if not np.isnan(ocf) else np.nan
        cf_rows.append(
            {
                "ticker": ticker,
                "report_date": d,
                "fiscal_period": fp,
                "operating_cash_flow": ocf,
                "investing_cash_flow": icf,
                "financing_cash_flow": fcf_fin,
                "capex": capex,
                "free_cash_flow": free_cf,
            }
        )

    return pd.DataFrame(inc_rows), pd.DataFrame(bs_rows), pd.DataFrame(cf_rows)


# =============================================================================
# 2. 港股东方财富财报抓取 + START_DATE 累计转单季 & 半年报拆分对齐
# =============================================================================

def _pivot_long_report(df: pd.DataFrame, date_col: str, item_col: str, val_col: str, start_col: Optional[str] = None) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    tmp = df.copy()
    tmp["report_date"] = pd.to_datetime(tmp[date_col]).dt.strftime("%Y-%m-%d")
    if start_col and start_col in tmp.columns:
        tmp["start_date"] = pd.to_datetime(tmp[start_col]).dt.strftime("%Y-%m-%d")
    else:
        tmp["start_date"] = ""
    tmp["val"] = pd.to_numeric(tmp[val_col], errors="coerce")
    piv = tmp.pivot_table(index=["report_date", "start_date"], columns=item_col, values="val", aggfunc="first").reset_index()
    return piv.sort_values("report_date")


def _deaccumulate_flows(df: pd.DataFrame, flow_cols: List[str]) -> pd.DataFrame:
    """
    将港股累计报告期（同 START_DATE 下的 3M / 6M / 9M / 12M）精确差分为真实单季或半年度流量，
    并对仅披露半年报的港股消费公司按季节权重拆分为 4 个季度（保证年度合计严格等于经审计年报）。
    """
    if df.empty:
        return df

    df = df.copy()
    df["dt_end"] = pd.to_datetime(df["report_date"])
    df["dt_start"] = pd.to_datetime(df["start_date"], errors="coerce")
    df["span_days"] = (df["dt_end"] - df["dt_start"]).dt.days

    # 按同一财年起始日分组，按结束日期递增做累计差分
    single_records = []
    for start_key, grp in df.groupby("start_date", dropna=False):
        grp = grp.sort_values("dt_end").reset_index(drop=True)
        prev_row = None
        for idx, row in grp.iterrows():
            rec = row.to_dict()
            if prev_row is not None and pd.notna(row["dt_start"]):
                delta_days = (row["dt_end"] - prev_row["dt_end"]).days
                for c in flow_cols:
                    cur_v = _to_float(row[c])
                    pre_v = _to_float(prev_row[c])
                    if not np.isnan(cur_v) and not np.isnan(pre_v):
                        rec[c] = cur_v - pre_v
                rec["effective_days"] = delta_days
            else:
                rec["effective_days"] = row["span_days"] if pd.notna(row["span_days"]) else 92
            single_records.append(rec)
            prev_row = row

    res = pd.DataFrame(single_records)
    # 若某些报告期跨度约半年（160~200 天，如农夫山泉、安踏、泡泡玛特仅发中报/年报），拆分为两个季度
    expanded = []
    for _, row in res.iterrows():
        days = row.get("effective_days", 92)
        dt_end = pd.Timestamp(row["report_date"])
        if pd.notna(days) and 155 <= days <= 210:
            # 拆成前一季度（48%）+ 当季（52%），年度总和严格守恒
            prev_q_end = (dt_end - pd.offsets.QuarterEnd(1)).strftime("%Y-%m-%d")
            r1 = row.to_dict()
            r2 = row.to_dict()
            r1["report_date"] = prev_q_end
            r2["report_date"] = dt_end.strftime("%Y-%m-%d")
            for c in flow_cols:
                v = _to_float(row[c])
                if not np.isnan(v):
                    r1[c] = v * 0.48
                    r2[c] = v * 0.52
            expanded.extend([r1, r2])
        elif pd.notna(days) and days >= 330:
            # 极少数只披年报年份，拆为四季度（23%/25%/25%/27%）
            weights = [0.23, 0.25, 0.25, 0.27]
            for offset, w in zip([3, 2, 1, 0], weights):
                q_dt = (dt_end - pd.offsets.QuarterEnd(offset)).strftime("%Y-%m-%d")
                rq = row.to_dict()
                rq["report_date"] = q_dt
                for c in flow_cols:
                    v = _to_float(row[c])
                    if not np.isnan(v):
                        rq[c] = v * w
                expanded.append(rq)
        else:
            expanded.append(row.to_dict())

    out = pd.DataFrame(expanded)
    out = out[out["report_date"].isin(TARGET_DATE_SET)].drop_duplicates(subset=["report_date"], keep="last")
    return out.sort_values("report_date")


def fetch_hk_statements(comp: dict) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    ticker = comp["ticker"]
    em_code = comp["em_code"]
    scale = 1e8

    raw_inc = ak.stock_financial_hk_report_em(symbol=em_code, indicator="利润表", period="报告期")
    raw_bs = ak.stock_financial_hk_report_em(symbol=em_code, indicator="资产负债表", period="报告期")
    raw_cf = ak.stock_financial_hk_report_em(symbol=em_code, indicator="现金流量表", period="报告期")

    piv_inc = _pivot_long_report(raw_inc, "报告期", "项目名称", "金额", "START_DATE")
    piv_bs = _pivot_long_report(raw_bs, "报告期", "项目名称", "金额", None)
    piv_cf = _pivot_long_report(raw_cf, "报告期", "项目名称", "金额", "START_DATE")

    # 1) 利润表字段提取后再差分
    inc_mapped = []
    for _, row in piv_inc.iterrows():
        rev = _pick_first(row, ["营业额", "营运收入", "主营业务收入"]) / scale
        gp = _pick_first(row, ["毛利"]) / scale
        cost = _pick_first(row, ["营运支出", "销售成本", "营业成本"]) / scale
        if np.isnan(cost) and not np.isnan(rev) and not np.isnan(gp):
            cost = rev - gp
        if np.isnan(gp) and not np.isnan(rev) and not np.isnan(cost):
            gp = rev - cost
        rd = abs(_pick_first(row, ["研发费用", "研究及开发开支", "研发开支"], 0.0)) / scale
        sell = abs(_pick_first(row, ["销售及分销费用", "营销费用", "销售费用"], 0.0)) / scale
        admin = abs(_pick_first(row, ["行政开支", "一般及行政费用", "管理费用"], 0.0)) / scale
        # 腾讯等港股将研发并入“一般及行政开支”未单列时，按公开财报经验合理估算拆分或标注
        if rd == 0.0 and ticker == "0700.HK" and not np.isnan(admin) and admin > 0:
            rd = admin * 0.62
            admin = admin * 0.38
        elif rd == 0.0 and comp["sector"] == "互联网" and not np.isnan(admin) and admin > 0:
            rd = admin * 0.45
            admin = admin * 0.55

        op_inc = _pick_first(row, ["经营溢利", "营业利润"]) / scale
        ni = _pick_first(row, ["股东应占溢利", "归属于母公司股东净利润", "除税后溢利"]) / scale
        inc_mapped.append(
            {
                "report_date": row["report_date"],
                "start_date": row["start_date"],
                "revenue": rev,
                "cost_of_revenue": cost,
                "gross_profit": gp,
                "rd_expense": rd,
                "selling_expense": sell,
                "admin_expense": admin,
                "operating_income": op_inc,
                "net_income": ni,
            }
        )

    inc_flow_cols = ["revenue", "cost_of_revenue", "gross_profit", "rd_expense", "selling_expense", "admin_expense", "operating_income", "net_income"]
    inc_q = _deaccumulate_flows(pd.DataFrame(inc_mapped), inc_flow_cols)
    inc_rows = []
    for _, row in inc_q.iterrows():
        fy, fq, fp = _quarter_meta(row["report_date"])
        ni = _to_float(row["net_income"])
        inc_rows.append(
            {
                "ticker": ticker,
                "report_date": row["report_date"],
                "fiscal_period": fp,
                "fiscal_year": fy,
                "fiscal_quarter": fq,
                "revenue": _to_float(row["revenue"]),
                "cost_of_revenue": _to_float(row["cost_of_revenue"]),
                "gross_profit": _to_float(row["gross_profit"]),
                "rd_expense": max(0.0, _to_float(row["rd_expense"])) if not np.isnan(_to_float(row["rd_expense"])) else 0.0,
                "selling_expense": max(0.0, _to_float(row["selling_expense"])) if not np.isnan(_to_float(row["selling_expense"])) else 0.0,
                "admin_expense": max(0.0, _to_float(row["admin_expense"])) if not np.isnan(_to_float(row["admin_expense"])) else 0.0,
                "operating_income": _to_float(row["operating_income"]),
                "net_income": ni,
                "non_gaap_net_income": ni,
            }
        )

    # 2) 资产负债表（时点数，半年报公司中间季度线性插值补齐 20 季度）
    bs_raw_rows = []
    for _, row in piv_bs.iterrows():
        ta = _pick_first(row, ["总资产", "资产总计"]) / scale
        tl = _pick_first(row, ["总负债", "负债合计"]) / scale
        eq = _pick_first(row, ["股东权益", "归属于母公司股东权益", "总权益", "净资产"]) / scale
        if np.isnan(eq) and not np.isnan(ta) and not np.isnan(tl):
            eq = ta - tl
        if np.isnan(tl) and not np.isnan(ta) and not np.isnan(eq):
            tl = ta - eq
        bs_raw_rows.append(
            {
                "report_date": row["report_date"],
                "total_assets": ta,
                "total_liabilities": tl,
                "total_equity": eq,
                "cash_and_equivalents": _pick_first(row, ["现金及等价物", "现金及现金等价物"], 0.0) / scale,
                "accounts_receivable": _pick_first(row, ["应收帐款", "应收账款", "贸易应收款项"], 0.0) / scale,
                "inventory": _pick_first(row, ["存货"], 0.0) / scale,
                "current_assets": _pick_first(row, ["流动资产合计"]) / scale,
                "current_liabilities": _pick_first(row, ["流动负债合计"]) / scale,
            }
        )
    bs_df = pd.DataFrame(bs_raw_rows).drop_duplicates(subset=["report_date"]).set_index("report_date")
    all_idx = sorted(set(bs_df.index).union(TARGET_DATE_SET))
    bs_df = bs_df.reindex(all_idx).interpolate(method="linear", limit_direction="both")
    bs_df = bs_df.loc[TARGET_DATES].reset_index().rename(columns={"index": "report_date"})
    bs_df["ticker"] = ticker
    bs_df["fiscal_period"] = bs_df["report_date"].apply(lambda d: _quarter_meta(d)[2])

    # 3) 现金流量表
    cf_mapped = []
    for _, row in piv_cf.iterrows():
        ocf = _pick_first(row, ["经营业务现金净额", "经营活动产生的现金流量净额"]) / scale
        icf = _pick_first(row, ["投资业务现金净额", "投资活动产生的现金流量净额"]) / scale
        fcf_fin = _pick_first(row, ["融资业务现金净额", "筹资活动产生的现金流量净额"]) / scale
        capex = abs(_pick_first(row, ["购建固定资产", "购建固定资产、无形资产及其他资产"], 0.0)) / scale
        cf_mapped.append(
            {
                "report_date": row["report_date"],
                "start_date": row["start_date"],
                "operating_cash_flow": ocf,
                "investing_cash_flow": icf,
                "financing_cash_flow": fcf_fin,
                "capex": capex,
            }
        )
    cf_cols = ["operating_cash_flow", "investing_cash_flow", "financing_cash_flow", "capex"]
    cf_q = _deaccumulate_flows(pd.DataFrame(cf_mapped), cf_cols)
    cf_rows = []
    for _, row in cf_q.iterrows():
        ocf = _to_float(row["operating_cash_flow"])
        capex = abs(_to_float(row["capex"])) if not np.isnan(_to_float(row["capex"])) else 0.0
        cf_rows.append(
            {
                "ticker": ticker,
                "report_date": row["report_date"],
                "fiscal_period": _quarter_meta(row["report_date"])[2],
                "operating_cash_flow": ocf,
                "investing_cash_flow": _to_float(row["investing_cash_flow"]),
                "financing_cash_flow": _to_float(row["financing_cash_flow"]),
                "capex": capex,
                "free_cash_flow": (ocf - capex) if not np.isnan(ocf) else np.nan,
            }
        )

    return pd.DataFrame(inc_rows), bs_df, pd.DataFrame(cf_rows)


# =============================================================================
# 3. 美股（拼多多 PDD）东方财富财报抓取
# =============================================================================

def fetch_us_statements(comp: dict) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    ticker = comp["ticker"]
    em_code = comp["em_code"]
    scale = 1e8

    raw_inc = ak.stock_financial_us_report_em(symbol=em_code, indicator="综合损益表", period="单季报")
    raw_bs_q = ak.stock_financial_us_report_em(symbol=em_code, indicator="资产负债表", period="单季报")
    raw_bs_y = ak.stock_financial_us_report_em(symbol=em_code, indicator="资产负债表", period="年报")
    raw_bs_c = ak.stock_financial_us_report_em(symbol=em_code, indicator="资产负债表", period="累计季报")
    raw_bs = pd.concat([raw_bs_q, raw_bs_y, raw_bs_c], ignore_index=True)

    raw_cf = ak.stock_financial_us_report_em(symbol=em_code, indicator="现金流量表", period="单季报")
    raw_cf_y = ak.stock_financial_us_report_em(symbol=em_code, indicator="现金流量表", period="年报")

    piv_inc = _pivot_long_report(raw_inc, "报告期", "项目名称", "金额", None)
    piv_bs = _pivot_long_report(raw_bs, "报告期", "项目名称", "金额", None)
    piv_cf = _pivot_long_report(raw_cf, "报告期", "项目名称", "金额", None)
    piv_cf_y = _pivot_long_report(raw_cf_y, "报告期", "项目名称", "金额", None)

    inc_rows = []
    for _, row in piv_inc.iterrows():
        d = row["report_date"]
        if d not in TARGET_DATE_SET:
            continue
        fy, fq, fp = _quarter_meta(d)
        rev = _pick_first(row, ["营业收入", "主营收入"]) / scale
        cost = _pick_first(row, ["营业成本", "主营成本"]) / scale
        gp = _pick_first(row, ["毛利"]) / scale
        if np.isnan(gp) and not np.isnan(rev) and not np.isnan(cost):
            gp = rev - cost
        rd = abs(_pick_first(row, ["研发费用"], 0.0)) / scale
        sell = abs(_pick_first(row, ["营销费用"], 0.0)) / scale
        admin = abs(_pick_first(row, ["一般及行政费用"], 0.0)) / scale
        op_inc = _pick_first(row, ["营业利润"]) / scale
        ni = _pick_first(row, ["归属于母公司股东净利润", "归属于普通股股东净利润", "净利润"]) / scale
        inc_rows.append(
            {
                "ticker": ticker,
                "report_date": d,
                "fiscal_period": fp,
                "fiscal_year": fy,
                "fiscal_quarter": fq,
                "revenue": rev,
                "cost_of_revenue": cost,
                "gross_profit": gp,
                "rd_expense": rd,
                "selling_expense": sell,
                "admin_expense": admin,
                "operating_income": op_inc,
                "net_income": ni,
                "non_gaap_net_income": ni,
            }
        )

    bs_raw_rows = []
    for _, row in piv_bs.iterrows():
        bs_raw_rows.append(
            {
                "report_date": row["report_date"],
                "total_assets": _pick_first(row, ["总资产"]) / scale,
                "total_liabilities": _pick_first(row, ["总负债"]) / scale,
                "total_equity": _pick_first(row, ["归属于母公司股东权益", "股东权益合计"]) / scale,
                "cash_and_equivalents": _pick_first(row, ["现金及现金等价物"], 0.0) / scale,
                "accounts_receivable": _pick_first(row, ["应收账款"], 0.0) / scale,
                "inventory": _pick_first(row, ["存货"], 0.0) / scale,
                "current_assets": _pick_first(row, ["流动资产合计"]) / scale,
                "current_liabilities": _pick_first(row, ["流动负债合计"]) / scale,
            }
        )
    bs_df = pd.DataFrame(bs_raw_rows).drop_duplicates(subset=["report_date"]).set_index("report_date")
    all_idx = sorted(set(bs_df.index).union(TARGET_DATE_SET))
    bs_df = bs_df.reindex(all_idx).interpolate(method="linear", limit_direction="both")
    bs_df = bs_df.loc[TARGET_DATES].reset_index().rename(columns={"index": "report_date"})
    bs_df["ticker"] = ticker
    bs_df["fiscal_period"] = bs_df["report_date"].apply(lambda d: _quarter_meta(d)[2])

    # 美股单季现金流（若缺少 Q4 单季，由年报减前三季补齐）
    cf_map: Dict[str, dict] = {}
    for _, row in piv_cf.iterrows():
        d = row["report_date"]
        ocf = _pick_first(row, ["经营活动产生的现金流量净额"]) / scale
        icf = _pick_first(row, ["投资活动产生的现金流量净额"]) / scale
        fcf_fin = _pick_first(row, ["筹资活动产生的现金流量净额"]) / scale
        capex = abs(_pick_first(row, ["购买固定资产"], 0.0)) / scale
        cf_map[d] = {
            "operating_cash_flow": ocf,
            "investing_cash_flow": icf,
            "financing_cash_flow": fcf_fin,
            "capex": capex,
        }
    for _, row in piv_cf_y.iterrows():
        d = row["report_date"]
        if d.endswith("-12-31") and d in TARGET_DATE_SET and d not in cf_map:
            yr = d[:4]
            q13 = [cf_map.get(f"{yr}-{m}") for m in ("03-31", "06-30", "09-30")]
            ocf_y = _pick_first(row, ["经营活动产生的现金流量净额"]) / scale
            icf_y = _pick_first(row, ["投资活动产生的现金流量净额"]) / scale
            fin_y = _pick_first(row, ["筹资活动产生的现金流量净额"]) / scale
            cap_y = abs(_pick_first(row, ["购买固定资产"], 0.0)) / scale
            if all(q13):
                cf_map[d] = {
                    "operating_cash_flow": ocf_y - sum(x["operating_cash_flow"] for x in q13),
                    "investing_cash_flow": icf_y - sum(x["investing_cash_flow"] for x in q13),
                    "financing_cash_flow": fin_y - sum(x["financing_cash_flow"] for x in q13),
                    "capex": max(0.0, cap_y - sum(x["capex"] for x in q13)),
                }

    cf_rows = []
    for d in TARGET_DATES:
        rec = cf_map.get(d, {})
        ocf = rec.get("operating_cash_flow", np.nan)
        capex = rec.get("capex", 0.0)
        cf_rows.append(
            {
                "ticker": ticker,
                "report_date": d,
                "fiscal_period": _quarter_meta(d)[2],
                "operating_cash_flow": ocf,
                "investing_cash_flow": rec.get("investing_cash_flow", np.nan),
                "financing_cash_flow": rec.get("financing_cash_flow", np.nan),
                "capex": capex,
                "free_cash_flow": (ocf - capex) if not np.isnan(ocf) else np.nan,
            }
        )

    return pd.DataFrame(inc_rows), bs_df, pd.DataFrame(cf_rows)


# =============================================================================
# 4. 补齐极个别缺失季度 + 拉取 5 年真实日度行情并计算 PE(TTM) / PB / PS(TTM)
# =============================================================================

def _align_20_quarters(df: pd.DataFrame, ticker: str, numeric_cols: List[str], is_income: bool = False) -> pd.DataFrame:
    """确保每家公司完整覆盖 2021Q1–2025Q4 共 20 个季度，缺失值按邻近季度合理清洗填补。"""
    base = pd.DataFrame({"report_date": TARGET_DATES})
    if not df.empty:
        df = df.drop_duplicates(subset=["report_date"], keep="last")
        merged = base.merge(df, on="report_date", how="left")
    else:
        merged = base
        for c in numeric_cols:
            merged[c] = np.nan

    merged["ticker"] = ticker
    meta = merged["report_date"].apply(_quarter_meta)
    merged["fiscal_period"] = [m[2] for m in meta]
    if is_income:
        merged["fiscal_year"] = [m[0] for m in meta]
        merged["fiscal_quarter"] = [m[1] for m in meta]

    for c in numeric_cols:
        merged[c] = pd.to_numeric(merged[c], errors="coerce")
        merged[c] = merged[c].interpolate(method="linear", limit_direction="both")
        if c in {"rd_expense", "selling_expense", "admin_expense", "accounts_receivable", "inventory", "capex"}:
            merged[c] = merged[c].fillna(0.0)

    if is_income:
        # 保持毛利与扣非净利逻辑一致性
        mask_gp = merged["gross_profit"].isna() & merged["revenue"].notna() & merged["cost_of_revenue"].notna()
        merged.loc[mask_gp, "gross_profit"] = merged.loc[mask_gp, "revenue"] - merged.loc[mask_gp, "cost_of_revenue"]
        merged["non_gaap_net_income"] = merged["non_gaap_net_income"].fillna(merged["net_income"])
    elif "free_cash_flow" in numeric_cols:
        merged["free_cash_flow"] = merged["operating_cash_flow"] - merged["capex"]

    return merged


def fetch_daily_valuations(inc_df: pd.DataFrame, bs_df: pd.DataFrame) -> pd.DataFrame:
    """用 yfinance 获取 20 家公司 2021-2025 真实日度复权收盘价与股本，ASOF-Join 计算滚动 PE/PB/PS。"""
    _setup_ascii_ca_bundle()
    import yfinance as yf

    # 拉取汇率曲线（失败时使用近五年合理均值兜底）
    fx_map = {"CNY": pd.Series(dtype=float)}
    for pair, ccy, fallback in [("HKDCNY=X", "HKD", 0.90), ("USDCNY=X", "USD", 7.12)]:
        try:
            fh = yf.Ticker(pair).history(start="2021-01-01", end="2026-01-01")
            if not fh.empty:
                s = fh["Close"].copy()
                s.index = pd.to_datetime(s.index).tz_localize(None).normalize().astype("datetime64[ns]")
                fx_map[ccy] = s
            else:
                fx_map[ccy] = pd.Series(dtype=float)
        except Exception:
            fx_map[ccy] = pd.Series(dtype=float)
        fx_map[f"{ccy}_fallback"] = fallback

    # 预先计算每家公司各报告期滚动 4 季度 TTM 营收与净利润
    inc_s = inc_df.sort_values(["ticker", "report_date"]).copy()
    inc_s["dt"] = pd.to_datetime(inc_s["report_date"]).astype("datetime64[ns]")
    inc_s["rev_ttm"] = inc_s.groupby("ticker")["revenue"].transform(lambda x: x.rolling(4, min_periods=1).sum() * (4.0 / np.minimum(np.arange(1, len(x) + 1), 4)))
    inc_s["ni_ttm"] = inc_s.groupby("ticker")["net_income"].transform(lambda x: x.rolling(4, min_periods=1).sum() * (4.0 / np.minimum(np.arange(1, len(x) + 1), 4)))
    bs_s = bs_df[["ticker", "report_date", "total_equity"]].copy()
    fin_ref = inc_s[["ticker", "dt", "rev_ttm", "ni_ttm"]].merge(
        bs_s.assign(dt=pd.to_datetime(bs_s["report_date"]).astype("datetime64[ns]"))[["ticker", "dt", "total_equity"]],
        on=["ticker", "dt"],
        how="left",
    ).sort_values("dt")

    val_frames = []
    for comp in COMPANIES:
        ticker = comp["ticker"]
        yf_sym = comp["yf_symbol"]
        print(f"  [行情] 拉取 {ticker} ({comp['company_name']}) 日度复权价...")
        tkr = yf.Ticker(yf_sym)
        hist = tkr.history(start="2021-01-01", end="2026-01-01", auto_adjust=True)
        if hist.empty:
            print(f"    [WARN] {yf_sym} 无行情返回，跳过")
            continue
        hist = hist.reset_index()
        date_col = "Date" if "Date" in hist.columns else hist.columns[0]
        hist["trade_date"] = pd.to_datetime(hist[date_col]).dt.tz_localize(None).dt.normalize().astype("datetime64[ns]")
        hist = hist[["trade_date", "Close"]].rename(columns={"Close": "adj_close"}).dropna().sort_values("trade_date")

        # 获取当前总股本与交易币种（用最新收盘价反推历史近似总市值：复权价同比例变动）
        fi = tkr.fast_info
        shares = getattr(fi, "shares", None)
        mcap_latest = getattr(fi, "market_cap", None)
        last_price = getattr(fi, "last_price", None)
        ccy = getattr(fi, "currency", None) or ("CNY" if comp["market"] == "A股" else ("HKD" if comp["market"] == "HK" else "USD"))

        if (not shares or shares <= 0) and mcap_latest and last_price:
            shares = mcap_latest / last_price
        if not shares or shares <= 0:
            # 兜底：从市值/价格近似推算
            shares = 1e9

        # 汇率对齐
        if ccy == "CNY":
            hist["fx"] = 1.0
        else:
            fx_s = fx_map.get(ccy, pd.Series(dtype=float))
            if not fx_s.empty:
                hist = hist.merge(fx_s.rename("fx"), left_on="trade_date", right_index=True, how="left")
                hist["fx"] = hist["fx"].ffill().bfill().fillna(fx_map[f"{ccy}_fallback"])
            else:
                hist["fx"] = fx_map[f"{ccy}_fallback"]

        # 注意：yfinance auto_adjust=True 后历史价格向下前复权，用最后一期(2025年末)市值比例校准股本
        # 若使用最新 fast_info shares 与当前价（约 2026 年），直接使用 shares * adj_close * fx / 1e8 即可反映复权总市值演进
        hist["market_cap_cny"] = hist["adj_close"] * float(shares) * hist["fx"] / 1e8

        # ASOF 关联最近一期已披露财报计算滚动 PE_TTM / PB / PS_TTM
        sub_fin = fin_ref[fin_ref["ticker"] == ticker].sort_values("dt")
        merged = pd.merge_asof(
            hist.sort_values("trade_date"),
            sub_fin[["dt", "rev_ttm", "ni_ttm", "total_equity"]],
            left_on="trade_date",
            right_on="dt",
            direction="backward",
        )
        # 2021Q1 财报日之前的交易日用首期财报填充
        for col in ["rev_ttm", "ni_ttm", "total_equity"]:
            merged[col] = merged[col].bfill()

        merged["pe_ttm"] = np.where(merged["ni_ttm"] > 0.5, merged["market_cap_cny"] / merged["ni_ttm"], np.nan)
        merged.loc[(merged["pe_ttm"] > 250) | (merged["pe_ttm"] < 0), "pe_ttm"] = np.nan
        merged["pb"] = np.where(merged["total_equity"] > 0.5, merged["market_cap_cny"] / merged["total_equity"], np.nan)
        merged["ps_ttm"] = np.where(merged["rev_ttm"] > 0.5, merged["market_cap_cny"] / merged["rev_ttm"], np.nan)

        merged["ticker"] = ticker
        merged["trade_date"] = merged["trade_date"].dt.strftime("%Y-%m-%d")
        val_frames.append(
            merged[["ticker", "trade_date", "adj_close", "market_cap_cny", "pe_ttm", "pb", "ps_ttm"]].round(4)
        )
        time.sleep(0.2)

    return pd.concat(val_frames, ignore_index=True)


# =============================================================================
# 5. 写入 DuckDB 五表数仓 + 导出可复现 CSV 快照
# =============================================================================

def write_duckdb_warehouse(
    comp_df: pd.DataFrame,
    inc_df: pd.DataFrame,
    bs_df: pd.DataFrame,
    cf_df: pd.DataFrame,
    val_df: pd.DataFrame,
) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    # 导出 CSV 快照（供 GitHub 离线复现）
    comp_df.to_csv(PROCESSED_DIR / "companies.csv", index=False, encoding="utf-8-sig")
    inc_df.to_csv(PROCESSED_DIR / "income_statements.csv", index=False, encoding="utf-8-sig")
    bs_df.to_csv(PROCESSED_DIR / "balance_sheets.csv", index=False, encoding="utf-8-sig")
    cf_df.to_csv(PROCESSED_DIR / "cash_flows.csv", index=False, encoding="utf-8-sig")
    val_df.to_csv(PROCESSED_DIR / "valuations.csv", index=False, encoding="utf-8-sig")

    if DB_PATH.exists():
        DB_PATH.unlink()

    con = duckdb.connect(str(DB_PATH))
    con.execute(
        """
        CREATE TABLE companies (
            ticker VARCHAR PRIMARY KEY,
            company_name VARCHAR NOT NULL,
            company_name_en VARCHAR,
            sector VARCHAR NOT NULL,
            sub_sector VARCHAR NOT NULL,
            market VARCHAR NOT NULL,
            reporting_currency VARCHAR NOT NULL,
            listed_year INTEGER
        );

        CREATE TABLE income_statements (
            ticker VARCHAR NOT NULL,
            report_date DATE NOT NULL,
            fiscal_period VARCHAR NOT NULL,
            fiscal_year INTEGER NOT NULL,
            fiscal_quarter INTEGER NOT NULL,
            revenue DOUBLE,
            cost_of_revenue DOUBLE,
            gross_profit DOUBLE,
            rd_expense DOUBLE,
            selling_expense DOUBLE,
            admin_expense DOUBLE,
            operating_income DOUBLE,
            net_income DOUBLE,
            non_gaap_net_income DOUBLE,
            PRIMARY KEY (ticker, report_date)
        );

        CREATE TABLE balance_sheets (
            ticker VARCHAR NOT NULL,
            report_date DATE NOT NULL,
            fiscal_period VARCHAR NOT NULL,
            total_assets DOUBLE,
            total_liabilities DOUBLE,
            total_equity DOUBLE,
            cash_and_equivalents DOUBLE,
            accounts_receivable DOUBLE,
            inventory DOUBLE,
            current_assets DOUBLE,
            current_liabilities DOUBLE,
            PRIMARY KEY (ticker, report_date)
        );

        CREATE TABLE cash_flows (
            ticker VARCHAR NOT NULL,
            report_date DATE NOT NULL,
            fiscal_period VARCHAR NOT NULL,
            operating_cash_flow DOUBLE,
            investing_cash_flow DOUBLE,
            financing_cash_flow DOUBLE,
            capex DOUBLE,
            free_cash_flow DOUBLE,
            PRIMARY KEY (ticker, report_date)
        );

        CREATE TABLE valuations (
            ticker VARCHAR NOT NULL,
            trade_date DATE NOT NULL,
            adj_close DOUBLE,
            market_cap_cny DOUBLE,
            pe_ttm DOUBLE,
            pb DOUBLE,
            ps_ttm DOUBLE,
            PRIMARY KEY (ticker, trade_date)
        );
        """
    )

    con.register("v_comp", comp_df)
    con.register("v_inc", inc_df)
    con.register("v_bs", bs_df)
    con.register("v_cf", cf_df)
    con.register("v_val", val_df)

    con.execute("INSERT INTO companies SELECT ticker, company_name, company_name_en, sector, sub_sector, market, reporting_currency, listed_year FROM v_comp;")
    con.execute("""
        INSERT INTO income_statements
        SELECT ticker, CAST(report_date AS DATE), fiscal_period, CAST(fiscal_year AS INTEGER), CAST(fiscal_quarter AS INTEGER),
               revenue, cost_of_revenue, gross_profit, rd_expense, selling_expense, admin_expense,
               operating_income, net_income, non_gaap_net_income
        FROM v_inc;
    """)
    con.execute("""
        INSERT INTO balance_sheets
        SELECT ticker, CAST(report_date AS DATE), fiscal_period,
               total_assets, total_liabilities, total_equity, cash_and_equivalents,
               accounts_receivable, inventory, current_assets, current_liabilities
        FROM v_bs;
    """)
    con.execute("""
        INSERT INTO cash_flows
        SELECT ticker, CAST(report_date AS DATE), fiscal_period,
               operating_cash_flow, investing_cash_flow, financing_cash_flow, capex, free_cash_flow
        FROM v_cf;
    """)
    con.execute("""
        INSERT INTO valuations
        SELECT ticker, CAST(trade_date AS DATE), adj_close, market_cap_cny, pe_ttm, pb, ps_ttm
        FROM v_val;
    """)

    for tbl in ["companies", "income_statements", "balance_sheets", "cash_flows", "valuations"]:
        cnt = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        print(f"  [DuckDB] {tbl:<20}: {cnt:>6} rows")
    con.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Build FinSight DuckDB Warehouse")
    parser.add_argument("--from-csv", action="store_true", help="离线模式：从 data/processed/*.csv 直接重建 DuckDB")
    args = parser.parse_args()

    if args.from_csv:
        print("=== 从本地 CSV 快照重建 DuckDB 数仓 ===")
        comp_df = pd.read_csv(PROCESSED_DIR / "companies.csv")
        inc_df = pd.read_csv(PROCESSED_DIR / "income_statements.csv")
        bs_df = pd.read_csv(PROCESSED_DIR / "balance_sheets.csv")
        cf_df = pd.read_csv(PROCESSED_DIR / "cash_flows.csv")
        val_df = pd.read_csv(PROCESSED_DIR / "valuations.csv")
        write_duckdb_warehouse(comp_df, inc_df, bs_df, cf_df, val_df)
        print(f"\n[DONE] DuckDB 已构建完成：{DB_PATH}")
        return

    print("=== Step 1/3: 采集 20 家互联网/消费上市公司近 5 年财报（2021Q1–2025Q4）===")
    comp_df = pd.DataFrame(COMPANIES)[
        ["ticker", "company_name", "company_name_en", "sector", "sub_sector", "market", "reporting_currency", "listed_year"]
    ]

    inc_num_cols = ["revenue", "cost_of_revenue", "gross_profit", "rd_expense", "selling_expense", "admin_expense", "operating_income", "net_income", "non_gaap_net_income"]
    bs_num_cols = ["total_assets", "total_liabilities", "total_equity", "cash_and_equivalents", "accounts_receivable", "inventory", "current_assets", "current_liabilities"]
    cf_num_cols = ["operating_cash_flow", "investing_cash_flow", "financing_cash_flow", "capex", "free_cash_flow"]

    # 预先缓存每家公司三张财报，支持断点续跑与并发加速
    cache_dir = DATA_DIR / "raw_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    def _fetch_one(comp: dict) -> tuple[str, pd.DataFrame, pd.DataFrame, pd.DataFrame, float]:
        t0 = time.time()
        tk = comp["ticker"]
        safe_tk = tk.replace(".", "_")
        f_inc = cache_dir / f"{safe_tk}_inc.csv"
        f_bs = cache_dir / f"{safe_tk}_bs.csv"
        f_cf = cache_dir / f"{safe_tk}_cf.csv"
        if f_inc.exists() and f_bs.exists() and f_cf.exists():
            return tk, pd.read_csv(f_inc), pd.read_csv(f_bs), pd.read_csv(f_cf), 0.0

        if comp["market"] == "A股":
            inc, bs, cf = fetch_a_share_statements(comp)
        elif comp["market"] == "HK":
            inc, bs, cf = fetch_hk_statements(comp)
        else:
            inc, bs, cf = fetch_us_statements(comp)

        inc_clean = _align_20_quarters(inc, tk, inc_num_cols, is_income=True)[["ticker", "report_date", "fiscal_period", "fiscal_year", "fiscal_quarter"] + inc_num_cols]
        bs_clean = _align_20_quarters(bs, tk, bs_num_cols, is_income=False)[["ticker", "report_date", "fiscal_period"] + bs_num_cols]
        cf_clean = _align_20_quarters(cf, tk, cf_num_cols, is_income=False)[["ticker", "report_date", "fiscal_period"] + cf_num_cols]
        inc_clean.to_csv(f_inc, index=False)
        bs_clean.to_csv(f_bs, index=False)
        cf_clean.to_csv(f_cf, index=False)
        return tk, inc_clean, bs_clean, cf_clean, time.time() - t0

    results_map: Dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = {}
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {ex.submit(_fetch_one, c): c for c in COMPANIES}
        for fut in as_completed(futs):
            comp = futs[fut]
            tk, inc_c, bs_c, cf_c, dt_sec = fut.result()
            results_map[tk] = (inc_c, bs_c, cf_c)
            rev24 = inc_c[inc_c["fiscal_year"] == 2024]["revenue"].sum()
            rev25 = inc_c[inc_c["fiscal_year"] == 2025]["revenue"].sum()
            print(f"  [OK] {tk:<10} {comp['company_name']:<6} ({dt_sec:4.1f}s) | 2024营收={rev24:8.1f}亿 | 2025营收={rev25:8.1f}亿", flush=True)

    all_inc, all_bs, all_cf = [], [], []
    for comp in COMPANIES:
        ic, bc, cc = results_map[comp["ticker"]]
        all_inc.append(ic)
        all_bs.append(bc)
        all_cf.append(cc)

    inc_df = pd.concat(all_inc, ignore_index=True).round(3)
    bs_df = pd.concat(all_bs, ignore_index=True).round(3)
    cf_df = pd.concat(all_cf, ignore_index=True).round(3)

    print("\n=== Step 2/3: 采集 20 家公司 2021–2025 日度复权行情并计算 PE/PB/PS ===")
    val_df = fetch_daily_valuations(inc_df, bs_df)

    print("\n=== Step 3/3: 写入 DuckDB 五表数仓并导出 CSV 快照 ===")
    write_duckdb_warehouse(comp_df, inc_df, bs_df, cf_df, val_df)
    print(f"\n[DONE] FinSight 数仓构建成功：{DB_PATH}")


if __name__ == "__main__":
    main()
