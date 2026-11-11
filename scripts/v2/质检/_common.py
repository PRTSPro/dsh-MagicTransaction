"""v2 质检公共库:路径常量、输出、parquet 扫描、DuckDB 连接"""
import os
import re
import sys
from pathlib import Path

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 这个头**自足**（不依赖本文件已导入什么）：早期版本用裸 `sys`/`Path`，
#    碰上 `import sys as _sys_enc` 或只有 `pathlib.Path` 的文件就没绑定 ⇒ NameError，
#    而它只在**真跑/被 import 时**才炸（实测 t5_业务层 拖垮 run_all ⇒ T1~T10 全不可用）。
import sys as _sys_p
import pathlib as _pl_p
_sys_p.path.insert(0, str(_pl_p.Path(__file__).resolve().parents[3] / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

# stdout/stderr 强制 UTF-8（2026-10-12，与 _cli.py / 门禁.py 同款）：质检脚本大量打印 ✓/✗/⚠，
# 而 Windows 管道/重定向下默认是 locale(cp936) ⇒ UnicodeEncodeError 崩在判据之前
# （实测：日志质检.py 裸 GBK 控制台跑不出来，加 PYTHONIOENCODING 才行）。
for _stream_enc in (sys.stdout, sys.stderr):
    try:
        _stream_enc.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[union-attr]
    except Exception:                                                 # noqa: BLE001
        pass

V2 = FACT_ROOT                                     # v2 事实层根（2026-10-17 迁 D:\A-data\fact）
V2_GLOB = FACT_ROOT.as_posix() + "/1min/**/*.parquet"

# v1 冻结层已于 2026-09-22 退役（数据删除，备份 E:\A-data_backup\v1_退役_20260922）。
# 行数/末日以常量固化——v1 已冻结，数字不再变化，对账不必再扫 62 GB 源。
V1_ROWS = 3_529_767_283        # v1 事实层 1min 总行数（5841 文件）
V1_LAST = "2026-09-16"         # v1 覆盖的最后交易日
ADJ_DIR = V2 / "adj_factor"
STATE = Path(r"E:\A-data\_state")
RESULT_DIR = Path(r"E:\A-data\_state\质检")
SEED = 20260918


# ---- 统一日志（2026-10-12）：质检脚本的人读行（out）同时落盘 logs\（契约 .agents\docs\日志系统.md）
# 这样 T1~T10 / 健康检查 / 池库体检 / 加密质检 / 公告质检 / 研报质检 … 无需逐个改就有了 run 账本。
# 惰性建立：只 print 不落盘的脚本（纯计算）不必为它开文件；命令名取调用方脚本名。
# ⚠️ 必须**导入即建立**（不能等第一次 out() 再惰性建）：脚本收尾写的是 sys.exit(main())，
# 而 Python 求值顺序是「先解析 sys.exit，再算 main()」—— 惰性建立时解析到的是**内建 exit**，
# 于是 patch 装上了却从未被调用，那些脚本会永远显示"未收尾"（2026-10-12 实测踩了这个坑）。
# 模块级建立 ⇒ sys.exit 早在 __main__ 那一行求值前就已打补丁。
_OUT_LOGGED = 0
_OUT_CAP = 20000          # 人读行上限：超过就不再落盘（防 T1~T10 的大量表格把日志撑爆）
try:
    import sys as _sys_log
    _sys_log.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from 日志 import setup as _日志setup
    _LOG = _日志setup(Path(_sys_log.argv[0]).name if _sys_log.argv and _sys_log.argv[0] else "质检")
except Exception:                                                # noqa: BLE001 -- fail-open：没日志也要能跑
    _LOG = False


def _log():
    return _LOG


def run_log(fn, *args, **kw):
    """收尾包装（2026-10-12）：给 "raise SystemExit(main())" 型脚本一行接入 rc 落账。

    ⚠️ 为什么需要它：`raise SystemExit(...)` **绕过** `sys.exit` 补丁（补丁只截 sys.exit 调用），
    于是那些脚本会被记成"未收尾"（把真崩溃淹没在噪声里）。`_LOG` 不可用时原样调用（fail-open）。
    """
    if not _LOG:
        return fn(*args, **kw)
    return _LOG.run(fn, *args, **kw)


def out(msg=""):
    global _OUT_LOGGED
    print(msg, flush=True)
    lg = _log()
    if lg and _OUT_LOGGED < _OUT_CAP:
        _OUT_LOGGED += 1
        try:
            lg.info(msg, quiet=True)                             # quiet：人读那行已由上面的 print 出
            if _OUT_LOGGED == _OUT_CAP:
                lg.warn("人读行已达 %d 条上限，后续不再落盘（人读输出不受影响）" % _OUT_CAP,
                        event="out.cap", quiet=True)
        except Exception:                                        # noqa: BLE001
            pass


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
    # 2026-11-11 · DEF-20261110-69：6GB → **4GB**（红线 85% ≈ 26.7GB；质检常与日更/快照并发，
    # 这是全仓质检的公共连接工厂 ⇒ 单点下调覆盖最多调用方）。
    con.execute("SET memory_limit='4GB'")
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


def check(cid: str, status: str, detail: str = "") -> dict:
    r"""构造一条判据结果 —— `verdict v1` 的 `checks[]` 元素（B2，2026-10-30）。

    `status ∈ PASS/WARN/FAIL/SKIP`（与各域自己的判据编号对应：`C3` / `F2` / `B4`…）。
    为什么要有它：门禁原来只能扫人读文本尾行来猜"这条红是谁"，有 `checks[]` 才能**定位到判据 id**
    —— 这是把"红归因覆盖 4/93"往上抬的第一步。
    """
    return {"id": str(cid)[:40], "status": str(status).upper()[:8], "detail": str(detail)[:300]}


def emit_verdict(command: str, verdict: str, notes=None, extra=None) -> None:
    r"""质检脚本的机器接口（2026-09-30 CLI 审计 P1-6）：--json 时在 stdout 末尾追加 envelope schema=1。

    契约（.agentsdocsCLI接口规范.md §1/§2）：JSON 一律 `json.dumps` 默认 ASCII 转义（不带
    ensure_ascii=False，避免 Windows GBK 管道编码歧义）；人读输出留在 stdout 前段，envelope 追加在最后一行。
    `ok` 与退出码：PASS/WARN → true/0，FAIL/ERROR → false/1（WARN 不作为门禁失败，与 run_all 口径一致）。

    🔵 **verdict v1 扩展（B2，2026-10-30）** —— `extra` 里三个**约定键**被提升为固定字段：
        `checks`    : `[{id,status,detail}]` 逐判据结果（用 `check()` 造）
        `kind`      : `data_gap` / `judge_invalid` / `flaky` / `None` —— "这条红是谁造成的"
        `next_step` : 一句话处置（可粘贴命令 / 该看哪份文档）
    其余键**原样透传**（旧调用 `emit_verdict(cmd, v, notes, {"n": 1})` 行为不变，只多两个 null 字段）。
    只加不改 ⇒ 不触冻结面（`契约冻结清单.md` §A 允许加字段）。
    """
    import json as _json

    ex = dict(extra or {})
    data = {"verdict": verdict, "notes": list(notes or [])}
    data["checks"] = list(ex.pop("checks", None) or [])
    data["kind"] = ex.pop("kind", None)
    data["next_step"] = ex.pop("next_step", None)
    data.update(ex)                       # 旧键原样带上，向后兼容
    env = {
        "schema": 1,
        "ok": verdict in ("PASS", "WARN"),
        "command": command,
        "data": data,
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
