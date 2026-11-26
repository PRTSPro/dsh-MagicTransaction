"""做法 B（固定多头 + 只挖空头）接线回归（`narrow_loop.evaluate_ls`，2026-11-26）。

## 为什么需要这条回归

2026-11-26 老板令「走 B」：多头腿固定为已验证的压缩首破因子，**只挖空头腿**，
并且要用「独立空头 vs 镜像空头 vs 不做空」三组同口径对照来量空头腿的增量。
这条能力有三个容易静默走偏的地方，本文件逐个钉住：

- **T1 三组对照必须真的用同一套多头分数**：`mirror` / `no_short` 两组若各自重算多头、
  或把 `bottom_n` 传错，读数会与独立实现不一致 —— 用 `eval_core` 直接算的两组做逐位对拍。
- **T2 增量必须是「独立 − 镜像」**：`空头腿超额(dev)` 若写成「独立 − 0」或「组合 − 不做空」，
  报告就会把多头腿的功劳算到空头腿上（这正是要避免的自欺）。
- **T3 常数换回镜像必须判红**：空头因子与多头因子相同时增量应为 0、第 ⑥ 条闸必须红
  （能变红的证据：把 `short_factor=s_sh` 改成 `short_factor=None`，T2/T3 立刻红）。
- **T4 口径写错要 fail-closed**：多头分数没加载 / 空头因子全 NaN ⇒ 必须 `ok=False`，
  不许静默当成「空头腿无效」。

## 跑法

    E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_narrow_ls_fixed_long.py

退出码 0 = 全绿，1 = 有 FAIL。判据 = 门禁「研究工场域」F12。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import numpy as np
import pandas as pd

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import eval_core as EC  # noqa: E402
import narrow_loop as NL  # noqa: E402

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}  {detail}")


def make_panel(n_names: int = 30, n_bars: int = 90, seed: int = 11):
    """合成 4h 面板 + 三个互不相同的连续分数（多头 / 独立空头 / 镜像等价）。"""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=n_bars, freq="4h")
    names = [f"S{i:02d}USDT" for i in range(n_names)]
    drift = np.linspace(0.004, -0.004, n_names)
    rets = rng.normal(0.0, 0.013, (n_bars, n_names)) + drift
    close = 100.0 * np.exp(np.cumsum(rets, axis=0))
    wide = pd.DataFrame(close, index=idx, columns=names)
    openp = wide.shift(1).fillna(wide.iloc[0])
    frames = []
    for col, w in (("$open", openp), ("$high", wide * 1.005),
                   ("$low", wide * 0.995), ("$close", wide)):
        frames.append(w.stack().rename(col))
    panel = pd.concat(frames, axis=1)
    panel.index = panel.index.set_names(["datetime", "instrument"])
    panel = panel.swaplevel().sort_index()
    panel["$funding_sum"] = 0.0
    panel["$funding_n"] = 0.0
    panel["$amount"] = 1e6
    panel["$volume"] = 1e3
    panel["$trades"] = 1e3
    panel["$taker_buy_ratio"] = 0.5
    panel["$factor"] = 1.0

    def _ser(w: pd.DataFrame) -> pd.Series:
        s = w.stack()
        s.index = s.index.set_names(["datetime", "instrument"])
        return s.swaplevel().sort_index()

    long_score = _ser(-wide.rank(axis=1, pct=True))                 # 越便宜越买
    # 独立空头分数：用**动量**（与价格水平无关）当「越高越该空」，避免与多头分数量纲重复，
    # 也避免退化成镜像（=+rank(close)）。2026-11-26 修方向时一并改。
    mom = wide.pct_change(6)
    _mom0 = mom.mean(axis=1)                                        # 横截面同一时刻的均值
    short_score = _ser(mom.sub(_mom0, axis=0).rank(axis=1, pct=True))
    return panel, long_score, short_score


def write_factor(dirp: Path, name: str, score: pd.Series) -> Path:
    """把分数落成一个合法因子文件（复刻 `calculate_factor` 契约：reindex 到 panel.index）。

    ⚠️ 用 parquet 不用 csv：csv 往返会把 datetime 索引读成 str，
    `reindex(panel.index)` 于是全 NaN（`probe_exec` 会以「因子输出全是 NaN」拒掉）。
    """
    pq = dirp / f"{name}.parquet"
    score.rename("v").to_frame().to_parquet(pq)
    py = dirp / f"{name}.py"
    py.write_text(
        "import pandas as pd\n\n"
        "_S = pd.read_parquet(r'''" + str(pq) + "''').iloc[:, 0]\n\n"
        "def calculate_factor(panel):\n"
        "    return _S.reindex(panel.index)\n",
        encoding="utf-8")
    return py


NUM_KEYS = ("net_ann", "gross_ann", "mdd", "sharpe", "turnover_per_day",
            "n_buy", "n_sell", "n_names_med", "n_short_med")


def _raises_feedback(met: dict) -> bool:
    """把「空头腿超额(dev)」摘掉后调 `gen_feedback`，必须**在调 LLM 之前**就报错。

    报错点在 `_call()` 之前，所以这条用例不联网（否则测试会挂在网络上）。
    """
    bad = dict(met)
    bad.pop("空头腿超额(dev)", None)
    try:
        NL.gen_feedback(hyp={}, met=bad, legs=None, sel={"model": "unused"}, side="short")
    except RuntimeError as e:
        return "空头腿超额" in str(e)
    except Exception:                      # noqa: BLE001
        return False
    return False


def main() -> int:
    panel, long_score, short_score = make_panel()
    tmp = Path(tempfile.mkdtemp(prefix="ls_fixed_long_"))
    f_long = write_factor(tmp, "long", long_score)
    f_short = write_factor(tmp, "short", short_score)
    f_nan = tmp / "nan.py"
    f_nan.write_text(
        "import pandas as pd\n\n"
        "def calculate_factor(panel):\n"
        "    return pd.Series(float('nan'), index=panel.index)\n",
        encoding="utf-8")

    res = NL.evaluate_ls(f_short, panel, long_s=long_score)
    ok("T0 正常评价 ok=True（前置）", bool(res.get("ok")), str(res.get("err"))[:200])
    if not res.get("ok"):
        print(f"\nPASS={PASS} FAIL={FAIL}")
        return 1
    ls = res["ls"]

    # ---------------- T1 三组对照与 eval_core 直接算的逐位一致
    kw = dict(top_n=NL.TOP_N, exit_rank=NL.EXIT_RANK, exit_rank_short=NL.EXIT_RANK_SHORT,
              weight_mode=NL.WEIGHT_MODE, start=EC.DEV_START, end=EC.DEV_END)
    ref_mirror = EC.simulate_strategy(long_score, panel, bottom_n=NL.BOTTOM_N, **kw)
    ref_none = EC.simulate_strategy(long_score, panel, bottom_n=0, **kw)
    ref_indep = EC.simulate_strategy(long_score, panel, bottom_n=NL.BOTTOM_N,
                                     short_factor=short_score, **kw)
    bad = []
    for tag, ref in (("mirror", ref_mirror), ("no_short", ref_none),
                     ("independent", ref_indep)):
        for k in NUM_KEYS:
            if ls[tag].get(k) != (round(float(ref[k]), 6) if isinstance(ref.get(k), float)
                                  else ref.get(k)):
                bad.append(f"{tag}.{k}={ls[tag].get(k)} vs {ref.get(k)}")
    ok("T1 三组对照 = eval_core 直接算的（逐键对拍）", not bad, "; ".join(bad[:4]))

    # ---------------- T2 增量 = 独立 − 镜像
    # 注：`_ls_group` 把每个读数四舍五入到 6 位小数后再相减 ⇒ 容差 2e-6（不是 1e-9）。
    m = res["metrics"]
    want = ls["independent"]["excess_ann"] - ls["mirror"]["excess_ann"]
    got = m.get("空头腿超额(dev)")
    ok("T2 空头腿增量 = 独立超额 − 镜像超额",
       isinstance(got, float) and abs(got - want) <= 2e-6,
       f"got={got} want={want}")
    ok("T2b 增量不等于「组合绝对超额」（防把多头功劳算给空头）",
       m.get("组合超额(dev)") != got,
       f"组合={m.get('组合超额(dev)')} 增量={got}")

    # ---------------- T3 取负的多头分数 = 镜像等价 ⇒ 增量 0、第 ⑥ 条闸红（能变红）
    # 🔴 2026-11-26 修：契约是「空头分数越大越该做空」⇒ 与镜像等价的是 `−long_score`
    # （= 越贵越空）。本用例原来传的是 `long_score` 本身（同向），那在**方向写反**时
    # 恰好退化成镜像、看起来「增量 0 合理」—— 于是把 bug 钉成了正确行为。
    f_mirror = write_factor(tmp, "mirror", -long_score)
    res_same = NL.evaluate_ls(f_mirror, panel, long_s=long_score)
    ok("T3 空头因子=−多头分数（镜像等价）⇒ 增量 0",
       res_same.get("ok") and res_same["metrics"]["空头腿超额(dev)"] is not None
       and abs(res_same["metrics"]["空头腿超额(dev)"]) < 1e-9,
       str(res_same["metrics"].get("空头腿超额(dev)")))
    gates = res_same.get("gates") or {}
    ok("T3b 增量=0 时「空头腿超额>镜像」必须判红",
       gates.get("空头腿超额>镜像") is False, str(gates))
    ok("T3c 判红要给出理由（不能静默降档）",
       any("空头腿" in r for r in (res_same.get("reasons") or [])),
       str(res_same.get("reasons") or [])[:200])
    # T3d 方向钉：传**同一**多头分数 ⇒ 空头想去空多头那批 ⇒ 被不相交保护压缩
    res_sameway = NL.evaluate_ls(f_long, panel, long_s=long_score)
    ok("T3d 空头因子=多头分数（同向）⇒ 空头持仓被多头让位压缩",
       res_sameway.get("ok")
       and res_sameway["ls"]["independent"]["n_short_med"]
       < res_sameway["ls"]["mirror"]["n_short_med"],
       f"独立 {res_sameway['ls']['independent']['n_short_med']} vs "
       f"镜像 {res_sameway['ls']['mirror']['n_short_med']}")

    # ---------------- T4 fail-closed
    ok("T4 long_s=None ⇒ ok=False（多头没加载不许静默跑）",
       NL.evaluate_ls(f_short, panel, long_s=None).get("ok") is False)
    res_nan = NL.evaluate_ls(f_nan, panel, long_s=long_score)
    ok("T4b 空头因子全 NaN ⇒ ok=False（不当成「空头腿无效」）",
       res_nan.get("ok") is False and "NaN" in str(res_nan.get("err")),
       str(res_nan.get("err"))[:120])

    # ---------------- T5 空头侧代码契约不许退回「越大越该买」
    ok("T5 CONTRACT_SHORT 写明越大越该做空、且与多头契约不同",
       "越大越该做空" in NL.CONTRACT_SHORT and NL.CONTRACT_SHORT != NL.CONTRACT)
    ok("T5b 方向清单是 5 条做空机制（C1~C5）",
       len(NL.SHORT_DIRECTIONS) == 5
       and [t for t, _ in NL.SHORT_DIRECTIONS] == ["C1", "C2", "C3", "C4", "C5"])

    # ---------------- T6 反馈回路必须能看见「空头腿增量」（2026-11-26 实测踩过）
    # 现场：做法 B 沿用纯多的反馈键（`超额(同池,dev)` / `净年化(可交易,dev)`），
    # 而 `evaluate_ls` 的键叫 `空头腿超额(dev)` / `组合超额(dev)` ⇒ `keep` 里只剩 IC，
    # agent 第二轮就把建议写成「换机制到…做多」，空头腿挖掘当场失效。
    keep = NL._feedback_keys(res["metrics"], "short")
    ok("T6 空头模式的反馈键里必须有「空头腿增量」与「组合超额」",
       "空头腿超额(dev)" in keep and "组合超额(dev)" in keep,
       f"实际键：{sorted(keep)}")
    ok("T6b 空头模式拿不到增量键 ⇒ 当场报错（不许静默降级）",
       _raises_feedback(res["metrics"]), "gen_feedback 没报错")
    ok("T6c 空头模式用的是专用 schema（不许建议转做多）",
       "不要建议转做多" in NL.FB_SCHEMA_SHORT and NL.FB_SCHEMA_SHORT != NL.FB_SCHEMA)
    long_keep = NL._feedback_keys(
        {k: 0.0 for k in ("超额(同池,dev)", "净年化(可交易,dev)", "IC", "coverage")}, "long")
    ok("T6d 纯多模式的反馈键逐字沿用老口径（不被做法B带跑）",
       set(long_keep) == {"超额(同池,dev)", "净年化(可交易,dev)", "IC", "coverage"},
       str(sorted(long_keep)))

    print(f"\nPASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
