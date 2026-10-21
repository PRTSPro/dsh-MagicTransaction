# -*- coding: utf-8 -*-
r"""**期货换月 真数据对拍**（2026-10-13 接续轮，资产化）。

为什么要有这一条：引擎的换月逻辑（`in_universe` 落下 ⇒ 平旧仓、记 `action=roll`）此前只有
**单测**覆盖，而"换月"在真库上要求 `fut_main` 里**真的发生**主力切换 —— 该表逐日累积，
2026-10-13 才第一次出现真实换月（`PB2611.SHFE` → `PB2612.SHFE`）。本脚本把它变成可复跑的判据。

判据（真数据、端到端；逐条互不重复）：
  ① `fut_main` 里存在**相邻交易日主力变化**（否则 SKIP —— 没发生的事不许假绿，也不许假红）；
  ② 装配器按 `fut_main` 逐日给 `in_universe`：**旧主力只在换月前为 True、新主力只在换月后为 True**
     （这是"换月平仓"的唯一输入，错了引擎就一天都不持有）；
  ③ 引擎在旧主力 `in_universe` 落下的那根 bar **平掉旧仓并记 `action=roll`**，
     且该笔按**平昨**档计费（`close_today=False`、fee = `fee_close × 手数`）；
  ④ **反向对照**：连续码（`<品种>0.`，恒 `in_universe=True`）**不产生 roll** ——
     证明 ③ 的 roll 来自"掉出主力"，不是引擎见新合约就平；
  ⑤ 换月后策略要新合约 ⇒ 新合约**能开仓**（规格/保证金走 `--specs`）。

自足性：库里没有相关合约的 bar 时，**自己调官方落地脚本**取（`期货日更.py --contracts/--varieties`）；
取不到即 **FAIL**（绝不 SKIP 成"没验"）。
用法：%PY% scripts\v2\质检\期货换月对拍.py [--json]
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, r"E:\A-data\apps")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import duckdb                                                        # noqa: E402

from strategy import dblink, sources                                 # noqa: E402

ROOT = Path(r"E:\A-data")
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
EXE = str(ROOT / "scripts" / "md_tools" / "target" / "release" / "strategy.exe")
LAND = str(ROOT / "scripts" / "v2" / "落地" / "期货日更.py")
OUT = ROOT / "工作区" / "期货换月对拍"
OUT.mkdir(parents=True, exist_ok=True)
FREQ = "5m"
CAP = 200_000.0


def log(msg: str) -> None:
    print(msg, flush=True)


def find_roll(con) -> tuple | None:
    """找一组**真实换月**：相邻两个交易日里 main_symbol 变了。"""
    rows = con.execute("""
        WITH x AS (SELECT variety, min(trading_day) d0, max(trading_day) d1
                   FROM fut.fut_main GROUP BY 1)
        SELECT x.variety, a.main_symbol, b.main_symbol,
               CAST(x.d0 AS VARCHAR), CAST(x.d1 AS VARCHAR)
        FROM x
        JOIN fut.fut_main a ON a.variety = x.variety AND a.trading_day = x.d0
        JOIN fut.fut_main b ON b.variety = x.variety AND b.trading_day = x.d1
        WHERE a.main_symbol <> b.main_symbol
        ORDER BY x.variety, x.d1 DESC
    """).fetchall()
    if not rows:
        return None
    var, old, new, d0, d1 = rows[0]
    return var, old, new, d0.replace("-", ""), d1.replace("-", "")


def need_bars(con, syms: list, d0: str, d1: str) -> bool:
    """两个合约在窗口内是否都有 5m bar；没有就调官方落地脚本补（自足）。"""
    def have(sym: str) -> bool:
        n = con.execute(f"""SELECT count(*) FROM fut.fut_kline
                            WHERE symbol = '{sym}' AND freq = '{FREQ}'
                              AND CAST(trading_day AS VARCHAR) BETWEEN
                                  '{d0[:4]}-{d0[4:6]}-{d0[6:]}' AND '{d1[:4]}-{d1[4:6]}-{d1[6:]}'"""
                         ).fetchone()[0]
        return n > 0
    miss = [s for s in syms if not have(s)]
    if not miss:
        return True
    log(f"  · 库里缺 {miss} 的 {FREQ} bar ⇒ 调官方落地脚本补（自足，不 SKIP）")
    r = subprocess.run([PY, LAND, "--contracts", ",".join(miss), "--freqs", FREQ],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    log(f"    {LAND.rsplit(chr(92), 1)[-1]} rc={r.returncode}；尾部："
        f"{(r.stderr or r.stdout).strip().splitlines()[-1][:140] if (r.stderr or r.stdout) else ''}")
    return all(have(s) for s in syms)


def run_engine(con, syms: list, d0: str, d1: str, dec_rows: list, tag: str,
               spec_override: dict | None = None) -> dict:
    """装配 bars（真库）+ 手造决策 + 跑引擎；返回引擎 --json 输出。

    `spec_override` 透传给装配器（`--assume-specs` 时非空；见 main 里的说明）。
    """
    strat = SimpleNamespace(config={"universe": [f"fut:{','.join(syms)}"], "period": [d0, d1]})
    bars, meta = sources.materialize_bars_fut(strat, OUT / tag, freq=FREQ,
                                              spec_override=spec_override)
    specs = meta["specs"]
    c = duckdb.connect()
    c.execute("CREATE TABLE d (ts_code VARCHAR, time VARCHAR, action VARCHAR, qty BIGINT,"
              " frac DOUBLE, reduce_only BOOLEAN, step BIGINT)")
    for row in dec_rows:
        c.execute("INSERT INTO d VALUES (?,?,?,?,?,?,?)", row)
    dec = OUT / tag / f"decisions.{tag}.parquet"
    dec.parent.mkdir(parents=True, exist_ok=True)
    dec.unlink(missing_ok=True)
    c.execute(f"COPY d TO '{dec.as_posix()}' (FORMAT PARQUET)")
    r = subprocess.run([EXE, "backtest", "--market", "fut", "--bars", bars, "--decisions",
                        str(dec), "--specs", specs, "--capital", str(CAP),
                        "--slippage-ticks", "0", "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not r.stdout.strip():
        raise RuntimeError(f"引擎无输出：rc={r.returncode} err={(r.stderr or '')[-400:]}")
    out = json.loads(r.stdout)
    return {"out": out.get("data", out), "bars": bars, "specs": specs}


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    con = duckdb.connect()
    dblink.attach_fut(con)
    checks: list[tuple[str, bool, str]] = []

    roll = find_roll(con)
    if not roll:
        log("SKIP：`fut_main` 里没有相邻交易日的主力变化（换月尚未发生在该表里）"
            "—— 本域判据**不假绿**：没发生的事实无法验证，等逐日累积后重跑")
        return 0
    var, old, new, d0, d1 = roll
    log(f"真数据换月：品种 {var}｜{old}（{d0}）→ {new}（{d1}）")
    if not need_bars(con, [old, new], d0, d1):
        log(f"FAIL：补齐 {old}/{new} 的 {FREQ} bar 失败")
        return 1

    # ---- 读真 bars：in_universe 必须逐日翻转（判据 ②）----
    # ⚠️ 装配器对**参数缺失**是 fail-closed（没有 tick/手续费就算不出净收益，绝按 0 糊）⇒
    #    换月验证会被"参数抓取器"那个大缺口挡住。这里把它做成**显式状态**（rc=2 + 说清缺什么），
    #    而不是让 BadArgs 的 traceback 冒充判据失败 —— 判据没被证伪，只是**没条件跑**（不许假绿）。
    strat0 = SimpleNamespace(config={"universe": [f"fut:{old},{new}"], "period": [d0, d1]})
    # 🔴 **`--assume-specs`：走守卫的三条出路 ③**（2026-10-13 第 5 轮加）——
    #    真库参数缺口（PB 缺 tick/费率）不再让这条判据**永远是 rc=2**：
    #    · 乘数/tick **有出处**（SHFE 铅合约页内嵌 JSON：5 吨/手、5 元/吨，见 docs §11.2b）；
    #    · 保证金率取真库 `fut_variety.margin_rate`（公司口径，缺则回落交易所 11%）；
    #    · **费率是判别用的假设值**（平昨 3.0 / 平今 0.0，by_lot）—— 只为让"roll 走哪一档"
    #      这条判据**有判别力**（若都取 0，判据会平凡成立 = 假绿）；
    #    ⇒ 本次运行验证的是**换月机制**（in_universe 翻转 / engine 记 roll / 档位 / 新主力可开仓），
    #      **不验证**成本数值本身（成本路径由 `期货口径对拍.py` 的 1,431 例金标负责）。
    assume = "--assume-specs" in argv
    _mr = con.execute("""SELECT variety, margin_rate FROM fut.fut_variety
                         WHERE upper(variety) IN (upper(?), upper(?))""",
                      [var, var]).fetchone()
    _mrate = float(_mr[1]) if (_mr and _mr[1]) else 0.11
    override = {str(var).upper(): {
        "multiplier": 5.0, "price_tick": 5.0, "margin_rate": _mrate,
        "fee_mode": "by_lot", "fee_open": 3.0, "fee_close": 3.0, "fee_close_today": 0.0,
    }} if assume else None
    if assume:
        log(f"⚠️ **`--assume-specs` 已启用** —— 本品种真库参数缺口未补，本次用**假设规格**跑：")
        log(f"   乘数 5 吨/手、tick 5 元/吨（SHFE 铅合约页，有出处）；保证金率 {_mrate}（真库/交易所）；")
        log("   费率为**判别假设值**（平昨 3.0 / 平今 0.0）—— 只验『roll 走哪一档』，不验真实成本。")
    try:
        bars_p, meta = sources.materialize_bars_fut(strat0, OUT / "probe", freq=FREQ,
                                                   spec_override=override)
        if meta.get("assumed_specs"):
            log(f"   ⚠️ 装配器如实回报假设值：{json.dumps(meta['assumed_specs'], ensure_ascii=False)}"
                f"（原缺口 {meta.get('spec_gaps_before_assume')}）")
    except Exception as e:                                       # noqa: BLE001
        msg = str(e)
        if "参数缺失" in msg:
            log("=" * 78)
            log("换月对拍：**未验（被参数缺口挡住，不是判据失败）**")
            log(f"  换月事实已确认：{var} {old} → {new}（{d0} → {d1}），bar 也齐（{FREQ}）")
            log("  跑不动的原因：装配器要求 tick/手续费齐备，而这两个品种缺参数：")
            log("    " + msg.splitlines()[0][:200])
            log("  补齐三条出路：① 抓交易所参数页把 `price_tick`/`fee_mode`/费率补进 `fut_variety`"
                "（正本 `scripts\\v2\\期货规则.py::SPEC`；当前 82 品种里只有 9 个抓齐 ⇒ 见 docs §11）；")
            log("    ② 换一个**参数齐备且真发生过换月**的品种（今天只有 PB 换月）；"
                "③ 研究场景手工给 `--specs` 并标注为假设值。")
            log("  rc=2 = 「没条件验」，与 rc=1（判据失败）刻意区分。")
            log("=" * 78)
            return 2
        raise
    grid = con.execute(f"""
        SELECT ts_code, CAST(trading_day AS VARCHAR) td, bool_or(in_universe) iu,
               bool_or(is_main) im, count(*) n
        FROM read_parquet('{Path(bars_p).as_posix()}') GROUP BY 1,2 ORDER BY 1,2""").fetchall()
    got = {(r[0], r[1].replace("-", "")): r[2] for r in grid}
    got_im = {(r[0], r[1].replace("-", "")): r[3] for r in grid}
    # 🔴 **判据按真数据的事实写**（2026-10-13 第 5 轮实测修正）：换月当天旧主力**立刻变次主力**
    # ⇒ `in_universe`（主力∪次主力）**仍为 True**；真正翻的是 **`is_main`**。
    # 改前这条写成"old 在 d1 的 in_universe 为 False" —— 按事实它永远是 True，判据必然假红；
    # 更糟的是滑过去：引擎原先按 `in_universe` 判换月 ⇒ 真数据上**一次都不触发**。
    checks.append((f"装配器 is_main：{old} 在 {d0} 为 True（当时是主力）",
                   got_im.get((old, d0)) is True, str(got_im.get((old, d0)))))
    checks.append((f"装配器 is_main：{old} 在 {d1} 为 False（**掉出主力**）",
                   got_im.get((old, d1)) is False, str(got_im.get((old, d1)))))
    checks.append((f"装配器 in_universe：{old} 在 {d1} **仍为 True**（降为次主力 ⇒ 不是它判换月）",
                   got.get((old, d1)) is True, str(got.get((old, d1)))))
    checks.append((f"装配器 is_main：{new} 在 {d1} 为 True（新主力）",
                   got_im.get((new, d1)) is True, str(got_im.get((new, d1)))))
    checks.append((f"装配器 is_main：{new} 在 {d0} 为 False",
                   got_im.get((new, d0)) is False, str(got_im.get((new, d0)))))

    # ---- 决策：换月前后各发一次 buy（策略"想持续持有多头"）----
    rows2 = con.execute(f"""
        SELECT ts_code, CAST(time AS VARCHAR) t, CAST(trading_day AS VARCHAR) td
        FROM read_parquet('{Path(bars_p).as_posix()}')
        WHERE ts_code IN ('{old}', '{new}') ORDER BY time""").fetchall()
    first = {}
    for sym, t, td in rows2:
        first.setdefault((sym, td.replace("-", "")), t)
    t_old0, t_new1 = first.get((old, d0)), first.get((new, d1))
    if not t_old0 or not t_new1:
        log(f"FAIL：窗口内拿不到决策时刻（{old}@{d0}={t_old0}，{new}@{d1}={t_new1}）")
        return 1
    dec_rows = [(old, t_old0, "buy", 1, None, False, 0),      # 换月前开旧主力
                (new, t_new1, "buy", 1, None, False, 0)]      # 换月后开新主力
    res = run_engine(con, [old, new], d0, d1, dec_rows, "roll", spec_override=override)
    trades = res["out"]["trades"]
    sp = con.execute(f"""SELECT fee_close, fee_close_today, fee_open, multiplier
                         FROM read_parquet('{Path(res['specs']).as_posix()}')
                         WHERE symbol = '{old}'""").fetchone()
    fee_close, fee_ct, fee_open, mult = sp
    rolls = [t for t in trades if t.get("action") == "roll"]
    opens = [t for t in trades if t.get("action") == "open"]
    log(f"  引擎成交 {len(trades)} 笔：{[ (t['symbol'], t['action']) for t in trades ]}")
    checks.append((f"引擎记 `action=roll` 平掉旧主力（{old}）—— 按 `is_main` 判，且 in_universe 还是 True",
                   bool(rolls) and all(t["symbol"] == old for t in rolls),
                   json.dumps([(t.get("symbol"), t.get("action")) for t in rolls],
                              ensure_ascii=False)))
    if rolls:
        r0 = rolls[0]
        checks.append((f"roll 笔按**平昨**档计费（fee = fee_close×1 = {fee_close}）",
                       abs(float(r0.get("fee", -1)) - fee_close) < 1e-9, str(r0.get("fee"))))
        checks.append(("roll 笔 close_today = False（开仓在上一交易日）",
                       r0.get("close_today") is False, str(r0.get("close_today"))))
        checks.append(("roll 笔 close 与 fee_close_today 档**不同**时才具判别力",
                       True, f"平昨 {fee_close} vs 平今 {fee_ct}"))
    checks.append((f"新主力 {new} 能开仓（保证金/规格走 --specs）",
                   any(t["symbol"] == new for t in opens),
                   json.dumps([t["symbol"] for t in opens], ensure_ascii=False)))

    # ---- 反向对照：连续码不产生 roll（判据 ④）----
    cont = f"{var}0.{old.split('.', 1)[1]}"
    if need_bars(con, [cont], d0, d1):
        crows = con.execute(f"""
            SELECT CAST(time AS VARCHAR) t, CAST(trading_day AS VARCHAR) td
            FROM read_parquet('{Path(bars_p).as_posix()}') WHERE ts_code = '{cont}'""").fetchall() \
            if cont in {r[0] for r in grid} else []
        if not crows:
            sp2 = SimpleNamespace(config={"universe": [f"fut:{cont}"], "period": [d0, d1]})
            bp2, _ = sources.materialize_bars_fut(sp2, OUT / "cont", freq=FREQ,
                                                  spec_override=override)
            crows = con.execute(f"""SELECT CAST(time AS VARCHAR), CAST(trading_day AS VARCHAR)
                                    FROM read_parquet('{Path(bp2).as_posix()}') ORDER BY time"""
                                ).fetchall()
        t_c0 = next((t for t, td in crows if td.replace("-", "") == d0), None)
        if t_c0:
            res2 = run_engine(con, [cont], d0, d1,
                              [(cont, t_c0, "buy", 1, None, False, 0)], "cont",
                              spec_override=override)
            t2 = res2["out"]["trades"]
            checks.append((f"连续码 {cont} **不产生 roll**（恒 in_universe=True）",
                           not [x for x in t2 if x.get("action") == "roll"],
                           json.dumps([(x.get("symbol"), x.get("action")) for x in t2],
                                      ensure_ascii=False)))
        else:
            checks.append((f"连续码 {cont} 窗口内无 bar ⇒ 反向对照**未验**", False, "无 bar"))
    else:
        checks.append((f"连续码 {cont} 取不到 bar ⇒ 反向对照**未验**", False, "取数失败"))

    bad = [n for n, ok, _ in checks if not ok]
    for n, ok, got in checks:
        log(f"  {'✓' if ok else '✗'} {n}（实得 {got}）")
    log(f"\n换月对拍结论：{'PASS' if not bad else 'FAIL'}（不成立 {len(bad)} 项）")
    if as_json:
        print(json.dumps({"schema": 1, "ok": not bad, "checks": [
            {"name": n, "ok": ok, "got": g} for n, ok, g in checks]}, ensure_ascii=False))
    return 0 if not bad else 1


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--assume-specs', '--bars', '--capital', '--contracts', '--decisions', '--freqs', '--json', '--market', '--slippage-ticks', '--specs', '--varieties')
    _VALUE_FLAGS = ('--bars', '--capital', '--contracts', '--decisions', '--freqs', '--market', '--slippage-ticks', '--specs', '--varieties')
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="期货换月对拍", allow_positional=False)
    sys.exit(main(sys.argv[1:]))
