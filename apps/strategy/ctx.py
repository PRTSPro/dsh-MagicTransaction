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

资源口径（2026-10-15 修 D7）：本模块只拥有**一个**连接（`_open_con()`），
建连接后立即 `SET threads=4; SET memory_limit='4GB'; SET temp_directory=<tmp_dir>`
—— 与 `sources.py` 六个物化点**同口径**；溢写目录解析与 fail-closed 见 `_resolve_tmp_dir`。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from .errors import BadArgs

BAR_COLUMNS = ("ts_code", "time", "open", "high", "low", "close", "vol", "amount")

#: `stage()` 的表名白名单（合法标识符；`bars`/`ind` 另在 `stage()` 里显式拒绝）
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# 🔴 策略执行连接的资源三项（2026-10-15 修 D7 · DuckDB 溢写堆积）——
# 证据：`工作区\加密做空策略_20261015\D7_溢写证据.md`
#   · 现象：一次回测在 `E:\A-data\apps\.tmp\` 堆了 **19 个 `duckdb_temp_storage_*.tmp` / 47.54 GB**；
#   · 根因：本文件的 `_open_con()` **没有** `SET temp_directory/memory_limit/threads` ⇒ 走 DuckDB 默认值
#     （`memory_limit` = 机器内存 80% ≈ 25 GiB、`threads=12`、`temp_directory` = **相对路径** `.tmp`
#     按 **cwd** 解析 ⇒ 工作目录 `E:\A-data\apps` 时溢写落进仓库内的 `apps\.tmp`，无容量守卫）；
#   · 口径：`sources.py` 的**六个物化点**（L191/357/653/946/1024/1170 一带）**都**显式设了
#     `threads=4 / memory_limit='4GB' / temp_directory=<dest>/tmp` —— **只有策略执行连接漏了**，
#     两套口径不一致。本组常量与 sources.py **同口径**（AGENTS.md 硬约束 8：本机 31.9GB，
#     脚本上限 4GB 级，**禁止抄 14GB 惯例**；禁止无界溢写）。
# 为什么 fail-closed（目录建不出来就抛 BadArgs，不静默退默认）：静默降级 = 又回到
# 「往 `apps\.tmp` 堆 47GB」的老路，且**没有任何判据能看见**。
_STRATEGY_THREADS = 4
_DEFAULT_MEM_LIMIT = "4GB"
_REPO_ROOT = Path(__file__).resolve().parents[2]   # apps\strategy\ctx.py → E:\A-data
_DEFAULT_TMP_DIR = _REPO_ROOT / "_state" / "tmp" / "strategy"   # _state/ 已在 .gitignore


def _resolve_tmp_dir(tmp_dir: str | os.PathLike | None) -> Path:
    r"""策略连接的溢写目录解析：**显式参数 > 环境变量 `ADATA_STRATEGY_TMP` > 仓库内默认**。

    返回**绝对路径**（`Path.resolve()`）；目录必须可建可写，否则抛 `BadArgs`
    —— 不静默降级到 DuckDB 默认相对路径 `.tmp`（那会按 cwd 落进 `apps\.tmp`，D7 事故）。
    """
    if tmp_dir is not None:
        raw, src = os.fspath(tmp_dir), "显式参数 tmp_dir"
    else:
        env = os.environ.get("ADATA_STRATEGY_TMP")
        if env and env.strip():
            raw, src = env.strip(), "环境变量 ADATA_STRATEGY_TMP"
        else:
            raw, src = str(_DEFAULT_TMP_DIR), "仓库内默认 _state\\tmp\\strategy"
    try:
        path = Path(raw).resolve()
    except Exception as e:  # noqa: BLE001 —— 路径非法（空字节/符号链接环/权限…）一律 fail-closed
        raise BadArgs(f"溢写目录无法解析（来源：{src}）：{raw!r} —— {type(e).__name__}: {e}") from e
    try:
        # 必须显式建目录：DuckDB 的 temp_directory **不会自建**，目录不存在时
        # 退回自身默认（相对 `.tmp`）⇒ 静默回到 D7 老路。
        os.makedirs(path, exist_ok=True)
    except Exception as e:  # noqa: BLE001 —— 不可建即 fail-closed，绝不静默降级
        raise BadArgs(
            f"溢写目录不可创建（来源：{src}）：{path} —— {type(e).__name__}: {e}；"
            f"请用 tmp_dir= 参数或环境变量 ADATA_STRATEGY_TMP 指定一个可写目录"
            f"（禁止退回 DuckDB 默认相对路径 .tmp：会按 cwd 落进仓库内）") from e
    if not os.path.isdir(path):
        raise BadArgs(f"溢写目录存在但不是目录（来源：{src}）：{path}")
    return path


def _mem_limit() -> str:
    """`SET memory_limit` 取值：环境变量 `ADATA_STRATEGY_MEM_LIMIT` 可覆盖，缺省 4GB。"""
    v = (os.environ.get("ADATA_STRATEGY_MEM_LIMIT") or "").strip()
    return v or _DEFAULT_MEM_LIMIT


def _sql_lit(s: str) -> str:
    """SQL 单引号字面量转义（与本文件既有写法一致；sources.py 的 `_q` 同款）。"""
    return "'" + str(s).replace("'", "''") + "'"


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
        tmp_dir: str | os.PathLike | None = None,
    ):
        """ind_sql（2026-09-28 直连改造）：衍生视图 SQL 原文（CREATE OR REPLACE VIEW ind AS …）。

        与 ind（parquet/DataFrame）互斥；连接打开时现场建视图（lake 直连模式，零中转），
        REQUIRES.fields 校验顺延到视图建好后（DESCRIBE ind）。

        tmp_dir（2026-10-15 修 D7，**仅关键字** ⇒ 既有调用逐位兼容）：DuckDB 溢写目录。
        解析优先级 **显式参数 > 环境变量 `ADATA_STRATEGY_TMP` > 仓库内 `_state\\tmp\\strategy`**；
        目录不可建即抛 BadArgs（fail-closed，理由见 `_resolve_tmp_dir`）。"""
        self._requires = requires or {}
        self._freq = freq
        self._con: duckdb.DuckDBPyConnection | None = None
        # D7：**立即**解析并建目录 —— 失败要在建连接之前就报出来（别把 fail-closed 推到第一次 sql()）
        self._tmp_dir: Path = _resolve_tmp_dir(tmp_dir)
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

    def stage(self, name: str, data: pd.DataFrame) -> str:
        """把 DataFrame 注册成连接内**临时表**，供 `sql_signal()` 的 SQL 引用（返回表名）。

        ## 为什么需要（2026-11-26 · 滞回带持仓）

        引擎的 `target_portfolio` 只吃"每根 bar 的目标权重"，**不吃持仓状态**；而研究层
        的选股规则是**路径依赖**的（进前 k、掉出前 xr 才卖）—— 这种规则写不进一条纯
        `SELECT`（要逐 bar 递归）。策略侧的正当分工是：

        1. 重活照旧交给 `ctx.sql()`（窗口函数在 DuckDB 里跑，零 pandas 中转）；
        2. **只剩状态机那一步**（O(bar × 持仓数)，研究层同款）在策略里做；
        3. 结果用 `stage()` 暂存成临时表，`sql_signal()` 一条 SELECT 读出去。

        这不绕开 SQL：决策仍由**一条 SQL** 产生（临时表只是它的输入之一）。
        `run_to_parquet` 的 `DESCRIBE`/`COPY` 复用 `ctx._duck()`（`runner.py`），
        与 `bars`/`ind` 视图**同一个连接**，语义完全一致。

        ## 约束（都 fail-closed，不静默降级）

        * 仅 **bars=parquet 快照路径** 模式可用 —— 与 `sql_signal()` 同一条理由
          （决策 SQL 只在快照链路上执行；DataFrame 模式下没有 `sql_signal` 可用）；
        * `name` 必须是合法标识符，且**不得撞**内置视图 `bars`/`ind`
          （撞了 DuckDB 会静默取到旧视图，是最难查的一类错）；
        * `data` 非空、列名唯一 —— 空表 = "一条决策都没有"，那种策略应当报错而不是
          静默空跑；列名重复会让 DuckDB 自动改名，消费侧拿到意料之外的列。
        """
        if self._path is None:
            raise BadArgs("stage() 仅在 bars=parquet 快照路径模式下可用（与 sql_signal 同一条理由）")
        if not isinstance(name, str) or _IDENT_RE.fullmatch(name) is None:
            raise BadArgs(f"stage() 表名须为合法标识符 [A-Za-z_][A-Za-z0-9_]*，得到 {name!r}")
        if name in ("bars", "ind"):
            raise BadArgs(f"stage() 表名 {name!r} 与内置视图冲突（换个名字）")
        if not isinstance(data, pd.DataFrame):
            raise BadArgs(f"stage() 只接受 DataFrame，得到 {type(data).__name__}")
        if data.empty:
            raise BadArgs("stage() 拒绝空表：空表 = 一条决策都没有（要表达'无持仓'请给一行哨兵）")
        if data.columns.duplicated().any():
            dup = sorted({str(c) for c in data.columns[data.columns.duplicated()]})
            raise BadArgs(f"stage() 列名重复：{dup}")
        self._duck().register(name, data)
        return name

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
        # 🔴 D7（2026-10-15）：**建连接后、建视图前**钉死资源三项 —— 与 sources.py 六个物化点同口径。
        #    不设的后果实测：memory_limit=25GiB / threads=12 / temp_directory=相对 `.tmp`（按 cwd 解析）
        #    ⇒ 溢写落 `E:\A-data\apps\.tmp`（19 个文件 / 47.54GB，证据见 D7_溢写证据.md）。
        #    判据：`apps\strategy\tests\test_d7_spill.py`（T1 配置 / T2 溢写目录行为 / T3 缺省解析）。
        con.execute(f"SET threads={_STRATEGY_THREADS}")
        con.execute(f"SET memory_limit={_sql_lit(_mem_limit())}")
        con.execute(f"SET temp_directory={_sql_lit(str(self._tmp_dir))}")
        if self._path is not None:
            # CREATE VIEW 不接受预处理参数 → 用单引号转义的字面量路径
            con.execute(
                f"CREATE VIEW bars AS SELECT * FROM read_parquet('{self._path.replace(chr(39), chr(39)*2)}')")
        else:
            con.register("bars", self._bars)
        if self._ind_sql is not None:
            # 直连模式（2026-09-28）：环境装配（财务库/指标库/财务 PIT 视图）→ 衍生视图 → 字段校验
            # ⚠️ 装配**与 sources.materialize_ind_lake 共用同一个函数**（2026-10-07 抽自本处）：
            #    两处各写一遍时物化路径漏了财务侧 ⇒ 财务类 fin_sql 报「表不存在」（见该函数注释）。
            from .dblink import build_ind_env
            build_ind_env(con)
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
