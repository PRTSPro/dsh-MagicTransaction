# -*- coding: utf-8 -*-
r"""原始层开关一致性（`ADATA_RAW_LAYER`）—— **只问谓词，不落盘**。

**背景（2026-10-18 踩过两次，都记在这）**

`ADATA_RAW_LAYER` 的判定式逐字相同地存在于 **5 处**：四份落盘实现的开关谓词
（`_cryptosrc.py` · `_原始层助手.py` · `公告日更.py` · `研报日更.py`）
+ 存储层自己（`原始层.py::_enabled()`）。
漏改一处 ⇒ 两种**都不报错**的故障：开关关了某域还在写 / 没关某域静默不落盘。
2026-10-18 的收敛把**落盘骨架**收成一份，但**谓词仍是各域一份** ⇒ 需要这条判据。

**为什么不用"真跑四份实现、数落盘文件"**（那是第一版，已废弃）
那样必须把原始层根重定向到临时目录才安全，而 `原始层.write()` 的根是**模块全局常量**：
四份实现里任何一处提前缓存了根，重定向就**静默失效、把测试产物写进真原始层**
（实测发生过：每跑一次就往 `ann/2026-10-13` 与 `rep/2026-10-12` 重写一遍同名文件 ——
内容与已有文件逐字节相同，所以没造成损坏，但那是**运气**不是设计）。
⇒ 本条判据**完全不落盘**：只调用各实现的**开关谓词**，与**判据自己写死的期望式**比对，
两档（`0` / `1`）各问一次。谓词是纯函数（只读环境变量），调用它不触发任何 I/O。

判据：五个谓词的返回值在每一档下都等于期望值；任一不符 ⇒ FAIL。
用法：
    python scripts\v2\质检\原始层开关一致性.py [--json] [--self-test]
退出码：0 通过 / 1 失败 / 2 bad_args
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
V2 = ROOT / "scripts" / "v2"
LANDING = V2 / "落地"
for _p in (V2, LANDING):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _want(env: str) -> bool:
    """期望式（判据自己写死，**不 import 被测代码的常量** —— 否则等于拿被测者证明被测者）。"""
    return env.strip().lower() not in ("0", "false", "no", "off")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _probes() -> dict:
    """各实现的**开关谓词**（纯函数，只读环境变量；调用不触发任何写）。"""
    A = _load("SW2_cryptosrc", V2 / "_cryptosrc.py")
    B = _load("SW2_助手", LANDING / "_原始层助手.py")
    C = _load("SW2_ann", LANDING / "公告日更.py")
    D = _load("SW2_rep", LANDING / "研报日更.py")
    import 原始层 as RAW

    return {
        "_cryptosrc._raw_on": getattr(A, "_raw_on", None),
        "_原始层助手._on": getattr(B, "_on", None),
        "公告日更._raw_on": getattr(C, "_raw_on", None),
        "研报日更._raw_on": getattr(D, "_raw_on", None),
        "原始层._enabled": getattr(RAW, "_enabled", None),
    }


def run() -> dict:
    probes = _probes()
    rows: list[dict] = []
    for env in ("0", "1"):
        os.environ["ADATA_RAW_LAYER"] = env
        want = _want(env)
        for name, fn in probes.items():
            if fn is None:
                rows.append({"env": env, "impl": name, "got": None, "want": want,
                             "ok": False, "note": "取不到谓词（实现改名了？）"})
                continue
            try:
                got = bool(fn())
            except Exception as e:  # noqa: BLE001
                rows.append({"env": env, "impl": name, "got": None, "want": want,
                             "ok": False, "note": f"{type(e).__name__}: {e}"})
                continue
            rows.append({"env": env, "impl": name, "got": got, "want": want, "ok": got == want})
    os.environ.pop("ADATA_RAW_LAYER", None)
    return {"rows": rows, "ok": all(r["ok"] for r in rows)}


def _self_test() -> int:
    """判据自证（**不落盘**）：① 干净基线必绿；② 注入一条"0 档仍返回 True"的坏谓词 ⇒ 必红。"""
    checks: list[tuple[str, bool, str]] = []
    base = run()
    checks.append(("干净基线：两档五个谓词全对", base["ok"],
                   json.dumps(base["rows"], ensure_ascii=False)))
    rows = []
    for env in ("0", "1"):
        os.environ["ADATA_RAW_LAYER"] = env
        want = _want(env)
        got = True                                   # 坏谓词：无视开关
        rows.append({"env": env, "impl": "注入的坏谓词", "got": got, "want": want,
                     "ok": got == want})
    os.environ.pop("ADATA_RAW_LAYER", None)
    checks.append(("注入『0 档仍返回 True 的谓词』⇒ 必红",
                   any(not r["ok"] for r in rows), json.dumps(rows, ensure_ascii=False)))
    ok = sum(1 for _, c, _ in checks if c)
    for name, c, detail in checks:
        print(("  ✓ " if c else "  ✗ ") + name + ("" if c else f"  <-- {detail}"))
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="原始层开关一致性（ADATA_RAW_LAYER；只问谓词不落盘）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    res = run()
    if a.json:
        print(json.dumps({"schema": 1, "ok": res["ok"], "command": "原始层开关一致性",
                          "data": {"rows": res["rows"], "note": "只调谓词，不落盘"}},
                         ensure_ascii=False))
        return 0 if res["ok"] else 1
    print("原始层开关一致性（ADATA_RAW_LAYER；**只问谓词、不落盘**）")
    for r in res["rows"]:
        mark = "✓" if r["ok"] else "✗"
        note = f"  {r['note']}" if r.get("note") else ""
        print(f"  {mark} ADATA_RAW_LAYER={r['env']} · {r['impl']:<22} "
              f"返回 {r['got']}（期望 {r['want']}）{note}")
    print(f"判读：{'PASS' if res['ok'] else 'FAIL'} —— "
          + ("五处谓词在关/开两档下行为一致" if res["ok"]
             else "**有实现与期望式不符**：开关关了它还想写，或没关它不写（两种都不报错）"))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
