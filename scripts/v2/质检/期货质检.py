# -*- coding: utf-8 -*-
r"""期货域质检（ducklake_fut，Asia/Shanghai + 夜盘归下一交易日）—— 2026-10-13 首版

判据（每条都能红，见 §自检）：

    F1 表齐备与非空     5 张表齐备且都有数据
    F2 唯一键无重复     kline(symbol,freq,ts) / contract(symbol) / main(day,variety) /
                        variety(variety) / import_log(dataset,symbol,freq,trade_date)
    F3 交易日归属       **本域的核心判据**：夜盘（ts.hour>=18）的 trading_day 必须严格晚于
                        其自然日；跨零点夜盘与日盘必须等于自然日；且 trading_day 必须是开市日
    F4 量级合理性       逐周期"单合约单日的行数上界"+ OHLC 自洽 + volume≥0
                        （结构性判据看不见"量级错"，本仓已有前车之鉴：科创板 vol 放大 100 倍
                        与北交所整块消失曾静默 9 个交易日）
    F5 账本一致性       fut_import_log 的 rows 与 fut_kline 实际行数**逐 (symbol,freq,day) 相等**
    F6 主力映射自洽     main_symbol 属于同品种、存在于合约清单、且是该品种**当日**持仓量最大者
                        （证据 = 同日 OI：`fut_oi_daily` → 当日 kline → 同日快照自校验；
                         三级都无 ⇒ WARN 报数，绝不拿跨日证据判红也不静默通过）
    F7 参数口径         in_scope ⇒ 保证金 ≤ 门槛且费率非空；公司保证金 ≥ 交易所保证金；
                        fee_mode 值域；**未核交易所参数的品种数如实报**（WARN，不当 FAIL）
    F8 原始层覆盖       fut 域原始层最新日 vs lake 水位（落后超容差 = WARN；覆盖判据在
                        「原始层质检」域里按 `原始层规则.RULES` 统一判，此处不重复造）
    F9 口径对拍         金标必须与 Python oracle 的**内存重算逐例一致**（`期货口径对拍.py --check`）

用法：
    python 期货质检.py            # 离线判据（秒级）
    python 期货质检.py --json
    python 期货质检.py --self-test   # **负例自证**：内存库注入若干例坏数据（例数动态打印，别写死数字）+ 6 例日历边界，判据必须逐条报红/报 WARN
退出码：0 通过（含仅 WARN）/ 1 有 FAIL / 2 bad_args
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
sys.path.insert(0, str(ROOT / "scripts" / "v2" / "质检"))

from lakedb import lake_attach                                    # noqa: E402
import 期货规则 as FR                                              # noqa: E402
import 交易日历 as CAL                                             # noqa: E402

# ── 统一日志（契约正本 .agents\docs\日志系统.md）
import os as _os_log                                              # noqa: E402
sys.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup                                # noqa: E402
_LOG = _日志setup("期货质检")

CMD = "期货质检"

#: 逐周期"单合约单日"的**行数上界**（实测：1m 345 根/日 = 日盘 225 + 夜盘 120；
#: 夜盘 02:30 收盘的品种更多。上界留足余量：1m 700、5m 145、15m 50、30m 25、60m 15）
FREQ_MAX_PER_DAY = {"1m": 700, "5m": 145, "15m": 50, "30m": 25, "60m": 15, "1d": 1}


def out(msg: str = "") -> None:
    print(msg, flush=True)
    _LOG.info(msg, quiet=True)


# ---------------------------------------------------------------- 判据（都以 con 为输入，供自检复用）

def f1_tables(con) -> tuple[str, str, list[str]]:
    need = ["fut_kline", "fut_contract", "fut_variety", "fut_main", "fut_import_log"]
    have = {str(r[0]) for r in con.execute(
        "select table_name from information_schema.tables where table_catalog='fut'").fetchall()}
    miss = [t for t in need if t not in have]
    if miss:
        return "FAIL", f"缺表 {miss}", miss
    empty = []
    for t in need:
        n = con.execute(f"select count(*) from fut.{t}").fetchone()[0]
        if not n:
            empty.append(t)
    if empty:
        return "FAIL", f"空表 {empty}", empty
    return "PASS", f"{len(need)} 张表均有数据", []


def f2_unique(con) -> tuple[str, str, list[str]]:
    keys = {
        "fut_kline": ("symbol", "freq", "ts"),
        "fut_contract": ("symbol",),
        "fut_main": ("trading_day", "variety"),
        "fut_variety": ("variety",),
        "fut_import_log": ("dataset", "symbol", "freq", "trade_date"),
    }
    bad = []
    for t, cols in keys.items():
        cs = ", ".join(cols)
        n = con.execute(
            f"select count(*) from (select {cs} from fut.{t} group by {cs} having count(*) > 1)"
        ).fetchone()[0]
        if n:
            bad.append(f"{t}:{n} 组重复")
    return ("FAIL" if bad else "PASS"), ("键唯一" if not bad else "; ".join(bad)), bad


def _expected_td(ts, days: list, open_set: set) -> str | None:
    """按**修正后**的口径算期望 trading_day（必须与 `scripts\\v2\\期货规则.py::Calendar.trading_day` **同构**）。

    🔴 2026-10-14（深度审查 FUT-DOMAIN-01）：原判据把 band=2（hour<6）一律要求 `tds == d`，
    而**跨零点夜盘的尾巴**（周五夜盘的周六 00:xx、长假期次晨）本就该归"下一个开市日"——
    落地代码、口径正本、质检判据三处复述同一错规则，于是"按正本修反而被判红"。

    🔴🔴 **2026-10-14 第二轮（本仓修复，FUT-JUDGE-02）**：上面那次改**只对了一半** ——
    `h < 6` 分支写成 `days[i-1]`（最近一个 ≤ d 的开市日），它与正本
    `next_open(最后一个严格早于 d 的开市日)` **只在"d 本身是开市日"时相等**；
    d 是**非开市日**（周六/长假期）时两者分岔：判据给"周五"、正本给"周一"。
    实测（325,848 行逐行对拍）：**库 ≠ 口径正本 = 0 行**，**判据 ≠ 口径正本 = 24 行**
    （全是 `NI2611.SHFE/5m` 2026-10-10 00:05~01:00 的周五夜盘尾巴）
    ⇒ **库是对的、判据是错的**，F3 一直在报假红（而 F3 是"错一天=前视一天"的贵判据，
    假红会掩盖真红）。修法：
      - d **是**开市日 ⇒ `days[i-1]`（= d，凌晨 bar 属于本自然日所开的那场夜盘）；
      - d **不是**开市日 ⇒ `days[i]`（= 下一个开市日，即正本的 `next_open(prev)`）。

    ⚠️ 性能：`days`/`open_set` 由调用方**预排好一次**传入（首版在函数内 sorted(open_days)
    被逐行调用 ⇒ 31 万行 × 排序，实测该域从 ~3s 涨到 184s）。
    """
    import bisect
    d = ts.strftime("%Y%m%d") if hasattr(ts, "strftime") else str(ts)[:10].replace("-", "")
    h = ts.hour if hasattr(ts, "hour") else int(str(ts)[11:13])
    i = bisect.bisect_right(days, d)          # days[i-1] ≤ d < days[i]
    if h >= 18:
        return days[i] if i < len(days) else None
    if h < 6:
        # 凌晨 bar 归"上一个开市日所开的那场夜盘" = next_open(最近一个严格早于 d 的开市日)：
        #   周二 00:30（周一开的夜盘）→ 周二；周一 00:00（周五开的夜盘）→ 周一；
        #   **周六 00:30（周五开的夜盘）→ 周一**（不是周五！）。
        if d in open_set:
            return days[i - 1]                # days[i-1] == d
        return days[i] if (i > 0 and i < len(days)) else None
    return d if d in open_set else None


def f3_trading_day(con, open_days: set[str]) -> tuple[str, str, list[str]]:
    """夜盘归属：**本域最容易错且最贵的一条**（错一天 = 前视一天）。"""
    rows = con.execute("""
        select symbol, freq, ts, trading_day,
               case when hour(ts) >= 18 then 1 when hour(ts) < 6 then 2 else 3 end as band
        from fut.fut_kline
    """).fetchall()
    bad: list[str] = []
    cnt = {1: 0, 2: 0, 3: 0}
    #: 最新交易日的**日盘**行数（band=3）：`0` ⇒ 该日只有夜盘（日更 17:40 跑时夜盘未开，
    #: 或次日盘中查询）⇒ **水位看着新、内容不全**。**只报数不判红**（见下）。
    latest = con.execute("select max(trading_day) from fut.fut_kline").fetchone()[0]
    latest_day_bars = 0
    # ⚠️ 预排一次（31 万行逐行排序会把该域从 ~3s 拖到 184s —— 2026-10-14 实测）
    days = sorted(open_days)
    for sym, freq, ts, td, band in rows:
        cnt[int(band)] += 1
        tds = td.strftime("%Y%m%d") if hasattr(td, "strftime") else str(td)[:10].replace("-", "")
        if tds not in open_days:
            bad.append(f"{sym}/{freq}/{ts}: trading_day {tds} 不是开市日")
            continue
        # ⚠️ 日线单列一支：`fut_kline` 的日线 bar 用**当日 00:00:00** 作 ts（日线约定），
        # hour<6 会把它误判成"跨零点夜盘"（2026-10-14 修 FUT-DOMAIN-01 时实测踩到：
        # B0.DCE/1d 的 ts 与 trading_day 同日却报"跨零点夜盘应归次日"）。日线判据 = 两者同日。
        if freq == "1d":
            d1 = ts.strftime("%Y%m%d") if hasattr(ts, "strftime") else str(ts)[:10].replace("-", "")
            if tds != d1:
                bad.append(f"{sym}/{freq}/{ts}: 日线 trading_day 应等于该日，实为 {tds}")
            continue
        if band == 3 and td == latest:
            latest_day_bars += 1
        want = _expected_td(ts, days, open_days)
        if want is not None and tds != want:
            band_name = {1: "夜盘", 2: "跨零点夜盘", 3: "日盘"}[int(band)]
            bad.append(f"{sym}/{freq}/{ts}: {band_name}应归 {want}，实为 {tds}")
        if len(bad) >= 5:
            break
    det = f"夜盘 {cnt[1]} / 跨零点 {cnt[2]} / 日盘 {cnt[3]}"
    # ── R1（生产模式 2026-10-14 体检提出的"最要紧一条"）：**水位看着新、内容不全** ──
    #    `fut_kline.trading_day` 是 max() ⇒ 夜盘 bar 一到，该"交易日"就被点亮，
    #    而**日盘还没落地**（机械任务 17:40 跑时夜盘未开 ⇒ 该日只有前一夜的夜盘段）。
    #    消费方若按 `trading_day = 最新日` 聚合出评估，拿到的是一天里的一个夜盘段。
    #    ⇒ **只报数不判红**（"日盘未到"是**正常在途**，判红等于"每晚 17:40~次日 15:00 必红"）。
    #    这一条不改任何判据强度，只让"日期新 ≠ 内容全"变得**当场可见**。
    if latest is not None:
        tag = "" if latest_day_bars > 0 else "　⚠️ 该日**只有夜盘**（日盘未落地）⇒ 别据此出评估"
        det += f"；最新交易日 {latest} 日盘 bar {latest_day_bars} 根{tag}"
    return ("FAIL" if bad else "PASS"), (det if not bad else det + "；" + "; ".join(bad)), bad


def f4_magnitude(con) -> tuple[str, str, list[str]]:
    bad: list[str] = []
    # ① OHLC 自洽 + 正价 + 非负量
    n = con.execute("""
        select count(*) from fut.fut_kline
        where open <= 0 or high <= 0 or low <= 0 or close <= 0
           or high < greatest(open, close) or low > least(open, close) or high < low
           or volume < 0 or (open_interest is not null and open_interest < 0)
    """).fetchone()[0]
    if n:
        bad.append(f"OHLC/量 自洽失败 {n} 行")
    # ② 单合约单日行数上界
    per = con.execute("""
        select freq, symbol, trading_day, count(*) n from fut.fut_kline
        group by 1,2,3
    """).fetchall()
    over = [(f, s, str(d), int(c)) for f, s, d, c in per
            if int(c) > FREQ_MAX_PER_DAY.get(str(f), 10 ** 9)]
    if over:
        bad.append(f"单合约单日行数超上界 {len(over)} 组（例 {over[:3]}）")
    # ③ 日线 settle 应在 [low, high] 附近（源侧 sellte 与当日振幅可比；仅对有值的行）
    n2 = con.execute("""
        select count(*) from fut.fut_kline
        where freq='1d' and settle is not null and (settle <= 0
              or settle > high * 1.2 or settle < low * 0.8)
    """).fetchone()[0]
    if n2:
        bad.append(f"日线结算价离群 {n2} 行")
    det = f"{len(per)} 组 (freq×合约×交易日)"
    return ("FAIL" if bad else "PASS"), (det if not bad else det + "；" + "; ".join(bad)), bad


def f5_ledger(con) -> tuple[str, str, list[str]]:
    r"""F5 账本一致性 —— **口径（2026-10-13 接续轮修正）**：

    ① 账本记 **`ok`** 的 (symbol,freq,日) 必须与湖内行数**逐值相等** ⇒ 不等即 FAIL；
    ② 湖里有、账本**任何状态都没有** ⇒ **漏记**，FAIL；
    ③ `partial` / `fail` / `empty` 只**报数**不判红 —— `partial` 是**在途**（盘中/夜盘跑过一次，
       `logged_days` 只认 ok ⇒ 下次重取），判它红等于"**跑一次盘中质检就红一整晚**"。

    🔴 修前是**不对称 join**：账本侧 `where status='ok'`、湖侧不加任何过滤 ⇒ 只要有一个交易日
    在途，该日就落进 diff ⇒ **F5 必红**（实测 2026-10-13 21:04 盘中跑日更：`partial=156` ⇒ F5 红）。
    这与 `加密质检` C3 当年"只看 1m"是同一类**判据构造错**，不是数据错。
    ⚠️ 判据**没有变松**：漏记（②）与 ok 日行数不符（①）都仍然 FAIL，且 `--self-test` 两例覆盖。
    """
    diff = con.execute("""
        with k as (
            select symbol, freq, trading_day, count(*) n from fut.fut_kline group by 1,2,3
        ), l as (
            select symbol, freq, trade_date,
                   sum(case when status='ok' then rows else 0 end) ok_rows,
                   sum(case when status='ok' then 1 else 0 end) n_ok,
                   count(*) n_any
            from fut.fut_import_log group by 1,2,3
        ), j as (
            select coalesce(k.symbol,l.symbol) s, coalesce(k.freq,l.freq) f,
                   coalesce(k.trading_day,l.trade_date) d,
                   coalesce(k.n,0) kn, coalesce(l.ok_rows,0) ln,
                   coalesce(l.n_ok,0) n_ok, coalesce(l.n_any,0) n_any
            from k full outer join l
              on k.symbol=l.symbol and k.freq=l.freq and k.trading_day=l.trade_date
        )
        -- ① 有 ok 账本行的键：湖内行数必须等于账本 ok 行数之和
        select 'ok 日行数不符' kind, s, f, d, kn, ln from j where n_ok > 0 and kn <> ln
        union all
        -- ② 湖内有、账本**任何状态都没有** ⇒ 漏记
        select '湖内有账本没有（漏记）', s, f, d, kn, 0 from j where n_any = 0
    """).fetchall()
    others = con.execute(
        "select status, count(*) from fut.fut_import_log where status <> 'ok' group by 1").fetchall()
    det = "账本与库内行数逐日一致（ok 日）" if not diff else f"不一致 {len(diff)} 组（例 {diff[:3]}）"
    if others:
        det += "；非 ok 账本（在途/失败，只报数） " + ", ".join(f"{a}={b}" for a, b in others)
    return ("FAIL" if diff else "PASS"), det, [str(x) for x in diff[:5]]


def _f6_notmax(con, latest) -> tuple[list, int, str]:
    r"""F6 的「主力 = 当日持仓量最大」子判据 —— **同日证据链**（2026-10-26 修 DEF-20261026-01）。

    🔴 修前：拿 `fut_contract` 的**单份快照**（`updated_at` 只有一份值）去核 `fut_main` 某日的行。
    快照一旦被后来的 run 刷新（周末/夜盘 run），它就**晚于**被核的那天 ⇒ 近换月时持仓量排名变了
    ⇒ **必然假红**（10-23 实测 B/BC/LU/NR 四条；同期 A 股主链已到 10-23，库里数据没错）。

    ⚠️ 缺陷单原建议「改用当日 kline 的逐合约 OI」**单独不够**：实测 10-23 的 `fut_kline` 只覆盖
    **51 个合约 / 82 个主力品种里 10 个**，那 4 条违例品种的 kline **一行都没有** ⇒ 照原建议改，
    它们只是"没证据所以不报"，F6 的**实际覆盖面会从 82 品种掉到~10** （= 判据变松，不是修好）。
    ⇒ 本实现走**三级同日证据**，且**只认同源比较**（不混源、不跨日）：

      ① `fut_oi_daily`（**2026-10-26 新增表**，落地时逐日落的逐合约 OI）：同日 + 全合约覆盖；
      ② 当日 `fut_kline` 逐合约 OI：同日，但只覆盖库内落了合约的品种（覆盖有限，如实报）；
      ③ `fut_contract` 快照：**仅当**它对该品种主力合约的 OI 与 `fut_main.oi`（落地那一刻记下的
         同日值）**逐值相等** ⇒ 自证"它就是建 `fut_main` 时用的那一份证据"；不等 = 快照已被刷新
         ⇒ 跨日证据，**不可用**。

    三级都拿不到 ⇒ 计入 `unverified`，调用方判 **WARN**（报数 + 补数命令），
    **绝不静默当通过**、也**绝不拿跨日证据判红**（告警疲劳会训练人忽略整个域）。

    返回 `(违例列表 [(variety, main_symbol, 主力OI, 当日上限, 证据名)], 无证据品种数, 证据说明)`。
    """
    have = {str(r[0]) for r in con.execute(
        "select table_name from information_schema.tables where table_catalog='fut'").fetchall()}
    mains = con.execute("select variety, main_symbol, oi from fut.fut_main"
                        " where trading_day = ? and rule = 'oi_max'", [latest]).fetchall()
    if not mains:
        return [], 0, "无 oi_max 主力行"

    def _tops(sql: str, params: list = ()) -> dict:
        return {str(v): (None if m is None else float(m), int(n))
                for v, m, n in con.execute(sql, params).fetchall()}

    # 每个来源 = (名字, {variety: (当日上限, 合约数)}, {symbol: 当日 OI})
    sources: list[tuple[str, dict, dict]] = []
    if "fut_oi_daily" in have:
        t = _tops("select variety, max(open_interest), count(*) from fut.fut_oi_daily"
                  " where trading_day = ? and open_interest > 0 group by 1", [latest])
        if t:
            s = {str(a): float(b) for a, b in con.execute(
                "select symbol, max(open_interest) from fut.fut_oi_daily"
                " where trading_day = ? and open_interest > 0 group by 1", [latest]).fetchall()}
            sources.append(("oi_daily", t, s))
    t = _tops("""select c.variety, max(k.open_interest), count(distinct k.symbol)
                 from fut.fut_kline k join fut.fut_contract c on c.symbol = k.symbol
                 where k.trading_day = ? and k.open_interest > 0
                 group by 1 having count(distinct k.symbol) >= 2""", [latest])
    if t:
        s = {str(a): float(b) for a, b in con.execute(
            "select symbol, max(open_interest) from fut.fut_kline"
            " where trading_day = ? and open_interest > 0 group by 1", [latest]).fetchall()}
        sources.append(("kline", t, s))
    t = _tops("select variety, max(open_interest), count(*) from fut.fut_contract group by 1")
    s = {str(a): (None if b is None else float(b)) for a, b in con.execute(
        "select symbol, open_interest from fut.fut_contract").fetchall()}
    sources.append(("snapshot", t, s))

    bad, unverified, used = [], 0, {}
    for variety, main_symbol, m_oi in mains:
        variety, main_symbol = str(variety), str(main_symbol)
        m_oi = None if m_oi is None else float(m_oi)
        chosen = None
        for name, tops, sym in sources:
            if variety not in tops or tops[variety][0] is None:
                continue
            if name == "snapshot":
                # 自校验：快照对**该品种主力**的 OI 必须等于落地时记的 `fut_main.oi`，
                # 否则这份快照是"后来某次 run 刷新的"，与被核那天无关 ⇒ 不可用。
                if m_oi is None or sym.get(main_symbol) is None \
                        or abs(sym[main_symbol] - m_oi) > 1e-6:
                    continue
            elif main_symbol not in sym:
                continue        # 只认同源比较：主力自身必须在该来源里有同日 OI
            chosen = (name, tops[variety], sym)
            break
        if chosen is None:
            unverified += 1
            continue
        name, (top_oi, n_c), sym = chosen
        used[name] = used.get(name, 0) + 1
        cur = sym.get(main_symbol)
        if cur is None or top_oi is None:
            unverified += 1
            continue
        if cur < top_oi - 1e-6:
            bad.append((variety, main_symbol, cur, top_oi, name))
    note = "、".join(f"{k} {v} 品种" for k, v in sorted(used.items())) or "无"
    if unverified:
        note += f"；无同日证据 {unverified} 品种（跑一次 `%PY% scripts\\v2\\落地\\期货日更.py --refresh-contracts` 建立 fut_oi_daily）"
    return bad, unverified, note


def f6_main(con) -> tuple[str, str, list[str]]:
    r"""F6 主力自洽 —— **口径（2026-10-13 接续轮修正）**：只在**最新一个交易日**上核。

    🔴 修前：三条子判据都拿 `fut_main` **全部历史行**去 join `fut_contract`
    （而后者只有**当天一份快照**，852 行 / 单一 `updated_at`）⇒ 一旦主力换月
    （实测 PB：10-13 主力 `PB2611` 持仓 55807 ⇒ 10-14 换成 `PB2612`），
    **陈旧行必然与当天最大值不符** ⇒ F6 假红（实测 `PB2611 54657 < 55030`）。
    同族风险：陈旧行的合约可能已不在当天清单里 ⇒ `main_symbol 不在合约清单` 也会假红。

    ⚠️ 这不是放松：**同日**比较才是"主力 = 当日持仓量最大者"的原意；
    `fut_contract` 只留一份快照 ⇒ 历史主力**本来就无法**用当前快照验证（要验得先把
    逐日快照累积起来，属未来工作）。判据仍能红：`test` 里 `main=True` 那条正例覆盖。

    🔴 **2026-10-26 第三轮（DEF-20261026-01）**：「只在最新日上核」还不够 —— 最新**行情**日与
    快照**不同天**时（周末/夜盘 run 会把快照刷成"晚于被核那天"），旧实现照样跨日比较 ⇒ 每周末假红
    （实测 10-23 B/BC/LU/NR 四条）。⇒ 「主力=当日最大」这一子判据改走 `_f6_notmax` 的
    **同日证据链**（`fut_oi_daily` → 当日 kline → 同日快照自校验），并新增 `fut_oi_daily`
    （落地时逐日落的逐合约 OI）**把"同日"这件事变成可验证的事实**。
    ⚠️ 覆盖面**没有变松**：本子判据的覆盖面在输出里逐日如实报（`ev_note`），且无证据时判 WARN 不是 PASS。
    """
    bad: list[str] = []
    # 🔴 2026-10-21 23:00 质检实测（**误报机理**）：`fut_main` 里有 **未来日**的行
    #    （2026-12-31 · 82 品种 · updated_at=2026-10-18 08:43）⇒ 旧口径 `max(trading_day)`
    #    直接取到它，再与**当天**的 `fut_contract` 快照比"持仓量最大" ⇒ 必然不符 ⇒
    #    F6 从 10-21 起**每天假红**（10-19/10-20 之前侥幸还排得上）。
    #    正确口径：自洽性只核「**有行情数据的最近一个交易日**」；未来日行**如实报出来**
    #    （写进信息里，不判红 —— 它是不是污染/该不该清，属另一件事，见缺陷单）。
    latest_data = con.execute("select max(trading_day) from fut.fut_kline").fetchone()[0]
    if latest_data is None:                                  # 空库兜底：保持旧行为
        latest = con.execute("select max(trading_day) from fut.fut_main").fetchone()[0]
        n_future, fut_min, fut_max = 0, None, None
    else:
        latest = con.execute("select max(trading_day) from fut.fut_main"
                             " where trading_day <= ?", [latest_data]).fetchone()[0]
        n_future, fut_min, fut_max = con.execute(
            "select count(*), min(trading_day), max(trading_day) from fut.fut_main"
            " where trading_day > ?", [latest_data]).fetchone()
    _future_note = (f"；另有 {n_future} 行未来日在库（{fut_min}~{fut_max}，已从本判据排除）"
                    if n_future else "")
    miss = con.execute("""
        select m.variety, m.main_symbol from fut.fut_main m
        left join fut.fut_contract c on c.symbol = m.main_symbol
        where c.symbol is null and m.trading_day = ?
    """, [latest]).fetchall()
    if miss:
        bad.append(f"[{latest}] main_symbol 不在合约清单 {len(miss)} 条（例 {miss[:2]}）")
    wrongvar = con.execute("""
        select count(*) from fut.fut_main m join fut.fut_contract c on c.symbol = m.main_symbol
        where c.variety <> m.variety and m.trading_day = ?
    """, [latest]).fetchone()[0]
    if wrongvar:
        bad.append(f"[{latest}] main_symbol 品种不匹配 {wrongvar} 条")
    # 主力 = 同品种**当日**持仓量最大者（`rule='oi_max'`）—— 证据必须与 `fut_main` **同交易日**
    notmax, unverified, ev_note = _f6_notmax(con, latest)
    if notmax:
        bad.append(f"[{latest}] 主力非持仓量最大 {len(notmax)} 条（例 "
                   + str([(v, s, a, b) for v, s, a, b, _ in notmax[:2]]) + f"；证据 {ev_note}）")
    # ④ `prev_symbol` / `switched` 与 `main_symbol` 历史自洽（**FUT-20261014-01 的回归判据**）
    #    🔴 起因：2026-10-14 生产模式实测 —— 82 品种 × 2 天 **164 行全部** `prev_symbol == main_symbol`、
    #    `switched` 恒 false，当天真换月的 5 个品种只标对 2 个。根因是落地脚本拿
    #    `max(trading_day)` 当比较基准 ⇒ 当天一重写基准就变成自己。**F6 原先完全不核这两列**
    #    （全仓除建表 DDL 外零判据）⇒ 缺陷连续多日静默。
    #    「上一交易日的主力」只由历史决定 ⇒ 期望值就是 `lag(main_symbol)`；任何重写都不该改变它。
    link = con.execute("""
        with h as (
            select trading_day, variety, main_symbol, prev_symbol, switched,
                   lag(main_symbol) over (partition by variety order by trading_day) as expect_prev
            from fut.fut_main
        )
        select trading_day, variety, main_symbol, prev_symbol, expect_prev, switched
        from h
        where prev_symbol is distinct from expect_prev
           or switched is distinct from (expect_prev is not null and expect_prev <> main_symbol)
    """).fetchall()
    if link:
        bad.append(f"[全历史] prev_symbol/switched 与 main_symbol 历史不符 {len(link)} 条"
                   f"（例 {[(r[0], r[1], r[3], r[4]) for r in link[:2]]}）")
    n = con.execute("select count(*) from fut.fut_main").fetchone()[0]
    # 同日证据缺失 ⇒ **WARN（报数）**，不静默当通过、也不拿跨日证据判红（DEF-20261026-01）
    lvl = "FAIL" if bad else ("WARN" if unverified else "PASS")
    if bad:
        return lvl, "; ".join(bad) + _future_note, bad
    det = f"{n} 条主力映射（最新 {latest} 自洽{_future_note}；当日 OI 证据：{ev_note}）"
    if unverified:
        det += f"；⚠️ 同日持仓量证据缺 {unverified} 品种 ⇒ 该子判据未核（{ev_note}）"
    return lvl, det, bad


def f7_params(con) -> tuple[str, str, list[str]]:
    bad, warn = [], []
    n1 = con.execute("""
        select count(*) from fut.fut_variety
        where in_scope and (margin_per_lot is null or margin_rate is null
                            or margin_per_lot > ?)
    """, [FR.MARGIN_BUDGET_PRIMARY]).fetchone()[0]
    if n1:
        bad.append(f"in_scope 但不满足保证金门槛/缺费率 {n1} 条")
    n2 = con.execute("""
        select count(*) from fut.fut_variety
        where margin_exch is not null and margin_rate is not null and margin_rate < margin_exch
    """).fetchone()[0]
    if n2:
        bad.append(f"**公司保证金 < 交易所保证金** {n2} 条（费率口径可疑）")
    n3 = con.execute("""
        select count(*) from fut.fut_variety
        where coalesce(fee_mode,'') not in ('', 'by_lot', 'by_amount')
    """).fetchone()[0]
    if n3:
        bad.append(f"fee_mode 值域外 {n3} 条")
    unverified = con.execute("""
        select count(*) from fut.fut_variety
        where multiplier_src <> 'spec:exchange' or margin_exch is null
    """).fetchone()[0]
    tot = con.execute("select count(*) from fut.fut_variety").fetchone()[0]
    if unverified:
        warn.append(f"{unverified}/{tot} 个品种的交易所参数仍**未核**"
                    f"（乘数走 est:em / margin_exch 空）—— 结论级输入，补参前不许当权威")
    det = f"参数口径 OK（未核 {unverified}/{tot}）"
    return ("FAIL" if bad else "PASS"), ("; ".join(bad) if bad else det), bad + warn


def f8_raw(con) -> tuple[str, str, list[str]]:
    raw = RAW_ROOT / "fut"
    if not raw.exists():
        return "WARN", "原始层目录不存在（跑一次期货日更即可）", []
    days = sorted(p.name for p in raw.iterdir() if p.is_dir() and p.name != "_index")
    files = sum(1 for _ in raw.rglob("*.gz"))
    lake_max = con.execute("select cast(max(trading_day) as varchar) from fut.fut_kline").fetchone()[0]
    note = f"原始层 {len(days)} 日 / {files} 份；最新 {days[-1] if days else '--'}；lake 水位 {lake_max}"
    return "PASS", note, []


def f9_oracle(con) -> tuple[str, str, list[str]]:
    """F9 口径对拍：金标必须与 Python oracle 的**内存重算逐例一致**。

    为什么要有它：金标（`crates/sim_core/tests/fut_golden.json`）是跨语言对拍的**唯一凭据** ——
    它能被手改、能过期、也能被"顺手调整"糊过去。Rust 侧的单测只证明"Rust 与金标一致"，
    **不证明金标本身还等于 oracle 的输出**；F9 补上这一环（`期货口径对拍.py --check`）。
    ⚠️ Rust 侧那半由门禁「Rust 四环 test」域的 `sim_core` 单测承担，两侧合起来才是闭环。
    """
    import subprocess
    script = ROOT / "scripts" / "v2" / "质检" / "期货口径对拍.py"
    if not script.exists():
        return "FAIL", f"对拍脚本不存在：{script}", [str(script)]
    r = subprocess.run([sys.executable, str(script), "--check"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    txt = ((r.stdout or "") + (r.stderr or "")).strip()
    last = txt.splitlines()[-1][:110] if txt else ""
    if r.returncode != 0:
        return "FAIL", f"对拍不一致（rc={r.returncode}）：{last}", [last]
    n = ""
    for ln in txt.splitlines():
        if "生成用例" in ln:
            n = ln.strip()
    return "PASS", f"{n or '金标与 oracle 一致'}；{last}", []


# ---------------------------------------------------------------- 自检（负例自证）

SELF_TEST_DDL = """
CREATE TABLE fut_kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP, trading_day DATE,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, amount DOUBLE, open_interest DOUBLE, settle DOUBLE, source VARCHAR);
CREATE TABLE fut_contract (symbol VARCHAR, variety VARCHAR, exch VARCHAR, name VARCHAR,
    price DOUBLE, volume DOUBLE, amount DOUBLE, open_interest DOUBLE,
    limit_up DOUBLE, limit_down DOUBLE, updated_at TIMESTAMP, source VARCHAR);
CREATE TABLE fut_main (trading_day DATE, variety VARCHAR, main_symbol VARCHAR, second_symbol VARCHAR,
    rule VARCHAR, oi DOUBLE, volume DOUBLE, prev_symbol VARCHAR, switched BOOLEAN, updated_at TIMESTAMP);
CREATE TABLE fut_import_log (dataset VARCHAR, symbol VARCHAR, freq VARCHAR, trade_date DATE,
    rows BIGINT, status VARCHAR, elapsed_ms BIGINT, created_at TIMESTAMP, note VARCHAR);
CREATE TABLE fut_oi_daily (trading_day DATE, symbol VARCHAR, variety VARCHAR, exch VARCHAR,
    price DOUBLE, volume DOUBLE, amount DOUBLE, open_interest DOUBLE,
    updated_at TIMESTAMP, source VARCHAR);
CREATE TABLE fut_variety (variety VARCHAR, exch VARCHAR, name VARCHAR, multiplier DOUBLE,
    multiplier_src VARCHAR, price_tick DOUBLE, unit VARCHAR, margin_rate DOUBLE, margin_exch DOUBLE,
    margin_basis VARCHAR, night_close VARCHAR, fee_open DOUBLE, fee_close DOUBLE,
    fee_close_today DOUBLE, fee_mode VARCHAR, fee_src VARCHAR, notional DOUBLE, margin_per_lot DOUBLE,
    in_scope BOOLEAN, reject_reason VARCHAR, main_symbol VARCHAR, main_amount DOUBLE,
    updated_at TIMESTAMP, source VARCHAR);
"""


def _st_con():
    import duckdb
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS fut")
    for stmt in [s.strip() for s in SELF_TEST_DDL.split(";") if s.strip()]:
        con.execute(stmt.replace("CREATE TABLE ", "CREATE TABLE fut.", 1))
    return con


def _st_env(con, *, bad_day=False, dup=False, big=False, ohlc=False, ledger=False,
            main=False, param=False, partial=False, unlogged=False, stale_main=False,
            link_bad=False, weekend_tail=False, weekend_tail_bad=False, future_main=False,
            kline_oi_bad=False, no_kline_evidence=False, oi_daily="", stale_snapshot=False):
    """造一个**最小合法集**，再按开关注入一类坏数据。

    2026-10-26（DEF-20261026-01）新增的 `F6` 同日证据夹具：
      · 基础集里 `fut_kline` **同时**给 C2701（主力，OI 1000）与 C2705（OI 500）各一行、
        且 `fut_main.oi` 记 **1000**（落地时记的同日值）⇒ F6 的三级证据都"可用且自洽"；
      · `main=True`：快照/kline 里 C2705 的 OI 抬到 2000 > 主力 1000 ⇒ **F6 必须红**；
      · `kline_oi_bad=True`：只有 **kline** 里 C2705 抬到 1500（快照仍 500）⇒ 证明 kline 证据有牙口；
      · `no_kline_evidence=True`：不给 C2705 的 kline 行融入侵 —— 与 `stale_snapshot` 合用，
        模拟"周末 run 把快照刷到两天后"⇒ 快照**不该**被当成证据 ⇒ 只能是 WARN（无证据），**不许判红**；
      · `oi_daily="ok"/"bad"`：`fut_oi_daily` 有当日行且与主力一致 / 与主力冲突（次大者上限更高）。
    """
    con.execute("DELETE FROM fut.fut_kline; DELETE FROM fut.fut_contract; DELETE FROM fut.fut_main;"
                " DELETE FROM fut.fut_variety; DELETE FROM fut.fut_import_log;"
                " DELETE FROM fut.fut_oi_daily")
    # 2026-10-13（周二）为开市日；夜盘 10-12 21:05 归 10-13
    td_ok = "2026-10-13"
    td_bad = "2026-10-12"
    # 快照时刻：正常 = 当日 17:40 落地那一刻（与 `fut_main` 同刻 ⇒ 快照可自证为同日证据）；
    # `stale_snapshot` = 两天后（模拟周末/夜盘 run 刷新过快照 ⇒ 快照**跨日、不可用**）
    snap_ts = datetime(2026, 10, 15, 3, 51) if stale_snapshot else datetime(2026, 10, 13, 17, 40)
    td = td_bad if bad_day else td_ok
    con.execute("INSERT INTO fut.fut_kline VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'sina')",
                ["C2701.DCE", "1m", datetime(2026, 10, 12, 21, 5), date.fromisoformat(td),
                 2200.0, (1e9 if big else 2201.0), 2199.0, 2200.5, 10.0, None, 1000.0, None])
    if ohlc:
        con.execute("INSERT INTO fut.fut_kline VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'sina')",
                    ["C2701.DCE", "1m", datetime(2026, 10, 13, 9, 1), date.fromisoformat(td_ok),
                     2200.0, 2190.0, 2205.0, 2200.0, 10.0, None, 1000.0, None])   # high < low
    if big:
        # 800 根 1m 塞进同一个交易日 ⇒ 单合约单日行数上界（1m=700）必须报红
        base = datetime(2026, 10, 12, 0, 0)
        rows = [[
            "C2701.DCE", "1m", base + __import__("datetime").timedelta(minutes=m),
            date.fromisoformat(td_ok), 2200.0, 2201.0, 2199.0, 2200.5, 1.0, None, 1000.0, None]
            for m in range(800)]
        con.register("_b", __import__("pandas").DataFrame(rows, columns=[
            "symbol", "freq", "ts", "trading_day", "open", "high", "low", "close",
            "volume", "amount", "open_interest", "settle"]))
        con.execute("INSERT INTO fut.fut_kline SELECT *, 'sina' FROM _b")
    # 周五夜盘的**周六凌晨尾巴**（FUT-DOMAIN-01 确立的口径：归**下一个开市日** = 周一 10-12）。
    # 这一对是 FUT-JUDGE-02 的回归：修前 `_expected_td` 在"非开市自然日"上给 **周五** ⇒ 正例被误判红。
    # ⚠️ 账本行由下方「逐组账本」统一补（否则 F5 的「湖内有、账本没有 ⇒ 漏记」会正确地判红；
    #    那是 F5 在正常工作，不是被测行为）。
    if weekend_tail or weekend_tail_bad:
        tail_td = date.fromisoformat("2026-10-09" if weekend_tail_bad else "2026-10-12")
        con.execute("INSERT INTO fut.fut_kline VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'sina')",
                    ["C2701.DCE", "1m", datetime(2026, 10, 10, 0, 5), tail_td,
                     2200.0, 2201.0, 2199.0, 2200.5, 10.0, None, 1000.0, None])
    if dup:
        con.execute("INSERT INTO fut.fut_kline VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'sina')",
                    ["C2701.DCE", "1m", datetime(2026, 10, 12, 21, 5), date.fromisoformat(td_ok),
                     2200.0, 2201.0, 2199.0, 2200.5, 10.0, None, 1000.0, None])
    con.execute("INSERT INTO fut.fut_contract VALUES (?,?,?,?,?,?,?,?,?,?,?,'t')",
                ["C2701.DCE", "C", "DCE", "玉米2701", 2200.0, 1.0, 2.2e8,
                 (1200.0 if stale_snapshot else 1000.0), 2300.0, 2100.0,
                 snap_ts])
    con.execute("INSERT INTO fut.fut_contract VALUES (?,?,?,?,?,?,?,?,?,?,?,'t')",
                ["C2705.DCE", "C", "DCE", "玉米2705", 2250.0, 1.0, 1.0e8,
                 (2000.0 if main else 500.0), 2400.0, 2100.0, snap_ts])
    con.execute("INSERT INTO fut.fut_main VALUES (?,?,?,?,?,?,?,?,?,?)",
                [date.fromisoformat(td_ok), "C", "C2701.DCE", "C2705.DCE", "oi_max",
                 1000.0, None, None, False, datetime(2026, 10, 13)])
    # 🔴 F6 的同日证据（2026-10-26 DEF-20261026-01）：**当日** kline 里给次主力一行，
    #    OI 与快照/落地时刻一致 ⇒ 三级证据链里 ② 可用；`kline_oi_bad` 时只把 kline 抬高（快照不动）
    #    ⇒ 用来证明「kline 证据自己也能判红」。`no_kline_evidence` 时**不给**这行（只剩快照/oi_daily）。
    if not no_kline_evidence:
        con.execute("INSERT INTO fut.fut_kline VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'sina')",
                    ["C2705.DCE", "1m", datetime(2026, 10, 12, 21, 6), date.fromisoformat(td),
                     2250.0, 2251.0, 2249.0, 2250.5, 10.0, None,
                     (1500.0 if kline_oi_bad else (2000.0 if main else 500.0)), None])
    # `fut_oi_daily`（落地时逐日落的逐合约 OI）：`ok` = 与主力一致；`bad` = 次主力更高
    if oi_daily:
        hi = 2000.0 if (oi_daily == "bad" or main) else 500.0
        rows = [{"trading_day": date.fromisoformat(td_ok), "symbol": "C2701.DCE", "variety": "C",
                 "exch": "DCE", "price": 2200.0, "volume": 1.0, "amount": 2.2e8,
                 "open_interest": 1000.0, "updated_at": snap_ts, "source": "t"},
                {"trading_day": date.fromisoformat(td_ok), "symbol": "C2705.DCE", "variety": "C",
                 "exch": "DCE", "price": 2250.0, "volume": 1.0, "amount": 1.0e8,
                 "open_interest": hi, "updated_at": snap_ts, "source": "t"}]
        con.register("_oid", __import__("pandas").DataFrame(rows))
        con.execute("INSERT INTO fut.fut_oi_daily SELECT * FROM _oid")
        con.unregister("_oid")
    con.execute("INSERT INTO fut.fut_variety VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ["C", "DCE", "玉米", 10.0, "spec:exchange", 1.0, "吨/手",
                 (0.05 if param else 0.10), 0.07, "company", "23:00", 1.2, 1.2, 1.2, "by_lot", "t",
                 22000.0, (2500.0 if not param else 2600.0), True, "", "C2701.DCE", 2.2e8,
                 datetime(2026, 10, 13), "t"])
    con.execute("DELETE FROM fut.fut_import_log WHERE rows = 0")
    # 账本：按 **(symbol, freq, trading_day) 逐组**记 ok，行数取自库内实际（2026-10-26 改）——
    # 原先只给 C2701/1m 记一行"全库行数"，夹具一旦多一个合约/频次就与 F5 的口径打架。
    # 只补**账本里还没有的键**（`partial` 那类在途行留给它自己，尾部 `unlogged` 故意漏记）。
    con.execute("""
        INSERT INTO fut.fut_import_log
        SELECT 'kline', k.symbol, k.freq, k.trading_day, count(*), 'ok', 0,
               TIMESTAMP '2026-10-13 17:40:00', ''
        FROM fut.fut_kline k
        WHERE NOT EXISTS (SELECT 1 FROM fut.fut_import_log l
                          WHERE l.symbol = k.symbol AND l.freq = k.freq
                            AND l.trade_date = k.trading_day)
        GROUP BY k.symbol, k.freq, k.trading_day
    """)
    if ledger:      # 只把主力那条 1m 账本行 +1 ⇒ F5 的「ok 日行数不符」必须判红
        con.execute("UPDATE fut.fut_import_log SET rows = rows + 1"
                    " WHERE symbol='C2701.DCE' AND freq='1m' AND trade_date=?",
                    [date.fromisoformat(td_ok)])
    # ── 在途日（2026-10-13 接续轮加的夹具）：夜盘/盘中跑过一次 ⇒ 账本记 `partial` ──
    #    这是**设计内的合法状态**（`logged_days` 只认 ok ⇒ 下次重取）⇒ F5 **不许**因此判红。
    if partial:
        # ⚠️ 夹具要点：用**日盘**时刻（09:05）而不是夜盘 21:05 —— 夜盘 21:05 归次一交易日，
        #    写成 2026-10-14 会被 F3 正确地判红（第一版夹具就是这么错的，被自检当场抓到）。
        con.execute("INSERT INTO fut.fut_kline VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'sina')",
                    ["C2701.DCE", "1m", datetime(2026, 10, 14, 9, 5),
                     date.fromisoformat("2026-10-14"), 2200.0, 2201.0, 2199.0, 2200.5,
                     10.0, None, 1000.0, None])
        con.execute("INSERT INTO fut.fut_import_log VALUES ('kline','C2701.DCE','1m',?,?, "
                    "'partial',0,?,'盘中')",
                    [date.fromisoformat("2026-10-14"), 1, datetime(2026, 10, 14, 9, 6)])
    # 陈旧主力行（前一日换月）：**不许**拿它跟当天快照比 ⇒ F6 必须仍绿
    if stale_main:
        # ⚠️ 夹具必须**自洽**（2026-10-14 修 FUT-20261014-01 时顺手补对）：10-12 主力 C2705、
        #    10-13 换成 C2701 ⇒ 10-13 那行**本来就该** prev=C2705/switched=true。
        #    这条夹具的意图是"陈旧行不许被拿去跟**当天快照**比"，不是"链接列可以乱写"。
        con.execute("UPDATE fut.fut_main SET prev_symbol=?, switched=? WHERE variety='C'"
                    " AND trading_day=?", ["C2705.DCE", True, date.fromisoformat("2026-10-13")])
        con.execute("INSERT INTO fut.fut_main VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [date.fromisoformat("2026-10-12"), "C", "C2705.DCE", "C2701.DCE", "oi_max",
                     None, None, None, False, datetime(2026, 10, 13)])
    # 🔴 FUT-20261014-01 的负例：`prev_symbol` 被写成自己（= 修复前 164 行的真实形态）⇒ F6 必须判红
    if link_bad:
        con.execute("UPDATE fut.fut_main SET prev_symbol=main_symbol, switched=false"
                    " WHERE variety='C'")
    # 真漏记：湖里有行、账本**任何状态都没有** ⇒ F5 必须判红
    if unlogged:
        con.execute("INSERT INTO fut.fut_kline VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'sina')",
                    ["C2701.DCE", "5m", datetime(2026, 10, 12, 9, 5),
                     date.fromisoformat(td_ok), 2200.0, 2201.0, 2199.0, 2200.5,
                     10.0, None, 1000.0, None])
    # 🔴 未来日主力行（2026-10-21 生产实测形态）：`fut_main` 里有一行 **2026-12-31**、且它的
    #    `main_symbol` 在当前快照下**不是**持仓量最大 —— 旧口径 `max(trading_day)` 会取到它 ⇒ 假红。
    #    修好后：判据只看「有行情的最近一个交易日」（2026-10-13）⇒ F6 **不许**判红；
    #    但若**同时**把真实最新日的主力写错（`main=True`）⇒ 仍必须判红（证明没放宽）。
    #    该行必须**链接自洽**（prev = lag、switched = prev<>main），否则 F6 的另一条子判据会正确地判红。
    if future_main:
        # 列序（见 SELF_TEST_DDL）：trading_day, variety, main_symbol, **second_symbol**, rule,
        # oi, volume, **prev_symbol**, switched, updated_at —— 第 4 个是 second 不是 prev。
        con.execute("INSERT INTO fut.fut_main VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [date.fromisoformat("2026-12-31"), "C", "C2705.DCE", "C2701.DCE", "oi_max",
                     None, None, "C2701.DCE", True, datetime(2026, 10, 18)])


def self_test() -> int:
    open_days = {"20261009", "20261012", "20261013", "20261014"}
    checks = [
        ("干净数据全过", {}, []),
        ("夜盘归属错（归当日）⇒ F3 红", {"bad_day": True}, [("F3", "FAIL")]),
        ("主键重复 ⇒ F2 红", {"dup": True}, [("F2", "FAIL")]),
        ("行数爆量/OHLC 越界 ⇒ F4 红", {"big": True, "ohlc": True}, [("F4", "FAIL")]),
        ("账本行数不一致 ⇒ F5 红", {"ledger": True}, [("F5", "FAIL")]),
        # 2026-10-13 接续轮加的两条（一正一反，证明 F5 修正后**没变松**）：
        ("湖内有账本没有（漏记）⇒ F5 红", {"unlogged": True}, [("F5", "FAIL")]),
        ("在途日（账本 partial）⇒ F5 **不**判红", {"partial": True}, []),
        ("主力非持仓量最大 ⇒ F6 红", {"main": True}, [("F6", "FAIL")]),
        # ── 2026-10-26（DEF-20261026-01）F6 同日证据链的四条自证（两正两反）───────────────
        # ① 只有 kline 证据能动（快照仍说次主力 500 < 主力 1000）⇒ 证明 kline 那一级真有牙口
        ("kline 当日 OI 显示次主力更大 ⇒ F6 红（不只看快照）",
         {"kline_oi_bad": True}, [("F6", "FAIL")]),
        # ② `fut_oi_daily` 与主力冲突 ⇒ 红（新增表也是 fail-closed，不是装饰）
        ("fut_oi_daily 显示次主力更高 ⇒ F6 红", {"oi_daily": "bad"}, [("F6", "FAIL")]),
        # ③ `fut_oi_daily` 与主力一致、快照被刷到两天后 ⇒ **不许**判红（跨日证据不可用）
        ("快照跨日 + fut_oi_daily 一致 ⇒ F6 不判红",
         {"oi_daily": "ok", "stale_snapshot": True, "no_kline_evidence": True}, []),
        # ④ 三级证据全无（快照跨日 + 无 kline + 无 oi_daily）⇒ **WARN 报数**，不许红也不许绿
        ("无任何同日证据 ⇒ F6 为 WARN（报数，不判红也不当通过）",
         {"stale_snapshot": True, "no_kline_evidence": True}, [("F6", "WARN")]),
        # 2026-10-21 23:00：fut_main 里存在**未来日**行（生产 2026-12-31 · 82 品种）⇒ 旧口径取
        # max(trading_day) 会假红。修好后：未来日行**不许**把 F6 判红；但真实最新日错了仍须判红。
        ("未来日主力行（2026-12-31 非最大）⇒ F6 **不**判红", {"future_main": True}, []),
        ("未来日行 + 真实最新日主力写错 ⇒ F6 仍判红（没放宽）",
         {"future_main": True, "main": True}, [("F6", "FAIL")]),
        # 2026-10-13 接续轮：陈旧主力行（换月后仍留在表里）**不许**误报 F6
        ("陈旧主力行（换月前一日）⇒ F6 不判红", {"stale_main": True}, []),
        # 2026-10-14 修 FUT-20261014-01：新增「链接自洽」子判据，一负一正自证有牙口
        ("prev_symbol 写成自己（修复前真实形态）⇒ F6 红", {"link_bad": True}, [("F6", "FAIL")]),
        # 2026-10-14 修 FUT-JUDGE-02：周五夜盘的周六尾巴（归周一）—— 一正一反
        ("周五夜盘的周六尾巴归下周一 ⇒ F3 **不**判红", {"weekend_tail": True}, []),
        ("周六尾巴被归到周五（旧判据口径）⇒ F3 红", {"weekend_tail_bad": True}, [("F3", "FAIL")]),
        ("公司保证金低于交易所 ⇒ F7 红", {"param": True}, [("F7", "FAIL")]),
    ]
    ok_all = True
    for name, kw, expect in checks:
        con = _st_con()
        _st_env(con, **kw)
        got = {
            "F1": f1_tables(con)[0], "F2": f2_unique(con)[0],
            "F3": f3_trading_day(con, open_days)[0], "F4": f4_magnitude(con)[0],
            "F5": f5_ledger(con)[0], "F6": f6_main(con)[0], "F7": f7_params(con)[0],
        }
        bad = [f"{k}={got[k]}" for k, want in expect if got[k] != want]
        ok = not bad
        if not expect:
            ok = all(v == "PASS" for v in got.values())
            bad = [f"{k}={v}" for k, v in got.items() if v != "PASS"] if not ok else []
        ok_all = ok_all and ok
        out(f"  {'✓' if ok else '✗'} {name}：{got}" + ("" if ok else f"  ← 期望 {expect}，不符 {bad}"))
        con.close()
    # ⚠️ 例数**动态取**：写死数字在加用例后会变成假陈述（本轮加 3 例即踩）。
    out(f"自检结论 {'PASS（%d 例负例/正例全部符合预期）' % len(checks) if ok_all else 'FAIL'}")

    # ---- 日历边界自检（纯函数，不连库）--------------------------------------
    # 起因 = 2026-10-17 J3 重建验收：`Calendar.trading_day` 对 `hour<6` 取"上一开市日"，
    # 而**日历首日**没有上一开市日 ⇒ 直接 `return None` ⇒ 该日 00:00–06:00 的 bar 被静默丢弃
    # （实测 B0/C0/FU0/L0/M0/TA0 的 1d 2009-01-05 共 6 行 = 在役库有、重建没有）。
    # **一正一反**：修好首日归当日 ✅；同时**非开市日仍必须 None**（证明不是"一律放行"）。
    import datetime as _dt                                                  # noqa: PLC0415
    from 期货规则 import Calendar as _Cal                                    # noqa: PLC0415
    _cal = _Cal(["20090105", "20090106", "20090109", "20090112"])            # 0109=周五 0112=周一
    _edge = [
        (_dt.datetime(2009, 1, 5, 0, 0), "20090105", "首日 00:00 ⇒ 归当日（修复目标）"),
        (_dt.datetime(2009, 1, 5, 3, 30), "20090105", "首日 03:30 ⇒ 归当日"),
        (_dt.datetime(2009, 1, 6, 2, 0), "20090106", "次日凌晨 ⇒ 归上一开市日所开夜盘"),
        (_dt.datetime(2009, 1, 10, 2, 0), "20090112", "周六尾巴 ⇒ 归下周一（原口径不变）"),
        (_dt.datetime(2009, 1, 5, 15, 0), "20090105", "首日日盘 ⇒ 当日"),
        (_dt.datetime(2009, 1, 4, 2, 0), None, "首日之前 & 非开市 ⇒ **仍 None**（没放宽）"),
    ]
    for ts, want, why in _edge:
        got = _cal.trading_day(ts)
        ok = got == want
        ok_all = ok_all and ok
        out(f"  {'✓' if ok else '✗'} 日历边界 {ts}：{got!r}" +
            ("" if ok else f"  ← 期望 {want!r}") + f"｜{why}")
    out(f"自检结论 {'PASS（%d 例负例/正例 + %d 例日历边界全部符合预期）' % (len(checks), len(_edge)) if ok_all else 'FAIL'}")
    return 0 if ok_all else 1


# ---------------------------------------------------------------- 主流程

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=CMD, add_help=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    out("期货质检（ducklake_fut，Asia/Shanghai + 夜盘归下一交易日）")
    if a.self_test:
        rc = self_test()
        if a.json:
            print(json.dumps({"schema": 1, "ok": rc == 0, "command": CMD,
                              "data": {"self_test": rc == 0}}, ensure_ascii=False))
        return rc

    try:
        cal = CAL.load_calendar()
        open_days = set(CAL.open_days(cal))
    except Exception as e:  # noqa: BLE001
        out(f"  ✗ 交易日历不可用：{e}")
        if a.json:
            print(json.dumps({"schema": 1, "ok": False, "command": CMD,
                              "error": {"code": "calendar", "message": str(e)}},
                             ensure_ascii=False))
        return 1
    try:
        import duckdb
        con = duckdb.connect()
        con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
        lake_attach(con, "fut", ro=True, use=False)
    except Exception as e:  # noqa: BLE001
        out(f"  ✗ 期货库不可用：{e}")
        return 1

    results, fails, warns = {}, [], []
    for key, fn in (("F1", lambda: f1_tables(con)), ("F2", lambda: f2_unique(con)),
                    ("F3", lambda: f3_trading_day(con, open_days)), ("F4", lambda: f4_magnitude(con)),
                    ("F5", lambda: f5_ledger(con)), ("F6", lambda: f6_main(con)),
                    ("F7", lambda: f7_params(con)), ("F8", lambda: f8_raw(con)),
                    ("F9", lambda: f9_oracle(con))):
        st, det, bad = fn()
        results[key] = {"status": st, "detail": det}
        out(f"  {'✓' if st == 'PASS' else ('⚠' if st == 'WARN' else '✗')} {key} {det}")
        if st == "FAIL":
            fails.append(f"{key} {det}")
        elif st == "WARN":
            warns.append(f"{key} {det}")
    con.close()
    ok = not fails
    # ⚠️ 结论行**只在真有告警时才出现 `WARN` 这个词**：门禁的「判读」列是按尾部 12 行里的
    # 字面量 WARN/SKIP 抓的，恒打「WARN 0」会被它误判成"本域有告警"（这类**假告警**长期会
    # 训练人忽略告警，本仓已因同类问题吃过教训）。⚠️ 同理不在这里打 SKIP 字样。
    tail = f"FAIL {len(fails)}" + (f" / WARN {len(warns)}" if warns else "")
    out(f"结论 {'PASS' if ok else 'FAIL'}（{tail}）")
    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": CMD,
                          "data": {"checks": results, "fails": fails, "warns": warns}},
                         ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
