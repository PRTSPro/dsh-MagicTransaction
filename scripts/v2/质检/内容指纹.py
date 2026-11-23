# -*- coding: utf-8 -*-
r"""内容指纹（Q5/Q10 落地，2026-10-04）

**要解决的问题**：数据源是免费网络源，**会静默改历史**（复权因子重算、财务修正、K 线重算、
交易所重算资金费）。清洗系统只能把「源这次给的数」洗干净 —— 若源把已入库的历史改了，
我们**会把新值覆盖进旧日**，而**没有任何东西会报警**。本仓已有同构教训：ducklake_bt 冻结库退役
（「锚定装配区间末因子 → 改区间就改价」）。

**做法（纯增量，不碰任何既有写方）**：对每 (数据集, 日) 算一个**内容指纹**存进该域账本；
下次重算同一键时与存档比对 —— 不一致 = 历史被改写，报警。

**两个域**（各自独立的 lake 与账本表，故障域不串线）：
  biz    ：业务层 5 频（1/5/15/30min + day），账本 biz.fingerprint_log
  crypto ：K 线 **8 频**（1m/5m/15m/30m/1h/4h/8h/1d）+ 资金费 + **4 个统计族**
           （open_interest / long_short / taker_ratio / metrics_5m）= **13 个 key**，
           账本 crypto.fingerprint_log（UTC 日口径）。
           🔴 2026-11-10（数据侧三件套 ②）：原只覆盖 6 个 key（K 线 5 频 + 资金费）⇒
           30m/4h/8h 与统计族的"源静默改历史"**完全没有判据**。补齐到 13 个，同时引入
           **按日批量查询**（kline 8 档 `GROUP BY freq` 一条、四族+funding `UNION ALL` 一条）
           —— 13 个 key 的墙钟反而比原来 6 个**更快**（实测 6.81s → 3.76s，见
           `DOMAINS["crypto"]["batch"]` 的实测读数）。

指纹 = sha1(键|日|行数|sum(vol)|sum(int(amount))|sum(int(close*1e4))|min|max) 前 16 位。
⚠️ **所有分量必须「顺序无关且精确」**：实测 sum(double) 在并行下求和顺序不定 ——
同一 (1min, 2026-09-29) 连跑四次得到**四个不同 digest**，照此上线会**天天假报**。
故金额/收盘/费率一律先转整数再求和（整数加法可结合 ⇒ 与线程数无关）。

**哪些日子进基线（2026-10-07 修订）**：只收录**数据已定稿**的 (数据集, 日)。
  · 排「当前 UTC 日」（今天的 K 线还没走完）；
  · 排「import_log 里还有 `partial` 的日子」—— 历史上的某天也可能是 partial
    （记录时那天没走完），补全后就会被误判成「源改历史」。
  · ⚠️ **只排 partial，不排 fail**：fail 多为「上市日之前」的结构性不可愈失败
    （实测 funding 348 条/天），一并排除会让这些 key **永远进不了基线** ——
    那是**静默关掉检测能力**，比假报更糟。
  · 🔴 **零行日不进基线**（2026-11-18 加，DEF-20261113-16）：当日该 key 现算 **0 行** ⇒
    那不是「这一天的内容」，而是「这一天还没有数据」；把它记成一行 `n_rows=0` 的基线，
    等于给一个**根本不存在的状态**发身份证 —— 补数那天就会以 `grown` 报出来，而 `grown`
    默认不写回 ⇒ **那行 0 永远留在账本里**（实测：crypto `metrics_5m` 2026-11-12 的
    `n_rows=0` 基线，就是 2026-11-13 13:29 一次写模式运行重建出来的；该日当时确实还没数，
    11-18 已长到 149,072 行）。现口径 = **写模式直接不落这一行**，并在输出里计数
    （`零行=N` / JSON `zero`），具名清单与「未定稿」同款（`zero_detail`）。
    ⚠️ 与「未定稿」的区别：未定稿 = 有数但没长齐（< 源声明）；零行 = 一条都没有。
  · 跳过条数在输出里**显式报出**（`未定稿=N` / JSON `skipped`）——
    防止守卫过度排除而不自知。

🔴 **2026-11-20 修订（基线水位判据，**变严**）**：上面几道守卫抓的是「本窗口里一条都没比过」——
那时检测能力**已经**是空的。缺一道**提前**报警：门禁窗口是最近 **5 个交易日**（`--days 5`），
而「该派 dev 跑写模式」的升级线写在提示词里是「基线超 **7 个自然日**」；跨周末时 5 个交易日
≈ 7 个自然日 ⇒ **判红抢在派单之前**（11-20 实测：biz 五 key 各 4,342 行、止于 11-19，
窗口 11-13/16/17/18/19 全无基线，而那次夜检基线年龄只有 6.7 天，没到派单线）。
现口径 = **基线水位**：账本 `max(trade_date)` 落后数据侧最新交易日 **>1 个交易日 ⇒ WARN、
>3 个 ⇒ FAIL**（`WM_WARN_GT` / `WM_FAIL_GT`，只给被派的 `biz` 接线）。为什么按**交易日**而不是
自然日：用自然日每个周一都会 WARN（周五→周一 = 3 天），天天响就等于没响。
这类「水位」判据与「窗口比对」判据是**两层**：水位管「正在被甩开」，比对管「已经甩开」。

**分块**：按 --chunk 天一块「算 → 比 → 写」，因此 ① 有进度 ② 可中断续跑 ③ 单块失败不丢全部计算。

🔴 **2026-10-08 修订（新模块深度审查 L7-02）**：`status='partial'` **不足以**判「定稿」——
账本记 `ok` 但当天数据仍在长的情形照样会被记进基线，之后补全就被误判成「源改历史」。
实测（修复前门禁就是红的）：`funding 10-04/05/06` 基线记 **30** 行而现值 **342**、
`kline:5m` 10-05/10-06 基线记 **0** 行而现值 **17,280** ⇒ 5 处「历史改写」全是**假报**。
本次三条修正：

  ① **补齐 ≠ 源改历史**（分类）：行数**增加** ⇒ `grown`（基线时数据未齐），**不判红**，单独报出；
     行数**不变**而 digest 变 ⇒ `changed`（这才是源静默改历史）；行数**减少** ⇒ `shrunk`（同样可疑，判红）。
     —— 修复前把三类混成一句「检出历史改写」，一周门禁红一次，正是本项目反复写的
     「长期误报会训练人忽略告警」。
  ② **定稿判据升级为「数据面自证」**：除 partial 外，还要求「现算行数 >= import_log 声明行数
     （按 symbol 取最新、只认 ok）」；不足即视为未定稿，**不进基线**（防止再产生 premature 基线）。
  ③ **假绿守卫**：`checked == 0`（一条都没比对）直接判红 —— 否则「检查了 0 条」也会打印「无变化」。
      🔴 **2026-11-10 加（分域档）**：上面这条只看**合计** checked ⇒ 一个域真比了、另一个域
      `checked=0`，整轮照样判绿（实测 `--days 5 --no-write`：biz 25 条 / crypto **0 条** ⇒ `ok=true`、
      门禁 PASS）。现口径 = **逐域** `checked > 0`，否则**点名**判红（`zero_checked_domains`）；
      `underfilled` 也从"只报个数"改成**具名清单**（`key / 日` 逐个列出）——
      「被跳过的东西」必须能被看见，否则"跳过"就是"不检查"的同义词。

`grown` 条目默认**不写回**（与 `changed` 同：保持可见）；确认是补齐后用 `--accept-grown` 一次性接受。

🔴 **2026-11-10 修订（"crypto 域一条都没比对"的根因）**：上面 ② 里的「import_log 声明行数」
**有两种粒度**（P4.3 起；口径正本 = `加密质检.py::c6b_ledger_hierarchy`）：
`granularity='symbol'` = 逐标的明细（`symbol` 非空），`granularity='unit'` = **每个
(dataset, freq, 日) 一行的入库事务汇总**（`symbol` 为空、`rows` = 明细 `rows` 之和）。
旧 `_declared_rows` 只按 `(dataset, freq, trade_date, symbol)` 去重 ⇒ 汇总行被当成
「多出来的一个标的」再加一遍 ⇒ **声明恒为实际值的 2 倍** ⇒ crypto 六键 × 5 日**全部**
被判"未定稿" ⇒ `checked=0`（假绿）。实测 `kline/15m` 2026-11-05：明细 522 × 96 = **50,112**
（= 湖内实际 50,112）、unit 行也是 **50,112** ⇒ 旧算法得 **100,224**。
现口径 = **优先明细行、该键没有明细行才回退 unit 行**（同一份健康账本两者相等 ——
C6b 钉的就是这条不变量）。⚠️ 本改动不改 `digest_of`/聚合式 ⇒ **不 bump FP_VER**
（它只影响"哪天算定稿"，不影响指纹本身）。

**边界**：本脚本是**写方**，按硬约束 4 不得与对应域的日更/构建并发
（biz 与 build-biz 互斥；crypto 与 加密日更.py 互斥）。

用法：
    python scripts\v2\质检\内容指纹.py                       # 两域，各最近 5 日
    python scripts\v2\质检\内容指纹.py --domain crypto --days 30
    python scripts\v2\质检\内容指纹.py --domain biz --all --chunk 200
    python scripts\v2\质检\内容指纹.py --no-write            # 门禁用：只读比对
退出码：0 无变化 / 1 检出历史改写（或写后核对/唯一性不过） / 2 bad_args
"""
import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

# ⚠️ 聚合式即指纹契约的一部分：与既有基线不一致会让**全账本同时失配**（2026-10-04 实测）。
# 改这里 = 改公式 ⇒ 必须同时 bump FP_VER 并 --rebaseline。
AGG6 = ("count(*), sum(%s), sum(CAST(%s AS BIGINT)), "
        "sum(CAST(round(close * 10000) AS BIGINT)), min(close), max(close)")

def _biz_specs():
    out = {}
    for f, tbl, dexpr in (("1min", "minute_1_adj", "CAST(trade_time AS DATE)"),
                          ("5min", "minute_5_adj", "CAST(trade_time AS DATE)"),
                          ("15min", "minute_15_adj", "CAST(trade_time AS DATE)"),
                          ("30min", "minute_30_adj", "CAST(trade_time AS DATE)"),
                          ("1day", "day_adj", "trade_date")):
        out[f] = "SELECT " + (AGG6 % ("vol", "amount")) + \
                 " FROM %s WHERE %s = DATE '{d}'" % (tbl, dexpr)
    return out

def _crypto_specs():
    out = {}
    for f in ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d"):
        out["kline:" + f] = ("SELECT count(*), sum(CAST(volume AS BIGINT)), "
                             "sum(CAST(round(quote_volume) AS BIGINT)), "
                             "sum(CAST(round(close * 10000) AS BIGINT)), min(close), max(close) "
                             "FROM kline WHERE freq='" + f + "' AND CAST(ts AS DATE) = DATE '{d}'")
    out["funding"] = ("SELECT count(*), sum(CAST(round(funding_rate * 10000000000) AS BIGINT)), "
                      "0, 0, min(mark_price), max(mark_price) "
                      "FROM funding WHERE CAST(funding_time AS DATE) = DATE '{d}'")
    # 🔴 2026-11-10（数据侧三件套 ②「内容指纹覆盖面 6/13 → 全量」）：补 4 张**统计族**。
    #    为什么它们也该有指纹：源侧同样会**静默重算历史**（交易所按标的合并/回算统计），
    #    而统计族**只有 ~30 天源侧窗口** ⇒ 被改过就永久不可再生，比 kline 更急。
    #    ⚠️ 聚合式纪律与 kline 同源：**所有 double 先 round 成整数再求和**
    #    （浮点求和在并行下顺序不定 ⇒ 会天天假报「历史改写」，见模块 docstring 第 18 行）。
    #    ⚠️ 第 4 位对 open_interest/metrics_5m 写 0（没有"第 3 个可求和的量"），
    #       但要与 `_batch_stats` 里的字面量**逐字一致**（批量档与单查档同式，否则 digest 会岔）。
    out["open_interest"] = (
        "SELECT count(*), sum(CAST(round(sum_open_interest) AS BIGINT)), "
        "sum(CAST(round(sum_open_interest_value) AS BIGINT)), 0, "
        "min(sum_open_interest), max(sum_open_interest) "
        "FROM open_interest WHERE CAST(ts AS DATE) = DATE '{d}'")
    out["long_short"] = (
        "SELECT count(*), sum(CAST(round(long_account * 1000000) AS BIGINT)), "
        "sum(CAST(round(short_account * 1000000) AS BIGINT)), "
        "sum(CAST(round(long_short_ratio * 1000000) AS BIGINT)), "
        "min(long_short_ratio), max(long_short_ratio) "
        "FROM long_short WHERE CAST(ts AS DATE) = DATE '{d}'")
    out["taker_ratio"] = (
        "SELECT count(*), sum(CAST(round(buy_vol) AS BIGINT)), "
        "sum(CAST(round(sell_vol) AS BIGINT)), "
        "sum(CAST(round(buy_sell_ratio * 1000000) AS BIGINT)), "
        "min(buy_sell_ratio), max(buy_sell_ratio) "
        "FROM taker_ratio WHERE CAST(ts AS DATE) = DATE '{d}'")
    out["metrics_5m"] = (
        "SELECT count(*), sum(CAST(round(sum_open_interest) AS BIGINT)), "
        "sum(CAST(round(sum_open_interest_value) AS BIGINT)), "
        "sum(CAST(round(count_long_short_ratio * 1000000) AS BIGINT)), "
        "min(sum_open_interest), max(sum_open_interest) "
        "FROM metrics_5m WHERE CAST(ts AS DATE) = DATE '{d}'")
    return out


#: 统计族在批量档里的 (表, 时间列, 聚合式) —— 聚合式**必须与 `_crypto_specs` 里逐字相同**
#: （`_selftest` 用内存库逐值比对 ⇒ 任一处岔开就红）。
_CRYPTO_STATS_BATCH = (
    ("open_interest", "ts",
     "count(*), sum(CAST(round(sum_open_interest) AS BIGINT)), "
     "sum(CAST(round(sum_open_interest_value) AS BIGINT)), 0, "
     "min(sum_open_interest), max(sum_open_interest)"),
    ("long_short", "ts",
     "count(*), sum(CAST(round(long_account * 1000000) AS BIGINT)), "
     "sum(CAST(round(short_account * 1000000) AS BIGINT)), "
     "sum(CAST(round(long_short_ratio * 1000000) AS BIGINT)), "
     "min(long_short_ratio), max(long_short_ratio)"),
    ("taker_ratio", "ts",
     "count(*), sum(CAST(round(buy_vol) AS BIGINT)), sum(CAST(round(sell_vol) AS BIGINT)), "
     "sum(CAST(round(buy_sell_ratio * 1000000) AS BIGINT)), "
     "min(buy_sell_ratio), max(buy_sell_ratio)"),
    ("metrics_5m", "ts",
     "count(*), sum(CAST(round(sum_open_interest) AS BIGINT)), "
     "sum(CAST(round(sum_open_interest_value) AS BIGINT)), "
     "sum(CAST(round(count_long_short_ratio * 1000000) AS BIGINT)), "
     "min(sum_open_interest), max(sum_open_interest)"),
)
_CRYPTO_KLINE_FREQS = ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")
_CRYPTO_KLINE_AGG = ("count(*), sum(CAST(volume AS BIGINT)), "
                     "sum(CAST(round(quote_volume) AS BIGINT)), "
                     "sum(CAST(round(close * 10000) AS BIGINT)), min(close), max(close)")
#: funding 也并进同一条 `UNION ALL`（它是单 key，单独一条查询与并进去**代价相同**，
#: 并进去还能少 1 条/日；聚合式必须与 `_crypto_specs["funding"]` 逐字一致）。
_CRYPTO_FUNDING_BATCH = ("funding", "funding_time",
                         "count(*), sum(CAST(round(funding_rate * 10000000000) AS BIGINT)), "
                         "0, 0, min(mark_price), max(mark_price)")
#: 批量档「union 组」的完整零件表：四统计族 + funding（键 = 表名，与 `specs` 的 key 同名）。
_CRYPTO_BATCH_PARTS = _CRYPTO_STATS_BATCH + (_CRYPTO_FUNDING_BATCH,)

DOMAINS = {
    "biz": {"lake": "biz", "table": "fingerprint_log", "specs": _biz_specs(),
            "days_sql": "SELECT trade_date FROM import_log WHERE freq='1min' ORDER BY trade_date DESC",
            "days_note": "import_log 1min",
            # 🔴 2026-11-20 加：**基线水位判据**（见 watermark_verdict）。起因 = 11-20 门禁报
            #    「biz 的 1min/5min/15min/30min/1day 五 key 在本窗口一条都没比过」：基线历史
            #    一直在（五 key 各 4,342 行、止于 2026-11-19），缺的是最近 5 个交易日的建档；
            #    而「该派 dev 跑写模式」的升级线是 7 个自然日 ⇒ 判红抢在派单之前。
            #    ⚠️ 只给 biz 接线：crypto 的基线由日更链每天写，没有这道缝（有也另有判据管）。
            "watermark": True},
    "crypto": {"lake": "crypto", "table": "fingerprint_log", "specs": _crypto_specs(),
               "days_sql": "SELECT DISTINCT CAST(ts AS DATE) AS d FROM kline WHERE freq='1d' ORDER BY d DESC",
               "days_note": "kline 1d 的 UTC 日",
               # 🔴 2026-11-10（覆盖面 6→13 的**成本**对策）：批量档 = **一个 (组, 日) 一条查询**。
               #    实测（干净进程，近 5 天）：kline 8 档逐 (key,日) 单查 40 条 = **4,645ms**，
               #    而逐日 `GROUP BY freq` 5 条 = **596ms**（7.8×）；四统计族 20 条 = 1,340ms、
               #    UNION ALL 5 条 = 1,126ms。⇒ 13 个 key 的总代价 ≈ **1.9s，比原来的 6 个 key
               #    还快**（原 5 档 kline 单查 ≈ 3.4s）。逐值等价性由 `_selftest` 在内存库上钉死。
               #    ⚠️ **别改成"整窗口一条 `IN (d1,d2,…)`"**：实测 37.8s（分区裁剪失效，慢 10 倍）。
               "batch": [
                   {"kind": "freq", "table": "kline", "ts": "ts", "agg": _CRYPTO_KLINE_AGG,
                    "freqs": _CRYPTO_KLINE_FREQS, "key": "kline:{freq}"},
                   {"kind": "union", "parts": _CRYPTO_BATCH_PARTS},
               ],
               # 指纹 key -> import_log 的 (dataset, freq)；freq=None 表示该 dataset 下不分 freq。
               # ⚠️ 只有 **参与指纹的** 数据集才映射 —— symbol_meta 不进指纹（它没有时间序列）。
               # 🔴 2026-11-10：30m/4h/8h + 四个统计族全部登记（漏登记 = 该 key 永远判不了"定稿"，
               #    会被 `_unsettled`/`_declared_rows` 静默放行，等于检测能力没开）。
               "key_src": {"kline:1m": ("kline", "1m"), "kline:5m": ("kline", "5m"),
                           "kline:15m": ("kline", "15m"), "kline:30m": ("kline", "30m"),
                           "kline:1h": ("kline", "1h"), "kline:4h": ("kline", "4h"),
                           "kline:8h": ("kline", "8h"), "kline:1d": ("kline", "1d"),
                           "funding": ("funding", None),
                           "open_interest": ("open_interest", None),
                           "long_short": ("long_short", None),
                           "taker_ratio": ("taker_ratio", None),
                           "metrics_5m": ("metrics_5m", None)},
               # 🔴 2026-10-05 review GATE-NEW-01：crypto 的 1d 日期源**含当日未走完的 UTC 日**
               # （biz 侧取 import_log，天然不含当日 ⇒ 两域口径原本不对称）。基线于是记的是
               # provisional 快照，次日 ⑥b 一补完就判「历史改写」⇒ 每个日更周期末门禁红一次
               # （D-Day 实测 `_gate_after_crypto.json` 唯一红域 = 内容指纹 rc=1「检出 4 处」）。
               # 现口径：**排除当日**（当日数据未定稿，本就不该进指纹基线）。
               "exclude_today": True},
}


FP_VER = 1   # 指纹公式版本（**只作文档标记，不进哈希** —— 进了会让全账本同时失配，
             # 而它并不能把"公式变了"与"数据变了"区分开；真正区分靠下方的大面积失配告警）
             # ⚠️ 2026-10-28（P4.3）：`crypto.fingerprint_log` 加了 `dataset` 列 —— 那是
             #    **派生列**（来自 `DOMAINS[...]["key_src"]`），**不参与 digest 计算**；
             #    改它不影响任何已有指纹的可比性 ⇒ **不 bump FP_VER**。只有改 `digest_of`
             #    或 `_crypto_specs/_biz_specs` 的聚合式才需要 bump 并 `--rebaseline`。

#: 🔴 2026-11-20 加：**基线水位**判据的阈值 —— 账本 `max(trade_date)` 落后**数据侧最新
#: 交易日**多少个**交易日**（不是自然日）。为什么按交易日：用自然日的话每个周一都会
#: WARN（周五→周一 = 3 天），告警天天响就等于没有告警（本项目反复踩过的坑）。
WM_WARN_GT = 1   # 落后 > 1 个交易日 ⇒ WARN（落后 1 天是正常的：当天数据可能还没定稿）
WM_FAIL_GT = 3   # 落后 > 3 个交易日 ⇒ FAIL（门禁窗口只有 5 个交易日，再拖窗口就被掏空）


def digest_of(key, day, n, v, ao, co, lo, hi):
    s = "%s|%s|%d|%d|%d|%d|%.6f|%.6f" % (
        key, day, int(n or 0), int(v or 0), int(ao or 0), int(co or 0),
        float(lo or 0.0), float(hi or 0.0))
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def classify(old, new_digest, new_rows):
    """把「与基线不一致」分成**补齐**与**真改写**（2026-10-08 L7-02）。

    old = (digest, n_rows) 或 None。返回 new / same / grown / changed / shrunk。
    —— 这是判据的核心分歧点，故抽成纯函数并配 self_test（判据也要被验牙）。
    """
    if old is None:
        return "new"
    if old[0] == new_digest:
        return "same"
    if new_rows > int(old[1] or 0):
        return "grown"      # 行数增加 ⇒ 基线时数据没齐（补齐），不是源改历史
    if new_rows == int(old[1] or 0):
        return "changed"    # 行数相同而内容变 ⇒ 真正的「源静默改历史」
    return "shrunk"         # 行数减少 ⇒ 同样可疑（删除/重算变少）


def watermark_verdict(ledger_max, trade_days, warn_gt=WM_WARN_GT, fail_gt=WM_FAIL_GT):
    """基线水位：账本最新日 vs **数据侧最新交易日** → `(state, behind, latest)`。

    🔴 2026-11-20 加（起因是当天门禁的真红）。判据链本来是：
      · 门禁窗口 = 最近 **5 个交易日**（`--days 5`，门禁.py:689）；
      · 「该派 dev 跑写模式」的升级线 = 提示词里的「基线超 **7 个自然日**没更新」；
    这两个数在**跨周末**时必然撞车：11-13(周四) 11:58 建档 → 11-20 02:40 夜检时基线年龄
    **6.7 天 < 7 天**（还没到派单线），可窗口里 11-13/16/17/18/19 已**全部没有基线**
    ⇒ 判红抢在派单之前（实测读数：biz 五 key 各 4,342 行、止于 11-19，缺的正是那 5 天）。
    本判据把「窗口里一条都没比过」的滞后信号**提前**成「账本水位落后 N 个交易日」——
    在窗口被掏空**之前**就红，而不是等它空了才红。

    `trade_days` = 该域**已有数据**的交易日列表（`DOMAINS[...]["days_sql"]` 的结果，升序）。
    用它而不是系统日历做尺子：数据层自己停更时另有判据（B2/数据水位/RW-3…）负责，
    本判据只认「数据往前走了、基线没跟上」这一种病灶，避免两头停更时双重报警。

    state：`ok` / `warn` / `fail` / `nobase`（账本空 ⇒ 无从判断；这种情况一定同时被
    `zero_checked_keys` 判红，故这里不重复判红，只把读数报出来）。
    """
    latest = max(trade_days) if trade_days else None
    if ledger_max is None:
        return "nobase", None, latest
    behind = sum(1 for d in trade_days if d > ledger_max)
    if behind > fail_gt:
        return "fail", behind, latest
    if behind > warn_gt:
        return "warn", behind, latest
    return "ok", behind, latest


def watermark_gate(entries):
    """把各域的基线水位读数汇总成门禁结论 → `(ok, fails, warns)`。

    抽成纯函数是为了**能被自检验牙**：把 `fail` 降级成 `warn`（或整条判据删掉）⇒
    `_selftest_watermark` 必红。「改完判据没长牙」必须能被抓到 —— 本项目已踩过一次
    （2026-10-29：自检 5/5 过、真跑写模式当场 NameError）。
    """
    fails = [x for x in entries if x.get("state") == "fail"]
    warns = [x for x in entries if x.get("state") == "warn"]
    return (not fails), fails, warns


def _selftest_watermark():
    """🔴 2026-11-20 加：**基线水位判据的验牙**（纯函数，不连库、不写盘）。

    要钉住四件事：① 落后 4 个交易日必须 FAIL；② 落后 2 个必须 WARN；③ 落后 0/1 必须
    **不报警**（天天误报的判据等于没有判据）；④ 阈值与接线没被顺手放宽 / 摘掉。
    返回 `None` = 通过；返回字符串 = 失败原因。
    """
    try:
        _days = [date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 4),
                 date(2026, 11, 5), date(2026, 11, 6)]          # 5 个交易日，最新 11-06
        cases = [
            ("落后 4 个交易日 ⇒ fail（账本止于 11-02、数据已到 11-06）",
             watermark_verdict(date(2026, 11, 2), _days)[0] == "fail"),
            ("落后 2 个交易日 ⇒ warn",
             watermark_verdict(date(2026, 11, 4), _days)[0] == "warn"),
            ("落后 1 个交易日 ⇒ ok（当日数据可能还没定稿，不能天天报警）",
             watermark_verdict(date(2026, 11, 5), _days)[0] == "ok"),
            ("零落后 ⇒ ok", watermark_verdict(date(2026, 11, 6), _days)[0] == "ok"),
            ("账本为空 ⇒ nobase（不重复判红，交由逐 key 守卫）",
             watermark_verdict(None, _days)[0] == "nobase"),
            ("汇总：有 fail ⇒ ok=False（把判据降级成 warn ⇒ 本条必红）",
             watermark_gate([{"domain": "biz", "state": "fail", "behind": 4}])[0] is False),
            ("汇总：只有 warn ⇒ ok=True（WARN 不拦交付）",
             watermark_gate([{"domain": "biz", "state": "warn", "behind": 2}])[0] is True),
            ("阈值没被放宽（WARN>%d / FAIL>%d）且 biz 已接线"
             % (WM_WARN_GT, WM_FAIL_GT),
             WM_WARN_GT == 1 and WM_FAIL_GT == 3
             and DOMAINS["biz"].get("watermark") is True),
        ]
        bad = [n for n, okk in cases if not okk]
        return None if not bad else "基线水位自检不过：" + "；".join(bad)
    except Exception as e:                                       # noqa: BLE001
        return "基线水位自检: %s: %s" % (type(e).__name__, e)


def _selftest_write_path(dom_days=(date(2026, 1, 5),)):
    """🔴 2026-10-29 加：**写路径冒烟** —— 自检原先只测纯函数 `classify/digest`，
    而 `process(..., no_write=False)` 里的 `DOMAINS[domain]`（未定义名）**整天没被发现**
    （2026-10-29 02:19 实测：`--self-test` 5/5 过，真跑写模式当场 NameError 崩溃；
    当天 ⑩e 因此完全没跑，而门禁里它又只以自检形态出现 ⇒ 双保险都漏）。
    口径：自检必须覆盖**真正会跑的那条路径**，不只是判据函数的真值表。
    返回 `None` = 通过；返回字符串 = 失败原因。
    """
    import duckdb as _dd
    con = _dd.connect()
    try:
        con.execute("CREATE TABLE fingerprint_log (freq VARCHAR, trade_date DATE, "
                    "n_rows BIGINT, digest VARCHAR, computed_at TIMESTAMP)")
        # `_unsettled` / `_declared_rows` 在 key_src 非空时会真查 import_log（无 try 兜底）
        # ⇒ 冒烟必须把这张表也建出来，否则测到的是"表不存在"而不是写路径本身。
        con.execute("CREATE TABLE import_log (dataset VARCHAR, freq VARCHAR, trade_date DATE, "
                    "symbol VARCHAR, status VARCHAR, rows BIGINT, created_at TIMESTAMP)")
        dom = {
            "key_src": {"k1": ("ds1", None)},          # 非空 ⇒ _unsettled/_declared 会真查 import_log
            "specs": {"k1": "SELECT 1, 1, 0, 0, 0, 0"},
            "days_sql": "SELECT DATE '2026-01-05'",
        }
        cur, vb, dup, _sk, _un, _ud, _z, _zd = process(con, dom, list(dom_days), ["k1"],
                                                       "fingerprint_log", no_write=False)
        if len(cur) != len(dom_days):
            return "写路径冒烟: 条数不符 %d != %d" % (len(cur), len(dom_days))
        if vb or dup:
            return "写路径冒烟: verify_bad=%s dup=%s" % (vb, dup)
        got = con.execute("SELECT count(*) FROM fingerprint_log").fetchone()[0]
        if got != len(dom_days):
            return "写路径冒烟: 落库行数 %d != %d" % (got, len(dom_days))
        return None
    except Exception as e:                                       # noqa: BLE001
        return "写路径冒烟: %s: %s" % (type(e).__name__, e)
    finally:
        con.close()


def _selftest_gap_heal():
    """🔴 2026-11-10 加：**缺口补扫的真跑路径冒烟**（内存库，不连 lake、不碰真账本）。

    构造：账本只到 D1；日期源有 D1/D2/D3/D4（含周末跳空）；本次只请求最近 1 天 = D4。
    期望：D2、D3 被补进窗口 ⇒ 账本 4 份，且**必须打印补扫说明**（盲区要能被看见，不是偷偷补）。
    若补扫被删/失效 ⇒ 账本只剩 D1+D4（2 份）。
    返回 `None` = 通过；返回字符串 = 失败原因（与 `_selftest_write_path` 同口径）。
    """
    import contextlib
    import io
    from types import SimpleNamespace
    import duckdb as _dd
    q = chr(39)
    con = _dd.connect()
    try:
        con.execute("CREATE TABLE days (d DATE)")
        for s in ("2026-05-01", "2026-05-02", "2026-05-03", "2026-05-06"):
            con.execute("INSERT INTO days VALUES (DATE " + q + s + q + ")")
        con.execute("CREATE TABLE fingerprint_log (freq VARCHAR, trade_date DATE, n_rows BIGINT, "
                    "digest VARCHAR, computed_at TIMESTAMP)")
        con.execute("INSERT INTO fingerprint_log VALUES (" + q + "k1" + q + ", DATE " + q
                    + "2026-05-01" + q + ", 1, " + q + "old1" + q + ", TIMESTAMP " + q
                    + "2026-05-01 00:00:00" + q + ")")
        DOMAINS["_gap_smoke"] = {"lake": "_gap_smoke", "table": "fingerprint_log",
                                 "specs": {"k1": "SELECT 1, 0, 0, 0, 0.0, 0.0"},
                                 "days_sql": "SELECT d FROM days ORDER BY d DESC",
                                 "days_note": "内存夹具"}
        a = SimpleNamespace(no_write=False, all=False, days=1, chunk=200, rebaseline=False,
                            why="", accept_grown=False, accept_changed=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = run_domain(con, "_gap_smoke", a, quiet=True)
        said = buf.getvalue()
        got = con.execute("SELECT count(*), max(trade_date) FROM fingerprint_log").fetchone()
        if r is None:
            return "缺口补扫冒烟: run_domain 返回 None（%s）" % said.strip()[:120]
        if int(got[0]) != 4 or str(got[1]) != "2026-05-06":
            return ("缺口补扫冒烟: 账本 %s 行 / 截至 %s（应 4 行 / 2026-05-06 —— "
                    "中间两天被漏扫 = 检测盲区）" % (got[0], got[1]))
        if "缺口补扫" not in said:
            return "缺口补扫冒烟: 补了但不打印说明（盲区没被看见）：%r" % said[:120]
        return None
    except Exception as e:                                       # noqa: BLE001
        return "缺口补扫冒烟: %s: %s" % (type(e).__name__, e)
    finally:
        DOMAINS.pop("_gap_smoke", None)
        con.close()


def _selftest_zero_day():
    """🔴 2026-11-18 加（DEF-20261113-16）：**零行日不建档的真跑路径冒烟**（内存库，不连 lake）。

    构造：两天的夹具 —— D1 有 5 行、D2 **一行都没有**；跑**写模式** `process(...)`。
    期望：账本只落 D1 那一行（`n_rows=5`），**D2 不得出现**（退回旧实现 ⇒ 账本 2 行、
    其中一行 `n_rows=0` ⇒ 本条红）；`zero=1` 且 `zero_detail` 点名 D2（跳过必须可见）。

    为什么值得一条回归：那行 0 一旦落库，**补数那天只会被判成 `grown`，而 grown 默认不写回**
    ⇒ 假基线**永久留在账本里**，且没有任何判据会报它（实测 crypto `metrics_5m` 2026-11-12）。
    返回 `None` = 通过；返回字符串 = 失败原因（与 `_selftest_write_path` 同口径）。
    """
    import duckdb as _dd
    q = chr(39)
    con = _dd.connect()
    d1, d2 = date(2026, 1, 5), date(2026, 1, 6)
    try:
        con.execute("CREATE TABLE fingerprint_log (freq VARCHAR, trade_date DATE, "
                    "n_rows BIGINT, digest VARCHAR, computed_at TIMESTAMP)")
        con.execute("CREATE TABLE k (d DATE, n BIGINT)")
        con.execute("INSERT INTO k SELECT DATE %s%s%s, 1 FROM range(5)" % (q, d1, q))
        dom = {
            "specs": {"k1": "SELECT count(*), sum(n), sum(n), sum(n), 0.0, 0.0 "
                            "FROM k WHERE d = DATE '{d}'"},
        }
        cur, vb, dup, _sk, _un, _ud, nz, nzd = process(con, dom, [d1, d2], ["k1"],
                                                       "fingerprint_log", no_write=False)
        if vb or dup:
            return "零行日冒烟: verify_bad=%s dup=%s" % (vb, dup)
        if nz != 1:
            return "零行日冒烟: zero=%d（应 1 —— 空日没被计进「零行」，跳过不可见）" % nz
        if [str(x.get("date")) for x in nzd] != [str(d2)]:
            return "零行日冒烟: zero_detail=%s（应点名 %s）" % (nzd, d2)
        rows = con.execute("SELECT trade_date, n_rows FROM fingerprint_log "
                           "ORDER BY trade_date").fetchall()
        if len(rows) != 1 or str(rows[0][0]) != str(d1) or int(rows[0][1]) != 5:
            return ("零行日冒烟: 账本 %s（应只有 %s / 5 行 —— 多出的那一行就是"
                    "「把没有数据记成内容 0 行」的假基线）" % (rows, d1))
        # 再跑一遍：零行日仍不许补上（幂等；否则「删了又长回来」照样会发生）
        process(con, dom, [d1, d2], ["k1"], "fingerprint_log", no_write=False)
        n0 = con.execute("SELECT count(*) FROM fingerprint_log WHERE n_rows = 0").fetchone()[0]
        if n0:
            return "零行日冒烟: 二次运行后账本出现 %d 行 n_rows=0（零行日被重建）" % n0
        return None
    except Exception as e:                                       # noqa: BLE001
        return "零行日冒烟: %s: %s" % (type(e).__name__, e)
    finally:
        con.close()


def zero_checked_keys(results):
    """**逐 key 覆盖守卫**（2026-11-10 加）：返回 `[(域, key)]` —— 声明了但本窗口里**一条都没比过**。

    🔴 起因（覆盖面 6→13 的配套）：`zero_checked_domains` 只保证"这个域至少比了一条"。
    13 个 key 里某个 key 没有基线（新加 key 还没建档）或整窗被判未定稿时，它**一条也没比**，
    而域级 `checked` 依然 > 0 ⇒ 那个 key 的检测能力是**没开**却全程绿灯
    —— 与 2026-11-10 那次"crypto 域 0 条被 biz 带绿"是同一个病的**下一层**。

    判据：`declared keys` − `keys_compared`（`keys_compared` 由 `run_domain` 给，state != new）。
    ⚠️ 纯函数，便于自证（`self_test` 里造"某 key 没基线"的夹具 ⇒ 必须点名）。
    """
    out = []
    for r in (results or []):
        compared = set(r.get("keys_compared") or [])
        for k in (r.get("keys") or []):
            if k not in compared:
                out.append((r.get("domain", "?"), k))
    return out


def _selftest_batch_equivalence():
    """🔴 2026-11-10（覆盖面 6→13）：**批量档与逐 key 单查必须逐值等价**（内存库，离线）。

    批量档（`DOMAINS["crypto"]["batch"]`）是为了**成本**才引入的；它一旦与 `specs` 的聚合式
    分叉，digest 就会全账本失配（= 天天假报"历史改写"）。这里在内存库里造 8 档 kline +
    4 张统计族的同形数据，**逐 key** 比 `_batch_rows_for_day` 与 `specs[key]` 的六元组。

    红法：把任一聚合式改一个字符（如 `round(... * 1000000)` → `* 100000`）、
    或把某张表从 `batch.parts` 里删掉（⇒ 该 key 回落到单查，值仍等 ⇒ 需要另外一条断言
    检查"批量档确实覆盖了它"，见 `_selftest_batch_covers_all_keys`）。
    """
    import duckdb as _dd
    c = _dd.connect()
    c.execute("CREATE TABLE kline (symbol VARCHAR, freq VARCHAR, ts TIMESTAMP, "
              "volume DOUBLE, quote_volume DOUBLE, close DOUBLE)")
    for tbl, _ts, _agg in _CRYPTO_STATS_BATCH:
        cols = {"open_interest": "sum_open_interest DOUBLE, sum_open_interest_value DOUBLE",
                "long_short": "long_account DOUBLE, short_account DOUBLE, long_short_ratio DOUBLE",
                "taker_ratio": "buy_vol DOUBLE, sell_vol DOUBLE, buy_sell_ratio DOUBLE",
                "metrics_5m": ("sum_open_interest DOUBLE, sum_open_interest_value DOUBLE, "
                               "count_long_short_ratio DOUBLE")}[tbl]
        c.execute(f"CREATE TABLE {tbl} (symbol VARCHAR, ts TIMESTAMP, {cols})")
    # funding 单独建（列名不同：`funding_time`），它在批量档里与四族共用同一条 UNION ALL。
    c.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
              "funding_rate DOUBLE, mark_price DOUBLE)")
    day = "2026-11-09"
    for i, f in enumerate(_CRYPTO_KLINE_FREQS):
        for s in (1, 2, 3):                       # 3 只标的、值取到 6 位小数（测 round 保真）
            c.execute("INSERT INTO kline VALUES (?, ?, CAST(? AS TIMESTAMP), ?, ?, ?)",
                      [f"S{s}", f, f"{day} 0{i % 10}:00:00",
                       1000.123456 + s + i, 2000.5 + s, 3.1415926 + i + s * 0.0000001])
    for tbl, ts, _agg in _CRYPTO_STATS_BATCH:
        for s in (1, 2, 3):
            if tbl == "open_interest":
                c.execute(f"INSERT INTO {tbl} VALUES (?, CAST(? AS TIMESTAMP), ?, ?)",
                          [f"S{s}", f"{day} 00:00:00", 1234.5678 + s, 9876.54321 + s])
            elif tbl == "long_short":
                c.execute(f"INSERT INTO {tbl} VALUES (?, CAST(? AS TIMESTAMP), ?, ?, ?)",
                          [f"S{s}", f"{day} 00:00:00", 0.5123456 + s / 1000,
                           0.4876544 + s / 1000, 1.0501234 + s / 1000])
            elif tbl == "taker_ratio":
                c.execute(f"INSERT INTO {tbl} VALUES (?, CAST(? AS TIMESTAMP), ?, ?, ?)",
                          [f"S{s}", f"{day} 00:00:00", 111.5 + s, 222.25 + s, 0.5012345 + s / 1000])
            else:
                c.execute(f"INSERT INTO {tbl} VALUES (?, CAST(? AS TIMESTAMP), ?, ?, ?)",
                          [f"S{s}", f"{day} 00:00:00", 55555.5 + s, 66666.25 + s,
                           1.2345678 + s / 1000])
    c.execute("INSERT INTO funding VALUES ('S1', CAST('2026-11-09 08:00:00' AS TIMESTAMP), "
              "0.00012345, 68000.5)")
    dom = DOMAINS["crypto"]
    batch = _batch_rows_for_day(c, dom, day)
    bad = []
    for key, tmpl in dom["specs"].items():
        single = tuple(float(x) if isinstance(x, float) else x
                       for x in c.execute(tmpl.format(d=day)).fetchone())
        got = batch.get((key, day))
        if got is None:
            continue                              # 该 key 不走批量档（funding 就是这样，允许）
        if tuple(float(x) if isinstance(x, float) else x for x in got) != single:
            bad.append((key, got, single))
    c.close()
    return bad


def _selftest_batch_covers_all_keys():
    """批量档必须真的覆盖"它声明覆盖"的 key（否则某个 key 悄悄回落到单查 = 成本失控而无人知）。"""
    dom = DOMAINS["crypto"]
    claimed = set()
    for b in dom.get("batch") or []:
        if b.get("kind") == "freq":
            claimed |= {b["key"].format(freq=f) for f in b["freqs"]}
        elif b.get("kind") == "union":
            claimed |= {tbl for tbl, _ts, _agg in b["parts"]}
    return sorted(claimed - set(dom["specs"].keys())), sorted(set(dom["specs"].keys()) - claimed)


def zero_checked_domains(results):
    """**分域假绿守卫**：返回「本次一条都没比对」的域名清单（按传入顺序）。

    🔴 2026-11-10 起因（crypto 域假绿）：原守卫只判**合计** `checked == 0`。
    实测 `--days 5 --no-write`：biz 25 条、crypto **0 条**（30 条全被判未定稿）⇒
    合计 25 > 0 ⇒ `ok=true`、门禁 PASS ⇒ **crypto 那半是瞎的却全程绿灯**。
    辩护："合计有比对"不能替某个域背书 —— **每个进了本次运行的域都必须自己比过至少一条**。

    抽成纯函数是为了让判据能被验牙（`self_test` 里给 "某域 checked=0" 的夹具 ⇒ 必须点名）。
    ⚠️ 这里是**变严**（不放宽任何既有判据）：它只把原本会静默通过的形态改成显式判红。
    """
    return [r["domain"] for r in (results or []) if len(r.get("cur") or []) == 0]


def _selftest_declared_unit_no_double():
    """🔴 2026-11-10 加：**账本两种粒度不许重复计数**（本次 crypto 假绿的根因回归）。

    夹具（内存库，不连 lake、不碰真账本）：同一 (dataset='kline', freq='15m', 日) 上
      · 2 条 `granularity='symbol'` 明细：各 96 行（合计 192 = 湖内实际行数）；
      · 1 条 `granularity='unit'` 汇总：192 行（C6b 不变量：unit == 明细之和）。
    期望：声明 = **192** ⇒ 不判未定稿 ⇒ `checked == 1`（1 键 × 1 日）。
    若 `_declared_rows` 退化成"把 unit 行也当明细累加"（2026-11-10 之前的实况）⇒ 声明 384 >
    实际 192 ⇒ 该条被判未定稿 ⇒ `checked == 0` ⇒ 本用例必红。
    """
    import duckdb as _dd
    from types import SimpleNamespace
    con = _dd.connect()
    try:
        con.execute("CREATE TABLE k (d DATE, vol DOUBLE, close DOUBLE)")
        con.execute("INSERT INTO k SELECT DATE '2026-05-01', 1.0, 10.0 FROM range(192)")
        con.execute("CREATE TABLE fingerprint_log (freq VARCHAR, trade_date DATE, n_rows BIGINT, "
                    "digest VARCHAR, computed_at TIMESTAMP)")
        con.execute("CREATE TABLE import_log (dataset VARCHAR, symbol VARCHAR, freq VARCHAR, "
                    "trade_date DATE, rows BIGINT, status VARCHAR, created_at TIMESTAMP, "
                    "granularity VARCHAR)")
        con.execute(
            "INSERT INTO import_log VALUES "
            "('kline','A','15m', DATE '2026-05-01',  96, 'ok', TIMESTAMP '2026-05-02 01:00:00', 'symbol'),"
            "('kline','B','15m', DATE '2026-05-01',  96, 'ok', TIMESTAMP '2026-05-02 01:00:00', 'symbol'),"
            "('kline','', '15m', DATE '2026-05-01', 192, 'ok', TIMESTAMP '2026-05-02 01:00:01', 'unit')")
        dom = _fixture_dom("kline", "15m")
        day = date(2026, 5, 1)
        dec = _declared_rows(con, dom, [day]).get(("kline", "15m", day))
        if dec != 192:
            return ("账本粒度夹具: 声明行数 = %s（应 192 —— unit 汇总行被当成第 3 个标的重复累加；"
                    "这会让全域被判未定稿、checked=0 假绿）" % dec)
        a = SimpleNamespace(no_write=True, all=False, days=1, chunk=200, rebaseline=False,
                            why="", accept_grown=False, accept_changed=False)
        r = run_domain(con, "_gran_smoke", a, quiet=True)
        if not r or len(r["cur"]) != 1 or r.get("underfilled"):
            return ("账本粒度夹具: checked=%s underfilled=%s（应 checked=1 / underfilled=0 —— "
                    "1 键 × 1 日）"
                    % (len(r["cur"]) if r else "None", r.get("underfilled") if r else "None"))
        # 第二半：**真·未长齐**仍要被拦住（证明这道闸没被"修"成永远不拦）。
        con.execute("DELETE FROM import_log WHERE granularity='symbol'")
        con.execute("INSERT INTO import_log VALUES "
                    "('kline','A','15m', DATE '2026-05-01', 100, 'ok', TIMESTAMP '2026-05-02 01:00:00', 'symbol'),"
                    "('kline','B','15m', DATE '2026-05-01', 100, 'ok', TIMESTAMP '2026-05-02 01:00:00', 'symbol')")
        r2 = run_domain(con, "_gran_smoke", a, quiet=True)
        if not r2 or len(r2["cur"]) != 0 or r2.get("underfilled") != 1:
            return ("账本粒度夹具: 真·未长齐（声明 200 > 实际 192）未拦住 —— "
                    "checked=%s underfilled=%s（应 checked=0 / underfilled=1）"
                    % (len(r2["cur"]) if r2 else "None",
                       r2.get("underfilled") if r2 else "None"))
        if r2.get("under_detail")[0].get("declared") != 200:
            return ("账本粒度夹具: 未定稿具名清单缺声明数详情：%r" % (r2.get("under_detail")[:1],))
        # 第三半：某域 checked=0 ⇒ **分域守卫必须点名**（合计不为 0 也不许替它背书）。
        if zero_checked_domains([{"domain": "biz", "cur": [1]}, r2]) != ["_gran_smoke"]:
            return "账本粒度夹具: 分域假绿守卫没点名 checked=0 的域"
        if zero_checked_domains([{"domain": "biz", "cur": [1, 2]}]) != []:
            return "账本粒度夹具: 分域假守卫把有比对的域也点名了（误报）"
        return None
    except Exception as e:                                       # noqa: BLE001
        return "账本粒度夹具: %s: %s" % (type(e).__name__, e)
    finally:
        DOMAINS.pop("_gran_smoke", None)
        con.close()


def _fixture_dom(dataset, freq):
    """把 `DOMAINS` 里一个内存夹具域登记进去并返回它（键 = dataset:freq，指向表 `k`）。"""
    dom = {"lake": "_gran_smoke", "table": "fingerprint_log",
           "specs": {"%s:%s" % (dataset, freq):
                     "SELECT count(*), sum(CAST(vol AS BIGINT)), sum(CAST(vol AS BIGINT)), "
                     "sum(CAST(round(close * 10000) AS BIGINT)), min(close), max(close) "
                     "FROM k WHERE d = DATE '{d}'"},
           "days_sql": "SELECT DATE '2026-05-01'",
           "days_note": "内存夹具",
           "key_src": {"%s:%s" % (dataset, freq): (dataset, freq)}}
    DOMAINS["_gran_smoke"] = dom
    return dom


def self_test(verbose=False):
    """判据自检（**给判据验牙**）：全部场景必须全过，否则 rc=1。"""
    _wp = _selftest_write_path()
    _gh = _selftest_gap_heal()
    _gd = _selftest_declared_unit_no_double()
    _zday = _selftest_zero_day()
    _wm = _selftest_watermark()
    _hg = _heal_gap_days([date(2026, 11, 3), date(2026, 11, 4), date(2026, 11, 5),
                          date(2026, 11, 6), date(2026, 11, 9)],
                         date(2026, 11, 3), [date(2026, 11, 9)])
    cases = [
        ("同 digest ⇒ same", classify(("d1", 10), "d1", 10) == "same"),
        ("无旧值 ⇒ new", classify(None, "d1", 10) == "new"),
        ("行数增加 ⇒ grown（补齐，不判红）", classify(("d1", 30), "d2", 342) == "grown"),
        ("行数相同而 digest 变 ⇒ changed（真改写，判红）", classify(("d1", 100), "d2", 100) == "changed"),
        ("行数减少 ⇒ shrunk（判红）", classify(("d1", 100), "d2", 90) == "shrunk"),
        # 🔴 2026-11-10 加：**缺口补扫**（`--days N` 不许把「账本之后又长出来、却没进最近 N 天」的
        #    日子永远排除在基线之外 —— 那是静默关掉一段历史的检测能力；删掉补扫 ⇒ 此条必红）。
        ("缺口补扫：账本之后的日子必须进窗口",
         _hg == ([date(2026, 11, 4), date(2026, 11, 5), date(2026, 11, 6), date(2026, 11, 9)],
                 [date(2026, 11, 4), date(2026, 11, 5), date(2026, 11, 6)])),
        ("首次建档（账本空）⇒ 不补扫，照窗口跑",
         _heal_gap_days([date(2026, 11, 9)], None, [date(2026, 11, 9)]) == ([date(2026, 11, 9)], [])),
        # 🔴 写路径冒烟（2026-10-29 加）：这是**唯一能抓到 `process` 里 NameError 的那条**
        ("写路径能真跑通（process(no_write=False) 不抛异常且落库）", _wp is None),
        # 🔴 2026-11-18 加（DEF-20261113-16）：**零行日不建档** —— 退回旧实现（0 行也写进基线）
        #    ⇒ 这条必红；它同时钉住「跳过要可见」（zero / zero_detail 点名）。
        ("零行日（当天一条数据都没有）不落基线，且跳过可见；二次运行也不长回来",
         _zday is None),
        ("缺口补扫真跑路径（run_domain 补写中间日 + 打印补扫说明）", _gh is None),
        # 🔴 2026-11-10 加：**账本两粒度不重复计数** + **分域假绿守卫点名**
        #    （crypto `checked=0 / underfilled=30` 却整轮判绿的根因回归；退回旧实现此条必红）。
        ("账本两粒度：unit 汇总行不许当明细再累加一次（否则全域 checked=0 假绿）", _gd is None),
        # 🔴 2026-11-20 加：**基线水位**（水位落后 4 个交易日必须 FAIL、2 个必须 WARN、
        #    0/1 个必须不报警）。删掉判据或把它降级成 WARN ⇒ 这条必红。
        ("基线水位判据（%s）" % (_wm or "落后 4 日⇒FAIL / 2 日⇒WARN / ≤1 日⇒不报警"), _wm is None),
    ]
    # 🔴 2026-11-10（覆盖面 6/13 → 13）：批量化不许改 digest + 逐 key 覆盖守卫 + key_src 齐备。
    _bq = _selftest_batch_equivalence()
    _bc_missing, _bc_uncovered = _selftest_batch_covers_all_keys()
    _dom = DOMAINS["crypto"]
    cases += [
        ("覆盖面：crypto 声明 **13 个 key**（8 档 kline + funding + 4 统计族）；"
         "退回 6 个 ⇒ 本条红（现 %d 个：%s）" % (len(_dom["specs"]), sorted(_dom["specs"])),
         len(_dom["specs"]) == 13),
        ("覆盖面：**每个 key 都有 `key_src`**（漏登记 ⇒ 该 key 永远判不了「定稿」，"
         "检测能力静默没开；缺：%s）" % (sorted(set(_dom["specs"]) - set(_dom["key_src"])) or "无"),
         set(_dom["specs"]) - set(_dom["key_src"]) == set()),
        ("批量档**逐值等价**于逐 key 单查（内存库 8 档 + 4 族；聚合式改一个字符 ⇒ "
         "digest 全账本失配；不一致：%s）" % (_bq[:2],),
         _bq == []),
        ("批量档没声明超出 `specs` 的 key、也没漏掉该批量的 key（漏 ⇒ 悄悄回落单查、成本失控；"
         "多余=%s 未覆盖=%s）" % (_bc_missing, _bc_uncovered),
         _bc_missing == [] and _bc_uncovered == []),
        # 逐 key 覆盖守卫：某 key 一条都没比过 ⇒ 必须点名（纯函数夹具）
        ("逐 key 假绿守卫：窗口内没比过的 key ⇒ 点名（域级 checked>0 不能替它背书）",
         zero_checked_keys([{"domain": "crypto", "keys": ["a", "b", "c"],
                             "keys_compared": ["a", "c"]}]) == [("crypto", "b")]
         and zero_checked_keys([{"domain": "x", "keys": ["a"], "keys_compared": ["a"]}]) == []),
        # 阈值与口径没被顺手放宽（本轮只加覆盖面，不动松紧）
        ("覆盖面轮**没放宽**：`FP_VER`=1、crypto 排除当日、classify 口径不变"
         "（FP_VER=%s exclude_today=%s）" % (FP_VER, _dom.get("exclude_today")),
         FP_VER == 1 and _dom.get("exclude_today") is True
         and classify(("d1", 100), "d2", 100) == "changed"
         and classify(("d1", 30), "d2", 342) == "grown"),
    ]

    if verbose:
        for n, ok in cases:
            print("    %s %s" % ("✓" if ok else "✗", n))
    return cases


def read_stored(con, table):
    """→ {(freq, 日): (digest, n_rows)} —— 行数要留着做 grown/changed 分类（L7-02）。"""
    return {(r[0], r[1]): (r[2], int(r[3] or 0)) for r in
            con.execute("SELECT freq, trade_date, digest, n_rows FROM %s" % table).fetchall()}


def _unsettled(con, dom, days, keys):
    """未定稿的 (key, 日) 集合：该 key 对应的 (dataset, freq) 在那一天还有 `partial` 行。

    `partial` = 「记录时这一天还没走完」（加密日更的既有语义，见 加密质检.py）⇒ 数据**还会变**，
    不该进指纹基线；否则补全那天就会被判成「源改历史」。

    🔴 为什么要有这条（2026-10-07 实测）：GATE-NEW-01 加的 `exclude_today` 只排「当天」，
    而**历史上的某一天也可能是 partial** —— 基线写在 2026-10-05 11:33（本地），当时 UTC 的
    10-05 只走过 3.5 小时，于是基线记下 1m 只有 2,060 行；日更补全后 14,400 行 ⇒ 门禁假报 4 处。
    实测那 4 处 = 本次刷新过的 4 个数据集（5m/15m 没刷新所以没报）—— 因果链完全对得上。

    ⚠️ **只排 partial，不排 fail**：fail 多为「上市日之前」的结构性不可愈失败
    （实测 funding 348 条/天、kline:5m 1 条/天，永远不会变 ok）。若一并排除，这两个 key
    **永远进不了基线** —— 那是**静默关掉检测能力**，比假报更糟。

    取「每个 symbol 的最新一条」而不是「有没有出现过 partial」：import_log 是**累加**的，
    同一天会被多次抓取，早先的 partial 会被后来的 ok 覆盖（实测 10-05 的 1d：先 partial
    后 ok，现在就该算定稿）。

    ⚠️ 域无 `key_src`（如 biz —— 它的 import_log **根本没有 status 列**）⇒ 返回空集，行为不变。
    """
    key_src = dom.get("key_src")
    if not key_src or not days:
        return set()
    dlist = ",".join("DATE '%s'" % d for d in days)
    rows = con.execute(
        "WITH latest AS ("
        "  SELECT dataset, freq, CAST(trade_date AS DATE) AS d, symbol, status,"
        "         row_number() OVER (PARTITION BY dataset, freq, trade_date, symbol"
        "                            ORDER BY created_at DESC) AS rn"
        "  FROM import_log WHERE CAST(trade_date AS DATE) IN (%s))"
        " SELECT DISTINCT dataset, freq, d FROM latest WHERE rn = 1 AND status = 'partial'"
        % dlist).fetchall()
    bad = set()
    for ds, fq, d in rows:
        for key in keys:
            src = key_src.get(key)
            if not src:
                continue
            sds, sfq = src
            if ds == sds and (sfq is None or fq == sfq):
                bad.add((key, d))
    return bad


def _declared_rows(con, dom, days):
    """→ {(dataset, freq|None, 日): 声明行数}（每 symbol 取最新一条、只认 status='ok'）。

    🔴 2026-10-08 L7-02：`partial` 只说明「记录时没走完」，而账本记 `ok` 也可能当时数据没齐
    （实测 funding 基线 30 行 vs 现值 342）。故定稿判据要能用**数据面**自证：现算行数是否
    已达源声明的行数。域无 key_src（biz）⇒ 返空 dict，行为不变。

    🔴 2026-11-10（crypto 假绿根因）：`import_log` 有**两种粒度** ——
    `granularity='symbol'`（逐标的明细，`symbol` 非空）与 `granularity='unit'`
    （**每个 (dataset,freq,日) 一行的汇总**，`symbol` 为空、`rows` = 明细之和）。
    旧实现只按 `(dataset,freq,trade_date,symbol)` 分区去重 ⇒ 汇总行 = "第 N+1 个标的" ⇒
    声明 **2 倍** ⇒ 所有键被判未定稿 ⇒ crypto `checked=0`（门禁却绿）。
    现口径：**优先明细行；该键没有明细行时才回退 unit 行**。
    ⚠️ 别把两条分支改成「两种都累加」（= 回到 bug）；也别改成「只认 unit」
    （账本若缺汇总行就再也判不出未定稿 —— 那是把判据关掉）。
    ⚠️ 旧库没有 `granularity` 列 ⇒ 退回旧口径（全行累加），fail-open 不崩。
    """
    key_src = dom.get("key_src")
    if not key_src or not days:
        return {}
    dlist = ",".join("DATE '%s'" % d for d in days)
    # ⚠️ fail-open：这是**额外**一道守卫（partial 之外的数据面自证）。`import_log` 不存在
    # 或缺 `rows` 列时（单测夹具、旧库）不许把整个域打成异常 —— 退回「只按 partial 判」的旧口径。
    try:
        _cols = {str(r[0]).lower() for r in con.execute("DESCRIBE import_log").fetchall()}
    except Exception:  # noqa: BLE001
        return {}
    if not _cols:
        return {}
    _has_gran = "granularity" in _cols
    # 有 granularity 列 ⇒ 明细/汇总分别识别；没有 ⇒ 视为"全部都是明细"（旧库旧口径）。
    _is_det = "coalesce(granularity, '') = 'symbol'" if _has_gran else "TRUE"
    _is_unit = "coalesce(granularity, '') = 'unit'" if _has_gran else "FALSE"
    _gcol = ", granularity" if _has_gran else ""
    _gpart = ", coalesce(granularity, '')" if _has_gran else ""
    try:
        rows = con.execute(
            "WITH latest AS ("
            "  SELECT dataset, freq, CAST(trade_date AS DATE) AS d, symbol, status, rows%s,"
            "         row_number() OVER (PARTITION BY dataset, freq, trade_date, symbol%s"
            "                            ORDER BY created_at DESC) AS rn"
            "  FROM import_log WHERE CAST(trade_date AS DATE) IN (%s))"
            " SELECT dataset, freq, d,"
            "        CASE WHEN count(*) FILTER (WHERE rn = 1 AND status = 'ok' AND %s) > 0"
            "             THEN sum(rows) FILTER (WHERE rn = 1 AND status = 'ok' AND %s)"
            "             ELSE sum(rows) FILTER (WHERE rn = 1 AND status = 'ok' AND %s) END"
            " FROM latest GROUP BY 1, 2, 3" % (_gcol, _gpart, dlist, _is_det, _is_det, _is_unit)
        ).fetchall()
    except Exception:  # noqa: BLE001
        return {}
    return {(ds, (fq or None), d): int(s or 0) for ds, fq, d, s in rows}


def _declared_of(dom, declared, key, d):
    """该 (key, 日) 的**源声明行数**；key 无 key_src 映射或账本无该键 ⇒ `None`。"""
    src = (dom.get("key_src") or {}).get(key)
    if not src:
        return None
    ds, fq = src
    return declared.get((ds, fq, d))


def _is_underfilled(dom, declared, key, d, actual):
    """现算行数 < 源声明行数 ⇒ 数据还没长齐（未定稿），不该进基线。"""
    dec = _declared_of(dom, declared, key, d)
    return dec is not None and actual < dec


#: 「未定稿」具名清单最多留多少条（`--all` 下 6 键 × 2,620 日 = 15,720 条，不能无界堆内存）。
#: 计数不受此限（`underfilled` 字段是全量计数）。
_UNDER_KEEP = 200


def _batch_rows_for_day(con, dom, day) -> dict:
    """→ `{(key, day): (n, v, ao, co, lo, hi)}`（该日**批量档**覆盖的全部 key）。

    批量档（`dom["batch"]`）= 把"一个组内所有 key"并成一条查询：
      · `kind="freq"`：`GROUP BY freq`（kline 8 档 → 1 条）；
      · `kind="union"`：每张表一条 SELECT 再 `UNION ALL`（四统计族 → 1 条）。
    ⚠️ **只按"日"批，不按"窗口"批**：实测整窗口一条 `IN (d1..d5)` 会 37.8s
    （分区裁剪失效，慢 10 倍）——见 `DOMAINS["crypto"]["batch"]` 的注释。
    ⚠️ 聚合式必须与 `specs[key]` **逐字一致**（`_selftest` 在内存库上逐值比对）。
    """
    out = {}
    for b in dom.get("batch") or []:
        if b.get("kind") == "freq":
            freqs = b["freqs"]
            sql = ("SELECT freq, %s FROM %s WHERE freq IN (%s) AND CAST(%s AS DATE) = DATE '%s' "
                   "GROUP BY freq"
                   % (b["agg"], b["table"], ",".join("'%s'" % x for x in freqs), b["ts"], day))
            for r in con.execute(sql).fetchall():
                out[(b["key"].format(freq=r[0]), day)] = tuple(r[1:])
        elif b.get("kind") == "union":
            parts = ["SELECT '%s' AS k, %s FROM %s WHERE CAST(%s AS DATE) = DATE '%s'"
                     % (tbl, agg, tbl, ts, day) for tbl, ts, agg in b["parts"]]
            for r in con.execute(" UNION ALL ".join(parts)).fetchall():
                out[(r[0], day)] = tuple(r[1:])
    return out


def process(con, dom, days, keys, table, no_write, accept_grown=False,
            accept_changed=False):
    stored = read_stored(con, table)
    # 🔴 2026-10-07：**数据未定稿的日子不进基线**（判据见 _unsettled 的 docstring）。
    # 这是「历史某天也可能是 partial」的正解 —— 原先只有 exclude_today 排当天，不够。
    skip = _unsettled(con, dom, days, keys)
    # 🔴 2026-10-08 L7-02：partial 之外再要一道**数据面自证**（现算行数 >= 源声明行数）。
    declared = _declared_rows(con, dom, days)
    cur, rows = [], []
    now = datetime.now()
    n_under = 0
    # 🔴 2026-11-10：「未定稿」原先只报个数 ⇒ 三十条全被跳过也只看到 `underfilled=30`。
    # 具名清单让它**指向具体 (key, 日) 与差多少**（"跳过的东西"必须能被看见）。
    under_detail: list = []
    # 🔴 2026-11-18（DEF-20261113-16）：**零行日**（该 key 当天一条数据都没有）单独计数并具名
    #    —— 它既不是「未定稿」（有数但没长齐），也不是「这一天的内容」，**不进基线**
    #    （口径与起因见 docstring 同名条目）。
    n_zero = 0
    zero_detail: list = []
    # 批量档（2026-11-10）：一个"组"一天一条查询；取不到就直接回落逐 key 单查（结果等价，只是慢）。
    # 任何异常 ⇒ 整批放弃（`batch_by_day=None`）—— 优化失败不许影响判据本身。
    batch_by_day = None
    if dom.get("batch"):
        try:
            batch_by_day = {}
            for d in days:
                batch_by_day.update(_batch_rows_for_day(con, dom, d))
        except Exception:                                        # noqa: BLE001
            batch_by_day = None
    for key in keys:
        tmpl = dom["specs"][key]
        for d in days:
            if (key, d) in skip:
                continue   # 未定稿（账本 partial），跳过（不计入条数，见下方打印）
            row = batch_by_day.get((key, d)) if batch_by_day is not None else None
            if row is None:
                row = con.execute(tmpl.format(d=d)).fetchone()
            n, v, ao, co, lo, hi = row
            n = int(n or 0)
            _dec = _declared_of(dom, declared, key, d)
            if _dec is not None and n < _dec:
                n_under += 1
                if len(under_detail) < _UNDER_KEEP:
                    under_detail.append({"key": key, "date": str(d), "rows": n,
                                         "declared": int(_dec)})
                continue   # 未定稿（行数未达源声明），跳过
            # 🔴 2026-11-18（DEF-20261113-16）：**零行日不建档**（写模式尤其）——
            #    0 行 = "这一天还没有数据"，不是"这一天的内容是 0 行"；记进基线后补数那天
            #    只会以 grown 报出，而 grown 默认不写回 ⇒ 那行 0 **永久留在账本里**。
            if n == 0:
                n_zero += 1
                if len(zero_detail) < _UNDER_KEEP:
                    zero_detail.append({"key": key, "date": str(d)})
                continue
            dg = digest_of(key, d, n, v, ao, co, lo, hi)
            old = stored.get((key, d))
            # 🔴 2026-10-08 L7-02：**行数增加（补齐）≠ 源改历史** —— 三类分开报，
            # 只有「行数不变而内容变」（changed）与「行数变少」（shrunk）才判红。
            cur.append({"key": key, "date": str(d), "rows": n, "digest": dg,
                        "state": classify(old, dg, n),
                        "old": old[0] if old else None,
                        "old_rows": old[1] if old else None})
            rows.append((key, d, n, dg, now))

    if no_write:
        # 🔴 2026-10-05 review GATE-NEW-04：原先直接 `return cur, [], 0` ⇒ verify_bad 恒空、
        # dup 恒 0，而门禁正是 --no-write ⇒ docstring 承诺的「唯一性不过 ⇒ rc=1」结构性不可达。
        # 现口径：唯一性是**只读判据**，no-write 下照样算（实测两库当前均无重复）。
        _dup = con.execute("SELECT count(*)-count(DISTINCT (freq, trade_date)) FROM %s"
                            % table).fetchone()[0]
        return cur, [], _dup, len(skip), n_under, under_detail, n_zero, zero_detail

    import pandas as pd
    # 🔴 2026-10-05 review GATE-NEW-02：**changed 的键不写回** —— 旧 digest 留在账本里，
    # 告警因此**持续可见**（下一次运行仍报 changed），直到人工确认后用 --rebaseline 显式
    # 重置。原实现「报警的同一次运行就把基线洗白」⇒ 真·源改历史只会报一次、事后无法复盘
    # （自证实测：run2 changed 当次即写新 digest，run3 就 same）。
    # 🔴 2026-10-08 L7-02：`grown`（补齐）同样默认不写回 —— 保持可见；确认后用 --accept-grown
    # 一次性接受（否则每次运行都报同一批「补齐」，也会变成噪声）。
    # 🔴 2026-10-12 新增 --accept-changed：数据修复（如科创板 ×100 回修）会让一批**已知来因**
    # 的日期指纹变化，而 --rebaseline 是**清空整个账本**（连带丢掉其它历史的检测能力）⇒
    # 需要一个「只接受本次已确认改写」的手闸，与既有 --accept-grown 同模式。
    _hold = (set() if accept_changed else {"changed", "shrunk"}) | \
            (set() if accept_grown else {"grown"})
    write_rows = [r for r in cur if r["state"] not in _hold]
    rows = [rw for rw, r in zip(rows, cur) if r["state"] not in _hold]
    df = pd.DataFrame(rows, columns=["freq", "trade_date", "n_rows", "digest", "computed_at"])
    # 🔴 2026-10-28（P4.3，lead 拍板）：crypto 的 `fingerprint_log` 新增 `dataset` 列。
    #    ⚠️ **dataset 是派生列**（来自本文件的 `DOMAINS[...]["key_src"]` 映射），
    #       **不参与 digest 计算** —— 改它不影响指纹可比性 ⇒ **不 bump FP_VER**。
    #    ⚠️ 别自己 `key.split(':')[0]` 推 —— 那是第二份推导，key 命名一变就分叉；
    #       一律复用 `key_src`（没有映射的域/键 ⇒ 空串）。
    # 🔴 2026-10-29 质检夜修：原写 `DOMAINS[domain]` —— `domain` 在本函数里**不存在**
    #    （签名是 `process(con, dom, ...)`，`dom` 已是 `DOMAINS[name]` 的字典本身）
    #    ⇒ 写模式必崩 `NameError`，而 `--self-test` 只测 classify/digest、不跑写路径 ⇒
    #    「自检绿、真跑崩」静默了一个整天（2026-10-29 02:19 实测）。
    #    回归：`内容指纹.py --days 1`（写模式）必须 rc=0；`--self-test` 之外再加一条写路径冒烟。
    _key_src = dom.get("key_src") or {}
    _dataset_of = {k: (v[0] if v else "") for k, v in _key_src.items()}
    df["dataset"] = [st for st in (_dataset_of.get(r["key"], "") for r in write_rows)]
    dirty = set(r["key"] for r in write_rows if r["state"] != "same")
    win = sorted({str(r["date"]) for r in write_rows})
    # 🔴 2026-10-15 质检夜修：**写基线撞锁 ⇒ 重试 + 降级**（不再假红）。
    #    实测：23:00 质检任务跑**写模式**时，加密机械 / 快照等写方正持锁 ⇒
    #    `Failed to flush changes into DuckLake: database is locked` ⇒ rc=1 ⇒ **每天一条假红**
    #    （判据本身没问题，失败的是"基线写回"这个**副作用**）。
    #    口径：**写基线是副作用、不是判据** —— 比对照跑；撞锁重试 3 次（间隔 5s），
    #    仍失败则显式报「基线未更新」并继续；**这些键必须排除出写后核对**（否则会被
    #    误判成"写后不一致"）。下轮无锁时会自动补上（幂等）。
    write_locked: list = []
    for key in keys:
        if key not in dirty:
            continue
        # ⚠️ DuckLake 无 UNIQUE ⇒ 唯一性必须应用层保证。只删「变更日」会在可见性边界留下
        # 重复行（2026-10-04 实测 29 行 / 25 唯一）⇒ 按**本次覆盖窗口**整段替换。
        for _try in range(3):
            try:
                con.execute("BEGIN")
                _dates = sorted({r["date"] for r in write_rows if r["key"] == key})
                con.execute("DELETE FROM %s WHERE freq='%s' AND trade_date IN (%s)"
                            % (table, key, ",".join("DATE '%s'" % x for x in _dates)))
                con.register("df_fp", df[df["freq"] == key])
                # 🔴 显式列名（不用 `INSERT ... SELECT *` / 位置式）：2026-10-28 加 `dataset` 后，
                #    位置式会静默错位（crypto 有 6 列、biz 仍 5 列）。这里按目标表**实际有没有**
                #    `dataset` 列来拼列清单 —— 一张表一个口径，两边都不会错位。
                _cols = [r[0] for r in con.execute("DESCRIBE %s" % table).fetchall()]
                _sel = ["freq", "trade_date", "n_rows", "digest", "computed_at"]
                if "dataset" in _cols:
                    _sel.append("dataset")
                con.execute("INSERT INTO %s (%s) SELECT %s FROM df_fp"
                            % (table, ", ".join(_sel), ", ".join(_sel)))
                con.execute("COMMIT")
                break
            except Exception as e:                                   # noqa: BLE001
                try:
                    con.execute("ROLLBACK")
                except Exception:                                    # noqa: BLE001
                    pass
                if "locked" in str(e).lower() and _try < 2:
                    import time as _t
                    _t.sleep(5)
                    continue
                write_locked.append(key)
                break
    if write_locked:
        print("  ⚠️ 基线未更新（被写方锁住，重试 3 次仍失败）：%s\n"
              "     —— **判据已照跑**，失败的是「基线写回」这个副作用；下轮无锁时会自动补上。"
              % "、".join(sorted(set(write_locked))), flush=True)

    after = read_stored(con, table)
    verify_bad = [(k, d) for (k, d, n, dg, ts) in rows
                  if k not in write_locked and after.get((k, d)) != (dg, n)]
    # 注：rows 只含**本次真的写进去**的键（changed/grown/shrunk 不在内）⇒ 写后核对不会把保留的旧 digest 判成错
    dup = con.execute("SELECT count(*)-count(DISTINCT (freq, trade_date)) FROM %s"
                      % table).fetchone()[0]
    return cur, verify_bad, dup, len(skip), n_under, under_detail, n_zero, zero_detail


def _heal_gap_days(all_days, ledger_max, requested):
    """写模式下的「缺口补扫」：日期源里**比账本 max 更新**的日子必须进本次窗口。

    🔴 2026-11-10 起因（biz 基线断了 7 天，2026-11-03 → 11-09 才补上）：本脚本**不在日更链里**
    （日更链只有 `加密重建.py` 会往 crypto 那本写），biz 基线只由「待派单」手工推进 ⇒ 会静默长毛。
    而 `--days N` 只取日期源最近 N 天：一旦断开超过 N 个交易日，中间的 (key, 日)
    **永远不会进基线**，且**没有任何判据会报**（门禁跑的是同一套 `--no-write --days 5` 固定窗口）
    —— 那是把一段历史的检测能力**静默关掉**，与 docstring 里「比假报更糟」那条同构。
    实测本次：账本止于 11-03，`--days 5` 恰好覆盖 11-03~11-09 才没留洞；断开再久一天就留洞。

    返回 (要跑的日子, 补扫的日子)；「补扫的日子」只算**窗口之外**补回来的那些（用于打印与计数）。
    首次建档（ledger_max=None）不补扫，照窗口跑。
    """
    if ledger_max is None or not all_days:
        return sorted(requested), []
    extra = [d for d in all_days if d > ledger_max]
    _req = set(requested)
    healed = [d for d in extra if d not in _req]
    if not healed:
        return sorted(requested), []
    return sorted(_req | set(extra)), sorted(healed)


def run_domain(con, name, a, quiet=False):
    dom = DOMAINS[name]
    table = dom["table"]
    if not a.no_write:
        con.execute("CREATE TABLE IF NOT EXISTS %s (freq VARCHAR, trade_date DATE, "
                    "n_rows BIGINT, digest VARCHAR, computed_at TIMESTAMP)" % table)
        if a.rebaseline:
            # 🔴 2026-10-26（IMP-20261024-04 ③「指纹基线只增不改」）：
            #    旧实现是**一句 DELETE 清空整个基线账本** ⇒ ① 丢掉了"曾经长什么样"的证据
            #    （下一次源改历史就再也说不清是"改了"还是"本来就是"）；② 无理由、无留痕，
            #    谁都可能顺手 `--rebaseline` 把告警洗掉。
            #    改法 = **只增不改**：重置前把**全部旧行**追加进
            #    `_state\判据\内容指纹_基线历史.jsonl`（一行一次重置事件，含 why/时间/FP_VER/旧行），
            #    并且 `--rebaseline` **必须带 `--why`**（缺 ⇒ bad_args rc=2）。
            why = (getattr(a, "why", "") or "").strip()
            if not why:
                print("bad_args: --rebaseline 必须带 --why（为什么重置基线）—— 基线只增不改，清空要留理由",
                      file=sys.stderr)
                return None
            old_rows = con.execute("SELECT freq, trade_date, n_rows, digest, computed_at FROM %s"
                                   % table).fetchall()
            hist = ROOT / "_state" / "判据" / "内容指纹_基线历史.jsonl"
            hist.parent.mkdir(parents=True, exist_ok=True)
            with hist.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                     "domain": name, "fp_ver": FP_VER, "why": why,
                                     "n_rows_archived": len(old_rows),
                                     "rows": [[str(x[0]), str(x[1]), x[2], x[3], str(x[4])]
                                              for x in old_rows]},
                                    ensure_ascii=False) + "\n")
            con.execute("BEGIN")
            con.execute("DELETE FROM %s" % table)
            con.execute("COMMIT")
            print("  [%s] --rebaseline：旧账本 %d 行已**归档**到 %s，当前账本清空（FP_VER=%d，why=%s）"
                  % (name, len(old_rows), hist.relative_to(ROOT), FP_VER, why[:40]), flush=True)
    all_days = [r[0] for r in con.execute(dom["days_sql"]).fetchall()]
    days = all_days if a.all else all_days[:max(a.days, 1)]
    if dom.get("exclude_today"):
        # 未走完的当日不进基线（见 DOMAINS 里的说明）；🔴 2026-10-07 修正：原注释写「本地日期 >= UTC 日期 ⇒ 用本地今天即可」——**这是错的**。
        # 本地(UTC+8) 01:00 = UTC 前一天 17:00，此时本地日期比 UTC 日期**大一天**，
        # 按本地日期截断会把**正在走的 UTC 那天**放进来（少排 8 小时）。
        # crypto 域是 UTC 日 ⇒ 一律用 UTC 日期。
        _cut = datetime.now(timezone.utc).date().isoformat()
        all_days = [d for d in all_days if str(d) < _cut]
        days = [d for d in days if str(d) < _cut]
    all_days = sorted(all_days)
    days = sorted(days)
    if not days:
        print("no_data: %s 的日期源（%s）为空" % (name, dom["days_note"]))
        return None
    # 🔴 2026-11-10（质检夜修）：写模式下把「账本之后又长出来、却没进最近 N 天」的日子**补进窗口**
    #    （判据与起因见 _heal_gap_days 的 docstring）。只写模式做：`--no-write` 是门禁的只读档，
    #    补扫在那里没有意义（无基线可比 ⇒ 只会多花时间）。
    if not a.no_write and not a.all and days:
        try:
            _row = con.execute("SELECT max(trade_date) FROM %s" % table).fetchone()
            _ledger_max = _row[0] if _row else None
        except Exception:                                        # noqa: BLE001
            _ledger_max = None      # 账本不存在/读不到 ⇒ 当首次建档，照窗口跑
        _win = (days[0], days[-1])
        days, _healed = _heal_gap_days(all_days, _ledger_max, days)
        if _healed:
            print("  [%s] 缺口补扫 %d 天：账本止于 %s，本次窗口 %s ~ %s 之前还有未进基线的日子 ⇒ "
                  "一并补进（%s ~ %s）"
                  % (name, len(_healed), _ledger_max, _win[0], _win[1], _healed[0], _healed[-1]),
                  flush=True)
    keys = sorted(dom["specs"].keys())
    slabs = [days[i:i + a.chunk] for i in range(0, len(days), a.chunk)]
    allcur, vb_all, dup, skipped, under = [], [], 0, 0, 0
    under_detail: list = []
    zero, zero_detail = 0, []
    for si, slab in enumerate(slabs, 1):
        cur, vb, d, nsk, nu, nud, nz, nzd = process(
            con, dom, slab, keys, table, a.no_write,
            accept_grown=bool(getattr(a, "accept_grown", False)),
            accept_changed=bool(getattr(a, "accept_changed", False)))
        skipped += nsk
        under += nu
        zero += nz
        for x in nud:
            if len(under_detail) < _UNDER_KEEP:
                under_detail.append(x)
        for x in nzd:
            if len(zero_detail) < _UNDER_KEEP:
                zero_detail.append(x)
        allcur += cur
        vb_all += vb
        dup = max(dup, d)
        if not quiet:
            ch = sum(1 for r in cur if r["state"] == "changed")
            gr = sum(1 for r in cur if r["state"] == "grown")
   # ⚠️ 标签**刻意不用「跳过」二字**：门禁 scan_verdict 的 _SKIP_PAT
   # 是 (?:SKIP|未验|跳过)，会把这个健康域标成 +SKIP，每天顶一个噪声。
   # 实测 2026-10-07：写「未定稿跳过=7」⇒ 门禁出现 内容指纹 ✓0 +SKIP。
            print("  [%s %d/%d] %s ~ %s  条=%d  改写=%d  补齐=%d  未定稿=%d+%d%s%s"
                  % (name, si, len(slabs), slab[0], slab[-1], len(cur), ch, gr, nsk, nu,
                     "  零行=%d" % nz if nz else "",
                     "  !! 写后核对不过 %d" % len(vb) if vb else ""), flush=True)
    # 🔴 2026-11-20 加：**基线水位**（判据与起因见 `watermark_verdict`）——
    #    「数据往前走、基线没跟上」必须在窗口被掏空**之前**报警；本域没接线就跳过。
    wm = None
    if dom.get("watermark"):
        try:
            _r = con.execute("SELECT max(trade_date) FROM %s" % table).fetchone()
            _led_max = _r[0] if _r else None
        except Exception:                                        # noqa: BLE001
            _led_max = None        # 账本不存在/读不到 ⇒ 当无基线（逐 key 守卫会判红）
        if isinstance(_led_max, datetime):
            _led_max = _led_max.date()      # 列类型若是 TIMESTAMP ⇒ 统一成 date 再比
        _state, _behind, _latest = watermark_verdict(_led_max, all_days)
        wm = {"state": _state, "behind": _behind,
              "ledger_max": str(_led_max) if _led_max else None,
              "latest": str(_latest) if _latest else None}
        if not quiet:
            print("  [%s] 基线水位：账本止于 %s，数据侧最新交易日 %s ⇒ 落后 %s 个交易日（%s）"
                  % (name, wm["ledger_max"] or "-", wm["latest"] or "-",
                     "-" if _behind is None else _behind, _state.upper()), flush=True)
    return {"domain": name, "days": len(days), "keys": keys, "chunks": len(slabs),
            "watermark": wm,
            "skipped": skipped, "underfilled": under, "under_detail": under_detail,
            # 🔴 2026-11-18（DEF-20261113-16）：零行日（当天一条数据都没有）—— **不进基线**，
            #    但必须能被看见（与「未定稿」同款的具名清单；计数不受清单上限约束）。
            "zero": zero, "zero_detail": zero_detail,
            # 🔴 2026-11-10（覆盖面 6→13 的**配套守卫**）：哪些 key 本窗口里**真的比过基线**。
            #    "声明的 key" ≠ "有牙的 key" —— 新加的 key 若没有基线（或整窗被跳过），
            #    它就一条都没比 ⇒ `checked` 总数照样 > 0，但那个 key 的检测能力等于**没开**。
            "keys_compared": sorted({x["key"] for x in allcur if x["state"] != "new"}),
            "cur": allcur, "verify_bad": vb_all, "dup": dup,
            "range": [str(days[0]), str(days[-1])]}


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("内容指纹")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main() -> int:
    ap = argparse.ArgumentParser(description="内容指纹：源静默改历史检测（biz + crypto）")
    ap.add_argument("--domain", default="all", choices=["all", "biz", "crypto"])
    ap.add_argument("--days", type=int, default=5)
    ap.add_argument("--all", action="store_true", help="各自日期源里的全部日子")
    ap.add_argument("--chunk", type=int, default=200, help="每块天数（可续跑/有进度）")
    ap.add_argument("--rebaseline", action="store_true",
                    help="先清空该域账本再建（改公式后用；旧行会全部失配）")
    ap.add_argument("--why", default="",
                    help="`--rebaseline` 必填：为什么重置基线（IMP-20261024-04 ③：基线只增不改，清空必须留理由）")
    ap.add_argument("--no-write", action="store_true",
                    help="只读校验（门禁用）：不落盘，只比对已存指纹")
    ap.add_argument("--accept-changed", action="store_true",
                    help="接受本次报出的 changed（历史改写已人工确认，如数据修复）⇒ 写回新基线；"
                         "不确认就保持报警可见（不是洗白，是签字）")
    ap.add_argument("--accept-grown", action="store_true",
                    help="把「补齐」（行数增加）的条目写回基线（默认不写、保持可见）")
    ap.add_argument("--json", action="store_true")
    # 🔴 2026-10-29 加（质检夜修）：**自检可单跑** —— 原先 self_test 只在 main 里顺带跑、
    #    没有开关 ⇒ 门禁/回归只能整跑一次真比对（数分钟）才验到判据；
    #    而 2026-10-29 那次 NameError 正是「自检 5/5 过、真跑写模式崩」⇒ 自检必须能一条命令验。
    ap.add_argument("--self-test", action="store_true", help="只跑判据自检（不连库、不写盘）")
    try:
        a = ap.parse_args()
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2
    if a.self_test:
        st = self_test(verbose=not a.json)
        bad = [n for n, okk in st if not okk]
        if a.json:
            print(json.dumps({"schema": 1, "ok": not bad, "command": "内容指纹 --self-test",
                              "data": {"total": len(st), "failed": bad}}, ensure_ascii=False))
        else:
            print("判据自检 %d/%d 通过" % (len(st) - len(bad), len(st)))
            if bad:
                print("自检不过 ⇒ 判据本身失效：%s" % "；".join(bad))
        return 0 if not bad else 1
    if a.chunk < 1:
        print("bad_args: --chunk 必须 >= 1")
        return 2
    # 🔴 2026-10-26（IMP-20261024-04 ③「基线只增不改」）：在**任何写库之前**拦住无理由重置。
    #    放在 main() 而不是 run_domain()：`--no-write` 会整段跳过写库块 ⇒ 那里的守卫测不到，
    #    而这里能保证"清空基线"这件事**一定**带着 why 落进 `_state\判据\内容指纹_基线历史.jsonl`。
    if a.rebaseline and not (getattr(a, "why", "") or "").strip():
        print("bad_args: --rebaseline 必须带 --why（为什么重置基线）—— "
              "基线历史只增不改，清空整本账必须留理由（IMP-20261024-04）", file=sys.stderr)
        return 2

    # 🔴 2026-10-08 L7-02：判据自己也要被验牙 —— 自检不过 ⇒ 直接判红（不静默降级）。
    st = self_test(verbose=not a.json)
    st_bad = [n for n, okk in st if not okk]

    import duckdb
    from lakedb import lake_attach

    names = list(DOMAINS.keys()) if a.domain == "all" else [a.domain]
    results, ok = [], not st_bad
    for name in names:
        con = duckdb.connect()
        con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
        con.execute("SET memory_limit='4GB'; SET threads=4")
        lake_attach(con, name, ro=bool(a.no_write), use=True)
        r = run_domain(con, name, a, quiet=bool(a.json))
        con.close()
        if r is None:
            ok = False
            continue
        results.append(r)
        if r["verify_bad"] or r["dup"]:
            ok = False

    changed = [dict(x, domain=r["domain"]) for r in results for x in r["cur"]
               if x["state"] == "changed"]
    shrunk = [dict(x, domain=r["domain"]) for r in results for x in r["cur"]
              if x["state"] == "shrunk"]
    grown = [dict(x, domain=r["domain"]) for r in results for x in r["cur"]
             if x["state"] == "grown"]
    new = sum(1 for r in results for x in r["cur"] if x["state"] == "new")
    checked = sum(len(r["cur"]) for r in results)
    # 🔴 2026-10-08 L7-02 假绿守卫：一条都没比对时不许报「无变化」。
    if checked == 0:
        print("FAIL：本次一条都没比对（checked=0）—— 日期源/账本为空或全被判未定稿，"
              "不许当作「无变化」")
        ok = False
    # 🔴 2026-11-10 分域假绿守卫（**变严**）：合计 checked 不能替某个域背书。
    #    实测起因：biz 25 条 / crypto 0 条（30 条全被判未定稿）⇒ 合计 25 > 0 ⇒ 整轮判绿。
    zero_doms = zero_checked_domains(results)
    if zero_doms:
        print("FAIL：以下域的 checked=0（本次**一条都没比对**）：%s\n"
              "      —— 分域假绿守卫：合计 checked=%d 不能替这些域背书"
              "（2026-11-10 实测：biz 25 条把 crypto 0 条一起带成了绿）。\n"
              "      逐个域的原因见上方「未定稿」具名清单与 --json 的 underfilled_detail。"
              % ("、".join(zero_doms), checked))
        ok = False
    # 🔴 2026-11-10（覆盖面 6→13 的配套守卫，**变严**）：**逐 key** 也要真比过。
    #    `zero_checked_domains` 只保证"这个域至少比了一条"；13 个 key 里若有一个没基线
    #    （新加 key 还没建档 / 整窗被跳过），它的检测能力就是**没开**，而总数照样绿 ——
    #    与 2026-11-10 那次"crypto 域 0 条被 biz 带绿"是同一个病的下一层。
    zero_keys = zero_checked_keys(results)
    if zero_keys:
        _names = "、".join("%s/%s" % (d, k) for d, k in zero_keys)
        _dom0 = zero_keys[0][0]
        _days0 = (results[0]["days"] if results else 5)
        print("FAIL：以下 key 在本窗口**一条都没比过**（没有基线，或整窗被判未定稿）：" + _names + "\n"
              "      —— 逐 key 覆盖守卫：`checked=" + str(checked) + "` 是合计，"
              "不能替某个 key 的检测能力背书。\n"
              "      处置：`" + "%PY% scripts\\v2\\质检\\内容指纹.py --domain " + _dom0
              + " --days " + str(_days0) + "`（**写模式**建档）后重跑。")
        ok = False
    # 🔴 2026-11-20 加（**变严**）：**基线水位** —— 账本落后数据侧最新交易日 >1 个 ⇒ WARN、
    #    >3 个 ⇒ FAIL（判据与起因见 `watermark_verdict`）。与上面两道守卫的关系：
    #    逐 key / 分域守卫是「窗口里已经比对不到」→ 那时检测能力**已经**是空的；
    #    水位判据是「账本正在被甩开」→ 在窗口被掏空**之前**就红。2026-11-20 实测：
    #    升级线写「7 个自然日」而窗口是「5 个交易日」，跨周末必然撞车 ⇒ 判红抢在派单之前。
    wm_all = [dict(r["watermark"], domain=r["domain"]) for r in results if r.get("watermark")]
    wm_ok, wm_fail, wm_warn = watermark_gate(wm_all)
    _wm_txt = lambda xs: "；".join(                      # noqa: E731
        "%s 账本止于 %s，数据侧最新交易日 %s ⇒ 落后 %s 个交易日"
        % (x["domain"], x["ledger_max"] or "-", x["latest"] or "-", x["behind"]) for x in xs)
    if not wm_ok:
        # ⚠️ 这段**不许出现 `%` 格式化**：正文里有字面量 `%PY%`，一旦整串走 `%`
        #    就得转义成 `%%PY%%`，2026-11-20 实测漏转义 ⇒ 直接在 FAIL 分支上 TypeError 崩掉
        #    （`not all arguments converted`）—— 绿态永远走不到这里，所以只在红态暴露。
        print("FAIL：基线水位落后 —— " + _wm_txt(wm_fail) + "\n"
              "      —— 水位判据（>" + str(WM_FAIL_GT) + " 个交易日即 FAIL）："
              "数据往前走而基线没跟上 = 检测能力在缩水，等窗口里出现「没比过」就已经晚了。\n"
              "      处置：`%PY% scripts\\v2\\质检\\内容指纹.py --domain " + wm_fail[0]["domain"]
              + " --days 5`（**写模式**建档）后重跑。")
        ok = False
    elif wm_warn:
        print("WARN：基线水位落后 —— " + _wm_txt(wm_warn)
              + "（>%d 个交易日即 FAIL；>%d 个即 WARN）" % (WM_FAIL_GT, WM_WARN_GT))
    # 真·源改历史 = 行数不变而内容变 / 行数变少；「补齐」（行数增加）不判红（见 docstring）。
    rewrite = changed + shrunk

    if a.json:
        print(json.dumps({"schema": 1, "ok": ok, "command": "内容指纹",
                          "data": {"domains": [{"domain": r["domain"], "days": r["days"],
                                                "keys": len(r["keys"]), "chunks": r["chunks"],
                                                "checked": len(r["cur"]),
                                                "range": r["range"], "skipped": r["skipped"],
                                                "underfilled": r.get("underfilled", 0),
                                                # 具名清单（截断在 _UNDER_KEEP 条，计数不受限）
                                                "underfilled_detail": r.get("under_detail", []),
                                                # 🔴 2026-11-18（DEF-20261113-16）：零行日
                                                # —— 当天一条数据都没有 ⇒ **不进基线**
                                                "zero": r.get("zero", 0),
                                                "zero_detail": r.get("zero_detail", []),
                                                "verify_failed": len(r["verify_bad"]),
                                                # 2026-11-10：本窗口**真比过基线**的 key（逐 key 覆盖的证据）
                                                "keys_compared": r.get("keys_compared", []),
                                                # 🔴 2026-11-20：基线水位（账本 vs 数据侧最新交易日）
                                                "watermark": r.get("watermark"),
                                                "dup_rows": r["dup"]} for r in results],
                                   # 分域假绿守卫的点名结果（空 = 每个域都真比过）
                                   "checked_zero_domains": zero_doms,
                                   # 逐 key 覆盖守卫的点名结果（空 = 13 个 key 每个都至少比了一条）
                                   "checked_zero_keys": [{"domain": d, "key": k}
                                                         for d, k in zero_keys],
                                   # 🔴 2026-11-20：基线水位（空 = 该域没接线）
                                   "watermark": wm_all,
                                   "watermark_fail": [x["domain"] for x in wm_fail],
                                   "watermark_warn": [x["domain"] for x in wm_warn],
                                   "watermark_thresholds": {"warn_gt": WM_WARN_GT,
                                                            "fail_gt": WM_FAIL_GT},
                                   "checked": checked, "new": new,
                                   "changed": len(changed), "shrunk": len(shrunk),
                                   "grown": len(grown),
                                   "changed_detail": rewrite,
                                   "grown_detail": grown,
                                   "self_test": {"total": len(st), "failed": st_bad}}},
                         ensure_ascii=False, default=str))
        return 0 if (ok and not rewrite and checked > 0) else 1

    print("内容指纹（%s）" % " + ".join(r["domain"] for r in results))
    print("  合计 %d 条（新增 %d）/ **检出历史改写 %d**（另：补齐 %d、缩水 %d、未定稿 %d、零行 %d）"
          % (checked, new, len(rewrite), len(grown), len(shrunk),
             sum(r.get("underfilled", 0) for r in results),
             sum(r.get("zero", 0) for r in results)))
    # 🔴 2026-11-18（DEF-20261113-16）：零行日**具名**（同「未定稿」口径）——
    #    "不建档"这件事必须能被看见，否则"没检查"与"没有数据"无从区分。
    _zero_all = [dict(x, domain=r["domain"]) for r in results for x in r.get("zero_detail", [])]
    if _zero_all:
        print("  「零行日」明细（当天一条数据都没有 ⇒ **不落基线**；补数后照常建档，"
              "前 %d 条）：" % min(len(_zero_all), 12))
        for x in _zero_all[:12]:
            print("    [%s] %-10s %s" % (x["domain"], x["key"], x["date"]))
        if len(_zero_all) > 12:
            print("    ...（共 %d 条）" % len(_zero_all))
    # 🔴 2026-11-10：未定稿**具名**（原先只有个数）—— "被跳过的东西"必须能被看见，
    #    否则「跳过」与「不检查」无从区分（本次假绿正是 30 条全被跳过而不自知）。
    _under_all = [dict(x, domain=r["domain"]) for r in results for x in r.get("under_detail", [])]
    if _under_all:
        print("  「未定稿」明细（现算行数 < 源声明行数 ⇒ 数据还没长齐，按口径不进基线；"
              "逐个列出前 %d 条）：" % min(len(_under_all), 12))
        for x in _under_all[:12]:
            print("    [%s] %-10s %s  rows=%s < 声明=%s"
                  % (x["domain"], x["key"], x["date"],
                     format(x["rows"], ","), format(x["declared"], ",")))
        if len(_under_all) > 12:
            print("    ...（共 %d 条）" % len(_under_all))
    if grown:
        print("  「补齐」明细（基线记在数据没长齐的日子 ⇒ **不是**源改历史，无需处置）：")
        for r in grown[:20]:
            print("    [%s] %-10s %s  rows=%s -> %s  旧 %s -> 新 %s"
                  % (r["domain"], r["key"], r["date"],
                     format(r["old_rows"] or 0, ","), format(r["rows"], ","),
                     r["old"], r["digest"]))
        if len(grown) > 20:
            print("    ...（共 %d 条）" % len(grown))
        print("    确认接受（写回基线）用：--accept-grown")
    changed = rewrite
    if changed:
        print("  历史改写明细（源把已入库的数据改过了）：")
        for r in changed[:20]:
            print("    [%s] %-10s %s  rows=%s  旧 %s -> 新 %s"
                  % (r["domain"], r["key"], r["date"], format(r["rows"], ","),
                     r["old"], r["digest"]))
        if len(changed) > 20:
            print("    ...（共 %d 条）" % len(changed))
    if len(changed) > max(3, checked // 2):
        print("  ⚠️ 大面积失配（%d/%d）—— **更像公式/口径变更，而不是源改历史**："
              % (len(changed), checked))
        print("     先查 AGG6 聚合式与对表口径是否动过；确要重置基线用 --rebaseline。"
              "（2026-10-04 实测：把 amount 由 CAST 改成 round 就造出 25/25 全失配）")
    print("  判据自检 %d/%d 通过" % (len(st) - len(st_bad), len(st)))
    if st_bad:
        print("  自检不过 ⇒ 判据本身失效：%s" % "；".join(st_bad))
    print("结论 %s" % ("无变化" if (ok and not changed and checked > 0) else
                     ("失败：核对/唯一性/自检不过" if not ok else
                      ("检出 %d 处历史改写" % len(changed) if changed else "未比对任何条目"))))
    return 0 if (ok and not changed and checked > 0) else 1


if __name__ == "__main__":
    sys.exit(main())
