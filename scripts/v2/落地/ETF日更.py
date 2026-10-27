# -*- coding: utf-8 -*-
"""ETF 日更（拉取职责，Python 允许）—— 腾讯 fqkline（bfq 价量 + qfq 复权）→ D:/A-data/fact/etf

用法：
  python ETF日更.py --days 30                # 每只票回看 30 个自然日（默认）
  python ETF日更.py --since 2026-09-01       # 指定起点
  python ETF日更.py --codes 510880.SH,159928.SZ
  python ETF日更.py --workers 8 --pause 0.2  # 并发与礼貌间隔
  python ETF日更.py --no-factor              # 只更价量，跳过 qfq 事件检测（请求数减半）
  python ETF日更.py --dry-run | --json

口径（与 CHESHI 迁移层对齐，均已实测）：
  · 价格 = 腾讯 bfq（不复权）→ open/high/low/close_raw（行序 [日, 开, 收, 高, 低, 量手]，实测 O/C/H/L）
  · vol  = 腾讯「手」× 100 = 股（与已迁数据对拍：量比 1.0000，价格逐位一致）
  · amount = close_raw × vol —— 腾讯日线无成交额；已迁数据 amount/(close×vol) 中位 0.9990 ⇒ 同口径估算
  · 双视图：带前缀 *_raw = 原始价，不带前缀 *_adj = *_raw × adj_factor（前复权序列，历史不变）

🔴 复权因子维护（2026-10-11 新增；起因见 `工作区\\ETF数据库完善_20261011\\`）：
  · 事件检测：同窗拉 **qfq** 与 bfq，比例 r(t)=qfq_close/bfq_close 的**单日阶跃** = 份额折算/分红；
    比例 = 事件后水平/事件前水平（median 抗报价噪声；要求阶跃集中在单日 ⇒ 拒绝锚点重算类漂移）。
  · 幂等判据：若库内该日两侧因子比已体现事件比例 ⇒ 视为已记录、跳过。
  · 未记录 ⇒ 把比例乘到该标的**事件日及之后**所有行的 factor 上（自愈历史漏记），并只重算这些行的 *_adj。
  · 新行 factor = 该标的末行 factor（**顺延**）× Π(末行之后的事件比例)；无历史的新标的取 1.0 × 窗口内事件。
  · 覆盖写只覆盖**价量**：同 (ts_code, trade_date) 用本次拉取的价格，但因子沿用库内值
    （旧版会连因子一起写，2026-10-10 的 `--since 2026-06-01` 补漏因此把 6/1 起 79,069 行
    写成 `arg_max(adj_factor, trade_date)`≈1.0 ⇒ 45+ 起折算丢调整、−50%~−79% 假暴跌）。
  · 收尾自检：窗口内不得再有 |复权日收益| > 25% 的断裂点（有则打印计数，供 ⑥c 判据用）。
  · ⚠️ 事件检测只覆盖本次拉取窗口内的比例；窗口之前的历史漏记需 `--since` 回看修复。

原始层（A-02，2026-10-18 接入）：
  · 每次腾讯响应（bfq 与 qfq 各一次）的**源原样字节**落 `RAW_ROOT\\etf\\<响应最新交易日>\\`，
    ident = `<ts_code>.day.<fq>.<请求窗口>`。**目录日 = 响应里最新的交易日**（窗口制源，
    与 `idx.day`/`fut.kline` 同口径）——逐覆盖日复制会把同一份字节写几百份。
  · 为什么必须：份额折算/分红是**按 qfq 与 bfq 的比例阶跃**判出来的（见上），口径判错
    没有源字节就**无法确定性重放**（三层架构铁律 3b；本仓同型事故 588200 一天 −61.9%）。
  · fail-open：写失败只告警、不拖垮取数；缺口由门禁「原始层质检」的 `etf_check`
    （逐交易日对照 `fact/etf/etf_day`）与 03:30 补拉任务发现。

空返回（A-02，2026-10-18 修）：
  · 腾讯网关会**偶发返回 200 但没有 K 线**（节点粘性）。原先 `if not bars: continue`
    把它当"没有数据"⇒ **不计失败、不告警、rc 恒 0**，该标的那天静默不更新。
    现在空返回**重试**，仍空则抛 `EmptyResponse`；且按"该标的是否还有近期行情"分成
    **真异常**（⇒ 计数 + 告警 + rc≠0）、**长期无数据的死码**（单列 `no_data`）、
    以及 **🆕 从无历史**（名录有、事实层一行都没有 ⇒ 单列 `never`，也不算失败）——
    三桶都不许静默，见 `classify_empty`（2026-10-19 加第三桶：实测 180 只从无历史，
    而原口径把它们**每晚算成 107 个真异常** ⇒ ⑥c 步固定 rc=1、真异常被淹）。

落盘：原子 .tmp → os.replace；写后 notify_backup()。
"""
import argparse
import json
import os
import pathlib
import statistics as st
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(_k, None)

import duckdb
import requests

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import notify_backup                                            # noqa: E402

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

# ── 原始层接线（A-02，2026-10-18）────────────────────────────────────────────
# 见文件头「原始层」段。**自足** import（本文件被 import 时不炸，`--self-test` 也不联网）。
try:
    import 原始层 as _RAW                                             # noqa: E402
    _RAW_OK = True
    _RAW_ERR = ""
except Exception as _e:                                               # noqa: BLE001
    _RAW = None
    _RAW_OK = False
    _RAW_ERR = f"{type(_e).__name__}: {_e}"

#: `--dry-run` ⇒ **一切写盘都不做**（原始层落盘也是写盘 —— 诊断动作不该改生产）。
DRY = [False]


class EmptyResponse(RuntimeError):
    """源返回 200 但**没有任何 K 线**（A-02）。

    🔴 必须是有类型的异常，**不能**与"确实没有数据"合并成 `[]`：合并后调用方
    `if not bars: continue` 既不计数也不告警 ⇒ 该标的那天不更新、rc=0、链路全绿。
    本仓同型事故与修法先例：`分钟腾讯日更.py` 的空返回当失败（2026-10-02 A1）。
    """


def raw_ident(ts_code, fq, start, end, count) -> str:
    """原始层标识（**纯函数**，`--self-test` 覆盖）：`<ts_code>.day.<fq>.<请求窗口>`。

    窗口为什么进 ident：`--since` 触发的「更早区间」补拉与近端窗口拉的是**同一只票的两段
    不同字节**，只按 `<ts_code>.day.<fq>` 命名会互相覆盖（写侧后写赢）⇒ 静默丢一段。
    与规则 `etf.day` 的 `ident_lag="{ts_code}.day.*"` 是前缀关系，判据侧不受影响。
    """
    return f"{ts_code}.day.{fq}.{start or '_'}_{end or '_'}_{count}"


def raw_day(bars, request_day: str) -> str:
    """原始层目录日 = 响应里**最新**的交易日（窗口制源；空响应退化为请求日）。纯函数。"""
    ds = [str(b[0]) for b in (bars or []) if b and b[0]]
    return max(ds) if ds else request_day


def classify_empty(codes, head: dict, cutoff: str) -> tuple[list[str], list[str], list[str]]:
    """把"空返回"的标的分成 **(真异常, 长期没数据的死码, 从无历史)** —— 纯函数，`--self-test` 覆盖。

    为什么必须分（A-02）：空返回原先**静默跳过**，既不计失败也不告警。分成之后：
      · 事实层里还有近期行情的码却拉不到 ⇒ **真异常**（源/网关问题）⇒ 计数 + 告警 + rc≠0；
      · 最后一条行情早于 `cutoff` 的码（退市/长期停牌）⇒ 单列 `no_data`，**不计失败** ——
        否则每天一批固定假红，会把判据训练成被忽略（总纲 §7 明列此教训）；
      · 🆕 **从无历史**（事实层里一行都没有）⇒ 单列 `never`，**也不计失败**（2026-10-19 修）：
        实测 `etf_basic` 名录 2695 只里有 **180 只**在事实层一行都没有（抽查 `150087.SZ` =
        `(None, 0)`），而原口径"无历史 ⇒ 按真异常"把这批**每天都算成 107 个真异常** ⇒
        ⑥c 步每晚固定 rc=1（1177s / 1200s 上限，余量只剩 23s），**把真异常淹在噪声里**。
    🔴 **fail-closed 那一条不许删**：`head` 整体读不到（空 dict）时"无历史"不再可信 ——
    那可能是事实层读取失败，让全部码落进 `never` 就等于**告警全灭**。故 `head` 为空 ⇒ 一律按真异常
    （这正是原实现把"无历史"归 real 的理由，不能因为多了个桶就丢掉）。
    """
    real, dead, never = [], [], []
    head_ok = bool(head)
    for c in sorted(codes):
        last = str(head.get(c) or "")[:10]
        if not last:
            (never if head_ok else real).append(c)
        elif last < cutoff:
            dead.append(c)
        else:
            real.append(c)
    return real, dead, never


def _raw_land(ts_code, fq, start, end, count, content, bars, via: str = "") -> None:
    """把腾讯响应的**源原样字节**落进原始层（域 `etf`）。fail-open（见文件头）。"""
    if not _RAW_OK or content is None or DRY[0]:
        return
    day = raw_day(bars, time.strftime("%Y-%m-%d"))
    try:
        _RAW.write("etf", day, raw_ident(ts_code, fq, start, end, count), content,
                   url=via or GW,
                   params={"param": f"{tp_key(ts_code)},day,{start},{end},{count},{fq}"},
                   note="腾讯 fqkline day 窗口响应（目录日=响应最新交易日）")
    except Exception as e:                                            # noqa: BLE001
        print(f"  ⚠️ 原始层写失败 {ts_code}@{day}：{type(e).__name__}: {e}（已继续取数）")

GW = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
#: 🔴 **2026-10-26（每日质检实测，DEF-20261026-05）**：原网关
#:   `https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get` 起返回
#:   **HTTP 501 + JS 挑战页**（`<!DOCTYPE html>…<script>var i=location.href;var v=window.btoa(`，
#:   325 字节）⇒ `r.json()` 必然 `JSONDecodeError` ⇒ 全池 2,515 只**全失败**、
#:   ETF 事实层自 **2026-10-19** 起停更 4 个交易日（而 ETF 域质检当时还全绿，见 DEF-20261026-02）。
#:   实测老域名 `web.ifzq.gtimg.cn` **仍正常**（HTTP 200 / 纯 JSON / 260 根到 2026-10-23，bfq+qfq 都可）
#:   ⇒ 主用老域名，原域名留作**备路**（`GWS` 顺序试，任何一个能回 JSON 就用）。
GW_FALLBACK = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get"
GWS = (GW, GW_FALLBACK)
BASE = FACT_ROOT / "etf"
DAY = BASE / "etf_day"
BASIC = BASE / "etf_basic.parquet"
TMP = BASE / "_tmp"
EV_WIN = 3          # 事件检测 step-fit 半径（交易日）
EV_TH = 0.005       # 事件阈值：比例阶跃 > 0.5%
EV_BARS = 200       # qfq 拉取根数（覆盖 ~9 个月）
#: 空返回分类用：事实层最后行情早于 (今天 − N 自然日) 的码算"长期无数据"（退市/停牌），
#: 单列 `no_data` 不计失败。取 30 天与 `--days` 的缺省回看窗口同量级（源侧停牌超过一个
#: 月还拉不到，就不是"今天刚好没有行情"了）。
NO_DATA_DAYS = 30

_lock = threading.Lock()
_last = [0.0]
PAUSE = [0.2]
_tls = threading.local()


def sess():
    if not hasattr(_tls, "s"):
        s = requests.Session()
        s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        _tls.s = s
    return _tls.s


def throttle():
    with _lock:
        wait = PAUSE[0] - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()


#: 🔴 **2026-10-26（DEF-20261026-05）源侧 WAF 挑战页熔断** ——
#:   实测：`proxy.finance.qq.com` 于 10-20 前后起对该脚本型请求返回 **HTTP 501 + JS 挑战页**，
#:   `r.json()` 必然 `JSONDecodeError`；一次全池跑因此刷了 5,000+ 次失败请求、白烧 3,106s。
#:   更糟的证据：03:42 换老域名 `web.ifzq.gtimg.cn` **还能 200**，把全池 8 路刷了一轮之后
#:   （05:35）**连老域名也变成同样的挑战页** ⇒ 这不是"某个域名坏了"，而是**按访问量触发的封禁**。
#:   ⇒ 两条纪律写死在这里：① 见到挑战页**立刻中止整轮**（不是逐标的报 2,695 条同名失败）；
#:   ② 中止信息必须点名"IP/主机可能被挡、别继续刷"，并给恢复办法。
CHALLENGE_ABORT_N = 12
_CHAL = {"n": 0}
_ABORTED = [False]


class SourceChallenge(RuntimeError):
    """源侧返回 **HTML 挑战页**（WAF/封禁）—— 主机级或 IP 级故障，不是单标的取数失败。"""


#: 🔴 **2026-10-26（DEF-20261026-28 ③）「部分成功不得写事实层」闸门** ——
#:   现场：`etf_basic` 2,515 只，而 2026-10-20~10-23 事实层**每天只剩 3~4 只**。
#:   成因不是"没判"，是**写完才判**：封禁期逐标的失败 12 次才触发 `CHALLENGE_ABORT_N`，
#:   而失败**不是**挑战页形态时（连接重置/超时/空体）一轮下来只取到零星几只，
#:   代码照样把这几只写进事实层 ⇒ 下游 ETF 池/轮动在这 4 天只剩 3 个标的，
#:   而 ETF质检 当时全绿（E1 只看累计行数 + 最新日 ⇒ 结构性看不见，DEF-20261026-28）。
#:   ⇒ 闸门口径 = **本轮成功率 = 取到数据的标的 / 本轮"应能取到"的标的**；
#:     分母**扣掉** `empty_dead`（长期无数据）与 `empty_never`（从无历史）—— 那两类是
#:     源侧"确实没有"，不是失败，不参与判分母（否则退市票多的日子会假拦）。
#:     低于 `MIN_SUCCESS_FRAC` ⇒ **整轮不写事实层**（rc=1），与挑战页熔断同一 fail-closed 语义：
#:     **半个池子的数据比没有更坏**（它会被下游当成"今天就这样"）。
#:   ⚠️ 这条**不许**为了让某次补数变绿而调低 —— `--self-test` ⑦e 把它钉在 ≥0.9。
MIN_SUCCESS_FRAC = 0.9


def partial_success_block(pulled_n: int, denom: int, *,
                          min_frac: float = MIN_SUCCESS_FRAC) -> tuple[bool, float]:
    """**纯函数**（`--self-test` ⑥ 覆盖）：部分成功闸门 → `(blocked, frac)`。

    `denom` = 本轮**应能取到**的标的数（调用方已扣掉 empty_dead / empty_never）。
    `denom <= 0` ⇒ 无从判定 ⇒ **不拦**（名录/事实层本身有问题，由别的判据报，别在这里制造假红）。
    显式小样本（`--codes A,B,C`）天然安全：分母就是选中的那几只。
    """
    if denom <= 0:
        return False, 1.0
    frac = pulled_n / denom
    return (frac < min_frac), frac


def tp_key(ts_code):
    base = ts_code.split(".")[0]
    return ("sh" if base[0] in "569" else "sz") + base


def fetch(ts_code, start, end, fq="bfq", count=800, retries=3, empty_ok=False):
    """腾讯 fqkline；fq ∈ {bfq, qfq}。返回 [[日, 开, 收, 高, 低, 量手], …]

    `empty_ok`：**空响应是否算"确实没有数据"**（A-02）。
      · False（缺省，近端窗口拉取）：空响应重试后仍空 ⇒ 抛 `EmptyResponse`（计数+告警+rc≠0）。
        依据：`fetch_bfq_recent/fetch_qfq_recent` 拉的是"**最近 N 根**"，一只在 `etf_basic`
        里的票只要有历史就一定非空（退市票也照样能取到它最后那批 K 线）⇒ 空 = 源侧异常。
      · True（`--since` 更早的**区间**补拉）：该区间可能确实没有数据 ⇒ 返回 `[]`（不算失败）。
    """
    key = tp_key(ts_code)
    last_err = ""
    was_empty = False
    for i in range(retries):
        for _gw in GWS:                                  # 主域名 → 备路（2026-10-26 起必须多路）
            try:
                throttle()
                r = sess().get(_gw, params={"param": f"{key},day,{start},{end},{count},{fq}"},
                               timeout=20)
                try:
                    js = r.json()                        # 非 JSON（WAF 挑战页 501）在这里抛
                except ValueError:
                    _t = (r.text or "").lstrip()
                    if r.status_code >= 400 or _t[:1] == "<":
                        with _lock:
                            _CHAL["n"] += 1
                        raise SourceChallenge(
                            f"源返回非 JSON（HTTP {r.status_code}，{_gw.split('/')[2]}）"
                            f"：{_t[:60]!r}") from None
                    raise
                node = (js.get("data") or {}).get(key) or {}
                bars = node.get("day") or node.get(f"{fq}day") or []
                if not bars:
                    # 🔴 A-02：空返回**必须与"确实没有"分开** —— 重试（节点粘性）后仍空则入异常通道。
                    was_empty = True
                    last_err = f"空返回（HTTP {r.status_code}，无 {fq} K 线）"
                    continue                             # 空返回也试备路
                was_empty = False
                _raw_land(ts_code, fq, start, end, count, r.content, bars, via=_gw)   # 原始层（A-02）
                return bars
            except SourceChallenge:
                raise                                     # 挑战页 = 主机/IP 级 ⇒ 不许换备路、不许重试
            except Exception as e:                                          # noqa: BLE001
                was_empty = False
                last_err = f"{type(e).__name__}: {e}（{_gw.split('/')[2]}）"
        time.sleep(0.5 * (i + 1))
    if empty_ok:
        return []
    if was_empty:
        raise EmptyResponse(last_err or "空返回")
    raise RuntimeError(last_err or "取数失败")


def fetch_qfq_recent(ts_code, bars=EV_BARS):
    """拉最近 bars 根 qfq（事件检测用）。"""
    return fetch(ts_code, "", "", fq="qfq", count=bars)


def fetch_bfq_recent(ts_code, bars=EV_BARS + 60):
    """拉最近 bars 根 bfq：既是价量源，也给事件检测提供与 qfq 对齐的上下文。

    ⚠️ 单独用「窗口首日~今日」的区间拉取会让**最新几根** bar 变成窗口边缘
    （step-fit 需要事件前后各有 win 根）⇒ 当日事件当天检不出、次日才补上。
    这里统一拉近端 bars 根，价量行再按 [start, end] 过滤。
    """
    return fetch(ts_code, "", "", fq="bfq", count=bars)


def detect_events(bfq, qfq, th=EV_TH, win=EV_WIN):
    """比例阶跃检测 → [(date, ratio)]；ratio = 事件后水平 / 事件前水平。"""
    mb = {r[0]: float(r[2]) for r in bfq}
    mq = {r[0]: float(r[2]) for r in qfq}
    days = [d for d in sorted(set(mb) & set(mq)) if mb[d] > 0 and mq[d] > 0]
    r = [mq[d] / mb[d] for d in days]
    out = []

    def scan(lo, hi):
        if hi - lo < 2 * win + 1:
            return
        best = None
        for i in range(lo + win, hi - win + 1):
            before = st.median(r[max(lo, i - win):i])
            after = st.median(r[i:min(hi, i + win)])
            if before <= 0:
                continue
            ratio = after / before
            if abs(ratio - 1) <= th:
                continue
            local = r[i] / r[i - 1] - 1 if r[i - 1] else 0.0
            if abs(local) < 0.6 * abs(ratio - 1):
                continue
            if best is None or abs(ratio - 1) > abs(best[1] - 1):
                best = (i, ratio)
        if best is None:
            return
        i, ratio = best
        out.append((days[i], round(ratio, 8)))
        scan(lo, i)
        scan(i, hi)

    scan(0, len(r))
    out.sort()
    return out


def event_multiplier(events, after=None, upto=None):
    """Π(比例)，筛 after < d <= upto（左开右闭）；无事件返回 1.0。"""
    m = 1.0
    for d, ratio in events:
        if after is not None and d <= after:
            continue
        if upto is not None and d > upto:
            continue
        m *= ratio
    return m


def day_ledger(con, glob, start, end):
    """逐日账本（⑥c 判据）：每天有数据的标的数 + ok/partial。

    🔴 2026-10-26（DEF-20261026-28）：本函数**算得对但没人用** —— 它只是脚本内部返回值，
    从不落盘，`ETF质检` 也不读 ⇒ 2026-10-20~10-23「每天只剩 3 只」时**全绿**。
    现在由 `write_day_ledger()` 原子落成侧车 `etf_day_ledger.json`，并入 `ETF质检` E6 消费。
    """
    rows = con.execute(f"""
        SELECT CAST(trade_date AS VARCHAR) d, count(DISTINCT ts_code) n
        FROM read_parquet('{glob}') WHERE trade_date BETWEEN DATE '{start}' AND DATE '{end}'
        GROUP BY 1 ORDER BY 1""").fetchall()
    if not rows:
        return []
    peak = max(n for _, n in rows)
    today = time.strftime("%Y-%m-%d")
    out = []
    for d, n in rows:
        state = "ok" if n >= 0.9 * peak else "partial"
        if d == today:
            state = "partial"          # 当日未收盘 ⇒ 次日重跑收敛
        out.append({"date": d, "symbols": n, "state": state})
    return out


def write_day_ledger(ledger: list, glob: str, *, path=None) -> str:
    """把逐日账本**原子落盘**成侧车 JSON（`.tmp` → `os.replace`，与事实层同一落盘纪律）。

    ⚠️ 为什么不建 lake 表：ETF 域**不在 9 个 lake 里**（数据只有 `fact\\etf\\*.parquet`），
    建表就要另起一个写锁域、且与 23:00 主链抢锁 —— 一张只读侧车足够判据消费。
    文件里同时写**生成时刻**与**事实层最新日**，用于"账本比事实层旧 ⇒ 不可信"这类自证。
    """
    p = pathlib.Path(path) if path else (DAY.parent / "etf_day_ledger.json")
    doc = {
        "schema": 1,
        "_说明": "ETF 事实层逐日标的数账本（落地侧车；判据消费方 = 质检\\ETF质检.py 的 E6）。"
                 "由 落地\\ETF日更.py::write_day_ledger 原子写；day_ledger() 判 partial 的口径 = "
                 "某日标的数 < 0.9×本轮窗口峰值。",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "fact_max_date": (ledger[-1]["date"] if ledger else None),
        "days": ledger,
    }
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return str(p)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("ETF日更")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30, help="回看自然日数（--since 优先）")
    ap.add_argument("--since", default=None, help="起始日 YYYY-MM-DD")
    ap.add_argument("--codes", default=None, help="逗号分隔 ts_code；缺省=etf_basic 全量")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--pause", type=float, default=0.2, help="全局礼貌间隔（秒/请求）")
    ap.add_argument("--no-factor", action="store_true", help="跳过 qfq 事件检测（只更价量）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="判据自检（不联网、不写盘）")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    DRY[0] = bool(a.dry_run)          # 🔴 原始层落盘也算写盘 ⇒ dry-run 必须一并关掉
    PAUSE[0] = a.pause
    t0 = time.time()

    if not BASIC.exists():
        print(f"缺名录：{BASIC}", file=sys.stderr)
        return 2
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    if a.codes:
        codes = [c.strip() for c in a.codes.split(",") if c.strip()]
    else:
        codes = [r[0] for r in con.execute(
            f"SELECT ts_code FROM read_parquet('{BASIC.as_posix()}') ORDER BY 1").fetchall()]
    glob = (DAY / "*.parquet").as_posix()
    head = {r[0]: (str(r[1]), float(r[2])) for r in con.execute(f"""
        SELECT ts_code, max(trade_date) d, arg_max(adj_factor, trade_date) f
        FROM read_parquet('{glob}') GROUP BY 1""").fetchall()}
    end = time.strftime("%Y-%m-%d")
    start = a.since or time.strftime("%Y-%m-%d", time.localtime(time.time() - a.days * 86400))
    n_req = len(codes) * (1 if a.no_factor else 2)
    print(f"标的 {len(codes)} 只 | 窗口 {start} ~ {end} | 请求 {n_req} 次 | 并发 {a.workers} | "
          f"间隔 {a.pause}s | 预计 {n_req * a.pause / 60:.1f} 分钟 | 因子维护 "
          f"{'关' if a.no_factor else '开'}")

    # ── 拉取（bfq 近端 260 根 + qfq 近端 200 根） ─────────────────────────
    pulled, qfq_map, fails, empties = {}, {}, [], []
    with ThreadPoolExecutor(a.workers) as ex:
        futs = {}
        for c in codes:
            futs[ex.submit(fetch_bfq_recent, c)] = (c, "bfq")
            if not a.no_factor:
                futs[ex.submit(fetch_qfq_recent, c)] = (c, "qfq")
        for f in as_completed(futs):
            if _CHAL["n"] >= CHALLENGE_ABORT_N:        # 熔断：见 SourceChallenge 的注释
                print(f"⛔ 熔断：累计 {_CHAL['n']} 次源侧挑战页（HTTP 4xx/5xx 非 JSON）⇒ **中止本轮**。"
                      f"\n   这不是单标的故障：源主机/本机 IP 很可能已被挡（实测两个域名会先后被挡）。"
                      f"\n   处置：① 别再刷（越刷越久）；② 过 1~2 小时用 `--workers 1 --pause 1.0` 小流量重试；"
                      f"\n   ③ 若仍 501，换源（东财 push2his / 新浪）另接一路。", file=sys.stderr)
                for _f in futs:
                    _f.cancel()
                _ABORTED[0] = True
                break
            code, kind = futs[f]
            try:
                bars = f.result()
            except EmptyResponse as e:                 # 源返回 200 但没 K 线（A-02）⇒ 计异常
                empties.append((code, kind, str(e)[:80]))
                continue
            except SourceChallenge as e:               # 挑战页：计入失败，靠上面的熔断收口
                fails.append((code, kind, str(e)[:80]))
                continue
            except Exception as e:                                          # noqa: BLE001
                fails.append((code, kind, str(e)[:80]))
                continue
            if not bars:                               # empty_ok 的区间拉取：确实没有数据
                continue
            (pulled if kind == "bfq" else qfq_map)[code] = bars
    n_fail_codes = len({c for c, _, _ in fails})
    n_empty_codes = len({c for c, _, _ in empties})
    if _ABORTED[0]:
        # 熔断后**不写盘**（半个池子的数据比没有更坏：会被当成"今天就这样"）
        print(f"⛔ 本轮因源侧挑战页中止：已取到 {len(pulled)} 只，失败 {n_fail_codes} 只 ⇒ **不写事实层**。"
              f"恢复办法见上一条；本脚本可重入（幂等覆盖）。", file=sys.stderr)
        return 1
    # 🔴 空返回**必须分类**（A-02）：有近期行情却拉不到 = 真异常（计失败 ⇒ rc≠0）；
    # 长期无数据的死码单列，免得每天一批固定假红（见 classify_empty 的 docstring）。
    empty_cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - NO_DATA_DAYS * 86400))
    empty_real, empty_dead, empty_never = classify_empty({c for c, _, _ in empties},
                                                          {k: v[0] for k, v in head.items()},
                                                          empty_cutoff)
    # 回看起点比近端窗口更早 ⇒ 补一次区间拉取（罕见：--since 超过 ~1 年）
    older = [c for c, b in pulled.items() if b and b[0][0] > start]
    if older:
        print(f"  ...{len(older)} 只回看起点早于近端窗口，补区间拉取")
        with ThreadPoolExecutor(a.workers) as ex:
            futs = {ex.submit(fetch, c, start, pulled[c][0][0], "bfq", 800, 3, True): c
                    for c in older}
            for f in as_completed(futs):
                c = futs[f]
                try:
                    pulled[c] = f.result() + pulled[c]
                except Exception as e:                                      # noqa: BLE001
                    fails.append((c, "bfq-range", str(e)[:80]))
                    n_fail_codes = len({x for x, _, _ in fails})
    if not pulled:
        print(f"无新增行（全部失败或源为空）：失败 {n_fail_codes} 只 / 空返回 {n_empty_codes} 只",
              file=sys.stderr)
        return 1
    if not a.no_factor:
        print(f"  ...拉取完成：bfq {len(pulled)} 只 / qfq {len(qfq_map)} 只 / 失败 {n_fail_codes} 只"
              f" / 空返回 {n_empty_codes} 只（真异常 {len(empty_real)} / 长期无数据 "
              f"{len(empty_dead)} / 从无历史 {len(empty_never)}）")
    if empty_real:
        print(f"  ⚠️ 空返回**真异常** {len(empty_real)} 只（源侧给了 200 但没 K 线，已重试）："
              f"{empty_real[:10]} —— 该标的当日不更新，按失败计入 rc")
    if empty_dead:
        print(f"  注：空返回里 {len(empty_dead)} 只最后行情早于 {empty_cutoff}（退市/长期停牌），"
              f"单列不算失败：{empty_dead[:10]}")
    if empty_never:
        print(f"  注：空返回里 {len(empty_never)} 只在事实层**从无历史**（名录有、行情一行都没有），"
              f"单列不算失败：{empty_never[:10]}")

    # ── 部分成功闸门（DEF-20261026-28 ③）：失败面太大 ⇒ **整轮不写事实层** ─────────────
    #    现场复现：2026-10-20~10-23 只取到 3~4 只 / 2,515 只（0.1~0.2%）也照样写进了事实层
    #    ⇒ 下游以为"ETF 就 3 只"，E1/E1b 全绿。这里在**写盘之前**拦（不是写完再报）。
    _denom = len(codes) - len(empty_dead) - len(empty_never)
    _blocked, _frac = partial_success_block(len(pulled), _denom)
    if _blocked:
        print(f"⛔ 部分成功闸门：本轮取到数据 **{len(pulled)} / {_denom}** 只 = {_frac:.1%}，"
              f"低于下限 {MIN_SUCCESS_FRAC:.0%} ⇒ **整轮不写事实层**（半个池子比没有更坏："
              f"下游会把它当成「今天就这样」）。\n"
              f"   排查：① 源侧是否在封禁/限流（看上面失败明细与挑战页计数）；"
              f"② 过 1~2 小时用 `--workers 1 --pause 1.0` 小流量重试；"
              f"③ 只想补个别标的用 `--codes A,B,C`（分母随之变成你选的那几只）。\n"
              f"   本条判据 = DEF-20261026-28（阈值 `MIN_SUCCESS_FRAC` 由 `--self-test` ⑥ 钉住，"
              f"**不许调低**）。", file=sys.stderr)
        return 1

    events = {}
    for code, bars in pulled.items():
        if code in qfq_map:
            ev = detect_events(bars, qfq_map[code])
            if ev:
                events[code] = ev

    # ── 事件 → 待修正表（幂等：库内该日因子比已体现比例的跳过） ─────────────
    ev_rows = [(c, d, r) for c, evs in events.items() for d, r in evs]
    con.execute("CREATE OR REPLACE TEMP TABLE ev (ts_code VARCHAR, d VARCHAR, ratio DOUBLE)")
    if ev_rows:
        con.executemany("INSERT INTO ev VALUES (?,?,?)", ev_rows)
    n_events = len(ev_rows)
    # 全量检出含退市品种的旧窗口（近端 200/260 根落在多年前）；只有落在回看窗口内的可能被应用
    n_events_win = sum(1 for c, evs in events.items() for d, r in evs if d >= start)
    n_need = 0
    con.execute("CREATE OR REPLACE TEMP TABLE ev_need (ts_code VARCHAR, d DATE, ratio DOUBLE)")
    if ev_rows:
        con.execute("CREATE OR REPLACE TEMP TABLE oldf AS "
                    f"SELECT ts_code, trade_date, adj_factor FROM read_parquet('{glob}')")
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE ev_need AS
        WITH chk AS (
          SELECT e.ts_code, CAST(e.d AS DATE) d, e.ratio,
                 (SELECT o.adj_factor FROM oldf o WHERE o.ts_code=e.ts_code AND o.trade_date < CAST(e.d AS DATE)
                  ORDER BY o.trade_date DESC LIMIT 1) AS f_before,
                 (SELECT o.adj_factor FROM oldf o WHERE o.ts_code=e.ts_code AND o.trade_date >= CAST(e.d AS DATE)
                  ORDER BY o.trade_date LIMIT 1) AS f_at
          FROM ev e)
        -- 只修「回看窗口内」且「库内已有历史」的事件：窗口之前的历史不碰
        -- （检测器给的是近端 200/260 根，退市品种会带出很久以前的事件 —— 不限窗就会改老历史）
        SELECT ts_code, d, ratio FROM chk
        WHERE d >= DATE '{start}' AND f_before IS NOT NULL AND ratio > 0
          AND (f_at IS NULL OR abs(f_at / f_before - 1) < 0.5 * abs(ratio - 1))""")
        n_need = con.execute("SELECT count(*) FROM ev_need").fetchone()[0]

    # ── 组装拉取行（新行因子 = 末值顺延 × 事件比例；已有行因子留空待 SQL 取库内值） ──
    rows = []
    for code, bars in pulled.items():
        last_date, last_f = head.get(code, (None, 1.0))
        evs = [(d, r) for d, r in events.get(code, []) if last_date and d > last_date]
        for b in bars:
            d, o, c_, h, l, v = b[0], float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])
            if d < start or d > end:          # 近端窗口比回看起点更早 ⇒ 只取窗口内
                continue
            if not (o > 0 and c_ > 0 and h > 0 and l > 0) or h < l:
                continue
            if last_date and d <= last_date:
                k = None                                   # 已有行：因子取库内值（只覆盖价量）
            elif last_date:
                k = last_f * event_multiplier(evs, after=last_date, upto=d)
            else:
                k = event_multiplier(events.get(code, []), upto=d)      # 无历史的新标的
            vol = int(round(v * 100))
            rows.append((code, d, o, h, l, c_, k, vol, round(c_ * vol, 2)))
    print(f"拉取完成：{len(pulled)} 只 | 拉取行 {len(rows):,} | 事件 {n_events} 起"
          f"（窗口内 {n_events_win} 起 / 需修正 {n_need} 起）| 失败标的 {n_fail_codes}")

    if a.dry_run:
        print("--dry-run：不写盘")
        if a.json:
            print(json.dumps({"dry_run": True, "pulled_rows": len(rows), "events": n_events,
                              "events_in_window": n_events_win,
                              "events_to_apply": n_need, "failed_symbols": n_fail_codes},
                             ensure_ascii=False))
        return 0

    import pandas as pd
    df = pd.DataFrame(rows, columns=["ts_code", "trade_date", "open_raw", "high_raw", "low_raw",
                                     "close_raw", "k_new", "vol", "amount"])
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date
    con.register("pull_df", df)
    con.execute("CREATE OR REPLACE TEMP TABLE pull AS SELECT * FROM pull_df")
    con.unregister("pull_df")

    added = replaced = fixes = 0
    years = {int(r[0]) for r in con.execute(
        "SELECT DISTINCT year(CAST(trade_date AS DATE)) FROM pull").fetchall()}
    if n_need:
        years |= {int(r[0]) for r in con.execute("SELECT DISTINCT year(d) FROM ev_need").fetchall()}
    min_year = int(start[:4])
    stale = sorted(y for y in years if y < min_year)      # 防御：绝不动回看窗口之前的历史文件
    if stale:
        print(f"  忽略窗口之前的年份文件：{stale}")
        years = {y for y in years if y >= min_year}
    TMP.mkdir(parents=True, exist_ok=True)
    for y in sorted(years):
        f = DAY / f"{y}.parquet"
        if not f.exists():
            print(f"  跳过 {y}（年文件不存在，缺历史基座）", file=sys.stderr)
            continue
        con.execute(f"CREATE OR REPLACE TEMP VIEW old AS SELECT * FROM read_parquet('{f.as_posix()}')")
        n_old = con.execute("SELECT count(*) FROM old").fetchone()[0]
        # 本次拉取行：已有行沿用库内因子（只覆盖价量），新行用 k_new
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE ny AS
        SELECT p.ts_code, p.trade_date, p.open_raw, p.high_raw, p.low_raw, p.close_raw,
               COALESCE(o.adj_factor, p.k_new) AS adj_factor,
               p.open_raw  * COALESCE(o.adj_factor, p.k_new) AS open_adj,
               p.high_raw  * COALESCE(o.adj_factor, p.k_new) AS high_adj,
               p.low_raw   * COALESCE(o.adj_factor, p.k_new) AS low_adj,
               p.close_raw * COALESCE(o.adj_factor, p.k_new) AS close_adj,
               p.vol, p.amount, NULL AS pct_chg, 1 AS trade_status, 'tx_bfq' AS amount_unit
        FROM pull p LEFT JOIN old o ON o.ts_code = p.ts_code AND o.trade_date = p.trade_date
        WHERE year(p.trade_date) = {y}""")
        rep = con.execute("SELECT count(*) FROM ny n JOIN old o USING (ts_code, trade_date)").fetchone()[0]
        # 自愈修正：事件比例乘到事件日及之后的库内行
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE mult AS
        SELECT o.ts_code, o.trade_date, product(e.ratio) m
        FROM old o JOIN ev_need e ON e.ts_code = o.ts_code AND e.d <= o.trade_date
        WHERE year(o.trade_date) = {y} GROUP BY 1, 2""")
        n_fix = con.execute("SELECT count(*) FROM mult").fetchone()[0]
        con.execute(f"""COPY (
            WITH old_fix AS (
              SELECT o.ts_code, o.trade_date, o.open_raw, o.high_raw, o.low_raw, o.close_raw,
                     o.adj_factor * COALESCE(m.m, 1.0) AS adj_factor,
                     CASE WHEN m.m IS NULL THEN o.open_adj  ELSE o.open_raw  * o.adj_factor * m.m END AS open_adj,
                     CASE WHEN m.m IS NULL THEN o.high_adj  ELSE o.high_raw  * o.adj_factor * m.m END AS high_adj,
                     CASE WHEN m.m IS NULL THEN o.low_adj   ELSE o.low_raw   * o.adj_factor * m.m END AS low_adj,
                     CASE WHEN m.m IS NULL THEN o.close_adj ELSE o.close_raw * o.adj_factor * m.m END AS close_adj,
                     o.vol, o.amount, o.pct_chg, o.trade_status, o.amount_unit
              FROM old o LEFT JOIN mult m ON m.ts_code=o.ts_code AND m.trade_date=o.trade_date),
            kept AS (SELECT * FROM old_fix
                     WHERE (ts_code, trade_date) NOT IN (SELECT ts_code, trade_date FROM ny))
            SELECT * FROM kept UNION ALL BY NAME SELECT * FROM ny)
            TO '{(TMP / f'{y}.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)""")
        n_out = con.execute(f"SELECT count(*) FROM read_parquet('{(TMP / f'{y}.parquet').as_posix()}')").fetchone()[0]
        n_ny = con.execute("SELECT count(*) FROM ny").fetchone()[0]
        if n_out != n_old - rep + n_ny:
            raise SystemExit(f"行数校验失败 {y}：旧 {n_old:,} - 覆盖 {rep:,} + 新 {n_ny:,} ≠ 出 {n_out:,}，拒绝落盘")
        os.replace(TMP / f"{y}.parquet", f)
        added += n_out - n_old + rep
        replaced += rep
        fixes += n_fix
        print(f"  {y}: 旧 {n_old:,} → 新 {n_out:,}（新增 {n_out - n_old + rep:,} / 覆盖 {rep:,} / "
              f"因子修正 {n_fix:,} 行）")
    if added or n_need:
        notify_backup()
        # 2026-10-11：**公司行为事件表随日更重建**（份额折算/分红 ⇒ 回测除权除息会计层；
        # 派生自复权因子阶跃）。不重建的后果是静默的：新增折算/分红不进事件表 ⇒
        # 回测里持仓当日凭空跳空（实测 588200 一天 −61.9%）。失败不阻断日更，只告警。
        try:
            import subprocess as _sp
            _ca = pathlib.Path(__file__).with_name("ETF公司行为.py")
            if _ca.exists():
                _r = _sp.run([sys.executable, str(_ca), "--json"],
                             capture_output=True, text=True, encoding="utf-8")
                if _r.returncode != 0:
                    print("⚠️ ETF公司行为 重建失败（回测会计层可能过期）：" + (_r.stderr or "")[:200])
        except Exception as _e:      # noqa: BLE001
            print("⚠️ ETF公司行为 重建异常：%s" % _e)
    latest = con.execute(f"SELECT max(trade_date) FROM read_parquet('{glob}')").fetchone()[0]
    broken = con.execute(f"""
        WITH x AS (SELECT ts_code, trade_date, close_adj,
                          lag(close_adj) OVER (PARTITION BY ts_code ORDER BY trade_date) p
                   FROM read_parquet('{glob}'))
        SELECT count(*) FROM x WHERE p IS NOT NULL AND p > 0 AND abs(close_adj/p - 1) > 0.25
             AND trade_date >= DATE '{start}'""").fetchone()[0]
    ledger = day_ledger(con, glob, start, time.strftime("%Y-%m-%d"))
    # 🔴 DEF-20261026-28：**算出来的账本必须落盘并被判据消费**（此前只是内部返回值 ⇒ 全绿）。
    # 落盘失败**不阻断**日更（数据本身已写好），但必须显式喊出来（不许静默）。
    _led_path = ""
    if not DRY[0]:
        try:
            _led_path = write_day_ledger(ledger, glob)
        except Exception as _e:                                        # noqa: BLE001
            print(f"⚠️ 逐日账本落盘失败（ETF质检 E6 将失去侧车核对）：{_e}", file=sys.stderr)
    _bad_days = [x for x in ledger if x["state"] != "ok"]
    print(f"完成：新增 {added:,} 行 / 覆盖 {replaced:,} 行 / 因子修正 {fixes:,} 行（{n_need} 起事件）| "
          f"事实层最新日 {latest} | 失败标的 {n_fail_codes} | 空返回 {n_empty_codes}"
          f"（真异常 {len(empty_real)} / 长期无数据 {len(empty_dead)} / 从无历史 "
          f"{len(empty_never)}） | 窗口内断裂点 {broken} | "
          f"用时 {time.time() - t0:.0f}s")
    if fails:
        print("失败样例：", fails[:5])
    if empties:
        print("空返回样例：", empties[:5])
    if events:
        keys = sorted(events)
        print(f"检出事件标的 {len(keys)} 只：{keys[:8]}{' …' if len(keys) > 8 else ''}")
    if _bad_days:
        print(f"  ⚠️ 逐日标的数不达标（< 0.9×窗口峰值）{len(_bad_days)} 天："
              + "、".join(f"{x['date']}({x['symbols']})" for x in _bad_days[:6])
              + " —— ETF质检 E6 会判红；补数见该判据的 detail", file=sys.stderr)
    if _led_path:
        print(f"  逐日账本已落盘：{_led_path}（{len(ledger)} 天）")
    # 🔴 A-02：**异常要让 rc 说话**（原先 `return 0` 恒成功 ⇒ 取数失败与空返回全链静默）。
    #    口径与同仓先例一致（`分钟腾讯日更.py`：fails 非空 ⇒ rc=1）；⑥c 步是 critical=False
    #    ⇒ 失败只记整轮 FAIL、不阻塞下游（可见性与"不误伤链"两者兼顾）。
    #    `empty_dead`（退市/长期停牌）**不算失败**：每天一批固定假红会把告警训成噪声。
    bad = bool(n_fail_codes or empty_real)
    if a.json:
        print(json.dumps({
            "step": "etf", "window": {"start": start, "end": end},
            "codes": len(codes), "pulled": len(pulled), "added": added, "replaced": replaced,
            "events": n_events, "events_in_window": n_events_win,
            "events_applied": n_need, "rows_fixed": fixes,
            "failed_symbols": n_fail_codes, "fails": fails[:20], "latest": str(latest),
            "empty_symbols": n_empty_codes, "empty_anomaly": empty_real[:20],
            "empty_no_data": empty_dead[:20], "empty_never": empty_never[:20], "empties": empties[:20],
            "raw_layer": {"domain": "etf", "root": str(RAW_ROOT / "etf"), "ok": _RAW_OK,
                          "enabled": bool(_RAW_OK and not DRY[0]), "err": _RAW_ERR},
            "broken_points": broken, "ledger": ledger,
            "ledger_path": _led_path, "ledger_bad_days": [x["date"] for x in _bad_days],
            "seconds": round(time.time() - t0, 1),
            "factor_mode": "off" if a.no_factor else "qfq_event",
            "ok": not bad,
        }, ensure_ascii=False))
    return 1 if bad else 0


def _self_test() -> int:
    """判据自检（**不联网、不写业务盘**）：空返回必须成为失败、原始层必须落在响应最新交易日。

    负例化身（改回旧行为立刻红）：
      · `fetch` 空返回改回 `return []` ⇒ ① FAIL（那正是 A-02 的静默姿势）；
      · 原始层目录日改回"运行日/请求日" ⇒ ② FAIL（窗口制源必须按响应最新交易日归档）；
      · 空返回分类不分"死码" ⇒ ③ FAIL（每天一批固定假红会把告警训成噪声）；
      · 部分成功闸门改回"取到多少写多少" ⇒ ⑦/⑦a FAIL（DEF-20261026-28 ③）。
    """
    import gzip as _gz
    import shutil
    import tempfile
    ok = True

    def ck(name: str, cond: bool) -> None:
        nonlocal ok
        ok = ok and bool(cond)
        print(f"  {'✓' if cond else '✗'} {name}")

    empty_body = b'{"data":{"sh510880":{"day":[]}}}'

    class _Resp:
        status_code = 200
        content = empty_body

        def json(self):
            return {"data": {"sh510880": {"day": []}}}

    class _SessEmpty:
        def get(self, *a, **k):
            return _Resp()

    real_sess = globals().get("sess")
    real_pause = PAUSE[0]
    globals()["sess"] = lambda: _SessEmpty()
    PAUSE[0] = 0.0
    try:
        try:
            fetch("510880.SH", "", "", "bfq", 260, retries=2)
            ck("① 空返回必须抛 EmptyResponse（旧行为 return [] = 静默跳过）", False)
        except EmptyResponse:
            ck("① 空返回抛 EmptyResponse（不再静默跳过）", True)
        except Exception as e:                                        # noqa: BLE001
            ck(f"① 空返回抛的应是 EmptyResponse，实得 {type(e).__name__}: {e}", False)
        # `empty_ok=True`（更早区间的补拉）仍应返回 []（"确实没有"是合法答案）
        got = fetch("510880.SH", "2026-06-01", "2026-07-01", "bfq", 260, retries=1, empty_ok=True)
        ck("①b `empty_ok=True`（区间补拉）空返回返回 []（不算失败）", got == [])

        # ② 有数据 ⇒ 返回 bars 且**源原样字节**落在「响应最新交易日」
        bars_body = b'{"data":{"sh510880":{"day":[["2026-10-16",1,1,1,1,1.0]]}}}'

        class _Resp2:
            status_code = 200
            content = bars_body

            def json(self):
                return {"data": {"sh510880": {"day": [["2026-10-16", 1, 1, 1, 1, 1.0]]}}}

        globals()["sess"] = lambda: type("S", (), {"get": lambda *a, **k: _Resp2()})()
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="etfraw_"))
        saved_root = _RAW.RAW_ROOT if _RAW_OK else None
        try:
            if _RAW_OK:
                _RAW.RAW_ROOT = tmp
            _ = _RAW.write if _RAW_OK else None            # 触发模块属性存在性（早失败）
            bars = fetch("510880.SH", "", "", "bfq", 260, retries=1)
            day = raw_day(bars, "1999-01-01")
            f = tmp / "etf" / day / (raw_ident("510880.SH", "bfq", "", "", 260) + ".gz")
            good = (bars and day == "2026-10-16" and f.exists()
                    and _gz.decompress(f.read_bytes()) == bars_body)
            ck(f"② 原始层落在响应最新交易日 {day} 且逐字节等于源响应（{f.name}）", good)
            # ident 稳定性：同一次调用必须落到同一个键（幂等覆盖，不是每天新增一份）
            f2 = tmp / "etf" / day / (raw_ident("510880.SH", "bfq", "", "", 260) + ".gz")
            ck("②b ident 稳定（重复运行同键覆盖，不新增文件）", f2 == f and f2.exists())
        finally:
            if _RAW_OK and saved_root is not None:
                _RAW.RAW_ROOT = saved_root
            shutil.rmtree(tmp, ignore_errors=True)
    finally:
        globals()["sess"] = real_sess
        PAUSE[0] = real_pause

    # ③ 空返回分类：有近期行情 ⇒ 真异常；长期无数据 ⇒ 单列；**从无历史 ⇒ 单列**；
    #    但 `head` 整体读不到 ⇒ 一律真异常（fail-closed：那可能是事实层读取失败）
    real, dead, never = classify_empty(["AAA", "BBB", "CCC"],
                                       {"AAA": "2026-10-16", "BBB": "2020-01-01"}, "2026-09-18")
    ck(f"③ 空返回分类 real={real} / no_data={dead} / never={never}",
       real == ["AAA"] and dead == ["BBB"] and never == ["CCC"])
    real2, dead2, never2 = classify_empty(["AAA", "BBB"], {}, "2026-09-18")
    ck(f"③b head 读不到 ⇒ **不许**落进 never（fail-closed）real={real2} / never={never2}",
       sorted(real2) == ["AAA", "BBB"] and never2 == [])

    # ── ④ 源侧挑战页熔断（2026-10-26，DEF-20261026-05）─────────────────────────
    #   负例化身：把 `_t[:1] == "<"` 或 `status_code >= 400` 删掉 ⇒ ④ 立刻 FAIL
    #   （挑战页会被当成普通"取数失败"⇒ 又回到"2695 只同名失败、白烧 3000s"）。
    class _R501:
        status_code = 501
        text = '<!DOCTYPE html><html><head><script>var i=location.href</script></head></html>'
        content = b"<html>"

        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    class _S501:
        def get(self, *a, **k):
            return _R501()

    global sess
    _save_sess, _save_n = sess, _CHAL["n"]
    local_ok = True
    try:
        sess = lambda: _S501()                                    # noqa: E731
        _CHAL["n"] = 0
        try:
            fetch("510300.SH", "", "", fq="bfq", count=5, retries=3)
            local_ok = False
        except SourceChallenge:
            pass
        ck(f"④ 挑战页（501+HTML）⇒ SourceChallenge，**不重试**（计数器只 +1，n={_CHAL['n']}）",
           local_ok and _CHAL["n"] == 1)

        # 反例：**200 + 空体**不是挑战页 ⇒ 仍走旧路径（RuntimeError/EmptyResponse），不许误判成"被封"
        class _R200(_R501):
            status_code = 200
            text = ""
            content = b""

        class _S200:
            def get(self, *a, **k):
                return _R200()

        local_ok2 = False
        try:
            sess = lambda: _S200()                                # noqa: E731
            _CHAL["n"] = 0
            try:
                fetch("510300.SH", "", "", fq="bfq", count=5, retries=1)
            except SourceChallenge:
                local_ok2 = False
            except Exception:                                     # noqa: BLE001
                local_ok2 = (_CHAL["n"] == 0)
        except Exception:                                         # noqa: BLE001
            local_ok2 = False
        ck(f"④b 200+空体 **不**误判成挑战页（计数器不动，n={_CHAL['n']}）", local_ok2)

        # ── ⑤ 多网关只在"**非挑战页**的故障"上生效（2026-10-26，DEF-20261026-05）────────
        #   设计要求（别搞反）：挑战页 ⇒ **不换备路、不重试**（换域名继续刷只会把备路也刷死，
        #   实测 03:42 老域名还 200、05:35 就一起被挡）。但**普通网络错误**（超时/连接重置/
        #   源侧 5xx 但回了 JSON）必须**落到备路**，否则 GWS 等于白配。
        class _SBoom:
            def get(self, *a, **k):
                raise ConnectionError("模拟主域名连接重置")

        class _SGood:
            def get(self, *a, **k):
                return _Resp2()

        calls = {"n": 0}

        class _SFirstBoom:
            """第一次（主域名）抛网络错，第二次（备路）回正常 JSON。"""

            def get(self, *a, **k):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ConnectionError("模拟主域名连接重置")
                return _Resp2()

        globals()["sess"] = lambda: _SFirstBoom()
        try:
            bars5 = fetch("510880.SH", "", "", "bfq", 260, retries=1)
            ck(f"⑤ 主域名网络错 ⇒ 自动走备路并成功（请求 {calls['n']} 次，拿回 {len(bars5)} 根）",
               bool(bars5) and calls["n"] >= 2)
        except Exception as e:                                      # noqa: BLE001
            ck(f"⑤ 主域名网络错应走备路成功，实得 {type(e).__name__}: {e}", False)
        globals()["sess"] = lambda: _SBoom()
        try:
            fetch("510880.SH", "", "", "bfq", 260, retries=1)
            ck("⑤b 两路都网络错 ⇒ 抛错且错误文案带主机名", False)
        except SourceChallenge:
            ck("⑤b 两路都网络错 **不该**报成挑战页（挑战页是「被封」专用通道）", False)
        except Exception as e:                                      # noqa: BLE001
            msg = str(e)
            ck(f"⑤b 两路都网络错 ⇒ 抛错且点名主机（{msg[:60]}）",
               ("gtimg.cn" in msg or "qq.com" in msg) and _CHAL["n"] == 0)
        globals()["sess"] = lambda: _SGood()                        # 备路复原，后面的用例照旧

        # ── ⑥ 两路都是挑战页 ⇒ 一次调用只记 **1** 次熔断（不换路、不重试），文案点名主机 ──
        _CHAL["n"] = 0
        globals()["sess"] = lambda: _S501()
        try:
            fetch("510300.SH", "", "", fq="bfq", count=5, retries=3)
            ck("⑥ 两路都挑战页 ⇒ 必须抛 SourceChallenge", False)
        except SourceChallenge as e:
            ck(f"⑥ 两路都挑战页 ⇒ SourceChallenge 且文案点名主机、只记 1 次（n={_CHAL['n']}；{str(e)[:40]}）",
               "gtimg.cn" in str(e) and _CHAL["n"] == 1)
        except Exception as e:                                      # noqa: BLE001
            ck(f"⑥ 两路都挑战页 ⇒ 应抛 SourceChallenge，实得 {type(e).__name__}: {e}", False)
    finally:
        sess, _CHAL["n"] = _save_sess, _save_n

    # ── ⑦ 部分成功闸门（2026-10-26，DEF-20261026-28 ③）────────────────────────────
    #   负例化身：把 `partial_success_block` 改成恒 `return False, 1.0`（或把
    #   `MIN_SUCCESS_FRAC` 调到 0.001）⇒ ⑦/⑦a 立刻 FAIL —— 那就回到"取到 3 只也只管写"
    #   的旧姿态（10-20~10-23 每天只剩 3~4 只、ETF质检全绿）。
    _b, _f = partial_success_block(3, 2515)
    ck(f"⑦ 现场形态 3/2515 = {_f:.2%} ⇒ **必须拦**（10-20~10-23 那 4 天）", _b)
    _b, _f = partial_success_block(4, 2000)
    ck(f"⑦a 4/2000 = {_f:.2%} ⇒ 仍必须拦（「零星几只」不是成功）", _b)
    _b, _f = partial_success_block(1990, 2000)
    ck(f"⑦b 1990/2000 = {_f:.1%} ⇒ **不拦**（正常零星失败不许误伤日更）", not _b)
    _b, _f = partial_success_block(3, 3)
    ck("⑦c 显式小样本（`--codes` 手选 3 只、全成功）⇒ 不拦", not _b)
    _b, _f = partial_success_block(0, 0)
    ck("⑦d 分母 ≤0（名录/事实层本身坏了）⇒ 不拦，交别的判据报", not _b)
    ck(f"⑦e 阈值没被放宽（MIN_SUCCESS_FRAC={MIN_SUCCESS_FRAC} ≥ 0.9；现场是 0.12%）",
       MIN_SUCCESS_FRAC >= 0.9)

    print("自检：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_LOG.run(main))
