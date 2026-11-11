# -*- coding: utf-8 -*-
r"""A 股成本开关（--commission-rate / --min-commission / --stamp-tax / --slippage-bp）回归 + 口径对拍。

## 为什么（2026-10-12）

A 股引擎此前把费率写死（let fees = None）⇒ **成本敏感性只能靠事后摊派估算**
（CHESHI 的 bt/stress.py 自承简化：用笔数反推成交额、成本均摊到每天、不改成交价/股数/拒单）。
加密域早已有开关（taker/maker/slippage/exit_fill），A 股这条是移植清单里最该补的缺口之一。

本套件钉住四件事（每条都能红）：

1. **不传 ⇒ 逐位不变**：显式传「缺省值本身」与完全不传，perf/trades/equity **逐字节相同**
   —— 这是加开关时的硬约束，也是「缺省值就是 pf_of 的 defaults」的证据；
2. **旗标真的生效且可算**：单变量对照 —— 佣金×2 ⇒ 费用×2（同一 qty）；滑点×2 ⇒ 成交价按
   (1+2bp)/(1+1bp) 抬升；零成本 ⇒ 费用 0 且成交价 = 原始收盘价；
3. **零成本 ≡ 无摩擦 oracle**：费用全关后，引擎权益与 returns_oracle（不含费用）**逐点**一致
   —— 连成交日都不再需要跳过（原对拍必须跳过成交日，因为 oracle 没有费用模型）；
4. **异域 fail-closed**：pl 里的 fees 给到加密域 ⇒ bad_args；引擎侧 --market crypto
   带 --commission-rate ⇒ bad_args（A 股专属旗标不得被静默吃掉）。

跑法：cd E:\A-data\apps\strategy\tests; %PY% test_ashare_costs.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：判据描述里有 ⇒/✓ 等非 GBK
# 字符，**单独跑**（不经 run_all 的 PYTHONIOENCODING=utf-8）时 GBK 管道会崩在打印上。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

import duckdb  # noqa: E402
import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

from strategy import returns_oracle  # noqa: E402
from strategy.errors import BadArgs  # noqa: E402

EXE = r"E:\A-data\scripts\md_tools\target\release\strategy.exe"
BIZ = Path(r"E:\A-data\ducklake\catalog.db")
CODE = "600519.SH"
START, END = "20240102", "20240329"
TOL = 1e-12
DEFAULTS = {"commission_rate": 0.00025, "min_commission": 5.0,
            "stamp_tax": 0.0005, "slippage_bp": 1.0}

PASS = FAIL = 0

XSRC = """
CONFIG = {"name": "t_costs_ashare", "freq": "day", "universe": ["600519.SH"],
          "period": ["20240102", "20240329"],
          "fin_sql": "xcheck_ind.sql",
          "params": {"max_positions": 1, "size_fraction": 0.98}}
REQUIRES = {"fields": ["close"], "warmup_bars": 0}

def signals(ctx):
    # 只在窗口内买一次并一直持有：从第 2 根起恒为 1（首行无边沿，恒 1 不出下降沿）
    return ctx.sql_signal('''
      SELECT ts_code, time,
             CASE WHEN row_number() OVER (PARTITION BY ts_code ORDER BY time) >= 2
                  THEN 1 ELSE 0 END AS signal
      FROM bars
    ''')
"""


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _depfail(msg: str) -> int:
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print("结果：PASS=0 FAIL=0 SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print("结果：PASS=0 FAIL=1 SKIP=0")
    return 1


def main() -> int:
    if not Path(EXE).exists():
        return _depfail(f"引擎二进制不存在 {EXE}（先 build.py build --release）")
    if not BIZ.exists():
        return _depfail(f"业务层 lake 不存在 {BIZ}")

    from strategy.pipeline import run_backtest_pipeline

    tmp = Path(tempfile.mkdtemp(prefix="_adata_costs_"))
    spath = tmp / "s.py"
    spath.write_text(XSRC, encoding="utf-8", newline="")

    def run(fees, tag: str) -> dict:
        pl = {"strategy": str(spath), "bars": "lake", "out_dir": str(tmp / tag),
              "report_root": None, "start": START, "end": END,
              # 🔴 `keep_inputs`（DEF-20261027-04 同族）：本用例后面要读
              # `<out_dir>/inputs/bars.day.parquet` 复核成交价，而成功 run 之后
              # `pipeline._prune_run_inputs` 会删掉 bars/ind/entries（DEF-20261026-17）
              # ⇒ 不打开这个逃生口，判据就变成"文件不存在"的崩溃。
              "keep_inputs": True,
              "fill_mode": "next_close", "sell_fill": "close", "defer_max": 0,
              "capital": 1_000_000}
        if fees is not None:
            pl["fees"] = fees
        return run_backtest_pipeline(pl)

    print("== 1. 五组对照（不传 / 显式缺省 / 佣金×2 / 滑点×2 / 零成本）==")
    A = run(None, "a")                                        # 不传 ⇒ 引擎缺省
    B = run(dict(DEFAULTS), "b")                              # 显式传「缺省值本身」
    Cc = run({**DEFAULTS, "commission_rate": 0.0005}, "cc")   # 单变量：佣金×2
    Cs = run({**DEFAULTS, "slippage_bp": 2.0}, "cs")          # 单变量：滑点×2
    D = run({k: 0.0 for k in DEFAULTS}, "d")                  # 零成本
    for name, r in (("A", A), ("B", B), ("Cc", Cc), ("Cs", Cs), ("D", D)):
        print(f"       {name}: 成交 {len(r['trades_all'])} 笔  费用 {r['stats'].get('total_fees')}"
              f"  总收益 {r['perf']['total_return']:+.6f}")

    print("== 2. 不传 ⇒ 逐位不变（硬约束）==")
    for key, label in (("perf", "perf"), ("trades_all", "trades"), ("equity", "equity")):
        ja = json.dumps(A[key], sort_keys=True, default=str)
        jb = json.dumps(B[key], sort_keys=True, default=str)
        ok(f"{label} 逐字节相同（显式缺省 == 不传）", ja == jb,
           f"A={ja[:90]} | B={jb[:90]}")

    print("== 3. 旗标生效：单变量可算 ==")
    ta, tc, ts_, td = A["trades_all"][0], Cc["trades_all"][0], Cs["trades_all"][0], D["trades_all"][0]
    ok("前提：都是同一笔买入、同一 qty（尺寸不受费率影响）",
       len(A["trades_all"]) == 1 and ta["side"] == "buy"
       and ta["qty"] == tc["qty"] == ts_["qty"] == td["qty"],
       (ta["qty"], tc["qty"], ts_["qty"], td["qty"]))
    fee_a, fee_c = float(ta["fee"]), float(tc["fee"])
    ok("佣金×2 ⇒ 费用恰好 ×2（同 qty 同价，容差 0.011 = 落盘 2 位小数）",
       abs(fee_c - 2.0 * fee_a) <= 0.011, f"A={fee_a} Cc={fee_c}")
    gross = float(ta["qty"]) * float(ta["price"])
    ok("费用 == max(费率×成交额, 最低佣金)（复算一致）",
       abs(fee_a - max(0.00025 * gross, 5.0)) <= 0.011,
       f"fee={fee_a} 复算={max(0.00025 * gross, 5.0):.4f} gross={gross:.2f}")
    r_price = float(ts_["price"]) / float(ta["price"])
    want = (1 + 2.0 / 10000) / (1 + 1.0 / 10000)
    ok("滑点×2 ⇒ 成交价按 (1+2bp)/(1+1bp) 抬升（1e-6 内）",
       abs(r_price - want) < 1e-6, f"实测 {r_price:.10f} 期望 {want:.10f}")
    ok("零成本 ⇒ 费用 0", float(td["fee"]) == 0.0, td["fee"])
    bars_d = str(tmp / "d" / "inputs" / "bars.day.parquet")
    con = duckdb.connect(":memory:")
    d8 = str(td["date"]).replace("-", "")
    rc = con.execute(f"SELECT raw_close FROM read_parquet('{bars_d}') "
                     f"WHERE ts_code='{CODE}' AND d8='{d8}'").fetchone()
    con.close()
    ok("零成本 ⇒ 成交价 == 原始收盘价（无滑点、无价差）",
       rc is not None and abs(float(td["price"]) - float(rc[0])) < 1e-9,
       f"成交 {td['price']} vs raw_close {rc}")
    eq = {n: {str(d): float(v) for d, v in r["equity"]} for n, r in
          (("A", A), ("Cc", Cc), ("D", D))}
    last = sorted(eq["A"])[-1]
    ok("期末权益：零成本 > 缺省 > 佣金×2（成本真的吃掉了钱）",
       eq["D"][last] > eq["A"][last] > eq["Cc"][last],
       f"D={eq['D'][last]:.2f} A={eq['A'][last]:.2f} Cc={eq['Cc'][last]:.2f}")

    print("== 4. 零成本 ≡ 无摩擦 oracle（含成交日，不再跳过）==")
    con = duckdb.connect(":memory:")
    px = {(str(a), str(b)): float(c) for a, b, c in con.execute(
        f"SELECT d8, ts_code, raw_close FROM read_parquet('{bars_d}')").fetchall()}
    con.close()
    buy_date = str(td["date"]).replace("-", "")
    qty = float(td["qty"])
    rows = []
    for d in sorted(eq["D"]):
        if d.replace("-", "") < buy_date:
            continue
        p = px.get((d.replace("-", ""), CODE))
        if p is None:
            continue
        rows.append((d, CODE, qty * p / eq["D"][d]))
    wpath = tmp / "weights_zero_cost.parquet"
    pq.write_table(pa.table({"time": [r[0] for r in rows], "ts_code": [r[1] for r in rows],
                             "weight": [r[2] for r in rows]}), str(wpath))
    nav = returns_oracle.nav_from_weights(bars_d, str(wpath), price_col="raw_close")
    nav_map = {str(t): v for t, _r, v in nav}
    base = eq["D"][rows[0][0]]
    ds = sorted(eq["D"])
    worst, n_cmp = 0.0, 0
    for i, d in enumerate(ds[:-1]):
        if d not in nav_map or d.replace("-", "") < buy_date:
            continue
        want_v = nav_map[d]
        got = eq["D"][ds[i + 1]] / base
        worst = max(worst, abs(want_v - got) / max(abs(want_v), 1e-12))
        n_cmp += 1
    print(f"       比较点 {n_cmp} 个（含成交日），最大相对误差 {worst:.3e}（容差 {TOL:g}）")
    ok("🔴 零成本引擎 ≡ 无摩擦 oracle（逐点 ≤ 1e-12，含成交日）", n_cmp > 10 and worst <= 1e-12,
       f"n={n_cmp} worst={worst:.3e}")

    print("== 5. 异域 fail-closed（两域成本模型独立，不许静默）==")
    try:
        run_backtest_pipeline({"strategy": str(spath), "bars": "crypto:1d",
                               "out_dir": str(tmp / "x"), "report_root": None,
                               "fees": dict(DEFAULTS)})
        ok("fees 给到加密域 ⇒ BadArgs", False, "没报错")
    except BadArgs as e:
        ok("fees 给到加密域 ⇒ BadArgs（文案须点明是 A 股口径）",
           "A 股" in str(e) and "加密" in str(e), str(e)[:110])
    except Exception as e:  # noqa: BLE001
        ok("fees 给到加密域 ⇒ BadArgs", False, f"{type(e).__name__}: {e}")
    try:
        run_backtest_pipeline({"strategy": str(spath), "bars": "lake", "out_dir": str(tmp / "y"),
                               "report_root": None, "start": START, "end": END,
                               "fees": {"commission_rato": 0.0002}})   # 拼错一个字母
        ok("fees 未知键 ⇒ BadArgs（防拼错静默失效）", False, "没报错")
    except BadArgs as e:
        ok("fees 未知键 ⇒ BadArgs（防拼错静默失效）", "未知键" in str(e), str(e)[:110])
    except Exception as e:  # noqa: BLE001
        ok("fees 未知键 ⇒ BadArgs（防拼错静默失效）", False, f"{type(e).__name__}: {e}")

    r = subprocess.run([EXE, "backtest", "--bars", "x.parquet", "--decisions", "y.parquet",
                        "--market", "crypto", "--commission-rate", "0.0002", "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = {}
    try:
        out = json.loads(r.stdout)
    except Exception:  # noqa: BLE001
        pass
    msg = str((out.get("error") or {}).get("message") or r.stderr or r.stdout)
    ok("引擎侧：加密 run 带 A 股成本旗标 ⇒ rc=2 + bad_args（A 股专属）",
       r.returncode == 2 and (out.get("error") or {}).get("code") == "bad_args"
       # 措辞自 2026-10-13 起为「A 股/期货专属」—— 断言按**语义**（点名 A 股 + 判为专属旗标），
       # 不锁死整串（锁死整串会让"新增一域"这类正确的文案更新变成假红）
       and "专属" in msg and "A 股" in msg, f"rc={r.returncode} {msg[:130]}")

    print("\n== 6. 域级成本缺省（DEF-20261110-58：ETF 依法免印花税）==")
    # 结构钉子（**能变红**）：`DomainSpec.default_fees` 是域级缺省的正本。
    # 删掉 etf 的 `{"stamp_tax": 0.0}` 或把它误配到 A 股/加密 ⇒ 本段立刻红。
    # 为什么钉结构而不是只钉读数：读数要跑完整回测（分钟级 + 依赖数据），
    # 而"这条口径还在不在"是纯结构事实 —— 两者互补，缺一不可。
    from strategy.sources import DOMAINS as _D
    ok("ETF 域缺省 = {stamp_tax: 0.0}（场内 ETF 买卖免印花税）",
       _D["etf"].default_fees == {"stamp_tax": 0.0}, _D["etf"].default_fees)
    for _k in ("ashare", "crypto", "fut"):
        ok(f"{_k} 域无 default_fees（行为逐位不变）",
           _D[_k].default_fees == {}, _D[_k].default_fees)
    # 缺省键必须 ∈ 四件套（配错键 = 静默无效，pipeline 会 fail-closed，这里提前钉）
    _allowed = {"commission_rate", "min_commission", "stamp_tax", "slippage_bp"}
    ok("所有域的 default_fees 键都 ∈ 成本四件套",
       all(set(d.default_fees) <= _allowed for d in _D.values()),
       {k: v.default_fees for k, v in _D.items() if v.default_fees})

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
