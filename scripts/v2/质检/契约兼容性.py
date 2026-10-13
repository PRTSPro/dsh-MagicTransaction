# -*- coding: utf-8 -*-
r"""契约兼容性门禁（2026-10-04 新增，AGENTS.md 契约冻结约定的机器判据）

**冻结三样**（正本 .agents\docs\契约冻结清单.md）：
  A 机器接口：CLI envelope schema=1 + 退出码 0/1/2/3 语义
  B 挂载层  ：lakedb.CONTRACT_VERSION + LAKES 键集
  C 语义契约：业务层双视图列 / 池区间制时点列 / 加密目标方向标记

**判据「只许加不许改」**：冻结项必须**存在且语义不变**；允许新增（列/表/库/子命令）。
任一冻结项消失、或版本号与期望不符 ⇒ FAIL(rc=1)。

为什么需要它（2026-10-04 迁 E 盘复盘）：16 天 242 次提交里 **49.6% 动了数据库层**，
而"接口稳定"靠的一直是**人的记性**。本域把不可变量显式化，让"悄悄改语义"变成一次红灯。

用法：python scripts\v2\质检\契约兼容性.py [--json]
退出码：0 通过 / 1 失败 / 2 bad_args
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(r"E:\A-data")
PY = r"E:\A-data\.venv\Scripts\python.exe"
MD = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"

# ---------------------------------------------------------------- 冻结项
# 改这些常量的**唯一正当理由**是：「契约确实要变」——此时必须同步
# ① 本文件 EXPECT_VERSION ② lakedb.CONTRACT_VERSION ③ .agents\docs\契约冻结清单.md
# 三处一起改，git diff 会替审阅者把这次"故意的破坏"标出来。
EXPECT_VERSION = "1.0"
# 允许加，不许减（2026-10-05 加 `ann`：公告域成为第 7 个在役库，消费方按这些列编程）
#                （2026-10-12 加 `rep`；2026-10-13 加 `fut`：期货域第 9 个在役库）
FROZEN_LAKE_KEYS = {"biz", "fin", "idx", "pools", "ind", "crypto", "bt", "ann", "rep", "fut"}
FROZEN_COLS = {
    ("biz", "minute_1_adj"): ["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"],
    ("biz", "day_adj"): ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"],
    ("pools", "pool_members"): ["pool", "ts_code", "valid_from", "valid_to"],
    ("crypto", "kline"): ["symbol", "freq", "ts", "open", "high", "low", "close", "volume"],
    # 公告域：只冻**消费方编程所依赖的列**（ann_date 取源分组日、pub_date 是上传时刻日 ——
    # 两者可跨零点，2026-10-05 实测 245 条；下游按日聚合一律用 ann_date）。
    ("ann", "ann_master"): ["ann_id", "ts_code", "sec_code", "sec_name", "ann_date", "ann_time",
                            "pub_date", "ann_ts_ms", "title", "pdf_url", "src", "fetched_at"],
    # 期货域（2026-10-13）：`trading_day` 是**必须**冻结的列 —— 夜盘 bar 归下一交易日，
    # 消费方一律按 trading_day 聚合，**不许**按 ts 的自然日切（那是本域最贵的一个坑）。
    ("fut", "fut_kline"): ["symbol", "freq", "ts", "trading_day", "open", "high", "low",
                           "close", "volume", "open_interest"],
}
FROZEN_MARKERS = [
    ("apps/strategy_rs/src/input.rs", "reduce_only",
     "加密可选项 v4：平仓单只允许平反向持仓（C-2 事故的契约化）"),
    ("apps/strategy/runner.py", "allow_short",
     "加密目标方向协议 {-1,0,1}；A 股不支持（值域校验收在 runner）"),
]


def rc_json(cmd, timeout=180):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    return p.returncode, (p.stdout or ""), (p.stderr or "")


def last_json(s):
    for ln in reversed((s or "").splitlines()):
        if ln.strip().startswith("{"):
            try:
                return json.loads(ln)
            except Exception:
                pass
    return None


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("契约兼容性")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="契约兼容性门禁（只许加不许改）")
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    fails, notes = [], []

    # ---- A 机器接口 ----
    rc, so, se = rc_json([str(MD), "status", "--json"])
    j = last_json(so)
    if rc != 0:
        fails.append("A: md_tools status 退出码 %s（应为 0）" % rc)
    elif not j or j.get("schema") != 1:
        fails.append("A: status envelope schema 不是 1（实得 %r）" % ((j or {}).get("schema"),))
    elif not j.get("ok"):
        fails.append("A: status envelope ok 不是 true")
    else:
        notes.append("A: status envelope schema=1 / ok=true")

    rc2, _, _ = rc_json([str(MD), "--契约门禁故意传的坏参数"], timeout=60)
    if rc2 != 2:
        fails.append("A: 未知参数退出码 %s（应为 2=bad_args）" % rc2)
    else:
        notes.append("A: 未知参数 rc=2")

    rc3, so3, se3 = rc_json([str(MD), "nosuchsubcommand_contract_check"], timeout=60)
    if rc3 == 0:
        fails.append("A: 未知子命令退出码 0（应非 0）")
    else:
        notes.append("A: 未知子命令 rc=%s" % rc3)

    # ---- B 挂载层 ----
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    import lakedb  # noqa: E402
    ver = getattr(lakedb, "CONTRACT_VERSION", None)
    if ver is None:
        fails.append("B: lakedb 没有 CONTRACT_VERSION")
    elif ver != EXPECT_VERSION:
        fails.append("B: lakedb.CONTRACT_VERSION=%r 与门禁期望 %r 不符" % (ver, EXPECT_VERSION))
    else:
        notes.append("B: CONTRACT_VERSION=%s" % ver)
    missing = FROZEN_LAKE_KEYS - set(lakedb.LAKES.keys())
    if missing:
        fails.append("B: LAKES 键集缺少冻结项 %s" % sorted(missing))
    else:
        notes.append("B: LAKES 键集含全部 %d 个冻结项（可加不可减）" % len(FROZEN_LAKE_KEYS))

    # ---- C 语义契约 ----
    import duckdb  # noqa: E402
    con = duckdb.connect()
    con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
    for i, ((key, tbl), need) in enumerate(sorted(FROZEN_COLS.items())):
        try:
            al = lakedb.lake_attach(con, key, ro=True, use=False)
            have = [r[0] for r in con.execute(
                "SELECT column_name FROM duckdb_columns() WHERE database_name=? AND table_name=?",
                [al, tbl]).fetchall()]
            miss = [c for c in need if c not in have]
            if miss:
                fails.append("C: %s.%s 缺少冻结列 %s（实有 %s）" % (key, tbl, miss, have))
            else:
                notes.append("C: %s.%s 冻结列齐备（%d）" % (key, tbl, len(need)))
        except Exception as ex:
            fails.append("C: %s.%s 校验异常 %s" % (key, tbl, str(ex)[:80]))
    con.close()

    for rel, tok, why in FROZEN_MARKERS:
        p = ROOT / rel
        if not p.exists():
            fails.append("C: 契约标记文件缺失 %s（%s）" % (rel, why))
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        if tok not in txt:
            fails.append("C: %s 里找不到契约标记 %r（%s）" % (rel, tok, why))
        else:
            notes.append("C: %s 含 %s" % (rel, tok))

    ok = not fails
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "契约兼容性",
                          "data": {"contract_version": EXPECT_VERSION, "checks": len(notes) + len(fails),
                                   "passed": len(notes), "failed": len(fails),
                                   "failures": fails, "notes": notes}},
                         ensure_ascii=False))
    else:
        print("契约兼容性门禁（CONTRACT_VERSION=%s，只许加不许改）" % EXPECT_VERSION)
        for n in notes:
            print("  OK  %s" % n)
        for m in fails:
            print("  NG  %s" % m)
        print("结论 %s" % ("通过" if ok else "失败 %d 项" % len(fails)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
