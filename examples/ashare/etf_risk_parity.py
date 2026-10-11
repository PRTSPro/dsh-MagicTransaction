# -*- coding: utf-8 -*-
r"""跨资产 ETF 风险平价 + 波动率目标（P2.3，2026-10-11）

**定位：manage 契约 v5「目标权重原语」的配置型消费方**（第二个消费方）。
背景：趋势型策略上的 A/B 已证伪目标权重口径（\`etf_asset_trend_mw.py\`：固定名义 + qty 胜出，
因为权益比例定仓会把增量资金押到新入榜标的、稀释老赢家）。但目标权重原语的**价值面**是
配置型/再平衡型组合 —— 本策略就是那个消费方：它**必须**每期把组合调回目标权重（这正是风险平价的定义）。

## 口径
- 池 \`pool:etf_asset\`（六类跨资产 ETF：宽基/风格/行业/港股/海外/债券，月度重选真时点）；
- 每 20 个交易日调仓：趋势闸门 \`mom120>0\` → 取 \`vol120\` 最低的 K=6 只 → **逆波动权重**；
- **波动率目标**：组合 σ 按 ρ=0.5 简化式估计，\`scale = min(1, 0.12 / σ_p)\` ⇒ 高波动期自动留现金；
- 权重在 fin_sql 视图里算好并**前向填充**（\`tgt_w\`），manage 只负责"读目标 → 调到目标"：
  \`ctx.field(c, "tgt_w")\` → \`ctx.target_weight(c, w)\`，非目标清仓。

## 必配
\`--manage-state-mode prev\`（目标仓位原语的差额必须对着**当前轮真实态**算，见 契约速查 §8.4）。

## 判据（跑完看）
① 持仓权重贴近 \`tgt_w\`（\`strategy diagnose\` 的 ④ 权重段：top1 应显著低于 1.0）；
② 权重之和 < 1 的时段存在（波动率目标生效 ⇒ 有现金）；③ 换手 = 调仓频率量级（不应日频微调）。
"""
CONFIG = {
    "name": "etf_risk_parity",
    "freq": "day",
    "universe": ["pool:etf_asset"],
    "universe_mode": "daily",          # 区间制池逐日成分（成分过滤只作用在候选上）
    "bars": "etf",
    "fin_sql": "etf_risk_parity.sql",
    "period": ["20160104", "20260917"],
    "params": {"reb_days": 20, "k": 6, "target_vol": 0.12},
}
REQUIRES = {"fields": ["tgt_w", "vol120", "mom120"]}


def signals(ctx):
    """持仓态 = tgt_w > 0（前向填充 ⇒ 调仓日之间保持；1→0 边沿由 manage 接管的出场表达）。

    🔴 入场只买 1 手（qty=100，仅在 0→1 边沿）：本策略的仓位由 manage 按目标权重决定，
    而 entries 的买单在终跑里**真会成交** —— 若按缺省现金比例买，二十多只的连环买会把现金吃光
    （实测：24 笔拒单 ⇒ manage 无钱可买 ⇒ 158 条决策被剪枝、结果与"无 manage"逐位相同）。
    1 手买单只起**锚点**作用（试跑建锚点 = 目标集），仓位交给 ctx.target_weight。
    """
    return ctx.sql_signal(
        "WITH s AS (SELECT ts_code, time, CASE WHEN tgt_w > 0 THEN 1 ELSE 0 END AS signal FROM ind), "
        "e AS (SELECT s.*, s.signal - lag(s.signal, 1, 0) OVER (PARTITION BY ts_code ORDER BY time) AS d "
        "       FROM s) "
        "SELECT ts_code, time, signal, CASE WHEN d = 1 THEN 100 ELSE NULL END AS qty FROM e")


def manage(ctx):
    """读到目标权重就调到目标（**这就是风险平价**），非目标清仓。

    只在该"目标向量变化"或存在越界持仓时动作 —— 否则每根 bar 都微调会把成本吃光。
    """
    if "codes" not in ctx.st:
        a = ctx.anchors()
        ctx.st["codes"] = (sorted(set(a["ts_code"].astype(str))) if a is not None and len(a) else [])
    today = str(ctx.today)[:10]
    tgt: dict[str, float] = {}
    for c in ctx.st["codes"]:
        w = ctx.field(c, "tgt_w", at=today)
        if w is not None and float(w) > 0:
            tgt[c] = float(w)
    if not tgt:
        return
    held = set(ctx.held)
    stray = held - set(tgt)
    if ctx.st.get("last_tgt") == tgt and not stray:
        return                                   # 目标未变且无越界 ⇒ 不动
    ctx.st["last_tgt"] = dict(tgt)
    for c in sorted(stray):
        ctx.sell(c, reason="非目标")
    for c in sorted(tgt):
        ctx.target_weight(c, tgt[c], reason="风险平价")
