# -*- coding: utf-8 -*-
"""默认入口判据（老板 2026-11-27：「默认入口设定为 rdagent 骨架那一块，其他的资产保留，但优先级降低并要有明确注释」）。

## 为什么需要这条回归

默认入口不是文档里的口号 —— 它由三处**可静默反转**的东西决定，任何一处漂移都会让
下一次挖掘跑错后端且**读数照样绿**：

- `cli.py` 的 argparse 缺省（`--engine`）一旦回到 `narrow`，所有 `native-run` 都走窄循环；
- `cmd_native_run` 里的兜底缺省（`getattr(a, "engine", …)`）是第二道口子；
- **旗标透传**：2026-11-27 之前 rd 分支只转 6 个旗标，`--rank-l1/--objective/--payoff-min/…`
  全不转发 ⇒ 双入口能力面分叉，只能直调 `rd_loop.py` 才能用上赔率口径。

## 判据（每条都能变红）

- **E1** `--engine` 的 argparse 缺省 == `rd`
- **E2** `cmd_native_run` 兜底缺省 == `rd`（AST 查 `getattr(a, "engine", "rd")`）
- **E3** `rd_loop.py` 的全部旗标 ⊆ `cli.py native-run` 转发的旗标（缺一个即红）
- **E3b** 同一批旗标也 ⊆ `cli.py native-run` 定义的旗标（否则 argparse 先报错）
- **E4** 次级入口保留「非默认入口」标注（`narrow_loop.py` / `native_driver.py`）
- **E5** `narrow|rd|serve|legacy` 四个 choices 都在（"其他资产保留"不许悄悄删）

## 跑法

    E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_rd_default_entry.py

退出码 0 = 全绿，1 = 有 FAIL。判据 = 门禁「研究工场域」F20。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

APP = Path(__file__).resolve().parents[1]
CLI = APP / "cli.py"
RD = APP / "rd_loop.py"
NARROW = APP / "narrow_loop.py"
DRIVER = APP / "native_driver.py"

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {detail}")


def _tree(p: Path) -> ast.Module:
    return ast.parse(p.read_text(encoding="utf-8"))


def _add_argument_flags(tree: ast.Module, func_name: str | None = None) -> dict[str, ast.Call]:
    """收集 `x.add_argument("--flag", …)` → {flag: Call}。func_name 给定时只扫该函数体。"""
    out: dict[str, ast.Call] = {}
    scopes = [tree]
    if func_name:
        scopes = [n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == func_name]
    for scope in scopes:
        for n in ast.walk(scope):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "add_argument"):
                continue
            # 同一 add_argument 可以有多个旗标（如 "--seed-file", "--seed"），全部收进来
            for a0 in n.args:
                v = _const(a0)
                if isinstance(v, str) and v.startswith("--"):
                    out.setdefault(v, n)
    return out


def _kw(call: ast.Call, name: str):
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


def _const(node):
    return node.value if isinstance(node, ast.Constant) else None


def main() -> int:
    print("=== 默认入口判据（rd 为 P0） ===")
    cli_tree = _tree(CLI)
    rd_flags = _add_argument_flags(_tree(RD))

    # ---- E1：argparse 缺省 ----
    cli_flags = _add_argument_flags(cli_tree, "build_parser")
    if not cli_flags:                      # 兜底：函数名变了就全模块扫
        cli_flags = _add_argument_flags(cli_tree)
    eng = cli_flags.get("--engine")
    dflt = _const(_kw(eng, "default")) if eng is not None else None
    ok("E1 `--engine` 缺省 == rd", dflt == "rd", f"实得 {dflt!r}")

    # ---- E5：choices 仍保留四后端 ----
    ch = _kw(eng, "choices") if eng is not None else None
    choices = tuple(_const(e) for e in getattr(ch, "elts", [])) if ch is not None else ()
    ok("E5 choices 仍是 narrow|rd|serve|legacy",
       set(choices) == {"narrow", "rd", "serve", "legacy"}, f"实得 {choices!r}")

    # ---- E2：cmd_native_run 兜底缺省 ----
    fb = None
    for n in ast.walk(cli_tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "getattr" \
                and len(n.args) >= 3 and _const(n.args[1]) == "engine":
            fb = _const(n.args[2])
    ok("E2 `cmd_native_run` 兜底缺省 == rd", fb == "rd", f"实得 {fb!r}")

    # ---- E3 / E3b：旗标透传 ----
    fwd: set[str] = set()
    for n in ast.walk(cli_tree):
        if isinstance(n, ast.FunctionDef) and n.name == "cmd_native_run":
            fwd = {x.value for x in ast.walk(n)
                   if isinstance(x, ast.Constant) and isinstance(x.value, str)
                   and x.value.startswith("--")}
    missing_fwd = sorted(set(rd_flags) - fwd)
    ok("E3 rd 的全部旗标都被 cli 转发", not missing_fwd,
       f"未转发={missing_fwd}（rd 共 {len(rd_flags)} 个）")
    missing_def = sorted(set(rd_flags) - set(cli_flags))
    ok("E3b 同一批旗标也在 cli 的 argparse 里定义", not missing_def,
       f"未定义={missing_def}")

    # ---- E4：次级入口标注仍在 ----
    for p, want in ((NARROW, "非默认入口"), (DRIVER, "非默认入口")):
        head = p.read_text(encoding="utf-8")[:1500]
        ok(f"E4 {p.name} 保留「{want}」标注", want in head)

    # ---- E6：缺省面板随引擎走（rd=liq20 流动性闸门池；其余=旧 92 只）----
    cli_src = CLI.read_text(encoding="utf-8")
    ok("E6 cli 定义 liq20 面板常量", "PANEL_LIQ20 = WORK" in cli_src
       and '"_panel_4h_liq20"' in cli_src, "")
    ok("E6 rd 缺省面板 = liq20，其余后端 = 旧 92 只（两套样本集合不可混）",
       '_def_panel = PANEL_LIQ20 if engine == "rd" else PANEL_4H_DEFAULT' in cli_src,
       "缺 `_def_panel = PANEL_LIQ20 if engine == 'rd' ...` 这一行")
    ok("E6 终验优先用 run 记录的面板（换错面板会被读成策略退化）",
       'Path(_rec) if _rec else PANEL_4H_DEFAULT' in cli_src, "")
    ok("E6 panel 取自 _def_panel（cmd_native_run 内没有第二条写死旧面板的赋值）",
       'panel = Path(a.panel) if getattr(a, "panel", None) else _def_panel' in cli_src
       and cli_src.count("PANEL_LIQ20") == 2, f"PANEL_LIQ20 出现 {cli_src.count('PANEL_LIQ20')} 次")

    print(f"\n=== PASS={PASS} FAIL={FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
