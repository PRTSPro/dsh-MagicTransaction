# -*- coding: utf-8 -*-
r"""CLI 注册表 —— **命令面的唯一真相**（2026-10-20 CLI 升级轮，门禁「CLI 注册表」域）。

## 为什么要有它

本仓 Python 侧有 165 个独立脚本入口、Rust 侧 12 个 `md_tools` 子命令（2026-11-11 实测 `len(_PY)`；**数字会漂，引用前当日复算**） —— **没有任何一处能回答
"系统一共有哪些命令、哪些能改数据、哪些是一次性的"**。Agent 找命令靠翻目录/记忆，文档与实现
两处写就会漂（`kb` 整版漏在 usage 首行、门禁域名写死套件数都是同一类事故）。

本表 = **命令面的单一来源**：
  · `adata.py` 用它分派（`adata <domain> <verb> …`）；
  · `质检\CLI体检.py` 用它判 **F11 注册表 ↔ 实际入口双向一致**（少登记红 / 多登记红）；
  · `CLI清单.md` 的"怎么调/域/稳定性"列由它派生；
  · 技能与文档的"命令面"段落引用它。

## 字段（只存**政策**，不存能从源码推出来的东西）

| 字段 | 含义 | 谁判 |
|:--|:--|:--|
| `domain` / `verb` | 路由：`adata <domain> <verb>` | F11 |
| `kind` | `py` = 独立脚本 / `rust` = md_tools 子命令 / `py-m` = `python -m` 模块 | F11 |
| `entry` | py: 相对仓根路径；rust: `md_tools`；py-m: 模块名 | F11 |
| `stability` | `稳定`（被门禁/编排/计划任务引用）/ `工作台`（人工按需）/ `实验`（已能跑但形态/契约仍会变，别写进自动化）/ `一次性`（看完即弃、已退役） | 机械生成后人工复核 + 导入期校验 |
| `writes` | **会写数据层**（lake 写挂载 / 原始层写入）⇒ 必须能 `--dry-run` 或登记豁免 | F15 |
| `machine` | **必须**提供机器接口（`--json` + envelope schema=1） | F21（`True` 无 `--json` ⇒ 红）+ W15（漏记） |
| `dry` | 当前是否已支持 `--dry-run`（**实测基线**，不是要求 —— 必须与 `--help` 一致） | F20（`True` 无旗标 ⇒ 红）+ W14（漏记） |
| `retired` | 已退役入口（默认 `rc=2` 拒跑；`stability` 一律 `一次性`）。**参数面按设计全不可达** ⇒ 能力面判据（F20/F21）与词表判据（F22）据此跳过/对照 | F22 / F20 / F21 |
| `doc` | 一句话说明（`adata help` 展示；退役的写【已退役 日期】） | — |

⚠️ **不存旗标清单**：旗标由各脚本自己声明、由 `CLI体检.py` 实测（F7 已把调用点与白名单对平）。
在这里再抄一份只会制造"第二套真相"。

## 怎么加/改命令

1. 新脚本照 `CLI接口规范` §6 写（`_KNOWN_FLAGS` + `_cli.guard_argv` + `--json` envelope + `--help` 用法行）；
2. 在 `_PY` / `_MD` / `_APPS` 里加一行（`stability` 按上面口径选）；
3. 跑 `%PY% scripts\v2\质检\CLI体检.py --check --check-doc` 与 `%PY% scripts\v2\adata.py help --json`；
4. **忘了登记** ⇒ 门禁「CLI 注册表」红（F11 双向一致），不会静默漏。

## 稳定性分层口径（`_生成注册表` 的规则，改口径同时改门禁判据）

- `一次性`：明确"看完即弃"的对拍脚本 / 金标生成器 / 已退役脚本（**手工清单**，当前 5 条）。
- `稳定`：被 `质检\门禁.py`、`日更机械.py`、`质检\run_all.py` 或 `*.ps1` 引用，或 `STABLE_EXTRA` 名单。
- `工作台`：其余（人工按需调用的质检/审查工具）。

`adata help` 的过滤口径 = `adata.py::cmd_help()` 的实现：**只隐藏 `一次性`**（`实验` 档仍展示）；用 `adata help --json` 的 `data.n` / `data.total` 复算，别按文字描述推。
"""
from __future__ import annotations

import difflib
from pathlib import Path

SCHEMA = 1
ROOT = Path(r"E:\A-data")

# ─────────────────────────────────────────────────────────── Python 侧（机械生成，勿手改）
# ⚠️ 本块由 `工作区\CLI升级_20261020\_生成注册表2.py` 生成；手改会被下次生成覆盖。
_EDIT_HINT = "本块机械生成：新增脚本请重跑生成器或手工加一行（字段见模块 docstring）"

_PY: list[dict] = [
    dict(domain="contract", verb="决策转订单", kind="py", entry="scripts/v2/策略契约/决策转订单.py", stability="工作台", writes=False, machine=True, dry=False, doc="P1 · 决策 → OrderIntent 等价映射 + 全量逐位对拍（2026-10-19）。"),
    dict(domain="contract", verb="契约校验", kind="py", entry="scripts/v2/策略契约/契约校验.py", stability="工作台", writes=False, machine=True, dry=False, doc="策略层契约校验器（P0 · 2026-10-19）。"),
    dict(domain="contract", verb="契约门禁", kind="py", entry="scripts/v2/策略契约/契约门禁.py", stability="工作台", writes=False, machine=True, dry=False, doc="契约门禁 —— 门禁「策略契约」域载体：契约 42 条正负例自检 + 真实 decisions_final 的等价映射抽样（2026-10-21 审查 D1）。"),
    dict(domain="data", verb="内存守卫", kind="py", entry="scripts/v2/内存守卫.py", stability="稳定", writes=False, machine=True, dry=False, doc="内存守卫（`--check` 运行期 / `--static` 静态判据 H12/H13/H79，DEF-20261111-01）—— 全系统顶层约束：**任何操作不得让系统内存占用超过 85%**（老板 2026-10-14 定）。"),
    dict(domain="data", verb="原始层", kind="py", entry="scripts/v2/原始层.py", stability="稳定", writes=False, machine=True, dry=False, doc="原始层（Source Raw Layer）—— **源返回的原样字节** 的落盘正本。"),
    dict(domain="data", verb="回看", kind="py", entry="scripts/v2/回看.py", stability="稳定", writes=False, machine=True, dry=False, doc="回看与自我优化 —— 一个模块管两件资产：① **DSH 会话归档** ② **操作台账（含结果）**"),
    dict(domain="data", verb="备份删除窗口", kind="py", entry="scripts/v2/备份删除窗口.py", stability="稳定", writes=False, machine=True, dry=False, doc="备份删除窗口 —— 把快照删除放进**周末夜间的一次性 Windows 任务**里（老板 2026-10-16 定）。"),
    # 2026-10-24 新增（老板令：工作区 231GB，归档到 G 盘不删）：冷却目录 robocopy /MOVE + E 盘留 junction。
    # 不进 `工作区` 前缀的备份语义不受影响（工作区本就在 backup EXCLUDE_PREFIXES，例外只有 缺陷单）。
    dict(domain="data", verb="工作区归档", kind="py", entry="scripts/v2/工作区归档.py", stability="稳定", writes=False, machine=True, dry=False, doc="工作区归档 —— 冷却任务目录搬到 `G:\\A-data_archive\\`，E 盘原路径留 junction（不删/可读/可还原）；`--plan|--apply|--verify|--restore|--self-test`。"),
    dict(domain="data", verb="复盘", kind="py", entry="scripts/v2/复盘.py", stability="稳定", writes=False, machine=True, dry=False, doc="复盘日报 —— 把「今天一天的工作」按 **日 × 模式（开发 / 生产）** 拼成证据包，并管改进台账闭环。"),
    dict(domain="data", verb="日志", kind="py", entry="scripts/v2/日志.py", stability="稳定", writes=False, machine=True, dry=False, doc="统一日志系统（Python 侧内核 + 查询 CLI）—— 契约正本 .agents\\docs\\日志系统.md（v1 冻结）"),
    dict(domain="data", verb="日更机械", kind="py", entry="scripts/v2/日更机械.py", stability="稳定", writes=False, machine=True, dry=True, doc="日更机械 —— **确定性步骤的编排器**（挂 Windows 计划任务，不依赖任何 AI 会话）。"),
    dict(domain="data", verb="研报规则", kind="py", entry="scripts/v2/研报规则.py", stability="工作台", writes=False, machine=False, dry=False, doc="研报域公共规则（ducklake_rep）：**落地脚本与质检/汇总共用一份口径**。"),
    dict(domain="data", verb="缺陷单", kind="py", entry="scripts/v2/缺陷单.py", stability="稳定", writes=False, machine=True, dry=False, doc="缺陷单.py —— 缺陷单库（`工作区\\缺陷单\\<YYYYMMDD>-NN\\`）的列单/出单/关单载体。"),
    dict(domain="data", verb="沟通台账", kind="py", entry="scripts/v2/沟通台账.py", stability="工作台", writes=False, machine=True, dry=False, doc="沟通台账.py —— 幕僚模式（staff）的跨会话需求台账（`工作区\\沟通台账\\<YYYYMMDD>-NN\\`）的建单/列单/更新/结单载体；幕僚**唯一的写操作**（2026-11-02）。"),
    dict(domain="data", verb="补拉原始层", kind="py", entry="scripts/v2/补拉原始层.py", stability="稳定", writes=False, machine=True, dry=True, doc="原始层补拉 —— 凌晨无人值守任务的正本（\"lake 有、原始层缺\"的日子逐域回填）。"),
    dict(domain="data", verb="路径", kind="py", entry="scripts/v2/路径.py", stability="稳定", writes=False, machine=True, dry=False, doc="三层架构路径 **单一来源**（2026-10-17 老板令：原始层 / 事实层迁 D 盘）。"),
    dict(domain="land", verb="ETF公司行为", kind="py", entry="scripts/v2/落地/ETF公司行为.py", stability="工作台", writes=False, machine=True, dry=True, doc="ETF 公司行为（分红 / 份额折算）事件表落地 —— 2026-10-11"),
    dict(domain="land", verb="ETF日更", kind="py", entry="scripts/v2/落地/ETF日更.py", stability="稳定", writes=False, machine=True, dry=True, doc="ETF 日更（`--day-source tx|em|batch` 主备切换 `--no-fallback`/`--fallback-max`/`--em-pause`）—— 腾讯 fqkline → D:/A-data/fact/etf；当日累计 90% 闸门（DEF-20261103-02/04-01/06-01）"),
    dict(domain="land", verb="东财落地", kind="py", entry="scripts/v2/落地/东财落地.py", stability="稳定", writes=True, machine=True, dry=True, doc="东财数据中心落地（龙虎榜 / 两融 / 大宗 / 解禁 / 股东户数 / 分红）—— 表族一次拉齐。"),
    dict(domain="land", verb="中证成分区间重建", kind="py", entry="scripts/v2/落地/中证成分区间重建.py", stability="工作台", writes=True, machine=False, dry=True, doc="中证成分区间重建(调样公告链 → ducklake_pools.index_cons_history)"),
    dict(domain="land", verb="中证调样公告落地", kind="py", entry="scripts/v2/落地/中证调样公告落地.py", stability="工作台", writes=False, machine=False, dry=False, doc="中证指数调样公告落地(csindex 官网 → 元数据/中证调样公告/)"),
    dict(domain="land", verb="交易日历刷新", kind="py", entry="scripts/v2/落地/交易日历刷新.py", stability="工作台", writes=False, machine=True, dry=True, doc="交易日历刷新（2026-10-05 全项目 review ASHARE-PIPE-01 的**写方**）。"),
    dict(domain="land", verb="公告PDF归档", kind="py", entry="scripts/v2/落地/公告PDF归档.py", stability="工作台", writes=True, machine=True, dry=True, doc="公告PDF归档（`--gate` 日更 ⑧g 开关，默认关 / `--coverage` 覆盖率读数）—— 巨潮静态服务器 → E:\\A-data\\ann_pdf\\"),
    dict(domain="land", verb="公告事件派生", kind="py", entry="scripts/v2/落地/公告事件派生.py", stability="稳定", writes=True, machine=True, dry=True, doc="⑧d 落地_公告事件派生(ducklake_ann.ann_master → ducklake_fin.ann_forecast/ann_express/ann_disclosure)"),
    dict(domain="land", verb="公告日更", kind="py", entry="scripts/v2/落地/公告日更.py", stability="稳定", writes=True, machine=True, dry=True, doc="⑧c 落地_公告日更(巨潮全量公告 → ducklake_ann + 正文 markdown)"),
    dict(domain="land", verb="分钟单位修正_688", kind="py", entry="scripts/v2/落地/分钟单位修正_688.py", stability="工作台", writes=False, machine=True, dry=False, doc="手工专用：分钟事实层『科创板成交量×100』回修（2026-10-12，按需手动跑）"),
    dict(domain="land", verb="分钟备用通道", kind="py", entry="scripts/v2/落地/分钟备用通道.py", stability="工作台", writes=False, machine=False, dry=False, doc="T1d · 分钟备用通道(保底爬虫)"),
    dict(domain="land", verb="分钟腾讯日更", kind="py", entry="scripts/v2/落地/分钟腾讯日更.py", stability="稳定", writes=False, machine=True, dry=True, doc="T1c · 落地_分钟腾讯日更(免费源)"),
    dict(domain="land", verb="加密归档源", kind="py", entry="scripts/v2/落地/加密归档源.py", stability="稳定", writes=True, machine=True, dry=True, doc="加密归档源落地（Binance 官方公共数据归档 data.binance.vision → ducklake_crypto_v2）"),
    dict(domain="land", verb="加密事实层", kind="py", entry="scripts/v2/落地/加密事实层.py", stability="工作台", writes=True, machine=True, dry=True, doc="加密事实层落地（原始层 → `fact\\crypto` 天×档一文件；P1 规范 + P2 填充 + 断点续跑）"),
    dict(domain="land", verb="加密重建", kind="py", entry="scripts/v2/落地/加密重建.py", stability="工作台", writes=True, machine=True, dry=True, doc="加密业务层 v2 批量重建器（事实层 → ducklake_crypto_v2，月×档 一个事务）"),
    dict(domain="land", verb="加密日更", kind="py", entry="scripts/v2/落地/加密日更.py", stability="稳定", writes=True, machine=True, dry=True, doc="加密日更落地（Binance 免费公共源 → ducklake_crypto_v2）"),
    dict(domain="land", verb="加密mark补史", kind="py", entry="scripts/v2/落地/加密mark补史.py", stability="工作台", writes=True, machine=True, dry=True, doc="把 `crypto.funding.mark_price` 的历史空洞用 Binance Vision `markPriceKlines(1h)` 月档（缺则日档兜底）补齐：**只写原始层 + 事实层**，只补坏行（NULL/≤0/NaN/inf），已有有效值一行不改；`_meta` 额外写 `mark_filled_from/mark_filled_rows/mark_unfilled_rows` 三个 attestation 键；`source_kind=lake_baseline` 的日默认跳过（不许谎报 raw）。子命令 `--plan/--apply/--verify/--self-test`，另有 `--dry-run` 真只读与 `--until/--pause-window` 时间闸；`--json` 走 envelope schema=1；**不写业务层**（装载归 `加密重建.py --load-day`）。"),
    dict(domain="land", verb="加密metrics补史", kind="py", entry="scripts/v2/落地/加密metrics补史.py", stability="工作台", writes=True, machine=False, dry=True, doc="加密 metrics_5m **历史补史**（REST `/futures/data/*` 只有 30 天滚动窗 ⇒ 全史只能取 Binance Vision 日档）：原始层 → 事实层，JSONL checkpoint 断点续跑 + 幂等；子命令 `plan/run/verify/neg-test/selftest-dry/selftest-window`，覆盖表与失败分桶落 `工作区\\加密历史维度补全_<日期>\\`；`run` 支持 `--dry-run`（只读预演）与两个时间闸 `--until HH:MM`（到点优雅收工、rc=0）/`--pause-window 起-止,...`（窗口内不派新单，避开 08:30/11:15/15:15 日更写窗）；**不写业务层**（装载归 `加密重建.py`）。"),
    dict(domain="land", verb="加密维持保证金档位", kind="py", entry="scripts/v2/落地/加密维持保证金档位.py", stability="工作台", writes=False, machine=True, dry=True, doc="加密维持保证金档位.py —— 生成**逐符号**维持保证金档位 + 强平清算费率"),
    dict(domain="land", verb="加密统计族派生", kind="py", entry="scripts/v2/落地/加密统计族派生.py", stability="工作台", writes=True, machine=True, dry=True, doc="加密统计族派生（metrics_5m 事实层 → 统计族三表 `open_interest`/`long_short`/`taker_ratio` 事实层，`period='5m'` 与既有 `1h` 并存）：只写事实层、原始层不动、业务层由 `加密重建.py --load` 带过去；逐格 NULL（禁 0 填充/禁前值），`taker_ratio.buy_vol/sell_vol` 按源缺列全 NULL；落盘走官方写口 `加密事实层.archive_fact_upsert`（合并 + 缩水守卫 + `_meta.rows` 自校验），`attest` 记 `derived_from/period/source_rows/covered_symbols`；子命令 `plan/apply/verify` + `--dry-run` + `--self-test`（9 例）；判据 = 落地回归 CRYPTOSTATS-01a/b/c。"),
    dict(domain="land", verb="加密杠杆与下单规则", kind="py", entry="scripts/v2/落地/加密杠杆与下单规则.py", stability="工作台", writes=False, machine=False, dry=True, doc="加密杠杆与下单规则.py —— 生成**逐标的杠杆档位**（P0-2）与**下单过滤器**（step/tick/minNotional，P1-2）；人读输出（无 `--json`），机器侧读产物文件（2026-11-30，DEF-20261110-11）"),
    dict(domain="land", verb="复权因子xdxr", kind="py", entry="scripts/v2/落地/复权因子xdxr.py", stability="稳定", writes=False, machine=True, dry=False, doc="T3b · 落地_复权因子xdxr(免费源自算)；2026-11-30 补 `--json`（envelope schema=1，日志进 data.log_tail）"),
    dict(domain="land", verb="复权因子落地", kind="py", entry="scripts/v2/落地/复权因子落地.py", stability="一次性", writes=False, machine=True, dry=False, retired=True, doc="T3 · 落地_复权因子【已退役 2026-10-19】"),
    dict(domain="land", verb="实时快照", kind="py", entry="scripts/v2/落地/实时快照.py", stability="工作台", writes=False, machine=True, dry=False, doc="实时快照通道 —— A 股**当日快照**（协议正本；apps\\live 只调用、不重写协议）。"),
    dict(domain="land", verb="快讯日更", kind="py", entry="scripts/v2/落地/快讯日更.py", stability="工作台", writes=False, machine=True, dry=True, doc="快讯日更.py —— **消息面（快讯/新闻）拉取**：源原样字节 → 原始层 → 事实层 parquet。"),
    dict(domain="land", verb="指数成分月度落地", kind="py", entry="scripts/v2/落地/指数成分月度落地.py", stability="一次性", writes=False, machine=False, dry=False, retired=True, doc="指数成分月度快照落地(tushare index_weight → ducklake_pools)【已退役 2026-10-19】"),
    dict(domain="land", verb="指数日线腾讯", kind="py", entry="scripts/v2/落地/指数日线腾讯.py", stability="稳定", writes=False, machine=True, dry=True, doc="T4i · 落地_指数日线腾讯(免费源)"),
    dict(domain="land", verb="日切片落地", kind="py", entry="scripts/v2/落地/日切片落地.py", stability="一次性", writes=False, machine=False, dry=False, retired=True, doc="T1 · 落地_日切片【已退役 2026-10-19】"),
    dict(domain="land", verb="期货日更", kind="py", entry="scripts/v2/落地/期货日更.py", stability="稳定", writes=True, machine=True, dry=True, doc="期货日更（`--fact-backfill` 原始层→事实层回填 / `--no-fact` 跳过事实层）—— 新浪分钟/日线 + 东财合约清单 → ducklake_fut（DEF-20261110-62）"),
    dict(domain="land", verb="TradFi日更", kind="py", entry="scripts/v2/落地/TradFi日更.py", stability="工作台", writes=True, machine=True, dry=True, doc="TradFi 永续日更（币安 exchangeInfo + 1d → raw/tradfi + fact/tradfi + ducklake_tradfi）—— 阶段 A 只攒历史、不接回测引擎（DEF-20261205-01）"),
    dict(domain="land", verb="派生频率落地", kind="py", entry="scripts/v2/落地/派生频率落地.py", stability="稳定", writes=False, machine=True, dry=True, doc="T3b · 落地_派生频率"),
    dict(domain="land", verb="知识库元数据增强", kind="py", entry="scripts/v2/落地/知识库元数据增强.py", stability="工作台", writes=False, machine=True, dry=True, doc="手工专用：知识库卡片元数据增强（架构约定·档2，2026-10-10）。"),
    dict(domain="land", verb="知识库入库", kind="py", entry="scripts/v2/落地/知识库入库.py", stability="工作台", writes=False, machine=True, dry=True, doc="手工专用：知识入库：库外资料（研报 PDF / md / txt）→ E:\\投资知识库\\40-投研 摘要卡。"),
    dict(domain="land", verb="知识库源存档", kind="py", entry="scripts/v2/落地/知识库源存档.py", stability="工作台", writes=False, machine=True, dry=True, doc="手工专用：知识库信源存档：URL / 本地正本 → 抓存到 E:\\投资知识库\\95-网页存档 → 输出卡片可用的引用串。"),
    dict(domain="land", verb="研报日更", kind="py", entry="scripts/v2/落地/研报日更.py", stability="稳定", writes=True, machine=True, dry=True, doc="研报日更（东财研报中心 → ducklake_rep + rep_md\\ 正文存档）—— 日更 ⑧e 步。"),
    dict(domain="land", verb="研报汇总", kind="py", entry="scripts/v2/落地/研报汇总.py", stability="稳定", writes=True, machine=True, dry=True, doc="研报汇总（ducklake_rep → 派生表 + 日汇总 md/json）—— 日更 ⑧e 的第二步。"),
    dict(domain="land", verb="筹码分布", kind="py", entry="scripts/v2/落地/筹码分布.py", stability="工作台", writes=False, machine=True, dry=False, doc="手工专用·**研究用/暂不迁 Rust**（DEF-20261111-03 登记；理由与重开条件见脚本 docstring 的「登记」节）：筹码分布（CYQ）—— 移动成本分布 + 集中度/获利盘/穿透率，落 `D:/A-data/fact/cyq`。"),
    dict(domain="land", verb="行业分类", kind="py", entry="scripts/v2/落地/行业分类.py", stability="工作台", writes=False, machine=True, dry=False, doc="手工专用：行业分类维表 —— 从东财每日估值表构建**带时点**的行业维表 biz.dim_industry。"),
    dict(domain="land", verb="补落调样公告", kind="py", entry="scripts/v2/落地/补落调样公告.py", stability="工作台", writes=False, machine=False, dry=True, doc="把\"中证调样公告链\"的**源数据**落进原始层（域 `pool`）—— 7 个 csi 池的重建输入。"),
    dict(domain="land", verb="财务免费源日更", kind="py", entry="scripts/v2/落地/财务免费源日更.py", stability="稳定", writes=True, machine=True, dry=True, doc="财务免费源日更（`--fact-backfill`/`--fact-force`/`--fact-from-lake`/`--fact-coverage`）—— 通达信 gpcw 期文件 → ducklake_fin（DEF-20261110-62）"),
    # 2026-11-19 补登记（F11 未登记判红）：东财补 gpcw 空壳期；**只有 `--plan` 没有 `--dry-run`**
    # ⇒ `dry=False` 是实测真话（`--plan` 只读但不叫这名，F20 只认字面 `--dry-run`）。
    dict(domain="land", verb="财务东财补期", kind="py", entry="scripts/v2/落地/财务东财补期.py", stability="工作台", writes=True, machine=True, dry=False, doc="东财 F10/DMSK 补 gpcw **空壳期**（`--plan` 只读 / `--apply` 写 / `--verify` 三方核对 / `--self-test`）—— 原始层 raw/gpcw + 事实层 gpcw_src（合并 TDX 优先）+ fin.src_gpcw 逐期 DELETE+INSERT（写后读回 fail-closed）+ 台账 `gpcw-em` 一行；配套 8a「空壳不覆盖」守卫（DEF-20261119-01）"),
    dict(domain="land", verb="财务公告流", kind="py", entry="scripts/v2/落地/财务公告流.py", stability="一次性", writes=False, machine=True, dry=False, retired=True, doc="⑪ 落地_财务公告流【已退役 2026-10-05】"),
    dict(domain="land", verb="财务指标工厂", kind="py", entry="scripts/v2/落地/财务指标工厂.py", stability="稳定", writes=True, machine=True, dry=True, doc="⑩ 财务指标工厂:gpcw 三大报表 → fina_indicator 派生指标(ind_calc 表)"),
    dict(domain="land", verb="财务数据落地", kind="py", entry="scripts/v2/落地/财务数据落地.py", stability="一次性", writes=False, machine=False, dry=False, retired=True, doc="T6 · 落地_财务数据【已退役 2026-10-19】"),
    dict(domain="land", verb="财务时点事件落地", kind="py", entry="scripts/v2/落地/财务时点事件落地.py", stability="稳定", writes=True, machine=True, dry=True, doc="财务时点事件落地 —— 把口径正本 fin_point_views.sql 物化进 ducklake_fin。"),
    # 2026-10-26 新增（DEF-20261026-39）：九张财务事实表 → `biz` 视图的**唯一重铸入口**。
    # 此前入口在链外（`财务数据落地.py::register_views`，tushare 凭据双死）⇒ 视图年列表冻结。
    # `--plan` = 只读核对（哪些年"文件在、视图不读"）；真铸会写 biz lake catalog（`writes=True`）。
    dict(domain="land", verb="财务视图重铸", kind="py", entry="scripts/v2/落地/财务视图重铸.py", stability="稳定", writes=True, machine=True, dry=True, doc="九张财务事实表 → biz 视图（**目录扫描**，新一年文件自动可见）；在役入口 = 财务免费源日更.py --重建视图"),
    dict(domain="meta", verb="元数据清洗", kind="py", entry="scripts/v2/元数据/元数据清洗.py", stability="工作台", writes=False, machine=True, dry=True, doc="数据清洗(全做版)"),
    dict(domain="meta", verb="同步元数据表", kind="py", entry="scripts/v2/元数据/同步元数据表.py", stability="工作台", writes=False, machine=True, dry=False, doc="把元数据映射表写入业务层 lake(2026-09-28 起;原 minute_v2.duckdb 已退役)"),
    dict(domain="qc", verb="A股制度与流动性实测", kind="py", entry="scripts/v2/质检/A股制度与流动性实测.py", stability="工作台", writes=False, machine=True, dry=False, doc="A股制度与流动性实测：用本机全量分钟数据实证交易制度约束与容量锚。"),
    dict(domain="qc", verb="缺口账本导出", kind="py", entry="scripts/v2/质检/缺口账本导出.py", stability="工作台", writes=False, machine=True, dry=False, doc="缺口账本导出：把正本 `_state\\缺口账本\\<域>.json` 导成容器可读的扁平副本 `accepted_gaps.json`（C3/P4/H5 的唯一输入），`--check` 判正本↔副本是否同步；已挂 `远端实盘.py deploy`（up 之前自动同步）。"),
    dict(domain="qc", verb="CLI体检", kind="py", entry="scripts/v2/质检/CLI体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="CLI 体检 —— 门禁域「CLI 契约」/「CLI 契约（自检）」"),
    dict(domain="qc", verb="研究工场体检", kind="py", entry="scripts/v2/质检/研究工场体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="研究工场域 · 资产体检（F1~F8，只做静态/秒级检查）—— 门禁域「研究工场域」；`--self-test` 用变异实证 F2/F3/F5 真能红。"),
    dict(domain="qc", verb="孤儿进程", kind="py", entry="scripts/v2/质检/孤儿进程.py", stability="稳定", writes=False, machine=True, dry=False, doc="孤儿进程体检（门禁「孤儿进程」域）：年龄 ≥6h + 工作区空闲 ≥2h ⇒ 卡死嫌疑；父进程已死 ⇒ 孤儿；只报不杀。"),
    dict(domain="qc", verb="进程树", kind="py", entry="scripts/v2/进程树.py", stability="稳定", writes=False, machine=True, dry=False, doc="进程树收尾（2026-11-19 原始层质检孤儿事故的修复本体，属**预防**；与上一条「孤儿进程」= **探测**互补）：Job Object(`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) 让后代活不过父进程；`kill_tree` / `run(timeout=)` 收整棵树并轮询复核；`alive()` 只读查询（不杀）。**不改判据**：只决定「进程怎么死」，不决定「数据合不合格」。`--self-test` 24 例真起「父→子→孙」；`ADATA_NO_PROC_JOB=1` 是排障开关与自检对照组。"),
    dict(domain="qc", verb="工作区归档体检", kind="py", entry="scripts/v2/质检/工作区归档体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="工作区归档台账 ↔ E 盘 junction 一致性判据（门禁「工作区归档域」W1~W5，含 8 例自检）。"),
    dict(domain="qc", verb="ETF质检", kind="py", entry="scripts/v2/质检/ETF质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="ETF 域质检 —— 事实层 + **公司行为事件表**的可跑判据（2026-10-11 新增，已挂门禁）；2026-11-12 增 E8 源侧健康度（etf_source_health.json，连续 2 个交易日 <90% 判红）"),
    dict(domain="qc", verb="lake视图路径", kind="py", entry="scripts/v2/质检/lake视图路径.py", stability="稳定", writes=False, machine=True, dry=False, doc="lake 视图路径门禁：在役 lake 的视图定义 / 数据文件路径必须只引用本仓（E:\\A-data）。"),
    dict(domain="qc", verb="客户端插件形态", kind="py", entry="scripts/v2/质检/客户端插件形态.py", stability="稳定", writes=False, machine=True, dry=False, doc="客户端插件形态门禁（2026-11-12 新增）：apps 下每个声明 `dsh.client` 的包，**静态**逐包隔离真跑 bundle + **动态**真实 boot graph（含跨包 require.async）判 Cordis 插件形态；红时点名包/文件/形态/与真实加载器同源的报错语义（事故：`@local/dsh-chart-board-ui` 缺 `apply` ⇒ 整棵客户端插件树初始化失败、仪表台白屏）。"),
    dict(domain="qc", verb="run_all", kind="py", entry="scripts/v2/质检/run_all.py", stability="稳定", writes=False, machine=False, dry=False, doc="v2 质检汇总:顺序执行 T1~T10,汇总 PASS/WARN/FAIL/SKIP"),
    dict(domain="qc", verb="t10_统计异常", kind="py", entry="scripts/v2/质检/t10_统计异常.py", stability="工作台", writes=True, machine=True, dry=False, doc="T10 统计异常:不可能收益 / 量额矛盾 / OHLC 关系(2026-09-27 数据库优化 P2)"),
    dict(domain="qc", verb="t1_结构完整性", kind="py", entry="scripts/v2/质检/t1_结构完整性.py", stability="工作台", writes=False, machine=True, dry=False, doc="T1 结构完整性:事实层文件级体检"),
    dict(domain="qc", verb="t2_全量对账", kind="py", entry="scripts/v2/质检/t2_全量对账.py", stability="工作台", writes=False, machine=True, dry=False, doc="T2 全量对账:v2 总行数 = v1 冻结基准行数 + v2 源覆盖之后新增的切片行数"),
    dict(domain="qc", verb="t3_数据质量抽查", kind="py", entry="scripts/v2/质检/t3_数据质量抽查.py", stability="工作台", writes=False, machine=True, dry=False, doc="T3 数据质量抽查:抽样月文件(随机 4 个)+ 全部日文件"),
    dict(domain="qc", verb="t4_因子表", kind="py", entry="scripts/v2/质检/t4_因子表.py", stability="工作台", writes=False, machine=True, dry=False, doc="T4 因子表:结构(重复/正数/单调不减) + 覆盖(对照 stock_universe 有数据标的)"),
    dict(domain="qc", verb="t5_业务层", kind="py", entry="scripts/v2/质检/t5_业务层.py", stability="工作台", writes=False, machine=True, dry=False, doc="T5 业务层:import_log 对账 + 复权抽样 + 不可能值护栏 + 派生频率核对 + 60min 视图 + 元数据表检查"),
    dict(domain="qc", verb="t6_指标库", kind="py", entry="scripts/v2/质检/t6_指标库.py", stability="工作台", writes=False, machine=True, dry=False, doc="T6 指标库:ind_log 对账 + 滞后检查 + oracle 数值抽验"),
    dict(domain="qc", verb="t7_指数", kind="py", entry="scripts/v2/质检/t7_指数.py", stability="工作台", writes=False, machine=True, dry=False, doc="T7 指数库:ducklake_idx(2026-09-29 由 index.duckdb 迁入)三方对账 + import_log 日粒度 + 日历连续性"),
    dict(domain="qc", verb="t9_口径回归", kind="py", entry="scripts/v2/质检/t9_口径回归.py", stability="工作台", writes=False, machine=True, dry=False, doc="T9 口径回归:golden fixture 冻结值 vs 实时指标库逐位比对(2026-09-27 数据库优化 P2)"),
    dict(domain="qc", verb="业务层重建", kind="py", entry="scripts/v2/质检/业务层重建.py", stability="稳定", writes=False, machine=True, dry=False, doc="业务层重建（`--domain` 逐域 / `--list-domains` 结论表，DEF-20261110-98）—— 「可从原始层+事实层重建」的**可复现验证载体**（J3 契约，2026-10-17 立）"),
    dict(domain="qc", verb="东财质检", kind="py", entry="scripts/v2/质检/东财质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="东财域质检（只读）：账本/实存/接口声明三向对账 + 结构判据 + 新鲜度。"),
    dict(domain="qc", verb="事实台账", kind="py", entry="scripts/v2/质检/事实台账.py", stability="工作台", writes=False, machine=True, dry=False, doc="事实台账驱动器 —— 把「文档里反复出现的结构计数/口径值」变成可机械核验的单一正本。"),
    dict(domain="qc", verb="健康检查", kind="py", entry="scripts/v2/质检/健康检查.py", stability="稳定", writes=False, machine=True, dry=False, doc="v2 健康检查:日更后跑一条命令,30 秒内给出全库健康结论"),
    dict(domain="qc", verb="元数据一致性", kind="py", entry="scripts/v2/质检/元数据一致性.py", stability="工作台", writes=False, machine=True, dry=False, doc="元数据一致性 —— `stock_universe` vs 实际数据的**只读探测**（日更末尾跑，不一致就点名）。"),
    dict(domain="qc", verb="公告质检", kind="py", entry="scripts/v2/质检/公告质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="公告域质检（ducklake_ann，2026-10-05 新增）"),
    dict(domain="qc", verb="共享层边界", kind="py", entry="scripts/v2/质检/共享层边界.py", stability="稳定", writes=False, machine=True, dry=False, doc="共享层边界 —— 门禁域「共享层边界」/「共享层边界（自检）」"),
    dict(domain="qc", verb="内容指纹", kind="py", entry="scripts/v2/质检/内容指纹.py", stability="稳定", writes=False, machine=True, dry=False, doc="内容指纹（Q5/Q10 落地，2026-10-04）"),
    dict(domain="qc", verb="仓根洁净度", kind="py", entry="scripts/v2/质检/仓根洁净度.py", stability="稳定", writes=False, machine=True, dry=False, doc="仓根洁净度 —— 仓库根目录不许长临时产物（2026-10-22 `tempfile` 回退 cwd 的回归守卫）。"),
    dict(domain="qc", verb="文本完整性", kind="py", entry="scripts/v2/质检/文本完整性.py", stability="稳定", writes=False, machine=True, dry=False, doc="文本完整性 —— 控制字符/孤立 CR/非法 UTF-8/Python 无效转义（2026-10-22 立，建域当天扫出 3 处真损坏）。"),
    dict(domain="qc", verb="自检覆盖", kind="py", entry="scripts/v2/质检/自检覆盖.py", stability="稳定", writes=False, machine=True, dry=False, doc="自检覆盖 —— 有 `--self-test` 的判据脚本**必须真有人跑**（治「判据写了没人跑」复发）。"),
    dict(domain="qc", verb="判据自检", kind="py", entry="scripts/v2/质检/判据自检.py", stability="稳定", writes=False, machine=True, dry=False, doc="判据自检（汇总）—— 把 19 个「门禁不带旗标」的判据自检真跑一遍，任一 rc≠0 即红。"),
    dict(domain="qc", verb="财务可重建性", kind="py", entry="scripts/v2/质检/财务可重建性.py", stability="稳定", writes=False, machine=True, dry=False, doc="财务可重建性 —— tsh_* 九表键集必须仍被事实层覆盖（把「fin 不可重建」变成可判红的判据）。"),
    dict(domain="qc", verb="反模式扫描", kind="py", entry="scripts/v2/质检/反模式扫描.py", stability="稳定", writes=False, machine=True, dry=False, doc="反模式扫描 —— 7 类禁用写法（executemany/OR IGNORE/DATE ?/count(*) rows/LEFT ASOF/表函数括号/视图 glob）的棘轮判据。"),
    dict(domain="qc", verb="lake元数据体检", kind="py", entry="scripts/v2/质检/lake元数据体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="lake 元数据体检 —— 9 lake 的 catalog WAL / data_path 在役 / 列注册 / 抽样文件在盘（只读 sqlite）。"),
    dict(domain="qc", verb="实盘容器", kind="py", entry="scripts/v2/质检/实盘容器体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="实盘容器体检 —— 容器里的 Linux 制品是不是当前源码编出来的（能力可观测面：镜像内 strategy backtest --help 必含 REQUIRED_BACKTEST_FLAGS）。"),
    dict(domain="qc", verb="陷阱台账", kind="py", entry="scripts/v2/质检/陷阱台账.py", stability="稳定", writes=True, machine=True, dry=False, doc="陷阱台账 —— 已知陷阱每条必须登记 status/载体/judge/review_due（--write-index 刷新索引）。"),
    dict(domain="qc", verb="制品新鲜度", kind="py", entry="scripts/v2/质检/制品新鲜度.py", stability="稳定", writes=False, machine=True, dry=False, doc="制品新鲜度门禁：release 二进制必须比它依赖的源码新。"),
    dict(domain="qc", verb="加密取数回归", kind="py", entry="scripts/v2/质检/加密取数回归.py", stability="稳定", writes=False, machine=True, dry=False, doc="加密取数回归 —— 2026-10-20「脚本升级」三条验收判据的机械版（**离线、可判红**）。"),
    dict(domain="qc", verb="加密口径对拍", kind="py", entry="scripts/v2/质检/加密口径对拍.py", stability="工作台", writes=False, machine=True, dry=False, doc="加密市场规则口径 oracle + Rust 金标生成器（2026-10-02，加密支持 阶段 3）"),
    # 🔴 2026-11-10（加密域重构 PLAN §4 B0 / B0b）：两个新判据脚本。`stability="稳定"` 的依据 =
    #    注册表口径「被 `质检\门禁.py` 引用」——两者都是门禁域载体（域「加密口径代数」/「加密文档断言」），
    #    不是人工按需调用的工作台工具。⚠️ 本块是机械生成块（生成器 = 一次性工作区脚本
    #    `工作区\CLI升级_20261020\_生成注册表2.py`，已停更 3 周、重跑会丢后期手加条目）⇒ 本轮手工加行，
    #    判据交给门禁「CLI 注册表」域（F11 双向一致）逐条核。
    dict(domain="qc", verb="加密口径代数", kind="py", entry="scripts/v2/质检/加密口径代数.py", stability="稳定", writes=False, machine=True, dry=False, doc="加密口径世代判据（PLAN §4 B0）：扫 1,977 个 metrics.json 把 costs 组合映射到世代；未登记组合 / 与 NOTES 声明不一致 ⇒ 红；5 例自证恒跑"),
    dict(domain="qc", verb="加密文档断言", kind="py", entry="scripts/v2/质检/加密文档断言.py", stability="稳定", writes=False, machine=True, dry=False, doc="加密域文档断言台账判据（PLAN §4 B0b）：逐项 proof（grep≥N / 必须已消失 / 命令 rc=0）+ 错句还在=红；5 例自证恒跑"),
    # 🔴 2026-11-10（lead 派单）：**加密账本新鲜度** —— 门禁域载体（「稳定」的依据 = 被 `质检\门禁.py` 引用）。
    #    判据本体**不在这里**：唯一实现 = `scripts/v2/落地/加密事实层.py --check-daysource`（`1bbff1a`）；
    #    本脚本只做包装（起子进程 → 转信封）+ 自证（红/绿/fail-closed 五例）⇒ `writes=False`。
    dict(domain="qc", verb="加密账本新鲜度", kind="py", entry="scripts/v2/质检/加密账本新鲜度.py", stability="稳定", writes=False, machine=True, dry=False, doc="加密账本新鲜度：`day_source.emitted_at` ≥ `source_conflicts.generated_at`（缺值一律红，fail-closed）；口径唯一实现 = 落地\\加密事实层.py --check-daysource；自证 5 例恒跑"),
    # 🔴 2026-11-10（**lead 扩权**：B6 队友本轮没有 CLI 注册表写权，由本轮代登记）：
    #    **加密元数据新鲜度** = B6（PLAN §4-B6）的判据载体 —— 仓内真值快照
    #    `scripts\v2\元数据\crypto\*.json` 的过期判据（>90 天 WARN / >180 天 FAIL；
    #    `source_env=="testnet"` ⇒ WARN + 产物标 `tiers_env="testnet_unverified"`）。
    #    `stability="工作台"` 是**按注册表口径的机械判定**：此刻 `门禁.py` 还没挂它的域
    #    （"稳定"的定义 = 被 `门禁.py` / `日更机械.py` / `run_all.py` / `*.ps1` 引用）。
    #    ⚠️ B6 把「加密元数据新鲜度」域挂上 GATES 之后，**这一行应改成 `稳定`**（改一个词）。
    dict(domain="qc", verb="加密元数据新鲜度", kind="py", entry="scripts/v2/质检/加密元数据新鲜度.py", stability="工作台", writes=False, machine=True, dry=False, doc="加密元数据新鲜度（PLAN §4-B6）：仓内交易所真值快照的过期判据（>90 天 WARN / >180 天 FAIL；testnet 源标未验证）"),
    dict(domain="qc", verb="加密质检", kind="py", entry="scripts/v2/质检/加密质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="加密域质检（ducklake_crypto_v2，2026-10-02 新增）"),
    # DEF-20261128-02 ④（2026-12-01）：**单标的单日资金费结算次数 vs 源**。
    # 存量 C 系（C7 水位 / C3 存量缺口 / C12 逐符号落后 / C20 出处结构）对"某标的某天少一次结算"结构性失明。
    dict(domain="qc", verb="加密结算次数对拍", kind="py",
         entry="scripts/v2/质检/加密结算次数对拍.py", stability="稳定", writes=False,
         # dry=False 是**真话**：本脚本纯只读（不写 lake/事实层/原始层以外的任何状态），
         # 没有也**不需要** --dry-run；按 F20 的口径登记成 dry=True 才是谎报能力。
         machine=True, dry=False,
         doc="单标的单日 funding 结算次数 **vs 源 API**（缺一次即红；库多出只 WARN；取不到源记 nodata 不判绿）。--symbols N --days N/--day/--only/--json/--self-test；日窗口 = 半开 [00:00Z, 次日00:00Z)，默认只看已收线日"),
    # 🔴 2026-10-29（生产就绪轮，DEF-20261029-05）：
    #   · `加密覆盖自愈` = 缺口自愈载体（C16 口径找缺口 → vision/REST 补原始层；挂 cryptonight 的 n2b）
    #   · `加密生产就绪验收` = 一条命令出验收判决（A 数据完整性 / B 三层一致 / C 业务口径 / D 运维）
    dict(domain="qc", verb="加密覆盖自愈", kind="py", entry="scripts/v2/质检/加密覆盖自愈.py",
         stability="稳定", writes=True, machine=True, dry=True,
         doc="加密逐日逐档覆盖缺口自愈（找缺口 → vision 静态站补 kline / REST 补统计族；**只补原始层**）"),
    dict(domain="land", verb="加密静态站补数", kind="py", entry="scripts/v2/落地/加密静态站补数.py",
         stability="稳定", writes=True, machine=False, dry=True,
         doc="用 data.binance.vision 静态站补 kline 原始层（**只落原始层、不写库**；不占 API weight、无保留期）"
             "—— 2026-10-30 从工作区转正（原 `_vision补原始层.py`，被日更 n2b 每天调用）；"
             "2026-11-19 补 `--dry-run`（真只读：只打计划、不下载不落盘；自检比对原始层 mtime/sha256 前后一致）；"
             "人读输出（无 `--json`，机器侧读原始层文件与退出码；2026-11-30，DEF-20261110-11）"),
    dict(domain="qc", verb="加密生产就绪验收", kind="py", entry="scripts/v2/质检/加密生产就绪验收.py",
         stability="稳定", writes=False, machine=True, dry=False,
         doc="加密域生产就绪验收（C16 覆盖率 / C15+V1~V8 / --audit 三月 / 运维自动化 四组判据，任一组红即 rc=1）"),
    dict(domain="qc", verb="加密重建对拍", kind="py", entry="scripts/v2/质检/加密重建对拍.py",
         stability="稳定", writes=False, machine=True, dry=False,
         doc="v2 ↔ 旧库 逐 (数据集,档,月) 对拍（快档抽 2 月 / 全量 86 月）"),
    dict(domain="qc", verb="加密事实层质检", kind="py", entry="scripts/v2/质检/加密事实层质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="加密事实层质检（`fact\\crypto`，门禁域「加密事实层」：F1 目录列契约 / F2 天数连续 / F3 _meta / F4 指纹 / F0 判据自检）"),
    # 🔴 2026-10-31（02:10 质检轮，DEF-20261030-06）：`加密事实层自愈` 是 cryptonight **n2c** 的载体
    #   （C3 的 `fact_stale` → 重做事实层 + 重载业务层），2026-10-30 新增时**漏登记** ⇒ 门禁
    #   「CLI 注册表」F11（未登记）与「CLI 契约」F6 同时红。它经子进程写 fact + lake ⇒ writes=True。
    dict(domain="qc", verb="加密事实层自愈", kind="py", entry="scripts/v2/质检/加密事实层自愈.py",
         stability="稳定", writes=True, machine=True, dry=True,
         doc="加密「事实层落后」自愈（C3 fact_stale → 重做 + 重载，带安全判据；挂 cryptonight 的 n2c）"
             "；2026-11-19 补 `--dry-run` 字面旗标（本就默认干跑；两者同给时 `--dry-run` **优先**，自检 ⑥⑦ 钉死）"),
    dict(domain="qc", verb="原始层开关一致性", kind="py", entry="scripts/v2/质检/原始层开关一致性.py", stability="稳定", writes=True, machine=True, dry=False, doc="原始层开关一致性（`ADATA_RAW_LAYER`）—— **只问谓词，不落盘**。"),
    dict(domain="qc", verb="原始层接入", kind="py", entry="scripts/v2/质检/原始层接入.py", stability="稳定", writes=True, machine=True, dry=False, doc="原始层**接入覆盖**判据：取源的落地脚本必须落原始层（AGENTS 3b「任何数据第一步只能落原始层」）。"),
    dict(domain="qc", verb="原始层质检", kind="py", entry="scripts/v2/质检/原始层质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="原始层质检 —— 「lake 有数据 ⇒ 原始层必须有源原样字节」的机械判据。"),
    dict(domain="qc", verb="原始层对拍", kind="py", entry="scripts/v2/质检/原始层对拍.py", stability="工作台", writes=False, machine=True, dry=False, doc="原始层↔事实层**逐值对拍**（A 股 1min，R0~R6）：价格全等 / 分钟集合全等 / 逐分钟成交量 ≤100 股 / 合计 Σvol ≤5e-4，`qt` 快照=当日时再判 Σamount 相对差 ≤3% —— 替代 `amount≈vol*close` 的恒等式自证（2026-11-17 接替 `每日质检_0210` ③-1 周一题）。"),
    dict(domain="qc", verb="发现回归", kind="py", entry="scripts/v2/质检/发现回归.py", stability="工作台", writes=False, machine=True, dry=False, doc="发现回归 —— 机械核验「历史审查发现」的现状：仍在 / 已改 / 符号消失 / 文件消失。"),
    dict(domain="qc", verb="台账体检", kind="py", entry="scripts/v2/质检/台账体检.py", stability="工作台", writes=False, machine=True, dry=False, doc="台账体检 —— 防「台账自己漂移」（只读）。"),
    dict(domain="qc", verb="因子对拍", kind="py", entry="scripts/v2/质检/因子对拍.py", stability="稳定", writes=False, machine=True, dry=False, doc="因子对拍.py —— 因子(alpha)子系统的**跨实现对拍**正本（门禁「因子域」，2026-10-08 新增）。"),
    dict(domain="qc", verb="因子扩库转录", kind="py", entry="scripts/v2/质检/因子扩库转录.py", stability="工作台", writes=False, machine=False, dry=False, doc="因子扩库：**半自动转录器** —— 把参考仓 zoo 的 `compute()` 实现翻成本仓 DSL 候选定义。"),
    dict(domain="qc", verb="因子扩库金标", kind="py", entry="scripts/v2/质检/因子扩库金标.py", stability="工作台", writes=False, machine=False, dry=False, doc="因子扩库：**参考金标生成器**（跨实现 + 跨进程）。"),
    dict(domain="qc", verb="因子算子金标生成", kind="py", entry="scripts/v2/质检/因子算子金标生成.py", stability="一次性", writes=False, machine=False, dry=False, doc="因子算子金标生成器 —— **设计 §10 第二层验收（算子边界 oracle）**；人读输出（无 `--json`），产物是 parquet（2026-11-30，DEF-20261110-11）"),
    dict(domain="qc", verb="因子组合层", kind="py", entry="scripts/v2/质检/因子组合层.py", stability="稳定", writes=False, machine=True, dry=False, doc="因子组合层质检（D，2026-10-10 新增）—— 门禁第 21 域。"),
    dict(domain="qc", verb="因子统计", kind="py", entry="scripts/v2/质检/因子统计.py", stability="稳定", writes=False, machine=True, dry=False, doc="因子统计（C1/C2）—— IC 半衰期/推荐调仓周期/衰减门控 + Fama-MacBeth 两阶段 + Newey-West。"),
    dict(domain="qc", verb="因子诊断", kind="py", entry="scripts/v2/质检/因子诊断.py", stability="稳定", writes=False, machine=True, dry=False, doc="因子诊断（C3 regime 分层 + C5 分组缩尾）—— 只做**条件诊断**，不做择时。"),
    dict(domain="qc", verb="备份体检", kind="py", entry="scripts/v2/质检/备份体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="备份域体检：备份**到底在不在工作**（不是\"配置得对不对\"）。"),
    dict(domain="qc", verb="契约兼容性", kind="py", entry="scripts/v2/质检/契约兼容性.py", stability="稳定", writes=False, machine=True, dry=False, doc="契约兼容性门禁（2026-10-04 新增，AGENTS.md 契约冻结约定的机器判据）"),
    dict(domain="qc", verb="必驻层体检", kind="py", entry="scripts/v2/质检/必驻层体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="必驻层（AGENTS.md）体检 —— 防止\"必驻层重新膨胀成第二个 docs\""),
    dict(domain="qc", verb="性能验收", kind="py", entry="scripts/v2/质检/性能验收.py", stability="工作台", writes=False, machine=True, dry=False, doc="T4 验收 + 性能矩阵:业务层(DuckLake) vs 事实层(D:\\A-data\\fact)"),
    dict(domain="qc", verb="技能体检", kind="py", entry="scripts/v2/质检/技能体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="技能体检 / 同步 —— 技能库（.agents/skills ↔ .dsh/skills）的固定体检口"),
    dict(domain="qc", verb="挂载硬编码收敛", kind="py", entry="scripts/v2/质检/挂载硬编码收敛.py", stability="稳定", writes=False, machine=True, dry=False, doc="挂载硬编码收敛 —— 门禁域「挂载硬编码收敛」/「挂载硬编码收敛（自检）」"),
    dict(domain="qc", verb="文档守卫", kind="py", entry="scripts/v2/质检/文档守卫.py", stability="工作台", writes=False, machine=True, dry=False, doc="文档守卫 —— 把 doc-sync 每轮「手工复制两个脚本」的两件事合并成一条命令（只读，除 --fix-bom）。"),
    dict(domain="qc", verb="新池脚手架", kind="py", entry="scripts/v2/质检/新池脚手架.py", stability="工作台", writes=False, machine=True, dry=False, doc="新池脚手架 —— 模板生成 + 逐步判据 + 收尾清单（**默认只出计划，不写库**）"),
    dict(domain="qc", verb="日志质检", kind="py", entry="scripts/v2/质检/日志质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="日志域质检（门禁「日志域质检」，2026-10-12 新增 · 第 30 域）"),
    dict(domain="qc", verb="日更自动化体检", kind="py", entry="scripts/v2/质检/日更自动化体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="日更自动化体检 —— 定时任务\"还在不在 + 还跑不跑得动\"的机械判据。"),
    dict(domain="qc", verb="暖机声明同步", kind="py", entry="scripts/v2/质检/暖机声明同步.py", stability="工作台", writes=False, machine=True, dry=False, doc="把 zoo 里的 `min_warmup_bars` 同步为引擎**推导值**（消除静态门告警噪音）。"),
    dict(domain="qc", verb="期货口径对拍", kind="py", entry="scripts/v2/质检/期货口径对拍.py", stability="工作台", writes=False, machine=True, dry=False, doc="期货口径 oracle + Rust 金标生成器（2026-10-13，期货域 阶段 2）。"),
    dict(domain="qc", verb="期货史实单日对拍", kind="py", entry="scripts/v2/质检/期货史实单日对拍.py", stability="一次性", writes=False, machine=False, dry=False, doc="期货域 D3 门槛：**史实单日对拍**（2026-10-13，一次性，看完即弃）。"),
    dict(domain="qc", verb="期货平今平昨对拍", kind="py", entry="scripts/v2/质检/期货平今平昨对拍.py", stability="一次性", writes=False, machine=False, dry=False, doc="**平今 / 平昨 三档手续费 真数据对拍**（2026-10-13，一次性）。"),
    dict(domain="qc", verb="期货强平对拍", kind="py", entry="scripts/v2/质检/期货强平对拍.py", stability="工作台", writes=False, machine=False, dry=False, doc="**强平 / 逐日保证金 双向核对**（2026-10-13 建立；同日接续轮改为**自足可复跑**）。"),
    dict(domain="qc", verb="期货换月对拍", kind="py", entry="scripts/v2/质检/期货换月对拍.py", stability="工作台", writes=False, machine=True, dry=False, doc="**期货换月 真数据对拍**（2026-10-13 接续轮，资产化）。"),
    dict(domain="qc", verb="期货质检", kind="py", entry="scripts/v2/质检/期货质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="期货域质检（ducklake_fut，Asia/Shanghai + 夜盘归下一交易日）—— 2026-10-13 首版"),
    dict(domain="qc", verb="TradFi质检", kind="py", entry="scripts/v2/质检/TradFi质检.py", stability="工作台", writes=False, machine=True, dry=False, doc="TradFi 域质检（ducklake_tradfi）：元数据双向差集 / 首根日线 / 周末 24/7 / session_marker 零成交语义 / crypto 不被污染（DEF-20261205-01 阶段 A）"),
    dict(domain="qc", verb="未定义名检查", kind="py", entry="scripts/v2/质检/未定义名检查.py", stability="稳定", writes=False, machine=True, dry=False, doc="未定义名静态检查 —— 抓\"改口径留旧名\"这类**只有运行时才炸**的 NameError。"),
    dict(domain="qc", verb="架构边界", kind="py", entry="scripts/v2/质检/架构边界.py", stability="稳定", writes=False, machine=True, dry=False, doc="架构边界 —— 门禁域「架构边界」/「架构边界（自检）」"),
    dict(domain="qc", verb="模块级引用顺序检查", kind="py", entry="scripts/v2/质检/模块级引用顺序检查.py", stability="稳定", writes=False, machine=True, dry=False, doc="模块级引用顺序检查（2026-10-18 新增；事故来源见下）。"),
    dict(domain="qc", verb="池库体检", kind="py", entry="scripts/v2/质检/池库体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="池库体检 —— 池资产台账 + pit 真伪 + 区间守恒审计（人机双接口）"),
    dict(domain="qc", verb="宽度对拍", kind="py", entry="scripts/v2/质检/宽度对拍.py", stability="稳定", writes=False, machine=True, dry=False, doc="显示宽度对拍（硬性约定 3）—— 24 条固定探针跑 Python 与 Rust 两份实现，要求逐字节相等且等于金标；判据自检 target"),
    dict(domain="qc", verb="分层体检", kind="py", entry="scripts/v2/质检/分层体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="分层体检（2026-11-18，DEF-20261111-02/40/37/78）—— 结构棘轮四合一：A 新增 py 必须登记（根不收新 py，A2 新增 py 带 groupby/np.* 计算特征即红）+ B 九表清单只许一处正本 + C 私有 envelope 新增即红 + D 中文宽度写法逐文件只减不增；基线 `质检/分层体检基线.json`，`--dump-baseline` 重铸，`--self-test` 18 例。"),
    dict(domain="qc", verb="注册表同构判据", kind="py", entry="scripts/v2/质检/注册表同构判据.py", stability="稳定", writes=False, machine=True, dry=False, doc="lake 注册表同构判据 —— 门禁域「注册表同构」/「注册表同构（自检）」"),
    dict(domain="qc", verb="生成T9金标", kind="py", entry="scripts/v2/质检/生成T9金标.py", stability="一次性", writes=False, machine=False, dry=True, doc="T9 金标（golden fixture）重生成器 —— E 盘 lake 版（2026-10-13 深度审查资产化）。"),
    dict(domain="qc", verb="知识库检索验收", kind="py", entry="scripts/v2/质检/知识库检索验收.py", stability="稳定", writes=False, machine=False, dry=False, doc="知识库检索验收（B5，2026-10-06）—— 30 题金题集上的机械判据。"),
    dict(domain="qc", verb="知识库质检", kind="py", entry="scripts/v2/质检/知识库质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="知识库域质检（E:\\投资知识库，2026-10-06 新增 —— 门禁第 16 域）"),
    dict(domain="qc", verb="研报质检", kind="py", entry="scripts/v2/质检/研报质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="研报域质检（ducklake_rep）—— R1~R8，已挂 门禁.py「研报域质检」。"),
    dict(domain="qc", verb="磁盘水位", kind="py", entry="scripts/v2/质检/磁盘水位.py", stability="稳定", writes=False, machine=True, dry=False, doc="磁盘水位：工作区/回测中间件/缓存/盘可用空间的**秒级**水位判据（DEF-20261026-18，门禁「磁盘水位」域）；WARN 只标注、FAIL 判红。"),
    dict(domain="qc", verb="待处理日全集", kind="py", entry="scripts/v2/质检/待处理日全集.py", stability="稳定", writes=False, machine=True, dry=False, doc="待处理日全集：非归档月全历史日文件 − biz.import_log，与 build-biz --auto 的 P 集合同源（DEF-20261026-35，门禁「待处理日全集」域）；--archived 才读 213 个归档包。"),
    dict(domain="qc", verb="策略死参数", kind="py", entry="scripts/v2/质检/策略死参数.py", stability="稳定", writes=False, machine=True, dry=False, doc="策略死参数：CONFIG.params 声明了但文件里没人读的键（DEF-20261027-09，门禁「策略死参数」域）；缺省 WARN，--strict 才 rc=1。"),
    dict(domain="qc", verb="缺口归因", kind="py", entry="scripts/v2/质检/缺口归因.py", stability="工作台", writes=False, machine=True, dry=False, doc="差额精确归因(动态):事实层 1min 行数 − 业务层 minute_1_adj 行数 的逐项对平"),
    dict(domain="qc", verb="缺陷单体检", kind="py", entry="scripts/v2/质检/缺陷单体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="缺陷单体检 —— `工作区\\缺陷单\\<YYYYMMDD>-NN\\` 缺陷单库的机械判据（门禁「缺陷单域」）。"),
    dict(domain="qc", verb="落地前门禁", kind="py", entry="scripts/v2/质检/落地前门禁.py", stability="稳定", writes=False, machine=True, dry=False, doc="落地前门禁 —— 批次**写入之前**的通用判据（移植 CHESHI staging/checker.py 的判据集，按本仓口径本地化）。"),
    dict(domain="qc", verb="落地回归", kind="py", entry="scripts/v2/质检/落地回归.py", stability="稳定", writes=False, machine=True, dry=False, doc="落地脚本离线回归（2026-10-03 全项目深度 review 修复批次新增）"),
    dict(domain="qc", verb="财务质检", kind="py", entry="scripts/v2/质检/财务质检.py", stability="稳定", writes=False, machine=True, dry=False, doc="⑫ 财务质检(ducklake_fin 全链路巡检)"),
    dict(domain="qc", verb="跨域写登记", kind="py", entry="scripts/v2/质检/跨域写登记.py", stability="稳定", writes=True, machine=True, dry=False, doc="跨域写登记 —— 门禁域「跨域写登记」/「跨域写登记（自检）」"),
    dict(domain="qc", verb="跨盘一致性", kind="py", entry="scripts/v2/质检/跨盘一致性.py", stability="工作台", writes=False, machine=True, dry=False, doc="跨盘一致性体检（2026-10-04 立，整仓迁 E 盘的三轮审计判据固化）"),
    dict(domain="qc", verb="通道巡检", kind="py", entry="scripts/v2/质检/通道巡检.py", stability="稳定", writes=False, machine=True, dry=False, doc="⑭ 分钟数据通道巡检(保底体系的眼睛)"),
    dict(domain="qc", verb="量级合理性", kind="py", entry="scripts/v2/质检/量级合理性.py", stability="稳定", writes=False, machine=True, dry=False, doc="量级合理性判据（数据层）"),
    dict(domain="qc", verb="门禁", kind="py", entry="scripts/v2/质检/门禁.py", stability="稳定", writes=False, machine=True, dry=True, doc="全项目统一门禁（2026-10-01 review #28 新增）—— **单例锁**：同一时刻只允许一个实例，被占时本轮不执行、返回 rc=4（非失败）；不写数据层（只写 _state/门禁.lock 与 logs/）。"),
    dict(domain="qc", verb="门禁可信度", kind="py", entry="scripts/v2/质检/门禁可信度.py", stability="稳定", writes=False, machine=True, dry=False, doc="门禁可信度（元判据）—— 回答「**门禁自己可不可信**」，而不是「数据对不对」。"),
    dict(domain="qc", verb="看板指标库", kind="py", entry="scripts/v2/质检/看板指标库.py", stability="稳定", writes=False, machine=True, dry=False, doc="看板指标库 —— 门禁「看板指标库」域载体：仪表台 K 线看板的加密指标库（v1.2.0）必须「源码 = 构建 = 可算」（2026-11-14，第 83 域）。"),
    dict(domain="qc", verb="影响面", kind="py", entry="scripts/v2/质检/影响面.py", stability="实验", writes=False, machine=True, dry=False, doc="影响面：改动路径 → 该跑哪些门禁域（门禁 `--affect` 的推导器，B1 2026-10-30）；共享层/载体/inputs 三条规则，**未登记路径 fail-closed rc=4**（不猜、不静默退化）。"),
    dict(domain="qc", verb="门禁域清单生成", kind="py", entry="scripts/v2/质检/门禁域清单生成.py", stability="工作台", writes=False, machine=False, dry=False, doc="生成 `.agents/docs/门禁域清单与演进.md` 的「当前域清单」（机械生成，**别手改那张表**）"),
    dict(domain="qc", verb="预设体检", kind="py", entry="scripts/v2/质检/预设体检.py", stability="稳定", writes=False, machine=True, dry=False, doc="预设体检 —— DSH 双模式预设（dev 开发模式 / prod 生产模式）的机械判据。"),
    dict(domain="qc", verb="交付口径体检", kind="py", entry="scripts/v2/质检/交付口径体检.py", stability="工作台", writes=False, machine=True, dry=False, doc="交付口径体检（2026-11-06）—— A3：交付读数必含「总收益（金额+%）」+「月度热力图」（D1~D4）；A2：频率迁移对照表必须按 K 线根数不变（F1~F3）；B1/B2（2026-11-08）：交付里内部术语必须给人话定义、策略/回测类交付必须给图或一句解读；`--self-test` 自证能红。"),
    dict(domain="qc", verb="会话异常体检", kind="py", entry="scripts/v2/质检/会话异常体检.py", stability="工作台", writes=False, machine=True, dry=False, doc="会话异常体检（2026-11-08，门禁「会话异常」域）—— 零回应会话（用户轮≥1 且 助手轮=0）/ 归档坏 / 对话↔轨迹不同步；轨迹 0 字节但助手有回复**不判红**（反误伤：实测 19 段健康会话）；`--days N` 窗口、`--all` 全量、`--deep` 解码原始事件流；`--ledger [N]` 只读零回应失败台账；`--self-test` 16 例自证能红。"),
    dict(domain="qc", verb="夜间轮心跳", kind="py", entry="scripts/v2/质检/夜间轮心跳.py", stability="工作台", writes=True, machine=True, dry=False, doc="夜间轮心跳台账（DEF-20261113-01）—— start/finish/check 三个子命令；开工写 started（run_id + 产物清单）、收尾写 finished，`check` 报「上轮中断 + 缺失产物名」并 rc=1；判定**只认台账 + 产物**（禁止用 CPU/WS/输出判轮次死活）；台账 `_state\\夜间轮\\心跳.jsonl`；`--self-test` 6 例。"),
    dict(domain="qc", verb="定时卡执行台账", kind="py", entry="scripts/v2/质检/定时卡执行台账.py", stability="工作台", writes=True, machine=True, dry=False, doc="定时卡**投递级**执行台账（DEF-20261120-07）—— 只读 `~/.dsh/storages/schedule.json` 的 lastDelivery/deliveryHistory，判「投递后 grace 分钟内零助手回合」⇒ rc=1 + 落 `_state\\定时卡\\执行台账.jsonl`；与「会话异常」Z1 互补（Z1 会话级/本工具投递级）；**不做自动重投**（归 DSH 运行时）；`--self-test` 5 例。"),
    dict(domain="qc", verb="runs归档计划", kind="py", entry="scripts/v2/质检/runs归档计划.py", stability="工作台", writes=True, machine=True, dry=False, doc="回测 runs 归档计划（DEF-20261103-01 ③ 防复发）—— 每晚只跑 `runs prune --plan`（**一个字节都不动**），把候选数/可回收 MB/跳过理由/总目录数落 `_state\\回测runs\\归档计划.jsonl`；计划步 rc≠0 / 输出空或非 JSON / 缺键 ⇒ **rc=1**（fail-closed，不许静默当 0 候选）；**不含 --apply**（自动搬要老板另批）；`--from-file` 回放、`--self-test` 8 例自证能红。"),
    dict(domain="qc", verb="数据水位", kind="py", entry="scripts/v2/质检/数据水位.py", stability="稳定", writes=False, machine=True, dry=False, doc="九域数据水位直判（实测 vs 应有：交易日 / UTC 日 / 报告期 / 池覆盖）—— 门禁「数据水位（九域）」域；只查库、不读代理指标；`--stub 域=日期` 只能把水位改旧、改新 rc=2（不许刷绿）；`--self-test` 16 例。"),
    dict(domain="qc", verb="产能账", kind="py", entry="scripts/v2/质检/产能账.py", stability="稳定", writes=False, machine=True, dry=False, doc="每域产能账（需求 p50/p90/max vs 预算 = min(Σ步超时, tasks.json timeoutSec)，比值按 p90、被杀轮计入超预算）—— 日更前置一行摘要 + `capacity.degraded` 台账；对拍 `机械_*.json` 实测 ≤20%；`--self-test` 11 例。"),
    dict(domain="app", verb="交付图表", kind="py", entry="scripts/v2/交付图表.py", stability="工作台", writes=False, machine=True, dry=False, doc="交付图表（2026-11-06）—— 老板「总收益多少 + 月度收益热力图」的固定出口：读 run 九件套出三联热力图 PNG + 打印总收益（金额+%），`--append-md` 把交付块幂等写进交付读数 md。"),
    # 🔴 2026-11-23（10:00 晨检轮修 F11）：**策略库布局** = 门禁第 86 域（2026-11-22 新增）的判据载体，
    #    11-22 建域时漏登记本表 ⇒ 门禁「CLI 注册表」F11 与「CLI 契约」同时红（`adata help` 看不到它）。
    #    `stability="稳定"` 的依据 = 注册表口径「被 `门禁.py` 引用」；纯静态（扫目录 + 读 spec + 校验 sha，
    #    不连 lake、不跑回测）⇒ `writes=False`；有 `--json`（envelope schema=1）、无 `--dry-run`。
    dict(domain="qc", verb="策略库布局", kind="py", entry="scripts/v2/质检/策略库布局.py", stability="稳定", writes=False, machine=True, dry=False, doc="策略库布局域 · 正式/迭代分离 + 正式版声明（判据 L1~L5，门禁第 86 域）：家族根 = 正式注册版（须有同名 .spec.json，且 registration.code_sha256 绑定当前 .py）/ `versions\\` = 迭代版 / `_retired\\` 不扫；扁平 `examples\\<域>\\*.py` = 遗留（crypto 红 / ashare·fut WARN）；`--self-test` 变异实证 L2/L3/L4/L5 能红。"),
    # 🔴 2026-12-26（02:40 轮修 F11）：两个 12-20 新建的质检入口漏登记 ⇒ 门禁「CLI 注册表」F11 与「CLI 契约」F11 双红（`adata help` 看不到它们）。
    #    调度引擎存活 = 门禁「调度引擎存活」域（第 88 域，2026-12-20 DEF-20261220-01）的判据载体，被门禁.py 引用 ⇒ stability=稳定；
    #    重活前置检查 = 02:40/03:00 卡起手第一条命令（2026-12-15 加），人工按需 ⇒ 工作台。
    dict(domain="qc", verb="调度引擎存活", kind="py", entry="scripts/v2/质检/调度引擎存活.py", stability="稳定", writes=False, machine=True, dry=False, doc="调度引擎存活 —— data-daily 调度引擎「还活着吗」的独立判据（DEF-20261220-01，门禁「调度引擎存活」域）：读 runs.jsonl 最新一条 + 引擎 pid，超过 --max-age-hours 或 pid 不在 ⇒ rc=1；`--json` envelope；`--self-test`。"),
    dict(domain="qc", verb="重活前置检查", kind="py", entry="scripts/v2/质检/重活前置检查.py", stability="工作台", writes=False, machine=True, dry=False, doc="重活前置检查 —— 任何重 IO / 长任务起手前的第一条命令：查门禁锁 / md_tools 进程 / 日更写锁 / 内存四项；全清 rc=0，有阻塞 rc=1；`--json` envelope；`--self-test`。"),
]

# ─────────────────────────────────────────────────────────── Rust 侧（md_tools 子命令，12 个）
# 与 `scripts/md_tools/src/main.rs::SUBCOMMANDS` 一一对应（F8 判一致，F11 判登记面）。
_MD: list[dict] = [
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools", stability="稳定",
         writes=True, machine=True, dry=False, doc="事实层 1min → 业务层（复权入库）"),
    dict(domain="md", verb="build-ind", kind="rust", entry="md_tools", stability="稳定",
         writes=True, machine=True, dry=True, doc="业务层 → 指标库"),
    dict(domain="md", verb="query-ind", kind="rust", entry="md_tools", stability="工作台",
         writes=False, machine=True, dry=False, doc="指标导出（parquet/duckdb/csv）"),
    dict(domain="md", verb="archive-month", kind="rust", entry="md_tools", stability="稳定",
         writes=True, machine=True, dry=False, doc="月归档"),
    dict(domain="md", verb="mirror", kind="rust", entry="md_tools", stability="一次性",
         writes=False, machine=True, dry=False, doc="（已退役）只读镜像"),
    dict(domain="md", verb="status", kind="rust", entry="md_tools", stability="稳定",
         writes=False, machine=True, dry=False, doc="全链路数据新鲜度"),
    dict(domain="md", verb="crypto", kind="rust", entry="md_tools", stability="稳定",
         writes=False, machine=True, dry=False, doc="加密域只读面板"),
    dict(domain="md", verb="rep", kind="rust", entry="md_tools", stability="稳定",
         writes=False, machine=True, dry=False, doc="研报域只读面板"),
    dict(domain="md", verb="kb", kind="rust", entry="md_tools", stability="稳定",
         writes=True, machine=True, dry=False, doc="投资知识库 + 投研台"),
    dict(domain="md", verb="lake-maintain", kind="rust", entry="md_tools", stability="稳定",
         writes=True, machine=True, dry=False, doc="DuckLake 生命周期维护"),
    dict(domain="md", verb="alpha", kind="rust", entry="md_tools", stability="稳定",
         writes=True, machine=True, dry=False, doc="因子系统"),
    dict(domain="md", verb="backup", kind="rust", entry="md_tools", stability="稳定",
         writes=True, machine=True, dry=False, doc="快照 / 恢复 / 锚点"),
]

# ─────────────────────────────────────────────────────────── 基础设施（手维护）
# `adata` 自己也是命令面的一部分（`adata which data adata` 应能打印出真实命令）。
_INFRA: list[dict] = [
    dict(domain="data", verb="adata", kind="py", entry="scripts/v2/adata.py", stability="稳定",
         writes=False, machine=True, dry=False,
         doc="统一命令入口（薄壳：查表 → 拼真实命令 → 透传参数与退出码）"),
]

# ─────────────────────────────────────────────────────────── apps 侧（2026-10-21 批 D）
# 三个应用级入口都是**包**（`apps/<名>/` 带 `__init__.py` + `__main__.py`），统一用
# `python -m apps.<名> …` 调（`target_argv` 的 `kind="py-m"` 分支），cwd 固定仓根。
#
# ⚠️ `writes` 的口径**严格照字段定义**（"会写 lake / 原始层"）：
#   · `live` 写的是 `apps\live\data\live.duckdb`（实盘台账，不是 lake，也不参与日更）；
#   · `strategy` 写 `工作区\回测\…` 产物；`sim_train` 写 `apps\sim_train\data\…` 会话。
# 三者都**不**写数据层 ⇒ `writes=False`。它们真正会写数据层的能力在 md_tools 侧
# （`strategy pool refresh` 等），那一侧已有自己的 `writes` 登记与判据。
_APPS: list[dict] = [
    dict(domain="app", verb="live", kind="py-m", entry="apps.live", stability="稳定",
         writes=False, machine=True, dry=False,
         doc="实盘信号台（候选/持仓/操作单/T+1 复盘）—— `python -m live`；写 apps\\live\\data\\live.duckdb，不下单"),
    dict(domain="app", verb="远端实盘", kind="py", entry="scripts/v2/远端实盘.py", stability="实验",
         writes=False, machine=True, dry=False,
         doc="远端实盘控制面（SSH 封装：status/exec/run/logs/deploy/rollback/audit）—— "
             "本机操控服务器上的实盘容器。不绕过任何守门（动作全走容器内既有 CLI）；"
             "未配置 _state\\远端实盘.json 时 rc=2 fail-closed"),
    dict(domain="app", verb="远端部署", kind="py", entry="scripts/v2/远端部署.py", stability="实验",
         writes=False, machine=True, dry=False,
         doc="实盘服务器**首次部署/灾难恢复/凭据核验**（与 `远端实盘` 分工：这个铺路、那个日常）—— "
             "bootstrap 装公钥+加 docker 组+建目录树 / ssh 执行 / put 传文件 / load 镜像 / "
             "key-check 核验币安 key 环境（只读绝不下单）/ proxy-install 用本机 Clash 节点装 mihomo。"
             "支持 key 与 password 两种认证（`远端实盘` 走 BatchMode 不支持密码）"),
    dict(domain="app", verb="实盘数据面", kind="py", entry="scripts/v2/实盘数据面.py", stability="实验",
         writes=True, machine=True, dry=False,
         doc="实盘最小数据集（迷你 lake）：inspect/init/sync/verify —— "
             "在服务器侧建 biz/ind/pools/idx/fin 五个同构小库（510MB），"
             "替代数百 GB 生产库供 A 股伪实盘容器使用；判据 = docker/verify_minilake.py（J3）"),
    dict(domain="app", verb="strategy", kind="py-m", entry="apps.strategy", stability="稳定",
         writes=False, machine=True, dry=False,
         # ⚠️ DEF-20261022-05（2026-10-22）：`--mode rolling` **只是目录标签** —— 这句必须留在
         # doc 里，因为 `CLI清单.md` 由本表生成（`CLI体检.py --write-doc`）⇒ 手改清单会被覆盖、
         # 且 `--check-doc` 会发现漂移。判据 = apps\strategy\tests\test_backtest_cli.py 的 `[mode]` 段。
         doc="策略层 Python 运行器（loader/ctx/runner + 研发循环 loop + 回测产物）；"
             "`backtest --end latest` = 库里最后一根 bar 的日期（不猜今天）、`--json-out F` = 纯 JSON 信封落文件；"
             "★ `verdict --run R` = 一次算完回测交付读数（窗口绩效 / 三基准 / 超额 / beta 中性化 alpha / 三条合格线判定）；"
             "⚠️ `backtest --mode rolling` **只是目录标签**（不做滚动回测，要 IS/OOS 用 sweep）"),
    dict(domain="app", verb="sim_train", kind="py-m", entry="apps.sim_train", stability="稳定",
         writes=False, machine=True, dry=False,
         doc="交易模拟训练（/mtw Web 控制台、replay、报告）"),
    # 2026-11-11 · DEF-20261110-82：`strategy paper`（账户回传闭环 / 模拟盘逐日推进）**零生产消费者**
    # —— 实盘/日更/脚本链全仓 0 处调用（读数见该单 §6）。ENG 口径 = 保留为**手工专用**研究对照，
    # 但绝不能挂在 app 的「稳定」档下冒充在役能力 ⇒ 用 `verb_scope` 单独登记一档「一次性」，
    # 由 `CLI体检.py::apps_subcommands` 把它从 app 主行摘出、单列进 `CLI清单.md` §2b（判据 = `--check-doc`）。
    dict(domain="app", verb="paper", kind="py-m", entry="apps.strategy", stability="一次性",
         writes=False, machine=True, dry=False, verb_scope="paper",
         doc="strategy paper —— **手工专用：研究对照，无生产消费者**（DEF-20261110-82，2026-11-11）；"
             "账户回传/模拟盘逐日推进（`python -m strategy paper`），日常链路与实盘都不调它，勿当在役能力"),
]

COMMANDS: list[dict] = _PY + _MD + _INFRA + _APPS
BY_KEY: dict[tuple[str, str], dict] = {(c["domain"], c["verb"]): c for c in COMMANDS}

#: 域顺序（`adata help` 展示顺序；新域加在这里）
DOMAIN_ORDER: tuple[str, ...] = ("data", "land", "qc", "meta", "contract", "md", "app")
DOMAINS: tuple[str, ...] = tuple(d for d in DOMAIN_ORDER if any(c["domain"] == d for c in COMMANDS))

#: 稳定性分档 —— **每档都必须在这里列出来**（`adata help` 的分档汇总 / 排序键 / `by_stability()`）。
# 🔴 2026-10-26（DEF-20261026-22，实测事故）：本元组少一档「实验」⇒ `adata help` 直接崩
#   （`adata.py:113` `REG.STABILITIES.index("实验")` → `ValueError: tuple.index(x): x not in tuple`，
#   rc=1 崩了 3 天），而 `adata help qc` 走过滤分支时**静默少 3 条**（头行写「共 162 条
#   （99/54/6）」= 159，差 3）。当时**没有任何判据跑 `adata help`**（CLI体检只探各脚本自己的
#   `--help`、契约兼容性只探 md_tools）⇒ 自指式假绿。
#   修法两层：① 本元组补齐四档（**如实展示**「实验」比静默隐藏安全）；
#            ② 下面 `_validate_stabilities()` 在**导入期 fail-closed** —— 任何条目的
#               stability 不在本元组里，本模块 import 即抛错（而不是等某个分支那行才崩）。
#   判据 = 门禁「CLI 统一入口」域（`adata help` / `--json` / `help <域>` 必须 rc=0 且条数自洽）。
STABILITIES: tuple[str, ...] = ("稳定", "工作台", "实验", "一次性")


def _validate_stabilities(commands: list[dict], valid: tuple[str, ...]) -> None:
    """导入期校验：`stability ∈ STABILITIES`，与 `verb/domain` 唯一性一并 fail-closed。

    为什么在 import 期而不是在 `stats()`/`help` 里：注册表是**声明**，声明坏了要在它被
    **第一次读**的时候炸，而不是等某条代码路径（`help` 的无域分支）撞上它。2026-10-26 的事故
    正是"只有无域分支用 index()，所以全量 help 崩、`help qc` 静默少 3 条"。
    """
    bad = [f'{c.get("domain")}/{c.get("verb")} stability={c.get("stability")!r}'
           for c in commands if c.get("stability") not in valid]
    if bad:
        raise RuntimeError(
            f"CLI注册表：{len(bad)} 条命令的 stability 不在 STABILITIES{valid} 里 ⇒ "
            f"`adata help` 会崩或静默丢命令。违规：{'; '.join(bad[:8])}"
            + ("…" if len(bad) > 8 else ""))
    seen: dict[tuple, str] = {}
    dup = []
    for c in commands:
        k = (c.get("domain"), c.get("verb"))
        if k in seen:
            dup.append(f"{k[0]}/{k[1]}")
        seen[k] = c.get("entry") or ""
    if dup:
        raise RuntimeError(f"CLI注册表：{len(dup)} 条 (域,动词) 重复（BY_KEY 会互相覆盖）⇒ {', '.join(dup[:8])}")


_validate_stabilities(COMMANDS, STABILITIES)


def lookup(domain: str, verb: str) -> dict | None:
    """按 (域, 动词) 取命令；不存在返回 None。"""
    return BY_KEY.get((domain, verb))


def by_domain(domain: str, include_oneoff: bool = False) -> list[dict]:
    """某域的命令（默认隐藏一次性）。"""
    out = [c for c in COMMANDS if c["domain"] == domain]
    if not include_oneoff:
        out = [c for c in out if c["stability"] != "一次性"]
    return sorted(out, key=lambda c: (STABILITIES.index(c["stability"]), c["verb"]))


def by_stability(kind: str) -> list[dict]:
    return [c for c in COMMANDS if c["stability"] == kind]


def similar(text: str, n: int = 3) -> list[str]:
    """给打错的命令找近似项（`adata data 日更机械2` → 建议）。"""
    keys = [f'{c["domain"]} {c["verb"]}' for c in COMMANDS]
    return difflib.get_close_matches(text, keys, n=n, cutoff=0.55)


def resolve(argv: list[str]) -> tuple[dict | None, str, list[str], str]:
    """把 `[domain, verb, *rest]` 解析成 (命令, domain, rest, 错误信息)。

    · 只给一个词且**全域唯一** ⇒ 允许省略域（`adata 复盘` == `adata data 复盘`）；
    · 一个词但多域重名 ⇒ 报"需要域"（歧义不猜）。
    """
    if not argv:
        return None, "", [], "缺少域与动词（`adata help` 看全部）"
    first = argv[0]
    if first in DOMAINS:
        if len(argv) < 2:
            return None, first, [], f"域 {first} 缺少动词（`adata help {first}`）"
        cmd = lookup(first, argv[1])
        if cmd is None:
            sug = similar(f"{first} {argv[1]}")
            tip = f"；相近：{', '.join(sug)}" if sug else ""
            return None, first, argv[2:], f"域 {first} 下没有动词 {argv[1]}{tip}"
        return cmd, first, argv[2:], ""
    # 省略域：全域唯一才行
    hits = [c for c in COMMANDS if c["verb"] == first]
    if len(hits) == 1:
        return hits[0], hits[0]["domain"], argv[1:], ""
    if len(hits) > 1:
        doms = ", ".join(c["domain"] for c in hits)
        return None, "", argv[1:], f"动词 {first} 在多个域里（{doms}）⇒ 请写 `adata <域> {first}`"
    sug = similar(first)
    tip = f"；相近：{', '.join(sug)}" if sug else ""
    return None, "", argv[1:], f"未知命令 {first}{tip}（`adata help` 看全部）"


def target_argv(cmd: dict, rest: list[str]) -> list[str]:
    """把注册表条目翻译成**真正要跑的命令行**（adata 只做这一步，参数原样透传）。"""
    kind = cmd["kind"]
    if kind == "py":
        import sys
        return [sys.executable, str(ROOT / cmd["entry"]), *rest]
    if kind == "rust":
        exe = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
        return [str(exe), cmd["verb"], *rest]
    if kind == "py-m":
        import sys
        return [sys.executable, "-m", cmd["entry"], *rest]
    raise ValueError(f"未知 kind: {kind}")


def stats() -> dict:
    return dict(
        n=len(COMMANDS),
        by_domain={d: sum(1 for c in COMMANDS if c["domain"] == d) for d in DOMAINS},
        by_stability={s: sum(1 for c in COMMANDS if c["stability"] == s) for s in STABILITIES},
        writes=sum(1 for c in COMMANDS if c["writes"]),
        machine=sum(1 for c in COMMANDS if c["machine"]),
        dry=sum(1 for c in COMMANDS if c["dry"]),
    )


def consistency() -> list[str]:
    """自洽判据（DEF-20261026-22）：`n` == 分档求和 == 域求和 == `len(COMMANDS)`。

    为什么需要：这三个数分别出现在「头行条数」「`--json` 的 n」「分档汇总」里，
    **任何一处对不上就说明有命令没被列出**（并且判据必须能自己说出差在哪）。
    返回问题清单（空 = 自洽）；`adata help` 会把它当 rc=1 的依据。
    """
    out: list[str] = []
    st = stats()
    n_st = sum(st["by_stability"].values())
    n_dom = sum(st["by_domain"].values())
    n_all = len(COMMANDS)
    if not (st["n"] == n_st == n_dom == n_all):
        out.append(f"条数不自洽：n={st['n']} 分档求和={n_st} 域求和={n_dom} len(COMMANDS)={n_all}")
    miss = [s for s, v in st["by_stability"].items() if v == 0]
    if miss:
        out.append(f"分档为空（可能是漏登记的 stability 档）：{miss}")
    uniq = len({(c["domain"], c["verb"]) for c in COMMANDS})
    if uniq != n_all:
        out.append(f"(域,动词) 有重复：唯一键 {uniq} < 条目 {n_all}")
    return out
