# -*- coding: utf-8 -*-
r"""生成 `.agents/docs/门禁域清单与演进.md` 的「当前域清单」（机械生成，**别手改那张表**）

## 为什么需要它
门禁域名清单**会随每次新增域变化**。手抄必漂移 —— 实证：`AGENTS.md` 里那串「第 N 域 = …」
一路漂到写「42 域」而真值是 **47**（2026-10-18 实测）。所以：
**域名/命令/说明只从 `门禁.py::GATES` 读**（ast 字面量解析，不 import，避免副作用与 import 开销）。

## 判据联动
`scripts\v2\质检\必驻层体检.py` 的 **A5**：GATES 里每个域名必须出现在本文件，
否则判红 ⇒ **新增域却忘了更新本文档，会当场变红**，不用靠记性。

## 用法
    python scripts\v2\质检\门禁域清单生成.py            # 写回
    python scripts\v2\质检\门禁域清单生成.py --check    # 只比对不写（不一致 ⇒ rc=1）
退出码：0 ok / 1 `--check` 不一致 / 2 bad_args
"""
from __future__ import annotations

import argparse
import ast
import re
import io
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
GATE_SRC = ROOT / "scripts" / "v2" / "质检" / "门禁.py"
OUT = ROOT / ".agents" / "docs" / "门禁域清单与演进.md"
MARK = "<!-- AGENTS-DOWNMIG"

HEADER = """# 门禁域清单与逐域演进（A-data）

> **这是什么**：`scripts\\v2\\质检\\门禁.py::GATES` 里每个域「叫什么 / 跑哪条判据 / 抓哪类缺陷」
> 的**唯一台账**，外加逐域演进史（为什么新增、当时抓到了什么）。
> 必驻层 `AGENTS.md` 只留一句「门禁一条命令、任一域硬失败即整体 rc=1」，清单与历史都在这里
> —— 那是 2026-10-18 瘦身时的决定性理由：**这份清单会随每次新增域变化，它不该占必驻层预算**
> （实测必驻层因此漂到「42 域」而真值是 47）。
>
> **判据**：`门禁.py --full --yes`（每一域自己；2026-11-03 起**无旗标不再跑全量**）；
> `门禁可信度.py`（元判据 G1~G5）；
> `必驻层体检.py` 的 **A5**（下面「当前域清单」必须覆盖 GATES 全部域名，新增域忘了登记 ⇒ 判红）。
>
> ⚠️ **域序号会漂移**：历史叙述里的「第 N 域」只代表当时的顺序，**当前域数以门禁输出
> 「覆盖：N 个域」为准**（本表机械生成，带生成日期）。
>
> 生成方式（**正式资产**，因为每次加域都要重跑）：
> `%PY% scripts\\v2\\质检\\门禁域清单生成.py`（`--check` 只比对不写，不一致 rc=1）。
"""


def _resolve(node: ast.AST, root: str = r"E:\A-data") -> str:
    """把 GATES 里的表达式还原成字符串（Constant / Name ROOT / str(...) / a / b 拼接）。"""
    if isinstance(node, ast.Constant):
        return str(node.value)
    if isinstance(node, ast.Name):
        return root if node.id == "ROOT" else f"<{node.id}>"
    if isinstance(node, ast.Call):                      # str(ROOT / "scripts" / ...)
        return _resolve(node.args[0], root) if node.args else ""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left, right = _resolve(node.left, root), _resolve(node.right, root)
        if left and right:
            return str(Path(left) / right)
        return right
    return ""


def load_gates() -> list[tuple[str, list[str], bool, str]]:
    tree = ast.parse(GATE_SRC.read_text(encoding="utf-8"))
    rows: list[tuple[str, list[str], bool, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "GATES":
            for el in node.value.elts:
                name = _resolve(el.elts[0])
                argv = [_resolve(c) for c in el.elts[1].elts]
                desc = _resolve(el.elts[3])
                fast = _resolve(el.elts[4]) == "True"
                pretty = []
                for a in argv:
                    try:
                        pretty.append(str(Path(a).relative_to(ROOT)).replace("\\", "/"))
                    except ValueError:
                        pretty.append(a)
                rows.append((name, pretty, fast, desc))
    return rows


def build(rows: list[tuple[str, list[str], bool, str]], today: str) -> str:
    n_fast = sum(1 for r in rows if r[2])
    lines = [HEADER, "", "## 1. 当前域清单（机械生成，覆盖全部 GATES）", "",
             f"> 共 **{len(rows)} 个域**，其中 **--fast 档 {n_fast} 个**（{today} 生成；"
             f"以 `%PY% scripts\\v2\\质检\\门禁.py --full --yes` 的输出为准）。", "",
             "| # | 域 | 判据脚本 / 参数 | 快档 | 说明 |", "|:--|:--|:--|:--|:--|"]
    for i, (name, argv, fast, desc) in enumerate(rows, 1):
        cmd = " ".join(f"`{a}`" for a in argv)
        lines.append(f"| {i} | **{name}** | {cmd} | {'✓' if fast else '—'} | {desc} |")
    lines += ["", "> 说明列来自 `门禁.py::GATES` 的字面量（不许在此手改语义；改口径先改 GATES 与判据脚本）。", ""]
    return "\n".join(lines)


def tail_of(path: Path) -> str:
    """保留文件里已有的「逐域演进」段（下沉原文），不许被生成覆盖。"""
    if not path.is_file():
        return ""
    old = path.read_text(encoding="utf-8")
    i = old.find(MARK)
    return old[i:] if i >= 0 else ""


def main() -> int:
    ap = argparse.ArgumentParser(description="生成门禁域清单（表来自 GATES，演进段保留）")
    ap.add_argument("--check", action="store_true", help="只比对不写；不一致 rc=1")
    a = ap.parse_args()

    rows = load_gates()
    if not rows:
        print("✗ 无法从 门禁.py 解析 GATES（解析出 0 个域）")
        return 1
    from datetime import date
    head = build(rows, date.today().isoformat())
    tail = tail_of(OUT)
    new = head + ("\n" + tail if tail else "")

    def _undated(t: str) -> str:
        """把「（YYYY-MM-DD 生成…」这段日期抹平 —— 否则 `--check` 只在生成当天通过（永远判红）。"""
        return re.sub(r"（\d{4}-\d{2}-\d{2} 生成", "（<日期> 生成", t)

    if a.check:
        cur = OUT.read_text(encoding="utf-8") if OUT.is_file() else ""
        if _undated(cur) != _undated(new):
            print("✗ 门禁域清单与 GATES 不一致 ⇒ 跑 `%PY% scripts\\v2\\质检\\门禁域清单生成.py` 重新生成")
            return 1
        print(f"✓ 门禁域清单与 GATES 一致（{len(rows)} 域）")
        return 0

    OUT.write_text(new, encoding="utf-8", newline="\n")
    print(f"写入 {OUT.relative_to(ROOT)}：{len(rows)} 域 / 快档 {sum(1 for r in rows if r[2])}；"
          f"保留演进段 {len(tail)} 字")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
