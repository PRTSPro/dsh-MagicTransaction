# -*- coding: utf-8 -*-
r"""判据自检（汇总）：把「判据脚本自带的自检」真正跑起来，一个域收口（2026-10-22 新增）。

## 为什么需要（这是本仓复发 4 次的那一类）

已知陷阱「`--self-test` 只跑自检、不跑全量判据 ⇒ 把它加进门禁那条命令会"用自检顶掉真判据"」
与「模块写了、没人调用 = 孤儿」是同一族：**判据脚本里写了 `--self-test`，但门禁跑它时从不带这个旗标**
⇒ 那几条自检**从来没在门禁里执行过**，于是可以长期漂移成恒 FAIL 而无人知
（史实：`原始层质检` 的自检漂成恒 FAIL、`加密归档源` 写了 82 条自检却没人调用）。

2026-10-22 建本域时实测：**10 个判据脚本**属于这一类（`--self-test` 的调用点在 `if a.self_test:` 里，
而 GATES 的命令行不带该旗标）：

    ┌ 业务层重建 ─ 元数据一致性 ─ 原始层开关一致性 ─ 原始层接入 ─ 必驻层体检
    └ 期货质检 ─ 未定义名检查 ─ 池库体检 ─ 仓根洁净度 ─ 文本完整性

它们的域说明里**都写着"含 N 例自证"**，而实际上门禁一次都没跑过 —— 说明文字与事实不符。

## 做法（为什么是"一个汇总域"而不是"10 个新域"）

真正的修法是给每个域加 `--self-test` 旗标，但那会让**该域只跑自检、不跑真判据**；
分列 10 个「（自检）」域则会把这套约定膨胀成 20 条。所以这里用一个**薄分发器**：
把每个目标当作子进程跑 `--self-test`，逐个报 rc 与耗时，任一非 0 ⇒ 本域 FAIL。

    R1 任一目标 rc != 0 ⇒ FAIL（点名：目标 / rc / 输出末行）
    R2 目标超时 ⇒ FAIL（`--timeout` 缺省 300s/目标；超时不等于通过）
    R3 目标脚本不存在 ⇒ FAIL（**不许静默跳过** —— 删了脚本却留登记 = 判据消失）

## 加新目标

在 `TARGETS` 里加一行 `(名字, [参数...])`；`自检覆盖.py` 会把"有 `--self-test` 却没人跑"的脚本判红，
两边是互锁的（**这就是它不会腐烂的原因**）。

## 用法

    %PY% scripts\v2\质检\判据自检.py [--json] [--only 名字1,名字2] [--timeout 300]

退出码：0 全过 · 1 有红 · 2 bad_args
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

COMMAND = "判据自检"
ROOT = Path(r"E:\A-data")
QC = ROOT / "scripts" / "v2" / "质检"
PY = sys.executable or str(ROOT / ".venv" / "Scripts" / "python.exe")

#: (显示名, 脚本, 额外参数)。**顺序即报告顺序**。
#: ⚠️ 这里的每一条都是"门禁跑它时**不带** `--self-test`"的判据（`自检覆盖.py` 会核对两边是否一致）。
TARGETS: list[tuple[str, str, list[str]]] = [
    ("业务层重建", "业务层重建.py", ["--self-test"]),
    ("元数据一致性", "元数据一致性.py", ["--self-test"]),
    ("原始层开关一致性", "原始层开关一致性.py", ["--self-test"]),
    ("原始层接入", "原始层接入.py", ["--self-test"]),
    ("必驻层体检", "必驻层体检.py", ["--self-test"]),
    ("期货质检", "期货质检.py", ["--self-test"]),
    ("未定义名检查", "未定义名检查.py", ["--self-test"]),
    ("池库体检", "池库体检.py", ["--self-test"]),
    ("仓根洁净度", "仓根洁净度.py", ["--self-test"]),
    ("文本完整性", "文本完整性.py", ["--self-test"]),
    # 2026-10-22 第二批（`自检覆盖.py` 首跑点名的 9 个）：全部实测 `--self-test` rc=0。
    ("t5_业务层", "t5_业务层.py", ["--self-test"]),
    ("t6_指标库", "t6_指标库.py", ["--self-test"]),
    ("t9_口径回归", "t9_口径回归.py", ["--self-test"]),
    ("缺陷单体检", "缺陷单体检.py", ["--self-test"]),
    ("预设体检", "预设体检.py", ["--self-test"]),
    ("研报质检", "研报质检.py", ["--self-test"]),
    ("决策转订单", "决策转订单.py", ["--self-test"]),
    ("判据自检（本器）", "判据自检.py", ["--self-test"]),
    ("自检覆盖", "自检覆盖.py", ["--self-test"]),
    ("财务可重建性", "财务可重建性.py", ["--self-test"]),
    ("反模式扫描", "反模式扫描.py", ["--self-test"]),
    ("lake元数据体检", "lake元数据体检.py", ["--self-test"]),
    ("陷阱台账", "陷阱台账.py", ["--self-test"]),
    # 2026-10-23 追加（缺陷单 20261020-02 / 20261016-01）：契约兼容性 A 项换探针后的**回退警报器**。
    # 自检第 ⑥⑨ 例专门钉"不许把 status 的 rc 塞回存活判据"（本单根因），第 ⑩ 例钉流路由（A5）。
    # 有它才敢说"这条判据不会悄悄改回旧样子" —— 否则判据回退 + 自检没人跑 = 假安全。
    ("契约兼容性", "契约兼容性.py", ["--self-test"]),
    # 2026-10-24 追加：工作区归档台账 ↔ E 盘 junction 一致性判据（8 例，含 5 条负例）。
    ("工作区归档体检", "工作区归档体检.py", ["--self-test"]),
    # 2026-10-26 追加（DEF-20261026-24 / -39）：这两个域原来**没有** `--self-test`，
    # 新判据（A3 全历史 + 缺口账本 / T6 视图年集合 + 冻结基线登记）必须有人自动跑，
    # 否则又变成"判据写了没人调用"（本仓栽过四次：原始层质检自检 / 因子域 --full / 日志自检 / 日更机械自检）。
    ("公告质检", "公告质检.py", ["--self-test"]),
    ("财务质检", "财务质检.py", ["--self-test"]),
]


def _resolve(script: str) -> Path:
    r"""脚本定位：先 `质检\`，再 `策略契约\`（两个判据目录，见 `自检覆盖.SCAN_DIRS`）。"""
    p = QC / script
    if p.exists():
        return p
    alt = ROOT / "scripts" / "v2" / "策略契约" / script
    return alt if alt.exists() else p


def _self_test() -> int:
    """聚合器自检（**2 例**）：证明"子进程 rc 非 0 ⇒ 本域红"没有写反。"""
    import tempfile
    checks: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory() as td:
        ok_py = Path(td) / "ok.py"
        ok_py.write_text("raise SystemExit(0)\n", encoding="utf-8")
        bad_py = Path(td) / "bad.py"
        bad_py.write_text("raise SystemExit(1)\n", encoding="utf-8")
        r_ok, _ = _run_one("OK", str(ok_py), [], 60)
        r_bad, _ = _run_one("BAD", str(bad_py), [], 60)
        checks.append(("① 子进程 rc=0 ⇒ 判过", r_ok["ok"], f"rc={r_ok['rc']}"))
        checks.append(("② 子进程 rc=1 ⇒ 判红", not r_bad["ok"], f"rc={r_bad['rc']}"))
        r_missing, _ = _run_one("MISSING", str(Path(td) / "nope.py"), [], 60)
        checks.append(("③ 脚本不存在 ⇒ 判红（不许静默跳过）", not r_missing["ok"], r_missing["tail"][:40]))
    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def _run_one(name: str, script: str, args: list[str], timeout: int) -> tuple[dict, float]:
    p = Path(script)
    t0 = time.time()
    if not p.exists():
        return ({"name": name, "script": script, "rc": None, "ok": False,
                 "tail": "脚本不存在", "secs": 0.0}, 0.0)
    try:
        r = subprocess.run([PY, str(p), *args], capture_output=True, timeout=timeout,
                           cwd=str(ROOT))
        out = (r.stdout or b"").decode("utf-8", "replace").strip().split("\n")
        err = (r.stderr or b"").decode("utf-8", "replace").strip().split("\n")
        tail = out[-1] if out and out[-1] else (err[-1] if err else "")
        return ({"name": name, "script": p.name, "rc": r.returncode, "ok": r.returncode == 0,
                 "tail": tail[:160], "secs": round(time.time() - t0, 1)}, time.time() - t0)
    except subprocess.TimeoutExpired:
        return ({"name": name, "script": p.name, "rc": 124, "ok": False,
                 "tail": f"超时 >{timeout}s（该目标没跑完，不是通过）",
                 "secs": round(time.time() - t0, 1)}, time.time() - t0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="聚合器自检（3 例）")
    ap.add_argument("--only", help="只跑这些目标（逗号分隔显示名）")
    ap.add_argument("--timeout", type=int, default=300, help="单目标超时秒（默认 300）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    only = {x.strip() for x in (a.only or "").split(",") if x.strip()}
    if only:
        unknown = only - {n for n, _, _ in TARGETS}
        if unknown:
            print(f"✗ --only 里有不认识的目标：{sorted(unknown)}；"
                  f"可用：{[n for n, _, _ in TARGETS]}", file=sys.stderr)
            return 2
    targets = [t for t in TARGETS if not only or t[0] in only]

    results = []
    for name, script, args in targets:
        r, _ = _run_one(name, str(_resolve(script)), args, a.timeout)
        results.append(r)
        mark = "✓" if r["ok"] else "✗"
        print(f"  {mark} {name:20s} rc={str(r['rc']):4s} {r['secs']:5.1f}s  {r['tail']}")

    bad = [r for r in results if not r["ok"]]
    if a.json:
        print(json.dumps({"schema": 1, "ok": not bad, "command": COMMAND,
                          "data": {"targets": len(results), "failed": len(bad),
                                   "results": results}}, ensure_ascii=False))
        return 0 if not bad else 1

    print(f"==> {COMMAND} " + ("PASS" if not bad else f"FAIL（{len(bad)}/{len(results)} 红）"))
    if bad:
        print("  处置：`%PY% <脚本> --self-test` 单独跑，看是哪一条断言红了；"
              "红的自检说明**判据本身过期**（口径改了没跟着改）或**被测实现回退**，两者都不许放着")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
