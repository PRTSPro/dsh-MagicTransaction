# -*- coding: utf-8 -*-
r"""sh 腿「连续触发吞没出场」= **声明与行为不符**（缺陷单 `DEF-20261103-19`）的回归。

跑法：`%PY% E:\A-data\apps\strategy\tests\test_bear_rally_fade_consecutive.py`

## 病灶（一句话）

`crypto_bear_rally_fade_4h.py` 的声明出场是「止盈 / 止损 / 最多 hold_bars 根」，但那是**单段
（span）内**的规则：同一标的**连续触发**时每个触发都新开一段 span + 新 `entry_px`（次根开盘）
⇒ 止损线被一路抬高；`cover` 用 `max(ev_ret5)` 取并集 ⇒ 相邻 span 无缝衔接 ⇒ 信号恒 −1，
**不产生任何出场边沿**；`end_rn = ev_rn + hold_bars` 每次触发都重置 ⇒ **时间兜底同样失效**。

## 判据（三组，全部能变红）

1. **证据段可复现**（钉历史事实，不是钉结论）：TIAUSDT 2025-07 段 = **77 根 / 11 次触发**
   / 段起 `2025-07-06 20:00` / 段止 `2025-07-19 12:00` / 首笔入场 `1.6197` ⇒ 声明止损线 `1.9436`。
   bars 与锚点 run `20261103_211447_20240201-20261030_full` **同源同参**
   （`freq=4h / 20240201..20261030 / warm=800`，`hold_bars` 用 r4b 的 `--leg-params` 覆盖值 40）。
2. **声明语义是否成立**（机制判据）：
   · 段长 77 根 **>** `hold_bars` 40（时间兜底失效）；
   · 段内 **21 根**收盘已 ≥ `entry0 × (1+sl)` = 1.9436，而信号**仍是 −1**（止损失效）；
   · 段内 signal 取值只有 {−1} ⇒ **0 条出场边沿**。
   ⇒ 实测 `observed_holds = False`。**登记值** `DECLARED_SEMANTICS_HOLDS = False`（= xfail 的等价物）。
   判据 = `observed == DECLARED`：**当前判绿**；将来若有人把行为改对（一仓一 span），
   `observed` 变 `True` ⇒ **本条判红**，报错文案直接点名"翻转登记 + 同步腿文件头注释 / NOTES.md"。
   ⇒ **两种状态都有明确归属，不会出现"永远关不掉的单"**。
3. **D2b 文档一致（机械判据）**：腿文件头注释与 `报告\回测\crypto_bear_rally_fade_4h\NOTES.md`
   都必须写明"连续触发时这三条不生效"并**指向本缺陷单号** —— 只改代码不改文档、或反之，都不算绿。

**负对照**（证明探针不是恒真）：同一标的 2025-03-16 那段 = **40 根（恰好 = hold_bars 上限）
且 0 根越线** ⇒ 非连续触发时声明语义**确实成立** ⇒ "失效"不是探针的产物。

⚠️ 本文件**只读**（连 lake 装配 bars、跑腿的 signals() SQL），不改任何策略/数据。数据窗口是历史
（2025-07），不随日更变化；若 crypto 4h 被重建，第 1 组会先红并点名"数据或代码变了"。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 仓根走单一来源（门禁「跨盘一致性」：新文件里不写死根字面量）
import pathlib as _pl  # noqa: E402
import sys as _sys  # noqa: E402

_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "apps"))
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

import duckdb  # noqa: E402

from strategy.compose import load_leg  # noqa: E402
from strategy.sources import materialize_bars_crypto  # noqa: E402

#: 缺陷单号（正文与文档三处必须一字不差地指向它）
DEF_ID = "DEF-20261103-19"
LEG = ROOT / "apps" / "strategy" / "examples" / "crypto" / "bear_rally_fade" / "crypto_bear_rally_fade_4h.py"
NOTES = ROOT / "报告" / "回测" / "crypto_bear_rally_fade_4h" / "NOTES.md"

#: 🔴 **登记值**（xfail 的等价物）：`False` = "连续触发时声明语义不成立"是**已知行为**。
#: 行为被改成"一仓一 span"后必须**显式翻转成 True**（并同步文档）—— 别直接删这条判据。
DECLARED_SEMANTICS_HOLDS = False

#: r4b 用 `--leg-params sh:hold_bars=40` 覆盖腿缺省的 120 ⇒ 复现必须用 40
HOLD_BARS = 40
SYM = "TIAUSDT"
PROBE_DAY = "2025-07-10 12:00:00"     # 落在缺陷证据段内的一天
CONTROL_DAY = "2025-03-20 00:00:00"   # 负对照：单次触发、段长恰好等于 hold_bars

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def runs_of_signal(sig) -> list[tuple[int, int]]:
    """把 `signal == -1` 的连续行折成 [(起 idx, 止 idx), …]（含首含尾）。"""
    out, start = [], None
    for i, r in sig.iterrows():
        if r["signal"] == -1 and start is None:
            start = i
        elif r["signal"] != -1 and start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, len(sig) - 1))
    return out


def pick_run(sig, runs, day: str) -> tuple[int, int]:
    """取覆盖 `day` 的那段 run（找不到就返回最后一段，让断言自己红）。"""
    hit = [(a, b) for a, b in runs
           if str(sig.loc[a, "time"]) <= day <= str(sig.loc[b, "time"])]
    return hit[0] if hit else runs[-1]


def main() -> int:  # noqa: PLR0915
    print(f"== {DEF_ID} · sh 腿连续触发吞没出场（声明 vs 行为）==")
    tmp = Path(tempfile.mkdtemp(prefix="_adata_shleg_"))
    try:
        # ── 组 0：把被测物取出来（腿 SQL 走 compose 的同一条构建路径）──
        sql, cfg, sha = load_leg(LEG.name, {"hold_bars": HOLD_BARS})
        p = cfg["params"]
        sl, tp, hold = float(p["sl"]), float(p["tp"]), int(p["hold_bars"])
        ok(f"腿文件可加载：sha256[:16]={sha[:16]} · sl={sl} · tp={tp} · hold_bars={hold}",
           bool(sql) and hold == HOLD_BARS and sl > 0)

        strat = SimpleNamespace(config={"period": ["20240201", "20261030"],
                                        "params": dict(p), "bars": "crypto:4h"})
        bars_path, meta = materialize_bars_crypto(
            strat, tmp, period=("20240201", "20261030"), freq="4h", codes=[SYM], warm=800)
        ok(f"bars 装配可用（与锚点 run 同参：4h / 20240201..20261030 / warm=800）：{meta.get('rows')} 行",
           Path(bars_path).is_file() and int(meta.get("rows") or 0) > 5000, meta.get("rows"))

        con = duckdb.connect()
        try:
            con.execute(f"CREATE VIEW bars AS SELECT * FROM read_parquet('{bars_path}')")
            df = con.execute(sql).df()
        finally:
            con.close()
        ok("腿 signals() SQL 可执行且只含本标的", len(df) > 0 and set(df["ts_code"]) == {SYM},
           f"rows={len(df)} codes={set(df['ts_code'])}")

        con = duckdb.connect()
        try:
            con.execute(
                "CREATE VIEW b AS SELECT ts_code, time, open, close, "
                "row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn "
                f"FROM read_parquet('{bars_path}')")
            bdf = con.execute("SELECT * FROM b ORDER BY rn").df()
        finally:
            con.close()

        sig = bdf[["time", "rn", "open", "close"]].merge(df[["time", "signal"]],
                                                        on="time", how="left")
        sig["signal"] = sig["signal"].fillna(0).astype(int)
        sig = sig.sort_values("rn").reset_index(drop=True)
        runs = runs_of_signal(sig)
        ok(f"持仓段可切分：{SYM} 共 {len(runs)} 段 signal=-1", len(runs) >= 3, len(runs))

        # ── 组 1：证据段可复现（钉历史事实）──
        a, b = pick_run(sig, runs, PROBE_DAY)
        run_len = b - a + 1
        ra, rb = sig.loc[a], sig.loc[b]
        entry0 = float(sig.loc[a + 1, "open"])          # 首笔入场 = 段起次根开盘（腿 SQL 的 entry_px）
        stop_line = entry0 * (1.0 + sl)
        seg = sig.loc[a:b]
        n_breach = int((seg["close"] >= stop_line).sum())
        first_breach = seg[seg["close"] >= stop_line]

        # 触发次数：与腿 SQL 的 `g.trig` **同一条表达式**（诊断用，不改被测物）
        con = duckdb.connect()
        try:
            trig = con.execute(f"""
                WITH bb AS (SELECT ts_code, time, close, amount,
                                   row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
                            FROM read_parquet('{bars_path}')),
                f1 AS (SELECT ts_code, time, close, rn,
                              avg(close) OVER (PARTITION BY ts_code ORDER BY rn
                                               ROWS BETWEEN 299 PRECEDING AND CURRENT ROW) AS ma_t,
                              close / lag(close, 30) OVER (PARTITION BY ts_code ORDER BY rn) - 1.0 AS ret5,
                              avg(amount) OVER (PARTITION BY ts_code ORDER BY rn
                                                ROWS BETWEEN 119 PRECEDING AND CURRENT ROW) * 6.0 AS qv20
                       FROM bb)
                SELECT rn, time FROM f1
                WHERE ret5 >= 0.15 AND close < ma_t AND qv20 >= 1e8 AND rn >= 2400
                ORDER BY rn""").df()
        finally:
            con.close()
        n_trig = int(((trig["rn"] >= int(ra["rn"])) & (trig["rn"] <= int(rb["rn"]))).sum())

        ok(f"证据段可复现：{run_len} 根 / {n_trig} 次触发 / "
           f"{ra['time']} → {rb['time']} / 首笔入场 {entry0:.4f} ⇒ 声明止损线 {stop_line:.4f}",
           run_len == 77 and n_trig == 11
           and str(ra["time"]) == "2025-07-06 20:00:00"
           and str(rb["time"]) == "2025-07-19 12:00:00" and abs(entry0 - 1.6197) < 5e-5,
           f"run_len={run_len} n_trig={n_trig} start={ra['time']} end={rb['time']} entry0={entry0}")

        # ── 组 2：声明语义是否成立（三支机制判据 + 登记判据）──
        ok(f"机制 A · 时间兜底失效：段长 {run_len} 根 > hold_bars {hold} 根",
           run_len > hold, f"run_len={run_len} hold={hold}")

        ok(f"机制 B · 止损失效：段内 {n_breach} 根收盘 ≥ 声明止损线 {stop_line:.4f}，"
           f"信号仍为 −1（首根 {first_breach.iloc[0]['time'] if len(first_breach) else '—'} "
           f"close={first_breach.iloc[0]['close'] if len(first_breach) else '—'}）",
           n_breach > 0, f"n_breach={n_breach}")

        ok(f"机制 C · 无出场边沿：段内 signal 取值集合 = {sorted(set(seg['signal'].tolist()))}"
           f"（只有 −1 ⇒ 0 条 0 边沿）",
           set(seg["signal"].tolist()) == {-1}, sorted(set(seg["signal"].tolist())))

        observed_holds = not (run_len > hold and n_breach > 0)
        ok("登记判据 · 实测『声明语义是否成立』必须与登记值一致"
           f"（实测 {observed_holds} / 登记 {DECLARED_SEMANTICS_HOLDS}）",
           observed_holds == DECLARED_SEMANTICS_HOLDS,
           "行为已变（连续触发不再吞没出场）⇒ 请把 DECLARED_SEMANTICS_HOLDS 翻成 "
           f"{observed_holds}，并同步腿文件头注释 + NOTES.md + 缺陷单 {DEF_ID}")

        # ── 组 3：负对照（非连续触发时声明成立）──
        ca, cb = pick_run(sig, runs, CONTROL_DAY)
        c_len = cb - ca + 1
        c_entry = float(sig.loc[ca + 1, "open"])
        c_line = c_entry * (1.0 + sl)
        c_breach = int((sig.loc[ca:cb, "close"] >= c_line).sum())
        ok(f"负对照 · 单次触发段（{sig.loc[ca, 'time']}）段长 {c_len} 根 = hold_bars 上限、"
           f"越线 {c_breach} 根 ⇒ 声明语义在该段**成立**（探针不是恒真）",
           c_len == hold and c_breach == 0, f"c_len={c_len} c_breach={c_breach}")

        # ── 组 4：D2b 文档一致（机械判据，两侧都要）──
        leg_txt = LEG.read_text(encoding="utf-8")
        ok(f"D2b 腿文件头注释：写明『连续触发时失效』且指向 {DEF_ID}",
           "连续触发" in leg_txt and DEF_ID in leg_txt
           and "不可上界" in leg_txt, "腿文件头注释缺关键词/缺陷单号")

        notes_txt = NOTES.read_text(encoding="utf-8") if NOTES.is_file() else ""
        ok(f"D2b NOTES.md：同样写明『连续触发时失效』且指向 {DEF_ID}",
           bool(notes_txt) and "连续触发" in notes_txt and DEF_ID in notes_txt
           and "不可上界" in notes_txt, f"NOTES 读取={bool(notes_txt)}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
