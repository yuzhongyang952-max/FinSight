# FinSight｜上市公司财报与行业研究 SQL 智能分析平台

![Python 3.12](https://img.shields.io/badge/Python-3.12-306998?style=flat-square&logo=python&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-SQL-172033?style=flat-square&logo=duckdb&logoColor=FFD648)
![Streamlit](https://img.shields.io/badge/Streamlit-1.68%2B-1D4ED8?style=flat-square&logo=streamlit&logoColor=white)
[![License MIT](https://img.shields.io/badge/License-MIT-047857?style=flat-square)](LICENSE)
[![Live Demo](https://img.shields.io/badge/Live_Demo-Streamlit_Cloud-059669?style=flat-square&logo=streamlit&logoColor=white)](https://finsight-neacn6u4xc6zzaovag87ka.streamlit.app/)

**[无需安装，点击直接在线体验（内置免 Key 本地问数模式）](https://finsight-neacn6u4xc6zzaovag87ka.streamlit.app/)**

> 基于 **DuckDB 多表数仓 + 标准化财务 SQL 指标库 + Scipy 统计学检验 + Streamlit/ECharts + Text-to-SQL** 的开源行业研究与财报对比分析工具。  
> 覆盖 **互联网（10 家）与消费（10 家）共 20 家代表上市公司 2021Q1–2025Q4 近 5 年真实季报与日度估值数据**。

## 在线界面预览

**经营与估值看板** · 选择赛道和年度，对比公司盈利能力，查看最新 PE 在近五年中的位置。

![经营与估值看板，展示四项核心指标、杜邦 ROE 与销售净利率对比、五年 PE 历史分位](docs/screenshots/dashboard_overview.png)

**AI 自然语言问数** · 点击「消费股盈利能力」，即可核对本地引擎生成的只读 SQL，查看四家公司五年的毛利率走势。

![消费股盈利能力问数实拍，包含只读校验、完整 SQL 和毛利率趋势图](docs/screenshots/ai_text_to_sql.png)

**SQL 工作台** · 选择专题脚本或编写查询，按 `Ctrl + Enter` 执行并导出 CSV。

![SQL 工作台的深色编辑器、只读校验和查询结果](docs/screenshots/sql_workbench.png)

---

## 一、项目背景与解决的问题

在互联网与消费行业基本面对比研究中，常规分析流程面临三类痛点：
1. **跨市场财报口径不统一**：A 股（单季报）、港股（累计季报/半年报、阿里 3 月财年）与美股（US GAAP）报表格式、披露频率与币种混杂，手工整理易出错；
2. **分析脚本难以复用**：杜邦 ROE、滚动 PE/PB 历史分位数、净现比背离预警等指标频繁重复计算，缺乏统一的 SQL 口径定义；
3. **直接问大模型查财报易产生幻觉**：通用大模型常编造财务数字或写错字段，需要通过“Schema + 指标词典注入 + 只读 SQL 校验”将取数交给确定性数据库引擎完成。

**FinSight** 完整跑通了 **公开数据采集清洗 → DuckDB 五表建模 → SQL 指标分析 → Python 假设检验 → Web 看板与 Text-to-SQL 问数** 全流程。

---

## 二、系统架构与五表数据模型

```mermaid
flowchart LR
    A["公开财报与行情数据源\n(东方财富 A/HK/US + Yahoo Finance)"] --> B["ETL 清洗与口径统一\n(累计转单季 / 半年报守恒拆分 / 币种统一亿元RMB)"]
    B --> C["DuckDB 五表分析库\n(data/finsight.duckdb)"]
    C --> D["6 套标准化 SQL 专题脚本\n(CTE / LAG / RANK / PERCENT_RANK)"]
    C --> E["Python 统计检验模块\n(Pandas + Scipy t检验/U检验/相关性)"]
    C --> F["Text-to-SQL 问数与只读护栏\n(Schema+口径词典注入 + SELECT校验)"]
    D --> G["Streamlit + ECharts 交互看板\n& Markdown 行业对比简报导出"]
    E --> G
    F --> G
```

### DuckDB 五张核心关联表（`data/finsight.duckdb`）

| 表名 | 记录数 | 主键 | 核心内容说明 |
| :--- | :---: | :--- | :--- |
| `companies` | 20 | `ticker` | 20 家公司代码、名称、赛道（互联网/消费）、细分行业、上市地与原币种 |
| `income_statements` | 400 | `(ticker, report_date)` | 2021Q1–2025Q4 单季营收、成本、毛利、研发/销售/管理费用、归母净利与扣非净利（亿元 RMB） |
| `balance_sheets` | 400 | `(ticker, report_date)` | 季度总资产、总负债、归母净资产、货币资金、应收账款、存货、流动资产/负债（亿元 RMB） |
| `cash_flows` | 400 | `(ticker, report_date)` | 单季经营现金流（OCF）、投资/筹资现金流、资本开支（CapEx）与自由现金流（FCF） |
| `valuations` | 24,269 | `(ticker, trade_date)` | 2021–2025 日度前复权价、人民币总市值、滚动 `PE(TTM)`、`PB`、`PS(TTM)` |

> **20 家覆盖标的**：  
> - **互联网（10 家）**：腾讯控股、阿里巴巴、拼多多、美团、京东集团、网易、百度集团、快手、哔哩哔哩、携程集团  
> - **消费（10 家）**：贵州茅台、五粮液、伊利股份、农夫山泉、美的集团、海尔智家、安踏体育、泡泡玛特、海天味业、青岛啤酒

---

## 三、核心 SQL 指标库（`sql/` 目录）

所有核心分析均沉淀为可独立复用的规范化 DuckDB SQL 脚本：

| 脚本路径 | 业务专题 | 核心 SQL 语法与考察点 |
| :--- | :--- | :--- |
| [sql/01_dupont_roe.sql](sql/01_dupont_roe.sql) | 杜邦 ROE 三因子拆解与赛道排名 | 多表 `JOIN`、年度聚合 `CTE`、`LAG()` 期初期末平均资产、`RANK() OVER()` |
| [sql/02_growth_yoy_qoq.sql](sql/02_growth_yoy_qoq.sql) | 营收与扣非净利同环比增速及 TTM | `LAG(col, 1)` 环比、`LAG(col, 4)` 同比、`ROWS BETWEEN 3 PRECEDING` 滚动 TTM |
| [sql/03_expense_ratio_ranking.sql](sql/03_expense_ratio_ranking.sql) | 毛利率、研发与销售费用率横向排名 | `DENSE_RANK() OVER()`、`AVG() OVER()` 计算同赛道超额偏离 |
| [sql/04_valuation_percentile.sql](sql/04_valuation_percentile.sql) | 滚动 PE(TTM) 与 PB 近 5 年分位数 | `PERCENT_RANK()`、`MEDIAN() OVER()`、`ROW_NUMBER()` 最新估值区间判定 |
| [sql/05_financial_anomalies.sql](sql/05_financial_anomalies.sql) | 财务异常预警筛选（现金流/应收/存货） | 四表关联、净现比 `< 0.7` 背离、应收/存货增速剪刀差打分与风险标签拼接 |
| [sql/06_sector_benchmark.sql](sql/06_sector_benchmark.sql) | 消费 vs 互联网两大赛道中枢对比 | 五表综合聚合、均值与中位数（`MEDIAN`）双口径年度对照 |

---

## 四、基于 2021–2025 真实数据的核心统计发现

运行 `python -m analysis.sector_stats` 可自动复现完整假设检验并导出 [reports/industry_comparison_report.md](reports/industry_comparison_report.md)：

### 1. 消费 vs 互联网结构性差异检验（2021–2025 年度面板）

| 指标 | 消费均值 | 互联网均值 | Mann-Whitney U 检验 p 值 | 显著性 |
| :--- | :---: | :---: | :---: | :---: |
| 净利率 (%) | 20.86 | 8.93 | 0.0037 | `*** (p<0.01)` |
| 研发费用率 (%) | 1.21 | 13.65 | < 0.0001 | `*** (p<0.01)` |
| 净资产收益率 ROE (%) | 24.63 | 5.65 | < 0.0001 | `*** (p<0.01)` |
| 经营现金流转化率 (净现比) | 1.36 | 1.91 | 0.0287 | `** (p<0.05)` |
| 年度估值中枢 PB | 6.92 | 3.96 | 0.0008 | `*** (p<0.01)` |

![消费与互联网核心财务与估值分布箱线图](reports/figures/sector_boxplot_comparison.png)

### 2. 估值驱动因子显著发现
- **PB-ROE 强正相关**：20 家公司近 5 年 ROE 与年度估值中枢 PB 的 Spearman 相关系数 `rho = 0.475`（`p < 0.0001 ***`）；
- **成长性与毛利支撑估值**：营收同比增速与 PE(TTM)（`rho = 0.235, p = 0.043`）及 PB（`rho = 0.340, p = 0.0021`）均呈显著正相关；
- **2025 盈利与估值象限分布**：

![2025 年代表上市公司 ROE 与 PE 定位图](reports/figures/roe_vs_pe_quadrant.png)

---

## 五、Text-to-SQL 安全机制与防幻觉设计

在 `core/sql_guard.py` 与 `core/text_to_sql.py` 中实现了四层保障：
1. **Schema 与业务口径注入**：将 `config/metrics_dict.json` 中的 5 张表字段及统一口径（如净现比、杜邦 ROE、PE 分位公式）注入 System Prompt；
2. **严格只读校验（SQL Guard）**：通过 `sqlparse` 拦截多语句注入、禁止 `DROP/DELETE/UPDATE/INSERT/ALTER/COPY` 等写操作及 DuckDB 外部文件读取函数，并自动附加 `LIMIT` 上限；
3. **执行报错自动修复**：LLM 模式下若生成 SQL 在 DuckDB 报错，自动回传报错信息触发 1 次 Self-Correction 修正；
4. **免 API Key 本地演示模式**：未配置大模型 API Key 时自动启用本地意图解析与动态 SQL 组装引擎，克隆仓库后无需付费 Key 即可完整体验问数、查库、出图与简报导出。

---

## 六、快速开始

### 1. 启动本地看板

建议使用 Python 3.12 虚拟环境。仓库已包含 `data/finsight.duckdb`，克隆后可以直接启动看板并使用免 Key 本地问数。

```bash
git clone https://github.com/yuzhongyang952-max/FinSight.git
cd FinSight
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

如需使用大模型，可在本地复制 `.env.example` 为 `.env`，填写对应服务的 API Key，或在侧栏输入。浏览器需要联网加载 ECharts 图表脚本。

### 2. 部署到 Streamlit Community Cloud

选择仓库 `yuzhongyang952-max/FinSight`、分支 `main` 和入口 `app.py`，在高级设置中选择 Python 3.12。使用仓库根目录的 `requirements.txt` 安装运行依赖。应用以只读方式打开随仓库提供的数据库。

### 3. 可选：重建或更新数仓

先停止本地应用，释放数据库连接。`requirements-etl.txt` 包含运行依赖和采集工具。离线重建与在线更新共用同一脚本，两种方式均需安装这份清单。

```bash
python -m pip install -r requirements-etl.txt

# 方式 A：从 data/processed/ 的 CSV 快照离线重建
python etl/build_warehouse.py --from-csv

# 方式 B：从东方财富和 Yahoo Finance 重新采集
python etl/build_warehouse.py
```

### 4. 运行测试和统计报告

```bash
python tests/test_finsight.py
python -m analysis.sector_stats
```

在 Linux 上重新生成中文静态图表时，请安装支持中文的字体，如 Noto Sans CJK SC。

---

## 七、目录结构

```text
FinSight/
├── app.py                              # Streamlit + ECharts 四模块 Web 分析平台
├── requirements.txt                    # 看板与测试运行依赖
├── requirements-etl.txt                # 运行依赖与数据采集工具
├── docs/screenshots/                   # README 界面实拍图
├── .env.example                        # 大模型 API 环境变量示例
├── config/
│   └── metrics_dict.json               # 五表 Schema 与业务指标口径词典（注入 Text-to-SQL）
├── etl/
│   ├── companies_meta.py               # 20 家互联网/消费上市公司元数据与代码映射
│   └── build_warehouse.py              # 多市场财报/行情 ETL 与 DuckDB 五表建库脚本
├── sql/
│   ├── 01_dupont_roe.sql               # 杜邦 ROE 三因子拆解与赛道排名
│   ├── 02_growth_yoy_qoq.sql           # 营收与扣非净利同环比增速及 TTM
│   ├── 03_expense_ratio_ranking.sql    # 毛利率、研发/销售费用率横向排名
│   ├── 04_valuation_percentile.sql     # 滚动 PE/PB 近 5 年历史分位数
│   ├── 05_financial_anomalies.sql      # 现金流背离与应收/存货异常预警
│   └── 06_sector_benchmark.sql         # 消费 vs 互联网两大赛道中枢对比
├── core/
│   ├── db.py                           # DuckDB 只读查询与 SQL 专题注册
│   ├── sql_guard.py                    # 单条 SELECT/WITH 只读 SQL 安全校验器
│   ├── text_to_sql.py                  # Text-to-SQL 引擎、自愈修复与简报导出
│   └── charts.py                       # ECharts 5 原生交互图表封装
├── analysis/
│   └── sector_stats.py                 # Pandas + Scipy 假设检验、相关性分析与绘图
├── tests/
│   └── test_finsight.py                # 端到端自动化验证测试
├── data/
│   ├── finsight.duckdb                 # DuckDB 五表数仓
│   └── processed/                      # 5 张清洗后规范 CSV 快照（支持离线重建）
└── reports/
    ├── industry_comparison_report.md   # 自动生成的行业统计对比报告底稿
    └── figures/                        # 高清统计对比图表
```

## License

MIT License
