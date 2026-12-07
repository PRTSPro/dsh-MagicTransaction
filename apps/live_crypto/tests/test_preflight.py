# -*- coding: utf-8 -*-
r"""test_preflight.py —— `preflight`（「现在能不能跑」的唯一答案）的回归。

跑法：`%PY% apps\live_crypto\tests\test_preflight.py`

## 判据取向

`preflight` 的价值全在**三态语义**上：`unknown` 不许冒充 `tradable`
（那是本仓反复踩的"不适用=绿"）。所以每条用例都钉一个**状态迁移**：

| 用例 | 造的状态 | 要求 |
|:--|:--|:--|
| A | 齐全且新鲜 | `tradable`（rc=0） |
| B | bar 闸落后 / 对账停更 / EXEC 关 | 各自 `blocked` 且**点名** |
| C | 判不了的项 | `unknown`；`--strict` 时升级为 `blocked` |
| D | 策略路径与引擎同源 | `ADATA_CRYPTO_STRATEGY_FILE` 生效（否则报错策略名） |
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import preflight as P  # noqa: E402

PASS = FAIL = 0
BAR = 300_000


def chk(name: str, got, want) -> None:
    global PASS, FAIL
    if got == want:
        PASS += 1
    else:
        FAIL += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def mkstate(d: Path, *, bar_lag_bars: int = 0, rec_age_s: float = 0.0,
            zero: bool = True, rec: bool = True, rounds_age_s: float = 0.0,
            rounds_failed: int = 0, rounds: int = 3,
            rounds_cache_ok: bool = True) -> Path:
    """造一个"看起来正常"的状态目录（含**轮次账本**，2026-10-28 新增 P8 需要它）。"""
    import time as _t

    now = int(time.time() * 1000)
    if bar_lag_bars is not None:
        (d / "magic_last_bar").write_text(str(now - bar_lag_bars * BAR), encoding="utf-8")
    if rounds:
        base = _t.time() - rounds_age_s   # 秒（不是 ms）
        with (d / "magic_rounds.jsonl").open("w", encoding="utf-8") as fh:
            for i in range(rounds):
                fh.write(json.dumps({
                    "ts": _t.strftime("%Y-%m-%dT%H:%M:%S", _t.localtime(base - i * 300)),
                    "bar": "2026-10-27T23:30:00", "failed": (rounds_failed if i == 0 else 0),
                    "placed": 0, "rejected": 0,
                    "cache": {"ok": rounds_cache_ok}}) + "\n")
    if rec:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S",
                           time.localtime(time.time() - rec_age_s))
        (d / "reconcile.json").write_text(json.dumps(
            {"zero_anomaly": zero, "verdict": "ZERO_ANOMALY" if zero else "ANOMALIES_FOUND",
             "n_anomalies": 0 if zero else 2, "ts": ts}), encoding="utf-8")
    # 2026-11-02 P4：保证金模式快照（`execute` 每轮回读后落盘）—— 缺它 ⇒ P11 = unknown，
    # 而 unknown 会把 verdict 压成 unknown。正常状态目录里必须有这份（真实运行每轮都写）。
    (d / "margin_mode.json").write_text(json.dumps({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ts_ms": now,
        "mode_by_symbol": {"BTCUSDT": "isolated", "ETHUSDT": "isolated"},
        "bad": [], "isolated_all": True}), encoding="utf-8")
    return d


def ids(res) -> dict:
    return {c["id"]: c for c in res["checks"]}


def test_tradable():
    print("=== A 齐全且新鲜 ⇒ tradable ===")
    # 🔴 P5（池数据）在**没有 lake 的环境**（容器/干净克隆）里恒为 unknown ⇒ 会把结论压成
    #    unknown。本用例验的是"状态机"，不该依赖宿主有没有数据湖 —— 2026-10-28 在镜像里
    #    跑出 16/1 红，就是这条没桩住（宿主绿、容器红）。
    orig_p5, orig_p7 = P.check_pool_data, P.check_strategy_vs_limits
    P.check_pool_data = lambda now_ms: P._ok("P5 池数据", "桩：100%")
    # P7 也桩：它读**真实策略文件 + 真实限额**，而本组验的是状态机
    # （2026-10-28：真跑 P7 会把 A4 压成 blocked —— 那个 blocked 是真的，但不属于本组）
    P.check_strategy_vs_limits = lambda: P._ok("P7 权重自洽", "桩：自洽")
    with tempfile.TemporaryDirectory() as d:
        st = mkstate(Path(d))
        os.environ["ADATA_CRYPTO_EXEC"] = "on"
        os.environ["ADATA_RISK_PROFILE"] = "conservative"
        os.environ["BINANCE_ENV"] = "testnet"
        try:
            res = P.preflight(state=st)
        finally:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        P.check_pool_data, P.check_strategy_vs_limits = orig_p5, orig_p7
        m = ids(res)
        chk("A1 P1 风控档 ok", m["P1 风控档"]["state"], "ok")
        chk("A2 P3 bar 闸 ok", m["P3 bar 闸"]["state"], "ok")
        chk("A3 P4 对账 ok", m["P4 对账"]["state"], "ok")
        chk("A4 结论 tradable", res["verdict"], "tradable")


def test_blockers():
    print("=== B 各类阻塞必须被点名 ===")
    os.environ["ADATA_RISK_PROFILE"] = "intraday"
    os.environ["BINANCE_ENV"] = "live"
    try:
        res = P.preflight(state=Path(tempfile.mkdtemp()), now_ms=int(time.time() * 1000))
        chk("B1 intraday 档 + live ⇒ P1 阻塞", ids(res)["P1 风控档"]["state"], "blocked")
        chk("B2 结论 blocked", res["verdict"], "blocked")
    finally:
        os.environ["ADATA_RISK_PROFILE"] = "conservative"
        os.environ["BINANCE_ENV"] = "testnet"

    with tempfile.TemporaryDirectory() as d:
        st = mkstate(Path(d), bar_lag_bars=10)          # 落后 10 根
        os.environ["ADATA_CRYPTO_EXEC"] = "on"
        try:
            res = P.preflight(state=st)
        finally:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        chk("B3 bar 落后 10 根 ⇒ P3 阻塞", ids(res)["P3 bar 闸"]["state"], "blocked")

    with tempfile.TemporaryDirectory() as d:
        st = mkstate(Path(d), rec_age_s=3 * 3600)       # 对账停更 3 小时
        os.environ["ADATA_CRYPTO_EXEC"] = "on"
        try:
            res = P.preflight(state=st)
        finally:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        chk("B4 对账停更 3h ⇒ P4 阻塞", ids(res)["P4 对账"]["state"], "blocked")

    with tempfile.TemporaryDirectory() as d:
        st = mkstate(Path(d), zero=False)               # 对账有异常
        os.environ["ADATA_CRYPTO_EXEC"] = "on"
        try:
            res = P.preflight(state=st)
        finally:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        chk("B5 对账有异常 ⇒ P4 阻塞", ids(res)["P4 对账"]["state"], "blocked")

    with tempfile.TemporaryDirectory() as d:
        res = P.preflight(state=mkstate(Path(d)))       # EXEC 未设
        chk("B6 EXEC 未开 ⇒ P2 阻塞（安全态不等于在跑）",
            ids(res)["P2 执行开关"]["state"], "blocked")


def test_unknown_is_not_tradable():
    print("=== C unknown 不许冒充 tradable ===")
    with tempfile.TemporaryDirectory() as d:
        st = mkstate(Path(d), rec_age_s=10.0)
        rec = json.loads((st / "reconcile.json").read_text(encoding="utf-8"))
        rec.pop("ts")                                    # 缺 ts ⇒ 判不了新鲜度（blocked，不是 unknown）
        (st / "reconcile.json").write_text(json.dumps(rec), encoding="utf-8")
        os.environ["ADATA_CRYPTO_EXEC"] = "on"
        try:
            res = P.preflight(state=st)
            strict = P.preflight(state=st, strict=True)
        finally:
            os.environ.pop("ADATA_CRYPTO_EXEC", None)
        chk("C1 缺 ts ⇒ P4 blocked（缺判据不许当绿）", ids(res)["P4 对账"]["state"], "blocked")
        chk("C2 结论不是 tradable", res["verdict"] != "tradable", True)
    # 直接构造 unknown：把 P5 的查库打断（模拟"lake 不可用"）
    orig = P.check_pool_data
    orig_p7c = P.check_strategy_vs_limits
    P.check_pool_data = lambda now_ms: P._unknown("P5 池数据", "模拟不可用")
    P.check_strategy_vs_limits = lambda: P._ok("P7 权重自洽", "桩：自洽")
    try:
        with tempfile.TemporaryDirectory() as d:
            os.environ["ADATA_CRYPTO_EXEC"] = "on"
            try:
                res = P.preflight(state=mkstate(Path(d)))
                strict = P.preflight(state=mkstate(Path(d)), strict=True)
            finally:
                os.environ.pop("ADATA_CRYPTO_EXEC", None)
            chk("C3 有 unknown ⇒ 结论 unknown", res["verdict"], "unknown")
            chk("C4 --strict 下 unknown 升级为 blocked", strict["verdict"], "blocked")
            chk("C5 unknown 被单列出来（没被吞）",
                [u["id"] for u in res["unknown"]], ["P5 池数据"])
    finally:
        P.check_pool_data, P.check_strategy_vs_limits = orig, orig_p7c


def test_strategy_source():
    print("=== D 策略路径必须与引擎同源 ===")
    with tempfile.TemporaryDirectory() as d:
        # ⚠️ `parents[2]` 是 `apps/`；仓库根是 `parents[3]`（2026-10-28 写错过一次）
        os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(
            Path(__file__).resolve().parents[3] / "apps" / "strategy" / "examples"
            / "crypto" / "magic" / "crypto_magic_r1_b.py")
        try:
            c = P.check_strategy()
        finally:
            os.environ.pop("ADATA_CRYPTO_STRATEGY_FILE", None)
        chk("D1 用 env 指定的策略（不是默认那支）", c["strategy"], "crypto_magic_r1_b")
        chk("D2 两层（majors/alts；「三腿」指 ub/lb/panic 三条信号，不是层数）",
            c["legs"], 2)


def test_strategy_vs_limits():
    print("=== E 策略权重 × 限额自洽（P7）===")
    import os

    magic = str(Path(__file__).resolve().parents[3] / "apps" / "strategy" / "examples"
                / "crypto" / "magic" / "crypto_magic_r1_b.py")
    old_s = os.environ.get("ADATA_CRYPTO_STRATEGY_FILE")
    old_p = os.environ.get("ADATA_RISK_PROFILE")
    try:
        os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = magic
        os.environ["ADATA_RISK_PROFILE"] = "conservative"
        c = P.check_strategy_vs_limits()
        # 保守档：单笔 2000 / 权益基数 10000 ⇒ 单腿最多 0.20，而策略要 0.45 ⇒ 必须红
        chk("E1 保守档下 magic_r1_b 权重超限 ⇒ 阻塞", c["state"], "blocked")
        chk("E2 报出『每一张开仓单都会被拒』", "R_NOTIONAL" in c["detail"], True)
        chk("E3 报出杠杆不一致 2x vs 1x", "层杠杆 2" in c["detail"], True)
        chk("E4 明确两类修法都要老板拍板", "拍板" in c["detail"], True)
    finally:
        if old_s is None:
            os.environ.pop("ADATA_CRYPTO_STRATEGY_FILE", None)
        else:
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = old_s
        if old_p is None:
            os.environ.pop("ADATA_RISK_PROFILE", None)
        else:
            os.environ["ADATA_RISK_PROFILE"] = old_p


def test_sizing_equity():
    print("=== F 下单基数 = min(真实权益, equity_cap) ===")
    from live_crypto.risk import RiskLimits, sizing_equity

    lim = RiskLimits(equity_cap=4444.0)
    chk("F1 真实权益更大 ⇒ 用 cap", sizing_equity(5000.0, lim), 4444.0)
    chk("F2 真实权益更小 ⇒ 用真实", sizing_equity(3000.0, lim), 3000.0)
    chk("F3 cap<=0 ⇒ 不设上限（老行为）", sizing_equity(5000.0, RiskLimits(equity_cap=0.0)), 5000.0)


def test_p7_green_with_boss_numbers():
    print("=== G 老板拍板值下 P7 应转绿 ===")
    import os

    magic = str(Path(__file__).resolve().parents[3] / "apps" / "strategy" / "examples"
                / "crypto" / "magic" / "crypto_magic_r1_b.py")
    keys = ("ADATA_CRYPTO_STRATEGY_FILE", "ADATA_RISK_PROFILE", "ADATA_RISK_EQUITY_CAP",
            "ADATA_RISK_MAX_NOTIONAL", "ADATA_RISK_MAX_LEVERAGE")
    old = {k: os.environ.get(k) for k in keys}
    try:
        os.environ.update({"ADATA_CRYPTO_STRATEGY_FILE": magic,
                           "ADATA_RISK_PROFILE": "conservative",
                           "ADATA_RISK_EQUITY_CAP": "4444",
                           "ADATA_RISK_MAX_NOTIONAL": "2000",
                           "ADATA_RISK_MAX_LEVERAGE": "2"})
        import live_crypto.intraday as _I

        _real_load = _I.load_spec

        def _with_caps(**caps):
            """构造场景：`*_cap` 进 `params`、`*_weight` 进 `layers`（P7 读的是 layers.weight）。

            ⚠️ 都要**显式给定**，不依赖策略文件现值 —— 2026-10-28 两次踩到：
            文件 caps 改了 G1b 假红一次，权重从 0.45 改成 0.30 后又假红一次。
            """
            layer_w = {k[:-7]: v for k, v in caps.items() if k.endswith("_weight")}
            capd = {k: v for k, v in caps.items() if k.endswith("_cap")}

            def _load(_x=None):
                s0 = _real_load(_x)
                s0.setdefault("params", {}).update(capd)
                for _nm, _w in layer_w.items():
                    if _nm in (s0.get("layers") or {}):
                        s0["layers"][_nm]["weight"] = _w
                return s0
            return _load

        c = P.check_strategy_vs_limits()
        # 🔴 单腿**可表达**（0.45×4444=2000=单笔上限）⇒ 不会被 R_NOTIONAL 拒。
        chk("G1 单腿可表达 ⇒ **不许判 blocked**", c["state"] in ("ok", "warn"), True)
        chk("G1d 明细里点出并发条数与最坏敞口", "最坏敞口" in c["detail"], True)
        chk("G2 明细里报出可表达 0.450", "0.450" in c["detail"], True)
        # G1b/G1c：**自己造** 4 条腿（1+3），不依赖真实文件（2026-10-28 已把真实文件改成 1+1）
        # 🔴 2026-12-07：缺省 `max_gross_ratio` 已随在跑策略从 1.0 调到 **1.70**，
        #    所以场景从 3 条腿（1.35）加到 4 条（1.80）才越线 —— 断言的是"越线必 warn"。
        _I.load_spec = _with_caps(alts_cap=3, majors_cap=1,
                                  alts_weight=0.45, majors_weight=0.45)
        try:
            c3 = P.check_strategy_vs_limits()
            chk("G1b 并发 4×0.45=1.80 > 1.70 ⇒ 判 warn 并点名", c3["state"], "warn")
            chk("G1c 明细里点出「并发总敞口」", "并发总敞口" in c3["detail"], True)
        finally:
            _I.load_spec = _real_load
        # 🔴 2026-12-07：缺省 `max_gross_ratio` 已随在跑策略调到 1.70 ⇒
        #    「判据真的看生效值」这条改成**用 env 把限额压回 1.0** 来证明
        #    （`from_env` 只取 min，env 只能更严）：3 条腿 1.35 > 1.0 ⇒ warn。
        os.environ["ADATA_RISK_MAX_GROSS"] = "1.0"
        _I.load_spec = _with_caps(alts_cap=2, majors_cap=1,
                                  alts_weight=0.45, majors_weight=0.45)
        try:
            c2 = P.check_strategy_vs_limits()
            chk("G3 敞口限额压到 1.0 ⇒ 3 腿 1.35 立刻 warn（判据真的看生效值）",
                c2["state"], "warn")
        finally:
            _I.load_spec = _real_load
            os.environ.pop("ADATA_RISK_MAX_GROSS", None)
        # 负例：2 条腿（2×0.45=0.9 ≤ 1.70）⇒ 回到 ok，证明 warn 不是常亮
        _I.load_spec = _with_caps(alts_cap=1, majors_cap=1,
                                  alts_weight=0.45, majors_weight=0.45)
        try:
            c4 = P.check_strategy_vs_limits()
            chk("G4 并发压到 2 条腿（0.9 ≤ 1.70）⇒ 回到 ok（证明 warn 不是常亮）",
                c4["state"], "ok")
        finally:
            _I.load_spec = _real_load
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_warn_does_not_block():
    print("=== H warn 不参与判定（容器里没有数据湖是常态）===")
    import tempfile

    orig, orig_p7 = P.check_pool_data, P.check_strategy_vs_limits
    P.check_pool_data = lambda now_ms: P._warn("P5 池数据", "容器没有 5m 湖")
    P.check_strategy_vs_limits = lambda: P._ok("P7 权重自洽", "桩：自洽")
    os.environ["ADATA_CRYPTO_EXEC"] = "on"
    try:
        with tempfile.TemporaryDirectory() as d:
            res = P.preflight(state=mkstate(Path(d)))
    finally:
        P.check_pool_data, P.check_strategy_vs_limits = orig, orig_p7
        os.environ.pop("ADATA_CRYPTO_EXEC", None)
    chk("H1 有 warn 仍可 tradable（其余全过时）", res["verdict"], "tradable")
    chk("H2 warn 既不算 blocker 也不算 unknown",
        (res["blockers"], res["unknown"]), ([], []))
    # ⚠️ 2026-12-01：新增 P12（state 卷卫生）后，warn 列表里**可能多一条**（夹具卷缺白名单内条目）
    #    ⇒ 这条只钉"P5 必须还在且不静默"，不再钉「warn 列表恒等于 [P5]」（那样每加一条 warn 判据就红）。
    chk("H3 但 warn 仍然显示在 checks 里（不静默）",
        "P5 池数据" in [c["id"] for c in res["checks"] if c["state"] == "warn"], True)


def test_rounds():
    print("=== I P8 轮次连续性 ===")
    import time as _t

    with tempfile.TemporaryDirectory() as d:
        res = P.preflight(state=mkstate(Path(d)))
        chk("I1 有新鲜轮次 ⇒ P8 ok", ids(res)["P8 轮次连续"]["state"], "ok")
    with tempfile.TemporaryDirectory() as d:
        res = P.preflight(state=mkstate(Path(d), rounds_age_s=1800))
        chk("I2 最后轮次 30 分钟前 ⇒ P8 阻塞", ids(res)["P8 轮次连续"]["state"], "blocked")
    with tempfile.TemporaryDirectory() as d:
        res = P.preflight(state=mkstate(Path(d), rounds_failed=2))
        chk("I3 最近有失败轮 ⇒ P8 阻塞", ids(res)["P8 轮次连续"]["state"], "blocked")
    with tempfile.TemporaryDirectory() as d:
        res = P.preflight(state=mkstate(Path(d), rounds=0))
        chk("I4 没有轮次账本 ⇒ unknown（不许当绿）",
            ids(res)["P8 轮次连续"]["state"], "unknown")
    # 🔴 缓存不可用 = 静默失败：那一轮 `exec` 没产生、`failed` 恒 0，只看 failed 会一直绿
    with tempfile.TemporaryDirectory() as d:
        res = P.preflight(state=mkstate(Path(d), rounds_cache_ok=False))
        c = ids(res)["P8 轮次连续"]
        chk("I5 缓存不可用 ⇒ P8 阻塞（不能因为 failed=0 就绿）", c["state"], "blocked")
        chk("I6 报出「引擎在空转」", "空转" in c["detail"], True)


def test_orders_today():
    print("=== J P9 成交可核 ===")
    import datetime as _dt
    import tempfile as _tf

    from live_crypto.ledger import Ledger as _Led

    def _mk(rows):
        """造一个只有 orders 的台账；`rows` = [(sb, side, qty, price, px_source, day)]。"""
        tdl = _tf.TemporaryDirectory()
        d = Path(tdl.name)
        led = _Led(d / "ledger.duckdb")
        today = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
        for i, (sym, side, qty, price, src, day) in enumerate(rows):
            cid = f"c{i}"
            led.record_intent(cid, sym, side, qty)
            led.record_order_result(cid, i + 1, "FILLED", {"order": {}},
                                    price=price, px_source=src)
            con = led._con()                                              # noqa: SLF001
            con.execute("UPDATE orders SET intent_ts = ? WHERE client_order_id = ?",
                        [f"{day}T00:00:0{i}", cid])
            con.close()
        return tdl, d, today

    lim = P._limits_for_p9() or type("L", (), {"max_notional": 2000.0})()          # noqa: SLF001

    # J1 今日无单 ⇒ ok（不许因为"没成交"判红）
    tdl, d, today = _mk([])
    try:
        r = P.check_orders_today(d, lim)
        chk("J1 今日无单 ⇒ ok（没信号不下单是对的）", r["state"], "ok")
    finally:
        tdl.cleanup()

    # J2 正常一笔（0.30×4444≈1333 < 2000）且有价 ⇒ ok
    tdl, d, today = _mk([("BTCUSDT", "BUY", 0.02, 60000.0, "ticker.price", today)])
    try:
        r = P.check_orders_today(d, lim)
        chk("J2 正常一笔（1200U ≤ 上限）且有价 ⇒ ok", r["state"], "ok")
    finally:
        tdl.cleanup()

    # J3 超单笔上限 ⇒ blocked（风控漏了）
    tdl, d, today = _mk([("BTCUSDT", "BUY", 0.05, 60000.0, "ticker.price", today)])
    try:
        r = P.check_orders_today(d, lim)
        chk("J3 单笔 3000U > 上限 2000 ⇒ blocked", r["state"], "blocked")
        chk("J4 报出超限标的", "超单笔上限 1" in r["detail"], True)
    finally:
        tdl.cleanup()

    # J5 有单但没价 ⇒ warn（能交易但不可归因）
    tdl, d, today = _mk([("BTCUSDT", "BUY", 0.02, None, None, today)])
    try:
        r = P.check_orders_today(d, lim)
        chk("J5 成交价缺失 ⇒ warn（不阻塞交易，但要能看见）", r["state"], "warn")
    finally:
        tdl.cleanup()

    # J6 历史单（昨天）不算今天 ⇒ ok（旧镜像年代的 6 笔不许染红今天）
    tdl, d, today = _mk([("BTCUSDT", "BUY", 0.05, 60000.0, "ticker.price", "2026-10-24")])
    try:
        r = P.check_orders_today(d, lim)
        chk("J6 昨天的超限单不影响今天 ⇒ ok", r["state"], "ok")
    finally:
        tdl.cleanup()

    # J7 拿不到限额 ⇒ unknown（不拿缺省值硬判）
    tdl, d, today = _mk([("BTCUSDT", "BUY", 0.02, 60000.0, "ticker.price", today)])
    try:
        r = P.check_orders_today(d, None)
        chk("J7 拿不到限额 ⇒ unknown（不猜上限）", r["state"], "unknown")
    finally:
        tdl.cleanup()


def test_cache_mismatch():
    print("=== K P8 缓存跨源对拍 ===")
    import json as _json
    import tempfile as _tf
    import time as _t

    def _mk(mm: dict, n: int = 3):
        td = _tf.TemporaryDirectory()
        d = Path(td.name)
        now = _t.time()
        with (d / "magic_rounds.jsonl").open("w", encoding="utf-8") as fh:
            for i in range(n):
                fh.write(_json.dumps({
                    "ts": _t.strftime("%Y-%m-%dT%H:%M:%S", _t.localtime(now - i * 300)),
                    "bar": "2026-10-28T01:00:00", "failed": 0, "placed": 0, "rejected": 0,
                    "cache": {"ok": True, "mismatch": mm}}) + "\n")
        (d / "magic_last_bar").write_text(str(int(now * 1000) - 300_000), encoding="utf-8")
        return td, d

    # K1 完全一致 ⇒ ok
    td, d = _mk({"ok": True, "n_cmp": 1000, "n_over_tol": 0, "max_rel": 0.0})
    try:
        r = P.check_rounds(d, int(_t.time() * 1000))
        chk("K1 跨源一致 ⇒ P8 ok", r["state"], "ok")
    finally:
        td.cleanup()

    # K2 污染（>1%，就是实测那个 9.2%）⇒ blocked
    td, d = _mk({"ok": True, "n_cmp": 1000, "n_over_tol": 5, "max_rel": 0.0921,
                 "worst": [{"sym": "SANDUSDT", "t": "2026-10-19 03:15:00",
                            "new": 0.06068, "old": 0.05509, "rel": 0.0921}]})
    try:
        r = P.check_rounds(d, int(_t.time() * 1000))
        chk("K2 缓存污染 9.2% ⇒ P8 blocked", r["state"], "blocked")
        chk("K3 报出污染标的与新旧值",
            "SANDUSDT" in r["detail"] and "0.05509" in r["detail"], True)
    finally:
        td.cleanup()

    # K4 精度级漂移（1e-3~1%）⇒ warn（不阻塞，多源小数位不同是常态）
    td, d = _mk({"ok": True, "n_cmp": 1000, "n_over_tol": 300, "max_rel": 0.004})
    try:
        r = P.check_rounds(d, int(_t.time() * 1000))
        chk("K4 精度级差异 ⇒ P8 warn（不阻塞）", r["state"], "warn")
    finally:
        td.cleanup()

    # K5 老账本没有 mismatch 字段 ⇒ 不因此变红（向后兼容）
    td = _tf.TemporaryDirectory()
    d = Path(td.name)
    now = _t.time()
    with (d / "magic_rounds.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(_json.dumps({"ts": _t.strftime("%Y-%m-%dT%H:%M:%S", _t.localtime(now)),
                              "bar": "x", "failed": 0, "placed": 0, "rejected": 0,
                              "cache": {"ok": True}}) + "\n")
    (d / "magic_last_bar").write_text(str(int(now * 1000) - 300_000), encoding="utf-8")
    try:
        r = P.check_rounds(d, int(_t.time() * 1000))
        chk("K5 老账本缺口 mismatch 字段 ⇒ 仍 ok（向后兼容）", r["state"], "ok")
    finally:
        td.cleanup()


def test_margin_mode() -> None:
    """P11 保证金模式（2026-11-02 P4，缺陷单 20261102-01）。

    判据：① 没有快照 ⇒ unknown（**不许当绿**）；② 快照里 bad 非空 ⇒ blocked 且**点名**；
    ③ 全 isolated 且新鲜 ⇒ ok 且逐标的打印；④ 快照太旧 ⇒ unknown（历史事实不等于现在）。
    """
    import tempfile as _tf

    print("=== L 保证金模式（P4）===")
    with _tf.TemporaryDirectory() as d:
        st = Path(d)
        r = P.check_margin_mode(st, int(time.time() * 1000))
        chk("L1 无快照 ⇒ unknown（不当绿）", r["state"], "unknown")
        (st / "margin_mode.json").write_text(json.dumps({
            "ts_ms": int(time.time() * 1000),
            "mode_by_symbol": {"BTCUSDT": "cross", "ETHUSDT": "isolated"},
            "bad": ["BTCUSDT"]}), encoding="utf-8")
        r = P.check_margin_mode(st, int(time.time() * 1000))
        chk("L2 有标的是 cross ⇒ blocked", r["state"], "blocked")
        chk("L3 blocked 文案点名该标的", "BTCUSDT" in r["detail"], True)
        (st / "margin_mode.json").write_text(json.dumps({
            "ts_ms": int(time.time() * 1000),
            "mode_by_symbol": {"BTCUSDT": "isolated", "ETHUSDT": "isolated"},
            "bad": []}), encoding="utf-8")
        r = P.check_margin_mode(st, int(time.time() * 1000))
        chk("L4 全 isolated ⇒ ok", r["state"], "ok")
        chk("L5 逐标的模式被打印出来",
            "BTCUSDT=isolated" in r["detail"] and "ETHUSDT=isolated" in r["detail"], True)
        (st / "margin_mode.json").write_text(json.dumps({
            "ts_ms": int(time.time() * 1000) - int(P.MARGIN_MODE_STALE_S * 1000) - 60_000,
            "mode_by_symbol": {"BTCUSDT": "isolated"}, "bad": []}), encoding="utf-8")
        r = P.check_margin_mode(st, int(time.time() * 1000))
        chk("L6 快照过旧 ⇒ unknown（历史不冒充现在）", r["state"], "unknown")


def test_p4_stale_threshold() -> None:
    """P4 对账停更阈值 = **策略 bar + 3 分钟容差**（老板 2026-11-10 签字：11 分钟 → 18 分钟）。

    背景（2026-11-10 实测）：magic 是 **15 分钟一个 bar**，`reconcile.json` 只在**完整轮**写
    ⇒ 对账严格 15 分钟一条（`00:02:39 / 00:17:31 / 00:32:34 / 00:47:08 / 01:02:04 / 01:17:06`）。
    11 分钟阈值下，**健康状态**每 15 分钟就有约 4 分钟为红（≈27%）⇒ 判据失去分辨力。

    变红方式（把哪行改回去）：
      · `RECONCILE_STALE_S` 改回 `660.0` ⇒ **B4b 红**（15m 策略 12 分钟龄是健康的）；
      · 上限放到 20 分钟以上 ⇒ **B4c 红**（19 分钟龄必须红）；
      · 上限写成死值 18 分钟（不按周期放大）⇒ **B4d 红**（4h 策略 1 小时龄被误判红）；
      · 把口径说明里的"bar + 3 分钟"删掉 ⇒ **B4a 红**（口径必须能自证）。
    """
    import live_crypto.intraday as IN
    import tempfile as _tf

    print("=== M P4 对账停更阈值（15m bar + 3 分钟容差）===")
    chk("M1 常量 = 1080s（18 分钟）", P.RECONCILE_STALE_S, 1080.0)

    def p4(age_s: float, *, bar_ms: int, interval: str) -> dict:
        old = IN.load_spec
        try:
            IN.load_spec = lambda *a, **k: {"name": "t", "interval": interval,
                                            "bar_ms": bar_ms}      # noqa: ARG005
            with _tf.TemporaryDirectory() as d:
                return P.check_reconcile(mkstate(Path(d), rec_age_s=age_s))
        finally:
            IN.load_spec = old

    m15, m5, m4h = 900_000, 300_000, 14_400_000

    # B4b 15m 策略 · 对账 12 分钟龄 ⇒ **绿**（旧 11 分钟口径会判红 ← 病灶）
    r = p4(12 * 60, bar_ms=m15, interval="15m")
    chk("M2 15m 策略 12 分钟龄 ⇒ P4 绿（旧口径会判红）", r["state"], "ok")
    chk("M3 叙述写明上限口径（bar + 3 分钟 = 18 分钟）",
        ("18 分钟" in r["detail"]) and ("3 分钟容差" in r["detail"]), True)

    # B4c 15m 策略 · 对账 19 分钟龄 ⇒ **红**（真停更照红：超过一根 bar + 容差）
    r = p4(19 * 60, bar_ms=m15, interval="15m")
    chk("M4 15m 策略 19 分钟龄 ⇒ P4 阻塞", r["state"], "blocked")

    # 边界：17.9 分钟 ⇒ 绿
    r = p4(int(17.9 * 60), bar_ms=m15, interval="15m")
    chk("M5 15m 策略 17.9 分钟龄 ⇒ P4 绿（容差内）", r["state"], "ok")

    # B4d 4h 策略 · 对账 1 小时龄 ⇒ 绿（**按周期放大**，否则非 15m 策略必然周期性假红）
    r = p4(60 * 60, bar_ms=m4h, interval="4h")
    chk("M6 4h 策略 1 小时龄 ⇒ P4 绿（上限跟着周期放大）", r["state"], "ok")
    # 4h 策略真停更（5 小时）⇒ 照红
    r = p4(5 * 3600, bar_ms=m4h, interval="4h")
    chk("M7 4h 策略 5 小时龄 ⇒ P4 阻塞", r["state"], "blocked")

    # 5m 策略：取下限 1080s（= 签字值本身，不给更短周期单独留更紧的窗）
    r = p4(12 * 60, bar_ms=m5, interval="5m")
    chk("M8 5m 策略 12 分钟龄 ⇒ P4 绿（下限 18 分钟）", r["state"], "ok")
    r = p4(19 * 60, bar_ms=m5, interval="5m")
    chk("M9 5m 策略 19 分钟龄 ⇒ P4 阻塞", r["state"], "blocked")


def test_p8_round_gap() -> None:
    """P8 轮间隔上限 = **策略 bar + 3 分钟容差**（老板 2026-11-10 10:0x 签字：900s → 1080s）。

    背景（2026-11-10 实测）：magic 一根 bar 一轮，近 500 轮间隔 **中位 897s / 最长 1011s**
    （45.3% 的间隔 > 900s）⇒ 原 900s 阈值在健康态下每周期末尾假红 0~111 秒，
    实测 02:47:36 命中一次（`间隔 > 15 分钟 ⇒ 调度器停摆`），02:50:20 自动恢复 TRADABLE。

    变红方式（把哪行改回去）：
      · `ROUND_GAP_MAX_S` 改回 `900.0` ⇒ **N3（1011s）、N4a（1040s）、N6（5m 1040s）红** ——
        这几条正是线上假红的形状（N2 的 897s 在 900 以下，单靠它区分不出新旧口径）；
      · 上限放到 20 分钟以上 ⇒ **N4b 红**（1081s 必须红）；
      · 上限写成死值（不跟周期放大）⇒ **N5 红**（4h 策略 1 小时龄被误判）。
    """
    import live_crypto.intraday as IN
    import tempfile as _tf

    print("=== N P8 轮间隔上限（bar + 3 分钟容差）===")
    chk("N1 常量 = 1080s（18 分钟）", P.ROUND_GAP_MAX_S, 1080.0)

    def p8(age_s: float, *, bar_ms: int, interval: str, rounds: int = 3) -> dict:
        """造一个轮次账本：**最新一行**距今 `age_s`（顺序与线上一致：新在末）。

        ⚠️ 不能复用 `mkstate()`：那个 helper 是**倒序**写的（`rows[-1]` 是最旧的一行），
        而 P8 读 `rows[-1]` 当"最后一行" ⇒ 用它造状态会让年龄凭空多出 (rounds-1)*300 秒。
        """
        old = IN.load_spec
        d = Path(_tf.mkdtemp())
        now_s = time.time()
        with (d / "magic_rounds.jsonl").open("w", encoding="utf-8") as fh:
            for i in reversed(range(rounds)):        # 先写最旧，最后写最新
                ts = now_s - age_s - i * 897
                fh.write(json.dumps({
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)),
                    "bar": "2026-11-10T01:15:00", "failed": 0, "placed": 0, "rejected": 0,
                    "cache": {"ok": True}}) + "\n")
        try:
            IN.load_spec = lambda *a, **k: {"name": "t", "interval": interval,
                                            "bar_ms": bar_ms}      # noqa: ARG005
            return P.check_rounds(d, int(time.time() * 1000))
        finally:
            IN.load_spec = old

    m5, m15, m4h = 300_000, 900_000, 14_400_000

    # N2 15m 策略 · 轮间隔 897s（实测中位）⇒ **绿**（健康态）
    chk("N2 15m 897s ⇒ P8 ok", p8(897, bar_ms=m15, interval="15m")["state"], "ok")

    # N3 15m 策略 · 轮间隔 1011s（实测最长）⇒ **绿**（旧 900s 口径在线上判红的正是这一段）
    r = p8(1011, bar_ms=m15, interval="15m")
    chk("N3 15m 1011s ⇒ P8 ok（旧 900s 会判红）", r["state"], "ok")
    chk("N3 叙述自证上限口径（bar 900s + 180s 容差）",
        ("900s + 3 分钟容差" in r["detail"]) and ("1080s" in r["detail"]), True)

    # 1040s（仍在 1080 内）⇒ 绿；1081s ⇒ **红**（真停摆照红）；端点 1080s ⇒ 绿
    chk("N4a 15m 1040s ⇒ P8 ok", p8(1040, bar_ms=m15, interval="15m")["state"], "ok")
    chk("N4b 15m 1081s ⇒ P8 blocked", p8(1081, bar_ms=m15, interval="15m")["state"], "blocked")
    chk("N4c 15m 1079s（端点内侧）⇒ P8 ok", p8(1079, bar_ms=m15, interval="15m")["state"], "ok")

    # N5 4h 策略 · 轮间隔 1 小时 ⇒ **绿**（上限跟着周期放大：4h+3 分钟）；5 小时 ⇒ 红
    r = p8(3600, bar_ms=m4h, interval="4h")
    chk("N5 4h 策略 3600s ⇒ P8 ok（上限随周期放大）", r["state"], "ok")
    chk("N5b 4h 策略 5 小时 ⇒ blocked", p8(5 * 3600, bar_ms=m4h, interval="4h")["state"], "blocked")
    # N6 5m 策略：取下限 1080s（= 签字值本身）
    chk("N6 5m 策略 1040s ⇒ ok（下限 1080s）", p8(1040, bar_ms=m5, interval="5m")["state"], "ok")
    chk("N6b 5m 策略 1081s ⇒ blocked", p8(1081, bar_ms=m5, interval="5m")["state"], "blocked")


def main() -> int:
    test_tradable()
    test_blockers()
    test_unknown_is_not_tradable()
    test_strategy_source()
    test_strategy_vs_limits()
    test_sizing_equity()
    test_p7_green_with_boss_numbers()
    test_warn_does_not_block()
    test_rounds()
    test_orders_today()
    test_cache_mismatch()
    test_margin_mode()
    test_p4_stale_threshold()
    test_p8_round_gap()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
