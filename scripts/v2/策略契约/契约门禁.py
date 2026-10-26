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
import re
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


# ───────── ③ 口径单一来源（静态）：`converge` 缺省必须两处同值（DEF-20261026-14）─────────
# 起因：`converge`（manage 两遍迭代上限）这个数**演进过 1 → 3 → 4**，于是仓里同时存在
#   "docstring 说默认 1" / "注释说默认 3 轮" / "代码 4" 三种说法。**说明对不对**已登记在
#   `.agents\docs\策略层契约.md` §9.1（归 apps/strategy 所有者修）；本段只守**行为**：
#   两条实现路径（pipeline 的 `pl`、CLI 的旗标表）缺省一旦分叉 ⇒ 同一组参数两遍跑出不同轮数。
# ⚠️ 解析不到也算 FAIL（"读不到 ≠ 没分叉"，与本仓其他判据同口径）。
CONVERGE_SOURCES: tuple[tuple[str, str], ...] = (
    (r"apps\strategy\pipeline.py", r'get\("converge",\s*([0-9]+)'),
    (r"apps\strategy\cli.py", r'get\("--converge",\s*([0-9.]+)'),
)
#: 该口径的**名字**（报错文案用）
CONVERGE_TAG = "converge（manage 两遍迭代上限）"


def judge_defaults(values_by_file: dict[str, list[str]]) -> list[str]:
    """纯函数：`{来源: [缺省值...]}` → errors。

    三条判据：① 每个来源都必须解析到值（空 = FAIL）；② **同一来源内多值** = 实现自相矛盾 ⇒ FAIL；
    ③ **跨来源必须同值**（按数值比，`4` 与 `4.0` 视为同值）⇒ 不等 FAIL。
    """
    errs: list[str] = []
    parsed: dict[str, float] = {}
    for src, vals in values_by_file.items():
        if not vals:
            errs.append(f"{CONVERGE_TAG}：在 `{src}` 里**解析不到缺省值**（读不到 ≠ 没分叉）⇒ FAIL")
            continue
        uniq = {float(v) for v in vals}
        if len(uniq) > 1:
            errs.append(f"{CONVERGE_TAG}：`{src}` 内出现**多个**缺省值 {sorted(uniq)} ⇒ 实现自相矛盾")
        parsed[src] = min(uniq)
    if len(set(parsed.values())) > 1:
        detail = "、".join(f"{k}={v:g}" for k, v in sorted(parsed.items()))
        errs.append(f"{CONVERGE_TAG} 缺省**跨实现分叉**（{detail}）⇒ 同一组参数两遍会跑出不同轮数")
    return errs


def check_defaults(root: Path = ROOT) -> tuple[bool, str, list[str]]:
    """读源码取值 → `(ok, 一句话明细, errors)`。负例自证由 `_prove_can_red()` 当场跑。"""
    vals: dict[str, list[str]] = {}
    for rel, pat in CONVERGE_SOURCES:
        p = root / rel
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return False, f"{rel} 读不到（{type(e).__name__}）", [f"{CONVERGE_TAG}：读不到 {rel} ⇒ FAIL"]
        vals[rel] = [m.group(1) for m in re.finditer(pat, text)]
    errs = judge_defaults(vals)
    shown = "、".join(f"{Path(k).name}={sorted({float(v) for v in vs})}" for k, vs in vals.items())
    return (not errs), shown, errs


def _prove_can_red() -> tuple[bool, str]:
    """**判据自证（无条件执行）**：合成一对源码，同值必须过、不同值必须红。

    为什么放主路径而不是 `--self-test` 旗标：「写了自检但门禁不带旗标」是本仓复发 4 次的老病，
    本脚本没有自检旗标（`KNOWN_FLAGS` 只有 --full/--json/--help），所以自证**必须**在这里跑。
    两例都是纯字符串，毫秒级、无副作用。
    """
    same = judge_defaults({"a.py": ["4"], "b.py": ["4.0"]})
    diff = judge_defaults({"a.py": ["4"], "b.py": ["3"]})
    missing = judge_defaults({"a.py": [], "b.py": ["4"]})
    ok = (not same) and bool(diff) and bool(missing)
    return ok, f"同值→{'过' if not same else '红(错)'}／分叉→{'红' if diff else '过(错)'}／" \
               f"解析不到→{'红' if missing else '过(错)'}"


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

    # ---------- ③ 口径单一来源（静态，~0s） ----------
    rc3_ok, d3_shown, e3 = check_defaults()
    red_proof_ok, red_proof = _prove_can_red()
    ok = (rc1 == 0) and (rc2 == 0) and failed == 0 and not empty and rc3_ok and red_proof_ok

    data = {"self_test_rc": rc1, "sweep_rc": rc2, "files": files, "rows": rows,
            "failed": failed, "by_domain": sweep.get("by_domain") or {},
            "defaults_ok": rc3_ok, "defaults": d3_shown, "defaults_errors": e3,
            "red_proof_ok": red_proof_ok, "red_proof": red_proof,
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
    print(f"  ③ 口径单一来源：{d3_shown}（{'一致' if rc3_ok else '分叉/解析不到'}）；"
          f"判据自证 {red_proof}")
    for e in e3:
        print(f"  ✗ {e}")
    print(f"结论：{'PASS' if ok else 'FAIL'} —— 契约自检 rc={rc1}｜映射抽样 rc={rc2}"
          f"｜文件 {files}｜失败 {failed}｜口径单一来源 {'OK' if rc3_ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
