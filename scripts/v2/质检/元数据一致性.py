# -*- coding: utf-8 -*-
r"""元数据一致性 —— `stock_universe` vs 实际数据的**只读探测**（日更末尾跑，不一致就点名）。

为什么需要（2026-10-09 日更覆盖核对）：`stock_universe`（元数据层产物）是**规则池与因子覆盖的
基准**（`all_listed` 的区间直接继承它的 list_date/delist_date；T4 按它的 has_data 判覆盖），
但它的更新链是**手工触发**的（`元数据\元数据清洗.py` → `同步元数据表.py` → `strategy pool refresh`）
⇒ **新上市/退市没人发现**时，池与覆盖判据会静默按旧名单跑。本脚本把"不一致"变成一条可跑的判据。

判据（rc=0 全过 / 1 有不一致 / 2 bad_args / 3 内部错）：
  ① **在数据但不在 stock_universe**（新上市未同步）⇒ **ERROR**（> `--tol` 即判红，默认 0）
     —— 处置：`元数据清洗.py` → `同步元数据表.py` → `strategy pool refresh all_listed mainboard csi800_mainboard`
  ② `stock_universe.data_last` 水位落后于最新交易日（元数据链未重跑）⇒ **WARN**（信息，不判红）
  ③ `has_data` 但当日无数据的码数（退市/停牌，正常存在）⇒ **INFO**

用法：
    %PY% scripts\v2\质检\元数据一致性.py [--json] [--as-of YYYYMMDD] [--tol N] [--self-test]
"""
from __future__ import annotations

import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import json
import sys
from datetime import date, timedelta

import duckdb

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach          # noqa: E402


def classify(data_codes: set, universe_codes: set, tol: int = 0):
    """纯函数：数据侧码集 vs 元数据码集 → (missing, extra, ok)。`--self-test` 直接覆盖。"""
    missing = sorted(data_codes - universe_codes)      # 在数据、不在元数据 ⇒ 新上市未同步
    extra = sorted(universe_codes - data_codes)        # 在元数据、当日无数据 ⇒ 退市/停牌（正常）
    return missing, extra, len(missing) <= tol


def probe(as_of: str = "", tol: int = 0) -> dict:
    con = duckdb.connect()
    lake_attach(con, "biz", ro=True, use=True)
    try:
        latest = con.execute(
            "SELECT max(trade_date) FROM import_log WHERE freq='1min'").fetchone()[0]
        if not latest:
            raise RuntimeError("import_log 无 1min 记录（业务层没数据？）")
        day = as_of.replace("-", "") if as_of else str(latest).replace("-", "")
        d = date.fromisoformat("%s-%s-%s" % (day[:4], day[4:6], day[6:8]))
        lo = "TIMESTAMP '%s 00:00:00'" % d
        hi = "(TIMESTAMP '%s 00:00:00' + INTERVAL 1 DAY)" % d
        where_day = "trade_time >= %s AND trade_time < %s" % (lo, hi)

        data_codes = {r[0] for r in con.execute(
            "SELECT DISTINCT ts_code FROM minute_1_adj WHERE " + where_day).fetchall()}
        uni_all = {r[0] for r in con.execute("SELECT ts_code FROM stock_universe").fetchall()}
        uni_has = {r[0] for r in con.execute(
            "SELECT ts_code FROM stock_universe WHERE has_data").fetchall()}
        missing, extra, ok = classify(data_codes, uni_all, tol)

        # ② 元数据水位：data_last 的最大值（元数据链上次跑时的水位）
        max_last = con.execute(
            "SELECT max(data_last) FROM stock_universe WHERE has_data").fetchone()[0]
        lag_days = None
        if max_last is not None:
            lag_days = (d - (max_last if isinstance(max_last, date)
                             else date.fromisoformat(str(max_last)[:10]))).days
        return {
            "as_of": str(d), "biz_latest": str(latest),
            "n_data_codes": len(data_codes), "n_universe": len(uni_all),
            "n_universe_has_data": len(uni_has),
            "missing_in_universe": missing[:20], "n_missing": len(missing),
            "no_data_that_day": len(uni_has - data_codes),
            "meta_data_last": str(max_last) if max_last else None,
            "meta_lag_days": lag_days, "tol": tol, "ok": ok,
            "suffix_breakdown": _suffix_breakdown(missing),
        }
    finally:
        con.close()


def _suffix_breakdown(codes) -> dict:
    out: dict = {}
    for c in codes:
        sfx = c.split(".")[-1] if "." in c else "(无后缀)"
        out[sfx] = out.get(sfx, 0) + 1
    return out


def self_test() -> int:
    """边界自检（不碰库）。验牙口径：把 classify 的 `missing` 判据改成恒 True ⇒ 本自检 FAIL。"""
    bad = []
    cases = [
        # (数据码, 元数据码, tol, 期望 missing, 期望 ok)
        ({"A", "B"}, {"A", "B"}, 0, [], True),
        ({"A", "B", "C"}, {"A", "B"}, 0, ["C"], False),
        ({"A", "B", "C"}, {"A", "B"}, 1, ["C"], True),
        ({"A"}, {"A", "B"}, 0, [], True),           # extra 只算 info，不判红
        (set(), {"A"}, 0, [], True),                # 当日无数据（极端）不判红
    ]
    for data_c, uni_c, tol, want_missing, want_ok in cases:
        m, _e, ok = classify(data_c, uni_c, tol)
        if m != want_missing or ok != want_ok:
            bad.append(f"classify({sorted(data_c)}, {sorted(uni_c)}, tol={tol}) = "
                       f"({m}, ok={ok})，期望 ({want_missing}, ok={want_ok})")
    sfx = _suffix_breakdown(["600000.SH", "000001.SZ", "430047.BJ", "600000.SH"])
    if sfx != {"SH": 2, "SZ": 1, "BJ": 1}:
        bad.append(f"后缀统计错：{sfx}")
    print("元数据一致性自检：%d 例" % (len(cases) + 1))
    if bad:
        for b in bad:
            print("  ✗ " + b)
        print("判读：FAIL")
        return 1
    print("判读：PASS（一致/缺码/容差/仅多不少/空集 + 后缀统计）")
    return 0


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("元数据一致性")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="元数据一致性探测（stock_universe vs 实际数据）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--as-of", default="", help="指定交易日 YYYYMMDD（缺省=业务层最新日）")
    ap.add_argument("--tol", type=int, default=0, help="允许的未同步码数（缺省 0）")
    ap.add_argument("--self-test", action="store_true")
    try:
        args = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2
    if args.self_test:
        return self_test()
    try:
        d = probe(args.as_of, args.tol)
    except Exception as e:                                          # noqa: BLE001
        print(json.dumps({"schema": 1, "ok": False, "command": "元数据一致性",
                          "error": {"code": "error",
                                    "message": f"{type(e).__name__}: {e}"}},
                         ensure_ascii=False))
        return 3

    print(f"元数据一致性（{d['as_of']}）：数据侧 {d['n_data_codes']} 码 / "
          f"元数据 {d['n_universe']} 码（has_data {d['n_universe_has_data']}）")
    if d["n_missing"]:
        print(f"  ❌ 在数据但**不在元数据**：{d['n_missing']} 码（容差 {d['tol']}）"
              f"{d['missing_in_universe'][:10]}  后缀={d['suffix_breakdown']}")
        print("     处置：元数据清洗.py → 同步元数据表.py → "
              "strategy.exe pool refresh all_listed mainboard csi800_mainboard")
    else:
        print("  ✓ 数据侧码集全部在元数据内（新上市已同步）")
    print(f"  提示：元数据 data_last 水位 {d['meta_data_last']}"
          f"（落后最新交易日 {d['meta_lag_days']} 天；元数据链是手工触发，仅信息不判红）")
    print(f"  信息：has_data 但当日无数据 {d['no_data_that_day']} 码（退市/停牌，正常）")
    print("结论：" + ("PASS" if d["ok"] else "FAIL（不一致，按上面处置链处理）"))

    if args.json:
        print(json.dumps({"schema": 1, "ok": bool(d["ok"]), "command": "元数据一致性",
                          "data": d}, ensure_ascii=False))
    return 0 if d["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
