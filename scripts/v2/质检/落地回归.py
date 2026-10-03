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

ROOT = Path(r"F:\A-data")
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


CASES = {
    "C-1 财务公告流四关键词共写": case_C1_ann_disclosure_multi_keyword,
    "C-1b 写后读回核对判据自证": case_C1_merge_readback_guard,
    "QC-02 T2 归档月覆盖口径": case_QC02_archive_month_tail,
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
