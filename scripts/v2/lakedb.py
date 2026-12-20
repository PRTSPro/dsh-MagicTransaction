# -*- coding: utf-8 -*-
r"""v2 共享层 —— 路径常量 + DuckLake 挂载正本（2026-09-29 数据库 DuckLake 化）。

分 catalog 形态：每类库独立 catalog + data 目录。

    key    库                catalog/data 目录                  形态              备份
    biz    业务层            E:\A-data\ducklake\                DuckLake(9-28起)   ✓
    fin    financial         E:\A-data\ducklake_fin\            DuckLake(新)       ✓ 不可重建
    idx    index 指数日线     E:\A-data\ducklake_idx\            DuckLake(新)       ✓ 权威
    pools  股票池            E:\A-data\ducklake_pools\          DuckLake(新)       ✓ 权威
    ind    indicators        E:\A-data\ducklake_ind\            DuckLake(新)       ✗ 可重建
    crypto 加密货币          E:\A-data\ducklake_crypto_v2\    DuckLake(10-02新)  ✓ 可重建
    ann    公告域            E:\A-data\ducklake_ann\            DuckLake(10-05新)  ✓ 权威
    rep    研报域            E:\A-data\ducklake_rep\            DuckLake(10-12新)  ✓ 权威
    fut    期货域            E:\A-data\ducklake_fut\            DuckLake(10-13新)  ✓ 可重建
    bt     backtest_kline    E:\A-data\ducklake_bt\             DuckLake(新)       ✗ 可重建

挂载模板（AGENTS.md 硬约束 1，Python/Rust 同构）：
    内存库 → LOAD ducklake → LOAD sqlite → ATTACH 'ducklake:sqlite:<catalog>'
    (DATA_PATH '<data>'[, READ_ONLY]) → USE <别名>
写方去 READ_ONLY 并 USE（无前缀 DDL 落该库）；读方加 READ_ONLY，用 <别名>.<表> 前缀。

**DuckLake 硬限制（2026-09-29 实测，迁移必须遵守）**：
  ① 不支持 PRIMARY KEY / UNIQUE / CHECK；② 不支持 SEQUENCE / nextval
  → 唯一性与取值约束一律上移到应用层（NOT EXISTS 预检；序号用 MAX+1），
    参照 quality_events 去重改应用层的既有先例。ENUM 类型不支持（五库实测无 ENUM 列）。

形态开关：环境变量 ADATA_DB_MODE=lake（默认）| legacy。**五个旧单体库已于 2026-09-29
迁移验收完成后删除**（仓库只保留最前沿状态，冗余与历史形态交给 G 盘快照承担）；
`LAKES[*].legacy` 保留为历史路径记录，legacy 模式仅在"从快照恢复出旧库"时才可用。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------- 契约冻结（2026-10-04）
# 挂载层是「契约三样」之一（Q3/Q11）—— 它必须在库形态 / 路径 / 语言变动中保持稳定。
# 改本常量 = 宣告契约变更：须同步 ① scripts\v2\质检\契约兼容性.py::EXPECT_VERSION
# ② .agents\docs\契约冻结清单.md —— 三处同改，git diff 会把这次\「故意的破坏」标出来。
CONTRACT_VERSION = "1.0"

#: 仓根（代码 / 文档 / 正文存档）。**2026-10-23 起可配**：`ADATA_ROOT` 优先，缺省仍是 E 盘字面量
#: ⇒ 本机行为逐位不变；实盘容器里设 `ADATA_ROOT=/opt/adata` 即可（与 `路径.py` 同一套变量名，
#: 消灭"两处各写一份根"的漂移）。
ROOT = Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")

#: **lake 根**（在役 9 个 `ducklake*` 的父目录）。缺省 = `ROOT`（本机就是这样）。
#: 单独一个变量的理由（2026-10-23 实盘容器化）：容器里**代码**与**数据**分属不同卷 ——
#: 代码在镜像 `/opt/adata`（只读），最小数据集在 `/data/lakes`（持久卷）⇒ 一个 `ADATA_ROOT`
#: 表达不了两件事。**只影响路径解析，不改 `LAKES` 键集、不改 `lake_attach()` 签名** ⇒
#: `CONTRACT_VERSION` 不动（判据 = `质检\契约兼容性.py` 的 B 段仍校验 1.0）。
LAKE_ROOT = Path(os.environ.get("ADATA_LAKE_ROOT") or ROOT)


@dataclass(frozen=True)
class Lake:
    key: str
    catalog: Path            # 新 lake 的 SQLite catalog
    data: Path               # 新 lake 的 parquet 数据目录
    alias: str               # 默认别名
    legacy: Path | None      # 迁移前单体库（回滚 / 对拍）
    # 2026-10-01（全项目 review 清理）：原 `rebuildable: bool`（注释「可重建 → 不进快照备份」）
    # 是**死字段** —— 全仓零消费方，且语义已过时（在役 6 个 lake 全部纳入 light 快照档，
    # 含曾标 True 的 `ind`；`bt` 已于 2026-09-29 退役删除、注册项暂留）。留着会误导
    # 「ind 不进备份」——已删除。备份纳入范围以后端正本 `md_tools backup` 的 `LAKE_DIRS` 为准。


LAKES: dict[str, Lake] = {
    "biz": Lake("biz", LAKE_ROOT / "ducklake" / "catalog.db", LAKE_ROOT / "ducklake" / "data",
                "biz", None),
    "fin": Lake("fin", LAKE_ROOT / "ducklake_fin" / "catalog.db", LAKE_ROOT / "ducklake_fin" / "data",
                "fin", ROOT / "financial.duckdb"),
    "idx": Lake("idx", LAKE_ROOT / "ducklake_idx" / "catalog.db", LAKE_ROOT / "ducklake_idx" / "data",
                "idx", ROOT / "index.duckdb"),
    "pools": Lake("pools", LAKE_ROOT / "ducklake_pools" / "catalog.db", LAKE_ROOT / "ducklake_pools" / "data",
                  "pool", ROOT / "pools.duckdb"),
    "ind": Lake("ind", LAKE_ROOT / "ducklake_ind" / "catalog.db", LAKE_ROOT / "ducklake_ind" / "data",
                "ind", ROOT / "indicators.duckdb"),
    # crypto：加密货币（2026-10-02 新增，第 7 个库；独立成域，不与 A 股混合）。
    # 无 legacy 单体库 —— 它自建立起就是 lake 形态，没有"迁移前"这一说。
    # 时间口径一律 **UTC naive**（交易所原生毫秒时间戳），与 A 股的 Asia/Shanghai 交易日正交：
    # 加密 7×24 无交易日历概念，`date` 一律取 UTC 日。
    #
    # 🔴 **2026-10-28 P4 切换：指向 v2**（`ducklake_crypto_v2`，按月分区 + 按天批量事务）。
    # 旧库 `ducklake_crypto` 已改名 `ducklake_crypto_old_20261028`（**只读保留**到验收后 1 个月，
    # 不删 / 不 compact / 不 expire）；切换依据 = lead 的 A1/A2/A3/A5 独立验收全过（正案
    # `工作区\加密业务层重建_20261028\方案_20261028.md` §5 P4）。
    # ⚠️ 键名仍是 `crypto`（**键集不动** ⇒ `CONTRACT_VERSION` 不必改；契约只冻"有哪些域"，不冻目录名）。
    "crypto": Lake("crypto", LAKE_ROOT / "ducklake_crypto_v2" / "catalog.db",
                   LAKE_ROOT / "ducklake_crypto_v2" / "data", "crypto", None),
    # ann：公告域（2026-10-05 新增，第 7 个在役库；独立成域，与 A 股行情/财务分析库解耦）。
    # 全量公告元数据（巨潮免 token 接口，实测 2,238 条/日平日 ~ 6,537 条/日高峰）+
    # 正文 markdown 存档索引（文件在 E:\A-data\ann_md\，**这是持久层**；
    # ann_pdf\ 仍是按季清理的临时中间物）。
    # 与 fin 库的分工：fin.ann_forecast/ann_express/ann_disclosure 是**本库 ann_master 的规则投影**
    # （下游消费端契约不变），事实源唯一化到本库。
    "ann": Lake("ann", LAKE_ROOT / "ducklake_ann" / "catalog.db", LAKE_ROOT / "ducklake_ann" / "data",
                "ann", None),
    # rep：研报域（2026-10-12 新增，第 8 个在役库；独立成域，与行情/财务/公告解耦）。
    # 三张基表 = rep_master（东财研报中心全市场按日枚举，唯一键 rep_id=infoCode）/
    # rep_import_log（逐日账本：源声明 hits vs 实存）/ rep_md_index（正文 markdown 索引）；
    # 四张派生表（rep_daily_stats/rep_stock_daily/rep_org_daily/rep_eps_revision）由
    # scripts\v2\落地\研报汇总.py 重建。正文 markdown 持久层在 E:\A-data\rep_md\。
    "rep": Lake("rep", LAKE_ROOT / "ducklake_rep" / "catalog.db", LAKE_ROOT / "ducklake_rep" / "data",
                "rep", None),
    # fut：期货域（2026-10-13 新增，第 9 个在役库；**独立成域**，不与 A 股/加密混合）。
    # 覆盖 5 家交易所的商品/金融期货（SHFE/DCE/CZCE/INE/CFFEX），只落"1 万元本金可做"的品种。
    # 表：fut_kline（分钟/日 K）× fut_contract（合约级）× fut_variety（品种级参数：
    # 乘数/tick/保证金/手续费/夜盘收盘）× fut_main（主力映射，派生）× fut_import_log（账本）。
    # ⚠️ **时间口径**：`ts` 一律 **Asia/Shanghai naive**（与 A 股同时区、与加密 UTC 不同）；
    #    `trading_day` 显式落列 —— **夜盘（21:00 起）归属下一交易日**，跨零点后的
    #    00:00~02:30 bar 与前一晚 21:00 的 bar 同属一个 trading_day。日历用 A 股交易日历
    #    （节假日一致），但**日盘/夜盘边界不能套 A 股的 09:30~15:00 语义**。
    "fut": Lake("fut", LAKE_ROOT / "ducklake_fut" / "catalog.db", LAKE_ROOT / "ducklake_fut" / "data",
                "fut", None),
    # tradfi：币安 TradFi 永续（美股/港股/商品/外汇；2026-12-05 新增，第 10 个在役库）。
    # 独立成域，**不塞 crypto**（否则 C16/C4b/C20 按 symbol 集合算的参考基数会被污染）。
    # 阶段 A 只有两张数据表 + 一张账本：symbol_meta / kline_1d / import_log；
    # 与 crypto 同口径用 UTC naive 日，但底层资产是股票/商品，**不接回测引擎**。
    "tradfi": Lake("tradfi", LAKE_ROOT / "ducklake_tradfi" / "catalog.db",
                   LAKE_ROOT / "ducklake_tradfi" / "data", "tradfi", None),
    # bt：注册项暂留、目录 2026-09-29 已删（挂载即失败）；保留供退役检测与错误文案引用
    "bt": Lake("bt", LAKE_ROOT / "ducklake_bt" / "catalog.db", LAKE_ROOT / "ducklake_bt" / "data",
               "bt", ROOT / "backtest_kline.duckdb"),
}

# 数据库形态；ADATA_DB_MODE=legacy 时所有 lake_attach 回落旧单体库（回滚一行）
MODE_ENV = "ADATA_DB_MODE"


def db_mode(mode: str | None = None) -> str:
    m = (mode or os.environ.get(MODE_ENV) or "lake").strip().lower()
    if m not in ("lake", "legacy"):
        raise ValueError(f"{MODE_ENV} 只能是 lake|legacy，收到 {m!r}")
    return m


def ensure_catalog_wal(catalog: Path) -> str:
    """确保 DuckLake catalog 是 SQLite **WAL** 模式并返回最终模式。

    为什么必须（2026-09-29 实测）：delete 模式下写者提交需排他锁，读者共享锁会阻塞写者
    —— 与"MVCC 读写并发"的收益直接冲突（biz 湖 2026-09-28 即为 WAL，新迁五库默认 delete）。
    journal_mode 是持久属性，设一次即可；本函数幂等，可在建库/迁移/运维脚本里安全调用。
    """
    import sqlite3

    catalog.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(catalog))
    try:
        cur = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        if cur != "wal":
            con.execute("PRAGMA journal_mode=WAL")
            cur = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        return cur
    finally:
        con.close()


def _attached(con, alias: str) -> bool:
    try:
        return bool(con.execute(
            "SELECT count(*) FROM duckdb_databases() WHERE database_name = ?",
            [alias]).fetchone()[0])
    except Exception:
        return False


def lake_attach(con, key: str, alias: str | None = None, ro: bool = True,
                use: bool | None = None, mode: str | None = None,
                create: bool = False, *,
                catalog_override=None, data_override=None) -> str:
    """把 key 对应的库挂到 con，返回实际别名（幂等：已挂则跳过）。

    ro=True 只读挂载；写方用 ro=False（并默认 USE 之，让无前缀 DDL 落该库）。
    mode 显式指定 'lake'|'legacy' 覆盖环境变量（对拍脚本用 legacy 挂旧库）。
    create=True 才允许首次初始化 catalog（回填脚本用）；默认拒绝未迁移库，
    避免消费脚本误建空目录、留下"看似已迁移"的假象。

    🔴 **`catalog_override` / `data_override`（2026-10-18 新增）**：把挂载点指到**别处**的
    DuckLake 目录 —— 专供 **J3「业务层可从原始层+事实层重建」** 用：重建脚本需要把产物写进
    **临时目录**再与在役库逐值对拍，而不是覆盖生产库。
    **两者都可省略 ⇒ 行为与改前逐字节相同**（默认仍走 `LAKES[key]` 的路径），所以零回归。
    典型用法：`lake_attach(con, "fin", ro=False, create=True,
                            catalog_override=tmp/"catalog.db", data_override=tmp/"data")`。
    """
    lake = LAKES[key]
    cat_path = Path(catalog_override) if catalog_override is not None else lake.catalog
    dat_path = Path(data_override) if data_override is not None else lake.data
    m = db_mode(mode)
    alias = alias or lake.alias
    if use is None:
        use = not ro
    if _attached(con, alias):
        if use:
            con.execute(f"USE {alias}")
        return alias
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    if m == "legacy" and lake.legacy is not None:
        if not lake.legacy.exists():
            raise RuntimeError(
                f"{key}: 旧单体库已删除（{lake.legacy}）——2026-09-29 迁移验收后按"
                f"'仓库只留最前沿、冗余交给快照'清理；如需该形态请从快照恢复"
                f"（G:\\A-data_snapshots\\<stamp>\\repo\\），或把 ADATA_DB_MODE 设回 lake")
        target = str(lake.legacy).replace("\\", "/")
        sql = f"ATTACH '{target}' AS {alias}"
        if ro:
            sql += " (READ_ONLY)"
    else:
        if not cat_path.exists() and not create:
            raise RuntimeError(
                f"{key}: DuckLake catalog 不存在（{cat_path}）——该库尚未迁移；"
                f"回填/初始化请显式传 create=True，或设 ADATA_DB_MODE=legacy 走旧库")
        if create and not ro:
            # 首次建库先落一个 WAL 模式的空 sqlite，DuckLake 会在其上初始化 schema
            mode = ensure_catalog_wal(cat_path)
            if mode != "wal":
                raise RuntimeError(f"{key}: catalog 未能切换到 WAL（当前 {mode}）")
        cat_path.parent.mkdir(parents=True, exist_ok=True)
        cat = str(cat_path).replace("\\", "/")
        dat = str(dat_path).replace("\\", "/")
        # 🔴 catalog 里**硬绑了建库时的绝对路径**（AGENTS 陷阱 4-⑥）。把 lake 目录搬到
        #    另一个挂载点（实盘容器 `/data/lakes`、异机恢复）时，DuckLake 会拒绝：
        #      `DATA_PATH "/data/lakes/ducklake/data/" does not match existing data path
        #       in the catalog "E:/A-data/.../ducklake/data/"`
        #    官方给了逃生口 `OVERRIDE_DATA_PATH true`（实测有效：2026-10-23 容器内读出
        #    biz.day_adj 14,746,546 行）。**默认不加**（本机行为逐位不变），只在显式设
        #    `ADATA_LAKE_OVERRIDE_DATA_PATH=1` 时加 —— 那是"我知道这个 lake 被搬过"的声明。
        #    ⚠️ 它**不能**解决视图里的硬编码路径（那 12 个视图要在目标侧重建）。
        if os.environ.get("ADATA_LAKE_OVERRIDE_DATA_PATH", "").strip().lower() in (
                "1", "true", "yes", "on"):
            opts = f"DATA_PATH '{dat}'{', READ_ONLY' if ro else ''}, OVERRIDE_DATA_PATH true"
        else:
            opts = f"DATA_PATH '{dat}'{', READ_ONLY' if ro else ''}"
        sql = f"ATTACH 'ducklake:sqlite:{cat}' AS {alias} ({opts})"
    con.execute(sql)
    if use:
        con.execute(f"USE {alias}")
    return alias


def attach_legacy(con, key: str, alias: str | None = None, ro: bool = True,
                  use: bool = False) -> str:
    """显式挂"迁移前单体库"（新旧对拍用，与 ADATA_DB_MODE 无关）。"""
    return lake_attach(con, key, alias=alias, ro=ro, use=use, mode="legacy")


# 2026-11-18 DEF-20261110-31：原 `lake_root(key)` 已删（全仓 0 调用点，实测 .py 侧只剩定义；
# 7 处同形命中都在 `质检/注册表同构判据.py` 指 Rust 的 `paths::lake_root()`，不是本函数）。
# 要取某个 lake 的目录（catalog 的父目录）用现成写法：`LAKES[key].catalog.parent`
# —— 全仓 10+ 处（`财务公告流.py:43`、`指数日线腾讯.py:68`、`实盘数据面.py:85` …）都是这么写的。


# ---------------------------------------------------------------- 旧名兼容
# 2026-09-28 直连改造时业务层挂载落在这里，既有调用方（质检 t5/t9 等）保持可用。
LAKE_ATTACH = str(LAKES["biz"].catalog).replace("\\", "/")
LAKE_DATA = str(LAKES["biz"].data).replace("\\", "/")


def attach_lake(con, alias: str = "biz", read_only: bool = True):
    """业务层 lake 挂载（旧签名兼容；新代码请用 lake_attach(con, 'biz', ...)）。"""
    return lake_attach(con, "biz", alias=alias, ro=read_only)

# ---------------------------------------------------------------- 数据写方钩子

#: md_tools 二进制（写方收尾钩子要调它）。**走 `ROOT` 派生**（DEF-20261026-38）：
#: 原来写死 `E:\A-data\...`，容器里 `ADATA_ROOT=/opt/adata` 时会去读一个不存在的路径
#: （钩子是 fail-open 的 ⇒ 静默不备份，最坏的一种失败）。
MD_TOOLS = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"


def notify_backup() -> bool:
    """**数据写方收尾钩子**：异步触发 `md_tools backup auto` 后立即返回。

    设计要点（2026-09-29 用户定：hook 要挂在"数据层写入"这个事件上，而不是定时轮询）：
    - **不阻塞**：fire-and-forget 子进程，写方不等它；备份失败也绝不影响数据链路。
    - **幂等**：判定权在 `backup auto` 的数据层锚点里 —— 日更十步各触发一次也没关系，
      第一次真打快照，后面的发现锚点已一致就秒退（实测 skip 在 1 秒内）。
    - **防并发**：`backup auto` 自带 `.auto.lock`，抢不到的进程直接放行。
    - **可关**：设 `ADATA_NO_AUTO_BACKUP=1` 可整体禁用（跑大批量重建时避免频繁触发）。

    在写方脚本里这样用（**只在真的写入成功后**调，失败/提前 return 的路径不要调）::

        from lakedb import lake_attach, notify_backup
        ...                      # 写库
        notify_backup()          # 收尾：让备份自己判断要不要打快照
    """
    import os
    import subprocess

    if os.environ.get("ADATA_NO_AUTO_BACKUP", "").strip() in ("1", "true", "yes"):
        return False
    try:
        if not MD_TOOLS.exists():
            return False
        # 🔴 2026-10-15 质检夜修：**挂钩必须节流**（原实现不带 `--min-interval` ⇒ 缺省 0 ⇒ 不节流）。
        #    实测事故：21:07~22:59 连出 **6 份 `_COMPLETE=False`** 的快照，且 **3 个 backup 进程同时在跑**；
        #    而单份快照本身要 1+ 小时（文件数 **207,866**，主因是 `D:/A-data/raw/` 原始层 68,781 份）
        #    ⇒ 后一份还没跑完后一份又起 ⇒ **永远跑不完、备份实质停摆**（最近一份完整快照停在 21:06）。
        #    ⚠️ 这与"计划任务 `backup hook install --every 120`"是两条独立节流，二者叠加。
        # 🔴 2026-10-16 备份审查（老板拍板）：缺省 **240 → 480 分钟**。
        #    理由：每份快照的成本 ∝ **全树文件数**（最新一份 122,099 文件，G: 是 3TB 机械盘、
        #    实测 ~673 µs/文件）⇒ 频率就是成本本身；口径定为 **≤3 份/天**（最坏丢 8 小时数据）。
        # 🔴 **2026-10-20 老板令：480 → 1440 分钟（一天一份）**。
        #    起因（当日实测）：一份快照要跑 **4.9 小时**（13:00 启动、17:47 才 finish，100,796 文件 /
        #    61.5GB），而计划任务每 120 分钟触发 + 写方 hook ⇒ **一晚叠出 4 份 `_INCOMPLETE` 残骸**
        #    （01:33 / 15:27 / 16:01 / 17:13，各卡在 G: 盘 IO，CPU 停摆；我 22:4x 手工 kill 了 3 个孤儿）。
        #    一天一份 ⇒ 快照窗口（≤5h）与触发间隔（24h）不再重叠，从结构上消掉"叠跑"。
        #    代价（老板已知）：**RPO 从 8 小时变成 24 小时**。
        #    ⚠️ **三处必须同口径**：本处（Python 写方 hook）· `backup.rs::spawn_auto_backup`
        #    （Rust 侧写方 hook，曾漏掉 ⇒ 绕过节流）· 计划任务 `A-data backup auto --min-interval`。
        #    判据 = `质检\备份体检.py` 的 B6（近 24h 新增份数）+ B2（锚点滞后 ≤26h）。
        # `ADATA_BACKUP_MIN_INTERVAL` 可覆盖（分钟）。
        _mi = os.environ.get("ADATA_BACKUP_MIN_INTERVAL", "1440").strip() or "1440"
        flags = 0
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED|NEW_GROUP|NO_WINDOW
        argv = [str(MD_TOOLS), "backup", "auto", "--min-interval", _mi]
        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
        if os.name == "nt":
            # 🔴 DEF-20261214-01 ②：DSH 任务用 Windows Job 托管子进程，**Job 关闭 ⇒ 整树终止**；
            #    写方 hook 拉起的 `backup auto` 是任务的孙辈 ⇒ 任务收尾就把它连带杀掉
            #    （12-14 三个样本全部与父任务收尾同一分钟内断掉）。
            #    加 `CREATE_BREAKAWAY_FROM_JOB` (0x01000000) 脱离 Job；Job 不允许 breakaway 时
            #    CreateProcess 会失败（ERROR_ACCESS_DENIED）⇒ 回退旧 flags（不许因为拿不到
            #    breakaway 就不拉备份）。
            try:
                subprocess.Popen(argv, creationflags=(flags | 0x01000000), **kw)
            except OSError:
                subprocess.Popen(argv, creationflags=flags, **kw)
        else:
            subprocess.Popen(argv, **kw)
        return True
    except Exception:
        return False  # 备份是兜底，任何异常都不该冒泡到数据链路
