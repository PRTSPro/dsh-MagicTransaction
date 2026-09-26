# -*- coding: utf-8 -*-
"""共享工具：事件→区间→成员矩阵→等权指数→统计（画像/规则优化两脚本共用）"""
import numpy as np
import pandas as pd


def build_intervals(ev: pd.DataFrame, ok: pd.Series) -> pd.DataFrame:
    """事件序列 → 入池区间 [valid_from, valid_to]。
    ev 须含 ts_code/ann/ed/eff 且按 (ts_code, ann, ed) 排序；ok 与 ev 同长（bool）。
    区间自生效日开，至下一事件生效日关（含两端）；末端开放到 9999-12-31。"""
    d = ev[["ts_code", "ann", "ed", "eff"]].copy()
    d["ok"] = np.asarray(ok, dtype=bool)
    d["eff_next"] = d.groupby("ts_code", sort=False)["eff"].shift(-1)
    iv = d[d["ok"]][["ts_code", "eff", "eff_next"]].copy()
    iv["valid_to"] = iv["eff_next"].fillna(pd.Timestamp("9999-12-31"))
    return iv.rename(columns={"eff": "valid_from"})[["ts_code", "valid_from", "valid_to"]]


def intersect_mainboard(iv: pd.DataFrame, mb: pd.DataFrame) -> pd.DataFrame:
    """与主板时点区间求交（mb: ts_code, valid_from, valid_to 已 coalesce）"""
    m = iv.merge(mb, on="ts_code", suffixes=("_iv", "_mb"))
    vf = m[["valid_from_iv", "valid_from_mb"]].max(axis=1)
    vt = m[["valid_to_iv", "valid_to_mb"]].min(axis=1)
    out = pd.DataFrame({"ts_code": m["ts_code"], "vf": vf, "vt": vt})
    return out[out["vf"] <= out["vt"]].reset_index(drop=True)


def membership_matrix(intervals: pd.DataFrame, dates, columns) -> pd.DataFrame:
    arr = np.zeros((len(dates), len(columns)), dtype=bool)
    col_ix = {c: i for i, c in enumerate(columns)}
    dts = dates.values
    for code, grp in intervals.groupby("ts_code"):
        j = col_ix.get(code)
        if j is None:
            continue
        for vf, vt in zip(grp["vf"], grp["vt"]):
            i0 = dts.searchsorted(np.datetime64(pd.Timestamp(vf)), side="left")
            i1 = dts.searchsorted(np.datetime64(pd.Timestamp(vt)), side="right")
            if i1 > i0:
                arr[i0:i1, j] = True
    return pd.DataFrame(arr, index=dates, columns=columns)


def ew_index(R: pd.DataFrame, M: pd.DataFrame):
    """等权日再平衡净值（首日=100）与日收益；R 须与 M 同 index/columns"""
    Rm = R.where(M)
    r = Rm.mean(axis=1)
    n = M.sum(axis=1)
    v = 100.0 * (1.0 + r.shift(fill_value=0.0)).cumprod()
    return v, r, n


def stats(v: pd.Series, label: str, n: pd.Series = None) -> dict:
    r = v.pct_change().dropna()
    yrs = (v.index[-1] - v.index[0]).days / 365.25
    cagr = (v.iloc[-1] / 100.0) ** (1 / yrs) - 1
    vol = r.std() * np.sqrt(244)
    out = {"变体": label, "累计": v.iloc[-1] / 100 - 1, "年化": cagr, "波动": vol,
           "夏普": cagr / vol, "最大回撤": (v / v.cummax() - 1).min()}
    if n is not None:
        out["成分中位"] = int(n.median())
    return out
