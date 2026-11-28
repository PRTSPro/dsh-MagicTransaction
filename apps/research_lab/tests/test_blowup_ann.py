# -*- coding: utf-8 -*-
r"""爆仓 NaN 年化（DEF-20261128-03）回归 —— 2026-11-28。

被钉的是**读数语义**，不是某个因子的成绩：
  B1 合成面板造一个**必然爆仓的空头**（权重 −0.5，标的单根 bar 涨 5 倍 ⇒ 净收益 −200%）
     ⇒ `blowup=True`、`blowup_bar` 为正整数、`net_ann`/`gate_ann`/`excess_ann`/`alpha_ann`
     一律 `None`（不是 NaN、不编 0）；
  B2 同一份面板经 `scorecard.evaluate`（template="short"）⇒ `gates['ann'] is False`、
     `gates['blowup'] is True`、`gaps` 的 ann 项 `reason` 含「爆仓」、`score is None`；
  B3 正常面板 ⇒ `blowup=False`、`blowup_bar is None`、`net_ann` 有限（没误伤）；
  B4 **逐位不变**：用 `git show HEAD:apps/research_lab/eval_core.py` 载入改动前的模块，
     同一面板 × 三条路径（纯多内联 / 多空 / leg_frac）所有同名数值键 `max|Δ| = 0.0`；
  B5 四个年化键（net/gate/excess/alpha）在爆仓样本里**没有 NaN**（None 或有限值）；
  B6 旧的 `rounds.jsonl`（含 `NaN` 的行）`json.loads` 仍能解析（历史数据可读）。

跑法：`E:\A-data\.venv\Scripts\python.exe apps\research_lab\tests\test_blowup_ann.py`
"""
from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]                    # apps/research_lab
REPO = Path(__file__).resolve().parents[3]                    # E:\A-data
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

# `_rank_ic_mean` 在「横截面全并列」的 bar 上做 rank 相关会出现 0/0（numpy invalid divide）。
# 这是既有实现的性质、与本单无关；测试只关心读数语义，把这类 RuntimeWarning 静音。
warnings.filterwarnings("ignore", category=RuntimeWarning)

import eval_core as EC  # noqa: E402
import scorecard as SC  # noqa: E402

PASS = FAIL = 0
ANN4 = ("net_ann", "gate_ann", "excess_ann", "alpha_ann")


def ck(name: str, cond: bool, msg: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {msg}" if msg else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {msg}")


def flat_panel(n_inst: int = 24, n_bar: int = 288, freq: str = "1h",
               jump_at: int = 120, jump_to: float = 500.0,
               jumpers: tuple[int, ...] = (0,), drift: float = 0.0) -> pd.DataFrame:
    """合成面板：第 i 只标的每根 bar 漂移 `exp(drift×i)`，指定标的在 `jump_at` 那根跳到 `jump_to`。

    `drift=0` ⇒ 全平（只有跳涨那一根有收益）；`drift>0` ⇒ **价格与因子序号同向**，
    逐 bar RankIC 恒为 +1（唯一例外是跳涨那根），这是 B2 需要的：卡片先按 dev 段 IC
    定符号（`scorecard.ic_sign`），空头腿做空的是「因子说会跌」的一侧 —— 全平面板只有
    一个信息 bar，符号会被那一根翻转，反而空不到跳涨的标的。

    `jump_to=500` ⇒ 那根收割的收益 = 500/100−1 ≈ **+397%**（空头权重 −0.5 时即 −199%）。
    """
    t = pd.date_range("2023-01-01", periods=n_bar, freq=freq)
    syms = [f"B{i:02d}USDT" for i in range(n_inst)]
    lvl = np.exp(drift * np.outer(np.arange(n_bar, dtype=float), np.arange(n_inst, dtype=float)))
    close = pd.DataFrame(100.0 * lvl, index=t, columns=syms)
    for j in jumpers:
        close.iloc[jump_at:, j] = jump_to
    fund = pd.DataFrame(0.0, index=t, columns=syms)
    return EC._mk_panel(close, fund)


def rand_panel(n_inst: int = 24, n_bar: int = 240, seed: int = 11,
               freq: str = "1h") -> pd.DataFrame:
    """正常合成面板：随机游走 close + 稀疏资金费（不爆仓，用来验「没误伤」）。"""
    rng = np.random.default_rng(seed)
    t = pd.date_range("2022-01-01", periods=n_bar, freq=freq)
    syms = [f"C{i:02d}USDT" for i in range(n_inst)]
    close = pd.DataFrame(
        100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, (n_bar, n_inst)), axis=0)),
        index=t, columns=syms)
    fund = pd.DataFrame(rng.normal(0.0, 0.01, (n_bar, n_inst)), index=t, columns=syms)
    return EC._mk_panel(close, fund)


def score_panel(score_w: pd.DataFrame) -> pd.Series:
    return EC._to_factor(score_w)


def _head_eval_core():
    """载入 `HEAD` 版 `eval_core.py`（改动前的代码），用于逐位对拍。"""
    out = subprocess.run(
        ["git", "show", "HEAD:apps/research_lab/eval_core.py"],
        cwd=str(REPO), capture_output=True)
    if out.returncode != 0:
        raise RuntimeError(f"git show 失败 rc={out.returncode}: "
                           f"{out.stderr.decode('utf-8', 'replace')[:300]}")
    tmp = Path(tempfile.mkdtemp()) / "eval_core_head.py"
    tmp.write_bytes(out.stdout)                     # 字节落盘：源码里的中文不许二次编码
    spec = importlib.util.spec_from_file_location("eval_core_head", tmp)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _num_part(d: dict) -> dict:
    """只留标量数值键（布尔键、dict、list 跳过 —— 新模块多了两个键，用交集比）。"""
    return {k: v for k, v in d.items()
            if isinstance(v, (int, float, np.integer, np.floating))
            and not isinstance(v, bool)}


def _delta(a, b) -> float:
    fa, fb = float(a), float(b)
    if math.isnan(fa) and math.isnan(fb):
        return 0.0
    return abs(fa - fb)


def main() -> int:
    # ------------------------------------------------------------------ B1 爆仓
    panel1 = flat_panel()
    t1 = panel1.index.get_level_values("datetime")
    win1 = dict(start=str(t1.min())[:10], end=str(t1.max())[:10])
    # 空头分数：B00 最高 ⇒ 契约「越大越该做空」下 B00 被做空
    sh1 = pd.DataFrame({c: (10.0 if c == "B00USDT" else 0.0)
                        for c in panel1.index.get_level_values("instrument").unique()},
                       index=pd.date_range("2023-01-01", periods=288, freq="1h"))
    sim1 = EC.simulate_strategy(
        score_panel(sh1), panel1, top_n=0, bottom_n=1, exit_rank_short=1,
        short_factor=score_panel(sh1), **win1)
    ck("B1 空头腿单根 bar 亏损 >100% ⇒ blowup=True",
       sim1.get("blowup") is True, f"blowup={sim1.get('blowup')}")
    ck("B1b blowup_bar 是正整数（第一次权益 ≤0 的日度 bar 序号）",
       isinstance(sim1.get("blowup_bar"), int) and sim1["blowup_bar"] >= 1,
       f"blowup_bar={sim1.get('blowup_bar')}")
    ck("B1c 爆仓后年化族一律 None（不是 NaN、不编 0）",
       all(sim1.get(k) is None for k in ANN4),
       " / ".join(f"{k}={sim1.get(k)!r}" for k in ANN4))
    ck("B1d 爆仓那天净收益确实 < −100%（说明是权益归零，不是小亏）",
       sim1.get("mdd") is not None and float(sim1["mdd"]) < -1.0,
       f"mdd={sim1.get('mdd')}")

    # ------------------------------------------------------------------ B2 卡片
    # 24 只标的、因子 = 序号、价格与因子同向漂移（逐 bar IC≈+1 ⇒ sign=+1）。
    # 「纯空模板」（template="short" ⇒ top_n=0/bottom_n=BIG/leg_frac=10% 单腿 = 总敞口 1.0）：
    # sign=+1 ⇒ short_score = −因子 ⇒ 空头做空**因子最低**的 3 只（地板 3），
    # 而这 3 只正是在同一根 bar 涨到 5 倍的那 3 只 ⇒ 每只 −1/3×397% ⇒ 当日净收益 ≈ −397%。
    panel2 = flat_panel(jumpers=(0, 1, 2), drift=0.0004)
    syms2 = list(panel2.index.get_level_values("instrument").unique())
    sc2 = pd.DataFrame({c: float(i) for i, c in enumerate(syms2)},
                       index=pd.date_range("2023-01-01", periods=288, freq="1h"))
    card = SC.evaluate(score_panel(sc2), panel2, template="short", **win1)
    sim2 = card.get("sim") or {}
    ck("B2a 前提：dev 段 IC 为正 ⇒ ic_sign=+1（空头腿=因子最低侧）",
       card.get("ic_sign") == 1.0 and card.get("sign_undefined") is False
       and sim2.get("n_short_med") == 3.0,
       f"ic_sign={card.get('ic_sign')} sign_undef={card.get('sign_undefined')} "
       f"n_short_med={sim2.get('n_short_med')}")
    ck("B2 卡片（template=short）在爆仓面板上 blowup=True",
       sim2.get("blowup") is True, f"blowup={sim2.get('blowup')} net_ann={sim2.get('net_ann')!r}")
    ck("B2b 爆仓 ⇒ 年化闸判不过，且 gates 带 blowup 信息键",
       card["gates"]["ann"] is False and card["gates"].get("blowup") is True,
       f"ann={card['gates'].get('ann')} blowup={card['gates'].get('blowup')}")
    gap_ann = [it for it in (card.get("gaps") or []) if it.get("gate") == "ann"]
    ck("B2c gaps 的 ann 项写明原因「爆仓」",
       len(gap_ann) == 1 and gap_ann[0].get("now") is None
       and "爆仓" in str(gap_ann[0].get("reason", "")),
       f"{gap_ann}")
    ck("B2d 闸键集合不变（只多一个信息键 blowup）",
       set(card["gates"]) == {"rank_ic", "icir", "ann", "ann_basis", "hl_fallback",
                              "degenerate", "blowup", "n_fail", "all"},
       f"{sorted(card['gates'])}")
    ck("B2e 年化缺值 ⇒ 评分 None（不编 0）", card.get("score") is None,
       f"score={card.get('score')}")

    # ------------------------------------------------------------------ B3 不误伤
    panel3 = rand_panel()
    t3 = panel3.index.get_level_values("datetime")
    win3 = dict(start=str(t3.min())[:10], end=str(t3.max())[:10])
    f3 = score_panel(pd.DataFrame(
        np.random.default_rng(5).normal(0, 1, (240, 24)),
        index=pd.date_range("2022-01-01", periods=240, freq="1h"),
        columns=list(panel3.index.get_level_values("instrument").unique())))
    sim3 = EC.simulate_strategy(f3, panel3, top_n=3, exit_rank=6, bottom_n=3,
                                exit_rank_short=6, **win3)
    ck("B3 正常面板 ⇒ blowup=False / blowup_bar=None",
       sim3.get("blowup") is False and sim3.get("blowup_bar") is None,
       f"blowup={sim3.get('blowup')} bar={sim3.get('blowup_bar')}")
    ck("B3b 正常面板 net_ann 仍是有限读数（不是被一律抹成 None）",
       isinstance(sim3.get("net_ann"), float) and math.isfinite(sim3["net_ann"]),
       f"net_ann={sim3.get('net_ann')}")

    # ------------------------------------------------------------------ B4 逐位不变
    deltas = {}
    try:
        old = _head_eval_core()
        panel4 = rand_panel(n_inst=24, n_bar=200, seed=17)
        t4 = panel4.index.get_level_values("datetime")
        win4 = dict(start=str(t4.min())[:10], end=str(t4.max())[:10])
        rng = np.random.default_rng(29)
        f4 = score_panel(pd.DataFrame(
            rng.normal(0, 1, (200, 24)),
            index=pd.date_range("2022-01-01", periods=200, freq="1h"),
            columns=list(panel4.index.get_level_values("instrument").unique())))
        cfgs = {
            "纯多内联": dict(top_n=3, exit_rank=6),
            "多空": dict(top_n=3, bottom_n=3, exit_rank=6, exit_rank_short=6),
            "leg_frac": dict(top_n=3, bottom_n=3, leg_frac=0.10, leg_min=3),
        }
        for name, kw in cfgs.items():
            new_sim = EC.simulate_strategy(f4, panel4, **win4, **kw)
            old_sim = old.simulate_strategy(f4, panel4, **win4, **kw)
            keys = set(_num_part(old_sim)) & set(_num_part(new_sim))
            mx = 0.0
            worst = ""
            for k in sorted(keys):
                d = _delta(old_sim[k], new_sim[k])
                if d > mx:
                    mx, worst = d, k
            deltas[name] = (mx, worst, len(keys))
            ck(f"B4 {name}：{len(keys)} 个同名数值键 max|Δ| = 0（逐位不变）",
               mx == 0.0, f"max|Δ|={mx!r} 最差键={worst or '—'}")
        # 四个点名键单独给数字（回传要用）
        k4 = ("net_ann", "sharpe", "mdd", "turnover_per_day")
        new_sim = EC.simulate_strategy(f4, panel4, **win4,
                                       top_n=3, bottom_n=3, exit_rank=6,
                                       exit_rank_short=6)
        old_sim = old.simulate_strategy(f4, panel4, **win4,
                                        top_n=3, bottom_n=3, exit_rank=6,
                                        exit_rank_short=6)
        d4 = {k: _delta(old_sim[k], new_sim[k]) for k in k4}
        ck("B4b net_ann/sharpe/mdd/turnover_per_day 的 max|Δ| 全为 0",
           all(v == 0.0 for v in d4.values()),
           " / ".join(f"{k}={v!r}" for k, v in d4.items()))
    except Exception as e:  # noqa: BLE001
        ck("B4 载入 HEAD 版 eval_core 并对拍", False, f"{type(e).__name__}: {e}")

    # ------------------------------------------------------------------ B5 无 NaN
    bad = []
    for tag, sim in (("爆仓(多空)", sim1), ("爆仓(卡片)", sim2), ("正常", sim3)):
        for k in ANN4:
            v = sim.get(k)
            if isinstance(v, float) and math.isnan(v):
                bad.append(f"{tag}.{k}=nan")
    ck("B5 四个年化键没有 NaN（None 或有限值）", not bad, "；".join(bad) or "全部干净")
    # 空样本路径也要同步：没爆仓可判 ⇒ blowup False / blowup_bar None，年化仍缺值
    empty_sim = EC.simulate_strategy(f3, panel3, top_n=3, exit_rank=6,
                                     start="2099-01-01", end="2099-12-31")
    ck("B5b 无样本路径：blowup=False / blowup_bar=None / net_ann=None（键已同步）",
       empty_sim.get("blowup") is False and empty_sim.get("blowup_bar") is None
       and empty_sim.get("net_ann") is None and "blowup" in EC._SIM_KEYS,
       f"blowup={empty_sim.get('blowup')} bar={empty_sim.get('blowup_bar')}")

    # ------------------------------------------------------------------ B6 历史可读
    # 路径单一来源：`scripts/v2/路径.py:ROOT`（跨盘一致性 D1 不许在消费点写死盘符）
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "v2"))
    from 路径 import ROOT                            # noqa: E402
    hist = ROOT / "工作区" / "挖掘系统优化_20261128" / "runs_daily_ls20" / "rounds.jsonl"
    if not hist.exists():
        ck("B6 旧 rounds.jsonl 含 NaN 的行仍可 json.loads", False, f"缺文件 {hist}")
    else:
        rows, n_nan, names = 0, 0, []
        for line in hist.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)                     # 含 NaN 的行必须能解析（不抛）
            rows += 1
            for f in r.get("factors") or []:
                m = f.get("metrics") or {}
                vals = [m.get("全口径年化(净)"), m.get("判据年化(扣资金费)")]
                if any(isinstance(v, float) and math.isnan(v) for v in vals):
                    n_nan += 1
                    names.append(f.get("factor"))
        ck("B6 旧 rounds.jsonl 里含 NaN 的行 json.loads 能解析（历史数据可读）",
           rows > 0 and n_nan > 0, f"{rows} 轮 / {n_nan} 条年化 NaN：{names[:4]}")
        ck("B6b 旧记录没有「爆仓」键 ⇒ _read_rounds 按 NaN 判爆仓（口径可解释）",
           all("爆仓" not in ((f.get("metrics") or {})) for r in
               [json.loads(x) for x in hist.read_text(encoding="utf-8").splitlines() if x.strip()]
               for f in (r.get("factors") or [])),
           "老记录无该键 = 预期")

    print("\n=== 对拍明细 ===")
    for name, (mx, worst, n) in deltas.items():
        print(f"  {name}: keys={n} max|Δ|={mx!r} worst={worst or '—'}")
    print(f"\nPASS={PASS} FAIL={FAIL}")
    return FAIL


if __name__ == "__main__":
    raise SystemExit(main())
