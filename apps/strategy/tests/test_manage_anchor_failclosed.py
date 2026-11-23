# -*- coding: utf-8 -*-
r"""两遍管线的**锚点 fail-closed**（缺陷单 DEF-20261022-11 / -12 的回归，D1 + D2）。

跑法：%PY% E:\A-data\apps\strategy\tests\test_manage_anchor_failclosed.py
（需要 ducklake_crypto；没有就 SKIP 掉整段，**SKIP ≠ 通过**，run_all 会把 SKIP 数打出来）

## 缺陷两条（都已实测复现，数字见缺陷单）

- **D2（-12）**：加密/期货的 `trial` 锚点 = `--capital 1e9` 的**幻想试跑** ⇒ `ctx.equity_now()`
  返回 **1e9**，而真实本金 1e5 ⇒ 目标权重型 manage 的目标差额按假权益算，rc 仍 0。
  实测：同一策略 trial 锚点下资金费只付 **57.67**，prev 锚点 **6584.74**（差 100 倍）。
- **D1（-11）**：`prev` 锚点下参考态每轮都变 ⇒ 含**连续量**的 manage（`reduce(1-tgt/cur)`）
  在「相邻两轮决策集逐位相等」这条不动点条件下**结构上不收敛**（实测 v2 策略
  `converged=false`、rounds 4/4、pruned 146→158→8→70 反复震荡），而修复前 rc 仍是 0、
  指标照出。

## 本文件钉住的判据

  ① **D2 主判据**：目标类原语 + 缺省(trial)锚点 ⇒ `BadArgs`，文案含「幻想试跑态」+ 原语名；
  ② **D2 负对照**：同一策略显式 `crypto_anchor=prev` ⇒ **不拒跑**，且产物
     `manage.primitives_used` 里看得见 `target_weight`（证明判据抓的是锚点而不是原语本身）；
  ③ **D1 主判据**（确定性夹具：`converge=1` ⇒ 按定义不可能稳定）：反馈型原语 + prev
     ⇒ `BadArgs`，文案含「未收敛」+「状态反馈型原语」；
  ④ **负对照**：只用 `ctx.close()` 止损的 manage（无状态反馈原语）⇒ prev 下**不拒跑**
     —— 判据不许把合法策略一起毙掉；
  ⑤ 静态粗筛 `loader.feedback_primitive_calls` 与运行期记录**必须一致**（前者拦在前面、
     后者兜底；两处口径分裂会一边漏一边误伤）。

夹具全部自建（临时策略文件写在自己的临时目录），**不碰 `工作区\策略_20261022\`**。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy.errors import BadArgs  # noqa: E402

PASS = FAIL = 0
# ⚠️ 路径一律**从本文件位置推**，不写盘符字面量（2026-10-23 门禁收口）：
#    写死 `E:\A-data\ducklake_crypto\catalog.db` 会被门禁「挂载硬编码收敛」判红
#    （站点 42 → 新增 2 之一），并被「注册表同构」当成"D1 未登记的 lake 注册副本"。
_ROOT = Path(__file__).resolve().parents[3]          # tests→strategy→apps→<仓根>
CRYPTO_CATALOG = _ROOT / "ducklake_crypto_v2" / "catalog.db"  # 2026-10-28 P4：crypto 库已切 v2
TMP = Path(tempfile.mkdtemp(prefix="_adata_anchor_fc_"))


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


# ---------------------------------------------------------------- 夹具策略源码
#: 信号：收盘在 MA20 上方 ⇒ 目标持多（够简单，不构成变量）
_SIG = '''
def signals(ctx):
    q = """
    WITH j AS (
      SELECT b.ts_code, b.time, b.close,
             avg(b.close) OVER (PARTITION BY b.ts_code ORDER BY b.time
                                ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma,
             row_number() OVER (PARTITION BY b.ts_code ORDER BY b.time) AS rn
      FROM bars b)
    SELECT ts_code, time, CASE WHEN rn >= 20 AND close > ma THEN 1 ELSE 0 END AS signal
    FROM j
    """
    return ctx.sql_signal(q)
'''

_HEAD = '''CONFIG = {
    "name": "%s",
    "freq": "day",
    "bars": "crypto:1d",
    "universe": ["crypto:BTCUSDT"],
    "period": ["20190912", "20261022"],
    # B4a（2026-11-10）：资金费口径必须显式声明（否则 pipeline 直接 BadArgs）。
    # 本用例只钉"锚点 + 状态反馈型原语"的 fail-closed，与资金费无关 ⇒ 显式关掉。
    "no_funding": True,
    "params": {"max_positions": 1, "size_fraction": 0.5, "vol_cap": 0.6},
}
REQUIRES = {"fields": [], "warmup_bars": 0}
'''

#: ① 目标权重型 manage（D2 的靶子）：每 37 天把敞口拉回 0.5
TARGET_MANAGE = '''
def manage(ctx):
    day = str(ctx.today)[:10]
    if (int(day[:4]) * 372 + int(day[5:7]) * 31 + int(day[8:10])) % 37 != 0:
        return
    eq = ctx.equity_now()
    cap = 0.5
    for sym in ctx.held:
        p = ctx.pos(sym)
        if p is None:
            continue
        cur = abs(float(p["size"])) * float(p["mark_price"]) / max(eq, 1e-9)
        if cur > cap * 1.2:
            ctx.reduce(sym, max(0.0, 1.0 - cap / cur), reason="再平衡缩仓")
        elif cur < cap * 0.8:
            ctx.target_weight(sym, cap, reason="再平衡补仓")
'''

#: ④ 只用 close() 止损的 manage（负对照：无状态反馈原语）
CLOSE_MANAGE = '''
def manage(ctx):
    for sym in ctx.held:
        p = ctx.pos(sym)
        if p is None or float(p["entry_price"]) <= 0:
            continue
        if p["direction"] == "long" and float(p["mark_price"]) <= float(p["entry_price"]) * 0.9:
            ctx.close(sym, reason="止损")
'''


def _write(name: str, body: str) -> Path:
    p = TMP / f"{name}.py"
    p.write_text(_HEAD % name + _SIG + body, encoding="utf-8")
    return p


def _run(strategy: Path, *, anchor: str | None, converge: int = 4,
         start: str = "20230101", end: str = "20230630", tag: str = "r"):
    from strategy.pipeline import run_backtest_pipeline
    pl = {
        "strategy": str(strategy), "bars": "crypto:1d",
        "fill_mode": "next_open", "sell_fill": "", "defer_max": 3,
        "capital": 100000.0, "converge": int(converge), "mode": "full",
        "start": start, "end": end, "report_root": None,
        "out_dir": str(TMP / f"out_{tag}"),
    }
    if anchor:
        pl["crypto_anchor"] = anchor
    return run_backtest_pipeline(pl)


def _expect_bad(desc: str, fn, needles: tuple[str, ...]) -> None:
    try:
        fn()
    except BadArgs as e:
        m = str(e)
        miss = [n for n in needles if n not in m]
        ok(desc, not miss, f"文案缺 {miss}：{m[:300]}")
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"抛了 {type(e).__name__} 而非 BadArgs：{e}")
    else:
        ok(desc, False, "没有拒跑（= 缺陷原形：rc=0 给出不可用读数）")


def main() -> int:
    print(f"（夹具目录 {TMP}）")
    tgt = _write("t_target_manage", TARGET_MANAGE)
    cls = _write("t_close_manage", CLOSE_MANAGE)
    pure = _write("t_pure_signal", "")

    # ---- ⑤ 静态粗筛 vs 运行期记录：同一夹具两侧都必须说"用了 target_weight/reduce" ----
    from strategy.loader import feedback_primitive_calls
    src = tgt.read_text(encoding="utf-8")
    c = feedback_primitive_calls(src)
    ok("⑤ 静态粗筛认出 target_weight / reduce（D2 的入口判据）",
       "target_weight" in c and "reduce" in c, c)
    ok("⑤ 负对照：只用 close() 的夹具静态粗筛为空（不许误伤）",
       feedback_primitive_calls(cls.read_text(encoding="utf-8")) == [],
       feedback_primitive_calls(cls.read_text(encoding="utf-8")))

    if not CRYPTO_CATALOG.exists():
        print("  [SKIP] ducklake_crypto 不存在 ⇒ 跳过端到端判据（①~④）")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=5")
        return 0 if FAIL == 0 else 1

    print("\n== ① D2：目标类原语 + 缺省(trial)锚点 ⇒ 必须拒跑 ==")
    _expect_bad("① trial 锚点 + target_weight ⇒ BadArgs（含「幻想试跑态」+ 原语名）",
                lambda: _run(tgt, anchor=None, tag="trial_reject"),
                ("幻想试跑态", "target_weight", "1e9"))

    print("\n== ② D2 负对照：显式 prev ⇒ 不拒跑，且产物看得见原语 ==")
    res = None
    try:
        res = _run(tgt, anchor="prev", tag="prev_ok")
        ok("② crypto_anchor=prev 同一策略能跑完（判据抓的是锚点，不是原语本身）", True)
    except BadArgs as e:
        ok("② crypto_anchor=prev 同一策略能跑完（判据抓的是锚点，不是原语本身）",
           False, f"反而被拒跑：{str(e)[:300]}")
    if res is not None:
        mg = res.get("manage") or {}
        ok("② 产物 manage.primitives_used 里有 target_weight（运行期记录生效）",
           "target_weight" in (mg.get("primitives_used") or []), mg.get("primitives_used"))
        ok("② 产物 manage.reference_state == 'real'（prev 生效，不是 trial）",
           mg.get("reference_state") == "real", mg.get("reference_state"))

    print("\n== ③ D1：反馈型原语 + prev + converge=1（按定义不可能稳定）⇒ 必须拒跑 ==")
    _expect_bad("③ 未收敛 + 状态反馈型原语 ⇒ BadArgs（含「未收敛」+「状态反馈型原语」）",
                lambda: _run(tgt, anchor="prev", converge=1, tag="nonconv_reject"),
                ("未收敛", "状态反馈型原语", "fail-closed"))

    print("\n== ④ 负对照：无状态反馈原语的 manage + prev ⇒ 不拒跑 ==")
    try:
        r2 = _run(cls, anchor="prev", converge=1, tag="close_only")
        mg2 = r2.get("manage") or {}
        ok("④ 只用 ctx.close() 的 manage + prev(converge=1) 不触发 fail-closed", True)
        ok("④ 它的 primitives_used 不含目标类原语（判据没误伤）",
           not (set(mg2.get("primitives_used") or []) & {"target_weight", "target_value",
                                                         "target_qty", "target_notional"}),
           mg2.get("primitives_used"))
    except BadArgs as e:
        ok("④ 只用 ctx.close() 的 manage + prev(converge=1) 不触发 fail-closed",
           False, f"被误伤：{str(e)[:300]}")

    print("\n== ⑤ 纯信号策略（无 manage）不受影响 ==")
    try:
        r3 = _run(pure, anchor="prev", tag="pure")
        ok("⑤ 无 manage 的策略照跑（两遍路径都不进）", (r3.get("manage") is None), r3.get("manage"))
    except BadArgs as e:
        ok("⑤ 无 manage 的策略照跑（两遍路径都不进）", False, f"被误伤：{str(e)[:200]}")

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    # 2026-11-18（DEF-20261113-17）：本用例在 `_state\tmp` 里 mkdtemp 却从不清理 ⇒ 每跑一次
    # 留一个 `_adata_anchor_fc_*` 目录（受限会话下这些目录还会被沙箱 ACL 锁死、事后删不掉，
    # 实测攒到 306 个、`磁盘水位`/门禁的 `acl_denied` 因此长期非 0）。`ignore_errors=True`
    # 是有意的：删不掉（ACL 拒读）时不掩盖测试结论，只保证"能删的当场删掉"。
    try:
        sys.exit(main())
    finally:
        import shutil
        shutil.rmtree(TMP, ignore_errors=True)
