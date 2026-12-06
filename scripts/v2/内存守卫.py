#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""内存守卫 —— 全系统顶层约束：**任何操作不得让系统内存占用超过 85%**（老板 2026-10-14 定）。

为什么有这条（事故背景）：
  2026-10-14 深度审查期间，一个审查代理起了**无界的递归全树扫描**（`Get-ChildItem -Recurse` +
  逐文件 `Get-Content -Raw` + 正则），作为后台作业跑了 40 分钟才被它自己 kill；
  同时段还有 2~3 个同类后台作业在跑 ⇒ 系统内存被撑爆。
  ⚠️ 关键教训：**PowerShell 的 `Get-ChildItem | Where-Object { Get-Content -Raw ... }` 是"把每个文件
  读成字符串再逐个正则"的写法，内存与文件总量成正比**；而它**看起来只是"查一下"**，不像重活。

用法（三处入口，都用同一个判据）：
  %PY% scripts\v2\内存守卫.py --check            # 人读；超限 rc=1
  %PY% scripts\v2\内存守卫.py --check --json     # envelope schema=1（给编排器/门禁调用）
  %PY% scripts\v2\内存守卫.py --require 10       # 额外要求"至少还能腾出 10 GB"，不够即 rc=1
  %PY% scripts\v2\内存守卫.py --wait 300         # 最多等 300 秒，等内存降回阈值内（给长任务用）
  %PY% scripts\v2\内存守卫.py --static           # **静态体检**（不看当前占用，只看代码写法）
  %PY% scripts\v2\内存守卫.py --status [--json]  # 重活令牌：谁在跑（只读）
  %PY% scripts\v2\内存守卫.py --run --name X -- <命令...>
                                                 # 重活：先拿全局令牌；运行期越线 / 日更链启动即自停
  %PY% scripts\v2\内存守卫.py --token-self-test  # 令牌与运行期自停的负例自检
退出码：0 在阈值内 / 1 超限或余量不足 / 2 bad_args；`--run` 另用 75 = 自停（EX_TEMPFAIL）。

### 重活令牌（2026-12-06，老板「电脑内存直接爆了」事故后新增）

2026-12-05 22:34/22:40 两次虚拟内存耗尽：一个 python 进程涨到 **76 GB**，dwm 连崩两次。
根因不是单个脚本，而是**两条重活各自只做「启动前查一次」**，没有任何跨会话互斥。
本模块因此加三件东西（判据都写在 `--token-self-test` 里，能变红）：

1. **全局令牌**：声明 `--min-gb >= 2` 的批处理先拿 `_state\重活令牌\token.json`
   （`O_CREAT|O_EXCL` 原子创建）。**第二个直接拒绝、不排队**，并打印持有者 pid/argv/已跑时长。
2. **运行期越线自停**：拿到令牌后每 `--mem-interval` 秒复查一次（不是只查启动），
   占用 **≥85%** 或提交内存越线 ⇒ 打印读数、写 `history.jsonl`、释放令牌、`os._exit(75)`。
3. **日更链优先**：`日更机械.py --phase ...` 与 `md_tools backup auto|snapshot` **不参与令牌**
   （它们必须永不停摆）；反过来，重活启动时若检测到日更链在跑就拒绝，运行中检测到日更链启动就
   **自停让路**。这是有意的不对称：宁可少跑一个研究批处理，也不让日更链等锁。

⚠️ 这是**协作式**闸门：不修改 `日更机械.py`，也不强制所有脚本自动接入。新重活请用
`--run` 包装，或在 Python 里 `acquire_token()` + `watch_memory()`；既有脚本不接入时，
本模块仍只是启动前自查（原行为不变）。

### `--static`（2026-11-11 新增 · DEF-20261110-69 / DEF-20261111-01）

运行期守门管不了"脚本自己把 `memory_limit` 写到 20GB"这种**写法**问题（本机 31.4GB，
红线 85% ⇒ 一个 20GB 的连接配 1 个 10GB 的连接就已经越线）。静态体检扫 `scripts/` + `apps/`
的 `.py`，判三条：

| 编号 | 判据 | 缺省严重度 |
|:--|:--|:--|
| **H12** | `memory_limit` 字面量 > `--max-gb`（缺省 4.0）且未登记理由 | **FAIL**（rc=1） |
| **H13** | `read_parquet(...)` 附近没有任何 `WHERE`（无界读） | WARN（`--strict-reads` ⇒ FAIL） |
| **H79** | 文件用了 `memory_limit` 却没有 `temp_directory`（不溢写 ⇒ 顶到上限就 OOM） | WARN（只报） |

* **登记机制不是放宽判据**：>`--max-gb` 的站点必须能说出"为什么必须这么大"，写进
  `OVERSIZE_REGISTRY`（文件 + 字面量 → 理由）；登记项仍会**逐条打印**，且在 `--json` 里单列
  `oversize_registered`，不会消失。登记之外的任何一处 >4GB 都直接 rc=1。
* **H13 为什么缺省只报**：全仓 `SELECT COUNT(*) FROM read_parquet(...)` 这种"读全表只取一行"
  是**合法**写法（DuckDB 只扫 zonemap/元数据，不落内存），把它判红会让判据永远红 ⇒ 要么被无视、
  要么被加白名单绕过。所以缺省只统计，`--strict-reads` 时才当硬判据（夹具/新代码评审用）。
  反面：真正危险的是「无谓词 + 全列 + 再做 CAST/窗口」，这在 H12/H79 侧拦（内存上限+溢写）。


⚠️ 边界：这是**事前守门**，不是内核级限制 —— 它拦不住"已经开跑的进程突然暴涨"。
   真正的兜底是"事前用守卫 + 不写无界扫描 + 长任务盯内存"三条一起（见 AGENTS.md 硬约束 9）。
"""
from __future__ import annotations

import argparse
import ast
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

def _emit(command: str, ok: bool, extra: "dict | None" = None) -> None:
    r"""本模块的 JSON envelope 输出（**只此一份**，供 3 个报告函数共用）。

    为什么不 import `_cli.emit_envelope`（2026-11-13，REQ-20261113-10）：
    门禁「共享层边界」把 `内存守卫` 的允许依赖集定为 `[]`（它是别人的共享底座，
    `_cli`/`_common` 都可能反过来用它）⇒ `内存守卫 → _cli` 会被判「共享层越界」。
    而门禁「跨域写登记」D3（私有副本棘轮）对本文件的基线就是 **1 份** ⇒
    正解 = 把原先散在 3 处的 envelope 字面量**合并成这一个辅助**（份数 3→1、不增边）。
    格式与 `_cli.emit_envelope` 冻结形态一致（`schema/ok/command` + `extra` 原样并入）。
    """
    doc = {"schema": 1, "ok": bool(ok), "command": command}
    if extra:
        doc.update(extra)
    print(json.dumps(doc, ensure_ascii=False))


def _repo_root() -> Path:
    """仓根：`ADATA_ROOT` 优先（与 `路径.py` 同变量），否则本文件上两级（= 仓根）。

    🔴 不许写死 `E:\\A-data`：worktree（`.agents\\worktrees\\<名>\\`）与容器（`/opt/adata`）
    下都会扫错树 —— 静态体检扫错树等于没扫。
    """
    env = os.environ.get("ADATA_ROOT", "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


ROOT = _repo_root()
LIMIT_PCT = 85.0          # 老板 2026-10-14 定的红线
# ── 提交内存（commit）红线（2026-11-24 整机崩溃事故后新增；判据变严，不放宽任何旧阈值）──
# 为什么必须单独一条：那次崩溃时**物理才 69~78%**，85% 红线照常放行，真正被打满的是
# commit（99.9% / 87.87 GiB）⇒ dwm 0xc000012d、sshd error:1455，SSH 连得上起不了 shell。
# 阈值取 95%（比物理 85% 宽）的理由：commit 天然包含页文件、正常重活会短时冲高，
# 而事故形态是「打到 99.9% 且无法回收」；95% 已在崩溃边缘，拦它有价值、又不会天天误红。
COMMIT_LIMIT_PCT = 95.0   # commit 使用率红线
COMMIT_MIN_GB = 4.0       # 剩余可提交下限（GB）

# ── 重活令牌（2026-12-06，老板「内存直接爆了」事故后新增）────────────────────
# 门槛取老板提议的 2 GB：声明内存需求 >= 这个值的批处理才需要令牌；更小的活
# 继续只用 `--check`，避免把日常小脚本也卡成串行。
HEAVY_MIN_GB = 2.0
#: 运行期越线自停的退出码（EX_TEMPFAIL，与 `日更机械.memory_gate` 的 rc=75 同族）。
SELF_STOP_RC = 75
#: 运行期复查周期（秒）。重活通常分钟级，5 秒足够在越线后立刻停手。
WATCH_INTERVAL_SEC = 5.0
#: 令牌目录环境变量（测试/沙箱用；生产缺省 = `ADATA_ROOT\_state\重活令牌`）。
TOKEN_DIR_ENV = "ADATA_HEAVY_TOKEN_DIR"
TOKEN_SCHEMA = 1

# ── 静态体检（2026-11-11 · DEF-20261110-69 / DEF-20261111-01）──────────────────
MAX_GB_DEFAULT = 4.0      # 新脚本一律 4GB 级起步（AGENTS.md 硬约束 8）
# 登记在案的「必须 >4GB」站点：`(仓内相对路径, 字面量)` → 理由。
# 🔴 **这不是判据豁免**：登记项照样逐条打印、单列 `oversize_registered`；
#    没登记的任何一处 >4GB 都判红。摘除条目请连带把脚本降回 4GB 并跑通。
# ⚠️ 键里的字面量要**拆成两段拼**（如 `"memory_limit=" + "10GB"`）：本文件自己的源码就在
#    扫描范围内，写成一整串会让判据扫到自己、自红一次（2026-11-11 实测：5 处里 2 处是它自己）。
# 📌 现为空：原本两条登记（`质检/性能验收.py` 10GB、`落地/派生频率落地.py` 10GB）在
#    2026-11-11 全部**实测后降回 4GB**（性能验收全流程峰值 2.647GB；派生频率落地写路径
#    3 月窗口峰值 1.299GB、10GB 档同为 1.300GB），理由不成立 ⇒ 条目摘除，判据口径不变。
OVERSIZE_REGISTRY: dict[tuple[str, str], str] = {
    # 2026-11-12（门禁 [2] 数据层质检 T1~T10 稳定红）：T6 指标库是全量扫描档，
    # `_common.duck()` 默认 4GB ⇒ `OutOfMemoryException`（两次复跑同报）；实测 6GB ⇒
    # PASS 32.9s、峰值 WorkingSet **4,535MB**（探针 `_probe_t6_6gb.py`）⇒ 4GB 档确实不够。
    # 只给这一个站点 6GB，不把公共连接工厂整体调回 6GB。
    ("scripts/v2/质检/t6_指标库.py", "memory_limit=" + "6GB"):
        "全量扫描档（各频率存在性/记账对账/滞后 + day_adj 全表窗口）：4GB OOM，实测 6GB 峰值 4,535MB",
}
SKIP_DIRS = {"__pycache__", ".git", "target", "node_modules", "fixtures", ".venv", ".mypy_cache"}
#: H13 棘轮基线（旁置 JSON，**逐文件计数**）：存量豁免、新增即红、只许减。
#: 2026-11-18（DEF-20261110-70）：原口径是「--strict-reads 才判红、否则只报」⇒ 262 处存量
#: 永远不会变绿也永远不会变红（"只报"= 没有牙齿）。现改为**棘轮**：
#:   · 某文件的 H13 计数 **> 基线** ⇒ 判红（新增/扩张的无界读）
#:   · 计数 **< 基线** ⇒ 只 WARN「可收紧」，提示 `--dump-h13-baseline` 重铸（只许减）
#:   · 基线文件缺失/坏 JSON ⇒ 判红（fail-closed：没有基线就无从判"新增"）
#:   · `--strict-reads` 语义不变（任何一处都红），供"清零冲刺"用
#: 判据口径本身（`read_parquet(` 后 8 行内无 `WHERE`）**没动**，只把结论从"只报"升级成"棘轮判红"。
H13_BASELINE_FILE = Path(__file__).with_name("内存守卫基线.json")
# H79 的**跨文件**补充信息（不改判据口径，只把"事实"标出来）：这些文件自己没写 temp_directory，
# 但连的是**公共连接工厂**（temp 由被调方设置）⇒ 静态看同文件必然看不见。
# 判据照旧按「同文件字面量」数（不缩窄、不加豁免），只在读数里区分两类。
FACTORY_HINTS = ("from _common import duck", "from _common import duck,", "_common.duck(",
                 "lake_ro_open(", "duck_rw(", "lakedb_open(")
#: H79「短查询无需溢写」登记（DEF-20261110-79）：文件 → 理由。
#: 只许登记**确实短**的查询（单日 / 单标的 / 小表 / 应用查询 / 测试）；落地与质检的重活必须配
#: `temp_directory`。🔴 这不是放宽：H79 从「只报」升级为「**未登记即判红**」（变严），
#: 登记项逐条打印在 `tempdir_registered` 里，摘除登记请连带把脚本补上溢写目录。
TEMP_DIR_REGISTRY: dict[str, str] = {
    # —— 应用层（每轮小窗口查询，不是长窗口排序）——
    "apps/live/store.py": "实盘台账读写（小表、单日）",
    "apps/live/realtime.py": "实盘实时行情查询（单日/小窗口）",
    "apps/live/news.py": "新闻查询（按日取数）",
    "apps/live/market.py": "行情查询（单日/小窗口）",
    "apps/live/feeds.py": "取数入口（小批）",
    "apps/live/tests/run_all.py": "测试跑批（逐用例短查询）",
    "apps/live_crypto/magic.py": "实盘信号装配（按轮小窗口查询）",
    "apps/strategy/returns_oracle.py": "报告层（读单次回测产物）",
    "apps/strategy/tests/test_etf_factor_parity.py": "测试夹具（短查询）",
    "apps/strategy/tests/test_universe_crypto_symbols.py": "测试夹具（短查询）",
    # —— v2 小表/按日落地（无长窗口排序）——
    "scripts/v2/策略契约/决策转订单.py": "决策→订单小表转换",
    "scripts/v2/落地/东财落地.py": "单日/单表落盘（查询带日期谓词）",
    "scripts/v2/落地/分钟单位修正_688.py": "单标的分钟修正（按日窗口）",
    "scripts/v2/落地/加密维持保证金档位.py": "档位表小表",
    "scripts/v2/落地/研报汇总.py": "按日聚合（窗口 ≤1 天）",
    "scripts/v2/落地/财务视图重铸.py": "视图重铸（DDL，不排序大窗）",
    "scripts/v2/落地/财务时点事件落地.py": "按事件日落小表",
    "scripts/v2/落地/行业分类.py": "行业分类小表",
    "scripts/v2/落地/筹码分布.py": "单标的逐日递推（内存 O(1)）",
    "scripts/v2/落地/财务免费源日更.py": "按日拉取 + 小批 upsert（无长窗口排序）",
    "scripts/v2/落地/财务公告流.py": "公告流分页小批写入",
}
_SIZE_RE = re.compile(
    r"memory_limit\s*[=:]\s*['\"]?\s*([0-9]+(?:\.[0-9]+)?)\s*(TB|GB|MB|KB|T|G|M|K)?",
    re.I,
)


def _to_gb(num: float, unit: str | None) -> float:
    u = (unit or "GB").upper()
    if u in ("TB", "T"):
        return num * 1024.0
    if u in ("GB", "G"):
        return num
    if u in ("MB", "M"):
        return num / 1024.0
    return num / 1024.0 / 1024.0


def _iter_py(root: Path):
    for d in ("scripts", "apps"):
        base = root / d
        if not base.is_dir():
            continue
        for p in base.rglob("*.py"):
            if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
                continue
            yield p


def _docstring_lines(text: str) -> set[int]:
    """模块/类/函数 docstring 占用的行号（1-based）。

    2026-11-11 实测的必要性：不排除时**判据会扫到自己的说明文字** —— `内存守卫.py` 的模块
    docstring 里写着 `SELECT COUNT(*) FROM read_parquet(...)` 被 H13 记成"无界读"，
    `路径.py` 的 docstring 里也有一行示例 ⇒ 自指误报，读数不可信。
    ⚠️ **只跳 docstring**，普通字符串照旧扫（`SET memory_limit='4GB'` 正是要抓的站点）。
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    out: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None) or []
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            out.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    return out


def _h13_counts(rows: list[dict]) -> dict[str, int]:
    """把 H13 命中行按文件聚成 `{仓内相对路径: 处数}`（棘轮比较的单位）。"""
    out: dict[str, int] = {}
    for x in rows:
        out[x["file"]] = out.get(x["file"], 0) + 1
    return out


def load_h13_baseline(p: "Path | None" = None) -> "dict[str, int] | None":
    """读 H13 棘轮基线；文件缺失/坏 JSON/结构不对 ⇒ `None`（调用方按 fail-closed 判红）。"""
    path = Path(p) if p else H13_BASELINE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    got = data.get("h13_unbounded_reads") if isinstance(data, dict) else None
    if not isinstance(got, dict):
        return None
    out: dict[str, int] = {}
    for k, v in got.items():
        if isinstance(v, int) and v > 0:
            out[str(k)] = int(v)
    return out


def judge_h13(rows: list[dict], baseline: "dict[str, int] | None") -> dict:
    """H13 棘轮判定（只算，不打印）。

    返回：`n_now` / `n_base` / `counts` / `new_files`（基线里没有的文件）/
    `excess`（计数超基线）/ `fixed`（计数低于基线或已归零 = 可收紧）/
    `baseline_missing` / `bad`（新增或基线缺失 ⇒ True）。
    """
    counts = _h13_counts(rows)
    if baseline is None:
        return {"n_now": len(rows), "n_base": 0, "counts": counts,
                "new_files": [], "excess": [], "fixed": [], "baseline_missing": True,
                "bad": True}
    new_files = [(k, v) for k, v in sorted(counts.items()) if k not in baseline]
    excess = [(k, v, baseline[k]) for k, v in sorted(counts.items())
              if k in baseline and v > baseline[k]]
    fixed = [(k, baseline[k], counts.get(k, 0)) for k in sorted(baseline)
             if counts.get(k, 0) < baseline[k]]
    return {"n_now": len(rows), "n_base": sum(baseline.values()), "counts": counts,
            "new_files": new_files, "excess": excess, "fixed": fixed,
            "baseline_missing": False, "bad": bool(new_files or excess)}


def dump_h13_baseline(rows: list[dict], p: "Path | None" = None) -> "Path":
    """重铸 H13 棘轮基线（`{仓内相对路径: 处数}`，只写能扫到的键）。

    ⚠️ 重铸 ≠ 批准：打印到 stderr 提示"请在 JSON 的 `_comment` 里补理由/责任人"，
    并把与旧基线的差值一并打出来，避免"一跑就绿"的静默收敛。
    """
    path = Path(p) if p else H13_BASELINE_FILE
    old = load_h13_baseline(path) or {}
    counts = _h13_counts(rows)
    doc = {
        "_comment": ("H13 棘轮基线（DEF-20261110-70）：逐文件计数；> 基线判红，< 基线只 WARN。"
                     "重铸命令 `内存守卫.py --dump-h13-baseline`；重铸前请先确认每一处新增都有理由。"),
        "_generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "h13_unbounded_reads": dict(sorted(counts.items())),
    }
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    grew = [(k, counts[k], old.get(k, 0)) for k in sorted(counts) if counts[k] > old.get(k, 0)]
    for k, now, was in grew:
        print(f"  [重铸] {k}: {was} → {now}（登记前请确认是存量还是新增）", file=sys.stderr)
    print(f"  [重铸] 写入 {path}：{len(counts)} 个文件 / {sum(counts.values())} 处",
          file=sys.stderr)
    return path


def static_scan(root: Path, max_gb: float = MAX_GB_DEFAULT,
                baseline: "dict[str, int] | None" = None) -> dict:
    """扫 `scripts/` + `apps/` 的 `.py`：H12 超限档 / H13 无界读 / H79 缺溢写目录。

    纯静态、不连库、不读事实层（毫秒级；可在门禁里跑）。
    """
    oversize: list[dict] = []
    registered: list[dict] = []
    unbounded: list[dict] = []
    no_tempdir: list[dict] = []
    tempdir_registered: list[dict] = []
    n_files = 0
    for p in _iter_py(root):
        n_files += 1
        rel = p.relative_to(root).as_posix()
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        low = text.lower()
        has_tempdir = "temp_directory" in low
        has_limit = "memory_limit" in low
        if has_limit and not has_tempdir:
            via = any(h in text for h in FACTORY_HINTS)
            why = TEMP_DIR_REGISTRY.get(rel)
            row = {"file": rel, "via_factory": via}
            if why:
                tempdir_registered.append({**row, "why": why})
            elif via:
                tempdir_registered.append({**row, "why": "公共连接工厂（temp 由被调方设置）"})
            else:
                no_tempdir.append(row)
        lines = text.splitlines()
        doc = _docstring_lines(text)
        for i, line in enumerate(lines):
            if (i + 1) in doc:
                continue  # docstring 里的说明/示例不算站点（见 _docstring_lines）
            s = line.strip()
            if s.startswith("#"):
                continue  # 注释里的示例不算
            for m in _SIZE_RE.finditer(line):
                gb = _to_gb(float(m.group(1)), m.group(2))
                if gb <= max_gb:
                    continue
                lit = f"memory_limit={m.group(1)}{m.group(2) or 'GB'}"
                row = {"file": rel, "line": i + 1, "literal": lit,
                       "gb": round(gb, 2), "text": s[:120]}
                key = (rel, lit)
                if key in OVERSIZE_REGISTRY:
                    row["why"] = OVERSIZE_REGISTRY[key]
                    registered.append(row)
                else:
                    oversize.append(row)
            if "read_parquet(" in line:
                window = " ".join(lines[i:i + 8]).lower()
                if "where" not in window:
                    unbounded.append({"file": rel, "line": i + 1, "text": s[:120]})
    return {"root": str(root), "n_files": n_files, "max_gb": max_gb,
            "oversize": oversize, "oversize_registered": registered,
            "unbounded_reads": unbounded, "no_tempdir": no_tempdir,
            "tempdir_registered": tempdir_registered,
            "h13_ratchet": judge_h13(unbounded, baseline)}


def static_verdict(r: dict, strict_reads: bool) -> tuple[bool, bool, bool]:
    """静态结论三件套 `(ok, h12_bad, h13_bad)`（判定正本；`static_report` 与组合模式共用）。

    H13 判红的两条路：① `--strict-reads` 且有任何一处（清零冲刺用）；
    ② **棘轮**：某文件计数超基线 / 基线缺失（2026-11-18 起，DEF-20261110-70）。
    H79（2026-11-30，DEF-20261110-79）**并入 `ok`**：`memory_limit` 无 `temp_directory`
    且未登记「短查询无需溢写」⇒ 判红（原口径"只报"= 没有牙齿）。
    """
    h12_bad = bool(r["oversize"])
    rat = r.get("h13_ratchet") or {"bad": True}
    h13_bad = (strict_reads and bool(r["unbounded_reads"])) or bool(rat.get("bad"))
    h79_bad = bool(r.get("no_tempdir"))
    return (not h12_bad and not h13_bad and not h79_bad), h12_bad, h13_bad


def print_static(r: dict, strict_reads: bool) -> None:
    """静态体检的人读视图（只打印，不判定）。"""
    ok, h12_bad, _ = static_verdict(r, strict_reads)
    print(f"— 静态体检（memory_limit / 溢写 / 无界读）—  扫描 {r['n_files']} 个 .py"
          f"（{r['root']}），H12 上限 {r['max_gb']:.1f} GB")
    print(f"  H12 超限档：{len(r['oversize'])} 处未登记 / {len(r['oversize_registered'])} 处已登记")
    for x in r["oversize"]:
        print(f"    ✗ {x['file']}:{x['line']}  {x['literal']}（{x['gb']:.1f} GB > {r['max_gb']:.1f}）")
    for x in r["oversize_registered"]:
        print(f"    ○ {x['file']}:{x['line']}  {x['literal']}（{x['gb']:.1f} GB）"
              f" 登记理由：{x['why']}")
    print(f"  H79 用 limit 却没 temp_directory：未登记 {len(r['no_tempdir'])} 个 / "
          f"已登记 {len(r.get('tempdir_registered') or [])} 个"
          f"{'（未登记 ⇒ 判红）' if r['no_tempdir'] else ''}")
    for x in r["no_tempdir"][:8]:
        print(f"    ✗ {x['file']}" + ("  [工厂]" if x["via_factory"] else ""))
    if len(r["no_tempdir"]) > 8:
        print(f"    … 其余 {len(r['no_tempdir']) - 8} 个见 --json")
    for x in (r.get("tempdir_registered") or [])[:5]:
        print(f"    ○ {x['file']}  登记理由：{x.get('why')}")
    rat = r.get("h13_ratchet") or {}
    if strict_reads:
        print(f"  H13 read_parquet 附近无 WHERE：{len(r['unbounded_reads'])} 处"
              "（判红（--strict-reads））")
    elif rat.get("baseline_missing"):
        print(f"  H13 read_parquet 附近无 WHERE：{len(r['unbounded_reads'])} 处"
              f"，但**棘轮基线读不到**（{H13_BASELINE_FILE.name} 缺失/坏 JSON）⇒ 判红（fail-closed）")
        print("      处置：`内存守卫.py --dump-h13-baseline` 重铸基线（重铸前先确认没有新增）")
    else:
        print(f"  H13 read_parquet 附近无 WHERE：{rat.get('n_now', len(r['unbounded_reads']))} 处"
              f" / 棘轮基线 {rat.get('n_base', 0)} 处（存量豁免、新增即红）")
        for k, v in (rat.get("new_files") or [])[:8]:
            print(f"      ✗ 新增文件 {k}：{v} 处（基线里没有这个文件）")
        if len(rat.get("new_files") or []) > 8:
            print(f"      … 其余 {len(rat['new_files']) - 8} 个见 --json")
        for k, v, b in (rat.get("excess") or [])[:8]:
            print(f"      ✗ 超基线 {k}：{v} 处 > 基线 {b} 处")
        if len(rat.get("excess") or []) > 8:
            print(f"      … 其余 {len(rat['excess']) - 8} 个见 --json")
        if rat.get("fixed"):
            fx = rat["fixed"]
            print(f"      ○ 可收紧 {len(fx)} 个文件已低于基线（只 WARN）："
                  + "、".join(f"{k}({now}<{was})" for k, was, now in fx[:4])
                  + ("…" if len(fx) > 4 else "")
                  + " ⇒ 修完跑 `--dump-h13-baseline` 重铸")
    if not ok:
        if h12_bad:
            print("  判定：✗ H12 有未登记的超限档位")
        elif r.get("no_tempdir"):
            print("  判定：✗ H79 有 `memory_limit` 却没 `temp_directory` 且未登记"
                  "（短查询请登记 `TEMP_DIR_REGISTRY`；落地/质检重活必须配溢写目录）")
        elif strict_reads:
            print("  判定：✗ H13 无界读（strict）")
        else:
            print("  判定：✗ H13 无界读超出棘轮基线（新增/扩张）")
        print("  处置：① 降到 4GB 级（`SET memory_limit='4GB'`）② 同时配 `temp_directory` 溢写"
              "③ 确需 >4GB 的写进 `OVERSIZE_REGISTRY` 并注明实测依据"
              "④ 无界读加日期/键谓词（走 zonemap）或换成有界聚合")
    else:
        tail = "／H13 全绿" if strict_reads else "／H13 棘轮内（只许减）"
        print("  判定：✓ H12 全绿" + tail + "／H79 未登记 0")


def static_report(r: dict, as_json: bool, strict_reads: bool) -> int:
    ok, h12_bad, h13_bad = static_verdict(r, strict_reads)
    if as_json:
        _emit("内存守卫.static", ok, {
            "root": r["root"], "n_files": r["n_files"], "max_gb": r["max_gb"],
            "h12_oversize": r["oversize"],
            "h12_registered": r["oversize_registered"],
            "h13_unbounded_reads": r["unbounded_reads"],
            "h13_ratchet": r.get("h13_ratchet") or {},
            "h79_no_tempdir": r["no_tempdir"],
            "h79_registered": r.get("tempdir_registered") or [],
            "strict_reads": strict_reads})
        return 0 if ok else 1
    print_static(r, strict_reads)
    return 0 if ok else 1


def combined_report(m: dict, run_ok: bool, why: list[str], r: dict, as_json: bool,
                    limit: float, strict_reads: bool) -> int:
    """门禁「内存红线」域的**一次调用两条结论**：运行期占用（--check）+ 写法静态（--static）。

    同一个域、同一条命令 ⇒ 门禁域数不变、`--only 内存红线` 一次跑两条。
    rc = 两者较差（占用超线 或 H12 未登记 任一红即 rc=1）。
    """
    s_ok, h12_bad, h13_bad = static_verdict(r, strict_reads)
    ok = run_ok and s_ok
    if as_json:
        _emit("内存守卫.check+static", ok, {
            "limit_pct": limit,
            "check": {"ok": run_ok, "used_pct": round(m["used_pct"], 2),
                      "avail_gb": round(m["avail_gb"], 2),
                      "total_gb": round(m["total_gb"], 2), "why": why},
            "static": {"ok": s_ok, "root": r["root"], "n_files": r["n_files"],
                       "max_gb": r["max_gb"],
                       "h12_oversize": r["oversize"],
                       "h12_registered": r["oversize_registered"],
                       "h13_unbounded_reads": r["unbounded_reads"],
                       "h13_ratchet": r.get("h13_ratchet") or {},
                       "h79_no_tempdir": r["no_tempdir"],
                       "h79_registered": r.get("tempdir_registered") or [],
                       "strict_reads": strict_reads}})
        return 0 if ok else 1
    report_head(m, run_ok, why, limit)
    print()
    print_static(r, strict_reads)
    return 0 if ok else 1


# stdout/stderr 强制 UTF-8（全仓质检脚本同款；Windows 管道下默认 cp936 会崩在 ✓/✗）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def mem() -> dict:
    """内存快照（物理 + **提交内存 commit**）。用 Win32 GlobalMemoryStatusEx（不起子进程）。

    🔴 2026-11-24 整机崩溃事故后补 `commit_*` 四字段：那次把系统打死的**不是物理内存**
    （崩溃前物理才 69~78%），而是**提交内存打满 99.9%**（上限 87.87 GiB / 已提交 94,226,112,512 B）
    ⇒ dwm `0xc000012d`(STATUS_COMMITMENT_LIMIT)、sshd `CreateProcessW failed error:1455`
    (ERROR_COMMITMENT_LIMIT) ⇒ SSH 连得上起不了 shell、只能按电源键。
    `ullTotalPageFile` = 当前 commit 上限（物理+页文件），`ullAvailPageFile` = 还能提交多少。
    """
    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        raise OSError("GlobalMemoryStatusEx 调用失败")
    total = st.ullTotalPhys
    avail = st.ullAvailPhys
    used = total - avail
    c_total = st.ullTotalPageFile or 1          # 0 理论上不会出现，防 ZeroDivisionError
    c_avail = st.ullAvailPageFile
    c_used = max(0, c_total - c_avail)
    return {"total_gb": total / 2**30, "avail_gb": avail / 2**30, "used_gb": used / 2**30,
            "used_pct": 100.0 * used / total, "load_pct": float(st.dwMemoryLoad),
            "commit_total_gb": c_total / 2**30, "commit_avail_gb": c_avail / 2**30,
            "commit_used_gb": c_used / 2**30, "commit_used_pct": 100.0 * c_used / c_total}


def judge(m: dict, limit: float, require_gb: float,
          commit_limit: float | None = None,
          commit_min_gb: float | None = None) -> tuple[bool, list[str]]:
    """判红线：物理（原有）+ **提交内存**（2026-11-24 新增，判据变严）。

    `commit_limit` / `commit_min_gb` 传 `None` ⇒ 取模块常量（`COMMIT_LIMIT_PCT` / `COMMIT_MIN_GB`）；
    传 `0` 或负数 ⇒ **关闭该条**（调用方明确要跑一个已知吃 commit 的活时用，须留痕）。
    `ADATA_COMMIT_GUARD=0` 环境钩子可整体关闭 commit 判据（留痕用途，例如门禁 12 域并发时）。
    """
    why = []
    if m["used_pct"] > limit:
        why.append(f"内存占用 {m['used_pct']:.1f}% > 红线 {limit:.0f}%（可用仅 {m['avail_gb']:.1f} GB）")
    if require_gb and m["avail_gb"] < require_gb:
        why.append(f"可用 {m['avail_gb']:.1f} GB < 本次要求 {require_gb:.1f} GB")
    if os.environ.get("ADATA_COMMIT_GUARD", "1").strip() != "0":
        c_lim = COMMIT_LIMIT_PCT if commit_limit is None else commit_limit
        c_min = COMMIT_MIN_GB if commit_min_gb is None else commit_min_gb
        c_used_pct = m.get("commit_used_pct")
        c_avail = m.get("commit_avail_gb")
        if c_lim and c_used_pct is not None and c_used_pct > c_lim:
            why.append(f"提交内存 {c_used_pct:.1f}% > 红线 {c_lim:.0f}%"
                       f"（剩余可提交仅 {c_avail:.1f} GB / 上限 {m.get('commit_total_gb', 0):.1f} GB）"
                       f" ⇒ 继续会重演 2026-11-24 整机饿死（dwm/sshd 被杀）")
        if c_min and c_avail is not None and c_avail < c_min:
            why.append(f"剩余可提交 {c_avail:.1f} GB < 本次要求 {c_min:.1f} GB")
    return (not why), why


def check_or_die(limit: float = LIMIT_PCT, require_gb: float = 0.0, quiet: bool = False,
                 stats: dict | None = None) -> tuple[bool, str]:
    """给**编排器/长任务**用的一行式前置自检（单一正本：红线只在本文件定义一次）。

    返回 `(ok, 一行摘要)`。调用方决定"超限了要不要中止"（编排器中止并 rc=1；只读动作可只告警）。
    2026-10-14：`日更机械.py` 与 `门禁.py` 第 37 域都走这里，避免 85% 这个数在多处各写一份。

    `stats`（2026-11-19，P2 生产者侧契约）：可选**出参**，传一个 dict 进来就填
    `{"used_pct": …, "avail_gb": …, "limit": …}` —— 给调用方打机器标记用。
    ⚠️ 要数就**从这里拿**，别在外面再调一次 `mem()`：两次采样会漂，两套口径必分裂。
    """
    m = mem()
    if stats is not None:                    # 出参：与下面判据**同一份**采样
        stats.update(used_pct=m["used_pct"], avail_gb=m["avail_gb"], limit=limit,
                     commit_used_pct=m["commit_used_pct"],
                     commit_avail_gb=m["commit_avail_gb"])
    ok, why = judge(m, limit, require_gb)
    msg = (f"内存自检：占用 {m['used_pct']:.1f}% / 红线 {limit:.0f}%"
           f"（可用 {m['avail_gb']:.1f} GB）{' ✓' if ok else ' ✗'}")
    if not quiet:
        print(msg)
        for w in why:
            print("     -", w)
        # commit 只在接近红线时才多打一行（日常 60~70% 不打 ⇒ 既有输出逐位不变，
        # `日更机械.py` ⑬x-2/⑬x-3 的两条正则与 `ADATA_SKIP` 计数判据不受影响）
        if m["commit_used_pct"] >= 80.0:
            print(f"     · 提交内存 {m['commit_used_pct']:.1f}%（剩余可提交 "
                  f"{m['commit_avail_gb']:.1f} GB / 上限 {m['commit_total_gb']:.1f} GB，"
                  f"红线 {COMMIT_LIMIT_PCT:.0f}%）")
    return ok, msg


# ─────────────────────────────────────────────────────────────────────────────
# 重活令牌 / 运行期越线自停（2026-12-06）
#
# 设计取舍（已与 Leader 派单对齐）：
#   · 日更链（`日更机械.py --phase ...` 与 `md_tools backup auto|snapshot`）**不参与令牌**，
#     因为它们必须永不停摆；令牌只约束**临时重活**（研究批处理、一次性回补、宽表扫描）。
#   · 为了让「日更链优先」真正成立，重活**启动时**检测日更链（在跑 ⇒ 拒绝），
#     **运行期**也检测（日更链启动 ⇒ 自停让路）。日更链本身一行不改。
#   · 令牌是协作式的：不接入的旧脚本仍只有启动前自查 —— 文档里写明，不装成强制。
# ─────────────────────────────────────────────────────────────────────────────


class TokenRefused(RuntimeError):
    """重活令牌拒绝：**不排队**，立即返回。"""

    def __init__(self, message: str, *, holder: dict | None = None,
                 scheduled: list[dict] | None = None,
                 memory: dict | None = None, why: list[str] | None = None):
        super().__init__(message)
        self.holder = holder or None
        self.scheduled = scheduled or []
        self.memory = memory or None
        self.why = why or []


class HeavyToken:
    """一次重活令牌的进程内句柄。"""

    __slots__ = ("ticket", "name", "pid", "path", "started_ts", "min_gb", "limit_pct")

    def __init__(self, ticket: str, name: str, pid: int, path: Path,
                 started_ts: float, min_gb: float, limit_pct: float):
        self.ticket = ticket
        self.name = name
        self.pid = pid
        self.path = path
        self.started_ts = started_ts
        self.min_gb = min_gb
        self.limit_pct = limit_pct

    def holder(self) -> dict:
        return {"pid": self.pid, "name": self.name,
                "elapsed_s": round(max(0.0, time.time() - self.started_ts), 1)}


def _state_root() -> Path:
    """令牌默认落在**主仓根**的 `_state`，不是当前代码所在工作树的 `_state`。

    为什么不能直接用 `ROOT`：worktree 是主仓的副本，`E:\\A-data-wt\\x\\_state` 与
    `E:\\A-data\\_state` 是两份；如果不同会话各自用工作树，令牌就不共享了（等于没加）。
    优先 `ADATA_ROOT`；没设时从当前工作树的 `.git` 文件反查 gitdir，再回到主仓根。
    """
    env = os.environ.get("ADATA_ROOT", "").strip()
    if env:
        return Path(env).expanduser()
    root = Path(__file__).resolve().parents[2]
    dotgit = root / ".git"
    try:
        if dotgit.is_file():
            raw = dotgit.read_text(encoding="utf-8", errors="replace").strip()
            if raw.lower().startswith("gitdir:"):
                gd = Path(raw.split(":", 1)[1].strip())
                if not gd.is_absolute():
                    gd = (root / gd).resolve()
                # E:\A-data\.git\worktrees\<名字> → E:\A-data
                if gd.parent.name == "worktrees" and gd.parent.parent.name == ".git":
                    return gd.parent.parent.parent
    except OSError:
        pass
    return root


def _token_dir() -> Path:
    raw = os.environ.get(TOKEN_DIR_ENV, "").strip()
    if raw:
        return Path(raw).expanduser()
    return _state_root() / "_state" / "重活令牌"


def _token_file() -> Path:
    return _token_dir() / "token.json"


def _history_file() -> Path:
    return _token_dir() / "history.jsonl"


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _psutil():
    """懒加载 psutil：`C:\\adata-venv` 虽是日更链解释器，但不假定它一定装了第三方位。"""
    try:
        import psutil  # noqa: PLC0415
        return psutil
    except Exception:  # noqa: BLE001
        return None


def _proc_info(pid: int) -> dict | None:
    ps = _psutil()
    if ps is None or pid <= 0:
        return None
    try:
        p = ps.Process(pid)
        if not p.is_running():
            return None
        return {"pid": pid, "create_time": float(p.create_time()),
                "cmdline": [str(x) for x in p.cmdline()], "name": p.name()}
    except Exception:  # noqa: BLE001
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    ps = _psutil()
    if ps is not None:
        try:
            return bool(ps.pid_exists(pid))
        except Exception:  # noqa: BLE001
            pass
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        k32.CloseHandle(h)
        return True
    except Exception:  # noqa: BLE001
        return True        # 无法判定时宁可 fail-closed，不贸然回收别人的票


def _self_create_time() -> float:
    info = _proc_info(os.getpid())
    return float(info["create_time"]) if info else 0.0


def _load_token() -> dict | None:
    path = _token_file()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        return {"_corrupt": True, "_error": f"{type(e).__name__}: {e}"}
    try:
        data = json.loads(raw)
    except ValueError as e:
        return {"_corrupt": True, "_error": f"JSON: {e}"}
    if not isinstance(data, dict):
        return {"_corrupt": True, "_error": "not a JSON object"}
    return data


def _holder_summary(rec: dict | None) -> dict:
    rec = rec or {}
    try:
        started = float(rec.get("started_ts") or 0.0)
    except (TypeError, ValueError):
        started = 0.0
    argv = rec.get("argv") or []
    if not isinstance(argv, list):
        argv = [str(argv)]
    return {
        "pid": rec.get("pid"),
        "name": rec.get("name"),
        "started_at": rec.get("started_at"),
        "elapsed_s": round(max(0.0, time.time() - started), 1) if started else None,
        "host": rec.get("host"),
        "argv": [str(x)[:200] for x in argv[:12]],
    }


def _mem_brief(m: dict) -> dict:
    return {"used_pct": round(float(m.get("used_pct", 0.0)), 2),
            "avail_gb": round(float(m.get("avail_gb", 0.0)), 2),
            "commit_used_pct": round(float(m.get("commit_used_pct", 0.0)), 2),
            "commit_avail_gb": round(float(m.get("commit_avail_gb", 0.0)), 2)}


def _append_history(event: str, **fields) -> None:
    """追加一条 JSONL 留痕。写不进去只告警，不阻塞业务（业务失败比丢一条审计更糟）。"""
    try:
        path = _history_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {"schema": TOKEN_SCHEMA, "ts": _iso_now(), "event": event}
        doc.update(fields)
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(doc, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ 重活令牌留痕失败（不阻塞业务）：{type(e).__name__}: {e}",
              file=sys.stderr)


def _is_daily_chain(info: dict) -> bool:
    """判定一个进程是否是调度器里的日更链（不是 `--plan`/`--dry-run` 这种人读入口）。"""
    cmd = [str(x) for x in (info.get("cmdline") or [])]
    if not cmd:
        return False
    low = " ".join(cmd).lower()
    if "日更机械.py" in low:
        has_phase = any(x == "--phase" or x.startswith("--phase=") for x in cmd)
        readonly = any(x in cmd for x in ("--plan", "--dry-run", "--self-test", "--help"))
        if has_phase and not readonly:
            return True
    toks = [Path(x).name.lower() for x in cmd]
    if any(t in ("md_tools.exe", "md_tools") for t in toks) and "backup" in toks:
        if "auto" in toks or "snapshot" in toks:
            return True
    return False


def scheduled_active() -> list[dict]:
    """当前在跑的日更链（`日更机械.py --phase` / `md_tools backup`）。psutil 缺失时返回 []。"""
    ps = _psutil()
    if ps is None:
        return []
    me = os.getpid()
    out: list[dict] = []
    try:
        it = ps.process_iter(["pid", "cmdline", "create_time", "name"])
    except Exception:  # noqa: BLE001
        return []
    for p in it:
        try:
            info = p.info
            pid = int(info.get("pid") or 0)
            if pid <= 0 or pid == me:
                continue
            cmd = [str(x) for x in (info.get("cmdline") or [])]
            probe = {"pid": pid, "cmdline": cmd, "name": info.get("name")}
            if _is_daily_chain(probe):
                out.append({"pid": pid, "name": info.get("name"),
                            "cmdline": cmd[:20]})
        except Exception:  # noqa: BLE001
            continue
    return out


def _token_stale(rec: dict) -> bool:
    try:
        pid = int(rec.get("pid") or 0)
    except (TypeError, ValueError):
        return True
    if pid <= 0:
        return True
    host = str(rec.get("host") or "")
    if host and host != socket.gethostname():
        return True
    info = _proc_info(pid)
    if info is None:
        return not _pid_alive(pid)
    try:
        recorded = float(rec.get("process_create_time") or 0.0)
    except (TypeError, ValueError):
        recorded = 0.0
    if recorded and abs(float(info.get("create_time") or 0.0) - recorded) > 1.0:
        return True        # pid 被复用：旧票必须回收
    return False


def acquire_token(name: str, *, min_gb: float = HEAVY_MIN_GB,
                  limit: float = LIMIT_PCT, allow_scheduled: bool = False,
                  announce: bool = False) -> HeavyToken:
    """获取全局重活令牌；**被占用/日更链在跑/内存已超线时立即拒绝，不排队**。"""
    name = (name or "").strip()
    if not name:
        raise ValueError("重活令牌缺少 --name")

    sched = [] if allow_scheduled else scheduled_active()
    if sched:
        _append_history("refuse", name=name, reason="scheduled_active",
                        scheduled=sched[:3])
        first = sched[0]
        raise TokenRefused(
            f"日更链正在跑（pid={first.get('pid')}，"
            f"{' '.join(first.get('cmdline') or [])[:180]}）"
            " ⇒ 重活令牌不发放（日更链优先，不排队）",
            scheduled=sched)

    m = mem()
    ok, why = judge(m, limit, min_gb)
    if not ok:
        _append_history("refuse", name=name, reason="memory_red",
                        memory=_mem_brief(m), why=why)
        raise TokenRefused(f"内存已超线，重活令牌不发放：{'；'.join(why)}",
                           memory=m, why=why)

    path = _token_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "schema": TOKEN_SCHEMA,
        "ticket": uuid.uuid4().hex,
        "name": name[:120],
        "pid": os.getpid(),
        "process_create_time": _self_create_time(),
        "host": socket.gethostname(),
        "argv": [str(x)[:200] for x in sys.argv[:20]],
        "started_ts": time.time(),
        "started_at": _iso_now(),
        "min_gb": float(min_gb),
        "limit_pct": float(limit),
    }
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            cur = _load_token()
            if cur is None:
                continue
            if cur.get("_corrupt"):
                _append_history("refuse", name=name, reason="token_corrupt",
                                token_path=str(path), error=cur.get("_error"))
                raise TokenRefused(
                    f"重活令牌文件损坏（{path}），fail-closed 不自动删除；"
                    "请人工确认后删除再重试")
            if _token_stale(cur):
                # 再读一次并比对 ticket，避免与并发回收/新建撞车
                again = _load_token()
                if again and again.get("ticket") == cur.get("ticket"):
                    try:
                        os.unlink(path)
                    except FileNotFoundError:
                        pass
                    _append_history("stale_reclaim", name=name,
                                    stale=_holder_summary(cur))
                continue
            holder = _holder_summary(cur)
            _append_history("refuse", name=name, reason="token_busy",
                            holder=holder)
            raise TokenRefused(
                f"重活令牌被占用：name={holder.get('name')} pid={holder.get('pid')} "
                f"已跑 {holder.get('elapsed_s')}s；"
                f"argv={' '.join(holder.get('argv') or [])[:180]}"
                " ⇒ 不排队，直接拒绝", holder=holder)
        else:
            try:
                payload = json.dumps(rec, ensure_ascii=False).encode("utf-8")
                view = memoryview(payload)
                while view:
                    n = os.write(fd, view)
                    view = view[n:]
            except Exception:
                try:
                    os.close(fd)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    os.unlink(path)
                except Exception:  # noqa: BLE001
                    pass
                raise
            else:
                os.close(fd)
            tok = HeavyToken(rec["ticket"], name, os.getpid(), path,
                             rec["started_ts"], min_gb, limit)
            _append_history("acquire", name=name, pid=tok.pid,
                            ticket=tok.ticket, min_gb=float(min_gb),
                            limit_pct=float(limit), argv=rec["argv"])
            if announce:
                print(f"● 重活令牌已获取：name={name} pid={tok.pid} "
                      f"ticket={tok.ticket[:8]}…（{_token_dir()}）")
            return tok
    raise TokenRefused("重活令牌获取失败（并发竞争，未排队）")


def release_token(token: HeavyToken | None, *, announce: bool = False) -> bool:
    """释放自己持有的票；ticket 不匹配时**绝不删别人的票**。"""
    if token is None:
        return False
    cur = _load_token()
    if cur is None:
        if announce:
            print("  重活令牌：文件已不存在（可能已被回收）")
        return False
    if cur.get("_corrupt") or cur.get("ticket") != token.ticket:
        _append_history("release_refused", name=token.name, pid=os.getpid(),
                        ticket=token.ticket, holder=_holder_summary(cur))
        print(f"  ⚠️ 重活令牌释放失败：ticket 不匹配（{token.path}）", file=sys.stderr)
        return False
    try:
        os.unlink(token.path)
    except FileNotFoundError:
        pass
    _append_history("release", name=token.name, pid=os.getpid(),
                    ticket=token.ticket)
    if announce:
        print(f"○ 重活令牌已释放：name={token.name} pid={token.pid}")
    return True


def _self_stop(token: HeavyToken | None, reason: str, m: dict, why: list[str],
               *, limit: float, scheduled: list[dict] | None = None,
               child_pid: int | None = None) -> None:
    """打印读数、留痕、释放令牌、`os._exit(75)` —— 不再返回。"""
    title = "内存越线" if reason == "memory_over_limit" else "日更链启动，让路"
    print(f"\n[重活自停] {title}（reason={reason}）", flush=True)
    print(f"  内存：占用 {m.get('used_pct', 0):.1f}% / 红线 {limit:.0f}%"
          f"（可用 {m.get('avail_gb', 0):.1f} GB；"
          f"提交 {m.get('commit_used_pct', 0):.1f}%）"
          f"，本进程 pid={os.getpid()}", flush=True)
    for w in why:
        print(f"   - {w}", flush=True)
    if child_pid:
        print(f"  子进程 pid={child_pid} 已终止", flush=True)
    _append_history("self_stop", reason=reason, memory=_mem_brief(m),
                    why=why, token=token.holder() if token else None,
                    child_pid=child_pid, scheduled=(scheduled or [])[:3],
                    limit_pct=float(limit))
    if token is not None:
        release_token(token, announce=False)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(SELF_STOP_RC)


def watch_memory(token: HeavyToken | None = None, *, limit: float = LIMIT_PCT,
                 interval: float = WATCH_INTERVAL_SEC,
                 yield_scheduled: bool = True) -> threading.Event:
    """在**当前进程内**起一个守护线程：运行期复查内存，越线就 `os._exit(75)`。

    给 Python 重活直接用（不包 `--run` 时可调它）；返回 `threading.Event`，
    `set()` 只用于正常收尾时停线程，不改变越线自停行为。
    """
    stop = threading.Event()
    interval = max(0.2, float(interval))

    def loop() -> None:
        while not stop.wait(interval):
            m = mem()
            ok, why = judge(m, limit, 0.0)
            if m["used_pct"] >= limit and not any("内存占用" in w for w in why):
                ok = False
                why = why + [
                    f"内存占用 {m['used_pct']:.1f}% ≥ 红线 {limit:.0f}%"
                    f"（可用 {m['avail_gb']:.1f} GB）"
                ]
            if not ok:
                _self_stop(token, "memory_over_limit", m, why, limit=limit)
                return
            if yield_scheduled:
                sched = scheduled_active()
                if sched:
                    first = sched[0]
                    _self_stop(
                        token, "preempted_by_scheduled", m,
                        [f"日更链启动：pid={first.get('pid')} "
                         f"{' '.join(first.get('cmdline') or [])[:180]}"],
                        limit=limit, scheduled=sched)
                    return

    th = threading.Thread(target=loop, name="adata-heavy-watch", daemon=True)
    th.start()
    return stop


def _kill_tree(pid: int) -> None:
    if not pid or pid <= 0:
        return
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=15, check=False)
        return
    except Exception:  # noqa: BLE001
        pass
    ps = _psutil()
    if ps is None:
        return
    try:
        p = ps.Process(pid)
        for c in p.children(recursive=True):
            try:
                c.kill()
            except Exception:  # noqa: BLE001
                pass
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass


def run_with_token(name: str, cmd: list[str], *, min_gb: float = HEAVY_MIN_GB,
                   limit: float = LIMIT_PCT, interval: float = WATCH_INTERVAL_SEC,
                   yield_scheduled: bool = True) -> int:
    """拿令牌 + 起子进程 + 运行期越线/让路自停。**被拒绝时不排队，rc=1**。"""
    try:
        token = acquire_token(name, min_gb=min_gb, limit=limit, announce=True)
    except TokenRefused as e:
        print(f"✗ 重活令牌拒绝：{e}", file=sys.stderr)
        if e.holder:
            print(f"  持有者：{e.holder}", file=sys.stderr)
        return 1
    print(f"  命令：{' '.join(str(x) for x in cmd)}")
    try:
        child = subprocess.Popen([str(x) for x in cmd])
    except Exception as e:  # noqa: BLE001
        print(f"✗ 重活启动失败：{type(e).__name__}: {e}", file=sys.stderr)
        release_token(token, announce=True)
        return 1

    state: dict = {"reason": None, "why": [], "m": None, "scheduled": []}
    stop = threading.Event()
    interval = max(0.2, float(interval))

    def monitor() -> None:
        while not stop.wait(interval):
            if child.poll() is not None:
                return
            m = mem()
            ok, why = judge(m, limit, 0.0)
            if m["used_pct"] >= limit and not any("内存占用" in w for w in why):
                ok = False
                why = why + [
                    f"内存占用 {m['used_pct']:.1f}% ≥ 红线 {limit:.0f}%"
                    f"（可用 {m['avail_gb']:.1f} GB）"
                ]
            if not ok:
                state.update(reason="memory_over_limit", why=why, m=m)
                _kill_tree(child.pid)
                return
            if yield_scheduled:
                sched = scheduled_active()
                if sched:
                    first = sched[0]
                    state.update(
                        reason="preempted_by_scheduled", m=m,
                        scheduled=sched,
                        why=[f"日更链启动：pid={first.get('pid')} "
                             f"{' '.join(first.get('cmdline') or [])[:180]}"])
                    _kill_tree(child.pid)
                    return

    th = threading.Thread(target=monitor, name="adata-heavy-run-watch", daemon=True)
    th.start()
    try:
        rc = child.wait()
    except KeyboardInterrupt:
        print("\n  收到 Ctrl+C，终止子进程…", file=sys.stderr)
        _kill_tree(child.pid)
        rc = 130
    finally:
        stop.set()
        th.join(timeout=2.0)

    if state["reason"]:
        m = state.get("m") or mem()
        _self_stop(token, str(state["reason"]), m, state.get("why") or [],
                   limit=limit, scheduled=state.get("scheduled") or [],
                   child_pid=child.pid)
    release_token(token, announce=True)
    return rc


def token_status() -> dict:
    rec = _load_token()
    busy = stale = corrupt = False
    holder = None
    if rec is not None:
        if rec.get("_corrupt"):
            corrupt = busy = True
        elif _token_stale(rec):
            stale = True
            holder = _holder_summary(rec)
        else:
            busy = True
            holder = _holder_summary(rec)
    return {
        "token_dir": str(_token_dir()),
        "token_file": str(_token_file()),
        "history_file": str(_history_file()),
        "busy": busy, "stale": stale, "corrupt": corrupt,
        "holder": holder,
        "scheduled": scheduled_active(),
        "psutil_available": _psutil() is not None,
    }


def print_token_status(as_json: bool) -> int:
    st = token_status()
    if as_json:
        _emit("内存守卫.token", True, st)
        return 0
    if st["corrupt"]:
        print(f"✗ 重活令牌：文件损坏（{st['token_file']}）"
              " —— fail-closed，不会自动删除")
    elif st["busy"]:
        h = st["holder"] or {}
        print(f"● 重活令牌：占用中 name={h.get('name')} pid={h.get('pid')} "
              f"已跑 {h.get('elapsed_s')}s")
        print(f"  argv：{' '.join(h.get('argv') or [])[:300]}")
        print(f"  started：{h.get('started_at')}")
    elif st["stale"]:
        h = st["holder"] or {}
        print(f"○ 重活令牌：空闲（发现过期票 pid={h.get('pid')}，下次获取时回收）")
    else:
        print("○ 重活令牌：空闲")
    print(f"  目录：{st['token_dir']}；日更链："
          + ("在跑 " + ", ".join(f"pid={x['pid']}" for x in st["scheduled"])
             if st["scheduled"] else "未在跑"))
    return 0


def report_head(m: dict, ok: bool, why: list[str], limit: float) -> None:
    """占用的人读视图（只打印，不判定）—— 组合模式复用同一份措辞。"""
    mark = "✓" if ok else "✗"
    print(f"{mark} 内存守卫：占用 {m['used_pct']:.1f}% / 红线 {limit:.0f}%"
          f"（用 {m['used_gb']:.1f} GB / 共 {m['total_gb']:.1f} GB，可用 {m['avail_gb']:.1f} GB）")
    if "commit_used_pct" in m:
        print(f"   提交内存：{m['commit_used_pct']:.1f}% / 红线 {COMMIT_LIMIT_PCT:.0f}%"
              f"（已提交 {m['commit_used_gb']:.1f} GB / 上限 {m['commit_total_gb']:.1f} GB，"
              f"剩余可提交 {m['commit_avail_gb']:.1f} GB）")
    for w in why:
        print("   -", w)
    if not ok:
        print("   处置：① 等占用降下来（`--wait N`）② 减少并发（别同时开多个重任务/子代理）"
              "③ 把无界扫描改成有界（分页/`Select-Object -First N`/先按目录缩范围）"
              "④ commit 红就查谁在申请大对象（研究工场/回测宽表/并行子代理）")


def report(m: dict, ok: bool, why: list[str], as_json: bool, limit: float) -> int:
    if as_json:
        _emit("内存守卫.check", ok, {
            "limit_pct": limit, "used_pct": round(m["used_pct"], 2),
            "avail_gb": round(m["avail_gb"], 2), "total_gb": round(m["total_gb"], 2),
            "commit_limit_pct": COMMIT_LIMIT_PCT,
            "commit_used_pct": round(m.get("commit_used_pct", -1.0), 2),
            "commit_avail_gb": round(m.get("commit_avail_gb", -1.0), 2),
            "commit_total_gb": round(m.get("commit_total_gb", -1.0), 2),
            "why": why})
    else:
        report_head(m, ok, why, limit)
    return 0 if ok else 1


def self_test() -> int:
    """H13 棘轮判定的自检（6 例，含"能红"的负例与"棘轮内不误伤"的正例）。"""
    import tempfile

    ok_n = 0
    fails: list[str] = []

    def chk(name: str, cond: bool) -> None:
        nonlocal ok_n
        if cond:
            ok_n += 1
            print(f"  ✓ {name}")
        else:
            fails.append(name)
            print(f"  ✗ {name}")

    # 夹具：一个无谓词（2 处）+ 一个有谓词（0 处）
    # ⚠️ 字面量拆成两段拼（`read_" + "parquet(`）：本文件自己也在扫描范围内，
    #    写成一整串会让 H13 把"自检夹具"记成真实无界读（与 OVERSIZE_REGISTRY 同一手法）。
    _RP = "read_" + "parquet("
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "scripts").mkdir()
        (root / "apps").mkdir()
        (root / "scripts" / "x.py").write_text(
            "import duckdb\n"
            f"a = duckdb.sql(\"SELECT * FROM {_RP}'p/*.parquet')\")\n"
            f"b = duckdb.sql(\"SELECT count(*) FROM {_RP}'p/*.parquet')\")\n",
            encoding="utf-8")
        (root / "apps" / "y.py").write_text(
            "import duckdb\n"
            f"c = duckdb.sql(\"SELECT * FROM {_RP}'p/*.parquet') WHERE d >= DATE '2026-01-01'\")\n",
            encoding="utf-8")
        rows = static_scan(root, baseline={})["unbounded_reads"]
        chk("① 扫描口径：无谓词 2 处被记、带 WHERE 的不记", len(rows) == 2
            and {x["file"] for x in rows} == {"scripts/x.py"})
        r_ok = judge_h13(rows, {"scripts/x.py": 2})
        chk("② 计数=基线 ⇒ 棘轮内（不判红）", r_ok["bad"] is False and r_ok["n_base"] == 2)
        r_excess = judge_h13(rows, {"scripts/x.py": 1})
        chk("③ 同文件计数 > 基线 ⇒ 判红（excess）",
            r_excess["bad"] is True and r_excess["excess"] == [("scripts/x.py", 2, 1)])
        r_new = judge_h13(rows, {"scripts/other.py": 5})
        chk("④ 基线里没有该文件 ⇒ 判红（new_files）",
            r_new["bad"] is True and r_new["new_files"] == [("scripts/x.py", 2)])
        r_fix = judge_h13(rows, {"scripts/x.py": 2, "scripts/gone.py": 3})
        chk("⑤ 计数 < 基线 / 已归零 ⇒ 只记 fixed（不判红）",
            r_fix["bad"] is False and ("scripts/gone.py", 3, 0) in r_fix["fixed"])
        r_miss = judge_h13(rows, None)
        chk("⑥ 基线缺失 ⇒ fail-closed 判红", r_miss["bad"] is True and r_miss["baseline_missing"])
        # strict 通道不受棘轮影响（清零冲刺用）：棘轮内但 strict ⇒ 红
        r_scan = static_scan(root, baseline={"scripts/x.py": 2})
        chk("⑦ --strict-reads 仍任何一处都红（与棘轮并存）",
            static_verdict(r_scan, False)[0] is True and static_verdict(r_scan, True)[2] is True)
    real = load_h13_baseline()
    chk(f"⑧ 真实基线可读（{H13_BASELINE_FILE.name}）", real is not None)

    # ⑨~⑫ 提交内存（commit）判据 —— 2026-11-24 整机崩溃事故后新增，**必须能变红**
    #     夹具用假快照（纯函数，不真吃内存）：`judge()` 只看字典里的数。
    _base = {"used_pct": 50.0, "avail_gb": 16.0, "total_gb": 32.0, "used_gb": 16.0,
             "commit_used_pct": 60.0, "commit_avail_gb": 14.0,
             "commit_total_gb": 35.0, "commit_used_gb": 21.0}
    _ok, _why = judge(dict(_base), 85.0, 0.0)
    chk("⑨ 物理 50% + commit 60% ⇒ 放行（日常不误红）", _ok is True and not _why)
    # 事故复现：物理才 69%（85% 红线照旧放行）+ commit 99.9% ⇒ 必须判红
    _ok, _why = judge(dict(_base, used_pct=69.2, commit_used_pct=99.9, commit_avail_gb=0.1),
                      85.0, 0.0)
    chk("⑩ **事故形态**：物理 69.2%（不红）+ commit 99.9% ⇒ 判红（旧判据在这里放行）",
        _ok is False and any("提交内存" in w for w in _why)
        and not any("内存占用" in w for w in _why))
    _ok, _why = judge(dict(_base, commit_used_pct=96.0), 85.0, 0.0)
    chk("⑪ commit 96% > 红线 95% ⇒ 判红", _ok is False and any("提交内存" in w for w in _why))
    _ok, _why = judge(dict(_base, commit_avail_gb=2.0), 85.0, 0.0)
    chk(f"⑫ 剩余可提交 2 GB < 下限 {COMMIT_MIN_GB:.0f} GB ⇒ 判红",
        _ok is False and any("剩余可提交" in w for w in _why))
    # ⑬ 环境钩子能关（留痕用途）；关掉后同一份事故快照不再红 —— 证明红**确实来自**这条判据
    _osave = os.environ.get("ADATA_COMMIT_GUARD")
    os.environ["ADATA_COMMIT_GUARD"] = "0"
    try:
        _ok, _why = judge(dict(_base, used_pct=69.2, commit_used_pct=99.9, commit_avail_gb=0.1),
                          85.0, 0.0)
    finally:
        if _osave is None:
            os.environ.pop("ADATA_COMMIT_GUARD", None)
        else:
            os.environ["ADATA_COMMIT_GUARD"] = _osave
    chk("⑬ `ADATA_COMMIT_GUARD=0` 能关该条（关闭后同一事故快照不再红 ⇒ 红确实来自它）",
        _ok is True)

    # ⑭~⑮ H79（DEF-20261110-79，2026-11-30）：`memory_limit` 无 `temp_directory` ⇒ 未登记即红；
    #      登记「短查询无需溢写」后不红。夹具两个文件，只差登记状态 ⇒ 红必须来自登记，不是文件名。
    _LIM = "SET memory_limit=" + "'4GB'"
    with tempfile.TemporaryDirectory() as td79:
        root79 = Path(td79)
        (root79 / "scripts").mkdir()
        (root79 / "apps").mkdir()
        for nm in ("bad.py", "ok.py"):
            (root79 / "scripts" / nm).write_text(
                "import duckdb\n"
                f"c = duckdb.connect()\n"
                f"c.execute(\"{_LIM}\")\n",
                encoding="utf-8")
        TEMP_DIR_REGISTRY["scripts/ok.py"] = "夹具：短查询无需溢写"
        try:
            r79 = static_scan(root79, baseline={})
        finally:
            TEMP_DIR_REGISTRY.pop("scripts/ok.py", None)
        chk("⑭ H79：未登记 ⇒ 判红；已登记 ⇒ 只进 registered（`ok` 为 False 只因 bad.py）",
            [x["file"] for x in r79["no_tempdir"]] == ["scripts/bad.py"]
            and [x["file"] for x in r79["tempdir_registered"]] == ["scripts/ok.py"]
            and static_verdict(r79, False)[0] is False)
        r79b = static_scan(root79, baseline={})
        chk("⑮ 摘掉登记 ⇒ 同一文件也进未登记（红来自登记状态，不是文件名）",
            {x["file"] for x in r79b["no_tempdir"]} == {"scripts/bad.py", "scripts/ok.py"}
            and static_verdict(r79b, False)[0] is False)

    print(f"[内存守卫] 自检 {ok_n}/{ok_n + len(fails)} PASS"
          + ("" if not fails else "；失败：" + "；".join(fails)))
    return 0 if not fails else 1


def token_self_test() -> int:
    """重活令牌 + 运行期越线自停的负例自检（8 例；不碰生产令牌目录）。

    ③ 用**真分配**（子进程每 64MB 一档、边分配边查）把占用推过「当前 +1%」的临时阈值；
    这不是 85% 的真实越线（故意不把机器推到红线），但走的是同一条 `watch_memory` 代码路径。
    """
    import tempfile

    ok_n = 0
    fails: list[str] = []

    def chk(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok_n
        if cond:
            ok_n += 1
            print(f"  ✓ {name}")
        else:
            fails.append(name)
            print(f"  ✗ {name}" + (f"：{detail}" if detail else ""))

    old_env = os.environ.get(TOKEN_DIR_ENV)
    with tempfile.TemporaryDirectory(prefix="mem_token_selftest_") as td:
        os.environ[TOKEN_DIR_ENV] = td
        try:
            t1 = acquire_token("selftest-a", min_gb=0, limit=100,
                               allow_scheduled=True)
            chk("① 首次获取成功（文件存在、pid=本进程）",
                t1.pid == os.getpid() and _token_file().exists())
            try:
                acquire_token("selftest-b", min_gb=0, limit=100,
                              allow_scheduled=True)
                refused = False
                holder: dict = {}
            except TokenRefused as e:
                refused = True
                holder = e.holder or {}
            chk("② 第二个被拒且带持有者 pid/argv（不排队）",
                refused and holder.get("pid") == os.getpid()
                and bool(holder.get("argv")), f"holder={holder}")
            chk("③ 释放后令牌文件消失", release_token(t1) and not _token_file().exists())
            t2 = acquire_token("selftest-c", min_gb=0, limit=100,
                               allow_scheduled=True)
            chk("④ 释放后可再获取", t2.ticket != t1.ticket)
            release_token(t2)

            # 过期票：pid 已死 + 进程启动时间对不上 ⇒ 下次获取必须回收（不是永久卡死）
            stale = {"schema": 1, "ticket": "deadbeef", "name": "dead",
                     "pid": 999999, "process_create_time": 0.0,
                     "host": socket.gethostname(), "argv": ["dead"],
                     "started_ts": time.time() - 60, "started_at": _iso_now(),
                     "min_gb": 0, "limit_pct": 100}
            _token_file().write_text(json.dumps(stale), encoding="utf-8")
            t3 = acquire_token("selftest-d", min_gb=0, limit=100,
                               allow_scheduled=True)
            chk("⑤ 死 pid 的过期票可回收", t3.ticket != "deadbeef")
            release_token(t3)

            # 坏文件：fail-closed，不自动删（否则并发方会误以为空闲）
            _token_file().write_text("{bad json", encoding="utf-8")
            try:
                acquire_token("selftest-e", min_gb=0, limit=100,
                              allow_scheduled=True)
                corrupt_refused = False
            except TokenRefused:
                corrupt_refused = True
            chk("⑥ 坏令牌文件 fail-closed（不自动删）",
                corrupt_refused and _token_file().exists())
            _token_file().unlink()

            # 运行期越线自停：子进程真分配，阈值 = 当前占用 +1%（安全，不推 85%）
            m0 = mem()
            lim = min(99.0, max(10.0, m0["used_pct"] + 1.0))
            guard = Path(__file__).resolve()
            child_code = (
                "import sys, time\n"
                f"sys.path.insert(0, {str(guard.parent)!r})\n"
                "import 内存守卫 as mg\n"
                "tok = mg.acquire_token('selftest-watch', min_gb=0, limit=100,"
                " allow_scheduled=True, announce=False)\n"
                f"mg.watch_memory(tok, limit={lim:.2f}, interval=0.3,"
                " yield_scheduled=False)\n"
                "chunks = []\n"
                "for i in range(60):\n"
                "    b = bytearray(64 * 1024 * 1024)\n"
                "    for j in range(0, len(b), 4096):\n"
                "        b[j] = 1\n"
                "    chunks.append(b)\n"
                "    print('ALLOC', (i + 1) * 64, 'MB', flush=True)\n"
                "    time.sleep(0.1)\n"
                "print('ALLOC_DONE', flush=True)\n"
            )
            env = os.environ.copy()
            env[TOKEN_DIR_ENV] = td
            p = subprocess.run([sys.executable, "-c", child_code], env=env,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=90)
            hist = (_history_file().read_text(encoding="utf-8")
                    if _history_file().exists() else "")
            chk("⑦ 运行期越线 ⇒ 子进程自己停，rc=75",
                p.returncode == SELF_STOP_RC,
                f"rc={p.returncode} stderr={p.stderr[-300:]!r}")
            has_stop = ('"event": "self_stop"' in hist
                        and '"reason": "memory_over_limit"' in hist)
            chk("⑧ 自停留痕（history.jsonl 有 self_stop + 越线读数）",
                has_stop, hist[-400:])
        finally:
            if old_env is None:
                os.environ.pop(TOKEN_DIR_ENV, None)
            else:
                os.environ[TOKEN_DIR_ENV] = old_env

    print(f"[内存守卫] 令牌自检 {ok_n}/{ok_n + len(fails)} PASS"
          + ("" if not fails else "；失败：" + "；".join(fails)))
    return 0 if not fails else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="内存守卫（顶层约束：任何操作不得让内存超过 85%）")
    ap.add_argument("--check", action="store_true", help="检查当前占用（超限 rc=1）")
    ap.add_argument("--static", action="store_true",
                    help="静态体检：memory_limit 上限 / 溢写目录 / 无界读（DEF-20261110-69、-01）")
    ap.add_argument("--root", default=None,
                    help="静态体检扫描根（缺省 = 仓根；沙箱/夹具用）")
    ap.add_argument("--max-gb", type=float, default=MAX_GB_DEFAULT,
                    help=f"H12 上限 GB（缺省 {MAX_GB_DEFAULT:.1f}）")
    ap.add_argument("--strict-reads", action="store_true",
                    help="H13 无界读也判红（任何一处都红；缺省走棘轮：超基线才红）")
    ap.add_argument("--baseline", default=None,
                    help=f"H13 棘轮基线 JSON 路径（缺省 {H13_BASELINE_FILE.name}；沙箱/夹具用）")
    ap.add_argument("--dump-h13-baseline", action="store_true",
                    help="按当前扫描结果重铸 H13 棘轮基线（只许减；重铸前先确认没有新增）")
    ap.add_argument("--self-test", action="store_true", help="自检：H13 棘轮判定 6 例")
    ap.add_argument("--limit", type=float, default=LIMIT_PCT, help=f"占用红线百分比（缺省 {LIMIT_PCT:.0f}）")
    ap.add_argument("--require", type=float, default=0.0, metavar="GB", help="额外要求的最小可用内存")
    ap.add_argument("--wait", type=int, default=0, metavar="SEC", help="最多等 N 秒，等降到阈值内")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--status", action="store_true",
                    help="查看重活令牌持有者 / 日更链状态（只读）")
    ap.add_argument("--run", action="store_true",
                    help="拿全局重活令牌后运行命令（运行期越线/日更链启动即自停）")
    ap.add_argument("--name", default="", help="重活名称（--run 必填）")
    ap.add_argument("--min-gb", type=float, default=HEAVY_MIN_GB,
                    help=f"本次重活声明的内存需求 GB（缺省 {HEAVY_MIN_GB:.1f}；"
                         ">=2GB 才属于重活令牌约束）")
    ap.add_argument("--mem-interval", type=float, default=WATCH_INTERVAL_SEC,
                    help=f"运行期内存复查周期秒（缺省 {WATCH_INTERVAL_SEC:.0f}）")
    ap.add_argument("--no-yield-scheduled", action="store_true",
                    help="日更链启动时不让路（仅供测试；生产不要用）")
    ap.add_argument("--token-self-test", action="store_true",
                    help="令牌 + 运行期越线自停的负例自检（8 例）")
    ap.add_argument("--token-dir", default=None,
                    help=f"令牌目录（缺省 {TOKEN_DIR_ENV} 或 _state\\重活令牌；测试用）")
    ap.add_argument("cmd", nargs=argparse.REMAINDER,
                    help="--run 要执行的命令，放在 `--` 之后")
    a = ap.parse_args(argv)
    if a.token_dir:
        os.environ[TOKEN_DIR_ENV] = str(Path(a.token_dir).expanduser().resolve())
    if a.token_self_test:
        return token_self_test()
    if a.status:
        return print_token_status(a.json)
    if a.run:
        if not a.name.strip():
            ap.error("--run 需要 --name <名称>")
        if a.min_gb < 0:
            ap.error("--min-gb 不能为负")
        cmd = list(a.cmd)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if not cmd:
            ap.error("--run 需要 `-- <命令...>`（例如 -- python x.py）")
        return run_with_token(a.name.strip(), cmd, min_gb=a.min_gb,
                              limit=a.limit, interval=a.mem_interval,
                              yield_scheduled=not a.no_yield_scheduled)
    if a.self_test:
        return self_test()
    want_static = bool(a.static or a.dump_h13_baseline)
    want_run = bool(a.check or a.wait)
    if not want_static and not want_run:
        ap.error("至少给一个动作：--check / --static / --wait / --dump-h13-baseline / "
                 "--self-test / --status / --run / --token-self-test")
    root = None
    if want_static:
        root = Path(a.root) if a.root else ROOT
        if not root.is_dir():
            ap.error(f"--root 不是目录：{root}")
    baseline = load_h13_baseline(Path(a.baseline) if a.baseline else None)
    if a.dump_h13_baseline:
        res = static_scan(root, a.max_gb, baseline=baseline)
        dump_h13_baseline(res["unbounded_reads"], Path(a.baseline) if a.baseline else None)
        old = len(res.get("h13_ratchet", {}).get("fixed") or [])
        if old:
            print(f"  [重铸] {old} 个文件已降到基线以下（本次收紧）", file=sys.stderr)
        return 0
    if want_static and not want_run:
        return static_report(static_scan(root, a.max_gb, baseline=baseline), a.json, a.strict_reads)

    # 运行期占用（--wait 时等它降回阈值内）
    deadline = time.time() + max(0, a.wait)
    while True:
        m = mem()
        ok, why = judge(m, a.limit, a.require)
        if ok or time.time() >= deadline:
            break
        time.sleep(5)
    if not want_static:
        return report(m, ok, why, a.json, a.limit)
    # 组合模式（门禁「内存红线」域用）：一次调用同时给占用与写法两条结论，rc 取较差
    return combined_report(m, ok, why, static_scan(root, a.max_gb, baseline=baseline),
                           a.json, a.limit, a.strict_reads)


if __name__ == "__main__":
    sys.exit(main())
