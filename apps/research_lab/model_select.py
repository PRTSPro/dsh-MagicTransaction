# -*- coding: utf-8 -*-
"""OpenCode 通道的模型解析：免费优先 + 逐候选探活 + fail-closed。

## 为什么要有这个文件（2026-12-04 实测）

研究工场两个 driver（`ts/ts_native_driver.py`、`native_driver.py`）原先都把缺省模型写死成
`opencode-go/hy4-flash-free`。2026-12-04 实测该模型**已不在 OpenCode Go 套餐**：

    opencode run -m opencode-go/hy4-flash-free --format json "ping"
    → {"type":"error","error":{"type":"provider.invalid-request",
        "message":"Model hy4-flash-free isn't included in OpenCode Go. ...","status":400}}

而 `opencode models` **仍然列出它** ⇒ **目录可见 ≠ 套餐可用**，只能靠一次真实调用探活。
同批实测：`beam-free` → 403 `This model is not available in your country`；
`hungerg-free` → 410 `has been deprecated. Use step-5 instead`；
`iceman-contributor-free` → 可用。

## 口径（老板 2026-11-24 m02435「有免费就用免费」在 OpenCode 通道的落地）

1. **显式 `--model` / env 优先，且不探活** —— 用户自己钉的算他的选择（本轮修复前就是靠它跑通的）；
2. 否则按 `FREE_CANDIDATES` 顺序**逐个探活**，第一个通过者胜出（`hy4-flash-free` 排第一：
   套餐若恢复就自动回到历史缺省，读数可与 11-23/12-04 前口径对齐）；
3. **绝不静默回落到付费模型**：全不可用 ⇒ 抛 `ModelUnavailable`，driver 侧 fail-closed（rc=2）。

## 跑法

    python apps\\research_lab\\model_select.py --list        # 逐个探活并打印结论
    python apps\\research_lab\\model_select.py --self-test   # 判据自检（假探针，不烧任何调用）
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

#: 候选顺序 = 优先级。① 历史缺省（套餐恢复即自动回退到它，读数可比）
#: ② 2026-12-04 实测可用的免费模型 ③④ 实测不可用但保留（探活会跳过，套餐恢复也能接上）
FREE_CANDIDATES = (
    "opencode-go/hy4-flash-free",
    "opencode-go/iceman-contributor-free",
    "opencode-go/beam-free",
    "opencode-go/hungerg-free",
)

DEFAULT_EXE = str(Path.home() / "AppData" / "Roaming" / "npm" / "opencode.cmd")
PROBE_PROMPT = "只回答两个字：可用"
PROBE_TIMEOUT_S = 120

_RESOLVED: dict = {}


class ModelUnavailable(RuntimeError):
    """没有任何可用免费模型 —— fail-closed，绝不回落付费模型。"""


def _exe(exe: str | None = None) -> str:
    return exe or os.environ.get("ADATA_OPENCODE_CMD", DEFAULT_EXE)


def catalog(exe: str | None = None, timeout: int = 120) -> list[str]:
    """`opencode models` 的目录（只用于展示/诊断；**不能当可用性判据**）。"""
    try:
        cp = subprocess.run([_exe(exe), "models"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout)
    except Exception:                                          # noqa: BLE001
        return []
    out = []
    for ln in (cp.stdout or "").splitlines():
        s = ln.strip()
        if "/" in s and " " not in s:
            out.append(s)
    return out


def probe(model: str, exe: str | None = None, timeout: int = PROBE_TIMEOUT_S) -> tuple[bool, str]:
    """真调一次最短 prompt 判「套餐内可用」。返回 (ok, 说明)。

    判据：rc==0 **且** 输出里没有 `"type":"error"` 的 provider 级错误。
    失败信息原样带回来（400 套餐不在 / 403 地区 / 410 已弃用 / 超时），供 resolve 汇总。
    """
    d = tempfile.mkdtemp(prefix="oc_probe_")
    try:
        cp = subprocess.run([_exe(exe), "run", "-m", model, "--format", "json", PROBE_PROMPT],
                            cwd=d, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"探活超时({timeout}s)"
    except Exception as e:                                     # noqa: BLE001
        return False, f"探活异常 {type(e).__name__}: {e}"
    blob = ((cp.stdout or "") + "\n" + (cp.stderr or "")).strip()
    if cp.returncode != 0:
        msg = " | ".join(blob.splitlines()[:2])[:300]
        return False, f"rc={cp.returncode} {msg}".strip()
    if '"type":"error"' in blob:
        msg = " | ".join(blob.splitlines()[:2])[:300]
        return False, f"provider 错误 {msg}"
    return True, "可用"


def resolve(explicit: str | None = None, exe: str | None = None,
            candidates=None, probe_fn=None, log=None, use_cache: bool = True) -> str:
    """解析出要用的模型 id。`probe_fn` 可注入（自检不烧调用）。

    - `explicit` 非空 ⇒ 原样返回（**不探活**：用户钉的选择）；
    - 否则逐个候选探活，第一个通过者返回；全失败 ⇒ `ModelUnavailable`（fail-closed）。
    """
    if explicit:
        if log:
            log(f"模型：显式指定 {explicit}（不探活）")
        return explicit
    cands = tuple(candidates or FREE_CANDIDATES)
    key = (exe or "", cands)
    if use_cache and key in _RESOLVED:
        return _RESOLVED[key]
    probe_fn = probe_fn or (lambda m: probe(m, exe=exe))
    errs = []
    for m in cands:
        ok, why = probe_fn(m)
        if log:
            log(f"模型探活 {m}: {'✓ ' if ok else '✗ '}{why}")
        if ok:
            _RESOLVED[key] = m
            return m
        errs.append(f"{m} → {why}")
    raise ModelUnavailable("没有可用的免费模型（不回落付费）：\n  - " + "\n  - ".join(errs))


# ---------------------------------------------------------------- 自检（不烧调用）
def _self_test() -> int:
    fails = []

    def chk(name, cond, detail=""):
        print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
        if not cond:
            fails.append(name)

    # ① 第一个候选可用 ⇒ 选它
    calls = []

    def p_ok(m):
        calls.append(m)
        return True, "可用"
    got = resolve(candidates=("A", "B"), probe_fn=p_ok, use_cache=False)
    chk("① 首个可用即选中", got == "A" and calls == ["A"], f"{got} / calls={calls}")

    # ② hy4 不可用、iceman 可用 ⇒ 跳到 iceman（不缺省到付费）
    def p_hy4_dead(m):
        return (False, "400 套餐不含") if m.endswith("hy4-flash-free") else (True, "可用")
    got = resolve(candidates=("opencode-go/hy4-flash-free", "opencode-go/iceman-contributor-free"),
                  probe_fn=p_hy4_dead, use_cache=False)
    chk("② hy4 不在套餐 ⇒ 落到可用免费模型", got == "opencode-go/iceman-contributor-free", got)

    # ③ 全不可用 ⇒ ModelUnavailable（**不许回落付费**）
    def p_all_dead(m):
        return False, "rc=1 400"
    try:
        resolve(candidates=("A", "B"), probe_fn=p_all_dead, use_cache=False)
        chk("③ 全不可用 ⇒ fail-closed", False, "未抛异常（危险）")
    except ModelUnavailable as e:
        chk("③ 全不可用 ⇒ fail-closed", "A" in str(e) and "B" in str(e), str(e).splitlines()[0])

    # ④ 显式指定 ⇒ 不探活、原样返回
    calls.clear()

    def p_should_not_call(m):
        calls.append(m)
        return True, "可用"
    got = resolve(explicit="opencode-go/x-free", candidates=("A",), probe_fn=p_should_not_call,
                  use_cache=False)
    chk("④ 显式指定不探活", got == "opencode-go/x-free" and calls == [], f"{got} / calls={calls}")

    # ⑤ 候选表本身不含付费名（防有人把付费模型塞进缺省链）
    paid = [c for c in FREE_CANDIDATES if not c.endswith("-free")]
    chk("⑤ 缺省候选全是 -free", not paid, str(paid))

    print(f"SELFTEST: {'ALL PASS' if not fails else 'FAILED'}  (5 例)")
    return 0 if not fails else 1


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="研究工场 · OpenCode 模型解析（免费优先 + 探活）")
    ap.add_argument("--list", action="store_true", help="逐个探活并打印结论")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--model", default="", help="显式模型（给了就不探活）")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    if a.list:
        try:
            print("解析结果：", resolve(a.model or None, log=print))
            return 0
        except ModelUnavailable as e:
            print(f"✗ {e}")
            return 2
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
