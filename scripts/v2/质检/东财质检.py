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
    ]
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
