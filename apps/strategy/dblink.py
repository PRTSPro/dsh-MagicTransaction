# -*- coding: utf-8 -*-
r"""数据库挂载正本 —— 直连消费模式的统一连接层（2026-09-28 直连改造）。

背景：快照机制退役（用户定：数据库已完工，下游直连才是正路），bars/ind 的数据来源
从"先导 parquet 快照"改为"现场 ATTACH 大库"。本模块集中管理挂载与口径事件表：

- attach_biz(con)   业务层 DuckLake（只读，四步模板见 AGENTS.md 硬约束 1）
- attach_fin(con)   财务库 ducklake_fin（只读；2026-09-29 由 financial.duckdb 迁入，MVCC 无写时独占）
- attach_idx(con)   指数日线库 ducklake_idx（只读；2026-09-29 由 index.duckdb 迁入）
- index_attach_sql()  同上，但返回可拼进多语句 SQL 串的 ATTACH 语句（study 等批量 SQL 用）
- attach_ind(con)   指标库 ducklake_ind（只读；2026-09-29 由 indicators.duckdb 迁入（旧单体库 2026-09-29 已删），
  旧只读镜像 mirror\indicators.duckdb 随之退役；旧单体库 indicators.duckdb 2026-09-29 已删，legacy 回落不可用）；形态解析见 ind_spec()
- ~~attach_bt / bt_spec~~  **已删除**（2026-10-01 全项目 review）：回测冻结 K 线库
  ducklake_bt 已于 2026-09-29 退役删除，`bars="kline"` 现 fail fast（文案指向 `bars="lake"`）；
  原 docstring 与 sources.py 仍引用这两个不存在的函数（悬空引用，已一并清理）。
- fin_point_alias_sql()  会话级别名视图：fin_ttm_ev / fin_share_ev ← fin2 事件表
- check_point_freshness(con)  事件表水位 vs tsh_* 最新公告日 —— 过期即 fail loudly
  （事件表由 scripts\v2\落地\财务时点事件落地.py 从口径正本重放物化，
   财务日更后必须重跑；消费侧不做静默重建，宁可报错不可悄悄用旧口径）

口径正本：apps/strategy/fin_sql/fin_point_views.sql（视图形态，事件溯源 PIT）；
物化形态：ducklake_fin 的 fin_ttm_ev / fin_share_ev / fin_point_meta。
"""
from __future__ import annotations

import os
from pathlib import Path

from .errors import BadArgs

# 🔴 2026-10-23 实盘容器化：原为两条硬编码 `E:/A-data/ducklake{,/data}` ⇒ 容器里
#    `live run` 报 `Unable to open database "E:/A-data/ducklake/catalog.db"`
#    （整个 A 股容器一行信号都出不来）。改成与 `lakedb.LAKE_ROOT` **同一套变量优先级**
#    （`ADATA_LAKE_ROOT` → `ADATA_ROOT` → E 盘字面量），本机行为逐位不变。
#    ⚠️ idx/fin/ind 等库本来就经 `_lakedb().LAKES` 取路径，只有 biz 这两条是硬编码。
_LAKE_ROOT = (os.environ.get("ADATA_LAKE_ROOT") or os.environ.get("ADATA_ROOT")
              or r"E:\A-data")
LAKE_CATALOG = (Path(_LAKE_ROOT) / "ducklake" / "catalog.db").as_posix()
LAKE_DATA = (Path(_LAKE_ROOT) / "ducklake" / "data").as_posix()
# 物化事件表的重建正本（口径 SQL 在 apps/strategy/fin_sql/fin_point_views.sql）
POINT_REBUILD_CMD = r'E:\A-data\.venv\Scripts\python.exe E:\A-data\scripts\v2\落地\财务时点事件落地.py'


# ---- 指数日线库（ducklake_idx，2026-09-29 由 index.duckdb 迁入）----
# 元数据单一来源 = v2 共享层 lakedb（scripts\v2\lakedb.py，只读引用不改它）：
# 路径写两处必然有一处漏改；顺带继承它的 ADATA_DB_MODE=legacy 回落开关（🔴 旧库 2026-09-29 已删，通道停用）。
def _lakedb():
    """取 v2 共享层 lakedb（该目录不在包路径内，按需入 sys.path；import 有模块缓存）。"""
    import sys
    # 🔴 2026-10-23：`v2` 也从字面量改成按 `ADATA_ROOT` 推导（容器里代码根是 /opt/adata）
    v2 = str(Path(os.environ.get("ADATA_ROOT") or r"E:\A-data") / "scripts" / "v2")
    if v2 not in sys.path:
        sys.path.insert(0, v2)
    import lakedb
    return lakedb


_IDX = _lakedb().LAKES["idx"]
IDX_CATALOG = str(_IDX.catalog).replace("\\", "/")
IDX_DATA = str(_IDX.data).replace("\\", "/")
IDX_LEGACY = str(_IDX.legacy).replace("\\", "/")   # 旧 E:\A-data\index.duckdb —— 2026-09-29 已删，legacy 回落停用

# ---- 财务库（ducklake_fin，2026-09-29 由 financial.duckdb 迁入）----
_FIN = _lakedb().LAKES["fin"]
FIN_CATALOG = str(_FIN.catalog).replace("\\", "/")
FIN_DATA = str(_FIN.data).replace("\\", "/")
FIN_DB = _FIN.legacy        # 旧 E:\A-data\financial.duckdb —— 2026-09-29 已删，legacy 回落停用

# ---- 指标库（ducklake_ind，2026-09-29 由 indicators.duckdb 迁入；旧单体库 2026-09-29 已删）----
# 旧口径：消费侧连 ⑨b 手工刷新的只读镜像 mirror\indicators.duckdb（旧单体库 indicators.duckdb 2026-09-29 已删，通道停用）—— 那是"单体库写时独占、
# 常驻读者会挡住 build-ind"的绕行方案；DuckLake 原生 MVCC 读写并发，镜像失去存在理由，
# 消费侧默认改挂权威 lake（镜像目录退役；旧单体库 indicators.duckdb 2026-09-29 已删，legacy 回落停用）。
_IND = _lakedb().LAKES["ind"]
IND_LAKE_DIR = str(_IND.catalog.parent).replace("\\", "/")   # E:/A-data/ducklake_ind
IND_CATALOG = str(_IND.catalog).replace("\\", "/")
IND_DATA = str(_IND.data).replace("\\", "/")
IND_LEGACY = str(_IND.legacy).replace("\\", "/")   # E:/A-data/indicators.duckdb（2026-09-29 已删，legacy 回落停用）
# 消费侧覆盖开关：以 .duckdb 结尾 → 旧单体库（回滚/对拍）；否则视为 DuckLake 目录；未设 → 权威 lake
IND_DB_ENV = "STRATEGY_IND_DB"


def _lake_opts(data: str, read_only: bool = True) -> str:
    """DuckLake ATTACH 选项串（**带可移植开关**）。

    🔴 为什么需要（2026-10-23 容器化实测）：DuckLake 的 catalog **硬绑建库时的绝对数据路径**，
    把 lake 目录搬到另一个挂载点（实盘容器 `/data/lakes`）时 ATTACH 直接失败：
      `DATA_PATH "/data/lakes/ducklake/data/" does not match existing data path in the
       catalog "E:/A-data/.../ducklake/data/"`。
    官方逃生口 = `OVERRIDE_DATA_PATH true`（实测有效）。**默认不加**（本机行为逐位不变），
    只在显式设 `ADATA_LAKE_OVERRIDE_DATA_PATH=1` 时加 —— 那是"我知道这个 lake 被搬过"的声明。
    """
    o = f"DATA_PATH '{data}'"
    if read_only:
        o += ", READ_ONLY"
    if os.environ.get("ADATA_LAKE_OVERRIDE_DATA_PATH", "").strip().lower() in (
            "1", "true", "yes", "on"):
        o += ", OVERRIDE_DATA_PATH true"
    return o


def attach_biz(con) -> None:
    """业务层 DuckLake 只读挂载（AS biz；表名需带 biz. 前缀）。"""
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute(f"ATTACH 'ducklake:sqlite:{LAKE_CATALOG}' AS biz ({_lake_opts(LAKE_DATA)})")


def attach_fin(con) -> None:
    """财务库只读挂载（AS fin2）。DuckLake：MVCC 并发读写，无"写时独占"（2026-09-29 迁移）。"""
    _lakedb().lake_attach(con, "fin", alias="fin2", ro=True)


def attach_idx(con, alias: str = "idx") -> str:
    """指数日线库（ducklake_idx）只读挂载（AS idx；查询用 idx.idx_day 前缀）。

    2026-09-29 由单体 index.duckdb 迁入 DuckLake；ADATA_DB_MODE=legacy（🔴 已停用：旧库 2026-09-29 已删）时由 lakedb
    自动回落旧 index.duckdb（🔴 旧库 2026-09-29 已删，通道停用）。已挂则跳过（幂等）。
    """
    return _lakedb().lake_attach(con, "idx", alias=alias, ro=True)


def index_attach_sql(alias: str = "idx", catalog: str | None = None,
                     data: str | None = None) -> str:
    """指数日线库只读挂载 SQL 串（自带 LOAD ducklake/sqlite，可拼进多语句 SQL 串）。

    默认挂权威库 lakedb.LAKES["idx"]；显式给 catalog（+可选 data）时挂指定 lake
    —— 对拍/临时 lake 用（data 省略则取 catalog 同级的 data\）。
    ADATA_DB_MODE=legacy 且未显式指定 catalog → 回落旧 index.duckdb（🔴 旧库 2026-09-29 已删，通道停用）。
    """
    if catalog is not None:
        cat = os.fspath(catalog).replace("\\", "/")
        dat = os.fspath(data).replace("\\", "/") if data else \
            os.path.dirname(cat).replace("\\", "/") + "/data"
    elif _lakedb().db_mode() == "legacy":
        return (f"LOAD ducklake;\nLOAD sqlite;\n"
                f"ATTACH '{IDX_LEGACY}' AS {alias} (READ_ONLY);")
    else:
        cat, dat = IDX_CATALOG, IDX_DATA
    return (f"LOAD ducklake;\nLOAD sqlite;\n"
            f"ATTACH 'ducklake:sqlite:{cat}' AS {alias} ({_lake_opts(dat)});")


def _q(s: str) -> str:
    """SQL 单引号字面量转义（路径拼 SQL 用）。"""
    return "'" + str(s).replace("'", "''") + "'"


def ind_spec() -> tuple[str, str, str | None]:
    """指标库形态**运行时**解析 → (mode, target, data)；mode ∈ {"lake", "legacy"}。

    - `STRATEGY_IND_DB` 未设 → 权威 lake `ducklake_ind`（`ADATA_DB_MODE=legacy` 通道已停用：旧单体库 2026-09-29 已删）；
    - 以 `.duckdb` 结尾 → 单体库文件（旧形态，只读挂载；🔴 该回滚/对拍通道已停用——旧单体库 2026-09-29 已删（如 indicators.duckdb））；
    - 其它 → 视为 DuckLake 目录（目录内须有 `catalog.db` + `data\\`）。

    每次调用读环境变量（不缓存），环境变量在进程内后设也生效。
    """
    env = (os.environ.get(IND_DB_ENV) or "").strip()
    if env:
        if env.lower().endswith(".duckdb"):
            return "legacy", os.fspath(env).replace("\\", "/"), None
        p = os.fspath(env).replace("\\", "/").rstrip("/")
        return "lake", f"{p}/catalog.db", f"{p}/data"
    if _lakedb().db_mode() == "legacy":
        return "legacy", IND_LEGACY, None
    return "lake", IND_CATALOG, IND_DATA


def _attached(con, alias: str) -> bool:
    """别名是否已挂（幂等判据）。"""
    return bool(con.execute(
        "SELECT count(*) FROM duckdb_databases() WHERE database_name = ?",
        [alias]).fetchone()[0])


def attach_ind(con, alias: str = "ind", use: bool = False) -> str:
    """指标库只读挂载（AS ind；下游 SQL 用 `ind.ind_day` 前缀）—— 2026-09-29 起默认 DuckLake。

    形态见 ind_spec()；已挂则跳过（幂等）。DuckLake 原生 MVCC：读者与 build-ind 写入方并发
    互不阻塞（旧单体库/镜像的"写时独占"包袱随迁移解除），故不必再抄一份只读镜像。
    use=True 时 `USE <alias>`，表名可不带前缀（策略侧统一用前缀，保持 False）。
    """
    mode, target, data = ind_spec()
    if not _attached(con, alias):
        if mode == "legacy":
            if not os.path.exists(target):
                raise BadArgs(f"指标库单体文件不存在：{target}（{IND_DB_ENV} 指向的 .duckdb）")
            con.execute(f"ATTACH {_q(target)} AS {alias} (READ_ONLY)")
        else:
            if not os.path.exists(target):
                raise BadArgs(
                    f"指标库 DuckLake catalog 不存在：{target}"
                    f"（{IND_DB_ENV} 若指目录，目录内须有 catalog.db + data\\；"
                    f"回滚可设 {IND_DB_ENV}={IND_LEGACY} 走旧单体库）")
            con.execute("LOAD ducklake")
            con.execute("LOAD sqlite")
            con.execute(f"ATTACH 'ducklake:sqlite:{target}' AS {alias} "
                        f"({_lake_opts(data or '')})")
    if use:
        con.execute(f"USE {alias}")
    return alias


def attach_crypto(con, alias: str = "crypto", use: bool = False) -> str:
    """加密库只读挂载（AS crypto；下游 SQL 用 `crypto.kline` 前缀）。

    2026-10-02 新增（加密域接入策略层）。与 biz/ind 同一套 lake 挂载模板，只是 key 换 `crypto`
    —— 注册表在 `scripts\\v2\\lakedb.py`，**不在这里另写路径**（避免两处口径分裂）。

    ⚠️ **加密与 A 股是两个域**：本函数只负责把库挂上，**不做任何口径转换**。
    时间一律 UTC naive（与 A 股 Asia/Shanghai 交易日正交）；加密无复权概念（见
    `sources.materialize_bars_crypto` 的恒等双视图说明）。
    """
    if not _attached(con, alias):
        _lakedb().lake_attach(con, "crypto", alias=alias, ro=True)
    if use:
        con.execute(f"USE {alias}")
    return alias


# ---- 期货库（ducklake_fut，2026-10-13 新增）----


def attach_fut(con, alias: str = "fut", use: bool = False) -> str:
    """期货库只读挂载（AS fut；下游 SQL 用 `fut.fut_kline` 前缀）。

    2026-10-13 新增（期货域接入策略层）。与 crypto/ind 同一套 lake 挂载模板，只是 key 换 `fut`
    —— 注册表在 `scripts\\v2\\lakedb.py`，**不在这里另写路径**（避免两处口径分裂）。

    ⚠️ **期货与 A 股/加密是三个域**：本函数只负责把库挂上，**不做任何口径转换**。
    `ts` 是 Asia/Shanghai naive 且**标签是分钟结束时刻**；**夜盘归下一交易日** ——
    消费方一律按 `trading_day` 列聚合（见 `sources.materialize_bars_fut`）。
    """
    if not _attached(con, alias):
        _lakedb().lake_attach(con, "fut", alias=alias, ro=True)
    if use:
        con.execute(f"USE {alias}")
    return alias


# ---- 回测冻结 K 线库（ducklake_bt，**已于 2026-09-29 退役删除**）----
# 2026-10-01 全项目 review 清理：`attach_bt`/`bt_spec` 两个函数**已不存在**，原注释仍描述
# 「dict 之外的调用方用 bt_spec()/attach_bt()」= 悬空引用。冻结库退役后 `bars="kline"` /
# `bars_intraday="kline:*"` 一律 fail fast（bad_args，文案指向 `bars="lake"`），
# 故本段只保留注册表常量（供退役检测与错误文案引用），不再有挂载入口。
_BT = _lakedb().LAKES["bt"]
BT_CATALOG = str(_BT.catalog).replace("\\", "/")
BT_DATA = str(_BT.data).replace("\\", "/")
BT_DB_ENV = "STRATEGY_KLINE_DB"


def fin_point_alias_sql() -> str:
    """事件表 → 会话级视图别名（口径 SQL 无须感知物理形态）。"""
    return (
        "CREATE OR REPLACE TEMP VIEW fin_ttm_ev AS SELECT * FROM fin2.fin_ttm_ev;\n"
        "CREATE OR REPLACE TEMP VIEW fin_share_ev AS SELECT * FROM fin2.fin_share_ev;")


def build_ind_env(con, *, bars_path: str | None = None, with_fin: bool = True) -> None:
    r"""**会话级衍生列环境装配（唯一实现）**：bars 视图 → 财务库 → 指标库 → 财务 PIT 事件视图。

    谁在用（2026-10-07 抽出，此前**两处各写一遍**）：
      · `ctx.py::_open_con`（直连视图路径：随后执行策略 CONFIG 的 fin_sql 建视图 `ind`）；
      · `sources.materialize_ind_lake`（快照物化路径：同环境下把 `ind` COPY 成 parquet）。

    🔴 为什么必须共用：两处装配一旦漂移，**症状是「表不存在」而不是口径错**，很难联想。
    2026-10-07 实测：`materialize_ind_lake` 初版只挂了指标库 ⇒ 财务类 fin_sql
    （`pe_gap_ind.sql` 引用 `fin_ttm_ev`）在 manage 路径直接 `CatalogException:
    Table with name fin_ttm_ev does not exist`；当时现役 manage 策略都用 bars+indlake 型
    fin_sql，所以是**潜伏缺口**（今天不炸、明天接财务列就炸）。

    `bars_path=None` 表示调用侧已自行准备 `bars`（如 ctx 的 DataFrame 模式 / 已建视图）。
    """
    if bars_path is not None:
        con.execute(f"CREATE OR REPLACE VIEW bars AS SELECT * FROM read_parquet({_q(str(bars_path))})")
    if with_fin:
        attach_fin(con)
    # 指标库由框架挂载（别名 indlake）——fin_sql 写 indlake.ind_day 即可，不必硬编码 lake 路径
    attach_ind(con, alias="indlake")
    # 指数日线库（别名 idx，2026-10-10 加）——策略要读指数（市场闸门/基准）时写 idx.idx_day 即可。
    # 为什么放进统一环境：此前 fin_sql 想用指数只能自己 ATTACH（要 LOAD ducklake+sqlite，
    # 硬编码 lake 路径），ETF 轮动的"沪深300 MA30 闸门"就会卡在这里。
    attach_idx(con, alias="idx")
    if with_fin:
        check_point_freshness(con)          # 水位过期即 bad_args（不静默用旧财务数据）
        con.execute(fin_point_alias_sql())  # fin_ttm_ev / fin_share_ev 会话级视图


def check_point_freshness(con) -> dict:
    """事件表新鲜度：水位（建表时 tsh_* 最大公告日）< 现值 → 过期报错。

    返回 {"watermark": str, "src_max": str}（新鲜时）。"""
    if not con.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_catalog = 'fin2' AND table_name = 'fin_ttm_ev'").fetchone()[0]:
        raise BadArgs("financial.duckdb 缺事件表 fin_ttm_ev（口径物化未建）——"
                      f"请先重建：{POINT_REBUILD_CMD}")
    watermark, src_max_i, src_max_b = con.execute(
        "SELECT m.watermark, "
        "  (SELECT max(f_ann_date) FROM fin2.tsh_income), "
        "  (SELECT max(f_ann_date) FROM fin2.tsh_balancesheet) "
        "FROM fin2.fin_point_meta m").fetchone()
    src_max = max(x for x in (src_max_i, src_max_b) if x)
    if watermark is None or src_max > watermark:
        raise BadArgs(
            f"财务时点事件表过期：水位 {watermark} < tsh_* 最新公告 {src_max}"
            f" —— 财务日更后须重建：{POINT_REBUILD_CMD}")
    return {"watermark": watermark, "src_max": src_max}
