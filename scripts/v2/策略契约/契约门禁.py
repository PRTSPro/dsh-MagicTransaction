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

import ast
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


# ============================ ④ 策略自包含 ============================
# 🔴 老板 2026-11-02 定的硬约束：「所有策略必须自包含，不允许对其他策略有依赖」。
#    为什么：策略是要**部署上线**的（`远端实盘.py deploy-strategy` 只往容器传**单个 .py**），
#    若运行期还要 import 别的策略 / 读别的文件，那台机器上就得把整棵仓库一起搬过去 —— 部署不成立。
#
#    准确边界（2026-11-02 实测）：
#      · **运行期**必须零依赖：不得 import、不得 open/read_text 读文件、不得用 __file__ 定位。
#        腿的 SQL 由 compose.py **逐字内联**进组合文件 ⇒ 组合文件本身就是完整的。
#      · **构建期**允许有依赖：重新生成组合文件当然要读腿文件（那是构建动作，不是运行动作）。
#        所以本判据只查**产物**（apps/strategy/examples 下的 .py），不查生成器。
#
#    反例（能变红）：`from .errors import BadArgs`、`open(腿文件)`、`Path(__file__).parent`。

#: 运行期读文件的调用名（只抓**明显**的文件 IO；`json.loads` 这类内存解析不在此列）
_FILE_IO_CALLS = {"open", "read_text", "read_bytes", "read_csv", "read_parquet", "loadtxt"}
#: 策略产物所在目录（相对仓根）
EXAMPLE_GLOB = "apps/strategy/examples"


def judge_selfcontained(src_by_name: dict[str, str]) -> list[str]:
    """纯函数：`{文件名: 源码}` → errors。策略文件必须**运行期自包含**。

    用 AST 而不是正则：docstring 里提到 `apps/strategy/examples/...` 是**说明文字**，
    不是依赖（`crypto_trend_daily_v2.py` 就是这种），正则会把它们误判成红的。

    🔴 **`open` 的两义性**（2026-11-02 实测踩到）：策略 API 里有 `ctx.open(sym, "long", frac=…)`
    （开仓），那是 `ast.Attribute`（`attr == "open"`）；真正的文件读写是**裸调用** `open(...)`
    （`ast.Name`）。只有后者才算违反自包含 —— 否则 `fut_manage_demo.py` 会被误判。
    """
    errs: list[str] = []
    for name, src in sorted(src_by_name.items()):
        try:
            tree = ast.parse(src)
        except SyntaxError as e:
            errs.append(f"{name}: 语法错误（{e.msg}，第 {e.lineno} 行）⇒ 判不了，按失败处理")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = ",".join(a.name for a in node.names)
                errs.append(f"{name}:{node.lineno}: 运行期依赖 `import {mods}` ⇒ 部署时要带上它")
            elif isinstance(node, ast.ImportFrom):
                errs.append(f"{name}:{node.lineno}: 运行期依赖 "
                            f"`from {node.module or '.'} import ...` ⇒ 部署时要带上它")
            elif isinstance(node, ast.Call):
                fn = node.func
                # 裸调用 open(...) = 文件 IO；ctx.open(...) / obj.open(...) = 业务方法，不算
                if isinstance(fn, ast.Name) and fn.id in _FILE_IO_CALLS:
                    errs.append(f"{name}:{node.lineno}: 运行期读文件 `{fn.id}()` ⇒ 部署时文件不在")
                elif isinstance(fn, ast.Attribute) and fn.attr in _FILE_IO_CALLS - {"open"}:
                    errs.append(f"{name}:{node.lineno}: 运行期读文件 `.{fn.attr}()` ⇒ 部署时文件不在")
            elif isinstance(node, ast.Name) and node.id == "__file__":
                errs.append(f"{name}:{node.lineno}: 用 `__file__` 定位 ⇒ 部署后路径不存在")
    return errs


def check_selfcontained(root: Path = ROOT) -> tuple[bool, str, list[str]]:
    """扫 `apps/strategy/examples/**/*.py` → `(ok, 一句话明细, errors)`。"""
    base = root / EXAMPLE_GLOB
    files = sorted(base.rglob("*.py"))
    if not files:
        return False, f"{EXAMPLE_GLOB} 下没扫到任何 .py（判不了 ≠ 通过）", \
               ["策略自包含：扫描面为空 ⇒ FAIL"]
    srcs = {}
    for p in files:
        try:
            srcs[str(p.relative_to(root))] = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return False, f"{p.name} 读不到（{type(e).__name__}）", \
                   [f"策略自包含：读不到 {p.name} ⇒ FAIL"]
    errs = judge_selfcontained(srcs)
    return (not errs), f"扫描 {len(srcs)} 个策略文件", errs


def _prove_can_red_selfcontained() -> tuple[bool, str]:
    """判据自证（无条件执行）：干净源码必须过（含 `ctx.open` 正例），三种反例必须红。"""
    clean = "CONFIG = {}\nREQUIRES = {}\ndef signals(ctx):\n    return ctx.sql_signal('SELECT 1')\n"
    # ctx.open(...) 是策略 API（开仓），**不是**文件 IO ⇒ 必须过（2026-11-02 假阳性回归）
    ctx_open = "def manage(ctx):\n    return ctx.open('BTCUSDT', 'long', frac=0.1)\n"
    bad_import = "from .errors import BadArgs\nCONFIG = {}\n"
    bad_open = "def f():\n    return open('x.py').read()\n"
    bad_file = "from pathlib import Path\nP = Path(__file__).parent\n"
    ok_clean = not judge_selfcontained({"clean.py": clean})
    ok_ctxopen = not judge_selfcontained({"ctx_open.py": ctx_open})
    red_imp = bool(judge_selfcontained({"a.py": bad_import}))
    red_open = bool(judge_selfcontained({"b.py": bad_open}))
    red_file = bool(judge_selfcontained({"c.py": bad_file}))
    ok = ok_clean and ok_ctxopen and red_imp and red_open and red_file
    return ok, (f"干净→{'过' if ok_clean else '红(错)'}／ctx.open→{'过' if ok_ctxopen else '红(误判)'}／"
                f"import→{'红' if red_imp else '过(错)'}／open→{'红' if red_open else '过(错)'}／"
                f"__file__→{'红' if red_file else '过(错)'}")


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

    # ---------- ④ 策略自包含（静态，~0.3s；老板 2026-11-02 硬约束） ----------
    rc4_ok, d4_shown, e4 = check_selfcontained()
    red4_ok, red4 = _prove_can_red_selfcontained()

    ok = ((rc1 == 0) and (rc2 == 0) and failed == 0 and not empty
          and rc3_ok and red_proof_ok and rc4_ok and red4_ok)

    data = {"self_test_rc": rc1, "sweep_rc": rc2, "files": files, "rows": rows,
            "failed": failed, "by_domain": sweep.get("by_domain") or {},
            "defaults_ok": rc3_ok, "defaults": d3_shown, "defaults_errors": e3,
            "selfcontained_ok": rc4_ok, "selfcontained": d4_shown,
            "selfcontained_errors": e4, "selfcontained_red_proof": red4,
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
    print(f"  ④ 策略自包含：{d4_shown}（{'全部自包含' if rc4_ok else '有外部依赖'}）；"
          f"判据自证 {red4}")
    for e in e4[:10]:
        print(f"  ✗ {e}")
    if len(e4) > 10:
        print(f"  ✗ …另有 {len(e4) - 10} 条，见 --json 的 selfcontained_errors")
    print(f"结论：{'PASS' if ok else 'FAIL'} —— 契约自检 rc={rc1}｜映射抽样 rc={rc2}"
          f"｜文件 {files}｜失败 {failed}｜口径单一来源 {'OK' if rc3_ok else 'FAIL'}"
          f"｜策略自包含 {'OK' if (rc4_ok and red4_ok) else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
