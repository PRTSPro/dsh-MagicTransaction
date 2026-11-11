"""策略运行器 —— signals(ctx) → 决策序列（借 qlib 的信号/决策解耦，方案 §3.2）。

职责边界：
- **信号**：策略代码 + ctx 向量化原语（Python，研究迭代快）；
- **决策序列**：本模块把信号映射为 buy/sell/hold 事件（边沿触发，用 shift(1) 向后看，防前视）；
- **撮合**：**不在这里** —— 阶段 3 由 Rust 撮合层消费本模块的输出（lot 账本/T+1/约束/费用全走 sim_core 口径）。

输出（阶段 3 撮合层的输入契约）：
    DataFrame[ts_code, time, signal, action, note]
    action ∈ {buy, sell, hold}；qty/资金分配由撮合层按 CONFIG.sizing 决定。
"""
from __future__ import annotations

import os
import time
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from .ctx import SqlSignal, StrategyContext
from .errors import BadArgs
from .loader import LoadedStrategy, _domain_of_universe, restricted_ns_hint

__all__ = ["run", "run_to_parquet"]


def run(
    strategy: LoadedStrategy,
    bars: "pd.DataFrame | str | os.PathLike",
    ind: "pd.DataFrame | str | os.PathLike | None" = None,
    *,
    allow_short: bool = False,
    tmp_dir: "str | os.PathLike | None" = None,
) -> pd.DataFrame:
    """执行策略信号，返回决策序列（含 hold 行，便于调试与落盘）。

    bars 支持 **parquet 快照路径（推荐，零中转，方案 §4.4）** 或 DataFrame；
    若策略全程用 ctx.sql()，parquet 路径不会物化到内存。

    `allow_short`（2026-10-03 新增）：**加密域专属**。True 时信号值域扩为
    `{-1, 0, 1}` 并启用**目标方向协议**（`1`=目标持多 / `0`=目标空仓 /
    `-1`=目标持空）；False（缺省，A 股）行为**逐位不变**。

    `tmp_dir`（2026-10-15 修 D7，**仅关键字**）：透传给 `StrategyContext` 的 DuckDB
    溢写目录；缺省走 ctx 的解析链（环境变量 `ADATA_STRATEGY_TMP` → `_state\\tmp\\strategy`）。
    """
    ctx = StrategyContext(
        bars, ind, freq=str(strategy.config["freq"]), requires=strategy.requires,
        tmp_dir=tmp_dir,
    )

    # 执行信号（受限命名空间里加载的纯函数 + 向量化数据）
    try:
        raw = strategy.signals(ctx)
    except BadArgs:
        raise
    except Exception as e:
        raise BadArgs(f"signals(ctx) 执行失败：{type(e).__name__}: {e}"
                      + restricted_ns_hint(e)) from e

    sig = _normalize_signal(raw, ctx.row_count(), ctx, allow_short=allow_short)

    # 边沿(0→1/1→0)必须在**时间序**上算：bars 原序不保证 (code,time) 序 ——
    # 2026-09-24 B2 对拍抓到：乱序下 groupby.shift 的"前一行"不是前一交易日，产生假边沿。
    _b = ctx.bars()[["ts_code", "time"]].reset_index(drop=True)
    _ord_t = _b.sort_values(["ts_code", "time"], kind="stable").index        # 时间序位置
    _back = pd.Series(np.arange(len(_b)), index=_ord_t).sort_index()         # 时间序 → 原序 映射
    sig_t = sig.loc[_ord_t].reset_index(drop=True)

    if strategy.decide is not None:
        try:
            out = strategy.decide(ctx, sig_t)
        except Exception as e:
            raise BadArgs(f"decide(ctx, sig) 执行失败：{type(e).__name__}: {e}"
                          + restricted_ns_hint(e)) from e
        if not isinstance(out, pd.DataFrame) or "action" not in out.columns:
            raise BadArgs("decide(ctx, sig) 须返回带 action 列的 DataFrame")
        out = out.reset_index(drop=True)
    else:
        # 时间序下的 code 序列(与 sig_t 同构造方式):分组边沿防跨标的串扰(P0-6)
        out = _edges_to_actions(sig_t, _b["ts_code"].loc[_ord_t].reset_index(drop=True),
                                allow_short=allow_short)
    # 结果回 bars 原序（契约：按位置对齐）
    sig = sig_t.loc[_back.to_numpy()].reset_index(drop=True)
    out = out.loc[_back.to_numpy()].reset_index(drop=True)

    # 与信号严格同源同序：取自 ctx.bars()（勿用无 ORDER BY 的 SQL —— 多标的下返回序不稳，
    # 2026-09-24 B2 迁移对拍抓到过按位置 concat 全错位）。
    base = ctx.bars()[["ts_code", "time"]].reset_index(drop=True)
    res = pd.concat([base,
                     sig.rename("signal").reset_index(drop=True),
                     out.reset_index(drop=True)], axis=1)
    if "note" not in res.columns:
        res["note"] = ""
    return res[["ts_code", "time", "signal", "action", "note"]]


def _normalize_signal(raw: Any, n: int, ctx: StrategyContext, *,
                      allow_short: bool = False) -> pd.Series:
    """信号归一为长度 n、值域 `{0,1}`（`allow_short` 时 `{-1,0,1}`）的整型 Series。

    越界/长度错 → bad_args。⚠️ `-1` 只在 `allow_short=True`（加密域）下合法 ——
    A 股禁止做空，出现 `-1` 必须**显式报错**而不是当成 0 静默吞掉。
    """
    if isinstance(raw, pd.DataFrame):
        if "signal" in raw.columns:
            raw = raw["signal"]
        elif raw.shape[1] == 1:
            raw = raw.iloc[:, 0]
        else:
            raise BadArgs("signals(ctx) 返回 DataFrame 时须含 signal 列（或单列）")
    if not isinstance(raw, (pd.Series, pd.DataFrame, np.ndarray, list)):
        raise BadArgs(f"signals(ctx) 须返回 Series/array，得到 {type(raw).__name__}")

    s = pd.Series(np.asarray(raw).reshape(-1), name="signal")
    if len(s) != n:
        raise BadArgs(f"信号长度 {len(s)} != bars 行数 {n}（信号须与 bars 同序对齐）")
    if s.isna().any():
        raise BadArgs("信号含 NaN（策略需自行填 0：如预热期用 .fillna(0)）")
    vals = set(pd.unique(s.astype(np.int64) if np.isclose(s % 1, 0).all() else s))
    allowed = {-1, 0, 1} if allow_short else {0, 1}
    if not vals.issubset(allowed):
        hint = ("（`-1` = 目标持空，仅加密域支持）" if allow_short
                else "（A 股不支持做空 `-1`；加密域请让 pipeline 传 allow_short）")
        raise BadArgs(f"信号值域须为 {sorted(allowed)}，出现：{sorted(vals)[:6]}{hint}")
    return s.astype(np.int64).reset_index(drop=True)


def _edges_to_actions(sig: pd.Series, codes: "pd.Series | None" = None, *,
                      allow_short: bool = False) -> pd.DataFrame:
    """信号 → 动作（**只看前一行**，防前视）。

    - `allow_short=False`（缺省，A 股）：`0→1`=buy、`1→0`=sell，其余 hold
      —— **与改动前逐位一致**；`note` 恒空串。
    - `allow_short=True`（加密域）：**目标方向协议** —— `1`=目标持多 / `0`=目标空仓 /
      `-1`=目标持空。引擎是「每条决策朝目标走**一步**」，故**反手（多↔空）发两条**
      同刻决策：`step=0` 平旧（带 `reduce_only`，见 `run_to_parquet`）+ `step=1` 开新。
      两条都带 `note`，其中 `sig:open` = 开仓类（试跑只喂这些，见 `pipeline`）。

    多标的必须传 codes（与 sig 同序同 index）：按标的分组算边沿——整列 shift 会让
    后一标的的首行继承前一标的的末行信号，产生幻影买卖单（2026-09-26 审查 P0-6）。
    """
    if codes is None:
        prev = sig.shift(1)
    else:
        prev = sig.groupby(codes.reset_index(drop=True)).shift(1)
    prev = prev.fillna(0).astype(np.int64)
    cur = sig.astype(np.int64).reset_index(drop=True)
    pv = prev.reset_index(drop=True)
    if not allow_short:
        action = np.where((cur == 1) & (pv == 0), "buy",
                 np.where((cur == 0) & (pv == 1), "sell", "hold"))
        return pd.DataFrame({"action": action, "note": ""})
    # ---- 加密：目标方向协议（反手 = 两条同刻决策）----
    flip = (((pv == 1) & (cur == -1)) | ((pv == -1) & (cur == 1))).to_numpy()
    rows: list[dict[str, Any]] = []
    for i in range(len(cur)):
        c, p = int(cur.iloc[i]), int(pv.iloc[i])
        if flip[i]:
            # step=0：平旧（方向由 p 决定）；step=1：开新（方向由 c 决定）
            rows.append({"action": "sell" if p == 1 else "buy", "note": "sig:close",
                         "step": 0, "reduce_only": True})
            rows.append({"action": "buy" if c == 1 else "sell", "note": "sig:open",
                         "step": 1, "reduce_only": False})
        elif c != p:
            closing = (c == 0)
            rows.append({"action": ("buy" if c == 1 else "sell") if c != 0
                                   else ("sell" if p == 1 else "buy"),
                         "note": "sig:open" if p == 0 else "sig:close",
                         "step": pd.NA,
                         # 平仓类一律 reduce_only（理由见 run_to_parquet 的 SQL 注释）
                         "reduce_only": bool(closing)})
        else:
            rows.append({"action": "hold", "note": "", "step": pd.NA,
                         "reduce_only": False})
    return pd.DataFrame(rows)


def check_sizing_params(strategy: Any) -> None:
    """**定仓参数的域守卫**（2026-11-02 交易口径统一 P2，fail-closed）。

    判据来源：`AGENTS.md` 3b + `.agents/docs/交易口径统一.md` §1/§3。

    · `leverage` = **交易所杠杆**（币安 `POST /fapi/v1/leverage`，**正整数**，逐 symbol 粘性生效）；
      它**只决定保证金占用与强平距离**，永远不改名义额 ⇒ 想放大盈亏要调 `weight`（敞口）。
    · **只有加密域有这个概念**：A 股/ETF 是现货（`leverage ≡ 1`）；期货的杠杆由**合约保证金率**
      决定，不通过这个字段表达。别域写 `leverage≠1` ⇒ 直接拒跑（静默忽略会让人以为"我设了杠杆"）。
    · `notional_lev` **已移除**（2026-11-02，老板裁决 A）：它不是杠杆，是 `weight` 的乘数；
      写了就 fail-closed，并提示改用 `weight` 或 `frac`+`leverage`。
    """
    _params = (getattr(strategy, "config", None) or {}).get("params") or {}
    _lev = _params.get("leverage")
    _nlev = _params.get("notional_lev")
    if _lev is not None:
        try:
            _levf = float(_lev)
        except (TypeError, ValueError) as e:
            raise BadArgs(f"CONFIG.params.leverage={_lev!r} 不是数字") from e
        if _levf < 1 or abs(_levf - round(_levf)) > 1e-9:
            raise BadArgs(
                f"CONFIG.params.leverage={_levf:g} 非法：**交易所杠杆必须是正整数**"
                f"（币安 POST /fapi/v1/leverage 只收整数 1..该合约上限）。"
                f"想放大盈亏请调 `weight`（敞口）或 `frac`+`leverage`，不是调这个字段。")
        # **域守卫（2026-11-02 交易口径统一 P2）**：`leverage` 是币安 USDⓈ-M 的**交易所字段**，
        # A 股/ETF（现货无杠杆）与期货（杠杆由保证金率决定，不叫这个字段）**没有这个量**。
        # 静默忽略会让人以为"我设了杠杆"，实盘却根本没这回事 —— 一律 fail-closed。
        _dom = _domain_of_universe(
            (getattr(strategy, "config", None) or {}).get("universe"))
        if _dom != "crypto" and abs(_levf - 1.0) > 1e-9:
            raise BadArgs(
                f"CONFIG.params.leverage={_levf:g} 非法：只有**加密域**有「交易所杠杆」"
                f"这个字段（币安整数、逐 symbol 生效）。`{_dom}` 域没有杠杆概念 —— "
                f"A 股/ETF 是现货（leverage≡1），期货的杠杆由**合约保证金率**决定、"
                f"不通过这个字段表达。请删掉该参数（或写 1）。")
    if _nlev is not None:
        # 🔴 2026-11-02 移除（老板裁决 A）：`notional_lev` 名字里有 "lev" 却不是杠杆，
        #    而是 `weight` 的乘数 —— 正是"杠杆"被搞混的第二来源。fail-closed（不静默忽略），
        #    否则策略作者会以为自己设了杠杆，实际什么都没发生。
        raise BadArgs(
            f"CONFIG.params.notional_lev={_nlev!r} 已于 2026-11-02 **移除**：它不是杠杆，"
            f"是 `weight` 的乘数（那个名字正是「杠杆」被搞混的来源之一）。"
            f"要放大名义有两条路：① `weight` 直接写目标倍数（名义 = 权益 × weight）；"
            f"② 或 `frac` + `leverage`（保证金 = 权益 × frac，名义 = 保证金 × 杠杆）。")
    if _lev is not None and _nlev is not None:
        try:
            if float(_nlev) > float(_lev) + 1e-9:
                raise BadArgs(
                    f"CONFIG.params.notional_lev={float(_nlev):g} > leverage={float(_lev):g}："
                    f"保证金占用会 >100%（名义/杠杆 > 权益），实盘等于满保证金无缓冲、一插针就强平。"
                    f"要放大敞口请同时把交易所杠杆抬到 ≥ 敞口倍数（整数）。")
        except (TypeError, ValueError):
            pass


def run_to_parquet(
    strategy: LoadedStrategy,
    bars: "str | os.PathLike",
    out: "str | os.PathLike",
    ind: "pd.DataFrame | str | os.PathLike | None" = None,
    ind_sql: str | None = None,
    *,
    allow_short: bool = False,
    tmp_dir: "str | os.PathLike | None" = None,
    weight_rebalance: bool = False,
) -> dict:
    """全量链路（方案 §4：决策序列 = parquet）：信号 SQL + 边沿动作 + 输出，一条 DuckDB 语句完成。

    **零 pandas 中转** —— 全市场 30min 实测：pandas 链路 62s（信号 .df() 41.5s +
    base 17.6s），本链路预期回到原生窗口量级（~22s，count-only 参照 21.7s）。
    ind_sql（2026-09-28 直连改造）：衍生视图 SQL 原文，与 ind 互斥（直连模式）。

    `tmp_dir`（2026-10-15 修 D7，**仅关键字**）：透传给 `StrategyContext` 的 DuckDB
    溢写目录。**调用侧应显式给**（pipeline 给的是 `<回测 out_dir>/tmp`，与
    `sources.py` 的 `<dest>/tmp` 同口径）——缺省链见 `ctx._resolve_tmp_dir`。

    `weight_rebalance`（2026-10-23，DEF-20261022-18，**仅关键字、缺省 False**）：
    目标权重**日频再平衡**。True 时带 `weight` 的行**每根 bar 都出一条决策**
    （`note='wgt:rebalance'`，方向由 `signal` 给）；False 时仍只在信号边沿出决策
    —— **缺省 False 是判据**：既有 run 的 decisions 逐行不变。

    要求：strategy.signals 必须返回 ctx.sql_signal(...) 声明的 SQL（输出
    ts_code/time/signal 三列）。返回 {path, rows, seconds}。
    """
    bars_path = os.fspath(bars)
    out_path = os.fspath(out)
    ctx = StrategyContext(
        bars_path, ind, freq=str(strategy.config["freq"]),
        requires=strategy.requires, ind_sql=ind_sql, tmp_dir=tmp_dir,
    )
    try:
        sig = strategy.signals(ctx)
    except BadArgs:
        raise
    except Exception as e:
        raise BadArgs(f"signals(ctx) 执行失败：{type(e).__name__}: {e}"
                      + restricted_ns_hint(e)) from e
    if not isinstance(sig, SqlSignal):
        raise BadArgs(
            "run_to_parquet 要求 signals(ctx) 返回 ctx.sql_signal(...)（全量零中转）；"
            "pandas 链路请用 run()")

    # 🔴 **定仓 / 杠杆参数守卫**（2026-11-01 起，2026-11-02 抽成函数便于单测）：
    #    `leverage` 是**交易所字段**（正整数、逐 symbol、只决定保证金与前卫距离），
    #    放大盈亏要靠 `weight`；`notional_lev ≤ leverage`。实现见 `check_sizing_params`。
    check_sizing_params(strategy)

    # 策略 SQL → 边沿动作（lag 只向后看，防前视）→ 直接 COPY，全程不进 pandas
    con = ctx._duck()  # noqa: SLF001 — 复用 ctx 的视图与连接
    # 可选 qty 列（manage 契约 v2）：信号 SQL 输出 qty 即直通（买入显式股数）；缺列写 NULL
    try:
        cols = [r[0] for r in con.execute(
            f"SELECT column_name FROM (DESCRIBE ({sig.sql}))").fetchall()]
    except duckdb.Error as e:
        raise BadArgs(f"信号 SQL 无法编译：{e}") from e
    # 🔴 **被丢弃的列必须出声**（DEF-20261026-20 的 Python 半边，2026-10-27）：
    #    信号 SQL 的其余列**一个都不会进 decisions**（下面两个分支的 COPY 都只挑已声明列），
    #    所以 `{sl} AS stop_loss` 这类"以为设了风控"的列在**这里**就消失了 —— 引擎侧
    #    白名单（2026-10-26 落地）根本看不到它，必须在写入侧点出来。
    #    口径是**警告 + 产物字段**（`extra_cols`），不 fail-closed：SQL 里算中间量再投影
    #    是合法写法（存量策略到处这么写），判错等于改口径。详见 `decision_cols` 模块 docstring。
    from .decision_cols import SIGNAL_SQL_COLS, warn_extra
    _cols_audit = warn_extra("signals", cols, consumed=SIGNAL_SQL_COLS)
    qty_expr = "qty" if "qty" in cols else "NULL::BIGINT"
    # 可选 prio 列（契约 v3，2026-09-29）：信号 SQL 输出 prio 即直通（深度选股排序键）
    prio_expr = "prio" if "prio" in cols else "NULL::DOUBLE"
    # 🔴 可选 frac 列（契约 v5，2026-10-16 缺陷单 DEF-20261016-05）：
    #    信号 SQL 输出 `frac` 即直通 —— **逐笔仓位 = 保证金占可用现金比例**（引擎口径；
    #    名义 = frac × 可用现金 × leverage）。修前单遍路径只透 qty/prio ⇒ 策略算出的
    #    逐笔仓位被**静默丢弃**、退回全局 `size_fraction`（每笔相同）：
    #    实测同一策略同区间 固定仓位 −6.1% vs 波动率定仓 +20.1% —— 不是精度差异，是口径不同。
    #    ⚠️ **缺列时不加该列**（不是"恒填 NULL"）：与 `reduce_only` 契约 v4 同款 ——
    #    既有 run 的 decisions 文件**逐字节不变**（sha256 可核），引擎 `input.rs`
    #    对缺列自动 `NULL::DOUBLE AS frac`，两条路径行为一致。
    has_frac = "frac" in cols
    frac_col = "frac" if has_frac else "NULL::DOUBLE"   # nn CTE 里的取值（列名恒有）
    frac_sel = ", frac" if has_frac else ""             # 是否把该列**输出**到 decisions
    # 🔴 **可选 `weight` 列**（契约 v6 / P4，2026-10-19）：信号 SQL 输出 `weight` 即直通 ——
    #    **目标权重**（该标的市值 / 当前权益；K 只等权写 1/K）。引擎按
    #    「权益×weight − 已有市值」补买 ⇒ 消除 `size_fraction` 逐笔顺序扣减造成的
    #    几何递减（实测 8 只组合 top1 权重 0.80）。
    #    ⚠️ 缺列时不加该列（不是恒填 NULL）：与 frac/reduce_only 同款 ——
    #    既有 run 的 decisions 文件**逐字节不变**（sha256 可核）。
    has_weight = "weight" in cols
    weight_col = "weight" if has_weight else "NULL::DOUBLE"  # nn CTE 里的取值
    weight_sel = ", weight" if has_weight else ""            # 是否输出到 decisions
    # 🔴 **目标权重日频再平衡**（DEF-20261022-18，2026-10-23，**opt-in**）：
    #    `weight_rebalance=True` 时，凡是带 `weight` 的行**每根 bar 都出一条决策**
    #    （不再只在信号边沿出）—— 否则"目标权重下移"永远没有决策去表达它。
    #    · 方向由 `signal` 给（1=多 / -1=空），`weight>0` 才是有效目标；
    #    · `weight` 为 NULL 或 0 的行**仍走原边沿逻辑**（平仓/保持靠信号边沿）；
    #    · 需要 SQL 里真有 `weight` 列，否则这个开关没有载体 ⇒ fail-closed。
    if weight_rebalance and not has_weight:
        raise BadArgs(
            "weight_rebalance=True 要求信号 SQL 输出 `weight` 列（目标市值/权益）—— "
            "没有 weight 就没有「目标」，日频再平衡无从谈起")
    _rb_where = ("weight IS NOT NULL AND weight > 0 AND signal <> 0 AND nxt IS NOT NULL"
                 if weight_rebalance else "FALSE")
    # 🔴 可选 `leverage` / `close_frac` 列（契约 v7，2026-10-22；缺陷单 DEF-20261022-03）：
    #    · `leverage`  = **每笔杠杆**（加密域消费：这一笔用几倍；缺列 ⇒ 引擎回落全局
    #      `--leverage`）—— 「多空各自不同杠杆」的载体（用全局杠杆替代会让强平从 5 次
    #      爆到 32 次，见缺陷单 §4.2）；
    #    · `close_frac`= **部分平仓比例**（平仓决策只平掉当前持仓的该比例；缺列 ⇒ 全平）
    #      —— 「动态减仓/月度削峰」的载体（`entry_scale` 只缩开仓，缩不了已持仓）。
    #    ⚠️ 与 frac/weight 同款：**缺列时不加该列**（不是恒填 NULL）⇒ 既有 run 的
    #    decisions 文件**逐字节不变**（sha256 可核）；引擎 `input.rs` 对缺列自动
    #    `NULL::DOUBLE AS leverage/close_frac`，两条路径行为一致。
    has_lev = "leverage" in cols
    lev_col = "leverage" if has_lev else "NULL::DOUBLE"
    lev_sel = ", leverage" if has_lev else ""
    has_cf = "close_frac" in cols
    cf_col = "close_frac" if has_cf else "NULL::DOUBLE"
    cf_sel = ", close_frac" if has_cf else ""
    # 🔴 契约 v8（2026-11-08 / DEF-20261108-03 腿账本）：`leg` = **腿标签**（VARCHAR）。
    #    与 close_frac 同款：**缺列时不加该列**（不是恒填 NULL）⇒ 既有 run 的 decisions
    #    文件**逐字节不变**（sha256 可核；实测缺省路径产物仍 = `7e9de08f…`）。
    #    ⚠️ 它是字符串列，**不得**走数值归一（`pd.to_numeric` 会把整列变 NULL ⇒
    #    "列在、值没了"，与 `stop_loss` 同族病）。
    has_leg = "leg" in cols
    leg_col = "leg" if has_leg else "NULL::VARCHAR"
    leg_sel = ", leg" if has_leg else ""
    # 🔴 契约 v9（2026-11-10/11，加密域重构 W3 的 B5）：`stop_px` = 价格触发型止损价位（DOUBLE）。
    #    与 leg/close_frac **同款**：缺列时不加该列（不是恒填 NULL）⇒ 既有 run 的 decisions
    #    文件**逐字节不变**；带列时透传（引擎只在 `--bar-path != off` 时才允许它非空）。
    #    ⚠️ 这条透传是 B5 的**真缺口**：`SIGNAL_SQL_COLS` 声明过该列后 `warn_extra` 就不再提示
    #    "未被消费"，若这里也不透传，列会**全程静默消失**且所有探针都是绿的。
    has_stop = "stop_px" in cols
    stop_col = "stop_px" if has_stop else "NULL::DOUBLE"
    stop_sel = ", stop_px" if has_stop else ""
    # 🔴 **价位只属于"开新"那一侧**（2026-11-11，lead 批）：分支 ① 是**反手第一步·平旧**
    #    （`reduce_only=TRUE`、`step=0`）—— 引擎的守卫是「`reduce_only` 且带价位 ⇒ 拒单」
    #    ⇒ 若把 `stop_px` 也塞进分支 ①，**反手会整条被打掉**（`runner.py` 本文件下方记着
    #    当年 CRITICAL-1 实测"24/24 反手点缺开仓腿"，同一个位置不能再犯）。
    #    判据：反手点 `step=0` 行 `stop_px` **全 NULL** / `step=1` 行非空。
    stop_sel_close = ", CAST(NULL AS DOUBLE) AS stop_px" if has_stop else ""
    # 🔴 allow_short（2026-10-03，加密域专属）：`_edges_to_actions` 的 SQL 同构版。
    #    值域 {-1,0,1} = 目标方向；**反手发两条同刻决策**（step=0 平旧 + reduce_only、
    #    step=1 开新）—— 与 `manage` 的 `ctx.target()` 同构，理由同：引擎「每条决策
    #    朝目标走一步」。⚠️ 平旧那条**必须带 reduce_only**：两条同刻 sell 在引擎里
    #    只按 (fill_time, 卖先于买, time, prio, ts_code) 排序 ⇒ 顺序不定，而
    #    「持空时再收一条不带 reduce_only 的 sell」= **加空**（灾难）。带上它以后
    #    两种顺序都安全（详见 references「目标方向协议」）。
    if allow_short:
        # 值域守门：越界值若落进 CASE 的 ELSE 会**静默变 hold**，故先查一次
        try:
            bad = con.execute(
                f"SELECT count(*) FROM ({sig.sql}) s "
                f"WHERE signal IS NULL OR signal NOT IN (-1, 0, 1)").fetchone()[0]
        except duckdb.Error as e:
            raise BadArgs(f"信号 SQL 值域检查失败：{e}") from e
        if int(bad):
            raise BadArgs(f"加密域信号值域须为 {{-1,0,1}}，有 {bad} 行越界"
                          f"（-1=目标持空 / 0=目标空仓 / 1=目标持多）")
        full = f"""
        COPY (
          WITH n AS (
            SELECT *, lag(signal, 1) OVER (PARTITION BY ts_code ORDER BY time) AS prev,
                   -- `nxt`：该标的**下一根 bar 是否存在**（2026-10-23，DEF-20261022-18）。
              -- 日频再平衡行只在"有下一根 bar 可成交"时出 —— 否则每轮都会在区间末端
              -- 多出一条 `决策后无可用 bar（区间末端）` 拒单（实测每 run 1 条，纯噪声）。
              -- ⚠️ 只在 `weight_rebalance=True` 时被引用；关着时该列不参与任何判定。
                   lead(time) OVER (PARTITION BY ts_code ORDER BY time) AS nxt
            FROM ({sig.sql}) s
          ), nn AS (
            SELECT ts_code, time, signal, {qty_expr} AS qty, {prio_expr} AS prio,
                   {frac_col} AS frac, {weight_col} AS weight,
                   {lev_col} AS leverage, {cf_col} AS close_frac, {leg_col} AS leg,
                   {stop_col} AS stop_px,
                   coalesce(prev, 0) AS prev, nxt
            FROM n
          )
          SELECT * FROM (
            -- ① 反手第一步：平旧（reduce_only ⇒ 引擎只允许平反向持仓，同向/空仓拒单）
            SELECT ts_code, time, signal, qty, prio{frac_sel}{weight_sel}{lev_sel}{cf_sel}{leg_sel}{stop_sel_close},
                   CASE WHEN prev = 1 THEN 'sell' ELSE 'buy' END AS action,
                   'sig:close' AS note, 0 AS step, TRUE AS reduce_only
            FROM nn WHERE (prev = 1 AND signal = -1) OR (prev = -1 AND signal = 1)
            UNION ALL
            -- ② **日频再平衡行**（DEF-20261022-18，2026-10-23，opt-in）：
            --    带 `weight` 的行**每根 bar 都出一条决策**，方向由 `signal` 给。
            --    这是"目标权重下移能被表达"的唯一载体 —— 只在边沿出决策时，
            --    同一信号（持多）期间永远没有第二条决策去减仓（缺陷单 §1 的现象）。
            --    `reduce_only=false`：这条决策既可能加也可能减，方向由**目标 vs 现有**决定
            --    （引擎 `open_by_weight` 在 `--weight-rebalance` 下双向）。
            SELECT ts_code, time, signal, qty, prio{frac_sel}{weight_sel}{lev_sel}{cf_sel}{leg_sel}{stop_sel},
                   CASE WHEN signal > 0 THEN 'buy' ELSE 'sell' END AS action,
                   'wgt:rebalance' AS note, 1 AS step, FALSE AS reduce_only
            FROM nn WHERE {_rb_where}
            UNION ALL
            -- ③ 其余行（原边沿逻辑；`weight_rebalance=False` 时 `_rb_where=FALSE`
            --    ⇒ 本支覆盖**全部行**，行集与改动前逐行相同）。
            --    反转行在这里给出的正是「开新」那条（signal=-1,prev>=0 → sell /
            --    signal=1,prev<=0 → buy；note='sig:open'、reduce_only=false），
            --    ① 只负责平旧那条。2026-10-05 全项目 review CRITICAL-1：原先此处写成
            --    WHERE NOT (反转) ⇒ 反手只平不开（实测 24/24 个反手点缺开仓腿，
            --    该 run 开仓类 679 vs 平仓类 703）。回归见 tests/test_crypto.py 5b 段。
            SELECT ts_code, time, signal, qty, prio{frac_sel}{weight_sel}{lev_sel}{cf_sel}{leg_sel}{stop_sel},
                   -- 🔴 **必须判边沿**（不能只看 signal 的值）：信号是"目标方向"，
                   -- 保持窗内同值会连续出现 N 根，若每根都出 buy ⇒ **连环加仓**
                   -- （实测 17 根 = 17 次 increase，且引擎对未知 action 宽松，
                   --  `hold` 也会被当 buy 执行）。只有 `prev ≠ signal` 才是边沿。
                   CASE WHEN signal = 1 AND prev <= 0 THEN 'buy'
                        WHEN signal = -1 AND prev >= 0 THEN 'sell'
                        WHEN signal = 0 AND prev = 1 THEN 'sell'
                        WHEN signal = 0 AND prev = -1 THEN 'buy'
                        ELSE 'hold' END AS action,
                   CASE WHEN (signal = 1 AND prev <= 0) OR (signal = -1 AND prev >= 0)
                             THEN 'sig:open'
                        WHEN signal = 0 AND prev <> 0 THEN 'sig:close'
                        ELSE '' END AS note,
                   1 AS step,
                   -- 🔴 **所有平仓类都必须带 reduce_only**（不只是反手第一步）：
                   -- 信号驱动的平仓与 `manage` 的止损/到期会**重复**（5m 下更常见），
                   -- 先到者成交后，后到的那条若不带该位，就会在空仓/反向持仓上
                   -- **变成开仓或加仓**（加密 `sell` 空仓=开空）。带上它 ⇒ 空仓/同向
                   -- 一律拒单（进 rejects、可观测），语义才闭合。
                   (signal = 0 AND prev <> 0) AS reduce_only
            FROM nn WHERE NOT ({_rb_where})
          ) u
          ORDER BY time, action, ts_code, step   -- 确定性行序 → 产物可复现
        ) TO '{out_path.replace(chr(39), chr(39) * 2)}' (FORMAT PARQUET)
        """
    else:
        # 🔴 2026-10-21 审查 **B3**：**A 股/ETF 也要值域守门**（与加密分支同一口径）。
        #    修前这里没有守门：`-1` / `2` / `NULL` 落进 CASE 的 ELSE ⇒ **静默变 hold**，
        #    卖出边沿被吞、仓位永不平，而 rc=0 无提示（只有"全越界"时引擎来一句
        #    "没有任何 buy/sell 事件"，文案还误导成"策略没信号"）。
        #    值域 = {0,1}（A 股是**买卖边沿**，不是目标方向；-1 属加密域语义）。
        try:
            bad = con.execute(
                f"SELECT count(*) FROM ({sig.sql}) s "
                f"WHERE signal IS NULL OR signal NOT IN (0, 1)").fetchone()[0]
        except duckdb.Error as e:
            raise BadArgs(f"信号 SQL 值域检查失败：{e}") from e
        if int(bad):
            raise BadArgs(
                f"A股/ETF 信号值域须为 {{0,1}}（1=入场边沿 / 0=离场边沿），有 {bad} 行越界"
                f" —— 越界值此前会被 CASE 的 ELSE **静默当 hold**（卖出被吞、仓位永不平，rc=0）")
        full = f"""
        COPY (
          SELECT ts_code, time, signal,
                 CASE WHEN signal = 1 AND prev = 0 THEN 'buy'
                      WHEN signal = 0 AND prev = 1 THEN 'sell'
                      ELSE 'hold' END AS action,
                 '' AS note,
                 {qty_expr} AS qty,
                 {prio_expr} AS prio{frac_sel}{weight_sel}{lev_sel}{cf_sel}{leg_sel}
          FROM (
            SELECT *, lag(signal, 1) OVER (PARTITION BY ts_code ORDER BY time) AS prev
            FROM ({sig.sql}) s
          ) e
          ORDER BY time, action, ts_code    -- 确定性行序（与 write_decisions 同键）→ 产物可复现
        ) TO '{out_path.replace(chr(39), chr(39) * 2)}' (FORMAT PARQUET)
        """
    t0 = time.perf_counter()
    _q = out_path.replace(chr(39), chr(39) * 2)
    try:
        con.execute(full)
        rows = int(con.execute(
            f"SELECT count(*) FROM read_parquet('{_q}')"
        ).fetchone()[0])
        # 🔴 逐行校验（2026-11-01）：CONFIG 层挡住了配置写法，这里挡 SQL 里算出来的逐笔杠杆
        #    （策略可以把 leverage 写在 SQL 的 SELECT 里，绕开 CONFIG）⇒ 两处都挡才叫 fail-closed。
        if lev_sel:
            _nbad = int(con.execute(
                f"SELECT count(*) FROM read_parquet('{_q}') WHERE leverage IS NOT NULL "
                f"AND (leverage < 1 OR abs(leverage - round(leverage)) > 1e-9)"
            ).fetchone()[0])
            if _nbad:
                _sample = con.execute(
                    f"SELECT DISTINCT leverage FROM read_parquet('{_q}') WHERE leverage IS NOT NULL "
                    f"AND (leverage < 1 OR abs(leverage - round(leverage)) > 1e-9) LIMIT 5"
                ).fetchall()
                try:
                    os.remove(out_path)   # 不留"实盘执行不了"的产物
                except OSError:
                    pass
                raise BadArgs(
                    f"决策里有 {_nbad} 行的 leverage 不是正整数（样例 {[r[0] for r in _sample]}）："
                    f"**交易所杠杆只能是整数**（币安 POST /fapi/v1/leverage 收 1..该合约上限的整数）。"
                    f"要放大盈亏改 `weight`（敞口）或 `frac`+`leverage`，别改这个字段。已删除产物 {out_path}")
    except duckdb.Error as e:
        raise BadArgs(f"全量信号链路执行失败：{e}") from e
    finally:
        con.close()
    return {"path": out_path, "rows": rows, "seconds": time.perf_counter() - t0,
            # DEF-20261026-20：本条决策链上"写了但引擎不读"的列（会被丢弃）
            "extra_cols": _cols_audit["extra_cols"],
            "diag_cols": _cols_audit["diag_cols"],
            "cols_audit": _cols_audit}
