# -*- coding: utf-8 -*-
"""研究工场 · agent 自验 oracle（只看 dev 面板，信息隔离）。

agent 写完 factor_rN.py 后自己跑这个看 dev 质量，驱动自循环。
🔴 只喂 dev 段面板（默认 --dev-panel），agent 拿不到 OOS ⇒ 无法拿 OOS 调参。
   OOS 终验由 driver 在全窗口面板上另跑 native_verify.py，agent 看不到那一步。

用法: python _oracle.py <factor_file> [--dev-panel PATH]
输出: METRICS={IC,ICIR,net_ann,mdd,days,coverage}（dev 单窗口）
"""
import sys
import importlib.util
import json
from pathlib import Path
import numpy as np
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))


def _resolve_paths() -> tuple[Path, Path]:
    """提前解析因子文件与 dev 面板（频率自适应要在 import eval_core 之前跑）。"""
    fp = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("factor_r1.py")
    dp = None
    if "--dev-panel" in sys.argv:
        dp = Path(sys.argv[sys.argv.index("--dev-panel") + 1])
    if dp is None:
        # 默认：run 目录下的 dev_panel.parquet（driver 只放 dev 段给 agent）
        dp = fp.parent / "dev_panel.parquet"
    return fp, dp


_ORACLE_FACTOR, _ORACLE_PANEL = _resolve_paths()


def _mode_from_argv() -> str:
    """评价口径 ls/long（2026-11-24 老板令：纯做多）。缺省 ls = 历史多空口径。"""
    if "--mode" in sys.argv:
        i = sys.argv.index("--mode")
        if i + 1 < len(sys.argv) and sys.argv[i + 1] in ("ls", "long"):
            return sys.argv[i + 1]
    return "ls"


_ORACLE_MODE = _mode_from_argv()

# 🔴 2026-11-23：频率自适应必须在 import eval_core 之前（eval_core 的 BARS_YEAR/H/H5
# 在模块导入时由环境变量求值）。1h 面板不设会按日频年化 ⇒ 放大 24 倍。
import freq_adapt  # noqa: E402

if _ORACLE_PANEL.exists():
    freq_adapt.apply_env(_ORACLE_PANEL)
else:
    print(f"⚠️ 缺 dev 面板 {_ORACLE_PANEL} ⇒ 沿用现有频率环境变量（判档可能错口径）")

import eval_core  # noqa: E402


def main() -> int:
    factor_path, dev_panel = _ORACLE_FACTOR, _ORACLE_PANEL
    if not factor_path.is_absolute():
        factor_path = Path.cwd() / factor_path

    spec = importlib.util.spec_from_file_location("cand", factor_path)
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
        panel = eval_core.load_panel(dev_panel)
        s = m.calculate_factor(panel)
    except Exception as e:                              # noqa: BLE001
        print("INVALID: 因子执行失败", type(e).__name__, e)
        return 2
    if not isinstance(s, pd.Series) or not s.index.equals(panel.index):
        print("INVALID: 返回值不是与 panel 同 index 的 Series")
        return 2

    # dev 单窗口评价（与 eval_core._stats 同口径，只是只跑 dev 段、输出紧凑）。
    # h=H_MAIN 默认 1（日频逐位不变）；1h 面板由环境变量切到 24（≈1 天持有）。
    # mode=long（2026-11-24）：主口径换成纯多超额 —— net_ann/mdd 取 LONG_* 键，
    #   METRICS 键集保持不变（driver 的 ORACLE_KEYS 断言照旧），只是语义变纯多。
    st = eval_core._stats(s, panel, eval_core.DEV_START, eval_core.DEV_END,
                          h=eval_core.H_MAIN, mode=_ORACLE_MODE)
    if not st.get("n_days"):
        print("INVALID: dev 无有效 IC")
        return 2
    _net = "LONG_net_ann" if _ORACLE_MODE == "long" else "L/S_net_ann"
    _mdd = "LONG_net_mdd" if _ORACLE_MODE == "long" else "L/S_net_mdd"
    out = {
        "IC": round(float(st["IC"]), 5),
        "ICIR": round(float(st["ICIR"]), 4) if not pd.isna(st["ICIR"]) else None,
        "net_ann": round(float(st[_net]), 5),
        "mdd": round(float(st[_mdd]), 5),
        "days": int(st["n_days"]),
        "coverage": round(float(st["coverage"]), 4),
        "mode": _ORACLE_MODE,
    }
    print("METRICS=" + json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
