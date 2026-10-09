# -*- coding: utf-8 -*-
r"""indicators.py —— 当日指标**现算**（二期）：把 build-ind 的口径在 Python 侧复刻，只算需要的那一天。

为什么需要：\`run --realtime\` 的预演信号要跟 17:30 后的正式口径**等价**。指标库（ducklake_ind）里没有
当天行，若"沿用上一交易日"就是近似 —— 本模块按 \`scripts\md_tools\src\ind.rs\` 的**同一口径**现算当天值。

口径正本 = \`ind.rs\` 顶部注释（2026-09-19 冻结）+ 流式核心：
  · 全用**后复权价**；
  · KDJ(9,3,3)：rsv=(c-llv9)/(hhv9-llv9)*100（窗口 i-8..=i，**不足 9 根就用现有根数**），
    k=ewm(rsv,1/3)、d=ewm(k,1/3)、j=3k-2d；
  · ATR(14)：tr=max(h-l,|h-pc|,|l-pc|)（**首根 pc=NaN ⇒ tr=h-l**）、atr=ewm(tr,1/14)；
  · ewm 对齐 pandas 默认（adjust=False + ignore_na=False）⇒ 用 pandas \`ewm(alpha=..., adjust=False)\`；
  · 递归量（ewm）**从序列首根起算** ⇒ 复刻值依赖序列起点：本仓物化 bars 起于策略 \`bars_start\`，
    而官方 build-ind 起于库里最早一根 ⇒ 两者相差一个"warmup 残差"（KDJ 衰减 (2/3)^n、ATR (13/14)^n）。
    实测（见 tests/t_indicators_vs_lake）：250 根后 KDJ 逐位一致、ATR 相对误差 ~1e-8 量级 —— 报告里必须写明。
"""
from __future__ import annotations

import pandas as pd

K_WINDOW = 9
ALPHA_K = 1.0 / 3.0
ALPHA_ATR = 1.0 / 14.0


def kdj_atr(frame: pd.DataFrame) -> pd.DataFrame:
    """按标的现算 KDJ-J 与 ATR(14)（frame 列：ts_code,time,high,low,close；须按 time 升序）。"""
    out = []
    for code, g in frame.groupby("ts_code", sort=False):
        g = g.sort_values("time")
        c, h, l = g["close"], g["high"], g["low"]
        llv = l.rolling(K_WINDOW, min_periods=1).min()
        hhv = h.rolling(K_WINDOW, min_periods=1).max()
        rng = hhv - llv
        rsv = (c - llv) / rng * 100.0                 # 零波动段：0/0=NaN（与 Rust 同，非缺陷）
        k = rsv.ewm(alpha=ALPHA_K, adjust=False).mean()
        d = k.ewm(alpha=ALPHA_K, adjust=False).mean()
        pc = c.shift(1)
        tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)   # 首根 NaN 被跳过 ⇒ h-l
        atr = tr.ewm(alpha=ALPHA_ATR, adjust=False).mean()
        out.append(pd.DataFrame({"ts_code": code, "time": g["time"].to_numpy(),
                                 "kdj_j": (3.0 * k - 2.0 * d).to_numpy(),
                                 "atr_14": atr.to_numpy()}))
    if not out:
        return pd.DataFrame(columns=["ts_code", "time", "kdj_j", "atr_14"])
    return pd.concat(out, ignore_index=True)
