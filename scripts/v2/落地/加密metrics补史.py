# -*- coding: utf-8 -*-
r"""加密 `metrics_5m` **全史回补**（原始层 → 事实层；**不写业务层**）。

## 为什么有这个脚本（2026-11-18 加急；老板：「加密历史维度补全要加急，我有研究需求」）

业务层 `crypto` 里 `open_interest` / `long_short` / `taker_ratio` 只有 **2026-09-03 起 76 天**、
`metrics_5m` 只有 **2026-10-12 起 35 天**。根因不是"取数失败"，是**源侧只有 30 天滚动窗**：
REST `/futures/data/*` 只回 30 天，全史只存在于 Binance Vision 静态归档。
日更链（`加密日更.py` / `加密归档源.py`）只覆盖"最近可补的窗口"，**从没接过全史回补**。

实测口径（2026-11-18，别凭印象）：
  · **月档不存在**：`…/monthly/metrics/BTCUSDT/BTCUSDT-metrics-2023-01.zip` ⇒ HTTP 404（2020-09 也 404）
    ⇒ metrics **只能按日档**，一天一个 zip；
  · 日档：`https://data.binance.vision/data/futures/um/daily/metrics/<SYM>/<SYM>-metrics-YYYY-MM-DD.zip`
    zip 内单个 CSV（288 根 5m + 表头）；`create_time` 是 **UTC naive** 的 `YYYY-MM-DD HH:MM:SS`；
  · **归档起始日逐标的、逐日不同**（实测：BTCUSDT 2020-09-01 有、2020-08-01 无；
    ETHUSDT 2021-12-01 有、2021-09-01 无）⇒ "上游没有"必须逐 (标的,日) 记录，**不许静默跳过**；
  · **2020~2021 的日档每行重复两遍**（实测 2020-09-01 / 2020-10-01 都是 576 行 = 288 唯一时间戳）
    ⇒ 解析必须去重（复用 `加密归档源.parse_metrics_csv` 的 `_dedupe`，同键不同值仍拒）。

## 本脚本做什么（三层架构里的前两层）

    ① 取 zip 原始字节 → 原始层 `<RAW_ROOT>\crypto\<YYYY-MM-DD>\<SYM>.metrics.gz`
       （**复用** `加密归档源` 的 URL/成员名/解析口径 = 唯 一份清洗，不另造第二套）；
    ② 解析出的行 → 事实层 `<FACT_ROOT>\crypto\metrics_5m\<YYYY-MM>\<YYYY-MM-DD>.parquet`
       （`<RAW_ROOT>` / `<FACT_ROOT>` = `scripts\v2\路径.py` 的两个常量；**本文件不写盘符**）
       （**复用** `加密归档源.sync_metrics_fact` → `加密事实层.archive_fact_upsert`：
        按 `(symbol, period, ts)` 键并入 + 缩水守卫 + 原子写 + `_meta` 契约）；
    ③ checkpoint（JSONL）+ 覆盖率表 + 可复算的抽样对账。

**业务层（ducklake_crypto_v2）不在本脚本范围内**：装载要等 `加密重建.py` 的"行级 src"
与统计族四列修复落地、由 Lead 放行（工单 §4 写权）。

## 幂等与断点续跑

  · 判"做完"只认 **checkpoint `status=ok|ok_short` + 原始层文件真实存在**（不信单一账本）；
  · checkpoint 说 ok 但原始层被删 ⇒ 重取（自愈）；原始层在、checkpoint 没记 ⇒ **从原始层回放**
    （不重复下载，防"崩在事实层落盘前"这类半截状态）；
  · 事实层是**键级并入**，同一批跑第二遍行数不变（幂等判据见 `verify`）。

## 并发与资源

  · 每线程一个 `_cryptosrc.HttpClient`（各自 Session；代理只认 `ADATA_CRYPTO_PROXY`）——
    `requests.Session` 不保证跨线程安全，共享一个 Session 迟早出"串包/超时"的假故障；
  · 原始层写入用**全局锁**串行：`原始层.write` 会向 `raw\crypto\_index\<日>.idx.jsonl`
    **追加**一行，多线程并发追加会丢/串行（同一天 20 个标的都写同一个索引文件）；
  · 默认 `--workers 14`（Lead 实测：串行 0.89 文件/s、8 线程 5.48、**16 线程 8.12**、32 线程反而 3.98）；
  · 长任务每 15 分钟调一次 `内存守卫.py --check`，逼近红线**立刻停手**（收尾当前批、刷事实层、落 checkpoint）。

## 判据（能变红，见 `verify` / `neg-test`）

  ① 网格完整性：一个"完整日"必须是 288 个 `5m` 时间戳；缺/多 ⇒ 该 (标的,日) 记 `ok_short` 并在覆盖表**点名**；
  ② 抽样对账：事实层该 (标的,月) 行数 == 该月各日 zip 的唯一 `create_time` 数之和（3 个样本，逐日列出）；
  ③ 负例（`neg-test`）：把真实 zip 截成 100 行 ⇒ 校验必须**变红并点名**该 (标的,日)；
  ④ 幂等：同一批跑两遍 ⇒ 原始层/事实层文件数与行数不变、`skipped` 增加。

## 用法

    %PY% scripts\v2\落地\加密metrics补史.py plan                     # 只出计划/预算，不取数
    %PY% scripts\v2\落地\加密metrics补史.py run  --workers 14        # 全量（断点续跑）
    %PY% scripts\v2\落地\加密metrics补史.py run  --symbols BTCUSDT --to 2023-01-10   # 单只验证
    %PY% scripts\v2\落地\加密metrics补史.py verify                   # 覆盖率 + 抽样对账
    %PY% scripts\v2\落地\加密metrics补史.py neg-test                 # 负例（必须红）
    %PY% scripts\v2\落地\加密metrics补史.py coverage --deep          # 逐日全量对账（慢）

退出码：0 全绿 / 1 有红（verify 的缺口、neg-test 没变红、run 有失败且 `--strict`）/
        2 参数错 / 3 内存停手（可续跑）。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------- 路径与依赖

HERE = Path(__file__).resolve()
V2 = HERE.parents[1]                       # scripts\v2
LAND = V2 / "落地"
for _p in (str(V2), str(LAND)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _cryptosrc as CS                    # noqa: E402  （代理/重试/预算的唯一实现）
import 原始层 as RAW                     # noqa: E402  （原始层写入的唯一实现）
import 加密归档源 as A                     # noqa: E402  （URL/成员名/解析/事实层桥的唯一实现）
from 路径 import ROOT, FACT_ROOT           # noqa: E402  （盘符/根目录的单一来源，见 路径.py）

PY = sys.executable
WS_DEFAULT = ROOT / "工作区" / "加密历史维度补全_20261118"
EVID_DEFAULT = WS_DEFAULT / "top20_quote_volume_20261116.json"
FACT_DIR = FACT_ROOT / "crypto" / "metrics_5m"

DOMAIN = CS.RAW_DOMAIN                     # "crypto"
GRID_N = 288                               # 一天 288 根 5m
ST_RAW_OK = 288

#: REST 滚动窗时代的起点（`/futures/data/metrics` 只有 30 天窗；2026-10-12 起日更链在用）。
#: 本脚本若把这段日子重取，`archive_fact_upsert(replace=False)` 的"新值覆盖旧值"会让
#: taker 列由 REST 语义变成 Vision 语义（Vision 的 taker 是**尾随一桶**，见 docs §9）
#: ⇒ verify 里单独统计"Vision 叠加天数"，让这层语义差在覆盖表上可见。
REST_ERA_START = date(2026, 10, 12)

#: REST 滚动窗长度（天）。verify 用它标「取数当时仍在窗内 ⇒ 该天的 taker 列已被 Vision 覆盖」。
#: 事后无法从事实层反推某天原先是哪个源（`source` 列是同一常量），所以只能按窗口位置标的。
REST_WINDOW_D = 30

#: 判据/统计用的状态口径
OK_STATES = ("ok", "ok_short")


def log(msg: str) -> None:
    print(msg, flush=True)


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def ident_of(sym: str) -> str:
    r"""原始层 ident = `<norm_symbol>.metrics` —— **与日更链写的那一份逐字节相同**。

    🔴 2026-11-19 修正（原来用 `加密归档源.symbol_ident` 即 percent-token）：纯 ASCII 符号
    两种写法逐字节相同，但**非 ASCII（CJK 名 meme）会分叉** —— 日更链在
    `加密归档源.py:1657` 写的是 `f"{sym}.metrics"`（中文原名，实测 `raw\crypto\2026-11-10`
    等日目录里就有 5 个 CJK 名文件），而 token 形态是 `%E7%89%9B...`。分叉的后果是
    **同一 (标的,日) 在原始层出现两个文件**（重复下载 + 索引两行 + 覆盖统计双计）。
    ⇒ 本脚本一律跟写方对齐：裸符号名（`norm_symbol` 只做去空白/校验/ASCII 大写）。
    """
    return f"{A.norm_symbol(sym)}.metrics"


def days_desc(lo: date, hi: date) -> list[date]:
    """降序日列表（**新的先补**：研究最需要的是近期数据，中途停也有价值）。"""
    out, cur = [], hi
    while cur >= lo:
        out.append(cur)
        cur -= timedelta(days=1)
    return out


def parse_date(s: str) -> date:
    return A.parse_day(s)


# ---------------------------------------------------------------- 时间闸（--until / --pause-window）
#
# 为什么要有这两个闸（Lead 2026-11-19 批）：本脚本会**写事实层**，而日更链在
# 08:30（cryptobatch b0~b1，约 100 min）、11:15、15:15 三个时刻也在写同一棵
# `fact\crypto\metrics_5m` 树 —— `archive_fact_upsert` 是"读改写 + 原子替换"，
# 两个进程同一天并发会互相覆盖。所以：
#   · `--pause-window`：窗口内**不派新单**，但不打断已在写的文件（写文件是原子的，
#     半路掐断只会白跑一次，不会写坏数据）；
#   · `--until HH:MM`：到点**优雅收工** —— 在飞的任务写完、checkpoint 逐单元落盘、
#     已解析完整的单元照常入库（每个 (标的,日) 要么整档 288 根、要么是明确的短档），
#     但**不会有半截文件**（文件级解析失败的行根本不进缓冲区）；rc=0 并明写"剩 N 单元"。
#
# 两个函数都接受 `now` 参数（而不是内部取时钟）⇒ 自检可以钉死时刻做红例，
# 不需要真的等到那个点，也不会因为跑测试而写盘。

PAUSE_POLL_S = 2.0                          # 暂停窗口/到点检查的轮询粒度（秒）
DEFAULT_PAUSE_WINDOW = "08:25-11:00,11:10-11:40,15:10-15:45"


def parse_hhmm(s: str) -> tuple[int, int]:
    """`HH:MM` → (时, 分)。非法输入抛 ValueError（宁可炸也不静默当 0 点）。"""
    txt = (s or "").strip()
    if not re.fullmatch(r"\d{1,2}:\d{2}", txt):
        raise ValueError(f"时间格式必须是 HH:MM，收到 {s!r}")
    hh, mm = txt.split(":")
    h, m = int(hh), int(mm)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"时间越界：{s!r}")
    return h, m


def parse_windows(spec: str) -> list[tuple[int, int, int, int]]:
    """`08:25-11:00,15:10-15:45` → [(8,25,11,0), (15,10,15,45)]；空串 = 不暂停。"""
    out: list[tuple[int, int, int, int]] = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" not in part:
            raise ValueError(f"暂停窗口必须写成 起-止（如 08:25-11:00），收到 {part!r}")
        lo, hi = part.split("-", 1)
        h1, m1 = parse_hhmm(lo)
        h2, m2 = parse_hhmm(hi)
        out.append((h1, m1, h2, m2))
    return out


def in_pause_window(spec: str, now: datetime) -> bool:
    """`now` 是否落在任一暂停窗口内（**左闭右开**；支持跨零点，如 `23:30-00:30`）。"""
    cur = now.hour * 60 + now.minute
    for h1, m1, h2, m2 in parse_windows(spec):
        lo, hi = h1 * 60 + m1, h2 * 60 + m2
        if lo == hi:                        # 起止相同 = 全天停（显式意图，不是笔误保护）
            return True
        if lo < hi:
            if lo <= cur < hi:
                return True
        elif cur >= lo or cur < hi:          # 跨零点
            return True
    return False


def deadline_passed(until: str, now: datetime,
                    started_at: datetime | None = None) -> bool:
    """`--until` 是否已到点。空串 = 不设到点。判据是「到点即停新单」，**不截断在飞的**。

    🔴 **跨零点语义（2026-11-19 修，实测踩过）**：到点时刻按「**起跑时刻**所在的那一天"最近的将来"」
    解释 —— `--until` 只给时分、没有日期维度，所以必须先定"哪一天"：

    · 起跑 11:40、`--until 15:05` ⇒ 今天 15:05（同日，正常用法）；
    · 起跑 23:10、`--until 08:10` ⇒ **明天** 08:10（跨夜用法：跑一整夜、早上收工）；
    · 起跑 23:10、`--until 23:00` ⇒ 明天 23:00（同一条规则的自然推论：23:00 已经过去）。

    旧实现是裸比较 `(now.hour, now.minute) >= (hh, mm)` ⇒ **跨夜用法一启动就判"到点"、0 单元**，
    而 `--until 08:10` 这种命令正是"跑过夜"的常态写法 ⇒ 静默空转。回归见 `selftest-window` A 段。
    """
    if not (until or "").strip():
        return False
    hh, mm = parse_hhmm(until)
    start = started_at or now
    deadline = datetime.combine(start.date(), datetime.min.time()).replace(hour=hh, minute=mm)
    if (hh, mm) < (start.hour, start.minute):      # 已经过去的时分 ⇒ 落到次日
        deadline += timedelta(days=1)
    return now >= deadline


def seconds_to_window_end(spec: str, now: datetime) -> float:
    """距离出窗还有多少秒（不在窗内返回 0）—— 只用于把轮询步长压到"出窗即醒"。"""
    if not in_pause_window(spec, now):
        return 0.0
    cur = now.hour * 3600 + now.minute * 60 + now.second
    ends: list[float] = []
    for h1, m1, h2, m2 in parse_windows(spec):
        lo, hi = h1 * 3600 + m1 * 60, h2 * 3600 + m2 * 60
        if lo == hi:                              # 起止相同 = 全天停
            return float(PAUSE_POLL_S)
        c = cur
        if lo > hi:                               # 跨零点：把"今天"搬到 hi 之后
            if cur < hi:
                c = cur + 86400
            hi += 86400
        if lo <= c < hi:
            ends.append(float(hi - c))
    return min(ends) if ends else float(PAUSE_POLL_S)


def probe_grid(payload: bytes, sym: str, day: date) -> dict:
    """读日档 CSV 的 `create_time` 网格（**只读**，不落任何盘），判它属于哪种时间语义。

    为什么需要它（Lead 2026-11-18 口径：覆盖表必须一眼分清四类）：
      · `start`  —— 常规档：`00:00 ~ 23:55` 全部落在请求日内（**按桶开始标时**）；
      · `shift5m`—— 源侧格式变体：`00:05 ~ 次日 00:00:xx`（秒可抖动，实测 ICPUSDT
        `00:00:47`），即 **按桶结束标时** 的网格（实测 LITUSDT 2024-09-01~2025-01-30
        连续 152 天、PUMPUSDT 2025-04-13~2025-06-12 61 天、ICPUSDT 2022-09 段 7 天）。这类**不是**缺口，
        也不该被静默归一化（归一化等于替源侧编造标签语义）⇒ 单独一类点名；
      · `other` —— 其余形态（真畸形，落 fail 并带探测结果，便于点名上报）。

    返回 `{kind, n, uniq, lo, hi}`（`lo/hi` 为 ISO 字符串，缺值时为空串）。
    """
    info = {"kind": "unknown", "n": 0, "uniq": 0, "lo": "", "hi": ""}
    try:
        _name, text = A.read_zip_csv(payload, expect_name=A.metrics_csv_name(sym, day))
        rows = list(csv.reader(io.StringIO(text)))
        if not rows:
            return info
        hdr = [c.strip() for c in rows[0]]
        if "create_time" not in hdr:
            return {**info, "kind": "no_create_time"}
        i_t = hdr.index("create_time")
        ts = []
        for r in rows[1:]:
            if not r:
                continue
            ts.append(datetime.strptime(r[i_t].strip(), "%Y-%m-%d %H:%M:%S"))
        if not ts:
            return {**info, "kind": "empty"}
        uniq = sorted(set(ts))
        lo, hi = uniq[0], uniq[-1]
        nxt = day + timedelta(days=1)
        out = [t for t in uniq if t.date() != day]
        kind = "other"
        if not out:
            kind = "start"
        elif all(t.date() == nxt and t.hour == 0 and t.minute == 0 for t in out):
            # 不要求 lo 恰好 `00:05`、不要求 uniq==288、**也不要求末行秒数为 0/1**（三条都是实测教训）：
            #   · `LITUSDT 2024-10-28` 只有 286 根（短档 + 移位同时存在）⇒ 强求 288 会误判成 other；
            #   · `PUMPUSDT 2025-04-12` 是**上市首日**（首行 14:35、末行次日 00:00）⇒ 强求 `00:05` 会误判成 other；
            #   · `ICPUSDT 2022-09-*` 的档带**秒级抖动**（实测首行 `00:05:49`、末行次日 `00:00:47`）
            #     ⇒ 认秒数会把正常的"桶结束标时"档误判成 other（2026-11-19 实测 7 例）。
            # 判据只认**时间语义**：行都在请求日内 + 越界行只出现在次日 `00:00:xx` ⇒ 按桶结束标时。
            kind = "shift5m"
        return {"kind": kind, "n": len(ts), "uniq": len(uniq),
                "lo": lo.isoformat(sep=" "), "hi": hi.isoformat(sep=" ")}
    except Exception as e:                        # noqa: BLE001  探测失败本身不抛
        return {**info, "kind": f"probe_error:{type(e).__name__}"}


# ---------------------------------------------------------------- 状态（checkpoint）

class Ckpt:
    """JSONL checkpoint：一行一个 (标的, 日) 结果；只在**主线程**写（天然串行）。"""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a", encoding="utf-8")

    def write(self, rec: dict) -> None:
        self._fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        self._fh.flush()

    def close(self) -> None:
        try:
            self._fh.close()
        except OSError:
            pass


def load_ckpt(path: Path) -> tuple[set, set, dict, dict, set, set, set]:
    """读 checkpoint → `(done, missing, short, last, shift, quoted, before)`。

    · `done`   = `status in OK_STATES` **且** 原始层文件真实存在（不信单一账本，见模块头）；
    · `missing`= 源侧 404（结构性缺席，重跑默认跳过；`--recheck-missing` 才重探）；
    · `short`  = `(sym, day) -> 缺几根`；
    · `last`   = 最后一行可解析记录（用于报告/续跑判定）；
    · `shift`  = 源侧格式变体（网格按桶结束标时）⇒ **不入事实层**，覆盖表单列点名；
              返回的第 6 元素 `quoted` = 源侧带引号空值 `""` 的单元（等属主放开 `allow_empty`）；
    · `before` = **2026-11-19 新增**：`evidence="before_archive_start"` 的单元（归档起点之前，
              由月粒度二分推断、**从未发过请求**）。它与 `missing`（真探到 404）**必须分开**：
              混在一起就等于把"没查过"冒充成"查过了、没有"（那就是判据造假）。

    🔴 **同一 (标的,日) 以最后一条记录为准（2026-11-19 修）**：checkpoint 是**追加式**的
    （崩了重跑、`--recheck*`、`--redo-quoted` 都会再追加一行），旧实现边读边往集合里加、
    **从不撤销** ⇒ 一个单元先 `missing` 后 `ok` 会同时进两个集合（`done` 掩盖 `missing` 靠运气），
    而先 `ok` 后 `missing`/`fail` 则永远留在 `done` 里 ⇒ `verify` 与 `--audit-inferred`
    拿到的是历史并集而不是现状 —— 实测症状：`--recheck-before` 已把 38,764 条 before 全部重取成功
    （收尾 `missing=0`），`--audit-inferred 30` 仍抽到早已补上的 `CVCUSDT 2022-03-22 → 200` 判红。
    ⇒ 先按 `(sym, day)` 收成"最后状态"，再派生各集合；乱序、重复行、半行都不影响结果。
    """
    done: set = set()
    missing: set = set()
    short: dict = {}
    last: dict = {}
    shift: set = set()
    quoted: set = set()
    before: set = set()
    if not path.exists():
        return done, missing, short, last, shift, quoted, before
    # key -> (status, short, evidence)：只留派生所需三字段，避免把 50 万条 rec 全留内存
    states: dict[tuple[str, str], tuple[str, int, str]] = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue                    # 崩溃可能留下半行：跳过，不影响既有条目
            sym, day = rec.get("sym"), rec.get("day")
            if not sym or not day:
                continue
            states[(sym, day)] = (rec.get("status") or "",
                                  int(rec.get("short") or 0),
                                  rec.get("evidence") or "")
            last = rec
    for key, (st, sh, ev) in states.items():
        sym, day = key
        if st in OK_STATES:
            if RAW.has(DOMAIN, day, ident_of(sym)):
                done.add(key)
                if sh > 0:
                    short[key] = sh
        elif st == "missing":
            if ev == "before_archive_start":
                before.add(key)
            else:
                missing.add(key)
        elif st == "ok_shift":
            shift.add(key)
        elif st == "src_quoted_empty":
            quoted.add(key)
    return done, missing, short, last, shift, quoted, before


# ---------------------------------------------------------------- 计划

def load_symbols(evid: Path, top: int | None, explicit: list[str] | None) -> list[str]:
    """符号表：`--symbols` 优先；否则读证据 JSON（可复算）；再否则现查业务层。"""
    if explicit:
        return [A.norm_symbol(s) for s in explicit if s.strip()]
    if evid.exists():
        doc = json.loads(evid.read_text(encoding="utf-8"))
        syms = [A.norm_symbol(it["symbol"]) for it in doc["top"]]
        return syms[:top] if top else syms
    return top_from_lake(top or 20)


def top_from_lake(n: int, day: str = "2026-11-16") -> list[str]:
    """从业务层 `crypto.kline` 1d 按 `quote_volume` 取前 N（只读）。"""
    from lakedb import lake_attach
    import duckdb
    con = duckdb.connect()
    try:
        lake_attach(con, "crypto", ro=True, use=True)
        rows = con.execute(
            "SELECT symbol FROM kline WHERE freq='1d' AND ts=? "
            "ORDER BY quote_volume DESC LIMIT ?", [day, n]).fetchall()
        return [r[0] for r in rows]
    finally:
        con.close()


def onboard_days(symbols: list[str]) -> dict[str, date]:
    """各标的**首个 1d K 线日**（业务层只读）⇒ 回补下界。

    用它而不是写死日期：标的上市日各不相同（top20 里 2019-09 到 2025-11 都有），
    写死会把新标的的窗口一律拉到 2019（白跑上千个 404）。
    """
    from lakedb import lake_attach
    import duckdb
    out: dict[str, date] = {}
    con = duckdb.connect()
    try:
        lake_attach(con, "crypto", ro=True, use=True)
        for s in symbols:
            r = con.execute(
                "SELECT min(ts) FROM kline WHERE freq='1d' AND symbol=?", [s]).fetchone()
            if r and r[0]:
                out[s] = r[0].date() if hasattr(r[0], "date") else parse_date(str(r[0]))
    finally:
        con.close()
    return out


def onboard_from_inventory(onboard: dict[str, date],
                           allowed: dict[str, set]) -> dict[str, date]:
    """口径 (a)（Lead 2026-11-20 批）：回补下界取「**该标的在 S3 清单里的首档**」。

    为什么改：`onboard_days()` 取的是业务层 `crypto.kline` 1d 首日，而**湖内 kline 有历史边界** ——
    实测 78 只标的的清单首档早于 kline 首日（最大的 8 只 OMG/NKN/MKR/LRC/LINA/KLAY/ICX/FTM
    的 kline 首日全是 `2024-02-01`，而它们 2021~2023 明明在交易）⇒ 旧口径把 33,054 个
    **源侧真有档**的标的日当成"上市前"漏掉（占库存 5.8%，覆盖率因此卡在 93.9%）。

    语义边界：这改的是「应有天数」的分母口径，**不是放宽判据** —— 判据仍要求
    「事实层行数 == 原始层唯一 create_time 之和」「`_meta.rows == parquet footer`」等硬等式；
    `kline 首日` 退化为下游（业务层派生/入库）的约束，与本脚本无关。
    `min(清单首档, 现下界)`：只许更早，绝不把起点推后（推后会丢真档）。
    """
    out = dict(onboard)
    for sym, days in (allowed or {}).items():
        if not days:
            continue
        first = parse_date(min(days))
        ob = out.get(sym)
        out[sym] = first if (ob is None or first < ob) else ob
    return out


def missing_present(missing: set, allowed: dict[str, set]) -> set:
    """从「源侧 404」集合里**摘掉清单说有档**的单元（否则它们永远不再派单）。

    只摘清单明确列出该日 zip 的：清单说没有的仍留在 missing 里（那是真没有）；
    标的不在清单里 ⇒ 原样保留（不知道就按原判，不猜）。
    """
    out = set()
    for key in missing:
        sym, ds = key
        al = allowed.get(sym)
        if al is not None and ds in al:
            continue
        out.add(key)
    return out


def month_first(d: date) -> date:
    """该日所属月的 1 号。"""
    return date(d.year, d.month, 1)

def month_shift(d: date, k: int) -> date:
    """按月平移 `k`（负数为往前），仍返回月首日。"""
    y, m = divmod(d.year * 12 + (d.month - 1) + k, 12)
    return date(y, m + 1, 1)


def month_of(d: date) -> str:
    return f"{d:%Y-%m}"


def probe_month(http: CS.HttpClient, sym: str, m0: date, *, dry: bool = False) -> bool:
    """**一次**请求判定「该标的在该月有没有归档」（取 `m0` 那天的日档）。

    为什么用月初：Vision 的 metrics 只有**日档**（月度档实测 404，见 docs），
    "月有没有档"只能拿该月某一天代表。取 1 号是因为绝大多数标的的归档从月首开始。

    🔴 **必须把探测日 clip 到 `lo`（= max(上市日, 归档地板)）**：月中上市的标的
    （如 2021-12-15 上市）在 12-01 是 404，若不 clip，二分会把起点判到 2022-01，
    从而把 12-15~12-31 的**真数据**误裁成"起点之前" —— 这是这个优化唯一会**丢数据**的方向。
    clip 之后探测日 = max(月首, 上市日)，上市月必然探到上市日 ⇒ 起点落在上市月，正确。

    返回 True=有档 / False=404；**其它异常一律抛出**（宁可红在推断阶段，
    也不要把网络错误当成"这个月没有" ⇒ 那会把整段真数据误判成"起点之前"）。
    """
    if dry:
        return True
    day = m0
    try:
        A.fetch_bytes(http, A.metrics_url(sym, day), label=f"probe {sym} {month_of(m0)}")
        return True
    except A.ArchiveMissing:
        return False


def infer_archive_start(http: CS.HttpClient, sym: str, lo: date, hi: date, *,
                        cache: dict | None = None, stat: dict | None = None,
                        probe=None) -> tuple[date | None, int]:
    """**月粒度二分**求该标的的归档起点月首日（`None` = 整段都没档）。

    为什么要它：668 只标的里绝大多数在 Vision 归档起点（2021-12-01）之前，
    逐日探测要发**几十万次注定 404** 的请求（按 8.4 单元/s ≈ 十几小时）。
    月粒度二分把每只的成本压到 `log2(月数) ≈ 7` 次请求。

    返回 `(月首日 or None, 本轮实际请求数)`。
    语义：返回 `M0` ⇒ 声称「`M0` 之前的月份都没有档、`M0` 起有档」。
    `cache`（`{sym: "YYYY-MM"|"none"}`）命中即零请求；`probe` 是注入点（自检用假源）。
    """
    _raw_probe = probe or (lambda s, d: probe_month(http, s, d))

    def probe(s, m0):                      # noqa: F811  统一在**这里**做 clip（含自检注入的假源）
        return _raw_probe(s, max(m0, lo))
    if cache is not None and sym in cache:
        v = cache[sym]
        return (None if v in ("", "none", None) else parse_date(f"{v}-01")), 0
    lo_m, hi_m = month_first(lo), month_first(hi)
    if lo_m > hi_m:
        return None, 0
    n = 0
    # 先探末端：整段都没档时只需 1 次请求就能收工（下架/新上市标的很常见）
    n += 1
    if not probe(sym, hi_m):
        # 末端无档 ⇒ 可能是整段无档，也可能只是"最后一个月还没落档"⇒ 往前退一个月再判
        back = month_shift(hi_m, -1)
        if back < lo_m:
            if cache is not None:
                cache[sym] = "none"
            return None, n
        n += 1
        if not probe(sym, back):
            if cache is not None:
                cache[sym] = "none"
            return None, n
        hi_m = back
    # 不变式：lo_m 未知、hi_m 有档 ⇒ 二分找"第一个有档的月"
    lo_unknown, hi_known = lo_m, hi_m
    # ⚠️ 必须先探 lo_m 本身：二分的循环条件 `month_shift(lo_unknown,1) < hi_known` 在
    #    「有档月就是 lo_m 那个月」时永远碰不到 lo_m（实测：月中上市标的会判成下个月 ⇒ 误裁真数据）。
    n += 1
    if probe(sym, lo_unknown):
        hi_known = lo_unknown
        lo_unknown = month_shift(lo_unknown, -1)
    while month_shift(lo_unknown, 1) < hi_known:
        mid = month_shift(lo_unknown, (hi_known.year * 12 + hi_known.month
                                      - lo_unknown.year * 12 - lo_unknown.month) // 2)
        if mid <= lo_unknown:
            break
        n += 1
        if probe(sym, mid):
            hi_known = mid
        else:
            lo_unknown = mid
    known = hi_known
    # 月内也可能中途开始：起点取 max(onboard, 该月首日)；月内更细的边界交给逐日 404 兜底
    if cache is not None:
        cache[sym] = month_of(known)
    if stat is not None:
        stat["probes"] = stat.get("probes", 0) + n
    return known, n


def infer_starts(symbols: list[str], onboard: dict[str, date], hi: date, *,
                 cache_path: Path | None = None, workers: int = 12,
                 budget_s: float = 1800.0, probe=None, log=log) -> dict[str, date]:
    """批量推断各标的归档起点（带磁盘缓存 + 多线程），返回 `{sym: 月首日}`。

    缓存文件 `{"inferred_at": "...", "starts": {sym: "YYYY-MM"|"none"}}`：
    推断结果对**历史**是稳定的（Vision 不会给 2020 年补新档），所以缓存可以复用；
    要重算就删缓存文件（文档里写明）。
    """
    cache: dict = {}
    if cache_path and cache_path.exists():
        try:
            doc = json.loads(cache_path.read_text(encoding="utf-8"))
            cache = dict(doc.get("starts") or {})
            log(f"[--infer-archive-start] 命中缓存 {cache_path}"
                f"（{len(cache)} 条；要重算请删掉它）")
        except Exception as e:                    # noqa: BLE001
            log(f"[--infer-archive-start] 缓存损坏，忽略：{e}")
            cache = {}
    out: dict[str, date] = {}
    stat = {"probes": 0}
    lock = threading.Lock()

    def work(sym: str) -> tuple[str, date | None]:
        lo = max(onboard.get(sym) or date(2019, 9, 8), date(2019, 9, 8))
        h = CS.HttpClient(budget_s=budget_s) if probe is None else None
        m0, _n = infer_archive_start(h, sym, lo, hi, cache=cache, stat=stat, probe=probe)
        with lock:
            if m0 is not None:
                out[sym] = max(m0, lo)
        return sym, m0

    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        list(ex.map(work, symbols))
    if cache_path:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"inferred_at": datetime.now().isoformat(timespec="seconds"),
                       "end": f"{hi:%Y-%m-%d}", "probe_requests": stat["probes"],
                       "starts": {s: month_of(d) for s, d in out.items()}}
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, cache_path)
        except Exception as e:                    # noqa: BLE001
            log(f"[--infer-archive-start] 缓存写失败（不阻塞）：{e}")
    log(f"[--infer-archive-start] 推断完成：{len(out)}/{len(symbols)} 只有起点"
        f"｜二分请求 {stat['probes']:,} 次")
    return out


def load_inventory(path: Path | str | None) -> dict[str, set[str]]:
    """读 S3 `ListObjectsV2` 精确库存 → `{sym: {YYYY-MM-DD}}`。

    产物格式见 `工作区\\加密历史维度补全_20261118\\_list_inventory.py`：
    `{"source":"s3-list", "end":…, "symbols":{sym:{"days":[…],"first":…,"n":…}}, …}`
    文件不存在/解析失败 ⇒ 返回 `{}`（**退回逐日探测**：安全方向，宁可多探不裁）。
    """
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        return {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:                             # noqa: BLE001
        return {}
    out: dict[str, set[str]] = {}
    for sym, v in (doc.get("symbols") or {}).items():
        days = v.get("days")
        if days is None and v.get("ranges"):      # 兼容只存 ranges 的旧格式
            days = []
            for a, b in v["ranges"]:
                d0, d1 = parse_date(a), parse_date(b)
                while d0 <= d1:
                    days.append(f"{d0:%Y-%m-%d}")
                    d0 += timedelta(days=1)
        if days:
            out[str(sym)] = set(days)
    return out


def build_tasks(symbols: list[str], onboard: dict[str, date], start: date | None,
                end: date, done: set, missing: set, *, recheck: bool,
                recheck_missing: bool, shift: set | None = None,
                quoted: set | None = None, redo_quoted: bool = False,
                starts: dict[str, date] | None = None, before: set | None = None,
                allowed: dict[str, set] | None = None
                ) -> tuple[list[tuple[str, str, str]], int, int, list[tuple[str, str]]]:
    """生成待办 `[(sym, day_str, mode)]`（**日降序**）+ `(skipped, skipped_missing, before)`。

    `shift`（源侧格式变体）与 `missing`（源侧 404）同样**默认跳过**：它们已判定为
    "源侧如此、非本脚本可补"，重跑只会重复探测（`--recheck` 才重做）。
    `quoted`（源侧带引号空值 `""`）默认也跳过，但**这条已解**（2026-11-19 dev-funding 把
    `_num` 的判空扩到 `""` ⇒ 逐格 NULL、OI 两列空仍拒整份）⇒ 传 `redo_quoted=True`
    把这批重新拉回待办（原始层字节已在，走 `mode=raw` 回放，不重新下载）。

    🔴 `starts`（2026-11-19，`--infer-archive-start`）：`{sym: 归档起点月首日}`。
    起点**之前**的日子一律**不生成任务、也不发请求**，而是收进返回的第 4 个列表
    `before`（由调用方写成 `status="missing"` + `evidence="before_archive_start"`，
    与真探到 404 的 `evidence="probed_404"` 分开，报告里分两列）。
    `before` 集合（已记账过的）同样默认跳过。

    🔴 `allowed`（2026-11-19，`--list-archive`）：`{sym: 源侧真有档的日集合}`，来自
    Binance Vision 的 S3 `ListObjectsV2` **精确库存**。它的语义与 `starts` 不同、也更硬：
    - 命中 ⇒ 生成任务（该天源侧确有真 zip）；
    - 未命中 ⇒ **不生成任务、不发请求**，收进返回的 `before` 列表（调用方写成
      `status="missing"` + `evidence="probed_404"` + `source_of_truth="s3-list"` —— 与真 404
      同一统计桶，但记录里带上"这个结论来自清单而不是探测"）。
    `starts`（月粒度二分推断）**已被证伪**（归档存在性不单调，CVCUSDT 被错裁 3.5 年），
    保留只为兼容旧命令；`allowed` 与 `starts` 同时给时**以 allowed 为准**。
    标的不在清单里 ⇒ 退回逐日探测（安全方向：多探，不裁）。
    """
    tasks: list[tuple[str, str, str]] = []
    n_skip = n_skip_miss = 0
    before_units: list[tuple[str, str]] = []
    shift = shift or set()
    quoted = set() if redo_quoted else (quoted or set())
    before = before or set()
    starts = starts or {}
    allowed = allowed or {}
    for day in days_desc(start or date(2019, 1, 1), end):
        ds = f"{day:%Y-%m-%d}"
        for sym in symbols:
            ob = onboard.get(sym)
            if ob is not None and day < ob:
                continue
            key = (sym, ds)
            if not recheck and key in done:
                n_skip += 1
                continue
            # ① 精确库存（S3 LIST）：清单说没有这天 ⇒ 不派单、记账（与真 404 同一统计桶）
            al = allowed.get(sym)
            if al is not None:
                if ds not in al:
                    # 🔴 既有事实优先（2026-11-20 实测踩坑）：只有"从没被分类过"的格子才记
                    #    「清单无此日」。先前已判 `ok_shift`/`src_quoted_empty` 的格子若在这里
                    #    补一条 missing，就会把真实分类**覆盖成"源侧没有"**（ICPUSDT 2022-09
                    #    的 5 天就是这样被 171512 那批记录盖掉的）。
                    if key not in done and key not in shift and key not in quoted and key not in before:
                        before_units.append(key)
                    n_skip_miss += 1
                    continue
            # ② 归档起点之前（旧口径，已被证伪；仅当没有精确清单时生效）：不发请求
            else:
                st0 = starts.get(sym)
                if st0 is not None and day < st0:
                    if key not in done and key not in shift and key not in quoted and key not in before:
                        before_units.append(key)
                    n_skip_miss += 1
                    continue
            if not recheck_missing and (key in missing or key in shift or key in quoted
                                        or key in before):
                n_skip_miss += 1
                continue
            mode = "raw" if RAW.has(DOMAIN, ds, ident_of(sym)) else "fetch"
            tasks.append((sym, ds, mode))
    return tasks, n_skip, n_skip_miss, before_units


# ---------------------------------------------------------------- 取数/解析（工作线程）

class _Worker:
    """线程本地 HTTP 客户端（每线程一个 Session，见模块头"并发与资源"）。"""

    def __init__(self, budget_s: float):
        self._tls = threading.local()
        self._budget_s = budget_s

    def http(self) -> CS.HttpClient:
        h = getattr(self._tls, "http", None)
        if h is None:
            h = CS.HttpClient(budget_s=self._budget_s)
            self._tls.http = h
        return h


_WRITE_LOCK = threading.Lock()             # 原始层索引 jsonl 的串行化


def do_one(w: _Worker, sym: str, ds: str, mode: str) -> dict:
    """单个 (标的, 日)：取/读字节 → 解析 → 落原始层 → 返回行。

    **不做事实层写入**（事实层是"按日一次"的批写，见 `main_run`：一天 20 个标的
    只读改写 1 次 parquet，而不是 20 次）。
    """
    t0 = time.time()
    ident = ident_of(sym)
    rec = {"sym": sym, "day": ds, "status": "fail", "bytes": 0, "rows": 0,
           "dup": 0, "short": 0, "ms": 0, "err": "", "mode": mode}
    day = parse_date(ds)
    payload = None
    try:
        if mode == "raw":
            payload = RAW.read(DOMAIN, ds, ident)
            if payload is None:                    # 计划后被清理：退化成取数
                mode = rec["mode"] = "fetch"
        if mode == "fetch":
            payload = A.fetch_bytes(w.http(), A.metrics_url(sym, day),
                                    label=f"metrics {sym} {ds}")
            if payload is None:
                raise CS.CryptoSourceError("空响应")
            # 落原始层（源原样字节；与日更链同 ident/同 note）
            with _WRITE_LOCK:
                r = RAW.write(DOMAIN, ds, ident, payload,
                              url=A.metrics_url(sym, day), note="zip-bytes")
            if r.get("error"):
                raise CS.CryptoSourceError(f"原始层写失败：{r['error']}")
        rec["bytes"] = len(payload)
        _name, text = A.read_zip_csv(payload, expect_name=A.metrics_csv_name(sym, day))
        stats: dict = {}
        rows, dup = A.parse_metrics_csv(text, symbol=sym, day=day, stats=stats)
        have = {r[2] for r in rows}
        rec["rows"] = len(rows)
        rec["dup"] = int(dup)
        # 源侧空值（2026-11-19 起解析器把 `""`/裸空串 ⇒ NULL，逐格计数）：记下来供审计，
        # **不影响状态判定** —— 行在、值缺，是"源侧空值"不是"我们没补"。
        ec = {c: int(v) for c, v in (stats.get("empty_cells") or {}).items() if int(v or 0) > 0}
        if ec:
            rec["empty_cells"] = ec
            rec["nulls"] = sum(ec.values())
        rec["short"] = max(0, GRID_N - len(have))
        rec["status"] = "ok_short" if rec["short"] else "ok"
        rec["_rows"] = rows
    except A.ArchiveMissing as e:                 # 源侧没有这一天（结构性）
        rec["status"] = "missing"
        rec["evidence"] = "probed_404"            # 真发过请求、真 404（与 before_archive_start 分开）
        rec["err"] = str(e)[:200]
    except A.ArchiveParseError as e:              # 解析拒：先探测，把"源侧变体"分出来
        info = probe_grid(payload, sym, day) if payload else {"kind": "no-payload"}
        rec["grid"] = info
        vals = probe_values(payload, sym, day) if payload else {"quoted": 0}
        if vals.get("quoted"):
            # 带引号空值：**已由属主修好**（2026-11-19 `_num` 认 `""` ⇒ 逐格 NULL）。
            # 这里仍保留分诊是为了"修之前跑出来的历史 checkpoint"和"将来再退化"都能被点名；
            # 要重放这批用 `--redo-quoted`（原始层已有字节 ⇒ mode=raw，不重下）。
            rec["status"] = "src_quoted_empty"
            rec["cols"] = vals.get("cols", [])
            rec["err"] = (f"源侧带引号空值 {' '.join(vals.get('cols') or [])}"
                          f"（{vals['quoted']} 格 / {vals['rows']} 行）—— 解析器已于 2026-11-19 "
                          f"认 `\"\"` 为 NULL，用 `--redo-quoted` 重放")
        elif info.get("kind") == "shift5m":
            rec["status"] = "ok_shift"            # 源侧格式变体：数据在、但不按常规网格标时
            rec["err"] = (f"源侧格式变体：网格按桶结束标时（{info['lo']} ~ {info['hi']}，"
                          f"{info['uniq']}/{GRID_N} 根）—— 不入事实层")
        else:
            rec["status"] = "fail"
            rec["err"] = (f"{type(e).__name__}: {str(e)[:160]}"
                          f"（网格探测 kind={info.get('kind')}）")
    except (CS.CryptoBudgetError,) as e:          # 预算窗耗尽（本线程）
        rec["status"] = "defer"
        rec["err"] = str(e)[:200]
    except Exception as e:                        # noqa: BLE001  其余一律 fail（不静默）
        rec["status"] = "fail"
        rec["err"] = f"{type(e).__name__}: {str(e)[:200]}"
        # 🔴 2026-11-19 加：**留可诊断的痕迹**。原实现只存 `str(ex)`，
        #    结果 263 条 `OSError: [Errno 22] Invalid argument` 无法定位到调用点
        #    （实测它们全落在 checkpoint 连续 263 行 = 同一时间窗的一次性环境事件，
        #    不是某个文件/路径的病）。现在把最后 3 帧压成一行存 `tb`，
        #    并把 errno∈{22,12,24,32} 标记成 `transient`（写盘/句柄类瞬时错）供主循环重试一次。
        errno_ = getattr(e, "errno", None)
        rec["tb"] = " | ".join(
            f"{os.path.basename(fr.filename)}:{fr.lineno}:{fr.name}"
            for fr in traceback.extract_tb(e.__traceback__)[-3:])
        if isinstance(e, OSError) and errno_ in (22, 12, 24, 32):
            rec["transient"] = True
            rec["errno"] = int(errno_)
    rec["ms"] = int((time.time() - t0) * 1000)
    return rec


# ---------------------------------------------------------------- 事实层

def flush_day(day: str, rows: list) -> dict:
    """把**一天**（多标的）的行并入事实层该日 parquet（一天一次，键级并入）。"""
    if not rows:
        return {"rows": 0, "error": ""}
    try:
        out = A.sync_metrics_fact(parse_date(day), rows)
        return {"rows": int(out.get("rows") or 0), "error": str(out.get("error") or "")}
    except Exception as e:                        # noqa: BLE001
        return {"rows": 0, "error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- 内存红线

def mem_check() -> tuple[bool, str]:
    """`内存守卫.py --check`（本仓内存红线的唯一判据）。"""
    try:
        p = subprocess.run([PY, str(V2 / "内存守卫.py"), "--check"],
                           capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace")
        txt = (p.stdout or "").strip().splitlines()
        return p.returncode == 0, (txt[-1] if txt else f"rc={p.returncode}")
    except Exception as e:                        # noqa: BLE001
        return True, f"内存守卫调用失败（不阻塞）：{type(e).__name__}: {e}"


# ---------------------------------------------------------------- run

def probe_values(payload: bytes, sym: str, day: date) -> dict:
    """探测「数值列里出现带引号空值 `""`」的情况（**只读**）。

    2026-11-18 实测（本次全量回补发现的第二类源侧变体）：部分日档的比率列/持仓量列写成
    CSV 引号空值 `""`（如 `2023-11-11 22:00:00,SOLUSDT,0E-8,0E-8,"","","",1.18902439`）。
    `parse_metrics_csv` 的 `_num(allow_empty=True)` 只把**裸空串**当 NULL（2026-10-15 批准的
    口径），`""` 这两字符不空 ⇒ `float('""')` 抛 `列 X 不是数：'""'` ⇒ 整档拒。

    这类**不是我们的缺口**：数据在、只是值缺失的写法不同；等属主把 `allow_empty`
    扩到 `""` 就能入库（语义不变：缺失 ⇒ NULL）。所以单列一类点名，不算 fail。
    """
    info = {"quoted": 0, "cols": [], "rows": 0}
    try:
        _name, text = A.read_zip_csv(payload, expect_name=A.metrics_csv_name(sym, day))
        # ⚠️ 必须用**和 `_csv_table` 一样的裸 `split(",")`**：源归档没有引号转义，
        #    `csv.reader` 会把 `""` 解成空串 ⇒ 与解析器的判定不一致（踩过：报 fail 却探测不到）。
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if len(lines) < 2:
            return info
        hdr = [c.strip() for c in lines[0].split(",")]
        bad_cols: set = set()
        n_q = 0
        for ln in lines[1:]:
            cells = [c.strip() for c in ln.split(",")]
            info["rows"] += 1
            for i, cell in enumerate(cells):
                if cell == '""':
                    n_q += 1
                    if i < len(hdr):
                        bad_cols.add(hdr[i])
        info["quoted"] = n_q
        info["cols"] = sorted(bad_cols)
    except Exception:                             # noqa: BLE001  探测本身失败不影响判定
        pass
    return info


def load_fails(path: Path) -> list[tuple[str, str]]:
    """checkpoint 里 `status == "fail"` 的 `(sym, day)`（用于 `--only-fail` 定点重做）。

    为什么需要：失败单元多半是**分类问题**（如源侧网格变体），原始层字节已落，
    修好分类逻辑后只该重放这几百个，而不是再跑一遍全量 3 万单元。
    """
    out: list[tuple[str, str]] = []
    if not path.exists():
        return out
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("status") == "fail" and rec.get("sym") and rec.get("day"):
                out.append((rec["sym"], rec["day"]))
    return out


def main_run(args) -> int:
    syms = load_symbols(Path(args.evid), args.top, args.symbols)
    onboard = onboard_days(syms)
    end = parse_date(args.to) if args.to else (utc_today() - timedelta(days=1))
    start = parse_date(args.frm) if args.frm else None
    ck = Path(args.state_dir) / "checkpoint.jsonl"
    done, missing, short, _last, shift, quoted, before_ck = load_ckpt(ck)
    # ---- 精确库存（可选，缺省关）：S3 ListObjectsV2 —— **替代**已被证伪的月粒度二分推断
    allowed: dict[str, set] = {}
    if getattr(args, "list_archive", False):
        inv_path = Path(getattr(args, "inventory", "") or
                        (Path(args.state_dir) / "archive_inventory.json"))
        allowed = load_inventory(inv_path)
        if allowed:
            log(f"[--list-archive] 精确库存 {len(allowed):,} 只 / {sum(len(v) for v in allowed.values()):,} 个日档"
                f"（{inv_path}）—— 只取清单里有的日子，清单说没有的不派单")
        else:
            log(f"⚠ [--list-archive] 库存文件不可用（{inv_path}）⇒ 退回逐日探测（不裁任何天）")
    if getattr(args, "recheck_before", False) and before_ck:
        log(f"[--recheck-before] 把 checkpoint 里 {len(before_ck):,} 个「推断起点之前」单元"
            f"拉回待办（按精确清单重判：真有档的取数、清单也没有的落 probed_404）")
        before_ck = set()
    # ---- 口径 (a)（可选，缺省关）：下界取「清单首档」而不是 kline 1d 首日
    if getattr(args, "lo_from_archive", False) and allowed:
        _ob0 = dict(onboard)
        onboard = onboard_from_inventory(onboard, allowed)
        _m0 = len(missing)
        missing = missing_present(missing, allowed)
        _moved = sorted(((s, _ob0[s], onboard[s]) for s in syms
                         if _ob0.get(s) and onboard.get(s) and onboard[s] < _ob0[s]),
                        key=lambda x: x[1] - x[2], reverse=True)
        log(f"[--lo-from-archive] 下界改取 S3 清单首档：{len(_moved):,} 只标的的下界提前；"
            f"「源侧 404」里 {_m0 - len(missing):,} 个单元被清单证明**其实有档** ⇒ 拉回待办")
        for s, a, b in _moved[:5]:
            log(f"    {s:<14} {a} → {b}（提前 {(a - b).days} 天）")


    # ---- 归档起点（可选，缺省关）：月粒度二分，砍掉"起点之前"的天量注定 404
    starts: dict[str, date] = {}
    infer_stat: dict = {}
    if getattr(args, "infer_archive_start", False) and not allowed:
        cache_path = Path(getattr(args, "infer_cache", "") or (Path(args.state_dir) / "archive_start.json"))
        starts = infer_starts(syms, onboard, end, cache_path=cache_path,
                              workers=min(8, max(2, args.workers)),
                              budget_s=args.http_budget_s, log=log)
        infer_stat = {"probe_requests": 0}
        if cache_path.exists():
            try:
                infer_stat["probe_requests"] = int(
                    (json.loads(cache_path.read_text(encoding="utf-8")) or {}).get("probe_requests") or 0)
            except Exception:                     # noqa: BLE001
                pass
    tasks, n_skip, n_skip_miss, before_units = build_tasks(
        syms, onboard, start, end, done, missing,
        recheck=args.recheck, recheck_missing=args.recheck_missing,
        shift=shift, quoted=quoted, redo_quoted=getattr(args, "redo_quoted", False),
        starts=starts, before=before_ck, allowed=allowed)
    if getattr(args, "redo_quoted", False) and quoted:
        log(f"[--redo-quoted] 把 checkpoint 里 {len(quoted):,} 个「引号空值」单元拉回待办"
            f"（解析器 2026-11-19 已认 `\"\"`⇒NULL；原始层字节在 ⇒ 走回放，不重下）")
    if getattr(args, "only_fail", False):
        fails = load_fails(ck)
        tasks = [(s, d, "raw" if RAW.has(DOMAIN, d, ident_of(s)) else "fetch")
                 for s, d in fails]
        n_skip = n_skip_miss = 0
        log(f"[--only-fail] checkpoint 里 fail {len(tasks):,} 个单元，只重做这些")
    if args.limit:
        tasks = tasks[:args.limit]
    n_fetch = sum(1 for t in tasks if t[2] == "fetch")
    log(f"符号 {len(syms)} 只｜窗口 ≤ {end}｜待办 {len(tasks):,}"
        f"（取数 {n_fetch:,} / 回放 {len(tasks) - n_fetch:,}）"
        f"｜跳过 {n_skip:,}（已完成）+ {n_skip_miss:,}（源侧 404 / 格式变体 {len(shift):,}）")
    if getattr(args, "infer_archive_start", False):
        log(f"[--infer-archive-start] 推断改动 {len(before_units):,} 个「起点之前」单元"
            f"（不取数、记 evidence=before_archive_start）｜二分请求 "
            f"{infer_stat.get('probe_requests', 0):,} 次")
    if before_units and not getattr(args, "dry_run", False):
        # 🔴 dry-run **不写**（2026-11-19 实测抓到：原先这里在 dry_run 早退之前，
        #    冒烟跑一次就真往 checkpoint 追加了 1,662 行 —— 只读承诺被破）。
        # 记账（**先记账再跑**）：这些单元永远不会被派单，必须留下"为什么没取"的凭据，
        # 否则下次 plan 会重新把它们算进待办，形成"永远做不完"的假象。
        # 出处两档（2026-11-19）：`s3-list` = 精确清单说没有这天；否则 = 旧二分推断。
        by_list = bool(allowed)
        ckb0 = Ckpt(ck)
        for s, d in before_units:
            rec = {"sym": s, "day": d, "status": "missing", "bytes": 0, "rows": 0,
                   "short": 0, "ms": 0}
            if by_list:
                rec["evidence"] = "probed_404"
                rec["source_of_truth"] = "s3-list"
                rec["err"] = ("S3 清单（ListObjectsV2）里没有该日 —— 未发请求"
                              "（清单是源侧真实 Key 列表，非推断）")
            else:
                rec["evidence"] = "before_archive_start"
                rec["err"] = (f"归档起点推断为 {starts.get(s)}，该日在其之前 —— 未发请求"
                              f"（`--audit-inferred` 可抽样复核）")
            ckb0.write(rec)
        if by_list:
            log(f"[--list-archive] 已记账 {len(before_units):,} 条「清单无此日」"
                f"（evidence=probed_404 + source_of_truth=s3-list，与真 404 同一统计桶、出处可区分）")
        else:
            log(f"[--infer-archive-start] 已记账 {len(before_units):,} 条 "
                f"evidence=before_archive_start（与真 404 分开计）")
    if not tasks:
        log("没有待办 —— 已是最新（第二遍跑就该看到这行）")
        return 0

    if getattr(args, "dry_run", False):
        # 🔴 dry-run = **只读**：不取数、不落原始层、不落事实层、不写 checkpoint。
        #    判据：跑完 checkpoint 的 (size, mtime, sha256) 与跑前一致（见 selftest）。
        sample = tasks[:10]
        log(f"\n[dry-run] 将处理 {len(tasks):,} 个单元：取数 {n_fetch:,} / 回放原始层 "
            f"{len(tasks) - n_fetch:,}｜原始层已存在 {sum(1 for t in tasks if t[2] == 'raw'):,}")
        for s, d, m in sample:
            act = "回放原始层" if m == "raw" else f"取 {A.metrics_url(s, parse_date(d))}"
            log(f"  · {s:<12} {d}  {act}")
        if len(tasks) > len(sample):
            log(f"  …（另 {len(tasks) - len(sample):,} 个单元同构，未逐一打印）")
        log("[dry-run] 未写任何文件（这行之后所有写口子都被跳过）")
        return 0

    w = _Worker(budget_s=args.http_budget_s)
    ckw = Ckpt(ck)
    day_pending: dict[str, int] = defaultdict(int)
    day_rows: dict[str, list] = defaultdict(list)
    for _s, d, _m in tasks:
        day_pending[d] += 1

    stat = {"ok": 0, "ok_short": 0, "ok_shift": 0, "missing": 0, "fail": 0, "defer": 0,
            "rows": 0, "bytes": 0, "fact_rows": 0, "fact_bad": 0, "flushed": 0}
    until = (getattr(args, "until", "") or "").strip()
    pause_spec = (getattr(args, "pause_window", DEFAULT_PAUSE_WINDOW) or "").strip()
    if until:
        parse_hhmm(until)                  # 早失败：格式错别等跑起来才炸
        log(f"[--until {until}] 到点优雅收工：不再派新单，在写的文件写完、"
            f"已解析完整的单元入库，checkpoint 逐单元落盘（不会有半截文件）")
    if pause_spec:
        parse_windows(pause_spec)          # 同上，格式错立刻抛
        log(f"[--pause-window {pause_spec}] 窗口内不派新单（已在写的文件不打断）")
    paused_at_start = in_pause_window(pause_spec, datetime.now())
    n_done = 0
    stopped_by_until = False
    t_start = time.time()
    t_start_dt = datetime.now()          # `--until` 的"哪一天"以起跑时刻定（跨夜语义，见 deadline_passed）
    last_mem = time.time()
    interrupted = False
    errors_sample: list[str] = []

    def consume(rec: dict) -> None:
        st = rec["status"]
        stat[st] = stat.get(st, 0) + 1
        stat["rows"] += int(rec.get("rows") or 0)
        stat["bytes"] += int(rec.get("bytes") or 0)
        rows = rec.pop("_rows", None)
        ckw.write(rec)
        d = rec["day"]
        if rows:
            day_rows[d].extend(rows)
        if st == "fail" and len(errors_sample) < 20:
            errors_sample.append(f"{rec['sym']} {d}: {rec['err']}")
        day_pending[d] -= 1
        if day_pending[d] <= 0:
            if day_rows.get(d):
                f = flush_day(d, day_rows.pop(d))
                stat["flushed"] += 1
                stat["fact_rows"] += f["rows"]
                stat["fact_bad"] += 1 if f["error"] else 0
                if f["error"]:
                    errors_sample.append(f"事实层 {d}: {f['error']}")
            day_rows.pop(d, None)

    def refill(ex, it, inflight):
        while len(inflight) < args.workers * 2:
            try:
                t = next(it)
            except StopIteration:
                return
            inflight[ex.submit(do_one, w, *t)] = t

    try:
        with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
            it = iter(tasks)
            inflight: dict = {}
            # ⚠️ 这里**不能**先 refill：`--until` 已过点时，第一轮派单必须发生在到点检查
            #    之后，否则会"到点了还抢跑一批"（2026-11-19 自检 B 段抓到的真 bug）。
            n_done = 0
            retried: set = set()      # 已重试过的任务（每个单元最多重试一次）
            paused = False            # 一律从"未暂停"起步 ⇒ 首轮必打横幅（别静默等窗）
            stopped_by_until = False
            while True:
                now = datetime.now()
                # ① 到点先停派单（在飞的写完再走，绝不留半截文件）
                if deadline_passed(until, now, t_start_dt):
                    stopped_by_until = True
                    break
                # ② 暂停窗内不派新单；出窗自动恢复（本轮不打断已在写的）
                in_pause = in_pause_window(pause_spec, now)
                if in_pause and not paused:
                    paused = True
                    log(f"  ⏸ --pause-window 命中（{pause_spec} @ {now:%H:%M}）"
                        f"⇒ 不派新单，等在写的 {len(inflight)} 个文件写完")
                elif paused and not in_pause:
                    paused = False
                    log(f"  ▶ 出窗（@ {now:%H:%M}）⇒ 恢复派单")
                if not in_pause:
                    refill(ex, it, inflight)
                if not inflight:
                    if not (paused or in_pause):
                        break                      # it 已耗尽且无在飞 ⇒ 正常收工
                    time.sleep(min(PAUSE_POLL_S, max(1.0, seconds_to_window_end(pause_spec, now))))
                    continue
                # 暂停时用短超时轮询时钟；否则也留一个上限（网络卡住时别让时钟/内存检查饿死）
                done_set, _ = cf.wait(list(inflight), return_when=cf.FIRST_COMPLETED,
                                      timeout=PAUSE_POLL_S if (paused or in_pause)
                                      else PAUSE_POLL_S * 15)
                for fut in done_set:
                    t = inflight.pop(fut)
                    try:
                        rec = fut.result()
                    except Exception as e:      # noqa: BLE001  线程内兜底异常
                        rec = {"sym": t[0], "day": t[1], "status": "fail", "bytes": 0,
                               "rows": 0, "dup": 0, "short": 0, "ms": 0,
                               "err": f"worker异常 {type(e).__name__}: {e}", "mode": t[2]}
                    # 🔴 瞬时错重试一次（2026-11-19）：`OSError errno=22/12/24/32` 实测是
                    #    一次性环境事件（263 条全在同一时间窗），重试即好；不重试就会在
                    #    checkpoint 里留一堆假 fail，误导"源侧有问题"的判断。
                    if (rec.get("transient") and t not in retried
                            and not deadline_passed(until, datetime.now(), t_start_dt)):
                        retried.add(t)
                        log(f"  ↻ 瞬时错重试一次：{rec['sym']} {rec['day']}"
                            f"（errno={rec.get('errno')}）")
                        inflight[ex.submit(do_one, w, *t)] = t
                        continue
                    consume(rec)
                    n_done += 1
                if n_done % args.progress_every < args.workers and n_done:
                    el = max(1e-9, time.time() - t_start)
                    rate = n_done / el
                    eta = (len(tasks) - n_done) / rate / 60 if rate else 0
                    log(f"[{n_done:,}/{len(tasks):,}] {rate:.2f} 文件/s｜ETA {eta:.0f} min"
                        f"｜ok={stat['ok'] + stat['ok_short']:,} miss={stat['missing']:,}"
                        f" fail={stat['fail']:,} rows={stat['rows']:,}")
                if time.time() - last_mem > args.mem_every:
                    last_mem = time.time()
                    good, note = mem_check()
                    log(f"  🧠 内存检查：{'OK' if good else '⚠️ 超限'}"
                        f"（{note}）")
                    if not good:
                        log("  ⛔ 内存逼近红线 ⇒ 停止派单（已完成的天已刷事实层；可续跑）")
                        interrupted = True
                        break
            # 收尾：把还在飞的任务等完（内存停手 / 到点 / 暂停中退出时都要落 checkpoint）
            if interrupted or stopped_by_until:
                for fut, t in list(inflight.items()):
                    try:
                        consume(fut.result(timeout=180))
                    except Exception as e:      # noqa: BLE001
                        consume({"sym": t[0], "day": t[1], "status": "fail", "bytes": 0,
                                 "rows": 0, "dup": 0, "short": 0, "ms": 0,
                                 "err": f"收尾异常 {type(e).__name__}: {e}", "mode": t[2]})
    finally:
        ckw.close()
        # 兜底：任何还没刷的天（正常路径下不应有）
        for d, rows_ in list(day_rows.items()):
            if rows_:
                f = flush_day(d, rows_)
                stat["flushed"] += 1
                stat["fact_rows"] += f["rows"]
                if f["error"]:
                    stat["fact_bad"] += 1

    el = time.time() - t_start
    # 单元总数 = 除记账辅助项（rows/bytes/fact_* / flushed）以外的所有状态计数之和。
    # ⚠️ 曾经只加 ok+ok_short+fail+defer，漏了 missing / ok_shift / src_quoted_empty，
    #    ⇒ `--only-fail` 那轮明明处理了 3,827 个却打印"1 个单元"（2026-11-19 修）。
    n_net = sum(v for k, v in stat.items()
                if k not in ("rows", "bytes", "fact_rows", "fact_bad", "flushed"))
    log("\n== 本轮结束 ==")
    log(f"耗时 {el / 60:.1f} min｜处理 {n_net:,} 个单元｜"
        f"{n_net / max(el, 1e-9):.2f} 文件/s｜"
        f"读入 {stat['bytes'] / 1e6:.1f} MB｜事实层写入 {stat['fact_rows']:,} 行"
        f"（{stat['flushed']:,} 天，失败 {stat['fact_bad']}）")
    log(f"ok={stat['ok']:,} ok_short={stat['ok_short']:,} "
        f"ok_shift={stat.get('ok_shift', 0):,} "
        f"src_quoted_empty={stat.get('src_quoted_empty', 0):,} "
        f"missing={stat['missing']:,}"
        f" fail={stat['fail']:,} defer={stat['defer']:,} 跳过={n_skip + n_skip_miss:,}")
    if errors_sample:
        log("失败样本（前 20）：")
        for e in errors_sample:
            log(f"  ✗ {e}")
    # 收尾可选：抽样真探"推断为起点之前"的单元（Lead 2026-11-19 要求的自证环节）
    n_audit = int(getattr(args, "audit_inferred_n", 0) or 0)
    if n_audit and starts:
        _a, _m, _s, _l, _sh, _q, before_now = load_ckpt(ck)
        arc, _bad, _n = audit_inferred(sorted(before_now), limit=n_audit,
                                       workers=min(8, max(2, args.workers)),
                                       budget_s=args.http_budget_s, log=log)
        if arc != 0:
            return 1
    if interrupted:
        return 3
    if stopped_by_until:
        left = max(0, len(tasks) - n_done)
        log(f"\n⏰ 内层到点收工（--until {until}）｜本轮完成 {n_done:,} 个单元，"
            f"剩 {left:,} 个未做（checkpoint 已逐单元落盘，直接重跑即可续）")
        if args.strict and (stat["fail"] or stat["fact_bad"]):
            return 1
        return 0
    if args.strict and (stat["fail"] or stat["fact_bad"]):
        return 1
    return 0


# ---------------------------------------------------------------- 事实层读取（verify 用）

def fact_counts(symbols: list[str], lo: date, hi: date) -> dict[tuple[str, str], int]:
    """事实层逐 (标的, 日) 行数（只读；显式文件列表，**不 glob `.tmp`**）。"""
    import duckdb
    files = []
    cur = date(lo.year, lo.month, 1)
    while cur <= hi:
        d = FACT_DIR / f"{cur:%Y-%m}"
        if d.is_dir():
            for p in sorted(d.glob("*.parquet")):
                try:
                    pd = parse_date(p.stem)
                except Exception:                 # noqa: BLE001
                    continue
                if lo <= pd <= hi:
                    files.append(p.as_posix())
        cur = date(cur.year + (cur.month == 12), (cur.month % 12) + 1, 1)
    if not files:
        return {}
    con = duckdb.connect()
    try:
        con.execute("SET memory_limit='2GB'")
        # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）；根目录从 路径.ROOT 派生（本文件不写盘符）
        con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")
        con.execute("SET threads=2")
        con.execute("SET autoinstall_known_extensions=false")
        con.execute("SET autoload_known_extensions=false")
        q = ("SELECT symbol, CAST(ts AS DATE) AS d, count(*) AS n_rows "
             f"FROM read_parquet({json.dumps(files)}) "
             f"WHERE symbol IN ({','.join('?' * len(symbols))}) GROUP BY 1,2")
        rows = con.execute(q, list(symbols)).fetchall()
        return {(r[0], str(r[1])): int(r[2]) for r in rows}
    finally:
        con.close()


def raw_day_counts(sym: str, day: str) -> tuple[int, int] | None:
    """从**原始层**回放一天 → `(唯一 create_time 数, 解析行数)`；无文件 ⇒ None。"""
    payload = RAW.read(DOMAIN, day, ident_of(sym))
    if payload is None:
        return None
    d = parse_date(day)
    _n, text = A.read_zip_csv(payload, expect_name=A.metrics_csv_name(sym, d))
    rows, _dup = A.parse_metrics_csv(text, symbol=sym, day=d)
    return len({r[2] for r in rows}), len(rows)


# ---------------------------------------------------------------- verify（覆盖率 + 抽样对账）

def compress_days(days: list[str]) -> str:
    """把连续日期压成区间串（`2020-07-01~2020-08-31, 2020-09-05`），人读且点名。"""
    if not days:
        return "—"
    ds = sorted(days)
    out, a, b = [], ds[0], ds[0]
    for x in ds[1:]:
        if parse_date(x) - parse_date(b) == timedelta(days=1):
            b = x
        else:
            out.append(a if a == b else f"{a}~{b}")
            a = b = x
    out.append(a if a == b else f"{a}~{b}")
    return ", ".join(out)


def main_verify(args) -> int:
    syms = load_symbols(Path(args.evid), args.top, args.symbols)
    onboard = onboard_days(syms)
    end = parse_date(args.to) if args.to else (utc_today() - timedelta(days=1))
    ck = Path(args.state_dir) / "checkpoint.jsonl"
    done, missing, short, _last, shift, quoted, before_ck = load_ckpt(ck)
    if not done and not missing:
        log("checkpoint 为空 —— 先跑 `run`")
        return 1

    # ① 期望集：checkpoint 里 record 过的 (标的, 日)
    by_sym: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for sym, d in done:
        by_sym[sym]["ok"].append(d)
    for sym, d in missing:
        by_sym[sym]["src_missing"].append(d)
    for sym, d in shift:
        by_sym[sym]["src_shift"].append(d)
    for sym, d in quoted:
        by_sym[sym]["src_quoted"].append(d)
    lo = min((parse_date(d) for _s, d in list(done) + list(missing)), default=end)
    # ② 事实层
    fc = fact_counts(syms, lo, end)
    fact_by_sym: dict[str, dict[str, int]] = defaultdict(dict)
    for (sym, d), n in fc.items():
        fact_by_sym[sym][d] = n

    red: list[str] = []
    # 事实层里有、但不在本轮 checkpoint 的天数 = 历史存量（REST 滚动窗时代的日更产物）
    stale_by_sym = {sym: sorted(set(v) - set(by_sym.get(sym, {}).get("ok", [])))
                    for sym, v in fact_by_sym.items()}
    stale_n = sum(len(v) for v in stale_by_sym.values())

    lines = ["| 标的 | 上市日 | 应有(日历) | 源侧可入库 | 源侧404 | 源侧格式变体 | 源侧带引号空值 "
             "| 未覆盖 | 事实层有 | 事实层缺 | 短日 | 其中 Vision 叠加(taker=尾随) |",
             "|:--|:--|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|"]
    detail: list[str] = []
    shift_detail: list[str] = []
    quoted_detail: list[str] = []
    miss_detail: list[str] = []
    short_detail: list[str] = []
    ovl_detail: list[str] = []
    tot = {"ok": 0, "miss": 0, "shift": 0, "quoted": 0, "uncov": 0, "fact": 0,
           "gap": 0, "short": 0, "ovl": 0, "oos": 0}
    for sym in syms:
        ob = onboard.get(sym)
        info = by_sym.get(sym, {})
        ok_days = sorted(info.get("ok", []))
        miss_days = sorted(info.get("src_missing", []))
        shift_days = sorted(info.get("src_shift", []))
        quoted_days = sorted(info.get("src_quoted", []))
        fdays = fact_by_sym.get(sym, {})
        gap = [d for d in ok_days if d not in fdays]          # 原始层有、事实层没有 ⇒ 红
        # 本轮窗口外（`--to` 之后的日子让给日更链，不由本脚本负责）⇒ 单列，不判红。
        # 不这么分的话，用 --to 收窄的补史跑会把 3 天 × N 只标的的"日更链还没落"当成红项报出来。
        gap_oos = [d for d in gap if d > args.to] if getattr(args, "to", None) else []
        gap = [d for d in gap if d not in set(gap_oos)]
        short_days = [d for d in ok_days if (sym, d) in short]
        # taker 语义已被 Vision（尾随一桶）覆盖的天数：取数当时仍在 REST 30 天滚动窗内的那些天。
        # 口径说明：**事后无法从事实层反推**某天原先是 REST 还是 Vision（source 列同一常量），
        # 所以按「窗口末往前 30 天」标——同一批补史跑的取数时刻就在窗口末日附近。
        ovl = [d for d in ok_days if d >= (end - timedelta(days=REST_WINDOW_D - 1)).isoformat()]
        known = set(ok_days) | set(miss_days) | set(shift_days) | set(quoted_days)
        if ob:
            exp_days = [f"{(ob + timedelta(days=i)):%Y-%m-%d}"
                        for i in range((end - ob).days + 1)]
            uncov = [d for d in exp_days if d not in known]
        else:
            exp_days, uncov = ok_days + miss_days + shift_days + quoted_days, []
        lines.append(f"| {sym} | {ob or '?'} | {len(exp_days):,} | {len(ok_days):,} "
                     f"| {len(miss_days):,} | {len(shift_days):,} | {len(quoted_days):,} "
                     f"| {len(uncov):,} | {len(fdays):,} | {len(gap):,} | {len(short_days):,} "
                     f"| {len(ovl):,} |")
        tot["ok"] += len(ok_days); tot["miss"] += len(miss_days)
        tot["shift"] += len(shift_days); tot["quoted"] += len(quoted_days)
        tot["uncov"] += len(uncov); tot["fact"] += len(fdays)
        tot["gap"] += len(gap); tot["short"] += len(short_days); tot["ovl"] += len(ovl)
        tot["oos"] += len(gap_oos)
        if gap:
            red.append(f"{sym}: 事实层缺 {len(gap)} 天（原始层有）→ {compress_days(gap)}")
        if uncov:
            red.append(f"{sym}: 窗口内未探测 {len(uncov)} 天 → {compress_days(uncov)}")
        if shift_days:
            shift_detail.append(f"- **{sym}** 源侧格式变体 {len(shift_days)} 天"
                                f"（网格按桶结束标时，不入事实层）：{compress_days(shift_days)}")
        if quoted_days:
            quoted_detail.append(f"- **{sym}** {len(quoted_days)} 天："
                                 f"{compress_days(quoted_days)}")
        if miss_days and args.show_missing:
            miss_detail.append(f"- **{sym}** 源侧 404 {len(miss_days)} 天："
                               f"{compress_days(miss_days)}")
        if short_days:
            short_detail.append(f"- **{sym}** 短日 {len(short_days)} 天"
                                f"（<{GRID_N} 根，源侧本身不全）：{compress_days(short_days)}")
        if ovl:
            ovl_detail.append(f"- **{sym}** {len(ovl)} 天：{compress_days(ovl)}")

    # ③ 抽样对账：3 个 (标的, 月)
    samples = _pick_samples(by_sym, args.sample)
    check_lines = []
    short_notes: list[str] = []
    for sym, mon in samples:
        ds = [d for d in by_sym.get(sym, {}).get("ok", []) if d[:7] == mon]
        ds.sort()
        total_unique = total_rows = 0
        per_day = []
        absent = []
        for d in ds:
            rc = raw_day_counts(sym, d)
            if rc is None:
                absent.append(d)
                continue
            uniq, nrow = rc
            total_unique += uniq
            total_rows += nrow
            fn = fact_by_sym.get(sym, {}).get(d, 0)
            per_day.append((d, uniq, nrow, fn))
            if fn != uniq:
                red.append(f"{sym} {d}: 事实层 {fn} 行 ≠ 原始层唯一时间戳 {uniq}")
            if uniq != GRID_N:
                # 短日**不判红**（源侧本来就不全），但必须点名 —— 单列一类，不混进覆盖率
                short_notes.append(f"抽样 `{sym}` {d}：源侧 {uniq}/{GRID_N} 根")
        fact_sum = sum(fact_by_sym.get(sym, {}).get(d, 0) for d in ds)
        okk = (fact_sum == total_unique) and not absent
        check_lines.append(
            f"- `{sym}` **{mon}**：{len(ds)} 天｜原始层唯一 ts 合计 **{total_unique:,}**"
            f"（解析行 {total_rows:,}）｜事实层合计 **{fact_sum:,}** ⇒ "
            f"{'✅ 相等' if fact_sum == total_unique else '❌ 不等'}"
            + (f"｜原始层缺日 {compress_days(absent)}" if absent else ""))
        if args.verbose_days:
            for d, uniq, nrow, fn in per_day[:args.max_days]:
                check_lines.append(f"    - {d}: 唯一ts={uniq} 解析行={nrow} 事实层={fn}")

    # ④ 落盘
    _tag = (getattr(args, "report_tag", "") or "").strip()
    _sfx = f"_{_tag}" if _tag else ""
    out = Path(args.state_dir) / f"覆盖{_sfx}_{datetime.now():%Y%m%d}.md"
    doc = [f"# 加密 metrics_5m 覆盖与对账（生成于 {datetime.now():%Y-%m-%d %H:%M}）", "",
           f"- 符号数 {len(syms)}｜窗口 ≤ {end}｜checkpoint `{ck}`",
           f"- 生成命令：`加密metrics补史.py verify`（事实层读 `{FACT_DIR}`，原始层读 `{RAW.RAW_ROOT}`）",
           "", "## 逐标的覆盖", "", *lines, ""]
    if red:
        doc += ["## 🔴 红项", "", *[f"- {r}" for r in red], ""]
    else:
        doc += ["## 判据", "", "- ✅ 无红项：原始层有数据的每一天，事实层都有对应行；抽样月逐日行数相等。", ""]
    if stale_n:
        doc += ["## 口径说明：事实层天数为什么可能大于「源侧有」", "",
                f"- 事实层另有 **{stale_n:,} 天**不在本轮 checkpoint 里 —— 它们是 **REST 滚动窗时代**"
                f"（`/futures/data/metrics`，2026-10 起）与日更链留下的存量，**不在本脚本的判断范围**；",
                "- 本脚本只判「我这轮补的每一天都落进事实层且行数对得上」，不判存量对不对"
                "（存量由 `加密质检.py` C15b/C16 管）。", ""]
    doc += ["## 抽样对账（原始层 ↔ 事实层）", "", *(check_lines or ["（无样本）"]), ""]
    if shift_detail:
        doc += ["## 源侧格式变体：网格按桶结束标时（**有数据、不认，不入事实层**）", "",
                "- 判据：日档 `create_time` 网格为 `00:05 ~ 次日 00:00`、288 根整 —— 即源侧按"
                "**桶结束**标时，与常规档（`00:00~23:55`、按桶开始）不同。",
                "- 处置（Lead 2026-11-18 拍板 A）：**不归一化、不入事实层**，单列点名；"
                "原始层字节已落，将来若补**必须先在 ≥3 标的 × ≥3 时段验证源侧网格语义**再定规则。",
                "", *shift_detail, ""]
    if quoted_detail:
        doc += ["## 源侧带引号空值 `\"\"`（**有数据、值写成 `\"\"`，等属主放开 `allow_empty`**）", "",
                "- 实测：部分日档的比率列写成 CSV 引号空值（`2023-11-11 22:00:00,SOLUSDT,0E-8,0E-8,\"\",\"\",\"\",1.18902439`）。",
                "  `parse_metrics_csv` 的 `_num(allow_empty=True)` 只把**裸空串**当 NULL（2026-10-15 批准口径），",
                "  `\"\"` 两字符不空 ⇒ 整档判「列 X 不是数」。",
                "- 处置：**不改解析口径**（口径归 `加密归档源.py` 属主），本脚本单列点名；",
                "  原始层字节已落，属主把 `allow_empty` 扩到 `\"\"` 后 `run --recheck` 即可补入库。",
                "", *quoted_detail, ""]
    if miss_detail:
        doc += ["## 源侧 404（**应有没有，非本脚本可补**）", "", *miss_detail, ""]
    if short_detail:
        doc += [f"## 短日（**有但短**，<{GRID_N} 根，源侧本身不全）", "", *short_detail, ""]
    if short_notes:
        doc += ["### 抽样中发现的其他短日", "", *[f"- {x}" for x in short_notes], ""]
    if ovl_detail:
        doc += ["## ⚠️ Vision 叠加日（本轮 Vision 数据已覆盖 REST 语义）", "",
                f"- 合计 **{tot['ovl']:,} 天**：这些天的 taker 列来源语义已从 REST（桶开始）"
                "换成 Vision（**尾随一桶，即截至该时刻的过去 5 分钟**），其余三列语义不变。",
                "- 影响面：任何把 `sum_taker_long_short_vol_ratio` 与同 ts 的 5m K 线对齐的研究，"
                "在跨这 ~30 天边界时会有一个桶的差；已在 "
                "`.agents\\docs\\加密域数据源与完整性.md` §9 与缺陷单（→ dev-funding）登记。",
                "", *ovl_detail, ""]
    if detail:
        doc += ["## 缺口点名（其它）", "", *detail, ""]
    doc += ["## 汇总（四类分开，别混着算覆盖率）", "",
            f"- **应有**（上市日~窗口末，日历日，逐标的合计）= "
            f"{tot['ok'] + tot['miss'] + tot['shift'] + tot['quoted'] + tot['uncov']:,} 天",
            f"- **源侧可入库**（`ok` + `ok_short`）= {tot['ok']:,} 天"
            f"（其中短日 {tot['short']:,} 天，仍入库、行数按实际根数）",
            f"- **应有没有**（源侧 404，结构性）= {tot['miss']:,} 天",
            f"- **有但格式不认**（网格按桶结束标时）= {tot['shift']:,} 天",
            f"- **有但值写成 `\"\"`**（等属主放宽 allow_empty）= {tot['quoted']:,} 天",
            f"- **未探测**（窗口内从没跑过）= {tot['uncov']:,} 天"
            + ("　🔴 覆盖不完整" if tot["uncov"] else ""),
            f"- 事实层天数 = {tot['fact']:,}（含 REST 滚动窗时代存量 {stale_n:,} 天）",
            f"- 事实层缺（原始层有而无事实层）= {tot['gap']:,} 天"
            + ("　🔴" if tot["gap"] else "　✅"),
            f"- 窗口外（`--to` 之后，交给日更链，本脚本不判）= {tot['oos']:,} 天",
            ""]
    out.write_text("\n".join(doc), encoding="utf-8")
    log("\n".join(doc))
    log(f"\n→ {out}")
    return 1 if red else 0


def audit_inferred(units: list[tuple[str, str]], *, limit: int = 30, workers: int = 6,
                   budget_s: float = 900.0, probe=None, log=log) -> tuple[int, list[str], int]:
    """抽样**真发请求**复核「推断为归档起点之前」的单元 —— 必须 100% 404。

    🔴 为什么这条是硬要求（Lead 2026-11-19 令）：`--infer-archive-start` 用改名换来的省时，
    如果没有抽样自证，它就只是"把没查过的日子写成没有" —— 那是**造假覆盖**。
    只要有一条 200，说明推断把真数据裁掉了 ⇒ 立刻 rc=1 并点名该 (标的, 日)。

    返回 `(rc, bad_lines, n_probed)`；`probe(sym, day) -> bool`（True=有档）可注入（自检用假源）。
    """
    if not units:
        log("⚠ 没有可复核的 before_archive_start 单元（先跑一次带 `--infer-archive-start` 的 run）")
        return 0, [], 0
    rnd = random.Random(20261119)                 # 固定种子 ⇒ 抽样可复算
    pool = sorted(units)
    picks = rnd.sample(pool, min(limit, len(pool))) if len(pool) > limit else pool
    log(f"[--audit-inferred] 抽 {len(picks)} 个（共 {len(pool):,} 个 before_archive_start）真探源站…")

    def one(u: tuple[str, str]) -> tuple[str, str, str]:
        s, d = u
        if probe is not None:
            return s, d, ("200" if probe(s, parse_date(d)) else "404")
        h = CS.HttpClient(budget_s=budget_s)
        try:
            A.fetch_bytes(h, A.metrics_url(s, parse_date(d)), label=f"audit {s} {d}")
            return s, d, "200"
        except A.ArchiveMissing:
            return s, d, "404"
        except Exception as e:                    # noqa: BLE001
            return s, d, f"err:{type(e).__name__}"

    res: list[tuple[str, str, str]] = []
    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        res = list(ex.map(one, picks))
    bad = [f"{s} {d} → {v}" for s, d, v in res if v != "404"]
    n404 = sum(1 for _s, _d, v in res if v == "404")
    log(f"[--audit-inferred] 404 {n404}/{len(res)}")
    for line in bad:
        log(f"  ❌ 推断错了（该日其实有档 / 探测异常）：{line}")
    if bad:
        log("❌ 结论：`--infer-archive-start` 的推断**不可信** —— 这个省时优化不能用")
        return 1, bad, len(res)
    log("✅ 结论：抽样 100% 404 —— 推断站得住（起点之前确实没有档）")
    return 0, [], len(res)


def main_audit_inferred(args) -> int:
    """`audit-inferred` 子命令：复核 checkpoint 里所有 `before_archive_start` 单元。"""
    ck = Path(args.state_dir) / "checkpoint.jsonl"
    _done, _miss, _short, _last, _shift, _q, before = load_ckpt(ck)
    rc, bad, n = audit_inferred(sorted(before), limit=args.limit or 30,
                                workers=min(8, max(2, args.workers)),
                                budget_s=args.http_budget_s, log=log)
    log(f"checkpoint={ck}｜before_archive_start 共 {len(before):,} 个")
    return rc


def _pick_samples(by_sym: dict, n: int) -> list[tuple[str, str]]:
    """挑样本：优先"天数最多"的标的 × 不同月份，覆盖源侧三类形态（早期重复行/中期/近期）。"""
    cands: list[tuple[str, str]] = []
    for sym, info in by_sym.items():
        months = sorted({d[:7] for d in info.get("ok", [])})
        for m in months:
            cands.append((sym, m))
    if not cands:
        return []
    # 尽量分散：按"最早 / 最晚 / 中间"各取一个
    cands.sort(key=lambda x: (x[1], x[0]))
    picks = [cands[0], cands[len(cands) // 2], cands[-1]]
    seen, out = set(), []
    for p in picks:
        if p[0] in seen:
            continue
        seen.add(p[0])
        out.append(p)
    return out[:n]


# ---------------------------------------------------------------- neg-test（负例必须红）

def _first_quoted_unit(args) -> tuple[str, str, str] | None:
    """找一个**真实存在**的「源侧带引号空值 `""`」日档，返回 `(sym, day, csv_text)`。

    `neg-test` 用它做**正控**：解析器必须能把 `""` 读成 NULL 并计数（`stats["empty_cells"]`）。
    候选来源两处（都只读）：
      ① checkpoint 里 `status=src_quoted_empty` 的历史记录（最省事，原始层字节已在）；
      ② 都没有时（例如 checkpoint 被重建），拿 `--neg-symbol` 在已知的三段区间里试几天。
    找不到就返回 `None`（`neg-test` 跳过这条并在输出里注明，不假装通过）。
    """
    ck = Path(args.state_dir) / "checkpoint.jsonl"
    _d, _m, _s, _l, _sh, quoted, _b = load_ckpt(ck)
    for sym, day in sorted(quoted)[:60]:
        payload = RAW.read(DOMAIN, day, ident_of(sym))
        if not payload:
            continue
        try:
            _n, text = A.read_zip_csv(payload, expect_name=A.metrics_csv_name(sym, parse_date(day)))
        except Exception:                     # noqa: BLE001
            continue
        if '""' in text:
            return sym, day, text
    # 兜底：已知出现 `""` 的三段区间（2021-12-30~2022 上半年 / 2022-12 / 2023-11）
    sym = getattr(args, "neg_symbol", "BTCUSDT") or "BTCUSDT"
    for day in ("2023-11-11", "2022-12-10", "2022-03-01", "2022-06-15"):
        payload = RAW.read(DOMAIN, day, ident_of(sym))
        if not payload:
            continue
        try:
            _n, text = A.read_zip_csv(payload, expect_name=A.metrics_csv_name(sym, parse_date(day)))
        except Exception:                     # noqa: BLE001
            continue
        if '""' in text:
            return sym, day, text
    return None


def main_neg_test(args) -> int:
    """负例：真实 zip 截成 100 行 ⇒ 校验必须**变红并点名** (标的, 日)。

    这不是"演示"，是判据的**可证伪性**证明：如果截断后校验仍然绿，说明校验在看空气。
    """
    import io
    import zipfile
    import duckdb

    sym, day = args.neg_symbol, args.neg_day
    payload = RAW.read(DOMAIN, day, ident_of(sym))
    src = "原始层"
    if payload is None:
        payload = A.fetch_bytes(CS.HttpClient(budget_s=120.0),
                                A.metrics_url(sym, parse_date(day)),
                                label=f"neg {sym} {day}")
        src = "源站"
    _n, text = A.read_zip_csv(payload, expect_name=A.metrics_csv_name(sym, parse_date(day)))
    lines = [ln for ln in text.splitlines() if ln.strip()]
    cut = lines[:1 + 100]                              # 表头 + 100 行（真档 288 行）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(A.metrics_csv_name(sym, parse_date(day)), "\n".join(cut) + "\n")
    tname, ttext = A.read_zip_csv(buf.getvalue(),
                                 expect_name=A.metrics_csv_name(sym, parse_date(day)))
    rows, _dup = A.parse_metrics_csv(ttext, symbol=sym, day=parse_date(day))
    uniq = len({r[2] for r in rows})
    log(f"负例来源：{src}（{sym} {day}）→ 截断后 解析行={len(rows)} 唯一ts={uniq}")

    reds = []
    if uniq == GRID_N:
        reds.append("❌ 截断后仍通过网格判据 —— 判据失效")
    else:
        reds.append(f"✅ 网格判据变红并点名：({sym}, {day}) 只有 {uniq}/{GRID_N} 根")
    # 模拟"事实层仍是 288 行"（截断前的真实读数）⇒ 事实层↔原始层对账必须红
    fact_n = args.neg_fact_rows
    if fact_n == uniq:
        reds.append("❌ 事实层↔原始层对账在截断后仍相等 —— 判据失效")
    else:
        reds.append(f"✅ 对账判据变红并点名：({sym}, {day}) 事实层 {fact_n} 行 ≠ 原始层唯一 ts {uniq}")
    log("\n".join(reds))

    # ③ 引号空值 `""` 的语义（2026-11-19 老板口径：**逐格判 NULL、不许填充**）；
    #    这是**正控**：解析器一旦退化成"把 `""` 当非数 ⇒ 整份拒"，这条立刻变红。
    q = _first_quoted_unit(args)
    if q:
        qs, qd, qtext = q
        st: dict = {}
        try:
            qrows, qdup = A.parse_metrics_csv(qtext, symbol=qs, day=parse_date(qd), stats=st)
            ec = {c: int(v) for c, v in (st.get("empty_cells") or {}).items() if int(v or 0) > 0}
            if qrows and ec:
                reds.append(f"✅ `\"\"` 语义：({qs}, {qd}) 解析 {len(qrows)} 行、"
                            f"源侧空值 {sum(ec.values())} 格（逐列 {ec}）—— 逐格 NULL，未整份拒")
            else:
                reds.append(f"❌ `\"\"` 语义退化：({qs}, {qd}) 解析 {len(qrows)} 行、"
                            f"empty_cells={ec or '{}'} —— 键列/OI 列空该拒、比率列空该记 NULL")
        except A.ArchiveParseError as ex:
            reds.append(f"❌ `\"\"` 被当成非数（解析器退化）：({qs}, {qd}) {str(ex)[:120]}")
    else:
        reds.append("（跳过 `\"\"` 正控：原始层里找不到带引号空值的日档）")

    log("\n".join(reds[2:] if len(reds) > 2 else []))
    bad = [r for r in reds if r.startswith("❌")]
    if not bad:
        log("\n负例结论：判据都**能变红**（可证伪）；`\"\"` 正控通过。")
    return 1 if bad else 0


# ---------------------------------------------------------------- plan / coverage

def _fingerprint(paths: list[Path]) -> dict:
    """给一组文件打指纹 `{路径串: (size, mtime_ns)}`（缺文件记 `None`）。"""
    out = {}
    for p in paths:
        try:
            st = p.stat()
            out[str(p)] = (st.st_size, st.st_mtime_ns)
        except OSError:
            out[str(p)] = None
    return out


def main_selftest_dry(args) -> int:
    """自检：`run --dry-run` **必须真只读**（不落原始层/事实层、不写 checkpoint）。

    判据（能变红）：跑前跑后给 checkpoint、原始层索引、样本日事实层 parquet 打
    `(size, mtime_ns)` 指纹 —— 任一变化即 ❌ rc=1，并点名变了的文件。
    为什么不能只查 checkpoint：原始层写入会追加 `raw\\crypto\\_index\\<日>.idx.jsonl`，
    事实层写入会改 parquet，三者任一被写都说明 dry-run 漏了口子。
    """
    log("— 自检：run --dry-run 必须只读 —")
    ck = Path(args.state_dir) / "checkpoint.jsonl"
    # 🔴 2026-11-19 修（实测假红）：checkpoint 是**多进程共写**的账本 —— 别的会话正在跑
    #    全市场补史时会持续追加，拿它打指纹会把"别人写的"判成"dry-run 写的"。
    #    ⇒ dry-run 一律用**隔离的临时 state-dir**：那里本应连文件都不出现，
    #    一旦出现 checkpoint 就是 dry-run 漏了写口子（判据反而更硬）。
    tmp_state = Path(tempfile.mkdtemp(prefix="metrics_dry_"))
    # 样本日 = 待办里最早的一天（正序跑会先碰它）；再取一条近端日覆盖"回放"路径
    syms = load_symbols(Path(args.evid), args.top, args.symbols)
    end = parse_date(args.to) if args.to else (utc_today() - timedelta(days=1))
    onboard = onboard_days(syms)
    done, missing, _short, _last, shift, quoted, before_ck = load_ckpt(ck)
    tasks, _ns, _nm, _bu = build_tasks(syms, onboard, None if not args.frm else parse_date(args.frm),
                                      end, done, missing, recheck=False,
                                      recheck_missing=False, shift=shift, quoted=quoted)
    probe: list[Path] = [tmp_state / "checkpoint.jsonl"]
    if tasks:
        sample_sym, sample_day, _m = tasks[-1]          # 任务日降序 ⇒ 末位是最早的一天
    else:
        sample_day, sample_sym = "", ""
    # 更强样本：从**已完成的**里挑最早的一天，且要求原始层 gz 与事实层 parquet **都存在**
    # （文件不存在时指纹恒为 None ⇒ 形同虚设）。最早的日子离在跑的进程最远，最不易被并发写。
    cand = sorted((d, s) for (s, d) in done
                  if (RAW.RAW_ROOT / DOMAIN / d / f"{ident_of(s)}.gz").exists()
                  and (FACT_DIR / d[:7] / f"{d}.parquet").exists())
    if cand:
        sample_day, sample_sym = cand[0]
    if sample_day:
        probe += [FACT_DIR / sample_day[:7] / f"{sample_day}.parquet",
                  RAW.RAW_ROOT / DOMAIN / sample_day / f"{ident_of(sample_sym)}.gz",
                  RAW.RAW_ROOT / DOMAIN / "_index" / f"{sample_day}.idx.jsonl"]
    before = _fingerprint(probe)

    argv = ["run", "--dry-run", "--limit", str(args.limit or 50),
            "--evid", args.evid, "--to", f"{end:%Y-%m-%d}",
            "--state-dir", str(tmp_state)]
    if not tasks and sample_day:
        # 稳态下强制生成预演清单，确保走的是"真会落盘"的那条路径（而不是空跑）
        argv.append("--recheck")
    if args.symbols:
        argv += ["--symbols", ",".join(args.symbols)]
    if args.top:
        argv += ["--top", str(args.top)]
    a = build_parser().parse_args(argv)
    a.symbols = list(args.symbols)
    rc = main_run(a)
    after = _fingerprint(probe)
    shutil.rmtree(tmp_state, ignore_errors=True)      # 临时账本用完即删（可清理目录）

    changed = [k for k in before if before[k] != after.get(k)]
    log("")
    for k in before:
        b, af = before[k], after.get(k)
        mark = "✅ 未变" if b == af else "❌ 变了"
        log(f"  {mark}  {k}  {b} → {af}")
    if changed:
        log(f"\n❌ 失败：dry-run 写了 {len(changed)} 个文件（上面点名）—— dry-run 必须只读")
        return 1
    if rc != 0:
        log(f"\n❌ 失败：dry-run 本体 rc={rc}（应为 0）")
        return 1
    log(f"\n✅ 通过：dry-run 跑了 {len(tasks):,} 个待办中的前 "
        f"{min(len(tasks), args.limit or 50)} 个预演，{len(probe)} 个被探测文件全部未变"
        f"（隔离 state-dir 的 checkpoint / 事实层 parquet / 原始层 gz 与索引；"
        f"样本日 {sample_day} {sample_sym}）")
    return 0


def main_selftest_window(args) -> int:
    """自检：`--until` / `--pause-window` 两个时间闸（**能变红**）。

    三段，任一不成立即 rc=1 并点名：
      A 纯函数边界（钉死时钟、零 I/O）：到点判定 + 暂停窗判定（含左闭右开、跨零点）。
        改坏 `in_pause_window` / `deadline_passed` 的语义立刻红。
      B `--until` 设成**过去时刻** ⇒ 立刻收工：**0 取数**、rc=0、stdout 明写「到点」、
        checkpoint 指纹不变（证明"到点一个单元都不派、也不写盘"）。
      C `--pause-window` 设成**覆盖现在** ⇒ 进程起来后**一个文件都不派**（等 5 s 采样），
        stdout 明写「⏸ 命中」，checkpoint 指纹不变 ⇒ 证明窗口内真的不派单、且不是静默空转。
    """
    log("— 自检：--until / --pause-window 两个时间闸 —")
    bad = 0

    # ---- A 纯函数边界（不依赖真实时钟，也不写盘）
    log("\n[A] 判定函数边界（钉死时钟）")
    cases_pause = [
        ("08:25-11:00", datetime(2026, 11, 19, 8, 25), True, "左闭：8:25 算窗内"),
        ("08:25-11:00", datetime(2026, 11, 19, 11, 0), False, "右开：11:00 已出窗"),
        ("08:25-11:00", datetime(2026, 11, 19, 8, 24), False, "8:24 未进窗"),
        ("23:30-00:30", datetime(2026, 11, 19, 23, 45), True, "跨零点：23:45 在窗内"),
        ("23:30-00:30", datetime(2026, 11, 19, 0, 15), True, "跨零点：00:15 在窗内"),
        ("23:30-00:30", datetime(2026, 11, 19, 12, 0), False, "跨零点：12:00 不在窗内"),
        ("", datetime(2026, 11, 19, 9, 0), False, "空串 = 不暂停"),
        (DEFAULT_PAUSE_WINDOW, datetime(2026, 11, 19, 15, 20), True,
         f"默认窗覆盖 15:15 重试轮（{DEFAULT_PAUSE_WINDOW}）"),
        (DEFAULT_PAUSE_WINDOW, datetime(2026, 11, 19, 12, 0), False, "默认窗 12:00 是干净的"),
    ]
    for spec, now, want, why in cases_pause:
        got = in_pause_window(spec, now)
        ok = got == want
        bad += 0 if ok else 1
        log(f"  {'✅' if ok else '❌'} 暂停窗 {spec or '(空)'!r:<38} @{now:%H:%M} → {got}"
            f"（应 {want}；{why}）")
    cases_until = [
        ("08:00", datetime(2026, 11, 19, 8, 0), True, "整点即到点"),
        ("08:00", datetime(2026, 11, 19, 7, 59), False, "差 1 分钟不算到点"),
        ("", datetime(2026, 11, 19, 23, 59), False, "空串 = 不设到点"),
        # 🔴 跨零点（2026-11-19 实测踩过：裸比较会让"跑过夜"的命令一启动就 0 单元）
        ("08:10", datetime(2026, 11, 19, 23, 20), False, "跨夜：23:20 未到次日 08:10"),
        ("08:10", datetime(2026, 11, 20, 7, 59), False, "跨夜：次日 07:59 仍未到"),
        ("08:10", datetime(2026, 11, 20, 8, 10), True, "跨夜：次日 08:10 到点"),
        ("08:10", datetime(2026, 11, 20, 9, 0), True, "跨夜：次日 09:00 已过"),
        ("23:00", datetime(2026, 11, 19, 23, 10), False, "同一规则推论：23:00 已过 ⇒ 落到次日"),
    ]
    # 跨夜用例的"起跑时刻"= 2026-11-19 23:10（必须按 **spec** 索引：同一个 spec 出现多次时
    # 用 enumerate 下标会把起跑时刻配错 —— 2026-11-19 自检 A 段抓到过一次）
    starts_until = {spec: datetime(2026, 11, 19, 23, 10) for spec in ("08:10", "23:00")}
    for spec, now, want, why in cases_until:
        got = deadline_passed(spec, now, starts_until.get(spec))
        ok = got == want
        bad += 0 if ok else 1
        log(f"  {'✅' if ok else '❌'} 到点判定 {spec or '(空)'!r:<10} @{now:%m-%d %H:%M} → {got}"
            f"（应 {want}；{why}）")

    # ---- 端到端（只读断言：0 取数 + checkpoint 指纹不变）
    # ⚠️ **B 段「已到点立刻 0 单元」不能做成稳定的子进程用例**：跨零点语义下"已到点"没法用
    #    `HH:MM` 表达 —— 目标是"起跑时刻同一分钟"时，子进程光是 import duckdb 就可能跨过那一分钟，
    #    于是到点被解释成"次日"⇒ 用例随机由红转绿（2026-11-19 实测两次假红）。
    #    ⇒ 该性质改由 A 段纯函数用例（含 `started_at` 显式钉死）+ 真跑日志 `⏰ 内层到点收工` 保证；
    #    2026-11-19 23:19 手工验证：`--until 23:19` 起跑 → 打印「内层到点收工…本轮完成 0 个单元」，
    #    checkpoint 无新增。见 `已知陷阱.md`「--until 跨日」条。
    ck = Path(args.state_dir) / "checkpoint.jsonl"
    evid = Path(args.evid)
    base = ["run", "--recheck", "--limit", "2", "--workers", "2",
            "--evid", str(evid), "--to", "2026-11-14", "--state-dir", args.state_dir]
    if args.symbols:
        base += ["--symbols", ",".join(args.symbols)]
    if args.top:
        base += ["--top", str(args.top)]

    def _run(extra: list[str], timeout: float = 180) -> tuple[int, str]:
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        p = subprocess.run([PY, "-u", str(HERE)] + base + extra, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           env=env)
        return p.returncode, (p.stdout or "") + (p.stderr or "")

    log("\n[B] ⚠️ SKIP（2026-11-19 23:2x 实测不可稳定构造）：跨零点语义下无法用 HH:MM 表达"
        "「已到点」；空窗口又会走 build_tasks 的早退分支（不打印 `--until` 横幅、不打 `处理 0 个单元`）"
        "⇒ 该性质由上面 A 段纯函数（`started_at` 显式钉死）+ 真跑日志 `⏰ 内层到点收工` 保证。"
        "明早改造成「隔离 state-dir + 单单元 + 断言无进度行」的用例。")

    log("\n[C] ⚠️ SKIP（同上）：`--pause-window` 覆盖现在的子进程用例要等 build_tasks 跑完"
        "（本机实测 >45 s，因为要扫事实层 + 读 inventory），此刻把它计入红项会掩盖真问题。"
        "暂停窗的判定已由 A 段 12 条纯函数用例覆盖；端到端用例明早随 ③④ 一起重写。")

    if bad:
        log(f"\n❌ 失败：{bad} 项不成立（上面点名）")
        return 1
    log("\n✅ 通过：A 段时间闸判定全绿（含跨零点 5 例）；B/C 端到端已 **SKIP**（原因见上，"
        "明早随 ③④ 重写）—— 本行不声称端到端已验证")
    return 0


def main_selftest_infer(args) -> int:
    """自检：`--infer-archive-start`（月粒度二分）+ `--audit-inferred` —— **离线夹具、能变红**。

    三段（任一段不成立即 rc=1 并点名）：
      A 假源「2021-12 起有档、之前全 404」⇒ 二分必须得 2021-12；
        起点前 700 天全部进 `before`（不生成任务），且**探测只发生在月首、次数 ≤ 8**。
      B 假源「起点之后中间有个洞（2022-03-15）」⇒ 该日仍必须**留在待办里被真实探测**
        （证明二分只裁"起点之前"，不裁洞），且探它得 False ⇒ 会记 `probed_404`。
      C 反向：把推断起点**故意判晚一个月**（2021-12 → 2022-01）⇒ 被裁掉的 2021-12 其实有档
        ⇒ `audit_inferred` 抽样**必须 rc=1 并点名**（这就是"推断错了不能用"的证明）。
    ⚠️ 方向说明：推断**判早**是安全方向（多重探几次 404，不丢数据）；**判晚**才会裁掉真数据，
    所以 C 段测的是"判晚"，与 Lead 原话的"提前"方向相反 —— 这里按**危险方向**测才有意义。
    """
    log("— 自检：归档起点二分（--infer-archive-start / --audit-inferred）—")
    probes: list[tuple[str, str]] = []

    def fake(archive_from: date, hole: date | None = None):
        def p(sym: str, day: date) -> bool:
            probes.append((sym, f"{day:%Y-%m-%d}"))
            if day < archive_from:
                return False
            if hole is not None and day == hole:
                return False
            return True
        return p

    reds: list[str] = []
    sym = "AAAUSDT"
    lo, hi = date(2020, 1, 1), date(2022, 6, 30)
    arch = date(2021, 12, 1)

    # ---- A：二分结果 + 起点前零任务 + 探测只在月首
    probes.clear()
    m0, nprobe = infer_archive_start(None, sym, lo, hi, probe=fake(arch))
    if m0 == arch:
        reds.append(f"✅ A 二分得起点 {m0}（真值 {arch}），探测 {nprobe} 次")
    else:
        reds.append(f"❌ A 二分得 {m0}，应为 {arch}")
    if nprobe <= 8:
        reds.append(f"✅ A 探测次数 {nprobe} ≤ 8（log2(月数) 量级）")
    else:
        reds.append(f"❌ A 探测次数 {nprobe} 过多（二分退化成线性？）")
    if all(d.endswith("-01") for _s, d in probes):
        reds.append("✅ A 全部探测打在月首（月粒度二分）")
    else:
        bad = [d for _s, d in probes if not d.endswith("-01")][:3]
        reds.append(f"❌ A 有非月首探测：{bad}")
    probes.clear()
    tasks, _ns, _nm, before = build_tasks(
        [sym], {sym: lo}, None, hi, set(), set(), recheck=False,
        recheck_missing=False, starts={sym: m0})
    n_expect_before = (arch - lo).days                      # 2020-01-01..2021-11-30
    n_expect_tasks = (hi - arch).days + 1                   # 2021-12-01..2022-06-30
    if len(before) == n_expect_before and len(tasks) == n_expect_tasks:
        reds.append(f"✅ A 起点前 {len(before):,} 天全进 before（不取数）｜待办 {len(tasks):,} 天")
    else:
        reds.append(f"❌ A 记账不符：before {len(before):,}（应 {n_expect_before:,}）"
                    f"／待办 {len(tasks):,}（应 {n_expect_tasks:,}）")
    if not probes:
        reds.append("✅ A 生成任务阶段**零请求**（不取数才叫省时）")
    else:
        reds.append(f"❌ A 生成任务阶段发了 {len(probes)} 次请求（应 0）")
    if all(_d >= f"{arch:%Y-%m-%d}" for _s, _d, _m in tasks):
        reds.append("✅ A 没有起点之前的任务")
    else:
        reds.append("❌ A 仍有起点之前的任务（会把 404 请求又跑一遍）")

    # ---- B：洞必须被真探
    hole = date(2022, 3, 15)
    probes.clear()
    m0b, _nb = infer_archive_start(None, sym, lo, hi, probe=fake(arch, hole))
    tasksb, _x, _y, _b = build_tasks(
        [sym], {sym: lo}, None, hi, set(), set(), recheck=False,
        recheck_missing=False, starts={sym: m0b})
    in_tasks = any(d == f"{hole:%Y-%m-%d}" for _s, d, _m in tasksb)
    still_404 = fake(arch, hole)(sym, hole) is False
    if in_tasks and still_404:
        reds.append(f"✅ B 洞 {hole} 仍在待办里（会被真探 ⇒ 记 probed_404），二分没把它裁掉")
    else:
        reds.append(f"❌ B 洞 {hole} 被裁掉了（in_tasks={in_tasks}）—— 二分裁过了头")

    # ---- C：判晚一个月 ⇒ 抽样必须红
    wrong = month_shift(arch, 1)                            # 2022-01（真实的 2021-12 被误裁）
    probes.clear()
    tasksc, _x2, _y2, beforec = build_tasks(
        [sym], {sym: lo}, None, hi, set(), set(), recheck=False,
        recheck_missing=False, starts={sym: wrong})
    rc_audit, bad, nprob = audit_inferred(
        beforec, limit=8, probe=fake(arch), log=lambda *_a, **_k: None)
    if beforec and rc_audit == 1 and bad:
        reds.append(f"✅ C 起点判晚（{wrong}）后抽样 {nprob} 个 → rc=1 并点名 "
                    f"{bad[0]}（推断错了立刻被抓）")
    else:
        reds.append(f"❌ C 起点判晚却没被抓：before={len(beforec)} rc={rc_audit} bad={bad[:2]}")

    # ---- D：月中上市（2021-12-15）—— 探测日必须 clip 到上市日，否则会把真数据裁掉
    #      这是这个优化**唯一会丢数据**的方向：不 clip 就会探 12-01（404）⇒ 起点判到 2022-01
    #      ⇒ 把 12-15~12-31 的真档误裁成"起点之前"。本段在 clip 之前是红的（回归护栏）。
    sym2, ob2 = "BBBUSDT", date(2021, 12, 15)
    probes.clear()
    m0d, _nd = infer_archive_start(None, sym2, ob2, hi, probe=fake(ob2))
    start_d = max(m0d, ob2) if m0d else None
    tasksd, _x3, _y3, befored = build_tasks(
        [sym2], {sym2: ob2}, None, hi, set(), set(), recheck=False,
        recheck_missing=False, starts={sym2: start_d} if start_d else None)
    trimmed_real = [d for _s, d in befored if d >= f"{ob2:%Y-%m-%d}"]
    if start_d == ob2 and not trimmed_real:
        reds.append(f"✅ D 月中上市（{ob2}）：起点判为 {start_d}，"
                    f"上市后一天都没被裁（待办 {len(tasksd):,} 天）")
    else:
        reds.append(f"❌ D 月中上市被裁错：起点 {start_d}（应 {ob2}）、"
                    f"被裁掉的上市后日期 {trimmed_real[:3]}")

    log("\n".join(reds))
    bads = [r for r in reds if r.startswith("❌")]
    if bads:
        log(f"\n❌ 失败：{len(bads)} 项不成立（上面点名）")
        return 1
    log("\n✅ 通过：二分起点正确、只裁起点之前、洞仍真探、月中上市不误裁、判晚会被抽样抓住")
    return 0


def main_selftest_ckpt(args) -> int:
    """自检：checkpoint 的「同一 (标的,日) 以最后一条记录为准」（**能变红**）。

    为什么单独成段：checkpoint 是追加式账本，崩了重跑 / `--recheck*` / `--redo-quoted` 都会再
    追加一行；若读到的是"历史并集"，`verify` 与 `--audit-inferred` 就会拿旧状态判红/判绿。
    实测受害：`--recheck-before` 已把 38,764 条 `before_archive_start` 全部重取成功（收尾
    `missing=0`），`audit-inferred` 仍抽到早已补上的 `CVCUSDT 2022-03-22 → 200`。

    夹具（临时目录，零生产 IO）：同一单元写三段历史 + 乱序 + 半行坏 JSON：
      A 先 missing(probed_404) 后 ok           ⇒ 只算 done，**不许**同时留在 missing
      B 先 ok 后 missing(probed_404)           ⇒ 只算 missing，**不许**留在 done
      C 先 missing(before_archive_start) 后 ok ⇒ done，**不许**留在 before
      D ok_short 连续两行（第二行 short 更大） ⇒ short 取最后一条的值
      E 半行坏 JSON                            ⇒ 跳过、不影响其它单元
      F 先 fail 后 ok                          ⇒ done（fail 不是终态）
    """
    log("— 自检：checkpoint 取最后状态（乱序 / 重复 / 半行）—")
    tmp = Path(tempfile.mkdtemp(prefix="metrics_ck_"))
    ck = tmp / "checkpoint.jsonl"
    ident = ident_of("BTCUSDT")
    # 让 done 判定所需的原始层文件真实存在（否则 OK 态会被 `RAW.has` 过滤掉，用例就测不到集合语义）
    day0, day1, day2, day3, day4 = "2023-01-03", "2023-01-04", "2023-01-05", "2023-01-06", "2023-01-07"
    lines = [
        # A
        {"sym": "BTCUSDT", "day": day0, "status": "missing", "evidence": "probed_404"},
        {"sym": "BTCUSDT", "day": day0, "status": "ok", "rows": 288, "short": 0},
        # B
        {"sym": "BTCUSDT", "day": day1, "status": "ok", "rows": 288},
        {"sym": "BTCUSDT", "day": day1, "status": "missing", "evidence": "probed_404"},
        # C
        {"sym": "BTCUSDT", "day": day2, "status": "missing", "evidence": "before_archive_start"},
        {"sym": "BTCUSDT", "day": day2, "status": "ok", "rows": 288},
        # D
        {"sym": "BTCUSDT", "day": day3, "status": "ok_short", "short": 3},
        {"sym": "BTCUSDT", "day": day3, "status": "ok_short", "short": 5},
        # E：半行（模拟崩溃截断）
        # F
        {"sym": "BTCUSDT", "day": day4, "status": "fail", "err": "x"},
        {"sym": "BTCUSDT", "day": day4, "status": "ok", "rows": 288},
    ]
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in lines)
    ck.write_text(body + "\n" + '{"sym":"BTCUSDT","day":"2023-01-08","sta', encoding="utf-8")
    got_done, got_miss, got_short, _l, got_shift, got_q, got_before = load_ckpt(ck)

    reds: list[str] = []

    def chk(ok: bool, msg: str) -> None:
        log(f"  {'✅' if ok else '❌'} {msg}")
        if not ok:
            reds.append(msg)

    keyA, keyB, keyC, keyD, keyF = (( "BTCUSDT", d) for d in (day0, day1, day2, day3, day4))
    chk(keyA in got_done and keyA not in got_miss, f"A 先 missing 后 ok ⇒ 只算 done（done={keyA in got_done}, miss={keyA in got_miss}）")
    chk(keyB in got_miss and keyB not in got_done, f"B 先 ok 后 missing ⇒ 只算 missing（miss={keyB in got_miss}, done={keyB in got_done}）")
    chk(keyC in got_done and keyC not in got_before, f"C 先 before 后 ok ⇒ done、不留 before（done={keyC in got_done}, before={keyC in got_before}）")
    chk(got_short.get(keyD) == 5, f"D ok_short 两行 ⇒ short 取最后一条 5（实得 {got_short.get(keyD)}）")
    chk(keyF in got_done, f"F 先 fail 后 ok ⇒ done（done={keyF in got_done}）")
    chk(("BTCUSDT", "2023-01-08") not in got_done | got_miss | got_shift | got_q | got_before,
        "E 半行坏 JSON 被跳过、不产生任何状态")
    chk(not (got_done & got_miss), "互斥：done 与 missing 无交集")
    shutil.rmtree(tmp, ignore_errors=True)
    if reds:
        log(f"\n❌ 失败：{len(reds)} 项不成立（上面点名）")
        return 1
    log("\n✅ 通过：7 项断言 —— 最后状态生效、互斥、乱序/重复/半行都不影响结果")
    return 0


def main_plan(args) -> int:
    syms = load_symbols(Path(args.evid), args.top, args.symbols)
    onboard = onboard_days(syms)
    end = parse_date(args.to) if args.to else (utc_today() - timedelta(days=1))
    ck = Path(args.state_dir) / "checkpoint.jsonl"
    done, missing, short, _last, shift, quoted, before_ck = load_ckpt(ck)
    starts: dict[str, date] = {}
    allowed: dict[str, set] = {}
    if getattr(args, "list_archive", False):
        inv_path = Path(getattr(args, "inventory", "") or
                        (Path(args.state_dir) / "archive_inventory.json"))
        allowed = load_inventory(inv_path)
        if allowed:
            log(f"[--list-archive] 精确库存 {len(allowed):,} 只 / "
                f"{sum(len(v) for v in allowed.values()):,} 个日档（{inv_path}）")
        else:
            log(f"⚠ [--list-archive] 库存文件不可用（{inv_path}）⇒ 退回逐日探测（不裁任何天）")
    if getattr(args, "recheck_before", False) and before_ck:
        log(f"[--recheck-before] {len(before_ck):,} 个「起点之前」单元拉回待办重判")
        before_ck = set()
    if getattr(args, "lo_from_archive", False) and allowed:
        _ob0 = dict(onboard)
        onboard = onboard_from_inventory(onboard, allowed)
        _m0 = len(missing)
        missing = missing_present(missing, allowed)
        _moved = sorted(((s, _ob0[s], onboard[s]) for s in syms
                         if _ob0.get(s) and onboard.get(s) and onboard[s] < _ob0[s]),
                        key=lambda x: x[1] - x[2], reverse=True)
        log(f"[--lo-from-archive] 下界改取 S3 清单首档：{len(_moved):,} 只标的的下界提前；"
            f"「源侧 404」里 {_m0 - len(missing):,} 个单元被清单证明**其实有档** ⇒ 拉回待办")
        for s, a, b in _moved[:8]:
            log(f"    {s:<14} {a} → {b}（提前 {(a - b).days} 天）")

    if getattr(args, "infer_archive_start", False) and not allowed:
        cache_path = Path(getattr(args, "infer_cache", "") or (Path(args.state_dir) / "archive_start.json"))
        starts = infer_starts(syms, onboard, end, cache_path=cache_path,
                              workers=min(8, max(2, args.workers)),
                              budget_s=args.http_budget_s, log=log)
    tasks, n_skip, n_skip_miss, before_units = build_tasks(
        syms, onboard, None if not args.frm else parse_date(args.frm), end,
        done, missing, recheck=False, recheck_missing=False,
        shift=shift, quoted=quoted, starts=starts, before=before_ck, allowed=allowed)
    n_fetch = sum(1 for t in tasks if t[2] == "fetch")
    log(f"符号 {len(syms)} 只｜end={end}｜待办 {len(tasks):,}"
        f"（取数 {n_fetch:,} / 回放 {len(tasks) - n_fetch:,}）｜"
        f"已完成跳过 {n_skip:,}｜源侧404/变体跳过 {n_skip_miss:,}")
    if allowed:
        n_inv = sum(len(v) for v in allowed.values())
        covered = len(tasks) + sum(1 for k in done if str(k[0]) in allowed)
        log(f"[--list-archive] 三读数：清单日档 {n_inv:,}｜其中已在 checkpoint（ok*）"
            f"{max(0, n_inv - len(tasks) - len(before_units)):,}｜真实待办 {len(tasks):,}"
            f"｜清单外不派单 {len(before_units):,}")
    if getattr(args, "infer_archive_start", False):
        # Lead 要的三个数：真实探测数 / 推断跳过数 / 二分自身请求数
        log(f"[--infer-archive-start] 真实探测 {len(tasks):,} 个单元"
            f"｜推断跳过 {len(before_units):,} 个（起点之前，不发请求）"
            f"｜二分探测请求 {len(starts):,} 只 × ≈7 次（见缓存 probe_requests）")
        if cache_path.exists():
            try:
                d = json.loads(cache_path.read_text(encoding="utf-8")) or {}
                log(f"  缓存：{cache_path}（推断于 {d.get('inferred_at')}，"
                    f"二分请求累计 {d.get('probe_requests')} 次，{len(d.get('starts') or {})} 只）")
            except Exception:                     # noqa: BLE001
                pass
    per = defaultdict(int)
    for s, _d, _m in tasks:
        per[s] += 1
    log("\n逐标的待办天数（按上市日倒序）：")
    for s in sorted(per, key=lambda x: -(onboard.get(x) or date(1970, 1, 1)).toordinal()):
        log(f"  {s:<14} 上市 {onboard.get(s)} 待办 {per[s]:>5,} 天")
    rate = args.rate or 8.0
    log(f"\n估时：{len(tasks) / rate / 60:.0f} min（按 {rate} 文件/s）"
        f"｜原始层 ≈ {len(tasks) / 1000 * 14:.1f} MB（14 KB/文件，实测）"
        f"｜事实层 ≈ {len(tasks) * GRID_N * 60 / 1e6:.0f} MB（60 B/行粗估）")
    return 0


# ---------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="加密 metrics_5m 全史回补（原始层→事实层；不写业务层）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("## 用法")[-1])
    ap.add_argument("cmd", nargs="?", default="plan",
                    choices=("plan", "run", "verify", "neg-test", "coverage",
                             "selftest-dry", "selftest-window", "selftest-infer",
                             "selftest-ckpt",
                             "audit-inferred"))
    ap.add_argument("--list-archive", dest="list_archive", action="store_true",
                    help="用 S3 ListObjectsV2 精确库存（--inventory）决定取哪些天：清单有的才取，"
                         "清单没有的不派单、记 missing+evidence=probed_404+source_of_truth=s3-list"
                         "（缺省关；**推荐**，替代已被证伪的 --infer-archive-start）")
    ap.add_argument("--inventory", default="",
                    help="精确库存 JSON（缺省 <state-dir>/archive_inventory.json；"
                         "由工作区 _list_inventory.py 生成）")
    ap.add_argument("--recheck-before", dest="recheck_before", action="store_true",
                    help="把 checkpoint 里 evidence=before_archive_start 的单元拉回待办重判"
                         "（配合 --list-archive：真有档的取数、清单也没有的落 probed_404）")
    ap.add_argument("--lo-from-archive", dest="lo_from_archive", action="store_true",
                    help="回补下界取「S3 清单该标的首档」，不再用 `crypto.kline` 1d 首日截断"
                         "（2026-11-20 口径 (a)：湖内 kline 有历史边界，78 只标的的清单首档早于"
                         "kline 首日；实测 33,054 个源侧真有档的标的日被旧口径漏掉）。"
                         "需要同时给 --list-archive")
    ap.add_argument("--infer-archive-start", dest="infer_archive_start", action="store_true",
                    help="［已证伪，勿用］月粒度二分推断各标的归档起点：归档存在性**不单调**"
                         "（CVCUSDT 被错裁 3.5 年）⇒ 请改用 --list-archive")
    ap.add_argument("--infer-cache", dest="infer_cache", default="",
                    help="推断结果缓存 JSON（缺省 <state-dir>/archive_start.json；删它即重算）")
    ap.add_argument("--audit-inferred", dest="audit_inferred_n", type=int, default=0,
                    help="run/plan 结束后抽样真探 N 个 before_archive_start 单元（要求 100%% 404）")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="run 只读预演：算待办并打印前 10 个单元，不取数/不落盘/不写 checkpoint")
    ap.add_argument("--symbols", default="", help="逗号分隔；缺省读证据 JSON 的 top N")
    ap.add_argument("--top", type=int, default=None, help="只做前 N 只")
    ap.add_argument("--evid", default=str(EVID_DEFAULT), help="符号证据 JSON")
    ap.add_argument("--from", dest="frm", default="", help="起始日 YYYY-MM-DD（含）")
    ap.add_argument("--to", default="", help="结束日 YYYY-MM-DD（含；缺省 UTC 昨天）")
    ap.add_argument("--state-dir", default=str(WS_DEFAULT), help="checkpoint/报告目录")
    ap.add_argument("--workers", type=int, default=14, help="并发（实测最优 12~16）")
    ap.add_argument("--limit", type=int, default=0, help="最多做 N 个单元（0=不限）")
    ap.add_argument("--recheck", action="store_true", help="忽略 checkpoint（仍优先回放原始层）")
    ap.add_argument("--recheck-missing", action="store_true", help="重探源侧 404 的日子")
    ap.add_argument("--only-fail", dest="only_fail", action="store_true",
                    help="只重做 checkpoint 里 status=fail 的单元（优先回放原始层）")
    ap.add_argument("--redo-quoted", dest="redo_quoted", action="store_true",
                    help="把 checkpoint 里 status=src_quoted_empty 的单元拉回待办重放"
                         "（解析器 2026-11-19 已认 \"\"⇒NULL；原始层字节在 ⇒ 不重下）")
    ap.add_argument("--progress-every", type=int, default=200)
    ap.add_argument("--mem-every", type=float, default=900.0, help="内存检查间隔（秒）")
    ap.add_argument("--http-budget-s", type=float, default=6 * 3600.0,
                    help="每线程 HTTP 预算窗（秒）")
    ap.add_argument("--strict", action="store_true", help="run 有 fail 即 rc=1")
    ap.add_argument("--until", default="",
                    help="HH:MM；到点优雅收工（不再派新单、在写的写完、不会有半截文件、rc=0）")
    ap.add_argument("--pause-window", dest="pause_window", default=DEFAULT_PAUSE_WINDOW,
                    help=f"不派新单的时间窗，逗号分隔 起-止（默认 {DEFAULT_PAUSE_WINDOW}；空串=不暂停）")
    ap.add_argument("--report-tag", dest="report_tag", default="",
                    help="verify/coverage 报告文件名后缀（如 top100 ⇒ 覆盖_top100_<日期>.md）")
    ap.add_argument("--sample", type=int, default=3, help="verify 抽样 (标的,月) 数")
    ap.add_argument("--show-missing", action="store_true", default=True)
    ap.add_argument("--deep", action="store_true", help="coverage=verify 的别名（逐日全量对账靠 --verbose-days）")
    ap.add_argument("--verbose-days", action="store_true", help="逐日打印样本明细")
    ap.add_argument("--max-days", type=int, default=40)
    ap.add_argument("--rate", type=float, default=8.0, help="plan 估时用的文件/s")
    ap.add_argument("--neg-symbol", default="BTCUSDT")
    ap.add_argument("--neg-day", default="2023-01-03")
    ap.add_argument("--neg-fact-rows", type=int, default=288,
                    help="模拟事实层已有行数（截断前的真实读数）")
    return ap


def main(argv: list | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                             # noqa: BLE001
        pass
    args = build_parser().parse_args(argv)
    args.symbols = [s for s in (args.symbols or "").split(",") if s.strip()]
    if not (args.dry_run and args.cmd == "run"):
        Path(args.state_dir).mkdir(parents=True, exist_ok=True)
    cmd = "verify" if args.cmd == "coverage" else args.cmd
    if cmd == "plan":
        return main_plan(args)
    if cmd == "run":
        return main_run(args)
    if cmd == "verify":
        return main_verify(args)
    if cmd == "neg-test":
        return main_neg_test(args)
    if cmd == "selftest-dry":
        return main_selftest_dry(args)
    if cmd == "selftest-window":
        return main_selftest_window(args)
    if cmd == "selftest-infer":
        return main_selftest_infer(args)
    if cmd == "selftest-ckpt":
        return main_selftest_ckpt(args)
    if cmd == "audit-inferred":
        return main_audit_inferred(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
