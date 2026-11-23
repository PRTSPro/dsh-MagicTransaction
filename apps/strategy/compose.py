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
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

#: 🔴 GBK 控制台（Windows 计划任务 / 管道重定向）打中文/`⇒` 会 UnicodeEncodeError 崩在打印上
#: （`.agents/docs/已知陷阱.md` 第 14 条）。本工具的判据叙述全在 **stderr**（WARN/拒写原因），
#: 2026-11-05 实测：不钉 stderr 时 `--sizing frac` 的拒写理由整段变乱码 ⇒ 人读不懂为什么被拒。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # pragma: no cover
        pass

ROOT = Path(__file__).resolve().parents[2]          # E:\A-data
CRYPTO = ROOT / "apps" / "strategy" / "examples" / "crypto"

#: 资金配置表的口径可变区（标记之间的原文 = `frac` 口径那张表，逐字节保留）
_ALLOC_RE = re.compile(r"__ALLOC_BEGIN__\n(.*?)__ALLOC_END__\n", re.S)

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


def _leg_path(fn: str) -> Path:
    """腿文件名 → 路径。2026-11-22 起策略库按家族分目录 ⇒ **递归**找（`_retired` 不参与）。

    只拼 `CRYPTO / fn` 会在布局重构后 `FileNotFoundError`（静默把"腿都不在"读成"没腿"）。
    """
    hits = [p for p in CRYPTO.rglob(fn) if "_retired" not in p.parts]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise SystemExit(f"[compose] 腿文件不存在：{fn}（在 {CRYPTO} 下递归查找）")
    raise SystemExit(f"[compose] 腿文件名重名：{fn} 命中 {len(hits)} 个 —— "
                     + "、".join(str(h.relative_to(CRYPTO)) for h in hits))


def load_leg(fn: str, param_over: dict | None) -> tuple[str, dict, str]:
    """执行腿文件（与 loader 同款受限方式，但不带引擎），返回 (sql, CONFIG, sha256)。"""
    path = _leg_path(fn)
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
           bars_start: str | None = None,
           sizing: str = "auto",
           leg_weight: dict[str, float] | None = None) -> str:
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

    ## `sizing` / `leg_weight` / `leg_margin`：**定仓口径显式化**（DEF-20261102-06）

    三个旋钮各有确定含义，**口径只决定"怎么把它写进文件"** —— 这是本模块唯一容易搞错的地方：

    | 词 | 含义 | 量纲 |
    |:--|:--|:--|
    | `leg_weight[leg]` | **目标名义 / 权益**（口径无关的"要多大敞口"） | 名义比例 |
    | `leg_margin[leg]` | **保证金 / 权益**（"投多少钱"） | 保证金比例 |
    | `spec["budget"] × budget_scale` | 两者都没给时的**默认预算**（= 名义比例） | 名义比例 |

    `sizing` 的取值：
    * `"weight"` ⇒ 输出 `weight`（目标语义，名义 = 权益 × weight，**不乘杠杆**）；
    * `"frac"`   ⇒ 输出 `frac`（保证金语义，名义 = 权益 × frac × leverage）；
    * `"auto"`（缺省）⇒ 给了 `leg_margin`/`margin_frac` 就 `frac`，否则 `weight`。

    🔴 **为什么 auto 的缺省是 `weight`**：`compose.py` 在 2026-11-02 之前生成的全是 weight 口径
    （`crypto_magic_r4.py` 就是），而 11-02 之后才切到 frac（`crypto_magic_r4b.py`）。
    "缺省 = 旧行为" ⇒ **按流程重生成不会静默改变行为**；要 frac 就显式给 `--sizing frac`
    或给 `--leg-margin`（保证金旋钮本身蕴含 frac 口径）。

    ## 🔴 两件**必须分开**的事：名义等价 ≠ 行为等价（DEF-20261102-06 的实测结论）

    1. **名义（数值）等价** —— **成立**，且由 `sizing_parity()` 逐腿对拍守着：
       `weight = w` 与 `frac = w ÷ leverage` 在**引擎**里是同一个目标
       （`engine_crypto::execute` 对 `frac` 做 `w_eff = frac × leverage` 后**进同一条**
       `open_by_weight` 目标路径 —— 2026-11-02 裁决 B 之后如此；之前 `frac` 是"这一笔投多少"的
       增量语义，那时**不等价**，`crypto_magic_r4` 的 −132pp 就是那个年代的读数）。
    2. **行为（管线）等价** —— **不成立**，卡在 `apps/strategy/runner.py::run_to_parquet`：
       `CONFIG.params.weight_rebalance=True`（本模板恒真）的**日频再平衡支**只在
       `weight IS NOT NULL AND weight > 0 AND signal <> 0` 的行上出决策；
       而 frac 口径的开仓行 `weight` 恒为 `NULL` ⇒ **再平衡一条都不出，且不报错**
       （`has_weight` 只查**列在不在**，列在但全 NULL 就静默失效）。
       2026-11-05 实测（同窗 20240201–20261101、同名义 30/15/15/10%）：
       再平衡开 ⇒ weight 版 +6084% / frac 版 +2926%（成交 6861 vs 2037、`wgt:rebalance` 11,975 vs **0**）；
       再平衡关 ⇒ **两版逐项相同**（成交 2037 / 拒单 721 / 期末 3 只，一位不差）。
       ⇒ 差异**全部**来自再平衡静默失效，**不是**引擎定仓口径。
    ⇒ `--sizing frac` + `weight_rebalance=True` 时 `main()` **fail-closed 拒写**
      （须 `--allow-behavior-change`，见那里的长注释）。
    """
    _sizing_req = str(sizing or "auto").strip().lower()
    if _sizing_req not in ("auto", "weight", "frac"):
        raise ValueError(f"sizing 须为 auto/weight/frac，得到 {sizing!r}")
    if leg_margin and leg_weight:
        raise ValueError("--leg-margin（保证金比例）与 --leg-weight（名义比例）不能同时给："
                         "两个旋钮量纲不同，同时给会让同一条腿有两个互相矛盾的目标")
    #: ✅ 解析出的口径：`weight` = 目标名义；`frac` = 目标保证金
    _flavor = _resolve_sizing(sizing, leg_margin=leg_margin, margin_frac=margin_frac)
    #: frac 口径下 `w_leg` 的量纲：给了 leg_margin ⇒ 它是**保证金**；否则是**名义**
    _frac_budget_is_margin = bool(leg_margin) or (margin_frac is not None and not leg_weight)
    if _sizing_req == "weight" and (leg_margin or margin_frac is not None):
        # fail-closed：拿保证金比例去当名义比例写进 weight，会把名义**除以杠杆**还没人说一声
        raise ValueError("--sizing weight 与 --leg-margin/--margin-frac 冲突：那两个旋钮是"
                         "**保证金**比例，写进 weight 会被当成**名义**比例（名义少一个杠杆倍数）。"
                         "要名义口径请用 --leg-weight / 默认预算。")

    #: 归一成 8 位日期（`2023-09-20` / `2023/09/20` 都接受）；空/None = 不声明
    _bs = (str(bars_start).strip().replace("-", "").replace("/", "")
           if bars_start not in (None, "") else "")
    if _bs and not (_bs.isdigit() and len(_bs) == 8):
        raise ValueError(f"bars_start 须为 8 位日期（YYYYMMDD），得到 {bars_start!r}")
    parts, metric_rows, warmup = [], [], 0
    #: 逐腿「预算量纲」记录（`margin` / `notional`）—— 只用于渲染与对拍，**不进生成元数据**
    #: （进元数据会改生成物文本 ⇒ 既有组合文件的 `--check` 会无故变红）。
    _budget_kind: dict[str, str] = {}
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
              else float(leg_weight[spec["leg"]]) if leg_weight and spec["leg"] in leg_weight
              else float(spec["budget"]) * budget_scale)
        #: 这条腿的预算是**保证金**比例还是**名义**比例（口径无关的输入量纲）
        _b_kind = ("margin" if (leg_margin and spec["leg"] in leg_margin) else "notional")
        if _flavor == "weight" and _b_kind == "margin":
            # `weight` 是名义比例 ⇒ 保证金预算必须先乘杠杆（否则名义少一个倍数，且**没人说**）
            _b = _b * lev
            _b_kind = "notional"
        metric_rows.append({"leg": spec["leg"], "file": spec["file"], "sha256": sha[:16],
                            "budget": round(_b, 6), "leverage": lev, "prio": spec["prio"]})
        _budget_kind[spec["leg"]] = _b_kind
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
    #: 定仓列渲染（DEF-20261102-06）：**frac 分支的文本必须与 2026-11-01 定稿的生成物逐字节相同**
    #: （`crypto_magic_r4b.py` 就是 frac 口径，判据 = `apps/strategy/tests/test_compose.py` 第 4 组）。
    #: ⇒ 下面 frac 那一段是**原样搬过来的字面量**，改它之前先想清楚"要不要动一个在册文件"。
    _select_frac = """      -- 🔴 **开仓腿一律用 `frac` + `leverage`**（老板 2026-11-02 裁决 A：投多少保证金 × 加几倍）：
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
      FROM best b LEFT JOIN mkt_dd v ON v.time = b.time WHERE b.rn = 1"""
    _select_weight = """      -- 🔴 **开仓腿一律用 `weight`**（目标名义/权益 = 目标语义：每根 bar 调到这个敞口，
      --   超了就减、没到就补；`weight` **不乘杠杆**，杠杆只决定保证金占用 = 名义/杠杆）。
      --   DEF-20261102-06：`compose.py` 缺省口径 = `weight`（= 2026-11-02 之前生成器的行为），
      --   切 `frac` 必须显式 `--sizing frac` 或给 `--leg-margin`（保证金旋钮）。
      SELECT b.ts_code, b.time, b.signal,
             CAST(NULL AS DOUBLE) AS frac,
             __MF__
               * CASE WHEN __VT__ > 0 AND v.vol IS NOT NULL AND v.vol > 0
                      THEN least(1.0, greatest(0.35, __VT__ / v.vol)) ELSE 1.0 END
               * CASE WHEN __PDB__ > 0 AND v.pdd IS NOT NULL AND v.pdd < -(__PDB__) THEN __PDS__ ELSE 1.0 END
               AS weight,
             b.prio, b.leverage
      FROM best b LEFT JOIN mkt_dd v ON v.time = b.time WHERE b.rn = 1"""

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

__ALLOC_BEGIN__
## 腿间资金配置（保证金 frac = 每个持仓的保证金/权益；杠杆 = 交易所整数杠杆；名义 = frac × 杠杆）

  | 腿      | 腿文件                                   | 保证金 frac | 杠杆 | 每笔名义 |
  |:--|:--|--:|:--:|--:|
{_alloc}
  | **合计** |                                          | **{_tot_frac * 100:.2f}%** | — | **{_tot_nom * 100:.1f}%** |

⚠️ `frac` 是**每个持仓**的保证金比例 ⇒ 同一腿可同时持多仓，组合保证金占用会叠加
（是否够用看产物 `crypto.book.margin_peak`，>1.0 表示靠拒单截断）。

__ALLOC_END__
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
__SIZING__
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
    _mf = ("b.w_leg" if _flavor == "weight"
           else _frac_mf_expr(leg_margin=leg_margin, margin_frac=margin_frac))
    # 🔴 资金配置表按口径改写（menus 标记之间 = frac 口径的原文，逐字节保留 ⇒ 在册 r4b 不受影响；
    #    weight 口径是**新**表头，避免出现"表里写保证金、文件里写名义"的自相矛盾）。
    _m_alloc = _ALLOC_RE.search(_out)
    if not _m_alloc:
        raise RuntimeError("compose 模板里的资金配置表标记（__ALLOC_BEGIN__/__ALLOC_END__）丢了 —— "
                           "找不到就无法按口径改写表头，拒绝生成一个说法与内容不一致的文件")
    if _flavor == "weight":
        def _lev_of(r: dict) -> float:
            e = str(r["lev_expr"]).lstrip("-")
            return float(e) if e.isdigit() and float(e) > 0 else 1.0

        _rows_w = "\n".join(
            "  | %-6s | %-38s | %6.3f%% | %dx | %6.1f%% |" % (
                r["leg"], r["file"], r["budget"] * 100, int(_lev_of(r)),
                r["budget"] / _lev_of(r) * 100)
            for r in metric_rows)
        _tot_w_nom = sum(r["budget"] for r in metric_rows) * 100
        _tot_w_mgn = sum(r["budget"] / _lev_of(r) for r in metric_rows) * 100
        _block_w = (
            "## 腿间资金配置（weight = 目标名义/权益；杠杆 = 交易所整数杠杆；"
            "保证金占用 = 名义 ÷ 杠杆）\n"
            "  | 腿      | 腿文件                                   | 目标名义 | 杠杆 | 保证金占用 |\n"
            "  |:--|:--|--:|:--:|--:|\n"
            f"{_rows_w}\n"
            "  | **合计** |                                          | "
            f"**{_tot_w_nom:.2f}%** | — | **{_tot_w_mgn:.1f}%** |\n"
            "\n"
            "⚠️ `weight` 是**目标**语义：每根 bar 把该标的的名义调到「权益 × weight」"
            "（超了减、没到补）；\n"
            "同一腿的多个标的是**各自一份**目标 ⇒ 组合总敞口由并发数决定，不等于合计名义\n"
            "（看产物 `crypto.exposure` / `crypto.book`；这一版**没有** `frac`，杠杆只省保证金）。\n")
        _out = _out[: _m_alloc.start()] + _block_w + _out[_m_alloc.end():]
    else:
        # frac：原样回填（删掉标记本身）⇒ 生成物与 2026-11-01 定稿逐字节相同
        _out = _out[: _m_alloc.start()] + _m_alloc.group(1) + _out[_m_alloc.end():]
    return (_out.replace("__SIZING__", _select_weight if _flavor == "weight" else _select_frac)
                 .replace("__MF__", _mf).replace("__VT__", vt_sub)
                 .replace("__PDB__", repr(float(pd_brake)))
                 .replace("__PDS__", repr(float(pd_scale))))


def _resolve_sizing(sizing: str, *, leg_margin: dict | None, margin_frac: float | None) -> str:
    """`sizing` 三值 → 实际口径（`auto` 的判据：给了保证金旋钮就 `frac`，否则 `weight`）。

    **缺省 = `weight`** 是判据而不是偏好：`compose.py` 在 2026-11-02 之前生成的全是 weight 口径
    （`crypto_magic_r4.py`），"缺省 = 旧行为" ⇒ 按流程重生成不会静默改变行为。
    """
    req = str(sizing or "auto").strip().lower()
    if req not in ("auto", "weight", "frac"):
        raise ValueError(f"sizing 须为 auto/weight/frac，得到 {sizing!r}")
    if req != "auto":
        return req
    return "frac" if (leg_margin or margin_frac is not None) else "weight"


def _frac_mf_expr(*, leg_margin: dict | None, margin_frac: float | None) -> str:
    """`frac` 口径下 `__MF__` 的表达式（**唯一实现**：`render()` 与 `sizing_parity()` 共用）。

    三种形态就是全部合法形态；`_mf_form()` 认不出的形态一律判红（新增形态必须显式登记）。
    """
    if leg_margin:
        # 每腿保证金各自独立（腿内分配）：`w_leg` 已按腿填成该腿的保证金比例 ⇒ frac 直接取它
        return "b.w_leg"
    if margin_frac is not None:
        return f"CAST({float(margin_frac)} AS DOUBLE)"
    return "b.w_leg / greatest(b.leverage, 1.0)"


def _mf_form(expr: str) -> str:
    """`__MF__` 表达式的形态归类（**只认本模块自产的三形态**，认不出 ⇒ `unknown` ⇒ 判据红）。"""
    if expr == "b.w_leg":
        return "margin"                       # frac = 保证金比例（原样）
    if expr == "b.w_leg / greatest(b.leverage, 1.0)":
        return "notional_div_lev"             # frac = 名义比例 / 杠杆
    if re.fullmatch(r"CAST\([-+0-9.eE]+ AS DOUBLE\)", expr):
        return "const"                        # 统一常数保证金比例
    return "unknown"


def sizing_parity(legs: list[dict], *, budget_scale: float = 0.85,
                  leg_margin: dict[str, float] | None = None,
                  leg_weight: dict[str, float] | None = None,
                  leg_leverage: dict[str, int] | None = None,
                  leverage_override: int | None = None,
                  margin_frac: float | None = None) -> dict:
    """**双口径名义逐腿对拍**（DEF-20261102-06 的判据本体；纯函数，不读文件、不跑回测）。

    对每条腿算两个**独立推导**的数：
    * `notional_weight` = 若写成 `weight`，目标名义/权益 = ？（weight 分支的算法）
    * `notional_frac`   = 若写成 `frac`，`frac × leverage` = ？（frac 分支的算法）

    两者必须相等（差 ≤ `1e-12`）。**这不是自证**：两侧走的是 `render()` 里两条不同的分支
    （一半是 `w_leg` 原样，另一半要 `/leverage` 或 `× leverage`）——
    任一侧把杠杆乘子漏掉/多乘一次，差值立刻是 `w_leg × (lev−1)` 量级。

    为什么必须是"名义"而不是"数值"对拍：`--leg-margin sh=0.10` 与 `--leg-weight sh=0.10`
    **同一个数**在两个口径下差一个杠杆倍数（实测 r4b：margin 0.15 × 2x = 名义 30%）——
    这就是本单"按流程重生成会静默改变行为"的入口。

    返回 `{"ok", "rows":[{leg, lev, notional_weight, notional_frac, diff}], "max_abs_diff", "note"}`。
    """
    rows: list[dict] = []
    for spec in legs:
        leg = spec["leg"]
        p = spec.get("params") or {}
        lev = float(p.get("leverage", p.get("lev", 1.0)) or 1.0)
        if leg_leverage and leg in leg_leverage:
            lev = float(int(leg_leverage[leg]))
        elif leverage_override is not None:
            lev = float(leverage_override)
        lev = lev if lev > 0 else 1.0
        # ---- weight 分支：目标名义 ----
        if leg_weight and leg in leg_weight:
            n_w = float(leg_weight[leg])
        elif leg_margin and leg in leg_margin:
            n_w = float(leg_margin[leg]) * lev          # 保证金 → 名义（漏乘 ⇒ 下面 diff 红）
        else:
            n_w = float(spec["budget"]) * budget_scale
        # ---- frac 分支：frac × 杠杆 ----
        if leg_margin and leg in leg_margin:
            w_leg = float(leg_margin[leg])
        elif leg_weight and leg in leg_weight:
            w_leg = float(leg_weight[leg])
        else:
            w_leg = float(spec["budget"]) * budget_scale
        form = _mf_form(_frac_mf_expr(leg_margin=leg_margin, margin_frac=margin_frac))
        if form == "margin":
            frac = w_leg
        elif form == "notional_div_lev":
            frac = w_leg / lev                          # 漏了这一步 ⇒ notional 变成 w_leg×lev
        elif form == "const":
            frac = float(margin_frac)                   # type: ignore[arg-type]
        else:
            raise ValueError(f"frac 表达式形态认不出（{_frac_mf_expr(leg_margin=leg_margin, margin_frac=margin_frac)!r}）"
                             "⇒ 新增形态必须先在 _mf_form() 里登记，否则对拍是空的")
        n_f = frac * lev
        rows.append({"leg": leg, "leverage": lev, "w_leg": w_leg, "frac": frac,
                     "notional_weight": n_w, "notional_frac": n_f, "diff": n_f - n_w,
                     "form": form})
    _mx = max((abs(r["diff"]) for r in rows), default=0.0)
    _ok = _mx <= 1e-12
    _note = "" if _ok else (
        "双口径名义对不上：weight 与 frac×leverage 不是同一个数 ⇒ 换口径=换策略。"
        "最常见两因：① `--leg-margin` 的数被当成名义用（漏乘杠杆）；"
        "② frac 表达式漏 `/leverage`（名义被放大 lev 倍）")
    return {"ok": _ok, "rows": rows, "max_abs_diff": _mx, "note": _note}


def _parse_leg_float(spec: str | None, what: str) -> dict[str, float] | None:
    """`sh=0.15,lb=0.075` → dict（未知腿/坏格式 ⇒ `SystemExit(2)`，与既有旋钮同款 fail-fast）。"""
    if not spec:
        return None
    out: dict[str, float] = {}
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        k, _, v = part.partition("=")
        try:
            out[k.strip()] = float(v)
        except ValueError:
            raise SystemExit(f"[compose] {what} 的值不是数字：{part!r}") from None
    bad = set(out) - {x["leg"] for x in LEGS}
    if bad:
        raise SystemExit(f"[compose] {what} 里有未知腿：{sorted(bad)}（可用：{[x['leg'] for x in LEGS]}）")
    return out


def _parse_leg_int(spec: str | None, what: str) -> dict[str, int] | None:
    if not spec:
        return None
    out: dict[str, int] = {}
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        k, _, v = part.partition("=")
        try:
            out[k.strip()] = int(v)
        except ValueError:
            raise SystemExit(f"[compose] {what} 的值不是整数：{part!r}") from None
    bad = set(out) - {x["leg"] for x in LEGS}
    if bad:
        raise SystemExit(f"[compose] {what} 里有未知腿：{sorted(bad)}")
    return out


def _gen_meta_of(text: str) -> dict | None:
    """从生成文件（或其头注释）里取「生成元数据」JSON；没有/坏 ⇒ `None`（= 不是生成物）。"""
    m = re.search(r"生成元数据：(\{[^\n]*\})\s*$", text, re.M)
    if not m:
        return None
    try:
        obj = json.loads(m.group(1))
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and obj.get("legs") else None


def _apply_out_name(text: str, stem: str) -> str:
    """`CONFIG.name` / docstring 首行跟着文件名走（既有行为，`--check` 与 `--out` 共用）。"""
    if stem == "crypto_magic_r4":
        return text
    text = text.replace('"""crypto_magic_r4.py ——', '"""%s.py ——' % stem, 1)
    return text.replace('"name": "crypto_magic_r4",', '"name": "%s",' % stem, 1)


def _render_candidates(meta: dict, max_positions: int, pool: str, stem: str) -> dict[str, str]:
    """按**文件自带的生成元数据**穷举重建候选（口径 3 选 1）—— `--check` 的判据本体。

    为什么是"穷举"而不是"读一个口径字段"：生成元数据里**没有**口径标记（加字段会改生成物文本
    ⇒ 在册文件的 `--check` 会无故变红），而口径在文本里是可判别的（`AS frac` vs `AS weight`、
    `b.w_leg` vs `b.w_leg / greatest(...)`）⇒ 直接把 3 个候选渲染出来比对，谁逐字节相同就是谁。
    """
    budgets = {r["leg"]: float(r["budget"]) for r in meta["legs"]}
    #: 🔴 **只对"字面量杠杆"的腿传 `leg_leverage`**（2026-11-05 实测踩到）：
    #: `lev_expr` **恒在**元数据里，但缺省值是表达式 `"coalesce(leverage, 1.0)"`（= 用腿自己的逐行值），
    #: 不是字面量。若按"键在不在"判，会把它当成 `--leg-leverage 2` 重建 ⇒ 生成物里
    #: `coalesce(leverage,1.0)` 变成 `2` ⇒ 逐字节不等（`test_backtest_cli` 的 [0b]② 当场抓到）。
    _lit = {r["leg"]: int(float(r["lev_expr"])) for r in meta["legs"]
            if str(r.get("lev_expr", "")).lstrip("-").isdigit()}
    leg_lev = _lit or None
    legp = meta.get("leg_params") or None
    bs = meta.get("bars_start")
    kw = dict(leg_leverage=leg_lev, leg_params=legp, bars_start=bs)
    cands = {
        # ① frac·保证金形态（`--leg-margin`）：frac = 预算原值
        "frac(保证金旋钮)": render(LEGS, 1.0, max_positions, 0.0, leg_margin=budgets,
                                  sizing="frac", **kw),
        # ② frac·名义形态（默认/`--leg-weight`）：frac = 预算 / 杠杆
        "frac(名义旋钮)": render(LEGS, 1.0, max_positions, 0.0, leg_weight=budgets,
                                 sizing="frac", **kw),
        # ③ weight 形态：weight = 预算（名义口径）
        "weight": render(LEGS, 1.0, max_positions, 0.0, leg_weight=budgets,
                         sizing="weight", **kw),
    }
    return {k: _apply_out_name(v, stem).replace("__POOL__", pool) for k, v in cands.items()}


def _self_test() -> int:
    """`--self-test`：**双口径对拍**的 4 条自证（含两条负例），不读文件、不跑回测、秒级。"""
    fail = 0

    def chk(name: str, cond: bool, detail: object = "") -> None:
        nonlocal fail
        print(("  [PASS] " if cond else "  [FAIL] ") + name + ("" if cond else f"  {detail}"))
        fail += 0 if cond else 1

    p = sizing_parity(LEGS)
    chk("① 缺省口径（weight，预算=名义）双口径名义逐腿相等（max|diff| ≤ 1e-12）",
        p["ok"], f"{p['max_abs_diff']:.3e}")
    p2 = sizing_parity(LEGS, leg_margin={"sh": 0.15, "lb": 0.075, "panic": 0.15, "ub": 0.1},
                       leg_leverage={"sh": 2, "lb": 2, "panic": 1, "ub": 1})
    chk("② 保证金旋钮口径（r4b 的真实形态）双口径名义逐腿相等（保证金 × 杠杆 = 名义）",
        p2["ok"], f"{p2['max_abs_diff']:.3e}")

    # 负例 1：把保证金旋钮的数当成名义用（漏乘杠杆）⇒ 必须红
    rows_bad = []
    for r in p2["rows"]:
        rows_bad.append({**r, "notional_weight": r["w_leg"], "diff": r["notional_frac"] - r["w_leg"]})
    bad_pick = [x for x in rows_bad if abs(x["diff"]) > 1e-12]
    chk("③ 负例：保证金数被当成名义（漏乘杠杆）⇒ 逐腿差必须 ≠ 0（判据能变红）",
        bool(bad_pick), rows_bad[:2])

    # 负例 2：frac 表达式漏 `/leverage` ⇒ 名义被放大 lev 倍 ⇒ 必须红
    _orig = _frac_mf_expr
    try:
        globals()["_frac_mf_expr"] = lambda **kw: "b.w_leg"          # noqa: ARG005
        p3 = sizing_parity(LEGS, leg_leverage={"sh": 2, "lb": 2, "panic": 1, "ub": 1})
    finally:
        globals()["_frac_mf_expr"] = _orig
    chk("④ 负例：frac 漏掉 `/leverage` ⇒ 名义被放大杠杆倍 ⇒ 判据红",
        (not p3["ok"]) and p3["max_abs_diff"] > 0.05, p3["max_abs_diff"])
    print(f"  · 判定：{'全部通过' if fail == 0 else f'{fail} 条红'}")
    return 0 if fail == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(CRYPTO / "magic" / "versions" / "crypto_magic_r4.py"))
    ap.add_argument("--vol-target", type=float, default=0.0, help="波动率目标（0=关）：高波动时按 target/vol 缩仓，下限 0.35")
    ap.add_argument("--max-positions", type=int, default=10)
    ap.add_argument("--budget-scale", type=float, default=0.85, help="调度层预算缩放（把峰值名义压到 ≤1.0）")
    ap.add_argument("--check", action="store_true",
                    help="只做漂移检测（rc=1 = 需重生成）。**按目标文件自带的生成元数据重建**，口径 3 选 1")
    ap.add_argument("--self-test", action="store_true", help="双口径对拍自证（4 条，含两条负例）")
    ap.add_argument("--sizing", default="auto", choices=["auto", "weight", "frac"],
                    help="定仓口径（DEF-20261102-06）。auto = 给了 --leg-margin/--margin-frac 就 "
                         "frac，否则 weight（= 2026-11-02 之前生成器的行为）")
    ap.add_argument("--allow-behavior-change", action="store_true",
                    help="双口径名义对拍**不通过**时仍允许生成（会改名留痕；缺省 fail-closed 不写）")
    ap.add_argument("--margin-frac", type=float, default=None,
                    help="每腿保证金占权益比例（老板口径：先定投多少钱）——给了它就用 frac 定仓")
    ap.add_argument("--leg-margin", default=None,
                    help="每腿**保证金**比例，逗号分隔：sh=0.12,lb=0.10,panic=0.14,ub=0.04"
                         "（腿内分配用；给了它 ⇒ 口径 = frac，名义 = 保证金 × 杠杆）")
    ap.add_argument("--leg-weight", default=None,
                    help="每腿**目标名义**比例，逗号分隔：sh=0.30,lb=0.15,panic=0.15,ub=0.10"
                         "（口径无关的输入：frac 口径下内部换算成 frac = 名义/杠杆）")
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
    ap.add_argument("--target", default=str(CRYPTO / "magic" / "versions" / "crypto_magic_r4.py"))
    a = ap.parse_args()

    if a.self_test:
        return _self_test()

    pool = (ROOT / "工作区" / "Magic腿分析_20261101" / "_pool58.txt").read_text(encoding="utf-8").strip()
    _legm = _parse_leg_float(a.leg_margin, "--leg-margin")
    _legw = _parse_leg_float(a.leg_weight, "--leg-weight")
    _legl = _parse_leg_int(a.leg_leverage, "--leg-leverage")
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

    # ─────────────────────────── `--check`：按目标文件自带元数据重建 ───────────────────────────
    if a.check:
        tgt = Path(a.target)
        if not tgt.exists():
            print(f"[compose] --check: 组合文件不存在 {tgt}", file=sys.stderr)
            return 1
        disk = tgt.read_text(encoding="utf-8")
        meta = _gen_meta_of(disk)
        if meta is None:
            print(f"[compose] --check FAIL：{tgt.name} 里没有「生成元数据」⇒ **不是 compose 生成物**"
                  "（手写策略文件不需要漂移检测；本判据不适用，但也不当作 PASS）", file=sys.stderr)
            return 1
        import re as _re  # 局部：只在 --check 用
        _mp_m = _re.search(r'"max_positions":\s*(\d+)', disk)
        mp = int(_mp_m.group(1)) if _mp_m else 10
        cands = _render_candidates(meta, mp, pool, tgt.stem)
        hit = [k for k, v in cands.items() if v == disk]
        if hit:
            print(f"[compose] --check PASS（与腿文件一致；口径 = {hit[0]}）")
            return 0
        # 失败要把"为什么红"讲出来：腿漂移 / 口径变 / 生成器变
        import hashlib as _h
        drift = []
        for r in meta["legs"]:
            f = _leg_path(r["file"])
            cur = _h.sha256(f.read_bytes()).hexdigest()[:16] if f.exists() else "（文件缺失）"
            if cur != r["sha256"]:
                drift.append(f"{r['leg']}={r['file']} 登记 {r['sha256']} → 当前 {cur}")
        print(f"[compose] --check FAIL（当前生成器 + 该文件的生成元数据**重建不出** {tgt.name}）")
        if drift:
            print("  · 腿文件变了（⇒ 重生成会**改变策略行为**，不是换写法）：")
            for d in drift:
                print(f"      - {d}")
        else:
            print("  · 腿文件一个都没变 ⇒ 变的是**生成器/口径**（本条判据只保证同源，不保证读数不变）")
        for k, v in cands.items():
            off = next((i for i, (x, y) in enumerate(zip(v, disk)) if x != y), min(len(v), len(disk)))
            print(f"      候选 {k:<14s}：len {len(v)} vs {len(disk)}，首个差异 @{off}")
        print("  · 处置：确认口径与腿变更后 `--out` 重生成（口径见 DEF-20261102-06），"
              "或把该文件按「重新定稿」流程走（重跑 + 重出读数 + 改 NOTES）")
        return 1

    # ─────────────────────────── `--out`：先对拍，后落盘 ───────────────────────────
    parity = sizing_parity(LEGS, budget_scale=a.budget_scale, leg_margin=_legm, leg_weight=_legw,
                           leg_leverage=_legl, leverage_override=a.leverage,
                           margin_frac=a.margin_frac)
    print("[compose] 双口径名义逐腿对拍（weight ←→ frac×leverage）：")
    for r in parity["rows"]:
        print(f"    {r['leg']:<6s} lev={r['leverage']:g}  名义(weight)={r['notional_weight']:.6f}"
              f"  名义(frac×lev)={r['notional_frac']:.6f}  diff={r['diff']:+.3e}  [{r['form']}]")
    if not parity["ok"]:
        print(f"[compose] ✗ 双口径名义对不上（max|diff|={parity['max_abs_diff']:.3e}）：{parity['note']}",
              file=sys.stderr)
        if not a.allow_behavior_change:
            print("[compose] 已拒写（fail-closed）。确认这就是你要的行为变化 ⇒ 加 --allow-behavior-change",
                  file=sys.stderr)
            return 1
        print("[compose] ⚠ 已按 --allow-behavior-change 放行：本次生成**改变了定仓口径的含义**",
              file=sys.stderr)

    text = render(LEGS, a.budget_scale, a.max_positions, a.vol_target,
                  margin_frac=a.margin_frac, leverage_override=a.leverage, leg_margin=_legm,
                  leg_leverage=_legl, leg_params=_legp, bars_start=_bs,
                  sizing=a.sizing, leg_weight=_legw
                  ).replace("__VT__", str(a.vol_target)).replace("__POOL__", pool)
    #: 🔴 口径的**键**（`frac`/`weight`）：**由解析结果给定，不从文本猜**（2026-11-05 踩到两次：
    #:    ① 把展示串当键用 ⇒ 闸永远不触发；② 腿 SQL 里自带 `AS frac,` ⇒ 文本判据被带偏）。
    #:    再加一条**反向核对**：产物里必须真有该口径的那行（`               AS frac,` /
    #:    `               AS weight,`，15 空格缩进只在 out_rows 里出现）⇒ 模板与闸不许漂移。
    _flavor_key = _resolve_sizing(a.sizing, leg_margin=_legm, margin_frac=a.margin_frac)
    _line_mark = "AS frac," if _flavor_key == "frac" else "AS weight,"
    if not any(ln == " " * 15 + _line_mark for ln in text.splitlines()):
        raise RuntimeError(f"口径判定与产物不一致：解析口径 = {_flavor_key}，但产物里没有"
                           f"「{' ' * 15}{_line_mark}」这一行 ⇒ 模板改了而闸没跟着改（拒生成）")
    _flavor = ("frac（保证金语义：名义 = 权益 × frac × 杠杆）" if _flavor_key == "frac"
               else "weight（目标名义语义：名义 = 权益 × weight，杠杆只省保证金）")
    _out_path = Path(a.out)
    text = _apply_out_name(text, _out_path.stem)

    # 🔴 **管线能力闸**（DEF-20261102-06 的真根因，2026-11-05 实测）：
    #    `weight_rebalance=True` 的日频再平衡支只认 `weight` 列的非空行
    #    （`apps/strategy/runner.py::run_to_parquet` 的 `_rb_where`）⇒ frac 口径下再平衡
    #    **一条都不出、也不报错**。实测同窗：weight 版 +6084% / frac 版 +2926%，
    #    `wgt:rebalance` 决策 11,975 vs **0**；把再平衡关掉两版逐项相同（成交 2037/拒单 721）。
    #    ⇒ 这**不是**"换写法"，是换策略 ⇒ 缺省拒写（fail-closed）。
    if _flavor_key == "frac" and '"weight_rebalance": True' in text and not a.allow_behavior_change:
        print("[compose] ✗ 拒写：`--sizing frac` + `CONFIG.params.weight_rebalance=True` 当前"
              "**表达不了日频再平衡**，而且不会报错：", file=sys.stderr)
        print("    · 再平衡支（`apps/strategy/runner.py::run_to_parquet`）只在"
              "`weight IS NOT NULL AND weight > 0 AND signal <> 0` 的行上出决策；", file=sys.stderr)
        print("    · frac 口径的开仓行 `weight` 恒为 NULL（本模板如此）⇒ `wgt:rebalance` 决策 **0 条**；",
              file=sys.stderr)
        print("    · 实测（20240201–20261101、同名义 30/15/15/10%）：weight 版 +6084% / "
              "frac 版 +2926%（成交 6861 vs 2037）；再平衡关掉后两版逐项相同 ⇒ "
              "差**全在**再平衡静默失效，不在引擎定仓口径。", file=sys.stderr)
        print("    处置：①（推荐）用 weight 口径（缺省）；② 先改 runner 的再平衡判据让它也认 frac"
              "（须改 `apps/strategy/runner.py`，不在本工具写域）；"
              "③ 确认就是要\"只在信号边沿调仓\"⇒ 加 `--allow-behavior-change` 显式放行。",
              file=sys.stderr)
        return 1

    # ── 口径出声（DEF-20261102-06 ③）：frac 一旦被要求就**必须**在 stderr 上讲清楚它是什么，
    #    以及"为什么它可能改变行为"。不是每次都拒（`weight_rebalance=False` 的口径下实测逐项
    #    相同），但**不许安静**。 ──
    if _resolve_sizing(a.sizing, leg_margin=_legm, margin_frac=a.margin_frac) == "frac":
        print("[compose] ⚠ 定仓口径 = **frac**（保证金语义：名义 = 权益 × frac × 杠杆）。"
              "它与 weight 版**在引擎里名义等价**（`w_eff = frac × 杠杆` 进同一条目标路径，"
              "本工具已逐腿对拍），但**在策略层不等价**：", file=sys.stderr)
        print("    · `CONFIG.params.weight_rebalance=True` 的日频再平衡支只认 `weight` 列的非空行"
              "（`apps/strategy/runner.py::run_to_parquet`）；frac 行的 `weight` 是 NULL ⇒ "
              "**再平衡 0 条、且不报错**。", file=sys.stderr)
        print("    · 实测（2026-11-02 r4 那两次 run 的 decisions）：weight 15,008 条 "
              "`wgt:rebalance` / frac **0** 条 —— 那 −132pp 就是这么来的，不是引擎定仓口径。",
              file=sys.stderr)

    # ── 覆盖既有生成物时，把"这次到底改了什么"讲出来（DEF-20261102-06：不许静默）──
    if _out_path.exists():
        _disk = _out_path.read_text(encoding="utf-8")
        _old_meta = _gen_meta_of(_disk)
        if _old_meta:
            _new_meta = _gen_meta_of(text) or {}
            _o = {r["leg"]: r for r in _old_meta["legs"]}
            _n = {r["leg"]: r for r in _new_meta.get("legs") or []}
            _chg: list[str] = []
            if list(_o) != list(_n):
                _chg.append(f"腿名单/顺序：{list(_o)} → {list(_n)}")
            for k in _n:
                o, nn = _o.get(k), _n[k]
                if not o:
                    _chg.append(f"{k}：新增腿（预算 {nn['budget']:g} / lev {float(nn['leverage']):g}）")
                    continue
                if o.get("sha256") != nn.get("sha256"):
                    _chg.append(f"{k}：腿文件内容变了（{o.get('sha256')} → {nn.get('sha256')}）"
                                " ⇒ **重生成会改变策略行为**")
                if abs(float(o["budget"]) - float(nn["budget"])) > 1e-12:
                    _chg.append(f"{k}：预算 {float(o['budget']):g} → {float(nn['budget']):g}")
                if abs(float(o["leverage"]) - float(nn["leverage"])) > 1e-12:
                    _chg.append(f"{k}：杠杆 {float(o['leverage']):g} → {float(nn['leverage']):g}")
            _old_flavor = next((k for k, v in
                                _render_candidates(_old_meta, a.max_positions, pool,
                                                   _out_path.stem).items() if v == _disk),
                               "无法识别")
            _new_flavor = "weight" if "  AS weight," in text and "AS frac," not in text else "frac"
            if _old_flavor != "无法识别" and _old_flavor != _new_flavor:
                _chg.append(f"**定仓口径变了**：{_old_flavor} → {_new_flavor}"
                            "（双口径名义对拍见上；对拍通过 = 同一个敞口，换写法不换仓位）")
            if _chg:
                print(f"[compose] ⚠ 覆盖既有生成物 {_out_path.name}，以下与上一版不同：",
                      file=sys.stderr)
                for c in _chg:
                    print(f"    - {c}", file=sys.stderr)
            else:
                print("[compose] · 与磁盘上的上一版**逐字节相同**（无行为变化）")
    _out_path.write_text(text, encoding="utf-8", newline="")
    print(f"[compose] 已生成 {a.out}（{len(LEGS)} 条腿，{len(text)} 字节；口径 = {_flavor}）")
    return 0



if __name__ == "__main__":
    raise SystemExit(main())
