# -*- coding: utf-8 -*-
r"""test_bars_interval_grid.py —— **周期贯通**回归（2026-11-04 新建，DEF 级事故的固化）。

## 事故（真发生在部署前冒烟里）

magicr5 是 **15m** 策略。实盘链路里有两处把"周期"漏成了 5m 缺省：

1. `magic.run_round` 调 `bars_cache.seed(...)` **没传 `interval=`** ⇒ `seed` 用函数参数缺省
   `"5m"` 拼 `/fapi/v1/klines` ⇒ **15m 策略拉回 5m 数据**；
2. `bars_cache.merge()` 里 `_norm(new_df, …)` **没传 `bar_ms`** ⇒ 按 5m 栅格校验增量
   ⇒ 5m 行**合法**写进 15m 缓存。

结果：下一轮 `load(bar_ms=900000)` 直接
`BarsCacheError: 缓存文件 bars_cache_15m.parquet 有 44720 根 time 不落在 900000ms 栅格上`
—— 而整轮 **rc=0 + skipped**，日志只一行 warn，**看起来一切正常**（与 `frac` 零目标同类：
静默失效）。实测污染行分钟分布 = {5,10,20,25,35,40,50,55}、最早时间 = `now − 保留天数`。

## 本文件钉住四件事（每条都能被"改回旧写法"变红）

| # | 判据 | 改回旧写法会怎样 |
|:--|:--|:--|
| ① | 非 5m 周期 `seed()` 后 `load(bar_ms=iv)` 必须 OK | 拉回 5m ⇒ 要么被 ② 的守卫拒、要么缓存读不出 ⇒ 红 |
| ② | 错栅格数据喂给 `merge()` **必须拒**，且**不动**已有文件 | 不传 `bar_ms` ⇒ 静默写入 ⇒ 红 |
| ③ | `seed()` 的请求周期与**步进**都按本周期（不是 5m） | 步进 5m ⇒ 重叠重取、`start` 间隔 ≠ 900000 ⇒ 红 |
| ④ | 5m 路径**逐位不变**（r1_b 在役口径） | 若新代码改变了 5m 行为 ⇒ 红 |

⚠️ 全程**不联网**：`_request` 由本文件的假客户端实现，它**按请求的 interval 造对应栅格的数据**
（这正是让"错周期"必然暴露的关键 —— 假客户端不照顾调用方）。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd                                              # noqa: E402

from live_crypto import bars_cache as BC                         # noqa: E402

FAIL = 0
PASS = 0
MS_15M = 900_000
MS_5M = 300_000


def chk(name: str, got, want) -> None:
    global FAIL, PASS
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def chk_true(name: str, cond: bool, extra: str = "") -> None:
    global FAIL, PASS
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {extra}")


class FakeUM:
    """假 `UmClient`：**按请求里的 `interval` 造对应栅格**的 klines（不迁就调用方）。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def _request(self, method: str, path: str, pairs, **kw):        # noqa: ANN001, ARG002
        d = dict(pairs)
        iv = d["interval"]
        step = BC.INTERVAL_MS[iv]
        start, end, limit = int(d["startTime"]), int(d["endTime"]), int(d.get("limit") or 100)
        self.calls.append({"path": path, "interval": iv, "symbol": d.get("symbol"),
                           "start": start, "end": end, "limit": limit})
        rows = []
        t = -(-start // step) * step          # ceil 到本周期栅格
        while t <= end and len(rows) < limit:
            rows.append([t, 1.0, 1.05, 0.95, 1.02, 10.0, t + step - 1, 100.0])
            t += step
        return rows


def _frame(ts: list[int], *, cols: dict | None = None) -> pd.DataFrame:
    n = len(ts)
    base = {"ts_code": ["AAA"] * n, "time": pd.to_datetime(ts, unit="ms"),
            "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "vol": 1.0, "amount": 1.0}
    if cols:
        base.update(cols)
    return pd.DataFrame(base)


NOW = 1_793_700_000_000            # 2026-11-04 附近，远晚于造出来的 bar ⇒ 全部"已收盘"


def _page_deltas(calls, bms: int) -> tuple[list[str], list[tuple]]:
    """逐标的检查分页步进：**每页正好前进 `limit × bms`**（= `cur = last_t + bms` 的正确行为）。

    返回 `(有 ≥2 页的标的, 不合规的 [(sym, prev_start, next_start, 期望步进)])`。
    """
    by: dict[str, list[dict]] = {}
    for c in calls:
        by.setdefault(str(c["symbol"]), []).append(c)
    multi, bad = [], []
    for sym, cs in by.items():
        if len(cs) >= 2:
            multi.append(sym)
        for a, b in zip(cs, cs[1:]):
            want = a["limit"] * bms
            if b["start"] - a["start"] != want:
                bad.append((sym, a["start"], b["start"], want))
    return multi, bad


print("=== ① 非 5m 周期 seed 后 load(bar_ms=15m) 必须 OK ===")
tmp = Path(tempfile.mkdtemp(prefix="big_t1_"))
need15 = BC.window_need("15m", warmup_bars=0, bucket_4h=False)
fake = FakeUM()
p15 = tmp / "bars_cache_15m.parquet"
res = BC.seed(fake, ["AAA", "BBB"], path=p15, now_ms=NOW, days=10, need=need15,
              page_limit=100, time_limit_s=30)
chk("①a seed 自报周期", res["interval"], "15m")
chk("①b 请求周期全部 = 15m",
    sorted({c["interval"] for c in fake.calls}), ["15m"])
try:
    got = BC.load(p15, bar_ms=MS_15M)
    chk("①c load(bar_ms=15m) 不抛", "ok", "ok")
    t_ms = got["time"].astype("datetime64[ms]").astype("int64")
    chk("①d 落盘行全在 15m 栅格上", int(t_ms.mod(MS_15M).ne(0).sum()), 0)
    chk("①e 只有 15m 栅格该有的那 4 个相位",
        sorted({int(x) % 3_600_000 // MS_5M for x in (t_ms % 3_600_000)}), [0, 3, 6, 9])
except BC.BarsCacheError as e:
    chk(f"①c load(bar_ms=15m) 不抛（实际抛了：{str(e)[:120]}）", "raise", "ok")

print("=== ② 错栅格喂 merge 必须拒，且不动已有文件 ===")
before_rows = len(BC.load(p15, bar_ms=MS_15M))
before_bytes = p15.read_bytes()
bad5m = _frame([NOW - 40 * 60_000 + i * MS_5M for i in range(8)])   # 8 根 5m，全不在 15m 栅格
try:
    BC.merge(bad5m, path=p15, symbols=["AAA"], now_ms=NOW, need=need15)
    chk("②a 5m 行喂 15m 缓存 ⇒ 必须抛", "no-raise", "raise")
except BC.BarsCacheError as e:
    chk("②a 5m 行喂 15m 缓存 ⇒ 必须抛", "raise", "raise")
    chk_true("②b 报错点明栅格", "栅格" in str(e), f"（实际：{str(e)[:120]}）")
chk("②c 文件行数未变（拒写而非半写）", len(BC.load(p15, bar_ms=MS_15M)), before_rows)
chk("②d 文件字节未变", p15.read_bytes() == before_bytes, True)

print("=== ③ seed 的请求周期与**步进**都按本周期 ===")
multi15, bad15 = _page_deltas(fake.calls, MS_15M)
chk_true("③a 有 ≥2 页的多页标的", len(multi15) >= 1, f"（{multi15}）")
chk("③b 每页步进 = limit × 15m（不是 ×5m）", bad15, [])
chk("③c 每页 limit 生效", max(c["limit"] for c in fake.calls), 100)

print("=== ④ 5m 路径逐位不变（r1_b 在役口径）===")
tmp4 = Path(tempfile.mkdtemp(prefix="big_t4_"))
need5 = BC.window_need("5m")                       # 缺省 5m ⇒ 4h 桶判据
chk("④a need 是 5m/桶判据", (need5["bar_ms"], need5["bucket_4h"], need5["min_bars"]),
    (MS_5M, True, 2880))
fake5 = FakeUM()
p5 = tmp4 / "bars_cache.parquet"
res5 = BC.seed(fake5, ["AAA"], path=p5, now_ms=NOW, days=12, need=need5,
               page_limit=1000, time_limit_s=30)
chk("④b seed 周期 = 5m", res5["interval"], "5m")
chk("④c 请求周期全部 = 5m", sorted({c["interval"] for c in fake5.calls}), ["5m"])
multi5, bad5 = _page_deltas(fake5.calls, MS_5M)
chk_true("④d 5m 也是多页", len(multi5) >= 1, f"（{multi5}）")
chk("④e 5m 每页步进 = limit × 5m（在役行为不变）", bad5, [])
got5 = BC.load(p5, bar_ms=MS_5M)
# 与"直接按 5m 缺省归一"逐位一致 ⇒ 新增的 bar_ms 参数对 5m 是**恒等**操作
ref5 = BC._norm(got5.copy(), where="ref")                        # noqa: SLF001
same = (len(ref5) == len(got5)
        and ref5[list(BC.CACHE_COLUMNS)].equals(got5[list(BC.CACHE_COLUMNS)]))
chk("④f 5m 归一结果与缺省 bar_ms 逐位一致", same, True)
# merge 的 5m 行为：同样的增量再合一次 ⇒ 行数不变（幂等），值不变
n_before = len(got5)
BC.merge(got5.tail(200).copy(), path=p5, symbols=["AAA"], now_ms=NOW, need=need5)
got5b = BC.load(p5, bar_ms=MS_5M)
chk("④g 5m merge 幂等（行数不变）", len(got5b), n_before)
chk("④h 5m 收盘价逐位不变",
    got5b.sort_values(["ts_code", "time"])["close"].tolist(),
    got5.sort_values(["ts_code", "time"])["close"].tolist())

print()
print(f"=== {PASS} PASS / {FAIL} FAIL ===")
sys.exit(0 if FAIL == 0 else 1)
