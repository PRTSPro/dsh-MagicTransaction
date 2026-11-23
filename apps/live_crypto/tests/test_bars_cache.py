# -*- coding: utf-8 -*-
r"""test_bars_cache.py —— **实盘 bars 缓存**（缺陷单 DEF-20261027-14）的变红回归。

跑法（仓里**没装 pytest**，实测 `import pytest` → ModuleNotFoundError ⇒ 用内建自检）：

```bat
%PY% apps\live_crypto\tests\test_bars_cache.py
```

（同时写成 `test_*` 函数 + `assert` 形态：哪天装了 pytest，`python -m pytest` 也能直接收。）

## 判据取向（每条都能**变红**，不是打印 ✓ 的摆设）

| 用例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| T1 merge 去重 + 滚动裁剪 | `(ts_code,time)` 新覆盖旧；逐标的只留 `keep_days` 天 | 把 `keep="last"` 改 `"first"` ⇒ 旧值胜出；把裁剪删掉 ⇒ 条数不对 |
| T2 seed 分页拼装 | 假 client 每次回 1500/页；断言**页数/请求参数/首尾连续** | 把「下一页从 `max(openTime)+5m` 起步」写成按页序号算 ⇒ 拼出空洞；把 `limit` 写死 ⇒ 参数断言红 |
| T3 损坏缓存 fail-closed | 坏 parquet ⇒ `load/read_window` **抛** `BarsCacheError`；`stats` **不抛**但 `ok=False` | 把 `except` 改成返回空帧（静默降级）⇒ 红 |
| T4 **只有 21 桶 ⇒ 报不足** | 造 21 个 4h 桶的缓存（999 根/只）⇒ `read_window` 必须抛、`stats.ok=False` | 把 `MIN_BUCKETS_4H` 判据删掉 / 改成 `>= 20` ⇒ 红 |
| T5 健康缓存（≥60 桶）⇒ 绿 | 61 桶 + 当前 bar 已在缓存 ⇒ `stats.ok=True`（证明 T4 不是"永远红"） | 把 lag 判据写成 `lag < 0` ⇒ 红 |
| T6 水位落后 ⇒ 红 | 老 10 根 bar ⇒ `lag_bars=10` 且 `ok=False` | 去掉 lag 判据 ⇒ 红 |
| T7 契约形状 | `stats()` 恰好给出契约 6 个键（Lead 的 C9 按它写） | 改键名/漏键 ⇒ 红 |
| T8 重复 merge 幂等 | 同一批 bar merge 两次 ⇒ 行数不变（不是 append 成两倍） | 去掉去重 ⇒ 红 |

⚠️ T4 是这条缺陷的**核心负例**：缺陷单 §1 的实测就是 999 根 = 21 个桶 ⇒
`ma50b/amt60b` 拿不到 50/60 行。缓存形态下再出现 21 桶，必须**判红并拒绝出窗**。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd                                                    # noqa: E402

from apps.live_crypto import bars_cache as bc                           # noqa: E402

BAR_MS = bc.BAR_MS
BARS_PER_4H = bc.BARS_PER_4H          # 48
PASS = FAIL = 0


# ────────────────────────────── 造数据小工具 ──────────────────────────────

def _mk_bars(sym: str, start: datetime, n: int, *, price0: float = 100.0,
             step: float = 1.0) -> pd.DataFrame:
    """线性价格、步长 5m 的合成 bar 帧（列口径与 `magic.klines_to_frame` 完全一致）。"""
    rows = []
    for i in range(n):
        t = start + timedelta(milliseconds=i * BAR_MS)
        px = price0 + i * step
        rows.append({"ts_code": sym, "time": t, "open": px, "high": px + 0.5,
                     "low": px - 0.5, "close": px + 0.1, "vol": 10.0,
                     "amount": 1_000.0 + i})
    return pd.DataFrame(rows)


def _aligned_start(n_bars: int, *, end_ms: int) -> datetime:
    """让「最近 n_bars 根」正好占满整数个 4h 桶（从桶边界起步，便于算桶数）。"""
    t_end = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).replace(tzinfo=None)
    t_start = t_end - timedelta(milliseconds=(n_bars - 1) * BAR_MS)
    # 对齐到 4h 桶起点（向下取整）
    t_start = t_start.replace(minute=0, second=0, microsecond=0) \
                     .replace(hour=(t_start.hour // 4) * 4)
    return t_start


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _expect_raise(fn, *a, **kw) -> tuple[bool, str]:
    try:
        fn(*a, **kw)
        return False, "没有抛异常"
    except bc.BarsCacheError as e:
        return True, str(e)[:160]
    except Exception as e:                                  # noqa: BLE001
        return False, f"抛了非 BarsCacheError：{type(e).__name__}: {e}"


class FakeClient:
    """假币安客户端：按 `startTime/endTime/limit` 回**固定分页**，并记账每次请求参数。

    只实现 `_request` —— 契约就是"`seed` 只许走 `UmClient._request`"，
    这条假对象同时证明它没另写 HTTP 栈（多写一条通路这里就 KeyError/AttributeError）。
    """

    def __init__(self, *, page_limit: int, end_ms: int, first_ms: int, symbols: list[str]):
        self.page_limit = page_limit
        self.end_ms = end_ms
        self.first_ms = first_ms
        self.symbols = list(symbols)
        self.calls: list[dict] = []

    def _request(self, method, path, pairs=(), *, signed=True, weight=None, **kw):
        pairs = list(pairs)
        d = {k: v for k, v in pairs}
        self.calls.append({"method": method, "path": path, "pairs": d,
                           "signed": signed, "weight": weight, **kw})
        assert method == "GET" and path == "/fapi/v1/klines", (method, path)
        assert signed is False, "klines 是公开端点，不该走签名"
        sym = d["symbol"]
        a = int(d["startTime"])
        b = int(d["endTime"])
        lim = int(d["limit"])
        # 该标的在 [first_ms, end_ms] 范围内、从 a 起的连续 bar，最多 lim 根
        out = []
        t = max(a, self.first_ms)
        while t <= min(b, self.end_ms) and len(out) < lim:
            i = (t - self.first_ms) // BAR_MS
            px = 100.0 + (hash(sym) % 7) + i * 0.01
            out.append([t, px, px + 1, px - 1, px + 0.5, 10.0,
                        t + BAR_MS - 1, 1_000.0 + i])
            t += BAR_MS
        return out


# ────────────────────────────── T1：merge 去重 + 滚动裁剪 ──────────────────────────────

def test_merge_dedupe_and_trim() -> None:
    print("=== T1 merge：去重（新覆盖旧）+ 逐标的滚动裁剪 ===")
    now = int(datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "magic_work" / "bars_cache.parquet"
        start = _aligned_start(40 * 24 * 60, end_ms=bc.last_closed_open_ms(now))  # 40 天
        old = _mk_bars("BTCUSDT", start, 40 * 24 * 60)
        bc.merge(old, path=p, keep_days=21, now_ms=now)
        # ① 覆盖：同一 (ts_code,time) 的新价格必须胜出
        overwrite = old.iloc[[-1]].copy()
        overwrite["close"] = 12345.0
        bc.merge(overwrite, path=p, keep_days=21, now_ms=now)
        got = bc.load(p)
        last_close = float(got[got["time"] == old.iloc[-1]["time"]]["close"].iloc[0])
        _check("T1a 同 (ts_code,time) 新覆盖旧", abs(last_close - 12345.0) < 1e-9,
               f"实际 close={last_close}")
        # ② 裁剪：40 天的数据只留最近 21 天
        kept = len(got)
        want_max = 21 * 24 * 60 + 1          # 21 天 + 覆盖时那根（同一根，不增）
        _check("T1b 滚动裁剪到 21 天", kept <= want_max + 1,
               f"实际 {kept} 行 > 上限 {want_max + 1}")
        span_ms = int(bc._to_ms(got["time"]).max() - bc._to_ms(got["time"]).min())
        _check("T1c 保留跨度 ≤ 21 天", span_ms <= 21 * 86_400_000,
               f"实际 {span_ms / 86_400_000:.2f} 天")
        # ③ 幂等：同一批再 merge 一次，行数不变（不是 append 成两倍）
        n0 = len(got)
        bc.merge(old, path=p, keep_days=21, now_ms=now)
        _check("T1d 重复 merge 幂等", len(bc.load(p)) == n0,
               f"{n0} → {len(bc.load(p))}")


# ────────────────────────────── T2：seed 分页拼装（不联网） ──────────────────────────────

def test_seed_pagination() -> None:
    print("=== T2 seed：分页拼装（假 client，不联网）===")
    now = int(datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = bc.last_closed_open_ms(now)
    days = 21
    start_ms = end_ms - (days * bc.BARS_PER_DAY - 1) * BAR_MS
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "bars_cache.parquet"
        cli = FakeClient(page_limit=1500, end_ms=end_ms, first_ms=start_ms - 5_000 * BAR_MS,
                         symbols=["AAAUSDT"])
        res = bc.seed(cli, ["AAAUSDT"], path=p, days=days, now_ms=now, time_limit_s=None)
        # ① 页数：6048 根 / 1500 = 4.03 ⇒ 至少 5 页（多一页装尾巴也算合理）
        _check("T2a 分页页数 ≥ 5", res["pages"] >= 5, f"实际 {res['pages']} 页")
        _check("T2b 全部请求走 _request 且 signed=False",
               all(c["signed"] is False for c in cli.calls), "有用例不是公开请求")
        _check("T2c 每页 limit 用满 page_limit",
               all(int(c["pairs"]["limit"]) == 1500 for c in cli.calls), "有页 limit 不是 1500")
        _check("T2d 每页带 startTime+endTime+interval=5m",
               all(c["pairs"].get("interval") == "5m" and "startTime" in c["pairs"]
                   and "endTime" in c["pairs"] for c in cli.calls), "参数不齐")
        # ② 拼接连续性：相邻页 startTime == 上一页最大 openTime + 5m（不许有空洞/重叠）
        starts = [int(c["pairs"]["startTime"]) for c in cli.calls]
        _check("T2e 页首尾相接（无空洞）",
               all(starts[i] == starts[i - 1] + 1500 * BAR_MS for i in range(1, len(starts))),
               f"页起点 {starts[:6]}")
        # ③ 落盘的 bar 覆盖整个 21 天窗口且无重复
        df = bc.load(p)
        t_ms = bc._to_ms(df["time"])
        _check("T2f 落盘覆盖 [start,end]", int(t_ms.min()) <= start_ms + BAR_MS
               and int(t_ms.max()) == end_ms,
               f"实际 [{bc._iso(int(t_ms.min()))}, {bc._iso(int(t_ms.max()))}]")
        _check("T2g 无重复 (ts_code,time)",
               not bool(df.duplicated(subset=["ts_code", "time"]).any()), "有重复行")
        _check("T2h 21 天 = 6048 根", len(df) == days * bc.BARS_PER_DAY,
               f"实际 {len(df)} 根（期望 {days * bc.BARS_PER_DAY}）")
        # ④ 增量补：第二次 seed 只该补尾部 1 根（不是从头再拉 5 页）
        res2 = bc.seed(cli, ["AAAUSDT"], path=p, days=days, now_ms=now, time_limit_s=None)
        _check("T2i 二次 seed 只补尾部（页数 ≤1）", res2["pages"] <= 1,
               f"实际 {res2['pages']} 页")


# ────────────────────────────── T3：损坏缓存 fail-closed ──────────────────────────────

def test_corrupt_cache_fail_closed() -> None:
    print("=== T3 损坏缓存 ⇒ fail-closed ===")
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "bars_cache.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"NOT A PARQUET FILE \x00\x01\x02")
        ok, msg = _expect_raise(bc.load, p)
        _check("T3a load() 抛 BarsCacheError", ok, msg)
        ok, msg = _expect_raise(bc.read_window, p)
        _check("T3b read_window() 抛 BarsCacheError", ok, msg)
        # 观测接口不许崩（selfcheck C9 要拿它判红，不是拿它炸整轮体检）
        st = bc.stats(p)
        _check("T3c stats() 不抛且 ok=False", st["ok"] is False, f"ok={st['ok']}")
        _check("T3d stats() 的 detail 说清原因",
               any(k in st["detail"] for k in ("读不出", "不存在", "损坏")), st["detail"])
        # 列不符（有文件但口径不对）也必须红
        pd.DataFrame({"ts_code": ["X"], "time": [datetime(2026, 1, 1)],
                      "close": [1.0]}).to_parquet(p, index=False)
        ok, msg = _expect_raise(bc.load, p)
        _check("T3e 缺列 ⇒ 抛（不拿残缺帧凑）", ok, msg)
        # 缺文件同理
        ok, msg = _expect_raise(bc.load, Path(d) / "nope.parquet")
        _check("T3f 缺文件 ⇒ 抛", ok, msg)


# ────────────────────────────── T4：只有 21 桶 ⇒ 必须报不足 ──────────────────────────────

def test_21_buckets_insufficient() -> None:
    print("=== T4 **核心负例**：999 根 = 21 个 4h 桶 ⇒ 必须报不足（缺陷单 §1 的原始形态）===")
    now = int(datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = bc.last_closed_open_ms(now)
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "bars_cache.parquet"
        start = _aligned_start(21 * BARS_PER_4H, end_ms=end_ms)      # 21 桶 = 1008 根
        df = _mk_bars("BTCUSDT", start, 21 * BARS_PER_4H)
        bc.merge(df, path=p, keep_days=21, now_ms=now)
        st = bc.stats(p, now_ms=now)
        _check("T4a 21 桶 ⇒ stats.ok=False", st["ok"] is False, f"ok={st['ok']}")
        _check("T4b 21 桶如实报出（buckets_4h_min≈21）",
               abs(st["buckets_4h_min"] - 21) < 1e-6, f"实际 {st['buckets_4h_min']}")
        _check("T4c detail 点到判据（完整 4h 桶 / 60）",
               ("4h 桶" in st["detail"]) and ("60" in st["detail"]), st["detail"])
        ok, msg = _expect_raise(bc.read_window, p, min_buckets=bc.MIN_BUCKETS_4H, now_ms=now)
        _check("T4d read_window() 拒绝出窗（fail-closed）", ok, msg)
        _check("T4e 报错文案点明 60 桶需求", "60" in msg, msg)
        # 短窗对短窗：连"只问 20 桶"也得过 —— 证明拒绝的原因是**桶数**而不是别的
        w = bc.read_window(p, min_buckets=21, now_ms=now)
        _check("T4f 放宽到 21 桶即可出窗（原因=桶数）", len(w) == 21 * BARS_PER_4H,
               f"实际 {len(w)} 根")


# ────────────────────────────── T5/T6/T7：健康 / 滞后 / 契约形状 ──────────────────────────────

def test_healthy_and_lag_and_contract() -> None:
    print("=== T5 健康缓存（61 桶）⇒ 绿 / T6 水位落后 ⇒ 红 / T7 契约形状 ===")
    now = int(datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = bc.last_closed_open_ms(now)
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "bars_cache.parquet"
        start = _aligned_start(61 * BARS_PER_4H, end_ms=end_ms)
        bc.merge(_mk_bars("BTCUSDT", start, 61 * BARS_PER_4H), path=p,
                 keep_days=21, now_ms=now)
        st = bc.stats(p, now_ms=now)
        _check("T5a 61 桶 ⇒ ok=True", st["ok"] is True, f"ok={st['ok']} {st['detail']}")
        _check("T5b 61 桶计得准", abs(st["buckets_4h_min"] - 61) < 1e-6,
               f"实际 {st['buckets_4h_min']}")
        _check("T5c 新鲜 ⇒ lag_bars=0", st["lag_bars"] == 0, f"实际 {st['lag_bars']}")
        w = bc.read_window(p, now_ms=now)
        _check("T5d 健康缓存能出窗", len(w) == 61 * BARS_PER_4H, f"实际 {len(w)} 根")

        # T6：把缓存回退 10 根（模拟引擎停了 50 分钟）
        old_end = end_ms - 10 * BAR_MS
        st2 = bc.stats(p, now_ms=now + 10 * BAR_MS)
        _check("T6a 落后 10 根 ⇒ lag_bars=10", st2["lag_bars"] == 10, f"实际 {st2['lag_bars']}")
        _check("T6b 落后超限 ⇒ ok=False", st2["ok"] is False, f"ok={st2['ok']}")
        _check("T6c detail 点到「水位」", "水位" in st2["detail"], st2["detail"])

        # T7：契约形状（Lead 的 C9 照这个写）
        keys = set(st)
        want = {"ok", "symbols", "buckets_4h_median", "buckets_4h_min", "lag_bars", "detail"}
        # 2026-10-28 P2.5：契约键从"恰好 6 个"放宽成"6 个必须都在"（**只加不改**）。
        # C9 只 `.get()` 这 6 个 ⇒ 多出来的诊断键（criterion/need_bars/…）不会打断它；
        # 反向（改名/漏键）仍然判红 —— 这正是这条用例要保护的东西。
        _check("T7a stats 含全部 6 个契约键", want <= keys, f"缺 {sorted(want - keys)}")
        _check("T7a2 诊断键齐（criterion/need_bars/bars_min/interval）",
               {"criterion", "need_bars", "bars_min", "interval"} <= keys,
               f"实际 {sorted(keys)}")
        _check("T7b 类型对（bool/int/float/float/int/str）",
               isinstance(st["ok"], bool) and isinstance(st["symbols"], int)
               and isinstance(st["buckets_4h_median"], float)
               and isinstance(st["buckets_4h_min"], float)
               and isinstance(st["lag_bars"], int) and isinstance(st["detail"], str),
               {k: type(v).__name__ for k, v in st.items()})
        _check("T7c 无数据时 lag_bars 也判红",
               bc.stats(Path(d) / "nope.parquet")["lag_bars"] > bc.MAX_LAG_BARS,
               f"实际 {bc.stats(Path(d) / 'nope.parquet')['lag_bars']}")
        # T6 用到的 old_end 变量保持可见（避免 lint 误报未使用）
        assert old_end < end_ms


def test_multi_symbol_min() -> None:
    print("=== T8 多标的：短的那只决定 ok（不许用中位数掩盖）===")
    now = int(datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = bc.last_closed_open_ms(now)
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "bars_cache.parquet"
        full = _mk_bars("AAAUSDT", _aligned_start(70 * BARS_PER_4H, end_ms=end_ms),
                        70 * BARS_PER_4H)
        short = _mk_bars("BBBUSDT", _aligned_start(21 * BARS_PER_4H, end_ms=end_ms),
                         21 * BARS_PER_4H)
        bc.merge(pd.concat([full, short], ignore_index=True), path=p, keep_days=21, now_ms=now)
        st = bc.stats(p, now_ms=now)
        _check("T8a 两只标的都统计到", st["symbols"] == 2, f"实际 {st['symbols']}")
        _check("T8b buckets_4h_min 取最差那只（21）",
               abs(st["buckets_4h_min"] - 21) < 1e-6, f"实际 {st['buckets_4h_min']}")
        _check("T8c 有一只不达标 ⇒ ok=False", st["ok"] is False, f"ok={st['ok']}")
        ok, msg = _expect_raise(bc.read_window, p, symbols=["AAAUSDT", "BBBUSDT"], now_ms=now)
        _check("T8d 点名请求的标的里有不达标 ⇒ 拒绝出窗", ok, msg)
        w = bc.read_window(p, symbols=["AAAUSDT"], now_ms=now)
        _check("T8e 只请求健康那只 ⇒ 放行（不误伤）", len(w) == 70 * BARS_PER_4H,
               f"实际 {len(w)} 根")


# ────────────────────────────── T9：magic.run_round 端到端（假 client，不联网） ──────────────────────────────

class FakeEngineClient:
    """假 `UmClient`：只回**K 线 + 账户**，用来验证 `magic.run_round` 真的走缓存、且覆盖不足时 fail-closed。

    刻意只实现被调用到的几个方法 —— 多一条通路这里就 AttributeError，
    这样"`run_round` 没有偷偷绕开缓存/没有另写 HTTP"就是可断言的事实。
    """

    def __init__(self, *, now_ms: int, symbols: list[str], addr: float = 10_000.0):
        self.now_ms = now_ms
        self.symbols = list(symbols)
        self.eq = addr
        #: 与真 `UmClient` 同名的属性（2026-11-05 换源后 `run_round` 会把 base_url 记进轮明细
        #   —— fake 必须镜像真实接口，否则等于"假绿"）
        self.base_url = "https://testnet.binancefuture.com"
        self.has_credentials = True
        self.klines_calls: list[dict] = []
        #: True ⇒ **分页** klines（带 startTime，只有 `bars_cache.seed` 这么问）全部失败，
        #: 用来构造"缓存补不满"的冷启动场景；本轮 `fetch_bars`（无 startTime）不受影响。
        self.fail_paged = False
        #: True ⇒ **所有** klines 都失败（模拟行情全挂），用来验证"不许拿缓存里的过期 bar 出目标"
        self.fail_all = False

    # --- klines（`fetch_bars` 与 `bars_cache.seed` 共用这一个入口）---
    def income(self, **kw):                              # noqa: ARG002
        """资金费流水：本用例不关心，返回空。

        2026-11-15（REQ-20261115-05）起 `magic.run_round` **每轮慢路径都会调** `income`
        ⇒ fake 必须镜像这个入口，否则每轮都打一条 `资金费入账失败：AttributeError`
        （rc 仍是 0，但"假绿"的噪音会盖住真问题）。
        """
        return []

    def _request(self, method, path, pairs=(), *, signed=True, weight=None, **kw):
        # ⚠️ 这里**不**断言 signed：生产里 `intraday.fetch_bars` 拉 klines 用的是默认
        #    `signed=True`（带凭据签名），而 `bars_cache.seed` 显式 `signed=False` —— 两种都合法。
        assert method == "GET", method
        d = {k: v for k, v in pairs}
        if path == "/fapi/v2/account":
            return {"totalMarginBalance": str(self.eq), "totalWalletBalance": str(self.eq),
                    "availableBalance": str(self.eq), "totalUnrealizedProfit": "0",
                    "totalPositionInitialMargin": "0", "positions": []}
        if path == "/fapi/v2/positionRisk":
            return []
        if path == "/fapi/v1/userTrades":
            return []
        if path != "/fapi/v1/klines":
            raise AssertionError(f"FakeEngineClient 没实现 {path}")
        if self.fail_all:
            raise RuntimeError("模拟：klines 全挂（本轮没有任何行情）")
        sym = d["symbol"]
        lim = int(d["limit"])
        last = bc.last_closed_open_ms(self.now_ms)                   # 最后一根已收盘
        if "startTime" in d:
            if self.fail_paged:
                raise RuntimeError("模拟：分页 seed 失败（构造缓存补不满的冷启动）")
            a = int(d["startTime"])
            b = int(d.get("endTime") or last)
            t = a
            out = []
            while t <= min(b, last) and len(out) < lim:
                out.append(self._bar(sym, t))
                t += BAR_MS
            self.klines_calls.append({"sym": sym, "start": a, "end": b, "n": len(out)})
            return out
        # 无 startTime ⇒ "最近 lim 根"
        out = [self._bar(sym, last - (lim - 1 - k) * BAR_MS) for k in range(lim)]
        self.klines_calls.append({"sym": sym, "start": None, "end": last, "n": len(out)})
        return out

    @staticmethod
    def _bar(sym: str, t: int) -> list:
        i = (t // BAR_MS) % 1_000
        px = 100.0 + (abs(hash(sym)) % 5) + i * 0.02
        return [t, px, px + 1.0, px - 1.0, px + 0.3, 10.0, t + BAR_MS - 1, 1_000.0 + i]

    # --- 账户 ---
    def account(self):
        return self._request("GET", "/fapi/v2/account")

    def position_risk(self, symbol=None):
        return []

    def user_trades(self, *a, **kw):
        return []


def test_run_round_end_to_end() -> None:
    print("=== T9 magic.run_round 端到端：补不满 ⇒ 当轮不下单；补满 ⇒ 同一根 bar 立刻出窗（假 client）===")
    import apps.live_crypto.binance_um as bum
    import apps.live_crypto.magic as magic_mod

    now = int(datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    strat = _REPO / "apps" / "strategy" / "examples" / "crypto" / "magic" / "crypto_magic_r1_b.py"
    old_env = {k: os.environ.get(k) for k in ("ADATA_STATE_DIR", "ADATA_CRYPTO_EXEC")}
    real_client = bum.UmClient
    with tempfile.TemporaryDirectory() as d:
        try:
            os.environ["ADATA_STATE_DIR"] = d
            os.environ.pop("ADATA_CRYPTO_EXEC", None)          # exec_on=False ⇒ 引擎不下单
            fake = FakeEngineClient(now_ms=now, symbols=[])
            bum.UmClient = lambda *a, **kw: fake               # magic 内部临时 import 的正是它
            # ① 冷启动 + seed 失败：本轮只落 1000 根增量 ⇒ 21 桶 ⇒ **必须** fail-closed
            fake.fail_paged = True
            r1 = magic_mod.run_round(env="testnet", strategy_path=str(strat), limit=1000,
                                     now_ms=now)
            _check("T9a 补不满 ⇒ 本轮 skipped（不下单）", r1.get("skipped") is True,
                   f"skipped={r1.get('skipped')} reason={r1.get('reason')}")
            _check("T9b 补不满 ⇒ cache.ok=False", (r1.get("cache") or {}).get("ok") is False,
                   str(r1.get("cache")))
            _check("T9c 补不满 ⇒ 没有目标（不许拿短窗凑）", not (r1.get("targets") or {}),
                   str(r1.get("targets")))
            _check("T9d fail-closed 轮**不推进** bar 闸（同一根 bar 下一轮还能做）",
                   not (Path(d) / "magic_last_bar").exists(), "magic_last_bar 被写入了")
            # ② seed 恢复 ⇒ 同一根 bar 的这一轮自愈出窗（不需要等下一根 bar）
            fake.fail_paged = False
            r2 = magic_mod.run_round(env="testnet", strategy_path=str(strat), limit=1000,
                                     now_ms=now)
            _check("T9e 补满后本轮不再 skipped", not r2.get("skipped"),
                   f"reason={r2.get('reason')}")
            _check("T9f 补满后 cache.ok=True", (r2.get("cache") or {}).get("ok") is True,
                   str(r2.get("cache")))
            _check("T9g 窗口根数 ≥ 60 桶 × 48 根",
                   int((r2.get("cache") or {}).get("window_bars") or 0) >= 60 * BARS_PER_4H,
                   str((r2.get("cache") or {}).get("window_bars")))
            _check("T9h 完整 4h 桶 ≥ 60（buckets_4h_min）",
                   float((r2.get("cache") or {}).get("buckets_4h_min") or 0) >= 60,
                   str((r2.get("cache") or {}).get("buckets_4h_min")))
            seed_info = r2.get("cache_seed") or {}
            _check("T9i 本轮跑了种子且页数合理（40 只 × 5 页级）",
                   150 <= int(seed_info.get("pages") or 0) <= 260, f"pages={seed_info.get('pages')}")
            # ③ 明细留痕：每轮都要有 cache 字段，且第一轮是 false / 第二轮是 true
            log = Path(d) / "magic_rounds.jsonl"
            recs = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
            _check("T9j magic_rounds.jsonl 每轮都有 cache 字段",
                   bool(recs) and all("cache" in r for r in recs),
                   f"共 {len(recs)} 轮，缺 cache 的 {sum('cache' not in r for r in recs)} 条")
            _check("T9k 第一轮明细记的是 cache.ok=false",
                   recs[0].get("cache", {}).get("ok") is False, str(recs[0].get("cache")))
            _check("T9l 第二轮明细记的是 cache.ok=true",
                   recs[-1].get("cache", {}).get("ok") is True, str(recs[-1].get("cache")))
            # ④ 缓存**已经健康**，但本轮行情全挂 ⇒ 绝不能拿缓存里的旧 bar 出目标（新风险面）
            fake.fail_all = True
            now2 = now + 5 * 60_000                            # 推一根 bar（否则被幂等闸快路径跳过）
            fake.now_ms = now2
            r4 = magic_mod.run_round(env="testnet", strategy_path=str(strat), limit=1000,
                                     now_ms=now)
            _check("T9m 行情全挂 ⇒ 仍然 skipped（不拿过期 bar 出目标）",
                   r4.get("skipped") is True, f"skipped={r4.get('skipped')} reason={r4.get('reason')}")
            _check("T9n 行情全挂 ⇒ 没有目标", not (r4.get("targets") or {}), str(r4.get("targets")))
            _check("T9o 行情全挂 ⇒ 明细里 cache.ok=false",
                   (r4.get("cache") or {}).get("ok") is False, str(r4.get("cache")))
            fake.fail_all = False
            # ⑤ **入参 strategy_path=None**（= 生产形态：解析交给 指针/env 两层）——
            #    2026-10-28 线上（testnet）真的炸过：`targets_from_bars(..., str(None), ...)`
            #    ⇒ `BadArgs: 读取策略失败 None`，连续 20 分钟每轮 rc=1、preflight P3/P4/P8 BLOCKED。
            #    归因：调度器不再把 env 提升成 `--strategy` 后，入参第一次真的变成 None，
            #    而代码还在用**入参**而不是 `spec["path"]`。本用例就是它的变红回归。
            now3 = now + 10 * 60_000
            fake.now_ms = now3
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(strat)
            try:
                r5 = magic_mod.run_round(env="testnet", strategy_path=None, limit=1000,
                                         now_ms=now3)
            finally:
                os.environ.pop("ADATA_CRYPTO_STRATEGY_FILE", None)
            _check("T9p 入参 None（走 env 解析）⇒ 不炸、仍出目标",
                   not r5.get("skipped") and r5.get("strategy") == "crypto_magic_r1_b"
                   and "targets" in r5,
                   f"skipped={r5.get('skipped')} strategy={r5.get('strategy')} "
                   f"reason={r5.get('reason')}")
        finally:
            bum.UmClient = real_client
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


# ────────────────────────────── T10：窗口充分性**按周期**（2026-10-28 P2.5） ──────────────────────────────

def _mk_bars_iv(sym: str, start: datetime, n: int, *, bar_ms: int,
                price0: float = 100.0) -> pd.DataFrame:
    """按**任意周期**造合成 bar（`_mk_bars` 是 5m 专用，这里不复用它的步长）。"""
    rows = []
    for i in range(n):
        t = start + timedelta(milliseconds=i * bar_ms)
        px = price0 + i * 0.01
        rows.append({"ts_code": sym, "time": t, "open": px, "high": px + 0.5,
                     "low": px - 0.5, "close": px + 0.1, "vol": 10.0, "amount": 1_000.0 + i})
    return pd.DataFrame(rows)


def _iv_start(n_bars: int, bar_ms: int, *, end_ms: int) -> datetime:
    """最近 n_bars 根（按周期）的起点，对齐到周期栅格。"""
    t = (end_ms // bar_ms) * bar_ms - (n_bars - 1) * bar_ms
    return datetime.fromtimestamp(t / 1000, tz=timezone.utc).replace(tzinfo=None)


class FakeIvClient:
    """按**给定周期**回连续 bar 的假客户端（只实现 `_request`，与 `FakeClient` 同契约）。"""

    def __init__(self, *, bar_ms: int, end_ms: int, first_ms: int):
        self.bar_ms = int(bar_ms)
        self.end_ms = int(end_ms)
        self.first_ms = int(first_ms)
        self.calls: list[dict] = []

    def _request(self, method, path, pairs=(), *, signed=True, weight=None, **kw):
        d = {k: v for k, v in pairs}
        self.calls.append({"pairs": d, "path": path, "signed": signed})
        assert method == "GET" and path == "/fapi/v1/klines", (method, path)
        assert signed is False, "klines 是公开端点，不该走签名"
        a, b, lim = int(d["startTime"]), int(d["endTime"]), int(d["limit"])
        t, out = max(a, self.first_ms), []
        while t <= min(b, self.end_ms) and len(out) < lim:
            px = 100.0 + (t - self.first_ms) / self.bar_ms * 0.01
            out.append([t, px, px + 1, px - 1, px + 0.5, 10.0, t + self.bar_ms - 1, 1_000.0])
            t += self.bar_ms
        return out


def test_window_need_per_interval() -> None:
    print("=== T10 窗口充分性按周期：4h/1d 能过、短了必抛、5m 桶判据不变 ===")
    now = int(datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    # ── T10a：4h 原生序列 60 根 ⇒ 够（旧代码：桶数恒 0 ⇒ 抛/红）──
    with tempfile.TemporaryDirectory() as d:
        st_dir = Path(d)
        bms = bc.INTERVAL_MS["4h"]
        end4 = bc.last_closed_open_ms(now, bar_ms=bms)
        df = _mk_bars_iv("BTCUSDT", _iv_start(60, bms, end_ms=end4), 60, bar_ms=bms)
        stt = bc.merge(df, state_dir=st_dir, now_ms=now, interval="4h")
        _check("T10a 4h×60 根 ⇒ cache.ok=True（旧代码恒 False）", stt["ok"] is True,
               f"ok={stt['ok']} {stt['detail']}")
        _check("T10a2 判据是根数而非 4h 桶", stt["criterion"].startswith("bar 数"),
               stt["criterion"])
        _check("T10a3 落盘到 bars_cache_4h.parquet（不污染 5m）",
               stt["path"].endswith("bars_cache_4h.parquet")
               and not (st_dir / "magic_work" / "bars_cache.parquet").exists(), stt["path"])
        w = bc.read_window(state_dir=st_dir, now_ms=now, interval="4h")
        _check("T10a4 4h 出窗 60 根", len(w) == 60, f"实际 {len(w)}")
        # ── T10g：lag 按**本周期**算（落后 1 根 4h ⇒ lag=1，不是 48）──
        st_lag = bc.stats(state_dir=st_dir, now_ms=now + bms, interval="4h")
        _check("T10g 4h 落后 1 根 ⇒ lag_bars=1", st_lag["lag_bars"] == 1,
               f"实际 {st_lag['lag_bars']}")

    # ── T10b：4h 只给 30 根 ⇒ 必须抛（fail-closed，不许因"没有 4h 桶"就静默通过）──
    with tempfile.TemporaryDirectory() as d:
        st_dir = Path(d)
        end4 = bc.last_closed_open_ms(now, bar_ms=bms)
        bc.merge(_mk_bars_iv("BTCUSDT", _iv_start(30, bms, end_ms=end4), 30, bar_ms=bms),
                 state_dir=st_dir, now_ms=now, interval="4h")
        stt = bc.stats(state_dir=st_dir, now_ms=now, interval="4h")
        _check("T10b 4h×30 根 ⇒ ok=False", stt["ok"] is False, f"ok={stt['ok']}")
        _check("T10b2 detail 点明需 60 根", "60" in stt["detail"], stt["detail"])
        ok, msg = _expect_raise(bc.read_window, state_dir=st_dir, now_ms=now, interval="4h")
        _check("T10b3 read_window 拒绝出窗", ok, msg)

    # ── T10c：1d 原生序列 10 根够 / 9 根不够 ──
    with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
        bms_d = bc.INTERVAL_MS["1d"]
        endd = bc.last_closed_open_ms(now, bar_ms=bms_d)
        bc.merge(_mk_bars_iv("BTCUSDT", _iv_start(10, bms_d, end_ms=endd), 10, bar_ms=bms_d),
                 state_dir=Path(d1), now_ms=now, interval="1d")
        s10 = bc.stats(state_dir=Path(d1), now_ms=now, interval="1d")
        _check("T10c 1d×10 根 ⇒ ok=True", s10["ok"] is True, f"ok={s10['ok']} {s10['detail']}")
        _check("T10c2 1d 需求=10 根", s10["need_bars"] == 10, f"实际 {s10['need_bars']}")
        bc.merge(_mk_bars_iv("BTCUSDT", _iv_start(9, bms_d, end_ms=endd), 9, bar_ms=bms_d),
                 state_dir=Path(d2), now_ms=now, interval="1d")
        ok, msg = _expect_raise(bc.read_window, state_dir=Path(d2), now_ms=now, interval="1d")
        _check("T10c3 1d×9 根 ⇒ 拒绝出窗", ok, msg)

    # ── T10d：5m 桶判据**没有被削弱**（21 桶 999 根，桶判据红；换成根数判据也红）──
    with tempfile.TemporaryDirectory() as d:
        st_dir = Path(d)
        end5 = bc.last_closed_open_ms(now)
        bc.merge(_mk_bars("BTCUSDT", _aligned_start(21 * BARS_PER_4H, end_ms=end5),
                          21 * BARS_PER_4H), state_dir=st_dir, keep_days=21, now_ms=now)
        s_b = bc.stats(state_dir=st_dir, now_ms=now, interval="5m", bucket_4h=True)
        _check("T10d 5m+桶判据 ⇒ 红（原口径仍在）", s_b["ok"] is False, f"ok={s_b['ok']}")
        _check("T10d2 桶判据文案保留", "4h 桶" in s_b["criterion"], s_b["criterion"])
        s_c = bc.stats(state_dir=st_dir, now_ms=now, interval="5m", bucket_4h=False)
        _check("T10d3 5m+根数判据也红（999 < 2880，换判据不等于放过短窗）",
               s_c["ok"] is False and s_c["need_bars"] == 2880,
               f"ok={s_c['ok']} need={s_c['need_bars']}")

    # ── T10f：策略声明 warmup_bars 放大需求（100 根不够 200）──
    with tempfile.TemporaryDirectory() as d:
        st_dir = Path(d)
        end4 = bc.last_closed_open_ms(now, bar_ms=bms)
        bc.merge(_mk_bars_iv("BTCUSDT", _iv_start(100, bms, end_ms=end4), 100, bar_ms=bms),
                 state_dir=st_dir, now_ms=now, interval="4h", warmup_bars=200)
        s_w = bc.stats(state_dir=st_dir, now_ms=now, interval="4h", warmup_bars=200)
        _check("T10f 声明 200 根 ⇒ 100 根判红且 need=200",
               s_w["ok"] is False and s_w["need_bars"] == 200 and s_w["need_source"] == "declared",
               f"ok={s_w['ok']} need={s_w['need_bars']} src={s_w['need_source']}")

    # ── T10e：seed 按周期贯通（请求 interval/步长/落盘文件都对，且不写 5m 缓存）──
    with tempfile.TemporaryDirectory() as d:
        st_dir = Path(d)
        bms = bc.INTERVAL_MS["4h"]
        end4 = bc.last_closed_open_ms(now, bar_ms=bms)
        first4 = end4 - (60 - 1) * bms
        cli = FakeIvClient(bar_ms=bms, end_ms=end4, first_ms=first4 - 10 * bms)
        res = bc.seed(cli, ["BTCUSDT"], state_dir=st_dir, now_ms=now, interval="4h",
                      days=10, time_limit_s=None)
        _check("T10e seed 请求的 interval=4h",
               all(c["pairs"].get("interval") == "4h" for c in cli.calls) and cli.calls,
               str(cli.calls[:1]))
        _check("T10e2 seed 落盘到 4h 缓存文件",
               res["path"].endswith("bars_cache_4h.parquet")
               and (st_dir / "magic_work" / "bars_cache_4h.parquet").exists()
               and not (st_dir / "magic_work" / "bars_cache.parquet").exists(), res["path"])
        got = pd.read_parquet(st_dir / "magic_work" / "bars_cache_4h.parquet")
        gaps = sorted(set(pd.to_datetime(got["time"]).diff().dropna().unique()))
        _check("T10e3 4h 序列等距（无 5m 步长混入）",
               all(g == pd.Timedelta(hours=4) for g in gaps) and len(got) >= 60,
               f"间隔 {gaps[:3]} 行数 {len(got)}")
        _check("T10e4 seed 后统计 ok=True", (res.get("stats") or {}).get("ok") is True,
               str((res.get("stats") or {}).get("detail"))[:120])


# ────────────────────────────── pytest 兼容 + 内建自检 ──────────────────────────────

_TESTS = [
    ("T1", test_merge_dedupe_and_trim),
    ("T2", test_seed_pagination),
    ("T3", test_corrupt_cache_fail_closed),
    ("T4", test_21_buckets_insufficient),
    ("T5", test_healthy_and_lag_and_contract),
    ("T8", test_multi_symbol_min),
    ("T10", test_window_need_per_interval),
    ("T9", test_run_round_end_to_end),
]


def main() -> int:
    print(f"=== bars_cache 回归 · python {sys.version.split()[0]} · pandas {pd.__version__} ===")
    print(f"=== 判据：≥60 个完整 4h 桶且水位落后 ≤{bc.MAX_LAG_BARS} 根 ===\n")
    for _, fn in _TESTS:
        fn()
        print()
    print(f"=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
