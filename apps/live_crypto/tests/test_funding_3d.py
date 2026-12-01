# -*- coding: utf-8 -*-
r"""test_funding_3d.py —— **资金费特征列 `funding_Nd`** 的回归（2026-11-04 新建）。

跑法：`%PY% apps\live_crypto\tests\test_funding_3d.py`（rc=0 全绿 / rc=1 有 FAIL）
（`run_all.py` 自动 glob `test_*.py` ⇒ 门禁「加密实盘测试」域自动拉起。）

## 被验的东西

magicr5 的 lb 腿用 `funding_3d` 做拥挤度闸：

```sql
CASE WHEN ratio >= 1.05 AND funding_3d IS NOT NULL AND funding_3d <= 0.0008 THEN 1 ELSE 0 END
```

而实盘 bars 原本只有 `BAR_COLUMNS`（`ts_code/time/OHLCV/vol/amount`）⇒ 部署后
`Binder Error`、每轮 rc=1。本组用例钉住**补列这件事的每一条语义**：

| 组 | 覆盖 | 改回错实现就红 |
|:--|:--|:--|
| ① | 窗口定义：`Σ rate, t ∈ [ts+span−Nd, ts+span)` | 锚点漏 span / 区间端点错 ⇒ 红 |
| ② | 右端**开**区间（结算恰在 `cut` 上不许计入） | 用 `<= cut` ⇒ 红 |
| ③ | **覆盖率守门**：`cut_lo < t_first` ⇒ NULL（不拿不完整的和充数） | 去掉守门 ⇒ 红 |
| ④ | **fail-closed**：拿不到 ⇒ 抛（不许全 NULL 让腿静默死） | 静默返回 NULL ⇒ 红 |
| ⑤ | 与**独立 SQL 实现**（回测 `fa`/`fm` CTE 的复刻）逐位一致 | 任一语义偏移 ⇒ 红 |
| ⑥ | 缓存：第二轮**零请求**、值不变；该补时才补 | 每轮都打 / 不补 ⇒ 红 |
| ⑦ | 不破坏 r1_b：没声明派生列 ⇒ bars **逐位不变** | 顺手加列 ⇒ 红 |
| ⑧ | 声明了实盘产不出的列（`qv_pct` 等）⇒ 抛 | 静默缺列 ⇒ 红 |

⚠️ 本文件**不联网**：`fetch` 全部注入合成序列。真网数值对拍见
`工作区\funding3d实盘_20261104\_probe_parity_funding3d.py`（25 个点、最大差 2.2e-19）。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd                                              # noqa: E402

from live_crypto import magic as M                               # noqa: E402

FAIL = 0
PASS = 0
SPAN = 15                      # r5 是 15m 栅格
DAYS = 3
H = 3600


def chk(name: str, got, want) -> None:
    global FAIL, PASS
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def close(name: str, got, want, tol: float = 1e-12) -> None:
    global FAIL, PASS
    ok = got is not None and want is not None and abs(float(got) - float(want)) <= tol
    if ok:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want≈{want!r} (tol={tol:g})")


def is_nan(x) -> bool:
    try:
        return pd.isna(x)
    except (TypeError, ValueError):
        return False


def _ts(s: str) -> int:
    return int(pd.Timestamp(s).value // 10 ** 9)


def _win(rows: list[tuple[str, str]]) -> pd.DataFrame:
    return pd.DataFrame([{"ts_code": s, "time": pd.Timestamp(t)} for s, t in rows])


def _series(*, start: str, n: int, step_h: float, rate: float,
            first: str | None = None) -> dict:
    """造一条结算序列：`n` 笔，间隔 `step_h` 小时，费率恒 `rate`；`first` 可指定 t_first。"""
    t0 = _ts(start)
    times = [t0 + int(k * step_h * H) for k in range(n)]
    rates = [rate] * n
    return {"series": {"X": (times, rates)},
            "t_first": {"X": (times[0] if first is None else _ts(first))}}


print("=== ① 窗口定义：Σ rate over [ts+span−3d, ts+span) ===")
# 8h 结算、费率恒 1e-4 ⇒ 3 天窗口内恰好 9 笔 ⇒ 3 天和 = 9e-4
SER = _series(start="2026-10-24 00:00:00", n=40, step_h=8, rate=1e-4)
W = _win([("X", "2026-10-30 07:45:00")])          # cut = 08:00
out = M.attach_funding_cols(W, series=SER["series"], t_first=SER["t_first"],
                            span_minutes=SPAN, days_by_col={"funding_3d": DAYS})
close("①a 3 天窗口 = 9 笔 × 1e-4", out["funding_3d"].iloc[0], 9e-4)
chk("①b 列名进 DataFrame", "funding_3d" in out.columns, True)

# 🔴 **锚点判据**（这条能抓住"漏 span"）：在 `(ts, ts+span)` 这个 15 分钟缝里**故意放一笔结算**
#    （真实资金费是整点结算，这里人为造一笔 07:50 —— 单元测试就该pin住"窗口锚在 ts+span")。
#    正确：cut = 08:00 ⇒ 07:50 那笔**在**窗口内；
#    若错用 cut = ts = 07:45 ⇒ 07:50 那笔**被排除** ⇒ 和不同（差 5e-4）。
_t = [_ts("2026-10-24 00:00:00") + k * 8 * H for k in range(40)]
_r = [(k + 1) * 1e-5 for k in range(40)]
_t.append(_ts("2026-10-30 07:50:00"))
_r.append(5e-4)
SERB = {"series": {"X": (_t, _r)}, "t_first": {"X": _t[0]}}
_cut = _ts("2026-10-30 08:00:00")
_lo = _cut - DAYS * 86_400
_expect = sum(r for t, r in zip(_t, _r) if _lo <= t < _cut)                 # 锚在 ts+span
_wrong = sum(r for t, r in zip(_t, _r)
             if (_cut - SPAN * 60) - DAYS * 86_400 <= t < (_cut - SPAN * 60))  # 漏 span
ob = M.attach_funding_cols(_win([("X", "2026-10-30 07:45:00")]), series=SERB["series"],
                           t_first=SERB["t_first"], span_minutes=SPAN,
                           days_by_col={"funding_3d": DAYS})
close("①c 锚在 ts+span（含 07:50 那笔）", ob["funding_3d"].iloc[0], _expect)
chk("①d 与『漏 span』的结果确实不同（否则这条判据抓不住锚点）",
    abs(_expect - _wrong) > 1e-12, True)

print("=== ② 右端开区间（结算恰在 cut 上 ⇒ 不计入）===")
close("②a ts=07:45 ⇒ cut=08:00 ⇒ 08:00 那笔**不算**（结果为 9e-4）",
      out["funding_3d"].iloc[0], 9e-4)
chk("②b 与『闭区间』结果不同（闭区间 = 1e-3）", out["funding_3d"].iloc[0] != 1e-3, True)
# 左端闭区间：恰好落在 cut_lo 上的那一笔**要**算
SER2 = {"series": {"X": ([_ts("2026-10-27 08:00:00"), _ts("2026-10-28 00:00:00"),
                          _ts("2026-10-30 08:00:00")], [1e-3, 2e-3, 4e-3])},
        "t_first": {"X": _ts("2026-10-27 08:00:00")}}
W2 = _win([("X", "2026-10-30 07:45:00")])         # cut=08:00 ⇒ cut_lo=10-27 08:00（闭）
o2 = M.attach_funding_cols(W2, series=SER2["series"], t_first=SER2["t_first"],
                           span_minutes=SPAN, days_by_col={"funding_3d": DAYS})
close("②c 左端闭区间：恰在 cut_lo 上的 1e-3 计入（+2e-3，且 08:00 的 4e-3 不计）",
      o2["funding_3d"].iloc[0], 3e-3)

print("=== ③ 覆盖率守门：cut_lo < t_first ⇒ NULL ===")
# 序列第一笔 = 10-28 00:00；bar 10-30 07:45 的 cut_lo = 10-27 08:00 < t_first ⇒ NULL
SER3 = {"series": {"X": ([_ts("2026-10-28 00:00:00"), _ts("2026-10-28 08:00:00"),
                          _ts("2026-10-28 16:00:00"), _ts("2026-10-29 00:00:00"),
                          _ts("2026-10-29 08:00:00"), _ts("2026-10-29 16:00:00"),
                          _ts("2026-10-30 00:00:00")], [1e-4] * 7)},
        "t_first": {"X": _ts("2026-10-28 00:00:00")}}
o3 = M.attach_funding_cols(_win([("X", "2026-10-30 07:45:00")]), series=SER3["series"],
                           t_first=SER3["t_first"], span_minutes=SPAN,
                           days_by_col={"funding_3d": DAYS})
chk("③a 窗口起点早于首笔结算 ⇒ NULL（不充数）", is_nan(o3["funding_3d"].iloc[0]), True)
# 同一序列、更晚的 bar：cut_lo = 10-28 00:00 ≥ t_first ⇒ 有值
o4 = M.attach_funding_cols(_win([("X", "2026-10-31 07:45:00")]), series=SER3["series"],
                           t_first=SER3["t_first"], span_minutes=SPAN,
                           days_by_col={"funding_3d": DAYS})
chk("③b 窗口起点 = 首笔结算 ⇒ 有值（非 NULL）", is_nan(o4["funding_3d"].iloc[0]), False)
# 无序列的符号 ⇒ 整列 NULL（fail-closed，不是 0）
o5 = M.attach_funding_cols(_win([("Y", "2026-10-30 07:45:00")]), series={},
                           t_first={}, span_minutes=SPAN, days_by_col={"funding_3d": DAYS})
chk("③c 无序列 ⇒ NULL（不是 0）", is_nan(o5["funding_3d"].iloc[0]), True)

print("=== ④ fail-closed：拿不到 ⇒ 必须抛（不许全 NULL 静默）===")
tmp0 = Path(tempfile.mkdtemp(prefix="funding_t4_"))


def _raise_fetch(sym, s, e):
    raise RuntimeError("network down")


try:
    M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                     need_hi_s=_ts("2026-10-31 00:00:00"), state_dir=tmp0,
                     now_s=_ts("2026-10-31 00:00:00"), fetch=_raise_fetch, workers=1)
    chk("④a 拉取失败 ⇒ 抛 FundingUnavailable", "no-raise", "raise")
except M.FundingUnavailable as e:
    chk("④a 拉取失败 ⇒ 抛 FundingUnavailable", "raise", "raise")
    chk("④b 报错里写明『不许静默』", "静默" in str(e), True)

try:
    M.attach_funding_for_round(_win([("X", "2026-10-30 07:45:00")]),
                               spec={"symbols": ["X"], "bar_ms": SPAN * 60_000,
                                     "crypto_columns": ["funding_3d"]},
                               state_dir=Path(tempfile.mkdtemp(prefix="funding_t4b_")),
                               now_ms=int(pd.Timestamp("2026-10-30 07:45:00").value // 10**6),
                               fetch=lambda s, a, b: [])
    chk("④c 全空返回（覆盖率 0）⇒ 抛", "no-raise", "raise")
except M.FundingUnavailable as e:
    chk("④c 全空返回（覆盖率 0）⇒ 抛", "raise", "raise")
    chk("④d 报错里带『覆盖率为 0』", "覆盖率为 0" in str(e), True)

print("=== ⑤ 与独立 SQL 实现（回测 fa/fm CTE 复刻）逐位一致 ===")
import duckdb                                                    # noqa: E402  (测试内本地 import)
_series_rows = []
for k in range(60):
    t = _ts("2026-10-20 00:00:00") + k * 8 * H
    _series_rows.append({"symbol": "X", "funding_time": pd.Timestamp(t, unit="s"),
                         "funding_rate": ((k * 37) % 11 - 5) * 1e-5})
_bars = [("X", f"2026-10-{d:02d} {h:02d}:{m:02d}:00")
         for d in (26, 27, 28, 29, 30) for (h, m) in ((3, 45), (7, 45), (12, 30), (23, 45))]
con = duckdb.connect()
con.execute("CREATE TABLE f AS SELECT * FROM (VALUES " + ",".join(
    f"('{r['symbol']}', TIMESTAMP '{r['funding_time']}', {r['funding_rate']})"
    for r in _series_rows) + ") AS t(symbol, funding_time, funding_rate)")
vals = ",".join(f"('{s}', TIMESTAMP '{t}')" for s, t in _bars)
ref = con.execute(f"""
    WITH o2 AS (SELECT * FROM (VALUES {vals}) AS v(symbol, ts)),
         k AS (SELECT symbol, ts, ts + INTERVAL '{SPAN} minutes' AS cut,
                      ts + INTERVAL '{SPAN} minutes' - INTERVAL '{DAYS} days' AS cut_lo FROM o2),
         fa AS (SELECT k.symbol, k.ts, count(f.funding_time) AS f_n, sum(f.funding_rate) AS f_sum
                  FROM k LEFT JOIN f ON f.symbol=k.symbol
                   AND f.funding_time >= k.cut_lo AND f.funding_time < k.cut
                 GROUP BY 1,2),
         fm AS (SELECT symbol, min(funding_time) AS t_first FROM f GROUP BY 1)
    SELECT k.symbol, k.ts,
           CASE WHEN fm.t_first IS NULL OR k.cut_lo < fm.t_first THEN NULL
                ELSE coalesce(fa.f_sum, 0.0) END AS v
      FROM k LEFT JOIN fa ON fa.symbol=k.symbol AND fa.ts=k.ts
             LEFT JOIN fm ON fm.symbol=k.symbol ORDER BY k.ts
""").fetchall()
ser = {"series": {"X": ([int(pd.Timestamp(r["funding_time"]).value // 10**9)
                         for r in _series_rows],
                        [r["funding_rate"] for r in _series_rows])},
       "t_first": {}}
ser["t_first"]["X"] = ser["series"]["X"][0][0]
got = M.attach_funding_cols(_win(_bars), series=ser["series"], t_first=ser["t_first"],
                            span_minutes=SPAN, days_by_col={"funding_3d": DAYS})
worst = 0.0
n_null = 0
for (_sym, ts, v), g in zip(ref, got["funding_3d"].tolist()):
    if v is None:
        n_null += 1
        chk(f"⑤ {ts} 两侧都是 NULL", is_nan(g), True)
    else:
        worst = max(worst, abs(float(g) - float(v)))
chk("⑤ 非 NULL 点数 = 20", 20 - n_null, 20)
close(f"⑤ 与 SQL 实现最大绝对差（{20-n_null} 点）", worst, 0.0, tol=1e-12)

print("=== ⑥ 缓存：第二轮零请求、值不变；该补时才补 ===")
tmp6 = Path(tempfile.mkdtemp(prefix="funding_t6_"))
calls: list[tuple] = []


def fetch_a(sym, s, e):
    """假端点：**必须按请求区间过滤**（真端点就是这么返回的；不过滤会让缓存以为自己有未来数据）"""
    calls.append((sym, s, e))
    t0 = _ts("2026-10-24 00:00:00")
    rows = []
    for k in range(40):
        t = t0 + k * 8 * H
        if s <= t * 1000 <= e:
            rows.append({"fundingTime": t * 1000, "fundingRate": 1e-4})
    return rows

now6 = _ts("2026-10-30 12:00:00")
r1 = M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                      need_hi_s=_ts("2026-10-30 13:00:00"), state_dir=tmp6,
                      now_s=now6, fetch=fetch_a, workers=1)
n1 = len(calls)
chk("⑥a 首轮只打 1 次（已含 t_first，不再探测）", n1, 1)
r2 = M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                      need_hi_s=_ts("2026-10-30 13:00:00"), state_dir=tmp6,
                      now_s=now6, fetch=fetch_a, workers=1)
chk("⑥b 第二轮零请求（缓存命中）", len(calls), n1)
chk("⑥c 两轮序列一致", r1["series"]["X"][0], r2["series"]["X"][0])
# 时间推进到"下一笔该到了" ⇒ 允许一次前向补拉
r3 = M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                      need_hi_s=_ts("2026-10-30 21:00:00"), state_dir=tmp6,
                      now_s=now6 + 9 * H, fetch=fetch_a, workers=1)
chk("⑥d 该补时补一次", len(calls), n1 + 1)
chk("⑥e 记进 forwarded", "X" in r3["meta"]["forwarded"], True)
# 紧接着再来一轮（不足 min_gap）⇒ 不许再打
n_before = len(calls)
M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                 need_hi_s=_ts("2026-10-30 21:00:00"), state_dir=tmp6,
                 now_s=now6 + 9 * H + 10, fetch=fetch_a, workers=1)
chk("⑥f min_gap 内不许重打（防每轮空打）", len(calls), n_before)

print("=== ⑦ 不破坏 r1_b：没声明派生列 ⇒ bars 逐位不变 ===")
W7 = _win([("X", "2026-10-30 07:45:00"), ("Y", "2026-10-30 07:45:00")])
W7["open"] = [1.0, 2.0]
W7["close"] = [1.1, 2.1]
out7, info7 = M.attach_funding_for_round(
    W7, spec={"symbols": ["X", "Y"], "bar_ms": SPAN * 60_000, "crypto_columns": []},
    state_dir=Path(tempfile.mkdtemp(prefix="funding_t7_")), now_ms=1, fetch=fetch_a)
chk("⑦a 列集合不变", list(out7.columns), list(W7.columns))
chk("⑦b 无新增资金费列", any(c.startswith("funding_") for c in out7.columns), False)
chk("⑦c 值逐位不变", out7["close"].tolist(), W7["close"].tolist())
chk("⑦d 不发起任何请求", info7.get("columns"), {})

print("=== ⑧ 声明了实盘产不出的列 ⇒ 抛（不许静默缺列）===")
for bad in ("qv_pct", "age_bars", "funding_last", "funding_n"):
    try:
        M.funding_cols_of({"crypto_columns": [bad]})
        chk(f"⑧ {bad} ⇒ 必须抛", "no-raise", "raise")
    except M.FundingUnavailable:
        chk(f"⑧ {bad} ⇒ 必须抛", "raise", "raise")
chk("⑧e 合法列正常解析", M.funding_cols_of({"crypto_columns": ["funding_3d"]}),
    {"funding_3d": 3})
chk("⑧f 字符串形式也收", M.funding_cols_of({"crypto_columns": "funding_7d"}),
    {"funding_7d": 7})

print("=== ⑨ 环境与需要区间 ===")
chk("⑨a 缺省取 mainnet", M.funding_env({}), "live")
chk("⑨b 非法值回缺省", M.funding_env({"ADATA_FUNDING_ENV": "xxx"}), "live")
chk("⑨c 可显式 testnet", M.funding_env({"ADATA_FUNDING_ENV": "testnet"}), "testnet")
lo, hi = M.funding_need_seconds(_win([("X", "2026-10-30 07:45:00")]),
                                span_minutes=SPAN, days=DAYS)
chk("⑨d need_hi = ts + span", hi, _ts("2026-10-30 08:00:00"))
chk("⑨e need_lo = ts + span − 3d", lo, _ts("2026-10-27 08:00:00"))

print("=== ⑩ 缓存已覆盖 need_hi ⇒ 不许发 start>end 的非法请求（DEF-20261113-11）===")
# 病灶（出单现场 11-13 16:32）：缓存被**上一轮更大的 need_hi** 填到比本轮 need_hi 还远，
# forward 分支仍按 `start = ts[-1]+1` 发请求 ⇒ `start_ms > end_ms` ⇒ 交易所整批
# `UmConfigError: funding_rate: start_ms > end_ms`（48/57 个符号）⇒ 整轮 FundingUnavailable
# ⇒ G4 判 nodata。正确语义 = **没有要补的区间就不发请求**。
tmp10 = Path(tempfile.mkdtemp(prefix="funding_t10_"))
calls10: list[tuple] = []


def fetch_strict(sym, s, e):
    """真端点语义：**按区间过滤**，且 `start_ms > end_ms` 直接抛（复刻出单时的现场错误）。"""
    calls10.append((sym, s, e))
    if s > e:
        raise RuntimeError(f"funding_rate: start_ms({s}) > end_ms({e})")
    t0 = _ts("2026-10-27 00:00:00")
    return [{"fundingTime": (t0 + k * 8 * H) * 1000, "fundingRate": 1e-4}
            for k in range(40) if s <= (t0 + k * 8 * H) * 1000 <= e]


# 第 1 轮：need_hi = 10-31 08:00 ⇒ 缓存被填到 10-31 08:00
r10a = M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                        need_hi_s=_ts("2026-10-31 08:00:00"), state_dir=tmp10,
                        now_s=_ts("2026-10-31 08:00:00"), fetch=fetch_strict, workers=1)
n10 = len(calls10)
chk("⑩a 首轮拉一次并填到 need_hi", n10, 1)
# 第 2 轮：need_hi 反而更小（10-30 21:00）+ now 前进 ⇒ 旧代码 start(10-31 08:00:01) > end
_raised = ""
try:
    r10b = M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                            need_hi_s=_ts("2026-10-30 21:00:00"), state_dir=tmp10,
                            now_s=_ts("2026-10-31 16:00:00"), fetch=fetch_strict, workers=1)
except Exception as e:                                            # noqa: BLE001
    _raised = f"{type(e).__name__}: {str(e)[:120]}"
chk("⑩b 缓存已覆盖 need_hi ⇒ **不抛**（旧代码这里 UmConfigError/RuntimeError）", _raised, "")
chk("⑩c 且**一次请求都没发**（没有要补的区间就不打端点）", len(calls10), n10)
chk("⑩d 逐符号记进 skipped_covered（留痕，不静默跳过）",
    "X" in (r10b["meta"].get("skipped_covered") or []) if not _raised else "raised", True)

# 负对照：窗口**真没覆盖**时照常发**合法**请求（start < end），不许被上面的跳过逻辑误伤
tmp11 = Path(tempfile.mkdtemp(prefix="funding_t11_"))
calls11: list[tuple] = []


def fetch_strict11(sym, s, e):
    calls11.append((sym, s, e))
    if s > e:
        raise RuntimeError(f"funding_rate: start_ms({s}) > end_ms({e})")
    t0 = _ts("2026-10-27 00:00:00")
    return [{"fundingTime": (t0 + k * 8 * H) * 1000, "fundingRate": 1e-4}
            for k in range(40) if s <= (t0 + k * 8 * H) * 1000 <= e]


M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                 need_hi_s=_ts("2026-10-30 16:00:00"), state_dir=tmp11,
                 now_s=_ts("2026-10-30 16:00:00"), fetch=fetch_strict11, workers=1)
_n_before11 = len(calls11)
r11 = M.funding_series(symbols=["X"], need_lo_s=_ts("2026-10-27 08:00:00"),
                       need_hi_s=_ts("2026-10-30 21:00:00"), state_dir=tmp11,
                       now_s=_ts("2026-10-31 08:00:00"), fetch=fetch_strict11, workers=1)
chk("⑩e 负对照：窗口真没覆盖 ⇒ 仍补拉一次", len(calls11), _n_before11 + 1)
chk("⑩f 负对照：且请求区间合法（start < end）", calls11[-1][1] < calls11[-1][2], True)
chk("⑩g 负对照：记进 forwarded（没被 skipped_covered 误记）",
    ("X" in (r11["meta"].get("forwarded") or []),
     "X" in (r11["meta"].get("skipped_covered") or [])), (True, False))

print()
print(f"=== {PASS} PASS / {FAIL} FAIL ===")
sys.exit(0 if FAIL == 0 else 1)
