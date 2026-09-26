"""v2 质检汇总:顺序执行 T1~T6,汇总 PASS/WARN/FAIL/SKIP
用法:
    F:/A-data/.venv/Scripts/python.exe run_all.py
结果打印 + 归档到 _state\质检\run_all_<时间戳>.txt
任一 FAIL 时退出码 1。
"""
import io
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path

from _common import RESULT_DIR, pullers_running, out

# Windows 控制台/管道常为 GBK 代码页:模块输出含 ✓ 等符号时 stdout 会 UnicodeEncodeError
# (2026-09-22 实测: T5 正常输出 "一致 ✓" → run_all 汇总打印时崩)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

import t1_结构完整性 as t1
import t2_全量对账 as t2
import t3_数据质量抽查 as t3
import t4_因子表 as t4
import t5_业务层 as t5
import t6_指标库 as t6
import t7_指数 as t7
import 缺口归因 as t8


def main():
    t0 = time.time()
    partial = pullers_running() > 0
    results = []

    for name, fn in [
        ("T1 结构完整性", lambda: t1.main()),
        ("T2 全量对账", lambda: t2.main()),
        ("T3 数据质量抽查", lambda: t3.main()),
        ("T4 因子表", lambda: t4.main(allow_partial=partial)),
        ("T5 业务层", lambda: t5.main()),
        ("T6 指标库", lambda: t6.main(allow_partial=partial)),
        ("T7 指数库", lambda: t7.main()),
        ("T8 缺口归因", lambda: t8._run_all_entry()),
    ]:
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                verdict, notes = fn()
        except Exception as e:
            verdict, notes = "ERROR", [f"{type(e).__name__}: {e}"]
        results.append((name, verdict, notes or []))
        detail = buf.getvalue().rstrip()
        print(detail)
        print("-" * 72, flush=True)

    dt = time.time() - t0
    out("")
    out(f"{'模块':<12}{'结论':<8}备注")
    out("-" * 60)
    for name, verdict, notes in results:
        out(f"{name:<12}{verdict:<8}{'; '.join(notes)[:60]}")
    out("-" * 60)
    hard = [r for r in results if r[1] in ("FAIL", "ERROR")]
    overall = "FAIL" if hard else ("WARN" if any(r[1] == "WARN" for r in results) else "PASS")
    out(f"总体: {overall}   耗时 {dt:.0f}s"
        + (f"   (拉取进行中,因子覆盖按 WARN 处理)" if partial else ""))

    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M")
    fp = RESULT_DIR / f"run_all_{stamp}.txt"
    with open(fp, "w", encoding="utf-8") as f:
        f.write(f"v2 质检 run_all  {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"总体: {overall}\n\n")
        for name, verdict, notes in results:
            f.write(f"[{verdict}] {name}\n")
            for n in notes:
                f.write(f"    - {n}\n")
    out(f"已归档: {fp}")
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
