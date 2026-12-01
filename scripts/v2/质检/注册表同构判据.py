#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""lake 注册表同构判据 —— 门禁域「注册表同构」/「注册表同构（自检）」

（2026-10-18 由架构审查草案 `工作区\架构审查_20261018\队友产出\注册表同构判据_草案.py` 正式化：
 判据逻辑与草案逐位一致，只补 docstring / 退出码说明 / envelope 说明 / 门禁联动段；
 2026-10-19 接线时按草案自己的 `exempt` 机制登记 1 条**跨判据假红**，见 SOURCES 末条。）

## 它解决什么

lake 的注册信息（key → catalog / data / alias / legacy）散在**多处**副本里。
`scripts\v2\质检\健康检查.py:172-232` 只覆盖其中 3 处，且有三条静默面：

  ① **判据自身异常被吞成 WARN**（门禁里 WARN 默认不判红）→ `健康检查.py:231-232` +
     `门禁.py:586`（只看 rc）+ `健康检查.py:323`（rc 只由 fails 决定）；
  ② **`backup.rs::LAKE_DIRS` 只查键是否存在**（`健康检查.py:205-206`，值 `_keys` 解析了却
     从不比对）⇒ 把 `("fin","ducklake_fin")` 改成 `("fin","ducklake_idx")` **今天不红**；
     `main.rs::LAKES` 同样只查键存在（`:207-208`）⇒ 字段写错也不红。**两者已实测复现**；
  ③ **只覆盖 3 处源**，其余副本（`路径.py` / `契约兼容性.py` / 各 apps 的单湖路径常量 /
     15+ 处内联 ATTACH SQL）无判据。

本判据把「源文件 → 解析方式」做成**登记表**，逐键 + 逐字段（目录名/catalog/data/alias/legacy）
与**权威**（`lakedb.py::LAKES`）双向比对；**新副本没登记 ⇒ 红**。

## 设计原则（与三条静默面一一对应）

- **本判据不产出 WARN**：判据自身异常（解析不出、符号找不到、文件缺失、结构变了）**一律 FAIL** ⇒ rc=1。
  非零即红的唯一口径，不给"静默降级"留缝。
- **双向集合相等**：少一个键红、多一个键红（`_cmp_keys` / `_cmp_registry`）。
- **字段级**：目录名 / catalog / data / alias / legacy 逐值比 —— 抓 `fin → ducklake_idx` 这类错。
- **发现器 + 登记表**：扫描固定源码根，凡命中三类形状（见 `DISCOVER` 说明）的 (文件, 符号)
  都必须在登记表里；未登记 ⇒ 红（**防第 9 处副本**）。反向也判：登记为"应被发现"的项若
  发现器看不到 ⇒ 红（**防发现器悄悄缩小覆盖**）。
- **权威自身的不变量**也判：目录名约定 / catalog 文件名 / data 与 catalog 同父 / alias 例外须
  登记 / 在役目录在盘上存在（退役键不查）。
- **消失 ≠ 静默**：`on_absent` 决定"登记的源找不到符号"时是 FAIL 还是附注 ——
  注册表副本类 **FAIL**（覆盖出洞必须人看）；存量硬编码类 **附注**（收敛掉是好事，
  报出即可，但**指错库仍然 FAIL**）。

## 判据联动（门禁域「注册表同构」/「注册表同构（自检）」，2026-10-18 接入）

- **主检查**：`门禁.py::GATES` 的「注册表同构」行（不给附加参数 = 人读报告，rc 0/1）；实测约 1.5s。
- **自检**：同一脚本的「注册表同构（自检）」行（`--self-test`，**22 例**负例/反向控制，
  真在系统临时目录造副本后真跑，实测约 40s）。
  ⚠️ 为什么门禁里**必须两行**（主检查 + 自检）：`门禁可信度.py` 的 **G2 空转档**判据 ——
     同一脚本在 GATES 里**只**以 `--self-test` 出现 ⇒ 报「它守的是『自己不会坏』，不是
     『数据对不对』」；反之，只跑真判据而自检从不执行，就是本仓栽过四次的
     「判据事实上从不执行」（原始层质检自检 / 因子域 --full / 日志自检 / 日更机械自检）。

- 本判据**不产出 WARN**：判据自身异常（解析不出 / 符号找不到 / 文件缺失 / 结构变了）一律 **FAIL**
  （`on_absent=note` 的存量硬编码类除外）—— 「解析不了 ≠ 干净」。
- 与门禁「挂载硬编码收敛」域的关系：那条判**盘符写死的 lake 路径**是否新增，本判据判**注册表副本
  是否与权威一致**；两者都在 `scripts\v2\质检\` 下、都自带白名单，**互不重叠**（本判据对
  「挂载硬编码收敛.py::BASELINE」按 `exempt` 登记 —— 那是**判据自己的**待收敛清单，不是 lake 注册副本）。
- 与门禁「研报域质检」R7 的关系（**2026-11-12 起**）：R7 已不再自带字面量副本，而是**直接复用**
  本判据的 `probe_key("rep", root)`（`reuse_items` 见 `probe_key` docstring）；
  对应那条 `exempt` 登记已**摘除**（源里已无 lake 字面量，留着就成了「登记项已消失」的红）。
  公告 A7 同一天走同一条路（复用 `probe_key("ann", root)`），它此前是**私有副本**、未登记。
  ⇒ 两域的弱口径都升级成**值级**核对（指错库也红），且不再有第二份期望值。

## 用法

    python scripts\v2\质检\注册表同构判据.py                 # 人读报告（rc=0/1）
    python scripts\v2\质检\注册表同构判据.py --json          # envelope schema=1（ASCII 转义）
    python scripts\v2\质检\注册表同构判据.py --self-test     # 负例自证：临时目录造副本，真跑（22 例，约 32s）
    python scripts\v2\质检\注册表同构判据.py --list-sources  # 打印登记表（源 → 解析方式）
    python scripts\v2\质检\注册表同构判据.py --root DIR      # 覆盖项目根（自证/沙箱用）

## 退出码（照 `.agents\docs\CLI接口规范.md`）

    0 = 全绿   1 = 判红（含判据自身异常）   2 = 用法错   3 = 内部错误（未预期崩溃兜底）

只依赖标准库 + 项目内**只读**文件；不连库、不写仓内任何文件（`--self-test` 只写系统临时目录）。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import sys
import tempfile
import time
import warnings
from functools import lru_cache
from pathlib import Path

SCHEMA = 1
COMMAND = "注册表同构判据"
DEFAULT_ROOT = Path(r"E:\A-data")

# ---------------------------------------------------------------- 权威与约定
AUTH_REL = "scripts/v2/lakedb.py"          # 权威正本（Python 挂载层）
AUTH_SYMBOL = "LAKES"
#: 注册但**已退役**的 key（`bt`：2026-09-29 目录已删、注册项暂留）。
#: 减集类副本（只列在役）按"权威 - RETIRED"比 ⇒ 这里改一个字符就是一次显式契约变更。
RETIRED_KEYS = frozenset({"bt"})
#: 权威里 alias ≠ key 的**已声明例外**（改这里 = 宣告契约变更）
ALIAS_EXCEPTIONS = {"pools": "pool"}
#: 目录名约定的**单一来源** = `scripts/v2/路径.py::LAKE_DIR_OVERRIDE`（键 → 非约定目录名）。
#:
#: 🔴 为什么不再硬编码 `ducklake_<key>`（2026-10-28 P4 加密换库实测）：`crypto` 切到
#: `ducklake_crypto_v2`（旧库改名 `ducklake_crypto_old_20261028` 只读保留）后，本判据里
#: 4 处硬编码约定把**健康状态**判红（自证 14/19，例15/16 反向控制连带红）。
#: ⇒ 约定改成**从 `路径.py` 读**（沙箱内读沙箱那份，保持"文本解析、不 import"的设计）；
#: 解析不出 ⇒ JudgeError（fail-closed，不许降级成"跳过"）。
#: ⚠️ **不是放宽**：不变量变成「权威 own 目录 == `路径.py` 的声明」（更强 —— 那里是唯一来源），
#: 并新增两条自证：改 `路径.py` 不跟 `lakedb` ⇒ 红；改 `lakedb` 不跟 `路径.py` ⇒ 红。
PATHS_REL = "scripts/v2/路径.py"
PATHS_DERIVE_SYMBOL = "lake_dir"
LAKE_KEY_VOCAB = frozenset({"biz", "fin", "idx", "pools", "ind", "crypto",
                            "ann", "rep", "fut", "bt"})
#: 登记表里 kind=exempt 的上限：例外清单膨胀即红（防"登记表变垃圾桶"）
MAX_EXEMPT = 8

# ---------------------------------------------------------------- 约定（单一来源 = 路径.py）
_DIRNAME_CACHE: dict[tuple[str, str], str] = {}


def lake_dir_name(key: str, root: Path) -> str:
    """`key` → 期望的 lake 目录名（**从 `root/scripts/v2/路径.py::lake_dir` 求值**，不 import）。

    🔴 为什么不再硬编码 `ducklake_<key>`（2026-10-28 P4 加密换库实测）：`crypto` 切到
    `ducklake_crypto_v2` 后，本判据里 4 处硬编码约定把**健康状态**判红。现约定 = 求值
    `路径.py::lake_dir("crypto")` 的目录名 ⇒ **路径.py 是唯一来源**，`lakedb`/`main.rs`/`backup.rs`
    等副本必须与它一致（比原来更严：原来只对"命名公式"，现在对"声明值"）。
    求值失败 ⇒ `JudgeError`（fail-closed，不许降级成跳过）。
    """
    k = (str(root), key)
    if k in _DIRNAME_CACHE:
        return _DIRNAME_CACHE[k]
    text = read_src(root / PATHS_REL)
    if text is None:
        raise JudgeError(f"约定源不存在：{PATHS_REL}（目录名约定的单一来源读不到）")
    got = parse_py_derivation(text, "lake_dir", [key], root)
    name = _dirname(got[key])
    _DIRNAME_CACHE[k] = name
    return name


# ---------------------------------------------------------------- 正则
#: 反斜杠用 chr(92) 拼，避免本文件在复制/传输/编辑环节被吃掉一个反斜杠（实测踩过）
_BS = chr(92)
_SEP = "[" + "/" + _BS + _BS + "]"                      # 正则字符类：斜杠或反斜杠
#: 从任意字符串里抽出"全限定 lake 路径"（含可选 `ducklake:sqlite:` 前缀）
RE_LAKE_PATH = re.compile(
    "(?:ducklake:sqlite:)?E:" + _SEP + "A-data" + _SEP + "ducklake(?:[a-z0-9_]*)?"
    "(?:" + _SEP + "(?:catalog\\.db|data))?", re.I)
RE_ATTACH = re.compile(r"^ducklake:sqlite:", re.I)
RE_BARE_DIR = re.compile(r"^ducklake(?:_[a-z0-9]+)*$", re.I)  # 多段：ducklake_crypto_v2
RE_TAIL = re.compile(r"^(?:catalog\.db|data)$", re.I)
RE_RS_DECL = re.compile(r"(?m)^[ \t]*(?:pub(?:\([^)]*\))?\s+)?(?:const|static)\s+([A-Z_0-9]+)\s*:")
_RE_FILEISH = re.compile(r"\.(db|duckdb|sqlite|parquet|json|txt|local)$", re.I)

#: 自证夹具用：**拼**一条盘符写死的 lake 路径（源码里不许出现可被扫到的字面量）。
#:
#: 🔴 为什么是拼串而不是字面量（2026-10-19 接线时跨判据假红实测）：门禁「挂载硬编码收敛」域
#: 按 AST 字符串常量扫全仓（`scripts\` + `apps\`）里 `[A-Za-z]:[\\/]A-data[\\/]ducklake\w*` 的
#: **字面量**；本判据的自证夹具原先直接写全路径 ⇒ 被那条判据计成 8 处"新增硬编码挂载"。
#: 同族先例：`挂载硬编码收敛.py::mask()`（盘符 → `<DRV>`）、`健康检查.py:223` 的拆串注释。
def _F(dirname: str, tail: str = "catalog.db") -> str:
    return "E" + ":" + "/A-data/" + dirname + (("/" + tail) if tail else "")


# ---------------------------------------------------------------- 发现器范围
#: 扫描根（相对项目根）。新增源码根 = 改这里（显式一行）。
DISCOVER_ROOTS = (
    "scripts/v2",
    "scripts/md_tools/src",
    "apps/sim_train",
    "apps/strategy",
    "apps/sim_train_rs/src",
    "apps/strategy_rs/src",
    "crates",
)
#: 这些路径片段下的文件不扫（数据/产物/构建目录，不是源码）
SKIP_PATH_PARTS = ("/data/", "/target/", "__pycache__", "/.git/", "/.venv/")

#: 发现器三种命中形状（写进登记表的 `discover` 字段）
DISCOVER_DOC = {
    "D1": "字面量里含**全限定 lake 路径**（`[ducklake:sqlite:]E:[/\\]A-data[/\\]ducklake…`）",
    "D2": "裸目录字面量（∈ 权威目录集）**且** 同符号内有 `catalog.db`/`data` 尾巴或 `ducklake_` 模板"
          " —— 拼装式路径常量",
    "D3": "≥3 个不同裸目录字面量（至少 1 个 ∈ 权威目录集）—— 目录清单式枚举",
    "none": "发现器原理上看不到（键集枚举 / 非湖产物常量）：**已知覆盖边界**，见 docs",
}


# ================================================================ 登记表
# kind 语义
#   py_lakes_dict : Python 模块级 dict `{key: Lake(key, catalog, data, alias, legacy)}`（权威形态）
#   rs_lakes_spec : Rust `const LAKES: &[LakeSpec] = &[ LakeSpec{key,catalog,data,alias,legacy} ]`
#   rs_key_dirs   : Rust `const LAKE_DIRS: &[(&str,&str)] = &[("fin","ducklake_fin")]`
#   py_key_tuple  : Python 只列 key 的元组/集合
#   py_derivation : 目录由函数推导 ⇒ **真求值**核对（非文本断言）
#   path_const    : 单湖路径常量 / 内联 SQL 里的湖路径，绑定某 lake key
#   dir_enum_const: 目录清单枚举（子集核对 + 完整性附注/判红）
#   nonlake_const : 非 lake 产物目录常量（值级核对：改目录名即红）
#   exempt        : 命中发现器但**不是**注册副本（必填 why；上限 MAX_EXEMPT）
#
# 每条字段
#   rel/symbol  仓内相对路径（posix）/ 常量名或函数名
#   kind        见上
#   role        报告用分类：authority|registry|path_const|legacy_hardcode|dir_enum|nonlake|exempt
#   keys        "with_retired"（= 权威全集）| "active_only"（= 权威 - RETIRED）
#   fields      该源**声明了**的字段（只比它声明的）
#   bind/expect path_const: 绑定 key + 期望字段 `dir`|`catalog`|`data`
#   subset       dir_enum: 目录字面量必须是权威目录（判红）
#   complete     dir_enum: 在役目录必须都在（"fail" 判红 / "note" 只报）
#   discover     D1|D2|D3|none（见 DISCOVER_DOC）；非 none 的项若发现器看不到 ⇒ 红
#   on_absent    "fail"（默认，注册表副本类）| "note"（存量硬编码类：收敛掉是好事）
#   required     False = 可选源（文件可不存在；存在则必须对）
#   why          为什么它在登记表里（人读；也是 review 的抓手）
SOURCES: list[dict] = [
    # ---------------------------------------------------------- 权威
    dict(rel=AUTH_REL, symbol=AUTH_SYMBOL, kind="py_lakes_dict", role="authority",
         keys="with_retired", fields=("dir", "catalog", "data", "alias", "legacy"),
         discover="D3", why="权威正本：其余全部副本向它对齐"),
    # ---------------------------------------------------------- 注册表副本
    dict(rel="scripts/md_tools/src/main.rs", symbol="LAKES", kind="rs_lakes_spec",
         role="registry", keys="with_retired",
         fields=("dir", "catalog", "data", "alias", "legacy"), discover="D1",
         why="Rust 引擎挂载注册表（缺键=挂载即失败；**字段错=静默读错库**）"),
    dict(rel="scripts/md_tools/src/backup.rs", symbol="LAKE_DIRS", kind="rs_key_dirs",
         role="registry", keys="with_retired", fields=("dir",), discover="D3",
         why="备份纳入范围正本（已踩：只查键存在 ⇒ **目录写错不红**）"),
    dict(rel="scripts/v2/路径.py", symbol="LAKE_KEYS", kind="py_key_tuple",
         role="registry", keys="active_only", fields=(), discover="none",
         why="共享层路径常量（在役 9 个；`bt` 不在内是**故意的**）"),
    dict(rel="scripts/v2/路径.py", symbol="lake_dir", kind="py_derivation",
         role="registry", keys="active_only", fields=("dir",), discover="D2",
         why="`biz`→`ducklake`、其余 `ducklake_<key>` 的推导式，**真求值**核对"),
    dict(rel="scripts/v2/质检/契约兼容性.py", symbol="FROZEN_LAKE_KEYS", kind="py_key_tuple",
         role="registry", keys="with_retired", fields=(), discover="none",
         why="契约冻结清单（可加不可减；含 `bt`）"),
    # ---------------------------------------------------------- 单湖路径常量（Rust）
    # 🔴 2026-11-12（DEF-20261110-68 DSN 收敛后合并收口）：`main.rs` 的 `DUCKLAKE_ATTACH` /
    #    `DUCKLAKE_DATA` 两个写死盘符的常量**已不存在** —— `LakeSpec` 只存 `dir`，
    #    DSN/DATA 由 `LakeSpec::catalog()` / `data()` 从 `paths::lake_root()` 现拼。
    #    登记项随之摘除（按 on_absent=note 的约定"收敛掉就摘表"）；新的覆盖形态是
    #    上面 `LAKES` 那条 `rs_lakes_spec` 的 `dir` 字段级核对 + 下面 `biz_attach` 的派生核对。
    # 🔴 2026-11-11（DEF-20261110-42）：原 `IND_LAKE_DIR` **常量**改成运行期派生函数
    #    （`ind_lake_dir()` → `ind_lake_dir_from(&paths::lake_root())`），因为它要跟
    #    `ADATA_LAKE_ROOT` 重定基。⇒ 登记项跟着换 kind（`rs_derivation`），
    #    `discover=none`：D1 只扫 `const/static`，函数形态由本 kind 自证（不是漏登记）。
    dict(rel="scripts/md_tools/src/ind.rs", symbol="ind_lake_dir", kind="rs_derivation",
         role="path_const", bind="ind", expect="dir", discover="none",
         why="`build-ind --out` 的 fail-closed 白名单源（指错=校验失效）；常量→运行期派生后同义"),
    # 2026-11-12（DSN 收敛后合并收口）：`market.rs` 的 `DUCKLAKE_ATTACH`/`DUCKLAKE_DATA`
    # 两个写死盘符常量已不存在 ⇒ 换形态登记：目录名字面量 + 派生函数（写死盘符即红）。
    # ⚠️ 已知边界（本轮登记时实测，**不是放宽**）：裸目录名常量（`"ducklake"`，无 `ducklake_`
    #    前缀、无 `/`、无 `.db`）**发现器看不见**（D1 只认全限定路径；D2 要 `ducklake_` 或尾缀；
    #    D3 要 ≥3 个目录）⇒ 这三条用 `discover="none"`，由 `path_const` 的**值级核对**兜住
    #    （改错目录仍红；符号被删/改名 ⇒ 判据异常 ⇒ 红，不降级）。发现器覆盖洞记在报告 §未验证。
    dict(rel="apps/sim_train_rs/src/market.rs", symbol="BIZ_LAKE_DIR", kind="path_const",
         role="path_const", bind="biz", expect="dir", discover="none",
         why="sim_train_rs 只读行情层：业务层目录名（收敛后唯一的 lake 字面量）"),
    dict(rel="apps/sim_train_rs/src/market.rs", symbol="biz_attach", kind="rs_derivation",
         role="path_const", bind="biz", expect="catalog", discover="none",
         why="业务层 DSN 由 `lake_root()` 现拼（写死盘符 ⇒ 红）"),
    # `biz_data()` 的目录名走 `BIZ_LAKE_DIR` 常量引用（函数体里没有目录字面量）⇒ 由上面那条
    # 值级核对覆盖；此处不再单列（单列会被 `rs_derivation` 的"函数族含目录名"判红，属误报）。
    # 2026-11-12（DSN 收敛后合并收口）：`pool.rs` 的 `DEFAULT_DB`/`BIZ_ATTACH`/`BIZ_DATA`
    # 三个写死盘符常量已不存在 ⇒ 换形态登记（目录名字面量；DSN 走 `paths::lake_catalog`）。
    dict(rel="apps/strategy_rs/src/pool.rs", symbol="POOL_LAKE_DIR", kind="path_const",
         role="path_const", bind="pools", expect="dir", discover="none",
         why="池库缺省目录名（db=目录；收敛后唯一的 pools 字面量；裸目录名不在发现器覆盖内）"),
    dict(rel="apps/strategy_rs/src/pool.rs", symbol="BIZ_LAKE_DIR", kind="path_const",
         role="path_const", bind="biz", expect="dir", discover="none",
         why="池库挂业务层做校验：业务层目录名（裸目录名不在发现器覆盖内，值级核对兜住）"),
    dict(rel="apps/strategy_rs/src/pool.rs", symbol="USAGE", kind="path_const",
         role="path_const", bind="pools", expect="dir", discover="D1", on_absent="note",
         why="usage 文本里的池库目录（**文档不许说谎**；改目录即红）"),
    # ---------------------------------------------------------- 单湖路径常量（Python）
    dict(rel="apps/strategy/tests/test_manage_anchor_failclosed.py", symbol="CRYPTO_CATALOG",
         kind="path_const", role="path_const", bind="crypto", expect="dir", discover="D2",
         why="锚点 fail-closed 回归要**真库**判据（DEF-20261022-11/-12）；路径由 parents[3] 推导，"
             "登记后本判据会核对它仍指向 crypto 的 catalog.db（登记 ≠ 放过）"),
    dict(rel="scripts/v2/期货规则.py", symbol="LAKE_CATALOG", kind="path_const",
         role="path_const", bind="fut", expect="dir", discover="D2",
         why="`ROOT / \"ducklake_fut\" / \"catalog.db\"` 拼装式 ⇒ 值级只到**目录**粒度"),
    dict(rel="scripts/v2/落地/财务时点事件落地.py", symbol="LAKE_CATALOG", kind="path_const",
         role="path_const", bind="biz", expect="catalog", discover="D1", why="PIT 事件落地写业务层"),
    dict(rel="scripts/v2/落地/财务时点事件落地.py", symbol="LAKE_DATA", kind="path_const",
         role="path_const", bind="biz", expect="data", discover="D1", why="PIT 事件落地写业务层"),
    # 2026-11-12（DSN 收敛后合并收口）：`t5_业务层.py` / `t6_指标库.py` 的
    # `LAKE_ATTACH` / `LAKE_DATA` 局部常量已删除，改走 `_common.lake_attach` 统一挂载层
    # ⇒ 登记项摘除（收敛掉就摘表）。若将来它们自己再写死路径，D1 发现器会当场报未登记。
    dict(rel="scripts/v2/质检/性能验收.py", symbol="_lake_root", kind="path_const",
         role="path_const", bind="biz", expect="dir", discover="D1", why="性能验收扫 lake 目录"),
    dict(rel="scripts/v2/质检/新池脚手架.py", symbol="DEFAULT_DB", kind="path_const",
         role="path_const", bind="pools", expect="dir", discover="D1", why="新池脚手架建库目录"),
    dict(rel="apps/sim_train/config.py", symbol="LAKE_ATTACH", kind="path_const",
         role="path_const", bind="biz", expect="catalog", discover="D1", why="sim_train 配置"),
    dict(rel="apps/sim_train/config.py", symbol="LAKE_DATA", kind="path_const",
         role="path_const", bind="biz", expect="data", discover="D1", why="sim_train 配置"),
    dict(rel="apps/sim_train/config.py", symbol="DB_IND", kind="path_const",
         role="path_const", bind="ind", expect="dir", discover="D1", why="sim_train 指标库（env 可覆盖）"),
    dict(rel="apps/strategy/dblink.py", symbol="LAKE_CATALOG", kind="path_const",
         role="path_const", bind="biz", expect="catalog", discover="D1", why="策略层直连通道"),
    dict(rel="apps/strategy/dblink.py", symbol="LAKE_DATA", kind="path_const",
         role="path_const", bind="biz", expect="data", discover="D1", why="策略层直连通道"),
    dict(rel="apps/strategy/reports.py", symbol="INDEX_DB", kind="path_const",
         role="path_const", bind="idx", expect="dir", discover="D1", why="报告层读指数库"),
    # ---------------------------------------------------------- 可选源：策略层测试
    dict(rel="apps/strategy/tests/test_ashare_costs.py", symbol="BIZ", kind="path_const",
         role="path_const", bind="biz", expect="catalog", discover="D1", required=False,
         why="对拍测试（可选源）"),
    dict(rel="apps/strategy/tests/test_ashare_xcheck.py", symbol="BIZ", kind="path_const",
         role="path_const", bind="biz", expect="catalog", discover="D1", required=False,
         why="对拍测试（可选源）"),
    dict(rel="apps/strategy/tests/test_crypto.py", symbol="CRYPTO_CATALOG", kind="path_const",
         role="path_const", bind="crypto", expect="catalog", discover="D1", required=False,
         why="对拍测试（可选源）"),
    dict(rel="apps/strategy/tests/test_crypto_manage.py", symbol="CRYPTO_CATALOG", kind="path_const",
         role="path_const", bind="crypto", expect="catalog", discover="D1", required=False,
         why="对拍测试（可选源）"),
    dict(rel="apps/strategy/tests/test_fut.py", symbol="FUT_CATALOG", kind="path_const",
         role="path_const", bind="fut", expect="catalog", discover="D1", required=False,
         why="对拍测试（可选源）"),
    dict(rel="apps/strategy/tests/test_universe_crypto_symbols.py", symbol="CRYPTO_CATALOG",
         kind="path_const", role="path_const", bind="crypto", expect="catalog", discover="D1",
         required=False, why="对拍测试（可选源）"),
    dict(rel="apps/strategy/tests/test_crypto_xcheck.py", symbol="main", kind="path_const",
         role="path_const", bind="crypto", expect="catalog", discover="D1", required=False,
         why="对拍测试（可选源）"),
    # ---------------------------------------------------------- 存量硬编码（内联 ATTACH / 局部常量）
    # 说明：健康检查.py 只把这批**计数**（>15 才 WARN）；本判据把它逐处**值级核对** ——
    # 指错库即红；哪天收敛进统一挂载层，符号/字面量消失 ⇒ 附注（不阻拦好事）。
    # (rel, symbol, bind_key)
    *[dict(rel=r, symbol=s, kind="path_const", role="legacy_hardcode", bind=k, expect="dir",
           discover="D1", on_absent="note",
           why="硬编码存量（值级核对；收敛掉即自动降为附注）")
      for r, s, k in [
          ("scripts/v2/落地/中证成分区间重建.py", "delist_dates", "biz"),
          ("scripts/v2/落地/中证成分区间重建.py", "bare_to_ts_map", "biz"),
          ("scripts/v2/落地/分钟腾讯日更.py", "universe", "biz"),
          ("scripts/v2/落地/复权因子xdxr.py", "universe_all", "biz"),
          ("scripts/v2/落地/复权因子落地.py", "all_codes", "biz"),
          ("scripts/v2/落地/日切片落地.py", "all_codes", "biz"),
          ("scripts/v2/落地/派生频率落地.py", "main", "biz"),
          ("scripts/v2/落地/财务数据落地.py", "all_codes", "biz"),
          # 2026-10-26 摘除（DEF-20261026-39）：`register_views` 已改成委托
          # `落地\财务视图重铸.py`（走 `lakedb.lake_attach` 统一挂载），子树里不再有
          # lake 路径字面量 —— 判据的 on_absent=note 明确要求"收敛掉就摘表"。
          # 重铸入口的等价登记改在 `落地/财务视图重铸.py::_con`（若将来它自己写死路径，D1 会当场抓到）。
          ("scripts/v2/质检/t4_因子表.py", "src_codes_from_universe", "biz"),
          ("scripts/v2/质检/健康检查.py", "main", "biz"),
          ("scripts/v2/质检/缺口归因.py", "main", "biz"),
          # 2026-11-11 摘除（缺陷单 B2 收口）：`snapshot.py` 归档进 `apps/strategy/_retired/`
          # 后，`_connect_biz` 已改走 `dblink.attach_biz`（统一挂载层）——子树里不再有
          # lake 路径字面量，按 on_absent=note 的约定"收敛掉就摘表"。
          ("apps/strategy/tests/run_tests.py", "test_perf_single", "biz"),
          ("apps/strategy/tests/run_tests.py", "test_perf_full_market", "biz"),
      ]],
    # ---------------------------------------------------------- 目录清单枚举
    dict(rel="scripts/md_tools/src/backup.rs", symbol="EXCLUDE_PREFIXES", kind="dir_enum_const",
         role="dir_enum", subset=True, complete="fail", discover="D3",
         why="备份**排除**前缀表（2026-10-17 老板令：业务层不进任何档）——"
             "新增 lake 必须同步进此表，否则新库会被静默纳入快照"),
    dict(rel="scripts/v2/质检/跨盘一致性.py", symbol="check_corruption", kind="dir_enum_const",
         role="dir_enum", subset=True, complete="note", discover="D3",
         why="局部 NONSRC 元组（跨盘体检排除运行时/产物目录）——**只判子集**，"
             "完整性按附注报出（未含 ann/rep/fut/bt，可能是漏登记，也可能是故意）"),
    # ---------------------------------------------------------- 非湖产物常量
    dict(rel="scripts/md_tools/src/rep.rs", symbol="REP_SUM_DIR", kind="nonlake_const",
         role="nonlake", expect="rep_sum", discover="none",
         why="研报汇总**产物目录**（不含任何 ducklake 路径 ⇒ 审计把它算作湖注册副本是**误计**；"
             "仍做值级核对：改目录名即红）"),
    # ---------------------------------------------------------- 命中但不是注册副本
    # ⚠️ 2026-11-12（gate-reds-1112）：原先这里有一条
    #   dict(rel="scripts/v2/质检/研报质检.py", symbol="r7_registry", kind="exempt", discover="D2", ...)
    # 把 R7 的**私有字面量副本**登记成"弱口径重复"。R7 已改为复用本判据的 `probe_key()`（源里不再有
    # lake 字面量）⇒ 该登记项**已消失**，按判据自己的文案「请从登记表摘掉」摘除（未放宽任何阈值：
    # 摘掉的是"不再存在的源"，而 R7 本身从严——字符串存在性 → 值级）。
    dict(rel="scripts/v2/质检/跨盘一致性.py", symbol="known_reason", kind="exempt",
         role="exempt", discover="D2",
         why="对**相对路径**的形状谓词（`startswith('ducklake') and endswith('catalog.db')`），"
             "决定「哪个文件的尺寸差异可豁免」；不是注册副本，无值可比"),
    dict(rel="scripts/v2/质检/挂载硬编码收敛.py", symbol="BASELINE", kind="exempt",
         role="exempt", discover="D3",
         why="门禁「挂载硬编码收敛」域**自己的存量白名单**（40 条掩码后的硬编码挂载站点，"
             "形态 `<DRV>/A-data/ducklake_*`）。它不是 lake 注册副本：值不是「键→catalog/data」"
             "的映射，而是「**该收敛的站点**」的指认清单 ⇒ 本判据的值级比对对它无意义。"
             "2026-10-19 该脚本上树后本判据首跑即报 DISC.UNREGISTERED（裸目录字面量命中 D3）"
             "—— 属**跨判据假红**，按草案自己的 exempt 机制登记（带理由，受 MAX_EXEMPT 上限约束）。"),
]


# ================================================================ 基础设施
class JudgeError(Exception):
    """判据自身异常：解析不出 / 符号找不到 / 结构变了 —— **一律判红**，不降级成 WARN。"""


def read_src(p: Path) -> str:
    """读源码：`utf-8-sig` 吃 BOM（仓内有带 BOM 的 .py，实测 `跨盘一致性.py`）。"""
    return p.read_text(encoding="utf-8-sig", errors="replace")


def py_parse(text: str) -> ast.AST:
    """ast.parse + 吞掉仓内既有的 SyntaxWarning（与本判据无关的转义告警）。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(text)


def _norm(p: str) -> str:
    """路径归一：反斜杠→斜杠、去尾斜杠、小写（Windows 不区分大小写）。"""
    return str(p).replace(_BS, "/").rstrip("/").lower()


def _strip_attach(s: str) -> str:
    m = RE_ATTACH.match(s)
    return s[m.end():] if m else s


def _dirname(s: str) -> str:
    """取"这条路径指向的目录名"：末段是文件/`data` 就取父目录末段，否则取末段。

    `E:/A-data/ducklake_fin/catalog.db` → `ducklake_fin`
    `E:/A-data/ducklake/data`           → `ducklake`
    `E:/A-data/ducklake_ind`            → `ducklake_ind`
    """
    n = _norm(s)
    last = n.rsplit("/", 1)[-1]
    if (_RE_FILEISH.search(last) or RE_TAIL.match(last)) and "/" in n:
        return n.rsplit("/", 1)[0].rsplit("/", 1)[-1]
    return last


def extract_lake_paths(value: str) -> list[str]:
    """从任意字符串里抽出全限定 lake 路径（内联 SQL / 文档串 / 纯路径都适用）。"""
    return sorted({m.rstrip("/" + _BS) for m in RE_LAKE_PATH.findall(value)})


class Finding:
    __slots__ = ("code", "level", "message")

    def __init__(self, code: str, level: str, message: str):
        self.code, self.level, self.message = code, level, message

    def as_dict(self) -> dict:
        return {"code": self.code, "level": self.level, "message": self.message}


class Checker:
    def __init__(self, root: Path):
        self.root = root
        self.findings: list[Finding] = []
        self._cache: dict[str, str] = {}
        self._missing: set[str] = set()
        self.n_checks = 0

    def text(self, rel: str) -> str | None:
        if rel in self._cache:
            return self._cache[rel]
        if rel in self._missing:
            return None
        p = self.root / rel
        try:
            t = read_src(p)
        except OSError:
            t = None
        if t is None:
            self._missing.add(rel)
        else:
            self._cache[rel] = t
        return t

    def ok(self, code: str, message: str) -> None:
        self.n_checks += 1
        self.findings.append(Finding(code, "OK", message))

    def fail(self, code: str, message: str) -> None:
        self.n_checks += 1
        self.findings.append(Finding(code, "FAIL", message))

    def note(self, code: str, message: str) -> None:
        self.n_checks += 1
        self.findings.append(Finding(code, "NOTE", message))

    def compare(self, code: str, ok: bool, message: str) -> None:
        (self.ok if ok else self.fail)(code, message)


# ================================================================ 解析器
#: 解析缓存（2026-12-01，`DEF-20261201-09` 提速）：`py_module_literals` / `rs_scan_units` 都是
#: **只依赖入参文本的纯函数**（调用方只 `.get()`/迭代，从不改返回值）⇒ 按源码文本做键缓存是安全的。
#: 为什么需要：`--self-test` 22 例各自在临时副本上跑 `run()`，每例 `discover()` 都要把 **138 个
#: 含 `ducklake` 的文件**重新 AST 解析一遍（实测单次 run 9.7s 里 8.2s 花在这里）；而 22 例之间
#: 除被改的那 1 个文件外**文本完全相同** ⇒ 缓存后每例只剩 1 次真解析。判据逻辑/用例数一行未改。
@lru_cache(maxsize=512)
def py_module_literals(text: str) -> dict[str, list[str]]:
    """模块级常量/函数里的**字符串字面量**（docstring 不算；注释天然不算）。

    返回 {符号: [字面量...]}；符号 = 模块级赋值名 / 顶层函数名 / 类名。
    """
    tree = py_parse(text)
    out: dict[str, list[str]] = {}

    def collect(stmts: list[ast.stmt], skip_doc: bool) -> list[str]:
        vals: list[str] = []
        for i, st in enumerate(stmts):
            if skip_doc and i == 0 and isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) \
                    and isinstance(st.value.value, str):
                continue                                    # docstring
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue                                    # 嵌套定义归它自己
            for sub in ast.walk(st):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    vals.append(sub.value)
        return vals

    for st in tree.body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[st.name] = collect(st.body, skip_doc=True)
        elif isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            out[st.targets[0].id] = collect([st], skip_doc=False)
        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.value is not None:
            out[st.target.id] = collect([st], skip_doc=False)
        elif isinstance(st, ast.If):                        # `if TYPE_CHECKING:` 之类容器
            for sub in st.body:
                if isinstance(sub, ast.Assign) and sub.targets and isinstance(sub.targets[0], ast.Name):
                    out[sub.targets[0].id] = collect([sub], skip_doc=False)
    return out


@lru_cache(maxsize=512)
def rs_scan_units(text: str) -> dict[str, tuple[str, list[str]]]:
    """Rust 顶层 const/static → {名: (表达式源码, [字符串字面量...])}（注释/字符串里的括号不误判）。

    ⚠️ 纯函数（只依赖 `text`），已按文本缓存；判据语义不变。
    """
    out: dict[str, tuple[str, list[str]]] = {}
    for m in RE_RS_DECL.finditer(text):
        eq = text.find("=", m.end())
        if eq < 0:
            continue
        i, depth, lits, start = eq + 1, 0, [], eq + 1
        while i < len(text):
            c = text[i]
            if c == '"':
                j, buf = i + 1, []
                while j < len(text):
                    if text[j] == _BS:
                        buf.append(text[j + 1] if j + 1 < len(text) else "")
                        j += 2
                        continue
                    if text[j] == '"':
                        break
                    buf.append(text[j])
                    j += 1
                lits.append("".join(buf))
                i = j + 1
                continue
            if text.startswith("//", i):
                i = text.find("\n", i)
                if i < 0:
                    break
                continue
            if text.startswith("/*", i):
                i = text.find("*/", i) + 2
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == ";" and depth == 0:
                break
            i += 1
        out[m.group(1)] = (text[start:i], lits)
    return out


def py_eval_path(node: ast.AST, names: dict[str, str]) -> str | None:
    """把 `ROOT / "ducklake_fin" / "catalog.db"`、`Path(r"E:\\A-data\\ducklake")` 求值成字符串。

    🔴 2026-10-23 新增 `or` 分支：实盘容器化后根常量写成
    `ROOT = Path(os.environ.get("ADATA_ROOT") or r"E:\\A-data")`（环境变量优先、字面量兜底），
    静态求值器认不出 `os.environ.get` ⇒ 整个常量算成 None ⇒ 「目录约定」被误判成红。
    语义上 `A or B` 的**静态缺省值就是 B**，取最后一个可求值的分支即可。
    """
    if isinstance(node, ast.Constant):
        return None if node.value is None else str(node.value)
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        a, b = py_eval_path(node.left, names), py_eval_path(node.right, names)
        return None if (a is None or b is None) else a.rstrip("/" + _BS) + "/" + b
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        for v in reversed(node.values):            # `env(...) or "字面量"` ⇒ 取字面量
            r = py_eval_path(v, names)
            if r is not None:
                return r
        return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("Path", "str"):
        return py_eval_path(node.args[0], names) if node.args else None
    # 🔴 2026-10-23：路径常量常写成 `(Path(ROOT) / "ducklake" / "catalog.db").as_posix()`
    #    （实盘容器化后为便于跨平台统一分隔符而加的）。`.as_posix()/.resolve()/.absolute()`
    #    只做**格式/规范化**，不改变指向 ⇒ 求值器直接看链的主体。
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("as_posix", "resolve", "absolute", "expanduser")):
        return py_eval_path(node.func.value, names)
    return None


def py_const_paths(text: str) -> dict[str, str]:
    """模块级"名字 → 路径串"（能求值的），供拼装式常量解析用。"""
    tree = py_parse(text)
    names: dict[str, str] = {}
    for st in tree.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            v = py_eval_path(st.value, names)
            if v is not None:
                names[st.targets[0].id] = v
    # 🔴 2026-10-23：`lakedb.LAKE_ROOT = Path(os.environ.get("ADATA_LAKE_ROOT") or ROOT)` 是
    #    **运行时**求值的（静态求值器认不出 `os.environ.get`）⇒ `LAKE_ROOT / "ducklake_ann"`
    #    会被算成 None，把「目录约定」误判成红。语义上 LAKE_ROOT **缺省就等于 ROOT**
    #    （实盘容器化才把代码根与数据根分开），所以这里做等价绑定 ——
    #    本判据关心的是**目录名约定**（ducklake_ann），不是绝对路径。
    if "LAKE_ROOT" not in names and "ROOT" in names:
        names["LAKE_ROOT"] = names["ROOT"]
    return names


def parse_py_lakes(text: str, symbol: str) -> dict[str, dict]:
    """`{key: Lake(key, catalog, data, alias, legacy)}` → {key: 字段 dict}（ast，不 import）。"""
    tree = py_parse(text)
    names = py_const_paths(text)
    for st in ast.walk(tree):
        if isinstance(st, ast.AnnAssign) and getattr(st.target, "id", "") == symbol:
            out: dict[str, dict] = {}
            for k, v in zip(st.value.keys, st.value.values):
                if not isinstance(v, ast.Call):
                    raise JudgeError(f"{symbol} 的值不是 Lake(...) 调用：{ast.dump(v)[:80]}")
                args = [py_eval_path(a, names) for a in v.args]
                if len(args) != 5:
                    raise JudgeError(f"{symbol}[{k.value}] Lake(...) 参数 {len(args)} 个，期望 5")
                out[k.value] = dict(catalog=args[1], data=args[2], alias=args[3], legacy=args[4])
            if not out:
                raise JudgeError(f"{symbol} 解析出 0 条 —— 结构变了或解析器失效")
            return out
    raise JudgeError(f"没找到 `{symbol}`（AnnAssign）—— 权威源结构变了")


def parse_py_key_tuple(text: str, symbol: str) -> list[str]:
    tree = py_parse(text)
    for st in tree.body:
        tgt = st.targets[0] if isinstance(st, ast.Assign) and st.targets else \
            (st.target if isinstance(st, ast.AnnAssign) else None)
        if isinstance(tgt, ast.Name) and tgt.id == symbol and st.value is not None \
                and isinstance(st.value, (ast.Tuple, ast.List, ast.Set)):
            return [x.value for x in st.value.elts if isinstance(x, ast.Constant)]
    raise JudgeError(f"没找到常量元组/集合 `{symbol}`（结构变了或解析器失效）")


def parse_rs_lake_specs(body: str, consts: dict[str, str]) -> dict[str, dict]:
    """Rust `&[LakeSpec{...}]` → {key: {catalog,data,alias,legacy}}。"""
    out: dict[str, dict] = {}
    for m in re.finditer(r"LakeSpec\s*\{(.*?)\}", body, re.S):
        blk = m.group(1)
        key = re.search(r'key:\s*"([^"]+)"', blk)
        if not key:
            raise JudgeError("LakeSpec 块里没有 key 字段")
        def field(name: str) -> str | None:
            f = re.search(name + r":\s*([^,\n]+)", blk)
            if not f:
                return None
            raw = f.group(1).strip()
            if raw.startswith('"'):
                return raw.strip('"')
            if raw == "None":
                return None
            sm = re.search(r'Some\(\s*"([^"]*)"\s*\)', raw)
            if sm:
                return sm.group(1)
            return consts.get(raw.split("(")[0].strip(), raw)      # 常量引用
        out[key.group(1)] = dict(catalog=field("catalog"), data=field("data"),
                                 alias=(field("alias") or "").strip('"'), legacy=field("legacy"),
                                 dir=field("dir"))
    if not out:
        raise JudgeError("LAKES 里解析出 0 个 LakeSpec —— 结构变了或解析器失效")
    return out


def parse_rs_key_dirs(body: str) -> dict[str, str]:
    """Rust `&[(&str,&str)]` → {key: 目录名}。"""
    out = {k: d for k, d in re.findall(r'\(\s*"([a-z0-9_]+)"\s*,\s*"([^"]+)"\s*\)', body)}
    if not out:
        raise JudgeError("LAKE_DIRS 里解析出 0 对 —— 结构变了或解析器失效")
    return out


def parse_py_derivation(text: str, symbol: str, keys: list[str], root: Path) -> dict[str, str]:
    """真求值 `lake_dir(key)`（纯函数、零副作用）；求不出 ⇒ JudgeError ⇒ 红。"""
    tree = py_parse(text)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == symbol), None)
    if fn is None:
        raise JudgeError(f"没找到函数 `{symbol}`")
    ns: dict = {"Path": Path, "os": os, "ROOT": root}
    try:
        exec(compile(ast.Module(body=[fn], type_ignores=[]), f"<{symbol}>", "exec"), ns)
        return {k: str(ns[symbol](k)) for k in keys}
    except Exception as e:                                          # noqa: BLE001
        raise JudgeError(f"求值 `{symbol}(key)` 失败：{type(e).__name__}: {e}") from None


def symbol_path_candidates(text: str, symbol: str, is_py: bool) -> list[str]:
    """取一个符号"指向的 lake 路径候选"：

    ① 能静态求值就直接用求值结果（拼装式 `ROOT / "ducklake_fut" / "catalog.db"`）；
    ② 否则抽字面量里的全限定路径（内联 SQL / 纯路径串）；
    ③ 再否则退到裸目录字面量（只到目录粒度）。
    """
    if is_py:
        tree = py_parse(text)
        names = py_const_paths(text)
        for st in tree.body:
            tgt = st.targets[0] if isinstance(st, ast.Assign) and st.targets else \
                (st.target if isinstance(st, ast.AnnAssign) else None)
            if isinstance(tgt, ast.Name) and tgt.id == symbol and getattr(st, "value", None) is not None:
                v = py_eval_path(st.value, names)
                if v is not None:
                    return [v]
        lits = py_module_literals(text).get(symbol)
    else:
        units = rs_scan_units(text)
        if symbol not in units:
            raise JudgeError(f"没找到 const/static `{symbol}`")
        lits = units[symbol][1]
    if lits is None:
        raise JudgeError(f"没找到符号 `{symbol}`")
    paths = [q for x in lits for q in extract_lake_paths(x)]
    if paths:
        return sorted(set(paths))
    dirs = sorted({x for x in lits if RE_BARE_DIR.match(x)})
    if dirs:
        return dirs
    raise JudgeError(f"`{symbol}` 子树里没有 lake 路径字面量（被改写/搬走了？）")


# ================================================================ 发现器
def discover(ck: Checker, auth_dirs: set[str]) -> dict[tuple[str, str], str]:
    """扫描源码根：三类形状 → {(rel,symbol): "D1"|"D2"|"D3"}。规则见 DISCOVER_DOC。"""
    found: dict[tuple[str, str], str] = {}
    self_names = {Path(__file__).name, "注册表同构判据.py"}
    for base_rel in DISCOVER_ROOTS:
        base = ck.root / base_rel
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix not in (".py", ".rs"):
                continue
            rel = p.relative_to(ck.root).as_posix()
            if any(part in "/" + rel for part in SKIP_PATH_PARTS) or p.name in self_names:
                continue
            try:
                text = read_src(p)
            except OSError as e:
                raise JudgeError(f"读不了 {rel}：{e}") from None
            if "ducklake" not in text:
                continue        # 廉价预筛（已知边界：`"duck"+"lake"` 拼串式可能被漏，见 docs）
            if p.suffix == ".py":
                try:
                    units = py_module_literals(text)
                except SyntaxError as e:
                    raise JudgeError(f"{rel} 语法解析失败（发现器无法覆盖）：{e}") from None
            else:
                units = {k: v[1] for k, v in rs_scan_units(text).items()}
            for sym, lits in units.items():
                paths = [q for x in lits for q in extract_lake_paths(x)]
                dirs = {x for x in lits if RE_BARE_DIR.match(x)}
                if paths:
                    found[(rel, sym)] = "D1"
                elif len(dirs) >= 3 and (dirs & auth_dirs):
                    found[(rel, sym)] = "D3"          # 目录清单式枚举（强信号，优先）
                elif dirs & auth_dirs and (any(RE_TAIL.match(x) for x in lits)
                                           or "ducklake_" in lits):
                    found[(rel, sym)] = "D2"          # 拼装式/推导式
    return found


# ================================================================ 主判据
def run(root: Path) -> Checker:
    ck = Checker(root)
    reg = {(s["rel"], s["symbol"]): s for s in SOURCES}
    if len(reg) != len(SOURCES):
        ck.fail("REG.DUP", "登记表里有重复的 (rel, symbol) —— 写重了")
    n_exempt = sum(1 for s in SOURCES if s["kind"] == "exempt")
    if n_exempt > MAX_EXEMPT:
        ck.fail("REG.EXEMPT_BLOAT", f"豁免清单 {n_exempt} 条 > 上限 {MAX_EXEMPT} —— 登记表在变垃圾桶")

    # ---------- 0. 权威可解析（判据的根：解析不出即红）
    auth_text = ck.text(AUTH_REL)
    if auth_text is None:
        ck.fail("AUTH.MISSING", f"权威源不存在：{AUTH_REL}（判据无真值可依）")
        return ck
    try:
        auth = parse_py_lakes(auth_text, AUTH_SYMBOL)
    except (JudgeError, SyntaxError) as e:
        ck.fail("AUTH.PARSE", f"权威源解析失败：{e}")
        return ck
    ck.ok("AUTH.PARSE", f"{AUTH_REL}::{AUTH_SYMBOL} 解析出 {len(auth)} 个 lake："
                        f"{'/'.join(sorted(auth))}")
    active = sorted(set(auth) - RETIRED_KEYS)
    auth_dirs = {_dirname(v["catalog"]) for v in auth.values()}

    # ---------- 1. 权威自身不变量
    for k, v in sorted(auth.items()):
        want_dir = lake_dir_name(k, ck.root)
        ck.compare(f"AUTH.DIR[{k}]", _dirname(v["catalog"]) == want_dir,
                   f"权威 {k}.catalog 目录 {_dirname(v['catalog'])!r} == 约定 {want_dir!r}"
                   f"（约定单一来源 = {PATHS_REL}::{PATHS_DERIVE_SYMBOL}）")
        ck.compare(f"AUTH.NAME[{k}]", _norm(v["catalog"]).endswith("/catalog.db"),
                   f"权威 {k}.catalog 文件名 == catalog.db")
        ck.compare(f"AUTH.DATA[{k}]", _norm(v["data"]) == _norm(v["catalog"]).rsplit("/", 1)[0] + "/data",
                   f"权威 {k}.data == <catalog 父目录>/data")
        ck.compare(f"AUTH.ALIAS[{k}]", v["alias"] == k or ALIAS_EXCEPTIONS.get(k) == v["alias"],
                   f"权威 {k}.alias={v['alias']!r} 属已声明口径（key 本身或 ALIAS_EXCEPTIONS）")
    if (root / "ducklake").is_dir():
        for k in active:
            d = root / lake_dir_name(k, ck.root)
            ck.compare(f"AUTH.ON_DISK[{k}]", d.is_dir(), f"在役 lake 目录存在：{d.name}")
    else:
        ck.note("AUTH.ON_DISK", f"根下没有 ducklake/（测试沙箱？）⇒ 跳过在役目录存在性检查：{root}")

    # ---------- 2. 逐源比对
    missing_required, missing_optional = set(), set()
    for s in SOURCES:
        rel, sym = s["rel"], s["symbol"]
        code = f"SRC[{rel}::{sym}]"
        text = ck.text(rel)
        if text is None:
            (missing_required if s.get("required", True) else missing_optional).add(rel)
            continue
        try:
            _check_source(ck, s, text, auth, active)
        except (JudgeError, SyntaxError, KeyError, TypeError, ValueError,
                AttributeError, IndexError) as e:
            if isinstance(e, JudgeError) and s.get("on_absent") == "note":
                ck.note(code + ".ABSENT", f"登记项已消失（存量硬编码收敛掉是好事；请从登记表摘掉）：{e}")
            else:
                ck.fail(code + ".EXC", f"判据异常（**不降级**）：{type(e).__name__}: {e}")
    for rel in sorted(missing_required):
        ck.fail("SRC.MISSING", f"必需源文件不存在：{rel} —— 注册表副本被删/搬走 ⇒ 判据覆盖出洞")
    for rel in sorted(missing_optional):
        ck.note("SRC.OPTIONAL_MISSING", f"可选源不存在（已跳过；存在即必须对）：{rel}")

    # ---------- 3. 发现器 vs 登记表（防第 9 处副本 / 防发现器缩小）
    try:
        found = discover(ck, auth_dirs)
    except JudgeError as e:
        ck.fail("DISC.EXC", f"发现器自身失败（**不降级**）：{e}")
        found = {}
    for (rel, sym), how in sorted(found.items()):
        if (rel, sym) not in reg:
            ck.fail("DISC.UNREGISTERED",
                    f"未登记的 lake 注册副本/路径常量：{rel}::{sym}（命中 {how}）"
                    f" ⇒ 要么登记进 SOURCES，要么改用统一挂载层"
                    f"（Python: `lakedb.lake_attach`；Rust: `main.rs::LAKES`）")
    for s in SOURCES:
        want = s.get("discover", "none")
        if want == "none":
            continue
        if (s["rel"], s["symbol"]) not in found:
            msg = (f"登记的源（discover={want}）在发现器里看不到：{s['rel']}::{s['symbol']}"
                   f" ⇒ 这是**发现器覆盖有洞**，不是「没问题」")
            if s.get("on_absent") == "note":
                ck.note("DISC.SOURCE_GONE", msg + "（已按 on_absent=note 处理：疑似收敛掉，请核对并摘表）")
            else:
                ck.fail("DISC.NOT_FOUND", msg)
        elif found[(s["rel"], s["symbol"])] != want:
            ck.note("DISC.KIND_MOVED",
                    f"{s['rel']}::{s['symbol']} 命中形状从 {want} 变为 {found[(s['rel'], s['symbol'])]}"
                    f"（覆盖强度可能变了，确认后更新登记表）")
    counts = {}
    for s in SOURCES:
        counts[s["role"]] = counts.get(s["role"], 0) + 1
    ck.ok("DISC.SUMMARY", f"发现器命中 {len(found)} 处 / 登记表 {len(SOURCES)} 条"
                          f"（{' '.join(f'{k}={v}' for k, v in sorted(counts.items()))}）")
    return ck


def _check_source(ck: Checker, s: dict, text: str, auth: dict, active: list[str]) -> None:
    rel, sym, kind = s["rel"], s["symbol"], s["kind"]
    code = f"SRC[{rel}::{sym}]"

    if kind == "path_const":
        cands = symbol_path_candidates(text, sym, rel.endswith(".py"))
        key, expect = s["bind"], s["expect"]
        want_dir = _dirname(auth[key]["catalog"])
        for c in cands:
            if expect == "dir":
                got, want = _dirname(c), want_dir
            else:
                got, want = _norm(_strip_attach(c)), _norm(auth[key][expect])
            ck.compare(f"{code}.{expect}", got == want,
                       f"{sym} {expect} = {got!r} 期望 {want!r}（lake {key!r}）"
                       + ("" if got == want else "  ⟵ **指错库**！"))
        return

    if kind == "rs_derivation":
        # Rust 运行期派生（2026-11-11，DEF-20261110-42）：`const` → `fn`，判据跟着换形态。
        # 两条：①派生源是 `paths::lake_root()`（又写死盘符即红）②函数族里含该 lake 的目录字面量。
        _m = re.search(rf"\bfn\s+{re.escape(sym)}\s*\(", text)
        if _m is None:
            raise JudgeError(f"没找到函数 `{sym}`")
        _body = text[_m.start(): _m.start() + 1500]
        _want_dir = _dirname(auth[s["bind"]]["catalog"])
        ck.compare(f"{code}.derived_from", "lake_root()" in _body,
                   f"{sym}() 派生自 `lake_root()`（写死盘符 ⇒ 红）")
        ck.compare(f"{code}.dir", _want_dir in _body,
                   f"{sym}() 函数族里含目录名 {_want_dir!r}（lake {s['bind']!r}）")
        return

    if kind == "nonlake_const":
        lits = py_module_literals(text).get(sym) if rel.endswith(".py") else \
            (rs_scan_units(text).get(sym) or (None, []))[1]
        if lits is None:
            raise JudgeError(f"没找到符号 `{sym}`")
        cands = [x for x in lits if ("A-data" in x or "/" in x or _BS in x)]
        if not cands:
            raise JudgeError(f"`{sym}` 子树里没有路径字面量（被改写/搬走了？）")
        want = s["expect"]
        for c in cands:
            ck.compare(f"{code}.dir", _dirname(c) == want,
                       f"{sym} 目录 {_dirname(c)!r} 期望 {want!r}（非 lake 产物目录；改目录名即红）")
        return

    if kind == "dir_enum_const":
        lits = py_module_literals(text).get(sym) if rel.endswith(".py") else \
            (rs_scan_units(text).get(sym) or (None, []))[1]
        if lits is None:
            raise JudgeError(f"没找到符号 `{sym}`")
        all_dirs = {auth_dir_name(v) for v in auth.values()}
        dirs = sorted({x for x in lits if RE_BARE_DIR.match(x)})
        extra = [d for d in dirs if d not in all_dirs]
        if s.get("subset"):
            ck.compare(f"{code}.subset", not extra,
                       f"{sym} 目录字面量 {dirs} 全部是权威目录"
                       + (f"（不在权威里的：{extra} ⟵ 抄错/新增未登记）" if extra else ""))
        if s.get("complete") in ("fail", "note"):
            missing = sorted(all_dirs - set(dirs))
            if missing:
                msg = (f"{sym} 未覆盖的权威目录：{missing}（新增 lake 必须同步；"
                       f"本表按「{'判红' if s['complete'] == 'fail' else '附注'}」处理）")
                (ck.fail if s["complete"] == "fail" else ck.note)(f"{code}.complete", msg)
            else:
                ck.ok(f"{code}.complete", f"{sym} 覆盖了全部 {len(all_dirs)} 个权威目录")
        return

    if kind == "exempt":
        return                                                  # 命中但故意不管（why 已登记）

    if kind == "py_lakes_dict":
        _cmp_registry(ck, code, parse_py_lakes(text, sym), auth, s, active)
        return

    if kind == "rs_lakes_spec":
        units = rs_scan_units(text)
        if sym not in units:
            raise JudgeError(f"没找到 const `{sym}`")
        consts = {k: v[1][0] for k, v in units.items() if v[1]}
        _cmp_registry(ck, code, parse_rs_lake_specs(units[sym][0], consts), auth, s, active)
        return

    if kind == "rs_key_dirs":
        units = rs_scan_units(text)
        if sym not in units:
            raise JudgeError(f"没找到 const `{sym}`")
        pairs = parse_rs_key_dirs(units[sym][0])
        got = {k: dict(catalog=None, data=None, alias=k, legacy="<unchecked>", dir=d)
               for k, d in pairs.items()}
        _cmp_registry(ck, code, got, auth, s, active)
        return

    if kind == "py_key_tuple":
        _cmp_keys(ck, code, parse_py_key_tuple(text, sym), auth, s, active)
        return

    if kind == "py_derivation":
        keys = active if s["keys"] == "active_only" else sorted(auth)
        got = parse_py_derivation(text, sym, keys, ck.root)
        for k in keys:
            want = _dirname(auth[k]["catalog"]) if k in auth else lake_dir_name(k, ck.root)
            ck.compare(f"{code}.dir[{k}]", _dirname(got[k]) == want,
                       f"{sym}({k!r}) = {got[k]!r} 目录 {_dirname(got[k])!r} 期望 {want!r}")
        return

    raise JudgeError(f"未知 kind={kind!r}（登记表写错了）")


def auth_dir_name(v: dict) -> str:
    return _dirname(v["catalog"])


def _cmp_keys(ck: Checker, code: str, keys: list[str], auth: dict, s: dict, active: list[str]) -> None:
    want = set(auth) if s["keys"] == "with_retired" else set(active)
    got = set(keys)
    ck.compare(code + ".keys_equal", got == want,
               f"{s['rel']}::{s['symbol']} 键集 {sorted(got)} vs 权威[{s['keys']}] {sorted(want)}")
    if got - want:
        ck.fail(code + ".extra_keys", f"多出的键（权威没有）：{sorted(got - want)}")
    if want - got:
        ck.fail(code + ".missing_keys", f"缺键（权威有）：{sorted(want - got)}")
    if len(got) != len(keys):
        ck.fail(code + ".duplicate", f"重复键：{sorted({k for k in keys if keys.count(k) > 1})}")


def _cmp_registry(ck: Checker, code: str, got: dict, auth: dict, s: dict, active: list[str]) -> None:
    """注册表副本：键集双向相等 + 字段级（dir/catalog/data/alias/legacy）。"""
    want_keys = set(auth) if s["keys"] == "with_retired" else set(active)
    ck.compare(code + ".keys_equal", set(got) == want_keys,
               f"{s['rel']}::{s['symbol']} 键集 {len(got)} 条 vs 权威[{s['keys']}] {len(want_keys)} 条"
               f" 多={sorted(set(got) - want_keys)} 少={sorted(want_keys - set(got))}")
    fields = set(s["fields"])
    for k in sorted(set(got) & want_keys):
        g, a = got[k], auth[k]
        if "dir" in fields:
            gd = g.get("dir") or _dirname(g.get("catalog") or "")
            ck.compare(f"{code}.dir[{k}]", gd == _dirname(a["catalog"]),
                       f"{k} 目录 {gd!r} vs 权威 {_dirname(a['catalog'])!r}")
        if "catalog" in fields and g.get("catalog"):
            ck.compare(f"{code}.catalog[{k}]", _norm(_strip_attach(g["catalog"])) == _norm(a["catalog"]),
                       f"{k} catalog {g['catalog']!r} vs 权威 {a['catalog']!r}")
        if "data" in fields and g.get("data"):
            ck.compare(f"{code}.data[{k}]", _norm(_strip_attach(g["data"])) == _norm(a["data"]),
                       f"{k} data {g['data']!r} vs 权威 {a['data']!r}")
        if "alias" in fields and g.get("alias") not in (None, ""):
            ck.compare(f"{code}.alias[{k}]", g["alias"] == a["alias"],
                       f"{k} alias {g['alias']!r} vs 权威 {a['alias']!r}")
        if "legacy" in fields and g.get("legacy") != "<unchecked>":
            gl = _norm(g["legacy"]) if g.get("legacy") else None
            al = _norm(a["legacy"]) if a.get("legacy") else None
            ck.compare(f"{code}.legacy[{k}]", gl == al,
                       f"{k} legacy {g.get('legacy')!r} vs 权威 {a.get('legacy')!r}")


# ================================================================ 单键探针（跨域复用）
def _src_or_die(root: Path, rel: str) -> str:
    """读源码；读不到 ⇒ `JudgeError`（探针不降级成"跳过"）。"""
    try:
        return read_src(root / rel)
    except OSError as e:
        raise JudgeError(f"读不了 {rel}：{e}") from None


def probe_key(key: str, root: Path) -> dict:
    """**单键探针**：把一个 lake key 在「权威 + 两处 Rust 注册表」里的真值解析出来并逐值比对。

    用途（2026-11-12，gate-reds-1112）：公告 A7 / 研报 R7 原先各自维护**私有字面量副本**
    （`"ducklake_ann/catalog.db" in main.rs 文本`、`'("ann","ducklake_ann")' in backup.rs`）。
    DSN 收敛（DEF-20261110-68，`1f32fb6`）之后 `LakeSpec` 只存 `dir`、DSN/DATA 由
    `LakeSpec::catalog()` / `data()` 从 `paths::lake_root()` 现拼 ⇒ 源码里再没有
    `ducklake_ann/catalog.db` 这种串：两域**恒红**（假红）；而真把 `dir` 写成 `ducklake_idx`
    它们**也看不出来**（`"ducklake_ann"` 这个串仍在别处）。改成调本探针后：期望值只来自
    `lakedb.py::LAKES`（权威）与 `路径.py::lake_dir`（目录名约定），副本统一用**本判据自己的
    解析器**读 ⇒ 调用方不再持有任何路径字面量，且判据从"字符串在不在"升级为**值级**。

    与门禁「注册表同构」域的关系：那条判据做**全键、全副本**核对；本探针是它的**单键切片**
    （同一套解析器 + 同一套期望值），供别的域在自己的判据里复用 —— 原来 R7 那种"同族重复
    弱口径"正是按 `exempt` 登记在本判据登记表里的（见 SOURCES 末条）。

    返回 dict（**本身不含 PASS/FAIL 语义**，怎么判由调用方决定）：
      key / expected_dir / authority / main_rs / backup_rs / catalog_on_disk / problems

    解析不出（文件缺失 / 符号找不到 / 权威无此键）⇒ 抛 `JudgeError`（fail-closed）。
    """
    auth = parse_py_lakes(_src_or_die(root, AUTH_REL), AUTH_SYMBOL)
    if key not in auth:
        raise JudgeError(f"权威 {AUTH_REL}::{AUTH_SYMBOL} 里没有 lake {key!r}")
    a = auth[key]
    want_dir = lake_dir_name(key, root)                 # 约定单一来源 = 路径.py::lake_dir
    problems: list[str] = []
    auth_dir = _dirname(a["catalog"])
    if auth_dir != want_dir:
        problems.append(f"权威 {key} 的目录 {auth_dir!r} ≠ 约定 {want_dir!r}"
                        f"（{PATHS_REL}::{PATHS_DERIVE_SYMBOL}）")

    main_rel = "scripts/md_tools/src/main.rs"
    units = rs_scan_units(_src_or_die(root, main_rel))
    if "LAKES" not in units:
        raise JudgeError(f"{main_rel} 里找不到 const `LAKES`（结构变了，探针无真值可依）")
    consts = {k: v[1][0] for k, v in units.items() if v[1]}
    specs = parse_rs_lake_specs(units["LAKES"][0], consts)
    entry = specs.get(key)
    if entry is None:
        problems.append(f"{main_rel}::LAKES 缺 {key!r}（Rust 侧挂不上该库）")
    else:
        got_dir = entry.get("dir") or _dirname(entry.get("catalog") or "")
        if got_dir != want_dir:
            problems.append(f"{main_rel}::LAKES[{key}].dir={got_dir!r} ≠ {want_dir!r}（**指错库**）")
        got_alias = entry.get("alias") or ""
        if got_alias != a["alias"]:
            problems.append(f"{main_rel}::LAKES[{key}].alias={got_alias!r} ≠ 权威 {a['alias']!r}")

    bk_rel = "scripts/md_tools/src/backup.rs"
    bunits = rs_scan_units(_src_or_die(root, bk_rel))
    if "LAKE_DIRS" not in bunits:
        raise JudgeError(f"{bk_rel} 里找不到 const `LAKE_DIRS`（结构变了，探针无真值可依）")
    pairs = parse_rs_key_dirs(bunits["LAKE_DIRS"][0])
    if key not in pairs:
        problems.append(f"{bk_rel}::LAKE_DIRS 缺 {key!r}"
                        f"（**数据层锚点看不见该库 ⇒ 不触发自动备份**，最隐蔽的一种）")
    elif pairs[key] != want_dir:
        problems.append(f"{bk_rel}::LAKE_DIRS[{key}]={pairs[key]!r} ≠ {want_dir!r}（**指错库**）")

    return {
        "key": key,
        "expected_dir": want_dir,
        "authority": dict(a),
        "main_rs": specs,
        "backup_rs": pairs,
        "catalog_on_disk": (root / want_dir / "catalog.db").exists(),
        "problems": problems,
    }


# ================================================================ --self-test
def _copy_tree(src: Path, dst: Path) -> None:
    for base_rel in DISCOVER_ROOTS:
        base = src / base_rel
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix not in (".py", ".rs"):
                continue
            rel = p.relative_to(src)
            if any(part in "/" + rel.as_posix() for part in SKIP_PATH_PARTS):
                continue
            t = dst / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, t)


def _make_sandbox(real_root: Path, tmp: Path) -> Path:
    """按真实仓造一个可改沙箱（只拷 .py/.rs + 建空 lake 目录）。"""
    root = tmp / "sandbox"
    root.mkdir(parents=True, exist_ok=True)
    _copy_tree(real_root, root)
    got = parse_py_lakes(read_src(root / AUTH_REL), AUTH_SYMBOL)
    for k in got:
        if k in RETIRED_KEYS:
            continue
        (root / lake_dir_name(k, root)).mkdir(exist_ok=True)
    return root


def _edit(root: Path, rel: str, fn) -> None:
    p = root / rel
    t = read_src(p)
    n = fn(t)
    if n == t:
        raise JudgeError(f"自证夹具没改到东西：{rel}")
    p.write_text(n, encoding="utf-8")


def _verdict(ck: Checker) -> tuple[bool, list[str]]:
    fails = [f.message for f in ck.findings if f.level == "FAIL"]
    return (not fails), fails


def _tmp_root(real_root: Path) -> Path:
    """可写且**不在被扫描面内**的临时根。

    🔴 2026-10-21（门禁实红）：本机 `%TEMP%` 不可写（`PermissionError`）⇒ Python 的 `tempfile`
    **静默回退到 cwd** ⇒ `mkdtemp()` 把临时目录建进仓内。对本脚本是致命的：
    `_make_sandbox` 会把 `scripts/` 全树拷进 sandbox，而临时目录就在 `scripts\\v2\\质检\\` 里
    ⇒ **拷到自己身上** ⇒ 无限套娃 ⇒ `FileNotFoundError [WinError 206] 文件名或扩展名太长`。
    """
    cands: list[Path] = []
    for env in ("ADATA_TMP", "TEMP", "TMP"):
        v = os.environ.get(env)
        if v:
            cands.append(Path(v))
    cands.append(real_root / "_state" / "tmp")     # 仓内兜底：`_state` 不在 DISCOVER_ROOTS 里
    scanned: list[str] = []
    for r in DISCOVER_ROOTS:
        try:
            scanned.append(str((real_root / r).resolve()))
        except Exception:                                          # noqa: BLE001
            scanned.append(str(real_root / r))
    for c in cands:
        try:
            cr = str(c.resolve())
        except Exception:                                          # noqa: BLE001
            cr = str(c)
        if any(cr == s or cr.startswith(s + os.sep) for s in scanned):
            continue                                              # 落在扫描面内 ⇒ 会套娃，跳过
        try:
            c.mkdir(parents=True, exist_ok=True)
            probe = c / f".w_{os.getpid()}"
            probe.write_bytes(b"x")
            probe.unlink()
            return c
        except Exception:                                          # noqa: BLE001 -- 换下一个候选
            continue
    raise JudgeError(f"找不到可写且不在扫描面内的临时目录（候选 {[str(x) for x in cands]}）")


def self_test(real_root: Path) -> int:
    """负例自证：每例真在临时目录造副本、真跑判据、真读结论。"""
    tmp = Path(tempfile.mkdtemp(prefix="regjudge_selftest_", dir=str(_tmp_root(real_root))))
    for r in DISCOVER_ROOTS:                   # 结构护栏：临时目录绝不许出现在被扫描面内
        try:
            base = str((real_root / r).resolve())
        except Exception:                                          # noqa: BLE001
            continue
        if str(tmp.resolve()).startswith(base + os.sep):
            raise JudgeError(f"自检临时目录落在被扫描面内，会无限套娃：{tmp}")
    cases: list[tuple[str, str]] = []

    def run_case(name: str, root: Path, expect_red: bool, must: str = "") -> None:
        ck = run(root)
        ok, _ = _verdict(ck)
        red = not ok
        hits = [f"{f.code} {f.message}" for f in ck.findings if f.level == "FAIL"]
        matched = [h for h in hits if must in h] if must else hits
        hit = (not must) or bool(matched)
        good = (red == expect_red) and hit
        detail_src = matched or hits
        detail = (detail_src[0][:170] if detail_src else "（绿）")
        cases.append((name, ("PASS" if good else "FAIL") + f"|expect_red={expect_red}"
                            f"|实际={'红' if red else '绿'}|命中要求={hit}|{detail}"))

    try:
        run_case("例1 干净基线必绿（真仓只读）", real_root, False)
        base = _make_sandbox(real_root, tmp)
        run_case("例1b 沙箱基线必绿（拷副本后未改动）", base, False)

        def case(tag: str, name: str, expect_red: bool, must: str = "", mutate=None) -> None:
            d = tmp / tag
            shutil.copytree(base, d)
            if mutate is not None:
                mutate(d)
            run_case(name, d, expect_red, must)

        def _mut(rel: str, fn):
            return lambda d: _edit(d, rel, fn)

        def _new_file(rel: str, content: str):
            def go(d: Path) -> None:
                p = d / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            return go

        def _del(rel: str):
            def go(d: Path) -> None:
                p = d / rel
                if not p.exists():
                    raise JudgeError(f"自证夹具要删的文件不存在：{rel}")
                p.unlink()
            return go

        case("c2", "例2 backup.rs 目录写错（fin→ducklake_idx）必红", True, "ducklake_idx",
             _mut("scripts/md_tools/src/backup.rs",
                  lambda t: t.replace('("fin", "ducklake_fin")', '("fin", "ducklake_idx")', 1)))
        case("c3", "例3 backup.rs 少一个键必红", True, "少=",
             _mut("scripts/md_tools/src/backup.rs",
                  lambda t: t.replace('    ("fin", "ducklake_fin"),\n', '', 1)))
        case("c4", "例4 backup.rs 多一个键必红（双向集合相等）", True, "多=",
             _mut("scripts/md_tools/src/backup.rs",
                  lambda t: t.replace('    ("bt", "ducklake_bt"),',
                                      '    ("bt", "ducklake_bt"),\n'
                                      '    ("newlake", "ducklake_newlake"),', 1)))
        case("c5", "例5 main.rs 的 LakeSpec.dir 写错必红（fin 指到 idx 目录）", True, "dir[fin]",
             # 2026-11-12（DSN 收敛后合并收口）：`LakeSpec` 只剩 `key/dir/alias/legacy`，
             # DSN 由 `catalog()` 现拼 ⇒ 夹具锚 `dir` 字段（旧夹具锚 `catalog:` 字面量，已 no-op）。
             _mut("scripts/md_tools/src/main.rs",
                  lambda t: t.replace('key: "fin",\n        dir: "ducklake_fin"',
                                      'key: "fin",\n        dir: "ducklake_idx"', 1)))
        case("c6", "例6 main.rs 解析不出必红（判据异常不降级）", True, "解析出 0 个",
             _mut("scripts/md_tools/src/main.rs",
                  lambda t: t.replace("LakeSpec {", "LakeSpecRenamed {")))
        case("c7", "例7 单湖路径常量写错必红（strategy_rs pools→ind）", True, "POOL_LAKE_DIR",
             _mut("apps/strategy_rs/src/pool.rs",
                  lambda t: t.replace('pub const POOL_LAKE_DIR: &str = "ducklake_pools";',
                                      'pub const POOL_LAKE_DIR: &str = "ducklake_ind";', 1)))
        case("c8", "例8 权威自身目录约定被破坏必红", True, "AUTH.DIR[fin]",
             # ⚠️ 夹具必须跟权威源**同一套拼装式**（2026-10-23：`lakedb` 的 LAKES 由 `ROOT /`
             #    改成 `LAKE_ROOT /`（实盘容器化：代码根与数据根分离）⇒ 这里不同步就
             #    "没改到东西"、自检当场红，这正是自证该抓的那类漂移）
             _mut(AUTH_REL,
                  lambda t: t.replace('"fin": Lake("fin", LAKE_ROOT / "ducklake_fin" / "catalog.db"',
                                      '"fin": Lake("fin", LAKE_ROOT / "ducklake_idx" / "catalog.db"', 1)))
        case("c9", "例9 新增未登记副本（新文件+注册表形状）必红", True, "未登记",
             _new_file("scripts/md_tools/src/lake_dup.rs",
                       'const LAKE_DIRS2: &[(&str, &str)] = &[\n'
                       '    ("biz", "ducklake"),\n    ("fin", "ducklake_fin"),\n'
                       '    ("idx", "ducklake_idx"),\n];\n'))
        case("c10", "例10 已登记文件里新增未登记路径常量必红", True, "未登记",
             _mut("apps/strategy/dblink.py",
                  lambda t: t + '\nNEW_LAKE = "' + _F("ducklake_crypto") + '"\n'))
        case("c11", "例11 必需源文件缺失必红", True, "必需源文件不存在",
             _del("scripts/md_tools/src/main.rs"))
        case("c12", "例12 dir_enum 抄错目录名（ducklake_idxx）必红", True, "subset",
             # ⚠️ 用**正则按行改**而不是带空格的字面量：2026-10-28 实测，`cargo fmt` 会重排
             #    该数组的行尾注释对齐（`"ducklake_rep",   //` → `"ducklake_rep",       //`），
             #    字面量夹具随之 no-op ⇒ 自证报"没改到东西"。正则只锚"行首缩进 + 该字面量"。
             _mut("scripts/md_tools/src/backup.rs",
                  lambda t: re.sub(r'(?m)^(\s*)"ducklake_fut",.*$',
                                   r'\1"ducklake_fut", "ducklake_idxx",', t, count=1)))
        case("c13", "例13 dir_enum 漏一个在役目录必红（备份排除表）", True, "complete",
             _mut("scripts/md_tools/src/backup.rs",
                  lambda t: re.sub(r'(?m)^\s*"ducklake_rep",.*\n', '', t, count=1)))
        case("c14", "例14 反向控制：注释/空白改动仍绿", False, "",
             _mut("scripts/md_tools/src/backup.rs",
                  lambda t: t.replace('const LAKE_DIRS: &[(&str, &str)] = &[',
                                      '// 反向控制：加一行注释\nconst LAKE_DIRS: &[(&str, &str)] = &[', 1)))
        case("c15", "例15 自造带盘符 DSN 的文件必红（判据仍抓得住真东西）", True, "未登记",
             # 2026-11-12（lead 批准，DSN 收敛后合并收口）：真实仓里已无 `ducklake:sqlite:<盘符>`
             # 字面量，原夹具（改真实文件）必然 no-op ⇒ 判据**静默失效**（比判红更坏）。
             # 改成**自造 sandbox 文件**：写一份带盘符 DSN 的常量 ⇒ 发现器必须报未登记。
             _new_file("scripts/v2/_fixture_dsn_probe.py",
                       'BIZ = "ducklake:sqlite:' + _F("ducklake") + '/catalog.db"\n'))
        case("c15b", "例15b 反向控制：同样的文件不带 DSN ⇒ 仍绿", False, "",
             # 证明 c15 的红来自 DSN 字面量本身，而不是"多了一个文件"。
             _new_file("scripts/v2/_fixture_dsn_probe.py",
                       'BIZ = "not-a-lake-path"\n'))
        case("c16", "例16 反向控制：改一处 lake 别名之外的代码仍绿", False, "",
             _mut("scripts/md_tools/src/backup.rs",
                  lambda t: t.replace("fn lake_snapshot_stat", "fn lake_snapshot_stat_v2", 1)
                             .replace("lake_snapshot_stat(", "lake_snapshot_stat_v2(", 1)))
        case("c17", "例17 已登记源被指错库必红（旧口径只计数不判）", True, "指错库",
             # 2026-11-12：原夹具锚 `复权因子落地.py` 的 DSN 字面量，DSN 收敛后已 no-op
             # ⇒ 改锚**仍带 lake 字面量**的已登记源 `期货规则.py::LAKE_CATALOG`（bind=fut）。
             _mut("scripts/v2/期货规则.py",
                  lambda t: t.replace('"ducklake_fut"', '"ducklake_idx"', 1)))
        case("c18", "例18 新增 lake 未同步到副本必红（本判据的核心价值）", True, "少=",
             _mut(AUTH_REL,
                  lambda t: t.replace(
                      '    # bt：注册项暂留',
                      '    "newx": Lake("newx", ROOT / "ducklake_newx" / "catalog.db",\n'
                      '                 ROOT / "ducklake_newx" / "data", "newx", None),\n'
                      '    # bt：注册项暂留', 1)))
        # ---- 例19/19b：**单键探针**（公告 A7 / 研报 R7 复用的那条路径）—— 必须先能红、再能绿。
        # 为什么单独立例：A7/R7 改成调 `probe_key()` 后，若探针本身"什么都看不出来"，
        # 那两个域就会变成**恒绿的空转判据**（本仓栽过四次）。这里真造副本、真假值的两向控制。
        def _probe_case(tag: str, name: str, expect_problems: bool, mutate=None) -> None:
            d = tmp / tag
            shutil.copytree(base, d)
            if mutate is not None:
                mutate(d)
            probs = probe_key("ann", d)["problems"]
            good = bool(probs) == expect_problems
            cases.append((name, ("PASS" if good else "FAIL")
                          + f"|expect_red={expect_problems}|实际={'红' if probs else '绿'}"
                          + "|命中要求=True|" + (probs[0][:170] if probs else "（四处一致）")))

        _probe_case("p1", "例19 探针：main.rs 的 ann 指错库必报（A7/R7 的复用路径）", True,
                    _mut("scripts/md_tools/src/main.rs",
                         lambda t: t.replace('key: "ann",\n        dir: "ducklake_ann"',
                                             'key: "ann",\n        dir: "ducklake_idx"', 1)))
        _probe_case("p1b", "例19b 探针反向控制：干净沙箱 problems 必空", False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    n_pass = sum(1 for _, r in cases if r.startswith("PASS"))
    print(f"== 自证（{len(cases)} 例，真在临时目录造副本、真跑判据）==")
    for name, res in cases:
        head, detail = res.split("|", 1)
        print(f"  [{head}] {name}")
        print(f"        {detail}")
    print(f"==> 自证 {'全部通过' if n_pass == len(cases) else '有失败'}：{n_pass}/{len(cases)}")
    return 0 if n_pass == len(cases) else 1


# ================================================================ CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="注册表同构判据",
                                 description="lake 注册表同构判据（权威 = lakedb.py::LAKES）")
    ap.add_argument("--root", default=str(DEFAULT_ROOT), help="项目根（缺省 E:\\A-data）")
    ap.add_argument("--json", action="store_true", help="输出 envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="负例自证（临时目录造副本）")
    ap.add_argument("--list-sources", action="store_true", help="打印登记表")
    a = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

    real_root = Path(a.root)
    if a.self_test:
        return self_test(real_root)
    if a.list_sources:
        kind_doc = {"py_lakes_dict": "Python LAKES dict(ast)", "rs_lakes_spec": "Rust LakeSpec 块",
                    "rs_key_dirs": "Rust (key,dir) 对", "py_key_tuple": "Python key 元组",
                    "py_derivation": "Python 推导函数(真求值)", "path_const": "湖路径常量/SQL",
                    "rs_derivation": "Rust 推导函数(派生源自证)",
                    "dir_enum_const": "目录清单枚举", "nonlake_const": "非湖产物常量",
                    "exempt": "命中但非副本"}
        for s in SOURCES:
            print(f"  {s['role']:<15} {s['rel']:<52} {s['symbol']:<20}"
                  f" {kind_doc[s['kind']]:<24} discover={s.get('discover', 'none'):<4}"
                  f" {'fields=' + ','.join(s['fields']) if s.get('fields') else ''}")
        print(f"  共 {len(SOURCES)} 条")
        return 0

    t0 = time.time()
    if not real_root.is_dir():
        print(f"用法错：项目根不存在：{real_root}", file=sys.stderr)
        return 2
    try:
        ck = run(real_root)
    except Exception as e:                                       # noqa: BLE001 —— 未预期崩溃兜底
        print(json.dumps({"schema": SCHEMA, "ok": False, "command": COMMAND,
                          "error": {"code": "error", "message": f"{type(e).__name__}: {e}"}}))
        return 3

    fails = [f for f in ck.findings if f.level == "FAIL"]
    notes = [f for f in ck.findings if f.level == "NOTE"]
    el = int((time.time() - t0) * 1000)

    print(f"lake 注册表同构判据  根={real_root}")
    print(f"  登记源 {len(SOURCES)} 条（权威 1 + 副本/常量 {len(SOURCES) - 1}）"
          f" / 检查项 {ck.n_checks} / 失败 {len(fails)} / 附注 {len(notes)}")
    for f in fails:
        print(f"  FAIL  {f.code}: {f.message}")
    for f in notes:
        print(f"  附注  {f.code}: {f.message}")
    print(f"==> 判读：{'不通过（注册表副本已漂移 ⇒ 迁移/回滚会静默读错库）' if fails else '通过（所有登记副本与权威一致）'}"
          f"  耗时 {el}ms")

    if a.json:
        env = {"schema": SCHEMA, "ok": not fails, "command": COMMAND,
               "data": {"root": str(real_root), "verdict": "FAIL" if fails else "PASS",
                        "n_sources": len(SOURCES), "n_checks": ck.n_checks, "n_fails": len(fails),
                        "fails": [f.as_dict() for f in fails],
                        "notes": [f.as_dict() for f in notes],
                        "checks": [f.as_dict() for f in ck.findings],
                        "elapsed_ms": el}}
        if fails:
            env["error"] = {"code": "rejected",
                            "message": f"注册表同构判据不通过：{len(fails)} 项；首项 {fails[0].message}"}
        print(json.dumps(env, default=str))
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
