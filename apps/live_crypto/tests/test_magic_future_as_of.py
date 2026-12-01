# -*- coding: utf-8 -*-
"""DEF-20261117-02 回归：执行层**不许执行未来时间戳的决策**（as_of 闸）。

病灶：`targets_from_decisions` 取全表 `max(time)` 当"当前决策"，而策略侧未完成的 4h 桶
也会出行、戳在未来 ⇒ 执行层把"未来桶的中间快照"当目标立即执行（11-14 20:46~23:47 连开 10 腿）。

判据（能变红）：去掉 `as_of_ms` 过滤 ⇒ ⑰a/⑰c 立刻红。
"""
import sys
from pathlib import Path
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402

import live_crypto.magic as M  # noqa: E402

PASS = FAIL = 0


def _check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  {detail}")


def _decisions(path: Path, t_past: pd.Timestamp, t_future: pd.Timestamp) -> Path:
    """两行决策：一行在 past（weight=0.10），一行在 future（weight=0.40 / 平仓 0）。"""
    rows = [
        {"ts_code": "BTCUSDT", "time": t_past, "signal": 1, "weight": 0.10,
         "frac": None, "leverage": 2.0, "stop_px": None},
        {"ts_code": "BTCUSDT", "time": t_future, "signal": 0, "weight": 0.0,
         "frac": None, "leverage": 2.0, "stop_px": None},
    ]
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="asof1702_"))
    t_past = pd.Timestamp("2026-11-14 20:00:00")
    t_future = pd.Timestamp("2026-11-14 23:45:00")
    pq = _decisions(tmp / "dec.parquet", t_past, t_future)
    asof_past = int(t_past.value // 10 ** 6)
    asof_future = int(t_future.value // 10 ** 6)

    print("=== ⑰ as_of 闸：未来戳决策不许被当目标 ===")
    out = M.targets_from_decisions(str(pq), as_of_ms=asof_past)
    _check("⑰a as_of=20:00 ⇒ 只认 20:00 那行（目标 0.10，不是未来那行的平仓 0）",
           abs(float((out["targets"] or {}).get("BTCUSDT", -1)) - 0.10) < 1e-12,
           repr(out.get("targets")))
    _check("⑰b 未来行**计数留痕**（不是静默丢）", out.get("ignored_future_rows"), 1)
    _check("⑰c as_of 记进产物", str(out.get("as_of")), str(t_past))
    _check("⑰d 没有 no_decision_as_of 标记", out.get("no_decision_as_of") is False, repr(out.get("no_decision_as_of")))

    print("=== ⑰ 对照：as_of 推到 23:45 就必须用未来那一行（证明是 as_of 驱动、不是砍掉最后一行）===")
    out2 = M.targets_from_decisions(str(pq), as_of_ms=asof_future)
    _check("⑰e as_of=23:45 ⇒ 目标 = 未来那行的 0（平仓）",
           abs(float((out2["targets"] or {}).get("BTCUSDT", -1))) < 1e-12,
           repr(out2.get("targets")))
    _check("⑰f 该轮 ignored_future_rows = 0", out2.get("ignored_future_rows") == 0, repr(out2.get("ignored_future_rows")))

    print("=== ⑰ as_of 早于所有决策 ⇒ 目标必须为空（fail-closed，不许拿未来当真）===")
    out3 = M.targets_from_decisions(str(pq), as_of_ms=asof_past - 3600_000)
    _check("⑰g 目标为空", (out3.get("targets") or {}) == {}, repr(out3.get("targets")))
    _check("⑰h 显式标 no_decision_as_of", out3.get("no_decision_as_of") is True, repr(out3.get("no_decision_as_of")))
    _check("⑰i 两行都算 future", out3.get("ignored_future_rows") == 2, repr(out3.get("ignored_future_rows")))

    print("=== ⑰ 静态：调用方必须把 bars 的最后一根当 as_of 传进来（漏传 ⇒ 这条红）===")
    src = Path(M.__file__).read_text(encoding="utf-8")
    _check("⑰j `targets_from_decisions(dec_pq, as_of_ms=` 出现在调用点",
           "targets_from_decisions(dec_pq, as_of_ms=_asof_ms)" in src,
           "调用点没传 as_of")
    _check("⑰k as_of 取自 bars 的 time 列最大值",
           '.Timestamp(bars_df["time"].max())' in src, "没从 bars 取 as_of")

    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
