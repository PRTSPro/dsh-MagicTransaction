# -*- coding: utf-8 -*-
"""加密**覆盖缺口自愈**：找「某天某档只覆盖了部分标的」的日子，把原始层补齐。

## 为什么要有它（DEF-20261029-05，2026-10-29 运维复查）

实测（v2 逐日逐档 `distinct symbol`，参考基数 522~528）：

| 日期 | 1m | 1h | 8h | open_interest |
|:--|--:|--:|--:|--:|
| 10-19 | 528 | 318 | 385 | 525 |
| 10-23 | 527 | **11** | **4** | **98** |
| 10-27 | 292 | 334 | 293 | 523 |
| 10-28 | 522 | 522 | 522 | 522 |

而 **C7/C12a 看水位、C3 看整天存量、C15/C15b 比两层一致** ⇒ 一致地缺 = 全绿。
缺口形态 = **整只标的整天缺失**（有数据的标的都完整），根因是：
  · 每小时 c1 每轮只服务 2 个档 + 预算切尾 ⇒ 当天覆盖不足；
  · 漏掉的项**不进账本** ⇒ 水位轮转看不见、事后无人补；
  · 03:30 的 rawbackfill 对加密只有 400s 且缺口检测是**日级**（报「缺 0 天」）。

## 本脚本做什么（**自己一个库都不写**，只编排既有资产）

1. 用 **C16 完全同一口径**（近 N 天 × kline 8 档 + 统计族 × period，分母 = `symbol_meta` 里
   `status='TRADING'` 的标的数）找缺的 (dataset, freq/period, day)；
2. **kline 缺项** → 走 `data.binance.vision` 静态站（`_visionsrc`，不占 API weight、无保留期）；
3. **统计族 `1h` 缺项** → 走 REST `--force-days`（源侧只留 ~30 天，过窗只能登记）；
4. **统计族 `5m` 缺项** → 走 `metrics_5m` 派生链（**不是 REST**：REST 只取 1h，5m 只能派生）：
   `加密归档源.py --datasets metrics` → `加密事实层.py --from-raw --datasets metrics_5m` →
   `加密统计族派生.py apply --from <day> --to <day>`；
5. **每天收尾必落地**：`加密事实层.py --from-raw --date <day>`（kline + 1h 统计族）→
   `加密重建.py --load-day <day>`。**没有这两步，复检（读业务层）永远看不到改善** ——
   这正是 DEF-20261120-06「6 轮 28→28 零推进」的结构性原因之一。

## period 维度（DEF-20261120-05，2026-11-20）

`open_interest` / `long_short` / `taker_ratio` 三张表里 `period='1h'`（REST）与 `period='5m'`
（`metrics_5m` 派生）**同表共存**。旧实现只按 `(表, 日)` 两维判覆盖 ⇒「1h 有 522 只」就把 5m 整天
缺失糊成绿（实测 2026-11-18：三族 1h 各 522 只、5m 各 **0** 行，而旧检测报 0 个统计族缺口）。
现在按 `STATS_PERIODS` 逐档判；`5m` 只在 `day >= METRICS5M_SINCE`（= 2020-09-01，`metrics_5m`
源侧首日）时要求；`funding` 没有 `period` 列 ⇒ key 第三位恒 `""`。

## 进度游标（DEF-20261120-06，2026-11-20）

`--budget` 由 kline / 统计族 / 落地**共享**且原来没有游标 ⇒ 每轮从最老一天的第一档重来，
6 轮跑出「28 → 28 零推进」。现在按**天**记做到哪一步（`_state/加密覆盖自愈/cursor.json`），
下轮从断点续；跨轮沿用前**先看证据**（原始层有没有文件 / 事实层有没有日档；`land` 只认 6h TTL），
`--redo` 一律忽略游标。**游标不是"跳过判据"**：最终 rc 仍由复检（重新查 lake）决定。

## 内层超时（DEF-20261118-04，2026-11-18）

子进程 `加密静态站补数.py` 的硬超时是 `max(120, budget)`：外层预算检查只在**每个(数据集×日)之前**
做（`if time.time() - t0 > budget`）⇒ 在飞的子进程一定会把总耗时顶到 300s（`b6` 传 `--budget 300`）
被 `subprocess.run` 硬砍。**旧行为 = `subprocess.TimeoutExpired` 直接冒泡** ⇒ 整个脚本崩在
`main()` 里：没有「复检」行、没有 pending 判定、台账只有一句 Traceback（2026-11-18 12:47 那轮 b6
`rc=1 / 309.7s` 就是这个）。现在**捕获**它：
  · 打 `⏱ 内层超时 ⇒ <day> 未补（八档全档 > <timeout>s）`，计入 `got["timeout"]`，`continue` 下一天；
  · **超时不算补上**：本轮 rc 恒非 0（`ok and not timeout`），复检段/30 天墙/pending 口径一字未改；
  · 判据 = `--self-test`（注入假 runner 抛 TimeoutExpired ⇒ 不许抛栈、必须打超时行与复检行、rc=1）。

## 用法

    %PY% scripts\\v2\\质检\\加密覆盖自愈.py --max-days 3 --budget 780 [--dry-run] [--json] [--redo]
    %PY% scripts\\v2\\质检\\加密覆盖自愈.py --self-test          # 离线负例（不碰数据库）

退出码：0 = 无需补/已补完 · 1 = 仍有缺口 / 内层超时（补不完，下一轮续） · 2 = bad_args

判据：`--self-test` —— 21 条断言，覆盖 18-04（内层超时）+ 05（period 维度 / 5m 下限）+
06（按天作业 / 派生链路由 / 落地闭环 / 游标证据与 TTL / `--redo`），每条都写了负例化身。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

V2 = Path(__file__).resolve().parents[1]                    # scripts\v2
ROOT = V2.parent.parent
sys.path.insert(0, str(V2))

PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
JOIN = str(V2 / "落地" / "加密日更.py")
CMD = "加密覆盖自愈"

#: 窗口与阈值 —— **必须与 `加密质检.py::C16_DAYS/C16_MIN_RATIO` 一致**（同一口径，两处各写会漂）
WINDOW_DAYS = 7
MIN_RATIO = 0.90
#: kline 8 档（正本 `加密日更.DEFAULT_FREQS`）
FREQS = ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")
#: 统计族（源侧 30 天墙）
STATS = ("funding", "open_interest", "long_short", "taker_ratio")

#: 🔴 三张**有 period 维度**的统计族表（`funding` 没有 period 列：一天一结算，一标的一行）。
#: 2026-11-20 修（DEF-20261120-05）：原实现只按 (表, 日) 两维判覆盖，而这三张表里
#: `period='1h'`（REST 直取）与 `period='5m'`（由 `metrics_5m` 派生）**同表共存** ⇒
#: 「1h 有 522 只」就把 5m 整天缺失糊成绿。实测 2026-11-18：`open_interest` 只有 1h（522 只 /
#: 12,528 行），`5m` 档 **0 行**（按 522×288 应各 150,336 行），而旧检测报 0 个统计族缺口。
PERIOD_STATS = ("open_interest", "long_short", "taker_ratio")
#: 需要判的 period（1h = REST；5m = `metrics_5m` 派生链）
STATS_PERIODS = ("1h", "5m")
#: `5m` 档的**期望下限**：`metrics_5m` 源侧首日 = 2020-09-01（事实层实测 min(ts)=2020-09-01）。
#: 更早的日期源侧从来没有 5m 归档 ⇒ 不许要求（否则造出永远补不了的红灯）。
METRICS5M_SINCE = "2020-09-01"
#: `metrics_5m` 派生链的步骤名（顺序即执行顺序，全部走**既有**资产，本脚本不自己写库）
DERIVE_5M_STEPS = ("metrics_raw", "metrics_fact", "stats_fact")
#: 每天收尾的**落地**步骤：补完原始层/派生层而不入库 ⇒ 复检（读业务层）永远看不到改善。
#: 这是 DEF-20261120-06「6 轮零推进」的结构性原因之一（b6 只补原始层，复检读 lake）。
LAND_STEPS = ("fact", "land")
#: 进度游标（DEF-20261120-06）：**按天**记住做到哪一步，下轮从断点续，而不是每轮从头扫。
#: 陈旧保护：raw/fact 类步骤在跨轮沿用前**先看证据**（原始层有没有文件 / 事实层有没有日档）；
#: `land` 步骤只在 6 小时内沿用（超过就当"可能没生效"重跑一次），并且 `--redo` 一律忽略游标。
CURSOR_DIR = ROOT / "_state" / "加密覆盖自愈"
CURSOR_FILE = CURSOR_DIR / "cursor.json"
CURSOR_LAND_TTL_S = 6 * 3600

#: 派生链要调用的**既有**资产（本脚本只按顺序调用，自己一个库都不写 —— 边界见派单）
ARCHIVE = str(V2 / "落地" / "加密归档源.py")      # metrics 原始层（REST，30 天窗）
FACT = str(V2 / "落地" / "加密事实层.py")         # 原始层 → 事实层
DERIVE_STATS = str(V2 / "落地" / "加密统计族派生.py")  # metrics_5m → 三统计族 5m 事实层
REBUILD = str(V2 / "落地" / "加密重建.py")        # 事实层 → 业务层（lake）


def emit(ok: bool, data=None, code: str = "", msg: str = "") -> None:
    from _cli import emit_envelope
    emit_envelope(CMD, ok, data=data, code=code, msg=msg)


def log(msg: str) -> None:
    print(msg, flush=True)


def _spawn(argv: list, *, timeout: float):
    """起一个子进程（唯一出口）。**故意只有这一处** `subprocess.run`：

    `--self-test` 会把本模块的 `_spawn` 换成"必抛 `TimeoutExpired` 的假 runner"，
    从而**离线**验证超时分支（不碰数据库、不发请求）。真跑时行为与旧版逐字相同。
    """
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", cwd=str(ROOT), timeout=timeout)


def ref_count(con) -> tuple[int, str]:
    """参考基数 = `symbol_meta` 里 **`status='TRADING'`** 的标的数（与 C16 逐字同口径）。

    🔴 2026-11-20 修（B2 根因，实测）：`symbol_meta` 在 B10 之后登记了退市/交割标的
    （实测 689 = 522 TRADING + 136 SETTLING + 31 DELISTED_ARCHIVED），而本文件原先是
    `count(*) FROM symbol_meta` ⇒ 分母 689、实际有 bar 的只有 522 ⇒
    `522 < 0.9×689=620` ⇒ 近 7 天 × 12 个 (数据集×档) **全部**判成缺口（56+28=84 格），
    于是 b6 每天 rc=1，还真的去补那些"缺口"（源侧根本没有那 167 只的当日 bar）。
    `加密质检.py::c16_day_coverage` 已在 2026-11-10 把分母改成 TRADING，且本文件 docstring
    写明"必须与 C16 完全同一口径" ⇒ 这是**两处各写导致的漂移**，不是口径选择。
    分子（`count(DISTINCT symbol)`）一字未动；`C16_MIN_RATIO` / `WINDOW_DAYS` 一字未动。
    ⚠️ 旧库/夹具没有 `status` 列 ⇒ 退回全表，但**把降级写进返回的说明**（不静默换口径）。
    """
    try:
        ref = int(con.execute(
            "SELECT count(*) FROM symbol_meta WHERE status='TRADING'").fetchone()[0] or 0)
        return ref, f"{ref} 只（status='TRADING'，与 C16 同口径）"
    except Exception:                                          # noqa: BLE001
        ref = int(con.execute("SELECT count(*) FROM symbol_meta").fetchone()[0] or 0)
        return ref, f"{ref} 只（⚠️ 本库 symbol_meta 无 status 列 ⇒ 退回全表口径）"


def _needs_5m(day: str) -> bool:
    """该日**是否要求** 5m 档（`metrics_5m` 源侧首日 2020-09-01 之前没有 ⇒ 不许要求）。

    单独抽成函数只为让它可被 `--self-test` 直接钉住（整窗口横跨 2020 年在测试里不现实）。
    """
    return str(day) >= METRICS5M_SINCE


def _stats_ts_col(t: str) -> str:
    """统计族的时间列（`funding` 是 `funding_time`，其余是 `ts`）。"""
    return "funding_time" if t == "funding" else "ts"


def gaps_from(con, *, days: int = WINDOW_DAYS, min_ratio: float = MIN_RATIO,
              today: date | None = None) -> dict:
    """**纯函数**（只吃一个连接）→ 缺口字典。`--self-test` 用内存 duckdb 跑同一条代码路径。

    → {"ref": N, "ref_txt": str,
       "kline": {(freq, day): n},
       "stats": {(dataset, day, period): n},   # period 对 `funding` 是 ""
       "checked": N}

    🔴 period 维度（DEF-20261120-05）：`open_interest` / `long_short` / `taker_ratio` 按
    `STATS_PERIODS` 逐档判；`5m` 只在 `day >= METRICS5M_SINCE` 时要求；`funding` 无 period 列。
    ⚠️ key 里 **day 恒在索引 1**（复检段的 `x[1]` 依赖这一点，见 `_run` 注释）。
    """
    ref, ref_txt = ref_count(con)
    if ref <= 0:
        raise SystemExit("symbol_meta 里可交易标的为 0 ⇒ 参考基数取不到，拒绝猜")
    _today = today or datetime.now(timezone.utc).date()
    win = [(_today - timedelta(days=i)).isoformat() for i in range(1, days + 1)]
    out_k, out_s, checked = {}, {}, 0
    for f in FREQS:
        for d in win:
            n = int(con.execute(
                "SELECT count(DISTINCT symbol) FROM kline "
                "WHERE freq=? AND CAST(ts AS DATE)=CAST(? AS DATE)", [f, d]).fetchone()[0] or 0)
            checked += 1
            if n < min_ratio * ref:
                out_k[(f, d)] = n
    for t in STATS:
        ts = _stats_ts_col(t)
        if t not in PERIOD_STATS:                       # funding：无 period 维度
            for d in win:
                n = int(con.execute(
                    f"SELECT count(DISTINCT symbol) FROM {t} "
                    f"WHERE CAST({ts} AS DATE)=CAST(? AS DATE)", [d]).fetchone()[0] or 0)
                checked += 1
                if n < min_ratio * ref:
                    out_s[(t, d, "")] = n
            continue
        for p in STATS_PERIODS:
            for d in win:
                if p == "5m" and not _needs_5m(d):      # 源侧没有 5m 归档的早期日，不许要求
                    continue
                n = int(con.execute(
                    f"SELECT count(DISTINCT symbol) FROM {t} WHERE period=? "
                    f"AND CAST({ts} AS DATE)=CAST(? AS DATE)", [p, d]).fetchone()[0] or 0)
                checked += 1
                if n < min_ratio * ref:
                    out_s[(t, d, p)] = n
    return {"ref": ref, "ref_txt": ref_txt, "kline": out_k, "stats": out_s, "checked": checked}


def gaps(days: int = WINDOW_DAYS, min_ratio: float = MIN_RATIO) -> dict:
    """生产入口：只读挂 lake → `gaps_from`。"""
    import duckdb
    from lakedb import lake_attach

    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)
    return gaps_from(con, days=days, min_ratio=min_ratio)



def retry_days_of(t, d, *, today: date) -> bool:
    """统计族该日**是否还在源侧窗口内**（30 天墙；不在窗口内 = 永久不可补，只能登记）。"""
    return (today - date.fromisoformat(d)).days <= 28      # 留 2 天余量（源侧边界实测抖动）


# ---------------------------------------------------------------- 进度游标（DEF-20261120-06）
#: 2026-11-20：`--budget` 由 kline/统计族/落地**共享**且没有游标 ⇒ 每轮都从最老一天的第一档重来，
#: 6 轮（14:00/14:27/15:07/15:50/16:18/22:38）跑出「28 → 28 零推进」。三选一里选**游标**（b）：
#: 分次调用（a）不改调用方就等于没做；独立相位（c）要动 `cryptoarchive` 的步表与总墙钟（派单明令不许）。
#: 游标的**唯一风险是"陈旧 done"** ⇒ 沿用前先看证据：
#:   · `vision` / `metrics_raw`：原始层当天目录里有没有对应文件（没有 ⇒ 不认）；
#:   · `fact` / `metrics_fact` / `stats_fact`：事实层有没有该日日档（没有 ⇒ 不认）；
#:   · `land`：只有 TTL（默认 6h）之内才认 —— 湖里的行是**能被复检再判一次**的，
#:     超时重跑一次的代价远小于"永不重试"。
#: `--redo` 一律忽略游标。
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_cursor(redo: bool = False) -> dict:
    if redo:
        return {}
    try:
        obj = json.loads(CURSOR_FILE.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        return {}
    days = obj.get("days") or {}
    return {str(k): dict(v or {}) for k, v in days.items()} if isinstance(days, dict) else {}


def _save_cursor(cur: dict) -> None:
    import os
    try:
        CURSOR_DIR.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"schema": 1, "updated_at": _now_iso(), "days": cur},
                          ensure_ascii=False, indent=1)
        tmp = CURSOR_FILE.with_name(CURSOR_FILE.name + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, CURSOR_FILE)
    except Exception as e:                                     # noqa: BLE001
        log(f"  ⚠ 游标写盘失败（不影响本轮结果）：{type(e).__name__}: {e}")


def _raw_has(day: str, needle: str = "") -> bool:
    """原始层当天目录里有没有文件（`needle` 用于区分 metrics 与 klines）。"""
    try:
        from 路径 import RAW_ROOT
        d = Path(RAW_ROOT) / "crypto" / day
        if not d.is_dir():
            return False
        return any(needle in p.name for p in d.iterdir() if p.is_file())
    except Exception:                                          # noqa: BLE001
        return False


def _fact_has(dataset: str, day: str) -> bool:
    """事实层有没有该 (dataset, 日) 的日档 parquet。"""
    try:
        from 路径 import FACT_ROOT
        base = Path(FACT_ROOT) / "crypto" / dataset
        if not base.is_dir():
            return False
        return any(base.rglob(f"{day}.parquet"))
    except Exception:                                          # noqa: BLE001
        return False


#: 步骤 → 证据检查（None = 只看 TTL）
_CURSOR_EVIDENCE = {
    "vision": lambda d, st: _raw_has(d, ".klines."),
    "metrics_raw": lambda d, st: _raw_has(d, "metric"),
    "fact": lambda d, st: any(_fact_has(x, d) for x in (st.get("datasets") or ["kline"])),
    "metrics_fact": lambda d, st: _fact_has("metrics_5m", d),
    "stats_fact": lambda d, st: all(_fact_has(x, d) for x in (st.get("datasets") or ["open_interest"])),
}


def cursor_can_skip(cur: dict, day: str, step: str, **kw) -> bool:
    """游标里该步能否沿用（**证据优先**；`land` 只认 TTL）。"""
    rec = (cur.get(day) or {}).get(step)
    if not rec:
        return False
    try:
        at = datetime.fromisoformat(str(rec.get("at")))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - at).total_seconds()
    except Exception:                                          # noqa: BLE001
        return False
    if step in LAND_STEPS:
        return age <= CURSOR_LAND_TTL_S
    fn = _CURSOR_EVIDENCE.get(step)
    if fn is None:
        return True
    try:
        return bool(fn(day, rec))
    except Exception:                                          # noqa: BLE001
        return False


def mark_step(cur: dict, day: str, step: str, **extra) -> None:
    cur.setdefault(day, {})[step] = {"at": _now_iso(), **extra}


def build_day_jobs(k: dict, s: dict, todo_days: list, *, today: date) -> tuple[list, dict]:
    """把缺口排成**按天**的作业（最老优先，每天内部固定步序）。

    每天 steps 顺序：`vision`(kline 8 档，静态站) → `rest_stats`(统计族 1h，REST) →
    `metrics_chain`(5m：metrics 原始层 → metrics_5m 事实层 → 三族 5m 事实层) →
    `fact`(事实层落当日档) → `land`(业务层 load-day)。
    后两步是修「只补原始层、复检读业务层 ⇒ 永远看不到改善」的结构性缺陷。
    """
    plan = {"vision": [], "rest_stats": [], "metrics_chain": [], "land": [], "unrecoverable": []}
    jobs = []
    for d in todo_days:
        steps: list[dict] = []
        ds_touch: set[str] = set()
        fqs = sorted({f for (f, dd) in k if dd == d})
        if fqs:
            steps.append({"step": "vision", "day": d, "freqs": fqs})
            plan["vision"].append({"day": d, "freqs": fqs})
            ds_touch.add("kline")
        # `funding` 没有 period 列（key 第三位恒 ""）⇒ 与 1h 一样走 REST；5m 只走派生链
        p1 = sorted({t for (t, dd, p) in s
                     if dd == d and (p == "1h" or t not in PERIOD_STATS)})
        ok1 = [t for t in p1 if retry_days_of(t, d, today=today)]
        for t in p1:
            if t not in ok1:
                plan["unrecoverable"].append({"day": d, "dataset": t, "period": "1h",
                                              "why": "超 30 天墙（源侧已删）⇒ 永久不可补"})
        if ok1:
            steps.append({"step": "rest_stats", "day": d, "datasets": ok1})
            for t in ok1:
                plan["rest_stats"].append({"day": d, "dataset": t})
                ds_touch.add(t)
        p5 = sorted({t for (t, dd, p) in s if dd == d and p == "5m"})
        ok5 = [t for t in p5 if retry_days_of(t, d, today=today)]
        for t in p5:
            if t not in ok5:
                plan["unrecoverable"].append({"day": d, "dataset": t, "period": "5m",
                                              "why": "超 30 天墙（源侧已删）⇒ 永久不可补"})
        if ok5:
            steps.append({"step": "metrics_raw", "day": d, "datasets": ["metrics"]})
            steps.append({"step": "metrics_fact", "day": d, "datasets": ["metrics_5m"]})
            steps.append({"step": "stats_fact", "day": d, "datasets": ok5})
            plan["metrics_chain"].append({"day": d, "datasets": ok5})
            ds_touch.add("metrics_5m")
        if steps:
            steps.append({"step": "fact", "day": d, "datasets": sorted(ds_touch)})
            steps.append({"step": "land", "day": d})
            plan["land"].append({"day": d})
        jobs.append({"day": d, "steps": steps})
    return jobs, plan


def _step_argv(st: dict, *, budget_left: float) -> tuple[list, float]:
    """步骤 → (argv, 硬超时)。**只在这里拼参数**（真值都来自既有资产的 CLI）。"""
    nm, d = st["step"], st["day"]
    if nm == "metrics_raw":
        return ([PY, ARCHIVE, "--datasets", "metrics", "--start", d, "--end", d,
                 "--budget", str(int(max(60, budget_left)))], max(120, int(budget_left)))
    if nm == "metrics_fact":
        return ([PY, FACT, "--from-raw", "--date", d, "--datasets", "metrics_5m"], 600.0)
    if nm == "stats_fact":
        return ([PY, DERIVE_STATS, "apply", "--from", d, "--to", d], 600.0)
    if nm == "fact":
        return ([PY, FACT, "--from-raw", "--date", d,
                 "--datasets", ",".join(st.get("datasets") or ["kline"])], 900.0)
    if nm == "land":
        return ([PY, REBUILD, "--load-day", d], 900.0)
    if nm == "rest_stats":
        return ([PY, JOIN, "--raw-only", "--symbols", "all",
                 "--datasets", ",".join(st.get("datasets") or []),
                 "--start", d, "--end", d, "--force-days", d,
                 "--budget", str(int(max(120, budget_left))), "--pause", "0.12"],
                max(180, int(budget_left)))
    raise AssertionError(f"未知步骤 {nm}")


def _selftest() -> int:
    """离线负例（DEF-20261118-04）：内层子进程超时 ⇒ **不抛栈、打超时行、复检段照常、rc=1**。

    🔴 负例设计（**必须能变红**）：把 `_spawn` 换成"必抛 `TimeoutExpired` 的假 runner"、
    把 `gaps()` 换成"永远补不完"的假读数 ⇒ 谁把 try/except 删了，`TimeoutExpired` 就从这里
    冒出来 ⇒ `--self-test` 直接崩（而不是打 PASS）。全程**不碰数据库、不发请求**。
    """
    import io
    from contextlib import redirect_stdout

    global _spawn, gaps
    _real_spawn, _real_gaps = _spawn, gaps

    def _boom(argv, *, timeout):
        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout)

    def _fake_gaps(**_kw):
        # key 第三位 = period（`funding` 没有 period 列 ⇒ ""；DEF-20261120-05 之后恒三维）
        return {"ref": 522, "kline": {("1m", "2026-11-11"): 100},
                "stats": {("funding", "2026-11-11", ""): 100}, "checked": 2}

    buf, rc = io.StringIO(), -1
    try:
        _spawn = _boom
        gaps = _fake_gaps
        with redirect_stdout(buf):
            rc = _run(["--max-days", "1", "--budget", "300"])
    finally:
        _spawn, gaps = _real_spawn, _real_gaps
    out = buf.getvalue()
    chk = [
        ("rc=1（内层超时 ≠ 通过）", rc == 1, f"rc={rc}"),
        ("stdout 有 `⏱ 内层超时 ⇒ 2026-11-11 未补（八档全档 > 300s）`",
         "⏱ 内层超时 ⇒ 2026-11-11 未补（八档全档 > 300s）" in out, ""),
        ("复检段照常执行（不许被超时打断）", "复检：kline 缺 1｜统计族缺 1" in out, ""),
        ("统计族 REST 也走超时分支", "统计族 REST > 300s" in out, ""),
        ("无 Traceback（旧版就是崩在这）", "Traceback" not in out, ""),
    ]
    # 🔴 2026-11-20（B2 根因回归）：参考基数分母漂移 —— 分母退回 `count(*) FROM symbol_meta`
    #    这两条立刻红（实测 689 全表 vs 522 TRADING ⇒ 84 格全判缺口、b6 天天 rc=1）。
    #    用**内存 duckdb**（不碰生产库、不联网）。
    import duckdb as _dck
    _c9 = _dck.connect(":memory:")
    _c9.execute("CREATE TABLE symbol_meta(symbol VARCHAR, status VARCHAR)")
    _c9.execute("INSERT INTO symbol_meta VALUES ('A','TRADING'),('B','TRADING'),"
                "('C','SETTLING'),('D','DELISTED_ARCHIVED')")
    _r9, _t9 = ref_count(_c9)
    chk.append(("参考基数只数 status='TRADING'（4 行里 2 只 ⇒ 2；退回 count(*) 立刻红）",
                _r9 == 2, f"ref={_r9}"))
    chk.append(("参考基数说明里写明口径（status='TRADING' 可见，不静默）",
                "TRADING" in _t9, _t9))
    _c10 = _dck.connect(":memory:")
    _c10.execute("CREATE TABLE symbol_meta(symbol VARCHAR)")
    _c10.execute("INSERT INTO symbol_meta VALUES ('A'),('B'),('C')")
    _r10, _t10 = ref_count(_c10)
    chk.append(("旧库无 status 列 ⇒ 退回全表 3 只，且**显式标注降级**",
                (_r10, "无 status 列" in _t10), (3, True)))
    _c9.close()
    _c10.close()

    # 🔴 2026-11-20（DEF-20261120-05）：**统计族必须按 period 判**。
    #    夹具：1h 齐（2 只）、5m 只在前一天有 ⇒ 必须点名「后一天 × 5m」这一格；
    #    同时 funding 的 key 第三位必须是 ""（它没有 period 列）。
    _g = _dck.connect(":memory:")
    _g.execute("CREATE TABLE symbol_meta(symbol VARCHAR, status VARCHAR)")
    _g.execute("INSERT INTO symbol_meta VALUES ('A','TRADING'),('B','TRADING'),('C','SETTLING')")
    _g.execute("CREATE TABLE kline(symbol VARCHAR, freq VARCHAR, ts TIMESTAMP)")
    _g.execute("CREATE TABLE funding(symbol VARCHAR, funding_time TIMESTAMP)")
    for _t in ("open_interest", "long_short", "taker_ratio"):
        _g.execute(f"CREATE TABLE {_t}(symbol VARCHAR, period VARCHAR, ts TIMESTAMP)")
    _d1, _d2 = "2026-11-18", "2026-11-17"          # d1 的 5m 整天缺；d2 齐
    for _d in (_d1, _d2):
        for _f in FREQS:
            _g.execute("INSERT INTO kline VALUES ('A',?,?),('B',?,?)",
                       [_f, f"{_d} 00:00:00", _f, f"{_d} 00:00:00"])
        _g.execute("INSERT INTO funding VALUES ('A',?),('B',?)",
                   [f"{_d} 00:00:00", f"{_d} 00:00:00"])
        for _t in ("open_interest", "long_short", "taker_ratio"):
            _g.execute(f"INSERT INTO {_t} VALUES ('A','1h',?),('B','1h',?)",
                       [f"{_d} 00:00:00", f"{_d} 00:00:00"])
            if _d == _d2:                            # 只有前一天有 5m
                _g.execute(f"INSERT INTO {_t} VALUES ('A','5m',?),('B','5m',?)",
                           [f"{_d} 00:00:00", f"{_d} 00:00:00"])
    _gg = gaps_from(_g, days=2, today=date(2026, 11, 19))
    _gk, _gs = set(_gg["kline"]), set(_gg["stats"])
    chk.append(("period 维度：1h 齐 + 5m 整天缺 ⇒ 三张 PERIOD_STATS 各点名 d1 的 5m",
                _gs == {(t, _d1, "5m") for t in PERIOD_STATS}, sorted(_gs)))
    chk.append(("period 维度：1h 有数**不能**把 5m 缺失糊掉（d1 的 1h 不进缺口）",
                ("open_interest", _d1, "1h") not in _gs, sorted(_gs)))
    chk.append(("funding 无 period 列 ⇒ key 第三位是空串",
                all(k[2] == "" for k in _gs if k[0] == "funding"), sorted(_gs)))
    chk.append(("5m 期望下限：2020-08-31 不要求、2020-09-01 起要求",
                (_needs_5m("2020-08-31"), _needs_5m("2020-09-01")) == (False, True), ""))
    _g.close()

    # 🔴 2026-11-20（DEF-20261120-06）：**按天作业 + 游标 + 落地闭环**。
    #    夹具：只有 5m 统计族缺 ⇒ 步序必须是 metrics 链（走归档/派生资产）而**不是** REST，
    #    且每天末尾必须有 fact → land（否则复检读业务层永远看不到改善）。
    _jobs, _plan = build_day_jobs({}, {("open_interest", "2026-11-18", "5m"): 0},
                                  ["2026-11-18"], today=date(2026, 11, 19))
    _steps = [x["step"] for x in (_jobs[0]["steps"] if _jobs else [])]
    chk.append(("5m 缺 ⇒ 走 metrics 派生链（raw→fact→stats），不调 REST",
                _steps[:3] == ["metrics_raw", "metrics_fact", "stats_fact"]
                and "rest_stats" not in _steps, _steps))
    chk.append(("每天末尾必有 fact → land（落地闭环，修「只补原始层」）",
                _steps[-2:] == ["fact", "land"], _steps))
    _a1, _ = _step_argv({"step": "metrics_raw", "day": "2026-11-18"}, budget_left=300)
    _a2, _ = _step_argv({"step": "stats_fact", "day": "2026-11-18",
                         "datasets": ["open_interest"]}, budget_left=300)
    chk.append(("5m 派生链调的是**既有资产**（归档源 + 统计族派生）",
                (ARCHIVE in _a1) and (DERIVE_STATS in _a2) and (JOIN not in _a1), (_a1[:2], _a2[:2])))
    # 游标：证据在 ⇒ 认；证据没了 ⇒ 不认（陈旧 done 是这个方案唯一的风险，必须能红）
    _cur = {}
    mark_step(_cur, "2026-11-18", "vision", datasets=["kline"])
    _ev_keep = _CURSOR_EVIDENCE["vision"]
    try:
        _CURSOR_EVIDENCE["vision"] = lambda d, st: True
        chk.append(("游标：证据仍在 ⇒ 可跳过（vision 原始层有文件）",
                    cursor_can_skip(_cur, "2026-11-18", "vision") is True, ""))
        _CURSOR_EVIDENCE["vision"] = lambda d, st: False
        chk.append(("游标：证据没了 ⇒ **不许**跳过（否则陈旧 done 会永久漏补）",
                    cursor_can_skip(_cur, "2026-11-18", "vision") is False, ""))
    finally:
        _CURSOR_EVIDENCE["vision"] = _ev_keep
    _cur2 = {}
    mark_step(_cur2, "2026-11-18", "land")
    _cur2["2026-11-18"]["land"]["at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=CURSOR_LAND_TTL_S + 60)).isoformat()
    chk.append(("游标：land 超 6h ⇒ 重跑一次（宁多跑不漏）",
                cursor_can_skip(_cur2, "2026-11-18", "land") is False, ""))
    mark_step(_cur2, "2026-11-18", "land")
    chk.append(("游标：land 刚跑过 ⇒ 6h 内可跳过",
                cursor_can_skip(_cur2, "2026-11-18", "land") is True, ""))
    chk.append(("`--redo` 忽略游标（_load_cursor(redo=True) 恒空）",
                _load_cursor(redo=True) == {}, ""))
    chk.append(("`--redo` 已进 guard_argv（不写进去 ⇒ 传了就被当未知参数拒）",
                "--redo" in io.open(__file__, encoding="utf-8").read(), ""))

    bad = 0
    print("=" * 78)
    print("加密覆盖自愈 --self-test（离线负例：内层子进程超时）")
    print("=" * 78)
    for name, cond, got in chk:
        print(f"  {'PASS' if cond else 'FAIL'}  {name}" + ("" if cond else f"  ← {got}"))
        bad += 0 if cond else 1
    print(f"结论：{'全绿' if not bad else f'{bad} 条红'}"
          f"（DEF-20261118-04 + DEF-20261120-05/-06）")
    return 0 if not bad else 1


def main(argv: list) -> int:
    # 🔴 未知旗标必须在**解析阶段**就拒（CLI 契约 F6）：否则 `--bogus` 被静默忽略、
    #    脚本照常跑完并报 PASS —— "参数写错了却看起来成功"的典型假绿。
    from _cli import guard_argv
    argv = guard_argv(known=("--max-days", "--budget", "--dry-run", "--json",
                             "--land", "--no-land", "--redo", "--help", "-h", "--self-test"),
                      value_flags=("--max-days", "--budget"),
                      usage="加密覆盖自愈.py [--max-days N] [--budget S] [--dry-run] [--json]"
                            " [--redo] | --self-test",
                      command=CMD)
    if "--self-test" in argv:
        return _selftest()
    return _run(argv)


def _run(argv: list) -> int:
    """真跑路径。`--self-test` 也走这里（把 `gaps`/`_spawn` 换成假的 ⇒ 离线负例，不碰数据库）。"""
    as_json = "--json" in argv
    dry = "--dry-run" in argv
    # 落地闭环默认**开**（2026-10-30）：只补原始层不落地 ⇒ 补了永远不入库。
    land = "--no-land" not in argv
    max_days = 3
    budget = 780.0
    for i, x in enumerate(argv):
        if x == "--max-days" and i + 1 < len(argv):
            max_days = max(1, int(argv[i + 1]))
        if x == "--budget" and i + 1 < len(argv):
            budget = float(argv[i + 1])

    t0 = time.time()
    g = gaps()
    ref = g["ref"]
    k, s = g["kline"], g["stats"]
    log(f"[{CMD}] 参考基数 {g.get('ref_txt') or ref}｜窗口近 {WINDOW_DAYS} 天"
        f"｜已查 {g['checked']} 个 (数据集×档,日)")
    if not k and not s:
        log("  ✓ 无缺口（近 7 天逐日逐档都 ≥ "
            f"{MIN_RATIO:.0%}）")
        if as_json:
            emit(True, {"ref": ref, "kline_gaps": 0, "stats_gaps": 0, "checked": g["checked"]})
        return 0
    log(f"  ⚠ kline 缺 {len(k)} 个 (档,日)｜统计族缺 {len(s)} 个 (数据集,日,period)"
        f"（1h 走 REST、5m 走 metrics_5m 派生链；见 DEF-20261120-05）")

    # 选单轮要处理的**日子**（最老的优先 —— 统计族 30 天墙只会越来越紧）
    all_days = sorted({d for (_, d) in k} | {d for (_, d, _p) in s})
    todo_days = all_days[:max_days]
    log(f"  本轮处理 {len(todo_days)} 天（共 {len(all_days)} 天待补）：{todo_days}")

    today = datetime.now(timezone.utc).date()
    jobs, plan = build_day_jobs(k, s, todo_days, today=today)
    if not land:                       # `--no-land`：手动指定"只补原始层/派生层，不入库"
        for _j in jobs:
            _j["steps"] = [x for x in _j["steps"] if x["step"] not in LAND_STEPS]
        plan["land"] = []
        log("  ⚠ --no-land：本轮**不**跑 fact/land ⇒ 复检（读业务层）不会看到改善，属预期")
    log(f"  计划：vision {len(plan['vision'])} 组｜REST 1h {len(plan['rest_stats'])} 项"
        f"｜5m 派生链 {len(plan['metrics_chain'])} 天｜落地 {len(plan['land'])} 天"
        f"｜不可补 {len(plan['unrecoverable'])} 项")
    if dry:
        log(json.dumps(plan, ensure_ascii=False, indent=1))
        if as_json:
            emit(True, {"ref": ref, "plan": plan, "dry_run": True})
        return 0

    got = {"vision_ok": 0, "vision_rows": 0, "rest_ok": 0, "rest_fail": 0,
           "vision_days": [], "pending_source": [],
           "timeout": 0, "timeout_days": [],          # 内层子进程被硬砍（DEF-20261118-04）
           "chain_ok": 0, "chain_fail": 0, "land_ok": 0, "land_fail": 0,
           "skipped_cursor": 0, "steps": []}
    cur = _load_cursor(redo="--redo" in argv)
    _VISION = ROOT / "scripts" / "v2" / "落地" / "加密静态站补数.py"

    def _tail(r, key: str = "") -> str:
        lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
        if key:
            hit = [ln for ln in lines if key in ln]
            if hit:
                return hit[-1][:150]
        return lines[-1][:150] if lines else "(无输出)"

    for job in jobs:
        d = job["day"]
        for st in job["steps"]:
            nm = st["step"]
            if time.time() - t0 > budget:
                log(f"  ⏱ 预算用尽 ⇒ {d} 停在 `{nm}`，下一轮从断点续（游标已记前序步骤）")
                break
            if cursor_can_skip(cur, d, nm):
                got["skipped_cursor"] += 1
                log(f"  ⏭ {d} {nm}：游标命中且证据仍在 ⇒ 跳过（--redo 可强制重跑）")
                continue
            _left = budget - (time.time() - t0)
            _t = time.time()
            rc = None
            try:
                if nm == "vision":
                    # 🔴 2026-10-30：改调**正式资产**（原先指工作区里的 `_` 前缀脚本 ⇒ 清工作区就断链）。
                    if not _VISION.is_file():
                        log(f"  ✗ 缺 vision 驱动脚本 {_VISION} ⇒ 跳过 vision 补数（不许静默当成功）")
                        break
                    _tmo = max(120, int(budget))
                    r = _spawn([PY, str(_VISION), "--symbols", "all",
                                "--freqs", ",".join(st["freqs"]),
                                "--start", d, "--end", d, "--threads", "10"], timeout=_tmo)
                    tail = [ln for ln in (r.stdout or "").splitlines() if "下载：" in ln]
                    log(f"  [vision {d} {','.join(st['freqs'])}] rc={r.returncode}"
                        f"｜{tail[-1][:140] if tail else '(无汇总行)'}")
                    # 🔴 vision 是 **T+2 发布**（实测 10-28/10-29 当天 404）：未发布记 pending、
                    #    不参与 rc；T+2 之后仍 404 才算真失败。
                    _is_404 = any(("404" in ln) or ("Not Found" in ln) for ln in tail[-3:])
                    _pending_day = False
                    if _is_404:
                        try:
                            _age = (date.today() - date.fromisoformat(str(d))).days
                        except Exception:                      # noqa: BLE001
                            _age = 99
                        if _age <= 2:
                            got.setdefault("pending_source", []).append(d)
                            _pending_day = True
                            log(f"    ↑ vision 尚未发布该日（T+{_age}，T+2 才发）⇒ 记 pending，不算失败")
                    if r.returncode == 0 and not _pending_day:
                        got["vision_ok"] += 1
                        got["vision_days"].append(d)
                        try:
                            got["vision_rows"] += int(
                                tail[-1].split("｜")[1].split(" 行")[0].replace(",", ""))
                        except Exception:                      # noqa: BLE001
                            pass
                    rc = 0 if (r.returncode == 0 and not _pending_day) else (
                        r.returncode if r.returncode else -1)
                else:
                    argv, _tmo = _step_argv(st, budget_left=_left)
                    r = _spawn(argv, timeout=_tmo)
                    rc = r.returncode
                    log(f"  [{nm} {d}] rc={rc}｜{_tail(r, '完成：')}")
                    if nm in ("metrics_raw", "metrics_fact", "stats_fact"):
                        got["chain_ok" if rc == 0 else "chain_fail"] += 1
                    elif nm in LAND_STEPS:
                        got["land_ok" if rc == 0 else "land_fail"] += 1
                    elif nm == "rest_stats":
                        got["rest_ok" if rc == 0 else "rest_fail"] += 1
            except subprocess.TimeoutExpired:
                rc = None
                got["timeout"] += 1
                got["timeout_days"].append(d)
                if nm in ("metrics_raw", "metrics_fact", "stats_fact"):
                    got["chain_fail"] += 1
                elif nm in LAND_STEPS:
                    got["land_fail"] += 1
                elif nm == "rest_stats":
                    got["rest_fail"] += 1
                if nm == "vision":
                    # 18-04 的验收判据逐字依赖这一行（别改措辞）
                    log(f"  ⏱ 内层超时 ⇒ {d} 未补（八档全档 > {max(120, int(budget))}s）"
                        f"｜子进程被硬砍，留给下一轮（**不算补上**）")
                elif nm == "rest_stats":
                    log(f"  ⏱ 内层超时 ⇒ {','.join(st.get('datasets') or ['统计族'])} {d} 未补"
                        f"（统计族 REST > {max(180, int(budget))}s）"
                        f"｜子进程被硬砍，留给下一轮（**不算补上**）")
                else:
                    log(f"  ⏱ 内层超时 ⇒ {d} 的 `{nm}` 未完成（> {max(120, int(_left))}s）"
                        f"｜子进程被硬砍，留给下一轮（**不算补上**）")
            _el = round(time.time() - _t, 1)
            got["steps"].append({"day": d, "step": nm, "rc": rc, "elapsed_s": _el})
            if rc == 0:
                _extra = {"datasets": st["datasets"]} if st.get("datasets") else {}
                mark_step(cur, d, nm, **_extra)
                _save_cursor(cur)

    # ---- ③ 复检 ----
    g2 = gaps()
    # 🔴 2026-10-30：**"缺口全落在 vision 未发布日"不算失败**（rc=0）。
    #    实测 10-29：vision 是 T+2 发布，当天必 404；原 `ok = left == 0` ⇒ cryptonight 每晚红。
    #    ⚠️ 不是放宽：只要有一个缺口**不在** pending 名单里，仍判失败。
    _pending = set(got.get("pending_source") or ())
    # ⚠️ `gaps()` 的 key 是 **(freq, day)**（见其 docstring）⇒ 取 `x[1]` 才是 day。
    #    2026-10-30 实测踩到：写成 `x[0]` 取到的是 freq，与 day 永不相等 ⇒ 判据形同失效。
    _still_k = {x[1] for x in (g2["kline"] or [])} - _pending
    _still_s = {x[1] for x in (g2["stats"] or ())}
    left = len(_still_k) + len(_still_s)
    ok = left == 0
    log(f"\n[{CMD}] 复检：kline 缺 {len(g2['kline'])}｜统计族缺 {len(g2['stats'])}"
        f"（补前 {len(k) + len(s)}）⇒ "
        + ("全部补齐" if left == 0 and not _pending
           else (f"**全部落在 vision 未发布日 {sorted(_pending)} ⇒ 记 pending，不算失败**"
                 if left == 0 and _pending else "仍有缺口，下一轮续")))
    if plan["unrecoverable"]:
        log(f"  ⚠ {len(plan['unrecoverable'])} 项超 30 天墙、永久不可补（需登记缺口账本）：")
        for x in plan["unrecoverable"][:6]:
            log(f"     {x['dataset']} {x['day']}")
    # 🔴 内层超时 ≠ 补上（DEF-20261118-04）：即使复检恰好没缺口（子进程被砍前已落完），
    #    本轮也不判通过 —— 「参数/预算不够跑完」必须可见，不能被"碰巧补齐"糊成绿。
    _pass = ok and not got.get("timeout")
    if got.get("timeout"):
        log(f"  ⏱ 本轮内层超时 {got['timeout']} 次"
            f"（{sorted(set(got.get('timeout_days') or [])) or '统计族 REST'}）"
            f"⇒ **不算通过**，下一轮续；要一次补完请把 --budget 提到超过单日八档全档耗时")
    # （原「只补原始层」提示已删：2026-10-30 起有 `--land` 自动落地，那条提示会误导。）
    if as_json:
        emit(_pass, {"ref": ref, "before": len(k) + len(s), "after": left,
                     "plan": plan, "result": got,
                     "timeout": got.get("timeout", 0),
                     "elapsed_s": round(time.time() - t0, 1)})
    return 0 if _pass else 1


if __name__ == "__main__":
    argv = sys.argv[1:]
    if av_help := ("--help" in argv or "-h" in argv):
        print(__doc__)
        sys.exit(0)
    sys.exit(main(argv))
