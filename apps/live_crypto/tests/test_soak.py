# -*- coding: utf-8 -*-
r"""test_soak.py —— 14 天晋级判据的离线自测（合成数据，不联网、不读生产台账）。

跑法：`%PY% apps\live_crypto\tests\test_soak.py`

判据取向：**每条 S1~S6 都要有一个能变红的负例** —— 把实现改成"总是 READY"，本文件必红。
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import soak  # noqa: E402

_fail = 0
_pass = 0


def chk(name: str, got, want) -> None:
    global _fail, _pass
    if got == want:
        _pass += 1
    else:
        _fail += 1
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")


def days_ago(n: int) -> str:
    d = datetime.now(timezone.utc).date() - timedelta(days=n)
    return d.isoformat()


def mk(days: list[int], *, zero: bool = True, n_per_day: int = 1,
       bad_on: set[int] | None = None, runs: list[int] | None = None) -> dict:
    """造 N 天前的对账记录；`days` 是"几天前"的列表（1=昨天）。"""
    recs = []
    runs_rows = []
    for k in days:
        d = days_ago(k)
        for i in range(n_per_day):
            z = zero if not (bad_on and k in bad_on) or i < n_per_day - 1 else False
            recs.append((f"{d}T{8 + i:02}:00:00", z, "ZERO_ANOMALY" if z else "ANOMALIES_FOUND",
                         0 if z else 2))
        if runs is None or k in runs:
            runs_rows.append((d.replace("-", ""), "OK", '{"dry_run": false, "exec_on": true}'))
    return {"reconcile": recs, "runs": runs_rows}


print("=== soak（14 天晋级判据）自测 ===")

# ① 完整 14 天、全零异常、每天都有非只读运行 ⇒ READY
full = mk(list(range(1, 15)), runs=list(range(1, 15)))
r = soak.judge(full, days=14)
chk("14 天全绿 ⇒ READY", r["ready"], True)
chk("状态 READY", r["status"], "READY")
chk("覆盖 14 天", r["covered"], 14)

# ② 只有 10 天 ⇒ NOT_READY（不是失败，是"还没到"）
r = soak.judge(mk(list(range(1, 11)), runs=list(range(1, 11))), days=14)
chk("10 天 ⇒ NOT_READY", r["status"], "NOT_READY")
chk("10 天不 ready", r["ready"], False)

# ③ 某一天最后一次是异常 ⇒ BLOCKED（S3）
r = soak.judge(mk(list(range(1, 15)), bad_on={5}, runs=list(range(1, 15))), days=14)
chk("有一天最后一次异常 ⇒ BLOCKED", r["status"], "BLOCKED")
chk("异常日被点名", len(r["bad_days"]) >= 1, True)

# ④ 中途错过一次但当天最后一条是绿的 ⇒ 仍 BLOCKED（S4：不许被"后来又对了"抹掉）
d = days_ago(3)
half = mk(list(range(1, 15)), runs=list(range(1, 15)))
half["reconcile"].append((f"{d}T00:10:00", False, "ANOMALIES_FOUND", 1))
half["reconcile"].sort()
r = soak.judge(half, days=14)
chk("当天曾异常 ⇒ 仍 BLOCKED（S4）", r["status"], "BLOCKED")

# ⑤ 断档 2 天 ⇒ 默认 BLOCKED；--allow-gap 2 ⇒ 放行（S5）
gap = mk([k for k in range(1, 15) if k not in (6, 7)], runs=list(range(1, 15)))
r = soak.judge(gap, days=14, allow_gap=0)
chk("断档 2 天 ⇒ BLOCKED", r["status"], "BLOCKED")
r = soak.judge(gap, days=14, allow_gap=2)
chk("--allow-gap 2 ⇒ READY", r["ready"], True)

# ⑥ 只有只读监测、从没开过执行开关 ⇒ BLOCKED（S6）
r = soak.judge(mk(list(range(1, 15)), runs=[]), days=14)
chk("没有执行记录 ⇒ BLOCKED（S6）", r["status"], "BLOCKED")
chk("点名无执行日", len(r["no_exec_days"]) > 0, True)

# ⑦ 某天没有任何对账 ⇒ 缺日（S2/S5）
none_day = mk([k for k in range(1, 15) if k != 4], runs=list(range(1, 15)))
r = soak.judge(none_day, days=14)
chk("某天无对账 ⇒ BLOCKED", r["status"], "BLOCKED")
chk("缺日被点名", days_ago(4) in r["missing"], True)

# ⑧ 台账读不到 ⇒ ERROR（不是 READY）
r = soak.judge({"error": "台账不存在：/nope"}, days=14)
chk("台账缺失 ⇒ ERROR", r["status"], "ERROR")
chk("台账缺失不 ready", r["ready"], False)

# ⑨ 一天内多次对账，判"最后一次"（不是"任一次"）
multi = mk(list(range(1, 15)), n_per_day=3, runs=list(range(1, 15)))
r = soak.judge(multi, days=14)
chk("一天多次且全绿 ⇒ READY", r["ready"], True)
chk("记录条数是 3 倍", len(multi["reconcile"]), 42)

# ⑩ 🔴 DEF/B2 回归（2026-10-27）：14 天**全是只读轮**不许判 READY。
#    旧实现只看 `runs.date`、从不读 `summary.dry_run` ⇒ 完全不交易也能刷满这条硬门槛
#    （实测：14 天 summary={"dry_run":true} ⇒ status=READY, no_exec_days=[]）。
dry_all = mk(list(range(1, 15)), runs=list(range(1, 15)))
dry_all["runs"] = [(d, "OK", '{"dry_run": true, "exec_on": false}') for d, _, _ in dry_all["runs"]]
r = soak.judge(dry_all, days=14)
chk("B2 14 天全只读 ⇒ 不 ready", r["ready"], False)
chk("B2 状态 BLOCKED", r["status"], "BLOCKED")
chk("B2 点名 14 个只读日", len(r["no_exec_days"]), 14)

# ⑪ 一天只读 + 其余真执行 ⇒ 只点名那一天（不许"有一天真跑就全放行"）
mixed = mk(list(range(1, 15)), runs=list(range(1, 15)))
_dry_day = days_ago(3).replace("-", "")
mixed["runs"] = [(d, "OK", '{"dry_run": true}' if d == _dry_day else '{"dry_run": false}')
                 for d, _, _ in mixed["runs"]]
r = soak.judge(mixed, days=14)
chk("B2 混合：只点名那天", r["no_exec_days"], [days_ago(3)])

# ⑫ 全是"说不清"（summary 无 dry_run 字段）⇒ 不许判 READY（S6 根本没被验证过）
unk = mk(list(range(1, 15)), runs=list(range(1, 15)))
unk["runs"] = [(d, "OK", "{}") for d, _, _ in unk["runs"]]
r = soak.judge(unk, days=14)
chk("B2 全 unknown ⇒ 不 ready（不把'没判'当'判过'）", r["ready"], False)
chk("B2 unknown 天数被记下", len(r["exec_unknown_days"]), 14)

print(f"=== {_pass} PASS / {_fail} FAIL ===")
sys.exit(1 if _fail else 0)
