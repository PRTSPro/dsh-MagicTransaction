#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""`加密mark补史.py` —— 把资金费表 `funding.mark_price` 的历史空洞用**归档标记价**补起来（只落原始层 + 事实层）。

为什么要它（2026-11-19，Lead 派单 / 老板线索）
================================================================
`crypto.funding.mark_price` 有**上百万行无效值**（NULL 或字面 0.0），根因两条：

① **老段源侧没有**：`/fapi/v1/fundingRate` 的 `markPrice` 字段 **2024-01 之后才有值**（2023-10 只有 3/94 行），
   2024 以前的 REST 回补只能拿到费率、拿不到标记价；
② **生产归档通道只补了业务层**：`加密归档源.py` 的 mark_price 数据集通道走
   「Vision `monthly/markPriceKlines/<SYM>/1h` 月档 → 解析 → `fill_mark_price_rows(lake_con, …)`」，
   它 **UPDATE 的是 DuckLake 业务层**，**事实层 `D:\A-data\fact\crypto\funding\*.parquet` 一行都没改**。
   ⇒ 业务层与事实层在 `mark_price` 这一列上**分叉**（事实层更薄），而事实层是「可重建」的凭证：
   一旦哪天按事实层重建（`加密重建.py` 的 load 步骤），业务层刚补好的标记价会被**重新抹成 NULL**。

本脚本补的就是**事实层那一侧**（业务层由 `加密重建.py` 的 load/month 步骤带过去，本脚本**一行不碰 lake**）。

口径（不发明新口径，全部沿用生产链）
======================================
* 取数：Vision 月档 `monthly/markPriceKlines/<SYM>/1h/<SYM>-1h-YYYY-MM.zip`；
* 解析：**复用** `加密归档源.parse_mark_price_csv`（它自己处理「2022 及更早**无表头**」的 12 列布局 +
  结构不变量校验），不抄第二份解析器；
* 对齐：`funding.mark_price == markPriceKlines(1h, open_time == floor(funding_time, 1h)).open`
  —— 与生产 `fill_mark_price_rows` 的 join 口径**逐字相同**（Lead 已用 2024-06 BTCUSDT 90 个结算点
  实测：中位相对差 0.0、76/89 ≤1e-6、max 7.09e-05）；
* **只补无效值**：`mark_price IS NULL / NaN / <= 0` 的行才写入；**已有有效值一行不改**（写回时只提交
  被补的那几行，按 `(symbol, funding_time)` 键级并入 ⇒ 其余行连字节都不碰）；
* **不插 0、不拿 close 冒充 mark**：源侧确实没有的（2019-09~2019-12-22，Vision daily 归档物理起点
  `MARK_PRICE_DAILY_START = 2019-12-23`）就留着 NULL，并在报告里点名，等老板/属主定处置。

三层边界
==========
* 原始层：`<RAW_ROOT>\crypto\<YYYY-MM-01>\<SYM>.markPriceKlines.1h.gz`（月档，gz 内是**源原样 zip 字节**）；
  日档兜底：`<RAW_ROOT>\crypto\<YYYY-MM-DD>\<SYM>.markPriceKlines.1h.daily.gz`
  —— 🔴 ident 带 `.daily` 是生产链既定约定（月首日目录里月档同名会互相覆盖），本脚本沿用。
* 事实层：`<FACT_ROOT>/crypto/funding/<YYYY-MM>/<YYYY-MM-DD>.parquet` **只经**
  `加密事实层.archive_fact_upsert(...)`（写后 `_meta` 必带 8 个契约键），并额外写三个 attestation 键：
  `mark_filled_from='markPriceKlines-1h'` / `mark_filled_rows` / `mark_unfilled_rows`。
* 业务层：**一行不写**（`ducklake_crypto_v2` 归 `加密重建.py` 的 load 步骤）。
  🔴 `_meta.source_kind == 'lake_baseline'` 的日文件 **默认跳过**：`archive_fact_upsert` 恒写 `raw`，
  对它调用会把「可重建性」谎报成 raw（那是红线）。这类单元要等 `加密事实层.archive_fact_merge`
  支持 `attest=` 之后再用 `--allow-baseline` 补（见 `--help` 与报告里的 blocker 段）。

判据（必须能变红）
====================
`--verify`：
  ① 抽样 ≥N 个 **(标的, 日)**（从 checkpoint 里真补过的挑），把事实层现值与**归档原样字节**重算的
     `open` 逐值比 `|Δ| == 0`（同一来源、同一浮点字面量 ⇒ 必须逐位相等，不是"差不多"）；
  ② 每个被改的日文件：`rows` 不变（不许凭空多/少行）、`_meta` 8 个契约键齐全、三个 attestation 键与
     checkpoint 记的 `filled` 数一致；
  ③ 未被补的坏行数 == checkpoint 记的 `unfilled`。
  任一不成立 ⇒ 点名 `(标的, 日)` 并 rc=1。
`--self-test`：
  ① 坏值判据正负例（NULL / 0 / -1 / NaN 必须判坏；正数必须不判坏）；
  ② 端到端回归（在**临时根目录**里造 3 行坏值 → 补 → verify 绿）；
  ③ **负例自证**：把已补值改成 0 ⇒ verify 必须红并点名；把已补值挪到上一小时（±5min 错位）⇒ 同样必须红；
  ④ `--dry-run` 真只读：跑完事实层文件 `(size, mtime_ns)` 与 checkpoint 指纹都不变；
  ⑤ `--reattest`：抹掉 attestation 后按账本补回、parquet 指纹不变、他方键保留、契约键不齐拒补（rc=1）；
  ⑥ `--restore-f5`：合并写证据被抹后按「账本 raw_rows + 差」复原（复原后 F5 口径自洽 13 == 4 + 9）、
     parquet 指纹不变、判词前缀写明「复原」且原文本仍在、幂等（第二遍 0 个）、
     **无 `mark_filled_from` 的日档一律不复原**（不许动别人的账）。

`--restore-f5`（复原被别人判据依赖的合并写证据，2026-11-19）
============================================================
我方 `fill_day` 走 `archive_fact_upsert`，其 `_write_unit_meta` 从零重写 `_meta` ⇒ 抹掉**别人**为
"归档并集写"留下的两类证据：`rows_baseline`/`rows_added`（非规范键）与 `source_detail` 里
「保留的 N 行 + 本次只新增 M 行」判词。而 `加密事实层质检.py:631 f5_expected_rows` 是三级口径
（结构化字段 → 判词 → 都没有则**严格等于账本 raw_rows**）⇒ 两样都没了就落到第三级，
`raw_fuller`/`raw_only` 单元合法多出的行被判红（实测 9 个日档：2026-10-23~31，每天 +9 行）。
本模式按**算术唯一解**复原：`rows_baseline := 账本 raw_rows`、`rows_added := 文件行数 − raw_rows`，
判词前缀写「（复原：…）」，**只改 `_meta`、不碰 parquet、不取数**，改前逐份备份到
`<state-dir>/f5_meta_backup/`。前置：该日必须带 `mark_filled_from`（证明是我方改写过的日档）。

`--reattest`（溯源证据修复，不是补数据）
=========================================
2026-11-19 实测：**别的写方重写 `_meta` 会把我方的三个 attestation 键抹掉**（119 个日文件在
16:25:38–16:25:39 被一次重写抹掉，`_meta` 只剩他方的 `rows_added`/`rows_baseline`；**数据没坏**，
丢的是"这些行是我补的"这个证据）。属主随后改成"非规范键从旧 `_meta` 继承"，但**已被抹过的那批不会
自己长回来** ⇒ 本模式按账本 `mark_days.jsonl` 的 `filled/unfilled` 把三键写回，
**只改 `_meta`、不碰 parquet、不取数**；`_meta` 连 8 个契约键都不齐就拒补（rc=1）——
不许拿"补证据"当借口伪造契约。

退出码：0 = 成功/无待办；1 = 判据红（点名见 stderr）；2 = 参数错；3 = 到点/内存/预算中止（可续跑）。

用法
======
    %PY% scripts\v2\落地\加密mark补史.py --plan                     # 只出待办清单，不联网不写盘
    %PY% scripts\v2\落地\加密mark补史.py --plan --json --out 工作区\x\mark_plan.json
    %PY% scripts\v2\落地\加密mark补史.py --apply --workers 12        # 取数 + 补事实层（幂等，可续跑）
    %PY% scripts\v2\落地\加密mark补史.py --apply --dry-run           # 预演：打印前 10 个动作，绝不写
    %PY% scripts\v2\落地\加密mark补史.py --apply --until 08:10 --pause-window "08:25-11:00,11:10-11:40,15:10-15:45"
    %PY% scripts\v2\落地\加密mark补史.py --apply --symbols BTCUSDT --months 2024-06 --limit 5   # 冒烟
    %PY% scripts\v2\落地\加密mark补史.py --apply --budget 7200 --mem-every 600 --no-fetch       # 只回放原始层
    %PY% scripts\v2\落地\加密mark补史.py --apply --no-daily                                     # 关日档兜底（默认开）
    %PY% scripts\v2\落地\加密mark补史.py --verify --sample 20
    %PY% scripts\v2\落地\加密mark补史.py --reattest                   # 只补被抹掉的 `_meta` attestation
    %PY% scripts\v2\落地\加密mark补史.py --restore-f5 --dry-run      # 预演：复原被抹掉的合并写证据
    %PY% scripts\v2\落地\加密mark补史.py --restore-f5                 # 复原（只改 `_meta`，留备份）
    %PY% scripts\v2\落地\加密mark补史.py --self-test

常用旗标（完整清单以 `--help` 为准）
------------------------------------
* `--workers N`：取数线程数（默认 12；与别的取数任务同跑时降到 3~6）；
* `--budget S`：**每线程** HTTP 预算秒（默认 21600 = 6h），到点该线程停手；
* `--reattest`：只补 `_meta` 的 attestation 三键（按账本，不碰 parquet、不取数）；
* `--restore-f5`：复原被我方 upsert 抹掉的合并写证据（只改 `_meta`，留备份）；配 `--day` 只处理某一天，
  **账本里没有该日 ⇒ 拒补 rc=1**（不许凭空造两键）。🔴 只用于"自己抹掉的证据"，**不得**用来给
  "从来就不自洽的单元"凑数；
* `--day YYYY-MM-DD`：配合 `--restore-f5` 点名单日；
* `--limit N`：只处理前 N 个 (标的,月)，抽样/冒烟用；`--symbols` / `--months` 可再收窄；
* `--daily-fallback`（默认开）/ `--no-daily`：月档缺某日时是否用日档第二跳兜底；
* `--mem-every S`：内存守卫检查周期秒（默认 900），>80% 降并发、>85% 停派单并收尾；
* `--until HH:MM` / `--pause-window`：硬收时间与写窗口避让（默认避开日更三个写窗口）；
* `--state-dir DIR`：checkpoint / 月缓存 / sidecar 落点（默认 `_state\加密mark补史`；冒烟与自检换目录，别污染主线）；
* `--root DIR`：**只给自检/演练**覆盖事实层根（生产跑不要传）；
* `--no-raw`：不写原始层（只回放已有归档）；`--no-fetch`：完全不发请求；
* `--allow-baseline`：允许改 `lake_baseline` 单元（默认冻结，不许把可重建性谎报成 raw）；
* `--dry-run`：真只读（不取数、不写原始层、不写事实层、不写 checkpoint）；
* `--json`：机器接口（envelope schema=1 走 stdout，正本 `_cli.emit_envelope`）。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait as cf_wait
from datetime import date, datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_HERE = Path(__file__).resolve().parent
_V2 = _HERE.parent
for _p in (str(_V2), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _cli                                            # noqa: E402
import _cryptosrc as CS                                # noqa: E402
import 原始层 as RAWLAYER                                # noqa: E402
import 加密归档源 as A                                   # noqa: E402
import 加密事实层 as F                                   # noqa: E402
from 路径 import ROOT                                   # noqa: E402

CMD = "加密mark补史"
DS = "funding"
MARK_SRC_TAG = "markPriceKlines-1h"

#: 受理的「坏值」形态。**必须与生产 `fill_mark_price_rows` 的 `bad_pred` 同口径**：
#: `mark_price IS NULL OR NOT isfinite(mark_price) OR mark_price <= 0`
#: （`isnan` 在 DuckDB 里与 `NOT isfinite` 不完全等价，所以 SQL 侧写全，Python 侧用 `math.isfinite`）
BAD_SQL = "(mark_price IS NULL OR mark_price <= 0 OR isnan(mark_price) OR isinf(mark_price))"

#: 默认状态目录（正式资产的账本，落仓内 `_state\`，不是工作区；`--state-dir` 可覆盖）
STATE_DIR = ROOT / "_state" / "加密mark补史"

#: 时间闸（与 `加密metrics补史.py` 同语义：到点优雅收、窗口内不派新单）
PAUSE_POLL_S = 2.0
DEFAULT_PAUSE_WINDOW = "08:25-11:00,11:10-11:40,15:10-15:45"

MEM_GUARD = ROOT / "scripts" / "v2" / "内存守卫.py"
_MEM_LIMIT_PCT = 85.0
_MEM_DOWNGRADE_PCT = 80.0


# ------------------------------------------------------------------ 人读输出 / envelope

def log(msg: str = "") -> None:
    print(msg, file=sys.stderr, flush=True)


# envelope 一律直调正本 `_cli.emit_envelope(CMD, …)`（门禁「分层体检」C 类要求：
# 新代码不许有私有 envelope 定义；原先这里有个同名薄包装，2026-11-19 已删）。


# ------------------------------------------------------------------ 时间闸小工具（复用同一套语义）

def parse_hhmm(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", s or "")
    if not m:
        raise ValueError(f"时刻格式必须是 HH:MM，收到 {s!r}")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError(f"时刻越界：{s!r}")
    return h, mi


def parse_windows(spec: str) -> list[tuple[int, int, int, int]]:
    out: list[tuple[int, int, int, int]] = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" not in part:
            raise ValueError(f"--pause-window 段必须是 `HH:MM-HH:MM`，收到 {part!r}")
        a, b = part.split("-", 1)
        h1, m1 = parse_hhmm(a)
        h2, m2 = parse_hhmm(b)
        out.append((h1, m1, h2, m2))
    return out


def in_pause_window(spec: str, now: datetime | None = None) -> bool:
    """当前是否落在暂停窗内（**左闭右开**；支持跨零点；起止相同 = 全天停）。"""
    wins = parse_windows(spec)
    if not wins:
        return False
    now = now or datetime.now()
    cur = now.hour * 60 + now.minute
    for h1, m1, h2, m2 in wins:
        a = h1 * 60 + m1
        b = h2 * 60 + m2
        if a == b:
            return True
        if a < b:
            if a <= cur < b:
                return True
        else:                                   # 跨零点
            if cur >= a or cur < b:
                return True
    return False


def deadline_passed(until: str, now: datetime | None = None,
                    started_at: datetime | None = None) -> bool:
    """`--until` 是否已到点（空串 = 不设）。

    🔴 **跨零点语义（2026-11-19 与本模块的 `加密metrics补史` 同步修）**：`--until` 只给时分、
    没有日期维度 ⇒ 必须先定"哪一天"，规则 = 取**起跑时刻**所在那天"最近的将来"：
    `11:40 起跑 + --until 15:05` ⇒ 今天 15:05；`23:10 起跑 + --until 08:10` ⇒ **次日** 08:10。
    旧实现裸比较 `(now.hour, now.minute) >= (h, m)` ⇒ 跨夜用法一启动就判"到点"、0 单元（静默空转）。
    本模块现行窗口都是同日（`16:50` / `21:50`），所以没踩过；这里属**预防性对齐**。
    """
    if not (until or "").strip():
        return False
    h, m = parse_hhmm(until)
    now = now or datetime.now()
    start = started_at or now
    deadline = datetime.combine(start.date(), datetime.min.time()).replace(hour=h, minute=m)
    if (h, m) < (start.hour, start.minute):      # 已过去的时分 ⇒ 落到次日
        deadline += timedelta(days=1)
    return now >= deadline


def _mem_pct() -> float | None:
    """读内存占用百分比（与 `内存守卫.py --check` 同源：都是 psutil 口径；读不到就返回 None）。"""
    try:
        import psutil                                     # noqa: PLC0415
        return round(psutil.virtual_memory().percent, 1)
    except Exception:                                     # noqa: BLE001
        return None


# ------------------------------------------------------------------ 单元 / 事实层路径

def fact_day_path(day: str, root: Path | None = None) -> Path:
    return F.fact_path(DS, "", day, root)


def meta_day_path(day: str, root: Path | None = None) -> Path:
    return F.meta_path(DS, "", day, root)


def read_meta(day: str, root: Path | None = None) -> dict:
    p = meta_day_path(day, root)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                     # noqa: BLE001
        return {}


def _conn():
    import duckdb                                          # noqa: PLC0415
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）；根目录从 路径.ROOT 派生（本文件不写盘符）
    con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    return con


def is_bad_mp(v) -> bool:
    """Python 侧的坏值判据（与 SQL `BAD_SQL` 同口径）。"""
    if v is None:
        return True
    try:
        x = float(v)
    except (TypeError, ValueError):
        return True
    return (not math.isfinite(x)) or x <= 0.0


# ------------------------------------------------------------------ 待办扫描（只读事实层）

def scan_pending(root: Path | None = None, *, symbols: set[str] | None = None,
                 months: set[str] | None = None) -> dict:
    r"""扫事实层 `funding` 全部日文件，算出待补清单。

    返回 `{"units": {(sym, "YYYY-MM"): {...}}, "days": {"YYYY-MM-DD": {...}}, "tot": {...}}`
      · `units[(sym, month)]` = `{rows, day_ids(set), kind(该标的在这些日文件里出现过的 `_meta.source_kind` 并集)}`
      · `days[day]` = `{bad, bad_syms(set), kind}`（只记坏行：这里**只查坏行**，谓词下推避免全表扫，见 H13）
    """
    base = (Path(root) if root is not None else F.FACT_CRYPTO) / DS
    con = _conn()
    units: dict[tuple[str, str], dict] = {}
    days: dict[str, dict] = {}
    try:
        month_dirs = sorted(p for p in base.glob("*") if p.is_dir())
        for md in month_dirs:
            mon = md.name
            if months and mon not in months:
                continue
            files = sorted(md.glob("*.parquet"))
            if not files:
                continue
            lst = "[" + ",".join(f"'{f.as_posix()}'" for f in files) + "]"
            # 只捞坏行（谓词下推）：这里只要 `bad` 计数与 `bad_syms`，不需要当天全部行 ——
            # 原写法 `count(*) + sum(CASE ...)` 无 WHERE ⇒ 被判 H13「无界读」（2026-11-19）。
            rows = con.execute(
                f"SELECT symbol, strftime(funding_time,'%Y-%m-%d') d, count(*) n "
                f"FROM read_parquet({lst}) WHERE {BAD_SQL} GROUP BY 1,2").fetchall()
            for sym, day, bad in rows:
                if symbols and sym not in symbols:
                    continue
                d = days.setdefault(day, {"bad": 0, "bad_syms": set(), "kind": ""})
                d["bad"] += int(bad or 0)
                if bad:
                    d["bad_syms"].add(sym)
                    u = units.setdefault((sym, day[:7]), {"rows": 0, "day_ids": set(), "kind": ""})
                    u["rows"] += int(bad)
                    u["day_ids"].add(day)
            # 单元 kind（读 _meta；一天一个 kind）
            for f in files:
                day = f.stem
                d = days.get(day)
                if not d or not d["bad"] or d["kind"]:
                    continue
                d["kind"] = str(read_meta(day, root).get("source_kind") or "")
    finally:
        con.close()
    for (sym, _m), u in units.items():
        kinds = {days[d]["kind"] for d in u["day_ids"] if d in days}
        u["kind"] = "|".join(sorted(k for k in kinds if k)) or "?"
    tot = {
        "units": len(units),
        "rows": sum(u["rows"] for u in units.values()),
        "days_touched": sum(1 for d in days.values() if d["bad"]),
        "kinds": dict(Counter(u["kind"] for u in units.values())),
        "bad_days": sum(1 for d in days.values() if d["bad"]),
    }
    return {"units": units, "days": days, "tot": tot}


# ------------------------------------------------------------------ 原始层 / 取数

def raw_ident_month(sym: str) -> str:
    return f"{A.norm_symbol(sym)}.markPriceKlines.{A.MARK_PRICE_INTERVAL}"


def raw_ident_day(sym: str) -> str:
    return f"{A.norm_symbol(sym)}.markPriceKlines.{A.MARK_PRICE_INTERVAL}.daily"


def month_first_day(mon: str) -> str:
    return f"{mon}-01"


def raw_has_month(sym: str, mon: str) -> bool:
    return RAWLAYER.has("crypto", month_first_day(mon), raw_ident_month(sym))


def raw_has_day(sym: str, day: str) -> bool:
    return RAWLAYER.has("crypto", day, raw_ident_day(sym))


_WRITE_LOCK = threading.Lock()          # 原始层 `_index/*.idx.jsonl` 是追加写 ⇒ 调用方必须串行


def _raw_write(day: str, ident: str, payload: bytes, url: str, *, cover) -> dict:
    with _WRITE_LOCK:
        return RAWLAYER.write("crypto", day, ident, payload, url=url, cover=cover,
                              note=f"{CMD} {MARK_SRC_TAG}")


def load_month_marks(sym: str, mon: str, http, *, fetch: bool = True,
                     write_raw: bool = True) -> tuple[dict, dict]:
    r"""取（或从原始层回放）某个 (标的, 月) 的标记价，返回 `({(sym, hour) -> open}, info)`。

    `info = {"mode": fetch|replay|missing|fail, "rows": n, "bad": n, "bytes": n, "err": str}`
    """
    d0 = date(int(mon[:4]), int(mon[5:7]), 1)
    ident = raw_ident_month(sym)
    info = {"mode": "", "rows": 0, "bad": 0, "bytes": 0, "err": ""}
    payload = None
    if raw_has_month(sym, mon):
        with _WRITE_LOCK:
            payload = RAWLAYER.read("crypto", month_first_day(mon), ident)
        info["mode"] = "replay"
    elif not fetch:
        info["mode"] = "missing"
        return {}, info
    if payload is None:
        url = A.mark_price_url(sym, d0)
        try:
            payload = A.fetch_bytes(http, url, label=f"markPriceKlines {sym} {mon}")
        except A.ArchiveMissing as ex:
            info.update(mode="missing", err=str(ex)[:160])
            return {}, info
        except (CS.CryptoBudgetError, CS.CryptoSourceError) as ex:
            info.update(mode="fail", err=f"{type(ex).__name__}: {str(ex)[:140]}")
            return {}, info
        info["mode"] = "fetch"
        info["bytes"] = len(payload)
        if write_raw:
            _raw_write(month_first_day(mon), ident, payload, url, cover=[month_first_day(mon)])
    try:
        _name, text = A.read_zip_csv(payload, expect_name=A.mark_price_csv_name(sym, d0))
        rows, _dup, bad = A.parse_mark_price_csv(text, symbol=sym, month=d0)
    except A.ArchiveParseError as ex:
        info.update(mode="fail", err=f"parse: {str(ex)[:150]}")
        return {}, info
    marks = {(r[0], r[1]): float(r[2]) for r in rows}
    info["rows"] = len(rows)
    info["bad"] = int(bad)
    return marks, info


def load_day_marks(sym: str, day: str, http, *, fetch: bool = True,
                   write_raw: bool = True) -> tuple[dict, dict]:
    """日档兜底（生产链的"第二跳"：月档偶有**整段缺小时**的洞，日档是齐的）。"""
    d = date.fromisoformat(day)
    if d < A.MARK_PRICE_DAILY_START:
        return {}, {"mode": "before_floor", "rows": 0, "bad": 0, "bytes": 0, "err": ""}
    ident = raw_ident_day(sym)
    info = {"mode": "", "rows": 0, "bad": 0, "bytes": 0, "err": ""}
    payload = None
    if raw_has_day(sym, day):
        with _WRITE_LOCK:
            payload = RAWLAYER.read("crypto", day, ident)
        info["mode"] = "replay_day"
    elif not fetch:
        info["mode"] = "missing_day"
        return {}, info
    if payload is None:
        url = A.mark_price_day_url(sym, d)
        try:
            payload = A.fetch_bytes(http, url, label=f"markPriceKlines(daily) {sym} {day}")
        except A.ArchiveMissing as ex:
            info.update(mode="missing_day", err=str(ex)[:160])
            return {}, info
        except (CS.CryptoBudgetError, CS.CryptoSourceError) as ex:
            info.update(mode="fail", err=f"{type(ex).__name__}: {str(ex)[:140]}")
            return {}, info
        info["mode"] = "fetch_day"
        info["bytes"] = len(payload)
        if write_raw:
            _raw_write(day, ident, payload, url, cover=[day])
    try:
        _name, text = A.read_zip_csv(payload, expect_name=A.mark_price_day_csv_name(sym, d))
        rows, _dup, bad = A.parse_mark_price_csv(text, symbol=sym, month=d)
    except A.ArchiveParseError as ex:
        info.update(mode="fail", err=f"parse: {str(ex)[:150]}")
        return {}, info
    marks = {(r[0], r[1]): float(r[2]) for r in rows}
    info["rows"] = len(rows)
    info["bad"] = int(bad)
    return marks, info


# ------------------------------------------------------------------ 补事实层

def fill_day(day: str, marks_by_sym: dict[str, dict], *, root: Path | None = None,
             allow_baseline: bool = False, dry_run: bool = False,
             filled_dir: Path | None = None) -> dict:
    r"""把一天的事实层 `funding` 里**无效的** `mark_price` 用 `marks_by_sym` 补上。

    写回**只提交被补的那几行**（键级并入）⇒ ① 已有有效值一行不改；② 行数不变；③ 未补上的坏行原样保留。
    `_meta.source_kind == 'lake_baseline'` 且未 `--allow-baseline` ⇒ 跳过（不许把可重建性谎报成 raw）。
    `filled_dir`：把**这一批真写进去的 (标的, 小时, 值)** 记进 sidecar（`<日>.jsonl`），
    `--verify` 靠它做「只核我们补过的行」的逐值比对 —— 不记就没法区分「我们补的」与「REST 原本就有的」。
    """
    p = fact_day_path(day, root)
    out = {"day": day, "rows": 0, "bad": 0, "filled": 0, "unfilled": 0, "written": 0,
           "skipped_kind": "", "err": ""}
    if not p.is_file():
        out["err"] = "事实层文件不存在"
        return out
    kind = str(read_meta(day, root).get("source_kind") or "")
    out["rows"] = int(read_meta(day, root).get("rows") or 0)
    con = _conn()
    try:
        cur = con.execute(
            f"SELECT symbol, funding_time, funding_rate, mark_price, source "
            f"FROM read_parquet('{p.as_posix()}') WHERE {BAD_SQL}").fetchall()
        bad_rows = list(cur)
        out["bad"] = len(bad_rows)
        if not bad_rows:
            return out
        if kind and kind != "raw" and not allow_baseline:
            out["skipped_kind"] = kind
            out["unfilled"] = len(bad_rows)
            return out
        patched: list[tuple] = []
        for sym, ts, rate, mp, src in bad_rows:
            mk = marks_by_sym.get(sym)
            if not mk:
                continue
            hour = ts.replace(minute=0, second=0, microsecond=0)
            v = mk.get((sym, hour))
            if v is None or is_bad_mp(v):
                continue
            patched.append((sym, ts, rate, float(v), src))
        out["filled"] = len(patched)
        out["unfilled"] = len(bad_rows) - len(patched)
        if not patched:
            return out
        if dry_run:
            out["written"] = 0
            return out
        attest = {
            "mark_filled_from": MARK_SRC_TAG,
            "mark_filled_rows": len(patched),
            "mark_unfilled_rows": out["unfilled"],
            "mark_filled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        # 🔴 保留**别人的取证材料**（2026-11-19 实测踩到）：`archive_fact_upsert` 会从零重写
        #    `_meta` 与 `source_detail` ⇒ 改写前若不做保全，会同时抹掉两类证据：
        #    ① 非规范键（`rows_added`/`rows_baseline`/`overlay_rows_*`）；
        #    ② `source_detail` 文本里「保留的 N 行 + 本次只新增 M 行」这类**闭式算术**。
        #    而 F5（`加密事实层质检.py:631 f5_expected_rows`）正是靠这两样判 `raw_fuller` 的期望行数，
        #    抹掉就退回"严格等于账本 raw_rows"⇒ 合法多出的行被判红（实测 9 个日档）。
        #    ⇒ 老文本放前面（正则取第一处命中）、老的非规范键写后补回。
        old_meta = read_meta(day, root)
        old_detail = str(old_meta.get("source_detail") or "")
        old_extra = {k: v for k, v in old_meta.items()
                     if k not in F.META_KEYS and k not in attest}
        detail = (f"{CMD}：mark_price 由 {MARK_SRC_TAG} 的整点 open 补齐"
                  f"（本次补 {len(patched)} 行、仍无效 {out['unfilled']} 行；其余行未触碰）")
        if old_detail:
            detail = old_detail + "｜" + detail
        if kind and kind != "raw":
            r = F.archive_fact_merge(DS, day, patched, source_detail=detail, root=root)
        else:
            r = F.archive_fact_upsert(DS, day, patched, replace=False, source_detail=detail,
                                      root=root, attest=attest)
        if old_extra:
            cur = read_meta(day, root)
            miss = {k: v for k, v in old_extra.items() if k not in cur}
            if miss:
                cur.update(miss)
                try:
                    F.atomic_write_json(meta_day_path(day, root), cur)
                except Exception as e:                              # noqa: BLE001
                    out["err"] = f"补回他方 _meta 键失败：{type(e).__name__}: {e}"
        out["written"] = int(r.get("written") or 0)
        if r.get("shrunk"):
            out["err"] = "缩水守卫拒绝写（保留旧文件）"
        if r.get("meta_errors"):
            out["err"] = (out["err"] + "；" if out["err"] else "") + \
                "meta 错误：" + "；".join(str(x) for x in r["meta_errors"])[:200]
        if out["written"] and filled_dir is not None and out["err"] == "":
            filled_dir.mkdir(parents=True, exist_ok=True)
            with open(filled_dir / f"{day}.jsonl", "a", encoding="utf-8") as fh:
                for sym2, ts2, _rate, mp2, _src in patched:
                    fh.write(json.dumps([sym2, f"{ts2:%Y-%m-%d %H:%M:%S}", float(mp2)],
                                        ensure_ascii=False) + "\n")
    finally:
        con.close()
    return out


# ------------------------------------------------------------------ 账本（jsonl，追加式；按 (sym,month) 取最后一行）

class Ckpt:
    def __init__(self, path: Path):
        self.path = path
        self.recs: dict[str, dict] = {}
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:                              # noqa: BLE001
                    continue
                k = r.get("k")
                if k:
                    self.recs[k] = r

    def get(self, key: str) -> dict | None:
        return self.recs.get(key)

    def put(self, rec: dict) -> None:
        rec = dict(rec)
        rec.setdefault("at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        with self._lock:
            self.recs[rec["k"]] = rec
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def count(self, kind: str) -> int:
        return sum(1 for r in self.recs.values() if r.get("st") == kind)

    def day_records(self) -> dict[str, dict]:
        """按日聚合：一个日文件可能被多次（多标的月）补过 ⇒ 取 `filled` 累加、`bad` 取首见。"""
        out: dict[str, dict] = {}
        for r in self.recs.values():
            if not r.get("k", "").startswith("d:"):
                continue
            d = r.get("day")
            if not d:
                continue
            agg = out.setdefault(d, {"day": d, "rows": 0, "bad": 0, "filled": 0,
                                     "unfilled": 0, "written": 0, "skipped_kind": ""})
            agg["rows"] = max(agg["rows"], int(r.get("rows") or 0))
            agg["bad"] += int(r.get("bad") or 0)
            agg["filled"] += int(r.get("filled") or 0)
            agg["unfilled"] += int(r.get("unfilled") or 0)
            agg["written"] += int(r.get("written") or 0)
            agg["skipped_kind"] = r.get("skipped_kind") or agg["skipped_kind"]
        return out


# ------------------------------------------------------------------ plan

def build_plan(root: Path | None = None, *, symbols: set[str] | None = None,
               months: set[str] | None = None) -> dict:
    sc = scan_pending(root, symbols=symbols, months=months)
    units = sc["units"]
    fetch, replay, baseline = [], [], []
    for (sym, mon), u in units.items():
        if u["kind"] and u["kind"] != "raw":
            baseline.append({"symbol": sym, "month": mon, "rows": u["rows"],
                             "days": len(u["day_ids"]), "kind": u["kind"]})
            continue
        item = {"symbol": sym, "month": mon, "rows": u["rows"], "days": len(u["day_ids"]),
                "raw": raw_has_month(sym, mon)}
        (replay if item["raw"] else fetch).append(item)
    fetch.sort(key=lambda x: (x["month"], -x["rows"], x["symbol"]))
    replay.sort(key=lambda x: (x["month"], -x["rows"], x["symbol"]))
    baseline.sort(key=lambda x: (x["month"], -x["rows"], x["symbol"]))
    fetch_rows = sum(x["rows"] for x in fetch)
    replay_rows = sum(x["rows"] for x in replay)
    base_rows = sum(x["rows"] for x in baseline)
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "fact_root": str(Path(root) if root is not None else F.FACT_CRYPTO),
        "tot": {"units": len(units), "rows": sc["tot"]["rows"], "days_touched": sc["tot"]["days_touched"],
                "symbols": len({s for (s, _m) in units}),
                "months": len({m for (_s, m) in units}),
                "kinds": sc["tot"]["kinds"]},
        "fetch": {"units": len(fetch), "rows": fetch_rows, "items": fetch,
                  "units_all": len(fetch)},
        "replay": {"units": len(replay), "rows": replay_rows, "items": replay},
        "baseline_blocked": {"units": len(baseline), "rows": base_rows, "items": baseline,
                             "why": "`_meta.source_kind != raw`：archive_fact_upsert 恒写 raw ⇒ 会谎报可重建性；"
                                    "需 archive_fact_merge 支持 attest（属主改）后再用 --allow-baseline"},
        "month_dirs": len({m for (_s, m) in units}),
    }


def print_plan(pl: dict, *, head: int = 10) -> None:
    t = pl["tot"]
    log(f"待补 (标的,月) {t['units']:,} 个｜坏行 {t['rows']:,}｜涉及 {t['symbols']} 只 / {t['months']} 个月｜"
        f"待改日文件 {t['days_touched']:,} 个")
    log("单元 `_meta.source_kind`：" + "｜".join(f"{k}={v}" for k, v in t["kinds"].items()))
    log(f"  需取数 {pl['fetch']['units']:,} 个月档（{pl['fetch']['rows']:,} 行）｜"
        f"原始层可回放 {pl['replay']['units']:,} 个（{pl['replay']['rows']:,} 行）｜"
        f"lake_baseline 暂缓 {pl['baseline_blocked']['units']:,} 个（{pl['baseline_blocked']['rows']:,} 行）")
    for i, it in enumerate(pl["fetch"]["items"][:head], 1):
        log(f"    fetch[{i}] {it['symbol']} {it['month']} 坏 {it['rows']} 行 / {it['days']} 天")
    for i, it in enumerate(pl["replay"]["items"][:head], 1):
        log(f"    replay[{i}] {it['symbol']} {it['month']} 坏 {it['rows']} 行 / {it['days']} 天")
    for i, it in enumerate(pl["baseline_blocked"]["items"][:head], 1):
        log(f"    blocked[{i}] {it['symbol']} {it['month']} 坏 {it['rows']} 行 / {it['days']} 天（{it['kind']}）")


# ------------------------------------------------------------------ apply

def _log_rc(rec: dict) -> None:
    st = rec.get("st")
    if st == "ok":
        log(f"  ✓ {rec['k']}  {rec.get('mode')}  {rec.get('rows', 0):,} 根  {rec.get('ms', 0)} ms")
    elif st in ("missing", "fail", "defer"):
        log(f"  {'…' if st == 'defer' else '✗'} {rec['k']}  {st}  {str(rec.get('err') or '')[:140]}")


def cmd_apply(args) -> int:
    pl = build_plan(None if not args.root else Path(args.root),
                    symbols=set(args.symbols.split(",")) if args.symbols else None,
                    months=set(args.months.split(",")) if args.months else None)
    print_plan(pl)
    if not pl["tot"]["units"]:
        log("✅ 无待办（事实层 mark_price 已无坏值）")
        if args.json:
            _cli.emit_envelope(CMD, True, data={"plan": pl, "done": 0}, msg="无待办")
        return 0
    tasks = [(it["symbol"], it["month"]) for it in pl["fetch"]["items"]]
    tasks += [(it["symbol"], it["month"]) for it in pl["replay"]["items"]]
    if args.limit:
        tasks = tasks[: args.limit]
    if args.dry_run:
        log(f"\n[dry-run] 会处理 {len(tasks)} 个 (标的,月)、{pl['tot']['days_touched']} 个日文件；前 10 个：")
        for sym, mon in tasks[:10]:
            log(f"    {sym} {mon}  月档 URL = {A.mark_price_url(sym, date(int(mon[:4]), int(mon[5:7]), 1))}")
        log("[dry-run] 不联网、不写原始层、不写事实层、不写 checkpoint")
        if args.json:
            _cli.emit_envelope(CMD, True, data={"plan": pl, "dry_run": True, "tasks": len(tasks)}, msg="dry-run")
        return 0

    st = Path(args.state_dir)
    ck = Ckpt(st / "mark_ck.jsonl")
    hd = Ckpt(st / "mark_days.jsonl")
    mark_cache = st / "marks"
    mark_cache.mkdir(parents=True, exist_ok=True)

    todo: list[tuple[str, str]] = []
    for sym, mon in tasks:
        r = ck.get(f"u:{sym}|{mon}")
        if r and r.get("st") in ("ok", "missing") and (mark_cache / f"{mon}.parquet").is_file():
            continue
        todo.append((sym, mon))
    log(f"\n[apply] 本轮待取 {len(todo)} 个 (标的,月)（checkpoint 已有 "
        f"{len(tasks) - len(todo)} 个跳过）｜并发 {args.workers}｜状态 {st}")

    stop = {"why": ""}
    stats = Counter()
    t0 = time.time()
    t0_dt = datetime.now()          # `--until` 的"哪一天"以起跑时刻定（跨夜语义）
    lock = threading.Lock()

    http_local = threading.local()

    def _http():
        h = getattr(http_local, "h", None)
        if h is None:
            h = CS.HttpClient(budget_s=float(args.budget))
            http_local.h = h
        return h

    def work(item: tuple[str, str]) -> dict:
        sym, mon = item
        if stop["why"]:
            return {"k": f"u:{sym}|{mon}", "st": "defer", "err": stop["why"]}
        t = time.time()
        marks, info = load_month_marks(sym, mon, _http(), fetch=True, write_raw=not args.no_raw)
        # 月档有洞（`len(marks) < 24 × 28` 之类）这里**不补**：具体缺哪几天由 fill 阶段按
        # 「该日仍有坏行 + 该日在月档里连一个整点都没有」逐 (标的,日) 决定 ⇒ 取数阶段不做无谓请求。
        # （2026-11-19：这里原有一句 `if …: pass` 的空壳，容易被误读成"按月判就够" ⇒ 已改成注释。）
        rec = {"k": f"u:{sym}|{mon}", "st": info["mode"], "sym": sym, "mon": mon,
               "rows": info["rows"], "bad": info["bad"], "bytes": info["bytes"],
               "err": info["err"], "ms": int((time.time() - t) * 1000)}
        if marks:
            rec["st"] = "ok"
            _save_marks(mark_cache, mon, sym, marks)
        return rec

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {}
        idx = 0
        paused = in_pause_window(args.pause_window)
        if paused:
            log(f"⏸ --pause-window 命中（{args.pause_window} @ {datetime.now():%H:%M}）⇒ 不派新单")
        t_mem = time.time()
        while idx < len(todo) or futs:
            for f in [f for f in futs if f.done()]:
                rec = f.result()
                with lock:
                    ck.put(rec)
                    stats[rec["st"]] += 1
                    _log_rc(rec)
                del futs[f]
            now = datetime.now()
            if deadline_passed(args.until, now, t0_dt) and not stop["why"]:
                stop["why"] = f"--until {args.until} 到点"
                log(f"⏰ --until {args.until} 到点（{now:%H:%M}）⇒ 不再派新单，等在飞的收尾")
            if time.time() - t_mem >= args.mem_every:
                t_mem = time.time()
                pct = _mem_pct()
                if pct is not None:
                    log(f"✓ 内存守卫：占用 {pct}% / 红线 {int(_MEM_LIMIT_PCT)}%")
                    if pct >= _MEM_LIMIT_PCT and not stop["why"]:
                        stop["why"] = f"内存 {pct}% ≥ {int(_MEM_LIMIT_PCT)}%"
                        log(f"⏸ {stop['why']} ⇒ 停止派单")
                    elif pct >= _MEM_DOWNGRADE_PCT:
                        log(f"⚠️ 内存 {pct}% ≥ {int(_MEM_DOWNGRADE_PCT)}% ⇒ 建议降并发到 8~10")
            in_pause = in_pause_window(args.pause_window, now)
            if in_pause != paused:
                paused = in_pause
                log(f"{'⏸ --pause-window 命中' if paused else '▶ 出窗'}（@ {now:%H:%M}）"
                    f"{'⇒ 不派新单' if paused else '⇒ 恢复派单'}")
            if not stop["why"] and not paused and idx < len(todo) and len(futs) < args.workers:
                item = todo[idx]
                idx += 1
                futs[pool.submit(work, item)] = item
            if futs:
                cf_wait(list(futs), timeout=PAUSE_POLL_S if (paused or stop["why"]) else PAUSE_POLL_S * 15)
            elif paused or stop["why"]:
                time.sleep(PAUSE_POLL_S)

    log(f"\n[apply] 取数阶段完成：ok={stats['ok']} missing={stats['missing']} "
        f"fail={stats['fail']} defer={stats['defer']}｜{time.time() - t0:.1f} s")
    if stop["why"] and stats["defer"]:
        log(f"⏰ 内层收工（{stop['why']}）：本轮未派 {stats['defer']} 个单元，checkpoint 已逐单元落盘，重跑即续")

    # ---- 第二阶段：逐月补事实层（一天只读改写一次）
    sc = scan_pending(None if not args.root else Path(args.root),
                      symbols=set(args.symbols.split(",")) if args.symbols else None,
                      months=set(args.months.split(",")) if args.months else None)
    days = {d: v for d, v in sc["days"].items() if v["bad"]}
    by_month: dict[str, list[str]] = defaultdict(list)
    for d in days:
        by_month[d[:7]].append(d)
    log(f"\n[fill] 待改日文件 {len(days):,} 个，跨 {len(by_month)} 个月")
    fill_st = Counter()
    t1 = time.time()
    for mon in sorted(by_month):
        if deadline_passed(args.until):
            # 到点就停：`fill_day` 是逐日原子写（先算再 `os.replace`），停在日边界不会留半截文件；
            # 下次重跑靠 `scan_pending` 现扫「还有坏行的日」自然续上，不依赖任何"已完成"标记。
            fill_st["stopped"] = 1
            log(f"⏰ --until {args.until} 到点（{datetime.now():%H:%M}）⇒ fill 阶段收工"
                f"（已处理到 {mon}，剩余月份下次续）")
            break
        cache = mark_cache / f"{mon}.parquet"
        marks_cache: dict[str, dict] = {}
        if cache.is_file():
            import duckdb                                   # noqa: PLC0415
            # 只读本月**待补标的**的缓存行（谓词下推）：月缓存可能装着几十只标的的整月小时线，
            # 而这一轮只用到 `days[d]["bad_syms"]` 里的那几只 —— 原写法整表读 ⇒ H13（2026-11-19）。
            want_syms = sorted({s for d in by_month[mon] for s in days[d]["bad_syms"]})
            if not want_syms:
                want_syms = ["\x00"]                            # 空集也要给出合法谓词（命中 0 行）
            syms_sql = ",".join("'" + s.replace("'", "''") + "'" for s in want_syms)
            con = _conn()
            try:
                for sym, ts, mp in con.execute(
                        f"SELECT symbol, ts, mp FROM read_parquet('{cache.as_posix()}') "
                        f"WHERE symbol IN ({syms_sql})").fetchall():
                    marks_cache.setdefault(sym, {})[(sym, ts)] = float(mp)
            finally:
                con.close()
        # 月档缺失/**有洞**的 (标的,日)：逐日兜底。
        # 🔴 判据必须是"这一天在月档里连一个整点都没有"，**不能只看"该标的整月有没有缓存"**：
        # 月档常有整段缺小时的洞（实测 BTCUSDT 2021-07 月档只有 26 天 × 24 点 = 624 根），
        # 旧写法 `if not marks_cache.get(s)` 把这些洞里的坏行永久留成 unfilled —— 2026-11-19
        # 实测：422 个"原始层可回放"月档的 2,019 行坏值全部因此补不上（回放段增量 0）。
        have_days: dict[str, set[str]] = {}
        for _s, _kv in marks_cache.items():
            have_days[_s] = {_ts.date().isoformat() for (_sym2, _ts) in _kv}
        holes = [(s, d) for d in by_month[mon] for s in days[d]["bad_syms"]
                 if d not in have_days.get(s, ())]
        if holes and args.daily_fallback:
            for s, d in holes:
                m2, info2 = load_day_marks(s, d, _http(), fetch=not args.no_fetch,
                                           write_raw=not args.no_raw)
                fill_st["day_" + info2["mode"]] += 1
                if m2:
                    marks_cache.setdefault(s, {}).update(m2)
                    have_days.setdefault(s, set()).add(d)
        for d in sorted(by_month[mon]):
            if deadline_passed(args.until, None, t0_dt):
                fill_st["stopped"] = 1
                log(f"⏰ --until {args.until} 到点（{datetime.now():%H:%M}）⇒ fill 阶段收工（停在 {d} 之前）")
                break
            r = fill_day(d, marks_cache, root=None if not args.root else Path(args.root),
                         allow_baseline=args.allow_baseline, dry_run=False,
                         filled_dir=st / "mark_filled")
            fill_st["filled"] += r["filled"]
            fill_st["unfilled"] += r["unfilled"]
            fill_st["written"] += r["written"]
            if r["skipped_kind"]:
                fill_st["skipped_kind"] += 1
            if r["err"]:
                fill_st["err"] += 1
            hd.put({"k": f"d:{d}", "day": d, **{k: r[k] for k in
                    ("rows", "bad", "filled", "unfilled", "written", "skipped_kind", "err")}})
            if r["filled"] or r["err"]:
                log(f"  {'✓' if r['written'] else '·'} {d}  补 {r['filled']} 行 / 仍坏 {r['unfilled']} 行"
                    f"{'（' + r['skipped_kind'] + ' 跳过）' if r['skipped_kind'] else ''}"
                    f"{'  ' + r['err'] if r['err'] else ''}")
        log(f"  ── {mon} 完成（累计补 {fill_st['filled']:,} 行，{time.time() - t1:.1f} s）")
        if fill_st["stopped"]:
            break

    log(f"\n[fill] 完成：补 {fill_st['filled']:,} 行｜仍无效 {fill_st['unfilled']:,} 行｜"
        f"写盘文件 {fill_st['written']} 次｜跳过(lake_baseline) {fill_st['skipped_kind']} 个｜"
        f"错误 {fill_st['err']}｜耗时 {time.time() - t1:.1f} s"
        f"{'｜⏰ 到点提前收工（下次续）' if fill_st['stopped'] else ''}")
    if args.json:
        _cli.emit_envelope(CMD, True, data={"plan": pl, "fetch": dict(stats), "fill": dict(fill_st)},
                           msg=f"补 {fill_st['filled']} 行")
    return 3 if (stop["why"] or fill_st["stopped"]) else 0


def _save_marks(cache_dir: Path, mon: str, sym: str, marks: dict) -> None:
    """把某 (标的,月) 的标记价落到月缓存 parquet（列：symbol / ts / mp）。**幂等**：先读旧、按键合并。"""
    import duckdb                                          # noqa: PLC0415
    import pandas as pd                                    # noqa: PLC0415
    p = cache_dir / f"{mon}.parquet"
    key = f"{sym}"
    df = pd.DataFrame([(key, ts, mp) for (_s, ts), mp in marks.items()],
                      columns=["symbol", "ts", "mp"])
    con = _conn()
    tmp = p.with_suffix(".parquet.tmp")
    try:
        if p.is_file():
            src = (f"SELECT symbol, ts, mp FROM ("
                   f"SELECT symbol, ts, mp, 0 AS _pri FROM read_parquet('{p.as_posix()}') "
                   f"WHERE symbol <> '{key.replace(chr(39), chr(39) * 2)}' "
                   f"UNION ALL SELECT symbol, ts, mp, 1 AS _pri FROM df) "
                   f"QUALIFY row_number() OVER (PARTITION BY symbol, ts ORDER BY _pri DESC) = 1")
        else:
            src = "SELECT symbol, ts, mp FROM df"
        con.register("df", df)
        con.execute(f"COPY ({src}) TO '{tmp.as_posix()}' (FORMAT PARQUET)")
        os.replace(tmp, p)
    finally:
        con.close()


# ------------------------------------------------------------------ verify

def _marks_from_raw(sym: str, mon: str, root: Path | None = None) -> dict:
    """从**原始层原样字节**重算该 (标的,月) 的 `{(sym, hour): open}`（零下载；不带缓存、不带 DB）。"""
    d0 = date(int(mon[:4]), int(mon[5:7]), 1)
    payload = RAWLAYER.read("crypto", month_first_day(mon), raw_ident_month(sym))
    if payload is None:
        return {}
    _n, text = A.read_zip_csv(payload, expect_name=A.mark_price_csv_name(sym, d0))
    rows, _dup, _bad = A.parse_mark_price_csv(text, symbol=sym, month=d0)
    return {(r[0], r[1]): float(r[2]) for r in rows}


def _marks_from_raw_day(sym: str, day: str) -> dict:
    payload = RAWLAYER.read("crypto", day, raw_ident_day(sym))
    if payload is None:
        return {}
    d = date.fromisoformat(day)
    _n, text = A.read_zip_csv(payload, expect_name=A.mark_price_day_csv_name(sym, d))
    rows, _dup, _bad = A.parse_mark_price_csv(text, symbol=sym, month=d)
    return {(r[0], r[1]): float(r[2]) for r in rows}


def _mtime_str(p: Path) -> str:
    """`_meta` 文件最后改写时间（判断"attestation 是谁抹掉的"用；取不到就 `—`）。"""
    try:
        return datetime.fromtimestamp(p.stat().st_mtime).strftime("%m-%d %H:%M:%S")
    except OSError:
        return "—"


def cmd_verify(args) -> int:
    st = Path(args.state_dir)
    hd = Ckpt(st / "mark_days.jsonl")
    recs = hd.day_records()
    touched = {d: r for d, r in recs.items() if r["filled"] or r["written"]}
    log(f"checkpoint 里补过的日文件 {len(touched):,} 个（总记录 {len(recs):,}）")
    fails: list[str] = []
    if not touched:
        log("（没有可核对的对象；先跑 --apply）")

    # ① 全局：每个被改日文件 `_meta` 契约键 + attestation 键 + 行数不变
    need_att = ("mark_filled_from", "mark_filled_rows", "mark_unfilled_rows")
    n_meta_bad = 0
    for d, r in sorted(touched.items()):
        meta = read_meta(d, Path(args.root) if args.root else None)
        missing = [k for k in F.META_KEYS if k not in meta]
        if missing:
            fails.append(f"{d}: `_meta` 缺契约键 {missing}")
            n_meta_bad += 1
            continue
        miss_att = [k for k in need_att if k not in meta]
        if miss_att and not r["skipped_kind"]:
            # 区分两种红：① 我们根本没写 attestation（真 bug）② 写过后被别的写方重写抹掉
            #   （`_write_unit_meta` 从零构造 ⇒ 丢未知键；当天 `_meta` 会多出别家的键，如 rows_added/rows_baseline）
            extra = sorted(set(meta) - set(F.META_KEYS) - set(need_att))
            why = (f"（数据面另行抽验；`_meta` 有他方键 {extra} ⇒ 疑似被重写抹掉，"
                   f"mtime={_mtime_str(meta_day_path(d, Path(args.root) if args.root else None))}）"
                   if extra else "（我们没写 attestation —— 真 bug）")
            fails.append(f"{d}: `_meta` 缺 attestation 键 {miss_att}{why}")
            n_meta_bad += 1
            continue
        if meta.get("mark_filled_rows") is not None and r["written"] and \
                int(meta["mark_filled_rows"]) != int(r["filled"]):
            fails.append(f"{d}: `_meta.mark_filled_rows={meta['mark_filled_rows']}` "
                         f"≠ checkpoint filled={r['filled']}")
            n_meta_bad += 1
        if r["rows"] and int(meta.get("rows") or 0) != int(r["rows"]):
            fails.append(f"{d}: `_meta.rows={meta.get('rows')}` ≠ 补前 {r['rows']}（行数不许变）")
            n_meta_bad += 1
        if meta.get("source_kind") != "raw" and not r["skipped_kind"]:
            fails.append(f"{d}: `_meta.source_kind={meta.get('source_kind')}` ≠ raw（不许把可追溯性降级/谎报）")
            n_meta_bad += 1
    log(f"① 契约/meta 核对：{len(touched) - n_meta_bad:,} 个通过，{n_meta_bad} 个红")

    # ② 逐值比对：**只核我们真补过的行**（sidecar 记账），事实层现值 vs 原始层重算值，|Δ| 必须 == 0
    #    🔴 为什么不核"所有有效行"：2024+ 的 mark_price 来自 REST `fundingRate.markPrice`（4 位小数级差异，
    #    Lead 实测 max 7.09e-05）⇒ 拿归档 open 去卡它们必然假红。要卡的是**我们自己写进去的那批**。
    filled_dir = st / "mark_filled"
    sample = int(args.sample or 0)
    picks = [d for d, r in sorted(touched.items()) if r["filled"]]
    step = max(1, len(picks) // max(1, sample)) if sample else 1
    chosen = picks[::step] if sample else picks
    n_cmp = 0
    n_day_bad = 0
    for d in chosen:
        root = Path(args.root) if args.root else None
        cmp_n, day_fails = _verify_one_day(d, root, filled_dir)
        n_cmp += cmp_n
        if day_fails:
            n_day_bad += 1
            fails.extend(day_fails[:5])
        log(f"② {d}: 核 {cmp_n} 行（sidecar 记账的已补行），不一致 {len(day_fails)}")
    log(f"② 逐值比对完成：{len(chosen)} 个日文件、{n_cmp:,} 行（|Δ| 必须恒等于 0；红 {n_day_bad} 个日文件）")

    # ③ 仍无效行数（全库）
    sc = scan_pending(Path(args.root) if args.root else None)
    still = sc["tot"]["rows"]
    log(f"③ 事实层当前仍有 {still:,} 行无效 mark_price（待补/源侧无档）")

    ok = not fails
    if fails:
        log(f"\n🔴 判据红：{len(fails)} 条")
        for f in fails[:40]:
            log("   ✗ " + f)
        if len(fails) > 40:
            log(f"   … 另 {len(fails) - 40} 条（同形态）")
    else:
        log("\n✅ 全部核对通过：`_meta` 契约齐、行数未变、抽样逐值 |Δ|=0")
    if args.json:
        _cli.emit_envelope(CMD, ok, data={"touched_days": len(touched), "sampled": len(chosen),
                                          "compared": n_cmp,
                                          "still_bad_rows": still, "fails": fails[:50]},
                           code="" if ok else "verify_failed", msg="" if ok else f"{len(fails)} 条红")
    return 0 if ok else 1


# ------------------------------------------------------------------ self-test

def _fingerprint(paths: list[Path]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for p in paths:
        try:
            stt = p.stat()
            out[str(p)] = (stt.st_size, stt.st_mtime_ns)
        except OSError:
            out[str(p)] = (-1, -1)
    return out


def cmd_self_test(args) -> int:
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, cond: bool, note: str = "") -> None:
        checks.append((name, bool(cond), note))

    # ① 坏值判据正负例
    chk("坏值判据：NULL 判坏", is_bad_mp(None))
    chk("坏值判据：0 判坏", is_bad_mp(0.0))
    chk("坏值判据：负数判坏", is_bad_mp(-1.5))
    chk("坏值判据：NaN 判坏", is_bad_mp(float("nan")))
    chk("坏值判据：inf 判坏", is_bad_mp(float("inf")))
    chk("坏值判据：正数不判坏", not is_bad_mp(0.0001))
    chk("坏值判据：字符串数不判坏", not is_bad_mp("1.25"))

    # ② 时间闸语义
    chk("窗口：08:25 命中（左闭）", in_pause_window("08:25-11:00", datetime(2026, 1, 1, 8, 25)))
    chk("窗口：11:00 不命中（右开）", not in_pause_window("08:25-11:00", datetime(2026, 1, 1, 11, 0)))
    chk("窗口：跨零点 00:10 命中", in_pause_window("23:30-00:30", datetime(2026, 1, 1, 0, 10)))
    chk("窗口：空串恒不命中", not in_pause_window("", datetime(2026, 1, 1, 0, 0)))
    chk("到点：07:59 < 08:00 未到", not deadline_passed("08:00", datetime(2026, 1, 1, 7, 59)))
    chk("到点：08:00 已到", deadline_passed("08:00", datetime(2026, 1, 1, 8, 0)))
    # 跨零点（与 `加密metrics补史` 同口径；起跑时刻显式钉死 2026-01-01 23:10）
    _t0 = datetime(2026, 1, 1, 23, 10)
    chk("跨夜：23:20 未到次日 08:10", not deadline_passed("08:10", datetime(2026, 1, 1, 23, 20), _t0))
    chk("跨夜：次日 07:59 仍未到", not deadline_passed("08:10", datetime(2026, 1, 2, 7, 59), _t0))
    chk("跨夜：次日 08:10 到点", deadline_passed("08:10", datetime(2026, 1, 2, 8, 10), _t0))
    chk("跨夜：同日 23:00 已过 ⇒ 落到次日（同规则推论）",
        not deadline_passed("23:00", datetime(2026, 1, 1, 23, 20), _t0))

    # ③ 端到端回归 + 负例自证（全程在**系统临时目录**，绝不碰生产事实层、也不在生产 `_state` 下造夹具）
    #    🔴 2026-11-19 门禁「自检覆盖」红：原来夹具根落在 `<state-dir>/_selftest/<ts>`，跑一次
    #    `--self-test` 就真往生产 `_state` 里写文件（同族事故形状）。改为 `tempfile.mkdtemp()`，
    #    跑完 `shutil.rmtree()`；沙箱根变量名同时让静态扫描能识别为"沙箱落点"。
    root = Path(tempfile.mkdtemp(prefix="mark_selftest_"))
    # 🔴 事故形状守卫（2026-11-19 门禁「自检覆盖」同族：缺口账本被写成 184 B / 生产 prune 计划被重写）：
    #    夹具根一旦落回**生产账本目录或仓内任何位置**，跑一次 `--self-test` 就会往真目录里写文件
    #    （哪怕结尾 `rmtree` 删掉，中途被 Ctrl-C 就留垃圾；期间也可能覆盖真账本）。
    #    ⇒ 只允许"系统临时目录之下"，不满足就拒绝运行（rc=3），**不靠人记得**。
    #    ⚠️ 这条守卫是静态扫描抓不到的那类（落点仍是 root 派生变量）的运行时兜底。
    _sd = Path(args.state_dir).resolve()
    _r = root.resolve()
    _tmp = Path(tempfile.gettempdir()).resolve()
    if (_r == _sd or _sd in _r.parents or _r == ROOT or ROOT in _r.parents
            or _tmp not in _r.parents):
        log(f"❌ 自检夹具根不在系统临时目录之下（{_r}）⇒ 拒绝运行："
            f"这正是「自检写生产 / 写仓内」的事故形状"
            f"（要求 root ⊂ {_tmp}，且不得落在 {_sd}）")
        return 3
    fact = root / "funding"
    sym, mon, marks = _find_selftest_source()
    day = f"{mon}-01"
    md = fact / day[:7]
    md.mkdir(parents=True, exist_ok=True)
    if not marks:
        chk("自检前置：原始层有 2024-06 BTCUSDT 标记价月档", False,
            "缺原始层 ⇒ 无法做端到端回归（先跑一次 --apply 或手工落档）")
    else:
        import duckdb                                      # noqa: PLC0415
        con = _conn()
        try:
            hours = sorted(h for (s, h) in marks if s == sym)[:3]
            rows = [(sym, h + timedelta(hours=0), 0.0001, None, "binance") for h in hours]
            rows.append(("ETHUSDT", hours[0], 0.0001, 2345.0, "binance"))    # 一行有效值，必须不被改
            df_rows = rows
            con.execute(
                "CREATE TABLE _t(symbol VARCHAR, funding_time TIMESTAMP, funding_rate DOUBLE, "
                "mark_price DOUBLE, source VARCHAR)")
            for r in df_rows:
                con.execute("INSERT INTO _t VALUES (?,?,?,?,?)", list(r))
            p = md / f"{day}.parquet"
            con.execute(f"COPY _t TO '{p.as_posix()}' (FORMAT PARQUET)")
            con.execute("DROP TABLE _t")
        finally:
            con.close()
        meta = {"source_kind": "raw",
                 # 装作"别的写方留下的闭式算术证据"（F5 靠它判 raw_fuller 的期望行数）
                 "source_detail": "fixture：保留的 4 行 + 本次只新增 0 行",
                 "cover": {"start": day, "end": day},
                 "rows": 4, "sha256": "0" * 64, "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "rebuildable": True, "tool_version": "selftest",
                 "rows_baseline": 4, "rows_added": 0}       # 他方非规范键，必须不被抹掉
        meta_day_path(day, root).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

        r = fill_day(day, {sym: marks}, root=root, filled_dir=root / "filled")
        chk("端到端：3 行坏值全部补上", r["filled"] == 3, f"filled={r['filled']}")
        chk("端到端：有效值行未被计入补丁", r["written"] == 1)
        _sc = root / "filled" / f"{day}.jsonl"
        chk("端到端：sidecar 记了 3 行（verify 只核这些）",
            _sc.is_file() and len(_sc.read_text(encoding="utf-8").strip().splitlines()) == 3)
        m2 = read_meta(day, root)
        chk("端到端：`_meta` 带 attestation",
            m2.get("mark_filled_from") == MARK_SRC_TAG and m2.get("mark_filled_rows") == 3)
        chk("端到端：`_meta` 契约键齐全", all(k in m2 for k in F.META_KEYS))
        chk("端到端：行数不变", int(m2.get("rows") or 0) == 4, f"rows={m2.get('rows')}")
        # 🔴 别人的取证材料必须活下来（2026-11-19 实测抹掉它 ⇒ F5 对 raw_fuller 日误判红 9 条）
        chk("取证保全：他方非规范键 rows_baseline/rows_added 未被抹",
            m2.get("rows_baseline") == 4 and m2.get("rows_added") == 0,
            f"{ {k: m2.get(k) for k in ('rows_baseline', 'rows_added')} }")
        chk("取证保全：老判词（保留的 N 行 / 本次只新增 M 行）仍在且在前",
            str(m2.get("source_detail") or "").startswith("fixture：保留的 4 行")
            and "本次只新增 0 行" in str(m2.get("source_detail") or ""),
            str(m2.get("source_detail") or "")[:60])

        # 负例 1：把补好的值改成 0 ⇒ verify 必须红
        con = _conn()
        try:
            p = fact_day_path(day, root)
            con.execute(f"CREATE TABLE _x AS SELECT * FROM read_parquet('{p.as_posix()}')")
            con.execute(f"UPDATE _x SET mark_price = 0 WHERE symbol='{sym}' "
                        f"AND funding_time = TIMESTAMP '{hours[0]:%Y-%m-%d %H:%M:%S}'")
            con.execute(f"COPY _x TO '{p.as_posix()}' (FORMAT PARQUET)")
            con.execute("DROP TABLE _x")
        finally:
            con.close()
        # 造一份只指向该日的 checkpoint，直接跑 verify 的核心比对
        hd2 = Ckpt(root / "ck.jsonl")
        hd2.put({"k": f"d:{day}", "day": day, "rows": 4, "bad": 3, "filled": 3,
                 "unfilled": 0, "written": 1, "skipped_kind": "", "err": ""})
        n_bad = _selftest_verify_red(root, day, sym)
        chk("负例（mark=0）：verify 判红并点名", n_bad > 0, f"命中 {n_bad} 处")

        # 负例 2：把值挪到上一小时（±5min 错位）⇒ 同样必须红
        con = _conn()
        try:
            p = fact_day_path(day, root)
            con.execute(f"CREATE TABLE _y AS SELECT * FROM read_parquet('{p.as_posix()}')")
            prev = marks[(sym, hours[0] - timedelta(hours=1))] if (sym, hours[0] - timedelta(hours=1)) in marks else 12345.0
            con.execute(f"UPDATE _y SET mark_price = {prev!r} WHERE symbol='{sym}' "
                        f"AND funding_time = TIMESTAMP '{hours[0]:%Y-%m-%d %H:%M:%S}'")
            con.execute(f"COPY _y TO '{p.as_posix()}' (FORMAT PARQUET)")
            con.execute("DROP TABLE _y")
        finally:
            con.close()
        n_bad2 = _selftest_verify_red(root, day, sym)
        chk("负例（错位一小时）：verify 判红并点名", n_bad2 > 0, f"命中 {n_bad2} 处")

        # ④ `--reattest`：被别的写方抹掉的 attestation 要能按账本补回，且**只改 `_meta`**
        #    （2026-11-19 实测 119 个日档在 16:25:38 被抹；属主已改成"非规范键继承"，
        #     但已被抹过的那批不会自己长回来 ⇒ 这个模式就是补它的，不是绕过判据）
        m3 = read_meta(day, root)
        stripped = {k: v for k, v in m3.items()
                    if k not in ("mark_filled_from", "mark_filled_rows", "mark_unfilled_rows")}
        stripped["rows_added"] = 1                       # 模拟"他方重写、只留自己的键"
        meta_day_path(day, root).write_text(json.dumps(stripped, ensure_ascii=False), encoding="utf-8")
        _pq0 = fact_day_path(day, root)
        fp0 = (_pq0.stat().st_size, _pq0.stat().st_mtime_ns)
        st2 = root / "st2"
        st2.mkdir(parents=True, exist_ok=True)
        hd3 = Ckpt(st2 / "mark_days.jsonl")
        hd3.put({"k": f"d:{day}", "day": day, "rows": 4, "bad": 3, "filled": 3,
                 "unfilled": 0, "written": 1, "skipped_kind": "", "err": ""})
        ns = argparse.Namespace(state_dir=str(st2), root=str(root), dry_run=False, json=False)
        rc_att = cmd_reattest(ns)
        m4 = read_meta(day, root)
        fp1 = (_pq0.stat().st_size, _pq0.stat().st_mtime_ns)
        chk("reattest：按账本补回被抹的 attestation",
            rc_att == 0 and m4.get("mark_filled_from") == MARK_SRC_TAG
            and m4.get("mark_filled_rows") == 3, f"rc={rc_att} meta={ {k: m4.get(k) for k in ('mark_filled_from', 'mark_filled_rows')} }")
        chk("reattest：只改 `_meta`，parquet 指纹不变", fp0 == fp1, f"{fp0} → {fp1}")
        chk("reattest：保留他方键（rows_added）不被清掉", m4.get("rows_added") == 1)
        _broken = {k: v for k, v in m4.items() if k != "sha256"}
        meta_day_path(day, root).write_text(json.dumps(_broken, ensure_ascii=False), encoding="utf-8")
        chk("reattest 负例：契约键不齐时拒补并 rc=1", cmd_reattest(ns) == 1)

        # ⑤ `--restore-f5`：我方 upsert 抹掉的**合并写证据**要能按账本算术复原，且只改 `_meta`
        #    （2026-11-19 实测 9 个日档因此被 F5 判红；判据 = 复原后 F5 口径自洽 + parquet 不变）
        (root / "_state").mkdir(parents=True, exist_ok=True)
        (root / "_state" / "source_conflicts.json").write_text(json.dumps(
            {"items": [{"dataset": DS, "day": day, "kind": "raw_fuller", "raw_rows": 4,
                        "lake_rows": 0}]}, ensure_ascii=False), encoding="utf-8")
        m5 = read_meta(day, root)
        m5.pop("rows_baseline", None)
        m5.pop("rows_added", None)                       # 模拟"被从零重写、两键都没了"
        m5["source_detail"] = f"{CMD}：xxx（本次补 30 行）"   # 我方才写进去的文本（无合并写判词）
        m5["rows"] = 13                                   # 文件 = 账本 4 + 合法多出 9
        m5["mark_filled_from"] = MARK_SRC_TAG
        meta_day_path(day, root).write_text(json.dumps(m5, ensure_ascii=False), encoding="utf-8")
        fp2 = (_pq0.stat().st_size, _pq0.stat().st_mtime_ns)
        ns2 = argparse.Namespace(state_dir=str(st2), root=str(root), dry_run=False, json=False)
        chk("restore-f5 前置：复原前 F5 口径不自洽（这天才该被复原）",
            _f5_expected(read_meta(day, root), 4)[0] != 13)
        rc_r = cmd_restore_f5(ns2)
        m6 = read_meta(day, root)
        chk("restore-f5：按 账本 raw_rows + 差 复原两键",
            rc_r == 0 and m6.get("rows_baseline") == 4 and m6.get("rows_added") == 9,
            f"rc={rc_r} base={m6.get('rows_baseline')} add={m6.get('rows_added')}")
        chk("restore-f5：复原后 F5 口径自洽（13 == 4 + 9）", _f5_expected(m6, 4)[0] == 13)
        chk("restore-f5：判词前缀写明「复原」且保留原文本",
            str(m6.get("source_detail") or "").startswith("（复原：")
            and "本次补 30 行" in str(m6.get("source_detail") or ""))
        chk("restore-f5：只改 `_meta`，parquet 指纹不变",
            fp2 == (_pq0.stat().st_size, _pq0.stat().st_mtime_ns))
        chk("restore-f5：幂等（第二遍 0 个待复原）", cmd_restore_f5(ns2) == 0)
        m7 = dict(m6)
        m7.pop("rows_baseline", None)
        m7.pop("rows_added", None)
        m7.pop("mark_filled_from", None)                  # 不是我方写的日档 ⇒ 不许动别人的账
        meta_day_path(day, root).write_text(json.dumps(m7, ensure_ascii=False), encoding="utf-8")
        _rc_skip = cmd_restore_f5(ns2)
        _m7b = read_meta(day, root)
        chk("restore-f5 负例：无 mark_filled_from 的日档一律不复原（仍不自洽也不碰）",
            _rc_skip == 0 and "rows_baseline" not in _m7b
            and _f5_expected(_m7b, 4)[0] != 13,
            f"rc={_rc_skip} base={_m7b.get('rows_baseline')}")
        # Lead 2026-11-19 要求：**账本里没有这一条 ⇒ 必须拒补 rc=1**（不许凭空造两键）
        ns3 = argparse.Namespace(state_dir=str(st2), root=str(root), dry_run=False, json=False,
                                 day="1999-01-01")
        _rc_noledger = cmd_restore_f5(ns3)
        _m7c = read_meta(day, root)
        chk("restore-f5 负例：账本没有该日 ⇒ 拒补 rc=1 且不动 `_meta`",
            _rc_noledger == 1 and "rows_baseline" not in _m7c, f"rc={_rc_noledger}")

    # ④ dry-run 真只读：事实层文件 (size, mtime_ns) + checkpoint 全不变
    sc = scan_pending()
    sample_days = [d for d, v in sc["days"].items() if v["bad"]][:5]
    paths = [fact_day_path(d) for d in sample_days]
    paths.append(Path(args.state_dir) / "mark_ck.jsonl")
    before = _fingerprint(paths)
    t0 = time.time()
    cmd_apply(argparse.Namespace(**{**vars(args), "dry_run": True, "limit": 1,
                                   "until": "", "pause_window": "", "json": False}))
    after = _fingerprint(paths)
    chk("dry-run：事实层文件与 checkpoint 指纹不变", before == after,
        f"{[k for k in before if before[k] != after.get(k)]}")
    chk("dry-run：耗时合理（< 600 s）", time.time() - t0 < 600, f"{time.time() - t0:.1f} s")

    ok = all(c for _n, c, _x in checks)
    for name, cond, note in checks:
        log(f"  {'✅' if cond else '❌'} {name}" + (f"  [{note}]" if note and not cond else ""))
    log(f"\n{'✅ 自检通过' if ok else '❌ 自检失败'}：{sum(1 for _n, c, _x in checks if c)}/{len(checks)} 例")
    # 沙箱根用完即删（`tempfile.mkdtemp` 的系统临时目录，不清会积垃圾；生产 `_state` 全程没碰）
    try:
        if args.root:                                        # 用户显式给了 `--root` ⇒ 那是他的目录，不删
            log(f"（--root 由调用方给定，未清理：{root}）")
        else:
            shutil.rmtree(root, ignore_errors=True)
    except Exception:                                        # noqa: BLE001
        pass
    if args.json:
        _cli.emit_envelope(CMD, ok,
                           data={"checks": [{"name": n, "ok": c, "note": x} for n, c, x in checks]},
                           code="" if ok else "selftest_failed")
    return 0 if ok else 1


def _find_selftest_source() -> tuple[str, str, dict]:
    r"""从**已有原始层**里挑一个能用来做端到端回归的 (标的, 月)（自检不许联网、不许依赖某个写死的月份）。"""
    base = Path(RAWLAYER.RAW_ROOT) / "crypto"
    cands = sorted(base.glob("*-01/*.markPriceKlines.1h.gz"))
    for p in cands:
        name = p.name[: -len(".markPriceKlines.1h.gz")]
        mon = p.parent.name[:7]
        try:
            m = _marks_from_raw(name, mon)
        except Exception:                                   # noqa: BLE001
            continue
        if len(m) >= 48:
            return name, mon, m
    return "", "", {}


def _verify_one_day(day: str, root: Path | None, filled_dir: Path) -> tuple[int, list[str]]:
    r"""核对一天：**只核 sidecar 记账的"我们补过的行"**，事实层现值必须与原始层归档 `open` **逐值 |Δ| == 0**。

    🔴 为什么不核"所有有效行"：2024+ 的 `mark_price` 来自 REST `fundingRate.markPrice`（与归档 open 存在
    4 位小数级差异，Lead 实测 max 7.09e-05）⇒ 拿归档去卡它们必然假红。要卡的是**我们自己写进去的那批**。

    fail-closed：日文件有 `filled` 记账但**没有 sidecar** ⇒ 直接判红（否则"没记账"会伪装成"核过了"）。
    """
    src = filled_dir / f"{day}.jsonl"
    if not src.is_file():
        return 0, [f"{day}: 缺 sidecar 记账（mark_filled/{day}.jsonl）⇒ 无法逐值核对（fail-closed）"]
    want: dict[tuple[str, str], float] = {}
    for line in src.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        sym, ts, val = json.loads(line)
        want[(sym, ts)] = float(val)
    p = fact_day_path(day, root)
    if not p.is_file():
        return 0, [f"{day}: 事实层文件不存在（{p}）"]
    con = _conn()
    try:
        # 只读 sidecar 记过的那几只标的（谓词下推）：一天的事实层装全市场几百只，
        # 我们要核的通常只有几行 —— 原写法整表读 ⇒ H13 无界读（2026-11-19）。
        want_syms = sorted({k[0] for k in want}) or ["\x00"]
        syms_sql = ",".join("'" + s.replace("'", "''") + "'" for s in want_syms)
        rows = con.execute(
            f"SELECT symbol, funding_time, mark_price FROM read_parquet('{p.as_posix()}') "
            f"WHERE symbol IN ({syms_sql})").fetchall()
    finally:
        con.close()
    got = {(s, f"{ts:%Y-%m-%d %H:%M:%S}"): mp for s, ts, mp in rows}
    n_cmp = 0
    fails: list[str] = []
    for (sym, ts), exp in sorted(want.items()):
        n_cmp += 1
        if (sym, ts) not in got:
            fails.append(f"({sym}, {day}): sidecar 记了 {ts} 但事实层没这一行")
            continue
        cur = got[(sym, ts)]
        if cur is None or abs(float(cur) - exp) != 0.0:
            fails.append(f"({sym}, {day}) @ {ts}: 事实层 mark_price={cur!r} ≠ 归档 open={exp!r}")
    return n_cmp, fails[:50]


def _selftest_verify_red(root: Path, day: str, sym: str) -> int:
    r"""自检用：在临时根目录上跑 `_verify_one_day`，返回不一致条数（>0 即判据工作正常）。"""
    filled_dir = root / "filled"
    _n, fails = _verify_one_day(day, root, filled_dir)
    for f in fails:
        log(f"      ✗ {f}")
    return len(fails)


# ------------------------------------------------------------------ CLI

def cmd_reattest(args) -> int:
    """只补 `_meta` 的 attestation 三键（**不碰 parquet、不取数**）。

    为什么需要它：`_write_unit_meta` 曾经每次从零构造 `_meta` ⇒ 别人重写同一单元会把
    我们写过的 `mark_filled_from/mark_filled_rows/mark_unfilled_rows` 抹掉（2026-11-19 实测
    119 个日档在 16:25:38 被抹，**数据本身完好**）。属主已改成"非规范键从旧 `_meta` 继承"，
    但被抹过的那批不会自己长回来 —— 本模式按**账本**（`mark_days.jsonl` 的逐日 filled/unfilled）
    把证据补回去，口径与当时写盘一致，不重算、不猜值。
    """
    st = Path(args.state_dir)
    hd = Ckpt(st / "mark_days.jsonl")
    recs = hd.day_records()
    need = ("mark_filled_from", "mark_filled_rows", "mark_unfilled_rows")
    root = Path(args.root) if args.root else None
    n_have = n_patch = n_skip = 0
    patched: list[str] = []
    for d, r in sorted(recs.items()):
        if not r["filled"]:
            continue
        mp = meta_day_path(d, root)
        meta = read_meta(d, root)
        # 契约键先查：连 8 个规范键都不齐 ⇒ 这份 `_meta` 本身坏了，不许往上"补证据"（先修契约）
        miss_canon = [k for k in F.META_KEYS if k not in meta]
        if miss_canon:
            log(f"  跳过 {d}：`_meta` 连契约键都不齐 {miss_canon}（不许凭空造）")
            n_skip += 1
            continue
        if all(k in meta for k in need):
            n_have += 1
            continue
        if args.dry_run:
            log(f"  [dry-run] 将给 {d} 补 attestation（filled={r['filled']} unfilled={r['unfilled']}）")
            n_patch += 1
            patched.append(d)
            continue
        new = dict(meta)
        new["mark_filled_from"] = MARK_SRC_TAG
        new["mark_filled_rows"] = int(r["filled"])
        new["mark_unfilled_rows"] = int(r["unfilled"])
        F.atomic_write_json(mp, new)
        n_patch += 1
        patched.append(d)
    log(f"\n[reattest] 已有证据 {n_have} 个｜本次补 {n_patch} 个｜跳过 {n_skip} 个"
        f"{'（dry-run，未写盘）' if args.dry_run else ''}")
    if patched and not args.dry_run:
        log("  补的是：" + "、".join(patched[:12]) + (f" … 共 {len(patched)} 个" if len(patched) > 12 else ""))
    okk = n_skip == 0
    if args.json:
        _cli.emit_envelope(CMD, okk, data={"already": n_have, "patched": n_patch,
                                           "skipped": n_skip, "days": patched[:200]},
                           code="" if okk else "reattest_skipped",
                           msg="" if okk else f"{n_skip} 个单元契约键不齐、未补")
    return 0 if okk else 1


def _conflict_items(root: Path | None) -> list[dict]:
    """读差异账本 `<FACT_ROOT>\\crypto\\_state\\source_conflicts.json`（只读）。"""
    base = Path(root) if root else Path(F.FACT_CRYPTO)
    p = base / "_state" / "source_conflicts.json"
    if not p.is_file():
        return []
    doc = json.loads(p.read_text(encoding="utf-8"))
    return doc.get("items") or doc.get("conflicts") or []


_F5_KEEP = re.compile(r"保留的\s*([\d,]+)\s*行")
_F5_ADD = re.compile(r"本次只新增\s*([\d,]+)\s*行")


def _f5_expected(md: dict, base_rows: int) -> tuple[int, str]:
    """**逐字镜像** `加密事实层质检.py:631 f5_expected_rows` 的三级口径。

    为什么要在落地侧再写一遍：落地脚本 import 质检模块会造成 落地→质检 的反向依赖
    （分层体检会当跨层引用记一笔）。这里只复刻**同一条算术**，并靠 `--restore-f5` 的
    结果被质检脚本真判绿来对拍（判据见 docstring 判据 ⑥）。
    ① 结构化字段 `rows_baseline + rows_added` → ② `source_detail` 的两句判词 →
    ③ 都没有 ⇒ 严格等于账本基数列。
    """
    b, a = md.get("rows_baseline"), md.get("rows_added")
    if isinstance(b, int) and isinstance(a, int):
        return b + a, "结构化 rows_baseline+rows_added"
    txt = str(md.get("source_detail") or "")
    m1, m2 = _F5_KEEP.search(txt), _F5_ADD.search(txt)
    if m1 and m2:
        return (int(m1.group(1).replace(",", "")) + int(m2.group(1).replace(",", "")),
                "source_detail 判词")
    return int(base_rows), "账本基数列（无合并写证据 ⇒ 严格等式）"


def cmd_restore_f5(args) -> int:
    """复原被我方 upsert 抹掉的**合并写证据**（`raw_fuller`/`raw_only` 单元）。

    背景（2026-11-19 实测）：`fill_day` 走 `archive_fact_upsert`，其 `_write_unit_meta`
    从零重写 `_meta` ⇒ 抹掉别人为"归档并集写"留下的 `rows_baseline/rows_added` **和**
    `source_detail` 里「保留的 N 行 + 本次只新增 M 行」⇒ F5（`加密事实层质检`）退到
    "严格等于账本 raw_rows"，把**合法多出的行**判红（实测 9 个日档，全是 2026-10-23~31，
    每天多 9 行 = 4 只退市/清算标的从 vision 月档回填）。

    本模式只改 `_meta`：`rows_baseline := 账本 raw_rows`、`rows_added := 文件行数 − raw_rows`，
    并在 `source_detail` **前缀**写明"复原"，把原文本原样留在后面。算术唯一解（文件行数已知、
    账本 raw_rows 已知），不重算数据、不碰 parquet、不取数。
    **前置**：该日必须带 `mark_filled_from`（证明它确实被我方改写过的日档，不是别人的账）。
    """
    root = Path(args.root) if args.root else None
    only_day = str(getattr(args, "day", "") or "").strip()
    items = _conflict_items(root)
    if only_day:
        # 点名单日：账本必须真有这一条（否则就是"凭空造证据"，直接拒）
        hit = [it for it in items if it.get("dataset") == DS and str(it.get("day") or "")[:10] == only_day
               and it.get("kind") in ("raw_fuller", "raw_only")]
        if not hit:
            log(f"✗ 拒补：差异账本里没有 {DS}/{only_day} 的 raw_fuller/raw_only 条目 "
                f"（不许凭空造两键）")
            if args.json:
                _cli.emit_envelope(CMD, False, data={"day": only_day, "refused": "not_in_ledger"},
                                   code="refused_no_ledger",
                                   msg="账本没有该日，拒绝复原")
            return 1
    if not items:
        log("差异账本不存在或为空 ⇒ 无需复原")
        if only_day:
            log(f"✗ 拒补：差异账本不存在，无法证明 {only_day} 的基线行数")
            return 1
        return 0
    staged: list[dict] = []
    for it in items:
        if it.get("dataset") != DS:
            continue
        kind = it.get("kind")
        if kind not in ("raw_fuller", "raw_only"):
            continue
        day = str(it.get("day") or "")[:10]
        if only_day and day != only_day:
            continue
        base = int(it.get("raw_rows") or 0)
        md = read_meta(day, root)
        if not md:
            continue
        have = int(md.get("rows") or -1)
        want, how = _f5_expected(md, base)
        if have == want:
            continue                       # 已经是绿的，不碰
        if not md.get("mark_filled_from"):
            log(f"  跳过 {day}：无 mark_filled_from（不是我方改写 ⇒ 证据不是我抹的）")
            continue
        if have < base:
            log(f"  跳过 {day}：文件 {have} < 账本 raw_rows {base}（不是'并集更多'形态）")
            continue
        staged.append({"day": day, "kind": kind, "have": have, "base": base,
                       "add": have - base, "how": how, "md": md})
    if not staged:
        log("[restore-f5] 没有需要复原的日档（F5 口径已自洽）")
        return 0
    if args.dry_run:
        for s in staged:
            log(f"  [dry-run] {s['day']}（{s['kind']}）将写 rows_baseline={s['base']} "
                f"rows_added={s['add']}（现 rows={s['have']}，{s['how']}）")
        log(f"[restore-f5] 待复原 {len(staged)} 个日档（dry-run，未写盘）")
        return 0
    bak = Path(args.state_dir) / "f5_meta_backup"
    bak.mkdir(parents=True, exist_ok=True)
    n_ok = 0
    for s in staged:
        d = s["day"]
        mp = meta_day_path(d, root)
        (bak / f"{d}_meta.json").write_text(
            json.dumps(s["md"], ensure_ascii=False, indent=1), encoding="utf-8")
        new = dict(s["md"])
        new["rows_baseline"] = s["base"]
        new["rows_added"] = s["add"]
        note = (f"（复原：合并写证据于 2026-11-19 因 {CMD} 的 upsert 重写 `_meta` 丢失；"
                f"按 账本 raw_rows={s['base']} + 差 {s['add']} 复原，原判词未能留存）")
        new["source_detail"] = note + "｜" + str(s["md"].get("source_detail") or "")
        F.atomic_write_json(mp, new)
        n_ok += 1
        log(f"  复原 {d}（{s['kind']}）：rows_baseline={s['base']} rows_added={s['add']}")
    log(f"\n[restore-f5] 复原 {n_ok} 个日档｜备份在 {bak}")
    if args.json:
        _cli.emit_envelope(CMD, True,
                           data={"restored": n_ok, "days": [s["day"] for s in staged],
                                 "backup": str(bak)},
                           msg="")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="加密mark补史.py", add_help=False,
        description="把 funding.mark_price 的历史空洞用 Vision markPriceKlines 月档/日档补齐（只写原始层+事实层）")
    p.add_argument("--plan", action="store_true", help="只出待办清单（不联网、不写盘）")
    p.add_argument("--apply", action="store_true", help="取数 + 补事实层（幂等、可续跑）")
    p.add_argument("--verify", action="store_true", help="核对：抽样逐值 |Δ|=0 + `_meta` 契约 + 行数不变")
    p.add_argument("--reattest", action="store_true",
                   help="只补 `_meta` 的 attestation 三键（按账本，不碰 parquet、不取数）")
    p.add_argument("--restore-f5", action="store_true", dest="restore_f5",
                   help="复原被我方 upsert 抹掉的合并写证据（rows_baseline/rows_added + 判词前缀）")
    p.add_argument("--day", default="", help="配合 --restore-f5 只处理某一天（账本无该日 ⇒ 拒补 rc=1）")
    p.add_argument("--self-test", action="store_true", help="判据自证（正负例 + 端到端 + 只读性）")
    p.add_argument("--dry-run", action="store_true", help="真只读：打印动作，不联网不写盘")
    p.add_argument("--workers", type=int, default=12, help="并发线程数（默认 12，建议 12~16）")
    p.add_argument("--budget", type=float, default=6 * 3600.0, help="每线程 HTTP 预算秒（默认 6h）")
    p.add_argument("--sample", type=int, default=20, help="verify 抽样日文件数（默认 20）")
    p.add_argument("--symbols", default="", help="只处理这些标的（逗号分隔）")
    p.add_argument("--months", default="", help="只处理这些月（逗号分隔，YYYY-MM）")
    p.add_argument("--limit", type=int, default=0, help="只处理前 N 个 (标的,月)（抽样/冒烟用）")
    p.add_argument("--until", default="", help="到点优雅收（HH:MM；已解析完整的单元照常入库）")
    p.add_argument("--pause-window", default=DEFAULT_PAUSE_WINDOW,
                   help=f"暂停窗（默认 {DEFAULT_PAUSE_WINDOW}）；窗口内不派新单")
    p.add_argument("--state-dir", default=str(STATE_DIR), help="账本/缓存目录")
    p.add_argument("--root", default="", help="事实层根目录覆盖（只给自检/演练用）")
    p.add_argument("--out", default="", help="--plan 的 json 落盘路径")
    p.add_argument("--allow-baseline", action="store_true",
                   help="允许改 `_meta.source_kind=lake_baseline` 的日文件（会降级为不改 kind 的 merge 写；"
                        "需属主给 archive_fact_merge 加 attest 后才建议用）")
    p.add_argument("--daily-fallback", dest="daily_fallback", action="store_true", default=True,
                   help="月档缺小时时用日档兜底（默认开，与生产链第二跳一致）")
    p.add_argument("--no-daily", dest="daily_fallback", action="store_false", help="关掉日档兜底")
    p.add_argument("--no-fetch", action="store_true", help="只用原始层回放，不联网")
    p.add_argument("--no-raw", action="store_true", help="不写原始层（只给自检用）")
    p.add_argument("--mem-every", type=int, default=900, help="内存检查周期秒（默认 900）")
    p.add_argument("--json", action="store_true", help="机器接口（envelope schema=1，走 stdout）")
    p.add_argument("--help", "-h", action="store_true", help="帮助")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    p = build_parser()
    args = p.parse_args(argv)
    if args.help or not any((args.plan, args.apply, args.verify, args.reattest,
                             args.restore_f5, args.self_test)):
        print(__doc__)
        return 0 if args.help else 2
    # 参数合法性早失败（fail-closed）
    try:
        parse_windows(args.pause_window)
        if args.until:
            parse_hhmm(args.until)
    except ValueError as ex:
        log(f"✗ 参数错：{ex}")
        return 2
    if args.plan:
        pl = build_plan(None if not args.root else Path(args.root),
                        symbols=set(args.symbols.split(",")) if args.symbols else None,
                        months=set(args.months.split(",")) if args.months else None)
        print_plan(pl)
        if args.out:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(pl, ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"\n已写 {out}（{out.stat().st_size:,} 字节）")
        if args.json:
            _cli.emit_envelope(CMD, True, data=pl)
        return 0
    if args.apply:
        return cmd_apply(args)
    if args.verify:
        return cmd_verify(args)
    if args.restore_f5:
        return cmd_restore_f5(args)
    if args.reattest:
        return cmd_reattest(args)
    return cmd_self_test(args)


if __name__ == "__main__":
    raise SystemExit(main())
