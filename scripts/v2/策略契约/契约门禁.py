# -*- coding: utf-8 -*-
r"""策略契约的**门禁载体**（2026-10-21 审查 D1 修复）。

为什么需要它
------------
`契约校验.py`（OrderIntent / Fill / AccountSnapshot 三凭证的语义校验）与
`决策转订单.py`（decisions_final → OrderIntent 的等价映射 + 往返对拍）此前是**孤岛**：
- 门禁全文 grep `契约校验|策略契约|schemas.json|OrderIntent` = **0 命中**；
- 唯一动态面是「CLI 契约」F5 只跑 `--help`（能抓 import/argparse 崩，**抓不到语义**）；
- `决策转订单.py` **没有任何消费方**（tests / crates / 编排 / 工作区脚本全 0 命中）。
⇒ 「契约能不能红」只靠人手动跑，一旦规则空转（D5）或自证式期望值（D6），没人会发现。

本脚本做的事（两段，任一段红即 rc=1）
------------------------------------
① **正负例自检**（`契约校验.py --self-test`）：42 条 —— 含 D5 的值域钉子
   （qty 小数 / notional<0 / gross<0 / fee<0 / equity<0 / cash<0 / 空仓时 equity≠cash /
   持仓 qty 非整数）与 D6 的 **sizing 四字段全空**正例。
② **等价映射抽样**（`决策转订单.py --sweep <报告区> --per-strategy-latest 1 --limit N`）：
   对真实 `decisions_final.parquet` 做 P1 映射 + 契约校验。`--limit` 缺省 6（实测 ~2s），
   `--full` 全量（实测 29 文件 / 394 万行 / ~42s，不进 `--fast` 门禁）。

用法
----
    python scripts\v2\策略契约\契约门禁.py            # 门禁档（自检 + 抽样）
    python scripts\v2\策略契约\契约门禁.py --full      # 全量档（全报告区扫一遍）
    python scripts\v2\策略契约\契约门禁.py --json      # 机器接口
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

# 🔴 GBK 控制台下打印中文/符号会 UnicodeEncodeError 崩在**打印**上（已知陷阱），入口统一转 utf-8
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]                      # E:\A-data
PY = sys.executable
REPORT_ROOT = ROOT / "报告" / "回测"
#: 认得的旗标（未知旗标 fail-fast —— CLI 契约 F6；`--help` 走静态帮助路径 F2）
KNOWN_FLAGS = ("--full", "--json", "--help")

_USAGE = """契约门禁 —— 策略契约的门禁载体（门禁「策略契约」域）

用法：
  python scripts\\v2\\策略契约\\契约门禁.py            门禁档：契约自检 + 产物抽样（前 6 文件，~2s）
  python scripts\\v2\\策略契约\\契约门禁.py --full     全量档：扫遍 报告\\回测 的 decisions_final（~42s）
  python scripts\\v2\\策略契约\\契约门禁.py --json     机器接口（envelope schema=1）
"""


def _guard(argv: list[str]) -> int | None:
    """静态旗标守卫：`--help` 打印用法 rc=0；未知旗标 rc=2（与 CLI 规范 §6 F2/F6 同口径）。"""
    if "--help" in argv or "-h" in argv:
        print(_USAGE)
        return 0
    bad = [a for a in argv if a.startswith("-") and a not in KNOWN_FLAGS]
    if bad:
        print(f"bad_args: 未知旗标 {bad}（--help 看用法）", file=sys.stderr)
        return 2
    return None


def _run(argv: list[str], timeout: int = 900) -> tuple[int, str]:
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main(argv: list[str]) -> int:
    _g = _guard(argv)
    if _g is not None:
        return _g
    full = "--full" in argv
    as_json = "--json" in argv
    limit = 6 if not full else 0

    # ---------- ① 契约自检 ----------
    rc1, out1 = _run([PY, str(HERE / "契约校验.py"), "--self-test"])
    tail1 = [ln.strip() for ln in out1.splitlines() if ln.strip()][-1:] or ["（无输出）"]

    # ---------- ② decisions → OrderIntent 抽样 ----------
    sweep_argv = [PY, str(HERE / "决策转订单.py"), "--sweep", str(REPORT_ROOT),
                  "--per-strategy-latest", "1", "--json"]
    if limit:
        sweep_argv += ["--limit", str(limit)]
    rc2, out2 = _run(sweep_argv)
    sweep = {}
    for ln in out2.splitlines():
        ln = ln.strip()
        if ln.startswith("{"):
            try:
                sweep = json.loads(ln)
                break
            except ValueError:
                continue
    if not sweep:
        rc2 = rc2 or 1

    files = int(sweep.get("files") or 0)
    failed = int(sweep.get("failed") or 0)
    rows = int(sweep.get("rows") or 0)
    # 抽到 0 个文件 ⇒ **不许当通过**（判不了 ≠ 过关；与"缺依赖⇒rc=0"同族）
    empty = files == 0
    ok = (rc1 == 0) and (rc2 == 0) and failed == 0 and not empty

    data = {"self_test_rc": rc1, "sweep_rc": rc2, "files": files, "rows": rows,
            "failed": failed, "by_domain": sweep.get("by_domain") or {},
            "full": full, "ok": ok,
            "self_test_tail": tail1[0],
            "failures": (sweep.get("failures") or [])[:3]}
    if as_json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "策略契约门禁",
                          "data": data}, ensure_ascii=False))
        return 0 if ok else 1

    for ln in tail1:
        print(f"  ① 契约自检：{ln}")
    print(f"  ② 等价映射抽样：文件 {files} 个 / {rows} 行 / 失败 {failed}；"
          f"域分布 {data['by_domain']}（{'全量' if full else f'每策略最新 1 个、前 {limit} 文件'}）")
    if empty:
        print("  ⚠ 抽样为 0 个文件 ⇒ 判不了（报告区路径可能变了）；按失败处理，不许静默通过")
    if data["failures"]:
        for f in data["failures"]:
            print(f"  ✗ {f}")
    print(f"结论：{'PASS' if ok else 'FAIL'} —— 契约自检 rc={rc1}｜映射抽样 rc={rc2}"
          f"｜文件 {files}｜失败 {failed}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
