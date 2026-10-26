# -*- coding: utf-8 -*-
r"""东财域质检（只读）：账本/实存/接口声明三向对账 + 结构判据 + 新鲜度。

用法：%PY% scripts\v2\质检\东财质检.py [--json] [--self-test]

配套 \`scripts\v2\落地\东财落地.py\`（六族：lhb/margin/block/lockup/holder/dividend）。
本脚本**只读**（\`ro=True\`），可进 \`门禁.py\`；不连网 —— "接口声明量"取自落地时记的账本。

判据（每条都能红）：
  A1 表与账本存在（首次未落地 ⇒ SKIP 不算红，见 A0）
  A2 **三向对账**：账本 rows == 表实存 == 接口声明（少一行即 FAIL —— 防"翻页截断"这类静默丢行）。
     ⚠️ 窗口型数据集（holder/lockup）是**滑动窗口**：落盘按窗口 DELETE+INSERT ⇒ 新窗口一落就改写
     重叠区旧行，旧批的"实存 == 账本"不再是有效不变量 ⇒ 只对**未被后续窗口覆盖**的批次严格对账
     （`superseded_batches()`；被覆盖的旧批在输出里显式标注，不静默跳过）
  A3 ts_code 格式：必须 \`.SH\`/\`.SZ\`/\`.BJ\` 结尾（东财给 SECUCODE，映射错会串市场）
  A4 规模/金额列非负（rzye/deal_amt/free_shares/…；负数多为单位或字段错位）
  A5 主键唯一性（**allow_dup 的族只报组数**：大宗交易无自然键，见落地脚本注释）
  A6 新鲜度：各族最新批次日 vs 业务层最新交易日，差 > 5 个交易日 ⇒ **FAIL（rc=1）**（按**交易日**判，
     不按日历天 —— 否则长假必假红，2026-10-04 已在健康检查上踩过一次）。
     ⚠️ 交易日数**必须** `COUNT(DISTINCT trade_date)`：`day_adj` 是「每票一行」的日线表，
     `COUNT(*)` 数的是"股票-日行数" —— 2026-10-12 实测区间内 5,208 行其实只有 **1 个交易日**，
     于是"落后 1 天"被放大成"落后 5,208 天"、判据恒红。语义由 `--self-test` 钉住（落地回归 EM-06）
  A7 **台账连续空批**（2026-10-23 加，DEF-20261021-05 验收项）：日频四族里连续 **≥2 个交易日**
     的批次都是 0 行 ⇒ **FAIL**。`status='ok'` 但 `rows=0` 同样算空批 —— 那是旧版落地脚本的
     语义 bug（空批记成成功），`ok 0 0 0` 就是这么连了 9 天没人发现。单日 0 行只记信息
     （龙虎榜当天可能确实没上榜 ⇒ 单日空**不许**判红，否则训练人忽略告警）。
  A8 **原始层应答体 ⇄ 湖 跨线对账**（2026-10-23 加，**核心验收项**）：日频四族在最近
     `RAW_WINDOW_TRADING_DAYS` 个交易日里逐日核「原始层那份文件里到底有没有数据行」：
       · 湖有该日 & 原始层有真字节 ⇒ ✓
       · 湖有该日 & 原始层**缺失/是空壳** ⇒ ✗（湖里的数据没有源原样字节可追溯）
       · 湖**无**该日 & 原始层是**空壳** ⇒ ✗（**假绿本源**：`raw/eastmoney/2026-10-20/margin.gz`
         存在、内容是 `{"success":false,...,"code":9201}`，旧判据看到"文件在"就判新鲜）
       · 湖无该日 & 原始层有真字节 ⇒ ✗（落地断了：源给了字节却没进湖）
       · 两侧都无 ⇒ 只记数（"该日该有"由 A6 负责，不在这里重复判红）
     ⚠️ 这条**必须读应答体**（不是看文件存在）：`raw_body_summary()` 认两种形态 ——
     单片源响应 / 多页合并的 JSON 数组 `[<页1>,<页2>,…]`。

跑法：%PY% scripts\v2\质检\东财质检.py [--json]
"""
from __future__ import annotations

import json
import sys

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, r"E:\A-data\scripts\v2\落地")

SCHEMA = 1
SPECS = {                       # 表 → (日期列, 主键, 非负列, 是否允许重复键)
    # ⚠️ net_amt **不在**非负清单里：龙虎榜"净买额"天然可为负（净卖出）
    # —— 2026-10-12 首跑实测 82 行里 42 行为负，是**判据写错**而不是数据错。
    # 判据把合法数据判红 = 训练人忽略告警（本仓明令禁止），故只对**总额类**列判非负。
    # 每日估值/股本：流通股本（CYQ 换手率的输入）+ 流通市值 + 东财行业
    "em_valuation": (["trade_date"], ["trade_date", "ts_code"],
                     ["free_shares", "total_shares", "free_mcap", "total_mcap"], False),
    "em_lhb": (["trade_date"], ["trade_date", "ts_code", "trade_id"],
               ["buy_amt", "sell_amt", "deal_amt"], False),
    "em_margin": (["trade_date"], ["trade_date", "ts_code"],
                  ["rzye", "rzmre", "rzche", "rqye", "rzrqye"], False),
    "em_block": (["trade_date"], ["trade_date", "ts_code", "deal_price", "deal_volume"],
                 ["deal_price", "deal_volume", "deal_amt"], True),
    "em_lockup": (["free_date"], ["free_date", "ts_code", "shares_type"],
                  ["free_shares", "lift_mcap"], False),
    "em_holder": (["end_date"], ["end_date", "ts_code"], ["holder_num"], False),
    "em_dividend": (["ex_date"], ["ex_date", "ts_code", "notice_date"], ["bonus_rmb"], False),
}
FRESH_TRADING_DAYS = 5
#: A7/A8 只判**日频四族**：它们的日期列 = 请求日、每天一份原始层响应。
#: 窗口族（lockup/holder/dividend）的日期列不是请求日（窗口跨越/未来日）⇒ 逐日对照会一片假红。
DAY_MODE = ("valuation", "lhb", "margin", "block")
#: A8 回看窗口（交易日）。10 个交易日足够覆盖"日更断了半个月还没人发现"这类形态。
RAW_WINDOW_TRADING_DAYS = 12


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("东财质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def gap_trading_days(con, latest, base) -> int:
    """A6 新鲜度差距 = 区间 (latest, base] 内的**交易日**数（左开右闭）。

    🔴 必须 COUNT(DISTINCT trade_date)（2026-10-12 修的真 bug）：day_adj 是**每票一行**的日线表，
    COUNT(*) 数出来的是"股票-日行数" —— 实测区间 (2026-10-09, 2026-10-12] 有 5,208 行，
    去重后只有 **1 个交易日**，于是"落后 1 个交易日"被判成"落后 5,208 个交易日"、判据恒红。
    语义回归：本文件 `--self-test` + `落地回归` EM-06。
    """
    return con.execute(
        "SELECT COUNT(DISTINCT trade_date) FROM day_adj WHERE trade_date > ? AND trade_date <= ?",
        [latest, base]).fetchone()[0]


def superseded_batches(led) -> set:
    """窗口型数据集（holder/lockup）：返回「已被**更晚的重叠窗口**改写」的批次键集合。

    led 行 = (batch_key, rows, api_count, fetched_at)。落盘是「按窗口 DELETE + INSERT」
    （东财落地.py land()），所以新窗口一落，**重叠区的旧行就被改写** —— 旧批的
    "实存 == 账本" 不再是有效不变量（2026-10-12 补跑实测：lockup 旧批 451→456、
    holder 旧批 5438→5428，而两个**新窗口自身**的三向对账都通过 ⇒ 是判据错，不是数据错）。
    ⇒ 只对未被覆盖的批次严格对账（含最新窗口），被覆盖的旧批显式标注、不静默跳过。
    回归：本文件 `--self-test` + 落地回归 EM-06；落地回归 EM-01 复用本函数。
    """
    items = []
    for row in led:
        key = str(row[0])
        a, b = (key.split("~") + [""])[:2]
        if not b:
            b = a
        ts = str(row[3]) if len(row) > 3 and row[3] is not None else ""
        items.append((key, a, b, ts))
    out = set()
    for i, (k1, a1, b1, t1) in enumerate(items):
        for j, (k2, a2, b2, t2) in enumerate(items):
            if i != j and t2 > t1 and a2 <= b1 and a1 <= b2:   # 更晚创建 + 窗口重叠
                out.add(k1)
                break
    return out


def _trading_days() -> list[str]:
    """交易日列表（`YYYYMMDD` 升序）；日历不可用 ⇒ `[]`（调用方退回"不判/不连坐"）。

    唯一真相源是 `scripts\\v2\\交易日历.py`（本判据不自带日历；读不到就直接放弃判定，
    而不是猜"工作日=交易日"—— 猜出来的判据会在长假上假红/假绿）。
    """
    try:
        from 交易日历 import read_calendar, open_days
        return [str(d) for d in open_days(read_calendar())]
    except Exception:                                        # noqa: BLE001
        return []


def raw_body_summary(payload: bytes) -> dict:
    """原始层一份文件 → `{chunks, success, rows, shell, why}`。

    `shell=True` 表示**这份文件里没有任何数据行**（`success=false` 或 `result.data` 空）——
    它存在**不构成**"数据已进湖"的证据，这正是 DEF-20261021-05 的假绿本源。
    两种形态都要认：多页合并 = JSON 数组 `[<页1>,…,<页n>]`（`_原始层助手.join_chunks`），
    单片 = 源响应对象本身。
    """
    try:
        v = json.loads(payload.decode("utf-8"))
    except Exception as e:                                   # noqa: BLE001
        return {"chunks": 0, "success": None, "rows": 0, "shell": True,
                "why": f"解析失败 {type(e).__name__}: {str(e)[:80]}"}
    docs = v if isinstance(v, list) else [v]
    rows, succ, why = 0, [], []
    for d in docs:
        if not isinstance(d, dict):
            continue
        s = d.get("success")
        succ.append(bool(s))
        if s is False:
            why.append(f"code={d.get('code')} {d.get('message')}")
        res = d.get("result")
        if isinstance(res, dict):
            rows += len(res.get("data") or [])
    shell = rows == 0
    return {"chunks": len(docs), "success": (all(succ) if succ else None),
            "rows": rows, "shell": shell,
            "why": ("；".join(dict.fromkeys(why)) or "result.data 为空（rows=0）") if shell else ""}


def empty_runs(led: list, trading: list[str]) -> list[list[str]]:
    """台账批次 → **连续空批**分段（只按交易日连坐）。`led` 行 = `(batch_key, status, rows)`。

    🔴 判空看 `rows==0`，**不看 status**：旧版落地脚本把空批记成 `ok`
    （`"ok" if recs or api_count == 0 else "empty"`）—— `ok 0 0 0` 就是这么连了 9 天没人发现。
    ⚠️ 周末/节假日的空批**不参与连坐**：日更链每天都跑，周末天然 0 行，
    把它们算进去会让每个周一都假红（长期误报 = 训练人忽略告警，本仓明令禁止）。
    """
    tset = {str(x).replace("-", "") for x in trading}
    runs: list[list[str]] = []
    cur: list[str] = []
    for k, _st, n in led:
        a, b = (str(k).split("~") + [""])[:2]
        d8 = (b or a).replace("-", "")
        if int(n or 0) == 0 and d8 in tset:
            cur.append(a)
        else:
            if len(cur) >= 2:
                runs.append(cur)
            cur = []
    if len(cur) >= 2:
        runs.append(cur)
    return runs


def _fmt_days(days: list[str], n: int = 6) -> str:
    """日子列表压缩成一行（超过 n 个用 `~` 收尾，别把判据打出几屏）。"""
    if not days:
        return "—"
    if len(days) <= n:
        return "、".join(days)
    return f"{'、'.join(days[:n])} … 共 {len(days)} 天（{days[0]} ~ {days[-1]}）"


def check_ledger_runs(con, trading: list[str]) -> dict:
    """A7 台账连续空批审计（日频四族）。返回 `{族: (ok, msg, details)}`。"""
    out: dict = {}
    for name in DAY_MODE:
        led = con.execute("SELECT batch_key, status, rows FROM em_import_log WHERE dataset=? "
                          "ORDER BY batch_key", [name]).fetchall()
        if not led:
            continue
        runs = empty_runs(led, trading)
        flat = [d for r in runs for d in r]
        zero = sum(1 for r in led if int(r[2] or 0) == 0)
        legacy = sum(1 for r in led if int(r[2] or 0) == 0 and str(r[1]) == "ok" and r[0] in
                     {f"{d}~{d}" for d in flat})
        warn_extra = (f"｜其中 {legacy} 批被记成 ok（旧语义：0 行也算成功）" if legacy else "")
        if runs:
            out[name] = (False,
                         f"连续空批 {len(flat)} 个交易日（{_fmt_days(flat)}）"
                         f"｜台账 {len(led)} 批中 0 行的 {zero} 批{warn_extra}"
                         f" ⇒ 日更/补拉链在空转（源侧未发布 or 参数失效），不是「当天恰好没数据」",
                         {"runs": runs, "zero_batches": zero, "legacy_ok_zero": legacy})
        else:
            out[name] = (True,
                         f"台账 {len(led)} 批（0 行 {zero} 批，均不足连续 2 个交易日）"
                         f"｜阈值：连续 ≥2 交易日空批即红",
                         {"runs": [], "zero_batches": zero})
    return out


def check_raw_cross(con, base, trading: list[str],
                    window: int = RAW_WINDOW_TRADING_DAYS) -> dict:
    """A8 原始层**应答体** ⇄ 湖 跨线对账（日频四族）。返回 `{族: (ok, msg, details)}`。

    为什么必须读应答体（DEF-20261021-05）：`原始层质检.py` RW-3 只看"原始层最新日目录 vs lake
    最新日"，而 `raw\\eastmoney\\2026-10-20\\margin.gz` **存在**（89 字节的
    `{"success":false,...,"code":9201}` 空壳）⇒ 判据打印「✓ 新鲜度：原始层 2026-10-20 /
    lake 2026-10-12」——**文件存在被当成了数据进湖**。本判据从字节里读 `success`/`data` 行数，
    把"空壳"（有文件、无数据）与"真字节"分开，再与湖里该族**逐日**对照。
    """
    import 原始层 as RAW
    out: dict = {}
    if base is None or not trading:
        return out
    try:                                    # 唯一真相源：原始层规则的上线日（存量不补的口径）
        from 原始层规则 import INIT_HINT
        since = str(INIT_HINT.get("eastmoney") or "").replace("-", "")
    except Exception:                       # noqa: BLE001
        since = ""
    b8 = str(base).replace("-", "")[:8]
    days = [d for d in trading if d <= b8 and (not since or d >= since)][-window:]
    if not days:
        return out
    for name in DAY_MODE:
        tbl = f"em_{name}"
        try:
            lake_days = {str(r[0])[:10] for r in
                         con.execute(f"SELECT DISTINCT trade_date FROM {tbl}").fetchall()}
        except Exception as ex:                              # noqa: BLE001
            out[name] = (False, f"湖内日集合查询失败：{type(ex).__name__}", {})
            continue
        ok_days, shell_days, miss_days = [], [], []
        unlanded, both_absent, range_files = [], [], []
        for d8 in days:
            d = f"{d8[:4]}-{d8[4:6]}-{d8[6:8]}"
            has_lake = d in lake_days
            try:
                meta = RAW.read_meta("eastmoney", d, name) or {}
                payload = RAW.read("eastmoney", d, name)
            except Exception:                               # noqa: BLE001
                meta, payload = {}, None
            if payload is None:
                (miss_days if has_lake else both_absent).append(d)
                continue
            if raw_body_summary(payload)["shell"]:
                shell_days.append(d)                        # 空壳：有文件、无数据
                continue
            # 湖里没有该日，也不缺文件 —— 分两种情况：
            #   · 该文件是**跨日区间请求**的产物（`.meta.params.batch` 不是 `D~D`）⇒ 逐日不可判，
            #     只记信息（2026-10-21 实测：一晚上的区间补数把 22.6MB 写在 `2026-10-21/` 下，
            #     文件里根本没有 10-21 的行 ⇒ 它**也不能当 10-21 的追溯证据**）；
            #   · 单日请求的真字节却没进湖 ⇒ **落地断了**，判红。
            batch = str(((meta.get("params") or {}) if meta else {}).get("batch") or "")
            if batch and batch != f"{d}~{d}":
                range_files.append(d)
            elif has_lake:
                ok_days.append(d)
            else:
                unlanded.append(d)
        bad = bool(miss_days or shell_days or unlanded)
        parts = [f"判 {len(days)} 个交易日（{days[0][:4]}-{days[0][4:6]}-{days[0][6:]} ~ "
                 f"{days[-1][:4]}-{days[-1][4:6]}-{days[-1][6:]}）",
                 f"湖/原始层一致 {len(ok_days)} 天"]
        if shell_days:
            parts.append(f"🔴原始层空壳 {len(shell_days)} 天（{_fmt_days(shell_days)}）")
        if miss_days:
            parts.append(f"🔴湖有/原始层缺 {len(miss_days)} 天（{_fmt_days(miss_days)}）")
        if unlanded:
            parts.append(f"🔴原始层有真字节但未进湖 {len(unlanded)} 天（{_fmt_days(unlanded)}）")
        if range_files:
            parts.append(f"跨日区间请求写在目录日 {len(range_files)} 天（{_fmt_days(range_files)}，"
                         f"逐日不可判）")
        if both_absent:
            parts.append(f"两侧都无 {len(both_absent)} 天（{_fmt_days(both_absent)}，"
                         f"该日该不该有由 A6 新鲜度判）")
        out[name] = (not bad, "｜".join(parts),
                     {"window": days, "ok_days": len(ok_days), "shell_days": shell_days,
                      "missing_raw_days": miss_days, "unlanded_days": unlanded,
                      "range_day_files": range_files, "both_absent": both_absent,
                      "raw_since": since})
    return out


def _self_test() -> int:
    """纯自检（不连库、不联网）：钉住 A6 的语义 —— 数**交易日**，不是数行。"""
    import duckdb

    con = duckdb.connect()
    con.execute("CREATE TABLE day_adj(trade_date DATE, ts_code VARCHAR)")
    for d in ("2026-10-09", "2026-10-12"):                      # 2 个交易日
        for c in ("600000.SH", "000001.SZ", "920002.BJ"):       # × 3 只票 ⇒ 6 行
            con.execute("INSERT INTO day_adj VALUES (CAST(? AS DATE), ?)", [d, c])
    rows = con.execute("SELECT COUNT(*) FROM day_adj").fetchone()[0]
    checks = [
        ("合成表 = 6 行（每票一行，每日 3 行）", rows == 6, f"rows={rows}"),
        ("🔴 (10-08, 10-12] = 2 个**交易日**（COUNT(*) 会数成 6 ⇒ 本判据就是抓这个）",
         gap_trading_days(con, "2026-10-08", "2026-10-12") == 2,
         f"gap={gap_trading_days(con, '2026-10-08', '2026-10-12')}"),
        ("左开右闭：latest 当日不计 / base 当日计入",
         gap_trading_days(con, "2026-10-09", "2026-10-12") == 1,
         f"gap={gap_trading_days(con, '2026-10-09', '2026-10-12')}"),
        ("同一日 ⇒ 0", gap_trading_days(con, "2026-10-12", "2026-10-12") == 0,
         f"gap={gap_trading_days(con, '2026-10-12', '2026-10-12')}"),
        ("入参乱序（latest > base）⇒ 0，不出负数",
         gap_trading_days(con, "2026-10-12", "2026-10-09") == 0,
         f"gap={gap_trading_days(con, '2026-10-12', '2026-10-09')}"),
        ("阈值常量 = 5（改阈值须显式改这里，不许静默漂移）",
         FRESH_TRADING_DAYS == 5, f"FRESH_TRADING_DAYS={FRESH_TRADING_DAYS}"),
        ("窗口覆盖：日更型不重叠批次 ⇒ 谁都不被标记",
         superseded_batches([("2026-10-09~2026-10-09", 82, 82, "2026-10-12 10:00:47"),
                             ("2026-10-12~2026-10-12", 83, 83, "2026-10-12 20:36:42")]) == set(),
         "日更型不重叠"),
        ("窗口覆盖：旧窗口被更晚的重叠窗口覆盖 ⇒ 标记（holder 实测形态）",
         superseded_batches([("2026-06-11~2026-10-09", 5438, 5438, "2026-10-12 10:01:17"),
                             ("2026-06-14~2026-10-12", 5438, 5438, "2026-10-12 20:36:42")])
         == {"2026-06-11~2026-10-09"}, "只标旧批"),
        ("窗口覆盖：旧窗口被新窗口完全包含 ⇒ 也标记",
         superseded_batches([("2026-06-11~2026-06-20", 10, 10, "2026-10-12 09:00:00"),
                             ("2026-06-14~2026-10-12", 5438, 5438, "2026-10-12 20:36:42")])
         == {"2026-06-11~2026-06-20"}, "包含"),
        ("窗口覆盖：完全不重叠（早窗在晚窗之前）⇒ 不标记",
         superseded_batches([("2026-01-01~2026-01-31", 10, 10, "2026-02-01 09:00:00"),
                             ("2026-06-14~2026-10-12", 5438, 5438, "2026-10-12 20:36:42")]) == set(),
         "不重叠"),
        ("窗口覆盖：同刻（fetched_at 相同）不误杀",
         superseded_batches([("2026-10-09~2027-01-07", 451, 451, "2026-10-12 10:01:02"),
                             ("2026-10-12~2027-01-10", 456, 456, "2026-10-12 10:01:02")]) == set(),
         "同刻"),
        # ── 2026-10-23（DEF-20261021-05）新增：A7/A8 的语义回归。四条都能变红 ──
        ("🔴 A8 空壳应答（`success=false code=9201`）⇒ shell=True + 带理由",
         (lambda s: s["shell"] and "9201" in s["why"] and s["rows"] == 0)(
             raw_body_summary(json.dumps({"version": None, "result": None, "success": False,
                                          "message": "返回数据为空", "code": 9201},
                                         ensure_ascii=False).encode("utf-8"))),
         raw_body_summary(json.dumps({"success": False, "result": None,
                                      "code": 9201}).encode())),
        ("A8 多页合并形态（JSON 数组）⇒ 逐页累加 rows，不是只看第一页",
         (lambda s: (not s["shell"]) and s["rows"] == 3 and s["chunks"] == 2 and s["success"])(
             raw_body_summary(b'[{"success":true,"result":{"data":[{"a":1},{"a":2}]}},'
                              b'{"success":true,"result":{"data":[{"a":3}]}}]')),
         raw_body_summary(b'[{"success":true,"result":{"data":[{"a":1}]}},'
                          b'{"success":true,"result":{"data":[{"a":2}]}}]')),
        ("A8 单片真应答 ⇒ shell=False（判据看的是「体里有行」，不是「文件在」）",
         (lambda s: (not s["shell"]) and s["rows"] == 1 and s["chunks"] == 1)(
             raw_body_summary(b'{"success":true,"result":{"data":[{"SECUCODE":"000001.SZ"}]}}')),
         raw_body_summary(b'{"success":true,"result":{"data":[{"SECUCODE":"000001.SZ"}]}}')),
        ("🔴 A7 连续空批：`ok 0 0 0` 连 3 个交易日 ⇒ 判出 1 段（**旧版把它记成 ok，本判据不看 status**）",
         empty_runs([("2026-10-13~2026-10-13", "ok", 0), ("2026-10-14~2026-10-14", "ok", 0),
                     ("2026-10-15~2026-10-15", "ok", 0), ("2026-10-16~2026-10-16", "ok", 90)],
                    ["20261013", "20261014", "20261015", "20261016"])
         == [["2026-10-13", "2026-10-14", "2026-10-15"]],
         empty_runs([("2026-10-13~2026-10-13", "ok", 0), ("2026-10-14~2026-10-14", "ok", 0),
                     ("2026-10-15~2026-10-15", "ok", 0), ("2026-10-16~2026-10-16", "ok", 90)],
                    ["20261013", "20261014", "20261015", "20261016"])),
        ("A7 单日空批不算连坐（龙虎榜当天可能确实没上榜）",
         empty_runs([("2026-10-12~2026-10-12", "ok", 83),
                     ("2026-10-13~2026-10-13", "empty", 0),
                     ("2026-10-14~2026-10-14", "ok", 82)], ["20261012", "20261013", "20261014"])
         == [], ""),
        ("A7 周末空批不连坐（否则每个周一都假红）",
         empty_runs([("2026-10-16~2026-10-16", "ok", 90),
                     ("2026-10-17~2026-10-17", "ok", 0),
                     ("2026-10-18~2026-10-18", "ok", 0),
                     ("2026-10-19~2026-10-19", "ok", 88)],
                    ["20261016", "20261019"]) == [], ""),
    ]
    # ── A8 **端到端**负例（2026-10-26，DEF-20261024-01 验收③）──────────────────────
    # 上面几例只钉 `raw_body_summary` 的解析；验收③ 要的是"把该日 raw 换成空壳 ⇒ 判据判红"。
    # 这里把 `原始层` 模块整体换桩（`check_raw_cross` 内部是 `import 原始层` ⇒ 桩生效），
    # 在内存库里摆出"湖有 10-23、原始层 10-23 是空壳、10-22 正常"的现场。
    import sys as _sys8
    import types as _types8
    _REAL_DAY = b'{"version":"x","result":{"pages":1,"data":[{"SECUCODE":"000001.SZ"}]}}'
    _SHELL = (b'{"version":null,"result":null,"success":false,"message":"empty","code":9201}')
    _stub_bodies = {("2026-10-23", n): _SHELL for n in DAY_MODE}
    _stub_bodies.update({("2026-10-22", n): _REAL_DAY for n in DAY_MODE})
    _stub8 = _types8.SimpleNamespace(
        read=lambda domain, day, ident: _stub_bodies.get((day, ident)),
        read_meta=lambda domain, day, ident: ({"params": {"batch": f"{day}~{day}"}}
                                              if (day, ident) in _stub_bodies else {}))
    _saved_mod = _sys8.modules.get("原始层")
    _c8 = duckdb.connect()
    try:
        for _n in DAY_MODE:
            _c8.execute(f"CREATE TABLE em_{_n} (trade_date DATE)")
            for _d in ("2026-10-22", "2026-10-23"):
                _c8.execute(f"INSERT INTO em_{_n} VALUES (CAST(? AS DATE))", [_d])
        _sys8.modules["原始层"] = _stub8
        _res8 = check_raw_cross(_c8, "2026-10-23", ["20261022", "20261023"])
    finally:
        _c8.close()
        if _saved_mod is not None:
            _sys8.modules["原始层"] = _saved_mod
        else:
            _sys8.modules.pop("原始层", None)
    checks.append(("🔴 A8 端到端：湖有该日 + 原始层**空壳** ⇒ 必须判红（不是只看文件在）",
                   bool(_res8) and all(not ok for ok, _m, _de in _res8.values()),
                   (list(_res8.values())[0][1][:110] if _res8 else "无结果")))
    checks.append(("A8 端到端：空壳日被**点名**进 shell_days（红得有据，不是一刀切）",
                   bool(_res8) and all(_de["shell_days"] == ["2026-10-23"]
                                       for _ok, _m, _de in _res8.values()),
                   f"shell_days={[v[2]['shell_days'] for v in _res8.values()][:2]}"))
    bad = [c for c in checks if not c[1]]
    print(f"【东财质检 自检】{len(checks)} 项（不连库、不联网）")
    for name, ok, detail in checks:
        print(("  ✓ " if ok else "  ✗ ") + f"{name}｜{detail}")
    print(f"结论：{'全部通过' if not bad else 'FAIL ' + str(len(bad))}")
    return 0 if not bad else 1


def main(as_json: bool = False) -> int:
    import duckdb
    from lakedb import lake_attach

    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "biz", ro=True, use=True)
    items, fails, warns = [], [], []

    def add(name: str, ok: bool, msg: str, /, **det) -> None:
        items.append({"name": name, "ok": bool(ok), "message": msg, "details": det})
        if not ok:
            fails.append(name)

    have = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    if "em_import_log" not in have or not (set(SPECS) & have):
        add("A0", True, "尚无东财表/账本 ⇒ SKIP（先跑 东财落地.py）", skipped=True)
        print("东财域质检：SKIP（尚无东财表）")
        return 0

    # 基准：业务层最新交易日（新鲜度按交易日判）
    base = con.execute("SELECT MAX(trade_date) FROM day_adj").fetchone()[0]
    items.append({"name": "基准", "ok": True, "message": f"业务层最新交易日 {base}", "details": {}})

    for tbl, (dcols, keys, nonneg, allow_dup) in SPECS.items():
        if tbl not in have:
            add(f"{tbl}.存在", False, f"表 {tbl} 不存在（账本里有则不一致）")
            continue
        n = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        # A2 三向对账
        led = con.execute("SELECT batch_key, rows, api_count, fetched_at FROM em_import_log "
                          "WHERE dataset=?", [tbl.replace("em_", "")]).fetchall()
        if not led:
            add(f"{tbl}.账本", n == 0, f"表 {tbl} 有 {n} 行但账本无记录（绕过落地脚本写入？）")
        else:
            # 🔴 必须**按批次**对账，不能拿"整表行数"跟每批的账本比 ——
            # 2026-10-12 实测：valuation 回填 13 个季度快照后，整表 70,328 行
            # 与任何单批的账本行数都不等 ⇒ 误报 FAIL（门禁当场抓到）。
            # ⚠️ 窗口型数据集（holder/lockup）的批次是**滑动窗口**：新窗口一落就改写重叠区旧行
            # ⇒ 旧批的"实存 == 账本"不再成立（2026-10-12 补跑实测，见 superseded_batches）。
            sup = superseded_batches(led)
            dcol = dcols[0]
            bad = []
            for k, r, a, _ts in led:
                if k in sup:
                    continue
                a0, b0 = (str(k).split("~") + [""])[:2]
                try:
                    real = con.execute(
                        f"SELECT COUNT(*) FROM {tbl} WHERE {dcol} BETWEEN CAST(? AS DATE) "
                        f"AND CAST(? AS DATE)", [a0, b0]).fetchone()[0]
                except Exception as ex:                              # noqa: BLE001
                    bad.append(f"{k}: 对账查询失败 {type(ex).__name__}")
                    continue
                if real != r:
                    bad.append(f"{k}: 账本 {r} ≠ 实存 {real}")
                if a and r != a:
                    bad.append(f"{k}: 落盘 {r} ≠ 接口声明 {a}")
            msg = f"账本 {len(led)} 批 / 表 {n} 行"
            if sup:
                msg += f"｜旧窗口已被后续窗口改写、不再对账 {len(sup)} 批（{'、'.join(sorted(sup))}）"
            if bad:
                msg += f"｜{bad}"
            add(f"{tbl}.三向对账", not bad, msg, batches=len(led), rows=n, superseded=sorted(sup))
        # A3 ts_code 格式
        badcode = con.execute(
            f"SELECT COUNT(*) FROM {tbl} WHERE ts_code IS NULL OR NOT regexp_matches(ts_code, '\\.(SH|SZ|BJ)$')"
        ).fetchone()[0]
        add(f"{tbl}.ts_code", badcode == 0, f"非法 ts_code {badcode} 行", bad=badcode)
        # A4 非负
        neg = {}
        cols = {r[0] for r in con.execute(f"DESCRIBE {tbl}").fetchall()}
        for c in nonneg:
            if c in cols:
                k = con.execute(f"SELECT COUNT(*) FROM {tbl} WHERE {c} < 0").fetchone()[0]
                if k:
                    neg[c] = k
        add(f"{tbl}.非负", not neg, f"负值列 {neg or '无'}", neg=neg)
        # A5 主键重复（allow_dup 只报不判）
        if all(c in cols for c in keys):
            dup = con.execute(
                "SELECT COUNT(*) FROM (SELECT " + ", ".join(keys) + f" FROM {tbl} "
                "GROUP BY " + ", ".join(keys) + " HAVING COUNT(*) > 1)").fetchone()[0]
            if allow_dup:
                items.append({"name": f"{tbl}.重复键", "ok": True,
                              "message": f"重复键组 {dup}（该族无自然键，按日全量替换落盘）",
                              "details": {"dup_groups": dup, "allow_dup": True}})
            else:
                add(f"{tbl}.重复键", dup == 0, f"重复键组 {dup}", dup_groups=dup)
        else:
            add(f"{tbl}.重复键", False, f"缺主键列 {[c for c in keys if c not in cols]}")
        # A6 新鲜度（按交易日）
        dc = dcols[0]
        latest = con.execute(f"SELECT MAX({dc}) FROM {tbl}").fetchone()[0]
        if latest and base:
            gap = gap_trading_days(con, latest, base)
            okfresh = gap <= FRESH_TRADING_DAYS
            add(f"{tbl}.新鲜度", okfresh,
                f"最新批次 {latest}，落后基准 {gap} 个交易日（阈值 {FRESH_TRADING_DAYS}）", gap=gap)
            if not okfresh:
                warns.append(f"{tbl} 落后 {gap} 个交易日")

    # ── A7/A8（2026-10-23 加，DEF-20261021-05 核心验收项）────────────────────────
    # 为什么放在逐表循环之后：A7 只看账本、A8 要读原始层**应答体**，都不依赖 A2~A6 的中间量；
    # 分开写才能把"数据进去了吗"（A6）与"原始层那份文件到底有没有数据"（A8）两条线**分辨开**。
    trading = _trading_days()
    if not trading:
        add("A7/A8", True, "交易日历不可用 ⇒ 跳过连续空批/原始层应答体对账（不猜）", skipped=True)
    else:
        for name, (ok7, msg7, det7) in check_ledger_runs(con, trading).items():
            add(f"em_{name}.台账连续空批", ok7, msg7, **det7)
            if not ok7:
                warns.append(f"em_{name} 台账连续空批")
        for name, (ok8, msg8, det8) in check_raw_cross(con, base, trading).items():
            add(f"em_{name}.原始层应答体", ok8, msg8, **det8)
            if not ok8:
                warns.append(f"em_{name} 原始层应答体对账不过")
    con.close()

    ok = not fails
    if as_json:
        print(json.dumps({"schema": SCHEMA, "ok": ok, "command": "东财质检",
                          "data": {"items": items, "failures": fails, "warns": warns}},
                         ensure_ascii=False, default=str))
    else:
        print(f"【东财域质检】判据 {len(items)} 条")
        for i in items:
            print(("  ✓ " if i["ok"] else "  ✗ ") + f"{i['name']:<22}{i['message']}")
        # ⚠️ 0 告警时**不许出现 "WARN" 字样**：门禁的判读列按「结论行里有 WARN」判，
        # 恒印 "WARN 0" 会让本域长期挂着 WARN+SKIP 标记（2026-10-12 实测踩到）——
        # 长期误报会训练人忽略告警，正是本仓明令禁止的。
        tail = f"WARN {len(warns)}：{warns}" if warns else "无告警"
        print(f"结论：{'PASS' if ok else 'FAIL'}（FAIL {len(fails)}｜{tail}）")
    return 0 if ok else 1


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--json', '--self-test')
    _VALUE_FLAGS = ()
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="东财质检", allow_positional=False)
    if "--self-test" in sys.argv:                 # 纯自检：钉 A6 语义（不连库、不联网）
        sys.exit(_self_test())
    sys.exit(main("--json" in sys.argv))
