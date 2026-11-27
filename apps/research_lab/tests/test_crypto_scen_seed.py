# -*- coding: utf-8 -*-
"""回归：RD-Agent（容器内）背景必须与我们喂进去的面板/种子一致。

为什么要有这一条：原版 `crypto_scen.py` 背景写死「Daily bars / top-60 / taker 5bp」，
而 2026-11-27 喂的是 4h × 92 只 × 10bp/边 ⇒ 模型按另一个世界设计因子，读数不可比。
老板 m05892 要求「基于我们给的种子和面板」再跑 10 轮，所以把三件事都钉成判据：
  ① 频率/池子/成本来自环境变量（缺省 = 我们的真实口径）
  ② 种子正文真的进了背景（不是"传了但没渲染"）
  ③ 没有种子时**逐字等于**原版背景（保证 A/B 干净、老 run 可比）

⚠️ 本模块的 `seed_guide()`/`background_text()` 都在**调用时**读 `os.environ`，
所以每条用例必须在"环境变量生效的那一小段里"把背景算出来 —— 先算后还原会静默退回缺省
（本文件第一版就栽在这：T9~T11、T13 全红）。
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve()
APP = HERE.parents[1]
sys.path.insert(0, str(APP))

FAILS: list[str] = []
N = 0
KEYS = ("ADATA_RDAGENT_SEED", "ADATA_RDAGENT_BARS", "ADATA_RDAGENT_UNIVERSE_N",
        "ADATA_RDAGENT_COST_BP")


def ck(cond: bool, msg: str) -> None:
    global N
    N += 1
    if cond:
        print(f"[PASS] T{N} {msg}")
    else:
        print(f"[FAIL] T{N} {msg}")
        FAILS.append(f"T{N} {msg}")


def with_env(env: dict[str, str | None], fn: Callable[[object], object]):
    """设好环境 → 重载模块 → 在环境仍生效时执行 fn(mod) → 还原。"""
    saved = {k: os.environ.get(k) for k in KEYS}
    try:
        for k in KEYS:
            os.environ.pop(k, None)
        for k, v in env.items():
            if v is not None:
                os.environ[k] = v
        mod = importlib.reload(importlib.import_module("crypto_scen"))
        return fn(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    seed_path = APP / "seeds" / "crypto_xs_4h_ls_price_v1.md"
    ck(seed_path.is_file(), f"种子文件在册：{seed_path.name}")
    marker = seed_path.read_text(encoding="utf-8").strip().splitlines()[0][:40]

    # ---- 默认口径（不设 env）：4 小时 / 92 只 / 10bp，且默认读本仓种子
    bg, header = with_env({}, lambda m: (m.background_text(), m.SEED_HEADER))
    ck("4-hour bars" in bg, "默认背景写 4-hour bars（不再是 Daily bars）")
    ck("Daily bars" not in bg, "默认背景不含旧的 Daily bars")
    ck("92 symbols" in bg, "默认背景写 92 只池子")
    ck("10bp per side" in bg, "默认背景写 taker 10bp/边")
    ck("top 5 names" in bg and "bottom 5" in bg, "默认背景写多空各 5 只")
    ck("half-life" in bg, "默认背景写换仓口径（半衰期）")
    ck(header in bg, "默认背景带种子段标题")
    ck(marker in bg, "默认背景含种子正文首行（真的渲染进去了，不是只读了路径）")

    # ---- 种子文件不存在：不许静默塞空标题，且 == 纯模板
    empty = APP / "_no_such_seed.md"
    bg2, pure = with_env({"ADATA_RDAGENT_SEED": str(empty)},
                         lambda m: (m.background_text(),
                                    m.CRYPTO_BACKGROUND.format(bars="4-hour", uni="92", cost="10")))
    ck(header not in bg2, "种子文件不存在 ⇒ 背景里没有种子段（不静默塞空标题）")
    ck(bg2 == pure, "无种子背景 == 纯模板（A/B 基线可复现）")

    # ---- 覆盖：1h / 60 只 / 5bp
    bg3 = with_env({"ADATA_RDAGENT_SEED": str(empty), "ADATA_RDAGENT_BARS": "1-hour",
                    "ADATA_RDAGENT_UNIVERSE_N": "60", "ADATA_RDAGENT_COST_BP": "5"},
                   lambda m: m.background_text())
    ck("1-hour bars" in bg3 and "60 symbols" in bg3 and "5bp per side" in bg3,
       "环境变量能改频率/池子/成本（1-hour / 60 / 5bp）")

    # ---- 容器写法 `/workspace/seeds/...` 与宿主本地路径等价
    bg4 = with_env({"ADATA_RDAGENT_SEED": "/workspace/seeds/crypto_xs_4h_ls_price_v1.md"},
                   lambda m: m.background_text())
    ck(header in bg4, "容器路径 /workspace/seeds/… 能解析到宿主文件")

    # ---- 超长种子必须截断（否则会挤掉 _source_data）
    long_seed = APP / "_tmp_long_seed.md"
    long_seed.write_text("\n".join(f"line {i}" for i in range(2000)), encoding="utf-8")
    try:
        bg5, tpl_len = with_env({"ADATA_RDAGENT_SEED": str(long_seed)},
                                lambda m: (m.background_text(), len(m.CRYPTO_BACKGROUND) + 200))
        ck("种子正文已截断" in bg5, "超长种子被截断并留痕")
        ck(len(bg5) < 6000 + tpl_len, "截断后总长可控")
    finally:
        long_seed.unlink(missing_ok=True)

    # ---- 场景类真的把背景放进实例（不是只在函数里拼）
    inst = with_env({}, lambda m: m.CryptoFactorScenario())
    ck(header in inst._background, "CryptoFactorScenario 实例背景里带种子")
    ck(isinstance(inst._background, str), "背景是字符串（rdagent 侧按 str 用）")

    print(f"\n=== PASS={N - len(FAILS)} FAIL={len(FAILS)} ===")
    if FAILS:
        for f in FAILS:
            print("  ✗", f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
