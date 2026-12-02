# -*- coding: utf-8 -*-
r"""原始层落盘骨架（**唯一实现**）：「分页缓冲 → 合并 → 只增不减落盘」。

一句话
======
**一次 HTTP 响应 = 一片**（`Shard`）；一个作用域内同一个键（`(域, 日, 标识)`）的多片，
在作用域退出时合并成**一个 JSON 数组**（`[<片1原文>,<片2原文>,…]`）落成**一份**原始层文件；
落盘前做「**只增不减**」检查（fail-closed）。

为什么要缓冲/合并（2026-10-13 实测踩到）
========================================
分页响应会**互相覆盖**：1m × 2 天 = 2 页，若每页写同一个文件名，后写的把先写的顶掉
（`195,862 B` 被 `183,599 B` 覆盖），**丢的是第一页**，而文件名 / sha 校验 / 索引 /
门禁覆盖判据**全都正常** ⇒ **静默丢数据**。故一律缓冲到作用域退出时合并。

为什么要「只增不减」（2026-10-18 四份实现收敛时补全）
=====================================================
重跑同一天时，若本次拿到的分片比已落盘的少（限流丢页 / 中途失败），**拒绝覆盖**并告警：
原始层是"当前已知的源原样"，不该被更差的一份替换（若放行，一次不完整重跑会把完整的
那份抹掉，而 `.meta` / 索引看起来一切正常）。**新载荷变短属于"源抖动"还是"真修正"，
本模块无法判定 ⇒ 一律 fail-closed 拒写 + 记日志 + 留痕（`kept_records()`）。**

为什么是"唯一实现"（收敛前后）
==============================
同一件事原先有 **4 份**实现、**512 行**（审计：`工作区\架构审查_20261018\队友产出\
audit-domains_域隔离与重复实现.md` §3.1），并且已经漂移出 5 处行为差：
`_cryptosrc.py`（A，绑在加密域 `HttpClient` 上）· 本模块（B，A 股侧通用助手）·
`落地\公告日更.py`（C）· `落地\研报日更.py`（D）。
现在 A/B/C/D **共用本模块**，各自只留"接线"（谁在什么时机 `feed` / 用什么 ident）。

差异表（5 处审计实测的分歧 + 本轮新发现的第 6 处；**逐条参数化或统一，不留静默差**）
====================================================================================
| # | 分歧点 | 旧形态（A/B/C/D） | 本轮处置 |
|:--|:--|:--|:--|
| 1 | **只增不减（拒写）** | **只有 C/D 有**；A/B 没有 ⇒ 一次不完整重跑会把完整的那份抹掉 | **统一默认开**（`guard=True`）：A/B 补上。对照数不再"读载荷数元素"，改读 `.meta.note` 的 `xNchunks`（理由见 `existing_chunks`：Binance 单页就是 `[{…}]`，"元素个数"会把 1 页的 1000 行当 1000 片 ⇒ 反过来拒掉更完整的重跑）。**2026-10-23 再加一层**：拒写只在**同一请求作用域**（`.meta.params.batch`）内生效 —— 跨作用域的片数不可比（区间 54 片 vs 单日 9 片），见 `existing_scope` |
| 2 | **分片元数据** | A 已按分片记（E-05 事故的修法）；B/C/D 只记"第一条"（`.meta` 会撒谎：`params` 说第一页、载荷是全部页） | **统一按分片记**：`flush` 恒把 `chunks=[{index,url,params,sha256,bytes}…]` 交给 `原始层.write`。单片写入时与旧的自动补记**逐字节相同** |
| 3 | **首页探针标签** | 只有 C 有 `_raw_mark_probe`（首页探针 + 主扫描重复取第 1 页 ⇒ 合并数组里有"同一页两片"） | 收进 `RawWriter.mark_probe()`；C 继续用，其余不用（不用即无副作用） |
| 4 | **覆盖区间 / 归档日** | 只有 A 有 `_cover_of_payload` / `_cover_of_chunks`（**先读字节**，分页中途失败时不夸大区间）与 `_raw_day_of`（按**请求区间起点**归档，不是运行日） | 参数化：`cover_style="payload-bytes"`（A 用；其余 `None` 走平台的 `cover_from_params`）+ 归档日由调用方传 `day`。⚠️ `payload-bytes` 是**加密域口径**（扫 13 位毫秒时间戳），别的域别开 |
| 5 | **note 形态** | A/B：`http-bytes`[` xNchunks`]；C/D：`http-bytes xNchunks [标签×数]` | 参数化 `note_style="plain"`（A/B）/`"layout"`（C/D）——**两种形态逐字节保留**（`.meta` 可比对，改形态等于改元数据） |
| 6 | **`partial`（半截文件标记）** | **只有 A 有**（异常退出 ⇒ `meta.partial` + `cover.partial` + note 后缀；2026-10-18 包 F 回补实测抓到：不打标的话 `.meta.cover` 会声称覆盖整个请求窗口） | 参数化 `partial=`：A 传自己的标志；**B/C/D 本轮仍传 False**（不统一 —— 理由：给它们打开会让现存 partial 文件的 `.meta.cover` 从"可作覆盖依据"变成"拒绝作依据"，进而让 `质检\原始层质检.py` 的 RW-1 在 ann/rep 上多报缺口、要补拉；这是**扩大生产行为变更面**的动作，超出"补保护 + 按分片记"的任务边界，已登记为后续项） |

另有两处**文案级**统一（不影响任何字节与判据）：① 拒写/落盘失败的告警文本由本模块出
（A/B 旧文本是"写失败"、C/D 是"落盘失败（缺口由补拉兜）"⇒ 现在统一，且拒写提示按域给
`refuse_hint`）；② C/D 的 `log` 与 `_raw_note`、A/B 的 `print` 都只是**日志汇**（`log=` 回调），
不影响落盘。

契约（对调用方）
================
    set_raw(enabled=None) -> dict        # 进程内开关；None = 只读状态
    raw_state() -> dict                  # {"enabled","env","override","kept"}
    RawWriter(domain=..., day=..., ident=..., url=..., params=...,
              tag_default=..., note_style=..., cover_style=..., guard=..., log=...)
        .feed(r, tag=, url=, params=)    # 攒一片（只取 r.content，不做任何加工）
        .mark_probe(i)                   # 把第 i 片标成 probe
        .flush() -> dict                 # 合并 + 只增不减 + 落盘；**绝不抛**
    raw_scope(http, domain=..., day=..., ident=..., url=..., params=...) -> 写入器
    WriterRegistry(domain=..., **写入器默认参数) -> 登记表（深调用点：C/D 的 `_raw_land`）
        .get(day=, ident=) -> RawWriter / .flush(ident) -> dict
    existing_chunks(domain, day, ident) -> int                # 已落盘那份的分片数
    kept_records() -> list[dict]                              # 拒写留痕（进程内）

用法
====
    from _原始层助手 import raw_scope, set_raw

    set_raw(None)                              # 只读状态；True/False 覆盖
    with raw_scope(http, domain="eastmoney", day=日期, ident="lhb_2026-10-09",
                   url=API, params=params) as w:
        for pg in range(1, pages + 1):         # 分页循环
            r = http.get(...)
            w.feed(r)                          # 只看 r.content，不做任何加工

⚠️ 一个作用域 = **一份**原始层文件。同作用域内多次 `feed()` ⇒ 合并成一个 JSON 数组
（`[<页1原文>,<页2原文>,…]`，逐片可还原）；单次 `feed()` ⇒ 逐字节等于源响应。

判据（改这里必须跑）
====================
  ① `工作区\架构审查_20261018\原始层对拍\对拍原始层.py` —— **逐字节对拍**：同一
     domain/day/ident、同一批分页载荷、同一套调用序列，喂给"旧实现"（`git show HEAD:` 的
     基线快照）与"现实现"，落盘的 `.gz`／`.meta`／`_index`／stdout **必须逐字节相同**；
     已知行为差按白名单**恰好**断言（多一处少一处都红）。带 `--selftest`（3 处人为变异
     必须判红 = 判据自证）。**只在临时目录跑**，并逐文件核验真原始层没被碰过。
  ② `工作区\架构审查_20261018\原始层对拍\_开关一致性判据.py` —— `ADATA_RAW_LAYER=0/1`
     两档 × 四份实现，落盘份数必须分别是 0 / ≥4（审计 §3.4 点名的"风险最高的一行"）。
  ③ `scripts\v2\_cryptosrc.py --self-test` 的 ⑧⑨（A 的拒写 / 不误拒；负例自证见
     `工作区\架构审查_20261018\原始层对拍\_自证_A拒写关掉会红.py`，**门禁「加密源（自检）」会跑**）
  ④ `scripts\v2\质检\落地回归.py`（第 16 域 160 例，含东财/期货/财务三家的 `--self-test`）
     ＋ `scripts\v2\质检\原始层质检.py`（RW-1/RW-2/RW-3）
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from contextlib import contextmanager
from typing import Any, NamedTuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: 进程内开关；`None` = 不干预（只看环境变量 `ADATA_RAW_LAYER`）。
_ENABLED: bool | None = None

#: 拒写留痕（进程内）：每次"只增不减"拒写记一条，供自检/报告消费。
#: ⚠️ 只在进程内 —— 落盘的留痕是那条**告警日志**（统一的 `log=` 汇）。
_KEPT: list[dict] = []


def set_raw(enabled: bool | None = None) -> dict:
    """开/关原始层落盘；`None` = 只读状态（不改）。返回当前状态。"""
    global _ENABLED
    if enabled is not None:
        _ENABLED = bool(enabled)
    return raw_state()


def raw_state() -> dict:
    return {"enabled": _on(), "env": os.environ.get("ADATA_RAW_LAYER", "1"),
            "override": _ENABLED, "kept": len(_KEPT)}


def _on() -> bool:
    if _ENABLED is False:
        return False
    return os.environ.get("ADATA_RAW_LAYER", "1").strip().lower() not in (
        "0", "false", "no", "off")


def kept_records() -> list[dict]:
    """拒写留痕：每条 = `{domain, day, ident, new_chunks, old_chunks, at}`（进程内）。"""
    return [dict(r) for r in _KEPT]


def _print_log(msg: str) -> None:
    """缺省日志汇：`"  " + msg` 打印（带 flush，供计划任务/编排器捕获）。

    🔴 **缩进由日志汇负责**，消息本体不带前导空格（2026-10-18 逐字节对拍逼出来的）：
    四份实现渲染出来的告警行**都以 2 个空格起**，但成因不同 —— A/B 把空格写在消息里、
    `公告日更.log()` 不做缩进、`研报日更._raw_note()` 自己加 `"  "`。统一成"消息不带空格 +
    汇加缩进"之后，四边的 stdout **逐行相同**（D3 场景，见对拍夹具）。
    """
    try:
        print("  " + msg, flush=True)
    except Exception:                                        # noqa: BLE001
        pass


# ---------------------------------------------------------------- 纯函数：字节、note、覆盖区间

def join_chunks(parts: list[bytes]) -> bytes:
    """同键的多份响应拼成**一个 JSON 数组**（保留每片原始字节，逐片可还原）。

    形状：`[<片1原文>,<片2原文>,…]` —— 单分片时不拼（保持与源逐字节一致）。
    ⚠️ `原始层._chunk_docs` 的一致性守卫按 `len(parts)+1` 计框架字节，改这里要同步改那儿。
    """
    return b"[" + b",".join(bytes(p) for p in parts) + b"]"


def sha256_hex(b: bytes) -> str:
    """载荷字节的 sha256 十六进制（逐分片元数据与对拍夹具都用它）。"""
    import hashlib as _h
    return _h.sha256(bytes(b)).hexdigest()


def payload_of(r: Any) -> tuple[bytes, bool]:
    """响应 → `(源原样字节, 是否重序列化)`。

    优先 `r.content`（真·源原样）；**只有拿不到响应体时**才退化 `json.dumps(r.json())`，
    并把 `True` 传出去留痕（旧实现里 B 写进 note、C/D 写进分片标签）。
    """
    try:
        return bytes(r.content), False
    except Exception:                                        # noqa: BLE001
        return json.dumps(r.json(), ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8"), True


class Shard(NamedTuple):
    """一片 = 一次 HTTP 响应的原样字节 + 它的出处（url/params 供 `.meta` 逐片登记）。"""
    tag: str
    payload: bytes
    url: str
    params: dict


def note_for(shards: list, *, base: str = "http-bytes", style: str = "plain") -> str:
    """按形态生成 `.meta.note`（**两种形态逐字节保留**，见模块头差异表 #5）。

    - `plain`（A/B）：`http-bytes` / `http-bytes xNchunks`（单片时**不带**计数 —— 旧形态如此）
    - `layout`（C/D）：`http-bytes xNchunks [标签×数 …]`（标签按**首次出现顺序**）
    """
    n = len(shards)
    if style == "layout":
        counts: dict = {}
        for s in shards:
            counts[s.tag] = counts.get(s.tag, 0) + 1
        layout = " ".join(f"{k}×{v}" for k, v in counts.items())
        return f"{base} x{n}chunks [{layout}]"
    return base + (f" x{n}chunks" if n > 1 else "")


def _ms_to_day(ms: int) -> str:
    import datetime as _dt
    return _dt.datetime.fromtimestamp(int(ms) / 1000.0,
                                      tz=_dt.timezone.utc).strftime("%Y-%m-%d")


def cover_of_payload(payload: bytes) -> dict | None:
    r"""从**载荷字节**推这份响应覆盖的数据日区间 → `{"start","end","src":"payload"}`。

    🔴 为什么不直接用请求参数（2026-10-18 实测，包 F 回补时抓到）：分页**中途失败**时
    作用域仍会把已成功的那几页落盘，而"按参数推"的覆盖区间是**整个请求窗口**
    ⇒ 实测一份只有 10-13~10-16 的 1m 文件声称自己覆盖到 10-17 ⇒ 续跑判据被它骗过、
    缺口留在原地（覆盖判据**从字节读**才把它照出来）。这里改成从字节里扫时间戳：
    Binance 的 klines/funding/data 三类载荷都带毫秒时间戳（`openTime`/`fundingTime`/
    `timestamp`，或数组首元素），且都落在**同一个窄区间**（2020-09 之后、2030 之前）。
    ⚠️ 只取 min/max 两个端点（不做逐条日期集合）—— 精确的"哪几天"由判据侧的结构化 prober
    （`质检\原始层质检.py::probe_*`）负责；这里只保证「元数据不夸大」。
    扫不到（形态不认识）⇒ 返回 None，调用方退回请求参数并标 `src="chunks"`。
    ⚠️ **加密域口径**：别的域（公告/研报/A 股）默认**不要**开（`cover_style=None`），
        否则会把载荷里任何 13 位数字当成时间戳。
    """
    # 13 位毫秒：1.6e12(2020-09)~1.9e12(2030) 这一段才是"时间戳"，别的量级不认（**不猜**）
    ms = [int(m) for m in re.findall(rb"\b1[6-9][0-9]{11}\b", payload)]
    if not ms:
        return None
    return {"start": _ms_to_day(min(ms)), "end": _ms_to_day(max(ms)), "src": "payload"}


def cover_of_chunks(shards: list, payload: bytes = b"") -> dict | None:
    """覆盖区间：**先看字节**（`cover_of_payload`），扫不到才用各分片请求区间的并集。

    为什么要并集（兜底路径）：一份文件可能由多页拼成（Binance 1m × 多日 = 多页），
    每页各带一个请求区间；覆盖判据要回答的是"**这份文件里有没有 D 那天的字节**"。
    认不出（无时间参数、也不认形态）⇒ 返回 None，`原始层.write` 会退到"按首片参数推"。

    🔴 2026-10-27（DEF-20261027-08）：**字节推出来的 cover 必须与请求窗口取交集**。
        实测（`0GUSDT.funding.gz.meta`）：请求窗口是 `10-24 00:00 ~ 10-24 23:59:59`，
        但资金费按**结算时刻**记，窗口末那条结算落在 `10-25 00:00` ⇒ 按载荷 min/max 推出的
        `cover` 声称覆盖到 **10-25** ⇒ `.meta.partial=True`（而 `10-25` 其实并不完整）
        ⇒ `--from-raw` 拒收、`--raw-only` 重取**还会产出同样的 cover** ⇒ 那批文件
        **永远清不掉**（实测 542 个 funding 卡在 10-25 这一天，重取两轮纹丝不动）。
        钳到窗口内才是"这份字节到底覆盖了哪几天"的真话。**这是修口径，不是放宽判据**
        （拒收 partial 的规则一个字没改；改的是"什么叫 partial"）。
    """
    import 原始层 as _R

    los, his = [], []
    for s in shards or []:
        g = _R.cover_from_params(dict(getattr(s, "params", None) or {}))
        if not g:
            continue
        if g.get("start"):
            los.append(g["start"])
        if g.get("end"):
            his.append(g["end"])
    win = (min(los), max(his)) if (los or his) else None

    got = cover_of_payload(payload) if payload else None
    if got:
        if win:
            s0, e0 = got.get("start"), got.get("end")
            ns = max(s0, win[0]) if s0 else win[0]
            ne = min(e0, win[1]) if e0 else win[1]
            if ns <= ne:                     # 交集非空才钳；空交集说明形态异常，保持原样交给判据
                got = {**got, "start": ns, "end": ne}
        return got
    if not win:
        return None
    return {"start": win[0], "end": win[1], "src": "chunks"}


# ---------------------------------------------------------------- 「只增不减」的对照数

def existing_chunks(domain: str, day: str, ident: str) -> int:
    """已落盘那份的**分片数**（文件不在 / 读不回 / 坏元数据都当 0：宁可覆盖，也别卡住取数）。

    读法两层（2026-10-18 收敛时定，**与 C/D 原口径的关系写在这里**）：
      ① **`note` 里的 `xNchunks`** —— 写入方自己记的份数，四份实现都写这个形态：
         A/B 单片写 `http-bytes`（无 `xN` ⇒ 1 片）、多片写 `http-bytes xNchunks`；
         C/D 恒写 `http-bytes xNchunks [布局]`。
         ⇒ 有 `note` 就**以它为准**（这是"写入时刻的真实份数"，比从载荷猜硬得多）。
      ② `note` 存在但没有 `xN` ⇒ **1 片**（单片写入）。
      ③ 没有 `.meta` / `note` 空（人工放置的存量）⇒ 退到 C/D 原来的"读载荷"口径：
         载荷是 JSON 数组 ⇒ 元素个数，否则 1；读不回 ⇒ 0。

    🔴 为什么不默认"读载荷数元素"（本轮定下的坑，**踩过一次**）：载荷是 JSON 数组有
    两种完全不同的含义 ——「多页容器 `[页1,页2,…]`」与「**单页里的一批记录**」
    （Binance kline/funding 的单页恰恰是 `[{…},{…}]`）。按元素个数当份数，会把**单页的
    1000 行算成 1000 片** ⇒ 下一次 2 片的正常重跑被判"变少"而**拒写**
    （越保护越坏：更完整的重跑被挡住）。加密域的 `.meta` 本来就逐分片诚实（①已准），
    故只在"没有 note"的存量上退化用 ③。

    ⚠️ **已知边界（方向：保护偏弱）**：`note` 形态是 2026-10-13 起才写 `xNchunks` 的；
    更老的存量若既无 `note` 又是"页 = JSON 数组"（如 fut 的 JSONP 响应）⇒ 只当 1 片，
    保护从**下一次写入**起才精确。这是记录的取舍，不是静默项。

    🔴 2026-10-23：本函数只回答"**已落盘那份有几片**"；**能不能比较**由调用方（`merge_and_write`）
    按 `existing_scope` 决定 —— 跨作用域比片数是没有意义的（见 `existing_scope`）。
    """
    try:
        import 原始层 as _R
        if not _R.has(domain, day, ident):
            return 0                                             # 那份文件不在 ⇒ 没有"已落盘"
        meta = _R.read_meta(domain, day, ident)
    except Exception:                                        # noqa: BLE001
        return 0
    if not meta:
        return _payload_chunks(domain, day, ident)           # ③ 没有 .meta
    note = str(meta.get("note") or "")
    hit = re.search(r"x(\d+)chunks", note)
    if hit:
        return int(hit.group(1))                             # ①
    if note.strip():
        return 1                                             # ②
    return _payload_chunks(domain, day, ident)               # ③ note 空


def existing_scope(domain: str, day: str, ident: str) -> str:
    """已落盘那份的**请求作用域** = `.meta.params.batch`；`""` = 该写入方不声明作用域。

    为什么需要它（2026-10-23，DEF-20261021-05）：`existing_chunks` 数的是"有几片"，
    而**片数只在同一个请求作用域内可比** —— 一次跨日区间请求（东财 `10-13~10-21` = 54 片）
    与一次单日请求（`10-21~10-21` = 9 片）落在同一个 `(域, 日, 标识)` 上时，`9 < 54`
    是**口径不同**，不是"这次拿到的更少"。旧口径一律当"变少"⇒ 拒写：
    实测代价 = 东财 `raw/eastmoney/2026-10-21/margin.gz` 被那晚的区间残骸长期占住，
    该日**单日的真字节永远写不进去**（`东财质检` A8 只能报"跨日区间残留，逐日不可判"）。

    ⚠️ 只在**写入方自己声明了 `params.batch`** 时才有意义。目前只有 `东财落地.py` 声明
    （`{数据集}_{起}~{止}`）；加密/公告/研报/期货的 `params` 是**源的请求参数**、没有 `batch`
    ⇒ 两边都是 `""` ⇒ 比较照旧进行（**它们的行为一行没变**，含 `_cryptosrc --self-test` ⑧⑨）。
    """
    try:
        import 原始层 as _R
        meta = _R.read_meta(domain, day, ident)
    except Exception:                                        # noqa: BLE001
        return ""
    if not isinstance(meta, dict):
        return ""
    params = meta.get("params")
    return str((params if isinstance(params, dict) else {}).get("batch") or "")


def _shard_scope(shards: list) -> str:
    """本次写入的请求作用域（取**首片**的 `params.batch`；与 `.meta.params` 同源）。"""
    if not shards:
        return ""
    return str(dict(getattr(shards[0], "params", None) or {}).get("batch") or "")


def payload_records(payload: bytes) -> int | None:
    """载荷里的**记录数**（去重后的自然键），算不出 ⇒ `None`。

    为什么要它（DEF-20261130-01，2026-12-02 实测）：公告域的载荷是"逐页响应拼成的 JSON 数组"，
    **片数 = 页数 × 重试轮次**，不是数据量 —— 11-24 落盘 95 片含 2 轮、11-27 落盘 121 片含 3 轮；
    而第二天凌晨补拉**只跑 1 轮**（52/47 片）却含**更多记录**（1544/1394 vs 1381/1194）。
    旧判据按片数比较 ⇒ 把更完整的 1544 条挡在门外、保护了残缺的那份（反向保护）。

    识别形状：`[{..., "announcements": [...]}, ...]` ⇒ 数 `announcementId` 去重；
    其他形状（加密/研报/期货的载荷、单页 JSON、非 JSON）⇒ `None`（调用方退回片数口径，行为不变）。
    """
    try:
        v = json.loads(payload)
    except Exception:                                            # noqa: BLE001
        return None
    if not isinstance(v, list) or not v or not isinstance(v[0], dict):
        return None
    if "announcements" not in v[0]:
        return None
    ids = set()
    for it in v:
        if not isinstance(it, dict):
            return None
        for a in it.get("announcements") or []:
            if isinstance(a, dict):
                ids.add(str(a.get("announcementId")))
    return len(ids)


def existing_records(domain: str, day: str, ident: str) -> int | None:
    """已落盘那份的**记录数**；读不出 / 形状不认识 ⇒ `None`（= 该域不支持记录数口径）。"""
    try:
        import 原始层 as _R
        if not _R.has(domain, day, ident):
            return None
        return payload_records(_R.read(domain, day, ident) or b"")
    except Exception:                                            # noqa: BLE001
        return None


def _payload_chunks(domain: str, day: str, ident: str) -> int:
    """**退路口径**（= C/D 原 `_raw_old_chunks`）：载荷是 JSON 数组 ⇒ 元素个数，否则 1。

    只在"没有诚实元数据"的存量上才走到这里（见 `existing_chunks` 的边界说明）。
    """
    try:
        import 原始层 as _R
        old = _R.read(domain, day, ident)
        if not old:
            return 0
        v = json.loads(old)
        return len(v) if isinstance(v, list) else 1
    except Exception:                                        # noqa: BLE001
        return 0


# ---------------------------------------------------------------- 合并 + 落盘（唯一入口）

def merge_and_write(*, domain: str, day: str, ident: str, shards: list,
                    note_base: str = "http-bytes", note_style: str = "plain",
                    cover_style: str | None = None, partial: bool = False,
                    guard: bool = True, log=None,
                    refuse_hint: str = "（缺页由 --补漏/凌晨补拉重取）") -> dict:
    """把同键的多片合并成一份落进原始层（含「只增不减」拒写）。**绝不抛。**

    返回（超集，各调用方各取所需）：
        `{files, chunks, kept?, skipped?, new?, changed?, bytes?, path?, error?, failed?}`
        - `files`：**实际落盘份数**（0 或 1）；拒写 / 开关关 / 写失败都是 0
        - `kept=True`：因"只增不减"**拒写**（已落盘那份更多片，保留它）
        - `failed=1`：写异常或 `原始层.write` 返回 `error`

    🔴 「只增不减」的比较条件是 **同作用域 + 片数变少**（2026-10-23 收窄）：
    `old_scope == new_scope`（两边 `.meta.params.batch`）时才拒写；作用域不同（如区间
    54 片 → 单日 9 片）⇒ 片数不可比，**按新作用域重写**并打一行告警留痕。
    ⚠️ 这意味着跨作用域重写会**丢掉旧作用域的那份字节**：可接受的理由是新口径
    （东财 2026-10-23 起逐日一份）本身就不再需要跨日区间文件，而"区间文件占住目录日"
    会让当天的真字节永远写不进去。不声明 `batch` 的写入方（加密/公告/研报/期货）两边都是
    `""` ⇒ 行为与改动前**逐位相同**。
    """
    n = len(shards)
    if not domain or not ident or n == 0:
        return {"files": 0, "chunks": 0}
    payload = bytes(shards[0].payload) if n == 1 else join_chunks([s.payload for s in shards])
    note = note_for(shards, base=note_base, style=note_style)
    log = log or _print_log

    if guard:
        n_old = existing_chunks(domain, day, ident)
        old_scope = existing_scope(domain, day, ident)
        new_scope = _shard_scope(shards)
        # 🔴 2026-12-02（DEF-20261130-01，实测）：**同一作用域内优先比"记录数"**。
        #   片数 = 页数 × 重试轮次，不是数据量：11-24 落盘 95 片（2 轮）只有 1,381 条，
        #   次日凌晨补拉 52 片（1 轮）却有 1,544 条。旧口径按片数比 ⇒ 拒掉了更完整的那份，
        #   保护了残缺件（反向保护）。记录数算得出（`payload_records` 认得的形状）就用记录数，
        #   算不出（加密/研报/期货等载荷）⇒ 行为与改动前逐位相同。
        old_rec = existing_records(domain, day, ident) if n_old else None
        new_rec = payload_records(payload)
        use_rec = old_rec is not None and new_rec is not None
        weaker = ""
        if old_scope == new_scope:
            if use_rec:
                if new_rec < old_rec:
                    weaker = (f"本次 {new_rec:,} 条 < 已落盘 {old_rec:,} 条"
                              f"（片 {n} vs {n_old}）")
            elif n_old > n:
                weaker = f"本次只拿到 {n} 片 < 已落盘 {n_old} 片"
        if weaker:
            _KEPT.append({"domain": domain, "day": str(day), "ident": ident,
                          "new_chunks": n, "old_chunks": n_old,
                          "new_records": new_rec, "old_records": old_rec,
                          "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
            log(f"⚠️ 原始层：{weaker}（{ident}）"
                f"—— **拒绝覆盖**，保留完整的那份{refuse_hint}")
            return {"files": 0, "chunks": n, "kept": True, "old_chunks": n_old,
                    "new_records": new_rec, "old_records": old_rec}
        if use_rec and n_old > n and new_rec > old_rec:
            log(f"📈 原始层：本次 {new_rec:,} 条 > 已落盘 {old_rec:,} 条"
                f"（片数 {n} < {n_old} = 重试轮次差异）⇒ **允许覆盖补全**（{ident}）")
        elif n_old > n:
            # 跨作用域（2026-10-23，DEF-20261021-05）：片数**不可比**，按新作用域重写。
            # 这一步是"允许覆盖"，所以必须**留痕**（下面这行日志就是留痕）；
            # 不加这句就等于静默丢掉了旧作用域的那份字节。
            log(f"⚠️ 原始层：本次 {n} 片 < 已落盘 {n_old} 片，但**请求作用域变了**"
                f"（已落盘 {old_scope or '未声明'} → 本次 {new_scope or '未声明'}）"
                f"⇒ 不做强度比较，按新作用域重写（{ident}）")

    chunks_meta = [{"index": i, "url": s.url, "params": dict(s.params or {}),
                    "sha256": sha256_hex(s.payload), "bytes": len(s.payload)}
                   for i, s in enumerate(shards)]
    cov = cover_of_chunks(shards, payload) if cover_style == "payload-bytes" else None
    try:
        import 原始层 as _R
        res = _R.write(domain, day, ident, payload,
                       url=shards[0].url, params=dict(shards[0].params or {}),
                       note=note, chunks=chunks_meta, cover=cov, partial=bool(partial))
    except Exception as e:                                   # noqa: BLE001
        log(f"⚠️ 原始层落盘失败（{type(e).__name__}: {e}）—— 已继续取数（缺口由补拉兜）")
        return {"files": 0, "chunks": n, "failed": 1, "error": f"{type(e).__name__}: {e}"[:200]}
    if res.get("error"):
        log(f"⚠️ 原始层落盘失败（{res['error']}）—— 已继续取数（缺口由补拉兜）")
        return {"files": 0, "chunks": n, "failed": 1, "error": str(res["error"])[:200]}
    if res.get("skipped"):
        return {"files": 0, "chunks": n, "skipped": res["skipped"]}
    return {"files": 1, "chunks": n, "bytes": len(payload), "path": res.get("path", ""),
            "new": bool(res.get("new")), "changed": bool(res.get("changed"))}


# ---------------------------------------------------------------- 写入器（一个 (域,日,标识)）

class RawWriter:
    """一个作用域的写入器：`feed(r)` 攒源原样字节（**逐片记 url/params**），退出时合并落盘。"""

    def __init__(self, *, domain: str, day: str, ident: str,
                 url: str = "", params: dict | None = None,
                 tag_default: str = "page", note_style: str = "plain",
                 cover_style: str | None = None, guard: bool = True,
                 log=None, refuse_hint: str = "（缺页由 --补漏/凌晨补拉重取）"):
        self.domain = str(domain or "")
        self.day = str(day or "")
        self.ident = str(ident or "")
        self.url = url
        self.params = dict(params or {})
        self.tag_default = tag_default
        self.note_style = note_style
        self.cover_style = cover_style
        self.guard = bool(guard)
        self.log = log or _print_log
        self.refuse_hint = refuse_hint
        self.shards: list[Shard] = []
        self.reserialized = 0
        self.failed = 0

    # -- 攒 --
    @property
    def chunks(self) -> list[bytes]:
        """兼容旧字段：本作用域已攒下的**分片载荷**（`len()` = 分片数）。"""
        return [s.payload for s in self.shards]

    def feed(self, r: Any, *, tag: str = "", url: str | None = None,
             params: dict | None = None) -> None:
        """把**源返回的原样字节**记进缓冲（优先 `r.content`；拿不到才重序列化并留痕）。

        `url`/`params` 不给 ⇒ 用作用域级的值（B 的用法）；C/D 每页都显式给（于是 `.meta`
        能**逐片**说清这一页是从哪次请求来的，而不是只记第一页）。
        """
        if not self.domain or not self.ident or not _on():
            return
        try:
            payload, reserialized = payload_of(r)
            if reserialized:
                self.reserialized += 1
            tg = tag or self.tag_default
            if reserialized:                                 # 旧形态：标签缀 `+reserialized`
                tg = tg + "+reserialized"
            self.shards.append(Shard(
                tg, payload,
                self.url if url is None else url,
                dict(self.params if params is None else (params or {}))))
        except Exception as e:                               # noqa: BLE001
            self.failed += 1
            if self.failed <= 3:
                self.log(f"⚠️ 原始层暂存失败（{type(e).__name__}: {e}）—— 已继续取数")

    def mark_probe(self, index: int) -> None:
        """把第 `index` 片标成 `probe`（**公告域的首页探针**，其余域不用）。

        为什么要标：`公告日更._fetch_day` 先用首页读一次"源声明总量"，随后主扫描**会再取
        一次第 1 页** ⇒ 合并数组里必然出现"同一页两片"（实测 2026-10-12：21 片 = 探针 1 +
        主页 20，逐片记录数合计 613 而源声明 583，差额就是那重复的第 1 页 30 条）。
        为什么不干脆不落探针片：原始层口径是"源返回的原样字节"，探针是**真实请求**，
        缺它才是留白；标出来，重放侧按 `announcementId` 去重即可。
        """
        if 0 <= int(index) < len(self.shards):
            self.shards[int(index)] = self.shards[int(index)]._replace(tag="probe")

    # -- 落 --
    def flush(self) -> dict:
        """把攒下的分片**合并成一份**落盘（同 (域,日,标识) 覆盖 = 幂等）。**绝不抛**。

        ⚠️ **不清空缓冲**（与旧实现一致）：`东财落地.py` 在 `with` 之后仍读 `sink.chunks`
        上报分片数；`raw_scope` 也只在退出时调一次。
        """
        empty = {"files": 0, "chunks": 0, "failed": self.failed}
        if not self.domain or not self.ident or not self.shards:
            return empty
        st = merge_and_write(domain=self.domain, day=self.day, ident=self.ident,
                             shards=self.shards,
                             note_base=("reserialized" if self.reserialized
                                        else "http-bytes"),
                             note_style=self.note_style, cover_style=self.cover_style,
                             guard=self.guard, log=self.log, refuse_hint=self.refuse_hint)
        st["failed"] = int(st.get("failed", 0)) + self.failed
        return st


class WriterRegistry:
    """「深调用点」共用的写入器登记表：按 ident **懒建 / 复用 / 落盘即摘除**。

    为什么需要：C/D 的 `_raw_land` 在 `fetch_page` **深处**被调用，而作用域由 `fetch_day`
    开 ⇒ 拿不到写入器对象，只能按 ident 在进程内找（加密域的模块级缓冲同因）。
    为什么不用两个全局 dict 各写一遍（C/D 原先那样）：那就是"再抄一份骨架"。
    """

    def __init__(self, *, domain: str, **kw):
        self.domain = domain
        self._kw = dict(kw)                 # 建写入器时的固定参数（note_style/guard/log…）
        self._w: dict[str, RawWriter] = {}

    def get(self, *, day: str, ident: str, **kw) -> RawWriter:
        w = self._w.get(ident)
        if w is None:
            kws = dict(self._kw)
            kws.update(kw)
            w = RawWriter(domain=self.domain, day=day, ident=ident, **kws)
            self._w[ident] = w
        return w

    def flush(self, ident: str) -> dict:
        """落盘并摘除该 ident（作用域退出时调）；没有 ⇒ 空结果（不落空文件）。"""
        w = self._w.pop(ident, None)
        return w.flush() if w is not None else {"files": 0, "chunks": 0}


@contextmanager
def raw_scope(http: Any, *, domain: str, day: str, ident: str,
              url: str = "", params: dict | None = None, **kw):
    """作用域：把本段请求的响应攒起来，**退出时**合并落盘成一份。

    用作用域而不是"每次请求写一次"，是因为**分页会把前页覆盖掉**（见模块头）。
    `http` 仅用于挂本次统计（`raw_written` / `raw_files` / `raw_failed`）；
    也可传 `None`（不统计）。开关关闭时 `with ... as w` 拿到的仍是可用对象
    （`feed()` 空转、`flush()` 返回 0），调用方无需判空分支。
    """
    w = RawWriter(domain=domain if _on() else "", day=day, ident=ident,
                  url=url, params=params, **kw)
    if not _on():
        w.domain = ""                    # 开关关：连缓冲都不建
    try:
        yield w
    finally:
        st = w.flush()
        for attr, inc in (("raw_written", st["chunks"]), ("raw_files", st["files"]),
                          ("raw_failed", st.get("failed", 0))):
            if http is not None and hasattr(http, attr):
                try:
                    setattr(http, attr, getattr(http, attr) + int(inc))
                except Exception:                            # noqa: BLE001
                    pass

