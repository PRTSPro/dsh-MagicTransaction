# -*- coding: utf-8 -*-
"""单因子执行器（**独立进程**）—— rd_loop `--evaluator ts` 的超时闸载体（2026-12-04 W9/D4）。

## 为什么要有这个文件

因子代码是模型写的，可能是病态实现：W8 实测一个
`rolling(168).apply(python 函数)` 在 418 万行 dev 面板上要 5.5 min，而且被
`code()` 与 `run()` 各跑一次 ⇒ 单轮被拖到 2132 s（占整批 75%）。
线程/信号都**杀不掉**正在跑的 C/pandas 计算，只有**独立进程 + 超时 kill** 才拦得住。

## 口径

- 面板 = 调用方给的 `--panel`（ts 分支固定是 run 目录里的 `dev_panel.parquet`）；
- 输出 = `--out` 的 parquet：一列 `exposure`，index 与面板一致（MultiIndex 原样保留）；
- stdout **最后一行**是 JSON：
  `{"ok": true, "rows": N, "nonnull": M, "secs": x}` 或 `{"ok": false, "err": "…"}`；
- 退出码：0=成功 / 1=因子异常 / 2=用法错误。

⚠️ 这里**不做评价** —— 评价仍在父进程用 `ts_core_eval`（单一真相，不复制口径）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

import ts_core_eval as T  # noqa: E402


def _load(path: Path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("_ts_task_" + path.stem, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载因子文件：{path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "calculate_factor"):
        raise ValueError("缺 calculate_factor(panel)")
    return mod.calculate_factor


def _as_exposure(f, index: pd.MultiIndex) -> pd.Series:
    if isinstance(f, pd.DataFrame):
        if len(f.columns) == 0:
            raise ValueError("calculate_factor 返回了空 DataFrame")
        s = f["exposure"] if "exposure" in f.columns else f.iloc[:, 0]
    else:
        s = f
    if not isinstance(s, pd.Series):
        raise TypeError(f"返回值类型是 {type(s).__name__}，必须是 Series 或 DataFrame")
    s = s.copy()
    if s.index.nlevels != 2:
        raise ValueError(f"index 必须是 2 级 MultiIndex，得到 {s.index.nlevels} 级")
    if s.index.names[0] == "datetime":
        s = s.reorder_levels(["instrument", "datetime"])
    s.index = s.index.set_names(["instrument", "datetime"])
    return s.reindex(index).astype("float64")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ts_task_runner", description="单因子执行器（超时闸载体）")
    ap.add_argument("--panel", required=True, help="面板 parquet（ts 分支 = dev_panel.parquet）")
    ap.add_argument("--factor", required=True, help="因子 .py（须有 calculate_factor(panel)）")
    ap.add_argument("--out", required=True, help="输出 parquet（一列 exposure）")
    a = ap.parse_args(argv)

    t0 = time.time()
    panel_path, factor_path, out = Path(a.panel), Path(a.factor), Path(a.out)
    if not panel_path.is_file():
        print(json.dumps({"ok": False, "err": f"面板不存在：{panel_path}"}, ensure_ascii=False))
        return 2
    if not factor_path.is_file():
        print(json.dumps({"ok": False, "err": f"因子不存在：{factor_path}"}, ensure_ascii=False))
        return 2
    try:
        panel = T.load_panel(str(panel_path))
        f = _load(factor_path)(panel)
        s = _as_exposure(f, panel.index)
        out.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"exposure": s}).to_parquet(out)
        nonnull = int(s.notna().sum())
        print(json.dumps({"ok": True, "rows": int(len(s)), "nonnull": nonnull,
                          "secs": round(time.time() - t0, 3)}, ensure_ascii=False))
        return 0
    except Exception as e:                                       # noqa: BLE001
        tb = traceback.format_exc()[-900:]
        print(json.dumps({"ok": False, "err": f"{type(e).__name__}: {e}\n{tb}"},
                         ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
