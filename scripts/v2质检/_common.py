"""v2 质检公共库:路径常量、输出、parquet 扫描、DuckDB 连接"""
import os
import re
from pathlib import Path

V2 = Path(r"F:\A-data\parquet_v2")                 # v2 事实层根
V1_1MIN = Path(r"F:\A-data\parquet\1min")          # v1 源(冻结,只读)
OLD_GLOB = "F:/A-data/parquet/1min/?????????.parquet"
V2_GLOB = "F:/A-data/parquet_v2/1min/**/*.parquet"
ADJ_DIR = V2 / "adj_factor"
STATE = Path(r"F:\A-data\_state")
RESULT_DIR = Path(r"F:\A-data\工作区\架构迁移_20260917\质检结果")
SEED = 20260918


def out(msg=""):
    print(msg, flush=True)


def scan_parquet_files(root: Path):
    """遍历 root 下全部 .parquet,校验 footer 可读。
    返回 (好文件列表, 坏文件列表[(路径, 错误)])"""
    import pyarrow.parquet as pq
    good, bad = [], []
    for r, _, fs in os.walk(root):
        for f in fs:
            if not f.endswith(".parquet"):
                continue
            p = Path(r) / f
            try:
                pq.ParquetFile(p)
                good.append(p)
            except Exception as e:
                bad.append((p, str(e)[:80]))
    return good, bad


def duck():
    """质检用 DuckDB 连接(只读外部文件,不碰业务库)"""
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=6")
    con.execute("SET memory_limit='6GB'")
    return con


def pullers_running():
    """正在运行的 v2 落地拉取任务进程数(含日切片与因子)"""
    import psutil
    n = 0
    for p in psutil.process_iter(["cmdline", "name"]):
        try:
            cl = " ".join(p.info["cmdline"] or [])
            if "v2_落地" in cl and "python" in (p.info.get("name") or "").lower():
                n += 1
        except Exception:
            pass
    return n


def is_daily(name: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", name))
