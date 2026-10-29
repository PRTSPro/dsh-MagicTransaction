# -*- coding: utf-8 -*-
r"""门禁「加密重建对拍」域的载体（2026-10-28，第 93 个域，lead 点名）。

**它判什么**：v2 是不是旧库的**等价重建** —— 逐 (数据集, 档, 月) 比 **逐日行数 + 内容指纹**，
允许"预期正差"（`raw_fuller` / `raw_only`，事实层比旧库更全，且差值必须与差异台账逐单元相符）。

**为什么单独成域**：这条对拍是"业务层可从原始层+事实层重建"的**唯一硬证据**。
它原先只是一个手工命令（`加密重建.py --verify`），没有门禁域 ⇒ 没人跑就永远绿。
（同族病：脚本写了、没人调用 ⇒ 判据不存在。见 `.agents\docs\已知陷阱.md`。）

**两档（判词里明写档位，别把快档当硬证据）**：
  · `--fast`（门禁快档）：**抽样 2 个月**（最近 1 + 历史 1，lead 2026-10-28 拍）—— 约 100s；
  · 缺省/`--full`：**全量**（事实层里有数据的全部月份，实测 757 个单元、分钟级）。

用法：
    %PY% scripts\v2\质检\加密重建对拍.py            # 全量
    %PY% scripts\v2\质检\加密重建对拍.py --fast     # 抽样（门禁快档用）
    %PY% scripts\v2\质检\加密重建对拍.py --json     # envelope schema=1
退出码：0 一致 / 1 有未解释差异（或对拍自身跑不动） / 2 bad_args
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from 路径 import ROOT as _ROOT, FACT_ROOT as _FACT_ROOT                  # noqa: E402
#   ↑ 盘符唯一来源（门禁「跨盘一致性」D1：除 `路径.py` 外不许出现 `E:/A-data`、`D:/A-data/...` 字面量）
ROOT = _ROOT
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
REBUILD = ROOT / "scripts" / "v2" / "落地" / "加密重建.py"
COMMAND = "加密重建对拍"
FAST_N_RECENT = 1
FAST_N_HISTORY = 1


def months_of(_text: str = "") -> list[str]:
    r"""事实层里有数据的月份清单（升序去重）。

    ⚠️ 不从 `--status` 解析（它只打表体量，**不含月清单** —— 2026-10-28 实测踩到；
    解析不到就判红是 fail-closed 的正确姿势，但这里改成**直接问权威**：事实层目录）。
    取法 = 扫 `fact/crypto/<dataset>[/<freq>]/<YYYY-MM>/` 的月份目录并集。
    """
    fact = _FACT_ROOT / "crypto"
    out = set()
    if not fact.is_dir():
        return []
    for p in fact.rglob("*"):
        if p.is_dir() and len(p.name) == 7 and p.name[4] == "-" and p.name[:4].isdigit():
            out.add(p.name)
    return sorted(out)


def pick_months(all_months: list[str], fast: bool) -> list[str]:
    """快档 = 最近 1 + 历史 1（lead 2026-10-28 拍：fast 控制在百秒级，且**不用 SKIP**）。"""
    if not fast or len(all_months) <= FAST_N_RECENT + FAST_N_HISTORY:
        return all_months
    recent = all_months[-FAST_N_RECENT:]
    hist = all_months[:FAST_N_HISTORY]
    return sorted(set(hist + recent))


def run_verify(months: list[str]) -> tuple[int, list[dict], str]:
    """逐月跑 `加密重建.py --verify --month M --json`，汇总。返回 (rc, 明细, 说明)。"""
    rows, errs = [], []
    for m in months:
        r = subprocess.run([PY, str(REBUILD), "--verify", "--month", m, "--json"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        env = None
        for line in (r.stdout or "").strip().splitlines()[::-1]:
            if line.startswith("{"):
                try:
                    env = json.loads(line)
                except json.JSONDecodeError:
                    env = None
                break
        if env is None:
            errs.append(f"{m}: 无 envelope（rc={r.returncode}）{((r.stderr or '')[-120:])}")
            continue
        if not env.get("ok", False):
            msg = (env.get("error") or {}).get("message") or "verify 不通过"
            errs.append(f"{m}: {msg}")
            continue
        d = env.get("data") or {}
        rows.append({"month": m, "n_mismatch": d.get("n_mismatch", 0),
                     "raw_fuller_expected_delta": d.get("raw_fuller_expected_delta", 0),
                     "unexplained": len(d.get("unexplained") or []),
                     "units": len(d.get("units") or [])})
    bad = len(errs) + sum(1 for x in rows if x["n_mismatch"] or x["unexplained"])
    return (0 if bad == 0 else 1), rows, "; ".join(errs[:3])


_KNOWN = ("--fast", "--full", "--json", "--help", "-h", "--verify")


def main(argv: list[str]) -> int:
    bad = [a for a in argv if a not in _KNOWN]
    if bad:
        print(f"bad_args: 未知参数 {bad}（用法：加密重建对拍.py [--fast|--full] [--json] [--help]）")
        return 2
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    fast = "--fast" in argv
    as_json = "--json" in argv
    st = subprocess.run([PY, str(REBUILD), "--status"], capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    months = months_of(st.stdout or "")
    if not months:
        print(f"{COMMAND}: 取不到「有数据的月份」（`加密重建.py --status` 解析失败）⇒ 判红，"
              f"不静默跳过。stderr={((st.stderr or '')[-160:])}")
        return 1
    picked = pick_months(months, fast)
    rc, rows, errs = run_verify(picked)
    tag = (f"**快档（只抽 {len(picked)}/{len(months)} 月：最近 1 + 历史 1）**" if fast
           else f"**硬档（全量 {len(months)} 月）**")
    bad_units = sum(x["n_mismatch"] for x in rows)
    unexp = sum(x["unexplained"] for x in rows)
    delta = sum(x["raw_fuller_expected_delta"] for x in rows)
    if as_json:
        print(json.dumps({"schema": 1, "ok": rc == 0, "command": COMMAND,
                          "data": {"mode": "fast" if fast else "full", "months_total": len(months),
                                   "months_checked": picked, "units_mismatch": bad_units,
                                   "unexplained": unexp, "raw_fuller_expected_delta": delta,
                                   "rows": rows, "errors": errs},
                          **({"error": {"code": "verify_mismatch", "message": errs or "有单元不一致"}}
                             if rc else {})}, ensure_ascii=False))
        return rc
    print(f"{COMMAND} —— v2 ↔ 旧库 逐 (数据集,档,月) 对拍 {tag}")
    print("  ⚠️ 本域当前**不可信（暂态）**：v2 待重做 ~26 个半截单元（事实层已修、业务层未重做），"
          "此时全绿也**只是暂态** —— 以 `--verify` 的未解释日清单为准")
    for x in rows:
        print(f"  {x['month']}  单元 {x['units']:>3d}  不一致 {x['n_mismatch']}  "
              f"未解释 {x['unexplained']}  预期正差 {x['raw_fuller_expected_delta']:,}")
    if errs:
        print(f"  ✗ 跑不动的月：{errs}")
    print(f"  合计：单元不一致 {bad_units} / 未解释 {unexp} / 预期正差 {delta:,}")
    print("  判读：" + ("PASS" if rc == 0 else "FAIL")
          + ("" if not fast else "（快档只抽 2 个月（近 1 + 历史 1）—— 硬证据请跑不带 --fast 的全量）"))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
