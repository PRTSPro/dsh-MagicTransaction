# -*- coding: utf-8 -*-
r"""idle.py —— C11「业务非空转」的**跨轮次水位**（2026-11-12，REQ-20261112-04）。

## 为什么要这个模块（观测窗比阈值短 ⇒ 高档结构性不可达）

`selfcheck.py::_idle_check` 只读 `<state>/magic_rounds.jsonl` 的**尾部**
`magic.ROUND_LOG_MAX`=500 轮。线上执行 bar 是 15m ⇒ 500 轮 = **125 h ≈ 31 个 4h 决策点**，
而 C11 的红线是 **73 点（≈292 h ≈ 12 天）** ⇒ **观测窗比红线短**：

* 真实空窗一旦超过窗口跨度，判据只能把"空窗起点"夹在**窗口起点**上报（下界）；
* 于是读数**永远** ≈31 点，**永远** < 黄线 35 ⇒ 黄/红两档**结构性不可达**（判据退化成常绿）。

实测（2026-11-12 09:3x）：末次业务动作 `2026-11-06T00:31:24Z`（台账 `orders` 里的
`STXUSDT BUY MARKET 2437`），到 11-12 01:32Z 真实空窗 **145 h ≈ 36.2 点**（已过黄线），
而 C11 报「连续空决策点 **31**…窗口 500 轮 / 覆盖 31 点 < 黄线 35 ⇒ 判据未触发」。

⇒ 把「最后一次业务动作」落成 `<state>/magic_last_action.json` 的**单调水位**：
它不随滚动窗口丢失，判据因此能测到任意长的空窗。

## 口径（与 `selfcheck._idle_check` 的业务动作定义**逐字同源**）

**业务动作** = 该轮 `planned>0` 或 `placed>0` 或 `gross` 与上一轮不同（目标变了）。
只有 `exec_on and not dry` 的轮次算业务机会（EXEC 关掉的轮次既不算动作、也不算空转）。
任何一侧改口径，另一侧必须跟着改 —— 所以判定逻辑只放在 `action_reason()` 一处。

## 写入方（两个，都是**单调**写：只前进、不回退）

* `magic.py::_append_round_log`（权威：每轮写，`planned/placed/gross` 就是它自己算出来的）；
* `selfcheck.py::_idle_check`（兜底：健康检查可能比轮次更勤；它读的是同一份轮明细）。

⚠️ **回退语义**：水位**只增不减** —— 即使引擎重启、轮明细被清空、策略改名，
水位也不会退回更早的时间（否则"改名/清文件把空窗时钟清零"就有了新后门）。

## 读取方

`selfcheck._idle_ext_last_ms()`：取「水位」与「台账 `orders.max(intent_ts)`」中**最晚**的
一个（晚 = 空窗更短 = 更保守）。台账那条是**下界**（只含真下单尝试），所以只在水位缺失时
才成为唯一来源，叙述里会标出来。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

#: 水位文件名（落在 `<state>/` 下，与 `magic_rounds.jsonl` / `magic_last_bar` 同目录）
LAST_ACTION_FILE = "magic_last_action.json"

#: 业务动作的三种来历（叙述优先级 = 本元组顺序）
ACTION_WHY = ("placed", "planned", "gross")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _as_float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def action_reason(*, planned=None, placed=None, gross=None,
                  prev_gross=None) -> str | None:
    """本轮是不是**业务动作**；是 ⇒ 返回来历 `placed` / `planned` / `gross`，否则 `None`。

    🔴 **C11 的唯一口径实现**（`selfcheck._idle_check` 与 `magic._append_round_log` 都调它）：
    写水位的一方（magic）与判据方（selfcheck）如果各算一套，迟早漂移，
    而漂移的方向必然是"水位不动、窗口也没动作 ⇒ 空窗越算越长"（假红）或反之（假绿）。

    `gross` 与 `prev_gross` 任一为 None（旧格式轮次 / 首轮）⇒ **不算** gross 变化
    （与 `_idle_check` 原实现逐位一致：首轮没有比较对象）。
    """
    for name, v in (("placed", placed), ("planned", planned)):
        try:
            if int(v or 0) > 0:
                return name
        except (TypeError, ValueError):
            continue
    g, pg = _as_float(gross), _as_float(prev_gross)
    if g is not None and pg is not None and abs(g - pg) > 1e-9:
        return "gross"
    return None


def read_last_action(state_dir) -> dict | None:
    """读水位；文件缺失 / 读不懂 ⇒ `None`（**判据缺失 ≠ 通过**，由调用方决定怎么叙述）。"""
    p = Path(state_dir) / LAST_ACTION_FILE
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def write_last_action(state_dir, ts, *, bar=None, why: str = "", src: str = "",
                      writer: str = "") -> bool:
    """**单调**写水位：只有当 `ts` 晚于现存记录时才落盘；返回"是否真的写了"。

    * `ts` 取轮明细的 `ts`（UTC naive `YYYY-MM-DDTHH:MM:SS`，与 `_iso()` 同格式）——
      字符串前缀比较即可定序（定长 ISO 8601）；
    * 原子落盘（`.tmp` → `os.replace`）：写到一半的 JSON 会让判据读成 `None`
      ⇒ 退回"窗口下界"⇒ **又变成盲区**，所以不许直接覆盖；
    * 任何异常都**不抛**（水位是观测，不许阻断交易），返回 False 由调用方决定是否告警。
    """
    t = str(ts or "")[:19]
    if not t:
        return False
    p = Path(state_dir) / LAST_ACTION_FILE
    old = read_last_action(state_dir)
    if old and str(old.get("ts") or "")[:19] >= t:
        return False
    rec = {
        "ts": t,
        "bar": (str(bar)[:19] if bar else None),
        "why": str(why or ""),
        "src": str(src or ""),
        "writer": str(writer or ""),
        "written": _now_iso(),
    }
    tmp = p.with_name(p.name + ".tmp")
    try:
        tmp.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        return False
    return True
