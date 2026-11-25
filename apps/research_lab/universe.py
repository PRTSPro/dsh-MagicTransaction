"""可交易池（tradable universe）—— 研究层与策略共用的**唯一真相**。

为什么要有它（`DEF-20261125-01` 同类教训）：研究层曾在 512 只全池上算横截面 rank，
而引擎的 universe 只有 funding 覆盖得上的那些标的 ⇒ 两边 rank 分母不同 ⇒
同一份因子在「研究层 +34%」与「引擎 -77%」之间打架（见 `.agents/docs/研究工场.md` §20.1）。

本模块把「哪些标的能进引擎」写成**一处**判据，任何人要 universe 都调它：

  · `kline` 1h 在 `[start, end]` 内有数据，且**起始日 ≤ start**（否则引擎报「加密装配缺标的」）；
  · `funding` 覆盖该标的的 bars 区间，**头尾各容 24h**
    （与引擎同判据：`apps/strategy_rs/src/engine_crypto.rs:2356` `if head_h > 24.0 || tail_h > 24.0`）；
  · 符号名只认 `[A-Z0-9]{2,20}`（引擎的编码规则，中文符号名进不去）。

用法：
    python apps/research_lab/universe.py --dump              # 打印 + 落 tradable.json
    python apps/research_lab/universe.py --dump --start 2022-01-01 --end 2026-10-31
    python -c "import universe; print(len(universe.tradable()))"

落盘位置：`工作区\\研究工场\\_panel_1h_92\\tradable.json`（与裁剪后的面板放一起）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# GBK 控制台下打印 ✓/✗/⊙ 会 UnicodeEncodeError（已知陷阱 #14）
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "v2"))
from 路径 import ROOT  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

SYM_RE = re.compile(r"^[A-Z0-9]{2,20}$")
DEFAULT_START, DEFAULT_END = "2022-01-01", "2026-10-31"
DEFAULT_HEAD_H, DEFAULT_TAIL_H = 24.0, 24.0
OUT_DIR = ROOT / "工作区" / "研究工场" / "_panel_1h_92"


def _connect():
    import duckdb

    from lakedb import lake_attach

    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    con.execute("SET threads=4")
    con.execute(f"SET temp_directory='{(ROOT / '_state' / 'tmp_duck').as_posix()}'")
    lake_attach(con, "crypto", ro=True, use=True)
    return con


def tradable(start: str = DEFAULT_START, end: str = DEFAULT_END,
             *, head_h_max: float = DEFAULT_HEAD_H, tail_h_max: float = DEFAULT_TAIL_H,
             verbose: bool = False) -> list[str]:
    """返回可进引擎的标的清单（排序后）。判据见模块 docstring。

    `head_h_max` / `tail_h_max` = funding 相对 bars 允许的最大缺口（小时），
    与引擎 `engine_crypto.rs:2356` 的 24h 容差同值。
    """
    con = _connect()
    try:
        bars = con.execute(
            """
            SELECT symbol,
                   min(ts) AS b0,
                   max(ts) FILTER (WHERE CAST(ts AS DATE) <= DATE '{e}') AS b1,
                   count(*) FILTER (WHERE CAST(ts AS DATE) BETWEEN DATE '{s}' AND DATE '{e}')
                       AS n_in
            FROM kline
            WHERE freq = '1h'
            GROUP BY 1
            """.format(s=start, e=end),
        ).df()
        fund = con.execute(
            """
            SELECT symbol,
                   min(funding_time) AS f0,
                   max(funding_time) FILTER (WHERE CAST(funding_time AS DATE) <= DATE '{e}')
                       AS f1
            FROM funding
            GROUP BY 1
            """.format(e=end),
        ).df()
    finally:
        con.close()

    import datetime as _dt

    s_dt = _dt.datetime.fromisoformat(start)
    e_dt = _dt.datetime.fromisoformat(end)

    def _py(x):
        return x.to_pydatetime() if hasattr(x, "to_pydatetime") else x

    fmap = {r.symbol: (_py(r.f0), _py(r.f1)) for r in fund.itertuples()}
    out: list[str] = []
    drops: dict[str, int] = {"符号名非法": 0, "缺 funding": 0, "bars 起点晚于 start": 0,
                             "bars 结束早于 end": 0, "窗口内 bars 太少": 0,
                             "funding 头缺 >容差": 0, "funding 尾缺 >容差": 0}
    for r in bars.itertuples():
        sym = str(r.symbol)
        if not SYM_RE.match(sym):
            drops["符号名非法"] += 1
            continue
        if int(r.n_in) < 500:          # 窗口内少于约 3 周的 1h bar 不进池
            drops["窗口内 bars 太少"] += 1
            continue
        if sym not in fmap:
            drops["缺 funding"] += 1
            continue
        b0, b1 = _py(r.b0), _py(r.b1)
        f0, f1 = fmap[sym]
        if b0.date() > s_dt.date():
            drops["bars 起点晚于 start"] += 1
            continue
        if b1.date() < e_dt.date():
            drops["bars 结束早于 end"] += 1
            continue
        # 缺口 = funding 覆盖不到 bars 的那一段（正数才叫缺口）
        head_h = max(0.0, (f0 - b0).total_seconds() / 3600.0)
        tail_h = max(0.0, (b1 - f1).total_seconds() / 3600.0)
        if head_h > head_h_max:
            drops["funding 头缺 >容差"] += 1
            continue
        if tail_h > tail_h_max:
            drops["funding 尾缺 >容差"] += 1
            continue
        out.append(sym)

    if verbose:
        print(f"⊙ 可交易池：{len(out)} 只（bars {len(bars)} 只 → 剔 {sum(drops.values())}）")
        for k, v in drops.items():
            if v:
                print(f"    - {k}: {v}")
    return sorted(out)


def dump(start: str = DEFAULT_START, end: str = DEFAULT_END, out_dir: Path | None = None) -> Path:
    uni = tradable(start, end, verbose=True)
    d = out_dir or OUT_DIR
    d.mkdir(parents=True, exist_ok=True)
    p = d / "tradable.json"
    p.write_text(json.dumps({"start": start, "end": end, "head_h": DEFAULT_HEAD_H,
                             "tail_h": DEFAULT_TAIL_H, "n": len(uni), "symbols": uni},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"⊙ 落盘 {p}（{len(uni)} 只）")
    return p


def _self_test() -> int:
    """能变红的判据：符号过滤 / 起点判据 / 与策略文件 universe 的一致性。"""
    fails: list[str] = []
    if not SYM_RE.match("BTCUSDT"):
        fails.append("SYM_RE 应接受 BTCUSDT")
    for bad in ("币安人生USDT", "a", "A" * 21):
        if SYM_RE.match(bad):
            fails.append(f"SYM_RE 应拒绝 {bad!r}")
    uni = tradable()
    if not (50 <= len(uni) <= 200):
        fails.append(f"可交易池规模异常：{len(uni)}（预期 50~200）")
    # 与策略文件 universe 对拍（唯一真相：两边必须逐元素相同）
    sp = ROOT / "工作区" / "研究工场_后端评估_20261124" / "crypto_clv_neglect_1h.py"
    if sp.exists():
        import numpy as np
        import pandas as pd

        ns: dict = {"np": np, "pd": pd, "__builtins__": {}}
        exec(compile(sp.read_text(encoding="utf-8"), str(sp), "exec"), ns)
        strat: list[str] = []
        for item in ns["CONFIG"].get("universe") or []:
            strat.extend(x for x in str(item).replace("crypto:", "").split(",") if x.strip())
        strat = sorted({x.strip() for x in strat})
        if strat != uni:
            only_u = sorted(set(uni) - set(strat))[:5]
            only_s = sorted(set(strat) - set(uni))[:5]
            fails.append(f"与策略文件 universe 不一致：仅本模块 {only_u} / 仅策略 {only_s}"
                         f"（{len(uni)} vs {len(strat)}）")
        else:
            print(f"⊙ 与策略文件 universe 逐元素一致（{len(uni)} 只）")
    print()
    for f in fails:
        print(f"✗ {f}")
    print("SELFTEST OK" if not fails else "SELFTEST FAIL")
    return 0 if not fails else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="可交易池（研究层与策略的唯一真相）")
    ap.add_argument("--dump", action="store_true", help="打印并落盘 tradable.json")
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    if a.dump:
        dump(a.start, a.end)
        return 0
    uni = tradable(a.start, a.end, verbose=True)
    print(",".join(uni))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
