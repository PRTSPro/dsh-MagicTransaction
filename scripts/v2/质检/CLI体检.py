#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""CLI 体检 —— 门禁域「CLI 契约」/「CLI 契约（自检）」

它回答一个问题：**"这套仓库的 CLI 面还守不守 CLI 接口规范？"**
==============================================================
`.agents\docs\CLI接口规范.md` 从 2026-09-25 起就是全项目契约，但**一直没有机器判据**：
2026-09-30 审计把 25 个脚本补上了 `--help`/未知旗标守卫，2026-10-01/10-02 记下「37/37 全量达标」，
到 2026-10-19 复核时仓库已涨到 129 个脚本、其中 **20 个既无 argparse 也无 `--help`**，
`原始层质检.py --help` 实测 **rc=124（60s 超时：它把主流程跑起来了）** ——
即「新增脚本照此办理」那条约定**从来没有判据兜底**，只靠下一个人记得。

本判据把规范里**可廉价证伪**的部分逐条变成红/绿（需求来源：CLI接口规范 §2 §6）：

  F1 **可解析**           源码 ast.parse 必须过（语法坏 = 所有人都用不了）
  F2 **`--help` 路径存在**  三选一：argparse / `_cli.guard_argv` / 显式 `in sys.argv` 比较。
                           ⚠️ 只在 docstring/注释里出现 `--help` 字面**不算**（自证第 ③ 例专门盯这条：
                           字符串出现 ≠ 有处理路径，这正是 2026-09-30 那批脚本的形态）
  F3 **编码兜底**          `sys.stdout.reconfigure(encoding="utf-8")` 或 import `_cli`（它导入即兜底）。
                           缺了会在 GBK 管道下 `UnicodeEncodeError` ⇒ **rc=1 且 envelope 丢失**
                           （已知陷阱 14，2026-10-18 又踩一次）
  F4 **模块级守卫不污染**   守卫调用在**模块级**、而该模块**被别的模块 import** ⇒ 红。
                           原因：`import 它` 的进程 argv 是**调用方**的，模块级守卫会拿调用方参数做
                           `--help`/bad_args 判断 —— 运行时才炸、且炸在别人身上（同族事故：
                           「模块级引用顺序检查」抓的那类 import 期 NameError）
  F5 **`--help` 真跑通**    subprocess 真起进程：rc=0 且 stdout/stderr 非空；超过 `--help-max-secs`
                           （默认 20s）⇒ WARN「help 前面有重活」。**仅在 F2/F3 通过时才真跑**
                           —— 没守卫的脚本 `--help` 会跑主流程（历史上真触发过全量财务重导），
                           判据自己不能成为事故源
  F6 **未知旗标 fail fast** 静态：argparse / 守卫 / 显式「未知参数」分支；动态：`--bogus-flag` → rc=2。
                           同样**只在静态通过时才真跑**
  F7 **调用点旗标 ⊆ 声明白名单**  从调用方（`日更机械.py`/`门禁.py`/计划任务…）实扫该脚本被传的
                           旗标，必须都在它自己声明的集合里。这条是**新增守卫的安全网**：
                           否则给脚本补 `_KNOWN_FLAGS` 时漏一个旗标 ⇒ 03:00 日更当场 bad_args
  F8 **md_tools usage 覆盖全部分派臂**  `main.rs` 的顶层 match 臂 vs `usage_text()` **首行**：
                           少一个子命令 ⇒ 红（实测 `kb` 的 8 个入口一直不在首行 = 机器侧发现不了）
  F9 **md_tools help --json**  机器可枚举子命令（envelope 的 data.commands），且与分派臂集合一致
  F10 **md_tools 未知子命令 → rc=2**
  W1 （2026-10-26 起并入 F12）`--json` 但无 `"schema"` 字面 —— 见下条
  F12 **`--json` 必须给 envelope（`schema=1`）**（2026-10-26，DEF-20261026-41）
                           `--json` 却没 `"schema"` 字面 ⇒ **FAIL**（原为 W1 WARN）。
                           唯一逃生口 = `BARE_JSON_REGISTRY` 登记**并绑一条仍 open 的 DEF 锚**：
                           登记了但锚缺失/已关单 ⇒ FAIL（**登记不等于永久豁免**，DEF 关单即失效）；
                           锚仍 open ⇒ W12 WARN（每次运行都点名，不可能再静默）。
                           来由：契约冻结清单 §1.A 的 envelope 是**全部对外接口**的契约，
                           而 2026-10-26 审计发现 A1~A5 只冻 Rust 侧、147 个 Python CLI 零冻结，
                           且 2 个脚本的 `--json` 输出**裸 dict**（机器解析直接失败）却只 WARN。
  F20 **注册表 `dry` ↔ 实测 `--dry-run`**（2026-11-11，DEF-20261110-11）
                           `dry=True` 却没这个旗标 ⇒ **FAIL**：注册表在**谎报能力**，Agent 照它
                           写命令会当场 bad_args。反向（`dry=False` 却实测有）⇒ W14 漏记。
                           口径：动态档以 **`--help` 文本**为准 —— `declared` 会**过抽**
                           （源码里当字符串出现的旗标也算；实测本判据自己被过抽成"有 --dry-run"）。
  F21 **注册表 `machine=True` ⇒ 必须真有 `--json`**（同上）
                           否则 **FAIL**；仅 `MACHINE_JSON_DEBT` 登记的（写清分片/理由）降 W19。
                           反向（`machine=False` 却实测有 `--json`）⇒ W18 漏记。
                           ⚠️ 退役行（`retired=True`）两侧都不判：它们的参数面**按设计全不可达**
                           （默认 rc=2 拒跑），给退役脚本补 `--json` 反而是假能力。
  F22 **中文旗标退场机制**（2026-11-11，DEF-20261110-27）
                           `CLI词表.RETIRED_CJK` 的每个词条，其**全部**所属入口必须已 `retired=True`
                           （有在役脚本在用它 ⇒ FAIL「退役旗标复活」）；
                           `LEGACY_CJK` 里所属入口全已退役的词条 ⇒ FAIL「该迁 RETIRED_CJK」
                           （否则退场机制空转，词表只增不减）。
  F23 **帮助里不许教已退役旗标**（2026-11-30，DEF-20261110-18）
                            `--help` 提到 `RETIRED_FLAGS` 里的退役旗标 ⇒ **FAIL**，除非该脚本
                            就是退役通道本体（`RETIRED_FLAG_HOME`）。来由：帮助里教退役命令/旗标
                            ⇒ Agent 照 help 走回退役链路；"登记即放行"的豁免属登记型假绿。
  W2 无说明（docstring 首行为空）⇒ WARN（清单/可发现性）

为什么"判据自己不能是事故源"写在判据里
======================================
2026-09-30 那次审计的结论是"25/37 个脚本传 `--help` 会**直接执行主流程**"。
所以本脚本对**每一个**动态探测都先过静态门：静态已经红的（没有帮助路径）**绝不真跑**，
只报红并注明"已拒绝探测"。⇒ 修好一个脚本，它才会被真跑验证 —— 这条顺序是设计，不是巧合。

判据联动（门禁）
================
- **主检查**：`门禁.py::GATES`「CLI 契约」行（`--check --jobs 8 --check-doc`），**快档**（可离线）。
- **自检**：同一脚本「CLI 契约（自检）」行（`--self-test`，**53 例**，临时目录真跑）。
  ⚠️ 必须两行：`门禁可信度.py::G2` 抓「只跑自检/真判据从不执行」两头。

用法
====
    python scripts\v2\质检\CLI体检.py                       # 人读全量报告（静态+动态）
    python scripts\v2\质检\CLI体检.py --check               # 门禁用短输出
    python scripts\v2\质检\CLI体检.py --static-only         # 只静态（秒级，不真起进程）
    python scripts\v2\质检\CLI体检.py --json                # envelope schema=1
    python scripts\v2\质检\CLI体检.py --self-test           # 判据自证 53 例
    python scripts\v2\质检\CLI体检.py --write-doc           # 重写 .agents\docs\CLI清单.md
    python scripts\v2\质检\CLI体检.py --check-doc           # 只比对清单是否最新（不一致 rc=1）
    python scripts\v2\质检\CLI体检.py --list                # 打印 CLI 清单（就是清单正文）

退出码（CLI接口规范 §2）：0 PASS/WARN · 1 FAIL · 2 bad_args · 3 内部错误
只读性：只读源码 + 只读 md_tools 源码/二进制；`--write-doc` 只写那一个 doc 文件；
`--self-test` 只在系统临时目录里造夹具（结束即删）。
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures as cf
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

COMMAND = "CLI体检"
SCHEMA = 1
PY = str(Path(sys.executable))
# 🔴 2026-11-12（`DEF-20261112-14` P3）：`ROOT` 原来**写死** `E:\A-data` ⇒ `ADATA_ROOT` 与
#    **工作树**全被无视：`--check-doc` 读的是主仓那份 `CLI清单.md`，在别处（工作树/演练根）
#    放一份"不同的清单"根本判不出来（修前实测：`ADATA_ROOT=<tmp> --check-doc` 仍打印
#    `E:\A-data\.agents\docs\CLI清单.md`）。改为**单一来源** `路径.ROOT`
#    （= `ADATA_ROOT` 环境变量 → 否则按 `路径.py` 自身位置推仓根 ⇒ 工作树天然可用）。
#    真正的赋值在下面 `from 路径 import ...` 之后（保持 import 顺序：先插 sys.path 再 import）。
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
from 路径 import ROOT as _PATHS_ROOT                                  # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402
ROOT = Path(_PATHS_ROOT)                                              # noqa: E402


# 🔴 **判据自己必须守 F3**（2026-10-20 对抗审查实测）：本脚本此前只在 AST/正则里"检查别人有没有
# reconfigure"，自己**没有** —— 于是 GBK 管道下打 `✗/⚠` 会 UnicodeEncodeError、rc=1 且失败明细全丢
# （"绿的能打、红的崩"）。门禁被 `门禁.py` 注入的 PYTHONIOENCODING 救下，但 `%PY% … --check | tee`
# 这种人/Agent 常用姿势必踩。导入即兜底，和 `_cli.py` 同一做法。
for _s_enc in (sys.stdout, sys.stderr):
    try:
        _s_enc.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[union-attr]
    except Exception:                                              # noqa: BLE001
        pass

# 扫描面（相对 root）：`scripts\v2` 下**非 `_` 前缀**的 .py，排除挂载层库 lakedb.py。
SCAN_DIRS = [
    "scripts/v2",
    "scripts/v2/落地",
    "scripts/v2/质检",
    "scripts/v2/元数据",
    "scripts/v2/策略契约",
]
EXCLUDE_NAMES = {"lakedb.py"}

#: **库豁免登记**（不是"合格"）：被别的模块 import、没有 CLI 入口的纯库。
#: 条目 = 相对路径 → 理由。新增条目必须写清"为什么它不是 CLI"（评审看得见）。
LIBRARY_REGISTRY = {
    "scripts/v2/CLI词表.py": "旗标词表（规范词根 + 中文旗标登记 + 英文别名；纯数据+判定函数，无 argv）",
    "scripts/v2/CLI注册表.py": "命令面注册表（`adata`/本判据/文档共用的**唯一真相**；纯数据 + stdlib，无 argv）",
    "scripts/v2/交易日历.py": "被 12 处 import 的日历库；--json 仅用于错误信封，无 CLI 入口（无 __main__/无参数面）",
    "scripts/v2/公告规则.py": "公告域规则表（被落地/派生/质检 3 处 import），无 argv、无 CLI 入口",
    "scripts/v2/原始层规则.py": "原始层域规则表（被 _cryptosrc/补拉/质检 3 处 import），无 argv",
    "scripts/v2/期货规则.py": "期货域规则表（被落地/质检/apps.live 3 处 import），无 argv",
    # 2026-11-18（DEF-20261110-40 收尾）：财务九表清单的**唯一正本**（纯常量 + 一个判定函数）。
    #   无 argparse / 无守卫 / 无 `__main__`，被 `落地/财务视图重铸.py`、`落地/财务数据落地.py`
    #   静态 import；`质检/财务可重建性.py` 也 import 它做"PAIRS 必须覆盖 TABLES"断言。
    "scripts/v2/财务规则.py": "财务九表清单正本（`TABLES` / `is_fin_table`），被 3 处 import，无 argv、无 CLI 入口",
    # 2026-11-11（DEF-20261110-64 收尾）：新建的 DDL 正本**没有参数面** —— 无 argparse/无守卫，
    #   `__main__` 只跑 5 例自检（`python 财务库DDL.py` 无旗标）；被 `业务层重建.py` 用
    #   `importlib.spec_from_file_location` **动态加载**（静态 import 扫描看不到）⇒ 不登记会被
    #   F2/F6/F11 判红。登记为纯库**不是放宽**：W7 仍在（一旦它长出 --help/守卫就点名摘除）。
    "scripts/v2/落地/财务库DDL.py": "财务库（ducklake_fin）DDL 正本：表/视图 DDL + 不可重建清单；"
                                    "无 argv（`__main__` 只跑自检），被 业务层重建.py 动态加载",
    # 2026-11-12（批3 合并收口）：宽度**唯一实现**（`disp_width`/`trunc`/`pad` + 金标表），
    #   被 15 个模块 import；无 argv、无 `__main__`（`python 宽度.py` 什么也不做）。
    #   它的**可执行对拍**在 `质检/宽度对拍.py`（那个是真 CLI，已登记进 CLI注册表）。
    #   登记为纯库**不是放宽**：W7 仍在（一旦它长出 --help/守卫就点名摘除）。
    "scripts/v2/宽度.py": "中文显示宽度唯一实现（disp_width/trunc/pad + 金标表），被 15 个模块 import；"
                          "无 argv、无 CLI 入口（对拍在 质检/宽度对拍.py）",
}

#: **"数据流 JSON"登记**（不是 envelope，但也不是"永久豁免"）。
#:
#: 🔴 **2026-10-26 改（DEF-20261026-41）**：原口径是 `{rel: 理由}` —— 登记即**静默放行**
#: （连 WARN 都不打），于是这三条成了"契约盲区"，且**没有到期机制**。现口径：
#:   · 每条**必须**带 `def` = 一条**仍 open** 的缺陷单 id（存在性 + 状态**可核**，读 `工作区\缺陷单\`）；
#:   · 锚缺失 / id 不存在 / 单已关 ⇒ **F12 FAIL**（登记会自己过期，不会长成遮羞布）；
#:   · 锚仍 open ⇒ **W12 WARN**（每次运行点名，不可能再静默）。
#: 判据逻辑见 `_bare_def_state()`；`--write-doc` 会把锚一起写进 CLI清单 §3b。
BARE_JSON_REGISTRY = {
    # ⚠️ 2026-10-26 摘除 2 条（W6 提示"登记已过期"）：`落地/ETF日更.py` 与
    # `质检/因子对拍.py` 的 `--json` 已改成 envelope（源码里有 `"schema": 1`）⇒ 登记必须摘，
    # 否则它就是一条"过期豁免"（本判据 2026-10-26 起把过期登记也判 W12/W6 可见）。
}

def _def_state_for(def_id: str, root: Path | None = None) -> str:
    """缺陷单锚的存活状态（`ok` / `no_anchor` / `missing` / `closed`；DEF-20261026-41）。

    **存在性 + 状态可核**：这是"登记 ≠ 永久豁免"的落地方式 ——
      · `missing`：id 形如 DEF-… 但**缺陷单库里没有这张单**（同 `反模式扫描.py` 的授权锚做法）；
      · `closed` ：单存在但已 `closed`/`accepted` ⇒ 豁免到期（该去转 envelope 或改契约了）。
    `_DEF_LIVE` 是自检注入的"活锚"集合（夹具目录里没有真单库，不能让自检依赖真实单状态）。
    """
    did = (def_id or "").strip()
    if not did:
        return "no_anchor"
    if did in _DEF_LIVE:
        return "ok"
    m = re.fullmatch(r"DEF-(\d{8})-(\d{2})", did)
    if not m:
        return "missing"
    p = (root or ROOT) / "工作区" / "缺陷单" / f"{m.group(1)}-{m.group(2)}" / "缺陷单.md"
    if not p.is_file():
        return "missing"
    try:
        txt = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "missing"
    st = ""
    for ln in txt.splitlines()[:20]:
        if ln.strip().startswith("status:"):
            st = ln.split(":", 1)[1].strip()
            break
    return "closed" if st in ("closed", "accepted") else "ok"


def _bare_def_state(rel: str, root: Path | None = None) -> tuple[str, str, str]:
    """`(state, def_id, why)` —— 数据流 JSON 登记的**锚是否还活着**（DEF-20261026-41）。"""
    ent = BARE_JSON_REGISTRY.get(rel)
    if not isinstance(ent, dict):
        return "no_anchor", "", (ent if isinstance(ent, str) else "")
    why = str(ent.get("why") or "")
    did = str(ent.get("def") or "").strip()
    return _def_state_for(did, root), did, why


#: `--self-test` 用的"活锚"注入集合（夹具目录里没有真缺陷单库）。空集 = 现读磁盘。
_DEF_LIVE: set[str] = set()


#: `--help` 探测的最长容忍秒数：超过 ⇒ WARN「help 前面有重活」（比如模块级就在扫全库）。
#: 🔴 2026-10-20 复盘轮：**12 → 20 秒**。12s 在高负载/并发探测下会飘（同一批脚本空载 0 条、
#: 备份并发时 21 条，全是 13~15s）——"长期误报会训练人忽略告警"。20s 仍能抓住真有重活的
#: （历史上 `原始层质检.py --help` 是 **60s 超时**）；要更严用 `--help-max-secs` 显式给。
HELP_MAX_SECS = 20.0

#: 调用点扫描时**永远合法**的旗标（`_cli.guard` 与 argparse 都内建处理）。
UNIVERSAL_FLAGS = {"-h", "--help"}

#: md_tools 分派臂里的**已退役**子命令（允许不出现在 usage 首行，但必须出现在 usage 正文）。
DEPRECATED_SUBCOMMANDS = {"mirror"}

#: 调用点扫描面（相对 root）——只扫这些目录/后缀，避免把文档里的示例当成调用。
CALLER_SUFFIXES = (".py", ".ps1")

#: 负例/自检类调用方：它们**故意**传坏旗标断言 rc=2，不算生产调用点。
RE_NEGATIVE_CALLER = re.compile(r"(自检|tests?/|/test_|对拍|_self_test)")


# ────────────────────────────────────────────────────────────── 静态分析
def _read_text(p: Path) -> str:
    # 行尾统一成 LF：本仓 .rs/.py 混着 CRLF 与 LF（已知陷阱 7），
    # 判据里凡按 `\n` 锚定的正则都会在 CRLF 文件上假失败（md_tools 的 main.rs 正是 CRLF）。
    txt = p.read_bytes().decode("utf-8", "replace").lstrip("\ufeff")
    return txt.replace("\r\n", "\n").replace("\r", "\n")


def _parse_quiet(src: str) -> ast.AST:
    """`ast.parse` 的静默版。

    ⚠️ Python 3.12+ 起 `ast.parse` 会对源码里的**无效转义**（`scripts\\v2` 这种写在
    docstring 里的路径）发 `SyntaxWarning`，输出到本进程 stderr、文件名记为 `<unknown>`
    ⇒ 门禁日志里会混进几条来路不明的警告（2026-10-20 实测 3 条）。
    被扫的源码合规与否不由这些警告决定，这里统一吞掉。
    """
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(src)


def _is_flag(s: object) -> bool:
    """是不是一个旗标**令牌**（`--json` / `--no-raw` / `--日期`）。

    ⚠️ 别用 `startswith("--")` 判：源码里常出现 `"--limit 30 --json"` 这种"用法行"
    被当成一个常量（2026-10-20 首版就把这种串收进了白名单，F7 因此静默失效）。
    """
    return isinstance(s, str) and re.fullmatch(r"--[A-Za-z0-9_\u4e00-\u9fa5][A-Za-z0-9_\u4e00-\u9fa5-]*", s) is not None


def _flag_names_from_call(node: ast.Call, consts: dict | None = None) -> set[str]:
    """argparse 的 add_argument("--x") / `_cli` 守卫的 known=("--x",) 里出现的旗标。

    ⚠️ 2026-10-20 批 B 修：**位置参数**里放元组的写法（`guard_argv(("--json",), __doc__, …)`）
    此前完全没认（只看 `known=`/`value_flags=` 关键字）⇒ 夹具与一部分真实脚本的"声明集合"是空的，
    W9/W10 因此把"帮助提到的旗标"全判成 stale。现在：位置参数里的元组/列表/集合字面量都算，
    裸名字（`_KNOWN_FLAGS`）则到模块级常量表里查（`consts`）。
    """
    out: set[str] = set()

    def _take(v) -> None:
        if isinstance(v, (tuple, list, set)):
            out.update(x for x in v if _is_flag(x))

    for a in node.args:
        if _is_flag(a.value if isinstance(a, ast.Constant) else None):
            out.add(a.value)
            continue
        try:
            _take(ast.literal_eval(a))
        except Exception:                                        # noqa: BLE001
            if isinstance(a, ast.Name) and consts:
                _take(consts.get(a.id))
    for kw in node.keywords:
        if kw.arg in ("known", "value_flags"):
            try:
                _take(ast.literal_eval(kw.value))
            except Exception:                                    # noqa: BLE001
                if isinstance(kw.value, ast.Name) and consts:
                    _take(consts.get(kw.value.id))
    return out


def _is_guard_call(node: ast.Call) -> bool:
    """是不是在调「CLI 守卫」。

    ⚠️ 别用 `"guard" in 函数名`：2026-10-20 验收构造出 `pools_guard_live()` 这种**名字含 guard
    但什么都不做**的函数 ⇒ 判据把它当帮助路径、还真起进程跑主流程（判据成了事故源）。
    这里两条都认：① 名字是守卫家族（含 `_guard_*` 别名的常见写法）；② **签名对得上**
    （`known=` / `value_flags=` / `allow_positional=` 任一）—— 后者是结构证据，改个名字也还在。
    """
    name = getattr(node.func, "attr", None) or getattr(node.func, "id", None) or ""
    if name in ("guard", "guard_argv", "_guard", "_guard_argv") or name.startswith("_guard"):
        return True
    return bool({k.arg for k in node.keywords} & {"known", "value_flags", "allow_positional"})


def _declared_flags(tree: ast.AST) -> set[str]:
    """脚本自己**声明接受**的旗标集合。四个来源：常量表 / add_argument / `in argv` 比较 / index 取参。"""
    declared: set[str] = set()
    # 模块级常量表（`_KNOWN_FLAGS = ("--json",)`）—— 供"守卫按名字传白名单"的写法解析
    consts: dict[str, object] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            try:
                val = ast.literal_eval(node.value)
            except Exception:                                    # noqa: BLE001
                continue
            for t in node.targets:
                if isinstance(t, ast.Name) and isinstance(val, (tuple, list, set)):
                    consts[t.id] = val
    for node in ast.walk(tree):
        # ① `_KNOWN_FLAGS = ("--json", ...)` 这类常量表
        if isinstance(node, ast.Assign):
            names = [getattr(t, "id", "") for t in node.targets if isinstance(t, ast.Name)]
            if any("FLAG" in n.upper() for n in names):
                try:
                    vals = ast.literal_eval(node.value)
                except Exception:  # noqa: BLE001
                    vals = None
                if isinstance(vals, (tuple, list, set)):
                    declared.update(v for v in vals if _is_flag(v))
        # ①b getopt：`getopt.getopt(argv, "", ["json", "help"])` 的第三个实参是 longopts
        if isinstance(node, ast.Call):
            _nm = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if _nm in ("getopt", "gnu_getopt") and len(node.args) >= 3:
                try:
                    longs = ast.literal_eval(node.args[2])
                except Exception:                                # noqa: BLE001
                    longs = None
                if isinstance(longs, (list, tuple)):
                    declared.update(f"--{x}" for x in longs if isinstance(x, str))
        # ② argparse add_argument / 守卫 known=
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name == "add_argument":
                declared.update(_flag_names_from_call(node, consts))
            if _is_guard_call(node):
                declared.update(_flag_names_from_call(node, consts))
        # ③ `--x` 与 argv/args 比较（`in` / `==` / `index("--x")`）
        if isinstance(node, ast.Compare):
            sides = [node.left] + list(node.comparators)
            for i, side in enumerate(sides):
                if _is_flag(side.value if isinstance(side, ast.Constant) else None):
                    others = [s for j, s in enumerate(sides) if j != i]
                    # 另一侧不是纯字面量（变量/下标/属性）就认 —— 手写解析循环常写成
                    # `x == "--timeout"`（x 是 argv[i]），只看 "argv" 字样会漏（实测漏 7 个）
                    if any(not isinstance(s, ast.Constant) for s in others) or \
                            any("argv" in ast.dump(s) or re.search(r"\bargs\b", ast.dump(s)) for s in others):
                        declared.add(side.value)
        # ③b `argv.index("--only")` / `sys.argv.index("--x")`
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "index" and node.args:
            a0 = node.args[0]
            if _is_flag(a0.value if isinstance(a0, ast.Constant) else None):
                declared.add(a0.value)
        # ④ `argv[i] == "--x"` / `a.startswith("--x")`
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "startswith" and node.args:
            a0 = node.args[0]
            if _is_flag(a0.value if isinstance(a0, ast.Constant) else None) and a0.value != "--":
                declared.add(a0.value)
    return declared


def _argv_alias_names(tree: ast.AST) -> set[str]:
    """`argv` 的"别名"集合：`args = sys.argv[1:]` / `for a in argv:` / `x = argv[i]` 里的变量名。

    手写解析器常用它们做 `if a in ("-h","--help")` —— 不认这些名字就会把真帮助路径判红
    （2026-10-20 加固后实测：`日志.py` / `缺陷单.py` / `知识库源存档.py` 被误判）。
    """
    names: set[str] = {"argv", "args"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, (ast.Subscript, ast.Attribute, ast.Call)):
            if "argv" in ast.dump(node.value):
                names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        if isinstance(node, ast.For) and "argv" in ast.dump(node.iter):
            if isinstance(node.target, ast.Name):
                names.add(node.target.id)
            elif isinstance(node.target, ast.Tuple):
                names.update(e.id for e in node.target.elts if isinstance(e, ast.Name))
    return names


def static_facts(path: Path, root: Path) -> dict:
    """单个文件的静态事实（不执行任何东西）。"""
    rel = path.relative_to(root).as_posix()
    rec = dict(rel=rel, lines=0, parse_error="", help_path="", declared=[], reconf=False,
               json_flag=False, schema_lit=False, schema_strong=True, entry=False,
               guard_scope="", imported_by=[], doc_first="", reject_path=False)
    try:
        src = _read_text(path)
    except OSError as e:
        rec["parse_error"] = f"读取失败: {e}"
        return rec
    rec["lines"] = src.count("\n") + 1
    try:
        tree = _parse_quiet(src)
    except SyntaxError as e:
        rec["parse_error"] = f"{e.msg} @L{e.lineno}"
        return rec

    imports_cli = False
    guard_call = False
    guard_scope = ""
    guard_func = ""          # 守卫若在普通函数里，记函数名（用于判"这个函数会不会被调到"）
    argparse_import = False
    argparse_parser = False      # 见过 `ArgumentParser(...)` 构造
    argparse_parse = False       # 见过 `parse_args()/parse_known_args()` 调用
    argparse_strict = False      # 用的是 `parse_args()`（未知旗标**必然**被拒，不看报错文案也成立）
    getopt_import = False        # `import getopt`
    getopt_called = False        # 真调了 `getopt.getopt(...)` / `gnu_getopt(...)`
    getopt_err_lit = False       # 源码有 `GetoptError` 字面量（还要配合 try/except 才算数）
    reconf = False
    json_flag = False
    schema_lit = False
    #: 「envelope 证据**够硬**」= `schema` 出现在**结构位置**（dict 键 / `["schema"]` 下标 /
    #: `schema=` 关键字 / 共享 helper 名）。`schema_lit` 则是"源码里出现过这个字符串常量"，
    #: 它会把**文档字符串里举的例子**也算成证据（DEF-20261026-41 的假绿通道，2026-10-27 修）。
    schema_strong = False
    entry = False
    help_cmp = False
    reject_lit = False
    argv_used = False
    exit_used = False

    def _walk_scope(node, scope, func_name=""):
        nonlocal guard_call, guard_scope, guard_func
        for ch in ast.iter_child_nodes(node):
            s, fn = scope, func_name
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                s, fn = "func", ch.name
            elif isinstance(ch, ast.If) and "__name__" in ast.dump(ch.test):
                s, fn = "main_guard", ""
            if isinstance(ch, ast.Call) and _is_guard_call(ch):
                guard_call = True
                # 只记第一次出现的更"危险"作用域：module 级最高危
                if guard_scope in ("", "func", "main_guard") and s == "module":
                    guard_scope = "module"
                elif guard_scope == "":
                    guard_scope = s
                    guard_func = fn
            _walk_scope(ch, s, fn)

    argv_names = _argv_alias_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "_cli":
                imports_cli = True
            if node.module == "getopt":
                getopt_import = True
            if node.module in ("argparse", "getopt"):
                # 2026-10-20 验收抓到的**假红**：`from argparse import ArgumentParser` 与
                # `import argparse` 等价，首版只认后者 ⇒ 合规 CLI 被判 F2+F6 红。
                if node.module == "argparse":
                    argparse_import = True
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "argparse":
                    argparse_import = True
                if a.name == "getopt":
                    getopt_import = True
                if a.name == "_cli":
                    imports_cli = True
        if isinstance(node, ast.Call):
            nm = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if nm in ("parse_args", "parse_known_args"):
                argparse_parse = True
            if nm == "parse_args":
                argparse_strict = True
            if nm == "ArgumentParser":
                argparse_parser = True
            if nm in ("getopt", "gnu_getopt"):
                getopt_called = True
            if nm == "reconfigure":
                # 🔴 只认 **AST 里的真调用**、且 `encoding=` 值确实是 utf-8：
                #    · 2026-10-20 对抗审查 G3：首版用源码正则 ⇒ **注释里写一句也算兜底**（假绿）；
                #    · G4：`reconfigure(encoding="gbk")` 也算兜底 ⇒ 反而把流钉死在 GBK。
                #    值是非常量（变量）时无法判定，按"存疑"放过但由判据输出告警。
                for kw in node.keywords:
                    if kw.arg != "encoding":
                        continue
                    v = kw.value
                    if isinstance(v, ast.Constant) and isinstance(v.value, str):
                        if "utf" in v.value.lower():
                            reconf = True
                    else:
                        reconf = True          # 变量/表达式：无法静态证伪，交给人看
            # envelope 由公共 helper 打出（`_common.emit_verdict` 等）也算"走了 envelope"：
            # 判据看的是**契约**，不是 `"schema"` 这七个字符落在哪个文件里。
            # 🔴 2026-11-03 加 `emit_envelope` / `emit_subcommands_json` / `_emit`：
            #    门禁「跨域写登记」D3 要求「JSON envelope」只有**一份实现**（`_cli.emit_envelope`），
            #    于是把自造 envelope 改成调用共享层**正是正解** —— 但那份源码里没有 `"schema"` 字面
            #    （契约由 `_cli` 打），F12 就把它判红了（实测 `scripts/v2/沟通台账.py`）。
            #    这不是放宽：调用**唯一共享实现**比"本文件里出现过 schema 字符串"更硬。
            if nm in ("emit_verdict", "emit_ok", "emit_fail", "emit", "envelope",
                      "emit_envelope", "emit_subcommands_json", "_emit", "emit_json"):
                schema_lit = True
                schema_strong = True
            # `json.dumps(dict(schema=SCHEMA, …))` 这种**关键字**写法也算（只查字面量会漏）
            if any(kw.arg == "schema" for kw in node.keywords):
                schema_lit = True
                schema_strong = True
            if nm in ("exit", "SystemExit"):
                exit_used = True
        if isinstance(node, ast.Attribute) and node.attr == "argv":
            argv_used = True
        if isinstance(node, ast.Constant):
            if node.value == "--json":
                json_flag = True
            if node.value == "schema":
                schema_lit = True
        # `schema` 的**结构位置**（DEF-20261026-41 的假绿通道：文档字符串里举例也算 Constant）
        if isinstance(node, ast.Dict):
            for _k in node.keys:
                if isinstance(_k, ast.Constant) and _k.value == "schema":
                    schema_strong = True
        if isinstance(node, ast.Subscript):
            _sl = node.slice
            if isinstance(_sl, ast.Constant) and _sl.value == "schema":
                schema_strong = True

                if node.value in ("GetoptError",):
                    getopt_err_lit = True
        if isinstance(node, ast.Compare):
            # 🔴 literal 帮助路径必须是**与 argv 的比较**（`a in ("-h","--help")` / `sys.argv[1:] == ["--help"]`
            #    / `for a in argv: if a in ("-h","--help")`）。2026-10-20 对抗审查 G1：
            #    首版"Compare 子树里出现 --help 常量就认" ⇒ 无关的 `ln.strip() == "--help"` 也算，
            #    于是判据**真起进程把主流程跑**了 —— 判据自己成了事故源。
            sides = [node.left] + list(node.comparators)
            # 旗标字面量可能在 Tuple 里（`a in ("-h","--help")`）⇒ 对整棵子树找，而不是只看直接两侧
            flag_side = any(isinstance(x, ast.Constant) and x.value in ("--help", "-h")
                            for s in sides for x in ast.walk(s))
            other_argvish = False
            for s in sides:
                if isinstance(s, ast.Constant):
                    continue
                d = ast.dump(s)
                if "argv" in d or re.search(r"\bargs\b", d):
                    other_argvish = True
                # `for a in argv:` 这类循环变量也算（`日志.py::_parse` 就是 `if a in ("-h","--help")`）
                if any(isinstance(x, ast.Name) and x.id in argv_names for x in ast.walk(s)):
                    other_argvish = True
            if flag_side and other_argvish:
                help_cmp = True
        if isinstance(node, ast.If) and "__name__" in ast.dump(node.test):
            entry = True

    _walk_scope(tree, "module")
    # 守卫写在普通函数里（`def main(): guard_argv(...)` 是本仓常见写法）时，**该函数必须能从
    # `__main__` 块/模块级被调到**，否则等于没接线（2026-10-20 加固后实测：`lake视图路径.py`
    # 就是 `main()` 第一行调守卫 —— 只看"在不在 __main__"会误判红）。
    called_from_entry: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "__name__" in ast.dump(node.test):
            for x in ast.walk(node):
                if isinstance(x, ast.Call):
                    nm = getattr(x.func, "id", None) or getattr(x.func, "attr", None)
                    if nm:
                        called_from_entry.add(nm)
    declared = _declared_flags(tree)
    # ── 两条"字符串 ≠ 代码"的收口（2026-10-20 对抗审查 N1/N4）──
    # ① `import getopt` 但从不调用 / 只有 `"GetoptError"` 常量 ⇒ **不能**算帮助/拒绝路径；
    #    必须真调 `getopt.getopt(...)`（或 gnu_getopt）**且**有 `except …GetoptError` 分支。
    getopt_try = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            for h in node.handlers:
                if h.type is not None and "GetoptError" in ast.dump(h.type):
                    getopt_try = True
        # ② "未知参数" 这类文案必须落在**报错语句的实参**里（print/raise/异常构造），
        #    不能只是某处的一个常量（否则 `_UNKNOWN_HINT = "未知参数"` 就能骗过 F6 静态）。
        if isinstance(node, ast.Call):
            nm = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if nm in ("print", "write", "fail", "error", "emit_fail", "warn", "out",
                      "SystemExit", "RuntimeError", "ValueError", "Exception"):
                # 用 `ast.unparse` 取整条调用的**源码文本**：这样 f-string（JoinedStr）里的
                # "未知参数 {x}" 也认得出来（2026-10-20 复验 N4 的同一类：只看 Constant 会漏）。
                try:
                    src_txt = ast.unparse(node)
                except Exception:                                  # noqa: BLE001
                    src_txt = ""
                if "未知参数" in src_txt or "unrecognized" in src_txt.lower():
                    reject_lit = True
    getopt_ok = bool(getopt_import and getopt_called and getopt_try)
    # `--json` 只能按**自己声明的**判（2026-10-20 修正）：很多脚本源码里出现 "--json"
    # 其实是在 subprocess 里调**别的**工具（`alpha check --json` / `strategy backtest --json`），
    # 首版按"源码出现即算"给出 10 条 W1 假红。
    rec.update(
        imports_cli=imports_cli, guard=guard_call, guard_scope=guard_scope, argparse=argparse_import,
        argparse_ok=bool(argparse_parser and argparse_parse), getopt_ok=getopt_ok,
        argparse_strict=argparse_strict,
        reconf=reconf, json_flag=("--json" in declared), schema_lit=schema_lit,
        schema_strong=schema_strong,
        entry=entry, help_cmp=help_cmp, argv_used=argv_used, reject_path=reject_lit,
        exit_used=exit_used,
        declared=sorted(declared),
        imports=sorted({n.module for n in ast.walk(tree)
                        if isinstance(n, ast.ImportFrom) and n.module}
                       | {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}),
    )
    # 帮助路径优先级：真装了 argparse 并 parse > 守卫（且**必须在模块级或 __main__ 里**，
    # 埋在普通函数里的守卫无法证明会被调用）> getopt+GetoptError > 与 argv 比较的 literal。
    guard_ok = guard_call and (guard_scope in ("module", "main_guard")
                               or (guard_scope == "func" and guard_func in called_from_entry))
    if rec["argparse_ok"]:
        rec["help_path"] = "argparse"
    elif guard_ok:
        rec["help_path"] = "_cli"
    elif getopt_ok:
        rec["help_path"] = "getopt"
    elif help_cmp:
        rec["help_path"] = "literal"
    else:
        rec["help_path"] = ""
    # 是否"CLI 面"：有参数面证据之一即算
    rec["is_cli"] = bool(rec["help_path"] or rec["json_flag"] or rec["argv_used"] or rec["declared"])
    rec["doc_first"] = (_doc_first_line(tree) or "").strip()
    rec["subcommands"] = _subcommands_decl(tree)
    return rec


def rel_of(p: Path) -> str:
    """相对仓根的 posix 路径（报错用；不在仓内就返回原名）。"""
    try:
        return p.resolve().relative_to(ROOT).as_posix()
    except Exception:                                              # noqa: BLE001
        return str(p)


def _subcommands_decl(tree: ast.AST) -> list[tuple[str, str]]:
    """模块级 `SUBCOMMANDS = (("name", "summary"), …)` 的声明（没有就返回空）。"""
    out: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(getattr(t, "id", "") == "SUBCOMMANDS" for t in node.targets):
            continue
        try:
            val = ast.literal_eval(node.value)
        except Exception:                                        # noqa: BLE001
            return []
        if isinstance(val, (tuple, list)):
            for item in val:
                if isinstance(item, (tuple, list)) and len(item) == 2 and isinstance(item[0], str):
                    out.append((item[0], str(item[1])))
    return out


def _doc_first_line(tree: ast.AST) -> str:
    doc = ast.get_docstring(tree) or ""
    for ln in doc.splitlines():
        if ln.strip():
            return ln.strip()
    return ""


# ──────────────────────────────────────────────────── 调用点旗标（F7 安全网）
#: `docker run` 的编排旗标：出现在同一 argv 里只属于容器，不属于被调脚本（DEF-20261028-04 假红）。
_DOCKER_FLAGS = frozenset({"--rm", "--entrypoint", "--name", "--network", "--detach",
                           "--privileged", "--restart", "--user", "--workdir", "-it", "-d"})


def _flags_direct(node: ast.AST) -> set[str]:
    """只取**直接元素**里的旗标字面量（List/Tuple/Set 的元素）。

    刻意不递归：`门禁.py::GATES` 是**一个巨大的 List**，里面每个域都带自己的旗标；
    递归等于把所有旗标算给所有脚本（首版实测就是这样把 F7 变成噪音的）。

    遇到字面量 `"--"` **立即停**：那是"后面交给被包裹命令"的分隔符 ——
    `备份删除窗口.py` 的 `[PY, …日更机械.py, "--with-lock", …, "--", MD, "lake-maintain", "--compact", …]`
    里 `--compact` 属于 `md_tools lake-maintain`，不属于 `日更机械.py`（首版把它算成 F7 红）。
    """
    out: set[str] = set()
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        _is_docker_argv = any(
            isinstance(e, ast.Constant) and e.value == "docker" for e in node.elts)
        for e in node.elts:
            if isinstance(e, ast.Constant) and e.value == "--":
                break
            if _is_flag(e.value if isinstance(e, ast.Constant) else None):
                # 🔴 2026-10-28（DEF-20261028-04 误报）：`["docker","run","--rm","--entrypoint",
                #    "python", img, runner]` 里的 `--rm/--entrypoint` 属于 **docker**，不属于
                #    被调脚本（runner 变量指向 …/run_all.py）⇒ 曾把这两面旗标算给
                #    `scripts/v2/质检/run_all.py`，F7 假红。判据：同一 argv 里出现字面量
                #    `docker` ⇒ 容器编排旗标不计入被调脚本。
                if _is_docker_argv and e.value in _DOCKER_FLAGS:
                    continue
                out.add(e.value)
    return out


def _script_names_in(node: ast.AST, targets: dict[str, str]) -> set[str]:
    """这个表达式子树里出现的**脚本文件名**（按 basename 精确匹配）。

    ⚠️ 必须按 basename 精确比：`原始层.py` 是 `补拉原始层.py` 的子串 ——
    首版用 `name in line` 把后者的旗标全算到了前者头上（实测 7 条假红）。
    """
    out: set[str] = set()
    for ch in ast.walk(node):
        if isinstance(ch, ast.Constant) and isinstance(ch.value, str):
            base = ch.value.replace("\\", "/").rsplit("/", 1)[-1]
            if base in targets:
                out.add(base)
    return out


def _looks_like_argv(node: ast.AST) -> bool:
    """这个表达式像不像**一次命令行调用**的 argv 构造。

    为什么需要它：`挂载硬编码收敛.py::BASELINE` / `注册表同构判据.py::SOURCES` 是**数据表**，
    表里既有脚本文件名又有 dict 元素；不设这道门 ⇒ 真仓 100+ 条 W8 噪音（首次加固实测）。
    判据：出现解释器/可执行标记 —— `PY`/`PYTHON`/`EXE` 变量、`*.exe`/`python` 字面量、
    `sys.executable`、或本仓编排器的 `P(...)`/`Q(...)` 助手。
    """
    for ch in ast.walk(node):
        if isinstance(ch, ast.Constant) and isinstance(ch.value, str):
            v = ch.value.strip().lower()
            if v.endswith(".exe") or v in ("python", "python.exe", "py"):
                return True
        if isinstance(ch, ast.Name) and ch.id in ("PY", "PYTHON", "EXE"):
            return True
        if isinstance(ch, ast.Attribute) and ch.attr in ("executable",):
            return True
        if isinstance(ch, ast.Call) and getattr(ch.func, "id", "") in ("P", "Q"):
            return True
    return False


def _is_spawn_call(node: ast.Call) -> bool:
    """这个 `Call` 是"起进程"吗（`subprocess.run/Popen/check_call/check_output` 等）？

    只用于 `collect_called_flags` 的调用点判定：**argv 只有在被喂给起进程函数时才算命令**。
    覆盖三种本仓写法：`subprocess.run(...)` / `sp.run(...)`（别名）/ 裸 `run(...)`（`_cli` 风格的助手）。
    """
    f = node.func
    name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
    return name in {"run", "Popen", "call", "check_call", "check_output", "spawn", "execv", "system"}


def collect_called_flags(root: Path, scripts: dict[str, str]) -> tuple[dict[str, list[str]],
                                                                      dict[str, list[str]]]:
    """扫调用方，收集"某个脚本被传了哪些旗标"，以及**判不出旗标的调用点**。

    `scripts` = {相对路径: 文件名}。判据口径（两种仓内调用风格都覆盖，且都不跨表达式）：
      · `P("落地", "加密日更.py") + ["--symbols", "all"]`  → BinOp：左侧给名字、右侧给旗标
      · `("CLI体检", [str(ROOT / … / "CLI体检.py"), "--check"], …)` → List：名字在子表达式里、旗标直接列出
    自指（脚本自己源码里的字面量）不计；`.ps1` 计划任务按**同行**匹配（一行一条命令）。

    返回 `(hits, unknown)`；`unknown` = 名字命中、但参数形态**静态判不出**（`+EXTRA` / `*MORE` /
    `**kwargs` / 变量）的调用点 —— 2026-10-20 对抗审查 G7：这种形态下"没扫到旗标"不等于"没传旗标"，
    必须至少报 WARN（安全网宁可吵不可漏）。
    """
    targets = {name: rel for rel, name in scripts.items()}
    hits: dict[str, set[str]] = {rel: set() for rel in scripts}
    unknown: dict[str, set[str]] = {rel: set() for rel in scripts}
    for base in ("scripts", "apps"):
        b = root / base
        if not b.is_dir():
            continue
        for p in b.rglob("*"):
            if p.suffix not in CALLER_SUFFIXES or not p.is_file() or "__pycache__" in p.parts:
                continue
            rel_self = p.relative_to(root).as_posix()
            # 负例/自检类调用方（本仓惯例：`自检*.py` / `tests/`）故意传坏旗标断言 rc=2，
            # 不能当成"生产调用点"（2026-10-20 对抗审查 R2 的假红）。
            if RE_NEGATIVE_CALLER.search(rel_self):
                continue
            try:
                txt = _read_text(p)
            except OSError:
                continue
            if p.suffix == ".ps1":
                for ln in txt.splitlines():
                    # 🔴 2026-11-02（幕僚预设轮实测）：**PS1 的注释行不是调用点** ——
                    #    `安装编排任务.ps1` 的验收提示注释里写着
                    #    `%PY% scripts\v2\日志.py list --command 日更机械 --limit 5`，
                    #    旧实现按"同行出现脚本名就收旗标"把它算成 F7 调用点，导致
                    #    「CLI 契约」域对 `日志.py` 报「调用点传了未声明旗标 --command/--limit」
                    #    （提交 5238d4e 2026-11-02 13:21 引入；该行是**注释**，不是命令）。
                    #    口径：跳过 `#` 注释行 —— 与 `.py` 分支"只认 AST 里的 argv 构造"对齐。
                    if ln.lstrip().startswith("#"):
                        continue
                    for name, rel in targets.items():
                        if rel == rel_self:
                            continue
                        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", ln):
                            hits[rel].update(f for f in re.findall(r"--[A-Za-z0-9_\u4e00-\u9fa5-]+", ln)
                                             if f not in UNIVERSAL_FLAGS)
                continue
            try:
                tree = _parse_quiet(txt)
            except SyntaxError:
                continue
            # 🔴 2026-11-18（DEF-20261111-02 现场）：**只有真正被喂给"起进程"的 argv 才算调用点**。
            #    起因：`scripts/v2/质检/研究工场体检.py::check_memory_gate()` 里有一张"源码必须含这些
            #    字面量"的清单 `need = ["_memory_gate", "内存守卫.py", "PROD_WINDOWS", "--ignore-memory"]`
            #    —— 旧实现按"任意 List 里出现脚本名就收旗标"，把它判成 `内存守卫.py` 的调用点，
            #    于是「CLI 契约」域 F7 报「调用点传了未声明旗标 --ignore-memory」（假红：那是断言清单，
            #    不是命令）。判据口径本来就写着"**不跨表达式**"（见 docstring），这里把口径落实：
            #    候选节点必须有祖先 `ast.Call`，且该调用是 subprocess.run/Popen/chECK_* 之类的起进程调用。
            #    ⚠️ 这不是放宽：真调用点（inline 传给起进程函数）照旧全收；被排除的是"存起来的字符串表"。
            parents: dict[int, ast.AST] = {}
            for _par in ast.walk(tree):
                for _ch in ast.iter_child_nodes(_par):
                    parents[id(_ch)] = _par

            def _spawn_ancestor(_n: ast.AST) -> bool:
                _cur = parents.get(id(_n))
                while _cur is not None:
                    if isinstance(_cur, ast.Call) and _is_spawn_call(_cur):
                        return True
                    _cur = parents.get(id(_cur))
                return False

            for node in ast.walk(tree):
                if not isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.BinOp, ast.Call)):
                    continue
                names = _script_names_in(node, targets)
                if not names:
                    continue
                if not _spawn_ancestor(node):
                    continue
                flags = _flags_direct(node)
                if not flags and isinstance(node, ast.BinOp):
                    flags = _flags_direct(node.left) | _flags_direct(node.right)
                # "判不出旗标"只认**真正不可判**的形态：`*MORE` 展开 / 裸变量元素 / `**kwargs` 字典 /
                # f-string 拼出来的参数。⚠️ 别把 `str(ROOT / "x.py")`、`Path(...)` 这种"包一层取路径"
                # 当成不可判 —— 那是本仓列表参数的标准写法（首版这么判 ⇒ 真仓 102 条 W8 噪音）。
                _elems = node.elts if isinstance(node, (ast.List, ast.Tuple, ast.Set)) else []
                has_dynamic = any(isinstance(x, (ast.Starred, ast.Dict, ast.JoinedStr)) for x in _elems) \
                    or any(isinstance(x, ast.Starred) for x in ast.iter_child_nodes(node)) \
                    or (isinstance(node, ast.BinOp) and isinstance(node.right, ast.Name))
                for base_name in names:
                    rel = targets[base_name]
                    if rel == rel_self:
                        continue
                    if flags:
                        hits[rel].update(f for f in flags if f not in UNIVERSAL_FLAGS)
                    elif has_dynamic and _looks_like_argv(node):
                        unknown[rel].add(f"{rel_self}:{getattr(node, 'lineno', '?')}")
    return ({k: sorted(v) for k, v in hits.items()},
            {k: sorted(v) for k, v in unknown.items()})


# ────────────────────────────────────────────────────────── 动态探测
def _run(argv: list[str], timeout: float, cwd: Path) -> dict:
    """起子进程并限时收尾；超时**杀整棵进程树**（避免残留 duckdb 子进程）。"""
    env = dict(os.environ)
    env.pop("PYTHONIOENCODING", None)      # 故意不兜底：要抓到 GBK 管道下的编码崩溃
    env["PYTHONUTF8"] = "0"
    # 🔴 2026-11-11（DEF-20261110-11 现场抓到）：**解释器告警不是 CLI 契约**。
    #    `加密质检.py:3752` 的 docstring 里有 `\*` ⇒ 首次编译吐 SyntaxWarning 到 stderr
    #    ⇒ F16 判成"帮助往 stderr 写"。更糟的是它**只在 pyc 未命中时出现**：同一份代码
    #    第一次跑红、第二次跑绿 —— 判据随字节码缓存摆，这是典型的假红/假绿同源。
    #    ⇒ 探针统一静默告警（真帮助跑到 stderr 的公司照旧被抓）。
    env["PYTHONWARNINGS"] = "ignore"
    t0 = time.time()
    proc = None
    try:
        kwargs: dict = dict(cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(argv, **kwargs)  # noqa: S603
        out, err = proc.communicate(timeout=timeout)
        rc = proc.returncode
        timedout = False
    except subprocess.TimeoutExpired:
        timedout = True
        rc = None
        out = err = b""
        if proc is not None:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=15)
                else:                                   # pragma: no cover —— 本仓只跑 Windows
                    proc.kill()
            except Exception:  # noqa: BLE001 —— 杀不掉也不影响结论（已判超时）
                pass
            try:
                proc.communicate(timeout=5)
            except Exception:  # noqa: BLE001
                pass
    except OSError as e:                              # 解释器缺失等
        return dict(rc=None, out="", err=str(e), secs=time.time() - t0, timedout=False, os_error=True)
    return dict(rc=rc, out=out.decode("utf-8", "replace"), err=err.decode("utf-8", "replace"),
                secs=round(time.time() - t0, 2), timedout=timedout, os_error=False)


#: 「--help 输出像不像用法」：含 `用法`/`usage`，或至少提到一个 `--旗标`。
_USAGE_PAT = re.compile(r"(用法|\busage\b|Usage\b)", re.I)
#: 从 `--help` 文本里抽旗标 token（`--x` / `--x-value`，含中文旗标）。
_FLAG_TOKEN = re.compile(r"(?<![\w-])--[A-Za-z0-9_\u4e00-\u9fa5][A-Za-z0-9_\u4e00-\u9fa5-]*")
#: `usage:` 行里的子命令组（argparse 子解析器生成的 `{a,b,c}`），用于识别**子命令式 CLI**：
#: 这种入口的能力旗标挂在各子命令上，根 `--help` 看不到（F20/F21 据此降为 W22 待核）。
_SUB_USAGE = re.compile(r"\{[^{}]*, *[^{}]*\}")

#: 帮助里"提到但脚本不接受"的**允许**情形（登记制，每条要有理由）：
#: ① 子命令式 CLI：旗标定义在各子命令解析器里，顶层白名单看不到（→ 由 F13 `help --json` 管）；
#: ② 帮助里举例说明了**别的命令**的旗标（如 `lake-maintain --compact`、`日更机械 --with-lock`）。
#: ⚠️ 2026-11-30（DEF-20261110-18）：原来的 4 条「退役族」条目已删，**已改判红，不再登记放行**
#:    （F23：帮助里教 `--force-legacy` ⇒ FAIL，仅退役通道本体可说明自己的逃生口）。
HELP_SCOPE_EXEMPT: dict[str, str] = {
    "scripts/v2/远端部署.py": "argparse 子命令式（bootstrap/ssh/put/load/key-check/proxy-install）——"
                              "`--remote-dir`/`--timeout`/`--bin` 只出现在**子命令**的 help 里，"
                              "顶层 `--help` 按 argparse 惯例只列子命令名 ⇒ W9 的顶层比较对它不适用",
    "scripts/v2/日志.py": "子命令式（list/tail/stats/grep/prune），旗标在各子命令解析器里",
    "scripts/v2/回看.py": "子命令式（archive/ledger/review），argparse 子解析器",
    "scripts/v2/复盘.py": "子命令式（dev/prod/ledger），argparse 子解析器",
    "scripts/v2/缺陷单.py": "子命令式（new/list/show/close/…），手写 cmd_* 解析",
    "scripts/v2/质检/门禁.py": "自身无旗标，帮助里列的是**各域判据**的参数",
    "scripts/v2/质检/因子组合层.py": "透传 alpha 的旗标（本脚本不直接解析）",
    "scripts/v2/质检/日更自动化体检.py": "透传 日更机械/run_all 的旗标",
    "scripts/v2/质检/研报质检.py": "argparse 子命令式（R1~R8 分组参数）",
    "scripts/v2/质检/CLI体检.py": "自身帮助里举例提到目标脚本的旗标（--check/--self-test 等）",
    "scripts/v2/原始层.py": "帮助正文提到 `patch(reason=…)` 等库 API 参数",
    "scripts/v2/adata.py": "帮助里给的是**例子里目标命令**的旗标（--fast/--symbols）",
    "scripts/v2/备份删除窗口.py": "帮助里提到 `md_tools lake-maintain --compact`（别的命令）",
    "scripts/v2/日更机械.py": "帮助里提到 `--with-lock` 等**包装命令**的旗标；`--with-` 是行内断词",
    "scripts/v2/落地/中证成分区间重建.py": "帮助里提到 `业务层重建.py --domain`（别的命令）",
    "scripts/v2/落地/加密日更.py": "帮助里提到 `日更机械 --with-lock`（别的命令）",
    "scripts/v2/落地/加密维持保证金档位.py": "帮助里给的是**输出文件字段**与上游命令参数",
    "scripts/v2/落地/复权因子落地.py": "帮助里说明 `--date` 是**别名/历史写法**（本脚本只收 `--日期`）",
    "scripts/v2/补拉原始层.py": "帮助里提到加密域的 `--budget`（别的命令）",
    "scripts/v2/质检/期货平今平昨对拍.py": "已按 W10 修正：帮助不再承诺 --json（保留登记防回归）",
    "scripts/v2/质检/期货强平对拍.py": "已按 W10 修正：帮助不再承诺 --json（保留登记防回归）",
    "scripts/v2/质检/暖机声明同步.py": "已按 W10 修正：帮助不再承诺 --json（保留登记防回归）",
    "scripts/v2/质检/门禁可信度.py": "帮助里说的是**门禁运行档**（--fast/--only 属 门禁.py），本脚本不接受",
    "scripts/v2/质检/加密重建对拍.py": "帮助里的 `--verify` 是**传给 加密重建.py** 的旗标（本脚本内部调用它），不是本脚本参数；`--full` 已接受（与缺省等价）",
}

#: 已退役旗标：**只在退役通道本体**允许出现在帮助里（2026-11-30，DEF-20261110-18）。
#: 来由：把"帮助里教退役旗标"登记进 HELP_SCOPE_EXEMPT = 登记型假绿；
#: 现在由 F23 判红，例外只留"退役脚本说明自己的逃生口"这一种。
RETIRED_FLAGS: frozenset[str] = frozenset({"--force-legacy"})
RETIRED_FLAG_HOME: frozenset[str] = frozenset({"scripts/v2/落地/财务公告流.py"})

#: 「未知旗标被拒」的证据：**报错里点名了那个旗标**，或明确说"不认/未知"。
#: ⚠️ 不能只看 `bad_args` —— 本仓 `bad_args` 也用于"缺必填值"，rc=2 可能来自别的原因
#: （2026-10-20 对抗审查 G6 的 `bogus_rc_coincidence` 夹具就是这么骗过首版的）。
_REJECT_PAT = re.compile(r"(未知参数|未知旗标|unrecognized|unknown (option|argument)|"
                         r"invalid option|no such option|not recognized)", re.I)


def probe_entry(path: Path, root: Path, timeout: float, subcommands=()) -> dict:
    """对一个脚本做两条动态探测（调用方必须已确认静态通过 —— 见模块 docstring）。"""
    res = {}
    r = _run([PY, str(path), "--help"], timeout, root)
    hello = (r["out"] + r["err"]).strip()
    res["help"] = dict(rc=r["rc"], secs=r["secs"], timedout=r["timedout"], os_error=r["os_error"],
                       empty=not hello,
                       # 🔴 2026-10-27（DEF-20261023-05 A）：**流路由**要看两个流各自多少字节，
                       #    合并成一个 `hello` 就看不出「帮助全打到 stderr」——
                       #    而那正是缺陷原文（`cmd --help > f.txt` 拿不到内容）。
                       out_bytes=len(r["out"].encode("utf-8")),
                       err_bytes=len(r["err"].encode("utf-8")),
                       # 🔴 2026-10-20 复盘：**只认「用法/usage」行**。
                       #    上一版还允许"至少提到一个 --旗标"就过关 —— 实测 129 个入口里 **12 个
                       #    纯靠这条通过**（帮助是一段说明、根本没有用法），那等于没判。
                       #    argparse 生成的首行是 `usage: …`，docstring 式帮助必须自己写「用法：」。
                       has_usage=bool(_USAGE_PAT.search(hello)),
                       mentioned=sorted(set(_FLAG_TOKEN.findall(hello))),
                       # `head` = 前 600 字符：只有它能看见 argparse 多行 usage 里的
                       # `{a,b,c}` 子命令组（2026-11-30，DEF-20261110-11：远端实盘的组名在第二行，
                       # 只看首行会把它误判成"单层 CLI 缺 --json"）。
                       head=hello[:600] if hello else "",
                       sample=hello.splitlines()[0][:120] if hello else "")
    r2 = _run([PY, str(path), "--bogus-flag-cli-check"], timeout, root)
    btxt = (r2["err"] or r2["out"]).strip()
    if subcommands:
        r3 = _run([PY, str(path), "help", "--json"], timeout, root)
        env = None
        for ln in (r3["out"] or "").splitlines():
            ln = ln.strip()
            if ln.startswith("{"):
                try:
                    env = json.loads(ln)
                except Exception:                                # noqa: BLE001
                    env = None
        names = None
        rows = ((env or {}).get("data") or {}).get("commands") if env else None
        if isinstance(rows, list):
            names = sorted(str((x or {}).get("name") if isinstance(x, dict) else x) for x in rows if x)
        res["sub_help"] = dict(rc=r3["rc"], parsed=bool(env), commands=names, timedout=r3["timedout"])
    res["bogus"] = dict(rc=r2["rc"], secs=r2["secs"], timedout=r2["timedout"],
                        os_error=r2["os_error"],
                        # 强证据：报错里**点名**了传进去的那个旗标；弱证据：明确说不认/未知
                        reject_msg=(("--bogus-flag-cli-check" in btxt)
                                    or bool(_REJECT_PAT.search(btxt))),
                        sample=btxt.splitlines()[-1][:160] if btxt else "")
    return res


# ── 帮助与流路由探针（2026-10-27，DEF-20261023-05 的 A/B/C/C'）───────────────────
# 为什么需要**登记式**探针：F5 只判「`--help` 有输出且像用法」、F6 只判「未知旗标 rc=2」，
# 而本单暴露的四件事都**不在**这两条的判据面里，且只有真起进程才看得见：
#   ① A  `--help` 打到 stderr ⇒ `cmd --help > f.txt` 拿到空文件（`--help | less` 同理）；
#   ② B  `--json` 时人读视图没静音 ⇒ 合并流后只能"取末行"解析信封（脆；prod 验收实测 1476 B 噪声）；
#   ③ C  值域/格式错走 rc=3（内部错）+ traceback，而不是 rc=2 bad_args；
#   ④ C' 带子命令的脚本 `xxx list --help` 与根 `--help` **逐字节相同**（子命令作用域缺失）。
# ⚠️ 探针**必须便宜**（门禁快档每次都跑）：只登记**实测** 0.x~6 秒级、纯只读的调用；
#    重活命令（`日志.py stats` 要扫全库、`CLI体检.py --json` 自己就是分钟级）一律不许进表。
# ⚠️ 探针的目标文件不存在时**跳过**（自检夹具树里通常没有这些文件；这不是"跳过判据"，
#    真实仓里 6 个目标全存在，缺失会被 F11 注册表核对抓）。
ROUTE_PROBES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # F17：`--json` 必须**独占 stdout**（整段可一次 json.loads）且 stderr 为空
    ("scripts/v2/日志.py", ("list", "--limit", "1", "--json")),
    ("scripts/v2/路径.py", ("--json",)),
    ("scripts/v2/质检/磁盘水位.py", ("--json",)),
    ("scripts/v2/质检/跨盘一致性.py", ("--json",)),
    ("scripts/v2/内存守卫.py", ("--check", "--json")),
    ("scripts/v2/缺陷单.py", ("list", "--status", "open", "--json")),
)

BADARGS_PROBES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # F18：**值域/格式错**必须 rc=2（bad_args）—— rc=3 只留给"内部错误"
    ("scripts/v2/日志.py", ("list", "--days", "abc")),
    ("scripts/v2/日志.py", ("list", "--limit", "0")),
    ("scripts/v2/质检/CLI体检.py", ("--jobs", "abc")),
    ("scripts/v2/质检/磁盘水位.py", ("--min-free", "abc")),
    ("scripts/v2/缺陷单.py", ("list", "--status", "bogus")),
)

SUBHELP_PROBES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # F19：子命令 `--help` 必须有**作用域**（rc=0、有输出、且 ≠ 根 --help）
    ("scripts/v2/日志.py", ("list",)),
    ("scripts/v2/日志.py", ("prune",)),
)


def _sha(s: str) -> str:
    import hashlib
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()


def stream_routing_checks(root: Path, timeout: float) -> tuple[list[str], list[str]]:
    """F17 / F18 / F19：用户视角的三条流路由判据（`--help` 那条 F16 在逐脚本动态段里判）。

    返回 `(fails, warns)`；id 与缺陷单 **DEF-20261023-05** 的 A/B/C/C' 一一对应，
    这样门禁红了以后能直接说出"哪一条契约坏了"，不用人去猜。
    """
    fails: list[str] = []
    warns: list[str] = []

    # ── F17 ↔ B：`--json` 静音人读视图
    for rel, extra in ROUTE_PROBES:
        p = root / rel
        if not p.is_file():
            continue
        r = _run([PY, str(p), *extra], timeout, root)
        cmd = f"{rel} {' '.join(extra)}".strip()
        if r["timedout"]:
            warns.append(f"W15 流路由探针超时 {cmd}（>{timeout}s）—— 探针表只许放便宜调用")
            continue
        if r["os_error"]:
            warns.append(f"W15 流路由探针起不来 {cmd}: {str(r['err'])[:80]}")
            continue
        if r["err"]:
            fails.append(
                f"F17 `--json` 时人读视图没静音 {cmd}"
                f"（stderr {len(r['err'].encode('utf-8'))} B）—— 合并流后只能取末行解析信封，"
                f"脆弱；人读提示要么静音，要么搬进 envelope 字段。首行：{(r['err'].splitlines() or [''])[0][:100]}")
            continue
        try:
            json.loads(r["out"])
        except Exception:
            fails.append(
                f"F17 `--json` 的 stdout 不是**一个**信封 {cmd}"
                f"（整段 json.loads 失败；首行：{(r['out'].splitlines() or [''])[0][:100]}）"
                f"—— `--json` 时不许再打人读视图")
    # ── F18 ↔ C：值域/格式错 ⇒ rc=2（bad_args），不是 3、也不是 traceback
    for rel, extra in BADARGS_PROBES:
        p = root / rel
        if not p.is_file():
            continue
        r = _run([PY, str(p), *extra], timeout, root)
        cmd = f"{rel} {' '.join(extra)}".strip()
        if r["timedout"]:
            warns.append(f"W15 值域探针超时 {cmd}（>{timeout}s）")
            continue
        txt = (r["err"] or "") + (r["out"] or "")
        if r["rc"] != 2:
            fails.append(f"F18 值域/格式错没走 bad_args {cmd}：rc={r['rc']} ≠ 2"
                         f"（规范 §2：rc=3 只留内部错误；应 rc=2 并给合法值/范围。"
                         f"输出首行：{(txt.splitlines() or [''])[0][:100]}）")
        elif "Traceback (most recent call last)" in txt:
            fails.append(f"F18 rc=2 但打了 traceback {cmd}（坏参数不该让用户看栈）")
    # ── F19 ↔ C'：子命令 `--help` 有作用域
    for rel, extra in SUBHELP_PROBES:
        p = root / rel
        if not p.is_file():
            continue
        cmd = f"{rel} {' '.join(extra)}".strip()
        rr = _run([PY, str(p), "--help"], timeout, root)
        rs = _run([PY, str(p), *extra, "--help"], timeout, root)
        if rs["timedout"] or rr["timedout"]:
            warns.append(f"W15 子命令帮助探针超时 {cmd}")
            continue
        if rs["rc"] != 0:
            fails.append(f"F19 子命令 `--help` rc={rs['rc']} ≠ 0 {cmd}"
                         f"（用户照 `xxx <子命令> --help` 敲就该 rc=0；"
                         f"输出首行：{((rs['err'] or rs['out']).splitlines() or [''])[0][:100]}）")
            continue
        if not (rs["out"] or "").strip():
            fails.append(f"F19 子命令 `--help` 无输出 {cmd}（应打印该子命令的用法/旗标）")
            continue
        if _sha(rr["out"] + rr["err"]) == _sha(rs["out"] + rs["err"]):
            fails.append(f"F19 子命令 `--help` 与根 `--help` **逐字节相同** {cmd}"
                         f"（缺子命令作用域：用户看不出这个子命令收什么旗标/参数）")
    return fails, warns


# ──────────────────────────────────────────────────── md_tools（Rust 侧）
def md_tools_facts(src: Path) -> dict:
    """从 `main.rs` 静态解析：顶层分派臂 / `SUBCOMMANDS` 登记表 / usage 正文（不编译、不运行）。"""
    rec = dict(src=str(src), arms=[], subcommands=[], usage="", usage_first="",
               deprecated=sorted(DEPRECATED_SUBCOMMANDS), error="")
    if not src.is_file():
        rec["error"] = f"找不到 {src}"
        return rec
    text = _read_text(src)
    m = re.search(r"let r = match cmd\.as_str\(\)\s*\{", text)
    if not m:
        rec["error"] = "解析不出 `match cmd.as_str()` 分派块"
        return rec
    body = text[m.end():]
    # 顶层臂缩进 = 第一条 `"name" =>` 的缩进；更深的是 backup 的内层 match
    first = re.search(r"^( +)\"([a-z0-9_-]+)\"\s*(?:\||=>)", body, re.M)
    if not first:
        rec["error"] = "分派块里没有可解析的臂"
        return rec
    indent = len(first.group(1))
    # 🔴 2026-10-20 对抗审查 G8：`"alpha" | "zoo" => …` 这种**多臂一行**写法，
    #    首版只捕获行首第一个名字 ⇒ `zoo` 既不在 arms 也不在登记表，永远进不了发现面。
    #    现在按 `=>` 切行、取箭头左侧**所有**字面量。
    for ln in body.splitlines():
        if not ln.startswith(" " * indent):
            continue
        if len(ln) - len(ln.lstrip(" ")) != indent:
            continue
        head, sep, _rest = ln.partition("=>")
        if not sep:
            continue
        for nm in re.findall(r'"([a-z0-9_-]+)"', head):
            rec["arms"].append(nm)
    rec["arms"] = sorted(set(rec["arms"]) - {"", "help", "h", "--help", "-h"})
    m2 = re.search(r"fn usage_text\(\) -> String \{\n(.*?)\n^}", text, re.S | re.M)
    if not m2:
        rec["error"] = "解析不出 usage_text()"
        return rec
    raw = m2.group(1)
    strs = _rust_string_literals(raw)
    if not strs:
        rec["error"] = "usage_text() 里没有可解析的字符串字面量"
        return rec
    rec["usage"] = "\n".join(_rust_unescape(s) for s in strs).replace("{}", "<子命令…>")
    rec["usage_first"] = rec["usage"].splitlines()[0] if rec["usage"] else ""
    # 子命令登记表（2026-10-20 起的单一来源 `SUBCOMMANDS`）：分派臂与它必须双向一致
    m3 = re.search(r"const SUBCOMMANDS: &\[\(&str, &str\)\] = &\[(.*?)\n\];", text, re.S)
    if m3:
        rec["subcommands"] = re.findall(r'\(\s*"([a-z0-9_-]+)"\s*,', m3.group(1))
    return rec


def _rust_string_literals(body: str) -> list[str]:
    """扫出 Rust 代码块里的字符串字面量（顺序保留）。

    为什么不用正则：`usage_text()` 现在是 `format!("…{}…", usage_first_line()) + r#"…"#` 的
    拼接，字面量前面有 `format!(`，行首不再以引号开头（2026-10-20 首版正则因此整块匹配失败）。
    这里按字符扫，只认两种形态：`r#"…"#`（可跨行）与 `"…"`（`\\` 转义、可跨行）。
    """
    out: list[str] = []
    i, n = 0, len(body)
    while i < n:
        if body.startswith('r#"', i):
            j = body.find('"#', i + 3)
            if j < 0:
                break
            out.append(body[i + 3:j])
            i = j + 2
            continue
        if body[i] == '"':
            j = i + 1
            buf: list[str] = []
            while j < n:
                c = body[j]
                if c == "\\" and j + 1 < n:
                    buf.append(body[j:j + 2])
                    j += 2
                    continue
                if c == '"':
                    break
                buf.append(c)
                j += 1
            out.append("".join(buf))
            i = j + 1
            continue
        i += 1
    return out


def _rust_unescape(s: str) -> str:
    """只还原 Rust 字符串里真正用到的两种转义（`\\"` 与续行 `\\`+换行）。

    ⚠️ 别用 `unicode_escape` 解码：它按 latin-1 解字节，会把 usage 里的中文整片变成乱码
    （2026-10-20 首版就这么错的）。
    """
    s = re.sub(r"\\[ \t]*\r?\n[ \t]*", " ", s)     # 续行：反斜杠+换行+缩进 → 一个空格
    return s.replace('\\"', '"').replace("\\\\", "\\")


#: 进程级"起不来"的退出码（0xC0000135 DLL 缺失 / 0xC0000142 初始化失败）：
#: 实测在**另一个会话正在重建 md_tools.exe** 时会撞上（2026-10-20 一次假红），
#: 判据遇这两种码**重试一次**再判 —— 真坏仍会红，假红不冤枉人。
_SPAWN_FAIL_RC = {3221226091, 3221225781, -1073741515, -1073741502}


def _run_retry(argv: list[str], timeout: float, cwd: Path) -> dict:
    r = _run(argv, timeout, cwd)
    if r.get("rc") in _SPAWN_FAIL_RC and not r.get("timedout"):
        time.sleep(2.0)
        r = _run(argv, timeout, cwd)
    return r


def md_tools_dynamic(bin_path: Path, root: Path, timeout: float) -> dict:
    """二进制侧三条动态检查：无参 usage / `help --json` / 未知子命令。

    `bin_path` 允许是 **`.py` 假件**（用当前解释器跑）—— 只为让本判据的 F9/F10 有可自证的样本：
    真实 `md_tools.exe` 是编译产物，`--self-test` 不该依赖它存在（那会让自检对 F9/F10 永远 SKIP，
    2026-10-20 对抗审查实测：把 F9/F10 改坏，自检仍 17/17 全绿 = 没牙齿）。
    """
    out = dict(bin=str(bin_path), exists=bin_path.is_file(), noarg=None, help_json=None, bogus=None)
    if not out["exists"]:
        return out
    pre = [PY, str(bin_path)] if bin_path.suffix.lower() == ".py" else [str(bin_path)]
    r = _run_retry(pre, timeout, root)
    out["noarg"] = dict(rc=r["rc"], first=(r["out"] or r["err"]).strip().splitlines()[:1],
                        timedout=r["timedout"])
    r = _run_retry(pre + ["help", "--json"], timeout, root)
    env = None
    for ln in (r["out"] or "").splitlines():
        ln = ln.strip()
        if ln.startswith("{"):
            try:
                env = json.loads(ln)
            except Exception:  # noqa: BLE001
                env = None
    out["help_json"] = dict(rc=r["rc"], parsed=bool(env),
                            commands=None,
                            timedout=r["timedout"])
    rows = ((env or {}).get("data") or {}).get("commands") if env else None
    if isinstance(rows, list):
        # 2026-10-20 起 data.commands = [{name, summary}]；兼容早期的纯字符串数组
        out["help_json"]["commands"] = sorted(
            x.get("name") if isinstance(x, dict) else x for x in rows if x)
    r = _run_retry(pre + ["--cli-check-bogus-sub"], timeout, root)
    out["bogus"] = dict(rc=r["rc"], timedout=r["timedout"])
    return out


# ────────────────────────────────────────────────────────────── 主判定
def collect_entries(root: Path) -> list[Path]:
    files: list[Path] = []
    for d in SCAN_DIRS:
        dd = root / d
        if not dd.is_dir():
            continue
        for p in sorted(dd.glob("*.py")):
            if p.name.startswith("_") or p.name in EXCLUDE_NAMES:
                continue
            if p not in files:
                files.append(p)
    return files


def judge(root: Path, jobs: int = 8, timeout: float = 45.0, static_only: bool = False,
          md_src: Path | None = None, md_bin: Path | None = None,
          require_registry: bool = True) -> dict:
    root = root.resolve()
    md_src = md_src or root / "scripts" / "md_tools" / "src" / "main.rs"
    md_bin = md_bin or root / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
    files = collect_entries(root)
    entries = [static_facts(p, root) for p in files]

    # 反向 import 表（判定 F4：模块级守卫是否在"被别人 import 的模块"里）
    #
    # 🔴 2026-10-20 对抗审查 R3：首版是**全文正则** `import <stem>` ⇒ docstring/注释里写一句
    #    `import 有模块级守卫` 就把无辜模块判红。改 **AST import 图**：每个文件**只解析一次**
    #    收集 import 的模块名，再按 basename 反查（顺带把 271×133 次正则的 16.7s 压下来）。
    imported_by: dict[str, list[str]] = {e["rel"]: [] for e in entries}
    stems = {e["rel"]: Path(e["rel"]).stem for e in entries}
    sources = []
    for base in ("scripts", "apps"):
        b = root / base
        if b.is_dir():
            sources += [p for p in b.rglob("*.py") if "__pycache__" not in p.parts]
    # 模块名 → 相对路径（只关心"被 import 的模块是不是我们的入口脚本"）
    stem_to_rels: dict[str, list[str]] = {}
    for rel, stem in stems.items():
        stem_to_rels.setdefault(stem, []).append(rel)
    for p in sources:
        relp = p.relative_to(root).as_posix()
        try:
            tree = _parse_quiet(_read_text(p))
        except (OSError, SyntaxError):
            continue
        mods: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name.split(".")[-1] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module.split(".")[-1])
        for m in mods:
            for rel in stem_to_rels.get(m, []):
                if rel != relp:
                    imported_by[rel].append(relp)
    for e in entries:
        e["imported_by"] = imported_by[e["rel"]]

    # "编码兜底可信模块"：任何模块**AST 里真有 `reconfigure(encoding="utf-…")` 调用**，import 它即继承兜底
    # （`_cli` / 质检 `_common` / `日志` 都是这种；判据看**效果**，不强制每个脚本抄一段）。
    # ⚠️ 用 AST 不用正则：2026-10-20 对抗审查 G3 实测——正则会把**注释里**的一句 reconfigure 也认。
    safe_modules: set[str] = set()
    v2 = root / "scripts" / "v2"
    if v2.is_dir():
        for p in v2.rglob("*.py"):
            try:
                if static_facts(p, root).get("reconf"):
                    safe_modules.add(p.stem)
            except OSError:
                continue

    called, called_unknown = collect_called_flags(root, {e["rel"]: Path(e["rel"]).name for e in entries})
    by_rel = {e["rel"]: e for e in entries}

    fails: list[str] = []
    warns: list[str] = []
    dyn: dict[str, dict] = {}
    _w9: list[str] = []          # W9/W10 汇总成**一条**告警（11 条分开打会训练人忽略告警）
    _w10: list[str] = []
    to_probe: list[tuple[str, Path]] = []
    lib_rels: set[str] = set()
    bare_json_seen: set[str] = set()

    for e, p in zip(entries, files):
        rel = e["rel"]
        lib = LIBRARY_REGISTRY.get(rel)
        if e["parse_error"]:
            fails.append(f"F1 解析失败 {rel}: {e['parse_error']}")
            continue
        # 纯库豁免：登记表里的；或"无任何 CLI 面证据且被别人 import"（后者只告警，逼着登记）
        if not lib and not e["is_cli"] and e["imported_by"]:
            lib = "自动识别：无 argv/无 --json/无守卫，且被 %d 个模块 import" % len(e["imported_by"])
            warns.append(f"W5 疑似纯库未登记 {rel}（{lib}；确认后写进 LIBRARY_REGISTRY）")
        if lib:
            lib_rels.add(rel)
            # 只把「真的长出了 CLI 面」当登记过期证据：`--json` 错误信封 / 单个旗标字面量
            # 在纯库里很常见（交易日历.py 就是），拿它判过期会给出永久假告警。
            if e["help_path"] or e["guard"]:
                warns.append(f"W7 库登记已过期 {rel}（它现在有 --help/守卫路径了；从 LIBRARY_REGISTRY 摘除）")
            continue
        # F2 帮助路径
        if not e["help_path"]:
            fails.append(f"F2 无 --help 路径 {rel}（argparse/`_cli.guard_argv`/显式比较 三选一；"
                         f"已拒绝 --help 动态探测：没守卫时它会跑主流程）")
        # F3 编码兜底（自己的 reconfigure / import `_cli` / import 任何已兜底的共享模块）
        inherited = sorted(set(e["imports"]) & safe_modules)
        if not e["reconf"] and not e["imports_cli"] and not inherited:
            fails.append(f"F3 缺编码兜底 {rel}（`sys.stdout.reconfigure(encoding=\"utf-8\")` / import `_cli` / "
                         f"import 已兜底模块（现存 {sorted(safe_modules)}）")
        # F4 模块级守卫污染
        if e["guard_scope"] == "module" and e["imported_by"]:
            fails.append(f"F4 模块级守卫污染 {rel}（守卫在模块级，却被 {len(e['imported_by'])} 个模块 import："
                         f"{', '.join(e['imported_by'][:3])}…）")
        # F7 调用点旗标 ⊆ 声明
        unknown_called = set(called.get(rel, [])) - set(e["declared"]) - UNIVERSAL_FLAGS
        if unknown_called and e["declared"]:
            fails.append(f"F7 调用点传了未声明旗标 {rel}: {sorted(unknown_called)}"
                         f"（声明集合 {e['declared']}；调用方会当场 bad_args）")
        elif unknown_called and not e["declared"] and e["help_path"] != "argparse":
            warns.append(f"F7 调用点传了旗标但本脚本无白名单 {rel}: {sorted(unknown_called)}"
                         f"（补守卫时应写进 _KNOWN_FLAGS）")
        if called_unknown.get(rel):
            # 名字命中、但参数形态静态判不出（`+EXTRA` / `*MORE` / `**kwargs`）⇒ 至少 WARN。
            # "没扫到旗标" ≠ "没传旗标"，静默跳过就是安全网漏洞（对抗审查 G7）。
            warns.append(f"W8 调用点参数形态无法静态判定 {rel}: {called_unknown[rel][:3]}"
                         f"（+变量 / *展开 / **字典；请人工确认它传的旗标都在白名单里）")
        # F6 静态：未知旗标拒绝路径（argparse 自动 / 守卫 / getopt+GetoptError / 显式"未知参数"分支）
        if not (e["help_path"] == "argparse" or e["guard"] or e["reject_path"] or e["getopt_ok"]):
            fails.append(f"F6 无未知旗标拒绝路径 {rel}（补 `_cli.guard_argv` 或 argparse；已拒绝动态探测）")
        # F12 / W12：`--json` 必须给 envelope（DEF-20261026-41；原 W1 只 WARN）
        if e["json_flag"] and not e["schema_lit"]:
            if rel in BARE_JSON_REGISTRY:
                bare_json_seen.add(rel)
                _st, _did, _why = _bare_def_state(rel)
                if _st == "ok":
                    warns.append(f"W12 `--json` 输出裸 dict（未套 envelope schema=1）{rel}"
                                 f" —— 登记锚 {_did} 仍 open（{_why}）⇒ 待转 envelope 或改契约")
                elif _st == "closed":
                    fails.append(f"F12 数据流 JSON 登记的锚**已关单** {rel}（{_did}）—— "
                                 f"豁免到期：转 envelope（`{{\"schema\":1,…}}`）或改写契约冻结清单 §1.A")
                elif _st == "missing":
                    fails.append(f"F12 数据流 JSON 登记的锚**不存在** {rel}（{_did}）—— "
                                 f"缺陷单库里没有这张单（存在性可核，同 反模式扫描 的授权锚）")
                else:
                    fails.append(f"F12 数据流 JSON 登记**未绑 DEF 锚** {rel} —— "
                                 f"登记不是永久豁免：写 `\"def\": \"DEF-YYYYMMDD-NN\"`（仍 open 的单）")
            else:
                fails.append(f"F12 `--json` 但源码无 \"schema\" 字面 {rel}"
                             f"（envelope 契约：契约冻结清单 §1.A；确属数据流 JSON 必须登记 "
                             f"BARE_JSON_REGISTRY 并绑**仍 open** 的 DEF 锚）")
        elif rel in BARE_JSON_REGISTRY:
            warns.append(f"W6 数据流 JSON 登记已过期 {rel}（现在有 envelope 了，请摘除登记）")
        # W13（2026-10-27 新增，DEF-20261026-41 的假绿通道）：`schema_lit` 只证明"源码里出现过
        # 这个字符串常量"—— **文档字符串里举的例子**也算。所以当证据只来自非结构位置时点名：
        # 判据仍按 F12 绿（不引入新的红），但"绿"的含义被写清楚了（warn 是可见性，不是拦截）。
        if e["json_flag"] and e["schema_lit"] and not e.get("schema_strong", True):
            warns.append(f"W13 envelope 证据可能来自**别人**的输出 {rel}（`\"schema\"` 没出现在 "
                         f"dict 键 / `[\"schema\"]` 下标 / `schema=` 关键字里 ⇒ 本脚本输出的可能仍是"
                         f"裸 dict；请人读一眼 `--json` 的末行）")
        if not e["doc_first"]:
            warns.append(f"W2 无说明（docstring 首行为空） {rel}")
        # 只要静态 F2/F3 都过就真跑（F3 可由 import 已兜底的共享模块继承 —— 首版漏了这一支，
        # 结果 14 个脚本被静默跳过探测，覆盖率不足而看不出来）
        if e["help_path"] and (e["reconf"] or e["imports_cli"] or inherited):
            to_probe.append((rel, p))

    # 动态探测：只跑静态已通过（F2+F3 都不红）的
    if not static_only and to_probe:
        with cf.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            futs = {pool.submit(probe_entry, p, root, timeout,
                                by_rel.get(rel, {}).get("subcommands") or ()): rel
                    for rel, p in to_probe}
            for fut in cf.as_completed(futs):
                rel = futs[fut]
                try:
                    dyn[rel] = fut.result()
                except Exception as ex:                    # noqa: BLE001 —— 探测异常不静默
                    dyn[rel] = dict(error=f"{type(ex).__name__}: {ex}")
        for rel, d in sorted(dyn.items()):
            if "error" in d:
                fails.append(f"F5 动态探测异常 {rel}: {d['error']}")
                continue
            h = d["help"]
            if h["timedout"]:
                fails.append(f"F5 --help 超时 {rel}（>{timeout}s：帮助路径前面有重活/守卫在流程之后）")
            elif h["os_error"]:
                fails.append(f"F5 --help 起不来 {rel}: {h.get('err', '')[:80]}")
            elif h["rc"] != 0:
                fails.append(f"F5 --help rc={h['rc']} ≠ 0 {rel}（首行：{h['sample'] or '无输出'}）")
            elif h["empty"]:
                fails.append(f"F5 --help 无输出 {rel}（用法为空：docstring 缺失？）")
            elif not h.get("has_usage"):
                # 2026-10-20 对抗审查 G5：`--help` 只打一行"已弃用"也判绿 —— 对 Agent 毫无用处。
                # 口径：输出里必须有 `用法`/`usage`，**或至少提到一个旗标**（`--x`）。
                fails.append(f"F5 --help 无用法信息 {rel}（既没有 \"用法/usage\" 也没有任何 --旗标；"
                             f"首行：{h['sample'] or '空'}）")
            elif h["secs"] > HELP_MAX_SECS:
                warns.append(f"W3 --help 耗时 {h['secs']}s {rel}（>{HELP_MAX_SECS}s：help 前面有重活，"
                             f"Agent 每次读用法都要付这个代价）")
            # ── F16 `--help` 必须走 stdout（2026-10-27，DEF-20261023-05 A）────────────
            # 反例有两种，都要点名：
            #   ① 帮助**只**打 stderr ⇒ `cmd --help > f.txt` 拿到 0 字节（F5 的 `empty` 看的是
            #      out+err 合并，所以这种形态能骗过 F5 —— 这正是本单报上来的实测现象）；
            #   ② 帮助主体在 stdout、但末尾又往 stderr 补提示 ⇒ 重定向后内容被割裂。
            if not h["timedout"] and not h["os_error"] and h["rc"] == 0 and not h["empty"]:
                if not h.get("out_bytes"):
                    fails.append(f"F16 --help 没走 stdout（stdout 0 B / stderr "
                                 f"{h.get('err_bytes')} B）{rel} —— 人读帮助一律走 stdout，"
                                 f"否则 `cmd --help > f.txt` 拿不到内容")
                elif h.get("err_bytes"):
                    fails.append(f"F16 --help 往 stderr 写了 {h['err_bytes']} B {rel}"
                                 f"（`cmd --help > f.txt` 会丢这部分；人读帮助只走 stdout）")
            # ── W9 / W10：帮助 ↔ 参数面（2026-10-20 批 B，先 WARN）──
            # F7 管的是"调用点 ⊆ 白名单"，这里管的是"**帮助** ⊆ 白名单"两侧：
            #   W9  脚本接受、帮助没提 ⇒ Agent 照 help 写命令会漏旗标
            #   W10 帮助提到、脚本不接受 ⇒ 文档过期/指的别的命令（用户照抄就 bad_args）
            _e = by_rel.get(rel, {})
            if rel not in HELP_SCOPE_EXEMPT and not _e.get("parse_error"):
                _mentioned = set(h.get("mentioned") or []) - UNIVERSAL_FLAGS
                _accepted = set(_e.get("declared") or []) - UNIVERSAL_FLAGS
                _undoc = sorted(_accepted - _mentioned)
                _stale = sorted(_mentioned - _accepted)
                if _undoc:
                    _w9.append(f"{rel} {_undoc[:4]}")
                if _stale:
                    _w10.append(f"{rel} {_stale[:4]}")
            # ── F23：帮助里不许教**已退役旗标**（2026-11-30，DEF-20261110-18）──
            # 不计 HELP_SCOPE_EXEMPT：豁免表只放行"结构性看不到/指的别的命令"，
            # 不能放行"帮助里教退役通道"——那是把 Agent 领回退役链路。
            # 唯一例外 = 退役通道本体（财务公告流.py）说明自己的逃生口。
            if not _e.get("parse_error"):
                _ment_ret = sorted(f for f in (h.get("mentioned") or []) if f in RETIRED_FLAGS)
                if _ment_ret and rel not in RETIRED_FLAG_HOME:
                    fails.append(f"F23 帮助里教已退役旗标 {rel}：{_ment_ret} —— "
                                 f"退役通道不进帮助（防诱导使用）；改为指向替代入口，"
                                 f"或让退役脚本本体自己说明")
            # ── F13：声明了 SUBCOMMANDS ⇒ 必须能 `help --json` 枚举（机器发现面）──
            _subs_decl = by_rel.get(rel, {}).get("subcommands") or []
            _sh = d.get("sub_help")
            if _subs_decl and _sh is not None:
                if _sh["timedout"]:
                    fails.append(f"F13 `help --json` 超时 {rel}（子命令枚举不该有重活）")
                elif _sh["rc"] != 0 or not _sh["parsed"]:
                    fails.append(f"F13 `help --json` 没给 envelope {rel}（rc={_sh['rc']}）")
                elif _sh["commands"] != sorted(n for n, _s in _subs_decl):
                    fails.append(f"F13 `help --json` 与 SUBCOMMANDS 不一致 {rel}："
                                 f"json={_sh['commands']} 声明={sorted(n for n, _s in _subs_decl)}")
            b = d["bogus"]
            if b["timedout"]:
                fails.append(f"F6 --bogus 超时 {rel}（未知旗标没有在解析阶段被拒）")
            elif b["rc"] != 2:
                fails.append(f"F6 --bogus rc={b['rc']} ≠ 2 {rel}（未知旗标被静默接受；输出：{b['sample'] or '无'}）")
            elif not b.get("reject_msg") and not by_rel.get(rel, {}).get("argparse_strict"):
                # 2026-10-20 对抗审查 G6：rc=2 可能来自**别的原因**（如缺必填参数），
                # 而未知旗标其实被 `parse_known_args` 静默吞了。要求错误信息里出现"不认这个旗标"的证据。
                fails.append(f"F6 --bogus rc=2 但不像「拒旗标」 {rel}（输出：{b['sample'] or '无'}；"
                             f"rc=2 可能来自缺必填参数，实际未知旗标可能被静默接受）")

    # W9/W10 汇总（各一条；明细附前 6 个脚本）
    if _w9:
        warns.append(f"W9 帮助未提到自己接受的旗标（{len(_w9)} 个脚本，收敛中）："
                     + "；".join(_w9[:6]) + ("…" if len(_w9) > 6 else "")
                     + "（补进 docstring，或改用 `_cli.render_help` 自动生成旗标表）")
    if _w10:
        warns.append(f"W10 帮助提到但脚本不接受（{len(_w10)} 个脚本）："
                     + "；".join(_w10[:6]) + ("…" if len(_w10) > 6 else "")
                     + "（照着 help 写会 bad_args；若指别的命令请写明，或登记 HELP_SCOPE_EXEMPT）")

    # ── F17/F18/F19 流路由（2026-10-27，DEF-20261023-05 B/C/C'）─────────────
    # 放在逐脚本动态段之后：这三条是**用户视角**的端到端契约，坏一条就要点出是哪一条。
    if not static_only:
        _rf, _rw = stream_routing_checks(root, timeout)
        fails.extend(_rf)
        warns.extend(_rw)

    # ── md_tools ────────────────────────────────────────────
    md = md_tools_facts(md_src)
    mdd = md_tools_dynamic(md_bin, root, timeout) if not static_only else dict(exists=None)
    if md["error"]:
        fails.append(f"F8 md_tools 源码解析失败: {md['error']}")
    else:
        # 2026-10-20 起：**分派臂 ↔ `SUBCOMMANDS` 登记表双向一致**才是判据
        # （usage 首行由登记表派生，所以"声明 vs 实现"只剩这一处可漂）。
        # 起因：`kb` 有 8 个入口却整整漏在 usage 首行 —— 因为首行是另一处手写字符串。
        subs = md["subcommands"]
        if not subs:
            fails.append("F8 md_tools 解析不出 `SUBCOMMANDS` 登记表（usage 首行的单一来源）")
        else:
            missing_from_table = [a for a in md["arms"] if a not in subs]
            extra_in_table = [a for a in subs if a not in md["arms"]]
            if missing_from_table:
                fails.append(f"F8 分派臂未登记 SUBCOMMANDS {missing_from_table}"
                             f"（⇒ 不会出现在 usage 首行/`help --json` 里，机器发现不到）")
            if extra_in_table:
                fails.append(f"F8 SUBCOMMANDS 登记了不存在的子命令 {extra_in_table}（分派臂里没有）")
        gone = [a for a in DEPRECATED_SUBCOMMANDS if a in md["arms"] and a not in md["usage"]]
        if gone:
            warns.append(f"F8 已退役子命令不在 usage 正文 {gone}（要么给处置说明，要么从 DEPRECATED 摘除）")
        if not static_only:
            if not mdd.get("exists"):
                warns.append(f"F9/F10 跳过：md_tools 二进制不存在 {mdd.get('bin')}")
            else:
                hj = mdd["help_json"]
                if hj["rc"] != 0 or not hj["parsed"]:
                    fails.append("F9 `md_tools help --json` 没有给 envelope（rc=%s）" % hj["rc"])
                elif sorted(c for c in hj["commands"] or []) != md["arms"]:
                    fails.append(f"F9 `help --json` 与分派臂不一致：json={hj['commands']} arms={md['arms']}")
                bg = mdd["bogus"]
                if bg["rc"] != 2:
                    fails.append(f"F10 未知子命令 rc={bg['rc']} ≠ 2")
                if mdd["noarg"] and mdd["noarg"]["rc"] != 0:
                    warns.append(f"W4 `md_tools` 无参 rc={mdd['noarg']['rc']}（规范：无参打 usage 退 0）")

    # ── F11 注册表 ↔ 实际入口（共用 registry_check；双向）──────
    # ── F14 旗标词表（2026-10-20 批 C）：存量中文旗标已登记，**新增一律拒** ──
    vocab = _load_vocab(root)
    if vocab is not None:
        _bad: list[str] = []
        for e in entries:
            if e["rel"] in lib_rels:
                continue
            for flag, kind in vocab.violations(e.get("declared") or []):
                _bad.append(f"{e['rel']} {flag}（{kind}）")
        if _bad:
            fails.append(f"F14 旗标词表违规（{len(_bad)} 处）：" + "；".join(_bad[:6])
                         + ("…" if len(_bad) > 6 else "")
                         + "（中文旗标须先登记 CLI词表.LEGACY_CJK；英文须小写+连字符）")

    # ── F15 英文别名可发现性（2026-10-21 批 C）──
    # 口径：`CLI词表.ALIASES` 登记了「中文旗标 ⇒ 英文别名」。两条路线承担方式不同：
    #   · `_cli` 路线：`_cli.normalize_flags` **自动生效**（帮助里不列别名，可发现性由
    #     `CLI清单.md` 的别名表 + CLI接口规范 §5 承担）⇒ 本判据不管；
    #   · argparse / getopt / 手写路线：别名必须自己声明，声明了就一定出现在 `--help` 里
    #     ⇒ **"帮助里有没有别名"就是"它到底支不支持别名"的证据**（反向由 W10 守：
    #     帮助提到但脚本不接受 ⇒ WARN）。
    # 为什么要有它：批 C 立了 23 条别名映射，若只写在词表里而脚本不认，等于给 Agent 一个
    # "看着能用、调用就 bad_args" 的陷阱 —— 2026-10-21 实测 41 条别名里 6 条正是这样。
    if vocab is not None and not static_only:
        _aliases = getattr(vocab, "ALIASES", {}) or {}
        _alias_bad: list[str] = []
        if _aliases:
            for _e in entries:
                _rel = _e["rel"]
                if (_rel in lib_rels or _rel in ALIAS_EXEMPT or _rel not in dyn):
                    continue
                if _e["help_path"] == "_cli":
                    continue
                _ment = set(dyn[_rel].get("help", {}).get("mentioned") or [])
                for _f in (_e.get("declared") or []):
                    _en = _aliases.get(_f)
                    if _en and _en not in _ment:
                        _alias_bad.append(f"{_rel} {_f}⇒{_en}")
        if _alias_bad:
            fails.append(f"F15 英文别名没写进帮助（{len(_alias_bad)} 处，Agent 发现不到）："
                         + "；".join(_alias_bad[:6]) + ("…" if len(_alias_bad) > 6 else "")
                         + "（argparse 用法 A：`add_argument(\"--中文\", \"--英文\", dest=…)`；"
                           "手写解析：别名并列进分支与用法；已退役脚本登记 CLI体检.ALIAS_EXEMPT）")

    reg_info: dict = {}
    if require_registry:
        _f11, _info = registry_check(root, md_src)
        fails.extend(_f11)
        reg_info.update(_info)

    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    inventory = []
    for e in entries:
        inventory.append(dict(
            entry=e["rel"], kind=("库" if e["rel"] in lib_rels else
                                  "argparse" if e["help_path"] == "argparse" else
                                  "guard" if e["help_path"] == "_cli" else
                                  "literal" if e["help_path"] == "literal" else "无"),
            json=bool(e["json_flag"]), schema=bool(e["schema_lit"]), help_ok=bool(e["help_path"]),
            declared=e["declared"], lines=e["lines"], doc=e["doc_first"],
            dynamic=("skipped" if e["rel"] not in dyn else
                     "ok" if (dyn[e["rel"]].get("help", {}).get("rc") == 0
                              and dyn[e["rel"]].get("bogus", {}).get("rc") == 2) else "fail"),
        ))
    # 注册表信息灌进 inventory（清单才有"域/稳定性/写数据"列；F11 已在上方判过）
    # 注册表只声明"会写数据"（`writes`）；"有没有 --dry-run" 以源码实扫（`by_rel[rel]["declared"]`）为准。
    # ⚠️ **已知未解决**：2026-10-20 实测 W11 数(16) 与 `dry_run矩阵.md`(待补 9) 仍不一致 ——
    #    两边同一规则却不同数，说明 `declared` 的抽取在某些写法下漏了 `--dry-run`
    #    （候选：局部守卫白名单 / argparse 子解析器 / 变量传参）。**没查清前不要宣称"单一真相已修"**；
    #    已登记进 `工作区\CLI升级_20261021\CLI升级进度_20261020.md` 的欠账
    #    （该台账 2026-10-22 从 `.agents/docs/` 移出：带日期的过程产物属工作区，见 AGENTS「文件与工作区」）。
    # ⚠️ 必须限定在**Python 入口**（`by_rel`）里：注册表的 `writes` 还含 md_tools 的 7 个子命令
    #    （entry 一律写 "md_tools"），它们不在 `by_rel` 里 ⇒ 上一版把这 7 个当成"缺 dry-run"，
    #    数从 9 变 16（与 dry_run矩阵 对不上）。7 个 md 侧命令的 dry-run 属 Rust 侧，另行判。
    _no_dry = [x for x in (reg_info.get("writes") or [])
               if x in by_rel
               and "--dry-run" not in (by_rel[x].get("declared") or [])
               and x not in DRY_EXEMPT]
    if _no_dry and reg_info.get("loaded"):
        warns.append(f"W11 写数据层但无 `--dry-run`（{len(_no_dry)} 个，收敛中）："
                     + "；".join(_no_dry[:6]) + ("…" if len(_no_dry) > 6 else "")
                     + "（补 `--dry-run` 或登记 CLI体检.DRY_EXEMPT 理由）")
    # ── F20 / W14 / F21 / W18 / W19 注册表能力面 ↔ 实测（2026-11-11，DEF-20261110-11）──
    # 缺陷形态：注册表四栏（writes/machine/dry）里 `machine`/`dry` **从来没被判过** —— 只有
    # W11 借 `writes` 顺带看 `--dry-run`。于是 `dry=True` 的脚本可以根本没有这个旗标、`machine=True`
    # 的脚本可以没有 `--json`，`adata help` 照样把它们当"稳定 + 可试跑 + 有机器接口"推销出去。
    _caps = (reg_info.get("caps") or {})
    if _caps:
        _dry_lie: list[str] = []
        _dry_unsold: list[str] = []
        _mach_lie: list[str] = []
        _mach_unsold: list[str] = []
        _ambiguous: list[str] = []          # 子命令式 CLI：根 help 看不到，需逐子命令核对（W22）
        # `help_path == "_cli"` 的入口把参数交给共享 helper（`scripts/v2/_cli.py`）⇒ 自身源码里
        # 一个旗标都抽不到（实测 `因子组合层.py` / `暖机声明同步.py`：declared=[] 但 `--json` 真存在）。
        # 静态档要判"注册表有没有谎报"，就必须把这些入口的旗标集**从 `_cli.py` 补上**，
        # 否则静态档会对它们无条件假红（2026-11-11 实测 2 例）。
        _cli_extra: set[str] = set()
        if any((e.get("help_path") == "_cli") for e in by_rel.values()):
            _cp = root / "scripts" / "v2" / "_cli.py"
            if _cp.is_file():
                try:
                    _cli_extra = set(static_facts(_cp, root).get("declared") or [])
                except Exception:                            # noqa: BLE001
                    _cli_extra = set()
        for _rel, _cap in sorted(_caps.items()):
            if _rel not in by_rel or _cap.get("retired"):
                continue                     # 死条目由 F11 判；退役行的参数面按设计全不可达
            _h = (dyn.get(_rel) or {}).get("help") or {}
            # 动态档以 `--help` 文本为准：`declared` 会**过抽**（源码里当字符串出现的旗标也算，
            # 实测本判据自己就被过抽成"有 --dry-run"，而它的 argparse 里根本没有）。
            _has = (set(_h.get("mentioned") or []) if (not static_only and _h.get("rc") == 0)
                    else (set(by_rel[_rel].get("declared") or [])
                          | (_cli_extra if by_rel[_rel].get("help_path") == "_cli" else set())))
            # 子命令式 CLI（`usage: x.py [-h] {a,b,c} …` 或声明了 SUBCOMMANDS）的能力旗标常
            # **挂在子命令**上，根 `--help` 里看不到 —— 实测 `scripts/v2/实盘数据面.py`：根 help 无
            # `--json`，`inspect --help` 有。这种人必须**明说"需逐子命令核对"**，不能判红（假阳性），
            # 也不能静默放过（那样 F21 就成了摆设）。
            _is_sub = bool(((dyn.get(_rel) or {}).get("sub_help") or {}).get("commands")) \
                or bool(_SUB_USAGE.search(str(_h.get("head") or _h.get("sample") or "")))
            if _cap.get("dry") and "--dry-run" not in _has:
                (_ambiguous if _is_sub else _dry_lie).append(_rel)
            elif (not _cap.get("dry")) and not static_only and "--dry-run" in _has:
                _dry_unsold.append(_rel)
            if _cap.get("machine") and "--json" not in _has:
                (_ambiguous if _is_sub else _mach_lie).append(_rel)
            elif (not _cap.get("machine")) and not static_only and "--json" in _has:
                _mach_unsold.append(_rel)
        if _dry_lie:
            fails.append(f"F20 注册表 `dry=True` 但入口没有 `--dry-run`（{len(_dry_lie)} 个）："
                         + "；".join(_dry_lie[:6]) + ("…" if len(_dry_lie) > 6 else "")
                         + "（注册表在**谎报能力**：Agent 照它写命令会 bad_args；"
                           "要么补旗标，要么把注册表改成 dry=False）")
        if _dry_unsold:
            warns.append(f"W14 注册表 `dry=False` 但实测有 `--dry-run`（{len(_dry_unsold)} 个）："
                         + "；".join(_dry_unsold[:6]) + ("…" if len(_dry_unsold) > 6 else "")
                         + "（漏记 ⇒ `dry_run矩阵`/清单少算可选命令）")
        if _mach_unsold:
            warns.append(f"W18 注册表 `machine=False` 但实测有 `--json`（{len(_mach_unsold)} 个）："
                         + "；".join(_mach_unsold[:6]) + "（漏记 ⇒ 机器接口被埋没）")
        if _mach_lie:
            _debt = [r for r in _mach_lie if r in MACHINE_JSON_DEBT]
            _hard = [r for r in _mach_lie if r not in MACHINE_JSON_DEBT]
            if _hard:
                fails.append(f"F21 注册表 `machine=True` 但入口没有 `--json`（{len(_hard)} 个）："
                             + "；".join(_hard[:6]) + ("…" if len(_hard) > 6 else "")
                             + "（要么补 `--json`（envelope schema=1），要么改 machine=False 并说清理由）")
            if _debt:
                warns.append(f"W19 `machine=True` 缺 `--json`，登记为债务（{len(_debt)} 个）："
                             + "；".join(f"{r}←{MACHINE_JSON_DEBT[r].get('owner', '?')}" for r in _debt[:6])
                             + ("…" if len(_debt) > 6 else "")
                             + "（`MACHINE_JSON_DEBT` 是**分期**不是豁免：由 owner 分片补旗标后摘除）")
        if _ambiguous:
            warns.append(f"W22 子命令式 CLI 的根 help 看不出能力旗标（{len(_ambiguous)} 个）："
                         + "；".join(_ambiguous[:6]) + ("…" if len(_ambiguous) > 6 else "")
                         + "（注册表声称的 `--json`/`--dry-run` 可能在**子命令**上，本判据只看根 help；"
                           "请逐个 `<入口> <子命令> --help` 核对，别当成已实现）")

    # ── F22 中文旗标退场机制（2026-11-11，DEF-20261110-27）──────────────
    # 缺陷形态：`LEGACY_CJK` 里 5 个旗标的**全部所属入口都已退役**，词表却照旧冻结它们 ——
    # 词表只增不减，退役脚本的命令面就永远"看起来还能用"。退场机制 = 词条跟着入口一起退役，
    # 且"搬走"这件事本身有判据（否则下次退役又忘了搬）。
    if vocab is not None and _caps and hasattr(vocab, "owners"):
        _retired_verbs = {c["verb"] for c in _caps.values() if c.get("retired")}
        _rcjk = getattr(vocab, "RETIRED_CJK", {}) or {}
        _lcjk = getattr(vocab, "LEGACY_CJK", {}) or {}
        _known_verbs = {c["verb"] for c in _caps.values()}
        _unowned = sorted({o for tbl in (_lcjk, _rcjk) for v in tbl.values()
                           for o in vocab.owners(v) if o not in _known_verbs})
        if _unowned:
            warns.append(f"W21 词表里的所属入口名在注册表里找不到（{len(_unowned)} 个）："
                         + "、".join(_unowned[:6]) + ("…" if len(_unowned) > 6 else "")
                         + "（要么入口改名了、要么它已不在命令面 —— 词表与注册表在漂）")
        if _rcjk and not _retired_verbs:
            fails.append("F22 `CLI词表.RETIRED_CJK` 非空，但注册表**没有任何** `retired=True` 行 —— "
                         "退场机制空转（退役词条没有任何入口作证）")
        _revive = [f for f, v in _rcjk.items()
                   if [o for o in vocab.owners(v) if o not in _retired_verbs]]
        if _revive:
            fails.append(f"F22 RETIRED_CJK 词条的所属入口未标退役（{len(_revive)} 个）："
                         + "、".join(_revive[:6]) + ("…" if len(_revive) > 6 else "")
                         + "（登记成退役词条了，却还有在役入口 —— 要么入口不属于退役集，要么漏标 retired=True）")
        _zombie = [f for f, v in _lcjk.items()
                   if (vocab.owners(v) and all(o in _retired_verbs for o in vocab.owners(v)))]
        if _zombie:
            fails.append(f"F22 LEGACY_CJK 里所属入口**已全部退役**的词条（{len(_zombie)} 个）："
                         + "、".join(_zombie[:6]) + ("…" if len(_zombie) > 6 else "")
                         + "（该迁 `RETIRED_CJK`：冻结词条要跟着入口一起退场）")
        _live_use: list[str] = []
        for _rel, _cap in sorted(_caps.items()):
            if _cap.get("retired") or _rel not in by_rel:
                continue
            _hit = sorted(set(by_rel[_rel].get("declared") or []) & set(_rcjk))
            if _hit:
                _live_use.append(f"{_rel}{_hit}")
        if _live_use:
            fails.append(f"F22 在役入口用了**退役旗标**（{len(_live_use)} 处）："
                         + "；".join(_live_use[:6]) + ("（退役词条不许复活；用新旗标）"))

    _by = (reg_info.get("by_entry") or {})
    for row in inventory:
        d, s, w = _by.get(row["entry"], ("", "", False))
        row.update(domain=d, stability=s, writes=w)

    return dict(root=str(root), verdict=verdict, n_entries=len(entries),
                n_cli=len(entries) - len(lib_rels),
                n_library=len(lib_rels),
                n_probed=len(dyn), fails=fails, warns=warns, inventory=inventory,
                bare_json=sorted(bare_json_seen),
                md_tools=dict(arms=md["arms"], subcommands=md["subcommands"],
                              usage_first=(md["usage_first"] or
                                           ((mdd.get("noarg") or {}).get("first") or [""])[0]),
                              dynamic=mdd if not static_only else None),
                static_only=static_only, registry=reg_info)

#: 写库命令的 `--dry-run` 豁免（登记制；每条必须写清"为什么不能试跑"）
DRY_EXEMPT: dict[str, str] = {
    "scripts/v2/质检/门禁.py": "门禁本身只读；`writes` 是它跑各域带出来的副作用",
    "scripts/v2/质检/原始层接入.py": "只读核对（SQL 里含 CREATE 字样触发误判）",
    "scripts/v2/质检/跨域写登记.py": "只读登记表核对（同上）",
    "scripts/v2/质检/原始层开关一致性.py": "只读两档对照",
    "scripts/v2/质检/t10_统计异常.py": "只读 SQL 体检",
    "scripts/v2/落地/财务公告流.py": "已退役（默认 rc=2 拒跑），不补 dry-run",
    "scripts/v2/落地/指数成分月度落地.py":
        "已退役（2026-10-19 缺陷单 DEF-20261019-04：tushare 死通道 + 直接写 pools lake 却零原始层"
        " + 不在任何执行链），默认 rc=2 拒跑 ⇒ 不补 dry-run",
}

#: `machine=True` 但**确实还没有** `--json` 的入口（2026-11-11 建立，**2026-11-30 清零**，DEF-20261110-11）。
#:
#: 🔴 这是**分期债务**，不是豁免：每条必须写清「谁补（owner 分片）」+「为什么这一批补不了」，
#: 补完旗标就**必须摘除**（摘除后 F21 自动把该行判绿）。没登记的 machine=True 缺 --json 一律 F21 红。
#: 清零方式（2026-11-30）：① `复权因子xdxr` 补 `--json`（envelope schema=1，日志进 data.log_tail）；
#: ② `加密杠杆与下单规则` / `加密静态站补数` / `因子算子金标生成` 三处注册表改 `machine=False`
#:   （人读输出，机器侧读产物文件/退出码 —— F21 的判词本就允许「改 False 并说清理由」）；
#: ③ `远端实盘` 的 `{...}` 子命令组在 usage **第二行**，改用 head 识别为子命令式 CLI
#:   （各子命令均有 `--json`），归 W22 待核而不是债务。
#: 表留空 = 机制保留：以后再分期，必须在这里登记并写 owner/why，不许静默放过。
MACHINE_JSON_DEBT: dict[str, dict] = {}

#: F15 英文别名豁免（登记制）：**已退役脚本**任何参数都 rc=2「已退役」，给它加别名没有意义
#: （补上反而是假能力：用户以为能跑）。⚠️ 这只是"事实登记"，不是把合格线放松 ——
#: 凡在役脚本一律要过 F15。
ALIAS_EXEMPT: dict[str, str] = {
    "scripts/v2/落地/日切片落地.py": "已退役（2026-10-19，tushare 凭据双死，默认 rc=2 拒跑）",
    "scripts/v2/落地/财务公告流.py": "已退役（2026-10-05，默认 rc=2 拒跑）",
}


def _load_vocab(root: Path):
    """加载 `scripts/v2/CLI词表.py`（夹具里没有 ⇒ 返回 None，F14 不判）。"""
    p = root / "scripts" / "v2" / "CLI词表.py"
    if not p.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location(
            f"cli_vocab_{abs(hash(str(p))) & 0xFFFFFF}", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)                                 # type: ignore[union-attr]
        return mod
    except Exception:                                                # noqa: BLE001
        return None


def registry_check(root: Path, md_src: Path | None = None) -> tuple[list[str], dict]:
    """F11：命令注册表 ↔ 实际入口**双向**一致（判据与 `--registry-only` 共用，只有一处实现）。

    返回 (fails, info)。双向：有脚本没登记（`adata` 调不到）红；登记了不存在的（死条目）也红；
    md_tools 子命令侧：注册表的 md 条目 ↔ `main.rs` 分派臂一一对应。
    """
    root = root.resolve()
    md_src = md_src or root / "scripts" / "md_tools" / "src" / "main.rs"
    fails: list[str] = []
    info = dict(loaded=False, n_py=0, n_md=0, path=str(root / "scripts" / "v2" / "CLI注册表.py"))
    entries = [p.relative_to(root).as_posix() for p in collect_entries(root)]
    libs = {r for r in entries if r in LIBRARY_REGISTRY}
    md = md_tools_facts(md_src)
    reg_path = root / "scripts" / "v2" / "CLI注册表.py"
    if not reg_path.is_file():
        return ([f"F11 找不到命令注册表 scripts/v2/CLI注册表.py"
                 f"（`adata` 与文档都靠它；缺了命令面就没有单一来源）"], info)
    try:
        _spec = importlib.util.spec_from_file_location(
            f"cli_registry_{abs(hash(str(reg_path))) & 0xFFFFFF}", reg_path)
        reg = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(reg)                                    # type: ignore[union-attr]
    except Exception as ex:                                             # noqa: BLE001
        return ([f"F11 注册表加载失败 {rel_of(reg_path)}: {type(ex).__name__}: {ex}"], info)
    reg_py = {c["entry"] for c in reg.COMMANDS if c.get("kind") == "py"}
    actual_py = {e for e in entries if e not in libs}
    unregistered = sorted(actual_py - reg_py)
    ghost = sorted(reg_py - actual_py)
    if unregistered:
        fails.append(f"F11 未登记到 CLI注册表（{len(unregistered)} 个）: {unregistered[:6]}"
                     f"（`adata help` 看不到它们；补一行即可）")
    if ghost:
        fails.append(f"F11 注册表里的入口不存在（{len(ghost)} 个）: {ghost[:6]}（死条目 ⇒ 删掉）")
    reg_md = {c["verb"] for c in reg.COMMANDS if c.get("domain") == "md"}
    if md["arms"] and reg_md != set(md["arms"]):
        only_reg = sorted(reg_md - set(md["arms"]))
        only_arm = sorted(set(md["arms"]) - reg_md)
        fails.append(f"F11 md 注册表 ↔ md_tools 分派臂不一致：只在注册表 {only_reg} / 只在分派臂 {only_arm}")
    info.update(loaded=True, n_py=len(reg_py), n_md=len(reg_md),
                writes=[c["entry"] for c in reg.COMMANDS if c.get("writes")],
                by_entry={c["entry"]: (c.get("domain", ""), c.get("stability", ""), bool(c.get("writes")))
                          for c in reg.COMMANDS if c.get("kind") == "py"},
                # 能力面四栏（F20/F21/W14/W18/W19）+ 退役标记（F21 的豁免口径、F22 的判据输入）
                caps={c["entry"]: dict(verb=c.get("verb", ""), stability=c.get("stability", ""),
                                       machine=bool(c.get("machine")), dry=bool(c.get("dry")),
                                       retired=bool(c.get("retired")))
                      for c in reg.COMMANDS if c.get("kind") == "py"})
    return fails, info




# ────────────────────────────────────────────────────────────── 清单文档
#: apps 侧子命令的**可机械读出来源**（读不到就写"未声明"，不许猜）
_APP_VERB_CONSTS = ("KNOWN_SUBCOMMANDS", "SUBCOMMANDS")


def _declared_verbs(cli_path: Path) -> list[str]:
    """从 `apps/<名>/cli.py` 的模块级常量里读出子命令名（AST，**不 import、不跑进程**）。"""
    try:
        tree = ast.parse(cli_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return []
    for node in tree.body:
        tgts = []
        if isinstance(node, ast.Assign):
            tgts = node.targets
        elif isinstance(node, ast.AnnAssign):
            tgts = [node.target]
        if not any(getattr(t, "id", None) in _APP_VERB_CONSTS for t in tgts):
            continue
        try:
            val = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            continue
        if isinstance(val, (list, tuple)):
            return [str(v) for v in val if isinstance(v, str)]
    return []


def apps_subcommands(root: Path | None = None) -> list[dict]:
    """`CLI注册表._APPS` 里 `python -m <app>` 那一档的子命令清单（机械发现）。

    为什么需要（2026-11-03）：apps 侧 CLI **不在** `collect_entries` 的扫描面里
    （它们不是 `scripts/v2` 下的独立脚本），而 `_APPS` 只登记到"app 名"。
    ⇒ 新增的 `strategy review` 这类子命令**在清单上完全看不见**（实测全库 grep 无此行），
    违反"CLI 清单 = 发现入口"的定位。本函数只读 AST，**不真跑进程**（真跑会触发写库）。
    """
    root = root or ROOT
    reg_path = root / "scripts" / "v2" / "CLI注册表.py"
    try:
        spec = importlib.util.spec_from_file_location(
            f"cli_registry_apps_{abs(hash(str(reg_path))) & 0xFFFFFF}", reg_path)
        reg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reg)                              # type: ignore[union-attr]
        entries = [c for c in reg._APPS if c.get("kind") == "py-m"]
    except Exception:                                            # noqa: BLE001
        return []
    #: 2026-11-11（DEF-20261110-82）：允许把**单个子命令**单独登记一档稳定性。
    #: `verb_scope="paper"` 表示"这一行只代表 strategy 的 paper 子命令"（理由是它零生产消费者、
    #: 属手工专用，而整个 app 是「稳定」）—— 不这样就会出现"paper 挂在稳定档下 = 谎报在役"。
    #: 口径：被 scoped 的动词从 app 主行里**摘掉**，只在该子命令行出现，防重复/防两个稳定性打架。
    scoped: dict[tuple[str, str], dict] = {}
    for c in entries:
        vs = str(c.get("verb_scope") or "").strip()
        if not vs:
            continue
        nm = str(c.get("entry", "")).split(".", 1)[-1]
        scoped[(nm, vs)] = c
    out = []
    for c in entries:
        if str(c.get("verb_scope") or "").strip():
            continue
        name = str(c.get("entry", "")).split(".", 1)[-1]
        cli = root / "apps" / name / "cli.py"
        verbs = _declared_verbs(cli) if cli.is_file() else []
        out.append({"name": name, "entry": c.get("entry", ""),
                    "stability": c.get("stability", ""), "doc": c.get("doc", ""),
                    "verbs": [v for v in verbs if (name, v) not in scoped]})
    for (name, v), c in sorted(scoped.items()):
        out.append({"name": name, "entry": c.get("entry", ""),
                    "stability": c.get("stability", ""), "doc": c.get("doc", ""),
                    "verbs": [v]})
    return out


def render_doc(j: dict) -> str:
    inv = j["inventory"]
    lines = [
        "# CLI 清单（机械生成，勿手改）",
        "",
        "> 生成：`%PY% scripts\\v2\\质检\\CLI体检.py --write-doc`；校验：`--check-doc`",
        "> 判据：同脚本（门禁「CLI 契约」域）。规范正本：`.agents\\docs\\CLI接口规范.md`。",
        "> ⚠️ 本清单是**发现入口**，不是「合格证书」：判据状态看 `--check` 的红/绿。",
        "",
        "## 0. 怎么调（Agent 最短路径）",
        "",
        "- **统一入口（首选）**：`%PY% scripts\\v2\\adata.py <域> <动词> [参数…]`"
        "（`adata help` 列默认面（隐藏 `一次性`，`--all` 全列）；`adata which <域> <动词>` 打印真实命令；"
        "域/命令的唯一真相 = `scripts\\v2\\CLI注册表.py`，门禁「CLI 注册表」域判双向一致）",
        "- Python 脚本：`%PY% <路径> [--json] [--help]`（`%PY%` = `E:\\A-data\\.venv\\Scripts\\python.exe`）",
        "- Rust 二进制：`md_tools <子命令> [--json]`（制品 `scripts\\md_tools\\target\\release\\md_tools.exe`）",
        "- 机器输出：`--json` → stdout 末行 envelope `{schema:1, ok, command, data|error}`；退出码 0/1/2/3",
        "- 人读输出：一般走 stdout（Rust 侧 stderr）；`--help` 打用法退 0；未知旗标退 2",
        "",
        # DEF-20261110-29（2026-11-30）：退役项不许平铺成"在役 N 个" —— 分列在役/退役，
        # 数字从分派臂派生（与 md_tools help --json 的 n_active 同源）。
        f"## 1. md_tools 子命令（{len(j['md_tools']['arms']) - len([a for a in j['md_tools']['arms'] if a in DEPRECATED_SUBCOMMANDS])} 个在役"
        f" + {len([a for a in j['md_tools']['arms'] if a in DEPRECATED_SUBCOMMANDS])} 个已退役（调用即 rejected），Rust）",
        "",
        "| 子命令 | 怎么发现 |",
        "|:--|:--|",
    ]
    for a in j["md_tools"]["arms"]:
        tag = "（已退役）" if a in DEPRECATED_SUBCOMMANDS else ""
        lines.append(f"| `{a}`{tag} | `md_tools {a} --help` |")
    lines += [
        "",
        "## 2. scripts\\v2 Python CLI",
        "",
        "| 域 | 稳定性 | 入口 | 命令 | 类型 | 写数据 | dry-run | `--json` | envelope | 说明 |",
        "|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|",
    ]
    for e in inv:
        if e["kind"] == "库":
            continue
        rel = e["entry"]
        cmd = "%PY% " + rel.replace("/", "\\")
        env = "✓" if (e["json"] and e["schema"]) else ("缺 schema" if e["json"] else "—")
        dry = "✓" if "--dry-run" in (e.get("declared") or []) else "—"
        lines.append(f"| {e.get('domain') or '—'} | {e.get('stability') or '—'} | `{rel}` | `{cmd}` | "
                     f"{e['kind']} | {'W' if e.get('writes') else '—'} | {dry} | "
                     f"{'✓' if e['json'] else '—'} | {env} | {(e['doc'] or '(无说明)')[:48]} |")
    # ── §2b apps 侧子命令（2026-11-03：`strategy review` 这类子命令此前在清单上完全看不见）──
    # ⚠️ 2026-11-11：必须传**本次判据的 root**（工作树里跑时默认 ROOT 写死主仓 ⇒ 读到主仓的
    # 注册表/`cli.py`，§2b 会与本次 inventory 不同源；实测 paper 单列行因此不生效）。
    _apps = apps_subcommands(Path(j.get("root") or ROOT))
    lines += [
        "",
        "## 2b. apps 侧子命令（`adata app <名>` / `python -m <名>`；机械生成）",
        "",
        "> ⚠️ **不在 F1~F15 判据面**（`collect_entries` 只扫 `scripts\\v2` 下的独立脚本）——"
        "本节只解决**可发现性**：子命令名从 `apps\\<名>\\cli.py` 的 `KNOWN_SUBCOMMANDS` 用 AST 读出"
        "（**不真跑进程**）；读不到的 app 明确写「未声明」，**不猜**。",
        "",
        "| app | 稳定性 | 子命令 | 真实命令 |",
        "|:--|:--|:--|:--|",
    ]
    if not _apps:
        lines.append("| — | — | — | （`CLI注册表._APPS` 读取失败） |")
    for a in _apps:
        nm = a["name"]
        if a["verbs"]:
            for v in a["verbs"]:
                lines.append(f"| `{nm}` | {a['stability'] or '—'} | `{v}` | `%PY% -m {nm} {v} --help` |")
        else:
            lines.append(f"| `{nm}` | {a['stability'] or '—'} | （未声明） | `%PY% -m {nm} --help` |")
    lines += [
        "",
        f"## 3. 库豁免（{j['n_library']} 个，非 CLI 面）",
        "",
        "| 模块 | 理由 |",
        "|:--|:--|",
    ]
    for rel, why in sorted(LIBRARY_REGISTRY.items()):
        lines.append(f"| `{rel}` | {why} |")
    lines += [
        "",
        "## 3b. 数据流 JSON（`--json` 输出数据本身，不套 envelope — 已登记 + **绑活 DEF 锚**）",
        "",
        "> 判据 = **F12**（2026-10-26，DEF-20261026-41）：未登记 ⇒ FAIL；登记的锚缺失/已关单 ⇒ FAIL；",
        "> 锚仍 open ⇒ W12 WARN（每次运行点名）。**登记不是永久豁免。**",
        "",
        "| 入口 | 输出是什么 | 锚（仍 open 的单） |",
        "|:--|:--|:--|",
    ]
    for rel in j.get("bare_json", []):
        _ent = BARE_JSON_REGISTRY.get(rel)
        _why = _ent.get("why", "") if isinstance(_ent, dict) else str(_ent or "")
        _did = _ent.get("def", "") if isinstance(_ent, dict) else ""
        lines.append(f"| `{rel}` | {_why} | {_did or '(缺)'} |")
    # ── §3c 写数据层命令 × `--dry-run`（2026-10-21 批 C：把工作区手写的 dry_run矩阵.md 资产化）
    #  为什么写进清单而不留在工作区：工作区文件按约定"可整体清理"，而这张矩阵是 W11 的配套口径
    #  ⇒ 清掉就等于判据失去解释。机械生成 ⇒ 永不漂。
    _writes = [e for e in inv if e.get("writes") and e["kind"] != "库"]
    _has = [e for e in _writes if "--dry-run" in (e.get("declared") or [])]
    _exe = [e for e in _writes if e["entry"] in DRY_EXEMPT]
    _has_rel = {e["entry"] for e in _has}
    _exe_rel = {e["entry"] for e in _exe}
    _todo = [e for e in _writes if e["entry"] not in _has_rel and e["entry"] not in _exe_rel]
    lines += [
        "",
        "## 3c. 写数据层命令 × `--dry-run`（机械生成；判据 = W11）",
        "",
        f"写数据层命令 **{len(_writes)}** 个：已有 `--dry-run` **{len(_has)}** · "
        f"登记豁免 **{len(_exe)}** · **待补 {len(_todo)}**。",
        "",
        "口径：`--dry-run` 必须**短路在第一次写入之前**（只读挂载算计划 → 打印 → rc=0），"
        "**不写 lake / 不写原始层 / 不落文件**。已验证方式见 `.agents\\docs\\CLI接口规范.md` §6.4。",
        "",
        "| 状态 | 入口 | 说明 |",
        "|:--|:--|:--|",
    ]
    for e in _has:
        lines.append(f"| ✅ 有 | `{e['entry']}` | `--dry-run` 只出计划、不写库 |")
    for e in _exe:
        lines.append(f"| ⬜ 豁免 | `{e['entry']}` | {DRY_EXEMPT[e['entry']]} |")
    for e in _todo:
        lines.append(f"| 🔴 待补 | `{e['entry']}` | W11 告警中 |")
    lines += [
        "",
        "## 4. 已知边界",
        "",
        "- **动态探测只在静态判据通过时执行**：没 `--help` 路径的脚本**绝不真跑**"
        "（历史上那样会跑主流程、触发全量写库）。⇒ 新增/坏掉的脚本先静态红，修好才被真跑校验。",
        "- **apps\\ 侧 CLI**（`apps\\strategy\\cli.py`、`apps\\live\\cli.py`、`apps\\sim_train\\cli.py`）"
        "**2026-10-21 已登记进 `CLI注册表._APPS`**（`adata app <动词>` 可发现、可分派，"
        "`python -m apps.<名>`）；但**尚未纳入本域扫描面**（F1~F15 不判它们）—— 纳入需先补静态识别规则"
        "（它们不是 `scripts/v2` 下的独立脚本，`collect_entries` 扫不到）。"
        "🔴 **2026-11-03 补一层**：子命令名已在 **§2b** 机械列出（读 `apps\\<名>\\cli.py` 的 `KNOWN_SUBCOMMANDS`），"
        "**参数面仍不判**（`--help` 里写了什么、接受哪些旗标，本域不管）。",
        # 🔴 DEF-20261022-05（2026-10-22）：apps 侧参数语义**不在** F1~F15 扫描面里，但有一条必须
        # 写死在清单上（缺陷单验收：`--mode rolling` 的实际状态要在 --help / 本清单 / 回测产物规范
        # 三处明写，且 `--check-doc` 必须 PASS）。写在这里而不是手改清单：本文件是清单的**生成源**，
        # 手改会被 `--write-doc` 覆盖、`--check-doc` 也会报漂移。
        "- **`strategy backtest --mode rolling` = 只是目录标签**（`apps\\strategy\\cli.py` 的 "
        "`ROLLING_IS_LABEL_ONLY=True`）：它能过值域校验、产物目录按 `_rolling` 命名，但管线里"
        "**没有**滚动/多折逻辑（行为与 `--mode full` 相同）。要 IS/OOS 请用 "
        "`python -m strategy sweep`（train=`in_sample` / OOS=`out_of_sample`）；"
        "口径见 `.agents\\docs\\回测产物规范.md`「★ 模式 rolling」。"
        "判据 = `apps\\strategy\\tests\\test_backtest_cli.py` 的 `[mode]` 段（文档与实现不一致即红）。",
        "- **英文别名（F15）**：`_cli` 路线的别名由 `_cli.normalize_flags` 自动生效（帮助不列，"
        "可发现性由本清单 + CLI接口规范 §5 承担）；其他路线必须在 `--help` 里暴露别名，否则 F15 红。",
        "- `--help` **超时 = 硬红**（判据 F5：说明帮助路径在重活之后）；只有「跑完但 >20s」才 WARN（`--help-max-secs` 可调）。",
        "",
    ]
    return "\n".join(lines) + "\n"


# ────────────────────────────────────────────────────────────── 自检
FIX_CLI = '''# -*- coding: utf-8 -*-
"""夹具 CLI 守卫（模仿仓内 scripts/v2/_cli.py 的两件事：编码兜底 + --help/未知旗标）。"""
import sys
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def guard_argv(known=(), usage="", value_flags=(), command="", allow_positional=True):
    argv = sys.argv[1:]
    for a in argv:
        if a in ("-h", "--help"):
            print((usage or "usage").strip())
            raise SystemExit(0)
    for a in argv:
        if a.startswith("-") and a not in set(known):
            print("bad_args: 未知参数 " + a, file=sys.stderr)
            raise SystemExit(2)
    return argv
'''

DEFAULT_MAIN_RS = '''const SUBCOMMANDS: &[(&str, &str)] = &[
    ("build-biz", "入库"),
];

fn usage_text() -> String {
    "usage: md_tools <build-biz> [...]
  build-biz     --full"
        .to_string()
}

fn real_main() -> i32 {
    let r = match cmd.as_str() {
        "build-biz" => cmd_build_biz(&rest),
        _ => Err("bad_args".to_string().into()),
    };
    0
}
'''

_REG_OK_SCRIPT = '''# -*- coding: utf-8 -*-
"""好脚本：合规 CLI（用法行 + argparse + envelope）。用法：a.py [--json]"""
import argparse
import json
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--json", action="store_true")
a = ap.parse_args()
print(json.dumps({"schema": 1, "ok": True, "command": "a", "data": {}}))
sys.exit(0)
'''

_SUB_OK = '''# -*- coding: utf-8 -*-
"""好脚本：子命令式，声明与 help --json 一致。用法：sub_ok.py <a|b> [--json]"""
import json, sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
SUBCOMMANDS = (("a", "甲"), ("b", "乙"))
if sys.argv[1:2] == ["help"] and "--json" in sys.argv:
    print(json.dumps({"schema": 1, "ok": True, "command": "sub_ok help",
                      "data": {"commands": [{"name": n, "summary": s} for n, s in SUBCOMMANDS]}}))
    sys.exit(0)
if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
    print(__doc__)
    sys.exit(0)
if sys.argv[1] not in ("a", "b"):
    print("bad_args: 未知参数 " + sys.argv[1], file=sys.stderr)
    sys.exit(2)
print(json.dumps({"schema": 1, "ok": True, "command": "sub_ok " + sys.argv[1], "data": {}}))
sys.exit(0)
'''

_VOCAB_STUB = '''# -*- coding: utf-8 -*-
"""夹具版词表：只认"含汉字即新增"（真表在 scripts/v2/CLI词表.py）。"""


def violations(flags):
    return [(f, "new-cjk") for f in flags if any("一" <= ch <= "龥" for ch in f)]
'''


def _real_vocab_src() -> str:
    """读**仓内真** `CLI词表.py` 的源码，供 F15 夹具体验（词表与判据同源，别另造一份）。

    读不到就退化成空词表（F15 自检会因"没有 ALIASES"而跳过 —— 那是显式的、不静默）。
    """
    p = Path(__file__).resolve().parent.parent / "CLI词表.py"
    try:
        return p.read_bytes().decode("utf-8")
    except Exception:                                            # noqa: BLE001
        return "# -*- coding: utf-8 -*-\nALIASES: dict[str, str] = {}\n\n\ndef violations(flags):\n    return []\n"


#: F15 夹具：argparse 只声明中文旗标、帮助里没有英文别名 ⇒ 判据该红
_ALIAS_GAP = '''# -*- coding: utf-8 -*-
"""用法：alias_gap.py [--日期 D] [--json]"""
import argparse, json, sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--日期", dest="date")
ap.add_argument("--json", action="store_true")
a = ap.parse_args()
print(json.dumps({"schema": 1, "ok": True, "command": "alias_gap", "data": {}}))
sys.exit(0)
'''

#: F16~F19 的**正例夹具**（DEF-20261023-05）：一支"照规范写"的 `日志.py`。
#: 负例在 CASES 里用 `.replace(...)` 各改坏一处 —— 这样四条判据的"牙齿"都咬在同一支已知正确的样本上，
#: 谁红就能立刻说是哪一条契约坏了（而不是"脚手架坏了"）。
_LOG_FIX = '''# -*- coding: utf-8 -*-
"""日志（夹具）：用法：日志.py {list|prune} [--limit N] [--days N] [--json]"""
import json
import sys

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
_KNOWN_FLAGS = ("--json", "--limit", "--days")
SUB = ("list", "prune")


def _usage(sub=None):
    if sub:
        return "用法：日志.py %s [--limit N] [--days N] [--json]" % sub
    return "用法：日志.py {list|prune} …（根帮助；子命令 --help 看细节）"


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(_usage())
        return 0
    if argv[0] in SUB:
        rest = argv[1:]
        if any(x in ("-h", "--help") for x in rest):
            print(_usage(argv[0]))
            return 0
        for flag, low in (("--limit", 1), ("--days", 1)):
            if flag in rest:
                try:
                    n = int(rest[rest.index(flag) + 1])
                except (IndexError, ValueError):
                    print("bad_args: %s 必须是整数（整数 ≥%d）" % (flag, low), file=sys.stderr)
                    return 2
                if n < low:
                    print("bad_args: %s 必须 ≥%d" % (flag, low), file=sys.stderr)
                    return 2
        if "--json" in rest:
            print(json.dumps({"schema": 1, "ok": True, "command": "日志", "data": {}}))
            return 0
        print("人读视图（夹具）")
        return 0
    print("未知参数：%s（--help 看用法）" % argv[0], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

CASES = [
    # (名字, {相对路径: 源码}, 期望的 fail 前缀集合, 期望的 warn 前缀集合)
    ("ok_argparse", {
        "scripts/v2/ok_argparse.py": '''# -*- coding: utf-8 -*-
"""好脚本：argparse + reconfigure + --json + schema。"""
import argparse, json, sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.json:
        print(json.dumps({"schema": 1, "ok": True, "command": "ok_argparse", "data": {}}))
    else:
        print("OK")
    return 0
if __name__ == "__main__":
    sys.exit(main())
''',
    }, set(), set()),

    ("no_help", {
        "scripts/v2/no_help.py": '''# -*- coding: utf-8 -*-
"""没有帮助路径的脚本。"""
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
print("干主流程（--help 也会跑起来）")
sys.exit(0)
''',
    }, {"F2", "F6"}, set()),

    ("docstring_only_help", {
        "scripts/v2/docstring_only_help.py": '''# -*- coding: utf-8 -*-
"""用法：本脚本支持 --help（但这只是文档字符串里的字面量，没有处理路径）。"""
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
print("主流程")
sys.exit(0)
''',
    }, {"F2", "F6"}, set()),

    ("ok_guard", {
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/ok_guard.py": '''# -*- coding: utf-8 -*-
"""好脚本：接 _cli 守卫（导入即编码兜底）。用法：ok_guard.py [--json]"""
import json, sys
from _cli import guard_argv
if __name__ == "__main__":
    guard_argv(("--json",), __doc__, command="ok_guard")
    print(json.dumps({"schema": 1, "ok": True, "command": "ok_guard", "data": {}}))
    sys.exit(0)
''',
    }, set(), set()),

    ("module_guard_imported", {
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/mod_guard.py": '''# -*- coding: utf-8 -*-
"""坏脚本：守卫在模块级，却被别的模块 import。用法：mod_guard.py [--json]"""
import json, sys
from _cli import guard_argv
guard_argv(("--json",), __doc__, command="mod_guard")
SCHEMA_ENVELOPE = {"schema": 1}


def helper():
    return 1
''',
        "scripts/v2/importer.py": '''# -*- coding: utf-8 -*-
"""调用方：import 了 mod_guard（自己也是合规 CLI）。"""
import json
from _cli import guard_argv
import mod_guard

if __name__ == "__main__":
    guard_argv(("--json",), __doc__, command="importer")
    print(json.dumps({"schema": 1}))
    print(mod_guard.helper())
''',
    }, {"F4"}, set()),

    ("no_reconfigure", {
        "scripts/v2/no_reconfigure.py": '''# -*- coding: utf-8 -*-
"""坏脚本：有 argparse 但没编码兜底（GBK 管道下打 ✓ 会崩）。"""
import argparse, json, sys
ENVELOPE = ("schema", "ok", "command")
def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true")
    ap.parse_args()
    print(json.dumps({"schema": 1, "ok": True, "command": "no_reconfigure"}))
    print("OK ✓")
    return 0
if __name__ == "__main__":
    sys.exit(main())
''',
    }, {"F3"}, set()),

    ("help_rc1", {
        "scripts/v2/help_rc1.py": '''# -*- coding: utf-8 -*-
"""坏脚本：--help 退 1（不算帮助路径可用）。"""
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
if "--help" in sys.argv:
    print("这算帮助？")
    sys.exit(1)
print("主流程")
sys.exit(0)
''',
    }, {"F5", "F6"}, set()),

    ("ignore_unknown", {
        "scripts/v2/ignore_unknown.py": '''# -*- coding: utf-8 -*-
"""坏脚本：认 --help 但静默接受未知旗标（rc=0）。"""
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
if "--help" in sys.argv:
    print("用法：ignore_unknown.py")
    sys.exit(0)
print("主流程")
sys.exit(0)
''',
    }, {"F6"}, set()),

    ("undeclared_flag", {
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/ranked.py": '''# -*- coding: utf-8 -*-
"""坏脚本：白名单漏了调用点传的那个旗标。用法：ranked.py [--json]"""
import json, sys
from _cli import guard_argv
_KNOWN_FLAGS = ("--json",)
if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command="ranked")
    print(json.dumps({"schema": 1}))
    sys.exit(0)
''',
        "scripts/v2/caller.py": '''# -*- coding: utf-8 -*-
"""调用方：真传了一个白名单外的旗标。用法：caller.py [--json]"""
import json, subprocess, sys
from _cli import guard_argv
if __name__ == "__main__":
    guard_argv(("--json",), __doc__, command="caller")
    print(json.dumps({"schema": 1}))
    subprocess.run([sys.executable, "ranked.py", "--oops", "1"])
''',
    }, {"F7"}, set()),

    ("json_without_schema", {
        "scripts/v2/json_noschema.py": '''# -*- coding: utf-8 -*-
"""脚本：--json 但没走 envelope（缺 schema）。"""
import argparse, json, sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--json", action="store_true")
a = ap.parse_args()
print(json.dumps({"n": 1}))
sys.exit(0)
''',
    }, {"F12"}, set()),

    # 🔴 DEF-20261026-41：**已登记 + 活锚** ⇒ 只 WARN（不静默、也不 FAIL —— 缺陷单还开着）
    ("bare_json_registered_live", {
        "scripts/v2/落地/实时快照.py": '''# -*- coding: utf-8 -*-
"""已登记的数据流 JSON（快照 payload）：--json 输出数据本身，不套 envelope。"""
import argparse, json, sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--json", action="store_true")
a = ap.parse_args()
print(json.dumps({"bars": 1}))
sys.exit(0)
''',
    }, set(), {"W12"}),

    # 🔴 W13（2026-10-27 新增，DEF-20261026-41 的**假绿通道**）：`schema_lit` 只要求"源码里有一个
    #    值等于 `schema` 的字符串常量"—— 于是**解析别人 envelope 的脚本**（`if "schema" in payload:`）
    #    也算"自己走了 envelope"，而它自己的 `--json` 输出还是裸 dict。
    #    本夹具钉住：这种情况 F12 不红（不引入假红），但必须点名 W13（可见性）。
    #    反证：把 `schema_strong` 的 dict-键/下标/关键字判定删掉 ⇒ 本夹具不再出 W13 ⇒ 这条红。
    ("schema_only_in_parsing", {
        "scripts/v2/doccmp_envelope.py": '''# -*- coding: utf-8 -*-
"""脚本：--json 输出**裸 dict**，源码里的 "schema" 只是用来解析**别人**的输出。

用法：doccmp_envelope.py [--json]
"""
import argparse, json, sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--json", action="store_true")
a = ap.parse_args()
payload = json.loads('{"schema": 1, "data": {"n": 1}}')
if "schema" in payload:
    print(json.dumps({"n": payload["data"]["n"]}))
sys.exit(0)
''',
    }, set(), {"W13"}),

    ("library_exempt", {
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/rulelib.py": '''# -*- coding: utf-8 -*-
"""纯库：被别的模块 import，no argv。"""
RULES = {"a": 1}
''',
        "scripts/v2/user.py": '''# -*- coding: utf-8 -*-
"""用 rulelib 的脚本（自身也是合规 CLI）。用法：user.py [--json]"""
import json
from _cli import guard_argv
import rulelib

if __name__ == "__main__":
    guard_argv(("--json",), __doc__, command="user")
    print(json.dumps({"schema": 1, "rules": rulelib.RULES}))
''',
    }, set(), set()),   # 库 ⇒ 既无 fail 也无 warn（除非登记过期）

    ("syntax_error", {
        "scripts/v2/broken.py": '''# -*- coding: utf-8 -*-
"""语法坏。"""
def f(:
    pass
''',
    }, {"F1"}, set()),

    ("help_timeout", {
        "scripts/v2/help_timeout.py": '''# -*- coding: utf-8 -*-
"""超时脚本：--help 之前 sleep。"""
import sys, time
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
if "--help" in sys.argv:
    time.sleep(30)
    sys.exit(0)
time.sleep(30)
''',
    }, {"F5", "F6"}, set()),

    ("fake_guard_name", {
        # 2026-10-20 验收构造的**假绿**：函数名含 "guard" 但不是守卫 ⇒ 首版当成帮助路径、
        # 还真起进程把主流程跑了。现在按"守卫家族名 or 签名(known=/value_flags=/allow_positional=)"判。
        "scripts/v2/fake_guard.py": '''# -*- coding: utf-8 -*-
"""坏脚本：调一个名字像守卫、实际什么都不做的函数。"""
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")


def pools_guard_live(*a, **k):
    return None


if __name__ == "__main__":
    pools_guard_live()
    print("主流程跑了")
    sys.exit(0)
''',
    }, {"F2", "F6"}, set()),

    ("argparse_importfrom", {
        # 2026-10-20 验收构造的**假红**：`from argparse import ArgumentParser` 与 import argparse 等价
        "scripts/v2/af_ok.py": '''# -*- coding: utf-8 -*-
"""好脚本：from argparse import ArgumentParser（首版误判红）。用法：af_ok.py [--json]"""
import json
import sys
from argparse import ArgumentParser
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
ap = ArgumentParser(description=__doc__)
ap.add_argument("--json", action="store_true")
a = ap.parse_args()
print(json.dumps({"schema": 1, "ok": True, "command": "af_ok"}))
sys.exit(0)
''',
    }, set(), set()),

    # ── 以下 6 例 = 2026-10-20 对抗审查的**假绿**样本（每条都曾判绿）──
    ("dead_compare_help", {
        # G1：无关的 `== "--help"` 比较冒充帮助路径 ⇒ 判据会真起进程跑主流程
        "scripts/v2/dead_cmp.py": '''# -*- coding: utf-8 -*-
"""坏脚本：日志统计里有一句 == "--help"，但其实没有帮助路径。"""
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
LOG = ["a", "--help", "b"]
for ln in LOG:
    if ln.strip() == "--help":
        n_help_like = 1
print("主流程跑了（--help 也会跑到这里）")
sys.exit(0)
''',
    }, {"F2", "F6"}, set()),

    ("argparse_unwired", {
        # G2：import argparse 但从未 parse_args（重构残留）
        "scripts/v2/arg_unwired.py": '''# -*- coding: utf-8 -*-
"""坏脚本：import 了 argparse 但没接任何解析器。"""
import argparse
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
print("主流程跑了（--help 也照样跑）")
sys.exit(0)
''',
    }, {"F2", "F6"}, set()),

    ("reconf_in_comment", {
        # G3：兜底只活在注释里
        "scripts/v2/reconf_comment.py": '''# -*- coding: utf-8 -*-
"""坏脚本：注释里写了 reconfigure，实际没有。用法：reconf_comment.py [--json]"""
# 这里应该做 sys.stdout.reconfigure(encoding="utf-8") —— 但只是注释
import argparse
import sys
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--json", action="store_true")
a = ap.parse_args()
print("OK ✓")
sys.exit(0)
''',
    }, {"F3", "F12"}, set()),

    ("reconf_gbk", {
        # G4：reconfigure 到 gbk 也算兜底 ⇒ 反而钉死 GBK
        "scripts/v2/reconf_gbk.py": '''# -*- coding: utf-8 -*-
"""坏脚本：把 stdout 钉成 gbk。用法：reconf_gbk.py [--json]"""
import argparse
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="gbk", errors="replace")
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--json", action="store_true")
a = ap.parse_args()
print("OK ✓")
sys.exit(0)
''',
    }, {"F3", "F12"}, set()),

    ("help_no_usage", {
        # G5：--help 只打一行弃用通知，零用法信息
        "scripts/v2/help_junk.py": '''# -*- coding: utf-8 -*-
"""坏脚本：帮助只有一行弃用通知。"""
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
if "--help" in sys.argv or "-h" in sys.argv:
    print("已弃用，请改用别的脚本")
    sys.exit(0)
print("主流程")
sys.exit(0)
''',
    }, {"F5", "F6"}, set()),

    ("bogus_rc_coincidence", {
        # G6：rc=2 来自"缺必填参数"，未知旗标其实被 parse_known_args 吞了
        "scripts/v2/bogus_coin.py": '''# -*- coding: utf-8 -*-
"""坏脚本：未知旗标被吞，rc=2 只因缺 --input。用法：bogus_coin.py [--input F] [--json]"""
import argparse
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--input")
ap.add_argument("--json", action="store_true")
a, unknown = ap.parse_known_args()
if not a.input:
    print("bad_args: 缺 --input", file=sys.stderr)
    sys.exit(2)
print("主流程")
sys.exit(0)
''',
    }, {"F6", "F12"}, set()),

    ("f7_dynamic_argv", {
        # G7：调用点用 `+ EXTRA` 拼旗标 ⇒ 静态扫不到，必须至少 WARN
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/dyn_callee.py": '''# -*- coding: utf-8 -*-
"""被调用方：白名单只有 --json。用法：dyn_callee.py [--json]"""
import json, sys
from _cli import guard_argv
_KNOWN_FLAGS = ("--json",)
if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command="dyn_callee")
    print(json.dumps({"schema": 1}))
    sys.exit(0)
''',
        "scripts/v2/dyn_caller.py": '''# -*- coding: utf-8 -*-
"""调用方：用变量拼旗标（静态判不出）。用法：dyn_caller.py [--json]"""
import json, subprocess, sys
from _cli import guard_argv
EXTRA = ["--quiet", "--fast"]
if __name__ == "__main__":
    guard_argv(("--json",), __doc__, command="dyn_caller")
    print(json.dumps({"schema": 1}))
    subprocess.run([sys.executable, "dyn_callee.py"] + EXTRA)
''',
    }, set(), {"W8"}),

    ("f7_fixture_list_not_callsite", {
        # 2026-11-18：**断言清单一律不是调用点**（`研究工场体检.py::check_memory_gate` 的假红来源）。
        # 反例守：把 `need = ["…callee…", "--bogus"]` 这种"源码必须含这些字面量"的清单
        # 当成 argv ⇒ F7 会对被点名的脚本报「传了未声明旗标」。清单没被喂给起进程函数 ⇒ 不算。
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/fx_callee2.py": '''# -*- coding: utf-8 -*-
"""被调用方：白名单只有 --json。用法：fx_callee2.py [--json]"""
import json, sys
from _cli import guard_argv
_KNOWN_FLAGS = ("--json",)
if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command="fx_callee2")
    print(json.dumps({"schema": 1}))
    sys.exit(0)
''',
        "scripts/v2/fx_fixture_list.py": '''# -*- coding: utf-8 -*-
"""体检类判据：只用**字符串清单**断言源码里有这些要素。用法：fx_fixture_list.py [--json]"""
import json, sys
from _cli import guard_argv

NEED = ["fx_callee2.py", "--bogus", "guard_argv"]


def check(src: str) -> list:
    """缺哪些要素（纯字符串断言，**不起进程**）。"""
    return [n for n in NEED if n not in src]


if __name__ == "__main__":
    guard_argv(("--json",), __doc__, command="fx_fixture_list")
    print(json.dumps({"schema": 1, "ok": True, "command": "fx_fixture_list",
                      "data": {"missing": check(__doc__ or "")}}))
    sys.exit(0)
''',
    }, set(), set()),

    ("f7_real_call_still_red", {
        # 同一次改动的不变式：**真调用点照样判**（把上一例的清单真喂给 subprocess ⇒ 必须 F7 红）。
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/fx_callee3.py": '''# -*- coding: utf-8 -*-
"""被调用方：白名单只有 --json。用法：fx_callee3.py [--json]"""
import json, sys
from _cli import guard_argv
_KNOWN_FLAGS = ("--json",)
if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command="fx_callee3")
    print(json.dumps({"schema": 1}))
    sys.exit(0)
''',
        "scripts/v2/fx_real_caller.py": '''# -*- coding: utf-8 -*-
"""调用方：真起进程并传了未声明旗标。用法：fx_real_caller.py [--json]"""
import json, subprocess, sys
from _cli import guard_argv
if __name__ == "__main__":
    guard_argv(("--json",), __doc__, command="fx_real_caller")
    print(json.dumps({"schema": 1}))
    subprocess.run([sys.executable, "fx_callee3.py", "--bogus"], check=False)
''',
    }, {"F7"}, set()),

    ("md_multiarm", {
        # G8：`"alpha" | "zoo" =>` 的 zoo 既不在 arms 也不在登记表
        "scripts/md_tools/src/main.rs": '''const SUBCOMMANDS: &[(&str, &str)] = &[
    ("alpha", "因子"),
    ("status", "新鲜度"),
];

fn usage_text() -> String {
    "usage: md_tools <alpha | status> [...]"
        .to_string()
}

fn real_main() -> i32 {
    let r = match cmd.as_str() {
        "alpha" | "zoo" => alpha::cmd_alpha(&rest),
        "status" => status::cmd_status(&rest),
        _ => Err("bad_args".to_string().into()),
    };
    0
}
''',
    }, {"F8"}, set()),

    ("md_bin_bad_json", {
        # F9 的牙齿：假 md_tools（.py）`help --json` 不给 envelope
        "scripts/md_tools/src/main.rs": DEFAULT_MAIN_RS,
        "scripts/md_tools/fake_bin.py": '''# -*- coding: utf-8 -*-
import sys
if len(sys.argv) > 1 and sys.argv[1] == "help":
    print("usage: md_tools <build-biz>")
    print("not an envelope")
    sys.exit(0)
if len(sys.argv) > 1:
    print("bad_args: 未知子命令", file=sys.stderr)
    sys.exit(2)
print("usage: md_tools <build-biz>")
''',
    }, {"F9"}, set()),

    ("md_bin_bogus_ok", {
        # F10 的牙齿：未知子命令返回 0
        "scripts/md_tools/src/main.rs": DEFAULT_MAIN_RS,
        "scripts/md_tools/fake_bin.py": '''# -*- coding: utf-8 -*-
import json
import sys
if len(sys.argv) > 1 and sys.argv[1] == "help":
    print(json.dumps({"schema": 1, "ok": True, "command": "help",
                      "data": {"commands": [{"name": "build-biz", "summary": "入库"}]}}))
    sys.exit(0)
print("usage: md_tools <build-biz>")
sys.exit(0)
''',
    }, {"F10"}, set()),

    ("getopt_ok", {
        # R1 的假红：getopt 合规 CLI（--help rc=0 打用法 / 未知旗标 rc=2）
        "scripts/v2/getopt_cli.py": '''# -*- coding: utf-8 -*-
"""好脚本：getopt 解析。用法：getopt_cli.py [--json]"""
import getopt
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
try:
    opts, args = getopt.getopt(sys.argv[1:], "", ["json", "help"])
except getopt.GetoptError as e:
    print("bad_args: option not recognized: " + str(e), file=sys.stderr)
    sys.exit(2)
if any(o in ("--help",) for o, _v in opts):
    print(__doc__)
    sys.exit(0)
import json
print(json.dumps({"schema": 1, "ok": True, "command": "getopt_cli", "data": {}}))
sys.exit(0)
''',
    }, set(), set()),

    ("getopt_import_only", {
        # 2026-10-20 复验 N1：只 `import getopt`、从不调用 ⇒ 不能算帮助/拒绝路径（否则判据会真跑主流程）
        "scripts/v2/getopt_decoy.py": '''# -*- coding: utf-8 -*-
"""坏脚本：只 import getopt，从不解析。"""
import getopt
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
print("主流程跑了（--help 也会跑到这里）")
sys.exit(0)
''',
    }, {"F2", "F6"}, set()),

    ("getopt_str_const", {
        # 2026-10-20 复验 N4：只有 "GetoptError" 字符串常量 ⇒ 同一族（字符串 != 代码）
        "scripts/v2/getopt_lit.py": '''# -*- coding: utf-8 -*-
"""坏脚本：只写了一句 GetoptError 常量。用法：getopt_lit.py [--json]"""
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
HINT = "GetoptError"
print("主流程跑了：" + HINT)
sys.exit(0)
''',
    }, {"F2", "F6"}, set()),

    ("docstring_import_mention", {
        # R3 的假红：docstring 里写了 "import 有模块级守卫"，不得当成真依赖
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/guarded.py": '''# -*- coding: utf-8 -*-
"""坏脚本（守卫在模块级）。用法：guarded.py [--json]"""
import json, sys
from _cli import guard_argv
guard_argv(("--json",), __doc__, command="guarded")
print(json.dumps({"schema": 1}))
''',
        "scripts/v2/mentions.py": '''# -*- coding: utf-8 -*-
"""只读脚本：文档里提到 import 有模块级守卫，但并不真的 import。用法：mentions.py [--json]"""
import json, sys
from _cli import guard_argv
if __name__ == "__main__":
    guard_argv(("--json",), __doc__, command="mentions")
    print(json.dumps({"schema": 1}))
''',
    }, set(), set()),

    ("md_usage_stale", {
        # md_tools 静态判据负例：**分派臂有 kb，登记表 SUBCOMMANDS 里没有** ⇒ F8 红
        # （起因即 2026-10-20 的真实事故：kb 的 8 个入口没进 usage 首行）
        "scripts/md_tools/src/main.rs": '''const SUBCOMMANDS: &[(&str, &str)] = &[
    ("build-biz", "入库"),
    ("status", "新鲜度"),
];

fn usage_text() -> String {
    "usage: md_tools <build-biz | status> [...]
  子命令级帮助：md_tools <子命令> --help"
        .to_string()
}

fn real_main() -> i32 {
    let r = match cmd.as_str() {
        "build-biz" => cmd_build_biz(&rest),
        "status" => status::cmd_status(&rest),
        "kb" => kb::cmd_kb(&rest),
        _ => Err("bad_args".to_string().into()),
    };
    0
}
''',
    }, {"F8"}, set()),
    ("md_usage_ok", {
        # 正例：登记表与分派臂一致 ⇒ F8 绿（证明上一条负例不是"随便就红"）
        "scripts/md_tools/src/main.rs": '''const SUBCOMMANDS: &[(&str, &str)] = &[
    ("build-biz", "入库"),
    ("kb", "知识库"),
    ("status", "新鲜度"),
];

fn usage_text() -> String {
    "usage: md_tools <build-biz | kb | status> [...]
  子命令级帮助：md_tools <子命令> --help"
        .to_string()
}

fn real_main() -> i32 {
    let r = match cmd.as_str() {
        "build-biz" => cmd_build_biz(&rest),
        "kb" => kb::cmd_kb(&rest),
        "status" => status::cmd_status(&rest),
        _ => Err("bad_args".to_string().into()),
    };
    0
}
''',
    }, set(), set()),

    ("help_undocumented", {
        # W9 的牙齿：脚本接受 --limit，但帮助（docstring）只提了 --json
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/undoc.py": '''# -*- coding: utf-8 -*-
"""好脚本：帮助只写了一个旗标，漏了另一个。用法：undoc.py [--json]"""
import json, sys
from _cli import guard_argv
_KNOWN_FLAGS = ("--json", "--limit")
if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=("--limit",), command="undoc")
    print(json.dumps({"schema": 1, "ok": True, "command": "undoc", "data": {}}))
    sys.exit(0)
''',
    }, set(), {"W9"}),

    ("help_stale_flag", {
        # W10 的牙齿：帮助写了脚本并不接受的 --ghost（照着 help 写会 bad_args）
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/stale.py": '''# -*- coding: utf-8 -*-
"""好脚本：帮助里写了不存在的 --ghost。用法：stale.py [--json --ghost]"""
import json, sys
from _cli import guard_argv
_KNOWN_FLAGS = ("--json",)
if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command="stale")
    print(json.dumps({"schema": 1, "ok": True, "command": "stale", "data": {}}))
    sys.exit(0)
''',
    }, set(), {"W10"}),

    ("sub_help_json_ok", {
        # F13 正例：SUBCOMMANDS 声明 ↔ `help --json` 名字集合一致
        "scripts/v2/sub_ok.py": _SUB_OK,
    }, set(), set()),

    ("sub_help_json_mismatch", {
        # F13 负例：声明两个子命令，但 help --json 只给一个 ⇒ 机器发现不到 b
        "scripts/v2/sub_bad.py": _SUB_OK.replace(
            'SUBCOMMANDS = (("a", "甲"), ("b", "乙"))',
            'SUBCOMMANDS = (("a", "甲"), ("b", "乙"), ("c", "丙"))').replace(
            '[{"name": n, "summary": s} for n, s in SUBCOMMANDS]',
            '[{"name": "a", "summary": "甲"}]'),
    }, {"F13"}, set()),

    ("f14_new_cjk_flag", {
        # F14 的牙齿：脚本新增了一个没登记的中文旗标
        "scripts/v2/_cli.py": FIX_CLI,
        "scripts/v2/CLI词表.py": _VOCAB_STUB,
        "scripts/v2/cjk_new.py": '''# -*- coding: utf-8 -*-
"""坏脚本：新增了未登记的中文旗标。用法：cjk_new.py [--json] [--新旗标]"""
import json, sys
from _cli import guard_argv
_KNOWN_FLAGS = ("--json", "--新旗标")
if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, command="cjk_new")
    print(json.dumps({"schema": 1, "ok": True, "command": "cjk_new", "data": {}}))
    sys.exit(0)
''',
    }, {"F14"}, set()),

    ("alias_missing_in_help", {
        # F15 负例：脚本只认中文 `--日期`，词表里登记了 `--date` 别名，但帮助没有它
        # ⇒ Agent 看帮助根本不知道 `--date` 能用（等于别名只写在词表里、对使用者不可见）
        "scripts/v2/CLI词表.py": _real_vocab_src(),
        "scripts/v2/alias_gap.py": _ALIAS_GAP,
    }, {"F15"}, set()),

    ("alias_in_help_ok", {
        # F15 正例：argparse 一个参数两个选项名 ⇒ 帮助里出现 `--date` ⇒ 绿
        "scripts/v2/CLI词表.py": _real_vocab_src(),
        "scripts/v2/alias_ok.py": _ALIAS_GAP.replace(
            'ap.add_argument("--日期", dest="date")',
            'ap.add_argument("--日期", "--date", dest="date")').replace(
            "alias_gap", "alias_ok"),
    }, set(), set()),

    ("reg_ok", {
        # F11 正例：注册表与入口**双向**都齐（md 侧与夹具 main.rs 的臂一致）
        "scripts/v2/a.py": _REG_OK_SCRIPT,
        "scripts/v2/b.py": _REG_OK_SCRIPT,
        "scripts/v2/CLI注册表.py": '''# -*- coding: utf-8 -*-
COMMANDS = [
    dict(domain="data", verb="a", kind="py", entry="scripts/v2/a.py", machine=True),
    dict(domain="data", verb="b", kind="py", entry="scripts/v2/b.py", machine=True),
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools"),
]
''',
    }, set(), set()),

    ("reg_missing", {
        # F11 负例①：脚本存在但没登记 ⇒ `adata help` 看不到它
        "scripts/v2/a.py": _REG_OK_SCRIPT,
        "scripts/v2/b.py": _REG_OK_SCRIPT,
        "scripts/v2/CLI注册表.py": '''# -*- coding: utf-8 -*-
COMMANDS = [
    dict(domain="data", verb="a", kind="py", entry="scripts/v2/a.py", machine=True),
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools"),
]
''',
    }, {"F11"}, set()),

    ("reg_ghost", {
        # F11 负例②：登记了不存在的入口（死条目）
        "scripts/v2/a.py": _REG_OK_SCRIPT,
        "scripts/v2/CLI注册表.py": '''# -*- coding: utf-8 -*-
COMMANDS = [
    dict(domain="data", verb="a", kind="py", entry="scripts/v2/a.py", machine=True),
    dict(domain="data", verb="ghost", kind="py", entry="scripts/v2/ghost.py"),
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools"),
]
''',
    }, {"F11"}, set()),

    # ── F20/F21/F22 夹具（2026-11-11，DEF-20261110-11 / -27）─────────────────────
    # 这些都是**动态**用例：能力面口径以 `--help` 文本为准（静态 `declared` 会过抽）。
    ("reg_dry_lie", {
        # F20 负例：注册表 `dry=True`，脚本里根本没有 `--dry-run` ⇒ 谎报能力
        "scripts/v2/a.py": _REG_OK_SCRIPT,
        "scripts/v2/CLI注册表.py": '''# -*- coding: utf-8 -*-
COMMANDS = [
    dict(domain="data", verb="a", kind="py", entry="scripts/v2/a.py", machine=True, dry=True),
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools"),
]
''',
    }, {"F20"}, set()),

    ("reg_dry_unsold", {
        # W14 正例：实测有 `--dry-run`，注册表写 dry=False ⇒ 漏记（不判红，只是清单少算）
        "scripts/v2/a.py": _REG_OK_SCRIPT.replace(
            'ap.add_argument("--json", action="store_true")',
            'ap.add_argument("--json", action="store_true")\n'
            'ap.add_argument("--dry-run", action="store_true")'),
        "scripts/v2/CLI注册表.py": '''# -*- coding: utf-8 -*-
COMMANDS = [
    dict(domain="data", verb="a", kind="py", entry="scripts/v2/a.py", machine=True, dry=False),
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools"),
]
''',
    }, set(), {"W14"}),

    ("reg_mach_lie", {
        # F21 负例：注册表 `machine=True`，脚本没有 `--json` ⇒ 机器接口是空承诺
        "scripts/v2/a.py": '''# -*- coding: utf-8 -*-
"""没有机器接口的脚本。用法：a.py [--dry-run]"""
import argparse
import sys
for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
raise SystemExit(0)
''',
        "scripts/v2/CLI注册表.py": '''# -*- coding: utf-8 -*-
COMMANDS = [
    dict(domain="data", verb="a", kind="py", entry="scripts/v2/a.py", machine=True, dry=True),
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools"),
]
''',
    }, {"F21"}, set()),

    ("cjk_revive", {
        # F22 负例①：退役词条挂在**在役**入口上（"退役旗标复活"）
        "scripts/v2/a.py": _REG_OK_SCRIPT,
        "scripts/v2/CLI词表.py": _VOCAB_STUB.replace(
            "def violations(flags):",
            'LEGACY_CJK = {}\nRETIRED_CJK = {"--增量": "a"}\n\n\n'
            "def owners(names):\n"
            '    return [s.strip() for s in str(names).split("、") if s.strip()]\n\n\n'
            "def violations(flags):"),
        "scripts/v2/CLI注册表.py": '''# -*- coding: utf-8 -*-
COMMANDS = [
    dict(domain="data", verb="a", kind="py", entry="scripts/v2/a.py", machine=True, dry=False),
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools"),
]
''',
    }, {"F22"}, set()),

    ("cjk_zombie", {
        # F22 负例②：入口已退役，词条却还留在 LEGACY_CJK（该搬 RETIRED_CJK 而没搬 ⇒ 退场机制空转）
        "scripts/v2/a.py": _REG_OK_SCRIPT,
        "scripts/v2/CLI词表.py": _VOCAB_STUB.replace(
            "def violations(flags):",
            'LEGACY_CJK = {"--增量": "a"}\nRETIRED_CJK = {}\n\n\n'
            "def owners(names):\n"
            '    return [s.strip() for s in str(names).split("、") if s.strip()]\n\n\n'
            "def violations(flags):"),
        "scripts/v2/CLI注册表.py": '''# -*- coding: utf-8 -*-
COMMANDS = [
    dict(domain="data", verb="a", kind="py", entry="scripts/v2/a.py", machine=True, dry=False,
         retired=True),
    dict(domain="md", verb="build-biz", kind="rust", entry="md_tools"),
]
''',
    }, {"F22"}, set()),

    # ── F16~F19 流路由夹具（2026-10-27，DEF-20261023-05 A/B/C/C'）──────────────
    # 一支"照规范写"的 `日志.py` + 四条负例各改坏一处。
    # 为什么必须**用同名同路径**：`stream_routing_checks` 的探针表指向真实仓里的
    # `scripts/v2/日志.py`，探针目标不存在时按设计跳过 —— 那次自检就是假绿。
    ("route_all_ok", {
        "scripts/v2/日志.py": _LOG_FIX,
    }, set(), set()),

    ("route_help_stderr", {
        # A 的牙齿：根 `--help` 打到 **stderr** ⇒ `日志.py --help > f.txt` 拿到空文件。
        # ⚠️ 这种形态能骗过 F5（F5 的 `empty` 看 out+err 合并）⇒ 只能靠 F16 抓。
        "scripts/v2/日志.py": _LOG_FIX.replace(
            "    if not argv or argv[0] in (\"-h\", \"--help\"):\n        print(_usage())",
            "    if not argv or argv[0] in (\"-h\", \"--help\"):\n"
            "        print(_usage(), file=sys.stderr)"),
    }, {"F16"}, set()),

    ("route_json_noisy", {
        # B 的牙齿：`--json` 时人读视图没静音（打到 stderr）⇒ 合并流后只能取末行解析
        "scripts/v2/日志.py": _LOG_FIX.replace(
            '        if "--json" in rest:\n            print(json.dumps(',
            '        if "--json" in rest:\n            print("人读视图", file=sys.stderr)\n'
            '            print(json.dumps('),
    }, {"F17"}, set()),

    ("route_badargs_rc3", {
        # C 的牙齿：值域错返回 **rc=3**（内部错）而不是 rc=2 bad_args
        "scripts/v2/日志.py": _LOG_FIX.replace(
            'print("bad_args: %s 必须是整数（整数 ≥%d）" % (flag, low), file=sys.stderr)\n'
            "                    return 2",
            'print("error: %s=%s" % (flag, rest[rest.index(flag) + 1]), file=sys.stderr)\n'
            "                    return 3"),
    }, {"F18"}, set()),

    ("route_subhelp_same", {
        # C' 的牙齿：子命令 `--help` 直接复用根帮助 ⇒ 与根 `--help` 逐字节相同
        "scripts/v2/日志.py": _LOG_FIX.replace(
            "        if any(x in (\"-h\", \"--help\") for x in rest):\n            print(_usage(argv[0]))",
            "        if any(x in (\"-h\", \"--help\") for x in rest):\n            print(_usage())"),
    }, {"F19"}, set()),
]



def _verdict_of(root: Path, case_files: dict[str, str], timeout: float) -> tuple[set[str], set[str]]:
    # 每个夹具都补齐一个**自洽**的 md_tools 源码，免得 F8 噪音盖住被测判据
    # （唯一例外：夹具自己提供了 main.rs —— 那正是 F8 的负例）。
    files = dict(case_files)
    files.setdefault("scripts/md_tools/src/main.rs", DEFAULT_MAIN_RS)
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(src.encode("utf-8"))
    # 夹具自带 `scripts/md_tools/fake_bin.py` 时把它当"md_tools 二进制"（F9/F10 的牙齿要靠它）
    fake_bin = root / "scripts" / "md_tools" / "fake_bin.py"
    # 夹具默认**不**要求注册表（只有自带 CLI注册表.py 的用例才判 F11；否则与 F11 无关的用例全红）
    need_reg = (root / "scripts" / "v2" / "CLI注册表.py").is_file()
    j = judge(root=root, jobs=1, timeout=timeout, static_only=False,
              md_src=root / "scripts" / "md_tools" / "src" / "main.rs",
              md_bin=fake_bin if fake_bin.is_file() else root / "no_such_md_tools.exe",
              require_registry=need_reg)
    got_f = {f.split()[0] for f in j["fails"]}
    got_w = {w.split()[0] for w in j["warns"]}
    return got_f, got_w


#: 允许出现的"环境类"告警（与判据口径无关）：F9/F10 跳过（夹具无真二进制）、W3 负载、
#: W5 自动识别纯库、W6/W7 登记过期、W8 调用点形态不可判。
_BENIGN_W = {"F9/F10", "W2", "W3", "W5", "W6", "W7", "W8"}


def self_test(timeout: float = 4.0) -> int:
    """53 例：正例必过 / 负例必红（每条判据都有能变红的样本）。

    其中 1 例是 DEF-20261026-41 的 F12（未登记裸 dict ⇒ FAIL）、1 例是 W12（已登记+活锚 ⇒ WARN），
    另有 4 例锚存活状态直接断言（`_def_state_for` 用临时缺陷单库，**不依赖真实单状态** ——
    否则真单一关单，自检就跟着变红）。
    **4 例是 DEF-20261023-05 的 A/B/C/C'**（F16 帮助走 stdout / F17 `--json` 静音 /
    F18 值域错 rc=2 / F19 子命令 help 作用域），正例 `route_all_ok` 证明这几条探针在本机真能跑绿。
    末尾另有 2 段 `_doc_json_selftest`（2026-11-23 判据假绿）：门禁命令 `--check --check-doc --json`
    必须真跑 doc 比对 —— 删掉 `main()` 里那段修复即变红（文档过期时 rc/`doc_ok` 不对）。
    """
    bad = 0
    n = 0
    global _DEF_LIVE
    _DEF_LIVE = {"DEF-20261026-41"}      # 夹具目录里没有真缺陷单库 ⇒ 注入"活锚"
    # 🔴 2026-10-27（gov-cli）：`bare_json_registered_live` 用例**必须自带登记**，不许读真实
    #    `BARE_JSON_REGISTRY` —— 真实登记会随锚单关单被摘除（实测：DEF-20261026-41 关单后
    #    登记被摘，该用例从 W12 变成 F12 红），于是自检跟着真单状态红绿摆。
    #    这正是 `_DEF_LIVE` 当初修掉的同一种病，只是漏了登记表这一半。
    _reg_saved = dict(BARE_JSON_REGISTRY)
    BARE_JSON_REGISTRY["scripts/v2/落地/实时快照.py"] = {
        "def": "DEF-20261026-41", "why": "自检夹具：假登记，专门验证「已登记+活锚」⇒ W12 通道"}
    try:
        for name, files, want_f, want_w in CASES:
            n += 1
            tmp = Path(tempfile.mkdtemp(prefix=f"cli_check_{name}_"))
            try:
                got_f, got_w = _verdict_of(tmp, files, timeout)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            # **fail 集合必须精确相等**：2026-10-20 对抗审查指出首版用 `want ⊆ got` 是超集判定 ⇒
            # 交叉污染（A 判据的失败被 B 用例吞掉）看不出来，"有牙齿"是假象。
            ok_f = (got_f == want_f)
            unexpected_w = got_w - _BENIGN_W - want_w
            missing_w = want_w - got_w
            ok_w = (not unexpected_w) and (not missing_w)
            status = "PASS" if (ok_f and ok_w) else "FAIL"
            if status == "FAIL":
                bad += 1
            print(f"  {status} {name:<22} fail={sorted(got_f)} warn={sorted(got_w)}"
                  + ("" if status == "PASS" else
                     f"  ← 期望 fail={sorted(want_f)} warn⊇{sorted(want_w)}；"
                     f"多出 {sorted(unexpected_w)} 缺 {sorted(missing_w)}"))
    finally:
        BARE_JSON_REGISTRY.clear()
        BARE_JSON_REGISTRY.update(_reg_saved)
    print(f"CLI体检 self-test：{n - bad}/{n} 例通过" + ("" if bad == 0 else f"（{bad} 例不过）"))
    if bad == 0 and not _anchor_selftest():
        bad += 1
        print("  FAIL anchor_states        ← F12 的锚存活判据（活/已关单/不存在/未绑）有一例不符")
    if bad == 0 and not _doc_json_selftest():
        bad += 1
        print("  FAIL doc_json_gate        ← 门禁命令（--check --check-doc --json）没把 doc 结论带进 JSON/rc")
    return 0 if bad == 0 else 1


def _anchor_selftest() -> bool:
    """F12 锚存活状态的**直接断言**（4 例）：用临时缺陷单库，不碰真库、不依赖真实单状态。"""
    global _DEF_LIVE
    tmp = Path(tempfile.mkdtemp(prefix="cli_check_anchor_"))
    try:
        d = tmp / "工作区" / "缺陷单" / "20261026-88"
        d.mkdir(parents=True, exist_ok=True)
        (d / "缺陷单.md").write_text("---\nid: DEF-20261026-88\nstatus: closed\n---\n", encoding="utf-8")
        d2 = tmp / "工作区" / "缺陷单" / "20261026-89"
        d2.mkdir(parents=True, exist_ok=True)
        (d2 / "缺陷单.md").write_text("---\nid: DEF-20261026-89\nstatus: open\n---\n", encoding="utf-8")
        saved, _DEF_LIVE = _DEF_LIVE, set()        # 关掉注入 ⇒ 走真实"读临时库"路径
        try:
            cases = [
                ("活锚（status=open）⇒ ok", _def_state_for("DEF-20261026-89", tmp) == "ok"),
                ("已关单 ⇒ closed（豁免到期）", _def_state_for("DEF-20261026-88", tmp) == "closed"),
                ("库里没这张单 ⇒ missing", _def_state_for("DEF-20261026-99", tmp) == "missing"),
                ("空锚 ⇒ no_anchor", _def_state_for("", tmp) == "no_anchor"),
            ]
        finally:
            _DEF_LIVE = saved
        for name, ok in cases:
            print(f"  {'PASS' if ok else 'FAIL'} anchor:{name}")
        return all(ok for _n, ok in cases)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _doc_json_selftest() -> bool:
    """doc 假绿回归（2026-11-23）：门禁命令是 `--check --check-doc --json`。

    修前 `main()` 的 `if a.json:` 分支在 doc 比对**之前**早退 ⇒ `--check-doc` 事实上从不执行：
    实测文档缺 1 行时该命令仍 rc=0、JSON 里根本没有 `doc_ok`（门禁「CLI 契约」域因此长期假绿）。

    两段实证（**删掉修复即变红**，用 `reg_ok` 最小夹具 + `--static-only`，只写临时 doc，不碰真仓文档）：
      ① 文档过期 ⇒ rc=1、`ok=false`、`data.doc_ok=false`、`data.doc_path` 指向临时文件；
      ② `--write-doc` 重写后 ⇒ rc=0、`ok=true`、`data.doc_ok=true`。
    """
    tmp = Path(tempfile.mkdtemp(prefix="cli_check_docjson_"))
    docp = tmp / "CLI清单.md"
    try:
        # 复用 `reg_ok` 夹具（a.py/b.py + 最小注册表 ⇒ F11 也过），补 `_APPS=[]` 让 §2b 渲染稳定。
        fx = dict(next(files for name, files, _f, _w in CASES if name == "reg_ok"))
        fx["scripts/v2/CLI注册表.py"] = fx["scripts/v2/CLI注册表.py"] + "_APPS = []\n"
        _verdict_of(tmp, fx, 4.0)                      # 落夹具（其判据结论另有 reg_ok 用例负责）
        docp.write_bytes("# 过期清单（自检夹具）\n".encode("utf-8"))

        def _run_check() -> tuple[int, dict]:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                rc = main(["--check", "--static-only", "--check-doc", "--json",
                           "--root", str(tmp), "--doc", str(docp), "--jobs", "1"])
            line = [x for x in buf.getvalue().splitlines() if x.startswith("{")][-1]
            return rc, json.loads(line)

        rc1, j1 = _run_check()
        d1 = j1.get("data") or {}
        ok1 = (rc1 == 1 and j1.get("ok") is False and d1.get("doc_ok") is False
               and d1.get("doc_path") == str(docp.resolve()))

        with contextlib.redirect_stdout(io.StringIO()):
            rc_w = main(["--write-doc", "--root", str(tmp), "--doc", str(docp)])
        rc2, j2 = _run_check()
        d2 = j2.get("data") or {}
        ok2 = (rc_w == 0 and rc2 == 0 and j2.get("ok") is True and d2.get("doc_ok") is True)

        cases = [
            (f"文档过期 ⇒ rc=1/doc_ok=false（实测 rc={rc1} doc_ok={d1.get('doc_ok')}）", ok1),
            (f"--write-doc 后 ⇒ rc=0/doc_ok=true（实测 rc={rc2} doc_ok={d2.get('doc_ok')}）", ok2),
        ]
        for name, ok in cases:
            print(f"  {'PASS' if ok else 'FAIL'} doc_json:{name}")
        return all(ok for _n, ok in cases)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ────────────────────────────────────────────────────────────── CLI
def main(argv: list[str] | None = None) -> int:
    global HELP_MAX_SECS
    ap = argparse.ArgumentParser(prog="CLI体检", description="CLI 契约判据（门禁「CLI 契约」域）",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="短输出（门禁用）")
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--static-only", action="store_true", help="只静态（不真起子进程）")
    ap.add_argument("--jobs", type=int, default=8, help="动态探测并发数（默认 8）")
    ap.add_argument("--timeout", type=float, default=45.0,
                    help="单次探测超时秒（默认 45；并发探测下重导入脚本会飘，见 W3）")
    ap.add_argument("--help-max-secs", type=float, default=HELP_MAX_SECS, dest="help_max",
                    help=f"--help 耗时告警线（默认 {HELP_MAX_SECS}s）")
    ap.add_argument("--self-test", action="store_true", help="判据自证（53 例）")
    ap.add_argument("--write-doc", action="store_true", help="重写 CLI清单.md")
    ap.add_argument("--check-doc", action="store_true", help="只比对 CLI清单.md 是否最新")
    ap.add_argument("--list", action="store_true", help="打印 CLI 清单正文")
    ap.add_argument("--doc", default=str(ROOT / ".agents" / "docs" / "CLI清单.md"), help="清单路径")
    ap.add_argument("--root", default=str(ROOT), help="扫描根（自证/沙箱用）")
    ap.add_argument("--md-src", default="", help="md_tools main.rs 路径（缺省从 root 推）")
    ap.add_argument("--md-bin", default="", help="md_tools 二进制路径（缺省从 root 推）")
    ap.add_argument("--registry-only", action="store_true", dest="registry_only",
                    help="只判 F11 注册表↔入口双向一致（门禁「CLI 注册表」域；静态、~3s）")
    a = ap.parse_args(argv)

    HELP_MAX_SECS = a.help_max          # 模块级常量，判据处直接读（global 已在函数首行声明）
    if a.self_test:
        return self_test()

    root = Path(a.root)
    if not root.is_dir():
        print(f"bad_args: --root 不是目录 {root}", file=sys.stderr)
        return 2
    if a.registry_only:
        # 只关心 F11（其余判据由「CLI 契约」域负责）。**不走整轮静态分析**：
        # 整轮要扫调用点 + 逐文件 AST（实测 28s，负载下 2min），而 F11 只需要入口清单 + 注册表。
        f11, _info = registry_check(root, Path(a.md_src) if a.md_src else None)
        if a.json:
            print(json.dumps({"schema": SCHEMA, "ok": not f11, "command": "CLI注册表",
                              "data": dict(root=str(root), fails=f11)}, ensure_ascii=False))
            return 0 if not f11 else 1
        if f11:
            for x in f11:
                print(f"  ✗ {x}", file=sys.stderr)
            print(f"FAIL CLI注册表：{len(f11)} 条硬失败（注册表是命令面的唯一真相）")
            return 1
        print(f"PASS CLI注册表：{_info['n_py']} 个 Python 入口 + {_info['n_md']} 个 md_tools 子命令"
              f"与注册表双向一致")
        return 0

    try:
        # 🔴 只有"纯产清单"的两种用法才降级成静态档：`--write-doc`（清单不含动态结果）与
        # **单独** `--check-doc`（只比清单）。**门禁域是 `--check --check-doc`** ——
        # 这里若一并降级，等于门禁永远只跑静态档、动态档事实上从不执行（本仓栽过四次的"判据从不执行"型假绿）。
        _static = a.static_only or a.write_doc or (a.check_doc and not a.check)
        j = judge(root=root, jobs=a.jobs, timeout=a.timeout,
                  static_only=_static,
                  md_src=Path(a.md_src) if a.md_src else None,
                  md_bin=Path(a.md_bin) if a.md_bin else None)
    except Exception as e:                                     # noqa: BLE001 —— 兜底不静默
        if a.json:
            print(json.dumps({"schema": SCHEMA, "ok": False, "command": COMMAND,
                              "error": {"code": "error", "message": f"{type(e).__name__}: {e}"}},
                             ensure_ascii=False))
        else:
            print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        return 3

    ok = j["verdict"] in ("PASS", "WARN")
    doc_path = Path(a.doc)
    doc = render_doc(j)
    cur = doc_path.read_bytes().decode("utf-8", "replace") if doc_path.is_file() else ""
    doc_ok = cur == doc
    if a.write_doc:
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_bytes(doc.encode("utf-8"))
        print(f"写出 {doc_path}（{len(doc.splitlines())} 行）", flush=True)
        return 0 if ok else 1
    if a.check_doc and not a.check:
        # **单独**用 `--check-doc` 才只比清单；`--check --check-doc`（门禁用）必须两者的结论都算 ——
        # 2026-10-20 验收抓到的假绿：此分支原先无条件 `return`，门禁的硬失败被判丢弃，
        # 判读列只剩「PASS CLI清单最新」而 F1~F10 全不看。
        # 2026-11-12（`DEF-20261112-14` P3）：补 `--json` —— 负例要能机读"**读的是哪份**文档"，
        # 否则"rc=1"可能只是主仓文档恰好过期（修前实测就是这样，判别式被污染）。
        if a.json:
            print(json.dumps({"schema": SCHEMA, "ok": doc_ok, "command": COMMAND + " --check-doc",
                              "data": {"doc_path": str(doc_path.resolve()), "doc_ok": doc_ok,
                                       "doc_lines": len(doc.splitlines()),
                                       "cur_lines": len(cur.splitlines()),
                                       "root": j["root"],
                                       # `DEF-20261112-14` ⑤：**同源生成**的判据只能证明
                                       # 「文档 == 当前源码的渲染结果」，不能证明「渲染出来的
                                       # 条目描述与实际 CLI 行为一致」。保留 ⇒ 打标。
                                       "proxy": True,
                                       "proxy_reason": "同源生成：只保证文档==渲染，不保证渲染所述与真实 CLI 行为一致"}},
                             ensure_ascii=False))
            return 0 if doc_ok else 1
        if not doc_ok:
            print(f"FAIL CLI清单过期：{doc_path}（跑 --write-doc 重写）", file=sys.stderr)
            print("（代理判据：同源生成，只保证文档==渲染）", file=sys.stderr)
            return 1
        print(f"PASS CLI清单最新：{doc_path}")
        print("（代理判据：同源生成，只保证文档==渲染，不保证条目描述与实际 CLI 行为一致）")
        return 0
    if a.list:
        print(doc)
        return 0 if ok else 1

    if a.json:
        # 🔴 2026-11-23 判据假绿修复：**先算 doc、再出 JSON**。
        # 修前本分支在 `--check-doc` 比对（is_doc_ok 那段）之前就 `return`，而门禁「CLI 契约」域的命令
        # 恰是 `--check --jobs 8 --check-doc --json`（门禁.py:1000）⇒ `--check-doc` **事实上从不执行**：
        # 实测文档缺 1 行（doc_lines=313 / cur_lines=312）时本命令仍 rc=0、JSON 里也没有 doc 字段。
        # 现在：带 `--check-doc` 时 data 里给全 doc_* 字段，rc = 判据结论 AND 文档新鲜度（任一不过即红）。
        # 回归 = `self_test()` 的 `_doc_json_selftest()`（删掉判据的变异实证见 2026-11-23 验收报告）。
        data = dict(j)
        _all_ok = ok
        if a.check_doc:
            data.update({
                "doc_path": str(doc_path.resolve()),
                "doc_ok": doc_ok,
                "doc_lines": len(doc.splitlines()),
                "cur_lines": len(cur.splitlines()),
                "proxy": True,
                "proxy_reason": "同源生成：只保证文档==渲染，不保证渲染所述与真实 CLI 行为一致",
            })
            _all_ok = ok and doc_ok
        print(json.dumps({"schema": SCHEMA, "ok": _all_ok, "command": COMMAND, "data": data},
                         ensure_ascii=False))
        return 0 if _all_ok else 1

    total, nlib, ncli, nprobe = j["n_entries"], j["n_library"], j["n_cli"], j["n_probed"]
    if a.check:
        print(f"{j['verdict']} {COMMAND}: 入口 {total}（CLI {ncli} / 库 {nlib}）· "
              f"动态探测 {nprobe} · 失败 {len(j['fails'])} · 告警 {len(j['warns'])}")
        for x in j["fails"]:
            print("  ✗ " + x)
        for x in j["warns"]:
            print("  ⚠ " + x)
        if a.check_doc:
            # 清单新鲜度与判据结论**并列输出、合成一个 rc**（任一不过即红）
            print(("PASS" if doc_ok else "FAIL") + f" CLI清单最新：{doc_path}"
                  + "（代理判据：同源生成，只保证文档==渲染）")
        print(f"==> {COMMAND} {j['verdict']}")
        return 0 if (ok and doc_ok) else 1

    print(f"CLI 契约体检（root={j['root']}）")
    print(f"  入口 {total} = CLI {ncli} + 库 {nlib}；动态探测 {nprobe} 个"
          f"（{'静态档：未探测' if j['static_only'] else '真起进程'}）")
    types: dict[str, int] = {}
    for e in j["inventory"]:
        types[e["kind"]] = types.get(e["kind"], 0) + 1
    print("  类型：" + " · ".join(f"{k} {v}" for k, v in sorted(types.items())))
    print(f"  md_tools：分派臂 {len(j['md_tools']['arms'])} 个 · usage 首行："
          f"{j['md_tools']['usage_first'][:80]}")
    if j["fails"]:
        print(f"\n✗ 硬失败 {len(j['fails'])} 条")
        for x in j["fails"]:
            print("  - " + x)
    if j["warns"]:
        print(f"\n⚠ 告警 {len(j['warns'])} 条")
        for x in j["warns"]:
            print("  - " + x)
    print(f"\n==> {j['verdict']}：CLI {ncli} 个入口 · 失败 {len(j['fails'])} · 告警 {len(j['warns'])}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
