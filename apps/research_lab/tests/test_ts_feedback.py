# -*- coding: utf-8 -*-
"""时序栈「反馈环 + 重复检测」回归（2026-12-04）。

## 为什么需要这条回归

第一轮（`ts-20261204-000223`）实测 **R1 与 R2 的 factor 文件 sha256 完全相同**：
原反馈只回灌 metrics、不带机制名与源码，而每轮都是全新 agent ⇒ 它把上一轮代码原样再交一次。
修复三条：反馈带上轮**机制/假设/源码/sha**、带上**已探索清单**、加**硬约束「必须换机制」**，
并在 driver 侧做 sha 重复检测（重复 ⇒ 重试一次，仍重复 ⇒ 停）。

本文件只测**纯函数**（不调 OpenCode、不读面板），判据都能变红：

- T1 第 2 轮反馈含上轮源码 + 机制名 + 假设 + sha
- T2 反馈含硬约束「必须换经济机制」
- T3 重复检测：同 sha 命中历史轮号；不同 sha 返回 None
- T4 重复重试提示点名「与 rN 字节相同」
- T5 `MECHANISM`/`HYPOTHESIS` 解析（缺失回落 docstring / 未声明）
- T6 模板渲染带反馈段与「必填元数据」要求
- T7 源码摘要超限被截断且长度信息正确

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_ts_feedback.py`
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TS = HERE.parent / "ts"
sys.path.insert(0, str(TS))
sys.path.insert(0, str(HERE.parent))

import ts_native_driver as D  # noqa: E402

FAILS: list[str] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not cond:
        FAILS.append(name)


SRC = '''# -*- coding: utf-8 -*-
MECHANISM = "neg_funding_carry"
HYPOTHESIS = "空高资金费率的标的能收租"


def calculate_factor(panel):
    return -(panel["$fund"] * 100).clip(-1, 1)
'''


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "factor_r1.py"
        p.write_text(SRC, encoding="utf-8")
        sha = D._sha256_file(p)
        mech = D._meta_of(p, "MECHANISM")
        hyp = D._meta_of(p, "HYPOTHESIS")

        # T5 元数据解析
        chk("T5 MECHANISM 解析", mech == "neg_funding_carry", mech)
        chk("T5 HYPOTHESIS 解析", hyp.startswith("空高资金费率"), hyp)
        p2 = Path(td) / "factor_x.py"
        p2.write_text('''"""docstring 首行当机制名"""\n\ndef calculate_factor(panel):\n    return panel["$close"]\n''',
                      encoding="utf-8")
        chk("T5 MECHANISM 缺失回落 docstring 首行", D._meta_of(p2, "MECHANISM") == "docstring 首行当机制名")
        p3 = Path(td) / "factor_y.py"
        p3.write_text("x = 1\n", encoding="utf-8")
        chk("T5 都没有 ⇒ (未声明)", D._meta_of(p3, "MECHANISM") == "(未声明)")

        # T3 重复检测
        seen = {sha: 1}
        chk("T3 同 sha ⇒ 命中 r1", D._is_duplicate(sha, seen) == 1)
        chk("T3 不同 sha ⇒ None", D._is_duplicate("0" * 64, seen) is None)

        # T1/T2 第 2 轮反馈
        prev = {"round": 1, "sha": sha, "mechanism": mech, "hypothesis": hyp,
                "path": str(p), "metrics": {"TS_ann": 0.126012, "TS_pass_seg": 3}}
        fb = D._feedback_block(2, prev, [prev])
        chk("T1 反馈含上轮源码", "def calculate_factor(panel):" in fb)
        chk("T1 反馈含机制名", "neg_funding_carry" in fb)
        chk("T1 反馈含假设", "空高资金费率" in fb)
        chk("T1 反馈含上轮 sha", sha in fb)
        chk("T1 反馈含上轮读数", "0.126012" in fb)
        chk("T2 反馈含「必须换经济机制」", "必须换经济机制" in fb)
        chk("T2 反馈含近似判据（只改常数不算换）", "只改常数" in fb)
        chk("T2 反馈含已探索清单", "已探索机制" in fb and "r1:" in fb)

        # T4 重复重试提示
        fb_dup = D._feedback_block(2, prev, [prev], dup_of=1, dup_sha=sha)
        chk("T4 重复提示点名 r1", "与 r1" in fb_dup and sha[:16] in fb_dup)

        # 首轮反馈
        fb1 = D._feedback_block(1, None, [])
        chk("首轮反馈含硬约束但不含上轮源码", "必须换经济机制" in fb1 and "def calculate_factor" not in fb1)

        # T6 模板渲染
        tmpl = D._fill_tmpl(2, "$close $high", 2, fb)
        chk("T6 模板渲染含反馈段", "必须换经济机制" in tmpl and "neg_funding_carry" in tmpl)
        chk("T6 模板含必填元数据要求", "MECHANISM" in tmpl and "HYPOTHESIS" in tmpl)
        chk("T6 占位符已全部替换", "@@" not in tmpl, str([s for s in tmpl.split() if "@@" in s][:3]))

        # T7 截断（判据用「字符数」，不用字节数 —— Windows 文本模式写盘会把 \n 翻成 \r\n）
        big = Path(td) / "factor_big.py"
        big.write_text("x = 1\n" * 3000, encoding="utf-8")
        exc, total = D._source_excerpt(big, limit=1000)
        chk("T7 超限截断 + 长度信息",
            len(exc) < total and "已截断" in exc and total == len(big.read_text(encoding="utf-8")))

    print(f"RESULT: {'ALL PASS' if not FAILS else 'FAILED'}  ({len(FAILS)} 失败)")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
