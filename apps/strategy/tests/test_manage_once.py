# -*- coding: utf-8 -*-
r"""**单轮 manage 模式**（`manage_once`）的判据（缺陷单 DEF-20261023-04 ②）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_manage_once.py
退出码 0 全过 / 1 有失败（可直接作门禁）。

## 这个模式是什么（为什么要它）

出单现场：给横截面策略加一条 12 行**标的级止损**（`for sym in ctx.held: … ctx.close(sym)`，
`managed_crypto` docstring 的原范例形态），IS 段 3 分钟能跑完，**OOS 段（351 天）>8 分钟
未完成被强杀**。而这条止损本身是有效的（强平 31 → 7 次）。

拆开看就两件事：
1. **性能**：manage 段的 `ctx.pos()` 每次调用都重建持仓表 —— 已由 2026-10-26 的
   事件级预索引修掉（178,940 次调用 / 319s → 2.2s，132.9×）；
2. **跑了几遍**：两遍管线是 `收敛轮次` ×（manage + 整段引擎回测），OOS 实测 **4 轮**
   （`stable` 第 2 轮就为 true，但 `manage_rejects=8` 永远清不了 ⇒ 打满上限继续跑）。
   对**纯减仓**（止损/止盈）的 manage 来说，后面 3 轮买的是"收敛证据"，而这个证据
   对不依赖参考态的 manage **没有意义**。

⇒ `manage_once`（CLI `--manage-once` / `--params '{"manage_once":true}'` 或策略
`CONFIG["params"]["manage_once"]`）= **只跑一遍真实本金**：
   · 锚点遍改用**真实本金 + 只买**（不再是 `--capital 1e9 / --size-fraction 1e-4` 的幻想态）；
   · `converge` 强制 1（不做收敛迭代），终跑轮不再带 `--trial`、不再白写 state。

## ⚠️ 为什么"跳过 trial 遍"不能真的"一遍都不跑"

manage 的全部决策来自 `ctx.held` / `ctx.pos`；没有持仓表 ⇒ **0 条决策**。
实测（`crypto_funding_xs`，`stop_pct=0.08`，OOS 351 天）：真去掉锚点遍，manage 决策
**690 → 0**、止损一条都不发。所以本模式的落地是「把幻想态那一遍**换成真实本金**」，
不是"省掉一遍"。

## 判据分工

- **§0/§1** 准入与开关（纯函数）：状态反馈型原语（`target_*` / `reduce`）在单轮模式下
  **拿不到收敛证据** ⇒ 花掉任何回测之前 rc=2（比两遍版更严，**不是**放宽 D1）；
- **§2** 源码级钉子：先拒后花钱 / 单轮分支里**不许**出现 1e9 幻想本金 / `converge` 强制 1 /
  终跑轮不带 `--trial` / 产物键只在启用时写；
- **§3 端到端**（真跑两次，夹具策略 2 标的 × 半年）：`manage.mode/anchor/converge_skipped`
  出现且**只有**单轮模式有；两遍版仍是 `rounds>=2` + `reference_state=trial`；
- **§4 负例端到端**：带 `target_weight` 的 manage + `manage_once` ⇒ rc=2 且点名原语。

⚠️ 夹具用**真** `ducklake_crypto`（2 标的、约 7 个月，单次 ~5-8 秒）—— 这是"模式真的接上了"
唯一可信的证据；纯打桩测不到"锚点遍到底用了哪个本金"。库不在的机器按 SKIP-判红处理
（`ADATA_XCHECK_SKIP=1` 才降级，口径同 `test_crypto_xcheck.py`）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

APP = Path(__file__).resolve().parents[2]   # <仓根>/apps（不写死盘符：门禁「跨盘一致性」D1）
sys.path.insert(0, str(APP))

from strategy.errors import BadArgs  # noqa: E402
from strategy.loader import feedback_primitive_calls  # noqa: E402
from strategy.pipeline import manage_once_guard, manage_once_requested  # noqa: E402

PASS = FAIL = 0
PIPELINE = APP / "strategy" / "pipeline.py"
#: 加密库是否就绪（端到端用例的前置）：**走统一挂载层判**，不再自带 `ducklake_crypto/catalog.db`
#: 路径常量 —— 门禁「注册表同构」把那种常量当"未登记的 lake 注册副本"判红（DEF-20261026-06 那一族）。
def _crypto_lake_ready() -> tuple[bool, str]:
    try:
        import sys as _s
        _s.path.insert(0, str(APP.parent / "scripts" / "v2"))
        import duckdb
        from lakedb import lake_attach
        con = duckdb.connect()
        con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
        lake_attach(con, "crypto", ro=True, use=True)
        con.execute("SELECT count(*) FROM kline LIMIT 1").fetchone()
        con.close()
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, f"加密库不可用（lakedb: {type(e).__name__}: {e}）"

#: 夹具：加密 1d、2 标的、20 交易日一段的方向翻转 ⇒ 半年约 10 笔开仓；manage 是**纯减仓**止损。
FIXTURE = '''# -*- coding: utf-8 -*-
"""manage_once 夹具（tests/test_manage_once.py 生成，勿手工编辑）。"""
CONFIG = {{
    "name": "{name}",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": ["crypto:BTCUSDT,ETHUSDT"],
    "period": ["20250101", "20250630"],
    # B4a（2026-11-10）：资金费口径必须显式声明（否则 pipeline 直接 BadArgs）；
    # 本用例只钉 manage_once 的**轮次语义**，资金费与它无关 ⇒ 显式关掉。
    "no_funding": True,
    "params": {{"stop_pct": 0.004, "size_fraction": 0.5, "bars_warmup_bars": 30,
                "manage_once": False}},
}}
REQUIRES = {{"bars": "crypto:1d", "warmup_bars": 5}}


def signals(ctx):
    return ctx.sql_signal("""
    SELECT ts_code, time,
           CASE WHEN (row_number() OVER (PARTITION BY ts_code ORDER BY time) / 20) % 2 = 0
                THEN 1 ELSE 0 END AS signal
    FROM bars
    """)


def manage(ctx):
{manage_body}
'''

TRIVIAL_MANAGE = """    sp = float(CONFIG["params"]["stop_pct"])
    for sym in ctx.held:
        p = ctx.pos(sym)
        if p is None:
            continue
        ep, mp = float(p["entry_price"]), float(p["mark_price"])
        if p["direction"] == "long" and mp <= ep * (1.0 - sp):
            ctx.close(sym, reason="止损")
"""


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def _depfail(msg: str) -> int:
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print(f"\n结果：PASS={PASS} FAIL={FAIL + 1} SKIP=0")
    return 1


def _write_fixture(td: Path, name: str, manage_body: str) -> Path:
    p = td / f"{name}.py"
    p.write_text(FIXTURE.format(name=name, manage_body=manage_body), encoding="utf-8")
    return p


def _run(strategy: Path, td: Path, extra: list[str]) -> tuple[int, dict]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    # 🔴 run 目录也改到临时区（2026-10-28）：原先只传了 `--report-root`，
    #    run 仍落 `工作区\回测\runs\mo_fixture_<时刻>`（实测一天 87 个），
    #    把门禁「磁盘水位」的目录数顶红。`runs_lifecycle.runs_root()` 认这个变量。
    env["ADATA_RUNS_ROOT"] = str(td / "runs")
    cmd = [sys.executable, "-m", "strategy", "backtest", "--strategy", str(strategy),
           "--start", "20250101", "--end", "20250630",
           "--report-root", str(td / "rep"), "--json"] + extra
    r = subprocess.run(cmd, cwd=str(APP), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, timeout=900)
    try:
        d = json.loads(r.stdout[r.stdout.find("{"):]) if "{" in r.stdout else {}
    except json.JSONDecodeError:
        d = {}
    return r.returncode, {"stdout": r.stdout, "stderr": r.stderr, "json": d}


def main() -> int:
    print("== 0. 开关解析 + 负对照：纯减仓 manage 不命中状态反馈型原语 ==")
    ok("默认关（pl/params 都没写）", manage_once_requested({}, {}) is False)
    ok("pl（CLI --manage-once 的落点）为真", manage_once_requested({"manage_once": True}, {}) is True)
    ok("params（--params / CONFIG 声明的落点）为真",
       manage_once_requested({}, {"manage_once": True}) is True)
    ok("显式 false 不会误开", manage_once_requested({"manage_once": False},
                                                  {"manage_once": False}) is False)
    ok("false-value trap：`\"0\"` / `\"false\"` 不许被当成真（开关静默开启 = 静默跳过收敛）",
       manage_once_requested({}, {"manage_once": "0"}) is False
       and manage_once_requested({}, {"manage_once": "false"}) is False)
    ok("字符串 `\"true\"` / `\"1\"` 认（--params 走 JSON 时常见）",
       manage_once_requested({}, {"manage_once": "true"}) is True
       and manage_once_requested({"manage_once": 1}, {}) is True)
    try:
        manage_once_requested({}, {"manage_once": "maybe"})
        ok("拼不出来 ⇒ BadArgs 点名（不猜）", False, "没有抛")
    except BadArgs as e:
        ok("拼不出来 ⇒ BadArgs 点名（不猜）", "manage_once" in str(e), str(e)[:80])
    ok("负对照：`ctx.close(sym)` 这类纯减仓不命中状态反馈型原语（止损类不会被误拒）",
       feedback_primitive_calls(TRIVIAL_MANAGE) == [], feedback_primitive_calls(TRIVIAL_MANAGE))
    ok("正对照：`ctx.target_weight(...)` 命中（判据本身有牙）",
       feedback_primitive_calls("    ctx.target_weight('BTCUSDT', 0.3)") == ["target_weight"])

    print("== 1. manage_once_guard：单轮模式不接受状态反馈型原语（fail-closed） ==")
    ok("空集合不拦（正常路径）", manage_once_guard("source", []) is None
       and manage_once_guard("runtime", []) is None)
    for stage in ("source", "runtime"):
        try:
            manage_once_guard(stage, ["target_weight", "reduce"])
            ok(f"{stage} 阶段必须抛 BadArgs", False, "没有抛")
        except BadArgs as e:
            m = str(e)
            ok(f"{stage} 阶段抛 BadArgs 且点名原语",
               "target_weight" in m and "reduce" in m and "--manage-once" in m, m[:120])
            ok(f"{stage} 阶段给出可执行处置（去掉开关 / 改 ctx.close）",
               "两遍管线" in m and "ctx.close" in m, m[:160])

    print("== 2. 源码级钉子（pipeline.py 的结构不可悄悄退化） ==")
    src = PIPELINE.read_text(encoding="utf-8", errors="replace")
    _i_guard = src.find('manage_once_guard("source"')
    _i_anchor_run = src.find('_anchor_dir = out_dir / "manage_anchor"')

    ok("能找到单轮模式的锚点块", _i_anchor_run > 0, _i_anchor_run)
    ok("🔴 先**拒**（守卫）后**花钱**（锚点回测）：guard 必须出现在锚点 _run_exe 之前",
       0 <= _i_guard < _i_anchor_run, (_i_guard, _i_anchor_run))
    # 单轮分支的**闭包**：从锚点行到同一缩进层级的 else（= 两遍分支，里面才有 1e9 幻想本金）
    _i_else = src.find("\n    else:\n", _i_anchor_run)
    blk = src[_i_anchor_run:_i_else if _i_else > 0 else _i_anchor_run + 1200]
    ok("单轮分支的锚点回测**不带**幻想本金（1e9）", "1000000000" not in blk, blk[:200])
    ok("单轮分支的锚点回测**不带**幻想仓位（--size-fraction 0.0001）", "0.0001" not in blk, blk[:200])
    ok("单轮分支用 `extra + crypto_extra`（真实本金 + 实盘约束全开）",
       "extra + crypto_extra" in blk, blk[:300])
    ok("`converge` 被强制 1（不做收敛迭代）",
       re.search(r"if _manage_once and converge != 1:", src) is not None
       and re.search(r"converge = 1", src) is not None)
    ok("终跑轮在单轮模式下不带 `--trial`/不白写 state",
       re.search(r"more_first = \(i == 0 or \(i \+ 1 < converge\)\) and not _manage_once", src) is not None)
    ok("产物键 `mode` 只在启用时写（两遍版 key 集不变）",
       re.search(r'if _manage_once:.*?_manage_block\["mode"\] = "once"', src, re.S) is not None)
    ok("`converged` 不许谎报 True（单轮模式走单独分支）",
       re.search(r"if not converged and _manage_once:", src) is not None)

    _ready, _why = _crypto_lake_ready()
    if not _ready:
        return _depfail(f"{_why} —— 单轮模式的**端到端**判据（§3/§4）无法执行")
    print("== 3. 端到端：单轮 vs 两遍（同一份策略、同参数，唯一差别 = manage_once） ==")
    with tempfile.TemporaryDirectory(prefix="_adata_manage_once_") as _td:
        td = Path(_td)
        fx = _write_fixture(td, "mo_fixture", TRIVIAL_MANAGE)
        rc1, r1 = _run(fx, td, ["--params", '{"manage_once": true}'])
        rc2, r2 = _run(fx, td, [])
        d1, d2 = (r1["json"] or {}).get("data") or {}, (r2["json"] or {}).get("data") or {}
        ok("单轮 run rc=0", rc1 == 0, r1["stderr"][-300:])
        ok("两遍 run rc=0（对照）", rc2 == 0, r2["stderr"][-300:])
        m1, m2 = d1.get("manage") or {}, d2.get("manage") or {}
        ok("🔴 单轮：`manage.mode == 'once'`", m1.get("mode") == "once", m1.get("mode"))
        ok("单轮：`rounds == 1`（不迭代）", m1.get("rounds") == 1, m1.get("rounds"))
        ok("单轮：`converged` 是 False 且 `converge_skipped` 为真（不谎报收敛）",
           m1.get("converged") is False and m1.get("converge_skipped") is True,
           (m1.get("converged"), m1.get("converge_skipped")))
        anc = m1.get("anchor") or {}
        ok("单轮：锚点是**真实本金 + 只买一遍**（不是 1e9 幻想态）",
           anc.get("kind") == "real_entries_only" and anc.get("trial_flags") is False
           and float(anc.get("capital") or 0) == 100000.0, anc)
        ok("单轮：manage 真的跑了（events > 0）", int(m1.get("events") or 0) > 0, m1.get("events"))
        ok("两遍对照：**没有** `mode` 键（既有 run 的产物 key 集不变）", "mode" not in m2, sorted(m2))
        ok("两遍对照：走了多轮（rounds >= 2）且参考态 = trial",
           int(m2.get("rounds") or 0) >= 2 and m2.get("reference_state") == "trial",
           (m2.get("rounds"), m2.get("reference_state")))
        print(f"    [留痕] 单轮 {d1.get('seconds')}s / 两遍 {d2.get('seconds')}s；"
              f"manage 决策 {m1.get('decisions')} vs {m2.get('decisions')}（剪掉的被拒决策见 rounds_detail）")
        print(f"    [留痕] rounds_detail: once={(m1.get('rounds_detail') or [])[:2]} "
              f"two={(m2.get('rounds_detail') or [])[:2]}")

        print("== 4. 负例端到端：目标仓位原语 + manage_once ⇒ rc=2 并点名 ==")
        fxb = _write_fixture(td, "mo_target_fixture",
                             "    ctx.target_weight('BTCUSDT', 0.5)\n")
        rc3, r3 = _run(fxb, td, ["--params", '{"manage_once": true}'])
        blob = (r3["stdout"] or "") + (r3["stderr"] or "")
        ok("rc=2（输入/用法错，不是内部错 3）", rc3 == 2, f"rc={rc3}")
        ok("点名 `target_weight`", "target_weight" in blob, blob[-300:])
        ok("给出处置（去掉 --manage-once）", "manage-once" in blob or "manage_once" in blob, blob[-300:])

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
