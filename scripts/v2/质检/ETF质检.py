# -*- coding: utf-8 -*-
r"""ETF 域质检 —— 事实层 + **公司行为事件表**的可跑判据（2026-10-11 新增，已挂门禁）。

为什么需要：ETF 双视图下撮合走**原始价**，而 A 股事件表 D:/A-data/fact/xdxr 不含 ETF ⇒
份额折算/分红当日持仓市值凭空跳空（588200.SH 2026-07-21 原始价 −61.9%、真实 +14.3%；
8 只 ETF 组合 10.7 年少算约 130pct）。修复件是 `D:/A-data/fact/etf\etf_ca.parquet`
（`scripts\v2\落地\ETF公司行为.py` 从复权因子阶跃派生、ETF 日更收尾自动重建）。
但**事件表本身会静默过期**：日更没跑 / 重建失败 ⇒ 回测继续拿旧表算除权，没有任何告警。
本脚本把"过期"变成判据 —— 且**不能用 max(ex_date) 判**（折算/分红是稀疏事件，
最新事件可能几个月前），只能拿**构建时看到的输入水位**（侧车 etf_ca.meta.json 的
fact_max_date）与**当前事实层水位**比。

判据（rc=0 全过 / 1 有 FAIL / 2 bad_args / 3 内部错）：
  E1 事实层可读：最新交易日 / 行数 / 标的数
  **E1b 事实层新鲜度：事实层最新交易日 vs 交易日历「最后一个已收盘交易日」的交易日差
      **0 = OK / 1 = WARN / ≥2 = FAIL**（2026-10-26 收紧，见下）**
  E2 事件表存在（缺 ⇒ FAIL，给重建命令）
  E3 **新鲜度**：事件表构建水位之后事实层新增的交易日数 0~1 = OK / 2~5 = WARN / >5 = FAIL；
     侧车缺失 = FAIL（无法自证"表是按哪天的输入建的"）
  E4 结构：7 列契约 / (ts_code,ex_date) 唯一 / 金额非负 / ex_date 为 8 位数字
  E5 抽样一致性：抽 N 个事件，核对该日**确有一次复权因子阶跃**（|ratio−1| > 1e-3），命中率 ≥ 0.9
  **E6 逐日标的数塌方**：任一日 `count(DISTINCT ts_code) < 90% × 近 60 个有数据日的峰值`
      ⇒ FAIL（未登记）／WARN（已登记缺口，见 `_state\缺口账本\etf.json`）；
      并核对落地侧车账本 `etf_day_ledger.json` 与事实层重算逐日一致（账实不符即报）
  **E7 复权断裂点无对应事件**（2026-11-07 新增，变严方向）：全库扫 `close_adj` 环比，
      `|环比−1| > 25%` 且 `etf_ca` 里**没有同日事件** ⇒ 断裂点；**已过 ≥1 个交易日仍无事件 = FAIL**，
      **当日断裂 = WARN**（容忍线 = 事件日 +1 个交易日：`ETF日更.py::detect_events` 的 step-fit
      需要事件后 ≥`EV_WIN`(3) 根 bar ⇒ 当日事件**最快次日检出**，这是设计边界，不能判红）

🔴 **为什么必须有 E1b（2026-10-26 00:45 质检实测）**：E1/E3 都是**自证式**判据 ——
E1 只问"能不能读"、E3 只比"侧车水位 vs 事实层水位"。当**两边一起停更**时它们互相印证为绿：
实测 ETF 事实层停在 **2026-10-19**（落后 4 个交易日）、而 ETF质检 **rc=0 全绿**，
同期 A 股主链已到 10-23。⇒ 必须有一条**与交易日历对表**的判据（缺陷单 DEF-20261026-02）。
🔴 **2026-10-26 再收紧（DEF-20261026-29）**：旧的 `gap≤1 ⇒ OK` 让"缺一个交易日"在**当天与次日都绿**
（实测 10-26 事实层停在 10-23 ⇒ `fresh_gap_trading_days=0` ⇒ `OK`，而 ⑥c 当天 rc=1）。
现在 `0=OK / 1=WARN / ≥2=FAIL`；「当天」仍按"今天之前"放行（否则每个交易日白天必假红）。

🔴 **为什么必须有 E6（2026-10-26，DEF-20261026-28）**：E1 只看"累计行数 + 最新日"，
现场是 **2026-10-20~10-23 每天只剩 3 只**（前一日 1,943~1,958 只 ⇒ 缺失 99.85%）——
`落地\ETF日更.py::day_ledger()` 其实**算出了** `partial`，但它只在脚本内部返回值里、
**从不落表**，判据也不读 ⇒ 全绿。E6 就是"让算出来的判据真被消费"。

用法：
    %PY% scripts\v2\质检\ETF质检.py [--json] [--sample 20] [--self-test]
"""
from __future__ import annotations

import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

import duckdb

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
ETF_DAY = FACT_ROOT / "etf" / "etf_day"
CA = FACT_ROOT / "etf" / "etf_ca.parquet"
META = FACT_ROOT / "etf" / "etf_ca.meta.json"
GLOB = str(ETF_DAY / "*.parquet").replace("\\", "/")
COLS = ["ts_code", "ex_date", "category", "div_per_share", "send_per_share", "pei_per_share", "pei_price"]
REBUILD = r"%PY% scripts\v2\落地\ETF公司行为.py --json"
#: ETF 日更落的**逐日账本**（`etf_import_log` 的落地形态；ETF 域不在 lake 里 ⇒ 用侧车 JSON）
LEDGER = FACT_ROOT / "etf" / "etf_day_ledger.json"
#: E6 阈值：近 N 个**有数据**的日子取峰值；某日 < 90%×峰值 ⇒ 塌方（自检 ③ 钉住不许放宽）
E6_TAIL = 60
E6_MIN_FRAC = 0.9

#: E8 源侧健康度（DEF-20261104-01 ③）：连续 N 个交易日「当日累计成功率」< 90% ⇒ FAIL。
#: 侧车由 `落地\ETF日更.py::write_source_health` 原子写（只报不判，判据在这里）。
HEALTH = FACT_ROOT / "etf" / "etf_source_health.json"
E8_MIN_FRAC = 0.9
E8_DAYS = 2


def classify(gap_days: int) -> str:
    """纯函数：事件表构建水位之后事实层新增的交易日数 → OK|WARN|FAIL（--self-test 直接覆盖）。"""
    if gap_days <= 1:
        return "OK"
    if gap_days <= 5:
        return "WARN"
    return "FAIL"


def classify_fresh(gap_tr: int) -> str:
    """纯函数：事实层落后「交易日历最后一个已收盘交易日」几个**交易日** → OK|WARN|FAIL。

    🔴 **2026-10-26 收紧（DEF-20261026-29，变严）**：`gap=0 ⇒ OK` / **`gap=1 ⇒ WARN`** /
    `gap≥2 ⇒ FAIL`。旧口径是 `gap≤1 ⇒ OK` —— 后果是「事实层缺一个交易日」在**当天与次日都是绿的**：
    实测 2026-10-26 事实层停在 10-23、`fresh_gap_trading_days=0`、`level=OK`，
    而当天 ⑥c 是 rc=1（fail-closed 正确地没写事实层）⇒ **缺口对判据不可见**。
    现在单日缺口**至少 WARN**（门禁「判读」列会带出来），两天及以上判红。

    ⚠️ 「当天」仍按 `trading_gap` 的"今天之前"口径放行（当天的数据 15:00 后才可能有，
    把它算进缺口会让每个交易日白天都报红 = 假红，最后一定被删掉）；**次日**起就必须可见。

    `--self-test` 直接覆盖本函数（含 0/1/2/3 边界），改阈值必先改那些用例。
    """
    if gap_tr <= 0:
        return "OK"
    if gap_tr == 1:
        return "WARN"
    return "FAIL"


def trading_gap(fact_max, today=None, days=None) -> tuple:
    """事实层最新交易日 → `(落后交易日数, 最近已收盘交易日)`；日历读不到 ⇒ `(None, None)`。

    "已收盘交易日" = **今天之前**的最后一个交易日（`d < today`）—— 今天的数据 15:00 之后才可能有，
    把它算进缺口会让每个交易日白天都报红（那是假红，最后一定被删）。
    `today` / `days` 只为自检注入（真跑时不传）。
    """
    if days is None:
        from 交易日历 import read_calendar, open_days      # 局部导入：本判据不可用时不拖垮整个域
        days = [datetime.strptime(d, "%Y%m%d").date() for d in open_days(read_calendar())]
    today = today or date.today()
    closed = [d for d in days if d < today]
    if not closed:
        return None, None
    last = closed[-1]
    gap = sum(1 for d in days if fact_max < d < today)
    return gap, last


def day_symbol_shortfall(rows, *, tail: int = 60, min_frac: float = 0.9, peak=None) -> dict:
    """**纯函数**（`--self-test` 覆盖）：逐日标的数塌方检测（E6，DEF-20261026-28）。

    参数 `rows = [(trade_date, n_symbols)]`（**只含有数据的日子**；整日缺失是 E1b 的活）。
    返回 `{"peak", "window": [首日, 末日], "bad": [(日, 数, 占比)]}`。

    口径（为什么是"最近 N 个有数据的日子"的峰值 × 0.9）：
      · `peak` 取窗口内最大值 —— 新上市/退市会让"最新一天"天然比历史少几只，所以**不能**拿
        "最新一天"当基准，也不能拿全历史峰值（ETF 名录在长）；
      · 塌方 = 某日 **< 0.9×峰值**。实测现场：2026-10-20~10-23 每天只有 **3** 只，而
        10-14~10-19 是 1,943~1,958 只 ⇒ 3/1,958 = 0.15%，稳稳在红档；
      · 下跌 5%（如 1,958→1,860）不判红 —— 那是"部分标的停牌/退市"的正常波动。
    """
    rr = [(str(d).replace("-", "")[:8], int(n)) for d, n in rows if n is not None]
    rr.sort()
    rr = rr[-tail:]
    if not rr:
        return {"peak": 0, "window": [], "bad": []}
    pk = int(peak if peak is not None else max(n for _, n in rr))
    bad = [(d, n, (n / pk if pk else 0.0)) for d, n in rr if pk and n < pk * min_frac]
    return {"peak": pk, "window": [rr[0][0], rr[-1][0]], "bad": bad}


#: E7 断裂点阈值（**只许收紧、不许放宽**，`--self-test` ⑧⑤ 钉住）。
#: 取 0.25 与 `scripts\v2\落地\ETF日更.py` 的 `broken_points` 同一口径 ⇒ 两条读数可逐条对照：
#: 那条是**落地脚本自报**，这条是**质检独立重算**（不信任自报，与 DEF-20261026-32 同一原则）。
#: 不往更小调的理由：`<0.5%` 的分红生产侧本就检不出（ETF日更.py 明写的边界）⇒ 调小只会
#: 造出一批**补不回来的常红**，最后一定被删（"告警训练成噪声"的老现场）。
E7_MIN_MOVE = 0.25


def find_breaks(rows, events, th: float = E7_MIN_MOVE) -> list:
    """**纯函数**（`--self-test` ⑧ 覆盖）：复权断裂点里**没有对应公司行为事件**的那些。

    `rows = [(ts_code, 'YYYYMMDD', ratio)]`，`ratio = close_adj[t] / close_adj[t-1]`；
    `events = {(ts_code, 'YYYYMMDD')}`（`etf_ca.ex_date`，**必须与断裂点同日**才算"有事件"）。
    返回 `[(code, day, ratio)]`，按 (日, 码) 升序。

    🔴 立项依据（2026-11-07 实测，不是假想）：`512220.SH` 2026-11-06 做 1:3 份额折算，
    `close_adj` 2.749 → 0.872（**−68.3% 假跳空**），而 `etf_ca` 里没有这一条 ——
    `E1/E1b/E4/E5/E6` 全都管不到"复权断裂"，域 rc 仍为 0，**假绿**。
    E5 只核一个方向（**有事件 ⇒ 因子有阶跃**），本判据补另一个方向（**因子有断裂 ⇒ 必须有事件**），
    两个方向合起来，因子与事件表才真正封闭。
    """
    ev = {(str(c), str(d).replace("-", "")[:8]) for c, d in (events or ())}
    out = []
    for code, day, r in rows or ():
        try:
            d8 = str(day).replace("-", "")[:8]
            rr = float(r)
        except (TypeError, ValueError):
            continue
        if abs(rr - 1.0) <= th:            # 正常波动/小额分红：不算断裂
            continue
        if (str(code), d8) in ev:          # 同日事件已登记 ⇒ 这是**合法的**除权跳空
            continue
        out.append((str(code), d8, rr))
    out.sort(key=lambda x: (x[1], x[0]))
    return out


def trading_age(day, today=None, days=None):
    """**纯函数**（`--self-test` ⑧ 覆盖）：某日**已经过几个交易日** → `int`；算不出 ⇒ `None`。

    口径与 `trading_gap` 一致："已收盘交易日" = **今天之前**（`d < today`）的最后一个交易日；
    本函数数的是**严格晚于 `day`、且 ≤ 该日**的交易日数。
      · `2026-11-06` 断裂、今天 `2026-11-07`（周六）⇒ 0 ⇒ **当日断裂**（容忍窗内）；
      · `2026-11-06` 断裂、今天 `2026-11-10`（11-09 已收盘）⇒ 1 ⇒ **已过 1 个交易日**。
    `days` / `today` 只为自检注入；日历读不到/日期不可解析 ⇒ `None`（调用方 fail-closed 判 FAIL）。
    """
    try:
        d = datetime.strptime(str(day).replace("-", "")[:8], "%Y%m%d").date()
    except (TypeError, ValueError):
        return None
    try:
        if days is None:
            from 交易日历 import read_calendar, open_days   # 局部导入：读不到不拖垮整个域
            days = [datetime.strptime(x, "%Y%m%d").date() for x in open_days(read_calendar())]
    except Exception:                                       # noqa: BLE001
        return None
    today = today or date.today()
    return sum(1 for x in (days or ()) if d < x < today)


def grade_break(age) -> str:
    """**纯函数**（`--self-test` ⑧ 覆盖）：断裂点年龄（已过几个交易日）→ `OK|WARN|FAIL`。

    🔴 **容忍线 = 事件日 +1 个交易日**（2026-11-07 定，变严方向）：`ETF日更.py::detect_events`
    的 step-fit 要求事件日前后各有 `EV_WIN=3` 根 bar ⇒ 源侧最新一根就是事件日时**必然检不出**
    （脚本 docstring 原话：「当日事件最快次日检出」）。所以：
      · `age == 0`（当日断裂）⇒ **WARN** —— 这是**设计边界**，判红就是制造假红；
      · `age >= 1` ⇒ **FAIL** —— 过了一个交易日还缺事件，就是真缺口（事件检测/公司行为重建坏了）；
      · `age is None`（日历读不到）⇒ **FAIL** —— fail-closed，与 E1b 同一口径。
    负例化身（`--self-test` ⑧②）：把它改成恒 `WARN`，自检立刻红。
    """
    if age is None:
        return "FAIL"
    return "WARN" if int(age) <= 0 else "FAIL"


def level_of(ok: bool, warn: bool) -> str:
    """判级纯函数（`--self-test` 覆盖）：**`warn` 优先于 `ok`**。

    🔴 **2026-11-06 修「WARN 档形同虚设」（假绿）**：旧实现是
    `lvl = "OK" if ok else ("WARN" if warn else "FAIL")` ⇒ 只要 `ok=True`，
    `warn=True` 就被静默吞掉。而 E1b/E3 的调用形态是 `chk(..., lvl != "FAIL", ..., warn=(lvl == "WARN"))`
    —— `WARN` 天然满足 `lvl != "FAIL"` ⇒ **`ok` 恒为 True** ⇒ 现场："事实层落后 1 个交易日
    明确判 WARN"，但 `checks[].level` 记 `OK`、`out["warn"]` 恒 0、域 rc=0（只有人读文本才看得出）。
    自检之所以漏网：它只测纯函数 `classify_fresh(1) == "WARN"`（那是对的），**没测 chk 这一层接线**。
    """
    return "WARN" if warn else ("OK" if ok else "FAIL")


def record_check(out: dict, name: str, ok: bool, detail: str = "",
                 warn: bool = False) -> str:
    """把一条判据写进 `out` 并**按 `level_of` 判级计数**（`--self-test` 覆盖本函数本体）。

    单独提出来的理由：`chk()` 是 `probe()` 里的闭包，自检够不到它 ——
    这正是"函数级自检全绿、接线级假绿"的成因（2026-11-06 现场）。
    """
    lvl = level_of(ok, warn)
    out["checks"].append({"name": name, "level": lvl, "detail": detail})
    if lvl == "WARN":
        out["warn"] += 1
    elif lvl == "FAIL":
        out["fail"] += 1
    return lvl


def source_health_days(runs, *, min_frac: float = E8_MIN_FRAC, days_needed: int = E8_DAYS) -> dict:
    """**纯函数**（`--self-test` 覆盖）：按自然日聚合**源侧**健康度 ⇒ 连续低成功率链。

    `runs` = `etf_source_health.json` 的 `runs[]`（逐轮追加，同一自然日可能多轮）。
    口径（改口径必先改 `--self-test` 的 E8 十例）：
      · 同日取**最后一轮** —— 成功率是**当日累计**语义，早轮次的部分成功不算数；
      · 成功率优先级：`cum_frac`（2026-11-11 起落盘，= 本轮 ∪ 事实层已有的跨轮累计）
        → `pulled/denom`（老轮次）→ **`None`（不可判定）**；最后一种**只报不判**，
        绝不假造 0 或 1（`FACT_ROOT` 里 2026-11-11 之前的轮次没有这两个字段）；
      · `low` = `frac < min_frac`；`aborted=True` **不许**当豁免 —— 熔断轮次本来就是"没取够"。
      · 🔴 2026-11-19 补的真洞：熔断 / 零产出收口此前写的是默认 `denom=0 / cum_frac=1.0`
        ⇒ 熔断日落入 **unknown** ⇒ "连续两天 tx 熔断"判不出红 —— 本条对它本该抓的失效
        模式恰好失明（DEF-20261104-01 ③）。现在落地方 `gate_snapshot` 在**所有收口**
        都写可判读数（仍 rc=1、不写盘）⇒ 熔断日就是低成功率日（E8⑨ 钉住）。
        负例化身：删掉落地方熔断收口前的 `_gate.update(gate_snapshot(...))` ⇒ E8⑨ FAIL。

    返回 `{"per_day": [(day, frac|None, src, n_runs)], "low_days": [...],
          "max_run": n, "trailing": n, "unknown_days": [...], "verdict": "OK|WARN|FAIL",
          "last_day": day|None}`：
      · 窗口内**任一**连续 `days_needed` 天 low ⇒ `FAIL`（哪怕之后已恢复：那 2 天的事实层缺口
        是既成事实，由 E6/E1b 判数据、由本条判源侧）；
      · 否则最新一天 low ⇒ `WARN`；否则 `OK`。
    """
    by_day: dict = {}
    for r in runs or ():
        day = str((r or {}).get("at") or "")[:10]
        if len(day) == 10 and day[4] == "-" and day[7] == "-":
            by_day.setdefault(day, []).append(r)
    per_day = []
    for day in sorted(by_day):
        last = by_day[day][-1]
        frac, s = None, "unknown"
        try:
            denom = float(last.get("denom") or 0)
            cum = last.get("cum_frac")
            if denom > 0 and cum is not None:
                frac, s = float(cum), "cum"
            elif denom > 0:
                frac, s = float(last.get("pulled") or 0) / denom, "run"
        except (TypeError, ValueError):
            frac, s = None, "bad"
        per_day.append((day, frac, s, len(by_day[day])))
    low = [d for d, f, _s, _n in per_day if f is not None and f < min_frac]
    unknown = [d for d, f, _s, _n in per_day if f is None]
    max_run, cur = 0, 0
    for _d, f, _s, _n in per_day:
        if f is not None and f < min_frac:
            cur += 1
            max_run = max(max_run, cur)
        else:
            cur = 0
    trail = 0
    for _d, f, _s, _n in reversed(per_day):
        if f is not None and f < min_frac:
            trail += 1
        else:
            break
    verdict = "FAIL" if max_run >= days_needed else ("WARN" if trail else "OK")
    return {"per_day": per_day, "low_days": low, "max_run": max_run, "trailing": trail,
            "unknown_days": unknown, "verdict": verdict,
            "last_day": per_day[-1][0] if per_day else None}


def last_auto_fallback(runs) -> dict | None:
    """取**最近一条**带 `auto_fallback` 的轮次记录（落地侧 phase 1c 熔断自动兜底）。

    只报不判：它回答"tx 熔断后到底有没有自动换批次通道"，不参与 rc。
    负例化身：把 `reversed` 去掉 ⇒ 拿到最老的一条（自检 E8⑩ 会红）；
    把 `isinstance(..., dict)` 去掉 ⇒ 老轮次的 `None` 会被当成兜底记录（自检 E8⑩ 会红）。
    """
    for r in reversed(list(runs or [])):
        v = r.get("auto_fallback") if isinstance(r, dict) else None
        if isinstance(v, dict):
            return v
    return None


def probe(sample: int = 20) -> dict:
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
    out: dict = {"checks": [], "fail": 0, "warn": 0}

    def chk(name: str, ok: bool, detail: str = "", warn: bool = False) -> None:
        record_check(out, name, ok, detail, warn)

    mx, rows, codes = con.execute(
        f"SELECT max(trade_date), count(*), count(DISTINCT ts_code) FROM read_parquet('{GLOB}')").fetchone()
    out["fact_max_date"] = str(mx)
    chk("E1 事实层可读（最新交易日/行数/标的数）", rows > 0,
        f"max={mx} rows={rows:,} codes={codes:,}")

    # 🔴 E1b（2026-10-26 新增，DEF-20261026-02）：**与交易日历对表** —— E1/E3 都是自证式判据，
    #    两个水位一起停更时恒绿（实测 ETF 停在 10-19、域 rc=0 全绿）。本判据是唯一"外部锚"。
    try:
        gap_tr, last_closed = trading_gap(mx)
        lvl = classify_fresh(int(gap_tr)) if gap_tr is not None else "FAIL"
        out["fresh_gap_trading_days"] = gap_tr
        out["last_closed_trading_day"] = str(last_closed)
        chk("E1b 事实层新鲜度（vs 交易日历最后一个已收盘交易日）", lvl != "FAIL",
            f"事实层={mx} 最近已收盘交易日={last_closed} 落后 {gap_tr} 个交易日 ⇒ {lvl}"
            + (f"；补数：%PY% scripts\\v2\\落地\\ETF日更.py --since <事实层次一交易日> --workers 8"
               if lvl != "OK" else "")
            if gap_tr is not None else "交易日历读不到 ⇒ 无法与外部锚对表（fail-closed）",
            warn=(lvl == "WARN"))
    except Exception as e:                                       # noqa: BLE001
        chk("E1b 事实层新鲜度（vs 交易日历最后一个已收盘交易日）", False,
            f"判据自身异常（不许静默当通过）：{type(e).__name__}: {e}")

    # 🔴 E6（2026-10-26 新增，DEF-20261026-28）：**逐日标的数塌方** ——
    #    E1 只问"能不能读 + 累计多少"、E3 只比"侧车水位 vs 事实层"，而现场是
    #    2026-10-20~10-23 **每天只剩 3 只**（1,958→3 = 99.85% 缺失）却全绿：
    #    累计 267 万行、最新日 10-23 与日历对得上 ⇒ E1/E1b/E3 三条都看不见"那天只有 3 只"。
    #    成因是源侧封禁期的**部分写入**（未触发 fail-closed，写了取到的 3 只）——
    #    与 E1b 同族：判据必须锚在**外部事实（逐日标的数分布）**上，不能只看累计/最新日。
    #    ⚠️ 缺口登记走 `_state\缺口账本\etf.json`（域 etf，键=交易日）：未登记/登记过期/登记状态
    #    仍是 open ⇒ **FAIL**；登记为 accepted/known 且在复核期内 ⇒ 只报数。
    #    **不许**通过调大 `E6_MIN_FRAC` 变绿（自检 ③ 钉住这条）。
    try:
        drows = con.execute(
            f"SELECT CAST(trade_date AS VARCHAR), count(DISTINCT ts_code) "
            f"FROM read_parquet('{GLOB}') GROUP BY 1 ORDER BY 1").fetchall()
        sc = day_symbol_shortfall(drows, tail=E6_TAIL, min_frac=E6_MIN_FRAC)
        out["e6"] = {"peak": sc["peak"], "window": sc["window"],
                     "bad": [{"date": d, "symbols": n, "frac": round(f, 4)}
                             for d, n, f in sc["bad"]]}
        from _缺口账本 import judge as _gapjudge, summary as _gapsum
        lg = _gapjudge("etf", [d for d, _n, _f in sc["bad"]])
        hard = list(lg["unregistered"]) + list(lg["open"]) + [k for k, _ in lg["expired"]]
        det = (f"窗口 {sc['window'][0] if sc['window'] else '-'}~"
               f"{sc['window'][1] if sc['window'] else '-'}"
               f" 峰值 {sc['peak']:,} 只；塌方日（< {E6_MIN_FRAC:.0%}×峰值）{len(sc['bad'])} 天")
        if sc["bad"]:
            det += "：" + "、".join(f"{d}({n} 只 = {f:.1%})" for d, n, f in sc["bad"][:7])
            det += ("；成因见 DEF-20261026-28（源侧封禁期部分写入，未触发 fail-closed）。"
                    "补数：`%PY% scripts\\v2\\落地\\ETF日更.py --since <塌方首日> --workers 1 --pause 1.0`"
                    "（源侧仍在封禁时**会**再次挑战页中止，属预期）；"
                    "确认补不回来的日子登记进 `_state\\缺口账本\\etf.json`（域 etf，键=交易日，"
                    "须填 理由/可回补窗口/复核日/判据=ETF质检E6）")
            det += "；" + _gapsum(lg)
        # 侧车账本（ETF日更 落的 `etf_day_ledger.json`）与重算结果对账：账实不符 ⇒ FAIL
        # （**判据不信任落地脚本的自报**，但要求两者一致 —— 这正是 DEF-20261026-32 的同一原则）
        if LEDGER.exists():
            try:
                _led = json.loads(LEDGER.read_text(encoding="utf-8"))
                _lr = {x["date"]: int(x["symbols"]) for x in (_led.get("days") or [])}
                _rr = {str(d).replace("-", "")[:8]: int(n) for d, n in drows}
                _mis = sorted(k for k in set(_lr) & set(_rr) if _lr[k] != _rr[k])
                if _mis:
                    det += (f"；⚠ **账实不符**：侧车账本 {LEDGER.name} 与事实层重算有 "
                            f"{len(_mis)} 天不一致 {_mis[:4]} ⇒ 落地侧账本写入有问题")
                    out["e6_ledger_mismatch"] = _mis[:20]
            except Exception as e:                                # noqa: BLE001
                det += f"；⚠ 侧车账本不可解析（{type(e).__name__}: {str(e)[:60]}）"
        if lg["error"]:
            chk("E6 逐日标的数塌方（< 90%×近 60 日峰值）", False,
                det + f"；⚠ 缺口账本不可用（{lg['error']}）⇒ 按未登记处理")
        elif hard:
            chk("E6 逐日标的数塌方（< 90%×近 60 日峰值）", False,
                det + "；**未登记/已过期** ⇒ 逐日可见性靠登记，登记必须带复核日")
        elif sc["bad"]:
            chk("E6 逐日标的数塌方（< 90%×近 60 日峰值）", True, det, warn=True)
        else:
            chk("E6 逐日标的数塌方（< 90%×近 60 日峰值）", True, det)
    except Exception as e:                                       # noqa: BLE001
        chk("E6 逐日标的数塌方（< 90%×近 60 日峰值）", False,
            f"判据自身异常（不许静默当通过）：{type(e).__name__}: {e}")

    # 🔴 E8（DEF-20261104-01 ③ / 2026-11-12 新增）：**源侧**健康度进门禁 ——
    #    上面 E1/E1b/E6 全是"数据侧"读数：数据塌了才发现，而源侧可能已经连着几天只拿到
    #    ~40%（10-20~10-30 每日 1~4 只的现场就是这样，域 rc 却一直是 0）。
    #    本条读 `etf_source_health.json`（落地侧逐轮如实落盘，只报不判）→ 连续 2 个交易日
    #    当日累计成功率 <90% ⇒ **FAIL**；只当天低 ⇒ WARN；本月之前的轮次没有
    #    `denom`/`cum_frac` ⇒ 记 `unknown_days`，**只报不判**（不假造）。
    try:
        if not HEALTH.exists():
            chk("E8 源侧健康度（连续 2 个交易日当日累计成功率 <90%）", False,
                f"侧车缺失 {HEALTH.name} ⇒ 无法判定源侧健康（fail-closed）；"
                f"补：跑一轮 ⑥c `%PY% scripts\\v2\\落地\\ETF日更.py`")
        else:
            _hd = json.loads(HEALTH.read_text(encoding="utf-8"))
            _sh = source_health_days(_hd.get("runs") or [])
            # 2026-11-19：熔断自动兜底（落地侧 phase 1c）的**可观测性** —— 只报不判：
            #   取最近一条带 `auto_fallback` 的轮次，让"tx 熔断 ⇒ 已用批次通道补当日 bar"的
            #   生产首秀在质检输出里一眼可见（首秀前该值为 None）。
            _af = last_auto_fallback(_hd.get("runs"))
            out["e8"] = {"verdict": _sh["verdict"], "max_run": _sh["max_run"],
                         "trailing": _sh["trailing"], "low_days": _sh["low_days"],
                         "unknown_days": _sh["unknown_days"], "last_day": _sh["last_day"],
                         "per_day": [{"day": d, "frac": (None if f is None else round(f, 4)),
                                      "src": s, "runs": n} for d, f, s, n in _sh["per_day"]],
                         "last_auto_fallback": _af,
                         "generated_at": _hd.get("generated_at")}
            _tail = [x for x in _sh["per_day"] if x[1] is not None][-8:]
            det = ("近 8 个可判定日：" + ("、".join(f"{d[5:]}({f:.1%})" for d, f, _s, _n in _tail)
                                      if _tail else "无（历史轮次都缺 denom/cum_frac）")
                   + f"；阈值 {E8_MIN_FRAC:.0%} × 连续 {E8_DAYS} 个交易日"
                   + f"（最长连续低 {_sh['max_run']} 天）")
            if _sh["low_days"]:
                det += "；**低成功率日**：" + "、".join(_sh["low_days"][-6:])
            if _sh["unknown_days"]:
                det += (f"；{len(_sh['unknown_days'])} 天无 denom/cum_frac（2026-11-11 之前的轮次）"
                        f"⇒ 不可判定、不判红")
            if _sh["verdict"] == "FAIL":
                det += ("；成因见 DEF-20261103-02/04-01（源侧按量预算 + 单轮打满即熔断）⇒ "
                        "先看该日 `challenge_hosts`/`challenge_status`；"
                        "东财备用通道与 `--no-fallback` 见 落地侧 `--day-source`/`--fallback-max`")
            if _af:
                det += (f"；**最近一次熔断自动兜底**：{_af.get('reason') or '?'} ⇒ "
                        f"{_af.get('to') or 'batch'} 补 {_af.get('pulled', '?')} 只"
                        f"（{_af.get('fallback_s', '?')}s，血缘 srcs=batch）")
            chk("E8 源侧健康度（连续 2 个交易日当日累计成功率 <90%）",
                _sh["verdict"] != "FAIL", det, warn=(_sh["verdict"] == "WARN"))
    except Exception as e:                                       # noqa: BLE001
        chk("E8 源侧健康度（连续 2 个交易日当日累计成功率 <90%）", False,
            f"判据自身异常（不许静默当通过）：{type(e).__name__}: {e}")

    exists = CA.exists()
    chk("E2 公司行为事件表存在", exists, str(CA) if exists else f"缺失 ⇒ 重建：{REBUILD}")
    if not exists:
        con.close()
        return out

    meta = {}
    if META.exists():
        try:
            meta = json.loads(META.read_text(encoding="utf-8"))
        except Exception as e:                      # noqa: BLE001
            chk("E3 侧车元数据可解析", False, f"{type(e).__name__}: {e}")
    # 侧车的水位可能是 YYYYMMDD 或 YYYY-MM-DD（生产者写的是 date 的 str()）⇒ 归一后再切片
    fmd_raw = str(meta.get("fact_max_date") or "")
    fmd = fmd_raw.replace("-", "")
    out["meta_fact_max_date"] = fmd_raw
    if not fmd:
        chk("E3 事件表新鲜度（构建水位 vs 事实层）", False,
            f"侧车缺失/无水位 ⇒ 无法自证；重建：{REBUILD}")
    else:
        gap = con.execute(
            f"SELECT count(DISTINCT trade_date) FROM read_parquet('{GLOB}') "
            f"WHERE trade_date > DATE '{fmd[:4]}-{fmd[4:6]}-{fmd[6:]}'").fetchone()[0]
        lvl = classify(int(gap))
        out["gap_days"] = int(gap)
        chk("E3 事件表新鲜度（构建水位 vs 事实层）", lvl != "FAIL",
            f"构建水位={fmd} 事实层={mx} 新增交易日={gap} ⇒ {lvl}"
            + (f"；重建：{REBUILD}" if lvl != "OK" else ""), warn=(lvl == "WARN"))

    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{CA}')").fetchall()]
    chk("E4 列契约（与 A 股 xdxr 同构 7 列）", cols[:7] == COLS, f"cols={cols[:8]}")
    n, nc, nk = con.execute(
        f"SELECT count(*), count(DISTINCT ts_code), count(DISTINCT (ts_code, ex_date)) "
        f"FROM read_parquet('{CA}')").fetchone()
    chk("E4 唯一键 (ts_code, ex_date)", n == nk, f"rows={n:,} uniq={nk:,} codes={nc:,}")
    bad = con.execute(
        f"SELECT count(*) FROM read_parquet('{CA}') WHERE "
        f"NOT regexp_matches(ex_date, '^[0-9]{{8}}$') OR div_per_share < 0 "
        f"OR pei_per_share < 0 OR pei_price < 0 OR category IS NULL").fetchone()[0]
    chk("E4 值域（ex_date 8 位数字 / 金额非负 / category 非空）", bad == 0, f"越界行 {bad}")

    if sample > 0 and n > 0:
        pairs = con.execute(
            f"SELECT ts_code, ex_date FROM read_parquet('{CA}') USING SAMPLE {int(sample)} ROWS").fetchall()
        codes_s = sorted({p[0] for p in pairs})
        lit = ",".join("'" + c.replace("'", "''") + "'" for c in codes_s)
        f = con.execute(f"""
            WITH x AS (SELECT ts_code, trade_date, adj_factor,
                              lag(adj_factor) OVER (PARTITION BY ts_code ORDER BY trade_date) AS p
                       FROM read_parquet('{GLOB}') WHERE ts_code IN ({lit}))
            SELECT ts_code, strftime(trade_date, '%Y%m%d'), adj_factor / nullif(p, 0)
            FROM x WHERE p IS NOT NULL""").fetchall()
        ratio = {(c, d): r for c, d, r in f}
        hit = sum(1 for c, d in pairs
                  if ratio.get((c, d)) is not None and abs(float(ratio[(c, d)]) - 1.0) > 1e-3)
        rate = hit / max(len(pairs), 1)
        out["sample"] = {"n": len(pairs), "hit": hit, "rate": round(rate, 4)}
        chk("E5 抽样一致性（事件日确有复权因子阶跃）", rate >= 0.9,
            f"抽样 {len(pairs)} 命中 {hit}（{rate:.0%}）")

    # 🔴 E7（2026-11-07 新增，**变严方向**）：**复权断裂点无对应事件** ────────────────────
    #    现场（本判据的立项依据）：`512220.SH` 2026-11-06 1:3 份额折算，`close_adj` −68.3%，
    #    `etf_ca` 无该事件，而 E1/E1b/E4/E5/E6 **全绿** —— 判据盲区，不是数据缺。
    #    两个方向都要有判据：E5 = 「有事件 ⇒ 因子必须阶跃」；E7 = 「因子断裂 ⇒ 必须有事件」。
    #    容忍线**按 Lead 口径 = 事件日 +1 个交易日**（`ETF日更.py::detect_events` 的 step-fit
    #    需要事件后 ≥EV_WIN(3) 根 bar ⇒ 当日事件最快次日检出，这是设计边界，判红就是假红）。
    #    ⚠️ 不许为了让 E7 变绿去调小 `E7_MIN_MOVE`（自检 ⑧⑤ 钉住）。
    try:
        _rows = con.execute(f"""
            WITH x AS (SELECT ts_code, trade_date, close_adj,
                              lag(close_adj) OVER (PARTITION BY ts_code ORDER BY trade_date) p
                       FROM read_parquet('{GLOB}'))
            SELECT ts_code, strftime(trade_date, '%Y%m%d'), close_adj / nullif(p, 0)
            FROM x WHERE p IS NOT NULL AND p > 0
              AND abs(close_adj / nullif(p, 0) - 1) > {E7_MIN_MOVE}""").fetchall()
        _ev = con.execute(f"SELECT DISTINCT ts_code, CAST(ex_date AS VARCHAR) "
                          f"FROM read_parquet('{CA}')").fetchall()
        _br = find_breaks(_rows, set(_ev))
        _graded = [(c, d, float(r), trading_age(d)) for c, d, r in _br]
        _hard = [t for t in _graded if grade_break(t[3]) == "FAIL"]
        out["e7"] = {"breaks": len(_graded), "fail": len(_hard),
                     "tolerance": "断裂点日 +1 个交易日（当日只 WARN）",
                     "detail": [{"code": c, "date": d, "ratio": round(r, 4), "age_trading_days": a}
                                for c, d, r, a in _graded[:50]]}

        def _f1(t) -> str:
            return (f"{t[1]} {t[0]} 环比{(t[2] - 1):+.1%}"
                    + ("（日历读不到 ⇒ 无法判龄）" if t[3] is None
                       else f"（已过 {t[3]} 个交易日）"))

        _head = (f"全库断裂点 {len(_graded)} 个（|环比|>{E7_MIN_MOVE:.0%} 且 etf_ca 无同日事件）"
                 if _graded else "全库无断裂点（每只票 close_adj 环比都在 25% 内，或跳空都有事件背书）")
        if _hard:
            chk("E7 复权断裂点无对应事件（>1 交易日仍缺事件 ⇒ FAIL）", False,
                _head + "；**已过 ≥1 个交易日仍无事件** "
                + "、".join(_f1(t) for t in _hard[:6])
                + (f" 等 {len(_hard)} 个" if len(_hard) > 6 else "")
                + f"。成因：事件未被检出或 etf_ca 过期（重建：{REBUILD}）；"
                "事件检测本身「当日事件最快次日检出」⇒ 下一个交易日 ⑥c 应自愈，仍缺即真缺口")
        elif _graded:
            chk("E7 复权断裂点无对应事件（>1 交易日仍缺事件 ⇒ FAIL）", True,
                _head + "；都在容忍窗内（当日断裂，次日 ⑥c 检出后应自动消失）："
                + "、".join(_f1(t) for t in _graded[:6])
                + (f" 等 {len(_graded)} 个" if len(_graded) > 6 else "")
                + "。若下一个交易日仍在 ⇒ E7 会判 FAIL", warn=True)
        else:
            chk("E7 复权断裂点无对应事件（>1 交易日仍缺事件 ⇒ FAIL）", True, _head)
    except Exception as e:                                       # noqa: BLE001
        chk("E7 复权断裂点无对应事件（>1 交易日仍缺事件 ⇒ FAIL）", False,
            f"判据自身异常（不许静默当通过）：{type(e).__name__}: {e}")
    con.close()
    return out


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("ETF质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ETF 域质检（事实层 + 公司行为事件表）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--sample", type=int, default=20, help="E5 抽样条数（0 = 跳过）")
    ap.add_argument("--self-test", action="store_true", help="判据自检（能红）")
    a = ap.parse_args(argv)
    if a.self_test:
        cases = [(0, "OK"), (1, "OK"), (2, "WARN"), (5, "WARN"), (6, "FAIL"), (99, "FAIL")]
        bad = [(g, classify(g), want) for g, want in cases if classify(g) != want]
        # E1b（DEF-20261026-29 收紧后）：**0 才 OK**，单日缺口至少 WARN，两日起 FAIL
        fcases = [(0, "OK"), (1, "WARN"), (2, "FAIL"), (3, "FAIL"), (4, "FAIL"), (9, "FAIL")]
        bad += [("fresh", g, classify_fresh(g), want) for g, want in fcases
                if classify_fresh(g) != want]
        _days = [date(2026, 10, d) for d in (19, 20, 21, 22, 23, 26)]
        # ① 周五收盘后（10-23 数据已落）、今天是周一 10-26 02:00 ⇒ 缺口 0
        g1 = trading_gap(date(2026, 10, 23), today=date(2026, 10, 26), days=_days)
        # ② 同上但事实层停在 10-19 ⇒ 缺口 4（10-20..10-23）⇒ 必须判 FAIL（原事故现场）
        g2 = trading_gap(date(2026, 10, 19), today=date(2026, 10, 26), days=_days)
        # ③ **负例（假红检测）**：周六 10-24 跑、事实层到 10-23 ⇒ 缺口 **0**（按自然日算会得 1 ⇒ WARN）
        g3 = trading_gap(date(2026, 10, 23), today=date(2026, 10, 24), days=_days)
        # ④ **单日缺口必须可见（DEF-20261026-29 的核心）**：事实层停在 10-22、今天 10-26
        #    ⇒ 缺口 1（10-23 没落）⇒ 旧口径 `≤1=OK` 是绿的，新口径必须 **WARN**
        g4 = trading_gap(date(2026, 10, 22), today=date(2026, 10, 26), days=_days)
        # ⑤ 回退 2 个交易日（10-21）⇒ 必须 **FAIL**
        g5 = trading_gap(date(2026, 10, 21), today=date(2026, 10, 26), days=_days)
        # ⑥ 回退 3 个交易日（10-20）⇒ FAIL
        g6 = trading_gap(date(2026, 10, 20), today=date(2026, 10, 26), days=_days)
        for i, (got, want) in enumerate([(g1[0], 0), (g2[0], 4), (g3[0], 0),
                                         (g4[0], 1), (g5[0], 2), (g6[0], 3)], start=1):
            if got != want:
                bad.append((f"trading_gap{i}", got, want))
        # 口径必须**三态可分**：gap=1 不许退化成 OK，gap≥2 不许退化成 WARN
        if classify_fresh(g4[0]) != "WARN" or classify_fresh(g5[0]) != "FAIL":
            bad.append(("fresh-单日/两日档", classify_fresh(g4[0]), classify_fresh(g5[0])))
        # ── E6（DEF-20261026-28）：逐日标的数塌方 ────────────────────────────────
        # ① 现场形状：1,958 峰值 + 10-20~10-23 每天 3 只 ⇒ 必须点名那 4 天
        _现场 = [(f"2026-10-{d}", 1958) for d in (14, 15, 16)] + [("2026-10-19", 1943)] \
            + [(f"2026-10-{d}", 3) for d in (20, 21, 22, 23)]
        _s1 = day_symbol_shortfall(_现场)
        if [d for d, _n, _f in _s1["bad"]] != ["20261020", "20261021", "20261022", "20261023"]:
            bad.append(("E6① 现场 4 天只剩 3 只 ⇒ 必须点名那 4 天",
                        [d for d, _n, _f in _s1["bad"]],
                        ["20261020", "20261021", "20261022", "20261023"]))
        # ② 只掉 5%（1,958→1,860）⇒ 不判红（假红检测）
        _s2 = day_symbol_shortfall([("2026-10-19", 1958), ("2026-10-20", 1860)])
        if _s2["bad"]:
            bad.append(("E6② 掉 5% 不许判红", _s2["bad"], []))
        # ③ 阈值不许放宽（调大 min_frac / 调小 tail ⇒ ① 会变绿）
        if E6_MIN_FRAC > 0.9 or E6_TAIL > 60:
            bad.append(("E6③ 阈值被放宽（min_frac 必须 ≤0.9、tail 必须 ≤60）",
                        E6_MIN_FRAC, E6_TAIL))
        # ④ 整日缺失不进 E6（那是 E1b 的活）：空窗口/单日正常 ⇒ 无塌方
        if day_symbol_shortfall([])["bad"] or day_symbol_shortfall([("2026-10-23", 1950)])["bad"]:
            bad.append(("E6④ 空窗口/单日正常 ⇒ 无塌方", "bad", "有"))
        # ── ⑦ **接线级**：WARN 档必须真的存在（2026-11-06 修「WARN 被吞成 OK」）──────
        #   负例化身：把 `level_of` 改回 `"OK" if ok else ("WARN" if warn else "FAIL")`
        #   ⇒ ⑦a/⑦b/⑦c 立刻红 —— 那就退回"detail 写着 ⇒ WARN、机器读数却全绿"的假绿现场
        #   （E1b 事实层落后 1 个交易日，顶层 `warn: 0`、域 rc=0）。
        #   ⚠️ 旧自检只测了纯函数 `classify_fresh(1)=="WARN"`（那本来是对的），
        #      漏的正是"纯函数 → chk 计数 → JSON level"这一段接线，所以这里直接测 `record_check`。
        _o7: dict = {"checks": [], "fail": 0, "warn": 0}
        _l7 = record_check(_o7, "t-ok", True, "", warn=False)
        if _l7 != "OK" or _o7["warn"] or _o7["fail"]:
            bad.append(("⑦ ok=True,warn=False ⇒ OK 且两个计数都不动",
                        (_l7, _o7["warn"], _o7["fail"]), ("OK", 0, 0)))
        _o7b: dict = {"checks": [], "fail": 0, "warn": 0}
        _l7b = record_check(_o7b, "t-warn-ok", True, "", warn=True)     # E1b/E3/E6 的真实形态
        if _l7b != "WARN" or _o7b["warn"] != 1 or _o7b["fail"]:
            bad.append(("⑦a ok=True,warn=True ⇒ **必须 WARN 且 warn==1**（旧写法这里是 OK/0）",
                        (_l7b, _o7b["warn"], _o7b["fail"]), ("WARN", 1, 0)))
        _o7c: dict = {"checks": [], "fail": 0, "warn": 0}
        _l7c = record_check(_o7c, "t-warn-false", False, "", warn=True)
        if _l7c != "WARN" or _o7c["warn"] != 1:
            bad.append(("⑦b ok=False,warn=True ⇒ WARN 且只计 warn", (_l7c, _o7c["warn"]), ("WARN", 1)))
        _o7d: dict = {"checks": [], "fail": 0, "warn": 0}
        _l7d = record_check(_o7d, "t-fail", False, "", warn=False)
        if _l7d != "FAIL" or _o7d["fail"] != 1 or _o7d["warn"]:
            bad.append(("⑦c ok=False,warn=False ⇒ FAIL 且只计 fail", (_l7d, _o7d["fail"]), ("FAIL", 1)))
        # ⑦d 现场复现：gap=1 ⇒ classify_fresh=WARN ⇒ 传进 record_check 后必须落成 WARN
        _o7e: dict = {"checks": [], "fail": 0, "warn": 0}
        _gl = classify_fresh(1)
        record_check(_o7e, "E1b 现场", _gl != "FAIL", "事实层落后 1 个交易日", warn=(_gl == "WARN"))
        if _o7e["checks"][0]["level"] != "WARN" or _o7e["warn"] != 1:
            bad.append(("⑦d 现场复现 E1b(gap=1)：checks[].level 必须 WARN、warn 必须 1",
                        _o7e["checks"][0]["level"], "WARN"))
        # ── E7（2026-11-07 新增）：复权断裂点无对应事件 ──────────────────────────────
        #   容忍线 = 事件日 +1 个交易日；「当日断裂」只 WARN（detect_events 的 step-fit 边界）。
        _e7d = [date(2026, 11, d) for d in (3, 4, 5, 6)] + [date(2026, 11, 9), date(2026, 11, 10)]
        # ⑧① 现场形状：512220.SH 2026-11-06 断裂 −68.3%、无事件、今天 11-07 ⇒ **只能 WARN**
        _b1 = find_breaks([("512220.SH", "20261106", 0.3172)], set())
        _a1 = trading_age("20261106", today=date(2026, 11, 7), days=_e7d)
        if len(_b1) != 1 or _a1 != 0 or grade_break(_a1) != "WARN":
            bad.append(("E7① 当日断裂 ⇒ 判 WARN（容忍线内不许判红）",
                        (len(_b1), _a1, grade_break(_a1)), (1, 0, "WARN")))
        # ⑧② **能变红的回归**：同一断裂过了 1 个交易日（11-09 已收盘）仍无事件 ⇒ **必须 FAIL**
        #      负例化身：把 `grade_break` 改成恒 "WARN" ⇒ 本条立刻红（见交付报告的红/绿两次输出）
        _a2 = trading_age("20261106", today=date(2026, 11, 10), days=_e7d)
        if _a2 != 1 or grade_break(_a2) != "FAIL":
            bad.append(("E7② 断裂点已过 1 个交易日仍无事件 ⇒ 必须 FAIL",
                        (_a2, grade_break(_a2)), (1, "FAIL")))
        # ⑧③ 负例：断裂点日**有**对应事件 ⇒ 不许报（合法除权跳空）
        if find_breaks([("512220.SH", "20261106", 0.3172)], {("512220.SH", "20261106")}):
            bad.append(("E7③ 有同日事件 ⇒ 不许当断裂点", "有", "无"))
        # ⑧④ 负例：正常波动（|环比−1| ≤ 25%）⇒ 不许当断裂点
        if find_breaks([("510300.SH", "20261106", 0.90)], set()):
            bad.append(("E7④ |环比−1|≤25% 不许判断裂", "有", "无"))
        # ⑧⑤ 阈值不许放宽（调大 E7_MIN_MOVE ⇒ ④ 的 10% 跌幅更不会被看见；调小则造常红）
        if E7_MIN_MOVE > 0.25:
            bad.append(("E7⑤ 阈值被放宽（E7_MIN_MOVE 必须 ≤0.25）", E7_MIN_MOVE, 0.25))
        # ⑧⑥ 日历读不到 ⇒ fail-closed 判 FAIL（不许静默当通过）
        if grade_break(None) != "FAIL":
            bad.append(("E7⑥ 日历读不到 ⇒ 必须 FAIL（fail-closed）", grade_break(None), "FAIL"))
        # ── ⑧⑦ **折算闭环回归**（2026-11-08，512220.SH 1:3 拆分；本域与落地侧的共同判据）──
        #   现场数字全部取自源原样字节（`D:\A-data\raw\etf\2026-11-06\512220.SH.day.*`）：
        #     bfq 2.749（11-05）/ 0.872（11-06）；qfq 已按 1/3 复权（0.916 → 0.872）；
        #     公告：《…份额拆分…公告》**拆分比例 1:3，权益登记日及拆分日 2026-11-05，除权日 2026-11-06**。
        #   ⇒ **adj_factor 必须为折算阶跃**（1.0 → 3.0），否则 close_adj 出现 −68.3% 假跳空。
        #   负例化身：把下面 `_f_ok` 改回 1.0（= 本次修复前的现场：两日因子都停在 1.0）⇒ 本条必红。
        _raw_pr, _raw_ev = 2.749, 0.872              # 11-05 / 11-06 原始收盘
        _f_ok = 3.0                                  # 折算后因子（1:3 ⇒ 份额 ×3，因子上台阶）
        _adj_ok = _raw_ev * _f_ok / _raw_pr          # = 0.9516…（真实当日收益 −4.8%）
        _adj_bad = _raw_ev * 1.0 / _raw_pr           # = 0.3172…（修前现场 −68.3%）
        if find_breaks([("512220.SH", "20261106", _adj_ok)], set()):
            bad.append(("E7⑦ 口径正确（因子 1.0→3.0）⇒ 折算日**不许**判断裂",
                        round(_adj_ok, 4), "无"))
        _br_bad = find_breaks([("512220.SH", "20261106", _adj_bad)], set())
        if len(_br_bad) != 1 or abs(float(_br_bad[0][2]) - _adj_bad) > 1e-9:
            bad.append(("E7⑦ 把因子改回 1.0（修前现场）⇒ **必须**判断裂 −68.3%",
                        _br_bad, "1 条 0.3172"))
        # 同日有事件 ⇒ 合法的除权跳空（与 ⑧③ 同源，但这里用**现场真实比值**再钉一次）
        if find_breaks([("512220.SH", "20261106", _adj_bad)],
                       {("512220.SH", "20261106")}):
            bad.append(("E7⑦ 事件入表后同一个跳空**不许**再报（闭环终点）", "有", "无"))
        # ⑤ **塌方不在最后一天也必须点名**（04-01 ③ 的"广度闸门不得只看最新日"）：
        #    中间 10-16 只剩 3 只、之后 10-19~10-23 恢复到 1,950 ⇒ 旧口径只看最新日会全绿。
        _早段 = [(f"2026-10-{d}", 1958) for d in (14, 15)] + [("2026-10-16", 3)] \
            + [(f"2026-10-{d}", 1950) for d in (19, 20, 21, 22, 23)]
        if [d for d, _n, _f in day_symbol_shortfall(_早段)["bad"]] != ["20261016"]:
            bad.append(("E6⑤ 塌方在窗口中部（最新日已恢复）⇒ 仍必须点名 20261016",
                        [d for d, _n, _f in day_symbol_shortfall(_早段)["bad"]], ["20261016"]))
        # ── E8（DEF-20261104-01 ③）：源侧健康度连续 2 个交易日 <90% ──────────────────
        def _run(day, frac=None, denom=2632, pulled=1000, at_hh="17:00", **kw):
            r = {"at": f"{day} {at_hh}:00", "denom": denom, "pulled": pulled,
                 "codes": denom, "aborted": False, "rc": 0}
            if frac is not None:
                r["cum_frac"] = frac
            r.update(kw)
            return r
        # ① 现场形状：连续 2 天当日累计 50% ⇒ 必须 FAIL
        _h1 = source_health_days([_run("2026-11-05", 0.5), _run("2026-11-06", 0.52)])
        if _h1["verdict"] != "FAIL" or _h1["max_run"] != 2:
            bad.append(("E8① 连续 2 天 50%/52% ⇒ 必须 FAIL", _h1["verdict"], "FAIL"))
        # ② 只有最新一天低 ⇒ WARN（单日抖动不判红，但必须可见）
        _h2 = source_health_days([_run("2026-11-05", 0.95), _run("2026-11-06", 0.31)])
        if _h2["verdict"] != "WARN" or _h2["max_run"] != 1:
            bad.append(("E8② 只最新一天 31% ⇒ WARN", _h2["verdict"], "WARN"))
        # ③ 两天都 ≥90% ⇒ OK（假红检测）
        _h3 = source_health_days([_run("2026-11-05", 0.92), _run("2026-11-06", 0.97)])
        if _h3["verdict"] != "OK":
            bad.append(("E8③ 92%/97% ⇒ OK", _h3["verdict"], "OK"))
        # ④ 同日多轮取最后一轮：早轮 5% + 末轮 93% ⇒ OK（当日累计语义，不许拿早轮判红）
        _h4 = source_health_days([_run("2026-11-06", 0.05, at_hh="10:51"),
                                  _run("2026-11-06", 0.93, at_hh="17:00")])
        if _h4["verdict"] != "OK" or _h4["per_day"][0][3] != 2:
            bad.append(("E8④ 同日两轮取末轮（5%→93%）⇒ OK", (_h4["verdict"], _h4["per_day"]), ("OK", 2)))
        # ⑤ 老轮次（无 denom/cum_frac）⇒ 不可判定：不判红、但必须列进 unknown_days
        _h5 = source_health_days([{"at": "2026-11-04 17:34:00", "pulled": 1005, "aborted": False},
                                  _run("2026-11-05", 0.95)])
        if _h5["verdict"] != "OK" or _h5["unknown_days"] != ["2026-11-04"]:
            bad.append(("E8⑤ 无 denom/cum_frac 的老轮次 ⇒ 不可判定（不判红、要点名）",
                        (_h5["verdict"], _h5["unknown_days"]), ("OK", ["2026-11-04"])))
        # ⑥ 阈值/连续天数不许放宽（调大 min_frac 或调小 E8_DAYS ⇒ ① 会变绿）
        if E8_MIN_FRAC > 0.9 or E8_DAYS > 2:
            bad.append(("E8⑥ 阈值被放宽（min_frac 必须 ≤0.9、连续天数必须 ≤2）",
                        (E8_MIN_FRAC, E8_DAYS), (0.9, 2)))
        # ⑦ 老板 2026-11-19 派的正面用例：连续两天 **80%** ⇒ 必须 FAIL
        #    （85.9%/88% 这种"差一点"的日子也算低；阈值是 90%，不是"塌方才算"）
        _h7 = source_health_days([_run("2026-11-17", 0.80), _run("2026-11-18", 0.80)])
        if _h7["verdict"] != "FAIL" or _h7["max_run"] != 2:
            bad.append(("E8⑦ 连续 2 天 80% ⇒ 必须 FAIL", _h7["verdict"], "FAIL"))
        # ⑧ 一天 80% + 下一天 97% ⇒ **不红**（单日不足但次晨已补齐 = 正常恢复路径，
        #    仍由 E6/E1b 判数据；本条只判"连续未取够"）
        _h8 = source_health_days([_run("2026-11-17", 0.80), _run("2026-11-18", 0.97)])
        if _h8["verdict"] != "OK" or _h8["max_run"] != 1:
            bad.append(("E8⑧ 80% 后 97%（已恢复）⇒ 不红", _h8["verdict"], "OK"))
        # ⑨ 🔴 熔断轮**不许当豁免**：`aborted=True` 且带真读数（denom=1980 / cum_frac=0.4，
        #    2026-11-18 17:00 现场形状）连两天 ⇒ FAIL。落地方 2026-11-19 起在熔断收口也写
        #    这份读数（`gate_snapshot`）；此前写 `denom=0` ⇒ 落进 unknown ⇒ 本条判不出红。
        _h9 = source_health_days([_run("2026-11-17", 0.40, denom=1980, pulled=789, aborted=True, rc=1),
                                  _run("2026-11-18", 0.40, denom=1980, pulled=789, aborted=True, rc=1)])
        if _h9["verdict"] != "FAIL" or _h9["unknown_days"]:
            bad.append(("E8⑨ 熔断两天（aborted=True，带真 denom/cum_frac 0.40）⇒ FAIL，不许当豁免",
                        (_h9["verdict"], _h9["unknown_days"]), ("FAIL", [])))

        # ⑩ 熔断自动兜底的**可观测性**（2026-11-19 加，只报不判）：取**最近一条**带
        #    `auto_fallback` 的轮次；老轮次的 `None` 不算记录；全无 ⇒ None。
        #    负例化身：去掉 `reversed` ⇒ 拿到最老一条；去掉 `isinstance(v, dict)` ⇒ None 被当记录。
        _af_runs = [_run("2026-11-17", 0.95),
                    _run("2026-11-18", 0.98, auto_fallback={"reason": "all_cooling",
                                                           "to": "batch", "pulled": 1934,
                                                           "fallback_s": 6.7}),
                    _run("2026-11-19", 0.97)]
        _af10 = last_auto_fallback(_af_runs)
        if not (_af10 and _af10.get("reason") == "all_cooling"
                and _af10.get("pulled") == 1934):
            bad.append(("E8⑩ 只报不判：取最近一条带 auto_fallback 的轮次", _af10, _af_runs[1]))
        if last_auto_fallback([_run("2026-11-17", 0.95), {"at": "2026-11-04 17:34"}]):
            bad.append(("E8⑩ 老轮次/无该字段 ⇒ 必须是 None（不许把 None 当兜底记录）",
                        last_auto_fallback([{"at": "2026-11-04 17:34"}]), None))

        print("判据自检：%s" % ("通过（原 6 档 + E1b 阈值 6 档 + 交易日口径 6 例 + 三态可分 1 例"
                              " + E6 五例（含早段塌方 1 例）+ E8 十例（源侧健康度）"
                              " + 接线级 WARN 四例 + 现场复现 1 例 + E7 七例"
                              "（含 512220 折算闭环 3 例））"
                              if not bad else f"不通过 {bad}"))
        return 1 if bad else 0
    r = probe(sample=a.sample)
    ok = r["fail"] == 0
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "etf-qc", "data": r}, ensure_ascii=False))
    else:
        for c in r["checks"]:
            mark = {"OK": "✓", "WARN": "⚠", "FAIL": "✗"}[c["level"]]
            print(f"  {mark} {c['name']}  {c['detail']}")
        # ⚠️ 摘要行**不写 WARN 字样**：门禁的「判读」列按输出尾部 12 行里的 WARN/SKIP 判读，
        # 写 "WARN 0" 会让"零告警"被误判成有告警（长期误报会训练人忽略告警）。
        print("结论：%s（FAIL %d / 告警 %d）" % ("PASS" if ok else "FAIL", r["fail"], r["warn"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
