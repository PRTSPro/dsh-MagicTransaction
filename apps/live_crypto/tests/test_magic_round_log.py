# -*- coding: utf-8 -*-
r"""test_magic_round_log.py —— `magic_rounds.jsonl` 的**留存上限**回归（老板 2026-11-13 拍板项 ③）。

跑法：`%PY% apps\live_crypto\tests\test_magic_round_log.py`

## 为什么要有这个文件

轮明细 `magic_rounds.jsonl` 只留 `magic.ROUND_LOG_MAX` 条（滚动截断）。旧值 **500 轮** × 15m 执行 bar
= 125h ≈ **5.2 天** ≈ 31 个 4h 决策点 —— 这带来两个**已经发生**的后果：

1. `selfcheck` 的 C11 红线是 **73 个 4h 点**，比整个窗口还长 ⇒ 红档**结构性不可达**
   （2026-11-12 实测：真实空窗 36 点、C11 只报 31 点且称"判据未触发"，见 `idle.py`）；
2. **11-08 之前的事实性复盘全被截断**（`工作区\R5E十月以来回测对照_20261113\报告.md` §9.1）。

⇒ 2026-11-13 把上限提到 **2000 轮**（15m ⇒ 500h ≈ 20.8 天 ≈ **125 个 4h 点** ≥ 73）。
`idle.py` 的跨轮次水位仍然保留 —— 上限只管"窗口有多长"，水位管"改名/清文件/换容器也抹不掉"。

## 判据取向（改回去必红）

| 用例 | 把哪一处改回去会红 |
|:--|:--|
| `T1_cap_is_2000` | `ROUND_LOG_MAX` 改回 500 |
| `T2_window_covers_c11_red_line` | 同上（500 轮 ⇒ 31.25 点 < 73） |
| `T3_rolling_truncation` | `lines[-ROUND_LOG_MAX:]` 切片被删/被改成 `lines` |
| `T4_old_lines_not_rewritten` | 写盘改成"重新序列化旧行"或加新字段回填旧行 |
| `T5_truncation_keeps_valid_json` | 按字节截断（会把某行切成半截 JSON） |
| `T6_lookback_matches_cap` | `selfcheck.IDLE_LOOKBACK_ROUNDS` 比上限小（读不到满窗） |
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from apps.live_crypto import magic, selfcheck  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" —— {detail}" if detail else ""))


#: 执行 bar 宽（`magic` 写轮明细的节奏）与 C11 的决策点宽（R5E `grid_hours=4`）
BAR_MIN = 15.0
POINT_MIN = 240.0


def _out(gross: float = 0.0) -> dict:
    """本轮 out 的最小形状（够 `_append_round_log` 跑完，且**不构成业务动作**）。"""
    return {"strategy": "x", "targets": {}, "gross": gross, "exec": {},
            "targets_absent": {"symbols": []}, "targets_expired": {"symbols": []},
            "protective_stops": {"enabled": False}}


def _seed(d: Path, n: int) -> list[str]:
    """铺 `n` 行**可辨认**的旧明细，返回其原始文本（用于判"旧行不被重写"）。"""
    lines = [json.dumps({"ts": f"2026-01-01T00:{i % 60:02d}:00", "gross": 0.0,
                         "seq": i, "strategy": "x"}, ensure_ascii=False) for i in range(n)]
    (d / "magic_rounds.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines


def T1_cap_is_2000() -> None:
    print("\n[T1 新上限生效]")
    check("T1_cap_is_2000", magic.ROUND_LOG_MAX == 2000,
          f"ROUND_LOG_MAX={magic.ROUND_LOG_MAX}（老板 2026-11-13 拍板：500 ⇒ 2000）")


def T2_window_covers_c11_red_line() -> None:
    print("\n[T2 观测窗必须盖住 C11 红线]")
    hours = magic.ROUND_LOG_MAX * BAR_MIN / 60.0
    points = hours * 60.0 / POINT_MIN
    check("T2_window_covers_c11_red_line", points >= selfcheck.IDLE_RED_POINTS,
          f"窗口 {magic.ROUND_LOG_MAX} 轮 × {BAR_MIN:g}m = {hours:.0f}h ≈ {points:.1f} 个 4h 点"
          f" < 红线 {selfcheck.IDLE_RED_POINTS:g} ⇒ 红档结构性不可达")


def T3_rolling_truncation() -> None:
    print("\n[T3 滚动截断仍生效]")
    d = Path(tempfile.mkdtemp(prefix="roundlog_cap_"))
    old = _seed(d, magic.ROUND_LOG_MAX + 7)          # 已经超 7 行
    magic._append_round_log(d, _out(), cur_bar_ms=0, exec_on=True, dry_run=False)
    lines = (d / "magic_rounds.jsonl").read_text(encoding="utf-8").splitlines()
    check("T3_rolling_truncation", len(lines) == magic.ROUND_LOG_MAX,
          f"行数={len(lines)} ≠ 上限 {magic.ROUND_LOG_MAX}")
    check("T3_new_line_is_last", json.loads(lines[-1]).get("strategy") == "x"
          and "seq" not in json.loads(lines[-1]), "末行不是本轮新记录")
    # 掉的是**最老的 8 行**（7 行超限 + 本轮新加的 1 行），留存的第一行应是 old[8]
    check("T3_drops_oldest", lines[0] == old[8], f"首行={lines[0][:60]} ≠ old[8]={old[8][:60]}")

    # 再追加一次，仍然是上限（不是"只截一次"）
    magic._append_round_log(d, _out(), cur_bar_ms=0, exec_on=True, dry_run=False)
    lines2 = (d / "magic_rounds.jsonl").read_text(encoding="utf-8").splitlines()
    check("T3_cap_still_holds_after_second_append", len(lines2) == magic.ROUND_LOG_MAX,
          f"行数={len(lines2)}")


def T4_old_lines_not_rewritten() -> None:
    print("\n[T4 旧行不被重写]")
    d = Path(tempfile.mkdtemp(prefix="roundlog_keep_"))
    old = _seed(d, 3)
    magic._append_round_log(d, _out(), cur_bar_ms=0, exec_on=True, dry_run=False)
    lines = (d / "magic_rounds.jsonl").read_text(encoding="utf-8").splitlines()
    check("T4_old_lines_not_rewritten", lines[:3] == old,
          f"前 3 行变了：{lines[:1]} vs {old[:1]}")
    check("T4_append_only_one_line", len(lines) == 4, f"行数={len(lines)}")


def T5_truncation_keeps_valid_json() -> None:
    print("\n[T5 截断后每行仍是合法 JSON（不是按字节切）]")
    d = Path(tempfile.mkdtemp(prefix="roundlog_json_"))
    _seed(d, magic.ROUND_LOG_MAX + 1)
    magic._append_round_log(d, _out(), cur_bar_ms=0, exec_on=True, dry_run=False)
    raw = (d / "magic_rounds.jsonl").read_text(encoding="utf-8")
    lines = raw.splitlines()
    ok = True
    bad = ""
    for i, ln in enumerate(lines):
        try:
            json.loads(ln)
        except ValueError as e:                       # noqa: PERF203
            ok = False
            bad = f"第 {i} 行解析失败：{e}"
            break
    check("T5_truncation_keeps_valid_json", ok, bad)
    check("T5_file_ends_with_newline", raw.endswith("\n"), "末行没有换行符")


def T6_lookback_matches_cap() -> None:
    print("\n[T6 selfcheck 的回看深度覆盖得了上限]")
    check("T6_lookback_matches_cap", selfcheck.IDLE_LOOKBACK_ROUNDS >= magic.ROUND_LOG_MAX,
          f"IDLE_LOOKBACK_ROUNDS={selfcheck.IDLE_LOOKBACK_ROUNDS} < 上限 {magic.ROUND_LOG_MAX}")


def main() -> int:
    T1_cap_is_2000()
    T2_window_covers_c11_red_line()
    T3_rolling_truncation()
    T4_old_lines_not_rewritten()
    T5_truncation_keeps_valid_json()
    T6_lookback_matches_cap()
    print(f"\n== {PASS} PASS / {FAIL} FAIL ==")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
