# -*- coding: utf-8 -*-
r"""原始层（Source Raw Layer）—— **源返回的原样字节** 的落盘正本。

用法：%PY% scripts\v2\原始层.py [--self-test | --stats [--domain D] [--json] | --check [D]]

为什么有这个东西（2026-10-13 老板指示）
=========================================
规则（写死）：**进 DuckLake 的数据，必须先落原始层；原始层只存源原样的字节。**

判据是"**能不能重放**"，不是"多存一份保险"：
lake 里的一切都是"源数据的字段映射结果"（列改名 / 列位映射 / 类型归一 / 标题清洗）。
当**映射规则本身**有 bug、或你想换一套字典重映射时 —— 没有原始字节，就无法确定性重放。

⚠️ **实测边界（2026-10-13，勿凭直觉）**：不是所有域都能补出原始层——
- 分钟源窗口 **≤5 交易日**（腾讯 m1 ~3.3 日 / 东财 5 日 / TDX bars 已失效）
- 加密的 open_interest / long_short / taker_ratio **仅 30 天**
- 这些窗口之外的**原始字节已经永久丢失**，既有事实层就是唯一副本（已进备份，不必也不能重造）

存储布局
=========
    D:\A-data\raw\                          # ← 唯一来源 = scripts\v2\路径.py::RAW_ROOT
    ├── <域>\<YYYY-MM-DD>\<标识>.gz        载荷 = 源原样字节（gzip 无损容器）
    ├── <域>\_index\<YYYY-MM-DD>.jsonl      每写一份追加一行元数据（审计用，可选）
    └── <域>\<YYYY-MM-DD>\*.patched         人工补丁（见下）

⚠️ 这段布局**曾经写的是 `E:\A-data\parquet_v2\raw\`**（B-04 修，2026-10-18）：三层架构
   迁移后原始层在 **D 盘**，而 docstring 是"进 DuckLake 前先落哪儿"的第一入口 ⇒ 照旧写
   会把人/AI 引到 E 盘一个**已删除**的目录（迁移类故障的典型误判姿势）。目录名以
   `RAW_ROOT` 的运行值为准（`原始层.py --stats` 第一行就打印它），**别在这里写死盘符**。

**幂等**：文件名由业务指定（自然键，如 `<symbol>.<dataset>.gz` / `page0001.gz`）。
同日同标识**重复写入即覆盖**（原子 `.tmp` → `os.replace`），索引只在内容变化时追加一行。
为什么"覆盖"是对的：源可能对同日数据做**更正/补齐**（公告 partial 重跑自愈就是实例），
原始层要留的是"**当前已知的源原样**"，不是"第一次看到的"。历史版本由快照承担。

`.meta` 结构（**必须描述这一份载荷**，见下「不许撒谎」）
=========================================================
    {domain, date, ident, payload_sha256, payload_bytes, gz_bytes,
     url, params, params_last, chunks[], chunks_n, cover{}, note, src_mtime, landed_at}

- `chunks[]`：**逐分片**登记（`{index, url, params, sha256, bytes}`）——载荷 = 这些分片的
  拼接（单分片时逐字节等于源响应；多分片时 `[<片1>,<片2>,…]`，见 `质检\原始层质检.py`）。
  **不传 `chunks` 时自动补一条"整份载荷"的单分片记录** ⇒ `chunks` 永远存在且永远为真。
- `params` = **首个分片**的请求参数（读作"这份文件是从哪次请求开始的"）；`params_last` = 末片。
- `cover` = 这份载荷**覆盖哪些数据日**（`{start, end, days}`）；由调用方给（`cover=`）
  或从 `params` 的 `startTime/endTime` 推（`cover_from_params`）。窗口制源（fut/index/etf/
  crypto）的一个响应覆盖多日 ⇒ 判据靠它认「每个数据日都有**覆盖它**的响应」。

🔴 **不许撒谎（E-05，2026-10-18 实测事故）**：`.meta.params` 曾经取的是"**本键首个请求**"的
    参数（调用方自己记的），而载荷是"**同键最后一次写入**"的内容 ⇒ 实测
    `raw\crypto\2026-10-18\fundingRate.gz.meta` 写 `symbol=BTCUSDT` 而载荷里是 `FILUSDT`
    （更早一次是 `ARUSDT`）——**文件名对不上内容、且没有任何判据看得见**。
    根因是"元数据由调用方按**进程级首次**记忆"，而现在改为**每次 `write` 收本次分片的参数**：
    元数据描述的对象与载荷**逐次对齐**。任何"靠 `.meta` 记区间/记周期"的方案都以此为前置。

**人工补丁（`.patched`）规矩**：源不可重拉、而库内值确有错时，允许写
`<标识>.gz.patched`（同样是"想要的源字节"），**但必须**在 `patch()` 里写明
`patch()` 的 `reason=` 与来源 —— 不许静默伪造原始层。读取侧用 `iter_stored()` 只看 `.gz`，
门禁侧单独统计 `.patched` 并对账（见 质检\原始层质检.py）。

契约
=====
    write(domain, date, ident, payload, *, url="", params=None, note="",
          mtime=None, chunks=None, cover=None) -> dict
    has(domain, date, ident) -> bool
    list_entries(domain, since=None, until=None) -> list[dict]     # 读索引
    verify(domain, *, limit=None) -> dict                          # 逐字节校验 sha256
    missing(domain, dates, idents=None) -> list[dict]              # 覆盖判据（补拉任务用）
    patch(domain, date, ident, payload, *, reason, source) -> dict
    read_meta(domain, date, ident) -> dict                         # 该份文件的 .meta（诚实的那份）
    cover_of(domain, date, ident) -> dict                          # 该份覆盖哪些数据日
    cover_from_params(params) -> dict | None                       # 从请求参数推覆盖区间

统一日志
=========
与全仓一致：`from 日志 import setup` + `_LOG.tee()`（人读输出照旧，逐行落盘 logs\）。
本模块被 import 时不自动装日志（避免污染调用方），只有 `__main__` 入口装。

自检
=====
    %PY% scripts\v2\原始层.py --self-test     # 合成数据往返 + 幂等 + 篡改必被抓
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
import time
from pathlib import Path

# --- 2026-10-17 三层架构迁移：原始层在 **D 盘**（单一来源 = scripts\v2\路径.py）---
# ⚠️ 这里曾写成 `RAW_ROOT = ROOT / "parquet_v2" / "raw"`（E 盘），批量替换把它变成
#    `RAW_ROOT = RAW_ROOT` 的**自赋值**（无害但没意义）；且本文件当时**没有 `import sys`**
#    却用了 `sys.path.insert` ⇒ import 即 `NameError`（实测：门禁 NW-01「快讯日更 --self-test」
#    与「数据量级合理性（真跑档）」都是被它拖崩的）。两处一起修。
sys.path.insert(0, str(Path(__file__).resolve().parent))          # scripts\v2（自足，不依赖 ROOT 变量）
from 路径 import ROOT, RAW_ROOT, FACT_ROOT                        # noqa: E402
from 宽度 import ljust as _ljust, rjust as _rjust                  # noqa: E402

#: ⚠️ 这里**曾经是 `ROOT = Path(r"E:\\A-data")`**（B-04 修，2026-10-18）：既是"写死盘符"的
#:    反面样本（仓规：路径单一来源 = `scripts\v2\路径.py`），又是**零引用死常量**
#:    （grep 全仓除定义行外无引用）。现在取自 `路径.ROOT` 的真常量 —— 语义不变
#:    （仓根），但不再有第二份真相，也不会在迁移后指向一个不存在的目录。

#: 允许的域（**故意写死**：新域必须显式登记，防"随手建个目录"绕过约定）
DOMAINS = (
    "crypto",         # 加密（Binance）—— P0，OI/多空/主动买卖仅 30 天
    "ashare_minute",  # A 股分钟（腾讯 m1 / 东财）—— P0，窗口 ≤5 交易日
    "ann",            # 公告（巨潮）
    "rep",            # 研报（东财）
    "gpcw",           # 财务免费源期文件（通达信 zip 原样）
    "eastmoney",      # 东财数据中心六族（龙虎榜/两融/大宗/解禁/股东户数/分红）
    "industry",       # 行业分类（东财估值表）
    "pool",           # 股票池（中证调样公告原文 + 规则 SQL 快照）
    "news",           # 消息面快讯/新闻（财联社电报 / 东财 7×24 / 新浪 7×24）—— 2026-10-13 加
    "fut",            # 期货（国内 5 家交易所，1 分钟级；夜盘归下一交易日）—— 2026-10-13 加
    "index",          # 指数日线（腾讯 fqkline day）—— 2026-10-18 加（P0：idx 的唯一上游）
    "xdxr",           # 除权除息事件（通达信 get_xdxr_info 源响应体）—— 2026-10-18 加（P0：价格基准）
    "etf",            # ETF 日线（腾讯 fqkline day bfq+qfq）—— 2026-10-18 加
                      #（A-02：ETF 事实层此前**整链不落原始层** ⇒ 复权事件判错不可重放）
    "tradfi",         # 币安 TradFi 永续（美股/港股/商品/外汇）—— 2026-12-05 加（DEF-20261205-01 阶段 A）
                      #（独立域：不塞 crypto；日线 + exchangeInfo 全量快照）
)

#: 开关：`ADATA_RAW_LAYER=0` 关闭落盘（只记日志），用于"临时排查不写盘"的场景。
ENV_SWITCH = "ADATA_RAW_LAYER"
#: 开关：`ADATA_RAW_LAYER_STRICT=1` 时写失败**抛异常**（默认只告警，避免因原始层拖垮生产链路）。
ENV_STRICT = "ADATA_RAW_LAYER_STRICT"

_LAST_ERR: str = ""


def _enabled() -> bool:
    return os.environ.get(ENV_SWITCH, "1").strip().lower() not in ("0", "false", "no", "off")


def _strict() -> bool:
    return os.environ.get(ENV_STRICT, "").strip().lower() in ("1", "true", "yes", "on")


def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _join_chunks_selftest(parts: list[bytes]) -> bytes:
    """自检用的"多分片拼接"（与 `_cryptosrc._join_chunks` 同形；本模块不 import 它）。"""
    return b"[" + b",".join(parts) + b"]"


def _day(value: str) -> str:
    """`2026-10-13` / `20261013` → 统一的 `2026-10-13`（目录/索引名用）。"""
    d = str(value).strip().replace("-", "")
    if len(d) != 8 or not d.isdigit():
        raise ValueError(f"日期格式应为 YYYY-MM-DD 或 YYYYMMDD，收到 {value!r}")
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def _day_of_ms(ms) -> str:
    """UTC 毫秒 → `YYYY-MM-DD`（**UTC 日**口径，与加密域全模块一致）。"""
    import datetime as _dt
    return _dt.datetime.fromtimestamp(int(ms) / 1000.0,
                                      tz=_dt.timezone.utc).strftime("%Y-%m-%d")


def _day_of_any(v) -> str:
    """把"日期/时刻的各种形态"归一成 `YYYY-MM-DD`：ms 整数 / ISO 串 / `YYYYMMDD`。"""
    if v is None:
        return ""
    s = str(v).strip()
    if not s:
        return ""
    if s.isdigit() and len(s) >= 12:            # 毫秒时间戳
        try:
            return _day_of_ms(int(s))
        except Exception:                       # noqa: BLE001
            return ""
    s = s.replace("/", "-")
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    d = s.replace("-", "")[:8]
    return _day(d) if len(d) == 8 and d.isdigit() else ""


def cover_from_params(params: dict | None) -> dict | None:
    """从**请求参数**推这份响应的**数据日覆盖区间** → `{start, end, days}`（推不出返回 None）。

    为什么放在这里（而不是各落地方各写一份）：覆盖区间是**原始层的元数据**，
    而各域的参数名不同（Binance `startTime/endTime` 毫秒；腾讯 `param=<code>,day,<start>,<end>,<count>`
    这类被落地方拼成字典）。这里只认**通用键**：`startTime/endTime/start/end/begin/until`
    ＋ `*_ms` 形态；认不出就返回 None（**不猜**——猜出来的区间会让覆盖判据失去意义）。

    ⚠️ 语义是"**这份载荷里可能出现的数据日范围**"（按请求区间上界估计），不是"逐条数过"。
       判据侧对**字节可解析**的域优先用真实解析结果（见 `质检\原始层质检.py` 的 prober），
       这里的结果只作兜底/交叉核对。
    """
    if not params:
        return None
    p = {str(k): v for k, v in params.items()}
    lo = ""
    hi = ""
    for k in ("startTime", "start_time", "start", "begin", "from"):
        if p.get(k) not in (None, ""):
            lo = _day_of_any(p[k])
            if lo:
                break
    for k in ("endTime", "end_time", "end", "until", "to"):
        if p.get(k) not in (None, ""):
            hi = _day_of_any(p[k])
            if hi:
                break
    if not lo and not hi:
        # 腾讯 fqkline 把窗口塞进 `param="sh510300,day,2026-01-01,2026-10-18,800,bfq"`
        par = str(p.get("param") or "")
        if par.count(",") >= 4:
            parts = par.split(",")
            lo = _day_of_any(parts[2]) or lo
            hi = _day_of_any(parts[3]) or hi
    if not lo and not hi:
        return None
    if lo and hi and hi < lo:
        lo, hi = hi, lo
    return {"start": lo or hi, "end": hi or lo}



def _norm_ident(ident: str) -> str:
    """标识规范化：只取末段（防路径穿越）→ 若已带 `.gz` 则去掉，返回**基名**。"""
    s = str(ident).strip().replace("\\", "/").split("/")[-1]
    if s.endswith(".gz"):
        s = s[:-3]
    if not s:
        raise ValueError("ident 不能为空")
    return s


def _dir(domain: str, date: str) -> Path:
    if domain not in DOMAINS:
        raise ValueError(f"未知原始层域 {domain!r}（可用：{'/'.join(DOMAINS)}）"
                         f"—— 新域必须先登记进 DOMAINS")
    return RAW_ROOT / domain / _day(date)


def _index_path(domain: str, date: str) -> Path:
    # 索引文件名以 `.idx.jsonl` 结尾：与数据文件（`.gz`）**永不混淆**
    return RAW_ROOT / domain / "_index" / f"{_day(date)}.idx.jsonl"


def _atomic_write(path: Path, data: bytes) -> None:
    """原子落盘：`.tmp` → `os.replace`（本仓硬约束 3）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _index_append(domain: str, date: str, rec: dict) -> None:
    ip = _index_path(domain, date)
    ip.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n"
    with open(ip, "a", encoding="utf-8") as f:
        f.write(line)


# ---------------------------------------------------------------- 写

def _chunks_sha_note() -> str:
    return ("chunks 的 sha256/bytes 之和与载荷不符 ⇒ 元数据与载荷**不是同一批字节**"
            "（调用方把别次请求的参数塞进来了，正是 E-05 那类「撒谎」）")


def _chunk_docs(chunks: list[dict] | None, url: str, params: dict | None,
                payload: bytes, cover=None) -> tuple[list[dict], dict | None]:
    """把调用方给的逐分片元数据规范化；不给则补"整份载荷"的单分片记录。

    返回 `(chunks, cover)`。`cover` 优先取调用方显式给的，否则按**首片参数**推
    （`cover_from_params`）—— 推不出就是 `None`（判据侧会退到"读字节"）。
    """
    out: list[dict] = []
    for i, c in enumerate(chunks or []):
        c = dict(c or {})
        p = dict(c.get("params") or {})
        item = {"index": int(c.get("index", i)), "url": str(c.get("url", "") or ""),
                "params": p}
        if c.get("sha256"):
            item["sha256"] = str(c["sha256"])
        if c.get("bytes") is not None:
            item["bytes"] = int(c["bytes"])
        out.append(item)
    if not out:
        out = [{"index": 0, "url": str(url or ""), "params": dict(params or {}),
                "sha256": _sha256(payload), "bytes": len(payload)}]
    # 一致性守卫：分片登记的总字节必须等于载荷字节（防"元数据描述的是别的一批字节"）。
    # ⚠️ 多分片时载荷是 `_join_chunks` 拼出来的容器（`[` + `]` + (n−1) 个 `,`），
    #    框架字节要**算进去**，否则每份多分片的文件都会误报（首跑实测：1m 五页差 6 B）。
    tot = sum(int(c["bytes"]) for c in out if c.get("bytes") is not None)
    if any(c.get("bytes") is not None for c in out):
        frame = 0 if len(out) <= 1 else len(out) + 1
        if tot + frame != len(payload):
            _note(f"⚠️ 原始层 {_chunks_sha_note()}：登记 {tot} B（+框架 {frame} B）"
                  f"≠ 载荷 {len(payload)} B")
    return out, _norm_cover(cover)


def _norm_cover(cover) -> dict | None:
    """规范化覆盖区间 → `{start, end, days|None, src}`。"""
    if cover is None:
        return None
    if isinstance(cover, dict) and ("start" in cover or "end" in cover
                                    or "days" in cover):
        days = cover.get("days")
        st = str(cover.get("start") or "")
        en = str(cover.get("end") or "")
        src = str(cover.get("src") or "caller")
    elif isinstance(cover, (list, tuple, set)):
        days = sorted({_day(d) for d in cover if d})
        st, en, src = (days[0], days[-1], "caller") if days else ("", "", "caller")
    else:
        return None
    if not st and not en and not days:
        return None
    doc: dict = {"start": st or (days[0] if days else ""),
                 "end": en or (days[-1] if days else ""), "src": src}
    if days:
        doc["days"] = list(days)
    return doc


def _auto_cover(meta_chunks: list[dict]) -> dict | None:
    """兜底覆盖：按**首片参数**推（推不出 → None）。语义见 `cover_from_params`。"""
    for c in meta_chunks:
        got = cover_from_params(c.get("params"))
        if got:
            got["src"] = "params"
            return got
    return None


def write(domain: str, date: str, ident: str, payload: bytes, *,
          url: str = "", params: dict | None = None, note: str = "",
          mtime: float | None = None,
          chunks: list[dict] | None = None,
          cover: dict | list | tuple | None = None,
          partial: bool = False) -> dict:
    """把**源原样字节**落进原始层。返回 {path, bytes, sha256, new, changed}。

    - `ident`：自然键（业务指定），最终文件名 = `<ident>.gz`（若未以 .gz 结尾）
    - 同 (域, 日, 标识) 重复写 ⇒ 覆盖（原子）；**内容未变则不追加索引行**
    - `payload` 严格等于源返回的字节（gzip 只是容器，`gunzip(f) == payload`）
    - `chunks`：本次载荷的**逐分片**元数据（`{url, params, sha256, bytes}` 的列表，顺序 = 拼接顺序）。
      **不传则自动补一条"整份载荷"的单分片** ⇒ `.meta.chunks` 恒存在且恒描述本载荷。
      🔴 传它才是"元数据不撒谎"的关键：调用方**每次落盘**都要把**本次**分片的参数交进来，
      不能拿"进程里第一次请求的参数"充数（E-05 事故，见模块头）。
    - `cover`：本载荷**覆盖的数据日**：`{"start":…, "end":…, "days":[…]}` / `[日,…]` /
      `(start, end)` / `{"start":…,"end":…}`；不给时按 `params` 用 `cover_from_params` 推。
    - `partial`：本次取数**中途失败**（分页只跑了一半就抛了）⇒ 标 `partial=True`。
      🔴 为什么必须有（2026-10-18 实测，包 F 回补时抓到）：`_raw_scope` 在异常退出时**仍会
      把已成功的那几页落盘**，而 `.meta.cover` 是按**请求参数**推的（= 整个请求窗口）⇒
      一份只有 4 天的文件会声称自己覆盖 6 天。实测 4 个 (标的×周期) 因此被"续跑判据"跳过、
      缺口留在那里 —— **覆盖判据从字节读**才把它照出来。标上 `partial` 之后：
      `.meta.cover.partial=True`，判据的"元数据兜底"路径**拒绝**它，续跑也只认字节。
    """
    ident = _norm_ident(ident)
    name = ident + ".gz"
    path = _dir(domain, date) / name
    payload = bytes(payload)
    sha = _sha256(payload)
    size = len(payload)
    meta_chunks, cover_doc = _chunk_docs(chunks, url, params, payload, cover)
    if cover_doc is None:
        cover_doc = _auto_cover(meta_chunks)
    if partial and cover_doc is not None:
        cover_doc["partial"] = True
    if partial and not note.endswith("partial"):
        note = (note + " partial").strip()

    if not _enabled():
        _note(f"[raw:{domain}] 落盘开关关闭（{ENV_SWITCH}=0），跳过 {name}")
        return {"path": str(path), "bytes": size, "sha256": sha, "new": False,
                "changed": False, "skipped": "disabled"}

    old_sha = ""
    existed = path.exists()
    if existed:
        # 判变化必须用**文件实际内容**的 sha，不能信 `.meta` 里登记的值 ——
        # 文件被就地篡改后，`.meta` 仍是旧值（自检 ⑤ 证过），拿它比对会把"改回原样"
        # 误判为"没变"。gzip 只对**同标识重复写**时解一次，开销可接受。
        try:
            old_sha = _sha256(_payload_of(path))
        except Exception:  # noqa: BLE001
            old_sha = ""
        if old_sha == sha:
            # 🔴 DEF-20261027-08（2026-10-27）：字节相同 ⇒ **不重写 .gz**（幂等），
            # 但 **.meta 必须照写** —— 它是**描述**（cover / partial / note / params），不是字节。
            #
            # 实测死锁（542 个 funding 卡了两轮纹丝不动）：cover 钳制修好后重取出来的字节
            # 与旧文件**逐字节相同** ⇒ 原实现在这里提前 return、连 .meta 都不写
            # ⇒ 旧的 `partial=true` 永远留着 ⇒ `--from-raw` 永远拒收 ⇒ 永远清不掉。
            # 修法：跳过 .gz 写入，继续往下把新的 .meta 写掉。
            _note(f"[raw:{domain}] 字节未变 {name}（只刷新 .meta：cover/partial/note）")
            blob = b""

    if not (existed and old_sha == sha):
        blob = gzip.compress(payload, compresslevel=6)
    gz_size = len(blob) if blob else (path.stat().st_size if path.exists() else 0)
    try:
        if blob:
            _atomic_write(path, blob)
    except OSError as e:  # 磁盘满 / 权限
        _note(f"[raw:{domain}] ⚠️ 写原始层失败：{path}（{e}）")
        if _strict():
            raise
        return {"path": str(path), "bytes": size, "sha256": sha, "new": False,
                "changed": False, "error": str(e)}

    mt = float(mtime if mtime is not None else time.time())
    _atomic_write(path.with_name(path.name + ".meta"), json.dumps({
        "domain": domain, "date": str(date), "ident": ident,
        "payload_sha256": sha, "payload_bytes": size, "gz_bytes": gz_size,
        "url": url, "params": meta_chunks[0].get("params", {}),
        "params_last": meta_chunks[-1].get("params", {}),
        "chunks": meta_chunks, "chunks_n": len(meta_chunks),
        "cover": cover_doc, "partial": bool(partial),
        "note": note,
        "src_mtime": mt, "landed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }, ensure_ascii=False, indent=1).encode("utf-8"))

    changed = bool(existed and old_sha and old_sha != sha)
    # ⚠️ 索引只在「新文件」或「内容真的变了」时追加 —— 字节相同的那条路径现在会往下走
    #    （为了刷新 .meta，见上面 DEF-20261027-08），但**不许**因此给索引多记一行（自检 ⑩ 钉着）。
    if changed or not existed:
            _index_append(domain, date, {
            "ident": ident, "sha256": sha, "payload_bytes": size, "gz_bytes": len(blob),
            "url": url, "note": note, "src_mtime": mt,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "new": not existed, "changed": changed,
        })
    _note(f"[raw:{domain}] {'改写' if changed else '落盘'} {name} "
          f"（{size:,} B → gz {gz_size:,} B）")
    return {"path": str(path), "bytes": size, "sha256": sha,
            "new": not existed, "changed": changed}


def patch(domain: str, date: str, ident: str, payload: bytes, *,
          reason: str, source: str) -> dict:
    """**人工补丁**通道：源不可重拉、而库内值确有错时使用。

    ⚠️ 规矩（防伪造原始层）：必须给 `reason` 与 `source`；落成 `<标识>.gz.patched`
    而**不覆盖** `<标识>.gz`；门禁侧单独统计并对账。
    """
    if not reason or not source:
        raise ValueError("patch() 必须给 reason 与 source（不许静默伪造原始层）")
    name = _norm_ident(ident) + ".gz.patched"
    path = _dir(domain, date) / name
    payload = bytes(payload)
    blob = gzip.compress(payload, compresslevel=6)
    _atomic_write(path, blob)
    _atomic_write(path.with_name(path.name + ".meta"), json.dumps({
        "patched": True, "reason": reason, "source": source,
        "payload_sha256": _sha256(payload), "payload_bytes": len(payload),
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }, ensure_ascii=False, indent=1).encode("utf-8"))
    _index_append(domain, date, {"ident": name, "patched": True, "reason": reason,
                                 "source": source, "payload_bytes": len(payload),
                                 "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    _note(f"[raw:{domain}] 打补丁 {name}（{reason}）")
    return {"path": str(path), "bytes": len(payload)}


# ---------------------------------------------------------------- 读 / 判

def _read_meta(path: Path) -> dict:
    m = path.with_name(path.name + ".meta")
    if not m.exists():
        return {}
    try:
        return json.loads(m.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def read_meta(domain: str, date: str, ident: str) -> dict:
    """读该份文件的 `.meta`（**描述这一份载荷**的那份，见模块头「不许撒谎」）。"""
    p = _dir(domain, date) / (_norm_ident(ident) + ".gz")
    return _read_meta(p)


def cover_of(domain: str, date: str, ident: str) -> dict | None:
    """该份文件**覆盖哪些数据日** → `{start, end, days?, src}`；读不出返回 None。

    顺序：`.meta.cover`（写入时登记/推算的）→ 逐分片参数现推（老文件没有 cover 字段时的兜底）。
    ⚠️ 这是"按元数据说话"的答案；判据对**字节可解析**的域还会独立从载荷解析一遍
    （见 `质检\原始层质检.py` 的 prober），**字节 > 元数据**。
    """
    m = read_meta(domain, date, ident)
    got = m.get("cover")
    if isinstance(got, dict) and (got.get("start") or got.get("end") or got.get("days")):
        return got
    out = _auto_cover(list(m.get("chunks") or []) or [{"params": m.get("params") or {}}])
    return out


def _payload_of(path: Path) -> bytes:
    with open(path, "rb") as f:
        return gzip.decompress(f.read())


def has(domain: str, date: str, ident: str) -> bool:
    return (_dir(domain, date) / (_norm_ident(ident) + ".gz")).exists()


def read(domain: str, date: str, ident: str) -> bytes | None:
    """读回**源原样字节**（gunzip 后严格等于当初 write 进去的 payload）。"""
    p = _dir(domain, date) / (_norm_ident(ident) + ".gz")
    return _payload_of(p) if p.exists() else None


def list_entries(domain: str, since: str | None = None,
                 until: str | None = None) -> list[dict]:
    """读索引。`since`/`until` 为 `YYYY-MM-DD` 或 `YYYYMMDD`（含端点）。"""
    lo = _day(since) if since else None
    hi = _day(until) if until else None
    out: list[dict] = []
    idir = RAW_ROOT / domain / "_index"
    if not idir.exists():
        return out
    for f in sorted(idir.glob("*.idx.jsonl")):
        day = f.name[:-len(".idx.jsonl")]
        if lo and day < lo:
            continue
        if hi and day > hi:
            continue
        for ln in f.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
            except Exception:  # noqa: BLE001
                continue
            rec["date"] = day
            out.append(rec)
    return out


def iter_stored(domain: str, since: str | None = None, until: str | None = None):
    """遍历已落盘的**正式**载荷文件（不含 `.patched` / `.meta` / `.tmp` / `_index`）。

    yield (date, ident, path)。
    """
    lo = _day(since) if since else None
    hi = _day(until) if until else None
    ddir = RAW_ROOT / domain
    if not ddir.exists():
        return
    for day in sorted(p for p in ddir.iterdir() if p.is_dir() and p.name != "_index"):
        if lo and day.name < lo:
            continue
        if hi and day.name > hi:
            continue
        for f in sorted(day.iterdir()):
            if f.name.endswith(".gz") and not f.name.endswith(".gz.patched"):
                yield day.name, f.name[:-3], f


def verify(domain: str, *, limit: int | None = None,
           since: str | None = None) -> dict:
    """逐字节校验：`gunzip(文件)` 的 sha256 == 元数据里登记的 payload_sha256。

    任一不符 ⇒ `ok=False` 并列出（门禁判据的机械依据）。
    """
    n = 0
    bad: list[dict] = []
    no_meta = 0
    bytes_total = 0
    for date, ident, path in iter_stored(domain, since=since):
        if limit is not None and n >= limit:
            break
        n += 1
        try:
            payload = _payload_of(path)
        except Exception as e:  # noqa: BLE001
            bad.append({"date": date, "ident": ident, "why": f"gunzip 失败：{e}"})
            continue
        bytes_total += len(payload)
        want = _read_meta(path).get("payload_sha256")
        if not want:
            no_meta += 1
            continue
        got = _sha256(payload)
        if got != want:
            bad.append({"date": date, "ident": ident,
                        "why": f"sha256 不符：{got[:12]}… != {want[:12]}…"})
    return {"domain": domain, "checked": n, "bad": bad, "no_meta": no_meta,
            "payload_bytes": bytes_total, "ok": not bad}


def missing(domain: str, dates: list[str], idents: list[str] | None = None) -> list[dict]:
    """覆盖判据：给定日集合（+可选标识集合），列出**原始层缺失**的组合。

    补拉任务与门禁都用它。`idents=None` 时只看"该日目录里有没有任何正式文件"。
    """
    out: list[dict] = []
    for d in dates:
        if idents is None:
            dd = _dir(domain, d)
            hit = [f for f in dd.iterdir()] if dd.exists() else []
            if not any(f.name.endswith(".gz") and not f.name.endswith(".gz.patched")
                       for f in hit):
                out.append({"date": d, "ident": None})
            continue
        for i in idents:
            if not has(domain, d, i):
                out.append({"date": d, "ident": i})
    return out


def stats(domain: str | None = None) -> dict:
    """体量统计（人读 + --json 都用它）。"""
    domains = [domain] if domain else list(DOMAINS)
    per: dict[str, dict] = {}
    for dm in domains:
        ddir = RAW_ROOT / dm
        if not ddir.exists():
            per[dm] = {"files": 0, "gz_bytes": 0, "days": 0, "first": "", "last": "",
                       "patched": 0}
            continue
        days = sorted(p for p in ddir.iterdir() if p.is_dir() and p.name != "_index")
        files = 0
        gz = 0
        patched = 0
        for day in days:
            for f in day.iterdir():
                if f.name.endswith(".gz.patched"):
                    patched += 1
                elif f.name.endswith(".gz"):
                    files += 1
                    try:
                        gz += f.stat().st_size
                    except OSError:
                        pass
        per[dm] = {"files": files, "gz_bytes": gz, "days": len(days),
                   "first": days[0].name if days else "",
                   "last": days[-1].name if days else "", "patched": patched}
    tot = {"files": sum(v["files"] for v in per.values()),
           "gz_bytes": sum(v["gz_bytes"] for v in per.values())}
    return {"root": str(RAW_ROOT), "domains": per, "total": tot,
            "enabled": _enabled()}


# ---------------------------------------------------------------- 日志桥

_log_sink = None


def _note(msg: str) -> None:
    print("  " + msg, flush=True)
    if _log_sink is not None:
        try:
            _log_sink.info(msg, quiet=True)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- 自检

def _self_test() -> int:
    """合成数据往返 + 幂等 + 篡改必被抓（**判据要能证明自己会红**）。"""
    import tempfile
    global RAW_ROOT
    ok = True
    with tempfile.TemporaryDirectory() as td:
        saved = RAW_ROOT
        RAW_ROOT = Path(td) / "raw"
        try:
            payload = b'{"a":1,"b":"\xe4\xb8\xad\xe6\x96\x87","pad":"' + b"x" * 500 + b'"}'
            r1 = write("crypto", "2026-10-13", "TESTUSDT.kline", payload,
                       url="https://example/api", note="self-test")
            print("  ① 首写：", "OK" if r1["new"] and not r1["changed"] else "FAIL")
            ok &= bool(r1["new"] and not r1["changed"])

            r2 = write("crypto", "2026-10-13", "TESTUSDT.kline", payload)
            print("  ② 同内容重写（应 new=False changed=False）：",
                  "OK" if (not r2["new"] and not r2["changed"]) else "FAIL")
            ok &= bool(not r2["new"] and not r2["changed"])

            back = read("crypto", "2026-10-13", "TESTUSDT.kline")
            same = back == payload
            print("  ③ 往返一致（源原样字节）：", "OK" if same else "FAIL")
            ok &= same

            v = verify("crypto")
            print("  ④ verify 全过：", "OK" if v["ok"] and v["checked"] == 1 else
                  f"FAIL {v}")
            ok &= bool(v["ok"] and v["checked"] == 1)

            # 篡改载荷 ⇒ verify 必须红
            p = Path(r1["path"])
            with open(p, "wb") as f:
                f.write(gzip.compress(payload + b"TAMPER"))
            v2 = verify("crypto")
            print("  ⑤ 篡改后 verify 必红：", "OK" if not v2["ok"] else f"FAIL {v2}")
            ok &= not v2["ok"]

            # 缺日判据
            miss = missing("crypto", ["2026-10-13", "2026-10-12"])
            want = [{"date": "2026-10-12", "ident": None}]
            print("  ⑥ missing 只报缺的那天：", "OK" if miss == want else f"FAIL {miss}")
            ok &= miss == want

            # 幂等覆盖 + changed 标记
            r3 = write("crypto", "2026-10-13", "TESTUSDT.kline", payload)
            print("  ⑦ 改回原内容（应 changed=True）：",
                  "OK" if r3["changed"] else "FAIL")
            ok &= bool(r3["changed"])

            # patch 必须给 reason/source
            try:
                patch("crypto", "2026-10-13", "X", b"1", reason="", source="s")
                print("  ⑧ patch 缺 reason 应拒：FAIL")
                ok = False
            except ValueError:
                print("  ⑧ patch 缺 reason 被拒：OK")

            # 未知域必须拒
            try:
                write("不存在的域", "2026-10-13", "x", b"1")
                print("  ⑨ 未登记域应拒：FAIL")
                ok = False
            except ValueError:
                print("  ⑨ 未登记域被拒：OK")

            # 索引是"**变化史**"（只在内容变化时追加），不是"每次写"的流水 ——
            # 故同内容重复写不增行：上例 = ①首写 + ⑦改回原样 = 2 行
            ent = list_entries("crypto")
            n_idx = len(ent)
            print(f"  ⑩ 索引只在内容变化时追加（{n_idx} 行，期望 2）：",
                  "OK" if n_idx == 2 else "FAIL")
            ok &= n_idx == 2

            # ⑪ 🔴 E-05：`.meta` 必须描述**这一次**写入的请求（不是"本键首个请求"）。
            #    负例化身：让 write 记住"本进程第一次的 params"（= 事故当时的实现）⇒ 本项 FAIL。
            #    实测事故：`fundingRate.gz.meta` 写 symbol=BTCUSDT、载荷里是 FILUSDT。
            write("crypto", "2026-10-13", "LIE.funding", b'[{"symbol":"AAA"}]',
                  params={"symbol": "AAA", "startTime": 1791849600000})
            write("crypto", "2026-10-13", "LIE.funding", b'[{"symbol":"BBB"}]',
                  params={"symbol": "BBB", "startTime": 1791849600000})
            m_lie = read_meta("crypto", "2026-10-13", "LIE.funding")
            honest = (m_lie.get("params", {}).get("symbol") == "BBB"
                      and m_lie.get("params_last", {}).get("symbol") == "BBB")
            print(f"  ⑪ .meta 描述的是**本次**写入（params.symbol="
                  f"{m_lie.get('params', {}).get('symbol')!r}，载荷是 BBB）：",
                  "OK" if honest else "FAIL（元数据描述的是别次请求 = E-05 撒谎）")
            ok &= bool(honest)

            # ⑫ 逐分片登记 + 覆盖区间：`.meta.chunks` 必须与载荷**同批**（含 join 框架字节）
            _p12 = _join_chunks_selftest([b"[1]", b"[2]"])      # = b"[[1],[2]]"（9 B）
            write("crypto", "2026-10-13", "CHUNK.klines.1m", _p12,
                  chunks=[{"url": "u", "params": {"interval": "1m"},
                           "sha256": _sha256(b"[1]"), "bytes": 3},
                          {"url": "u", "params": {"interval": "1m"},
                           "sha256": _sha256(b"[2]"), "bytes": 3}],
                  cover=("2026-10-13", "2026-10-15"))
            m_ck = read_meta("crypto", "2026-10-13", "CHUNK.klines.1m")
            good12 = (m_ck.get("chunks_n") == 2 and len(m_ck.get("chunks") or []) == 2
                      and sum(c.get("bytes", 0) for c in m_ck["chunks"]) + 3 == len(_p12)
                      and (m_ck.get("cover") or {}).get("end") == "2026-10-15")
            print(f"  ⑫ chunks 逐分片登记 + cover 入 meta（{m_ck.get('chunks_n')} 片 / "
                  f"cover={(m_ck.get('cover') or {})}）：", "OK" if good12 else "FAIL")
            ok &= bool(good12)

            # ⑬ 分片字节与载荷**不符**时必须**可见告警**（防"元数据描述的是别批字节"静默通过）。
            #    负例化身：删掉 `_chunk_docs` 里的一致性守卫 ⇒ 捕获不到告警 ⇒ 本项 FAIL。
            import contextlib as _ctx
            import io as _io
            _buf = _io.StringIO()
            with _ctx.redirect_stdout(_buf):
                _ck, _ = _chunk_docs([{"params": {"a": 1}, "bytes": 1}], "", {}, b"12345")
            warned = "不是同一批字节" in _buf.getvalue()
            print("  ⑬ 分片字节与载荷不符 ⇒ 告警可见：", "OK" if warned else "FAIL")
            ok &= bool(warned)

            # ⑭ `cover_from_params` 认得猎 Binance/腾讯两种形态；认不出必须返回 None（**不猜**）
            c_bin = cover_from_params({"startTime": 1791849600000,
                                       "endTime": 1792108799000})
            c_tx = cover_from_params({"param": "sh510300,day,2026-01-01,2026-10-18,800,bfq"})
            c_no = cover_from_params({"freqs": "1m,5m"})
            good13 = (c_bin and c_bin["start"] == "2026-10-13" and c_bin["end"] == "2026-10-15"
                      and c_tx and c_tx["end"] == "2026-10-18" and c_no is None)
            print(f"  ⑭ cover_from_params（binance={c_bin} / tencent_end="
                  f"{(c_tx or {}).get('end')} / 认不出={c_no}）：",
                  "OK" if good13 else "FAIL")
            ok &= bool(good13)

            # ⑮ **半截文件必须留痕**（`partial`）：取数中途失败仍会落盘已成功的页，
            #    若不打标，`.meta.cover`（按请求窗口推）会**声称覆盖整个窗口** ⇒
            #    续跑与判据都被骗过（2026-10-18 包 F 回补实测踩到 4 个 (标的×周期)）。
            #    负例化身：`write` 把 `partial=` 丢掉/恒 False ⇒ 本项 FAIL。
            write("crypto", "2026-10-13", "PART.funding", b'[{"symbol":"X"}]',
                  params={"startTime": 1791849600000, "endTime": 1792108799000},
                  partial=True)
            m_pt = read_meta("crypto", "2026-10-13", "PART.funding")
            good15 = bool(m_pt.get("partial")) and bool((m_pt.get("cover") or {}).get("partial")) \
                and "partial" in str(m_pt.get("note", ""))
            print(f"  ⑮ 半截文件标 partial（meta.partial={m_pt.get('partial')} / "
                  f"cover.partial={(m_pt.get('cover') or {}).get('partial')} / "
                  f"note={m_pt.get('note')!r}）：", "OK" if good15 else "FAIL")
            ok &= bool(good15)
        finally:
            RAW_ROOT = saved
    print("自检：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    import sys
    if "--self-test" in argv:
        return _self_test()
    if "--stats" in argv:
        dom = ""
        if "--domain" in argv:
            dom = argv[argv.index("--domain") + 1]
        s = stats(dom or None)
        if "--json" in argv:
            print(json.dumps({"schema": 1, "ok": True, "data": s}, ensure_ascii=False))
        else:
            print(f"原始层 {s['root']}（开关 {'on' if s['enabled'] else 'off'}）")
            # 列宽按**显示宽度**补位（DEF-20261110-78）：`{:<14}` 数的是 char 数，
            # 中文表头会少补 1 列/汉字 ⇒ 表格错位。单一实现 = scripts/v2/宽度.py。
            print(f"{_ljust('域', 14)}{_rjust('文件', 8)}{_rjust('gz MiB', 10)}"
                  f"{_rjust('天', 6)}{_rjust('首日', 13)}{_rjust('末日', 13)}{_rjust('补丁', 6)}")
            for k, v in s["domains"].items():
                print(f"{_ljust(str(k), 14)}{v['files']:>8}{v['gz_bytes']/1048576:>10.2f}"
                      f"{v['days']:>6}{v['first']:>13}{v['last']:>13}{v['patched']:>6}")
            t = s["total"]
            print(f"{_ljust('合计', 14)}{t['files']:>8}{t['gz_bytes']/1048576:>10.2f}")
        return 0
    if "--check" in argv:
        dom = argv[argv.index("--check") + 1] if len(argv) > argv.index("--check") + 1 else ""
        res = verify(dom) if dom else {d: verify(d, limit=200) for d in DOMAINS}
        bad = res.get("bad") if dom else [b for v in res.values() for b in v["bad"]]
        print(json.dumps({"schema": 1, "ok": not bad, "data": res,
                          "error": {"code": "raw_corrupt", "message": f"{len(bad)} 份不符"}
                          if bad else None}, ensure_ascii=False, default=str))
        return 0 if not bad else 1
    print(__doc__)
    print("用法：原始层.py [--self-test | --stats [--domain D] [--json] | --check [D]]")
    return 2


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # 🔴 本模块是**共享层**：不能 import `_cli`（门禁「共享层边界」B1 逐模块允许集：原始层 → 只许 `路径`）
    #    ⇒ 守卫就地实现（与 `_cli.guard_argv` 同语义，只是不建依赖边）。
    import sys as _sys_q
    _KNOWN_FLAGS = ('--self-test', '--stats', '--json', '--domain', '--check')
    _VALUE_FLAGS = ('--domain',)

    def _guard_argv(argv):
        for _i, _a in enumerate(argv):
            if _a in ("-h", "--help"):
                print(__doc__)
                raise SystemExit(0)
            if _a.startswith("-") and _a not in _KNOWN_FLAGS:
                print(f"bad_args: 原始层 未知参数 {_a}（--help 看用法）", file=_sys_q.stderr)
                raise SystemExit(2)
            if _a in _VALUE_FLAGS and (_i + 1 >= len(argv) or argv[_i + 1].startswith("--")):
                print(f"bad_args: 原始层 {_a} 缺少值（--help 看用法）", file=_sys_q.stderr)
                raise SystemExit(2)
        return argv

    import sys
    # 🔴 GBK 控制台/计划任务下打印 ⑪ / ⑫ / ⇒ 会 UnicodeEncodeError 崩在**输出**上，
    #    看起来像"脚本坏了"（已知陷阱 #14，2026-10-18 本文件的自检又踩一次）。
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                          # noqa: BLE001
            pass
    _guard_argv(sys.argv[1:])
    sys.exit(main(sys.argv[1:]))
