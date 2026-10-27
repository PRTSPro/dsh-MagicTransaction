# -*- coding: utf-8 -*-
r"""test_liquidity.py —— 流动性白名单口径 + selfcheck C8/C9 的**变红验证**（2026-10-27）。

跑法：`%PY% apps\live_crypto\tests\test_liquidity.py`

## 为什么要这份测试（DEF-20261027-13 / -14）

- **白名单**：2026-10-27 老板拍板改口径（绝对下限 + live 真量）。这条改的是**生产风控**，
  必须有能证伪的用例：① 下限生效（低于下限的必须被挡）；② 取不到量时**回退链**不许静默变宽；
  ③ 完全取不到 ⇒ **空集（fail-closed）**，不是"全放行"。
- **C8/C9**：两条新判据必须能单独变红，否则就是"永远 ✓"的摆设
  （C8 = 持仓掉出白名单 ⇒ 平仓会被拒；C9 = bars 缓存不够 60 个 4h 桶 ⇒ 策略口径失真）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import duckdb  # noqa: E402

from apps.live_crypto import bars_cache as BC  # noqa: E402
from apps.live_crypto import selfcheck as SC  # noqa: E402
from apps.live_crypto import tick as T  # noqa: E402
from apps.live_crypto.risk import RiskLimits  # noqa: E402

PASS = FAIL = 0
BAR_MS = 300_000


def check_(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


class _Env:
    """临时改环境变量（退出时还原），避免测试之间互相污染。"""

    def __init__(self, **kv):
        self.kv = kv
        self.old: dict[str, str | None] = {}

    def __enter__(self):
        for k, v in self.kv.items():
            self.old[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        return self

    def __exit__(self, *exc):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


def _limits():
    """intraday 档（与服务器同款：max_notional=10000 / top_n=40）。"""
    return RiskLimits.intraday_testnet()


# ─────────────────────────── L1~L3 纯函数 ───────────────────────────

def t_pure():
    print("=== L1~L3 纯函数（下限筛选 / 旧口径 top_n）===")
    vols = {"BTCUSDT": 8.7e9, "GMTUSDT": 1.2e6, "DEADUSDT": 100.0,
            "BTCUSDC": 9e9, "BADUSDT": "oops"}
    got = T.filter_by_floor(vols, 45_000)
    check_("L1 下限 45000：只留 ≥ 下限的 USDT 永续", got == {"BTCUSDT", "GMTUSDT"}, str(got))
    check_("L2 低于下限的死标的被挡", "DEADUSDT" not in got)
    check_("L2 非 USDT 交易对被挡", "BTCUSDC" not in got)
    check_("L2 脏值不炸且被跳过", "BADUSDT" not in got)
    check_("L2 空输入 ⇒ 空集（不是全放行）", T.filter_by_floor({}, 1) == frozenset())
    top = T.pick_top_n({"AUSDT": 3, "BUSDT": 5, "CUSDT": 1, "NOPE": 99}, 2)
    check_("L3 旧口径按量降序取前 n（且只要 USDT）", top == {"BUSDT", "AUSDT"}, str(top))


# ─────────────────────────── L4~L5 口径解析 ───────────────────────────

def t_rule():
    print("\n=== L4~L5 口径解析（liq_rule）===")
    lim = _limits()
    with _Env(ADATA_LIQUIDITY_RULE=None, ADATA_LIQUIDITY_FLOOR_MULT=None,
              ADATA_LIQUIDITY_ORDER_NOTIONAL=None, ADATA_LIQUIDITY_FLOOR_USDT=None,
              ADATA_LIQUIDITY_SOURCE=None):
        cfg = T.liq_rule(lim)
        check_("L4 缺省口径 = min_quote_volume", cfg["rule"] == "min_quote_volume", cfg["rule"])
        check_("L4 缺省下限 = 20 × 2250 = 45000", abs(cfg["floor"] - 45000.0) < 1e-6, str(cfg["floor"]))
        check_("L4 缺省量能来源 = live 公开端点", cfg["source"] == "live", cfg["source"])
    with _Env(ADATA_LIQUIDITY_RULE="top_n", ADATA_LIQUIDITY_SOURCE=None):
        cfg = T.liq_rule(lim)
        check_("L5 回切旧口径 top_n ⇒ 量能默认走交易环境", cfg["rule"] == "top_n" and cfg["source"] == "env",
               f"{cfg['rule']}/{cfg['source']}")
    with _Env(ADATA_LIQUIDITY_FLOOR_MULT="50", ADATA_LIQUIDITY_ORDER_NOTIONAL="1000"):
        check_("L5 倍率口径可调（50 × 1000）", abs(T.liq_rule(lim)["floor"] - 50000.0) < 1e-6)
    with _Env(ADATA_LIQUIDITY_FLOOR_USDT="123456"):
        check_("L5 绝对值口径优先", abs(T.liq_rule(lim)["floor"] - 123456.0) < 1e-6)
    with _Env(ADATA_LIQUIDITY_FLOOR_MULT="oops", ADATA_LIQUIDITY_FLOOR_USDT="0"):
        check_("L5 非法值 ⇒ 回到缺省（不静默放宽）", abs(T.liq_rule(lim)["floor"] - 45000.0) < 1e-6)
    with _Env(ADATA_LIQUIDITY_RULE="whatever"):
        check_("L5 未知口径 ⇒ 回落到缺省", T.liq_rule(lim)["rule"] == "min_quote_volume")


# ─────────────────────────── L6~L9 回退链 ───────────────────────────

class _FakeClient:
    """假客户端：`_request` 直接抛（模拟取量失败）。"""

    env = "testnet"

    def _request(self, *a, **kw):        # noqa: D401, ANN001
        raise RuntimeError("network down")


def t_whitelist_chain():
    print("\n=== L6~L9 白名单回退链（live → 缓存 → 空集）===")
    lim = _limits()
    tmp = Path(tempfile.mkdtemp(prefix="liq_"))
    real_qv = T.quote_volumes
    try:
        # L6 新鲜缓存 ⇒ 不联网
        T.quote_volumes = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不该联网"))
        T._write_json_atomic(tmp / T.LIQ_VOL_CACHE_FILE,
                             {"ts_epoch": time.time(), "source": "live",
                              "volumes": {"BTCUSDT": 8.7e9, "GMTUSDT": 1.2e6, "DEADUSDT": 100.0}})
        with _Env(ADATA_LIQUIDITY_TTL_S="3600", ADATA_LIQUIDITY_FLOOR_USDT=None,
                  ADATA_LIQUIDITY_FLOOR_MULT=None, ADATA_LIQUIDITY_ORDER_NOTIONAL=None):
            allowed = T.liquidity_whitelist(_FakeClient(), lim, state=tmp)
        check_("L6 新鲜缓存命中 ⇒ 不联网，且下限照样生效",
              allowed == {"BTCUSDT", "GMTUSDT"}, str(allowed))
        liq = json.loads((tmp / T.LIQ_STATE_FILE).read_text(encoding="utf-8"))
        check_("L9 每轮落盘 liquidity.json（含 allowed / floor / source）",
              set(liq["allowed"]) == {"BTCUSDT", "GMTUSDT"} and abs(liq["floor"] - 45000) < 1e-6
              and liq["source"].startswith("cache"), json.dumps(liq, ensure_ascii=False)[:120])

        # L7 取量失败 + 过期但未超 stale_max 的缓存 ⇒ 回退（且标注 fail）
        T.quote_volumes = lambda *a, **kw: {}
        T._write_json_atomic(tmp / T.LIQ_VOL_CACHE_FILE,
                             {"ts_epoch": time.time() - 5 * 3600, "source": "live",
                              "volumes": {"BTCUSDT": 8.7e9}})
        with _Env(ADATA_LIQUIDITY_TTL_S="3600", ADATA_LIQUIDITY_STALE_MAX_S="21600"):
            allowed = T.liquidity_whitelist(_FakeClient(), lim, state=tmp)
        liq = json.loads((tmp / T.LIQ_STATE_FILE).read_text(encoding="utf-8"))
        check_("L7 取量失败 ⇒ 回退 ≤6h 旧缓存（不放宽下限）",
              allowed == {"BTCUSDT"} and liq["fail"], str(liq.get("fail")))

        # L7b 缓存超过 stale_max（7h > 6h）⇒ 不许再用，退回空集
        T._write_json_atomic(tmp / T.LIQ_VOL_CACHE_FILE,
                             {"ts_epoch": time.time() - 7 * 3600, "source": "live",
                              "volumes": {"BTCUSDT": 8.7e9}})
        with _Env(ADATA_LIQUIDITY_TTL_S="3600", ADATA_LIQUIDITY_STALE_MAX_S="21600"):
            allowed = T.liquidity_whitelist(_FakeClient(), lim, state=tmp)
        check_("L7b 缓存超过 stale_max（7h）⇒ 空集（不许拿过期量放行）", allowed == frozenset(),
              str(allowed))

        # L8 取量失败 + 无缓存 ⇒ 空集（fail-closed）
        tmp2 = Path(tempfile.mkdtemp(prefix="liq2_"))
        T.quote_volumes = lambda *a, **kw: {}
        allowed = T.liquidity_whitelist(_FakeClient(), lim, state=tmp2)
        liq2 = json.loads((tmp2 / T.LIQ_STATE_FILE).read_text(encoding="utf-8"))
        check_("L8 完全取不到 ⇒ 空集（全部拒单，fail-closed）", allowed == frozenset(), str(allowed))
        check_("L8 落盘写明 fail 原因（可追溯）", bool(liq2.get("fail")), json.dumps(liq2, ensure_ascii=False)[:120])

        # L9b 真量可用 ⇒ allowed 按真量算，且写卷缓存供下一轮用
        T.quote_volumes = lambda *a, **kw: {"BTCUSDT": 8.7e9, "SOLUSDT": 1.1e9, "TINYUSDT": 10.0}
        tmp3 = Path(tempfile.mkdtemp(prefix="liq3_"))
        allowed = T.liquidity_whitelist(_FakeClient(), lim, state=tmp3)
        check_("L9b 真量达标的两只进白名单、10 USDT 的死标的不进",
              allowed == {"BTCUSDT", "SOLUSDT"}, str(allowed))
        check_("L9b 量缓存已落盘（下轮可复用）", (tmp3 / T.LIQ_VOL_CACHE_FILE).exists())
    finally:
        T.quote_volumes = real_qv


# ─────────────────────────── L10~L12 C8 ───────────────────────────

def _mk_ledger(tmp: Path, positions: list[tuple[str, float]], ts: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(tmp / "ledger.duckdb"))
    con.execute("CREATE TABLE positions (ts TIMESTAMP, symbol VARCHAR, amt DOUBLE, "
                "entry_price DOUBLE, mark_price DOUBLE, unrealized DOUBLE, "
                "leverage DOUBLE, margin DOUBLE)")
    for sym, amt in positions:
        con.execute("INSERT INTO positions VALUES (?,?,?,?,?,?,?,?)",
                    [ts, sym, amt, 0, 0, 0, 2, 0])
    return con


def t_c8():
    print("\n=== L10~L12 C8：持仓在白名单外（只报不拦）===")
    tmp = Path(tempfile.mkdtemp(prefix="c8_"))
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    con = _mk_ledger(tmp, [("BTCUSDT", 0.01), ("GMTUSDT", 100.0)], ts)
    try:
        # ① 白名单文件缺失 ⇒ 红（判据缺失不许静默放过）
        ok, det = SC._check_position_in_whitelist(con, tmp)
        check_("L10 缺 liquidity.json ⇒ 红（无法判定不许放过）", not ok and "读不到" in det, det)

        # ② 全在白名单 ⇒ 绿
        T._write_json_atomic(tmp / T.LIQ_STATE_FILE,
                             {"allowed": ["BTCUSDT", "GMTUSDT", "SOLUSDT"],
                              "source": "live", "floor": 45000.0})
        ok, det = SC._check_position_in_whitelist(con, tmp)
        check_("L11 持仓均在白名单 ⇒ 绿", ok, det)

        # ③ 有持仓掉出白名单 ⇒ 红且点名（会被 R_SYMBOL 拒 ⇒ 平不掉）
        T._write_json_atomic(tmp / T.LIQ_STATE_FILE,
                             {"allowed": ["BTCUSDT"], "source": "live", "floor": 45000.0})
        ok, det = SC._check_position_in_whitelist(con, tmp)
        check_("L12 有持仓掉出白名单 ⇒ 红并点名", (not ok) and "GMTUSDT" in det, det)

        # ④ 快照只写"有仓时"⇒ 旧快照不许当成当前持仓（部署后实测到的假阳性）
        con.close()
        tmp2 = Path(tempfile.mkdtemp(prefix="c8b_"))
        old_ts = time.strftime("%Y-%m-%dT%H:%M:%S",
                               time.localtime(time.time() - 40 * 3600))
        con2 = _mk_ledger(tmp2, [("GMTUSDT", 100.0)], old_ts)
        try:
            T._write_json_atomic(tmp2 / T.LIQ_STATE_FILE,
                                 {"allowed": ["BTCUSDT"], "source": "live", "floor": 45000.0})
            ok, det = SC._check_position_in_whitelist(con2, tmp2)
            check_("L12b 40 小时前的旧快照 ⇒ 视为无仓（不拿历史持仓报红）",
                   ok and "无持仓快照" in det, det)
        finally:
            con2.close()
    finally:
        con.close()


# ─────────────────────────── L13~L14 C9 ───────────────────────────

def _mk_bars(buckets: int, bars_per_bucket: int = 48, symbols=("BTCUSDT", "SOLUSDT")):
    import pandas as pd

    now = int(time.time() * 1000)
    last_open = BC.last_closed_open_ms(now)
    n = buckets * bars_per_bucket
    recs = []
    for sym in symbols:
        for i in range(n):
            ms = last_open - (n - 1 - i) * BAR_MS
            recs.append({"ts_code": sym,
                         "time": pd.Timestamp(ms, unit="ms"),
                         "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                         "vol": 1.0, "amount": 1.0})
    return pd.DataFrame(recs), now


def t_c9():
    print("\n=== L13~L14 C9：bars 缓存覆盖（≥60 个 4h 桶）===")
    tmp = Path(tempfile.mkdtemp(prefix="c9_"))
    ok, det = SC._check_bars_cache(tmp)
    check_("L13 没有缓存 ⇒ 红（magic 在跑却没有窗口 = 不许放过）", not ok and "60" in det, det)

    df, now = _mk_bars(61)
    p = BC.cache_path(tmp)
    BC.merge(df, path=p, symbols=["BTCUSDT", "SOLUSDT"], now_ms=now)
    st = BC.stats(p, now_ms=now)
    check_("L14 61 个完整桶 ⇒ ok（≥60）", bool(st["ok"]) and st["buckets_4h_min"] >= 60,
          json.dumps({k: st[k] for k in ("ok", "buckets_4h_min", "lag_bars")}))
    ok, det = SC._check_bars_cache(tmp)
    check_("L14 selfcheck C9 读到同一份缓存 ⇒ 绿", ok, det)

    # 负例：只有 21 个桶（= 旧 limit=1000 的形态）⇒ 红
    tmp2 = Path(tempfile.mkdtemp(prefix="c9b_"))
    df2, now2 = _mk_bars(21)
    BC.merge(df2, path=BC.cache_path(tmp2), symbols=["BTCUSDT", "SOLUSDT"], now_ms=now2)
    ok, det = SC._check_bars_cache(tmp2)
    check_("L14b 21 个桶（旧 limit=1000 形态）⇒ 红且说明桶不足", (not ok) and "桶" in det, det)


def main() -> int:
    print("=== 流动性白名单口径 + selfcheck C8/C9 自测 ===")
    t_pure()
    t_rule()
    t_whitelist_chain()
    t_c8()
    t_c9()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
