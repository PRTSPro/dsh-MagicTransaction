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
- 另记台账 `_state\单位修正\台账.json`（文件 → {rows, at, sha8}），重复跑同一文件**跳过**；
  （2026-10-15 由 `parquet_v2\1min\` 迁来 —— 那里的形态规则只准放月目录，台账会让门禁 T1 判红）
- --check 只报告不改（看每文件受影响行数）。

跑法::

    %PY% scripts\v2\落地\分钟单位修正_688.py --check
    %PY% scripts\v2\落地\分钟单位修正_688.py --apply
    %PY% scripts\v2\落地\分钟单位修正_688.py --self-test
"""
from __future__ import annotations

# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠/⇒ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失。统一转 UTF-8（仓库统一口径）。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import glob
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime

ROOT = r"E:\A-data"
# 🔴 2026-10-17 三层架构迁移：事实层已迁 `D:\A-data\fact`（原 `E:\A-data\parquet_v2`）。
#    本行是迁移漏改点之一（全仓 39 文件 / 78 处同类硬编码）⇒ 改用单一来源 `路径.FACT_ROOT`。
#    漏改的后果不是报错而是**读到空目录**（`list(glob)` 返回 []）⇒ 脚本会"成功地什么都没做"。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from 路径 import FACT_ROOT  # noqa: E402

DIR_1MIN = str(FACT_ROOT / "1min")
#: 修正台账（幂等 skip 的**唯一记录**：文件 → {rows, at, sha8}）。
#: 🔴 位置在 2026-10-15 由 `parquet_v2\1min\` **移到 `_state\`** —— 起因是门禁 T1 的真实红：
#:    `parquet_v2\1min\` 的**形态规则是"这个目录里只准有月目录 + 月目录里只准有日文件"**，
#:    而台账（外加 `_单位修正台账_孤立补丁.json`）是**目录根下的两个文件** ⇒ T1 报
#:    「目录形态异常 2 处」并 FAIL（长期红，会让整条门禁看起来不可信）。
#:    ⚠️ 表态口径：**T1 的规则没改，也不该改** —— 台账本来就属于状态文件，
#:    本仓的既定位置就是 `_state\`（`_state\日更\`、`_state\质检\`…）。
LEGACY_LEDGER = os.path.join(DIR_1MIN, "_单位修正台账.json")   # 旧位置（只读兼容，见下一行）
#: 兼容：旧位置的台账若还在（未迁移的机器/快照），**先读它**，避免"台账丢了 ⇒ 重跑一遍"。
#: 本脚本是幂等的（`--apply` 按行内谓词判），但**"再除一次"在带 `--only-extra` 时是反向损坏**
#: ⇒ 读旧位置这一步是**安全措施**，不是可选项。
LEDGER = os.path.join(ROOT, "_state", "单位修正", "台账.json")
if not os.path.exists(LEDGER) and os.path.exists(LEGACY_LEDGER):
    LEDGER = LEGACY_LEDGER
SINCE = "2026-09-21"                      # 膨胀起始交易日（实测）
CODE_LIKE = ("688", "689")                # 科创板 + 科创板 CDR

#: --only-extra：**只**匹配显式补丁目标。
#: 🔴 为什么必须有这个开关：基准谓词（688/689 且 ≥ SINCE）是「目标」谓词，对**已修过**的行
#: 依然成立 ⇒ 若把补丁与基准混在一起重跑，会把已 ÷100 的 133 万行**再除一次**（100 倍反向损坏）。
#: 补丁必须走 --only-extra + 独立台账。
ONLY_EXTRA = False

def _pred(code_col: str, ts_col: str) -> str:
    """受影响行的 SQL 谓词：科创板 且 日期 ≥ SINCE，**或**显式补丁目标（EXTRA）。"""
    likes = " OR ".join(f"{code_col} LIKE '{p}%'" for p in CODE_LIKE)
    base = f"(({likes}) AND CAST({ts_col} AS DATE) >= DATE '{SINCE}')"
    if ONLY_EXTRA:
        return _extra_pred(code_col, ts_col)
    return f"({base} OR {_extra_pred(code_col, ts_col)})"


#: 显式补丁目标（code:YYYYMMDD）—— 用于「量级合理性」判据后续发现的**孤立**异常
#: （2026-10-12 实测：688602.SH 2026-09-17 单只单日 ×100，板块其余标的正常，
#:  故不属于「板块级、按起始日」那类，必须按 (标的, 日) 精确指定）。
EXTRA: list[tuple[str, str]] = []


def _extra_pred(code_col: str, ts_col: str) -> str:
    if not EXTRA:
        return "FALSE"
    ors = " OR ".join(f"({code_col} = '{c}' AND CAST({ts_col} AS DATE) = DATE '{d}')"
                      for c, d in EXTRA)
    return f"({ors})"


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
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)   # 台账目录可能还没建（见 LEGACY_LEDGER 注释）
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
    # 安全：--only-extra 下谓词不得再匹配基准行（否则已修数据会被二次除 100）
    global ONLY_EXTRA, EXTRA
    _saved_extra, _saved_only = list(EXTRA), ONLY_EXTRA
    EXTRA.clear(); EXTRA.append(("688602.SH", "2026-09-17"))
    ONLY_EXTRA = True
    p_only = _pred("ts_code", "trade_time")
    chk("--only-extra 谓词只含补丁目标（不含 688/689 基准式）",
        "688602.SH" in p_only and "LIKE '688%'" not in p_only, p_only)
    ONLY_EXTRA = False
    p_mix = _pred("ts_code", "trade_time")
    chk("默认谓词同时含基准与补丁目标", "LIKE '688%'" in p_mix and "688602.SH" in p_mix, p_mix[:80])
    EXTRA.clear(); EXTRA.extend(_saved_extra); ONLY_EXTRA = _saved_only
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


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("分钟单位修正_688")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="分钟事实层科创板 vol/amount ×100 回修")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--check", action="store_true", help="只报告受影响行数")
    ap.add_argument("--apply", action="store_true", help="执行回修（幂等，带台账）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--extra", default="",
                    help="显式补丁目标，逗号分隔 code:YYYYMMDD（用于孤立的单只单日异常）")
    ap.add_argument("--new-ledger", default="",
                    help="台账路径覆盖（补丁批次单独记账，避免与板块级批次互相跳过）")
    ap.add_argument("--only-extra", action="store_true",
                    help="**只**处理 --extra 指定的 (标的, 日)；防止把已回修的基准行再除一次")
    args = ap.parse_args(argv)
    global LEDGER, ONLY_EXTRA
    if args.new_ledger:
        LEDGER = args.new_ledger
    ONLY_EXTRA = bool(args.only_extra)
    if ONLY_EXTRA and not args.extra:
        print("bad_args: --only-extra 必须与 --extra 同时使用")
        return 2
    for item in [x.strip() for x in args.extra.split(",") if x.strip()]:
        code, _, d8 = item.partition(":")
        if not (code and len(d8) == 8 and d8.isdigit()):
            print(f"bad_args: --extra 需形如 688602.SH:20260917，得到 {item!r}")
            return 2
        EXTRA.append((code, f"{d8[:4]}-{d8[4:6]}-{d8[6:]}"))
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
    sys.exit(_LOG.run(main))
