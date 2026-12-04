#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""回测 runs **归档计划**：每晚只跑 `runs prune --plan`、记数、判红（不搬运一个字节）。

为什么有它（`DEF-20261103-01` ③ 防复发，2026-12-01）：
    2026-12-01 按老板批的口径把 262 个 7 天以上的已完成 run 归档到
    `G:\A-data_archive\回测runs_gc_20261201\`（源目录 1240 → 978），但**静下来一查**：
    `runs prune` 没有排进任何自动化链（`日更机械.py` / `tasks.json` / prompts 全无命中）
    ⇒ 目录会被慢慢长回来，而**没人知道长到多少了**。所以补一个"计划档"排期：
      · 每晚跑 `runs prune --plan`（**只读**，一个字节都不动）；
      · 把「候选数 / 可回收 MB / 跳过理由 / 总目录数」落 `_state\回测runs\归档计划.jsonl`；
      · 计划步**产出缺失 / rc≠0 / 不是 JSON / 少了键** ⇒ **rc=1**（fail-closed，不许静默当 0）。

🔴 本工具**不 apply**：白天不自动归档（避免抢 IO/误搬）；真要自动搬是另一个决定。

跑法
====
    %PY% scripts\v2\质检\runs归档计划.py            # 跑 plan + 记数；rc=0 正常 / 1 判红
    %PY% scripts\v2\质检\runs归档计划.py --json     # 末尾追加 envelope schema=1
    %PY% scripts\v2\质检\runs归档计划.py --from-file <已存的 plan JSON>   # 演练/回放（不调 prune）
    %PY% scripts\v2\质检\runs归档计划.py --self-test                    # 自证能红

台账
====
    `_state\回测runs\归档计划.jsonl`（只增不改，一行一次）：
      {"at","ok","candidates","reclaim_mb","runs_total","skipped_by_reason","source","error"}

退出码：0 计划正常 / 1 计划缺失或解析失败（含 prune 自身 rc≠0）/ 2 用法错误
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from 路径 import ROOT                                              # noqa: E402
from _common import emit_verdict                                   # noqa: E402

COMMAND = "runs归档计划"
LEDGER = ROOT / "_state" / "回测runs" / "归档计划.jsonl"
#: 计划里**必须有**的键（缺一个就判红：口径变了要显式改这里，不许静默少一项）
REQUIRED_KEYS = ("candidates", "reclaim_mb", "runs_total", "skipped_by_reason")
PLAN_TIMEOUT_S = 600


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def judge_plan_payload(text: str, *, rc: int | None = 0) -> tuple[list[str], dict]:
    """纯函数：把 `runs prune --plan --json` 的 stdout 判成 `(fails, stats)`。

    可红回归全部打在这里（自检与主流程共用一份口径，防两套实现漂移）。
    """
    fails: list[str] = []
    stats: dict = {}
    if rc is not None and rc != 0:
        fails.append(f"计划步 rc={rc}（`runs prune --plan` 本身失败）")
    body = (text or "").strip()
    if not body:
        fails.append("计划步输出为空（没有 `runs prune --plan --json` 的读数）")
        return fails, stats
    env = None
    try:
        env = json.loads(body.splitlines()[-1] if body.lstrip().startswith(("{", "[")) is False
                         else body)
    except Exception:                                               # noqa: BLE001
        # 允许人类可读输出在前、envelope 在最后一行（本仓 CLI 规范）
        for ln in reversed(body.splitlines()):
            ln = ln.strip()
            if not ln.startswith("{"):
                continue
            try:
                env = json.loads(ln)
                break
            except Exception:                                       # noqa: BLE001
                continue
    if not isinstance(env, dict):
        fails.append("计划步输出**解析失败**（不是合法 JSON）")
        return fails, stats
    data = env.get("data") if isinstance(env.get("data"), dict) else env
    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        fails.append("计划读数**缺键**：" + "、".join(missing)
                     + "（口径变了要显式改 REQUIRED_KEYS，不许静默少一项）")
    for k in ("candidates", "runs_total"):
        if k in data and not isinstance(data[k], int):
            fails.append(f"{k} 不是整数（{data[k]!r}）⇒ 读数不可信")
    if "skipped_by_reason" in data and not isinstance(data["skipped_by_reason"], dict):
        fails.append("skipped_by_reason 不是对象 ⇒ 说不清「为什么跳过」")
    for k in REQUIRED_KEYS:
        if k in data:
            stats[k] = data[k]
    if env.get("ok") is False and not fails:
        fails.append("envelope ok=false（计划步自报失败）")
    return fails, stats


def run_plan() -> tuple[int, str]:
    """真跑 `runs prune --plan --json`（只读）。返回 `(rc, stdout)`。"""
    cmd = [sys.executable, "-m", "apps.strategy", "runs", "prune", "--plan", "--json"]
    try:
        cp = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=PLAN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError as exc:                                          # noqa: BLE001
        return 127, f'{{"ok": false, "error": "{exc}"}}'
    return cp.returncode, (cp.stdout or "") + (("\n" + cp.stderr) if cp.returncode else "")


def append_ledger(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _fmt(stats: dict) -> str:
    return ("候选 %s / 可回收 %s MB / 总目录 %s｜跳过理由 %s"
            % (stats.get("candidates"), stats.get("reclaim_mb"), stats.get("runs_total"),
               json.dumps(stats.get("skipped_by_reason") or {}, ensure_ascii=False)))


def cmd_main(a) -> int:
    if a.from_file:
        p = Path(a.from_file)
        if not p.is_file():
            print(f"bad_args：--from-file 不存在：{p}", file=sys.stderr)
            return 2
        rc, text = 0, p.read_text(encoding="utf-8", errors="replace")
        source = f"file:{p}"
    else:
        rc, text = run_plan()
        source = "runs prune --plan"
    fails, stats = judge_plan_payload(text, rc=rc)
    ok = not fails
    ledger = Path(a.ledger) if a.ledger else LEDGER
    try:
        append_ledger(ledger, {"at": _now(), "ok": ok, "source": source,
                               "error": "；".join(fails)[:500] or None, **stats})
    except OSError as exc:                                          # noqa: BLE001
        print(f"[{COMMAND}] ⚠ 台账写入失败（{exc}）—— 不影响判据", flush=True)
    if ok:
        print(f"[{COMMAND}] ✓ 归档计划正常：{_fmt(stats)}（只读，不含 --apply）", flush=True)
    else:
        for f in fails:
            print(f"[{COMMAND}] ✗ {f}", flush=True)
        print(f"[{COMMAND}] 处置：先手动跑 "
              f"`{sys.executable} -m apps.strategy runs prune --plan --json` 看错在哪"
              f"（cwd={ROOT}）", flush=True)
    if a.json:
        emit_verdict(COMMAND, "PASS" if ok else "FAIL",
                     notes=fails, extra={"source": source, "ledger": str(ledger), **stats})
    return 0 if ok else 1


def self_test() -> int:
    bad = 0
    n = 0

    def chk(name: str, cond: bool, detail: str = "") -> None:
        nonlocal bad, n
        n += 1
        if not cond:
            bad += 1
        print(f"  {'✓' if cond else '✗'} {name}" + (f" —— {detail}" if detail and not cond else ""))

    # 夹具直接用 JSON 字符串（**不要**用 dict 字面量拼 envelope：`跨域写登记` D3 按行为认，
    # 会把"含 schema+ok 的 dict 进了 json.dumps"判成又一份私有 envelope 实现 —— 2026-12-01 实测踩过）
    good = ('{"schema": 1, "ok": true, "data": {"candidates": 12, "reclaim_mb": 34.5, '
            '"runs_total": 900, "skipped_by_reason": {"keep_last": 20, '
            '"protected_no_artifact": 3}}}')
    f1, s1 = judge_plan_payload(good, rc=0)
    chk("① 正常计划 ⇒ 0 红且取到计数", not f1 and s1.get("candidates") == 12
        and s1.get("reclaim_mb") == 34.5, str((f1, s1)))
    f2, _ = judge_plan_payload("", rc=0)
    chk("② 空输出 ⇒ 判红（产出缺失不是 PASS）", any("为空" in x for x in f2), str(f2))
    f3, _ = judge_plan_payload("not-json-at-all", rc=0)
    chk("③ 非 JSON ⇒ 判红", any("解析失败" in x for x in f3), str(f3))
    f4, _ = judge_plan_payload(json.dumps({"ok": True, "data": {"candidates": 1}}), rc=0)
    chk("④ 缺键 ⇒ 判红并点名", any("缺键" in x and "reclaim_mb" in x for x in f4), str(f4))
    f5, _ = judge_plan_payload(good, rc=1)
    chk("⑤ 计划步 rc≠0 ⇒ 判红（不许把失败当 0 候选）", any("rc=1" in x for x in f5), str(f5))
    f6, s6 = judge_plan_payload(json.dumps({"ok": True, "data": {
        "candidates": 0, "reclaim_mb": 0.0, "runs_total": 700,
        "skipped_by_reason": {}}}), rc=0)
    chk("⑥ 反向控制：0 候选也合法 ⇒ 不误判（没有东西可回收不是缺陷）",
        not f6 and s6.get("candidates") == 0, str((f6, s6)))
    f7, _ = judge_plan_payload(json.dumps({"ok": False, "data": {
        "candidates": 1, "reclaim_mb": 1.0, "runs_total": 2,
        "skipped_by_reason": {}}}), rc=0)
    chk("⑦ envelope ok=false ⇒ 判红", any("ok=false" in x for x in f7), str(f7))
    f8, _ = judge_plan_payload('人读输出一行\n{"schema": 1, "ok": true, "data": '
                               '{"candidates": 5, "reclaim_mb": 1.5, "runs_total": 9, '
                               '"skipped_by_reason": {}}}', rc=0)
    chk("⑧ 人读在前 + envelope 在最后一行 ⇒ 仍能解析（本仓 CLI 规范）",
        not f8, str(f8))
    print(f"自检：{n - bad}/{n} 通过")
    return 0 if bad == 0 else 1


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="回测 runs 归档计划（只读 + 记数 + 判红）")
    ap.add_argument("--json", action="store_true", help="末尾追加 envelope schema=1")
    ap.add_argument("--self-test", dest="self_test", action="store_true", help="自证能红")
    ap.add_argument("--from-file", dest="from_file", default="", help="回放已存的 plan JSON（不调 prune）")
    ap.add_argument("--ledger", default="", help="台账路径（演练用；缺省 _state\\回测runs\\归档计划.jsonl）")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    return cmd_main(a)


if __name__ == "__main__":
    sys.exit(main())
