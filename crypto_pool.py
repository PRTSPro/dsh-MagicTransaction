# -*- coding: utf-8 -*-
r"""加密域**规则型滚动成员**（PIT 池）—— `crypto_roll:<N>:<LOOKBACK>[:<REBALANCE>][:<METRIC>]`。

缺陷单 `DEF-20261024-08`（加密域无 PIT 池/无逐日可交易集合）的**解析层**交付。

## 为什么要有它（一句话）

加密策略的 `CONFIG["universe"]` 此前只有两种写法：**硬编码符号串**（`crypto:BTCUSDT,…`，
一次性冻结，三年不换 ⇒ 幸存者偏差 + 覆盖不到当期热门标的）与 **`crypto:ALL`**
（528 只 × 990 天 5m ≈ 1.5 亿行，内存贴 85% 红线）。中间的"**规则声明的滚动池**"没有任何
表达能力，于是每个策略各写一遍排名 SQL —— 而"各写一遍排名"正是前视最容易发生的地方
（本单实测：固定池挑中的 40 只在 2026 年事件 h12 是 +151.4bp，被漏掉的 21 只只有 +58.4bp，
⇒ 固定池的回测数字**偏乐观**）。

## 语法（权威表在 `universe.py`，本模块只做**解析**与**计算**）

```
crypto_roll:<N>:<LOOKBACK>[:<REBALANCE>][:<METRIC>]
例： crypto_roll:top40:6M            # 前 40 / 过去 6 个月 ADV / 月度重排（缺省）
     crypto_roll:40:6M:half_year     # 显式半年重排（本缺陷单的原始动机场景）
     crypto_roll:30:90d:week:sum     # 90 天累计成交额，周度重排
```

| 字段 | 取值 | 缺省 | 说明 |
|:--|:--|:--|:--|
| `N` | 1~500 的整数（`top40` / `40` 两种写法等价） | 必填 | 取前 N 名 |
| `LOOKBACK` | `<n>M`（日历月）/ `<n>d`（天）/ `<n>w`（周） | 必填 | 排序窗口长度 |
| `REBALANCE` | `day`/`week`/`month`/`quarter`/`half_year`/`year` | `month` | **纯日历锚点**，与数据无关 |
| `METRIC` | `adv`（窗口内日均 `quote_volume`）/ `sum`（窗口内累计） | `adv` | 排序量 |

**为什么缺省 `month`（而不是缺陷单举例里的 `half_year`）**：本缺陷的症状就是"成员冻结太久、
漂移几十个百分点"；半年才重排等于把同一个病换个周期复发。月度重排 + 6 个月窗口是
"平滑（窗口）+ 纠偏（频率）"的折中。要半年语义就显式写 `half_year`，两者都能跑。

## PIT（无前视）语义 —— 这是本模块唯一的技术难点

**再平衡日 `r` 的成员只用 `ts < r` 的数据**（严格小于：`r` 当天 00:00 时，`r-1` 那根日线
刚好走完，可交易；`r` 当天的量要等 `r+1` 才知道 ⇒ **不许进窗口**）。

四道防线的**静态**部分：
1. 重排日只由**日历**决定（`_anchors()` 只吃日期，不读库）⇒ 不可能用未来数据挑重排时点；
2. 排序窗口 `[r - LOOKBACK, r)` 是**半开区间**，右端永不含 `r`；
3. 上市缓冲 `onboard_date <= r - buffer_days`（缺省 90 天）+ 覆盖率闸 `cov_days >=
   cov_ratio × min(窗口日历天, 上市以来天数)` ⇒ 新币的"上市首周巨量"进不来；
4. 排序键 `(metric DESC, symbol ASC)` —— **同值必须可判**，否则指纹不可复现。

**动态**部分（能不能自动验证）= `audit()` 的三条腿，见段 4。核心是**数据截断不变性**：
把数据源截断成"只含 `ts < r` 的行"再算一遍，成员必须**逐位相同**。

## 数据源（只读，`read_only=True` 经 `lakedb.lake_attach`）

| 表 | 用途 | 列 |
|:--|:--|:--|
| `crypto.kline` | 排序量 | `freq='1d'` 的 `quote_volume`（**现成**，不需要新源） |
| `crypto.symbol_meta` | 上市缓冲 | `onboard_date`（⚠️ **不是** `listed_at` —— 库里的真实列名） |

⚠️ 已知数据事实（2026-10-27 实测，`coverage` 段会回声）：`symbol_meta` 528 只、
`status` 全是 `TRADING`（快照，**无退市标记**）⇒ 退市只能靠覆盖率闸自然淘汰（实测有效）；
`kline` 里有 1 只（`PREDICTUSDT`）不在 `symbol_meta` 里 ⇒ **fail-closed 排除**但计数可见。

## 用法

```python
from strategy.crypto_pool import resolve_roll
res = resolve_roll("crypto_roll:top40:6M", "20230101", "20261022")
res["intervals"]        # [(symbol, date, date), …]  —— 与 A 股 pool_members 同形
res["members_sha256"]   # 成员指纹（区间级）
res["daily_sha256"]     # 成员指纹（逐日展开级）
res["meta"]             # 规则 / 重排日 / 覆盖率 / 短池日 —— 进回测产物
```

命令行（本文件自带，供审计与人工核对）：

```
%PY% -m strategy.crypto_pool --self-test                     # 合成小样本自检（不碰库）
%PY% -m strategy.crypto_pool --audit --start 20230101 --end 20261022
%PY% -m strategy.crypto_pool --spec crypto_roll:top40:6M --members-at 2026-01-01
%PY% -m strategy.crypto_pool --spec … --materialize --out-dir <目录>
```

写权边界：本模块**只读**加密库，不建表、不写 lake、不改 `ducklake_pools`（那是 A 股口径）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

try:                                     # 包内导入（正常路径）
    from .errors import BadArgs
except ImportError:                      # 直接 `python crypto_pool.py` 跑（审计/临时）
    class BadArgs(ValueError):           # noqa: D101 —— 与 errors.BadArgs 同为 bad_args 语义
        code = "bad_args"

        def __init__(self, message: str):
            super().__init__(message)
            self.message = message


__all__ = [
    "PREFIX", "parse_roll_spec", "is_roll_spec", "canonical_rule",
    "RollRule", "rebalance_dates", "resolve_roll", "members_at",
    "members_on", "members_on_date", "build_intervals", "daily_expand",
    "fingerprints", "audit", "materialize",
    "strategy_uses_in_universe", "require_in_universe", "check_opens_in_members",
    "RollError",
]


class RollError(BadArgs):
    """规则型滚动池的**可判定**失败（消息里必须说清是哪条规则、哪个日期、缺什么）。"""


PREFIX = "crypto_roll:"

#: 缺省参数（**唯一来源**：解析与文案都从这里取，不各写一份）
DEFAULT_REBALANCE = "month"
DEFAULT_METRIC = "adv"
DEFAULT_BUFFER_DAYS = 90        # 上市缓冲：新币至少上市 90 天才有资格入选
DEFAULT_COV_RATIO = 0.8         # 覆盖率闸：窗口内至少 80% 的应有天数真有成交额行

_REBALANCES = ("day", "week", "month", "quarter", "half_year", "year")
_METRICS = ("adv", "sum")

_LOOKBACK_RE = re.compile(r"^(\d{1,4})([Mdw])$")
_TOP_RE = re.compile(r"^(?:top)?(\d{1,3})$", re.IGNORECASE)
_SPEC_MAX_LEN = 96


# ============================================================ 段 1 · 规则解析


class RollRule:
    """一条已规范化的滚动池规则（不可变；`canonical` 是它的指纹前身）。"""

    __slots__ = ("top_n", "lookback_n", "lookback_unit", "rebalance", "metric",
                 "buffer_days", "cov_ratio", "raw")

    def __init__(self, top_n: int, lookback_n: int, lookback_unit: str,
                 rebalance: str, metric: str, buffer_days: int, cov_ratio: float,
                 raw: str):
        self.top_n = int(top_n)
        self.lookback_n = int(lookback_n)
        self.lookback_unit = str(lookback_unit)
        self.rebalance = str(rebalance)
        self.metric = str(metric)
        self.buffer_days = int(buffer_days)
        self.cov_ratio = float(cov_ratio)
        self.raw = str(raw)

    # ---- 规范化表示（指纹/产物/日志共用；**改这里等于改指纹**）----
    @property
    def canonical(self) -> str:
        """规范串：`crypto_roll:<N>:<n><unit>:<rebalance>:<metric>:buffer=<d>:cov=<r>`。

        为什么把 buffer/cov 也写进规范串：它们是**口径参数**，改了就换了池子；
        不写进去 ⇒ 两个口径不同的池子会有同一个指纹（"指纹相同但成员不同"是最坏的一类假绿）。
        """
        return (f"{PREFIX}{self.top_n}:{self.lookback_n}{self.lookback_unit}:"
                f"{self.rebalance}:{self.metric}:"
                f"buffer={self.buffer_days}:cov={self.cov_ratio:g}")

    @property
    def lookback_sql(self) -> str:
        """窗口长度在 SQL 里的字面量（`n` 与单位都已被正则限定，可安全内插）。"""
        unit = {"M": "MONTH", "d": "DAY", "w": "WEEK"}[self.lookback_unit]
        return f"INTERVAL {self.lookback_n} {unit}"

    def to_json(self) -> dict:
        return {
            "spec": self.raw, "canonical": self.canonical,
            "top_n": self.top_n,
            "lookback": f"{self.lookback_n}{self.lookback_unit}",
            "rebalance": self.rebalance, "metric": self.metric,
            "buffer_days": self.buffer_days, "cov_ratio": self.cov_ratio,
            "weights": "窗口内日均 quote_volume（adv）" if self.metric == "adv"
                       else "窗口内累计 quote_volume（sum）",
            "pit": "重排日 r 的成员只用 ts < r 的日线（半开区间，右端不含 r）",
        }

    def __repr__(self) -> str:                                   # pragma: no cover
        return f"RollRule({self.canonical})"

    def __eq__(self, other) -> bool:
        return isinstance(other, RollRule) and self.canonical == other.canonical

    def __hash__(self) -> int:
        return hash(self.canonical)


def is_roll_spec(spec) -> bool:
    """`spec` 是否是一条规则型滚动池声明（`universe.validate_universe` 的判据入口）。"""
    return isinstance(spec, str) and spec.strip().startswith(PREFIX)


def parse_roll_spec(spec: str, *, buffer_days: int | None = None,
                    cov_ratio: float | None = None) -> RollRule:
    """解析 `crypto_roll:…` → `RollRule`（**fail-closed**：任何歧义都拒，不猜）。

    `buffer_days` / `cov_ratio` 只允许**收紧**不允许放宽的说明：它们来自
    `CONFIG["crypto_roll"]`（策略侧声明），缺省取模块常量；非法值一律 `off`-gate 报错，
    因为"悄悄放宽覆盖率闸"会让成员里混进上市 3 天的币（前视/幸存者偏差都从这儿来）。
    """
    if not isinstance(spec, str):
        raise RollError(f"crypto_roll 声明须为 str，得到 {type(spec).__name__}: {spec!r}")
    s = spec.strip()
    if not s.startswith(PREFIX):
        raise RollError(f"不是 crypto_roll 声明：{spec!r}（应形如 crypto_roll:top40:6M）")
    if len(s) > _SPEC_MAX_LEN:
        raise RollError(f"crypto_roll 声明过长（{len(s)} > {_SPEC_MAX_LEN}）：{s[:48]!r}…")
    body = s[len(PREFIX):]
    fields = body.split(":")
    if not 2 <= len(fields) <= 4:
        raise RollError(
            f"crypto_roll 字段数不对（{len(fields)} 段，须 2~4 段）：{s!r} —— "
            f"形如 crypto_roll:<N>:<LOOKBACK>[:<REBALANCE>][:<METRIC>]，"
            f"例 crypto_roll:top40:6M / crypto_roll:40:6M:half_year")
    m_top = _TOP_RE.match(fields[0].strip())
    if m_top is None:
        raise RollError(f"crypto_roll 第 1 段须为整数 N（可写 top40）：{fields[0]!r}")
    top_n = int(m_top.group(1))
    if not 1 <= top_n <= 500:
        raise RollError(f"crypto_roll 的 N 须在 1~500，得到 {top_n}")
    m_lb = _LOOKBACK_RE.match(fields[1].strip())
    if m_lb is None:
        raise RollError(
            f"crypto_roll 第 2 段须为窗口长度 `<n>M|<n>d|<n>w`（如 6M / 90d / 12w）："
            f"{fields[1]!r}")
    lookback_n, lookback_unit = int(m_lb.group(1)), m_lb.group(2)
    if lookback_n < 1:
        raise RollError(f"crypto_roll 窗口长度须 ≥ 1，得到 {fields[1]!r}")
    rebalance = (fields[2].strip().lower() if len(fields) >= 3 and fields[2].strip()
                 else DEFAULT_REBALANCE)
    if rebalance not in _REBALANCES:
        raise RollError(
            f"crypto_roll 重排频率须为 {'/'.join(_REBALANCES)} 之一，得到 {rebalance!r}")
    metric = (fields[3].strip().lower() if len(fields) >= 4 and fields[3].strip()
              else DEFAULT_METRIC)
    if metric not in _METRICS:
        raise RollError(f"crypto_roll 排序量须为 {'/'.join(_METRICS)} 之一，得到 {metric!r}")
    buf = DEFAULT_BUFFER_DAYS if buffer_days is None else int(buffer_days)
    if buf < 0 or buf > 730:
        raise RollError(f"crypto_roll.buffer_days 须在 0~730，得到 {buf}")
    cov = DEFAULT_COV_RATIO if cov_ratio is None else float(cov_ratio)
    if not (0.1 <= cov <= 1.0):
        raise RollError(
            f"crypto_roll.cov_ratio 须在 0.1~1.0，得到 {cov} —— "
            f"低于 0.1 等于取消覆盖率闸（窗口里只要有 1 天成交额就能入选）")
    return RollRule(top_n, lookback_n, lookback_unit, rebalance, metric, buf, cov, s)


def canonical_rule(spec: str, **kw) -> str:
    """便捷：`crypto_roll:top40:6M` → 规范串（产物/日志/指纹用）。"""
    return parse_roll_spec(spec, **kw).canonical


def _as_rule(rule) -> RollRule:
    return rule if isinstance(rule, RollRule) else parse_roll_spec(rule)


# ============================================================ 段 2 · 重排日（纯日历）


def _parse_d8(v, what: str) -> date:
    """`YYYYMMDD` / `YYYY-MM-DD` / `date` → `date`（策略层 period 与 CLI 混用两种写法）。"""
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if re.fullmatch(r"\d{8}", s):
        return date(int(s[:4]), int(s[4:6]), int(s[6:]))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return date.fromisoformat(s)
    raise RollError(f"{what} 须为 YYYYMMDD 或 YYYY-MM-DD，得到 {v!r}")


def _anchors(rebalance: str, start: date, end: date) -> list[date]:
    """`(start, end]` 内的**日历锚点**（不含 start；start 由 `rebalance_dates` 自己补）。

    🔴 只吃日期、不读库：重排时点若依赖数据（如"成交额突增就重排"），
    就等于让未来数据决定"什么时候看过去" —— 那是最隐蔽的一类前视。
    """
    out: list[date] = []
    if rebalance == "day":
        d = start + timedelta(days=1)
        while d <= end:
            out.append(d)
            d += timedelta(days=1)
        return out
    if rebalance == "week":
        d = start + timedelta(days=1)
        while d <= end:
            if d.weekday() == 0:                      # 周一（UTC 日历，与 7×24 一致）
                out.append(d)
            d += timedelta(days=1)
        return out
    months = {"month": tuple(range(1, 13)), "quarter": (1, 4, 7, 10),
              "half_year": (1, 7), "year": (1,)}[rebalance]
    for y in range(start.year, end.year + 1):
        for m in months:
            d = date(y, m, 1)
            if start < d <= end:
                out.append(d)
    return sorted(out)


def rebalance_dates(rule, start, end) -> list[date]:
    """请求区间内的重排日序列（**首段从 `start` 起**，之后按日历锚点）。

    为什么首段必须是 `start`（而不是"下一个整月 1 号"）：否则 `start` 到首个锚点之间
    那些天**没有任何成员**，下游 `in_universe` 全 False ⇒ 策略那半个月静默不交易，
    而产物看不出异常。首段用 `start` 当日的 PIT 快照（窗口 `[start-LOOKBACK, start)`，
    全在过去）既补上这段，也不引入未来数据。
    """
    r = _as_rule(rule)
    s, e = _parse_d8(start, "start"), _parse_d8(end, "end")
    if e < s:
        raise RollError(f"区间非法：start {s} > end {e}")
    return [s] + _anchors(r.rebalance, s, e)


# ============================================================ 段 3 · 成员计算


def _lakedb():
    """取 v2 共享层 lakedb（与 `universe.py` 同一做法；路径单一来源，不另抄盘符）。

    仓根：容器里由 `ADATA_ROOT` 给，本机从 `__file__` 反推（`<仓根>/apps/strategy/crypto_pool.py`）。
    """
    root = os.environ.get("ADATA_ROOT") or str(Path(__file__).resolve().parents[2])
    v2 = os.path.join(root, "scripts", "v2")
    if v2 not in sys.path:
        sys.path.insert(0, v2)
    import lakedb
    return lakedb


def _q(v: str) -> str:
    """SQL 单引号字面量（本模块只拼**已校验**的整数/单位与库内字符串）。"""
    return "'" + str(v).replace("'", "''") + "'"


def connect(*, threads: int = 4, memory_limit: str = "4GB", temp_dir: str | None = None):
    """只读连接 + 挂载 `crypto` 库（调用方负责 close）。

    ⚠️ 内存纪律（AGENTS.md 硬约束 8）：默认 `memory_limit=4GB`（本机新研究脚本上限），
    `temp_directory` 用于窗口聚合的溢写。**绝不**读 1m 表 —— 本模块只碰 `freq='1d'`。
    """
    import duckdb
    con = duckdb.connect()
    con.execute(f"SET threads={int(threads)}; SET memory_limit={_q(memory_limit)}")
    if temp_dir:
        con.execute(f"SET temp_directory={_q(temp_dir)}")
    _lakedb().lake_attach(con, "crypto", alias="crypto", ro=True, use=False)
    return con


#: 窗口切换（**只给审计的负例对照用**）。`prev` = 唯一的生产口径。
#: `next` = "用未来窗口排名"（最典型的前视错误）、`all` = "用全历史累计排名"（隐蔽的一类）。
_WINDOW_PREV = "prev"
_WINDOWS = (_WINDOW_PREV, "next", "all")


def _window_sql(rule: RollRule, window: str) -> str:
    """构造 kline 与窗口表 `w` 的**范围连接条件**（`w.r` = 重排日 TIMESTAMP）。"""
    lb = rule.lookback_sql
    if window == _WINDOW_PREV:
        return f"k.ts >= w.r - {lb} AND k.ts < w.r"
    if window == "next":                 # 负例：窗口整体挪到重排日之后 = 看未来
        return f"k.ts >= w.r AND k.ts < w.r + {lb}"
    if window == "all":                  # 负例：用全历史（含未来）累计
        return "TRUE"
    raise RollError(f"未知窗口模式 {window!r}（允许 {_WINDOWS}）")


def _members_sql(rule: RollRule, n_windows: int, *, window: str,
                 trunc: str = "") -> str:
    """一次算完一批重排日的成员（`row_number <= N` 取前 N）。

    四步（顺序即语义）：
    1. `agg`：`w JOIN kline`（半开区间）→ 每 (重排日, 标的) 的 `sum/avg/cov_days`；
    2. `enr`：JOIN `symbol_meta`（取 `onboard_date`）→ 算上市缓冲与覆盖率分母 `exp_days`；
    3. `elig`：两道闸（上市缓冲 + 覆盖率）留下的**合格候选**；
    4. `top`：`row_number() ORDER BY metric DESC, symbol ASC <= N`（同值可判），
       并附 `n_elig` = 该日合格候选数（< N 的"短池日"要能被看见，见 `short_rebalances`）。

    `trunc`：PIT 自检用的**数据可得性**谓词（如 `AND k.ts < TIMESTAMP '…'`），
    加在最内层扫描上 —— 它模拟"站在那一天只能看到这些行"。
    """
    metric = "avg(k.quote_volume)" if rule.metric == "adv" else "sum(k.quote_volume)"
    win = _window_sql(rule, window)
    buf = int(rule.buffer_days)
    cov = float(rule.cov_ratio)
    return f"""
    WITH w AS (
      SELECT * FROM (VALUES {", ".join("(?, CAST(? AS TIMESTAMP))" for _ in range(n_windows))})
                    AS t(rid, r)
    ),
    agg AS (
      SELECT w.rid, k.symbol,
             sum(k.quote_volume)         AS sum_qv,
             {metric}                    AS metric_qv,
             count(k.quote_volume)       AS cov_days
      FROM w JOIN crypto.kline k ON {win}
      WHERE k.freq = '1d' {trunc}
      GROUP BY 1, 2
    ),
    enr AS (
      SELECT a.*, w.r AS r,
             CAST(m.onboard_date AS DATE) AS onboard,
             date_diff('day', CAST(w.r AS DATE) - {rule.lookback_sql}, CAST(w.r AS DATE))
               AS win_days
      FROM agg a JOIN w ON w.rid = a.rid
      LEFT JOIN crypto.symbol_meta m ON m.symbol = a.symbol
    ),
    elig AS (
      SELECT *, least(win_days, date_diff('day', onboard, CAST(r AS DATE))) AS exp_days
      FROM enr
      WHERE onboard IS NOT NULL
        AND onboard <= CAST(r AS DATE) - INTERVAL {buf} DAY
    ),
    ranked AS (
      SELECT rid, symbol, metric_qv, sum_qv, cov_days, exp_days,
             row_number() OVER (PARTITION BY rid ORDER BY metric_qv DESC, symbol ASC) AS rk
      FROM elig
      WHERE cov_days >= ceil({cov} * exp_days)
    ),
    counted AS (
      -- `count(*) OVER` 必须在**过滤前**算（窗口函数在 WHERE 之后求值 ⇒ 不能同层写）
      SELECT rid, symbol, metric_qv, cov_days, rk,
             count(*) OVER (PARTITION BY rid) AS n_elig
      FROM ranked
    )
    SELECT rid, symbol, metric_qv, cov_days, rk, n_elig
    FROM counted WHERE rk <= {int(rule.top_n)}
    ORDER BY rid, rk
    """


def _chunks(seq: list, size: int):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _query_members(rule: RollRule, dates: list[date], *, con, window: str,
                   data_until: date | None = None, chunk: int = 64) -> dict:
    """批量算成员 → `{date: [(symbol, metric_qv, cov_days, rk), …]}`（按 rk 有序）。

    `data_until`（PIT 自检用）：只让 `ts < data_until` 的行可见 —— 这就是"站在当天的
    数据可得性"下的重算。**生产路径传 None（= 全部历史都可见，但窗口本身已封住右端）**。
    """
    clean_dates = []
    for d in dates:
        # `data_until=d` 正是"站在 d 当天开盘前只能看到 ts < d 的行" ⇒ **d 本身要算**；
        # 只有 d 晚于截断点（那时这一天还没来）才跳过。
        if data_until is not None and d > data_until:
            clean_dates.append(None)
        else:
            clean_dates.append(d)
    out: dict = {}
    todo = [d for d in clean_dates if d is not None]
    trunc = "" if data_until is None else \
        f"AND k.ts < TIMESTAMP {_q(data_until.isoformat() + ' 00:00:00')}"
    for part in _chunks(todo, chunk):
        sql = _members_sql(rule, len(part), window=window, trunc=trunc)
        params: list = []
        for rid, d in enumerate(part):
            params += [rid, d.isoformat() + " 00:00:00"]
        rows = con.execute(sql, params).fetchall()
        by_rid: dict = {}
        for rid, sym, mq, cov_days, rk, n_elig in rows:
            by_rid.setdefault(int(rid), {"members": [], "n_eligible": int(n_elig)})
            by_rid[int(rid)]["members"].append((str(sym), float(mq), int(cov_days), int(rk)))
        for rid, d in enumerate(part):
            out[d] = by_rid.get(rid, {"members": [], "n_eligible": 0})
    return out


def members_at(rule, day, *, con=None, window: str = _WINDOW_PREV,
               data_until: date | None = None, _test: bool = False) -> dict:
    """单个重排日的成员（审计/核对用；生产路径走 `resolve_roll`）。

    ⚠️ `window` 除 `prev` 外的取值**只服务负例对照**（证明判据能变红），
    必须显式传 `_test=True` —— 生产代码永远不该把它传进来。
    """
    r = _as_rule(rule)
    if window not in _WINDOWS:
        raise RollError(f"未知窗口模式 {window!r}")
    if window != _WINDOW_PREV and not _test:
        raise RollError(
            f"window={window!r} 只用于自检的负例对照（会引入前视），"
            f"生产路径必须是 {_WINDOW_PREV!r}；确需对照请显式传 _test=True")
    d = _parse_d8(day, "day")
    own = con is None
    con = con or connect()
    try:
        res = _query_members(r, [d], con=con, window=window, data_until=data_until)
    finally:
        if own:
            con.close()
    got = res.get(d, {"members": [], "n_eligible": 0})
    return {
        "day": d.isoformat(),
        "symbols": [m[0] for m in got["members"]],
        "detail": got["members"],
        "n_eligible": got["n_eligible"],
        "window": window,
        "data_until": None if data_until is None else data_until.isoformat(),
    }


# ============================================================ 段 4 · 区间化与指纹


def build_intervals(rule, start, end, member_map: dict) -> list:
    """重排日成员 → **区间表** `[(symbol, valid_from, valid_to), …]`（A 股 `pool_members` 同形）。

    · 第 i 段有效区间 = `[r_i, r_{i+1} - 1 天]`；末段到 `end`（含）；
    · **相邻段仍保留的标的合并成一段**（"连续 3 个月都在池里"应是一段而不是三段）——
      合并后 `n_intervals` 是"换手次数"的量级，人一眼能看出池子在动；
    · 空成员段 → **fail-closed**（`RollError`）：中间某天全体落选会让下游静默不交易。
    """
    r = _as_rule(rule)
    s, e = _parse_d8(start, "start"), _parse_d8(end, "end")
    dates = rebalance_dates(r, s, e)
    per_sym: dict = {}
    for i, d in enumerate(dates):
        got = member_map.get(d)
        syms = [m[0] for m in got["members"]] if got else []
        if not syms:
            raise RollError(
                f"重排日 {d} 没有任何合格成员（规则 {r.canonical}）："
                f"检查 ① 该日之前的窗口 [{_lb_delta(r, d)}, {d}) 库内是否有日线"
                f"（`--coverage` 看数据水位；`1d` 自 2019-09-08 起）；"
                f"② 上市缓冲 {r.buffer_days} 天是否把所有人筛掉了；"
                f"③ 覆盖率闸 {r.cov_ratio} 是否过严（窗口内缺数太多）")
        vf = d
        vt = (dates[i + 1] - timedelta(days=1)) if i + 1 < len(dates) else e
        vt = min(vt, e)
        if vt < vf:
            vt = vf
        for sym in syms:
            per_sym.setdefault(sym, []).append((vf, vt))
    rows: list = []
    for sym, ivs in per_sym.items():
        ivs.sort()
        cur = None
        for vf, vt in ivs:
            if cur is not None and vf == cur[2] + timedelta(days=1):
                cur = (sym, cur[1], max(cur[2], vt))
            else:
                if cur is not None:
                    rows.append(cur)
                cur = (sym, vf, vt)
        if cur is not None:
            rows.append(cur)
    rows.sort(key=lambda t: (t[1], t[0]))
    return rows


def _lb_delta(rule: RollRule, d: date) -> date:
    """窗口左端（Python 侧算，与 SQL 的 `r - INTERVAL n MONTH` 独立实现，互为对拍）。"""
    if rule.lookback_unit == "d":
        return d - timedelta(days=rule.lookback_n)
    if rule.lookback_unit == "w":
        return d - timedelta(days=rule.lookback_n * 7)
    y, m = divmod(d.year * 12 + (d.month - 1) - rule.lookback_n, 12)
    m += 1
    day = min(d.day, _days_in_month(y, m))
    return date(y, m, day)


def members_on_date(intervals, day) -> list:
    r"""区间表 → **该日实际在池**的成员（字典序）。

    🔴 **与 `members_at(day)` 是两件事**（2026-10-27 实测踩过，务必分清）：

    | 函数 | 回答的问题 | 依赖 |
    |:--|:--|:--|
    | `members_at(day)` | 「**假如**在 `day` 当天重排，会选出谁」（窗口 `[day-LOOKBACK, day)`） | 只要 `day` |
    | `members_on_date(intervals, day)` / `members_on(...)` | 「`day` **实际**是哪些成员」（由**最近一次**已发生的重排段决定） | 需要**回测区间的** `intervals` |

    误用后果（真实案例）：拿 `members_at("2025-04-15")` 当"当日成员"去比对决策，
    会把成员误判成非成员（实测 3 个日期里 1 个漏判、1 个多判 2 只）。
    """
    d = _parse_d8(day, "day")
    return sorted({str(sym) for sym, vf, vt in intervals
                   if _parse_d8(vf, "valid_from") <= d <= _parse_d8(vt, "valid_to")})


def members_on(rule, day, start, end, *, con=None) -> dict:
    """便捷入口：在**回测区间 `[start, end]`** 下解析规则，取 `day` 当日的实际成员。

    ⚠️ `start`/`end` 必须是**那次回测自己的窗口**：重排段从 `start` 起算（首段 = `start`），
    换个 `start` 就换了一套重排段 ⇒ 成员可能不同。只给 `day`（拿不到区间）时只能退化成
    `members_at` 的口径（"假设当天重排"），那**不是**当日成员。

    返回 `{"day", "symbols", "n", "window": [start, end], "rebalance_dates"}`。
    """
    r = _as_rule(rule)
    s, e = _parse_d8(start, "start"), _parse_d8(end, "end")
    d = _parse_d8(day, "day")
    if not (s <= d <= e):
        raise RollError(
            f"members_on 的 day={d} 不在回测区间 [{s}, {e}] 内 —— 区间外的成员无从谈起"
            f"（重排段只在区间内定义）；若要「假如当天重排」的假设集，用 members_at()")
    res = resolve_roll(r, s, e, con=con)
    syms = members_on_date(res["intervals"], d)
    return {"day": d.isoformat(), "symbols": syms, "n": len(syms),
            "window": [s.isoformat(), e.isoformat()],
            "rule": r.canonical,
            "rebalance_dates": res["rebalance_dates"],
            "members_sha256": res["members_sha256"]}


def _days_in_month(y: int, m: int) -> int:
    if m == 2:
        return 29 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 28
    return 30 if m in (4, 6, 9, 11) else 31


def daily_expand(intervals: list, start, end) -> list:
    """区间表 → **逐日成员** `[(day, [symbol, …]), …]`（`in_universe` 列的直接来源）。"""
    s, e = _parse_d8(start, "start"), _parse_d8(end, "end")
    by_day: dict = {}
    for sym, vf, vt in intervals:
        d = max(vf, s)
        hi = min(vt, e)
        while d <= hi:
            by_day.setdefault(d, []).append(sym)
            d += timedelta(days=1)
    out = []
    d = s
    while d <= e:
        out.append((d, sorted(by_day.get(d, []))))
        d += timedelta(days=1)
    return out


def _sha_lines(lines: list) -> str:
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def fingerprints(intervals: list, daily: list) -> dict:
    """三个指纹（互相独立，缺一个就有"看起来对但其实换了池子"的死角）。

    · `members_sha256`：区间级 `symbol|from|to`（换手结构变了就变）；
    · `daily_sha256`：逐日展开 `day|sym1,sym2,…`（**下游真正消费的形态**，覆盖区间写法差异）；
    · `union_sha256`：全期并集（与 `universe._sha256_codes` **同一格式** = 排序代码行 join）
      ⇒ 可与 A 股池的 `sha256` 直接横向比。
    """
    iv_lines = [f"{s}|{vf.isoformat()}|{vt.isoformat()}" for s, vf, vt in intervals]
    day_lines = [f"{d.isoformat()}|{','.join(syms)}" for d, syms in daily]
    union = sorted({s for s, _, _ in intervals})
    return {
        "members_sha256": _sha_lines(sorted(iv_lines)),
        "daily_sha256": _sha_lines(day_lines),
        "union_sha256": _sha_lines(union),
        "n_intervals": len(intervals),
        "n_symbols": len(union),
        "n_days": len(daily),
    }


def _coverage(con, scan_from: date, scan_to: date) -> dict:
    """数据覆盖自证（缺口/残缺日**必须可见**，否则"成员为空"会被误读成"策略没信号"）。

    实测背景（2026-10-27）：`1d` 在 2026-10-23 之后每天只有 3~19 只（补数中，满水位是 528），
    若不报出来，一次"截至 2026-10-26"的重排会拿**残缺窗口**排名而不自知。

    **残缺日判据**（不要用"与全局中位数比"：早期宇宙本来只有 100 来只，那样会把
    2019~2022 全判成残缺）：与**前 14 天**的中位数比，低于其 50% 才算残缺。这样
    "宇宙自然长大"不误报、"某几天突然掉到个位数"必报。
    """
    lo = f"{scan_from.isoformat()} 00:00:00"
    hi = f"{scan_to.isoformat()} 23:59:59"
    rows = con.execute(
        f"""SELECT CAST(ts AS DATE) AS d, count(*) AS n
            FROM crypto.kline WHERE freq = '1d'
              AND ts BETWEEN TIMESTAMP {_q(lo)} AND TIMESTAMP {_q(hi)}
            GROUP BY 1 ORDER BY 1""").fetchall()
    counts = [(str(r[0]), int(r[1])) for r in rows]
    meta_n = int(con.execute("SELECT count(*) FROM crypto.symbol_meta").fetchone()[0])
    no_meta = [r[0] for r in con.execute(
        """SELECT DISTINCT symbol FROM crypto.kline WHERE freq = '1d'
           AND symbol NOT IN (SELECT symbol FROM crypto.symbol_meta)
           ORDER BY 1""").fetchall()]
    horizon = con.execute(
        "SELECT CAST(max(ts) AS DATE) FROM crypto.kline WHERE freq = '1d'").fetchone()[0]
    from statistics import median
    thin: list = []
    last_full = None
    prev: list = []
    for d, n in counts:
        if len(prev) >= 3 and n < 0.5 * median(prev):
            thin.append({"day": d, "n_symbols": n, "expected": int(median(prev))})
        else:
            last_full = d
        prev.append(n)
        if len(prev) > 14:
            prev.pop(0)
    return {
        "data_horizon": str(horizon) if horizon else None,
        "last_full_day": last_full,
        "scan": [scan_from.isoformat(), scan_to.isoformat()],
        "days_with_data": len(counts),
        "symbols_at_last_full_day": (dict(counts).get(last_full) if last_full else None),
        "thin_days": thin[-20:],          # 只留**最近** 20 个（早期的缺口已无影响）
        "thin_days_n": len(thin),
        "symbol_meta_n": meta_n,
        "kline_symbols_without_meta": no_meta,
    }


def resolve_roll(rule, start, end, *, con=None, scan_pad: bool = True) -> dict:
    """**解析一条滚动池规则** → 成员区间表 + 指纹 + 元数据（生产路径的唯一入口）。

    返回：
    ```
    {"rule": 规范串, "rule_fields": {...}, "period": [d0, d1],
     "rebalance_dates": ["…"], "intervals": [(sym, date, date), …],
     "daily": [(date, [sym, …]), …],           # 逐日成员（in_universe 的直接来源）
     "members_sha256"/"daily_sha256"/"union_sha256", "n_intervals", "n_symbols",
     "short_rebalances": [{"day":…, "n":…}],   # 合格数 < N 的重排日（可见，不静默）
     "meta": {...}}                            # 进回测产物（含 coverage）
    ```
    逐日展开**总是算**（990 天 × 40 只 = 4 万行，毫秒级）：它是 `daily_sha256` 的原料，
    而那个指纹覆盖的正是下游真正消费的形态。
    """
    r = _as_rule(rule)
    s, e = _parse_d8(start, "start"), _parse_d8(end, "end")
    dates = rebalance_dates(r, s, e)
    own = con is None
    con = con or connect()
    try:
        member_map = _query_members(r, dates, con=con, window=_WINDOW_PREV)
        cov = _coverage(con, _lb_delta(r, s) if scan_pad else s, e)
    finally:
        if own:
            con.close()
    intervals = build_intervals(r, s, e, member_map)
    daily = daily_expand(intervals, s, e)
    fp = fingerprints(intervals, daily)
    short = [{"day": d.isoformat(), "n": len(member_map.get(d, {}).get("members", [])),
              "n_eligible": int(member_map.get(d, {}).get("n_eligible", 0))}
             for d in dates if len(member_map.get(d, {}).get("members", [])) < r.top_n]
    meta = {
        "spec": r.raw,
        "rule": r.canonical,
        "rule_sha256": _sha_lines([r.canonical]),
        "rule_fields": r.to_json(),
        "period": [s.isoformat(), e.isoformat()],
        "rebalance_dates": [d.isoformat() for d in dates],
        "n_rebalances": len(dates),
        "n_intervals": fp["n_intervals"],
        "n_symbols": fp["n_symbols"],
        "members_sha256": fp["members_sha256"],
        "daily_sha256": fp["daily_sha256"],
        "union_sha256": fp["union_sha256"],
        "short_rebalances": short,
        "pit": ("重排日 r 的成员只用 ts < r 的 1d 日线；上市缓冲与覆盖率闸见 rule_fields；"
                "审计 = crypto_pool.audit() 三条腿"),
        "coverage": cov,
    }
    out = {
        "rule": r.canonical, "rule_fields": r.to_json(),
        "period": [s.isoformat(), e.isoformat()],
        "rebalance_dates": [d.isoformat() for d in dates],
        "intervals": intervals,
        "daily": daily,
        # 全期并集（装配层要"先把所有可能出现过的标的都读进来"，再按日打 in_universe 列）
        "codes": sorted({sym for sym, _, _ in intervals}),
        **{k: fp[k] for k in ("members_sha256", "daily_sha256", "union_sha256",
                              "n_intervals", "n_symbols")},
        "short_rebalances": short,
        "meta": meta,
    }
    if short:
        print(f"[crypto_roll] ⚠️ {len(short)}/{len(dates)} 个重排日的合格成员少于 N="
              f"{r.top_n}（最早的：{short[0]['day']} 只 {short[0]['n']} 只）—— "
              f"早期宇宙标的少是正常的，但**必须写进报告**（产物 meta.short_rebalances）",
              file=sys.stderr)
    return out


# ============================================================ 段 5 · 无前视审计


def _oracle_members(rule: RollRule, day: date, *, con, data_until: date | None = None) -> dict:
    """**Python 打样**（与 SQL 实现独立）：口径相同、实现不同，用它对拍 SQL。

    哲学同项目既有规矩（"口径在 Python 打样，实现另写，两侧互验"）：如果两边共用同一份
    SQL，那叫自我确认；这里左端日期用 `_lb_delta`（纯日历月算术）而不是 DuckDB 的
    `INTERVAL n MONTH`，聚合用 pandas 而不是 SQL 聚合 —— 任一侧写错都会露出来。
    """
    import pandas as pd
    lo = _lb_delta(rule, day)
    sql = (f"SELECT symbol, ts, quote_volume FROM crypto.kline "
           f"WHERE freq = '1d' AND ts >= TIMESTAMP {_q(lo.isoformat() + ' 00:00:00')} "
           f"AND ts < TIMESTAMP {_q(day.isoformat() + ' 00:00:00')}")
    if data_until is not None:
        sql += f" AND ts < TIMESTAMP {_q(data_until.isoformat() + ' 00:00:00')}"
    df = con.execute(sql).fetchdf()
    meta = {r[0]: r[1] for r in con.execute(
        "SELECT symbol, CAST(onboard_date AS DATE) FROM crypto.symbol_meta").fetchall()}
    win_days = (day - lo).days
    if df.empty:
        return {"symbols": [], "n_eligible": 0}
    df["quote_volume"] = pd.to_numeric(df["quote_volume"], errors="coerce")
    g = df.groupby("symbol")["quote_volume"].agg(["sum", "count", "mean"])
    rows = []
    for sym, rec in g.iterrows():
        onboard = meta.get(str(sym))
        if onboard is None:                                   # 无 meta ⇒ 不可判上市日 ⇒ 排除
            continue
        if data_until is not None and onboard >= data_until:  # 截断：当日还不存在这只标的
            continue
        if onboard > day - timedelta(days=rule.buffer_days):
            continue
        exp = min(win_days, (day - onboard).days)
        if int(rec["count"]) < rule.cov_ratio * exp:
            continue
        val = float(rec["mean"]) if rule.metric == "adv" else float(rec["sum"])
        rows.append((str(sym), val, int(rec["count"])))
    rows.sort(key=lambda t: (-t[1], t[0]))
    return {"symbols": [t[0] for t in rows[:rule.top_n]], "n_eligible": len(rows)}


def audit(rule, start, end, *, con=None, max_dates: int = 24,
          poison: bool = True) -> dict:
    """**无前视审计**（三条腿，缺一条都有死角）。

    腿 1（**对拍**）：SQL 实现 vs Python oracle，逐日逐成员相同；
    腿 2（**数据截断不变性**）：把数据源截断成"只含 `ts < r` 的行"再算一遍，成员必须逐位相同
        —— 这是唯一能抓住"读了未来数据"的判据（一个诚实的实现里它是恒真的）；
    腿 3（**负例对照**，能变红）：对 `next`（未来窗口）与 `all`（全历史累计）两种
        **故意写错**的实现跑同一条腿 2 判据，判据**必须报红**。
        如果负例也"通过"，说明判据是假绿的 ⇒ 本轮审计本身判红。

    返回 `{"ok": bool, "checks": [...], "fails": [...]}`；`ok=False` 即**不该上线**。
    """
    r = _as_rule(rule)
    s, e = _parse_d8(start, "start"), _parse_d8(end, "end")
    dates = rebalance_dates(r, s, e)
    sample = dates if len(dates) <= max_dates else \
        [dates[round(i * (len(dates) - 1) / (max_dates - 1))] for i in range(max_dates)]
    sample = sorted(set(sample))
    own = con is None
    con = con or connect()
    checks: list = []
    try:
        for d in sample:
            full = members_at(r, d, con=con)
            trunc = members_at(r, d, con=con, data_until=d)
            orc = _oracle_members(r, d, con=con)
            same_oracle = full["symbols"] == orc["symbols"]
            same_pit = full["symbols"] == trunc["symbols"]
            checks.append({
                "leg": "oracle", "day": d.isoformat(), "ok": bool(same_oracle),
                "n": len(full["symbols"]),
                "detail": None if same_oracle else {
                    "sql": full["symbols"], "oracle": orc["symbols"]},
            })
            checks.append({
                "leg": "pit_truncation", "day": d.isoformat(), "ok": bool(same_pit),
                "n": len(full["symbols"]),
                "detail": None if same_pit else {
                    "full": full["symbols"], "truncated": trunc["symbols"]},
            })
        if poison:
            for mode in ("next", "all"):
                caught = 0
                total = 0
                missed: list = []
                for d in sample:
                    bad_full = members_at(r, d, con=con, window=mode, _test=True)
                    bad_trunc = members_at(r, d, con=con, window=mode, data_until=d,
                                           _test=True)
                    total += 1
                    if bad_full["symbols"] != bad_trunc["symbols"]:
                        caught += 1
                    else:
                        # 抓不住的那天**要说出来**（典型：未来窗口里本身没有足够数据 ⇒
                        # 两种算法都给空集 ⇒ 不可区分。这不是判据失效，要能一眼看出来）
                        missed.append({"day": d.isoformat(),
                                       "n_full": len(bad_full["symbols"]),
                                       "n_truncated": len(bad_trunc["symbols"]),
                                       "why": "两种算法都返回同一集合（多为空集）"}
                                      if bad_full["symbols"] == bad_trunc["symbols"]
                                      else None)
                checks.append({
                    "leg": "poison_detected", "mode": mode, "ok": caught > 0,
                    "caught": caught, "total": total, "missed_days": missed,
                    "why": ("故意写错的实现必须被腿 2 判据抓住；一个都没抓住 ⇒ 判据假绿"),
                })
    finally:
        if own:
            con.close()
    fails = [c for c in checks if not c["ok"]]
    return {
        "ok": not fails, "rule": r.canonical,
        "period": [s.isoformat(), e.isoformat()],
        "sampled_dates": [d.isoformat() for d in sample],
        "n_checks": len(checks), "n_fails": len(fails),
        "checks": checks, "fails": fails,
    }


# ============================================================ 段 6 · 落盘


def materialize(rule, start, end, out_dir, *, con=None) -> dict:
    """把成员表落成 parquet + meta json（**原子落盘**：`.tmp` → `os.replace`）。

    为什么落 parquet：`resolve_roll()` 现场算一次 ~3s（月频/3 年窗口），而回测/研究报告
    经常要反复看"这一段池子是什么"。落盘形态与 A 股池语义同构（区间制 3 列），
    但**不写 `ducklake_pools`**（那是 A 股口径，改它会拖红池库体检）。
    """
    import pandas as pd
    res = resolve_roll(rule, start, end, con=con)
    out = os.path.abspath(out_dir)
    os.makedirs(out, exist_ok=True)
    pq = os.path.join(out, "crypto_roll_members.parquet")
    pj = os.path.join(out, "crypto_roll_meta.json")
    df = pd.DataFrame(
        [(s, vf.isoformat(), vt.isoformat()) for s, vf, vt in res["intervals"]],
        columns=["symbol", "valid_from", "valid_to"])
    tmp = pq + ".tmp"
    df.to_parquet(tmp, index=False)
    os.replace(tmp, pq)
    meta = dict(res["meta"])
    meta["members_parquet"] = pq
    meta["rows"] = int(len(df))
    tmpj = pj + ".tmp"
    with open(tmpj, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmpj, pj)
    out_res = dict(res)
    out_res.pop("daily", None)
    out_res["intervals"] = [(s, vf.isoformat(), vt.isoformat())
                            for s, vf, vt in res["intervals"]]
    out_res["members_parquet"] = pq
    out_res["meta_json"] = pj
    return out_res


# ============================================================ 段 7 · 锚点解析（给 loader/universe 接线段用）


def roll_specs_of(universe) -> list:
    """从 `CONFIG.universe` 里取规则型滚动池声明（多个则按声明序，**不合并**）。"""
    items = [universe] if isinstance(universe, str) else (universe or [])
    return [str(u).strip() for u in items if is_roll_spec(u)]


def resolve_roll_universe(universe, start, end, *, con=None) -> dict | None:
    """`CONFIG.universe` 里若有 `crypto_roll:` 项 → 解析成成员（否则 None）。

    **一条回测只允许一个滚动池**（两个池 = 并集 = 语义不明，且 `in_universe` 无法表达
    "这份成员来自哪条规则"）。与 `crypto:` 清单混用同样拒 —— 混用等于把两套口径并起来。
    """
    specs = roll_specs_of(universe)
    if not specs:
        return None
    if len(specs) > 1:
        raise RollError(
            f"一次回测只允许**一条** crypto_roll 规则，得到 {len(specs)} 条：{specs} —— "
            f"两条规则并集既无 `in_universe` 语义也无成员指纹可言")
    items = [universe] if isinstance(universe, str) else (universe or [])
    others = [str(u) for u in items
              if not is_roll_spec(u) and str(u).strip()]
    if others:
        raise RollError(
            f"crypto_roll 不能与其它 universe 项混用（得到 {others}）："
            f"滚动池的成员集必须只有一个来源，否则 `in_universe` 与指纹都对不上")
    return resolve_roll(specs[0], start, end, con=con)


# ============================================================ 段 9 · 消费端守卫（pipeline 用）


#: 策略源码里"真的用到了 `in_universe` 这一列"的判据（纯词边界匹配）。
_IN_UNIVERSE_RE = re.compile(r"\bin_universe\b")
#: 报错文案里最多列几个违约（诊断用，不是把整张表打印一遍）
_VIOL_MAX = 12


def strategy_uses_in_universe(src: str) -> dict:
    r"""静态扫描策略源码：**是否真的用了 `bars.in_universe`**（滚动池的成员约束靠它）。

    为什么需要这道闸（2026-10-27 实测，缺陷单 DEF-20261024-08）：`universe_mode="daily"` 在
    **A股/加密域只是"给策略一列"**，引擎**不读**它（全仓只有 `engine_fut.rs` 读，且只用于
    换月平仓）⇒ 策略 SQL 不写 `WHERE in_universe` 时，滚动池**对决策完全无效**，
    只决定"读进哪些标的"（= 并集）。实测：一份没写这列的滚动池回测，459 条开仓里
    **85 条（18.5%）落在当日非成员**，而产物指纹一切正常（`members_sha256` 两侧一致）——
    **判据全绿、结论无效**，正是本项目最怕的形状。

    口径与已知局限（写清，免得被当成沙箱）：
    · 跳过**整行 `#` Python 注释**（免得"注释里提了一句"就骗过判据）；
    · SQL 字符串里的 `--` 行注释**不剥**（策略 SQL 里极少提这个列名；真提了 ⇒ 是假通过，
      由 `check_opens_in_members()`（决策后兜底）兜住）；
    · 用**词边界**匹配：`in_universe_x` / `my_in_universe` 不算。
    """
    text = src or ""
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        if _IN_UNIVERSE_RE.search(line):
            hits.append({"line": i, "text": line.strip()[:120]})
    return {"found": bool(hits), "n": len(hits), "hits": hits[:_VIOL_MAX]}


def require_in_universe(src: str, rule=None) -> dict:
    """**守卫 A（静态早失败）**：滚动池策略没消费 `in_universe` ⇒ `RollError`（= bad_args / rc=2）。

    早于装配与引擎（成本 ≈ 0）：一条"忘了过滤"的策略在这里就被点名叫停，
    而不是跑完 20 分钟回测才拿到一份"池子没生效"的读数。
    """
    scan = strategy_uses_in_universe(src)
    if scan["found"]:
        return scan
    _r = (rule.canonical if isinstance(rule, RollRule)
          else str(rule or "crypto_roll:…"))
    raise RollError(
        f"滚动池的**逐日成员约束靠 `bars.in_universe` 这一列**，但策略 SQL/signals 里"
        f"一处都没用到它（规则 {_r}）⇒ 池子对决策**完全无效**，只会把并集全买一遍。\n"
        f"  修法（任选其一，写在策略的 signals/SQL 里）：\n"
        f"    ① `FROM bars WHERE in_universe`（最简）\n"
        f"    ② `FROM bars` 子查询里加 `CASE WHEN in_universe THEN … END`（保留非成员的历史行）\n"
        f"  为什么不用引擎兜底：A股/加密引擎**不读** `in_universe`（只有期货引擎用它做换月平仓），"
        f"域内既有的 A 股池策略（`examples\\ashare\\payoff_short_ashare.py`）同样是自己过滤的。\n"
        f"  ⚠️ 注意：`members_at(day)` 是「假如当天重排」的假设集，**不是**当日成员；"
        f"当日成员用 `members_on(rule, day, start, end)` 或 `--members-on`。")


def check_opens_in_members(decisions, intervals, start, end, *,
                           max_violations: int = _VIOL_MAX) -> dict:
    """**守卫 B（决策后兜底）**：开仓腿必须落在**当日成员**内（平仓腿放行）。

    为什么 A 之外还要 B：静态扫描只能证明"列名出现过"，证不了"条件写对了"
    （`OR in_universe` / `NOT in_universe` / 只对某个子查询生效 都骗得过 A）。

    开仓腿判据（按可靠性排序，取第一个存在的列）：
      · `reduce_only`：加密决策**必带**（`False` = 开仓腿；引擎契约见 `test_crypto.py` §9）；
      · `note`：含 `open`（加密的 `sig:open`）；
      · `action == "buy"`（最后兜底；⚠️ 双向域里 `sell` 也可能是开空，故**不作为首选**）。

    `decisions` 可传路径（parquet）或 DataFrame。返回 `{"ok", "n_opens", "n_violations",
    "violations", "n_closes", "closes_outside"}` —— **平仓在池外是正常的**（标的掉出池仍须能平），
    只统计不判红。
    """
    import duckdb
    s = _parse_d8(start, "start")
    e = _parse_d8(end, "end")
    con = duckdb.connect()
    try:
        if isinstance(decisions, str):
            q = f"SELECT * FROM read_parquet({_q(decisions)})"
        else:                                     # pandas.DataFrame
            con.register("_dec", decisions)
            q = "SELECT * FROM _dec"
        cols = [r[0] for r in con.execute(f"DESCRIBE ({q})").fetchall()]
        if not {"ts_code", "time"} <= set(cols):
            raise RollError(f"decisions 缺 ts_code/time 列，得到 {cols}")
        if "reduce_only" in cols:
            is_open = "COALESCE(reduce_only, FALSE) = FALSE"
        elif "note" in cols:
            is_open = "lower(CAST(note AS VARCHAR)) LIKE '%open%'"
        elif "action" in cols:
            is_open = "lower(CAST(action AS VARCHAR)) = 'buy'"
        else:
            raise RollError(f"decisions 无法判定开/平仓腿（列 {cols}）："
                            f"须有 reduce_only / note / action 之一")
        rows = con.execute(
            f"SELECT ts_code, CAST(time AS DATE) AS d, {is_open} AS is_open FROM ({q}) "
            f"WHERE ts_code IS NOT NULL AND time IS NOT NULL").fetchall()
    finally:
        con.close()
    ivs = [tuple(x) for x in intervals]
    opens = [(str(r[0]), r[1]) for r in rows if r[2]]
    closes = [(str(r[0]), r[1]) for r in rows if not r[2]]
    cache: dict = {}

    def _mem(d) -> set:
        key = d.isoformat()
        if key not in cache:
            cache[key] = set(members_on_date(ivs, d))
        return cache[key]

    viol = [(s_, d) for s_, d in opens if str(s_) not in _mem(d)]
    clo = [(s_, d) for s_, d in closes if str(s_) not in _mem(d)]
    return {
        "ok": not viol,
        "rule_window": [s.isoformat(), e.isoformat()],
        "n_opens": len(opens), "n_violations": len(viol),
        "violations": [{"symbol": s_, "day": d.isoformat()} for s_, d in viol[:max_violations]],
        "n_closes": len(closes), "closes_outside": len(clo),
        "note": "平仓在池外属正常（标的掉出池仍须能平）；只有开仓腿判红",
    }


# ============================================================ 段 10 · 自检（合成小样本逐条手算对拍）


def _fixture_con():
    """合成加密库（**不碰生产 lake**）：9 只标的 × 10 天，答案可手算。

    设计目标（每一只都在测一条规则）：
    · `AAA`/`BBB`/`DDD` 老标的、日量恒定 ⇒ 排序稳定，是"手算那 5 天"的基线；
    · `HHH` 老标的、量大 ⇒ 挤进前三（证明排序真在起作用）；
    · `JJJ` 老标的、**前高后低**（01-01/02 = 400，01-03 起 = 20）⇒ 改窗口长度（2d→4d）
      会换成员，用来证明"指纹对窗口参数敏感"；
    · `EEE` 量大但**刚上市 14 天** ⇒ 被上市缓冲（30 天）刷掉；
    · `FFF` 老标的、量大但**前 2 天无数据** ⇒ 被覆盖率闸（cov 0.8）刷掉，数据齐了又进来
      ⇒ **逐日成员会变化**（这是"滚动"两个字的直接证据）；
    · `GGG` 量大但**没有 symbol_meta** ⇒ fail-closed 排除且有计数；
    · `CCC` 老标的、量小 ⇒ 永远进不了前三（负对照：别把所有人选进来）。
    """
    import duckdb
    con = duckdb.connect(":memory:")
    con.execute("CREATE SCHEMA crypto")
    # ⚠️ 这是**普通 :memory: 表**（不是 DuckLake）⇒ executemany 安全
    #    （AGENTS.md 陷阱 5「DuckLake 上 executemany 是性能黑洞」不适用）。
    con.execute("""CREATE TABLE crypto.kline(
        symbol VARCHAR, freq VARCHAR, ts TIMESTAMP, quote_volume DOUBLE)""")
    con.execute("""CREATE TABLE crypto.symbol_meta(
        symbol VARCHAR, onboard_date TIMESTAMP, status VARCHAR)""")
    qv = {                        # 日成交额（USD）
        "AAA": 100.0, "BBB": 200.0, "CCC": 60.0, "DDD": 10.0,
        "EEE": 500.0, "FFF": 120.0, "GGG": 900.0, "HHH": 150.0,
    }
    onboard = {
        "AAA": "2023-01-01", "BBB": "2023-01-01", "CCC": "2023-06-01",
        "DDD": "2023-01-01", "EEE": "2023-12-20",      # 距 2024-01-03 只 14 天 ⇒ 缓冲刷掉
        "FFF": "2023-03-01", "HHH": "2023-12-01",      # 33 天 ⇒ 过缓冲但刚好过
        "JJJ": "2023-02-01",
    }
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(10)]
    rows = []
    for sym, v in qv.items():
        for d in days:
            if sym == "FFF" and d in (date(2024, 1, 1), date(2024, 1, 2)):
                continue                                # 前 2 天无数据（覆盖率闸的证据）
            rows.append((sym, "1d", f"{d.isoformat()} 00:00:00", v))
    for d in days:                                      # JJJ：前高后低
        rows.append(("JJJ", "1d", f"{d.isoformat()} 00:00:00",
                     400.0 if d <= date(2024, 1, 2) else 20.0))
    con.executemany("INSERT INTO crypto.kline VALUES (?,?,?,?)", rows)
    con.executemany("INSERT INTO crypto.symbol_meta VALUES (?,?,?)",
                    [(s, f"{v} 00:00:00", "TRADING") for s, v in onboard.items()])
    return con


_SELFTEST_EXPECT = {
    # 规则 = crypto_roll:3:2d:day:adv，buffer=30，cov=0.8；窗口 = [r-2d, r)（半开）
    # 手算（EEE 被上市缓冲刷、GGG 无 meta、CCC/DDD 排不上）：
    #   r=01-03 窗口 01-01..01-02：JJJ(400+400)/2=400 > BBB 200 > HHH 150 > AAA 100
    #   r=01-04 窗口 01-02..01-03：JJJ(400+20)/2=210 > BBB 200 > HHH 150
    #   r=01-05 窗口 01-03..01-04：JJJ=20 出局；FFF 两天齐 ⇒ 120 > AAA 100
    "2024-01-03": ["JJJ", "BBB", "HHH"],
    "2024-01-04": ["JJJ", "BBB", "HHH"],
    "2024-01-05": ["BBB", "HHH", "FFF"],
    "2024-01-06": ["BBB", "HHH", "FFF"],
    "2024-01-07": ["BBB", "HHH", "FFF"],
}


def self_test(*, verbose: bool = True) -> dict:
    """合成库自检（**hermetic**：不读生产库、可反复运行、答案手算写在上面）。

    六项（任一红 ⇒ `ok=False`）：
    S1 逐日成员 = 手算（前 5 个重排日逐条比）
    S2 规则解析 fail-closed（10 种坏规则必须报错，不能猜）
    S3 指纹稳定（同窗口两次相同）与敏感（改 N / 改窗口 / 改重排 / 改 buffer 必变）
    S4 PIT 截断不变性（合成库上重跑）
    S5 负例**必须**被抓住（`next` 未来窗口 / `all` 全历史）
    S6 区间化与逐日展开自洽（`daily_expand(intervals)` == 重排日成员的逐日结果）
    """
    def say(*a):
        if verbose:
            print(*a)

    out = {"ok": True, "checks": [], "fails": []}

    def rec(name, ok, detail=None):
        out["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            out["fails"].append({"name": name, "detail": detail})
            out["ok"] = False
        say(f"  {'PASS' if ok else '🔴 FAIL'}  {name}"
            + ("" if ok or detail is None else f"\n         detail={detail}"))

    con = _fixture_con()
    rule = parse_roll_spec("crypto_roll:3:2d:day:adv", buffer_days=30, cov_ratio=0.8)
    try:
        # ---- S0 重排日（纯日历函数的手算对拍；2026-10-27 实测这条抓过一次真 bug：
        #          `month` 锚点曾被写成只有 1 月 ⇒ 三年只有 4 个重排日）----
        say("S0 重排日 = 手算（六个频率的日历锚点）")
        anchor_cases = {
            ("month", "2024-01-15", "2024-04-02"): ["2024-01-15", "2024-02-01",
                                                    "2024-03-01", "2024-04-01"],
            ("quarter", "2024-01-15", "2024-12-31"): ["2024-01-15", "2024-04-01",
                                                      "2024-07-01", "2024-10-01"],
            ("half_year", "2024-01-15", "2024-08-02"): ["2024-01-15", "2024-07-01"],
            ("year", "2024-01-15", "2025-06-01"): ["2024-01-15", "2025-01-01"],
            # 2024-01-15 是周一 ⇒ 之后每个周一；首段仍是 start 当天
            ("week", "2024-01-15", "2024-01-31"): ["2024-01-15", "2024-01-22", "2024-01-29"],
            ("day", "2024-01-15", "2024-01-18"): ["2024-01-15", "2024-01-16",
                                                  "2024-01-17", "2024-01-18"],
        }
        bad_anchor = {}
        for (freq, s0, e0), want in anchor_cases.items():
            got_a = [d.isoformat() for d in rebalance_dates(
                parse_roll_spec(f"crypto_roll:3:2d:{freq}:adv"), s0, e0)]
            if got_a != want:
                bad_anchor[freq] = {"got": got_a, "want": want}
        rec("S0 六个重排频率的日历锚点逐条相同", not bad_anchor, bad_anchor)

        # ---- S1 逐日成员 vs 手算 ----
        say(f"S1 逐日成员 vs 手算（{rule.canonical}）")
        got = {}
        for d in list(_SELFTEST_EXPECT):
            got[d] = members_at(rule, d, con=con)["symbols"]
        rec("S1 手算对拍（前 5 个重排日逐条相同）",
            got == _SELFTEST_EXPECT,
            None if got == _SELFTEST_EXPECT else {"got": got, "want": _SELFTEST_EXPECT})
        # 附加：EEE / GGG / FFF 的处置要能被"为什么"解释（可见性）
        d3 = members_at(rule, "2024-01-05", con=con)
        rec("S1b 滚动真的在动（01-03 vs 01-05 成员不同）",
            members_at(rule, "2024-01-03", con=con)["symbols"] != d3["symbols"],
            {"0103": members_at(rule, "2024-01-03", con=con)["symbols"],
             "0105": d3["symbols"]})

        # ---- S2 坏规则 fail-closed ----
        say("S2 规则解析 fail-closed（坏规则必须报错）")
        bad = ["crypto_roll:", "crypto_roll:40", "crypto_roll:top:6M",
               "crypto_roll:40:6", "crypto_roll:40:6Y", "crypto_roll:0:6M",
               "crypto_roll:501:6M", "crypto_roll:40:6M:hourly",
               "crypto_roll:40:6M:month:vwap", "crypto_roll:40:6M:month:adv:x"]
        leaks = []
        for b in bad:
            try:
                parse_roll_spec(b)
            except BadArgs:
                continue
            leaks.append(b)
        rec("S2 10 条坏规则全部被拒", not leaks, {"accepted_but_should_fail": leaks})

        # ---- S3 指纹：稳定 + 敏感 ----
        #
        # 🔴 **口径（写清楚，别让后人"修"坏）**：成员指纹只对**成员真的变了**敏感。
        # 参数变了但成员恰好没变时，`members_sha256` 不变是**对的**（它是指纹不是参数哈希）；
        # 参数的留痕由 `rule_sha256` 承担 —— 产物里两栏都在，不许只留一栏。
        # 判据因此分两组：① 参数变 ⇒ `rule_sha256` 必变；② 成员真的变 ⇒ `members_sha256` 必变。
        say("S3 成员指纹（稳定 / 敏感）")
        fp1 = resolve_roll(rule, "2024-01-03", "2024-01-10", con=con)
        fp2 = resolve_roll(rule, "2024-01-03", "2024-01-10", con=con)
        rec("S3a 同窗口两次运行指纹逐位相同（成员 + 逐日 + 规则）",
            fp1["members_sha256"] == fp2["members_sha256"]
            and fp1["daily_sha256"] == fp2["daily_sha256"]
            and fp1["meta"]["rule_sha256"] == fp2["meta"]["rule_sha256"],
            {"a": fp1["members_sha256"], "b": fp2["members_sha256"]})
        variants = {
            # 成员**真的会变**的参数：N 变小 ⇒ 少一个人；窗口变长 ⇒ JJJ 的旧高量重新计入；
            # buffer 变短 ⇒ EEE（上市 14 天、量 500）进池；重排变稀 ⇒ 区间结构变。
            # ⚠️ 每个变体自带区间：4d 窗口在 01-03 起跑时窗口前段没有数据（覆盖率闸会把
            #    所有人刷掉 ⇒ 空池 fail-closed），故从 01-05 起跑 —— 这本身也是"空池必须
            #    报错而不是静默返回 0 只"的活证据。
            "N 3→2": ("crypto_roll:2:2d:day:adv", dict(buffer_days=30, cov_ratio=0.8),
                      "2024-01-03", "2024-01-10"),
            "窗口 2d→4d": ("crypto_roll:3:4d:day:adv", dict(buffer_days=30, cov_ratio=0.8),
                        "2024-01-05", "2024-01-10"),
            "buffer 30→1": ("crypto_roll:3:2d:day:adv", dict(buffer_days=1, cov_ratio=0.8),
                            "2024-01-03", "2024-01-10"),
            "重排 day→month": ("crypto_roll:3:2d:month:adv", dict(buffer_days=30, cov_ratio=0.8),
                            "2024-01-03", "2024-01-10"),
            # 成员**恰好不变**的参数：本 fixture 里每日量恒定 ⇒ sum 与 adv 的排序完全相同。
            "排序量 adv→sum": ("crypto_roll:3:2d:day:sum", dict(buffer_days=30, cov_ratio=0.8),
                            "2024-01-03", "2024-01-10"),
        }
        # 对照基线（按变体自己的区间取，否则"窗口 4d 从 01-05 起跑"没法与 01-03 的基线比）
        base_by_period = {}

        def _fp_of(spec, kw, s0, e0):
            key = (s0, e0)
            if key not in base_by_period:
                base_by_period[key] = resolve_roll(
                    parse_roll_spec("crypto_roll:3:2d:day:adv", **kw), s0, e0, con=con)
            return base_by_period[key]

        rule_same, member_same, member_changed, errored = [], [], {}, {}
        for name, (spec, kw, s0, e0) in variants.items():
            base = _fp_of(spec, kw, s0, e0)
            try:
                fv = resolve_roll(parse_roll_spec(spec, **kw), s0, e0, con=con)
            except RollError as ex:            # 空池 fail-closed 也算"行为变了"，但要记下来
                errored[name] = str(ex)[:90]
                rule_same.append(name)
                continue
            if fv["meta"]["rule_sha256"] == base["meta"]["rule_sha256"]:
                rule_same.append(name)
            if fv["members_sha256"] == base["members_sha256"]:
                member_same.append(name)
            else:
                member_changed[name] = {"base_intervals": base["n_intervals"],
                                        "variant_intervals": fv["n_intervals"]}
        rec("S3b 参数变 ⇒ rule_sha256 必变（5 个变体全部）", not rule_same,
            {"unchanged_rule_fingerprint": rule_same, "errored": errored})
        expect_change = {"N 3→2", "窗口 2d→4d", "buffer 30→1", "重排 day→month"}
        rec("S3c 成员真的变 ⇒ members_sha256 必变（N/窗口/buffer/重排 4 个变体）",
            expect_change.issubset(set(member_changed)),
            {"changed": sorted(member_changed),
             "should_have_changed_but_same": sorted(expect_change - set(member_changed))})
        rec("S3d 成员恰好没变 ⇒ 成员指纹不变、参数指纹变（不是假绿）",
            "排序量 adv→sum" in member_same,
            {"member_same": member_same, "why": "本 fixture 每日量恒定 ⇒ sum ∝ adv，"
                                                "排序结果相同；若成员指纹跟着参数变，"
                                                "说明它被写成了参数哈希（失去意义）"})
        # 空池必须 fail-closed（不许静默返回 0 只 —— 那在下游就是"策略没信号"）
        try:
            resolve_roll(parse_roll_spec("crypto_roll:3:60d:day:adv",
                                        buffer_days=30, cov_ratio=0.8),
                         "2024-01-03", "2024-01-10", con=con)
            empty_ok = False
        except RollError:
            empty_ok = True
        rec("S3e 窗口内无数据 ⇒ 空池 fail-closed（不静默 0 只）", empty_ok)

        # ---- S4 PIT 截断不变性（合成库）----
        say("S4 PIT 截断不变性（数据源只留 ts < r 的行，成员必须不变）")
        diff = {}
        for d in [date(2024, 1, 3) + timedelta(days=i) for i in range(8)]:
            a = members_at(rule, d, con=con)["symbols"]
            b = members_at(rule, d, con=con, data_until=d)["symbols"]
            if a != b:
                diff[d.isoformat()] = {"full": a, "truncated": b}
        rec("S4 截断后成员逐位相同", not diff, diff)

        # ---- S5 负例必须被抓住 ----
        say("S5 负例对照（未来窗口 / 全历史累计必须被判据抓住）")
        for mode in ("next", "all"):
            caught, total, first_same = 0, 0, None
            for d in [date(2024, 1, 3) + timedelta(days=i) for i in range(5)]:
                a = members_at(rule, d, con=con, window=mode, _test=True)["symbols"]
                b = members_at(rule, d, con=con, window=mode, data_until=d,
                               _test=True)["symbols"]
                total += 1
                if a != b:
                    caught += 1
                elif first_same is None:
                    first_same = {"day": d.isoformat(), "members": a}
            rec(f"S5 负例 {mode!r} 被抓住（{caught}/{total}）", caught > 0, first_same)
            say(f"        {mode}: caught {caught}/{total}")

        # ---- S6 区间/逐日自洽 ----
        say("S6 区间化与逐日展开自洽")
        res = resolve_roll(rule, "2024-01-03", "2024-01-10", con=con)
        exp = {}
        for d in res["rebalance_dates"]:
            exp[d] = members_at(rule, d, con=con)["symbols"]
        ok_s6 = True
        det = []
        for d, syms in res["daily"]:
            want = exp.get(d.isoformat())
            if want is None:            # 非重排日：沿用上一段
                prev = [k for k in sorted(exp) if k <= d.isoformat()]
                want = exp[prev[-1]] if prev else []
            # 比**集合**：`daily_expand` 出来是字典序（`in_universe` 不看顺序），
            # 而 `members_at` 给的是排名序（rk）—— 两者顺序含义不同，别拿顺序判红绿。
            if sorted(syms) != sorted(want):
                ok_s6 = False
                det.append({"day": d.isoformat(), "got": syms, "want": want})
        rec("S6 逐日展开 == 重排日成员（非重排日沿用上段）", ok_s6, det[:3] or None)
        rec("S6b 每一天都有成员（无空洞）",
            all(s for _, s in res["daily"]),
            [d.isoformat() for d, s in res["daily"] if not s])
        say(f"  规则 {res['rule']}\n  成员指纹 members_sha256={res['members_sha256'][:16]}… "
            f"daily_sha256={res['daily_sha256'][:16]}… n_intervals={res['n_intervals']}")

        # ---- S7 `members_at`（假设集）≠ `members_on`（当日成员）----
        # 2026-10-27 实测踩过：把 `members_at(day)` 当"当日成员"去比对决策，3 个日期里
        # 1 个漏判、1 个多判 2 只 ⇒ 差 1 只就会被读成"引擎开了非成员仓"。
        say("S7 `members_at`（假如当天重排）≠ 当日成员（这条最容易误读）")
        rmon = parse_roll_spec("crypto_roll:3:2d:month:adv", buffer_days=30, cov_ratio=0.8)
        day0 = "2024-01-08"          # 月频 ⇒ 本段只有 01-03 一个重排日
        m_on = members_on(rmon, day0, "2024-01-03", "2024-01-10", con=con)
        m_at = sorted(members_at(rmon, day0, con=con)["symbols"])   # 排名字典序比集合
        rec("S7a 当日成员（区间展开）≠ members_at 的假设集", sorted(m_on["symbols"]) != m_at,
            {"members_on": m_on["symbols"], "members_at": m_at})
        rec("S7b 当日成员恒等于**该段重排日**的成员（01-08 沿用 01-03 那一段）",
            sorted(m_on["symbols"]) == sorted(members_at(rmon, "2024-01-03", con=con)["symbols"]),
            {"on_0108": m_on["symbols"],
             "at_0103": members_at(rmon, "2024-01-03", con=con)["symbols"]})
        bad_window = None
        try:
            members_on(rmon, "2024-02-01", "2024-01-03", "2024-01-10", con=con)
        except RollError as e:
            bad_window = str(e)[:60]
        rec("S7c day 不在回测区间内 ⇒ fail-closed（不猜一个窗口）", bad_window is not None,
            bad_window)

        # ---- S8 守卫 A：策略没消费 `in_universe` 必须 fail-closed ----
        say("S8 守卫 A（静态早失败）：滚动池策略必须用 `bars.in_universe`")
        without = 'def signals(ctx):\n    return ctx.sql("SELECT ts_code, time, 1 AS signal FROM bars")\n'
        with_col = ('def signals(ctx):\n    return ctx.sql("SELECT ts_code, time, 1 AS signal '
                    'FROM bars WHERE in_universe")\n')
        commented = "# 记得用 in_universe！\ndef signals(ctx):\n    return ctx.sql(\"SELECT 1 FROM bars\")\n"
        caught_a = False
        try:
            require_in_universe(without, rule)
        except RollError:
            caught_a = True
        rec("S8a 没写 ⇒ 报 RollError（rc=2）", caught_a)
        rec("S8b 写了 ⇒ 通过", require_in_universe(with_col, rule)["found"])
        rec("S8c 只在 Python 注释里写了一句 ⇒ 仍算没写（不许被注释骗过）",
            not strategy_uses_in_universe(commented)["found"],
            strategy_uses_in_universe(commented))

        # ---- S9 守卫 B：决策的开仓腿必须落在当日成员内（平仓放行）----
        say("S9 守卫 B（决策后兜底）：开仓 ⊆ 当日成员；平仓允许在池外")
        import pandas as pd
        mem_0108 = members_on_date(res["intervals"], "2024-01-08")
        outsider = next(s for s in res["codes"] if s not in mem_0108)
        insider = mem_0108[0]
        df_bad = pd.DataFrame([
            # 开仓腿：一个成员 + 一个非成员（必须被抓）
            {"ts_code": insider, "time": "2024-01-08 10:00:00", "reduce_only": False},
            {"ts_code": outsider, "time": "2024-01-08 11:00:00", "reduce_only": False},
            # 平仓腿：非成员（**正常**，掉出池要能平）
            {"ts_code": outsider, "time": "2024-01-09 12:00:00", "reduce_only": True},
        ])
        ck = check_opens_in_members(df_bad, res["intervals"], "2024-01-03", "2024-01-10")
        rec("S9a 非成员开仓被抓（点名 symbol + day）",
            (not ck["ok"]) and ck["n_violations"] == 1
            and ck["violations"][0]["symbol"] == outsider,
            {"n_violations": ck["n_violations"], "violations": ck["violations"]})
        rec("S9b 非成员**平仓**不判红（只统计）",
            ck["closes_outside"] == 1 and ck["n_closes"] == 1, {"closes_outside": ck["closes_outside"]})
        df_ok = df_bad[df_bad["reduce_only"]]          # 只剩平仓腿 ⇒ 没有开仓
        rec("S9c 只有平仓腿 ⇒ ok（不会因为平仓在池外误报）",
            check_opens_in_members(df_ok, res["intervals"],
                                   "2024-01-03", "2024-01-10")["ok"])
    finally:
        con.close()
    return out


# ============================================================ 段 11 · CLI


def _main(argv=None) -> int:
    import argparse
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # GBK 控制台防炸
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        prog="strategy.crypto_pool",
        description="加密规则型滚动成员（PIT 池）：解析 / 审计 / 落盘（只读加密库）")
    ap.add_argument("--self-test", action="store_true", help="合成小样本自检（不碰库）")
    ap.add_argument("--audit", action="store_true", help="无前视审计（读真实库，只读）")
    ap.add_argument("--spec", default="crypto_roll:top40:6M", help="滚动池规则声明")
    ap.add_argument("--start", default="20230101", help="起始日 YYYYMMDD")
    ap.add_argument("--end", default="20261022", help="截止日 YYYYMMDD")
    ap.add_argument("--members-at", default=None,
                    help="【假设集】假如在这一天重排会选出谁（YYYY-MM-DD）")
    ap.add_argument("--members-on", default=None,
                    help="【当日成员】该日实际在池的标的（YYYY-MM-DD）—— 必须配 --start/--end "
                         "= 那次回测自己的窗口；两者混用是最常见的误读")
    ap.add_argument("--materialize", action="store_true", help="落 parquet + meta json")
    ap.add_argument("--out-dir", default=None, help="落盘目录（--materialize 必填）")
    ap.add_argument("--max-dates", type=int, default=24, help="审计抽样重排日数上限")
    ap.add_argument("--json", action="store_true", help="机器可读输出（stdout 单对象）")
    a = ap.parse_args(argv)

    try:
        if a.self_test:
            r = self_test(verbose=not a.json)
            if a.json:
                print(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                print(f"\n自检 {'通过 ✅' if r['ok'] else '失败 🔴'}"
                      f"（{len(r['checks']) - len(r['fails'])}/{len(r['checks'])}）")
            return 0 if r["ok"] else 1
        rule = parse_roll_spec(a.spec)
        if a.members_at:
            r = {"rule": rule.canonical, **members_at(rule, a.members_at)}
            print(json.dumps(r, ensure_ascii=False, indent=1) if a.json
                  else f"{a.members_at} 成员 {len(r['symbols'])} 只（合格池 {r['n_eligible']}）："
                       f"{', '.join(r['symbols'])}")
            return 0
        if a.members_on:
            r = members_on(rule, a.members_on, a.start, a.end)
            if a.json:
                print(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                print(f"{r['day']} 当日成员 {r['n']} 只（回测窗口 {r['window'][0]}~{r['window'][1]}，"
                      f"重排日 {', '.join(r['rebalance_dates'])}）：\n  {', '.join(r['symbols'])}")
                print("  ⚠️ 当日成员取决于**回测窗口起点**（首段 = start）；"
                      "只给日期而不给那次回测的 start/end，得到的会是别的池子。",
                      file=sys.stderr)
            return 0
        if a.audit:
            r = audit(rule, a.start, a.end, max_dates=a.max_dates)
            if a.json:
                print(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                print(f"审计规则 {r['rule']}  [{r['period'][0]} ~ {r['period'][1]}]"
                      f"  抽样 {len(r['sampled_dates'])} 个重排日")
                for c in r["checks"]:
                    tag = "PASS" if c["ok"] else "🔴 FAIL"
                    tail = (f"mode={c['mode']} caught={c['caught']}/{c['total']}"
                            if c.get("mode") else f"{c.get('day')} n={c.get('n')}")
                    print(f"  {tag}  {c['leg']:<14} {tail}")
                    if not c["ok"]:
                        print(f"        detail={json.dumps(c['detail'], ensure_ascii=False)}")
                print(f"\n审计 {'通过 ✅' if r['ok'] else '失败 🔴'} "
                      f"（{r['n_checks'] - r['n_fails']}/{r['n_checks']}）")
            return 0 if r["ok"] else 1
        if a.materialize:
            if not a.out_dir:
                print("[bad_args] --materialize 需要 --out-dir", file=sys.stderr)
                return 2
            r = materialize(rule, a.start, a.end, a.out_dir)
            print(json.dumps({k: v for k, v in r.items() if k != "intervals"},
                             ensure_ascii=False, indent=1) if a.json else
                  f"落盘完成：{r['members_parquet']}\n"
                  f"  规则 {r['rule']}\n  区间 {r['n_intervals']} 段 / 标的 {r['n_symbols']} 只\n"
                  f"  成员指纹 {r['members_sha256']}\n  逐日指纹 {r['daily_sha256']}")
            return 0
        # 缺省：打印解析结果 + 覆盖自证
        res = resolve_roll(rule, a.start, a.end)
        brief = {k: v for k, v in res.items() if k not in ("intervals", "daily", "meta")}
        brief["intervals_head"] = [(s, str(vf), str(vt))
                                   for s, vf, vt in res["intervals"][:12]]
        brief["coverage"] = res["meta"]["coverage"]
        print(json.dumps(brief, ensure_ascii=False, indent=1, default=str))
        return 0
    except BadArgs as e:
        print(f"[bad_args] {e}", file=sys.stderr)
        return 2
    except Exception as e:                                   # noqa: BLE001
        import traceback
        print(f"[error] {type(e).__name__}: {e}", file=sys.stderr)
        if os.environ.get("ADATA_DEBUG"):
            traceback.print_exc()
        return 3


if __name__ == "__main__":                                   # pragma: no cover
    sys.exit(_main())
