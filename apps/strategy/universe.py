# -*- coding: utf-8 -*-
r"""股票池引用解析 —— CONFIG.universe 的语法、解析与指纹（方案 §5.7，2026-09-24）。

策略一行引用（loader 只做语法校验，解析发生在快照导出/回测前）：

    CONFIG["universe"] = ["pool:csi800_real"]          # 股票池库（推荐）
                            "csv:D:\...\csi800_real.csv"     # CHESHI 文件级互操作
                            "600519.SH"                      # 裸代码（常量）

- **区间制统一语义**（与 `strategy pool` 同一 SQL）：
  `d BETWEEN valid_from AND COALESCE(valid_to, d)` ——
  静态池全区间常量成员（pit=0，asof 仅 provenance）；规则池真实区间（pit=1，时点正确）。
- **指纹**（方案 §5.5 可复现）：每个来源给出 {source, pit, n, sha256(排序代码集)}，
  随快照 manifest 落盘 —— 回测报告能回答"当时池是什么"。
- **池库 = DuckLake `E:\A-data\ducklake_pools\`**（2026-09-29 由单体 `pools.duckdb` 迁入）：
  解析走 v2 共享层 `scripts\v2\lakedb.py` 的 `LAKES["pools"]`（元数据单一来源，勿另抄路径）——
  内存库 → LOAD ducklake/sqlite → 只读 ATTACH → `USE pool`（无前缀表名，AGENTS.md 硬约束 1）；
  连接打开→查→关，**不驻留**。
  `ADATA_DB_MODE=legacy` 时由 lakedb 回落旧 `E:\A-data\pools.duckdb`（🔴 通道已停用：旧库 2026-09-29 已删；回滚只能走快照恢复 + 重建业务层）。
- **只读、只查不写**：DuckLake 不支持 PRIMARY KEY/UNIQUE/CHECK/SEQUENCE，
  `pools` / `pool_members`（pool,ts_code,valid_from）/ `pool_log.seq` 的唯一性由应用层
  （Rust `strategy pool` CLI，已改造）保证；本模块没有任何池写逻辑。
"""
from __future__ import annotations

import csv
import hashlib
import os
import re
from datetime import date

import duckdb

from .errors import BadArgs


#: 🔴 **池命令的真入口提示**（DEF-20261110-16，2026-11-11）：池子 CLI 只在 **Rust 侧**
#: 的 `strategy.exe pool <子命令>`（12 条），`python -m strategy pool …` **不存在**
#: （实测 rc=2「未知命令 pool」）。此前 5 处用户可见文案把用户指向不存在的命令
#: ⇒ 接手的人第一步就撞墙。这里收敛成**一个惰性函数**，别再手写第二份。
#: ⚠️ 惰性（函数内 import）：`pipeline` 会 import 本模块 ⇒ 模块级 import 会成环。
def _pool_cli() -> str:
    """`<strategy.exe> pool` —— 只在**报错路径**调用（沿 pipeline 的同一常量，不在 PATH）。"""
    from .pipeline import STRATEGY_EXE
    return f"{STRATEGY_EXE} pool"


# ---- 池库路径（元数据单一来源 = v2 共享层 lakedb；2026-09-29 DuckLake 化）----
# 路径写两处必然有一处漏改，故只从 lakedb.LAKES["pools"] 取；顺带继承它的
# ADATA_DB_MODE=legacy 回落开关（🔴 旧库 2026-09-29 已删，通道停用）。_lakedb() 与 dblink 同构（不改 dblink）。
def _lakedb():
    """取 v2 共享层 lakedb（该目录不在包路径内，按需入 sys.path；import 有模块缓存）。"""
    import sys
    v2 = r"E:\A-data\scripts\v2"
    if v2 not in sys.path:
        sys.path.insert(0, v2)
    import lakedb
    return lakedb


_POOLS = _lakedb().LAKES["pools"]
POOLS_LAKE_DIR = str(_POOLS.catalog.parent).replace("\\", "/")   # E:/A-data/ducklake_pools
POOLS_CATALOG = str(_POOLS.catalog).replace("\\", "/")           # …/ducklake_pools/catalog.db
POOLS_DATA = str(_POOLS.data).replace("\\", "/")                 # …/ducklake_pools/data
# 旧单体库 E:/A-data/pools.duckdb —— 2026-09-29 已删除；ADATA_DB_MODE=legacy 回滚通道随之停用
POOLS_LEGACY = str(_POOLS.legacy).replace("\\", "/")
POOLS_DB = POOLS_LEGACY   # 旧名兼容（注意：语义 = legacy 回落库，非在用库）


def pools_db_path() -> str:
    """当前形态下池库的存在性判据路径：lake → catalog.db；legacy → 旧 pools.duckdb（2026-09-29 已删，通道停用）。"""
    return POOLS_LEGACY if _lakedb().db_mode() == "legacy" else POOLS_CATALOG


# 语法（validate_universe 的唯一权威）
_POOL_RE = re.compile(r"^pool:([A-Za-z0-9_\-]{1,64})$")
_CSV_RE = re.compile(r"^csv:(.+)$")
_TSCODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
# 加密标的清单（2026-10-02）：`crypto:BTCUSDT,ETHUSDT`
# 与 A 股 ts_code 语法**刻意不重叠**（`BTCUSDT` 既非 6 位数字也无 .SH 后缀），
# 所以不存在"同一个串两域各解各的"的歧义 —— 这是两个域能共用 universe 键的前提。
# 🔴 **单符号规则抽成常量**（2026-10-16 DEF-20261016-06）：清单正则与"逐符号点名"必须用
# **同一条**规则 —— 两处各写一份必然漂移，而漂移的后果是"点名说的合法"≠"整体接受的合法"。
# 拼出来的字符串与原字面量**逐字符相同**（`_CRYPTO_RE.pattern` 不变，回归测试钉死）。
# 上下限也一并抽出来：文案里的「2~20 位」与长度提示里的「上限」都从它取，不再各写一份。
_CRYPTO_SYM_MIN, _CRYPTO_SYM_MAX = 2, 20
_CRYPTO_SYM = rf"[A-Z0-9]{{{_CRYPTO_SYM_MIN},{_CRYPTO_SYM_MAX}}}"
_CRYPTO_SYM_RE = re.compile(rf"^{_CRYPTO_SYM}$")
_CRYPTO_RE = re.compile(rf"^crypto:({_CRYPTO_SYM}(?:,{_CRYPTO_SYM})*)$")


def is_crypto_symbol(tok: object) -> bool:
    """符号是否匹配加密域的**规范形态**（`[A-Z0-9]{2,20}`，大写）。

    用途：装配前把"库里有、但不是规范形态"的标的（DEF-20261117-05 的 5 只非 ASCII 标的：
    `龙虾USDT` 等，币安真实上架）**显式跳过并记账**，而不是让它们一路走到引擎里 fail-closed
    把整轮打停。⚠️ 这条**不是**放宽：D-MMR 的 fail-closed 一个字没改，被跳过的标的从
    "隐含崩掉"变成"显式可见的跳过计数"。
    """
    return bool(_CRYPTO_SYM_RE.match(str(tok or "")))

# 点名时最多列出的非法符号数：清单可能**整串**都不合法（如全中文），
# 报错是给人定位问题用的，不是把清单再打印一遍（旧行为实测 254 只清单 ⇒ 2374 字符）。
_CRYPTO_DIAG_MAX = 10
# 单个名字最多显示几个字符（R1）：超长截断 + 保留长度提示 ⇒ 报错长度与输入规模**解耦**。
_CRYPTO_DIAG_NAME_MAX = 24
_CRYPTO_DIAG_ALL = "若确需全池可写 crypto:ALL（由数据源按库内符号现场展开）"
# 下一步动作**随病灶变**（R2）：空项是「逗号多了」（空串没法「剔除」），非法符号才是「剔除它」。
_CRYPTO_DIAG_TIP_BAD = "剔除该符号后重试"
_CRYPTO_DIAG_TIP_EMPTY = "删掉多余逗号后重试"
_CRYPTO_DIAG_TIP_BOTH = "删掉多余逗号、剔除上述符号后重试"


def _crypto_name_disp(name: str) -> str:
    """名字的展示形态：超长则**掐头留尾**截断 + 保留长度提示（报错长度不随输入线性膨胀）。

    **留尾 4 字是有意的**：超过 24 字的名字必然非法（上限 20），而这类乱串常见于「两个符号漏了逗号」
    （`BTCUSDTETHUSDT…`）或带后缀 —— 只留头会把区分信息丢掉（截断总长 ≈ `_CRYPTO_DIAG_NAME_MAX`）。
    """
    if len(name) <= _CRYPTO_DIAG_NAME_MAX:
        return repr(name)
    return f"{name[:16]!r}…{name[-4:]!r}（长 {len(name)} 字，超上限 {_CRYPTO_SYM_MAX}）"


def _crypto_spec_diag(spec: str) -> str:
    r"""`crypto:` 清单**整体失配**时的逐符号诊断（缺陷单 DEF-20261016-06 的修复本体）。

    **为什么需要它**：`_CRYPTO_RE` 用 `^…$` **整体匹配** ⇒ 清单里**一个**非法符号就让整串失配；
    旧文案只把整串 `repr` 出来 —— 254 只清单实测报错 **2374 字符**，既不告诉调用方"是哪一个"，
    到了显示层还会被截断（生产侧只看到前几个符号就断了）。

    **库内确有这类符号**：`币安人生USDT`（币安真实可交易合约，`symbol_meta` 里有它），
    所以"按库内符号自动建池"会**随机踩雷** —— 取决于该时段池里有没有它。

    **三类病灶分开说、各自的下一步动作不同**（2026-10-16 收尾轮 R1/R2/R3）：
    · **空项**（多余/连续逗号）⇒ 按**出现处数**计，动作 =「删掉多余逗号」（空串没法「剔除」）；
    · **非法符号** ⇒ 按**去重后个数**计，动作 =「剔除该符号」；
    · 单个名字**超长**（R1）⇒ 截断显示 + 保留长度提示（见 `_crypto_name_disp`）。

    **计数口径**（R3，两处统一、并在文案里明写）：**符号按去重后的个数**、**空项按出现处数**
    —— 旧版非法按去重、合法按 token，两个口径混用会让人读错（`BTCUSDT×3,坏符号` 曾报「其余 3 个合法」）。

    **字符集与 fail-closed 都不动**：仍 `[A-Z0-9]{2,20}`（不放宽 —— 符号名会被用于拼路径/文件名，
    缺陷单 §5 反方考量 3）；非法一律**拒跑**，不静默丢弃（丢弃会让回测标的与声明不符）。

    返回形如：`声明含 1 个非法符号 ['币安人生USDT']；其余 253 个合法（计数口径 = 符号去重后的个数、
    空项按出现处数；允许 [A-Z0-9]{2,20}：2~20 位大写字母/数字）；剔除该符号后重试；若确需全池可写 crypto:ALL（…）`
    """
    body = spec[len("crypto:"):]
    if not body:
        return ("声明为空（`crypto:` 后没有任何符号）—— 应形如 `crypto:BTCUSDT,ETHUSDT`，"
                "全池写 `crypto:ALL`")
    toks = body.split(",")
    n_empty = sum(1 for t in toks if not t)      # 空项按**出现处数**计（R2：动作是删逗号）
    ok_seen: set[str] = set()                     # 合法符号按**去重后个数**计（R3：与非法侧同口径）
    bad_seen: set[str] = set()
    bad: list[str] = []
    for t in toks:
        if not t:
            continue                              # 空项单独计数，不算「符号」
        if _CRYPTO_SYM_RE.match(t):
            ok_seen.add(t)
        elif t not in bad_seen:
            bad_seen.add(t)
            bad.append(t)
    if not bad and not n_empty:  # 逐符号都合法却整体失配 ⇒ 不是字符集问题，别给错诊断
        return (f"声明整体不匹配清单语法（{len(toks)} 个符号逐个合法，疑似分隔符/空白问题）："
                f"{spec[:120]!r}")
    parts: list[str] = []
    if n_empty:
        parts.append(f"{n_empty} 处空项（多余或连续逗号）")
    if bad:
        shown = ", ".join(_crypto_name_disp(t) for t in bad[:_CRYPTO_DIAG_MAX])
        more = f"（另 {len(bad) - _CRYPTO_DIAG_MAX} 个未列出）" if len(bad) > _CRYPTO_DIAG_MAX else ""
        parts.append(f"{len(bad)} 个非法符号 [{shown}]{more}")
    tip = (_CRYPTO_DIAG_TIP_BOTH if (n_empty and bad)
           else _CRYPTO_DIAG_TIP_EMPTY if n_empty else _CRYPTO_DIAG_TIP_BAD)
    return (f"声明含 {' 与 '.join(parts)}；其余 {len(ok_seen)} 个合法"
            f"（计数口径 = 符号去重后的个数、空项按出现处数；允许 {_CRYPTO_SYM}："
            f"{_CRYPTO_SYM_MIN}~{_CRYPTO_SYM_MAX} 位大写字母/数字）；{tip}；{_CRYPTO_DIAG_ALL}")


SPEC_KINDS = ("pool", "csv", "code")

# ---- 规则型滚动成员（`crypto_roll:`，DEF-20261024-08 · 2026-10-27）----
# **语法权威仍在本文件**（与 pool:/csv:/crypto:/fut: 并列），但只回答"这个串合不合法"：
# 不开库、不算成员（loader 加载期就是这种轻量校验）。解析/计算在 `crypto_pool.py`。
# 为什么单开一条前缀而不是 `crypto:roll:...`：`crypto:` 后面跟的是**逗号分隔的符号表**，
# 塞进 `:` 会让 `_CRYPTO_RE` 与逐符号诊断（DEF-20261016-06）的语义打架，
# 而且"crypto: 项 = 字面量清单"这条既有契约会被破坏（存量 run 的语义不能变）。
_ROLL_PREFIX = "crypto_roll:"


def _roll_rule(spec: str):
    """`crypto_roll:` 声明 → 规则对象（非法即 BadArgs，文案可直接执行）。"""
    from .crypto_pool import parse_roll_spec
    return parse_roll_spec(spec)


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

    每项必须是 pool:<名> / csv:<路径> / 裸 ts_code（6 位带后缀）/ **crypto:<SYM[,SYM]>**（加密域）/
    **crypto_roll:<N>:<LOOKBACK>[:<REBALANCE>][:<METRIC>]**（加密域规则型滚动成员，DEF-20261024-08）之一。
    **空列表放行**（= 不声明池、以快照标的为准 —— 测试夹具/快照直给场景）；
    解析不在这里（加载期不开库）—— resolve() 才做，且空 universe 在解析时拒绝。

    ⚠️ **加密项不参与 A 股 resolve()**：`crypto:` 只是"标的声明"，由
    `sources.materialize_bars_crypto` 直接读；混用（同一 universe 里既有 crypto: 又有 pool:）
    在 pipeline 里 fail-closed —— 两域不混跑是设计边界，不是疏漏。
    """
    items = [universe] if isinstance(universe, str) else universe
    if not isinstance(items, (list, tuple)):
        raise BadArgs("CONFIG.universe 须为 str 或 list[str]（pool:/csv:/裸 ts_code/crypto:）")
    out: list[str] = []
    for it in items:
        if not isinstance(it, str) or not it:
            raise BadArgs(f"CONFIG.universe 元素须为非空 str：{it!r}")
        if it.startswith(_ROLL_PREFIX):
            _roll_rule(it)          # 合法性判据 = crypto_pool.parse_roll_spec（不猜、不静默通过）
            out.append(it)
        elif (_POOL_RE.match(it) or _CSV_RE.match(it) or _TSCODE_RE.match(it)
                or _CRYPTO_RE.match(it) or _FUT_RE.match(it)):
            out.append(it)
        elif it.startswith("crypto:"):
            # 🔴 逐符号点名（2026-10-16 缺陷单 DEF-20261016-06）：整体失配 ≠ 说不清是哪一个。
            # 判据：`crypto:BTCUSDT,币安人生USDT` ⇒ 报错必须**点名** `币安人生USDT`
            #（旧文案只回显整串 —— 254 只清单 2374 字符，显示层一截断就什么都看不出来）。
            # 语义不变：仍然 fail-closed（非法符号一个都不放过，只是"说清楚是谁"）。
            raise BadArgs(f"CONFIG.universe 语法非法：crypto: {_crypto_spec_diag(it)}")
        else:
            raise BadArgs(
                f"CONFIG.universe 语法非法：{it!r}"
                "（须 pool:<名> | csv:<路径> | 裸 ts_code 600000.SH | "
                "crypto:BTCUSDT,ETHUSDT | crypto_roll:top40:6M | fut:MA2701.CZCE,RB0.SHFE）"
            )
    return out


def crypto_symbol_list(spec: object, *, what: str = "exclude_symbols",
                       lake_ok: "Callable[[str], bool] | None" = None) -> list[str]:
    r"""把"一串加密符号"规范成**去重保序**的清单（DEF-20261022-22 交付）。

    为什么要它：`exclude_symbols` 这类"点名"声明必须与 `universe` 的 `crypto:` 清单用
    **同一条**符号规则（`_CRYPTO_SYM`）—— 两处各写一份正则必然漂移，漂移的后果是
    "universe 认的符号，排除项不认"（或反过来），而这类不一致只在某些池子上才暴露。

    接受形态：`None` / 空串（= 不排除）、`list[str]`、逗号或空白分隔的 `str`。
    每个 token 须匹配 `[A-Z0-9]{2,20}`（**大写**，与 `crypto:` 清单同规则；不做静默 upper
    —— 拼错大小写就等于没排除，宁可在装配前报错点名）。非法/空 token ⇒ `BadArgs`。
    """
    if spec is None:
        return []
    if isinstance(spec, str):
        toks = [t for t in re.split(r"[,\s]+", spec.strip()) if t]
    elif isinstance(spec, (list, tuple, set)):
        toks = []
        for it in spec:
            if not isinstance(it, str):
                raise BadArgs(f"CONFIG.{what} 的元素须为 str，得到 {type(it).__name__}: {it!r}")
            toks += [t for t in re.split(r"[,\s]+", it.strip()) if t]
    else:
        raise BadArgs(
            f"CONFIG.{what} 须为 list[str] 或逗号分隔的 str，得到 {type(spec).__name__}")
    bad: list[str] = []
    out: list[str] = []
    seen: set[str] = set()
    for t in toks:
        if not _CRYPTO_SYM_RE.match(t):
            # 🔴 DEF-20261117-05 第③①条（老板 2026-11-30 批「A全按推荐」）：允许**非 ASCII 的
            # 真实标的**（龙虾USDT 等 5 只，币安正规上架）进排除表，但**必须**能在 lake 里
            # 查到（白名单兜底）。ASCII 拼错（btcusdt / BTCCUSDT）仍然照旧拒跑 ——
            # "拼错的排除项等于没排除"这条守门一个字没松。
            if (lake_ok is not None and not t.isascii() and t not in seen and lake_ok(t)):
                seen.add(t)
                out.append(t)
                continue
            if t not in bad:
                bad.append(t)
            continue
        if t not in seen:
            seen.add(t)
            out.append(t)
    if bad:
        shown = ", ".join(_crypto_name_disp(t) for t in bad[:_CRYPTO_DIAG_MAX])
        more = f"（另 {len(bad) - _CRYPTO_DIAG_MAX} 个未列出）" if len(bad) > _CRYPTO_DIAG_MAX else ""
        raise BadArgs(
            f"CONFIG.{what} 含 {len(bad)} 个非法符号 [{shown}]{more}"
            f"（允许 {_CRYPTO_SYM}：{_CRYPTO_SYM_MIN}~{_CRYPTO_SYM_MAX} 位**大写**字母/数字，"
            f"与 universe 的 crypto: 清单同一条规则）—— 拼错的排除项等于没排除，故拒跑")
    return out


def crypto_symbols_of(universe: object) -> list[str]:
    """从 universe 里取加密标的（`crypto:` 项）；无则空列表。

    只做**提取**不做校验（语法已在 validate_universe 保证）；多个 `crypto:` 项会合并去重。
    """
    items = [universe] if isinstance(universe, str) else (universe or [])
    out: list[str] = []
    for it in items:
        if isinstance(it, str) and (m := _CRYPTO_RE.match(it)):
            out += [s.strip().upper() for s in m.group(1).split(",") if s.strip()]
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


_FUT_RE = re.compile(r"^fut:([A-Za-z0-9]+\.[A-Z]{2,6}(?:,[A-Za-z0-9]+\.[A-Z]{2,6})*)$")


def fut_symbols_of(universe: object) -> list[str]:
    """从 universe 里取期货合约（`fut:` 项）；无则空列表。

    语法 = `fut:<合约>[,<合约>]`，合约形如 `MA2701.CZCE`（郑商所 4 位年码）或
    `MA0.CZCE`（主力连续 —— **只作研究序列，不可用于撮合/盈亏**，见 docs §2）。
    只做**提取**不做校验；多个 `fut:` 项合并去重（保持大小写：合约码大小写即语义）。
    """
    items = [universe] if isinstance(universe, str) else (universe or [])
    out: list[str] = []
    for it in items:
        if isinstance(it, str) and (m := _FUT_RE.match(it.strip())):
            out += [s.strip() for s in m.group(1).split(",") if s.strip()]
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


def _sha256_codes(codes: list[str]) -> str:
    """代码清单指纹（**UTF-8**，2026-10-31 修）。

    🔴 原为 `.encode("ascii")` ⇒ 只要清单里有一只**非 ASCII 合约名**（加密库里现存这类
    符号，如"牛来USDT"）就抛 `UnicodeEncodeError`。后果不是"少个指纹"而是：
    `pipeline._emit_report` 的池指纹段被 `except Exception` 吞成 `pool_error`，
    **`run.json.pool` 落空** —— `crypto_roll` 时点池恰恰以"池是时点的、可审计"为卖点，
    证据却整块丢失（2026-10-31 生产模式验收实测：PIT top40 的 run.json.pool = {}）。
    修法 = 改 UTF-8：对**纯 ASCII 清单逐字节相同** ⇒ 既有池指纹逐位不变（零回归）；
    含非 ASCII 的清单从"崩"变成"能算"，是新能力而不是改口径。
    """
    return hashlib.sha256("\n".join(sorted(codes)).encode("utf-8")).hexdigest()


def _resolve_pool(name: str, start: str, end: str,
                  with_intervals: bool = False) -> tuple[list[str], bool, list]:
    """区间重叠解析（与 strategy pool resolve --from/--to 同一 SQL）→ (排序代码, pit, 区间)。

    2026-09-29 起池库 = DuckLake（内存库 + 只读挂 lake + `USE pool`，无前缀表名）；
    只读查询，不驻留连接。ADATA_DB_MODE=legacy 通道已停用（旧 pools.duckdb 2026-09-29 已删）。

    `with_intervals=True`（universe_mode="daily" 用，2026-09-30 池资产化）：
    **同一次查询顺带返回区间级明细** `[(ts_code, valid_from, valid_to|None), …]`
    （不展开到日、不重复扫库）；False 时第三项为空列表，调用方零行为变化。
    """
    mode = _lakedb().db_mode()
    need = pools_db_path()
    if not os.path.exists(need):
        raise BadArgs(
            f"池库不存在（{mode} 形态）：{need}"
            f" —— lake 形态先迁移/{_pool_cli()} init；回滚只能走快照恢复（md_tools backup restore）+ 重建业务层（旧单体库 2026-09-29 已删，ADATA_DB_MODE=legacy 已停用）"
            f" 走旧库 {POOLS_LEGACY}")
    con = duckdb.connect()
    try:
        try:
            _lakedb().lake_attach(con, "pools", alias="pool", ro=True, use=True)
        except Exception as e:  # noqa: BLE001 —— 扩展缺失/catalog 损坏都要转成语义错误
            raise BadArgs(f"挂载池库失败（{mode} 形态）：{e}") from e
        row = con.execute(
            "SELECT kind, pit FROM pools WHERE name = ?", [name]
        ).fetchone()
        if row is None:
            raise BadArgs(f"池不存在：{name}（{_pool_cli()} list 看清单）")
        pit = bool(row[1])
        win = ("WHERE pool = ? AND valid_from <= CAST(? AS DATE) "
               "AND COALESCE(valid_to, DATE '9999-12-31') >= CAST(? AS DATE) ")
        if with_intervals:
            rows = con.execute(
                "SELECT ts_code, valid_from, valid_to FROM pool_members " + win
                + "ORDER BY ts_code, valid_from", [name, end, start]).fetchall()
            codes = sorted({r[0] for r in rows})
            return codes, pit, [tuple(r) for r in rows]
        rows = con.execute(
            "SELECT DISTINCT ts_code FROM pool_members " + win + "ORDER BY ts_code",
            [name, end, start]).fetchall()
        return [r[0] for r in rows], pit, []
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


def resolve(universe: object, start: str, end: str, *, daily: bool = False) -> dict:
    """解析 universe → {codes, members, period}（导出/回测前调用）。

    - start/end：YYYYMMDD（CONFIG.period 同格式）；pool 走区间重叠，csv/code 视为全区间常量。
    - members：逐来源指纹（source/pit/n/sha256），进快照 manifest（方案 §5.5/§5.7）。
    - codes：各来源并集去重排序。
    - **daily=True**（2026-09-30 池资产化，配 CONFIG.universe_mode="daily"）：额外返回
      `intervals` = 全来源区间级明细 `[(ts_code, valid_from, valid_to|None), …]`，
      供下游物化"当日是否在池"列（`in_universe`）——把**逐日成分**从"每个策略自己写 SQL"
      上提为数据源期的一次性能力；csv/裸代码按"全区间常量成员"合成区间（语义与并集一致）。
    """
    specs = validate_universe(universe)
    if not specs:
        raise BadArgs("universe 为空，无法解析代码集（须声明 pool:/csv:/裸 ts_code）")
    s = f"{start[:4]}-{start[4:6]}-{start[6:8]}" if len(start) == 8 else start
    e = f"{end[:4]}-{end[4:6]}-{end[6:8]}" if len(end) == 8 else end
    all_codes: set[str] = set()
    members: list[dict] = []
    intervals: list[tuple] = []
    roll_meta: dict | None = None          # 规则型滚动池的留痕（进 run.json 的 pool 段）
    _d0, _d1 = date.fromisoformat(s[:10]), date.fromisoformat(e[:10])
    for spec in specs:
        ivs: list[tuple] = []
        if spec.startswith("pool:"):
            name = spec[5:]
            codes, pit, ivs = _resolve_pool(name, s, e, with_intervals=daily)
            src = spec
        elif spec.startswith("csv:"):
            codes = _resolve_csv(spec[4:])
            pit = False
            src = spec
            ivs = [(c, _d0, _d1) for c in codes]
        elif spec.startswith(_ROLL_PREFIX):
            # 规则型滚动成员（DEF-20261024-08）：成员**随日期变化** ⇒ pit=True，
            # 区间由规则现算（`crypto_pool.resolve_roll`，只读加密库）。
            # 这里**不复刻**任何排名逻辑：口径与审计都在 crypto_pool，双写必然漂移。
            if roll_meta is not None:
                raise BadArgs(
                    f"一次回测只允许**一条** crypto_roll 规则（已解析过 {roll_meta['rule']}），"
                    f"又遇到 {spec!r} —— 两条规则并集既无 in_universe 语义也无成员指纹可言")
            from .crypto_pool import resolve_roll
            _rr = resolve_roll(spec, s, e)
            codes = list(_rr["codes"])
            pit = True
            src = spec
            ivs = list(_rr["intervals"])
            roll_meta = {
                "rule": _rr["rule"],
                "rule_sha256": _rr["meta"]["rule_sha256"],
                "members_sha256": _rr["members_sha256"],     # 成员指纹（区间级）
                "daily_sha256": _rr["daily_sha256"],         # 成员指纹（逐日展开级）
                "union_sha256": _rr["union_sha256"],
                "n_intervals": _rr["n_intervals"],
                "n_symbols": _rr["n_symbols"],
                "n_rebalances": len(_rr["rebalance_dates"]),
                "rebalance_dates": _rr["rebalance_dates"],
                "short_rebalances": _rr["short_rebalances"],
                "coverage": _rr["meta"]["coverage"],
            }
        elif spec.startswith("crypto:"):
            # 🔴 **显式识别 crypto: 项**（2026-10-02 全项目审查 SP-04 修）。
            #
            # 原先落到下面的 `else` 分支 → `_TSCODE_RE.match(spec)` 对
            # `"crypto:BTCUSDT"` 返回 **None** → `None.group(0)` 抛 **AttributeError**，
            # 而调用侧 `pipeline.py` 用 `except Exception: pool_fp = None` **静默吞掉**
            # ⇒ 加密 run 的产物/manifest **静默缺 universe 指纹**（A 股有），
            # 复现凭据只剩策略文件；同时其它真实的 resolve 错误也被一并掩盖。
            #
            # 语义：加密标的**不参与 A 股的池/时点解析**（它没有 pit 概念、也不在池库里），
            # 故这里只做**语法校验 + 原样回传**，并显式标注 `pit=False`
            # （加密标的在回测区间内恒定存在，不构成时点约束）。
            from .universe import crypto_symbols_of as _cso  # 同模块，仅为可读性
            _cs = _cso([spec])
            if not _cs:
                raise BadArgs(f"crypto: 声明语法非法：{spec!r}（应形如 crypto:BTCUSDT,ETHUSDT）")
            codes = list(_cs)
            pit = False
            src = spec
            ivs = [(c, _d0, _d1) for c in codes]
        elif spec.startswith("fut:"):
            # 期货合约（2026-10-13 新增）：与 crypto: 同构 —— **不参与 A 股池/时点解析**，
            # 只做语法校验 + 原样回传，并标 `pit=False`（期货无"池"概念；主力与次主力的
            # 逐日切换由 `fut_main` 在装配阶段落成 `in_universe` 列，不在 universe 层管）。
            from .universe import fut_symbols_of as _fso
            _fs = _fso([spec])
            if not _fs:
                raise BadArgs(
                    f"fut: 声明语法非法：{spec!r}（应形如 fut:MA2701.CZCE,RB0.SHFE —— "
                    f"交易所后缀 + 合约码；郑商所是 4 位年码）")
            codes = list(_fs)
            pit = False
            src = spec
            ivs = [(c, _d0, _d1) for c in codes]
        else:
            m = _TSCODE_RE.match(spec)
            if m is None:
                # fail-closed 且**说清楚**：别再让 AttributeError 被上层吞掉
                raise BadArgs(
                    f"universe 项无法识别：{spec!r}。支持四种写法 —— "
                    f"`pool:<池名>` / `csv:<路径>` / `crypto:<SYM,SYM>` / `fut:<合约,合约>` / "
                    f"6 位裸代码（如 600519.SH）")
            codes = [m.group(0)]
            pit = True  # 裸代码视为恒定存在（调用方负责其生命周期）
            src = spec
            ivs = [(c, _d0, _d1) for c in codes]
        if not codes:
            raise BadArgs(f"universe 来源解析为空：{spec}（区间 {start}~{end}？池未建？）")
        members.append({
            "source": src,
            "pit": pit,
            "n": len(codes),
            "sha256": _sha256_codes(codes),
        })
        all_codes.update(codes)
        intervals.extend(ivs)
    out = {"codes": sorted(all_codes), "members": members, "period": [start, end]}
    if roll_meta is not None:
        # 滚动池的成员表**无论 daily 与否都回传**（它就是"逐日成员"本身，
        # 调用方若只要代码集可以忽略；回测产物靠它回显成员指纹）
        out["universe_roll"] = roll_meta
        out["intervals"] = intervals
    if daily:
        out["universe_mode"] = "daily"
        out["intervals"] = intervals
    return out


def _check_alias(alias: str) -> str:
    """别名要内插进 SQL，按标识符规则白名单校验（防拼串注入）。"""
    if not isinstance(alias, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", alias):
        raise BadArgs(f"非法别名：{alias!r}（须标识符 [A-Za-z_][A-Za-z0-9_]*）")
    return alias


def pool_attach_sql(alias: str = "poolsdb") -> str:
    """池库只读挂载 SQL 串（自带 LOAD ducklake/sqlite，可拼进多语句 SQL 串）。

    与 `pool_join_sql` 配套：片段里的 `poolsdb.` 前缀由本函数挂出的别名提供。
    形态随 lakedb：默认挂 `ducklake_pools`（DATA_PATH + READ_ONLY），
    `ADATA_DB_MODE=legacy` 时回落旧 `pools.duckdb`（🔴 旧库 2026-09-29 已删，通道停用）。
    """
    _check_alias(alias)
    if _lakedb().db_mode() == "legacy":
        return (f"LOAD ducklake;\nLOAD sqlite;\n"
                f"ATTACH '{POOLS_LEGACY}' AS {alias} (READ_ONLY);")
    return (f"LOAD ducklake;\nLOAD sqlite;\n"
            f"ATTACH 'ducklake:sqlite:{POOLS_CATALOG}' AS {alias} "
            f"(DATA_PATH '{POOLS_DATA}', READ_ONLY);")


def pool_join_sql(pool: str, bars_alias: str, date_col: str,
                  alias: str = "poolsdb") -> str:
    """导出 SQL 用的区间 JOIN 片段（时点正确；静态池等价于全表 IN）。

    契约不变：片段引用 `<alias>.pool_members`，执行方须先把池库只读挂到该别名
    （2026-09-29 起池库是 DuckLake —— 挂载 SQL 取 `pool_attach_sql(alias)`；
    ADATA_DB_MODE=legacy 通道已停用（旧 pools.duckdb 2026-09-29 已删），片段本身两种形态通用）。
    pool 名已过 validate（[A-Za-z0-9_-]，可安全内插）；alias 走 _check_alias 白名单。
    （当前仓内无生产调用方，仅 tests 调用 —— 保留既有契约不动。）
    """
    if not _POOL_RE.match(f"pool:{pool}"):
        raise BadArgs(f"非法池名：{pool!r}")
    _check_alias(alias)
    b, d = bars_alias, date_col
    return (
        f"JOIN {alias}.pool_members pm ON pm.pool = '{pool}' "
        f"AND {b}.{d} BETWEEN pm.valid_from AND COALESCE(pm.valid_to, {b}.{d})"
    )
