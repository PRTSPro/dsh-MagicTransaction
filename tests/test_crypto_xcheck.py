# -*- coding: utf-8 -*-
r"""加密收益路径**跨实现对拍**：`returns_oracle`（Python，收益率路径）↔ 加密引擎（Rust，撮合路径）。

## 为什么必须做（AGENTS.md 栈分层原则 1）

「口径在 Python，实现在 Rust，验证在 Python」—— 加密引擎此前**只有单元测试**
（自己验自己：测试与实现出自同一套理解）。这条对拍是**独立第二条实现**：
oracle 从"权重 × 收益率"直接累乘净值，完全不碰撮合、费用、保证金。

## 对拍口径（必须逐条对齐，否则比的是两件事）

| 维度 | 对齐方式 |
|:--|:--|
| 成本 | `--taker-rate 0 --maker-rate 0 --slippage 0`（无约束场景） |
| 资金费 | `--no-funding` |
| 强平 | `--no-liquidation`（无约束场景不该被强平打断） |
| 杠杆 | `--leverage 1` |
| 成交价 | `--fill-mode next_close`（oracle 的 `lead(close)/close - 1` 即次日收盘收益） |
| 仓位 | `--size-fraction 1.0 --max-positions 1`（单标的满仓，权重恒 1） |
| 标的 | **单标的**（多标的的权重归一/资金竞争是撮合侧的事，oracle 不做） |

## 判据

净值路径**逐点**比较（相对误差 ≤ 1e-9）。差异必须能被某条约束逐条解释，
否则就是引擎或 oracle 有一侧错了 —— 不许"差不多就行"。

跑法（**须在 E:\A-data\apps 下**）：
    E:\A-data\.venv\Scripts\python.exe E:\A-data\工作区\加密支持_20261002\_xcheck_crypto.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：判据描述里有 ⇒/✓ 等非 GBK
# 字符，**单独跑**时 GBK 管道会 `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

import duckdb  # noqa: E402

from strategy import returns_oracle  # noqa: E402

EXE = r"E:\A-data\scripts\md_tools\target\release\strategy.exe"
# D8（2026-10-21）：原为**固定名** `tests\_xcheck_out` ⇒ ① 不在 `run_all.py` 的清理前缀里
# （实测这个目录同样留了 11 天、每次跑还在往里写）；② 固定名 ⇒ 门禁与手工并行时互相覆盖。
# 现改用 `_adata_` 前缀唯一名：run_all 跑完按前缀清掉（单跑留一个临时目录，下次一并收）。
OUT = Path(tempfile.mkdtemp(prefix="_adata_crypto_xcheck_", dir=os.path.dirname(os.path.abspath(__file__))))
SYM = "BTCUSDT"
START, END = "20250101", "20250601"      # 半年，够长且跑得快

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _depfail(msg: str) -> int:
    """依赖缺失 = 判据**未执行**（2026-10-08 新模块审查 L8-04）。

    修复前：`SKIP` + `结果：PASS=0 FAIL=0` + **rc=0** ⇒ `run_all.py` 报"全部套件通过 ✓"，
    而"加密口径 ↔ 参考实现逐例对拍（476 例）"根本没跑。现口径：默认 **rc=1**；
    确无该环境的机器须显式置 `ADATA_XCHECK_SKIP=1` 才降级为 SKIP(rc=0)。
    """
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print("结果：PASS=0 FAIL=0 SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print("结果：PASS=0 FAIL=1 SKIP=0")
    return 1


def main() -> int:
    # 依赖守卫：引擎二进制与加密库缺一即判失败（语法类套件不依赖它们）
    if not Path(EXE).exists():
        return _depfail(f"引擎二进制不存在 {EXE}（先 build.py build --release）")
    if not Path(r"E:\A-data\ducklake_crypto_v2\catalog.db").exists():
        return _depfail("ducklake_crypto_v2 不存在")
    OUT.mkdir(parents=True, exist_ok=True)

    print("== 1. 装配单标的 bars（1d，走策略层加密源）==")
    from strategy.errors import BadArgs  # noqa: F401
    from strategy.sources import materialize_bars_crypto

    class _S:
        config = {"period": [START, END], "universe": [f"crypto:{SYM}"]}

    bars, meta = materialize_bars_crypto(_S(), OUT, freq="1d")
    ok("bars 非空", meta["rows"] > 0, meta["rows"])
    print(f"       {meta['rows']} 根 / {meta['time_min']} ~ {meta['time_max']}")

    print("== 2. 造决策：全区间持有（一次 buy，不卖）==")
    con = duckdb.connect(":memory:")
    dec = str(OUT / "decisions.parquet")
    # 决策时刻 = 首根 bar 之前 → 引擎取"严格晚于决策时刻"的第一根 bar 成交。
    # 用 1970 的哨兵时刻保证是**第一根** bar 成交（与 oracle 的"从第一根起满仓"对齐）。
    con.execute(f"""
        COPY (SELECT * FROM (VALUES
            ('{SYM}'::VARCHAR, TIMESTAMP '1970-01-01 00:00:00', 'buy'::VARCHAR)
        ) AS v(ts_code, time, action)) TO '{dec}' (FORMAT PARQUET)
    """)
    con.close()

    print("== 3. 跑加密引擎（无成本 / 无资金费 / 无强平 / 1 倍杠杆 / 次日收盘成交）==")
    cmd = [EXE, "backtest", "--market", "crypto",
           "--bars", bars, "--decisions", dec,
           # ⚠️ 加密侧**不能**传 `--defer-max`（A 股专属；引擎自 2026-10-02 起对异域旗标
           # fail-closed —— 见 main.rs::run_backtest 的注释）
           "--fill-mode", "next_close",
           "--capital", "1000000", "--size-fraction", "1.0", "--max-positions", "1",
           "--leverage", "1",
           "--taker-rate", "0", "--maker-rate", "0", "--slippage", "0",
           "--no-funding", "--no-liquidation", "--json"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not r.stdout.strip():
        print(f"  [FAIL] 引擎无输出 rc={r.returncode}: {r.stderr[:400]}")
        return 1
    d = json.loads(r.stdout)
    if not d.get("ok"):
        print(f"  [FAIL] 引擎报错 {d.get('error')}")
        return 1
    eng = d["data"]
    ok("引擎 0 拒单", eng["stats"]["rejects"] == 0, eng["stats"]["rejects"])
    ok("引擎 0 费用（无成本口径生效）",
       abs(eng["stats"]["total_fees"]) < 1e-9, eng["stats"]["total_fees"])
    ok("引擎 0 资金费（--no-funding 生效）",
       abs((eng.get("crypto") or {}).get("funding_paid", 0)) < 1e-9,
       (eng.get("crypto") or {}).get("funding_paid"))

    print("== 4. 跑 oracle（收益率路径）==")
    w = str(OUT / "weights.parquet")
    con = duckdb.connect(":memory:")
    # 权重恒 1（满仓），逐根 bar 一行 —— oracle 内部按当日权重和缩放，单标的恒 1 即满仓
    con.execute(f"""
        COPY (SELECT ts_code, time, 1.0 AS weight FROM read_parquet('{bars}')
              ORDER BY ts_code, time) TO '{w}' (FORMAT PARQUET)
    """)
    con.close()
    nav = returns_oracle.nav_from_weights(bars, w, price_col="close", initial=1.0)
    ok("oracle 净值序列非空", len(nav) > 0, len(nav))

    print("== 5. 逐点对拍净值路径 ==")
    # 对齐关系（**2026-10-02 修 equity 标签错位之后**）：
    #   · 引擎 `equity[D]` = 持仓在 `close[D]` 的市值（修复后；修复前是 close[D+1]，见引擎 ④ 注释）
    #   · oracle `nav[t]` = "t 日决策赚 t+1 收益" → 反映 `close[t+1]`
    #   ⇒ **engine[D] 对应 oracle[D-1]**（差一根 bar，因为 oracle 的刻度是"决策日"）
    eq = eng["equity"]
    eq_by_time = {str(t)[:10]: v for t, v in eq}
    nav_by_time = {str(t)[:10]: v for t, _r, v in nav}
    dates = sorted(set(eq_by_time) & set(nav_by_time))
    pairs = [(dates[i], dates[i - 1]) for i in range(1, len(dates))]
    ok("有共同时间点可比", len(pairs) >= 5, len(pairs))

    # ---- 逐点对拍：engine[D] 与 oracle[D-1] 比 ----
    if pairs:
        e0 = eq_by_time[pairs[0][0]]
        n0 = nav_by_time[pairs[0][1]]
        worst, worst_t = 0.0, ""
        for d_eng, d_orc in pairs:
            e = eq_by_time[d_eng] / e0
            nn = nav_by_time[d_orc] / n0
            rel = abs(e - nn) / max(abs(nn), 1e-12)
            if rel > worst:
                worst, worst_t = rel, d_eng
        ok(f"净值路径逐点一致（相对误差 ≤1e-7，{len(pairs)} 点）",
           worst <= 1e-7, f"最大相对误差 {worst:.3e} @ {worst_t}")

        # 🔬 **决定性检验**：按引擎**实际成交的 size 与残余现金**重建权益路径。
        #
        # 为什么需要：引擎按 `size_fraction=1.0` 买入时 size 会**截到 6 位小数**
        # （`SIZE_DECIMALS`），留下一笔没投出去的残余现金；oracle 假设**完美满仓**。
        # 这个"残余现金拖累"正是上面 ~1e-9 量级差异的来源 —— 不是逻辑错。
        #
        # 判据：用引擎的 size/entry 重建后**逐点吻合到 1e-9**（依据见下），即证明
        #   ① 引擎权益 = `残余现金 + size × 当日收盘`（无隐藏费用/滑点/口径偏移）
        #   ② 差异 100% 由"size 截断"解释，不含别的成分
        #   ③ 顺带钉死"equity[D] 用 close[D]"（修 bug 前这里会红 —— 实测差 9.5%）
        tr = eng["trades"][0]
        size, entry = float(tr["size"]), float(tr["price"])
        cap = 1_000_000.0
        residual = cap - size * entry
        print(f"       成交 size={size} entry={entry} 残余现金={residual:.6f}"
              f"（占本金 {residual / cap:.2e}）")
        con = duckdb.connect(":memory:")
        closes = dict(con.execute(
            f"SELECT strftime(time,'%Y-%m-%d'), close FROM read_parquet('{bars}')").fetchall())
        con.close()
        wrec, wrec_t = 0.0, ""
        for d_eng, _ in pairs:
            if d_eng not in closes:
                continue
            exp = residual + size * float(closes[d_eng])
            got = eq_by_time[d_eng]
            rel = abs(got - exp) / max(abs(exp), 1e-12)
            if rel > wrec:
                wrec, wrec_t = rel, d_eng
        # 容差 1e-9 的依据：账本按 **4 位小数**记账（fmt::round_n），绝对误差 ≤5e-5；
        # 权益量级 ~1e6 → 相对误差 ≤5e-11。**实测最大 5.79e-11，与理论吻合**。
        # 1e-9 比它宽 17 倍（不误报），又比任何真逻辑错（≥1e-3）紧 6 个数量级（不漏报）。
        ok(f"按实际 size+残余现金重建，逐点吻合 ≤1e-9（{len(pairs)} 点）—— 决定性",
           wrec <= 1e-9, f"最大 {wrec:.3e} @ {wrec_t}")

        # 逐步收益：容差 1e-8（残余现金拖累的理论量级 ~1e-9）
        wstep, wstep_t = 0.0, ""
        for i in range(1, len(pairs)):
            er = eq_by_time[pairs[i][0]] / eq_by_time[pairs[i - 1][0]]
            nr = nav_by_time[pairs[i][1]] / nav_by_time[pairs[i - 1][1]]
            rel = abs(er - nr) / max(abs(nr), 1e-12)
            if rel > wstep:
                wstep, wstep_t = rel, pairs[i][0]
        ok(f"逐步收益一致（≤1e-8，{len(pairs) - 1} 步）—— 差异由残余现金解释",
           wstep <= 1e-8, f"最大 {wstep:.3e} @ {wstep_t}")

    print("== 7. 🔴 资金费恒等式（2026-10-02 审查补的缺口）==")
    # 为什么单列这一段：审查的元结论指出**四个真 bug 全部落在测试结构覆盖不到的位置**，
    # 其中「资金费把权益扣两次」正属这一类 —— 单元测试与实现出自同一套理解，发现不了。
    # 这一类只能靠**不变量**抓：跑同一份数据两次（有/无资金费），
    # **权益差必须恰好等于引擎自报的实付**（不是 2×、也不是 0）。
    def _run(extra: list) -> dict:
        base = [c for c in cmd if c not in ("--no-funding",)]
        base = base[:-1] + extra + ["--json"]        # base[:-1] 去掉原 "--json"
        rr = subprocess.run(base, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
        dd = json.loads(rr.stdout)
        return dd["data"] if dd.get("ok") else {}

    e_off = _run(["--no-funding"])
    e_fix = _run(["--funding-rate", "0.001"])
    if not e_off or not e_fix:
        ok("资金费恒等式：两次运行都成功", False, "引擎报错")
    else:
        paid = (e_fix.get("crypto") or {}).get("funding_paid", 0.0)
        eq_off = e_off["equity"][-1][1]
        eq_fix = e_fix["equity"][-1][1]
        diff = eq_off - eq_fix
        ok("资金费 > 0（固定费率路径生效）", paid > 0, paid)
        # 恒等式：权益差 == 实付。修前（cash 与 margin 各扣一次）这里会是 2.0000
        if paid > 0:
            ratio = diff / paid
            ok(f"🔴 权益差 == 实付（比值 {ratio:.4f}，应为 1.0；2.0 = 扣了两次）",
               0.999 <= ratio <= 1.001, f"diff={diff:.4f} paid={paid:.4f} ratio={ratio:.6f}")
        else:
            ok("🔴 权益差 == 实付", False, "funding_paid 为 0，无法判")

        # 端到端**数值不变量**：末值权益必须能被「现金 + 净持仓 × 末根收盘」**独立重算**。
        # 审查指出「端到端只断非零/非空」是四个真 bug 长期全绿的机制之一 ——
        # 所以这里断的是**数值关系**，不是"有没有产出"。
        #
        # 🔴 **2026-11-10 B7（逐仓语义）把这条恒等式改了，必须知道**：
        # 旧推导（1 倍杠杆，资金费从 `cash` 扣）：
        #     equity = cash + Σ(margin + unrealized) = cash + dir×size×mark      （margin 只含初始保证金）
        # 新推导（B7 起资金费**从逐仓保证金里扣**，`cash` 不动）：
        #     margin_i = size_i×entry_i − funding_i
        #     equity  = cash + Σ(dir×size×mark) − Σ funding_i = cash + dir×size×mark − paid
        # ⇒ 重算必须**减去累计资金费**。两条断言都留着：
        #   ① 新恒等式（严判据，rel ≤ 1e-6）；
        #   ② 旧式与新式的差**恰好等于 paid** —— 这条是"B7 语义还在不在"的反向指纹：
        #      若有人把资金费改回从 cash 扣，② 会立刻红（差变 0）。
        tr = e_fix.get("trades", [])
        size = sum(t["size"] if t["side"] == "buy" else -t["size"] for t in tr)
        cash = e_fix["stats"]["cash_final"]
        con = duckdb.connect(":memory:")
        last_close = con.execute(
            f"SELECT close FROM read_parquet('{bars}') ORDER BY time DESC LIMIT 1"
        ).fetchone()[0]
        con.close()
        recon_old = cash + size * last_close          # B7 之前的写法（资金费在 cash 里）
        recon = recon_old - paid                      # B7 之后（资金费在逐仓保证金里）
        rel = abs(recon - eq_fix) / max(abs(eq_fix), 1e-12)
        ok(f"🔴 末值权益可由「现金 + 净持仓×末根收盘 − 累计资金费」独立重算（相对误差 {rel:.2e}）",
           rel <= 1e-6, f"重算={recon:,.4f} 引擎报={eq_fix:,.4f} 末根收盘={last_close} paid={paid:,.4f}")
        if paid > 0:
            gap = (recon_old - eq_fix)
            ok(f"🔴 旧式与引擎的差 == 累计资金费（{gap:,.4f} vs paid {paid:,.4f}）"
               f"—— 资金费确实扣在逐仓保证金里、没从 cash 再扣一次",
               abs(gap - paid) <= max(abs(paid) * 1e-6, 1e-6),
               f"gap={gap:,.6f} paid={paid:,.6f}")
        print(f"       末值 equity={eq_fix:,.2f}  cash={cash:,.2f}  "
              f"net_size={size:.6f}  资金费={paid:,.2f}")
        if cash < 0:
            # 现金被资金费扣成负数 —— 引擎允许（与参考实现一致），但必须**可见**：
            # 这是"模型允许透支"的信号，读绩效的人该知道。
            print(f"       ⚠️ cash_final 为负（{cash:,.2f}）：资金费从现金扣、"
                  f"而保证金已全额占用 ⇒ 模型允许透支（与参考实现同）。")

    print("== 8. 末值对照 ==")
    eng_ret = eng["perf"]["total_return"]
    orc = returns_oracle.metrics(nav, annual_days=365.0)
    print(f"       引擎 total_return = {eng_ret:.6f}")
    print(f"       oracle total_return = {orc['total_return']:.6f}")
    print(f"       oracle annual_days = {orc['annual_days']}")
    ok("oracle 年化口径 = 365（加密）", orc["annual_days"] == 365.0, orc["annual_days"])

    # ================= 9. 🔴 平仓往返（开→平）路径的不变量 =================
    #
    # 为什么必须补（2026-10-02 交付评估 TE-04）：审查的元结论是「四个真 bug 全落在
    # 测试结构覆盖不到的位置」，而本对拍原先只跑**单条 buy 从不卖** ——
    # **平仓 / 已实现盈亏 / 现金释放**是零覆盖路径（而两个真 bug 正出在会计路径上）。
    # 这里用**独立不变量**（不依赖 oracle）钉住三条：
    #   ① 平仓后权益 == 现金（无持仓 ⇒ 权益不再随价格变）
    #   ② 现金变化 == 已实现盈亏（零成本、零资金费口径下必须逐位相等）
    #   ③ 成交价 == 该 bar 收盘（next_close 口径；同时验证两笔成交都落对 bar）
    print("== 9. 平仓往返（开→平）路径的不变量 ==")
    con = duckdb.connect(":memory:")
    rows = con.execute(
        f"SELECT ts_code, strftime(time,'%Y-%m-%d %H:%M:%S'), close "
        f"FROM read_parquet('{bars}') ORDER BY time").fetchall()
    con.close()
    if len(rows) < 40:
        ok("平仓往返：数据足够长", False, f"{len(rows)} 根")
    else:
        sym = rows[0][0]
        t_open, t_close = rows[0][1], rows[len(rows) // 2][1]
        dec2 = str(OUT / "decisions_roundtrip.parquet")
        con = duckdb.connect(":memory:")
        # ⚠️ `frac` 用 **0.99 而不是 1.0**：引擎按**未滑点价**算 size、账本按**滑点价**
        # 收保证金（且 `round_size` 的 half-even 可能向上取整）⇒ `frac=1.0` 的"满仓"
        # 意图**恒被拒**（实测：需 1,000,000.03 / 可用 1,000,000.00）。
        # 这是已登记的已知边界（交付评估 F-09），不在本用例的验证范围内 —— 用 0.99 绕开，
        # 让判据聚焦"平仓路径的会计不变量"本身。
        con.execute(f"""
            COPY (SELECT * FROM (VALUES
              ('{sym}', TIMESTAMP '{t_open}',  'buy',  CAST(NULL AS BIGINT), CAST(0.99 AS DOUBLE)),
              ('{sym}', TIMESTAMP '{t_close}', 'sell', CAST(NULL AS BIGINT), CAST(0.99 AS DOUBLE))
            ) AS t(ts_code, time, action, qty, frac))
            TO '{dec2}' (FORMAT PARQUET)""")
        con.close()
        cmd2 = list(cmd)
        cmd2[cmd2.index("--decisions") + 1] = dec2
        r2 = subprocess.run(cmd2, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
        d2 = json.loads(r2.stdout) if r2.stdout.strip() else {}
        if not d2.get("ok"):
            ok("平仓往返：引擎跑通", False, str(d2.get("error"))[:200])
        else:
            e2 = d2["data"]
            tr2 = e2["trades"]
            # ⚠️ 断言必须先确认"真的成交了 2 笔"再验不变量 —— 否则空仓跑完时
            # 「equity == cash」「Δcash == Σpnl」会**平凡成立**（0==0），假通过。
            if len(tr2) != 2:
                ok("平仓往返：2 笔成交（开 + 平）", False,
                   f"{len(tr2)} 笔；rejects={e2['rejects'][:2]}")
            else:
                ok("平仓往返：2 笔成交（开 + 平）", True,
                   [(t["action"], t["side"]) for t in tr2])
                ok("平仓往返：0 拒单", e2["stats"]["rejects"] == 0, e2["stats"]["rejects"])
                eq2, cash2 = e2["equity"], e2["stats"]["cash_final"]
                ok("① 平仓后 equity == cash（无持仓 ⇒ 权益不再随价变）",
                   abs(eq2[-1][1] - cash2) < 1e-6 * max(abs(cash2), 1.0),
                   f"equity={eq2[-1][1]:,.4f} cash={cash2:,.4f}")
                pnl = sum(t.get("pnl") or 0.0 for t in tr2)
                ok("② 现金变化 == 已实现盈亏（零成本/零资金费）",
                   abs((cash2 - 1_000_000.0) - pnl) < 1e-6 * max(abs(pnl), 1.0),
                   f"Δcash={cash2 - 1_000_000.0:,.4f} Σpnl={pnl:,.4f}")
                con = duckdb.connect(":memory:")
                cl = dict(con.execute(
                    f"SELECT strftime(time,'%Y-%m-%d %H:%M:%S'), close "
                    f"FROM read_parquet('{bars}')").fetchall())
                con.close()
                devs = []
                for t in tr2:
                    key = str(t["time"])
                    if key in cl:
                        px, c0 = float(t["price"]), float(cl[key])
                        devs.append(abs(px - c0) / max(abs(c0), 1e-12))
                ok("③ 成交价 == 该 bar 收盘（next_close 口径，两笔都验）",
                   len(devs) == 2 and max(devs) <= 1e-12,
                   f"验了 {len(devs)} 笔，最大相对偏差 "
                   f"{max(devs) if devs else float('nan'):.3e}")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
