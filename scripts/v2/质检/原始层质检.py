# -*- coding: utf-8 -*-
r"""原始层质检 —— 「lake 有数据 ⇒ 原始层必须有源原样字节」的机械判据。

为什么立这条判据（2026-10-13 老板指示）
=========================================
规则：**进 DuckLake 的数据，必须先落原始层（源原样字节）**（见 `scripts\v2\原始层.py`）。
没有判据的规则等于没有规则 —— 本仓踩过的坑都是"约定写了、判据没有、静默失效"。

判据
=====
    RW-1 覆盖      规则表（`原始层规则.py`）里每个域：**lake 有数据的日子 ⇒ 原始层必须有文件**
      RW-1  粗判（按日）   某日"整个目录都没有正式文件" ⇒ FAIL
      RW-1  细判（按标识） 某日目录**在**、但该日 lake 里某些 (日 × 标识) 没有对应文件 ⇒ FAIL
      RW-1b gpcw          按期（非日频，见 `gpcw_check`）
      RW-1c etf           按交易日（对照 `fact/etf/etf_day` 自身，见 `etf_check`）
    RW-2 字节      抽样：`gunzip(文件)` 的 sha256 == `.meta` 登记值（篡改/截断必红）
    RW-3 新鲜度     各域原始层最新日 vs 该域 lake 水位（落后超容差 = WARN）
    RW-4 缺口账本   **已接受缺口**必须显式登记（区分「存量不补」与「真回归」）；
                   且**已补好的陈旧条目**必须摘除（`ledger_stale` ⇒ WARN，见下）

⚠️ **两种红的语义不同，不许混**：
   - 「已接受缺口」里的 = 登记在案的存量（如公告历史），**只报数、不判红**；
   - 不在账本里的 = **真缺口** ⇒ FAIL，补拉任务该修。
   账本在 `_state\原始层\已接受缺口.json`，补拉修好后必须**从账本里删掉**
   （否则判据会一直替它遮掩 —— 那就是静默降级）。
   🔴 **B-03（2026-10-18）**：上面这句原先只是**没有判据支撑的承诺** —— 账本里实测有
   **219 条「补拉已修好但没摘除」**的陈旧条目（该日原始层文件已在盘上），而没有任何判据
   看得见它。现在 `ledger_stale()` 每次跑都把它们点出来（WARN + 可 `--prune-ledger` 摘除）。
   为什么不用"条目生效超 N 天"作为判据：账本没有逐条时间戳（只有全局 `init_date`），
   按"生效天数"判会**天天报同一批且永远不消**（长期误报训练人忽略告警，总纲 §7 明列此教训）；
   "该缺口现在还需不需要"才是可消解、可动作的判据。

🔴 **细判为什么必须独立触发（B-01，2026-10-18 修）**
   原实现把细判循环**嵌在日级 `real_missing` 里**（`for d in real_missing: …`）⇒ 只有
   "**整日缺失**"时才会跑 —— 而那正是细判唯一无用的情形（整天没文件 ⇒ 每个标识当然都缺，
   日级判据已经报出来了）。真正需要细判的场景「**日目录在、缺部分标识**」**永不执行**。
   实测（只读）：`--only fut.kline --json` 报 `missing_days: 0 / missing_detail_total: 0`（绿），
   同一时刻 fut 有 **12 个 (交易日 × 合约)** 在对应日目录里没有文件（字节躺在**邻日目录**，
   因为落地 `期货日更.py` 的 `daykey=keep_days[-1]` 只写窗口末日一个目录）。
   现在细判的候选日 = `want_days` 里**日目录已存在**且未被账本接受的那些（部分覆盖的唯一现场）。

跑法
=====
    %PY% scripts\v2\质检\原始层质检.py                # 全判据
    %PY% scripts\v2\质检\原始层质检.py --self-test    # 合成负例自证"能红"
    %PY% scripts\v2\质检\原始层质检.py --json
    %PY% scripts\v2\质检\原始层质检.py --only fut.kline        # 窄化（只核一条规则）
    %PY% scripts\v2\质检\原始层质检.py --prune-ledger         # 摘除账本里**已修复**的陈旧条目

退出码：0 通过 / 1 有 FAIL / 2 用法错
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

import duckdb  # noqa: E402

import 原始层 as RAW            # noqa: E402
import 原始层规则 as RULES      # noqa: E402
from lakedb import lake_attach  # noqa: E402

LEDGER = ROOT / "_state" / "原始层" / "已接受缺口.json"
SAMPLE_N = 20                   # RW-2 抽样份数
#: 细判/etf 判据每天最多回看多少个交易日 —— **限量而非静默截断**：截断会在输出里显式报出。
#: 加它的理由（原实现就有 `[:200]`，只是**不说**）：规则表每加一个域就多一片全历史扫描，
#: 无上限的话门禁会被拖死；而"悄悄少判了"正是本仓最忌讳的静默失效。
DETAIL_DAY_LIMIT = 200
#: etf 逐日判据的回看上限（交易日）。该域的 `lake_since` 是硬起点（2026-10-19）⇒ 窗口
#: 每天长一格；上限只防"多年后一次扫几万天"，截断同样显式报出。
ETF_JUDGE_DAYS = 120
ETF_FACT_GLOB = "etf/etf_day/*.parquet"      # 相对 FACT_ROOT；ETF 事实层不在任何 lake 里
#: `--only <规则名>` 的窄化开关（`main()` 解析后设置；None = 不窄化，行为与旧版逐位相同）。
#: 加它的理由：本域全量 200s+，而"只想核一个新域"（P0-1 的 `idx.day`、P0-2 的 `xdxr`）也得跑全量
#: —— 独立验收那轮甚至跑到 26 分钟零输出（实测吃 1084s CPU，是**慢不是死**）。窄化只是**读数窗口**，
#: **不改任何判据口径**。
_ONLY_RULE: str | None = None
FRESH_TOL_DAYS = 3              # RW-3 容差（自然日）


# ---------------------------------------------------------------- 缺口账本

def load_ledger() -> dict:
    if not LEDGER.exists():
        return {}
    try:
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 缺口账本解析失败（{e}）—— 按空账本处理（会把存量算成缺口）")
        return {}


def save_ledger(doc: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_name(LEDGER.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, LEDGER)


def init_date_for(domain: str) -> str:
    """某域的"上线日"（原始层从这天起才要求有文件）—— 从 `原始层规则.INIT_HINT` 取。"""
    return str(RULES.INIT_HINT.get(domain, "2026-10-13"))


def init_ledger(uncovered_by_rule: dict) -> dict:
    """初始化账本：把**当前**的缺口一次性登记为"已接受存量"。

    ⚠️ 只在首次上线时用（把"上线前的历史"与"上线后的回归"分开）。
    每次调用都会**重建**（不追加），并把首登日写进 `init_date`（`@INIT` 的语义来源）。
    """
    doc = {
        "_说明": "原始层已接受缺口账本：这里登记的日子不判 FAIL（存量不补）；"
                 "补拉修好后必须删除对应条目，否则判据会替它遮掩。",
        "init_date": min((init_date_for(r["domain"]) for r in RULES.RULES),
                         default="2026-10-13"),
        "rules": {},
    }
    for k, v in (uncovered_by_rule or {}).items():
        days = sorted({str(x) for x in (v or []) if x})   # ⚠️ 必须是一维日期字符串列表
        if days:
            doc["rules"][k] = {"accepted": days, "n": len(days)}
    return doc


# ---------------------------------------------------------------- lake 侧

def lake_days(con, key: str, table: str, date_col: str,
              since: str | None = None) -> list[str]:
    """列出某表"有数据的日子"（YYYY-MM-DD）。date_col 为空时尝试 ts/time。

    `since`（可选）= **下推**的起点（`YYYY-MM-DD`）：调用方本来就只关心 `>= since` 的日子，
    把过滤交给 DuckDB 走 zonemap。**语义等价**（`check_rw1`/`uncovered_of` 拿到 days 后
    第一件事就是 `[d for d in days if d >= since]`），但量级差很多：实测
    `biz.minute_1_adj`（35.5 亿行）全表 distinct **180s**，带下推 **0.3s**。
    ⚠️ 只对 DATE/TIMESTAMP 列下推（VARCHAR 列照旧全扫，那些表都很小）。
    """
    alias = lake_attach(con, key, ro=True, use=False)
    cols = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if not cols:
        return []
    pick = ""
    for cand in ([date_col] if date_col else []) + ["trade_date", "date", "ann_date",
                                                    "pub_date", "ts", "funding_time"]:
        if cand and cand in cols:
            pick = cand
            break
    if not pick:
        return []
    # 🔴 2026-10-18 修（B-01 连带，**判据空转**）：原先靠**列名**猜类型
    #    （只把 `ts/funding_time/time/updated_at` 当 TIMESTAMP），而
    #    `biz.minute_1_adj.trade_time` 是 TIMESTAMP 却不在名单里 ⇒
    #    `replace(CAST(... AS VARCHAR),'-','')` 得到 `20261016 15:00:00`（19 字符）
    #    ⇒ 下面 `len(d) == 8` 全数丢弃 ⇒ **该规则恒报"lake 0 天"**，RW-1/RW-3 双双空转
    #    （实测：同一个表达式直接跑返回 **4318 天**，经本函数返回 **0 天**；
    #      规则 `biz.minute_1_adj` 因此长期"绿"，而它守的正是 A 股分钟覆盖）。
    #    现在改成**类型驱动**：不再有"漏登记一个列名"的失效姿势。
    expr = _day_expr(cols[pick], pick)
    where = f' where "{pick}" is not null'
    if since and _is_day(since) and ("TIMESTAMP" in cols[pick] or cols[pick] == "DATE"):
        where += f" and \"{pick}\" >= DATE '{since}'"
    rows = con.execute(
        f"select distinct {expr} as d from {alias}.\"{table}\"{where}"
    ).fetchall()
    return sorted({x for x in (_norm_day(r[0]) for r in rows) if x})


def _is_day(s: str) -> bool:
    """严格的 `YYYY-MM-DD` 判据（下推的 SQL 字面量只从这里来，防注入/防写错）。"""
    import re as _re
    return bool(_re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(s or "")))


def _day_expr(col_type: str, pick: str) -> str:
    """归一化表达式的**唯一来源**：按列类型选（不再按列名猜）。

    DATE / TIMESTAMP* ⇒ `strftime(CAST(col AS DATE),'%Y-%m-%d')`（**先 CAST 成 DATE**，
    否则 TIMESTAMP 会带出 ` 15:00:00`）；其余（VARCHAR 的 `YYYYMMDD`/`YYYY-MM-DD`）
    ⇒ `replace(CAST(col AS VARCHAR),'-','')`。
    """
    t = str(col_type or "").upper()
    if t == "DATE" or t.startswith("TIMESTAMP"):
        return f"CAST(strftime(CAST(\"{pick}\" AS DATE), '%Y-%m-%d') AS VARCHAR)"
    return f"replace(CAST(\"{pick}\" AS VARCHAR), '-', '')"


def _norm_day(raw) -> str:
    """任意归一化输出 → `YYYY-MM-DD`；认不出就返回 ""（由调用方丢弃）。

    ⚠️ 两种输入都要认（2026-10-18 实测踩到）：
      · **SQL 出来的字符串**（`_day_expr` 的输出：`2026-10-16` 或 `20261016`）；
      · **Python 的 `date`/`datetime`**（`lake_last_day` 取的是 `max(列)` **原值**，
        DuckDB 会给出 datetime 对象）。只认字符串时，TIMESTAMP 列会被判成"认不出" ⇒
        RW-3 静默变成 `原始层 - / lake -`（**判据空转**，正是本轮在修的那类缺陷）。
    """
    if raw is None:
        return ""
    if hasattr(raw, "strftime"):                     # date / datetime
        return raw.strftime("%Y-%m-%d")
    d = str(raw).replace("-", "")
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else ""


def lake_last_day(con, key: str, table: str, date_col: str) -> str:
    """某表"最新有数据的日子"（`YYYY-MM-DD`，空表/查不到返回 ""）。

    与 `lake_days(...)[-1]` **同语义**（归一化保序 ⇒ max 可交换），但只做一个 `max()`
    聚合而不是全表 `distinct` —— 实测 `biz.minute_1_adj`：distinct 180s / max(strftime) 110s /
    **max(列) 19s**。RW-3 只需要最新一天，没必要为它付 distinct 的钱。
    """
    alias = lake_attach(con, key, ro=True, use=False)
    cols = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if not cols:
        return ""
    pick = ""
    for cand in ([date_col] if date_col else []) + ["trade_date", "date", "ann_date",
                                                    "pub_date", "ts", "funding_time"]:
        if cand and cand in cols:
            pick = cand
            break
    if not pick:
        return ""
    row = con.execute(f"select max(\"{pick}\") from {alias}.\"{table}\"").fetchone()
    return _norm_day(row[0]) if row and row[0] is not None else ""


def lake_idents_of_day(con, key: str, table: str, date_col: str, day: str,
                       id_col: str) -> list[str]:
    """某一天里 lake 出现过的**标识列取值**（加密的 symbol 等；PRD 用 ident_lag 时）。"""
    alias = lake_attach(con, key, ro=True, use=False)
    cols = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if id_col not in cols:
        return []
    pick = date_col if date_col in cols else (
        "ts" if "ts" in cols else ("funding_time" if "funding_time" in cols else ""))
    if not pick:
        return []
    # ⚠️ 与 `lake_days` **同一套归一化**（同一个 `_day_expr`/`_day_lit`）：
    #    原先这里也按列名猜类型 ⇒ `biz.minute_1_adj.trade_time`(TIMESTAMP) 被当成字符串，
    #    日期字面量 `'20261016'` 永远比不过 `'20261016 15:00:00'` ⇒ **细判恒空**
    #    （B-01 的同族盲区：就算细判可达，这一层也会把它变成空转）。
    expr = _day_expr(cols[pick], pick)
    lit = _day_lit(cols[pick], day)
    rows = con.execute(
        f"select distinct \"{id_col}\" from {alias}.\"{table}\" "
        f"where {expr} = {lit} and \"{id_col}\" is not null"
    ).fetchall()
    return sorted(str(r[0]) for r in rows)


def _day_lit(col_type: str, day: str) -> str:
    """与 `_day_expr` **配套**的日子字面量（类型决定格式，两处必须成对改）。"""
    t = str(col_type or "").upper()
    if t == "DATE" or t.startswith("TIMESTAMP"):
        return f"'{day}'"
    return f"'{str(day).replace('-', '')}'"


# ---------------------------------------------------------------- 判据

def raw_days_of(domain: str) -> list[str]:
    d = RAW.RAW_ROOT / domain
    if not d.exists():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_dir() and p.name != "_index")


def check_rw1(con, ledger: dict) -> dict:
    """RW-1 覆盖：逐规则对照 lake 日子与原始层文件。

    `period_keyed=True` 的规则（非日频：pool 规则快照 / gpcw 期文件）**不做逐日对照**
    —— 它们的目录键不是"每天一个"（见 `原始层规则.NON_DAILY_DOMAINS`），
    逐日比对会一片假红；改为只判"该域有没有落过东西"。
    """
    per_rule: dict[str, dict] = {}
    for r in RULES.RULES:
        name = r["name"]
        domain = r["domain"]
        key = r["key"]
        # 🔴 `--only <规则名>` 窄化（2026-10-18 加）：本域全量要 200s+（12 条规则 × lake 查询 +
        #    D 盘目录遍历），并发时更久（独立验收那轮实测 26 分钟零输出、吃 1084s CPU = 慢不是死）
        #    ⇒ 只想核一个新域（如 `idx.day` / `xdxr`）也得跑全量。加窄化后单规则几秒。
        #    ⚠️ 这只是**读数窗口**窄化，不改任何判据口径；不带 `--only` 时行为逐位不变。
        if _ONLY_RULE and name != _ONLY_RULE:
            continue
        if r.get("period_keyed"):
            dom_files = list(RAW.iter_stored(domain))
            per_rule[name] = {
                "domain": domain, "period_keyed": True, "table": r.get("table", ""),
                "since": r.get("lake_since", ""), "lake_days": None,
                "raw_days": len({d for d, _i, _p in dom_files}),
                "raw_files": len(dom_files), "missing_days": 0,
                "accepted_excluded": 0, "missing_detail": [],
                "missing_detail_total": 0, "spec": r.get("spec", ""),
                "note": r.get("note") or RULES.NON_DAILY_DOMAINS.get(domain, ""),
            }
            continue
        if not key:
            continue
        # `since` 先算出来（lake_since 起点；@INIT ⇒ 用账本首登日）—— 它既是判据口径，
        # 也是给 `lake_days` 的**下推**提示（只影响速度，不影响结果，见其 docstring）。
        since = r.get("lake_since")
        if since == "@INIT":
            since = (ledger.get("init_date") or "1900-01-01")
        try:
            days = lake_days(con, key, r["table"], r.get("date_col", ""), since)
        except Exception as e:  # noqa: BLE001
            per_rule[name] = {"error": f"lake 查询失败：{type(e).__name__}: {e}"}
            continue
        want_days = [d for d in days if not since or d >= since]
        have = set(raw_days_of(domain))
        missing_days = [d for d in want_days if d not in have]

        # 粗判（按日）：缺口
        accepted = set((ledger.get("rules", {}).get(name, {}) or {}).get("accepted", []))
        real_missing = [d for d in missing_days if d not in accepted]

        # 细判（按 ident）：**独立触发**（B-01）—— 候选日 = `want_days` 里**日目录已存在**
        # 且未被账本接受的那些。为什么不把 `real_missing`（整日缺）也塞进来：
        #   · 那些日子的每个 ident 当然都缺，日级判据已经 FAIL 了，重复列举只增噪声；
        #   · 更重要的是"部分覆盖"与"整日缺失"这两种缺口的**处置不同**（前者要查落地口径，
        #     后者要跑补拉）—— 混在一个计数里会让读数失去可动作性。
        # ⚠️ 账本接受的日子仍被排除：账本记的是**日级**豁免（没有 ident 粒度），
        #    不放宽也不越权解释它。
        detail_missing: list[dict] = []
        id_col = r.get("id_col", "symbol")
        detail_days: list[str] = []
        n_ids_checked = 0
        truncated = False
        if r.get("ident_lag") and "{" in r["ident_lag"]:
            detail_days = [d for d in want_days if d in have and d not in accepted]
            truncated = len(detail_days) > DETAIL_DAY_LIMIT
            for d in detail_days[:DETAIL_DAY_LIMIT]:
                try:
                    ids = lake_idents_of_day(con, key, r["table"],
                                             r.get("date_col", ""), d, id_col)
                except Exception:  # noqa: BLE001
                    ids = []
                n_ids_checked += len(ids)
                for i in ids:
                    ident = r["ident_lag"].format(**{id_col: i, "ann_date": d,
                                                     "pub_date": d, "date": d})
                    if "*" in ident:
                        pref = ident.split("*")[0]
                        dd = RAW.RAW_ROOT / domain / d
                        hit = any(f.name.startswith(pref) and f.name.endswith(".gz")
                                  for f in dd.iterdir()) if dd.exists() else False
                    else:
                        hit = RAW.has(domain, d, ident)
                    if not hit:
                        detail_missing.append({"date": d, "ident": ident})

        per_rule[name] = {
            "domain": domain, "table": r["table"], "since": since,
            "lake_days": len(want_days), "raw_days": len(have & set(want_days)),
            "missing_days": len(real_missing),
            "accepted_excluded": len(missing_days) - len(real_missing),
            "missing_detail": detail_missing[:50],
            "missing_detail_total": len(detail_missing),
            "detail_days": len(detail_days), "detail_days_truncated": truncated,
            # 细判**实际查了多少个标识**（可观测性）：查 0 个而模板又带占位符 ⇒ 细判是空转的
            # （B-01 那一类"判据结构上跑不到"的早期信号 —— 数字摆在读数里，别靠人记得去查）。
            "detail_idents_checked": n_ids_checked,
            # 模板里的**非日派生**占位符（{symbol}/{ts_code}/…）：有它才"必须"逐标识核；
            # `{ann_date}`/`{pub_date}`/`{date}` 是"日"本身的占位符（ann/rep 那种），
            # 日级判据已等价覆盖 ⇒ 不算细判空转（否则那两条规则会天天报假 WARN）。
            "detail_placeholders": [p for p in re.findall(r"\{(\w+)\}", r.get("ident_lag") or "")
                                    if p not in ("ann_date", "pub_date", "date")],
            "spec": r.get("spec", ""),
        }
    return per_rule


def uncovered_of(con, ledger: dict) -> dict[str, list[str]]:
    """**初始化账本专用**：算出各规则当前缺失的日子（不带细判，快）。"""
    out: dict[str, list[str]] = {}
    for r in RULES.RULES:
        name, domain, key = r["name"], r["domain"], r["key"]
        if not key:
            continue
        since = r.get("lake_since")
        if since == "@INIT":
            since = (ledger.get("init_date") or "1900-01-01")
        try:
            days = lake_days(con, key, r["table"], r.get("date_col", ""), since)
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠️ {name}：lake 查询失败（{e}）—— 该规则跳过")
            continue
        want = [d for d in days if not since or d >= since]
        have = set(raw_days_of(domain))
        miss = sorted(d for d in want if d not in have)
        if miss:
            out[name] = miss
    return out


def gpcw_check(con) -> dict:
    """gpcw 期文件专用判据（**非日频**）：lake 里有的每个**报告期** ⇒ 原始层该有 zip。

    为什么单独写：gpcw 的目录键是**报告期**（`20260630` → `2026-06-30`），不是交易日
    ⇒ 塞进通用 `check_rw1` 的"逐日比"会一片假红（`NON_DAILY_DOMAINS` 已注明）。
    权威对照源 = `ducklake_fin.fin_import_log` 里 `source='gpcw'` 的实际文件清单。
    """
    out: dict = {"periods_in_lake": 0, "periods_have_raw": 0, "missing": []}
    try:
        alias = lake_attach(con, "fin", ro=True, use=False)
        rows = con.execute(
            f"select distinct period from {alias}.fin_import_log where source = 'gpcw'"
        ).fetchall()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        return out
    # period 可能是 DATE 或 VARCHAR('YYYYMMDD') —— 两种都要认
    periods: set[str] = set()
    for (p,) in rows:
        if p is None:
            continue
        s = str(p).replace("-", "").strip()
        if len(s) >= 8 and s[:8].isdigit():
            periods.add(s[:8])
    out["periods_in_lake"] = len(periods)
    # 原始层侧：目录名 `2026-06-30` → 紧凑 `20260630`
    have = {d.replace("-", "") for d, _i, _p in RAW.iter_stored("gpcw")}
    miss = sorted(p for p in periods if p not in have)
    out["periods_have_raw"] = len(periods) - len(miss)
    out["missing"] = miss
    return out


def check_rw2(sample_n: int = SAMPLE_N) -> dict:
    """RW-2 字节：抽样逐字节校验（篡改/截断必红）。"""
    out: dict[str, dict] = {}
    for dom in RAW.DOMAINS:
        stored = list(RAW.iter_stored(dom))
        if not stored:
            out[dom] = {"checked": 0, "bad": [], "skipped": "该域暂无原始层文件"}
            continue
        step = max(1, len(stored) // sample_n)
        picked = stored[::step][:sample_n]
        bad = []
        for date, ident, path in picked:
            import gzip
            import hashlib
            try:
                payload = gzip.decompress(path.read_bytes())
            except Exception as e:  # noqa: BLE001
                bad.append({"date": date, "ident": ident, "why": f"gunzip 失败：{e}"})
                continue
            want = ""
            m = path.with_name(path.name + ".meta")
            if m.exists():
                try:
                    want = json.loads(m.read_text(encoding="utf-8")).get("payload_sha256", "")
                except Exception:  # noqa: BLE001
                    want = ""
            if want and hashlib.sha256(payload).hexdigest() != want:
                bad.append({"date": date, "ident": ident, "why": "sha256 与 .meta 登记不符"})
        out[dom] = {"checked": len(picked), "total": len(stored), "bad": bad}
    return out


def check_rw3(con) -> dict:
    """RW-3 新鲜度：原始层最新日 vs lake 最新日。

    ⚠️ 用 `lake_last_day`（一个 `max()` 聚合）而不是 `lake_days(...)[-1]`：**同语义**，
      但不必为"最新一天"付全表 distinct 的钱（实测 `biz.minute_1_adj` 180s → 19s）。
    """
    out: dict[str, dict] = {}
    for r in RULES.RULES:
        name = r["name"]
        if not r.get("key"):
            # 非 lake 域（xdxr/etf）没有 lake 水位可比 —— 显式说明，别留一个看不懂的 error
            out[name] = {"lake_last": "", "raw_last": "", "lag_days": None,
                         "note": "非 lake 域：新鲜度由各域自己的判据负责（见文档 §判据）"}
            continue
        try:
            lake_last = lake_last_day(con, r["key"], r["table"], r.get("date_col", ""))
        except Exception as e:  # noqa: BLE001
            out[name] = {"error": str(e)[:120]}
            continue
        if not lake_last:
            out[name] = {"lake_last": "", "raw_last": "", "lag_days": None}
            continue
        rawd = raw_days_of(r["domain"])
        raw_last = rawd[-1] if rawd else ""
        lag = None
        if raw_last:
            from datetime import date
            y1, m1, d1 = (int(x) for x in lake_last.split("-"))
            y2, m2, d2 = (int(x) for x in raw_last.split("-"))
            lag = (date(y1, m1, d1) - date(y2, m2, d2)).days
        out[name] = {"lake_last": lake_last, "raw_last": raw_last, "lag_days": lag}
    return out


def etf_check(con) -> dict:
    """etf 域专用判据（RW-1c）：**事实层有的 (交易日 × ts_code) ⇒ 原始层该有那天的窗口响应**。

    为什么单独写（与 `gpcw_check` 同款安排）：ETF 事实层
    （`D:\\A-data\\fact\\etf\\etf_day\\*.parquet`）**不在任何 lake 里** ⇒ 通用 `check_rw1`
    取不到"lake 侧日集合"（规则 `etf.day` 的 `key=""`）。对照源换成**事实层 parquet 自身**。

    口径（窗口制源，与 `etf.day` 的 spec 逐字对应）：
      · 落地：腾讯 fqkline 的**源原样响应**按 `目录日 = 响应里最新的交易日`、
        `ident = <ts_code>.day.<fq>.<请求窗口>` 落盘（见 `ETF日更.py::_raw_land`）；
      · 判据：事实层在交易日 D 有行情的每只 `ts_code`，`raw/etf/D/` 下必须有 `<ts_code>.day.*`。
      ⚠️ 这一口径成立的前提是"**每个交易日都有一次全量拉取**"：某天的响应覆盖 [start, D]，
        所以只有"最新交易日 = D"的那次运行会把 D 的字节落进 `D/`。若某天**没跑**，
        那天的窗口字节**永久拿不到**（源只给最近 260 根）⇒ **必须红**，这正是本判据的价值。

    `lake_since` 走规则的硬起点（`@INIT` 不适用：接入前的窗口不可再生）；
    回看上限 `ETF_JUDGE_DAYS`，**截断会显式报出**（不静默少判）。
    """
    out: dict = {"since": "", "judged_days": 0, "codes_checked": 0, "missing_total": 0,
                 "missing": [], "truncated": False, "skipped": ""}
    rule = next((r for r in RULES.RULES if r["name"] == "etf.day"), None)
    since = str((rule or {}).get("lake_since") or "")
    if rule and since == "@INIT":
        since = ""            # 该规则刻意用硬起点；真出现 @INIT 就退化为"全部日子"
    out["since"] = since
    glob = (RAW.FACT_ROOT / ETF_FACT_GLOB).as_posix()
    if not RAW.FACT_ROOT.joinpath("etf", "etf_day").is_dir():
        out["skipped"] = f"事实层目录不存在（{glob}）"
        return out
    try:
        days = [str(r[0]) for r in con.execute(
            f"select distinct trade_date d from read_parquet('{glob}')"
            + (f" where trade_date >= DATE '{since}'" if since else "")
            + " order by 1").fetchall()]
    except Exception as e:  # noqa: BLE001
        out["error"] = f"事实层查询失败：{type(e).__name__}: {str(e)[:140]}"
        return out
    if not days:
        return out
    out["truncated"] = len(days) > ETF_JUDGE_DAYS
    days = days[-ETF_JUDGE_DAYS:]
    out["judged_days"] = len(days)
    try:
        rows = con.execute(
            f"select CAST(trade_date AS VARCHAR) d, ts_code from read_parquet('{glob}') "
            f"where trade_date >= DATE '{days[0]}'").fetchall()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"事实层逐行查询失败：{type(e).__name__}: {str(e)[:140]}"
        return out
    want: dict[str, set] = {}
    for d, c in rows:
        want.setdefault(str(d)[:10], set()).add(str(c))
    for d in days:
        codes = want.get(d) or set()
        out["codes_checked"] += len(codes)
        if not codes:
            continue
        dd = RAW.RAW_ROOT / "etf" / d
        have = {f.name for f in dd.iterdir()} if dd.exists() else set()
        for c in sorted(codes):
            if not any(n.startswith(f"{c}.day.") and n.endswith(".gz") for n in have):
                out["missing_total"] += 1
                if len(out["missing"]) < 50:
                    out["missing"].append({"date": d, "ident": f"{c}.day.*"})
    return out


def ledger_stale(ledger: dict) -> dict:
    """**已接受缺口的陈旧条目**（B-03）：该缺口现在已经不需要了，条目却还在替它遮掩。

    "已修复"的判据（只读、可复算）：账本里登记的那一天，**原始层目录现在已有正式文件**
    ⇒ 补拉（或某次日更）已经把缺口填上了 ⇒ 条目必须摘除。留着它的静态危害是**再基准化**：
    账本与 `init_date` 由 `--init-ledger` 一次性写入，只要有人重跑它、或把某条规则的
    `lake_since` 从 `@INIT` 换成更早的硬起点，这批条目立刻变成"已接受"豁免 ⇒
    **整段缺口静默消失，而判据还显示 RW-1 全绿**。

    还检查**孤儿条目**（规则名已不在 `RULES` 里，改名/退役后残留），同样是遮掩源。

    ⚠️ 只报 WARN **不自动删**：`--prune-ledger` 才真摘（显式、留痕），因为"判据自己改状态"
    会让下一次跑看不出"这里刚刚变过"。
    """
    out: dict = {"total": 0, "repaired": [], "repaired_n": 0, "orphan": [], "by_rule": {}}
    known = {r["name"] for r in RULES.RULES}
    for name, v in (ledger.get("rules") or {}).items():
        acc = [str(x) for x in (v or {}).get("accepted", []) if x]
        if not acc:
            continue
        out["total"] += len(acc)
        rule = next((r for r in RULES.RULES if r["name"] == name), None)
        dom = (rule or {}).get("domain") or name.split(".")[0]
        stale = []
        for d in acc:
            dd = RAW.RAW_ROOT / dom / d
            if dd.exists() and any(f.name.endswith(".gz")
                                   and not f.name.endswith(".gz.patched")
                                   for f in dd.iterdir()):
                stale.append(d)
        if stale:
            out["by_rule"][name] = len(stale)
            out["repaired_n"] += len(stale)
            out["repaired"].extend({"rule": name, "date": d} for d in stale[:20])
        if name not in known:
            out["orphan"].append(name)
    return out


def prune_ledger(ledger: dict) -> dict:
    """把**已修复**的陈旧条目从账本摘除（`--prune-ledger` 专用；只删"该日已有文件"的）。

    ⚠️ 判定与 `ledger_stale` 逐字同源（同一条件），避免"报的是一批、删的是另一批"。
    """
    gone: dict[str, list[str]] = {}
    for name, v in (ledger.get("rules") or {}).items():
        acc = [str(x) for x in (v or {}).get("accepted", []) if x]
        rule = next((r for r in RULES.RULES if r["name"] == name), None)
        dom = (rule or {}).get("domain") or name.split(".")[0]
        keep = []
        for d in acc:
            dd = RAW.RAW_ROOT / dom / d
            ok = (dd.exists() and any(f.name.endswith(".gz")
                                      and not f.name.endswith(".gz.patched")
                                      for f in dd.iterdir()))
            if ok:
                gone.setdefault(name, []).append(d)
            else:
                keep.append(d)
        v["accepted"] = keep
        v["n"] = len(keep)
    return {"removed": gone, "removed_n": sum(len(v) for v in gone.values()),
            "by_rule": {k: len(v) for k, v in gone.items()}}


# ---------------------------------------------------------------- 自检


def _self_test_domains() -> list[str]:
    """自检要"逐域补一天"的域集合 —— **从规则表推导**，不硬编码。

    🔴 为什么要有这个函数（2026-10-13 接续轮）：原自检只写 crypto/ann/rep 三个域，
    而断言遍历 `RULES.RULES` **全表** ⇒ 规则表每登记一个新日频域（先 `eastmoney.*`、
    后 `fut.*`）这两项就**恒 FAIL** —— 是"自检前提与实现漂移"，不是实现缺陷。
    推导式写法让"以后再加域"自动跟上：漏写某个域 ⇒ 下面"每条规则缺口恰降 1"立刻红。
    `period_keyed`（`pool.rules`，按报告期不按日）与无 key 的规则跳过。
    """
    doms: list[str] = []
    for r in RULES.RULES:
        if r.get("period_keyed") or not r.get("key"):
            continue
        if r["domain"] not in doms:
            doms.append(r["domain"])
    return doms


def _self_test_fixture_days() -> tuple[str, str]:
    """自检夹具的两个「缺口日」—— 必须**同时落在每条规则的承诺起点之后**。

    🔴 2026-10-18 修（回归由自检自己抓到）：原先硬编码 `2026-10-11/12`。新增的
    `idx.day` 规则把 `lake_since` 定在接入日之后（`2026-10-19`，因为源侧不提供
    "历史某天的窗口快照"，接入前的日子物理不可再生）⇒ 夹具日 < since ⇒ 该规则
    缺口**恒 0** ⇒ "每条规则恰降 1" 判它 FAIL。
    ⇒ 夹具日改成**从规则表推导**（取所有非 `@INIT` 的 `lake_since` 的最大值，再往后两天）。
    `@INIT` 规则的起点 = 账本 `init_date`，而自检把 `init_date` 设成夹具首日 ⇒ 天然满足。
    """
    from datetime import date as _date, timedelta as _timedelta
    starts: list[str] = []
    for r in RULES.RULES:
        s = r.get("lake_since")
        if isinstance(s, str) and s and s != "@INIT":
            starts.append(s)
    base = _date.fromisoformat(max(starts)) if starts else _date(2026, 10, 11)
    d0 = base + _timedelta(days=1)
    return d0.isoformat(), (d0 + _timedelta(days=1)).isoformat()


def _self_test() -> int:
    """负例自证：构造一个"lake 有、原始层没有"的日子 ⇒ RW-1 必红。"""
    ok = True
    tmp = Path(tempfile.mkdtemp(prefix="rawqc_"))
    saved_root = RAW.RAW_ROOT
    try:
        RAW.RAW_ROOT = tmp

        class _FakeCon:
            pass

        # 造一个假规则 + 假 lake_days：绕过 lake，只验"缺口检测"这段逻辑
        import 原始层质检 as _me

        # 🔴 2026-10-18 修：夹具日**不能硬编码**。新增规则 `idx.day` 的
        #    `lake_since=2026-10-19`（接入日之后才承诺覆盖）会让它的缺口恒 0 ⇒
        #    原先硬编码的 10-11/10-12 落在 since 之前 ⇒ "每条规则恰降 1" 假 FAIL。
        #    判据的**承诺起点是规则的一部分**，夹具必须跟上；否则每加一条"未来起点"
        #    的规则都要改自检，而那正是"判据静默腐烂"的入口。
        d0, d1 = _self_test_fixture_days()

        def fake_lake_days(con, key, table, date_col, since=None):
            return [d0, d1]

        real = _me.lake_days
        _me.lake_days = fake_lake_days
        try:
            ledger = {"init_date": d0, "rules": {}}
            r0 = _me.check_rw1(_FakeCon(), ledger)
            n_missing = sum(v.get("missing_days", 0) for v in r0.values())
            print(f"  ① 无原始层文件时 detected 缺口 {n_missing} 个：",
                  "OK" if n_missing > 0 else "FAIL（判据没红！）")
            ok &= n_missing > 0

            # 补齐 10-12（只补一天）⇒ 缺口应只剩 10-11
            # 🔴 **逐域补**（2026-10-13 修）：域集合从规则表推导，漏一个域下面立刻红。
            doms = _self_test_domains()
            for _dom in doms:
                RAW.write(_dom, d1, f"selftest.{_dom}", b'[["selftest"]]')
            r1 = _me.check_rw1(_FakeCon(), ledger)
            detail = {k: v.get("missing_days") for k, v in r1.items()}
            print(f"  ② 补一天后各规则仍缺的天数：{detail}")
            # 断言升级：**每条规则恰降 1**（原写法是"每规则都 <2"，对"规则表多一个域"不敏感
            # —— 没被补到的域停在 2 也照样 <2 之外……实测原写法正是因此假 FAIL/漏判并存）。
            worse = []
            for k, v in r1.items():
                if "error" in v or v.get("period_keyed"):
                    continue
                want = (r0.get(k) or {}).get("missing_days", 0) - 1
                if v.get("missing_days", 0) != want:
                    worse.append(f"{k}: 期望 {want}，实得 {v.get('missing_days')}")
            print(f"     补过的那天不再算缺口（{len(doms)} 个域，每条规则恰降 1）：",
                  "OK" if not worse else "FAIL（没被补到的域会停住不动）")
            for w in worse:
                print("       ✗", w)
            ok &= not worse

            # 把剩下的登记进账本 ⇒ 应变成"不判红"
            r2 = _me.check_rw1(_FakeCon(), {"init_date": d0, "rules": {
                k: {"accepted": [d0], "n": 1} for k in r1}})
            zero = all(v.get("missing_days", 1) == 0 for v in r2.values() if "error" not in v)
            print("  ③ 账本登记后不再判红：", "OK" if zero else "FAIL")
            ok &= zero

            # 篡改一个文件 ⇒ RW-2 必红
            p = next(iter(RAW.iter_stored("crypto")))[2]
            import gzip as _gz
            p.write_bytes(_gz.compress(b'[["TAMPERED"]]'))
            v = _me.check_rw2(sample_n=5)
            bad = [b for d in v.values() for b in d["bad"]]
            print(f"  ④ 篡改后 RW-2 报 {len(bad)} 条：", "OK" if bad else "FAIL（没红！）")
            ok &= bool(bad)

            # ⑤ **细判独立触发**（B-01 的回归）：日目录**在**、只缺部分 ident ⇒ 必红。
            #    修前：细判嵌在 `real_missing`（整日缺）里 ⇒ 这种情况**永不检查** ⇒
            #    `missing_detail_total` 恒 0、判据全绿（fut 实测 12 处就是这样漏掉的）。
            #    负例化身：把 ⑤ 的候选日改回 `real_missing` ⇒ 本项立刻 FAIL。
            fake_ids = {d1: ["AAA", "BBB"]}

            def fake_idents(con, key, table, date_col, day, id_col):
                return fake_ids.get(day, [])

            real_ids = _me.lake_idents_of_day
            _me.lake_idents_of_day = fake_idents
            try:
                r3 = _me.check_rw1(_FakeCon(), ledger)
                n_detail = sum(v.get("missing_detail_total", 0) for v in r3.values())
                n_day = sum(v.get("missing_days", 0) for v in r3.values())
                # 关键断言：**日级不红（目录在）而细判红** —— 这正是修前看不见的那类缺口。
                det_days = {x["date"] for v in r3.values() for x in v.get("missing_detail", [])}
                print(f"  ⑤ 日目录在、缺部分 ident ⇒ 细判报 {n_detail} 条"
                      f"（日级仍 {n_day} 天/候选日 {sorted(det_days)}）：",
                      "OK" if (n_detail > 0 and d1 in det_days) else "FAIL（细判没红/没独立触发！）")
                ok &= bool(n_detail > 0 and d1 in det_days)

                # 把那两个 ident 按**规则自己的模板**补齐 ⇒ 细判必须转绿（而日级缺口不变）
                for _r in RULES.RULES:
                    tpl = _r.get("ident_lag") or ""
                    if _r.get("period_keyed") or not _r.get("key") or "{" not in tpl:
                        continue
                    ic = _r.get("id_col") or "symbol"
                    for _i in ("AAA", "BBB"):
                        ident = tpl.format(**{ic: _i, "ann_date": d1, "pub_date": d1,
                                              "date": d1}).replace("*", "9900")
                        RAW.write(_r["domain"], d1, ident, b'[["selftest"]]')
                r4 = _me.check_rw1(_FakeCon(), ledger)
                n_detail4 = sum(v.get("missing_detail_total", 0) for v in r4.values())
                print(f"  ⑥ 按模板补齐后细判转绿（{n_detail4} 条）：",
                      "OK" if n_detail4 == 0 else "FAIL（补齐了还报缺 ⇒ 模板/匹配口径不一致）")
                ok &= (n_detail4 == 0)
            finally:
                _me.lake_idents_of_day = real_ids

            # ⑦ 日期归一化**按列类型**（B-01 的第二层盲区）：TIMESTAMP 列必须先去时间部分。
            #    负例化身：把 `_day_expr` 改回"按列名猜"（trade_time 不在名单里）⇒ 本项 FAIL。
            tcon = duckdb.connect()
            tcon.execute("create table t(ts TIMESTAMP, d DATE, s VARCHAR)")
            tcon.execute("insert into t values "
                         "(TIMESTAMP '2026-10-16 15:00:00', DATE '2026-10-16', '20261016')")
            got = {}
            for _c, _t in (("ts", "TIMESTAMP"), ("d", "DATE"), ("s", "VARCHAR")):
                raw = tcon.execute(f'select {_me._day_expr(_t, _c)} from t').fetchone()[0]
                got[_c] = _me._norm_day(raw)
            tcon.close()
            same = all(v == "2026-10-16" for v in got.values())
            print(f"  ⑦ 三种列类型都归一成同一天（{got}）：",
                  "OK" if same else "FAIL（TIMESTAMP 会带出时间部分 ⇒ 判据空转）")
            ok &= same

            # ⑧ 缺口账本**陈旧条目**（B-03）必被点出：登记的日子现在已有文件 ⇒ WARN 计数 > 0
            #    负例化身：把 `ledger_stale` 摘掉/改成恒 0 ⇒ 本项 FAIL；反之"没补的日子"
            #    必须**不**被点出（否则成了"见条目就报"的噪声源，第一半就是在钉这个）。
            _led = {"rules": {"crypto.kline": {"accepted": ["2026-01-05"], "n": 1}}}
            st0 = _me.ledger_stale(_led)
            RAW.write("crypto", "2026-01-05", "AAA.klines", b'[["x"]]')
            st1 = _me.ledger_stale(_led)
            pr = _me.prune_ledger({"rules": {"crypto.kline": {"accepted": ["2026-01-05"], "n": 1}}})
            good8 = (st0["repaired_n"] == 0 and st1["repaired_n"] == 1 and pr["removed_n"] == 1)
            print(f"  ⑧ 账本陈旧条目：补前 {st0['repaired_n']} / 补后 {st1['repaired_n']}"
                  f" / 可摘除 {pr['removed_n']}：", "OK" if good8 else "FAIL")
            ok &= bool(good8)

            # ⑨ **etf 逐日判据**（RW-1c）必须能红：**全合成**（临时 fact 目录 + 临时 raw 根，
            #    不碰真事实层、不联网）。负例化身：把 `etf_check` 摘掉/让它恒 0 ⇒ 本项 FAIL。
            from datetime import date as _dt
            froot = tmp / "fact"
            (froot / "etf" / "etf_day").mkdir(parents=True, exist_ok=True)
            _c = duckdb.connect()
            _c.execute("create table t(trade_date DATE, ts_code VARCHAR)")
            _c.execute("insert into t values (DATE '2026-10-19','AAA.SH'),"
                       "(DATE '2026-10-19','BBB.SH'),(DATE '2026-10-20','AAA.SH')")
            _c.execute(f"copy (select * from t) to '{(froot / 'etf' / 'etf_day' / '2026.parquet').as_posix()}'"
                       f" (FORMAT PARQUET)")
            _c.close()
            saved_fact = RAW.FACT_ROOT
            RAW.FACT_ROOT = froot
            _c2 = duckdb.connect()          # etf_check 要**真连接**（只读 fact parquet）
            try:
                e0 = _me.etf_check(_c2)
                RAW.write("etf", "2026-10-19", "AAA.SH.day.bfq._._260", b'[["x"]]')
                e1 = _me.etf_check(_c2)
                RAW.write("etf", "2026-10-19", "BBB.SH.day.bfq._._260", b'[["x"]]')
                RAW.write("etf", "2026-10-20", "AAA.SH.day.bfq._._260", b'[["x"]]')
                e2 = _me.etf_check(_c2)
            finally:
                _c2.close()
                RAW.FACT_ROOT = saved_fact
            good9 = (e0.get("judged_days") == 2 and e0.get("missing_total") == 3
                     and e1.get("missing_total") == 2 and e2.get("missing_total") == 0)
            print(f"  ⑨ etf 逐日判据：判 {e0.get('judged_days')} 天 / 缺 "
                  f"{e0.get('missing_total')}→{e1.get('missing_total')}→{e2.get('missing_total')}"
                  f"（逐日补上后必须归零）"
                  + (f"｜{e0['error'][:60]}" if e0.get("error") else "") + "：",
                  "OK" if good9 else "FAIL")
            ok &= bool(good9)
        finally:
            _me.lake_days = real
    finally:
        RAW.RAW_ROOT = saved_root
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("自检：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


# ---------------------------------------------------------------- 主流程

def _force_utf8() -> None:
    """输出流切 UTF-8（errors=replace）—— 管道 + GBK 控制台下打印 ✓ 会 UnicodeEncodeError
    （2026-10-15 实测：子代理 C 在计划任务式环境里撞到），那样整条判据会静默消失。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                           # noqa: BLE001
            pass


def main(argv: list[str]) -> int:
    global _ONLY_RULE
    _force_utf8()          # 🔴 必须最先：见函数 docstring 的事故注
    if "--self-test" in argv:
        return _self_test()
    as_json = "--json" in argv
    init = "--init-ledger" in argv
    prune = "--prune-ledger" in argv
    if "--only" in argv:
        i = argv.index("--only")
        _ONLY_RULE = (argv[i + 1] if i + 1 < len(argv) else None) or None
        if _ONLY_RULE:
            names = {r["name"] for r in RULES.RULES}
            if _ONLY_RULE not in names:
                print(f"✗ 未知规则 {_ONLY_RULE!r}；可用：{sorted(names)}")
                return 2
            print(f"（窄化：只跑规则 {_ONLY_RULE}；RW-2/RW-3/gpcw 跳过）")

    ledger = load_ledger()
    con = duckdb.connect()
    rw1_error = ""
    try:
        rw1 = check_rw1(con, ledger)
    except Exception as e:  # noqa: BLE001
        rw1_error = f"{type(e).__name__}: {e}"
        print(f"⚠️ RW-1 执行异常：{rw1_error}")
        rw1 = {}
    # `--only <规则名>` 时只跑该规则的 RW-1；其余三项跳过（窄化 = 读数窗口，不改口径）
    rw2 = check_rw2() if not _ONLY_RULE else {}
    try:
        rw3 = check_rw3(con) if not _ONLY_RULE else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ RW-3 执行异常：{type(e).__name__}: {e}")
        rw3 = {}
    try:
        gpcw = gpcw_check(con) if not _ONLY_RULE else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ gpcw 期判据执行异常：{type(e).__name__}: {e}")
        gpcw = {"error": f"{type(e).__name__}: {e}"}
    try:
        etf = etf_check(con) if not _ONLY_RULE else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ etf 逐日判据执行异常：{type(e).__name__}: {e}")
        etf = {"error": f"{type(e).__name__}: {e}"}
    stale = ledger_stale(ledger)

    if prune:
        res = prune_ledger(ledger)
        save_ledger(ledger)
        print(f"已摘除缺口账本的**已修复**条目：{res['removed_n']} 条"
              f"（按规则 {res['by_rule']}）→ {LEDGER}")
        print("⚠️ 只删「该日原始层已有文件」的条目；**没补的缺口一条不动**"
              "（不许为了让判据变绿而批量删条目）。")
        return 0

    if init:
        uncovered = uncovered_of(con, ledger)
        doc = init_ledger(uncovered)
        save_ledger(doc)
        print(f"已初始化缺口账本：{LEDGER}")
        for k, v in doc["rules"].items():
            print(f"  {k}: 接受 {v['n']} 天（{v['accepted'][0]} ~ {v['accepted'][-1]}）")
        return 0

    fails: list[str] = []
    warns: list[str] = []

    # ⚠️ RW-1 整体失败**必须判红**（2026-10-13 实测踩到）：
    #    原先把异常吞成空 dict ⇒ 报告里一条 FAIL 都没有 ⇒ 打 PASS。
    #    那是**假绿**：判据根本没跑，却显示"通过"（本仓最忌讳的一类）。
    if rw1_error:
        fails.append(f"RW-1 未能执行：{rw1_error} —— 判据没跑就不能算通过")
    for name, v in rw1.items():
        if "error" in v:
            warns.append(f"{name}: {v['error']}")
            continue
        if v["missing_days"]:
            fails.append(
                f"RW-1 {name}：{v['missing_days']} 天缺原始层"
                f"（lake {v['lake_days']} 天 / 原始层 {v['raw_days']} 天）")
        # 细判（按标识）：**独立判红**（B-01）。原先这里只看 `missing_days` ⇒ 细判算出来
        # 也没人读（就算独立触发了也是白算）——"算了不用"与"不跑"是同一种静默。
        if v.get("missing_detail_total"):
            fails.append(
                f"RW-1 {name}：{v['missing_detail_total']} 个 (交易日 × 标识) 在**对应日目录**里"
                f"没有原始层文件（候选 {v.get('detail_days', 0)} 天"
                + ("，**已截断**" if v.get("detail_days_truncated") else "") + "）"
                + f"；例：{v['missing_detail'][:3]}")
        elif v.get("detail_days_truncated"):
            warns.append(f"RW-1 {name}：细判候选日超过 {DETAIL_DAY_LIMIT} 天已截断"
                         f"（detail_days={v.get('detail_days')}）—— 读数只覆盖最近这批")
    for dom, v in rw2.items():
        if v.get("bad"):
            fails.append(f"RW-2 {dom}：{len(v['bad'])} 份字节不符（例：{v['bad'][:2]}）")
    # gpcw（非日频）：按**报告期**对照
    if gpcw.get("error"):
        fails.append(f"gpcw 期判据未能执行：{gpcw['error']} —— 判据没跑就不能算通过")
    elif gpcw.get("missing"):
        fails.append(f"RW-1b gpcw：{len(gpcw['missing'])} 个报告期缺原始层 zip"
                     f"（例：{gpcw['missing'][:5]}）")
    # etf（A-02）：**事实层不在 lake** ⇒ 专用判据（对照 fact/etf/etf_day 自身，逐交易日）
    if etf.get("error"):
        fails.append(f"etf 逐日判据未能执行：{etf['error']} —— 判据没跑就不能算通过")
    elif etf.get("missing_total"):
        fails.append(f"RW-1c etf：{etf['missing_total']} 个 (交易日 × ts_code) 缺原始层窗口响应"
                     f"（判 {etf['judged_days']} 天 / 查 {etf['codes_checked']} 个"
                     + ("，**已截断**" if etf.get("truncated") else "") + "）"
                     + f"；例：{etf['missing'][:3]}")
    for name, v in rw3.items():
        lag = v.get("lag_days")
        if lag is None:
            continue
        # 每规则可显式放宽容差（如东财源侧发布延迟 ⇒ `fresh_tol_days: 5`）。
        # ⚠️ 放宽必须**写在规则里并带理由**，不许在这里悄悄改常数（那是静默降级）。
        tol = FRESH_TOL_DAYS
        for r in RULES.RULES:
            if r["name"] == name and r.get("fresh_tol_days"):
                tol = int(r["fresh_tol_days"])
                break
        if lag > tol:
            warns.append(f"RW-3 {name}：原始层落后 lake {lag} 天（容差 {tol}）"
                         f"（raw {v['raw_last']} / lake {v['lake_last']}）")
    # RW-4 缺口账本：**陈旧条目**（已修复却没摘除）必须被点出（B-03）
    if stale.get("repaired_n"):
        warns.append(
            f"RW-4 缺口账本：{stale['repaired_n']} 条**已修复但没摘除**的陈旧条目"
            f"（总 {stale['total']} 条；该日原始层文件已在盘上）"
            f"—— 留着的风险是「再基准化」时整段缺口静默消失"
            f"；按规则：{stale['by_rule']}"
            f"；例：{[(x['rule'], x['date']) for x in stale['repaired'][:3]]}"
            f"；摘除：`--prune-ledger`")
    if stale.get("orphan"):
        warns.append(f"RW-4 缺口账本：{len(stale['orphan'])} 条**孤儿条目**"
                     f"（规则名已不在规则表里）：{stale['orphan'][:5]}")

    n_bad = sum(len(v.get("bad", [])) for v in rw2.values())
    n_checked = sum(v.get("checked", 0) for v in rw2.values())

    if as_json:
        print(json.dumps({"schema": 1, "ok": not fails,
                          "data": {"rw1": rw1, "rw2": rw2, "rw3": rw3,
                                   "rw1c_etf": etf, "ledger": str(LEDGER),
                                   "ledger_stale": stale, "warns": warns},
                          "error": {"code": "raw_gap", "message": "; ".join(fails)}
                          if fails else None}, ensure_ascii=False, default=str))
        return 0 if not fails else 1

    print("原始层质检（RW-1 覆盖 / RW-1c etf / RW-2 字节 / RW-3 新鲜度 / RW-4 缺口账本）")
    print(f"  原始层根：{RAW.RAW_ROOT}（开关 {'on' if RAW.stats()['enabled'] else 'off'}）")
    print(f"  RW-2 抽样校验：{n_checked} 份，不符 {n_bad} 份")
    for name, v in rw1.items():
        if "error" in v:
            print(f"  {name:<18} ⚠️ {v['error'][:80]}")
            continue
        if v.get("period_keyed"):
            flag = "✓" if v.get("raw_files") else "✗"
            print(f"  {name:<18} {flag} 非日频：落 {v.get('raw_files', 0)} 份 / "
                  f"{v.get('raw_days', 0)} 个目录（{v.get('note', '')}）")
            continue
        n_det = v.get("missing_detail_total", 0)
        flag = "✓" if (not v["missing_days"] and not n_det) else "✗"
        print(f"  {name:<18} {flag} lake {v['lake_days']:>5} 天 / 原始层 {v['raw_days']:>5} 天"
              f" / 缺 {v['missing_days']:>4} 天"
              + (f" / 细判缺 {n_det:>5} 个（{v.get('detail_days', 0)} 天 / "
                 f"查 {v.get('detail_idents_checked', 0):,} 个标识）"
                 if v.get("detail_days") else "")
              + (f"（已接受存量 {v['accepted_excluded']} 天）"
                 if v["accepted_excluded"] else ""))
        if n_det:
            print(f"      ✗ 例：{v['missing_detail'][:3]}")
        # 细判**空转**（= 判据没跑）：模板带非日派生占位符（`{symbol}`/`{ts_code}`）本来就该
        # 逐标识核，却一个标识都没查到 ⇒ id_col/日期归一化与表结构对不上（B-01 那一类
        # "结构上跑不到"的早期信号）。按本仓口径"判据没跑就不能算通过" ⇒ **判红**。
        if (v.get("detail_days") and not v.get("detail_idents_checked")
                and v.get("detail_placeholders")):
            fails.append(f"RW-1 {name}：细判候选 {v['detail_days']} 天却**一个标识都没查到**"
                         f"（占位符 {v['detail_placeholders']} / id_col="
                         f"{next((r.get('id_col') for r in RULES.RULES if r['name'] == name), '')!r}）"
                         f"⇒ 细判未执行，该规则的逐标识承诺**没被验证**")
    if _ONLY_RULE:
        pass                    # 窄化模式：gpcw/etf 段没跑，不打印（旧写法会 KeyError）
    elif not gpcw.get("error"):
        flag = "✓" if not gpcw.get("missing") else "✗"
        print(f"  {'gpcw（按期）':<18} {flag} lake {gpcw['periods_in_lake']} 期 / "
              f"原始层 {gpcw['periods_have_raw']} 期 / 缺 {len(gpcw.get('missing', []))} 期")
    else:
        print(f"  {'gpcw（按期）':<18} ⚠️ {gpcw['error'][:70]}")
    if _ONLY_RULE:
        pass
    elif etf.get("error"):
        print(f"  {'etf（逐日）':<18} ⚠️ {etf['error'][:70]}")
    elif etf.get("skipped"):
        print(f"  {'etf（逐日）':<18} – {etf['skipped']}")
    else:
        flag = "✓" if not etf.get("missing_total") else "✗"
        print(f"  {'etf（逐日）':<18} {flag} since {etf.get('since') or '-'} / "
              f"判 {etf.get('judged_days', 0)} 天 / 查 {etf.get('codes_checked', 0)} 个"
              f" / 缺 {etf.get('missing_total', 0)} 个"
              + ("（**已截断**）" if etf.get("truncated") else ""))
    for name, v in rw3.items():
        if v.get("error"):
            continue
        lag = v.get("lag_days")
        mark = "✓" if (lag is None or lag <= FRESH_TOL_DAYS) else "⚠"
        print(f"  {name:<18} {mark} 新鲜度：原始层 {v['raw_last'] or '-'} / "
              f"lake {v['lake_last'] or '-'}"
              + (f"（落后 {lag} 天）" if lag is not None else ""))
    print(f"  缺口账本：{LEDGER}"
          + (f"（init {ledger.get('init_date')}；{stale.get('total', 0)} 条"
             + (f"，陈旧 {stale['repaired_n']} 条" if stale.get("repaired_n") else "")
             + "）" if ledger else "（不存在）"))
    print()
    if warns:
        print(f"⚠️ {len(warns)} 条提示：")
        for w in warns:
            print("   - " + w)
    if fails:
        print(f"判读：FAIL（{len(fails)} 条）")
        for f in fails:
            print("   ✗ " + f)
        print("\n修法：真缺口 ⇒ 跑 `%PY% scripts\\v2\\补拉原始层.py`（凌晨任务同款）；"
              "确认不补的存量 ⇒ 用 `--init-ledger` 登记进账本并写明理由。")
        print("   ⚠️ 细判（按标识）报的红**不是补拉能修的那类**：先看字节是否落在**邻日目录/"
              "请求作用域起点**（窗口制源的落地口径），再决定改落地还是登记缺口 —— "
              "登记 = 放宽，需老板批（见 `工作区\\数据层修复_20261018\\_wp_C.md`）。")
        return 1
    print("判读：PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
