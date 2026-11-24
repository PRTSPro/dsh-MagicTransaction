# -*- coding: utf-8 -*-
"""研究工场 · 面板频率自适应（消除「换频率必须手设环境变量」这个静默腐烂点）。

## 为什么需要它

`eval_core` 的三个频率常量在**模块导入时**由环境变量求值：

    BARS_YEAR = int(os.environ.get("ADATA_RESEARCH_BARS_YEAR", "365"))
    H_MAIN    = int(os.environ.get("ADATA_RESEARCH_H", "1"))
    H_ALT     = int(os.environ.get("ADATA_RESEARCH_H5", "5"))

日频（365/1/5）是历史默认。1h 面板必须改成 8760/24/120，否则：
  * 年化与夏普按 365 根/年算 ⇒ **放大 24 倍**；
  * 持有期按 1 根 bar（= 1 小时）算 ⇒ 与日频「持 1 天」不可比。

2026-11-23 之前这件事只能靠人手 export 三个环境变量，没有任何判据守它 —— 忘了设就得到
一份「看起来正常、其实年化错 24 倍」的读数（静默腐烂）。本模块把推断做成自动：

  * 读面板 datetime 索引的**唯一时刻排序间隔中位数**判断 bar 宽度；
  * `>= 20h` 视为日频（365/1/5，历史默认逐位不变）；更细的按 `8760/间隔小时` 推 `BARS_YEAR`，
    `24/间隔` 推主持有期、`120/间隔` 推对照持有期（1h ⇒ 8760/24/120；4h ⇒ 2190/6/30）。
  * **默认覆盖**环境变量（要让错值没法静默留下）；`ADATA_RESEARCH_FREQ_AUTO=0` 可关回手动。

## 用法（必须在 `import eval_core` **之前**调）

    import freq_adapt
    freq_adapt.apply_env(panel_path)      # 之后再 import eval_core
    import eval_core

`infer()` 只读 `datetime` 一列（连 `$close` 都不载），不加载全量面板。

🔴 内存红线（2026-11-24）：面板 1.05GB / 16 列，而推断频率只需要时刻列 ⇒ 用 pyarrow
**单列投影**读。这里刻意不用 `pd.read_parquet(columns=...)`：pandas 会照样构造索引、
且一次只读一列时 pyarrow 的列裁剪才真的省（实测 3 列投影 0.78s / 单列更快）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 日频历史默认（与 eval_core / crypto_runner 逐位一致）
DAILY = {"bars_year": 365, "h": 1, "h5": 5, "bar_hours": 24.0, "freq": "1d"}
# 判日频的阈值：间隔中位数 >= 20h 就算日频（容忍夏令时/缺口造成的 23h、25h）
DAILY_GAP_HOURS = 20.0

ENV_BARS_YEAR = "ADATA_RESEARCH_BARS_YEAR"
ENV_H = "ADATA_RESEARCH_H"
ENV_H5 = "ADATA_RESEARCH_H5"
ENV_AUTO = "ADATA_RESEARCH_FREQ_AUTO"


def _read_index(path: Path):
    """面板的全部唯一时刻（升序 Series）。只读 `datetime` 一列 ⇒ 峰值内存与面板列数无关。"""
    import pandas as pd  # noqa: PLC0415
    import pyarrow.parquet as pq  # noqa: PLC0415

    names = pq.read_schema(str(path)).names
    if "datetime" not in names:
        raise ValueError(f"面板索引缺 datetime 层（实有列 {names}）：{path}")
    tbl = pq.read_table(str(path), columns=["datetime"])  # 单列投影，不载索引/其它列
    return pd.Series(sorted(pd.unique(pd.to_datetime(tbl.column("datetime").to_pandas()))))



def infer(panel_path: str | Path) -> dict:
    """从面板推断频率参数。返回 `{bars_year, h, h5, bar_hours, freq}`。

    判据：唯一时刻排序后 diff 的**中位数**（避开跨标的/缺口造成的极端间隔）。
    """
    path = Path(panel_path)
    if not path.exists():
        raise FileNotFoundError(f"面板不存在：{path}")
    uniq = _read_index(path)
    if len(uniq) < 3:
        raise ValueError(f"面板时刻数不足（{len(uniq)}），无法推断频率：{path}")
    gap_s = float(uniq.diff().dt.total_seconds().dropna().median())
    if not gap_s or gap_s <= 0:
        raise ValueError(f"面板时刻间隔无法推断（median gap = {gap_s}）：{path}")
    hours = gap_s / 3600.0
    if hours >= DAILY_GAP_HOURS:
        return dict(DAILY)
    bars_year = max(1, int(round(8760.0 / hours)))
    h = max(1, int(round(24.0 / hours)))
    h5 = max(1, int(round(120.0 / hours)))
    label = f"{hours:g}h" if abs(hours - round(hours)) < 1e-9 else f"{hours:.2f}h"
    return {"bars_year": bars_year, "h": h, "h5": h5,
            "bar_hours": round(hours, 4), "freq": label}


def apply_env(panel_path: str | Path, verbose: bool = True) -> dict:
    """推断并写入 `ADATA_RESEARCH_*` 环境变量；必须在 `import eval_core` 之前调用。

    `ADATA_RESEARCH_FREQ_AUTO=0` ⇒ 完全跳过（保留手设口，回退历史行为）。
    """
    if os.environ.get(ENV_AUTO, "1").strip() in ("0", "false", "False", "no"):
        if verbose:
            print(f"⚠️ {ENV_AUTO}=0 ⇒ 跳过频率自适应，沿用现有环境变量 "
                  f"BARS_YEAR={os.environ.get(ENV_BARS_YEAR, '365(默认)')} "
                  f"H={os.environ.get(ENV_H, '1(默认)')} H5={os.environ.get(ENV_H5, '5(默认)')}")
        return {"skipped": True}
    info = infer(panel_path)
    os.environ[ENV_BARS_YEAR] = str(info["bars_year"])
    os.environ[ENV_H] = str(info["h"])
    os.environ[ENV_H5] = str(info["h5"])
    if verbose:
        print(f"⊙ 频率自适应：面板间隔 {info['bar_hours']:g}h ⇒ freq={info['freq']} "
              f"BARS_YEAR={info['bars_year']} H_MAIN={info['h']} H_ALT={info['h5']}")
    return info


if __name__ == "__main__":  # 自检/排障：python freq_adapt.py <panel.parquet>
    p = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if p is None:
        print("用法：python freq_adapt.py <panel.parquet>")
        sys.exit(2)
    if not p.exists():
        print(f"面板不存在：{p}")
        sys.exit(2)
    info = infer(p)
    print(f"面板 {p.name}: 间隔 {info['bar_hours']:g}h freq={info['freq']} "
          f"⇒ BARS_YEAR={info['bars_year']} H_MAIN={info['h']} H_ALT={info['h5']}")
    # 自证一下：日频必须落回历史默认，否则逻辑已坏
    if info["freq"] == "1d" and info["bars_year"] != 365:
        print("✗ 日频未落回 365 ⇒ 推断逻辑坏了")
        sys.exit(1)
    sys.exit(0)
