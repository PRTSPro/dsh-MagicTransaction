# -*- coding: utf-8 -*-
r"""客户端插件形态 —— 门禁域载体：apps 下每个声明 `dsh.client` 的包，导出形态能不能被 Cordis 挂上。

## 事故（2026-11-12，本域存在的唯一理由）

19:11 新加的本地插件 `@local/dsh-chart-board-ui`（`apps\dsh_chart_board\ui\client.js`）的工厂
返回了**普通对象**（只有 ChartBoardPanel/version/vendor/loadVendor，没有 `apply`），
宿主把它当插件条目交给 Cordis：

    Failed to load plugins
    invalid plugin, expect function or object with an "apply" method, received object

⇒ **整个客户端插件树初始化失败、仪表台白屏**。当时 17 项 `verify-chunk` 全绿 ——
它只验"chunk 能不能加载"，不验"导出的东西是不是插件"。

## 本域跑什么（判据口径**一个字都不复制**）

两个已交付的判据工具（`apps\dsh_chart_board\tools\`，README「自检四条」）：

  · **静态** `check-client-plugin-shape.mjs`：逐包在隔离环境**真跑一遍入口 bundle**、取 exports、
    按 `isDynamicCordisPlugin`（function，或 object 且 apply 是函数）判形态；自带 7 个内存夹具**恒跑**。
  · **动态** `verify-plugin-load.mjs`：按真实 loader 语义组 boot graph（含跨包 `require.async`
    懒加载链）再逐包 import —— 抓"两个包注册同一个模块 id"这类**同处一室才暴露**的错。

本脚本只是**门禁适配层**：跑这两个工具、判它们的退出码与结论行、把读数翻成门禁能读的判读。
工具改了本域自动跟上；**要改判据请改工具，不要在门禁侧写第二份口径**（分叉 = 两套假判据）。

## 判红规则（四条，任一命中即 rc=1；包名/文件/形态/同源报错语义由工具原样打出）

  1. **Node 不可用 ⇒ 判红**（fail-closed）。理由：DSH 宿主本身就要求 Node（本机实测 v24.17.0），
     没有 Node 的环境里仪表台根本起不来；**判据没跑成不许当绿**（本仓最忌讳的假绿）。
  2. 工具缺失 / 起不来 / 超时 / 退出码非 0。
  3. 工具自己的**判据自检没 PASS**（`SELFTEST PASS x/y`，内存夹具证明判据能变红 —— 判据失灵比数据坏更危险）。
  4. 扫描到 **0 个**声明 `dsh.client` 的包 ⇒ 判红（根目录选错 / 发现逻辑坏了都是"什么都没验"，
     而它会伪装成 `RESULT PASS 0/0` = 静默假绿）。

  ⚠️ 非 web 平台的包由工具打印 `SKIP` 且**不计失败**（口径在工具里，本域不重复判断）。

## 用法

    %PY% scripts\v2\质检\客户端插件形态.py                        # 扫全仓 apps（门禁调用形态）
    %PY% scripts\v2\质检\客户端插件形态.py --json                 # 机器接口（envelope schema=1，末行）
    %PY% scripts\v2\质检\客户端插件形态.py --root <目录>          # 扫指定树（故障注入：换一份故意写坏的树）
    %PY% scripts\v2\质检\客户端插件形态.py --self-test            # 只跑内置临时夹具树（证明本适配层能红也能绿）
    %PY% scripts\v2\质检\客户端插件形态.py --no-embedded-self-test # 跳过内置端到端自证（调试用）

退出码：0 PASS / 1 FAIL / 2 bad_args

## 可证伪（三条命令，改这条判据前先跑）

    # ① 现仓必须绿
    %PY% scripts\v2\质检\客户端插件形态.py
    # ② 故障注入树必须红，且点名 @local/broken-ui 与 @local/no-client-export-ui
    %PY% scripts\v2\质检\客户端插件形态.py --root <工作区>\K线看板实现_20261112\_evidence\fault-injection
    # ③ 适配层自身的端到端自证（内置临时树：坏包必红 / 好包必绿 / 0 包必红）
    %PY% scripts\v2\质检\客户端插件形态.py --self-test
"""
from __future__ import annotations

import argparse
import json
import os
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
    except Exception:  # noqa: BLE001 —— 老 Python / 非文本流：忽略即可
        pass

#: 三层路径单一来源（`scripts/v2/路径.py`）—— 本文件**不许写盘符字面量**
#: （判据 = 门禁「跨盘一致性」D1 棘轮，2026-10-30 起新增硬编码即红）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from 路径 import ROOT  # noqa: E402

COMMAND = "客户端插件形态"
#: 判据工具（**唯一口径**；本脚本只调用，不复制判据）
STATIC_TOOL = ROOT / "apps" / "dsh_chart_board" / "tools" / "check-client-plugin-shape.mjs"
DYNAMIC_TOOL = ROOT / "apps" / "dsh_chart_board" / "tools" / "verify-plugin-load.mjs"
#: 单次工具调用的上限。实测两者各 ~0.08s；这 120s 只是"挂死也别拖住门禁"的兜底。
TIMEOUT_S = 120

#: 工具输出里的三行关键结论（**解析失败也要判红**，不许把"没读到"当成"通过"）
_RE_PKG_COUNT = re.compile(r"声明 dsh\.client 的包：(\d+)\s*个")
_RE_WEB_COUNT = re.compile(r"boot graph：(\d+)\s*个本仓 web 包")
_RE_RESULT = re.compile(r"^RESULT (PASS|FAIL)\s+(\d+)/(\d+)", re.M)
_RE_SELFTEST = re.compile(r"^SELFTEST (PASS|FAILED)\s+(\d+)/(\d+)", re.M)


def _find_node(explicit: str | None) -> "tuple[str | None, str]":
    """→ `(node 路径, 失败原因)`。**找不到就给原因**，由调用方判红（不静默降级成"没跑"）。"""
    if explicit:
        if Path(explicit).is_file():
            return explicit, ""
        return None, f"--node 指定的解释器不存在：{explicit}"
    for cand in (os.environ.get("ADATA_NODE"), "node", "node.exe"):
        if not cand:
            continue
        found = shutil.which(cand)
        if found:
            return found, ""
    return None, "PATH 里找不到 node（可用 `--node <路径>` 或环境变量 ADATA_NODE 指定）"


def _node_version(node: str) -> str:
    """`node --version`（诊断用：判据口径与 Node 版本有关时，先看仪器版本）。"""
    try:
        r = subprocess.run([node, "--version"], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "（读不到版本）"
    return (r.stdout or b"").decode("utf-8", "replace").strip() or "（读不到版本）"


def _run_tool(node: str, tool: Path, root: Path, timeout: int = TIMEOUT_S) -> dict:
    """跑一个判据工具 → `{rc, text, seconds}`。起不来看作 rc=3，超时看作 rc=124（与门禁同码）。"""
    t0 = time.monotonic()
    if not tool.is_file():
        return {"rc": 3, "text": f"判据工具缺失：{tool}", "seconds": 0.0}
    try:
        proc = subprocess.run([node, str(tool), "--root", str(root)],
                              capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"rc": 124, "text": f"判据工具超时（>{timeout}s）：{tool}", "seconds": time.monotonic() - t0}
    except OSError as exc:  # noqa: BLE001 —— 起不来就是没跑成，必须判红
        return {"rc": 3, "text": f"判据工具起不来（{type(exc).__name__}: {exc}）：{tool}",
                "seconds": time.monotonic() - t0}
    text = ((proc.stdout or b"").decode("utf-8", "replace")
            + (proc.stderr or b"").decode("utf-8", "replace"))
    return {"rc": proc.returncode, "text": text, "seconds": time.monotonic() - t0}


def _judge(label: str, run: dict, *, need_selftest: bool) -> "tuple[list[str], dict]":
    """单工具的读数 → `(判红理由清单, 统计)`。**只判结论行与自检行，不重判包**（口径在工具里）。"""
    reasons: list[str] = []
    text = run["text"]
    stats: dict = {"rc": run["rc"], "seconds": round(run["seconds"], 2)}

    res = _RE_RESULT.search(text)
    stats["result"] = None
    if res:
        stats["result"] = res.group(1)
        stats["passed"], stats["total"] = int(res.group(2)), int(res.group(3))
        if res.group(1) != "PASS":
            reasons.append(f"{label}判据报 FAIL（{res.group(2)}/{res.group(3)} 个包通过，"
                           f"工具已点名失败包与形态，见上）")
    else:
        reasons.append(f"{label}输出里没有 `RESULT PASS|FAIL` 结论行 ⇒ 工具没跑完/被改坏")

    st = _RE_SELFTEST.search(text)
    stats["selftest"] = None
    if st:
        stats["selftest"] = f"{st.group(1)} {st.group(2)}/{st.group(3)}"
        if st.group(1) != "PASS":
            reasons.append(f"{label}判据自检 FAILED（{st.group(2)}/{st.group(3)}）⇒ 判据本身失灵，"
                           f"此时任何绿读数都不可信")
    elif need_selftest:
        reasons.append(f"{label}输出里没有判据自检行（`SELFTEST PASS x/y`）⇒ 判据能不能变红无法证明")

    if run["rc"] != 0 and not reasons:
        reasons.append(f"{label}退出码 rc={run['rc']}（非 0）")
    return reasons, stats


def evaluate(node: str, root: Path, *, timeout: int = TIMEOUT_S) -> dict:
    """扫一棵树的全部 `dsh.client` 包 → 一个判定结果（纯函数式：只读、无全局状态）。"""
    static = _run_tool(node, STATIC_TOOL, root, timeout)
    dynamic = _run_tool(node, DYNAMIC_TOOL, root, timeout)
    reasons, s_stats = _judge("静态", static, need_selftest=True)
    d_reasons, d_stats = _judge("动态", dynamic, need_selftest=True)
    reasons += d_reasons

    # 「0 个包」= 什么都没验 ⇒ 判红（否则 `RESULT PASS 0/0` 会静默假绿）
    pkg_count = _RE_PKG_COUNT.search(static["text"])
    if pkg_count is None:
        reasons.append("读不到「声明 dsh.client 的包：N 个」⇒ 无法证明扫描面非空")
        s_stats["packages"] = None
    else:
        s_stats["packages"] = int(pkg_count.group(1))
        if s_stats["packages"] == 0:
            reasons.append(f"扫描面里 0 个声明 `dsh.client` 的包（根目录 = {root}）⇒ 判据什么都没验到")
    web_count = _RE_WEB_COUNT.search(dynamic["text"])
    d_stats["web_packages"] = int(web_count.group(1)) if web_count else None

    return {
        "ok": not reasons,
        "reasons": reasons,
        "root": str(root),
        "static": {**s_stats, "text": static["text"]},
        "dynamic": {**d_stats, "text": dynamic["text"]},
        "seconds": round(static["seconds"] + dynamic["seconds"], 2),
    }


# ── 内置端到端自证（临时树，绝不碰仓库文件）──────────────────────────────────────
#: 事故形态：普通对象、没有 apply（就是 2026-11-12 白屏那一份）
_BROKEN_SRC = """window.__ModuleLoader__.load({
  id: '@local/fixture-broken-ui',
  factory(require) {
    void require
    return { BrokenPanel() {}, version: '1.0.0' }
  },
})
"""
#: 合法形态：工厂返回函数
_GOOD_SRC = """window.__ModuleLoader__.load({
  id: '@local/fixture-good-ui',
  factory(require) {
    void require
    return (ctx) => { void ctx }
  },
})
"""


def _write_pkg(apps: Path, dirname: str, name: str, *, source: str | None) -> None:
    """在 `<tmp>/apps/<dirname>` 下落一个最小可判据的包（package.json + 可选 client.js）。"""
    pkg_dir = apps / dirname
    (pkg_dir / "ui").mkdir(parents=True, exist_ok=True)
    meta = {"name": name, "version": "0.0.0", "private": True, "dsh": {"client": {"platform": "web"}}}
    if source is not None:
        meta["exports"] = {"./client": "./ui/client.js"}
    (pkg_dir / "package.json").write_bytes(json.dumps(meta, ensure_ascii=False).encode("utf-8"))
    if source is not None:
        (pkg_dir / "ui" / "client.js").write_bytes(source.encode("utf-8"))


def _fixture_tree(base: Path, *, with_bad: bool) -> Path:
    """造一棵夹具树；`with_bad=True` 再放两个必须判红的包（缺 apply / 没 exports["./client"]）。"""
    apps = base / "apps"
    _write_pkg(apps, "good_ui", "@local/fixture-good-ui", source=_GOOD_SRC)
    if with_bad:
        _write_pkg(apps, "broken_ui", "@local/fixture-broken-ui", source=_BROKEN_SRC)
        _write_pkg(apps, "no_client_export", "@local/fixture-no-client-export-ui", source=None)
    return base


def _embedded_self_test(node: str, timeout: int) -> "tuple[bool, list[str]]":
    """端到端自证：负例树必须红且点名两个坏包，正例树必须绿，0 包树必须红。

    为什么门禁每次都跑：工具内的内存夹具证明的是**判据函数**能变红；这一层证明的是
    **接线**（路径、参数、结论行解析、0 包守卫）能变红 —— 接线断掉时工具侧自检仍然全绿。
    """
    lines: list[str] = []
    ok = True
    base: Path | None = None
    try:
        base = Path(tempfile.mkdtemp(prefix="_cp_shape_selftest_"))
        # ① 负例树：两个坏包必须被点名（缺 apply 的那份要复述宿主的同源报错语义）
        red = evaluate(node, _fixture_tree(base / "red", with_bad=True), timeout=timeout)
        bad_names = ("@local/fixture-broken-ui", "@local/fixture-no-client-export-ui")
        named = [n for n in bad_names if n in red["static"]["text"] and n in red["dynamic"]["text"]]
        red_ok = (not red["ok"]) and red["static"]["rc"] == 1 and red["dynamic"]["rc"] == 1 and len(named) == 2
        lines.append(f"负例树（缺 apply + 缺 exports[./client]）："
                     f"{'判红并点名 2/2 ✓' if red_ok else f'判据失效 ✗（ok={red["ok"]}, '
                     f'静态 rc={red["static"]["rc"]}, 动态 rc={red["dynamic"]["rc"]}, 点名 {len(named)}/2）'}")
        ok = ok and red_ok
        # ② 正例树：只有合法包 ⇒ 必须绿（否则判据恒红 = 仪器坏了）
        green = evaluate(node, _fixture_tree(base / "green", with_bad=False), timeout=timeout)
        green_ok = green["ok"] and green["static"]["rc"] == 0 and green["dynamic"]["rc"] == 0
        lines.append(f"正例树（只有 function 形态的包）：{'判绿 ✓' if green_ok else '判据恒红 ✗'}")
        ok = ok and green_ok
        # ③ 0 包树 ⇒ 必须红（防「RESULT PASS 0/0」静默假绿）
        empty = base / "empty"
        (empty / "apps").mkdir(parents=True, exist_ok=True)
        zero = evaluate(node, empty, timeout=timeout)
        zero_ok = (not zero["ok"]) and any("0 个声明" in reason for reason in zero["reasons"])
        lines.append(f"0 包树（空扫描面）：{'判红 ✓' if zero_ok else '被判绿 ✗（静默假绿回归）'}")
        ok = ok and zero_ok
    except OSError as exc:  # noqa: BLE001 —— 临时目录不可写：说清"这层没跑成"，不当绿也不当红
        lines.append(f"端到端自证没跑成（临时目录不可写：{type(exc).__name__}: {exc}）"
                     f"—— 判据函数本身仍由工具内夹具自证")
    finally:
        if base is not None:
            shutil.rmtree(base, ignore_errors=True)
    return ok, lines


# ── 输出 ──────────────────────────────────────────────────────────────────────
def _print_block(title: str, text: str) -> None:
    print(f"── {title} " + "─" * max(8, 78 - len(title) - 4))
    for line in text.rstrip("\n").splitlines():
        print(line)
    print()


def _report(result: dict, node: str, version: str, elapsed: float, self_lines: list[str],
            self_ok: bool) -> None:
    """人读视图（门禁日志就靠它归因：包名/文件/形态/同源报错语义全在工具原文里）。"""
    print(f"判据源：apps\\dsh_chart_board\\tools\\check-client-plugin-shape.mjs（静态·逐包隔离）"
          f" + verify-plugin-load.mjs（动态·真实 boot graph）")
    print(f"仓库根：{result['root']}｜node {version}（{node}）")
    print()
    _print_block("静态 check-client-plugin-shape.mjs", result["static"]["text"])
    _print_block("动态 verify-plugin-load.mjs", result["dynamic"]["text"])
    for i, line in enumerate(self_lines):
        print(f"{'端到端自证：' if i == 0 else '            '}{line}")
    print()
    verdict = "PASS" if result["ok"] else "FAIL"
    stat, dyn = result["static"], result["dynamic"]
    print(f"结论 {verdict}｜包 {stat.get('packages')}/web {dyn.get('web_packages')}"
          f"｜静态 {stat.get('passed')}/{stat.get('total')} · 动态 {dyn.get('passed')}/{dyn.get('total')}"
          f"｜自检 静态 {stat.get('selftest')} · 动态 {dyn.get('selftest')}"
          f"｜耗时 {elapsed:.2f}s")
    if not result["ok"]:
        for reason in result["reasons"]:
            print(f"  · {reason}")
        print("处置：给 client.js 的 factory 补 `apply() {}`，或让它 `return (ctx) => {...}`；"
              "见 apps\\dsh_chart_board\\README.md「故障速查」")
    if not self_ok:
        print("注意：端到端自证有一项不符（见上）—— 此时本域的绿读数不可信，先修判据再判数据")


def _envelope(result: dict, node: str, version: str, elapsed: float, self_ok: bool) -> dict:
    stat, dyn = result["static"], result["dynamic"]
    return {
        "schema": 1,
        "ok": result["ok"],
        "command": COMMAND,
        "data": {
            "verdict": "PASS" if result["ok"] else "FAIL",
            "root": result["root"],
            "node": {"path": node, "version": version},
            "packages": {"declared": stat.get("packages"), "web": dyn.get("web_packages")},
            "static": {k: stat.get(k) for k in ("rc", "result", "passed", "total", "selftest", "seconds")},
            "dynamic": {k: dyn.get(k) for k in ("rc", "result", "passed", "total", "selftest", "seconds")},
            "embedded_self_test": {"ok": self_ok},
            "reasons": result["reasons"],
            "seconds": round(elapsed, 2),
        },
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(
        description="门禁域：apps 下每个声明 dsh.client 的包，导出形态能不能被 Cordis 挂上"
                    "（2026-11-12 仪表台白屏事故的防复发判据）")
    ap.add_argument("--root", default=None, help="要扫描的树根（默认 = 本仓根；故障注入时指到别的树）")
    ap.add_argument("--node", default=None, help="node 解释器路径（默认取 ADATA_NODE 或 PATH 里的 node）")
    ap.add_argument("--json", action="store_true", help="机器接口：末行输出 envelope（schema=1）")
    ap.add_argument("--self-test", action="store_true", help="只跑内置临时夹具树（负例必红/正例必绿/0 包必红）")
    ap.add_argument("--no-embedded-self-test", action="store_true",
                    help="跳过内置端到端自证（仅调试用；门禁正常调用不带它）")
    ap.add_argument("--timeout", type=int, default=TIMEOUT_S, help=f"单工具超时秒数（默认 {TIMEOUT_S}）")
    args = ap.parse_args(argv)

    node, why = _find_node(args.node)
    if node is None:
        print(f"结论 FAIL｜Node 不可用：{why}")
        print("处置：装 Node 或指定 `--node`/`ADATA_NODE`。本域 fail-closed —— "
              "判据没跑成不许当绿（DSH 宿主本身也要求 Node，缺它的环境里仪表台起不来）")
        if args.json:
            print(json.dumps({"schema": 1, "ok": False, "command": COMMAND,
                              "data": {"verdict": "FAIL", "reasons": [f"Node 不可用：{why}"]}},
                             ensure_ascii=False))
        return 1

    version = _node_version(node)
    root = ROOT if args.root is None else Path(args.root).resolve()
    if not root.is_dir():
        print(f"用法错误：--root 不是目录：{root}")
        return 2

    if args.self_test:
        ok, lines = _embedded_self_test(node, args.timeout)
        print(f"端到端自证（内置临时夹具树，node {version}）")
        for line in lines:
            print(f"  · {line}")
        print(f"结论 {'PASS' if ok else 'FAIL'}｜端到端自证 {'全项符合' if ok else '不符（判据接线坏了）'}")
        if args.json:
            print(json.dumps({"schema": 1, "ok": ok, "command": COMMAND,
                              "data": {"verdict": "PASS" if ok else "FAIL", "self_test": lines}},
                             ensure_ascii=False))
        return 0 if ok else 1

    t0 = time.monotonic()
    result = evaluate(node, root, timeout=args.timeout)
    self_ok, self_lines = (True, ["（已按 --no-embedded-self-test 跳过）"]) if args.no_embedded_self_test \
        else _embedded_self_test(node, args.timeout)
    elapsed = time.monotonic() - t0

    _report(result, node, version, elapsed, self_lines, self_ok)
    if args.json:
        print(json.dumps(_envelope(result, node, version, elapsed, self_ok), ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
