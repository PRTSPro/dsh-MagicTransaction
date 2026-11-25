# -*- coding: utf-8 -*-
"""原始层↔事实层逐值对拍（A 股 1min）—— 非自指判据，替代「vol/amount 自洽」。

## 为什么要有它

旧判据是 `amount ≈ vol*close`，但事实层的 `amount` 就是落地脚本用
`round(vol_股 * close, 2)` 算出来的（`scripts\\v2\\落地\\分钟腾讯日更.py` 的
`to_frame`）⇒ 该等式是**恒等式**，永远绿、零信息量（2026-11-16 实测：
|amount-vol*close|>0.5 元的 0 条、max_abs_diff=0.0）。

本脚本改判「**源字节 → 事实层** 的落地保真度」：拿原始层 `raw\\ashare_minute\\<日>\\<代码>.gz`
里的腾讯 mkline `m1` 原始条目，与事实层 `fact\\1min\\<年月>\\<日>.parquet` 逐符号、逐分钟对拍
价格与成交量。它测的是**转换是否无损**（单位折算/列序/缺分钟/跨日错位/复权污染），
不是自己和自己比。

## 它证明什么、不证明什么（别把绿的当成交额正确）

- ✅ 证明：原始层字节 → 事实层的映射无损（价格全等、分钟集合全等、成交量差 ≤ 容差）。
- ❌ 不证明：`amount` 等于**真实成交额** —— 腾讯 mkline 没有 amount 字段，事实层 amount
  是 `vol_股 × close` 的估算值。这条只能由**源侧成交额锚**（`qt` 快照的成交额）或
  外部源（东财龙虎榜 `accum_amount`，只覆盖上榜股）间接证，见 R6 与 `--json` 的读数。

## 判据（R0~R4 判红绿；R5 是信息项）

| id | 规则 | 红 |
|:--|:--|:--|
| R0 | 覆盖：原始层与事实层当日标的集合对称差 = 0 | 有任一侧独有标的 |
| R1 | 分钟集合：逐标的原始层当日分钟键集合 == 事实层 | 任一标的不等 |
| R2 | 价格：逐分钟 open/high/low/close 与原始层全等（|Δ| ≤ 1e-6） | 任一行超容差 |
| R3 | 成交量：逐分钟 |Δ股数| ≤ 100，且当日 Σvol 相对差 ≤ 5e-4 | 超界行 > 0 或合计超容差 |
| R4 | 条数：原始层当日条数合计 > 0 且与事实层条数差 = 0 | 条数不等 |
| R5 | （信息项，不判红）原始层是否被晚于交易日的补拉覆盖（`m1` 800 根窗口 ⇒ 每跑一次
      都会重写窗口内历史日 ⇒ 事实层与原始层不再同版，成交量出现「整数手 vs 小数手」的
      ≤100 股级差；价格不受影响）。`re_fetched=true` 时 R3 的严格等**不适用**，但
      ≤100 股/合计 ≤5e-4 的容差仍生效 |
| R6 | （源侧锚，可用才判）`qt` 快照时间戳的日期 == 目标日时，比 Σamount / qt成交额 | 见 `QT_AMT_TOL` |

## 已知口径 / 踩坑

- `m1` 条目是 `[dt, open, close, high, low, vol]`（**O/C/H/L 怪序**，vol 是字符串、单位按板块），
  本脚本按下标取，与 `分钟腾讯日更.fetch_m1` 保持同一顺序；若落地端改了顺序，R2 会立刻红。
- vol 折算：688/689 源侧给「股」，其余给「手」×100（与 `_vol_to_shares` 同位同规则）。
- 原始层的 `qt` 块是**取数时刻**的快照，不是目标日的收盘快照 ⇒ 只有「原始层落地日 == 目标日」
  时才能当当日成交额锚；重取过的历史日 R6 会 `skipped`（不是绿，也不是红）。
- `*.gz.meta` 里有 `landed_at` / `payload_sha256`，R5 用它判断同版性。
- 排除 `*_bak_*.gz`（备用通道备份副本，不在事实层里）。

## `--day` 只接受交易日（2026-11-24 加，修「非交易日 ⇒ 假红」）

入口先查交易日历（同源 `scripts\\v2\\交易日历.py`，不新增日历来源）。此前 `--day 2026-11-21`
（周六）会一路走到「事实层文件不存在」⇒ `rc=1`，把**选错日期**判成**事实层缺日**的假红
（2026-11-23 03:07 实测复现）。

| 情形 | `code` | rc | 含义 |
|:--|:--|:--|:--|
| 开市日 | —（空） | 0 / 1 | 照旧跑 R0~R6（**判据本身一字未改**） |
| 非开市日 | `not_trading_day` | 2 | 用法错误：不判红、不判绿、**不进任何缺口账本** |
| 晚于日历最后开市日 | `day_beyond_calendar` | 2 | 日历覆盖不到 ⇒ 不猜是交易日，先刷日历 |
| 日历读不到 / 无开市日 | `calendar_unavailable` | 3 | fail-closed（内部错误），不猜 |

负例对拍（`--fact-file` / `--raw-dir`）同样要求 `--day` 是交易日 ⇒ 夹具请用真实交易日（如 2026-11-13）。

用法：
  %PY% scripts\\v2\\质检\\原始层对拍.py --day 2026-11-13            # 人读（只接受交易日）
  %PY% scripts\\v2\\质检\\原始层对拍.py --day 2026-11-13 --json     # 机器读
  ... --fact-file <被篡改的副本.parquet>                            # 负例（判红验证）
  ... --limit 200                                                  # 抽样快跑（R0 覆盖结论不成立）
  ... --self-test                                                  # 交易日守卫自检（7 例，不需 --day）

## 实测基线（2026-11-17，全市场，本机 4GB 级内存、单跑 ~56~59 秒）

| 交易日 | 情形 | 读数 |
|:--|:--|:--|
| 2026-11-16 | 同日落盘（重取日=False，qt 锚可用） | 5208 只 / 1,254,421 条：价格不等 0 行、分钟集合不等 0 只、逐分钟成交量差 **max 0.00 股**、Σvol 相对差 0；qt 锚 Σamount/Σqt 相对差 p50 1.8e-4 / p99 2.0e-3 / **max 1.79e-2** ⇒ PASS |
| 2026-11-13 | 原始层被 11-16 补拉覆盖（重取日=True，qt 锚自动跳过并写明原因） | 5207 只 / 1,254,271 条：价格不等 0 行、集合相等、成交量差 max **50 股**（= 0.01 手量化上界）、Σvol 相对差 1.3e-7 ⇒ PASS |
| 2026-11-13 负例 | 工作区副本注入 4 类缺陷（一只 vol×100 / 一只 close+0.01 / 一只删 1 分钟 / 一只整只删除） | R0/R1/R2/R3(逐笔+合计)/R4 **五条全红** rc=1 ⇒ FAIL |

容差依据：`逐分钟 ≤ 100 股` = 源侧「0.01 手」精度换算的 2 倍余量（先验上界 50 股）；
`Σvol 相对差 ≤ 5e-4` 实测在 1e-7 级；`qt 锚 ≤ 3%` 实测 max 1.79%（估算口径 vol×close vs
真实成交额，误差来自分钟内价格漂移），留约 1.7 倍余量 —— 而「手/股」单位错 100× 会立刻红
（相对差 ~99 倍）。**这些容差只吸收源侧精度与估算口径差，不吸收结构性错位**。
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_HERE = Path(__file__).resolve()
for _p in _HERE.parents:
    if (_p / "路径.py").exists():                    # scripts\v2\ 下：同目录即可
        sys.path.insert(0, str(_p))
        break
    if (_p / "scripts" / "v2" / "路径.py").exists():  # 工作区脚本：向上找仓根再进 scripts\v2
        sys.path.insert(0, str(_p / "scripts" / "v2"))
        break
from 路径 import FACT_ROOT, RAW_ROOT  # noqa: E402
from _cli import emit_envelope as _emit_envelope  # noqa: E402  （envelope 正本；私造副本会被门禁 D3 判红）

PRICE_TOL = 1e-6          # 元：价格全等容差
VOL_ROW_TOL = 100.0       # 股：逐分钟成交量容差
VOL_SUM_REL_TOL = 5e-4    # 当日合计 Σvol 相对差容差
QT_AMT_TOL = 0.03         # Σamount / qt 成交额 相对差容差（估算口径 vs 真实成交额；实测 max 1.79e-2）
_KEEP_EXAMPLES = 5


def _vol_to_shares(code: str, v_raw) -> float:
    """与 落地\\分钟腾讯日更.py::_vol_to_shares 同位同规则（688/689 = 股，其余 = 手×100）。"""
    base = str(code).split(".")[0]
    return float(v_raw) if base.startswith(("688", "689")) else float(v_raw) * 100.0


def _fact_path(day: str) -> Path:
    y, m, d = day[:4], day[4:6], day[6:8]
    return Path(FACT_ROOT) / "1min" / f"{y}-{m}" / f"{y}-{m}-{d}.parquet"


def _raw_dir(day: str) -> Path:
    return Path(RAW_ROOT) / "ashare_minute" / f"{day[:4]}-{day[4:6]}-{day[6:8]}"


def _load_fact(fact_file: Path, day: str):
    import pyarrow.parquet as pq

    if not fact_file.exists():
        return None
    tbl = pq.read_table(fact_file, columns=["ts_code", "trade_time", "open", "high",
                                            "low", "close", "vol", "amount"])
    df = tbl.to_pandas()
    key = df["trade_time"].dt.strftime("%Y%m%d%H%M")
    df = df.assign(_key=key)
    df = df[df["_key"].str.startswith(day)]
    out = {}
    for code, g in df.groupby("ts_code", sort=False):
        out[code] = {r[0]: (r[1], r[2], r[3], r[4], float(r[5]), float(r[6]))
                     for r in zip(g["_key"], g["open"], g["high"], g["low"],
                                  g["close"], g["vol"], g["amount"])}
    # (o, h, l, c, vol, amount)
    return out


def _qt_amount(node: dict) -> tuple[str | None, float | None, float | None]:
    """从 qt 块取 (快照时间戳, 成交量手, 成交额元)；取不到返回 (None, None, None)。"""
    qt = node.get("qt") or {}
    for k, arr in qt.items():
        if not isinstance(arr, list) or len(arr) < 36:
            continue
        try:
            ts = str(arr[30])
            parts = str(arr[35]).split("/")
            return ts, float(parts[1]), float(parts[2])
        except Exception:
            continue
    return None, None, None


def _classify_day(day: str, days: list[str]) -> tuple[str, str]:
    """纯函数：给定「开市日列表」（YYYYMMDD 升序）判定 `day` 可否对拍。

    返回 `(code, msg)`；`code == ""` 表示是交易日（继续跑 R0~R6）。
    """
    if not days:
        return "calendar_unavailable", "交易日历没有任何开市日 ⇒ 无法判定是否为交易日"
    if day in days:
        return "", ""
    if day > days[-1]:
        return ("day_beyond_calendar",
                f"{day} 晚于交易日历最后开市日 {days[-1]} ⇒ 交易日不可判定"
                f"（先刷新：scripts\\v2\\落地\\交易日历刷新.py）")
    return ("not_trading_day",
            f"{day} 不是交易日（交易日历 is_open=0）⇒ --day 只接受交易日；"
            f"请换成当日最近的一个交易日重跑")


def _trading_day_guard(day: str) -> tuple[str, str]:
    """入口守卫：用 `scripts\\v2\\交易日历.py`（**唯一日历来源**）判 `day`。

    · 局部 import：`--help` / `--self-test` 不必把 pandas 拉起来；
    · 日历读不到 ⇒ `calendar_unavailable`（fail-closed，**不猜**）。
    """
    try:
        from 交易日历 import open_days, read_calendar      # noqa: E402 —— scripts\v2 已在 sys.path
        return _classify_day(day, open_days(read_calendar()))
    except Exception as e:                                    # noqa: BLE001 —— 读不到只报不猜
        return ("calendar_unavailable",
                f"交易日历不可用，无法判定 {day} 是否为交易日：{type(e).__name__}: {e}")


def _self_test() -> int:
    """交易日守卫自检（7 例）：分类逻辑 + 真实日历两侧各打一遍（改坏就红）。"""
    cases: list[tuple[str, bool]] = []

    def chk(name: str, cond: bool) -> None:
        cases.append((name, bool(cond)))

    fake = ["20261119", "20261120", "20261123", "20261124"]   # 覆盖 19~24：含中间那个周末
    chk("开市日放行（code 空）", _classify_day("20261120", fake)[0] == "")
    chk("区间内休市 ⇒ not_trading_day", _classify_day("20261121", fake)[0] == "not_trading_day")
    chk("晚于日历末开市日 ⇒ day_beyond_calendar",
        _classify_day("20261201", fake)[0] == "day_beyond_calendar")
    chk("空日历 ⇒ calendar_unavailable（fail-closed）",
        _classify_day("20261120", [])[0] == "calendar_unavailable")
    chk("真实日历：2026-11-20（周五）放行", _trading_day_guard("20261120")[0] == "")
    chk("真实日历：2026-11-21（周六）⇒ not_trading_day",
        _trading_day_guard("20261121")[0] == "not_trading_day")
    chk("真实日历：2026-11-22（周日）⇒ not_trading_day",
        _trading_day_guard("20261122")[0] == "not_trading_day")

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f"  {'PASS' if ok else 'FAIL'} {n}")
    print(f"原始层对拍 --self-test：{len(cases) - len(bad)}/{len(cases)} 例通过")
    return 0 if not bad else 1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--self-test" in argv:                                  # 自检不需要 --day
        return _self_test()
    ap = argparse.ArgumentParser(description="原始层↔事实层逐值对拍（A 股 1min；--day 只接受交易日）")
    ap.add_argument("--day", required=True, help="交易日 YYYY-MM-DD（只接受交易日）")
    ap.add_argument("--self-test", action="store_true",
                    help="只跑交易日守卫自检（7 例，不需 --day）")
    ap.add_argument("--json", action="store_true", help="机器可读 envelope(schema=1)")
    ap.add_argument("--limit", type=int, default=0, help="只查前 N 个标的（抽样快跑）")
    ap.add_argument("--fact-file", default="", help="覆盖事实层文件（负例对拍用）")
    ap.add_argument("--raw-dir", default="", help="覆盖原始层目录（负例对拍用）")
    a = ap.parse_args(argv)

    day = a.day.replace("-", "")
    if len(day) != 8 or not day.isdigit():
        _emit_envelope("原始层对拍", False, code="bad_args",
                       msg=f"--day 非法：{a.day}")
        return 2

    # —— 交易日守卫（2026-11-24 加）：先把「选错日期」挡在门口，再谈事实层——
    # 否则 `--day <非交易日>` 会一路走到「事实层文件不存在」⇒ rc=1，
    # 把**用法错误**判成**事实层缺日**（2026-11-23 03:07 实测假红）。
    # 只加前置分类：R0~R6 的判据、容忍度、口径**一字未改**。
    code, why = _trading_day_guard(day)
    if code:
        rc = 3 if code == "calendar_unavailable" else 2      # 3=fail-closed（日历读不到），2=bad_args
        if a.json:
            _emit_envelope("原始层对拍", False, code=code, msg=why)
        else:
            print("原始层↔事实层逐值对拍（A 股 1min）")
            print(f"  ✗ {why}")
            print(f"  code={code} · rc={rc} · 不判红、不判绿、不进任何缺口账本（--day 只接受交易日）")
        return rc

    fact_file = Path(a.fact_file) if a.fact_file else _fact_path(day)
    raw_dir = Path(a.raw_dir) if a.raw_dir else _raw_dir(day)

    fails, warns = [], []
    fact = _load_fact(fact_file, day)
    if fact is None:
        msg = f"事实层文件不存在：{fact_file}"
        return _emit(a.json, day, {}, fails=[msg], warns=[], raw_dir=raw_dir,
                     fact_file=fact_file, extra={})
    raw_files = sorted(p for p in raw_dir.glob("*.gz") if "_bak_" not in p.name)
    if not raw_files:
        msg = f"原始层目录无 *.gz：{raw_dir}"
        return _emit(a.json, day, {}, fails=[msg], warns=[], raw_dir=raw_dir,
                     fact_file=fact_file, extra={})
    narrowed = False
    if a.limit:
        # 抽样必须按**两侧都有**的标的取，否则 R0「事实层有、原始层无」会因抽样而假红
        want = {p.name[: -len(".gz")] for p in raw_files} & set(fact)
        raw_files = [p for p in sorted(
            p for p in raw_files if p.name[: -len(".gz")] in want)][: a.limit]
        narrowed = True

    missing_in_fact, missing_in_raw = [], []
    set_mismatch, price_bad, price_examples = [], 0, []
    vol_over_row, vol_over_1000 = 0, 0
    vol_abs = []
    sum_vol_raw = sum_vol_fact = sum_amt_fact = 0.0
    n_bars_raw = n_bars_fact = n_symbols = 0
    landed_max = None
    qt_avail = {"n": 0, "rel": [], "skipped_ts": []}
    qt_sum_amt = 0.0

    for p in raw_files:
        code = p.name[: -len(".gz")]
        n_symbols += 1
        try:
            payload = gzip.open(p, "rb").read()
            j = json.loads(payload)
            node = j["data"][next(iter(j["data"]))]
            rows = [r for r in (node.get("m1") or []) if str(r[0]).startswith(day)]
        except Exception as e:  # 单份坏文件不掩盖：记 warn 并算 fail
            fails.append(f"原始层读取失败 {code}：{type(e).__name__}: {e}")
            continue
        mf = p.with_suffix(".gz.meta")
        if mf.exists():
            try:
                la = json.load(open(mf, encoding="utf-8")).get("landed_at")
                if la and (landed_max is None or la > landed_max):
                    landed_max = la
            except Exception:
                pass
        fr = fact.get(code)
        if fr is None:
            missing_in_fact.append(code)
            continue
        n_bars_raw += len(rows)
        n_bars_fact += len(fr)
        rk = {str(r[0]) for r in rows}
        fk = set(fr.keys())
        if rk != fk:
            set_mismatch.append({"code": code, "only_raw": len(rk - fk),
                                 "only_fact": len(fk - rk),
                                 "ex": sorted(rk ^ fk)[:_KEEP_EXAMPLES]})
        for r in rows:
            k = str(r[0])
            q = fr.get(k)
            if q is None:
                continue
            o, c, h, l = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            if (abs(o - q[0]) > PRICE_TOL or abs(h - q[1]) > PRICE_TOL
                    or abs(l - q[2]) > PRICE_TOL or abs(c - q[3]) > PRICE_TOL):
                price_bad += 1
                if len(price_examples) < _KEEP_EXAMPLES:
                    price_examples.append({"code": code, "ts": k,
                                           "raw": [o, h, l, c], "fact": list(q[:4])})
            vr = _vol_to_shares(code, r[5])
            d = abs(vr - q[4])
            vol_abs.append(d)
            if d > VOL_ROW_TOL:
                vol_over_row += 1
            if d > 1000:
                vol_over_1000 += 1
            sum_vol_raw += vr
            sum_vol_fact += q[4]
            sum_amt_fact += q[5]
        # R6 源侧成交额锚（只在 qt 快照 = 目标日时可用）
        ts, _vol_hand, qt_amt = _qt_amount(node)
        if ts and qt_amt:
            if str(ts)[:8] == day:
                tot = sum((q[5] for q in fr.values()), 0.0)
                if tot > 0 and qt_amt > 0:
                    qt_avail["n"] += 1
                    qt_avail["rel"].append(abs(tot / qt_amt - 1.0))
                    qt_sum_amt += qt_amt
            else:
                qt_avail["skipped_ts"].append(str(ts)[:8])

    missing_in_raw = ([] if narrowed else
                      sorted(set(fact) - {p.name[: -len(".gz")] for p in raw_files}))
    if narrowed:
        warns.append(f"窄化运行（--limit {a.limit}）：只查 {len(raw_files)} 只，"
                     "R0 覆盖结论不成立（要判覆盖就别带 --limit）")

    # —— 规则判定 ——
    re_fetched = bool(landed_max and landed_max[:10].replace("-", "") > day)
    if re_fetched:
        warns.append(f"R5 原始层被后续补拉覆盖：landed_at={landed_max} > 交易日 {a.day}"
                     "（m1 800 根窗口的正常行为）⇒ 成交量可能出现 ≤100 股级「整数手 vs 小数手」差，"
                     "价格不受影响；事实层未随之重建 ⇒ 两边不再同版")
    if missing_in_fact:
        fails.append(f"R0 原始层有、事实层无：{len(missing_in_fact)} 只 "
                     f"{missing_in_fact[:5]}{'…' if len(missing_in_fact) > 5 else ''}")
    if missing_in_raw:
        fails.append(f"R0 事实层有、原始层无：{len(missing_in_raw)} 只 "
                     f"{missing_in_raw[:5]}{'…' if len(missing_in_raw) > 5 else ''}")
    if set_mismatch:
        fails.append(f"R1 分钟集合不等：{len(set_mismatch)} 只，例 {set_mismatch[:2]}")
    if price_bad:
        fails.append(f"R2 价格不等：{price_bad} 行，例 {price_examples[:2]}")
    if vol_over_row:
        fails.append(f"R3 逐分钟成交量超容差 {VOL_ROW_TOL:.0f} 股：{vol_over_row} 行"
                     f"（>1000 股的 {vol_over_1000} 行）")
    rel_sum = abs(sum_vol_raw - sum_vol_fact) / sum_vol_fact if sum_vol_fact else 1.0
    if rel_sum > VOL_SUM_REL_TOL:
        fails.append(f"R3 合计 Σvol 相对差 {rel_sum:.3e} > {VOL_SUM_REL_TOL:.0e}"
                     f"（raw {sum_vol_raw:.0f} vs fact {sum_vol_fact:.0f}）")
    if n_bars_raw != n_bars_fact:
        fails.append(f"R4 条数不等：raw {n_bars_raw} vs fact {n_bars_fact}")

    qt_anchor = {"available": False, "reason": "", "n": qt_avail["n"]}
    if qt_avail["n"]:
        rel = sorted(qt_avail["rel"])
        qt_anchor.update({
            "available": True,
            "rel_p50": rel[len(rel) // 2], "rel_p99": rel[min(len(rel) - 1, int(len(rel) * 0.99))],
            "rel_max": rel[-1], "tolerance": QT_AMT_TOL,
            "sum_amount_fact": sum_amt_fact, "sum_qt_amount": qt_sum_amt})
        if rel[-1] > QT_AMT_TOL:
            fails.append(f"R6 源侧成交额锚：Σamount/Σqt成交额 相对差最大 {rel[-1]:.4f} "
                         f"> {QT_AMT_TOL}（估算口径 vol×close vs 真实成交额）")
    else:
        ex = qt_avail["skipped_ts"]
        qt_anchor["reason"] = (
            f"该日原始层 qt 快照是取数时刻（{ex[0] if ex else '无'}）而非目标日收盘 ⇒ 锚不可用"
            if ex else "qt 块缺失/无成交额字段 ⇒ 锚不可用")

    extra = {
        "n_symbols": n_symbols, "n_bars_raw": n_bars_raw, "n_bars_fact": n_bars_fact,
        "missing_in_fact": missing_in_fact, "missing_in_raw": missing_in_raw,
        "set_mismatch": set_mismatch, "price_mismatch_rows": price_bad,
        "price_examples": price_examples,
        "vol_over_row_tol_rows": vol_over_row, "vol_over_1000_rows": vol_over_1000,
        "vol_abs_p50": _pct(vol_abs, 0.50), "vol_abs_p99": _pct(vol_abs, 0.99),
        "vol_abs_max": max(vol_abs) if vol_abs else 0.0,
        "vol_rel_sum": rel_sum,
        "sum_vol_raw": sum_vol_raw, "sum_vol_fact": sum_vol_fact,
        "sum_amount_fact": sum_amt_fact,
        "amount_note": "事实层 amount = round(vol_股×close, 2) 估算口径（源侧无 amount）；"
                       "本脚本**不用** amount≈vol×close 判红绿（那是恒等式）",
        "raw_landed_max": landed_max, "re_fetched": re_fetched,
        "qt_anchor": qt_anchor,
        "thresholds": {"price_tol": PRICE_TOL, "vol_row_tol": VOL_ROW_TOL,
                       "vol_sum_rel_tol": VOL_SUM_REL_TOL, "qt_amt_tol": QT_AMT_TOL},
    }
    return _emit(a.json, day, extra, fails=fails, warns=warns, raw_dir=raw_dir,
                 fact_file=fact_file, extra=extra)


def _pct(xs, q):
    if not xs:
        return 0.0
    s = sorted(xs)
    return s[min(len(s) - 1, int(len(s) * q))]


def _emit(as_json, day, _d, fails, warns, raw_dir, fact_file, extra) -> int:
    ok = not fails
    if as_json:
        _emit_envelope("原始层对拍", ok, data=extra or None,
                       code="" if ok else "raw_fact_mismatch",
                       msg="" if ok else "; ".join(fails), extra={"warns": warns})
        return 0 if ok else 1
    print("原始层↔事实层逐值对拍（A 股 1min）")
    print(f"  交易日 {day} · 原始层 {raw_dir}")
    print(f"  事实层 {fact_file}")
    if not extra:
        for f in fails:
            print(f"  ✗ {f}")
        return 0 if ok else 1
    print(f"  标的 {extra['n_symbols']} · 条数 raw {extra['n_bars_raw']} / "
          f"fact {extra['n_bars_fact']} · 原始层 landed_at {extra['raw_landed_max']}"
          f"（重取日={extra['re_fetched']}）")
    print(f"  R2 价格不等 {extra['price_mismatch_rows']} 行 · "
          f"R1 分钟集合不等 {len(extra['set_mismatch'])} 只")
    print(f"  R3 成交量：超 100 股行 {extra['vol_over_row_tol_rows']} · "
          f"|Δ| p50 {extra['vol_abs_p50']:.2f} / p99 {extra['vol_abs_p99']:.2f} / "
          f"max {extra['vol_abs_max']:.2f} 股 · Σvol 相对差 {extra['vol_rel_sum']:.3e}")
    qa = extra["qt_anchor"]
    if qa.get("available"):
        print(f"  R6 源侧成交额锚：{qa['n']} 只，Σamount/Σqt成交额 相对差 "
              f"p50 {qa['rel_p50']:.5f} / p99 {qa['rel_p99']:.5f} / max {qa['rel_max']:.5f}"
              f"（容差 {qa['tolerance']}）")
    else:
        print(f"  R6 源侧成交额锚：跳过 —— {qa.get('reason', '')}")
    print(f"  参考：事实层 Σamount {extra['sum_amount_fact']:.2f} 元"
          f"（{extra['amount_note']}）")
    for w in warns:
        print(f"  ⚠️ {w}")
    for f in fails:
        print(f"  ✗ {f}")
    print(f"判读：{'PASS（源字节→事实层无损）' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
