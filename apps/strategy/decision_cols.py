# -*- coding: utf-8 -*-
r"""decisions **列契约**的写入侧守卫：**被丢弃的列必须报警**（DEF-20261026-20 的 Python 半边）。

## 病灶（两半，别只修一半）

`crypto_boll_ub_4h.py` 曾在信号 SQL 里多写一列 `{sl} AS stop_loss`，而**全链路无人读它**
（Rust 三引擎 grep 全 0、`runner`/`pipeline` 无处理）⇒ 作者以为"设了 15% 硬止损"，实际
回测/实盘口径里**没有这道止损**，不报错、不告警、产物里还留着该字段。决定性证据（出单时实测）：
`sl=0.15 / 0.01 / 0.0` 三次回测**逐位相同**。

- **引擎半边**（Rust，2026-10-26 已落地）：读 decisions 时按白名单校验列集合，
  契约外的列 ⇒ `bad_args` 点名（`engine.rs` / `engine_crypto.rs` / `engine_fut.rs`）。
- **写入半边（本文件，2026-10-27 补）**：`stop_loss` 这类列**根本到不了引擎** ——
  `runner.run_to_parquet` 的 `COPY (SELECT …)` 与 `managed.write_decisions` 都只挑
  已声明列，未声明的列**在 Python 侧就被静默丢掉**。引擎的白名单再严，也看不见
  一个没写进文件的列 ⇒ 只在引擎侧校验 = **半个闭环**。

⇒ 本模块给三条写入路径一个统一判据：**「信号 SQL 的输出列 − 中间/决策列」= 被丢弃的列**，
非空就必须在 **stderr 出声**并进 **run.json / metrics.json**（`extra_cols`）。

## 为什么是"警告"不是"硬失败"（口径说明）

- **不能静默**：静默正是本单的病。所以一定有 stderr 一行 + 产物字段。
- **不做 fail-closed**：策略在信号 SQL 里算中间量（`ma20` / `ratio` / `run_hi` …）是**合法**
  写法，而且**存量里到处是**（DESCRIBE 一下任一策略的 SQL 就知道）。把它们全判错等于
  禁掉"SQL 里算中间量再投影"这一族，属**改口径**（会让一批存量策略跑不动）——
  缺陷单 §5.1 的反方考量也点了这条（"白名单可能误伤策略自定义诊断列"）。
- 真正**引擎会读、能生效**的列集合由 `SIGNAL_SQL_COLS` 声明；超出的列一律"写了也不生效"，
  所以警告文案直接说**"引擎不读"**，而不是含糊的"未知列"。

## 与 Rust / 契约校验器的关系（单一来源）

`DECISION_COLUMNS` 必须与 `scripts\v2\策略契约\契约校验.py::DECISION_COLUMNS` **逐项相同**
（那边是 decisions **文件**的白名单，本模块是 decisions **写入**的白名单）。两份都对不上时
`tests\test_decision_cols.py` 会红（`--self-test` 型的漂移钉子）；改白名单请一次改两处。

诊断列族 `c<三位数字>_*`（`c000_hold_days` / `c001_top_n` …）**是既有的人工诊断列家族**
（全仓实测仅 11 份 run 带），登记放行但**计数可见** —— 与契约校验器同一条规矩。
"""
from __future__ import annotations

import re
import sys
from collections.abc import Iterable

#: decisions **文件**契约列（与 `契约校验.DECISION_COLUMNS` 逐项相同；见模块 docstring）。
DECISION_COLUMNS: tuple[str, ...] = (
    "ts_code", "time", "action", "qty", "prio", "frac", "weight", "leverage",
    "close_frac", "reduce_only", "note", "signal", "step",
    # 契约 v8（2026-11-08 / DEF-20261108-03 腿账本）：腿标签。
    # 🔴 与 `scripts\v2\策略契约\契约校验.py::DECISION_COLUMNS` 的 `leg` **必须同项**
    # （`tests\test_decision_cols.py` 的漂移钉子盯这里）；写入侧走"列存在才落盘"，
    # 缺列时产物 schema 逐字节不变。
    "leg",
    # 契约 v9（2026-11-10 / 加密域重构 W3 的 B5）：价格触发型出场价位（仅加密，必须配 `--bar-path`）。
    # 🔴 与 `scripts\v2\策略契约\契约校验.py::DECISION_COLUMNS` 这两项**必须同项**
    # （`tests\test_decision_cols.py` 的契约漂移钉子盯这里）；`SIGNAL_SQL_COLS` 也要同步，
    # 否则策略写了却被 runner 拦掉 = 换一种形态的"装饰列"。
    "stop_px", "tp_px",
    # 契约 v10（2026-11-25 老板需求）：**订单类型与成交价建模**（仅加密引擎消费）。
    # 缺列/全 NULL ⇒ 市价单（旧行为逐位不变）；带价格列却不带 `order_type` ⇒ 引擎 bad_args。
    # 🔴 与 `scripts\v2\策略契约\契约校验.py::DECISION_COLUMNS` 这四项**必须同项**
    # （`tests\test_decision_cols.py` 的漂移钉子盯这里）；`SIGNAL_SQL_COLS` 也要同步，
    # 否则策略写了却被 runner 拦掉 = 换一种形态的"装饰列"。
    "order_type", "limit_px", "trigger_px", "tif",
)

#: **信号 SQL 真正能生效的输出列**（`runner.run_to_parquet` 的透传清单 + 三个键列）。
#: 超出的列 = 写了也不生效（引擎读不到）—— 这正是 `stop_loss` 出事的地方。
SIGNAL_SQL_COLS: frozenset[str] = frozenset({
    "ts_code", "time", "signal",
    "qty", "prio", "frac", "weight", "leverage", "close_frac", "leg",
    "stop_px", "tp_px",
    "order_type", "limit_px", "trigger_px", "tif",
})

#: 诊断列家族（策略自用的中间量；**不得**冒充风控字段 —— 同契约校验器的口径）
DIAG_COL_RE = re.compile(r"^c\d{3}_")

#: 合并环节**按设计**不落盘的列（有正当理由的丢弃，不算异常）。
#: `step` 只参与排序/去重键（`managed.merge` 的 `drop_duplicates`），引擎 `input.rs` 不读
#: —— 判据见 `tests\test_layers.py` [4] 段「产物列里没有 step」。
INTENTIONAL_DROP: frozenset[str] = frozenset({"step"})


def split_extra(cols: Iterable[str],
                consumed: Iterable[str] | None = None) -> tuple[list[str], list[str]]:
    """把列集合切成 `(语疑列, 诊断列)`。

    `consumed`：本阶段的**已消费列**（缺省 = `DECISION_COLUMNS`，即"decisions 文件口径"）。
      传 `SIGNAL_SQL_COLS` 时口径变成"信号 SQL 里哪些列真的会生效"。

    判据是**差集**：`cols − consumed − 诊断列族 − INTENTIONAL_DROP` ⇒ 这些列的结局只有
    **被丢弃**（引擎读不到）。契约列**不在**这里报警 —— 它们即使在本阶段不落盘，也是
    合法决策列（如两遍路径不落 `signal`，引擎不需要它）。
    """
    ok = {str(c) for c in (DECISION_COLUMNS if consumed is None else consumed)}
    suspect: list[str] = []
    diag: list[str] = []
    for c in map(str, cols):
        if c in ok or c in INTENTIONAL_DROP:
            continue
        (diag if DIAG_COL_RE.match(c) else suspect).append(c)
    return suspect, diag


#: 已经打过 stderr 的 `(stage, 列集合)` —— 两遍 manage 会 merge/落盘**多轮**（最多 4 轮 ×
#: 2 次剪枝重跑），同一条发现只该喊一次（否则一轮 run 刷 10 行同样的警告，人就会开始忽略它）。
_PRINTED: set[tuple[str, str]] = set()


def reset_printed() -> None:
    """清空去重表（**仅供测试**：同一进程里跑多个用例时要看到各自的警告）。"""
    _PRINTED.clear()


def warn_extra(stage: str, cols: Iterable[str],
               consumed: Iterable[str] | None = None) -> dict:
    """**唯一出口**：算差集 + 打 stderr 一行 + 返回可落产物的结构化记录。

    返回 `{"stage", "extra_cols", "diag_cols"}`；`extra_cols` 为空时**不打任何东西**
    （干净 run 的 stderr/产物与改动前一致）。`stage` 取值：
    `signals`（信号 SQL 输出）/ `merge`（两遍合并）/ `write`（落盘前最后一道）。
    同一 `(stage, 列集合)` 在一个进程里只打一次（多轮 manage 不刷屏）。
    """
    suspect, diag = split_extra(cols, consumed)
    _key = (stage, ",".join(sorted(suspect)))
    _dkey = (stage, "diag:" + ",".join(sorted(diag)))
    if diag and _dkey not in _PRINTED:
        _PRINTED.add(_dkey)
        print(f"[warn] decisions 列审计（{stage}）：诊断列 {diag} 属 `c<三位数字>_` 家族"
              f" ⇒ 引擎不读，仅供人看（放行但计数）", file=sys.stderr)
    if suspect and _key not in _PRINTED:
        _PRINTED.add(_key)
        print(f"[warn] decisions 列审计（{stage}）：列 {suspect} **不是 decisions 契约列**"
              f" ⇒ 引擎不读，写了等于失效（会被丢弃）。"
              f"若本意是风控（如 stop_loss），止损必须在 manage() 或信号 SQL 的状态机里实现；"
              f"若是诊断列请用 `c<三位数字>_` 前缀。契约列 = {list(DECISION_COLUMNS)}",
              file=sys.stderr)
    return {"stage": stage, "extra_cols": suspect, "diag_cols": diag}


def merge_audits(*audits: "dict | None") -> dict:
    """把多阶段的审计记录合并成 run.json / metrics.json 的一段（**只收非空的**）。

    产物形状（缺省**不写**键 ⇒ 干净 run 的产物 key 集不变）：
        {"extra_cols": ["stop_loss"], "extra_cols_diag": [...], "extra_cols_sites": {...}}
    `extra_cols`（缺陷单验收口径的原名）= 所有阶段里"契约外、会被丢弃"的列，去重排序。
    """
    extra: set[str] = set()
    diag: set[str] = set()
    sites: dict[str, list[str]] = {}
    for a in audits:
        if not a:
            continue
        if a.get("extra_cols"):
            extra.update(a["extra_cols"])
            sites.setdefault(a["stage"], []).extend(a["extra_cols"])
        if a.get("diag_cols"):
            diag.update(a["diag_cols"])
            sites.setdefault(a["stage"], []).extend(a["diag_cols"])
    out: dict = {}
    if extra:
        out["extra_cols"] = sorted(extra)
    if diag:
        out["extra_cols_diag"] = sorted(diag)
    if sites:
        out["extra_cols_sites"] = {k: sorted(v) for k, v in sorted(sites.items())}
    return out
