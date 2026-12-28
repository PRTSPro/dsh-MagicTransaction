# -*- coding: utf-8 -*-
r"""test_funding_c14_interval_fallback.py —— W59（2026-12-28）C14 资金费同步：无指针时的策略周期来源。

跑法：`%PY% apps\live_crypto\tests\test_funding_c14_interval_fallback.py`（rc=0 全绿 / rc=1 有 FAIL）

## 病灶（既有假红，非新回归）

容器 `adata-momo` 走 `ADATA_CRYPTO_STRATEGY_FILE` 指定 v1（4h）策略、**没有**写
`<state>/active_strategy.json`。旧 `_funding_max_age_s` 只读指针，缺失就退回 2h 下限 ⇒
资金费同步挂在 magic 慢路径（= 策略周期 4h）⇒ 每轮之后满 2h 就转红、下一轮又转绿。

修法：指针存在 ⇒ 旧路径（逐位不变）；指针**不存在** ⇒ 走引擎同一份视图
`intraday.load_spec(None, state_dir=…)` 拿 `interval`（4h ⇒ 2×4h+15min = 8.25h）；
指针坏 / 引擎视图也取不到 ⇒ 仍退回 2h 下限（fail-closed）。

| id | 断言 | 能变红的变异 |
|:--|:--|:--|
| F1 | 无指针 + env=4h 策略 ⇒ 上限 8.25h；水位 7h 前绿 / 9h 前红 | 删引擎视图回退（回到 2h）⇒ 7h 前变红 |
| F2 | 无指针 + 策略文件取不到（env 指向不存在）⇒ 退回 2h 下限，3h 前红 | 取不到时放宽 / 抛异常变绿 |
| F3 | 有 active_strategy.json（4h / 5m / "??" / 坏 JSON）⇒ 旧路径行为不变；**指针优先于 env** | 指针坏时回退 env / 改坏旧分支 |
| F4 | 无指针 + 5m 策略 ⇒ 仍 2h 下限（2×5m+15m=45min < 2h） | 把下限改小 |
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_crypto import selfcheck as SC                          # noqa: E402

PASS = FAIL = 0
NOW = 1_800_000_000_000


def _check(name: str, cond, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"：{detail}" if detail else ""))


def _tiny(path: Path, bars: str) -> Path:
    path.write_text(
        f'CONFIG = {{"name": "_c14_{bars.replace(":", "_")}", "market": "crypto",\n'
        f'          "bars": "{bars}", "freq": "15min",\n'
        '          "period": ["20240201", "20261231"],\n'
        '          "universe": ["crypto:TESTUSDT"], "params": {"leverage": 1.0}}\n'
        'REQUIRES = {"fields": [], "warmup_bars": 0}\n\n'
        'def signals(ctx):\n    return ctx.sql_signal("SELECT 1")\n',
        encoding="utf-8")
    return path


def _water(st: Path, at_ms: int) -> None:
    (st / "funding_sync_ok_at").write_text(str(int(at_ms)), encoding="utf-8")


def main() -> int:
    old_env = os.environ.get("ADATA_CRYPTO_STRATEGY_FILE")
    with tempfile.TemporaryDirectory() as td_s:
        td = Path(td_s)
        st = td / "state"
        st.mkdir()
        s4 = _tiny(td / "_s4h.py", "crypto:4h")
        s5 = _tiny(td / "_s5m.py", "crypto:5m")
        try:
            # ── F1 无指针 + env=4h 策略 ⇒ 8.25h；7h 绿 / 9h 红 ──
            print("=== F1 无指针 + 引擎视图 4h 策略 ===")
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(s4)
            ma, why = SC._funding_max_age_s(st)
            _check("F1a 上限 = 8.25h（29700s），detail 点名引擎视图/4h",
                   abs(ma - 8.25 * 3600) < 1e-6 and "8.25" in why and "引擎视图" in why
                   and "4h" in why, f"{ma} / {why}")
            _water(st, NOW - 7 * 3600 * 1000)
            ok7, det7 = SC._check_funding_sync(st, now_ms=NOW)
            _check("F1b 水位 7h 前 ⇒ 绿（跨过 2h 不再假红）",
                   ok7 is True and "8.25" in det7, det7)
            _water(st, NOW - 9 * 3600 * 1000)
            ok9, det9 = SC._check_funding_sync(st, now_ms=NOW)
            _check("F1c 水位 9h 前（>8.25h）⇒ 红（真停摆照样抓）",
                   ok9 is False and "停摆" in det9 and "8.25" in det9, det9)

            # ── F4 无指针 + 5m 策略 ⇒ 仍 2h 下限 ──
            print("=== F4 无指针 + 5m 策略 ⇒ 2h 下限 ===")
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(s5)
            ma5, why5 = SC._funding_max_age_s(st)
            _check("F4a 5m 策略上限 = 2h（45min < 下限）",
                   abs(ma5 - 7200) < 1e-6 and "2 小时" in why5 and "5m" in why5,
                   f"{ma5} / {why5}")
            _water(st, NOW - 3 * 3600 * 1000)
            ok53, det53 = SC._check_funding_sync(st, now_ms=NOW)
            _check("F4b 水位 3h 前 ⇒ 红", ok53 is False and "停摆" in det53, det53)

            # ── F2 无指针 + 取不到策略文件 ⇒ 退回 2h（fail-closed） ──
            print("=== F2 无指针 + 引擎视图也取不到 ⇒ 2h 下限 ===")
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(td / "missing_strategy.py")
            maN, whyN = SC._funding_max_age_s(st)
            _check("F2a 上限 = 2h，detail 明说无指针+引擎视图取不到",
                   abs(maN - 7200) < 1e-6 and "2 小时" in whyN and "引擎视图取不到" in whyN,
                   f"{maN} / {whyN}")
            _water(st, NOW - 3 * 3600 * 1000)
            okN3, detN3 = SC._check_funding_sync(st, now_ms=NOW)
            _check("F2b 水位 3h 前 ⇒ 红（fail-closed，不许静默放宽）",
                   okN3 is False and "停摆" in detN3, detN3)
            _water(st, NOW - 1 * 3600 * 1000)
            okN1, detN1 = SC._check_funding_sync(st, now_ms=NOW)
            _check("F2c 水位 1h 前 ⇒ 绿", okN1 is True, detN1)

            # ── F3 有指针 ⇒ 旧路径不变，且指针优先于 env ──
            print("=== F3 有 active_strategy.json ⇒ 旧路径不变 ===")
            os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = str(s4)   # env 是 4h，用来证明指针优先
            ptr = st / "active_strategy.json"
            ptr.write_text(json.dumps({"interval": "5m"}), encoding="utf-8")
            maP5, whyP5 = SC._funding_max_age_s(st)
            _check("F3a 指针 5m（env=4h）⇒ 取指针 2h 下限（指针优先）",
                   abs(maP5 - 7200) < 1e-6 and "周期 5m" in whyP5, f"{maP5} / {whyP5}")
            ptr.write_text(json.dumps({"interval": "4h"}), encoding="utf-8")
            maP4, whyP4 = SC._funding_max_age_s(st)
            _check("F3b 指针 4h ⇒ 8.25h（旧口径逐位不变）",
                   abs(maP4 - 8.25 * 3600) < 1e-6 and "8.25" in whyP4
                   and "周期 4h" in whyP4 and "引擎视图" not in whyP4,
                   f"{maP4} / {whyP4}")
            _water(st, NOW - 7 * 3600 * 1000)
            okP7, detP7 = SC._check_funding_sync(st, now_ms=NOW)
            _check("F3c 指针 4h + 水位 7h 前 ⇒ 绿", okP7 is True, detP7)
            _water(st, NOW - 9 * 3600 * 1000)
            okP9, detP9 = SC._check_funding_sync(st, now_ms=NOW)
            _check("F3d 指针 4h + 水位 9h 前 ⇒ 红", okP9 is False and "停摆" in detP9, detP9)
            ptr.write_text(json.dumps({"interval": "??"}), encoding="utf-8")
            maPB, whyPB = SC._funding_max_age_s(st)
            _check("F3e 指针 interval 读不懂 ⇒ 2h 下限（不回退 env，fail-closed）",
                   abs(maPB - 7200) < 1e-6 and "读不懂" in whyPB, f"{maPB} / {whyPB}")
            _water(st, NOW - 3 * 3600 * 1000)
            okPB, detPB = SC._check_funding_sync(st, now_ms=NOW)
            _check("F3f 坏指针 + 水位 3h 前 ⇒ 红", okPB is False, detPB)
            ptr.write_text("{not json", encoding="utf-8")
            maPJ, whyPJ = SC._funding_max_age_s(st)
            _check("F3g 指针坏 JSON ⇒ 2h 下限", abs(maPJ - 7200) < 1e-6, f"{maPJ} / {whyPJ}")
        finally:
            if old_env is None:
                os.environ.pop("ADATA_CRYPTO_STRATEGY_FILE", None)
            else:
                os.environ["ADATA_CRYPTO_STRATEGY_FILE"] = old_env

    print(f"\n=== 结果：PASS {PASS} / FAIL {FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
