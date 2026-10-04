"""v2 质检公共库:路径常量、输出、parquet 扫描、DuckDB 连接"""
import os
import re
import sys
from pathlib import Path

V2 = Path(r"E:\A-data\parquet_v2")                 # v2 事实层根
V2_GLOB = "E:/A-data/parquet_v2/1min/**/*.parquet"

# v1 冻结层已于 2026-09-22 退役（数据删除，备份 E:\A-data_backup\v1_退役_20260922）。
# 行数/末日以常量固化——v1 已冻结，数字不再变化，对账不必再扫 62 GB 源。
V1_ROWS = 3_529_767_283        # v1 事实层 1min 总行数（5841 文件）
V1_LAST = "2026-09-16"         # v1 覆盖的最后交易日
ADJ_DIR = V2 / "adj_factor"
STATE = Path(r"E:\A-data\_state")
RESULT_DIR = Path(r"E:\A-data\_state\质检")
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
    # 溢写目录(AGENTS.md 硬约束8):内存库连接不设 temp_directory 时,
    # 大窗口排序超限直接 OOM 而非溢写(2026-09-28 lake 化后 day_adj 全表窗口实测触发)
    con.execute("SET temp_directory='E:/A-data/_tmp/duck_spill'")
    return con


# 统一挂载正本 = scripts\v2\lakedb.py（2026-09-29 数据库 DuckLake 化）：
# 业务层 biz 与 fin/idx/pools/ind/bt 五库共用一张注册表；本文件只做转发与兼容。
_sys_path_root = str(Path(__file__).resolve().parent.parent)
if _sys_path_root not in sys.path:
    sys.path.insert(0, _sys_path_root)
from lakedb import LAKES, attach_legacy, db_mode, lake_attach  # noqa: E402,F401

LAKE_ATTACH = str(LAKES["biz"].catalog).replace("\\", "/")
LAKE_DATA = str(LAKES["biz"].data).replace("\\", "/")


def attach_lake(con, alias: str = "biz", read_only: bool = True):
    """业务层 lake 挂载（兼容旧签名；新代码用 lakedb.lake_attach(con, key, ...)）"""
    return lake_attach(con, "biz", alias=alias, ro=read_only)


PULLER_MARKS = ("日切片落地", "分钟腾讯日更", "复权因子落地", "复权因子xdxr",
                "财务数据落地", "财务免费源日更")


def emit_verdict(command: str, verdict: str, notes=None, extra=None) -> None:
    r"""质检脚本的机器接口（2026-09-30 CLI 审计 P1-6）：--json 时在 stdout 末尾追加 envelope schema=1。

    契约（.agentsdocsCLI接口规范.md §1/§2）：JSON 一律 `json.dumps` 默认 ASCII 转义（不带
    ensure_ascii=False，避免 Windows GBK 管道编码歧义）；人读输出留在 stdout 前段，envelope 追加在最后一行。
    `ok` 与退出码：PASS/WARN → true/0，FAIL/ERROR → false/1（WARN 不作为门禁失败，与 run_all 口径一致）。
    """
    import json as _json

    env = {
        "schema": 1,
        "ok": verdict in ("PASS", "WARN"),
        "command": command,
        "data": {"verdict": verdict, "notes": list(notes or []), **(extra or {})},
    }
    print(_json.dumps(env))


def pullers_running():
    """正在运行的落地拉取任务进程数(日切片/分钟/因子/财务拉取)

    注:曾按旧名 "v2_落地" 匹配,脚本改名后恒为 0(2026-09-21 修复)。
    """
    import psutil
    n = 0
    for p in psutil.process_iter(["cmdline", "name"]):
        try:
            cl = " ".join(p.info["cmdline"] or [])
            if "python" in (p.info.get("name") or "").lower() and any(
                    m in cl for m in PULLER_MARKS):
                n += 1
        except Exception:
            pass
    return n


def is_daily(name: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", name))
