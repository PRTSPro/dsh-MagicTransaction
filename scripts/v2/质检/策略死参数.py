# -*- coding: utf-8 -*-
r"""门禁判据：**策略死参数**（DEF-20261027-09）。

问题：策略文件的 `CONFIG["params"]` 里声明的键，若在 SQL / 代码里**从不被引用**，
它就是**死参数** —— 调它不会有任何效果，但读代码的人会以为那是"可调旋钮"。
实测 `crypto_magic_r1.py` 的 `depth_prio`：`=1` 与 `=0` 生成的 signals SQL
**逐字节相同**（sha256[:16]=02f0414df46588a7），两次回测 perf **逐位相同**。

判法（**刻意保守，宁可漏报不误报**）：
- 取 `CONFIG["params"]` 的每个键；
- 数它在**整个文件**里字符串形态的出现次数（`"key"` / `'key'` / `{key}` 都算）；
- 出现 **1 次**（只有声明那一处）⇒ 死参数，判红。

为什么不用 AST 精确追踪：策略文件里的参数常经 `format(**params)` / f-string 间接消费，
AST 追踪会漏；而"字面只出现一次"是**充分条件**（真被用了至少还得写一次），
不会误报 —— 漏报（别名间接引用，如 `dp = p["depth_prio"]`）是可接受的。

退出码：0 = 无死参数；1 = 有（列出文件:键）。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_REPO = Path(__file__).resolve().parents[3]
_EXAMPLES = _REPO / "apps" / "strategy" / "examples"


#: **引擎会读**的参数名（从 `apps/strategy/*.py` 扫出来，2026-10-27 实测 113 个）。
#:
#: 🔴 为什么必须排除：策略文件声明 `leverage` / `size_fraction` / `max_positions` 之后，
#: 是**引擎**去读它们（不是策略 SQL）—— 不排除的话第一版判据把这 5 个全判成"死参数"，
#: 12 个策略文件全部误报。**误报会让这条判据被删掉**（比没有判据更坏）。
#: 漏报（某个真死参数刚好撞上引擎同名键）是可接受的代价。
ENGINE_READ = frozenset({
    "account_loop", "account_loop_segments", "allow_partial_day", "annual_days",
    "bars_warmup", "bars_warmup_bars", "capital", "close_pref", "codes", "converge",
    "converge_tol", "crypto_anchor", "defer_max", "direction", "emit_state",
    "engine_scope_days", "exclude_symbols", "exit_fill", "fees", "fill_mode",
    "funding", "funding_rate", "funding_src", "grid_sizes", "keep_inputs", "leverage",
    "liq_fee_fallback", "liq_forfeit_margin", "liq_order", "liq_partial", "liq_trigger",
    "lots", "maint_tiers", "manage_state_mode", "market", "max_combos", "max_positions",
    "no_funding", "no_liquidation", "no_roll", "no_xdxr", "params_override",
    "rebalance_tol", "risk", "roll_cost", "sell_fill", "share_of_daily_amount_max",
    "share_of_daily_amount_p50", "share_of_daily_amount_p95", "sizing_ref_rounds",
    "slippage_ticks", "snapshot_after", "snapshot_before", "taker_rate", "universe",
    "universe_mode", "violent_bar_threshold", "weight_rebalance", "xdxr",
    # 🔴 2026-11-05（REQ-20261105-24）：`notional_lev` **已从本白名单摘除** —— 引擎 2026-11-02
    #    就把它删了（老板裁决 A），策略层现 fail-closed。留着它 = 本判据替一个**已不存在**的
    #    引擎能力背锅：策略文件写了它，本判据当"引擎会读"放过 ⇒ 没人发现那文件跑不起来。
    #    （谁再写回来，本判据按"死参数"点名，`apps\strategy\tests\test_removed_params.py` 先一步判红。）
    "lev", "size_fraction",
    # 2026-10-27 实测补：这三个引擎也读（cli.py/pipeline.py/sources.py、engine_crypto.rs）
    "leverage_brackets", "symbol_filters", "liq_partial_buffer",
    # pipeline.py:1740 把它当 size_fraction 的别名读
    "pct_per_position",
})


def params_keys(tree: ast.AST) -> list[str]:
    """从 AST 取 `CONFIG["params"]` / `CONFIG = {... "params": {...}}` 的键名。"""
    keys: list[str] = []

    def from_dict(node) -> None:
        if not isinstance(node, ast.Dict):
            return
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value == "params" and isinstance(v, ast.Dict):
                for kk in v.keys:
                    if isinstance(kk, ast.Constant) and isinstance(kk.value, str):
                        keys.append(kk.value)

    for node in ast.walk(tree):
        # CONFIG["params"] = {...}  /  CONFIG = {**base, "params": {...}}
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Subscript):
                    sl = t.slice
                    if isinstance(sl, ast.Constant) and sl.value == "params":
                        from_dict(node.value)
                elif isinstance(t, ast.Name) and t.id == "CONFIG":
                    from_dict(node.value)
    return keys


def dead_params(path: Path, text: str, keys: list[str]) -> list[str]:
    """返回**只在声明处出现过一次**的键（死参数）。"""
    out = []
    for k in keys:
        if k in ENGINE_READ:
            continue                      # 引擎读的，不是死参数
        n = len(re.findall(r"""["']%s["']""" % re.escape(k), text))
        n += len(re.findall(r"""\{\.?%s\}""" % re.escape(k), text))
        n += len(re.findall(r"""\{%s[,:}]""" % re.escape(k), text))
        if n <= 1:
            out.append(k)
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="策略死参数（DEF-20261027-09）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--root", default=str(_EXAMPLES))
    ap.add_argument("--strict", action="store_true",
                    help="有死参数 ⇒ rc=1（缺省只 WARN：存量策略属于'看见它'，不是'卡住别人'）")
    a = ap.parse_args(argv)

    root = Path(a.root)
    bad: list[dict] = []
    n_files = 0
    for p in sorted(root.rglob("*.py")):
        # 退役策略（`_retired/`）不参与：它们已归档作反面证据，改它们是"动历史"
        if "_retired" in p.parts:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(text)
        except (OSError, SyntaxError):
            continue
        keys = params_keys(tree)
        if not keys:
            continue
        n_files += 1
        dead = dead_params(p, text, keys)
        if dead:
            bad.append({"rel": str(p.relative_to(_REPO)).replace("\\", "/"), "dead": dead})

    out = {"scanned_files": n_files, "dead_n": len(bad), "dead": bad,
           "note": ("判法保守：字面只出现一次 ⇒ 死参数。别名间接引用（dp = p['depth_prio']）会漏报，"
                    "但不会误报 —— 漏报可接受，误报会训练人放宽判据")}
    if a.json:
        print(json.dumps({"schema": 1, "ok": not bad, "command": "策略死参数",
                          "data": out}, ensure_ascii=False))
    else:
        print(f"扫描 {n_files} 个策略文件（有 CONFIG.params 的）")
        if bad:
            for b in bad:
                print(f"  ✗ {b['rel']}：死参数 {b['dead']}（声明了但文件里只出现一次）")
                print("     ⇒ 删掉声明，或让 SQL/代码真的读它（现状是'旋钮转不动'）")
        else:
            print("✓ 无死参数")
    # 🔴 缺省 WARN（rc=0）：价值在**列出来**，不在拦人 —— 存量策略文件的死参数
    # 要逐个判断是"删声明"还是"让它生效"，那属策略侧工作，不该卡住日更/门禁。
    # `--strict` 给"新加策略的准入门"用（配合 CI/人工，不动全量档）。
    return 0 if not bad else (1 if a.strict else 0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
