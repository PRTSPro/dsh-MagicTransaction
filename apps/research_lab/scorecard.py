# -*- coding: utf-8 -*-
r"""研究工场 · 因子评分卡（点3 新口径，2026-11-28 老板 m00374 + m00415）。

## 这一层解决什么问题

旧口径（11-27 `narrow_loop` 九闸：净年化>0 / 超额>0 / 换手 / 单年占比 / 覆盖 / 盈亏比 /
胜率 / 头腰差 …）是「策略层」指标拼起来的，结果是 **30 条因子 0 条过闸、SOTA 恒 None、
演进停摆**。老板 m00374 先把口径换成因子层四闸（RankIC / ICIR / 夏普 / 半衰期），
2026-11-28 m02675 **再换成三闸**（RankIC / ICIR / 年化>0），理由见下。
并要求「每个因子跑三种模板」+「10% 动态持仓」+「四项加权评分」。

## 三闸（老板 m02675；ICIR 逐 bar 由 m00415 定）

| 闸 | 阈值 | 取数 |
|:--|:--|:--|
| RankIC | **> 0.03** | `factor_metrics.l1_metrics()['rank_ic_mean']`（训练段） |
| ICIR | **> 0.20（逐 bar）** | 同上 `rank_icir`（= rank_ic_mean / rank_ic_std，**不年化**） |
| 夏普 | **> 1.0** | 模板回测 `sim['sharpe']`（训练段、扣 10bp/边、含资金费） |
| 半衰期 | **> 6 根** | `half_life_bars`（4h ⇒ 至少约 1 天） |

**三闸全过才算 pass**；只有 pass（且非换皮、非退化）才可能进 SOTA。

## 三模板（开跑前定，缺省 `ls`）

| 模板 | 多头腿 | 空头腿 | `leg_frac` |
|:--|:--|:--|:--|
| `long` | IC>0 前 10%，IC<0 后 10% | 无 | 0.10 |
| `short` | 无 | IC>0 空后 10%，IC<0 空前 10% | 0.10 |
| `ls`（缺省） | 同 long | 反向那 10% | 0.05 |

- **方向 100% 由训练段 RankIC 符号决定**（`ic_sign()`），OOS 绝不参与（判据 S5）。
- 持仓只数 = **该 bar 通过闸门的可交易数 × `leg_frac`**，地板 3 只（`eval_core.leg_frac`）。
- 调仓周期 = **该因子 IC 半衰期**；`half_life_bars=None` ⇒ 退回 `HL_FALLBACK=12` 根并置
  `hl_fallback=True`（老板 m00415「其他按你推荐的来」）。

## 评分（四项加权，初值可登记后调）

```
score = 0.35·clip(|RankIC|/0.03, 0, 3)
      + 0.25·clip(|ICIR_bar|/0.20, 0, 3)
      + 0.25·clip(Sharpe/1.0, 0, 3)
      + 0.15·clip(AnnNet/0.1257, 0, 3)
```

`AnnNet` 用**模板回测的净年化**（`sim['net_ann']`，已扣成本与资金费）；0.1257 = 老板
2026-10-22 定的纯 alpha 合格线，作为"满分区"参考值。任一项算不出来 ⇒ `score=None`
（**不编 0**）。

## SOTA 与 near-miss（方案 §3.6）

- `SOTA = pass + 非换皮 + 非退化` 的因子里 `score` 最高者；
- SOTA 空悬时，反馈参照 **near-miss**：先按「未过闸条数」升序、再按「归一化缺口和」升序取第一。
  **near-miss 不进 SOTA 库**，只是给 LLM 一个可比对象。

跑法（本文件自带 self-test）：
    `E:\A-data\.venv\Scripts\python.exe apps\research_lab\scorecard.py --self-test`
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import eval_core as EC  # noqa: E402
import factor_metrics as FM  # noqa: E402

# —— 模板与持仓规则（老板 m00374 / m00415）——
TEMPLATES = ("long", "short", "ls")
DEFAULT_TEMPLATE = "ls"
LEG_FRAC = {"long": 0.10, "short": 0.10, "ls": 0.05}
LEG_MIN = 3
BIG = 10 ** 6                 # 「不设上限」的占位：真实只数由 leg_frac 逐 bar 决定

# —— 评估窗口（老板 m00232「可以拉长训练段，取消验证吧」）——
#: 训练段 T = 2023-01-01~2026-10-31（P 段 2022 只作压测，不参与选择；已取消独立验证段 V）。
#: 🔴 与 `eval_core.DEV_START/DEV_END`（老口径 2022-01-01~2024-12-31）**故意不同**：
#: 那组常量还挂在 `--legacy-gates` 的老 run 与历史读数上，动它会让"老 run 逐位可比"失效。
TRAIN_START = "2023-01-01"
TRAIN_END = "2026-10-31"

# —— 三闸（老板 m02675：去掉夏普闸与半衰期闸，换成年化>0）——
GATE_RANK_IC = 0.03
GATE_ICIR = 0.20
GATE_ANN = 0.0

#: 年化闸用哪条口径（**必须显式记在卡里**，否则又是「按 A 判、读数按 B」）：
#:   "net"  = 全口径净年化（价格 − 成本 − 资金费，收与支都算）。
#:   "gate" = 扣资金费口径（m02308 基座：资金费只当成本、不记收入）。
#: 2026-11-28 老板 m02675 把方向换成「做空高费率 / 做多低或负费率（收租）」——
#: 这条路线挣的就是资金费，若闸用 "gate" 会把主收益剔掉 ⇒ 结构上永远过不了。
#: ⇒ 缺省 "net"；改回 "gate" 即回滚到 m02308 的口径（一行常量，登记见
#:   `.agents\docs\history\域演进与审查记录.md` 2026-11-28 第二条）。
GATE_ANN_BASIS = "net"

# 以下两条**不再是闸**，只作报告与评分参考线（REF 用；卡里仍列出来做对照）。
GATE_SHARPE = 1.0
GATE_HL = 6

# —— 评分（权重初值；改数值须登记 .agents\docs\history\域演进与审查记录.md）——
W_SCORE = {"rank_ic": 0.35, "icir": 0.25, "sharpe": 0.25, "ann": 0.15}
REF = {"rank_ic": GATE_RANK_IC, "icir": GATE_ICIR, "sharpe": GATE_SHARPE, "ann": 0.1257}
CLIP_MAX = 3.0

HL_FALLBACK = 12              # 半衰期算不出来时退回的换仓根数（并记 hl_fallback）
# 半衰期算不出时那一闸按兜底 12 根**判过**还是**判不过**：
# 老板 2026-11-28（m02308）定「按兜底 12 根」⇒ True。改回 False = 回到「算不出就判不过」。
HL_MISSING_PASS = True

# —— 换手引导阈值（老板 m00415：成本磨损导致绩效不佳时要引导降换手）——
COST_SHARE_WARN = 0.50        # 成本腿 / 毛收益 > 50%
TURNOVER_WARN = 0.35          # 换手/天 > 0.35


def _f(x) -> float | None:
    """把 NaN/inf/非数一律折成 None（**不编 0**，与 factor_metrics 同约定）。"""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _ann_of(sim: dict) -> float | None:
    """按 `GATE_ANN_BASIS` 取年化（缺值退回另一条口径，**不编 0**）。

    🔴 **爆仓例外**（2026-11-28 DEF-20261128-03）：`sim["blowup"]` 为真时几何年化
    **口径不成立**（权益已 ≤0）⇒ 一律 `None`，**不许退回另一条口径凑一个数** ——
    那会把「爆仓」洗成「年化有点差」，闸看起来只是没达标。
    """
    if sim.get("blowup"):
        return None
    first, second = (("gate_ann", "net_ann") if GATE_ANN_BASIS == "gate"
                     else ("net_ann", "gate_ann"))
    v = _f(sim.get(first))
    return v if v is not None else _f(sim.get(second))


def ic_sign(factor: pd.Series, panel: pd.DataFrame, start: str, end: str) -> float:
    """训练段 RankIC 符号（+1 / −1）。**唯一口径**：复用 `eval_core._rank_ic_mean`。

    老板 m00374：「模板定了多空，方向就是按 IC 符号来定」。算不出来（样本不足 / 无截面
    信息 / IC 恰为 0）时返回 +1.0 —— 那时三闸几乎必败（`rank_ic=0` 不过 0.03），
    不会因此误进 SOTA；`evaluate()` 另置 `sign_undefined=True` 让报告能看出来。
    """
    v = _f(EC._rank_ic_mean(factor, panel, start, end))
    if v is None or v == 0.0:
        return 1.0
    return 1.0 if v > 0 else -1.0


def book(template: str, factor: pd.Series, sign: float) -> tuple[pd.Series, pd.Series | None, int, int]:
    """按模板 + IC 符号造「多头分数 / 空头分数 / top_n / bottom_n」。

    约定：`_simulate_multi` 的 `short_factor` **越大越该做空**（契约见其 docstring）。
    先把原因子按符号定向成 `long_score = factor × sign`（越大越该做多），于是：
      · `long`  ⇒ 只做多 `long_score` 前 10%；
      · `short` ⇒ 空头腿 = `−long_score`（即原因子的反向那一端）；
      · `ls`    ⇒ 多空各一半，空头腿同 `short`。
    """
    if template not in TEMPLATES:
        raise ValueError(f"template 必须是 {TEMPLATES} 之一（收到 {template!r}）")
    long_score = factor if sign >= 0 else -factor
    short_score = -long_score
    if template == "long":
        return long_score, None, BIG, 0
    if template == "short":
        return long_score, short_score, 0, BIG
    return long_score, short_score, BIG, BIG


def legs_rule_text(template: str) -> str:
    """写进报告/summary 的持仓规则一行话（口径自证）。"""
    lf = LEG_FRAC[template]
    side = 5.0 if template == "ls" else 10.0
    return (f"持仓 = 可交易标的 × {lf:.0%}/侧（地板 {LEG_MIN} 只；模板 {template} ⇒ 每腿 "
            f"{side:g}%，总敞口 100%）")


def evaluate(factor: pd.Series, panel: pd.DataFrame, *, template: str = DEFAULT_TEMPLATE,
             start: str | None = None, end: str | None = None, horizon: int = 1,
             taker_rate: float | None = None, slippage: float | None = None,
             tradable: pd.DataFrame | None = None,
             rebalance_bars: int | None = None) -> dict:
    """一个因子 × 一个模板的完整评分（L1 指标 + 模板回测 + 三闸 + 评分）。

    `rebalance_bars` 缺省 = 该因子半衰期（`None` ⇒ `HL_FALLBACK`）；显式传入则覆盖
    （便于「同因子不同换仓节奏」的敏感性实验，但**不能**传 0/负数 —— `eval_core` 会拒）。
    """
    if template not in TEMPLATES:
        raise ValueError(f"template 必须是 {TEMPLATES} 之一（收到 {template!r}）")
    start = start or TRAIN_START
    end = end or TRAIN_END
    out: dict = {"template": template, "window": f"{start}~{end}",
                 "horizon": int(horizon), "leg_frac": LEG_FRAC[template],
                 "legs_rule": legs_rule_text(template),
                 # 判据基座写进卡里：读报告的人不用猜「这条夏普含不含资金费」
                 "gate_basis": "夏普/年化 = 扣资金费（资金费只当成本，不记资金费收入）；全口径 net 另列"}
    # ① 因子层（L1）：只吃「分数 + 价格」，不碰模板/成本
    l1 = FM.l1_metrics(factor, panel, start=start, end=end, horizon=horizon)
    out["l1"] = l1
    sign = ic_sign(factor, panel, start, end)
    out["ic_sign"] = sign
    out["sign_undefined"] = not math.isfinite(_f(l1.get("rank_ic_mean")) or float("nan"))
    # ② 调仓周期 = 半衰期（根）；算不出来 ⇒ 退回 12 根并记账
    hl = l1.get("half_life_bars")
    hl = int(hl) if isinstance(hl, (int, float)) and _f(hl) else None
    if rebalance_bars is None:
        rb = hl if hl else HL_FALLBACK
        out["hl_fallback"] = hl is None
    else:
        rb = int(rebalance_bars)
        out["hl_fallback"] = False
    out["half_life_bars"] = hl
    out["rebalance_bars"] = rb
    # ③ 模板回测（训练段、扣 10bp/边、含资金费；取消滞回带）
    long_score, short_score, top_n, bottom_n = book(template, factor, sign)
    kw = dict(top_n=top_n, bottom_n=bottom_n, short_factor=short_score,
              weight_mode="equal", hold_band=False, rebalance_bars=rb,
              leg_frac=LEG_FRAC[template], leg_min=LEG_MIN,
              tradable=tradable, start=start, end=end, auto_flip=False)
    if taker_rate is not None:
        kw["taker_rate"] = float(taker_rate)
    if slippage is not None:
        kw["slippage"] = float(slippage)
    sim = EC.simulate_strategy(long_score, panel, **kw)
    out["sim"] = sim
    # ④ 三闸 + 评分
    g = gates_of(out)
    out["gates"] = g
    out["score"], out["score_parts"] = score_of(out)
    out["verdict"] = "pass" if g["all"] else "fail"
    out["gaps"] = _gaps(out)
    return out


def gates_of(r: dict) -> dict:
    """三闸判定（缺值一律算不过，且给 `None` 让报告能看出"没算出"而不是"0 分"）。

    判据口径（2026-11-28 老板 m02675，**取代** m00374 的四闸）：
    - `RankIC > 0.03`、`ICIR(逐bar) > 0.2`（口径不变：取绝对值，方向由 IC 符号自动定）；
    - **`年化 > 0`**（去掉原「夏普>1」与「半衰期>6」两闸）；
      年化用哪条口径由 `GATE_ANN_BASIS` 决定，并写进 `gates["ann_basis"]`：
      `"net"` = 全口径净年化、`"gate"` = 扣资金费（m02308 基座）。

    爆仓（`sim["blowup"]`，DEF-20261128-03）⇒ `ann` 闸**判不过**（几何年化不可计算），
    另挂一个**信息键** `blowup` 让报告能看出「是爆仓」而不是「年化略低」；
    闸键集合不变（`rank_ic`/`icir`/`ann` + `ann_basis`/`hl_fallback`/`degenerate`）。
    """
    l1 = r.get("l1") or {}
    sim = r.get("sim") or {}
    ic = _f(l1.get("rank_ic_mean"))
    icir = _f(l1.get("rank_icir"))
    hl = _f(r.get("half_life_bars"))
    blowup = bool(sim.get("blowup"))
    ann = _ann_of(sim)
    g = {
        "rank_ic": (abs(ic) > GATE_RANK_IC) if ic is not None else False,
        "icir": (abs(icir) > GATE_ICIR) if icir is not None else False,
        "ann": (ann > GATE_ANN) if (ann is not None and not blowup) else False,
        "ann_basis": GATE_ANN_BASIS,
        "hl_fallback": hl is None,      # 仅信息：半衰期不再判闸
        "degenerate": bool(l1.get("degenerate")),
        "blowup": blowup,               # 仅信息（2026-11-28）：权益归零 ⇒ 年化不可计算
    }
    g["n_fail"] = sum(1 for k in ("rank_ic", "icir", "ann") if not g[k])
    g["all"] = g["n_fail"] == 0 and not g["degenerate"]
    return g


def _clip(x: float) -> float:
    return max(0.0, min(CLIP_MAX, x))


def score_of(r: dict) -> tuple[float | None, dict]:
    """四项加权评分；任一项缺值 ⇒ `(None, {...None})`（**不编 0**）。

    夏普/年化取**判据口径**（`gate_sharpe`/`gate_ann` = 扣资金费、不记资金费收入），
    与「年化闸」同一套数 —— 否则会出现「闸按 A 判、分按 B 给」。
    """
    l1 = r.get("l1") or {}
    sim = r.get("sim") or {}
    sh = _f(sim.get("gate_sharpe"))
    if sh is None:
        sh = _f(sim.get("sharpe"))
    an = _ann_of(sim)
    vals = {
        "rank_ic": _f(l1.get("rank_ic_mean")),
        "icir": _f(l1.get("rank_icir")),
        "sharpe": sh,
        "ann": an,
    }
    parts: dict = {}
    total = 0.0
    # 🔴 只有 **IC/ICIR 取绝对值**：方向由 IC 符号自动定（因子反着用），信息量 = |IC|。
    # `sharpe` / `ann` 是**定向之后**的模板读数 —— 负夏普/负年化说明这套模板在亏钱，
    # 必须给 0 分。⚠️ 2026-11-28 首轮烟测抓到：原实现对四项一律 `abs()`，
    # 一个 sharpe −0.88、四闸全不过的因子拿到 0.69 分（"亏得越多分越高"）。
    for k, v in vals.items():
        if v is None:
            return None, {kk: None for kk in W_SCORE}
        c = _clip((abs(v) if k in ("rank_ic", "icir") else v) / REF[k])
        parts[k] = round(W_SCORE[k] * c, 6)
        total += W_SCORE[k] * c
    return round(total, 6), parts


def _gaps(r: dict) -> list[dict]:
    """三闸的**量化缺口**（反馈第 2 段要用它，而不是让 LLM 自己猜）。"""
    l1 = r.get("l1") or {}
    sim = r.get("sim") or {}
    now = {
        "rank_ic": _f(l1.get("rank_ic_mean")),
        "icir": _f(l1.get("rank_icir")),
        "ann": _ann_of(sim),
    }
    need = {"rank_ic": GATE_RANK_IC, "icir": GATE_ICIR, "ann": GATE_ANN}
    out = []
    for k in ("rank_ic", "icir", "ann"):
        cur = now[k]
        ok = (abs(cur) > need[k]) if cur is not None else False
        item = {"gate": k, "now": cur, "need": need[k], "ok": ok}
        if k == "ann":
            # 年化闸的门槛是 0 ⇒ 用评分参考线做归一化尺度，否则缺口大小没有量纲
            item["span"] = REF["ann"]
            if bool(sim.get("blowup")):
                # 爆仓（2026-11-28 DEF-20261128-03）：必须给出**原因**，否则反馈里只有
                # 一个 now=None，模型分不清「爆仓」与「缺样本 / 算不出」。
                item["reason"] = "权益归零（爆仓），几何年化不可计算"
        if cur is not None and cur != 0 and k != "ann":
            item["ratio"] = round(abs(need[k] / cur), 4)
        out.append(item)
    return out


def near_miss_key(r: dict) -> tuple:
    """near-miss 排序键：未过闸条数升序 → 归一化缺口和升序（越小越接近过闸）。"""
    g = r.get("gates") or {}
    gaps = r.get("gaps") or []
    short = 0.0
    for it in gaps:
        if it.get("ok"):
            continue
        cur, need = it.get("now"), it.get("need")
        if it["gate"] == "ann":
            # 年化闸门槛是 0 ⇒ 用评分参考线归一化；负得越深缺得越多
            span = float(it.get("span") or REF["ann"])
            short += 1.0 if cur is None else max(0.0, 1.0 - (cur / span))
        elif cur is None:
            short += 1.0
        else:
            short += max(0.0, 1.0 - abs(cur) / need)
    return (int(g.get("n_fail", 3)), round(short, 6))


def pick_sota(rows: list[dict]) -> dict | None:
    """SOTA = 三闸全过 + 非换皮 + 非退化的因子里 score 最高者（老板 m00374「只把经过标准的进库」）。

    行里没有 `gates` 时按 `gates_of(row)` 现算（调用方不必先跑一遍 gates）。
    """
    cands = []
    for r in rows:
        g = r.get("gates") or gates_of(r)
        if g.get("all") and not r.get("dup_of") and r.get("score") is not None:
            cands.append((r, g))
    if not cands:
        return None
    return max(cands, key=lambda rg: ((rg[0].get("score") or 0.0),
                                     -int(rg[1].get("n_fail", 9))))[0]


def pick_near_miss(rows: list[dict]) -> dict | None:
    cands = [r for r in rows if r.get("score") is not None and not r.get("dup_of")]
    if not cands:
        return None
    return min(cands, key=near_miss_key)


def turnover_hint(sim: dict) -> str | None:
    """换手引导（老板 m00415）：成本磨损大或换手过高时，必须给「当前值 → 目标值」+ 三项手段。"""
    gross = _f(sim.get("gross_ann"))
    cost = _f(sim.get("cost_leg_ann"))
    turn = _f(sim.get("turnover_per_day"))
    reasons = []
    if gross and cost is not None and gross > 0 and abs(cost) / gross > COST_SHARE_WARN:
        reasons.append(f"成本腿 {cost:.2%} 占毛收益 {gross:.2%} 的 {abs(cost) / gross:.0%}"
                       f"（> {COST_SHARE_WARN:.0%}）")
    if turn is not None and turn > TURNOVER_WARN:
        reasons.append(f"换手 {turn:.3f} 次/天（> {TURNOVER_WARN}）")
    if not reasons:
        return None
    cur_turn = f"{turn:.3f}" if turn is not None else "?"
    return ("【降换手引导】" + "；".join(reasons) + f"。可选手法：① 拉长持有（当前换仓 {sim.get('rebalance_bars')} 根，"
            f"可试 2× 或 3×）；② 加状态过滤（只在特定 regime/流动性档开仓）；③ 降低重排频率"
            f"（把重排从每 bar 改为每 H 根，H 取半衰期的整数倍）。目标：换手 {cur_turn} → ≤ "
            f"{TURNOVER_WARN} 次/天，且成本腿占比 ≤ {COST_SHARE_WARN:.0%}。")


def feedback_contract(row: dict, sota: dict | None = None,
                      near: dict | None = None) -> str:
    """喂给 LLM 的**反馈四段**契约（老板 m00374 + m00415：只给方向、不写具体因子）。"""
    l1 = row.get("l1") or {}
    sim = row.get("sim") or {}
    g = row.get("gates") or {}
    lines = [
        "## 本轮评分卡（客观读数，已由系统算好，**不许改写数字**）",
        f"- 模板 {row.get('template')}｜{row.get('legs_rule')}｜窗口 {row.get('window')}"
        f"｜调仓 {row.get('rebalance_bars')} 根（半衰期 {row.get('half_life_bars')}"
        f"{'，退回缺省' if row.get('hl_fallback') else ''}）",
        f"- RankIC {_fmt(l1.get('rank_ic_mean'))}（闸 {GATE_RANK_IC}）｜逐 bar ICIR "
        f"{_fmt(l1.get('rank_icir'))}（闸 {GATE_ICIR}）｜年化 {_fmt(_ann_of(sim), pct=True)}"
        f"（闸 > {GATE_ANN}，口径 {GATE_ANN_BASIS}）",
        f"- 参考线（**不判闸**）：夏普 {_fmt(sim.get('sharpe'))}｜半衰期 {row.get('half_life_bars')}"
        f"｜判据夏普(扣资金费) {_fmt(sim.get('gate_sharpe'))}"
        f"｜判据年化 {_fmt(sim.get('gate_ann'), pct=True)}",
        f"- 净年化 {_fmt(sim.get('net_ann'), pct=True)}｜毛年化 {_fmt(sim.get('gross_ann'), pct=True)}"
        f"｜成本腿 {_fmt(sim.get('cost_leg_ann'), pct=True)}｜换手 {_fmt(sim.get('turnover_per_day'))} 次/天"
        f"｜每侧中位 {_fmt(sim.get('n_leg_med'))} 只",
        f"- 三闸：{'全过 ✅' if g.get('all') else f"未过 {g.get('n_fail')} 条 ❌"}"
        f"｜评分 {_fmt(row.get('score'))}（分项 {row.get('score_parts')}）",
    ]
    gaps = [it for it in (row.get("gaps") or []) if not it.get("ok")]
    if gaps:
        # `reason` 只在「有原因要说」时出现（目前 = 爆仓），老 run 的反馈文本逐字不变。
        lines.append("- 量化缺口：" + "；".join(
            f"{it['gate']} 现 {_fmt(it.get('now'))} / 需 > {it['need']}"
            + (f"（{it['reason']}）" if it.get("reason") else "") for it in gaps))
    ref = sota or near
    if ref is not None:
        rl1, rsim = ref.get("l1") or {}, ref.get("sim") or {}
        lines.append(
            f"- 参照{'SOTA' if sota is not None else '（SOTA 空悬，用 near-miss）'} "
            f"{ref.get('factor', ref.get('name', '?'))}：RankIC {_fmt(rl1.get('rank_ic_mean'))}"
            f"｜ICIR {_fmt(rl1.get('rank_icir'))}｜夏普 {_fmt(rsim.get('sharpe'))}"
            f"｜净年化 {_fmt(rsim.get('net_ann'), pct=True)}｜评分 {_fmt(ref.get('score'))}")
        d_sh = (_f(sim.get("sharpe")) or 0.0) - (_f(rsim.get("sharpe")) or 0.0)
        d_ic = abs(_f(l1.get("rank_ic_mean")) or 0.0) - abs(_f(rl1.get("rank_ic_mean")) or 0.0)
        lines.append(f"- 量化对比（本轮 − 参照）：Δ夏普 {d_sh:+.3f}｜Δ|RankIC| {d_ic:+.4f}")
    hint = turnover_hint(sim)
    if hint:
        lines.append(hint)
    lines += [
        "## 反馈输出格式（四段，缺一段即视为不合格）",
        "1. **Decision**：保留 / 放弃 + 是否建议进 SOTA（只能依据上面的三闸结论，不许自定义标准）。",
        "2. **Reason（归因，必须三选一并给定量缺口）**：逻辑漏洞（因子经济学讲不通）/ 数据问题"
        "（覆盖、口径、幸存者偏差）/ 过拟合迹象（dev 好 OOS 差、参数敏感、单年集中）。"
        "写 1~2 条实验笔记，指名是哪一档，**引用上一行的数字**。",
        "3. **与参照的量化对比**：引用上一条参照读数，说清本轮差在哪一项、差多少。",
        "4. **下一轮方向建议**：只给**方向**（往哪个数据维度/哪种经济机制挖、避开什么），"
        "**不要写具体因子公式或名字**（老板 m00415）。",
        "另外：对**上一轮的假设**给一句评估（通过验证 / 未通过）并说明依据。",
    ]
    return "\n".join(lines)


def _fmt(x, pct: bool = False) -> str:
    v = _f(x)
    if v is None:
        return "—"
    return f"{v:+.2%}" if pct else f"{v:+.4f}"


# ----------------------------------------------------------------------------
# self-test：合成面板上把「评分卡本身」钉死（能不能变红见 tests/test_scorecard.py）
# ----------------------------------------------------------------------------
def _mk(n_inst: int = 40, n_bar: int = 200, seed: int = 5) -> tuple[pd.DataFrame, pd.Series]:
    """合成面板 + **真带预测力**的因子（每 instrument 一个漂移项，因子 = 漂移 ⇒ 正 IC）。"""
    rng = np.random.default_rng(seed)
    drift = rng.normal(0.0, 0.0025, n_inst)      # 每只自己的期望收益
    frames = []
    for i in range(n_inst):
        code = f"S{i:02d}USDT"
        steps = rng.normal(drift[i], 0.01, n_bar)
        close = 100.0 * np.exp(np.cumsum(steps))
        frames.append(pd.DataFrame({
            "instrument": code,
            "datetime": pd.date_range("2023-01-01", periods=n_bar, freq="1h"),
            "$close": close, "$funding_sum": np.zeros(n_bar)}))
    panel = pd.concat(frames, ignore_index=True).set_index(
        ["instrument", "datetime"]).sort_index()
    bias = pd.Series(drift, index=[f"S{i:02d}USDT" for i in range(n_inst)])
    f = panel.index.get_level_values("instrument").map(bias).to_series(index=panel.index)
    return panel, f


def _self_test() -> int:
    fails = []
    panel, f = _mk()
    win = dict(start="2023-01-01", end="2023-12-31")

    if tuple(TEMPLATES) != ("long", "short", "ls") or DEFAULT_TEMPLATE != "ls":
        fails.append(f"模板集/d 缺省不符：{TEMPLATES} / {DEFAULT_TEMPLATE}")
    if LEG_FRAC != {"long": 0.10, "short": 0.10, "ls": 0.05}:
        fails.append(f"leg_frac 不符：{LEG_FRAC}")
    if (GATE_RANK_IC, GATE_ICIR, GATE_ANN) != (0.03, 0.20, 0.0):
        fails.append("三闸阈值被改")
    if GATE_ANN_BASIS not in ("net", "gate"):
        fails.append(f"年化闸口径非法：{GATE_ANN_BASIS}")
    if (GATE_SHARPE, GATE_HL) != (1.0, 6):
        fails.append("参考线（夏普/半衰期）被改")
    if abs(sum(W_SCORE.values()) - 1.0) > 1e-12:
        fails.append(f"评分权重和 != 1：{sum(W_SCORE.values())}")

    # ① 方向：负 IC 因子 ⇒ sign=-1；多空两腿分数互为相反数
    neg = -f
    s_neg = ic_sign(neg, panel, win["start"], win["end"])
    if s_neg != -1.0:
        fails.append(f"负 IC 因子 sign 应为 -1，实得 {s_neg}")
    ls_long, ls_short, tn, bn = book("ls", neg, s_neg)
    if not (ls_long.equals(f) and ls_short.equals(-f)):
        fails.append("负 IC + ls：多头分应回到原因子、空头分应为反向")
    l_long, s_long, tn2, bn2 = book("long", f, 1.0)
    if s_long is not None or bn2 != 0:
        fails.append("纯多模板不该有空头分数/空头名额")
    l_sh, s_sh, tn3, bn3 = book("short", f, 1.0)
    if s_sh is None or tn3 != 0 or bn3 != BIG:
        fails.append("纯空模板应只有空头腿")

    # ② 三闸判定：造一份「全过」与「全不过」
    fake_pass = {"l1": {"rank_ic_mean": 0.05, "rank_icir": 0.35, "degenerate": False},
                 "sim": {"net_ann": 0.08, "gate_sharpe": 1.8}, "half_life_bars": 12}
    g = gates_of(fake_pass)
    if not g["all"] or g["n_fail"] != 0:
        fails.append(f"全过样本应 all=True：{g}")
    fake_fail = {"l1": {"rank_ic_mean": 0.01, "rank_icir": 0.1, "degenerate": False},
                 "sim": {"net_ann": -0.2}, "half_life_bars": 3}
    g2 = gates_of(fake_fail)
    if g2["all"] or g2["n_fail"] != 3:
        fails.append(f"全不过样本应 n_fail=3：{g2}")
    # 2026-11-28 老板 m02675：半衰期**不再判闸** ⇒ 算不出只记 flag，不影响结论
    g3 = gates_of({"l1": {}, "sim": {}, "half_life_bars": None})
    if g3["all"] or g3["n_fail"] != 3 or not g3["hl_fallback"] or "half_life" in g3:
        fails.append(f"缺值样本：三闸全判不过(3)、hl_fallback 标位、且不再有 half_life 闸：{g3}")
    # 缺值不许被当成 0 分通过
    if gates_of({"l1": {}, "sim": {}, "half_life_bars": None})["all"]:
        fails.append("缺值样本不能全过")
    # 阈值是**严格大于**：正好等于阈值算不过
    edge = {"l1": {"rank_ic_mean": 0.03, "rank_icir": 0.20, "degenerate": False},
            "sim": {"net_ann": 0.0}, "half_life_bars": 6}
    if gates_of(edge)["all"]:
        fails.append("三闸是严格大于，等值必须判不过（防「卡在阈值上就算过」）")

    # ③ 评分：满分区 = 3×权重之和 = 3（clip 上限），缺项 = None
    full = {"l1": {"rank_ic_mean": 0.09, "rank_icir": 0.60},
            "sim": {"sharpe": 3.0, "net_ann": 0.40}}
    sc, parts = score_of(full)
    if sc is None or abs(sc - 3.0) > 1e-9:
        fails.append(f"满分区应被 clip 到 3.0，实得 {sc} / {parts}")
    if score_of({"l1": {"rank_ic_mean": 0.05}, "sim": {}})[0] is not None:
        fails.append("缺值必须给 None，不许当 0 分参与排序")

    # ④ near-miss 排序：差 1 条 < 差 2 条；同条数比缺口和
    r1 = {"gates": {"n_fail": 1}, "score": 1.0,
          "gaps": [{"gate": "ann", "now": 0.02, "need": 0.0, "ok": False, "span": 0.1257}]}
    r2 = {"gates": {"n_fail": 2}, "score": 1.2,
          "gaps": [{"gate": "ann", "now": -0.5, "need": 0.0, "ok": False, "span": 0.1257},
                   {"gate": "icir", "now": 0.05, "need": 0.2, "ok": False}]}
    r3 = {"gates": {"n_fail": 1}, "score": 0.5,
          "gaps": [{"gate": "icir", "now": 0.02, "need": 0.2, "ok": False}]}
    if near_miss_key(r1) >= near_miss_key(r2) or not (near_miss_key(r1) < near_miss_key(r3)):
        fails.append(f"near-miss 排序错：{near_miss_key(r1)} {near_miss_key(r2)} {near_miss_key(r3)}")

    # ⑤ SOTA：只收三闸全过；有则取 score 最高
    rows = [dict(fake_pass, score=1.0, dup_of=None), dict(fake_fail, score=9.0, dup_of=None)]
    s = pick_sota(rows)
    if not s or s["score"] != 1.0:
        fails.append(f"SOTA 必须只从全过里挑且取最高分：{s}")
    if pick_sota([dict(fake_fail, score=9.0, dup_of=None)]) is not None:
        fails.append("没有全过样本时 SOTA 必须是 None（空悬）")
    if pick_sota([dict(fake_pass, score=5.0, dup_of="X")]) is not None:
        fails.append("换皮因子不许进 SOTA")

    # ⑥ 换手引导：成本占比高 / 换手高 ⇒ 必须给「当前值 → 目标值」
    h = turnover_hint({"gross_ann": 0.20, "cost_leg_ann": 0.15,
                       "turnover_per_day": 0.60, "rebalance_bars": 6})
    if not h or "降换手" not in h or "0.600" not in h or "0.35" not in h:
        fails.append(f"换手引导缺内容：{h}")
    if turnover_hint({"gross_ann": 0.20, "cost_leg_ann": 0.02,
                      "turnover_per_day": 0.10}) is not None:
        fails.append("成本/换手都健康的样本不该出现引导行")

    # ⑦ 真跑一次（合成面板，纯多模板）：结构齐、键可 JSON 化、方向按 sign 翻
    r = evaluate(f, panel, template="long", **win)
    for k in ("template", "l1", "sim", "gates", "score", "verdict", "gaps", "legs_rule"):
        if k not in r:
            fails.append(f"evaluate 缺键 {k}")
    if r.get("rebalance_bars") != (r.get("half_life_bars") or HL_FALLBACK):
        fails.append(f"调仓周期应 = 半衰期（或退回 {HL_FALLBACK}）：{r.get('rebalance_bars')}")
    import json
    try:
        json.dumps({k: v for k, v in r.items() if k != "sim"} | {"sim": r["sim"]},
                   ensure_ascii=False, default=str)
    except Exception as e:  # noqa: BLE001
        fails.append(f"evaluate 结果不能 JSON 化：{e}")

    print("=== scorecard self-test：自洽性检查 ===")
    if fails:
        for m in fails:
            print(f"[FAIL] {m}")
        print(f"结论：FAIL={len(fails)}")
        return 1
    print("结论：PASS（三闸=RankIC 0.03 / ICIR 0.20 / 年化>0（口径 net） · "
          "权重 0.35/0.25/0.25/0.15 · 模板 long/short/ls）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="研究工场因子评分卡（点3 新口径）")
    ap.add_argument("--self-test", action="store_true", help="跑自洽性检查")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
