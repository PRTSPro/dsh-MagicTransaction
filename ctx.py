"""策略数据接口 —— 向量化原语与防前视契约（方案 §5.2/§5.4 + §4.4 快照直查）。

防前视的分层保障（重要，别指望本接口截断数据）：
- **批量模式必须给区间全量**（向量化是红线，逐 bar 截断 = 逐 bar SQL，不可行）；
- 因此防前视不是靠"看不到未来"，而是靠三重机制：
  ① 策略只允许向后窗口（rolling / shift 负向）——由引擎测试强制：
     **改写未来 bar，前段信号必须逐位不变**（tests 验收①）；
  ② 信号→成交错位在撮合层强制（默认 T+1 开盘，方案 §5.3）；
  ③ 单标的交互回放走 sim_train 的 asof 截断（结构性，那里天然防前视）。

数据来源（方案 §4.4 快照模式，2026-09-24 实测校正）：
- **首选 bars=parquet 快照路径**：DuckDB 直接 `read_parquet` 建视图，**零 pandas 中转**。
  实测全市场 30min（1.17 亿行）经 pandas DataFrame 中转会多付
  register 18.8s + 窗口查询慢 1.7 倍（36.97s vs 原生 21.7s）——
  所以快照路径才是通往"22s 量级"的正路；
- 也接受 bars=DataFrame（小数据/合成/测试便利），走 register；
- 两种方式都**不持有业务库连接**（避开读写互斥，硬约束 4）。
"""
from __future__ import annotations

import os
from typing import Any

import duckdb
import pandas as pd

from .errors import BadArgs

BAR_COLUMNS = ("ts_code", "time", "open", "high", "low", "close", "vol", "amount")


class SqlSignal:
    """SQL 信号哨兵：signals(ctx) 可返回它，表示"信号列由 SQL 计算"。

    用途（全量化，方案 §4"决策序列 parquet"）：全市场 1min/30min 若走 pandas
    链路，光结果集物化 + 转换就多付 40s+（实测：信号 .df() 41.5s、base 列 17.6s，
    而 count-only 参照仅 21.7s）。返回本哨兵时，run_to_parquet() 会把策略 SQL
    与边沿动作合并成一条 DuckDB 语句直接 COPY 到 parquet —— **零 pandas 中转**。

    契约：给出的 SELECT 必须输出三列 ts_code, time, signal（int 0/1）。
    """

    def __init__(self, sql: str):
        self.sql = sql


class StrategyContext:
    """策略可见的数据门面：bars() / ind() / sql()（全部向量化）。"""

    def __init__(
        self,
        bars: pd.DataFrame | str | os.PathLike,
        ind: pd.DataFrame | str | os.PathLike | None = None,
        *,
        freq: str,
        requires: dict[str, Any] | None = None,
        ind_sql: str | None = None,
    ):
        """ind_sql（2026-09-28 直连改造）：衍生视图 SQL 原文（CREATE OR REPLACE VIEW ind AS …）。

        与 ind（parquet/DataFrame）互斥；连接打开时现场建视图（lake 直连模式，零中转），
        REQUIRES.fields 校验顺延到视图建好后（DESCRIBE ind）。"""
        self._requires = requires or {}
        self._freq = freq
        self._con: duckdb.DuckDBPyConnection | None = None
        if ind is not None and ind_sql:
            raise BadArgs("ind 与 ind_sql 互斥（快照层与直连层不可混用）")
        self._ind_sql = ind_sql

        # bars：parquet 路径（惰性，零中转）或 DataFrame
        self._path: str | None = None
        if isinstance(bars, (str, os.PathLike)):
            self._path = os.fspath(bars)
            if not os.path.exists(self._path):
                raise BadArgs(f"bars 快照不存在：{self._path}")
            self._bars: pd.DataFrame | None = None
            self._check_parquet_columns(self._path, BAR_COLUMNS, "bars")
        elif isinstance(bars, pd.DataFrame):
            missing = [c for c in BAR_COLUMNS if c not in bars.columns]
            if missing:
                raise BadArgs(
                    f"bars 缺少列：{', '.join(missing)}（要求 {'/'.join(BAR_COLUMNS)}）")
            if bars.empty:
                raise BadArgs("bars 为空（检查区间与标的是否有数据）")
            self._bars = bars.reset_index(drop=True)
        else:
            raise BadArgs(f"bars 须为 DataFrame 或 parquet 路径，得到 {type(bars).__name__}")

        # ind：可选（路径或 DataFrame）—— 先归一化，fields 校验要 union 它的列
        self._ind_src: str | pd.DataFrame | None
        if ind is None:
            self._ind_src = None
        elif isinstance(ind, (str, os.PathLike)):
            self._ind_src = os.fspath(ind)
        elif isinstance(ind, pd.DataFrame):
            self._ind_src = ind
        else:
            raise BadArgs(f"ind 须为 DataFrame / parquet 路径 / None，得到 {type(ind).__name__}")

        # REQUIRES.fields：数据到位即校验（加载期数据未给，只能在此校验）—— bad_args
        # 可用列 = bars ∪ ind（2026-09-25 拆层：衍生列在 ind 快照，与 bars 同名校验放行）
        avail: set[str] | None = None
        if self._path is not None:
            avail = set(self._parquet_columns(self._path))
        elif self._bars is not None:
            avail = set(self._bars.columns)
        if self._ind_sql is not None:
            pass  # 直连模式：REQUIRES 校验顺延到 _open_con（ind 视图建好后 DESCRIBE）
        elif self._ind_src is not None:
            if isinstance(self._ind_src, str):
                ind_cols = set(self._parquet_columns(self._ind_src))
            else:
                ind_cols = set(self._ind_src.columns)
            avail = (avail or set()) | ind_cols
        if self._ind_sql is None:
            for fld in self._requires.get("fields") or ():
                if avail is not None and fld not in avail:
                    raise BadArgs(f"REQUIRES.fields 声明的列不可用：{fld!r}")

    # ---------- 列校验（parquet 走 schema，不读数据） ----------

    @staticmethod
    def _parquet_columns(path: str) -> list[str]:
        import pyarrow.parquet as pq
        return list(pq.read_schema(path).names)

    @classmethod
    def _check_parquet_columns(cls, path: str, required: tuple[str, ...], what: str) -> None:
        try:
            cols = cls._parquet_columns(path)
        except Exception as e:  # noqa: BLE001
            raise BadArgs(f"读取 {what} 快照 schema 失败 {path}: {e}") from e
        missing = [c for c in required if c not in cols]
        if missing:
            raise BadArgs(f"{what} 快照缺少列：{', '.join(missing)}")

    # ---------- 向量化原语 ----------

    def bars(self) -> pd.DataFrame:
        """区间全量 K 线（含 ts_code）；parquet 路径首次调用才物化到内存。"""
        if self._bars is None:
            self._bars = pd.read_parquet(self._path)  # 惰性：只有策略真要 DataFrame 才付
        return self._bars

    def ind(self) -> pd.DataFrame | None:
        """指标表（若提供）；未提供返回 None。"""
        if self._ind_src is None:
            return None
        if isinstance(self._ind_src, str):
            self._ind_src = pd.read_parquet(self._ind_src)
        return self._ind_src

    def sql(self, query: str) -> pd.DataFrame:
        """对数据跑 DuckDB SQL（窗口函数在这里算，重活不下沉 Python）。

        表名：bars（K 线）、ind（指标，若提供）。parquet 快照模式下
        `bars` 是 read_parquet 视图 —— **零 pandas 中转、零业务库连接**。
        """
        if self._con is None:
            self._con = self._open_con()
        try:
            return self._con.execute(query).df()
        except duckdb.Error as e:
            raise BadArgs(f"ctx.sql 执行失败：{e}") from e

    def sql_signal(self, query: str) -> "SqlSignal":
        """声明全量 SQL 信号（返回 SqlSignal 哨兵）：供 run_to_parquet 零中转执行。

        query 须输出 ts_code, time, signal（0/1）三列；只在快照路径模式下有意义。
        """
        if self._path is None:
            raise BadArgs("sql_signal() 仅在 bars=parquet 快照路径模式下可用（需零中转）")
        if not isinstance(query, str) or not query.strip():
            raise BadArgs("sql_signal() 须给出非空 SELECT 文本")
        return SqlSignal(query)

    def _open_con(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(":memory:")
        if self._path is not None:
            # CREATE VIEW 不接受预处理参数 → 用单引号转义的字面量路径
            con.execute(
                f"CREATE VIEW bars AS SELECT * FROM read_parquet('{self._path.replace(chr(39), chr(39)*2)}')")
        else:
            con.register("bars", self._bars)
        if self._ind_sql is not None:
            # 直连模式（2026-09-28）：挂财务库 → 事件表别名视图 → 衍生视图 → 字段校验
            from .dblink import (attach_fin, attach_ind, check_point_freshness,
                                 fin_point_alias_sql)
            attach_fin(con)
            # 指标库由框架挂载（别名 indlake）——fin_sql 写 `indlake.ind_day` 即可，
            # 不必在 SQL 里硬编码 lake 路径（2026-09-30 池资产化：路径源收敛到 dblink/lakedb）
            attach_ind(con, alias="indlake")
            check_point_freshness(con)
            con.execute(fin_point_alias_sql())
            con.execute(self._ind_sql)
            ind_cols = {r[0] for r in con.execute("DESCRIBE ind").fetchall()}
            missing = [f for f in self._requires.get("fields") or ()
                       if f not in ind_cols]
            if missing:
                raise BadArgs(f"REQUIRES.fields 声明的列不在 ind 视图中：{missing}")
        elif isinstance(self._ind_src, str):
            con.execute(
                f"CREATE VIEW ind AS SELECT * FROM read_parquet('{self._ind_src.replace(chr(39), chr(39)*2)}')")
        elif isinstance(self._ind_src, pd.DataFrame):
            con.register("ind", self._ind_src)
        return con

    def _duck(self) -> duckdb.DuckDBPyConnection:
        """内部用：拿（或建）连接，供 runner 的全量 SQL 链路复用视图。"""
        if self._con is None:
            self._con = self._open_con()
        return self._con

    # ---------- 便捷 ----------

    def row_count(self) -> int:
        """行数（parquet 模式读文件元数据，**不物化**）。"""
        if self._path is None:
            return len(self._bars)  # type: ignore[arg-type]
        import pyarrow.parquet as pq
        return int(pq.read_metadata(self._path).num_rows)

    def close(self) -> pd.Series:
        """close 序列（与 bars 同序）——多数策略的起点。"""
        return self._bars["close"]

    def warmup_bars(self) -> int:
        """策略声明的预热根数（REQUIRES.warmup_bars，缺省 0）。"""
        return int(self._requires.get("warmup_bars", 0))

    def __repr__(self) -> str:
        if self._path is not None:
            n = "?"
            codes = "?"
        else:
            n = len(self._bars)
            codes = self._bars["ts_code"].nunique()
        return (f"<StrategyContext freq={self._freq} rows={n} codes={codes} "
                f"source={'parquet' if self._path else 'dataframe'}>"
                if self._path else f"<StrategyContext freq={self._freq} rows={n} codes={codes}>")
