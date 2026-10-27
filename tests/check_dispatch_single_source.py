# -*- coding: utf-8 -*-
r"""**域分派单一来源**判据（task-3，2026-10-18）—— 「域知识只许出现在 `sources.DOMAINS` 表里」。

为什么要有它：`apps\strategy\pipeline.py` 是上帝分派器（65 个 `pl` 键 / 6 处 `is_*_spec` 直调 /
9 处 `market ==` 字面链），而 `apps\live\feeds.py:197-205` **又复制了一份三路分派** ——
两份靠人记着同步，没有任何判据。**新增一个域漏改一处 ⇒ 静默走错域**（不报错、只是数字全错）。

本判据 = **AST 扫描**（不是文本 grep：注释/docstring 里的名字不算，误报率低到可以判红）：

  ① `is_<域>_spec(...)` **直调 == 0** —— 域判定只许经 `sources.resolve_domain(spec)` 查表。
     看管哪些函数名**由注册表自己声明**（`DOMAINS[*].detect.__name__`）：加一个域 ⇒ 它的判定
     函数自动进入看管范围，判据不必改。
  ② **`market`-族变量与域字面量的比较 == 0**（`==` / `!=` / `in` / `not in`）
     —— 一律改为读表的声明字段（`dom.allow_short` / `dom.default_sell_fill` / `dom.ind_snapshot` …）。
  ③ **`market`-族变量被赋域字面量 == 0**（`market = "crypto"`）—— 改为 `market = dom.market`。
  ④ **spec 变量上的域字面量前缀判定 == 0**（`_spec.strip().lower().startswith("etf")`）
     —— 第二份判域实现（`live.feeds.gate` 就这么干的），改为 `resolve_domain(spec)`。
  ⑤ **（2026-10-26 新增，DEF-20261026-11）表字段与域字面量的比较 == 0**
     （`_rd.key == "crypto"` / `_rd.key != "crypto"` / `_rd.key not in ("ashare","etf")`）。

## ⑤ 为什么必须单独一条（判据的盲区，缺陷单 DEF-20261026-11 的原话）

规则②看管的是 `market|mkt` 族变量 —— 而域分派收进 `sources.DOMAINS` 之后，代码里剩下的
域知识改用了**表字段比较**（`_rd.key == "crypto"`）。那种写法**一条规则都不命中**：
判据报「0 处」= 绿，而 `pipeline.py` 里 4 处能力守卫（`exclude_symbols` / 杠杆 9 键 /
`weight_rebalance` / `account_loop`）+ 5 段装配接线**仍然是函数体里的 if/else**。
⇒ 判据看着绿、实际没守住。这条规则就是补那个盲区。

**⑤ 的判红范围刻意收窄到「装配/分派文件」**（`KEY_CMP_RED_FILES` = `pipeline.py`）：
`reports.py` / `live\report.py` 里的 `_md.key == "fut"` 判的是**渲染哪几段**
（与既有 §信息项「payload 标签分派」同一口径）⇒ 只报计数、不判红。

**待迁白名单**（`WIRING_PENDING`）：装配接线段还没搬进注册表（DEF-20261026-11 阶段 C），
白名单里每条都写了「为什么暂时不迁」。🔴 白名单按 **源码片段 + 期望出现次数** 匹配
（不是行号）：
  · 计数**多于**声明 ⇒ 新加了一处表字段比较 ⇒ **判红**（防"照抄同款片段混进白名单"）；
  · 计数**少于**声明 ⇒ 该处已迁走/已删 ⇒ **判红**（白名单不许留僵尸条目）。

**不在判据范围内**（显式声明，免得被读成豁免）：
  · `is_intraday_lake_spec` / `is_lake_dual_spec`：判的是**源粒度/别名**而非**资产域**
    （`lake:5min` 与 `lake` 同属 A 股域；`lake2` 是 `lake` 的等价别名）。只报计数不判红 ——
    把"分钟快照"塞进域表是错的抽象。
  · **payload 标签分派**（`live\report.py` 的 `g["source"] == "etf"` / `_src.startswith("fut")`）：
    判的是**渲染哪几行**（数据面已经返回的标签），不是"这个 spec 属于哪个域"。
    仍列为**信息项**并计入"加一个域要动几处"的账（渲染文案按域分块是它的天然形态），
    但不由本判据判红 —— 判红它要求把 markdown 文案搬进 `sources.DOMAINS`（注册表不该存文案）。
  · `market` 缺省值写法（`.get("market") or "ashare"`）：是**默认值**不是分支（信息项）。
  · 引擎旗标字面量（`["--market", "fut"]`）：是**对外 CLI 契约**，不是分派（不匹配本判据任何规则）。

跑法：`%PY% E:\A-data\apps\strategy\tests\check_dispatch_single_source.py`
      `%PY% …\check_dispatch_single_source.py --self-test`（判据自检：负例必须变红）
退出码 0 = 单一来源达成（阶段 2/3 完成）；1 = 仍有直调/字面分派（阶段 1 的当前态 = 22 处）。
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO = Path(r"E:\A-data")
sys.path.insert(0, str(REPO / "apps"))
for _x in (sys.stdout, sys.stderr):
    _x.reconfigure(encoding="utf-8", errors="replace")

from strategy import sources as S  # noqa: E402

TARGETS = [
    REPO / "apps" / "strategy" / "pipeline.py",
    REPO / "apps" / "strategy" / "reports.py",
    REPO / "apps" / "live" / "feeds.py",
    REPO / "apps" / "live" / "report.py",
]

#: **写权外**的其它分派文件 —— 只报计数、**不判红**（不藏盲区，也不越权）。
#: 为什么单列：`apps/strategy/cli.py` 里有一处
#: `_eff_bars_for_domain.strip().lower().startswith(("crypto", "fut"))` =
#: **第五处 spec 前缀判域**（task-3 的写权不含 cli.py）⇒ 如实列出，作为"同一张表"的后续收敛对象。
INFO_TARGETS = [
    REPO / "apps" / "strategy" / "cli.py",
    REPO / "apps" / "strategy" / "loop.py",
    REPO / "apps" / "live" / "cli.py",
]

#: 域字面量 = 注册表里出现的 market 值 + 域键（同一处声明，不写死）
LITERALS = tuple(sorted({d.market for d in S.DOMAINS.values()} | set(S.DOMAINS)))
MKT_VAR = re.compile(r"^(?:_?market|_?mkt)$")
#: "spec 族变量"的判定：根变量名**含 `spec` 或 `bars`**（大小写不敏感）。
#: 为什么用"含"而不是精确名：实测 `apps/strategy/cli.py` 用的是 `_eff_bars_for_domain`
#: 这种复合名 —— 精确名会把它漏掉（判据的假阴性）。而 `live/report.py` 的 `_src`（payload 标签）
#: 不含这两个词，仍会正确地落到"信息项"桶里。
SPEC_VAR = re.compile(r"(?i)(spec|bars)")

#: **规则⑤**（DEF-20261026-11）判红的文件 = 「装配/分派层」。
#: 只收 `pipeline.py`：`reports.py` / `live\report.py` 的 `_md.key == "fut"` 判的是**渲染哪几段**，
#: 与既有 §信息项「payload 标签分派」同一口径（渲染按域分块是它的天然形态）⇒ 只报计数。
KEY_CMP_RED_FILES = {"pipeline.py"}

#: **规则⑤ 的待迁白名单**：装配接线段还没搬进注册表（DEF-20261026-11 阶段 C）。
#: 键 = **归一化后的源码片段**（`ast.get_source_segment` 去首尾空白）；值 = (期望出现次数, 理由)。
#: 🔴 按「片段 + 次数」而不是行号：
#:   · 次数**多于**声明 ⇒ 新加了一处表字段比较 ⇒ 判红（照抄同款片段混不过去）；
#:   · 次数**少于**声明 ⇒ 该处已迁走/已删 ⇒ 判红（白名单不许留僵尸条目）。
#: 一旦阶段 C 落地，这里应清空（判据会自己报「白名单过期」）。
WIRING_PENDING: dict[str, tuple[int, str]] = {
    '_rd.key == "crypto"': (
        1, "装配接线（加密段 ~195 行：maint_tiers/杠杆/强平/资金费旗标/权重再平衡）"
           "搬表需四域逐位对拍，属 DEF-20261026-11 阶段 C（本轮只做能力守卫进表）"),
    '_rd.key == "fut"': (
        1, "装配接线（期货段：规格表/连续码/freq 一致性守卫）搬表待四域对拍"
           "（DEF-20261026-11 阶段 C）"),
    '_rd.key == "etf"': (
        1, "装配接线（ETF 段：事实层 parquet 双视图 + etf_ind.sql）搬表待四域对拍"
           "（DEF-20261026-11 阶段 C）"),
    '_rd.key == "ashare"': (
        1, "装配接线（A 股段：池/fin_sql/指标/xdxr/分钟快照）搬表待四域对拍"
           "（DEF-20261026-11 阶段 C）"),
}


def _detect_names() -> set[str]:
    return {d.detect.__name__ for d in S.DOMAINS.values()}


def _is_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in LITERALS


def _has_literal(node: ast.AST) -> bool:
    """元组/列表/集合里含域字面量（`market in ("crypto","fut")`）。"""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return any(_is_literal(e) for e in node.elts)
    return _is_literal(node)


def _expr_src(src: str, node: ast.AST) -> str:
    try:
        return ast.get_source_segment(src, node) or type(node).__name__
    except Exception:                                   # noqa: BLE001
        return type(node).__name__


def _is_mkt_var(node: ast.AST) -> bool:
    """表达式里**出现** market-族变量即算（含 `str(market)` / `market.lower()` / `_cfg["market"]`）。

    ⚠️ 必须"出现即算"而不是"根名是 market"：实测 `_is_crypto = str(_cfg.get("market") or "") == "crypto"`
    这种**包了一层**的写法不少（`pipeline._eff_params` / `reports.write_run_artifacts`），
    只认根名会**漏掉它们**（第一版就是这么漏的 —— 判据的假阴性比假阳性危险得多）。
    """
    if isinstance(node, ast.Constant):
        return False
    return any(isinstance(n, ast.Name) and MKT_VAR.match(n.id) for n in ast.walk(node))


def _is_spec_expr(node: ast.AST) -> bool:
    """表达式里**出现** spec 族变量（含 `str(spec).strip().lower()` 这种包几层的写法）。

    ⚠️ 与 `_is_mkt_var` 同款理由：只认"最外层接收者"会漏掉包一层的写法
    （第一版用 `_spec_root` 取根名，`str(spec).strip()` 的根名是 `str` ⇒ 漏判）。
    """
    if isinstance(node, ast.Constant):
        return False
    return any(isinstance(n, ast.Name) and SPEC_VAR.search(n.id) for n in ast.walk(node))


def _is_spec_field_attr(node: ast.AST) -> bool:
    """`X.key` —— **表字段**访问（`_rd.key` / `_md.key` / `dom.key`）＝ 规则⑤ 的看管对象。

    只认 `attr == "key"`：`DomainSpec.key` 是"这个声明属于哪个域"，拿它跟域字面量比
    就是**域知识回流到函数体**（判据的靶子）。`d["key"]` 这类下标不算（不是表字段访问，
    且本仓没有这种写法）；`.keys()` 也天然不匹配（attr 是 `keys`）。
    """
    return isinstance(node, ast.Attribute) and node.attr == "key"


def scan_key_cmp(p: Path) -> list[tuple[str, str]]:
    """规则⑤：`<expr>.key` 与域字面量的比较（`==` / `!=` / `in` / `not in`）。

    返回 [(源码片段, "文件名:行号 片段")]。片段用于**待迁白名单**匹配。
    """
    if not p.exists():
        return []
    src = p.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(src, filename=str(p))
    except SyntaxError:
        return []
    hits: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        whole = [node.left] + list(node.comparators)
        if not any(_is_spec_field_attr(x) for x in whole):
            continue
        if not any(_has_literal(x) for x in whole):
            continue
        seg = (_expr_src(src, node) or "").strip()
        hits.append((seg, f"{p.name}:{node.lineno}  {seg[:88]}"))
    return hits


def scan_one(p: Path) -> dict[str, list[str]]:
    out = {"①detect_calls": [], "②market_cmp": [], "③market_assign": [],
           "④spec_prefix": [], "info_payload": [], "info_default": [], "info_granularity": []}
    if not p.exists():
        out["①detect_calls"].append(f"{p}: **文件不存在**（判据空转？）")
        return out
    src = p.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src, filename=str(p))
    names = _detect_names()
    for node in ast.walk(tree):
        ln = getattr(node, "lineno", 0)
        # ① detect 直调
        if isinstance(node, ast.Call):
            f = node.func
            fn = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            if fn in names:
                out["①detect_calls"].append(f"{p.name}:{ln}  {_expr_src(src, node)[:88]}")
            if fn in ("startswith", "endswith") and node.args and _has_literal(node.args[0]):
                # ⚠️ `_has_literal`（不是 `_is_literal`）：元组写法 `startswith(("crypto","fut"))`
                # 同样是一处 spec 前缀判域 —— 实测 `apps/strategy/cli.py` 就是这种写法，
                # 用 `_is_literal` 会**漏掉它**（判据的假阴性比假阳性危险）。
                rec = f"{p.name}:{ln}  {_expr_src(src, node)[:88]}"
                if _is_spec_expr(f.value):
                    out["④spec_prefix"].append(rec)
                else:
                    out["info_payload"].append(rec)

            if fn in ("is_intraday_lake_spec", "is_lake_dual_spec"):
                out["info_granularity"].append(f"{p.name}:{ln}  {_expr_src(src, node)[:80]}")
        # ② market 族比较
        if isinstance(node, ast.Compare):
            whole = [node.left] + list(node.comparators)
            if any(_is_mkt_var(x) for x in whole) and any(_has_literal(x) for x in whole):
                out["②market_cmp"].append(f"{p.name}:{ln}  {_expr_src(src, node)[:88]}")
        # ③ market 族赋值
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            val = node.value
            if val is not None and _is_literal(val) and any(_is_mkt_var(t) for t in targets):
                out["③market_assign"].append(f"{p.name}:{ln}  {_expr_src(src, node)[:88]}")
        # 信息项：market 缺省值
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            seg = _expr_src(src, node)
            if re.search(r"""\.get\(\s*['"]market['"]""", seg) and _has_literal(node.values[-1]):
                out["info_default"].append(f"{p.name}:{ln}  {seg[:88]}")
    return out


def tally_rule5(seen: dict[str, list[str]],
                whitelist: dict[str, tuple[int, str]] | None = None
                ) -> tuple[int, int, list[str]]:
    """规则⑤ 的**判定逻辑本体**：`{片段: [命中记录]}` → `(待收敛+过期, 白名单命中, 输出行)`。

    为什么抽成函数：`--self-test` 要能在**不碰真 pipeline.py** 的前提下验证
    「多一处 ⇒ 红」「少一处 ⇒ 红（白名单过期）」「刚好 ⇒ 绿」三条 —— 判据自己也得有判据，
    否则"白名单"很容易退化成永久绿灯（2026-10-27，DEF-20261026-11 补）。

    `whitelist`（缺省 = 生产用 `WIRING_PENDING`）可注入合成白名单：自检必须能只测**一条**
    规则，否则"其余条目整段消失 ⇒ 过期"会把每次都算成红（自检自己就永远是红的）。
    """
    wl = WIRING_PENDING if whitelist is None else whitelist
    red5, pending, lines = 0, 0, []
    for seg, recs in sorted(seen.items()):
        want, why = wl.get(seg, (0, ""))
        if len(recs) > want:
            red5 += len(recs) - want
            for r in recs[want:]:
                lines.append(f"   ✗ [待收敛] {r}")
                if not why:
                    lines.append("       （不在待迁白名单里：域能力请写成 sources.DOMAINS 字段）")
        elif len(recs) < want:
            # 数量变少 ⇒ 白名单条目已过期（该处迁走了/删了）⇒ 必须摘除，否则白名单会
            # 永远给同一段代码开绿灯。
            red5 += want - len(recs)
            lines.append(f"   ✗ [白名单过期] {seg!r} 声明 {want} 处、实际 {len(recs)} 处"
                         f" —— 已迁走/已删，请从 WIRING_PENDING 摘除（理由原为：{why}）")
        else:
            pending += len(recs)
            for r in recs:
                lines.append(f"   · [待迁·白名单] {r}")
                lines.append(f"       ↳ 为什么暂时不迁：{why}")
    # 片段**整段消失**（一次都不再命中）同样是过期 —— 不摘除等于留了永久绿灯。
    for seg, (want, why) in wl.items():
        if seg not in seen:
            red5 += want
            lines.append(f"   ✗ [白名单过期] {seg!r} 声明 {want} 处、实际 0 处"
                         f" —— 该片段已不存在，请从 WIRING_PENDING 摘除（理由原为：{why}）")
    return red5, pending, lines


#: `--self-test` 的合成用例：(名字, 源码, 期望命中数)。前三条**必须命中**（判据要能变红），
#: 后四条**必须不命中**（判据不许误伤）。
_SELFTEST_CASES: tuple[tuple[str, str, int], ...] = (
    ("表字段 == 域字面量", '_x = _rd.key == "crypto"\n', 1),
    ("表字段 != 域字面量", '_x = _rd.key != "crypto"\n', 1),
    ("表字段 not in 域元组", '_x = _rd.key not in ("ashare", "etf")\n', 1),
    ("下标访问不算表字段", '_x = d["key"] == "crypto"\n', 0),
    ("注释里的同款片段不算（AST 扫描，不是 grep）",
     '# _rd.key == "crypto"\n_x = 1\n', 0),
    ("非域字面量的比较不算", '_x = _rd.key == "some_strategy_param"\n', 0),
    ("读表字段（能力守卫）不算", '_x = _rd.supports_exclude_symbols\n', 0),
)


def self_test() -> int:
    """判据自检：**负例必须变红**（DEF-20261026-11 的验收判据 ①）。

    三组断言：
      A. 扫描器对 7 个合成片段命中/不命中（含 `_rd.key == "crypto"` 这种表字段比较）；
      B. 端到端：把含 `_rd.key == "crypto"` 的临时文件命名为 `pipeline.py`（= 判红文件名）
         ⇒ 计入 `KEY_CMP_RED_FILES` ⇒ `tally_rule5` 必须报红；同内容不命名 pipeline.py
         ⇒ 只作信息项（渲染层口径）；
      C. 白名单三条计数律：恰好 1 处 = 绿、2 处 = 红、0 处 = 红（白名单过期）。
    """
    import tempfile

    bad: list[str] = []
    for name, src, want in _SELFTEST_CASES:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "snippet.py"
            p.write_text(src, encoding="utf-8")
            got = len(scan_key_cmp(p))
        if got != want:
            bad.append(f"A.{name}: 期望命中 {want} 处，实得 {got} 处（源码 {src.strip()!r}）")

    # B. 端到端：文件名决定"判红 vs 信息项"
    e2e_src = ('def f(_rd):\n'
               '    if _rd.key == "crypto":\n'
               '        return 1\n'
               '    return 0\n')
    with tempfile.TemporaryDirectory() as td:
        red_p = Path(td) / "pipeline.py"           # ← 判红文件（KEY_CMP_RED_FILES）
        info_p = Path(td) / "report.py"            # ← 渲染层（只报计数）
        red_p.write_text(e2e_src, encoding="utf-8")
        info_p.write_text(e2e_src, encoding="utf-8")
        seg_red = {seg: [rec] for seg, rec in scan_key_cmp(red_p)}
        seg_info = {seg: [rec] for seg, rec in scan_key_cmp(info_p)}
    # 片段不在白名单里 ⇒ 多出来的必须判红
    n_red, _, _ = tally_rule5(seg_red, whitelist={})
    if n_red != 1:
        bad.append(f"B.人为在 pipeline.py 加一处表字段比较 ⇒ 应判红 1 处，实得 {n_red} 处"
                   f"（片段 = {sorted(seg_red)}）")
    if not seg_info:
        bad.append("B.同一片段在渲染层文件里必须仍被**识别**（只降级为信息项，不是看不见）")

    # C. 白名单三条计数律（用**合成白名单**：只测一条规则，不让"其余条目消失"污染计数）
    if not WIRING_PENDING:
        bad.append("C.白名单已空（阶段 C 落地后应删掉本段自检，而不是让 C 静默跳过）")
    else:
        _seg = next(iter(WIRING_PENDING))
        _wl = {_seg: (1, "自检用合成条目")}
        if tally_rule5({_seg: ["rec"]}, whitelist=_wl)[0] != 0:
            bad.append("C.恰好 1 处（= 白名单声明）应判绿")
        if tally_rule5({_seg: ["rec", "rec"]}, whitelist=_wl)[0] != 1:
            bad.append("C.多 1 处应判红 1 处（防照抄同款片段混进白名单）")
        if tally_rule5({}, whitelist=_wl)[0] == 0:
            bad.append("C.白名单片段整段消失应判红（不许留永久绿灯）")

    print("=" * 78)
    print(f"判据自检（规则⑤ 表字段比较）：{len(_SELFTEST_CASES)} 个片段 + 端到端 + 白名单计数律")
    print("=" * 78)
    for b in bad:
        print(f"  ✗ {b}")
    if bad:
        print(f"\n结果：PASS=0 FAIL={len(bad)}（判据自身失效 —— 它对靶子不再敏感）")
        return 1
    print("  ✓ 负例 `_rd.key == \"crypto\"` 在 pipeline.py 里被识别并判红；"
          "下标/注释/非域字面量不误伤")
    print("  ✓ 白名单多一处/少一处都判红（不会退化成永久绿灯）")
    print(f"\n结果：PASS={len(_SELFTEST_CASES) + 6} FAIL=0")
    return 0


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        return self_test()
    print("=" * 78)
    print("域分派单一来源判据 —— 域知识只许出现在 sources.DOMAINS（AST 扫描，非文本 grep）")
    print("=" * 78)
    print(f"看管的判域函数（注册表声明）：{sorted(_detect_names())}")
    print(f"域字面量（注册表推导）：{LITERALS}")
    print(f"扫描文件：{[str(p.relative_to(REPO)) for p in TARGETS]}")

    acc: dict[str, list[str]] = {}
    for p in TARGETS:
        for k, v in scan_one(p).items():
            acc.setdefault(k, []).extend(v)

    heads = {
        "①detect_calls": "① `is_*_spec(...)` 直调（改为 resolve_domain 查表）",
        "②market_cmp": "② market 族变量 vs 域字面量比较（改为读表字段）",
        "③market_assign": "③ market 族变量被赋域字面量（改为 dom.market）",
        "④spec_prefix": "④ spec 变量上的域字面量前缀判定（第二份判域实现 ⇒ 查表）",
    }
    red = 0
    for k, title in heads.items():
        v = acc.get(k, [])
        red += len(v)
        print(f"\n{title}：{len(v)} 处" + ("" if not v else "   ← 待收敛"))
        for h in v:
            print("   -", h)

    print("\n--- 信息项（**不判红**，但计入「加一个域要动几处」的账）---")
    for k, title in (("info_payload", "payload 标签分派（live.report 的渲染行选择）"),
                     ("info_default", "market 缺省值写法（默认值，非分支）"),
                     ("info_granularity", "源粒度/别名判定（非资产域）")):
        v = acc.get(k, [])
        print(f"\n（信息项）{title}：{len(v)} 处")
        for h in v:
            print("   ·", h)

    print("\n（信息项）**写权外**文件的同类分派（本判据不判红；列出来是为了不藏盲区）：")
    outside = 0
    for p in INFO_TARGETS:
        r = scan_one(p)
        hits = [(k, h) for k, v in r.items() if v and not k.startswith("info")
                for h in v]
        outside += len(hits)
        print(f"   · {p.name}: {len(hits)} 处" + ("" if not hits else ""))
        for k, h in hits:
            print(f"       {k} {h}")
    if outside == 0:
        print("   · （无）")

    # ------------------------------------------------------------------ 规则⑤（DEF-20261026-11）
    print("\n" + "-" * 78)
    print("⑤ 表字段（`X.key`）与域字面量的比较 —— 域能力/装配知识不许回流到函数体")
    print("-" * 78)
    red5, info5, pending = 0, 0, 0
    seen: dict[str, list[str]] = {}
    for p in TARGETS + INFO_TARGETS:
        for seg, rec in scan_key_cmp(p):
            if p.name in KEY_CMP_RED_FILES:
                seen.setdefault(seg, []).append(rec)
            else:
                info5 += 1
                print(f"   （信息项·渲染层按域分块）{rec}")
    red5, pending, _lines = tally_rule5(seen)
    for _ln in _lines:
        print(_ln)
    print(f"\n   小结：待迁白名单 {pending} 处 / 待收敛 或 过期共 {red5} 处 / "
          f"渲染层信息项 {info5} 处")
    red += red5

    print("\n" + "=" * 78)
    if red:
        print(f"✗ 单一来源**未达成**：{red} 处待收敛"
              f"（①{len(acc.get('①detect_calls', []))} + ②{len(acc.get('②market_cmp', []))}"
              f" + ③{len(acc.get('③market_assign', []))} + ④{len(acc.get('④spec_prefix', []))}）"
              "；阶段 2 = pipeline/reports，阶段 3 = live")
        print("=" * 78)
        print(f"结果：PASS=0 FAIL=1（待收敛 {red} 处）")
        return 1
    print("✓ 单一来源达成：四个分派文件里 0 处直接判域、0 处市场字面分派、0 处 spec 前缀判域"
          + (f"；写权外仍有 {outside} 处（见上，交后续轮次）" if outside else ""))
    print("=" * 78)
    # 汇总行（`tests\run_all.py` 的表尾按"结果/合计"取，缺它表格里只剩"（无汇总行）"）
    print(f"结果：PASS=1 FAIL=0（写权外未判红 {outside} 处，见上）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
