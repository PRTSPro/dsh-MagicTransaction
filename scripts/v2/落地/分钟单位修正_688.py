# -*- coding: utf-8 -*-
r"""分钟事实层『科创板成交量×100』回修（2026-10-12）

## 背景（审查报告 CRITICAL-01）
2026-09-21 起，分钟腾讯日更把所有标的成交量当「手」再 ×100；而腾讯 mkline 对
**科创板 688/689 返回的是「股」** ⇒ 科创板 vol 与 amount 双双放大 **100 倍**，
污染 day_adj / 5·15·30min / 全部吃 vol·amount 的下游（CYQ 换手率 4208%、容量高估 100×）。
根因已修（分钟腾讯日更.py::_vol_to_shares），本脚本负责**已落盘数据**的回修。

## 口径（为什么可以精确 ÷100）
装载时写入的是 vol = raw × 100、amount = round(vol_股 × close, 2) ⇒ 两者同步放大 100 倍，
价格量纲不变（VWAP = amount/vol 不受影响）。故 vol/100 与 amount/100 即精确还原
（金额保留 2 位小数的舍入误差 ≤ 0.01 元）。

## 幂等
- 只在**行内条件**成立时改（688/689 且 trade_time ≥ 2026-09-21）；
- 另记台账 _单位修正台账.json（文件 → {rows, at, sha8}），重复跑同一文件**跳过**；
- --check 只报告不改（看每文件受影响行数）。

跑法::

    %PY% scripts\v2\落地\分钟单位修正_688.py --check
    %PY% scripts\v2\落地\分钟单位修正_688.py --apply
    %PY% scripts\v2\落地\分钟单位修正_688.py --self-test
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime

ROOT = r"E:\A-data"
DIR_1MIN = os.path.join(ROOT, "parquet_v2", "1min")
LEDGER = os.path.join(DIR_1MIN, "_单位修正台账.json")
SINCE = "2026-09-21"                      # 膨胀起始交易日（实测）
CODE_LIKE = ("688", "689")                # 科创板 + 科创板 CDR


def _pred(code_col: str, ts_col: str) -> str:
    """受影响行的 SQL 谓词（科创板 且 日期 ≥ SINCE）。"""
    likes = " OR ".join(f"{code_col} LIKE '{p}%'" for p in CODE_LIKE)
    return f"(({likes}) AND CAST({ts_col} AS DATE) >= DATE '{SINCE}')"


def affected_files() -> list:
    """需要检查的事实层文件：月归档 data.parquet 与 2026-09 起的日文件。"""
    out = []
    for d in sorted(glob.glob(os.path.join(DIR_1MIN, "2026-*"))):
        if not os.path.isdir(d):
            continue
        ym = os.path.basename(d)
        if ym < "2026-09":
            continue
        arch = os.path.join(d, "data.parquet")
        if os.path.exists(arch):
            out.append(arch)
        for f in sorted(glob.glob(os.path.join(d, "*.parquet"))):
            if os.path.basename(f) != "data.parquet":
                out.append(f)
    return out


def scan(con, path: str) -> int:
    return con.execute("SELECT COUNT(*) FROM read_parquet('" + path + "') WHERE "
                       + _pred("ts_code", "trade_time")).fetchone()[0]


def _sha8(path: str) -> str:
    return hashlib.sha256(open(path, "rb").read(1 << 20)).hexdigest()[:8]


def fix_file(con, path: str, apply: bool, led: dict, name: str) -> dict:
    """扫/修单个文件。

    幂等**不靠行内容**（行谓词是「目标」谓词，除完仍命中）而靠**两阶段台账 + 哈希**：
      · 前置：若台账里该文件 state=running ⇒ **拒跑**（上次崩在中间态，需人工判：改前/改后）；
      · 改前写 state=running + pre_sha8，改后写 state=done + post_sha8；
      · state=done 的文件再跑一次直接跳过（哈希对得上才算数）。
    这样「台账丢了就再除一次」不可能发生 —— 丢台账只会退化成拒跑。
    """
    n = scan(con, path)
    rec = led.get(name)
    if rec and rec.get("state") == "done" and rec.get("post_sha8") == _sha8(path):
        return {"file": name, "rows": rec.get("rows", 0), "applied": False, "note": "台账已记录（done），跳过"}
    if rec and rec.get("state") == "running":
        return {"file": name, "rows": n, "applied": False, "error":
                "台账 state=running（上次中断）⇒ 拒跑；请人工确认该文件是「改前」还是「改后」再删台账重来"}
    if not n or not apply:
        return {"file": name, "rows": n, "applied": False}
    led[name] = {"state": "running", "rows": n, "pre_sha8": _sha8(path),
                 "at": datetime.now().isoformat(timespec="seconds")}
    save_ledger(led)                            # ① 先记意图（崩溃可判）
    tmp = path + ".tmp"
    con.execute("COPY (SELECT ts_code, trade_time, open, high, low, close, "
                "CASE WHEN " + _pred("ts_code", "trade_time") + " THEN vol / 100.0 ELSE vol END AS vol, "
                "CASE WHEN " + _pred("ts_code", "trade_time") + " THEN amount / 100.0 ELSE amount END AS amount "
                "FROM read_parquet('" + path + "')) "
                "TO '" + tmp + "' (FORMAT PARQUET, COMPRESSION ZSTD)")
    os.replace(tmp, path)                       # ② 原子替换
    led[name].update({"state": "done", "post_sha8": _sha8(path),
                      "at": datetime.now().isoformat(timespec="seconds")})
    save_ledger(led)                            # ③ 收尾
    return {"file": name, "rows": n, "applied": True, "post_sha8": led[name]["post_sha8"]}


def load_ledger() -> dict:
    if os.path.exists(LEDGER):
        try:
            return json.load(open(LEDGER, encoding="utf-8"))
        except Exception:                       # noqa: BLE001
            return {}
    return {}


def save_ledger(led: dict) -> None:
    tmp = LEDGER + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(led, f, ensure_ascii=False, indent=1)
    os.replace(tmp, LEDGER)


def _self_test() -> int:
    """自检：合成文件 → ÷100 → 幂等 → 不改无关行。"""
    import duckdb
    ok = True

    def chk(name, cond, extra=""):
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("分钟单位修正 自检：")
    con = duckdb.connect()
    td = tempfile.mkdtemp()
    p = os.path.join(td, "2026-10-09.parquet")
    con.execute("COPY (SELECT * FROM (VALUES "
                "('688806.SH', TIMESTAMP '2026-10-09 09:31:00', 30.0, 30.4, 30.5, 29.9, 2147004.9, 63123346.97), "
                "('600519.SH', TIMESTAMP '2026-10-09 09:31:00', 1200.0, 1201.0, 1202.0, 1199.0, 3500.0, 4203500.0), "
                "('688806.SH', TIMESTAMP '2026-09-18 09:31:00', 22.0, 22.1, 22.2, 21.9, 793100.0, 17627000.0)) "
                "AS t(ts_code, trade_time, open, high, low, close, vol, amount)) "
                "TO '" + p + "' (FORMAT PARQUET)")
    led = {}
    chk("① 命中行数 = 1（688 且在 09-21 之后）", scan(con, p) == 1, scan(con, p))
    r1 = fix_file(con, p, True, led, "2026-10/2026-10-09.parquet")
    chk("② 已回修并记录行数", r1["applied"] and r1["rows"] == 1, r1)
    after = con.execute("SELECT vol, amount FROM read_parquet('" + p + "') "
                        "WHERE ts_code='688806.SH' AND CAST(trade_time AS DATE)=DATE '2026-10-09'").fetchone()
    chk("③ vol/amount 各 ÷100（21470.049 / 631233.4697）",
        abs(after[0] - 21470.049) < 1e-6 and abs(after[1] - 631233.4697) < 1e-6, after)
    ctrl = con.execute("SELECT vol FROM read_parquet('" + p + "') WHERE ts_code='600519.SH'").fetchone()
    chk("④ 非科创板行不动（主板仍 3500）", abs(ctrl[0] - 3500.0) < 1e-9, ctrl)
    before_cut = con.execute("SELECT vol FROM read_parquet('" + p + "') "
                             "WHERE ts_code='688806.SH' AND CAST(trade_time AS DATE)=DATE '2026-09-18'").fetchone()
    chk("⑤ 起始日之前的行不动（09-18 仍 793100）", abs(before_cut[0] - 793100.0) < 1e-9, before_cut)
    import hashlib as _h
    h1 = _h.sha256(open(p, "rb").read()).hexdigest()
    r2 = fix_file(con, p, True, led, "2026-10/2026-10-09.parquet")
    h2 = _h.sha256(open(p, "rb").read()).hexdigest()
    chk("⑥ 幂等（台账 done + 哈希一致）⇒ 跳过且文件字节不变",
        (not r2["applied"]) and h1 == h2, r2)
    v2 = con.execute("SELECT vol FROM read_parquet('" + p + "') "
                     "WHERE ts_code='688806.SH' AND CAST(trade_time AS DATE)=DATE '2026-10-09'").fetchone()
    chk("⑦ 再跑**没有二次除 100**（仍是 21470.049 而非 214.7）", abs(v2[0] - 21470.049) < 1e-6, v2)
    led_bad = {"x.parquet": {"state": "running"}}
    r3 = fix_file(con, p, True, led_bad, "x.parquet")
    chk("⑧ 中断态（state=running）拒跑而不改数据", bool(r3.get("error")) and not r3["applied"], r3)
    con.close()
    import shutil
    shutil.rmtree(td, ignore_errors=True)
    print("分钟单位修正 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="分钟事实层科创板 vol/amount ×100 回修")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--check", action="store_true", help="只报告受影响行数")
    ap.add_argument("--apply", action="store_true", help="执行回修（幂等，带台账）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return _self_test()
    if not (args.check or args.apply):
        print("bad_args: 需要 --check / --apply / --self-test")
        return 2
    import duckdb
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    led = load_ledger()
    files = affected_files()
    if not files:
        print("未发现 2026-09 之后的事实层文件")
        return 3
    out, total = [], 0
    for p in files:
        name = os.path.basename(os.path.dirname(p)) + "/" + os.path.basename(p)
        r = fix_file(con, p, args.apply, led, name)
        total += r["rows"]
        out.append(r)
    con.close()
    if args.json:
        print(json.dumps({"schema": 1, "ok": True, "command": "分钟单位修正",
                          "data": {"files": out, "affected_rows": total}}, ensure_ascii=False))
    else:
        for r in out:
            mark = "已修" if r.get("applied") else ("待修" if r["rows"] else "无需")
            print("  " + r["file"].ljust(34) + mark.ljust(5) + "受影响 " + str(r["rows"]))
        print("合计受影响行 " + str(total) + ("（已应用）" if args.apply else "（--check 未改文件）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
