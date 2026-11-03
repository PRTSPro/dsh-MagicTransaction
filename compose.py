# -*- coding: utf-8 -*-
r"""compose.py —— 把「独立腿策略文件」编成组合策略文件（Magic R4 的生成器）。

## 为什么需要它（不是"再写一个复制品"）

策略文件在**受限命名空间**执行（`loader.py::_ALLOWED_BUILTINS` 不含 `open`/`__import__`）
⇒ 组合策略在**运行期不可能** import / 读腿文件 ⇒ "组合层引用腿文件"只能落在**构建期**：

    腿文件（唯一真源） --compose.py--> crypto_magic_r4.py（组合文件，带来源指纹）

组合文件头部写入每条腿的 `文件名@sha256`；`--check` 会用腿文件的**当前内容**重新渲染并与磁盘比对，
不一致即 rc=1 ⇒ **腿改了而组合没重生成 ⇒ 判红**（这就是"防漂移"的判据，替代"复制后互不同步"）。

## 用法

  python apps\strategy\compose.py --out <组合文件路径>            # 生成/覆盖
  python apps\strategy\compose.py --check --target <组合文件>      # 漂移检测（rc=1 = 需重生成）

## 口径约定（写死，别在组合层随手改）

* 腿的 SQL 一律由 `signals(fake_ctx)` 捕获 —— 与单腿回测**同一条 SQL**，不重写、不投影；
* 跨腿优先级 = `leg_prio + 腿内 prio`，**prio 升序 = 优先**（引擎 `engine_crypto.rs` 的 `total_cmp` 正序）；
* 每个 (ts_code, time) 只输出一行：有腿持仓 ⇒ 取优先级最高那条；没有任何腿持仓 ⇒ **显式 0**
  （缺席 ≠ 平仓，引擎不会自己平 —— 这是 D 组缺陷的原形，必须显式写 0）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]          # E:\A-data
CRYPTO = ROOT / "apps" / "strategy" / "examples" / "crypto"

#: 组合声明 = 唯一需要人维护的地方（腿文件路径 + 预算 + 跨腿优先级）
#: ⚠️ `weight` 是**该腿单笔目标权重（名义/权益）**，组合层的预算就是它；
#:    `prio` 越小越优先（跨腿抢槽时按这个排）。
LEGS = [
    # budget = 该腿单笔**目标名义/权益**（调度层的预算，不继承腿文件自己的 weight/frac —— 腿的量纲各不相同：
    #          布林腿输出 weight=名义/权益，做空腿输出 frac=保证金比例，混用会直接算错 gross）
    {"leg": "sh",    "file": "crypto_bear_rally_fade_4h.py", "budget": 0.10, "prio": -1000.0},
    {"leg": "lb",    "file": "crypto_boll_lb_4h.py",         "budget": 0.10, "prio": -100.0},
    {"leg": "panic", "file": "crypto_panic_4h.py",           "budget": 0.10, "prio": 0.0},
    # 上轨 v2：单腿夏普 0.855（<1.00）但**进组合后把组合夏普从 2.263 提到 2.51**（分散价值）；
    # 2026-11-01 轮4 定稿：预算减半到 0.04（它是 16~20h 无止损持有，是 MDD 的主要来源：
    # 0.08→0.04 使全窗 MDD 17.34%→15.12%，收益 598.73%→502.76%，仍高于 R3 的 485.01%）。
    {"leg": "ub", "file": "crypto_boll_ub_4h_v2.py", "budget": 0.04, "prio": 100.0,
     "note": "单腿夏普 0.855（< 1.00），但组合内分散价值把组合夏普 2.263→2.51 ⇒ **在组合内**"
             "（2026-11-01 轮4 定稿；`LEGS` 缺省预算 0.04，本文件实际预算见上方资金配置表）"},
]

#: `LEGS[*]["note"]` = 逐腿取舍备忘（**只进生成文件的头注释**，不参与任何计算）。
#: 为什么放在 LEGS 而不是模板里：腿名单与"这条腿为什么在组合里"必须**同源** ——
#: 2026-11-03 修的真缺陷：模板里曾硬编码「缺省组合 = sh + lb + panic（ub 不进组合）」，
#: 而 LEGS 早已把 ub 加进组合（2026-11-01 轮4）⇒ 生成文件的头注释与文件实际组成**相反**，
#: 差点让人据此把正确 run 判废。现在名单/条数/备忘**全部从 LEGS 生成**，增删腿自动同步。


class _Capture:
    """假 ctx：把腿策略 `signals(ctx)` 生成的 SQL **文本**截下来（不执行）。"""

    def __init__(self) -> None:
        self.sql: str | None = None

    def sql_signal(self, sql: str) -> str:      # 腿文件里唯一的 ctx 用法
        self.sql = sql
        return sql


def load_leg(fn: str, param_over: dict | None) -> tuple[str, dict, str]:
    """执行腿文件（与 loader 同款受限方式，但不带引擎），返回 (sql, CONFIG, sha256)。"""
    path = CRYPTO / fn
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    ns: dict = {"__builtins__": {"abs": abs, "min": min, "max": max, "len": len, "range": range,
                                 "int": int, "float": float, "str": str, "bool": bool,
                                 "round": round, "list": list, "dict": dict, "set": set,
                                 "tuple": tuple, "enumerate": enumerate, "zip": zip,
                                 "sorted": sorted, "sum": sum, "any": any, "all": all,
                                 "isinstance": isinstance, "print": print, "ValueError": ValueError},
            "pd": pd, "np": np}
    exec(compile(raw.decode("utf-8"), str(path), "exec"), ns)   # noqa: S102 —— 本仓策略文件的既定执行方式
    cfg = ns["CONFIG"]
    if param_over:
        for k, v in param_over.items():
            if k not in cfg["params"]:
                raise SystemExit(f"[compose] {fn}: 参数 {k} 未在 CONFIG.params 里声明（防拼错）")
            cfg["params"][k] = v
    cap = _Capture()
    ns["signals"](cap)
    if not cap.sql:
        raise SystemExit(f"[compose] {fn}: signals() 没有产出 SQL")
    return cap.sql.strip(), cfg, sha


def render(legs: list[dict], budget_scale: float = 0.85, max_positions: int = 10,
           vol_target: float = 0.0, pd_brake: float = 0.0, pd_scale: float = 0.5,
           margin_frac: float | None = None, leverage_override: int | None = None,
           leg_margin: dict[str, float] | None = None,
           leg_leverage: dict[str, int] | None = None,
           leg_params: dict[str, dict] | None = None,
           bars_start: str | None = None) -> str:
    """`leg_params`：**组合级**覆盖某条腿的 CONFIG.params（键必须已声明，防拼错）。

    为什么需要它（2026-11-02 实测）：腿参数的最优值可能取决于**组合的定仓口径** ——
    `crypto_bear_rally_fade_4h` 的 `hold_bars` 在 r4b（frac×杠杆、名义 30%）下 40 根更好
    （回撤 −39.17%→−32.43%，年化只降 2.8pp），但在 r4（weight、名义 8.5%）下 120 根更好
    （40 根会把年化从 118.73% 打到 77.91%）。腿文件只能有一个缺省值 ⇒ 差异必须由组合声明。

    `bars_start`（2026-11-03，REQ-20261103-10）：**绝对装载起算点**，缺省 `None` = 不声明
    （⇒ 生成物逐字节与旧版相同，既有组合文件的 `--check` 不受影响）。为什么要它：
    腿 SQL 里「N 根日龄」这类门槛用的是 `row_number()`（**本轮装载窗口内**的行号），而组合
    只前伸 `bars_warmup_bars` 根 ⇒ 门槛实际变成「起跑点 + (N − 前伸) 根」。钉住绝对起算点后
    该行号 = 「自 <起算日> 起的绝对行号」⇒ **同一段行情在任何回测窗口里判定一致**（子窗 = 全窗段）。
    ⚠️ 它是**校准常量**（当前值 = 锚点 run 的实际装载起点），**改它 = 改行为**；它**不等于**
    「真实上市年龄」——那个要用装配层的 `age_bars`（口径先例见 `crypto_magic_r3`）。
    """
    #: 归一成 8 位日期（`2023-09-20` / `2023/09/20` 都接受）；空/None = 不声明
    _bs = (str(bars_start).strip().replace("-", "").replace("/", "")
           if bars_start not in (None, "") else "")
    if _bs and not (_bs.isdigit() and len(_bs) == 8):
        raise ValueError(f"bars_start 须为 8 位日期（YYYYMMDD），得到 {bars_start!r}")
    parts, metric_rows, warmup = [], [], 0
    #: 合并后的 `crypto_columns`：**只有腿的 SQL 真的引用了该列才声明**
    #  （2026-11-02）为什么不能盲合并：实盘 magic 引擎的 bars 只有 OHLCV，没有资金费；
    #  腿文件里 `crypto_columns` 是静态声明（不管闸开关都在），盲合并会让"闸关闭"的组合
    #  仍去要求 `funding_3d` ⇒ 部署闸门在**编译期**就报 `column not found`，连关掉闸都上不了线。
    _cc_used: set[str] = set()
    for spec in legs:
        _po = (leg_params or {}).get(spec["leg"])
        sql, cfg, sha = load_leg(spec["file"], _po)
        for _c in (cfg.get("crypto_columns") or []):
            if str(_c) in sql:            # 列名出现在本腿 SQL 文本里 = 真的要用
                _cc_used.add(str(_c))
        p = cfg["params"]
        lev = float(p.get("leverage", p.get("lev", 1.0)))
        if leg_leverage and spec["leg"] in leg_leverage:
            lev = float(int(leg_leverage[spec["leg"]]))     # 每腿杠杆（老板 2026-11-02：逐腿不同）
        elif leverage_override is not None:   # 统一覆盖逐腿值
            lev = float(leverage_override)
        warmup = max(warmup, int(p.get("bars_warmup_bars", 0) or 0))
        _b = (float(leg_margin[spec["leg"]]) if leg_margin and spec["leg"] in leg_margin
              else float(spec["budget"]) * budget_scale)
        metric_rows.append({"leg": spec["leg"], "file": spec["file"], "sha256": sha[:16],
                            "budget": round(_b, 6), "leverage": lev, "prio": spec["prio"]})
        sep = "" if not parts else ","      # 第一个 CTE 不能有前导逗号
        parts.append(f"""
    -- ═══ 腿「{spec['leg']}」 ← {spec['file']}@{sha[:16]}（调度层预算 budget={spec['budget']} 名义/权益 · 跨腿 prio={spec['prio']}）
    {sep} {spec['leg']}_s AS (
{sql}
    )""")

    # 杠杆：`--leg-leverage`（逐腿）> `--leverage`（统一）> 腿自己的逐行值
    for _r in metric_rows:
        if leg_leverage and _r["leg"] in leg_leverage:
            _r["lev_expr"] = str(int(_r["leverage"]))
        elif leverage_override is not None:
            _r["lev_expr"] = str(int(leverage_override))
        else:
            _r["lev_expr"] = "coalesce(leverage, 1.0)"
    union = "\n    UNION ALL\n".join(
        f"""    SELECT '{r['leg']}' AS leg, ts_code, time, signal,
           CAST({r['budget']} AS DOUBLE) AS w_leg,
           CAST({r['prio']} + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST({r['lev_expr']} AS DOUBLE) AS leverage
    FROM {r['leg']}_s""" for r in metric_rows)

    vt_sub = repr(float(vol_target))
    _meta_obj: dict = {"legs": metric_rows, "warmup": max(warmup, 800),
                       "leg_params": {k: v for k, v in (leg_params or {}).items()}}
    if _bs:
        # 只在真声明时进元数据 ⇒ 未声明组合的生成物逐字节不变（`--check` 不受影响）
        _meta_obj["bars_start"] = _bs
    meta = json.dumps(_meta_obj, ensure_ascii=False)

    # 🔴 2026-11-02：`crypto_columns` 合并（老板令「改信号结构」轮）。
    #    腿文件可以声明额外派生列（`funding_<N>d` / `funding_last` / `funding_n` / `age_bars` / `qv_pct`），
    #    由 `sources.py` 的 `materialize_bars_lake` 以 **as-of（严格 < cut）** 拼进 bars 视图 ⇒ 防前视。
    #    组合文件必须把这些列**合并声明**（pipeline 从 `CONFIG["crypto_columns"]` 取），
    #    否则腿 SQL 引用 `funding_3d` 会直接报「列不存在」。
    #    先例：`crypto_magic_r3.py` 手写声明 `["age_bars"]`；本函数此前**不支持**，故补上。
    #    ⚠️ 只在**腿 SQL 真的引用**时才声明（`_cc_used`）—— 见循环里的说明。
    _cc = _cc_used
    _cc_line = ('    "crypto_columns": %s,\n' % json.dumps(sorted(_cc))) if _cc else ""

    # 腿间资金配置表（老板 2026-11-02 口径：保证金 × 杠杆 = 名义）
    # 为什么写进 docstring：这是"这个文件到底是什么配置"的唯一可读说明；
    # 手改生成文件会在下次 compose 时被覆盖 ⇒ 必须由模板产生。
    _alloc = "\n".join(
        "  | %-6s | %-38s | %6.3f%% | %dx | %6.1f%% |" % (
            r["leg"], r["file"], r["budget"] * 100,
            int(float(r["lev_expr"])) if str(r["lev_expr"]).lstrip("-").isdigit() else 1,
            r["budget"] * (float(r["lev_expr"]) if str(r["lev_expr"]).lstrip("-").isdigit() else 1.0) * 100)
        for r in metric_rows)
    _tot_frac = sum(r["budget"] for r in metric_rows)
    _tot_nom = sum(r["budget"] * (float(r["lev_expr"]) if str(r["lev_expr"]).lstrip("-").isdigit() else 1.0)
                   for r in metric_rows)

    # 🔴 头注释里的「组合组成」必须**从 LEGS 生成**（2026-11-03 修的真缺陷）：
    #    此前模板硬编码了「缺省组合 = sh + lb + panic（上轨 v2 夏普 0.855 < 1.00 ⇒ 不进组合）」，
    #    而 LEGS 从 2026-11-01 轮4 起就**含 ub** ⇒ 生成文件的头注释与文件实际组成相反，
    #    人照着读会把一个正确的 run 判成"用了不该用的腿"。现在条数/名单/逐腿备忘都从
    #    `metric_rows`（= LEGS × 覆盖参数的实际渲染结果）与 `LEGS[*]["note"]` 取，
    #    增删腿只改 LEGS 一处，头注释自动跟着变。
    _n_legs = len(metric_rows)
    _leg_names = " + ".join(r["leg"] for r in metric_rows)
    _notes = [f"  * `{s['leg']}`：{s['note']}" for s in legs if s.get("note")]
    _leg_notes = (
        "* 逐腿取舍备忘（来自 `compose.py::LEGS` 的 `note`；"
        "**预算以上方资金配置表为准**）：\n" + "\n".join(_notes) + "\n"
    ) if _notes else ""

    # 🔴 2026-11-03（REQ-20261103-10 / DEF-20261103-20）：**绝对装载起算点**。
    #    为什么必须由组合层声明：腿 SQL 的「N 根日龄」门槛（如 sh 的 `rn >= 2400` = 400 天）
    #    数的是**本轮装载窗口内**的 `row_number()`，而组合只前伸 `bars_warmup_bars` 根 ⇒
    #    门槛实际变成「起跑点 + (N − 前伸) 根」。实测（r4b，4h）：全窗 800 根前伸 ⇒ 门槛
    #    2024-10-24 放行、腿正常交易；2026 子窗（起点 2026-01-01）⇒ 门槛 2026-09-24 才放行、
    #    **整窗 0 信号**，而所有 2026 的合格事件都在 2026-07 之前 ⇒ 子窗读数作废。
    #    钉住绝对起算点后 `t0_eff = min(t0 − warmup, bars_start)` 与窗口无关 ⇒ 子窗 = 全窗段。
    _bs_line = f'    "bars_start": "{_bs}",\n' if _bs else ""
    _bs_notes = (
        f"* 🔴 **绝对起算点 = `CONFIG.bars_start = “{_bs}”`（校准常量，勿随手改）**\n"
        f"  · 为什么有它：腿 SQL 的「N 根日龄」门槛用 `row_number()` = **本轮装载窗口内**的行号；\n"
        f"    不钉起算点时它的含义随回测窗口漂移（门槛放行日 = 起跑点 + (N − 前伸根数) 根）。\n"
        f"  · 钉住后该行号 = 「自 {_bs} 起的绝对行号」⇒ **同一段行情在任何窗口里判定一致**\n"
        f"    （子窗 = 全窗同段；判据 `apps/strategy/tests/test_sh_age_gate_window.py`）。\n"
        f"  · ⚠️ 它**不等于真实上市年龄**（真实年龄要用装配层的 `age_bars`，先例见 `crypto_magic_r3`）；\n"
        f"  · ⚠️ **改这个常量 = 改行为**（会改变全窗读数，须老板拍板）；\n"
        f"  · ⚠️ 数据/锚点变化后它需要**重新校准**（当前值 = 锚点 run\n"
        f"    `20261103_224622_20240201-20261030_full` 的实际装载起点附近）。\n"
    ) if _bs else ""

    _out = f'''# -*- coding: utf-8 -*-
"""crypto_magic_r4.py —— Magic R4：**生成文件，勿手改**。

由 `apps/strategy/compose.py` 从下列腿文件生成（每条腿 = 一个独立策略文件，本文件只做组合）：
（2026-11-02 质检轮：路径分隔符改 `/` —— 旧模板写的是反斜杠路径，落到生成文件的
 **非 raw docstring** 里就成了无效转义（反斜杠 + s），`文本完整性` R1/R2/R3 判红，
 且每次 import 抛 SyntaxWarning 顶掉门禁结论列。见 IMP-20261102-02。）

{chr(10).join('  · ' + r['leg'].ljust(6) + ' ← ' + r['file'] + ' @ ' + r['sha256'] for r in metric_rows)}

## 腿间资金配置（保证金 frac = 每个持仓的保证金/权益；杠杆 = 交易所整数杠杆；名义 = frac × 杠杆）

  | 腿      | 腿文件                                   | 保证金 frac | 杠杆 | 每笔名义 |
  |:--|:--|--:|:--:|--:|
{_alloc}
  | **合计** |                                          | **{_tot_frac * 100:.2f}%** | — | **{_tot_nom * 100:.1f}%** |

⚠️ `frac` 是**每个持仓**的保证金比例 ⇒ 同一腿可同时持多仓，组合保证金占用会叠加
（是否够用看产物 `crypto.book.margin_peak`，>1.0 表示靠拒单截断）。

## 架构（老板 2026-11-01 定的分工）

* **信号层** = 各腿文件：决定"买什么"（方向 + 腿内优先级 + 目标权重）。SQL 由各腿自己的 `signals()` 产出，
  本文件**逐字拼接**、不重写 —— 所以腿改了必须重跑 `compose.py`，`--check` 会判红。
* **调度层** = 本文件的 `u/best/out_rows` 三段：决定"何时买/买多少"（跨腿优先级、预算缩放、
  每个 bar 只留一个目标、没有腿持仓时**显式写 0**）。

## 🔴 自包含（老板 2026-11-02 硬约束）

本文件**运行期零依赖**：不 import、不读文件、不用 `__file__`；腿的 SQL 已逐字内联。
部署只传这一个 `.py`（`远端实盘.py deploy-strategy`）。判据 = 门禁「策略契约」域 ④。
⚠️ **构建期**依赖腿文件（重新生成时要读），那是 compose 的事，与部署无关。

## 口径

* 栅格 = crypto:4h（{_n_legs} 条腿全是 4h 原生 ⇒ **没有投影层**，这是 R3 那堆 `bend`/`桶末根` 规则的替代品）
* 跨腿优先级：`prio` 升序 = 优先（引擎 `engine_crypto.rs` 的 `total_cmp` 正序）；
* 组合组成 = {_leg_names}（共 {_n_legs} 条腿）—— **本行由 `compose.py::LEGS` 生成**，增删腿自动同步（别再手写腿名单）
{_leg_notes}{_bs_notes}* 生成元数据：{meta}
"""

CONFIG = {{
    "name": "crypto_magic_r4",
    "market": "crypto",
    "desc": "Magic R4 · 生成式组合（4h 原生、单层恐慌、PIT 池）：信号层=腿文件，调度层=本文件",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20240201", "20261030"],
    "funding": "live",
{_bs_line}{_cc_line}    "universe": ["{"__POOL__"}"],
    "params": {{
        # 前伸：取各腿最大 SQL 窗口（sh 的 MA300）与 400 的较大者 ⇒ 杜绝"窗口函数短窗估计"
        "bars_warmup_bars": {max(warmup, 800)},
        "trade_start": "2024-02-01",
        "max_positions": {max_positions},
        "leverage": 2.0,
        "rebalance_tol": 0.005,
        "weight_rebalance": True,
    }},
}}

REQUIRES = {{"fields": [], "warmup_bars": 0}}


def signals(ctx):
    sql = """WITH{''.join(parts)},
    -- ── 调度层 ①：合并成候选集（每腿每 bar 一行）──
    u AS (
{union}
    ), mkt_ret AS (
      -- 调度层的"风险预算"输入：全池逐 bar 平均收益 → 20 根滚动波动 + 等权指数（用于回撤刹车）
      SELECT time, stddev_samp(mr) OVER (ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS vol,
             1.0 + sum(mr) OVER (ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS idx
      FROM (
        SELECT time, avg(r) AS mr FROM (
          SELECT ts_code, time, close / NULLIF(lag(close) OVER (PARTITION BY ts_code ORDER BY time), 0) - 1.0 AS r
          FROM bars
        ) t GROUP BY time
      ) s
    ), mkt_dd AS (
      SELECT time, vol, idx / max(idx) OVER (ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) - 1.0 AS pdd
      FROM mkt_ret
    ), live_sig AS (
      SELECT * FROM u WHERE signal <> 0
    ), best AS (
      -- 同一个 (标的, bar) 只留一个：prio 越小越优先（与引擎一致）
      SELECT *, row_number() OVER (PARTITION BY ts_code, time ORDER BY prio ASC, leg) AS rn FROM live_sig
    ), out_rows AS (
      -- 🔴 **开仓腿一律用 `frac` + `leverage`**（老板 2026-11-02 裁决 A：投多少保证金 × 加几倍）：
      --   引擎侧 `保证金 = 权益 × frac`、`名义 = 保证金 × 杠杆` ⇒ 名义/权益 = 原 w_leg×缩放。
      --   两种写法名义完全等价（`frac = w_leg_eff / leverage`），但**说人话**只需一个乘号。
      SELECT b.ts_code, b.time, b.signal,
             __MF__
               * CASE WHEN __VT__ > 0 AND v.vol IS NOT NULL AND v.vol > 0
                      THEN least(1.0, greatest(0.35, __VT__ / v.vol)) ELSE 1.0 END
               * CASE WHEN __PDB__ > 0 AND v.pdd IS NOT NULL AND v.pdd < -(__PDB__) THEN __PDS__ ELSE 1.0 END
               AS frac,
             CAST(NULL AS DOUBLE) AS weight,
             b.prio, b.leverage
      FROM best b LEFT JOIN mkt_dd v ON v.time = b.time WHERE b.rn = 1
      UNION ALL
      -- ── 调度层 ②：本 bar 没有任何腿想法 ⇒ **目标权重 ≈ 0**（`weight` = 目标语义：清了就平；
      --    `frac` 是"开仓/加仓多少保证金"，**没有平仓语义** ⇒ 平仓这一路必须留 weight）──
      SELECT u.ts_code, u.time, 0 AS signal, CAST(NULL AS DOUBLE) AS frac,
             0.000001 AS weight, 9.0 AS prio, u.leverage
      FROM (SELECT DISTINCT ts_code, time, leverage FROM u) u
      WHERE NOT EXISTS (SELECT 1 FROM live_sig s WHERE s.ts_code = u.ts_code AND s.time = u.time)
    )
    -- 两列都在、但**每行只填一列**（开仓 → frac；平仓 → weight）⇒ 满足"定仓只许一列"的策略层闸
    SELECT ts_code, time, CAST(signal AS INTEGER) AS signal, frac, weight, prio, leverage
    FROM out_rows ORDER BY time, ts_code
    """
    return ctx.sql_signal(sql)
'''
    if leg_margin:
        # 每腿保证金各自独立（腿内分配）：`w_leg` 已按腿填成该腿的保证金比例 ⇒ frac 直接取它
        _mf = "b.w_leg"
    elif margin_frac is not None:
        _mf = f"CAST({float(margin_frac)} AS DOUBLE)"
    else:
        _mf = "b.w_leg / greatest(b.leverage, 1.0)"
    return (_out.replace("__MF__", _mf).replace("__VT__", vt_sub)
                 .replace("__PDB__", repr(float(pd_brake)))
                 .replace("__PDS__", repr(float(pd_scale))))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(CRYPTO / "crypto_magic_r4.py"))
    ap.add_argument("--vol-target", type=float, default=0.0, help="波动率目标（0=关）：高波动时按 target/vol 缩仓，下限 0.35")
    ap.add_argument("--max-positions", type=int, default=10)
    ap.add_argument("--budget-scale", type=float, default=0.85, help="调度层预算缩放（把峰值名义压到 ≤1.0）")
    ap.add_argument("--check", action="store_true", help="只做漂移检测（rc=1 = 需重生成）")
    ap.add_argument("--margin-frac", type=float, default=None,
                    help="每腿保证金占权益比例（老板口径：先定投多少钱）——给了它就用 frac 定仓")
    ap.add_argument("--leg-margin", default=None,
                    help="每腿保证金比例，逗号分隔：sh=0.12,lb=0.10,panic=0.14,ub=0.04"
                         "（腿内分配用；给了它就忽略 --margin-frac/--budget-scale）")
    ap.add_argument("--leg-leverage", default=None,
                    help="每腿杠杆（整数），逗号分隔：sh=2,lb=3,panic=1,ub=1（逐腿不同时用它）")
    #: 绝对装载起算点（REQ-20261103-10）：缺省 None = 不声明（生成物逐字节与旧版相同）。
    #: 为什么需要：腿 SQL 的「N 根日龄」门槛数的是**装载窗口内**行号 ⇒ 门槛随回测窗口漂移
    #: （2026 子窗实测 0 信号）。钉住绝对起算点 ⇒ 门槛窗口无关、子窗 = 全窗段。
    ap.add_argument("--bars-start", default=None, metavar="YYYYMMDD",
                    help="绝对装载起算点（8 位日期）；缺省不声明。⚠️ 校准常量，改它=改行为")
    ap.add_argument("--leg-params", default=None,
                    help="**组合级**覆盖某条腿的 CONFIG.params，逗号分隔「腿:键=值」：sh:hold_bars=40"
                         "（腿参数最优值可能随定仓口径变；缺省=用腿文件自己的值）")
    ap.add_argument("--leverage", type=int, default=None,
                    help="统一交易所杠杆（整数旋钮）：名义 = 权益×frac×杠杆")
    ap.add_argument("--target", default=str(CRYPTO / "crypto_magic_r4.py"))
    a = ap.parse_args()

    pool = (ROOT / "工作区" / "Magic腿分析_20261101" / "_pool58.txt").read_text(encoding="utf-8").strip()
    _legm = None
    if a.leg_margin:
        _legm = {}
        for part in a.leg_margin.split(","):
            part = part.strip()
            if not part:
                continue
            k, _, v = part.partition("=")
            _legm[k.strip()] = float(v)
        _bad = set(_legm) - {x["leg"] for x in LEGS}
        if _bad:
            print(f"[compose] --leg-margin 里有未知腿：{sorted(_bad)}（可用：{[x['leg'] for x in LEGS]}）",
                  file=sys.stderr)
            return 2
    _legl = None
    if a.leg_leverage:
        _legl = {}
        for part in a.leg_leverage.split(","):
            part = part.strip()
            if not part:
                continue
            k, _, v = part.partition("=")
            _legl[k.strip()] = int(v)
        _badl = set(_legl) - {x["leg"] for x in LEGS}
        if _badl:
            print(f"[compose] --leg-leverage 里有未知腿：{sorted(_badl)}", file=sys.stderr)
            return 2
    #: 组合级腿参数覆盖：`sh:hold_bars=40,lb:sl=0.10`（键必须在腿的 CONFIG.params 里，否则 load_leg 报错）
    _legp = None
    if a.leg_params:
        _legp = {}
        for part in a.leg_params.split(","):
            part = part.strip()
            if not part:
                continue
            head, sep, val = part.partition("=")
            leg, sep2, key = head.partition(":")
            if not sep or not sep2 or not key.strip():
                print(f"[compose] --leg-params 格式须为「腿:键=值」，得到 {part!r}", file=sys.stderr)
                return 2
            try:
                v: float | str = float(val)
                if isinstance(v, float) and v.is_integer():
                    v = int(v)
            except ValueError:
                v = val.strip()
            _legp.setdefault(leg.strip(), {})[key.strip()] = v
        _badp = set(_legp) - {x["leg"] for x in LEGS}
        if _badp:
            print(f"[compose] --leg-params 里有未知腿：{sorted(_badp)}", file=sys.stderr)
            return 2
    _bs = None
    if a.bars_start:
        _bs = str(a.bars_start).strip().replace("-", "").replace("/", "")
        if not (_bs.isdigit() and len(_bs) == 8):
            print(f"[compose] --bars-start 须为 8 位日期（YYYYMMDD），得到 {a.bars_start!r}",
                  file=sys.stderr)
            return 2
    text = render(LEGS, a.budget_scale, a.max_positions, a.vol_target,
                  margin_frac=a.margin_frac, leverage_override=a.leverage, leg_margin=_legm,
                  leg_leverage=_legl, leg_params=_legp, bars_start=_bs
                  ).replace("__VT__", str(a.vol_target)).replace("__POOL__", pool)

    # 🔴 2026-11-02 修：`--out`/`--target` 指向别的文件名时，CONFIG.name 必须跟着文件名走。
    #    否则产物跑起来报 `⚠ CONFIG.name≠文件名`（策略名与产物目录/台账/实盘指针全部错位），
    #    且 `--check` 永远对不上（模板里 name 是硬编码的 crypto_magic_r4）。
    #    判据：`--check` 对 r4b 必须 PASS；backtest 不得再报 name 不一致。
    _emit = Path(a.target) if a.check else Path(a.out)
    _stem = _emit.stem
    if _stem != "crypto_magic_r4":
        text = text.replace('"""crypto_magic_r4.py ——', '"""%s.py ——' % _stem, 1)
        text = text.replace('"name": "crypto_magic_r4",', '"name": "%s",' % _stem, 1)

    if a.check:
        tgt = Path(a.target)
        if not tgt.exists():
            print(f"[compose] --check: 组合文件不存在 {tgt}", file=sys.stderr)
            return 1
        same = tgt.read_text(encoding="utf-8") == text
        print(f"[compose] --check {'PASS（与腿文件一致）' if same else 'FAIL（腿文件变了或其声明变了 ⇒ 必须重生成）'}")
        return 0 if same else 1

    Path(a.out).write_text(text, encoding="utf-8", newline="")
    print(f"[compose] 已生成 {a.out}（{len(LEGS)} 条腿，{len(text)} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
