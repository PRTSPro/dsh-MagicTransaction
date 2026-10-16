"""回测管线：策略文件 → run_to_parquet → strategy.exe 撮合 → 摘窄指标。

独立成模块（不放 cli/loop 内）以免相互循环依赖：loop.step 的 backtest 步内建调用它，
cli 只是薄壳。结果只留 perf/stats 等窄指标 —— 方案 §6.4：**代码算数，Agent 解读**。

两条路径（manage 契约 §4）：
- 无 `manage(ctx)`：单遍（entries → 撮合），与既有行为零差异；
- 有 `manage(ctx)`：**两遍** —— 试跑（--trial --emit-state）→ manage 逐事件 → merge →
  终跑；`converge`（默认 1）>1 时按 manage 决策被拒情况迭代收敛。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .errors import BadArgs, Rejected
from .sources import INTRADAY_KLINE_RETIRED_MSG, KLINE_RETIRED_MSG

#: 仓库根（`apps\strategy\pipeline.py` → `E:\A-data`）—— 只用于定位**产物型资产**
#: （如 `报告\元数据\crypto\mmr_tiers.json`：逐符号维持保证金档位，D-MMR 的输入）。
REPO_ROOT = Path(__file__).resolve().parents[2]

STRATEGY_EXE = os.environ.get(
    "STRATEGY_EXE",
    r"E:\A-data\scripts\md_tools\target\release\strategy.exe",
)


# ETF 公司行为事件表（2026-10-11 新增）：ETF 事实层是「原始价 + 复权因子」双视图，撮合走原始价，
# 而 A 股除权除息事件表 parquet_v2\xdxr **不含 ETF** ⇒ 份额折算/分红当日持仓市值凭空跳空。
# 事件表由 scripts\v2\落地\ETF公司行为.py 从复权因子阶跃派生（列契约与 xdxr 同构）。
ETF_CA_EVENTS = Path(r"E:\A-data\parquet_v2\etf\etf_ca.parquet")


def _run_exe(exe: str, bars: str, decisions: str, fill_mode: str, defer_max: str,
             extra: list[str] | None = None) -> dict[str, Any]:
    """调 strategy.exe backtest，返回 envelope data（失败 → BadArgs）。"""
    extra = list(extra or [])
    cmd = [exe, "backtest", "--bars", bars, "--decisions", decisions,
           "--fill-mode", fill_mode]
    # 🔴 `--defer-max` **只在 A 股侧注入**（2026-10-02 全项目审查 rust-strategy-02）：
    # 它是 A 股专属（"推迟成交上限"，配合涨跌停/停牌），加密 7×24 无此概念，期货无涨跌停停牌
    # 撮合推迟概念。引擎侧对异域旗标 **fail-closed**（bad_args）。
    # ⚠️ 2026-10-13：判据原先是 `"crypto" not in extra`（**对列表做子串匹配**）—— 期货域
    # 加进来后它命中"非 crypto"分支 ⇒ 注入空值 `--defer-max ""` ⇒ 引擎报"非整数"而回测
    # 一条都跑不起来。改成**读 `--market` 的实际取值**（新增域自动正确，不再逐个加名字）。
    _mkt = extra[extra.index("--market") + 1] if "--market" in extra else "ashare"
    if _mkt not in ("crypto", "fut"):
        cmd += ["--defer-max", defer_max]
    cmd += extra + ["--json"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not r.stdout.strip():
        raise BadArgs(f"回测无输出 rc={r.returncode}: {r.stderr[:400]}")
    out = json.loads(r.stdout)
    if not out.get("ok"):
        e = out.get("error") or {}
        code = str(e.get("code") or "error")
        msg = f"回测失败 {code}: {e.get('message')}"
        # 🔴 XD-03（2026-10-11）：引擎已分好的错误类**不许压平** —— 修复前一律 raise
        # BadArgs ⇒ rejected/db_locked（rc=1）与内部错（rc=3）全变 bad_args(rc=2)，
        # 上层（loop/CLI/技能）无法分流处置。按引擎 error.code 同类重抛：
        # bad_args→BadArgs(2)；rejected/db_locked→Rejected(1，同引擎退出码)；
        # 其余→RuntimeError（cli 兕底 rc=3）。
        if code == "bad_args":
            raise BadArgs(msg)
        if code in ("rejected", "db_locked"):
            raise Rejected(msg)
        raise RuntimeError(msg)
    return out["data"]


def _tstr(times: "Any", t_ty: str) -> "Any":
    """决策时间列 → 与引擎 CAST(time AS VARCHAR) 同格式（日频=YYYY-MM-DD，含时=全时间戳）。"""
    from .managed import fmt_times
    return fmt_times(times, t_ty)


def _mgr_time_keys(mgr_decisions, t_ty: str, is_ts: bool | None = None,
                   day_offset_s: float | None = None):
    """manage 决策的 (time, code, side) 键集合（time 与引擎 decision_time 同格式）。

    `is_ts`（决策是否含时刻）**必须与 managed.merge 同源** —— 2026-10-01（全项目 review）
    修：原先由 `t_ty`（bars 时间类型）推断，在「bars 为 TIMESTAMP 但 entries 值全为 00:00:00」
    时与 merge 分歧（merge 不补 15:00、这里补），键对不上引擎回传的 decision_time →
    **剪枝与 manage_rejects 计数静默为 0**（tests/test_manage.py 的 pruned 用例因此 FAIL）。
    缺省仍按 t_ty 推断（向后兼容），调用侧应显式传 `entries_have_clock(entries_df)`。

    `day_offset_s` 同理**必须与 merge 同源**（2026-10-02 交付评估 B5）：
    A 股 15:00 / 加密 23:59:59；不一致会让加密侧的剪枝与拒单计数再次静默归零。
    """
    return set(_mgr_row_keys(mgr_decisions, t_ty, is_ts, day_offset_s))


def _mgr_row_keys(mgr_decisions, t_ty: str, is_ts: bool | None = None,
                  day_offset_s: float | None = None) -> list:
    """manage 决策的**逐行** (time, code, action) 键 —— 口径与 _mgr_time_keys 完全同源，
    只是**保留行序**（剪枝要按下标过滤，集合不够用；2026-10-05 review）。"""
    from .managed import ASHARE_DAY_OFFSET_S, _to_td_scalar
    if is_ts is None:
        is_ts = "DATE" != t_ty.upper()
    off = ASHARE_DAY_OFFSET_S if day_offset_s is None else day_offset_s
    t = mgr_decisions["time"].map(lambda s: _to_td_scalar(str(s), is_ts, day_offset_s=off))
    return list(zip(_tstr(t, t_ty), mgr_decisions["ts_code"], mgr_decisions["action"]))


def _rej_code(r: dict[str, Any]) -> Any:
    """拒单行里的标的键 —— **两域列名不同**：A 股引擎用 `ts_code`，加密引擎用 `symbol`
    （`engine_crypto` 的 rejects JSON）。取不到返回 None（该行自然不匹配任何键）。
    """
    return r.get("ts_code", r.get("symbol"))


def _rejected_manage_keys(data: dict[str, Any], mgr_decisions, t_ty: str,
                          is_ts: bool | None = None,
                          day_offset_s: float | None = None) -> set:
    """本轮被拒的 manage 决策键集合（(time, code, side)）——剪枝用。"""
    if mgr_decisions is None or len(mgr_decisions) == 0:
        return set()
    keys = _mgr_time_keys(mgr_decisions, t_ty, is_ts, day_offset_s)
    return {(r["decision_time"], _rej_code(r), r["side"]) for r in data.get("rejects", [])
            if (r["decision_time"], _rej_code(r), r["side"]) in keys}


def _n_sig_rows(df) -> int:
    """信号腿行数（note 以 sig: 开头）—— 剪枝守门用（2026-10-05 review）。"""
    if df is None or len(df) == 0 or "note" not in getattr(df, "columns", []):
        return 0
    return int(df["note"].astype(str).str.startswith("sig:").sum())


def _prune_mgr_decisions(mgr, keys: set, t_ty: str, is_ts: bool | None = None,
                         day_offset_s: float | None = None):
    """**只从 manage 侧**剪掉被拒决策，返回新的 ManageResult（信号腿一行不动）。

    🔴 2026-10-05 review 复核修正（原结论 low 的依据不成立）：原实现 _drop_manage_decisions
    从**合并后的 final** 按 (time, code, action) 删行，而该键**不区分来源** —— 加密双向路径下
    manage 的止损/平仓与信号腿同刻、同标的、同 action 时，**信号腿被一起删掉**。
    实测产物 run_cost_ab_5m_263089：entries = 679 个 sig:open + 703 个 sig:close，
    而 decisions_final 只有 640 + 601（+321 manage）= 1562 ⇒ **39 个开仓腿、102 个平仓腿
    在终跑里根本不存在**（终跑 trades 679 笔，141 个丢失键同刻命中 0 ⇒ 确实没执行），
    与已修的 critical 同族（信号 != 执行）。现口径：manage 侧剪枝后重新 merge ——
    拒单照样清零、信号腿不再受损；守门断言见 _n_sig_rows（pipeline 调用处）。
    """
    if not keys or mgr is None or len(getattr(mgr, "decisions", [])) == 0:
        return mgr
    rk = _mgr_row_keys(mgr.decisions, t_ty, is_ts, day_offset_s)
    keep = [i for i, kk in enumerate(rk) if kk not in keys]
    if len(keep) == len(rk):
        return mgr
    import dataclasses
    return dataclasses.replace(mgr, decisions=mgr.decisions.iloc[keep].reset_index(drop=True))


def _count_manage_rejects(data: dict[str, Any], mgr_decisions, t_ty: str,
                          is_ts: bool | None = None,
                          day_offset_s: float | None = None) -> int:
    """终跑拒单中归属 manage 决策的数量（按 (time, code, side) 匹配，契约 §4 上报口径）。"""
    if mgr_decisions is None or len(mgr_decisions) == 0:
        return 0
    keys = _mgr_time_keys(mgr_decisions, t_ty, is_ts, day_offset_s)
    return sum(1 for r in data.get("rejects", [])
               if (r["decision_time"], _rej_code(r), r["side"]) in keys)


def _is_all_syms(x: Any) -> bool:
    """标的声明是不是「全池」标记（`all` / `ALL` / `*`，str 或单元素列表）—— 与
    `sources.materialize_bars_crypto` 的 `all_mode` 判定**同一口径**（两处别各写一套）。"""
    if x is None:
        return False
    xs = [x] if isinstance(x, str) else list(x) if isinstance(x, (list, tuple)) else []
    xs = [str(s).strip().upper() for s in xs if str(s).strip()]
    return len(xs) == 1 and xs[0] in ("ALL", "*")


def _universe_mode(pl: dict, strat) -> str:
    """universe_mode 解析（2026-09-30 池资产化）：pl 覆盖 > CONFIG > 缺省 "union"。

    - "union"（默认，既有行为）：universe 解析为**区间重叠并集**代码集，池区间不下推引擎；
    - "daily"：数据源期额外物化 **in_universe** 列（当日是否在池）——
      把"逐日成分"从每个策略自己 join 池区间表，上提为框架能力。
    """
    m = str(pl.get("universe_mode")
            or (strat.config or {}).get("universe_mode") or "union").strip()
    if m not in ("union", "daily"):
        raise BadArgs(f'universe_mode 须为 "union" 或 "daily"，得到 {m!r}')
    return m


def _eff_params(engine_json: dict, fill_mode: str, defer_max: str, sell_fill,
                defaults_applied: list, rounds) -> dict:
    """生效口径（引擎自报优先）+ 缺省清单 —— 落进 run.json（MINE-01 / PY-02）。

    ⚠️ `defer_max` 对**加密域记 None**：该参数是 A 股专属（推迟成交上限，配合涨跌停/停牌），
    `_run_exe` 明确不对加密注入（引擎侧对异域旗标 fail-closed）—— 记成 3 会是"假生效值"。
    """
    _cfg = (engine_json or {}).get("config") or {}
    _is_crypto = str(_cfg.get("market") or "") == "crypto"
    return {
        "fill_mode": fill_mode,
        "sell_fill": sell_fill,
        "defer_max": None if _is_crypto else defer_max,
        "capital": _capital_effective(engine_json),
        # A 股成本四件套的**实际生效值**（引擎回显，含 overridden 清单）—— 加密域无此键 ⇒ None。
        # 成本假设必须进产物：看不见"按什么费率算的"就无法复现（2026-10-12）。
        "fees": _cfg.get("fees"),
        "converge_rounds": rounds,
        "defaults_applied": list(defaults_applied),
    }


def _emit_report(res: dict, *, strat, strategy_path: str, bars: str, out_dir, pl: dict,
                 start, end, fill_mode: str) -> None:
    r"""按规范落盘回测产物（正本 apps/strategy/reports.py）；`report_root=None` 显式跳过。

    默认写入 E:\A-data\报告\回测\<策略名>\<时刻>_<区间>_<模式>\；
    测试传 report_root=None 避免污染产物区。
    """
    if "report_root" in pl and pl["report_root"] is None:
        return
    from . import reports as _reports
    pool_fp = None
    _pool_err = None
    try:
        from .universe import resolve as _uresolve
        spec = strat.config.get("universe") or []
        if spec:
            s0 = start or str(strat.config["period"][0])
            e0 = end or str(strat.config["period"][1])
            _um = _universe_mode(pl, strat)
            pool_fp = _uresolve(spec, s0, e0, daily=(_um == "daily"))
            pool_fp.pop("codes", None)          # 指纹不存全量代码
            _iv = pool_fp.pop("intervals", None)
            pool_fp["universe_mode"] = _um      # 逐日模式的口径留痕（2026-09-30）
            if _iv is not None:
                pool_fp["intervals_n"] = len(_iv)
                pool_fp["intervals_sha256"] = hashlib.sha256(
                    "\n".join(f"{c}|{a}|{b}" for c, a, b in _iv).encode("utf-8")
                ).hexdigest()
    except Exception as e:                       # noqa: BLE001 —— 池指纹失败不阻断
        # 🔴 **错误必须留痕，不能纯吞**（2026-10-02 全项目审查 SP-04 修）：
        # 原先 `except Exception: pool_fp = None` 把**所有**错误（含代码缺陷导致的
        # AttributeError）都静默降级成"没有池指纹" ⇒ 加密 run 的产物/manifest
        # 静默缺 universe 指纹（A 股有），复现凭据只剩策略文件；
        # 真正的 resolve 缺陷也被一并掩盖，没人会去修。
        # 语义不变（仍不阻断回测），但把异常类型与消息带进产物与 stderr。
        pool_fp = None
        _pool_err = f"{type(e).__name__}: {e}"
        print(f"[warn] universe 指纹解析失败（不阻断回测）：{_pool_err}",
              file=sys.stderr)
    try:
        # `market` 从**装配元数据**取（`materialize_bars_crypto` 会写 `"market": "crypto"`），
        # 而不是当参数传 —— `_emit_report` 的签名里没有它，写 `market=market` 会抛
        # NameError 并被下面的 `except Exception` **静默吞成 report_error**
        # （2026-10-02 本会话实测踩到：报告没落盘、测试里"未找到 report.md"）。
        _market = str((res.get("bars_source") or {}).get("market") or "ashare")
        run_dir = _reports.write_run_artifacts(
            res, strategy_path=strategy_path, strategy_name=strat.name, out_dir=str(out_dir),
            report_root=pl.get("report_root"), bars_path=bars,
            start=start, end=end, mode=str(pl.get("mode", "full")),
            params=strat.params, pool=pool_fp, pool_error=_pool_err,
            market=_market,
            fill_mode=(res.get("effective_params") or {}).get("fill_mode") or fill_mode,
            sell_fill=(res.get("effective_params") or {}).get("sell_fill"),
            defer_max=str((res.get("effective_params") or {}).get("defer_max") or 3),
            index_code=pl.get("index_code", "000300.SH"),
            capital=(res.get("effective_params") or {}).get("capital"),
            defaults_applied=(res.get("effective_params") or {}).get("defaults_applied"),
            converge=int(pl.get("converge", 4)) if strat.manage is not None else None,
            comparison_md=pl.get("comparison_md"))
        res["run_dir"] = run_dir
    except Exception as e:                       # noqa: BLE001 —— 产物失败不阻断回测结果
        # 🔴 2026-10-13：`{type}: {msg}` 对"元组解包失败"这类错误**完全不够定位**
        # （实测只得到 `ValueError: too many values to unpack (expected 2)`，
        #  连是哪个函数、哪一行都没有）。`ADATA_DEBUG=1` 时打印完整栈。
        if os.environ.get("ADATA_DEBUG"):
            import traceback
            traceback.print_exc()
        res["report_error"] = f"{type(e).__name__}: {e}"
        # ⚠️ 静默吞掉产物错误会让"报告没生成"变成无声事件（本会话就踩了）——
        # 至少打到 stderr，别让人对着空目录猜。
        print(f"[warn] 回测产物落盘失败（不阻断回测结果）：{res['report_error']}",
              file=sys.stderr)


def _patch_sizing_ref(run_dir: "str | None", meta: dict) -> None:
    """把「权益反馈轮」信息补进产物（run.json / metrics.json）。

    产物由**最后一轮**写出，而反馈轮次信息在它之后才知道 ⇒ 显式回填（原子写）。
    复现凭据必须自证"这次的目标金额是按哪一轮的权益算的"——否则事后无法分辨
    某次 run 用的是 NAV 代理（近似）还是实际权益（精确）。
    """
    if not run_dir:
        return
    import json
    import os
    for name in ("run.json", "metrics.json"):
        p = Path(run_dir) / name
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            d["sizing_ref"] = meta
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as e:                       # noqa: BLE001 —— 回填失败不阻断
            print(f"[warn] sizing_ref 回填 {name} 失败：{type(e).__name__}: {e}",
                  file=sys.stderr)


def _capital_effective(engine_json: dict) -> float | None:
    """引擎**自报的生效 capital**（`config.capital`）。

    2026-10-03 review PY-02：产物原先只记"传入值"，`capital=null` 实跑 1e6
    ⇒ 按 run.json 复现得不到同结果（引擎自报的生效 config 被整个丢弃）。
    """
    try:
        return float(((engine_json or {}).get("config") or {}).get("capital"))
    except (TypeError, ValueError):
        return None


def _decisions_digest(final) -> str:
    """最终决策集指纹（收敛判据：相邻两轮决策集一致 → 不动点）。"""
    import hashlib
    import pandas as pd
    d = final.copy()
    d["_t"] = pd.to_datetime(d["time"]).astype(str)
    sub = d[["_t", "action", "ts_code", "qty"]]
    lines = ["|".join(str(v) for v in row) for row in sub.itertuples(index=False, name=None)]
    return hashlib.sha1("\n".join(sorted(lines)).encode("utf-8")).hexdigest()


def run_backtest_pipeline(pl: dict[str, Any]) -> dict[str, Any]:
    """pl 需含 strategy（策略文件）与 bars（快照）；可选 out_dir/fill_mode/defer_max/exe/
    converge（manage 迭代上限）/max_positions（缺省读策略 params）。"""
    import pandas as pd

    from .loader import apply_params_override, load
    from .runner import run_to_parquet

    strategy_path = str(pl["strategy"])
    out_dir = Path(pl.get("out_dir") or Path(strategy_path).parent)
    out_dir.mkdir(parents=True, exist_ok=True)

    strat = load(strategy_path)
    if pl.get("params_override"):
        # 参数覆盖（对照实验/寻优/调参用）：写回 **CONFIG["params"] 本体**；
        # 键未在 params 声明 → bad_args（2026-09-27 参数规范，防拼错静默失效）
        apply_params_override(strat, pl["params_override"])
    if pl.get("universe"):
        # 池覆盖（2026-09-27）：换池 = 调用侧一行参数（kline 源按此解析成分；快照源不受影响）
        strat.config["universe"] = list(pl["universe"])
    # 目标金额口径的**权益反馈通道**（2026-10-11）：管线把上一轮的**实际权益**（parquet 路径）
    # 注入 params，策略侧 `p.get("equity_ref")` 读取；未注入时策略用自己的近似口径（NAV 代理）。
    # 🔴 必须写 `strat.config["params"]`（= 模块级 `CONFIG["params"]` 本体）：
    #   `strat.params` 是**副本**（loader L114 `return dict(...)`），而策略读的是
    #   `p = CONFIG["params"]` ⇒ 写副本是**惰性注入**（实测：机制"跑了"、轮次与指纹都记了，
    #   但 qty 逐值不变、结果与关闭时逐位相同 —— 与本仓"惰性参数"是同一类静默失效）。
    if pl.get("equity_ref"):
        strat.config.setdefault("params", {})["equity_ref"] = str(pl["equity_ref"])

    # ---- 目标金额口径：**权益反馈轮**（2026-10-11 新增，opt-in） ----
    # 问题：引擎买入口径 = 「可用现金 × 比例」**逐笔顺序扣减** ⇒ 表达不了目标权重/等权组合
    # （实测 8 只组合 top1 权重 0.80、top3 0.95；同一份信号换 prio 从 −12% 摆到 +107%）。
    # 正解是策略侧输出 `qty`（显式股数，引擎支持），但**单遍路径没有账户态** ⇒ 目标金额
    # 只能估（NAV 代理）—— 实测残留 7 笔"资金不足"拒单、权重偏离（top1 0.14 vs 目标 0.125）。
    # 本机制：策略声明 `CONFIG["sizing_ref"]="equity"` ⇒ 管线先跑一轮（近似），把该轮引擎
    # 返回的逐日权益写成 parquet，注入 `params["equity_ref"]` 再跑一轮 ⇒ **每个调仓日的
    # 目标金额按实际权益算**（代理误差归零）。中间轮 `report_root=None`（只做反馈、不污染
    # 产物区），最后一轮正常落盘；轮次与决策指纹进产物 `sizing_ref`（可自证收敛与否）。
    # ⚠️ 缺省不启用（策略未声明即不走这里）⇒ 既有 run 逐位不变。
    _sr = strat.config.get("sizing_ref")
    _n_sr = int(pl.get("sizing_ref_rounds") or 2)
    if _sr and pl.get("equity_ref") is None and not pl.get("_sizing_inner") and _n_sr >= 2:
        _scratch = Path(out_dir) / "_sizing_ref"
        _scratch.mkdir(parents=True, exist_ok=True)
        _log: list[dict[str, Any]] = []
        _ref: str | None = None
        _res: dict[str, Any] | None = None
        for _r in range(1, _n_sr + 1):
            _inner = dict(pl)
            _inner["_sizing_inner"] = True
            _inner["sizing_ref_rounds"] = 1
            if _ref:
                _inner["equity_ref"] = _ref
            if _r < _n_sr:
                _inner["out_dir"] = str(_scratch)
                _inner["report_root"] = None        # 中间轮不落产物区（只做反馈）
            _res = run_backtest_pipeline(_inner)
            _dig = _decisions_digest(pd.read_parquet(_res["decisions"]))
            _log.append({"round": _r, "digest": _dig[:16],
                         "equity_rows": len(_res.get("equity") or []),
                         "rejects": int((_res.get("stats") or {}).get("rejects") or 0)})
            if _r >= _n_sr:
                break
            _eq = _res.get("equity") or []
            if len(_eq) < 2:
                raise BadArgs(f"sizing_ref={_sr!r}：引擎未返回权益序列（无法反馈目标金额口径）")
            _ref = str(_scratch / f"equity_ref_r{_r}.parquet")
            pd.DataFrame({"time": pd.to_datetime([e[0] for e in _eq]),
                          "equity": [float(e[1]) for e in _eq]}).to_parquet(_ref, index=False)
        assert _res is not None
        _meta = {"declared": str(_sr), "rounds": len(_log), "log": _log, "ref": _ref,
                 "converged": len(_log) >= 2 and _log[-1]["digest"] == _log[-2]["digest"]}
        _res["sizing_ref"] = _meta
        _patch_sizing_ref(_res.get("run_dir"), _meta)
        return _res
    # 🔴 **代码缺省必须等于《契约速查》的五件套**（2026-10-03 review MINE-01）：
    # 旧实现写死 `pl.get("fill_mode","close")` / `pl.get("defer_max",0)` —— 与文档口径
    # （`next_open` / `3`）**相反**，而产物又只记"传入值" ⇒ 漏传即静默换口径。
    # 实测（同策略 pe_gap_np_growth2 / 同区间 20220104-20260828，每次只改一个键）：
    # 文档口径 23.43%（年化 5.12%、夏普 0.483）→ 三键全缺省 55.29%（10.26%、0.851）
    # = **+31.86pp**（见 工作区\深度review_20261003\_ab_wujiantao.json / _ab_fillmode.json）。
    # ⚠️ `capital` **故意不改成 1e5**（改了会让全部历史 run 失去可比性）：改为显式留痕 +
    #    run.json 记生效值 —— 实测 capital 单独一项就影响 +12.75pp，值得一次提示。
    _defaults_applied: list[str] = []
    if pl.get("fill_mode") is None:
        _defaults_applied.append("fill_mode")
    if pl.get("defer_max") is None:
        _defaults_applied.append("defer_max")
    # 🔴 2026-10-08 review L7-04：**CLI 门面把五件套显式注入**（不让引擎缺省接管）⇒ 上面两条永远
    # 不成立、产物 `defaults_applied` 恒 `[]`，而 run.json 是复现凭据 ⇒ 事后无法分辨
    # "显式传了 next_open/close/3/1e5/converge=4" 与"全走缺省"（二者实测差 +31.86pp 量级）。
    # 现口径：CLI 把自己的 `cli_defaulted` 传下来，与上面合并记账（去重、保序）。
    for _k in (pl.get("cli_defaulted") or []):
        if _k not in _defaults_applied:
            _defaults_applied.append(str(_k))
    fill_mode = str(pl.get("fill_mode") or "next_open")
    defer_max = str(pl["defer_max"] if pl.get("defer_max") is not None else 3)
    exe = str(pl.get("exe") or STRATEGY_EXE)
    if not Path(exe).exists():
        raise BadArgs(f"strategy 可执行不存在：{exe}（先 build.py build --release）")

    keep = {k: v for k, v in pl.items()
            if k in ("strategy", "bars", "ind", "bars_intraday", "out_dir", "fill_mode",
                     "defer_max", "params_override", "universe", "fees")}
    # 回测区间过滤（可选）：快照可向前多备预热余量（指标预热），下单窗口用 start/end 界定
    start, end = pl.get("start"), pl.get("end")

    # ---- 数据源解析（业务层直连；kline/冻结库入口已 fail fast —— 2026-09-29 退役中）：
    # bars="lake"（= 历史别名 "lake2"）→ 业务层 day_adj×raw_adj_factor 双视图装配 + fin_sql 衍生视图现算；
    # bars_intraday="lake[:5min|:15min|:30min]" → 推迟到决策产生后物化（白名单依赖决策日），
    #   数据源 = biz.minute_*_adj（双视图）；"kline…" → bad_args（退役提示）；
    #   其它字符串仍按**显式 parquet 快照路径**透传（既有行为，供测试/手工快照用）。
    from .sources import (crypto_freq, fut_freq, is_crypto_spec, is_etf_spec,
                        is_fut_spec, is_intraday_lake_spec, is_kline_spec, is_lake_spec,
                        lake_ind_sql, materialize_bars_crypto, materialize_bars_etf,
                        materialize_bars_fut, materialize_bars_lake, materialize_funding_crypto,
                        materialize_intraday)
    # 🔴 数据源缺省：`pl["bars"]` > **策略 CONFIG["bars"]** > "lake"（2026-10-16，P1-3）。
    # 此前 API 路径 hard-require `pl["bars"]`（KeyError），而 CLI 又只认命令行 `--bars`
    # ⇒ 「策略在 CONFIG 里声明数据源」这条**根本没有落点**：交付的策略文件
    # 不带 `--bars` 跑不起来（CLI 报 A 股 lake 的 fin_sql / API 直接 KeyError）。
    # 单一来源：缺省在这里解析（CLI 也读同一处逻辑，见 cli.py 的 _eff_bars_for_domain）。
    bars_in = pl.get("bars") or strat.config.get("bars") or "lake"
    bars_src_meta = None
    ind_sql = None
    market = "ashare"                     # 市场域：ashare（缺省）| crypto
    # 日结决策的偏移秒数（2026-10-02 交付评估 B5）：A 股 15:00（收盘确认）/
    # 加密 23:59:59（当日末刻）—— 加密 7×24 没有收盘时刻，照抄 15:00 会让
    # 1h 网格上的日结决策在 **D 16:00** 成交，而依据的 `equity[D]` 是当日末根
    # 收盘（D 24:00 才可知）⇒ **前视 ≤8h**。必须与 `merge`/拒单键三处同源。
    from .managed import ASHARE_DAY_OFFSET_S, CRYPTO_DAY_OFFSET_S
    _day_off_s: float = ASHARE_DAY_OFFSET_S
    crypto_extra: list[str] = []          # 引擎侧的非 A 股参数（--market/资金费/杠杆/期货规格）
    # 状态三件套（`--emit-state`，manage 契约）：**三域通用**的引擎旗标 —— 放在这里
    # （数据源分派**之前**）保证 A 股/加密/期货三条路都带上，不会出现"某一域静默忽略"
    # （加密域 2026-10-02 已吃过「旗标静默互串」的亏：旗标被接受、什么都不发生、rc=0）。
    _es = pl.get("emit_state") or strat.config.get("emit_state")
    if _es:
        crypto_extra += ["--emit-state", str(_es)]
    universe_mode = _universe_mode(pl, strat)     # union（默认）| daily（逐日成分列）
    # 🔴 A 股成本覆盖的守卫必须**在数据源解析之前**（2026-10-12 自测抓到）：原先放在
    # size_extra 组装处（数据源之后）⇒ 加密 run 会先撞上「加密 bars 源要求显式声明标的」
    # 这种**次要**错误，用户拿到的是错误的修法方向。守卫要 fail fast 且指对问题。
    _FEE_FLAGS = {"commission_rate": "--commission-rate", "min_commission": "--min-commission",
                  "stamp_tax": "--stamp-tax", "slippage_bp": "--slippage-bp"}
    _fees = pl.get("fees")
    if _fees:
        if is_crypto_spec(bars_in) or is_fut_spec(bars_in):
            raise BadArgs('pl["fees"] 是 **A 股**成本覆盖；加密域用 pl["taker_rate"]/["maker_rate"]/'
                          '["slippage"] + pl["exit_fill"]，期货域用**规格表**'
                          '（`--specs`：乘数/tick/保证金率/三档手续费）—— 三套成本模型刻意独立，不通用')
        if not isinstance(_fees, dict):
            raise BadArgs('pl["fees"] 须为对象：{commission_rate, min_commission, stamp_tax, slippage_bp}')
        _bad = sorted(set(map(str, _fees)) - set(_FEE_FLAGS))
        if _bad:
            raise BadArgs(f'pl["fees"] 含未知键 {_bad}；可用：{sorted(_FEE_FLAGS)}')
    if is_crypto_spec(bars_in):
        # 加密域（2026-10-02）：独立成域，**不走** A 股任何环节（池/fin_sql/xdxr/指标）。
        # 时间 UTC naive、无复权（恒等双视图）、7×24 无停牌涨跌停 —— 见 sources 段注释。
        market = "crypto"
        _day_off_s = CRYPTO_DAY_OFFSET_S
        # 成交口径缺省取**引擎自身的缺省**（`CryptoCfg::fill_mode = NextOpen`），
        # 而不是上面那行给 A 股定的 `close`：
        #   ① 加密 7×24 没有收盘竞价，「次根开盘」比「当根收盘」更贴近真实成交；
        #   ② 示例策略 `crypto_momentum.py` 的注释本就写明「成交错位由引擎承担
        #      （fill_mode=next_open）」—— 管线按 close 传与策略自己的文档相矛盾；
        #   ③ 2026-10-02 审查实测：同策略 2 年，close 与 next_open 的结论会**翻转**
        #      （前者曾因引擎 bug 取当根开盘而虚高到 +2749%），故必须显式定清楚。
        # 调用侧显式给 `fill_mode` 时**不覆盖**（尊重显式意图）。
        if "fill_mode" not in pl:
            fill_mode = "next_open"
        _cf = crypto_freq(bars_in)
        # 🔴 **成本/成交口径透传（2026-10-04 实盘保真轮）**：此前策略层**从不传**
        # `--taker-rate/--maker-rate/--slippage`（只有 xcheck 测试手搓 exe 时传），
        # 于是所有人的回测都跑在"开仓 taker、平仓 maker、两侧各吃 5bp 滑点"这一套
        # **未文档化也没人选择过**的假设上。实测敏感度（5m 双向 1337 笔）：
        # 平仓改 taker ⇒ 总收益 −3.02pp；滑点关掉 ⇒ −21.73% → −10.75%（10.98pp）。
        # ⇒ 让调用侧能显式指定，并把这些值**回显进产物**（引擎 `crypto.costs`）。
        #   缺省仍走引擎缺省（参考实现口径）—— 不改历史 run 的语义，但可一键贴近实盘。
        for _k, _flag in (("taker_rate", "--taker-rate"), ("maker_rate", "--maker-rate"),
                          ("slippage", "--slippage"), ("exit_fill", "--exit-fill"),
                          ("liq_fee_rate", "--liq-fee-rate")):
            if pl.get(_k) is not None:
                crypto_extra += [_flag, str(pl[_k])]
        if pl.get("liq_forfeit_margin"):
            crypto_extra.append("--liq-forfeit-margin")
        # 🔴 **逐符号维持保证金档位 + 强平清算费**（2026-10-15 缺陷单 D-MMR / D-LIQFEE）：
        # 档位是**逐标的**的（BTC 首档 0.4% / DOGE 1.0% / PEPE 2%），简化表是一张全局表
        # ⇒ 大仓位下差 2~7 倍，而强平距离对 mmr 线性敏感。产物 `报告\元数据\crypto\mmr_tiers.json`
        # 由 `工作区\缺陷清算_20261015\_gen_mmr_tiers.py` 从交易所档位页生成（逐符号 + 累进式）。
        # 优先级：`pl["maint_tiers"]`（显式，含显式关闭 `""`）> 产物文件存在即自动启用 > 不用。
        # ⚠️ 自动启用会**改加密回测的强平判定**（收紧方向、产物里 `costs.maint_tiers` 可见）
        #    —— 这是 D-MMR 的修复本体，不是静默漂移。
        if "maint_tiers" in pl:
            if pl.get("maint_tiers"):
                crypto_extra += ["--maint-tiers", str(pl["maint_tiers"])]
        else:
            _mt = Path(REPO_ROOT) / "报告" / "元数据" / "crypto" / "mmr_tiers.json"
            if _mt.exists():
                crypto_extra += ["--maint-tiers", str(_mt)]
        # 守卫①：**两域不混跑**。universe 里同时出现 crypto: 与 pool:/裸代码 = 配置矛盾
        # （一个回测只能属于一个市场），fail-closed 而不是"忽略另一边的项"。
        from .universe import crypto_symbols_of
        _uni = strat.config.get("universe") or []
        _cs = crypto_symbols_of(_uni)
        _other = [u for u in ([_uni] if isinstance(_uni, str) else _uni)
                  if not str(u).startswith("crypto:")]
        if _cs and _other:
            raise BadArgs(f'CONFIG.universe 混了两个市场：加密项 {_cs} 与 A 股项 {_other}。'
                          '加密回测的 universe 只能有 crypto: 项（A 股池/代码在加密域无意义）')
        # 守卫②：CONFIG.freq 与 bars 粒度必须一致 —— 不一致时 ctx 会按错的粒度推断时间类型，
        # 症状是"能跑但时间对不上"，比直接报错难查得多。
        _want = {"1d": "day", "1h": "60min", "1m": "1min",
                 "5m": "5min", "15m": "15min", "30m": "30min"}[_cf]
        if str(strat.config.get("freq")) != _want:
            raise BadArgs(f'CONFIG.freq 与 bars 粒度不一致：bars="crypto:{_cf}" 要求 '
                          f'freq="{_want}"，得到 {strat.config.get("freq")!r}')
        bars, bars_src_meta = materialize_bars_crypto(
            strat, out_dir, period=(start, end), freq=_cf, codes=pl.get("codes"),
            # 默认排除"未走完的 UTC 当日"（2026-10-02 交付评估 D2）：
            # 库里的当日 bar 是日更时刻的残缺快照，进回测会让末根 close 失真且不可复现。
            allow_partial_day=bool(pl.get("allow_partial_day")),
            # 派生列（2026-10-16，缺陷单 CRYPTO-SRC-FUNDING-01）：pl 显式 > CONFIG。
            # 缺省 None = 不开 ⇒ 走原 SQL 分支（既有 run 逐位不变）。
            cols=pl.get("crypto_columns"))
        crypto_extra += ["--market", "crypto"]
        # 杠杆：**调用侧 pl 优先，其次 CONFIG.params**（2026-10-02 全项目审查 SP-06 修）。
        #
        # 原先只读 `pl["leverage"]` ⇒ 把杠杆写在 `CONFIG.params["leverage"]` 的策略
        # （两个加密示例都这么写：crypto_momentum.py:66 / crypto_manage_demo.py）**静默失效**，
        # 引擎退回缺省 1.0；`params_override` 覆盖同样无效；而 `run.json` 还会把
        # "实际未生效的值"写进产物 —— 读报告的人以为用了杠杆。
        # ⚠️ 资金费那三项（`funding`/`funding_rate`/`no_funding`）**本来就有**
        #    `or strat.config.get(...)` 兜底，只有 leverage 漏了。
        _lev = pl.get("leverage") or (strat.params or {}).get("leverage")
        if _lev:
            crypto_extra += ["--leverage", str(float(_lev))]
        # 资金费三选一（真实费率表 > 固定费率 > 关闭）；优先级与引擎侧一致
        _fund = pl.get("funding") or strat.config.get("funding")
        # 🆕 `CONFIG["funding"] = "live"`（2026-10-16，CRYPTO-SRC-FUNDING-01 附带）：
        # **库内**真实费率表 → 本轮 inputs 的 parquet，交给引擎逐笔结算。
        # 此前这条通路只能靠手工导出的工作区文件（写死在策略里），换机/清理即断；
        # 现在策略只需说"用库里的真实费率"。口径：列契约 symbol/funding_time/funding_rate/
        # mark_price（引擎 load_funding 的硬契约），非法行丢弃并计数（meta.dropped_bad_rows）。
        if isinstance(_fund, str) and _fund.strip().lower() in ("live", "library"):
            _fcodes = pl.get("codes") or strat.config.get("crypto_symbols")
            if _is_all_syms(_fcodes):
                _fcodes = (bars_src_meta or {}).get("symbols_resolved")
            else:
                _fcodes = _fcodes or crypto_symbols_of(strat.config.get("universe"))
                if _is_all_syms(_fcodes):
                    _fcodes = (bars_src_meta or {}).get("symbols_resolved")
            if not _fcodes:
                raise BadArgs(
                    'CONFIG["funding"]="live" 但**解析不出标的集**：'
                    "既没有 pl['codes']/CONFIG.crypto_symbols，也没能从头解析（crypto:ALL）"
                    "—— 资金费表按标的导出，标的为空就无从导出")
            _fp, _fmeta = materialize_funding_crypto(out_dir, list(_fcodes), freq=_cf)
            keep["funding_src"] = _fmeta
            _fund = _fp
        # 🔴 显式 `funding_rate=0.0` 必须生效（2026-10-03 review
        # `crypto-funding-rate-zero-dropped`）：原先写 `pl.get("funding_rate") or
        # strat.config.get("funding_rate")` —— `0.0` 是**假值**，被吞掉后回退 CONFIG
        # （示例策略没声明）⇒ 连 `--funding-rate` 都不传 ⇒ 引擎落回缺省
        # `0.0001/8h`（≈ **10.95%/年**）且**无任何提示**：想跑"零资金费敏感性"的人
        # 会拿到与 `--no-funding` 近似却不同的结论（引擎仍按 8h 记 0 费率结算）。
        # 上面 `leverage` 与本行下面 `no_funding` 本就是 `is not None` 语义，这里对齐；
        # 优先级不变：pl 显式给了（含 0.0）就不再看 CONFIG（负值由引擎侧非负校验兜底）。
        _frate = (pl["funding_rate"] if pl.get("funding_rate") is not None
                  else strat.config.get("funding_rate"))
        if _fund:
            crypto_extra += ["--funding", str(_fund)]
        elif _frate is not None:
            crypto_extra += ["--funding-rate", str(float(_frate))]
        elif pl.get("no_funding") or strat.config.get("no_funding"):
            crypto_extra += ["--no-funding"]
        if pl.get("no_liquidation") or strat.config.get("no_liquidation"):
            crypto_extra += ["--no-liquidation"]
    elif is_fut_spec(bars_in):
        # 期货域（2026-10-13）：与加密同构，但**多一张规格表**（乘数/tick/保证金率/三档手续费）
        # —— 期货没有这些参数就算不出任何结论，引擎对缺规格 fail-closed（不按 0 糊）。
        # 三条与加密同源的硬边界：① 时间 Asia/Shanghai 且**夜盘归下一交易日**（装配层已算好
        # `trading_day`，引擎按它聚合；按 `ts` 自然日切 = 错一天 = 前视一天）；② 无复权
        # （恒等双视图）；③ 目标方向协议（`buy`=目标持多 / `sell`=目标持空，反手要两条决策）。
        market = "fut"
        if "fill_mode" not in pl:
            fill_mode = "next_open"      # 期货无收盘集合竞价，"次根开盘"更贴近真实成交
        _ff = fut_freq(bars_in)
        # 守卫①：**三域不混跑**（一个回测只能属于一个市场）
        from .universe import fut_symbols_of
        _uni = strat.config.get("universe") or []
        _fs = fut_symbols_of(_uni)
        _other = [u for u in ([_uni] if isinstance(_uni, str) else _uni)
                  if not str(u).startswith("fut:")]
        if _fs and _other:
            raise BadArgs(f'CONFIG.universe 混了两个市场：期货项 {_fs} 与其它项 {_other}。'
                          '期货回测的 universe 只能有 fut: 项（A 股池/代码与加密符号在期货域无意义）')
        # 守卫②：CONFIG.freq 与 bars 粒度必须一致（不一致时"能跑但时间对不上"，比报错难查）
        _want = {"1m": "1min", "5m": "5min", "15m": "15min",
                 "30m": "30min", "60m": "60min", "1d": "day"}[_ff]
        if str(strat.config.get("freq")) != _want:
            raise BadArgs(f'CONFIG.freq 与 bars 粒度不一致：bars="fut:{_ff}" 要求 '
                          f'freq="{_want}"，得到 {strat.config.get("freq")!r}')
        bars, bars_src_meta = materialize_bars_fut(
            strat, out_dir, period=(start, end), freq=_ff, codes=pl.get("codes"))
        _specs = str((bars_src_meta or {}).get("specs") or "")
        if not _specs:
            raise BadArgs("期货装配没产出规格表（specs）—— 引擎 `--specs` 必填，"
                          "缺它就没有保证金/手续费可言；检查 ducklake_fut.fut_variety")
        crypto_extra += ["--market", "fut", "--specs", _specs]
        # 期货专属可覆盖项（缺省走引擎缺省：滑点 1 跳 / 平仓优先平昨 / 换月平仓开）
        if pl.get("slippage_ticks") is not None:
            crypto_extra += ["--slippage-ticks", str(float(pl["slippage_ticks"]))]
        _cp = pl.get("close_pref") or strat.config.get("close_pref")
        if _cp:
            crypto_extra += ["--close-pref", str(_cp)]
        if pl.get("no_roll") or strat.config.get("no_roll"):
            crypto_extra.append("--no-roll")
        # 换月价差（展期价差）记账开关（F-3，2026-10-14）：缺省由引擎取 **on**，
        # 这里只在策略显式声明时透传 —— **通路必须端到端**（否则"功能只能直调 exe 用" = 没交付）。
        # 声明方式与 `no_roll`/`close_pref` 同规矩：`CONFIG.roll_cost = "off"`，或
        # `--params '{"roll_cost":"off"}'`（该键需在策略 CONFIG 里先声明）。
        _rc = pl.get("roll_cost")
        if _rc is None:
            _rc = strat.config.get("roll_cost")
        if _rc is not None and str(_rc).strip() != "":
            _rcs = str(_rc).strip().lower()
            if _rcs not in ("on", "off"):
                raise BadArgs(f'roll_cost 须为 "on"|"off"，得到 {_rc!r}')
            crypto_extra += ["--roll-cost", _rcs]
        # `--defer-max`（推迟成交上限，配合涨跌停/停牌）是 **A 股专属** —— 期货引擎对
        # 异域旗标 fail-closed。置 `None` 即不进命令行（`_run_exe` 按 `--market` 取值判），
        # 同时让产物 `effective_params.defer_max` 如实记 None（不谎报 3）。
        defer_max = None
    elif is_etf_spec(bars_in):
        # ETF 事实层（parquet_v2/etf，2026-10-10 新增）：双视图列契约与 lake2 逐列相同，
        # 数据源换成本仓 ETF 域（CHESHI 库迁移 + 腾讯日更）。ind 快照走同一条
        # materialize_ind_lake（fin_sql 里用 bars + 需要时 join idx.idx_day）。
        bars, bars_src_meta = materialize_bars_etf(
            strat, out_dir, period=(start, end), universe_mode=universe_mode)
        if not pl.get("ind") and strat.manage is not None and market == "ashare":
            from .sources import materialize_ind_lake
            _ind_auto = materialize_ind_lake(strat, bars, out_dir)
            pl["ind"] = _ind_auto
            keep["ind"] = _ind_auto
        elif not pl.get("ind"):
            ind_sql = lake_ind_sql(strat)
    elif is_lake_spec(bars_in):
        # 双视图（2026-09-29 定稿）：后复权做信号 + 原始价做撮合；引擎按 raw_* 列走真实价。
        # "lake2" 保留为等价别名（历史写法），语义与 "lake" 完全相同。
        bars, bars_src_meta = materialize_bars_lake(
            strat, out_dir, period=(start, end), universe_mode=universe_mode)
        if not pl.get("ind") and strat.manage is not None and market == "ashare":
            # 🔴 **manage 的 ind 快照内建**（2026-10-07）：`managed.py::_ensure_bars` 只认
            # 独立连接里 read_parquet 的 ind parquet，而下面 `ind_sql` 建的只是**视图**
            # （活在 ctx 自己的连接里，跨连接不可见）⇒ 直连 + manage 的调用侧此前都得
            # 复刻一遍 prep_ind（`工作区\\B2专用池_20260930\\_14_backtest.py` 的临时绕行，
            # 见 `报告\\回测\\b2_lowvol\\NOTES.md` §六.2）。现在由管线自己物化：
            # 调用侧一行 `run_backtest_pipeline({"strategy":…, "bars":"lake", …})` 即可，
            # 不必知道 ind 快照这回事（CLI `strategy backtest` 也吃这条路径）。
            # 仅在**两遍（manage）路径**生效：单遍路径继续用视图，逐位不变（零回归）。
            from .sources import materialize_ind_lake
            _ind_auto = materialize_ind_lake(strat, bars, out_dir)
            pl["ind"] = _ind_auto
            keep["ind"] = _ind_auto          # 产物留痕（metrics.json 的 ind 路径）
        elif not pl.get("ind"):
            ind_sql = lake_ind_sql(strat)
        # ctx 里 ind（快照）与 ind_sql（fin_sql 视图）**互斥**（构造期校验）：
        #   · 单遍路径 / 非 manage → ind_sql 视图（既有行为，逐位不变）；
        #   · 两遍（manage）路径 → 上面内建的 ind 快照（pl["ind"] 非空 → 这里不再读视图）；
        #   · 调用侧显式传 pl["ind"] → 尊重调用侧（研究/对拍可自带快照）。
    elif is_kline_spec(bars_in):
        raise BadArgs(KLINE_RETIRED_MSG)       # fail fast（入口在 sources.materialize_bars 内同样兜底）
    else:
        bars = str(bars_in)
    # 分钟快照来源：pl 显式优先，其次策略 CONFIG["bars_intraday"]（2026-10-11 新增，
    # 让"日线信号 + 分钟出场"的策略自足可跑，不必每个调用侧都补 pl 键）。
    intraday_in = pl.get("bars_intraday") or strat.config.get("bars_intraday")
    # 🔴 2026-10-11 放宽：**daily 与分钟快照可以共存**。
    # 原先这里硬拒（"daily 只覆盖日线"），理由不成立：逐日成分列 in_universe 物化在**日线**
    # bars 上，而信号 SQL 查的就是日线 bars；分钟快照只承担**出场/成交时点**（manage 用
    # ctx.intraday() 推演 touch、引擎按分钟撮合）。两者作用对象不同，无口径冲突。
    # 实测（csi800_payoff_short）：daily + lake:5min 正常跑通，日线侧 in_universe 语义不变。
    # ⚠️ 需要分钟级退出精度的策略**不必**再退到 union + 自建成分过滤。
    if intraday_in is None:
        bars_intraday = None
    elif is_kline_spec(intraday_in):
        raise BadArgs(INTRADAY_KLINE_RETIRED_MSG)
    elif is_intraday_lake_spec(intraday_in):
        bars_intraday = None                   # 业务层分钟：推迟到决策产生后物化（白名单依赖决策日）
    else:
        bars_intraday = str(intraday_in)       # 显式 parquet 快照路径（既有行为）
    if market == "crypto":
        # 加密域与 A 股专属机制**互斥**（fail-closed，不静默忽略）：
        if bars_intraday is not None:
            raise BadArgs('加密回测不支持 bars_intraday（A 股分钟物化路径）：'
                          '加密粒度直接写在 bars 里，如 bars="crypto:1h"')
        if universe_mode == "daily":
            raise BadArgs('加密回测不支持 universe_mode="daily"（A 股池逐日成分）：'
                          '标的用 CONFIG.crypto_symbols 显式声明')

    def _clip(df):
        if not start and not end:
            return df
        # 日期格式归一（YYYYMMDD / YYYY-MM-DD 均可）：去横线后比较，
        # 防止 '2024-…' 与 '20240116' 字典序失配把全区间滤空（2026-09-24 review 加固）
        ts = df["time"].astype(str).str[:10].str.replace("-", "", regex=False)
        m = pd.Series(True, index=df.index)
        if start:
            m &= ts >= str(start).replace("-", "")
        if end:
            m &= ts <= str(end).replace("-", "")
        return df.loc[m].reset_index(drop=True)
    # 仓位口径（policy 在策略 CONFIG）：params.size_fraction / params.pct_per_position → 引擎
    _sf = (strat.params or {}).get("size_fraction") or (strat.params or {}).get("pct_per_position")
    size_extra = ["--size-fraction", str(float(_sf))] if _sf else []
    # ETF 域公司行为（2026-10-11）：ETF run 缺省挂 ETF 专用除权除息事件表 ——
    # 实测未挂时 8 只 ETF 组合 10.7 年**少算约 130pct 累计收益**（588200.SH 2026-07-21
    # 原始价一天 −61.9% 而真实 +14.3%；513100.SH 2022-01-14 k=5.0）。A 股路径逐位不变。
    # pl["no_xdxr"] 关闭；pl["xdxr"] 显式给路径时尊重调用侧（与引擎旗标同名同义）。
    if is_etf_spec(bars_in):
        if pl.get("no_xdxr"):
            size_extra += ["--no-xdxr"]
        else:
            _ca = pl.get("xdxr") or ETF_CA_EVENTS
            if Path(_ca).exists():
                size_extra += ["--xdxr", str(_ca)]
                keep["xdxr"] = str(_ca)
    if pl.get("capital"):                    # 同资金对照用（lot 取整粒度受资金规模影响）
        size_extra += ["--capital", str(float(pl["capital"]))]
    else:
        _defaults_applied.append("capital")  # 不传 = 引擎缺省 1e6（文档推荐 1e5）
    # 分侧成交时点（对齐 CHESHI：买 T+1 开盘 / 卖触发日收盘）：文档五件套写
    # `sell_fill=close`，而**引擎缺省是"跟随 fill_mode"**（engine.rs:
    # `cfg.sell_fill.unwrap_or(cfg.fill_mode)`）—— 2026-10-03 review MINE-01 把缺省对齐文档。
    # ⚠️ 只对 A 股设缺省（加密引擎不吃该参数）。
    _sell_fill = pl.get("sell_fill")
    if _sell_fill is None and market == "ashare":
        _sell_fill = "close"
        _defaults_applied.append("sell_fill")
    if _sell_fill:
        size_extra += ["--sell-fill", str(_sell_fill)]
    # 优先级：pl 覆盖 > 策略 CONFIG.params（2026-10-01 全项目 review 修复）—— 原顺序反了，
    # 使文档承诺的「pl["max_positions"] 覆盖」在策略已声明该参数时**静默失效**。
    # A 股成本覆盖（2026-10-12）：pl["fees"] 已在上方校验过；这里只透传为引擎旗标。
    # ⚠️ 只传**给到的键**：没给的键由引擎 pf_of 回落 defaults（缺省值不会因为传了别的键而变）。
    if _fees:
        for _k, _flag in _FEE_FLAGS.items():
            if _fees.get(_k) is not None:
                size_extra += [_flag, repr(float(_fees[_k]))]
    _mp = int(pl.get("max_positions") or (strat.params or {}).get("max_positions") or 0)
    if _mp:                                  # 单/两遍路径都必须带上（2026-09-25 修复：单遍漏传
        size_extra += ["--max-positions", str(_mp)]   #   致仓位上限静默失效，重放同决策集结果不一致）

    # ---------- 单遍路径（无 manage：零回归） ----------
    if strat.manage is None:
        dec = str(out_dir / "decisions.parquet")
        # 🔴 **加密单遍也必须走目标方向协议**（2026-10-07 修，实测踩到）：
        # 此前单遍路径恒 `allow_short=False`（A 股边沿语义：1→0 = 'sell'），而加密引擎里
        # `sell` = **目标持空**（空仓 sell = 开空）⇒ 只要有一笔买入被引擎拒单
        # （实测 `max-positions` 满仓 37 笔拒单），它配对的那条 'sell' 就**变成开空**：
        # 实测 4 个月 run：open 记录 **64 笔 sell / 48 笔 buy**，平空那侧均值 −160.5
        # （策略从"急跌接多"被静默改成"追跌做空"）。带 `allow_short=True` 后，
        # 平仓类决策全部带 `reduce_only`（见 runner 的同名注释），空仓/同向一律**拒单**
        # 而不是反向开仓 —— 与两遍路径（2026-10-03 C-2 修复）口径一致。
        # A 股传 False ⇒ SQL 与输出 schema **逐位不变**。
        info = run_to_parquet(strat, bars, dec, ind=pl.get("ind"), ind_sql=ind_sql,
                              allow_short=(market in ("crypto", "fut")),
                              # 🔴 D7（2026-10-15）：策略执行连接的溢写目录必须显式给 ——
                              # 不给则走 DuckDB 默认**相对路径** `.tmp`（按 cwd 解析）⇒ 落进
                              # `E:\A-data\apps\.tmp`，实测堆过 19 文件 / 47.54GB（D7_溢写证据.md）。
                              # 口径与 `sources.py` 的 `<dest>/tmp` 一致：产物目录内的 tmp/。
                              tmp_dir=Path(out_dir) / "tmp")
        if start or end:
            # 单遍路径决策裁剪（2026-09-25 补齐，对齐两遍 _clip 语义）：信号 SQL 仍可
            # 全量算（含预热状态演化），窗外决策不进引擎；冷启动语义由策略信号自己声明
            # （如 pe_gap 的 ev 窗外置 NULL → 起点重置）。裁剪是幂等 no-op 当快照=窗口。
            import pandas as pd
            d0 = pd.read_parquet(dec)
            _clip(d0).to_parquet(dec)
            info["rows"] = int(len(_clip(d0)))
        # 信号漏斗（2026-10-07 产物增强）：单遍路径的"信号数" = 裁剪后决策行数
        signals_info = {"rows": int(info.get("rows") or 0)}
        if is_intraday_lake_spec(intraday_in):   # 分钟快照：种子=决策行 (码, 日) 对（业务层双视图）
            import pandas as pd
            _d = pd.read_parquet(dec)
            bars_intraday, _m = materialize_intraday(
                _d[["ts_code", "time"]], str(intraday_in), out_dir)
            if bars_intraday:
                # 双快照模式下 decisions 的 time 类型须与 **intraday** 一致（引擎 time_ty 守门）；
                # ⚠ 2026-10-01 修复（全项目 review）：还须与两遍路径同口径**补 +15h 收盘确认位移**。
                # 原实现只把类型从 DATE 重写成 "YYYY-MM-DD 00:00:00"，引擎 NextOpen 取
                # 「当根之后的下一根 5min 桶」= **决策日当日 09:35** —— 而该决策正是用当日收盘价
                # 算出的信号 → **前视**（两遍路径用 T 15:00 规避，这里漏了）。
                # 补 15h 后决策时刻 = T 15:00 → 次根 = T+1 09:35，与两遍路径语义一致。
                from .managed import bars_time_type, write_decisions
                _d = _d.copy()
                _d["time"] = pd.to_datetime(_d["time"]) + pd.Timedelta(hours=15)
                write_decisions(_d, bars, dec, t_ty=bars_time_type(bars_intraday))
        if bars_intraday and not is_intraday_lake_spec(intraday_in):
            # 显式 parquet 分钟快照路径的类型统一（2026-10-01 全项目 review 修复 #26）：
            # 此前只有 lake 分支重写 decisions 的 time 类型，照注释/文档走手工快照的人
            # 在「日线 DATE + 分钟 TIMESTAMP」这一标准组合下必然撞
            # `bad_args: time 类型不一致 — decisions=DATE, intraday=TIMESTAMP`（fail fast
            # 不静默，但文档承诺的"既有行为可用"并不成立）。现两条分支同口径处理：
            # 类型 CAST 到 intraday 快照类型 + 补 15h 收盘确认位移（同上文 lake 分支的理由）。
            import pandas as pd
            from .managed import bars_time_type, write_decisions
            _t = bars_time_type(bars_intraday)
            _d = pd.read_parquet(dec).copy()
            if "DATE" not in _t.upper():
                _d["time"] = pd.to_datetime(_d["time"]) + pd.Timedelta(hours=15)
            write_decisions(_d, bars, dec, t_ty=_t)
        if bars_intraday:                    # 双快照模式：成交 bar 查找走分钟快照
            size_extra = size_extra + ["--bars-intraday", bars_intraday]
        d = _run_exe(exe, bars, dec, fill_mode, defer_max, size_extra + crypto_extra)
        res = {
            **keep,
            "bars_intraday": bars_intraday,   # 物化后的实际路径（来源 spec 在 keep 里已被覆盖）
            "decisions": dec,
            "decision_rows": info["rows"],
            # 信号漏斗原始计数（2026-10-07）：产物层据此 + stats/manage 装配 funnel
            "signals": signals_info,
            "signal_seconds": round(info["seconds"], 3),
            "bars_source": bars_src_meta,
            "perf": d["perf"],
            "stats": d["stats"],
            # 除权除息会计层可观测账（引擎 --json 的 corporate_actions；事件表关闭时为 None）
            "corporate_actions": d.get("corporate_actions"),
            # 加密专属摘要（引擎 --json 的 crypto；A 股路径下引擎不返回该键 → None）。
            # 含 funding_mode/funding_paid/liquidations —— **资金费口径必须看得见**：
            # real 与 fixed 的年化含义不同，藏起来就会把两种口径的结果当同一个数比较。
            "crypto": d.get("crypto"),
            # 期货专属摘要（引擎 `--json` 的 `fut`；A 股/加密路径下引擎不返回该键 → None）。
            # 🔴 **不透传 = 报告里看不到期货的成本与未建模清单**（2026-10-14 实测：`metrics.json`
            # 有 `crypto` 块却**没有** `fut` 块 ⇒ `roll_cost_total` / `unmodeled`（含本轮的换月
            # 价差、涨跌停建不了模、滑点近似）**到不了产物**，看报告的人会以为期货成本已全建模）。
            # 与 `crypto` 同权：**口径必须看得见**，藏起来就会把"记了"与"没记"当同一个数比较。
            "fut": d.get("fut"),
            # 🔴 **拒单明细必须透传**（2026-10-02 交付评估）：原先只留 `stats.rejects` 计数，
            # 实测 manage run 有 **103 笔**"资金不足：可用 −41.81"被拒单却**看不到原因**
            # （要绕过 pipeline 手搓 `strategy.exe backtest` 才能拿到明细）。
            # 拒单是"策略被资金/规则挡住"的唯一可见信号，藏起来等于静默。
            "rejects": d.get("rejects", []),
            "trades_head": d["trades"][:5],
            "trades_all": d["trades"],
            "equity": d["equity"],
            # 生效口径与缺省清单（MINE-01/PY-02）：产物记"实际生效"而非"传入"。
            "effective_params": _eff_params(d, fill_mode, defer_max, _sell_fill,
                                           _defaults_applied, None),
        }
        _emit_report(res, strat=strat, strategy_path=strategy_path, bars=bars, out_dir=out_dir,
                     pl=pl, start=start, end=end, fill_mode=fill_mode)
        return res

    # ---------- 两遍路径（manage 契约 §4） ----------
    # 加密走**单开的** `managed_crypto`（2026-10-02）：状态三件套的列契约不同
    # （`symbol`/`size f64`/`direction`/无复权），A 股 ctx 会把小数仓位按整手截断、
    # 把空头当多头算止损方向 —— 静默错判。**决策文件契约两域相同**（引擎 `input.rs`：
    # `ts_code,time,action`+`qty`/`frac`），故 `merge`/`write_decisions` 原样复用。
    from .managed import bars_time_type, entries_have_clock, merge, run_manage, write_decisions
    from .managed_crypto import run_manage_crypto

    entries = str(out_dir / "entries.parquet")
    # allow_short：**加密域专属**（2026-10-03）—— 信号值域扩为 {-1,0,1}（目标方向），
    # 反手发两条同刻决策（step=0 平旧 + reduce_only / step=1 开新）。A 股传 False ⇒
    # SQL 与输出 schema 逐位不变。
    info = run_to_parquet(strat, bars, entries, ind=pl.get("ind"), ind_sql=ind_sql,
                          allow_short=(market in ("crypto", "fut")),
                          # D7（2026-10-15）：同单遍路径 —— 溢写落 `<out_dir>/tmp`，不落 apps\.tmp
                          tmp_dir=Path(out_dir) / "tmp")
    entries_df = _clip(pd.read_parquet(entries))
    if is_intraday_lake_spec(intraday_in):   # 分钟快照：种子=buy 边沿 (码,日) 对（出场/重试/defer 由 41 日窗覆盖）
        bars_intraday, _m = materialize_intraday(
            entries_df.loc[entries_df["action"] == "buy", ["ts_code", "time"]],
            str(intraday_in), out_dir)
    # 双快照模式下决策 time 的 CAST 基准 = intraday 快照类型（TIMESTAMP）——
    # 引擎的类型一致性检查按「有 intraday 时 decisions↔intraday」执行
    t_ty = bars_time_type(bars_intraday) if bars_intraday else None
    if bars_intraday:
        # 双快照语义：日线信号在 T 收盘确认 → 决策时刻标 **T 日 15:00**（收盘确认时刻），
        # 5min 撮合层 NextOpen 找 > 15:00 的首根 = T+1 09:35 桶 —— T+1 开盘语义在分钟层保持。
        # entries.time 带时刻后 merge 的 _to_td 不再 normalize，manage 的分钟卖出决策可直达引擎。
        entries_df["time"] = (pd.to_datetime(entries_df["time"])
                              + pd.Timedelta(hours=15))
    # 试跑只喂**开仓类**决策（manage 接管出场：平仓类不进试跑，否则试跑持仓被信号平掉）。
    # - A 股（单向）：开仓类 == `action=='buy'` —— **既有行为逐位不变**
    # - 加密（双向，2026-10-03）：开仓类由 runner 标 `note='sig:open'`。⚠️ 只按
    #   `action=='buy'` 会**漏掉全部空头**（开空是 sell）⇒ 锚点态没有空头持仓
    #   ⇒ 空头出场决策缺失 = 孤儿空头仓位（与 §11.1 同类失效）。
    if market == "crypto":
        buys = entries_df.loc[entries_df["note"].astype(str) == "sig:open"]
        _no_entry_msg = ("信号未产生任何开仓边沿（note='sig:open' 行）—— 检查 signals 的"
                         "目标方向取值（1=持多 / -1=持空）与预热门槛")
    else:
        buys = entries_df.loc[entries_df["action"] == "buy"]
        _no_entry_msg = "信号未产生任何买入边沿（entries 无 buy 行）"
    if buys.empty:
        raise BadArgs(_no_entry_msg)
    # 信号漏斗（2026-10-07 产物增强）：entries_df = 窗口内边沿（买卖都算），buys = 开仓边沿
    signals_info = {"rows": int(len(entries_df)), "buy_edges": int(len(buys))}
    entries_buy = str(out_dir / "entries_buy.parquet")
    write_decisions(buys, bars, entries_buy, t_ty=t_ty)
    if t_ty is None:
        t_ty = bars_time_type(bars)

    # 同单遍路径：pl 覆盖优先于 CONFIG.params（2026-10-01 review 修复）
    max_pos = int(pl.get("max_positions")
                  or (strat.params or {}).get("max_positions") or 0)
    # 收敛默认 3 轮（契约 §4 修订）：试跑无出场 → manage 首轮决策基于"未出场"状态，
    # 需至少两轮才到不动点（相邻两轮决策集一致 + manage_rejects=0）
    converge = max(1, int(pl.get("converge", 4)))
    extra = size_extra + (["--bars-intraday", bars_intraday] if bars_intraday else []) \
        + (["--max-positions", str(max_pos)] if max_pos else [])

    # 试跑（pass 1）= **幻想撮合**（契约 §4 修订）：巨大资金 + 极小仓位 + 不限槽位 →
    # 每笔入场决策都得到"若成交"事实（价格/日期与终跑同规则），且权益近乎平坦（风控自然惰性，
    # 由后续轮次用真实权益接管）；只喂买入（出场由 manage 接管）
    state_dir = out_dir / "manage_state"
    trial_extra = (["--bars-intraday", bars_intraday]
                   if bars_intraday else [])
    _run_exe(exe, bars, entries_buy, fill_mode, defer_max,
             ["--capital", "1000000000", "--size-fraction", "0.0001",
              "--trial", "--emit-state", str(state_dir)] + trial_extra + crypto_extra)

    mgr = None
    rounds: list[dict[str, Any]] = []
    cur_state = str(state_dir)
    d: dict[str, Any] = {}
    final_path = str(out_dir / "decisions_final.parquet")
    prev_sig = None
    converged = False
    # 管理输入状态（契约 §4 修订）：**首轮用幻想试跑（风控惰性），此后固定为第一轮产物**
    # —— 即"无风控覆盖的真实路径"参考状态。风控决策由它计算后不再随轮次反馈，
    # 决策集按构造确定 → 迭代必然收敛（否则"风控→状态→风控"相互反馈会持续震荡）。
    ref_state: str | None = None
    mgr_intraday_cache: dict = {}            # 分钟 df 跨轮共享（与轮次/持仓无关，2026-09-27 性能优化）
    # 🔴 A 股参考态模式（2026-10-11，manage 契约 v5 配套）：
    #   目标仓位原语（`target_qty/target_value/target_weight`）的差额必须对着**当前轮状态**算，
    #   而缺省"冻结首轮幻想态"会让差额按**幻想持仓**算（实测：目标权重变体只用了 24% 资金 ——
    #   首轮试跑按信号 entries 用现金比例建仓 ⇒ 幻想持仓是 1e9 规模 ⇒ 差额全是"卖" ⇒
    #   真实账户一股也买不进）。与加密 `crypto_anchor` 同构，命名保持一致：
    #     · `"trial"`（**缺省，既有行为逐位不变**）：恒用首轮产物（风控惰性、决策集按构造确定）；
    #     · `"prev"`：此后用**上一轮产物**（参考态随轮次推进、迭代趋向不动点）。
    _st_mode = str(pl.get("manage_state_mode") or "trial")
    for i in range(converge):
        state_in = (cur_state if (market != "crypto" and _st_mode == "prev")
                    else (ref_state if ref_state is not None else cur_state))
        if market == "crypto":
            # 加密：单开的状态读取与 ctx（锚点规划/分钟推演是 A 股专用，不适用）            #
            # 🔴 **持仓锚点恒用首轮幻想态 `state_dir`，权益用当前轮 `state_in`**
            # （2026-10-03 修的结构性缺陷，与 A 股 `run_manage(..., anchors_dir=state_dir)`
            # 同构）：原先两者都用随轮次变化的 `state_in` ⇒ 第 2 轮起 manage 看到的持仓
            # 是"上一轮决策已平掉的" ⇒ 对已平标的**不再发出场决策**，而终跑里它们又被买入
            # ⇒ 孤儿仓位永不平仓（实测 BEAMXUSDT −86% 持有 696 天、最大回撤 69.6%）。
            #
            # ⚠️ **但"恒用幻想态"本身在细粒度上有代价**（2026-10-03 5m 轮实测）：
            # 首轮试跑**只喂买入**⇒ 幻想态仓位**永不主动平仓**，实测 5m 下 BTC 持有 **28 天**、
            # ETH 3 天，而真实态只持有 **1 小时** ⇒ manage 的出场判断退化成"接手即平掉"
            # （改止损阈值 0.45%→2% 后决策**逐位相同**，因为接手时大多已亏 >2%）。
            # ⇒ 新增开关 `pl["crypto_anchor"]`：
            #   - `"trial"`（**缺省，既有行为**）：恒用首轮幻想态 —— 决策集按构造确定、
            #     必然收敛；A 股与既有 run 行为逐位不变。
            #   - `"prev"`：第 1 轮用幻想态，此后用**上一轮真实态** ⇒ 迭代趋向不动点
            #     （参考态 ≈ 终态），出场判断基于真实持仓；孤儿仓位的出场单由
            #     **`reduce_only` 拒单**守门（不会误开仓），收敛性由 `stable` 判定可观测。
            _anchor_mode = str(pl.get("crypto_anchor") or "trial")
            _anchor = str(state_dir) if (i == 0 or _anchor_mode != "prev") else cur_state
            mgr = run_manage_crypto(strat, _anchor, bars_path=bars,
                                    equity_state_dir=state_in)
        elif market == "fut":
            # 期货：单开的状态读取与 ctx（整手/方向/平今平昨/换月，见 managed_fut 模块头对照表）
            #
            # 🔴 **锚点恒用首轮幻想态**（与加密 `equity_state_dir` 同构）：
            # `state_dir` 是"只喂买入"的首轮产物 ⇒ 保证"每一笔信号开仓都有出场计划"；
            # 权益用当前轮 `state_in` ⇒ 滚动回撤类风控基于真实权益才可能触发。
            from .managed_fut import run_manage_fut
            _anchor_mode = str(pl.get("fut_anchor") or pl.get("crypto_anchor") or "trial")
            _anchor = str(state_dir) if (i == 0 or _anchor_mode != "prev") else cur_state
            mgr = run_manage_fut(strat, _anchor, bars_path=bars, equity_state_dir=state_in)
            # 🔴 **决策时刻必须是完整时刻**（`YYYY-MM-DD HH:MM:SS`）：期货的收市时刻随品种与
            # 日/夜盘变化（15:00 / 23:00 / 次日 02:30…）⇒ **没有固定 offset** 能把"交易日"
            # 变成可执行时刻，`merge` 的 `day_offset_s` 那套在期货上必错。`ctx` 一律给完整
            # 时刻；这里对纯日期决策 **fail-closed**，绝不让它被静默挪到某个错误的时刻。
            _bad_t = [t for t in mgr.decisions["time"].astype(str) if " " not in t]
            if _bad_t:
                raise BadArgs(
                    f"期货 manage 的决策时刻必须是完整时刻（含时钟），实测有 {len(_bad_t)} 条是"
                    f"纯日期/异常值，例：{_bad_t[:3]}。期货收市时刻随品种与日/夜盘变化 ⇒ "
                    f"没有固定 offset 可用；请用 ctx 的方法（它自动带**该交易日末根 bar 时刻**）")
        else:
            # 真实本金（2026-10-11）：manage 的 target_weight 需要**真实权益分母**；
            # 缺省 = 引擎缺省 capital 1e6（与 `_eff_params` 的口径一致）。
            _capital = float(pl["capital"]) if pl.get("capital") is not None else 1_000_000.0
            mgr = run_manage(strat, state_in, bars_path=bars, anchors_dir=str(state_dir),
                             capital=_capital,
                             bars_intraday_path=bars_intraday,
                             intraday_cache=mgr_intraday_cache,
                             ind_path=pl.get("ind"))
        final = merge(entries_df, mgr, day_offset_s=_day_off_s)
        # 拒单键的 time 变换必须与 merge 同源（2026-10-01 修复，见 _mgr_time_keys 注释；
        # 2026-10-02 交付评估 B5：`_day_off_s` 也一并同源，否则加密侧剪枝静默归零）
        _is_ts = entries_have_clock(entries_df)
        more_first = i == 0 or (i + 1 < converge)
        nxt_state = str(out_dir / f"manage_state_r{i + 1}")
        run_extra = extra + (["--trial", "--emit-state", nxt_state] if more_first else [])
        write_decisions(final, bars, final_path, t_ty=t_ty)
        d = _run_exe(exe, bars, final_path, fill_mode, defer_max, run_extra + crypto_extra)
        # 剪枝：被拒的 manage 决策（未成交锚点/已被风控先行卖出）是空操作 → 删除后重跑
        keys = _rejected_manage_keys(d, mgr.decisions, t_ty, _is_ts, _day_off_s)
        if keys:
            # 🔴 2026-10-05：**从 manage 侧剪**（原实现从合并后的 final 按键删行 ⇒ 同刻同标的
            # 同 action 的信号腿被一起删；实测该轮 39 个 sig:open / 102 个 sig:close 从未执行）
            _n_sig0 = _n_sig_rows(final)
            mgr = _prune_mgr_decisions(mgr, keys, t_ty, _is_ts, _day_off_s)
            final = merge(entries_df, mgr, day_offset_s=_day_off_s)
            if _n_sig_rows(final) != _n_sig0:   # fail-closed：剪枝不得动信号腿
                raise BadArgs(f"manage 剪枝误删信号腿：{_n_sig0} → {_n_sig_rows(final)}")
            write_decisions(final, bars, final_path, t_ty=t_ty)
            d = _run_exe(exe, bars, final_path, fill_mode, defer_max, run_extra + crypto_extra)
        sig = _decisions_digest(final)
        stable = sig == prev_sig
        mr = _count_manage_rejects(d, mgr.decisions, t_ty, _is_ts, _day_off_s)
        rounds.append({"round": i + 1, "manage_rejects": mr, "pruned": len(keys),
                       "stable": bool(stable)})
        prev_sig = sig
        if ref_state is None and more_first and _st_mode != "prev":
            ref_state = nxt_state          # 第一轮产物 = 参考状态（无风控覆盖的真实路径）
            # ⚠️ `prev` 模式下**不冻结**参考态：state_in 随轮次推进（见循环开头）
        more = (i + 1 < converge) and not stable
        if stable and mr == 0:
            converged = True
            break
        # 2026-10-01 全项目 review #41：只在**真的发出了** --emit-state 时才推进 cur_state，
        # 否则末轮（more_first=false → 没传 --emit-state）会把 state_dir 指向一个
        # **从未创建**的目录（未收敛的 run 按图索骥找不到证据）。
        if more_first:
            cur_state = nxt_state

    mr = rounds[-1]["manage_rejects"]
    res = {
        **keep,
        "bars_intraday": bars_intraday,       # 物化后的实际路径（来源 spec 在 keep 里已被覆盖）
        "decisions": final_path,
        "entries": entries,
        "decision_rows": info["rows"],
        # 信号漏斗原始计数（2026-10-07）：产物层据此 + stats/manage 装配 funnel
        "signals": signals_info,
        "signal_seconds": round(info["seconds"], 3),
        "bars_source": bars_src_meta,
        "perf": d["perf"],
        "stats": d["stats"],
        # 🔴 两遍路径也要带 `crypto` 块（2026-10-02 全项目审查 SP-08/XD-04 修）：
        # 单遍路径（L411）有 `"crypto": d.get("crypto")`，两遍路径原先**漏了**
        # ⇒ 加密 manage run 的结果里看不到 `funding_mode` / `funding_paid` /
        # `annual_days` 等口径标记，而报告与 `run.json` 都从这里取数
        # ⇒ 加密报告只能按 A 股口径猜（曾无条件写「年化（244 日）」+ 挂沪深300基准）。
        "crypto": d.get("crypto"),
        # 期货块同权透传（见单遍路径处的长注释）：两遍路径**也必须**带，否则 manage 型期货 run
        # 的产物里看不到成本与未建模清单 —— 与当年 `crypto` 在两遍路径漏传是同一个坑。
        "fut": d.get("fut"),
        # 拒单明细（与单遍路径同口径）：两遍路径原先也没有 → manage run 的拒单
        # 只剩一个计数（实测 103 笔"资金不足"看不到原因，见单遍处的注释）。
        "rejects": d.get("rejects", []),
        "trades_head": d["trades"][:5],
        "manage": {
            "events": mgr.events,
            "decisions": int(len(mgr.decisions)),
            "blocks": len(mgr.blocks),
            "scales": len(mgr.scales),
            "rounds": len(rounds),
            "rounds_detail": rounds,
            "converged": converged,
            "manage_rejects": mr,
            "state_dir": cur_state,
            "seconds": round(mgr.seconds, 3),
        },
        "trades_all": d["trades"],
        "equity": d["equity"],
        "effective_params": _eff_params(d, fill_mode, defer_max, _sell_fill,
                                       _defaults_applied, len(rounds)),
    }
    _emit_report(res, strat=strat, strategy_path=strategy_path, bars=bars, out_dir=out_dir,
                 pl=pl, start=start, end=end, fill_mode=fill_mode)
    return res
