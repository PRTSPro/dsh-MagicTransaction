# -*- coding: utf-8 -*-
r"""test_monitor_anchor.py —— 持仓锚点 / 漏 bar / 日志轮转的回归（2026-11-18）。

跑法：`%PY% apps\live_crypto\tests\test_monitor_anchor.py`
（`apps\live_crypto\tests\run_all.py` 自动收编 ⇒ 门禁「加密实盘测试」域会跑它）

## 为什么要有这个文件（老板 2026-11-18 原话）

> 「AKEUSDT 这个已经连续出现几次了，每次出现还都会刷新不同的参考价格，
>   似乎这个实盘信号没有锚点吗」

参考价 = 最新已收盘 bar 的 close（每 4h 换一次），它**不是开仓价**。只看方向+敞口+参考价，
回答不了「这仓从哪来、拿了多久、还剩多久」。本文件把锚点口径钉死：

* 开仓 bar = 决策表里 signal 由 0/反向变成当前方向的**第一根**；
* 开仓价 = 该 bar 的**下一根** bar 开盘价（策略语义：次根开盘进场）；
* 已持有 = 入场 bar 到最新 bar **跨过的根数**（入场当根 = 0）；剩余 = `hold_bars − 1 − 已持有`；
* 到期 = 开仓 bar + `(hold_bars − 1)` 根（= 信号 bar + `hold_bars` 根，**单段口径**）。

🔴 2026-11-20 修正（DEF-20261103-19，「声明/展示/行为三处对齐」）：
* **已持有少算 1 根是错的**：入场在「信号 bar 的下一根」开盘 ⇒ 跨度 = `len(times) − 2 − i`。旧断言
  写 `held_bars == 1`（`len−1−i`）把「信号 bar → 最新 bar」当成已持有 ⇒ **旧口径本身是错的**
  （实盘 AKEUSDT 显示"持有 40/40"而真值 39）。`remaining` 的数值恰好不变（`hold − k`），
  故只 held 变、remaining/expiry 不动。
* **`hold_bars` 不是持仓上限**：策略在 `CONFIG.params` 声明 `exit_semantics="span_union"` 时
  （连续触发按 span 并集叠加），剩余/到期**不可知** ⇒ 一律给 `null`，另给 `first_span_expiry_bar`；
  未声明的策略文案与字段**一律照旧**（向后兼容）。

同时钉住两件开发期修的缺陷：

* **停机漏 bar**：监测是滚动窗口重放，停机 3 根再启动时当前目标仍对，但中间的开仓事件
  必须被 `_gap_block` 显式列出来（否则老板以为"策略一直没动"）；
* **monitor.jsonl 无轮转**：超过 64MB 归档，且轮转不能丢"开/平/加/减"的上一轮参照
  （`monitor_prev.json` 每轮原子写）。

## 判据取向（改回去必红）

| 用例 | 把哪一处改回去会红 |
|:--|:--|
| `T1_entry_and_hold` | 开仓 bar 取成"信号 bar 本身" / 开仓价取成参考价 / 已持有又按 `len−1−i` 多算 1 根 |
| `T2_short_pnl_sign` | 做空盈亏符号算反 |
| `T3_pending_entry` | 最新 bar 刚出信号却报"已持有" |
| `T4_truncated_window` | 窗口外开仓不标 `≥`（把"至少拿了 N 根"报成精确值）/ 已持有多算 1 根 |
| `T5_interval_alias` | `240min` 别名没归一 ⇒ 锚点整块静默失败 |
| `T6_zero_target_skipped` | 零目标也造锚点 |
| `T7_gap_missed_bars` | 停机跳过 2 根 bar 不报 / 漏掉期间的开仓事件 |
| `T8_gap_prev_reset` | 切策略后仍拿旧策略目标算漏 bar |
| `T9_rotate_jsonl` | 日志无限增长 / 轮转后原文件还在 |
| `T10_count_jsonl` | 重启后 `rounds` 不续历史计数 |
| `T11_orders_block_carries_anchor` | 操作单的 positions 行没带 anchor |
| `T12_warmup_with_hold` | 窗口只取 `min_bars` 根（事件 bar 的 rn 会随窗口滑动掉出门槛 ⇒ 已开仓被凭空平掉） |
| `T14_span_union_exit_text` | 声明了 span_union 仍写"最长持有 N 根"（硬上限）/ 未声明的策略被改了话术 |
| `T15_span_union_anchor_unknown` | span_union 仍给"剩 0 根 / 到期 = 首段到期"（把可续期的上限报成硬上限） |
| `T16_held_no_plus_one` | 已持有再按 `len−1−i` 多算 1 根（held+remaining 不再等于 hold−1） |
| `T17_orders_basis_span_union` | 操作单 basis 仍写死 `ANCHOR_BASIS`（页面看不到"剩余/到期不可知"的原因） |
| `T18_exit_state_hook_real_values` | 策略给了真实出场点却被忽略（仍用 hold_bars 假上限）/ `trigger_px` 取成"最先跌破"那条 |
| `T19_exit_state_fail_closed` | 钩子抛异常/缺列/缺失时编个价位出来（should be `ok:false` + 原因） |
| `T20_exit_state_empty_fail_closed` | 空表当成"没持仓"或回退假上限（真策略 + 不足 min_bars 的 bars 实测） |
| `T21_exit_state_runner_protocol` | 策略文件里出现 `import`（门禁④ 策略自包含判红）/ runner 没注入 / 缺 runner 不抛 |
| `T22_per_leg_exit_text` | 多腿合一被套上单腿话术（出现「最长持有 N 根」）/ 各腿上限没列 / `lb_hold_bars=0` 被写成 0 根 |
| `T23_per_leg_exit_state_not_applicable` | 设计性缺失被渲染成"算失败"（`not_applicable` 缺失或 `error` 出现）/ 每标 `ok` 契约被改 |
| `T24_per_leg_anchor_unknown` | 拿某条腿的 `hold_bars` 顶替合并仓的剩余/到期（必须 None）/ 逐腿上限丢失 |
| `T25_orders_basis_per_leg` | basis 里出现「真实出场点未计算出」（假故障）/ 未声明语义的老策略文案被改（向后兼容） |
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd  # noqa: E402

from apps.live_crypto import bars_cache as bc  # noqa: E402
from apps.live_crypto import monitor  # noqa: E402

PASS = FAIL = 0
BASE = datetime(2026, 11, 18, 0, 0)          # UTC naive，4h 栅格同时对齐 5m
BAR_H = 4


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name}  {detail}")


def _times(n: int) -> list[datetime]:
    return [BASE + timedelta(hours=BAR_H * i) for i in range(n)]


def _ms(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)


def make_state(root: Path, signals: list[int], opens: list[float], closes: list[float],
               code: str = "AAA") -> Path:
    """造一份最小的 state：dec_magic.parquet（决策）+ bars_cache_4h.parquet（开/收盘）。"""
    state = root / "state"
    (state / "magic_work").mkdir(parents=True, exist_ok=True)
    t = _times(len(signals))
    pd.DataFrame({
        "ts_code": [code] * len(t), "time": t, "signal": signals,
        "frac": [0.1] * len(t), "leverage": [2.0] * len(t),
        "action": ["hold"] * len(t), "note": [None] * len(t),
    }).to_parquet(state / "magic_work" / "dec_magic.parquet", index=False)
    pd.DataFrame({
        "ts_code": [code] * len(t), "time": t,
        "open": opens, "high": [max(o, c) for o, c in zip(opens, closes)],
        "low": [min(o, c) for o, c in zip(opens, closes)], "close": closes,
        "vol": [1.0] * len(t), "amount": [100.0] * len(t),
    }).to_parquet(bc.cache_path(state, "4h"), index=False)
    return state


def main() -> int:
    print("=== test_monitor_anchor ===")

    # T1 开仓 bar/开仓价/持有/剩余/到期
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, 1, 1], [100, 101, 102, 103], [100.5, 101.5, 102.5, 103.5])
        a = monitor._anchor_block(st, "4h", {"AAA": 0.1}, {"hold_bars": 3})
        row = (a.get("by_symbol") or {}).get("AAA") or {}
        check("T1_entry_and_hold",
              a.get("available") is True and row.get("state") == "held"
              and row.get("entry_bar") == "2026-11-18 12:00:00"
              and row.get("entry_px") == 103.0
              # 🔴 2026-11-20：held 从 1 改成 0 —— 入场就在最新那根 bar 的**开盘**
              #    （信号 bar 08:00 的下一根 12:00 开盘成交）⇒ 「入场 bar 到最新 bar 跨过的根数」= 0。
              #    旧断言 1（`len − 1 − i`）把**信号 bar**也算进持有期 ⇒ 页面自述口径为假（DEF-20261103-19）。
              #    remaining 不变（旧式 `hold − k` 与新式 `hold − 1 − held` 在 k=held+1 时同值），
              #    所以这里只有 held 变、remaining/expiry/pnl 全不动 —— 正是"只修显示 +1"的证据。
              and row.get("held_bars") == 0
              and row.get("remaining_bars") == 2
              and row.get("expiry_bar") == "2026-11-18 20:00:00"
              and row.get("pnl_pct") == 0.49,
              f"got={row}")

    # T2 做空盈亏符号：entry 95 → latest 90 应是 +5.26%
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, -1, -1], [100, 101, 100, 95], [100, 101, 100, 90])
        row = (monitor._anchor_block(st, "4h", {"AAA": -0.1}, {"hold_bars": 3})
               .get("by_symbol") or {}).get("AAA") or {}
        check("T2_short_pnl_sign", row.get("entry_px") == 95.0 and row.get("pnl_pct") == 5.26,
              f"got={row}")

    # T3 最新 bar 才出信号 ⇒ pending_entry（还没有入场价）
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, 1], [100, 101, 102], [100, 101, 102])
        row = (monitor._anchor_block(st, "4h", {"AAA": 0.1}, {"hold_bars": 3})
               .get("by_symbol") or {}).get("AAA") or {}
        check("T3_pending_entry",
              row.get("state") == "pending_entry" and row.get("entry_bar") is None
              and row.get("entry_px") is None and row.get("held_bars") == 0,
              f"got={row}")

    # T4 窗口第一根就是信号 ⇒ truncated（至少拿了 N 根，不是精确值）
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [1, 1, 1], [100, 101, 102], [101, 102, 103])
        row = (monitor._anchor_block(st, "4h", {"AAA": 0.1}, {"hold_bars": 40})
               .get("by_symbol") or {}).get("AAA") or {}
        check("T4_truncated_window",
              row.get("truncated") is True and row.get("state") == "held_truncated"
              # 🔴 2026-11-20：held 从 2 改成 1（同上 +1 偏差）。窗口第一根就是信号 ⇒
              #    入场 bar = 第 2 根（04:00 开盘 101），最新 bar = 第 3 根（08:00）⇒ 跨过 1 根。
              and row.get("held_bars") == 1 and row.get("entry_px") == 101.0,
              f"got={row}")

    # T5 周期别名：240min 必须收敛成 4h（否则 bars_cache 抛 ValueError，锚点整块失败）
    check("T5_interval_alias",
          monitor._interval_label("240min") == "4h"
          and monitor._bar_ms_of("240min") == 4 * 3600 * 1000
          and monitor._bar_ms_of("4h") == 4 * 3600 * 1000
          and monitor._bar_ms_of("nope") == 0,
          f"label={monitor._interval_label('240min')} ms={monitor._bar_ms_of('240min')}")

    # T6 零目标不造锚点
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, 1], [100, 101, 102], [100, 101, 102])
        a = monitor._anchor_block(st, "4h", {"AAA": 0.0}, {"hold_bars": 3})
        check("T6_zero_target_skipped",
              a.get("available") is False and not (a.get("by_symbol") or {}),
              f"got={a}")

    # T7 停机漏 bar：prev=b0、cur=b3 ⇒ 跳过 2 根；b1 的 0→+1 是漏掉的开仓事件
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 1, 0, 0], [100, 101, 102, 103], [100, 101, 102, 103])
        prev = {"strategy": "s1", "bar": "2026-11-18T00:00:00",
                "bar_open_ms": _ms(BASE), "targets": {}}
        res = {"cur_bar": {"open_ms": _ms(BASE + timedelta(hours=12)),
                           "iso": "2026-11-18T12:00:00"}}
        g = monitor._gap_block(prev, res, st, "4h", "s1")
        hit = [e for e in (g.get("missed_entries") or []) if e.get("symbol") == "AAA"]
        check("T7_gap_missed_bars",
              g.get("missed_bars") == 2 and len(hit) == 1
              and hit[0].get("signal") == 1 and hit[0].get("prev_signal") == 0,
              f"got={g}")

    # T8 切策略 ⇒ prev_reset，不拿旧策略目标算漏 bar
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 1, 0, 0], [100, 101, 102, 103], [100, 101, 102, 103])
        prev = {"strategy": "other", "bar": "2026-11-18T00:00:00",
                "bar_open_ms": _ms(BASE), "targets": {"AAA": 0.2}}
        res = {"cur_bar": {"open_ms": _ms(BASE + timedelta(hours=12)),
                           "iso": "2026-11-18T12:00:00"}}
        g = monitor._gap_block(prev, res, st, "4h", "s1")
        check("T8_gap_prev_reset",
              g.get("prev_reset") is True and not (g.get("missed_entries") or []),
              f"got={g}")

    # T9 日志轮转：超过阈值就归档，原文件消失
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p = root / "monitor.jsonl"
        p.write_text("\n".join(['{"n":%d}' % i for i in range(20)]) + "\n", encoding="utf-8")
        rot = monitor._rotate_jsonl(p, root / "archive", max_bytes=50, keep=1)
        arch = list((root / "archive").glob("monitor-*.jsonl"))
        check("T9_rotate_jsonl",
              bool(rot and rot.get("rotated")) and not p.exists() and len(arch) == 1,
              f"rot={rot} exists={p.exists()} arch={len(arch)}")

    # T10 行数统计（重启后 rounds 续历史）
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "x.jsonl"
        p.write_text('{"a":1}\n{"a":2}\n{"a":3}\n', encoding="utf-8")
        check("T10_count_jsonl", monitor._count_jsonl(p) == 3, f"got={monitor._count_jsonl(p)}")

    # T11 操作单 positions 行带 anchor（页面「持有锚点」列的数据源）
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, 1, 1], [100, 101, 102, 103], [100.5, 101.5, 102.5, 103.5])
        res = {"ok": True, "interval": "4h", "strategy": "s1",
               "targets": {"AAA": 0.1}, "targets_expired": {}, "targets_absent": {},
               "cur_bar": {"open_ms": _ms(BASE + timedelta(hours=12)),
                           "iso": "2026-11-18T12:00:00"}}
        o = monitor.orders_block(res=res, state_dir=st, params={"hold_bars": 3},
                                 blocked=None, prev_targets={})
        pos = (o.get("positions") or [{}])[0]
        check("T11_orders_block_carries_anchor",
              (o.get("anchor") or {}).get("available") is True
              and (pos.get("anchor") or {}).get("entry_px") == 103.0,
              f"anchor={pos.get('anchor')}")

    # T12 窗口要留 hold 余量：只给 min_bars 根时，事件 bar 的 rn 会随窗口滑动掉到门槛下
    #     ⇒ 已开仓位被"凭空平掉"（2026-11-19 AKEUSDT 实测）。warmup_with_hold 必须补 hold+2。
    _w = bc.warmup_with_hold(2400, {"min_bars": 2400, "hold_bars": 40})
    _need = bc.need_for_live("4h", warmup_bars=_w)
    check("T12_warmup_with_hold",
          _w == 2442 and _need.get("min_bars") == 2442
          and bc.warmup_with_hold(60, {"min_bars": 0, "hold_bars": 40}) == 60,
          f"warmup={_w} need={_need.get('min_bars')}")

    # T13 浮盈按**每轮现价**算（老板 2026-11-19 要求「按频率」）：给了 live_px 就用现价，
    #     没给才退回 bar 收盘价；两种口径都要在字段里标明，不能混着不吭声。
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, 1, 1], [100, 101, 102, 103], [100.5, 101.5, 102.5, 103.5])
        row_live = (monitor._anchor_block(st, "4h", {"AAA": 0.1}, {"hold_bars": 3},
                                          live_px={"AAA": 110.0},
                                          live_ts="2026-11-18T13:05:00Z")
                    .get("by_symbol") or {}).get("AAA") or {}
        row_bar = (monitor._anchor_block(st, "4h", {"AAA": 0.1}, {"hold_bars": 3})
                   .get("by_symbol") or {}).get("AAA") or {}
        check("T13_pnl_uses_live_price",
              row_live.get("pnl_src") == "ticker" and row_live.get("pnl_px") == 110.0
              and row_live.get("pnl_pct") == 6.8
              and row_live.get("pnl_ts") == "2026-11-18T13:05:00Z"
              and row_bar.get("pnl_src") == "bar_close" and row_bar.get("pnl_pct") == 0.49,
              f"live={row_live} bar={row_bar}")

    # ── T14–T19：DEF-20261103-19「声明 / 展示 / 行为三处对齐」（2026-11-20）─────────────
    # 背景：老板 2026-11-20 令「既然续杯这套逻辑更好，那就把策略的声明、监控展示、策略本身对齐」，
    #   19:59 又补一句「当然要给出的是真实出场点啊」。行为一行不改（改一仓一 span 会 −581.51pp），
    #   改的是**话术**与**展示**：hold_bars 是单段上限、真实出场点由策略自己的钩子算。
    SPAN_PARAMS = {"hold_bars": 40, "tp": 0.12, "sl": 0.20, "bars_per_day": 6.0,
                   "exit_semantics": "span_union", "exit_semantics_ref": "DEF-20261103-19"}

    # T14 声明了 span_union ⇒ 文案必须是「单段持有上限」；没声明的策略文案一字不动
    ex_span = monitor._exit_rules(SPAN_PARAMS) or {}
    ex_legacy = monitor._exit_rules({"hold_bars": 40, "bars_per_day": 6.0}) or {}
    check("T14_span_union_exit_text",
          "单段持有上限 40 根" in str(ex_span.get("text"))
          and "连续触发" in str(ex_span.get("text"))
          and "最长持有" not in str(ex_span.get("text"))
          and "DEF-20261103-19" in str(ex_span.get("basis"))
          and "不是持仓上限" in str(ex_span.get("basis"))
          and ex_span.get("hold_limit_scope") == "per_segment"
          # 向后兼容：其他策略（没声明该键）必须还是老话术
          and str(ex_legacy.get("text")) == "最长持有 40 根（≈6.67 天）"
          and "exit_semantics" not in ex_legacy,
          f"span={ex_span.get('text')!r} legacy={ex_legacy.get('text')!r}")

    # T15 span_union 且**没有**真实出场点（无钩子）⇒ 剩余/到期一律 null + 明说原因，
    #     绝不回退成 "剩 0 根 / 到期 = 首段到期"（那正是硬上限误导）
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, 1, 1], [100, 101, 102, 103], [100.5, 101.5, 102.5, 103.5])
        a = monitor._anchor_block(st, "4h", {"AAA": 0.1}, SPAN_PARAMS,
                                  exit_state={"hook": None, "by_symbol": {}})
        row = (a.get("by_symbol") or {}).get("AAA") or {}
        check("T15_span_union_anchor_unknown",
              row.get("remaining_bars") is None and row.get("expiry_bar") is None
              and row.get("first_span_expiry_bar") == "2026-11-25 00:00:00"
              and row.get("hold_limit_scope") == "per_segment"
              and row.get("exit_state_ok") is False
              and bool(row.get("exit_state_error"))
              and "span_union" in str(a.get("basis")),
              f"got={row}")

    # T16 已持有不得 +1：held + remaining == hold_bars − 1（两者同源，跨度不含入场那一根）
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, 1, 1, 1, 1], [100, 101, 102, 103, 104, 105],
                        [100, 101, 102, 103, 104, 105])
        row = (monitor._anchor_block(st, "4h", {"AAA": 0.1}, {"hold_bars": 3})
               .get("by_symbol") or {}).get("AAA") or {}
        h, rem = row.get("held_bars"), row.get("remaining_bars")
        check("T16_held_no_plus_one",
              (h, rem) == (2, 0) and (h + rem) == 3 - 1,
              f"got=held={h} remaining={rem}（旧口径会给 3/0 ⇒ 和 = 3 ≠ hold−1）")

    # T17 操作单 basis 必须带 span_union 的说明（页面「怎么卖」不能只写单段上限）
    with tempfile.TemporaryDirectory() as td:
        st = make_state(Path(td), [0, 0, 1, 1], [100, 101, 102, 103], [100.5, 101.5, 102.5, 103.5])
        res = {"ok": True, "interval": "4h", "strategy": "s1",
               "targets": {"AAA": 0.1}, "targets_expired": {}, "targets_absent": {},
               "cur_bar": {"open_ms": _ms(BASE + timedelta(hours=12)),
                           "iso": "2026-11-18T12:00:00"}}
        o = monitor.orders_block(res=res, state_dir=st, params=SPAN_PARAMS,
                                 blocked=None, prev_targets={})
        pos = (o.get("positions") or [{}])[0]
        check("T17_orders_basis_span_union",
              "span_union" in str(o.get("basis")) and "不是持仓上限" in str(o.get("basis"))
              and (pos.get("anchor") or {}).get("remaining_bars") is None
              and str((o.get("exit") or {}).get("text")).startswith("止盈 12.00% · 止损 20.00% · 单段持有上限"),
              f"basis={str(o.get('basis'))[:120]}… exit={((o.get('exit') or {}).get('text'))!r}")

    # T18 真实出场点（老板 19:59）：策略钩子给了就用真实值 —— trigger_px / cover_end / alive_spans
    #     口径：cover_end_bar = last_bar + bars_to_cover_end×4h；trigger_px（做空）= 所有存活 span
    #     止盈线的**最低**那条（跌破它才会全平）；first_breach_px = 最高的那条（只平部分段）。
    def _write_strategy(root: Path, body: str) -> Path:
        p = root / "fake_strategy.py"
        p.write_text(body, encoding="utf-8")
        return p

    HOOK_OK = '''
import pandas as pd
def exit_state(bars, params):
    return pd.DataFrame([{
        "ts_code": "AAA", "last_rn": 4, "last_bar": pd.Timestamp("2026-11-18 12:00:00"),
        "alive_spans": 3, "cover_end_rn": 9, "first_ev_rn": 2, "distinct_entries": 3,
        "bars_to_cover_end": 5, "tp_px_min": 90.0, "tp_px_max": 95.0,
        "sl_px_min": 110.0, "sl_px_max": 120.0}])
'''
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = make_state(root, [0, 0, -1, -1], [100, 101, 102, 103], [101, 102, 103, 104])
        # 引擎本轮真正用的 bars（rn 编号与横截面广度同源）—— 钩子拿的就是它
        bc.load(bc.cache_path(st, "4h")).to_parquet(st / "magic_work" / "bars_magic.parquet",
                                                    index=False)
        sp = _write_strategy(root, HOOK_OK)
        xs = monitor._exit_state_block(strategy_path=sp, state_dir=st, interval="4h",
                                       params=SPAN_PARAMS, targets={"AAA": -0.1})
        row = (xs.get("by_symbol") or {}).get("AAA") or {}
        res = {"ok": True, "interval": "4h", "strategy": "s1",
               "targets": {"AAA": -0.1}, "targets_expired": {}, "targets_absent": {},
               "cur_bar": {"open_ms": _ms(BASE + timedelta(hours=12)),
                           "iso": "2026-11-18T12:00:00"}}
        o = monitor.orders_block(res=res, state_dir=st, params=SPAN_PARAMS, blocked=None,
                                 prev_targets={}, strategy_path=sp)
        pos = (o.get("positions") or [{}])[0]
        anc = pos.get("anchor") or {}
        es = pos.get("exit_state") or {}
        check("T18_exit_state_hook_real_values",
              xs.get("hook") == "exit_state" and xs.get("available") is True
              and row.get("trigger_px") == 90.0 and row.get("first_breach_px") == 95.0
              and row.get("alive_spans") == 3 and row.get("remaining_bars") == 5
              and row.get("cover_end_bar") == "2026-11-19 08:00:00"
              # 锚点必须改用真实值（不再 null、更不是 hold_bars 假上限）
              and anc.get("remaining_bars") == 5
              and anc.get("expiry_bar") == "2026-11-19 08:00:00"
              and anc.get("trigger_px") == 90.0 and anc.get("exit_state_ok") is True
              and es.get("ok") is True and es.get("trigger_px") == 90.0,
              f"xs={row} anchor={anc} exit_state={es}")

    # T19 fail-closed 三种：钩子抛异常 / 返回缺列 / 策略压根没有钩子 —— 都不许编价位
    HOOK_RAISE = '''
def exit_state(bars, params):
    raise RuntimeError("boom")
'''
    HOOK_MISSING_COLS = '''
import pandas as pd
def exit_state(bars, params):
    return pd.DataFrame([{"ts_code": "AAA"}])
'''
    NO_HOOK = '''
CONFIG = {"name": "fake"}
'''
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = make_state(root, [0, 0, -1, -1], [100, 101, 102, 103], [101, 102, 103, 104])
        bc.load(bc.cache_path(st, "4h")).to_parquet(st / "magic_work" / "bars_magic.parquet",
                                                    index=False)
        got = {}
        for tag, body in (("raise", HOOK_RAISE), ("cols", HOOK_MISSING_COLS), ("none", NO_HOOK)):
            p = root / f"{tag}.py"
            p.write_text(body, encoding="utf-8")
            got[tag] = monitor._exit_state_block(strategy_path=p, state_dir=st, interval="4h",
                                                 params=SPAN_PARAMS, targets={"AAA": -0.1})
        r_raise = (got["raise"].get("by_symbol") or {}).get("AAA") or {}
        r_cols = (got["cols"].get("by_symbol") or {}).get("AAA") or {}
        check("T19_exit_state_fail_closed",
              r_raise.get("ok") is False and "抛异常" in str(r_raise.get("error"))
              and r_cols.get("ok") is False and "缺列" in str(r_cols.get("error"))
              and got["none"].get("hook") == "absent"
              and (got["none"].get("available") is False),
              f"raise={r_raise.get('error')!r} cols={r_cols.get('error')!r} "
              f"none={got['none'].get('hook')}")

    # T20 空结果（钩子跑了但没有存活 span，例如仓已全平）也必须 fail-closed，且不许回退假上限
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = make_state(root, [0, 0, -1, -1], [100, 101, 102, 103], [101, 102, 103, 104])
        bc.load(bc.cache_path(st, "4h")).to_parquet(st / "magic_work" / "bars_magic.parquet",
                                                    index=False)
        # 真策略文件：只有 4 根 fake bars ⇒ min_bars 门槛不过 ⇒ 空表（与线上"仓已平"同形态）
        real = (Path(__file__).resolve().parents[2]
                / "strategy" / "examples" / "crypto" / "_retired" / "crypto_bear_rally_fade_4h_d1_2x.py")
        real_params = dict((monitor._strategy_module(real).CONFIG or {}).get("params") or {})
        xs = monitor._exit_state_block(strategy_path=real, state_dir=st, interval="4h",
                                       params=real_params, targets={"AAA": -0.1})
        row = (xs.get("by_symbol") or {}).get("AAA") or {}
        a = monitor._anchor_block(st, "4h", {"AAA": -0.1}, real_params, exit_state=xs)
        anc = (a.get("by_symbol") or {}).get("AAA") or {}
        check("T20_exit_state_empty_fail_closed",
              xs.get("hook") == "exit_state" and xs.get("available") is False
              and row.get("ok") is False and "空表" in str(row.get("error"))
              and anc.get("remaining_bars") is None and anc.get("expiry_bar") is None,
              f"xs_why={xs.get('why')!r} row={row} anchor_rem={anc.get('remaining_bars')}")

    # T21 runner 协议（2026-11-20 20:09 门禁「策略契约」④ 判红后补）：策略文件**运行期零 import**
    #     （老板 2026-11-02 硬约束，部署时不带第三方包）⇒ 策略只出 SQL，执行器由监控注入。
    #     ① 钩子声明 `runner` 形参 ⇒ 必须收到可调用 runner，且用它的返回；② 真策略文件里
    #     一个 import 都不许有（AST 扫描）；③ 声明了 runner 但拿到 None ⇒ 直接抛（fail-closed）。
    HOOK_RUNNER = '''
def exit_state(bars, params, runner=None):
    assert callable(runner), "runner 必须由调用方注入"
    return runner("SELECT 1 AS ts_code", bars)
'''
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = make_state(root, [0, 0, -1, -1], [100, 101, 102, 103], [101, 102, 103, 104])
        bc.load(bc.cache_path(st, "4h")).to_parquet(st / "magic_work" / "bars_magic.parquet",
                                                    index=False)
        p = root / "runner_strategy.py"
        p.write_text(HOOK_RUNNER, encoding="utf-8")
        xs = monitor._exit_state_block(strategy_path=p, state_dir=st, interval="4h",
                                       params=SPAN_PARAMS, targets={"AAA": -0.1})
        row = (xs.get("by_symbol") or {}).get("AAA") or {}
        # 注：钩子返回的表缺 EXIT_STATE_REQUIRED_COLS ⇒ 这里只验「runner 被注入且执行了」
        injected = xs.get("available") is False and "缺列" in str(row.get("error"))

        real = (Path(__file__).resolve().parents[2]
                / "strategy" / "examples" / "crypto" / "_retired" / "crypto_bear_rally_fade_4h_d1_2x.py")
        import ast
        tree = ast.parse(real.read_text(encoding="utf-8"))
        imports = [n.lineno for n in ast.walk(tree)
                   if isinstance(n, (ast.Import, ast.ImportFrom))]
        mod_real = monitor._strategy_module(real)
        raise_without_runner = False
        try:
            mod_real.exit_state(None, dict(mod_real.CONFIG["params"]))
        except RuntimeError as e:
            raise_without_runner = "runner" in str(e)
        check("T21_exit_state_runner_protocol",
              injected and imports == [] and raise_without_runner,
              f"injected={injected} err={row.get('error')!r} imports={imports} "
              f"raise_without_runner={raise_without_runner}")

    # T22–T25 三态出场语义（2026-11-22 老板拍板「magic 不做单一平仓触发价」）：
    #     多腿合一（`exit_semantics="per_leg"`）必须**如实说"不适用"**，
    #     既不许把单腿 hold_bars 说成「最长持有 N 根」（那是单腿话术套合并仓 = 误导），
    #     也不许渲染成「真实出场点未计算出」的 ⚠️（那是**设计**，不是故障 ⇒ 报警会训练用户忽略报警）。
    LEG_PARAMS = {"leg_sh_on": True, "leg_lb_on": True, "sh_hold_bars": 40, "lb_hold_bars": 0,
                  "pn_hold_bars": 1, "ub_hold_bars": 4, "leverage": 3.0,
                  "exit_semantics": "per_leg", "exit_semantics_ref": "DEF-20261103-19",
                  "exit_semantics_text": "多腿合一：每腿各自持有上限（sh 40 根 4h、lb 不设上限、pn 1 根、ub 4 根 4h）"}

    # T22 `_exit_rules()`：per_leg 有文案、且绝不出现「最长持有」
    ex = monitor._exit_rules(dict(LEG_PARAMS))
    txt = str((ex or {}).get("text") or "")
    check("T22_per_leg_exit_text",
          ex is not None and ex.get("exit_semantics") == "per_leg"
          and ex.get("hold_limit_scope") == "per_leg"
          and "多腿合一" in txt and "无单一平仓触发价" in txt
          and "单腿持有上限" in txt and "最长持有" not in txt
          and "lb 不设上限" in txt and "sh 40 根" in txt
          and "per_leg" in str(ex.get("basis"))
          and (ex.get("leg_hold_bars") or {}).get("lb") is None,
          f"text={txt!r} basis_head={str((ex or {}).get('basis'))[:60]!r}")

    # T23 `_exit_state_block()`：per_leg ⇒ available=False 但**语义是不适用**（not_applicable，
    #     不是失败），每标 ok 仍 False（既有契约），why 里明说设计性缺失
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        st = make_state(root, [0, 0, -1, -1], [100, 101, 102, 103], [101, 102, 103, 104])
        xs = monitor._exit_state_block(strategy_path=None, state_dir=st, interval="4h",
                                       params=dict(LEG_PARAMS), targets={"AAA": -0.1})
        row = (xs.get("by_symbol") or {}).get("AAA") or {}
        check("T23_per_leg_exit_state_not_applicable",
              xs.get("available") is False and xs.get("reason") == "per_leg"
              and xs.get("not_applicable") is True
              and "多腿合一" in str(xs.get("why"))
              and "不是算不出来" in str(xs.get("why"))
              and row.get("ok") is False and row.get("not_applicable") is True
              and row.get("reason") == "per_leg" and "error" not in row,
              f"why={str(xs.get('why'))[:70]!r} row={row}")

        # T24 `_anchor_block()`：per_leg ⇒ 剩余/到期一律 None（没有单一兜底到期），
        #     并给逐腿上限 + 「各腿兜底不可知」；**不许**拿 sh_hold_bars=40 顶替
        a = monitor._anchor_block(st, "4h", {"AAA": -0.1}, dict(LEG_PARAMS), exit_state=xs)
        anc = (a.get("by_symbol") or {}).get("AAA") or {}
        check("T24_per_leg_anchor_unknown",
              a.get("hold_limit_scope") == "per_leg"
              and a.get("exit_semantics") == "per_leg"
              and "per_leg" in str(a.get("basis"))
              and anc.get("remaining_bars") is None and anc.get("expiry_bar") is None
              and anc.get("hold_limit_scope") == "per_leg"
              and anc.get("exit_state_not_applicable") is True
              and anc.get("exit_state_error") is None
              and (anc.get("leg_hold_bars") or {}).get("sh") == 40
              and (anc.get("leg_hold_bars") or {}).get("lb") is None
              and anc.get("trigger_px") is None,
              f"scope={a.get('hold_limit_scope')} anc={ {k: anc.get(k) for k in ('remaining_bars','expiry_bar','exit_state_not_applicable','exit_state_error','trigger_px')} }")

        # T25 `orders_block()` 的 basis：per_leg ⇒ 说「不适用」而**不是** ⚠️「未计算出」；
        #     同时未声明语义的老策略（无 tp/sl/hold_bars）仍然 `exit is None`、basis 不含这些话术（向后兼容）
        o = monitor.orders_block(res={"targets": {"AAA": -0.1}, "interval": "4h", "gross": -0.1},
                                 state_dir=st, params=dict(LEG_PARAMS),
                                 strategy_path=None)
        bs = str(o.get("basis") or "")
        leg_ok = ("不适用" in bs and "多腿合一" in bs
                  and "真实出场点未计算出" not in bs and "最长持有" not in bs)
        o_old = monitor.orders_block(res={"targets": {"AAA": -0.1}, "interval": "4h", "gross": -0.1},
                                     state_dir=st,
                                     params={"tp": 0.09, "sl": 0.20, "hold_bars": 120,
                                             "bars_per_day": 6.0},
                                     strategy_path=None)
        bs_old = str(o_old.get("basis") or "")
        old_ok = ((o_old.get("exit") or {}).get("text", "").startswith("止盈 9.00%")
                  and "最长持有 120 根" in str((o_old.get("exit") or {}).get("text"))
                  and "多腿合一" not in bs_old and "不适用" not in bs_old)
        check("T25_orders_basis_per_leg",
              leg_ok and old_ok,
              f"per_leg_basis_tail={bs[-90:]!r} old_exit={(o_old.get('exit') or {}).get('text')!r}")

    print(f"\n=== {PASS} passed, {FAIL} failed ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
