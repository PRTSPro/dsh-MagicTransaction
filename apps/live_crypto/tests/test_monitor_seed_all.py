# -*- coding: utf-8 -*-
r"""test_monitor_seed_all.py —— **全池策略在实盘被当成一个标的** 的变红回归（2026-11-12）。

事故：仪表台「实盘·加密」连跑 58 轮 `SEEDING`，理由「需要 10 根/只，补前最小 0 根 →
补后最小 0 根」+「首个错误 ALL: UmApiError: -1121 BAD_SYMBOL」。三处根因：

① `intraday.load_spec()` 把 `crypto:ALL` 拆成 `["ALL"]`，实盘拿它去拉
   `/fapi/v1/klines` ⇒ BAD_SYMBOL（回测侧 `strategy/sources.py` 会从 `crypto.kline`
   当窗展开，实盘没有等价展开）；
② `monitor._short_symbols()` 只扫**缓存里已有的** symbol ⇒ 空缓存报「0 只不足」，
   却仍然把请求标的清单交给 seed；
③ `monitor._seeding_record()` 把任何非 ok 都写成 `SEEDING` ⇒ 结构性错误被伪装成
   「正在补历史，等下一轮」。

本文件是这三条的回归：每条都**能红**（见各用例 docstring 的"怎么让它红"）。

跑法（仓里没装 pytest，用内建自检）：

```bat
%PY% apps\live_crypto\tests\test_monitor_seed_all.py
```

⚠️ 全离线：T1/T7 在 `load_spec` 处就抛/返回，T6 用假 client，不碰网络、不碰生产缓存。
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd                                                      # noqa: E402

from apps.live_crypto import bars_cache as bc                            # noqa: E402
from apps.live_crypto import monitor                                    # noqa: E402
from apps.live_crypto.intraday import UnsupportedUniverse, load_spec     # noqa: E402

V3 = _REPO / "apps" / "strategy" / "examples" / "crypto" / "_retired" / "crypto_trend_daily_v3.py"
#: 2026-11-22：v3 已归档 —— 本条测的是 monitor 的「种子/窗口」逻辑，用哪份策略文件不重要，
#: 仍读归档副本（保证不改判据、不改被测实现）。
PASS = FAIL = 0


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _expect_raise(fn, *a, **kw) -> tuple[bool, BaseException | None]:
    try:
        fn(*a, **kw)
    except Exception as e:                                     # noqa: BLE001
        return True, e
    return False, None


def _mk_daily(sym: str, n: int, *, end_ms: int | None = None) -> pd.DataFrame:
    """合成 n 根**已收盘**日线（列口径 = `magic.klines_to_frame` 的 BAR_COLUMNS 子集）。"""
    now = int(end_ms if end_ms is not None else datetime.now(tz=timezone.utc).timestamp() * 1000)
    rows = []
    for i in range(n):
        t = now - (n - i) * bc.INTERVAL_MS["1d"]
        rows.append({"ts_code": sym,
                     "time": datetime.fromtimestamp(t / 1000, tz=timezone.utc).replace(tzinfo=None),
                     "open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i,
                     "close": 100.5 + i, "vol": 10.0, "amount": 1000.0 + i})
    return pd.DataFrame(rows)


class FakeSeedClient:
    """只实现 `seed()` 用到的 `_request`：好标的回页，坏标的抛 -1121。"""

    def __init__(self, good: str = "BTCUSDT", bad: str = "XXXFAKEUSDT", n: int = 12) -> None:
        self.good, self.bad, self.n = good, bad, n
        self.calls: list[tuple[str, tuple]] = []

    def _request(self, method: str, path: str, pairs=(), *, signed: bool = True,
                 weight=None, **kw):
        d = dict(pairs)
        sym = str(d.get("symbol"))
        self.calls.append((sym, tuple(sorted(d.items()))))
        if sym == self.bad:
            raise RuntimeError("UmApiError: GET /fapi/v1/klines: [-1121 BAD_SYMBOL] Invalid symbol.")
        now = int(datetime.now(tz=timezone.utc).timestamp() * 1000)
        step = bc.INTERVAL_MS["1d"]
        start = int(d.get("startTime") or (now - self.n * step))
        end = int(d.get("endTime") or now)
        rows = []
        t = start
        while t <= end and len(rows) < self.n:
            rows.append([t, 100.0, 101.0, 99.0, 100.5, 10.0, t + step - 1, 1000.0])
            t += step
        return rows


def _wild_v3(tmp: Path) -> Path:
    """把 v3 复制到临时目录，**删掉实盘 `live` 段** ⇒ 还原成纯 `crypto:ALL` 策略。

    2026-11-12 起 v3 本体带 `live.symbols`（老板拍板的显式清单）；T1/T7 测的是
    "没有显式清单时全池必须被拒绝"，所以不能直接拿 v3 本体当样本。
    """
    txt = V3.read_text(encoding="utf-8")
    start = txt.index("    # ★ 实盘监测专用标的清单")
    end = txt.index('    "universe": [UNIVERSE],', start)
    p = tmp / "crypto_trend_daily_v3_wild.py"
    p.write_text(txt[:start] + txt[end:], encoding="utf-8")
    return p


# ────────────────────────────── T1 全池被显式拒绝 ──────────────────────────────

def t1_load_spec_rejects_all() -> None:
    """T1：`crypto:ALL` 必须抛 `UNSUPPORTED_UNIVERSE`，不许再变成 `symbols=["ALL"]`。

    怎么变红：删掉 `load_spec()` 里的 wildcard 检查 ⇒ 返回 symbols=["ALL"]，断言全红。
    """
    with tempfile.TemporaryDirectory() as td:
        wild = _wild_v3(Path(td))
        ok, err = _expect_raise(load_spec, str(wild))
    _check("T1.1 load_spec(crypto:ALL) 抛异常", ok, f"实际返回：{err!r}")
    _check("T1.2 异常类型 = UnsupportedUniverse", isinstance(err, UnsupportedUniverse),
           f"{type(err).__name__}")
    _check("T1.3 code = UNSUPPORTED_UNIVERSE", getattr(err, "code", None) == "UNSUPPORTED_UNIVERSE",
           f"code={getattr(err, 'code', None)!r}")
    msg = str(err) if err else ""
    _check("T1.4 原话带 ALL（老板看得到是哪个声明坏了）", "ALL" in msg, msg[:200])
    _check("T1.5 不再把 ALL 当标的清单返回", "symbols" not in msg or "['ALL']" not in msg, msg[:200])


# ────────────────────────────── T2 缺口判据把"缺失标的"算进来 ──────────────────────────────

def t2_short_symbols_includes_missing() -> None:
    """T2：`_short_symbols()` 必须按**请求清单**判，不是只扫缓存已有的键。

    怎么变红：把 `symbols` 参数删掉、回到 `counts.items()` ⇒ 空缓存报 0 只不足；
    缓存只有 BTC 时又把 XXXFAKEUSDT 漏掉。
    """
    need = bc.need_for_live("1d")
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        req = ["BTCUSDT", "XXXFAKEUSDT"]
        short0 = monitor._short_symbols(bc.cache_path(st, "1d"), "1d", need, req)
        _check("T2.1 空缓存 ⇒ 两个标的都算不足", short0 == sorted(req), f"实际 {short0}")

        p = bc.cache_path(st, "1d")
        p.parent.mkdir(parents=True, exist_ok=True)
        _mk_daily("BTCUSDT", int(need["min_bars"])).to_parquet(p, index=False)
        short1 = monitor._short_symbols(p, "1d", need, req)
        _check("T2.2 BTC 够 10 根 ⇒ 只剩假标的不足", short1 == ["XXXFAKEUSDT"], f"实际 {short1}")
        _check("T2.3 不再只扫缓存已有的键", len(short1) == 1, f"counts={monitor._cache_counts(p, '1d')}")


# ────────────────────────────── T3 SEEDING vs SEED_FAILED ──────────────────────────────

def t3_seeding_vs_seed_failed() -> None:
    """T3：零进展（pages=0/bars=0/min_after=0）必须报 `SEED_FAILED`，有进展才是 `SEEDING`。

    怎么变红：把 `_seeding_record` 的 code 写死回 `'SEEDING'` ⇒ T3.2/T3.4 红。
    """
    base = {"interval": "1d", "need_bars": 10, "min_before": 0, "min_after": 0,
            "n_short_before": 2, "n_short_after": 2, "pages": 0, "bars": 0,
            "seconds": 1.0, "partial": False, "drop": {"dropped": 0, "rows": 0}}
    err = dict(base, errors={"ALL": "UmApiError: -1121 BAD_SYMBOL"})
    rec = monitor._seeding_record(engine="magic", strategy_path=V3, state_dir=Path("."), seed_info=err)
    _check("T3.1 零进展 ⇒ code=SEED_FAILED", rec.get("code") == "SEED_FAILED", f"{rec.get('code')}")
    _check("T3.2 reason 带首个错误原文", "首个错误 ALL" in rec.get("reason", ""), rec.get("reason", "")[:200])
    _check("T3.3 blocked 同码", (rec.get("blocked") or [{}])[0].get("code") == "SEED_FAILED",
           f"{rec.get('blocked')}")
    _check("T3.4 不再自称'正在自动补历史'", "正在自动补历史" not in rec.get("reason", ""),
           rec.get("reason", "")[:120])

    prog = dict(base, pages=2, bars=20, min_after=10)
    rec2 = monitor._seeding_record(engine="magic", strategy_path=V3, state_dir=Path("."), seed_info=prog)
    _check("T3.5 有进展 ⇒ code=SEEDING", rec2.get("code") == "SEEDING", f"{rec2.get('code')}")
    _check("T3.6 SEEDING reason 保留补历史语义", "正在自动补历史" in rec2.get("reason", ""),
           rec2.get("reason", "")[:120])


# ────────────────────────────── T4 空缓存不再踩 read_parquet ──────────────────────────────

def t4_drop_missing_path() -> None:
    """T4：缓存文件不存在 + short 非空时，`_drop_symbols` 必须无副作用返回，不能抛。

    怎么变红：删掉 `if not path.exists()` 守卫 ⇒ FileNotFoundError（修复 ② 前 short 恒空，
    这条路走不到；一旦把缺失标的算进 short 就必踩）。
    """
    with tempfile.TemporaryDirectory() as td:
        r = monitor._drop_symbols(Path(td) / "nope.parquet", ["BTCUSDT"])
    _check("T4.1 不存在的缓存 ⇒ dropped=0 不抛", r.get("dropped") == 0 and r.get("rows") == 0, f"{r}")


# ────────────────────────────── T5 空标的清单 fail-closed ──────────────────────────────

def t5_empty_symbols_fail_closed() -> None:
    """T5：`ensure_cache_ready(symbols=[])` 必须 ok=False + error，且不建网络客户端。

    怎么变红：把空清单当成"无需补"返回 ok=True（或直接调 seed）⇒ 断言红/挂起。
    """
    with tempfile.TemporaryDirectory() as td:
        r = monitor.ensure_cache_ready(interval="1d", symbols=[], state_dir=Path(td), env="testnet")
    _check("T5.1 ok=False", r.get("ok") is False, f"{r.get('ok')}")
    _check("T5.2 带 error 文案", "未解析出任何标的" in str(r.get("error") or ""), str(r.get("error"))[:120])
    _check("T5.3 needed=True（走失败分支，不是已就绪）", r.get("needed") is True, f"{r.get('needed')}")


# ────────────────────────────── T6 seed 逐标的隔离（C2 的离线版）──────────────────────────────

def t6_seed_per_symbol_isolation() -> None:
    """T6：1 好 + 1 假标的 ⇒ 好的落盘、假的进 errors、批次不失败（旧代码会整批抛）。

    怎么变红：把 `seed()` 里的 per-symbol `try/except` 去掉 ⇒ 这里抛 RuntimeError。
    """
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        p = bc.cache_path(st, "1d")
        c = FakeSeedClient()
        need = bc.need_for_live("1d")
        res = bc.seed(c, ["BTCUSDT", "XXXFAKEUSDT"], path=p, state_dir=st, interval="1d",
                      days=30, need=need, source="live", time_limit_s=20)
        _check("T6.1 批次不失败（函数正常返回）", isinstance(res, dict), f"{type(res)}")
        _check("T6.2 假标的进 errors", "XXXFAKEUSDT" in (res.get("errors") or {}),
               f"errors={res.get('errors')}")
        _check("T6.3 错误保留原文", "BAD_SYMBOL" in str((res.get("errors") or {}).get("XXXFAKEUSDT")),
               str((res.get("errors") or {}).get("XXXFAKEUSDT"))[:160])
        _check("T6.4 好标的真落盘", p.exists() and "BTCUSDT" in set(
            pd.read_parquet(p, columns=["ts_code"])["ts_code"]), f"path={p}")
        _check("T6.5 好标的行数 ≥ 10", int((pd.read_parquet(p, columns=['ts_code'])["ts_code"]
                                            == "BTCUSDT").sum()) >= 10, "")


# ────────────────────────────── T7 monitor 一轮的显式红灯（C1 的离线版）──────────────────────────────

def t7_run_round_unsupported() -> None:
    """T7：`monitor.run_round` 对 `crypto:ALL` ⇒ code=UNSUPPORTED_UNIVERSE、不跑引擎、不编 seed。

    怎么变红：把 run_round 的 `except` 改回只造 seed_info ⇒ code=SEEDING；
    或让 load_spec 不抛 ⇒ 会走子进程（离线环境直接红/超时）。
    """
    with tempfile.TemporaryDirectory() as td:
        wild = _wild_v3(Path(td))
        rec = monitor.run_round(engine="magic", strategy_path=wild, state_dir=Path(td),
                                engine_env="testnet", limit=1500, timeout_s=30)
    _check("T7.1 code=UNSUPPORTED_UNIVERSE", rec.get("code") == "UNSUPPORTED_UNIVERSE",
           f"{rec.get('code')}")
    _check("T7.2 不是 SEEDING", rec.get("code") != "SEEDING", f"{rec.get('code')}")
    _check("T7.3 computed=False", rec.get("computed") is False, f"{rec.get('computed')}")
    _check("T7.4 reason 带 ALL", "ALL" in rec.get("reason", ""), rec.get("reason", "")[:200])
    _check("T7.5 没有 seed 字段（根本没开始补）", "seed" not in rec, f"keys={sorted(rec)[:8]}")
    _check("T7.6 blocked 同码", (rec.get("blocked") or [{}])[0].get("code") == "UNSUPPORTED_UNIVERSE",
           f"{rec.get('blocked')}")


# ────────────────────────────── T8 monitor 预 seed 也只补可交易标的 ──────────────────────────────

def t8_seed_only_tradable() -> None:
    """T8：`ensure_cache_ready` 必须先按执行 env 过滤，秘密补不可交易标的会每轮被 magic 裁掉。

    事故（D1，2026-11-12）：monitor 每轮 seed 补 `ICPUSDT` 38,400 根，magic 的
    `_filter_tradable` 把它从 spec 剔除，`bars_cache.merge(symbols=...)` 又把缓存行裁掉
    ⇒ 下一轮又从 0 重拉。这里用假过滤固定住"只把可交易的交给 seed"。

    怎么变红：删掉 `ensure_cache_ready` 里的 `_tradable_symbols` 过滤（恢复直接 seed
    全部请求标的）⇒ T8.1/T8.2 红。
    """
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        calls: list[list[str]] = []

        def fake_seed(client, symbols, **kw):
            calls.append(list(symbols))
            return {"pages": 1, "bars": 1, "seconds": 0.1, "partial": False, "errors": {}}

        with mock.patch.object(monitor, "_tradable_symbols",
                               return_value=(["BTCUSDT"], ["ICPUSDT"], None)), \
             mock.patch("live_crypto.bars_cache.seed", side_effect=fake_seed):
            r = monitor.ensure_cache_ready(interval="1d", symbols=["BTCUSDT", "ICPUSDT"],
                                           state_dir=st, env="testnet", time_limit_s=20)
    _check("T8.1 seed 只收到可交易标的", calls == [["BTCUSDT"]], f"calls={calls}")
    _check("T8.2 不可交易标的单独记账", r.get("n_dropped") == 1
           and r.get("dropped_symbols") == ["ICPUSDT"], f"n_dropped={r.get('n_dropped')} "
           f"dropped={r.get('dropped_symbols')}")
    _check("T8.3 过滤后缺口按 1 只算（不是 2 只）", r.get("n_short_before") == 1,
           f"n_short_before={r.get('n_short_before')}")


# ────────────────────────────── T9 缓存已够时不再整段重拉 ──────────────────────────────

def t9_no_seed_when_tradable_cache_full() -> None:
    """T9：缓存里可交易标的已够、只剩不可交易标的时 ⇒ `needed=false`，seed 一次都不调。

    这正是 D1 修复后的目标态：`ICPUSDT` 不在可交易集 ⇒ 不再触发 38,400 根整段 seed。

    怎么变红：让 `_short_symbols` 仍按**原始**请求清单（含 ICPUSDT）判缺口 ⇒
    `needed=true` 且 seed 被调，T9.1/T9.4 红。
    """
    need = bc.need_for_live("1d")
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        p = bc.cache_path(st, "1d")
        p.parent.mkdir(parents=True, exist_ok=True)
        # 对齐 1d 栅格（00:00 UTC）——`stats()` 会拒绝任意时刻的日线（BarsCacheError）。
        end = datetime.now(tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        _mk_daily("BTCUSDT", int(need["min_bars"]),
                  end_ms=int(end.timestamp() * 1000)).to_parquet(p, index=False)
        with mock.patch.object(monitor, "_tradable_symbols",
                               return_value=(["BTCUSDT"], ["ICPUSDT"], None)), \
             mock.patch("live_crypto.bars_cache.seed") as m_seed:
            r = monitor.ensure_cache_ready(interval="1d", symbols=["BTCUSDT", "ICPUSDT"],
                                           state_dir=st, env="testnet", time_limit_s=20)
    _check("T9.1 可交易缓存已够 ⇒ needed=false", r.get("needed") is False, f"{r.get('needed')}")
    _check("T9.2 ok=true", r.get("ok") is True, f"{r.get('ok')}")
    _check("T9.3 n_dropped=1", r.get("n_dropped") == 1, f"{r.get('n_dropped')}")
    _check("T9.4 seed 没被调用（不再整段重拉）", not m_seed.called, f"calls={m_seed.call_args_list}")


def main() -> int:
    print(f"=== monitor 全池 seed 回归 · python {sys.version.split()[0]} · pandas {pd.__version__} ===")
    for fn in (t1_load_spec_rejects_all, t2_short_symbols_includes_missing,
               t3_seeding_vs_seed_failed, t4_drop_missing_path, t5_empty_symbols_fail_closed,
               t6_seed_per_symbol_isolation, t7_run_round_unsupported,
               t8_seed_only_tradable, t9_no_seed_when_tradable_cache_full):
        fn()
        print()
    print(f"=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
