# -*- coding: utf-8 -*-
r"""看板指标库 —— 门禁域载体：仪表台 K 线看板的加密指标库（v1.2.0）必须"源码=构建=可算"。

## 为什么需要这一域

2026-11-14 把过去临时 HTML 里散落的指标（CMO/VHF/ER/er_signed/NEW2）固化进
`apps\dsh_chart_board\indicators\`，再编译成客户端 chunk。这条链有三个**静默腐烂点**，
任何一个烂掉页面都只是"指标没出来"或"参数不生效"，不会报错：

  1. **改了库没重建**：浏览器读的是 `ui\client.indicators.js`，源码在 `indicators\`；
     两者靠 `sourceHash` 对齐（Host `/chart-board/api/indicators` 也用它）。不重建 ⇒ 页面用旧算法。
  2. **schema/help 漂移**：每个变体必须有参数（全部可调参）、族 README 必须提到每个变体 id、
     市场 README 必须提到每个族目录 —— 这些是"下次能照着加指标"的唯一保障。
  3. **算法退化**：cb 指标与独立朴素 oracle 逐点对拍（≤1e-9）、前导 null、er/er_signed 恒等。

## 本域跑什么（判据口径**一个字都不复制**）

  · `tools\build-indicator-chunk.mjs --check`：schema + README 覆盖 + **chunk 过期**（sourceHash 不符）判红；
  · `tools\selftest-indicators-lib.mjs`：chunk 可执行 + meta 齐全 + hash 一致 + 5 个 cb 指标对拍。

本脚本只是**门禁适配层**：跑两个工具、判退出码与结论行、把读数翻成门禁能读的判读。
**要改判据请改工具**，不要在门禁侧写第二份口径（分叉 = 两套假判据）。

## 判红规则（任一命中即 rc=1）

  1. **Node 不可用 ⇒ 判红**（fail-closed）。判据没跑成不许当绿。
  2. 工具缺失 / 起不来 / 超时 / 退出码非 0。
  3. 结论行缺失或解析不出 hash / files / variants ⇒ 判红（工具被改坏或没跑完）。
  4. **适配层自证失败**：在临时副本上必须能制造三种红 ——
     a) 删掉 chunk（过期/缺失）、b) 参数 default 越界（schema）、c) 变体 id 没写进族 README。
     正例副本必须绿。三种红有一种变不红 ⇒ 判据接线断了，本域必须红。

## 用法

    %PY% scripts\v2\质检\看板指标库.py            # 门禁调用形态
    %PY% scripts\v2\质检\看板指标库.py --json     # 机器接口（envelope schema=1，末行）
    %PY% scripts\v2\质检\看板指标库.py --no-self-test   # 跳过适配层自证（调试用，门禁不许用）
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from 路径 import ROOT  # noqa: E402
from _cli import emit_envelope  # noqa: E402

COMMAND = "看板指标库"
PKG = ROOT / "apps" / "dsh_chart_board"
BUILD_TOOL = PKG / "tools" / "build-indicator-chunk.mjs"
SELFTEST_TOOL = PKG / "tools" / "selftest-indicators-lib.mjs"
TIMEOUT_S = 120

_RE_CHECK = re.compile(r"^ok --check files=(\d+) variants=(\d+) hash=([0-9a-f]{64})", re.M)
_RE_SELFTEST = re.compile(r"selftest-indicators-lib: (PASS|FAILED)（变体 (\d+) / cb (\d+) / hash ([0-9a-f]{12})")
_RE_BUILD_ERR = re.compile(r"指标库校验失败|--check 失败|指标库为空")


def _find_node(explicit: str | None) -> "tuple[str | None, str]":
    """→ `(node 路径, 失败原因)`；找不到就给原因，由调用方判红。"""
    if explicit:
        return (explicit, "") if Path(explicit).is_file() else (None, f"--node 指定的解释器不存在：{explicit}")
    import os
    for cand in (os.environ.get("ADATA_NODE"), "node", "node.exe"):
        if not cand:
            continue
        found = shutil.which(cand)
        if found:
            return found, ""
    return None, "PATH 里找不到 node（可用 `--node <路径>` 或环境变量 ADATA_NODE 指定）"


def _run(node: str, tool: Path, *, cwd: Path, args: "tuple[str, ...]" = (), timeout: int = TIMEOUT_S) -> dict:
    t0 = time.monotonic()
    if not tool.is_file():
        return {"rc": 3, "text": f"判据工具缺失：{tool}", "seconds": 0.0}
    try:
        proc = subprocess.run([node, str(tool), *args], capture_output=True, timeout=timeout, cwd=str(cwd))
    except subprocess.TimeoutExpired:
        return {"rc": 124, "text": f"判据工具超时（>{timeout}s）：{tool}", "seconds": time.monotonic() - t0}
    except OSError as exc:  # noqa: BLE001
        return {"rc": 3, "text": f"判据工具起不来（{type(exc).__name__}: {exc}）：{tool}", "seconds": time.monotonic() - t0}
    text = (proc.stdout or b"").decode("utf-8", "replace") + (proc.stderr or b"").decode("utf-8", "replace")
    return {"rc": proc.returncode, "text": text, "seconds": time.monotonic() - t0}


def _copy_pkg(dst_parent: Path) -> Path:
    """把判据需要的最小树复制到临时目录（indicators + tools + ui），不碰仓库文件。"""
    pkg = dst_parent / "pkg"
    for name in ("indicators", "tools", "ui"):
        src = PKG / name
        if not src.is_dir():
            raise FileNotFoundError(f"源码树缺目录：{src}")
        shutil.copytree(src, pkg / name)
    return pkg


def _mutate_first_json(pkg: Path, mutate) -> str:
    """对第一个变体 JSON 施加 mutate(doc)；返回相对路径（诊断用）。"""
    for p in sorted((pkg / "indicators").rglob("*.json")):
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or "params" not in doc:
            continue
        mutate(doc)
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return str(p.relative_to(pkg))
    raise FileNotFoundError("临时副本里找不到变体 JSON")


def _self_test(node: str) -> "tuple[bool, list[str]]":
    """适配层自证：临时副本上三种病必须判红、原样副本必须绿。"""
    lines: list[str] = []
    base = Path(tempfile.mkdtemp(prefix="_ind_lib_gate_selftest_"))
    try:
        # ① 正例：原样副本必须绿
        pkg = _copy_pkg(base / "green")
        r_ok_build = _run(node, pkg / "tools" / "build-indicator-chunk.mjs", cwd=pkg, args=("--check",))
        r_ok_self = _run(node, pkg / "tools" / "selftest-indicators-lib.mjs", cwd=pkg)
        if r_ok_build["rc"] != 0 or r_ok_self["rc"] != 0:
            lines.append(f"正例副本不绿：build rc={r_ok_build['rc']} / selftest rc={r_ok_self['rc']}")
            lines.append((r_ok_build["text"] + r_ok_self["text"])[-800:])
            return False, lines

        # ② 删 chunk ⇒ --check 必须红（过期/缺失）
        pkg2 = _copy_pkg(base / "stale")
        (pkg2 / "ui" / "client.indicators.js").unlink()
        r = _run(node, pkg2 / "tools" / "build-indicator-chunk.mjs", cwd=pkg2, args=("--check",))
        if r["rc"] == 0 or not _RE_BUILD_ERR.search(r["text"]):
            lines.append(f"删 chunk 后 --check 没判红（rc={r['rc']}）：{r['text'][-400:]}")
            return False, lines
        lines.append("删 chunk → 红")

        # ③ 参数 default 越界 ⇒ schema 必须红
        pkg3 = _copy_pkg(base / "bad_param")
        rel = _mutate_first_json(pkg3, lambda d: d["params"][0].__setitem__(
            "default", float(d["params"][0]["max"]) + 1.0))
        r = _run(node, pkg3 / "tools" / "build-indicator-chunk.mjs", cwd=pkg3, args=("--check",))
        if r["rc"] == 0 or "不在" not in r["text"]:
            lines.append(f"参数越界（{rel}）没判红（rc={r['rc']}）：{r['text'][-400:]}")
            return False, lines
        lines.append("参数越界 → 红")

        # ④ 变体 id 没写进族 README ⇒ 文档覆盖必须红
        pkg4 = _copy_pkg(base / "bad_readme")
        rel = _mutate_first_json(pkg4, lambda d: d.__setitem__("id", str(d["id"]) + "_x"))
        r = _run(node, pkg4 / "tools" / "build-indicator-chunk.mjs", cwd=pkg4, args=("--check",))
        if r["rc"] == 0 or "README" not in r["text"]:
            lines.append(f"README 未覆盖变体（{rel}）没判红（rc={r['rc']}）：{r['text'][-400:]}")
            return False, lines
        lines.append("README 未覆盖 → 红")
        return True, lines
    except Exception as exc:  # noqa: BLE001 —— 自证本身跑不起来 = 接线坏了，必须红
        lines.append(f"自证过程异常：{type(exc).__name__}: {exc}")
        return False, lines
    finally:
        shutil.rmtree(base, ignore_errors=True)


def evaluate(node: str | None, *, timeout: int = TIMEOUT_S, self_test: bool = True) -> dict:
    reasons: list[str] = []
    checks: dict = {}
    if node is None:
        return {"ok": False, "reasons": ["Node 不可用（判据没跑成不许当绿）"], "checks": checks}

    build = _run(node, BUILD_TOOL, cwd=PKG, args=("--check",), timeout=timeout)
    checks["build"] = {"rc": build["rc"], "seconds": round(build["seconds"], 2), "text": build["text"]}
    m = _RE_CHECK.search(build["text"])
    if build["rc"] != 0:
        reasons.append(f"构建判据红（rc={build['rc']}）：{build['text'].strip()[-600:]}")
    elif m is None:
        reasons.append("构建判据输出里没有 `ok --check files=… variants=… hash=…` ⇒ 工具没跑完/被改坏")
    else:
        checks["files"] = int(m.group(1))
        checks["variants"] = int(m.group(2))
        checks["hash"] = m.group(3)
        if checks["files"] == 0 or checks["variants"] == 0:
            reasons.append(f"指标库为空（files={checks['files']} variants={checks['variants']}）⇒ 判据什么都没验到")

    selfrun = _run(node, SELFTEST_TOOL, cwd=PKG, timeout=timeout)
    checks["selftest"] = {"rc": selfrun["rc"], "seconds": round(selfrun["seconds"], 2), "text": selfrun["text"]}
    sm = _RE_SELFTEST.search(selfrun["text"])
    if selfrun["rc"] != 0 or sm is None or sm.group(1) != "PASS":
        reasons.append(f"指标库自检红（rc={selfrun['rc']}）：{selfrun['text'].strip()[-600:]}")
    else:
        checks["selftest_variants"] = int(sm.group(2))
        checks["selftest_cb"] = int(sm.group(3))
        if "hash" in checks and not checks["hash"].startswith(sm.group(4)):
            reasons.append(f"两份判据的 hash 不一致：build={checks['hash'][:12]}… selftest={sm.group(4)}…")
        if "variants" in checks and checks["variants"] != checks["selftest_variants"]:
            reasons.append(f"两份判据的变体数不一致：build={checks['variants']} selftest={checks['selftest_variants']}")

    if self_test:
        passed, lines = _self_test(node)
        checks["self_test"] = {"ok": passed, "lines": lines}
        if not passed:
            reasons.append("适配层自证失败（判据接线断了，绿读数不可信）：" + "；".join(lines))

    checks["seconds"] = round(sum(v.get("seconds", 0) for v in checks.values() if isinstance(v, dict)), 2)
    return {"ok": not reasons, "reasons": reasons, "checks": checks}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="看板指标库门禁域")
    ap.add_argument("--json", action="store_true", help="输出 envelope JSON（末行）")
    ap.add_argument("--node", default=None, help="node 解释器路径（默认 PATH / ADATA_NODE）")
    ap.add_argument("--timeout", type=int, default=TIMEOUT_S)
    ap.add_argument("--no-self-test", action="store_true", help="跳过适配层自证（调试用）")
    args = ap.parse_args(argv)

    node, why = _find_node(args.node)
    result = evaluate(node, timeout=args.timeout, self_test=not args.no_self_test)
    if node is None:
        result["reasons"].insert(0, why)
        result["ok"] = False

    c = result["checks"]
    summary = (f"files={c.get('files')} variants={c.get('variants')} hash={str(c.get('hash') or '')[:12]}… "
               f"自检={'PASS' if c.get('selftest', {}).get('rc') == 0 else 'FAIL'}")
    if result["ok"]:
        print(f"{COMMAND}：PASS（{summary} / 自证={'PASS' if c.get('self_test', {}).get('ok') else 'SKIP'}）")
    else:
        print(f"{COMMAND}：FAIL（{len(result['reasons'])} 项）")
        for r in result["reasons"]:
            print("  - " + r)
        print("  · " + summary)
    if args.json:
        emit_envelope(COMMAND, bool(result["ok"]), data=result["checks"],
                      code="" if result["ok"] else "indicator_library_red",
                      msg="；".join(result["reasons"])[:2000])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
