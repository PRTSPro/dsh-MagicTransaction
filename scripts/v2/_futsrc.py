# -*- coding: utf-8 -*-
r"""期货域数据源适配层（新浪分钟/日线 + 东财合约清单）—— 2026-10-13 首版

**只管"怎么取、怎么解析"，不含业务口径**：合约静态参数（乘数/保证金/手续费/时段）在
`scripts\v2\期货规则.py`；落地流程在 `scripts\v2\落地\期货日更.py`；判据在 `质检\期货质检.py`。

## 源与实测能力（2026-10-13 本机实测，证据在 工作区\期货域_20261013\_probe\）

| 端点 | 能力 | 硬限制 |
|:--|:--|:--|
| 新浪 `InnerFuturesNewService.getFewMinLine?symbol=<C>&type=<T>` | 分钟 K 线，**每次固定 1023 根** | `count/start/page` **被忽略**；1m≈4 交易日、5m≈1 月、15m≈2.2 月、30m≈4.3 月、60m≈9 月 |
| 新浪 `...getDailyKLine?symbol=<C>` | 日线，**主力连续 12 年**（2857 根） | 具体合约只有其挂牌期 |
| 东财 `futsseapi.eastmoney.com/list/<市场码>` | **全交易所合约清单**：代码/名称/最新价/成交量/成交额/**持仓量**/涨跌停 | 名称是 **GBK**；列表里混有「连续/指数」伪码（`rbm`/`mm`/`FGM`），须过滤 |

**字段口径（逐条实测，不靠猜）**

- 新浪分钟：`{"d":"2026-10-08 21:12:00","o","h","l","c","v","p"}` —— `d` 是 **Asia/Shanghai 本地时间**，
  `v` = 成交量（手），`p` = **持仓量（手）**，**没有成交额**。
- 新浪日线：`{"d":"2026-10-12","o","h","l","c","v","p","s"}` —— `s` = **结算价**（逐日盯市基准）。
- 东财清单：`dm`（代码，郑商所是 **3 位月份** `FG701`）、`name`（GBK）、`p`（最新价）、`vol`（成交量）、
  `cje`（成交额，元）、`ccl`（持仓量，手）、`uid`（`SHFE|rb2701`）。

## 代码映射（三种写法必须能互转）

| 层 | 写法 | 说明 |
|:--|:--|:--|
| 规范码（本仓 `symbol`） | `MA2701.CZCE` | 交易所后缀；与 A 股 `600000.SH` 不重叠 |
| 新浪 | `MA2701` | **统一 4 位月份**（实测 `MA701` 返回 null ⇒ 郑商所 3 位不可用） |
| 东财清单 | 郑商所 `FG701`（3 位）/ 其余 `rb2701`（小写） | 需 `to_canonical()` 归一 |

## 纪律

- 一律 `Session().trust_env = False`（本机注册表级系统代理会劫持 TLS，见 free-source-data 铁律 1）。
- **不猜**：字段缺失就返回 `None`（例如分钟级无成交额），由调用方决定是否 fail-closed。
- 每次请求之间的节奏由调用方控制（本模块只提供 `pause` 参数）。
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime
from typing import Callable

import requests

# ---------------------------------------------------------------- 交易所

#: 东财市场码 → (交易所后缀, 中文名)。**实测确定**（2026-10-13）：
#: 113/114/115/142/220/225 分别对应 上期所/大商所/郑商所/上期能源/中金所/广期所；
#: 8=中金所另一组代码、118=上海黄金交易所（现货延期，非期货）、221/226=期权，均**不采**。
MARKETS: dict[int, tuple[str, str]] = {
    113: ("SHFE", "上期所"),
    114: ("DCE", "大商所"),
    115: ("CZCE", "郑商所"),
    142: ("INE", "上期能源"),
    220: ("CFFEX", "中金所"),
    225: ("GFEX", "广期所"),
}

#: 交易所后缀 → 东财市场码（反查）
MARKET_OF_EXCH: dict[str, int] = {v[0]: k for k, v in MARKETS.items()}

#: 新浪分钟 `type` 参数 ↔ 本仓 freq 名
SINA_FREQ: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}
FREQ_OF_SINA: dict[int, str] = {v: k for k, v in SINA_FREQ.items()}

#: 本仓全部周期（含日线；日线走 `getDailyKLine`）
FREQS: tuple[str, ...] = ("1m", "5m", "15m", "30m", "60m", "1d")

#: 真合约代码：1~2 个字母 + 3~4 位月份（用于剔掉 `rbm`/`mm`/`FGM` 这类连续/指数伪码）
_RE_CONTRACT = re.compile(r"^[A-Za-z]{1,2}\d{3,4}$")

DEFAULT_PAUSE = 0.25
DEFAULT_RETRY = 3
DEFAULT_BACKOFF = (0.6, 1.8, 4.0)


class FutSourceError(RuntimeError):
    """源侧不可用（网络/解析/限流）—— 调用方据此记 fail，**不许静默当空数据**。"""


# ---------------------------------------------------------------- HTTP

def session(referer: str = "https://finance.sina.com.cn/") -> requests.Session:
    s = requests.Session()
    # 🔴 铁律：本机注册表级系统代理会劫持 TLS —— 清环境变量不够，必须 trust_env=False
    s.trust_env = False
    s.headers.update({
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
        "Referer": referer,
    })
    return s


def _get(s: requests.Session, url: str, *, retry: int = DEFAULT_RETRY,
         timeout: float = 20.0, referer: str | None = None) -> requests.Response:
    """带重试的 GET；失败抛 [`FutSourceError`]（不返回空对象 —— 静默降级是大忌）。"""
    last: Exception | None = None
    for i in range(max(1, retry)):
        try:
            r = s.get(url, timeout=timeout,
                      headers={"Referer": referer} if referer else None)
            if r.status_code >= 400:
                raise FutSourceError(f"HTTP {r.status_code} {url}")
            return r
        except Exception as e:  # noqa: BLE001 —— 网络类异常统一重试
            last = e
            if i + 1 < retry:
                time.sleep(DEFAULT_BACKOFF[min(i, len(DEFAULT_BACKOFF) - 1)])
    raise FutSourceError(f"{type(last).__name__}: {last} —— {url}")


# ---------------------------------------------------------------- 东财：合约清单

def em_list(s: requests.Session, market: int, *, page_size: int = 400,
            sink: Callable[[requests.Response], None] | None = None) -> dict:
    """取某交易所的**全量合约清单**（东财 `futsseapi`）。

    返回 `{"total": int, "list": [rec, ...]}`，`rec` 已解码为 dict（`name` 为 GBK 原文）。
    ⚠️ 列表按 **持仓量降序**（`orderBy=ccl`）—— 调用方可据此直接取主力。
    `sink` = 原始层字节旁路（AGENTS.md 硬约束 3b：进 lake 前先落源原样字节）。
    """
    url = (f"https://futsseapi.eastmoney.com/list/{market}?orderBy=ccl&sort=desc"
           f"&pageSize={page_size}&pageIndex=0")
    r = _get(s, url, referer="https://quote.eastmoney.com/")
    if sink is not None:
        sink(r)
    raw = r.content
    txt = raw.decode("utf-8", "replace")
    if "\ufffd" in txt:                       # 实测：名称是 GBK，整体按 GBK 再解一次
        txt = raw.decode("gbk", "replace")
    try:
        j = json.loads(txt)
    except Exception as e:  # noqa: BLE001
        raise FutSourceError(f"东财清单解析失败：{e}；头 120 字节={raw[:120]!r}") from e
    lst = j.get("list") or []
    return {"total": int(j.get("total") or 0), "list": [x for x in lst if isinstance(x, dict)]}


def is_real_contract(code: str) -> bool:
    """真合约码（排除 `rbm`/`mm`/`FGM` 这类连续/指数伪码）。"""
    return bool(_RE_CONTRACT.match(str(code or "")))


def variety_of(code: str) -> str:
    """合约码 → 品种码（大写字母部分）：`rb2701`→`RB`、`FG701`→`FG`。"""
    m = re.match(r"^([A-Za-z]+)", str(code or ""))
    return m.group(1).upper() if m else ""


def to_sina(canonical: str) -> str:
    """规范码 → 新浪代码：`MA2701.CZCE` → `MA2701`（去掉交易所后缀）。"""
    return str(canonical).split(".", 1)[0]


def expand_month3(code: str, *, today: date | None = None) -> str:
    r"""郑商所 **3 位月份** → 4 位：`FG701` → `FG2701`。

    规则：首位数字 = 年份个位，按**当前十年**展开；展开结果早于"去年"则进位十年
    （例：2026 年看 `FG510` → 2025 年 10 月，仍在挂牌期；`FG901` → 2029 年 1 月）。
    """
    m = re.match(r"^([A-Za-z]+)(\d{3})$", str(code or ""))
    if not m:
        return str(code)
    v, ymm = m.group(1), m.group(2)
    cur = (today or date.today()).year
    year = (cur // 10) * 10 + int(ymm[0])
    if year < cur - 1:
        year += 10
    return f"{v}{year % 100:02d}{ymm[1:]}"


def to_canonical(em_code: str, exch: str, *, today: date | None = None) -> str:
    """东财代码 → 规范码：`rb2701`+`SHFE` → `RB2701.SHFE`；郑商所 3 位先展开。"""
    code = str(em_code or "").strip()
    if exch == "CZCE":
        code = expand_month3(code, today=today)
    return f"{code.upper()}.{exch}"


def est_multiplier(rec: dict) -> float | None:
    r"""从清单记录**反推合约乘数**：`乘数 ≈ 成交额 /(成交量 × 均价)`。

    只作**对拍/交叉验证**用（不是权威来源；均价用 `(h+l+c)/3` 近似）。
    实测：`rb2701` → 9.99、`fu2612` → 10.05（真值均 10）。取整到 2 位有效后使用。
    """
    try:
        vol = float(rec.get("vol") or 0)
        cje = float(rec.get("cje") or 0)
        h, l, c = (float(rec.get(k) or 0) for k in ("h", "l", "c"))
    except (TypeError, ValueError):
        return None
    avg = (h + l + c) / 3 if (h and l and c) else float(rec.get("p") or 0)
    if vol <= 0 or cje <= 0 or avg <= 0:
        return None
    return round(cje / (vol * avg), 3)


# ---------------------------------------------------------------- 新浪：分钟 / 日线

def _parse_jsonp(text: str) -> list:
    """新浪 jsonp：`var _t=([...]);` —— 取括号里的 JSON 数组。空返回是 `var _t=(null);`。"""
    m = re.search(r"\(\s*(\[.*\]|null)\s*\)", text, re.S)
    if not m:
        raise FutSourceError(f"新浪 jsonp 结构不符：{text[:120]!r}")
    body = m.group(1)
    if body == "null":
        return []
    try:
        return json.loads(body)
    except Exception as e:  # noqa: BLE001
        raise FutSourceError(f"新浪 jsonp 解析失败：{e}") from e


def sina_min(s: requests.Session, sina_code: str, freq: str,
             sink: Callable[[requests.Response], None] | None = None) -> list[dict]:
    """分钟 K 线（**固定最近 1023 根**）。返回 `[{ts,open,high,low,close,volume,oi}, ...]` 升序。

    ⚠️ 源**没有成交额** ⇒ `amount` 恒 `None`（调用方落 NULL，不许按 0 记）。
    `sink` = 原始层字节旁路。
    """
    typ = SINA_FREQ.get(freq)
    if typ is None:
        raise FutSourceError(f"未知分钟周期 {freq!r}（可用 {sorted(SINA_FREQ)}）")
    url = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_t=/"
           f"InnerFuturesNewService.getFewMinLine?symbol={sina_code}&type={typ}")
    r = _get(s, url)
    if sink is not None:
        sink(r)
    arr = _parse_jsonp(r.text)
    out = []
    for it in arr:
        try:
            out.append({
                "ts": str(it["d"]).strip(),
                "open": float(it["o"]), "high": float(it["h"]),
                "low": float(it["l"]), "close": float(it["c"]),
                "volume": float(it.get("v") or 0),
                "oi": float(it["p"]) if it.get("p") not in (None, "") else None,
                "amount": None,          # 源不提供（不许估算充数）
                "settle": None,
            })
        except (KeyError, TypeError, ValueError) as e:
            raise FutSourceError(f"新浪分钟字段异常：{e}；原始项={it!r}") from e
    return out


def sina_daily(s: requests.Session, sina_code: str,
               sink: Callable[[requests.Response], None] | None = None) -> list[dict]:
    """日线（主力连续可回溯 12 年）。返回 `[{ts,open,high,low,close,volume,oi,settle}, ...]` 升序。

    🔴 **`settle` 用 0 表示"当日无结算价"**（2026-10-13 实测：`B0.DCE` 2009 年整段 `s=0.0`）
    ⇒ 一律归一成 `None`。若原样落 0，`逐日盯市` 会拿 0 当结算价，且质检的"结算价离群"
    会天天报红（5174 行）——**0 与缺失是两件事**。

    `sink` = 原始层字节旁路。
    """
    url = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_t=/"
           f"InnerFuturesNewService.getDailyKLine?symbol={sina_code}")
    r = _get(s, url)
    if sink is not None:
        sink(r)
    arr = _parse_jsonp(r.text)
    out = []
    for it in arr:
        try:
            out.append({
                "ts": str(it["d"]).strip(),
                "open": float(it["o"]), "high": float(it["h"]),
                "low": float(it["l"]), "close": float(it["c"]),
                "volume": float(it.get("v") or 0),
                "oi": float(it["p"]) if it.get("p") not in (None, "") else None,
                "settle": float(it["s"]) if (it.get("s") not in (None, "", "-")
                                             and float(it["s"]) > 0) else None,
                "amount": None,
            })
        except (KeyError, TypeError, ValueError) as e:
            raise FutSourceError(f"新浪日线字段异常：{e}；原始项={it!r}") from e
    return out


# ---------------------------------------------------------------- 期货公司每日保证金/涨跌停表

#: 期货公司「当日保证金率」页（**公司标准** = 交易所标准 + 上浮，逐日更新，含逐合约备注例外）。
#: ⚠️ 这是**第三方（期货公司）口径**，不是交易所口径 —— 用它的理由见 `期货规则.py` 的口径说明；
#:    交易所官网的逐日结算参数文件若拿到（含 URL），优先级更高。
JIFCO_LIST = "https://www.jifco.com.cn/baozhengjin/"
_RE_JIFCO_ART = re.compile(r"/baozhengjin/(\d{8})(\d+)\.html")
_RE_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_RE_CELL = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)
_RE_TAG = re.compile(r"<[^>]+>")
_RE_LAST_WORD = re.compile(r"([A-Za-z]{1,3})\s*(?:</?[^>]*>)*\s*$")


def _decode_html(r: requests.Response) -> str:
    """HTML 解码：**先 UTF-8 再 GBK 回落**。

    ⚠️ 2026-10-13 踩过：金鹏那页 `charset=UTF-8`（且中文正常），而按 GBK 硬解 ⇒ 中文全成乱码、
    `保证金` 一个字都搜不到 ⇒ 解析出 0 行。**页面的 charset 会变**，所以按"能解就解"处理。
    """
    raw = r.content
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", "replace")


def jifco_margin_url(s: requests.Session) -> tuple[str, str]:
    """从列表页取**最新**的当日保证金文章 URL → `(url, 'YYYY-MM-DD')`。"""
    r = _get(s, JIFCO_LIST, referer="https://www.jifco.com.cn/")
    html = _decode_html(r)
    hits = []
    for m in _RE_JIFCO_ART.finditer(html):
        hits.append((m.group(1), m.group(0)))
    if not hits:
        raise FutSourceError("金鹏保证金列表页未找到文章链接（页面结构可能变了）")
    day, path = max(hits)
    url = "https://www.jifco.com.cn" + path
    return url, f"{day[:4]}-{day[4:6]}-{day[6:]}"


def _clean(cell: str) -> str:
    return _RE_TAG.sub("", cell).replace("&nbsp;", " ").strip()


def parse_jifco_margin(html: str) -> list[dict]:
    r"""解析「当日保证金率」表 → `[{variety, exch, margin, limit_pct, note, overrides}]`。

    · 表头分五段（郑商所/大商所/上期所、能源中心/中金所/广期所），靠行文识别；
    · 品种码 = 名称单元格里**最后一段字母**（`苹果AP`→AP、`聚乙烯l/聚乙烯月均价`→L、
      `国债10年期T`→T、`集运指数（欧线）ec`→EC）；
    · 备注里的**逐合约例外**解析成 `overrides`（`MA611保证金0.13，涨跌停板8%` /
      `2703-2709合约保证金0.16，涨跌停板7%`）—— 这类例外正是"近月合约更贵"的来源，
      不解析就会**低估保证金**（结论级误差）。
    """
    exch_by_head = [("郑商所", "CZCE"), ("大商所", "DCE"), ("上期所", "SHFE"),
                    ("能源", "INE"), ("中金所", "CFFEX"), ("广期所", "GFEX")]
    #: 「上期所、能源中心」是**合段**：段内 `sc/lu/nr/bc/ec` 属上期能源，其余属上期所
    ine_varieties = {"SC", "LU", "NR", "BC", "EC"}
    cur_exch = None
    out: list[dict] = []
    for row in _RE_ROW.findall(html):
        cells = [_clean(c) for c in _RE_CELL.findall(row)]
        if not cells:
            continue
        # 段头行：首格 = 交易所名、次格 = 「保证金」（数据行的次格是数字）
        if len(cells) >= 2 and "保证金" in cells[1] and "涨跌停" not in cells[1]:
            head = cells[0]
            for key, ex in exch_by_head:
                if key in head:
                    cur_exch = ex
                    break
            continue
        if "保证金" in cells[0] and "涨跌停" in "".join(cells):     # 「公司标准保证金/各品种涨跌停板」
            continue
        if cur_exch is None or len(cells) < 2:
            continue
        m = re.search(r"([0-9]*\.?[0-9]+)\s*$", cells[1])
        if not m:
            continue
        try:
            margin = float(m.group(1))
        except ValueError:
            continue
        if not (0 < margin < 1):
            continue
        lim = None
        if len(cells) > 2:
            lm = re.search(r"([0-9]*\.?[0-9]+)\s*%", cells[2])
            if lm:
                lim = float(lm.group(1))
        note = cells[3] if len(cells) > 3 else ""
        vm = _RE_LAST_WORD.search(cells[0])
        var = vm.group(1).upper() if vm else ""
        var = VARIETY_ALIAS.get(var, var)
        if not var:
            continue
        exch = "INE" if (cur_exch == "SHFE" and var in ine_varieties) else cur_exch
        out.append({"variety": var, "exch": exch, "margin": margin,
                    "limit_pct": lim, "note": note,
                    "overrides": _parse_overrides(note), "name": cells[0]})
    return out


#: 保证金页里的**别名**（页面写法 ≠ 交易所品种码）：`PTA` 是唯一的特例（其余都是「中文名+码」）
VARIETY_ALIAS = {"PTA": "TA", "聚乙烯": "L", "聚丙烯": "PP", "聚氯乙烯": "V"}


def _month4(m: str, today: date | None = None) -> str:
    """月份归一成 4 位：郑商所 3 位（`611`）→ `2611`；已是 4 位原样返回。"""
    s = str(m).strip()
    if len(s) == 4 or not s.isdigit():
        return s
    if len(s) == 3:
        cur = (today or date.today()).year
        year = (cur // 10) * 10 + int(s[0])
        if year < cur - 1:
            year += 10
        return f"{year % 100:02d}{s[1:]}"
    return s


def _parse_overrides(note: str) -> list[dict]:
    r"""备注 → 逐合约例外列表（**三种写法都要吃住**，否则近月保证金被低估）。

    实测三种（2026-10-13 金鹏页）：
      ① 合约码列表：`SC2612、SC2701保证金0.26，涨跌停板16%`、`MA611保证金0.13，涨跌停板8%`
      ② 月份区间：`2703-2709合约保证金0.16，涨跌停板7%`
      ③ 单月：`2611合约保证金0.15`
    ⚠️ 首版把「合约」写成 `合约?`（合 + 可选约）⇒ ①② 全匹配失败而**静默返回空**，
    筛选于是用了偏低的品种级费率 —— 这类"静默空结果"必须有对拍盯着（质检 F 域）。
    """
    out: list[dict] = []
    # ① 合约码（可多个，用顿号/逗号分隔）+ 可选「合约」+ 保证金 + 费率
    for m in re.finditer(r"((?:[A-Za-z]{1,2}\d{3,4}[、,，]\s*)*[A-Za-z]{1,2}\d{3,4})"
                         r"\s*(?:合约)?\s*保证金\s*([0-9.]+)", note):
        rate = float(m.group(2))
        for code in re.findall(r"[A-Za-z]{1,2}\d{3,4}", m.group(1)):
            out.append({"kind": "contract", "code": code.upper(), "margin": rate})
    # ② 月份区间
    for m in re.finditer(r"(\d{3,4})\s*[-—~至]\s*(\d{3,4})\s*(?:合约)?\s*保证金\s*([0-9.]+)", note):
        out.append({"kind": "month_range", "from": m.group(1), "to": m.group(2),
                    "margin": float(m.group(3))})
    # ③ 单月（负向后顾：前面不能是数字或区间连接符，避免把区间端点当单月）
    for m in re.finditer(r"(?<![\d\-—~至])(\d{3,4})\s*合约保证金\s*([0-9.]+)", note):
        out.append({"kind": "month_range", "from": m.group(1), "to": m.group(1),
                    "margin": float(m.group(2))})
    return out


def jifco_margin(s: requests.Session) -> dict:
    """拉当日保证金表：`{"url","date","rows":[{"variety","margin",...}]}`（原始层由调用方落）。"""
    url, day = jifco_margin_url(s)
    r = _get(s, url, referer=JIFCO_LIST)
    rows = parse_jifco_margin(_decode_html(r))
    if not rows:
        raise FutSourceError(f"保证金表解析为空（页面结构可能变了）：{url}")
    return {"url": url, "date": day, "rows": rows}


def resolve_margin(variety: str, symbol: str, row: dict,
                   today: date | None = None) -> tuple[float | None, str]:
    """按**逐合约例外**把品种级保证金收敛到该合约：返回 `(margin, basis)`。

    例外两类：① 明确写合约码（`MA611` —— 郑商所 3 位，须先展开成 `MA2611`）；
    ② 写月份（单月 `2611` 或区间 `2703-2709`）—— 两边都归一成 4 位再比。
    """
    base = row.get("margin")
    basis = "variety"
    code = str(symbol).split(".", 1)[0].upper()
    mm = re.search(r"(\d{3,4})$", code)
    month = _month4(mm.group(1), today) if mm else ""
    for ov in row.get("overrides") or []:
        if ov["kind"] == "contract":
            oc = str(ov["code"]).upper()
            oc = expand_month3(oc, today=today) if len(oc) - len(_letters(oc)) == 3 else oc
            if oc.upper() == code:
                return ov["margin"], f"override:{oc}"
        elif ov["kind"] == "month_range" and month:
            lo, hi = _month4(str(ov["from"]), today), _month4(str(ov["to"]), today)
            if lo and hi and lo <= month <= hi:
                return ov["margin"], f"override:{lo}-{hi}"
    return base, basis


def _letters(s: str) -> str:
    m = re.match(r"^[A-Za-z]*", str(s))
    return m.group(0) if m else ""


# ---------------------------------------------------------------- 时间口径

def parse_ts(s: str) -> datetime:
    """`2026-10-08 21:12:00` / `2026-10-12` → naive datetime（Asia/Shanghai 本地）。"""
    t = str(s).strip().replace("/", "-")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            continue
    raise FutSourceError(f"无法解析时间戳 {s!r}")
