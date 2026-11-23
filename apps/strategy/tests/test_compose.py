# -*- coding: utf-8 -*-
r"""组合生成器 `compose.py` 的**头注释 ↔ LEGS 同源**判据（2026-11-03，REQ-20261103-02）。

## 病灶（这条判据钉的就是它）

`compose.py::render()` 的模板里**硬编码**了「缺省组合 = sh + lb + panic（**上轨 v2 在 PIT 58 池上
夏普 0.855 < 1.00 ⇒ 不进组合**）」，而 `LEGS` 从 2026-11-01 轮4 起**含 ub**（budget 0.04）——
生成文件的头注释与文件实际组成**相反**：人照着读会把一个正确的 run 当成"用了不该用的腿"
（2026-11-03 实测：差点据此把 `crypto_magic_r4b` 的正确 run 判废）。

## 判据（三组，全部能变红）

1. **头注释由 LEGS 渲染**：条数/名单 = `LEGS`，且**禁止**出现「不进组合」这类写死的相反句；
   删一条腿（`LEGS[:3]`）⇒ 头注释必须跟着变 3 条（模板若又写死名单 ⇒ 红）。
2. **注释不影响交易逻辑**：给 `LEGS[*]` 换 `note` 文案 ⇒ 重新渲染的 `signals()` SQL
   **逐字节相同**（注释只准落 docstring）。
3. **在册生成物与 LEGS+参数同源**：从 `crypto_magic_r4b.py` 的 `CONFIG`/`生成元数据` 反推
   生成参数 → 重新渲染 → 必须与磁盘**逐字节相同**（= `compose.py --check` 的判据进测试，
   它此前**没有任何门禁在跑**：`grep compose.py scripts\v2\质检` 只命中一条注释）。

## 变红自证（人工跑过，见 `工作区\MagicR4B缺陷修复_20261103\`）

* 把第 1 组那段头注释改回「缺省组合 = sh + lb + panic（… 不进组合）」⇒ 第 1/2/3 组共 5 例红；
* 改 `LEGS`（加/删腿）而不重生成 ⇒ 第 3 组红；
* 往 docstring 里塞一条腿名以外的 SQL 变量 ⇒ 第 2 组红（注释与 SQL 不许互相污染）。

## 跑法

    %PY% E:/A-data/apps/strategy/tests/test_compose.py

不连库、不跑回测（只读腿文件 + 渲染 SQL 文本），秒级。
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 仓根走**单一来源**（门禁「跨盘一致性」D1/D2：新文件里不许再出现硬编码根字面量）——
# 与 `test_etf_source.py` / `test_account_loop.py` 同款：本文件头**自足**，不依赖调用方的 sys.path。
import sys as _sys_p  # noqa: E402
import pathlib as _pl_p  # noqa: E402

_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "apps"))

from strategy.compose import LEGS, main as compose_main, render  # noqa: E402
import strategy.compose as _C  # noqa: E402  （对拍/变异用：模块级引用，patch 得动）

PASS = FAIL = 0
GEN = ROOT / "apps" / "strategy" / "examples" / "crypto" / "magic" / "crypto_magic_r4b.py"


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def docstring_of(text: str) -> str:
    """取渲染文本的**模块 docstring**（用 ast，不靠字符串切片 —— 切片会把 CONFIG 一起吞进来）。"""
    return ast.get_docstring(ast.parse(text), clean=False) or ""


def sql_of(text: str) -> str:
    """执行渲染文本，截 `signals()` 产出的 SQL 文本（不连库、不执行 SQL）。"""
    class _Cap:
        sql = None

        def sql_signal(self, sql: str) -> str:
            self.sql = sql
            return sql

    ns: dict = {"__name__": "compose_probe"}
    exec(compile(text, "<rendered>", "exec"), ns)  # noqa: S102 —— 被测物是本仓生成的策略文件
    cap = _Cap()
    ns["signals"](cap)
    assert cap.sql, "signals() 没有产出 SQL"
    return cap.sql


def regen_from_meta(meta: dict, max_positions: int, out: Path) -> tuple[int, str]:
    """按**生成元数据**反推 CLI 参数，跑 `compose.main()` 生成到 `out`，返回 (rc, 文本)。

    为什么走 `main()` 而不是直接 `render()`：`main()` 还负责三件渲染之外的事 ——
    ① `--out` 文件名的 stem 替换（`CONFIG.name` 与 docstring 首行跟文件名走）、
    ② `__POOL__` 注入池清单、③ 参数解析（`--leg-margin/--leg-leverage/--leg-params`）。
    直接比对 `render()` 的输出会把这三件漏掉（= 判据比真链路松）。
    """
    leg_margin = ",".join(f"{r['leg']}={float(r['budget']):g}" for r in meta["legs"])
    leg_lev = ",".join(f"{r['leg']}={int(float(r['leverage']))}" for r in meta["legs"])
    leg_params = ",".join(
        f"{leg}:{k}={v:g}" if isinstance(v, (int, float)) else f"{leg}:{k}={v}"
        for leg, kv in (meta.get("leg_params") or {}).items() for k, v in kv.items())
    argv = ["compose.py", "--out", str(out), "--max-positions", str(max_positions),
            "--leg-margin", leg_margin, "--leg-leverage", leg_lev]
    # 🔴 2026-11-05（DEF-20261102-06）：`crypto_magic_r4b` 是 **frac 口径 + weight_rebalance=True**
    #    的在册文件 ⇒ `compose.py` 的新「管线能力闸」会拒写它（再平衡支只认 `weight` 列，
    #    frac 口径下静默失效 —— 见 compose.py 的 `--sizing frac` 拒写段与工作区证据）。
    #    本用例的目的是"逐字节同源"，不是"批准这个口径"⇒ 显式带 `--allow-behavior-change`
    #    复现它（口径本身要不要改是老板/生产侧的事，DEF-20261102-06 §5.4）。
    argv += ["--allow-behavior-change"]
    if leg_params:
        argv += ["--leg-params", leg_params]
    if meta.get("bars_start"):
        # 2026-11-03（REQ-20261103-10）：绝对装载起算点也进「生成元数据」⇒ 反推生成参数时
        # 必须一起带上（否则重新渲染的文本少了 CONFIG.bars_start 那一行 ⇒ 本组的逐字节判据红）。
        argv += ["--bars-start", str(meta["bars_start"])]
    saved, sys.argv = sys.argv, argv
    try:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            rc = compose_main()
    finally:
        sys.argv = saved
    return rc, out.read_text(encoding="utf-8")


def _flavor_of(text: str) -> str:
    """产物口径：只看 `out_rows` 里那行定仓列（15 空格缩进）——**腿 SQL 里也有 `AS frac,`**，
    用 `in text` 判会被带偏（2026-11-05 实测：weight 版被误判成 frac ⇒ 判据红得没道理）。"""
    return "frac" if any(ln == " " * 15 + "AS frac," for ln in text.splitlines()) else "weight"


def _nominals_from_text(text: str) -> tuple[str, dict[str, float]]:
    """从**生成的策略文件文本**里解析「每腿名义/权益」（**不复用** compose 的 helper）。

    为什么要在文本层再解析一遍：`sizing_parity()` 是纯算术（两侧都在 Python 里算），
    它挡不住"模板改坏了"（比如把 `AS frac` 那行的 `__MF__` 挪错位置、或把 `/greatest(...)`
    删了但 helper 没跟着改）。这里直接读**产物文本**，口径形态与逐腿数值都由文本决定 ⇒ 能变红。
    """
    flav = _flavor_of(text)
    # frac 口径还有两个子形态：押在 `_mf` 表达式上（`b.w_leg` = 保证金原值；带 `/greatest` = 名义÷杠杆）
    form = (f"{flav}_margin"
            if flav == "frac" and "b.w_leg / greatest(b.leverage, 1.0)" not in text
            else f"{flav}_notional" if flav == "frac" else "weight")
    w: dict[str, float] = {}
    lev: dict[str, float] = {}
    cur: str | None = None
    for ln in text.splitlines():
        m = re.match(r"\s*SELECT '([a-z]+)' AS leg,", ln)
        if m:
            cur = m.group(1)
            continue
        if cur is None:
            continue
        mw = re.search(r"CAST\(([-0-9.eE+]+) AS DOUBLE\) AS w_leg", ln)
        if mw:
            w[cur] = float(mw.group(1))
        ml = re.search(r"CAST\(([-0-9.eE+]+) AS DOUBLE\) AS leverage", ln)
        if ml:
            lev[cur] = float(ml.group(1))
            cur = None
    out = {}
    for k, v in w.items():
        out[k] = v * lev.get(k, 1.0) if form == "frac_margin" else v
    return form, out


#: r4b 的真实配置（保证金旋钮；名义 = 保证金 × 杠杆）
MARGIN_R4B = {"sh": 0.15, "lb": 0.075, "panic": 0.15, "ub": 0.1}
#: 与上等价的**名义**旋钮（= 保证金 × 杠杆）—— 双口径对拍的另一侧
NOTIONAL_R4B = {"sh": 0.30, "lb": 0.15, "panic": 0.15, "ub": 0.10}
LEV_R4B = {"sh": 2, "lb": 2, "panic": 1, "ub": 1}


def t_sizing() -> None:
    """DEF-20261102-06：定仓口径显式化 + 双口径名义逐腿对拍（每条都能变红）。"""
    print("== 5. 定仓口径（DEF-20261102-06）：开关/默认/双口径名义对拍 ==")
    # 5a 默认口径 = weight（旧行为）——"缺省不改行为"的判据
    d = render(LEGS)
    ok("缺省口径 = weight（out_rows 里定仓列是 `AS weight,`）⇒ 重生成不改既有行为",
       _flavor_of(d) == "weight", [ln for ln in d.splitlines() if ln.strip().startswith("AS ")])
    ok("显式 --sizing frac ⇒ out_rows 定仓列变成 `AS frac,`",
       _flavor_of(render(LEGS, sizing="frac", leg_weight=NOTIONAL_R4B,
                         leg_leverage=LEV_R4B)) == "frac")

    # 5b helper 级对拍
    p = _C.sizing_parity(LEGS)
    ok("sizing_parity 缺省（预算=名义）逐腿 |diff| ≤ 1e-12", p["ok"], p["max_abs_diff"])
    pm = _C.sizing_parity(LEGS, leg_margin=MARGIN_R4B, leg_leverage=LEV_R4B)
    ok("sizing_parity 保证金旋钮（r4b 形态）：名义 = 保证金 × 杠杆，逐腿 diff ≤ 1e-12",
       pm["ok"], f"{pm['max_abs_diff']:.3e}")
    _sh = next(r for r in pm["rows"] if r["leg"] == "sh")
    ok("数值对照：sh 保证金 0.15 × 2x = 名义 0.30（漏乘杠杆就是 0.15）",
       abs(_sh["notional_frac"] - 0.30) < 1e-12, _sh)

    # 5c **产物级**对拍：两个口径各自渲染一份，从文本里解析逐腿名义再比
    t_w = render(LEGS, sizing="weight", leg_weight=NOTIONAL_R4B, leg_leverage=LEV_R4B)
    t_f = render(LEGS, sizing="frac", leg_weight=NOTIONAL_R4B, leg_leverage=LEV_R4B)
    form_w, n_w = _nominals_from_text(t_w)
    form_f, n_f = _nominals_from_text(t_f)
    ok("两份产物的口径形态确实不同（否则本条是空判据）",
       form_w != form_f and t_w != t_f, (form_w, form_f))
    bad = {k: (n_w[k], n_f.get(k)) for k in n_w
           if abs(n_w[k] - float(n_f.get(k) or -9)) > 1e-12}
    ok("**产物级**：weight 版与 frac 版逐腿名义相等（差值应 ≈0，2026-11-02 时不是）",
       not bad, f"{bad}｜weight={n_w}｜frac={n_f}")
    ok("产物级数值对照 = 30/15/15/10%（与 LEGS 名义预算一致）",
       all(abs(n_w[k] - v) < 1e-12 for k, v in NOTIONAL_R4B.items()), n_w)

    # 5d 变异 ①：frac 漏掉 `/leverage` ⇒ 产物级必须不等
    _orig = _C._frac_mf_expr
    try:
        _C._frac_mf_expr = lambda **kw: "b.w_leg"          # noqa: ARG005
        t_bad = render(LEGS, sizing="frac", leg_weight=NOTIONAL_R4B, leg_leverage=LEV_R4B)
    finally:
        _C._frac_mf_expr = _orig
    _, n_bad = _nominals_from_text(t_bad)
    ok("变异①：frac 漏 `/leverage` ⇒ 逐腿名义被放大杠杆倍 ⇒ 对拍必红",
       any(abs(n_bad[k] - n_w[k]) > 1e-12 for k in n_w),
       {k: (n_w[k], n_bad.get(k)) for k in n_w})

    # 5e 变异 ②：把保证金旋钮的数当名义用（漏乘杠杆）⇒ helper 必红
    _rows = [dict(r, notional_weight=r["w_leg"], diff=r["notional_frac"] - r["w_leg"])
             for r in pm["rows"]]
    ok("变异②：保证金数当名义用（漏乘杠杆）⇒ 逐腿 diff ≠ 0",
       any(abs(r["diff"]) > 1e-12 for r in _rows), _rows[:2])

    # 5f 口径与旋钮冲突 ⇒ fail-closed（不许静默换含义）
    try:
        render(LEGS, sizing="weight", leg_margin=MARGIN_R4B, leg_leverage=LEV_R4B)
        raised = False
    except ValueError:
        raised = True
    ok("`--sizing weight` + `--leg-margin`（保证金比例写进 weight）⇒ ValueError 拒生成", raised)

    # 5g `--self-test` 自证可跑（含两条负例）
    import contextlib
    import io
    _buf = io.StringIO()
    with contextlib.redirect_stdout(_buf):
        _rc = _C._self_test()
    ok("`compose.py --self-test` 4 条全过（含两条负例）", _rc == 0, _buf.getvalue()[-300:])

    # 5h **管线能力闸**：frac + weight_rebalance=True ⇒ main() 拒写（rc=1 且不留文件）
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="_adata_compose_"))
    try:
        _tgt = tmp / "crypto_magic_r4b.py"
        saved, sys.argv = sys.argv, ["compose.py", "--out", str(_tgt), "--sizing", "frac",
                                     "--leg-weight", ",".join(f"{k}={v:g}"
                                                              for k, v in NOTIONAL_R4B.items()),
                                     "--leg-leverage", ",".join(f"{k}={v}"
                                                                for k, v in LEV_R4B.items())]
        try:
            import contextlib as _cl
            import io as _io
            with _cl.redirect_stdout(_io.StringIO()), _cl.redirect_stderr(_io.StringIO()):
                rc = compose_main()
        finally:
            sys.argv = saved
        ok("管线能力闸：`--sizing frac` + weight_rebalance=True ⇒ rc=1 且**不落盘**"
           "（再平衡支只认 weight 列，frac 会静默丢掉再平衡）",
           rc == 1 and not _tgt.exists(), f"rc={rc} exists={_tgt.exists()}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    legs = [s["leg"] for s in LEGS]
    names = " + ".join(legs)

    print("== 1. 头注释的「组合组成」由 LEGS 渲染（不许写死名单）==")
    doc = docstring_of(render(LEGS))
    ok(f"头注释写明「组合组成 = {names}」且条数 = {len(LEGS)}",
       f"* 组合组成 = {names}（共 {len(LEGS)} 条腿）" in doc,
       [ln for ln in doc.splitlines() if "组合组成" in ln])
    ok("头注释**不再出现**「不进组合」这类与 LEGS 相反的固定句",
       "不进组合" not in doc, [ln for ln in doc.splitlines() if "不进组合" in ln])
    ok("每条腿都在头注释的腿清单里（`· <腿> ← <文件>` 一行一条）",
       all(re.search(rf"·\s+{re.escape(lg)}\s+←\s+", doc) for lg in legs),
       [lg for lg in legs if not re.search(rf"·\s+{re.escape(lg)}\s+←\s+", doc)])

    print("== 2. 删一条腿 ⇒ 头注释跟着变（模板写死名单就会红）==")
    short = LEGS[:-1]
    doc3 = docstring_of(render(short))
    short_names = " + ".join(s["leg"] for s in short)
    ok(f"LEGS[:-1] ⇒ 头注释写「{short_names}（共 {len(short)} 条腿）」",
       f"（共 {len(short)} 条腿）" in doc3 and f"* 组合组成 = {short_names}" in doc3,
       [ln for ln in doc3.splitlines() if "组合组成" in ln])
    ok(f"被删掉的腿「{LEGS[-1]['leg']}」不再出现在头注释的组成行",
       f"* 组合组成 = {short_names}（共 {len(short)} 条腿）" in doc3,
       [ln for ln in doc3.splitlines() if "组合组成" in ln])

    print("== 3. 注释只落 docstring：改 note 文案不影响 signals() 的 SQL ==")
    base_sql = sql_of(render(LEGS))
    patched = [dict(s, note="（判据自证：换一条 note 文案）") if s.get("note") else dict(s) for s in LEGS]
    patched_sql = sql_of(render(patched))
    ok("改 LEGS[*].note ⇒ SQL 逐字节相同（注释与交易逻辑解耦）",
       base_sql == patched_sql, f"len {len(base_sql)} vs {len(patched_sql)}")
    ok("改 note ⇒ 头注释**确实变了**（否则第 3 组前半是空判据）",
       docstring_of(render(patched)) != docstring_of(render(LEGS)))

    print("== 4. 在册生成物与 LEGS + 生成参数同源（= compose.py --check 进测试）==")
    disk = GEN.read_text(encoding="utf-8")
    m = re.search(r"生成元数据：(\{.*\})\s*$", docstring_of(disk), re.M)
    ok(f"{GEN.name} 头注释里有「生成元数据」JSON（反推参数用）", bool(m),
       "缺失 ⇒ 无法核同源")
    if not m:
        print()
        print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
        return 1
    meta = json.loads(m.group(1))
    ok("生成元数据的腿名单 == LEGS 的腿名单（顺序也一致）",
       [r["leg"] for r in meta["legs"]] == legs, [r["leg"] for r in meta["legs"]])
    cfg = {}
    ns: dict = {"__name__": "gen_probe"}
    exec(compile(disk, str(GEN), "exec"), ns)  # noqa: S102
    cfg = ns.get("CONFIG") or {}
    mp = int((cfg.get("params") or {}).get("max_positions") or 10)
    # 生成到 `_state\tmp`（run_all 已把 TMP 钉在那里）里一个**同名**文件 ⇒ 走 main() 的真链路
    import shutil
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="_adata_compose_"))
    try:
        rc, rerender = regen_from_meta(meta, mp, tmp / GEN.name)
        ok("compose.main() 重新生成 rc=0", rc == 0, rc)
        ok(f"按元数据重生成 == 磁盘 {GEN.name}（逐字节；= compose.py --check）",
           rerender == disk,
           f"len {len(rerender)} vs {len(disk)}；首个差异位置 "
           f"{next((i for i, (a, b) in enumerate(zip(rerender, disk)) if a != b), '长度不同')}")
        ok("磁盘文件的 signals() SQL == 重新生成的 SQL（交易逻辑同源）",
           sql_of(disk) == sql_of(rerender))
        # ── 🔴 2026-11-17 回归（**能变红**）──────────────────────────────────────────────
        # 病灶：腿文件 `crypto_bear_rally_fade_4h.py` 加了 `live`（部署元数据）块 +13 行 ⇒ 腿 sha 变
        # ⇒ r4b 的「生成元数据」过期 ⇒ 上面「逐字节 == 磁盘」当场红（真实发生，2026-11-17 由本套件抓到）。
        # 处置 = 重生成 r4b（只动 3 个 sha16 记号，逐行 diff 已证实）。下面两条把"只许动指纹"钉住：
        #   · 归一化 sha16 后必须逐字节相同 —— 若**交易文本**变了而有人只刷新指纹（不重生成），这条红；
        #   · 元数据里的腿 sha 必须等于腿文件**当前** sha —— 漂移要点名到腿，不能只报"整体不等"。
        def _mask_sha(t: str) -> str:
            return re.sub(r"(?<![0-9a-f])[0-9a-f]{16}(?![0-9a-f])", "<sha16>", t)
        ok("重生成与磁盘的差异**只在 sha16 指纹**（归一化后逐字节相同 ⇒ 交易文本未变）",
           _mask_sha(rerender) == _mask_sha(disk),
           "归一化后仍不等 ⇒ 腿的**交易逻辑**变了：必须重跑回测基线，不许只刷新指纹")
        import hashlib as _hl
        _drift = [f"{r['leg']}={r['file']}" for r in meta["legs"]
                  if _hl.sha256(_C._leg_path(r["file"]).read_bytes()).hexdigest()[:16] != r["sha256"]]
        ok("生成元数据的腿 sha == 腿文件当前 sha（过期要点名到腿）", not _drift, _drift)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok(f"磁盘文件的头注释写明「组合组成 = {names}」",
       f"* 组合组成 = {names}（共 {len(LEGS)} 条腿）" in docstring_of(disk),
       [ln for ln in docstring_of(disk).splitlines() if "组合组成" in ln])

    t_sizing()

    print()
    print(f"结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
