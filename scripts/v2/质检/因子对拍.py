# -*- coding: utf-8 -*-
"""因子对拍.py —— 因子(alpha)子系统的**跨实现对拍**正本（门禁「因子域」，2026-10-08 新增）。

为什么单独成域：因子子系统的失败模式与别处不同 —— 它**能跑、能出数、报告也好看**，
但数值可以是错的（口径分叉、单位差 10 倍、退化窗口判错）。三条判据都必须是
"两侧独立实现 + 可逐值比"：

  ① **静态门 + 负向夹具**：`alpha check --smoke --json` verdict=PASS 且 0 invalid / 0 warn，
   `n_checked` == zoo 实际定义数（**条数派生**，扩库不失效）；故意写错的 N 条必须 N/N FAIL 且 rc=1
     （负向不红 = 静态门是摆设，这是"假绿"的防线）
  ② **面板装配 vs 策略层 `sources.py`**：键集双向 0 差 + 逐列值相等（两条独立装配链）
  ③ **IC 口径 vs pandas**：逐日 rank IC 序列对齐（远期收益/可交易性/universe 遮罩全在链上）

用法：
  python 因子对拍.py --fast     # 门禁用（小窗口，秒级~十几秒）
  python 因子对拍.py --full     # 交付/发版用（2022~2026 全区间 + 300 只抽样）
  python 因子对拍.py --json     # 机器可读

退出码：0 全过 / 1 有判据不过 / 2 参数错。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# 🔴 stdout 强制 UTF-8：门禁用管道采集时 Windows 默认 GBK 会 UnicodeEncodeError
# 而**假红比漏报更伤**（会训练人忽略告警）—— 与 门禁.py 同一处置。
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:  # pragma: no cover
    pass

ROOT = Path(r"E:\A-data")
APPS = ROOT / "apps"
EXE = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
ZOO_FIXTURES = ROOT / "scripts" / "md_tools" / "alpha" / "fixtures"
ZOO = ROOT / "scripts" / "md_tools" / "alpha" / "zoo"  # 正向 zoo（条数从盘上数，不硬编码）
# R-16：对拍产物落在**稳定位置**（`报告\因子\_对拍\<mode>\`），不再挂任务工作区 ——
# 工作区目录会随任务清理，门禁/交付档不能依赖它；`--work-dir` 可覆盖（排查用）。
LEDGER_ROOT = ROOT / "报告" / "因子" / "_对拍"
TMP = LEDGER_ROOT  # 兼容旧名（中间产物与 run 产物都在这下面）

FAST = {"start": "2024-01-02", "end": "2024-03-29",
        "ic_start": "2024-01-02", "ic_end": "2024-06-28", "codes": "100"}
FULL = {"start": "2022-01-01", "end": "2026-09-30",
        "ic_start": "2022-01-01", "ic_end": "2026-09-30", "codes": "300"}

IC_ALPHA = "qlib158_ma5"  # safe_div(ts_mean(close,5), close)：口径简单、可独立复现
H = 5
MIN_NAMES = 5
POOL = "all_listed"


def md_tools(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(EXE), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def _zoo_def_count(zoo_dir: Path) -> int:
    n = 0
    for f in sorted(Path(zoo_dir).glob("*.jsonl")):
        n += sum(1 for l in f.read_text(encoding="utf-8").splitlines() if l.startswith("{"))
    return n


def check_static_gate() -> tuple[bool, str]:
    """① 正向：`alpha check --smoke --json` 必须 verdict=PASS、0 invalid、**0 warn**，
    且 `n_checked == zoo 实际定义数`（条数**派生**而非硬编码 —— 扩库后判据不失效，
    也不许静默丢定义）；负向：故意写错的 N 条必须 N/N FAIL 且 rc=1。"""
    n_defs = _zoo_def_count(ZOO)
    n_bad_defs = _zoo_def_count(ZOO_FIXTURES)

    pos = md_tools("alpha", "check", "--smoke", "--json")
    neg = md_tools("alpha", "check", "--zoo-dir", str(ZOO_FIXTURES))
    d = {}
    txt = (pos.stdout or "") + (pos.stderr or "")
    i = txt.find("{")
    if i >= 0:
        try:
            # ⚠️ 用 raw_decode：stdout 是 JSON、stderr 是人读表头，
            # 拼起来直接 loads 会撞 "Extra data" ⇒ 静默变 d={} ⇒ 判据全变 -1 假红
            d, _ = json.JSONDecoder().raw_decode(txt[i:])
            d = d.get("data", {})
        except Exception:  # noqa: BLE001
            d = {}
    n_checked = d.get("n_checked", -1)
    n_ok = d.get("n_ok", -1)
    pos_ok = (
        pos.returncode == 0
        and d.get("verdict") == "PASS"
        and d.get("n_invalid") == 0
        and d.get("n_warn") == 0
        and n_checked == n_defs
        and n_ok == n_checked
    )
    neg_txt = (neg.returncode == 1 and f"{n_bad_defs} 不通过" in (neg.stderr + neg.stdout))
    ok = pos_ok and neg_txt
    msg = (
        f"静态门 rc={pos.returncode} verdict={d.get('verdict', '?')} "
        f"checked={n_checked}/{n_defs} ok={n_ok} invalid={d.get('n_invalid', '?')} warn={d.get('n_warn', '?')}"
        f"｜负向夹具 rc={neg.returncode}（期望 1，{n_bad_defs}/{n_bad_defs} FAIL）"
    )
    return ok, msg


def check_panel(window: dict) -> tuple[bool, dict]:
    """② 面板装配 vs 策略层 sources.py：键集双向 0 差 + 逐列值相等。"""
    import duckdb

    os.chdir(APPS)  # sources.py 的 dblink 相对导入需要
    sys.path.insert(0, str(APPS))
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    from strategy import sources  # noqa: PLC0415

    TMP.mkdir(parents=True, exist_ok=True)
    rust_csv = TMP / "panel_rust.csv"
    r = md_tools("alpha", "panel", "--pool", POOL, "--start", window["start"],
                 "--end", window["end"], "--universe-mode", "daily",
                 "--min-listed-days", "0", "--out", str(rust_csv))
    if r.returncode != 0:
        return False, {"error": f"alpha panel rc={r.returncode}: {r.stderr[-300:]}"}

    class _S:  # materialize_bars_lake 只读 .config
        config = {"freq": "day", "universe": [f"pool:{POOL}"],
                  "period": [window["start"].replace("-", ""), window["end"].replace("-", "")],
                  "bars_start": None}

    bars, meta = sources.materialize_bars_lake(
        _S, TMP, period=(window["start"].replace("-", ""), window["end"].replace("-", "")),
        universe_mode="daily")

    con = duckdb.connect()
    con.execute("SET threads=4; SET memory_limit='4GB'")
    rust = con.execute(
        f"SELECT ts_code, CAST(date AS DATE) AS time, * EXCLUDE(ts_code, date) "
        f"FROM read_csv_auto('{rust_csv}', header=true)").fetchdf()
    strat = con.execute(f"SELECT * FROM read_parquet('{bars}')").fetchdf()

    rk = rust.loc[rust["close"].notna(), ["ts_code", "time"]].drop_duplicates()
    sk = strat[["ts_code", "time"]].drop_duplicates()
    only_r = len(rk.merge(sk, on=["ts_code", "time"], how="left", indicator=True)
                 .query("_merge == 'left_only'"))
    only_s = len(sk.merge(rk, on=["ts_code", "time"], how="left", indicator=True)
                 .query("_merge == 'left_only'"))

    m = rk.merge(sk, on=["ts_code", "time"])
    r2 = rust.merge(m, on=["ts_code", "time"]).set_index(["ts_code", "time"]).sort_index()
    s2 = strat.set_index(["ts_code", "time"]).sort_index()
    pairs = [("close", "close"), ("open", "open"), ("high", "high"), ("low", "low"),
             ("volume", "vol"), ("amount", "amount"), ("adj_factor", "adj_factor"),
             ("raw_open", "raw_open"), ("raw_high", "raw_high"),
             ("raw_low", "raw_low"), ("raw_close", "raw_close")]
    detail, worst = {}, 0.0
    for rc_, sc_ in pairs:
        a, b = r2[rc_].astype(float), s2[sc_].astype(float)
        rel = ((a - b).abs() / b.abs().where(b.abs() > 1e-12)).dropna()
        v = float(rel.max()) if len(rel) else 0.0
        detail[rc_] = v
        worst = max(worst, v)
        if int((a.isna() != b.isna()).sum()) != 0:
            worst = float("inf")
    uni_diff = 0
    if "in_universe" in s2.columns:
        uni_diff = int(((r2["in_universe"].astype(float) == 1.0)
                        != s2["in_universe"].astype(bool)).sum())
    # 🔴 2026-10-08 新模块审查 CRITICAL-01：`vwap` 是**派生列**（后复权 = amount/vol × adj_factor），
    # 策略层没有同名列 ⇒ 不能像其它列那样直接配对；改为**跨域派生重算**：用策略层的
    # amount/vol/adj_factor 按同一公式算 vwap，与 Rust 面板逐格比（含 NaN 模式）。
    # 加这条的理由（实测教训）：唯一没被跨域对拍检查的就是这列，而口径恰好在这列上分叉过
    # （Rust 侧曾是原始价 ⇒ 7 条 alpha101 因子被 adj_factor 支配、秩相关 0.83~0.88）。
    if "vwap" in r2.columns and {"amount", "vol", "adj_factor"}.issubset(s2.columns):
        rust_vwap = r2["vwap"].astype(float)
        amt = s2["amount"].astype(float)
        vol_ = s2["vol"].astype(float)
        derived = (amt / vol_.where(vol_ > 0)) * s2["adj_factor"].astype(float)
        nan_diff = int((rust_vwap.isna() != derived.isna()).sum())
        rel = ((rust_vwap - derived).abs() / derived.abs().where(derived.abs() > 1e-12)).dropna()
        vwap_rel = float(rel.max()) if len(rel) else 0.0
        detail["vwap(派生重算)"] = vwap_rel
        if nan_diff or vwap_rel > 1e-9:
            worst = float("inf")
    ok = only_r == 0 and only_s == 0 and worst <= 1e-9 and uni_diff == 0
    return ok, {"rows": len(rk), "only_rust": only_r, "only_sources": only_s,
                "max_rel": worst, "in_universe_diff": uni_diff, "per_col": detail}


def check_codes_path(window: dict) -> tuple[bool, dict]:
    """②b `--codes` 路径不得出现**假 WARN**（2026-10-08 审查 L1-03）。

    修复前 `alpha_panel` 只在 `--pool` 分支算池覆盖率，`--codes` 分支不填 ⇒
    `universe_coverage_ratio` 恒 0.0 ⇒ 每次 `--codes` 运行都打
    「WARN 池覆盖不足…早年样本缺失」，而实际 `in_universe_ratio` 正常（假警报）。
    判据：rc=0 且输出里**不得**出现该 WARN（清单里都是长期上市的票，覆盖率应为满）。
    """
    TMP.mkdir(parents=True, exist_ok=True)
    codes_f = TMP / "codes_probe.txt"
    codes_f.write_text("600000.SH\n000001.SZ\n600519.SH\n000002.SZ\n601318.SH\n",
                       encoding="utf-8")
    r = md_tools("alpha", "panel", "--codes", str(codes_f),
                 "--start", window["start"], "--end", window["end"],
                 "--out", str(TMP / "panel_codes.csv"))
    blob = (r.stdout or "") + (r.stderr or "")
    false_warn = "池覆盖不足" in blob
    ok = r.returncode == 0 and not false_warn
    return ok, {"rc": r.returncode, "false_pool_warn": false_warn,
                "tail": blob.strip().splitlines()[-1][:160] if blob.strip() else ""}


def check_ic(window: dict) -> tuple[bool, dict]:
    """③ IC 口径 vs pandas：因子值 + 逐日 rank IC + 统计量。"""
    import duckdb
    import numpy as np
    import pandas as pd

    TMP.mkdir(parents=True, exist_ok=True)
    panel_csv, ic_csv = TMP / "panel_ic.csv", TMP / "ma5_ic.csv"
    common = ["--pool", POOL, "--start", window["ic_start"], "--end", window["ic_end"],
              "--limit-codes", window["codes"], "--sample-seed", "0", "--min-listed-days", "60"]
    for args, out in ((("panel", *common, "--universe-mode", "daily"), panel_csv),
                      (("compute", "--alpha", IC_ALPHA, *common), ic_csv)):
        r = md_tools("alpha", *args, "--out", str(out))
        if r.returncode != 0:
            return False, {"error": f"alpha {args[0]} rc={r.returncode}: {r.stderr[-300:]}"}

    con = duckdb.connect()
    con.execute("SET threads=4; SET memory_limit='4GB'")
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
    p = con.execute(f"SELECT ts_code, CAST(date AS DATE) AS dt, * EXCLUDE(ts_code, date) "
                    f"FROM read_csv_auto('{panel_csv}', header=true)").fetchdf()
    m = con.execute(f"SELECT ts_code, CAST(date AS DATE) AS dt, value AS rust_v "
                    f"FROM read_csv_auto('{ic_csv}', header=true)").fetchdf()
    df = p.merge(m, on=["ts_code", "dt"], how="left").sort_values(["ts_code", "dt"])

    g = df.groupby("ts_code", sort=False)
    df["py_v"] = g["close"].transform(lambda s: s.rolling(5).mean() / s)
    mask = df["in_universe"] == 1.0           # compute 的输出**按契约已遮 universe**
    exp = df["py_v"].where(mask)
    both = exp.notna() & df["rust_v"].notna()
    rel = float(((df.loc[both, "py_v"] - df.loc[both, "rust_v"]).abs()
                 / df.loc[both, "py_v"].abs().where(df.loc[both, "py_v"].abs() > 1e-12)).max())
    leak = int((df["rust_v"].notna() & ~mask).sum())
    nan_bad = int((exp.isna() != df["rust_v"].isna()).sum())

    # 远期收益 T+1 后复权开盘 + 入场日可交易性
    df["tradable"] = np.where(df["raw_high"].isna() | df["raw_low"].isna()
                              | (df["raw_high"] == df["raw_low"]), np.nan, 1.0)
    g = df.groupby("ts_code", sort=False)
    entry, exit_ = g["open"].shift(-1), g["open"].shift(-(1 + H))
    df["py_ret"] = (exit_ / entry - 1.0).where(g["tradable"].shift(-1) == 1.0)
    df["f"] = df["rust_v"]
    rows = []
    for dt, sub in df.groupby("dt", sort=True):
        s = sub[sub["f"].notna() & sub["py_ret"].notna()]
        if len(s) >= MIN_NAMES:
            rows.append((dt, float(np.corrcoef(s["f"].rank(pct=True),
                                               s["py_ret"].rank(pct=True))[0, 1])))
    ic = pd.DataFrame(rows, columns=["dt", "py"]).set_index("dt")
    # ⚠️ bench 产物目录**按模式分开**，并按 run_id（尾部是 UTC 时间戳）取最新：
    # 曾经共用一个目录 + `iterdir()[-1]` ⇒ `--full` 比到了上一次 `--fast` 的产物
    # （实测 107 天 vs 1140 天，看着像实现不一致，其实是拿到了旧 run）。
    bench_dir = TMP / "bench" / ("full" if window["ic_start"] < "2023-01-01" else "fast")
    rbench = md_tools("alpha", "bench", "--alphas", IC_ALPHA, *common,
                      "--horizons", str(H), "--horizon", str(H), "--top", "1",
                      "--out-dir", str(bench_dir))
    stats = {}
    if rbench.returncode == 0:
        import pandas as _pd
        run_id = max((d for d in bench_dir.iterdir() if d.is_dir()), key=lambda d: d.name)
        rr = _pd.read_csv(run_id / "rows.csv")
        row = rr[rr["id"] == IC_ALPHA].iloc[0]
        stats = {"rust_n": int(row["ic_count"]), "rust_ic_mean": float(row["ic_mean"]),
                 "rust_t": float(row["t"]), "run": run_id.name}
        ric = _pd.read_csv(run_id / f"ic_series/{IC_ALPHA}.csv")
        # ⚠️ 必须把 date 解析成时间戳：Python 侧索引是 Timestamp，若按字符串 join 会
        # **两侧全不匹配**（实测 107+107=214 天"仅一侧"，看着像实现不一致，其实是索引类型）
        ric["date"] = _pd.to_datetime(ric["date"])
        ric = ric.set_index("date")
        j = ic.join(ric, how="outer")
        max_d = float((j["py"] - j["ic"]).abs().max())
        only_one = int((j["py"].isna() != j["ic"].isna()).sum())
    else:
        max_d, only_one = float("inf"), -1
        stats = {"error": f"bench rc={rbench.returncode}: {rbench.stderr[-200:]}"}

    py_mean, py_n = float(ic["py"].mean()), len(ic)
    ok = (rel <= 1e-9 and leak == 0 and nan_bad == 0
          and max_d <= 1e-9 and only_one == 0 and py_n >= 5
          and abs(stats.get("rust_ic_mean", 9.9) - py_mean) <= 1e-6
          and stats.get("rust_n", -1) == py_n)
    return ok, {"factor_max_rel": rel, "factor_nan_bad": nan_bad, "universe_leak": leak,
                "ic_days_py": py_n, "ic_days_rust": stats.get("rust_n"),
                "ic_max_abs_diff": max_d, "ic_only_one_side": only_one,
                "ic_mean_py": py_mean, "ic_mean_rust": stats.get("rust_ic_mean"), **stats}


def ledger_write(mode: str, payload: dict) -> Path:
    """落结果台账（R-15）：`最新结果.json` 供交付档查新，`历史.jsonl` 留全量痕迹。"""
    d = TMP / mode
    d.mkdir(parents=True, exist_ok=True)
    p = d / "最新结果.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    with (d / "历史.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return p


def _ledger_fail(mode: str, reason: str) -> None:
    """早退/异常路径也要落 `ok=false` 台账（2026-10-08 review L5-A3）。"""
    try:
        ledger_write(mode, {
            "mode": mode, "ok": False, "early_exit": reason,
            "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
    except Exception as e:  # noqa: BLE001
        print(f"WARN: 落台账失败（{type(e).__name__}: {e}）—— 交付档可能显示为陈旧")


def check_delivery_ledger(max_age_days: float) -> tuple[bool, dict]:
    """R-15 判据：**交付档必须有一份新鲜的 `--full` 对拍**。

    门禁平时只跑 `--fast`（秒级），于是 `--full`（全区间 1140 天）事实上从不执行 ——
    "门禁绿"并不等于"全区间对拍过"。这条把两者绑定：没跑过、跑挂了、或超过
    `--max-age-days` 天没重跑 ⇒ 判红（并给出可复制的命令）。
    """
    p = TMP / "full" / "最新结果.json"
    if not p.exists():
        return False, {
            "reason": "从未跑过 --full 对拍（交付档缺失）",
            "hint": "python scripts\\v2\\质检\\因子对拍.py --full",
        }
    try:
        j = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # 台账坏了也要判红，不静默
        return False, {"reason": f"台账解析失败：{e}", "path": str(p)}
    fin = j.get("finished_at")
    try:
        age = (datetime.now().astimezone() - datetime.fromisoformat(fin)).total_seconds() / 86400.0
    except Exception:
        return False, {"reason": f"台账缺少可用时间戳：{fin!r}", "path": str(p)}
    ok = bool(j.get("ok")) and age <= max_age_days
    return ok, {
        "full_ok": j.get("ok"),
        "finished_at": fin,
        "age_days": round(age, 3),
        "max_age_days": max_age_days,
        "window": j.get("window"),
        "ic_days_max_abs_diff": (j.get("ic") or {}).get("ic_max_abs_diff"),
        "path": str(p),
        "hint": None if ok else "python scripts\\v2\\质检\\因子对拍.py --full",
    }


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("因子对拍")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="因子子系统跨实现对拍（门禁「因子域」）")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--fast", action="store_true", help="小窗口（门禁用，默认）")
    mode.add_argument("--full", action="store_true", help="2022~2026 全区间（交付用）")
    mode.add_argument("--status", action="store_true", help="只查交付档台账（不跑对拍）")
    mode.add_argument("--full-if-stale", type=int, metavar="DAYS",
                      help="台账超过 DAYS 天才跑 --full，否则**秒退**（给日更编排自动保鲜用；"
                           "2026-10-22 起 `research` 阶段的 r4 步每轮调它一次）")
    ap.add_argument("--max-age-days", type=float, default=14.0,
                    help="--status 判红阈值：--full 台账超过这么多天未更新即红（默认 14）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    # 🔴 2026-10-22：把「因子对拍 --full 从不执行」这个**孤儿判据**接上自动保鲜。
    # 背景（已知陷阱「模块写了、没人调用 = 孤儿」）：门禁只跑 `--fast`（秒级），`--full` 全区间
    # 1140 天只由「因子域交付档」的**台账新鲜度**间接看门 —— 而台账要人去跑才会新。
    # 现在：日更 `research` 阶段带一步 `因子对拍.py --full-if-stale 10`，陈旧就真跑、新鲜就秒退。
    if a.full_if_stale is not None:
        ok, d = check_delivery_ledger(a.full_if_stale)
        if ok:
            msg = (f"[skip] --full 台账仍新鲜（age={d.get('age_days')} 天 ≤ {a.full_if_stale}）"
                   f"⇒ 本轮不重跑全区间对拍")
            print(msg)
            if a.json:
                print(json.dumps({"schema": 1, "ok": True, "command": "因子对拍",
                                  "data": {"skipped": True, **d}}, ensure_ascii=False))
            return 0
        print(f"[run] --full 台账陈旧或不合格（{d.get('reason') or 'age 超阈值'}）⇒ 本轮真跑全区间对拍")
        a.full = True

    if a.status:
        ok, d = check_delivery_ledger(a.max_age_days)
        print(f"交付档（--full 对拍）{'PASS' if ok else 'FAIL'}：{json.dumps(d, ensure_ascii=False)}")
        if a.json:
            print(json.dumps({"ok": ok, "status": d}, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if not EXE.exists():
        # 🔴 2026-10-08 review L5-A3：早退也要落台账（ok=false）—— 否则 `最新结果.json`
        # 仍是上一次的 PASS 且时间更早，交付档查新只看"有多新"，会把"没跑成"当"最近通过"
        # （`check_delivery_ledger` 已要求 `ok` 为真，所以只有**落了盘**才判得出来）。
        _ledger_fail("full" if a.full else "fast", f"制品不存在 {EXE}")
        print(f"FAIL：制品不存在 {EXE}（先 build.py build --release）")
        return 1
    w = FULL if a.full else FAST
    window_s, window_c = w["start"], w["end"]

    res: dict = {"mode": "full" if a.full else "fast", "window": [window_s, window_c]}
    print(f"因子域对拍（{'full' if a.full else 'fast'}）：面板 {window_s}~{window_c}｜"
          f"IC {w['ic_start']}~{w['ic_end']} × {w['codes']} 只")

    # 🔴 2026-10-08 review L5-A3：判据**抛异常**时同样落 ok=false 台账（此前只有走到末尾才写）
    try:
        ok1, m1 = check_static_gate()
        print(f"  ① 静态门+负向  {'PASS' if ok1 else 'FAIL'}：{m1}")
        res["static_gate"] = {"ok": ok1, "detail": m1}

        ok2, d2 = check_panel(w)
        print(f"  ② 面板装配    {'PASS' if ok2 else 'FAIL'}：{json.dumps(d2, ensure_ascii=False)[:220]}")
        res["panel"] = {"ok": ok2, **d2}

        ok3, d3 = check_ic(w)
        print(f"  ③ IC 口径     {'PASS' if ok3 else 'FAIL'}：{json.dumps(d3, ensure_ascii=False)[:220]}")
        res["ic"] = {"ok": ok3, **d3}

        ok4, d4 = check_codes_path(w)
        print(f"  ④ --codes 路径 {'PASS' if ok4 else 'FAIL'}：{json.dumps(d4, ensure_ascii=False)[:220]}")
        res["codes_path"] = {"ok": ok4, **d4}
    except Exception as e:  # noqa: BLE001
        res["ok"] = False
        res["error"] = f"{type(e).__name__}: {e}"
        res["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        p = ledger_write(res["mode"], res)
        print(f"FAIL：对拍执行异常 {res['error']}（已落 ok=false 台账 {p}）")
        return 1

    all_ok = ok1 and ok2 and ok3 and ok4
    res["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    res["ok"] = all_ok
    ledger_path = ledger_write(res["mode"], res)
    print(f"判读 {'PASS' if all_ok else 'FAIL'}：因子域 4/4 判据"
          f"（{'全过' if all_ok else '见上'}）；静态门/面板装配/IC 口径/--codes 路径")
    print(f"  台账：{ledger_path}")
    if a.json:
        print(json.dumps({"ok": all_ok, **res}, ensure_ascii=False, indent=2))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(_LOG.run(main))
