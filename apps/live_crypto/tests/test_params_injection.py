# -*- coding: utf-8 -*-
"""参数注入通道（2026-12-03）的回归：`--params` → `CONFIG["params"]` 本体。

## 为什么需要这条通道

`crypto_lsr_acd_4h` 的信号表是**外置 parquet**，策略文件按契约不许写死绝对路径
（D1 / 自包含契约），`params.signal_path` 缺省是空串、空 ⇒ `bad_args` 拒跑。
容器部署原先只能「改部署副本那一行」——部署件就不再是注册件原字节，`admission`
的 sha 对不上（等于"跑的不是注册的那个策略"）。有了 `--params`，部署件可以
**原字节不动**，路径只在运行期注入。

## 锁死什么（每条都能变红）

* P1 覆盖真的落到 `CONFIG["params"]` 本体（`run_to_parquet` 之前就生效）；
* P2 没传 `params` ⇒ 策略里的默认值原样（证明不是"总是覆盖成什么");
* P3 未知键 ⇒ `BadArgs`（拼错不许静默失效）；
* P4 非 dict ⇒ `BadArgs`；
* P5 `--params` 不是合法 JSON ⇒ rc=2 且不进入轮次；
* P6 `--params` 是合法 JSON 但不是对象 ⇒ rc=2；
* P7 静态锚：`run_round` 的异常分支把 `bad_args` 记成 `ok=False` 并 return（不许吞掉继续交易）。

负例自证（P1）：把 `targets_from_bars` 里那段 `apply_params_override` 删掉 ⇒ P1 红。

跑法：`E:\\A-data\\.venv\\Scripts\\python.exe apps\\live_crypto\\tests\\test_params_injection.py`
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402

import live_crypto.magic as M  # noqa: E402
import strategy.loader as L  # noqa: E402
import strategy.runner as R  # noqa: E402

PASS = FAIL = 0

TINY = '''CONFIG = {"name": "_tiny_params", "market": "crypto", "bars": "crypto:4h",
          "freq": "240min", "period": ["20220101", "20261231"],
          "universe": ["crypto:BTCUSDT"],
          "params": {"weight": 0.1, "leverage": 2.0, "signal_path": "",
                     "strict_coverage": True}}
REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    return ctx.sql_signal("SELECT 'BTCUSDT' AS ts_code, min(time) AS time,"
                          " 1 AS signal, 0.1 AS weight FROM bars GROUP BY 1")
'''


def chk(cond: bool, label: str, got: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  got={got!r}")


def _call(bars, path, tmp, **kw):
    """跑一次 targets_from_bars，返回 (结果, 那一刻策略 CONFIG 的副本)。"""
    seen: dict = {}
    orig = (R.run_to_parquet, M._signal_cols)

    def _fake_run(strat, bars_pq, dec_pq, **_kw):
        seen.update(dict(strat.config.get("params") or {}))
        pd.DataFrame([{"ts_code": "BTCUSDT", "time": T, "signal": 1, "weight": 0.1,
                       "frac": None, "leverage": 2.0, "stop_px": None}]
                     ).to_parquet(dec_pq, index=False)

    R.run_to_parquet = _fake_run
    M._signal_cols = lambda *a, **k: {"weight"}
    try:
        out = M.targets_from_bars(bars, str(path), tmp, allow_short=False, **kw)
    finally:
        R.run_to_parquet, M._signal_cols = orig
    return out, seen


def main() -> int:
    global T
    tmp = Path(tempfile.mkdtemp(prefix="_params_inj_"))
    T = pd.Timestamp("2026-11-30 20:00:00")
    bars = pd.DataFrame({"ts_code": ["BTCUSDT", "BTCUSDT"],
                         "time": [T - pd.Timedelta(minutes=240), T]})
    sp = tmp / "_tiny_params.py"
    sp.write_text(TINY, encoding="utf-8")

    # ── P1 覆盖真的落到 CONFIG["params"] 本体 ──
    out, seen = _call(bars, sp, tmp, params={"signal_path": "/data/sig.parquet",
                                             "weight": 0.42})
    chk(seen.get("signal_path") == "/data/sig.parquet", "P1a signal_path 注入生效", seen)
    chk(abs(float(seen.get("weight") or 0) - 0.42) < 1e-12, "P1b 数值参数注入生效", seen)
    chk((out.get("params_applied") or {}).get("signal_path") == "/data/sig.parquet",
        "P1c 注入留痕进返回值", out.get("params_applied"))

    # ── P2 不传 = 用策略默认值（不是"总是覆盖"） ──
    _, seen2 = _call(bars, sp, tmp)
    chk(seen2.get("signal_path") == "" and abs(float(seen2.get("weight") or 0) - 0.1) < 1e-12,
        "P2 不传 params ⇒ 默认值原样", seen2)

    # ── P3 未知键 ⇒ BadArgs（拼错不许静默失效） ──
    try:
        _call(bars, sp, tmp, params={"signal_pth": "typo.parquet"})
        chk(False, "P3 未知键必须抛 BadArgs", "没抛")
    except L.BadArgs as e:
        chk("signal_pth" in str(e), "P3 未知键抛 BadArgs 且点名键", str(e)[:120])
    except Exception as e:                                  # noqa: BLE001
        chk(False, "P3 未知键必须抛 BadArgs", f"{type(e).__name__}: {e}")

    # ── P4 非 dict ⇒ BadArgs ──
    try:
        L.apply_params_override(L.load(str(sp)), ["not", "a", "dict"])   # type: ignore[arg-type]
        chk(False, "P4 非 dict 必须抛 BadArgs", "没抛")
    except L.BadArgs as e:
        chk("须为 dict" in str(e), "P4 非 dict 抛 BadArgs", str(e)[:120])
    except Exception as e:                                  # noqa: BLE001
        chk(False, "P4 非 dict 必须抛 BadArgs", f"{type(e).__name__}: {e}")

    # ── P5/P6 CLI 解析 fail-closed（进轮次之前就返回 rc=2） ──
    rc5 = M.main(["--params", "{not json", "--json"])
    chk(rc5 == 2, "P5 非法 JSON ⇒ rc=2", rc5)
    rc6 = M.main(["--params", "[1,2]", "--json"])
    chk(rc6 == 2, "P6 非对象 JSON ⇒ rc=2", rc6)

    # ── P7 静态锚：run_round 必须把参数字典**传下去**，且 BadArgs 分支不许继续交易 ──
    src = Path(M.__file__).read_text(encoding="utf-8")
    chk("params=params" in src, "P7a run_round 把 params 传给 targets_from_bars", "")
    chk("except BadArgs as e:" in src and 'code="bad_args"' in src,
        "P7b BadArgs ⇒ ok=False/code=bad_args（不静默按默认参数交易）", "")

    print(f"\n==> {'PASS' if FAIL == 0 else 'FAIL'} {PASS} PASS / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
