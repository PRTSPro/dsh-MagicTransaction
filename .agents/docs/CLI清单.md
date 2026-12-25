# CLI 清单（机械生成，勿手改）

> 生成：`%PY% scripts\v2\质检\CLI体检.py --write-doc`；校验：`--check-doc`
> 判据：同脚本（门禁「CLI 契约」域）。规范正本：`.agents\docs\CLI接口规范.md`。
> ⚠️ 本清单是**发现入口**，不是「合格证书」：判据状态看 `--check` 的红/绿。

## 0. 怎么调（Agent 最短路径）

- **统一入口（首选）**：`%PY% scripts\v2\adata.py <域> <动词> [参数…]`（`adata help` 列默认面（隐藏 `一次性`，`--all` 全列）；`adata which <域> <动词>` 打印真实命令；域/命令的唯一真相 = `scripts\v2\CLI注册表.py`，门禁「CLI 注册表」域判双向一致）
- Python 脚本：`%PY% <路径> [--json] [--help]`（`%PY%` = `E:\A-data\.venv\Scripts\python.exe`）
- Rust 二进制：`md_tools <子命令> [--json]`（制品 `scripts\md_tools\target\release\md_tools.exe`）
- 机器输出：`--json` → stdout 末行 envelope `{schema:1, ok, command, data|error}`；退出码 0/1/2/3
- 人读输出：一般走 stdout（Rust 侧 stderr）；`--help` 打用法退 0；未知旗标退 2

## 1. md_tools 子命令（11 个在役 + 1 个已退役（调用即 rejected），Rust）

| 子命令 | 怎么发现 |
|:--|:--|
| `alpha` | `md_tools alpha --help` |
| `archive-month` | `md_tools archive-month --help` |
| `backup` | `md_tools backup --help` |
| `build-biz` | `md_tools build-biz --help` |
| `build-ind` | `md_tools build-ind --help` |
| `crypto` | `md_tools crypto --help` |
| `kb` | `md_tools kb --help` |
| `lake-maintain` | `md_tools lake-maintain --help` |
| `mirror`（已退役） | `md_tools mirror --help` |
| `query-ind` | `md_tools query-ind --help` |
| `rep` | `md_tools rep --help` |
| `status` | `md_tools status --help` |

## 2. scripts\v2 Python CLI

| 域 | 稳定性 | 入口 | 命令 | 类型 | 写数据 | dry-run | `--json` | envelope | 说明 |
|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|
| data | 稳定 | `scripts/v2/adata.py` | `%PY% scripts\v2\adata.py` | literal | — | — | ✓ | ✓ | adata —— **统一命令入口**（2026-10-20 CLI 升级轮批 A）。 |
| app | 工作台 | `scripts/v2/交付图表.py` | `%PY% scripts\v2\交付图表.py` | guard | — | — | ✓ | ✓ | 交付图表 —— 老板要的「**总收益（金额 + 百分比）** + **月度收益热力图**」的固定 |
| data | 稳定 | `scripts/v2/内存守卫.py` | `%PY% scripts\v2\内存守卫.py` | argparse | — | — | ✓ | ✓ | 内存守卫 —— 全系统顶层约束：**任何操作不得让系统内存占用超过 85%**（老板 2026- |
| data | 稳定 | `scripts/v2/原始层.py` | `%PY% scripts\v2\原始层.py` | guard | — | — | ✓ | ✓ | 原始层（Source Raw Layer）—— **源返回的原样字节** 的落盘正本。 |
| data | 稳定 | `scripts/v2/回看.py` | `%PY% scripts\v2\回看.py` | argparse | — | ✓ | ✓ | ✓ | 回看与自我优化 —— 一个模块管两件资产：① **DSH 会话归档** ② **操作台账（含结果 |
| data | 稳定 | `scripts/v2/备份删除窗口.py` | `%PY% scripts\v2\备份删除窗口.py` | argparse | — | — | ✓ | ✓ | 备份删除窗口 —— 把快照删除放进**周末夜间的一次性 Windows 任务**里（老板 202 |
| data | 稳定 | `scripts/v2/复盘.py` | `%PY% scripts\v2\复盘.py` | argparse | — | — | ✓ | ✓ | 复盘日报 —— 把「今天一天的工作」按 **日 × 模式（开发 / 生产）** 拼成证据包，并管 |
| app | 实验 | `scripts/v2/实盘数据面.py` | `%PY% scripts\v2\实盘数据面.py` | argparse | W | — | ✓ | ✓ | 实盘数据面.py —— 在服务器侧建一套**最小数据集**（迷你 lake），供 A 股伪实盘容 |
| data | 稳定 | `scripts/v2/工作区归档.py` | `%PY% scripts\v2\工作区归档.py` | argparse | — | — | ✓ | ✓ | 工作区归档.py —— 把工作区里**已冷却**的任务目录搬到 G 盘归档区，原路径留 junc |
| data | 稳定 | `scripts/v2/日志.py` | `%PY% scripts\v2\日志.py` | literal | — | — | ✓ | ✓ | 统一日志系统（Python 侧内核 + 查询 CLI）—— 契约正本 .agents\docs\ |
| data | 稳定 | `scripts/v2/日更机械.py` | `%PY% scripts\v2\日更机械.py` | argparse | — | ✓ | ✓ | ✓ | 日更机械 —— **确定性步骤的编排器**（挂 Windows 计划任务，不依赖任何 AI 会话 |
| data | 工作台 | `scripts/v2/沟通台账.py` | `%PY% scripts\v2\沟通台账.py` | guard | — | — | ✓ | ✓ | 沟通台账.py —— 幕僚模式（`staff`）的跨会话需求台账载体。 |
| data | 工作台 | `scripts/v2/研报规则.py` | `%PY% scripts\v2\研报规则.py` | guard | — | — | — | — | 研报域公共规则（ducklake_rep）：**落地脚本与质检/汇总共用一份口径**。 |
| data | 稳定 | `scripts/v2/缺陷单.py` | `%PY% scripts\v2\缺陷单.py` | literal | — | — | ✓ | ✓ | 缺陷单.py —— 缺陷单库（`工作区\缺陷单\<YYYYMMDD>-NN\`）的列单/出单/关 |
| data | 稳定 | `scripts/v2/补拉原始层.py` | `%PY% scripts\v2\补拉原始层.py` | guard | — | ✓ | ✓ | ✓ | 原始层补拉 —— 凌晨无人值守任务的正本（"lake 有、原始层缺"的日子逐域回填）。 |
| data | 稳定 | `scripts/v2/路径.py` | `%PY% scripts\v2\路径.py` | guard | — | — | ✓ | ✓ | 三层架构路径 **单一来源**（2026-10-17 老板令：原始层 / 事实层迁 D 盘）。 |
| qc | 稳定 | `scripts/v2/进程树.py` | `%PY% scripts\v2\进程树.py` | guard | — | — | ✓ | ✓ | 进程树.py —— **Windows 进程树收尾的唯一实现**：父进程怎么死的，整棵子树都跟着 |
| app | 实验 | `scripts/v2/远端实盘.py` | `%PY% scripts\v2\远端实盘.py` | argparse | — | ✓ | ✓ | ✓ | 远端实盘.py —— **控制面**：本机操控服务器上的实盘容器（唯一入口）。 |
| app | 实验 | `scripts/v2/远端部署.py` | `%PY% scripts\v2\远端部署.py` | argparse | — | — | ✓ | ✓ | 远端部署.py —— 实盘服务器的**首次部署 / 灾难恢复 / 凭据核验**工具。 |
| land | 工作台 | `scripts/v2/落地/ETF公司行为.py` | `%PY% scripts\v2\落地\ETF公司行为.py` | argparse | — | ✓ | ✓ | ✓ | ETF 公司行为（分红 / 份额折算）事件表落地 —— 2026-10-11 |
| land | 稳定 | `scripts/v2/落地/ETF日更.py` | `%PY% scripts\v2\落地\ETF日更.py` | argparse | — | ✓ | ✓ | ✓ | ETF 日更（拉取职责，Python 允许）—— 腾讯 fqkline（bfq 价量 + qfq |
| land | 工作台 | `scripts/v2/落地/TradFi日更.py` | `%PY% scripts\v2\落地\TradFi日更.py` | argparse | W | ✓ | ✓ | ✓ | TradFi 永续日更（币安 U 本位 TradFi：美股/港股/商品/外汇）—— 阶段 A |
| land | 稳定 | `scripts/v2/落地/东财落地.py` | `%PY% scripts\v2\落地\东财落地.py` | argparse | W | ✓ | ✓ | ✓ | 东财数据中心落地（龙虎榜 / 两融 / 大宗 / 解禁 / 股东户数 / 分红）—— 表族一次拉 |
| land | 工作台 | `scripts/v2/落地/中证成分区间重建.py` | `%PY% scripts\v2\落地\中证成分区间重建.py` | argparse | W | ✓ | — | — | 中证成分区间重建(调样公告链 → ducklake_pools.index_cons_histo |
| land | 工作台 | `scripts/v2/落地/中证调样公告落地.py` | `%PY% scripts\v2\落地\中证调样公告落地.py` | argparse | — | — | — | — | 中证指数调样公告落地(csindex 官网 → 元数据/中证调样公告/) |
| land | 工作台 | `scripts/v2/落地/交易日历刷新.py` | `%PY% scripts\v2\落地\交易日历刷新.py` | argparse | — | ✓ | ✓ | ✓ | 交易日历刷新（2026-10-05 全项目 review ASHARE-PIPE-01 的**写 |
| land | 工作台 | `scripts/v2/落地/公告PDF归档.py` | `%PY% scripts\v2\落地\公告PDF归档.py` | guard | W | ✓ | ✓ | ✓ | ⑬ 落地_公告PDF归档(巨潮静态服务器 → E:\A-data\ann_pdf\) |
| land | 稳定 | `scripts/v2/落地/公告事件派生.py` | `%PY% scripts\v2\落地\公告事件派生.py` | guard | W | ✓ | ✓ | ✓ | ⑧d 落地_公告事件派生(ducklake_ann.ann_master → ducklake_ |
| land | 稳定 | `scripts/v2/落地/公告日更.py` | `%PY% scripts\v2\落地\公告日更.py` | guard | W | ✓ | ✓ | ✓ | ⑧c 落地_公告日更(巨潮全量公告 → ducklake_ann + 正文 markdown) |
| land | 工作台 | `scripts/v2/落地/分钟单位修正_688.py` | `%PY% scripts\v2\落地\分钟单位修正_688.py` | argparse | — | — | ✓ | ✓ | 分钟事实层『科创板成交量×100』回修（2026-10-12） |
| land | 工作台 | `scripts/v2/落地/分钟备用通道.py` | `%PY% scripts\v2\落地\分钟备用通道.py` | guard | — | — | — | — | T1d · 分钟备用通道(保底爬虫) |
| land | 稳定 | `scripts/v2/落地/分钟腾讯日更.py` | `%PY% scripts\v2\落地\分钟腾讯日更.py` | argparse | — | ✓ | ✓ | ✓ | T1c · 落地_分钟腾讯日更(免费源) |
| land | 工作台 | `scripts/v2/落地/加密mark补史.py` | `%PY% scripts\v2\落地\加密mark补史.py` | argparse | W | ✓ | ✓ | ✓ | `加密mark补史.py` —— 把资金费表 `funding.mark_price` 的历史空 |
| land | 工作台 | `scripts/v2/落地/加密metrics补史.py` | `%PY% scripts\v2\落地\加密metrics补史.py` | argparse | W | ✓ | — | — | 加密 `metrics_5m` **全史回补**（原始层 → 事实层；**不写业务层**）。 |
| land | 工作台 | `scripts/v2/落地/加密事实层.py` | `%PY% scripts\v2\落地\加密事实层.py` | argparse | W | ✓ | ✓ | ✓ | 加密事实层（`fact\crypto`）—— 落地 / 校验 / 断点续跑（2026-10-28 |
| land | 稳定 | `scripts/v2/落地/加密归档源.py` | `%PY% scripts\v2\落地\加密归档源.py` | guard | W | ✓ | ✓ | ✓ | 加密归档源落地（Binance 官方公共数据归档 data.binance.vision → d |
| land | 稳定 | `scripts/v2/落地/加密日更.py` | `%PY% scripts\v2\落地\加密日更.py` | guard | W | ✓ | ✓ | ✓ | 加密日更落地（Binance 免费公共源 → ducklake_crypto_v2；2026-1 |
| land | 工作台 | `scripts/v2/落地/加密杠杆与下单规则.py` | `%PY% scripts\v2\落地\加密杠杆与下单规则.py` | argparse | — | ✓ | — | — | 加密杠杆与下单规则.py —— 生成**逐标的杠杆档位**与**逐标的下单过滤器**（P0-2  |
| land | 工作台 | `scripts/v2/落地/加密统计族派生.py` | `%PY% scripts\v2\落地\加密统计族派生.py` | argparse | W | ✓ | ✓ | ✓ | `加密统计族派生.py` —— 从 `metrics_5m` 事实层派生出统计族三表的事实层日档 |
| land | 工作台 | `scripts/v2/落地/加密维持保证金档位.py` | `%PY% scripts\v2\落地\加密维持保证金档位.py` | argparse | — | ✓ | ✓ | ✓ | 加密维持保证金档位.py —— 生成**逐符号**维持保证金档位 + 强平清算费率 |
| land | 工作台 | `scripts/v2/落地/加密重建.py` | `%PY% scripts\v2\落地\加密重建.py` | argparse | W | ✓ | ✓ | ✓ | 加密业务层 v2 批量重建器（P3）—— 事实层 → `ducklake_crypto_v2`， |
| land | 稳定 | `scripts/v2/落地/加密静态站补数.py` | `%PY% scripts\v2\落地\加密静态站补数.py` | guard | W | ✓ | — | — | 用 vision 静态站把 kline 原始层补齐（**只落原始层，不写库**；B 方案）。 |
| land | 稳定 | `scripts/v2/落地/复权因子xdxr.py` | `%PY% scripts\v2\落地\复权因子xdxr.py` | argparse | — | — | ✓ | ✓ | T3b · 落地_复权因子xdxr(免费源自算) |
| land | 一次性 | `scripts/v2/落地/复权因子落地.py` | `%PY% scripts\v2\落地\复权因子落地.py` | guard | — | — | ✓ | ✓ | T3 · 落地_复权因子 |
| land | 工作台 | `scripts/v2/落地/实时快照.py` | `%PY% scripts\v2\落地\实时快照.py` | guard | — | — | ✓ | ✓ | 实时快照通道 —— A 股**当日快照**（协议正本；apps\live 只调用、不重写协议）。 |
| land | 工作台 | `scripts/v2/落地/快讯日更.py` | `%PY% scripts\v2\落地\快讯日更.py` | argparse | — | ✓ | ✓ | ✓ | 快讯日更.py —— **消息面（快讯/新闻）拉取**：源原样字节 → 原始层 → 事实层 pa |
| land | 一次性 | `scripts/v2/落地/指数成分月度落地.py` | `%PY% scripts\v2\落地\指数成分月度落地.py` | argparse | — | — | — | — | 指数成分月度快照落地(tushare index_weight → ducklake_pools |
| land | 稳定 | `scripts/v2/落地/指数日线腾讯.py` | `%PY% scripts\v2\落地\指数日线腾讯.py` | argparse | — | ✓ | ✓ | ✓ | T4i · 落地_指数日线腾讯(免费源) |
| land | 一次性 | `scripts/v2/落地/日切片落地.py` | `%PY% scripts\v2\落地\日切片落地.py` | argparse | — | ✓ | — | — | T1 · 落地_日切片 |
| land | 稳定 | `scripts/v2/落地/期货日更.py` | `%PY% scripts\v2\落地\期货日更.py` | argparse | W | ✓ | ✓ | ✓ | 期货日更落地（新浪分钟/日线 + 东财合约清单 → ducklake_fut） |
| land | 稳定 | `scripts/v2/落地/派生频率落地.py` | `%PY% scripts\v2\落地\派生频率落地.py` | argparse | — | ✓ | ✓ | ✓ | T3b · 落地_派生频率 |
| land | 工作台 | `scripts/v2/落地/知识库元数据增强.py` | `%PY% scripts\v2\落地\知识库元数据增强.py` | argparse | — | ✓ | ✓ | ✓ | 知识库卡片元数据增强（架构约定·档2，2026-10-10）。 |
| land | 工作台 | `scripts/v2/落地/知识库入库.py` | `%PY% scripts\v2\落地\知识库入库.py` | guard | — | ✓ | ✓ | ✓ | 知识入库：库外资料（研报 PDF / md / txt）→ E:\投资知识库\40-投研 摘要卡 |
| land | 工作台 | `scripts/v2/落地/知识库源存档.py` | `%PY% scripts\v2\落地\知识库源存档.py` | literal | — | ✓ | ✓ | ✓ | 知识库信源存档：URL / 本地正本 → 抓存到 E:\投资知识库\95-网页存档 → 输出卡片 |
| land | 稳定 | `scripts/v2/落地/研报日更.py` | `%PY% scripts\v2\落地\研报日更.py` | argparse | W | ✓ | ✓ | ✓ | 研报日更（东财研报中心 → ducklake_rep + rep_md\ 正文存档）—— 日更  |
| land | 稳定 | `scripts/v2/落地/研报汇总.py` | `%PY% scripts\v2\落地\研报汇总.py` | argparse | W | ✓ | ✓ | ✓ | 研报汇总（ducklake_rep → 派生表 + 日汇总 md/json）—— 日更 ⑧e 的 |
| land | 工作台 | `scripts/v2/落地/筹码分布.py` | `%PY% scripts\v2\落地\筹码分布.py` | argparse | — | — | ✓ | ✓ | 筹码分布（CYQ）—— 移动成本分布 + 集中度/获利盘/穿透率，落 `D:/A-data/fa |
| land | 工作台 | `scripts/v2/落地/行业分类.py` | `%PY% scripts\v2\落地\行业分类.py` | argparse | — | — | ✓ | ✓ | 行业分类维表 —— 从东财每日估值表构建**带时点**的行业维表 biz.dim_industr |
| land | 工作台 | `scripts/v2/落地/补落调样公告.py` | `%PY% scripts\v2\落地\补落调样公告.py` | guard | — | ✓ | — | — | 把"中证调样公告链"的**源数据**落进原始层（域 `pool`）—— 7 个 csi 池的重建 |
| land | 工作台 | `scripts/v2/落地/财务东财补期.py` | `%PY% scripts\v2\落地\财务东财补期.py` | guard | W | — | ✓ | ✓ | 财务 gpcw **缺期 / 空壳期** 的东财补源（2026-11-19，配套 T2 判据收严 |
| land | 稳定 | `scripts/v2/落地/财务免费源日更.py` | `%PY% scripts\v2\落地\财务免费源日更.py` | guard | W | ✓ | ✓ | ✓ | ⑨ 落地_财务免费源日更(通达信 gpcw 期文件 → ducklake_fin) |
| land | 一次性 | `scripts/v2/落地/财务公告流.py` | `%PY% scripts\v2\落地\财务公告流.py` | guard | — | — | ✓ | ✓ | ⑪ 落地_财务公告流【已退役 2026-10-05】 |
| land | 稳定 | `scripts/v2/落地/财务指标工厂.py` | `%PY% scripts\v2\落地\财务指标工厂.py` | guard | W | ✓ | ✓ | ✓ | ⑩ 财务指标工厂:gpcw 三大报表 → fina_indicator 派生指标(ind_cal |
| land | 一次性 | `scripts/v2/落地/财务数据落地.py` | `%PY% scripts\v2\落地\财务数据落地.py` | guard | — | ✓ | — | — | T6 · 落地_财务数据 |
| land | 稳定 | `scripts/v2/落地/财务时点事件落地.py` | `%PY% scripts\v2\落地\财务时点事件落地.py` | guard | W | ✓ | ✓ | ✓ | 财务时点事件落地 —— 把口径正本 fin_point_views.sql 物化进 duckla |
| land | 稳定 | `scripts/v2/落地/财务视图重铸.py` | `%PY% scripts\v2\落地\财务视图重铸.py` | guard | W | ✓ | ✓ | ✓ | 财务视图重铸 —— 九张财务事实表 → `biz` lake 视图的**唯一重铸入口**（DEF |
| qc | 工作台 | `scripts/v2/质检/A股制度与流动性实测.py` | `%PY% scripts\v2\质检\A股制度与流动性实测.py` | argparse | — | — | ✓ | ✓ | A股制度与流动性实测：用本机全量分钟数据实证交易制度约束与容量锚。 |
| qc | 稳定 | `scripts/v2/质检/CLI体检.py` | `%PY% scripts\v2\质检\CLI体检.py` | argparse | — | ✓ | ✓ | ✓ | CLI 体检 —— 门禁域「CLI 契约」/「CLI 契约（自检）」 |
| qc | 稳定 | `scripts/v2/质检/ETF质检.py` | `%PY% scripts\v2\质检\ETF质检.py` | argparse | — | — | ✓ | ✓ | ETF 域质检 —— 事实层 + **公司行为事件表**的可跑判据（2026-10-11 新增， |
| qc | 稳定 | `scripts/v2/质检/lake元数据体检.py` | `%PY% scripts\v2\质检\lake元数据体检.py` | argparse | — | — | ✓ | ✓ | lake 元数据体检：10 个在役 lake 的 **catalog 元数据**必须与"在役形态 |
| qc | 稳定 | `scripts/v2/质检/lake视图路径.py` | `%PY% scripts\v2\质检\lake视图路径.py` | guard | — | — | ✓ | ✓ | lake 视图路径门禁：在役 lake 的视图定义 / 数据文件路径必须只引用本仓（E:\A-d |
| qc | 稳定 | `scripts/v2/质检/run_all.py` | `%PY% scripts\v2\质检\run_all.py` | literal | — | — | — | — | v2 质检汇总:顺序执行 T1~T10,汇总 PASS/WARN/FAIL/SKIP |
| qc | 工作台 | `scripts/v2/质检/runs归档计划.py` | `%PY% scripts\v2\质检\runs归档计划.py` | argparse | W | — | ✓ | ✓ | 回测 runs **归档计划**：每晚只跑 `runs prune --plan`、记数、判红（ |
| qc | 工作台 | `scripts/v2/质检/t10_统计异常.py` | `%PY% scripts\v2\质检\t10_统计异常.py` | guard | W | — | ✓ | ✓ | T10 统计异常:不可能收益 / 量额矛盾 / OHLC 关系(2026-09-27 数据库优化 |
| qc | 工作台 | `scripts/v2/质检/t1_结构完整性.py` | `%PY% scripts\v2\质检\t1_结构完整性.py` | guard | — | — | ✓ | ✓ | T1 结构完整性:事实层文件级体检 |
| qc | 工作台 | `scripts/v2/质检/t2_全量对账.py` | `%PY% scripts\v2\质检\t2_全量对账.py` | guard | — | — | ✓ | ✓ | T2 全量对账:v2 总行数 = v1 冻结基准行数 + v2 源覆盖之后新增的切片行数 |
| qc | 工作台 | `scripts/v2/质检/t3_数据质量抽查.py` | `%PY% scripts\v2\质检\t3_数据质量抽查.py` | guard | — | — | ✓ | ✓ | T3 数据质量抽查:抽样月文件(随机 4 个)+ 全部日文件 |
| qc | 工作台 | `scripts/v2/质检/t4_因子表.py` | `%PY% scripts\v2\质检\t4_因子表.py` | guard | — | — | ✓ | ✓ | T4 因子表:结构(重复/正数/单调不减) + 覆盖(对照 stock_universe 有数据 |
| qc | 工作台 | `scripts/v2/质检/t5_业务层.py` | `%PY% scripts\v2\质检\t5_业务层.py` | guard | — | — | ✓ | ✓ | T5 业务层:import_log 对账 + 复权抽样 + 不可能值护栏 + 派生频率核对 +  |
| qc | 工作台 | `scripts/v2/质检/t6_指标库.py` | `%PY% scripts\v2\质检\t6_指标库.py` | guard | — | — | ✓ | ✓ | T6 指标库:ind_log 对账 + 滞后检查 + oracle 数值抽验 |
| qc | 工作台 | `scripts/v2/质检/t7_指数.py` | `%PY% scripts\v2\质检\t7_指数.py` | guard | — | — | ✓ | ✓ | T7 指数库:ducklake_idx(2026-09-29 由 index.duckdb 迁入 |
| qc | 工作台 | `scripts/v2/质检/t9_口径回归.py` | `%PY% scripts\v2\质检\t9_口径回归.py` | guard | — | — | ✓ | ✓ | T9 口径回归:golden fixture 冻结值 vs 实时指标库逐位比对(2026-09- |
| qc | 工作台 | `scripts/v2/质检/TradFi质检.py` | `%PY% scripts\v2\质检\TradFi质检.py` | argparse | — | — | ✓ | ✓ | TradFi 域质检（DEF-20261205-01 阶段 A 的判据执行体） |
| qc | 稳定 | `scripts/v2/质检/业务层重建.py` | `%PY% scripts\v2\质检\业务层重建.py` | argparse | — | — | ✓ | ✓ | 业务层「可从原始层+事实层重建」——**可复现的验证载体**（J3 契约，2026-10-17  |
| qc | 稳定 | `scripts/v2/质检/东财质检.py` | `%PY% scripts\v2\质检\东财质检.py` | guard | — | — | ✓ | ✓ | 东财域质检（只读）：账本/实存/接口声明三向对账 + 结构判据 + 新鲜度。 |
| qc | 工作台 | `scripts/v2/质检/事实台账.py` | `%PY% scripts\v2\质检\事实台账.py` | argparse | — | — | ✓ | ✓ | 事实台账驱动器 —— 把「文档里反复出现的结构计数/口径值」变成可机械核验的单一正本。 |
| qc | 工作台 | `scripts/v2/质检/交付口径体检.py` | `%PY% scripts\v2\质检\交付口径体检.py` | guard | — | — | ✓ | ✓ | 交付口径体检 —— 能变红的**交付口径**判据：读数齐全（A3）/ 频率迁移（A2）/ 可读性 |
| qc | 稳定 | `scripts/v2/质检/产能账.py` | `%PY% scripts\v2\质检\产能账.py` | argparse | — | — | ✓ | ✓ | 产能账 —— 九域「每天需要多少秒 / 预算多少 / 超没超 / 积压几天」的集中算账。 |
| qc | 稳定 | `scripts/v2/质检/仓根洁净度.py` | `%PY% scripts\v2\质检\仓根洁净度.py` | argparse | — | — | ✓ | ✓ | 仓根洁净度：仓库根目录**不许长临时产物**（2026-10-22 新增）。 |
| qc | 工作台 | `scripts/v2/质检/会话异常体检.py` | `%PY% scripts\v2\质检\会话异常体检.py` | argparse | — | — | ✓ | ✓ | 门禁判据：**零回应会话**（Z1~Z6）—— 用户问了、助手一条都没回。 |
| qc | 稳定 | `scripts/v2/质检/健康检查.py` | `%PY% scripts\v2\质检\健康检查.py` | guard | — | — | ✓ | ✓ | v2 健康检查:日更后跑一条命令,30 秒内给出全库健康结论 |
| qc | 工作台 | `scripts/v2/质检/元数据一致性.py` | `%PY% scripts\v2\质检\元数据一致性.py` | argparse | — | — | ✓ | ✓ | 元数据一致性 —— `stock_universe` vs 实际数据的**只读探测**（日更末尾 |
| qc | 稳定 | `scripts/v2/质检/公告质检.py` | `%PY% scripts\v2\质检\公告质检.py` | guard | — | — | ✓ | ✓ | 公告域质检（ducklake_ann，2026-10-05 新增） |
| qc | 稳定 | `scripts/v2/质检/共享层边界.py` | `%PY% scripts\v2\质检\共享层边界.py` | argparse | — | — | ✓ | ✓ | 共享层边界 —— 门禁域「共享层边界」/「共享层边界（自检）」 |
| qc | 稳定 | `scripts/v2/质检/内容指纹.py` | `%PY% scripts\v2\质检\内容指纹.py` | argparse | — | — | ✓ | ✓ | 内容指纹（Q5/Q10 落地，2026-10-04） |
| qc | 稳定 | `scripts/v2/质检/分层体检.py` | `%PY% scripts\v2\质检\分层体检.py` | argparse | — | — | ✓ | ✓ | 分层体检 —— 「结构类」判据的棘轮集合（一次扫描，七项检查）。 |
| qc | 稳定 | `scripts/v2/质检/判据自检.py` | `%PY% scripts\v2\质检\判据自检.py` | argparse | — | — | ✓ | ✓ | 判据自检（汇总）：把「判据脚本自带的自检」真正跑起来，一个域收口（2026-10-22 新增）。 |
| qc | 稳定 | `scripts/v2/质检/制品新鲜度.py` | `%PY% scripts\v2\质检\制品新鲜度.py` | argparse | — | — | ✓ | ✓ | 制品新鲜度门禁：release 二进制必须比它依赖的源码新。 |
| qc | 稳定 | `scripts/v2/质检/加密事实层自愈.py` | `%PY% scripts\v2\质检\加密事实层自愈.py` | guard | W | ✓ | ✓ | ✓ | 加密「事实层落后」自愈 —— 把 C3 归因出的 `fact_stale` 自动重做并重载。 |
| qc | 稳定 | `scripts/v2/质检/加密事实层质检.py` | `%PY% scripts\v2\质检\加密事实层质检.py` | argparse | — | — | ✓ | ✓ | 加密事实层质检（`fact\crypto`，2026-10-28，门禁域「加密事实层」） |
| qc | 工作台 | `scripts/v2/质检/加密元数据新鲜度.py` | `%PY% scripts\v2\质检\加密元数据新鲜度.py` | argparse | — | — | ✓ | ✓ | 加密元数据新鲜度 —— 仓内**交易所真值快照**的过期判据（B6 · PLAN §4-B6，2 |
| qc | 稳定 | `scripts/v2/质检/加密取数回归.py` | `%PY% scripts\v2\质检\加密取数回归.py` | guard | — | — | ✓ | ✓ | 加密取数回归 —— 2026-10-20「脚本升级」三条验收判据的机械版（**离线、可判红**） |
| qc | 稳定 | `scripts/v2/质检/加密口径代数.py` | `%PY% scripts\v2\质检\加密口径代数.py` | guard | — | — | ✓ | ✓ | 加密口径代数 —— 「改口径 = 换代号 = 跨代不可比」的机器判据（加密域重构 PLAN §4 |
| qc | 工作台 | `scripts/v2/质检/加密口径对拍.py` | `%PY% scripts\v2\质检\加密口径对拍.py` | guard | — | — | ✓ | ✓ | 加密市场规则口径 oracle + Rust 金标生成器（2026-10-02，加密支持 阶段  |
| qc | 稳定 | `scripts/v2/质检/加密文档断言.py` | `%PY% scripts\v2\质检\加密文档断言.py` | guard | — | — | ✓ | ✓ | 加密域文档断言 —— 把「文档说'尚未修'、代码其实早修好了」这类**过期断言**变成能红的判据 |
| qc | 稳定 | `scripts/v2/质检/加密生产就绪验收.py` | `%PY% scripts\v2\质检\加密生产就绪验收.py` | guard | — | — | ✓ | ✓ | 加密域**生产就绪验收**（一条命令跑完全部判据，出判决）。 |
| qc | 稳定 | `scripts/v2/质检/加密结算次数对拍.py` | `%PY% scripts\v2\质检\加密结算次数对拍.py` | argparse | — | — | ✓ | ✓ | `加密结算次数对拍.py` —— **单标的单日资金费结算次数 vs 源**（DEF-20261 |
| qc | 稳定 | `scripts/v2/质检/加密覆盖自愈.py` | `%PY% scripts\v2\质检\加密覆盖自愈.py` | guard | W | ✓ | ✓ | ✓ | 加密**覆盖缺口自愈**：找「某天某档只覆盖了部分标的」的日子，把原始层补齐。 |
| qc | 稳定 | `scripts/v2/质检/加密账本新鲜度.py` | `%PY% scripts\v2\质检\加密账本新鲜度.py` | literal | — | — | ✓ | ✓ | 加密账本新鲜度 —— **`day_source` 是不是比 `source_conflicts |
| qc | 稳定 | `scripts/v2/质检/加密质检.py` | `%PY% scripts\v2\质检\加密质检.py` | guard | — | — | ✓ | ✓ | 加密域质检（ducklake_crypto_v2，2026-10-02 新增；2026-10-2 |
| qc | 稳定 | `scripts/v2/质检/加密重建对拍.py` | `%PY% scripts\v2\质检\加密重建对拍.py` | literal | — | — | ✓ | ✓ | 门禁「加密重建对拍」域的载体（2026-10-28，第 93 个域，lead 点名）。 |
| qc | 工作台 | `scripts/v2/质检/原始层对拍.py` | `%PY% scripts\v2\质检\原始层对拍.py` | argparse | — | — | ✓ | ✓ | 原始层↔事实层逐值对拍（A 股 1min）—— 非自指判据，替代「vol/amount 自洽」。 |
| qc | 稳定 | `scripts/v2/质检/原始层开关一致性.py` | `%PY% scripts\v2\质检\原始层开关一致性.py` | argparse | W | — | ✓ | ✓ | 原始层开关一致性（`ADATA_RAW_LAYER`）—— **只问谓词，不落盘**。 |
| qc | 稳定 | `scripts/v2/质检/原始层接入.py` | `%PY% scripts\v2\质检\原始层接入.py` | argparse | W | — | ✓ | ✓ | 原始层**接入覆盖**判据：取源的落地脚本必须落原始层（AGENTS 3b「任何数据第一步只能落 |
| qc | 稳定 | `scripts/v2/质检/原始层质检.py` | `%PY% scripts\v2\质检\原始层质检.py` | guard | — | — | ✓ | ✓ | 原始层质检 —— 「lake 有数据 ⇒ 原始层必须有源原样字节」的机械判据。 |
| qc | 稳定 | `scripts/v2/质检/反模式扫描.py` | `%PY% scripts\v2\质检\反模式扫描.py` | argparse | — | — | ✓ | ✓ | 反模式扫描：把「文档里反复警告、却没人守」的写库/查库写法钉成一条判据（2026-10-22 新 |
| qc | 工作台 | `scripts/v2/质检/发现回归.py` | `%PY% scripts\v2\质检\发现回归.py` | argparse | — | — | ✓ | ✓ | 发现回归 —— 机械核验「历史审查发现」的现状：仍在 / 已改 / 符号消失 / 文件消失。 |
| qc | 工作台 | `scripts/v2/质检/台账体检.py` | `%PY% scripts\v2\质检\台账体检.py` | argparse | — | — | ✓ | ✓ | 台账体检 —— 防「台账自己漂移」（只读）。 |
| qc | 稳定 | `scripts/v2/质检/因子对拍.py` | `%PY% scripts\v2\质检\因子对拍.py` | argparse | — | — | ✓ | ✓ | 因子对拍.py —— 因子(alpha)子系统的**跨实现对拍**正本（门禁「因子域」，2026 |
| qc | 工作台 | `scripts/v2/质检/因子扩库转录.py` | `%PY% scripts\v2\质检\因子扩库转录.py` | argparse | — | — | — | — | 因子扩库：**半自动转录器** —— 把参考仓 zoo 的 `compute()` 实现翻成本仓 |
| qc | 工作台 | `scripts/v2/质检/因子扩库金标.py` | `%PY% scripts\v2\质检\因子扩库金标.py` | argparse | — | — | — | — | 因子扩库：**参考金标生成器**（跨实现 + 跨进程）。 |
| qc | 一次性 | `scripts/v2/质检/因子算子金标生成.py` | `%PY% scripts\v2\质检\因子算子金标生成.py` | guard | — | — | — | — | 因子算子金标生成器 —— **设计 §10 第二层验收（算子边界 oracle）**。 |
| qc | 稳定 | `scripts/v2/质检/因子组合层.py` | `%PY% scripts\v2\质检\因子组合层.py` | guard | — | — | — | — | 因子组合层质检（D，2026-10-10 新增）—— 门禁第 21 域。 |
| qc | 稳定 | `scripts/v2/质检/因子统计.py` | `%PY% scripts\v2\质检\因子统计.py` | argparse | — | — | ✓ | ✓ | 因子统计（C1/C2）—— IC 半衰期/推荐调仓周期/衰减门控 + Fama-MacBeth  |
| qc | 稳定 | `scripts/v2/质检/因子诊断.py` | `%PY% scripts\v2\质检\因子诊断.py` | argparse | — | — | ✓ | ✓ | 因子诊断（C3 regime 分层 + C5 分组缩尾）—— 只做**条件诊断**，不做择时。 |
| qc | 稳定 | `scripts/v2/质检/备份体检.py` | `%PY% scripts\v2\质检\备份体检.py` | argparse | — | — | ✓ | ✓ | 备份域体检：备份**到底在不在工作**（不是"配置得对不对"）。 |
| qc | 工作台 | `scripts/v2/质检/夜间轮心跳.py` | `%PY% scripts\v2\质检\夜间轮心跳.py` | argparse | W | — | ✓ | ✓ | 夜间轮**心跳台账**：开工写 `started`、收尾写 `finished`、下一轮 `ch |
| qc | 稳定 | `scripts/v2/质检/契约兼容性.py` | `%PY% scripts\v2\质检\契约兼容性.py` | argparse | — | — | ✓ | ✓ | 契约兼容性门禁（2026-10-04 新增，AGENTS.md 契约冻结约定的机器判据） |
| qc | 稳定 | `scripts/v2/质检/孤儿进程.py` | `%PY% scripts\v2\质检\孤儿进程.py` | argparse | — | — | ✓ | ✓ | 孤儿进程 —— 抓「**跑了很多小时却什么都没在干**」的 python/md_tools 进程 |
| qc | 工作台 | `scripts/v2/质检/定时卡执行台账.py` | `%PY% scripts\v2\质检\定时卡执行台账.py` | argparse | W | — | ✓ | ✓ | 定时卡**投递级执行台账**：投递 ≠ 执行，别再让"已投递"冒充"跑过了"。 |
| qc | 稳定 | `scripts/v2/质检/实盘容器体检.py` | `%PY% scripts\v2\质检\实盘容器体检.py` | argparse | — | — | ✓ | ✓ | 实盘容器体检 —— 容器里的 Linux 制品**是不是当前源码编出来的**。 |
| qc | 稳定 | `scripts/v2/质检/客户端插件形态.py` | `%PY% scripts\v2\质检\客户端插件形态.py` | argparse | — | — | ✓ | ✓ | 客户端插件形态 —— 门禁域载体：apps 下每个声明 `dsh.client` 的包，导出形态 |
| qc | 稳定 | `scripts/v2/质检/宽度对拍.py` | `%PY% scripts\v2\质检\宽度对拍.py` | argparse | — | — | ✓ | ✓ | 显示宽度对拍（**DEF-20261110-67 的判据**）—— Python ⟷ Rust  |
| qc | 稳定 | `scripts/v2/质检/工作区归档体检.py` | `%PY% scripts\v2\质检\工作区归档体检.py` | argparse | — | — | ✓ | ✓ | 工作区归档体检 —— `G:\A-data_archive\归档台账.jsonl` 与 E 盘  |
| qc | 实验 | `scripts/v2/质检/影响面.py` | `%PY% scripts\v2\质检\影响面.py` | argparse | — | — | ✓ | ✓ | 影响面：改动路径 → 该跑哪些门禁域（`门禁.py --affect` 的推导器，B1 2026 |
| qc | 稳定 | `scripts/v2/质检/待处理日全集.py` | `%PY% scripts\v2\质检\待处理日全集.py` | argparse | — | — | ✓ | ✓ | 门禁判据：**待处理日全集**（DEF-20261026-35）。 |
| qc | 稳定 | `scripts/v2/质检/必驻层体检.py` | `%PY% scripts\v2\质检\必驻层体检.py` | argparse | — | — | ✓ | ✓ | 必驻层（AGENTS.md）体检 —— 防止"必驻层重新膨胀成第二个 docs" |
| qc | 工作台 | `scripts/v2/质检/性能验收.py` | `%PY% scripts\v2\质检\性能验收.py` | guard | — | — | ✓ | ✓ | T4 验收 + 性能矩阵:业务层(DuckLake) vs 事实层(parquet_v2) |
| qc | 稳定 | `scripts/v2/质检/技能体检.py` | `%PY% scripts\v2\质检\技能体检.py` | argparse | — | — | ✓ | ✓ | 技能体检 / 同步 —— 技能库（.agents/skills ↔ .dsh/skills）的固 |
| qc | 稳定 | `scripts/v2/质检/挂载硬编码收敛.py` | `%PY% scripts\v2\质检\挂载硬编码收敛.py` | argparse | — | — | ✓ | ✓ | 挂载硬编码收敛 —— 门禁域「挂载硬编码收敛」/「挂载硬编码收敛（自检）」 |
| qc | 稳定 | `scripts/v2/质检/数据水位.py` | `%PY% scripts\v2\质检\数据水位.py` | argparse | — | — | ✓ | ✓ | 数据水位 —— 九域「数据更新到哪了」的直接判据（不是代理指标）。 |
| qc | 稳定 | `scripts/v2/质检/文本完整性.py` | `%PY% scripts\v2\质检\文本完整性.py` | argparse | — | — | ✓ | ✓ | 文本完整性：仓内**文本文件**不许含控制字符 / 孤立 CR / 非法 UTF-8（2026- |
| qc | 工作台 | `scripts/v2/质检/文档守卫.py` | `%PY% scripts\v2\质检\文档守卫.py` | argparse | — | — | ✓ | ✓ | 文档守卫 —— 把 doc-sync 每轮「手工复制两个脚本」的两件事合并成一条命令（只读，除  |
| qc | 工作台 | `scripts/v2/质检/新池脚手架.py` | `%PY% scripts\v2\质检\新池脚手架.py` | argparse | — | — | ✓ | ✓ | 新池脚手架 —— 模板生成 + 逐步判据 + 收尾清单（**默认只出计划，不写库**） |
| qc | 稳定 | `scripts/v2/质检/日志质检.py` | `%PY% scripts\v2\质检\日志质检.py` | argparse | — | — | ✓ | ✓ | 日志域质检（门禁「日志域质检」，2026-10-12 新增 · 第 30 域） |
| qc | 稳定 | `scripts/v2/质检/日更自动化体检.py` | `%PY% scripts\v2\质检\日更自动化体检.py` | guard | — | — | ✓ | ✓ | 日更自动化体检 —— 定时任务"还在不在 + 还跑不跑得动"的机械判据。 |
| qc | 工作台 | `scripts/v2/质检/暖机声明同步.py` | `%PY% scripts\v2\质检\暖机声明同步.py` | guard | — | — | — | — | 把 zoo 里的 `min_warmup_bars` 同步为引擎**推导值**（消除静态门告警噪 |
| qc | 工作台 | `scripts/v2/质检/期货口径对拍.py` | `%PY% scripts\v2\质检\期货口径对拍.py` | literal | — | — | ✓ | ✓ | 期货口径 oracle + Rust 金标生成器（2026-10-13，期货域 阶段 2）。 |
| qc | 一次性 | `scripts/v2/质检/期货史实单日对拍.py` | `%PY% scripts\v2\质检\期货史实单日对拍.py` | guard | — | — | — | — | 期货域 D3 门槛：**史实单日对拍**（2026-10-13，一次性，看完即弃）。 |
| qc | 一次性 | `scripts/v2/质检/期货平今平昨对拍.py` | `%PY% scripts\v2\质检\期货平今平昨对拍.py` | guard | — | — | — | — | **平今 / 平昨 三档手续费 真数据对拍**（2026-10-13，一次性）。 |
| qc | 工作台 | `scripts/v2/质检/期货强平对拍.py` | `%PY% scripts\v2\质检\期货强平对拍.py` | guard | — | — | — | — | **强平 / 逐日保证金 双向核对**（2026-10-13 建立；同日接续轮改为**自足可复跑 |
| qc | 工作台 | `scripts/v2/质检/期货换月对拍.py` | `%PY% scripts\v2\质检\期货换月对拍.py` | guard | — | — | ✓ | ✓ | **期货换月 真数据对拍**（2026-10-13 接续轮，资产化）。 |
| qc | 稳定 | `scripts/v2/质检/期货质检.py` | `%PY% scripts\v2\质检\期货质检.py` | argparse | — | — | ✓ | ✓ | 期货域质检（ducklake_fut，Asia/Shanghai + 夜盘归下一交易日）—— 2 |
| qc | 稳定 | `scripts/v2/质检/未定义名检查.py` | `%PY% scripts\v2\质检\未定义名检查.py` | argparse | — | — | ✓ | ✓ | 未定义名静态检查 —— 抓"改口径留旧名"这类**只有运行时才炸**的 NameError。 |
| qc | 稳定 | `scripts/v2/质检/架构边界.py` | `%PY% scripts\v2\质检\架构边界.py` | argparse | — | — | ✓ | ✓ | 架构边界 —— 门禁域「架构边界」/「架构边界（自检）」 |
| qc | 稳定 | `scripts/v2/质检/模块级引用顺序检查.py` | `%PY% scripts\v2\质检\模块级引用顺序检查.py` | argparse | — | — | ✓ | ✓ | 模块级引用顺序检查（2026-10-18 新增；事故来源见下）。 |
| qc | 稳定 | `scripts/v2/质检/池库体检.py` | `%PY% scripts\v2\质检\池库体检.py` | argparse | — | — | ✓ | ✓ | 池库体检 —— 池资产台账 + pit 真伪 + 区间守恒审计（人机双接口） |
| qc | 稳定 | `scripts/v2/质检/注册表同构判据.py` | `%PY% scripts\v2\质检\注册表同构判据.py` | argparse | — | — | ✓ | ✓ | lake 注册表同构判据 —— 门禁域「注册表同构」/「注册表同构（自检）」 |
| qc | 一次性 | `scripts/v2/质检/生成T9金标.py` | `%PY% scripts\v2\质检\生成T9金标.py` | guard | — | ✓ | — | — | T9 金标（golden fixture）重生成器 —— E 盘 lake 版（2026-10- |
| qc | 稳定 | `scripts/v2/质检/看板指标库.py` | `%PY% scripts\v2\质检\看板指标库.py` | argparse | — | — | ✓ | ✓ | 看板指标库 —— 门禁域载体：仪表台 K 线看板的加密指标库（v1.2.0）必须"源码=构建=可 |
| qc | 稳定 | `scripts/v2/质检/知识库检索验收.py` | `%PY% scripts\v2\质检\知识库检索验收.py` | guard | — | — | — | — | 知识库检索验收（B5，2026-10-06）—— 30 题金题集上的机械判据。 |
| qc | 稳定 | `scripts/v2/质检/知识库质检.py` | `%PY% scripts\v2\质检\知识库质检.py` | guard | — | — | ✓ | ✓ | 知识库域质检（E:\投资知识库，2026-10-06 新增 —— 门禁第 16 域） |
| qc | 稳定 | `scripts/v2/质检/研报质检.py` | `%PY% scripts\v2\质检\研报质检.py` | argparse | — | — | ✓ | ✓ | 研报域质检（ducklake_rep）—— R1~R10，已挂 门禁.py「研报域质检」。 |
| qc | 稳定 | `scripts/v2/质检/研究工场体检.py` | `%PY% scripts\v2\质检\研究工场体检.py` | argparse | — | — | ✓ | ✓ | 研究工场域 · 资产体检（判据 F1~F22）—— 门禁「研究工场域」。 |
| qc | 稳定 | `scripts/v2/质检/磁盘水位.py` | `%PY% scripts\v2\质检\磁盘水位.py` | argparse | — | — | ✓ | ✓ | 磁盘水位：工作区 / 回测中间件 / 缓存 / 盘可用空间的**秒级**水位判据（2026-10 |
| qc | 稳定 | `scripts/v2/质检/策略库布局.py` | `%PY% scripts\v2\质检\策略库布局.py` | argparse | — | — | ✓ | ✓ | 策略库布局域 · 正式/迭代分离 + 正式版声明（判据 L1~L5）—— 门禁「策略库布局」。 |
| qc | 稳定 | `scripts/v2/质检/策略死参数.py` | `%PY% scripts\v2\质检\策略死参数.py` | argparse | — | — | ✓ | ✓ | 门禁判据：**策略死参数**（DEF-20261027-09）。 |
| qc | 工作台 | `scripts/v2/质检/缺口归因.py` | `%PY% scripts\v2\质检\缺口归因.py` | guard | — | — | ✓ | ✓ | 差额精确归因(动态):事实层 1min 行数 − 业务层 minute_1_adj 行数 的逐项 |
| qc | 工作台 | `scripts/v2/质检/缺口账本导出.py` | `%PY% scripts\v2\质检\缺口账本导出.py` | argparse | — | — | ✓ | ✓ | 缺口账本导出.py —— 把缺口账本**正本**导出成容器可读的**扁平副本**（2026-11 |
| qc | 稳定 | `scripts/v2/质检/缺陷单体检.py` | `%PY% scripts\v2\质检\缺陷单体检.py` | guard | — | — | ✓ | ✓ | 缺陷单体检 —— `工作区\缺陷单\<YYYYMMDD>-NN\` 缺陷单库的机械判据（门禁「缺 |
| qc | 稳定 | `scripts/v2/质检/自检覆盖.py` | `%PY% scripts\v2\质检\自检覆盖.py` | argparse | — | — | ✓ | ✓ | 自检覆盖：**有 `--self-test` 的判据脚本，必须真有人跑它**（2026-10-2 |
| qc | 稳定 | `scripts/v2/质检/落地前门禁.py` | `%PY% scripts\v2\质检\落地前门禁.py` | argparse | — | — | ✓ | ✓ | 落地前门禁 —— 批次**写入之前**的通用判据（移植 CHESHI staging/check |
| qc | 稳定 | `scripts/v2/质检/落地回归.py` | `%PY% scripts\v2\质检\落地回归.py` | guard | — | — | ✓ | ✓ | 落地脚本离线回归（2026-10-03 全项目深度 review 修复批次新增） |
| qc | 稳定 | `scripts/v2/质检/调度引擎存活.py` | `%PY% scripts\v2\质检\调度引擎存活.py` | argparse | — | — | ✓ | ✓ | 调度引擎存活 —— data-daily 调度引擎「还活着吗」的独立判据（DEF-2026122 |
| qc | 稳定 | `scripts/v2/质检/财务可重建性.py` | `%PY% scripts\v2\质检\财务可重建性.py` | argparse | — | — | ✓ | ✓ | 财务可重建性：`ducklake_fin.tsh_*` 九表**必须仍能在事实层找到全部键**（ |
| qc | 稳定 | `scripts/v2/质检/财务质检.py` | `%PY% scripts\v2\质检\财务质检.py` | guard | — | — | ✓ | ✓ | ⑫ 财务质检(ducklake_fin 全链路巡检) |
| qc | 稳定 | `scripts/v2/质检/跨域写登记.py` | `%PY% scripts\v2\质检\跨域写登记.py` | argparse | W | — | ✓ | ✓ | 跨域写登记 —— 门禁域「跨域写登记」 |
| qc | 工作台 | `scripts/v2/质检/跨盘一致性.py` | `%PY% scripts\v2\质检\跨盘一致性.py` | argparse | — | — | ✓ | ✓ | 路径与跨盘一致性体检（2026-10-04 立；**2026-10-26 重构成门禁可挂档**， |
| qc | 稳定 | `scripts/v2/质检/通道巡检.py` | `%PY% scripts\v2\质检\通道巡检.py` | guard | — | — | ✓ | ✓ | ⑭ 分钟数据通道巡检(保底体系的眼睛) |
| qc | 工作台 | `scripts/v2/质检/重活前置检查.py` | `%PY% scripts\v2\质检\重活前置检查.py` | guard | — | — | ✓ | ✓ | 重活前置检查 —— **任何重 IO / 长任务起手前的第一条命令**。 |
| qc | 稳定 | `scripts/v2/质检/量级合理性.py` | `%PY% scripts\v2\质检\量级合理性.py` | argparse | — | — | ✓ | ✓ | 量级合理性判据（数据层） |
| qc | 稳定 | `scripts/v2/质检/门禁.py` | `%PY% scripts\v2\质检\门禁.py` | argparse | — | ✓ | ✓ | ✓ | 全项目统一门禁（2026-10-01 全项目 review #28 新增） |
| qc | 稳定 | `scripts/v2/质检/门禁可信度.py` | `%PY% scripts\v2\质检\门禁可信度.py` | argparse | — | — | ✓ | ✓ | 门禁可信度（元判据）—— 回答「**门禁自己可不可信**」，而不是「数据对不对」。 |
| qc | 工作台 | `scripts/v2/质检/门禁域清单生成.py` | `%PY% scripts\v2\质检\门禁域清单生成.py` | argparse | — | — | — | — | 生成 `.agents/docs/门禁域清单与演进.md` 的「当前域清单」（机械生成，**别手 |
| qc | 稳定 | `scripts/v2/质检/陷阱台账.py` | `%PY% scripts\v2\质检\陷阱台账.py` | argparse | W | — | ✓ | ✓ | 陷阱台账：`已知陷阱.md` 的每条都必须**登记状态、载体、判据指针与复核日**（2026-1 |
| qc | 稳定 | `scripts/v2/质检/预设体检.py` | `%PY% scripts\v2\质检\预设体检.py` | guard | — | — | ✓ | ✓ | 预设体检 —— DSH 三模式预设（dev 开发模式 / prod 生产模式 / staff 助 |
| meta | 工作台 | `scripts/v2/元数据/元数据清洗.py` | `%PY% scripts\v2\元数据\元数据清洗.py` | guard | — | ✓ | ✓ | ✓ | 数据清洗(全做版) |
| meta | 工作台 | `scripts/v2/元数据/同步元数据表.py` | `%PY% scripts\v2\元数据\同步元数据表.py` | guard | — | — | ✓ | ✓ | 把元数据映射表写入业务层 lake(2026-09-28 起;原 minute_v2.duckd |
| contract | 工作台 | `scripts/v2/策略契约/决策转订单.py` | `%PY% scripts\v2\策略契约\决策转订单.py` | argparse | — | — | ✓ | ✓ | P1 · 决策 → OrderIntent 等价映射 + 全量逐位对拍（2026-10-19）。 |
| contract | 工作台 | `scripts/v2/策略契约/契约校验.py` | `%PY% scripts\v2\策略契约\契约校验.py` | argparse | — | — | ✓ | ✓ | 策略层契约校验器（P0 · 2026-10-19）。 |
| contract | 工作台 | `scripts/v2/策略契约/契约门禁.py` | `%PY% scripts\v2\策略契约\契约门禁.py` | guard | — | — | ✓ | ✓ | 策略契约的**门禁载体**（2026-10-21 审查 D1 修复）。 |

## 2b. apps 侧子命令（`adata app <名>` / `python -m <名>`；机械生成）

> ⚠️ **不在 F1~F15 判据面**（`collect_entries` 只扫 `scripts\v2` 下的独立脚本）——本节只解决**可发现性**：子命令名从 `apps\<名>\cli.py` 的 `KNOWN_SUBCOMMANDS` 用 AST 读出（**不真跑进程**）；读不到的 app 明确写「未声明」，**不猜**。

| app | 稳定性 | 子命令 | 真实命令 |
|:--|:--|:--|:--|
| `live` | 稳定 | （未声明） | `%PY% -m live --help` |
| `strategy` | 稳定 | `backtest` | `%PY% -m strategy backtest --help` |
| `strategy` | 稳定 | `verdict` | `%PY% -m strategy verdict --help` |
| `strategy` | 稳定 | `review` | `%PY% -m strategy review --help` |
| `strategy` | 稳定 | `diagnose` | `%PY% -m strategy diagnose --help` |
| `strategy` | 稳定 | `gates` | `%PY% -m strategy gates --help` |
| `strategy` | 稳定 | `sweep` | `%PY% -m strategy sweep --help` |
| `strategy` | 稳定 | `stress` | `%PY% -m strategy stress --help` |
| `strategy` | 稳定 | `snapshot` | `%PY% -m strategy snapshot --help` |
| `strategy` | 稳定 | `returns` | `%PY% -m strategy returns --help` |
| `strategy` | 稳定 | `runs` | `%PY% -m strategy runs --help` |
| `strategy` | 稳定 | `study` | `%PY% -m strategy study --help` |
| `strategy` | 稳定 | `verify` | `%PY% -m strategy verify --help` |
| `strategy` | 稳定 | `loop` | `%PY% -m strategy loop --help` |
| `strategy` | 稳定 | `mat` | `%PY% -m strategy mat --help` |
| `sim_train` | 稳定 | （未声明） | `%PY% -m sim_train --help` |
| `strategy` | 一次性 | `paper` | `%PY% -m strategy paper --help` |

## 3. 库豁免（9 个，非 CLI 面）

| 模块 | 理由 |
|:--|:--|
| `scripts/v2/CLI注册表.py` | 命令面注册表（`adata`/本判据/文档共用的**唯一真相**；纯数据 + stdlib，无 argv） |
| `scripts/v2/CLI词表.py` | 旗标词表（规范词根 + 中文旗标登记 + 英文别名；纯数据+判定函数，无 argv） |
| `scripts/v2/交易日历.py` | 被 12 处 import 的日历库；--json 仅用于错误信封，无 CLI 入口（无 __main__/无参数面） |
| `scripts/v2/公告规则.py` | 公告域规则表（被落地/派生/质检 3 处 import），无 argv、无 CLI 入口 |
| `scripts/v2/原始层规则.py` | 原始层域规则表（被 _cryptosrc/补拉/质检 3 处 import），无 argv |
| `scripts/v2/宽度.py` | 中文显示宽度唯一实现（disp_width/trunc/pad + 金标表），被 15 个模块 import；无 argv、无 CLI 入口（对拍在 质检/宽度对拍.py） |
| `scripts/v2/期货规则.py` | 期货域规则表（被落地/质检/apps.live 3 处 import），无 argv |
| `scripts/v2/落地/财务库DDL.py` | 财务库（ducklake_fin）DDL 正本：表/视图 DDL + 不可重建清单；无 argv（`__main__` 只跑自检），被 业务层重建.py 动态加载 |
| `scripts/v2/财务规则.py` | 财务九表清单正本（`TABLES` / `is_fin_table`），被 3 处 import，无 argv、无 CLI 入口 |

## 3b. 数据流 JSON（`--json` 输出数据本身，不套 envelope — 已登记 + **绑活 DEF 锚**）

> 判据 = **F12**（2026-10-26，DEF-20261026-41）：未登记 ⇒ FAIL；登记的锚缺失/已关单 ⇒ FAIL；
> 锚仍 open ⇒ W12 WARN（每次运行点名）。**登记不是永久豁免。**

| 入口 | 输出是什么 | 锚（仍 open 的单） |
|:--|:--|:--|

## 3c. 写数据层命令 × `--dry-run`（机械生成；判据 = W11）

写数据层命令 **33** 个：已有 `--dry-run` **23** · 登记豁免 **4** · **待补 6**。

口径：`--dry-run` 必须**短路在第一次写入之前**（只读挂载算计划 → 打印 → rc=0），**不写 lake / 不写原始层 / 不落文件**。已验证方式见 `.agents\docs\CLI接口规范.md` §6.4。

| 状态 | 入口 | 说明 |
|:--|:--|:--|
| ✅ 有 | `scripts/v2/落地/TradFi日更.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/东财落地.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/中证成分区间重建.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/公告PDF归档.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/公告事件派生.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/公告日更.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/加密mark补史.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/加密metrics补史.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/加密事实层.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/加密归档源.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/加密日更.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/加密统计族派生.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/加密重建.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/加密静态站补数.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/期货日更.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/研报日更.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/研报汇总.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/财务免费源日更.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/财务指标工厂.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/财务时点事件落地.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/落地/财务视图重铸.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/质检/加密事实层自愈.py` | `--dry-run` 只出计划、不写库 |
| ✅ 有 | `scripts/v2/质检/加密覆盖自愈.py` | `--dry-run` 只出计划、不写库 |
| ⬜ 豁免 | `scripts/v2/质检/t10_统计异常.py` | 只读 SQL 体检 |
| ⬜ 豁免 | `scripts/v2/质检/原始层开关一致性.py` | 只读两档对照 |
| ⬜ 豁免 | `scripts/v2/质检/原始层接入.py` | 只读核对（SQL 里含 CREATE 字样触发误判） |
| ⬜ 豁免 | `scripts/v2/质检/跨域写登记.py` | 只读登记表核对（同上） |
| 🔴 待补 | `scripts/v2/实盘数据面.py` | W11 告警中 |
| 🔴 待补 | `scripts/v2/落地/财务东财补期.py` | W11 告警中 |
| 🔴 待补 | `scripts/v2/质检/runs归档计划.py` | W11 告警中 |
| 🔴 待补 | `scripts/v2/质检/夜间轮心跳.py` | W11 告警中 |
| 🔴 待补 | `scripts/v2/质检/定时卡执行台账.py` | W11 告警中 |
| 🔴 待补 | `scripts/v2/质检/陷阱台账.py` | W11 告警中 |

## 4. 已知边界

- **动态探测只在静态判据通过时执行**：没 `--help` 路径的脚本**绝不真跑**（历史上那样会跑主流程、触发全量写库）。⇒ 新增/坏掉的脚本先静态红，修好才被真跑校验。
- **apps\ 侧 CLI**（`apps\strategy\cli.py`、`apps\live\cli.py`、`apps\sim_train\cli.py`）**2026-10-21 已登记进 `CLI注册表._APPS`**（`adata app <动词>` 可发现、可分派，`python -m apps.<名>`）；但**尚未纳入本域扫描面**（F1~F15 不判它们）—— 纳入需先补静态识别规则（它们不是 `scripts/v2` 下的独立脚本，`collect_entries` 扫不到）。🔴 **2026-11-03 补一层**：子命令名已在 **§2b** 机械列出（读 `apps\<名>\cli.py` 的 `KNOWN_SUBCOMMANDS`），**参数面仍不判**（`--help` 里写了什么、接受哪些旗标，本域不管）。
- **`strategy backtest --mode rolling` = 只是目录标签**（`apps\strategy\cli.py` 的 `ROLLING_IS_LABEL_ONLY=True`）：它能过值域校验、产物目录按 `_rolling` 命名，但管线里**没有**滚动/多折逻辑（行为与 `--mode full` 相同）。要 IS/OOS 请用 `python -m strategy sweep`（train=`in_sample` / OOS=`out_of_sample`）；口径见 `.agents\docs\回测产物规范.md`「★ 模式 rolling」。判据 = `apps\strategy\tests\test_backtest_cli.py` 的 `[mode]` 段（文档与实现不一致即红）。
- **英文别名（F15）**：`_cli` 路线的别名由 `_cli.normalize_flags` 自动生效（帮助不列，可发现性由本清单 + CLI接口规范 §5 承担）；其他路线必须在 `--help` 里暴露别名，否则 F15 红。
- `--help` **超时 = 硬红**（判据 F5：说明帮助路径在重活之后）；只有「跑完但 >20s」才 WARN（`--help-max-secs` 可调）。

