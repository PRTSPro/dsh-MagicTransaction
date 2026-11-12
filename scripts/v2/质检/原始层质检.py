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
    RW-3 新鲜度     各域原始层**「最近一个载荷里真有数据」的日** vs 该域 lake 水位
                    （落后超容差 = WARN；**整域最近 N 天全是空壳 = FAIL** —— 见下面的 2026-10-23 段）
    RW-4 缺口账本   **已接受缺口**必须显式登记（区分「存量不补」与「真回归」）；
                   且**已补好的陈旧条目**必须摘除（`ledger_stale` ⇒ WARN，见下）
    RW-5 重建输入   csi 池（含主力 `csi800_pit`）的重建输入（中证调样公告 详情/附件/锚点）
                   **本地有几份、原始层就得有几份**（DEF-20261104-07②：与 `池库体检.py` 的
                   同一条硬断言**同一实现、两处都红**，不是替代）

🔴 **RW-3 为什么必须读应答体（2026-10-23，DEF-20261021-05；变严，不放宽）**
   旧口径 = `raw_days_of(domain)[-1]`，即「**目录里有文件**就算新鲜」。东财四个族在
   `raw/eastmoney/<今天>/` 里留的是 89 字节的空壳
   `{"version":null,"result":null,"success":false,"message":"返回数据为空","code":9201}`
   ⇒ 判据打印「✓ 新鲜度：原始层 2026-10-20 / lake 2026-10-12（落后 -8 天）」——
   **文件存在被当成了数据进湖**（假绿），而湖里已经空了 8 个交易日。
   现口径 = 最近一个**载荷里真有数据**的日（`raw_last_data_day`；只对**小载荷**读字节判空，
   `payload_shell_reason` 认「零字节 / `success=false` / 数据容器为空」三种形态，
   **认不出结构一律不判空** —— 宁可漏判也不许把真数据判空）。
   判据粒度 = **域**；逐族/逐标的的精确对账归各域判据（东财 = `东财质检.py` 的 A8）。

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
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402


import duckdb  # noqa: E402

from 宽度 import ljust as _ljust  # noqa: E402  （DEF-20261110-78：规则名列按显示宽度补位）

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
#: RW-3 判空的**小载荷前置筛**（2026-10-23 加，DEF-20261021-05）：
#: 只对 `payload_bytes <= 该阈值` 的文件读字节判空；更大的载荷一律当成"有数据"。
#: 依据：源返回"无数据"时给的是几十~几百字节的**完整小载荷**（如东财的
#: `{"success":false,...,"code":9201}` = 89 B），不会给几 MB 的空数组。
#: 这是个前置筛、不是结论：代价是"真·大空壳"漏判 —— 方向是**宁可漏判，不许把真数据判空**
#: （判据把合法数据判红 = 训练人忽略告警，本仓明令禁止）。
RW3_SHELL_MAX_BYTES = 2048
#: RW-3 往回找"有数据的日"最多看这么多个日目录（正常情况第一个日目录就命中，几乎零成本）。
RW3_SCAN_DAYS = 10
#: RW-3 每个日目录最多抽检这么多份文件（crypto 一天可能有上千份 ⇒ 要有界）。
RW3_SCAN_FILES = 12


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


def lake_pairs_of_day(con, key: str, table: str, date_col: str, day: str,
                      cols: list[str]) -> list[tuple]:
    """某一天里 lake 的**多列组合**去重取值（如 `(symbol, freq)`）—— 逐档细判用（E-04）。

    为什么不能只用 `lake_idents_of_day`：`crypto.kline` 的原始层 ident 现在带**周期**
    （`{symbol}.klines.{freq}`）⇒ 判据必须拿 lake 里真实存在的 (标的 × 周期) 组合去对账。
    只用 `symbol` 会让"8 档里只剩 1 档"的形态**结构上查不出来**（P0 判据失明的老病根）。
    """
    if not cols:
        return []
    alias = lake_attach(con, key, ro=True, use=False)
    coltypes = {r[0]: str(r[1]).upper() for r in con.execute(
        "select column_name, data_type from information_schema.columns "
        f"where table_catalog='{alias}' and table_schema='main' and table_name='{table}'"
    ).fetchall()}
    if any(c not in coltypes for c in cols):
        return []
    pick = date_col if date_col in coltypes else (
        "trade_date" if "trade_date" in coltypes else (
            "ts" if "ts" in coltypes else ("funding_time" if "funding_time" in coltypes else "")))
    if not pick:
        return []
    expr = _day_expr(coltypes[pick], pick)
    lit = _day_lit(coltypes[pick], day)
    sel = ", ".join(f'"{c}"' for c in cols)
    rows = con.execute(
        f"select distinct {sel} from {alias}.\"{table}\" "
        f"where {expr} = {lit} and \"{cols[0]}\" is not null"
    ).fetchall()
    return sorted(tuple("" if v is None else str(v) for v in r) for r in rows)


# ---------------------------------------------------------------- 覆盖区间（(d) 方案）

#: 从**字节**解析覆盖区间的 prober 注册表（由规则 `cover_probe` 点名）。
#: 为什么要 prober 而不是只信 `.meta.cover`：元数据是可以"撒谎"的（E-05 实测：
#: `fundingRate.gz.meta` 写 `symbol=BTCUSDT`、载荷却是 `FILUSDT`）⇒ **字节 > 元数据**。
#: 这里只做"从载荷读日期"，不写任何东西。
_COVER_PROBE: dict = {}


def probe_binance_json(payload: bytes) -> set | None:
    """Binance 原样 JSON（klines / fundingRate / futures-data）→ 覆盖的 UTC 日集合。

    形状：klines = `[[openTime, o, h, …], …]`；funding = `[{"fundingTime": ms, …}, …]`；
    stats = `[{"timestamp": ms, …}, …]`；多分页合并后 = `[<页1>, <页2>, …]`。
    递归走一遍，只认**带时间语义的毫秒数**（`>1e12` 的整数 / 首元素是 ms 的数组）。
    """
    try:
        js = json.loads(payload.decode("utf-8", "replace"))
    except Exception:                                            # noqa: BLE001
        return None
    from datetime import datetime as _dt, timezone as _tz
    days: set = set()
    _TIME_KEYS = ("openTime", "fundingTime", "timestamp", "time", "ts")

    def _ms_to_day(v) -> str:
        try:
            n = int(v)
        except Exception:                                        # noqa: BLE001
            return ""
        if n < 10 ** 12 or n > 10 ** 14:      # 不在这量级 ⇒ 不是毫秒时间戳（**不猜**）
            return ""
        return _dt.fromtimestamp(n / 1000.0, tz=_tz.utc).strftime("%Y-%m-%d")

    def _walk(node):
        if isinstance(node, dict):
            for k in _TIME_KEYS:
                if k in node:
                    d = _ms_to_day(node[k])
                    if d:
                        days.add(d)
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(node, list):
            for x in node:
                if isinstance(x, (dict, list)):
                    _walk(x)
                else:
                    d = _ms_to_day(x)          # klines 行：首元素就是 openTime
                    if d:
                        days.add(d)
                        break                      # 一行只取首元素，别把 o/h/l/v 也当时间
    _walk(js)
    return days or None


def probe_vision_zip_csv(payload: bytes) -> set | None:
    """data.binance.vision 的**归档 ZIP**（内含 CSV）→ 覆盖的 UTC 日集合。

    形状（2026-11-11 实测）：`futures/um/monthly/fundingRate/<SYM>/<SYM>-fundingRate-<YYYY-MM>.zip`
    的字节被 gzip 存成 `<SYM>.fundingRate.gz`，`RAW._payload_of` 解开 gzip 后就是 ZIP：
        calc_time,funding_interval_hours,last_funding_rate
        1790812800001,8,0.00010000
    ⚠️ 两种 CSV 形态都要认（2026-11-11 实测）：fundingRate 档**有表头**（`calc_time`），
    klines 档**无表头**、首列直接是 `open_time`（例 `1580457660000`，13 位毫秒）——
    所以"有表头才跳过首行"要按内容判，不能一律当表头（否则丢一行）。
    只认**时间列**（表头 `calc_time`/`open_time`/`fundingTime`/`time`，认不出取首列）且只认
    毫秒/秒/ISO 三种可判定的形态 —— 认不出**不猜**（返回 None），与其它 prober 同口径；
    16 位微秒（部分新归档改用 µs）本函数认不出 ⇒ None，宁可另加通道也不瞎折算。
    ⚠️ 这是"字节 > 元数据"的第三条通道：`<SYM>.fundingRate.gz.meta` 的 `cover` 是 **null**
    （`"note":"zip-bytes"`）⇒ 只有解 ZIP 才拿得到覆盖区间；`cover_probe=binance_json`
    对 ZIP 字节 `json.loads` 必然失败 ⇒ 两条取证路径全空（2026-11-11 f3 假红的机制）。
    """
    if not payload or payload[:2] != b"PK":
        return None
    import io as _io
    import zipfile as _zip
    from datetime import datetime as _dt, timezone as _tz

    def _one(v: str) -> str:
        v = (v or "").strip().strip('"').strip()
        if not v:
            return ""
        if v.isdigit():
            n = int(v)
            if 10 ** 12 <= n <= 10 ** 14:                     # 毫秒
                return _dt.fromtimestamp(n / 1000.0, tz=_tz.utc).strftime("%Y-%m-%d")
            if 10 ** 9 <= n < 10 ** 11:                       # 秒
                return _dt.fromtimestamp(float(n), tz=_tz.utc).strftime("%Y-%m-%d")
            return ""
        if len(v) >= 10 and v[4:5] == "-" and v[7:8] == "-":
            return v[:10]                                     # ISO 日期
        return ""

    days: set = set()
    try:
        zf = _zip.ZipFile(_io.BytesIO(payload))
    except Exception:                                        # noqa: BLE001
        return None
    for name in zf.namelist():
        if not name.lower().endswith(".csv"):
            continue
        try:
            txt = zf.read(name).decode("utf-8", "replace")
        except Exception:                                    # noqa: BLE001
            continue
        lines = txt.splitlines()
        if len(lines) < 1:
            continue
        hdr = [h.strip().strip('"') for h in lines[0].split(",")]
        idx = 0
        body = lines[1:]                                      # 默认首行是表头
        for want in ("calc_time", "open_time", "fundingTime", "time"):
            if want in hdr:
                idx = hdr.index(want)
                break
        else:
            # 无表头（klines 归档就是这样）：首行本身是数据，不能丢
            if _one(hdr[0] if hdr else ""):
                body = lines
        for ln in body:
            parts = ln.split(",")
            if len(parts) <= idx:
                continue
            d = _one(parts[idx])
            if d:
                days.add(d)
    return days or None


def probe_binance_any(payload: bytes) -> set | None:
    """Binance 的两种归档形态：API JSON（逐页）⊕ 静态站月档 ZIP-CSV。

    为什么要合成一个 prober：**同一条规则的同一天**，源字节可能来自任一通道 ——
    退市标的（2026-11-11 实测 EOSUSDT/FRONTUSDT/MATICUSDT，API 早已不返）只有月档 ZIP，
    在飞的标的只有 API JSON。规则只点一个 `cover_probe` 名字 ⇒ 那个名字背后必须两种都认，
    否则"另一种归档形态"永远取证失败（f3 那 57 条假红的直接原因）。
    """
    got = probe_binance_json(payload)
    if got:
        return got
    return probe_vision_zip_csv(payload)


def probe_fut_jsonp(payload: bytes) -> set | None:
    """新浪 jsonp 合并容器 → 覆盖的**日历日**集合（bar 的 `d` 字段）。

    形状：`[/*…*/var _t=([{"d":"2026-10-14 09:13:00",…}, …]);, …]`（6 个周期合并成一份）。
    ⚠️ 这里是**日历日**，不是"夜盘归下一交易日"后的 `trading_day` —— 夜盘 21:00 之后的 bar
    日历日 = 前一自然日、交易日 = 当日 ⇒ 判据比对时两者都要认（见 `covers_day` 的 fut 分支）。
    """
    import re as _re
    try:
        txt = payload.decode("utf-8", "replace")
    except Exception:                                            # noqa: BLE001
        return None
    days: set = set()
    for m in _re.finditer(r"var\s+_t=\((\[.*?\])\);", txt, _re.S):
        try:
            arr = json.loads(m.group(1))
        except Exception:                                        # noqa: BLE001
            continue
        for bar in arr if isinstance(arr, list) else []:
            if isinstance(bar, dict) and bar.get("d"):
                days.add(str(bar["d"])[:10])
    return days or None


def probe_tencent_day(payload: bytes) -> set | None:
    """腾讯 fqkline day 响应 → 覆盖的交易日集合（`data.<code>.day = [[日, …], …]`）。

    形状：`{"code":0,"data":{"sh510300":{"day":[["2026-10-16","3.9",…], …],"qt":{…}}}}`；
    qfq 响应里的键是 `qfqday`（两种都认）。
    """
    try:
        js = json.loads(payload.decode("utf-8", "replace"))
    except Exception:                                            # noqa: BLE001
        return None
    days: set = set()
    node = js.get("data") if isinstance(js, dict) else None
    if isinstance(node, dict):
        for _code, blk in node.items():
            if not isinstance(blk, dict):
                continue
            for key in ("day", "qfqday", "hfqday"):
                for bar in (blk.get(key) or []):
                    if isinstance(bar, list) and bar and isinstance(bar[0], str) \
                            and len(bar[0]) >= 10:
                        days.add(str(bar[0])[:10])
    elif isinstance(js, list):                    # 退化形态：直接是 [[日,…],…]
        for bar in js:
            if isinstance(bar, list) and bar and isinstance(bar[0], str) \
                    and len(bar[0]) >= 10:
                days.add(str(bar[0])[:10])
    return days or None


_COVER_PROBE = {"binance_json": probe_binance_any,   # JSON ⊕ 月档 ZIP-CSV（2026-11-11 合流）
                "binance_any": probe_binance_any,
                "vision_zip_csv": probe_vision_zip_csv,
                "fut_jsonp": probe_fut_jsonp,
                "tencent_day": probe_tencent_day}

#: 覆盖取证一次跑最多解析多少份文件 —— **限量而非静默截断**：截断只影响"能证多少"，
#: 不影响"要求什么"（没证到的仍按缺报红），并且会在读数里显式报 `cover_probe_truncated`。
#: 定 20000 的依据（2026-10-18 实测）：crypto 侧最坏情况要证 (日×标的×周期) ≈ 2.2 万条，
#: 覆盖它们的是 ~4.2 千份**不同**文件（按路径缓存 ⇒ 同一份只解一次）；实测
#: 525 份 funding（0.5KB 级）≈ 3.4s、kline 各档 15KB~950KB，全量解析 ≈ 40~80s，
#: 相对本域基线（~200s）可接受。**调高只影响速度，不影响任何判据口径**。
COVER_PROBE_BUDGET = 20000

_DIR_CACHE: dict = {}          # (domain, day) -> 该日目录下的正式文件名集合（去 .gz）
_COVER_CACHE: dict = {}        # 文件绝对路径 -> (取证方式, 覆盖)；None = 解析不出
_PROBE_STAT: dict = {"parses": 0, "budget_hit": 0}


def dir_names(domain: str, day: str) -> set:
    """某日目录里的**正式**文件名（不带 `.gz`）—— 有界列举 + 进程内缓存。

    ⚠️ 缓存是**进程内**的：本判据自己从不写盘，所以一次运行内它总是最新；
    但**同一进程里"写盘后再判"**（如 `--self-test`）必须 `_DIR_CACHE.clear()`，
    否则会读到空目录（自检 ⑨ 实测踩到：清了才 3→2→0）。
    """
    key = (domain, day)
    if key in _DIR_CACHE:
        return _DIR_CACHE[key]
    d = RAW.RAW_ROOT / domain / day
    out: set = set()
    if d.exists():
        try:
            for f in d.iterdir():
                n = f.name
                if n.endswith(".gz") and not n.endswith(".gz.patched"):
                    out.add(n[:-3])
        except OSError:
            pass
    _DIR_CACHE[key] = out
    return out


def _cover_of_file(domain: str, day: str, name: str, probe: str,
                   allow_meta: bool = True):
    """一份文件的覆盖取证 → `("bytes"|"meta", cover)`；取不到 → `None`。

    顺序：① `cover_probe` 从**字节**解析（最硬）→ ② 退到 `.meta.cover`/参数推算（软）。
    两者都有且**不相容**时计 `_PROBE_STAT["meta_conflict"]`（不许静默采信元数据）。
    ⚠️ `cover.partial=True`（这份文件是**半截**的，取数中途失败）⇒ 兜底路径**一律拒绝**
    —— 半截文件的"请求窗口"不是它真正覆盖的范围（实测 4 个 (标的×周期) 因此被漏掉）。

    🔴 `allow_meta=False`（规则 `cover_meta_fallback`）= **只认字节**。为什么需要它：
    有些源的"请求窗口"**不等于**"响应实际覆盖的窗口" —— 腾讯 fqkline 带 `count` 封顶
    （`param=sh510300,day,2026-01-01,2026-10-18,800,bfq` 实际只回最近 800 根）⇒ 拿
    `params` 推出来的区间会**大于**真实覆盖区间 ⇒ 那是一条**假绿**路径。
    fut 同理（params 里压根没有日期，推不出，显式关掉更清楚）。
    """
    path = RAW.RAW_ROOT / domain / day / (name + ".gz")
    # ⚠️ 缓存键必须**带上 `allow_meta`**：同一份文件在不同严格档下答案不同
    #    （自检 ⑩b 实测：两条规则口径不同会互相当成缓存命中 ⇒ 假绿漏进来）。
    ck = (str(path), bool(allow_meta))
    if ck in _COVER_CACHE:
        return _COVER_CACHE[ck]
    got = None
    fn = _COVER_PROBE.get(probe or "")
    if fn is not None and _PROBE_STAT["parses"] < COVER_PROBE_BUDGET:
        _PROBE_STAT["parses"] += 1
        try:
            payload = RAW._payload_of(path)
        except Exception:                                        # noqa: BLE001
            payload = None
        if payload is not None:
            try:
                days = fn(payload)
            except Exception:                                    # noqa: BLE001
                days = None
            if days:
                got = ("bytes", {"days": sorted(days)})
    elif fn is not None:
        _PROBE_STAT["budget_hit"] += 1
    meta = RAW.cover_of(domain, day, name)
    if got and meta:
        days = set(got[1].get("days") or [])
        if days and meta.get("start") and meta.get("end"):
            need = {d for d in days if meta["start"] <= d <= meta["end"]}
            if not need:                       # 字节说覆盖、元数据说不覆盖 ⇒ 必须可见
                _PROBE_STAT["meta_conflict"] = _PROBE_STAT.get("meta_conflict", 0) + 1
    # ⚠️ `meta` 在这里是 `RAW.cover_of()` 的返回 = **cover 字典本身**（不是整份 `.meta`）
    #    ⇒ `partial` 标记在它的顶层（自检 ⑩c 抓到过：写成 `meta["cover"]["partial"]` 就永远读不到）。
    if not got and meta and allow_meta and not meta.get("partial"):
        got = ("meta", {"start": meta.get("start", ""), "end": meta.get("end", ""),
                        "days": meta.get("days")})
    _COVER_CACHE[ck] = got
    return got


def covers_day(cover: dict, day: str, *, fut_like: bool = False) -> bool:
    r"""`day` 是否被这份覆盖罩住。

    ⚠️ `fut_like`（期货）：字节里是**日历日**，而判据问的是 `trading_day`；
    夜盘（21:00~次日 02:30）归**下一交易日** ⇒ 日历日 `day-1` 的夜盘 bar 属于交易日 `day`。
    因此期货接受 `{day-1, day}` 两个日历日中的任一个（**这是源侧口径，不是放宽**：
    没有它，凡是"只有夜盘那半天"的合约都会被判成"字节不在"）。

    🔴 **这条宽松被量过了**（2026-10-18，`工作区\数据层修复_20261018\_wpF_fut_cover_audit.py`）：
    实测那 12 条"邻日覆盖"**全部**是「覆盖文件的字节里有**日历日 D 当天**的 bar」这一档
    （A 档 12 / B 档 0 / 无覆盖 0）⇒ 宽松条款**当时一条都没用上**，没有掩盖任何东西。
    留这条注释是为了下次有人怀疑它时**直接跑那个脚本**，而不是重新推演一遍。
    ⚠️ 本 docstring 是 **raw 字符串**（前缀 r）：里面有 Windows 路径的单反斜杠 —— 非 raw 会触发
    `SyntaxWarning: invalid escape sequence`，而门禁把域输出的**最后一行**当「结论」列
    ⇒ 那句警告会**顶掉**真正的结论行（2026-10-18 实测踩到）。
    """
    days = cover.get("days")
    if days:
        want = {day}
        if fut_like:
            from datetime import date as _d, timedelta as _t
            y, m, dd = (int(x) for x in day.split("-"))
            want.add((_d(y, m, dd) - _t(days=1)).isoformat())
        return any(d in want for d in days)
    st, en = str(cover.get("start") or ""), str(cover.get("end") or "")
    return bool(st) and st <= day <= (en or st)


def _alts_of(rule: dict, kv: dict) -> list:
    """把规则的 `ident_alts`（**另一种归档形态**的 ident 模板）渲染成本次的候选名。

    例：`crypto.kline` 的 `{symbol}.klines.{freq}.csv` = 静态站 vision 通道落的 CSV 载荷
    （与 API 那份 JSON 是**同一份数据事实**的两种归档形态，见 `_visionsrc` 模块头）。
    """
    out: list = []
    for t in (rule.get("ident_alts") or ()):
        try:
            out.append(t.format(**kv))
        except (KeyError, IndexError):
            continue
    return out


def cover_hit(domain: str, day: str, ident: str, rule: dict,
              alt_idents=()) -> dict | None:
    """在**邻日目录**里找一份覆盖 `day` 的响应 → `{"dir","ident","evidence","cover"}`；找不到 None。

    搜索窗口由规则给（`cover_back_days` / `cover_fwd_days`）；命中即返回（最近优先）。
    ⚠️ **必须有取证**：prober 解析不出、`.meta` 也没有覆盖信息 ⇒ 不算命中（否则就是"没查"）。
    """
    if not rule.get("cover_semantics"):
        return None
    back = int(rule.get("cover_back_days") or 0)
    fwd = int(rule.get("cover_fwd_days") or 0)
    probe = str(rule.get("cover_probe") or "")
    fut_like = domain == "fut"
    days = raw_days_cached(domain)
    # 搜索窗口 = [day−back, day+fwd]（`days` 有序 ⇒ 二分定位，别逐条比 2,500 个目录名 ——
    # 实测：crypto 2.5 万条待判 × 2,500 个日目录 = 5400 万次比较，是这条判据的主要成本）。
    import bisect as _bisect
    lo_d = _shift(day, -back) if back else ""
    hi_d = _shift(day, fwd) if fwd else ""
    i0 = _bisect.bisect_left(days, lo_d) if lo_d else 0
    i1 = _bisect.bisect_right(days, hi_d) if hi_d else len(days)
    window = [d for d in days[i0:i1] if d != day]
    # 🔴 2026-10-19 加：**期日目录**（窗口制落地）。回补把"整年窗口"的响应落在
    #   `<YYYY>-01-01\`（整月窗口 ⇒ `<YYYY-MM>-01\`），而 ±back/fwd 的邻窗够不到 ⇒
    #   同一批字节被判成"缺"。实测 crypto.kline 36 条（1000000BOBUSDT / PROMPTUSDT /
    #   PUMPBTCUSDT 的 4h·8h × 6 天）：文件就在 `raw\crypto\2026-01-01\` 里。
    #   **取证要求不变**（必须解析出覆盖 `day` 的 bar 才算命中）⇒ 这不是放宽，
    #   是「字节在别处」这条口径补齐了"别处"的定义（邻日 ⊕ 期日）。
    #   代价：每域多 2 次二分；只在"当日目录没有"的条目上多试 ≤2 个候选（实测 36 条量级）。
    _y, _m, _dd = day.split("-")
    period: list[str] = []
    for _extra in (f"{_y}-01-01", f"{_y}-{_m}-01"):
        if _extra == day or _extra in window:
            continue
        _j = _bisect.bisect_left(days, _extra)
        if _j < len(days) and days[_j] == _extra:
            period.append(_extra)
    window.extend(period)
    cand: list[str] = []
    if "*" in ident:
        pref = ident.split("*")[0]
        for d in window:
            if _has_prefix(domain, d, pref):
                cand.append(d)
    else:
        # 主 ident + `ident_alts`（同一数据事实的另一种归档形态）都算"这个名字在这天有文件"
        names = [ident] + [a for a in (alt_idents or ()) if a and a != ident]
        for d in window:
            have_names = dir_names(domain, d)
            if any(n in have_names for n in names):
                cand.append(d)
    # 近的目录优先（取证成本低、语义上更可能）
    cand.sort(key=lambda d: abs((_ord(d) - _ord(day))))
    for d in cand:
        if "*" not in ident:
            # 主 ident 优先（字节取证最硬），`ident_alts` 跟在后面（CSV 只能走 meta 取证）
            names = [n for n in ([ident] + list(alt_idents or ()))
                     if n and n in dir_names(domain, d)]
        else:
            names = sorted(n for n in dir_names(domain, d)
                           if n.startswith(ident.split("*")[0]))
        for n in names:
            got = _cover_of_file(domain, d, n, probe,
                                 allow_meta=bool(rule.get("cover_meta_fallback", True)))
            if not got:
                continue
            kind, cover = got
            if covers_day(cover, day, fut_like=fut_like):
                return {"dir": d, "ident": n, "evidence": kind,
                        # `scope`：命中的目录是**邻日**还是**期日**（整年/整月落地目录）——
                        # 只用于把两种"字节在别处"分开计数，判据与取证完全一样。
                        "scope": "period" if d in period else "neighbor",
                        "cover": (f"{cover.get('start')}~{cover.get('end')}"
                                  if not cover.get("days") else
                                  f"{min(cover['days'])}~{max(cover['days'])}")}
    return None


#: RW-4 报表里 `repaired` 明细的上限（**超出必须显式标 `repaired_truncated`**）。
#: 🔴 2026-11-12（`DEF-20261112-07` ② / `-14`）：旧实现硬截 `stale[:20]` 且**不标注** ⇒
#:   本轮读数 `repaired_n=62` 而列表 40 行，人/Agent 照报表核对会漏掉 11 个日期。
#:   上限保留是体量考虑，**不许**再让"读数与列表"自相矛盾。
REPAIRED_LIST_MAX = 500


def rule_idents_of_day(con, rule: dict, day: str) -> list:
    """该规则在 `day` 这一天**期望出现在原始层的自然键**：`[(ident, alts), ...]`。

    🔴 **单一实现**（2026-11-12，`DEF-20261112-14` P1 / `DEF-20261112-07` ①）：
    `check_rw1` 的细判与 `ledger_stale` 的「缺口补上了吗」都从**这里**取期望集合。
    两条判据各写一份就是"报的是一批、删的是另一批"的温床（同族缺陷本仓已复发过）。

    取不到（lake 该日没有行 / 模板缺占位符 / 查询失败）⇒ 返回 `[]`；调用方必须把它当
    **"无法证明已修复"**（fail-closed），**不许**当成"没有缺口"。
    """
    tmpl = rule.get("ident_lag") or ""
    if "{" not in tmpl:
        return []
    id_col = rule.get("id_col") or "symbol"
    id_cols = list(rule.get("id_cols") or ([id_col] if id_col else []))
    kvs: list[dict] = []
    if len(id_cols) > 1:
        try:
            rows = lake_pairs_of_day(con, rule["key"], rule["table"],
                                     rule.get("date_col", ""), day, id_cols)
        except Exception:                                   # noqa: BLE001
            rows = []
        for tup in rows:
            kv = dict(zip(id_cols, tup))
            kv.setdefault("ann_date", day)
            kv.setdefault("pub_date", day)
            kv.setdefault("date", day)
            kvs.append(kv)
    else:
        try:
            ids = lake_idents_of_day(con, rule["key"], rule["table"],
                                     rule.get("date_col", ""), day, id_col)
        except Exception:                                   # noqa: BLE001
            ids = []
        kvs = [{id_col: i, "ann_date": day, "pub_date": day, "date": day} for i in ids]
    out: list = []
    for kv in kvs:
        try:
            out.append((tmpl.format(**kv), _alts_of(rule, kv)))
        except (KeyError, IndexError):
            continue
    return out


def ident_present(domain: str, day: str, ident: str, rule: dict,
                  alts=()) -> dict:
    """**该自然键在这一天有没有源字节** —— 与 RW-1 细判**逐字同源**的四条路。

    返回 `{"hit": bool, "via": "wildcard"|"has"|"alt"|"cover"|"", "cover": dict|None}`。

    为什么抽出来（2026-11-12，`DEF-20261112-14` P1）：RW-4 的「缺口补上了吗」必须用
    **与 RW-1 相同的取证**。旧实现用"域级任意 `.gz`"，于是
    「RW-1 说某日缺 funding 字节」与「RW-4 说该日已修复」可以**同时成立**
    （同域不同族的 `crypto.kline` 文件替它通过）。
    """
    if "*" in ident:
        pref = ident.split("*")[0]
        dd = RAW.RAW_ROOT / domain / day
        hit = bool(dd.exists()) and any(
            f.name.startswith(pref) and f.name.endswith(".gz") for f in dd.iterdir())
        if hit:
            return {"hit": True, "via": "wildcard", "cover": None}
    else:
        if RAW.has(domain, day, ident):
            return {"hit": True, "via": "has", "cover": None}
        # `ident_alts`：同一份数据事实的另一种归档形态（静态站 CSV / 退市标的月档 ZIP）
        for a in (alts or ()):
            if a and a != ident and RAW.has(domain, day, a):
                return {"hit": True, "via": "alt", "cover": None}
    # 当日目录没有 ⇒ 只有「能从字节/元数据证明覆盖这一天」才算命中（无证不算）
    ch = (cover_hit(domain, day, ident, rule, alt_idents=alts)
          if rule.get("cover_semantics") else None)
    if ch:
        return {"hit": True, "via": "cover", "cover": ch}
    return {"hit": False, "via": "", "cover": None}


def _has_prefix(domain: str, day: str, pref: str) -> bool:
    return any(n.startswith(pref) for n in dir_names(domain, day))


def _ord(day: str) -> int:
    return int(day.replace("-", ""))


def _shift(day: str, delta: int) -> str:
    from datetime import date as _d, timedelta as _t
    y, m, dd = (int(x) for x in day.split("-"))
    return (_d(y, m, dd) + _t(days=delta)).isoformat()


# ---------------------------------------------------------------- 判据

def raw_days_of(domain: str) -> list[str]:
    d = RAW.RAW_ROOT / domain
    if not d.exists():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_dir() and p.name != "_index")


_RAWDAYS_CACHE: dict = {}


def raw_days_cached(domain: str) -> list[str]:
    """`raw_days_of` 的进程内缓存版（**覆盖取证**专用）。

    为什么要缓存：`cover_hit` 每处理一个待判条目都要遍历"该域有哪些日目录"，
    而 crypto 有 2,500+ 个日目录 ⇒ 逐条 `iterdir` 会变成 2.5 万次 × 2,500 项（实测口径见
    `_wp_F.md` §④）。与 `dir_names` 同样的约定：**同进程内写盘后要清缓存**。
    """
    if domain not in _RAWDAYS_CACHE:
        _RAWDAYS_CACHE[domain] = raw_days_of(domain)
    return _RAWDAYS_CACHE[domain]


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
        covered_elsewhere: list[dict] = []
        ev_counts: dict = {}          # 取证方式 → 条数（**全量计数**，不受"例最多 50 条"限制）
        n_covered_period = 0          # 其中命中目录是**期日**（整年/整月落地目录）的条数
        detail_days: list[str] = []
        n_ids_checked = 0
        alt_hits = 0                  # 靠"另一种归档形态"（ident_alts）命中的条数
        truncated = False
        if r.get("ident_lag") and "{" in r["ident_lag"]:
            detail_days = [d for d in want_days if d in have and d not in accepted]
            truncated = len(detail_days) > DETAIL_DAY_LIMIT
            for d in detail_days[:DETAIL_DAY_LIMIT]:
                # 🔴 期望自然键**只从 `rule_idents_of_day` 取**（2026-11-12，DEF-20261112-14 P1）：
                #    这一段与 RW-4「账本里的缺口补上了吗」必须同源，否则会同时出现
                #    「RW-1 说缺 funding 字节」与「RW-4 说该日已修复」（同域另一族替它通过）。
                idents = rule_idents_of_day(con, r, d)
                n_ids_checked += len(idents)
                for ident, alts in idents:
                    # 取证也同源（`ident_present`）：wildcard / 当日文件 / 别名形态 / 邻日期日覆盖。
                    # 反面样本：旧实现里这一段与 `ledger_stale` 各写一份，口径漂移后互不认账。
                    got = ident_present(domain, d, ident, r, alts)
                    if got["via"] == "alt":
                        alt_hits += 1
                    if got["hit"]:
                        ch = got.get("cover")
                        if ch:
                            ev_counts[ch["evidence"]] = ev_counts.get(ch["evidence"], 0) + 1
                            if ch.get("scope") == "period":
                                n_covered_period += 1
                            if len(covered_elsewhere) < 50:
                                covered_elsewhere.append({
                                    "date": d, "ident": ident, "bytes_in": ch["dir"],
                                    "file": ch["ident"], "cover": ch["cover"],
                                    "evidence": ch["evidence"], "scope": ch.get("scope")})
                            else:
                                covered_elsewhere.append({"date": d, "ident": ident,
                                                          "bytes_in": ch["dir"]})
                        continue
                    detail_missing.append({"date": d, "ident": ident})

        per_rule[name] = {
            "domain": domain, "table": r["table"], "since": since,
            "lake_days": len(want_days), "raw_days": len(have & set(want_days)),
            "missing_days": len(real_missing),
            "accepted_excluded": len(missing_days) - len(real_missing),
            "missing_detail": detail_missing[:50],
            "missing_detail_total": len(detail_missing),
            "detail_days": len(detail_days), "detail_days_truncated": truncated,
            # 覆盖语义（(d)）：当日目录没有、但**有据证明**被邻日响应覆盖的条数。
            # 它与 `missing_detail_total` **分开报**：一个是"真缺"，一个是"字节在别处"。
            "covered_elsewhere": len(covered_elsewhere),
            "covered_period": n_covered_period,
            "covered_elsewhere_examples": covered_elsewhere[:50],
            # 取证方式的全量计数（`bytes` = 真解析过载荷；`meta` = 只有元数据）——
            # ⚠️ 不能从 examples 里数：examples 上限 50 条，会把 2497 条报成 50 条（实测踩到）。
            "covered_evidence": dict(ev_counts),
            "cover_semantics": bool(r.get("cover_semantics")),
            # 细判**实际查了多少个标识**（可观测性）：查 0 个而模板又带占位符 ⇒ 细判是空转的
            # （B-01 那一类"判据结构上跑不到"的早期信号 —— 数字摆在读数里，别靠人记得去查）。
            "detail_idents_checked": n_ids_checked,
            # 靠 `ident_alts`（同一数据事实的另一种归档形态，如静态站 CSV）命中的条数：
            # 它**不是**"缺"，但必须可数可见 —— 否则"判据认不出新通道"会变成静默假红/假绿。
            "detail_alt_hits": alt_hits,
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


#: "数据容器"键名（判空时只看这些顶层键；认不出结构 ⇒ **不判空**）
_DATA_KEYS = ("data", "items", "list", "lists", "records", "result", "klines", "rows",
              "content", "bars", "values", "details")
#: 容器内的**元数据键**（`pages`/`count`/`total` 这类"描述"不是数据本身）——
#: 不排除它们的话，`{"result":{"data":[],"pages":0,"count":0}}` 会被当成"有内容"。
_META_KEYS = {"pages", "count", "total", "totalrecordnum", "totalannouncement",
              "totalsecurities", "version", "code", "msg", "message", "success",
              "has_more", "hasmore", "page", "page_size", "pagesize", "size", "hits",
              "sort", "source", "client", "rt", "traceid", "request_id", "error",
              "status", "timestamp", "ts", "num", "n"}


def _has_data(v, depth: int = 0) -> bool:
    """容器里到底有没有"数据"（保守）→ 列表非空 / 对象里任一非元数据字段有数据。

    ⚠️ 边界（写清楚，别让它成为静默项）：**数据容器是"纯标量对象"**（`{"data":{"a":1}}`，
    没有任何列表）会被判成"没数据"。现实 7 个在判域（腾讯 1m/日线、Binance、期货 JSONP、
    东财、公告、研报）的数据都是列表形态（`data[{…}]` / `m1[[…]]` / `data:{list:[…]}`），
    实测无此类；若将来有源是这种形态，后果是**判红/告警（响声）**，不是静默假绿。
    """
    if depth > 6:
        return False
    if isinstance(v, list):
        return len(v) > 0
    if isinstance(v, dict):
        for k, x in v.items():
            if str(k).lower() in _META_KEYS:
                continue
            if isinstance(x, (list, dict)) and _has_data(x, depth + 1):
                return True
        return False
    return False


def _shell_of_json(v) -> str | None:
    """解析后的 JSON → 空壳理由；不是空壳 ⇒ `None`（`payload_shell_reason` 的纯函数内核）。"""
    if isinstance(v, list):
        if not v:
            return "空数组"
        # 多页合并容器（`[<页1>,<页2>,…]`）或记录数组：任一片"非空"就不算空壳
        for x in v:
            if _shell_of_json(x) is None:
                return None
        return "合并容器的每一片都为空"
    if not isinstance(v, dict):
        return None                                   # 标量/不认识 ⇒ 不判空
    if v.get("success") is False:
        return f"success=false code={v.get('code')} message={v.get('message')}"
    hit = [k for k in _DATA_KEYS if k in v]
    if not hit:
        return None                                   # 没有可识别的数据容器 ⇒ 不判空
    for k in hit:
        val = v[k]
        if isinstance(val, (list, dict)) and _has_data(val):
            return None
    return f"数据容器 {hit} 里没有数据（空列表 / 只有元数据）"


def payload_shell_reason(payload: bytes) -> str | None:
    """载荷是「空壳」⇒ 理由字符串；不是 ⇒ `None`（**保守：只在明确无数据时判空**）。

    三种**可判空**的形态（DEF-20261021-05 的实测形态）：
      ① 零字节 / 全空白；
      ② JSON（含 JSONP/`var _t=([...]);` 包裹）里 `success` 明确为 `false` ——
         东财未发布的日子就是 `{"version":null,"result":null,"success":false,
         "message":"返回数据为空","code":9201}`（89 B）；
      ③ JSON 里**数据容器键存在但记录数为 0**（`{"data":[]}`、`{"result":{"data":[],"count":0}}`…）。
    其余（纯文本 / 二进制 / 结构不认识 / 解析失败）**一律不判空** —— 宁可漏判（留给各域判据），
    也不许把真数据判空：判据把合法数据判红 = 训练人忽略告警（本仓明令禁止）。
    ⚠️ 大载荷由调用方按 `RW3_SHELL_MAX_BYTES` 直接当"有数据"，不进这里。
    """
    b = payload.strip()
    if not b:
        return "零字节"
    doc = b
    if not doc.startswith(b"{") and not doc.startswith(b"["):
        # JSONP / `/*x*/var _t=([...]);` / `cb({...})` —— 取最外层的 JSON 片段
        i, j = doc.find(b"{"), doc.rfind(b"}")
        i2, j2 = doc.find(b"["), doc.rfind(b"]")
        if i2 >= 0 and (i < 0 or i2 < i):
            i, j = i2, j2
        if i < 0 or j <= i:
            return None                               # 认不出结构 ⇒ 不判空
        doc = doc[i:j + 1]
    try:
        v = json.loads(doc.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None                                   # 解析不出 ⇒ 不判空（交给域判据）
    return _shell_of_json(v)


def raw_last_data_day(domain: str, *, scan_days: int = RW3_SCAN_DAYS,
                      scan_files: int = RW3_SCAN_FILES) -> tuple[str, str, list[str]]:
    """该域**最近一个"载荷里真有数据"的日目录** → `(day, note, shell_dirs)`。

    · `day` = 最近的非空载荷所在日（找不到 ⇒ `""`）；
    · `note` = 取证说明（哪份文件、多少字节 / 为什么判不出）；
    · `shell_dirs` = 比 `day` **更新**、但抽检到的全是空壳的日目录（升序）；
      一个都没找到时 = 抽检过的全空壳日目录。

    成本：正常情况下**第一个日目录的第一份文件**就命中（`.meta.payload_bytes` 大于阈值 ⇒
    连字节都不用解压），几乎零成本；只有遇到空壳才真的读字节（空壳只有几十~几百字节）。
    """
    days = raw_days_cached(domain)
    if not days:
        return "", "该域没有日目录", []
    newer_shells: list[str] = []
    seen_shell = 0
    last_why = ""
    for day in days[-scan_days:][::-1]:
        names = sorted(dir_names(domain, day))
        if not names:
            continue                                  # 空目录：缺文件由 RW-1 管，不参与判空
        found = ""
        for nm in names[:scan_files]:
            meta = RAW.read_meta(domain, day, nm) or {}
            pb = meta.get("payload_bytes")
            if isinstance(pb, int) and pb > RW3_SHELL_MAX_BYTES:
                found = f"{nm} 载荷 {pb}B（> {RW3_SHELL_MAX_BYTES}B）"
                break
            try:
                payload = RAW.read(domain, day, nm)
            except Exception:  # noqa: BLE001
                payload = None
            if payload is None:
                continue
            why = payload_shell_reason(payload)
            if why is None:
                found = f"{nm} 载荷 {len(payload)}B"
                break
            seen_shell += 1
            last_why = f"{day}/{nm}: {why}"
        if found:
            return day, found, sorted(newer_shells)
        newer_shells.append(day)
    note = (f"最近 {min(scan_days, len(days))} 个日目录里抽检 {seen_shell} 份全为空壳"
            + (f"（例：{last_why}）" if last_why else ""))
    return "", note, sorted(newer_shells)


def check_rw3(con) -> dict:
    """RW-3 新鲜度：原始层**真数据**最新日 vs lake 最新日。

    🔴 2026-10-23 修（DEF-20261021-05，**变严**）：原口径 = `raw_days_of(domain)[-1]`，
    也就是「**目录里有文件**就算新鲜」。而东财四个族在 `raw/eastmoney/<今天>/` 里留的是
    89 字节的空壳 `{"version":null,"result":null,"success":false,"message":"返回数据为空","code":9201}`
    ⇒ 判据打印「✓ 新鲜度：原始层 2026-10-20 / lake 2026-10-12（落后 -8 天）」——
    **文件存在被当成了数据进湖**（假绿）。
    现口径 = 最近一个**载荷里真有数据**的日（`raw_last_data_day` + `payload_shell_reason`）：
      · `lag_days` 用这个非空日算（假绿会变成真落后）；
      · `shell_only=True`（最近 `RW3_SCAN_DAYS` 个日目录里**一份非空载荷都没有**）⇒
        判 **FAIL**（不是 WARN）：那是"整条链在造假绿"，不是"落后几天"；
      · 有非空日、但**更新的日目录是空壳** ⇒ WARN（空壳文件不算新鲜证据）。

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
        raw_last, raw_note, shell_dirs = raw_last_data_day(r["domain"])
        if not lake_last:
            out[name] = {"lake_last": "", "raw_last": raw_last, "lag_days": None,
                         "raw_note": raw_note, "shell_dirs": shell_dirs,
                         "shell_only": (not raw_last) and bool(shell_dirs)}
            continue
        lag = None
        if raw_last:
            from datetime import date
            y1, m1, d1 = (int(x) for x in lake_last.split("-"))
            y2, m2, d2 = (int(x) for x in raw_last.split("-"))
            lag = (date(y1, m1, d1) - date(y2, m2, d2)).days
        out[name] = {"lake_last": lake_last, "raw_last": raw_last, "lag_days": lag,
                     "raw_note": raw_note, "shell_dirs": shell_dirs,
                     "shell_only": (not raw_last) and bool(shell_dirs)}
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
                 "missing": [], "truncated": False, "skipped": "",
                 "covered_elsewhere": 0, "covered_examples": []}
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
        for c in sorted(codes):
            if _has_prefix("etf", d, f"{c}.day."):
                continue
            # 覆盖语义（(d)）：当日目录没有 ⇒ 找"覆盖这一天"的那次窗口响应（字节取证）。
            ch = cover_hit("etf", d, f"{c}.day.*", rule or {})
            if ch:
                out["covered_elsewhere"] += 1
                if len(out["covered_examples"]) < 20:
                    out["covered_examples"].append(
                        {"date": d, "ts_code": c, "bytes_in": ch["dir"],
                         "file": ch["ident"], "cover": ch["cover"],
                         "evidence": ch["evidence"]})
                continue
            out["missing_total"] += 1
            if len(out["missing"]) < 50:
                out["missing"].append({"date": d, "ident": f"{c}.day.*"})
    return out


# ---------------------------------------------------------------- RW-1d 板块双向对拍
#
# 🔴 2026-10-27 新增（缺陷单 DEF-20261026-27 ③）：**RW-1 的口径是单向的**
#   ——「lake 有数据的日子／标的 ⇒ 原始层必须有文件」。
#   于是「lake 整块缺一个板块」永远不进候选：现场北交所 347 只自 2026-09-21 起整板消失
#   连续 20 个交易日，RW-1 一次都没报过（它连"这一天应该有 BJ"都不知道）。
#   本条补上**另一半方向**：同一天里两个数据面的**板块集合**必须相等。
#     · 原始层有、lake 没有 ⇒ **漏入库**（BJ 源一旦接上，lake 不入库当天就红 ——
#       这正是本单要求"反向口径"的用处：先有外部锚，才可能发现库里少了）
#     · lake 有、原始层没有 ⇒ 原始层缺该板块（RW-1 细判的板块级汇总，便于一眼定位）
#   ⚠️ **口径边界（别误读成"改好了"）**：本条**发现不了**"raw 与 lake 同时缺 BJ"——
#   两边都空就是相等。那一半由 `t5_业务层.py` 的板块基线判据抓（拿 `stock_universe`
#   的标称口径判整板塌方）。两个判据方向互补，缺任一半都留着一个盲区。
BOARD_SUFFIX = (("BJ", ".BJ"), ("SH", ".SH"), ("SZ", ".SZ"))


def board_of(text: str) -> str:
    """代码/文件名 → 板块（`SH`/`SZ`/`BJ`）；认不出返回 `""`（**不猜**）。"""
    up = str(text).upper()
    for name, suf in BOARD_SUFFIX:
        if suf in up:
            return name
    return ""


def board_pair_gap(raw_boards: dict, lake_boards: dict) -> dict:
    """**纯函数**（`--self-test` ⑮ 覆盖）：板块集合**双向**对拍。

    → `{"raw_only": [(板块, 原始层数, lake 数)], "lake_only": [...]}`
    「两边都是 0」不算缺口（那说明该板块本来就没有数据，交给别的判据），只有一边为 0
    而另一边有数据才点名 —— 这样不会因为"某板块库内从无数据"天天假红。
    """
    raw_only, lake_only = [], []
    for b in sorted(set(raw_boards) | set(lake_boards)):
        r, l = int(raw_boards.get(b, 0) or 0), int(lake_boards.get(b, 0) or 0)
        if r and not l:
            raw_only.append((b, r, l))
        elif l and not r:
            lake_only.append((b, r, l))
    return {"raw_only": raw_only, "lake_only": lake_only}


def board_pair_check(con, day: str | None = None) -> dict:
    """RW-1d：取「原始层与 lake **都有数据**的最近一天」，比对板块集合。

    只查一天（`lake_last_day` 19s + 一天的分组计数）：这是**方向性判据**，不是逐日账本 ——
    逐日缺口已由 RW-1（日级/标识级）覆盖，这里只看"板块这一层有没有整块掉"。
    读不到任何一边 ⇒ `skipped` 如实说明（**不当通过**，也不制造假红）。
    """
    if not RAW.stats()["enabled"]:
        return {"skipped": "原始层开关关闭（RW-1d 需要原始层做外部锚）"}
    rule = next((r for r in RULES.RULES if r["domain"] == "ashare_minute"), None)
    if not rule:
        return {"skipped": "规则表里没有 ashare_minute 域"}
    raw_days = raw_days_of("ashare_minute")
    if not raw_days:
        return {"skipped": "原始层没有 ashare_minute 的日目录"}
    last = day or lake_last_day(con, rule["key"], rule["table"], rule.get("date_col", ""))
    if not last:
        return {"skipped": "lake 的 biz.minute_1_adj 没有数据"}
    cand = [d for d in sorted(raw_days, reverse=True) if d <= last][:5]
    if not cand:
        return {"skipped": f"原始层最新日 {max(raw_days)} 早于 lake 最新日 {last}"}
    alias = lake_attach(con, rule["key"], ro=True, use=False)
    for d in cand:
        raw_b: dict = {}
        for _day, ident, _p in RAW.iter_stored("ashare_minute", since=d, until=d):
            b = board_of(ident)
            if b:
                raw_b[b] = raw_b.get(b, 0) + 1
        if not raw_b:
            continue
        rows = con.execute(
            f'SELECT upper(right("{rule["id_col"]}", 2)) b, count(DISTINCT "{rule["id_col"]}")'
            f' FROM {alias}."{rule["table"]}" WHERE CAST("{rule.get("date_col", "trade_date")}"'
            f' AS DATE) = CAST(? AS DATE) GROUP BY 1', [d]).fetchall()
        lake_b = {str(b): int(n) for b, n in rows if b}
        if not lake_b:
            continue
        out = {"day": d, "raw": raw_b, "lake": lake_b}
        out.update(board_pair_gap(raw_b, lake_b))
        return out
    return {"skipped": f"原始层与 lake 找不到两边都有数据的同一天（原始层最近 {cand[0]}）"}


def _repaired_days(name: str, rule: dict | None, dom: str, acc: list, con,
                   stats: dict | None = None) -> list:
    """账本里这些「已接受」的日期中，**哪几天现在真能证明补上了**。

    🔴 **单一判定**（2026-11-12，`DEF-20261112-07` ①② + `DEF-20261112-14` P1）：
    `ledger_stale`（只报）与 `prune_ledger`（真删）都调**这一个函数**。旧实现把同一段
    条件抄了两份 —— 改一份就变成"报的是一批、删的是另一批"。

    族级直判（规则带 `ident_lag` 占位符）：
        lake 该日的**期望自然键** → 逐个 `ident_present`（与 RW-1 细判同一取证）
        → **全部有据**才算修复。取不到期望集合（lake 无行 / 查询失败 / 无连接）
        ⇒ 记 `unverifiable`，**不算修复**（fail-closed）。
    日级（`ident_lag` 无占位符，如 `fut.contract`，或孤儿规则）：只能判"该日目录有文件"，
        保留为**代理判据**并记入 `proxy_rules`（判读行会打「代理判据」）。
    """
    if stats is None:
        stats = {}
    stats.setdefault("unverifiable", [])
    stats.setdefault("proxy_rules", [])
    stats.setdefault("checked_days", 0)
    stats.setdefault("dir_missing", 0)
    stats.setdefault("via", {})
    tmpl = (rule or {}).get("ident_lag") or ""
    if not (rule and "{" in tmpl):
        # 无规则（孤儿）/ 无占位符（日级）⇒ 只能看目录有没有文件（代理口径，显式登记）
        if name not in stats["proxy_rules"]:
            stats["proxy_rules"].append(name)
        out = []
        for d in acc:
            dd = RAW.RAW_ROOT / dom / d
            if dd.exists() and any(f.name.endswith(".gz")
                                   and not f.name.endswith(".gz.patched")
                                   for f in dd.iterdir()):
                out.append(d)
        return out
    out = []
    for d in acc:
        dd = RAW.RAW_ROOT / dom / d
        if not dd.exists():
            stats["dir_missing"] += 1
            continue
        stats["checked_days"] += 1
        if con is None:
            stats["unverifiable"].append({"rule": name, "date": d, "why": "no_lake_con"})
            continue
        want = rule_idents_of_day(con, rule, d)
        if not want:
            stats["unverifiable"].append({"rule": name, "date": d, "why": "lake_no_idents"})
            continue
        miss: list = []
        vias: dict = {}
        for ident, alts in want:
            got = ident_present(dom, d, ident, rule, alts)
            if got["hit"]:
                vias[got["via"]] = vias.get(got["via"], 0) + 1
            else:
                miss.append(ident)
        if miss:
            continue
        for k, c in vias.items():
            stats["via"][k] = stats["via"].get(k, 0) + c
        out.append(d)
    return out


def ledger_stale(ledger: dict, con=None) -> dict:
    """**已接受缺口的陈旧条目**（B-03）：该缺口现在已经不需要了，条目却还在替它遮掩。

    "已修复"的判据（只读、可复算）：账本里登记的那一天，**原始层现在已有该规则自己那族
    的自然键文件**（或能证明覆盖它的邻日/期日字节）⇒ 补拉（或某次日更）已经把缺口填上了
    ⇒ 条目必须摘除。留着它的静态危害是**再基准化**：
    账本与 `init_date` 由 `--init-ledger` 一次性写入，只要有人重跑它、或把某条规则的
    `lake_since` 从 `@INIT` 换成更早的硬起点，这批条目立刻变成"已接受"豁免 ⇒
    **整段缺口静默消失，而判据还显示 RW-1 全绿**。

    🔴 2026-11-12（`DEF-20261112-07` ①）：判定从"该域目录里有任意 `.gz`"改成
    **按规则族逐标识比对**。旧口径下 `crypto.kline` 的文件能让 `crypto.funding` 的条目
    判成"已修复"，`--prune-ledger` 随即把它**永久删掉** —— 假绿直接变成不可逆的数据丢失。
    必须传 `con`（lake 连接）；没有它的时候族级条目进 `unverifiable`，**不判修复**。

    还检查**孤儿条目**（规则名已不在 `RULES` 里，改名/退役后残留），同样是遮掩源。

    ⚠️ 只报 WARN **不自动删**：`--prune-ledger` 才真摘（显式、留痕），因为"判据自己改状态"
    会让下一次跑看不出"这里刚刚变过"。
    """
    out: dict = {"total": 0, "repaired": [], "repaired_n": 0, "repaired_shown": 0,
                 "repaired_truncated": False, "orphan": [], "by_rule": {},
                 "unverifiable": [], "unverifiable_n": 0, "proxy_rules": [],
                 "checked_days": 0, "dir_missing": 0, "via": {}}
    known = {r["name"] for r in RULES.RULES}
    for name, v in (ledger.get("rules") or {}).items():
        acc = [str(x) for x in (v or {}).get("accepted", []) if x]
        if not acc:
            continue
        out["total"] += len(acc)
        rule = next((r for r in RULES.RULES if r["name"] == name), None)
        dom = (rule or {}).get("domain") or name.split(".")[0]
        stats = {"unverifiable": out["unverifiable"],
                 "proxy_rules": out["proxy_rules"],
                 "checked_days": out["checked_days"],
                 "dir_missing": out["dir_missing"],
                 "via": out["via"]}
        days = _repaired_days(name, rule, dom, acc, con, stats)
        out["checked_days"] = stats["checked_days"]
        out["dir_missing"] = stats["dir_missing"]
        if days:
            out["by_rule"][name] = len(days)
            out["repaired_n"] += len(days)
            out["repaired"].extend({"rule": name, "date": d} for d in days)
        if name not in known:
            out["orphan"].append(name)
    out["unverifiable_n"] = len(out["unverifiable"])
    # 🔴 `DEF-20261112-07` ②：明细上限必须**显式标注**。旧实现硬截 20 条却不标，
    #    报表里 `repaired_n=62` 而列表只有 20 行 ⇒ 照报表核对必然漏掉。
    if len(out["repaired"]) > REPAIRED_LIST_MAX:
        out["repaired"] = out["repaired"][:REPAIRED_LIST_MAX]
        out["repaired_truncated"] = True
    out["repaired_shown"] = len(out["repaired"])
    # `DEF-20261112-14` ⑤：保留的代理判据必须**机器可查**地打标（`proxy=true`），
    # 判读行也会打「代理判据」；没有负例的代理判据不许进 GATES。
    out["proxy"] = bool(out["proxy_rules"])
    out["proxy_reason"] = (
        "部分规则族 `ident_lag` 无占位符 ⇒ 只能判「该日目录有任意 .gz」，"
        "不是该族自己的自然键字节" if out["proxy_rules"] else "")
    return out


def prune_ledger(ledger: dict, con=None) -> dict:
    """把**已修复**的陈旧条目从账本摘除（`--prune-ledger` 专用）。

    ⚠️ 判定与 `ledger_stale` **同源**（都调 `_repaired_days`），避免"报的是一批、
    删的是另一批"。

    🔴 `con is None` ⇒ **拒绝执行**（fail-closed）：族级判定必须查 lake 的期望自然键。
    没有连接就只剩"该域有任意 `.gz`"，正是 `DEF-20261112-07` 的根因。摘账本是**破坏性**
    操作（`accepted` 删了不会自己回来），宁可一条不摘，也不许按代理口径猜。
    """
    if con is None:
        return {"error": "prune-ledger 需要 lake 连接（族级判定）：拒绝按「该域有任意 .gz」的代理口径摘账本",
                "removed": {}, "removed_n": 0, "by_rule": {}}
    gone: dict[str, list[str]] = {}
    for name, v in (ledger.get("rules") or {}).items():
        acc = [str(x) for x in (v or {}).get("accepted", []) if x]
        rule = next((r for r in RULES.RULES if r["name"] == name), None)
        dom = (rule or {}).get("domain") or name.split(".")[0]
        days = set(_repaired_days(name, rule, dom, acc, con))
        keep = [d for d in acc if d not in days]
        gone[name] = [d for d in acc if d in days]
        v["accepted"] = keep
        v["n"] = len(keep)
    gone = {k: v for k, v in gone.items() if v}
    return {"removed": gone, "removed_n": sum(len(v) for v in gone.values()),
            "by_rule": {k: len(v) for k, v in gone.items()}}


# ---------------------------------------------------------------- 自检


#: RW-5 的载体坐标（DEF-20261104-07②）：**同一实现、第二个载体** —— 不复制判据逻辑。
#: 为什么必须搬进来：那条判据原先只在 `池库体检.py` 一处（`csi_rebuild_inputs_check`）⇒
#: 池库体检因故没跑 / 被跳过，"csi 池的重建输入在原始层够不够"就**一条读数都没有**，
#: 而"原始层够不够重建"正是本域（RW-1~RW-4）的归属。两处**都判红、不是替代**
#: （池库体检里那条硬断言原样保留）。
def rebuild_inputs_check(raw_pool: Path | None = None,
                         meta_dir: Path | None = None) -> dict:
    """RW-5：csi 池重建输入（中证调样公告 详情/附件/锚点）必须在原始层有副本。

    返回 `{"errors": [...], "warnings": [...]}` 或 `{"error": "..."}`（判据没跑 = 不能算通过）。
    `raw_pool` / `meta_dir` 可注入（`--self-test` 的合成夹具用）。
    """
    try:
        from 池库体检 import csi_rebuild_inputs_check      # noqa: PLC0415  延迟导入（QUAL: 避免 import 期耦合）
        err, warn = csi_rebuild_inputs_check(raw_pool, meta_dir)
        return {"errors": list(err), "warnings": list(warn)}
    except Exception as e:                                 # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def rw5_verdict(rbi: dict) -> tuple[list[str], list[str]]:
    """RW-5 的**判读**（纯函数）：`{errors,warnings,error}` → `(fails, warns)`。

    单独抽成函数是为了让 `--self-test` 能覆盖**判读这一段**（缺陷单要求的是"判据能变红"，
    而不是"函数能算出 errors"）：删掉这里的 FAIL 映射 ⇒ 自检 ⑯ 立刻红。
    **判据没跑（`error`）也判红** —— 本仓口径：没跑不能算通过。
    """
    if rbi.get("error"):
        return [f"RW-5 重建输入未能执行：{rbi['error']} —— 判据没跑就不能算通过"], []
    fails = [f"RW-5 重建输入：{e}" for e in (rbi.get("errors") or [])]
    warns = [f"RW-5 重建输入：{w}" for w in (rbi.get("warnings") or [])]
    return fails, warns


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

            def fake_pairs(con, key, table, date_col, day, cols):
                # 多列细判（`id_cols`，如 crypto.kline 的 symbol+freq）也要被这条负例覆盖 ——
                # 只 fake 单列版会让"逐档对账"那段**结构上跑不到**（正是 B-01 那类失明）。
                return [tuple([x] + ["9900"] * (len(cols) - 1))
                        for x in fake_ids.get(day, [])]

            real_ids = _me.lake_idents_of_day
            real_pairs = _me.lake_pairs_of_day
            _me.lake_idents_of_day = fake_idents
            _me.lake_pairs_of_day = fake_pairs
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
                    cols = list(_r.get("id_cols") or [_r.get("id_col") or "symbol"])
                    for _i in ("AAA", "BBB"):
                        kv = {c: "9900" for c in cols}      # 非日派生列（如 freq）给个占位值
                        kv[cols[0]] = _i
                        kv.update({"ann_date": d1, "pub_date": d1, "date": d1})
                        ident = tpl.format(**kv).replace("*", "9900")
                        RAW.write(_r["domain"], d1, ident, b'[["selftest"]]')
                r4 = _me.check_rw1(_FakeCon(), ledger)
                n_detail4 = sum(v.get("missing_detail_total", 0) for v in r4.values())
                print(f"  ⑥ 按模板补齐后细判转绿（{n_detail4} 条）：",
                      "OK" if n_detail4 == 0 else "FAIL（补齐了还报缺 ⇒ 模板/匹配口径不一致）")
                ok &= (n_detail4 == 0)
            finally:
                _me.lake_idents_of_day = real_ids
                _me.lake_pairs_of_day = real_pairs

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

            # ⑧ 缺口账本**陈旧条目**（B-03 + `DEF-20261112-07`/`-14` P1）：判定必须**按规则族
            #    逐标识**，不许再"该域目录里有任意 `.gz`"就算修复。六组一起钉：
            #      ⑧a 只有 kline 族文件 ⇒ funding 的条目**不许**判"已修复"（旧口径判成已修复）；
            #      ⑧b 反向：只有 funding 文件 ⇒ kline 条目**不许**判已修复；
            #      ⑧c 两族都齐 ⇒ 判已修复、`prune_ledger` **只摘这一天**（其余留）；
            #      ⑧d 没有 lake 连接 ⇒ `prune_ledger` **拒绝执行**（摘账本不可回滚，fail-closed）；
            #      ⑧e 明细超上限 ⇒ `repaired_n` 保留全量 + `repaired_truncated=true`（不再自相矛盾）；
            #      ⑧f 无 `ident_lag` 占位的规则只能走**代理判据** ⇒ 记入 `proxy_rules`（proxy=true）。
            real_ids2, real_pairs2 = _me.lake_idents_of_day, _me.lake_pairs_of_day
            saved_max = _me.REPAIRED_LIST_MAX
            try:
                dA, dB, dC = "2026-01-06", "2026-01-07", "2026-01-08"
                _fak = {dA: ["AAA"], dB: ["AAA"], dC: ["AAA"]}
                _me.lake_idents_of_day = (
                    lambda con, key, table, date_col, day, id_col: list(_fak.get(day, [])))
                _me.lake_pairs_of_day = (
                    lambda con, key, table, date_col, day, cols: [(s, "9900")
                                                                  for s in _fak.get(day, [])])
                _kl = "{symbol}.klines.{freq}".format(symbol="AAA", freq="9900")
                RAW.write("crypto", dA, _kl, b'[["x"]]')          # 只有 kline 族
                RAW.write("crypto", dB, "AAA.funding", b'[["x"]]')  # 只有 funding 族
                RAW.write("crypto", dC, _kl, b'[["x"]]')          # 两族都齐
                RAW.write("crypto", dC, "AAA.funding", b'[["x"]]')
                _me._DIR_CACHE.clear()
                _me._COVER_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                _rules8 = {"rules": {"crypto.kline": {"accepted": [dA, dB, dC], "n": 3},
                                     "crypto.funding": {"accepted": [dA, dB, dC], "n": 3},
                                     "fut.contract": {"accepted": ["2026-01-09"], "n": 1}}}
                st8 = _me.ledger_stale(_rules8, _FakeCon())
                _rep = {(x["rule"], x["date"]) for x in st8["repaired"]}
                g_a = ("crypto.funding", dA) not in _rep
                g_b = ("crypto.kline", dB) not in _rep
                g_c = {("crypto.kline", dC), ("crypto.funding", dC)} <= _rep
                g_f = st8.get("proxy_rules") == ["fut.contract"]
                print(f"  ⑧a 只有 kline 文件时 funding 不算修复（repaired={sorted(_rep)}"
                      f"；checked={st8.get('checked_days')} dir_missing={st8.get('dir_missing')}"
                      f" unver={st8.get('unverifiable_n')} by_rule={st8.get('by_rule')}）：",
                      "OK" if g_a else "FAIL（退回域级任意 .gz 口径就会变绿）")
                print("  ⑧b 反向（只有 funding 文件时 kline 不算修复）：",
                      "OK" if g_b else "FAIL")
                print("  ⑧c 两族都齐才判修复：", "OK" if g_c else "FAIL")
                print("  ⑧f 无占位符规则标记为代理判据：", "OK" if g_f else "FAIL")
                ok &= bool(g_a and g_b and g_c and g_f)
                pr8 = _me.prune_ledger({"rules": {"crypto.kline": {"accepted": [dA, dB, dC], "n": 3},
                                                  "crypto.funding": {"accepted": [dA, dB, dC], "n": 3}}},
                                       _FakeCon())
                g_8c = (pr8["removed_n"] == 4
                        and pr8["removed"].get("crypto.kline") == [dA, dC]
                        and pr8["removed"].get("crypto.funding") == [dB, dC])
                print(f"  ⑧c' 只摘各自族真补齐的天（{pr8['removed']}）：",
                      "OK" if g_8c else "FAIL")
                ok &= bool(g_8c)
                # ⑧d 无连接 ⇒ 拒绝摘（fail-closed）；账本一个字节都不许变
                _led_nc = {"rules": {"crypto.funding": {"accepted": [dA], "n": 1}}}
                pr_nc = _me.prune_ledger(_led_nc, None)
                g_d = (bool(pr_nc.get("error")) and pr_nc["removed_n"] == 0
                       and _led_nc["rules"]["crypto.funding"]["accepted"] == [dA])
                print("  ⑧d 无 lake 连接时拒绝摘账本：", "OK" if g_d else "FAIL")
                ok &= bool(g_d)
                # ⑧e 明细上限：`repaired_n` 报全量，列表截断必须**显式标注**
                _fak.update({"2026-01-10": ["AAA"], "2026-01-11": ["AAA"],
                             "2026-01-12": ["AAA"]})
                for _d in ("2026-01-10", "2026-01-11", "2026-01-12"):
                    RAW.write("crypto", _d, "AAA.funding", b'[["x"]]')
                _me._DIR_CACHE.clear(); _me._COVER_CACHE.clear()
                _me.REPAIRED_LIST_MAX = 2
                st_e = _me.ledger_stale({"rules": {"crypto.funding": {
                    "accepted": ["2026-01-10", "2026-01-11", "2026-01-12"], "n": 3}}}, _FakeCon())
                g_e = (st_e["repaired_n"] == 3 and len(st_e["repaired"]) == 2
                       and st_e["repaired_truncated"] is True)
                print(f"  ⑧e 截断时显式标注（n={st_e['repaired_n']} / "
                      f"shown={len(st_e['repaired'])} / truncated={st_e['repaired_truncated']}）：",
                      "OK" if g_e else "FAIL")
                ok &= bool(g_e)
            finally:
                _me.lake_idents_of_day = real_ids2
                _me.lake_pairs_of_day = real_pairs2
                _me.REPAIRED_LIST_MAX = saved_max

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
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                e1 = _me.etf_check(_c2)
                RAW.write("etf", "2026-10-19", "BBB.SH.day.bfq._._260", b'[["x"]]')
                RAW.write("etf", "2026-10-20", "AAA.SH.day.bfq._._260", b'[["x"]]')
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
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

            # ⑩ **覆盖语义**（(d)，2026-10-18 老板批）：当日目录没有文件、但邻日目录有一份
            #    **字节能证明覆盖这一天**的响应 ⇒ 不算缺（计 `covered_elsewhere`）；
            #    而**字节不能证明**（邻日文件里没有那天的 bar）⇒ 仍然判红。
            #    负例化身：① 把 `cover_hit` 改成"目录里有同名文件就算覆盖"（不看字节）
            #              ⇒ 第二半 FAIL；② 把 `cover_semantics` 摘掉 / prober 恒空
            #              ⇒ 第一半 FAIL。
            _fut_rule = {"name": "SELFTEST.fut", "domain": "fut", "key": "", "table": "",
                         "ident_lag": "{symbol}", "cover_semantics": True,
                         "cover_probe": "fut_jsonp", "cover_fwd_days": 30}
            _dX = _me._shift(d1, +2)                # 响应落在**更晚**的目录（= 期货的归档语义）
            RAW.write("fut", _dX, "SELF0.DCE",
                      ('/*x*/var _t=([{"d":"%s 09:00:00","c":"1"}]);' % d1).encode("utf-8"))
            RAW.write("fut", _dX, "SELF1.DCE",
                      ('/*x*/var _t=([{"d":"%s 09:00:00","c":"1"}]);'
                       % _me._shift(d1, -3)).encode("utf-8"))
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            hit_ok = _me.cover_hit("fut", d1, "SELF0.DCE", _fut_rule)
            hit_no = _me.cover_hit("fut", d1, "SELF1.DCE", _fut_rule)
            good10 = bool(hit_ok) and hit_ok.get("evidence") == "bytes" \
                and hit_ok.get("dir") == _dX and not hit_no
            print(f"  ⑩ 覆盖语义：邻日字节覆盖当日 ⇒ 认得（{bool(hit_ok)}，取证 "
                  f"{(hit_ok or {}).get('evidence')}，在 {_dX}）／邻日字节**不**覆盖 ⇒ 不认"
                  f"（{bool(hit_no)}）：",
                  "OK" if good10 else "FAIL（前者=把「字节在别处」判成缺；后者=没取证就算齐）")
            ok &= bool(good10)

            # ⑩b **只认字节**（`cover_meta_fallback=False`）必须真的挡住"请求窗口 ≠ 实际覆盖"
            #     那条假绿路径：造一份**字节解析不出**（html 错误页）但 `.meta.params` 里
            #     明明写着窗口的文件 ⇒ 允许兜底时认（取证 meta）、禁止兜底时必须**不认**。
            #     负例化身：把 `allow_meta` 写死 True ⇒ 后半 FAIL；写死 False ⇒ 前半 FAIL。
            RAW.write("fut", _dX, "SELF2.DCE", b"<html>502 bad gateway</html>",
                      params={"start": "2026-01-01", "end": _dX})
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            r_meta = dict(_fut_rule, cover_meta_fallback=True)
            r_bytes = dict(_fut_rule, cover_meta_fallback=False)
            h_meta = _me.cover_hit("fut", d1, "SELF2.DCE", r_meta)
            h_bytes = _me.cover_hit("fut", d1, "SELF2.DCE", r_bytes)
            good10b = bool(h_meta) and h_meta.get("evidence") == "meta" and not h_bytes
            print(f"  ⑩b 只认字节：允许兜底时取证 {((h_meta or {}).get('evidence'))}"
                  f"／禁止兜底时 {bool(h_bytes)}（必须 False）：",
                  "OK" if good10b else "FAIL（假绿路径没被挡住）")
            ok &= bool(good10b)

            # ⑩c **半截文件（`partial`）连"允许兜底"也不认**：取数中途失败的文件其"请求窗口"
            #     不是它真正覆盖的范围（实测 4 个 (标的×周期) 因此被漏掉）。
            #     负例化身：`_cover_of_file` 里不检查 `cover.partial` ⇒ 本项 FAIL。
            RAW.write("fut", _dX, "SELF3.DCE", b"<html>502</html>",
                      params={"start": "2026-01-01", "end": _dX}, partial=True)
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            h_part = _me.cover_hit("fut", d1, "SELF3.DCE",
                                   dict(_fut_rule, cover_meta_fallback=True))
            print(f"  ⑩c 半截文件（partial）不作覆盖依据：{bool(h_part)}（必须 False）：",
                  "OK" if not h_part else "FAIL")
            ok &= not h_part

            # ⑩d **期日目录**（2026-10-19 加，窗口制落地）：整年/整月窗口的响应落在
            #     `<YYYY>-01-01` / `<YYYY-MM>-01` 目录里 —— 邻窗（±1 天）够不到，旧口径把
            #     这批**真实存在且覆盖当日**的字节判成"缺"（实测 crypto.kline 36 条）。
            #     负例化身：把 `cover_hit` 里那段 `period` 候选去掉 ⇒ 本项 FAIL（半死在
            #     "字节不覆盖 ⇒ 不认"那一半 ⇒ 说明不是"只要目录在就算"）。
            _y_ = d1[:4]
            _period_d = f"{_y_}-01-01"
            # ⚠️ 必须用**窄邻窗**的规则（back/fwd 各 1 天）来测：`_fut_rule` 的 back=0
            #    ⇒ 它的搜索窗口本来就从最早期目录开始（`i0=0`），期日目录正好落在窗口里
            #    ⇒ 测不出新路径（实测第一版自检就是这么假绿的：命中了但 scope=neighbor）。
            _period_rule = dict(_fut_rule, cover_back_days=1, cover_fwd_days=1)
            RAW.write("fut", _period_d, "SELF4.DCE",
                      ('/*x*/var _t=([{"d":"%s 09:00:00","c":"1"}]);' % d1).encode("utf-8"))
            RAW.write("fut", _period_d, "SELF5.DCE",
                      ('/*x*/var _t=([{"d":"%s 09:00:00","c":"1"}]);'
                       % _me._shift(d1, -400)).encode("utf-8"))
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            h_per = _me.cover_hit("fut", d1, "SELF4.DCE", _period_rule)
            h_per_no = _me.cover_hit("fut", d1, "SELF5.DCE", _period_rule)
            good10d = (bool(h_per) and h_per.get("scope") == "period"
                       and h_per.get("dir") == _period_d and h_per.get("evidence") == "bytes"
                       and not h_per_no)
            print(f"  ⑩d 期日目录覆盖（{_period_d}\\ 的字节罩住当日 ⇒ 认得 "
                  f"{bool(h_per)}，scope={(h_per or {}).get('scope')}／期日字节**不**覆盖 ⇒ 不认 "
                  f"{bool(h_per_no)}）：",
                  "OK" if good10d else "FAIL（前半=窗口制落地被判成缺；后半=没取证就算齐）")
            ok &= bool(good10d)

            # ⑪ prober 三形态各认一种源的原样字节（认不出必须返回 None，**不猜**）
            _b = (b'[[1791849600000,"1","1","1","1","1"],[1792108799000,"2","2","2","2","2"]]')
            _f = ('var _t=([{"d":"2026-10-16","c":"1"},{"d":"2026-10-16 21:30:00","c":"2"}]);'
                  ).encode("utf-8")
            _t = (b'{"code":0,"data":{"sh510300":{"day":[["2026-10-16","3.9","3.9","3.9",'
                  b'"3.9","100"]],"qt":{}}}}')
            pb, pf, pt = (_me.probe_binance_json(_b), _me.probe_fut_jsonp(_f),
                          _me.probe_tencent_day(_t))
            good11 = (pb == {"2026-10-13", "2026-10-15"} and pf == {"2026-10-16"}
                      and pt == {"2026-10-16"}
                      and _me.probe_binance_json(b"not json") is None
                      and _me.probe_fut_jsonp(b"<html>") is None
                      and _me.probe_tencent_day(b"{}") is None)
            print(f"  ⑪ 三个 prober（binance={sorted(pb or [])} / fut={sorted(pf or [])} / "
                  f"tencent={sorted(pt or [])}；认不出=None）：", "OK" if good11 else "FAIL")
            ok &= bool(good11)

            # ⑫ 期货的**夜盘口径**：日历日 D-1 的夜盘 bar 属于交易日 D
            #    （`covers_day(fut_like=True)`）—— 没有它，只有夜盘那半天的合约会被误判成缺。
            cov_night = {"days": [_me._shift(d1, -1)]}
            good12 = (_me.covers_day(cov_night, d1, fut_like=True)
                      and not _me.covers_day(cov_night, d1, fut_like=False))
            print(f"  ⑫ 期货夜盘归下一交易日（日历日 {_me._shift(d1, -1)} 罩得住交易日 {d1}）：",
                  "OK" if good12 else "FAIL")
            ok &= bool(good12)
            # ⑬ **RW-3 必须读应答体**（2026-10-23 加，DEF-20261021-05）：
            #    旧口径 = `raw_days_of(domain)[-1]`，即"目录里有文件就算新鲜" ⇒ 东财那 89 字节的
            #    `{"version":null,"result":null,"success":false,...,"code":9201}` 空壳，把湖里
            #    **8 个交易日的空洞**判成「✓ 新鲜度：原始层 2026-10-20 / lake 2026-10-12」。
            #    负例化身：把 `raw_last_data_day` 换回 `raw_days_of(domain)[-1]`
            #    ⇒ 下面 ③ 恒为 False（`shell_only` 永不成立）⇒ 本项 FAIL。
            SHELL13 = json.dumps({"version": None, "result": None, "success": False,
                                  "message": "返回数据为空", "code": 9201},
                                 ensure_ascii=False).encode("utf-8")
            good13a = (_me.payload_shell_reason(SHELL13) is not None
                       and _me.payload_shell_reason(b'{"success":true,"result":{"data":[]}}')
                       is not None
                       and _me.payload_shell_reason(b"") is not None
                       and _me.payload_shell_reason(b'{"success":true,"result":{"data":[{"a":1}]}}')
                       is None
                       and _me.payload_shell_reason(b"<html>502 bad gateway</html>") is None
                       and _me.payload_shell_reason(b"2026-10-20,1,2\n") is None)
            _dom13 = "news"          # 已登记域、且**没有任何规则用它**（规则表里没有 news）
            for _d in (d0, d1):      # ⇒ 下面这两天的目录由本项独享，不会被别的用例的夹具污染
                RAW.write(_dom13, _d, "fam", SHELL13)
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            day13a, _note13a, sh13a = _me.raw_last_data_day(_dom13)
            _rule13 = {"name": "SELFTEST.rw3", "domain": _dom13, "key": "biz",
                       "table": "selftest", "date_col": "d", "ident_lag": "fam"}
            RULES.RULES.append(_rule13)
            real_last_day = _me.lake_last_day
            _me.lake_last_day = lambda *a, **k: d1          # lake 有数据（造假绿的前提）
            try:
                r13a = _me.check_rw3(_FakeCon())["SELFTEST.rw3"]
                RAW.write(_dom13, d1, "fam", b'{"success":true,"result":{"data":[{"a":1}]}}')
                _me._DIR_CACHE.clear()
                _me._RAWDAYS_CACHE.clear()
                r13b = _me.check_rw3(_FakeCon())["SELFTEST.rw3"]
            finally:
                _me.lake_last_day = real_last_day
                RULES.RULES.remove(_rule13)
            good13 = (day13a == "" and len(sh13a) == 2
                      and r13a.get("shell_only") is True and r13a.get("raw_last") == ""
                      and r13b.get("shell_only") is False and r13b.get("raw_last") == d1)
            print(f"  ⑬ RW-3 读应答体：空壳日 {sh13a} ⇒ 非空日 {day13a or '-'}（shell_only="
                  f"{r13a.get('shell_only')}）；补一份真载荷 ⇒ 非空日 {r13b.get('raw_last')}"
                  f"（shell_only={r13b.get('shell_only')}）：",
                  "OK" if (good13 and good13a) else "FAIL（空壳被当成新鲜证据！）")
            ok &= bool(good13 and good13a)

            # ⑭ **「只增不减」只在同一请求作用域内比较**（2026-10-23 加，DEF-20261021-05）：
            #    跨日区间请求（东财 `10-13~10-21` = 54 片）与单日请求（`10-21~10-21` = 9 片）
            #    落在同一 (域,日,标识) 上时，`9 < 54` 是**口径不同**，不是"拿到的更少"。
            #    旧口径一律拒写 ⇒ 该日的单日真字节**永远写不进去**（实测：东财 10-21 目录日
            #    被那晚的区间残骸占住，A8 只能报"跨日区间残留，逐日不可判"）。
            #    负例化身：把 `existing_scope` 的比较去掉（退回只比片数）⇒ 第二半 FAIL；
            #              把"同作用域变少仍拒写"去掉 ⇒ 第三半 FAIL（保护被放宽）。
            # ⚠️ `_原始层助手` 在 `落地\` 下（与落地脚本同目录）⇒ 临时加路径，用完摘掉。
            _land14 = str(Path(__file__).resolve().parent.parent / "落地")
            _added14 = _land14 not in sys.path
            if _added14:
                sys.path.insert(0, _land14)
            try:
                import _原始层助手 as _H
            finally:
                if _added14:
                    sys.path.remove(_land14)

            def _mk14(scope: str, n: int) -> list:
                return [_H.Shard("page", b'[["x"]]', "u",
                                 ({"batch": scope} if scope else {})) for _ in range(n)]

            _id14 = "scope14"
            s14a = _H.merge_and_write(domain=_dom13, day=d1, ident=_id14,
                                      shards=_mk14("2026-10-13~2026-10-21", 54), guard=True)
            s14b = _H.merge_and_write(domain=_dom13, day=d1, ident=_id14,
                                      shards=_mk14("2026-10-21~2026-10-21", 9), guard=True)
            s14c = _H.merge_and_write(domain=_dom13, day=d1, ident=_id14,
                                      shards=_mk14("2026-10-21~2026-10-21", 5), guard=True)
            # 不声明 batch 的写入方（加密/公告/研报/期货）：两边都是 "" ⇒ 变少必须照旧拒写
            s14d = _H.merge_and_write(domain=_dom13, day=d1, ident="scope14b",
                                      shards=_mk14("", 3), guard=True)
            s14e = _H.merge_and_write(domain=_dom13, day=d1, ident="scope14b",
                                      shards=_mk14("", 1), guard=True)
            good14 = (s14a.get("chunks") == 54 and s14b.get("files") == 1
                      and s14b.get("chunks") == 9 and not s14b.get("kept")
                      and s14c.get("files") == 0 and s14c.get("kept") is True
                      and s14d.get("files") == 1 and s14e.get("files") == 0
                      and s14e.get("kept") is True)
            print(f"  ⑭ 只增不减**按作用域**比较：区间 54 片 → 单日 9 片 "
                  f"{'放行' if s14b.get('files') == 1 else '被拒'}"
                  f"／同作用域 9→5 片 {'拒写' if s14c.get('kept') else '放行(!)'}"
                  f"／未声明 batch 3→1 片 {'拒写' if s14e.get('kept') else '放行(!)'}：",
                  "OK" if good14 else "FAIL（跨作用域仍被误拒 or 同作用域保护被放宽）")
            ok &= bool(good14)

            # ⑮ RW-1d 板块**双向**对拍（2026-10-27 加，DEF-20261026-27 ③）─────────────
            #    RW-1 的口径是单向「lake 有 ⇒ 原始层必须有」，于是"lake 整块缺一个板块"
            #    **永远不进候选**：现场北交所 347 只自 2026-09-21 起整板消失 20 个交易日，
            #    RW-1 一次都没报过。本条补的是另一半方向。
            #    负例化身：① 把 `board_pair_gap` 的 `raw_only` 分支删掉 ⇒ ⑮/⑮e FAIL
            #      （"原始层有、库里整块没有"再也看不见 —— 那正是本单要补的那半边）；
            #      ② 把"两边都 0"也报成缺口 ⇒ ⑮d FAIL（该板块库内从无数据 ⇒ 天天假红）。
            g15 = board_pair_gap({"SH": 10, "SZ": 20}, {"SH": 10, "SZ": 20})
            g15b = board_pair_gap({"SH": 10, "SZ": 20, "BJ": 343}, {"SH": 10, "SZ": 20})
            g15c = board_pair_gap({"SH": 10}, {"SH": 10, "SZ": 20})
            g15d = board_pair_gap({"SH": 10, "BJ": 0}, {"SH": 10, "BJ": 0})
            print(f"  ⑮ 板块双向：相等⇒无缺口／原始层有 lake 无 ⇒ "
                  f"{[b for b, _r, _l in g15b['raw_only']]}／lake 有原始层无 ⇒ "
                  f"{[b for b, _r, _l in g15c['lake_only']]}／两边都 0 不报 ⇒ "
                  f"{not g15d['raw_only'] and not g15d['lake_only']}：",
                  "OK" if (not g15["raw_only"] and not g15["lake_only"]
                           and [b for b, _r, _l in g15b["raw_only"]] == ["BJ"]
                           and [b for b, _r, _l in g15c["lake_only"]] == ["SZ"]
                           and not g15d["raw_only"] and not g15d["lake_only"]) else "FAIL")
            ok &= bool(not g15["raw_only"] and not g15["lake_only"]
                       and [b for b, _r, _l in g15b["raw_only"]] == ["BJ"]
                       and [b for b, _r, _l in g15c["lake_only"]] == ["SZ"]
                       and not g15d["raw_only"] and not g15d["lake_only"])

            # ⑮e 集成（**全合成**：临时 raw 根 + 内存 DuckDB）：一天里原始层有 BJ/SH/SZ、
            #     lake 只有 SH/SZ ⇒ 真判据（`board_pair_check`）必须点名 BJ 漏入库。
            #     ⚠️ 只打桩 `lake_attach`/`lake_last_day`（本该连真 lake 的两个入口），
            #        其余（raw 目录扫描 + 板块归一 + 双向比较）走**生产代码本体**。
            import duckdb as _dd15
            _raw15 = tmp / "ashare_minute" / d1
            _raw15.mkdir(parents=True, exist_ok=True)
            for _n in ("600000.SH.min.1m.gz", "000001.SZ.min.1m.gz", "920001.BJ.min.1m.gz"):
                (_raw15 / _n).write_bytes(b"")
            _con15 = _dd15.connect()
            _con15.execute("CREATE SCHEMA biz")
            _con15.execute("CREATE TABLE biz.minute_1_adj (ts_code VARCHAR, trade_time TIMESTAMP)")
            for _c in ("600000.SH", "000001.SZ"):
                _con15.execute("INSERT INTO biz.minute_1_adj VALUES (?, CAST(? AS TIMESTAMP))",
                               [_c, f"{d1} 09:31:00"])
            _sv15 = (globals()["lake_attach"], globals()["lake_last_day"])
            globals()["lake_attach"] = lambda con, key, ro=True, use=False: "biz"
            globals()["lake_last_day"] = lambda *a, **k: d1
            try:
                r15 = board_pair_check(_con15)
            finally:
                globals()["lake_attach"], globals()["lake_last_day"] = _sv15
                _con15.close()
            _bj15 = [b for b, _r, _l in r15.get("raw_only") or []]
            print(f"  ⑮e 集成（合成一天）：原始层 {r15.get('raw')} / lake {r15.get('lake')} "
                  f"⇒ raw_only={_bj15}：", "OK" if _bj15 == ["BJ"] else f"FAIL（{r15}）")
            ok &= bool(_bj15 == ["BJ"])

            # ⑯ RW-5 重建输入（2026-11-05，DEF-20261104-07②）━━━━━━━━━━━━━━━━━━━━━━━━━━
            #   合成夹具：「本地详情 3 份 / 原始层 1 份」⇒ 判据必须红；补齐到 3 份 ⇒ 必须转绿。
            #   负例化身（都是"改回旧行为必判红"）：
            #     ① `rebuild_inputs_check` 不再复用 `池库体检.csi_rebuild_inputs_check`（口径分裂）
            #        或它漏判份数差 ⇒ ⑯ 红；
            #     ② `rw5_verdict` 不再把 errors 映射成 FAIL（判据算出来没人读 = 静默失效）⇒ ⑯ 红；
            #     ③ 把"判据没跑"当通过 ⇒ ⑯d 红。
            _rb = tmp / "rw5_raw"
            (_rb / "d1").mkdir(parents=True, exist_ok=True)
            (_rb / "d1" / "ann_1.json.gz").write_bytes(b"x")
            _rm = tmp / "rw5_meta"
            (_rm / "详情").mkdir(parents=True, exist_ok=True)
            for _i in (1, 2, 3):
                (_rm / "详情" / f"{_i}.json").write_text("{}", encoding="utf-8")
            _r5 = rebuild_inputs_check(raw_pool=_rb, meta_dir=_rm)
            _f5a, _ = rw5_verdict(_r5)
            _red5 = any("原始层只有" in x for x in _f5a)
            print(f"  ⑯ RW-5 本地 3 份 / 原始层 1 份 ⇒ 必须红（点名差 2 份）："
                  f"{_f5a[:1]}", "OK" if _red5 else "FAIL（判据没红！）")
            ok &= bool(_red5)
            for _i in (2, 3):
                (_rb / "d1" / f"ann_{_i}.json.gz").write_bytes(b"x")
            _r5b = rebuild_inputs_check(raw_pool=_rb, meta_dir=_rm)
            _f5b, _ = rw5_verdict(_r5b)
            _green5 = not _f5b
            print(f"     补齐到 3 份 ⇒ 必须转绿（本地 3 / 原始层 3）：",
                  "OK" if _green5 else f"FAIL（{_f5b}）")
            ok &= bool(_green5)
            _f5d, _ = rw5_verdict({"error": "boom"})
            _red5d = any("未能执行" in x for x in _f5d)
            print(f"     判据没跑（error）⇒ 必须红：", "OK" if _red5d else "FAIL（被当通过）")
            ok &= bool(_red5d)
            # ⑯b/⑯c **接线判据**（2026-11-05）：判据再准，缺口的**产生源**没接上就等于没有。
            #   病灶形态 = "声明 ≠ 接线"（本仓栽过多次）：`元数据/` 的写入方只写本地、不落原始层，
            #   而补拉链里只有它一条命令 ⇒ 缺口每晚再生、只能等人看见红再手工补。
            #   负例化身：把 BACKFILL["pool"] 改回单命令（只留落地）⇒ ⑯b 红；
            #   把某条 timeout_s 调大让两者之和 > 400（b1 传的每域预算）⇒ ⑯c 红（补落永远预算用尽）。
            import 原始层规则 as _R5
            _ib = _R5.BACKFILL.get("pool") or {}
            _cmds5 = _ib.get("cmds") or []
            _bins5 = [" ".join(str(x) for x in (c.get("cmd") or [])) if isinstance(c, dict)
                      else " ".join(str(x) for x in c) for c in _cmds5]
            _has5 = any("补落调样公告.py" in b for b in _bins5)
            print(f"  ⑯b BACKFILL['pool'] 里挂了「补落调样公告.py」（{len(_bins5)} 条命令）：",
                  "OK" if _has5 else "FAIL（缺口会每天再生：写入方只写本地）")
            ok &= bool(_has5)
            _sum5 = sum(int((c.get("timeout_s") or 0) if isinstance(c, dict) else 0)
                        for c in _cmds5)
            _ok5c = bool(_cmds5) and 0 < _sum5 <= 400
            print(f"  ⑯c 两条命令 timeout_s 之和 {_sum5}s ≤ b1 的每域预算 400s（否则补落永远跑不到）：",
                  "OK" if _ok5c else "FAIL（预算吃掉补落 = 等于没接线）")
            ok &= bool(_ok5c)

            # ⑰ **静态站月档 ZIP 也算覆盖**（2026-11-11 加：f3 那 57 条假红的根因）─────
            #    现场：`crypto.funding` 报 57 个 (交易日 × 标识) "没有原始层文件"，全是
            #    EOSUSDT/FRONTUSDT/MATICUSDT 在 2026-10-13~10-29 连续每天；那 3 只是退市标的
            #    （`DELISTED_ARCHIVED`，API 早已不返），源字节只有 `data.binance.vision` 的
            #    **月档 ZIP**（`<SYM>.fundingRate.gz`，落在 `<YYYY-MM>-01` 目录、`.meta.cover=null`）
            #    ⇒ ident 名不在 alts、probe 只认 JSON ⇒ 两条取证路径全空 ⇒ 判成缺。
            #    这里钉三件事：① ZIP 的 CSV 时间列能解析出日集合；② alt ident + 期日目录 +
            #    **字节**取证 ⇒ 认得覆盖；③ ZIP 里**没有**那天的行 ⇒ 仍然不认（负例）。
            #    负例化身：把 `probe_vision_zip_csv` 从注册表摘掉 ⇒ ② FAIL；
            #              把 `covers_day` 换成"有 days 就算覆盖" ⇒ ③ FAIL。
            import datetime as _dtm17
            import io as _io17
            import zipfile as _zip17

            def _ms17(day17: str) -> int:
                return int(_dtm17.datetime.fromisoformat(day17)
                           .replace(tzinfo=_dtm17.timezone.utc).timestamp() * 1000)

            def _zip17_of(ident17: str, days17) -> bytes:
                buf = _io17.BytesIO()
                with _zip17.ZipFile(buf, "w") as zf:
                    zf.writestr(
                        f"{ident17.split('.')[0]}-fundingRate-{d1[:7]}.csv",
                        "calc_time,funding_interval_hours,last_funding_rate\n"
                        + "".join(f"{_ms17(x)},8,0.00010000\n" for x in days17))
                return buf.getvalue()

            _zday17 = f"{d1[:7]}-01"            # 月档归档落点 = 当月 1 日目录
            RAW.write("crypto", _zday17, "SELF7USDT.fundingRate", _zip17_of("SELF7USDT", [d1]))
            RAW.write("crypto", _zday17, "SELF8USDT.fundingRate",
                      _zip17_of("SELF8USDT", [_me._shift(d1, -40)]))
            _me._DIR_CACHE.clear()
            _me._RAWDAYS_CACHE.clear()
            _me._COVER_CACHE.clear()
            _zip_rule = {"name": "SELFTEST.zip", "domain": "crypto", "key": "",
                         "table": "", "ident_lag": "{symbol}.funding",
                         "cover_semantics": True, "cover_probe": "binance_json",
                         "cover_back_days": 60}
            _h17 = _me.cover_hit("crypto", d1, "SELF7USDT.funding", _zip_rule,
                                 alt_idents=["SELF7USDT.fundingRate"])
            _h17no = _me.cover_hit("crypto", d1, "SELF8USDT.funding", _zip_rule,
                                   alt_idents=["SELF8USDT.fundingRate"])
            _pd17 = _me.probe_vision_zip_csv(_zip17_of("SELF7USDT", [d1]))
            # 无表头形态（klines 归档的 CSV 就是这样）：首行是数据，不许当表头丢掉
            _buf17nh = _io17.BytesIO()
            with _zip17.ZipFile(_buf17nh, "w") as _zf17nh:
                _zf17nh.writestr(f"SELF9USDT-klines-{d1[:7]}.csv",
                                 f"{_ms17(d1)},0.1,0.2,0.05,0.15,10,0\n")
            _pd17nh = _me.probe_vision_zip_csv(_buf17nh.getvalue())
            good17 = (bool(_h17) and _h17.get("evidence") == "bytes"
                      and _h17.get("dir") == _zday17
                      and _h17.get("ident") == "SELF7USDT.fundingRate"
                      and not _h17no
                      and _pd17 == {d1}
                      and _pd17nh == {d1}
                      and _me.probe_vision_zip_csv(b"not a zip") is None
                      and _me.probe_vision_zip_csv(b"PK\x03\x04garbage") is None)
            print(f"  ⑰ 月档 ZIP 覆盖（{_zday17} 的 ZIP 罩住 {d1} ⇒ 认得覆盖={bool(_h17)}，"
                  f"取证 {(_h17 or {}).get('evidence')}/scope={(_h17 or {}).get('scope')}；"
                  f"ZIP 里**没有**那天的行 ⇒ 认得覆盖={bool(_h17no)}（应 False）；"
                  f"无表头 CSV 首行不丢 ⇒ {_pd17nh == {d1}}）：",
                  "OK" if good17 else "FAIL（前者=把月档字节判成缺；中者=ZIP 在就认；后者=丢首行）")
            ok &= bool(good17)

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
            # 🔴 2026-11-12（`DEF-20261112-08`）：横幅**必须走 stderr** —— 原来无条件 print 到
            #    stdout ⇒ `--only X --json` 的第一行是中文、第二行才是 envelope，
            #    `json.loads(stdout)` 当场 JSONDecodeError。人读照样看得见（stderr 也上屏）。
            print(f"（窄化：只跑规则 {_ONLY_RULE}；RW-2/RW-3/gpcw 跳过）", file=sys.stderr)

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
    # RW-1d 板块**双向**对拍（DEF-20261026-27 ③）：单向口径看不见"整块板块没入库"
    try:
        bp = board_pair_check(con) if not _ONLY_RULE else {}
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ RW-1d 板块双向对拍执行异常：{type(e).__name__}: {e}")
        bp = {"error": f"{type(e).__name__}: {e}"}
    # RW-5 重建输入（DEF-20261104-07②，2026-11-05）：与 池库体检 的**同一实现**（不复制口径）
    rbi = rebuild_inputs_check() if not _ONLY_RULE else {}
    stale = ledger_stale(ledger, con)

    if prune:
        res = prune_ledger(ledger, con)
        if res.get("error"):
            print(f"✗ 拒绝摘账本：{res['error']}")
            return 1
        save_ledger(ledger)
        print(f"已摘除缺口账本的**已修复**条目：{res['removed_n']} 条"
              f"（按规则 {res['by_rule']}）→ {LEDGER}")
        print("⚠️ 只删「该规则族的自然键/覆盖证据已齐」的条目；**没补的缺口一条不动**"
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
        # 覆盖语义（(d)）：**被邻日/期日响应有据覆盖**的条数列为提示（不是 FAIL、也不是无声通过）——
        # 老板 2026-10-18 批准："0 的依据必须是「字节就在邻日目录、覆盖区间对得上」"，
        # 所以这条提示必须把**取证方式**（bytes=真解析过字节 / meta=只有元数据）报出来。
        # 2026-10-19 扩：候选目录补上**期日目录**（`<YYYY>-01-01` / `<YYYY-MM>-01`，窗口制落地），
        #   并把命中位置分开计数（`covered_period`）—— 取证要求没变，变的是"别处"的范围。
        if v.get("covered_elsewhere"):
            ev = v.get("covered_evidence") or {}
            warn_ev = ("bytes" if set(ev) == {"bytes"} else
                       "meta" if set(ev) == {"meta"} else str(ev))
            warns.append(
                f"RW-1 {name}：{v['covered_elsewhere']} 个 (交易日 × 标识) 的字节**在邻日/期日目录**、"
                f"覆盖区间对得上（取证 {warn_ev}"
                + (f"；其中 **{v['covered_period']} 个落在期日目录**" if v.get("covered_period") else "")
                + "）—— 不算缺；例："
                f"{[(x.get('date'), x.get('ident'), x.get('bytes_in')) for x in (v.get('covered_elsewhere_examples') or [])[:2]]}")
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
    # RW-1d 板块双向对拍（DEF-20261026-27 ③）
    if bp.get("error"):
        fails.append(f"RW-1d 板块双向对拍未能执行：{bp['error']} —— 判据没跑就不能算通过")
    elif bp.get("raw_only"):
        fails.append(
            f"RW-1d 板块双向（{bp.get('day')}）：原始层有、lake **整块没有** ⇒ 漏入库："
            + "、".join(f"{b}（原始层 {r} 只 / lake {l} 只）" for b, r, l in bp["raw_only"])
            + "；原始层板块 " + str(bp.get("raw")) + " / lake 板块 " + str(bp.get("lake")))
    elif bp.get("lake_only"):
        fails.append(
            f"RW-1d 板块双向（{bp.get('day')}）：lake 有、原始层**整块没有** ⇒ 原始层缺板块："
            + "、".join(f"{b}（原始层 {r} 只 / lake {l} 只）" for b, r, l in bp["lake_only"])
            + "；原始层板块 " + str(bp.get("raw")) + " / lake 板块 " + str(bp.get("lake")))
    # RW-5 重建输入（DEF-20261104-07②）：判据没跑 = 不能算通过（本仓口径）
    _f5, _w5 = rw5_verdict(rbi)
    fails.extend(_f5)
    warns.extend(_w5)
    for name, v in rw3.items():
        lag = v.get("lag_days")
        # 🔴 2026-10-23（DEF-20261021-05）：**整域最近 N 天全是空壳** ⇒ 直接判 FAIL。
        # 这不是"落后几天"，而是"文件存在但没有任何数据字节" —— 旧口径会把它读成 ✓ 新鲜。
        if v.get("shell_only"):
            fails.append(f"RW-3 {name}：原始层最近 {RW3_SCAN_DAYS} 个日目录里**一份非空载荷都没有**"
                         f"（{v.get('raw_note') or '全空壳'}）—— 文件存在不代表数据进湖；"
                         f"lake 已有 {v.get('lake_last') or '-'}"
                         f"（rw3 从 2026-10-23 起读应答体，不再看目录是否存在）")
            continue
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
        elif v.get("shell_dirs"):
            # 有真数据，但**更新的日目录是空壳** —— 不算新鲜证据，但也不必判红
            warns.append(f"RW-3 {name}：更新的 {len(v['shell_dirs'])} 个日目录是空壳"
                         f"（{'、'.join(v['shell_dirs'][-3:])}），真实数据止于 {v['raw_last']}"
                         f" —— 空壳文件不计入新鲜度")
    # RW-4 缺口账本：**陈旧条目**（已修复却没摘除）必须被点出（B-03）
    #
    # 🔴 2026-11-03（**DEF-20261103-04**，判据**变严**）：WARN ⇒ **FAIL**。
    #   起因：实测账本里 **131 条**日子"现在原始层已有文件"却仍挂着（crypto.kline 63 /
    #   crypto.funding 63 / ann.master 5），而它只报 WARN ⇒ WARN 不驱动任何流程 ⇒
    #   实测 4 个月没人摘。留着它的静态危害：**再基准化**（重跑 `--init-ledger` 或把
    #   `lake_since` 从 `@INIT` 换成硬起点）时这批条目立刻变成"已接受"豁免 ⇒ 整段缺口
    #   静默消失、RW-1 还显示全绿。摘除通道 = `--prune-ledger`（显式、留痕、只删"已有文件"的）。
    if stale.get("repaired_n"):
        fails.append(
            f"RW-4 缺口账本：{stale['repaired_n']} 条**已修复但没摘除**的陈旧条目"
            f"（总 {stale['total']} 条；判定 = **该规则族**的自然键字节已齐，含邻日/期日覆盖取证）"
            f"—— 留着的风险是「再基准化」时整段缺口静默消失"
            f"；按规则：{stale['by_rule']}"
            f"；例：{[(x['rule'], x['date']) for x in stale['repaired'][:3]]}"
            + ("；🔴 明细已截断（repaired_truncated=true）"
               if stale.get("repaired_truncated") else "")
            + "；摘除：`--prune-ledger`（本判据不自动删：判据自己改状态会让下次跑看不出这里刚变过）")
    if stale.get("unverifiable_n"):
        warns.append(
            f"RW-4 缺口账本：{stale['unverifiable_n']} 条**无法判定是否已修复**"
            f"（lake 该日取不到期望自然键 / 未给连接）—— fail-closed：**不算修复、也不摘**"
            f"；例：{stale['unverifiable'][:3]}")
    if stale.get("proxy_rules"):
        warns.append(
            f"RW-4 缺口账本：规则 {stale['proxy_rules']} 走**代理判据**（proxy=true："
            f"`ident_lag` 无占位符，只能判「该日目录有任意 .gz」，不是该族自己的自然键）"
            f"；族级直判已覆盖 {stale.get('checked_days', 0)} 天（有日目录的 accepted 日）")
    if stale.get("orphan"):
        warns.append(f"RW-4 缺口账本：{len(stale['orphan'])} 条**孤儿条目**"
                     f"（规则名已不在规则表里）：{stale['orphan'][:5]}")

    n_bad = sum(len(v.get("bad", [])) for v in rw2.values())
    n_checked = sum(v.get("checked", 0) for v in rw2.values())
    n_covered = sum(int(v.get("covered_elsewhere") or 0) for v in rw1.values())
    n_covered_period = sum(int(v.get("covered_period") or 0) for v in rw1.values())
    ev_total: dict = {}
    for v in rw1.values():
        for k, n in (v.get("covered_evidence") or {}).items():
            ev_total[k] = ev_total.get(k, 0) + int(n)
    cover_stat = {"probes": _PROBE_STAT.get("parses", 0),
                  "budget_hit": _PROBE_STAT.get("budget_hit", 0),
                  "budget": COVER_PROBE_BUDGET,
                  "meta_conflict": _PROBE_STAT.get("meta_conflict", 0),
                  "covered_total": n_covered,
                  "evidence_total": dict(ev_total)}
    if cover_stat["budget_hit"]:
        warns.append(
            f"覆盖取证：达到解析上限 {COVER_PROBE_BUDGET} 份"
            f"（还有 {cover_stat['budget_hit']} 次未取证）—— 那只是「没证到」，"
            f"这些条目仍按缺报红，不放宽任何要求（要看完就提高上限重跑）")
    if cover_stat["meta_conflict"]:
        warns.append(f"覆盖取证：{cover_stat['meta_conflict']} 份的**字节与 .meta 说法冲突**"
                     f"（字节能证明覆盖、元数据说不能）—— 以字节为准，但这是个信号："
                     f"该域的 `.meta.cover` 不可信（E-05 那一类）")

    if _ONLY_RULE:
        # `DEF-20261112-08`：窄化信息必须**机器可读**（横幅已改 stderr）——
        # 否则只传来一份 JSON 的人无从知道"RW-2/RW-3/gpcw/etf/RW-5 根本没跑"。
        warns.append(f"窄化运行：只跑规则 {_ONLY_RULE}；RW-2/RW-3/gpcw/etf/RW-5 未跑，"
                     f"结论只覆盖该规则（别当成全量绿）")

    if as_json:
        print(json.dumps({"schema": 1, "ok": not fails,
                          "data": {"rw1": rw1, "rw2": rw2, "rw3": rw3,
                                   "rw1c_etf": etf, "rw1d_boards": bp,
                                   "rw5_rebuild_inputs": rbi, "ledger": str(LEDGER),
                                   "ledger_stale": stale, "cover_probe": cover_stat,
                                   "only_rule": _ONLY_RULE,
                                   "warns": warns},
                          "error": {"code": "raw_gap", "message": "; ".join(fails)}
                          if fails else None}, ensure_ascii=False, default=str))
        return 0 if not fails else 1

    print("原始层质检（RW-1 覆盖 / RW-1c etf / RW-2 字节 / RW-3 新鲜度 / RW-4 缺口账本"
          " / RW-5 重建输入）")
    if _ONLY_RULE:
        print(f"  窄化：只跑规则 {_ONLY_RULE}；RW-2/RW-3/gpcw/etf/RW-5 跳过（结论只覆盖该规则）")
    print(f"  原始层根：{RAW.RAW_ROOT}（开关 {'on' if RAW.stats()['enabled'] else 'off'}）")
    print(f"  RW-2 抽样校验：{n_checked} 份，不符 {n_bad} 份")
    for name, v in rw1.items():
        if "error" in v:
            print(f"  {_ljust(name, 18)} ⚠️ {v['error'][:80]}")
            continue
        if v.get("period_keyed"):
            flag = "✓" if v.get("raw_files") else "✗"
            print(f"  {_ljust(name, 18)} {flag} 非日频：落 {v.get('raw_files', 0)} 份 / "
                  f"{v.get('raw_days', 0)} 个目录（{v.get('note', '')}）")
            continue
        n_det = v.get("missing_detail_total", 0)
        flag = "✓" if (not v["missing_days"] and not n_det) else "✗"
        print(f"  {_ljust(name, 18)} {flag} lake {v['lake_days']:>5} 天 / 原始层 {v['raw_days']:>5} 天"
              f" / 缺 {v['missing_days']:>4} 天"
              + (f" / 细判缺 {n_det:>5} 个（{v.get('detail_days', 0)} 天 / "
                 f"查 {v.get('detail_idents_checked', 0):,} 个标识）"
                 if v.get("detail_days") else "")
              + (f" / **邻日有据覆盖 {v['covered_elsewhere']:,} 个**"
                 if v.get("covered_elsewhere") else "")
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
        print(f"  {_ljust('gpcw（按期）', 18)} {flag} lake {gpcw['periods_in_lake']} 期 / "
              f"原始层 {gpcw['periods_have_raw']} 期 / 缺 {len(gpcw.get('missing', []))} 期")
    else:
        print(f"  {_ljust('gpcw（按期）', 18)} ⚠️ {gpcw['error'][:70]}")
    if _ONLY_RULE:
        pass
    elif etf.get("error"):
        print(f"  {_ljust('etf（逐日）', 18)} ⚠️ {etf['error'][:70]}")
    elif etf.get("skipped"):
        print(f"  {_ljust('etf（逐日）', 18)} – {etf['skipped']}")
    else:
        flag = "✓" if not etf.get("missing_total") else "✗"
        print(f"  {_ljust('etf（逐日）', 18)} {flag} since {etf.get('since') or '-'} / "
              f"判 {etf.get('judged_days', 0)} 天 / 查 {etf.get('codes_checked', 0)} 个"
              f" / 缺 {etf.get('missing_total', 0)} 个"
              + ("（**已截断**）" if etf.get("truncated") else ""))
    if _ONLY_RULE:
        pass
    elif bp.get("error"):
        print(f"  {_ljust('板块双向 RW-1d', 18)} ⚠️ {bp['error'][:70]}")
    elif bp.get("skipped"):
        print(f"  {_ljust('板块双向 RW-1d', 18)} – {bp['skipped']}")
    else:
        flag = "✓" if not (bp.get("raw_only") or bp.get("lake_only")) else "✗"
        _extra = ""
        if bp.get("raw_only"):
            _extra = " ⇒ **原始层有、lake 没有（漏入库）**：" + str(
                [(b, f"原{r}", f"湖{l}") for b, r, l in bp["raw_only"]])
        elif bp.get("lake_only"):
            _extra = " ⇒ **lake 有、原始层没有**：" + str(
                [(b, f"原{r}", f"湖{l}") for b, r, l in bp["lake_only"]])
        print(f"  {_ljust('板块双向 RW-1d', 18)} {flag} {bp.get('day')}：原始层板块 {bp.get('raw')} "
              f"/ lake 板块 {bp.get('lake')}{_extra}")
    if _ONLY_RULE:
        pass
    elif rbi.get("error"):
        print(f"  {_ljust('重建输入 RW-5', 18)} ⚠️ {rbi['error'][:70]}")
    else:
        _e5h = rbi.get("errors") or []
        print(f"  {_ljust('重建输入 RW-5', 18)} {'✗' if _e5h else '✓'} 中证调样公告："
              + (f"**{len(_e5h)} 处份数差**（详情/附件/锚点）" if _e5h
                 else "详情/附件/锚点 三族：本地份数 ≤ 原始层份数")
              + (f"；例：{_e5h[0][:90]}" if _e5h else ""))
    for name, v in rw3.items():
        if v.get("error"):
            continue
        lag = v.get("lag_days")
        if v.get("shell_only"):
            mark = "✗"                                  # 全空壳 ⇒ 判红（见 main 的 FAIL 段）
        else:
            mark = "✓" if (lag is None or lag <= FRESH_TOL_DAYS) else "⚠"
        # ⚠️ 从 2026-10-23 起这里的"原始层"= **最近一个有真数据的日**（读应答体，不看目录在不在），
        #    取证跟着打出来，读的人才不会把"空壳目录"当成数据日。
        print(f"  {_ljust(name, 18)} {mark} 新鲜度：原始层 {v['raw_last'] or '-'} / "
              f"lake {v['lake_last'] or '-'}"
              + (f"（落后 {lag} 天）" if lag is not None else "")
              + (f"｜取证 {v['raw_note']}" if v.get("raw_note") else "")
              + (f"｜空壳日目录 {len(v['shell_dirs'])} 个" if v.get("shell_dirs") else ""))
    print(f"  缺口账本：{LEDGER}"
          + (f"（init {ledger.get('init_date')}；{stale.get('total', 0)} 条"
             + (f"，陈旧 {stale['repaired_n']} 条" if stale.get("repaired_n") else "")
             + "）" if ledger else "（不存在）"))
    # 覆盖语义（(d)）的总读数：**摆在这一行**，让"某个域报 0"这件事自解释
    # （否则只看 `missing_detail_total=0` 的人无法区分"文件都在当日目录"与"字节在邻日"）。
    if n_covered or cover_stat["probes"]:
        print(f"  邻日/期日覆盖（有据）：合计 {n_covered:,} 个"
              + (f"（其中 **期日目录 {n_covered_period} 个**）" if n_covered_period else "")
              + f"｜取证方式 "
              f"{cover_stat['evidence_total'] or '-'}｜解析载荷 {cover_stat['probes']:,} 份"
              + (f"（**达上限未证 {cover_stat['budget_hit']} 次**）"
                 if cover_stat["budget_hit"] else "")
              + (f"｜字节与 .meta 冲突 {cover_stat['meta_conflict']} 处"
                 if cover_stat["meta_conflict"] else ""))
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
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--init-ledger', '--json', '--only', '--prune-ledger', '--self-test')
    _VALUE_FLAGS = ('--only',)
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="原始层质检", allow_positional=False)
    sys.exit(main(sys.argv[1:]))
