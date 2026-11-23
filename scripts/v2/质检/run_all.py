"""v2 质检汇总:顺序执行 T1~T10,汇总 PASS/WARN/FAIL/SKIP
用法:
    E:/A-data/.venv/Scripts/python.exe run_all.py [--only T5,T6] [--no-archive]
    --only 按模块号逗号分隔跑子集(门禁用:日更各步后只跑对应 T 检查,FAIL 退出码 1 阻断)
    --no-archive 不归档 _state\质检(高频门禁避免刷屏)
结果打印 + 归档到 _state\质检\run_all_<时间戳>.txt
任一 FAIL 时退出码 1。
"""
import io
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path

import sys as _sys_w

_sys_w.path.insert(0, str(Path(__file__).resolve().parents[1]))
from 宽度 import ljust as _wljust, rjust as _wrjust  # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）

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
import t9_口径回归 as t9
import t10_统计异常 as t10

# --only 的合法模块号（与下方执行表同源；2026-10-01 加入校验，见 main 内注释）
MODULE_IDS = ["T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9", "T10"]


def main():
    t0 = time.time()
    partial = pullers_running() > 0
    results = []

    # --only T5,T6 门禁子集;--no-archive 高频门禁不归档
    only, no_archive = set(), False
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] in ("-h", "--help"):
            out(__doc__ or "用法: run_all.py [--only T5,T6] [--no-archive]")
            return 0
        if args[i] == "--only":
            i += 1
            if i >= len(args):
                out("bad_args: --only 缺少模块号(如 --only T5,T6)")
                return 2
            only = {x.strip().upper() for x in args[i].split(",") if x.strip()}
            # 2026-10-01（全项目 review 修复）：原先未知模块号（如 --only T99 / 打错成 T1O）
            # 会让所有模块被 continue 跳过 → 汇总 0 项、返回成功 —— 门禁静默放行，
            # 与"打错就少跑检查"的后果完全不对称。现 fail fast（bad_args）。
            unknown = sorted(only - set(MODULE_IDS))
            if unknown:
                out(f"bad_args: --only 未知模块号 {','.join(unknown)}"
                    f"（可选 {'/'.join(MODULE_IDS)}）")
                return 2
        elif args[i] == "--no-archive":
            no_archive = True
        else:
            out(f"bad_args: run_all 未知参数 {args[i]}")
            return 2
        i += 1

    for name, fn in [
        ("T1 结构完整性", lambda: t1.main()),
        ("T2 全量对账", lambda: t2.main()),
        ("T3 数据质量抽查", lambda: t3.main()),
        ("T4 因子表", lambda: t4.main(allow_partial=partial)),
        ("T5 业务层", lambda: t5.main()),
        ("T6 指标库", lambda: t6.main(allow_partial=partial)),
        ("T7 指数库", lambda: t7.main()),
        ("T8 缺口归因", lambda: t8._run_all_entry()),
        ("T9 口径回归", lambda: t9.main()),
        ("T10 统计异常", lambda: t10.main()),
    ]:
        if only and name.split()[0] not in only:
            continue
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

    if only and not results:
        out(f"bad_args: --only {','.join(sorted(only))} 未命中任何模块(T1~T8)")
        return 2

    dt = time.time() - t0
    out("")
    out(f"{_wljust('模块', 12)}{_wljust('结论', 8)}备注")
    out("-" * 60)
    for name, verdict, notes in results:
        out(f"{name:<12}{verdict:<8}{'; '.join(notes)[:60]}")
    out("-" * 60)
    hard = [r for r in results if r[1] in ("FAIL", "ERROR")]
    overall = "FAIL" if hard else ("WARN" if any(r[1] == "WARN" for r in results) else "PASS")
    out(f"总体: {overall}   耗时 {dt:.0f}s"
        + (f"   (拉取进行中,因子覆盖按 WARN 处理)" if partial else ""))

    if not no_archive:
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
