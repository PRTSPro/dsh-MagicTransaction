# -*- coding: utf-8 -*-
r"""落地脚本离线回归（2026-10-03 全项目深度 review 修复批次新增）

**为什么单开这个脚本**：`scripts\v2\落地\` 的拉取/落地脚本此前**没有任何自动化用例** ——
T1~T10 查的是"库里的数据对不对"，而这些脚本的 bug 表现为"库里少了一部分数据、
状态文件却说成功"，T1~T10 结构性看不到（review C-1 实测：窗口 503 行只存 304，
状态照常推进、日志照打成功）。

覆盖范围：**不联网**就能复现的不变量（数据源用 mock 注入）。全部走内存 DuckDB，秒级，
可挂门禁。每条用例名带审查 ID，对应一次实测过的真 bug。

新增用例的两条纪律（见 .agents\skills\deep-review\references\修复批次.md）：
  ① 修前必须 FAILED（"给测试验牙"）——不能只在修后跑一遍就收；
  ② 判据本身要自证：故意造一次违反，确认它真会红（假绿比没有测试更糟）。
"""
_KNOWN_FLAGS = ("--json",)   # CLI 参数白名单（2026-09-30 审计 P0-2）

import importlib.util
import sys
from pathlib import Path

from _common import emit_verdict, out

ROOT = Path(r"E:\A-data")
LANDING = ROOT / "scripts" / "v2" / "落地"
QC = Path(__file__).resolve().parent          # 本文件所在目录 = scripts\v2\质检


def _load(name: str, path: Path):
    """按路径加载中文名脚本（不能 import，走 importlib）"""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _row(code: str, ann_date: str, title: str, suffix: str = "SZ") -> dict:
    return {"sec_code": code, "ts_code": f"{code}.{suffix}",
            "ann_date": ann_date, "title": title, "pdf": ""}


# ---------------------------------------------------------------- C-1
def case_C1_ann_disclosure_multi_keyword() -> list:
    """C-1：ann_disclosure 由 4 个关键词共写，同一窗口的事件必须全都留下。

    修前症状：merge() 是「删整窗 + 只插本关键词」，逐关键词调用互相覆盖
    （实测窗口 20260715~20260731：状态文件声明 503、库内实存 304），
    且状态文件照常推进 ⇒ 丢失不可自愈。此处用 2 个关键词（半年报 2 行 + 年报 1 行）
    mock 复现同一结构：旧实现只剩字典序最后的「年度报告」那 1 行。
    """
    import duckdb
    mod = _load("ggl_c1", LANDING / "财务公告流.py")
    fake = {
        "业绩预告": [], "业绩快报": [],
        "第一季度报告": [], "第三季度报告": [],
        "半年度报告": [_row("000001", "20260720", "2026年半年度报告"),
                       _row("000002", "20260721", "2026年半年度报告")],
        "年度报告": [_row("000003", "20260722", "2025年年度报告")],
    }
    con = duckdb.connect()
    con.execute("SET threads=2")
    for t, ddl in mod.TABLE_DDL.items():
        con.execute(f"CREATE TABLE {t} {ddl}")
    orig = mod.fetch_keyword
    mod.fetch_keyword = lambda kw, ws, we: fake.get(kw, [])
    try:
        counts = mod.run_window(con, "20260715", "20260731")
    finally:
        mod.fetch_keyword = orig
    n_db = con.execute("SELECT COUNT(*) FROM ann_disclosure").fetchone()[0]
    types = sorted(r[0] for r in con.execute(
        "SELECT DISTINCT report_type FROM ann_disclosure").fetchall())
    con.close()
    return [
        ("C-1 ann_disclosure 声明写入 == 库内实存",
         counts.get("ann_disclosure") == 3 and n_db == 3,
         f"counts={counts.get('ann_disclosure')} 库内={n_db}（期望 3=3；旧实现库内=1）"),
        ("C-1 半年报与年报两类都在",
         types == ["半年报", "年报"],
         f"report_type={types}（期望 ['半年报','年报']）"),
    ]


def case_C1_merge_readback_guard() -> list:
    """C-1b：判据自证 —— 写后读回不符时必须抛错（fail-closed），不许静默 rc=0。

    用一个"INSERT 静默不落库"的假连接模拟：SELECT COUNT(*) 恒返回 0。
    若 merge() 里没有读回核对，这里就不会抛错 —— 判据本身即被证伪。
    """
    import pandas as pd
    mod = _load("ggl_c1b", LANDING / "财务公告流.py")

    class _Res:
        def __init__(self, v):
            self.v = v

        def fetchone(self):
            return (self.v,)

    class _SilentCon:
        """只实现 merge 需要的接口；SELECT COUNT(*) 恒 0（假装一行都没写上）"""

        def register(self, name, df):
            self.df = df

        def unregister(self, name):
            pass

        def execute(self, sql, params=None):
            return _Res(0)

    df = pd.DataFrame([{"ts_code": "000001.SZ", "ann_date": "20260720",
                        "end_date": "20260630", "ftype": "预增", "is_correction": False,
                        "title": "2026年半年度业绩预告", "pdf": "", "fetched_at": "x"}])
    raised = ""
    try:
        mod.merge(_SilentCon(), "ann_forecast", df, "20260701", "20260731")
    except RuntimeError as e:
        raised = str(e)
    except Exception as e:                                   # noqa: BLE001
        raised = f"{type(e).__name__}: {e}"
    return [
        ("C-1b 写后读回不符必须抛错（判据自证）",
         raised.startswith("ann_forecast 窗口") and "写后核对不符" in raised,
         f"raised={raised[:80]!r}（期望 RuntimeError 写后核对不符）"),
    ]


# ---------------------------------------------------------------- QC-02
def _mk_parquet(path: Path, rows: list) -> None:
    """写一个小号事实层 parquet（列契约同 parquet_v2\\1min：ts_code/trade_time/OHLC/vol/amount）"""
    import pyarrow as pa
    import pyarrow.parquet as pq
    path.parent.mkdir(parents=True, exist_ok=True)
    n = len(rows)
    pq.write_table(pa.table({
        "ts_code": pa.array([r[0] for r in rows], type=pa.string()),
        "trade_time": pa.array([r[1] for r in rows], type=pa.timestamp("us")),
        "open": pa.array([1.0] * n, pa.float64()),
        "high": pa.array([1.0] * n, pa.float64()),
        "low": pa.array([1.0] * n, pa.float64()),
        "close": pa.array([1.0] * n, pa.float64()),
        "vol": pa.array([1] * n, pa.int64()),
        "amount": pa.array([1.0] * n, pa.float64()),
    }), path)


def _t2_tree(tmp: Path) -> None:
    """合成事实层树（V1_LAST=2026-09-16 的边界态）：

      2026-08/data.parquet       2 行（更早的归档月 → 不计新增）
      2026-09/data.parquet       5 行（09-16 ×2 落 v1 基准，09-17 ×3 算新增 → tail）
      2026-09/2026-09-17.parquet 3 行（日文件晚于冻结日 → 全计）
      2026-10/2026-10-09.parquet 5 行（月 > 冻结月 → 全计）
    合计 15 行，其中 4 行落在冻结日及之前（= 用例里 patch 的 V1_ROWS）。
    """
    import datetime as dt
    d = dt.datetime
    _mk_parquet(tmp / "parquet_v2/1min/2026-08/data.parquet",
                [("000001.SZ", d(2026, 8, 10, 9, 31))] * 2)
    _mk_parquet(tmp / "parquet_v2/1min/2026-09/data.parquet",
                [("000001.SZ", d(2026, 9, 16, 9, 31))] * 2
                + [("000001.SZ", d(2026, 9, 17, 9, 31))] * 3)
    _mk_parquet(tmp / "parquet_v2/1min/2026-09/2026-09-17.parquet",
                [("000001.SZ", d(2026, 9, 17, 9, 31))] * 3)
    _mk_parquet(tmp / "parquet_v2/1min/2026-10/2026-10-09.parquet",
                [("000001.SZ", d(2026, 10, 9, 9, 31))] * 5)


def _t2_run(mod, tmp: Path):
    """在合成树上跑 t2.main()（隔离 V2/V2_GLOB/V1_* 常量）；返回 (verdict, notes, 输出)"""
    import contextlib
    import io
    saved = (mod.V2, mod.V2_GLOB, mod.V1_ROWS, mod.V1_LAST)
    mod.V2 = tmp / "parquet_v2"
    mod.V2_GLOB = (tmp / "parquet_v2" / "1min").as_posix() + "/**/*.parquet"
    mod.V1_ROWS = 4                     # 合成树里落在冻结日(2026-09-16)及之前的行数
    mod.V1_LAST = "2026-09-16"
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            verdict, notes = mod.main()
    finally:
        mod.V2, mod.V2_GLOB, mod.V1_ROWS, mod.V1_LAST = saved
    return verdict, notes, buf.getvalue()


def case_QC02_archive_month_tail() -> list:
    """QC-02：`extra` 只数现存日文件 ⇒ 归档成月包后残差恒正、必假 FAIL。

    实测：2026-09 归档为 data.parquet 后（archive-month 会删掉该月日文件），
    `Path(r).name > '2026-09'` 不再成立 ⇒ 冻结日(2026-09-16)之后的 9 个交易日
    **11,455,354 行**不再计入 extra（v2 实际 3,541,222,637 行不变）⇒ 残差恒 +11,455,354；
    而归档是"次月首个交易日"的固定配方 ⇒ **下一次归档后 T2 必假 FAIL**。
    """
    import datetime as dt
    import shutil
    import tempfile
    mod = _load("t2_qc02", QC / "t2_全量对账.py")
    tmp = Path(tempfile.mkdtemp(prefix="t2_qc02_"))
    res = []
    try:
        _t2_tree(tmp)
        verdict, notes, text = _t2_run(mod, tmp)
        extra = next((l.strip() for l in text.splitlines() if "新增" in l), "")
        diff = next((l.strip() for l in text.splitlines() if "差异" in l), "")
        res.append(("QC-02 归档月跨冻结边界：残差为 0",
                    verdict == "PASS",
                    f"verdict={verdict} | {extra} | {diff}"
                    f"（修前 新增=8 行、残差 +3：2026-09 月包里 09-17 的 3 行被漏计）"))
        cover = {("2026-08", "data.parquet"): "none",
                 ("2026-09", "data.parquet"): "tail",
                 ("2026-10", "data.parquet"): "all",
                 ("2026-09", "2026-09-16.parquet"): "none",
                 ("2026-09", "2026-09-17.parquet"): "all",
                 ("2026-10", "2026-10-09.parquet"): "all",
                 ("_fails", "2026-10-09.parquet"): "none",
                 ("2026-09", "data.parquet.tmp"): "none",
                 ("2026-09", "2026-09-17.parquet.tmp"): "none"}
        try:
            got = {k: mod.file_cover(k[0], k[1], "2026-09-16") for k in cover}
            bad = {k: got[k] for k in cover if cover[k] != got[k]}
            detail = f"不符={bad or '无'}"
        except Exception as e:                                   # noqa: BLE001
            bad = {"file_cover": f"{type(e).__name__}: {e}"}
            detail = f"file_cover 不可用：{bad['file_cover']}"
        res.append(("QC-02 文件→覆盖区间口径矩阵(9 例)", not bad, detail))
        # 判据自证：**真正不可归属**的行（非月目录里的 parquet）必须仍然 FAIL，
        # 防"把判据改宽成恒 PASS"（这 7 行会计入 v2 总数却无处归属）
        _mk_parquet(tmp / "parquet_v2/1min/_fails/2026-10-09.parquet",
                    [("000001.SZ", dt.datetime(2026, 10, 9, 9, 31))] * 7)
        verdict2, notes2, _ = _t2_run(mod, tmp)
        res.append(("QC-02 不可归属的行仍判 FAIL（判据自证）",
                    verdict2 == "FAIL" and bool(notes2),
                    f"verdict={verdict2} notes={notes2}"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return res


# ---------------------------------------------------------------- F-GW-03
_GW_DDL = (
    "CREATE TABLE src_gpcw(period VARCHAR, code VARCHAR, ts_code VARCHAR, "
    "report_date VARCHAR, c001 DOUBLE)",
    "CREATE TABLE fin_import_log(source VARCHAR, filename VARCHAR, period VARCHAR, "
    "md5 VARCHAR, rows BIGINT, imported_at TIMESTAMP, status VARCHAR)",
    "CREATE TABLE dic_gpcw_item(colidx INTEGER, tsh_table VARCHAR, tsh_field VARCHAR, "
    "verified BOOLEAN)",
)


def _gw_seed(con, md5: str) -> None:
    """最小 fin 库初态：src_gpcw 1 行（旧数据）、账本 1 行同名**同 hash** 的 ok。"""
    for t in ("src_gpcw", "fin_import_log", "dic_gpcw_item"):
        con.execute(f"DROP TABLE IF EXISTS {t}")
    for ddl in _GW_DDL:
        con.execute(ddl)
    con.execute("INSERT INTO src_gpcw VALUES "
                "('20260630','000001','000001.SZ','20260630',1.0)")
    con.execute("INSERT INTO fin_import_log VALUES "
                "('gpcw','gpcw20260630.zip','20260630',?,1,now(),'ok')", [md5])


def case_FGW03_force_period() -> list:
    """F-GW-03：文档说 `--期` = 强制重导，实现必须把 force 真传下去（hash 未变也重导）。

    症状：`force` 全文件只出现在 `import_period` 的形参(L78)与判据(L85)，main() 从不传
    ⇒ hash 未变即 `return -1` 跳过、rc=0 —— **文档化的修复入口是静默 no-op**
    （源把老期文件重打包更正后想重导，带不带 `--期` 行为逐字节相同）。
    数据源全 mock（Affair.files/fetch + parse_period_file），不联网。
    """
    import contextlib
    import io
    import json as _json
    import tempfile

    import duckdb
    import pandas as pd
    import mootdx.affair as _affair

    mod = _load("fin_gw", LANDING / "财务免费源日更.py")
    HASH = "deadbeef" * 4
    con = duckdb.connect()
    tmpdir = Path(tempfile.mkdtemp(prefix="fin_gw_"))
    (tmpdir / "gpcw20260630.zip").write_bytes(b"0" * 4096)   # 假包 >1024 字节

    class _Keep:
        """main() 结尾会 con.close()，用例要读回结果 ⇒ 吞掉 close。"""

        def __init__(self, c):
            self._c = c

        def __getattr__(self, k):
            return getattr(self._c, k)

        def close(self):
            pass

    def fake_parse(_zip_path):
        return pd.DataFrame([
            {"period": "20260630", "code": "000001", "ts_code": "000001.SZ",
             "report_date": "20260630", "c001": 1.0},
            {"period": "20260630", "code": "000002", "ts_code": "000002.SZ",
             "report_date": "20260630", "c001": 2.0},
            {"period": "20260630", "code": "000003", "ts_code": "000003.SZ",
             "report_date": "20260630", "c001": 3.0}])          # 新数据 = 3 行

    def fake_fetch(downdir=None, filename=None):
        Path(downdir or tmpdir).joinpath(filename).write_bytes(b"0" * 4096)

    saved = (mod.lake_attach, mod.notify_backup, mod.DOWNDIR, mod.parse_period_file,
             _affair.Affair.files, _affair.Affair.fetch, list(sys.argv))
    mod.lake_attach = lambda c, key, **kw: (_gw_seed(c, HASH), "fin2")[1]
    mod.notify_backup = lambda *a, **k: False
    mod.DOWNDIR = str(tmpdir)
    mod.parse_period_file = fake_parse
    _affair.Affair.files = staticmethod(
        lambda: [{"filename": "gpcw20260630.zip", "hash": HASH}])
    _affair.Affair.fetch = staticmethod(fake_fetch)
    import duckdb as _dd
    saved_connect = _dd.connect
    _dd.connect = lambda *a, **k: _Keep(con)

    def run(argv):
        """跑一次真 main()，返回 (rc, envelope 或 None, src_gpcw 行数)"""
        sys.argv = ["财务免费源日更.py"] + argv
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = mod.main()
        env = None
        for line in reversed(buf.getvalue().splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    env = _json.loads(line)
                except Exception:                                # noqa: BLE001
                    env = {"_parse_error": line[:80]}
                break
        n = con.execute("SELECT COUNT(*) FROM src_gpcw").fetchone()[0]
        return rc, env, n

    res = []
    try:
        rc_a, env_a, n_a = run(["--json"])
        res.append(("F-GW-03 不带 --期：hash 未变 → 跳过（不重导）",
                    rc_a == 0 and n_a == 1 and env_a
                    and env_a.get("data", {}).get("skipped") == 1,
                    f"rc={rc_a} src_gpcw={n_a} 行 envelope={env_a}（期望 跳过 1、库内仍旧 1 行）"))
        rc_b, env_b, n_b = run(["--json", "--期", "20260630"])
        data_b = (env_b or {}).get("data", {})
        res.append(("F-GW-03 带 --期：hash 未变也必须真重导",
                    rc_b == 0 and n_b == 3 and data_b.get("imported") == 1,
                    f"rc={rc_b} src_gpcw={n_b} 行 imported={data_b.get('imported')}"
                    f"（期望 3 行 / imported=1；修前 src_gpcw 仍 1 行、imported=0 —— 静默 no-op）"))
        res.append(("F-GW-03 强制重导要留痕（日志/JSON）",
                    data_b.get("forced") == 1
                    and data_b.get("forced_files") == ["gpcw20260630.zip"],
                    f"forced={data_b.get('forced')} files={data_b.get('forced_files')}"))
    finally:
        (mod.lake_attach, mod.notify_backup, mod.DOWNDIR, mod.parse_period_file,
         _affair.Affair.files, _affair.Affair.fetch, sys.argv) = saved
        _dd.connect = saved_connect
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
    return res


# ---------------------------------------------------------------- F-IDX-04
def case_FIDX04_json_alive() -> list:
    """F-IDX-04：`--json` 是死开关（main() 里 `JSON_MODE = args.json` 漏 global）
    ⇒ 模块级恒 False、`_json_events` 从不打印、全文件 `json.dumps` 0 次。

    两条路径都验：① `--验证` 真走只读挂载（顺带验 `idx.` 表前缀）；
    ② 日更路径（无缺失日）走 jemit。末行必须是可解析的 envelope schema=1。
    """
    import contextlib
    import io

    mod = _load("idx_tx", LANDING / "指数日线腾讯.py")
    res = []

    # ① --验证：真只读挂载 + mock 取数（不联网）。旧实现的 SQL 无前缀 → CatalogException
    try:
        con = mod.connect_db(read_only=True)
        old = con.execute(
            "SELECT trade_date, open, high, low, close, vol FROM idx.idx_day "
            "WHERE ts_code = '000001.SH' ORDER BY trade_date DESC LIMIT 250").fetchall()
        con.close()
    except Exception as e:                                       # noqa: BLE001
        return [("F-IDX-04 只读挂载下 idx_day 需带 idx. 前缀", False,
                 f"{type(e).__name__}: {str(e).splitlines()[0][:110]}")]
    bars = [[d.strftime("%Y-%m-%d"), f"{o}", f"{c}", f"{h}", f"{l}", f"{v / 100:.2f}"]
            for d, o, h, l, c, v in old]                 # 腾讯序 [date, O, C, H, L, vol手]
    saved = (mod.fetch_day, list(sys.argv))
    mod.fetch_day = lambda *a, **k: bars
    buf = io.StringIO()
    rc, run_err = None, ""
    try:
        sys.argv = ["指数日线腾讯.py", "--验证", "sh000001", "--json"]
        with contextlib.redirect_stdout(buf):
            try:
                mod.main()
                rc = 0
            except SystemExit as e:
                rc = int(e.code or 0)
            except Exception as e:                               # noqa: BLE001
                run_err = f"{type(e).__name__}: {str(e).splitlines()[0][:130]}"
    finally:
        mod.fetch_day, sys.argv = saved[0], saved[1]
    env, err = _last_envelope(buf.getvalue())
    res.append(("F-IDX-04 --验证 走只读挂载成功（idx. 前缀）",
                rc == 0 and not run_err,
                f"rc={rc} 比对 {len(old)} 根" + (f" 异常={run_err}" if run_err else "")))
    res.append(("F-IDX-04 --json 末行 envelope schema=1（--验证 路径）",
                env is not None and env.get("schema") == 1 and env.get("ok") is True,
                f"envelope={env if env else err}"))
    ev = (env or {}).get("data", {}).get("events") or []
    res.append(("F-IDX-04 --json 收集到事件（修前 _json_events 恒空）",
                bool(ev) and ev[0].get("event") == "verify",
                f"events={ev[:1]}（修前 JSON_MODE 恒 False ⇒ 事件全丢且无输出）"))

    # ② 日更路径（无缺失交易日）：不碰库、不联网，只验 jemit + envelope
    class _Res:
        def __init__(self, v):
            self.v = v

        def fetchone(self):
            return (self.v,)

    class _Con:
        def execute(self, sql, params=None):
            return _Res(5)                       # COUNT(*) FROM idx_day → 非空

        def close(self):
            pass

    saved2 = (mod.connect_db, mod.ensure_db, mod.missing_from_log, list(sys.argv))
    mod._json_events.clear()          # 模块级事件表跨 run 累积，两个子场景各自从空开始
    mod.connect_db = lambda *a, **k: _Con()
    mod.ensure_db = lambda con: None
    mod.missing_from_log = lambda con: ([], "20261002")
    buf2 = io.StringIO()
    try:
        sys.argv = ["指数日线腾讯.py", "--json"]
        with contextlib.redirect_stdout(buf2):
            try:
                mod.main()
                rc2 = 0
            except SystemExit as e:
                rc2 = int(e.code or 0)
    finally:
        (mod.connect_db, mod.ensure_db, mod.missing_from_log, sys.argv) = saved2
    env2, err2 = _last_envelope(buf2.getvalue())
    ev2 = (env2 or {}).get("data", {}).get("events") or []
    res.append(("F-IDX-04 --json 末行 envelope schema=1（日更路径）",
                rc2 == 0 and env2 is not None and env2.get("schema") == 1,
                f"rc={rc2} envelope={env2 if env2 else err2}"))
    res.append(("F-IDX-04 日更路径 jemit 也被收集",
                bool(ev2) and ev2[-1].get("event") == "daily",
                f"events={ev2}"))
    return res


def _last_envelope(text: str):
    """取 stdout 末行 envelope；返回 (dict 或 None, 错误说明)"""
    import json as _json
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            return _json.loads(line), ""
        except Exception as e:                                   # noqa: BLE001
            return None, f"末行不可解析：{line[:90]!r}（{type(e).__name__}）"
    return None, "stdout 无输出"


# ---------------------------------------------------------------- B1-residual
def case_B1residual_closed_day() -> list:
    """B1-residual：守门只排「当日」⇒ 修复前按**当日**写下的 ok 行过了那天就永久冻结。

    实测（真库只读）：507 只标的的 2026-10-02 1h 只 9/24 根（00:00~08:00）、1d 高低收
    就是那 9 根的极值（0GUSDT：存 H/L/C 0.3029/0.2948/0.3005 vs 复拉 0.3099/0.287/0.3028），
    而账本全是 `ok` —— 1h 行 created_at = 10-02 07:13~08:13、1d 行 = 10-02 06:40~06:52，
    **都写在该日收线之前**；10-02 < 今天(10-03) ⇒ 旧守门判它"已完成"，3 天窗口滚出后永不重取。

    本用例用内存账本复现八种形态（时间全部相对 `_utcnow()` 现算，不写死日期）：
      ①1h 收线前写入的 ok 日     → 必须重回 todo（修前 FAILED）
      ②1d 同形态                 → 必须重回 todo（修前 FAILED）
      ③收线后写入的完整日        → 算完成（不误伤）
      ④恰在收线时刻(次日 00:00)写入 → 算完成（边界用 >= 而非 >）
      ⑤当日(未走完) ok          → 不算完成（B1 原判据不回归）
      ⑥0 行的老日子（未上市）    → 算完成（不许造成永久重取）
      ⑦status=partial           → 不算完成
      ⑧funding 同判据（无 freq） → 必须重回 todo
    """
    import datetime as dt

    import duckdb

    mod = _load("crypto_b1", LANDING / "加密日更.py")
    con = duckdb.connect()
    con.execute("CREATE TABLE import_log(dataset VARCHAR, symbol VARCHAR, freq VARCHAR, "
                "period VARCHAR, kind VARCHAR, trade_date DATE, rows BIGINT, "
                "status VARCHAR, elapsed_ms BIGINT, created_at TIMESTAMP)")
    today = mod._utcnow().date()
    d = today - dt.timedelta(days=1)          # 已闭合的一天（相对现算，不写死）
    T = dt.datetime.combine
    rows = [
        ("kline", "0GUSDT", "1h", "", "", d, 9, "ok", 1, T(d, dt.time(8, 0))),          # ①
        ("kline", "0GUSDT", "1d", "", "", d, 1, "ok", 1, T(d, dt.time(6, 50))),         # ②
        ("kline", "BTCUSDT", "1h", "", "", d, 24, "ok", 1, T(d + dt.timedelta(days=1), dt.time(0, 30))),  # ③
        ("kline", "ETHUSDT", "1h", "", "", d, 24, "ok", 1, T(d + dt.timedelta(days=1), dt.time(0, 0))),   # ④
        ("kline", "SOLUSDT", "1h", "", "", today, 5, "ok", 1, T(today, dt.time(1, 0))),  # ⑤
        ("kline", "XRPUSDT", "1h", "", "", d - dt.timedelta(days=2), 0, "ok", 1,
         T(d, dt.time(1, 0))),                                                           # ⑥
        ("kline", "ADAUSDT", "1h", "", "", d, 24, "partial", 1,
         T(d + dt.timedelta(days=1), dt.time(0, 30))),                                   # ⑦
        ("funding", "AVAXUSDT", "", "", "", d, 1, "ok", 1, T(d, dt.time(8, 20))),        # ⑧
    ]
    con.executemany("INSERT INTO import_log VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    done = {s: mod.logged_days(con, "kline", s, freq="1h")
            for s in ("0GUSDT", "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT")}
    done_1d = mod.logged_days(con, "kline", "0GUSDT", freq="1d")
    done_fd = mod.logged_days(con, "funding", "AVAXUSDT")
    con.close()
    return [
        ("B1-residual 1h 收线前写入的 ok 日重回 todo",
         d not in done["0GUSDT"],
         f"done(0GUSDT 1h)={sorted(done['0GUSDT'])}（期望不含 {d}；修前含它 ⇒ 永久冻结）"),
        ("B1-residual 1d 同形态也重回 todo",
         d not in done_1d,
         f"done(0GUSDT 1d)={sorted(done_1d)}（期望不含 {d}）"),
        ("B1-residual 收线后写入的完整日仍算完成",
         d in done["BTCUSDT"], f"done(BTCUSDT 1h)={sorted(done['BTCUSDT'])}（期望含 {d}）"),
        ("B1-residual 恰在收线时刻(次日 00:00)写入算完成",
         d in done["ETHUSDT"], f"done(ETHUSDT 1h)={sorted(done['ETHUSDT'])}（期望含 {d}）"),
        ("B1-residual 未走完的当日仍不算完成（B1 原判据）",
         today not in done["SOLUSDT"],
         f"done(SOLUSDT 1h)={sorted(done['SOLUSDT'])}（期望不含 {today}）"),
        ("B1-residual 0 行的老日子仍算完成（不许永久重取）",
         (d - dt.timedelta(days=2)) in done["XRPUSDT"],
         f"done(XRPUSDT 1h)={sorted(done['XRPUSDT'])}（期望含 {d - dt.timedelta(days=2)}）"),
        ("B1-residual partial 仍不算完成",
         d not in done["ADAUSDT"], f"done(ADAUSDT 1h)={sorted(done['ADAUSDT'])}（期望空）"),
        ("B1-residual funding 同判据（无 freq）",
         d not in done_fd, f"done(AVAXUSDT funding)={sorted(done_fd)}（期望不含 {d}）"),
    ]


# ---------------------------------------------------------------- CD-CR-04
def case_CDCR04_symbol_coverage() -> list:
    """CD-CR-04：加密质检 C7 的**逐标的覆盖**判据（修前取全库 max(ts) ⇒ 恒绿）。

    修前症状（实测，只读 ducklake_crypto）：528 只里只有 **21 只**有 2026-10-03 数据、
    其余 **507 只** 1h/1d 停在 10-02 07~08:00，而 C7 只比"全库 max(ts) 相对 now / 1m
    的滞后" ⇒ PASS、门禁全绿 —— "只有 21/528 在更新"不可见。

    判据已做成**纯函数**（`加密质检.symbol_coverage`），故本用例**离线**喂逐标的最后 ts
    （不碰库、不联网）：
      ① 现状（507 只落后 24h、21 只贴住水位）⇒ 必须 WARN，且事实里必须打出 `覆盖 21/528 只`；
      ② 同批次抖动（≤6h；实测 1h 的 07:00 / 08:00 两簇）⇒ **不得**误报；
      ③ 1m 现状（只 21 只有数据、且都贴住水位）⇒ PASS，但覆盖事实照样可见。
    """
    from datetime import datetime, timedelta

    mod = _load("jq_c7", ROOT / "scripts" / "v2" / "质检" / "加密质检.py")
    base = datetime(2026, 10, 3, 0, 0, 0)
    rows_now = [(f"S{i:03d}", base - timedelta(days=1)) for i in range(507)]
    rows_now += [(f"F{i:03d}", base) for i in range(21)]
    cv_now = mod.symbol_coverage(rows_now, total=528)
    rows_jit = [(f"A{i:03d}", base - timedelta(hours=1)) for i in range(322)]
    rows_jit += [(f"B{i:03d}", base) for i in range(206)]
    cv_jit = mod.symbol_coverage(rows_jit, total=528)
    rows_1m = [(f"M{i:02d}", base - timedelta(minutes=3)) for i in range(21)]
    cv_1m = mod.symbol_coverage(rows_1m, total=528)
    return [
        ("CD-CR-04 多数标的落后 ⇒ WARN（修前该场景三处看门狗全绿）",
         cv_now["status"] == "WARN" and cv_now["lagging"] == 507,
         f"status={cv_now['status']} lagging={cv_now['lagging']}"),
        ("CD-CR-04 事实必须打出「覆盖 21/528 只」",
         "覆盖 21/528 只" in cv_now["detail"], cv_now["detail"]),
        ("CD-CR-04 同批次抖动（≤6h）不误报", cv_jit["status"] == "PASS", cv_jit["detail"]),
        ("CD-CR-04 1m 现状：21 只、贴住水位 ⇒ PASS 且覆盖事实可见",
         cv_1m["status"] == "PASS" and "覆盖 21/528 只" in cv_1m["detail"],
         cv_1m["detail"]),
    ]


# ---------------------------------------------------------------- ASHARE-PIPE-01
def case_AP01_calendar_horizon() -> list:
    """AP-01（2026-10-05 review）：交易日历到期必须 fail-closed。

    修前：四个日更脚本各自 `pd.read_csv(交易日历.csv)`，**没有任何「日历还够用吗」的判据**
    —— 而该文件全仓没有写方（实测 max(is_open=1)=20261231、mtime 2026-09-13）。到期后
    `missing=[]` ⇒ 打印「无缺失交易日 ✓」rc=0 静默空转；健康检查的期望日与 md_tools status
    的基准同源/自指 ⇒ 三处守门全绿；恢复窗口只有腾讯 m1 ~3.3 日。

    判据已做成纯函数（scripts\v2\交易日历.py），故本用例**离线**：
      ① 日历停在 20261231 + 模拟 today=2027-06-30 ⇒ 必须抛（就是没修的那个未来）；
      ② 富余日历（今天 +90 天）⇒ 必须通过且 horizon 正确；
      ③ 过期日历（末开市日 = 今天 -10 天）⇒ 必须抛；
      ④ 缺列 ⇒ 必须抛（不是静默返回空表）。
    """
    import tempfile
    from datetime import date, timedelta

    mod = _load('cal_ap01', ROOT / 'scripts' / 'v2' / '交易日历.py')
    tmp = Path(tempfile.gettempdir())
    today = date.today()

    def _write_range(path, d0, d1):
        rows = ['exchange,cal_date,is_open,pretrade_date']
        d = d0
        while d <= d1:
            rows.append('SSE,%s,1,' % d.strftime('%Y%m%d'))
            d += timedelta(days=1)
        path.write_text(chr(10).join(rows) + chr(10), encoding='utf-8')

    def _must_raise(path, today_, tag):
        try:
            mod.load_calendar(path, today=today_)
            return False, '没有抛错（该红不红）'
        except mod.CalendarTooOld as e:
            return True, str(e)[:60]
        except Exception as e:  # noqa: BLE001
            return False, '抛了 %s: %s' % (type(e).__name__, e)

    p_fixed = tmp / '_ap01_fixed.csv'
    _write_range(p_fixed, date(2019, 1, 1), date(2026, 12, 31))
    r1, m1 = _must_raise(p_fixed, date(2027, 6, 30), 'fixed')

    p_ok = tmp / '_ap01_ok.csv'
    _write_range(p_ok, today - timedelta(days=30), today + timedelta(days=90))
    try:
        h = mod.horizon_days(mod.load_calendar(p_ok), today=today)
        r2, m2 = h >= mod.MIN_HORIZON_DAYS, 'horizon=%d' % h
    except Exception as e:  # noqa: BLE001
        r2, m2 = False, '抛了 %s: %s' % (type(e).__name__, e)

    p_old = tmp / '_ap01_old.csv'
    _write_range(p_old, today - timedelta(days=400), today - timedelta(days=10))
    r3, m3 = _must_raise(p_old, today, 'old')

    p_bad = tmp / '_ap01_bad.csv'
    p_bad.write_text('foo,bar' + chr(10), encoding='utf-8')
    r4, m4 = _must_raise(p_bad, today, 'bad')

    try:
        cur_h = mod.horizon_days(mod.read_calendar(ROOT / '元数据' / '交易日历.csv'), today=today)
    except Exception as e:  # noqa: BLE001
        cur_h = 'ERR %s' % e
    return [
        ('AP-01 日历停在 20261231 + today=2027-06-30 ⇒ fail-closed（修前此处返回空表、日更静默 rc=0）',
         r1, m1),
        ('AP-01 富余日历 ⇒ 通过且 horizon 正确', r2, m2),
        ('AP-01 过期日历（末开市日 = 今天 -10 天）⇒ fail-closed', r3, m3),
        ('AP-01 缺列 ⇒ fail-closed（不是静默返回空表）', r4, m4),
        ('AP-01 现状水平线（只报不判）', True, '%s 天 / 要求 >= %d' % (cur_h, mod.MIN_HORIZON_DAYS)),
    ]


# ---------------------------------------------------------------- GATE-NEW-02
def case_FP02_changed_not_washed() -> list:
    """GATE-NEW-02（2026-10-05 review）：内容指纹不能在报警的同一次运行里洗白基线。

    修前：process() 对 state=='changed' 的键也照写新 digest ⇒ run2 报 changed、run3 就 same，
    真·源改历史只报一次、旧 digest 不可恢复（事后无法复盘）。
    修后：changed 的键**不写回**（保留旧 digest）⇒ 告警持续可见，直到 --rebaseline 显式重置。
    """
    import duckdb
    from datetime import date
    mod = _load('fp_b4', ROOT / 'scripts' / 'v2' / '质检' / '内容指纹.py')
    con = duckdb.connect(':memory:')
    con.execute('CREATE TABLE t (d DATE, v BIGINT)')
    con.execute('CREATE TABLE fingerprint_log (freq VARCHAR, trade_date DATE, n_rows BIGINT, '
                'digest VARCHAR, computed_at TIMESTAMP)')
    con.execute("INSERT INTO t VALUES (DATE '2026-10-01', 1)")
    dom = {'specs': {'k': 'SELECT count(*), coalesce(sum(v),0), 0, 0, 0.0, 0.0 FROM t '
                          'WHERE d = DATE ' + chr(39) + '{d}' + chr(39)}}

    def run():
        return mod.process(con, dom, [date(2026, 10, 1)], ['k'], 'fingerprint_log', False)

    cur1, vb1, dup1 = run()
    d1 = con.execute('SELECT digest FROM fingerprint_log WHERE freq=' + chr(39) + 'k' + chr(39)).fetchone()[0]
    con.execute('UPDATE t SET v = 2')
    cur2, vb2, dup2 = run()
    d2 = con.execute('SELECT digest FROM fingerprint_log WHERE freq=' + chr(39) + 'k' + chr(39)).fetchone()[0]
    cur3, vb3, dup3 = run()
    return [
        ('FP-02 首次建档 = new 且写回', cur1[0]['state'] == 'new' and bool(d1), cur1[0]['state'])
        ,
        ('FP-02 源改历史 ⇒ 判 changed', cur2[0]['state'] == 'changed', cur2[0])
        ,
        ('FP-02 报警当次**不覆盖**基线（旧 digest 保留）', d2 == d1, 'old=%s now=%s' % (d1, d2))
        ,
        ('FP-02 告警持续可见（下一次仍 changed）', cur3[0]['state'] == 'changed', cur3[0])
        ,
        ('FP-02 写后核对只核写进去的行', vb1 == [] and vb2 == [] and dup1 == 0 and dup2 == 0,
         'vb2=%s dup2=%s' % (vb2, dup2))
        ,
    ]


CASES = {
    "C-1 财务公告流四关键词共写": case_C1_ann_disclosure_multi_keyword,
    "C-1b 写后读回核对判据自证": case_C1_merge_readback_guard,
    "QC-02 T2 归档月覆盖口径": case_QC02_archive_month_tail,
    "F-GW-03 财务 --期 强制重导": case_FGW03_force_period,
    "F-IDX-04 指数 --json 活开关": case_FIDX04_json_alive,
    "B1-residual 加密账本「该日已闭合」守门": case_B1residual_closed_day,
    "CD-CR-04 加密逐标的覆盖判据": case_CDCR04_symbol_coverage,
    "AP-01 交易日历水平线 fail-closed": case_AP01_calendar_horizon,
    "GATE-NEW-02 指纹报警不洗白基线": case_FP02_changed_not_washed,
}


def main():
    out("【落地脚本离线回归】")
    fails, total = [], 0
    for name, fn in CASES.items():
        try:
            rows = fn()
        except Exception as e:                               # noqa: BLE001
            import traceback
            rows = [(f"{name} 执行异常", False, traceback.format_exc()[-200:])]
        for label, ok, detail in rows:
            total += 1
            out(f"  {'✓' if ok else '✗'} {label} —— {detail}")
            if not ok:
                fails.append(f"{label}: {detail}")
    out(f"  用例 {total - len(fails)}/{total} 通过")
    verdict = "FAIL" if fails else "PASS"
    out(f"  ==> 落地回归 {verdict}")
    return verdict, fails


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=(), command='落地回归',
                allow_positional=False)
    verdict, notes = main()
    if "--json" in _sys_cli.argv:
        emit_verdict("落地回归", verdict, notes)
    _sys_cli.exit(0 if verdict in ("PASS", "WARN") else 1)
