# -*- coding: utf-8 -*-
"""股票池引用解析 —— CONFIG.universe 的语法、解析与指纹（方案 §5.7，2026-09-24）。

策略一行引用（loader 只做语法校验，解析发生在快照导出/回测前）：

    CONFIG["universe"] = ["pool:csi800_real"]          # pools.duckdb（推荐）
                            "csv:D:\\...\\csi800_real.csv"   # CHESHI 文件级互操作
                            "600519.SH"                      # 裸代码（常量）

- **区间制统一语义**（与 `strategy pool` 同一 SQL）：
  `d BETWEEN valid_from AND COALESCE(valid_to, d)` ——
  静态池全区间常量成员（pit=0，asof 仅 provenance）；规则池真实区间（pit=1，时点正确）。
- **指纹**（方案 §5.5 可复现）：每个来源给出 {source, pit, n, sha256(排序代码集)}，
  随快照 manifest 落盘 —— 回测报告能回答"当时池是什么"。
- pools.duckdb **只读短连接**（打开→查→关，不驻留，规避硬约束 4 的读写互斥窗口）。
"""
from __future__ import annotations

import csv
import hashlib
import os
import re

import duckdb

from .errors import BadArgs

POOLS_DB = r"F:\A-data\pools.duckdb"

# 语法（validate_universe 的唯一权威）
_POOL_RE = re.compile(r"^pool:([A-Za-z0-9_\-]{1,64})$")
_CSV_RE = re.compile(r"^csv:(.+)$")
_TSCODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")

SPEC_KINDS = ("pool", "csv", "code")


def _norm_code(raw: str) -> str:
    """6 位/剥零代码 → ts_code。与 Rust pool.rs to_ts_code 同规则（对拍测试锁定）：
    1~6 位纯数字左补零到 6 位（CHESHI Excel 剥零恢复），已有后缀校验透传。"""
    c = raw.strip().strip('"')
    if "." in c:
        up = c.upper()
        parts = up.split(".")
        if len(parts) == 2 and len(parts[0]) == 6 and parts[0].isdigit() and parts[1] in ("SH", "SZ", "BJ"):
            return up
        raise BadArgs(f"非法代码 {raw!r}（后缀须为 SH/SZ/BJ）")
    if c.isdigit() and 1 <= len(c) <= 6:
        c = c.zfill(6)
        suf = ("BJ" if c.startswith("92") else "SH" if c.startswith("9") else
               "SH" if c[0] in "56" else "BJ" if c[0] in "48" else "SZ")
        return f"{c}.{suf}"
    raise BadArgs(f"非法代码 {raw!r}（须 1~6 位数字或已带 .SH/.SZ/.BJ 后缀）")


def validate_universe(universe: object) -> list[str]:
    """CONFIG.universe 语法校验（loader 加载期调用）：str 或 list[str] → 归一为 list[str]。

    每项必须是 pool:<名> / csv:<路径> / 裸 ts_code（6 位带后缀）之一。
    **空列表放行**（= 不声明池、以快照标的为准 —— 测试夹具/快照直给场景）；
    解析不在这里（加载期不开库）—— resolve() 才做，且空 universe 在解析时拒绝。
    """
    items = [universe] if isinstance(universe, str) else universe
    if not isinstance(items, (list, tuple)):
        raise BadArgs("CONFIG.universe 须为 str 或 list[str]（pool:/csv:/裸 ts_code）")
    out: list[str] = []
    for it in items:
        if not isinstance(it, str) or not it:
            raise BadArgs(f"CONFIG.universe 元素须为非空 str：{it!r}")
        if _POOL_RE.match(it) or _CSV_RE.match(it) or _TSCODE_RE.match(it):
            out.append(it)
        else:
            raise BadArgs(
                f"CONFIG.universe 语法非法：{it!r}"
                "（须 pool:<名> | csv:<路径> | 裸 ts_code 600000.SH 形式）"
            )
    return out


def _sha256_codes(codes: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(codes)).encode("ascii")).hexdigest()


def _resolve_pool(name: str, start: str, end: str) -> tuple[list[str], bool]:
    """区间重叠解析（与 strategy pool resolve --from/--to 同一 SQL）→ (排序代码, pit)。"""
    if not os.path.exists(POOLS_DB):
        raise BadArgs(f"池库不存在，先 strategy pool init：{POOLS_DB}")
    try:
        con = duckdb.connect(POOLS_DB, read_only=True)
    except Exception as e:  # noqa: BLE001 —— 被占用/损坏都要转成语义错误
        raise BadArgs(f"打开池库失败（被占用？）：{e}") from e
    try:
        row = con.execute(
            "SELECT kind, pit FROM pools WHERE name = ?", [name]
        ).fetchone()
        if row is None:
            raise BadArgs(f"池不存在：{name}（strategy pool list 看清单）")
        pit = bool(row[1])
        rows = con.execute(
            "SELECT DISTINCT ts_code FROM pool_members "
            "WHERE pool = ? AND valid_from <= CAST(? AS DATE) "
            "AND COALESCE(valid_to, DATE '9999-12-31') >= CAST(? AS DATE) "
            "ORDER BY ts_code",
            [name, end, start],
        ).fetchall()
        return [r[0] for r in rows], pit
    finally:
        con.close()


def _resolve_csv(path: str) -> list[str]:
    """CHESHI 风格池 CSV 直读：BOM/`#` 注释/symbol 表头任意列 —— 与 Rust parse_pool_csv 同规则。"""
    if not os.path.exists(path):
        raise BadArgs(f"池 CSV 不存在：{path}")
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()
    col: int | None = None
    seen: set[str] = set()
    out: list[str] = []
    for i, line in enumerate(lines):
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        fields = [x.strip().strip('"') for x in t.split(",")]
        if col is None:
            known = [j for j, x in enumerate(fields)
                     if x.lower() in ("symbol", "code", "ts_code")]
            if known:
                col = known[0]
                continue
            if _TSCODE_RE.match(fields[0]) or (fields[0].isdigit() and len(fields[0]) <= 6):
                col = 0
            else:
                raise BadArgs(f"池 CSV 第 {i + 1} 行无法识别（首字段既非表头也非代码）：{t[:60]}")
        raw = fields[col] if col < len(fields) else ""
        if not raw:
            continue
        c = _norm_code(raw)
        if c not in seen:
            seen.add(c)
            out.append(c)
    if not out:
        raise BadArgs(f"池 CSV 未解析出任何代码：{path}")
    return out


def resolve(universe: object, start: str, end: str) -> dict:
    """解析 universe → {codes, members, period}（导出/回测前调用）。

    - start/end：YYYYMMDD（CONFIG.period 同格式）；pool 走区间重叠，csv/code 视为全区间常量。
    - members：逐来源指纹（source/pit/n/sha256），进快照 manifest（方案 §5.5/§5.7）。
    - codes：各来源并集去重排序。
    """
    specs = validate_universe(universe)
    if not specs:
        raise BadArgs("universe 为空，无法解析代码集（须声明 pool:/csv:/裸 ts_code）")
    s = f"{start[:4]}-{start[4:6]}-{start[6:8]}" if len(start) == 8 else start
    e = f"{end[:4]}-{end[4:6]}-{end[6:8]}" if len(end) == 8 else end
    all_codes: set[str] = set()
    members: list[dict] = []
    for spec in specs:
        if spec.startswith("pool:"):
            name = spec[5:]
            codes, pit = _resolve_pool(name, s, e)
            src = spec
        elif spec.startswith("csv:"):
            codes = _resolve_csv(spec[4:])
            pit = False
            src = spec
        else:
            codes = [_TSCODE_RE.match(spec).group(0)]  # type: ignore[union-attr]
            pit = True  # 裸代码视为恒定存在（调用方负责其生命周期）
            src = spec
        if not codes:
            raise BadArgs(f"universe 来源解析为空：{spec}（区间 {start}~{end}？池未建？）")
        members.append({
            "source": src,
            "pit": pit,
            "n": len(codes),
            "sha256": _sha256_codes(codes),
        })
        all_codes.update(codes)
    return {"codes": sorted(all_codes), "members": members, "period": [start, end]}


def pool_join_sql(pool: str, bars_alias: str, date_col: str) -> str:
    """导出 SQL 用的区间 JOIN 片段（时点正确；静态池等价于全表 IN）。

    使用前先 `ATTACH '<POOLS_DB>' AS poolsdb (READ_ONLY)`，且 pool 名已过 validate
    （[A-Za-z0-9_-]，可安全内插）。
    """
    if not _POOL_RE.match(f"pool:{pool}"):
        raise BadArgs(f"非法池名：{pool!r}")
    b, d = bars_alias, date_col
    return (
        f"JOIN poolsdb.pool_members pm ON pm.pool = '{pool}' "
        f"AND {b}.{d} BETWEEN pm.valid_from AND COALESCE(pm.valid_to, {b}.{d})"
    )
