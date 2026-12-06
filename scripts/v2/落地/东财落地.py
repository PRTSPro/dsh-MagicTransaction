# -*- coding: utf-8 -*-
r"""东财数据中心落地（龙虎榜 / 两融 / 大宗 / 解禁 / 股东户数 / 分红）—— 表族一次拉齐。

## 来源与移植说明（2026-10-12）

移植自 CHESHI 的 \`quant_db/collect/eastmoney.py\` + \`quant_db/common/eastmoney.py\`
（a-stock-data 系端点）。**先核对原版，再本地化**——原版有四处会在本仓造成静默错误：

| 原版 | 问题 | 本仓 |
|:--|:--|:--|
| \`except Exception: pass; return []\` | 网络错/限流/报表改名一律变成「空数据」**无任何信号** | fail loudly（抛 \`EmError\`，带 API message） |
| 只取单页（callers 给 page_size 但不翻页） | 全市场两融单日 **4,455 行**，原版只留首页 ⇒ **静默截断** | 按 \`result.pages\` 翻页 + 行数对账（\`rows == count\`） |
| \`/10000\` 转「万元」 | 本仓口径统一**元**（amount/成交额都是元） | 原样保留元；不除 |
| 无稳定排序 | 翻页时顺序不稳 ⇒ 可能重复/漏行 | 显式排序列 + 拉全后按主键去重断言 |

🔴 **实测的 API 陷阱**（必须先知道，否则翻页逻辑必错）：
- **「空结果」与「翻页越界」返回完全一样**（\`success=False, message="返回数据为空"\`）
  ⇒ 只能靠**首页的 \`count\`/\`pages\`** 判断"这一天真没数据"还是"页码越界"；
- 报表名写错是**可区分**的：\`message="报表配置不存在,RPT_XXX"\`；
- \`pageSize\` 上限实测 1000 可用（本脚本用 500），单页 0.1~0.4s ⇒ 一个全市场日耗时秒级。

## 表与账本（都落在业务层 \`ducklake\`，不新增 lake ⇒ 无需改 Rust 注册表）

| 表 | 内容 | 主键 |
|:--|:--|:--|
| \`biz.em_lhb\` | 龙虎榜明细（含上榜原因/席位家数/资金） | (trade_date, ts_code, trade_id) |
| \`biz.em_margin\` | 两融明细（融资余额/买入/偿还/融券…） | (trade_date, ts_code) |
| \`biz.em_block\` | 大宗交易（成交价/折溢价/买卖营业部） | (trade_date, ts_code, deal_price, deal_volume) |
| \`biz.em_lockup\` | 限售解禁（按解禁日；**未来事件**） | (free_date, ts_code, shares_type) |
| \`biz.em_holder\` | 股东户数（按报告期） | (end_date, ts_code) |
| \`biz.em_dividend\` | 分红送转（按除权除息日） | (ex_date, ts_code, notice_date) |
| \`biz.em_import_log\` | 幂等账本：dataset × 批次键 → 状态/行数/API 声明量/时刻 | — |

## 原始层（2026-10-13 老板指示：进 lake 的数据必须先落源原样字节）

落点：\`D:/A-data/raw/eastmoney\\<请求作用域末日>\\<dataset>.gz\`（载荷 = HTTP 响应
**原样字节**，gzip 只是容器；\`原始层.read()\` 读回逐字节等于源响应）。

- **为什么文件名是 \`<dataset>\` 而不是 \`<dataset>_<date>\`**：原始层目录已经按日落
  （\`raw\\<域>\\<日>\\\`），"日"在**目录**上；文件名再带一次日会多一层同义反复，且
  \`--start --end\` 跨日批次没有唯一"数据日"。**请求范围**（含 filter 串）在 \`.meta\`
  的 \`params.scope\` / \`params.filter\` 与索引 \`note\` 里留全，可完整回放。
- **日期口径** = \`run_batch\` 实际请求区间的**末日**（= 账本 \`batch_key\` 右端）：
  日频族（估值/龙虎榜/两融/大宗）就是那个交易日；窗口族（解禁 +90 天、股东户数 -120 天）
  是"这次请求覆盖到的最后一天"。
- **分页合并**：一个数据集一次批次的**所有页**在作用域退出时合并成**一个 JSON 数组**
  （\`[<页1原文>,<页2原文>,…]\`）。⚠️ 逐页落盘会互相覆盖、**静默丢第一页** —— 这是
  \`_cryptosrc\` 2026-10-13 的实测教训，\`_原始层助手\` 沿用同一语义。
- 关掉：\`--no-raw\` 或 \`ADATA_RAW_LAYER=0\`（只影响落盘，取数照常）。落盘失败**不阻断取数**。

## 🔴 2026-10-23 修：台账 \`ok 0 0 0\` 与跨日分页重复（缺陷单 DEF-20261021-05）

实测（**生产同款 HTTP 栈**；证据 \`工作区\\缺陷单清理_20261023\\em-source_probe*.log\`）：

- 四族的**单日请求本身是好用的**（10-09 / 10-20 / 10-21 / 10-22 都取得到全量）；
  只有 **请求日 == 取数日**时返回 \`success=false / code=9201 / "返回数据为空"\` ——
  源侧 **T 日数据 T 日盘后**才发布，而日更/补拉链在 **03:44** 用 \`--date <今天>\` 请求当天
  ⇒ **必然取空**。旧实现把空应答当成功（\`status="ok" if recs or api_count == 0\`）、且照落
  原始层 ⇒ 台账 \`ok 0 0 0\` + \`raw\\eastmoney\\<今天>\\<族>.gz\` 是个 89 字节的空壳
  ⇒ 「原始层有文件」被当成新鲜证据，掩盖湖里 8 个交易日的空洞（**假绿**）。
- **跨日区间的分页会重叠**（\`sortColumns\` 只有一个日期列 ⇒ 同一天的行在翻页之间顺序不稳，
  p1 与 p2 出现相同的 \`(日期,证券代码)\`）：一次 \`--start 10-13 --end 10-21\` 取回 26,787 行，
  去重后只剩 3,000 组唯一键，主键守卫当场 rc=3（**它是对的，不许放宽**）。
  而**单日**翻页是干净的（valuation 5,575 / margin 4,481 行，去重后 == 接口声明 count）。

处置（三条，**都不放宽任何校验**）：
1. **日频族跨多日 ⇒ 逐交易日单日循环**（每天一份原始层 + 一条账本），不再做跨日分页（\`_split_days\`）；
2. **空应答/失败应答不落原始层**（\`_DataOnlySink\` 闸门），台账记 \`empty\` 而不是 \`ok\`
   （\`_ledger_status\`）；请求日「不是交易日 或 ≥ 今天」且取空时**回退到上一交易日**重取一次
   （\`_day_candidates\`）—— **过去的工作日取空 = 真缺口，不回退**，不许把源侧缺数据洗成"取到了前一天"；
3. 落盘前按**主键**对 \`api_count\` 做完整性核对（\`_assert_complete\`）：分页丢行/重叠当场 fail loudly
   （\`allow_dup_keys\` 的族除外 —— 大宗交易无自然键）。

跑法::

    %PY% scripts\v2\落地\东财落地.py --self-test
    %PY% scripts\v2\落地\东财落地.py --date 2026-10-09                 # 六族全拉（解禁/户数按窗口）
    %PY% scripts\v2\落地\东财落地.py --dry-run --date 2026-10-09        # 只出计划（不写湖/不落原始层/不落文件）
    %PY% scripts\v2\落地\东财落地.py --dataset lhb,margin --start 20261008 --end 20261009
    %PY% scripts\v2\落地\东财落地.py --status
    %PY% scripts\v2\落地\东财落地.py --verify                        # 账本 vs 实存对账（不拉数）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta
from typing import Any

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, r"E:\A-data\scripts\v2\落地")     # `_原始层助手` 与落地脚本同目录
from _原始层助手 import raw_scope, set_raw, raw_state            # noqa: E402
from _cli import _w as _disp_w          # 显示宽度（东亚宽字符算 2；硬性约定三），与 _cli 同源
from _cli import emit_envelope  # 2026-12-01（DEF-20261110-37）：envelope 只许一份实现；2026-12-06 起不许起别名（判据按 AST 名认）
from 宽度 import ljust as _wljust, rjust as _wrjust  # noqa: E402  中文列按显示宽度补位（DEF-20261110-78）

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36"
API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
PAGE_SIZE = 500
RETRY = 3
RETRY_WAIT = 1.5
# 🔴 限速（2026-10-12）：free-source-data 技能记的源级实测是「**>5/s、200/分会封 IP**，
# 必须串行限速 1s+」。原版 CHESHI 客户端**完全没有限速**（按个股循环调用 ⇒ 必封），
# 本仓按日更批量的真实请求量（六族 ≈ 60 次请求）设 1.0s 间隔 ⇒ 单批约 1 分钟。
MIN_INTERVAL = 1.0
_LAST_REQ = [0.0]

#: 日频族「请求日取空 ⇒ 回退上一交易日」开关（`--no-auto-prev` 关；严格复现/对拍时关掉）。
#: 用 list 而不是 global 标量，是为了让 `set_auto_prev` 能在不引入 `global` 的前提下改它
#: （本文件的既有风格：`MIN_INTERVAL` 由 `set_interval` 写）。
_AUTO_PREV = [True]


def set_interval(sec: float) -> None:
    """调整请求间隔（对拍/离线自检可设 0；日更批量保持 ≥1s）。"""
    global MIN_INTERVAL
    MIN_INTERVAL = float(sec)


def set_auto_prev(enabled: bool) -> None:
    """开关「请求日取空则回退一个交易日」（只影响日频族；见模块头 2026-10-23 段）。"""
    _AUTO_PREV[0] = bool(enabled)


class EmError(RuntimeError):
    """东财接口/落地错误（一律 fail loudly，不返回空数据）。"""


def _iso(d: str) -> str:
    """YYYYMMDD / YYYY-MM-DD → YYYY-MM-DD。"""
    s = str(d).replace("-", "").strip()
    if len(s) != 8 or not s.isdigit():
        raise EmError(f"bad_args: 日期须为 YYYYMMDD，得到 {d!r}")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def _pad(s: str, width: int, right: bool = False) -> str:
    """按**显示宽度**补位（中文/全角算 2 —— 硬性约定三：不能用 len() 对齐中文列）。"""
    gap = " " * max(0, width - _disp_w(s))
    return gap + s if right else s + gap


# ══════════════════════════════════════════════════════════════════
# 请求日解析 / 逐日拆分（2026-10-23，DEF-20261021-05）
# ══════════════════════════════════════════════════════════════════

_CAL: dict[str, Any] = {"days": None}


def _trading_days() -> list[str]:
    """交易日列表（`YYYYMMDD` 升序）；日历不可用 ⇒ `[]`（调用方据此**不做任何猜测**）。"""
    if _CAL["days"] is None:
        try:
            from 交易日历 import read_calendar, open_days
            _CAL["days"] = [str(d) for d in open_days(read_calendar())]
        except Exception:                                    # noqa: BLE001
            _CAL["days"] = []
    return _CAL["days"]


def _is_trading_day(day: str, trading: list[str] | None = None) -> bool:
    ds = _trading_days() if trading is None else trading
    return _iso(day).replace("-", "") in set(ds)


def _prev_trading_day(day: str, trading: list[str] | None = None) -> str | None:
    """`day` **之前**（严格小于）最近的交易日（ISO）；没有 / 日历不可用 ⇒ None。"""
    ds = _trading_days() if trading is None else trading
    d8 = _iso(day).replace("-", "")
    prev = [x for x in ds if x < d8]
    return _iso(prev[-1]) if prev else None


def _split_days(name: str, start: str, end: str, *,
                trading: list[str] | None = None) -> list[tuple[str, str]]:
    """把一次请求区间拆成**实际要跑的批次**：日频族跨多日 ⇒ 逐交易日；其余 ⇒ 原区间。

    🔴 为什么（DEF-20261021-05 实测）：跨日区间的分页会**重叠** —— `sortColumns` 只有一个
    日期列时，同一天的行在翻页之间顺序不稳（p1/p2 出现相同 `(日期,代码)`）；一次
    `10-13~10-21` 的请求取回 26,787 行、去重后只剩 3,000 组唯一键（既重复又缺失）。
    **单日**翻页是干净的 ⇒ 日更/补数一律走单日循环。
    ⚠️ 窗口族（解禁 `FREE_DATE` / 分红 `EX_DIVIDEND_DATE` / 户数 `END_DATE`）**不拆**：
    它们的日期列不是请求日，窗口本身就是语义的一部分（拆了会改写窗口 DELETE 范围）。
    """
    spec = DATASETS[name]
    s, e = _iso(start), _iso(end)
    if spec["mode"] != "day" or s == e:
        return [(s, e)]
    ds = _trading_days() if trading is None else trading
    if not ds:
        raise EmError(f"{name}: 日频族跨日请求要用交易日历拆分，但日历不可用 ⇒ 拒绝猜")
    days = [d for d in ds if s.replace("-", "") <= d <= e.replace("-", "")]
    if not days:
        raise EmError(f"{name}: 区间 {s}~{e} 内没有交易日（检查 --start/--end）")
    return [(_iso(d), _iso(d)) for d in days]


def _day_candidates(name: str, day: str, *, today: str | None = None,
                    trading: list[str] | None = None) -> list[str]:
    """日频族「单日请求」的候选序列：`[请求日]`，或 `[请求日, 上一交易日]`。

    回退条件（两条都要成立才回退 —— **不许把源侧缺数据洗成"取到了前一天"**）：
      · 请求日**不是交易日**，或 **请求日 ≥ 今天**（源侧 T 日数据 T 日盘后才发布，而日更/
        补拉链在 03:44 用 `--date <今天>` 请求当天 ⇒ 必然取空，实测见模块头）；
      · 由调用方在**首个候选真的取空之后**才启用（不是无条件回退）。
    过去的工作日取空 ⇒ 只返回 `[请求日]`：那是真缺口，记账 `empty` 并让判据判红。
    """
    spec = DATASETS[name]
    d = _iso(day)
    out = [d]
    if spec["mode"] != "day" or not _AUTO_PREV[0]:
        return out
    t = _iso(today) if today else _iso(date.today())
    if _is_trading_day(d, trading) and d < t:
        return out                       # 过去的工作日：取空就是真缺口，不许回退
    p = _prev_trading_day(d, trading)
    if p and p != d:
        out.append(p)
    return out


def _ledger_status(recs: list, api_count: int) -> str:
    """账本状态：**只有真落了行才是 `ok`**（`api_count` 不参与判断）。

    🔴 旧实现是 `"ok" if recs or api_count == 0 else "empty"` —— 把"源返回空"记成 `ok`
    （`ok 0 0 0` 从 2026-10-13 连到 10-23，人和判据都以为"成功了只是没数据"），
    这是 DEF-20261021-05 假绿的源头之一。语义回归见 `--self-test`。
    """
    return "ok" if recs else "empty"


def _publish_lag(name: str) -> int:
    """该族源侧发布滞后（天）：0 = 当日盘后即有；1 = T 日数据 T+1 才发布。"""
    return int(DATASETS[name].get("publish_lag_days") or 0)


def _not_published_yet(name: str, day: str, *, today: str | None = None) -> bool:
    """该族该日的数据**是否还没到源侧发布窗口**（⇒ 取空只能说明"未发布"）。

    🔴 为什么需要（2026-11-06 实测，DEF 见 `工作区\\东财KE-20261106\\报告.md` §5.1 / §8、
    本轮复核 `工作区\\东财两融_20261106\\报告.md`）：
    两融 **T 日数据 T+1 才发布**。实测窗口（2026-11-06 直接探源，生产同款 HTTP 栈）：
    11-05 那份在 `2026-11-06 03:45:56` 请求 → `code=9201 返回数据为空`（89 字节空壳）、
    `2026-11-06 09:50` 再请求 → **4,487 行**；11-06（当天）09:50 仍 0 行 ⇒ 发布发生在
    **T+1 凌晨~盘中之间**。
    ⚠️ 台账里 "11-02 批 11-03 18:35 落 / 11-03 批 11-04 17:33 落 / 11-04 批 11-05 17:34 落"
    是**我们 17:00 那趟第一次去取它的时刻**，不是源侧发布时刻 —— 旧注释把这串落库时刻
    当成了发布窗口，2026-11-06 09:50 探源纠正（15:00 收盘时刻之类的推断都没有依据）。
    而**请求"今天"的链有两条**（都不看该族发布滞后）：
      · `日更机械.py::STEPS` 的 `6d` —— 17:00 那趟，`--date {day}` = 当天；
      · `原始层规则.py:485` 的补拉 —— 03:3x 那趟，`--dataset <族> --date <今天>`
        （`补拉原始层.py::run_domain` 里 `end = date.today()`，硬编码"今天"）。
    ⇒ 两趟请求"今天"时**必然取空**；旧实现把这条"必然取空"记成 `status='empty'` 批，
    与前一天（当天 17:00 那趟之前也是 empty）连成「连续空批 2 个交易日」⇒ 「东财质检」A7
    每天 **03:46~17:34 结构性假红** ⇒ DEF-20261026-23 ⑥.1「连续 3 天全量档全绿」物理不可达。

    ⚠️ 为什么不能"改记 `status='pending'` 行"：A7 判空是按 **rows==0**、**不看 status**
    （`东财质检.py::empty_runs` 的设计 —— 防"空批记成 ok"），pending 行照样被计数
    ⇒ **不改判据的唯一落地侧解法 = 这类"未发布日"批次根本不写台账行**
    （事实仍在 logs / 人读输出 / 下一趟的补落里，不静默）：
      · 请求日 **≥ 今天** ⇒ 该日数据不可能已发布 ⇒ **不写批**（"未发布"≠"源声明 0 行"）；
      · 请求日 **< 今天** 且取空 ⇒ 仍写 `empty`（那是**真缺口**，判据该红就红）。
    ⚠️ 作用域只有 `publish_lag_days > 0` 的族（**现仅 margin**）：valuation/lhb/block 的
    T+1 数据次日凌晨前已发布（实测 03:45 能取到 T-1），当日的单条 empty 不会与前一天连坐，
    语义保持原样（不动别的族）。
    """
    if not _publish_lag(name):
        return False
    d = _iso(day)
    t = _iso(today) if today else _iso(date.today())
    return d >= t


def _ledger_status_with_raw(recs: list, api_count: int,
                            raw_info: dict | None) -> tuple[str, str]:
    """账本状态 + **原始层写失败降级**（DEF-20261024-01）→ `(status, 降级说明或 "")`。

    · 原始层落盘失败数 > 0 且湖里**有行** ⇒ `partial`（该日进湖成功、但不可从原始层重建）；
    · 其余一律沿用 `_ledger_status`（`ok` / `empty`），**不因为原始层而把有数据说成没数据**。
    """
    status = _ledger_status(recs, api_count)
    n_failed = int(((raw_info or {}).get("failed") or 0))
    if recs and n_failed > 0:
        return "partial", (f"🔴 原始层写失败 {n_failed} 个分片 ⇒ 该日不可从原始层重建"
                           "（lake 有数据、原始层缺字节）")
    return status, ""


def _empty_reason(r: Any) -> str | None:
    """响应体是否「空壳」：返回理由字符串；不是空壳 ⇒ None。

    空壳两种形态：`success=false`（未发布的日子实测就是
    `{"version":null,"result":null,"success":false,"message":"返回数据为空","code":9201}`）
    与 `success=true` 但 `result.data` 为空（页码越界等）。
    解析不出的响应**不判空壳**（交给 `fetch()` 的 fail loudly）。
    """
    try:
        d = r.json()
    except Exception:                                        # noqa: BLE001
        return None
    if not isinstance(d, dict):
        return None
    if d.get("success") is False:
        return f"success=false code={d.get('code')} message={d.get('message')}"
    res = d.get("result")
    if not isinstance(res, dict) or not (res.get("data") or []):
        return "result.data 为空（rows=0）"
    return None


class _DataOnlySink:
    """原始层写入器的**空壳闸门**：只把「success=true 且带数据」的应答交出去。

    🔴 为什么（DEF-20261021-05）：原始层的口径是"源原样字节"，但**空壳字节不是数据** ——
    旧实现把 89 字节的 `{"success":false,...,"code":9201}` 照落成
    `raw\\eastmoney\\2026-10-20\\margin.gz` ⇒ 「原始层有文件」被当成新鲜证据，掩盖湖里
    8 个交易日的空洞（判据看到文件就判 ✓）。缺口改由 `质检\\东财质检.py` 的 A8
    （**读应答体**）与 `原始层质检.py` RW-1 判出。
    """

    def __init__(self, sink: Any):
        self._sink = sink
        self.dropped = 0
        self.reasons: list[str] = []

    def feed(self, r: Any, **kw: Any) -> None:
        why = _empty_reason(r)
        if why:
            self.dropped += 1
            if len(self.reasons) < 5:
                self.reasons.append(why)
            return
        self._sink.feed(r, **kw)

    @property
    def chunks(self) -> list:
        return list(getattr(self._sink, "chunks", []) or [])


# ── 数据集规格：报表名 / 过滤字段 / 拉取模式 / 列映射 / 主键 ──
# 列映射 = {api 字段: 本仓列}；未列的 api 字段不落盘（防无约束扩列）。
DATASETS: dict[str, dict[str, Any]] = {
    "valuation": {
        # 每日估值/股本（全市场 5,573 只，2026-10-09 实测）——**本仓此前最缺的一张表**：
        # FREE_SHARES_A 是流通 A 股股本（CYQ 筹码分布要 换手率 = 成交量/流通股本），
        # NOTLIMITED_MARKETCAP_A 是流通市值（市值中性化/规模因子），BOARD_NAME 是东财行业
        # （轻量行业分类；本仓此前无行业表），PE/PB/PS 补估值面。
        "report": "RPT_VALUEANALYSIS_DET", "mode": "day", "date_field": "TRADE_DATE",
        "sort": "TRADE_DATE", "table": "em_valuation",
        "keys": ["trade_date", "ts_code"],
        "cols": {
            "SECUCODE": "ts_code", "TRADE_DATE": "trade_date",
            "SECURITY_NAME_ABBR": "name", "BOARD_NAME": "industry",
            "CLOSE_PRICE": "close", "CHANGE_RATE": "pct_chg",
            "FREE_SHARES_A": "free_shares", "NOTLIMITED_MARKETCAP_A": "free_mcap",
            "TOTAL_SHARES": "total_shares", "TOTAL_MARKET_CAP": "total_mcap",
            "PE_TTM": "pe_ttm", "PE_LAR": "pe_lar", "PB_MRQ": "pb", "PS_TTM": "ps_ttm",
            "PCF_OCF_TTM": "pcf_ttm", "PEG_CAR": "peg",
        },
        "float": ["close", "pct_chg", "free_shares", "free_mcap", "total_shares", "total_mcap",
                  "pe_ttm", "pe_lar", "pb", "ps_ttm", "pcf_ttm", "peg"],
        "str": ["ts_code", "name", "industry"],
        "int": [],
        "date": ["trade_date"],
    },
    "lhb": {
        "report": "RPT_DAILYBILLBOARD_DETAILSNEW", "mode": "day", "date_field": "TRADE_DATE",
        "sort": "TRADE_DATE", "table": "em_lhb",
        "keys": ["trade_date", "ts_code", "trade_id"],
        "cols": {
            "SECUCODE": "ts_code", "TRADE_DATE": "trade_date", "TRADE_ID": "trade_id",
            "SECURITY_NAME_ABBR": "name", "CLOSE_PRICE": "close", "CHANGE_RATE": "pct_chg",
            "TURNOVERRATE": "turnover_rate", "BILLBOARD_NET_AMT": "net_amt",
            "BILLBOARD_BUY_AMT": "buy_amt", "BILLBOARD_SELL_AMT": "sell_amt",
            "BILLBOARD_DEAL_AMT": "deal_amt", "ACCUM_AMOUNT": "accum_amount",
            "DEAL_AMOUNT_RATIO": "deal_amt_ratio", "FREE_MARKET_CAP": "free_mcap",
            "EXPLANATION": "explain", "BUY_SEAT": "buy_seat", "SELL_SEAT": "sell_seat",
            "CHANGE_TYPE": "change_type",
        },
        "float": ["close", "pct_chg", "turnover_rate", "net_amt", "buy_amt", "sell_amt",
                  "deal_amt", "accum_amount", "deal_amt_ratio", "free_mcap"],
        "str": ["ts_code", "name", "explain", "change_type"],
        "int": ["trade_id", "buy_seat", "sell_seat"],
        "date": ["trade_date"],
    },
    "margin": {
        "report": "RPTA_WEB_RZRQ_GGMX", "mode": "day", "date_field": "DATE",
        "sort": "DATE", "table": "em_margin",
        # 🔴 2026-11-06：**源侧 T+1 发布**（探源实测：11-05 那份在 11-06 03:45 取不到、
        #    11-06 09:50 已可取 4,487 行；11-06 当天 09:50 仍 0 行）⇒ 请求日 = 今天时
        #    **必然取空**（详见 `_not_published_yet()` docstring 与
        #    `工作区\东财两融_20261106\报告.md`）。
        #    见 `_not_published_yet()`：这类"未发布日"的批**不写台账**（否则「东财质检」
        #    A7「连续空批」每天 03:46~17:34 结构性假红）。
        "publish_lag_days": 1,
        "keys": ["trade_date", "ts_code"],
        "cols": {
            "SECUCODE": "ts_code", "DATE": "trade_date", "SECNAME": "name", "MARKET": "market",
            "RZYE": "rzye", "RZMRE": "rzmre", "RZCHE": "rzche", "RQYE": "rqye",
            "RQMCL": "rqmcl", "RQCHL": "rqchl", "RZRQYE": "rzrqye", "RZYEZB": "rzyezb",
            "RZRQYECZ": "rzrqyecz", "SPJ": "close", "ZDF": "pct_chg", "SZ": "mcap",
            "RQYL": "rqyl", "KCB": "is_kcb",
        },
        "float": ["rzye", "rzmre", "rzche", "rqye", "rqmcl", "rqchl", "rzrqye", "rzyezb",
                  "rzrqyecz", "close", "pct_chg", "mcap", "rqyl"],
        "str": ["ts_code", "name", "market"],
        "int": ["is_kcb"],
        "date": ["trade_date"],
    },
    "block": {
        "report": "RPT_DATA_BLOCKTRADE", "mode": "day", "date_field": "TRADE_DATE",
        "sort": "TRADE_DATE", "table": "em_block",
        # 🔴 大宗交易**没有自然主键**（实测 2026-10-09：002717.SZ 一天 13 笔，
        #   同价同量的多笔靠**买卖营业部**区分，且同一对营业部也可能重复成交）
        #   ⇒ 幂等靠「按日区间 DELETE + 全量 INSERT」，键只作**重复度诊断**（不判红）。
        "keys": ["trade_date", "ts_code", "deal_price", "deal_volume", "buyer", "seller"],
        "allow_dup_keys": True,
        "cols": {
            "SECUCODE": "ts_code", "TRADE_DATE": "trade_date", "SECURITY_NAME_ABBR": "name",
            "DEAL_PRICE": "deal_price", "CLOSE_PRICE": "close", "PRE_CLOSE_PRICE": "pre_close",
            "PREMIUM_RATIO": "premium_ratio", "DEAL_VOLUME": "deal_volume",
            "DEAL_AMT": "deal_amt", "DISCOUNT_RATIO": "discount_ratio",
            "FREE_SHARES_RATIO": "free_shares_ratio", "BUYER_NAME": "buyer",
            "SELLER_NAME": "seller", "BUYER_CODE": "buyer_code", "CHANGE_RATE": "pct_chg",
        },
        "float": ["deal_price", "close", "pre_close", "premium_ratio", "deal_volume",
                  "deal_amt", "discount_ratio", "free_shares_ratio", "pct_chg"],
        "str": ["ts_code", "name", "buyer", "seller", "buyer_code"],
        "int": [],
        "date": ["trade_date"],
    },
    "lockup": {
        "report": "RPT_LIFT_STAGE", "mode": "window", "date_field": "FREE_DATE",
        "sort": "FREE_DATE", "table": "em_lockup", "days": 90,
        "keys": ["free_date", "ts_code", "shares_type"],
        "cols": {
            "SECUCODE": "ts_code", "FREE_DATE": "free_date", "SECURITY_NAME_ABBR": "name",
            "FREE_SHARES": "free_shares", "ABLE_FREE_SHARES": "able_free_shares",
            "CURRENT_FREE_SHARES": "current_free_shares", "LIFT_MARKET_CAP": "lift_mcap",
            "FREE_RATIO": "free_ratio", "TOTALSHARES_RATIO": "total_ratio",
            "FREE_SHARES_TYPE": "shares_type", "BATCH_HOLDER_NUM": "holder_num",
            "MARKET_TYPE": "market_type",
        },
        "float": ["free_shares", "able_free_shares", "current_free_shares", "lift_mcap",
                  "free_ratio", "total_ratio"],
        "str": ["ts_code", "name", "shares_type", "market_type"],
        "int": ["holder_num"],
        "date": ["free_date"],
    },
    "holder": {
        "report": "RPT_HOLDERNUMLATEST", "mode": "period", "date_field": "END_DATE",
        "sort": "END_DATE", "table": "em_holder", "days": 120,
        "keys": ["end_date", "ts_code"],
        "cols": {
            "SECUCODE": "ts_code", "END_DATE": "end_date", "SECURITY_NAME_ABBR": "name",
            "HOLDER_NUM": "holder_num", "HOLDER_NUM_CHANGE": "holder_change",
            "HOLDER_NUM_RATIO": "holder_ratio", "AVG_HOLD_NUM": "avg_hold_num",
            "AVG_MARKET_CAP": "avg_mcap", "TOTAL_A_SHARES": "total_a_shares",
            "PRE_HOLDER_NUM": "pre_holder_num", "HOLD_NOTICE_DATE": "notice_date",
            "CHANGE_REASON": "change_reason",
        },
        "float": ["holder_num", "holder_change", "holder_ratio", "avg_hold_num", "avg_mcap",
                  "total_a_shares", "pre_holder_num"],
        "str": ["ts_code", "name", "change_reason"],
        "int": [],
        "date": ["end_date", "notice_date"],
    },
    "dividend": {
        "report": "RPT_SHAREBONUS_DET", "mode": "window", "date_field": "EX_DIVIDEND_DATE",
        "sort": "EX_DIVIDEND_DATE", "table": "em_dividend", "days": 0,
        "keys": ["ex_date", "ts_code", "notice_date"],
        "cols": {
            "SECUCODE": "ts_code", "EX_DIVIDEND_DATE": "ex_date",
            "SECURITY_NAME_ABBR": "name", "PRETAX_BONUS_RMB": "bonus_rmb",
            "BONUS_RATIO": "bonus_ratio", "IT_RATIO": "it_ratio",
            "BONUS_IT_RATIO": "bonus_it_ratio", "EQUITY_RECORD_DATE": "record_date",
            "NOTICE_DATE": "notice_date", "PLAN_NOTICE_DATE": "plan_notice",
            "ASSIGN_PROGRESS": "progress", "IMPL_PLAN_PROFILE": "plan",
            "DIVIDENT_RATIO": "dividend_ratio",
        },
        "float": ["bonus_rmb", "bonus_ratio", "it_ratio", "bonus_it_ratio", "dividend_ratio"],
        "str": ["ts_code", "name", "progress", "plan"],
        "int": [],
        "date": ["ex_date", "record_date", "notice_date", "plan_notice"],
    },
}


# ══════════════════════════════════════════════════════════════════
# HTTP（fail loudly + 翻页 + 行数对账）
# ══════════════════════════════════════════════════════════════════

_SESSION = None


def _session():
    """会话：trust_env=False（实测走不走系统代理都通；直连更快，且避免代理注入干扰）。"""
    global _SESSION
    if _SESSION is None:
        import requests
        s = requests.Session()
        s.trust_env = False
        s.headers["User-Agent"] = UA
        _SESSION = s
    return _SESSION


def _http(params: dict, *, sink=None) -> dict:
    """单次请求（含重试）；网络层失败一律抛 EmError —— **不返回空数据**。

    `sink`（可选）= 原始层写入器：**只在这一刻**把响应的原始字节交出去
    （`r.content`，不是 `r.json()` 的再序列化）—— 这是"源原样"的唯一正确来源，
    重试失败的那几次响应**不入原始层**（它们不是"源给的数据"）。
    """
    last = None
    for i in range(RETRY):
        try:
            wait = MIN_INTERVAL - (time.monotonic() - _LAST_REQ[0])
            if wait > 0:
                time.sleep(wait)
            _LAST_REQ[0] = time.monotonic()
            r = _session().get(API, params=params, timeout=30)
            if r.status_code != 200:
                last = f"HTTP {r.status_code}"
            else:
                if sink is not None:
                    sink.feed(r)                 # 原始层：源原样字节（分页在作用域退出时合并）
                return r.json()
        except Exception as e:                       # noqa: BLE001
            last = f"{type(e).__name__}: {str(e)[:150]}"
        if i < RETRY - 1:
            time.sleep(RETRY_WAIT * (i + 1))
    raise EmError(f"东财接口请求失败（重试 {RETRY} 次）：{last}")


def fetch(report: str, filter_str: str, sort: str, *, page_size: int = PAGE_SIZE,
          sink=None) -> tuple[list, int]:
    """按 reportName 拉全量（**翻页到 pages**），返回 (rows, api_declared_count)。

    🔴 「空结果」与「翻页越界」的返回值**完全一样**（success=False + 返回数据为空）
    ⇒ 首页判"空批次"、后续页判"错误"，并用 count 做行数对账。

    `sink` = 原始层写入器：**每一页**的响应都交给它（它在作用域退出时才合并落盘 ——
    逐页落盘会互相覆盖，丢第一页，见 `原始层` 与 `_cryptosrc._RAW_BUF` 的实测记录）。
    """
    common = {"reportName": report, "columns": "ALL", "sortColumns": sort, "sortTypes": "-1",
              "source": "WEB", "client": "WEB", "pageSize": str(page_size)}
    d = _http({**common, "pageNumber": "1", "filter": filter_str}, sink=sink)
    if not d.get("success"):
        msg = str(d.get("message") or d.get("code") or "未知")
        if "报表配置不存在" in msg:
            raise EmError(f"报表名无效：{report}（{msg}）—— 端点改名要改 DATASETS 规格")
        if "返回数据为空" in msg:
            return [], 0                                  # 该批次确实没有数据（如非交易日）
        raise EmError(f"接口返回失败：{report} message={msg}")
    res = d.get("result") or {}
    rows = list(res.get("data") or [])
    count = int(res.get("count") or 0)
    pages = int(res.get("pages") or 0)
    for pg in range(2, pages + 1):
        d2 = _http({**common, "pageNumber": str(pg), "filter": filter_str}, sink=sink)
        if not d2.get("success"):
            # 首页说还有 pages，这里却失败 ⇒ 只能是错误（越界/限流/接口抖动），不许当空
            raise EmError(f"翻页失败：{report} 第 {pg}/{pages} 页：{d2.get('message')}")
        rows += list((d2.get("result") or {}).get("data") or [])
    if count and len(rows) != count:
        raise EmError(f"行数对账不符：{report} 实取 {len(rows)} vs 接口声明 {count}"
                      f"（翻页/过滤有问题，禁止静默落半份）")
    return rows, count


# ══════════════════════════════════════════════════════════════════
# 归一化 / 建表 / 落盘
# ══════════════════════════════════════════════════════════════════

def _date_col(name: str) -> str:
    """**落盘列名**（不是 API 字段名）—— SQL 一律用它。

    🔴 2026-10-12 实测踩到：margin 的 API 字段叫 `DATE`，落盘列叫 `trade_date`；
    对表写 `WHERE DATE BETWEEN ...` 直接 BinderException（第二次真跑才暴露）。
    """
    spec = DATASETS[name]
    col = spec["cols"].get(spec["date_field"])
    if not col:
        raise EmError(f"{name}: date_field={spec['date_field']} 不在列映射里")
    return col


def batch_filter(name: str, start: str, end: str) -> str:
    """按数据集构造 filter 串（字段名因数据集而异 —— 这是原版按个股查询时不需要的知识）。"""
    f = DATASETS[name]["date_field"]
    return f"({f}>='{_iso(start)}')({f}<='{_iso(end)}')"


def normalize(name: str, rows: list) -> list[dict]:
    """api 行 → 本仓列（元/日期 ISO/SECUCODE→ts_code）；**缺 SEcuCODE 的行直接拒**。"""
    spec = DATASETS[name]
    cols = spec["cols"]
    out = []
    for r in rows:
        rec = {}
        for api_k, dst in cols.items():
            v = r.get(api_k)
            if dst in spec["date"]:
                rec[dst] = str(v)[:10] if v else None
            elif dst in spec["float"]:
                rec[dst] = None if v is None else float(v)
            elif dst in spec["int"]:
                rec[dst] = None if v is None else int(v)
            else:
                rec[dst] = None if v is None else str(v)
        if not rec.get("ts_code"):
            raise EmError(f"{name}: 行缺 SECUCODE（无法映射 ts_code）：{str(r)[:120]}")
        if name == "lhb" and rec.get("trade_id") is None:
            raise EmError(f"{name}: 行缺 TRADE_ID（主键之一，缺了会覆盖同标的同日多条上榜原因）")
        out.append(rec)
    return out


_DUCK = {"float": "DOUBLE", "date": "DATE", "int": "BIGINT", "str": "VARCHAR"}


def _rows_frame(recs: list[dict], cols: list[str]):
    """归一化记录 → 定好列序/列型的 DataFrame（供 `register` + `INSERT ... SELECT`）。

    为什么不用 `executemany`（本仓纪律）：实测 4320 行 **157 秒**、且出现过"跑完
    `count(*)`=0"的静默不提交；换批量 INSERT 后 0.04 秒。列序必须显式定死，
    否则 `SELECT *` 会按 DataFrame 的列序插（表列序不同 ⇒ **静默错位**）。
    """
    import pandas as pd

    data = {c: [r.get(c) for r in recs] for c in cols}
    return pd.DataFrame(data, columns=cols)


def _col_types(name: str) -> dict[str, str]:
    spec = DATASETS[name]
    t = {}
    for dst in spec["cols"].values():
        if dst in spec["date"]:
            t[dst] = "DATE"
        elif dst in spec["float"]:
            t[dst] = "DOUBLE"
        elif dst in spec["int"]:
            t[dst] = "BIGINT"
        else:
            t[dst] = "VARCHAR"
    for k in spec["keys"]:
        t.setdefault(k, "VARCHAR")
    return t


def ensure_tables(con) -> None:
    """建表（幂等）+ 账本表。缺列时 ALTER 补（对齐公告域 ensure_columns 的做法）。"""
    for name, spec in DATASETS.items():
        types = _col_types(name)
        cols = ", ".join(f"{c} {t}" for c, t in types.items())
        con.execute(f"CREATE TABLE IF NOT EXISTS {spec['table']} ({cols})")
        have = {r[0] for r in con.execute(f"DESCRIBE {spec['table']}").fetchall()}
        for c, t in types.items():
            if c not in have:
                con.execute(f"ALTER TABLE {spec['table']} ADD COLUMN {c} {t}")
    con.execute("""CREATE TABLE IF NOT EXISTS em_import_log (
        dataset VARCHAR, batch_key VARCHAR, status VARCHAR, rows BIGINT, api_count BIGINT,
        fetched_at TIMESTAMP, note VARCHAR)""")


def _fetch_once(name: str, start: str, end: str, day: str) -> tuple[list, int, dict]:
    """一次（单日 / 单窗口）取数 + 原始层落盘（**空壳不落**）。返回 (rows, api_count, raw_info)。"""
    spec = DATASETS[name]
    key = f"{_iso(start)}~{_iso(end)}"
    scope_key = (f"{name}_{_iso(start)}" if _iso(start) == _iso(end)
                 else f"{name}_{_iso(start)}~{_iso(end)}")
    filter_str = batch_filter(name, start, end)
    with raw_scope(None, domain="eastmoney", day=day, ident=f"{name}",
                   url=API, params={"reportName": spec["report"], "filter": filter_str,
                                    "scope": scope_key, "batch": key}) as sink:
        gate = _DataOnlySink(sink)          # 🔴 空壳/失败应答不进原始层（DEF-20261021-05）
        rows, api_count = fetch(spec["report"], filter_str, spec["sort"], sink=gate)
        raw_info = {"domain": "eastmoney", "day": day, "ident": name,
                    "scope": scope_key, "chunks": len(sink.chunks),
                    "reserialized": sink.reserialized, "failed": sink.failed,
                    "empty_dropped": gate.dropped, "empty_why": gate.reasons[:3]}
    return rows, api_count, raw_info


def land(con, name: str, start: str, end: str, *, rows: list | None = None,
         req_day: str = "") -> dict:
    """拉 + 归一 + 幂等落盘 + 记账。返回批次摘要。

    `req_day` = **原始层目录键**。缺省：日频族 = **数据日**（`end`）；窗口族 = 今天（= 请求日）。

    🔴 2026-10-23（DEF-20261021-05）三条新语义，都在这里收口：
      ① 日频族「请求日取空 ⇒ 回退上一交易日」（`_day_candidates`；过去的工作日不回退）；
      ② **空壳应答不落原始层**（`_data_only_sink`），台账记 `empty` 而不是 `ok`；
      ③ 落盘前按主键对 `api_count` 做完整性核对（`_assert_complete`）。
    """
    spec = DATASETS[name]
    # ── 原始层（2026-10-13 老板指示）：源原样字节先落盘，再归一进 lake ──────────
    # 🔴 **目录键必须是"请求日"，不能是数据末日**（2026-10-13 实测修）：
    #    窗口族（解禁 `+90 天` / 股东户数 `-120 天`）的 `end` 是**未来日**（实测跑
    #    `--date 2026-10-12` 落进了 `2027-01-11/`）⇒ 换一天再跑，`<dataset>.gz`
    #    会落进**同一目录同名覆盖**，历史请求的原始字节就没了。
    #    用请求日后：`eastmoney/<请求日>/<dataset>.gz` —— 一天一份、重跑幂等（内容变则标 changed），
    #    而"这次请求覆盖的数据区间"仍完整记在 `.meta.params`（scope/batch/filter）里可查。
    # ⚠️ 日频族 2026-10-23 起逐日跑（`_split_days`）⇒ 每份原始层对应**它自己那天**的数据，
    #    与 `原始层规则.py` 的 `eastmoney.<ds>` RW-1 规则（"每个有数据的交易日都该有一份响应"）同口径。
    day = req_day or (_iso(end) if spec["mode"] == "day" else _iso(date.today()))
    requested = day
    empty_why = ""
    skipped: list[list[str]] = []            # 回退掉的请求日（如实记账为 empty）
    if rows is not None:                     # 离线/自检路径：没有 HTTP 响应可落
        got = rows
        api_count = len(rows)
        raw_info = {"domain": "eastmoney", "day": day, "ident": name,
                    "skipped": "offline"}
    else:
        got, api_count, raw_info = [], 0, {}
        for cand in _day_candidates(name, requested):
            if cand != requested:
                print(f"  ⤵ {name}: 请求日 {requested} 源侧无数据（{empty_why}）"
                      f" ⇒ 回退到上一交易日 {cand} 重取"
                      f"（该族源侧 T 日数据 T+1 才发布，见 `_not_published_yet`）", flush=True)
                skipped.append([requested, empty_why])
            start, end = (cand, cand) if spec["mode"] == "day" else (start, end)
            got, api_count, raw_info = _fetch_once(name, start, end, cand)
            day = cand
            if got:
                break
            empty_why = "；".join(raw_info.get("empty_why") or []) or "源返回空"
            if spec["mode"] != "day":
                break
        if not got:
            # 所有候选都空 ⇒ 原始层一份都没落（空壳不落盘），账本/DELETE 范围回到**请求日**
            # （不回到"回退日"：那个日子在湖里**有真数据**，一次源侧抽风不能把它当"要覆盖的区间"）。
            # ⚠️ 只对**日频族**这么做 —— 窗口族的 start/end 是窗口本身，压成一天会写错 batch_key。
            day = requested
            if spec["mode"] == "day":
                start = end = requested
    recs = normalize(name, got or [])
    dup_groups = _assert_unique(name, recs) if recs else 0
    if recs:
        _assert_complete(name, recs, api_count)
    tbl = spec["table"]
    f = _date_col(name)                       # ⚠️ 落盘列名，不是 API 字段名
    cols = list(_col_types(name).keys())
    key = f"{_iso(start)}~{_iso(end)}"
    status = _ledger_status(recs, api_count)
    bits = []
    # 🔴 2026-10-26（DEF-20261024-01）：**原始层写失败必须进账本，不许静默**。
    #    起因：三层架构硬性约定 3b「进 lake 必须先落原始层」，而写盘失败只被
    #    `原始层._raw_land` 捕获并打印一行 ⚠️ ⇒ 湖里有整天的数据、原始层却是空壳/缺失，
    #    该日**不可从原始层重建**（实测 2026-10-23 的 em_margin 被这条吞掉）。
    #    ⇒ 账本降级 `partial`（A2 三向对账不受影响：它只读 rows/api_count），
    #    并在 note 里点名 —— 判据侧 A8「原始层应答体 ⇄ 湖」会继续报红，两条线互为兜底。
    status, _raw_note = _ledger_status_with_raw(recs, api_count, raw_info)
    if _raw_note:
        bits.append(_raw_note)
    if dup_groups:
        bits.append(f"重复键组 {dup_groups}")
    if status == "empty":
        bits.append(f"源返回空：{empty_why or 'rows=0'}")
    if skipped:
        bits.append(f"请求日 {requested} 未发布 ⇒ 回退 {_iso(start)}")
    note = "；".join(bits) or None
    # ── 2026-11-06（当日探针空批）：T+1 族的「未发布日」批**不写台账** ────────────────
    # 为什么不是"改记 status='pending'"：A7 判空按 rows==0、**不看 status**（见 `_not_published_yet`
    # 的 docstring）⇒ pending 行照样被计数。唯一不改判据的落地侧解法 = 这类批根本不写台账行。
    # ⚠️ 只对 `publish_lag_days>0` 的族生效（现仅 margin）；别的族 `_dropped` 恒空，行为不变。
    drop_main = status == "empty" and _not_published_yet(name, start)
    keep_skipped = [s for s in skipped if not _not_published_yet(name, s[0])]
    _dropped = ([_iso(start)] if drop_main else []) + \
               [str(s[0]) for s in skipped if s not in keep_skipped]
    if _dropped:
        print(f"  ⏳ {name} {key}：源侧未到发布窗口（T+{_publish_lag(name)}；两融探源实测 "
              f"T+1 03:45 取不到 / T+1 09:50 已可取）⇒ {'、'.join(_dropped)} **不记台账**"
              f"（记 empty 会被「东财质检」A7 连续空批判成链路空转）", flush=True)
    if drop_main:
        # 只有"今天/未来"的请求会走到这里（过去日取空照旧记 empty = 真缺口信号）
        return {"dataset": name, "batch": key, "rows": len(recs), "api_count": api_count,
                "table": tbl, "dup_key_groups": dup_groups, "status": "pending",
                "requested_day": requested, "data_day": day, "raw": raw_info,
                "ledger": "skipped:源侧未到发布窗口"}
    # 写库：**显式事务 + register + INSERT ... SELECT**（本仓纪律：写 DuckLake 禁用
    # `executemany` —— 实测 4320 行 157 秒且出现过"跑完 count(*)=0"的静默不提交；
    # 改批量 INSERT ... SELECT 后 0.04 秒）。幂等语义不变：先按日区间 DELETE 再全量插。
    # 🔴 2026-10-23：**空应答不构成删除依据** —— 没有行就不 DELETE（否则一次源侧抽风
    #    会把那天已经进湖的真数据抹掉，而账本只记一句 `empty`）。方向是 fail-safe：
    #    宁可留旧行 + 判据报红，也不许"用空覆盖有"。
    con.execute("BEGIN TRANSACTION")
    try:
        if recs:
            con.execute(f"DELETE FROM {tbl} WHERE {f} BETWEEN DATE '{_iso(start)}' "
                        f"AND DATE '{_iso(end)}'")
            con.register("df_em_new", _rows_frame(recs, cols))
            con.execute(f"INSERT INTO {tbl} ({', '.join(cols)}) "
                        f"SELECT {', '.join(cols)} FROM df_em_new")
            con.unregister("df_em_new")
        con.execute("DELETE FROM em_import_log WHERE dataset=? AND batch_key=?", [name, key])
        con.execute("INSERT INTO em_import_log VALUES (?,?,?,?,?,?,?)",
                    [name, key, status, len(recs), api_count, datetime.now(), note])
        # 回退掉的请求日**如实记账**（`empty` + 理由）：否则台账里只留一条"那天从没跑过"，
        # 下一个读它的人又要重新查一遍"9201 到底是什么意思"。
        # ⚠️ 2026-11-06：T+1 族的"未发布日"已在上方 `keep_skipped` 里滤掉（不写批）。
        for d0, why0 in keep_skipped:
            k0 = f"{_iso(d0)}~{_iso(d0)}"
            con.execute("DELETE FROM em_import_log WHERE dataset=? AND batch_key=?", [name, k0])
            con.execute("INSERT INTO em_import_log VALUES (?,?,?,?,?,?,?)",
                        [name, k0, "empty", 0, 0, datetime.now(),
                         f"源侧未发布（{why0}）⇒ 已回退落 {_iso(start)}"])
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {"dataset": name, "batch": key, "rows": len(recs), "api_count": api_count,
            "table": tbl, "dup_key_groups": dup_groups, "status": status,
            "requested_day": requested, "data_day": day, "raw": raw_info}


def _assert_complete(name: str, recs: list[dict], api_count: int) -> None:
    """落盘前**完整性核对**：主键去重后行数必须等于源声明量。

    为什么（DEF-20261021-05）：`fetch()` 的对账只比"总行数 == count"，**重叠 + 丢行可以
    互相抵消** —— 实测一次跨日区间请求 26,787 行 == count，去重后只剩 3,000 组唯一键
    （既重复又缺行）。这里按**主键**复核，重叠/丢行当场拒。
    ⚠️ `allow_dup_keys` 的族（大宗交易无自然键）**不适用**：它们的重复是数据本身的性质。
    ⚠️ 这是**加固**（比原来更严），不放宽任何既有校验。
    """
    if not api_count or DATASETS[name].get("allow_dup_keys"):
        return
    keys = DATASETS[name]["keys"]
    distinct = len({tuple(r.get(k) for k in keys) for r in recs})
    if distinct != api_count:
        raise EmError(f"{name}: 主键去重 {distinct} 行 ≠ 接口声明 {api_count} 行"
                      f"（分页重叠/丢行，禁止静默落半份）")



def _effective_window(name: str, start: str, end: str) -> tuple[str, str]:
    """数据集**实际写入区间**（解禁/分红往后扩窗口、股东户数按报告期向前看）。

    🔴 2026-10-21（批 C 补 `--dry-run`）：这段逻辑原来内联在 `run_batch` 循环里；
    计划与真跑各写一份必然漂移（"计划说写 A 区间、真跑却删 B 区间"）⇒ 提成**单一来源**，
    `plan()` 与 `run_batch()` 共用。语义与提取前逐字一致。
    """
    spec = DATASETS[name]
    s, e = start, end
    if spec["mode"] == "window":             # 解禁/分红：往前/往后扩窗口（未来事件）
        e = (datetime.strptime(_iso(end), "%Y-%m-%d")
             + timedelta(days=int(spec.get("days") or 0))).strftime("%Y-%m-%d")
        if spec.get("days"):
            s = _iso(start)
    elif spec["mode"] == "period":           # 股东户数：报告期，向前看 days
        s = (datetime.strptime(_iso(start), "%Y-%m-%d")
             - timedelta(days=int(spec.get("days") or 0))).strftime("%Y-%m-%d")
    return s, e


def plan(names: list[str], start: str, end: str, *, as_json: bool = False,
         raw_on: bool = True) -> int:
    """`--dry-run` 计划：**只读湖**，不拉源、不写库、不写原始层、不落任何文件。

    🔴 短路位置 = `run_batch` 之前 ⇒ `lake_attach(con,"biz",ro=False)`、`ensure_tables`、
    原始层 `raw_scope` 全都不执行：表不会被建、行不会被删/插、账本不动、磁盘无新文件。

    每族给一行可核对项：落盘表 / 实际写入区间（含窗口扩展）+ 日期列 / **区间内现有行数
    （= 真跑将被 DELETE 的行数）** / 预计 INSERT 行数 + 估算依据。
    ⚠️ 日频族跨多日时**按真跑同款逐交易日展开**（`_split_days`）—— 计划与真跑共用一份拆分
    逻辑（2026-10-23 起），否则"计划说写一个区间、真跑却删 8 天"这种漂移必然重现。
    预计行数口径 = **同族最近一次 `status='ok'` 且 `rows>0` 批次的账本 `rows`**（`em_import_log`
    真实读数，估算依据里连批次键一起打出来）；该族还没落过库 ⇒ 打 `?` 并注明"要拉源才知道"
    —— **不许瞎猜**。
    """
    from lakedb import lake_attach
    import duckdb
    day = _iso(end)                          # 原始层目录键 = 请求日（窗口族与 run_batch 同口径）
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    lake_attach(con, "biz", ro=True, use=True)      # 🔴 只读挂载：计划里不存在写路径
    rows: list[dict] = []
    try:
        have = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        for name in names:
            spec = DATASETS[name]
            tbl, dcol = spec["table"], _date_col(name)
            s0, e0 = _effective_window(name, start, end)
            for s, e in _split_days(name, s0, e0):
                key = f"{_iso(s)}~{_iso(e)}"
                rday = _iso(e) if spec["mode"] == "day" else day
                cur = (con.execute(
                    f"SELECT count(*) FROM {tbl} WHERE {dcol} "
                    f"BETWEEN DATE '{_iso(s)}' AND DATE '{_iso(e)}'").fetchone()[0]
                    if tbl in have else None)
                est, basis = None, "该族账本里没有非空批次（估不出：要拉源才知道）"
                if "em_import_log" in have:
                    r = con.execute(
                        "SELECT rows, batch_key FROM em_import_log WHERE dataset=? AND status='ok' "
                        "AND rows>0 ORDER BY fetched_at DESC LIMIT 1", [name]).fetchone()
                    if r:
                        est, basis = int(r[0]), f"账本最近非空批次 {r[1]} 实落 {int(r[0])} 行"
                rows.append({"dataset": name, "table": tbl, "date_col": dcol,
                             "window": [_iso(s), _iso(e)], "ledger_batch_key": key,
                             "table_exists": tbl in have, "rows_to_delete": cur,
                             "est_insert": est, "est_basis": basis,
                             "raw_target": f"raw/eastmoney/{rday}/{name}.gz"})
    finally:
        con.close()

    n_del = sum(r["rows_to_delete"] or 0 for r in rows)
    n_est = sum(r["est_insert"] or 0 for r in rows)
    n_unknown = sum(1 for r in rows if r["est_insert"] is None)
    no_tbl = [r["table"] for r in rows if not r["table_exists"]]
    doc = {
        "dry_run": True, "lake": "biz", "request_day": day,
        "input_window": [_iso(start), _iso(end)], "datasets": rows,
        "raw_layer": bool(raw_on), "raw_dir": f"raw/eastmoney/{day}",
        "tables_to_create": no_tbl,
        "totals": {"rows_to_delete": n_del, "est_insert": n_est,
                   "est_unknown": n_unknown, "datasets": len(rows)},
        "note": "静态估算（不联网）：INSERT 行数以同族最近成功批次为参照，真跑会写后读回核对",
    }
    if as_json:
        # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`（逐字节等价）。
        emit_envelope("dry-run", True, data=doc)
        return 0

    w_ds, w_tb, w_win, w_cur, w_est = 10, 15, 30, 11, 11
    print("── 东财落地 --dry-run 计划（不写湖 / 不写原始层 / 不落任何文件 / 不联网）──")
    print(f"lake=biz · 请求日 {day} · 输入区间 {_iso(start)} ~ {_iso(end)} · "
          f"计划 {len(rows)} 批 / {len(names)} 族 · 原始层 {'开' if raw_on else '关（--no-raw）'}")
    print(_pad("数据集", w_ds) + _pad("落盘表", w_tb) + _pad("写入区间[日期列]", w_win)
          + _pad("现有(将删)", w_cur, right=True) + _pad("预计INSERT", w_est, right=True)
          + "  估算依据")
    for r in rows:
        win = f"{r['window'][0]}~{r['window'][1]}[{r['date_col']}]"
        cur = "—" if r["rows_to_delete"] is None else f"{r['rows_to_delete']:,}"
        est = "?" if r["est_insert"] is None else f"{r['est_insert']:,}"
        print(_pad(r["dataset"], w_ds) + _pad(r["table"], w_tb) + _pad(win, w_win)
              + _pad(cur, w_cur, right=True) + _pad(est, w_est, right=True)
              + "  " + r["est_basis"])
    print(f"合计：将 DELETE {n_del:,} 行 → 预计 INSERT {n_est:,} 行"
          + (f"（另有 {n_unknown} 族估不出，标 ?）" if n_unknown else ""))
    print("账本：em_import_log 每族每批 1 行 upsert（键 = dataset + batch_key，先删后插；"
          "空批记 empty，不再记 ok）")
    print("原始层：" + (f"将写 raw/eastmoney/<日>/<dataset>.gz × {len(rows)} 份"
                       f"（日频族目录键 = 数据日、窗口族 = 请求日 {day}；空应答不落盘）"
                       if raw_on else "不写（--no-raw / ADATA_RAW_LAYER=0）"))
    if no_tbl:
        print("⚠️ 库里还没有这些表 ⇒ 真跑会先 CREATE：" + ", ".join(no_tbl))
    print("⚠️ 本计划是静态估算：INSERT 行数以同族最近成功批次为参照，"
          "实际以真跑写后读回核对为准（`--verify` 判账本 vs 实存）")
    return 0


def run_batch(datasets: list[str], start: str, end: str, *, status=None) -> list[dict]:
    """按数据集列表落地（每个数据集各自 [start,end]；解禁/户数/分红按窗口扩展）。

    🔴 2026-10-23（DEF-20261021-05）：**日频族跨多日 ⇒ 逐交易日单日循环**（`_split_days`）。
    跨日区间的分页会重叠（实测去重后只剩 3,000 组唯一键 / 26,787 行），单日翻页是干净的。
    """
    from lakedb import lake_attach, notify_backup
    import duckdb
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "biz", ro=False, use=True)
    out = []
    try:
        ensure_tables(con)
        for name in datasets:
            s, e = _effective_window(name, start, end)
            spans = _split_days(name, s, e)
            if status and len(spans) > 1:
                status(f"  {name:<9} 日频逐日跑 {len(spans)} 个交易日"
                       f"（{spans[0][1]} ~ {spans[-1][1]}）—— 跨日分页会重叠，见模块头")
            for (ss, ee) in spans:
                # ⚠️ 窗口族 `req_day=_iso(end)` = **用户给的请求日**（不是被窗口扩过的 `e`）——
                #    窗口族的 `e` 是未来日，拿它当目录键会让跨日批次互相覆盖（见 land 的注释）。
                #    日频族传空 ⇒ land 用**数据日**（逐日一份原始层，与 RW-1 规则同口径）。
                info = land(con, name, ss, ee,
                            req_day=("" if DATASETS[name]["mode"] == "day" else _iso(end)))
                out.append(info)
                if status:
                    r = info.get("raw") or {}
                    tail = (f"  原始层 {r.get('day')}/{r.get('ident')}.gz "
                            f"（{r.get('chunks', 0)} 响应片）" if r and not r.get("skipped")
                            else ("  原始层 跳过（离线）" if r else ""))
                    if r.get("empty_dropped"):
                        tail += f"｜空壳 {r['empty_dropped']} 片**不落盘**"
                    st = "" if info.get("status") == "ok" else f"  [{info.get('status')}]"
                    status(f"  {name:<9} {info['batch']}  行 {info['rows']}"
                           f"（接口声明 {info['api_count']}）{st}{tail}")
    finally:
        con.close()
    # 数据写方收尾即通知自动备份（本仓惯例：18 个落地脚本 25 处 notify_backup）
    try:
        notify_backup()
    except Exception:                       # noqa: BLE001 —— 通知失败不影响落地结果
        pass
    return out


def _assert_unique(name: str, recs: list[dict]) -> int:
    """主键唯一性检查：返回重复键组数。

    · 数据集声明了 allow_dup_keys（如大宗交易无自然键）⇒ 只统计不判红；
    · 否则重复即 EmError（说明键选错；虽然落盘是 DELETE+INSERT 不会覆盖，
      但键错了会让"重拉是否一致"无从判断，必须当场发现）。
    """
    keys = DATASETS[name]["keys"]
    seen: dict = {}
    for r in recs:
        k = tuple(r.get(x) for x in keys)
        seen[k] = seen.get(k, 0) + 1
    dups = {k: v for k, v in seen.items() if v > 1}
    if dups and not DATASETS[name].get("allow_dup_keys"):
        k0 = next(iter(dups))
        raise EmError(f"{name}: 主键重复 {k0}（键={keys}，共 {len(dups)} 组）—— 键选错，禁止静默")
    return len(dups)


def show_status(as_json: bool = False) -> int:
    from lakedb import lake_attach
    import duckdb
    con = duckdb.connect()
    lake_attach(con, "biz", ro=True, use=True)
    try:
        have = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if "em_import_log" not in have:
            print("（尚无 em_import_log —— 先跑一次落地）")
            return 0
        rows = con.execute("""
            SELECT dataset, batch_key, status, rows, api_count, fetched_at
              FROM em_import_log ORDER BY dataset, batch_key""").fetchall()
        out = []
        for ds, key, st, n, api_n, at in rows:
            tbl = DATASETS[ds]["table"] if ds in DATASETS else None
            f = _date_col(ds) if ds in DATASETS else None
            a, b = (key.split("~") + [""])[:2]
            real = con.execute(f"SELECT COUNT(*) FROM {tbl} WHERE {f} BETWEEN DATE '{a}' AND DATE '{b}'"
                               ).fetchone()[0] if tbl else None
            out.append({"dataset": ds, "batch": key, "status": st, "ledger_rows": n,
                        "api_count": api_n, "table_rows": real, "fetched_at": str(at)[:19]})
        if as_json:
            # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`（逐字节等价）。
            emit_envelope("status", True, data=out)
        else:
            print(f"{_wljust('数据集', 10)}{_wljust('批次', 26)}{_wljust('状态', 7)}"
                  f"{_wrjust('账本行数', 9)}{_wrjust('接口声明', 9)}{_wrjust('表实存', 8)}  时刻")
            for r in out:
                print(f"{_wljust(r['dataset'], 10)}{_wljust(r['batch'], 26)}"
                      f"{_wljust(r['status'], 7)}{_wrjust(str(r['ledger_rows']), 9)}"
                      f"{_wrjust(str(r['api_count']), 9)}"
                      f"{_wrjust(str(r['table_rows'] if r['table_rows'] is not None else -1), 8)}"
                      f"  {r['fetched_at']}")
        return 0
    finally:
        con.close()


def verify() -> tuple[bool, list[dict]]:
    """账本 vs 实存对账（**声明的总量 vs 实存**，本仓惯例）：每条账本记录的 rows 必须等于表内行数。"""
    from lakedb import lake_attach
    import duckdb
    con = duckdb.connect()
    lake_attach(con, "biz", ro=True, use=True)
    bad = []
    try:
        rows = con.execute("""SELECT dataset, batch_key, rows, api_count, status
                                FROM em_import_log ORDER BY dataset, batch_key""").fetchall()
        for ds, key, n, api_n, st in rows:
            if ds not in DATASETS:
                bad.append({"dataset": ds, "batch": key, "why": "账本里的数据集不在规格表里"})
                continue
            spec = DATASETS[ds]
            a, b = (key.split("~") + [""])[:2]
            real = con.execute(
                f"SELECT COUNT(*) FROM {spec['table']} WHERE {_date_col(ds)} "
                f"BETWEEN DATE '{a}' AND DATE '{b}'").fetchone()[0]
            if real != n:
                bad.append({"dataset": ds, "batch": key, "why": f"表实存 {real} ≠ 账本 {n}"})
            if api_n and n != api_n:
                bad.append({"dataset": ds, "batch": key,
                            "why": f"落盘 {n} ≠ 接口声明 {api_n}（截断/丢行）"})
    finally:
        con.close()
    return (not bad), bad


# ══════════════════════════════════════════════════════════════════
# 自检（纯函数，不连网/不连库）
# ══════════════════════════════════════════════════════════════════

def _self_test() -> int:
    ok = True

    def chk(name: str, cond: bool, extra: object = "") -> None:
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    print("东财落地 自检：")
    chk("日期归一 YYYYMMDD → ISO", _iso("20261009") == "2026-10-09" and _iso("2026-10-09") == "2026-10-09")
    try:
        _iso("2026-1-9"); chk("非法日期 ⇒ EmError", False, "没报错")
    except EmError:
        chk("非法日期 ⇒ EmError", True)

    # 过滤字段因数据集而异（原版按个股查，不需要知道这些）
    want = {"lhb": "TRADE_DATE", "margin": "DATE", "block": "TRADE_DATE",
            "lockup": "FREE_DATE", "holder": "END_DATE", "dividend": "EX_DIVIDEND_DATE"}
    for ds, field in want.items():
        f = batch_filter(ds, "20261001", "20261009")
        chk(f"{ds} filter 用对字段（{field}）", f == f"({field}>='2026-10-01')({field}<='2026-10-09')", f)

    # 六族各造一行合成 API 数据，验证列映射（含单位=元、ts_code、日期归一）
    samples = {
        "lhb": {"SECUCODE": "600000.SH", "TRADE_DATE": "2026-10-09 00:00:00", "TRADE_ID": 7,
                "SECURITY_NAME_ABBR": "浦发银行", "BILLBOARD_NET_AMT": 12345678.9, "BUY_SEAT": 3},
        "margin": {"SECUCODE": "000001.SZ", "DATE": "2026-10-09 00:00:00", "SECNAME": "平安银行",
                   "RZYE": 220274053.0, "RQYE": 259940.0},
        "block": {"SECUCODE": "920415.BJ", "TRADE_DATE": "2026-10-09 00:00:00", "DEAL_PRICE": 5.98,
                  "DEAL_VOLUME": 150000, "PREMIUM_RATIO": -0.32},
        "lockup": {"SECUCODE": "920045.BJ", "FREE_DATE": "2026-12-31 00:00:00", "FREE_SHARES": 6712.16,
                   "FREE_SHARES_TYPE": "战略配售"},
        "holder": {"SECUCODE": "920438.BJ", "END_DATE": "2026-06-30 00:00:00", "HOLDER_NUM": 21207,
                   "HOLDER_NUM_RATIO": 236.83},
        "dividend": {"SECUCODE": "300919.SZ", "EX_DIVIDEND_DATE": "2026-10-09 00:00:00",
                     "PRETAX_BONUS_RMB": 3.8, "NOTICE_DATE": "2026-09-20 00:00:00"},
    }
    for ds, raw in samples.items():
        rec = normalize(ds, [raw])[0]
        chk(f"{ds} 归一：ts_code/日期/金额（元，不除万）",
            rec["ts_code"] == raw["SECUCODE"]
            and all((rec[c] is None or len(str(rec[c])) == 10) for c in DATASETS[ds]["date"]),
            rec)
    chk("金额不除 10000（原版转万元；本仓口径是元）",
        normalize("margin", [samples["margin"]])[0]["rzye"] == 220274053.0)
    try:
        normalize("lhb", [{"TRADE_DATE": "2026-10-09", "TRADE_ID": 1}])
        chk("缺 SECUCODE ⇒ EmError（不许瞎猜代码）", False, "没报错")
    except EmError:
        chk("缺 SECUCODE ⇒ EmError（不许瞎猜代码）", True)
    try:
        normalize("lhb", [{"SECUCODE": "600000.SH", "TRADE_DATE": "2026-10-09"}])
        chk("龙虎榜缺 TRADE_ID ⇒ EmError（同日多原因是常态）", False, "没报错")
    except EmError:
        chk("龙虎榜缺 TRADE_ID ⇒ EmError（同日多原因是常态）", True)

    # 主键唯一性
    r1 = normalize("margin", [samples["margin"]])[0]
    try:
        _assert_unique("margin", [r1, dict(r1)])
        chk("主键重复 ⇒ EmError", False, "没报错")
    except EmError:
        chk("主键重复 ⇒ EmError", True)
    _assert_unique("margin", [r1, {**r1, "trade_date": "2026-10-10"}])
    chk("同日不同标的/不同日不误判", True)
    b1 = normalize("block", [samples["block"]])[0]
    n_dup = _assert_unique("block", [b1, dict(b1)])
    chk("大宗交易（无自然键）允许重复：只统计不判红", n_dup == 1, n_dup)

    # 翻页数学 + 表规格一致性
    chk("六族规格齐全（报表名/键/表名）",
        all(DATASETS[d].get("report") and DATASETS[d].get("keys") and DATASETS[d].get("table")
            for d in DATASETS), sorted(DATASETS))
    chk("每族主键都在列映射的落盘列里",
        all(set(DATASETS[d]["keys"]) <= set(_col_types(d)) for d in DATASETS),
        {d: sorted(set(DATASETS[d]["keys"]) - set(_col_types(d))) for d in DATASETS})

    # ── 2026-10-23（DEF-20261021-05）新增：空壳闸门 / 记账语义 / 逐日拆分 / 回退候选 ──
    # 这四条**都能变红**：把人改回"空壳照落 / 空批记 ok / 跨日不拆 / 过去的工作日也回退"，
    # 对应行立刻 FAIL。
    class _R:                                     # 假响应：只带 .json()
        def __init__(self, d):
            self._d = d

        def json(self):
            return self._d

    shell = _R({"version": None, "result": None, "success": False,
                "message": "返回数据为空", "code": 9201})
    good = _R({"success": True, "code": 0,
               "result": {"count": 1, "pages": 1, "data": [{"SECUCODE": "000001.SZ"}]}})
    chk("空壳应答（code=9201）被识别", _empty_reason(shell) is not None, _empty_reason(shell))
    chk("正常应答不判空壳", _empty_reason(good) is None, _empty_reason(good))
    chk("success=true 但 data 空 ⇒ 也判空壳",
        _empty_reason(_R({"success": True, "result": {"data": []}})) is not None)
    chk("解析不出的响应不判空壳（交给 fetch 的 fail loudly）",
        _empty_reason(object()) is None)

    class _S:
        def __init__(self):
            self.got = []

        def feed(self, r, **kw):
            self.got.append(r)

    inner, gate = _S(), _DataOnlySink(_S())
    gate.feed(shell)
    gate.feed(good)
    chk("🔴 空壳**不落原始层**（假绿源头）｜真应答照落",
        len(gate._sink.got) == 1 and gate.dropped == 1 and gate._sink.got[0] is good,
        f"落 {len(gate._sink.got)} 片 / 拦 {gate.dropped} 片")
    chk("🔴 记账语义：源返回空 ⇒ empty（旧版记 ok，`ok 0 0 0` 就是假绿源头）",
        _ledger_status([], 0) == "empty" and _ledger_status([{"ts_code": "x"}], 5) == "ok",
        f"{_ledger_status([], 0)}/{_ledger_status([{'ts_code': 'x'}], 5)}")
    chk("完整性核对：主键去重 == 接口声明 ⇒ 通过",
        _assert_complete("margin", [{"trade_date": "2026-10-09", "ts_code": "000001.SZ"}], 1) is None)
    try:
        _assert_complete("margin", [{"trade_date": "2026-10-09", "ts_code": "000001.SZ"}], 2)
        chk("🔴 分页丢行（去重 1 < 声明 2）⇒ EmError", False, "没报错")
    except EmError:
        chk("🔴 分页丢行（去重 1 < 声明 2）⇒ EmError", True)

    _TR = ["20261015", "20261016", "20261019", "20261020", "20261021", "20261022", "20261023"]
    chk("逐日拆分：日频族跨周末 ⇒ 只留交易日，跳过 10-17/18",
        _split_days("margin", "20261016", "20261020", trading=_TR)
        == [("2026-10-16", "2026-10-16"), ("2026-10-19", "2026-10-19"),
            ("2026-10-20", "2026-10-20")],
        _split_days("margin", "20261016", "20261020", trading=_TR))
    chk("逐日拆分：单日不拆 / 窗口族（解禁）不拆",
        _split_days("margin", "20261009", "20261009", trading=_TR) == [("2026-10-09", "2026-10-09")]
        and _split_days("lockup", "20261009", "20261012", trading=_TR)
        == [("2026-10-09", "2026-10-12")])
    chk("🔴 回退候选：**过去的工作日**取空不回退（真缺口不许洗成「取到了前一天」）",
        _day_candidates("margin", "2026-10-20", today="2026-10-23", trading=_TR) == ["2026-10-20"])
    chk("回退候选：请求日 == 今天 ⇒ 带上一个交易日",
        _day_candidates("margin", "2026-10-23", today="2026-10-23", trading=_TR)
        == ["2026-10-23", "2026-10-22"],
        _day_candidates("margin", "2026-10-23", today="2026-10-23", trading=_TR))
    chk("回退候选：非交易日（周日 10-18）⇒ 带上一个交易日 10-16",
        _day_candidates("margin", "2026-10-18", today="2026-10-23", trading=_TR)
        == ["2026-10-18", "2026-10-16"],
        _day_candidates("margin", "2026-10-18", today="2026-10-23", trading=_TR))
    chk("回退候选：窗口族（解禁）不回退",
        _day_candidates("lockup", "2026-10-23", today="2026-10-23", trading=_TR) == ["2026-10-23"])
    _was = _AUTO_PREV[0]
    set_auto_prev(False)
    try:
        chk("回退候选：--no-auto-prev 关掉后只剩请求日",
            _day_candidates("margin", "2026-10-23", today="2026-10-23", trading=_TR)
            == ["2026-10-23"])
    finally:
        set_auto_prev(_was)

    # 🔴 空应答**不许抹掉既有行**（fail-safe）：用内存库真跑 `land()` 的离线路径
    #    （`rows=[]` = 源返回空；不连网、不连 lake）。
    try:
        import duckdb
        c = duckdb.connect()
        ensure_tables(c)
        c.execute("INSERT INTO em_margin (trade_date, ts_code) VALUES "
                  "(DATE '2026-10-22', '000001.SZ')")
        land(c, "margin", "20261022", "20261022", rows=[])        # 离线：空应答
        left = c.execute("SELECT COUNT(*) FROM em_margin").fetchone()[0]
        st = c.execute("SELECT status, rows FROM em_import_log "
                       "WHERE dataset='margin'").fetchone()
        c.close()
        chk("🔴 空应答不 DELETE 既有行（宁可留旧行 + 判红，不用空覆盖有）",
            left == 1 and tuple(st) == ("empty", 0), f"留 {left} 行 / 台账 {st}")
        # 窗口族取空：batch_key 必须仍是**整个窗口**（不许被压成一天 —— 那样账本就指错区间）
        c2 = duckdb.connect()
        ensure_tables(c2)
        land(c2, "lockup", "2026-10-09", "2026-11-07", rows=[])
        k2 = c2.execute("SELECT batch_key, status FROM em_import_log WHERE dataset='lockup'").fetchone()
        c2.close()
        chk("窗口族取空：batch_key 仍是原窗口（不是压成一天）",
            tuple(k2) == ("2026-10-09~2026-11-07", "empty"), k2)
    except Exception as e:                                       # noqa: BLE001
        chk("🔴 空应答不 DELETE 既有行（内存库）", False, f"{type(e).__name__}: {e}")

    # ── 2026-11-06（当日探针空批）：T+1 族的「今天」取空**不记账**；过去日仍记 empty ──
    # 三条各自能变红：作用域放大到别的族 / 把过去日也跳过 / 把今天照记，对应行立刻 FAIL。
    _today8 = date.today().strftime("%Y%m%d")
    _past8 = (date.today() - timedelta(days=30)).strftime("%Y%m%d")
    _np_today = _not_published_yet("margin", _today8)
    _np_past = _not_published_yet("margin", _past8)
    chk("🔴 未发布判定：margin 请求『今天』⇒ 未发布（不记账）／请求『过去日』⇒ 已发布（照记）",
        _np_today is True and _np_past is False, (_np_today, _np_past))
    chk("未发布判定只对 publish_lag_days 族生效（valuation 今天照旧记 empty）",
        _not_published_yet("valuation", _today8) is False)
    try:
        c3 = duckdb.connect()
        ensure_tables(c3)
        i_today = land(c3, "margin", _today8, _today8, rows=[])               # 今天取空
        land(c3, "margin", _past8, _past8, rows=[])                           # 过去日取空
        land(c3, "valuation", _today8, _today8, rows=[])                      # 非 T+1 族今天
        n_today = c3.execute("SELECT COUNT(*) FROM em_import_log WHERE dataset='margin' "
                             "AND batch_key=?",
                             [f"{_iso(_today8)}~{_iso(_today8)}"]).fetchone()[0]
        st_past = c3.execute("SELECT status, rows FROM em_import_log WHERE dataset='margin' "
                             "AND batch_key=?",
                             [f"{_iso(_past8)}~{_iso(_past8)}"]).fetchone()
        st_val = c3.execute("SELECT status, rows FROM em_import_log WHERE dataset='valuation' "
                            "AND batch_key=?",
                            [f"{_iso(_today8)}~{_iso(_today8)}"]).fetchone()
        c3.close()
        chk("🔴 今天取空 ⇒ **不写台账批**（status=pending）⇒ A7「连续空批」不会再连坐",
            n_today == 0 and i_today.get("status") == "pending",
            (n_today, i_today.get("status"), i_today.get("ledger")))
        chk("🔴 过去日取空 ⇒ 仍写 empty（**真缺口信号不丢**）",
            st_past is not None and tuple(st_past) == ("empty", 0), st_past)
        chk("既有 empty 语义不变：非 T+1 族（valuation）今天取空照旧记 empty",
            st_val is not None and tuple(st_val) == ("empty", 0), st_val)
    except Exception as e:                                       # noqa: BLE001
        chk("🔴 T+1 族今天取空不记账（内存库）", False, f"{type(e).__name__}: {e}")

    # 🔴 DEF-20261024-01：原始层写失败 ⇒ 账本降级 `partial` 并点名（不许"湖里有、账本说 ok"）
    _r1 = _ledger_status_with_raw([{"x": 1}], 1, {"failed": 0})
    _r2 = _ledger_status_with_raw([{"x": 1}], 1, {"failed": 2})
    _r3 = _ledger_status_with_raw([], 0, {"failed": 2})
    chk("🔴 原始层写失败 ⇒ 账本 partial 且点名（NULL 修补：湖有数据但不可从原始层重建）；"
        "空应答仍记 empty（不因原始层把没数据说成有）",
        _r1 == ("ok", "") and _r2[0] == "partial" and "原始层写失败 2" in _r2[1]
        and _r3[0] == "empty", f"{_r1} / {_r2} / {_r3}")

    print("东财落地 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("东财落地")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(add_help=True, description="东财数据中心落地（六族）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--dataset", default="", help="逗号分隔，缺省全部六族")
    ap.add_argument("--date", default="", help="单日（YYYYMMDD）")
    ap.add_argument("--start", default="")
    ap.add_argument("--end", default="")
    ap.add_argument("--status", action="store_true", help="看账本与实存")
    ap.add_argument("--verify", action="store_true", help="账本 vs 实存对账（不拉数）")
    ap.add_argument("--interval", type=float, default=MIN_INTERVAL,
                    help="请求间隔秒（源级实测 >5/s 会封 IP；缺省 1.0）")
    ap.add_argument("--no-raw", action="store_true",
                    help="本次不落原始层（等价 ADATA_RAW_LAYER=0；只影响落盘，不影响取数）")
    ap.add_argument("--no-auto-prev", action="store_true",
                    help="关掉「请求日取空 ⇒ 回退上一交易日」（日频族；严格复现/对拍时用）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="只出计划：打印将写哪些表/区间/行数，不写湖、不写原始层、不落任何文件")
    args = ap.parse_args(argv)
    set_interval(args.interval)
    set_auto_prev(not args.no_auto_prev)
    if args.no_raw:
        set_raw(False)
        print(f"原始层：关闭（{raw_state()}）", flush=True)

    if args.self_test:
        return _self_test()
    if args.status:
        return show_status(args.json)
    if args.verify:
        good, bad = verify()
        if args.json:
            # 2026-12-01（DEF-20261110-37）：走共享层正本（`ok=False` 也带 data，与旧形态一致）。
            emit_envelope("verify", good, data={"bad": bad})
        else:
            print(("对账 PASS" if good else "对账 FAIL") + (f"：{bad}" if bad else "（账本 == 实存 == 接口声明）"))
        return 0 if good else 1

    if args.date:
        start = end = args.date
    elif args.start:
        start, end = args.start, (args.end or args.start)
    else:
        print("bad_args: 需要 --date 或 --start[--end]（或 --status/--verify/--self-test）")
        return 2
    names = [s.strip() for s in args.dataset.split(",") if s.strip()] or list(DATASETS)
    unknown = [n for n in names if n not in DATASETS]
    if unknown:
        print(f"bad_args: 未知数据集 {unknown}；可用 {sorted(DATASETS)}")
        return 2
    # 🔴 `--dry-run` 短路：**在 run_batch 之前**（那里才 `lake_attach(ro=False)` + 建表 +
    #    DELETE/INSERT + 原始层落盘）⇒ 计划里没有任何写路径。位置见 docs 与 dry_run矩阵.md。
    if args.dry_run:
        return plan(names, start, end, as_json=args.json, raw_on=not args.no_raw)
    try:
        res = run_batch(names, start, end, status=(None if args.json else print))
    except EmError as e:
        print(("bad_args: " if str(e).startswith("bad_args") else "error: ") + str(e)[:400])
        return 2 if str(e).startswith("bad_args") else 3
    except Exception as e:                                        # noqa: BLE001
        print(f"error: {type(e).__name__}: {str(e)[:400]}")
        return 3
    if args.json:
        # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`（逐字节等价）。
        emit_envelope("land", True, data=res)
    else:
        print(f"完成：{len(res)} 族，" + "，".join(f"{r['dataset']} {r['rows']} 行" for r in res))
        print("（账本 em_import_log 已更新；对账用 --verify）")
    return 0


if __name__ == "__main__":
    sys.exit(_LOG.run(main))

