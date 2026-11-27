# -*- coding: utf-8 -*-
"""面板契约判据（点2，老板 2026-11-27 m00232「只加数据库里有的…以流动性为闸门筛选」+ m00282「数据不连续挂缺陷单」）。

## 为什么需要这条回归

面板是**所有**挖掘读数的分母：列少了、池口径写错、切分漂移，因子读数照样算得出来、照样能过闸，
但语义已经变了（换池后历史读数不可比）。三处可静默漂移：

- **列集合**：`--with-metrics` 从 3 列扩到 8 列（`$oi_value/$top_lsr/$top_cnt/$funding_ann/$funding_period_h`），
  少一列不会有任何报错 —— 因子只是拿不到那个字段；
- **池口径**：`--pool liq` 与 `--tradable`（裁 92 只）混用会产出「流动性池名字 + 旧池内容」的混口径面板；
- **切分**：P/T/O 三段是闸与评分的分母，边界漂 1 天就与历史读数对不上。

## 判据（每条都能变红）

- **P1** 切分：三段 P/T/O 且边界有序；T = 2023-01-01~2026-10-31；**V 段已取消**（出现即红）
- **P2** 列契约：19 个数据列（11 基础 + 8 衍生）、无重复、`$` 前缀齐全
- **P3** `require_panel_columns` 接受合规面板；**删列 / 改索引名 / 加列都判红**（负控）
- **P4** `segment_report` 在合成面板上算对（三段行数 + null 率），且段内不串边界
- **P5** `--pool liq` 与 `--tradable` 互斥（`cmd_panel` 返回 2，且不落盘）
- **P6** 目录名唯一来源 `panel_dir_label`：`_panel_4h` / `_panel_4h_liq20` / 日频 `_panel`

## 跑法

    E:\\A-data\\.venv\\Scripts\\python.exe apps\\research_lab\\tests\\test_panel_contract.py

退出码 0 = 全绿，1 = 有 FAIL。判据 = 门禁「研究工场域」F21。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import pandas as pd  # noqa: E402

import panel_crypto as pc  # noqa: E402

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name}" + (f"  {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"[FAIL] {name}" + (f"  {detail}" if detail else ""))


def raises(fn) -> str:
    """跑 fn，返回异常文本（空串 = 没抛 = 该判红的没红）。"""
    try:
        fn()
    except AssertionError as e:  # 契约用 assert 表达，只抓断言
        return str(e)
    except Exception as e:  # noqa: BLE001 —— 其它异常也要算"红了"，但文本要能辨认
        return f"{type(e).__name__}: {e}"
    return ""


def synth_panel(rows_per_seg: dict[str, int]) -> pd.DataFrame:
    """合成面板：三段各若干行，值全 1；`$oi` 在 P 段全 NaN（对齐 2022 覆盖率差的现实）。"""
    idx, data = [], []
    for name, n in rows_per_seg.items():
        lo, _ = next((s[1], s[2]) for s in pc.PANEL_SEGMENTS if s[0] == name)
        for i in range(n):
            idx.append(("XUSDT", pd.Timestamp(lo) + pd.Timedelta(hours=4 * i)))
            data.append([1.0] * len(pc.PANEL_COLUMNS) + [1.0] * len(pc.PANEL_METRIC_COLUMNS))
    panel = pd.DataFrame(data, columns=list(pc.PANEL_COLUMNS) + list(pc.PANEL_METRIC_COLUMNS),
                         index=pd.MultiIndex.from_tuples(idx, names=["instrument", "datetime"]))
    if "P" in rows_per_seg:
        m = panel.index.get_level_values("datetime") < pd.Timestamp("2023-01-01")
        panel.loc[m, "$top_lsr"] = float("nan")
    return panel


def main() -> int:
    # ---- P1 切分 ----
    names = [s[0] for s in pc.PANEL_SEGMENTS]
    ok("P1a 三段 = P/T/O 且无 V 段", names == ["P", "T", "O"], f"实际 {names}")
    seg = {s[0]: (s[1], s[2]) for s in pc.PANEL_SEGMENTS}
    ok("P1b T = 2023-01-01~2026-10-31", seg["T"] == ("2023-01-01", "2026-10-31"), str(seg["T"]))
    ok("P1c P 在 T 之前、O 落在 T 之内",
       seg["P"][1] < seg["T"][0] and seg["T"][0] <= seg["O"][0] and seg["O"][1] <= seg["T"][1],
       f"P={seg['P']} T={seg['T']} O={seg['O']}")
    ok("P1d 「V」段已取消（不得再出现在 PANEL_SEGMENTS）",
       "V" not in names and not any("验证" in str(s) for s in pc.PANEL_SEGMENTS))

    # ---- P2 列契约 ----
    cols = list(pc.PANEL_COLUMNS) + list(pc.PANEL_METRIC_COLUMNS)
    ok("P2a 19 个数据列（11 + 8）", len(cols) == 19, f"实际 {len(cols)}")
    ok("P2b 无重复列名", len(set(cols)) == len(cols),
       str([c for c in set(cols) if cols.count(c) > 1]))
    ok("P2c 五个新列齐全",
       {"$oi_value", "$top_lsr", "$top_cnt", "$funding_ann", "$funding_period_h"} <= set(cols),
       str(sorted(set(cols))))
    ok("P2d 全部带 `$` 前缀", all(c.startswith("$") for c in cols))

    # ---- P3 契约函数（含负控）----
    good = synth_panel({"T": 3})
    ok("P3a 合规 19 列面板通过", raises(lambda: pc.require_panel_columns(good)) == "")
    miss = good.drop(columns=["$top_lsr"])
    ok("P3b 负控：删一列必红", "列不符" in raises(lambda: pc.require_panel_columns(miss)))
    extra = good.assign(**{"$bogus": 0.0})
    ok("P3c 负控：多一列必红", "列不符" in raises(lambda: pc.require_panel_columns(extra)))
    bad_idx = good.copy()
    bad_idx.index = bad_idx.index.set_names(["symbol", "ts"])
    ok("P3d 负控：索引名改掉必红", "索引名不符" in raises(lambda: pc.require_panel_columns(bad_idx)))

    # ---- P4 segment_report ----
    rep = pc.segment_report(synth_panel({"P": 2, "T": 4, "O": 3}))
    # O 是 T 的子窗（2025-01-01 起仍在 T 内）⇒ T 的行数 = T 自有 4 + O 的 3 = 7，这是**定义本身**
    ok("P4a 三段行数各算各的（O ⊂ T ⇒ T 含 O）",
       (rep["P"]["rows"], rep["T"]["rows"], rep["O"]["rows"]) == (2, 7, 3),
       str({k: v["rows"] for k, v in rep.items()}))
    ok("P4b null 率按段算：P 段 $top_lsr = 100%", rep["P"]["null_pct"]["$top_lsr"] == 100.0,
       str(rep["P"]["null_pct"]["$top_lsr"]))
    ok("P4c T 段 $top_lsr 无 NaN", rep["T"]["null_pct"]["$top_lsr"] == 0.0,
       str(rep["T"]["null_pct"]["$top_lsr"]))
    ok("P4d 段内窗口不越界（段名 ↔ start/end 一致）",
       all(rep[k]["start"] == seg[k][0] and rep[k]["end"] == seg[k][1] for k in rep))

    # ---- P5 互斥（不落盘、不连库；互斥检查在 export 之前）----
    ns = argparse.Namespace(start="2023-01-01", end="2023-01-31", top=60, freq="4h",
                            debug_start="", with_metrics=True, tradable=True,
                            pool="liq", liq_min=20e6, fn=None)
    import cli as cli_mod  # noqa: PLC0415

    rc = cli_mod.cmd_panel(ns)
    ok("P5 `--pool liq --tradable` 互斥返回 2", rc == 2, f"rc={rc}")

    # ---- P6 目录名 ----
    ok("P6a 4h 旧池 = _panel_4h", pc.panel_dir_label("4h", None) == "_panel_4h")
    ok("P6b 4h liq20 = _panel_4h_liq20", pc.panel_dir_label("4h", 20e6) == "_panel_4h_liq20")
    ok("P6c 日频 liq20 = _panel_liq20", pc.panel_dir_label("1d", 2e7) == "_panel_liq20")
    ok("P6d 1h = _panel_1h", pc.panel_dir_label("1h", None) == "_panel_1h")

    # ---- P7 资金费前填：不跨标的、只看过去 ----
    raw = pd.DataFrame({
        "symbol": ["A", "A", "A", "B", "B", "B"],
        "d": pd.to_datetime(["2023-01-01", "2023-01-01 04:00", "2023-01-01 08:00"] * 2,
                            format="mixed"),
        "funding_ann": [0.1, None, 0.3, 0.9, None, None],
        "funding_period_h": [8.0, None, 8.0, 1.0, None, None],
    })
    got = pc._ffill_funding(raw)
    a = got[got["symbol"] == "A"]["funding_ann"].tolist()
    b = got[got["symbol"] == "B"]["funding_ann"].tolist()
    ok("P7a A 的 NaN 被自己上一行填上（0.1, 0.1, 0.3）", a == [0.1, 0.1, 0.3], str(a))
    ok("P7b B 不借用 A 的值（0.9, 0.9, 0.9）", b == [0.9, 0.9, 0.9], str(b))
    ok("P7c period_h 同步前填", got[got["symbol"] == "B"]["funding_period_h"].tolist() == [1.0, 1.0, 1.0])
    ok("P7d 首行 NaN 保持 NaN（不能用未来值回填）",
       pc._ffill_funding(pd.DataFrame({"symbol": ["A", "A"], "d": [1, 2], "funding_ann": [None, 0.5]}))
       ["funding_ann"].isna().tolist() == [True, False])

    print(f"\n结论：PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
