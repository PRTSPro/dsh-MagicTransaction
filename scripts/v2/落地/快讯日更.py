# -*- coding: utf-8 -*-
r"""快讯日更.py —— **消息面（快讯/新闻）拉取**：源原样字节 → 原始层 → 事实层 parquet。

## 为什么单开这一层（2026-10-13 老板点名）

`live market` 只给"价量+估值+资金"的**行情面**；Agent 对"今天出了什么消息、
有没有影响持仓的事件"**零感知**。本脚本补的就是这条线（**只做快讯/新闻**，
分类/重要性/日报摘要等加工层等用起来再按需加）。

## 源（2026-10-13 实测全部 HTTP 200、单请求 < 0.4s）

| 源 | 接口 | 条数/请求 | 参考实现 |
|:--|:--|--:|:--|
| **财联社电报** | `www.cls.cn/v1/roll/get_roll_list`（签名=md5(sha1(sorted_query))，**纯本地零 key**） | 30 | `D:\quant_live_open\quant_live\news\sources.py` |
| **东财 7×24** | `np-weblist.eastmoney.com/comm/web/getFastNewsList` | 50 | 同上（`fetch_eastmoney_global_news`） |
| **新浪 7×24** | `zhibo.sina.com.cn/api/zhibo/feed` | 20 | 同上（`fetch_sina_flash`） |

三源**互不依赖**（不同风控面）⇒ 任一挂掉仍能出快讯；**每源独立记账**，
失败不阻断其它源（与公告域"页级容错"同思路）。

## 存储（按老板 2026-10-13 的规则：**进库前先落原始层**）

```
D:/A-data/raw/news\<UTC+8 日>\<源>.gz      ← 源响应的原样字节（gzip 只是容器）
D:/A-data/fact/news\<YYYY-MM-DD>.parquet        ← 事实层（清洗后；一天一份，幂等合并去重）
```

事实层列契约（**稳定，别改**）：
`ts`(TIMESTAMP, 北京时间) / `source`(VARCHAR) / `sid`(VARCHAR, 源内唯一 id) /
`title` / `content` / `url` / `symbols`(VARCHAR, 逗号分隔 6 位代码，可空) / `fetched_at`

⚠️ **幂等键 = (source, sid)**：同日重跑按它去重（快讯源会重复推同一条）；
读旧文件 → 合并 → 原子写回（`.tmp` → `os.replace`），**不是覆盖**。

## 用法

    %PY% scripts\v2\落地\快讯日更.py                  # 拉三源 → 落当日事实层
    %PY% scripts\v2\落地\快讯日更.py --dry-run        # 只报计划
    %PY% scripts\v2\落地\快讯日更.py --json
    %PY% scripts\v2\落地\快讯日更.py --only cls       # 只跑一个源（排障）
    %PY% scripts\v2\落地\快讯日更.py --pages 3        # 每源翻页取更早批次（回填用）
    %PY% scripts\v2\落地\快讯日更.py --check          # **新鲜度判据**：停更 ⇒ rc=1（DEF-20261031-01）
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

# ── stdout/stderr 编码兜底（已知陷阱 #14，2026-11-01 补）──────────────────────
# Windows 计划任务/管道重定向下 Python stdout 是 cp936 ⇒ 打印 `⇒`/`⏳` 会
# UnicodeEncodeError 直接崩（本文件 2026-10-13 起就有 ⇒ 字样，只因它此前**不在任何日更链里**
# 才没被踩到；本轮接线/判据一跑就撞上 —— 实测 `--check` rc=1 前先崩）。
for _s_enc in (sys.stdout, sys.stderr):
    try:
        _s_enc.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        pass

import pandas as pd

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
from _cli import emit_envelope  # noqa: E402  2026-12-02（DEF-20261110-37）；2026-12-06 起不许起别名（判据按 AST 名认）

import 原始层 as RAW                                              # noqa: E402

RAW_DOMAIN = "news"
FACT_DIR = FACT_ROOT / "news"
COLS = ["ts", "source", "sid", "title", "content", "url", "symbols", "fetched_at"]
CST = dt.timezone(dt.timedelta(hours=8))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _session():
    import requests
    s = requests.Session()
    s.trust_env = False                      # 本仓纪律：不走环境代理
    s.headers.update({"User-Agent": UA})
    return s


def _now_cst() -> dt.datetime:
    return dt.datetime.now(CST)


def _ts_of(x) -> str:
    """把源的多种时间表示归一成 `YYYY-MM-DD HH:MM:SS`（拿不准就返回空串，不猜）。"""
    if x is None or x == "":
        return ""
    if isinstance(x, (int, float)):           # 秒级 epoch（财联社 ctime）
        try:
            return dt.datetime.fromtimestamp(float(x), CST).strftime("%Y-%m-%d %H:%M:%S")
        except (ValueError, OSError, OverflowError):
            return ""
    s = str(x).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(s[:19] if len(s) >= 19 else s, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return ""


def _norm_code(market, code) -> str:
    """(market, code) → 本仓 `ts_code`（如 `688379.SH`）；**不认识的返回空串，不猜**。"""
    c = str(code).strip()
    if not (len(c) == 6 and c.isdigit()):
        return ""
    m = str(market).strip().lower()
    if m in ("1", "sh", "sse"):
        return f"{c}.SH"
    if m in ("0", "2", "sz", "szse"):
        return f"{c}.SZ"
    if m in ("bj", "bjse"):
        return f"{c}.BJ"
    return ""


def _syms(v) -> str:
    """关联标的 → 逗号分隔的本仓 `ts_code`。

    源侧格式**不同**（2026-10-13 实测 —— 只认纯 6 位数字会**一条都解析不出**）：
      · 东财 `stockList` = `["1.688379", "116.09618", "90.BK0433"]`
        —— `<market>.<code>`：`1.`=沪 / `0.`=深 / `116.`=港股 / `90.BK*`=板块指数
      · 财联社 `stock_list` = `[{"StockID": "sz002692", "name": "远程股份", …}]`
        —— `StockID` = `<前缀><6 位>`（sz/sh/bj）

    ⚠️ **只收 A 股个股**：板块指数（`BK*`）与港股（`116.*`）**丢弃** ——
    本仓 A 股域没有对应标的，塞进来既匹配不到持仓、又污染数据。
    """
    out: list[str] = []

    def _one(x) -> None:
        if isinstance(x, dict):
            sid = (x.get("StockID") or x.get("stockId") or x.get("code")
                   or x.get("stockCode") or x.get("f12") or "")
            s = str(sid).strip().lower()
            if len(s) >= 8 and s[:2] in ("sh", "sz", "bj"):        # 财联社式 sz002692
                c = _norm_code(s[:2], s[2:8])
                if c:
                    out.append(c)
                return
            c = _norm_code(x.get("market"), s)                     # 东财式 {market, code}
            if c:
                out.append(c)
            return
        s = str(x).strip()
        if "." in s:                                               # 东财式 "1.688379"
            mk, _, cd = s.partition(".")
            if cd.upper().startswith("BK"):                        # 板块指数 ⇒ 丢
                return
            c = _norm_code(mk, cd)
            if c:
                out.append(c)
            return
        c = _norm_code("", s)                                      # 纯 6 位（无市场信息 ⇒ 丢）
        if c:
            out.append(c)

    if isinstance(v, (list, tuple)):
        for it in v:
            _one(it)
    elif isinstance(v, str) and v.strip():
        for tok in v.replace(";", ",").split(","):
            _one(tok.strip())
    return ",".join(sorted(set(out)))


# ---------------------------------------------------------------- 各源
def fetch_cls(s, pages: int = 1) -> tuple[list[str], list[dict]]:
    """财联社电报。返回 (原始响应文本列表, 记录列表)。"""
    raws, recs, last = [], [], ""
    for _ in range(max(1, pages)):
        p = {"appName": "CailianpressWeb", "os": "web", "sv": "7.7.5",
             "refresh_type": "1", "last_time": last, "rn": "30"}
        qs = "&".join(f"{k}={p[k]}" for k in sorted(p))
        sign = hashlib.md5(hashlib.sha1(qs.encode()).hexdigest().encode()).hexdigest()
        r = s.get(f"https://www.cls.cn/v1/roll/get_roll_list?{qs}&sign={sign}",
                  headers={"Referer": "https://www.cls.cn/"}, timeout=12)
        r.raise_for_status()
        txt = r.text
        raws.append(r.content)   # 原样字节（不是 r.text）
        j = json.loads(txt)
        roll = (j.get("data") or {}).get("roll_data") or []
        if not roll:
            break
        for it in roll:
            sid = str(it.get("id") or it.get("roll_id") or "")
            if not sid:                                   # 没有稳定 id ⇒ 用内容指纹兜底
                sid = hashlib.sha1((str(it.get("ctime")) + str(it.get("title"))).encode()).hexdigest()[:16]
            recs.append({"source": "cls", "sid": sid,
                         "ts": _ts_of(it.get("ctime")),
                         "title": (it.get("title") or "")[:300],
                         "content": (it.get("brief") or it.get("content") or "")[:2000],
                         "url": it.get("shareurl") or it.get("assocArticleUrl") or "",
                         "symbols": _syms(it.get("stock_list") or it.get("stockList"))})
        last = str(roll[-1].get("ctime") or "")
        if not last:
            break
        time.sleep(0.3)
    return raws, recs


def fetch_em(s, pages: int = 1) -> tuple[list[str], list[dict]]:
    """东财 7×24 全球快讯（带 `stockList` 关联股票）。"""
    raws, recs, sort_end = [], [], ""
    for _ in range(max(1, pages)):
        p = {"client": "web", "biz": "web_724", "fastColumn": "102",
             "sortEnd": sort_end, "pageSize": "50", "req_trace": str(uuid.uuid4())}
        r = s.get("https://np-weblist.eastmoney.com/comm/web/getFastNewsList?"
                  + "&".join(f"{k}={v}" for k, v in p.items()),
                  headers={"Referer": "https://kuaixun.eastmoney.com/"}, timeout=12)
        r.raise_for_status()
        txt = r.text
        raws.append(r.content)   # 原样字节（不是 r.text）
        lst = (json.loads(txt).get("data") or {}).get("fastNewsList") or []
        if not lst:
            break
        for it in lst:
            t = _ts_of(it.get("showTime"))
            if not t:                                     # 时间格式异常 ⇒ 丢弃（不产出乱序数据）
                continue
            sid = str(it.get("code") or "") or hashlib.sha1(
                (t + str(it.get("title"))).encode()).hexdigest()[:16]
            recs.append({"source": "em", "sid": sid, "ts": t,
                         "title": (it.get("title") or "")[:300],
                         "content": (it.get("summary") or "")[:2000],
                         "url": "", "symbols": _syms(it.get("stockList"))})
        sort_end = str(lst[-1].get("realSort") or "")
        if not sort_end:
            break
        time.sleep(0.3)
    return raws, recs


def fetch_sina(s, pages: int = 1) -> tuple[list[str], list[dict]]:
    """新浪 7×24 直播快讯（`rich_text` 内含标题与正文）。"""
    raws, recs = [], []
    for pg in range(1, max(1, pages) + 1):
        r = s.get("https://zhibo.sina.com.cn/api/zhibo/feed",
                  params={"page": pg, "page_size": 20, "zhibo_id": 152, "tag_id": 0,
                          "dire": "f", "dpc": 1},
                  headers={"Referer": "https://finance.sina.com.cn/7x24/"}, timeout=12)
        r.raise_for_status()
        txt = r.text
        raws.append(r.content)   # 原样字节（不是 r.text）
        lst = (((json.loads(txt).get("result") or {}).get("data") or {})
               .get("feed") or {}).get("list") or []
        if not lst:
            break
        for it in lst:
            rich = str(it.get("rich_text") or "")
            title = rich
            if rich.startswith("【") and "】" in rich:      # 【标题】正文 形式
                title = rich[1:rich.index("】")]
            sid = str(it.get("id") or "") or hashlib.sha1(rich.encode()).hexdigest()[:16]
            recs.append({"source": "sina", "sid": sid, "ts": _ts_of(it.get("create_time")),
                         "title": title[:300], "content": rich[:2000],
                         "url": it.get("docurl") or "", "symbols": ""})
        time.sleep(0.3)
    return raws, recs


SOURCES = {
    "cls": ("财联社电报", fetch_cls, "https://www.cls.cn/v1/roll/get_roll_list"),
    "em": ("东财7×24", fetch_em, "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"),
    "sina": ("新浪7×24", fetch_sina, "https://zhibo.sina.com.cn/api/zhibo/feed"),
}


# ---------------------------------------------------------------- 落盘
def land_raw(day: str, src: str, texts: list[bytes], url: str) -> dict:
    """原始层：**源原样字节**。

    ⚠️ 存 `r.content`（HTTP body 的 bytes），**不是** `r.text`（已解码的 str）——
    后者经 UTF-8 解码再编码不保证逐字节可逆（源若带 BOM/非 UTF-8 就会变）。
    多页时拼成 JSON 数组（与加密/公告域同一纪律：分页必须在作用域内合并）。
    """
    if len(texts) == 1:
        payload = texts[0]
    else:
        payload = json.dumps([t.decode("utf-8", "replace") for t in texts],
                             ensure_ascii=False).encode("utf-8")
    try:
        res = RAW.write(RAW_DOMAIN, day, src, payload, url=url, note="快讯")
        return {"files": 1, "chunks": len(texts), "new": res.get("new"),
                "changed": res.get("changed"), "skipped": res.get("skipped"),
                "error": res.get("error")}
    except Exception as e:                                     # noqa: BLE001
        return {"files": 0, "chunks": len(texts), "error": f"{type(e).__name__}: {e}"}


def merge_fact(day: str, recs: list[dict], dry: bool = False) -> dict:
    """事实层：读旧 → 合并 → 按 (source,sid) 去重 → 原子写回。"""
    f = FACT_DIR / f"{day}.parquet"
    old = pd.read_parquet(f) if f.exists() else pd.DataFrame(columns=COLS)
    now = _now_cst().strftime("%Y-%m-%d %H:%M:%S")
    new = pd.DataFrame([{**r, "fetched_at": now} for r in recs], columns=COLS)
    if not len(new):
        return {"before": len(old), "added": 0, "after": len(old), "path": str(f),
                "skipped": "no_records"}
    allx = pd.concat([old, new], ignore_index=True)
    allx["ts"] = pd.to_datetime(allx["ts"], errors="coerce")
    allx = allx[allx["ts"].notna()]                     # 时间解析不出来的不进事实层
    allx["_d"] = allx["ts"].dt.strftime("%Y-%m-%d")
    # ⚠️ 幂等键 = (source, sid)；`keep="last"` ⇒ 后到的覆盖先到的（快讯会更新内容）
    allx = allx.sort_values("fetched_at").drop_duplicates(subset=["source", "sid"], keep="last")
    allx = allx.drop(columns=["_d"]).sort_values("ts", ascending=False).reset_index(drop=True)
    if dry:
        return {"before": len(old), "added": len(allx) - len(old), "after": len(allx),
                "path": str(f), "dry_run": True}
    FACT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".parquet.tmp")
    allx.to_parquet(tmp, index=False)
    os.replace(tmp, f)
    return {"before": len(old), "added": len(allx) - len(old), "after": len(allx), "path": str(f)}


# ══════════════════════════════════════════════════════════════════════════════
# 新鲜度判据（2026-11-01 加；缺陷单 DEF-20261031-01 acceptance ①）
#
# 为什么必须有这一条（实测，不是设想）：`news` 在 `原始层.py::DOMAINS` 里登记在册，
# 落地脚本、`--self-test`、门禁 `落地回归` 的 NW-01（解析口径 22 例）**全都在**，
# 但 **没有任何一条判据看"它还在不在跑"** —— 原始层规则表里 news 是显式豁免（不落 lake），
# RW-3 新鲜度覆盖不到它 ⇒ 数据从 2026-10-13 停到 2026-10-31（18 天）**门禁全绿、无人发现**。
# 「脚本 rc=0 / 自检通过」不等于「有数据在进来」（与 DEF-20261101-02 同族病）。
#
# 口径：快讯是 **7×24** 自然日流（无交易日概念）⇒ 事实层最新日距今天 > `max_lag` 天即判红。
# 默认 2 天：① 当天数据要等本步跑完才算数，1 天容忍排障/补跑；② 连续 3 天没有新文件 = 停了。
# ══════════════════════════════════════════════════════════════════════════════
FRESH_MAX_LAG_DAYS = 2


# ══════════════════════════════════════════════════════════════════════════════
# 启用开关（Lead 2026-11-01 裁决：**代码就位、默认关、不实际开跑**）
#
# 背景：`news` 域 2026-10-13 起停更 18 天（README/DOMAINS 在册、脚本在、没人调用）。
# 本轮按「走 A 接线」把载体代码写好（`日更机械.py` ingest 族 `8f` 步 = `快讯日更.py --gate`），
# 但**打开开关 = 改生产链路行为**（每天真的去拉三个源），而本轮老板口径是
# 「只改仓内代码 + 本地验证、不部署」⇒ 默认关。开关 = `_state\日更\启用_news.json`：
#
#   {"enabled": true, "approved_by": "老板", "approved_at": "2026-11-xx", "note": "…"}
#
# **fail-closed**：文件不存在 / 坏 JSON / `enabled` 非 true / **没有 `approved_by`**（无签字）
# / 写了 `until` 且已过期 ⇒ 一律**未启用**（跳过，rc=0 但明确打印"未启用"）。
# 判据 = `--self-test` ⑥i 组（六态：缺文件/关/无签字/开/坏 JSON/过期）。
# ══════════════════════════════════════════════════════════════════════════════
GATE_DIR = Path(os.environ.get("ADATA_NEWS_GATE_DIR") or (ROOT / "_state" / "日更"))
GATE_FILE = GATE_DIR / "启用_news.json"


def gate_state(path=None, today: str = "") -> tuple:
    """→ `(是否启用, 说明)`。**fail-closed**：证明不了"老板批过"就按未启用。纯函数（路径可注入）。"""
    p = Path(path) if path is not None else GATE_FILE
    if not p.exists():
        return False, f"未启用（{p} 不存在）"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                     # noqa: BLE001
        return False, f"未启用（开关文件读不出来：{type(e).__name__}）"
    if not isinstance(d, dict) or d.get("enabled") is not True:
        return False, f"未启用（{p.name} 里 enabled != true）"
    if not str(d.get("approved_by") or "").strip():
        return False, f"未启用（{p.name} 没写 approved_by ⇒ 没有签字人，fail-closed）"
    until = str(d.get("until") or "").strip()
    t = (today or _now_cst().strftime("%Y-%m-%d"))[:10]
    if until and t > until[:10]:
        return False, f"未启用（{p.name} 的 until={until} 已过期）"
    return True, (f"已启用（approved_by={d.get('approved_by')}"
                  + (f"，approved_at={d.get('approved_at')}" if d.get("approved_at") else "")
                  + (f"，until={until}" if until else "") + "）")


def check_gate(as_json: bool = False) -> bool:
    """`--gate`：**日更链专用入口**。未启用 ⇒ 打印原因（rc 由调用方给 0，跳过不是失败）；启用 ⇒ True。"""
    on, why = gate_state()
    if on:
        print(f"[RUN] 快讯日更：{why}")
        return True
    if as_json:
        # 2026-12-02（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`（逐字节等价）。
        emit_envelope("快讯日更 --gate", True,
                  data={"enabled": False, "why": why,
                        "gate_file": str(GATE_FILE), "skipped": True})
    else:
        print(f"[SKIP] 快讯日更：{why} ⇒ 本轮不跑"
              f"（打开方式：写 `{GATE_FILE}` = "
              f'{{"enabled": true, "approved_by": "老板", "approved_at": "YYYY-MM-DD"}}；'
              f"缺陷单 DEF-20261031-01）")
    return False


def news_freshness(latest: str, today: str,
                   max_lag: int = FRESH_MAX_LAG_DAYS) -> tuple:
    """事实层最新日 vs 今天 → `(是否新鲜, 落后天数 or None, 说明)`。**纯函数**（`--self-test` 覆盖）。

    不猜：`latest` 空/解析不出来 ⇒ 判**不新鲜**（"读不到"不许当"新鲜"，同 DEF-20261101-02 的取舍）；
    `latest` 晚于今天 ⇒ 也判不新鲜（时钟/回填口径可疑，值得人看一眼而不是静默放过）。
    """
    try:
        d0 = dt.date.fromisoformat(str(latest)[:10])
        d1 = dt.date.fromisoformat(str(today)[:10])
    except Exception:                                          # noqa: BLE001
        return False, None, (f"事实层最新日取不到（latest={latest!r}）⇒ 判 FAIL"
                             f"（把「读不到」当「新鲜」就是本单的病）")
    lag = (d1 - d0).days
    if lag < 0:
        return False, lag, (f"最新日 {latest} **晚于**今天 {today}（落后 {lag} 天）"
                            f"⇒ 判 FAIL（时钟/回填口径可疑）")
    if lag > max_lag:
        return False, lag, (f"最新日 {latest} 距今天 {today} 已 **{lag} 天**（> 容忍 {max_lag} 天）"
                            f"⇒ 判 FAIL：这条链停了（本仓 2026-10-13→10-31 停 18 天无人报就是这个形态）")
    return True, lag, f"最新日 {latest} 距今天 {lag} 天（≤ 容忍 {max_lag} 天）⇒ 新鲜"


def fact_days() -> list:
    """事实层已有日期（`fact\\news\\<YYYY-MM-DD>.parquet`），升序。读不到 ⇒ []。"""
    try:
        out = []
        for p in FACT_DIR.glob("*.parquet"):
            s = p.stem
            if len(s) == 10 and s[4] == "-" and s[7] == "-":
                try:
                    dt.date.fromisoformat(s)
                except ValueError:
                    continue
                out.append(s)
        return sorted(out)
    except Exception:                                          # noqa: BLE001
        return []


def check_freshness(today: str = "", max_lag: int = FRESH_MAX_LAG_DAYS,
                    as_json: bool = False) -> int:
    """`--check`：**这条链现在还在跑吗**（rc=0 新鲜 / rc=1 停更）。只读盘，不连网、不写盘。"""
    t = today or _now_cst().strftime("%Y-%m-%d")
    days = fact_days()
    latest = days[-1] if days else ""
    ok, lag, why = news_freshness(latest, t, max_lag)
    if as_json:
        # 2026-12-02（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`（逐字节等价）。
        emit_envelope("快讯日更 --check", ok,
                  data={"today": t, "fact_dir": str(FACT_DIR), "files": len(days),
                        "latest": latest, "lag_days": lag,
                        "max_lag_days": max_lag, "why": why})
        return 0 if ok else 1
    tag = "[OK]" if ok else "[FAIL]"
    print(f"{tag} 快讯新鲜度：{why}")
    print(f"      事实层 {FACT_DIR}｜{len(days)} 个日文件"
          + (f"，最近 3 天 = {days[-3:]}" if days else "（**一份都没有**）"))
    if not ok:
        print("      处置：① 先跑一次 `%PY% scripts\\v2\\落地\\快讯日更.py`（幂等，只补当天）；"
              "② 历史缺口用 `--date <YYYY-MM-DD> --pages 3` 回填；"
              "③ 若是「从来没人调它」⇒ 缺陷单 DEF-20261031-01（接线 or 显式退役，须老板定）")
    return 0 if ok else 1


def _self_test() -> int:
    """离线自检（**纯函数，不连网**）—— 解析口径是本脚本最容易错的地方。

    为什么必须有它：`落地回归.py` 的 TE-01 覆盖守门要求**每个 `落地\\*.py` 要么有用例、
    要么显式登记**；而新脚本**不许往 `KNOWN_UNCOVERED` 里塞**（那张表只许缩小）。
    实测踩过的坑就写在这里当回归：**只认纯 6 位数字 ⇒ 三源一条都解析不出**
    （东财是 `"1.688379"` 带市场前缀、财联社是 `{"StockID": "sz002692"}`）。
    """
    bad: list[str] = []

    def eq(desc: str, got, want) -> None:
        if got != want:
            bad.append(f"{desc}: got {got!r} want {want!r}")

    # ① 东财式 `["<market>.<code>"]`：1.=沪 / 0.=深 / 116.=港股 / 90.BK*=板块
    eq("东财·沪", _syms(["1.688379"]), "688379.SH")
    eq("东财·深", _syms(["0.000001"]), "000001.SZ")
    eq("东财·港股丢弃", _syms(["116.09618"]), "")
    eq("东财·板块丢弃", _syms(["90.BK0433"]), "")
    eq("东财·混合只留 A 股", _syms(["1.688379", "116.09618", "90.BK0433"]), "688379.SH")
    eq("东财·去重排序", _syms(["1.688379", "1.688379"]), "688379.SH")
    # ② 财联社式 `[{"StockID": "sz002692"}]`
    eq("财联社·深", _syms([{"StockID": "sz002692", "name": "远程股份"}]), "002692.SZ")
    eq("财联社·沪", _syms([{"StockID": "sh600519"}]), "600519.SH")
    eq("财联社·北", _syms([{"StockID": "bj830799"}]), "830799.BJ")
    # ③ **不猜**：纯 6 位没有市场信息 ⇒ 丢弃（宁缺勿脏）
    eq("纯 6 位丢弃", _syms(["688379"]), "")
    eq("空输入", _syms([]), "")
    eq("None", _syms(None), "")
    # ④ `_norm_code` 的市场映射
    eq("市场 1→SH", _norm_code("1", "688379"), "688379.SH")
    eq("市场 0→SZ", _norm_code("0", "000001"), "000001.SZ")
    eq("前缀 bj→BJ", _norm_code("bj", "830799"), "830799.BJ")
    eq("未知市场⇒空", _norm_code("999", "688379"), "")
    eq("非 6 位⇒空", _norm_code("1", "68837"), "")
    # ⑤ `_ts_of` 时间归一（epoch 秒 → CST；多种字符串；垃圾⇒空串不猜）
    eq("epoch→CST", _ts_of(1791864815), "2026-10-13 12:13:35")
    eq("秒精度字符串", _ts_of("2026-10-13 12:11:02"), "2026-10-13 12:11:02")
    eq("分精度补秒", _ts_of("2026-10-13 12:11"), "2026-10-13 12:11:00")
    eq("垃圾⇒空", _ts_of("not-a-time"), "")
    eq("空⇒空", _ts_of(""), "")
    eq("None⇒空", _ts_of(None), "")

    # ⑥ **新鲜度判据**（2026-11-01 加，DEF-20261031-01）：这条必须能红 ——
    #    现场（单 §1）：最新日 2026-10-13、今天 2026-10-31 ⇒ 停更 18 天而门禁全绿。
    #    负例化身：把阈值改成"永远返回真"、或把"读不到"当新鲜 ⇒ 下面 3 条必红。
    eq("⑥a 现场形态（10-13 vs 10-31 ⇒ 停更 18 天，判红）",
       news_freshness("2026-10-13", "2026-10-31")[0], False)
    eq("⑥a' 落后天数算对（18）", news_freshness("2026-10-13", "2026-10-31")[1], 18)
    eq("⑥b 差 2 天（= 容忍上限）⇒ 仍算新鲜", news_freshness("2026-10-29", "2026-10-31")[0], True)
    eq("⑥c 差 3 天（> 上限）⇒ 判红", news_freshness("2026-10-28", "2026-10-31")[0], False)
    eq("⑥d 当天 ⇒ 新鲜", news_freshness("2026-10-31", "2026-10-31")[0], True)
    eq("⑥e 读不到最新日（空串）⇒ 判红，不许当新鲜", news_freshness("", "2026-10-31")[0], False)
    eq("⑥f 最新日晚于今天（时钟可疑）⇒ 判红", news_freshness("2026-11-02", "2026-10-31")[0], False)
    eq("⑥g 跨年边界（2025-12-30 vs 2026-01-01 ⇒ 2 天，仍新鲜）",
       news_freshness("2025-12-30", "2026-01-01")[0], True)
    eq("⑥h 阈值可注入（max_lag=0 ⇒ 隔一天就红）",
       news_freshness("2026-10-30", "2026-10-31", 0)[0], False)

    # ⑥i **启用开关**两态（Lead 2026-11-01 裁决：代码就位 / 默认关）——
    #     负例化身：把 fail-closed 去掉（"文件在就算启用"）⇒ ⑥i-c / ⑥i-e 必红；
    #     把 gate 改成恒 True ⇒ ⑥i-a / ⑥i-b 必红。
    import tempfile as _tf
    _gd = Path(_tf.mkdtemp(prefix="newsgate_"))
    try:
        _neg = _gd / "不存在.json"
        eq("⑥i-a 开关文件不存在 ⇒ 未启用", gate_state(_neg)[0], False)
        _p = _gd / "a.json"
        _p.write_text(json.dumps({"enabled": False}), encoding="utf-8")
        eq("⑥i-b enabled=false ⇒ 未启用", gate_state(_p)[0], False)
        _p.write_text(json.dumps({"enabled": True}), encoding="utf-8")
        eq("⑥i-c enabled=true 但**没写 approved_by** ⇒ 未启用（fail-closed：没签字就是没批）",
           gate_state(_p)[0], False)
        _p.write_text(json.dumps({"enabled": True, "approved_by": "老板",
                                  "approved_at": "2026-11-01"}), encoding="utf-8")
        eq("⑥i-d enabled=true + approved_by ⇒ **启用**（正常路径不许被误伤）",
           gate_state(_p)[0], True)
        _p.write_text("{ 坏 JSON", encoding="utf-8")
        eq("⑥i-e 坏 JSON ⇒ 未启用", gate_state(_p)[0], False)
        _p.write_text(json.dumps({"enabled": True, "approved_by": "老板",
                                  "until": "2026-10-01"}), encoding="utf-8")
        eq("⑥i-f until 已过期 ⇒ 未启用", gate_state(_p, today="2026-11-01")[0], False)
        eq("⑥i-g until 未过期 ⇒ 启用", gate_state(_p, today="2026-09-30")[0], True)
    finally:
        import shutil as _sh
        _sh.rmtree(_gd, ignore_errors=True)

    if bad:
        print("自检：FAIL")
        for b in bad:
            print(f"  ✗ {b}")
        return 1
    print("自检：全部通过（解析口径 22 例 + 新鲜度 9 例 + 启用开关 7 例；不连网）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="消息面（快讯/新闻）拉取 → 原始层 → 事实层")
    ap.add_argument("--date", default="", help="目标日 YYYY-MM-DD（缺省今天，北京时间）")
    ap.add_argument("--only", default="", help="只跑一个源：cls/em/sina")
    ap.add_argument("--pages", type=int, default=1, help="每源翻页数（回填用）")
    ap.add_argument("--dry-run", action="store_true", help="只报计划，不落盘")
    ap.add_argument("--check", action="store_true",
                    help="**新鲜度判据**：事实层最新日距今天 > --max-lag-days ⇒ rc=1（只读盘，不连网）")
    ap.add_argument("--gate", action="store_true",
                    help="**日更链入口**：读 `_state\\日更\\启用_news.json`，未启用 ⇒ 打印原因 + rc=0 跳过；"
                         "启用 ⇒ 正常拉取（Lead 2026-11-01：代码就位、默认关）")
    ap.add_argument("--max-lag-days", type=int, default=FRESH_MAX_LAG_DAYS,
                    help=f"新鲜度容忍天数（缺省 {FRESH_MAX_LAG_DAYS}；配合 --check）")
    ap.add_argument("--today", default="", help="配合 --check：把『今天』钉死（演练/对拍用）")
    ap.add_argument("--self-test", action="store_true", help="离线自检（纯函数，不连网）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.self_test:
        return _self_test()

    if a.check:
        return check_freshness(today=a.today, max_lag=a.max_lag_days, as_json=a.json)

    if a.gate and not check_gate(as_json=a.json):
        # 未启用 ⇒ **跳过，不是失败**（rc=0）：日更链天天跑这一句，不能把它变成一条日常红。
        return 0

    day = a.date or _now_cst().strftime("%Y-%m-%d")
    want = [a.only] if a.only else list(SOURCES)
    bad = [w for w in want if w not in SOURCES]
    if bad:
        print(f"bad_args: 未知源 {bad}；可用 {list(SOURCES)}", file=sys.stderr)
        return 2

    if a.dry_run:
        print(f"计划：day={day} 源={want} pages={a.pages} "
              f"原始层→{RAW.RAW_ROOT / RAW_DOMAIN} 事实层→{FACT_DIR}")
        return 0

    s = _session()
    out, all_recs, n_raw, t0 = {}, [], 0, time.time()
    for key in want:
        name, fn, src_url = SOURCES[key]
        try:
            texts, recs = fn(s, a.pages)
            rinfo = land_raw(day, key, texts, src_url)
            n_raw += rinfo.get("files") or 0
            out[key] = {"name": name, "ok": True, "records": len(recs), "raw": rinfo}
            all_recs.extend(recs)
            print(f"  {name:10s} 取到 {len(recs):3d} 条 ｜ 原始层 "
                  f"{'落盘' if rinfo.get('files') else '失败:' + str(rinfo.get('error'))}")
        except Exception as e:                                 # noqa: BLE001
            out[key] = {"name": name, "ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}
            print(f"  {name:10s} ✗ {type(e).__name__}: {str(e)[:90]}")

    finfo = merge_fact(day, all_recs) if all_recs else {"skipped": "no_records"}
    ok_n = sum(1 for v in out.values() if v["ok"])
    print(f"完成：{ok_n}/{len(want)} 源可用 ｜ 记录 {len(all_recs)} 条 ｜ "
          f"事实层 {finfo.get('before', 0)} → {finfo.get('after', 0)} 行 ｜ {time.time() - t0:.1f}s")
    if a.json:
        # 2026-12-02（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`（逐字节等价）。
        emit_envelope("快讯日更", ok_n == len(want),
                  data={"day": day, "sources": out, "raw_files": n_raw,
                        "records": len(all_recs), "fact": finfo,
                        "elapsed_s": round(time.time() - t0, 1)})
    return 0 if ok_n else 1


if __name__ == "__main__":
    raise SystemExit(main())
