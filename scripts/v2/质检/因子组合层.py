# -*- coding: utf-8 -*-
r"""因子组合层质检（D，2026-10-10 新增）—— 门禁第 21 域。

用法：%PY% scripts\v2\质检\因子组合层.py [--json]（离线；组合层旗标/列/尾部剔除/中性化正反例）

为什么需要：组合层（A1/A2/A5/A6）的能力**全是可静默回退的** ——
旗标消失 / CSV 列丢失 / 尾部剔除不生效 / 中性化没真正交，任何一条发生，
历史结论就再也复现不出来，而其它域**一个都不会红**（因子域只查注册表与静态门）。

判据（K1~K5，含正反例）：
  K1 CLI 面：alpha bench --help 含 --tail-cut/--cost-bps/--weight-mode/--capital/--neutralize
  K2 列面：最小 bench 的 rows.csv 含 10 个组合层列
  K3 正例：--tail-cut 0.2 ⇒ 年化与 K2 不同（尾部剔除必须真生效）
  K4 自证：--neutralize amount ⇒ neut_resid_corr_max < 1e-9（中性化必须真正交）
  K5 负例：--tail-cut 0.6 ⇒ rc=2 bad_args（越界 fail-closed）

离线、~30s（3 次最小 bench：行业池 + 约 1.7 年窗口，够暖机）。
"""
from __future__ import annotations

import csv
import os
import shutil
import subprocess
import sys
import tempfile

PASS = FAIL = 0
EXE = os.environ.get("MD_TOOLS_EXE", r"E:\A-data\scripts\md_tools\target\release\md_tools.exe")
COLS = ["tail_cut", "cost_bps", "weight_mode", "cap_adv_median", "cap_pos_pct_median",
        "ret_top5pct_share", "neut_resid_corr_max", "crowd_jaccard_mean",
        "ret_top5name_share", "perf_ann_net_top"]


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  OK {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def bench(out: str, extra: list[str]) -> tuple[int, str]:
    a = [EXE, "alpha", "bench", "--source", "etf", "--pool", "etf_industry",
         "--universe-mode", "daily", "--start", "2024-01-01", "--end", "2026-09-17",
         "--alphas", "adata_etf_trendq", "--out-dir", out, "--json"] + extra
    p = subprocess.run(a, capture_output=True, text=True, encoding="utf-8")
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("因子组合层")
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, _os_log.path.dirname(
    _os_log.path.dirname(_os_log.path.abspath(__file__))))   # scriptsv2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402

_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    if not os.path.exists(EXE):
        check("制品存在", False, EXE)
        print(f"PASS={PASS} FAIL={FAIL}")
        return 1
    # ⚠️ K1 原用 `alpha bench --help` 查旗标 ⇒ **判据不成立**（实测该 help 无输出，未实现）
    # ⇒ 改**功能判据**：五旗标一次全开必须跑通，且值如实回显到 rows.csv（见下方 K1）
    tmp = tempfile.mkdtemp(prefix="alpha_comb_")
    try:
        rc2, _ = bench(tmp, [])
        run2 = sorted([os.path.join(tmp, d) for d in os.listdir(tmp)])
        rows2 = None
        if run2:
            f2 = os.path.join(run2[-1], "rows.csv")
            if os.path.exists(f2):
                rows2 = list(csv.DictReader(open(f2, encoding="utf-8")))
        check("K2 最小 bench 可跑", rc2 == 0 and bool(rows2), f"rc={rc2}")
        if rows2:
            missc = [c for c in COLS if c not in rows2[0]]
            check("K2 组合层列齐备", not missc, ("缺 " + ",".join(missc)) if missc else f"{len(COLS)}/10")
            # K1 功能面：五旗标一次全开跑通 + 值如实回显（含 --capital 生效 ⇒ cap_adv_median 非 NaN）
            rc1, _ = bench(tmp, ["--tail-cut", "0.1", "--cost-bps", "5", "--weight-mode", "inv_vol",
                                 "--capital", "1000000", "--neutralize", "amount"])
            run1 = sorted([os.path.join(tmp, d) for d in os.listdir(tmp)])
            r1 = list(csv.DictReader(open(os.path.join(run1[-1], "rows.csv"), encoding="utf-8")))[0] if rc1 == 0 else None
            ok1 = (
                r1 is not None
                and r1.get("weight_mode") == "inv_vol"
                and abs(float(r1.get("tail_cut", "nan")) - 0.1) < 1e-9
                and abs(float(r1.get("cost_bps", "nan")) - 5.0) < 1e-9
                and r1.get("cap_adv_median") not in (None, "", "nan")
            )
            check("K1 五旗标全开跑通且回显", ok1,
                  f"rc={rc1} mode={r1.get('weight_mode') if r1 else '-'} tail={r1.get('tail_cut') if r1 else '-'} "
                  f"cost={r1.get('cost_bps') if r1 else '-'} adv={r1.get('cap_adv_median') if r1 else '-'}")
            ann2 = float(rows2[0]["perf_ann_top"])
            # K3 正例：尾部剔除必须改变结果
            rc3, _ = bench(tmp, ["--tail-cut", "0.2"])
            run3 = sorted([os.path.join(tmp, d) for d in os.listdir(tmp)])
            r3 = list(csv.DictReader(open(os.path.join(run3[-1], "rows.csv"), encoding="utf-8")))[0] if rc3 == 0 else None
            ann3 = float(r3["perf_ann_top"]) if r3 else float("nan")
            check("K3 尾部剔除真生效", r3 is not None and abs(ann3 - ann2) > 1e-12,
                  f"基线 {ann2:.4f} vs tail0.2 {ann3:.4f}")
            # K4 自证：中性化必须真正交
            rc4, _ = bench(tmp, ["--neutralize", "amount"])
            run4 = sorted([os.path.join(tmp, d) for d in os.listdir(tmp)])
            r4 = list(csv.DictReader(open(os.path.join(run4[-1], "rows.csv"), encoding="utf-8")))[0] if rc4 == 0 else None
            v4 = float(r4["neut_resid_corr_max"]) if r4 and r4.get("neut_resid_corr_max") not in (None, "", "nan") else float("nan")
            check("K4 中性化自证 < 1e-9", v4 == v4 and v4 < 1e-9, f"|corr|max={v4:.2e}")
        # K5 负例：越界 fail-closed
        rc5, out5 = bench(tmp, ["--tail-cut", "0.6"])
        check("K5 越界 fail-closed（rc=2）", rc5 == 2, f"rc={rc5}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ()
    _VALUE_FLAGS = ()
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="因子组合层", allow_positional=False)
    sys.exit(main())
