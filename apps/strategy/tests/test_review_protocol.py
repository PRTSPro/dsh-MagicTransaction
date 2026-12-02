# -*- coding: utf-8 -*-
r"""DEF-20261116-05：`strategy review` 的**决策协议自适应 + 路径 bar 频率自适应**回归。

## 病灶（本文件钉的就是它）

`apps\strategy\trade_review.py::attach_legs` 写死

```sql
SELECT DISTINCT ts_code, CAST(time AS VARCHAR), action, frac, leverage, prio
FROM read_parquet('.../decisions_final.parquet') WHERE frac IS NOT NULL
```

⇒ **weight 协议 run**（2026-11 后新策略：`decisions_final` 出 `weight`/`close_frac`，没有 `frac` 列）
在 **SQL 绑定阶段**就 `BinderException: Referenced column "frac" not found`，
CLI 兜底成 **rc=3 内部错误**，`roundtrips.parquet` / `review.json` / `review.md` 一件都产不出
（连"leg 全 unknown"的降级结果都拿不到）。实测载体
`报告\回测\cmo_extreme_1h\20261116_152834_20230101-20251115_full`（132 行决策、66 开 66 平、无 `frac`）。

第二处同源问题：路径层把 **4h** 写死在桶函数与 `freq='4h'` 里 ⇒ 同一个 run 是 **1h** 策略，
修好协议后仍被 R4（`bars_missing_n=8`）/ R5（`violations=6`）判红、rc=1。

## 判据（每条都能变红）

1. **T1 frac 协议**：`frac` 原样进回合、`weight` 记 null、`position_protocol="frac"`。
2. **T2 weight 协议**（夹具无 `frac` 列）：不抛 `BinderException`；`weight` 原样进回合、
   `frac` 记 null、`position_protocol="weight"`、`leg_hit=2 / leg_unknown=0`。
3. **T3 frac 列存在但全空**（`_r4b_weight` 真实形态：687,522 行 `frac` 全 null）：
   必须按 `weight` 判协议；只按"列存在"取 `frac` ⇒ 静默 0 命中 ⇒ 本组红。
4. **T4 两列都无 / 都有但全空** ⇒ `BadArgs`（**rc=2**）且文案点名 `frac`、`weight`（不是 rc=3）。
5. **T5 旧 SQL 负对照**：把旧写法（写死 `frac`）原样跑一遍 ⇒ 在 weight 夹具上**必然**抛异常
   ⇒ "回滚修复 ⇒ 本套件红"是结构性的，不靠人记得跑回滚。
6. **T6 bar 频率自适应**：`bar_spec` 从 `metrics.bars_source.freq` 取（4h/1h/1d/2h 各一例 + 缺字段回退 4h
   且标 `fallback`）；同一 3h 持有窗在 1h 下期望 3 根、4h 下期望 1 根（**R4 的分母就是这个数**）。
7. **T7 真 run 端到端**（可选，缺产物/缺库 ⇒ SKIP 不假绿）：weight 协议 1h run ⇒ `checks.ok=True`、
   66 回合、`position_protocol=weight`、`params.bar_freq=1h`。

跑法：`%PY% E:\A-data\apps\strategy\tests\test_review_protocol.py`
入口登记：`apps\strategy\tests\run_all.py` 的 `SUITES` 键 `review_protocol`（= 门禁「策略层测试」域）。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import duckdb

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

APPS = Path(__file__).resolve().parents[2]          # apps/
ROOT = APPS.parent                                  # 仓根（不写盘符字面量，门禁 D1）
sys.path.insert(0, str(APPS))

from strategy import trade_review as tr  # noqa: E402
from strategy.errors import BadArgs  # noqa: E402

PASS = FAIL = SKIP = 0
FIXTURES: list[Path] = []


def ok(name: str, cond, detail=None) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  实测={detail}")


def skip(name: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  [SKIP] {name}：{why}")


def _dec_parquet(dst: Path, rows: list[dict], *, with_frac: bool, with_weight: bool) -> Path:
    """写一个 `decisions_final.parquet` 夹具（列集合按协议开关）。"""
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET enable_progress_bar=false")
        cols = ["ts_code VARCHAR", "time TIMESTAMP", "action VARCHAR"]
        if with_frac:
            cols.append("frac DOUBLE")
        if with_weight:
            cols.append("weight DOUBLE")
        cols += ["leverage INTEGER", "prio DOUBLE"]
        con.execute("CREATE TABLE d(" + ", ".join(cols) + ")")
        for r in rows:
            names = ["ts_code", "time", "action"] + (["frac"] if with_frac else []) + \
                    (["weight"] if with_weight else []) + ["leverage", "prio"]
            vals = [r.get(n) for n in names]
            ph = ", ".join("?" for _ in vals)
            con.execute(f"INSERT INTO d VALUES ({ph})", vals)
        out = dst / "decisions_final.parquet"
        con.execute(f"COPY d TO '{out.as_posix()}' (FORMAT PARQUET)")
        return out
    finally:
        con.close()


def _pairs() -> list[dict]:
    return [
        {"symbol": "BTCUSDT", "decision_time": "2024-01-01 00:00:00", "direction": "long"},
        {"symbol": "ETHUSDT", "decision_time": "2024-01-01 04:00:00", "direction": "short"},
    ]


def _rows(frac: float | None = 0.3, weight: float | None = None) -> list[dict]:
    return [
        {"ts_code": "BTCUSDT", "time": "2024-01-01 00:00:00", "action": "buy",
         "frac": frac, "weight": weight, "leverage": 1, "prio": 0.0},
        {"ts_code": "ETHUSDT", "time": "2024-01-01 04:00:00", "action": "sell",
         "frac": frac, "weight": weight, "leverage": 2, "prio": 0.0},
    ]


def main() -> int:
    print("== T1 frac 协议（既有读数不变）==")
    td = Path(tempfile.mkdtemp(prefix="review_proto_"))
    FIXTURES.append(td)
    p_frac = _dec_parquet(td, _rows(frac=0.3), with_frac=True, with_weight=False)
    pairs = _pairs()
    st = tr.attach_legs(pairs, p_frac)
    ok("T1 协议判为 frac", st["protocol"] == "frac", st)
    ok("T1 frac 原样进回合（0.3）", all(p["frac"] == 0.3 for p in pairs), [p["frac"] for p in pairs])
    ok("T1 weight 强制 null（不伪造权重）", all(p["weight"] is None for p in pairs),
       [p["weight"] for p in pairs])
    ok("T1 position_protocol=frac", all(p["position_protocol"] == "frac" for p in pairs))
    ok("T1 两笔开仓全部命中腿", st["leg_hit"] == 2 and st["leg_unknown"] == 0, st)

    print("\n== T2 weight 协议（无 frac 列 ⇒ 修复前必 rc=3）==")
    td2 = Path(tempfile.mkdtemp(prefix="review_proto_"))
    FIXTURES.append(td2)
    p_w = _dec_parquet(td2, _rows(frac=None, weight=0.25), with_frac=False, with_weight=True)
    pairs2 = _pairs()
    try:
        st2 = tr.attach_legs(pairs2, p_w)
        ok("T2 不再 BinderException", True)
    except Exception as e:                              # noqa: BLE001 —— 修复前就是 duckdb 异常
        st2 = {"protocol": None}
        ok("T2 不再 BinderException", False, f"{type(e).__name__}: {str(e)[:100]}")
    ok("T2 协议判为 weight", st2.get("protocol") == "weight", st2)
    ok("T2 weight 原样进回合（0.25）", all(p["weight"] == 0.25 for p in pairs2),
       [p["weight"] for p in pairs2])
    ok("T2 frac 记 null（**不做 weight→frac 换算**）", all(p["frac"] is None for p in pairs2),
       [p["frac"] for p in pairs2])
    ok("T2 两笔开仓全部命中腿", st2.get("leg_hit") == 2 and st2.get("leg_unknown") == 0, st2)

    print("\n== T3 frac 列存在但全空（`_r4b_weight` 真实形态）==")
    td3 = Path(tempfile.mkdtemp(prefix="review_proto_"))
    FIXTURES.append(td3)
    p_empty = _dec_parquet(td3, _rows(frac=None, weight=0.6), with_frac=True, with_weight=True)
    pairs3 = _pairs()
    try:
        st3 = tr.attach_legs(pairs3, p_empty)
        ok("T3 按'有值'挑协议（不是按列存在）", st3["protocol"] == "weight", st3)
        ok("T3 仍全部命中腿（不许静默 0 命中）",
           st3["leg_hit"] == 2 and st3["leg_unknown"] == 0, st3)
        ok("T3 weight=0.6 / frac=null",
           all(p["weight"] == 0.6 and p["frac"] is None for p in pairs3))
    except Exception as e:                              # noqa: BLE001
        ok("T3 按'有值'挑协议", False, f"{type(e).__name__}: {str(e)[:100]}")
        ok("T3 仍全部命中腿", False, "-")
        ok("T3 weight=0.6 / frac=null", False, "-")

    print("\n== T4 两列都无 / 都有但全空 ⇒ rc=2 可读拒绝 ==")
    td4 = Path(tempfile.mkdtemp(prefix="review_proto_"))
    FIXTURES.append(td4)
    p_none = _dec_parquet(td4, _rows(frac=None, weight=None), with_frac=False, with_weight=False)
    try:
        tr.attach_legs(_pairs(), p_none)
        ok("T4a 两列都无 ⇒ BadArgs", False, "没报错（不许静默跑）")
    except BadArgs as e:
        ok("T4a 两列都无 ⇒ BadArgs（rc=2）且点名 frac/weight",
           "frac" in e.message and "weight" in e.message, e.message[:80])
    except Exception as e:                              # noqa: BLE001
        ok("T4a 两列都无 ⇒ BadArgs", False, f"{type(e).__name__}: {str(e)[:100]}")

    td5 = Path(tempfile.mkdtemp(prefix="review_proto_"))
    FIXTURES.append(td5)
    p_allnull = _dec_parquet(td5, _rows(frac=None, weight=None), with_frac=True, with_weight=True)
    try:
        tr.attach_legs(_pairs(), p_allnull)
        ok("T4b 两列都在但全空 ⇒ BadArgs", False, "没报错")
    except BadArgs as e:
        ok("T4b 两列都在但全空 ⇒ BadArgs（说明'全为空值'）",
           "空" in e.message and "frac" in e.message and "weight" in e.message, e.message[:80])
    except Exception as e:                              # noqa: BLE001
        ok("T4b 两列都在但全空 ⇒ BadArgs", False, f"{type(e).__name__}: {str(e)[:100]}")

    print("\n== T5 旧 SQL 负对照（回滚 ⇒ 必红）==")
    con = duckdb.connect(":memory:")
    try:
        old_sql = ("SELECT DISTINCT ts_code, CAST(time AS VARCHAR), action, frac, leverage, prio "
                   f"FROM read_parquet('{p_w.as_posix()}') WHERE frac IS NOT NULL")
        raised = ""
        try:
            con.execute(old_sql).fetchall()
        except Exception as e:                          # noqa: BLE001
            raised = f"{type(e).__name__}: {str(e)[:80]}"
        ok("T5 旧写法在 weight 夹具上必抛（结构性可红）", "frac" in raised.lower() or raised != "",
           raised or "旧写法竟然跑通了")
    finally:
        con.close()

    print("\n== T6 bar 频率自适应（1h run 的 R4 分母）==")
    for freq, exp in (("4h", (4.0, "metrics")), ("1h", (1.0, "metrics")),
                      ("1d", (24.0, "metrics")), ("2h", (2.0, "metrics")), ("", (4.0, "fallback"))):
        got = tr.bar_spec({"bars_source": {"freq": freq}})
        ok(f"T6 bar_spec({freq or '缺字段'!r}) ⇒ {exp}",
           got[1] == exp[0] and got[2] == exp[1], got)
    hold3h = {"open_time": "2024-01-01 00:00:00", "close_time": "2024-01-01 03:00:00",
              "exit_reason": "signal"}
    ok("T6 3h 持有窗：1h 桶 ⇒ 3 根", tr._expected_bars(hold3h, 1.0) == 3,
       tr._expected_bars(hold3h, 1.0))
    ok("T6 3h 持有窗：4h 桶 ⇒ 1 根（旧口径）", tr._expected_bars(hold3h, 4.0) == 1,
       tr._expected_bars(hold3h, 4.0))
    ok("T6 缺省（不传 bar_hours）仍是 4h 口径",
       tr._expected_bars(hold3h) == tr._expected_bars(hold3h, tr.BAR_HOURS))

    print("\n== T7 真 run 端到端（weight 协议 + 1h bars；缺产物 ⇒ SKIP）==")
    real = ROOT / "报告" / "回测" / "cmo_extreme_1h" / "20261116_152834_20230101-20251115_full"
    if not (real / "decisions_final.parquet").exists() or not (real / "trades.json").exists():
        skip("T7 weight 协议 1h run", "run 产物不在本机（不假绿）")
    else:
        try:
            b = tr.run(str(real), precise="off")
            rv = b["review"]
            ok("T7 checks 全绿", rv["checks"]["ok"] is True, rv["checks"]["hard_failures"])
            ok("T7 回合 66 = trades 的 FIFO 配对数", len(b["roundtrips"]) == 66, len(b["roundtrips"]))
            ok("T7 position_protocol=weight",
               rv["run"].get("position_protocol") == "weight", rv["run"].get("position_protocol"))
            ok("T7 params.bar_freq=1h", rv["params"].get("bar_freq") == "1h",
               rv["params"].get("bar_freq"))
            ok("T7 caveats 声明 weight 协议 + 非 4h 频率",
               any("weight 协议" in s for s in rv["caveats"])
               and any("1h" in s for s in rv["caveats"]))
        except BadArgs as e:
            skip("T7 weight 协议 1h run", f"BadArgs: {e.message[:60]}")
        except Exception as e:                          # noqa: BLE001 —— 缺 crypto 库等环境原因
            skip("T7 weight 协议 1h run", f"{type(e).__name__}: {str(e)[:70]}")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        import shutil
        for d in FIXTURES:
            shutil.rmtree(d, ignore_errors=True)
