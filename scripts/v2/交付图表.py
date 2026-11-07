# -*- coding: utf-8 -*-
r"""交付图表 —— 老板要的「**总收益（金额 + 百分比）** + **月度收益热力图**」的固定出口。

## 为什么固化（不是新需求，是两次现场纠正）

老板 2026-11-05 在一个回测交付会话里连问两句（会话 `session-6b91b276-69b0-436e-8c8e-4ee7bb404892`
「crypto 策略多周期迭代与新策略探索」，2026-11-05 18:25 / 18:27）：

- 「不是，你这个总收益多少呀？也不给我看一下。」
- 「是这样，我总觉得它的交易频率太低了。你再给我出一张图，把它的收益热力图给我一份，以月为单位。」

当时的图是**现场手写脚本**出的（`工作区\crypto_bear_rally_fade_迭代4_参数标定_20261105\_heatmap.py`，
成品 `月度收益热力图_20261105.png`，2156×1606）。手写 = 每次版式/口径都可能变、不可复现；
本脚本把那一版**老板看过并接受的版式**固化下来（三联：月收益热力 / 逐月开仓笔数 / 各月合计开仓），
并把「总收益」算成**金额 + 百分比两个数一起给**。

口径正本 = `.agents\docs\回测产物规范.md` ★「交付读数必含总收益 + 月度热力图」一节；
工具判据 = `scripts\v2\质检\交付口径体检.py`（缺总收益 / 缺热力图 ⇒ 红）。

## 口径（不许在这里发明新口径）

| 读数 | 算法 | 备注 |
|:--|:--|:--|
| **总收益（交付口径）** | `metrics.json.window_perf.total_return`，金额 = `run.json.capital × 该比例` | 与 `strategy verdict` 的 `perf_window` **同一个数**；锚 = **区间首日**（剔首日收益） |
| 总收益（曲线口径，对照） | `equity_curve.csv` 末值 ÷ 本金 − 1 | 含首日收益；与交付口径的差 = 首日收益量级，**只作对照** |
| 月度收益 | 当月**末**权益 ÷ 上月**末**权益 − 1；**首月分母 = 本金** | 与 11-05 老板认可的图逐格一致 |
| 开仓笔数 | `trades.json`：有 `action` ⇒ `action=="open"`（加密/期货）；无 `action` ⇒ `side=="buy"`（A 股） | 期货的 `add`（加仓）**不计入开仓笔数**，另在文本里单列 |
| 交易频率 | 开仓笔数 / 有交易月数 / 0 开仓月数 / 每笔平均 | 老板原话「交易频率太低」⇒ 频率必须同屏给数，不能只给图 |

## 用法

    :: 交付（最常用）：PNG 落工作区任务目录，并把「总收益 + 热力图」块追加进交付读数 md
    %PY% scripts\v2\交付图表.py --run <run目录> --out 工作区\<任务>_<YYYYMMDD>\月度收益热力图.png ^
         --append-md 工作区\<任务>_<YYYYMMDD>\交付读数.md

    :: 只出图（PNG 缺省落 run 目录）
    %PY% scripts\v2\交付图表.py --run <run目录>

    :: 机器接口 / 判据自检
    %PY% scripts\v2\交付图表.py --run <run目录> --json
    %PY% scripts\v2\交付图表.py --self-test

退出码（CLI 接口规范 §2）：0 成功 / 1 业务失败（run 目录缺件、产物读不出来）/ 2 bad_args。

## 边界

- **只读** run 产物（`equity_curve.csv` / `metrics.json` / `run.json` / `trades.json`）+ 写 PNG/CSV/md；
  不碰数据层、不碰生产台账、不重跑回测。
- 绘图失败**不静默**：`--json` 的 `data` 里 `png=None` 且 `notes` 写明原因（与「交付必含图」冲突时必须判红，
  见 `质检\交付口径体检.py`）。
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[union-attr]
    except Exception:                                        # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))              # scripts\v2 → _cli
sys.path.insert(0, str(Path(__file__).resolve().parent / "质检"))     # → _common
from _cli import guard_argv                                          # noqa: E402
from _common import emit_verdict                                     # noqa: E402

# 🔴 三层根**单一来源** = `scripts\v2\路径.py`（门禁「跨盘一致性」D1：除 `路径.py` 外不得新增硬编码根）。
#    本模块**不需要**仓根常量：所有输入/输出路径都由 `--run/--out/--csv/--append-md` 给出，
#    `--append-md` 的相对路径按调用方 cwd 解析。这里原先有一行**从未被使用**的
#    `ROOT = Path(r"E:\A-data")`（2026-11-06 由本域 D1 判红后删除）—— 别再加回来：
#    真需要仓根时写 `from 路径 import ROOT`。
_KNOWN_FLAGS = ("--run", "--out", "--csv", "--title", "--append-md", "--json", "--self-test")
_VALUE_FLAGS = ("--run", "--out", "--csv", "--title", "--append-md")
_MD_BEGIN = "<!-- 交付图表:begin（由 scripts\\v2\\交付图表.py 生成，重跑会替换本块） -->"
_MD_END = "<!-- 交付图表:end -->"


# ─────────────────────────────── 读数 ───────────────────────────────
def _load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:                                        # noqa: BLE001
        return {}


def _norm_date(s: str) -> str | None:
    """日期 → `YYYY-MM-DD`。**兼容两种族**：`2025-02-07`（A 股/加密）与 `20250207`（期货 run 实测）。

    🔴 2026-11-06 实测踩到：期货 run 的 `equity_curve.csv` 是 **`20250102`** 这种无分隔写法，
    旧代码 `d[:7]` 取到 `2025010` ⇒ 每月都成了"独立月份"（80 个月）、`imshow` 越界 index 19。
    派生自检（`--self-test` 里的 `YYYYMMDD` 用例）能变红。
    """
    t = str(s or "").strip()
    m = re.match(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})", t)          # 2025-02-07 / 2025/2/7 / …T00:00
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.match(r"(\d{4})(\d{2})(\d{2})", t)                     # 20250207
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def _ym(s: str) -> str | None:
    """任意日期串 → `YYYY-MM`（口径同上，只到月）。"""
    d = _norm_date(s)
    return d[:7] if d else None


def read_equity(run: Path) -> list[tuple[str, float]]:
    """`equity_curve.csv`（date,equity）→ [(YYYY-MM-DD, equity)]，日期归一、按日期升序。"""
    p = run / "equity_curve.csv"
    if not p.is_file():
        raise FileNotFoundError(f"缺 equity_curve.csv：{p}")
    out: list[tuple[str, float]] = []
    with open(p, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            d = _norm_date(row.get("date") or "")
            if not d:
                continue
            out.append((d, float(row["equity"])))
    if not out:
        raise ValueError(f"equity_curve.csv 空或日期列无法解析：{p}")
    out.sort(key=lambda x: x[0])
    return out


def monthly_returns(eq: list[tuple[str, float]], capital: float) -> dict[str, float]:
    """月末权益 ÷ 上月末权益 − 1；**首个有数据的月**分母 = 本金。"""
    last_of_month: dict[str, float] = {}
    for d, v in eq:                                          # eq 已升序 ⇒ 后写覆盖 = 月末
        last_of_month[d[:7]] = v
    out: dict[str, float] = {}
    prev = capital
    for ym in sorted(last_of_month):
        out[ym] = last_of_month[ym] / prev - 1.0 if prev else float("nan")
        prev = last_of_month[ym]
    return out


def _is_open(t: dict) -> bool:
    """一笔成交是不是「开」：action 优先（加密/期货），无 action 时 A 股按 side==buy。"""
    a = str(t.get("action") or "").strip().lower()
    if a:
        return a == "open"
    return str(t.get("side") or "").strip().lower() == "buy"


def read_trades(run: Path) -> dict | None:
    """trades.json → 逐月开/平笔数；文件缺失或为空 ⇒ None（图的第三联降级掉）。"""
    p = run / "trades.json"
    if not p.is_file():
        return None
    try:
        with open(p, encoding="utf-8") as f:
            tr = json.load(f)
    except Exception:                                        # noqa: BLE001
        return None
    if not isinstance(tr, list) or not tr:
        return None
    opens: dict[str, int] = {}
    closes: dict[str, int] = {}
    adds = 0
    for t in tr:
        if not isinstance(t, dict):
            continue
        tm = _ym(t.get("time") or t.get("date") or t.get("trading_day") or "")
        if not tm:
            continue
        act = str(t.get("action") or "").strip().lower()
        # 🔴 `add`（加仓）**既不是开仓也不是平仓** —— 2026-11-06 自检抓到过：把它算进平仓
        #    会让"逐月开仓笔数"图的空转月判定错位（期货 add 落在开仓月却记成平仓）。
        if act == "add":
            adds += 1
            continue
        if act and act != "close" and act != "open":
            continue                                          # 其它中间动作（如 reduce）不计数
        if _is_open(t):
            opens[tm] = opens.get(tm, 0) + 1
        else:
            closes[tm] = closes.get(tm, 0) + 1
    return {"opens": opens, "closes": closes, "adds": adds, "n": len(tr)}


def totals(run: Path, eq: list[tuple[str, float]], m: dict) -> dict:
    """总收益两个口径（交付口径 + 曲线口径），金额与百分比都给。"""
    rj = _load_json(run / "run.json")
    capital = float(rj.get("capital") or m.get("run", {}).get("capital") or eq[0][1] or 0.0)
    wp = (m.get("window_perf") or {})
    tr_win = wp.get("total_return")
    curve_pct = (eq[-1][1] / capital - 1.0) if capital else float("nan")
    out = {
        "capital": capital,
        "equity_last": eq[-1][1],
        "curve_pct": curve_pct,
        "curve_amount": eq[-1][1] - capital,
        "win_pct": (float(tr_win) if tr_win is not None else None),
        "win_amount": (float(tr_win) * capital if tr_win is not None else None),
        "basis": ("window_perf" if tr_win is not None else "equity_curve"),
        "pct": (float(tr_win) if tr_win is not None else curve_pct),
        "amount": (float(tr_win) * capital if tr_win is not None else eq[-1][1] - capital),
    }
    out["gap_pp"] = ((out["pct"] - curve_pct) * 100.0
                     if tr_win is not None else 0.0)
    return out


# ─────────────────────────────── 出图 ───────────────────────────────
def render_png(eq, mret: dict, trades: dict | None, out: Path, title: str) -> dict:
    """三联热力图（版式沿用 2026-11-05 老板看过的那一版）：月收益 / 逐月开仓 / 各月合计。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.patches import Rectangle

    font = "Microsoft YaHei"
    plt.rcParams["font.sans-serif"] = [font, "SimHei", "sans-serif"]
    plt.rcParams["axes.unicode_minus"] = False

    years = sorted({int(k[:4]) for k in mret})
    if not years:
        raise ValueError("月度收益为空，无法出图")
    yi = {y: i for i, y in enumerate(years)}
    R = np.full((len(years), 12), np.nan)
    O = np.full((len(years), 12), np.nan)
    C = np.full((len(years), 12), np.nan)
    for ym, v in mret.items():
        R[yi[int(ym[:4])], int(ym[5:7]) - 1] = v * 100.0
    have_tr = trades is not None
    if have_tr:
        for ym, n in trades["opens"].items():
            if int(ym[:4]) in yi:
                O[yi[int(ym[:4])], int(ym[5:7]) - 1] = n
        for ym, n in trades["closes"].items():
            if int(ym[:4]) in yi:
                C[yi[int(ym[:4])], int(ym[5:7]) - 1] = n
    else:
        O = C = np.zeros_like(R)                             # 无 trades ⇒ 全 0（下面不上色）

    heights = [4.6, 4.6, 2.0] if have_tr else [6.0]
    fig = plt.figure(figsize=(13.5, 10.2 if have_tr else 6.2))
    gs = fig.add_gridspec(len(heights), 1, height_ratios=heights, hspace=0.34)
    axR = fig.add_subplot(gs[0])
    months = [f"{m}月" for m in range(1, 13)]
    ylabels = [str(y) for y in years]

    # ① 月收益热力（红=正 绿=负，中文习惯）
    cmapR = plt.get_cmap("RdYlGn_r").copy(); cmapR.set_bad("white")
    vmax = float(np.nanmax(np.abs(R))) or 1.0
    im = axR.imshow(np.ma.masked_invalid(R), cmap=cmapR, vmin=-vmax, vmax=vmax, aspect="auto")
    for i in range(len(years)):
        for j in range(12):
            v = R[i, j]
            if np.isnan(v):
                axR.text(j, i, "—", ha="center", va="center", color="#999999", fontsize=10)
                continue
            if have_tr:
                idle = (O[i, j] == 0 and C[i, j] == 0)
                only_close = (O[i, j] == 0 and C[i, j] > 0)
            else:
                idle = only_close = False
            if idle:
                axR.add_patch(Rectangle((j - 0.5, i - 0.5), 1, 1, fill=True, facecolor="#d9d9d9",
                                        hatch="///", edgecolor="#7f7f7f", linewidth=0.0))
                axR.text(j, i, f"{v:+.1f}%\n空转", ha="center", va="center",
                         color="#4d4d4d", fontsize=9)
            elif only_close:
                axR.text(j, i, f"{v:+.1f}%\n(0开/{int(C[i, j])}平)", ha="center", va="center",
                         color="#7a4d00", fontsize=8.5)
            else:
                axR.text(j, i, f"{v:+.1f}%", ha="center", va="center", color="black", fontsize=10)
    axR.set_yticks(range(len(years))); axR.set_yticklabels(ylabels, fontsize=11)
    axR.set_xticks(range(12)); axR.tick_params(axis="x", labelbottom=False)
    axR.set_title("月度收益热力图（行=年，列=月；红=正、绿=负；灰斜纹=当月无任何交易；橙字=只平不开）"
                  + (f"  —  {title}" if title else ""), fontsize=13, pad=10)
    cb = fig.colorbar(im, ax=axR, fraction=0.025, pad=0.01); cb.set_label("月收益 %", fontsize=10)
    axR.set_xticks(np.arange(-.5, 12, 1), minor=True)
    axR.set_yticks(np.arange(-.5, len(years), 1), minor=True)
    axR.grid(which="minor", color="white", linewidth=1.6); axR.tick_params(which="minor", length=0)

    if have_tr:
        # ② 逐月开仓笔数
        axO = fig.add_subplot(gs[1], sharex=axR)
        axB = fig.add_subplot(gs[2], sharex=axR)
        cmapO = plt.get_cmap("Blues").copy(); cmapO.set_bad("white")
        vmaxO = float(np.nanmax(O)) or 1.0
        im2 = axO.imshow(np.ma.masked_invalid(O), cmap=cmapO, vmin=0, vmax=vmaxO, aspect="auto")
        for i in range(len(years)):
            for j in range(12):
                v = O[i, j]
                if np.isnan(v):
                    axO.text(j, i, "—", ha="center", va="center", color="#999999", fontsize=10)
                    continue
                if v == 0:
                    axO.add_patch(Rectangle((j - 0.5, i - 0.5), 1, 1, fill=True, facecolor="#d9d9d9",
                                            hatch="///", edgecolor="#7f7f7f", linewidth=0.0))
                    axO.text(j, i, "0", ha="center", va="center", color="#4d4d4d", fontsize=9)
                else:
                    axO.text(j, i, f"{int(v)}", ha="center", va="center",
                             color="white" if v > vmaxO * 0.55 else "black", fontsize=10)
        axO.set_yticks(range(len(years))); axO.set_yticklabels(ylabels, fontsize=11)
        axO.set_xticks(range(12)); axO.tick_params(axis="x", labelbottom=False)
        axO.set_title("逐月开仓笔数（与上图共享月份轴）", fontsize=12, pad=8)
        cb2 = fig.colorbar(im2, ax=axO, fraction=0.025, pad=0.01); cb2.set_label("开仓笔数", fontsize=10)
        axO.set_xticks(np.arange(-.5, 12, 1), minor=True)
        axO.set_yticks(np.arange(-.5, len(years), 1), minor=True)
        axO.grid(which="minor", color="white", linewidth=1.6); axO.tick_params(which="minor", length=0)

        # ③ 各月合计开仓（跨年合并）
        tot = np.nansum(np.where(np.isnan(O), 0, O), axis=0)
        cols = ["#bdbdbd" if t == 0 else "#2c7fb8" for t in tot]
        axB.bar(range(12), tot, color=cols, edgecolor="white")
        for j, t in enumerate(tot):
            axB.text(j, t + 0.6, f"{int(t)}", ha="center", va="bottom", fontsize=9, color="#333333")
        axB.set_xticks(range(12)); axB.set_xticklabels(months, fontsize=11)
        axB.set_ylabel("开仓笔数", fontsize=10)
        axB.set_title(f"各月合计开仓笔数（{years[0]}~{years[-1]} 合并；柱上数字 = 合计）",
                      fontsize=12, pad=8)
        axB.grid(axis="y", color="#e5e5e5", linewidth=0.8); axB.set_axisbelow(True)
        axB.set_xlim(-0.5, 11.5)

    fig.text(0.01, 0.005,
             f"数据：{title or ''}；月收益 = 月末权益/上月末权益-1，首月分母 = 本金；"
             f"无交易月不省略（灰斜纹）。字体：{font}。", fontsize=8.5, color="#666666")
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=170, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return {"path": str(out), "bytes": out.stat().st_size,
            "years": [years[0], years[-1]], "panels": (3 if have_tr else 1)}


def write_csv(rows: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["年", "月", "收益率pct", "开仓笔数", "平仓笔数"])
        w.writeheader()
        w.writerows(rows)


# ─────────────────────────────── 交付块（md） ───────────────────────────────
def money(x: float) -> str:
    return f"{x:+,.2f}"


def md_block(t: dict, freq: dict, png: Path | None, run: Path, rng: tuple[str, str]) -> str:
    L = [_MD_BEGIN, "", "### 交付读数（机器人判据：缺本块 ⇒ `质检\\交付口径体检.py` 判红）", ""]
    L.append(f"- **总收益：{t['pct'] * 100:+.2f}%　{money(t['amount'])} 元**"
             f"（本金 {t['capital']:,.0f} 元，口径 = `window_perf`，锚 = 区间首日、剔首日收益）")
    L.append(f"- 对照（曲线口径：末值÷本金−1，含首日）：{t['curve_pct'] * 100:+.2f}%　"
             f"{money(t['curve_amount'])} 元"
             + (f"；与交付口径差 {t['gap_pp']:+.2f}pp（= 首日收益量级）"
                if t["basis"] == "window_perf" else ""))
    if png is not None:
        L.append(f"- **月度收益热力图**：`{png}`（{rng[0]}~{rng[1]}，"
                 f"{len(freq['months'])} 个月；三联：月收益 / 逐月开仓 / 各月合计）")
    else:
        L.append("- **月度收益热力图**：**未生成**（绘图失败，见运行输出）⇒ 本交付不完整")
    L.append(f"- 交易频率：开仓 **{freq['n_open']}** 笔 / 平仓 {freq['n_close']} 笔；"
             f"有交易月 {freq['n_active']}/{freq['n_months']}"
             f"（{(freq['n_active'] / freq['n_months'] * 100 if freq['n_months'] else 0):.0f}%）；"
             f"月均开仓 {freq['open_per_month']:.1f} 笔；0 开仓月 {freq['n_zero']} 个")
    L.append(f"- 数据源：`{run}`")
    L += ["", _MD_END]
    return "\n".join(L) + "\n"


def append_md(md_path: Path, block: str) -> str:
    """把交付块写进 md：有标记块就**替换**（重跑幂等），没有就追加到末尾。"""
    md_path.parent.mkdir(parents=True, exist_ok=True)
    old = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    if _MD_BEGIN in old and _MD_END in old:
        head = old.split(_MD_BEGIN, 1)[0]
        tail = old.split(_MD_END, 1)[1]
        new = head + block + tail
        how = "替换"
    else:
        new = (old.rstrip("\n") + "\n\n" if old.strip() else "") + block
        how = "追加"
    md_path.write_text(new, encoding="utf-8")
    return how


# ─────────────────────────────── 主流程 ───────────────────────────────
def build(run: Path, out_png: Path | None, csv_path: Path | None,
          title: str = "") -> dict:
    eq = read_equity(run)
    m = _load_json(run / "metrics.json")
    rj = _load_json(run / "run.json")
    t = totals(run, eq, m)
    mret = monthly_returns(eq, t["capital"])
    trades = read_trades(run)
    name = (m.get("strategy_name") or m.get("strategy_stem")
            or Path(str(rj.get("strategy") or "")).stem or run.name)
    rng = (eq[0][0], eq[-1][0])

    opens = (trades or {}).get("opens", {})
    closes = (trades or {}).get("closes", {})
    n_open = sum(opens.values())
    n_close = sum(closes.values())
    months = sorted(mret)
    n_months = len(months)
    active = [k for k in months if opens.get(k, 0) > 0 or closes.get(k, 0) > 0]
    freq = {"n_open": n_open, "n_close": n_close, "n_months": n_months,
            "n_active": len(active), "n_zero": sum(1 for k in months if opens.get(k, 0) == 0),
            "open_per_month": (n_open / n_months if n_months else 0.0),
            "months": months,
            "adds": (trades or {}).get("adds", 0),
            "has_trades": trades is not None}

    png_info = None
    png = out_png
    if png is None:
        png = run / "月度收益热力图.png"
    try:
        png_info = render_png(eq, mret, trades, png, title or str(name))
    except Exception as e:                                   # noqa: BLE001
        png_info = {"error": f"{type(e).__name__}: {e}", "path": None}

    rows = []
    for ym in months:
        rows.append({"年": int(ym[:4]), "月": int(ym[5:7]),
                     "收益率pct": round(mret[ym] * 100.0, 3),
                     "开仓笔数": opens.get(ym, ""), "平仓笔数": closes.get(ym, "")})
    csv_out = csv_path
    if csv_out is None:
        csv_out = png.parent / "_月度明细.csv"
    try:
        write_csv(rows, csv_out)
        csv_info = str(csv_out)
    except Exception:                                        # noqa: BLE001
        csv_info = None

    # 复利交叉校验：Π(1+月收益) 应 == 曲线口径总收益
    comp = 1.0
    for v in mret.values():
        comp *= (1.0 + v)
    return {"run": str(run), "strategy": str(name), "range": list(rng),
            "totals": t, "freq": freq, "monthly": mret, "png": png_info,
            "csv": csv_info, "compound_check": {"curve_pct": t["curve_pct"],
                                                "compound_pct": comp - 1.0,
                                                "abs_diff": abs(comp - 1.0 - t["curve_pct"])}}


def _print_report(r: dict) -> None:
    t, f, png = r["totals"], r["freq"], r["png"]
    print(f"【交付图表】{r['strategy']}")
    print(f"  run ：{r['run']}")
    print(f"  区间：{r['range'][0]} ~ {r['range'][1]}（{f['n_months']} 个月）")
    print("  ── 总收益（交付必给）──")
    print(f"  交付口径 window_perf（锚=首日、剔首日）：{t['pct'] * 100:+.2f}%   "
          f"{money(t['amount'])} 元（本金 {t['capital']:,.0f} 元）")
    print(f"  对照 曲线口径（末值÷本金−1、含首日） ：{t['curve_pct'] * 100:+.2f}%   "
          f"{money(t['curve_amount'])} 元"
          + (f"（与上差 {t['gap_pp']:+.2f}pp）" if t["basis"] == "window_perf" else ""))
    print("  ── 月度收益热力图 ──")
    if png and png.get("path"):
        print(f"  PNG：{png['path']}（{png['bytes'] / 1024:.1f} KB，{png['panels']} 联）")
    else:
        print(f"  ✗ 出图失败：{(png or {}).get('error')}")
    if r["csv"]:
        print(f"  月度明细 CSV：{r['csv']}")
    print("  ── 交易频率（老板关心「太低」）──")
    if f["has_trades"]:
        print(f"  开仓 {f['n_open']} 笔 / 平仓 {f['n_close']} 笔"
              + (f" / 加仓 {f['adds']} 笔" if f["adds"] else "")
              + f"；有交易月 {f['n_active']}/{f['n_months']}"
              f"（{(f['n_active'] / f['n_months'] * 100 if f['n_months'] else 0):.0f}%）；"
              f"月均开仓 {f['open_per_month']:.1f} 笔；0 开仓月 {f['n_zero']} 个")
    else:
        print("  无 trades.json ⇒ 只出月收益热力（第三联降级；这不是完整交付）")
    print(f"  复利校验：Π(1+月收益)={r['compound_check']['compound_pct'] * 100:+.4f}% vs "
          f"曲线口径 {r['compound_check']['curve_pct'] * 100:+.4f}%"
          f"（|差| {r['compound_check']['abs_diff']:.2e}）")


# ─────────────────────────────── 判据自检 ───────────────────────────────
def self_test() -> tuple[bool, list[str]]:
    """合成样本对拍：月度收益/总收益/笔数/出图 四件事都要与手算一致（能变红）。"""
    import tempfile
    errs: list[str] = []

    def chk(ok: bool, msg: str) -> None:
        if not ok:
            errs.append(msg)

    with tempfile.TemporaryDirectory() as td:
        run = Path(td) / "run"
        run.mkdir()
        # 合成：2024-01-01 起 14 个月，每月末权益 = 给定值；本金 100,000
        cap = 100000.0
        ends = {"2024-01": 110000.0, "2024-02": 99000.0, "2024-03": 99000.0,
                "2024-04": 108900.0, "2024-05": 120000.0, "2024-06": 120000.0,
                "2024-07": 126000.0, "2024-08": 119700.0, "2024-09": 130000.0,
                "2024-10": 130000.0, "2024-11": 143000.0, "2024-12": 143000.0,
                "2025-01": 150000.0, "2025-02": 157500.0}
        lines = ["date,equity"]
        for ym in sorted(ends):
            lines.append(f"{ym}-01,{ends[ym] / 2:.2f}")        # 月中随便一个点（必须被月覆盖）
            lines.append(f"{ym}-28,{ends[ym]:.2f}")
        (run / "equity_curve.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (run / "run.json").write_text(json.dumps({"capital": cap, "strategy": "selftest.py"}),
                                      encoding="utf-8")
        (run / "metrics.json").write_text(json.dumps({
            "strategy_name": "selftest", "run": {"capital": cap},
            "window_perf": {"total_return": 0.575, "annual_days": 244}}, ensure_ascii=False),
            encoding="utf-8")
        (run / "trades.json").write_text(json.dumps([
            {"action": "open", "time": "2024-01-05 00:00:00", "side": "sell"},
            {"action": "open", "time": "2024-01-06 00:00:00", "side": "sell"},
            {"action": "close", "time": "2024-02-01 00:00:00", "side": "buy"},
            {"action": "open", "time": "2024-03-01 00:00:00", "side": "sell"},
            {"action": "add", "time": "2024-03-02 00:00:00", "side": "sell"},
        ]), encoding="utf-8")

        eq = read_equity(run)
        m = _load_json(run / "metrics.json")
        t = totals(run, eq, m)
        mret = monthly_returns(eq, t["capital"])
        tr = read_trades(run)
        out = Path(td) / "h.png"
        png = render_png(eq, mret, tr, out, "selftest")

        # ① 总收益：交付口径取 window_perf；金额 = 本金 × 比例
        chk(abs(t["pct"] - 0.575) < 1e-12, f"总收益比例应取 window_perf 0.575，实得 {t['pct']}")
        chk(abs(t["amount"] - 57500.0) < 1e-9, f"总收益金额应为 57,500，实得 {t['amount']}")
        # ② 曲线口径：末值÷本金−1
        chk(abs(t["curve_pct"] - (157500.0 / cap - 1.0)) < 1e-12,
            f"曲线口径应为 +57.5%，实得 {t['curve_pct']}")
        # ③ 月度收益：首月分母 = 本金；此后用上月末
        chk(abs(mret["2024-01"] - (110000.0 / cap - 1.0)) < 1e-12, "2024-01 月收益错")
        chk(abs(mret["2024-02"] - (99000.0 / 110000.0 - 1.0)) < 1e-12, "2024-02 月收益错")
        chk(abs(mret["2025-02"] - (157500.0 / 150000.0 - 1.0)) < 1e-12, "2025-02 月收益错")
        # ④ 复利：Π(1+m) == 末值/本金
        comp = 1.0
        for v in mret.values():
            comp *= (1 + v)
        chk(abs(comp - 1.0 - t["curve_pct"]) < 1e-12, "月度复利应等于曲线口径总收益")
        # ⑤ 笔数：open 计开仓、add 不计开仓（单列）、close 计平仓
        chk(tr["opens"] == {"2024-01": 2, "2024-03": 1}, f"开仓笔数错：{tr['opens']}")
        chk(tr["closes"] == {"2024-02": 1}, f"平仓笔数错：{tr['closes']}")
        chk(tr["adds"] == 1, f"加仓应单列 1 笔，实得 {tr['adds']}")
        # ⑥ 出图真的落盘
        chk(png["bytes"] > 20000, f"PNG 应 >20KB，实得 {png.get('bytes')}")
        # ⑦ 无 trades 时降级成单联（不抛异常）
        try:
            p2 = render_png(eq, mret, None, Path(td) / "h2.png", "selftest-notrades")
            chk(p2["panels"] == 1, "无 trades 应降级为单联图")
        except Exception as e:                               # noqa: BLE001
            errs.append(f"无 trades 时不应崩：{type(e).__name__}: {e}")

        # ⑧ 🔴 日期族 `YYYYMMDD`（期货 run 实测格式）：月份必须正确、图必须能出
        #    —— 这条是 2026-11-06 真 bug 的回归（旧代码 d[:7] ⇒ 80 个假月份 + imshow 越界）。
        run2 = Path(td) / "run_nodash"
        run2.mkdir()
        lines2 = ["date,equity"]
        for ym in sorted(ends):
            lines2.append(f"{ym.replace('-', '')}28,{ends[ym]:.2f}")
        (run2 / "equity_curve.csv").write_text("\n".join(lines2) + "\n", encoding="utf-8")
        (run2 / "run.json").write_text(json.dumps({"capital": cap}), encoding="utf-8")
        (run2 / "trades.json").write_text(json.dumps([
            {"action": "open", "time": "20240105 04:00:00", "side": "sell"},
            {"action": "close", "time": "20240201 04:00:00", "side": "buy"},
        ]), encoding="utf-8")
        eq2 = read_equity(run2)
        chk(eq2[0][0] == "2024-01-28", f"YYYYMMDD 应归一成 2024-01-28，实得 {eq2[0][0]}")
        mret2 = monthly_returns(eq2, cap)
        chk(len(mret2) == 14, f"YYYYMMDD 口径下应得 14 个月，实得 {len(mret2)}：{sorted(mret2)[:3]}")
        tr2 = read_trades(run2)
        chk(tr2["opens"] == {"2024-01": 1}, f"YYYYMMDD trades 开仓月份错：{tr2['opens']}")
        try:
            p3 = render_png(eq2, mret2, tr2, Path(td) / "h3.png", "selftest-nodash")
            chk(p3["bytes"] > 20000, "YYYYMMDD 口径下图应能出（>20KB）")
        except Exception as e:                               # noqa: BLE001
            errs.append(f"YYYYMMDD 日期族不应崩（旧 bug 复活）：{type(e).__name__}: {e}")
    return (not errs), errs


def main(argv: list) -> int:
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS, command="交付图表",
               allow_positional=False,
               examples=("交付图表.py --run <run目录> --out 工作区\\X\\月度收益热力图.png",
                         "交付图表.py --run <run目录> --self-test"),
               flag_help={"--run": "回测 run 目录（九件套）",
                          "--out": "PNG 输出路径（缺省 <run>\\月度收益热力图.png）",
                          "--csv": "月度明细 CSV 路径（缺省与 PNG 同目录 _月度明细.csv）",
                          "--title": "图标题后缀（缺省策略名）",
                          "--append-md": "把「总收益 + 热力图」块写进该 md（有标记则替换，幂等）",
                          "--json": "机器接口 envelope schema=1",
                          "--self-test": "只跑判据自检（合成样本对拍）"})
    as_json = "--json" in argv

    def _val(flag: str) -> str | None:
        if flag in argv:
            i = argv.index(flag)
            return argv[i + 1] if i + 1 < len(argv) else None
        return None

    if "--self-test" in argv:
        ok, errs = self_test()
        for e in errs:
            print(f"  ✗ {e}")
        print("判据自检：" + ("PASS" if ok else "FAIL"))
        if as_json:
            emit_verdict("交付图表", "PASS" if ok else "FAIL", errs, extra={"mode": "self-test"})
        return 0 if ok else 1

    run_s = _val("--run")
    if not run_s:
        print("bad_args: 缺 --run <run目录>（--help 看用法）")
        return 2
    run = Path(run_s)
    if not run.is_dir():
        print(f"bad_args: --run 不是目录：{run}")
        return 2
    out_png = Path(_val("--out")) if _val("--out") else None
    csv_out = Path(_val("--csv")) if _val("--csv") else None
    title = _val("--title") or ""

    try:
        r = build(run, out_png, csv_out, title)
    except FileNotFoundError as e:
        print(f"rejected: {e}")
        if as_json:
            emit_verdict("交付图表", "FAIL", [str(e)])
        return 1
    except Exception as e:                                   # noqa: BLE001
        print(f"rejected: 读取 run 产物失败 {type(e).__name__}: {e}")
        if as_json:
            emit_verdict("交付图表", "FAIL", [f"{type(e).__name__}: {e}"])
        return 1

    _print_report(r)
    png = r["png"] or {}
    block = md_block(r["totals"], r["freq"],
                     Path(png["path"]) if png.get("path") else None,
                     run, tuple(r["range"]))
    md_path = _val("--append-md")
    how = None
    if md_path:
        how = append_md(Path(md_path), block)
        print(f"  交付块已{how}进：{md_path}")

    print("\n" + block)
    notes = []
    if not png.get("path"):
        notes.append(f"出图失败：{png.get('error')} ⇒ 交付缺月度热力图，不得当作完整交付")
    if not r["freq"]["has_trades"]:
        notes.append("缺 trades.json ⇒ 只出月收益热力（第三联降级），交易频率无法给")
    verdict = "FAIL" if not png.get("path") else ("WARN" if notes else "PASS")
    if as_json:
        emit_verdict("交付图表", verdict, notes,
                     extra={"data": {k: v for k, v in r.items() if k != "monthly"},
                            "md_block": block, "md_append": how})
    return 0 if verdict != "FAIL" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
