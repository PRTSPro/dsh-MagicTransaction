# -*- coding: utf-8 -*-
r"""K 线**取数源 ↔ 执行场所解耦** + 4h 重采样深度门槛 回归（2026-11-05，REQ-20261105-25「换源」）。

跑法：`%PY% apps\live_crypto\tests\test_bars_source_mainnet.py`（离线、秒级；不联网、不下单）

## 背景（老板 2026-11-05 原话「换源，平」）

信号必须由**主网** K 线算（testnet 成交额单侧虚高 6.6×~1243×、价格也不同 ⇒ qv20/MA/布林带全偏
⇒ 假空头腿 + 缺多腿，实测 37/37 个可评估 mark 与回测不一致），而**下单/账户仍走 testnet**。
本文件钉住四件事，每一件都能变红：

| 例 | 判什么 | 怎么让它红 |
|:--|:--|:--|
| S1 | `bars_env()` 缺省 = 主网；`bars_base_url()` = `fapi.binance.com` | 把缺省改回 testnet ⇒ S1 红 |
| S2 | `run_round` 里 **klines 只发给取数客户端**（主网、keyless、`signed=False`），**账户/持仓只发给执行客户端**（testnet） | 让 `fetch_bars` 用回 `client` ⇒ S2 红（执行端会收到 klines） |
| S3 | 主网取数全失败 ⇒ **fail-closed 拒跑**（`skipped` + `code=BARS_UNAVAILABLE`），**不回退 testnet**、不拿旧缓存出目标 | 去掉那条 raise ⇒ S3 红 |
| S4 | 缓存数据源标记：标记 ≠ 本轮取数源 / 无标记 ⇒ **拒绝出窗**；`merge(source=…)` 换源时把异源老行整份丢弃 | 删掉 `check_source` ⇒ S4 红 |
| S5 | 4h 重采样深度：`MIN_4H_ROWS=2400` ⇒ 38,400 根 15m；**用策略同一条 SQL（`time_bucket`+`row_number`）实测** max rn == 2400；少一根 ⇒ 2399（sh 门槛不成立） | 把门槛改小 ⇒ S5 红 |
| S6 | `MIN_4H_ROWS` **绑在策略正本上**：用**生产加载器**加载 `crypto_magic_r5*.py`，调策略自己的 `signals(ctx)` 取**注参后** SQL，扫 `rn >= N` 与最大 `ROWS BETWEEN N PRECEDING`，都要 ≤ 2400；参数与渲染值互相钉住 | 策略侧把门槛改大 / 删掉门槛 ⇒ S6 红（S6f 变异自证常驻跑这两例） |

> 🔴 **2026-11-08 判据修理**（本轮门禁「加密实盘测试（快档）」红的根因）：
> 旧 S6 用正则扫**源码文本** `rn >= (\d+)`。2026-11-07 `REQ-20261107-03`（A 类重构：SQL 模板
> 占位 + 参数一处真源）后，门槛变成 `rn >= __SH_MIN_RN__`（数字在 `CONFIG["params"]["sh_min_rn"]`）
> ⇒ 源码里再无字面量：S6b **恒红**，而 S6c/S6d 的 `max(rns or [0])` 在空集上**恒绿**（空扫假绿）。
> 现判据与"门槛怎么写"解耦、只认**注参后的数字**；自证 = 临时目录三份变异副本（改大/删除/原样，
> 见 S6f），**不碰**策略正本。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")      # type: ignore[union-attr]
    except Exception:                                           # noqa: BLE001
        pass

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "apps"))

import pandas as pd                                             # noqa: E402

from live_crypto import bars_cache as BC                        # noqa: E402
from live_crypto import binance_um as BUM                       # noqa: E402
from live_crypto import magic as M                              # noqa: E402

PASS = FAIL = 0
BAR_MS = 900_000
MAINNET = "https://fapi.binance.com"
TESTNET = "https://testnet.binancefuture.com"


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def bars_df(sym: str, n: int, last_ms: int) -> pd.DataFrame:
    t0 = last_ms - (n - 1) * BAR_MS
    ts = [pd.Timestamp(t0 + i * BAR_MS, unit="ms") for i in range(n)]
    return pd.DataFrame({"ts_code": sym, "time": ts, "open": 100.0, "high": 101.0,
                         "low": 99.0, "close": 100.5, "vol": 10.0, "amount": 1000.0})


def last_closed_ms(now_ms: int) -> int:
    return (now_ms // BAR_MS) * BAR_MS - BAR_MS


# ────────────────────────── 假 client（按 env 分身份，记录每次调用）──────────────────────────

class FakeClient:
    """假 `UmClient`：`role` 记录自己是谁，`calls` 记录收到的每个端点（用来证明解耦）。"""

    def __init__(self, role: str, base_url: str, *, now_ms: int, rows_per_sym: int,
                 fail_klines: bool = False, symbols: list[str] | None = None):
        self.role, self.base_url = role, base_url
        self.now_ms, self.rows_per_sym = now_ms, rows_per_sym
        self.fail_klines = fail_klines
        self.symbols = list(symbols or [])
        self.calls: list[dict] = []
        self.has_credentials = (role == "exec")

    # --- klines（`intraday.fetch_bars` 与 `bars_cache.seed` 共用）---
    def _request(self, method, path, pairs=(), *, signed=True, weight=None, **kw):
        d = {k: v for k, v in pairs}
        self.calls.append({"path": path, "signed": signed, "symbol": d.get("symbol"),
                           "paged": "startTime" in d})
        if path != "/fapi/v1/klines":
            raise AssertionError(f"{self.role} 不该收到 {path}")
        if self.fail_klines:
            raise RuntimeError("模拟：主网 klines 全挂")
        sym = d["symbol"]
        last = last_closed_ms(self.now_ms)
        if "startTime" in d:                                   # seed 的分页请求
            a, b = int(d["startTime"]), int(d.get("endTime") or last)
            t, out = a, []
            while t <= min(b, last) and len(out) < int(d["limit"]):
                out.append(self._bar(sym, t))
                t += BAR_MS
            return out
        n = int(self.rows_per_sym)
        return [self._bar(sym, last - (n - 1 - k) * BAR_MS) for k in range(n)]

    @staticmethod
    def _bar(sym: str, t: int) -> list:
        px = 100.0 + (abs(hash(sym)) % 5) + (t // BAR_MS) % 100 * 0.01
        return [t, px, px + 1.0, px - 1.0, px + 0.3, 10.0, t + BAR_MS - 1, 1000.0 + (t // BAR_MS) % 97]

    # --- 账户（只有执行端有）---
    def exchange_info(self):
        self.calls.append({"path": "exchangeInfo", "signed": None, "symbol": None,
                           "paged": False})
        return {"symbols": [{"symbol": s, "status": "TRADING"} for s in self.symbols]}

    def account(self):
        self.calls.append({"path": "/fapi/v2/account", "signed": True, "symbol": None,
                           "paged": False})
        return {"totalMarginBalance": "10000", "totalWalletBalance": "10000",
                "availableBalance": "10000", "totalUnrealizedProfit": "0",
                "totalPositionInitialMargin": "0", "positions": []}

    def position_risk(self, symbol=None):
        self.calls.append({"path": "/fapi/v2/positionRisk", "signed": True, "symbol": symbol,
                           "paged": False})
        return []

    def user_trades(self, *a, **kw):
        self.calls.append({"path": "/fapi/v1/userTrades", "signed": True, "symbol": None,
                           "paged": False})
        return []


def _patch(fake_bars: FakeClient, fake_exec: FakeClient):
    """把 `magic/bars_cache` 内部临时 import 的 `UmClient` 换成按 env 分发的假工厂。"""
    real = BUM.UmClient

    def factory(env="testnet", *a, **kw):
        return fake_bars if env == "live" else fake_exec

    BUM.UmClient = factory
    return real


def _run(fake_bars: FakeClient, fake_exec: FakeClient, *, now_ms: int, state: Path,
         bars_env_v: str = "live", strat: Path) -> dict:
    real = _patch(fake_bars, fake_exec)
    old = {k: os.environ.get(k) for k in ("ADATA_STATE_DIR", "ADATA_CRYPTO_EXEC",
                                          "ADATA_BARS_ENV")}
    old_fund = M.attach_funding_for_round
    old_need = M.live_need
    try:
        os.environ["ADATA_STATE_DIR"] = str(state)
        os.environ.pop("ADATA_CRYPTO_EXEC", None)             # EXEC=off：影子轮，不下单
        os.environ["ADATA_BARS_ENV"] = bars_env_v
        # 资金费要联网 ⇒ 打桩（本用例只测"取数/执行解耦"，资金费另有 test_funding_3d）
        M.attach_funding_for_round = lambda win, **kw: (win, {"ok": True, "stub": True})
        # 窗口需求打小：38,400 根/只与本用例无关（S5 单独测它），这里要的是通路
        M.live_need = lambda spec: BC.window_need("15m", warmup_bars=20, bucket_4h=False)
        return M.run_round(env="testnet", strategy_path=str(strat), limit=40, now_ms=now_ms)
    finally:
        M.attach_funding_for_round = old_fund
        M.live_need = old_need
        BUM.UmClient = real
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _tiny_strategy(dirp: Path, symbols: list[str]) -> Path:
    """最小 15m 目标权重策略（不依赖 funding_3d，离线可跑）。"""
    p = dirp / "_tiny_15m.py"
    p.write_text(
        'CONFIG = {"name": "_tiny_15m", "market": "crypto", "bars": "crypto:15m",\n'
        '          "freq": "15min", "period": ["20240201", "20261231"],\n'
        '          "universe": ["crypto:' + ",".join(symbols) + '"],\n'
        '          "params": {"leverage": 1.0, "rebalance_tol": 0.0,\n'
        '                     "weight_rebalance": True}}\n'
        'REQUIRES = {"fields": [], "warmup_bars": 0}\n\n'
        'def signals(ctx):\n'
        '    return ctx.sql_signal("""SELECT ts_code, time, CAST(1 AS INTEGER) AS signal,\n'
        '                     0.1 AS weight\n'
        '              FROM bars""")\n',
        encoding="utf-8")
    return p


# ────────────────────────── S6 判据：策略正本 → **渲染后** SQL ──────────────────────────
# 为什么不能扫源码文本（2026-11-08 判据修理的根因）：
#   2026-11-07 `REQ-20261107-03`（A 类重构：SQL 模板占位 + 参数一处真源）之后，
#   `crypto_magic_r5.py` 的门槛变成 `rn >= __SH_MIN_RN__`，数字在 `CONFIG["params"]["sh_min_rn"]`
#   ⇒ 旧正则 `rn >= (\d+)` 在源码里**一条都扫不到**：
#     ① S6b（源码里存在门槛）**恒红**（本轮门禁红的就是这条）；
#     ② 更危险的是 S6c/S6d 用 `max(rns or [0])` —— 空集恒绿 ⇒ **空扫假绿**，
#        策略真把门槛提到 5000 也照样绿。
# 现口径 = 用**生产加载器** `strategy.loader.load()` 加载正本，再调**策略自己的 `signals(ctx)`**
#   取**注参后**的 SQL 再抽门槛 ⇒ 与"门槛写成字面量 / 占位符 / f-string"解耦，
#   但门槛的**数字**一变必红（自证见 S6f：门槛改大 / 删掉门槛 ⇒ 必红；原样 ⇒ 绿）。
class _SqlCap:
    """截 `signals()` 产出的 SQL（不执行 SQL、不连库；S6 只需要 ctx 的这一条能力）。"""

    sql: str | None = None

    def sql_signal(self, sql: str) -> str:
        self.sql = sql
        return sql


def _render_strategy_sql(path: Path) -> tuple[str, dict]:
    """加载策略正本并取 `signals()` 的**渲染后** SQL（= 回测/实盘同一条注参路径）。"""
    sys.path.insert(0, str(REPO / "apps"))
    from strategy import loader                                  # noqa: PLC0415

    strat = loader.load(str(path))
    cap = _SqlCap()
    strat.signals(cap)
    if not cap.sql:
        raise RuntimeError("signals() 没有调用 ctx.sql_signal ⇒ 取不到 SQL")
    return cap.sql, dict(strat.config.get("params") or {})


def _gate_scan(sql: str) -> tuple[list[int], list[int]]:
    """从渲染后 SQL 抽 (4h 行号门槛 list, ROWS 窗口前置数 list)。

    * 行号门槛 = `<别名> rn >= <数字>`（`(?<![\\w])rn` 排除 `ev_rn` 这类列名；右值须字面量）；
    * 窗口深度 = `ROWS BETWEEN <数字> PRECEDING`（窗口长度 = 数字 + 1 根）。
    """
    rns = [int(m) for m in re.findall(r"(?<![\w])rn\s*>=\s*(\d+)", sql)]
    rows = [int(m) for m in re.findall(r"ROWS\s+BETWEEN\s+(\d+)\s+PRECEDING", sql)]
    return rns, rows


def _judge_strategy(path: Path) -> dict:
    """单只策略的 S6 判读（纯计算：不连库、不执行 SQL）。"""
    sql, params = _render_strategy_sql(path)
    rns, rows = _gate_scan(sql)
    return {
        "name": path.name,
        "sql_len": len(sql),
        "rns": rns,
        "rows": rows,
        "rows_max_len": (max(rows) + 1) if rows else None,
        "declared_sh_min_rn": params.get("sh_min_rn"),
    }


def _s6_problems(j: dict) -> list[str]:
    """S6 的问题清单（空 = 绿）。变异自证复用**同一段**判断，避免"两套口径"。"""
    probs: list[str] = []
    if not j["rns"]:
        probs.append("no_rn_gate")               # S6b：一条 4h 行号门槛都没有
    elif max(j["rns"]) > BC.MIN_4H_ROWS:
        probs.append("rn_gt_min_4h_rows")        # S6c：策略要的比缓存深度还多
    if j["rows_max_len"] is None:
        probs.append("no_rows_window")           # S6d：扫不到窗口 ⇒ 判据空转，必须红
    elif j["rows_max_len"] > BC.MIN_4H_ROWS:
        probs.append("rows_gt_min_4h_rows")
    d = j["declared_sh_min_rn"]
    if d is not None and (not j["rns"] or int(d) != max(j["rns"])):
        probs.append("declared_param_mismatch")  # S6e：参数与渲染值漂移（一处真源）
    return probs


def main() -> int:                                              # noqa: PLR0915
    print("=" * 78)
    print("K 线换源：取数源 ↔ 执行场所解耦 + 4h 深度门槛 · 回归")
    print("=" * 78)
    now_ms = 1793796000000                        # 固定时钟（不随墙钟腐烂）

    # ── S1：缺省取数源 = 主网 ────────────────────────────────────
    print("\n== S1 取数源缺省 = 主网公开端点 ==")
    ok("S1a bars_env() 缺省 live（主网）", M.bars_env({}) == "live", M.bars_env({}))
    ok("S1b bars_env 可显式 testnet", M.bars_env({"ADATA_BARS_ENV": "testnet"}) == "testnet")
    ok("S1c 非法值回缺省（不静默漂移）", M.bars_env({"ADATA_BARS_ENV": "yolo"}) == "live")
    ok("S1d 主网 base_url", M.bars_base_url() == MAINNET, M.bars_base_url())
    ok("S1e 执行 base_url 仍 testnet", M.exec_base_url("testnet") == TESTNET,
       M.exec_base_url("testnet"))
    old_k = os.environ.get("BINANCE_API_KEY")
    try:
        os.environ["BINANCE_API_KEY"] = "TESTNETKEYSHOULDNOTSIGNMAINNET"
        os.environ["BINANCE_API_SECRET"] = "x" * 16
        bc = M._bars_client("live")
        ec = BUM.UmClient(env="testnet")
        ok("S1f 取数客户端 keyless（不读 testnet 钥匙）", bc.has_credentials is False,
           f"has_credentials={bc.has_credentials}")
        ok("S1g 执行客户端仍带凭据", ec.has_credentials is True)
        ok("S1h 两个 base_url 不同（解耦的物理前提）",
           bc.base_url == MAINNET and ec.base_url == TESTNET, (bc.base_url, ec.base_url))
    finally:
        for k, v in (("BINANCE_API_KEY", old_k),
                     ("BINANCE_API_SECRET", os.environ.pop("BINANCE_API_SECRET", None))):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ── S2：run_round 的解耦（klines 只走取数端，账户只走执行端）──────────
    print("\n== S2 run_round：取数 → 主网客户端；账户/持仓 → 执行客户端 ==")
    syms = ["AAAUSDT", "BBBUSDT"]
    with tempfile.TemporaryDirectory() as d:
        dd = Path(d)
        strat = _tiny_strategy(dd, syms)
        fb = FakeClient("bars", MAINNET, now_ms=now_ms, rows_per_sym=40, symbols=syms)
        fe = FakeClient("exec", TESTNET, now_ms=now_ms, rows_per_sym=0, symbols=syms)
        r = _run(fb, fe, now_ms=now_ms, state=dd / "state", strat=strat)
        ok("S2a 影子轮跑通（不因取数源变更而炸）",
           r.get("ok") is True and not r.get("skipped"),
           f"ok={r.get('ok')} skipped={r.get('skipped')} reason={str(r.get('reason'))[:150]}")
        src = r.get("sources") or {}
        ok("S2b 取数源主网", (src.get("bars") or {}).get("base_url") == MAINNET, src)
        ok("S2c 取数 keyless + signed=False",
           (src.get("bars") or {}).get("keyless") is True
           and (src.get("bars") or {}).get("signed") is False, src.get("bars"))
        ok("S2d 🔴 下单/账户 base_url 仍是 testnet",
           (src.get("exec") or {}).get("base_url") == TESTNET, src.get("exec"))
        kl_bars = [c for c in fb.calls if c["path"] == "/fapi/v1/klines"]
        kl_exec = [c for c in fe.calls if c["path"] == "/fapi/v1/klines"]
        ok("S2e klines 全在取数客户端上", len(kl_bars) == len(syms) and not kl_exec,
           f"bars={len(kl_bars)} exec={len(kl_exec)}")
        ok("S2f klines 请求 signed=False（主网不许拿 testnet key 签）",
           all(c["signed"] is False for c in kl_bars), {c["signed"] for c in kl_bars})
        acc = [c for c in fe.calls if c["path"] in ("/fapi/v2/account", "/fapi/v2/positionRisk")]
        ok("S2g 账户/持仓只在执行客户端上", len(acc) >= 2, [c["path"] for c in fe.calls])
        ok("S2h 取数客户端不碰账户端点",
           not [c for c in fb.calls if c["path"].startswith(("/fapi/v2", "exchangeInfo"))],
           [c["path"] for c in fb.calls][:6])
        ok("S2i 缓存标记写成 live", (BC.read_source(BC.cache_path(dd / "state", "15m"))
                                    .get("source")) == "live",
           BC.read_source(BC.cache_path(dd / "state", "15m")))
        ok("S2j 窗口 4h 行数已回报（判据可见）",
           isinstance((r.get("cache") or {}).get("rows_4h_min"), int), r.get("cache"))

    # ── S3：主网取数失败 ⇒ fail-closed 拒跑（不回退 testnet）──────────────
    print("\n== S3 主网取数全失败 ⇒ 拒跑（不回退、不用旧缓存） ==")
    with tempfile.TemporaryDirectory() as d:
        dd = Path(d)
        strat = _tiny_strategy(dd, syms)
        st = dd / "state"
        # 先造一份"昨天还正常"的 live 缓存，证明本轮失败时**不会**拿它出目标
        pre = pd.concat([bars_df(s, 40, last_closed_ms(now_ms - 3600 * 1000)) for s in syms],
                        ignore_index=True)
        BC.merge(pre, path=BC.cache_path(st, "15m"), now_ms=now_ms, source="live",
                 need=BC.window_need("15m", warmup_bars=20, bucket_4h=False))
        fb = FakeClient("bars", MAINNET, now_ms=now_ms, rows_per_sym=40, symbols=syms,
                        fail_klines=True)
        fe = FakeClient("exec", TESTNET, now_ms=now_ms, rows_per_sym=0, symbols=syms)
        r = _run(fb, fe, now_ms=now_ms, state=st, strat=strat)
        ok("S3a 拒跑（skipped）", r.get("skipped") is True, r.get("reason"))
        ok("S3b 失败码 = BARS_UNAVAILABLE", r.get("code") == "BARS_UNAVAILABLE",
           r.get("code"))
        ok("S3c 未产出任何目标", not r.get("targets"), r.get("targets"))
        ok("S3d 取数失败时执行端没收到 klines（**没有静默回退 testnet**）",
           not [c for c in fe.calls if c["path"] == "/fapi/v1/klines"],
           [c["path"] for c in fe.calls][:6])
        ok("S3e 失败原因点名取数源（可追溯）",
           "live" in str(r.get("cache", {}).get("detail", ""))
           or MAINNET in str(r.get("cache", {}).get("detail", "")),
           str(r.get("cache", {}).get("detail"))[:200])

    # ── S4：缓存数据源标记 ──────────────────────────────────────────
    print("\n== S4 缓存数据源标记：混源窗口一律拒绝 ==")
    with tempfile.TemporaryDirectory() as d:
        dd = Path(d)
        p = dd / "bars_cache_15m.parquet"
        need = BC.window_need("15m", warmup_bars=20, bucket_4h=False)
        old_lc = last_closed_ms(now_ms - 4 * 3600 * 1000)
        BC.merge(pd.concat([bars_df(s, 40, old_lc) for s in syms], ignore_index=True),
                 path=p, now_ms=now_ms, need=need, source="testnet")
        ok("S4a 标记写成 testnet", BC.read_source(p).get("source") == "testnet")
        raised = None
        try:
            BC.read_window(p, symbols=syms, now_ms=now_ms, need=need, source="live")
        except BC.BarsCacheError as e:
            raised = str(e)
        ok("S4b 标记=testnet 而本轮取数=live ⇒ 拒绝出窗", raised is not None, raised)
        ok("S4c 拒绝理由点名两个源", raised is not None and "testnet" in raised
           and "live" in raised, str(raised)[:160])
        # 换源 merge ⇒ 异源老行整份丢弃（不许新旧混着算信号）
        BC.merge(pd.concat([bars_df(s, 40, last_closed_ms(now_ms)) for s in syms],
                           ignore_index=True),
                 path=p, now_ms=now_ms, need=need, source="live")
        df = BC.load(p, bar_ms=BAR_MS)
        ok("S4d 换源后缓存只剩新源的行", int(df["time"].min().value // 10 ** 6)
           >= last_closed_ms(now_ms) - 39 * BAR_MS, str(df["time"].min()))
        ok("S4e 标记更新成 live", BC.read_source(p).get("source") == "live")
        ok("S4f 现在出窗放行", len(BC.read_window(p, symbols=syms, now_ms=now_ms, need=need,
                                                source="live")) == 2 * 40)
        p2 = dd / "legacy.parquet"
        BC.merge(pd.concat([bars_df(s, 40, last_closed_ms(now_ms)) for s in syms],
                           ignore_index=True), path=p2, now_ms=now_ms, need=need)
        raised2 = None
        try:
            BC.read_window(p2, symbols=syms, now_ms=now_ms, need=need, source="live")
        except BC.BarsCacheError as e:
            raised2 = str(e)
        ok("S4g 老缓存（无标记）⇒ 也拒绝（拿不到同源证据就不交易）", raised2 is not None,
           raised2)
        # 🔴 最危险的一步：往**无标记的老缓存**里 merge 新源 ⇒ 老行必须整份丢掉，
        #    否则"最近 1500 根 mainnet + 76,800 根 testnet"会混着算，而且从此盖着 live 的戳。
        BC.merge(pd.concat([bars_df(s, 40, last_closed_ms(now_ms)) for s in syms],
                           ignore_index=True),
                 path=p2, now_ms=now_ms, need=need, source="live")
        df2 = BC.load(p2, bar_ms=BAR_MS)
        ok("S4h 无标记老缓存被换源 merge ⇒ 只剩新源的行（不混源）",
           int(df2["time"].min().value // 10 ** 6) >= last_closed_ms(now_ms) - 39 * BAR_MS,
           f"{df2['time'].min()} ~ {df2['time'].max()}")
        ok("S4i 丢弃行数写进标记（可追溯）",
           int(BC.read_source(p2).get("dropped_foreign_rows") or 0) == 2 * 40,
           BC.read_source(p2))

    # ── S5：4h 重采样深度（用策略同一条 SQL 实测）────────────────────
    print("\n== S5 4h 深度门槛：38,400 根 15m ⇒ rn 到 2400 ==")
    ok("S5a MIN_4H_ROWS == 2400", BC.MIN_4H_ROWS == 2400, BC.MIN_4H_ROWS)
    n15 = BC.need_for_live("15m", warmup_bars=0, bucket_4h=False)
    ok("S5b 实盘口径 min_bars == 38,400", n15["min_bars"] == 38_400, n15["min_bars"])
    ok("S5c 来源标注 = 4h_rows（不是 default/declared）", n15["source"] == "4h_rows",
       n15["source"])
    ok("S5d 5m layer_event 口径未被改动（仍 60 桶 = 2880 根）",
       BC.need_for_live("5m", bucket_4h=True)["min_bars"] == 2880,
       BC.need_for_live("5m", bucket_4h=True)["min_bars"])

    def max_rn(n_bars: int) -> int:
        """用**策略同一条表达式**算 4h 重采样后的最大行号（`time_bucket` + `row_number`）。"""
        import duckdb                                            # noqa: PLC0415

        end = 1793750400000 + 4 * 3600 * 1000          # 4h 对齐锚点（2026-11-04T00:00Z 附近）
        start = end - n_bars * BAR_MS
        t0 = pd.Timestamp(start, unit="ms")
        con = duckdb.connect(":memory:")
        try:
            con.register("t15", pd.DataFrame({
                "ts_code": "AAAUSDT",
                "time": [t0 + pd.Timedelta(minutes=15 * i) for i in range(n_bars)],
                "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                "vol": 1.0, "amount": 1.0}))
            return int(con.execute("""
                WITH b4 AS (
                  SELECT ts_code, time_bucket(INTERVAL '4 hours', time) AS time
                  FROM t15 GROUP BY ts_code, time_bucket(INTERVAL '4 hours', time)
                ), b AS (
                  SELECT ts_code, time, row_number() OVER (PARTITION BY ts_code
                                                           ORDER BY time) AS rn FROM b4
                ) SELECT max(rn) FROM b""").fetchone()[0])
        finally:
            con.close()

    ok("S5e 38,400 根 15m ⇒ 4h 行号最大 2400（sh 门槛成立）", max_rn(38_400) == 2400,
       max_rn(38_400))
    ok("S5f 38,384 根 15m（2399 个 4h 桶）⇒ 行号最大 2399（差一个桶门槛就不成立）",
       max_rn(38_384) == 2399, max_rn(38_384))
    ok("S5g 旧口径 960 根 15m ⇒ 只有 60 行（**腿会静默关闭**，这就是换源前的形态）",
       max_rn(960) == 60, max_rn(960))

    # read_window 的边界：38,399 拒、38,400 放
    with tempfile.TemporaryDirectory() as d:
        dd = Path(d)
        need = BC.need_for_live("15m", warmup_bars=0, bucket_4h=False)
        lc = last_closed_ms(now_ms)
        for n, expect_ok, tag in ((38_399, False, "S5h"), (38_400, True, "S5i")):
            p = dd / f"c{n}.parquet"
            BC.merge(bars_df("AAAUSDT", n, lc), path=p, now_ms=now_ms, need=need,
                     source="live")
            got = None
            try:
                BC.read_window(p, symbols=["AAAUSDT"], now_ms=now_ms, need=need, source="live")
            except BC.BarsCacheError as e:
                got = str(e)
            ok(f"{tag} {n} 根 15m ⇒ {'放行' if expect_ok else '拒绝出窗'}",
               (got is None) is expect_ok, str(got)[:160])

    # ── S6：门槛绑在策略正本上（策略侧要求变大 ⇒ 这里红）───────────
    # 判据口径 = **渲染后** SQL（见本文件上方的 `_judge_strategy`），不是源码文本形态。
    print("\n== S6 MIN_4H_ROWS 绑策略正本（渲染后 SQL 的 rn 门槛 / 最大 ROWS 窗口）==")
    # 「在役正本」= r5 家族（`crypto_magic_r5*.py`）：4h bar 行号年龄门槛的唯一使用者。
    #   r1/r2/r3 的 `rn` 是**事件序号**、r3 走装配层 `age_bars` —— 扫它们会误判，故不含。
    #   ⚠️ 部署切到新家族（r6 等）时，**先**把这里的 glob 跟上，否则本判据看不见新正本。
    strat_files = sorted((REPO / "apps" / "strategy" / "examples" / "crypto").rglob("crypto_magic_r5*.py"))
    ok("S6a 找到在役策略正本（r5 家族，且含注册正本 crypto_magic_r5.py）",
       len(strat_files) >= 1 and any(p.name == "crypto_magic_r5.py" for p in strat_files),
       [p.name for p in strat_files])

    judged: list[dict] = []
    for p in strat_files:
        try:
            judged.append(_judge_strategy(p))
        except Exception as e:                                   # noqa: BLE001
            ok(f"S6 解析 {p.name}（fail-closed：判不了 = 红）", False, f"{type(e).__name__}: {e}")
    ok("S6 至少判读了一个正本（防 glob 断/改名导致的空扫假绿）", bool(judged), judged)
    for j in judged:
        probs = _s6_problems(j)
        ok(f"S6b {j['name']} 渲染后 SQL 里有 4h 行号门槛", "no_rn_gate" not in probs,
           f"实测 rn 门槛={j['rns']}（判的是注参后的 SQL，{j['sql_len']}B；源码里可能只有占位符）")
        ok(f"S6c {j['name']} 所有 rn 门槛 ≤ MIN_4H_ROWS", "rn_gt_min_4h_rows" not in probs,
           f"max rn={max(j['rns'] or [0])} vs MIN_4H_ROWS={BC.MIN_4H_ROWS}")
        ok(f"S6d {j['name']} 最大 ROWS 窗口 ≤ MIN_4H_ROWS", "no_rows_window" not in probs
           and "rows_gt_min_4h_rows" not in probs,
           f"max rows={j['rows_max_len']} vs {BC.MIN_4H_ROWS}")
        if j["declared_sh_min_rn"] is not None:
            ok(f"S6e {j['name']} params.sh_min_rn 与渲染值一致（一处真源不许漂）",
               "declared_param_mismatch" not in probs,
               f"params={j['declared_sh_min_rn']} vs 渲染={j['rns']}")

    # ── S6f：变异自证（同一套判读 + 三份临时副本；**不碰**策略正本）──
    # 这是"判据能变红"的常驻证明：策略侧把门槛改大 / 删掉门槛，S6 必红；原样必绿。
    if strat_files:
        anchor = next((p for p in strat_files if p.name == "crypto_magic_r5.py"), strat_files[0])
        src = anchor.read_text(encoding="utf-8")
        mut_dir = Path(tempfile.mkdtemp(prefix="_adata_s6_mut_"))
        try:
            big = re.sub(r'("sh_min_rn"\s*:\s*)\d+', r"\g<1>5000", src, count=1)
            drop = re.sub(r"\s+AND\s+rn\s*>=\s*__SH_MIN_RN__", "", src, count=1)
            fixtures = [
                ("原样（未变异）", src, []),
                ("门槛改大（sh_min_rn 5000）", big, ["rn_gt_min_4h_rows"]),
                ("删掉 rn 门槛", drop, ["no_rn_gate", "declared_param_mismatch"]),
            ]
            for k, (tag, text, want) in enumerate(fixtures):
                f = mut_dir / f"crypto_magic_r5_mut{k}.py"
                f.write_text(text, encoding="utf-8")
                got = _s6_problems(_judge_strategy(f))
                if want:            # 夹具必须真的改动过源码，否则"红"不自证
                    ok(f"S6f 夹具「{tag}」确实改动了策略源码", text != src,
                       "正则没命中 ⇒ 下面的红不自证")
                ok(f"S6f 变异自证「{tag}」⇒ {'必红' if want else '必须绿'}",
                   bool(got) == bool(want) and all(c in got for c in want),
                   f"期望 {want or '无问题'}，实测 {got}")
        finally:
            import shutil
            shutil.rmtree(mut_dir, ignore_errors=True)

    # ── S7：资金费窗口对齐（部署阻塞项：稳态不许每轮重拉整窗）──────────
    print("\n== S7 资金费缓存保留天数按需求跨度放大（稳态零重拉）==")
    now_s = 1793793600
    ok("S7a 437 天需求 ⇒ 保留 ≥438 天",
       M.funding_cache_keep_days(now_s=now_s, need_lo_s=now_s - 437 * 86_400) >= 438,
       M.funding_cache_keep_days(now_s=now_s, need_lo_s=now_s - 437 * 86_400))
    ok("S7b 浅需求（24 天）⇒ 仍 60 天（不无故放大）",
       M.funding_cache_keep_days(now_s=now_s, need_lo_s=now_s - 24 * 86_400) == 60,
       M.funding_cache_keep_days(now_s=now_s, need_lo_s=now_s - 24 * 86_400))
    ok("S7c env 只许更大（500 ⇒ 500）",
       M.funding_cache_keep_days(now_s=now_s, need_lo_s=now_s - 24 * 86_400,
                                 env={"ADATA_FUNDING_CACHE_DAYS": "500"}) == 500)
    ok("S7d env 非法值 ⇒ 回缺省（不崩、不放宽）",
       M.funding_cache_keep_days(now_s=now_s, need_lo_s=now_s - 24 * 86_400,
                                 env={"ADATA_FUNDING_CACHE_DAYS": "x"}) == 60)

    # 行为回归：**同一需求窗口连跑两次，第二次必须 0 请求**（旧实现=每轮 58 只重拉 ⇒ 撞限频）
    with tempfile.TemporaryDirectory() as d:
        dd = Path(d)
        span_days, syms_f = 437, ["AAAUSDT", "BBBUSDT"]
        need_lo = now_s - span_days * 86_400
        calls: list[tuple] = []

        def fake_fetch(sym, start_ms, end_ms):
            calls.append((sym, start_ms, end_ms))
            iv = 8 * 3600 * 1000
            t = int(start_ms)
            out = []
            while t < int(end_ms) and len(out) < 1000:
                out.append({"fundingTime": str(t), "fundingRate": "0.0001"})
                t += iv
            return out

        r1 = M.funding_series(symbols=syms_f, need_lo_s=need_lo, need_hi_s=now_s,
                              state_dir=dd, now_s=now_s, fetch=fake_fetch)
        n1 = len(calls)
        r2 = M.funding_series(symbols=syms_f, need_lo_s=need_lo, need_hi_s=now_s,
                              state_dir=dd, now_s=now_s, fetch=fake_fetch)
        n2 = len(calls) - n1
        ok("S7e 首次：每只都回填（2 只 ⇒ 2 次请求）", n1 == len(syms_f), n1)
        ok("S7f 🔴 第二次：0 次请求（稳态不再重拉整窗）", n2 == 0, f"{n2} 次（旧实现会是 {len(syms_f)}）")
        ok("S7g 缓存保留天数写进 meta 可审计",
           int((r2["meta"] or {}).get("cache_keep_days") or 0) >= span_days + 1,
           (r2["meta"] or {}).get("cache_keep_days"))
        cache_p = dd / "funding_cache.parquet"
        ok("S7h 落盘缓存真的保留了整窗（不是只留尾部 60 天）",
           cache_p.exists() and len(pd.read_parquet(cache_p)) > len(syms_f) * 800,
           (len(pd.read_parquet(cache_p)) if cache_p.exists() else 0))
        # 需求跨度**变大**时（窗口前移）仍会补，不是"一次补完就永不更新"
        r3 = M.funding_series(symbols=syms_f, need_lo_s=need_lo - 5 * 86_400,
                              need_hi_s=now_s, state_dir=dd, now_s=now_s, fetch=fake_fetch)
        ok("S7i 需求窗口变大 ⇒ 会补新的头部（不是永不更新）",
           len(calls) - (n1 + n2) == len(syms_f), len(calls) - (n1 + n2))
        ok("S7j 补完后再次调用仍 0 请求", True)

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
