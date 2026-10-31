# -*- coding: utf-8 -*-
r"""CLI **帮助即接口** 的结构判据（2026-10-31 新增）。

## 为什么（一次真实事故）

2026-10-31 生产模式跑「Magic R1B 2026 回测」时，为了做**成本敏感性**在
`strategy backtest --help` 里 grep `slip|taker|maker|cost|liq`，**一个字都没有** ⇒ 据此判定
"加密成本开关不存在"，转而去读 `sim_core`/`pipeline.py`/`cli.py` 源码找路 —— **空转 13 步**。
真相：这三个旗标（`--taker-rate/--maker-rate/--slippage`）**解析器一直在收**，只是
`USAGE`（= `--help` 的唯一来源）漏写了。

实测那次缺口：`_backtest` 接受 **44** 个旗标，`USAGE` 漏了 **20** 个（`--liq-order` 也在里面
—— 容器体检的 `REQUIRED_BACKTEST_FLAGS` 要求的正是它，本机 help 却查不到）。

## 判据（本套件钉死，改回去就红）

1. `_backtest` / `_verdict` 源码里出现的**每一个** `--flag` 都必须能在 `cli.USAGE` 里找到；
2. 一组"必须可发现"的旗标（成本/杠杆/JSON 落盘/水位）逐个断言在 `--help` 输出里；
3. 每个 `KNOWN_SUBCOMMANDS` 都必须有 USAGE 块（`_sub_usage` 抽得到）—— 否则
   `xxx --help` 会打印"未知子命令"，把"问帮助"变成"你敲错了"。

跑法：`python apps/strategy/tests/test_cli_help_coverage.py`（纯静态，不碰库、不跑回测）。
"""
from __future__ import annotations

import inspect
import re
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

# 不写死盘符（门禁「跨盘一致性」D1）：按本文件位置推出仓根
APP = Path(__file__).resolve().parents[2]          # <仓根>/apps
sys.path.insert(0, str(APP))

from strategy import cli  # noqa: E402

FAILS: list[str] = []


N_CHECK = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global N_CHECK
    N_CHECK += 1
    if cond:
        print(f"  [OK] {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        FAILS.append(name)


#: 必须能被 `--help` 发现的高价值旗标 —— 每一条都对应过一次"能力明明在、以为不在"的误判。
MUST_BE_DISCOVERABLE = (
    # 加密成本（做成本敏感性唯一可走的路：5m 域不能用 strategy stress）
    "--taker-rate", "--maker-rate", "--slippage", "--exit-fill",
    # 杠杆/强平口径
    "--leverage", "--maint-tiers", "--liq-order", "--liq-fee-rate",
    # 交付读数 / 不是 stdout 抓 JSON
    "--json-out",
    # 不用先手查水位
    "--end", "latest",
    # 中间件与状态三件套
    "--emit-state", "--keep-inputs", "--bars-intraday",
)


def flags_in(func) -> list[str]:
    src = inspect.getsource(func)
    return sorted(set(re.findall(r'"(?P<f>--[a-z0-9-]+)"', src)))


def main() -> int:
    print("[1] 解析器接受的旗标 ⊆ USAGE（= --help 的唯一来源）")
    for func, name in ((cli._backtest, "_backtest"), (cli._verdict, "_verdict")):
        flags = flags_in(func)
        missing = [f for f in flags if f not in cli.USAGE]
        check(f"{name}：{len(flags)} 个旗标全在 USAGE", not missing,
              f"漏 {len(missing)} 个：{missing}")
    # 兜底口径：两个子命令加起来的旗标总数（防止有人把解析表挪进别的函数后本判据失明）
    total = len(set(flags_in(cli._backtest)) | set(flags_in(cli._verdict)))
    check(f"旗标总数 ≥ 45（现量 {total}；少于它说明解析表被搬走了）", total >= 45)

    print("\n[2] 高价值旗标必须能 --help 看到")
    for frag in MUST_BE_DISCOVERABLE:
        check(f"help 含「{frag}」", frag in cli.USAGE)

    print("\n[3] 每个子命令都有 USAGE 块（--help 不许答成「未知子命令」）")
    for sub in cli.KNOWN_SUBCOMMANDS:
        label, block = cli._sub_usage(sub)
        check(f"{sub} 有用法块", bool(block))

    print("\n" + ("全部通过" if not FAILS else f"失败 {len(FAILS)} 项：{FAILS}"))
    # run_all.py 的契约：每个套件必须打一行 `结果：PASS=… FAIL=… SKIP=…`（否则判红）
    print(f"结果：PASS={N_CHECK - len(FAILS)} FAIL={len(FAILS)} SKIP=0")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
