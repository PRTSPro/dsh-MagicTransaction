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
from 路径 import RAW_ROOT, FACT_ROOT, ROOT  # noqa: E402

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
#: 🆕 **2026-11-08 指数退避（B1）**：同一台主机**接二连三**被打中时，固定 1800s 是不够的 ——
#: 实测（`fact\etf\etf_source_health.json` 的 challenge_samples，2026-11-07 凌晨）：
#: `ifzq.gtimg.cn` 在 **01:04:18 → 01:45:18 → 03:47:30** 三次被打中，间隔恰好是"
#: 30 分钟冷却刚过期就再去撞一次"。每次撞都白烧 1~3 次请求 + 把整轮往熔断推一步。
#: ⇒ 冷却期按该主机**近期**被挡次数翻倍：1800 → 3600 → 7200 → 14400，封顶 6h；
#:   6 小时没再被打中（`reset_gap`）⇒ 视作首次、退回 1800s。
HOST_COOLDOWN_MAX_S = 6 * 3600
HOST_RESET_GAP_S = 6 * 3600
#: 🆕 **2026-11-08 请求节奏（B1）**：`throttle()` 的全局间隔缺省值与并发缺省值。
#:   · `PAUSE_DEFAULT` 0.2 → 0.3：全局上限 5.0 req/s → **3.33 req/s**，压在实测安全速率
#:     **3.42 req/s** 之下（2026-11-04 21:14 实测 78 次请求、最高 3.42 req/s、零挑战页；
#:     见 `工作区\ETF源修复_20261104\诊断_源侧配额与请求账.md`）。
#:     代价（实测账）：全池 3,262 个计划请求 **全打网络** 时 3,262×0.3 = 979s，仍在 ⑥c 的
#:     1200s 步超时内；而断点续传把绝大多数请求变成读原始层（11-07 03:49 实测 3,262 计划
#:     里 2,565 是重放），真实耗时远低于此。
#:   · `WORKERS_DEFAULT` 8 → 4：`throttle()` 只限**速率**、不限**在飞并发**；8 路时同一秒
#:     最多 8 个请求在飞，而挑战页常成"同一秒 3 次"的簇（11-07 03:47:30 ×3）⇒ 并发减半让
#:     单台主机的瞬时形态更接近人手动浏览。
PAUSE_DEFAULT = 0.3
WORKERS_DEFAULT = 4
#: 🆕 **2026-11-08 挑战页后的「全局软化窗口」（B1 里"跨主机"那一半）**：
#: 三台是**同一个后端的边缘机**，11-06 17:32~17:33 实测 9 次挑战页在 1 分钟内把三台逐个打中
#: （`{'ifzq': 3, 'web': 3, 'proxy': 3}`）⇒ 一次 501 不只是"这台坏了"，而是"本机 IP 正在被
#: 加严"。所以**任何一台**被打中 ⇒ 接下来 `SOFT_SLOW_N` 个请求全体降速 `SOFT_SLOW_MULT` 倍。
#: 有界：每次挑战最多多花 `SOFT_SLOW_N × PAUSE_DEFAULT`(=15s)，12 次熔断前最多 ~180s。
SOFT_SLOW_N = 50
SOFT_SLOW_MULT = 2.0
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
#: 🆕 **2026-11-08 尾部（未确认）阶跃门槛** —— 见 `detect_events` 里"尾部阶跃"那段。
#: 取值比 `EV_TH`(0.5%) 高一个量级（15%）的理由：窗口检测能拿"阶跃前后各 3 根的中位数"证伪
#: 单根毛刺，尾部只有 1 根、没有事后 bar 可核 ⇒ 门槛必须自己扛住噪声；而份额折算/拆分
#: 是 15% 量级以上的跳变（实测 512220 1:3 = 200%、588200 1:3 = 200%、513100 1:5 = 400%），
#: 所以这条更高的门槛**不会漏掉**折算式事件，只挡"尾部单根小毛刺"。
EV_TAIL_MIN = 0.15
#: 空返回分类用：事实层最后行情早于 (今天 − N 自然日) 的码算"长期无数据"（退市/停牌），
#: 单列 `no_data` 不计失败。取 30 天与 `--days` 的缺省回看窗口同量级（源侧停牌超过一个
#: 月还拉不到，就不是"今天刚好没有行情"了）。
NO_DATA_DAYS = 30
#: 🕒 收盘 + 数据落定余量。两处消费它，口径必须一致（2026-11-06 引入）：
#:   · `default_end()`：≥ 此刻 ⇒ 目标日取今天，否则回退到上一个交易日；
#:   · `replay_bars()` 的**终值判据**：某日 D 的原始层字节，只有落在 D 的此刻**之后**
#:     才算"D 的终值" —— 盘中落的分时快照（close/vol 都是半截）**不许**被当成终值重放。
ETF_CLOSE_HHMM = (15, 30)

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
PAUSE = [PAUSE_DEFAULT]
#: 软化窗口剩余请求数（>0 ⇒ 间隔 ×`SOFT_SLOW_MULT`）；纯状态，判定走 `pace_now()`
_SOFT = {"n": 0}
_tls = threading.local()


def sess():
    if not hasattr(_tls, "s"):
        s = requests.Session()
        s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        _tls.s = s
    return _tls.s


def pace_now(base=None, soft=None) -> float:
    """**纯函数**（`--self-test` ⑮d 覆盖）：当前生效的**请求间隔**（秒）。

    = `base × (SOFT_SLOW_MULT if 软化窗口未过 else 1)`。`base`/`soft` 只为自检注入。
    为什么要把它单独提出来：`throttle()` 里那句乘 2 是"跨主机背压"的唯一落点，
    藏在闭包里就又是一个"算得对但没人测"的地方（DEF-20261026-28 的老毛病）。
    """
    b = PAUSE[0] if base is None else float(base)
    n = _SOFT["n"] if soft is None else int(soft)
    return b * (SOFT_SLOW_MULT if n > 0 else 1.0)


def throttle():
    with _lock:
        _p = pace_now()
        if _SOFT["n"] > 0:
            _SOFT["n"] -= 1
        wait = _p - (time.time() - _last[0])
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
#:   🆕 **2026-11-11 老板批 A 改口径：闸门锚点从「本轮」移到「当日」** ——
#:     原口径（本轮取到 / 分母 < 90% ⇒ 整轮不写）在"源侧单日 ~1e3 次预算"下**永远红**：
#:     全池 2,695 只 bfq 要 2,695 次请求，一轮打不完 ⇒ 每天 rc=1、事实层天天缺日
#:     （DEF-20261106-01 现场）。新口径 = 分子换成 **当日累计**（本轮取到 ∪ 事实层该日已有）：
#:       · 单轮不足**不再单独判红**（否则结构性做不完的池子永远绿不了）；
#:       · **当日累计**仍 < 90% ⇒ 本轮 rc=1（供机械 15:15 重试/次晨 b1 累计）+ 数据照写；
#:       · 可见性没有被放宽 —— 抓到"某日只有 3 只"的是 ETF质检 **E6**（逐日只数 vs 峰值），
#:         它按**日**判，与本闸门同锚点（自检 ⑦/⑦b 双向钉住）。
#:     分母 = **本该能取到**的标的数（`gate_denom()`：见其 docstring）—— 扣的是
#:     **事实层历史**上的死码/从无历史码，不是"本轮空返回的那批"。源侧"确实没有"
#:     不是失败（否则退市票多的日子会假拦）；但**停牌/无成交**（批次通道明说没有成交）
#:     也不产 bar、不进空返回三桶（`batch_empties()`），否则会变成 `empty_real` 假红。
#:   ⚠️ 90% 这条**不许**为了让某次补数变绿而调低 —— `--self-test` ⑦f 把它钉在 ≥0.9。
MIN_SUCCESS_FRAC = 0.9


def daily_cumulative_gate(pulled_codes, have_codes, denom: int, *,
                          min_frac: float = MIN_SUCCESS_FRAC) -> tuple[bool, float, int]:
    """**纯函数**（`--self-test` ⑦ 覆盖）：**当日累计**覆盖率闸门 → `(blocked, frac, cum)`。

    `pulled_codes` = 本轮取到、且**目标日 `end` 有 bar**的标的码集合；
    `have_codes`   = 事实层该日**已有行**的标的码集合（跨轮/次晨的"历史"半边）；
    `denom`        = 应能取到的标的数（调用方已扣掉 empty_dead / empty_never）。

    口径 = `cum = |pulled ∪ have|`（**并集**：同一只票本轮又取到、库里也有，只算一次），
    `frac = cum / denom`，`cum < min_frac*denom ⇒ blocked`。
    `denom <= 0` ⇒ 无从判定 ⇒ **不判红**（名录/事实层本身有问题，由别的判据报，别在这里造假红）。
    显式小样本（`--codes A,B,C`）天然安全：分母就是选中的那几只。
    """
    cum = len(set(pulled_codes) | set(have_codes))
    if denom <= 0:
        return False, 1.0, cum
    frac = cum / float(denom)
    return (cum < min_frac * denom), frac, cum


def gate_snapshot(pulled, codes, have_codes, denom, end) -> dict:
    """**纯函数**（`--self-test` ⑳i 覆盖）：当日累计闸门的**读数快照**。

    正常收口 / 熔断收口 / 零产出收口**共用这一份口径**，三个分支写进侧车的
    `denom`/`have_today`/`cum`/`cum_frac`/`gate_blocked` 必须同义 —— 否则
    `ETF质检` E8（"连续 2 个交易日成功率 <90% ⇒ 红"）各读各的，等于各判各的。

    返回 `{"denom","have_today","cum","frac","blocked","today"}`，其中
    `today` = 本轮取到**目标日 `end` 那一天** bar 的只数（跨日 bar 不算，见 `parse_batch` 日期闸）。

    🔴 2026-11-19 补的真洞（DEF-20261104-01 ③）：旧版**熔断轮不写这份读数**
    （`_gate` 保持默认 `denom=0 / cum_frac=1.0`）⇒ E8 把熔断轮判成"不可判定"
    ⇒ **连续两天 tx 熔断也判不出低成功率** —— 源侧健康度闸门对它本该抓的失效模式恰好失明。
    这里只**补可见性**：熔断仍然 rc=1、不写事实层（`_chk_health(1, aborted=True)`），
    一个字节都没多写、也没有任何阈值被放宽。

    负例化身：删掉熔断收口前的 `_gate.update(gate_snapshot(...))` ⇒ 侧车又回
    `denom=0 / cum_frac=1.0` ⇒ ⑳i/⑳j FAIL（E8 重新失明）。
    """
    today = {c for c, bars in (pulled or {}).items()
             if any(b and b[0] == end for b in (bars or ()))}
    have = set(have_codes or ())
    blocked, frac, cum = daily_cumulative_gate(today, have, int(denom or 0))
    return {"denom": int(denom or 0), "have_today": len(have), "cum": cum,
            "frac": round(float(frac), 4), "blocked": bool(blocked), "today": len(today)}


def gate_denom(codes, head, cutoff: str) -> int:
    """**纯函数**（`--self-test` ⑲ 覆盖）：当日累计闸门的**分母** = 「本该能取到」的标的数。

    口径 = `len(codes)` − 死码（事实层最后一行 < `cutoff`，退市/长期停牌）− 从无历史
    （名录有、事实层一行都没有）。两侧都**只按事实层历史判**，与"本轮取到了几只"无关。

    🔴 2026-11-14 修（85.9% 假红的主因之一）：旧实现扣的是"**本轮被请求且空返回**
    的 dead/never"（`empty_dead`/`empty_never`）⇒ 经原始层重放拿到**旧字节**的长期
    无数据码根本不进 `empties`、却留在分母里 ⇒ 分母虚高（实测 2026-11-13：2,263 vs
    `--dry-run` 的 1,979，虚 284）。分子（当日累计）一只没多，换的只是"本该能取到的那批"。

    `head` 取不到（空/None ⇒ 事实层读不出来）⇒ **一个都不扣**（分母 = 全池 ⇒ 只会更严，
    fail-closed：读不到历史就不许用历史来缩小分母）。

    负例化身：改回 `len(codes) - len(empty_dead) - len(empty_never)` 的用法 ⇒ ⑲ FAIL
    （死码集合来自"本轮请求结果"而非事实层 ⇒ 不同轮次分母不同、重放轮必然虚高）。
    """
    codes = list(codes or ())
    if not head:
        return len(codes)
    n = 0
    for c in codes:
        v = head.get(c)
        last = str((v[0] if v else "") or "")
        if last and last >= cutoff:
            n += 1
    return n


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


def reconcile_fails(fails, *, pulled_codes, halted_codes) -> tuple[list, list]:
    """**纯函数**（`--self-test` ㉑a~㉑d 覆盖）：把「已被解释」的尾码从失败清单里回收。

    🔴 **2026-11-20（老板批：只改归类、不改门槛）**：现场是熔断那一刻**正在飞的那 1 只**
    （tx 三台主机全冷却 ⇒ 501）记进 `fails`，随后同轮的批次兜底把它补到了 bar、或源侧
    明说当日无成交（`halted_codes`）—— 但 `fails` 是"候选写日志"，没人按最终态回收它，
    于是 `n_fail_codes` 恒 ≥1 ⇒ `bad=True` ⇒ 6c 连续几轮 rc=1，而事实层其实已满覆盖
    （2026-11-19 现场：`cum=1934/1980=97.68%`、`empty_real=0`、`gate_blocked=False`，
    唯一红项就是 1 只 stale fail；159519.SZ / 165516.SZ 的当日 bar 已在事实层）。

    回收理由只有两条，都必须是**本轮拿到的源侧事实**：
      · `fetched` —— 该码在本轮 `pulled` 里（确实取到了 bar：tx 补到 / 批次兜底补到 / 东财补到）；
      · `halted`  —— 该码在 `halted_codes` 里（**源侧应答**明说停牌/无成交，不产 bar）。
    **既没取到也没判停牌 ⇒ 原样保留**（真失败照旧让 rc=1、照旧进 `fail_buckets` 明细）：
    这一条是本函数不许放宽的边界，负例化身就是把这行删掉 ⇒ ㉑c 变红。

    参数用关键字形式，避免把 `pulled`（dict）与 `halted`（set）误塞成位置参数；
    `fails` 每项形如 `(code, kind, msg)` 或 `(code, kind, msg, host, status)`（同 `fail_buckets`）。
    返回 `(remaining, recycled)`：`recycled` 形如 `[{"code": …, "reason": "fetched"|"halted"}]`
    （同码多次失败只记一条，顺序 = 首次命中顺序），直接进 JSON 的 `fails_recycled`。

    ⚠️ 它**不改变**覆盖率门槛（`MIN_SUCCESS_FRAC`）、`empty_real`、`_gate["blocked"]`、
    停牌口径、日期闸与熔断阈值 —— 只回答"这只票还算不算失败"。
    """
    _pulled = set(pulled_codes or ())
    _halted = set(halted_codes or ())
    remaining: list = []
    recycled: list = []
    _seen: set = set()
    for it in (fails or []):
        code = it[0] if len(it) > 0 else "?"
        reason = ("fetched" if code in _pulled
                  else "halted" if code in _halted else "")
        if not reason:
            remaining.append(it)          # ← 真失败：不许吞（㉑c 钉住这一行）
            continue
        if code not in _seen:
            _seen.add(code)
            recycled.append({"code": code, "reason": reason})
    return remaining, recycled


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


def _close_epoch(day: str) -> float:
    """某交易日「收盘数据落定」的本地 epoch（消费 `ETF_CLOSE_HHMM`）。纯函数。"""
    try:
        d = datetime.date.fromisoformat(day)
    except (ValueError, TypeError):
        return 0.0
    return time.mktime(datetime.datetime.combine(d, datetime.time(*ETF_CLOSE_HHMM)).timetuple())


def replay_bars(idx: dict, ts_code: str, fq: str, target_end: str, need_start: str = "",
                allow_older: bool = False, fresh_h: float = 24.0):
    r"""**纯函数**（`--self-test` ⑨/⑬ 覆盖）：从原始层找一份**够新**的响应重放 → `(bars, 来源)`。

    复用判据（四条都要满足，任一不满足就老实发网络请求）：
      ① 响应里**最新一根 K 线日 ≥ `target_end`** —— 否则那份字节是旧的，重放等于把今天的数据吃掉；
      ② `need_start` 非空时还要求**最早一根 ≤ `need_start`**（更早区间的补拉必须真覆盖到区间起点）；
      ③ 同一 `(code, fq)` 多份候选时取**最新目录日 + 根数最多**的那份；
      ④ 🆕 **终值判据（2026-11-06）**：若最新一根就是 `target_end`，那份字节必须在
         `target_end` 的 **`ETF_CLOSE_HHMM`（15:30）之后**落盘，否则它只是**盘中分时快照**
         （close/vol 都是半截）⇒ **不许**当该日的终值。

    `allow_older=True`（**只给事实层里长期无数据/从无历史的死码用**）：这类标的的源侧最新一根
    K 线本来就停在很多年前，拿"最新 K 线 ≥ 今天"去要求它等于每轮都重拉一遍（白烧额度）。
    此时放宽为"**最近 `fresh_h` 小时内从源拿过**即可复用"，即"今天已经确认过它没新数据"。

    🔴 ④ 的现场（2026-11-06 实测，不是假想）：盘中手工补数 `--end 2026-11-05` 时，
    响应里最新一根是**当天盘中的半截 11-06**，`raw_day()` 按"响应最新交易日"把它放进
    `raw\etf\2026-11-06\`；次日 `end=2026-11-06` 的重放会认它"够新"⇒ **半截 bar 从此
    固化进事实层、而且再也不真取**（重放永远命中）。有了 ④ 这批字节被自动忽略、等收盘后
    真取一次即可覆盖 —— 不需要删任何数据（删数据不在本模式的授权内）。
    """
    cands = idx.get((ts_code, fq)) or []
    best = None
    _now = time.time()
    _final_after = _close_epoch(target_end)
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
        # ④ 终值判据：目标日那根必须是**收盘后**落的（盘中落的分时快照不许当终值）
        if newest == target_end and (not mt or mt < _final_after):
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


def cool_next(rec: dict, now: float, base: float = HOST_COOLDOWN_S,
              cap: float = HOST_COOLDOWN_MAX_S, reset_gap: float = HOST_RESET_GAP_S):
    """**纯函数**（`--self-test` ⑮c 覆盖）：本次被挑战页打中 ⇒ `(冷却秒数, 新退避档位)`。

    口径：`base × 2^(档位-1)`，封顶 `cap`；上次被挡距今 > `reset_gap` ⇒ 视作首次（退回 base）。
    为什么要指数退避（实测，不是假想）：`etf_source_health.json` 的 `challenge_samples`
    显示 `ifzq.gtimg.cn` 在 2026-11-07 的 **01:04:18 / 01:45:18 / 03:47:30** 三次被打中 ——
    间隔 = 1800s 冷却**刚过期就再撞一次**。固定 1800s 等于"每半小时白烧一批请求"。
    ⚠️ 退避只改**等多久再来**，不改熔断阈值、不改 `MIN_SUCCESS_FRAC`（都不许动）。
    """
    last = float(rec.get("last_chal") or 0)
    esc = int(rec.get("esc") or 0)
    if last <= 0 or (now - last) > reset_gap:
        esc = 0
    esc = min(esc + 1, 16)                     # 16 档足够（base×2^15 远大于 cap）
    return float(min(base * (2 ** (esc - 1)), cap)), esc


def host_mark(host: str, *, ok: bool = False, cool_s: float = 0.0, now=None) -> None:
    """记账：成功 +1；被挑战页打中 ⇒ 冷却 `cool_s` 秒（**按档位翻倍**，见 `cool_next`）。"""
    now = time.time() if now is None else now
    with _lock:
        rec = _HOSTS.setdefault(host, {"cool_until": 0.0, "ok": 0, "chal": 0})
        if ok:
            rec["ok"] = int(rec.get("ok") or 0) + 1
        if cool_s:
            rec["chal"] = int(rec.get("chal") or 0) + 1
            _cool, _esc = cool_next(rec, now, base=float(cool_s))
            rec["esc"] = _esc
            rec["last_chal"] = now
            rec["cool_until"] = max(float(rec.get("cool_until") or 0), now + _cool)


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
                            # 跨主机背压（2026-11-08）：任何一台被挡 ⇒ 全体降速 N 个请求
                            _SOFT["n"] = max(int(_SOFT["n"]), SOFT_SLOW_N)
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


def detect_events(bfq, qfq, th=EV_TH, win=EV_WIN, tail_min=EV_TAIL_MIN):
    """比例阶跃检测 → [(date, ratio)]；ratio = 事件后水平 / 事件前水平。

    🔴 **2026-11-08 补「尾部阶跃」（512220.SH 1:3 份额拆分闭环，DEF-20261108-01）**：
      `scan()` 的 step-fit 要求事件**前后各 `win` 根 bar 都在窗口内**（`hi - win + 1`），
      而源侧最新一根就是事件日时，事件后一根都没有 ⇒ **结构性检不出**（原 docstring 的
      「当日事件最快次日检出」）。份额折算/拆分恰好就是"除权日 = 最新一根"的形态：
      `512220.SH` 2026-11-06 除权（1:3），当日未检出 ⇒ `adj_factor` 停在 1.0 ⇒
      `close_adj` 留下 **−68.3% 假跳空**；而"次日自愈"要靠**下一轮 ⑥c 成功**才成立
      （11-04/05/06 连续三轮 rc=1 的现场说明这条不能当保证）⇒ 判据 E7 会在下一交易日判红。
      这里补一条**未确认尾部判据**：`r[-1] / median(前 win 根)` 突变 > `tail_min` ⇒ 记事件日
      在最后一根。门槛 `EV_TAIL_MIN=15%` 远高于窗口口径 0.5%（理由见常量注释）。
      ⚠️ 这条只**加覆盖**、不放宽任何东西：把 `tail_min` 提到 1.0（=关闭）时，512220 形态
      回到"0 事件"（自检 ⑮b 钉住这条，改回去必红）。
    """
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
    # ── 尾部（未确认）阶跃：最新一根的比值 vs 之前 win 根中位数 ─────────────────────
    #    为什么不是"最后 1 根 vs 倒数第 2 根"：单根毛刺会直接把后者带偏；取前 win 根中位数
    #    与窗口检测的 `before` 同一口径。事件日已由窗口检测报过的（正常情况不会）不重复记。
    if len(r) >= 2 and (not out or out[-1][0] != days[-1]):
        _base = st.median(r[max(0, len(r) - 1 - win):-1])
        if _base > 0:
            _tr = r[-1] / _base
            if abs(_tr - 1) > tail_min:
                out.append((days[-1], round(_tr, 8)))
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


_MISSING = object()


def build_pull_rows(pulled, head, events, start, end, exist_adj=None, prev_base=None):
    """本轮 `pulled` 的 bars → 待写行 `(ts_code, date, o, h, l, c, k_new, vol, amount)`。

    🔴 2026-12-27（DEF-20261227-02）**中段缺口新行的因子**：
    旧判据 `if last_date and d <= last_date: k = None` 把「d ≤ 库内 max(trade_date)」当成
    「该 (code,d) 已有行」—— 但停摆/漏跑后补**中间缺日**时，d ≤ last_date 且**该日没有行**
    ⇒ k_new = NULL，写库 `COALESCE(o.adj_factor, p.k_new)` 两边都 NULL ⇒ adj_factor/close_adj
    全空（实测 2026-12-16/17 有 203 只 × 2 天，`ETF质检` 的 E6 只数 ts_code 还看不见）。
    现在按 **`exist_adj[(code,d)]` 是否已有非空因子** 判：
      · 已有行且因子非空 ⇒ `k=None`（SQL 取库内 `o.adj_factor`，原行为不变）；
      · 缺口新行（或已有行但因子为 NULL 的存量）⇒
        `k = 前一条非空 adj_factor × Π(事件比例 in (prev_date, d])`
        （前值优先取窗口内 < d 的最近已有行，其次 `prev_base` = 窗口前最后一条非空；
          无事件即前值顺延）；
      · `d > last_date`（正常近端新行）⇒ 原公式 `last_f × Π(事件 in (last_date, d])` 一字未改；
      · 从无历史的新标的 ⇒ 原公式 `Π(事件 up to d)` 一字未改。
    负例化身：把缺口分支改回 `k = None` ⇒ `--self-test` ㉒b/㉒c FAIL（ny 里 NULL 行 > 0）。

    参数：
      exist_adj: {(ts_code, 'YYYY-MM-DD'): adj_factor | None} —— 窗口 [start,end] 的库内已有行；
      prev_base: {ts_code: (日期, adj_factor)} —— 窗口之前最后一条**非空**因子。
    """
    rows = []
    _seen: dict = {}          # (code, date) → rows 下标：**重复日期只留最后一份**（见上方 older 注释）
    exist_adj = exist_adj or {}
    prev_base = prev_base or {}
    _by_code: dict = {}
    for (_c, _dd), _f in exist_adj.items():
        if _f is not None:
            _by_code.setdefault(_c, []).append((_dd, _f))
    for _c in _by_code:
        _by_code[_c].sort()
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
                _ex = exist_adj.get((code, d), _MISSING)
                if _ex is not _MISSING and _ex is not None:
                    k = None                               # 已有行（因子非空）：只覆盖价量
                else:
                    # 中段缺口新行 / 存量空因子行 ⇒ 前值顺延 × 缺口内事件比例
                    _p = None
                    for _dd, _ff in _by_code.get(code, ()):
                        if _dd < d:
                            _p = (_dd, _ff)
                        else:
                            break
                    if _p is None:
                        _p = prev_base.get(code)
                    if _p is not None:
                        k = float(_p[1]) * event_multiplier(events.get(code, []),
                                                            after=_p[0], upto=d)
                    else:
                        k = event_multiplier(events.get(code, []), upto=d)
            elif last_date:
                k = last_f * event_multiplier(evs, after=last_date, upto=d)
            else:
                k = event_multiplier(events.get(code, []), upto=d)      # 无历史的新标的
            vol = int(round(v * 100))
            _row = (code, d, o, h, l, c_, k, vol, round(c_ * vol, 2))
            _k2 = (code, d)
            if _k2 in _seen:                      # 同一天重复 ⇒ 覆盖（后到者 = 更新的那份）
                rows[_seen[_k2]] = _row
            else:
                _seen[_k2] = len(rows)
                rows.append(_row)
    return rows


def ny_sql(y: int) -> str:
    """把 `pull` → `ny`（写库形态）的 SQL：已有行沿用库内因子，新行用 `k_new`；`mult` 照乘。

    抽成函数只为**可测**（`--self-test` ㉒ 用它复现「中段缺口 → NULL 行」），SQL 与旧版逐字一致。
    """
    return f"""
        CREATE OR REPLACE TEMP TABLE ny AS
        SELECT p.ts_code, p.trade_date, p.open_raw, p.high_raw, p.low_raw, p.close_raw,
               COALESCE(o.adj_factor, p.k_new) * COALESCE(m.m, 1.0) AS adj_factor,
               p.open_raw  * COALESCE(o.adj_factor, p.k_new) * COALESCE(m.m, 1.0) AS open_adj,
               p.high_raw  * COALESCE(o.adj_factor, p.k_new) * COALESCE(m.m, 1.0) AS high_adj,
               p.low_raw   * COALESCE(o.adj_factor, p.k_new) * COALESCE(m.m, 1.0) AS low_adj,
               p.close_raw * COALESCE(o.adj_factor, p.k_new) * COALESCE(m.m, 1.0) AS close_adj,
               p.vol, p.amount, NULL AS pct_chg, 1 AS trade_status, 'tx_bfq' AS amount_unit
        FROM pull p LEFT JOIN old o ON o.ts_code = p.ts_code AND o.trade_date = p.trade_date
        LEFT JOIN mult m ON m.ts_code = p.ts_code AND m.trade_date = p.trade_date
        WHERE year(p.trade_date) = {y}"""


def fact_day_symbols(con, glob, day) -> set:
    """事实层**某一天已有行的标的集合**（当日累计闸门的"历史"半边，老板 2026-11-11 批 A）。

    读不到（年文件缺失 / 该日尚无行）⇒ **空集**：累计从 0 起算 ⇒ 只可能把"已有"算少、
    绝不会把缺口算成已覆盖（fail-safe，方向与判据一致）。
    """
    try:
        return {r[0] for r in con.execute(
            f"SELECT DISTINCT ts_code FROM read_parquet('{glob}') "
            f"WHERE trade_date = CAST(? AS DATE)", [day]).fetchall()}
    except Exception:                                              # noqa: BLE001
        return set()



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


#: 熔断时**没有结果的只数**（2026-11-06 修）：`drain_jobs` 熔断会把还没跑的 future 全部
#: cancel（`CancelledError` 是 `BaseException`，不会进 `except Exception` 的失败桶）⇒
#: 它们既不进 `fails` 也不进 `empties`。收口若只打"失败 2 只"，看日志的人会以为只有 2 只坏
#: ——2026-11-05 17:34 与 11-06 03:50 的现场就是：**真凶是 1,316 / 1,590 只从未发过请求**，
#: 而日志显示"失败 2 只 / 状态 501×2"。这个计数器把"根本没走到"显式抬进日志与侧车。
_UNREACHED = [0]


def abort_report(kind: str, pulled_n: int, unreached_n: int, *,
                 chal_hosts=None, cool_left_min: float = 0.0, challenges: int = 0) -> str:
    """**纯函数**（`--self-test` ⑫b 覆盖）：熔断收口文案。

    负例化身：把 `unreached_n` 从文案里删掉 ⇒ ⑫b 立刻 FAIL —— 那就退回
    "只报失败 2 只、把 1,300 只从未取到藏起来"的旧姿态（2026-11-05 现场）。

    `all_cooling` 还要再分两种（2026-11-06 实测踩到）：**本轮自己**打出的挑战页把三台
    都冷却了，与"上一轮留下的封禁窗口（本轮一个新挑战页都没有）"是完全不同的处置
    （前者要降速/分批，后者只要等），旧文案一律说成后者 ⇒ 会把人往错的方向带。
    """
    if kind == "challenges":
        why = "挑战页累计到阈值 %d 次" % CHALLENGE_ABORT_N
    elif challenges > 0:
        why = (f"**三台源主机全在冷却期**（本轮 {challenges} 次挑战页把它们逐个打进冷却；"
               f"请求量/速率触发了源侧 WAF）")
    else:
        why = ("**三台源主机全在冷却期**（本轮一个新挑战页都没打出来，"
               "是上一轮留下的封禁窗口）")
    return (f"⛔ 本轮中止：{why}。已取到 {pulled_n} 只，"
            f"**未取到 {unreached_n} 只**（熔断取消，一次请求都没发/结果丢弃） ⇒ **不写事实层**。"
            f"（最早一台主机还需冷却 {cool_left_min:.0f} 分钟）"
            f"\n   被挑战主机计数：{dict(chal_hosts or {})}")


def drain_jobs(jobs, sink, *, workers: int, tag: str, fails: list, empties: list,
               abort_check: bool = True) -> tuple[bool, int]:
    """并发跑一批 fetch job、边收边判熔断 → `(是否熔断, 没拿到结果的只数)`。

    🔴 **2026-11-06（本函数从 `main()` 内联块提出来，第一步就是补回 `return`）**：
      2026-11-05 把这段从内联块提成嵌套函数时**丢掉了 `return aborted`** ⇒ 恒返回 None
      ⇒ `main` 的熔断分支（不写事实层 / 报"本轮中止"）变成**死代码**。现场三连后果：
      ① 日志把"三台主机全冷却"谎报成"部分成功闸门 49.9%｜失败 2 只"（真凶是 1,316 只
         从未发过请求）；② `etf_source_health.json` 的 `aborted` 恒 `false`（诊断位被写坏，
         而 DEF-20261104-01③ 正要消费它）；③ bfq 已熔断后还白跑 qfq 阶段（480 个 future
         被 cancel ⇒ `qfq 0 只` 看着像 qfq 通道坏了，其实单测 41 根正常）。
      ⇒ 返回值现在**参与判定**，且 `--self-test` ⑫ 钉住它（旧实现下必红）。

    熔断只在**真的失败之后**才判：早先是在每收到一个结果时就判 `host_pick() is None`，
    结果"本轮所有标的都能从原始层重放（零网络请求）"的轮次也会被中止 —— 那恰恰是最该
    成功写盘的一轮（断点续传把活干完了）。`EmptyResponse` 也**不触发**熔断判（不是主机级
    故障，见 A-02 的三桶分类）。
    """
    aborted = False
    done = 0
    with ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fn, c): c for c, fn in jobs}
        for f in as_completed(futs):
            code = futs[f]
            done += 1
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
            # ⚠️ `abort_check=False`（东财备用源）时**一律不熔断**：那套判据看的是**腾讯**三台
            #    边缘机的冷却账；拿腾讯在冷却去中止东财，等于"因为 A 家封了我们，就别用 B 家"
            #    —— 2026-11-06 实测就撞到这条（腾讯三台全冷却时跑 em 会立刻误中止）。
            if abort_check and _host_fault and (
                    _CHAL["n"] >= CHALLENGE_ABORT_N or host_pick() is None):
                aborted = True
                _ABORT_KIND[0] = ("challenges" if _CHAL["n"] >= CHALLENGE_ABORT_N
                                  else "all_cooling")
                for _f in futs:
                    _f.cancel()
                break
    # 提交总数 − 已处理数 = 被 cancel/来不及作数的只数（`shutdown(wait=True)` 会把在飞的
    # 跑完，但它们的结果没进 sink，所以对"本轮取到多少"而言同样等于没取到）。
    return aborted, (len(futs) - done) if aborted else 0


def default_end(now=None) -> str:
    """默认目标日 = **最近一个已收盘的交易日**（纯函数，`--self-test` ⑫c 覆盖）。

    🔴 **2026-11-06 修（每晚必白烧一个窗口的真凶之一）**：旧行为是 `end = 今天`。
    `原始层补拉` 在 **03:30** 重跑本脚本 —— 那时今天**根本没有 K 线** ⇒
    `replay_bars` 的「最新一根 ≥ 目标日」对全池每一只都判假 ⇒ 原始层里明明躺着昨天刚落的
    同一批字节，却把 2,695 只**全部重拉一遍**，把当晚那份请求预算烧光（现场：b1 的 etf
    行 `13468→13468 0` 却 rc=1，连续 4 天）。
    收盘后（≥15:30）仍取今天 —— 17:00 的 ⑥c 语义不变。

    ⚠️ 只做"自然日 + 周末回退"，**不引交易日历**：节假日的次日会退化成"重拉一遍"
    （与旧行为等价，不产生错数据），换掉的是"每晚必然重拉"这个 100% 会发生的浪费。
    """
    now = now or datetime.datetime.now()
    d = now.date()
    if (now.hour, now.minute) < ETF_CLOSE_HHMM:
        d -= datetime.timedelta(days=1)
    while d.weekday() >= 5:                     # 周六/周日没有 K 线 ⇒ 回到周五
        d -= datetime.timedelta(days=1)
    return d.isoformat()


#: 🆕 **2026-11-06：补缺行专用备用源（东财 push2his 日线）** —— 只解决"某一天整日缺行、
#:   而腾讯当天配额已烧光"的场景（现场：2026-11-05 缺 1 天，腾讯滚动预算已用尽）。
#:   🔴 **它不是日更通道**，出厂默认关闭（`--day-source em` 才用），理由三条：
#:     ① 源侧可用性不足：`push2his` 对 keep-alive 复用连接直接 `RemoteDisconnected`
#:        （已改 `Connection: close` + 失败换新会话 + 3~5 次退避）；但 2026-11-06 11:20 实测
#:        `--pause 2.0s` + 5 次重试仍只成 **5/8 只、12.5s/只** ⇒ 只适合补几十只，**不适合补上千只**；
#:     ② 它是**另一家源**，价格/量的口径需要逐值对拍才能当口径依据（腾讯是我们日更的唯一口径源）；
#:     ③ 原始层里必须**来源可区分**：落盘 ident 的 `fq` 槽位写 `em`（`<code>.day.em.<窗口>`），
#:        与腾讯的 `bfq`/`qfq` 分开 ⇒ `replay_bars` 只认 bfq/qfq，**永远不会重放到 em 字节**
#:        （不污染"腾讯字节 = 事实层来源"这条血缘）。
EM_GW = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
#: 东财 `f51..f57` = `日期,开,收,高,低,量,额` —— ⚠️ **开/收/高/低** 序（不是 OHLC）。
#: 与腾讯 bar 的 `[日,开,收,高,低,量]` 恰好同序，所以解析后可直接喂现有写盘路径。
EM_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57"


def em_secid(ts_code: str) -> str:
    """`510300.SH` → `1.510300`（东财的 secid：1=沪 0=深）。纯函数。"""
    b, m = ts_code.split(".")
    return ("1." if m == "SH" else "0.") + b


def em_sess():
    """东财会话（线程本地；`trust_env=False` 铁律；必须带 Referer，否则 403）。"""
    # ⚠️ 必须用 `getattr(...) is None`：失败重试里会把 `_tls.em` 置 None 逼新连接，
    #    用 `hasattr` 判断会返回 None ⇒ `None.get` 崩（2026-11-06 实测踩到）。
    if getattr(_tls, "em", None) is None:
        s = requests.Session()
        s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0",
                          "Referer": "https://quote.eastmoney.com/",
                          # 🔴 2026-11-06 实测：东财 push2his 对**复用的 keep-alive 连接**
                          # 会直接 `RemoteDisconnected`（12 只对拍里 7 只栽在这上面，而换新
                          # 连接立刻就好）⇒ 显式 close，宁可多付一次 TCP 握手。
                          "Connection": "close"})
        _tls.em = s
    return _tls.em


def _raw_land_em(ts_code, day, content, url_params) -> None:
    """把东财响应的**源原样字节**落原始层（`ident` 的 fq 槽位固定 `em`，来源可区分）。

    `ident = <ts_code>.day.em.<day>_<day>_1` —— 横竖都不与腾讯的
    `<ts_code>.day.{bfq,qfq}.<窗口>` 撞键；规则表 `etf.day` 的 `ident_lag="{ts_code}.day.*"`
    仍覆盖它（原始层判据看得到"这一天有字节"），而 `replay_bars` 只查 bfq/qfq ⇒ 不会被重放。
    """
    if not _RAW_OK or content is None or DRY[0]:
        return
    try:
        _RAW.write("etf", day, raw_ident(ts_code, "em", day, day, 1), content,
                   url=EM_GW, params=url_params,
                   cover={"start": day, "end": day, "days": [day]},
                   note="东方财富 push2his 日线（补缺行专用；em≠腾讯 bfq/qfq，不进重放）")
    except Exception as e:                                            # noqa: BLE001
        print(f"  ⚠️ 原始层写失败(em) {ts_code}@{day}：{type(e).__name__}: {e}（已继续取数）")


def fetch_day_em(ts_code, day, retries=3, landing: bool = True):
    """东财 push2his 日线，**只取 `day` 这一天**，返回与腾讯同构的 bar 列表（含原始层落盘）。

    返回 `[[day, 开, 收, 高, 低, 量(手)], …]`（0 或 1 根）；`[]` = 该标的当日**确实没有行情**
    （停牌 / 退市 / 未上市）⇒ 由调用方按"空返回"三桶分类。取数失败（HTTP/JSON/连接重置）
    **重试后抛异常** —— 不许把"取不到"说成"没有"（那是 A-02 的静默姿势）。

    🔴 为什么单独写一个而不用 `fetch()`：`fetch()` 的 ident / 重放 / 主机冷却全是为腾讯 fqkline
    设计的；东财是另一家源、另一套限速，混在一起会让"重放命中谁的字节"变得不可判定。
    东财实测 5 次/2s 就 `RemoteDisconnected` ⇒ 必须外部按 ≤1 req/s 串行调用。
    """
    s = em_sess()
    params = {"secid": em_secid(ts_code), "klt": 101, "fqt": 0,
              "beg": day.replace("-", ""), "end": day.replace("-", ""),
              "fields1": "f1,f2,f3,f4,f5,f6", "fields2": EM_FIELDS2}
    last = ""
    for i in range(retries):
        try:
            throttle()          # 东财实测 5 次/2s 就 RemoteDisconnected ⇒ 必须走全局 --pause 限速
            r = s.get(EM_GW, params=params, timeout=20)
            js = r.json()
            break
        except Exception as e:                                          # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
            _tls.em = None          # 连接池可能已被源侧踢掉 ⇒ 下次重试换全新会话
            time.sleep(1.5 * (i + 1))
    else:
        raise RuntimeError(f"东财日线取数失败（{last}）")
    if landing:
        _raw_land_em(ts_code, day, r.content, params)
    d = js.get("data") or {}
    out = []
    for k in d.get("klines") or []:
        f = str(k).split(",")
        if len(f) < 6 or f[0] != day:
            continue
        out.append([f[0], float(f[1]), float(f[2]), float(f[3]), float(f[4]), float(f[5])])
    return out


#: 🆕 **2026-11-06：批次行情（当日线用，出厂默认关闭）** ——
#:   背景：全池 `2,695 × 1 次 bfq` 在"每窗口 ~1e3 次请求"的源侧预算下**结构上做不完**；
#:   而 `qt.gtimg.cn` 是**另一套配额**（2026-11-06 11:00 实测：kline 被 501 挡住的同一时刻
#:   它 200 正常），且**一次能问 120 只**（42KB / 65ms / URL 1,101 字符，60 只抽样字段完整 60/60）
#:   ⇒ 全池当日线只要 ~23 次请求。
#:   🔴 **默认关闭**（`--day-source batch` 才用）直到逐值对拍通过；三个不变量不许动：
#:     ① `MIN_SUCCESS_FRAC` 仍是那一条 90% 闸门；② 熔断/整轮不写语义不变；③ 历史与 qfq 走腾讯。
BATCH_GW = "https://qt.gtimg.cn/q="
BATCH_CHUNK = 120        # 实测安全值（一次 120 只 = 42KB）
#: 批次源落原始层用的 `fq` 槽位：`bq`（batch quote）—— 与腾讯 `bfq`/`qfq`、东财 `em` 三者都分开，
#: `replay_bars` 只查 bfq/qfq ⇒ 永远不会重放到它（血缘可追溯：看 ident 就知道数据哪来的）。
BATCH_FQ = "bq"
#: `--day-source` 的**出厂默认值**（单独提出来是为了能被自检 ⑭f 钉住：
#: 换源 = 数据血缘变更，谁想把它翻成 batch/em 都必须先改这里 + 过对拍）。
DAY_SOURCE_DEFAULT = "tx"

#: 🆕 **2026-11-11（老板批 A：接第二数据源 + 闸门改「当日累计 90%」）** ——
#:   主备链（**来源逐只可区分**：原始层 ident 的 fq 槽位 + 健康度 `source_mix`）：
#:     ① 腾讯 fqkline（口径源，不变，槽位 bfq/qfq）→ `tx`
#:     ② **批次行情 qt.gtimg.cn**（同族但**独立配额**、一次 120 只 ⇒ 全池 ~23 次请求）→ `bq`
#:     ③ **东财 push2his**（**真正非腾讯族**，实测 12.5s/只 ⇒ 只兜底小批量）→ `em`
#:   ⚠️ 三跳都**不改**分母口径、**不改** `MIN_SUCCESS_FRAC`（只增"能取到多少"，不放宽判据）。
FALLBACK_EM_MAX = 120          # 第三跳（东财）最多补多少只（`--fallback-max` 可改）
FALLBACK_EM_PAUSE = 1.0        # 东财两次请求最小间隔（秒）——实测 5 次/2s 就 RemoteDisconnected
#: 来源槽位白名单（**记错必须可见**，不许把第二通道的成功静默记成主源成功 —— 老板批 A 原话）。
SRC_SLOTS = ("raw", "tx", "batch", "em")
#: 🆕 **2026-11-18：熔断自动兜底**（DEF-20261104-01 ② / 老板 2026-11-18 派单 A）——
#:   哪些熔断类型允许**自动**换到批次通道，把当日那一个 bar 补齐并写事实层
#:   （而不是像旧行为那样 rc=1、**一个字节都不写**）。
#:   两种都算「**tx 本轮彻底不可用**」：`all_cooling`（三台源主机全在冷却期）与
#:   `challenges`（连续 `CHALLENGE_ABORT_N` 次挑战页）。二者对批次通道
#:   （qt.gtimg.cn，**独立配额**）都没有传导性：2026-11-18 17:00 现场正是 all_cooling
#:   （取到 789 / 未取到 1,877），同日 20:32 换批次通道 **11 秒**补齐 2,333 只、0 挑战。
#:   🔴 兜底**不动**任何既有闸门（只多一条"取不到就换通道"）：覆盖率仍由当日累计
#:   `MIN_SUCCESS_FRAC`(90%) 与 ETF质检 E6 判；`--no-fallback` 时一律不兜底；
#:   兜底也只取 `end` 那一天（`fetch_day_batch` 既有语义），不带病写脏历史。
AUTO_FB_KINDS = ("all_cooling", "challenges")


def source_mix(srcs: dict) -> dict:
    """**纯函数**（`--self-test` ⑦g 覆盖）：逐只来源 → `{槽位: 只数}`（只留非零项）。

    未知槽位单列 `unknown`，**不**并进任何已知槽位：把"批次/东财取到的"说成"腾讯取到的"
    就等于谎报血缘（判据/报告都会据此下错结论）。
    """
    out = {k: 0 for k in SRC_SLOTS}
    for v in (srcs or {}).values():
        k = v if v in out else "unknown"
        out[k] = out.get(k, 0) + 1
    return {k: n for k, n in out.items() if n}


def batch_empties(chunk, bars, halted_codes) -> list:
    """**纯函数**（`--self-test` ⑲ 覆盖）：批次通道里「没取到、且**不是**停牌」的票。

    只有这些才进 `empties` 三桶（→ `classify_empty`）。停牌/无成交是**源侧明确的事实**
    （`量=0 / 开=0`；实测 2026-11-13 那 36 只 LOF/ETF 就是这样，`klines` 同样没有），
    既不该产 bar、也不该记成"缺" —— 旧实现只留 `halted` 计数、把代码丢了 ⇒ 它们落进
    `empties` → `empty_real` → `bad=True` ⇒ **rc=1 假红**（36/1,979 就能整轮判红）。

    负例化身：改成 `[c for c in chunk if c not in bars]`（不排除停牌）⇒ ⑲b FAIL。
    """
    _h = set(halted_codes or ())
    return [c for c in chunk if c not in bars and c not in _h]


def parse_batch(text: str, day: str, today: str | None = None,
                now=None) -> tuple[dict, dict]:
    """**纯函数**（`--self-test` ⑭ 覆盖）：批次行情响应 → `({ts_code: bar}, 统计桶)`。

    三道闸（缺一不可，全部落成自检）：
      ① **日期闸**：字段 `[30]` 是源侧时间戳（`20261106110040`）⇒ 前 8 位必须等于 `day`。
         不满足就**不收**（`skipped_date`）—— 从根上防"把盘中/前一日快照当目标日写进事实层"。
         加一条：**目标日就是今天**时，**调用时刻**必须已过 `ETF_CLOSE_HHMM`（收盘落定），
         否则拿到的只是盘中快照 ⇒ 也不收（`skipped_open`）。
         ⚠️ 判的是"**我们什么时候问的**"，不是字段 `[30]`：`[30]` 是**最后成交时刻**
         （收盘后是 15:00:00，比 15:30 早）⇒ 拿它判会把"收盘后正常取到"也一并挡掉。
      ② **停牌闸**：`量 == 0` 或 `现价 == 0` ⇒ **不产生当日 bar**（`halted`）。
         依据：腾讯 fqkline 对停牌日**压根不给 bar**，两条源口径必须一致，否则换成批次后
         事实层会凭空多出一批"成交量为 0 的行"。
      ③ **字段闸**：不足 35 段 / 非数字 / 价格不自洽 ⇒ 丢弃并计数（`bad`），不许把残缺值算成 0。

    bar 形态与腾讯/东财同构：`[day, 开, 收, 高, 低, 量(手)]`
    （批次字段 `[5]今开 [3]现价 [33]高 [34]低 [6]量(手)`；收盘后 `[3]` 即当日收盘价）。
    """
    out, stat = {}, {"rows": 0, "skipped_date": 0, "skipped_open": 0, "halted": 0,
                     "bad": 0, "wrong_day": set(),
                     # 🔴 2026-11-14：停牌照旧**不产 bar**（口径不变），但**必须留下是哪几只**
                     #   —— 旧实现只计 `halted` 计数、把代码丢掉 ⇒ 下游只能把这批票塞进
                     #   `empties`，再被 `classify_empty` 判成 `empty_real`（"源侧漏发"）
                     #   ⇒ rc=1 假红（实测 2026-11-13：446 只 halted 里有 36 只近期有历史，
                     #   36/1,979 = 1.8% 全部记成"真缺"，闸门也被它们的空返回搅乱）。
                     #   停牌是**源侧明确的事实**（`量=0 / 开=0`），不是"我们没取到"。
                     "halted_codes": []}
    want = day.replace("-", "")
    today = today or time.strftime("%Y-%m-%d")
    _now = now or datetime.datetime.now()
    _closed = (_now.hour, _now.minute) >= ETF_CLOSE_HHMM
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("v_") or "=" not in line:
            continue
        key, payload = line[2:].split("=", 1)
        f = payload.strip().strip('";').split("~")
        if len(f) < 35:
            stat["bad"] += 1
            continue
        if not (key.startswith("sh") or key.startswith("sz")) or len(key) != 8:
            stat["bad"] += 1
            continue
        ts_code = f"{key[2:]}.{'SH' if key[:2] == 'sh' else 'SZ'}"
        try:
            open_, close_, high, low = float(f[5]), float(f[3]), float(f[33]), float(f[34])
            vol = float(f[6])
        except (TypeError, ValueError):
            stat["bad"] += 1
            continue
        if not str(f[30]).startswith(want):           # ① 日期闸
            stat["skipped_date"] += 1
            stat["wrong_day"].add(str(f[30])[:8])
            continue
        if day == today and not _closed:
            stat["skipped_open"] += 1                 # ①b 目标日=今天：盘中快照不收
            continue
        if vol <= 0 or close_ <= 0 or open_ <= 0:     # ② 停牌闸
            stat["halted"] += 1
            stat["halted_codes"].append(ts_code)      # 留码：停牌≠缺数据（下游据此不记 empty_real）
            continue
        if high < low or min(open_, close_, high, low) <= 0:   # ③ 字段闸（价格自洽）
            stat["bad"] += 1
            continue
        out[ts_code] = [[day, open_, close_, high, low, vol]]
        stat["rows"] += 1
    stat["wrong_day"] = sorted(stat["wrong_day"])
    return out, stat


def fetch_day_batch(ts_codes, day, retries=3, landing: bool = True):
    """一批 `ts_codes` 的当日 bar（`qt.gtimg.cn/q=`，一次最多 `BATCH_CHUNK` 只）。

    返回 `({ts_code: bar}, 统计桶)`；`stat` 三桶原样透出，**不许把它们并成"成功"**。
    原始层：把**该 code 那一行源原样字节**（`v_sh510300="…";` 整行，含前缀与分号）按
    `ident=<code>.day.bq.<day>_<day>_1` 落盘 —— 批量响应拆成 per-code 片段，不重新编码。
    """
    s = sess()
    keys = ",".join(tp_key(c) for c in ts_codes)
    last = ""
    text = ""
    for i in range(retries):
        try:
            throttle()
            r = s.get(BATCH_GW + keys, timeout=25)
            text = r.text or ""
            break
        except Exception as e:                                          # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
            time.sleep(1.0 * (i + 1))
    else:
        raise RuntimeError(f"批次行情取数失败（{last}）")
    bars, stat = parse_batch(text, day)
    if landing and bars and not DRY[0] and _RAW_OK:
        by_key = {}
        for line in text.splitlines():
            ln = line.strip()
            if ln.startswith("v_") and "=" in ln and len(ln[2:ln.index("=")]) == 8:
                by_key[ln[2:ln.index("=")]] = ln
        for c in bars:
            ln = by_key.get(tp_key(c))
            if not ln:
                continue
            try:
                _RAW.write("etf", day, raw_ident(c, BATCH_FQ, day, day, 1),
                           ln.encode("utf-8"), url=BATCH_GW + tp_key(c),
                           params={"param": tp_key(c)},
                           cover={"start": day, "end": day, "days": [day]},
                           note="腾讯批次行情(qt.gtimg.cn)当日快照；bq≠bfq/qfq，不进重放")
            except Exception as e:                                      # noqa: BLE001
                print(f"  ⚠️ 原始层写失败(bq) {c}@{day}：{type(e).__name__}: {e}")
    return bars, stat


def auto_fallback_plan(abort_kind, day_source, no_fallback, end, todo_n,
                       serve_day=None) -> dict | None:
    """**纯函数**（`--self-test` ⑳ 覆盖）：熔断后**要不要**自动换批次通道补当日 bar。

    返回 `None` = 保持旧行为（熔断收口：rc=1、**不写盘**）；否则返回说明 dict
    （`from`/`to`/`reason`/`day`/`todo`），`main` 据此执行兜底并把该 dict 原样
    写进 JSON 的 `auto_fallback` 字段、健康度侧车与人读输出。

    四条**全部**满足才兜底（任一不满足立刻回到旧行为，**不放宽任何既有闸门**）：
      ① `--day-source` 是默认源 `tx`（"tx 熔断"只对 tx 有意义）；
      ② 没有 `--no-fallback`（显式关掉兜底时一个字节都不多取）；
      ③ `abort_kind ∈ AUTO_FB_KINDS`（tx 本轮不可用：三台全冷却 / 连续挑战页）；
      ④ `end` 就是**源侧此刻能服务的那一天**（`serve_day`，缺省 `default_end()`）：
         批次通道 qt.gtimg.cn 是**实时快照**，只服务"最近一个已收盘交易日"。
         钉到更早的日子时 `parse_batch` 的日期闸会把全池挡成 `skipped_date`
         （2026-11-18 实测 `--day-source batch --end 2026-10-20 --dry-run`：
         **取到 0 只 / 日期闸挡下 2,673 只**）⇒ 历史日补数不走这条（走 tx 区间或东财）。
      另外待补只数为 0 时也没有兜底的意义（只为省 23 次请求）。

    负例化身：删掉 ④ ⇒ ⑳b FAIL（历史日会白烧全池请求且必然 0 行）；
    删掉 ② ⇒ ⑳c'/⑳c'' FAIL（`--no-fallback` 不再生效）；把 ③ 的元组换成 `("",)`
    ⇒ ⑳a FAIL（真熔断也不兜底了）；把 `DAY_SOURCE_DEFAULT` 翻成 batch ⇒ ⑭f/⑳f FAIL。
    """
    if day_source != DAY_SOURCE_DEFAULT:                    # ①
        return None
    if no_fallback:                                         # ②
        return None
    if (abort_kind or "") not in AUTO_FB_KINDS:             # ③
        return None
    _serve = serve_day or default_end()
    if end != _serve:                                       # ④
        return None
    if int(todo_n or 0) <= 0:
        return None
    return {"from": "tx", "to": "batch", "reason": abort_kind, "day": end,
            "todo": int(todo_n)}


def drain_batch_fallback(todo_codes, day, pulled, srcs, halted_codes, empties, fails,
                         *, fetch=None, log=None) -> dict:
    """把 `todo_codes` 用**批次通道**补进 `pulled`（`--self-test` ⑳ 覆盖）。

    与 phase 1b 的 ② 跳同口径（`fetch_day_batch` + `batch_empties` + 停牌留名），
    三点不同：
      · **不覆盖**已有 bar：本轮 tx/raw 已取到的那几只保持原血缘（`srcs` 不许被 batch 冲掉）；
      · 待补集合 = 全池**没拿到**的（熔断时"从未发出请求"的那些也算缺，不只是 phase 1b 的 `_miss`）；
      · 统计桶**原样透出**：`skipped_date`/`skipped_open`/`halted`/`bad` 一个都不并进"成功"。

    返回 `{"requested","rows","parsed","skipped_date","skipped_open","halted","bad","seconds"}`：
    `rows` = **真补进去的只数**（0 ⇒ 调用方必须**放弃兜底、按熔断收口**，绝不带病写盘），
    `parsed` = 源侧实际回了几行（含本就有的码，用于分清"源没给"与"我们没要"）。
    `fetch` 可注入（自检用假源，**不联网**）。
    """
    _fetch = fetch or fetch_day_batch
    _log = log or print
    stat = {"requested": len(todo_codes), "rows": 0, "parsed": 0,
            "skipped_date": 0, "skipped_open": 0, "halted": 0, "bad": 0, "seconds": 0.0}
    _t = time.time()
    _chunks = [todo_codes[i:i + BATCH_CHUNK] for i in range(0, len(todo_codes), BATCH_CHUNK)]
    for _ci, _ch in enumerate(_chunks, 1):
        try:
            _bars, _st = _fetch(_ch, day)
        except Exception as _e:                                     # noqa: BLE001
            # 整批取数失败：**整批记失败**（不许把"取不到"静默当成"这些票今天没行情"）
            _log(f"  ⚠️ 熔断兜底第 {_ci} 批取数失败：{type(_e).__name__}: {_e}")
            for c in _ch:
                fails.append((c, "batch-fallback", f"{type(_e).__name__}: {str(_e)[:100]}"))
            continue
        stat["parsed"] += int(_st.get("rows", 0) or 0)
        for _k in ("skipped_date", "skipped_open", "halted", "bad"):
            stat[_k] += int(_st.get(_k, 0) or 0)
        halted_codes.update(_st.get("halted_codes") or ())
        for _c, _b in (_bars or {}).items():
            if _c in pulled and pulled[_c]:
                continue      # 已有（tx/raw）⇒ 不覆盖、血缘不改：兜底只补空洞
            pulled[_c] = _b
            srcs[_c] = "batch"
            stat["rows"] += 1
        for c in batch_empties(_ch, _bars or {}, _st.get("halted_codes")):
            empties.append((c, "batch-fallback", "批次无该日行情（跨日/停牌/退市）"))
    stat["seconds"] = round(time.time() - _t, 1)
    return stat


def older_range_codes(pulled, start, day_source, srcs) -> list:
    """回看起点早于近端窗口、需要**补一次区间拉取**的标的（`--self-test` ⑳h 覆盖）。

    两条排除（都是"补了必亏"的）：
      ① **只 tx 成立**：`--day-source batch|em` 只取 `end` 一天 ⇒ `b[0][0] == end`
         恒成立，补 `start~end` 会产生同一 `(code,date)` 两行 ⇒ 行数守卫拒写整轮
         （2026-11-12 实测：388,279 − 72 + 72 ≠ 388,282 ⇒ rc=1 未落盘）；
      ② **批次兜底补进来的（`srcs[c] == "batch"`）同样排除**（2026-11-18，A 件的集成坑）：
         它们的 bar 恒为 `end` 单日（`parse_batch` 的日期闸），补区间既拿不到历史、
         又要**在 tx 主机仍冷却时再打一轮全池请求** ⇒ 把"熔断自动兜底"变成"二度熔断"。
    `start` 是回看起点（`--since` / `end - --days`），不是"今日"。
    """
    if day_source != "tx":
        return []
    return [c for c, b in pulled.items()
            if b and b[0][0] > start and srcs.get(c) != "batch"]


def build_parser() -> argparse.ArgumentParser:
    """CLI 参数表。**抽成函数是给自检用的**：`_self_test` 要用**真 parser** 解析
    `原始层规则.BACKFILL` 里的实际 argv（⑫d）—— 守卫谓词只有一份定义，才拦得住
    "调用侧漏了 `--end`"这类事故（2026-11-15）。
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30, help="回看自然日数（--since 优先）")
    ap.add_argument("--since", default=None, help="起始日 YYYY-MM-DD")
    ap.add_argument("--end", default=None,
                    help="目标最新交易日（缺省=今天）。补历史时**必须钉住**：过零点后目标日会自动前移，"
                         "原始层里昨天的字节就全被判成不够新而重拉（2026-11-05 00:5x 实测踩到）")
    ap.add_argument("--codes", default=None, help="逗号分隔 ts_code；缺省=etf_basic 全量")
    ap.add_argument("--codes-file", default=None,
                    help="从文件读 ts_code（一行一个）；用于「只补某个子集」（与 --codes 互斥，本项优先）")
    ap.add_argument("--workers", type=int, default=WORKERS_DEFAULT,
                    help=f"并发（默认 {WORKERS_DEFAULT}；2026-11-08 由 8 降到 4：throttle 只限速率，"
                         f"不限在飞并发，8 路时同一秒最多 8 个请求在飞，正是挑战页触发的形态）")
    ap.add_argument("--pause", type=float, default=PAUSE_DEFAULT,
                    help=f"全局礼貌间隔（秒/请求；默认 {PAUSE_DEFAULT} = 3.33 req/s，"
                         f"压在实测安全速率 3.42 req/s 之下）")
    ap.add_argument("--no-factor", action="store_true", help="跳过 qfq 事件检测（只更价量）")
    ap.add_argument("--factor-cadence", type=int, default=FACTOR_CADENCE,
                    help=f"qfq 事件巡检轮转周期（1=每轮全量；默认 {FACTOR_CADENCE} ⇒ 每 N 轮覆盖全池）")
    ap.add_argument("--count", type=int, default=0,
                    help="每请求的 K 线根数（0 = 按回看窗口自适应；旧行为是固定 260/200 根）")
    ap.add_argument("--no-reuse-raw", action="store_true",
                    help="关掉断点续传（不读原始层已有字节，一律发网络请求）")
    ap.add_argument("--day-source", choices=("tx", "em", "batch"), default=DAY_SOURCE_DEFAULT,
                    help="当日线来源（出厂默认 tx；另两条只给「补某一天缺行」用，必须钉 --end）："
                         "tx=腾讯 fqkline；em=东财 push2his；"
                         "batch=腾讯批次行情 qt.gtimg.cn（一次 120 只，独立配额）")
    ap.add_argument("--no-fallback", action="store_true",
                    help="关掉主备切换（腾讯族取不到时**不**改走批次行情/东财）")
    ap.add_argument("--fallback-max", type=int, default=FALLBACK_EM_MAX,
                    help=f"主备切换第三跳（东财，非腾讯族）最多补多少只（默认 {FALLBACK_EM_MAX}；"
                         f"实测 ~12.5s/只 ⇒ 越大越慢）")
    ap.add_argument("--em-pause", type=float, default=FALLBACK_EM_PAUSE,
                    help=f"东财两次请求最小间隔（秒；默认 {FALLBACK_EM_PAUSE}）")

    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="判据自检（不联网、不写盘）")
    return ap


def main() -> int:
    a = build_parser().parse_args()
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
    _UNREACHED[0] = 0            # 熔断"没拿到结果"的只数（跨阶段累加，见 drain_jobs）
    # 🔴 东财备用源**必须钉住目标日**：它的语义是"取 day 这一天的 bar"，不钉就会拿今天
    #    （或盘中半截）当目标 ⇒ 补错行。fail-closed：直接拒跑，不许猜。
    if a.day_source != "tx" and not a.end:
        print(f"--day-source {a.day_source} 必须同时给 --end（备用源只取指定那一天，不猜目标日）",
              file=sys.stderr)
        return 2

    if not BASIC.exists():
        print(f"缺名录：{BASIC}", file=sys.stderr)
        return 2
    con = duckdb.connect()
    con.execute("SET memory_limit='4GB'; SET threads=4")
    # H79：内存超限时溢写到盘（防 OOM，AGENTS 硬约束 8）；根目录从 路径.ROOT 派生（不写盘符字面量）
    con.execute(f"SET temp_directory='{(ROOT / '_tmp' / 'duck_spill').as_posix()}'")
    if a.codes_file:
        _cf = pathlib.Path(a.codes_file)
        if not _cf.exists():
            print(f"缺标的清单：{_cf}", file=sys.stderr)
            return 2
        # 🔴 按 `[,空白]` 切，不只按换行（2026-11-12 实测：单行逗号清单被当成**一个 399 字符的代码**
        #    ⇒ 请求 1 次、写出 23 行脏行、原始层文件名超长写失败）
        codes = [c for c in re.split(r"[,;\s]+", _cf.read_text(encoding="utf-8")) if c]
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
    #    🆕 2026-11-06：缺省值从"今天"改成 `default_end()`（最近一个**已收盘**的交易日）——
    #    03:30 的 `原始层补拉` 轮次里今天还没有 K 线 ⇒ 旧的"今天"会让全池每一只都判"不够新"
    #    ⇒ 每晚把 2,695 只重拉一遍、白烧一个窗口的预算（b1 连 4 天 rc=1 的成因之一）。
    end = a.end or default_end()
    start = a.since or (datetime.date.fromisoformat(end)
                        - datetime.timedelta(days=a.days)).isoformat()
    # ── 中段缺口新行的因子基线（🔴 DEF-20261227-02，2026-12-27）────────────────────────
    #    「(code,d) 已有行」≠「d <= last_date」：补中间缺日时 d ≤ 库内 max 日但该日**没有行**
    #    ⇒ 旧逻辑给 k=None ⇒ ny 的 COALESCE(o.adj_factor, p.k_new) 两边 NULL（203 只×2 天）。
    #    ① 窗口内已有行的 adj_factor（判「已有行」+ 是否空值）；② 窗口前最后一条**非空**因子。
    _exist_adj: dict = {}
    for _c, _d, _f in con.execute(
            f"SELECT ts_code, CAST(trade_date AS VARCHAR), adj_factor FROM read_parquet('{glob}') "
            f"WHERE trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)", [start, end]).fetchall():
        _exist_adj[(_c, str(_d))] = (None if _f is None else float(_f))
    _prev_base: dict = {}
    for _c, _d, _f in con.execute(
            f"SELECT ts_code, max(trade_date), arg_max(adj_factor, trade_date) "
            f"FROM read_parquet('{glob}') WHERE trade_date < CAST(? AS DATE) "
            f"AND adj_factor IS NOT NULL GROUP BY 1", [start]).fetchall():
        _prev_base[_c] = (str(_d), float(_f))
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
    # 来源逐只记账：raw（原始层重放）/ tx（fqkline）/ batch（批次行情）/ em（东财）
    srcs: dict = {}
    # 当日累计闸门的读数槽（`_chk_health` 在早退路径上也会读它 ⇒ 先给默认值）
    _gate = {"denom": 0, "have_today": 0, "cum": 0, "frac": 1.0,
             "blocked": False, "src_mix": {}}
    # 批次通道明确报"停牌/无成交"的标的全集（2026-11-14）：它们**不进** `empties`
    #   —— 停牌是源侧事实，不是"我们没取到"，混进空返回三桶会被判成 `empty_real` 假红。
    _halted_codes: set = set()
    # 🆕 2026-11-18：熔断**自动兜底**的留痕槽（None = 本轮没发生）。
    #   必须在 `_chk_health` 定义**之前**绑定：早退路径（`if not pulled: ...`、熔断收口）
    #   也会调 `_chk_health`，晚绑定会 NameError —— 而那条路径正是"出事了要留痕"的那条。
    _AF: dict | None = None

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
                "reused_from_raw": _REPLAY["hits"], "unreached": _UNREACHED[0],
                "fail_codes": len({c for c, *_ in fails}),
                "empty_codes": len({c for c, *_ in empties}),
                # 批次通道报"停牌/无成交"的只数（**不是缺数据**；见 main 里的 `_halted_codes`）
                "empty_halted": len(_halted_codes),
                "challenges": _CHAL["n"],
                "challenge_hosts": dict(_CHAL_HOST),
                "challenge_status": dict(_CHAL_STATUS),
                "challenge_samples": _CHAL_SAMPLE[:3],
                "fail_reasons": fail_buckets(fails)["reasons"],
                "hosts": {k: dict(v) for k, v in _HOSTS.items()},
                "aborted": aborted, "rc": rc,
                "fallback": (not a.no_fallback) and a.day_source == "tx",
                # 🆕 2026-11-18：熔断后**自动**换批次通道补当日 bar 的那一次（None = 没发生）
                "auto_fallback": dict(_AF) if _AF else None,
                "source_mix": dict(_gate["src_mix"]),
                "denom": _gate["denom"], "have_today": _gate["have_today"],
                "cum": _gate["cum"], "cum_frac": _gate["frac"],
                "gate_blocked": _gate["blocked"],
                "seconds": round(time.time() - t0, 1),
            }, hosts={k: dict(v) for k, v in _HOSTS.items()})
            if _EMPTY_HITS:
                write_empty_cache(_EMPTY_HITS)
        except Exception as e:                                         # noqa: BLE001
            print(f"⚠️ 源侧健康度落盘失败（不影响数据写入）：{type(e).__name__}: {e}",
                  file=sys.stderr)

    # ── 并发拉取 + 熔断判：**已提为模块级 `drain_jobs()`**（2026-11-06）──────────────
    #   原来这里是嵌套函数 `_drain`，提取时丢了 `return`（熔断信号恒 None，见 `drain_jobs`
    #   docstring 的现场后果）⇒ 提到模块级 + 返回值参与判定 + `--self-test` ⑫ 钉住。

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
                srcs[c] = "raw"
            else:
                _todo.append(c)
    else:
        _todo = list(codes)
    if _REPLAY["hits"]:
        print(f"  ...断点续传：{_REPLAY['hits']} 只**直接从原始层重放（0 请求）**"
              f" ⇒ 本轮真正待取 {len(_todo)} 只")
    # phase 1：bfq（只对原始层没有"够新字节"的标的发请求；近端 n_bars 根）
    if _todo:
        if a.day_source == "em":
            # 东财备用源（`--day-source em`，出**厂默认关闭**）：每只只取 `end` 这一天的 bar，
            # 拿到源原样字节立刻按 `ident=<code>.day.em.<窗口>` 落原始层（来源可区分）。
            # 熔断语义**不适用**（不是腾讯的主机冷却那套）；失败/空返回照样进各自的桶，
            # 覆盖率闸门最终还是那一条 `MIN_SUCCESS_FRAC` —— 这里不新增、不放宽任何闸门。
            print(f"  ...当日线来源 = **东财 push2his**（只取 {end} 一天；出厂默认关闭的备用源）")
            _ABORTED[0], _n_un = drain_jobs(
                [(c, (lambda x: fetch_day_em(x, end))) for c in _todo],
                pulled, workers=max(1, min(a.workers, 2)), tag="em-bfq",
                fails=fails, empties=empties, abort_check=False)
            for _c in list(pulled):
                srcs.setdefault(_c, "em")
            _UNREACHED[0] += _n_un
        elif a.day_source == "batch":
            # 批次行情：每 BATCH_CHUNK 只一次请求（全池 ~23 次）⇒ 不受"每窗口 ~1e3 次"约束。
            # 🔴 缺行的三种情况（跨日快照 / 停牌 / 退市）全部走 `empties` 三桶分类，
            #    **不许**并进"成功"；覆盖率仍由那一条 90% 闸门判。
            _chunks = [_todo[i:i + BATCH_CHUNK] for i in range(0, len(_todo), BATCH_CHUNK)]
            _bst = {"rows": 0, "skipped_date": 0, "skipped_open": 0, "halted": 0, "bad": 0}
            wrong_days = set()
            for _ci, _ch in enumerate(_chunks, 1):
                print(f"  ...批次行情 {_ci}/{len(_chunks)} 批（{len(_ch)} 只）")
                try:
                    _bars, _st = fetch_day_batch(_ch, end)
                except Exception as _e:                                 # noqa: BLE001
                    # 整批取数失败（网络/HTTP）⇒ **整批记失败**，不许把"取不到"静默当成
                    # "这些票今天没有行情"（那会污染空返回三桶、并让闸门分母虚高）。
                    print(f"  ⚠️ 第 {_ci} 批取数失败：{type(_e).__name__}: {_e}", file=sys.stderr)
                    for c in _ch:
                        fails.append((c, "batch", f"{type(_e).__name__}: {str(_e)[:100]}"))
                    continue
                pulled.update(_bars)
                for _c in _bars:
                    srcs[_c] = "batch"
                for _k in _bst:
                    _bst[_k] += _st.get(_k, 0)
                wrong_days |= set(_st.get("wrong_day") or [])
                # 🔴 停牌/无成交的票**留名**（2026-11-14）：它们不产 bar 是对的（口径不变），
                #   但**不许**当成"空返回"再被 classified 成 `empty_real`。旧实现只留计数 ⇒
                #   2026-11-13 那轮 36 只有近期历史的停牌票被记成"源侧漏发"，rc=1 假红。
                _halted_codes.update(_st.get("halted_codes") or [])
                for c in batch_empties(_ch, _bars, _st.get("halted_codes")):
                    empties.append((c, "batch", "批次无该日行情（跨日/退市）"))
            print(f"  ...批次合计：取到 {_bst['rows']} 只 / 日期闸挡下 {_bst['skipped_date']} 只"
                  f"（源时间戳 {sorted(wrong_days) or '—'} ≠ 目标日 {end}）/ "
                  f"**未收盘挡下 {_bst['skipped_open']} 只**（目标日=今天但调用时刻 < "
                  f"{ETF_CLOSE_HHMM[0]}:{ETF_CLOSE_HHMM[1]:02d}）/ "
                  f"停牌 {_bst['halted']} 只（源侧明说无成交 ⇒ **不计缺**、不产 bar）/ "
                  f"字段不合格 {_bst['bad']} 只")
            _ABORTED[0] = False
        else:
            _ABORTED[0], _n_un = drain_jobs(
                [(c, (lambda x: fetch_bfq_recent(x, n_bars))) for c in _todo],
                pulled, workers=a.workers, tag="bfq", fails=fails, empties=empties)
            for _c in list(pulled):
                srcs.setdefault(_c, "tx")
            _UNREACHED[0] += _n_un
    else:
        _ABORTED[0] = False
    # ── phase 1b：**主备切换**（DEF-20261103-02 ② / DEF-20261106-01；老板 2026-11-11 批 A）──
    #    现场：腾讯族三台主机在"单日 ~1e3 次请求"的预算下**结构性取不完全池**
    #    （2026-11-05 17:34 累计 1,005 次 → 7 次挑战页；同日 03:50 已用 ~1,015 次 ⇒ 10:51 只发 31 次就被挡）。
    #    这里对**本轮没拿到**的标的按主备链补：② 批次行情（独立配额、批量）→ ③ 东财（非腾讯族、限量）。
    #    🔴 来源必须可区分：拿到的每一只都记 `srcs[code]`（raw/tx/batch/em），
    #       落进健康度 `source_mix`；原始层 ident 的 fq 槽位（bfq/em/bq）同样分得开。
    if _todo and not _ABORTED[0] and not a.no_fallback and a.day_source == "tx":
        _today_s = time.strftime("%Y-%m-%d")
        _miss = [c for c in _todo if c not in pulled
                 and _EMPTY_HITS.get(f"{c}|bfq") != _today_s]     # 今天已确认"源侧没有"的不烧第二路
        if _miss:
            print(f"  ...主备切换：腾讯族本轮未取到 {len(_miss)} 只 ⇒ ② 批次行情 qt.gtimg.cn"
                  f"（独立配额，一次 {BATCH_CHUNK} 只）")
            _chunks = [_miss[i:i + BATCH_CHUNK] for i in range(0, len(_miss), BATCH_CHUNK)]
            _filled = 0
            for _ci, _ch in enumerate(_chunks, 1):
                try:
                    _bars2, _st2 = fetch_day_batch(_ch, end)
                except Exception as _e:                                # noqa: BLE001
                    print(f"  ⚠️ 批次兜底第 {_ci} 批失败：{type(_e).__name__}: {_e}", file=sys.stderr)
                    continue
                for _c, _b in _bars2.items():
                    if _c not in pulled:
                        pulled[_c] = _b
                        srcs[_c] = "batch"
                        _filled += 1
                _halted_codes.update(_st2.get("halted_codes") or [])
                if _ci in (1, len(_chunks)):
                    print(f"  ...批次兜底 {_ci}/{len(_chunks)} 批：累计补入 {_filled} 只"
                          f"（日期闸挡 {_st2.get('skipped_date', 0)} / 未收盘挡 {_st2.get('skipped_open', 0)}）")
            # 停牌/无成交的票**不再烧第二路**（2026-11-14）：东财对停牌日同样没有 K 线，
            #   去问只会多一条"该日无 K 线"的空返回 ⇒ 被记成 `empty_real` 假红。
            if _halted_codes:
                _miss = [c for c in _miss if c not in _halted_codes]
            _miss2 = [c for c in _miss if c not in pulled][:max(0, a.fallback_max)]
            if _miss2:
                print(f"  ...主备切换 ③ 东财 push2his（**非腾讯族**）：最多补 {len(_miss2)} 只、"
                      f"最小间隔 {a.em_pause}s ⇒ 预计 {len(_miss2) * a.em_pause / 60:.1f} 分钟")
            _em_ok = _em_bad = 0
            for _c in _miss2:
                _t1 = time.time()
                try:
                    _b = fetch_day_em(_c, end)
                except Exception as _e:                                # noqa: BLE001
                    fails.append((_c, "em-fallback", f"{type(_e).__name__}: {str(_e)[:80]}"))
                    _em_bad += 1
                    _b = None
                if _b:
                    pulled[_c] = _b
                    srcs[_c] = "em"
                    _em_ok += 1
                elif _b is not None:
                    empties.append((_c, "em-fallback", "东财该日无 K 线"))
                _dt = time.time() - _t1
                if _dt < a.em_pause:
                    time.sleep(a.em_pause - _dt)
            if _miss2:
                print(f"  ...东财兜底：补入 {_em_ok} 只 / 失败 {_em_bad} 只"
                      f"；仍缺 {len([c for c in _miss if c not in pulled])} 只 ⇒ 下一轮/次晨累计")
        for _c in list(pulled):
            srcs.setdefault(_c, "tx")
        _gate["src_mix"] = source_mix(srcs)
        if _gate["src_mix"]:
            print(f"  ...本轮来源构成（逐只可区分）：{_gate['src_mix']}")

    # phase 2：qfq —— 只对"本轮轮转槽位内"或"bfq 窗口出现大阶跃（份额折算量级）"的标的发
    _cand = []
    if not a.no_factor and not _ABORTED[0] and a.day_source == "tx":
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
        _ABORTED[0], _n_un = drain_jobs(
            [(c, (lambda x: fetch_qfq_recent(x, n_bars))) for c in _cand],
            qfq_map, workers=a.workers, tag="qfq", fails=fails, empties=empties)
        _UNREACHED[0] += _n_un
    # ── phase 1c：**熔断自动兜底**（DEF-20261104-01 ② / 老板 2026-11-18 派单 A）────────
    #    现场（2026-11-18 17:00 ⑥c）：全池只取到 789 只就被"三台源主机全在冷却期"拦下 ⇒
    #    `abort_kind=all_cooling` ⇒ 旧行为"整轮不写盘 + rc=1" ⇒ 事实层当天缺日、
    #    `数据水位` etf FAIL。而**同一天** 20:32 换批次通道（qt.gtimg.cn，**独立配额**）
    #    11 秒就补齐 2,333 只（0 挑战）。⇒ 熔断后自动走这条。
    #    边界严格卡在 `auto_fallback_plan` 的四条：只 tx 默认源 / `--no-fallback` 一票否决 /
    #    只在真熔断（AUTO_FB_KINDS）/ 只补"源侧此刻能服务的那一个 session"。
    #    🔴 兜底成功后的 `_ABORTED[0]=False` **不是"把熔断当没发生"**：它表示"本轮已有可用数据、
    #       该走写盘与当日累计闸门"；熔断原因、冷却期、挑战页计数、来源构成全部照旧留痕
    #       （侧车 `etf_source_health.json` 的 `aborted`/`auto_fallback`/`source_mix`）。
    #    ⚠️ 兜底后**不重跑 phase 2（qfq）**：tx 主机仍在冷却，再打只会二度熔断；因子轮转
    #       留给下一轮/次晨。写盘时的因子自愈修正与 fail-closed 核对**一字未改**。
    #    ⚠️ 兜底一行都没补进来 ⇒ **仍按熔断收口**（rc=1、不写盘），绝不带病写盘。
    _miss_fb = [c for c in codes if c not in pulled]
    _af_plan = auto_fallback_plan(_ABORT_KIND[0], a.day_source, a.no_fallback, end, len(_miss_fb))
    if _af_plan:
        print(f"  ...**熔断自动兜底**：tx {_ABORT_KIND[0]} ⇒ 改用批次通道 qt.gtimg.cn 补 "
              f"{end} 当日 bar（待补 {len(_miss_fb)} 只 / 一次 {BATCH_CHUNK} 只 / 独立配额）")
        _af_t0 = time.time()
        _afst = drain_batch_fallback(_miss_fb, end, pulled, srcs, _halted_codes, empties, fails)
        _AF = {"from": "tx", "to": "batch", "reason": _ABORT_KIND[0], "day": end,
               "ok": bool(_afst["rows"]),
               "requested": _afst["requested"], "pulled": _afst["rows"],
               "parsed": _afst["parsed"], "skipped_date": _afst["skipped_date"],
               "skipped_open": _afst["skipped_open"], "halted": _afst["halted"],
               "bad": _afst["bad"], "fallback_s": _afst["seconds"],
               "aborted_at_s": round(_af_t0 - t0, 1)}
        if _afst["rows"]:
            _ABORTED[0] = False
            print(f"  ✅ tx 熔断 ⇒ **已用批次通道补当日 bar（{_afst['rows']} 只）**；"
                  f"血缘逐只记 `srcs=batch`（原始层 `bq` 槽位）⇒ 继续走当日累计闸门与写盘")
        else:
            print(f"  ⚠️ 自动兜底也没取到（补入 0 只：源侧回 {_afst['parsed']} 行 / 日期闸挡 "
                  f"{_afst['skipped_date']} / 未收盘挡 {_afst['skipped_open']} / 停牌 "
                  f"{_afst['halted']}）⇒ **仍按熔断收口**（rc=1、不写盘）", file=sys.stderr)
    # 🔴 2026-11-20（老板批：**只改归类，不改门槛**）：按最终态回收"已被解释"的尾码。
    #    现场 2026-11-19：熔断那刻正在飞的那 1 只（tx 三台主机全冷却 ⇒ 501）记进 `fails`，
    #    同轮批次兜底已把它补到 bar（159519.SZ / 165516.SZ 当日 bar 就在事实层里），或源侧
    #    明说当日无成交（160515.SZ ⇒ `halted_codes`）—— 却仍被算成"失败标的" ⇒ rc=1。
    #    回收后 `fails` 只剩**真失败**（既没取到也没判停牌）⇒ 覆盖率闸门/空返回三桶/日期闸/
    #    熔断阈值一律不动（负例化身：删掉下面这行回收 ⇒ 自检 ㉑a / ㉑b 变红）。
    fails, _recycled = reconcile_fails(fails, pulled_codes=set(pulled),
                                       halted_codes=_halted_codes)
    if _recycled:
        _n_rec_f = sum(1 for x in _recycled if x["reason"] == "fetched")
        print(f"  ♻ 回收 {len(_recycled)} 个已解释尾码（fetched {_n_rec_f} / "
              f"halted {len(_recycled) - _n_rec_f}）："
              + "、".join(f"{x['code']}({x['reason']})" for x in _recycled[:8])
              + ("…" if len(_recycled) > 8 else ""))
    n_fail_codes = len({c for c, *_ in fails})
    n_empty_codes = len({c for c, *_ in empties})
    if _ABORTED[0]:
        # 熔断后**不写盘**（半个池子的数据比没有更坏：会被当成"今天就这样"）
        _fb = fail_buckets(fails)
        _lefts = sorted(float((_HOSTS.get(host_of(u)) or {}).get("cool_until") or 0) - time.time()
                        for u in GWS)
        _left_min = max(0.0, _lefts[0]) / 60 if _lefts else 0.0
        # 🔴 2026-11-06：收口文案必须同时报出「**未取到 N 只**」与「三台主机全冷却」——
        #    旧文案只报"失败 2 只"，把 1,316 只从未发请求藏成了假象（见 drain_jobs docstring）。
        print(abort_report(_ABORT_KIND[0], len(pulled), _UNREACHED[0],
                           chal_hosts=_CHAL_HOST or _fb["hosts"], cool_left_min=_left_min,
                           challenges=_CHAL["n"])
              + f"（断点续传已回收 {_REPLAY['hits']} 次响应；失败 {n_fail_codes} 只）"
              f"\n   失败标的代码：{_fb['codes'][:60]}{'…' if len(_fb['codes']) > 60 else ''}"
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
                "reused_from_raw": _REPLAY["hits"], "unreached": _UNREACHED[0],
                "challenges": _CHAL["n"], "challenge_hosts": dict(_CHAL_HOST),
                "challenge_status": dict(_CHAL_STATUS),
                "fail_codes": _fb["codes"][:200], "fail_reasons": _fb["reasons"],
                "fails_recycled": _recycled, "fails_remaining": len(fails),
                "cool_left_min": round(_left_min, 1),
                # 🆕 2026-11-18：兜底**尝试过但没补进任何一只**时，这里带着 ok=false 留痕
                #   （0 只 ⇒ 熔断语义不变：仍然 rc=1、不写盘）
                "auto_fallback": _AF,
                "seconds": round(time.time() - t0, 1), "ok": False,
            }, ensure_ascii=False))
        # 🔴 熔断轮也必须写出**可判的**当日累计读数（2026-11-19；DEF-20261104-01 ③）：
        #    E8 取 frac 的口径 = 侧车的 `cum_frac`，而旧版这里 `_gate` 还是默认值
        #    （`denom=0 / cum_frac=1.0`）⇒ "连续两天熔断"被判成"不可判定" ⇒ 该闸门对
        #    它本该抓的失效模式恰好失明（2026-11-17 / 11-18 两轮熔断实测就是这样）。
        #    只补读数：仍然 rc=1、仍然不写盘（立刻 `_chk_health(1, aborted=True)`）。
        _gate.update(gate_snapshot(pulled, codes,
                                   fact_day_symbols(con, glob, end) & set(codes),
                                   gate_denom(codes, head, empty_cutoff), end))
        _gate["src_mix"] = source_mix(srcs)
        print(f"  熔断轮源侧读数（供 ETF质检 E8 判「连续低」）：当日累计 {_gate['cum']} / "
              f"{_gate['denom']} 只 = {min(_gate['frac'], 1.0):.1%}"
              + ("（< 90% ⇒ 本日计低成功率日）" if _gate["frac"] < MIN_SUCCESS_FRAC else ""),
              file=sys.stderr)
        # 侧车里的 `rc` = **进程退出码**：本路径 `return 1` ⇒ 这里必须写 1。
        # 旧值写 0 造成"侧车说 rc=0、机械记 FAIL"的自相矛盾（2026-11-04 那批记录就是这样）。
        _chk_health(1, aborted=True)
        return 1
    # 🔴 空返回**必须分类**（A-02）：有近期行情却拉不到 = 真异常（计失败 ⇒ rc≠0）；
    # 长期无数据的死码单列，免得每天一批固定假红（见 classify_empty 的 docstring）。
    empty_real, empty_dead, empty_never = classify_empty({c for c, _, _ in empties},
                                                          {k: v[0] for k, v in head.items()},
                                                          empty_cutoff)
    # 回看起点比近端窗口更早 ⇒ 补一次区间拉取（罕见：--since 超过 ~1 年）
    # 🔴 `--day-source batch|em` 只取 `end` 一天 ⇒ `b[0][0] == end` 恒成立，旧条件会给它们
    #    补一次 `start~end`（含 end）的区间 ⇒ 同一 (code,date) 两行 ⇒ 行数守卫拒写整轮
    #    （2026-11-12 实测：388,279 − 72 + 72 ≠ 388,282 ⇒ rc=1 未落盘）。区间回补只对 tx 成立。
    older = older_range_codes(pulled, start, a.day_source, srcs)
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
        # 同上：零产出轮也要留下可判读数（frac=0 ⇒ E8 计低成功率日），别写默认 `denom=0`
        _gate.update(gate_snapshot(pulled, codes,
                                   fact_day_symbols(con, glob, end) & set(codes),
                                   gate_denom(codes, head, empty_cutoff), end))
        _gate["src_mix"] = source_mix(srcs)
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
    if _halted_codes:
        print(f"  注：批次通道报 **停牌/无成交** {len(_halted_codes)} 只（源侧明说当日没有成交 ⇒ "
              f"不产 bar、**不计缺、不计 rc**）：{sorted(_halted_codes)[:10]}")

    # ── 当日累计闸门（老板 2026-11-11 批 A，**取代** 单轮 90% 口径）────────────────
    #    原口径（DEF-20261026-28 ③）= **本轮**取到 / 分母 < 90% ⇒ 整轮不写事实层。
    #    现场证明它在"源侧单日 ~1e3 次预算"下**永远红**：全池 2,695 只需要 2,695 次请求，
    #    一轮打不完 ⇒ 每天 rc=1、事实层天天缺日（DEF-20261106-01）。
    #    新口径：分母不变，分子 = **当日累计**（本轮目标日取到 ∪ 事实层该日已有）⇒
    #      · 单轮不足**不再单独判红**；**当日累计**仍 < 90% ⇒ rc=1（供 15:15 重试/次晨 b1 累计）；
    #      · **数据照写**：不写就永远累计不起来（跨轮累计的前提）；
    #      · 可见性不放宽：抓到"某日只剩 3 只"的是 ETF质检 E6（按**日**判，与本闸门同锚点）。
    #    分母口径（2026-11-14 修，与 `--dry-run` 对齐）：**近期有行情的标的数**
    #      = len(codes) − 死码(head < cutoff) − 从无历史(名录有、行情一行都没有)。
    #      🔴 旧写法扣的是"**本轮被请求且空返回**的 dead/never"（`empty_dead`/`empty_never`）
    #      ⇒ 经原始层重放拿到**旧字节**的长期无数据码根本不进 `empties`、却留在分母里
    #      ⇒ 分母虚高（实测 2026-11-13：2,263 vs dry-run 的 1,979，虚 284；同日 85.9%
    #      假红的主因之一）。分子（当日累计）一只没多，换的只是"本该能取到的那批"。
    #      ⚠️ fail-closed：事实层读不到 head ⇒ **一个都不扣**（分母 = 全池 ⇒ 只会更严）。
    _denom_legacy = len(codes) - len(empty_dead) - len(empty_never)
    _denom = gate_denom(codes, head, empty_cutoff)
    _have_all = fact_day_symbols(con, glob, end)
    # 并集只在**本轮标的集合内**取（`--codes 30` 手选轮不该把全池历史行算成「今日已有」）
    _have_today = _have_all & set(codes)
    # 与熔断收口 / 零产出收口**同一份口径**（gate_snapshot）：三处各写一套 ⇒ 侧车读数各判各的
    _snap = gate_snapshot(pulled, codes, _have_today, _denom, end)
    _today_n = int(_snap["today"])
    _gate_blocked, _cum_frac, _cum = bool(_snap["blocked"]), float(_snap["frac"]), int(_snap["cum"])
    _target = int(MIN_SUCCESS_FRAC * _denom + 0.999999) if _denom > 0 else 0   # ceil(0.9×分母)
    _need_more = max(0, _target - _cum)
    _gate.update(_snap)
    # 🔴 **无条件**重算来源构成：phase 1b 只在"有待取标的"时执行 ⇒ 全重放轮（0 请求）原来会记成
    #    `src_mix={}`（2026-11-12 实测：40 只全 raw 重放的轮次侧车里是空字典）。四个分支都记过 srcs。
    _gate["src_mix"] = source_mix(srcs)
    print(f"  当日累计覆盖率（{end}）：本轮取到 {_today_n} 只 / 当日累计 {_cum} / {_denom} 只"
          f" = {min(_cum_frac, 1.0):.1%}（事实层已有 {len(_have_today)} 只，全池 {len(_have_all)}）| 还差 {_need_more} 只才到 "
          f"{MIN_SUCCESS_FRAC:.0%}"
          + (f"｜分母口径：旧 {_denom_legacy} ⇒ 新 {_denom}（扣无近期行情的死码/无历史码）"
             if _denom != _denom_legacy else "")
          + (f"｜批次通道报停牌/无成交 {len(_halted_codes)} 只（**不计缺**，不产 bar）"
             if _halted_codes else ""))
    if _gate_blocked:
        _fb = fail_buckets(fails)
        print(f"⚠️ **当日累计 {min(_cum_frac, 1.0):.1%} < {MIN_SUCCESS_FRAC:.0%}** ⇒ 本轮记 FAIL（rc=1）："
              f"单轮不足不单独判红，数据**照写**，下一轮/次晨从事实层累计。\n"
              f"   本轮取到 {_today_n} 只 / 当日累计 {_cum} / 还差 {_need_more} 只；"
              f"未取到 {_UNREACHED[0]} 只（熔断取消）；失败 {n_fail_codes} 只；空返回 {n_empty_codes} 只\n"
              f"   失败标的代码：{_fb['codes'][:60]}{'…' if len(_fb['codes']) > 60 else ''}\n"
              f"   失败原因计数：{_fb['reasons']} | 主机 {_fb['hosts']} | 状态 {_fb['status']}\n"
              f"   来源构成：{_gate['src_mix']}（raw=原始层重放 / tx=腾讯 / batch=批次行情 / em=东财）\n"
              f"   本条判据 = 老板 2026-11-11 批 A（阈值 `MIN_SUCCESS_FRAC` 由 `--self-test` ⑦f 钉住，"
              f"**不许调低**）；该日只数仍 <90%×峰值时 ETF质检 E6 会判红。", file=sys.stderr)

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
    # 🔴 DEF-20261227-02：中段缺口新行按 exist_adj 判「有没有行」+ 前值顺延（见 build_pull_rows）。
    rows = build_pull_rows(pulled, head, events, start, end, _exist_adj, _prev_base)
    print(f"拉取完成：{len(pulled)} 只 | 拉取行 {len(rows):,} | 事件 {n_events} 起"
          f"（窗口内 {n_events_win} 起 / 需修正 {n_need} 起）| 失败标的 {n_fail_codes}")

    if a.dry_run:
        print("--dry-run：不写盘")
        if a.json:
            print(json.dumps({"dry_run": True, "pulled_rows": len(rows), "events": n_events,
                              "events_in_window": n_events_win,
                              "events_to_apply": n_need, "failed_symbols": n_fail_codes,
                              "fails_recycled": _recycled, "fails_remaining": len(fails),
                              "auto_fallback": _AF, "source_mix": _gate["src_mix"]},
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
        # ── 自愈修正表（**必须先于 ny 建**，理由见下面 `ny` 的 DEF-20261108-02 注释）─────
        #    事件比例乘到"事件日及之后"的库内行：adj_factor × Π(ratio of 事件 in [e.d, 该行])
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE mult AS
        SELECT o.ts_code, o.trade_date, product(e.ratio) m
        FROM old o JOIN ev_need e ON e.ts_code = o.ts_code AND e.d <= o.trade_date
        WHERE year(o.trade_date) = {y} GROUP BY 1, 2""")
        n_fix = con.execute("SELECT count(*) FROM mult").fetchone()[0]
        # 本次拉取行：已有行沿用库内因子（只覆盖价量），新行用 k_new
        # 🔴 **DEF-20261108-02（2026-11-08 实测）**：`ny` 原来**不吃** `mult` ⇒ 自愈修正被
        #    "本轮重拉到的同一批行"整个吞掉。现场：512220 修 11-06 折算时，11-06 恰在近端
        #    拉取窗口内（窗口 = end−30d 起的 ~22 个交易日）⇒ 它走 `ny` 分支拿回**旧因子 1.0**，
        #    `kept` 只含窗口外的行（而最新的行一定在窗口内）⇒ "打印因子修正 1 行、实际一行没改"。
        #    这不是只在重跑时发生：事件日的行**永远**在下一轮窗口内 ⇒ 文档里那句"次日自愈"
        #    在原实现下**从来没生效过**（存量事件的因子全部来自 2026-10-11 那次全量重建）。
        #    修法：`ny` 也乘 `mult`（`COALESCE(o.adj_factor, p.k_new) * COALESCE(m.m, 1.0)`）。
        #    不会重复计：`mult` 只由 `old` 的行生成，新行（o 为空）不在 `mult` 里，其 `k_new`
        #    已经含过事件比例；`kept` 与 `ny` 的行集互斥且各自只乘一次。
        con.execute(ny_sql(y))
        rep = con.execute("SELECT count(*) FROM ny n JOIN old o USING (ts_code, trade_date)").fetchone()[0]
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
        # 🔴 2026-12-27（DEF-20261227-02）：**写出的行因子不许为 NULL** —— fail-closed 拒绝落盘。
        #    旧现场：中段缺口新行 k_new=NULL ⇒ `COALESCE(o.adj_factor, p.k_new)` 两边 NULL ⇒
        #    adj_factor/close_adj 全空静默写进事实层（12-16/17 有 203 只×2 天，E6 只数 ts_code 看不见）。
        #    负例化身：把 build_pull_rows 的缺口分支改回 k=None ⇒ 自检 ㉒c 变红（本条也会抛）。
        n_null_ny = con.execute("SELECT count(*) FROM ny WHERE adj_factor IS NULL").fetchone()[0]
        if n_null_ny:
            raise SystemExit(
                f"写出行因子为空 {n_null_ny:,} 行（{y}）：拒绝落盘（DEF-20261227-02；"
                f"中段缺口新行必须有 k_new —— 看 build_pull_rows 的 exist_adj 分支）")
        # 🔴 **fail-closed：自愈修正必须真的落进文件**（DEF-20261108-02 的判据化）——
        #    "打印了因子修正 N 行"≠"改到了"。逐行核对 `mult` 声称要改的每一行：
        #    出文件的 adj_factor 必须等于 `old.adj_factor × m`，差 1 行就**拒绝落盘**。
        if n_fix:
            con.execute(f"""CREATE OR REPLACE TEMP TABLE exp AS
                SELECT o.ts_code, o.trade_date, o.adj_factor * m.m AS f
                FROM old o JOIN mult m USING (ts_code, trade_date)""")
            _bad_fix = con.execute(f"""
                SELECT count(*) FROM read_parquet('{(TMP / f'{y}.parquet').as_posix()}') n
                JOIN exp e USING (ts_code, trade_date) WHERE abs(n.adj_factor - e.f) > 1e-9""").fetchone()[0]
            if _bad_fix:
                raise SystemExit(f"因子修正未落盘 {y}：{_bad_fix:,} 行 adj_factor 与期望不符，拒绝落盘")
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
    bad = bool(n_fail_codes or empty_real or _gate["blocked"])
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
            # 🆕 2026-11-20（老板批：只改归类不改门槛）：本轮被回收的"已解释尾码"与回收后
            #   的**真失败**数。`fails_recycled` = [{code, reason=fetched|halted}]；
            #   `fails_remaining` = 回收后仍在 `fails` 的条数（= `failed_symbols` 的去重源）。
            "fails_recycled": _recycled, "fails_remaining": len(fails),
            "fail_codes": _fb["codes"], "fail_hosts": _fb["hosts"],
            "fail_status": _fb["status"], "fail_reasons": _fb["reasons"],
            "challenges": _CHAL["n"], "challenge_hosts": dict(_CHAL_HOST),
            "challenge_status": dict(_CHAL_STATUS), "challenge_samples": _CHAL_SAMPLE[:3],
            "reused_from_raw": _REPLAY["hits"],
            "factor_cadence": a.factor_cadence,
            "qfq_scheduled": 0 if a.no_factor else len(sched),
            "empty_symbols": n_empty_codes, "empty_anomaly": empty_real[:20],
            "empty_no_data": empty_dead[:20], "empty_never": empty_never[:20], "empties": empties[:20],
            # 批次通道报"停牌/无成交"的票（**不是缺数据**：不产 bar、不计 rc、不进空返回三桶）
            "empty_halted": sorted(_halted_codes)[:50], "empty_halted_n": len(_halted_codes),
            "raw_layer": {"domain": "etf", "root": str(RAW_ROOT / "etf"), "ok": _RAW_OK,
                          "enabled": bool(_RAW_OK and not DRY[0]), "err": _RAW_ERR},
            "broken_points": broken, "ledger": ledger,
            "denom": _gate["denom"], "have_today": _gate["have_today"],
            "cum": _gate["cum"], "cum_frac": _gate["frac"],
            "gate_blocked": _gate["blocked"], "source_mix": dict(_gate["src_mix"]),
            # 🆕 2026-11-18：熔断后自动换批次通道的那一次（None = 本轮没熔断/没兜底）。
            #   同时带 `ok`/`pulled`/`reason`/`aborted_at_s`：自动化据此分得清
            #   "tx 一路跑通"、"tx 熔断但已用 batch 补齐"、"熔断且兜底也失败（rc=1）"。
            "auto_fallback": _AF,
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
      · 当日累计闸门改回"只算本轮" ⇒ ⑦b/⑦c FAIL（DEF-20261106-01 的永远红）；
      · 闸门阈值调低（`MIN_SUCCESS_FRAC` < 0.9）⇒ ⑦/⑦a FAIL（DEF-20261026-28 ③）；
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

    # ── ⑦ 当日累计覆盖率闸门（老板 2026-11-11 批 A，**取代**单轮 90%）────────────────
    #   负例化身 ①：把 `daily_cumulative_gate` 改回"只算本轮"（`cum = len(set(pulled_codes))`）
    #                ⇒ ⑦b/⑦c 立刻 FAIL（那就退回 DEF-20261106-01 的永远红）；
    #   负例化身 ②：把 `MIN_SUCCESS_FRAC` 调到 0.001 ⇒ ⑦/⑦a 立刻 FAIL（零星几只也能过）。
    _b, _f, _c = daily_cumulative_gate({f"S{i}" for i in range(3)}, set(), 2515)
    ck(f"⑦ 现场形态 本轮 3/2515 = {_f:.2%}、当日累计 3 ⇒ **尚未达标**（10-20~10-23 那 4 天）", _b)
    _b, _f, _c = daily_cumulative_gate({f"S{i}" for i in range(4)}, set(), 2000)
    ck(f"⑦a 本轮 4/2000 = {_f:.2%} ⇒ 仍未达标（「零星几只」不是成功）", _b)
    _b, _f, _c = daily_cumulative_gate({f"A{i}" for i in range(1314)},
                                       {f"B{i}" for i in range(1100)}, 2632)
    ck(f"⑦b **跨轮累计**：本轮 1,314 + 历史 1,100 = {_c}/2,632 = {_f:.1%} ⇒ **达标**"
       f"（旧单轮口径这里 49.9% 直接判红 ⇒ 正是 DEF-20261106-01 的成因）", not _b)
    _b, _f, _c = daily_cumulative_gate({f"A{i}" for i in range(2000)},
                                       {f"A{i}" for i in range(2000)}, 2632)
    ck(f"⑦c 本轮与历史**同一批标的**只算一次（并集语义）⇒ 累计 {_c} = 2,000（76.0% ⇒ 不达标）",
       _c == 2000 and _b)
    _b, _f, _c = daily_cumulative_gate({"a", "b", "c"}, set(), 3)
    ck("⑦d 显式小样本（`--codes` 手选 3 只、全成功）⇒ 达标", not _b)
    _b, _f, _c = daily_cumulative_gate(set(), set(), 0)
    ck("⑦e 分母 ≤0（名录/事实层本身坏了）⇒ 不判红，交别的判据报", not _b)
    ck(f"⑦f 阈值没被放宽（MIN_SUCCESS_FRAC={MIN_SUCCESS_FRAC} ≥ 0.9）", MIN_SUCCESS_FRAC >= 0.9)
    # ⑦j/⑦k（DEF-20261103-02 ③，2026-12-01）：**熔断 / 部分成功闸门的收口必须点名失败标的代码**。
    #    出单现场：每晚只差 7~9 只，但**一个代码都拿不到**（只有计数）⇒ 无法判断是标的问题还是主机问题
    #    （本单 §③ 的验收判据）。
    #    负例化身：① 把 `fail_buckets` 的 `codes` 从返回值删掉 ⇒ ⑦j 红；
    #              ② 删掉任一收口里的「失败标的代码：」行 ⇒ ⑦k 红。
    _fbf = fail_buckets([("510880.SH", "challenge", "HTTP 501（web.ifzq.gtimg.cn）",
                         "web.ifzq.gtimg.cn", 501),
                         ("159519.SZ", "http", "HTTP 502"),
                         ("510880.SH", "challenge", "x")])
    ck("⑦j fail_buckets 点名失败标的（去重+排序）+ 主机/状态/原因分桶",
       _fbf["codes"] == ["159519.SZ", "510880.SH"]
       and _fbf["hosts"].get("web.ifzq.gtimg.cn") == 1
       and _fbf["status"].get("501") == 1 and _fbf["status"].get("502") == 1)
    # ⚠️ 只在 `def _selftest(` **之前**数：否则本条自己的字面量会把计数刷上去 ⇒ 恒绿（首版踩到）。
    _own_src = open(__file__, encoding="utf-8").read()
    _prod_src = _own_src.split("def _selftest(")[0]
    ck("⑦k 两个收口（熔断 / 部分成功闸门）都把**标的代码**打进输出"
       "（删任一行 ⇒ 本条红）", _prod_src.count("失败标的代码：{_fb['codes']") >= 2)
    # ⑦g 来源可区分（老板批 A 的"主备切换要能在判据里区分来源"）：四类槽位必须都在，未知槽位单列
    _mix = source_mix({"a": "tx", "b": "em", "c": "batch", "d": "raw", "e": "zzz"})
    ck(f"⑦g 来源构成可区分且未知槽位单列：{_mix} ⇒ tx/em/batch/raw 各 1 + unknown 1",
       _mix == {"raw": 1, "tx": 1, "batch": 1, "em": 1, "unknown": 1})
    ck(f"⑦h 来源槽位白名单没被扩成「什么都并进 tx」（SRC_SLOTS={SRC_SLOTS}）",
       SRC_SLOTS == ("raw", "tx", "batch", "em"))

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

    # ── ⑫ 熔断信号必须**参与判定**（2026-11-06，`return aborted` 回归）────────────────
    #   负例化身：把 `drain_jobs` 的 `return` 去掉（2026-11-05 的实际事故形态，恒返回 None）
    #   ⇒ ⑫ 立刻 FAIL；把 `unreached` 计数去掉 ⇒ ⑫a FAIL；把收口文案里的"未取到 N 只"
    #   删掉 ⇒ ⑫b FAIL（那就退回"只报失败 2 只、把 1,316 只藏起来"的旧姿态）。
    _save_h = dict(_HOSTS)
    try:
        _HOSTS.clear()
        for _u in GWS:                    # 三台全在冷却期 ⇒ host_pick() 返回 None
            _HOSTS[host_of(_u)] = {"cool_until": time.time() + 600, "ok": 0, "chal": 1}

        def _boom(_c):                    # 每只都抛主机级故障
            raise SourceChallenge("三台都挡", host=host_of(GWS[0]), status=501, body_head="<html>")

        _fails, _empties, _sink = [], [], {}
        _jobs = [(f"C{i}", _boom) for i in range(6)]
        _res = drain_jobs(_jobs, _sink, workers=2, tag="t", fails=_fails, empties=_empties)
        _ab, _un = _res
        ck(f"⑫ 三台全冷却 + 主机级失败 ⇒ `drain_jobs` 返回 **True** 且报出没拿到结果的只数"
           f"（返回 {_res!r}；旧实现恒 None ⇒ 本行必红）",
           _ab is True and 0 < _un <= len(_jobs))
        ck(f"⑫a 「没拿到结果」的只数进账（未取到 {_un} / 提交 {len(_jobs)}）且**不是 0**",
           _un > 0)
        # 不熔断的正常轮次：不许误报中止、也不许有"未取到"
        _HOSTS.clear()
        _ab2, _un2 = drain_jobs([("C1", lambda c: [["2026-11-05", 1, 1, 1, 1, 1]])],
                                {}, workers=1, tag="t", fails=[], empties=[])
        ck(f"⑫a' 健康轮次 ⇒ (False, 0)，不误报中止（实得 {(_ab2, _un2)!r}）",
           _ab2 is False and _un2 == 0)
        _msg = abort_report("all_cooling", 1314, 1316, cool_left_min=25)
        ck(f"⑫b 熔断收口必须同时点名「三台主机全冷却」与「未取到 1,316 只」"
           f"（{_msg.splitlines()[0][:88]}）",
           "冷却" in _msg and "未取到 1316 只" in _msg)
        _msg2 = abort_report("challenges", 900, 40, cool_left_min=0)
        ck("⑫b' 挑战页型熔断的文案与「全冷却」型可区分", "挑战页累计" in _msg2 and "冷却期" not in _msg2)
        _msg3 = abort_report("all_cooling", 0, 2, challenges=3)
        ck("⑫b'' 「本轮自己打出的挑战页把三台打进冷却」与「上一轮遗留窗口」文案必须不同"
           f"（{_msg3.splitlines()[0][:60]}…）",
           "本轮 3 次挑战页" in _msg3 and "都没打出来" not in _msg3)
    finally:
        _HOSTS.clear()
        _HOSTS.update(_save_h)

    # ── ⑫c `--end` 缺省值 = 最近一个**已收盘**交易日（2026-11-06）────────────────────
    #   负例化身：改回 `end = 今天` ⇒ ⑫c/⑫c' FAIL —— 03:30 那轮会把全池 2,695 只重拉一遍
    #   （原始层里躺着昨天刚落的同一批字节却判"不够新"）⇒ b1 连 4 天 rc=1 的成因之一。
    _d = datetime.datetime(2026, 11, 6, 10, 20)          # 周五盘中
    ck(f"⑫c 盘中（10:20）⇒ 目标日回退到上一个交易日 {default_end(_d)}",
       default_end(_d) == "2026-11-05")
    _d = datetime.datetime(2026, 11, 6, 17, 0)           # 周五收盘后
    ck(f"⑫c' 收盘后（17:00）⇒ 目标日 = 今天 {default_end(_d)}（⑥c 语义不变）",
       default_end(_d) == "2026-11-06")
    _d = datetime.datetime(2026, 11, 8, 9, 0)            # 周日
    ck(f"⑫c'' 周末 ⇒ 回退到周五 {default_end(_d)}（周日没有 K 线，别白拉一轮）",
       default_end(_d) == "2026-11-06")

    # ── ⑫d 补拉命令必须**钉住目标日**（2026-11-15；现场 = b1 的 etf 步连红）───────────
    #   现场：`原始层规则.BACKFILL["etf"]` 走 `--day-source batch` 却漏了 `--end`
    #   ⇒ 撞上下面的 fail-closed 守卫 ⇒ 每晚 0.4s 直接 `return 2`，原始层 etf **一天都没补上**
    #   （`机械_rawbackfill_20261115-033002.json` b1 原文：`etf 26528→26528 +0 0.4s rc=2`）。
    #   负例化身：① 把规则里那个 `--end` 删掉 ⇒ ⑫d FAIL；② 把守卫的 `and not a.end`
    #   放宽成"自己猜一个日"⇒ ⑫d' 的**负例控制**立刻 FAIL（它要求无 `--end` 必须被拒）。
    try:
        # ⚠️ 这里**不再**插 `sys.path`（2026-11-16 门禁「跨盘一致性 D1」红过）：模块头已用
        #   `__file__` 推仓根插过同一条路径（见模块头 `_sys_p.path.insert` 那行），
        #   此处再写绝对盘符只会多一处跨盘字面量（换盘/异机恢复时还指错树）。
        import 原始层规则 as _RULES4                            # noqa: PLC0415
        _cmd4 = list(_RULES4.BACKFILL["etf"]["cmd"])[2:]        # 丢掉 `{PY}` 与脚本路径（parse_args 吃的是 argv[1:]）
        _ap4 = build_parser()

        def _guard_ok(argv: list[str]) -> bool:
            """生产守卫的**谓词本身**（与 `main()` 里那段 fail-closed 判据同义）：
            `--day-source != tx` ⇒ 必须同时给 `--end`。"""
            _a4 = _ap4.parse_args(argv)
            return not (_a4.day_source != "tx" and not _a4.end)

        ck(f"⑫d 规则里的 etf 补拉命令能过守卫（末尾 {_cmd4[-2:]}）", _guard_ok(_cmd4))
        _neg4 = list(_cmd4)
        _i4 = _neg4.index("--end")
        del _neg4[_i4:_i4 + 2]
        ck("⑫d' 负例控制：同一条命令**去掉 --end** ⇒ 必须被判不合格（证明⑫d 会变红）",
           not _guard_ok(_neg4))
        _end4 = (_ap4.parse_args(_cmd4).end or "").strip()
        try:
            _e4d = datetime.date.fromisoformat(_end4)
            _ok4 = (_e4d.weekday() < 5 and 0 <= (datetime.date.today() - _e4d).days <= 14)
        except ValueError:
            _ok4 = False
        ck(f"⑫d'' --end 是**最近的工作日字面值**（{_end4 or '空'}；不是周末、不是超 14 天的僵尸常量）",
           _ok4)
    except Exception as _e4:                                   # noqa: BLE001
        ck(f"⑫d 原始层补拉命令自检可执行（{type(_e4).__name__}: {_e4}）", False)

    # ── ⑬ 盘中落的字节 = 分时快照，**不许当终值**（2026-11-06）────────────────────────
    #   负例化身：把 `if newest == target_end and (not mt or mt < _final_after)` 删掉 ⇒ ⑬ 立刻
    #   FAIL —— 现场后果是"半截 bar 固化进事实层、而且永不真取"（重放永远命中）。
    _tmp3 = pathlib.Path(tempfile.mkdtemp(prefix="etffinal_"))
    try:
        _d3 = _tmp3 / "etf" / "2026-11-06"
        _d3.mkdir(parents=True)
        _body3 = json.dumps({"data": {"sh510880": {"day": [["2026-11-05", 1, 1, 1, 1, 1],
                                                          ["2026-11-06", 1, 1.1, 1, 1, 7]]}}})
        _f3 = _d3 / "510880.SH.day.bfq.____42.gz"
        _f3.write_bytes(gzip.compress(_body3.encode("utf-8")))
        _save_root3 = globals()["RAW_ROOT"]
        globals()["RAW_ROOT"] = _tmp3
        try:
            _close = _close_epoch("2026-11-06")          # 该日 15:30 的本地 epoch
            os.utime(_f3, (_close - 3 * 3600,) * 2)      # 12:30 落盘 = 盘中快照
            _idx3 = _replay_index(8)
            _b3, _ = replay_bars(_idx3, "510880.SH", "bfq", "2026-11-06")
            ck("⑬ 盘中（12:30）落的 11-06 字节 ⇒ **不许**当终值重放"
               f"（拿到 {0 if _b3 is None else len(_b3)} 根；应为 0）", _b3 is None)
            os.utime(_f3, (_close + 3600,) * 2)          # 16:30 落盘 = 收盘后
            _idx3 = _replay_index(8)
            _b3b, _src3 = replay_bars(_idx3, "510880.SH", "bfq", "2026-11-06")
            ck(f"⑬b 收盘后（16:30）落的同一份字节 ⇒ 正常重放（{0 if not _b3b else len(_b3b)} 根，"
               f"{_src3}）", bool(_b3b) and len(_b3b) == 2)
            _b3c, _ = replay_bars(_idx3, "510880.SH", "bfq", "2026-11-05")
            ck("⑬c 目标日更早（11-05）⇒ ④ 判据不误伤（照旧可重放）", bool(_b3c))
        finally:
            globals()["RAW_ROOT"] = _save_root3
    finally:
        shutil.rmtree(_tmp3, ignore_errors=True)

    # ── ⑭ 批次行情解析的三道闸（2026-11-06，`--day-source batch` 的地基）──────────────
    #   负例化身：删掉日期闸 ⇒ ⑭b FAIL（半截/跨日快照会被写进目标日）；删掉停牌闸 ⇒ ⑭c FAIL
    #   （事实层凭空多出"量=0 的行"）；把 `len(f) < 35` 去掉 ⇒ ⑭d FAIL（残缺值被当 0 算）。
    def _bline(key, close_, open_, vol, ts, high, low, n=88):
        f = ["0"] * n
        f[3], f[4], f[5], f[6] = str(close_), "0", str(open_), str(vol)
        f[30], f[33], f[34] = str(ts), str(high), str(low)
        return f'v_{key}="' + "~".join(f) + '";'

    _txt = "\n".join([
        _bline("sh510300", 4.133, 4.113, 6862058, 20261106150001, 4.148, 4.095),   # 正常
        _bline("sz159915", 2.496, 2.485, 33420781, 20261105235959, 2.524, 2.465),  # 真跨日（前一日）
        _bline("sh510880", 3.4, 3.41, 0, 20261106150001, 3.42, 3.39),              # 停牌（量 0）
        'v_sh588200="1~x~588200~0.8";',                                            # 残缺
        _bline("sh512100", 2.6, 2.59, 100, 20261106150001, 2.5, 2.61),             # 高 < 低（不自洽）
    ])
    _bars14, _st14 = parse_batch(_txt, "2026-11-06", today="2026-11-06",
                                 now=datetime.datetime(2026, 11, 6, 17, 0))
    ck(f"⑭ 正常行成 bar 且形态与腾讯同构 [日,开,收,高,低,量手]（{_bars14.get('510300.SH')}）",
       _bars14.get("510300.SH") == [["2026-11-06", 4.113, 4.133, 4.148, 4.095, 6862058.0]])
    ck(f"⑭a 只收当日：rows={_st14['rows']}（应 1）", _st14["rows"] == 1)
    ck(f"⑭b 日期闸：前一日快照被挡下 skipped_date={_st14['skipped_date']}（应 1）",
       _st14["skipped_date"] == 1 and "159915.SZ" not in _bars14)
    _o, _so = parse_batch(_bline("sh510300", 4.1, 4.1, 100, 20261106100000, 4.12, 4.09),
                          "2026-11-06", today="2026-11-06",
                          now=datetime.datetime(2026, 11, 6, 10, 0))
    ck(f"⑭b' 目标日=今天且时间戳 HHMM<15:30（盘中快照）⇒ 也不收"
       f"（skipped_open={_so['skipped_open']}，rows={_so['rows']}）",
       _so["skipped_open"] == 1 and _so["rows"] == 0 and not _o)
    ck(f"⑭c 停牌闸：量=0 不产行 halted={_st14['halted']}（应 1）；代码**留名**"
       f"（halted_codes={_st14.get('halted_codes')}，应 ['510880.SH']）；不在结果里",
       _st14["halted"] == 1 and _st14.get("halted_codes") == ["510880.SH"]
       and "510880.SH" not in _bars14)
    ck(f"⑭d 字段闸：残缺/高<低 各计 bad（bad={_st14['bad']}，应 2）", _st14["bad"] == 2)
    ck("⑭e 批次源落原始层的槽位是 bq（与 bfq/qfq/em 都分开，不会被 replay_bars 命中）",
       BATCH_FQ == "bq" and raw_ident("510300.SH", BATCH_FQ, "2026-11-06", "2026-11-06", 1)
       == "510300.SH.day.bq.2026-11-06_2026-11-06_1")
    ck(f"⑭f 换源开关出厂**默认关闭**：DAY_SOURCE_DEFAULT={DAY_SOURCE_DEFAULT!r}（必须 tx）"
       f"⇒ 不显式传 --day-source 时 17:00 那轮行为一个字不变", DAY_SOURCE_DEFAULT == "tx")

    # ── ⑲ 「停牌 ≠ 缺」+ 分母口径（2026-11-14：b1 的 etf 步连红、85.9% 假红的主因）────────
    #   负例化身：`batch_empties` 不排除停牌码 ⇒ ⑲b FAIL（实测 2026-11-13 那 36 只停牌票会
    #   被判成 `empty_real` ⇒ `bad=True` ⇒ rc=1）；分母改回"扣本轮的 empty_dead/empty_never"
    #   ⇒ ⑲a FAIL（经原始层重放拿到旧字节的长期无数据码不进 `empties` ⇒ 分母虚高 284）。
    _ch19 = ["510300.SH", "510880.SH", "159915.SZ", "512100.SH"]
    _bars19 = {"510300.SH": [["2026-11-13", 4.1, 4.2, 4.3, 4.0, 100.0]]}
    _e19 = batch_empties(_ch19, _bars19, ["510880.SH", "512100.SH"])
    ck(f"⑲b 停牌/无成交的票**不进**空返回（empties={_e19}，应只有 159915.SZ）",
       _e19 == ["159915.SZ"])
    _head19 = {"510300.SH": ("2026-11-13", 1.0), "159915.SZ": ("2026-11-12", 1.0),
               "510880.SH": ("2026-11-13", 1.0),
               "OLD.SZ": ("2025-01-02", 1.0), "NEW.SZ": None}
    _codes19 = ["510300.SH", "159915.SZ", "510880.SH", "OLD.SZ", "NEW.SZ"]
    _dn19 = gate_denom(_codes19, _head19, "2026-10-14")
    ck(f"⑲a 分母 = 近期有行情的那批（{_dn19}，应 3 = 5 − 死码 1 − 无历史 1；"
       f"旧口径在重放轮会算成 5 ⇒ 虚高）", _dn19 == 3)
    ck(f"⑲a' 事实层读不到 head ⇒ 一个都不扣（fail-closed："
       f"{gate_denom(_codes19, {}, '2026-10-14')}，应 5）",
       gate_denom(_codes19, {}, "2026-10-14") == 5)

    # ── ⑮ 份额折算闭环（2026-11-08，512220.SH 1:3 拆分）+ B1 源侧降触发 ──────────────
    #   现场（DEF-20261108-01）：512220.SH 2026-11-06 除权（1:3 拆分，权益登记/拆分日 11-05），
    #   bfq 2.749 → 0.872、qfq 0.916 → 0.872（源侧**已按 1/3 复权**，40 根逐根比对全中）
    #   ⇒ r=qfq/bfq 在事件日由 1/3 跳到 1；而 `detect_events` 的 step-fit 要事件后 win(=3) 根
    #   ⇒ 事件日正好是"源侧最新一根"时**恒检不出** ⇒ adj_factor 停在 1.0 ⇒ close_adj 留
    #   −68.3% 假跳空 ⇒ ETF质检 E7 到下一个交易日判红（而 E7 的容忍线只有 1 个交易日）。
    #   负例化身：删掉 `detect_events` 里"尾部阶跃"那段（或 `tail_min` 调到 99）⇒ ⑮a 立刻红。
    _EVDAY = "2026-11-06"
    _days15 = [f"2026-10-{d:02d}" for d in range(1, 21)] + [
        "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", _EVDAY]

    def _mk(pre_ratio, last_ratio, p_before=2.749, p_after=0.872):
        """造一对 (bfq, qfq)：`_EVDAY` 之前比值 `pre_ratio`、当日 `last_ratio`。"""
        _b, _q = [], []
        for _d in _days15:
            _p = p_before if _d < _EVDAY else p_after
            _k = pre_ratio if _d < _EVDAY else last_ratio
            _v = round(_p * _k, 3)
            _b.append([_d, _p, _p, _p, _p, 1])
            _q.append([_d, _v, _v, _v, _v, 1])
        return _b, _q

    _b15, _q15 = _mk(1 / 3, 1.0)                 # 512220 现场形态：除权日 = 最新一根
    _ev15 = detect_events(_b15, _q15)
    ck(f"⑮a 尾部阶跃：最新一根就是除权日（1:3）⇒ **必须检出** {_ev15}"
       f"（旧口径这里是 [] ⇒ 折算永远晚一天，⑥c 下一轮失手就永远补不上）",
       len(_ev15) == 1 and _ev15[0][0] == _EVDAY and abs(_ev15[0][1] - 3.0) < 0.02)
    ck("⑮b 关掉尾部判据（tail_min=99）⇒ 同一份数据 **0 事件**"
       "（证明 ⑮a 是这条规则在扛，不是别的路径顺手捞到的）",
       detect_events(_b15, _q15, tail_min=99.0) == [])
    _b15c2, _q15c2 = _mk(1 / 3, (1 / 3) * 1.05)  # 尾部只有 5%（< EV_TAIL_MIN 15%）
    ck(f"⑮c 尾部单根 5% 比值毛刺 ⇒ 不许判事件（实测 {detect_events(_b15c2, _q15c2)}，"
       f"15% 尾部门槛就是为挡它）", detect_events(_b15c2, _q15c2) == [])
    # ⑮a' 窗口内的经典阶跃（事件后还有 2 根）必须**照旧**检得出来 —— 改动不许把老路弄坏
    _b15w, _q15w = [], []
    for _d in _days15:
        _p = 2.749 if _d < "2026-11-04" else 0.872
        _v = round(_p * (1 / 3 if _d < "2026-11-04" else 1.0), 3)
        _b15w.append([_d, _p, _p, _p, _p, 1])
        _q15w.append([_d, _v, _v, _v, _v, 1])
    _ev15w = detect_events(_b15w, _q15w)
    ck(f"⑮a' 窗口内阶跃（事件后还有 2 根）仍按老路检出 {_ev15w}",
       len(_ev15w) == 1 and _ev15w[0][0] == "2026-11-04" and abs(_ev15w[0][1] - 3.0) < 0.02)
    # ⑮d/⑮e 挑战页**指数退避** + **跨主机软化窗口**（B1；不改任何闸门阈值）
    _rec15: dict = {}
    _seq15, _t15 = [], 1_000_000.0
    for _i in range(6):
        _c15, _e15 = cool_next(_rec15, _t15, base=HOST_COOLDOWN_S)
        _seq15.append(int(_c15))
        _rec15["last_chal"], _rec15["esc"] = _t15, _e15
        _t15 += _c15 + 1                         # 冷却刚过期就再撞一次（实测就是这个节奏）
    ck(f"⑮d 指数退避 {_seq15}（1800→3600→7200→14400→21600 封顶 6h；"
       f"封顶后再撞 ⇒ 因为间隔已 ≥ reset_gap(6h) 而按首次归 1800）",
       _seq15[:5] == [1800, 3600, 7200, 14400, 21600] and _seq15[5] == 1800)
    _cr15, _er15 = cool_next({"last_chal": 1000.0, "esc": 4},
                             1000.0 + HOST_RESET_GAP_S + 1, base=HOST_COOLDOWN_S)
    ck(f"⑮d' 6h 没再被打中 ⇒ 视作首次退回 {int(_cr15)}s（不永久惩罚一台好机器）",
       int(_cr15) == 1800 and _er15 == 1)
    ck(f"⑮e 软化窗口：常态间隔 {pace_now(0.3, 0)}s / 挑战页后 {pace_now(0.3, 5)}s",
       pace_now(0.3, 0) == 0.3 and pace_now(0.3, 5) == 0.6)
    ck(f"⑮f 缺省节奏**不许调回激进**（PAUSE_DEFAULT={PAUSE_DEFAULT}≥0.3、"
       f"WORKERS_DEFAULT={WORKERS_DEFAULT}≤4、EV_TAIL_MIN={EV_TAIL_MIN}≤0.15）",
       PAUSE_DEFAULT >= 0.3 and WORKERS_DEFAULT <= 4 and EV_TAIL_MIN <= 0.15)

    # ── ⑳ 熔断自动兜底（2026-11-18；DEF-20261104-01 ② · 老板派单 A）───────────────────
    #   现场：2026-11-18 17:00 的 ⑥c 在"三台源主机全冷却"处熔断 ⇒ 旧行为 rc=1、一个字节不写
    #   ⇒ 事实层当天缺日（`数据水位` etf FAIL）。修法 = 熔断后**自动**换批次通道补当日那一个 bar。
    #   负例化身（改一处就变红）：
    #     · 删 `auto_fallback_plan` 的 ④（`end != serve_day`）⇒ ⑳b FAIL（历史日白烧全池请求）；
    #     · 删 ② （`no_fallback`）⇒ ⑳c FAIL；
    #     · 把 ③ 的 `AUTO_FB_KINDS` 换成 `("",)` ⇒ ⑳a/⑳a' FAIL（真熔断也不兜底了）；
    #     · 删 `drain_batch_fallback` 里的 `if _c in pulled and pulled[_c]: continue`
    #       ⇒ ⑳e FAIL（已有 tx 行被 batch 覆盖、血缘被冲掉）；
    #     · 把 `srcs[_c] = "batch"` 改成 `"tx"` ⇒ ⑳d FAIL（谎报血缘 —— 老板批 A 原话禁止）；
    #     · 删 `older_range_codes` 的 `srcs.get(c) != "batch"` ⇒ ⑳h FAIL（兜底后二度熔断）；
    #     · 把 `DAY_SOURCE_DEFAULT` 翻成 `batch`（靠"改成默认源"绕过兜底）⇒ ⑭f/⑳g FAIL。
    _serve20 = "2026-11-18"
    _p20 = auto_fallback_plan("all_cooling", "tx", False, _serve20, 1906, serve_day=_serve20)
    ck(f"⑳a 真熔断（all_cooling）+ 默认 tx 源 + 目标日=源侧当前 session ⇒ 自动兜底"
       f"（reason={(_p20 or {}).get('reason')} / to={(_p20 or {}).get('to')} / "
       f"待补 {(_p20 or {}).get('todo')} 只）",
       bool(_p20) and _p20["reason"] == "all_cooling" and _p20["to"] == "batch"
       and _p20["todo"] == 1906)
    ck("⑳a' 挑战页熔断（challenges）同样兜底（同属「tx 本轮不可用」）",
       bool(auto_fallback_plan("challenges", "tx", False, _serve20, 10, serve_day=_serve20)))
    ck("⑳b 目标日是**历史日**（≠ 源侧当前 session）⇒ 不兜底"
       "（批次通道是实时快照，历史日必然全被日期闸挡下；2026-11-18 实测 2026-10-20 挡 2,673 只）",
       auto_fallback_plan("all_cooling", "tx", False, "2026-10-20", 2695,
                          serve_day=_serve20) is None)
    ck("⑳c `--no-fallback` ⇒ 不兜底（显式关掉时一个字节都不多取、仍走 rc=1 分支）",
       auto_fallback_plan("all_cooling", "tx", True, _serve20, 1906, serve_day=_serve20) is None)
    ck("⑳c' 非默认源（batch/em）⇒ 不兜底；没熔断（abort_kind 空）⇒ 不兜底；无待补 ⇒ 不兜底",
       auto_fallback_plan("all_cooling", "batch", False, _serve20, 10, serve_day=_serve20) is None
       and auto_fallback_plan("all_cooling", "em", False, _serve20, 10, serve_day=_serve20) is None
       and auto_fallback_plan("", "tx", False, _serve20, 10, serve_day=_serve20) is None
       and auto_fallback_plan("all_cooling", "tx", False, _serve20, 0, serve_day=_serve20) is None)
    # ⑳d/⑳e/⑳f 执行器：注入**假源**（不联网、不落盘）——已有 1 只(tx) + 2 只新补 + 1 只停牌 + 1 只真缺
    _pul20 = {"510300.SH": [["2026-11-18", 1.0, 9.9, 1.0, 1.0, 1]]}
    _src20 = {"510300.SH": "tx"}
    _halt20: set = set()
    _emp20: list = []
    _fail20: list = []

    def _fake_fetch20(chunk, day):
        _bars20, _stat20 = {}, {"rows": 0, "skipped_date": 0, "skipped_open": 0, "halted": 0,
                                "bad": 0, "halted_codes": []}
        for _c in chunk:
            if _c == "159915.SZ":                    # 停牌：源侧明说无成交
                _stat20["halted"] += 1
                _stat20["halted_codes"].append(_c)
            elif _c == "512880.SH":                  # 退市/无该日行情：**真缺**（进空返回三桶）
                pass
            else:                                    # 正常有行情（含 510300 这种本来就有的）
                _bars20[_c] = [[day, 1.0, 1.1, 1.2, 0.9, 100]]
                _stat20["rows"] += 1
        return _bars20, _stat20

    _st20 = drain_batch_fallback(["510300.SH", "512880.SH", "159915.SZ", "588000.SH"],
                                 _serve20, _pul20, _src20, _halt20, _emp20, _fail20,
                                 fetch=_fake_fetch20, log=lambda *_a, **_k: None)
    ck(f"⑳d 兜底只补空洞、血缘逐只记 batch：补入 {_st20['rows']} 只 / 源侧回 "
       f"{_st20['parsed']} 行（应 1 只 / 2 行 = 588000 新补 + 510300 本来就有）",
       _st20["rows"] == 1 and _st20["parsed"] == 2
       and _src20.get("588000.SH") == "batch" and bool(_pul20.get("588000.SH")))
    ck("⑳e 已有 tx 行**不被覆盖、血缘不被改写**（负例=删掉执行器里的 `if _c in pulled` 守卫）",
       _src20.get("510300.SH") == "tx" and len(_pul20["510300.SH"]) == 1
       and _pul20["510300.SH"][0][2] == 9.9)
    ck(f"⑳f 停牌照旧**不产 bar、不进空返回三桶**（halted={sorted(_halt20)} / "
       f"empties={[x[0] for x in _emp20]} / 失败={[x[0] for x in _fail20]}）",
       _halt20 == {"159915.SZ"} and [x[0] for x in _emp20] == ["512880.SH"] and not _fail20)
    ck("⑳g 兜底**不放宽任何闸门**：MIN_SUCCESS_FRAC 仍 90%、默认源常量与 parser 缺省仍 tx、"
       "`--no-fallback` 仍可解析",
       abs(MIN_SUCCESS_FRAC - 0.9) < 1e-12 and DAY_SOURCE_DEFAULT == "tx"
       and build_parser().parse_args([]).day_source == "tx"
       and build_parser().parse_args(["--no-fallback"]).no_fallback is True)
    # ⑳h 集成坑（2026-11-18 自查发现）：批次兜底补进来的 bar **恒为 `end` 单日**
    #     ⇒ 旧 `older` 条件（`b[0][0] > start and day_source == "tx"`）会把它们全算成
    #     "回看起点太晚、要补区间"，于是**在 tx 主机仍冷却时对全池再打一轮请求** = 二度熔断。
    #     负例化身：删 `older_range_codes` 里的 `and srcs.get(c) != "batch"` ⇒ ⑳h FAIL；
    #              删掉 `if day_source != "tx": return []` ⇒ ⑳h FAIL（batch/em 轮补区间
    #              会撞 2026-11-12 的行数守卫）。
    _old20 = {"T500001.SH": [["2026-11-18", 1.0, 1.0, 1.0, 1.0, 1]],   # tx：需补区间
              "T500002.SH": [["2026-11-18", 1.0, 1.0, 1.0, 1.0, 1]],   # batch：**排除**
              "T500003.SH": [["2026-10-19", 1.0, 1.0, 1.0, 1.0, 1]],   # 起点已够早
              "T500004.SH": [["2026-11-18", 1.0, 1.0, 1.0, 1.0, 1]]}   # raw 重放：仍需补
    _osrc20 = {"T500001.SH": "tx", "T500002.SH": "batch",
               "T500003.SH": "tx", "T500004.SH": "raw"}
    _o20 = older_range_codes(_old20, "2026-10-19", "tx", _osrc20)
    ck(f"⑳h 批次兜底的标的**不进 `older` 区间回补**（否则 tx 冷却期再打全池）："
       f"待补区间 {sorted(_o20)}",
       sorted(_o20) == ["T500001.SH", "T500004.SH"]
       and older_range_codes(_old20, "2026-10-19", "batch", _osrc20) == []
       and older_range_codes(_old20, "2026-10-19", "em", _osrc20) == [])

    # ⑳i/⑳j/⑳k 熔断轮**必须写出可判读数**（2026-11-19；补 E8 对"连续两天熔断"失明的洞）：
    #   旧版熔断收口前 `_gate` 还是默认值 `denom=0 / cum_frac=1.0` ⇒ ETF质检 E8 把熔断轮
    #   判成"不可判定（unknown）"⇒ 连续两天 tx 熔断也判不出低成功率 —— 源侧健康度闸门
    #   对它本该抓的失效模式恰好失明（DEF-20261104-01 ③）。
    #   负例化身（改一处就变红）：
    #     · 删熔断收口 / 零产出收口前的 `_gate.update(gate_snapshot(...))` ⇒ 侧车回
    #       `denom=0 / cum_frac=1.0` ⇒ ⑳i/⑳j FAIL（E8 重新失明）；
    #     · 把 `gate_snapshot` 的 `b[0] == end` 放宽成"任意 bar" ⇒ ⑳i 的 today 变 790 ⇒ FAIL
    #       （昨日 bar 会被算成"今天取到了"⇒ 分子虚高）；
    #     · 把 `gate_snapshot` 的 `denom<=0` 分支改成"判红" ⇒ ⑳j 后半 FAIL（造假的 red）。
    _fpull20 = {f"T6{i:05d}.SZ": [["2026-11-18", 1.0, 1.0, 1.0, 1.0, 1]] for i in range(789)}
    _fpull20["T700001.SZ"] = [["2026-11-17", 1.0, 1.0, 1.0, 1.0, 1]]      # 昨日 bar：不算 today
    _fsnap20 = gate_snapshot(_fpull20, list(_fpull20), set(), 1980, "2026-11-18")
    ck(f"⑳i 熔断轮读数可判：当日累计 {_fsnap20['cum']}/1980 = {_fsnap20['frac']:.1%}"
       f"（today={_fsnap20['today']} / 昨日 bar 不计）⇒ blocked={_fsnap20['blocked']}",
       _fsnap20["cum"] == 789 and _fsnap20["today"] == 789
       and abs(_fsnap20["frac"] - round(789 / 1980, 4)) < 1e-9
       and _fsnap20["blocked"] is True and _fsnap20["denom"] == 1980)
    _zsnap20 = gate_snapshot({}, ["A", "B"], set(), 2, "2026-11-18")
    _zsnap20b = gate_snapshot({}, ["A", "B"], set(), 0, "2026-11-18")
    ck("⑳j 零产出轮 frac=0 ⇒ 计低成功率日；`denom=0` 仍按旧口径不判红（fail-closed 语义未变）",
       _zsnap20["cum"] == 0 and _zsnap20["frac"] == 0.0 and _zsnap20["blocked"] is True
       and _zsnap20b["frac"] == 1.0 and _zsnap20b["blocked"] is False)
    _gb20, _gf20, _gc20 = daily_cumulative_gate({"A"}, {"B"}, 3)
    _nsnap20 = gate_snapshot({"A": [["2026-11-18", 1, 1, 1, 1, 1]]}, ["A", "B", "C"], {"B"}, 3,
                             "2026-11-18")
    ck("⑳k 正常收口与 `daily_cumulative_gate` 同口径（并集去重、have 计入）",
       (_nsnap20["cum"], _nsnap20["frac"], _nsnap20["blocked"])
       == (_gc20, round(_gf20, 4), bool(_gb20)) and _nsnap20["have_today"] == 1)

    # ㉑a~㉑d 「回收已解释尾码」（2026-11-20 老板批：只改归类、不改门槛）：
    #   现场 2026-11-19 —— 熔断那刻正在飞的 1 只记进 `fails`，同轮批次兜底已把它补到 bar
    #   （159519.SZ / 165516.SZ 当日 bar 就在事实层），或源侧明说当日无成交（160515.SZ
    #   ⇒ `halted_codes`），却仍被算"失败标的" ⇒ 6c 连续 4 轮 rc=1 而覆盖率 97.68% 达标。
    #   负例化身（改一处就变红，整轮自检判 FAIL）：
    #     · 删掉 `reconcile_fails` 的 `fetched` 分支（或删 main 里那次调用）⇒ ㉑a FAIL；
    #     · 删掉 `halted` 分支 ⇒ ㉑b FAIL；
    #     · 把"两者都不在 ⇒ 保留"改成"一律回收"⇒ ㉑c FAIL（**这就是放宽判据**，
    #       真失败必须仍让 rc=1 —— 覆盖率门槛/空返回/日期闸/熔断阈值一概未动）；
    #     · 把 `recycled` 记成空列表却仍回收 ⇒ ㉑a/㉑b 的 reason 断言 FAIL（留痕丢了）。
    _f21 = [("T800001.SZ", "bfq", "HTTP 501（proxy.finance.qq.com）"),
            ("T800002.SZ", "bfq", "HTTP 501（ifzq.gtimg.cn）"),
            ("T800003.SZ", "bfq", "HTTP 501（web.ifzq.gtimg.cn）")]
    _r21, _c21 = reconcile_fails(_f21, pulled_codes={"T800001.SZ"}, halted_codes={"T800002.SZ"})
    ck(f"㉑a 熔断尾码已被批次兜底补到 bar（fetched）⇒ 回收、不再算失败"
       f"（remaining={[x[0] for x in _r21]} / recycled={_c21}）",
       [x[0] for x in _r21] == ["T800003.SZ"]
       and {"code": "T800001.SZ", "reason": "fetched"} in _c21
       and len(_r21) == len({c for c, *_ in _r21}))
    ck("㉑b 源侧明说当日无成交（halted）⇒ 同样回收（`halted_codes` 必须来自源侧应答，不自己推断）",
       {"code": "T800002.SZ", "reason": "halted"} in _c21)
    _r21c, _c21c = reconcile_fails(_f21, pulled_codes=set(), halted_codes=set())
    ck("㉑c **既没取到也没判停牌 ⇒ 真失败原样保留**（不许借回收放宽判据：仍 3 只、仍 rc=1）",
       len(_r21c) == 3 and _c21c == [] and all(x in _f21 for x in _r21c))
    _r21d, _c21d = reconcile_fails([], pulled_codes={"X"}, halted_codes={"Y"})
    ck("㉑d 空失败清单 + 同码多次失败只记一条（幂等、不重复留痕）",
       _r21d == [] and _c21d == []
       and reconcile_fails([("X", "bfq"), ("X", "bfq")],
                           pulled_codes={"X"}, halted_codes=set())[1]
       == [{"code": "X", "reason": "fetched"}])

    # ㉒a~㉒c 中段缺口补数因子（🔴 DEF-20261227-02，2026-12-27）：
    #   旧逻辑 `if last_date and d <= last_date: k = None`（"已有行"）在**补中间缺日**时给
    #   新行 k_new=NULL ⇒ ny 的 COALESCE(o.adj_factor, p.k_new) 两边 NULL ⇒ adj_factor 空。
    #   现在 = 前一条非空因子顺延 × (prev_date, d] 事件比例；已有行（因子非空）仍 k=None。
    #   负例化身（改一处即变红）：把 build_pull_rows 的缺口分支改回 `k = None` ⇒ ㉒a 的
    #   缺口 k 变 None、㉒b 的 NULL 行 > 0；把已有行分支改成"也重算" ⇒ ㉒a 的 T900003 FAIL。
    _g_events = {"T900004.SH": [("2026-12-16", 3.0)]}
    _g_head = {"T900001.SH": ("2026-12-18", 1.0), "T900002.SH": ("2026-12-18", 1.0),
               "T900003.SH": ("2026-12-18", 2.0), "T900004.SH": ("2026-12-15", 1.0)}
    _g_exist = {("T900002.SH", "2026-12-16"): None, ("T900003.SH", "2026-12-16"): 2.0}
    _g_prev = {"T900001.SH": ("2026-12-15", 1.0), "T900002.SH": ("2026-12-15", 1.0),
               "T900003.SH": ("2026-12-15", 1.0)}
    _g_pull = {c: [["2026-12-16", 1.0, 1.01, 1.01, 1.0, 10.0]]
               for c in ("T900001.SH", "T900002.SH", "T900003.SH", "T900004.SH")}
    _gr = build_pull_rows(_g_pull, _g_head, _g_events, "2026-12-16", "2026-12-16",
                          _g_exist, _g_prev)
    _gk = {r[0]: r[6] for r in _gr}
    ck(f"㉒a 中段缺口/空因子新行 k_new = 前值顺延（{_gk}）；已有行仍 k=None；"
       f"近端新行仍 last_f×事件比例",
       _gk.get("T900001.SH") == 1.0 and _gk.get("T900002.SH") == 1.0
       and _gk.get("T900003.SH") is None and _gk.get("T900004.SH") == 3.0)
    # ㉒b/㉒c 写库路径（用与 main **同一个** ny_sql）：缺口行落库后 adj_factor 不许 NULL；
    #   变异（k_new 置 NULL = 旧行为）必须变红。
    import pandas as _pd
    _gc = duckdb.connect()
    _gc.execute("""CREATE TEMP TABLE old (
        ts_code VARCHAR, trade_date DATE, open_raw DOUBLE, high_raw DOUBLE, low_raw DOUBLE,
        close_raw DOUBLE, adj_factor DOUBLE, open_adj DOUBLE, high_adj DOUBLE,
        low_adj DOUBLE, close_adj DOUBLE, vol BIGINT, amount DOUBLE, pct_chg DOUBLE,
        trade_status INTEGER, amount_unit VARCHAR)""")
    _gc.execute("""INSERT INTO old VALUES
        ('T900001.SH', DATE '2026-12-15', 1,1,1,1, 1.0, 1,1,1,1, 10, 10, NULL, 1, 'tx_bfq'),
        ('T900001.SH', DATE '2026-12-18', 1,1,1,1, 1.0, 1,1,1,1, 10, 10, NULL, 1, 'tx_bfq'),
        ('T900002.SH', DATE '2026-12-15', 1,1,1,1, 1.0, 1,1,1,1, 10, 10, NULL, 1, 'tx_bfq'),
        ('T900002.SH', DATE '2026-12-16', 1,1,1,1, NULL, NULL,NULL,NULL,NULL, 10, 10, NULL, 1, 'tx_bfq'),
        ('T900002.SH', DATE '2026-12-18', 1,1,1,1, 1.0, 1,1,1,1, 10, 10, NULL, 1, 'tx_bfq'),
        ('T900003.SH', DATE '2026-12-15', 1,1,1,1, 1.0, 1,1,1,1, 10, 10, NULL, 1, 'tx_bfq'),
        ('T900003.SH', DATE '2026-12-16', 1,1,1,1, 2.0, 2,2,2,2, 10, 10, NULL, 1, 'tx_bfq'),
        ('T900003.SH', DATE '2026-12-18', 1,1,1,1, 2.0, 2,2,2,2, 10, 10, NULL, 1, 'tx_bfq'),
        ('T900004.SH', DATE '2026-12-15', 1,1,1,1, 1.0, 1,1,1,1, 10, 10, NULL, 1, 'tx_bfq')""")
    _gdf = _pd.DataFrame([list(r) for r in _gr],
                         columns=["ts_code", "trade_date", "open_raw", "high_raw", "low_raw",
                                  "close_raw", "k_new", "vol", "amount"])
    _gdf["trade_date"] = _pd.to_datetime(_gdf["trade_date"]).dt.date
    _gc.register("_gdf", _gdf)
    _gc.execute("CREATE OR REPLACE TEMP TABLE pull AS SELECT * FROM _gdf")
    _gc.execute("CREATE OR REPLACE TEMP TABLE mult (ts_code VARCHAR, trade_date DATE, m DOUBLE)")
    _gc.execute(ny_sql(2026))
    _gnull = _gc.execute("SELECT count(*) FROM ny WHERE adj_factor IS NULL").fetchone()[0]
    _gv = dict(_gc.execute("SELECT ts_code, adj_factor FROM ny").fetchall())
    ck(f"㉒b 中段缺口补数后 adj_factor NULL 行=0（实际 {_gnull}）；"
       f"已有行仍库内 2.0 / 缺口行=前值 / 近端新行=3.0（{_gv}）",
       _gnull == 0 and abs(_gv.get("T900003.SH", 0) - 2.0) < 1e-12
       and abs(_gv.get("T900001.SH", 0) - 1.0) < 1e-12
       and abs(_gv.get("T900004.SH", 0) - 3.0) < 1e-12)
    _gc.execute("UPDATE pull SET k_new = NULL")          # ← 变异：旧行为（k_new=NULL）
    _gc.execute(ny_sql(2026))
    _gnull_mut = _gc.execute("SELECT count(*) FROM ny WHERE adj_factor IS NULL").fetchone()[0]
    ck(f"㉒c 变异（k_new 置 NULL = 旧行为）⇒ NULL 行 {_gnull_mut} > 0（判据能变红）",
       _gnull_mut == 3)

    print("自检：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_LOG.run(main))
