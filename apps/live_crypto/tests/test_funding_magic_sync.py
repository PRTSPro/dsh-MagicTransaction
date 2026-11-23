# -*- coding: utf-8 -*-
r"""test_funding_magic_sync.py —— magic 引擎也必须推进**资金费入账**（REQ-20261115-05）。

## 要防的事故形态（2026-11-06 ~ 11-15 实测，真发生过）

`sync_funding` 的**唯一调用点**是 `tick.run_tick`（`tick.py:833`），而生产跑的是
`ADATA_CRYPTO_MODE=magic` —— `magic.run_round` 只调 `sync_fills`，**从不调 `sync_funding`**
⇒ 自 2026-11-06 切到 magic 后资金费**永久停更**：

* `funding` 表末行停在 `2026-11-05T08:00Z`，而交易所侧已结算 15 笔、本地缺 13 笔（+0.7027 USDT）；
* 权益对账因此从恒差 **+0.5598** 翻成 **−0.5403**（2026-11-15T00:01:59 起）；
* `selfcheck` 13 条判据**全绿**、容器恒 `healthy` ⇒ **10 天无人发现**（靠人工查单才撞见）。

## 判据自查（哪一行改回去会红）

* 把 `magic.run_round` 里 `out["funding_sync"] = sync_funding(...)` 整段删掉 ⇒ **M1/M2/M4/M7 全红**；
* 把它挪到 bars 缓存段**之后**（三个 fail-closed 早退之后）⇒ **M1 变红**（本轮 bars 不可用）；
* 把 `tick.sync_funding` 里的 `_stamp_funding_ok(...)` 删掉 ⇒ **M2 变红**；
* 把 `selfcheck._check_funding_sync` 的"缺失 ⇒ 红"改成"缺失 ⇒ 绿" ⇒ **M6a 变红**。

## 环境真相（为什么能离线跑）

不联网、不读生产台账、不连服务器：交易所侧全部用 `_FakeExchange`（`klines` 一律返回空
⇒ 本轮必然走 `BARS_UNAVAILABLE` 早退），台账落在 `tempfile` 目录。`ADATA_STATE_DIR` 与
`UmClient` 在每个用例后恢复，避免污染同进程的其它测试。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import magic as M                                    # noqa: E402
from live_crypto import selfcheck as SC                              # noqa: E402
from live_crypto import tick as T                                    # noqa: E402

PASS = FAIL = 0
CRYPTO = _REPO / "apps" / "strategy" / "examples" / "crypto"
STRATEGY = CRYPTO / "magic" / "crypto_magic_r1_b.py"     # 生产同款三腿策略（只读文件，不联网）

#: 一次真实结算的时间（2026-11-15T00:00:00Z）与其 8 小时后的下一次结算
T0 = 1763164800000                              # 2026-11-15T00:00:00Z
T1 = T0 + 8 * 3600 * 1000                       # 2026-11-15T08:00:00Z


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


class _FakeExchange:
    """只实现"走到资金费段"所需的两条入口；`klines` 恒空 ⇒ 本轮必然 BARS_UNAVAILABLE。"""

    base_url = "https://fake.invalid"
    has_credentials = False

    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.income_calls: list[dict] = []
        self.boom: Exception | None = None

    def exchange_info(self):
        # 故意抛：`magic._filter_tradable` 取不到 exchangeInfo 就**原样放行**（不误杀）
        raise RuntimeError("test: 不提供 exchangeInfo")

    def _request(self, method, path, pairs=(), *, signed=True, weight=None, **kw):  # noqa: ARG002
        if path == "/fapi/v1/klines":
            return []                 # 没有行情 ⇒ 本轮走 BARS_UNAVAILABLE 早退（不联网、不 sleep）
        raise AssertionError(f"_FakeExchange 没实现 {path}")

    def income(self, **kw):
        self.income_calls.append(dict(kw))
        if self.boom is not None:
            raise self.boom
        return list(self.rows)


def _funding_stats(db: Path) -> tuple[int, str | None]:
    """读台账 `funding` 表的 (行数, max(ts))。

    ⚠️ 台账文件不存在 ⇒ 返回 `(0, None)`（= 一行都没记），**不是**抛异常：
    资金费段被摘掉时 `Ledger._con()` 根本不会被调用，duckdb 文件压根不会创建，
    这里若直接 `connect` 会让整个用例文件崩掉、后面的断言全看不到（红法验证就测不出条数）。
    """
    import duckdb

    if not Path(db).exists():
        return 0, None
    con = duckdb.connect(str(db), read_only=True)
    try:
        n, mx = con.execute("SELECT count(*), max(ts) FROM funding").fetchone()
        return int(n), (str(mx) if mx else None)
    finally:
        con.close()


def _settle(symbol: str, amount: str, tran_id: int, when_ms: int) -> dict:
    return {"symbol": symbol, "incomeType": "FUNDING_FEE", "income": amount,
            "tranId": tran_id, "time": when_ms, "asset": "USDT"}


def _run_round(td: str, fake: _FakeExchange, now_ms: int) -> dict:
    """在 `td` 作 state 目录、`fake` 作交易所的前提下跑一轮 magic。"""
    import live_crypto.binance_um as bum

    orig_cls = bum.UmClient
    orig_st = os.environ.get("ADATA_STATE_DIR")
    os.environ["ADATA_STATE_DIR"] = td
    bum.UmClient = lambda *a, **kw: fake          # noqa: ARG005  —— 执行/取数两个客户端都换成假
    try:
        return M.run_round(env="testnet", strategy_path=str(STRATEGY), now_ms=now_ms)
    finally:
        bum.UmClient = orig_cls
        if orig_st is None:
            os.environ.pop("ADATA_STATE_DIR", None)
        else:
            os.environ["ADATA_STATE_DIR"] = orig_st


def test_magic_syncs_funding():
    print("=== M 资金费入账在 magic 路径上也要跑（REQ-20261115-05）===")
    rows0 = [_settle("BTCUSDT", "0.27897088", 770001, T0)]
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        db = st / "ledger.duckdb"
        fake = _FakeExchange(rows0)

        # ── M1 本轮交易路径 fail-closed，但资金费**照样记账** ──
        out = _run_round(td, fake, T0)
        fs = out.get("funding_sync") or {}
        _check("M1a 本轮确实走了 fail-closed 早退（BARS_UNAVAILABLE）—— 否则这条用例测不到东西",
               out.get("code") == "BARS_UNAVAILABLE", f"code={out.get('code')}")
        _check("M1b 交易路径早退，资金费**仍然**入账成功（ok=True, added=1）",
               fs.get("ok") is True and fs.get("added") == 1, str(fs))
        _check("M1c 台账 `funding` 表里有这 1 行",
               _funding_stats(db)[0] == 1, str(_funding_stats(db)))
        _check("M1d 只请求 `FUNDING_FEE` 类型（不把其它流水混进来）",
               bool(fake.income_calls) and fake.income_calls[0].get("income_type") == "FUNDING_FEE",
               str(fake.income_calls[:1]))

        # ── M2 同步水位（C14 的数据源）被刷新 ──
        ok_file = st / T.FUNDING_OK_FILE
        _check("M2 水位文件 `funding_sync_ok_at` = 本轮 now（C14 靠它判活）",
               ok_file.exists() and ok_file.read_text(encoding="utf-8").strip() == str(T0),
               ok_file.read_text(encoding="utf-8") if ok_file.exists() else "文件不存在")

        # ── M3 幂等：同一 now 再跑一轮 ⇒ 行数不变 ──
        out3 = _run_round(td, fake, T0)
        _check("M3a 同一时刻重跑 ⇒ 新增 0（`tran_id` 去重，不重复记账）",
               (out3.get("funding_sync") or {}).get("added") == 0,
               str(out3.get("funding_sync")))
        _check("M3b 行数仍是 1（幂等，没有把同一笔记两遍）",
               _funding_stats(db)[0] == 1, str(_funding_stats(db)))

        # ── M4 停更 8h 后新结算 ⇒ max(ts) 必须推进（这条是"能变红"的主判据） ──
        fake.rows = rows0 + [_settle("ETHUSDT", "0.04652807", 770002, T1)]
        before_n, before_max = _funding_stats(db)
        out4 = _run_round(td, fake, T1)
        after_n, after_max = _funding_stats(db)
        _check("M4a 8 小时后新结算被入账（行数 +1）",
               after_n == before_n + 1, f"{before_n} → {after_n}")
        _check("M4b `max(ts)` 推进到新结算（资金费随结算周期持续增长）",
               after_max is not None and before_max is not None and after_max > before_max,
               f"{before_max} → {after_max}")
        _check("M4c 这一轮的水位推进到 T1",
               (st / T.FUNDING_OK_FILE).exists()
               and (st / T.FUNDING_OK_FILE).read_text(encoding="utf-8").strip() == str(T1),
               (st / T.FUNDING_OK_FILE).read_text(encoding="utf-8")
               if (st / T.FUNDING_OK_FILE).exists() else "文件不存在")

        # ── M5 拉取失败 ⇒ 整轮不被打死、失败可见、账不变 ──
        n_before = _funding_stats(db)[0]
        fake.boom = RuntimeError("network down")
        out5 = _run_round(td, fake, T1 + 60_000)
        fs5 = out5.get("funding_sync") or {}
        _check("M5a 资金费失败**不打死整轮**（仍返回 out，且仍走到交易路径的早退）",
               isinstance(out5, dict) and out5.get("code") == "BARS_UNAVAILABLE",
               f"code={out5.get('code') if isinstance(out5, dict) else out5!r}")
        _check("M5b 失败**可见**：`funding_sync.ok=False` 且带 error（不许静默）",
               fs5.get("ok") is False and "network down" in str(fs5.get("error")), str(fs5))
        _check("M5c 失败时账不变（没写半截）",
               _funding_stats(db)[0] == n_before, f"{n_before} → {_funding_stats(db)[0]}")
        fake.boom = None

        # ── M7 轮明细里能看见资金费（停摆 10 天时轮日志里一个字都没有，就是这个缺陷） ──
        lines = (st / "magic_rounds.jsonl").read_text(encoding="utf-8").splitlines()
        recs = [json.loads(x) for x in lines if x.strip()]
        _check("M7 轮明细带 `funding_sync` 摘要（ok/added/funding_total）",
               bool(recs) and isinstance(recs[-1].get("funding_sync"), dict)
               and "ok" in recs[-1]["funding_sync"] and "added" in recs[-1]["funding_sync"],
               str(recs[-1].get("funding_sync") if recs else None))


def test_c14_funding_sync():
    print("=== C14 资金费同步（selfcheck 判据：缺失红 / 停摆红 / 新鲜绿）===")
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        now = T0
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M6a 水位缺失 ⇒ **红**（从未成功同步；2026-11-06~11-15 停摆即此类）",
               ok is False and "从未成功同步" in detail, detail)

        (st / T.FUNDING_OK_FILE).write_text(str(now - 3 * 3600 * 1000), encoding="utf-8")
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M6b 水位在 3 小时前（> 上限 2h）⇒ **红**（停摆）",
               ok is False and "停摆" in detail, detail)

        (st / T.FUNDING_OK_FILE).write_text(str(now - 5 * 60 * 1000), encoding="utf-8")
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M6c 水位在 5 分钟前 ⇒ **绿**（magic 慢路径 15m 一轮）",
               ok is True, detail)

        (st / T.FUNDING_OK_FILE).write_text("not-a-number", encoding="utf-8")
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M6d 水位内容读不懂 ⇒ **红**（fail-closed，不许当绿）", ok is False, detail)

        # 🔴 反证：空仓（funding 表 0 行）也必须是绿 —— 用 `max(funding.ts)` 当判据会假红
        (st / T.FUNDING_OK_FILE).write_text(str(now), encoding="utf-8")
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M6e 空仓（没有资金费流水）也是绿 —— 水位与有没有流水无关（防假红）",
               ok is True and _funding_rows(st) == 0, f"{detail} / rows={_funding_rows(st)}")

        # 🔴 2026-11-15 自查补（假红反证）：资金费同步挂在 magic **慢路径**上，节奏 = 策略周期。
        #    挂 4h 策略时"每 4 小时同步一次"是**正常**的 ⇒ 写死 2h 上限会天天假红。
        (st / "active_strategy.json").write_text(json.dumps({"interval": "4h"}), encoding="utf-8")
        (st / T.FUNDING_OK_FILE).write_text(str(now - 3 * 3600 * 1000), encoding="utf-8")
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M7a 4h 策略 + 水位 3 小时前 ⇒ **绿**（上限随周期推到 8.25h，防假红）",
               ok is True and "8.25" in detail, detail)

        (st / T.FUNDING_OK_FILE).write_text(str(now - 9 * 3600 * 1000), encoding="utf-8")
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M7b 4h 策略 + 水位 9 小时前（> 8.25h）⇒ **红**（真停摆照样抓得住）",
               ok is False and "停摆" in detail, detail)

        (st / "active_strategy.json").write_text(json.dumps({"interval": "??"}), encoding="utf-8")
        (st / T.FUNDING_OK_FILE).write_text(str(now - 3 * 3600 * 1000), encoding="utf-8")
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M7c 指针 interval 读不懂 ⇒ 退回 2h 下限 ⇒ 3 小时前仍红（fail-closed）",
               ok is False and "停摆" in detail, detail)

        (st / "active_strategy.json").unlink()
        (st / T.FUNDING_OK_FILE).write_text(str(now - 30 * 60 * 1000), encoding="utf-8")
        ok, detail = SC._check_funding_sync(st, now_ms=now)          # noqa: SLF001
        _check("M7d 没有指针（首次部署/指针还没写）⇒ 2h 下限，30 分钟前绿", ok is True, detail)


def _funding_rows(st: Path) -> int:
    """该 state 目录里有没有台账（没有 = 空仓，`funding` 表 0 行）。"""
    db = Path(st) / "ledger.duckdb"
    return _funding_stats(db)[0] if db.exists() else 0


def main() -> int:
    print(f"=== 资金费在 magic 路径上的入账 + C14 判据 · python {sys.version.split()[0]} ===\n")
    t0 = time.time()
    test_magic_syncs_funding()
    test_c14_funding_sync()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL （{time.time() - t0:.1f}s） ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
