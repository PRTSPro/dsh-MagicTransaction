#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""跨域写登记 —— 门禁域「跨域写登记」

（2026-10-18 由架构审查草案 `工作区\架构审查_20261018\队友产出\_crit_draft.py` 的 **D1/D2/D3** 正式化。
 草案自证 4/4；正式化时**判据核心逐字保留**，只补：① 存量登记表（D2）与棘轮基线（D3）——
 草案本身就把它俩设计成**数据**（`CROSS_LAKE_REGISTRY` / `DUP_LIMIT`）；② `--json` envelope；
 ③ `--self-test`（12 例）；④ 一处**变严**：「解析不了 ≠ 干净」（见下）。
 2026-11-01 按 **DEF-20261028-11** 做第二次改造：**D3 的识别口径从「函数名白名单」换成「行为」**
 —— 见「D3 口径（2026-11-01 换）」段；自证 12 例 → **19 例**。）

它回答三个问题（三条判据各自能红）
==================================
  D1 **域间 import**：域脚本不得 import 另一个域的域模块 —— 跨域复用只能经**共享层**。
  D2 **跨 lake 写**：`lake_attach(..., ro=False)` 写到**别的域**的 lake 必须**登记**
     （登记表 `CROSS_LAKE_REGISTRY`，每条写理由 + 复核日期）—— 新增未登记的跨域写**判红**。
     ⚠️ 键的写法 = `"<扫描根相对路径>|<目标 lake>"`（缺省扫描根 `scripts\v2` ⇒ 形如
     `"落地/公告PDF归档.py|fin"`）；路径一律 posix（`/`）、**不含扫描根前缀**。
  D3 **私有副本棘轮**：同一职责的**独立实现份数**不许增长 —— 基线 = 实测存量（**只减不增**）；
     新增文件或同文件多抄一份 ⇒ 判红。

D3 口径（2026-11-01 换：**按行为认，不按函数名认**）
==================================================
旧口径（2026-10-18~2026-10-31）把「私有副本」定义成**函数名叫不叫** `emit_json|emit_envelope|emit_verdict`。
后果（DEF-20261028-11 实证）：**换个名字就静默绕过** —— 同一批交付的 `落地/加密重建.py::emit`
既不被点名、也不进基线；而盘点出来的"9 份"只是**探测器视野**，不是实现面。
（史实：`grep -rn "^def emit"` 的下界 17 份 / 行为口径实测 **113 文件 / 147 处**。）

现口径 = **行为识别（AST）**：一个「作用域」算「JSON envelope 私有实现」当且仅当

    ① 该作用域（函数的**自身**作用域，或**模块级**；不含嵌套函数/lambda/类体）里有 dict 字面量，
       且键集含 `"schema"` **与** `"ok"`；
    ② 该 dict（或由它赋值的变量）**真的出了手** —— 二者之一：
       · 进输出调用：`print` / `.write` / `.write_text` / `.writelines` / `.dump` / `.dumps`
         的实参或关键字实参；
       · 被 `return`（先构造、交给调用方去打印 —— 如 `质检/量级合理性.py::run()`）。

⇒ `def emit(ok, cmd): print(json.dumps({"schema":1,"ok":ok,"command":cmd}))` **命中**（名字无关）；
⇒ `def emit_json(d): return d` **不命中**（有名字、没输出、也没 return 信封 —— 防"按名字误报"，自证 ⑭）；
⇒ **模块级**（`if "--json" in sys.argv: print(…)` / 模块级 `except` 兜底）同样**命中**，函数名记作
   `<module>`。实证 7 处（`元数据/元数据清洗.py`、`元数据/同步元数据表.py`、`质检/性能验收.py`、
   `质检/财务质检.py` 各有独立的模块级 `--json` 分支；`落地/知识库入库.py`、`落地/知识库源存档.py`、
   `质检/A股制度与流动性实测.py` 还有一份模块级 `except` 兜底信封）——
   **这些在"只认函数"的初版原型里全是隐形的**（2026-11-01 二次加固时补上，自证 ⑱）。

三张表分开（**语义相反，别混**）：

    D3_CANONICAL   **正本**：`_cli.py`（共享层 `emit_envelope` / `emit_subcommands_json`）。
                   D3 的收敛目标就是它 ⇒ 不入存量、不入基线。
    D3_PROBES      **探针**：必须被**看见**。把识别口径改回「按函数名认」⇒ 探针从清单里消失
                   ⇒ 主检查**当场判红**（比"靠人记得跑 --self-test"强：门禁每次跑都在验）。
    D3_ENVELOPE_EXEMPT  **边界豁免**（行为识别的误报逃生门）：必须写 `why` + `复核`；
                   仍会**被看见**（每次报告列出），只是不计入棘轮。当前为空 —— 收敛，不是豁免。

**覆盖边界（已知，不静默）**：
  · 只认 **dict 字面量**形态；把键名拼成变量（`{"sch"+"ema": 1}`）或 envelope 完全由
    `_cli.emit_envelope()` 生成 ⇒ 不命中（后者本就该不命中，前者是残余盲区）；
  · 输出调用白名单（上列 6 个名字）之外（如 `logger.info(json.dumps(env))`）⇒ 不命中；
  · `raw_scope 骨架` 这个职责**仍是按函数名认**（`_raw_flush|_raw_scope|raw_scope`）：行为识别它
    要判"函数是否真写 gzip 原始层文件"，误报风险高，本轮不动（同族缺陷的**剩余面**，不在本单验收内）。

注册表交叉核对（D3 的一部分，2026-11-01 加，做成**棘轮**）
========================================================
`CLI注册表.py` 的 `machine` 字段 = "这个命令**必须**提供机器接口（`--json` + envelope schema=1）"：

  · `machine=True` 且自造 envelope ⇒ **存量私有副本**（逐条点名；不是口径冲突，是收敛对象）；
  · `machine=False` 却自带 envelope ⇒ **口径冲突**：存量 2 条登记进 `D3_REG_MACHINE_FALSE`（带理由 + 复核日）；
    **新增**（不在棘轮里）⇒ 判红 —— 二选一：改注册表标 `machine=True`，或改用 `_cli.emit_envelope`；
  · 未登记注册表且非共享层 ⇒ WARN（那一面归门禁「CLI 注册表」F11，本域只提示，不双重判红）。

为什么值得一条门禁域
====================
本仓的口径是「跨域复用经共享层、写别的库要说明理由、同一职责只有一份实现」，
但**没有判据之前全靠人的记性**：`scripts\v2` 下 130 个模块互相 import、9 个 lake 谁都能写、
`_raw_scope` 骨架在 4 个文件里各抄了一遍 ——任何数据类判据都不会红。
同族的先例：`未定义名检查`（名字没定义）、`契约兼容性`（冻结接口变形）、
`架构边界`（依赖方向）、`共享层边界`（共享层出边允许集）—— 本域补的是**域与域之间**的那一层。

判定口径（与同批判据一致：「宁可吵不许漏」）
==========================================
  · D1 / D2：**未登记即红**；登记表条目**已消失** ⇒ WARN 提示摘除（**不判红**，收敛是好事）。
  · D3：**份数或文件集增长即红**（含"新增一处 + 消失一处"的净 0 情形 —— 新增的文件不在基线里就红）；
    **存量减少 ⇒ WARN 提示收紧基线**（跑 `--dump-baseline` 机械重铸），存量本身**只报数不判红**。
  · D3 探针**未被看见 ⇒ FAIL**（判据自身失效）；豁免条目缺 `why` ⇒ FAIL；豁免条目已扫不到 ⇒ WARN。
  · 🔴 **一处比草案严**：草案对语法解析失败**静默 `continue`**（"解析不了就当它不存在"）。
    本版按同批判据的口径改判 **FAIL**（`解析不了 ≠ 干净`；`硬编码挂载收敛`/`共享层边界` 也都这么判）
    —— 这是**变严**，不是放宽；自证第 ⑩ 例专门盯这条。
  · 覆盖边界（**已知，不静默**）：扫描面 = `scripts\v2\`（D1/D2/D3 都是）。`apps\` 侧的
    lake 直连与私有副本不在本域面上（apps 侧的"路径写死"由门禁「挂载硬编码收敛」域覆盖）。

判据联动（门禁，2026-10-18 接入）
================================
- **主检查**：`门禁.py::GATES` 的「跨域写登记」行（`--check --json`，短输出，rc 0/1）。
  ⏱ 实测（2026-11-01，178 个 .py）：`--check` **~6.7s**。⚠️ 别拿"加料"当借口超支：
  D3 换行为口径后改了 `scan()` **一次扫描只解析一遍**（`_iter_trees`）——
  **改前口径等价（3 遍独立解析、还不含 envelope 识别）实测 ~8.6s**，现在是**更快**而不是更慢。
- **自检**：`判据自检.py::TARGETS` 跑本脚本的 `--self-test`（**19 例**，临时目录里真跑）；实测约 0.2s。
  ⚠️ 为什么必须两处都有：`门禁可信度.py` 的 **G2 空转档**判据 —— 同一脚本在 GATES 里**只**以
  `--self-test` 出现 ⇒ 报「它守的是『自己不会坏』，不是『数据对不对』」；反之，只跑真判据而
  自检从不执行，就是本仓栽过四次的「判据事实上从不执行」。
- 存量口径（**必须看得见**，不许当"已合格"）：D2 存量 4 条、D3 存量（raw_scope 7 份 + envelope 112 份）
  都**大于目标值**（D3 目标 = 1 份/职责）。它们是**棘轮登记的存量**，不是"合格线"：① 本域输出每次都会报出
  存量与目标的差距；② 一旦收敛（份数减少）就出 WARN 要求下调基线；③ 任何增长当场判红。
  ⚠️ 若要改成"目标值立刻判红"，是一行改动（`DUP_TARGET` 与基线的取舍）——那属于**定义什么算合格**，
  由老板拍板，不在本域接线范围内。

用法
====
    python scripts\v2\质检\跨域写登记.py                # 人读报告（rc 0/1/2）
    python scripts\v2\质检\跨域写登记.py --check        # 短输出（门禁用）
    python scripts\v2\质检\跨域写登记.py --json         # envelope schema=1（ASCII 转义）
    python scripts\v2\质检\跨域写登记.py --self-test    # 判据自证（20 例，临时目录里真跑）
    python scripts\v2\质检\跨域写登记.py --dump-baseline  # 打印 D3 棘轮基线文本 + 与文件内基线的差异
    python scripts\v2\质检\跨域写登记.py --root DIR     # 换扫描根（自证/沙箱用；非仓根时探针断言不适用）

退出码（照 `.agents\docs\CLI接口规范.md`）
    0 = PASS/WARN   1 = FAIL（有真违规）   2 = 用法错   3 = 内部错误（未预期崩溃兜底）

只读性：只读源码文件 + 只写系统临时目录（`--self-test`）；不连库、不写仓内任何文件。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

SCHEMA = 1
COMMAND = "跨域写登记"
ROOT = Path(r"E:\A-data")
BASE = ROOT / "scripts" / "v2"
REGISTRY_FILE = BASE / "CLI注册表.py"

# ──────────────────────────────────────────────────────────── 域归属（逐字照 _crit_draft.py 草案）
#: 共享层白名单（域脚本允许 import 的项目内模块）
SHARED = {
    "lakedb", "路径", "日志", "原始层", "原始层规则", "_cli", "_原始层助手", "交易日历",
    "内存守卫", "回看", "元数据",
}
#: 域归属：模块名 → 域
DOMAIN_OF_MODULE = {
    "_cryptosrc": "crypto", "加密日更": "crypto", "加密归档源": "crypto",
    "加密维持保证金档位": "crypto", "加密质检": "crypto",
    "_futsrc": "fut", "期货日更": "fut", "期货质检": "fut", "期货规则": "fut",
    "公告日更": "ann", "公告质检": "ann", "公告规则": "ann", "公告事件派生": "ann",
    "公告PDF归档": "ann", "中证调样公告落地": "ann", "补落调样公告": "ann", "快讯日更": "ann",
    # TradFi 域：只登记质检（只读两库）；落地脚本 `TradFi日更.py` 复用 `_cryptosrc` 的 HTTP 骨架，
    # 一旦在这里登记「tradfi」就会被 D1 判跨域 import（tradfi→crypto）。阶段 B 把取数骨架抽到
    # 共享层后再登记，当前保持未归属（D1/D2 跳过；写入目标只有本域 tradfi，无跨域写）。
    "TradFi质检": "tradfi",
    "研报日更": "rep", "研报汇总": "rep", "研报质检": "rep", "研报规则": "rep",
    "财务数据落地": "fin", "财务免费源日更": "fin", "财务指标工厂": "fin",
    "财务时点事件落地": "fin", "财务质检": "fin", "财务公告流": "fin",
    "ETF日更": "etf", "ETF质检": "etf",
    "指数日线腾讯": "idx", "指数成分月度落地": "idx", "中证成分区间重建": "idx",
    "东财落地": "astock", "东财质检": "astock",
    "分钟腾讯日更": "astock", "日切片落地": "astock", "复权因子落地": "astock",
    "复权因子xdxr": "astock", "筹码分布": "pools", "行业分类": "pools",
}

#: lake 键 → 归属域（biz/ind 属 A 股业务层；pools 单列）
LAKE_DOMAIN = {"crypto": "crypto", "fut": "fut", "ann": "ann", "rep": "rep",
               "fin": "fin", "idx": "idx", "pools": "pools", "tradfi": "tradfi",
               "biz": "astock", "ind": "astock", "bt": "astock"}

# ──────────────────────────────────────────────────────────── D2 登记表（存量，只减不增）
#: 键 = "<**扫描根**相对路径 posix>|<目标 lake>"（缺省扫描根 = scripts\v2 ⇒ 形如 "落地/公告PDF归档.py|fin"）；
#: 值 = 理由 + 复核日期。
#: 🔴 **新键只能由人加**（新增一条 = 一次设计决策，且必须在报告里可见）；未登记的跨域写判红。
CROSS_LAKE_REGISTRY: dict[str, dict] = {
    "落地/中证成分区间重建.py|pools": {
        "why": "idx 域重建中证成分区间 ⇒ 写池库 `index_cons_history`（池库是成分表的宿主；"
               "脚本另有 `--db` 逃生门写调用方指定的临时 lake，不经此路径）",
        "复核": "2026-10-18"},
    "落地/指数成分月度落地.py|pools": {
        "why": "idx 域拉中证月末成分快照 ⇒ 写池库 `index_weight_monthly`（同前：池库是成分表宿主）",
        "复核": "2026-10-18"},
    "落地/公告事件派生.py|fin": {
        "why": "公告事件派生 ⇒ 投影 `ducklake_fin.ann_forecast/ann_express/ann_disclosure`"
               "（AGENTS.md「定位」节已登记该口径：事件表的宿主是 fin）",
        "复核": "2026-10-18"},
    "落地/公告PDF归档.py|fin": {
        "why": "公告 PDF 归档索引表 `ann_pdf_files` 的宿主湖是 fin（alias fin2）—— 脚本注释没写原因，"
               "**属历史口径、待评估**（迁回 ann 或补一句理由）；本条目是存量登记，同类**新增**写判红",
        "复核": "2026-10-18"},
}

# ──────────────────────────────────────────────────────────── D3 棘轮（职责 → 独立实现份数）
#: **按函数名认**的职责（`DUP_ROLES`）+ **按行为认**的职责（`DUP_BEHAVIOR_ROLES`），口径见 docstring。
#: ⚠️ `raw_scope 骨架` 仍是按函数名认（剩余面，见 docstring「覆盖边界」）。
DUP_ROLES = {
    "raw_scope 骨架": ("_raw_flush", "_raw_scope", "raw_scope"),
}
#: 按**行为（AST）**认的职责：函数名无关，看"信封 dict 是否真的被输出"。
DUP_BEHAVIOR_ROLES = ("JSON envelope",)
#: 🔴 旧口径的函数名集（2026-10-18~2026-10-31）：**判据不再用它**，只用于
#: ① 自证 ⑬「旧口径会漏 → 新口径抓住」的对照；② 报告里的"看得见 / 看不见"标注。
LEGACY_ENVELOPE_NAMES = ("emit_json", "emit_envelope", "emit_verdict")

#: 目标值（1 份/职责）—— **只用于显示差距**，当前不据此判红（见 docstring「判据联动」）
DUP_TARGET = {"raw_scope 骨架": 1, "JSON envelope": 1}

#: **正本**：不入存量、不入基线 —— D3 的收敛目标就是它。（共享层 `_cli.emit_envelope`）
D3_CANONICAL: dict[str, str] = {
    "_cli.py": "envelope 正本（共享层 `emit_envelope` / `emit_subcommands_json`）；D3「JSON envelope」的收敛目标",
}
#: **探针**：文件 → 职责。**必须被看见** —— 看不见判 FAIL（换回按函数名认 ⇒ 它当场消失 ⇒ 门禁红）。
#: 文件内容见 `scripts\v2\质检\_d3_probe.py`（`_` 前缀 ⇒ 不进 CLI 注册表命令面，也不是 CLI 入口）。
D3_PROBES: dict[str, str] = {
    "质检/_d3_probe.py": "JSON envelope",
}
#: **边界豁免**（行为识别的误报逃生门）：文件 → {why, 复核}。仍会被**看见**（每次报告列出），
#: 只是不计入棘轮/基线。🔴 正解是收敛，不是豁免；新增条目必须写清"为什么它不是实现"。
#: 现役 1 条（`质检/门禁.py`，2026-12-06 登记）；每条**必须留痕**：
#: 见 `70534939` 的改动与 2026-12-07 的追溯提交（原判据→新判据→为什么→回滚），老板追认前视为「待追认」。
D3_ENVELOPE_EXEMPT: dict[str, dict] = {
    # 🔴 2026-12-06（DEF-20261203-04 ②）：门禁 `--json` 打的是**本轮运行记录**
    #    （`run_id / generated_at / argv / tier / exit / counts / domains / failed / warned`），
    #    键集里**没有** `ok` / `command` / `data` —— 不是 `契约冻结清单 §1.A` 的 CLI envelope，
    #    `schema: 1` 只是这份落盘记录的版本号（`_state\门禁\*.json`，由 `--status` 与复盘消费）。
    #    按行为识别（dict 字面量含 schema=1 + 有输出调用）它被算成第 2 份实现，属**误报**：
    #    真正的 CLI envelope 正本仍只有 `_cli.py` 一份（S1）。
    #    ⚠️ 这不是放宽阈值/口径：只把这一处**记录文档**排除出棘轮，它仍每次报告可见；
    #    若将来要给机器消费者统一形态，走「契约冻结清单」变更，不在这里改。
    "质检/门禁.py": {
        "why": "门禁 `--json` 输出的是运行记录（无 ok/command/data 三键），不是 CLI envelope；"
               "schema=1 是记录版本号，消费方是 `--status`/复盘，不是命令机器接口",
        "复核": "2027-03-06",
    },
}

#: **注册表口径冲突棘轮**：`CLI注册表.py` 标 `machine=False` 却自带 envelope 的存量（只减不增）。
#: 新增（不在本表）⇒ 判红：改注册表标 `machine=True`，或改用 `_cli.emit_envelope`。
D3_REG_MACHINE_FALSE: dict[str, dict] = {
    "落地/实时快照.py": {
        "why": "注册表 `machine=False` 是历史标注（早期视作一次性脚本），但脚本实际一直打 envelope；"
               "改注册表属「CLI 注册表」域的活，本域只登记冲突、不代改",
        "复核": "2026-11-01"},
    "质检/因子对拍.py": {
        "why": "同上：注册表标了 machine=False 而脚本自带 envelope；二选一（改注册表 / 换 _cli）"
               "未定，先按存量登记",
        "复核": "2026-11-01"},
}

#: 棘轮基线（扫描根相对路径 → 该文件里的实现份数）；**只减不增**。
#: 🔴 **2026-11-01 按新口径（行为识别）重铸一次**（DEF-20261028-11）：旧基线只有 9 条 envelope 文件
#:   ——那只是"按函数名认"的视野，不是实现面。重铸是**变严**，棘轮语义（只减不增）一个字没动：
#:  重铸后任何**新增**文件 / 同文件多抄 ⇒ 照旧判红。
#: 🔴 **2026-12-01 按 D3 收敛重铸**（DEF-20261110-37 批次：8 个文件私有 envelope 归零）：
#:  `JSON envelope` 152 → **138** 份 / 116 → **108** 文件；棘轮语义（只减不增）与判据一个字没动。
#: 🔴 **2026-12-02 继续收敛**（同单：`实盘数据面.py` 5 + `快讯日更.py` 3 + `远端部署.py` 8 + `日更机械.py` 4→1 归零）：
#:  `JSON envelope` 118 → **107** 份 / 101 → **100** 文件；棘轮语义（只减不增）与判据一个字没动。
#: 🔴 **2026-12-02 再收敛**（同单最后一块：`质检/门禁.py` 3 → 0 —— `main()` 9 处 + `_print_status` 1 处
#:  + `_print_plan` 1 处自拼 dict 改走 `_cli.emit_envelope` 薄包装）：
#:  `JSON envelope` 107 → **104** 份 / 100 → **99** 文件；棘轮语义（只减不增）与判据一个字没动。
#:  ⚠️ `日更机械.py` 剩的 1 份是**假阳性**：`main()` 的台账 doc（写 `机械_<stamp>.json`）含 `"schema": 1`，
#:  AST 按字面量认、不会追用途 ⇒ 那是台账契约、不许改。已登记，不是未收敛的私有 envelope。
#: 来源：`%PY% scripts\v2\质检\跨域写登记.py --dump-baseline`（机械生成，别手改数字）。
DUP_BASELINE: dict[str, dict[str, int]] = {
    "raw_scope 骨架": {
        "_cryptosrc.py": 2,
        "落地/_原始层助手.py": 1,
        "落地/公告日更.py": 2,
        "落地/研报日更.py": 2
    },
    "JSON envelope": {
        "交易日历.py": 1,
        "元数据/元数据清洗.py": 1,
        "元数据/同步元数据表.py": 1,
        "内存守卫.py": 1,
        "原始层.py": 1,
        "回看.py": 1,
        "备份删除窗口.py": 2,
        "复盘.py": 1,
        "工作区归档.py": 1,
        "日志.py": 2,
        "日更机械.py": 1,
        "策略契约/决策转订单.py": 1,
        "策略契约/契约校验.py": 1,
        "策略契约/契约门禁.py": 1,
        "缺陷单.py": 1,
        "落地/ETF公司行为.py": 1,
        "落地/交易日历刷新.py": 1,
        "落地/公告PDF归档.py": 1,
        "落地/公告日更.py": 1,
        "落地/分钟单位修正_688.py": 1,
        "落地/加密归档源.py": 1,
        "落地/加密维持保证金档位.py": 1,
        "落地/加密重建.py": 1,
        "落地/实时快照.py": 1,
        "落地/指数日线腾讯.py": 1,
        "落地/知识库元数据增强.py": 1,
        "落地/知识库入库.py": 1,
        "落地/知识库源存档.py": 2,
        "落地/研报日更.py": 1,
        "落地/研报汇总.py": 1,
        "落地/筹码分布.py": 1,
        "落地/行业分类.py": 1,
        "落地/财务时点事件落地.py": 1,
        "落地/财务视图重铸.py": 1,
        "补拉原始层.py": 1,
        "质检/A股制度与流动性实测.py": 2,
        "质检/CLI体检.py": 1,
        "质检/ETF质检.py": 1,
        "质检/_common.py": 1,
        "质检/lake元数据体检.py": 1,
        "质检/东财质检.py": 1,
        "质检/仓根洁净度.py": 1,
        "质检/健康检查.py": 1,
        "质检/元数据一致性.py": 1,
        "质检/共享层边界.py": 1,
        "质检/内容指纹.py": 1,
        "质检/判据自检.py": 1,
        "质检/制品新鲜度.py": 1,
        "质检/加密事实层自愈.py": 1,
        "质检/加密事实层质检.py": 1,
        "质检/加密取数回归.py": 1,
        "质检/加密口径对拍.py": 1,
        "质检/加密质检.py": 1,
        "质检/加密重建对拍.py": 1,
        "质检/原始层开关一致性.py": 1,
        "质检/原始层接入.py": 1,
        "质检/原始层质检.py": 1,
        "质检/反模式扫描.py": 1,
        "质检/台账体检.py": 1,
        "质检/因子对拍.py": 1,
        "质检/因子统计.py": 1,
        "质检/因子诊断.py": 1,
        "质检/备份体检.py": 1,
        "质检/契约兼容性.py": 1,
        "质检/孤儿进程.py": 1,
        "质检/实盘容器体检.py": 1,
        "质检/影响面.py": 1,
        "质检/待处理日全集.py": 1,
        "质检/性能验收.py": 1,
        "质检/技能体检.py": 1,
        "质检/挂载硬编码收敛.py": 1,
        "质检/文本完整性.py": 1,
        "质检/新池脚手架.py": 1,
        "质检/日更自动化体检.py": 1,
        "质检/期货口径对拍.py": 1,
        "质检/期货换月对拍.py": 1,
        "质检/期货质检.py": 1,
        "质检/未定义名检查.py": 1,
        "质检/架构边界.py": 1,
        "质检/模块级引用顺序检查.py": 1,
        "质检/池库体检.py": 1,
        "质检/注册表同构判据.py": 1,
        "质检/磁盘水位.py": 1,
        "质检/策略死参数.py": 1,
        "质检/缺口归因.py": 1,
        "质检/缺陷单体检.py": 1,
        "质检/自检覆盖.py": 1,
        "质检/落地前门禁.py": 1,
        "质检/财务可重建性.py": 1,
        "质检/财务质检.py": 1,
        "质检/跨域写登记.py": 1,
        "质检/跨盘一致性.py": 1,
        "质检/通道巡检.py": 1,
        "质检/量级合理性.py": 1,
        "质检/门禁可信度.py": 1,
        "质检/陷阱台账.py": 1,
        "质检/预设体检.py": 1,
        "路径.py": 1,
        "远端实盘.py": 2
    }
}

#: 共享层持有者（模块名）—— 自带 envelope 但**不是 CLI 命令**时不算"未登记注册表"。
#: `SHARED` 之外补 `_common`（`质检/_common.py::emit_verdict` 是共享层实现，注册表本就不收它）。
SHARED_HOLDERS = SHARED | {"_common"}


# ──────────────────────────────────────────────────────────── 扫描
def _iter_py(root: Path):
    for dp, dn, fn in os.walk(root):
        dn[:] = [x for x in dn if x not in ("__pycache__", ".git", "target", "fixtures", ".venv")]
        for f in fn:
            if f.endswith(".py") and ".py" not in f[:-3]:
                yield Path(dp) / f


def _rel(p: Path, root: Path) -> str:
    try:
        return Path(os.path.relpath(p, root)).as_posix()
    except ValueError:
        return p.as_posix()


def _safe_resolve(p: Path) -> str:
    """规范化路径（Windows 大小写不敏感 ⇒ 比对前统一小写）。"""
    try:
        return str(p.resolve()).lower()
    except OSError:
        return str(p).lower()


def _parse(p: Path):
    """→ (tree|None, err|None)。**解析失败要能判红**（不是静默跳过）。"""
    try:
        src = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:                       # noqa: PERF203
        return None, f"{type(e).__name__}: {e}"
    try:
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")        # 被扫文件的无效转义噪音，不是本判据的结论
            return ast.parse(src), None
    except SyntaxError as e:
        return None, f"SyntaxError: {e}"


def _iter_trees(root: Path, trees: dict[Path, ast.AST] | None = None):
    """→ [(path, tree)]。给了 `trees` 就复用（**一次扫描只解析一遍**：D1/D2/D3 要读同一批文件）；
    解析失败的**不在**这里吞掉 —— 由 `scan()` 统一收进 `parse_fail` 判红（解析不了 ≠ 干净）。
    """
    if trees is not None:
        for p in _iter_py(root):
            tree = trees.get(p)
            if tree is not None:
                yield p, tree
        return
    for p in _iter_py(root):
        tree, _err = _parse(p)
        if tree is not None:
            yield p, tree


def d1_cross_domain_import(root: Path = BASE,
                           trees: dict[Path, ast.AST] | None = None) -> list[dict]:
    """D1：域脚本 import 另一个域的域模块 → 违规（跨域复用只能经共享层）。"""
    out: list[dict] = []
    for p, tree in _iter_trees(root, trees):
        stem = p.stem
        src_dom = DOMAIN_OF_MODULE.get(stem)
        if not src_dom:
            continue
        for n in ast.walk(tree):
            tg: list[str] = []
            if isinstance(n, ast.Import):
                tg = [a.name.split(".")[0] for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.module:
                tg = [n.module.split(".")[0]]
            for t in tg:
                if t in SHARED or t not in DOMAIN_OF_MODULE:
                    continue
                tgt_dom = DOMAIN_OF_MODULE[t]
                if tgt_dom != src_dom and t != stem:
                    out.append({"file": _rel(p, root), "line": n.lineno, "target": t,
                                "src_dom": src_dom, "tgt_dom": tgt_dom,
                                "key": f"{_rel(p, root)}|{t}"})
    return out


def d2_cross_lake_writes(root: Path = BASE,
                         trees: dict[Path, ast.AST] | None = None) -> list[dict]:
    """D2：**跨域**写 lake（`lake_attach(..., ro=False)`）逐条列出（登记与否由 judge 判）。

    ⚠️ 只报跨域写；同域写（如 公告日更 写 ann）不报 —— 否则判据噪声大到没人看。
    """
    out: list[dict] = []
    for p, tree in _iter_trees(root, trees):
        stem = p.stem
        src_dom = DOMAIN_OF_MODULE.get(stem)
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            nm = getattr(n.func, "attr", None) or getattr(n.func, "id", None)
            if nm != "lake_attach" or len(n.args) < 2:
                continue
            a1 = n.args[1]
            if not isinstance(a1, ast.Constant) or not isinstance(a1.value, str):
                continue
            ro = None
            for kw in n.keywords:
                if kw.arg == "ro":
                    ro = getattr(kw.value, "value", None)
            if ro is not False:
                continue
            tgt_dom = LAKE_DOMAIN.get(a1.value)
            # 归属域不明（如共享脚本 _common/lakedb）⇒ 不算跨域写
            if not src_dom or not tgt_dom or src_dom == tgt_dom:
                continue
            rel = _rel(p, root)
            out.append({"file": rel, "line": n.lineno, "lake": a1.value,
                        "src_dom": src_dom, "tgt_dom": tgt_dom,
                        "key": f"{rel}|{a1.value}"})
    return out


# ──────────────────────────────────────────────────────────── D3 行为识别（与函数名无关）
#: 输出调用白名单：信封 dict 必须进到这些调用的实参/关键字实参里才算"真的被写出去"。
OUTPUT_CALLS = ("print", "write", "write_text", "writelines", "dump", "dumps")


def _scope_buckets(tree: ast.AST) -> tuple[dict[ast.AST | None, list[ast.AST]], list[ast.AST]]:
    """把树上的节点按「所属函数作用域」分组 → (buckets, funcs)；**一次遍历 O(n)**。

    归属规则：
      · 每个节点的 owner = 最近的外层 `def`（模块级语句归 `None`）；
      · 嵌套 `def` 的**函数体**归它自己，但那个 `def` 节点本身归外层
        ⇒ 外层**不会**白捡内层函数的输出（旧原型 `ast.walk(fn)` 会串味，2026-11-01 落地时收紧）；
      · `lambda` / 类体不算"一份实现"：其节点记到外层 owner（不丢、也不算新的一份）。
    """
    buckets: dict[ast.AST | None, list[ast.AST]] = {None: []}
    funcs: list[ast.AST] = []
    stack: list[tuple[ast.AST, ast.AST | None]] = [(tree, None)]
    while stack:
        n, owner = stack.pop()
        buckets.setdefault(owner, []).append(n)
        inner = owner
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append(n)
            inner = n
        for ch in ast.iter_child_nodes(n):
            stack.append((ch, inner))
    return buckets, funcs


def is_envelope_dict(node: ast.AST) -> bool:
    """是不是"信封形状"的 dict 字面量：键集含 `"schema"` **与** `"ok"`（键名是字符串常量）。

    ⚠️ 只要求键名、不要求值 —— 仓里既有 `{"schema": 1, …}` 也有 `{"schema": SCHEMA, …}`。
    """
    if not isinstance(node, ast.Dict):
        return False
    ks = {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    return "schema" in ks and "ok" in ks


def _env_names(nodes: list[ast.AST]) -> set[str]:
    """被赋成信封 dict 的变量名（`env = {…}` / `env: dict = {…}` / `(env := {…})`）。"""
    names: set[str] = set()
    for n in nodes:
        val = None
        targets: list[ast.AST] = []
        if isinstance(n, ast.Assign):
            val, targets = n.value, list(n.targets)
        elif isinstance(n, ast.AnnAssign) and n.value is not None:
            val, targets = n.value, [n.target]
        elif isinstance(n, ast.NamedExpr):
            val, targets = n.value, [n.target]
        if val is None or not is_envelope_dict(val):
            continue
        for t in targets:
            if isinstance(t, ast.Name):
                names.add(t.id)
    return names


def _refs_env(node: ast.AST, names: set[str]) -> bool:
    """该表达式是否（递归）引用了信封 dict 字面量，或引用了指向它的变量。"""
    for n in ast.walk(node):
        if is_envelope_dict(n):
            return True
        if isinstance(n, ast.Name) and n.id in names:
            return True
    return False


def _writes_env(nodes: list[ast.AST], names: set[str]) -> bool:
    """自身作用域里是否有输出调用把信封 dict 写出去。"""
    for n in nodes:
        if not isinstance(n, ast.Call):
            continue
        nm = getattr(n.func, "attr", None) or getattr(n.func, "id", None)
        if nm not in OUTPUT_CALLS:
            continue
        for a in list(n.args) + [k.value for k in n.keywords]:
            if _refs_env(a, names):
                return True
    return False


def _returns_env(nodes: list[ast.AST], names: set[str]) -> bool:
    """自身作用域里是否有 `return <信封>`（构造后交给调用方打印 —— 同样是"一份实现"）。"""
    for n in nodes:
        if isinstance(n, ast.Return) and n.value is not None and _refs_env(n.value, names):
            return True
    return False


def _produces_env(nodes: list[ast.AST]) -> bool:
    """**出口判定**：信封 dict 真的"离手"了 —— ①进输出调用；②被 return。

    ⚠️ 两条缺一不可（都是实证过的真实形态）：
      · 只认输出调用 ⇒ 漏掉 `量级合理性.py::run()`（`return {"schema":1,…}`，由 main 打印）；
      · 只认 return ⇒ 漏掉绝大多数 `emit()`（打印完不返回）。
    """
    names = _env_names(nodes)
    return _writes_env(nodes, names) or _returns_env(nodes, names)


def envelope_impls(root: Path = BASE,
                   trees: dict[Path, ast.AST] | None = None) -> list[dict]:
    """**行为口径**：扫出所有「私有 JSON envelope 实现」→ [{file, func, line, dict_lines, legacy_name}]。

    判定 = 自身作用域里有信封 dict 字面量 **且** 它真的出了手（输出调用 / return，
    见 docstring「D3 口径」）。**含两种"藏在函数外"的形态**（同样是实证过的真实副本）：
      · 模块级 `if "--json" in sys.argv: print(json.dumps({…}))`（`func` 记作 `<module>`）；
      · 模块级 `except BaseException: print(json.dumps({…}))` 兜底。
    """
    out: list[dict] = []
    for p, tree in _iter_trees(root, trees):
        rel = _rel(p, root)
        buckets, funcs = _scope_buckets(tree)
        for n in funcs:
            nodes = buckets.get(n, [])
            dicts = [x for x in nodes if is_envelope_dict(x)]
            if not dicts or not _produces_env(nodes):
                continue
            out.append({"file": rel, "func": n.name, "line": n.lineno,
                        "dict_lines": sorted(x.lineno for x in dicts),
                        "legacy_name": n.name in LEGACY_ENVELOPE_NAMES})
        # 模块级（`if __name__ == "__main__"` / 末尾 `--json` 分支 / 模块级 except 兜底）
        mod = buckets.get(None, [])
        mdicts = [x for x in mod if is_envelope_dict(x)]
        if mdicts and _produces_env(mod):
            out.append({"file": rel, "func": "<module>", "line": mdicts[0].lineno,
                        "dict_lines": sorted(x.lineno for x in mdicts),
                        "legacy_name": False})
    return out


def d3_dup_counts(root: Path = BASE,
                  trees: dict[Path, ast.AST] | None = None) -> dict[str, dict[str, list[int]]]:
    """D3：职责 → {文件: [实现行号…]}（同文件多份各算一份）。

    · `raw_scope 骨架`：**按函数名**认（`DUP_ROLES`；剩余面，见 docstring 覆盖边界）；
    · `JSON envelope`：**按行为**认（`envelope_impls`，与函数名无关）。
    """
    res: dict[str, dict[str, list[int]]] = {}
    for role, names in DUP_ROLES.items():
        hits: dict[str, list[int]] = {}
        for p, tree in _iter_trees(root, trees):
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names:
                    hits.setdefault(_rel(p, root), []).append(n.lineno)
        res[role] = {k: sorted(v) for k, v in sorted(hits.items())}
    for role in DUP_BEHAVIOR_ROLES:
        hits2: dict[str, list[int]] = {}
        for x in envelope_impls(root, trees):
            hits2.setdefault(x["file"], []).append(x["line"])
        res[role] = {k: sorted(v) for k, v in sorted(hits2.items())}
    return res


# ──────────────────────────────────────────────────────────── CLI 注册表（静态读，不 import）
def _call_kwargs(elt: ast.AST) -> dict | None:
    """把 `dict(a=1, b="x")` / `{"a": 1}` 这类**全字面量**条目摊平成 dict；摊不平 ⇒ None。"""
    out: dict = {}
    if isinstance(elt, ast.Call) and isinstance(elt.func, ast.Name) and elt.func.id == "dict":
        for kw in elt.keywords:
            if kw.arg is None:
                return None
            try:
                out[kw.arg] = ast.literal_eval(kw.value)
            except (ValueError, SyntaxError):
                return None
        return out or None
    if isinstance(elt, ast.Dict):
        for k, v in zip(elt.keys, elt.values):
            if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
                return None
            try:
                out[k.value] = ast.literal_eval(v)
            except (ValueError, SyntaxError):
                return None
        return out or None
    return None


def load_registry_entries(path: Path = REGISTRY_FILE) -> dict[str, dict]:
    """`CLI注册表.py` → {扫描根相对路径 posix: 字段dict}（`_PY` / `_MD` / `_APPS` 三张表）。

    **静态 AST 读，不 import**：注册表是"政策数据"，import 它会把整个 v2 目录塞进 sys.path
    （判据脚本不该有这种副作用）。读不到 ⇒ 空表（自证里靠注入，即"注册表缺失"不是本域的红）。
    """
    tree, _err = _parse(path)
    if tree is None:
        return {}
    prefix = "scripts/v2/"
    out: dict[str, dict] = {}
    for n in tree.body:
        if isinstance(n, ast.Assign):
            names = {t.id for t in n.targets if isinstance(t, ast.Name)}
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            names = {n.target.id}
        else:
            continue
        if not (names & {"_PY", "_MD", "_APPS"}) or not isinstance(n.value, ast.List):
            continue
        for elt in n.value.elts:
            row = _call_kwargs(elt)
            if not row or not isinstance(row.get("entry"), str):
                continue
            e = row["entry"]
            if not e.startswith(prefix):
                continue                                # 不是 scripts/v2 下的脚本（如 md_tools / py-m）
            out[e[len(prefix):]] = row
    return out


def _baseline_diff(cur: dict, base: dict) -> list[str]:
    """逐值比对"实测存量"与"文件内基线"（供 `--dump-baseline` 自证：一致时应为空）。"""
    out: list[str] = []
    for role in sorted(set(cur) | set(base)):
        c, b = cur.get(role, {}), base.get(role, {})
        for f in sorted(set(c) | set(b)):
            if f not in b:
                out.append(f"+ `{role}` {f} × {c[f]}（文件内基线没有）")
            elif f not in c:
                out.append(f"- `{role}` {f}（文件内基线 {b[f]} 份 → 实测已消失）")
            elif c[f] != b[f]:
                out.append(f"~ `{role}` {f}：{b[f]} → {c[f]} 份")
    return out


def scan(root: Path = BASE) -> dict:
    """一次扫描：D1/D2/D3 + 解析失败清单（解析不了 ≠ 干净）。

    ⚠️ **只解析一遍**：`trees` 在这里建好供 D1/D2/D3 复用（2026-11-01 D3 加了第二遍 AST 扫描后，
    逐函数各解析一遍会把本域从 ~3s 拖到 ~20s；实测见 docstring「判据联动」）。
    """
    parse_fail: list[dict] = []
    trees: dict[Path, ast.AST] = {}
    is_dir = root.is_dir()
    if is_dir:
        for p in _iter_py(root):
            tree, err = _parse(p)
            if tree is None:
                parse_fail.append({"file": _rel(p, root), "error": err})
            else:
                trees[p] = tree
    return {
        "root": str(root),
        "root_missing": not is_dir,
        "files": len(trees) + len(parse_fail) if is_dir else 0,
        "d1": d1_cross_domain_import(root, trees) if is_dir else [],
        "d2": d2_cross_lake_writes(root, trees) if is_dir else [],
        "d3": d3_dup_counts(root, trees) if is_dir else {},
        "parse_fail": parse_fail,
    }


# ──────────────────────────────────────────────────────────── 判定
def judge(res: dict, registry: dict | None = None,
          baseline: dict | None = None,
          probes: dict | None = None,
          exempt: dict | None = None,
          reg_entries: dict | None = None,
          machine_false: dict | None = None) -> dict:
    """→ {verdict, fails, warns, d1, d2_*, d3, d3_probes_*, d3_registry, …}。

    FAIL 优先；WARN 不判红（与 run_all 口径一致）。
    ⚠️ 六张表都可注入：`None` = 用模块里的真实表；传 `{}` = **空表**（自证必须显式传空，
    否则会把仓里的存量混进临时目录的结论 —— 那是"假红"的经典来源）。
    """
    registry = CROSS_LAKE_REGISTRY if registry is None else registry
    baseline = DUP_BASELINE if baseline is None else baseline
    probes = D3_PROBES if probes is None else probes
    exempt = D3_ENVELOPE_EXEMPT if exempt is None else exempt
    reg_entries = load_registry_entries() if reg_entries is None else reg_entries
    machine_false = D3_REG_MACHINE_FALSE if machine_false is None else machine_false
    fails: list[str] = []
    warns: list[str] = []

    if res["root_missing"]:
        fails.append(f"扫描根缺失（判据无法成立）：{res['root']}")
    if res["parse_fail"]:
        fails.append(f"解析失败 {len(res['parse_fail'])} 个文件 —— 解析不了 ≠ 干净（不许静默跳过）："
                     + "; ".join(f"{x['file']}" for x in res["parse_fail"][:5]))

    # ---- D1
    for x in res["d1"]:
        fails.append(f"D1 跨域 import：{x['file']}:{x['line']} `{x['target']}`"
                     f"（{x['src_dom']} → {x['tgt_dom']}）—— 跨域复用只能经共享层")

    # ---- D2
    bad_registry = [k for k, v in registry.items() if not (isinstance(v, dict) and str(v.get("why", "")).strip())]
    if bad_registry:
        fails.append(f"D2 登记表条目缺理由（`why` 为空）：{bad_registry} —— 登记必须写清为什么")
    unreg = [x for x in res["d2"] if x["key"] not in registry]
    reg_hit = [x for x in res["d2"] if x["key"] in registry]
    seen = {x["key"] for x in res["d2"]}
    stale = [k for k in registry if k not in seen]
    for x in unreg:
        fails.append(f"D2 未登记的跨域 lake 写：{x['file']}:{x['line']} 写 `{x['lake']}`"
                     f"（{x['src_dom']} → {x['tgt_dom']}）—— 要么改经共享层/同域落库，"
                     f"要么登记进 CROSS_LAKE_REGISTRY（带理由）")
    for k in stale:
        warns.append(f"D2 登记表条目已消失：{k} ⇒ **请摘除该条**（登记只许减少，不许留着挡新写）")

    # ---- D3（棘轮：只减不增）+ 探针断言 + 注册表交叉核对
    d3_rows: list[dict] = []
    probes_seen: list[str] = []
    probes_missing: list[str] = []
    exempt_hit: list[dict] = []
    detected_all: set[str] = set()
    stock: dict[str, int] = {}
    for role, hits in res["d3"].items():
        cur_all = {f: len(v) for f, v in hits.items()}
        detected_all |= set(cur_all)
        # ① 探针**必须被看见**（判据自身不失明）
        for pf, prole in sorted(probes.items()):
            if prole != role:
                continue
            if pf in cur_all:
                probes_seen.append(pf)
            else:
                probes_missing.append(pf)
                fails.append(
                    f"D3 探针未被看见：{pf}（职责 `{role}`）—— **本判据的识别口径失效**。"
                    f"该文件的 envelope 函数名故意不叫 emit_json/emit_envelope/emit_verdict："
                    f"把识别方式改回「按函数名认」就会看不见它（这正是 DEF-20261028-11）。"
                    f"恢复行为识别（见模块 docstring「D3 口径」），或经 Lead 批准后从 D3_PROBES 摘除")
        # ② 正本 / 探针 / 豁免：**看见但不进棘轮**（语义不同，别混）
        cur: dict[str, int] = {}
        for f, n in cur_all.items():
            if f in D3_CANONICAL or f in probes:
                continue
            if f in exempt:
                e = exempt[f] if isinstance(exempt[f], dict) else {}
                why = str(e.get("why", "")).strip()
                if not why:
                    fails.append(f"D3 豁免条目缺理由（`why` 为空）：{f} —— 豁免必须写清"
                                 f"「为什么它不是实现」，否则就是一块遮羞布")
                else:
                    exempt_hit.append({"file": f, "role": role, "why": why,
                                       "复核": str(e.get("复核", ""))})
                continue
            cur[f] = n
        if role in DUP_BEHAVIOR_ROLES:
            stock = dict(cur)
        base = baseline.get(role, {})
        new_files = sorted(f for f in cur if f not in base)
        grown = sorted((f, base[f], cur[f]) for f in cur if f in base and cur[f] > base[f])
        gone = sorted(f for f in base if f not in cur)
        total, target = sum(cur.values()), DUP_TARGET.get(role, 1)
        for f in new_files:
            fails.append(f"D3 新增私有副本：职责 `{role}` 在**基线外的新文件** {f} "
                         f"（{cur[f]} 份）—— 同一职责只许一份实现（目标 {target}）")
        for f, b, c in grown:
            fails.append(f"D3 私有副本增多：职责 `{role}` 在 {f} 从基线 {b} 份涨到 {c} 份"
                         f"—— 棘轮只减不增")
        for f in gone:
            warns.append(f"D3 存量已消失：职责 `{role}` 的 {f}（基线 {base[f]} 份）⇒ "
                         f"**请收紧基线**（跑 --dump-baseline 重铸）")
        d3_rows.append({"role": role, "baseline": base, "cur": cur, "cur_all": cur_all,
                        "new_files": new_files, "grown": grown, "gone": gone,
                        "total": total, "target": target, "above_target": total > target,
                        "canonical": sorted(D3_CANONICAL) if role in DUP_BEHAVIOR_ROLES else [],
                        "probes_seen": [p for p in probes_seen if probes.get(p) == role],
                        "probes_missing": [p for p in probes_missing if probes.get(p) == role]})

    for f in sorted(k for k in exempt if k not in detected_all):
        warns.append(f"D3 豁免条目已扫不到：{f} ⇒ **请摘除该条**（豁免只许减少）")

    # ③ 注册表交叉核对（`machine` 字段 vs 自造 envelope）
    reg_rows: list[dict] = []
    for f in sorted(stock):
        ent = reg_entries.get(f)
        if ent is None:
            if Path(f).stem in SHARED_HOLDERS:
                reg_rows.append({"file": f, "kind": "shared_layer", "machine": None})
            else:
                reg_rows.append({"file": f, "kind": "unregistered", "machine": None})
                warns.append(f"D3 注册表：{f} 自带 envelope 但**未登记** `CLI注册表.py` —— "
                             f"那一面归门禁「CLI 注册表」F11 判（本域只提示，不双重判红）")
            continue
        machine = ent.get("machine")
        if machine is False:
            if f in machine_false:
                reg_rows.append({"file": f, "kind": "machine_false_ratchet", "machine": False,
                                 "why": str((machine_false[f] or {}).get("why", ""))})
            else:
                reg_rows.append({"file": f, "kind": "machine_false_conflict", "machine": False})
                fails.append(f"D3 注册表口径冲突（**新增**）：{f} 在 `CLI注册表.py` 里 machine=False，"
                             f"却自带 JSON envelope —— 二选一：把注册表标成 machine=True，"
                             f"或改用 `_cli.emit_envelope`（正本）。存量豁免必须写进 "
                             f"D3_REG_MACHINE_FALSE（带理由 + 复核日）")
        else:
            reg_rows.append({"file": f, "kind": "machine_true_private", "machine": machine})
    for k in sorted(k for k in machine_false if k not in stock):
        warns.append(f"D3 注册表棘轮条目已失效：{k} 不再有 envelope（或已不在存量）⇒ **请摘除该条**")

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "d1": res["d1"], "d2_unregistered": unreg, "d2_registered": reg_hit,
            "d2_stale": stale, "d3": d3_rows, "parse_fail": res["parse_fail"],
            "d3_probes_seen": sorted(probes_seen), "d3_probes_missing": sorted(probes_missing),
            "d3_exempt_hit": exempt_hit, "d3_registry": reg_rows,
            "root_missing": res["root_missing"], "files": res["files"]}


# ──────────────────────────────────────────────────────────── 人读输出
def _reg_counts(j: dict) -> dict[str, int]:
    kinds = [x["kind"] for x in j["d3_registry"]]
    return {k: kinds.count(k) for k in ("machine_true_private", "machine_false_ratchet",
                                        "machine_false_conflict", "shared_layer", "unregistered")}


def render(res: dict, j: dict) -> str:
    d3 = {r["role"]: r for r in j["d3"]}
    tot = sum(r["total"] for r in j["d3"])
    tgt = sum(r["target"] for r in j["d3"])
    rc_ = _reg_counts(j)
    n_probe = len(j["d3_probes_seen"]) + len(j["d3_probes_missing"])
    L = [f"[{COMMAND}] 扫描根 {res['root']}（{res['files']} 个 .py）",
         f"  D1 跨域 import：{len(j['d1'])} 条",
         f"  D2 跨 lake 写：未登记 {len(j['d2_unregistered'])} 条 · 存量登记 {len(j['d2_registered'])} 条",
         f"  D3 私有副本：存量 {tot} 份（目标 {tgt} 份）· 新增文件 "
         f"{sum(len(r['new_files']) for r in j['d3'])} · 同文件增多 "
         f"{sum(len(r['grown']) for r in j['d3'])} · 存量消失 {sum(len(r['gone']) for r in j['d3'])}",
         f"  D3 探针：已看见 {len(j['d3_probes_seen'])}/{n_probe}"
         + (f" · ✗ 未被看见 {j['d3_probes_missing']}" if j["d3_probes_missing"] else " ✓"),
         f"  D3 注册表交叉核对：machine=True 自造 envelope {rc_['machine_true_private']} · "
         f"machine=False 口径冲突 {rc_['machine_false_ratchet'] + rc_['machine_false_conflict']}"
         f"（棘轮存量 {rc_['machine_false_ratchet']}）· 共享层 {rc_['shared_layer']} · "
         f"未登记 {rc_['unregistered']}"]
    for x in j["d1"]:
        L.append(f"  ✗ D1 {x['file']}:{x['line']} `{x['target']}`（{x['src_dom']}→{x['tgt_dom']}）")
    for x in j["d2_unregistered"]:
        L.append(f"  ✗ D2 {x['file']}:{x['line']} 写 `{x['lake']}`（{x['src_dom']}→{x['tgt_dom']}）")
    for x in j["d2_registered"]:
        why = CROSS_LAKE_REGISTRY.get(x["key"], {}).get("why", "")
        L.append(f"  · D2 存量 {x['file']}:{x['line']} 写 `{x['lake']}` —— {why[:80]}")
    for role, r in d3.items():
        mode = "按行为（AST），与函数名无关" if role in DUP_BEHAVIOR_ROLES else "按函数名"
        flag = "（存量 > 目标：棘轮登记，只减不增）" if r["above_target"] else ""
        L.append(f"  · D3 `{role}`（口径={mode}）：{r['total']} 份 > 目标 {r['target']} {flag}")
        for f in r["canonical"]:
            L.append(f"      正本（不入存量）：{f} —— {D3_CANONICAL.get(f, '')}")
        for pf in r["probes_seen"]:
            L.append(f"      探针（必须被看见）：{pf} ✓")
        for pf in r["probes_missing"]:
            L.append(f"      ✗ 探针未被看见：{pf}")
        for f, n in r["cur"].items():
            L.append(f"      {f} × {n}")
        for f in r["new_files"]:
            L.append(f"      ✗ 基线外新文件：{f}")
        for f, b, c in r["grown"]:
            L.append(f"      ✗ 同文件增多：{f} {b}→{c}")
        for f in r["gone"]:
            L.append(f"      ⚠ 基线里的 {f} 已消失 ⇒ 收紧基线")
    for x in j["d3_exempt_hit"]:
        L.append(f"  · D3 豁免（看见但不计棘轮）`{x['role']}` {x['file']} —— {x['why'][:80]}")
    regs = j["d3_registry"]
    if regs:
        L.append(f"  · D3 注册表逐条：machine=True 自造 envelope {rc_['machine_true_private']} 条 · "
                 f"machine=False 棘轮 {rc_['machine_false_ratchet']} 条 · "
                 f"共享层 {rc_['shared_layer']} 条 · 未登记 {rc_['unregistered']} 条")
        for x in regs:
            if x["kind"] == "machine_false_ratchet":
                L.append(f"      口径冲突·棘轮 {x['file']} —— {x['why'][:70]}")
            elif x["kind"] == "machine_false_conflict":
                L.append(f"      ✗ 口径冲突·新增 {x['file']}")
            elif x["kind"] in ("shared_layer", "unregistered"):
                L.append(f"      {x['kind']} {x['file']}")
    for x in j["parse_fail"]:
        L.append(f"  ✗ 解析失败 {x['file']}: {x['error']}")
    L.append("")
    for f in j["fails"]:
        L.append("  [FAIL] " + f)
    for w in j["warns"]:
        L.append("  [WARN] " + w)
    L.append(f"==> {COMMAND} {j['verdict']}（D1 {len(j['d1'])} · "
             f"D2 未登记 {len(j['d2_unregistered'])}/存量登记 {len(j['d2_registered'])} · "
             f"D3 新增 {sum(len(r['new_files']) + len(r['grown']) for r in j['d3'])}/"
             f"存量 {tot} 份（目标 {tgt}）· 探针 {len(j['d3_probes_seen'])}/{n_probe} · "
             f"注册表新增冲突 {rc_['machine_false_conflict']}）")
    return "\n".join(L)


# ──────────────────────────────────────────────────────────── 自证（负例必红 / 正例必绿）
def _self_test() -> int:
    """19 例：每条判据的**负例**都必须真变红，合规样本必须真绿（防"一律红"的假判据）。"""
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    with tempfile.TemporaryDirectory(prefix="xdw_selftest_") as td:
        root = Path(td)

        def w(name: str, body: str) -> None:
            (root / f"{name}.py").write_text(body, encoding="utf-8")

        def J(res_, **kw) -> dict:
            """临时目录里的判读：六张表**一律空表**（不把仓里的存量混进夹具结论）。"""
            kw.setdefault("registry", {})
            kw.setdefault("baseline", {})
            kw.setdefault("probes", {})
            kw.setdefault("exempt", {})
            kw.setdefault("reg_entries", {})
            kw.setdefault("machine_false", {})
            return judge(res_, **kw)

        def legacy_env_hits(rt: Path) -> int:
            """**旧口径**（按函数名白名单）在同一个根上能看见几处 —— 只用于 ⑬ 的对照。"""
            n = 0
            for p in _iter_py(rt):
                tree, _e = _parse(p)
                if tree is None:
                    continue
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                            and node.name in LEGACY_ENVELOPE_NAMES:
                        n += 1
            return n

        # ① 合成跨域 import：期货域脚本 import 加密域的源适配器 ⇒ D1 必红
        w("期货日更", "import _cryptosrc\n")
        r = scan(root)
        j = J(r)
        chk("① 合成跨域 import（fut→crypto）⇒ D1 红",
            len(j["d1"]) == 1 and j["verdict"] == "FAIL", str(j["d1"]))

        # ② 合规样本：同域源 + 共享层 ⇒ 不得红（防"一律红"）
        w("期货日更", "import _futsrc\nfrom lakedb import lake_attach\nimport 日志\n")
        r = scan(root)
        j = J(r)
        chk("② 同域 + 共享层 import ⇒ D1 不报（合规样本必绿）",
            not j["d1"] and j["verdict"] == "PASS", f"判读={j['verdict']} d1={j['d1']}")

        # ③ 合成未登记跨域 lake 写 ⇒ D2 必红
        w("公告PDF归档", 'con.execute("x")\nlake_attach(con, "fin", alias="fin2", ro=False)\n')
        r = scan(root)
        j = J(r)
        chk("③ 未登记跨域 lake 写（ann→fin）⇒ D2 红",
            len(j["d2_unregistered"]) == 1 and j["verdict"] == "FAIL", str(j["d2_unregistered"]))

        # ④ 同一条写**登记**后 ⇒ 不判红（棘轮生效：存量登记）
        reg = {f"{_rel((root / '公告PDF归档.py'), root)}|fin": {"why": "自证用"}}
        j = J(r, registry=reg)
        chk("④ 已登记的跨域写 ⇒ 不判红（登记生效）",
            not j["d2_unregistered"] and j["verdict"] == "PASS",
            f"判读={j['verdict']} reg={len(j['d2_registered'])}")

        # ⑤ 同域写（ann→ann）与只读挂载（ro=True）⇒ 不得报
        # ⚠️ 夹具必须先清场：③④ 的 `公告PDF归档.py` 还躺在同一临时目录里，不清掉就会把它的
        #    跨域写算进来（第一版自证就是这么假红的 —— 自证夹具自身必须隔离）。
        (root / "公告PDF归档.py").unlink()
        w("公告事件派生", 'lake_attach(con, "ann", ro=False)\nlake_attach(con, "fin", ro=True)\n')
        r = scan(root)
        j = J(r)
        chk("⑤ 同域写 / ro=True 只读 ⇒ D2 不报（不误报）",
            not j["d2_unregistered"], str(j["d2_unregistered"]))

        # ⑥ 登记表条目已消失 ⇒ WARN 提示摘除，**不判红**
        reg_stale = dict(reg)
        reg_stale["落地/不存在的脚本.py|fin"] = {"why": "自证用（必然已消失）"}
        w("公告PDF归档", 'lake_attach(con, "fin", alias="fin2", ro=False)\n')
        r = scan(root)
        j = J(r, registry=reg_stale)
        chk("⑥ 登记条目已消失 ⇒ WARN + 判读=WARN（不判红）",
            j["verdict"] == "WARN" and bool(j["d2_stale"]), f"判读={j['verdict']} stale={j['d2_stale']}")

        # ⑦⑧⑨ 走 D3：夹具只留 D3 相关文件（D2 的跨域写文件清掉，否则 FAIL 会盖住 D3 的结论）
        (root / "公告PDF归档.py").unlink()
        (root / "公告事件派生.py").unlink()

        # ⑦ D3：基线外**新文件**出现该职责 ⇒ 必红
        w("公告日更", "def _raw_scope(x):\n    pass\n")
        r = scan(root)
        j = J(r, baseline={"raw_scope 骨架": {"落地/研报日更.py": 1}})
        row = next(x for x in j["d3"] if x["role"] == "raw_scope 骨架")
        chk("⑦ D3 基线外新文件 ⇒ 红（新增私有副本）",
            j["verdict"] == "FAIL" and row["new_files"], f"new_files={row['new_files']}")

        # ⑧ D3：同文件多抄一份（超基线）⇒ 必红
        w("公告日更", "def _raw_scope(x):\n    pass\n\n\ndef _raw_scope(y):\n    pass\n")
        r = scan(root)
        j = J(r, baseline={"raw_scope 骨架": {"公告日更.py": 1}})
        row = next(x for x in j["d3"] if x["role"] == "raw_scope 骨架")
        chk("⑧ D3 同文件增多（1→2）⇒ 红（棘轮只减不增）",
            j["verdict"] == "FAIL" and row["grown"], f"grown={row['grown']}")

        # ⑨ D3：存量文件消失（收敛）⇒ WARN 提示收紧基线，**不判红**
        w("公告日更", "x = 1\n")
        r = scan(root)
        j = J(r, baseline={"raw_scope 骨架": {"公告日更.py": 2}})
        row = next(x for x in j["d3"] if x["role"] == "raw_scope 骨架")
        chk("⑨ D3 存量减少 ⇒ WARN 提示收紧（不判红）",
            j["verdict"] == "WARN" and row["gone"] == ["公告日更.py"],
            f"判读={j['verdict']} gone={row['gone']} fails={j['fails'][:1]}")

        # ⑩ 语法坏文件 ⇒ 判红（本版比草案严：解析不了 ≠ 干净）
        w("坏文件", "def (\n")
        r = scan(root)
        j = J(r)
        chk("⑩ 语法坏文件 ⇒ FAIL（解析不了 ≠ 干净）",
            j["verdict"] == "FAIL" and len(j["parse_fail"]) == 1, str(j["parse_fail"])[:80])
        (root / "坏文件.py").unlink()

        # ⑪ 扫描根缺失 ⇒ 判红
        r = scan(Path(td) / "不存在的根")
        j = J(r)
        chk("⑪ 扫描根缺失 ⇒ FAIL（判据无法成立）", j["verdict"] == "FAIL", str(j["fails"])[:80])

        # ⑫ 登记表条目缺理由 ⇒ 判红（登记不是"写个键就放行"）
        r = scan(root)
        j = J(r, registry={"任意键": {}})
        chk("⑫ 登记表条目缺 why ⇒ FAIL（登记必须写理由）",
            j["verdict"] == "FAIL" and any("缺理由" in f for f in j["fails"]),
            str(j["fails"])[:80])

        # ⑬ **核心**：旧口径会漏 → 新口径抓住（DEF-20261028-11 的正是这条）
        #   函数名故意叫 `emit`（不在旧白名单里），envelope dict 真的被 print 出去。
        (root / "公告日更.py").unlink()
        w("加密重建样本",
          'import json\n\n\ndef emit(ok, command, data=None):\n'
          '    print(json.dumps({"schema": 1, "ok": ok, "command": command, "data": data or {}}))\n')
        r = scan(root)
        legacy = legacy_env_hits(root)
        j = J(r, probes={"加密重建样本.py": "JSON envelope"})
        row = next(x for x in j["d3"] if x["role"] == "JSON envelope")
        j2 = J(r)                                   # 不登记探针 ⇒ 基线外新文件 ⇒ 红
        chk("⑬ 旧口径会漏（0 处）→ 新口径抓住（1 处）；且不登记就是基线外新副本 ⇒ 红",
            legacy == 0 and row["cur_all"].get("加密重建样本.py") == 1
            and j2["verdict"] == "FAIL" and "加密重建样本.py" in j2["d3"][1]["new_files"],
            f"旧口径={legacy} 新口径={row['cur_all'].get('加密重建样本.py')} "
            f"未登记探针时判读={j2['verdict']}")

        # ⑭ 名字对、没有输出 ⇒ 不命中（防"按名字误报"）
        w("加密重建样本", "def emit_json(d):\n    return d\n")
        r = scan(root)
        j = J(r)
        row = next(x for x in j["d3"] if x["role"] == "JSON envelope")
        chk("⑭ `def emit_json(d): return d` ⇒ 不命中（新口径不是按名字认）",
            not row["cur_all"], f"cur_all={row['cur_all']}")

        # ⑮ 信封 dict 写进临时文件（测试夹具形态）⇒ 仍命中；登记豁免后不判红但**每次报告可见**
        w("夹具样本",
          'import json\n\n\ndef _fixture(path):\n'
          '    path.write_text(json.dumps({"schema": 1, "ok": True}))\n')
        r = scan(root)
        j_hit = J(r, baseline={"JSON envelope": {}})
        j_ex = J(r, baseline={"JSON envelope": {}},
                 exempt={"夹具样本.py": {"why": "自证夹具：只往临时文件写，不是命令出口", "复核": "2026-11-01"}})
        j_bad = J(r, baseline={"JSON envelope": {}}, exempt={"夹具样本.py": {}})
        chk("⑮ 夹具里 dump 信封也命中；登记豁免（带理由）后不判红、缺理由判红",
            j_hit["verdict"] == "FAIL" and j_ex["verdict"] == "PASS" and j_ex["d3_exempt_hit"]
            and j_bad["verdict"] == "FAIL",
            f"未豁免={j_hit['verdict']} 已豁免={j_ex['verdict']} 缺理由={j_bad['verdict']}")

        # ⑯ 注册表口径冲突棘轮：machine=False 却自带 envelope ⇒ 新增判红；登记后放行
        w("夹具样本", 'import json\n\n\ndef main():\n'
                     '    print(json.dumps({"schema": 1, "ok": True}))\n')
        r = scan(root)
        base_env = {"JSON envelope": {"夹具样本.py": 1}}
        ents = {"夹具样本.py": {"entry": "scripts/v2/夹具样本.py", "machine": False}}
        j_new = J(r, baseline=base_env, reg_entries=ents)
        j_rat = J(r, baseline=base_env, reg_entries=ents,
                  machine_false={"夹具样本.py": {"why": "自证存量", "复核": "2026-11-01"}})
        j_true = J(r, baseline=base_env,
                   reg_entries={"夹具样本.py": {"entry": "scripts/v2/夹具样本.py", "machine": True}})
        chk("⑯ machine=False 却有 envelope ⇒ 新增判红；进棘轮后放行；machine=True 只是存量副本",
            j_new["verdict"] == "FAIL" and j_rat["verdict"] == "PASS" and j_true["verdict"] == "PASS"
            and any(x["kind"] == "machine_false_conflict" for x in j_new["d3_registry"])
            and j_rat["d3_registry"][0]["kind"] == "machine_false_ratchet",
            f"新增={j_new['verdict']} 棘轮={j_rat['verdict']} machineTrue={j_true['verdict']}")

        # ⑰ 探针未被看见 ⇒ FAIL（"探针必须被看见"这条自身能红 —— 这就是把探测器改回按函数名认的后果）
        j_missing = J(r, baseline=base_env, probes={"不存在的探针.py": "JSON envelope"})
        chk("⑰ 探针未被看见 ⇒ FAIL（改回按函数名认 ⇒ 门禁当场红，不必等谁记得跑 --self-test）",
            j_missing["verdict"] == "FAIL"
            and j_missing["d3_probes_missing"] == ["不存在的探针.py"],
            f"判读={j_missing['verdict']} missing={j_missing['d3_probes_missing']}")

        # ⑱ 模块级 `--json` 分支（没有函数包装）⇒ 也算"一份实现"（初版"只认函数"的原型会漏 7 处）
        w("夹具样本",
          'import json\nimport sys\n\n\nif "--json" in sys.argv:\n'
          '    print(json.dumps({"schema": 1, "ok": True, "command": "夹具样本"}))\n')
        r = scan(root)
        j = J(r, baseline={"JSON envelope": {}})
        row = next(x for x in j["d3"] if x["role"] == "JSON envelope")
        det = envelope_impls(root)
        chk("⑱ 模块级 `--json` 分支（无函数包装）⇒ 命中并标 `<module>`",
            row["cur_all"].get("夹具样本.py") == 1
            and [x["func"] for x in det] == ["<module>"] and len(det[0]["dict_lines"]) == 1,
            f"cur_all={row['cur_all']} impls={[(x['func'], x['line']) for x in det]}")

        # ⑲ `return <信封>`（先构造、交给调用方打印）也是出口（初版只认输出调用，会漏 量级合理性.py）
        w("夹具样本", 'import json\n\n\ndef run():\n'
                     '    return {"schema": 1, "ok": True, "command": "夹具样本"}\n\n\n'
                     'def main():\n    print(json.dumps(run()))\n')
        r = scan(root)
        det = envelope_impls(root)
        chk("⑲ `return <信封>` 也算出口（构造后由调用方打印）⇒ 命中，且调用方不算第二份",
            [(x["func"], x["line"]) for x in det] == [("run", 4)],
            str([(x["func"], x["line"]) for x in det]))

        # ⑳ **2026-11-07 回归（`日志.py` D3 2→3 的真实现形态）**：基线内既有 helper 被多处**调用**
        #    不算新副本（复用不改份数）；但**再手写一份同构 dict** ⇒ 必须判红。
        #    事故原样：`日志.py::_emit_env` 是既有 helper（1 份）+ `cmd_grep` 的 partial 档（第 2 份），
        #    而 `logs help --json` 又就地 `print(json.dumps({...}))` ⇒ 2→3，门禁 FAIL。
        #    这条把"复用 helper = 不涨"与"手写 = 判红"两半都钉住 —— 只钉后半会退化成 ⑧（1→2）的同义反复。
        _helper = ('import json\n\n\n'
                   'def _emit_env(cmd, ok, data):\n'
                   '    print(json.dumps({"schema": 1, "ok": ok, "command": cmd, "data": data}))\n\n\n'
                   'def cmd_a(argv):\n'
                   '    _emit_env("a", True, {})\n\n\n'
                   'def cmd_b(argv):\n'
                   '    _emit_env("b", True, {})\n')
        w("夹具样本", _helper)
        r = scan(root)
        base_one = {"JSON envelope": {"夹具样本.py": 1}}
        j_reuse = J(r, baseline=base_one)
        row_reuse = next(x for x in j_reuse["d3"] if x["role"] == "JSON envelope")
        w("夹具样本", _helper + '\n\ndef cmd_help(argv):\n'
                              '    print(json.dumps({"schema": 1, "ok": True, "command": "help"}))\n')
        r = scan(root)
        j_hand = J(r, baseline=base_one)
        row_hand = next(x for x in j_hand["d3"] if x["role"] == "JSON envelope")
        chk("⑳ 复用既有 helper ⇒ 不增份数（D3 无新增/无增多）；再手写一份 ⇒ 棘轮判红（1→2，日志.py 事故形态）",
            row_reuse["cur_all"].get("夹具样本.py") == 1
            and not row_reuse["grown"] and not row_reuse["new_files"]
            and j_hand["verdict"] == "FAIL" and row_hand["cur_all"].get("夹具样本.py") == 2
            and row_hand["grown"] == [("夹具样本.py", 1, 2)],
            f"复用后 cur_all={row_reuse['cur_all']} grown={row_reuse['grown']} "
            f"new={row_reuse['new_files']}｜手写后 cur_all={row_hand['cur_all']} "
            f"grown={row_hand['grown']} verdict={j_hand['verdict']}")

    ok = 0
    print(f"【{COMMAND} 自检】临时目录里真跑扫描，{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


# ──────────────────────────────────────────────────────────── CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--check", action="store_true", help="短输出（门禁用）")
    ap.add_argument("--self-test", action="store_true", help="判据自证（20 例）")
    ap.add_argument("--dump-baseline", action="store_true", help="打印 D3 棘轮基线文本（收敛后重铸）")
    ap.add_argument("--root", default=str(BASE), help="扫描根（缺省 scripts\\v2）")
    a = ap.parse_args(argv)

    if a.self_test:
        return _self_test()

    root = Path(a.root)
    res = scan(root)
    # 探针断言只在**仓内扫描根**上生效：`--root` 指向临时目录时探针文件本就不在那里，
    # 硬套会把"沙箱里跑一下"变成恒 FAIL（不静默：报告里会写明"非仓根 ⇒ 探针断言不适用"）。
    inside_repo = _safe_resolve(root) == _safe_resolve(BASE)

    if a.dump_baseline:
        cur = {role: {f: len(v) for f, v in hits.items()
                      if f not in D3_CANONICAL and f not in D3_PROBES
                      and f not in D3_ENVELOPE_EXEMPT}
               for role, hits in res["d3"].items()}
        print("# 由 --dump-baseline 机械生成（存量收敛后重铸；**只许减少**）")
        print("# 口径：`raw_scope 骨架` = 按函数名 · `JSON envelope` = **按行为（AST），与函数名无关**；"
              "已排除 D3_CANONICAL / D3_PROBES / D3_ENVELOPE_EXEMPT")
        print("DUP_BASELINE: dict[str, dict[str, int]] = " + json.dumps(cur, ensure_ascii=False, indent=4))
        diff = _baseline_diff(cur, DUP_BASELINE)
        print("# 与文件内 DUP_BASELINE 的差异：" + ("一致 ✓（逐值可复算）" if not diff else ""))
        for d in diff:
            print("#   " + d)
        return 0

    try:
        j = judge(res, probes=D3_PROBES if inside_repo else {})
    except Exception as e:                                            # noqa: BLE001 —— 未预期崩溃兜底
        print(json.dumps({"schema": SCHEMA, "ok": False, "command": COMMAND,
                          "error": {"code": "error", "message": f"{type(e).__name__}: {e}"}}))
        return 3

    ok = j["verdict"] in ("PASS", "WARN")
    if a.json:
        print(json.dumps({"schema": SCHEMA, "ok": ok, "command": COMMAND, "data": {
            "root": str(root), "files": j["files"], "verdict": j["verdict"],
            "d1": j["d1"], "d2_unregistered": j["d2_unregistered"],
            "d2_registered": j["d2_registered"], "d2_stale": j["d2_stale"],
            "d3": j["d3"], "d3_probes_seen": j["d3_probes_seen"],
            "d3_probes_missing": j["d3_probes_missing"], "d3_exempt_hit": j["d3_exempt_hit"],
            "d3_registry": j["d3_registry"], "parse_fail": j["parse_fail"],
            "probe_assert_applicable": inside_repo,
            "fails": j["fails"], "warns": j["warns"]}}, ensure_ascii=False))
        return 0 if ok else 1

    if a.check:
        d3 = j["d3"]
        tot = sum(r["total"] for r in d3)
        tgt = sum(r["target"] for r in d3)
        red = sum(len(r["gone"]) for r in d3)
        new = sum(len(r["new_files"]) + len(r["grown"]) for r in d3)
        rc_ = _reg_counts(j)
        n_probe = len(j["d3_probes_seen"]) + len(j["d3_probes_missing"])
        print(f"{j['verdict']} {COMMAND}: D1 {len(j['d1'])} · "
              f"D2 未登记 {len(j['d2_unregistered'])}（存量登记 {len(j['d2_registered'])}）· "
              f"D3 新增 {new}（存量 {tot} 份 / 目标 {tgt} / 本轮减 {red}）· "
              f"探针 {len(j['d3_probes_seen'])}/{n_probe}"
              + ("✓" if not j["d3_probes_missing"] else "✗")
              + f" · 注册表新增冲突 {rc_['machine_false_conflict']}"
              f"（棘轮 {rc_['machine_false_ratchet']}）· 解析失败 {len(j['parse_fail'])}"
              + ("" if inside_repo else " · ⚠ --root 非仓根：探针断言不适用"))
        for x in j["fails"]:
            print("  ✗ " + x)
        for x in j["warns"]:
            print("  ⚠ " + x)
        print(f"==> {COMMAND} {j['verdict']}（D1 {len(j['d1'])} · "
              f"D2 未登记 {len(j['d2_unregistered'])}/存量 {len(j['d2_registered'])} · "
              f"D3 新增 {new}/存量 {tot} 份（目标 {tgt}）· 本轮减 {red} · "
              f"探针 {len(j['d3_probes_seen'])}/{n_probe}）")
        return 0 if ok else 1

    print(render(res, j))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
