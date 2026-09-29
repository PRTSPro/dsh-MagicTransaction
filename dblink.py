# -*- coding: utf-8 -*-
r"""数据库挂载正本 —— 直连消费模式的统一连接层（2026-09-28 直连改造）。

背景：快照机制退役（用户定：数据库已完工，下游直连才是正路），bars/ind 的数据来源
从"先导 parquet 快照"改为"现场 ATTACH 大库"。本模块集中管理挂载与口径事件表：

- attach_biz(con)   业务层 DuckLake（只读，四步模板见 AGENTS.md 硬约束 1）
- attach_fin(con)   财务库 ducklake_fin（只读；2026-09-29 由 financial.duckdb 迁入，MVCC 无写时独占）
- attach_idx(con)   指数日线库 ducklake_idx（只读；2026-09-29 由 index.duckdb 迁入）
- index_attach_sql()  同上，但返回可拼进多语句 SQL 串的 ATTACH 语句（study 等批量 SQL 用）
- attach_ind(con)   指标库 ducklake_ind（只读；2026-09-29 由 indicators.duckdb 迁入，
  旧只读镜像 mirror\indicators.duckdb 随之退役）；形态解析见 ind_spec()
- attach_bt(con)    回测冻结 K 线库 ducklake_bt（只读，别名 kline；2026-09-29 由
  backtest_kline.duckdb 迁入，旧库保留作回滚）；形态解析见 bt_spec()
- fin_point_alias_sql()  会话级别名视图：fin_ttm_ev / fin_share_ev ← fin2 事件表
- check_point_freshness(con)  事件表水位 vs tsh_* 最新公告日 —— 过期即 fail loudly
  （事件表由 scripts\v2\落地\财务时点事件落地.py 从口径正本重放物化，
   财务日更后必须重跑；消费侧不做静默重建，宁可报错不可悄悄用旧口径）

口径正本：apps/strategy/fin_sql/fin_point_views.sql（视图形态，事件溯源 PIT）；
物化形态：ducklake_fin 的 fin_ttm_ev / fin_share_ev / fin_point_meta。
"""
from __future__ import annotations

import os

from .errors import BadArgs

LAKE_CATALOG = r"F:/A-data/ducklake/catalog.db"
LAKE_DATA = r"F:/A-data/ducklake/data"
# 物化事件表的重建正本（口径 SQL 在 apps/strategy/fin_sql/fin_point_views.sql）
POINT_REBUILD_CMD = r'F:\A-data\.venv\Scripts\python.exe F:\A-data\scripts\v2\落地\财务时点事件落地.py'


# ---- 指数日线库（ducklake_idx，2026-09-29 由 index.duckdb 迁入）----
# 元数据单一来源 = v2 共享层 lakedb（scripts\v2\lakedb.py，只读引用不改它）：
# 路径写两处必然有一处漏改；顺带继承它的 ADATA_DB_MODE=legacy 回落开关（回滚一行）。
def _lakedb():
    """取 v2 共享层 lakedb（该目录不在包路径内，按需入 sys.path；import 有模块缓存）。"""
    import sys
    v2 = r"F:\A-data\scripts\v2"
    if v2 not in sys.path:
        sys.path.insert(0, v2)
    import lakedb
    return lakedb


_IDX = _lakedb().LAKES["idx"]
IDX_CATALOG = str(_IDX.catalog).replace("\\", "/")
IDX_DATA = str(_IDX.data).replace("\\", "/")
IDX_LEGACY = str(_IDX.legacy).replace("\\", "/")   # 旧 F:\A-data\index.duckdb —— 保留作回滚，勿删

# ---- 财务库（ducklake_fin，2026-09-29 由 financial.duckdb 迁入）----
_FIN = _lakedb().LAKES["fin"]
FIN_CATALOG = str(_FIN.catalog).replace("\\", "/")
FIN_DATA = str(_FIN.data).replace("\\", "/")
FIN_DB = _FIN.legacy        # 旧 F:\A-data\financial.duckdb —— 保留作回滚，勿删

# ---- 指标库（ducklake_ind，2026-09-29 由 indicators.duckdb 迁入）----
# 旧口径：消费侧连 ⑨b 手工刷新的只读镜像 mirror\indicators.duckdb —— 那是"单体库写时独占、
# 常驻读者会挡住 build-ind"的绕行方案；DuckLake 原生 MVCC 读写并发，镜像失去存在理由，
# 消费侧默认改挂权威 lake（镜像目录退役；旧单体库 indicators.duckdb 保留作回滚，勿删）。
_IND = _lakedb().LAKES["ind"]
IND_LAKE_DIR = str(_IND.catalog.parent).replace("\\", "/")   # F:/A-data/ducklake_ind
IND_CATALOG = str(_IND.catalog).replace("\\", "/")
IND_DATA = str(_IND.data).replace("\\", "/")
IND_LEGACY = str(_IND.legacy).replace("\\", "/")   # F:/A-data/indicators.duckdb
# 消费侧覆盖开关：以 .duckdb 结尾 → 旧单体库（回滚/对拍）；否则视为 DuckLake 目录；未设 → 权威 lake
IND_DB_ENV = "STRATEGY_IND_DB"


def attach_biz(con) -> None:
    """业务层 DuckLake 只读挂载（AS biz；表名需带 biz. 前缀）。"""
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute(
        f"ATTACH 'ducklake:sqlite:{LAKE_CATALOG}' AS biz "
        f"(DATA_PATH '{LAKE_DATA}', READ_ONLY)")


def attach_fin(con) -> None:
    """财务库只读挂载（AS fin2）。DuckLake：MVCC 并发读写，无"写时独占"（2026-09-29 迁移）。"""
    _lakedb().lake_attach(con, "fin", alias="fin2", ro=True)


def attach_idx(con, alias: str = "idx") -> str:
    """指数日线库（ducklake_idx）只读挂载（AS idx；查询用 idx.idx_day 前缀）。

    2026-09-29 由单体 index.duckdb 迁入 DuckLake；ADATA_DB_MODE=legacy 时由 lakedb
    自动回落旧 index.duckdb（回滚一行；旧库保留勿删）。已挂则跳过（幂等）。
    """
    return _lakedb().lake_attach(con, "idx", alias=alias, ro=True)


def index_attach_sql(alias: str = "idx", catalog: str | None = None,
                     data: str | None = None) -> str:
    """指数日线库只读挂载 SQL 串（自带 LOAD ducklake/sqlite，可拼进多语句 SQL 串）。

    默认挂权威库 lakedb.LAKES["idx"]；显式给 catalog（+可选 data）时挂指定 lake
    —— 对拍/临时 lake 用（data 省略则取 catalog 同级的 data\）。
    ADATA_DB_MODE=legacy 且未显式指定 catalog → 回落旧 index.duckdb（回滚一行）。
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
            f"ATTACH 'ducklake:sqlite:{cat}' AS {alias} "
            f"(DATA_PATH '{dat}', READ_ONLY);")


def _q(s: str) -> str:
    """SQL 单引号字面量转义（路径拼 SQL 用）。"""
    return "'" + str(s).replace("'", "''") + "'"


def ind_spec() -> tuple[str, str, str | None]:
    """指标库形态**运行时**解析 → (mode, target, data)；mode ∈ {"lake", "legacy"}。

    - `STRATEGY_IND_DB` 未设 → 权威 lake `ducklake_ind`（`ADATA_DB_MODE=legacy` 时回落旧单体库）；
    - 以 `.duckdb` 结尾 → 单体库文件（旧形态，只读挂载；回滚/对拍用，如 indicators.duckdb）；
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
                        f"(DATA_PATH {_q(data)}, READ_ONLY)")
    if use:
        con.execute(f"USE {alias}")
    return alias


# ---- 回测冻结 K 线库（ducklake_bt，2026-09-29 由 backtest_kline.duckdb 迁入）----
# 冻结库独立静态、不参与日更（只读消费，无写入方与之竞争）；迁移后消费侧默认挂权威 lake，
# 旧单体库 backtest_kline.duckdb 保留作回滚/对拍（勿删）。形态解析与挂载对称 ind：
#   dict 之外的调用方（sources.py）用 bt_spec()/attach_bt()，别名固定 kline —— 下游 SQL
#   写的是 `kline.day_qfq` / `kline.<表>`，别名不能变。
_BT = _lakedb().LAKES["bt"]
BT_LAKE_DIR = str(_BT.catalog.parent).replace("\\", "/")   # F:/A-data/ducklake_bt
BT_CATALOG = str(_BT.catalog).replace("\\", "/")
BT_DATA = str(_BT.data).replace("\\", "/")
BT_LEGACY = str(_BT.legacy).replace("\\", "/")   # F:/A-data/backtest_kline.duckdb
# 消费侧覆盖开关：以 .duckdb 结尾 → 旧单体库（回滚/对拍）；否则视为 DuckLake 目录；未设 → 权威 lake
BT_DB_ENV = "STRATEGY_KLINE_DB"


def bt_spec(raw: str | None = None) -> tuple[str, str, str | None]:
    """回测冻结 K 线库形态**运行时**解析 → (mode, target, data)；mode ∈ {"lake", "legacy"}。

    - `raw`（策略侧 `bars="kline:<路径>"` 的路径部分）非空 → 按它解析；
    - `raw` 为空/None → 读 `STRATEGY_KLINE_DB`：未设 → 权威 lake `ducklake_bt`
      （`ADATA_DB_MODE=legacy` 时回落旧单体库）；
    - 以 `.duckdb` 结尾 → 单体库文件（旧形态，只读挂载；回滚/对拍用，如 backtest_kline.duckdb）；
    - 其它 → 视为 DuckLake 目录（目录内须有 `catalog.db` + `data\\`）。

    环境变量每次调用读（不缓存），进程内后设也生效。
    """
    env = os.environ.get(BT_DB_ENV) if raw is None else raw
    env = (env or "").strip()
    if env:
        if env.lower().endswith(".duckdb"):
            return "legacy", os.fspath(env).replace("\\", "/"), None
        p = os.fspath(env).replace("\\", "/").rstrip("/")
        return "lake", f"{p}/catalog.db", f"{p}/data"
    if _lakedb().db_mode() == "legacy":
        return "legacy", BT_LEGACY, None
    return "lake", BT_CATALOG, BT_DATA


def attach_bt(con, alias: str = "kline", use: bool = False,
              spec: tuple[str, str, str | None] | None = None) -> str:
    """回测冻结 K 线库只读挂载（AS kline；下游 SQL 用 `kline.day_qfq` / `kline.<表>` 前缀）。

    2026-09-29 起默认 DuckLake `ducklake_bt`（迁移前后同为前复权冻结数据，口径不变）；
    形态见 bt_spec()（`STRATEGY_KLINE_DB=<旧 .duckdb>` 一行回滚）。已挂则跳过（幂等）。
    spec 传已解析的三元组时优先于环境变量（策略侧显式 `kline:<路径>` 用）。
    """
    mode, target, data = spec if spec is not None else bt_spec()
    if not _attached(con, alias):
        if mode == "legacy":
            if not os.path.exists(target):
                raise BadArgs(f"冻结 K 线库单体文件不存在：{target}（{BT_DB_ENV} 指向的 .duckdb）")
            con.execute(f"ATTACH {_q(target)} AS {alias} (READ_ONLY)")
        else:
            if not os.path.exists(target):
                raise BadArgs(
                    f"冻结 K 线库 DuckLake catalog 不存在：{target}"
                    f"（{BT_DB_ENV} 若指目录，目录内须有 catalog.db + data\\；"
                    f"回滚可设 {BT_DB_ENV}={BT_LEGACY} 走旧单体库）")
            con.execute("LOAD ducklake")
            con.execute("LOAD sqlite")
            con.execute(f"ATTACH 'ducklake:sqlite:{target}' AS {alias} "
                        f"(DATA_PATH {_q(data)}, READ_ONLY)")
    if use:
        con.execute(f"USE {alias}")
    return alias


def fin_point_alias_sql() -> str:
    """事件表 → 会话级视图别名（口径 SQL 无须感知物理形态）。"""
    return (
        "CREATE OR REPLACE TEMP VIEW fin_ttm_ev AS SELECT * FROM fin2.fin_ttm_ev;\n"
        "CREATE OR REPLACE TEMP VIEW fin_share_ev AS SELECT * FROM fin2.fin_share_ev;")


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
