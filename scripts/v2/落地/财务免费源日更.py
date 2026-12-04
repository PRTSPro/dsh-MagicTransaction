# -*- coding: utf-8 -*-
"""
⑨ 落地_财务免费源日更(通达信 gpcw 期文件 → ducklake_fin)
=============================================================
代理月租到期后的财务数据主力链路(免费、TCP 7709、不封不限频)。

数据流:行情服务器 TCP → gpcw<期>.zip(全市场单期打包) → 解析(列位 c001..c581)
      → ducklake_fin.src_gpcw(原始层) → 视图 v_gpcw_core(按 dic_gpcw_item 字典出核心字段)

幂等设计:Affair.files() 一次 TCP 调用返回全部期文件的 filename+hash;
与 fin_import_log 比对,hash 变化(含老期文件被更正后的重打包)才重新下载导入。

用法:
    python 财务免费源日更.py            # 日更:仅导入 hash 变化/新增的期文件
    python 财务免费源日更.py --回填     # 全量回填全部 120 期(实测可用期数;首次建库用,断点续跑)
    python 财务免费源日更.py --重建视图 # 按 dic_gpcw_item 重建 v_gpcw_core
    python 财务免费源日更.py --期 20260630,20260331   # 强制重导指定期(hash 未变也重导;留痕见日志/JSON)
    python 财务免费源日更.py --dry-run  # 只出计划(只读账本+源清单,不下载/不写库/不落盘),rc=0

原始层(2026-10-13 老板指示:进 lake 的数据必须先落源原样字节)
================================================================
- 落点 `D:/A-data/raw/gpcw/<报告期>/gpcw<报告期>.gz`(如 `raw/gpcw/2026-06-30/gpcw20260630.gz`),
  载荷 = **下载到的 zip 原样字节**(gzip 只是容器,无损)。
  ⚠️ **gpcw 的"日期"是报告期**(`20260630`),不是运行日 ⇒ 目录用**期**(`原始层._day()` 会把它
  规范化成 `2026-06-30`),标识用 `gpcw<期>` —— 这样 `原始层.read("gpcw","20260630","gpcw20260630")`
  与文件名双向自解释。⚠️ 代价:期目录**不是"某天落盘"的意思**,按日遍历的判据(RW-1)不能
  直接拿它当交易日的键(见 工作区\原始层_20261013\设计 与 质检\原始层质检.py 的 RULES)。
- **读取优先级**:原始层 → `_state/财务/gpcw/`(过渡缓存) → 下载。
  原始层没有而 `_state` 有时,当作"已下载"复用并**顺手补录进原始层**(存量回填的正道)。
- **独立校验**(原先缺):本地复用时用 `zipfile.ZipFile(...).namelist()` 验一遍,
  坏包当场删除并重下 —— 此前的幂等键只有"源声明 hash",本地 zip 从未被独立校验过。
- 关掉:`--no-raw` 或 `ADATA_RAW_LAYER=0`(只影响落盘,取数照常)。
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
_KNOWN_FLAGS = ('--json', '--回填', '--期', '--重建视图', '--no-raw',
                '--self-test', '--force-unavailable', '--out',
                '--dry-run',   # --out 2026-10-18（J3 异路径重建）；--dry-run 2026-10-21（批 C）
                '--fact-coverage', '--fact-backfill',
                '--fact-from-lake', '--fact-force')  # 事实层（DEF-20261110-62）
# CLI 参数白名单（2026-09-30 审计 P0-2）

import os, sys, time, json, hashlib, zipfile
from datetime import date, datetime
from pathlib import Path

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, r"E:\A-data\scripts\v2\落地")     # `_原始层助手` 与落地脚本同目录
from lakedb import LAKES, lake_attach, notify_backup                    # noqa: E402
from _写后核对 import WriteVerifyError, commit_verified                 # noqa: E402
from _原始层助手 import set_raw, raw_state                              # noqa: E402
from 路径 import FACT_ROOT                                             # noqa: E402

# 2026-09-29 DuckLake 化：财务库 = ducklake_fin（catalog.db + parquet 数据）；
# 旧 financial.duckdb 保留作回滚（ADATA_DB_MODE=legacy 可一键切回）
FIN_DIR = LAKES["fin"].catalog.parent
FDB = LAKES["fin"].legacy
# ⚠️ 老下载目录 = **过渡期缓存**（2026-10-13 起真相在原始层 `D:/A-data/raw/gpcw\`）：
#    原始层没有、这里有时，当作"已下载"复用并**顺手补录进原始层**（见 `_ensure_state_zip`）。
#    双写观察期内两边并存；何时可删见 工作区\原始层_20261013\报告_原始层接入_20261013.md。
DOWNDIR = r"E:\A-data\_state\财务\gpcw"
os.makedirs(DOWNDIR, exist_ok=True)

#: 原始层域（`scripts\v2\原始层.py` 的 DOMAINS 里登记的就是 gpcw）
RAW_DOMAIN = "gpcw"
#: 本次进程的原始层计数：{"new": 新增, "changed": 内容变化, "reuse": 原始层命中, "bad": 坏包}
RAW_STAT = {"new": 0, "changed": 0, "reuse": 0, "bad": 0}

# ── 「源不可得」登记（2026-10-14）──────────────────────────────────────────────
# 为什么要它：这些期文件**源侧根本不存在**（TDX 已下架早年包 / 期还没到），而日更每天都会
# 按 `todo=全部期文件` 重试一遍 ⇒ 每天把 rc 打成 1、把 `status` 的 finance 打成 ✗，
# **淹没真失败**（本仓铁律：长期误报会训练人忽略告警）。
#
# 证据（2026-10-14 实测，`fin_import_log`）：
#   - 下面 26 期各有 2 条 `fail`、**从来没有 `ok` 记录**；源一律返回 **164 B 空包**。
#   - 同期源**能**给的期都已是 `ok`（如 `19901231`/`19911231`/`19921231`…）
#     ⇒ 所以判据**不许**写成"早于某年一律跳过"这种日期规则（会吞掉源能给的期）。
#   - 另加**未来期**规则：期号 > 今天 ⇒ 未发布（如 2026-10 时的 `20261231`），自维护、不用改表。
UNAVAILABLE_PERIODS = {
    "19881231", "19891231", "19900630",
    "19910331", "19910630", "19910930",
    "19920331", "19920630", "19920930",
    "19930331", "19930630", "19930930",
    "19940331", "19940930",
    "19950331", "19950930",
    "19960331", "19960930",
    "19970331", "19970930",
    "19980331", "19980930",
    "19990331", "19990930",
    "20000331", "20000930",
}
#: `--force-unavailable` 置 True ⇒ 忽略登记（源若补档，用它能立刻重试）
FORCE_UNAVAILABLE = False


def _is_source_unavailable(period: str) -> bool:
    """期文件是否**源侧不可得**：登记表命中 或 期未到。

    ⚠️ 判据必须**窄**（见 `UNAVAILABLE_PERIODS` 的证据）：只认显式登记 + 未来期。
    """
    p = str(period)
    if p in UNAVAILABLE_PERIODS:
        return True
    try:
        return datetime.strptime(p, "%Y%m%d").date() > date.today()
    except ValueError:
        return False


def _unavail_why(period: str) -> str:
    return "源已下架早年包（登记）" if str(period) in UNAVAILABLE_PERIODS else "期未到（未发布）"


def _unavail_ok(period: str) -> bool:
    return (not FORCE_UNAVAILABLE) and _is_source_unavailable(period)


def _rc_of(fail_total: int, unavailable_total: int = 0) -> int:
    """rc 语义（抽成纯函数，便于 `--self-test` 断言"真失败仍红"）：
    只有**真 fail** 才 rc=1；源不可得（unavailable）不算失败。"""
    return 1 if fail_total else 0


def _view_rc_of(res) -> int:
    """把 `财务视图重铸.apply()` 的返回值压成 rc（**纯函数**，`--self-test` 钉死）。

    🔴 2026-11-19 实测（DEF-20261119 系列 / 8a2 天天 rc=1）：`财务视图重铸.apply()`
    的签名是 `-> tuple[int, dict]`，而调用点写的是 `_fv_rc = _fv.apply()` +
    `return 0 if _fv_rc == 0 else 1` ⇒ **元组永远 != 0** ⇒ 视图全建出来了、复核也通过，
    这一串行仍报 rc=1（daily-ingest 今天 4 轮全部红在 8a2，视图本身是好的）。
    ⇒ 在这里把「元组/裸 int」两种形态统一压成 rc，别让返回值形态进判据。
    """
    if isinstance(res, tuple):
        return int(res[0]) if res else 0
    return int(res)


def _record_period(con, filename: str, period: str, filehash: str, status: str) -> None:
    con.execute("INSERT INTO fin_import_log VALUES (?,?,?,?,?,now(),?)",
                ("gpcw", filename, period, filehash or "", 0, status))


def _mark_unavailable(con, filename: str, period: str, filehash: str) -> None:
    """记 `unavailable` 并**把该期历史 `fail` 行改判**（自愈：旧账不清会让 rc 永远为 1）。"""
    con.execute("UPDATE fin_import_log SET status='unavailable' "
                "WHERE source='gpcw' AND period=? AND status='fail'", [period])
    _record_period(con, filename, period, filehash, "unavailable")


def _self_test() -> int:
    """`--self-test`：断言"源不可得"判据**窄**、且 rc 语义**真失败仍红**。"""
    bad = []

    _n_assert = 0

    def ck(name, cond, extra=""):
        nonlocal _n_assert
        _n_assert += 1
        print(("  ✓ " if cond else "  ✗ ") + name + (("  " + extra) if extra else ""))
        if not cond:
            bad.append(name)

    ck("登记命中：19881231（源已下架早年包）", _is_source_unavailable("19881231"))
    ck("未到期：20261231（未来期）", _is_source_unavailable("20261231"))
    ck("**不吞正常期**：20260930", not _is_source_unavailable("20260930"))
    ck("**不吞源能给的早年期**：19901231", not _is_source_unavailable("19901231"))
    ck("rc 语义：真 fail ⇒ 1", _rc_of(1, 27) == 1)
    ck("rc 语义：只有 unavailable ⇒ 0", _rc_of(0, 27) == 0)
    # 🔴 2026-11-19（8a2 天天 rc=1 的真因）：`财务视图重铸.apply()` 返回 `(rc, info)` 元组。
    #    负例化身：①调用点写回 `_fv_rc = _fv.apply()`（不压元组）⇒ 「成功元组 ⇒ 0」这条立刻红，
    #    而 daily-ingest 的形态就是"视图全 ✓、这串行仍 rc=1"；②把 `_view_rc_of` 改成恒 0 ⇒
    #    「失败元组 ⇒ 1」这条立刻红（所以不能拿"反正视图看着都好"当理由吞掉 rc）。
    ck("视图 rc：成功元组 (0, {…}) ⇒ 0（不压元组 = 恒判红，8a2 的病灶）",
       _view_rc_of((0, {"applied": 9})) == 0)
    ck("视图 rc：失败元组 (1, {…}) ⇒ 1（真失败仍红）", _view_rc_of((1, {"failed": {"income": "x"}})) == 1)
    ck("视图 rc：裸 int 0/1 也照旧（兼容 `apply()` 未来改签名）",
       _view_rc_of(0) == 0 and _view_rc_of(1) == 1)
    import inspect as _insp_fv
    ck("接线钉：`main()` 里必须经 `_view_rc_of(` 压 rc（改回直接赋值 ⇒ 本条红）",
       "_view_rc_of(" in _insp_fv.getsource(main))
    ck("登记表形状：26 个 8 位期号", len(UNAVAILABLE_PERIODS) == 26
       and all(len(p) == 8 and p.isdigit() for p in UNAVAILABLE_PERIODS))
    try:                                   # 账本一致性（只读；库不可用则显式跳过，不假绿）
        import duckdb
        con = duckdb.connect()
        lake_attach(con, "fin", ro=True, use=True)
        n_ok = con.execute(
            "SELECT count(*) FROM fin_import_log WHERE source='gpcw' AND status='ok' "
            "AND period IN (%s)" % ",".join("?" * len(UNAVAILABLE_PERIODS)),
            sorted(UNAVAILABLE_PERIODS)).fetchone()[0]
        con.close()
        ck("账本一致：登记的 26 期从无 ok 记录", n_ok == 0, "ok 命中 %d" % n_ok)
    except Exception as e:                  # noqa: BLE001
        print("  ⚠ 账本一致性检查**跳过**（库不可用：%s）" % str(e)[:60])
    # ── 事实层（DEF-20261110-62）──────────────────────────────────────────
    p = fact_period_path("20260930")
    ck("fact_period_path 落点 = gpcw_src/<期>.parquet",
       p.name == "20260930.parquet" and p.parent.name == "gpcw_src", str(p))
    try:
        import pandas as _pd
        import shutil as _sh
        import tempfile as _tf
        _saved = globals()["FACT_ROOT"]
        _td = Path(_tf.mkdtemp(prefix="fin_fact_"))
        globals()["FACT_ROOT"] = _td
        try:
            _df = _pd.DataFrame({"period": ["20260930", "20260930"],
                                 "code": ["000001", "000002"],
                                 "ts_code": ["000001.SZ", "000002.SZ"],
                                 "report_date": ["20260930", "20260930"],
                                 "c001": [1.0, 2.0]})
            _r1 = write_period_fact("20260930", _df, filename="gpcw20260930.zip", filehash="abc")
            _r2 = write_period_fact("20260930", _df, filename="gpcw20260930.zip", filehash="abc")
            _md = json.loads(_fact_meta_path(fact_period_path("20260930"))
                             .read_bytes().decode("utf-8"))
            ck("事实层原子落盘 + 幂等（两次都 2 行 / _meta 记 md5·sha256·列数 / 无 .tmp 残留）",
               _r1["rows"] == 2 and _r2["rows"] == 2 and _md["rows"] == 2
               and _md["source_md5"] == "abc" and len(_md["sha256"]) == 64
               and _md["columns"] == 5
               and not fact_period_path("20260930").with_name(
                   "20260930.parquet.tmp").exists(),
               f"{_r1} / {_md}")
        finally:
            globals()["FACT_ROOT"] = _saved
            _sh.rmtree(_td, ignore_errors=True)
    except Exception as e:                  # noqa: BLE001
        ck("事实层落盘自检", False, f"{type(e).__name__}: {str(e)[:120]}")

    print("判读：%s（%d 项断言，%d 失败）" % ("PASS" if not bad else "FAIL", _n_assert, len(bad)))
    return 0 if not bad else 1


def _period_of(filename: str) -> str:
    return str(filename).replace("gpcw", "").replace(".zip", "")


def _zip_ok(path) -> bool:
    """本地 zip 的**独立校验**（2026-10-13 加的，补一个实测过的隐患）。

    原实现的幂等键用的是**源声明的 hash**（`Affair.files()` 给的 `hash`），本地 zip
    从来没有被独立校验过 —— 文件被截断/写坏时，只要源声明 hash 不变就会被当成
    "已下载"直接拿去解析（`Affair.parse` 对坏包的表现取决于 mootdx 版本）。
    这里用 `zipfile` 打开并枚举成员：目录结构坏 / CRC 表坏 / 文件被截断都过不去。

    ⚠️ **不再按"<1024 B 即视为空壳"判**（2026-10-13 实测）：`_state/财务/gpcw/` 里
    27 个 <1024 B 的文件（如 `gpcw19881231.zip` 164 B）**全是能被 `zipfile` 打开的
    合法空壳 zip**，不是坏包。旧代码把"小"当"要重下"，白跑一次下载；现在只认
    "zipfile 能不能打开"，空壳照旧走 `parse_period_file` → `df is None` → 记 `empty`。
    """
    try:
        p = Path(path)
        if not p.exists():
            return False
        with zipfile.ZipFile(p) as z:
            z.namelist()
        return True
    except Exception:                                      # noqa: BLE001
        return False


def _land_raw(period: str, filename: str, payload: bytes, *, note: str) -> str:
    """把**下载到的 zip 原样字节**落进原始层（域 gpcw）。

    ⚠️ gpcw 的"日期"是**报告期**（如 20260630），不是运行日 ⇒ 用期当日目录、
    标识 `gpcw<期>`（文件 `raw/gpcw/2026-06-30/gpcw20260630.gz`）。
    返回 ""（成功）/ 原因字符串（失败，**不抛** —— 落盘失败不阻断取数）。
    """
    try:
        import 原始层 as RAW
        res = RAW.write(RAW_DOMAIN, period, f"gpcw{period}", payload,
                        url="mootdx:Affair.fetch", params={"filename": filename,
                                                           "period": period,
                                                           "sha256": hashlib.sha256(payload).hexdigest()},
                        note=f"zip-bytes x1chunk {note}")
        if res.get("error") or res.get("skipped"):
            return str(res.get("error") or res.get("skipped"))
        if res.get("new"):
            RAW_STAT["new"] += 1
        elif res.get("changed"):
            RAW_STAT["changed"] += 1
        else:
            RAW_STAT["reuse"] += 1
        return ""
    except Exception as e:                                  # noqa: BLE001
        return f"{type(e).__name__}: {e}"


def _ensure_state_zip(period: str, filename: str) -> tuple:
    """**优先读原始层**；退化到 `_state/财务/gpcw/`；都没有才下载。

    返回 `(状态, 说明)`：`state` 路径 / `raw` 路径 / `download` 需要下载 / `fail`。
    - 原始层命中且 zip 校验通过 ⇒ 顺带把字节写回 `DOWNDIR`（双写观察期的缓存；
      mootdx 的 `Affair.parse(downdir=...)` 要求 `<downdir>/<filename>` 存在）。
    - 原始层没有、`DOWNDIR` 有 ⇒ 当作"已下载"复用，**顺手补录进原始层**（回填存量）。
    - 两边都没有 / 两边都坏 ⇒ 返回 `download`（坏文件当场删掉，不留着被复用）。
    """
    import 原始层 as RAW
    zp = Path(DOWNDIR) / filename
    raw_bytes = RAW.read(RAW_DOMAIN, period, f"gpcw{period}")
    if raw_bytes:
        tmp = zp.with_name(zp.name + ".tmp")
        tmp.write_bytes(raw_bytes)
        os.replace(tmp, zp)                     # 原子恢复缓存副本
        if _zip_ok(zp):
            RAW_STAT["reuse"] += 1
            return ("raw", f"{len(raw_bytes):,} B")
        RAW_STAT["bad"] += 1
        log(f"  {filename} 原始层那份不是有效 zip（{len(raw_bytes):,} B）—— 重下")
        try:
            zp.unlink(missing_ok=True)
        except OSError:
            pass
        return ("download", "raw-corrupt")
    if zp.exists():
        if _zip_ok(zp):
            try:
                payload = zp.read_bytes()
                err = _land_raw(period, filename, payload, note="state-backfill")
                if err:
                    log(f"  ⚠ {filename} 补录原始层失败（{err}）—— 已继续取数")
            except OSError as e:
                log(f"  ⚠ {filename} 补录原始层失败（{e}）—— 已继续取数")
            return ("state", f"{zp.stat().st_size:,} B（已补录原始层）")
        RAW_STAT["bad"] += 1
        log(f"  {filename} 本地 zip 校验不过（{zp.stat().st_size:,} B）—— 删除重下")
        try:
            zp.unlink()
        except OSError:
            pass
    return ("download", "")


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("财务免费源日更")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def suffix(code: str) -> str:
    return "SH" if code.startswith(("6", "9")) else \
           ("BJ" if code.startswith(("8", "4")) else "SZ")


def parse_period_file(zip_path):
    """解析 gpcw zip → 列位命名的 DataFrame(period, code, ts_code, report_date, c001..cN)
    列位与 mootdx financial/columns.py 顺序一一对应;老期文件列少则后面为 NULL"""
    from mootdx.financial.columns import columns as CN
    from mootdx.affair import Affair
    df = Affair.parse(downdir=os.path.dirname(zip_path),
                      filename=os.path.basename(zip_path))
    if df is None or len(df) == 0:
        return None
    df = df.copy()
    df.insert(0, "code", df.index.astype(str))     # 代码在 index
    df = df.reset_index(drop=True)
    n_names = len(df.columns) - 2                  # 除 code/report_date 外的科目数
    df.columns = ["code", "report_date"] + [f"c{i:03d}" for i in range(1, n_names + 1)]
    period = os.path.basename(zip_path).replace("gpcw", "").replace(".zip", "")
    df.insert(0, "period", period)
    df.insert(2, "ts_code", df["code"].map(lambda c: f"{c}.{suffix(c)}"))
    # 字典里登记了但本文件没有的列 → 补 NULL,保证 INSERT 列序一致
    for i in range(n_names + 1, len(CN) + 1):
        df[f"c{i:03d}"] = float("nan")
    return df


def import_period(con, filename, filehash, force=False):
    """导入单个期文件(事务:先删后插);返回导入行数"""
    from mootdx.affair import Affair
    period = filename.replace("gpcw", "").replace(".zip", "")
    done = con.execute(
        "SELECT md5, rows FROM fin_import_log WHERE source='gpcw' AND filename=? "
        "AND status='ok' ORDER BY imported_at DESC LIMIT 1", [filename]).fetchone()
    if done and not force:
        if done[0] == filehash:
            return -1                          # hash 未变,跳过
        log(f"  {filename} hash 变化({done[0][:8]}→{filehash[:8]}),重导")
    elif done:
        # 留痕（2026-10-03 review F-GW-03）：强制重导必须**说出来** —— 尤其"hash 其实没变"
        # 这种最容易被静默吞掉的情形（旧实现里它连一行日志都没有，操作者以为已修好）。
        log(f"  {filename} 强制重导(--期):hash "
            f"{'未变' if done[0] == filehash else '变化'}"
            f"({done[0][:8]}→{filehash[:8]}),原 {done[1]:,} 行")
    t0 = time.time()
    zp = os.path.join(DOWNDIR, filename)
    # ── 期文件来源：**原始层优先** → `_state` 缓存 → 下载（2026-10-13 原始层接入） ──
    state, why = _ensure_state_zip(period, filename)
    if state == "fail":
        if _unavail_ok(period):                # 源不可得 ⇒ 记 unavailable，不计 fail
            log(f"  {filename} 源不可得（{_unavail_why(period)}）—— 记 unavailable，不计 fail")
            _mark_unavailable(con, filename, period, filehash)
            return 0
        log(f"  {filename} FAIL 期文件不可用（{why}）")
        _record_period(con, filename, period, filehash, "fail")
        return 0
    for attempt in range(3):
        try:
            if state == "download" or not (os.path.exists(zp) and os.path.getsize(zp) > 1024):
                Affair.fetch(downdir=DOWNDIR, filename=filename)
                if not (os.path.exists(zp) and os.path.getsize(zp) > 1024):
                    raise RuntimeError(f"下载后文件仍不存在/过小（{zp}）")
                payload = Path(zp).read_bytes()
                err = _land_raw(period, filename, payload, note="download")
                if err:
                    log(f"  ⚠ {filename} 原始层落盘失败（{err}）—— 已继续取数")
            df = parse_period_file(zp)
            break
        except Exception as e:
            state = "download"                 # 解析/校验失败 ⇒ 下一轮强制重下
            if attempt == 2:
                if _unavail_ok(period):        # 源不可得 ⇒ 记 unavailable，不计 fail
                    log(f"  {filename} 源不可得（{_unavail_why(period)}）—— 记 unavailable，不计 fail")
                    _mark_unavailable(con, filename, period, filehash)
                    return 0
                log(f"  {filename} FAIL {str(e)[:80]}")
                _record_period(con, filename, period, filehash, "fail")
                return 0
            log(f"  {filename} 重试 {attempt+1}/2: {str(e)[:60]}")
            if os.path.exists(zp):
                os.remove(zp)                  # 坏包删除重下
    if df is None or os.path.getsize(zp) < 1024:   # 预建空壳期文件(未到披露季)
        con.execute("INSERT INTO fin_import_log VALUES (?,?,?,?,?,now(),?)",
                    ("gpcw", filename, period, filehash or "", 0, "empty"))
        return 0
    # 🔴 空壳不覆盖（2026-11-19，DEF-20261119-01 配套）：源侧 `gpcw20260930.zip` 只有 **4 家**
    # （通达信自己发的空壳，zip 内 dat 9,408 B、头 max_count=4 —— 解析没错），而库里该期已是
    # 东财补过的 5,605 行（`落地\财务东财补期.py`）。这里若照旧 `DELETE+INSERT`，会把补好的
    # 全量换成 4 行，而台账写 `ok`、旧判据只判"期号存在" ⇒ **静默回退**、谁也发现不了。
    # 判据：源侧行数不到库内该期行数的一半，且库内 ≥ 1000 行 ⇒ 不写，台账记 `stub-kept`
    # （不算 `ok`：`status='ok'` 是回填/重建的权威口径，见 546/651/736 行的消费方式）。
    try:
        n_have = int(con.execute("SELECT COUNT(*) FROM src_gpcw WHERE period=?",
                                 [period]).fetchone()[0])
    except Exception:                              # noqa: BLE001
        n_have = 0
    if n_have >= 1000 and len(df) * 2 < n_have:
        log(f"  {filename}: 源侧只有 {len(df):,} 行（库内 {n_have:,} 行）"
            f" ⇒ **空壳不覆盖**，跳过写（补数走 落地\\财务东财补期.py）")
        con.execute("INSERT INTO fin_import_log VALUES (?,?,?,?,?,now(),?)",
                    ("gpcw", filename, period, filehash or "", len(df), "stub-kept"))
        return 0
    con.register("df_new", df)
    # 期文件新增科目列 → 自动扩表(原始层永丢不数据,字典层负责映射)
    tbl_cols = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='src_gpcw'").fetchall()}
    for c in [c for c in df.columns if c not in tbl_cols]:
        con.execute(f"ALTER TABLE src_gpcw ADD COLUMN {c} DOUBLE")
        log(f"  扩表:{c}(字典未映射,待人工锚定)")
    con.execute("BEGIN")
    con.execute("DELETE FROM src_gpcw WHERE period=?", [period])
    cols = ", ".join(df.columns)
    con.execute(f"INSERT INTO src_gpcw ({cols}) SELECT {cols} FROM df_new")
    con.execute("COMMIT")
    con.unregister("df_new")
    # 🔴 写后读回（DEF-20261026-32）：DuckLake 上「批量 INSERT 只落一部分」有前科
    # （已知陷阱 5：`executemany` 甚至能静默不落库）⇒ 原先"COMMIT 完就记 ok、rows=len(df)"
    # 等于**只信返回值**。这里回读该期实存行数，不符即抛 `WriteVerifyError`
    # （由 main() 的每期 try 捕获 → 记 fail → 整轮 rc≠0）；账本 `rows` 一律写**回读值**。
    n_back = commit_verified(con, "src_gpcw", where="period=?", where_params=[period],
                             expect=len(df), label=filename)
    con.execute("INSERT INTO fin_import_log VALUES (?,?,?,?,?,now(),?)",
                ("gpcw", filename, period, filehash or "", n_back, "ok"))
    # 🔴 事实层（DEF-20261110-62）：与入库**同一份 df**落 parquet —— 落盘失败**不阻断取数**，
    # 但必须显式告警（否则又会变成"日更绿、事实层冻着"的老病灶）。
    try:
        fr = write_period_fact(period, df, filename=filename, filehash=filehash or "")
        if not fr.get("skipped"):
            log(f"  事实层：{fr['rows']:,} 行 → {fr['path']}")
    except Exception as e:  # noqa: BLE001
        log(f"  ⚠ {filename} 事实层落盘失败（{str(e)[:120]}）—— 已继续，业务层不受影响")
    log(f"  {filename}: {n_back:,} 行（回读核对通过）,{time.time()-t0:.0f}s")
    return n_back


# ---------------------------------------------------------------- 事实层
# 🔴 DEF-20261110-62（2026-11-11）：三层铁律要求「原始层 → 事实层 → 业务层」，而财务域
# 此前只有「原始层 → 业务层（src_gpcw）」—— 事实层唯一写方是**已退役**的
# `财务数据落地.py`（走 tushare，凭据 2026-10-19 已死）⇒ `fact\income\2026.parquet`
# 冻在 2026-09-30，业务层**不可从事实层重建**，而日更链天天绿。
# 本段把每期 gpcw 的**清洗结果**（= 入库 src_gpcw 的同一份 df）落成事实层 parquet：
#   `FACT_ROOT/gpcw_src/<期>.parquet` + `<期>_meta.json`
# 存量期（2026-11-11 之前）没有事实层 —— 由 `--fact-backfill` 从业务层显式回填。
FACT_ON = True


def fact_period_path(period: str) -> Path:
    """事实层落点（单一真相）：`gpcw_src/<YYYYMMDD>.parquet`。"""
    return FACT_ROOT / "gpcw_src" / f"{period}.parquet"


def _fact_meta_path(p: Path) -> Path:
    return p.with_name(p.stem + "_meta.json")


def write_period_fact(period: str, df, *, filename: str, filehash: str,
                      source_kind: str = "raw",
                      source_detail: str | None = None,
                      note: str = "") -> dict:
    """把一期 gpcw 的清洗结果落成事实层 parquet（**原子落盘 + 写后回读**）。

    🔴 硬约束 3：不许直接写 `fact\\`，一律 `.parquet.tmp` → `os.replace`；
    `executemany`/复用业务层连接都不许（这里用独立 duckdb 连接，避免长事务挂在 lake 上）。
    """
    import duckdb as _dd

    if not FACT_ON:
        return {"skipped": True}
    # 🔴 `report_date` 统一成 DOUBLE（= 业务层 `fin.src_gpcw` 的列类型，2026-11-11 实测：
    #    原始层解析出 BIGINT、lake 是 DOUBLE）。类型不一致虽能隐式比较，但会让
    #    "事实层 → 业务层" 重建的 schema 对不齐（`DESCRIBE` 逐列比就红）。
    if "report_date" in getattr(df, "columns", ()):
        df = df.copy()
        df["report_date"] = df["report_date"].astype("float64")
    p = fact_period_path(period)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    con2 = _dd.connect()
    try:
        con2.register("_df_fact", df)
        cols = ", ".join(df.columns)
        con2.execute(f"COPY (SELECT {cols} FROM _df_fact) TO '{tmp.as_posix()}' (FORMAT parquet)")
        con2.unregister("_df_fact")
        n = int(con2.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()[0])
        if n != len(df):
            raise RuntimeError(f"事实层回读 {n} 行 ≠ 写入 {len(df)} 行（{filename}）")
    finally:
        con2.close()
    os.replace(tmp, p)
    meta = {
        "dataset": "gpcw_src", "period": period, "filename": filename,
        "rows": len(df), "source_md5": filehash or "",
        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        "source_kind": source_kind,
        "source_detail": source_detail or (f"raw:gpcw {filename}" if source_kind == "raw"
                                           else f"{source_kind}:{filename}"),
        "rebuildable": True, "columns": len(df.columns),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "tool_version": "财务免费源日更/1.0.0",
    }
    if note:
        meta["note"] = note
    _fact_meta_path(p).write_bytes(json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
    return {"rows": len(df), "path": str(p)}


def fact_periods() -> list[str]:
    """事实层现有的期（`--fact-coverage` / 重建用）。"""
    d = FACT_ROOT / "gpcw_src"
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.parquet") if p.is_file() and not p.name.endswith(".tmp"))


def fact_coverage(con=None) -> dict:
    """事实层 vs 业务层账本的期覆盖（`--fact-coverage`）。

    新增 `raw_periods` / `missing_fact_from_raw` / `missing_fact_lake_only`（2026-11-11，
    DEF-20261110-62 收尾）：**只有原始层有字节的期**才能真从源重建事实层；没有字节的期
    回填出来是业务层切片（`source_kind="lake_slice"`，对拍同义反复）—— 两条必须分开计数，
    不许把"拷贝"混进"可重建"。
    """
    have = fact_periods()
    raw = raw_period_entries()
    out = {"fact_dir": str(FACT_ROOT / "gpcw_src"), "fact_periods": len(have),
           "fact_min": have[0] if have else None, "fact_max": have[-1] if have else None,
           "raw_periods": len(raw)}
    if con is not None:
        ok = [r[0] for r in con.execute(
            "SELECT DISTINCT period FROM fin_import_log WHERE status='ok' AND source='gpcw' "
            "ORDER BY 1").fetchall()]
        miss = sorted(set(ok) - set(have))
        out.update({"lake_periods": len(ok), "missing_fact": len(miss),
                    "missing_fact_sample": miss[:10],
                    "missing_fact_from_raw": len([p for p in miss if p in raw]),
                    "missing_fact_lake_only": len([p for p in miss if p not in raw]),
                    "covered_pct": round(100.0 * (len(ok) - len(miss)) / len(ok), 2) if ok else None})
    return out


def raw_period_entries() -> dict:
    """原始层里可读的 gpcw 期 → ident（`gpcw<期>`）。只扫索引，不读字节。"""
    import 原始层 as RAW
    try:
        ents = RAW.list_entries(RAW_DOMAIN)
    except Exception as e:                                            # noqa: BLE001
        log(f"  ⚠ 原始层索引不可读：{type(e).__name__}: {e}（按 0 期处理）")
        return {}
    out = {}
    for r in ents:
        ident = str(r.get("ident") or r.get("key") or "").lstrip("/")
        if not ident.startswith("gpcw"):
            continue
        per = ident[len("gpcw"):].split(".")[0]
        if per.isdigit() and len(per) == 8:
            out[per] = ident
    return dict(sorted(out.items()))


def _parse_raw_period(period: str, ident: str):
    r"""原始层字节 → 临时 zip → `parse_period_file`。返回 `(df, md5hex, nbytes)` 或 None。

    🔴 只把临时 zip 写进系统临时目录（读完即删），**不碰** `_state\财务\gpcw` 缓存、
    也不写原始层 —— 回填是只读源 + 只写事实层。
    """
    import tempfile

    import 原始层 as RAW
    raw_bytes = RAW.read(RAW_DOMAIN, period, ident)
    if not raw_bytes:
        return None
    with tempfile.TemporaryDirectory(prefix="gpcw_raw_") as td:
        zp = Path(td) / f"gpcw{period}.zip"
        zp.write_bytes(raw_bytes)
        if not _zip_ok(zp):
            return None
        df = parse_period_file(str(zp))
        if df is None or len(df) == 0:
            return None
        return df, hashlib.md5(raw_bytes).hexdigest(), len(raw_bytes)


def backfill_fact(con, *, from_raw: bool = True, force: bool = False) -> dict:
    """回填事实层：**优先从原始层真重建**，原始层确实没有字节的期才退化为业务层切片。

    为什么要分两条路（三层架构口径）：事实层 = 源字节的清洗结果。若一律从 `src_gpcw`
    切，事实层就是业务层的复印件 ⇒ `业务层重建.py --domain fin` 的"逐值 0 差异"变成
    同义反复，等于把判据废掉。所以：
    - 原始层有 `gpcw<期>.gz` ⇒ 解压解析 ⇒ `source_kind="raw"`（真·可重建）；
    - 没有字节 ⇒ 业务层切片 ⇒ `source_kind="lake_slice"` + `note` 写明"不是从源重建"，
      并在 `--fact-coverage` / 报告里与前者分开计数。

    幂等：事实层已存在该期即跳过。`from_raw=False` = 强制全走业务层切片（诊断用）；
    `force=True` = **已有的期也重写**（`--fact-force`，用于修掉历史上写坏的期文件：
    原始层字节就是正本，重写不丢数据）。
    """
    have = set(fact_periods())
    raw = raw_period_entries() if from_raw else {}
    lake = [r[0] for r in con.execute(
        "SELECT DISTINCT period FROM src_gpcw WHERE period IS NOT NULL ORDER BY 1").fetchall()]
    lake_set = set(lake)
    st = {"periods": len(set(lake) | set(raw)), "written": 0, "skipped": 0, "rows": 0,
          "from_raw": 0, "from_lake": 0, "raw_bad": 0, "raw_bad_sample": [],
          "no_lake": 0, "rewritten": 0}
    for p in sorted(set(lake) | set(raw)):
        if p in have and not force:
            st["skipped"] += 1
            continue
        if p not in lake_set:
            # 原始层有、业务层没有的期：**不回填**。事实层是"业务层的原料"，多出来的期
            # 会让 `业务层重建 --domain fin` 在业务层侧找不到对手（19891231 实测 1 行空表）。
            st["no_lake"] += 1
            continue
        if from_raw and p in raw:
            try:
                got = _parse_raw_period(p, raw[p])
            except Exception as e:                                    # noqa: BLE001
                got = None
                if len(st["raw_bad_sample"]) < 5:
                    st["raw_bad_sample"].append(f"{p}:{type(e).__name__}:{str(e)[:60]}")
            if got:
                df, md5hex, nbytes = got
                write_period_fact(p, df, filename=f"gpcw{p}.zip", filehash=md5hex,
                                  source_kind="raw",
                                  source_detail=f"raw:gpcw gpcw{p}.zip（{nbytes:,} B）")
                st["from_raw"] += 1
                st["written"] += 1
                st["rewritten"] += int(p in have)
                st["rows"] += len(df)
                continue
            st["raw_bad"] += 1
            if len(st["raw_bad_sample"]) < 8:
                st["raw_bad_sample"].append(f"{p}:{'原始层字节不可解析' if p in raw else '无字节'}")
        df = con.execute("SELECT * FROM src_gpcw WHERE period = ?", [p]).fetch_df()
        md5 = con.execute("SELECT md5 FROM fin_import_log WHERE period=? AND status='ok' "
                          "ORDER BY imported_at DESC LIMIT 1", [p]).fetchone()
        write_period_fact(p, df, filename=f"gpcw{p}.zip", filehash=(md5[0] if md5 else ""),
                          source_kind="lake_slice",
                          source_detail="lake:fin.src_gpcw",
                          note="原始层无字节 ⇒ 从业务层切片；不能用于论证业务层可从事实层重建")
        st["from_lake"] += 1
        st["written"] += 1
        st["rewritten"] += int(p in have)
        st["rows"] += len(df)
    return st


def rebuild_core_view(con):
    """按 dic_gpcw_item(verified) 重建 v_gpcw_core:核心科目命名视图"""
    rows = con.execute("""
        SELECT colidx, tsh_table, tsh_field FROM dic_gpcw_item
        WHERE verified AND tsh_field IS NOT NULL ORDER BY colidx""").fetchall()
    cols = ", ".join(f"c{ci:03d} AS {t}_{f}" for ci, t, f in rows)
    con.execute(f"""
        CREATE OR REPLACE VIEW v_gpcw_core AS
        SELECT period, code, ts_code, report_date{"," if cols else ""}{cols}
        FROM src_gpcw""")
    log(f"v_gpcw_core 重建:{len(rows)} 个已验证科目")


def dry_run(argv) -> int:
    r"""`--dry-run`：**只读**算计划后 rc=0（不下载、不写 lake、不写原始层、不落任何文件）。

    🔴 短路点：真跑的第一笔写是 `lake_attach(con, "fin", ..., ro=False)`（写挂载 + 自动 USE）
    之后的 `CREATE TABLE`/`ALTER TABLE`/`DELETE+INSERT src_gpcw` 与 `fin_import_log` 记账；
    更早还有 `原始层.write` 与 `_state\财务\gpcw\` 缓存落盘。这里只开**只读**挂载读账本。

    计划 = 「账本现状 × 源声明 hash」推出的每期动作（新增/重导/跳过/源不可得），与真跑的
    `import_period` 判据同源；源清单（`Affair.files()`，一次 TCP 只读调用）取不到时**显式降级**
    为"只按账本说哪些期还没有 ok"（不许假装算出了 hash 差）。

    口径 = `工作区\CLI升级_20261020\dry_run矩阵.md` §4；判据 = `质检\CLI体检.py` 的 W11。
    """
    import duckdb
    as_json = "--json" in argv
    out_dir = ""
    if "--out" in argv:
        try:
            out_dir = argv[argv.index("--out") + 1]
        except IndexError:
            print("bad_args: --out 需要一个目录参数", file=sys.stderr)
            return 2
    rebuild_only = "--重建视图" in argv
    plan = {"lake": "fin", "out": out_dir or None, "mode": "rebuild_view" if rebuild_only else "daily",
            "ledger_ok_files": None, "ledger_rows": None, "src_gpcw_rows": None,
            "src_list": None, "src_error": "", "actions": {},
            "periods": {"import": [], "reimport": [], "forced": [], "skip": [],
                        "unavailable_registered": []},
            "view_cols": None, "raw_domain": RAW_DOMAIN, "cache_dir": DOWNDIR}

    con = duckdb.connect()
    con.execute("SET threads=2")
    try:
        # 真跑在 `--out` 时挂的是**新建的临时 lake**；计划的"现状"一律读**生产 fin**（只读）
        lake_attach(con, "fin", alias="fin2", ro=True, use=True)   # 🔴 只读
        rows = con.execute("""
            SELECT filename, status, COALESCE(md5, ''), rows
            FROM fin_import_log WHERE source = 'gpcw'
            ORDER BY imported_at DESC""").fetchall()
        last_ok, last_fail = {}, {}
        for fn, stt, md5, nrows in rows:
            if stt == "ok" and fn not in last_ok:
                last_ok[fn] = md5
            if stt == "fail" and fn not in last_fail:
                last_fail[fn] = md5
        plan["ledger_rows"] = len(rows)
        plan["ledger_ok_files"] = len(last_ok)
        try:
            plan["src_gpcw_rows"] = int(
                con.execute("SELECT count(*) FROM src_gpcw").fetchone()[0])
        except Exception:                                      # noqa: BLE001
            plan["src_gpcw_rows"] = None
        if rebuild_only:
            try:
                plan["view_cols"] = int(con.execute(
                    "SELECT count(*) FROM dic_gpcw_item "
                    "WHERE verified AND tsh_field IS NOT NULL").fetchone()[0])
            except Exception:                                  # noqa: BLE001
                plan["view_cols"] = None
    finally:
        con.close()

    if not rebuild_only:
        forced = set()
        if "--期" in argv:
            try:
                forced = set(argv[argv.index("--期") + 1].split(","))
            except IndexError:
                print("bad_args: --期 需要一个逗号分隔的期号", file=sys.stderr)
                return 2
        try:
            from mootdx.affair import Affair
            files = [f for f in Affair.files() if str(f.get("filename", "")).startswith("gpcw")]
            plan["src_list"] = len(files)
        except Exception as e:                                 # noqa: BLE001
            files = []
            plan["src_error"] = f"{type(e).__name__}: {str(e)[:80]}"
        if files:
            todo = files if not forced else [
                f for f in files if _period_of(f["filename"]) in forced]
            if "--期" in argv and not forced:
                todo = []
            for f in todo:
                fn, h = f["filename"], str(f.get("hash", "") or "")
                p = _period_of(fn)
                if p in forced:                      # `--期` 记的是**期号**，不是文件名
                    plan["periods"]["forced"].append(p)
                elif fn in last_ok and last_ok[fn] == h:
                    plan["periods"]["skip"].append(p)
                elif fn in last_ok:
                    plan["periods"]["reimport"].append(p)
                else:
                    plan["periods"]["import"].append(p)
                if _is_source_unavailable(p) and not "--force-unavailable" in argv:
                    plan["periods"]["unavailable_registered"].append(p)
            for k in plan["periods"]:
                plan["periods"][k].sort()
        else:
            # 源清单不可得 ⇒ 只按账本给"还没有 ok 记录的期"（不能假算 hash 差）
            miss = sorted({fn.replace("gpcw", "").replace(".zip", "")
                           for fn in last_fail if fn not in last_ok})
            plan["periods"]["import"] = miss if not forced else sorted(forced)
            plan["periods"]["unavailable_registered"] = [
                p for p in plan["periods"]["import"] if _is_source_unavailable(p)]

    n_write = 0
    if not rebuild_only:
        for k in ("import", "reimport", "forced"):
            n_write += len(plan["periods"][k])

    if as_json:
        # 2026-12-01（DEF-20261110-37）：走共享层正本 `_cli.emit_envelope`（成功态**逐字节等价**）。
        from _cli import emit_envelope                              # noqa: PLC0415
        emit_envelope("财务免费源日更 --dry-run", True,
                      data=dict(plan, dry_run=True, periods_to_write=n_write),
                      ensure_ascii=False)
        return 0

    print("== 财务免费源日更 --dry-run（只出计划：不下载 / 不写库 / 不写原始层 / 不落文件）==")
    print("  目标库：fin（本次只读挂载；真跑是 ro=False 写挂载%s）"
          % (f" + --out {out_dir} 新建临时 lake" if out_dir else ""))
    print("  账本 fin_import_log：%s 条（%s 个期文件有 ok 记录）· src_gpcw 现状 %s 行"
          % (f"{plan['ledger_rows']:,}", f"{plan['ledger_ok_files']:,}",
             "（表不存在）" if plan["src_gpcw_rows"] is None else f"{plan['src_gpcw_rows']:,}"))
    if rebuild_only:
        print("  模式：--重建视图（只重建 v_gpcw_core，不动 src_gpcw / 账本）")
        print("  真跑会：CREATE OR REPLACE VIEW v_gpcw_core ← dic_gpcw_item 已验证科目 %s 个"
              % ("（读不到 dic_gpcw_item）" if plan["view_cols"] is None else plan["view_cols"]))
        print("  不写：src_gpcw / fin_import_log；不下载；不落任何文件")
        return 0
    print("  模式：%s ｜ 源清单（Affair.files）：%s"
          % ("--期 强制重导" if "--期" in argv else ("--回填 全量" if "--回填" in argv else "日更(hash 比对)"),
             f"{plan['src_list']} 个期文件" if plan["src_list"] is not None
             else f"**取不到**（{plan['src_error']}）⇒ 以下按账本降级给出"))
    print("  将写：fin.src_gpcw（逐期 DELETE+INSERT）· fin.fin_import_log（每期 1 行）"
          "· v_gpcw_core 视图（有导入时重建）")
    print("  原始层：D:/A-data/raw/gpcw/<报告期>/gpcw<期>.gz（新下载或复用时落源原样字节）")
    print("  缓存：%s\\<filename>（双写观察期；真跑会写）" % plan["cache_dir"])
    print("  需重导 %d 期：新增 %d / hash 变化 %d / --期 强制 %d"
          % (n_write, len(plan["periods"]["import"]), len(plan["periods"]["reimport"]),
             len(plan["periods"]["forced"])))
    for k, label in (("forced", "--期 强制"), ("reimport", "hash 变化"), ("import", "新增")):
        if plan["periods"][k]:
            _p = plan["periods"][k]
            print("    %-9s %s%s" % (label, "、".join(_p[:10]), "…" if len(_p) > 10 else ""))
    print("  hash 未变跳过 %d 期（账本已有同 hash 的 ok 记录）" % len(plan["periods"]["skip"]))
    if plan["periods"]["unavailable_registered"]:
        _u = plan["periods"]["unavailable_registered"]
        print("  源不可得登记 %d 期（会重试；失败/空包记 unavailable，**不计 rc**）：%s%s"
              % (len(_u), "、".join(_u[:8]), "…" if len(_u) > 8 else ""))
    print("  不写：不下载、不落原始层/缓存、不碰 src_gpcw 与账本既有行")
    return 0


def main() -> int:
    import duckdb
    global FORCE_UNAVAILABLE
    if "--self-test" in sys.argv:
        return _self_test()
    if "--force-unavailable" in sys.argv:
        FORCE_UNAVAILABLE = True
        log("源不可得登记：**已忽略**（--force-unavailable，源若补档可借此重试）")
    if "--no-raw" in sys.argv:
        set_raw(False)
        log(f"原始层:关闭（{raw_state()}）")
    # ── 事实层（DEF-20261110-62）：覆盖读数 / 存量回填 ─────────────────────
    #   两者都**显式点名才跑**，不进日更默认路径；`--fact-backfill` 只写事实层、不碰业务层。
    if "--fact-coverage" in sys.argv:
        _c = duckdb.connect()
        try:
            lake_attach(_c, "fin", alias="fin2", ro=True, use=True)
            cov = fact_coverage(_c)
        finally:
            _c.close()
        from _cli import emit_envelope      # 共享层正本（门禁「跨域写登记」D3）
        emit_envelope("财务免费源日更", True, cov)
        return 0
    if "--fact-backfill" in sys.argv:
        _from_raw = "--fact-from-lake" not in sys.argv
        _force = "--fact-force" in sys.argv
        _c = duckdb.connect()
        try:
            lake_attach(_c, "fin", alias="fin2", ro=True, use=True)
            res = backfill_fact(_c, from_raw=_from_raw, force=_force)
        finally:
            _c.close()
        log(f"事实层回填：{res['periods']} 期候选（写 {res['written']} / 跳过 {res['skipped']}，"
            f"{res['rows']:,} 行）｜从原始层 {res['from_raw']} 期 / 业务层切片 {res['from_lake']} 期"
            f"｜原始层解析失败 {res['raw_bad']} 期 / 回填重写 {res['rewritten']} 期"
            f" / 原始层有而业务层无（不回填）{res['no_lake']} 期"
            + (f"（样例 {res['raw_bad_sample']}）" if res.get("raw_bad_sample") else ""))
        from _cli import emit_envelope      # 共享层正本（门禁「跨域写登记」D3）
        emit_envelope("财务免费源日更", True, {"backfill": res})
        return 0

    # 🔴 `--dry-run` 短路（2026-10-21 批 C）：必须落在**第一次写入之前** ——
    #    真跑的写从 `lake_attach(ro=False)` 的写挂载 + 逐期 DELETE+INSERT src_gpcw /
    #    fin_import_log，以及 `原始层.write`、`_state\财务\gpcw` 缓存落盘开始。
    #    这里连 duckdb 的**写挂载都不建**，只开只读账本 + 一次源清单（TCP 只读）算计划。
    if "--dry-run" in sys.argv:
        return dry_run(sys.argv)

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    # 🔴 `--out <dir>`（2026-10-18 加）：把本步的产物 **`src_gpcw`（+ `fin_import_log` / `v_gpcw_core`）**
    #   物化到**别处**的 DuckLake 目录，供 J3「业务层可从原始层+事实层重建」的逐值对拍用（不覆盖生产库）。
    #   这是 `fin` 域重建的**第一步**；第二步 `财务时点事件落地.py --out` 物化两张事件表
    #   （`fin_ttm_ev` / `fin_share_ev`）—— 注意它读的 `tsh_*` 九表是 **tushare 死通道遗留、
    #   不可重建**（`财务库DDL.py::LEGACY_TSH`），不由本步 `--out` 产物生成。
    #   不传 ⇒ 与改前逐字节相同（照旧写 `ducklake_fin`）。
    _out = None
    if "--out" in sys.argv:
        try:
            _out = sys.argv[sys.argv.index("--out") + 1]
        except IndexError:
            print("bad_args: --out 需要一个目录参数", file=sys.stderr)
            return 2
    if _out:
        from pathlib import Path as _Path
        _o = _Path(_out)
        lake_attach(con, "fin", alias="fin2", ro=False, create=True,
                    catalog_override=_o / "catalog.db", data_override=_o / "data")
        log(f"[--out] 物化到临时 lake：{_o}（不碰生产 ducklake_fin）")
    else:
        lake_attach(con, "fin", alias="fin2", ro=False)  # 写方：自动 USE fin2

    def emit(ok, data=None, code="", msg=""):
        # 2026-12-01（DEF-20261110-37）：改走共享层正本 `_cli.emit_envelope` ——
        # 「JSON envelope」只许一份实现；失败路径按契约 §1.A 补 `error{code,message}` + 扁平 `code`/`msg`。
        # ⚠️ 口径变化（已记单）：本脚本两处调用会在 ok=False 时**带 data**（`--重建视图` 的 rc 汇总、
        # 逐期失败汇总）——旧私有副本把该 dict 塞进 `error` 键，现在按共享实现归位到 `data`
        # （`error` 只装 code/message）。消费方若按 `error` 读读数需改读 `data`。
        # `ensure_ascii=True` 与旧形态一致。
        if "--json" not in sys.argv:
            return
        from _cli import emit_envelope                              # noqa: PLC0415
        emit_envelope("财务免费源日更", ok, data=data, code=code, msg=msg, ensure_ascii=True)

    if "--重建视图" in sys.argv:
        rebuild_core_view(con)                 # fin 库内的 v_gpcw_core
        con.close()
        # 🔴 2026-10-26（DEF-20261026-39）：**九张财务事实表 → biz 视图**的重铸也在这里。
        # 原先唯一入口是 `财务数据落地.py::register_views()`，而那个脚本在**链外**且
        # tushare 凭据双死 ⇒ 视图年列表冻结、新一年文件永远读不到、无人能重铸。
        # 现在挂到**在役链**（本脚本的 --重建视图）上，且视图改**目录扫描**（新文件自动可见）。
        _fv_rc = 0
        _fv_info: dict = {}
        try:
            import importlib.util as _ilu
            from pathlib import Path as _P
            _p = str(_P(__file__).with_name("财务视图重铸.py"))
            _sp = _ilu.spec_from_file_location("_fv_chain", _p)
            _fv = _ilu.module_from_spec(_sp)
            _sp.loader.exec_module(_fv)
            # 🔴 `apply()` 返回 `(rc, info)` 元组 ⇒ 必须先压成 rc（见 `_view_rc_of` 的病灶段）
            _fv_out = _fv.apply()
            _fv_rc = _view_rc_of(_fv_out)
            _fv_info = (_fv_out[1] if isinstance(_fv_out, tuple) and len(_fv_out) > 1 else {})
        except Exception as _e:                                     # noqa: BLE001
            log(f"[视图] 九表目录扫描视图重铸失败：{type(_e).__name__}: {str(_e)[:160]}")
            _fv_rc = 1
        # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
        notify_backup()
        emit(_fv_rc == 0, {"mode": "rebuild_view", "fact_views_rc": _fv_rc,
                           "fact_views": _fv_info})
        return 0 if _fv_rc == 0 else 1

    from mootdx.affair import Affair

    # 清单:一次 TCP 调用拿全部期文件 filename+hash
    t0 = time.time()
    files = [f for f in Affair.files()
             if str(f.get("filename", "")).startswith("gpcw")]
    log(f"清单 {len(files)} 个期文件,{time.time()-t0:.1f}s")

    # 🔴 `--期` = **强制重导**（docstring 的承诺，2026-10-03 review F-GW-03 修）：
    # 原先 `force` 只落在 `import_period` 的形参/判据上、main() **从不传** ⇒ hash 未变即
    # `return -1` 跳过、rc=0 —— 文档化的修复入口是**静默 no-op**（源把老期文件重打包更正后
    # 想重导时，带不带 `--期` 行为逐字节相同）。这里把 force 显式传下去并记名留痕。
    forced = set()
    if "--期" in sys.argv:
        want = set(sys.argv[sys.argv.index("--期") + 1].split(","))
        todo = [f for f in files
                if f["filename"].replace("gpcw", "").replace(".zip", "") in want]
        forced = {f["filename"] for f in todo}
        log(f"--期 强制重导 {len(todo)} 个期文件(hash 判据被显式覆盖)")
    elif "--回填" in sys.argv:
        todo = files                        # 全部(hash 已变的自动跳过 → 断点续跑)
    else:
        todo = files                        # 日更同全量比对,hash 拦截重复导入

    log(f"待处理 {len(todo)} 个(hash 未变的自动跳过)")
    n_new, n_skip, n_fail = 0, 0, 0
    n_forced = 0
    n_vfail = 0                     # 写后读回不符的期数（DEF-20261026-32）
    for i, f in enumerate(todo, 1):
        # 写后读回不符 ⇒ 记该期 fail 并继续（**不**中止整条链），整轮由 fail_total 决定 rc≠0
        try:
            r = import_period(con, f["filename"], f.get("hash", ""),
                              force=f["filename"] in forced)
        except WriteVerifyError as e:
            _per = f["filename"].replace("gpcw", "").replace(".zip", "")
            log(f"  ⛔ {f['filename']} 写后读回不符 ⇒ 记 fail：{str(e)[:180]}")
            _record_period(con, f["filename"], _per, f.get("hash", "") or "", "fail")
            n_vfail += 1
            r = None
        if r is None:
            pass                                # 已记 fail，不并入 n_new
        elif r < 0:
            n_skip += 1
        else:
            n_new += 1
            if f["filename"] in forced:
                n_forced += 1
        if i % 20 == 0:
            log(f"  进度 {i}/{len(todo)}(导入 {n_new} 跳过 {n_skip} 读回不符 {n_vfail})")
    fail_total = con.execute(
        "SELECT COUNT(*) FROM fin_import_log WHERE status='fail'").fetchone()[0]
    unavail_total = con.execute(
        "SELECT COUNT(*) FROM fin_import_log WHERE status='unavailable'").fetchone()[0]
    log(f"完成:导入 {n_new} 个(其中强制重导 {n_forced} 个、**写后读回不符 {n_vfail} 个**),"
        f"hash 跳过 {n_skip} 个(累计 fail {fail_total} 期待补；"
        f"源不可得 {unavail_total} 已登记、**不计失败**)")
    log(f"原始层 gpcw:新增 {RAW_STAT['new']} / 内容变化 {RAW_STAT['changed']} / "
        f"命中复用 {RAW_STAT['reuse']} / 坏包重下 {RAW_STAT['bad']}"
        f"（开关 {raw_state()}）")

    if n_new > 0:
        rebuild_core_view(con)
        n = con.execute("SELECT COUNT(*) FROM src_gpcw").fetchone()[0]
        p = con.execute("SELECT COUNT(DISTINCT period) FROM src_gpcw").fetchone()[0]
        log(f"src_gpcw 现状:{n:,} 行 / {p} 期")
    con.close()
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    emit(not fail_total, {
        "mode": "rebuild_view" if "--重建视图" in sys.argv else "daily",
        "imported": n_new, "skipped": n_skip, "fail_total": fail_total,
        "write_verify_failed": n_vfail,
        "unavailable_total": unavail_total,
        # 留痕（F-GW-03）：强制重导的计数与清单 —— 机器接口也要能看见"这次是强制重导"
        "forced": n_forced, "forced_files": sorted(forced),
        "raw": dict(RAW_STAT), "raw_state": raw_state(),
        "elapsed_s": round(time.time() - t0),
    }, code="period_fail",
        msg=f"累计 {fail_total} 个期文件 fail(重跑本脚本或排查网络)")
    return _rc_of(fail_total, unavail_total)


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--期', '--out'), command='财务免费源日更',
                allow_positional=False)
    sys.exit(_LOG.run(main))
