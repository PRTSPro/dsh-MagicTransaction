# -*- coding: utf-8 -*-
r"""
加密事实层质检（`fact\crypto`，2026-10-28，门禁域「加密事实层」）
==================================================================
判据对象 = **事实层本身**（不是旧业务层；旧库由 `加密质检.py` C1~C18 管）。
本域存在的理由：事实层是「业务层可从原始层+事实层重建」的**唯一承接点**，
它一旦写坏（列序变了 / `_meta` 丢了 / 基线冒充可重建 / 文件被截断），
下游 P3 重建会把坏数据固化进新 lake，而**旧库那边一切照绿** —— 没有任何既有判据看得见。

    --json → {"schema":1,"ok":bool,"command":"加密事实层质检",
              "data":{"verdict":"PASS|WARN|FAIL","checks":[…],"failed":N,"warned":N,…}}

用法
----
    %PY% scripts\v2\质检\加密事实层质检.py [--json] [--full] [--self-test] [--quiet]
      · `--json`       机器接口（envelope schema=1，失败时 `failed` 逐条点名）
      · `--full`       把抽样档升级为全量（F3c 逐文件行数 / F4 逐文件重算 sha256）
      · `--self-test`  **只**跑 F0 判据自检（13 例夹具负例，离线、不碰真事实层）
      · `--quiet`      只打结论行
      退出码：0 全过 / 1 有红 / 2 bad_args

检查项
------
    F0 **判据自检（夹具负例，12 例）**  在临时夹具树上把 F1~F5 各造一次"该红"的样本，
       每条都必须**当场判红**；任何一条不红 ⇒ F0 自身判红（判据失灵比数据坏更危险）。
       夹具不碰真事实层（`ROOT\_tmp\factqc_<pid>`，用完即删）。
    F1 **目录 / 列契约**
       a) 路径形态：`<dataset>[/<freq>]/<YYYY-MM>/<YYYY-MM-DD>.parquet`，
          dataset ∈ 6 个、kline 必须带 freq 且 freq ∈ 8 档、月份目录 == 日期前 7 位；
          `.parquet.tmp` 残留（>1 小时）判红（原子写的中间态泄漏 = 有人绕过 `os.replace`）；
       b) 列契约：parquet 的**列名 + 类型 + 列序**与业务层逐列同名同型（判据自带一份契约副本）；
       c) **契约漂移**：判据的契约副本 vs `落地\加密事实层.py` 的 `DATASETS` 字面量
          （AST 解析，**不 import** —— 落地脚本模块级会开日志运行段）⇒ 两边必须全等，
          任一侧单方面改动即判红（C9「周期契约」同款防脱钩）。
    F2 **天数连续**（P2 口径）  以 `_state\加密事实层_期望清单.json` 的 `expected_days`
       为期望集合（P2.0 定版快照）：
       · 期望有、事实层缺 ⇒ **FAIL**；但若 `_state\加密事实层_填充中.json` 心跳**新鲜**
         （≤60 分钟）则记 WARN「填充进行中 done=x%」——"填到一半"与"填坏了"必须长得不一样，
         进程一死心跳即停 ⇒ 一小时自动转红（fail-closed 有界衰减）；
       · 事实层有、期望没有 ⇒ WARN 点名（真新增：重跑落地脚本的**定版动作**即可消掉）；
       · 期望清单本身缺失 ⇒ **FAIL**（判据无法成立 ≠ 通过）。
    F3 **`_meta` 与文件行数一致**  ① 每个日文件必须有同名 `<日期>_meta.json`；② 8 键齐；
       ③ `rebuildable` 必须由 `source_kind` 推出（`lake_baseline ⇒ false`）——**"把基线说成
       可重建"是本域的一号缺陷**（方案 §6 债 7）；④ `rows` 与 parquet footer 的真实行数一致
       （抽样，`--full` 全量）；⑤ `cover` 落在该日之内（跨日 = 过滤条件写错）。
    F4 **指纹可复算**  `sha256(文件字节) == _meta.sha256`（抽样 30 个，`--full` 全量）。
    F6 **上界预筛取值 == 物理最大**（Lead 2026-10-28 批）上界是"跳过某日不解析"的
       唯一依据；调小就会跳过本来能赢的日子，而账本上看起来一切正常 ⇒ 逐档对拍物理最大。
    F5 **raw_short 决定可核**（Lead 2026-10-28 批）  `_state` 隔壁的差异账本
       `<FACT_ROOT>\crypto\_state\source_conflicts.json` 里每条差异，事实层里必须**落在
       正确的一侧**并自洽：`raw_short` ⇒ 必须是 `lake_baseline`（不许被 raw 覆盖）且
       `rows == 账本 lake_rows`；`raw_fuller`/`raw_only` ⇒ 必须是 `raw` 且
       `rows == 账本 raw_rows`。**"决定写进账本"不算判据，能在数据里核出来才算。**

采样口径（**必须显式**，否则"抽验通过"会被读成"全验通过"）
    F1b/F3-④ 默认抽 200 个单元、F4 默认抽 30 个；汇总行恒打印 `抽验 N/总数` 与 `--full` 提示。

退出码：0 = PASS/WARN；1 = FAIL（门禁按 rc 判红）。`--self-test` 单独跑 F0（不碰真数据）。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

if sys.stdout is not None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from 路径 import ROOT, FACT_ROOT                                          # noqa: E402

CMD = "加密事实层质检"
QC_VERSION = "加密事实层质检/1.0.0"

FACT_CRYPTO: Path = FACT_ROOT / "crypto"
INVENTORY_PATH: Path = ROOT / "_state" / "加密事实层_期望清单.json"
RUNNING_PATH: Path = ROOT / "_state" / "加密事实层_填充中.json"
PROGRESS_PATH: Path = ROOT / "_state" / "加密事实层进度.json"
CONFLICT_PATH: Path = FACT_CRYPTO / "_state" / "source_conflicts.json"
LANDER: Path = ROOT / "scripts" / "v2" / "落地" / "加密事实层.py"

# ---------------------------------------------------------------- 判据自己的契约副本
#
# 🔴 这一份**故意不 import 落地脚本**（落地脚本模块级会 `_日志setup` 开一个运行段，
#    判据 import 它就会污染日志域 L7；`加密质检.py` C9 段有同款决定）。
#    防脱钩靠 F1c 的 AST 对拍：两边字面量必须全等，任一侧单方面改都判红。
DATASETS = ("kline", "funding", "open_interest", "long_short", "taker_ratio", "metrics_5m")
FREQS = ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")
FREQ_LAYER = {"kline": True, "funding": False, "open_interest": False,
              "long_short": False, "taker_ratio": False, "metrics_5m": False}
COLS: dict[str, tuple] = {
    "kline": ("symbol", "freq", "ts", "open", "high", "low", "close", "volume",
              "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume",
              "source"),
    "funding": ("symbol", "funding_time", "funding_rate", "mark_price", "source"),
    "open_interest": ("symbol", "period", "ts", "sum_open_interest",
                      "sum_open_interest_value", "source"),
    "long_short": ("symbol", "kind", "period", "ts", "long_account", "short_account",
                   "long_short_ratio", "source"),
    "taker_ratio": ("symbol", "period", "ts", "buy_vol", "sell_vol", "buy_sell_ratio",
                    "source"),
    # 归档源 5m 统计族（10 列，旧库 DESCRIBE 实测；2026-10-28 纳入）
    "metrics_5m": ("symbol", "period", "ts", "sum_open_interest", "sum_open_interest_value",
                   "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
                   "count_long_short_ratio", "sum_taker_long_short_vol_ratio", "source"),
}
TYPES: dict[str, tuple] = {
    "kline": ("string", "string", "timestamp[us]", "double", "double", "double",
              "double", "double", "double", "int64", "double", "double", "string"),
    "funding": ("string", "timestamp[us]", "double", "double", "string"),
    "open_interest": ("string", "string", "timestamp[us]", "double", "double", "string"),
    "long_short": ("string", "string", "string", "timestamp[us]", "double", "double",
                   "double", "string"),
    "taker_ratio": ("string", "string", "timestamp[us]", "double", "double", "double",
                    "string"),
    "metrics_5m": ("string", "string", "timestamp[us]", "double", "double", "double",
                   "double", "double", "double", "string"),
}
#: Arrow 类型 ↔ DuckDB DDL 类型名的**唯一映射**（F1b 读 parquet 得 Arrow 名，
#: F1c 对拍落地脚本的 DDL 得 DuckDB 名 —— 两套词汇必须显式对上，不许"看着差不多"）。
ARROW_TO_DUCK = {"string": "VARCHAR", "timestamp[us]": "TIMESTAMP",
                 "int64": "BIGINT", "double": "DOUBLE"}
DAY_COL = {"kline": "ts", "funding": "funding_time", "open_interest": "ts",
           "long_short": "ts", "taker_ratio": "ts", "metrics_5m": "ts"}
META_KEYS = ("source_kind", "source_detail", "cover", "rows", "sha256",
             "generated_at", "rebuildable", "tool_version")
SOURCE_KINDS = ("raw", "lake_baseline")
STALE_TMP_S = 3600
HEARTBEAT_STALE_S = 3600

SAMPLE_SCHEMA = 200
SAMPLE_SHA = 30


def out(s: str) -> None:
    print(s, file=sys.stderr, flush=True)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 22), b""):
            h.update(blk)
    return h.hexdigest()


class Report:
    def __init__(self, verbose: bool = True):
        self.checks: list[dict] = []
        self.verbose = verbose

    def add(self, cid: str, name: str, status: str, detail: str = "") -> None:
        self.checks.append({"id": cid, "name": name, "status": status, "detail": detail})
        if not self.verbose:
            return
        mark = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "SKIP": "·"}.get(status, "?")
        out(f"  {mark} {cid} {name}" + (f" —— {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "FAIL")

    @property
    def warned(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "WARN")

    @property
    def skipped(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "SKIP")

    @property
    def verdict(self) -> str:
        if self.failed:
            return "FAIL"
        return "WARN" if self.warned else "PASS"


# ---------------------------------------------------------------- 单元扫描

def parse_unit_path(p: Path, root: Path) -> tuple[str, str, str] | str:
    """`…/<dataset>[/<freq>]/<YYYY-MM>/<X>.parquet` → `(dataset, freq, day)`；非法 ⇒ 原因串。"""
    try:
        rel = p.relative_to(root)
    except ValueError:
        return "不在事实层根下"
    parts = rel.parts
    if len(parts) == 4:
        ds, fq, mon, fn = parts
    elif len(parts) == 3:
        ds, mon, fn = parts
        fq = ""
    else:
        return f"层级 {len(parts)} 层（应为 3 或 4）"
    if ds not in DATASETS:
        return f"未知数据集 {ds!r}（允许：{list(DATASETS)}）"
    if FREQ_LAYER[ds]:
        if not fq:
            return f"{ds} 必须带 freq 层"
        if fq not in FREQS:
            return f"{ds} 的 freq {fq!r} 不在 {list(FREQS)}"
    elif fq:
        return f"{ds} 不该有 freq 层"
    if len(mon) != 7 or mon[4] != "-" or not mon[:4].isdigit() or not mon[5:].isdigit():
        return f"月份目录 {mon!r} 非法"
    day = fn[:-len(".parquet")] if fn.endswith(".parquet") else None
    if day is None:
        return f"文件名 {fn!r} 不是 .parquet"
    if len(day) != 10 or day[4] != "-" or day[7] != "-":
        return f"日期文件名 {day!r} 非法"
    if day[:7] != mon:
        return f"日期 {day} 与月份目录 {mon} 不符"
    try:
        date.fromisoformat(day)
    except ValueError:
        return f"日期 {day!r} 非法"
    return (ds, fq, day)


def scan_units(root: Path) -> tuple[list[tuple[str, str, str]], list[str], list[str]]:
    """遍历事实层 → `(合法单元, 路径违规明细, 陈旧 .tmp 明细)`。`_` 开头的目录层跳过。"""
    units: list[tuple[str, str, str]] = []
    bad: list[str] = []
    stale_tmp: list[str] = []
    if not root.is_dir():
        return units, [f"事实层根不存在：{root}"], stale_tmp
    now = time.time()
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError as e:
            bad.append(f"目录读不了 {d}：{e}")
            continue
        for e in entries:
            p = Path(e.path)
            if e.is_dir(follow_symlinks=False):
                if p.name.startswith("_"):
                    continue                     # `_state` / `_stage` 等台账/中转目录
                stack.append(p)
            elif p.name.endswith(".parquet.tmp"):
                age = now - p.stat().st_mtime
                if age > STALE_TMP_S:
                    stale_tmp.append(f"{p}（{age / 60:.0f} 分钟未改名）")
            elif p.name.endswith(".parquet"):
                r = parse_unit_path(p, root)
                if isinstance(r, str):
                    bad.append(f"{p}：{r}")
                else:
                    units.append(r)
    units.sort()
    return units, bad, stale_tmp


# ---------------------------------------------------------------- F1 目录 / 列契约

def _ast_const(path: Path, name: str):
    """AST 取模块级 `name = <字面量>`（Assign / AnnAssign 都认）；取不到 ⇒ None。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            tgt, val = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            tgt, val = node.target, node.value
        else:
            continue
        if isinstance(tgt, ast.Name) and tgt.id == name:
            try:
                return ast.literal_eval(val)
            except Exception:                                    # noqa: BLE001
                return None
    return None


def ast_lander_contract() -> tuple[dict, dict, list[str]]:
    """AST 解析落地脚本的 `DATASETS`（列/类型字面量）—— **不 import**。"""
    notes: list[str] = []
    cols: dict[str, tuple] = {}
    types: dict[str, tuple] = {}
    try:
        tree = ast.parse(LANDER.read_text(encoding="utf-8"))
    except Exception as e:                                       # noqa: BLE001
        return {}, {}, [f"落地脚本解析失败：{type(e).__name__}: {e}"]
    for node in tree.body:
        # `DATASETS = {...}` 与 `DATASETS: dict[str, dict] = {...}` 两种写法都要认
        # （落地脚本用的是**带注解**那种 —— 只认 `Assign` 会让 F1c 永远 SKIP/红，那是假红）
        if isinstance(node, ast.Assign):
            tgt, val = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            tgt, val = node.target, node.value
        else:
            continue
        if not (isinstance(tgt, ast.Name) and tgt.id == "DATASETS"):
            continue
        if not isinstance(val, ast.Dict):
            notes.append("DATASETS 不是字面量 dict ⇒ 无法对拍")
            break
        node_value = val
        for k, v in zip(node_value.keys, node_value.values):
            if not isinstance(k, ast.Constant) or not isinstance(k.value, str):
                continue
            ds = k.value
            if not isinstance(v, ast.Dict):
                continue
            for kk, vv in zip(v.keys, v.values):
                if not (isinstance(kk, ast.Constant) and kk.value in ("cols", "types")):
                    continue
                try:
                    vals = ast.literal_eval(vv)
                except Exception:                                # noqa: BLE001
                    notes.append(f"{ds}.{kk.value} 不是字面量 ⇒ 无法对拍")
                    continue
                (cols if kk.value == "cols" else types)[ds] = tuple(vals)
    return cols, types, notes


def f1_contract(root: Path, units: list[tuple], bad_paths: list[str],
                stale_tmp: list[str], opts: dict, rep: Report) -> None:
    # —— F1a 路径形态
    if bad_paths:
        rep.add("F1a", "路径形态", "FAIL",
                f"{len(bad_paths)} 处违规：{bad_paths[:4]}"
                + (f"；另 {len(bad_paths) - 4} 处见 --json" if len(bad_paths) > 4 else ""))
    elif stale_tmp:
        rep.add("F1a", "路径形态", "FAIL",
                f"陈旧 `.parquet.tmp` 残留 {len(stale_tmp)} 个（原子写没走 os.replace 的信号）："
                f"{stale_tmp[:3]}")
    else:
        rep.add("F1a", "路径形态", "PASS", f"{len(units)} 个单元路径全部合法")

    # —— F1c 契约漂移（先跑：契约本身错的话 F1b 的结论没意义）
    lcols, ltypes, notes = ast_lander_contract()
    drift = []
    if not lcols:
        drift = notes or ["落地脚本里找不到 DATASETS 字面量"]
    else:
        if set(lcols) != set(DATASETS):
            drift.append(f"数据集集合不同：判据 {sorted(DATASETS)} vs 落地 {sorted(lcols)}")
        for ds in sorted(set(lcols) & set(DATASETS)):
            if tuple(lcols[ds]) != tuple(COLS[ds]):
                drift.append(f"{ds} 列不同：判据 {COLS[ds]} vs 落地 {tuple(lcols[ds])}")
            if ds in ltypes:
                unmapped = [t for t in TYPES[ds] if t not in ARROW_TO_DUCK]
                if unmapped:
                    notes.append(f"{ds} 判据侧类型 {unmapped} 没有 Arrow→DuckDB 映射 ⇒ 无法对拍")
                    continue
                want_duck = tuple(ARROW_TO_DUCK[t] for t in TYPES[ds])
                if tuple(ltypes[ds]) != want_duck:
                    drift.append(f"{ds} 类型不同：判据 {want_duck} vs 落地 {tuple(ltypes[ds])}")
    if notes:
        drift.extend(notes)
    # —— FREQS 三方对拍（判据 / 落地脚本 / 产线正本 `加密日更.DEFAULT_FREQS`）——
    # 为什么要三方：`<freq>` 集合是**判据字段**，且踩过 `1M` 与 `1m` 在 Windows 上同名目录的坑
    # （落地脚本一度用 `tuple(BINANCE_INTERVALS)`（15 档）⇒ verify 把 1m 扫两遍、单元数 22,949→25,441）。
    lf = _ast_const(LANDER, "FREQS")
    pf = _ast_const(ROOT / "scripts" / "v2" / "落地" / "加密日更.py", "DEFAULT_FREQS")
    if lf is None:
        drift.append("落地脚本里找不到 FREQS 字面量（无法核 <freq> 契约）")
    elif tuple(lf) != tuple(FREQS):
        drift.append(f"FREQS 判据 {FREQS} vs 落地 {tuple(lf)}")
    if pf is None:
        drift.append("产线 `加密日更.DEFAULT_FREQS` 解析不到（无法核正本一致性）")
    elif tuple(pf) != tuple(FREQS):
        drift.append(f"FREQS 判据 {FREQS} vs 产线正本 {tuple(pf)}")
    rep.add("F1c", "契约漂移（判据↔落地）", "FAIL" if drift else "PASS",
            ("；".join(drift))[:400] if drift
            else f"{len(DATASETS)} 张表的列/类型在判据与落地脚本之间逐列相等（AST 对拍，不 import）")

    # —— F1b 列契约（抽样读 parquet schema）
    if not units:
        rep.add("F1b", "列契约", "SKIP", "没有单元可验")
        return
    n = len(units) if opts.get("full") else min(len(units), SAMPLE_SCHEMA)
    step = max(1, len(units) // max(1, n))
    picked = units[::step][:n]
    bad = []
    import pyarrow.parquet as pq
    for ds, fq, day in picked:
        p = unit_file(root, ds, fq, day)
        try:
            sch = pq.ParquetFile(str(p)).schema_arrow
        except Exception as e:                                   # noqa: BLE001
            bad.append(f"{ds}/{fq or '-'}/{day}: 打不开 {type(e).__name__}: {e}")
            continue
        names = tuple(sch.names)
        tys = tuple(str(t) for t in sch.types)
        if names != COLS[ds]:
            bad.append(f"{ds}/{fq or '-'}/{day}: 列名/列序 {names} ≠ 契约 {COLS[ds]}")
        elif tys != TYPES[ds]:
            bad.append(f"{ds}/{fq or '-'}/{day}: 列类型 {tys} ≠ 契约 {TYPES[ds]}")
    rep.add("F1b", "列契约", "FAIL" if bad else "PASS",
            f"{len(bad)}/{len(picked)} 不符：{bad[:3]}" if bad
            else f"抽验 {len(picked)}/{len(units)} 列名+类型+列序逐列相符"
                 f"（--full 全量，共 {len(units)}）")


def unit_file(root: Path, ds: str, fq: str, day: str) -> Path:
    base = root / ds / (fq if FREQ_LAYER[ds] else "")
    return base / day[:7] / f"{day}.parquet"


def unit_meta(root: Path, ds: str, fq: str, day: str) -> Path:
    base = root / ds / (fq if FREQ_LAYER[ds] else "")
    return base / day[:7] / f"{day}_meta.json"


# ---------------------------------------------------------------- F2 天数连续

def heartbeat_state() -> dict:
    try:
        doc = json.loads(RUNNING_PATH.read_text(encoding="utf-8"))
        ts = datetime.strptime(str(doc.get("updated_at")), "%Y-%m-%d %H:%M:%S")
        age = int((datetime.now() - ts).total_seconds())
        return {"active": age <= HEARTBEAT_STALE_S, "age_s": age, "doc": doc}
    except Exception:                                            # noqa: BLE001
        return {"active": False, "age_s": -1, "doc": None}


def f2_continuity(units: list[tuple], opts: dict, rep: Report, hb: dict | None = None) -> None:
    """`hb` = 心跳状态覆盖（夹具自检传 `{"active": False}` ⇒ **与生产台账解耦**）。

    🔴 为什么必须能注入（2026-10-28 实测）：F0 的夹具负例原先读的是**真实的**
    `_state\\加密事实层_填充中.json` —— 填充在跑时心跳是新鲜的，于是"期望有、事实层缺"
    那个夹具被判成 WARN（"填充中"）而不是 FAIL ⇒ **F0 自己在生产忙碌时段失灵**。
    判据的负例必须与外部状态无关。
    """
    try:
        doc = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        doc = None
    if not doc or not isinstance(doc.get("groups"), list):
        rep.add("F2", "天数连续", "FAIL",
                f"期望清单缺失/不可解析（{INVENTORY_PATH.name}）⇒ 天数连续**无法判定**，"
                f"按 fail-closed 判红；重新定版：跑 `加密事实层.py` 的定版动作（plan）")
        return
    have: dict[tuple[str, str], set] = {}
    for ds, fq, day in units:
        have.setdefault((ds, fq), set()).add(day)
    hb = heartbeat_state() if hb is None else hb
    missing: list[tuple] = []
    stray: list[tuple] = []
    n_expect = 0
    for g in doc["groups"]:
        key = (g.get("dataset"), g.get("freq") or "")
        exp = set(g.get("expected_days") or [])
        n_expect += len(exp)
        got = have.get(key, set())
        miss = sorted(exp - got)
        extra = sorted(got - exp)
        if miss:
            missing.append((key, miss))
        if extra:
            stray.append((key, extra))
    tot_missing = sum(len(m) for _k, m in missing)
    tot_stray = sum(len(m) for _k, m in stray)
    ver = doc.get("version") or "?"
    if tot_missing:
        msg = "；".join(f"{k[0]}/{k[1] or '-'} 缺 {len(m)} 天(如 {m[0]})" for k, m in missing[:4])
        if hb["active"]:
            rep.add("F2", "天数连续", "WARN",
                    f"**填充进行中**（心跳 {hb['age_s']}s 前，pid={hb['doc'].get('pid')}，"
                    f"done={hb['doc'].get('done')}%）：期望 {n_expect} 天，缺 {tot_missing} —— {msg}")
        else:
            rep.add("F2", "天数连续", "FAIL",
                    f"期望 {n_expect} 天（清单 {ver}），缺 {tot_missing} 个单元（心跳不新鲜："
                    f"{hb['age_s']}s）：{msg}")
    else:
        rep.add("F2", "天数连续", "PASS",
                f"期望集合 {n_expect} 天（清单 {ver}）全部有文件"
                + (f"；另有 partial 日 {sum(len(g.get('partial_days') or []) for g in doc['groups'])} "
                   f"个按口径不进期望（raw 侧未收线）" if any(g.get("partial_days") for g in doc["groups"]) else ""))
    if tot_stray:
        rep.add("F2b", "期望集合外的单元", "WARN",
                f"{tot_stray} 个单元不在期望清单里（真新增/清单过期 ⇒ 重跑落地脚本的定版动作）："
                + "；".join(f"{k[0]}/{k[1] or '-'} 多 {len(m)} 天(如 {m[0]})" for k, m in stray[:3]))
    else:
        rep.add("F2b", "期望集合外的单元", "PASS", "没有清单外的多余单元")


# ---------------------------------------------------------------- F3 / F4

def f3_meta(units: list[tuple], opts: dict, rep: Report, root: Path) -> None:
    miss, bad, reb, cover_bad = [], [], [], []
    docs: dict[tuple, dict] = {}
    for ds, fq, day in units:
        mp = unit_meta(root, ds, fq, day)
        if not mp.exists():
            miss.append(f"{ds}/{fq or '-'}/{day}")
            continue
        try:
            doc = json.loads(mp.read_text(encoding="utf-8"))
        except Exception as e:                                   # noqa: BLE001
            bad.append(f"{ds}/{fq or '-'}/{day}: JSON 解析失败 {e}")
            continue
        docs[(ds, fq, day)] = doc
        lack = [k for k in META_KEYS if k not in doc]
        if lack:
            bad.append(f"{ds}/{fq or '-'}/{day}: 缺键 {lack}")
            continue
        if doc.get("source_kind") not in SOURCE_KINDS:
            bad.append(f"{ds}/{fq or '-'}/{day}: source_kind 非法 {doc.get('source_kind')!r}")
        if not isinstance(doc.get("rows"), int):
            bad.append(f"{ds}/{fq or '-'}/{day}: rows 非整数")
        if not isinstance(doc.get("rebuildable"), bool):
            bad.append(f"{ds}/{fq or '-'}/{day}: rebuildable 非布尔")
        elif doc["rebuildable"] != (doc.get("source_kind") == "raw"):
            reb.append(f"{ds}/{fq or '-'}/{day}: source_kind={doc.get('source_kind')} 但 "
                       f"rebuildable={doc['rebuildable']}")
        if not str(doc.get("tool_version") or "").strip():
            bad.append(f"{ds}/{fq or '-'}/{day}: tool_version 空")
        try:
            datetime.strptime(str(doc.get("generated_at")), "%Y-%m-%d %H:%M:%S")
        except Exception:                                        # noqa: BLE001
            bad.append(f"{ds}/{fq or '-'}/{day}: generated_at 不可解析 {doc.get('generated_at')!r}")
        cov = doc.get("cover")
        if not (isinstance(cov, dict) and cov.get("start") and cov.get("end")):
            bad.append(f"{ds}/{fq or '-'}/{day}: cover 缺 start/end")
        elif str(cov["start"])[:10] != day or str(cov["end"])[:10] != day:
            cover_bad.append(f"{ds}/{fq or '-'}/{day}: cover {cov['start']}~{cov['end']} "
                             f"跨出该日（过滤条件可能有错）")
    if miss:
        rep.add("F3a", "_meta 齐备", "FAIL",
                f"缺 `<日期>_meta.json` {len(miss)} 个：{miss[:5]}")
    elif bad or reb:
        rep.add("F3a", "_meta 齐备", "FAIL",
                f"{len(bad) + len(reb)} 个非法：{(bad + reb)[:4]}")
    else:
        rep.add("F3a", "_meta 齐备", "PASS",
                f"{len(units)} 个 `_meta` 8 键齐 / rebuildable 与 source_kind 一致 / "
                f"cover 不跨日")
    if cover_bad:
        rep.add("F3b", "cover 落在该日之内", "FAIL", f"{len(cover_bad)} 个：{cover_bad[:4]}")

    # 行数：meta.rows vs parquet footer
    n = len(units) if opts.get("full") else min(len(units), SAMPLE_SCHEMA)
    step = max(1, len(units) // max(1, n))
    picked = units[::step][:n]
    bad_rows = []
    import pyarrow.parquet as pq
    for ds, fq, day in picked:
        doc = docs.get((ds, fq, day))
        if doc is None or not isinstance(doc.get("rows"), int):
            continue
        try:
            got = int(pq.ParquetFile(str(unit_file(root, ds, fq, day))).metadata.num_rows)
        except Exception as e:                                   # noqa: BLE001
            bad_rows.append(f"{ds}/{fq or '-'}/{day}: 打不开 {type(e).__name__}: {e}")
            continue
        if got != doc["rows"]:
            bad_rows.append(f"{ds}/{fq or '-'}/{day}: meta {doc['rows']} 行 ≠ 文件 {got} 行")
    rep.add("F3c", "_meta 行数 == 文件行数", "FAIL" if bad_rows else "PASS",
            f"{len(bad_rows)}/{len(picked)} 不符：{bad_rows[:4]}" if bad_rows
            else f"抽验 {len(picked)}/{len(units)} 一致（--full 全量）")


def f4_fingerprint(units: list[tuple], opts: dict, rep: Report, root: Path) -> None:
    if not units:
        rep.add("F4", "指纹可复算", "SKIP", "没有单元可验")
        return
    n = len(units) if opts.get("full") else min(len(units), SAMPLE_SHA)
    step = max(1, len(units) // max(1, n))
    picked = units[::step][:n]
    bad = []
    for ds, fq, day in picked:
        mp = unit_meta(root, ds, fq, day)
        try:
            want = str(json.loads(mp.read_text(encoding="utf-8")).get("sha256") or "")
        except Exception:                                        # noqa: BLE001
            bad.append(f"{ds}/{fq or '-'}/{day}: 读不到 meta.sha256")
            continue
        try:
            got = sha256_file(unit_file(root, ds, fq, day))
        except Exception as e:                                   # noqa: BLE001
            bad.append(f"{ds}/{fq or '-'}/{day}: 读文件失败 {type(e).__name__}: {e}")
            continue
        if want != got:
            bad.append(f"{ds}/{fq or '-'}/{day}: meta {want[:12]}… ≠ 实算 {got[:12]}…")
    rep.add("F4", "指纹可复算", "FAIL" if bad else "PASS",
            f"{len(bad)}/{len(picked)} 不符：{bad[:4]}" if bad
            else f"抽验 {len(picked)}/{len(units)} sha256 与 `_meta` 一致（--full 全量）")


# ---------------------------------------------------------------- F5 raw↔库差异的决定可核

#: 合并写判词里的两个机器可核的数（`加密事实层.py` 的 legacy 形态，2026-10-29 B10 之后写的单元）。
#: 🔴 为什么要有文本兜底（DEF-20261111-16）：结构化字段是 2026-11-11 才加的，**历史单元没有**
#: （42 个受影响单元全部落在历史里），而事实层在 D 盘、不许为了"让判据好写"去重写历史 `_meta`。
#: 兜底解析的是**写入方自己当时算出来的两个实数**（不是猜），解析不出 ⇒ 仍判红（fail-closed）。
_F5_KEEP_RE = re.compile(r"保留的\s*([\d,]+)\s*行")
_F5_ADD_RE = re.compile(r"本次只新增\s*([\d,]+)\s*行")


def f5_expected_rows(md: dict, lake_rows: int) -> tuple[int, str]:
    """合并写/零量裁剪单元的**期望行数**（DEF-20261111-16；**不是放宽成区间**）。

    优先级（前一层拿不到才看下一层）：
      ① 结构化字段 `rows_baseline` + `rows_added` —— 2026-11-11 起的写入；
      ② 旧判词文本「保留的 N 行」+「本次只新增 M 行」—— 历史单元（数都是写入方算好的实数）；
      ③ 都没有 ⇒ 期望 = 账本 `lake_rows`（**与改前逐字同义的严格等式**）。
    返回 `(期望行数, 证据来源)`；证据来源要打在判词里，让人一眼看出这条是按什么核的。
    """
    b, a = md.get("rows_baseline"), md.get("rows_added")
    if isinstance(b, int) and isinstance(a, int):
        return b + a, "结构化字段 rows_baseline+rows_added"
    txt = str(md.get("source_detail") or "")
    m1, m2 = _F5_KEEP_RE.search(txt), _F5_ADD_RE.search(txt)
    if m1 and m2:
        return (int(m1.group(1).replace(",", "")) + int(m2.group(1).replace(",", "")),
                "判词文本（保留的 + 本次只新增）")
    return int(lake_rows), "账本 lake_rows（无合并写证据 ⇒ 严格等式）"


def f5_raw_short(root: Path, units: list[tuple], rep: Report) -> None:
    """**F5**：`source_conflicts.json` 里每条差异的**决定**必须能在事实层里核出来。

    为什么单列一条（Lead 2026-10-28 批）："raw 与库不一致时保留基线"是个**决定**，
    决定写进账本不算判据 —— 判据要能回答"这一天现在到底是 raw 版还是基线版、行数对不对"。
    只核**离线可核的部分**（不重跑回放）：
      · `raw_short` ⇒ 事实层必须 `source_kind == lake_baseline`（**不许**被 raw 覆盖），
        且 `rows == 账本 lake_rows`；单元不存在 ⇒ FAIL（决定没落地）；
      · `raw_fuller` / `raw_only` ⇒ 必须 `source_kind == raw`，`rows == 账本 raw_rows`；
      · 账本缺失 ⇒ SKIP 并明说"差异口径本次未核"。
    ⚠️ 账本 `raw_rows` 是回放当时读数，离线复算要几小时 ⇒ 这里核"落在正确一侧 + 行数与账本自洽"；
    `raw_rows` 与旧库实测的交叉核对在 `加密事实层.py --verify --against-lake` 的 V7（含全量实测）。
    """
    try:
        doc = json.loads(CONFLICT_PATH.read_text(encoding="utf-8"))
        items = doc.get("items") or []
    except Exception:                                            # noqa: BLE001
        rep.add("F5", "raw_short 决定可核", "SKIP",
                f"没有差异账本（{CONFLICT_PATH.name}）⇒ 差异口径本次未核")
        return
    if not items:
        rep.add("F5", "raw_short 决定可核", "PASS", "差异账本为空（无 raw↔库差异需裁定）")
        return
    have = {(ds, fq, d) for ds, fq, d in units}
    bad, n = [], 0
    n_merged = 0        # 按「保留旧行 + 本批新增」算术核过的单元数（DEF-20261111-16）
    kinds: dict[str, int] = {}
    for it in items:
        ds, fq, d, kind = it.get("dataset"), it.get("freq") or "", it.get("day"), it.get("kind")
        n += 1
        kinds[str(kind)] = kinds.get(str(kind), 0) + 1
        if (ds, fq, d) not in have:
            bad.append(f"{ds}/{fq or '-'}/{d}: 账本有差异、事实层**没有这个单元**")
            continue
        try:
            md = json.loads(unit_meta(root, ds, fq, d).read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            bad.append(f"{ds}/{fq or '-'}/{d}: 读不到 _meta")
            continue
        if kind in ("raw_short", "raw_half_shard"):
            # 半截分片（2026-10-29）/ 缺口（raw_short）：有基线 ⇒ 必须是**基线版**；
            # 无基线（旧库本来没这个单元）⇒ raw 版。两种都不许"半截还标更全"。
            #
            # 🔴 期望行数（DEF-20261111-16）：改前一律 `rows == 账本 lake_rows`，而**合并写**
            #    （`--symbols` 分批回填，B10 后整单元降级 `lake_baseline`）让文件 = 保留旧行 + 本批新增、
            #    **零量裁剪**（退市标的三根假 bar）让文件 = 旧库 - 3 ⇒ 两者都必然对不上账本，
            #    实测 42 条**假阳性**（27 + 15）。现在按"有据可查的实数"核：
            #    期望 = 保留旧行 + 本批新增（结构化字段优先、历史单元解析判词），无证据则仍按账本严格比。
            #    **不是区间**：算术不符/证据缺失照样红；真漂移（少几行）也会红。
            if int(it.get("lake_rows") or 0) > 0:
                _sk = "lake_baseline"
                _want, _how = f5_expected_rows(md, int(it.get("lake_rows") or 0))
            else:
                _sk, _want, _how = "raw", int(it.get("raw_rows") or 0), "账本 raw_rows（无基线）"
            if md.get("source_kind") != _sk:
                bad.append(f"{ds}/{fq or '-'}/{d}: {kind} 应为 {_sk} 实际 "
                           f"{md.get('source_kind')}")
            elif int(md.get("rows") or -1) != _want:
                bad.append(f"{ds}/{fq or '-'}/{d}: 事实层 {md.get('rows')} 行 ≠ 期望 {_want} 行"
                           f"（{_how}；账本 lake_rows={it.get('lake_rows')}, "
                           f"raw_rows={it.get('raw_rows')}）")
            elif _want != int(it.get("lake_rows") or 0):
                n_merged += 1
        elif kind in ("raw_fuller", "raw_only"):
            # 🔴 DEF-20261111-91（2026-11-12）：与 raw_short 同构 —— **归档通道的合并写**
            #    （`加密归档源.sync_funding_fact` → `加密事实层.archive_fact_merge`）也让
            #    文件 = 保留旧行 + 本次新增，而账本 `raw_rows` 是**回放当时**的读数 ⇒ 严格
            #    等式必然假红（实测：4 只退市/清算标的的 690 行回填后，19 个 raw 单元
            #    的 raw_rows 都比文件少 9 行/日）。期望值口径与 raw_short 完全一致：
            #    `f5_expected_rows(md, raw_rows)`（结构化字段优先 → 判词文本兜底 →
            #    都没有仍严格等于 raw_rows），**不是放宽成区间**。
            _rw = int(it.get("raw_rows") or 0)
            _want2, _how2 = f5_expected_rows(md, _rw)
            if md.get("source_kind") != "raw":
                bad.append(f"{ds}/{fq or '-'}/{d}: {kind} 却 source_kind="
                           f"{md.get('source_kind')}（应写 raw 版）")
            elif int(md.get("rows") or -1) != _want2:
                bad.append(f"{ds}/{fq or '-'}/{d}: 事实层 {md.get('rows')} 行 ≠ 期望 {_want2} 行"
                           f"（{_how2}；账本 raw_rows={_rw}）")
            elif _want2 != _rw:
                n_merged += 1
        else:
            bad.append(f"{ds}/{fq or '-'}/{d}: 未知 kind {kind!r}")
    rep.add("F5", "raw_short 决定可核", "FAIL" if bad else "PASS",
            f"{len(bad)}/{n} 条对不上：{bad[:4]}" if bad
            else f"{n} 条差异逐条核过（{kinds}）：raw_short/raw_half_shard 均基线版且行数与"
                 f"「账本 / 合并写算术」一致（{n_merged} 条按合并写·零量裁剪实数核过），"
                 f"raw_fuller/raw_only 均 raw 版（含归档通道合并写，同上算术）")


def f7_raw_fuller_complete(root: Path, rep: Report) -> None:
    """**F7**：`raw_fuller`（"raw 比旧库更全"）必须带**完整性证据**（Lead 2026-10-29 批）。

    为什么必须有它：`raw_fuller` 原来拿**总行数**比大小 —— 一个只回放出 198/528 只标的的单元
    照样能超过旧库（实测 15m/2026-10-21：19,008 > 9,266），于是被判"更全"、`rebuildable=true`，
    并**替换掉了**旧库里另外 96 只标的的数据（A1b 那 69,387 行的绝大头）。
    "多出"如果建立在"缺了别人"之上，那个"多"是假的。

    判据：账本里每条 `raw_fuller` 必须带 `planned`/`served` 且 `planned == served`；
    **缺这两个数**（= 修复前产出的条目）同样判红 —— 断言"更全"却不给证据，本身就不合格。
    """
    try:
        items = json.loads(CONFLICT_PATH.read_text(encoding="utf-8")).get("items") or []
    except Exception:                                            # noqa: BLE001
        rep.add("F7", "raw_fuller 必须有完整性证据", "PASS", "差异账本不存在/为空（无 raw_fuller）")
        return
    full = [it for it in items if it.get("kind") == "raw_fuller"]
    if not full:
        rep.add("F7", "raw_fuller 必须有完整性证据", "PASS", "账本里没有 raw_fuller 条目")
        return
    no_proof, half = [], []
    for it in full:
        tag = f"{it.get('dataset')}/{it.get('freq') or '-'}/{it.get('day')}"
        pl, sv = it.get("planned"), it.get("served")
        if pl is None or sv is None:
            no_proof.append(tag)
        elif int(sv) < int(pl):
            half.append(f"{tag}({sv}/{pl})")
    bad = no_proof + half
    rep.add("F7", "raw_fuller 必须有完整性证据", "FAIL" if bad else "PASS",
            (f"{len(bad)} 条不合格：缺 planned/served {len(no_proof)} 条（修复前的条目 ⇒ 需重做该单元）"
             f"、实际不完整 {len(half)} 条 —— {bad[:3]}") if bad
            else f"{len(full)} 条 raw_fuller 全部带 planned==served 证据")


def f8_raw_not_less_than_lake(root: Path, rep: Report) -> None:
    """**F8**：「raw 单元不许比旧库少」（Lead 2026-10-29 批，A1 的底线）。

    口径：`source_kind=raw` 且**旧库有该单元**的，`rows >= 旧库该单元行数`。
    为什么：`raw` 版的唯一正当理由就是"比基线更全或一样全"；少一行都是"用更少的数据覆盖更多"，
    会把旧库独有的标的/bar 静默吃掉（正是 A1b 那 69,387 行）。
    数据源 = 期望清单 `_state\加密事实层_期望清单.json` 的 `lake_rows_by_day`（离线，不连库）；
    该字段缺失 ⇒ **FAIL**（判据无法成立 ≠ 通过；重跑 `加密事实层.py --plan` 生成）。
    """
    inv = None
    for cand in (ROOT / "_state" / "加密事实层_期望清单.json",   # 盘符唯一来源 = 路径.py（门禁 D1）
                 root.parent / "_state" / "加密事实层_期望清单.json"):
        try:
            inv = json.loads(cand.read_text(encoding="utf-8"))
            break
        except Exception:                                        # noqa: BLE001
            continue
    if inv is None or not any("lake_rows_by_day" in g for g in inv.get("groups", [])):
        rep.add("F8", "raw 单元不许比旧库少", "FAIL",
                "期望清单没有 `lake_rows_by_day`（判据无法成立）⇒ 重跑 "
                "`加密事实层.py --plan` 生成")
        return
    short, checked = [], 0
    for g in inv.get("groups", []):
        ds, fq = g.get("dataset"), g.get("freq") or ""
        for day, lake_n in (g.get("lake_rows_by_day") or {}).items():
            mp = unit_meta(root, ds, fq, day)
            if not mp.exists():
                continue
            try:
                md = json.loads(mp.read_bytes().decode("utf-8"))
            except Exception:                                    # noqa: BLE001
                continue
            if md.get("source_kind") != "raw":
                continue
            checked += 1
            if int(md.get("rows") or 0) < int(lake_n):
                short.append(f"{ds}/{fq or '-'}/{day}:{md.get('rows')}<{lake_n}")
    rep.add("F8", "raw 单元不许比旧库少", "FAIL" if short else "PASS",
            f"{len(short)} 个 raw 单元比旧库少（= 用更少的数据覆盖更多）：{short[:4]}" if short
            else f"{checked} 个 raw 单元逐个 ≥ 旧库同单元行数")


# ---------------------------------------------------------------- F6 上界预筛的取值契约

#: 每个 <表,档> 一天的**物理最大**行数（判据自己的一份，不与落地脚本共享；对拍才算数）
#: kline = 86400000 // 该档的毫秒跨度（1m→1440、4h→6、1d→1 …）；
#: funding = 24（结算点物理上限，8h=3）；统计族 period=1h = 24、period=5m = 288。
UPPER_BOUND_CONTRACT = {
    "kline": {"1m": 1440, "5m": 288, "15m": 96, "30m": 48, "1h": 24, "4h": 6, "8h": 3, "1d": 1},
    "funding": 24,
    "stats_1h": 24,
    "stats_5m": 288,
}


def f6_upper_bound(root: Path, rep: Report) -> None:
    """**F6**：上界预筛取值必须 == **物理最大**（Lead 2026-10-28 批：调小 = 禁止，要能被判据抓住）。

    为什么必须有这条：上界是"跳过某日、不解析"的**唯一依据**。上界取小了 ⇒ 会跳过 `raw`
    本来能赢的日子 ⇒ 该日被错误钉在"保留基线"，而**账本上看起来一切正常**（记的是一条
    合法的 raw_short）。这条把"注释里的禁止"变成能红的断言。

    做法：落地脚本 `--emit-day-source` 会把上界取值落成 `_state` 下的 `upper_bound.json`
    （由**生产用的同一个函数**算出）；判据拿它跟自己的 `UPPER_BOUND_CONTRACT`
    （从 interval 跨度独立推的物理最大）逐档对拍。该文件缺失 ⇒ **FAIL**（判据无法成立 ≠ 通过）。
    """
    p = root / "_state" / "upper_bound.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                       # noqa: BLE001
        rep.add("F6", "上界预筛取值 == 物理最大", "FAIL",
                f"读不到 {p.name}（{type(e).__name__}）⇒ 上界取值是否合规**无法判定**，"
                f"按 fail-closed 判红；重跑 --emit-day-source 即可生成")
        return
    bad = []
    kl = doc.get("kline") or {}
    for fq, want in UPPER_BOUND_CONTRACT["kline"].items():
        got = kl.get(fq)
        if got is None:
            bad.append(f"kline/{fq} 缺失")
        elif int(got) != int(want):
            bad.append(f"kline/{fq} 上界 {got} ≠ 物理最大 {want}"
                       + ("（**被调小** ⇒ 会把本来能赢的日子误判成放弃）" if int(got) < int(want)
                          else "（被放大）"))
    for k in ("funding", "stats_1h", "stats_5m"):
        want = UPPER_BOUND_CONTRACT[k]
        got = doc.get(k)
        if got is None:
            bad.append(f"{k} 缺失")
        elif int(got) != int(want):
            bad.append(f"{k} 上界 {got} ≠ 物理最大 {want}"
                       + ("（**被调小**）" if int(got) < int(want) else "（被放大）"))
    rep.add("F6", "上界预筛取值 == 物理最大", "FAIL" if bad else "PASS",
            f"{len(bad)} 档不符：{bad[:4]}" if bad
            else "8 个 kline 档 + funding/统计族两档的上界与物理最大逐档相等"
                 "（上界只许取物理最大 ⇒ 不解析某日必须能证明『即使满额也追不上』）")


def f9_day_source_sync(root: Path, rep: Report) -> None:
    """**F9**：`day_source.parquet` 的 `conflict_kind` 必须与 `source_conflicts.json` **逐条相等**。

    为什么必须有它（Lead 2026-10-29 实锤）：`day_source` 是 B1 的**单一真源**，也是下游
    （v2 的 `src_diff`、cutover 的重做范围）的**唯一依据**。它一旦过时，
    **所有基于它的判断全错，而且看不出来**（因为它看上去"就是最新真源"）。
    实测事故：`kline/15m/2026-10-22` 在 conflicts 里是 `raw_half_shard`、在 day_source 里
    还是 `raw_fuller` ⇒ cutover 用它圈重做范围时**漏掉了这个单元**；而 `--verify` 读 conflicts
    说"未解释" ⇒ 两边各说各话。**假绿比红更危险** —— 这条判据就是防这个。

    口径：按 `(dataset, freq, day)` 对齐两份台账的 `kind`（空 = 无差异）；
    任一条不等 / 只在一边出现 ⇒ FAIL 并逐个点名。
    """
    ds_p = root / "_state" / "day_source.parquet"
    if not ds_p.exists():
        rep.add("F9", "day_source 与差异账本逐条同步", "FAIL",
                f"没有 {ds_p.name}（B1 单一真源缺失）⇒ 跑 `加密事实层.py --emit-day-source`")
        return
    import duckdb
    try:
        con = duckdb.connect()
        rows = con.execute(
            f"SELECT dataset, freq, day, coalesce(conflict_kind, '') "
            f"FROM read_parquet('{_q(ds_p)}') "
            # 🔴 排除 `source_never_had`（Lead 2026-10-30）：它不是"差异"，是**事实标注**
            #    （原始层 2026-10-13 才上线 ⇒ 之前的 14,873 个单元"源侧从来没有过"）。
            #    账本里不该有对应条目；把它算进"逐条同步"会让这条判据把正确分类判成漂移。
            f"WHERE coalesce(conflict_kind, '') NOT IN ("
            f"'source_never_had', 'source_skipped')").fetchall()
        con.close()
    except Exception as e:                                       # noqa: BLE001
        rep.add("F9", "day_source 与差异账本逐条同步", "FAIL",
                f"读 day_source 失败（{type(e).__name__}）⇒ 判据无法成立")
        return
    #  是  的**再分类**（账本里仍是 raw_short）⇒ 比较前归一。
    # 不归一会把 5,858 条正确的再分类判成"台账漂移"（2026-10-30 实测）。
    _nz = lambda k: "raw_short" if k == "source_window_expired" else k
    a = {(r[0], r[1] or "", str(r[2])): _nz(str(r[3] or "")) for r in rows}
    try:
        items = json.loads(CONFLICT_PATH.read_text(encoding="utf-8")).get("items") or []
    except Exception:                                            # noqa: BLE001
        items = []
    b = {(i.get("dataset"), i.get("freq") or "", i.get("day")): str(i.get("kind") or "")
         for i in items}
    bad = []
    # 🔴 「账本没有该单元」= **无差异**（空串），不是缺台账 —— 只有 day_source 漏了
    #    「账本里确实有差异」的单元才算不同步（2026-10-29 首版把这两种混了，误报 16,790 条）。
    for k in sorted(set(a) | set(b)):
        ka, kb = a.get(k, ""), b.get(k, "")
        if k not in a:
            bad.append(f"{k[0]}/{k[1] or '-'}/{k[2]}: day_source 缺该单元、账本有 {kb}")
        elif ka != kb:
            bad.append(f"{k[0]}/{k[1] or '-'}/{k[2]}: day_source={ka or '(空)'} vs "
                       f"账本={kb or '(空)'}")
    n_kind = sum(1 for v in a.values() if v)
    rep.add("F9", "day_source 与差异账本逐条同步", "FAIL" if bad else "PASS",
            f"{len(bad)} 条不同步：{bad[:3]}" if bad
            else f"{len(a)} 个单元逐条相等（有差异 {n_kind} 条 / 无差异 {len(a) - n_kind} 条）")


def f10_symbol_gap_declared(root: Path, rep: Report) -> None:
    """**F10**：`raw_fuller` 的**标的级缺口**必须申报且可复核（Lead 2026-10-29 方案 B 的配套判据）。

    为什么必须有它：`planned == served` 只证"计划中的 ident 都出数"，**不证"旧库的标的都在"**
    —— 分片不可用的 ident 压根进不了 `planned`（"不是证据不够，是分母错了"）。
    方案 B 允许「raw 明显更全、只差个别标的」的单元保留 `raw_fuller`（例如冻结日旧库只入 7 只、
    raw 有 247 只），但**必须把缺的那几只申报出来并留下可复核的证据**，否则两年后没人能验。

    判据（逐条 `raw_fuller`）：
      a) 必须有 `minus_symbols`（整数；0 表示"不缺"）；
      b) `minus_symbols > 0` ⇒ `gap_reason` 必须是非空数组，每项
         `{symbol, reason, evidence}`，`reason ∈ {no_shard, partial, no_cover}`（枚举，不许人话）；
      c) `evidence` 必须是**现场存在**的路径（分片 `.meta`；`no_shard` 用通配前缀也可）——
         证据不存在 = 归因不成立 ⇒ 红；
      d) 冻结日（`_state\加密事实层_基线冻结.json` 的 `frozen_from` 起）上的缺口
         必须标 `lake_frozen_day = true`（否则后人会以为旧库坏了，其实是**我们主动冻结**）。
    """
    try:
        items = json.loads(CONFLICT_PATH.read_text(encoding="utf-8")).get("items") or []
    except Exception:                                            # noqa: BLE001
        rep.add("F10", "raw_fuller 缺口申报可复核", "PASS", "差异账本不存在/为空（无 raw_fuller）")
        return
    frozen_from = "2026-10-27"
    try:
        frozen_from = str(json.loads(
            (ROOT / "_state" / "加密事实层_基线冻结.json")        # 盘符唯一来源 = 路径.py（门禁 D1）
            .read_text(encoding="utf-8")).get("frozen_from") or frozen_from)
    except Exception:                                            # noqa: BLE001
        pass
    full = [it for it in items if it.get("kind") == "raw_fuller"]
    if not full:
        rep.add("F10", "raw_fuller 缺口申报可复核", "PASS", "账本里没有 raw_fuller 条目")
        return
    OK_REASONS = {"no_shard", "partial", "no_cover"}
    bad, n_gap = [], 0
    for it in full:
        tag = f"{it.get('dataset')}/{it.get('freq') or '-'}/{it.get('day')}"
        n = it.get("minus_symbols")
        if n is None:
            bad.append(f"{tag}: 未申报 minus_symbols")
            continue
        if int(n) == 0:
            continue
        n_gap += 1
        gr = it.get("gap_reason") or []
        if not isinstance(gr, list) or not gr:
            bad.append(f"{tag}: minus_symbols={n} 但 gap_reason 为空")
            continue
        if len(gr) < int(n):
            bad.append(f"{tag}: 申报缺 {n} 只，gap_reason 只给了 {len(gr)} 条")
            continue
        for g in gr[:200]:
            rs, ev = str(g.get("reason") or ""), str(g.get("evidence") or "")
            if rs not in OK_REASONS:
                bad.append(f"{tag}: {g.get('symbol')} 归因 {rs!r} 不在枚举 {sorted(OK_REASONS)}")
                break
            if not ev:
                bad.append(f"{tag}: {g.get('symbol')} 缺 evidence")
                break
            # 证据必须现场存在（`no_shard` 允许给"通配前缀"表示确实没有）
            if not any(Path(ev).exists() or Path(ev).parent.exists()
                       for _ in (0,)) or (rs != "no_shard" and not Path(ev).exists()):
                bad.append(f"{tag}: {g.get('symbol')} 证据不存在 {ev[:70]}")
                break
        if str(it.get("day") or "") >= frozen_from and not it.get("lake_frozen_day"):
            bad.append(f"{tag}: 冻结日（≥{frozen_from}）的缺口未标 lake_frozen_day")
    rep.add("F10", "raw_fuller 缺口申报可复核", "FAIL" if bad else "PASS",
            f"{len(bad)} 条不合格：{bad[:3]}" if bad
            else f"{len(full)} 条 raw_fuller 全部申报（其中 {n_gap} 条有标的级缺口，"
                 f"归因枚举+证据路径均现场可复核）")


def f11_kind_four_classes(root: Path, rep: Report) -> None:
    """**F11**：`rebuildable=False` 的单元，`conflict_kind` **必须落进四类之一**（空值即红）。

    四类（Lead 2026-10-30 拍板）：
      · `raw_short`         原始层有、但不全（可重取）
      · `raw_half_shard`    半截/partial 分片（可重取）
      · `raw_only`          原始层有、旧库没有
      · `source_never_had`  **源侧从来没有**（原始层 2026-10-13 才上线；`funding` 2019 那批是典型）

    为什么必须有它：`rebuildable=False` + 无原因 = 「我们建不了，但不知道为什么」。
    这种行在账本里**看起来完全正常**（布尔是 False），却让所有基于账本的覆盖率分析失效
    （分不清是半截、无分片、还是历史上就没有）。实测（2026-10-30）：这类行 **14,911 条**，
    其中 14,873 是历史盲区 ⇒ 归到 `source_never_had` 之后，剩下的空值必须为 **0**。
    """
    p = Path(root) / "_state" / "day_source.parquet"
    if not p.exists():
        rep.add("F11", "rebuildable=False 必须归类", "SKIP", f"没有 {p.name}（先 --emit-day-source）")
        return
    # 六类：前三类是**差异**，后三类是**事实标注**（账本里没有对应条目，F9 已排除）
    OK = {"raw_short", "raw_half_shard", "raw_only",
          "source_never_had", "source_skipped", "source_window_expired"}
    try:
        import duckdb
        con = duckdb.connect()
        rows = con.execute(
            f"SELECT dataset, freq, CAST(day AS VARCHAR) d, conflict_kind "
            f"FROM read_parquet('{_q(p)}') WHERE rebuildable = false").fetchall()
        con.close()
    except Exception as ex:                                      # noqa: BLE001
        rep.add("F11", "rebuildable=False 必须归类", "FAIL", f"读 day_source 失败：{str(ex)[:120]}")
        return
    empty = [(r[0], r[1], r[2]) for r in rows if not (r[3] or "").strip()]
    bad = [(r[0], r[1], r[2], r[3]) for r in rows
           if (r[3] or "").strip() and str(r[3]).strip() not in OK]
    msg = f"{len(rows):,} 条 rebuildable=False"
    if empty or bad:
        rep.add("F11", "rebuildable=False 必须归类", "FAIL",
                f"{msg}｜空 kind {len(empty)} 条（例 {empty[:3]}）｜越界 kind {len(bad)} 条（例 {bad[:2]}）")
    else:
        rep.add("F11", "rebuildable=False 必须归类", "PASS", f"{msg}，全部落进六类之一（3 差异 + 3 事实标注）")


# ---------------------------------------------------------------- F0 判据自检（夹具负例）

def _mk_parquet(path: Path, ds: str, day: str, rows: int = 2) -> None:
    """夹具 parquet：**数值一律显式 `::DOUBLE`** —— DuckDB 的 `1.0` 字面量是 DECIMAL，
    不显式转会让夹具自己撞 F1b 的类型契约（本仓踩过：判据假红比不判更坏）。"""
    import duckdb
    path.parent.mkdir(parents=True, exist_ok=True)
    if ds == "kline":
        body = (f"SELECT 'AAA' AS symbol, '5m' AS freq, TIMESTAMP '{day} 00:00:00' AS ts, "
                f"1.0::DOUBLE AS open, 2.0::DOUBLE AS high, 0.5::DOUBLE AS low, "
                f"1.5::DOUBLE AS close, 10.0::DOUBLE AS volume, 15.0::DOUBLE AS quote_volume, "
                f"3::BIGINT AS trades, 4.0::DOUBLE AS taker_buy_volume, "
                f"6.0::DOUBLE AS taker_buy_quote_volume, 'binance' AS source")
    elif ds == "funding":
        body = (f"SELECT 'AAA' AS symbol, TIMESTAMP '{day} 08:00:00' AS funding_time, "
                f"0.0001::DOUBLE AS funding_rate, 1.0::DOUBLE AS mark_price, 'binance' AS source")
    elif ds == "open_interest":
        body = (f"SELECT 'AAA' AS symbol, '1h' AS period, TIMESTAMP '{day} 01:00:00' AS ts, "
                f"1.0::DOUBLE AS sum_open_interest, 2.0::DOUBLE AS sum_open_interest_value, "
                f"'binance' AS source")
    elif ds == "long_short":
        body = (f"SELECT 'AAA' AS symbol, 'global_account' AS kind, '1h' AS period, "
                f"TIMESTAMP '{day} 01:00:00' AS ts, 0.6::DOUBLE AS long_account, "
                f"0.4::DOUBLE AS short_account, 1.5::DOUBLE AS long_short_ratio, "
                f"'binance' AS source")
    elif ds == "metrics_5m":
        body = (f"SELECT 'AAA' AS symbol, '5m' AS period, TIMESTAMP '{day} 00:05:00' AS ts, "
                f"1.0::DOUBLE AS sum_open_interest, 2.0::DOUBLE AS sum_open_interest_value, "
                f"3.0::DOUBLE AS count_toptrader_long_short_ratio, "
                f"4.0::DOUBLE AS sum_toptrader_long_short_ratio, "
                f"5.0::DOUBLE AS count_long_short_ratio, "
                f"6.0::DOUBLE AS sum_taker_long_short_vol_ratio, 'binance-vision' AS source")
    else:
        body = (f"SELECT 'AAA' AS symbol, '1h' AS period, TIMESTAMP '{day} 01:00:00' AS ts, "
                f"1.0::DOUBLE AS buy_vol, 2.0::DOUBLE AS sell_vol, "
                f"0.5::DOUBLE AS buy_sell_ratio, 'binance' AS source")
    con = duckdb.connect()
    con.execute(f"COPY ({body} UNION ALL BY NAME {body}) "
                f"TO '{str(path).replace(chr(39), chr(39) * 2)}' (FORMAT parquet)")
    con.close()
    _ = rows


def _mk_meta(path: Path, day: str, *, kind: str = "lake_baseline", rows: int = 2,
             sha: str | None = None) -> None:
    p = path.with_name(f"{day}.parquet")
    doc = {"source_kind": kind, "source_detail": "fixture",
           "cover": {"start": f"{day} 00:00:00", "end": f"{day} 00:00:00"},
           "rows": rows, "sha256": sha if sha is not None else sha256_file(p),
           "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "rebuildable": kind == "raw", "tool_version": "fixture/1.0"}
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _q(p) -> str:
    """SQL 字符串字面量的路径转义（QC 内部用；与落地脚本的  同义）。"""
    return str(p).replace("'", "''")


def _count_rows(p: Path) -> int:
    """读 parquet footer 拿行数（夹具用；不把文件读进内存）。"""
    try:
        import pyarrow.parquet as pq
        return int(pq.ParquetFile(p).metadata.num_rows)
    except Exception:                                            # noqa: BLE001
        return 0


def _fixture(root: Path) -> dict:
    """造一棵**合规**夹具树 + 一份期望清单；返回注入用的清单 dict。"""
    day = "2026-10-23"
    units = []
    for ds in DATASETS:
        fq = "5m" if ds == "kline" else ""
        units.append((ds, fq, day))
        p = unit_file(root, ds, fq, day)
        _mk_parquet(p, ds, day)
        _mk_meta(unit_meta(root, ds, fq, day), day, kind="lake_baseline")
    # 上界夹具：一份**合规**的 upper_bound.json（与判据自己的契约一致 ⇒ F6 PASS）
    (root / "_state").mkdir(parents=True, exist_ok=True)
    (root / "_state" / "upper_bound.json").write_text(json.dumps({
        "kline": {"1m": 1440, "5m": 288, "15m": 96, "30m": 48, "1h": 24, "4h": 6,
                  "8h": 3, "1d": 1},
        "funding": 24, "stats_1h": 24, "stats_5m": 288,
    }, ensure_ascii=False), encoding="utf-8")
    # day_source 夹具：与上面的差异账本**同步**（一条 raw_short + 其余空）⇒ F9 应 PASS
    import duckdb as _dd
    _con = _dd.connect()
    _con.execute(
        f"COPY (SELECT * FROM (VALUES "
        f"('funding', '', DATE '2026-10-23', 'lake_baseline', false, 'raw_short')"
        f"{''.join([', (%s, %s, DATE %s, %s, %s, %s)' % (repr(ds), repr(fq), repr(day), repr('lake_baseline'), 'false', repr('')) for ds, fq, day in units if ds != 'funding'])}) "
        f"AS t(dataset, freq, day, source_kind, rebuildable, conflict_kind)) "
        f"TO '{_q(root / '_state' / 'day_source.parquet')}' (FORMAT parquet)")
    _con.close()
    # 差异账本夹具：一条 raw_short（funding 那天是基线版 ⇒ F5 应 PASS）
    cpath = root / "_conflicts_fixture.json"
    cpath.write_text(json.dumps({"schema": 1, "policy": "fixture", "items": [
        {"dataset": "funding", "freq": "", "day": day, "kind": "raw_short",
         "raw_rows": 1, "lake_rows": 2, "delta": -1, "detail": "fixture"},
    ]}, ensure_ascii=False), encoding="utf-8")
    # `lake_rows_by_day`：合规值 = 夹具单元的真实行数（F8 会拿它判"raw 不许比旧库少"）
    # 夹具里全部是 `lake_baseline` ⇒ F8 只看 raw 单元，天然 PASS；
    # 负例（`raw_less_than_lake`）会把某个单元改成 raw 且行数更少。
    _nrow = {ds: _count_rows(unit_file(root, ds, fq, day)) for ds, fq, _d in units}
    return {"schema": 1, "version": "fixture",
            "groups": [{"dataset": ds, "freq": fq, "expected_days": [day],
                        "partial_days": [],
                        "lake_rows_by_day": {day: _nrow[ds]}} for ds, fq, _d in units]}


def _run(root: Path, inv: dict, opts: dict) -> Report:
    """把整套 F1~F4 跑在给定根 + 给定期望清单上（夹具/真数据同一套代码）。

    ⚠️ 心跳**恒注入 `{"active": False}`**：夹具的负例不许被"生产正在填充"影响
    （否则填充期间 F0 会假绿 —— 2026-10-28 实测到的真事）。
    """
    global INVENTORY_PATH, CONFLICT_PATH
    old, oldc = INVENTORY_PATH, CONFLICT_PATH
    if inv is not None:
        INVENTORY_PATH = root / "_inventory_fixture.json"
        INVENTORY_PATH.write_text(json.dumps(inv, ensure_ascii=False), encoding="utf-8")
        # 差异账本也要跟着切走：否则夹具会去读**生产**的 source_conflicts.json
        # （2026-10-28 实测：那会让"全绿"夹具莫名其妙红在 F5）
        CONFLICT_PATH = root / "_conflicts_fixture.json"
    try:
        rep = Report(verbose=False)      # 夹具内部逐项不打印（只报每个 case 的 ✓/✗）
        units, bad, stale = scan_units(root)
        f1_contract(root, units, bad, stale, opts, rep)
        f2_continuity(units, opts, rep, hb={"active": False, "age_s": -1, "doc": None})
        f3_meta(units, opts, rep, root)
        f4_fingerprint(units, opts, rep, root)
        f5_raw_short(root, units, rep)
        f6_upper_bound(root, rep)
        f7_raw_fuller_complete(root, rep)
        f8_raw_not_less_than_lake(root, rep)
        f9_day_source_sync(root, rep)
        f10_symbol_gap_declared(root, rep)
        f11_kind_four_classes(root, rep)
        return rep
    finally:
        INVENTORY_PATH, CONFLICT_PATH = old, oldc


def self_test() -> int:
    """F0：**每条判据都必须能红** —— 造一次该红的样本，断言它真的红了。"""
    ok = fail = 0
    base = ROOT / "_tmp" / f"factqc_{os.getpid()}"
    shutil.rmtree(base, ignore_errors=True)

    def case(name: str, mutate, *, expect: dict, inv: dict | None = None) -> None:
        nonlocal ok, fail
        root = base / name.replace(" ", "_").replace("/", "_")
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True, exist_ok=True)
        invdoc = _fixture(root)
        mutate(root)
        rep = _run(root, invdoc if inv is None else inv, {"full": True})
        got = {c["id"]: c["status"] for c in rep.checks}
        bad = [f"{cid} 期望 {want} 实得 {got.get(cid)}" for cid, want in expect.items()
               if got.get(cid) != want]
        if bad:
            fail += 1
            print(f"  ✗ {name}：{'；'.join(bad)}")
        else:
            ok += 1
            print(f"  ✓ {name}")

    day = "2026-10-23"

    def _u(root, ds):
        fq = "5m" if ds == "kline" else ""
        return unit_file(root, ds, fq, day), unit_meta(root, ds, fq, day)

    case("基线与事实层都对 ⇒ 全绿", lambda root: None,
         expect={"F1a": "PASS", "F1b": "PASS", "F1c": "PASS", "F2": "PASS", "F3a": "PASS",
                 "F3c": "PASS", "F4": "PASS"})

    def drop_meta(root):
        _u(root, "funding")[1].unlink()

    case("删一个 _meta ⇒ F3a 红", drop_meta, expect={"F3a": "FAIL", "F2": "PASS"})

    def wrong_rows(root):
        p, m = _u(root, "kline")
        doc = json.loads(m.read_text(encoding="utf-8"))
        doc["rows"] = 999
        m.write_text(json.dumps(doc), encoding="utf-8")

    case("meta.rows 改大 ⇒ F3c 红", wrong_rows, expect={"F3c": "FAIL", "F3a": "PASS"})

    def bad_rebuildable(root):
        p, m = _u(root, "taker_ratio")
        doc = json.loads(m.read_text(encoding="utf-8"))
        doc["rebuildable"] = True          # 基线冒充可重建
        m.write_text(json.dumps(doc), encoding="utf-8")

    case("基线冒称可重建 ⇒ F3a 红", bad_rebuildable, expect={"F3a": "FAIL"})

    def bad_sha(root):
        p, m = _u(root, "long_short")
        # 改**中间**一个字节（不碰尾部 footer）：sha 变，而 footer 仍可读
        # ⇒ 只有 F4 该红；若连 footer 都读不了那是另一种坏（F3c 也会红，属预期叠加）
        raw = bytearray(p.read_bytes())
        mid = len(raw) // 2
        raw[mid] ^= 0xFF
        p.write_bytes(bytes(raw))

    case("文件被改一个字节 ⇒ F4 红", bad_sha, expect={"F4": "FAIL"})

    def bad_path(root):
        import os as _os
        src = root / "kline" / "5m" / "2026-10" / f"{day}.parquet"
        dst = root / "kline" / "2026-10" / f"{day}.parquet"      # kline 丢了 freq 层
        dst.parent.mkdir(parents=True, exist_ok=True)
        _os.replace(src, dst)
        (root / "kline" / "5m" / "2026-10" / f"{day}_meta.json").unlink()

    case("kline 丢 freq 层 ⇒ F1a 红", bad_path, expect={"F1a": "FAIL"})

    def bad_cols(root):
        import duckdb
        p, m = _u(root, "open_interest")
        con = duckdb.connect()
        pq = str(p).replace("'", "''")
        con.execute(f"COPY (SELECT 'AAA' AS symbol, '1h' AS period, "
                    f"TIMESTAMP '{day} 01:00:00' AS ts, '1.0' AS sum_open_interest, "
                    f"2.0::DOUBLE AS sum_open_interest_value, 'binance' AS source) TO '{pq}' "
                    f"(FORMAT parquet)")     # sum_open_interest 变成 VARCHAR
        con.close()
        _mk_meta(m, day, rows=1)

    case("列类型被改 ⇒ F1b 红", bad_cols, expect={"F1b": "FAIL"})

    def drop_unit(root):
        _u(root, "long_short")[0].unlink()
        _u(root, "long_short")[1].unlink()

    case("期望有、事实层缺 ⇒ F2 红（心跳不新鲜）", drop_unit, expect={"F2": "FAIL"})

    def over_claim(root):
        # 夹具清单里多要 5 天 ⇒ F2 必须点名缺
        inv = {"schema": 1, "version": "fixture", "groups": [
            {"dataset": "funding", "freq": "",
             "expected_days": [day, "2026-10-24", "2026-10-25"], "partial_days": []}]}

        def f(root):
            pass
        case("期望清单多 2 天 ⇒ F2 红", f, expect={"F2": "FAIL"}, inv=inv)

    over_claim(None)

    def stale_tmp(root):
        p, _m = _u(root, "funding")
        t = p.with_suffix(".parquet.tmp")
        t.write_bytes(b"x")
        os.utime(t, (time.time() - 7200, time.time() - 7200))

    case("陈旧 .parquet.tmp ⇒ F1a 红", stale_tmp, expect={"F1a": "FAIL"})

    def upper_bound_shrunk(root):
        # 把 5m 的上界从物理最大 288 调成 144 ⇒ 会跳过本来能赢的日子 ⇒ F6 必须红
        p = root / "_state" / "upper_bound.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["kline"]["5m"] = 144
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    case("上界被调小（5m 288→144）⇒ F6 红", upper_bound_shrunk, expect={"F6": "FAIL"})

    def day_source_drifted(root):
        # 让 day_source 与账本漂移（把 raw_short 改成 raw_fuller）⇒ F9 必须红并点名
        import duckdb as _d2
        p = root / "_state" / "day_source.parquet"
        c2 = _d2.connect()
        c2.execute(f"COPY (SELECT dataset, freq, day, source_kind, rebuildable, "
                   f"CASE WHEN dataset='funding' THEN 'raw_fuller' ELSE conflict_kind END "
                   f"AS conflict_kind FROM read_parquet('{_q(p)}')) "
                   f"TO '{_q(p)}' (FORMAT parquet)")
        c2.close()

    case("day_source 与差异账本漂移 ⇒ F9 红", day_source_drifted, expect={"F9": "FAIL"})

    def raw_fuller_without_proof(root):
        # 修复前的条目形态：raw_fuller 却**没有** planned/served ⇒ "更全"没有证据 ⇒ F7 必须红
        p = root / "_conflicts_fixture.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["items"].append({"dataset": "kline", "freq": "5m", "day": "2026-10-23",
                             "kind": "raw_fuller", "raw_rows": 999, "lake_rows": 1,
                             "delta": 998, "detail": "fixture: 无 planned/served"})
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    case("raw_fuller 缺 planned/served ⇒ F7 红", raw_fuller_without_proof, expect={"F7": "FAIL"})

    def raw_fuller_no_gap_declared(root):
        # 方案 B 的申报义务：raw_fuller 必须带 minus_symbols（哪怕是 0）⇒ 不带即红
        p = root / "_conflicts_fixture.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["items"].append({"dataset": "kline", "freq": "5m", "day": "2026-10-23",
                             "kind": "raw_fuller", "raw_rows": 999, "lake_rows": 1,
                             "delta": 998, "planned": 10, "served": 10,
                             "detail": "fixture: 未申报 minus_symbols"})
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    case("raw_fuller 未申报 minus_symbols ⇒ F10 红",
         raw_fuller_no_gap_declared, expect={"F10": "FAIL"})

    def raw_fuller_bad_evidence(root):
        # 申报了但证据路径不存在 ⇒ 归因不成立 ⇒ 红
        p = root / "_conflicts_fixture.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["items"].append({"dataset": "kline", "freq": "5m", "day": "2026-10-23",
                             "kind": "raw_fuller", "raw_rows": 999, "lake_rows": 1,
                             "delta": 998, "planned": 10, "served": 10,
                             "minus_symbols": 1, "lake_frozen_day": True,
                             "gap_reason": [{"symbol": "XUSDT", "reason": "partial",
                                             # 🔴 用 r"" 而不是普通串：`Z:\不存在\X…` 里的 `\X`
                                             #    是无效转义 ⇒ SyntaxWarning 会顶掉门禁「结论」列
                                             #    （2026-10-29 门禁实测：文本完整性 R1 + 未定义名检查
                                             #    两处都被这一行带噪；夹具要表达的是"路径不存在"，不需要转义）。
                                             "evidence": r"Z:\不存在\XUSDT.klines.5m.gz.meta"}],
                             "detail": "fixture: 证据不存在"})
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    case("raw_fuller 缺口证据不存在 ⇒ F10 红",
         raw_fuller_bad_evidence, expect={"F10": "FAIL"})

    def raw_fuller_half_shard(root):
        # 半截却标"更全"：served < planned ⇒ F7 必须红
        p = root / "_conflicts_fixture.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["items"].append({"dataset": "kline", "freq": "5m", "day": "2026-10-23",
                             "kind": "raw_fuller", "raw_rows": 999, "lake_rows": 1,
                             "delta": 998, "planned": 528, "served": 198,
                             "detail": "fixture: 半截却标更全"})
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    case("raw_fuller 但 served 少于 planned（半截标更全）⇒ F7 红",
         raw_fuller_half_shard, expect={"F7": "FAIL"})

    def raw_less_than_lake(root):
        # raw 单元比旧库少 ⇒ 等于"用更少覆盖更多" ⇒ F8 必须红
        mp = unit_meta(root, "kline", "5m", "2026-10-23")
        doc = json.loads(mp.read_bytes().decode("utf-8"))
        doc["source_kind"] = "raw"
        doc["rebuildable"] = True
        doc["rows"] = 0                 # 故意做小：< lake_rows_by_day
        mp.write_bytes(json.dumps(doc, ensure_ascii=False).encode("utf-8"))

    case("raw 单元行数少于旧库 ⇒ F8 红", raw_less_than_lake, expect={"F8": "FAIL"})

    def summary_short_written_as_raw(root):
        # 账本说 raw_short（应保留基线），实际却被 raw 版覆盖 ⇒ F5 必须点名
        p, m = _u(root, "funding")
        _mk_meta(m, day, kind="raw", rows=2)

    case("raw_short 被写成 raw 版 ⇒ F5 红", summary_short_written_as_raw,
         expect={"F5": "FAIL", "F3a": "PASS"})

    # ── DEF-20261111-16：合并写 / 零量裁剪的算术必须能被独立核（不是放宽成区间）──────
    def _set_detail(root, ds, *, rows: int, detail: str, extra: dict | None = None):
        """把某单元的 `_meta` 改成「rows + 合并写判词（+ 可选结构化字段）」。"""
        _p, m = _u(root, ds)
        doc = json.loads(m.read_text(encoding="utf-8"))
        doc["rows"] = int(rows)
        doc["source_detail"] = detail
        doc["source_kind"] = "lake_baseline"
        doc["rebuildable"] = False
        for k, v in (extra or {}).items():
            doc[k] = v
        m.write_bytes(json.dumps(doc, ensure_ascii=False).encode("utf-8"))

    # 合并写：账本 lake_rows=2，判词说「保留 7 行 + 新增 3 行」= 10，而文件只有 2 行
    # ⇒ 算术不符必须红（负例化身：把 f5_expected_rows 改回 `return lake_rows` ⇒ 这例会变绿）
    def merged_rows_mismatch(root):
        _set_detail(root, "funding", rows=2,
                    detail="fixture｜保留的 7 行原属 lake_baseline｜本次只新增 3 行（vision 归档回填）")

    case("合并写行数不符（判词 7+3 ≠ 文件 2）⇒ F5 红", merged_rows_mismatch,
         expect={"F5": "FAIL", "F3c": "PASS"})

    # 零量裁剪：判词说保留 1 行、新增 0 行（= 1），文件却 2 行 ⇒ 红
    # ⚠️ F5 只核**差异账本里的条目** ⇒ 这条负例必须同时把该单元写进夹具账本（并同步 day_source），
    #    否则它会连一条也不核而"自然 PASS"（这正是"夹具没打中病灶"的形态）。
    def zero_trim_mismatch(root):
        _set_detail(root, "long_short", rows=2,
                    detail="fixture｜保留的 1 行原属 lake_baseline（3 只退市标的零量 bar 已裁）"
                           "｜本次只新增 0 行（vision 归档回填）")
        cp = root / "_conflicts_fixture.json"
        doc = json.loads(cp.read_text(encoding="utf-8"))
        doc["items"].append({"dataset": "long_short", "freq": "", "day": day,
                             "kind": "raw_short", "raw_rows": 1, "lake_rows": 2,
                             "delta": -1, "detail": "fixture: 零量裁剪后行数不符"})
        cp.write_bytes(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
        import duckdb as _d4
        dp = root / "_state" / "day_source.parquet"
        c4 = _d4.connect()
        c4.execute(f"COPY (SELECT dataset, freq, day, source_kind, rebuildable, "
                   f"CASE WHEN dataset='long_short' THEN 'raw_short' ELSE conflict_kind END "
                   f"AS conflict_kind FROM read_parquet('{_q(dp)}')) "
                   f"TO '{_q(dp)}' (FORMAT parquet)")
        c4.close()

    case("零量裁剪数不符（保留 1+新增 0 ≠ 文件 2）⇒ F5 红", zero_trim_mismatch,
         expect={"F5": "FAIL", "F3c": "PASS"})

    # 正向：结构化字段算术自洽（rows_baseline 7 + rows_added 3 = 10 行文件）⇒ 不许被判红
    def merged_rows_ok(root):
        _p = unit_file(root, "open_interest", "", day)
        import duckdb as _d3
        _c = _d3.connect()
        _c.execute(f"COPY (SELECT * FROM (VALUES "
                   f"('ACUSDT', TIMESTAMP '2026-10-23 00:00:00', 10.0)"
                   f",('BCUSDT', TIMESTAMP '2026-10-23 00:00:00', 11.0)"
                   f",('CCUSDT', TIMESTAMP '2026-10-23 00:00:00', 12.0)"
                   f") AS t(symbol, ts, open_interest)) TO '{_q(_p)}' (FORMAT parquet)")
        _c.close()
        _set_detail(root, "open_interest", rows=3, detail="fixture｜合并写（结构化字段）",
                    extra={"rows_baseline": 2, "rows_added": 1})
        # 期望清单里该单元的行数也要同步（F8 只判 raw 单元，不受影响；F3c 用 footer 比 rows）
        return None

    case("合并写结构化字段自洽（2+1=3）⇒ F5 不红", merged_rows_ok,
         expect={"F5": "PASS", "F3c": "PASS"})

    # ── DEF-20261111-91：归档通道的合并写（`raw_fuller`/`raw_only` 也走算术）──────────
    # 真实病灶：4 只退市/清算标的从 vision 月档回填后，19 个 raw 单元的文件 = 账本 raw_rows + 9。
    # 负例化身 = 把 raw_fuller 分支改回「严格等于 raw_rows」⇒ 上面那条要求回落的旧状态
    # （2026-11-11 的事实层就是那样：61 个单元红）。
    def _raw_merge_case(root, *, rows_added: int):
        """把 long_short 改成「raw_fuller + 归档合并写」：文件 = 旧行 + 1 行。

        `rows_added` = 判词/结构化字段里**声明的**新增行数（=1 应 PASS，≠1 应红）。
        """
        import duckdb as _d5
        p, m = _u(root, "long_short")
        _c = _d5.connect()
        n_old = int(_c.execute(
            f"SELECT count(*) FROM read_parquet('{_q(p)}')").fetchone()[0])
        # ⚠️ Windows：COPY 不能直接覆盖「正在读的同一个文件」（实测 `IO Error: Could not move
        #    file: 拒绝访问`）⇒ 先写 `.tmp` 再 `os.replace`（与生产写入方同一姿势）。
        _tmp = p.parent / (p.name + ".tmp")
        _c.execute(f"COPY (SELECT * FROM read_parquet('{_q(p)}') UNION ALL BY NAME "
                   f"(SELECT * FROM read_parquet('{_q(p)}') LIMIT 1)) "
                   f"TO '{_q(_tmp)}' (FORMAT parquet)")
        os.replace(_tmp, p)
        n_new = int(_c.execute(
            f"SELECT count(*) FROM read_parquet('{_q(p)}')").fetchone()[0])
        assert n_new == n_old + 1, f"夹具行数构造失败：{n_old} → {n_new}"
        _c.close()
        doc = json.loads(m.read_text(encoding="utf-8"))
        doc.update({"source_kind": "raw", "rebuildable": True, "rows": n_new,
                    "source_detail": (f"fixture｜保留的 {n_old:,} 行原属 raw｜"
                                      f"本次只新增 {rows_added:,} 行（vision 归档回填）"),
                    "rows_baseline": n_old, "rows_added": int(rows_added)})
        m.write_bytes(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
        cp = root / "_conflicts_fixture.json"
        cdoc = json.loads(cp.read_text(encoding="utf-8"))
        cdoc["items"].append({"dataset": "long_short", "freq": "", "day": day,
                              "kind": "raw_fuller", "raw_rows": n_old,
                              "lake_rows": max(0, n_old - 1), "delta": 1,
                              "planned": n_old, "served": n_old,
                              "detail": "fixture: 归档通道合并写"})
        cp.write_bytes(json.dumps(cdoc, ensure_ascii=False).encode("utf-8"))
        dp = root / "_state" / "day_source.parquet"
        _c2 = _d5.connect()
        _c2.execute(
            f"COPY (SELECT dataset, freq, day, "
            f"CASE WHEN dataset='long_short' THEN 'raw' ELSE source_kind END AS source_kind, "
            f"CASE WHEN dataset='long_short' THEN true ELSE rebuildable END AS rebuildable, "
            f"CASE WHEN dataset='long_short' THEN 'raw_fuller' ELSE conflict_kind END "
            f"AS conflict_kind FROM read_parquet('{_q(dp)}')) "
            f"TO '{_q(dp)}' (FORMAT parquet)")
        _c2.close()

    case("归档合并写 raw_fuller（旧行 + 新增 1 = 文件行数）⇒ F5 不红",
         lambda root: _raw_merge_case(root, rows_added=1),
         # ⚠️ 不断言 F8：它读**生产**期望清单（ROOT/_state/...期望清单.json），夹具里
         #    这个单元的 lake 行数是真数据（上量级），夹造的 3 行必然显得"比旧库少"
         #    ⇒ 夹具层 F8 恒红，与本例要验的东西无关。
         expect={"F5": "PASS"})

    case("归档合并写 raw_fuller 声明新增多 1 行 ⇒ F5 必红",
         lambda root: _raw_merge_case(root, rows_added=2),
         expect={"F5": "FAIL"})

    # 期望清单缺失 ⇒ F2 必须判红（fail-closed），不是 SKIP
    root = base / "no_inventory"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    _fixture(root)
    global INVENTORY_PATH
    saved = INVENTORY_PATH
    INVENTORY_PATH = base / "definitely_absent.json"
    rep = Report(verbose=False)
    units, bad, stale = scan_units(root)
    f2_continuity(units, {"full": True}, rep, hb={"active": False, "age_s": -1, "doc": None})
    INVENTORY_PATH = saved
    st = {c["id"]: c["status"] for c in rep.checks}
    if st.get("F2") == "FAIL":
        ok += 1
        print("  ✓ 期望清单缺失 ⇒ F2 红（fail-closed，不许当成通过）")
    else:
        fail += 1
        print(f"  ✗ 期望清单缺失 ⇒ F2 期望 FAIL 实得 {st.get('F2')}")

    shutil.rmtree(base, ignore_errors=True)
    print(f"F0 判据自检：{ok} 通过 / {fail} 失败")
    return 0 if fail == 0 else 1


# ---------------------------------------------------------------- main

def main(argv: list) -> int:
    t0 = time.time()
    ap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--self-test", dest="self_test", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = vars(ap.parse_args(argv))

    if a.get("self_test"):
        rc = self_test()
        if a.get("json"):
            print(json.dumps({"schema": 1, "ok": rc == 0, "command": CMD,
                              "data": {"verdict": "PASS" if rc == 0 else "FAIL",
                                       "phase": "self-test"}}, ensure_ascii=False))
        return rc

    out(f"加密事实层质检｜root={FACT_CRYPTO}")
    rep = Report()
    # F0：判据自检恒跑（判据失灵比数据坏更危险；夹具 ~0.2s）
    t = time.time()
    rc0 = self_test()
    rep.add("F0", "判据自检（夹具负例）", "PASS" if rc0 == 0 else "FAIL",
            "" if rc0 == 0 else "F1~F4 有判据在夹具上不红 ⇒ 判据失灵")
    _ = t
    units, bad, stale = scan_units(FACT_CRYPTO)
    f1_contract(FACT_CRYPTO, units, bad, stale, a, rep)
    f2_continuity(units, a, rep)
    f3_meta(units, a, rep, FACT_CRYPTO)
    f4_fingerprint(units, a, rep, FACT_CRYPTO)
    f5_raw_short(FACT_CRYPTO, units, rep)
    f6_upper_bound(FACT_CRYPTO, rep)
    f7_raw_fuller_complete(FACT_CRYPTO, rep)
    f8_raw_not_less_than_lake(FACT_CRYPTO, rep)
    f9_day_source_sync(FACT_CRYPTO, rep)
    f10_symbol_gap_declared(FACT_CRYPTO, rep)
    f11_kind_four_classes(FACT_CRYPTO, rep)

    wall = time.time() - t0
    out(f"结论 {rep.verdict}（FAIL {rep.failed} / WARN {rep.warned} / SKIP {rep.skipped}）"
        f"｜单元 {len(units)}｜耗时 {wall:.1f}s")
    if a.get("json"):
        print(json.dumps({"schema": 1, "ok": rep.verdict != "FAIL", "command": CMD,
                          "data": {"verdict": rep.verdict, "checks": rep.checks,
                                   "failed": rep.failed, "warned": rep.warned,
                                   "skipped": rep.skipped, "units": len(units),
                                   "root": str(FACT_CRYPTO),
                                   "elapsed_s": round(wall, 1)}}, ensure_ascii=False,
                         default=str), flush=True)
    return 1 if rep.failed else 0


if __name__ == "__main__":
    from _cli import guard_argv as _guard
    _guard(("--json", "--full", "--self-test", "--quiet", "--help"), __doc__, command=CMD,
           allow_positional=False)
    raise SystemExit(main(sys.argv[1:]))
