# -*- coding: utf-8 -*-
r"""实时快照通道 —— A 股**当日快照**（协议正本；apps\live 只调用、不重写协议）。

为什么单开（2026-10-12 实测驱动）：
  实盘信号台要在 17:30 日更前拿到"今天这一刻"的行情，真正需要的是**当日部分日线**
  （今开/最高/最低/现价 + 累计量额）。此前实盘侧走 `分钟备用通道.py`（mkline 1min）：
    ① **逐码一请求** —— 实测 994 码 = 994 请求 / 200.7s；
    ② **没有成交额** —— 源不给，下游只能 vol×close 估算；
    ③ **不覆盖北交所**（该通道注释自陈）。
  腾讯 `qt.gtimg.cn` 快照端点一次可**批量**取（实测 100 码/请求 0.05s、500 码/请求 0.05s），
  且**带真实成交额**与分钟级时间戳 —— 才是这条用途的正确通道。

移植来源：`D:\quant_live_open\quant_live\realtime\sources.py`（mootdx 主 / tencent 备，batch=80）。
本模块沿用其**通道结构与字段口径**，单位按本仓归一（见下），并补三条它没有的防线：
分批覆盖校验 / 千码静默失败识别 / 逐码错误记账。

单位（**与 biz.day_adj 同口径**，下游不再换算）：
  price/open/high/low/last_close = 元；vol = **股**（腾讯给"手" ⇒ ×100）；amount = **元**（腾讯给"万元" ⇒ ×1e4）。

字段（腾讯 `v_sh600000="..."` 按 `~` 切分；实测自洽：100×额(万)/量(手) ≈ 现价）：
  [3]现价 [4]昨收 [5]今开 [33]最高 [34]最低 [6]成交量(手) [37]成交额(万元) [30]时间戳(YYYYMMDDHHMMSS)

⚠️ 实测边界（2026-10-12）：
  · 单请求 **1000 码静默失败**（只回 `v_pv_none_match="1"`，HTTP 仍 200）⇒ 必须分批（缺省 80）
    且**整块 0 行要记账**，不许把"没回来"当"没数据"；
  · mootdx（通达信 TCP）本机当下 `quotes()` 恒 0 行（连上 180.153.18.170；与移植源 A-51
    记录的"死服务器"同形）⇒ 缺省顺序仍是 mootdx→tencent，实际由 tencent 兜住；
  · 停牌/无成交：`price <= 0` 一律跳过（不算数据）⇒ 进 missing，由调用方如实声明。

用法（自测；CLI 契约同 .agents\docs\CLI接口规范.md）：
    %PY% scripts\v2\落地\实时快照.py --codes 600000.SH,000001.SZ
    %PY% scripts\v2\落地\实时快照.py --file codes.txt --batch 80 --json
"""
_KNOWN_FLAGS = ("--codes", "--file", "--batch", "--source", "--json")

import json
import os
import sys
import time

#: 单请求标的数（移植源实测：全市场 5206 只 26s→11s@80；本机实测 1000 码会静默失败）
DEFAULT_BATCH = 80

#: 收盘 HHMM（部分日线的"走完"判据由调用方用 as_of 比它得出）
MARKET_CLOSE_HM = "1500"

#: 通道顺序：主 = 通达信 TCP，备 = 腾讯 HTTP（与移植源 source_order 一致）
DEFAULT_SOURCE_ORDER = ("mootdx", "tencent")

#: 绕开 Windows 系统代理（与落地层其余脚本一致；腾讯端点对代理敏感）
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)


# ---------------------------------------------------------------- 纯函数（可离线测）

def ts_code_of(code: str) -> str:
    """归一为 `600000.SH` 形式：带后缀以后缀为准；裸 6 位码按号段推断。"""
    s = str(code).strip().upper()
    if "." in s:
        num, suf = s.split(".", 1)
        return f"{num.strip().zfill(6)}.{suf.strip()}"
    num = s.zfill(6)
    if num[:2] in ("43", "83", "87", "92"):      # 北交所（920xxx 是新段，勿被 9→沪 规则吃掉）
        return f"{num}.BJ"
    if num[0] in ("6", "9"):
        return f"{num}.SH"
    return f"{num}.SZ"


def tx_symbol(code: str) -> str:
    """腾讯端点前缀：sh / sz / bj。"""
    t = ts_code_of(code)
    num, suf = t.split(".")
    pfx = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(suf)
    if pfx is None:
        pfx = "sh" if num[0] in ("6", "9") else ("bj" if num[:2] in ("43", "83", "87", "92") else "sz")
    return pfx + num


def chunks(seq, n):
    """等长切块（分批请求用；纯函数）。"""
    n = max(1, int(n))
    seq = list(seq)
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def _f(v):
    try:
        x = float(v)
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def _pos(v):
    """价格类字段：<=0 视为"无"（停牌/未开盘），不造 0 价。"""
    x = _f(v)
    return None if x is None or x <= 0 else x


def parse_tencent_text(text: str) -> dict:
    """腾讯快照响应 → {6位码: bar}（**纯函数**，单位见模块头）。"""
    out: dict = {}
    for line in str(text).split(";"):
        if "=" not in line or "~" not in line:
            continue
        p = line.split("~")
        if len(p) < 38:
            continue
        num = str(p[2]).strip()[-6:].zfill(6)
        if not num.isdigit():
            continue
        px = _f(p[3])
        if px is None or px <= 0:                 # 停牌/无成交：不算数据
            continue
        vol_lot, amt_wan = _f(p[6]), _f(p[37])
        out[num] = {
            "raw_open": _pos(p[5]), "raw_high": _pos(p[33]), "raw_low": _pos(p[34]),
            "raw_close": px, "last_close": _f(p[4]),
            "vol": None if vol_lot is None else vol_lot * 100.0,       # 手 → 股
            "amount": None if amt_wan is None else amt_wan * 1e4,      # 万元 → 元
            "quote_ts": str(p[30]).strip(),
        }
    return out


# ---------------------------------------------------------------- 通道

def _fetch_tencent(codes, batch, timeout):
    """腾讯 HTTP 快照（唯一必需通道）。返回 (bars, errors, n_requests)。"""
    import requests
    sess = requests.Session()
    sess.trust_env = False
    sess.headers.update({"User-Agent": "Mozilla/5.0"})
    bars, errors, n_req = {}, {}, 0
    for blk in chunks(codes, batch):
        n_req += 1
        try:
            r = sess.get("https://qt.gtimg.cn/q=" + ",".join(tx_symbol(c) for c in blk),
                         timeout=timeout)
            r.encoding = "gbk"
            got = parse_tencent_text(r.text)
        except Exception as e:                                  # noqa: BLE001
            errors.update({c: f"tencent: {type(e).__name__}: {str(e)[:80]}" for c in blk})
            continue
        if not got:
            # 静默失败识别：HTTP 200 但整块 0 行（none_match / 超量 / 空响应）
            hint = "pv_none_match（码不匹配或单请求超量）" if "pv_none_match" in r.text else "空响应"
            errors.update({c: f"tencent: 整块 0 行（{hint}，本块 {len(blk)} 码）" for c in blk})
            continue
        for c in blk:
            b = got.get(c.split(".")[0])
            if b is not None:
                bars[c] = {**b, "source": "tencent"}
        for c in blk:
            if c not in bars:
                errors.setdefault(c, "tencent: 无该码返回（停牌/退市/码不匹配）")
    return bars, errors, n_req


def _fetch_mootdx(codes, batch, timeout):
    """通达信 TCP 快照（主源，含量/额/五档）。连不上/0 行 ⇒ 返回空，交给 failover。"""
    from mootdx.quotes import Quotes
    client = Quotes.factory(market="std", timeout=timeout)
    bars, errors, n_req = {}, {}, 0
    now_ts = time.strftime("%Y%m%d%H%M%S")
    for blk in chunks(codes, batch):
        n_req += 1
        try:
            df = client.quotes(symbol=[c.split(".")[0] for c in blk])
        except Exception as e:                                  # noqa: BLE001
            errors.update({c: f"mootdx: {type(e).__name__}: {str(e)[:80]}" for c in blk})
            continue
        if df is None or not len(df):
            errors.update({c: "mootdx: 整块 0 行（死服务器/未选到可用节点）" for c in blk})
            continue
        by_num = {str(r.get("code", "")).zfill(6): r for _, r in df.iterrows()}
        for c in blk:
            r = by_num.get(c.split(".")[0])
            if r is None:
                continue
            px = _f(r.get("price"))
            if px is None or px <= 0:
                continue
            vol_lot, amt = _f(r.get("vol")), _f(r.get("amount"))
            bars[c] = {
                "raw_open": _pos(r.get("open")), "raw_high": _pos(r.get("high")),
                "raw_low": _pos(r.get("low")), "raw_close": px,
                "last_close": _f(r.get("last_close")),
                "vol": None if vol_lot is None else vol_lot * 100.0,   # 手 → 股
                "amount": amt,                                          # 元（TDX 原始）
                "quote_ts": now_ts,                                     # TDX 快照无逐笔时间戳
                "source": "mootdx",
            }
    return bars, errors, n_req


#: 通道注册表（测试可注入假通道验 failover 语义）
SOURCES = {"mootdx": _fetch_mootdx, "tencent": _fetch_tencent}


def fetch_snapshot(codes, *, batch: int = DEFAULT_BATCH, timeout: float = 8.0,
                   source_order=DEFAULT_SOURCE_ORDER) -> dict:
    """按 order 依次取**当日快照**，覆盖率 ≥80% 即停（与移植源同判据）。

    返回 {source, bars, coverage, missing, errors, requests, as_of, ts, batch}。
    **全部通道都取不到 ⇒ bars={}**，由调用方 fail-closed（本函数不抛，便于上层把
    "通道挂"与"今天没事做"分开记账）。
    """
    codes = [ts_code_of(c) for c in codes if str(c).strip()]
    if not codes:
        raise ValueError("实时快照：标的集为空")
    bars, errors, used, n_req = {}, {}, None, 0
    for name in source_order:
        fn = SOURCES.get(name)
        if fn is None:
            continue
        try:
            part, errs, nr = fn(codes, batch, timeout)
        except Exception as e:                                  # noqa: BLE001
            part, errs, nr = {}, {c: f"{name}: {type(e).__name__}: {str(e)[:80]}" for c in codes}, 1
        n_req += nr
        for c, b in part.items():
            bars.setdefault(c, b)
        for c, msg in errs.items():
            if c not in bars:
                errors[c] = msg
        if part:
            used = name
        if len(bars) / len(codes) >= 0.8:
            break
    missing = [c for c in codes if c not in bars]
    ts = max((b.get("quote_ts") or "" for b in bars.values()), default="")
    return {"source": used, "bars": bars, "coverage": len(bars) / len(codes),
            "missing": missing, "errors": errors, "requests": n_req,
            "as_of": ts[8:12] if len(ts) >= 12 else "", "ts": ts, "batch": int(batch)}


# ---------------------------------------------------------------- CLI

def _parse_argv(argv):
    opts: dict = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--codes", "--file", "--batch", "--source"):
            opts[a] = argv[i + 1]
            i += 2
            continue
        i += 1
    return opts


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("实时快照")


def main(argv) -> int:
    opts = _parse_argv(argv)
    src = opts.get("--codes")
    if src:
        codes = [c.strip() for c in src.split(",") if c.strip()]
    elif opts.get("--file"):
        codes = [l.strip() for l in open(opts["--file"], encoding="utf-8")
                 if l.strip() and not l.startswith("#")]
    else:
        print("bad_args: 需要 --codes 或 --file（--help 看用法）", file=sys.stderr)
        return 2
    order = tuple((opts.get("--source") or ",".join(DEFAULT_SOURCE_ORDER)).split(","))
    res = fetch_snapshot(codes, batch=int(opts.get("--batch") or DEFAULT_BATCH),
                         source_order=order)
    if "--json" in argv:
        meta = {k: v for k, v in res.items() if k != "bars"}
        meta["n_bars"] = len(res["bars"])
        meta["sample"] = {c: res["bars"][c] for c in list(res["bars"])[:3]}
        # 🔴 DEF-20261026-41：走 **envelope**（schema=1）—— CLI 契约对 Python 侧同样成立。
        # 消费方不受影响：`apps/live/quotes.py` 是 `from 实时快照 import fetch_snapshot`
        # （**import 函数**，不解析本脚本的 stdout）。
        print(json.dumps({"schema": 1, "ok": bool(res["bars"]),
                          "command": "实时快照", "data": meta}, ensure_ascii=False))
    else:
        sys.stderr.write(f"通道={res['source']} 取到 {len(res['bars'])}/{len(codes)}"
                         f"（覆盖 {res['coverage']*100:.1f}%）请求 {res['requests']} 次"
                         f"；截至 {res['as_of'] or '—'}\n")
        for c in list(res["bars"])[:5]:
            b = res["bars"][c]
            print(f"  {c} 开{b['raw_open']} 高{b['raw_high']} 低{b['raw_low']} 现{b['raw_close']}"
                  f" 量{b['vol']}股 额{b['amount']}元 {b['quote_ts']} [{b['source']}]")
    return 0 if res["bars"] else 1


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from _cli import guard_argv
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=("--codes", "--file", "--batch", "--source"),
               command="实时快照")
    raise SystemExit(_LOG.run(main, sys.argv[1:]))
