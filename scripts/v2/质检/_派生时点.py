# -*- coding: utf-8 -*-
"""派生族「时点」判定 —— 缺陷单 **DEF-20261019-05** 的判据载体（2026-10-27）。

## 病

23:00 的每日质检档**早于**派生族（`--phase derive`，Windows 任务 01:30）⇒ 业务层必然比事实层
落后一个交易日 ⇒ **T5（业务层）/ T8（缺口归因）/ 契约兼容性** 三域每晚结构性红。
实测（2026-10-19 23:00 全量门禁）：三个域红、其余 5 个域里 2 个红 —— 真事故被"排期必然"淹掉；
反过来，**派生真失败**的那一晚读数与"还没到点"**完全一样**（都红）⇒ 事故也看不出来。

## 口径（区分「未到派生时点」与「派生已跑但仍落后」）

对 `(事实层最新日 fact_day, 业务层最新日 biz_day)` 这个二元组：
  · `biz_day >= fact_day` ⇒ **OK**；
  · 事实层比业务层多 **≥2 个日切片** ⇒ **FAIL**（落后 2 个交易日 = 不是"没到点"能解释的）；
  · **派生族已经跑过 `fact_day`（或更晚的日子）而业务层仍落后** ⇒ **FAIL**
    （这是本单要救的那条：真事故不能再伪装成"没到点"）；
  · 其余（落后 1 个交易日、且派生族最近成功日 < fact_day）⇒ **PENDING**
    —— **不计红但必须显式打印**（`[PENDING]`），且调用方把 verdict 记 WARN 而不是 PASS。

派生族的"跑过哪一天"取自 `_state\\日更\\机械_derive_*.json` 的 `day`（= 该轮为哪个 A 股交易日
做的派生），只认 `verdict == "PASS"` 的轮次 —— 失败轮次不算"跑过"，否则一次抖动会把 PENDING
永久变成 FAIL（那是另一种假红）。

## 为什么这不是"放宽判据"

① 判红条件**一个都没减少**：落后 ≥2 天照旧红、派生跑过仍落后照旧红；
② 新增的是"**把它打印出来**"的义务（PENDING 必须出现在读数里，verdict=WARN 不是 PASS）；
③ 唯一变宽的是"落后 1 个交易日 + 派生确实还没跑"这一格 —— 那正是本单定义的**排期必然**。
   ⚠️ 若哪天派生族被长期停掉，`derive_last_success_days()` 会一直是旧值 ⇒ 该形态会**永久 PENDING**
   ⇒ 兜底是"落后 ≥2 天一律 FAIL"，以及 `--selftest` 里那条"派生从未成功过 ⇒ 最多也只能 PENDING 1 天"。

用法：
    python _派生时点.py --selftest      # 8 例（含负例：派生跑过仍落后必须红）
"""
from __future__ import annotations

import glob
import json
import re
import sys
from pathlib import Path

# 🔴 GBK 控制台（计划任务/管道重定向）下打印 `⇒` 会 UnicodeEncodeError 崩掉 —— 已知陷阱 #14。
# 2026-10-27 实测：`--selftest` 在门禁聚合器（判据自检.py）里跑时正是这么崩的。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--selftest", "--help")
CMD = "_派生时点"

#: 派生族台账目录（`日更机械.py --phase derive` 写这里）
DERIVE_STATE = Path(__file__).resolve().parents[3] / "_state" / "日更"
#: 允许 PENDING 的最大落后切片数（= 1 个交易日；≥2 一律 FAIL）
MAX_PENDING_SLICES = 1


def derive_runs(root=None) -> list[dict]:
    """读派生族台账 → `[{day, started, verdict}]`（坏文件跳过；按 `started` 升序）。"""
    base = Path(root) if root else DERIVE_STATE
    out: list[dict] = []
    for f in sorted(glob.glob(str(base / "机械_derive_*.json"))):
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        day = str(d.get("day") or "")
        if not re.fullmatch(r"\d{8}", day):
            continue
        out.append({"day": day, "started": str(d.get("started") or "")[:19],
                    "verdict": str(d.get("verdict") or ""), "file": Path(f).name})
    out.sort(key=lambda r: (r["started"], r["file"]))
    return out


def derive_last_success_days(root=None) -> list[str]:
    """派生族**成功**（verdict=PASS）跑过的日子 → `["YYYYMMDD", …]`（升序，去重）。"""
    days = sorted({r["day"] for r in derive_runs(root) if r["verdict"] == "PASS"})
    return days


def derive_last_any(root=None) -> dict:
    """最近一轮派生（不管成败）⇒ `{day, started, verdict}`；读不到 ⇒ `{}`。"""
    runs = derive_runs(root)
    return runs[-1] if runs else {}


def classify_lag(fact_day: str, biz_day: str, *, slices_after: int,
                 derive_days=None, max_pending: int = MAX_PENDING_SLICES) -> dict:
    """**纯函数**：见模块头「口径」。返回 `{"state": "OK"|"PENDING"|"FAIL", "why": str}`。

    `fact_day` / `biz_day` 用 `YYYY-MM-DD`；`slices_after` = 事实层里**晚于 `biz_day`** 的日切片数；
    `derive_days` = `derive_last_success_days()` 的结果（`YYYYMMDD`）。
    """
    f = str(fact_day or "")[:10]
    b = str(biz_day or "")[:10]
    if not f or not b:
        return {"state": "FAIL", "why": f"日期缺失（事实层 {fact_day!r} / 业务层 {biz_day!r}）"
                                        f"⇒ fail-closed"}
    if b >= f:
        return {"state": "OK", "why": f"业务层 {b} 不落后事实层 {f}"}
    dd = [str(x) for x in (derive_days or ())]
    dd_fmt = f.replace("-", "")
    ran = [x for x in dd if x >= dd_fmt]
    if int(slices_after) >= 2:
        return {"state": "FAIL",
                "why": f"业务层 {b} 落后事实层 {f} 达 {max(int(slices_after), 2)} 个日切片 "
                       f"⇒ 超过 1 个交易日，不是「未到派生时点」能解释的"}
    if ran:
        return {"state": "FAIL",
                "why": f"派生族**已跑过** {max(ran)}（≥ 事实层最新日 {f}），业务层仍停在 {b} "
                       f"⇒ 派生跑了但没补齐（真事故，不许当 PENDING）"}
    return {"state": "PENDING",
            "why": f"业务层 {b} 落后事实层 {f} 1 个日切片，派生族最近成功日 "
                   f"{max(dd) if dd else '（无成功轮次）'} < {dd_fmt} ⇒ **未到派生时点**"
                   f"（derive 计划 01:30）；不是数据缺陷，但必须显式记账"}


def selftest() -> int:
    """8 例自证（**不连库**）：四种状态 + 边界（2 天必红 / 派生跑过必红 / fail-closed）。"""
    import tempfile

    fails = []

    def chk(name, cond, detail=""):
        print(("  [ok]   " if cond else "  [FAIL] ") + name + (f" | {detail}" if detail else ""))
        if not cond:
            fails.append(name)

    ok = classify_lag("2026-10-19", "2026-10-19", slices_after=0)
    chk("① 业务层 = 事实层 ⇒ OK", ok["state"] == "OK", ok["state"])
    pend = classify_lag("2026-10-19", "2026-10-16", slices_after=1,
                        derive_days=["20261015", "20261016"])
    chk("② 落后 1 天 + 派生最近成功日 < 事实层日 ⇒ **PENDING**（23:00 档的正常形态）",
        pend["state"] == "PENDING", pend["why"][:90])
    lag2 = classify_lag("2026-10-20", "2026-10-16", slices_after=2,
                        derive_days=["20261015"])
    chk("③ 落后 **≥2 个日切片** ⇒ FAIL（哪怕派生确实没跑过）",
        lag2["state"] == "FAIL", lag2["why"][:90])
    ran = classify_lag("2026-10-19", "2026-10-16", slices_after=1,
                       derive_days=["20261015", "20261019"])
    chk("④ 落后 1 天但**派生已跑过该日** ⇒ FAIL（真事故不许伪装成「没到点」）",
        ran["state"] == "FAIL" and "已跑过" in ran["why"], ran["why"][:90])
    ran2 = classify_lag("2026-10-19", "2026-10-16", slices_after=1,
                        derive_days=["20261020"])
    chk("⑤ 派生跑过**更晚**的日子 ⇒ 仍 FAIL（≥ 事实层日即算跑过）",
        ran2["state"] == "FAIL", ran2["why"][:90])
    vacc = classify_lag("", "2026-10-16", slices_after=1, derive_days=[])
    chk("⑥ 日期缺失 ⇒ FAIL（fail-closed，不许当 PENDING）", vacc["state"] == "FAIL",
        vacc["why"][:60])
    never = classify_lag("2026-10-19", "2026-10-16", slices_after=1, derive_days=[])
    chk("⑦ 派生**从未成功过** + 落后 1 天 ⇒ PENDING（但 ③ 会在第 2 天把它变红）",
        never["state"] == "PENDING", never["why"][:80])
    # ⑧ 真台账解析（临时目录）：坏 JSON / 无 day / verdict≠PASS 都不许算「跑过」
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        (p / "机械_derive_20261024-013002.json").write_text(
            json.dumps({"day": "20261023", "started": "2026-10-24T01:30:02", "verdict": "PASS"}),
            encoding="utf-8")
        (p / "机械_derive_20261025-013002.json").write_text(
            json.dumps({"day": "20261024", "started": "2026-10-25T01:30:02", "verdict": "FAIL"}),
            encoding="utf-8")
        (p / "机械_derive_20261026-013002.json").write_text("{ not json", encoding="utf-8")
        (p / "机械_derive_20261027-013002.json").write_text(
            json.dumps({"started": "2026-10-27T01:30:02", "verdict": "PASS"}), encoding="utf-8")
        got = derive_last_success_days(td)
        chk("⑧ 台账解析：只认 verdict=PASS 且有 day 的轮次（FAIL / 坏 JSON / 缺 day 都不算）",
            got == ["20261023"], f"{got}")
    print(f"  ==> 派生时点自证 {'PASS' if not fails else f'FAIL（{len(fails)} 项）'}")
    return 0 if not fails else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv or "--self-test" in sys.argv:
        sys.exit(selftest())
    print(__doc__)
