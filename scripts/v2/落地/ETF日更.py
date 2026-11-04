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
import datetime
import gzip
import hashlib
import json
import os
import pathlib
import re
import statistics as st
import sys
import threading
import time
from collections import Counter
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
    # 覆盖区间**按解析出来的 bar 写**（不是按请求参数推）：腾讯 `count` 会封顶只回最近
    # 250~260 根 ⇒ 请求窗口 ≠ 实际覆盖窗口（规则表 `cover_meta_fallback=False` 的原话）。
    # 写真实覆盖 ⇒ 原始层判据（RW-1c 的 `cover_hit`）才有可信的取证依据。
    try:
        _ds = sorted({str(b[0]) for b in (bars or []) if b and b[0]})
        # `cover.days` 必须是**日期列表**（`原始层._norm_cover` 的契约），不是根数
        _cover = {"start": _ds[0], "end": _ds[-1], "days": _ds} if _ds else None
    except Exception:                                                  # noqa: BLE001
        _cover = None
    try:
        _RAW.write("etf", day, raw_ident(ts_code, fq, start, end, count), content,
                   url=via or GW,
                   params={"param": f"{tp_key(ts_code)},day,{start},{end},{count},{fq}"},
                   cover=_cover,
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
#: 🆕 **2026-11-04 实测第三条路**：`ifzq.gtimg.cn`（无 www）与 `proxy.finance.qq.com`
#:   是**同一个后端**的另一台边缘机 —— 现场（21:5x）三台同时测：`web.ifzq.gtimg.cn`
#:   **0/30（每次 501 WAF 页）**、`ifzq.gtimg.cn` **30/30**、`proxy.finance.qq.com` **30/30**
#:   ⇒ **封禁是「按边缘主机」各自记账的**，不是"整家腾讯封了本机 IP"。
#:   ⚠️ 这条推翻 2026-10-26 那条"挑战页 ⇒ 不许换备路"的推论（当时看到的是"先后被挡"，
#:   于是以为换路只会把备路一起刷死）。现在的口径：**某台被挡就把它放进冷却期、换下一台**，
#:   冷却主机在冷却期内**一次都不碰**（不重试、不加速），三台全冷却才熔断整轮。
GW_ALT = "https://ifzq.gtimg.cn/appstock/app/fqkline/get"
GWS = (GW, GW_FALLBACK, GW_ALT)
#: 单台主机被挑战页打中后的**冷却期**（秒）。实测：一处被挡的窗口至少以小时计
#: （10-26 05:35 起 ↔ 11-04 21:5x 仍挡），30 分钟是最保守的量级 —— 冷却期内该主机
#: **零请求**，只换别的健康主机。
HOST_COOLDOWN_S = 1800
#: 主机健康账（进程内 + 跨轮持久化到 `fact\etf\etf_source_health.json` 的 `hosts` 段）：
#:   `cool_until` = 该主机冷却到期的 epoch 秒（0 = 健康）；`ok`/`chal` = 累计成功/被挑战次数。
_HOSTS: dict = {}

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

#: 🔴 **2026-11-04（DEF-20261103-02 / DEF-20261104-01）源侧额度实测后的两个结构性改动** ——
#:   现场（见 `工作区\ETF源修复_20261104\诊断_源侧配额与请求账.md`）：
#:   · 单发 / 短突发**现在是通的**（21:14 实测 78 次请求、最高 3.42 req/s，零挑战页）；
#:   · 但按日累计的额度**塌了**：2026-10-16 / 10-19 各拿到 3,898 / 3,886 个响应（≈1,949 只
#:     × bfq+qfq）之后，从 10-20 起每轮只拿到 0 / 141 / 91 / 150 / 157 / 79 / 11 只就被挡；
#:   · 结论：**不是"某个域名坏了"，是"每天的请求预算有限"** ⇒ 全池 2,695 × 2 = 5,390 次
#:     请求/轮 在这个通道上**结构性地做不完**（6c 的步超时是 1200s，5,390 次至少要 4.5 req/s
#:     才塞得进去，而那正是把 WAF 撞出来的速率）。
#:   ⇒ 两条不碰任何闸门的结构性改法：
#:     ① **请求数减半以上**：bfq 每轮必拉（价量是事实层本体），qfq 只用于"事件检测"，
#:        改为**轮转巡检**（每轮抽 1/N 的标的，N 天覆盖全池）+ **候选立即查**（bfq 窗口里
#:        单日 |涨跌| ≥ 8% 的标的当场补 qfq）—— 折算/分红事件被检出的**滞后** ≤ N 个交易日，
#:        而事件一旦检出，`ev_need` 的自愈逻辑会**回填事件日及之后所有行**（口径不丢，只晚到）。
#:     ② **断点续传**：每只票的源原样字节本来就已经落在原始层（A-02）⇒ 重跑时**先读原始层**
#:        （`--reuse-raw`，默认开），只有原始层里没有"够新"的字节时才发请求。这样一轮被挡
#:        不白费：下一轮从上次停下的地方接着走，总请求数不翻倍。
FACTOR_CADENCE = 5      # qfq 轮转巡检：每轮抽 1/N 的标的（1 = 每轮全量，等价旧行为）
EV_CAND_MOVE = 0.08     # 候选事件：bfq 窗口内单日 |收盘涨跌| ≥ 8% ⇒ 当场补 qfq（份额折算量级）
REUSE_RAW = [True]      # 断点续传开关（`--no-reuse-raw` 关闭；`--dry-run` 下不落盘也不读）
#: 源侧健康度侧车（`fact\etf\etf_source_health.json`）—— **只报不判**：给未来的"源侧健康度
#: 进门禁"（DEF-20261104-01 ③）留数据。判据本体在 `质检\ETF质检.py`（**不在本次写域**）。
HEALTH = BASE / "etf_source_health.json"
HEALTH_TAIL = 60        # 只留最近 N 轮，避免无限增长
#: **空返回负缓存**（2026-11-04）：`etf_basic` 里 180 只**从无历史**、约 40 只长期停牌，
#: 它们的空响应每轮要烧 1~3 次请求（重试 × 换主机），全池跑一轮白烧 200~500 次额度 ——
#: 而额度正是这一单的病根。⇒ 当天确认过"源侧确实没有 K 线"的 (code,fq) 记在
#: `fact\etf\etf_empty_cache.json`，当天不再发请求（**只当天有效**：新上市/复牌的票
#: 次日就会重新检查；判据侧口径不变 —— 它们仍然进 `empty_never`/`empty_no_data` 两桶，
#: 不计失败、也不参与部分成功闸门的分母）。
EMPTY_CACHE = BASE / "etf_empty_cache.json"
_EMPTY_HITS: dict = {}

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
#: 本轮熔断的**原因**：`challenges`（挑战页累计到阈值）或 `all_cooling`（三台主机全在冷却期）。
#: 收口文案必须区分 —— 否则会出现"因挑战页中止"但"挑战页累计 0 次"这种自相矛盾的日志。
_ABORT_KIND = [""]
#: 挑战页原文样例（最多留 3 条）：出单时"拿不到挑战页原文"是 DEF-20261103-02 的
#: 已排除项之一（"反爬判定误报"因此没能完全排除）⇒ 现在每次熔断都留证。
_CHAL_SAMPLE = []


class SourceChallenge(RuntimeError):
    """源侧返回 **HTML 挑战页**（WAF/封禁）—— 主机级或 IP 级故障，不是单标的取数失败。

    🔴 2026-11-04（DEF-20261103-02 ③）：把**主机名 / HTTP 状态 / body 头**做成属性，
    不再只是拼进字符串 —— 熔断收口要按"哪个主机被挡、什么状态码、挡了几次"出直方图，
    否则下次仍然答不出"是标的问题还是主机问题"（出单时的原话）。
    """

    def __init__(self, msg: str, *, host: str = "", status=None, body_head: str = ""):
        super().__init__(msg)
        self.host = host
        self.status = status
        self.body_head = body_head


#: 失败原因归桶（只给**人看与计数**用，不参与任何判定）：把 `type: msg（host）` 压成
#: `类型@主机`。熔断/闸门收口都打印它 —— 出单时的现场是"只打计数、拿不到标的与原因"。
_REASON_RE = re.compile(r"^(?P<kind>[A-Za-z_][A-Za-z0-9_]*)")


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


def factor_slot(ts_code: str, cadence: int, run_index: int) -> bool:
    """**纯函数**（`--self-test` ⑧ 覆盖）：本轮是否轮到这只票做 qfq 事件巡检。

    `cadence <= 1` ⇒ 恒 True（= 旧行为：每轮全量 qfq）。否则按 `md5(ts_code)` 的稳定槽位
    与 `run_index % cadence` 比对 —— 稳定哈希保证：连续 `cadence` 轮里每只票**恰好**轮到一次
    （用 `hash()` 不行：它带 PYTHONHASHSEED 随机化，同一只票的槽位每次运行都变 ⇒ 有的票
    永远轮不到、有的一直轮 —— 那就成了静默的覆盖漏洞）。
    """
    if cadence is None or cadence <= 1:
        return True
    h = int(hashlib.md5(str(ts_code).encode()).hexdigest()[:8], 16)
    return h % int(cadence) == int(run_index) % int(cadence)


def needs_factor_now(bars, th: float = EV_CAND_MOVE) -> tuple[bool, float]:
    """**纯函数**（`--self-test` ⑧ 覆盖）：bfq 窗口内是否出现"候选事件日"。

    返回 `(需当场补 qfq, 窗口内最大单日 |涨跌|)`。判据 = 相邻两根收盘的比值偏离 1 超过 `th`：
    份额折算量级（实测 588200 一天 −61.9%）必然命中；折算/分红恰好是 qfq 与 bfq 的**比例阶跃**
    ⇒ 这是"轮转巡检"漏检的**兜底通道**：不在本轮槽位里但当天有大阶跃的标的，仍然当场查。
    ⚠️ 它**不改变**事件判定口径（仍由 `detect_events` 的 step-fit 判），只是决定"这一轮要不要
    为这只票多发一次 qfq 请求"。
    """
    worst = 0.0
    prev = None
    for b in (bars or []):
        try:
            c = float(b[2])
        except (TypeError, ValueError, IndexError):
            continue
        if prev and prev > 0 and c > 0:
            worst = max(worst, abs(c / prev - 1))
        prev = c
    return (worst >= th), worst


def fail_buckets(fails) -> dict:
    """**纯函数**（`--self-test` ⑦ 覆盖）：失败明细 → `{codes, hosts, status, reasons}`。

    `fails` 元素形如 `(code, kind, msg)`（主路径）或 `(code, kind, msg, host, status)`。
    熔断收口与部分成功闸门都必须把 **标的代码** 打出来（DEF-20261103-02 ③ 的验收判据）——
    出单时的现场是"每晚只差 7~9 只，但一个代码都拿不到"，导致无法判断是标的问题还是主机问题。
    """
    codes, hosts, stat = set(), Counter(), Counter()
    reasons = Counter()
    for it in (fails or []):
        code = it[0] if len(it) > 0 else "?"
        kind = it[1] if len(it) > 1 else "?"
        msg = str(it[2]) if len(it) > 2 else ""
        host = it[3] if len(it) > 3 else ""
        status = it[4] if len(it) > 4 else None
        codes.add(code)
        reasons[f"{kind}"] += 1
        for h in (host,):
            if h:
                hosts[h] += 1
        if status is not None:
            stat[str(status)] += 1
        if not host:
            m = re.search(r"（([A-Za-z0-9.\-]+\.[A-Za-z]{2,})）", msg)
            if m:
                hosts[m.group(1)] += 1
        m = re.search(r"HTTP (\d{3})", msg)
        if m and not status:
            stat[m.group(1)] += 1
    return {"codes": sorted(codes), "hosts": dict(hosts), "status": dict(stat),
            "reasons": dict(reasons)}


def _replay_index(days: int = 8, recent_h: float = 24.0) -> dict:
    """扫原始层目录建 `(ts_code, fq) -> [(dir_day, start, count, path, mtime), …]`。

    扫哪些目录（两条并集，任一命中就要）：
      · 目录名最新 `days` 个（活水标的：目录日 = 响应最新交易日 ≈ 今天）；
      · 二级目录 **mtime 在最近 `recent_h` 小时**（死码的响应目录日停在很多年前，
        按名字永远排不进前 8 ⇒ 不复用它们，等于每轮都白拉一遍那几百只退市/停牌票）。
    为什么不靠 ident 猜：ident 里带**请求窗口**（`<code>.day.<fq>.<start>_<end>_<count>`），
    窗口随 `--days/--since/--count` 变 ⇒ 只能按 `(code, fq)` 建索引，再用"够不够新"筛。
    """
    out: dict = {}
    root = RAW_ROOT / "etf"
    if not root.exists():
        return out
    all_dirs = [p for p in root.iterdir() if p.is_dir() and p.name != "_index"]
    keep = set(sorted(all_dirs, key=lambda p: p.name, reverse=True)[:days])
    cutoff = time.time() - recent_h * 3600
    for p in all_dirs:
        if p in keep:
            continue
        try:
            if p.stat().st_mtime >= cutoff:
                keep.add(p)
        except OSError:
            continue
    for d in sorted(keep, key=lambda p: p.name, reverse=True):
        for f in d.glob("*.gz"):
            if f.name.endswith(".gz.patched"):
                continue
            ident = f.name[:-3]
            if ".day." not in ident:
                continue
            code, rest = ident.split(".day.", 1)
            if "." not in rest:
                continue
            fq, win = rest.split(".", 1)
            m = re.match(r"^(_|\d{4}-\d{2}-\d{2})_(?:_|\d{4}-\d{2}-\d{2})_(\d+)$", win)
            if not m:
                continue
            start = "" if m.group(1) == "_" else m.group(1)
            count = int(m.group(2))
            try:
                mt = f.stat().st_mtime
            except OSError:
                mt = 0.0
            out.setdefault((code, fq), []).append((d.name, start, count, f, mt))
    return out


def replay_bars(idx: dict, ts_code: str, fq: str, target_end: str, need_start: str = "",
                allow_older: bool = False, fresh_h: float = 24.0):
    """**纯函数**（`--self-test` ⑨ 覆盖）：从原始层找一份**够新**的响应重放 → `(bars, 来源)`。

    复用判据（三条都要满足，任一不满足就老实发网络请求）：
      ① 响应里**最新一根 K 线日 ≥ `target_end`** —— 否则那份字节是旧的，重放等于把今天的数据吃掉；
      ② `need_start` 非空时还要求**最早一根 ≤ `need_start`**（更早区间的补拉必须真覆盖到区间起点）；
      ③ 同一 `(code, fq)` 多份候选时取**最新目录日 + 根数最多**的那份。

    `allow_older=True`（**只给事实层里长期无数据/从无历史的死码用**）：这类标的的源侧最新一根
    K 线本来就停在很多年前，拿"最新 K 线 ≥ 今天"去要求它等于每轮都重拉一遍（白烧额度）。
    此时放宽为"**最近 `fresh_h` 小时内从源拿过**即可复用"，即"今天已经确认过它没新数据"。
    """
    cands = idx.get((ts_code, fq)) or []
    best = None
    _now = time.time()
    for dir_day, start, count, path, mt in cands:
        if allow_older and (not mt or (_now - mt) > fresh_h * 3600):
            continue
        try:
            with open(path, "rb") as fh:
                payload = gzip.decompress(fh.read())
            js = json.loads(payload)
            key = tp_key(ts_code)
            node = (js.get("data") or {}).get(key) or {}
            bars = node.get("day") or node.get(f"{fq}day") or []
        except Exception:                                          # noqa: BLE001
            continue
        if not bars:
            continue
        try:
            newest = max(str(b[0]) for b in bars)
            oldest = min(str(b[0]) for b in bars)
        except Exception:                                          # noqa: BLE001
            continue
        if not allow_older and newest < target_end:
            continue
        if need_start and oldest > need_start:
            continue
        score = (dir_day, count)
        if best is None or score > best[0]:
            best = (score, bars, f"{path.parent.name}/{path.name}")
    if best is None:
        return None, ""
    return best[1], best[2]



def tp_key(ts_code):
    base = ts_code.split(".")[0]
    return ("sh" if base[0] in "569" else "sz") + base


#: 断点续传的运行时状态（main 里装填；`--self-test` 里留空 ⇒ 一律走网络，行为可预测）：
#:   `idx` = `_replay_index()` 的产物；`end` = 目标最新交易日；`hits` = 命中记录；
#:   `dead` = 事实层里长期无数据/从无历史的死码（它们的缓存允许"旧"——见 replay_bars）。
_REPLAY = {"idx": {}, "end": "", "hits": 0, "why": Counter(), "dead": set()}
#: 源侧健康度（本轮）：挑战页/非挑战失败分主机计数 —— 收口时打直方图 + 落侧车。
_CHAL_HOST = Counter()
_CHAL_STATUS = Counter()


def host_of(url: str) -> str:
    """URL → 主机名（纯函数；`--self-test` 用它钉住"直方图按主机记账"这条）。"""
    return url.split("/")[2]


def host_pick(hosts=GWS, state=None, now=None, exclude=()) -> str | None:
    """**纯函数**（`--self-test` ⑪ 覆盖）：从健康主机里挑一台 → URL；全冷却 ⇒ None。

    挑法：**健康主机里成功数最少的那台**（= 轮转分摊），冷却中的**一次都不碰**。
    为什么要轮转：封禁按边缘主机各自记账（2026-11-04 实测 web 0/30、另两台 30/30）
    ⇒ 把流量摊到三台，每台的单位时间请求量降到 1/3，比"先把一台刷到被挡再换"活得更久。
    `exclude` = 本次调用里已经试过的主机（一轮之内不许原地重试同一台）。
    """
    st = _HOSTS if state is None else state
    now = time.time() if now is None else now
    best = None
    for u in hosts:
        h = host_of(u)
        if h in exclude:
            continue
        rec = st.get(h) or {}
        if float(rec.get("cool_until") or 0) > now:
            continue
        score = int(rec.get("ok") or 0)
        if best is None or score < best[0]:
            best = (score, u)
    return best[1] if best else None


def host_mark(host: str, *, ok: bool = False, cool_s: float = 0.0, now=None) -> None:
    """记账：成功 +1；被挑战页打中 ⇒ 冷却 `cool_s` 秒（调小 cool_until 由 host_pick 体现）。"""
    now = time.time() if now is None else now
    with _lock:
        rec = _HOSTS.setdefault(host, {"cool_until": 0.0, "ok": 0, "chal": 0})
        if ok:
            rec["ok"] = int(rec.get("ok") or 0) + 1
        if cool_s:
            rec["chal"] = int(rec.get("chal") or 0) + 1
            rec["cool_until"] = max(float(rec.get("cool_until") or 0), now + cool_s)


def fetch(ts_code, start, end, fq="bfq", count=800, retries=3, empty_ok=False):
    """腾讯 fqkline；fq ∈ {bfq, qfq}。返回 [[日, 开, 收, 高, 低, 量手], …]

    `empty_ok`：**空响应是否算"确实没有数据"**（A-02）。
      · False（缺省，近端窗口拉取）：空响应重试后仍空 ⇒ 抛 `EmptyResponse`（计数+告警+rc≠0）。
        依据：`fetch_bfq_recent/fetch_qfq_recent` 拉的是"**最近 N 根**"，一只在 `etf_basic`
        里的票只要有历史就一定非空（退市票也照样能取到它最后那批 K 线）⇒ 空 = 源侧异常。
      · True（`--since` 更早的**区间**补拉）：该区间可能确实没有数据 ⇒ 返回 `[]`（不算失败）。

    🆕 2026-11-04（DEF-20261103-02 ②）：**断点续传** —— 近端窗口（`start` 为空）先查原始层，
    有"最新 K 线 ≥ 目标日"的源原样字节就直接重放，**不发请求**（`--no-reuse-raw` 可关）。
    这直接对着"预算有限"这条源侧事实：一轮被挡不白费，下一轮从上次停下的地方接着走。

    🆕 2026-11-04（同一单）：**主机级冷却 + 故障切换** —— 挑战页现在只换"下一台健康主机"，
    并把被挡主机冷却 `HOST_COOLDOWN_S` 秒；三台全冷却才抛 `SourceChallenge` 熔断整轮。
    旧行为（"见到挑战页立刻抛、不换备路"）在实测下是**纯损失**：`web.ifzq.gtimg.cn` 被挡时
    `proxy.finance.qq.com` / `ifzq.gtimg.cn` 同时 30/30 全通 —— 不换路等于把能拿到的数据丢掉。
    """
    if (REUSE_RAW[0] and not DRY[0] and start == "" and _REPLAY["idx"]
            and _REPLAY["end"]):
        bars, src = replay_bars(_REPLAY["idx"], ts_code, fq, _REPLAY["end"],
                                allow_older=(ts_code in _REPLAY["dead"]))
        if bars:
            with _lock:
                _REPLAY["hits"] += 1
            return bars
        _REPLAY["why"]["raw_stale"] += 1
    # 空返回负缓存：当天已确认"源侧确实没有 K 线"的标的，直接当空返回（**不发请求**）
    if (REUSE_RAW[0] and not DRY[0] and start == ""
            and _EMPTY_HITS.get(f"{ts_code}|{fq}") == time.strftime("%Y-%m-%d")):
        with _lock:
            _REPLAY["why"]["empty_cached"] += 1
        raise EmptyResponse(f"负缓存：{time.strftime('%Y-%m-%d')} 已确认源侧无 {fq} K 线（未发请求）")
    key = tp_key(ts_code)
    last_err = ""
    was_empty = False
    chal_hosts = []
    for i in range(retries):
        _tried: set = set()
        for _attempt in range(len(GWS)):
            _gw = host_pick(exclude=_tried)
            if _gw is None:                              # 三台全在冷却期 ⇒ 本轮不必再等
                break
            _tried.add(host_of(_gw))
            try:
                throttle()
                r = sess().get(_gw, params={"param": f"{key},day,{start},{end},{count},{fq}"},
                               timeout=20)
                try:
                    js = r.json()                        # 非 JSON（WAF 挑战页 501）在这里抛
                except ValueError:
                    _t = (r.text or "").lstrip()
                    if r.status_code >= 400 or _t[:1] == "<":
                        _h = host_of(_gw)
                        with _lock:
                            _CHAL["n"] += 1
                            _CHAL_HOST[_h] += 1
                            _CHAL_STATUS[str(r.status_code)] += 1
                        host_mark(_h, cool_s=HOST_COOLDOWN_S)
                        if len(_CHAL_SAMPLE) < 3:
                            _CHAL_SAMPLE.append({"host": _h, "status": r.status_code,
                                                 "body": _t[:160],
                                                 "at": time.strftime("%H:%M:%S")})
                        chal_hosts.append(_h)
                        last_err = (f"源返回非 JSON（HTTP {r.status_code}，{_h}）"
                                    f"：{_t[:60]!r}")
                        continue                         # 换下一台健康主机（冷却期不碰同一台）
                    raise
                node = (js.get("data") or {}).get(key) or {}
                bars = node.get("day") or node.get(f"{fq}day") or []
                if not bars:
                    # 🔴 A-02：空返回**必须与"确实没有"分开** —— 重试（节点粘性）后仍空则入异常通道。
                    was_empty = True
                    last_err = f"空返回（HTTP {r.status_code}，{host_of(_gw)} 无 {fq} K 线）"
                    continue                             # 空返回也试备路（可能是节点粘性）
                was_empty = False
                host_mark(host_of(_gw), ok=True)
                _raw_land(ts_code, fq, start, end, count, r.content, bars, via=_gw)   # 原始层（A-02）
                return bars
            except SourceChallenge:
                raise
            except Exception as e:                                          # noqa: BLE001
                was_empty = False
                last_err = f"{type(e).__name__}: {e}（{host_of(_gw)}）"
        if host_pick() is None:                          # 三台全冷却 ⇒ 立即熔断（不再刷）
            break
        time.sleep(0.5 * (i + 1))
    if host_pick() is None:
        raise SourceChallenge(
            f"全部 {len(GWS)} 台源主机都在冷却期（挑战页封禁窗口）"
            f"（本轮被挡：{chal_hosts or '—'}；{last_err or '无其它错误'}）",
            host=",".join(chal_hosts) or "-", status=501,
            body_head=(_CHAL_SAMPLE[0]["body"] if _CHAL_SAMPLE else ""))
    if empty_ok:
        return []
    if was_empty:
        # 负缓存：当天不再为这只票重试（见 EMPTY_CACHE 注释）
        if not DRY[0]:
            with _lock:
                _EMPTY_HITS[f"{ts_code}|{fq}"] = time.strftime("%Y-%m-%d")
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


def write_source_health(rec: dict, *, path=None, hosts: dict | None = None) -> str:
    """把**本轮源侧读数**追加进侧车 `fact\\etf\\etf_source_health.json`（原子写，最多留 60 轮）。

    为什么要有它（DEF-20261104-01 ③ 的一半）：现在的判据全是"数据侧"的（E1b 新鲜度 / E6
    塌方），缺的是"**源侧**健康度"——按日成功率连续 2 天 < 90% 就该当天红，而不是等数据塌了
    才发现。判据本体在 `质检\\ETF质检.py`（**不在本次写域**），本函数只负责把每轮的
    请求数 / 成功率 / 挑战页次数 / 主机 / 状态码 / 断点续传回收数**如实落盘**。
    另存 `hosts` 段（各主机的冷却到期时刻与成功/被挑战累计）—— **跨轮**记住"哪台还能用"，
    免得每轮开头又去撞一台已知被挡的主机。
    ⚠️ **只报不判**：这里不产生任何红色，也不豁免任何东西。
    """
    p = pathlib.Path(path) if path else HEALTH
    runs, hst = [], {}
    if p.exists():
        try:
            _doc = json.loads(p.read_text(encoding="utf-8")) or {}
            runs = _doc.get("runs") or []
            hst = _doc.get("hosts") or {}
        except Exception:                                              # noqa: BLE001
            runs, hst = [], {}
    runs = (list(runs) + [rec])[-HEALTH_TAIL:]
    if hosts is not None:
        hst = dict(hosts)
    doc = {
        "schema": 1,
        "_说明": "ETF 日更**源侧**健康度（逐轮追加，最多 60 轮；hosts = 各主机冷却/成功账）。"
                 "只报不判：判据消费方 = 质检\\ETF质检.py（DEF-20261104-01 ③：连续 2 个交易日"
                 "成功率 <90% ⇒ 当天红）。由 落地\\ETF日更.py::write_source_health 原子写"
                 "（.tmp → os.replace）。",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "runs": runs,
        "hosts": hst,
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return str(p)


def write_empty_cache(hits: dict, *, path=None) -> str:
    """落**空返回负缓存**（当天有效）：`{"<code>|<fq>": "<确认日>"}`，只保留今天的键。

    用途见 `EMPTY_CACHE` 注释：180 只从无历史 + ~40 只长期停牌的空响应每轮要烧 1~3 次请求，
    而额度正是本单病根。**只当天有效** ⇒ 新上市/复牌的票次日一定重新检查（不会永久静音）。
    ⚠️ 只报不判：它不改变任何分类口径（这些票照旧进 `empty_never`/`empty_no_data` 两桶，
    不计失败、不参与部分成功闸门的分母）。
    """
    p = pathlib.Path(path) if path else EMPTY_CACHE
    today = time.strftime("%Y-%m-%d")
    doc = {
        "schema": 1,
        "_说明": "ETF 日更**空返回负缓存**（只当天有效）。落地\\ETF日更.py 写；次日自动失效。"
                 "用途 = 别拿已经确认「源侧确实没有 K 线」的标的反复烧请求额度（180 只从无历史"
                 " + 约 40 只长期停牌）。分类口径不变（仍进 empty_never / empty_no_data）。",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "hits": {k: v for k, v in (hits or {}).items() if str(v) == today},
    }
    p.parent.mkdir(parents=True, exist_ok=True)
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
    ap.add_argument("--end", default=None,
                    help="目标最新交易日（缺省=今天）。补历史时**必须钉住**：过零点后目标日会自动前移，"
                         "原始层里昨天的字节就全被判成不够新而重拉（2026-11-05 00:5x 实测踩到）")
    ap.add_argument("--codes", default=None, help="逗号分隔 ts_code；缺省=etf_basic 全量")
    ap.add_argument("--codes-file", default=None,
                    help="从文件读 ts_code（一行一个）；用于「只补某个子集」（与 --codes 互斥，本项优先）")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--pause", type=float, default=0.2, help="全局礼貌间隔（秒/请求）")
    ap.add_argument("--no-factor", action="store_true", help="跳过 qfq 事件检测（只更价量）")
    ap.add_argument("--factor-cadence", type=int, default=FACTOR_CADENCE,
                    help=f"qfq 事件巡检轮转周期（1=每轮全量；默认 {FACTOR_CADENCE} ⇒ 每 N 轮覆盖全池）")
    ap.add_argument("--count", type=int, default=0,
                    help="每请求的 K 线根数（0 = 按回看窗口自适应；旧行为是固定 260/200 根）")
    ap.add_argument("--no-reuse-raw", action="store_true",
                    help="关掉断点续传（不读原始层已有字节，一律发网络请求）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="判据自检（不联网、不写盘）")
    a = ap.parse_args()
    if a.self_test:
        return _self_test()
    DRY[0] = bool(a.dry_run)          # 🔴 原始层落盘也算写盘 ⇒ dry-run 必须一并关掉
    PAUSE[0] = a.pause
    REUSE_RAW[0] = not a.no_reuse_raw
    # 跨轮记住"哪台源主机还能用"（健康账在侧车 `etf_source_health.json` 的 hosts 段）。
    # 冷却期内该主机 **零请求** —— 免得每轮开头又去撞一台已知被挡的边缘机。
    try:
        if HEALTH.exists():
            _h = (json.loads(HEALTH.read_text(encoding="utf-8")) or {}).get("hosts") or {}
            for _k, _v in _h.items():
                if isinstance(_v, dict):
                    _HOSTS.setdefault(_k, {}).update(_v)
    except Exception as _e:                                # noqa: BLE001
        print(f"⚠️ 源主机健康账读取失败（按全部健康处理）：{type(_e).__name__}: {_e}",
              file=sys.stderr)
    # 空返回负缓存（当天有效）：只留今天的键，旧键丢弃
    try:
        if EMPTY_CACHE.exists() and REUSE_RAW[0] and not DRY[0]:
            _ec = json.loads(EMPTY_CACHE.read_text(encoding="utf-8")) or {}
            _today0 = time.strftime("%Y-%m-%d")
            _EMPTY_HITS.update({k: v for k, v in (_ec.get("hits") or {}).items()
                                if str(v) == _today0})
    except Exception as _e:                                # noqa: BLE001
        print(f"⚠️ 空返回负缓存读取失败（按无缓存处理）：{type(_e).__name__}: {_e}",
              file=sys.stderr)
    t0 = time.time()

    if not BASIC.exists():
        print(f"缺名录：{BASIC}", file=sys.stderr)
        return 2
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    if a.codes_file:
        _cf = pathlib.Path(a.codes_file)
        if not _cf.exists():
            print(f"缺标的清单：{_cf}", file=sys.stderr)
            return 2
        codes = [ln.strip() for ln in _cf.read_text(encoding="utf-8").splitlines() if ln.strip()]
    elif a.codes:
        codes = [c.strip() for c in a.codes.split(",") if c.strip()]
    else:
        codes = [r[0] for r in con.execute(
            f"SELECT ts_code FROM read_parquet('{BASIC.as_posix()}') ORDER BY 1").fetchall()]
    glob = (DAY / "*.parquet").as_posix()
    head = {r[0]: (str(r[1]), float(r[2])) for r in con.execute(f"""
        SELECT ts_code, max(trade_date) d, arg_max(adj_factor, trade_date) f
        FROM read_parquet('{glob}') GROUP BY 1""").fetchall()}
    # 🔴 `--end` 可钉住目标最新交易日：补历史时**必须钉**，否则过零点后 `end` 自动前移，
    #    原始层里昨天（或最近一个交易日）的源原样字节会因为"最新 K 线 < end"全部判成不够新
    #    而被重拉 —— 2026-11-05 00:5x 实测：1655 只本该 0 请求重放，结果变成全量重拉、
    #    跑到 650 只就被源侧挡住（39.3% < 90% 闸门，整轮没写盘）。
    end = a.end or time.strftime("%Y-%m-%d")
    start = a.since or (datetime.date.fromisoformat(end)
                        - datetime.timedelta(days=a.days)).isoformat()
    # ── 请求根数自适应（2026-11-04）：近端窗口只需要覆盖 [start, end] ──────────────
    #    旧行为不管窗口多长都拉 260(bfq)/200(qfq) 根 ⇒ 每次响应 ~18.7KB；日更真正要的
    #    只有最近 ~20 个交易日。字节数也是 WAF 的观测量，能省就省（--count 可显式覆盖）。
    try:
        _span = max(0, (datetime.date.fromisoformat(end)
                        - datetime.date.fromisoformat(start)).days)
    except ValueError:
        _span = 30
    n_bars = a.count or max(40, min(260, int(_span * 0.75) + 20))
    # 轮转巡检的"第几轮"：用日期序数 ⇒ 同一天重跑落在同一槽位（**可重入**，不会因为
    # 重跑一次就把某只票的槽位换掉、让另一只永远轮不到）。
    run_index = datetime.date.fromisoformat(end).toordinal()
    sched = [c for c in codes if factor_slot(c, a.factor_cadence, run_index)]
    n_req = len(codes) + (0 if a.no_factor else len(sched))
    _REPLAY["end"] = end
    _REPLAY["idx"] = {} if (DRY[0] or not REUSE_RAW[0]) else _replay_index(8)
    # 死码（长期无数据 / 从无历史）：它们的源侧最新一根 K 线本来就停在很多年前 ⇒ 断点续传
    # 允许复用"今天已取过"的旧响应，别拿"最新 K 线 ≥ 今天"去要求它们（那等于每轮白拉一遍）。
    empty_cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - NO_DATA_DAYS * 86400))
    _REPLAY["dead"] = {c for c in codes
                       if (str((head.get(c) or ("",))[0] or "") < empty_cutoff)}
    print(f"标的 {len(codes)} 只 | 窗口 {start} ~ {end} | 请求 {n_req} 次"
          f"（bfq {len(codes)} + qfq {0 if a.no_factor else len(sched)}，每人 {n_bars} 根）"
          f" | 并发 {a.workers} | 间隔 {a.pause}s | 预计 {n_req * a.pause / 60:.1f} 分钟 | 因子维护 "
          f"{'关' if a.no_factor else f'开（轮转 1/{a.factor_cadence}，本轮 {len(sched)} 只）'}"
          f" | 断点续传 {'开' if _REPLAY['idx'] else '关'}")

    # ── 拉取 ────────────────────────────────────────────────────────────────
    # 🔴 2026-11-04 改成**两阶段**（DEF-20261103-02）：先 bfq 全量（价量是事实层本体），
    #    再 qfq 轮转子集 + 大阶跃候选。旧版是 bfq/qfq 一起提交 ⇒ 撞上挑战页时一半预算
    #    白烧在 qfq 上，而 qfq 只服务于"事件检测"这一件事。
    pulled, qfq_map, fails, empties = {}, {}, [], []

    def _chk_health(rc: int, *, aborted: bool = False) -> None:
        """收口：把本轮读数追加进源侧健康度侧车（**只报不判**；失败不阻断日更）。"""
        if DRY[0]:
            return
        try:
            write_source_health({
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "window": [start, end], "bars": n_bars,
                "codes": len(codes), "planned_requests": n_req,
                "pulled": len(pulled), "qfq": len(qfq_map),
                "reused_from_raw": _REPLAY["hits"],
                "fail_codes": len({c for c, *_ in fails}),
                "empty_codes": len({c for c, *_ in empties}),
                "challenges": _CHAL["n"],
                "challenge_hosts": dict(_CHAL_HOST),
                "challenge_status": dict(_CHAL_STATUS),
                "challenge_samples": _CHAL_SAMPLE[:3],
                "fail_reasons": fail_buckets(fails)["reasons"],
                "hosts": {k: dict(v) for k, v in _HOSTS.items()},
                "aborted": aborted, "rc": rc,
                "seconds": round(time.time() - t0, 1),
            }, hosts={k: dict(v) for k, v in _HOSTS.items()})
            if _EMPTY_HITS:
                write_empty_cache(_EMPTY_HITS)
        except Exception as e:                                         # noqa: BLE001
            print(f"⚠️ 源侧健康度落盘失败（不影响数据写入）：{type(e).__name__}: {e}",
                  file=sys.stderr)

    def _drain(jobs, sink, tag) -> bool:
        """并发跑一批 fetch job、边收边判熔断；返回 **True = 本轮被熔断中止**。

        🔴 熔断只在**真的失败之后**才判（2026-11-04 修）：早先是在每收到一个结果时就判
        `host_pick() is None`，结果"本轮所有标的都能从原始层重放（零网络请求）"的轮次
        也会被中止 —— 那恰恰是最该成功写盘的一轮（断点续传把活干完了）。
        `EmptyResponse` 也**不触发**熔断判（它不是主机级故障，见 A-02 的三桶分类）。
        """
        aborted = False
        with ThreadPoolExecutor(a.workers) as ex:
            futs = {ex.submit(fn, c): c for c, fn in jobs}
            for f in as_completed(futs):
                code = futs[f]
                _host_fault = False
                try:
                    bars = f.result()
                except EmptyResponse as e:                 # 源返回 200 但没 K 线（A-02）⇒ 计异常
                    empties.append((code, tag, str(e)[:120]))
                    continue
                except SourceChallenge as e:               # 挑战页：带主机/状态，计入失败
                    fails.append((code, tag, str(e)[:120], e.host, e.status))
                    _host_fault = True
                    if len(_CHAL_SAMPLE) < 3:
                        _CHAL_SAMPLE.append({"host": e.host, "status": e.status,
                                             "body": e.body_head[:120]})
                except Exception as e:                                          # noqa: BLE001
                    fails.append((code, tag, str(e)[:120]))
                    _host_fault = True
                else:
                    if bars:                           # empty_ok 的区间拉取：确实没有数据
                        sink[code] = bars
                    continue
                # 熔断条件：① 挑战页累计到阈值；② **三台主机全在冷却期**（本轮已无路可走 ——
                # 这时再逐标的跑完只会把剩下几千只全记成同名失败，把日志和额度都糊掉）。
                if _host_fault and (_CHAL["n"] >= CHALLENGE_ABORT_N or host_pick() is None):
                    aborted = True
                    _ABORT_KIND[0] = ("challenges" if _CHAL["n"] >= CHALLENGE_ABORT_N
                                      else "all_cooling")
                    for _f in futs:
                        _f.cancel()
                    break

    # phase 0：**先重放、后联网**（2026-11-05 修）—— 断点续传是本地读盘，不该排进网络并发里。
    #   旧结构把重放塞在 fetch() 内部，一旦并发里先冒出一个主机故障，熔断就会把**还没开始**的
    #   future 全 cancel 掉 ⇒ "已有 1,800 份字节、只差 180 只"的轮次只算到 405 只（24.5%），
    #   明明能过的 90% 闸门被自己的调度打掉。改成先把原始层能给的都收进 sink，再对剩下的发请求。
    _todo = []
    if REUSE_RAW[0] and not DRY[0] and _REPLAY["idx"]:
        for c in codes:
            _bars, _src = replay_bars(_REPLAY["idx"], c, "bfq", _REPLAY["end"],
                                      allow_older=(c in _REPLAY["dead"]))
            if _bars:
                pulled[c] = _bars
                _REPLAY["hits"] += 1
            else:
                _todo.append(c)
    else:
        _todo = list(codes)
    if _REPLAY["hits"]:
        print(f"  ...断点续传：{_REPLAY['hits']} 只**直接从原始层重放（0 请求）**"
              f" ⇒ 本轮真正待取 {len(_todo)} 只")
    # phase 1：bfq（只对原始层没有"够新字节"的标的发请求；近端 n_bars 根）
    _ABORTED[0] = (_drain([(c, (lambda x: fetch_bfq_recent(x, n_bars))) for c in _todo],
                          pulled, "bfq") if _todo else False)
    # phase 2：qfq —— 只对"本轮轮转槽位内"或"bfq 窗口出现大阶跃（份额折算量级）"的标的发
    _cand = []
    if not a.no_factor and not _ABORTED[0]:
        _slot = set(sched)
        for c, bars in pulled.items():
            if c in _slot:
                _cand.append(c)
                continue
            _need, _mv = needs_factor_now(bars)
            if _need:
                _cand.append(c)
        if _cand:
            print(f"  ...qfq 阶段：轮转槽位 {len(_slot & set(pulled))} 只 + 大阶跃候选 "
                  f"{len(_cand) - len(_slot & set(pulled))} 只 ⇒ 共 {len(_cand)} 只")
        _ABORTED[0] = _drain([(c, (lambda x: fetch_qfq_recent(x, n_bars))) for c in _cand],
                             qfq_map, "qfq")
    n_fail_codes = len({c for c, *_ in fails})
    n_empty_codes = len({c for c, *_ in empties})
    if _ABORTED[0]:
        # 熔断后**不写盘**（半个池子的数据比没有更坏：会被当成"今天就这样"）
        _fb = fail_buckets(fails)
        _why = ("挑战页累计到阈值 %d 次" % CHALLENGE_ABORT_N
                if _ABORT_KIND[0] == "challenges"
                else "**三台源主机全在冷却期**（本轮一个新挑战页都没打出来，是上一轮留下的封禁窗口）")
        _lefts = sorted(float((_HOSTS.get(host_of(u)) or {}).get("cool_until") or 0) - time.time()
                        for u in GWS)
        _left_min = max(0.0, _lefts[0]) / 60 if _lefts else 0.0
        print(f"⛔ 本轮中止：{_why}。已取到 {len(pulled)} 只，失败 {n_fail_codes} 只 ⇒ **不写事实层**。"
              f"（断点续传已回收 {_REPLAY['hits']} 次响应；最早一台主机还需冷却 {_left_min:.0f} 分钟）"
              f"\n   失败标的代码：{_fb['codes'][:60]}{'…' if len(_fb['codes']) > 60 else ''}"
              f"\n   被挑战主机计数：{dict(_CHAL_HOST) or _fb['hosts']}"
              f"\n   HTTP 状态计数：{dict(_CHAL_STATUS) or _fb['status']}"
              f"\n   失败原因计数：{_fb['reasons']}"
              f"\n   挑战页原文样例：{_CHAL_SAMPLE[:2]}"
              f"\n   恢复办法：本脚本可重入（幂等覆盖）+ **已取到的字节都在原始层** ⇒ 直接重跑会"
              f"从断点续传，不会重复请求；仍被挡就等上面那个冷却时间过去再来。",
              file=sys.stderr)
        if a.json:                        # 自动化（分波驱动）要靠它读进度，中止路径也必须吐
            print(json.dumps({
                "step": "etf", "aborted": True, "abort_kind": _ABORT_KIND[0],
                "window": {"start": start, "end": end},
                "codes": len(codes), "pulled": len(pulled), "qfq": len(qfq_map),
                "reused_from_raw": _REPLAY["hits"],
                "challenges": _CHAL["n"], "challenge_hosts": dict(_CHAL_HOST),
                "challenge_status": dict(_CHAL_STATUS),
                "fail_codes": _fb["codes"][:200], "fail_reasons": _fb["reasons"],
                "cool_left_min": round(_left_min, 1),
                "seconds": round(time.time() - t0, 1), "ok": False,
            }, ensure_ascii=False))
        _chk_health(0, aborted=True)
        return 1
    # 🔴 空返回**必须分类**（A-02）：有近期行情却拉不到 = 真异常（计失败 ⇒ rc≠0）；
    # 长期无数据的死码单列，免得每天一批固定假红（见 classify_empty 的 docstring）。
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
        _chk_health(1)
        return 1
    if not a.no_factor:
        print(f"  ...拉取完成：bfq {len(pulled)} 只 / qfq {len(qfq_map)} 只 / 失败 {n_fail_codes} 只"
              f" / 空返回 {n_empty_codes} 只（真异常 {len(empty_real)} / 长期无数据 "
              f"{len(empty_dead)} / 从无历史 {len(empty_never)}） | 断点续传回收 "
              f"{_REPLAY['hits']} 次响应 / 挑战页 {_CHAL['n']} 次")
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
        _fb = fail_buckets(fails)
        print(f"⛔ 部分成功闸门：本轮取到数据 **{len(pulled)} / {_denom}** 只 = {_frac:.1%}，"
              f"低于下限 {MIN_SUCCESS_FRAC:.0%} ⇒ **整轮不写事实层**（半个池子比没有更坏："
              f"下游会把它当成「今天就这样」）。\n"
              f"   失败标的代码：{_fb['codes'][:60]}{'…' if len(_fb['codes']) > 60 else ''}\n"
              f"   失败原因计数：{_fb['reasons']} | 主机 {_fb['hosts']} | 状态 {_fb['status']}\n"
              f"   排查：① 源侧是否在封禁/限流（看上面失败明细与挑战页计数）；"
              f"② 过 1~2 小时用 `--workers 1 --pause 1.0` 小流量重试（**已取到的字节在原始层，"
              f"重跑不会重复请求**）；"
              f"③ 只想补个别标的用 `--codes A,B,C`（分母随之变成你选的那几只）。\n"
              f"   本条判据 = DEF-20261026-28（阈值 `MIN_SUCCESS_FRAC` 由 `--self-test` ⑥ 钉住，"
              f"**不许调低**）。", file=sys.stderr)
        _chk_health(1)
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
    #    `empty_dead`（退市/长期停牌）**不算失败**：每天一批固定 fake 红会把告警训成噪声。
    bad = bool(n_fail_codes or empty_real)
    _fb = fail_buckets(fails)
    _chk_health(1 if bad else 0)
    if a.json:
        print(json.dumps({
            "step": "etf", "window": {"start": start, "end": end}, "bars": n_bars,
            "codes": len(codes), "planned_requests": n_req,
            "pulled": len(pulled), "added": added, "replaced": replaced,
            "events": n_events, "events_in_window": n_events_win,
            "events_applied": n_need, "rows_fixed": fixes,
            "failed_symbols": n_fail_codes, "fails": fails[:20], "latest": str(latest),
            "fail_codes": _fb["codes"], "fail_hosts": _fb["hosts"],
            "fail_status": _fb["status"], "fail_reasons": _fb["reasons"],
            "challenges": _CHAL["n"], "challenge_hosts": dict(_CHAL_HOST),
            "challenge_status": dict(_CHAL_STATUS), "challenge_samples": _CHAL_SAMPLE[:3],
            "reused_from_raw": _REPLAY["hits"],
            "factor_cadence": a.factor_cadence,
            "qfq_scheduled": 0 if a.no_factor else len(sched),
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
      · 部分成功闸门改回"取到多少写多少" ⇒ ⑦/⑦a FAIL（DEF-20261026-28 ③）；
      · 因子轮转用内置 `hash()`（带 PYTHONHASHSEED 随机化）⇒ ⑧ FAIL（有的票永远轮不到）；
      · 断点续传丢掉"最新 K 线 ≥ 目标日"判据 ⇒ ⑨b FAIL（拿旧字节冒充今天）；
      · 失败归因只回计数不回标的代码 ⇒ ⑩ FAIL（DEF-20261103-02 ③ 的原现场）。
    """
    import gzip as _gz
    import shutil
    import tempfile
    ok = True
    _EMPTY_HITS.clear()          # 负缓存是跨用例状态（①会写它），先清干净再跑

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
        _EMPTY_HITS.clear()          # ① 刚把 510880.SH|bfq 写进负缓存；②要真取数，先清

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

    # ── ④ 源侧挑战页识别（2026-10-26 DEF-20261026-05；2026-11-04 改为「按主机冷却+换机」）──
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
    _save_hosts = {k: dict(v) for k, v in _HOSTS.items()}
    local_ok = True
    try:
        sess = lambda: _S501()                                    # noqa: E731
        _CHAL["n"] = 0
        _HOSTS.clear()
        try:
            fetch("510300.SH", "", "", fq="bfq", count=5, retries=3)
            local_ok = False
        except SourceChallenge as e:
            _c1 = _CHAL["n"]
        ck(f"④ 三台都是挑战页（501+HTML）⇒ SourceChallenge；每台各记 1 次（n={_CHAL['n']}）",
           local_ok and _c1 == len(GWS))
        ck(f"④c 被挡主机全部进冷却期（{sorted(host_of(u) for u in GWS)}）",
           all(float((_HOSTS.get(host_of(u)) or {}).get("cool_until") or 0) > time.time()
               for u in GWS))
        ck("④d 全冷却后 `host_pick()` 返回 None（不再往被挡主机发请求）",
           host_pick() is None)
        _HOSTS.clear()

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

        # ── ⑤ 主机故障切换（2026-11-04 实测口径：**按边缘主机各自记账**）──────────────
        #   现场：web.ifzq.gtimg.cn 0/30（每次 501）、ifzq.gtimg.cn 30/30、proxy.finance.qq.com
        #   30/30 同时成立 ⇒ "见到挑战页就不换路"是**纯损失**。新口径：
        #     ① 挑战页 ⇒ 该主机进冷却、**换下一台健康主机继续**；
        #     ② 普通网络错误（超时/重置）⇒ 也换下一台；
        #     ③ 三台全冷却 ⇒ 才抛 SourceChallenge（fail-closed 熔断整轮）。
        class _SBoom:
            def get(self, *a, **k):
                raise ConnectionError("模拟主域名连接重置")

        class _SGood:
            def get(self, *a, **k):
                return _Resp2()

        calls = {"n": 0}

        class _SFirstChal:
            """第一台回挑战页，第二台回正常 JSON —— 必须**换机成功**、不许整轮失败。"""

            def get(self, *a, **k):
                calls["n"] += 1
                if calls["n"] == 1:
                    return _R501()
                return _Resp2()

        _HOSTS.clear(); _CHAL["n"] = 0
        globals()["sess"] = lambda: _SFirstChal()
        try:
            bars5 = fetch("510880.SH", "", "", "bfq", 260, retries=1)
            ck(f"⑤ 首台挑战页 ⇒ **自动换健康主机并成功**（请求 {calls['n']} 次，"
               f"拿回 {len(bars5)} 根，冷却 1 台）",
               bool(bars5) and calls["n"] >= 2
               and sum(1 for v in _HOSTS.values()
                       if float(v.get("cool_until") or 0) > time.time()) == 1)
        except Exception as e:                                      # noqa: BLE001
            ck(f"⑤ 首台挑战页应换机成功，实得 {type(e).__name__}: {e}", False)
        _HOSTS.clear(); _CHAL["n"] = 0

        class _SFirstBoom:
            """第一次（主域名）抛网络错，第二次（备路）回正常 JSON。"""

            def get(self, *a, **k):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ConnectionError("模拟主域名连接重置")
                return _Resp2()

        calls["n"] = 0
        globals()["sess"] = lambda: _SFirstBoom()
        try:
            bars5 = fetch("510880.SH", "", "", "bfq", 260, retries=1)
            ck(f"⑤a 主域名网络错 ⇒ 自动走备路并成功（请求 {calls['n']} 次，拿回 {len(bars5)} 根）",
               bool(bars5) and calls["n"] >= 2)
        except Exception as e:                                      # noqa: BLE001
            ck(f"⑤a 主域名网络错应走备路成功，实得 {type(e).__name__}: {e}", False)
        _HOSTS.clear(); _CHAL["n"] = 0
        globals()["sess"] = lambda: _SBoom()
        try:
            fetch("510880.SH", "", "", "bfq", 260, retries=1)
            ck("⑤b 三台都网络错 ⇒ 抛错且错误文案带主机名", False)
        except SourceChallenge:
            ck("⑤b 三台都网络错 **不该**报成挑战页（挑战页是「被封」专用通道）", False)
        except Exception as e:                                      # noqa: BLE001
            msg = str(e)
            ck(f"⑤b 三台都网络错 ⇒ 抛错且点名主机（{msg[:60]}）",
               ("gtimg.cn" in msg or "qq.com" in msg) and _CHAL["n"] == 0)
        _HOSTS.clear(); _CHAL["n"] = 0
        globals()["sess"] = lambda: _SGood()                        # 备路复原，后面的用例照旧

        # ── ⑥ 三台都是挑战页 ⇒ 每台各记 1 次后熔断（且**不往同台重试**）──────────────
        _CHAL["n"] = 0
        _HOSTS.clear()
        globals()["sess"] = lambda: _S501()
        try:
            fetch("510300.SH", "", "", fq="bfq", count=5, retries=3)
            ck("⑥ 三台都挑战页 ⇒ 必须抛 SourceChallenge", False)
        except SourceChallenge as e:
            ck(f"⑥ 三台都挑战页 ⇒ SourceChallenge 且只记 {len(GWS)} 次（n={_CHAL['n']}；"
               f"{str(e)[:40]}）", "gtimg.cn" in str(e) and _CHAL["n"] == len(GWS))
        except Exception as e:                                      # noqa: BLE001
            ck(f"⑥ 三台都挑战页 ⇒ 应抛 SourceChallenge，实得 {type(e).__name__}: {e}", False)
    finally:
        sess, _CHAL["n"] = _save_sess, _save_n
        _HOSTS.clear(); _HOSTS.update(_save_hosts)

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

    # ── ⑧ 因子轮转（2026-11-04，DEF-20261103-02）──────────────────────────────
    #   负例化身：把 `factor_slot` 改回"每轮全量"（cadence 失效）⇒ ⑧/⑧b 仍绿，但把稳定哈希
    #   换成内置 `hash()` ⇒ ⑧ FAIL（PYTHONHASHSEED 随机化 ⇒ 有的票永远轮不到）。
    _cad = 5
    _codes8 = ["510300.SH", "159915.SZ", "588200.SH", "159001.SZ"]
    _per = {c: sum(1 for r in range(_cad) if factor_slot(c, _cad, r)) for c in _codes8}
    ck(f"⑧ 轮转 1/{_cad}：每只票在 {_cad} 轮里**恰好**轮到 1 次 {_per}",
       set(_per.values()) == {1})
    ck("⑧b cadence=1 ⇒ 每轮全量（等价旧行为）",
       all(factor_slot(c, 1, r) for c in _codes8 for r in range(3)))
    ck("⑧c 同一 (码,轮) 判定**稳定**（可重入：重跑不会把槽位换给别的票）",
       factor_slot("510300.SH", 5, 738000) == factor_slot("510300.SH", 5, 738000))
    _need, _mv = needs_factor_now([["d1", 1, 1.0, 1, 1, 1], ["d2", 1, 1.012, 1, 1, 1]])
    ck(f"⑧d 日常波动 {_mv:.2%} 不触发候选 qfq", not _need)
    _need, _mv = needs_factor_now([["d1", 1, 1.0, 1, 1, 1], ["d2", 1, 0.381, 1, 1, 1]])
    ck(f"⑧e 份额折算量级 {_mv:.1%}（实测 588200 形态）⇒ 当场补 qfq", _need)

    # ── ⑨ 断点续传：原始层有"够新"的源原样字节 ⇒ **不发网络请求** ─────────────────
    #   负例化身：把"最新 K 线 ≥ target_end"这条判据删掉 ⇒ ⑨b FAIL（会拿旧字节冒充今天）。
    tmp2 = pathlib.Path(tempfile.mkdtemp(prefix="etfreplay_"))
    try:
        day_dir = tmp2 / "etf" / "2026-11-04"
        day_dir.mkdir(parents=True)
        body = json.dumps({"data": {"sh510880": {"day": [["2026-11-03", 1, 1, 1, 1, 1],
                                                         ["2026-11-04", 1, 1.1, 1, 1, 1]]}}})
        (day_dir / "510880.SH.day.bfq.____40.gz").write_bytes(
            gzip.compress(body.encode("utf-8")))
        _save_root2 = globals()["RAW_ROOT"]
        globals()["RAW_ROOT"] = tmp2
        try:
            _idx = _replay_index(8)
            _bars, _src = replay_bars(_idx, "510880.SH", "bfq", "2026-11-04")
            ck(f"⑨ 够新的原始层字节被重放（{_src}，{len(_bars or [])} 根）",
               bool(_bars) and len(_bars) == 2)
            _stale, _ = replay_bars(_idx, "510880.SH", "bfq", "2026-11-05")
            ck("⑨b 目标日比原始层最新 K 线还新 ⇒ **不许重放**（否则把今天的数据吃掉）",
               _stale is None)
            _gap, _ = replay_bars(_idx, "510880.SH", "bfq", "2026-11-04",
                                  need_start="2026-01-01")
            ck("⑨c 更早区间补拉：字节没覆盖到区间起点 ⇒ 不许重放", _gap is None)

            class _SBoom2:                      # 一请求就炸：证明命中时不发网络请求
                def get(self, *a, **k):
                    raise AssertionError("断点续传命中的标的不许再发网络请求")

            _sess_save = globals()["sess"]
            _replay_save = dict(_REPLAY)
            globals()["sess"] = lambda: _SBoom2()
            _REPLAY.update({"idx": _idx, "end": "2026-11-04", "hits": 0})
            try:
                _b = fetch("510880.SH", "", "", "bfq", 40, retries=1)
                ck(f"⑨d fetch 命中原始层 ⇒ 0 次网络请求（hits={_REPLAY['hits']}）",
                   len(_b) == 2 and _REPLAY["hits"] == 1)
            finally:
                _REPLAY.clear()
                _REPLAY.update(_replay_save)
                globals()["sess"] = _sess_save
        finally:
            globals()["RAW_ROOT"] = _save_root2
    finally:
        shutil.rmtree(tmp2, ignore_errors=True)

    # ⑨e 空返回负缓存：当天确认过"源侧确实没有 K 线"⇒ **0 请求**
    class _SBoom3:
        def get(self, *a, **k):
            raise AssertionError("负缓存命中的标的不许发网络请求")

    _sess_save2 = globals()["sess"]
    globals()["sess"] = lambda: _SBoom3()
    _EMPTY_HITS[f"510880.SH|bfq"] = time.strftime("%Y-%m-%d")
    try:
        try:
            fetch("510880.SH", "", "", "bfq", 40, retries=1)
            ck("⑨e 负缓存命中应抛 EmptyResponse", False)
        except EmptyResponse:
            ck("⑨e 空返回负缓存命中 ⇒ EmptyResponse 且 **0 请求**（当天不重复烧额度）", True)
        except Exception as e:                                     # noqa: BLE001
            ck(f"⑨e 负缓存命中应抛 EmptyResponse，实得 {type(e).__name__}: {e}", False)
        # 反例：负缓存**只当天有效** —— 昨天的键不许命中
        _EMPTY_HITS[f"510881.SH|bfq"] = "1999-01-01"
        _hit = False
        try:
            fetch("510881.SH", "", "", "bfq", 40, retries=1)
        except EmptyResponse:
            _hit = True
        except Exception:                                          # noqa: BLE001
            _hit = False
        ck("⑨f 负缓存**只当天有效**（昨天的键不命中 ⇒ 新上市/复牌的票次日会重新检查）", not _hit)
    finally:
        globals()["sess"] = _sess_save2
        _EMPTY_HITS.clear()

    # ── ⑩ 失败归因（DEF-20261103-02 ③："哪 9 只 / 哪个主机 / 什么状态"必须点出来）────
    _fb = fail_buckets([
        ("510300.SH", "bfq", "源返回非 JSON（HTTP 501，web.ifzq.gtimg.cn）：'<html>'",
         "web.ifzq.gtimg.cn", 501),
        ("159915.SZ", "qfq", "Timeout: read timed out（proxy.finance.qq.com）")])
    ck(f"⑩ 失败代码全量点出 {_fb['codes']} / 主机 {_fb['hosts']} / 状态 {_fb['status']}",
       _fb["codes"] == ["159915.SZ", "510300.SH"]
       and _fb["hosts"].get("web.ifzq.gtimg.cn") == 1
       and _fb["hosts"].get("proxy.finance.qq.com") == 1
       and _fb["status"].get("501") == 1)
    ck("⑩b 3 元组（主路径）也不丢代码与原因桶",
       fail_buckets([("A", "bfq", "RuntimeError: x")])["codes"] == ["A"])

    # ── ⑪ 主机轮转 / 冷却（2026-11-04；推翻"挑战页不换路"那条旧推论）─────────────
    #   负例化身：把 `host_pick` 的冷却判断删掉 ⇒ ⑪b FAIL（又去撞已知被挡的主机）；
    #   把"成功数最少优先"改成"永远取第一台" ⇒ ⑪ FAIL（三台不均摊，一台被刷死）。
    _now = 1_000_000.0
    _st0 = {host_of(u): {"cool_until": 0.0, "ok": 0, "chal": 0} for u in GWS}
    _picks = []
    for _ in range(len(GWS) * 2):
        _u = host_pick(state=_st0, now=_now)
        _picks.append(host_of(_u))
        _st0[host_of(_u)]["ok"] += 1
    ck(f"⑪ 轮转：三台被**均匀**使用 {dict(Counter(_picks))}",
       set(Counter(_picks).values()) == {2})
    _st1 = {host_of(u): {"cool_until": 0.0, "ok": 0, "chal": 0} for u in GWS}
    _st1[host_of(GWS[0])]["cool_until"] = _now + 60
    ck("⑪b 冷却中的主机**一次都不被选中**（冷却期零请求）",
       all(host_of(host_pick(state=_st1, now=_now)) != host_of(GWS[0]) for _ in range(5)))
    _st2 = {host_of(u): {"cool_until": _now + 60, "ok": 0, "chal": 1} for u in GWS}
    ck("⑪c 三台全冷却 ⇒ None（熔断信号，而不是继续刷）",
       host_pick(state=_st2, now=_now) is None)
    ck("⑪d 一轮内不原地重试同一台（exclude 生效）",
       host_of(host_pick(state={}, now=_now, exclude={host_of(GWS[0])})) != host_of(GWS[0]))
    ck(f"⑪e 挑战页熔断阈值没被放宽（CHALLENGE_ABORT_N={CHALLENGE_ABORT_N} ≥ 12）",
       CHALLENGE_ABORT_N >= 12)

    print("自检：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_LOG.run(main))
