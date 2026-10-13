# -*- coding: utf-8 -*-
r"""news.py —— **消息面消费**（读事实层 → 按关联度聚合 → 给 Agent 一次读完的摘要）。

## 为什么这样设计（2026-10-13 实测驱动）

`live market` 给了行情面，但 Agent 对"今天出了什么消息、有没有影响持仓的事件"零感知。
消息面的事实层由 `scripts\v2\落地\快讯日更.py` 产出（三源：财联社 / 东财 7×24 / 新浪 7×24）。

## 关联口径（**实测决定的，不是拍的**）

事实层 `symbols` 只有 **~14%** 的行有值（实测 105 行 15 行）——因为
① 大量快讯是宏观/政策/行业（本就不关个股）；② 新浪接口不给关联标的；
③ 东财的 `stockList` 多数是**板块指数**（`90.BK*`）与**港股**（`116.*`），
落地时按规则丢弃（本仓 A 股域没有对应标的）。
⇒ 只靠 `symbols` 匹配持仓**召回太低**，所以这里做**两级关联**：

| 级别 | 判据 | 说明 |
|:--|:--|:--|
| **精确** | 事实层 `symbols` 含该 code | 源侧明确标注 |
| **文本** | 标题/正文含该 code 对应的**股票名** | 补召回；⚠️ 名字是**全表匹配**，会有同名误命中（如"中国"），故只对**持仓/候选**做、且**显式标级别** |

**不猜**：文本命中只作"可能相关"呈现，不当作事实；`render` 里两类分开列。

## 用法

    from . import news
    d = news.digest(days=1, codes=["000723.SZ"])
    print(news.render(d))
"""
from __future__ import annotations

import datetime as _dt
import glob
from pathlib import Path

import duckdb
import pandas as pd

from . import config

FACT_DIR = config.ROOT / "parquet_v2" / "news"


def _files(days: int) -> list[str]:
    """最近 `days` 天的事实层文件（**显式列文件名**，不用 glob 撞 .tmp）。"""
    out = []
    today = _dt.date.today()
    for i in range(max(1, days)):
        d = today - _dt.timedelta(days=i)
        f = FACT_DIR / f"{d.isoformat()}.parquet"
        if f.exists():
            out.append(str(f))
    return out


def load(days: int = 1) -> pd.DataFrame:
    """读事实层（最近 N 天；按时间倒序）。空则返回空表（不抛）。"""
    fs = _files(days)
    if not fs:
        return pd.DataFrame(columns=["ts", "source", "sid", "title", "content",
                                     "url", "symbols", "fetched_at"])
    con = duckdb.connect()
    try:
        df = con.execute(
            "SELECT * FROM read_parquet(?) ORDER BY ts DESC", [fs]).df()
    finally:
        con.close()
    return df


def names_of(codes: list[str]) -> dict:
    """code → 股票名（取 `biz.em_valuation` 最新日的 `name`）。查不到就缺省。"""
    if not codes:
        return {}
    con = duckdb.connect()
    try:
        con.execute("SET threads=4; SET memory_limit='2GB'")
        con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false;")
        config.lake_attach(con, config.BIZ_KEY)
        ph = ",".join("?" * len(codes))
        rows = con.execute(f"""
            SELECT ts_code, name FROM biz.em_valuation
            WHERE trade_date = (SELECT max(trade_date) FROM biz.em_valuation)
              AND ts_code IN ({ph})
        """, codes).fetchall()
        return {r[0]: r[1] for r in rows if r[1]}
    except Exception:                                          # noqa: BLE001
        return {}
    finally:
        con.close()


def digest(days: int = 1, codes: list[str] | None = None, limit: int = 40) -> dict:
    """消息面摘要。`codes` 给了就做两级关联（精确 + 文本），否则只按时间倒序。"""
    df = load(days)
    n_all = len(df)
    if not n_all:
        return {"ok": False, "error": "no_data", "note": f"{FACT_DIR} 下无最近 {days} 天的事实层",
                "hint": "先跑：%PY% scripts\\v2\\落地\\快讯日更.py"}
    df["ts"] = pd.to_datetime(df["ts"], errors="coerce")
    out = {"ok": True, "days": days, "n_total": n_all,
           "by_source": df.groupby("source").size().to_dict(),
           "ts_min": str(df["ts"].min()), "ts_max": str(df["ts"].max()),
           "n_watch": 0, "hit_exact": [], "hit_text": [], "other": []}

    codes = [c for c in (codes or []) if c]
    out["n_watch"] = len(codes)
    if codes:
        names = names_of(codes)
        want = set(codes)
        for _, r in df.iterrows():
            syms = set((r["symbols"] or "").split(",")) - {""}
            title = str(r["title"] or "")
            body = str(r["content"] or "")
            hit = syms & want
            if hit:
                out["hit_exact"].append(_row(r, matched=sorted(hit), level="exact"))
                continue
            # 文本命中：只认**该标的自己的名字**（长度 >= 3 才用，避免"中国"这类泛词误命中）
            nm_hit = [c for c in codes if len(names.get(c) or "") >= 3
                      and (names[c] in title or names[c] in body)]
            if nm_hit:
                out["hit_text"].append(_row(r, matched=nm_hit, level="text"))
            else:
                out["other"].append(_row(r, level="none"))
    else:
        out["other"] = [_row(r, level="none") for _, r in df.iterrows()]

    out["n_exact"] = len(out["hit_exact"])
    out["n_text"] = len(out["hit_text"])
    for k in ("hit_exact", "hit_text", "other"):
        out[k] = out[k][:limit]
    return out


def _row(r, matched=None, level="none") -> dict:
    return {"ts": str(r["ts"]), "source": r["source"], "title": str(r["title"] or "")[:120],
            "content": str(r["content"] or "")[:300], "symbols": r["symbols"] or "",
            "url": r["url"] or "", "matched": matched or [], "level": level}


def render(d: dict) -> str:
    """人读渲染（与 `--json` 共用同一份 data）。"""
    if not d.get("ok"):
        return (f"消息面：无数据（{d.get('note')}）\n  → {d.get('hint') or ''}")
    L = [f"═══ 消息面 · 最近 {d['days']} 天（{d['n_total']} 条）═══",
         f"  时间范围：{d['ts_min']} ~ {d['ts_max']}",
         "  按源：" + " ｜ ".join(f"{k} {v}" for k, v in d["by_source"].items())]
    # ⚠️ 只要**有 watch 标的**就显示两级关联段（哪怕都是 0 条）——
    #    不显示会让人分不清"查过没有相关消息"与"压根没查"（2026-10-13 测试抓到的口径漏洞）。
    if d.get("n_watch") or d.get("n_exact") or d.get("n_text"):
        L.append(f"  🔴 关注标的 {d.get('n_watch', 0)} 只 ｜ 精确相关 {d['n_exact']} 条"
                 f" ｜ 文本命中 {d['n_text']} 条")
        L.append("")
        L.append("【精确相关】（源侧明确标注关联标的）")
        L += [_line(x) for x in d["hit_exact"]] or ["  （无）"]
        L.append("")
        L.append("【可能相关】（标题/正文含标的名称 —— **仅提示，未证实**）")
        L += [_line(x) for x in d["hit_text"]] or ["  （无）"]
    L.append("")
    L.append("【最新快讯】")
    L += [_line(x) for x in d["other"][:20]] or ["  （无）"]
    return "\n".join(L)


def _line(x: dict) -> str:
    sym = f"[{','.join(x['matched']) or x['symbols']}]" if (x["matched"] or x["symbols"]) else ""
    return f"  {x['ts'][5:16]} {x['source']:5s}{sym} {x['title'][:70]}"
