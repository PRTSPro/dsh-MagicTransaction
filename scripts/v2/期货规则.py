# -*- coding: utf-8 -*-
r"""期货域规则层（**落地与质检共用一份**，2026-10-13 首版）

位置与职责照 `scripts\v2\研报规则.py` 的先例：口径写在一处，落地脚本与质检脚本都 import 它，
避免"落地一套、判据一套"。本文件**不联网、不写库**，只放常量、参数表与纯函数。

## 一、什么进"1 万元档"（老板 2026-10-13 的约束）

本金 `CAPITAL = 10,000` 元，**1 手**交易所保证金占本金：

| 档位 | 判据 | 含义 |
|:--|:--|:--|
| **主池 `primary`** | 单手保证金 ≤ `MARGIN_BUDGET_PRIMARY = 3000`（**30%**） | 做得起，且留得住浮亏 |
| **观察 `watch`** | ≤ `MARGIN_BUDGET_WATCH = 4000`（**40%**） | 能做但吃紧，只作研究/备用 |
| 出局 | > 4000 | 1 万元做不起（一手就顶到保证金线） |

判据是**机械的**（品种参数 × 实时价现算），不写死品种名单 —— 价格与保证金率会变。

## 二、口径来源与其边界（**不许含糊**）

| 参数 | 来源 | 口径与已知偏差 |
|:--|:--|:--|
| **保证金率** | 期货公司「当日保证金率」页（默认金鹏期货 `https://www.jifco.com.cn/baozhengjin/`） | **公司标准 = 交易所标准 + 上浮**。用它做筛选是**保守**的（比交易所口径更容易判"做不起"）；<br>⚠️ 它是**单一公司的报价**，老板实际开户的期货公司可能不同 ⇒ 产物里必须回显来源与日期 |
| 保证金**逐合约例外** | 同页备注列（`MA611保证金0.13` / `2703-2709合约保证金0.16`） | 不解析会**低估近月合约保证金**（结论级误差），故 `_futsrc.resolve_margin` 逐合约收敛 |
| **合约乘数** | 交易所合约细则页（**待补**）；未补前用东财清单**反推** `成交额/(成交量×均价)` 取整 | 反推值标 `est:em`，仅作兜底；质检对拍（实测 rb≈10、FG≈20、fu≈10 与真值一致） |
| tick / 手续费 / 夜盘时段 | 交易所合约细则与交易日历页（**待补**） | 未补齐前一律 `None`，**不猜**；引擎成本口径缺省值另行显式声明 |

## 三、日历与夜盘归属（D0-3 契约）

交易日 = A 股交易日历（节假日一致）。**夜盘归下一交易日**：
`小时 >= 18` 的 bar 属**严格晚于当日**的下一个交易日；`小时 < 6` 的 bar 属**当日**；其余属当日。
（实现见 `Calendar.trading_day`；非开市日的 bar 一律丢弃并计数，不塞进库。）
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

ROOT = Path(r"E:\A-data")
LAKE_CATALOG = ROOT / "ducklake_fut" / "catalog.db"
STATE_DIR = ROOT / "_state" / "期货"
MARGIN_CACHE = STATE_DIR / "保证金.json"

#: 本金与分档（见模块头 §一）
CAPITAL = 10_000.0
MARGIN_BUDGET_PRIMARY = 3_000.0
MARGIN_BUDGET_WATCH = 4_000.0

#: **数据落地**的品种门槛：名义价值 ≤ 5 万即落（≈ 保证金 ≤ 6,000 元，含观察档之外的一圈）
#: 理由：让"数据面"与"保证金来源"解耦 —— 保证金页抓不到时，数据链路照跑不误。
LAND_NOTIONAL_MAX = 50_000.0

#: **流动性闸**：主力合约当日成交额（元）下限。没有它，`纤维板/粳米/线材` 这类
#: "有持仓量但几乎不成交"的僵尸合约会凭 OI 排名挤进主池（2026-10-13 实测：主池里
#: 真出现了 FB；线材 WR 也进了落地集）—— 它们的价格是挂单挂出来的，回测结论不可信。
LIQ_MIN_AMOUNT = 1.0e8

#: 观察档之外、但**仍落数据**的名义上界（保单见上）
WATCH_NOTIONAL_HINT = 40_000.0


class Calendar:
    """交易日历 + **夜盘归属**映射（落地/质检共用）。"""

    def __init__(self, days: list[str]):
        self.days = sorted({str(d) for d in days})
        self._set = set(self.days)

    def is_open(self, d: str) -> bool:
        return d in self._set

    def next_open(self, d: str) -> str | None:
        """严格晚于 d 的下一个交易日。"""
        for x in self.days:
            if x > d:
                return x
        return None

    def trading_day(self, ts: datetime) -> str | None:
        r"""bar 时刻 → 交易日（夜盘归下一交易日）。非开市日返回 None（调用方丢弃）。

        🔴 **跨零点夜盘尾巴（2026-10-14 深度审查 FUT-DOMAIN-01 修）**：
        原实现 `hour<6` 分支只在"自然日=开市日"时才给 trading_day，否则返回 None ⇒
        **周五夜盘的 00:00–收盘段被整段静默丢弃**（实测：原始层 PB2611 有 68 条周六
        2026-10-10 00:01–01:00 真实成交，账本记 `drop:non_trading=56`，库内周六行数 0）。
        正确口径：**凌晨 bar 属于"上一个开市日所开的那场夜盘"** ⇒ 归属
        `next_open(上一个开市日)`；周六 00:30 → next_open(周五)=周一，长假期次晨同理。
        """
        d = ts.strftime("%Y%m%d")
        if ts.hour >= 18:
            return self.next_open(d)
        if ts.hour < 6:
            # 找"严格早于该自然日的最近一个开市日" = 本场夜盘的起始日
            prev = None
            for x in self.days:
                if x < d:
                    prev = x
                else:
                    break
            if prev is None:
                # 🔴 **日历首日**（没有"上一个开市日"可归）—— 2026-10-17 J3 重建验收实测：
                # 直接 `return None` 会让该日 00:00–06:00 的 bar **静默消失**
                # （B0/C0/FU0/L0/M0/TA0 的 1d `2009-01-05` 共 6 行 = 在役库有、重建没有）。
                # 语义上没有"前一场夜盘"（它不在本日历覆盖范围内）⇒ 归**当日**才是那根 bar 的
                # 真实归属（该日开市 ⇒ 归它；不开市 ⇒ 仍 None，不放宽）。
                return d if self.is_open(d) else None
            return self.next_open(prev)
        return d if self.is_open(d) else None

    def window(self, end: str, n: int) -> list[str]:
        """截至 end（含）的最近 n 个交易日。"""
        ds = [d for d in self.days if d <= end]
        return ds[-n:] if n > 0 else ds

    def session_closed(self, trading_day: str, now: datetime | None = None) -> bool:
        """该交易日是否**已收盘**（日盘 15:00 为界）⇒ 账本记 ok 还是 partial。"""
        now = now or datetime.now()
        end = datetime.strptime(trading_day, "%Y%m%d").replace(hour=15, minute=0, second=0)
        return now >= end


# ---------------------------------------------------------------- 品种静态参数表

#: 品种 → 静态参数。**只放已核过的值**；没核过的一律 `None`，由调用方走兜底并显式标注来源。
#: 字段：name 中文名 / exch 交易所 / multiplier 合约乘数 / price_tick 最小变动 / unit 乘数单位 /
#:       margin_exch 交易所保证金率（基准档，逐日可变）/ night_close 夜盘收盘 /
#:       fee_* 手续费（`fee_mode` 决定单位）/ src 出处
#:
#: 🔴 **手续费单位必须连读「收取方式」**（子代理 C 实测，2026-10-13）：
#:   `by_lot` = 元/手（绝对值）；`by_amount` = **成交额万分之几**（比例值，费率 = v/10000）。
#:   混读会差 100 倍——这是"成本假设决定结论"的又一入口。
#:
#: ⚠️ 2026-10-13 首版**只填了子代理 C 逐字核过的 7 个品种**（口径 = 交易所官网参数文件，
#:    抓取日 2026-10-12）。其余品种的 `multiplier` 运行时用东财清单反推（标 `est:em`），
#:    `margin_exch` 留空 —— **不许拿"看起来差不多"的值充数**（未验证就该是空）。
SPEC: dict[str, dict] = {
    "C": {"name": "玉米", "exch": "DCE", "multiplier": 10, "price_tick": 1.0, "unit": "吨/手",
          "margin_exch": 0.07, "night_close": "23:00",
          "fee_open": 1.2, "fee_close": 1.2, "fee_close_today": 1.2, "fee_mode": "by_lot",
          "src": "DCE contractInfo/tradingParam 2026-10-12"},
    "M": {"name": "豆粕", "exch": "DCE", "multiplier": 10, "price_tick": 1.0, "unit": "吨/手",
          "margin_exch": 0.07, "night_close": "23:00",
          "fee_open": 1.5, "fee_close": 1.5, "fee_close_today": 1.5, "fee_mode": "by_lot",
          "src": "DCE contractInfo/tradingParam 2026-10-12"},
    "MA": {"name": "甲醇", "exch": "CZCE", "multiplier": 10, "price_tick": 1.0, "unit": "吨/手",
           "margin_exch": 0.07, "night_close": None,
           "fee_open": 1.0, "fee_close": 1.0, "fee_close_today": 1.0, "fee_mode": "by_amount",
           "src": "CZCE FutureDataClearParams 2026-10-12（比例值⇒万分之几）"},
    "TA": {"name": "PTA", "exch": "CZCE", "multiplier": 5, "price_tick": 2.0, "unit": "吨/手",
           "margin_exch": 0.07, "night_close": None,
           "fee_open": 3.0, "fee_close": 3.0, "fee_close_today": 0.0, "fee_mode": "by_lot",
           "src": "CZCE FutureDataClearParams 2026-10-12（平今 0）"},
    "FG": {"name": "玻璃", "exch": "CZCE", "multiplier": 20, "price_tick": 1.0, "unit": "吨/手",
           "margin_exch": 0.09, "night_close": None,
           "fee_open": 2.0, "fee_close": 2.0, "fee_close_today": 2.0, "fee_mode": "by_lot",
           "src": "CZCE FutureDataClearParams 2026-10-12"},
    "SA": {"name": "纯碱", "exch": "CZCE", "multiplier": 20, "price_tick": 1.0, "unit": "吨/手",
           "margin_exch": 0.08, "night_close": None,
           "fee_open": 1.0, "fee_close": 1.0, "fee_close_today": 1.0, "fee_mode": "by_amount",
           "src": "CZCE FutureDataClearParams 2026-10-12（比例值⇒万分之几）"},
    "RB": {"name": "螺纹钢", "exch": "SHFE", "multiplier": 10, "price_tick": 1.0, "unit": "吨/手",
           "margin_exch": 0.07, "night_close": "23:00",
           "fee_open": None, "fee_close": None, "fee_close_today": None, "fee_mode": "by_amount",
           # 🔴 SHFE 参数文件**只有** TRADEFEERATION/TRADEFEEUNIT，**没有平今档**（C 实测）
           # ⇒ 平今只能人工维护或解析公告；空着 = 未验证，不许按 0 记。
           "src": "SHFE ContractDailyTradeArgument/Settlement 2026-10-12（平今缺档，未验证）"},
    # ── 以下为**已登记但参数未核**的品种：乘数走 est:em，其余留空（fail-closed）──────────
    "CS": {"name": "玉米淀粉", "exch": "DCE", "multiplier": 10, "price_tick": 1.0, "unit": "吨/手",
           # 乘数/tick 已核（DCE《合约及交割质量标准》：10 吨/手、1 元/吨）；
           # ⚠️ **手续费仍缺** ⇒ 仍不可回测（引擎 fail-closed）。DCE 的 `tradingParam` 页待抓。
           "src": "DCE 合约及交割质量标准（10 吨/手·1 元/吨）；手续费未核 ⇒ 留空"},
    # 2026-10-13 新核：CZCE `FutureDataClearParams`（**首页预热拿 WAF cookie 后 playwright 取**，
    # 纯 HTTP 与"直接 goto 文件"都 412）。**解析已过控制组**：用同一次解析复现了 MA(1.00 比例值)/
    # TA(3.00 绝对值·平今 0)/FG(2.00 绝对值·平今 2.00)/SA(1.00 比例值) 四个已知值。
    # RM 页面上 7 个合约的手续费**完全一致**（仅持仓限额不同，与本表无关）⇒ 可作品种级参数。
    # ⚠️ 平今 `0.00` 记作 **0（免费）**而非"沿用开仓"：依据 = FG 的平今列有非零值(2.00)，
    #    说明该列承载真实值；TA 的 0.00 亦与已核值一致。
    "RM": {"name": "菜粕", "exch": "CZCE", "multiplier": 10, "price_tick": 1.0, "unit": "吨/手",
           "margin_exch": 0.07, "night_close": None,
           "fee_open": 1.5, "fee_close": 1.5, "fee_close_today": 0.0, "fee_mode": "by_lot",
           "src": "CZCE FutureDataClearParams 2026-10-12（手续费 1.5 绝对值·平今 0·保证金 7%，"
                  "7 个合约完全一致）+ CZCE《菜籽粕期货业务细则》第三/五条（10 吨/手·1 元/吨）"},
    "JD": {"name": "鸡蛋", "exch": "DCE"},
    "CJ": {"name": "红枣", "exch": "CZCE", "multiplier": 5, "price_tick": 5.0, "unit": "吨/手",
           "margin_exch": 0.08, "night_close": None,
           "fee_open": 3.0, "fee_close": 3.0, "fee_close_today": 3.0, "fee_mode": "by_lot",
           "src": "CZCE FutureDataClearParams 2026-10-12（手续费 3.0 绝对值·平今 3.00·保证金 8%，"
                  "6 个合约一致）+ CZCE《干制红枣期货业务细则》第三/五条（5 吨/手·5 元/吨）"},
}


def spec_of(variety: str) -> dict:
    """取品种参数（没有就返回空 dict —— 调用方必须显式处理"未知"，不许默认值糊过去）。"""
    full = {"name": "", "exch": "", "multiplier": None, "price_tick": None, "unit": "",
            "margin_exch": None, "night_close": None, "fee_open": None, "fee_close": None,
            "fee_close_today": None, "fee_mode": "", "src": ""}
    full.update(SPEC.get(str(variety).upper()) or {})
    return full


def exch_of(variety: str) -> str:
    """品种所属交易所（SPEC 优先；否则查东财清单派生表，最后回落空串）。"""
    s = spec_of(variety)
    return str(s.get("exch") or "")


# ---------------------------------------------------------------- 保证金表（缓存 + 口径）

def load_margin_cache() -> dict:
    """读本地缓存的保证金表（抓不到源时的**唯一**兜底；缓存也没有 ⇒ 调用方必须 fail-closed）。"""
    if not MARGIN_CACHE.exists():
        return {}
    try:
        return json.loads(MARGIN_CACHE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 —— 缓存坏了当没有，但要让上层看见
        return {}


def save_margin_cache(payload: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MARGIN_CACHE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(MARGIN_CACHE)


def margin_row(cache: dict, variety: str) -> dict | None:
    rows = (cache or {}).get("rows") or []
    v = str(variety).upper()
    for r in rows:
        if str(r.get("variety")).upper() == v:
            return r
    return None


def margin_of(cache: dict, variety: str, symbol: str = "") -> tuple[float | None, str]:
    """该品种/合约的保证金率与口径标签：`(rate, basis)`。

    `basis`：`company:jifco@YYYY-MM-DD`（期货公司标准，带日期）/ `override:*`（逐合约例外）/
    `unknown`（表里没有 ⇒ **不许默认**，由上层判为"无法判定"）。
    """
    import _futsrc as FS
    row = margin_row(cache, variety)
    if not row:
        return None, "unknown"
    if symbol:
        try:
            rate, basis = FS.resolve_margin(variety, symbol, row)
        except Exception:  # noqa: BLE001
            rate, basis = row.get("margin"), "company"
        src = f"company:{(cache or {}).get('source', '')}@{(cache or {}).get('date', '')}"
        return rate, (f"{src}" if basis == "variety" else f"{src}/{basis}")
    return row.get("margin"), f"company:{(cache or {}).get('source', '')}@{(cache or {}).get('date', '')}"


# ---------------------------------------------------------------- 筛选判据

def tier(margin_per_lot: float | None, amount: float | None = None) -> tuple[bool, str]:
    """按单手保证金分档：`(in_scope, reason)`；两手都要过闸才算出局条件不成立：

    · 保证金未知 ⇒ 出局（`margin_unknown`，**fail-closed 不猜费率**）；
    · 成交额 < `LIQ_MIN_AMOUNT` ⇒ 出局（`illiquid:*`，僵尸合约）；
    · 保证金 ≤ 3000 ⇒ **主池**；≤ 4000 ⇒ 观察档（`watch:*`）；否则 `too_expensive:*`。
    """
    if margin_per_lot is None:
        return False, "margin_unknown"
    if amount is not None and amount < LIQ_MIN_AMOUNT:
        return False, f"illiquid:{amount / 1e8:.2f}亿"
    if margin_per_lot <= MARGIN_BUDGET_PRIMARY:
        return True, ""
    if margin_per_lot <= MARGIN_BUDGET_WATCH:
        return False, f"watch:{margin_per_lot:.0f}"
    return False, f"too_expensive:{margin_per_lot:.0f}"


def land_ok(notional: float | None) -> bool:
    """是否值得落数据（与保证金来源解耦的**名义**门槛）。"""
    return bool(notional) and notional <= LAND_NOTIONAL_MAX
