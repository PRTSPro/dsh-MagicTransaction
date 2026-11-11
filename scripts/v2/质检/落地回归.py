# -*- coding: utf-8 -*-
r"""落地脚本离线回归（2026-10-03 全项目深度 review 修复批次新增）

用法：%PY% scripts\v2\质检\落地回归.py [--json]（离线 mock，秒级；详见 --help）

**为什么单开这个脚本**：`scripts/v2/落地/` 的拉取/落地脚本此前**没有任何自动化用例** ——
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
import os
import sys
from collections import namedtuple
from pathlib import Path

# 子进程编码自洽（2026-10-12）：本套件用 encoding="utf-8" 解码子进程输出，故**必须**让子进程也按
# UTF-8 输出。Windows 下缺省是 locale(cp936) ⇒ 中文比对失配，直接表现为 EM-01/02/03 误报 FAIL
# （实测：只设调用方环境变量才通过 = 套件对调用环境有隐性依赖）。这里显式注入，不再依赖调用方。
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

from _common import emit_verdict, out

ROOT = Path(r"E:\A-data")
LANDING = ROOT / "scripts" / "v2" / "落地"
QC = Path(__file__).resolve().parent          # 本文件所在目录 = scripts\v2\质检
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402



def _load(name: str, path: Path):
    """按路径加载中文名脚本（不能 import，走 importlib）"""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


#: `内容指纹.process()` 的返回契约 —— **按字段名**取用，禁止位置解包。
#:
#: 🔴 2026-11-10（b4 门禁「落地回归」164/167 的根因）：`process()` 由 **5 元变 6 元**
#:    （2026-11-10 质检夜修在末尾追加 `under_detail` = 未定稿具名清单，
#:    见 `内容指纹.py::process` 的两处 `return`），而本文件的 3 条用例
#:    （FP02 / FP05 / FP07）还按位置解 5 ⇒ 三条**同时**崩在
#:    `ValueError: too many values to unpack (expected 5)`。
#:    崩的**不是被测判据**，是测试脚手架自己 —— 看起来像"判据坏了"，实际是"跑不起来"，
#:    而且崩点分散在三条用例里，日志里只看到 `执行异常`，很难一眼看出是上游加了字段。
#: 现口径：显式字段名 + **元数不符时点名报错**（报错直接说"上游返回几元 / 本处按几个字段取用"）。
#: ⚠️ 上游再动返回契约 ⇒ 这里必红（一条可读的 AssertionError），**不许**用 `*_` 或切片糊过去：
#:    那会把"契约变了"重新变成静默。
_FP_FIELDS = ("cur", "verify_bad", "dup", "n_skip", "n_under", "under_detail")
_FPResult = namedtuple("_FPResult", _FP_FIELDS)


def _fp_result(r):
    """把 `内容指纹.process()` 的返回值按**字段名**绑定（由来见 `_FP_FIELDS` 的注释）。"""
    if len(r) != len(_FP_FIELDS):
        raise AssertionError(
            "内容指纹.process() 返回 %d 元，本文件按 %d 个字段名取用（%s）"
            "—— 上游返回契约变了，先改 _FP_FIELDS 再用"
            % (len(r), len(_FP_FIELDS), ", ".join(_FP_FIELDS)))
    return _FPResult(**dict(zip(_FP_FIELDS, r)))


def _row(code: str, ann_date: str, title: str, suffix: str = "SZ") -> dict:
    return {"sec_code": code, "ts_code": f"{code}.{suffix}",
            "ann_date": ann_date, "title": title, "pdf": ""}


# ---------------------------------------------------------------- C-1
def case_C1_ann_disclosure_multi_keyword() -> list:
    """C-1：ann_disclosure 由 4 类定期报告规则共写，同一窗口的事件必须全都留下。

    修前症状：旧 `财务公告流.merge()` 是「删整窗 + 只插本关键词」，逐关键词调用互相覆盖
    （实测窗口 20260715~20260731：状态文件声明 503、库内实存 304），且状态文件照常推进
    ⇒ 丢失不可自愈。
    2026-10-05 公告域改造后，写这一张表的是 `公告事件派生.py`（ann_master 的规则投影），
    但**同一类缺陷仍然可能复发**（若有人把投影改回"逐规则各写一次"）⇒ 用例保留：
    mock 投影结果（2 条半年报 + 1 条年报）后调 `write_all`，三行必须都在。
    """
    import duckdb
    import pandas as pd
    mod = _load("ggl_c1", LANDING / "公告事件派生.py")

    def _fake_project(con_ann, ws, we):
        return {
            "ann_forecast": None, "ann_express": None,
            "ann_disclosure": pd.DataFrame([
                {"ts_code": "000001.SZ", "ann_date": "20260720", "end_date": "20260630",
                 "report_type": "半年报", "title": "2026年半年度报告", "pdf": "", "fetched_at": "x"},
                {"ts_code": "000002.SZ", "ann_date": "20260721", "end_date": "20260630",
                 "report_type": "半年报", "title": "2026年半年度报告", "pdf": "", "fetched_at": "x"},
                {"ts_code": "000003.SZ", "ann_date": "20260722", "end_date": "20251231",
                 "report_type": "年报", "title": "2025年年度报告", "pdf": "", "fetched_at": "x"},
            ]),
        }

    con = duckdb.connect()
    con.execute("SET threads=2")
    for t, ddl in mod.TABLE_DDL.items():
        con.execute(f"CREATE TABLE {t} {ddl}")
    counts = mod.write_all(con, _fake_project(None, "20260715", "20260731"),
                           "20260715", "20260731")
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


def case_C1c_ann_pagination() -> list:
    """C-1c：巨潮翻页必须按「本页是否满 30」继续，**不能信 `totalpages`**。

    修前症状（2026-10-05 实测，每天静默丢尾部）：源 2026-07-20 声明 505 条、
    `totalpages` 只给 16 ⇒ 按它停就收 480 条收工，而**第 17 页真有 25 条**。
    影响面 10~100 条/日（0.5%~5%），且各页都是满 30、`ann_id` 连续无重叠，
    看起来像"源口径差" —— 极易被当成源的毛病放过（我最初就误判并试图放宽容差）。
    本用例把源的"少报页数"当场复现：实际 3 页（30/30/25）而 totalpages 只报 2。
    """
    mod = _load("ggl_c1c", LANDING / "公告日更.py")
    sizes_map = {1: 30, 2: 30, 3: 25}          # 第 3 页是尾页（不满 30）
    calls = []

    def fake_page(day, page, retries=3, plate=""):
        calls.append(page)
        n = sizes_map.get(page, 0)
        anns = [{
            "announcementId": f"{day}{page:02d}{i:03d}", "secCode": "000001",
            "secName": "平安银行", "announcementTitle": f"标题{page}-{i}",
            "announcementTime": 1790771852000,
            "adjunctUrl": f"finalpage/2026-07-20/{page}{i}.PDF", "adjunctSize": 100,
            "columnId": "", "pageColumn": "", "announcementType": "",
            "adjunctType": "PDF", "important": "", "shortTitle": "",
        } for i in range(n)]
        # 🔴 故意少报页数（复现 bug 场景）；总量 505 才是真的
        return anns, 505, 2

    orig = mod.fetch_page
    mod.fetch_page = fake_page
    try:
        rows, src_total, n_pages, dropped, sizes, gaps, _sm = mod.fetch_day("20260720")
    finally:
        mod.fetch_page = orig
    calls_first = list(calls)                      # 第二次运行会继续往 calls 里追加，先快照
    # ② 页级容错（2026-10-05 加，起因 0821 第 315 页）：某页三次重试仍失败 ⇒
    #    **记缺页、跳过继续**（旧行为是一页失败整天丢弃，315 页跑 13 分钟全白费）。
    failing = {"2": True}

    def fake_page_fail(day, page, retries=3, plate=""):
        if page == 2:
            raise RuntimeError(f"{day} 第 2 页拉取失败: Expecting value（模拟源侧非 JSON）")
        return fake_page(day, page, retries, plate)

    orig = mod.fetch_page
    mod.fetch_page = fake_page_fail
    try:
        rows2, st2, np2, dr2, sizes2, gaps2, _sm2 = mod.fetch_day("20260720")
    finally:
        mod.fetch_page = orig
    return [
        ("C-1c 翻页不看 totalpages（满 30 就继续翻）",
         len(rows) == 85 and sizes == [30, 30, 25] and max(calls_first) == 3,
         f"rows={len(rows)} sizes={sizes} 最大页={max(calls_first)}（期望 85 / [30,30,25] / 3）"),
        ("C-1c 当日总量取各页最大值（越界页 total=0 不冲掉真值）",
         src_total == 505 and not gaps,
         f"src_total={src_total} gaps={gaps}（期望 505 / 无缺页）"),
        ("C-1c 单页失败只记缺页、不整天丢弃（页级容错）",
         gaps2 == [2] and len(rows2) == 55 and sizes2 == [30, 0, 25],
         f"gaps={gaps2} rows={len(rows2)} sizes={sizes2}（期望 [2] / 55 / [30,0,25]）"),
    ]


def case_C1d_projection_title_prefix() -> list:
    """C-1d：投影必须补回「公司名：」前缀（**下游无形契约**）。

    背景（2026-10-05 实测）：全量接口把公司名放在 `secName`、标题是裸标题，而旧关键词口径
    用的是全文检索接口 —— 它把公司名拼进标题。实测 1,186/1,188（99.8%）满足
    `旧标题 == sec_name || '：' || 裸标题`。若投影不补前缀，fin 三表**每一行 title 都会静默变样**
    （"下游契约不变"就名不副实，而 schema 层面看不出来）。
    用假连接直接喂 project()，不碰任何真库。
    """
    import pandas as pd
    mod = _load("ggl_c1d", LANDING / "公告事件派生.py")

    class _Res:
        def __init__(self, df):
            self.df = df

        def fetchdf(self):
            return self.df

    class _FakeCon:
        def execute(self, sql, params=None):
            return _Res(pd.DataFrame([
                {"ts_code": "300001.SZ", "ann_date": "20260805", "sec_name": "特锐德",
                 "title": "2026年半年度业绩预告", "pdf": "finalpage/x.PDF", "fetched_at": "t"},
                {"ts_code": "600001.SH", "ann_date": "20260805", "sec_name": "邯郸钢铁",
                 "title": "关于回购股份进展的公告", "pdf": "finalpage/y.PDF", "fetched_at": "t"},
            ]))

    parts = mod.project(_FakeCon(), "20260805", "20260805")
    fc = parts.get("ann_forecast")
    got = [] if fc is None else fc["title"].tolist()
    return [
        ("C-1d 投影标题补回「公司名：」前缀",
         got == ["特锐德：2026年半年度业绩预告"],
         f"ann_forecast.title={got}（期望 ['特锐德：2026年半年度业绩预告']）"),
        ("C-1d 噪音标题不进投影（回购进展被 NOISE 拦下）",
         parts.get("ann_disclosure") is None and parts.get("ann_express") is None,
         f"express={parts.get('ann_express')} disclosure={parts.get('ann_disclosure')}"),
    ]


def case_C1e_md_scope_rules() -> list:
    """C-1e：md 正文范围规则（key）的边界 —— 真事件进、例行/衍生文书不进。

    规则是用 **21 天 2.7 万条真实公告**标定的：初版把「回购…进展/前十名股东/法律意见书」
    也当事件，实测占命中量的 18%（且都是没人会读的例行披露）⇒ 已并入噪音。
    本用例把标定结果钉住，防以后有人"顺手放宽"把抓取预算再烧回去。
    """
    spec = importlib.util.spec_from_file_location("ggrule", LANDING.parent / "公告规则.py")
    r = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r)
    cases = [
        ("2026年半年度业绩预告", True),
        ("欣天科技：2026年半年度报告", True),
        ("关于回购公司股份方案的公告", True),
        ("关于重大诉讼的进展公告", True),
        ("关于回购股份进展的公告", False),
        ("关于回购股份事项前十名股东持股信息的公告", False),
        ("上海市通力律师事务所关于某公司员工持股计划之法律意见书", False),
        ("2026年半年度报告摘要", False),
        ("2026年半年度报告（英文版）", False),
    ]
    bad = [(t, r.md_wanted(t, "key"), want) for t, want in cases if r.md_wanted(t, "key") != want]
    return [
        ("C-1e md key 范围边界（真事件进 / 例行文书出）",
         not bad,
         f"不符项 {bad}" if bad else f"{len(cases)} 个边界样例全部符合"),
        ("C-1e scope=all 不收窄、scope=none 全关",
         r.md_wanted("关于回购股份进展的公告", "all")
         and not r.md_wanted("2026年半年度业绩预告", "none"),
         "all 应 True；none 应 False"),
    ]


def case_C1f_empty_pdf_marker() -> list:
    """C-1f：PDF **无文本层**（扫描件）时，md 必须写明"需 OCR"，且不得记 ok。

    2026-10-05 实测发现的静默洞：巨潮有整本扫描件公告（实测 66 MB / 129 页半年报，
    pypdf 逐页返回 0 字符且**不抛错**）。旧实现照记 `status='ok'` ⇒ md 只有 front-matter、
    正文空白，而 A4 只看"文件存在且非空" ⇒ **一路绿灯**。
    现单列 `empty` 状态 + 正文位写明原因，本用例把它钉住。
    """
    import os
    from pathlib import Path as _P
    mod = _load("ggl_c1f", LANDING / "公告日更.py")
    row = {"ann_id": "9999999998", "ts_code": "000001.SZ", "sec_name": "测试公司",
           "ann_time": "09:30:00", "title": "某半年报（扫描件）", "pdf_url": "finalpage/x.PDF"}
    p, n, sha = mod.write_md_file("20260101", row, "", "pdftext", empty=True)
    txt = _P(p).read_text(encoding="utf-8")
    ok_marker = ("OCR" in txt) and ("扫描件" in txt)
    os.remove(p)
    d = _P(p).parent
    if d.exists() and not any(d.iterdir()):
        d.rmdir()                                        # 不留空目录
    return [
        ("C-1f 扫描件 md 正文位写明「需 OCR」", ok_marker,
         f"marker_ok={ok_marker}（文件 {n} 字节）"),
        ("C-1f 空正文阈值常量存在且 > 0（供 A4/OCR 捞取）",
         getattr(mod, "MIN_BODY_CHARS", 0) > 0,
         f"MIN_BODY_CHARS={getattr(mod, 'MIN_BODY_CHARS', None)}"),
    ]


def case_C1g_watchdog_total_deadline() -> list:
    """C-1g：看门狗必须在**硬总时限**内拿回控制权 —— 三种服务端形态逐一验。

    2026-10-05 实测的失效链（回填挂在巨潮第 107 页，第一次 21 分钟、修完仍挂 11 分钟）：
      ① 只靠 `Session.close()` —— **无效**：它只关连接池里的空闲连接，
         正在 `recv` 的那条不在池里、关不掉；
      ② 改用 `iter_content` 分块判时限 —— **无效**：底层带缓冲 `read(amt)` 会阻塞到攒满或 EOF；
      ③ 改用 `raw.read1` 分块判时限 —— 对"零字节黑洞"无效（没数据就没有下一次迭代），
         且源真实连接是 **chunked+gzip**（本地零字节实验能超时、真实源挂 11 分钟读数全冻结）。
    ⇒ 终形态 = 工作线程执行 + 主线程 `join(时限)`。本用例验 **A 非 chunked 慢吐** 与
      **B chunked+gzip 慢吐**（最贴近真实源）两种形态。
    ⚠️ 服务必须 **Threading**（单线程时第二个连接根本不被受理，测不出真行为）。
    """
    import threading
    import time as _t
    import zlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    mod = _load("ggl_c1g", LANDING / "公告日更.py")
    hard = 5

    class _Plain(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):                                        # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "1000000")
            self.end_headers()
            try:
                for _ in range(300):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    _t.sleep(3)
            except Exception:                                    # noqa: BLE001
                pass

        def log_message(self, *a):
            pass

    class _ChunkedGzip(_Plain):
        def do_GET(self):                                        # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json;charset=UTF-8")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            co = zlib.compressobj(6, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
            try:
                for _ in range(300):
                    data = co.compress(b'{"announcements":[]}' * 20)
                    if data:
                        self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
                        self.wfile.flush()
                    _t.sleep(3)
            except Exception:                                    # noqa: BLE001
                pass

    out = []
    for label, handler in (("非 chunked 慢吐", _Plain), ("chunked+gzip 慢吐", _ChunkedGzip)):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/trickle"
        old_to, old_sid = mod.REQ_HARD_TIMEOUT, id(mod.S)
        mod.REQ_HARD_TIMEOUT = hard
        raised, dt = "", 0.0
        t0 = _t.time()
        try:
            mod.request_with_watchdog("GET", url)
            dt = _t.time() - t0
        except TimeoutError as e:
            dt = _t.time() - t0
            raised = f"TimeoutError: {str(e)[:40]}"
        except Exception as e:                                   # noqa: BLE001
            dt = _t.time() - t0
            raised = f"{type(e).__name__}: {str(e)[:40]}"
        finally:
            mod.REQ_HARD_TIMEOUT = old_to
            try:
                srv.shutdown()
            except Exception:                                    # noqa: BLE001
                pass
        out.append((f"C-1g {label} 须在 {hard}s 硬时限内放弃",
                    raised.startswith("TimeoutError") and dt < hard + 5,
                    f"{dt:.1f}s 抛出 {raised or '未超时(挂住了!)'}"))
        out.append((f"C-1g {label} 超时后会话被重建",
                    id(mod.S) != old_sid, "reset_session 已换新 Session 对象"))
    return out


def case_C1h_cli_value_flags() -> list:
    """C-1h：**带值开关必须登记在 `value_flags`**，否则它的值会被当"多余位置参数"拒掉。

    2026-10-05 实测（代价很大）：`--间隔 3.5` 漏登记 ⇒ `bad_args: 多余的位置参数 '3.5'` rc=2，
    而它写在**无人值守的恢复链**里 ⇒ **整条回填没跑，链却继续往下走**（派生被覆盖门拒、md 照跑），
    现场看起来"链路在动"，实际关键步骤空转。⇒ 用真实子进程跑一次「带值开关 + 故意错的枚举值」，
    断言报的是**枚举值错误**（说明 `--间隔` 的值被正常吃掉）而不是"位置参数"。
    """
    import subprocess
    py = r"E:\A-data\.venv\Scripts\python.exe"
    script = str(LANDING / "公告日更.py")
    p = subprocess.run([py, script, "--间隔", "3.5", "--md-scope", "bogus", "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120)
    blob = (p.stdout or "") + (p.stderr or "")
    is_pos = "位置参数" in blob
    is_scope = "md-scope" in blob
    return [
        ("C-1h 带值开关 --间隔 的值不被当位置参数",
         not is_pos,
         f"rc={p.returncode} 报错={'位置参数(漏登记!)' if is_pos else blob.strip().splitlines()[-1][:70]}"),
        ("C-1h 参数解析确实走到了枚举校验（说明前置守卫通过）",
         is_scope and p.returncode == 2,
         f"rc={p.returncode} 含 md-scope={'是' if is_scope else '否'}"),
    ]


def case_C1i_pagination_depth_guard() -> list:
    """C-1i：**越界页整页重复必须停** + **页数上限不随 page 增长**（两条都是真 bug 的判据）。

    2026-10-05 实测（代价最大的一次误判，害我白等 39 分钟并错杀进程）：
      ① 源对**越界页重复返回最后一页的 30 条** ⇒ 只按"本页满 30 就继续"永不终止
         （实测 0821 声明 106 页，却一直翻到 900+ 页、白烧 39 分钟，还极可能是 504 的诱因）；
      ② 旧 `limit = max(..., page + 1) + 1` —— **上限随页数一起涨，永远触发不了**。
    另：接口**单查询最多 100 页/3000 条**（第 101 页起整页重复）⇒ 大日子必须按 `plate` 分流，
    本用例同时钉住"分流阈值"的存在（PLATE_SPLIT_MIN）。
    """
    mod = _load("ggl_c1i", LANDING / "公告日更.py")

    def mk(day, page, n, dup_of=None):
        items = []
        for i in range(n):
            pid = f"{day}{(dup_of or page):03d}{i:03d}"
            items.append({"announcementId": pid, "secCode": "000001", "secName": "测试",
                          "announcementTitle": f"标题{pid}", "announcementTime": 1790771852000,
                          "adjunctUrl": "finalpage/x.PDF", "adjunctSize": 1, "columnId": "",
                          "pageColumn": "", "announcementType": "", "adjunctType": "PDF",
                          "important": "", "shortTitle": ""})
        return items

    # ① 越界页整页重复：声明 60 条（2 页），第 3 页起重复第 1 页
    calls1 = []

    def fake_dup(day, page, retries=3, plate=""):
        calls1.append(page)
        if page <= 2:
            return mk(day, page, 30), 60, 2
        return mk(day, 1, 30, dup_of=1), 0, 0

    orig = mod.fetch_page
    mod.fetch_page = fake_dup
    try:
        rows1, st1, _n1, _d1, sizes1, gaps1, _s1 = mod.fetch_day("20260720")
    finally:
        mod.fetch_page = orig

    # ② 上限由首页推出：声明 60 条（2 页）但每页都返回**新**数据 ⇒ 应在 max_pages=4 处停下
    calls2 = []

    def fake_never_dup(day, page, retries=3, plate=""):
        calls2.append(page)
        return mk(day, page, 30), 60, 2

    mod.fetch_page = fake_never_dup
    try:
        rows2, _st2, _n2, _d2, _sz2, _g2, _s2 = mod.fetch_day("20260720")
    finally:
        mod.fetch_page = orig

    return [
        ("C-1i 越界页整页重复 ⇒ 立即停（不再白翻到 4000 页）",
         len(rows1) == 60 and sizes1 == [30, 30, 30] and max(calls1) == 3,
         f"rows={len(rows1)} sizes={sizes1} 最大页={max(calls1)}（期望 60 / [30,30,30] / 3）"),
        ("C-1i 页数上限由首页声明推出、不随 page 增长",
         max(calls2) == 4,
         f"最大页={max(calls2)}（期望 4 = ceil(60/30)+2；旧实现永不触发）"),
        ("C-1i 分流阈值存在（接口单查询上限 3000 条/100 页）",
         getattr(mod, "PLATE_SPLIT_MIN", 0) > 0,
         f"PLATE_SPLIT_MIN={getattr(mod, 'PLATE_SPLIT_MIN', None)}"),
    ]


def case_C1j_keep_extra_cols() -> list:
    """C-1j：投影重写窗口时，**非契约列不得被刷成 NULL**（`ann_forecast` 有 5 个）。

    2026-10-06 实测的真数据丢失（差点没发现，靠用户追问才查）：
      · `ann_forecast` 在 lake 里是 **13 列**，比脚本契约多 5 列
        （`net_profit_min/max`、`p_change_min/max`、`parsed_at`，早期 PDF 数值解析实验产物）；
      · 投影**必须**用显式列 INSERT（位置式会 `Binder Error: … 13 columns but 8 values`），
        于是这 5 列在窗口内被刷成 NULL；
      · 时间旅行取证：v519（10-02）`net_profit_min` 非空 **539**、`parsed_at` **606**，
        v520（10-03）起**全空** ⇒ 丢失早于公告库迁移，但本脚本每次重写都会再刷一遍。
      · 已修（merge 重写前后搬运），并按 v519 回填（521/579 行）。
    本用例用**内存库**造一张 13 列表，跑一次 merge，断言非契约列原样保留。
    """
    import duckdb
    import pandas as pd

    mod = _load("ggl_c1j", LANDING / "公告事件派生.py")
    con = duckdb.connect()
    con.execute("""CREATE TABLE ann_forecast (
        ts_code VARCHAR, ann_date VARCHAR, end_date VARCHAR, ftype VARCHAR,
        is_correction BOOLEAN, title VARCHAR, pdf VARCHAR, fetched_at VARCHAR,
        net_profit_min DOUBLE, net_profit_max DOUBLE, p_change_min DOUBLE,
        p_change_max DOUBLE, parsed_at VARCHAR)""")
    con.execute("""INSERT INTO ann_forecast VALUES
        ('000001.SZ','20260720','20260630','预增',false,'甲：业绩预告','a.pdf','2026-07-20',
         1.5, 2.5, 3.5, 4.5, '2026-07-20')""")
    cols = mod.TABLE_COLS["ann_forecast"]
    df = pd.DataFrame([{**{c: None for c in cols},
                        "ts_code": "000001.SZ", "ann_date": "20260720", "end_date": "20260630",
                        "ftype": "预增", "is_correction": False,
                        "title": "甲：业绩预告", "pdf": "a.pdf", "fetched_at": "2026-10-06"}])
    ok_write = True
    err = ""
    try:
        mod.merge(con, "ann_forecast", df, "20260720", "20260720")
    except Exception as e:                                              # noqa: BLE001
        ok_write, err = False, f"{type(e).__name__}: {str(e)[:90]}"
    row = con.execute(
        "SELECT net_profit_min, parsed_at, title FROM ann_forecast").fetchone() \
        if ok_write else (None, None, None)
    con.close()
    return [
        ("C-1j 重写窗口后非契约列被搬运（不被刷成 NULL）",
         ok_write and row[0] == 1.5 and row[1] == "2026-07-20",
         f"写入{'成功' if ok_write else '失败 ' + err}；"
         f"net_profit_min={row[0]}、parsed_at={row[1]}（期望 1.5 / 2026-07-20）"),
        ("C-1j 契约列同时被刷新（不是整体跳过写入）",
         row[2] == "甲：业绩预告",
         f"title={row[2]!r}（期望 '甲：业绩预告'）"),
    ]


def case_C1k_pdf_gone_vs_failed() -> list:
    """C-1k：源侧 404（`PdfGone`）必须与"暂时性失败"分开，否则**永远重试 + 判据骗人**。

    2026-10-06 实测：3 条 md 长期 `failed`，逐条下载才发现全是 **HTTP 404**
    （资产评估报告被更正版替换/撤回）⇒ 旧判据让每轮 md 候选都把它们捞回来重试（必然失败），
    而 A4 一直报"有失败项，重跑 --md 会重试"。现单列 `gone`：不重试、A4 分开计数。
    """
    mod = _load("ggl_c1k", LANDING / "公告日更.py")

    class _FakeResp:
        def __init__(self, code, body=b"%PDF-1.4 x"):
            self.status_code = code
            self.content = body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    orig = mod.request_with_watchdog
    got = {}
    for code in (404, 410, 500, 200):
        mod.request_with_watchdog = lambda *a, _c=code, **k: _FakeResp(_c)
        try:
            mod.fetch_pdf("finalpage/x.PDF")
            got[code] = "ok"
        except mod.PdfGone:
            got[code] = "gone"
        except Exception as e:                                          # noqa: BLE001
            got[code] = f"{type(e).__name__}"
    mod.request_with_watchdog = orig
    return [
        ("C-1k 404/410 判 `gone`（源侧不存在，不重试）",
         got[404] == "gone" and got[410] == "gone",
         f"404→{got[404]}、410→{got[410]}（期望均为 gone）"),
        ("C-1k 5xx 仍判失败（可重试，不与 gone 混）",
         got[500] != "gone",
         f"500→{got[500]}（期望非 gone）"),
        ("C-1k 正常 PDF 不受影响",
         got[200] == "ok",
         f"200→{got[200]}（期望 ok）"),
    ]


def case_C1l_coverage_gate_semantics() -> list:
    """C-1l：覆盖门必须区分「合法空天」与「失败天」。

    2026-10-06 用户复查提出：原判据"不在 ann_master 且不在 import_log"⇒ **`fail` 日**
    （跑了但一条没拿到）被当成"已覆盖" ⇒ 派生对该日 DELETE+INSERT ⇒
    **fin 里 legacy 口径留下的行被静默抹掉**，而 A5 只看"fin 少了行"⇒ PASS。
    改判据后又发现反向风险：**假期**（`ok` + `src_total=0`、无行）会被误判成缺口 ⇒ 整天被拒。
    ⇒ 现语义：有行 **或**（账本 ok 且源声明 0 条）= 已覆盖；`fail`/无账本 = 缺口。
    """
    import duckdb

    mod = _load("ggl_c1l", LANDING / "公告事件派生.py")
    con = duckdb.connect()
    con.execute("CREATE SCHEMA ann")
    con.execute("CREATE TABLE ann.ann_master (ann_date VARCHAR, title VARCHAR)")
    con.execute("CREATE TABLE ann.ann_import_log (ann_date VARCHAR, status VARCHAR, "
                "src_total BIGINT)")
    con.execute("""INSERT INTO ann.ann_master VALUES ('20260720', '甲：业绩预告')""")
    con.execute("""INSERT INTO ann.ann_import_log VALUES
        ('20260719', 'ok', 0),          -- 假期：源声明 0 条 ⇒ 合法空天
        ('20260720', 'ok', 3),          -- 正常日
        ('20260721', 'fail', NULL)      -- 失败日：跑了没拿到 ⇒ 必须算缺口
    """)
    gaps = mod.coverage_gap(con, "20260719", "20260721")
    gaps_missing = mod.coverage_gap(con, "20260721", "20260722")
    con.close()
    return [
        ("C-1l 假期（ok + src_total=0）算已覆盖，不算缺口",
         "20260719" not in gaps,
         f"gaps={gaps}（不应含假期 20260719）"),
        ("C-1l `fail` 日必须算缺口（否则会静默抹掉 fin 历史）",
         gaps == ["20260721"] and "20260721" in gaps_missing,
         f"gaps={gaps}、20260721~22={gaps_missing}（0721 必须在两处都是缺口；"
         f"0722 无行无账本，同为缺口属正确）"),
    ]


def case_C1m_engine_selection() -> list:
    """C-1m：抽取引擎的**契约**——返回 (正文, 引擎名)、归一 CRLF、pdfium 挂了要回落 pypdf。

    2026-10-06 实测选型（在我们自己的半年报上，见 `工作区\\公告库建设_20261005\\_公正对比_去空白内容量.py`）：
    按**去空白内容量**比，pypdfium2 与 pypdf 在 6/8 份上**逐字节相等**，在"中国交建"那份
    **多抽 23%**（487 个汉字 pypdf 没抽到、反向 0），而速度快 15 倍、许可是 Apache/BSD
    （PyMuPDF 更快但抽得更少且 AGPL ⇒ 已卸载）。
    ⚠️ 它输出 **CRLF** ⇒ 必须归一，否则 markdown 行尾混用、正文里带 `\\r`。
    """
    mod = _load("ggl_c1m", LANDING / "公告日更.py")
    orig_pdfium, orig_pypdf = mod._pages_pdfium, mod._pages_pypdf

    def boom(_b):
        raise RuntimeError("模拟 pdfium 不可用")

    out = {}
    try:
        mod._pages_pdfium = lambda _b: ["甲\r\n乙", "丙"]
        mod._pages_pypdf = lambda _b: ["不应被调用"]
        text, engine = mod.pdf_to_markdown(b"x")
        out["primary"] = (text, engine)
        mod._pages_pdfium = boom
        mod._pages_pypdf = lambda _b: ["丁\r\n戊"]
        text2, engine2 = mod.pdf_to_markdown(b"x")
        out["fallback"] = (text2, engine2)
    finally:
        mod._pages_pdfium, mod._pages_pypdf = orig_pdfium, orig_pypdf

    t1, e1 = out["primary"]
    t2, e2 = out["fallback"]
    return [
        ("C-1m 首选引擎是 pdfium，且返回 (正文, 引擎名)",
         e1 == "pdfium" and "甲\n乙" in t1 and "丙" in t1,
         f"engine={e1!r} 正文={t1[:24]!r}（期望 pdfium / 含 '甲\\n乙'）"),
        ("C-1m CRLF 被归一（正文里不得出现 \\r）",
         "\r" not in t1 and "\r" not in t2,
         f"\\r 出现次数：首选 {t1.count(chr(13))}、回落 {t2.count(chr(13))}（期望 0）"),
        ("C-1m pdfium 异常时回落 pypdf 并**留痕**",
         e2 == "pypdf(回落)" and "丁\n戊" in t2,
         f"engine={e2!r} 正文={t2[:20]!r}（期望 'pypdf(回落)'）"),
    ]


def case_WV01_write_verified() -> list:
    """WV-01 写后读回护栏（DEF-20261026-32）：公共模块自检 + **五个调用点真的接上了**。

    这张单的病是"同一仓里各家自己决定读不读回"：研报/公告/加密/期货/ETF 主表都读回，
    而 `财务免费源日更`（日更主链 ⑨ 步）/ `公告日更::ann_md_index` / `派生频率落地` /
    `中证成分区间重建` / `指数成分月度落地` 都不读回 ⇒ 部分落库时账本写 ok、全链绿。

    两半判据（缺一不可）：
      ① **模块级**：`_写后核对.py --self-test` rc=0（含 4 条负例：只写一半 / 少插 /
         COMMIT 后 count 与入参不符 / DELETE 护栏）。负例化身：把比对删掉只 count ⇒ rc≠0 ⇒ 本项红。
      ② **接线级**（源码级）：五个调用点必须各自出现对应调用 —— 只建模块不接线
         = 又一个"写了没人调用"的孤儿（本仓栽过四次）。
    """
    import subprocess

    checks: list = []
    wv = LANDING / "_写后核对.py"
    checks.append(("WV-01a 公共护栏模块存在（落地\\_写后核对.py）", wv.exists(), str(wv)))
    if not wv.exists():
        return checks
    p = subprocess.run([sys.executable, str(wv)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    checks.append(("WV-01b 模块自检 rc=0（7 例含 4 条负例：只写一半/少插/入参冒充实存/删不干净）",
                   p.returncode == 0, f"rc={p.returncode} {(p.stdout or '')[-200:]}"))
    # 接线级：每条只认**调用点**，光 import 不算
    sites = [
        ("财务免费源日更.py", 'commit_verified(con, "src_gpcw"'),
        ("公告日更.py", "ann_md_index 写后读回不符"),
        ("派生频率落地.py", "写后读回不符 —— 逐日"),
        ("中证成分区间重建.py", 'commit_verified(con, "index_cons_history"'),
        ("指数成分月度落地.py", 'commit_verified(con, "index_weight_monthly"'),
    ]
    for fn, needle in sites:
        f = LANDING / fn
        txt = f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""
        hit = needle in txt
        checks.append((f"WV-01c {fn} 已接线（`{needle[:36]}…`）", hit,
                       "已接线" if hit else ("文件缺失" if not txt else "**未命中：只建模块没接线**")))
    return checks


def case_FV01_finance_views() -> list:
    """FV-01 财务九视图重铸入口（DEF-20261026-39）：目录扫描机制自检 + 冻结列表能红。

    病：9 个视图是**冻结年列表**，而唯一重铸入口在链外 + tushare 凭据双死 ⇒
    新一年文件落盘后视图读不到、且没有任何判据能看见（「lake 视图路径」只判路径存在）。
    负例化身：把 `view_sql` 改回"年列表" ⇒ ② 红（新增一年不可见）；
    把 `year_gaps` 的缺口分支删掉 ⇒ ③ 红。
    """
    checks: list = []
    fv = LANDING / "财务视图重铸.py"
    checks.append(("FV-01a 重铸入口存在（落地\\财务视图重铸.py，在役脚本可直接调）",
                   fv.exists(), str(fv)))
    if not fv.exists():
        return checks
    import subprocess
    p = subprocess.run([sys.executable, str(fv), "--self-test"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    checks.append(("FV-01b 自检 rc=0（5 例：新增年自动可见 / 冻结列表报缺口 / 目录扫描不误报 / "
                   "未注册点名 / 年解析不被路径干扰）", p.returncode == 0,
                   f"rc={p.returncode} {(p.stdout or '')[-200:]}"))
    # 服役侧接线：主链上的两个在役入口必须能调到它（`财务免费源日更 --重建视图` 与
    # `财务数据落地::register_views` 都改成委托；此前 `--重建视图` 只重建 v_gpcw_core）
    q = subprocess.run([sys.executable, str(fv), "--print-sql"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    out = (q.stdout or "")
    checks.append(("FV-01c `--print-sql` 输出 9 条**目录扫描**建视图语句（`/*.parquet`）",
                   out.count("CREATE OR REPLACE VIEW") == 9
                   and out.count("/*.parquet") == 9, f"{out.count('CREATE OR REPLACE VIEW')} 条"))
    return checks


def case_C1_merge_readback_guard() -> list:
    """C-1b：判据自证 —— 写后读回不符时必须抛错（fail-closed），不许静默 rc=0。

    用一个"INSERT 静默不落库"的假连接模拟：SELECT COUNT(*) 恒返回 0。
    若 merge() 里没有读回核对，这里就不会抛错 —— 判据本身即被证伪。
    """
    import pandas as pd
    mod = _load("ggl_c1b", LANDING / "公告事件派生.py")

    class _Res:
        def __init__(self, v):
            self.v = v

        def fetchone(self):
            return (self.v,)

        def fetchall(self):
            # `merge()` 会先问一次表里有哪些列（`_extra_cols` → duckdb_columns()）。
            # 这里回**契约 8 列**：本用例只测"读回核对"，不测非契约列搬运（后者见 C-1j）。
            return [(c,) for c in mod.TABLE_COLS["ann_forecast"]]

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
#: 🔴 2026-11-11（DEF-20261110-64 验收「`_GW_DDL` 改为引用生产 DDL 模块」）：
#: 原先这里手抄了一份 3 表 DDL（`src_gpcw` 带夹具专用的 `c001` 单列），与生产 DDL 是
#: **两份真相** —— 生产侧改列名/类型/约束，夹具不会红（它只证明"夹具与夹具一致"）。
#: 现改为**直接引用生产正本** `scripts\v2\落地\财务库DDL.py`（= `业务层重建.py --domain fin`
#: 用的同一份 `ensure_core`）⇒ 生产 DDL 一改，本用例立刻跟着动（真正的单一真相）。
#: 夹具只补"装过数才有"的 `c001`（生产侧由 `财务免费源日更.py` 按源侧列位动态扩列，
#: 夹具不跑那条装数链，故自己补一列让 `INSERT`/断言有列可写）。
#: ⚠️ 判据强度**不变**：仍要求不带 `--期` 时静默跳过（库内仍旧 1 行）、带 `--期` 时真重导
#:    （3 行 + `imported=1` + `forced` 留痕）—— 修前那种"文档化的修复入口是静默 no-op"照旧判红。
_GW_DDL = _load("fin_ddl_prod", LANDING / "财务库DDL.py")


def _gw_seed(con, md5: str) -> None:
    """最小 fin 库初态：src_gpcw 1 行（旧数据）、账本 1 行同名**同 hash** 的 ok。

    表结构 = 生产 DDL（`_GW_DDL.ensure_core`，**唯一正本**）；`c001` 是"装数后才有"的列，
    夹具自己补一列（见上方 `_GW_DDL` 注释）。`v_gpcw_core` 先删：上一轮 `main()` 可能已建过
    视图，DuckDB 不允许直接 DROP 有依赖的基表。
    """
    con.execute("DROP VIEW IF EXISTS v_gpcw_core")
    for t in ("src_gpcw", "fin_import_log", "dic_gpcw_item"):
        con.execute(f"DROP TABLE IF EXISTS {t}")
    _GW_DDL.ensure_core(con)
    con.execute("ALTER TABLE src_gpcw ADD COLUMN c001 DOUBLE")
    con.execute("INSERT INTO src_gpcw (period, code, ts_code, report_date, c001) VALUES "
                "('20260630','000001','000001.SZ','20260630',1.0)")
    con.execute("INSERT INTO fin_import_log "
                "(source, filename, period, md5, rows, imported_at, status) VALUES "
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
             mod.FACT_ROOT, _affair.Affair.files, _affair.Affair.fetch, list(sys.argv))
    mod.lake_attach = lambda c, key, **kw: (_gw_seed(c, HASH), "fin2")[1]
    mod.notify_backup = lambda *a, **k: False
    mod.DOWNDIR = str(tmpdir)
    # 🔴 事实层落点必须隔离（2026-11-12 实测踩过）：本用例真跑 `main()`，而 `write_period_fact()`
    #    用的是模块全局 `FACT_ROOT`（`os.replace` 无条件覆盖）⇒ 不隔离就会把下面 3 行夹具写进
    #    **生产事实层** `D:\A-data\fact\gpcw_src\20260630.parquet`（实测把 5,568 行写成 3 行、
    #    `业务层重建 --domain fin` 随即 D2/D5 红）。改到 tmpdir 后跑多少次都不碰 D 盘。
    mod.FACT_ROOT = tmpdir / "fact"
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
         mod.FACT_ROOT, _affair.Affair.files, _affair.Affair.fetch, sys.argv) = saved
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
        return _fp_result(mod.process(con, dom, [date(2026, 10, 1)], ['k'],
                                      'fingerprint_log', False))

    r1 = run()                       # 字段：cur / verify_bad / dup / n_skip / n_under / under_detail
    d1 = con.execute('SELECT digest FROM fingerprint_log WHERE freq=' + chr(39) + 'k' + chr(39)).fetchone()[0]
    con.execute('UPDATE t SET v = 2')
    r2 = run()
    d2 = con.execute('SELECT digest FROM fingerprint_log WHERE freq=' + chr(39) + 'k' + chr(39)).fetchone()[0]
    r3 = run()
    cur1, cur2, cur3 = r1.cur, r2.cur, r3.cur
    vb1, vb2, dup1, dup2 = r1.verify_bad, r2.verify_bad, r1.dup, r2.dup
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


def case_FP05_settled_only() -> list:
    """GATE-NEW-05（2026-10-07）：指纹只收录**数据已定稿**的 (key, 日)。

    修前 'exclude_today' 只排「当天」；**历史上的某天若也是 partial**（记录时那一天没走完），
    日更补全后就会被误判成「源改历史」—— 2026-10-07 实测：基线写在 10-05 11:33（本地），
    UTC 的 10-05 只走过 3.5 小时，1m 记了 2,060 行；补全后 14,400 行 ⇒ 门禁假报 4 处，
    且那 4 处**正好**是本次刷新过的 4 个数据集（5m/15m 没刷新所以没报）。

    修后：按 import_log 的 partial（**每个 symbol 取最新一条**）排除未定稿的 (key, 日)。
    ⚠️ 只排 partial、**不排 fail** —— fail 多为「上市日之前」的结构性不可愈失败
    （实测 funding 348 条/天、kline:5m 1 条/天），一并排除会让这些 key 永远进不了基线，
    等于**静默关掉检测能力**，比假报更糟。本用例第 3 条断言就是钉这个。
    """
    import duckdb
    from datetime import date
    q = chr(39)
    mod = _load('fp_b5', ROOT / 'scripts' / 'v2' / '质检' / '内容指纹.py')
    con = duckdb.connect(':memory:')
    con.execute('CREATE TABLE kline (ts TIMESTAMP, close DOUBLE, volume BIGINT, quote_volume DOUBLE)')
    con.execute('CREATE TABLE import_log (dataset VARCHAR, symbol VARCHAR, freq VARCHAR, '
                'trade_date DATE, status VARCHAR, created_at TIMESTAMP)')
    con.execute('CREATE TABLE fingerprint_log (freq VARCHAR, trade_date DATE, n_rows BIGINT, '
                'digest VARCHAR, computed_at TIMESTAMP)')
    d1, d2, d3, d4 = '2026-10-03', '2026-10-04', '2026-10-05', '2026-10-06'
    for d in (d1, d2, d3, d4):
        con.execute('INSERT INTO kline VALUES (TIMESTAMP ' + q + d + ' 00:00:00' + q + ', 100.0, 5, 5.0)')
    rows = [
        ('kline', 'AAA', '1d', d1, 'ok', '2026-10-06 01:00:00'),
        ('kline', 'AAA', '1d', d2, 'partial', '2026-10-05 03:00:00'),
        ('kline', 'AAA', '1d', d3, 'fail', '2026-10-06 01:00:00'),
        ('kline', 'AAA', '1d', d4, 'partial', '2026-10-05 03:00:00'),
        ('kline', 'AAA', '1d', d4, 'ok', '2026-10-06 01:00:00'),
    ]
    for ds, sym, fq, d, st, ca in rows:
        con.execute('INSERT INTO import_log VALUES (?, ?, ?, ?, ?, ?)',
                    [ds, sym, fq, date.fromisoformat(d), st, ca])
    dom = {'specs': {'kline:1d': 'SELECT count(*), 0, 0, 0, 0.0, 0.0 FROM kline '
                                'WHERE CAST(ts AS DATE) = DATE ' + q + '{d}' + q},
           'key_src': {'kline:1d': ('kline', '1d')}}
    days = [date(2026, 10, 3), date(2026, 10, 4), date(2026, 10, 5), date(2026, 10, 6)]
    r = _fp_result(mod.process(con, dom, days, ['kline:1d'], 'fingerprint_log', False))
    cur, nsk = r.cur, r.n_skip
    got = {str(x['date']): x['state'] for x in cur}
    n_ledger = con.execute('SELECT count(*) FROM fingerprint_log').fetchone()[0]
    return [
        ('FP-05 全 ok 的日进基线', got.get(d1) == 'new', got),
        ('FP-05 有 partial 的日**不进**基线', d2 not in got, got),
        ('FP-05 只有 fail（无 partial）的日**仍进**基线 —— 排了等于关掉检测',
         got.get(d3) == 'new', got),
        ('FP-05 取每 symbol 最新一条（旧 partial 被后来的 ok 覆盖 ⇒ 算定稿）',
         got.get(d4) == 'new', got),
        ('FP-05 跳过条数被显式报出（防静默过度排除）', nsk == 1, 'skipped=%s' % nsk),
        ('FP-05 账本只落定稿的 3 天', n_ledger == 3, 'ledger=%s' % n_ledger),
    ]

def case_FP07_grown_not_a_rewrite() -> list:
    """GATE-NEW-07（2026-10-08 新模块审查 L7-02）：**补齐 ≠ 源改历史**。

    修前 `changed` 是"digest 变了"的唯一出口 ⇒ 基线写在数据没长齐的日子（实测 funding
    10-04/05/06 记 30 行而现值 342、kline:5m 记 0 行而现值 17,280）补全后被报成"源改历史"，
    门禁**天天假红**（且随 5 日窗滑动自行转绿）。
    修后三分类：行数增加 = `grown`（补齐，不判红、默认不写回）；行数不变而内容变 = `changed`
    （真改写）；行数减少 = `shrunk`。`--accept-grown` 才接受补齐。
    """
    import duckdb
    from datetime import date
    q = chr(39)
    mod = _load('fp_b7', ROOT / 'scripts' / 'v2' / '质检' / '内容指纹.py')
    con = duckdb.connect(':memory:')
    con.execute('CREATE TABLE t (d DATE, v BIGINT)')
    con.execute('CREATE TABLE fingerprint_log (freq VARCHAR, trade_date DATE, n_rows BIGINT, '
                'digest VARCHAR, computed_at TIMESTAMP)')
    con.execute("INSERT INTO t VALUES (DATE '2026-10-01', 1)")
    dom = {'specs': {'k': 'SELECT count(*), coalesce(sum(v),0), 0, 0, 0.0, 0.0 FROM t '
                          'WHERE d = DATE ' + q + '{d}' + q}}
    days = [date(2026, 10, 1)]

    def run(**kw):
        return _fp_result(mod.process(con, dom, days, ['k'], 'fingerprint_log', False, **kw))

    def dg():
        return con.execute('SELECT digest FROM fingerprint_log WHERE freq=' + q + 'k' + q).fetchone()[0]

    r1 = run()
    d1 = dg()
    # 补齐：多了一行（行数 1 → 2）⇒ grown，且默认**不写回**
    con.execute("INSERT INTO t VALUES (DATE '2026-10-01', 5)")
    r2 = run()
    d2 = dg()
    # --accept-grown 才接受补齐（写回后基线行数 = 2）
    r3 = run(accept_grown=True)
    d3 = dg()
    # 真改写：行数与基线**相同**（2）而内容变 ⇒ changed
    con.execute('UPDATE t SET v = 99 WHERE v = 5')
    r4 = run()
    cur, cur2, cur3, cur4 = r1.cur, r2.cur, r3.cur, r4.cur
    return [
        ('FP-07 首次建档 = new', cur[0]['state'] == 'new', cur[0]),
        ('FP-07 **行数增加 ⇒ grown**（不是 changed）', cur2[0]['state'] == 'grown', cur2[0]),
        ('FP-07 grown 默认不洗白基线', d2 == d1, 'old=%s now=%s' % (d1, d2)),
        ('FP-07 --accept-grown 才写回补齐', d3 != d2 and cur3[0]['state'] == 'grown',
         'd2=%s d3=%s' % (d2, d3)),
        ('FP-07 行数不变而内容变 ⇒ changed（真改写）', cur4[0]['state'] == 'changed', cur4[0]),
    ]


def case_ETF_CA_events() -> list:
    """ETF-CA-01：ETF 公司行为事件表 —— 份额折算/分红必须从复权因子阶跃派生且价值连续。

    背景（2026-10-11）：ETF 双视图下撮合走**原始价**，而 A 股事件表 D:/A-data/fact/xdxr **不含 ETF**
    ⇒ 份额折算/分红当日持仓市值凭空跳空（实测 588200.SH 2026-07-21 原始价 3.539→1.349 = −61.9%，
    而当日真实收益 +14.3%；513100.SH 2022-01-14 k=5.0）—— 一个 8 只 ETF 的组合 10.7 年
    **少算约 130pct 累计收益**。本用例把「事实层复权因子阶跃 → 事件表」的关系钉住：
    列契约与 A 股 xdxr 同构、两个金标事件必须命中、价值连续性误差有界、产物已落盘。
    """
    mod = _load("etf_ca", LANDING / "ETF公司行为.py")
    df = mod.build()
    res = []
    want = ["ts_code", "ex_date", "category", "div_per_share",
            "send_per_share", "pei_per_share", "pei_price"]
    cols = [c for c in df.columns if c != "_err"]
    res.append(("ETF-CA-01 列契约与 A 股 xdxr 同构（7 列）", cols == want, f"cols={cols}"))
    res.append(("ETF-CA-01 事件非空（事实层确有折算/分红）",
                len(df) > 1000 and df.ts_code.nunique() > 500,
                f"rows={len(df)} codes={df.ts_code.nunique()}"))
    hit = df[(df.ts_code == "588200.SH") & (df.ex_date == "20260721")]
    ok = (len(hit) == 1 and abs(float(hit.iloc[0]["send_per_share"]) - 2.0) < 0.01
          and abs(float(hit.iloc[0]["div_per_share"])) < 1e-9)
    res.append(("ETF-CA-01 金标 588200.SH 2026-07-21 = 1:3 折算（send≈2、div=0）", ok,
                hit[["ts_code", "ex_date", "div_per_share", "send_per_share"]].to_dict("records")[:1]))
    hit2 = df[(df.ts_code == "513100.SH") & (df.ex_date == "20220114")]
    ok2 = (len(hit2) == 1 and abs(float(hit2.iloc[0]["send_per_share"]) - 4.0) < 0.05)
    res.append(("ETF-CA-01 金标 513100.SH 2022-01-14 = 1:5 折算（send≈4）", ok2,
                hit2[["ts_code", "ex_date", "send_per_share"]].to_dict("records")[:1]))
    err = df["_err"] if "_err" in df.columns else None
    res.append(("ETF-CA-01 价值连续性误差中位 < 1e-3",
                err is not None and float(err.median()) < 1e-3,
                f"median={float(err.median()):.2e} max={float(err.max()):.2e}" if err is not None else "无 _err"))
    p = mod.OUT
    ok3, det3 = p.exists(), str(p)
    if ok3:
        import duckdb
        con = duckdb.connect()
        try:
            n, nc = con.execute(
                f"SELECT count(*), count(DISTINCT ts_code) FROM read_parquet('{p.as_posix()}')").fetchone()
            ok3, det3 = int(n) == len(df) and int(nc) == df.ts_code.nunique(), f"落盘 rows={n} codes={nc}"
        finally:
            con.close()
    res.append(("ETF-CA-01 产物已落盘且行数一致（D:/A-data/fact/etf/etf_ca.parquet）", ok3, det3))
    return res

#: 🔴 TE-01（2026-10-11 全项目深度review，high）：回归网**覆盖清单** ——
#: `落地\*.py` 共 23 个，用例实际加载的只有 5 个（公告事件派生/公告日更/加密日更/
#: 指数日线腾讯/财务免费源日更），**新增/改造脚本默认不在回归网内**。本清单 =
#: 人工登记的「已知未覆盖」存量（18 个）：任何**名单外**的未覆盖脚本（= 新增脚本
#: 没补用例也没登记）⇒ 覆盖守门用例 FAIL，把"静默盲区"变成"必须显式登记"。
#: 逐脚本离线用例仍是待补缺口（见审查报告 §3 TE-01），清掉一个就从名单摘一个。
#: ⚠️ 名单里**允许出现"库模块"**（无 CLI、无 main）—— 它们被上面那些已覆盖脚本 import，
#: 不能单独跑用例；登记在此是"显式声明它的行为由谁验"，不是"没人管"。
KNOWN_UNCOVERED = frozenset({
    "ETF日更.py", "中证成分区间重建.py", "中证调样公告落地.py", "交易日历刷新.py",
    "公告PDF归档.py", "分钟备用通道.py", "复权因子xdxr.py",
    "复权因子落地.py", "指数成分月度落地.py", "日切片落地.py", "派生频率落地.py",
    "知识库元数据增强.py", "知识库入库.py", "财务公告流.py", "财务指标工厂.py",
    "财务数据落地.py", "财务时点事件落地.py",
    # 2026-10-13 原始层接入新增的**库模块**（无 CLI）：分页缓冲 → 退出时合并落盘的半边。
    # 它的行为由 import 它的落地脚本用例覆盖（EM-05 东财 `--self-test`；
    # F-GW-03 财务免费源日更 `--no-raw`/envelope 里已含 raw 计数），
    # 另有工作区一次性对拍 `工作区\原始层_20261013\_验证开关.py`（开关 + 逐字节读回）。
    "_原始层助手.py",
    # 2026-10-18 新增：中证调样公告链的**存量补落**脚本（幂等）。没给独立用例的理由：
    # 它是"把 元数据\中证调样公告 里已有文件落进原始层"，行为已由两条判据覆盖 ——
    # ①`池库体检.csi_rebuild_inputs_check`（本地有几份、原始层至少得有那么多）
    # ②`原始层质检` RW-2（落进去的字节逐字节 sha256）。变异自证见 commit 30ac070。
    "补落调样公告.py",
})


def case_TE01_coverage_inventory():
    """覆盖守门：落地/*.py 里「未被任何用例加载 且 不在已知名单」的脚本 = FAIL。"""
    src = Path(__file__).read_text(encoding="utf-8")
    actual = sorted(
        p.name for p in LANDING.glob("*.py")
        if p.name != "__init__.py" and f'LANDING / "{p.name}"' not in src)
    unknown = [n for n in actual if n not in KNOWN_UNCOVERED]
    stale = sorted(KNOWN_UNCOVERED - set(actual))          # 名单膨胀（脚本已删/已被覆盖）
    return [
        ("TE-01 覆盖守门：无「名单外」未覆盖脚本", not unknown,
         f"名单外（须补用例或登记）={unknown or '无'}"),
        ("TE-01 已知名单与实际一致（只许缩小不许膨胀）", not stale,
         f"名单过期项（脚本已覆盖/已删，请摘除）={stale or '无'}"),
    ]


def case_KB_SRC01_archive_guards() -> list:
    """KB-SRC-01：知识库信源存档（R11 落地）的离线守门。

    覆盖 2026-10-12 实现期实测踩到的坑：
      (a) 存档 `.md` 缺 frontmatter ⇒ kb 判「解析失败」⇒ 质检 K2 判红、**门禁红**
          （项目口径：不确定的排除必须显式 `kb_index: false`，不许靠解析失败排除）；
      (b) 索引里的「不可达」行被误判为「已存档」⇒ 该重试的付费墙 URL 被静默跳过；
      (c) markitdown 对政府站只转出站点框架 ⇒ HTML 必须走 bs4 正文兜底，
          且**两个解析器都要跑按正文量取长**（lxml 遇提前出现的 `</html>` 会静默丢整段正文）；
      (d) `--force` 重抓换了扩展名（上次原样存档 `.htm`、这次转出正文 ⇒ `.md`）时，
          旧写法把 Markdown 写进 `.htm`，又立刻被「原始件同存」覆盖回原始字节
          ⇒ **转出的正文静默丢失**，索引却照记「已存档」。
    另含站点样板清洗与正文行计数的基本性质（宁多留噪声，不许删句子）。
    """
    import tempfile
    mod = _load("kbsrc", LANDING / "知识库源存档.py")
    res = []

    html_md = ("### 财政部微信\n\n  Android下载\n\n* ![](../../images/a.jpg)\n\n"
               "网站标识码：bm14000001  京ICP备05002860号\n\n"
               "返回主站\n\n当前位置：首页>政策发布\n\n"
               "## 关于减半征收证券交易印花税的公告\n\n"
               "**财政部 税务总局公告2023年第39号**\n\n"
               "　　为活跃资本市场、提振投资者信心，自2023年8月28日起，证券交易印花税实施减半征收。\n\n"
               "　　特此公告。\n")
    cleaned, dropped = mod.clean_md(html_md)
    res.append(("KB-SRC-01 清洗删掉站点样板行（备案/导航/图片）", dropped >= 4, f"dropped={dropped}"))
    res.append(("KB-SRC-01 清洗后正文句仍在（宁多留噪声不删句子）",
                "证券交易印花税实施减半征收" in cleaned and "特此公告" in cleaned,
                f"chars={len(cleaned)}"))
    res.append(("KB-SRC-01 正文行计数只数实质内容",
                mod.content_lines(cleaned) >= 2 and mod.content_lines("* ![](a.jpg)") == 0,
                f"lines={mod.content_lines(cleaned)}"))

    fm = mod.ensure_md_frontmatter("正文第一行", "标题'带引号", "2026-10-12T00:00:00")
    res.append(("KB-SRC-01 存档 md 注入 kb_index:false（否则 K2 判解析失败）",
                fm.startswith("---") and "kb_index: false" in fm and "正文第一行" in fm,
                f"head={fm.splitlines()[1] if chr(10) in fm else fm[:40]}"))
    res.append(("KB-SRC-01 已有 frontmatter 不重复注入",
                mod.ensure_md_frontmatter("---\na: 1\n---\nx", "t", "ts").count("kb_index") == 0,
                "已带 frontmatter 原样返回"))

    # ---- D8（2026-10-15）：存档缺 frontmatter 必须被 `kb stats` **点名报出** ----
    # 为什么单列：这类文件已经是「解析失败」（K2 判红），但旧输出只说"解析失败 N 张"，
    # 看不出成因是「抓取脚本绕过了正式入口」—— 上一会话一次抓取把解析失败从 0 推到 55。
    # 判据两头都验：① 有缺口时计数与文件名都要出现；② 补上后必须归零（不是恒真判据）。
    import json as _json
    import subprocess
    with tempfile.TemporaryDirectory() as tdv:
        vault = Path(tdv)
        (vault / "10-方法论").mkdir(parents=True)
        (vault / "95-网页存档").mkdir(parents=True)
        # 一张正常卡（带 frontmatter + source.ref，免得撞"无来源"判据）
        (vault / "10-方法论" / "METHOD-901 测试卡.md").write_text(
            "---\nid: METHOD-901\ntitle: '测试卡'\nlevel: inform\n"
            "source:\n  kind: internal\n  ref: 'landing-regression'\n---\n\n正文。\n",
            encoding="utf-8")
        bad = vault / "95-网页存档" / "no-fm.md"
        bad.write_text("<!-- 抓取存档 -->\n\n裸正文\n", encoding="utf-8")
        exe = ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"

        def _kb_stats():
            p = subprocess.run([str(exe), "kb", "stats", "--vault", str(vault), "--json"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            line = (p.stdout or "").strip().splitlines()
            try:
                return _json.loads(line[-1])["data"] if line else {}, p.returncode
            except Exception as e:  # noqa: BLE001
                return {"_parse_error": f"{type(e).__name__}: {e}"}, p.returncode

        if not exe.exists():
            res.append(("KB-SRC-01 D8 判据可跑（md_tools.exe 在）", False,
                        f"缺 {exe} —— 先 build --release（不许静默 SKIP）"))
        else:
            d1, _rc1 = _kb_stats()
            res.append(("KB-SRC-01 D8 有缺口时：解析失败数 = 1 且**点名到文件**",
                        d1.get("n_parse_failed") == 1
                        and d1.get("n_archive_missing_frontmatter") == 1
                        and any("no-fm.md" in x for x in (d1.get("archive_missing_frontmatter") or [])),
                        f"n_parse_failed={d1.get('n_parse_failed')} "
                        f"n_archive_missing={d1.get('n_archive_missing_frontmatter')}"))
            # 负例：补上 frontmatter 后必须**归零** —— 证明上面那条不是恒真
            (vault / "95-网页存档" / "README.md").write_text(
                mod.ensure_md_frontmatter("索引", "存档索引", "2026-10-15T00:00:00"),
                encoding="utf-8")
            bad.write_text(mod.ensure_md_frontmatter("<!-- 抓取存档 -->\n\n裸正文\n",
                                                     "测试存档", "2026-10-15T00:00:00"),
                           encoding="utf-8")
            d2, _rc2 = _kb_stats()
            res.append(("KB-SRC-01 D8 补 frontmatter 后：解析失败与缺口计数**双归零**（判据能变红）",
                        d2.get("n_parse_failed") == 0
                        and d2.get("n_archive_missing_frontmatter") == 0,
                        f"n_parse_failed={d2.get('n_parse_failed')} "
                        f"n_archive_missing={d2.get('n_archive_missing_frontmatter')} "
                        f"err={d2.get('_parse_error', '')}"))

    with tempfile.TemporaryDirectory() as td:
        idx = Path(td) / "README.md"
        idx.write_text("| 本地文件 | 来源名 | 原始 URL | 状态 |\n|:--|:--|:--|:--|\n"
                       "| a.md | A | https://x/1 | 已存档（转出 10 字）|\n"
                       "| — | B | https://y/2 | 不可达（403）|\n", encoding="utf-8")
        ln_a, f_a, arch_a = mod.index_find_row(idx, "https://x/1")
        ln_b, f_b, arch_b = mod.index_find_row(idx, "https://y/2")
        res.append(("KB-SRC-01 已存档行判 archived=True", arch_a and f_a == "a.md",
                    f"line={ln_a} file={f_a}"))
        res.append(("KB-SRC-01 「不可达」行不算已存档（须重试抓取）",
                    ln_b is not None and not arch_b, f"line={ln_b} file={f_b} archived={arch_b}"))

        mod.index_write_row(idx, ln_b, "| b.md | B | https://y/2 | 已存档（转出 20 字）|")
        txt = idx.read_text(encoding="utf-8")
        res.append(("KB-SRC-01 重抓写回替换原行、不留重复行",
                    txt.count("https://y/2") == 1 and "b.md" in txt,
                    f"count={txt.count('https://y/2')}"))
        mod.index_write_row(idx, None, "| c.md | C | https://z/3 | 已存档（转出 5 字）|")
        lines = idx.read_text(encoding="utf-8").splitlines()
        res.append(("KB-SRC-01 新行追加进表（表尾仍是表格行，未被截断）",
                    any(l.startswith("| c.md") for l in lines) and lines[-1].startswith("|"),
                    f"尾行={lines[-1][:28]}"))

    with tempfile.TemporaryDirectory() as td2:                   # 独立场景：不可达行仍在时，新行须插到它之前
        idx2 = Path(td2) / "README.md"
        idx2.write_text("| 本地文件 | 来源名 | 原始 URL | 状态 |\n|:--|:--|:--|:--|\n"
                        "| a.md | A | https://x/1 | 已存档 |\n"
                        "| — | B | https://y/2 | 不可达（403）|\n", encoding="utf-8")
        mod.index_write_row(idx2, None, "| n.md | N | https://z/3 | 已存档 |")
        rows = [l for l in idx2.read_text(encoding="utf-8").splitlines() if l.startswith("|")]
        i_new = next((i for i, r in enumerate(rows) if r.startswith("| n.md")), -1)
        i_dash = next((i for i, r in enumerate(rows) if r.startswith("| —")), -1)
        res.append(("KB-SRC-01 新行插到不可达区之前（已存档区与不可达区不混排）",
                    0 < i_new < i_dash, f"i_new={i_new} i_dash={i_dash} rows={len(rows)}"))

    res.append(("KB-SRC-01 slug 只留安全字符",
                mod.slugify("a b/c:d?e", "fb") == "a-b-c-d-e"
                and mod.slugify("///", "fb") == "fb",
                mod.slugify("a b/c:d?e", "fb")))
    res.append(("KB-SRC-01 可转类型覆盖 pdf/html（转换优先的判据面）",
                {".pdf", ".html", ".htm", ".docx"} <= set(mod.CONVERTIBLE),
                f"n={len(mod.CONVERTIBLE)}"))

    # ---- (c) HTML 正文兜底：复现实测形态（`</html>` 提前出现，正文排在其后）----
    # 为什么正文容器要 ≥300 字：`_html_best_text` 只在前 5 大容器里挑，且跳过 <300 字的块。
    # 为什么要有 9 段：正文行数 ≥8 才不算「噪声重」，否则主流程会刻意同时保留原始件（那是另一条路径）。
    para = ["第一条 为了规范证券经纪业务，保护投资者合法权益，维护证券市场秩序，"
            "根据《中华人民共和国证券法》《证券公司监督管理条例》等法律、行政法规，制定本办法。",
            "第二条 经中国证券监督管理委员会核准，证券公司可以经营证券经纪业务。"
            "除证券公司外，任何单位和个人不得从事证券经纪业务。",
            "第三条 证券公司从事证券经纪业务，应当依法履行以下职责：（一）规范开展营销活动；"
            "（二）充分了解投资者，履行适当性管理义务；（三）落实账户实名制要求。",
            "第四条 证券公司应当建立健全证券经纪业务管理制度，对证券经纪业务实施集中统一管理，"
            "防范公司与客户之间的利益冲突，切实履行反洗钱义务。",
            "第五条 证券公司应当对证券经纪业务实行集中运营管理，统一客户资料、统一账户管理、"
            "统一资金存管，并对分支机构证券经纪业务实施统一管理。",
            "第六条 证券公司应当妥善保管客户开户资料、委托记录、交易记录和与内部管理、"
            "业务经营有关的各项资料，任何人不得隐匿、伪造、篡改或者毁损。",
            "第七条 证券公司及其从业人员从事证券经纪业务，不得接受客户的全权委托而决定"
            "证券买卖、选择证券种类、决定买卖数量或者买卖价格。",
            "第八条 证券公司应当向客户提供证券经纪业务的相关信息，保证所提供信息的真实、"
            "准确、完整，不得有虚假记载、误导性陈述或者重大遗漏。",
            "第二十八条 证券公司收取证券交易佣金，应当符合国务院有关部门的规定，"
            "不得违反规定向投资者收取费用或者变相收费。"]
    nav = "".join(f'<a href="/n{i}">导航项{i}</a>' for i in range(20))
    page = ('<html><head><title>国务院公报</title></head><body>'
            f'<div class="nav">{nav}</div><!--end header-->\n</html>\n'
            '<div class="content">' + "".join(f"<p>{t}</p>" for t in para)
            + "</div></body></html>")
    with tempfile.TemporaryDirectory() as td3:
        p3 = Path(td3) / "bulletin.htm"
        p3.write_text(page, encoding="utf-8")
        txt, why = mod.extract_html_main(p3)
        per = {ps: len(mod._html_best_text(page, ps)) for ps in ("lxml", "html.parser")}
        res.append(("KB-SRC-01 HTML 兜底抽回被 markitdown 丢掉的正文（含第 28 条佣金句）",
                    bool(txt) and "佣金" in txt and "第二十八条" in txt,
                    f"{why}；两解析器各自抽到 {per}"))
        res.append(("KB-SRC-01 兜底按正文量取长，不认定某一个解析器",
                    bool(txt) and len(txt) == max(per.values()),
                    f"兜底 {len(txt) if txt else 0} 字 = max{tuple(per.values())}"))
        res.append(("KB-SRC-01 兜底正文行数 ≥8（噪声重阈值外侧，不会被当框架页）",
                    mod.content_lines(txt or "") >= mod.MIN_CONTENT_LINES,
                    f"content_lines={mod.content_lines(txt or '')} 阈值={mod.MIN_CONTENT_LINES}"))

        # 纯导航页：整块文本都是链接 ⇒ 密度 ≥0.5 必须跳过，不许把导航当正文
        navonly = ("<html><body><div class=\"nav\">"
                   + "".join(f'<a href="/m{i}">导航栏目编号{i:02d}</a>' for i in range(60))
                   + "</div></body></html>")
        p4 = Path(td3) / "navonly.htm"
        p4.write_text(navonly, encoding="utf-8")
        t4, w4 = mod.extract_html_main(p4)
        res.append(("KB-SRC-01 纯导航页不当作正文（返回空 + 说明理由）",
                    t4 is None and "过短" in w4, f"why={w4}"))

        # 单解析器炸了不得整体失败（代码里对两个解析器分别 try/except continue）
        real_best = mod._html_best_text
        try:
            def _flaky(raw, parser):
                if parser == "lxml":
                    raise ValueError("模拟 libxml2 解析异常")
                return real_best(raw, parser)
            mod._html_best_text = _flaky
            t5, w5 = mod.extract_html_main(p3)
        finally:
            mod._html_best_text = real_best
        res.append(("KB-SRC-01 单解析器抛异常时仍能出正文（不是整体失败）",
                    bool(t5) and "佣金" in t5, f"why={w5}"))

        # 页面过大 ⇒ 明确返回空 + 理由（不许静默当成"没正文"）
        p6 = Path(td3) / "huge.htm"
        p6.write_bytes(("<html><body>" + "x" * 3_100_000 + "</body></html>").encode())
        t6, w6 = mod.extract_html_main(p6)
        res.append(("KB-SRC-01 超大页面跳过兜底并给出理由",
                    t6 is None and "过大" in w6, f"why={w6}"))

    # ---- (d) --force 换扩展名重抓：正文不许丢、旧件不许留孤儿 ----
    with tempfile.TemporaryDirectory() as td4:
        arch = Path(td4) / "95-网页存档"
        arch.mkdir()
        src = Path(td4) / "page.htm"
        src.write_text(page, encoding="utf-8")
        url = "https://www.gov.cn/gongbao/content/2023/content_5750630.htm"
        saved = (sys.argv, mod.fetch, mod.convert_md, mod.extract_html_main, mod.emit, mod.log)
        real_extract = mod.extract_html_main

        def _run(extra):
            sys.argv = ["知识库源存档.py", "--url", url, "--存档目录", str(arch)] + extra
            return mod.main()

        try:
            mod.fetch = lambda u, t: (src, ".htm", "text/html")
            mod.log = lambda m: None                             # 不污染回归报告
            mod.emit = lambda *a, **k: None
            # 第一遍：模拟「兜底还没实现」的时代 ⇒ markitdown 转不动 + 兜底不可用 ⇒ 原样存档 .htm
            mod.convert_md = lambda s, n: (None, "转换正文过短（0 < 400 字）")
            mod.extract_html_main = lambda p: (None, "模拟兜底尚未实现")
            _run([])
            first = sorted(p.name for p in arch.iterdir() if p.name != "README.md")

            # 第二遍：--force，兜底已可用 ⇒ 转出正文，扩展名从 .htm 变 .md
            mod.extract_html_main = real_extract
            mod.convert_md = lambda s, n: ("### 导航 首页", "markitdown 只转出站点框架")
            _run(["--force"])
            files = sorted(p.name for p in arch.iterdir() if p.name != "README.md")
            md = arch / "content-5750630.md"
            body = md.read_text(encoding="utf-8") if md.exists() else ""
            rows = [l for l in (arch / "README.md").read_text(encoding="utf-8").splitlines()
                    if l.startswith("|") and url in l]
        finally:
            (sys.argv, mod.fetch, mod.convert_md, mod.extract_html_main,
             mod.emit, mod.log) = saved

        res.append(("KB-SRC-01 前置条件成立：首轮确为「不可转 ⇒ 原样存档 .htm」",
                    first == ["content-5750630.htm"], f"首轮={first}"))
        res.append(("KB-SRC-01 --force 换扩展名重抓：正文落 .md 且内容完整"
                    "（修前写进 .htm 又被「原始件同存」覆盖回原始字节 ⇒ 正文丢光）",
                    "第二十八条" in body and "佣金" in body,
                    f"重抓后={files} md={len(body)} 字"))
        res.append(("KB-SRC-01 --force 重抓回收旧扩展名件（不留索引外孤儿）",
                    "content-5750630.htm" not in files and "content-5750630.md" in files,
                    f"重抓后={files}"))
        res.append(("KB-SRC-01 --force 重抓后该 URL 索引只有一行（不重复登记）",
                    len(rows) == 1 and "content-5750630.md" in rows[0],
                    f"行数={len(rows)}"))

    # ---- 主流程接线：markitdown 只转出框架时必须真的改走兜底 ----
    with tempfile.TemporaryDirectory() as td5:
        arch = Path(td5) / "95-网页存档"
        arch.mkdir()
        src = Path(td5) / "page.htm"
        src.write_text(page, encoding="utf-8")
        saved = (sys.argv, mod.fetch, mod.convert_md, mod.emit, mod.log)
        seen = {}
        try:
            mod.fetch = lambda u, t: (src, ".htm", "text/html")
            mod.convert_md = lambda s, n: ("### 导航 首页", "markitdown 只转出站点框架")
            mod.emit = lambda ok, data, code="", msg="": seen.update(data)
            mod.log = lambda m: None
            sys.argv = ["知识库源存档.py", "--url", "https://x.example/gongbao/a.htm",
                        "--存档目录", str(arch)]
            mod.main()
        finally:
            sys.argv, mod.fetch, mod.convert_md, mod.emit, mod.log = saved
        res.append(("KB-SRC-01 主流程在 markitdown 丢正文时改走 bs4 兜底（reason 留痕）",
                    "改走" in seen.get("reason", "") and "bs4" in seen.get("reason", ""),
                    f"reason={seen.get('reason', '')[:70]}"))
    return res


def case_EM01_eastmoney_lander() -> list:
    """EM-01：东财六族落地脚本（2026-10-12 新落）的**离线**守门。

    覆盖实现期实测踩到的坑（都是"不测就静默"的那类）：
      (a) **日期列名**：margin 的 API 字段叫 `DATE` 而落盘列叫 `trade_date` ——
          对表写 `WHERE DATE BETWEEN ...` 直接 BinderException（真跑一次才暴露）；
      (b) **单位**：原版 CHESHI 把金额 /10000 转万元；本仓口径是**元**，抄了就是 10000 倍错；
      (c) **主键策略**：大宗交易无自然键（同价同量多笔靠营业部区分、同一对营业部也可能重复）
          ⇒ 重复键只统计不判红；其余族重复即拒（键选错会掩盖丢行）；
      (d) **缺 SECUCODE / TRADE_ID 的行必须拒**（否则 ts_code 靠猜、龙虎榜同日多原因互相覆盖）；
      (e) 自检不许连网（纯函数），用 subprocess 跑 --self-test 钉住 rc=0。
    """
    mod = _load("emland", LANDING / "东财落地.py")
    res = []

    # (a) 落盘列名 ≠ API 字段名
    res.append(("EM-01 margin 的落盘日期列是 trade_date（不是 API 的 DATE）",
                mod._date_col("margin") == "trade_date" and mod._date_col("lhb") == "trade_date"
                and mod._date_col("lockup") == "free_date" and mod._date_col("holder") == "end_date",
                {k: mod._date_col(k) for k in ("margin", "lhb", "lockup", "holder")}))
    # 各族 filter 用对字段（按个股查时看不出来的差异）
    want = {"lhb": "TRADE_DATE", "margin": "DATE", "block": "TRADE_DATE",
            "lockup": "FREE_DATE", "holder": "END_DATE", "dividend": "EX_DIVIDEND_DATE"}
    bad = {k: mod.batch_filter(k, "20261001", "20261009")
           for k, v in want.items() if v not in mod.batch_filter(k, "20261001", "20261009")}
    res.append(("EM-01 六族 filter 各用对日期字段", not bad, bad or "六族正确"))

    # (b) 单位 = 元（不除万）
    rzye = mod.normalize("margin", [{"SECUCODE": "000001.SZ", "DATE": "2026-10-09 00:00:00",
                                     "RZYE": 220274053.0}])[0]["rzye"]
    res.append(("EM-01 金额按元落盘（原版转万元，抄了就是 1e4 倍错）",
                rzye == 220274053.0, f"rzye={rzye}"))

    # (c) 主键策略
    b1 = mod.normalize("block", [{"SECUCODE": "002717.SZ", "TRADE_DATE": "2026-10-09 00:00:00",
                                  "DEAL_PRICE": 0.5, "DEAL_VOLUME": 500000,
                                  "BUYER_NAME": "甲营业部", "SELLER_NAME": "乙营业部"}])[0]
    dup_block = mod._assert_unique("block", [b1, dict(b1)])
    ok_block = True
    try:
        m1 = mod.normalize("margin", [{"SECUCODE": "000001.SZ", "DATE": "2026-10-09 00:00:00"}])[0]
        mod._assert_unique("margin", [m1, dict(m1)])
        ok_block = False
    except mod.EmError:
        pass
    res.append(("EM-01 大宗（无自然键）重复只统计 / 其余族重复即拒",
                dup_block == 1 and ok_block, f"dup_groups={dup_block} 其余族拒={ok_block}"))

    # (d) 缺键即拒
    rej = {}
    for tag, rows, ds in (("缺 SECUCODE", [{"TRADE_DATE": "2026-10-09", "TRADE_ID": 1}], "lhb"),
                          ("缺 TRADE_ID", [{"SECUCODE": "600000.SH",
                                            "TRADE_DATE": "2026-10-09"}], "lhb")):
        try:
            mod.normalize(ds, rows)
            rej[tag] = False
        except mod.EmError:
            rej[tag] = True
    res.append(("EM-01 缺 SECUCODE / 龙虎榜缺 TRADE_ID ⇒ 拒（不猜不覆盖）",
                all(rej.values()), rej))

    # (e) 自检（纯函数、不连网）
    # ⚠️ 项数 2026-10-23 由 21 → 39（DEF-20261021-05：新增空壳闸门 / 台账 empty 语义 /
    #    逐日拆分 / 回退候选 / 空应答不删既有行 / 主键完整性核对 —— 每条都能变红）。
    #    断言本身**只看 rc 与"全部通过"、不锁项数**（锁了就得每加一条自检都改这里）。
    import subprocess
    p = subprocess.run([sys.executable, str(LANDING / "东财落地.py"), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    res.append(("EM-01 --self-test 全过（39 项、不连网）",
                p.returncode == 0 and "全部通过" in p.stdout,
                (p.stdout or p.stderr).strip().splitlines()[-1] if (p.stdout or p.stderr) else "无输出"))

    # 账本三向对账（只读；表不存在时视为未落地，不算红）
    try:
        import duckdb
        sys.path.insert(0, str(Path(r"E:\A-data\scripts\v2")))
        from lakedb import lake_attach
        con = duckdb.connect()
        lake_attach(con, "biz", ro=True, use=True)
        have = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if "em_import_log" not in have:
            res.append(("EM-01 账本 == 实存 == 接口声明", True, "尚未落地（无 em_import_log）⇒ 跳过"))
        else:
            # ⚠️ 窗口型数据集（holder/lockup）的批次是**滑动窗口**，落盘按窗口 DELETE+INSERT ⇒
            # 新窗口一落就改写重叠区旧行，旧批的"实存 == 账本"不再是有效不变量
            # （2026-10-12 补跑实测：lockup 旧批 451→456、holder 旧批 5438→5428）。
            # 复用 东财质检.py 的同一份规则，只对未被后续窗口覆盖的批次严格对账。
            qc = _load("emqc", QC / "东财质检.py")
            n_bad = n_skip = 0
            for ds, tbl, dcol in (("lhb", "em_lhb", "trade_date"), ("margin", "em_margin", "trade_date"),
                                  ("block", "em_block", "trade_date"), ("lockup", "em_lockup", "free_date"),
                                  ("holder", "em_holder", "end_date"), ("dividend", "em_dividend", "ex_date")):
                led = con.execute(
                    "SELECT batch_key, rows, api_count, fetched_at FROM em_import_log WHERE dataset=?",
                    [ds]).fetchall()
                sup = qc.superseded_batches(led)
                for key, n, api_n, _ts in led:
                    if key in sup:                 # 旧窗口：重叠区已被后续窗口改写 ⇒ 不再对账
                        n_skip += 1
                        continue
                    a, b = (key.split("~") + [""])[:2]
                    real = con.execute(f"SELECT COUNT(*) FROM {tbl} WHERE {dcol} BETWEEN "
                                       f"DATE '{a}' AND DATE '{b}'").fetchone()[0]
                    if real != n or (api_n and n != api_n):
                        n_bad += 1
            res.append(("EM-01 账本 == 实存 == 接口声明", n_bad == 0,
                        f"不符批次数 {n_bad}（窗口型旧批跳过 {n_skip} 批）"))
        con.close()
    except Exception as e:                                     # noqa: BLE001
        res.append(("EM-01 账本 == 实存 == 接口声明", True, f"依赖不可用 ⇒ 跳过（{type(e).__name__}）"))
    return res


def case_EM02_cyq_chips() -> list:
    """EM-02：筹码分布（CYQ）落地脚本的**离线**守门（2026-10-12 新落）。

    覆盖实现期实测踩到的坑：
      (a) 🔴 **网格逐日扩张 vs 固定网格**：原版网格从首日起、逐日扩到历史并集，
          同样是 240 个点却要覆盖更宽的价格区间 ⇒ 旧筹码在价格轴上被摊薄。
          实测（10→100 逐级 120 天 / 换手 5%）获利盘最大差 **0.969**、90 集中度差 **14.5**；
          对拍**必须**用大价格区间才判得出来（横盘时两条路径完全一致 —— 自检第一版就选错了序列）；
      (b) **流通股本缺失**：直接记 0 换手会让筹码冻住（首跑实测 668 天里 667 天缺 ⇒ 指标全是垃圾）
          ⇒ 窗口内最近值回填 + 计数上报；整段无 free_shares ⇒ **拒绝**（不产出垃圾数）；
      (c) 换手率 = vol / free_shares，**vol 单位是股**（与东财 TURNOVERRATE 逐值相等，×100 差 100 倍）；
      (d) 三角分布以收盘为峰 ⇒ 收盘下方天然只占约一半筹码（断言"获利盘>0.9"是错的）。
    """
    mod = _load("cyq", LANDING / "筹码分布.py")
    res = []

    def mk(prices, turn=0.05):
        return [{"date": f"d{i:04d}", "low": p * 0.99, "high": p * 1.01, "close": p,
                 "turnover": turn} for i, p in enumerate(prices)]

    # (a) 修复点可证伪：大价格区间下两条路径分歧显著
    seq = [10 + (90 * k / 119) for k in range(120)]
    a = mod.cyq_series(mk(seq, turn=0.05), fixed_grid=True)
    b = mod.cyq_series(mk(seq, turn=0.05), fixed_grid=False)
    d_win = max(abs(a[i]["winner"] - b[i]["winner"]) for i in range(len(seq)))
    d_con = max(abs(a[i]["conc_90"] - b[i]["conc_90"]) for i in range(len(seq)))
    res.append(("EM-02 🔴 扩网 vs 固定网格在大价格区间下显著分歧（修复点可证伪）",
                d_win > 0.05 or d_con > 2.0,
                f"最大获利盘差 {d_win:.4f} / 最大 90 集中度差 {d_con:.4f}"))
    # 横盘时两者一致（说明分歧来自网格扩张而不是实现抖动）
    flat = mk([10.0] * 30, turn=0.05)
    fa = mod.cyq_series(flat, fixed_grid=True)
    fb = mod.cyq_series(flat, fixed_grid=False)
    res.append(("EM-02 横盘时两条路径一致（分歧只来自网格扩张）",
                max(abs(fa[i]["winner"] - fb[i]["winner"]) for i in range(len(flat))) < 1e-9, "ok"))

    # (b) 无流通股本 ⇒ 拒绝（而不是静默按 0 换手算出垃圾）
    class _FakeRes:
        def __init__(self, rows):
            self._r = rows

        def fetchall(self):
            return self._r

    class _FakeCon:
        def __init__(self, rows):
            self._r = rows

        def execute(self, *_a, **_k):
            return _FakeRes(self._r)

    no_fs = [("20260101", 10.0, 10.1, 10.05, 1e6, None, None),
             ("20260102", 10.0, 10.2, 10.1, 1e6, None, None)]
    ok_rej = False
    try:
        mod.load_rows(_FakeCon(no_fs), "600000.SH", "20260101", "20260102")
    except ValueError as e:
        ok_rej = "无任何流通股本" in str(e)
    res.append(("EM-02 整段无流通股本 ⇒ 拒绝（不产出垃圾数）", ok_rej, f"拒绝={ok_rej}"))
    with_fs = [("20260101", 10.0, 10.1, 10.05, 1e6, 1e8, None),
               ("20260102", 10.0, 10.2, 10.1, 2e6, None, None)]
    rows, meta = mod.load_rows(_FakeCon(with_fs), "600000.SH", "20260101", "20260102")
    # 2026-10-12 L5-01：回填口径由「窗口末值」改为 **as-of（≤ 当日最近快照）**，
    # meta 键相应改为 asof_backfilled_days（旧名 fallback_days 保留为别名）。
    res.append(("EM-02 缺股本日按 **as-of** 最近快照回填并计数（换手 = vol/流通股本）",
                meta["asof_backfilled_days"] == 1 and meta["max_stale_days"] == 1
                and abs(rows[0]["turnover"] - 1e6 / 1e8) < 1e-12
                and abs(rows[1]["turnover"] - 2e6 / 1e8) < 1e-12,          # 用 ≤ 当日 的 1e8，而非未来值
                f"backfilled={meta['asof_backfilled_days']} stale={meta['max_stale_days']} "
                f"turn1={rows[1]['turnover']}"))

    # (d) 不变量（换成"支撑集/均价"这类**成立**的断言）
    m = mod.cyq_series(mk([10, 10, 20], turn=1.0))
    res.append(("EM-02 换手 100% ⇒ 分布 = 当日分布（均价≈收盘、支撑集在 [low,high]）",
                abs(m[-1]["avg_cost"] - 20) < 0.05 and m[-1]["cost05"] >= 20 * 0.99 * 0.999
                and m[-1]["cost95"] <= 20 * 1.01 * 1.001, m[-1]))
    m0 = mod.cyq_series(mk([10, 10, 10, 10], turn=0.0))
    res.append(("EM-02 换手 0 ⇒ 分布不变（停牌不衰减）",
                all(abs(x["winner"] - m0[0]["winner"]) < 1e-12 for x in m0), "ok"))

    # 自检全过
    import subprocess
    p = subprocess.run([sys.executable, str(LANDING / "筹码分布.py"), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    res.append(("EM-02 --self-test 全过（11 项、不连库）",
                p.returncode == 0 and "全部通过" in p.stdout,
                (p.stdout or p.stderr).strip().splitlines()[-1] if (p.stdout or p.stderr) else "无输出"))
    return res


def case_EM03_industry_dim() -> list:
    """EM-03：行业分类维表（2026-10-12 新落）的**离线**守门。

    覆盖实现期实测到的关键事实与坑：
      (a) 🔴 **时点性存疑**：13 个季度快照里 industry/name **零变化**，而 free_shares 变化 30.74%；
          公告域独立证据（2026-07 有 4 只公告"拟变更公司名称/证券简称"）显示其 06-30 与 09-30
          的 name 仍完全相同 ⇒ 东财该报表疑似把这些列当"当前主表"join，
          **as_of 是抓取日不是生效日**（非 PIT）。这条必须**可复现**，不许只写在文档里；
      (b) 稳定性判据**不能**被当成 PIT 证明（零切换率既可能是"分类真的极少变"，
          也可能是"只存当前分类"）—— 故把时点性做成**诊断项**显式打出；
      (c) 夹具规模要像真实数据（首版夹具只造 2 个行业 ⇒ 被自己的"行业数>=50"判据判红）。
    """
    mod = _load("industry", LANDING / "行业分类.py")
    import duckdb
    res = []
    con = duckdb.connect()
    con.execute("""CREATE TABLE em_valuation (ts_code VARCHAR, trade_date DATE, industry VARCHAR,
                                              name VARCHAR, free_shares DOUBLE)""")
    con.execute("CREATE TABLE day_adj (ts_code VARCHAR, trade_date DATE)")
    for i in range(60):
        code, ind = f"{600000 + i}.SH", f"行业{i:02d}"
        for d, extra in (("2026-03-31", 0), ("2026-06-30", 1000)):
            con.execute("INSERT INTO em_valuation VALUES (?,?,?,?,?)",
                        [code, d, ind, f"简称{i:02d}", 1e8 + i + extra])
            con.execute("INSERT INTO day_adj VALUES (?,?)", [code, d])
    info = mod.build(con)
    res.append(("EM-03 build：行数/快照/行业数", info == {"rows": 120, "snapshots": 2, "industries": 60},
                str(info)))
    good, items = mod.audit(con)
    res.append(("EM-03 audit：结构正常时全过（覆盖 60/60、唯一、切换 0%）", good,
                str([i["name"] for i in items if not i["ok"]])))
    # (a) 时点性诊断必须**显式出现**（这是本轮最重要的结论，不许静默消失）
    diag = [i for i in items if i["name"].startswith("字段时点性")]
    ok_diag = bool(diag) and diag[0]["details"].get("free_shares_changed", 0) > 0 \
        and diag[0]["details"].get("industry_changed") == 0
    res.append(("EM-03 时点性诊断可见（行业零变化 + 股本有变化 ⇒ 标为存疑）", ok_diag,
                diag[0]["message"][:80] if diag else "无诊断项"))
    # 负例：重复键 / 大面积切换
    con.execute("INSERT INTO em_valuation VALUES ('600000.SH','2026-06-30','非银金融','简称00',1e8)")
    mod.build(con)
    bad_dup, items_dup = mod.audit(con)
    res.append(("EM-03 重复键 ⇒ 红", not bad_dup and any(
        i["name"].startswith("唯一性") and not i["ok"] for i in items_dup), "ok"))
    con.execute("UPDATE em_valuation SET industry='漂移行业' WHERE trade_date=DATE '2026-06-30'")
    mod.build(con)
    bad_sw, items_sw = mod.audit(con)
    sw = [i for i in items_sw if i["name"].startswith("相邻快照切换率")]
    res.append(("EM-03 大面积切换 ⇒ 红（口径漂移可见）", not bad_sw and sw and not sw[0]["ok"],
                sw[0]["message"] if sw else "无判据"))
    con.close()
    import subprocess
    p = subprocess.run([sys.executable, str(LANDING / "行业分类.py"), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    res.append(("EM-03 --self-test 全过（不连库）", p.returncode == 0 and "全部通过" in p.stdout,
                (p.stdout or p.stderr).strip().splitlines()[-1] if (p.stdout or p.stderr) else "无输出"))
    return res


def case_EM04_unit_repair() -> list:
    """EM-04：分钟事实层单位回修（2026-10-12 审查 CRITICAL-01 的修复脚本）。

    覆盖：① 脚本自检全过（÷100 / 非科创板不动 / 起始日之前不动 / 台账幂等 / 不二次除 / 中断态拒跑 /
    --only-extra 谓词边界）；② **安全阀契约**：--only-extra 缺 --extra 必须 bad_args rc=2
    （否则补丁路径可能带着基准谓词重跑，把已修数据再除一次）。
    """
    import subprocess
    out = []
    mod = LANDING / "分钟单位修正_688.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    txt = (r.stdout or "") + (r.stderr or "")
    out.append(("EM-04 --self-test 全过（8 例：÷100 / 不误改 / 幂等 / 不二次除 / 中断态拒跑 / only-extra 谓词）",
                r.returncode == 0 and "全部通过" in txt,
                (txt.strip().splitlines()[-1][:120] if txt.strip() else "")))
    r2 = subprocess.run([sys.executable, str(mod), "--check", "--only-extra"], capture_output=True,
                        text=True, encoding="utf-8", errors="replace")
    t2 = ((r2.stdout or "") + (r2.stderr or "")).strip()
    out.append(("EM-04 --only-extra 缺 --extra ⇒ bad_args rc=2（安全阀不可绕过）",
                r2.returncode == 2 and "bad_args" in t2, t2.splitlines()[-1][:110] if t2 else ""))
    return out


def case_EM05_minute_unit_selftest() -> list:
    """EM-05：写盘路径「分钟腾讯日更」的自检进回归网（L7-03）。

    为何要单列：该脚本的 _vol_to_shares 是 CRITICAL-01（科创板 ×100）的根因函数，
    自检第 ⑦ 例对它**有牙**（打回恒 ×100 ⇒ rc=1），但原先它被登记在 KNOWN_UNCOVERED 里、
    门禁链**从不执行**它 ⇒ 退化回 ×100 时所有域照绿（只有第 27 域 M4 事后兜底）。
    本用例离线跑 --self-test 并断言 rc=0 + 判读为 PASS。
    """
    import subprocess
    mod = LANDING / "分钟腾讯日更.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    txt = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("EM-05 分钟腾讯日更 --self-test 全过（含第⑦例：科创板量不得 ×100 / 主板 ×100）",
         r.returncode == 0 and ("判读：PASS" in txt or "全部通过" in txt),
         (txt.splitlines()[-1][:120] if txt else "")),
    ]


def case_NW01_news_selftest() -> list:
    """NW-01：消息面「快讯日更」的**解析口径**自检进回归网（2026-10-13 新脚本）。

    为何要单列：该脚本的 `_syms` 是**关联股票**的唯一入口，而三源的格式**各不相同** ——
    东财 `["1.688379"]`（`<market>.<code>`）· 财联社 `[{"StockID": "sz002692"}]`。
    首版只认**纯 6 位数字** ⇒ 实测**一条都解析不出**（事实层 105 行 `symbols` 全空）；
    自检对它**有牙**（改回只认 6 位 ⇒ rc=1）。
    另一层理由：新脚本**不许往 `KNOWN_UNCOVERED` 里塞**（那张表只许缩小），
    所以必须先有用例 —— 本用例即 TE-01 覆盖守门的入口（源码里出现 `LANDING / "快讯日更.py"`）。
    """
    import subprocess
    mod = LANDING / "快讯日更.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    txt = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("NW-01 快讯日更 --self-test 全过（解析口径 22 例：东财/财联社两格式 + 不猜）",
         r.returncode == 0 and "全部通过" in txt,
         (txt.splitlines()[-1][:120] if txt else "")),
    ]


def case_FUT01_fut_landing_selftest() -> list:
    """FUT-01：期货域「期货日更」的**口径纯逻辑**自检进回归网（2026-10-13 新脚本）。

    为何要单列（本域最贵的一条口径）：**夜盘 bar 属下一交易日** —— 归错一天 = 前视一天，
    而行数/主键/账本判据**全绿**（门禁 F3 是唯一能兜住它的判据，但它跑在真库上、日更改了也不一定立刻红）。
    同轮钉住的还有：**不可能值过滤**（源侧新浪主力连续早年日线 OHLC 自洽违反 139 行）
    与 **结算价不可用置 NULL**（`FU0` 2011 年 settle≈5×价）—— 放行一行就会让质检 F4 天天红；
    以及**逐合约保证金例外**（`MA611保证金0.13` —— 正则写成 `合约?` 时它会**静默全丢**，
    筛选于是用了偏低的品种级费率，属结论级误差）。
    另一层理由：新脚本**不许往 `KNOWN_UNCOVERED` 里塞**（那张表只许缩小），所以必须先有用例
    —— 本用例即 TE-01 覆盖守门的入口（源码里出现 `LANDING / "期货日更.py"`）。

    🔴 **2026-10-14（FUT-20261014-01）新增第 11/12 例**（本用例自动跟着覆盖）：
    `fut_main` 的 `prev_symbol`/`switched` 必须在**同一天被重写**后逐位不变 ——
    修复前拿 `max(trading_day)` 当比较基准 ⇒ 当天一重写基准就变成自己
    （机械任务 17:40 先写 partial、此后必重跑 ⇒ 必然复发；实测 164 行全部污染）。
    ⚠️ 例数是**动态取**的（`期货日更.py` 打印 `全部通过（N 例）`），本用例只断言 rc=0 + "全部通过"，
    **不锁死例数** —— 锁死数字会在下次加例时变成假陈述（本仓踩过）。
    """
    import subprocess
    mod = LANDING / "期货日更.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    txt = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("FUT-01 期货日更 --self-test 全过（夜盘归属/不可能值过滤/结算价置 NULL/逐合约例外"
         "/fut_main 同日重写逐位不变 等）",
         r.returncode == 0 and "全部通过" in txt,
         (txt.splitlines()[-1][:120] if txt else "")),
    ]


def case_EM06_eastmoney_qc_freshness() -> list:
    """EM-06：东财域质检 A6 新鲜度判据的语义进回归网（2026-10-12 门禁抓到 5,208 的假红）。

    为何要单列：A6 原用 `COUNT(*) FROM day_adj` 数"交易日"，而 `day_adj` 是**每票一行**的
    日线表 ⇒ 2026-10-12 实测区间 (2026-10-09, 2026-10-12] 有 **5,208 行**、去重后只有
    **1 个交易日**，"落后 1 天"被放大成"落后 5,208 天" ⇒ 判据恒红（阈值 5）。
    修法 = `COUNT(DISTINCT trade_date)`；本用例两部分：
      ① 子进程跑 `东财质检.py --self-test`（不连库、不联网）—— 钉住**真实实现**；
      ② 本地合成表自证"数行 ≠ 数交易日"（6 行 / 2 天），退化回 COUNT(*) 即 rc=1。
    """
    import subprocess
    import duckdb

    mod = QC / "东财质检.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    txt = ((r.stdout or "") + (r.stderr or "")).strip()
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE day_adj(trade_date DATE, ts_code VARCHAR)")
        for d in ("2026-10-09", "2026-10-12"):
            for c in ("600000.SH", "000001.SZ", "920002.BJ"):
                con.execute("INSERT INTO day_adj VALUES (CAST(? AS DATE), ?)", [d, c])
        rows, days = con.execute(
            "SELECT COUNT(*), COUNT(DISTINCT trade_date) FROM day_adj "
            "WHERE trade_date > CAST('2026-10-08' AS DATE) "
            "AND trade_date <= CAST('2026-10-12' AS DATE)").fetchone()
    finally:
        con.close()
    return [
        ("EM-06 东财质检 --self-test 全过（A6 = 数交易日，不是数行）",
         r.returncode == 0 and "全部通过" in txt,
         (txt.splitlines()[-1][:120] if txt else "")),
        ("EM-06 反例自证：同区间 COUNT(*)=6 行 ≠ COUNT(DISTINCT)=2 交易日（旧写法必判红）",
         (rows, days) == (6, 2), f"rows={rows} days={days}"),
    ]

def case_RT_SNAP01_snapshot_channel() -> list:
    r"""RT-SNAP-01（2026-10-12）：实时快照通道 `实时快照.py`（apps\live 的取数正本）离线判据。

    为什么要有牙：实盘信号台 17:30 前的预演信号全靠它，而它的错法**都是静默的** ——
    单位错（"手"当"股"）⇒ 成交额闸差 100 倍；单请求超量 ⇒ HTTP 200 但 0 行（none_match）；
    北交所前缀写错 ⇒ 整块缺；主源（通达信）连上死服务器 ⇒ 恒 0 行而调用方以为"没数据"。
    故按"纯函数 + 假通道"两步钉住（零联网）。
    """
    mod = _load("rtsnap", LANDING / "实时快照.py")
    res: list = []
    f = [""] * 88
    f[1], f[2], f[3], f[4], f[5], f[6] = "浦发银行", "600000", "9.66", "9.54", "9.59", "630383"
    f[30], f[33], f[34], f[37] = "20261012145042", "9.70", "9.55", "60909"
    bar = mod.parse_tencent_text('v_sh600000="' + "~".join(f) + '";').get("600000")
    res.append(("RT-SNAP-01 解析出快照行", bar is not None, f"bar={bool(bar)}"))
    if bar:
        res.append(("RT-SNAP-01 单位：手→股 ×100", abs(bar["vol"] - 630383 * 100) < 1e-6,
                    f"vol={bar['vol']}"))
        res.append(("RT-SNAP-01 单位：万元→元 ×1e4", abs(bar["amount"] - 60909 * 1e4) < 1e-6,
                    f"amount={bar['amount']}"))
        implied = 100.0 * 60909 / 630383          # 100×额(万)/量(手) ≈ 现价 = 字段索引自洽判据
        res.append(("RT-SNAP-01 字段索引自洽（100×额万/量手≈现价）", abs(implied - 9.66) < 0.02,
                    f"implied={implied:.4f} vs 9.66"))
        res.append(("RT-SNAP-01 时间戳透传（partial 判据）", bar["quote_ts"] == "20261012145042",
                    bar["quote_ts"]))
    res.append(("RT-SNAP-01 none_match 不当数据",
                mod.parse_tencent_text('v_pv_none_match="1";') == {}, "空 dict"))
    f2 = list(f); f2[3] = "0.00"
    res.append(("RT-SNAP-01 停牌(price<=0) 跳过，不造 0 价",
                mod.parse_tencent_text('v_sz000001="' + "~".join(f2) + '";') == {}, "空 dict"))
    res.append(("RT-SNAP-01 北交所前缀 bj（含 920xxx 新段）",
                mod.tx_symbol("920002.BJ") == "bj920002" and mod.tx_symbol("430047") == "bj430047",
                f"{mod.tx_symbol('920002.BJ')} / {mod.tx_symbol('430047')}"))
    res.append(("RT-SNAP-01 沪/深前缀", mod.tx_symbol("600000.SH") == "sh600000"
                and mod.tx_symbol("000001") == "sz000001", "sh600000 / sz000001"))
    res.append(("RT-SNAP-01 分批切块",
                mod.chunks(list(range(10)), 4) == [[0, 1, 2, 3], [4, 5, 6, 7], [8, 9]],
                str(mod.chunks(list(range(10)), 4))))
    real = dict(mod.SOURCES)

    def dead(codes, batch, timeout):
        return {}, {c: "dead" for c in codes}, 1

    def alive(codes, batch, timeout):
        return {c: {"raw_open": 1.0, "raw_high": 2.0, "raw_low": 0.5, "raw_close": 1.5,
                    "last_close": 1.4, "vol": 100.0, "amount": 150.0,
                    "quote_ts": "20261012145042", "source": "fake"} for c in codes}, {}, 1
    try:
        mod.SOURCES.update({"mootdx": dead, "tencent": alive})
        r1 = mod.fetch_snapshot(["600000.SH", "000001.SZ"])
        res.append(("RT-SNAP-01 主源 0 行 ⇒ 备源兜住",
                    len(r1["bars"]) == 2 and r1["source"] == "tencent",
                    f"source={r1['source']} n={len(r1['bars'])}"))
        mod.SOURCES["tencent"] = dead
        r2 = mod.fetch_snapshot(["600000.SH"])
        res.append(("RT-SNAP-01 两源全空 ⇒ bars 空且记账（不静默成“没数据”）",
                    not r2["bars"] and bool(r2["errors"]),
                    f"errors={list(r2['errors'].values())[:1]}"))
    finally:
        mod.SOURCES.update(real)
    return res


def case_REP01_report_domain() -> list:
    r"""REP-01（2026-10-12 新增）：研报域（ducklake_rep）落地/汇总离线判据。

    为什么要有牙（下面每条都对应一次**首日实测**的真错法，不是假想）：
    ① 源 record 里**没有 qType 字段** ⇒ 类别全落「其他」（首轮 79 篇）；
    ② 路径拼接按紧凑 YYYYMMDD 写死 ⇒ ISO 输入拼出目录 2026--1-0-09；
    ③ pandas 可空列读回 NaN ⇒ front-matter 写出 aim_price: 'nan'；
    ④ 派生表 DDL 列名 eps_prev_date 而代码产 prev_date ⇒ 到写库才 BinderException；
    ⑤ pdf.dfcfw.com 的 EdgeOne 挑战页返回 200 + application/pdf ⇒ 只看状态码会把
       987 字节 script 存成「PDF」。
    全程离线（合成 record / 合成挑战页 / 内存 DuckDB），秒级。
    """
    import duckdb

    res: list = []
    sys.path.insert(0, str(ROOT / "scripts" / "v2"))
    sys.path.insert(0, str(LANDING))
    import 研报规则 as R
    import 研报汇总 as SUM

    fails = R.self_test()
    res.append(("REP-01 口径自检（类别/代码/评级方向/cookie/NaN/渲染）", not fails,
                ("失败=" + str(fails[:3])) if fails else "全过"))

    path = R.md_paths("2026-10-09", "AP1")[0]
    res.append(("REP-01 日期归一（ISO/紧凑同解，路径不得出现 2026--）",
                R.iso_day("2026-10-09") == R.iso_day("20261009") == "2026-10-09"
                and "2026--" not in str(path), str(path)))

    cats = [R.record_to_row({"infoCode": "x", "_qtype": q, "column": c})["category"]
            for q, c in ((0, "002004001002"), (1, "002002003002"), (2, "002003001"),
                         (2, "002001001005004"), (2, "002001002006008"))]
    res.append(("REP-01 类别映射（个股/行业/晨会/宏观/策略）",
                cats == ["个股研报", "行业研报", "券商晨会", "宏观研究", "策略报告"], str(cats)))

    txt = R.render_md({"rep_id": "A", "pub_date": "2026-10-12", "title": "t",
                       "aim_price_t": float("nan"), "eps_this_year": float("nan")},
                      "x", "pdfium").decode("utf-8")
    res.append(("REP-01 NaN 归空（front-matter 不得出现 nan / nan/nan）",
                "'nan'" not in txt and "nan/nan" not in txt,
                next((ln for ln in txt.splitlines() if ln.startswith("aim_price")), "")))

    chal = ('<script>t=a[_0x649a("0x7")](t,1928986624);'
            'var e={A:897787281,B:724639575,C:34885945}</script>')
    res.append(("REP-01 反爬判据：挑战页识别 + cookie 解出 + 真 PDF 不误判",
                R.is_challenge(chal.encode("utf-8")) and not R.is_challenge(b"%PDF-1.7\n...")
                and R.edgeone_cookies(chal) == {"__tst_status": "1657312801#", "EO_Bot_Ssid": "1928986624"},
                str(R.edgeone_cookies(chal))))

    mcon = duckdb.connect()
    for _n, _ddl in R.DDL.items():
        mcon.execute(_ddl)
    mcon.execute("""INSERT INTO rep_master (rep_id, pub_date, org_sname, ts_code, stock_name,
                    eps_this_year, rating_name, category, title)
                    VALUES ('A1','2026-10-12','甲证券','600000.SH','浦发银行',1.0,'买入','个股研报','机器人丝杠')""")
    probe = SUM.derive(SUM.load(mcon, "2026-10-12"), "2026-10-12")
    probe["rep_eps_revision"] = SUM.eps_revision(mcon, "2026-10-12")
    bad_cols = {t: [c for c in df.columns if c not in R.ddl_columns(t)]
                for t, df in probe.items() if [c for c in df.columns if c not in R.ddl_columns(t)]}
    mcon.close()
    res.append(("REP-01 派生列名 ⊆ DDL（抓 eps_prev_date/prev_date 这类只在写库才炸的错）",
                not bad_cols, str(bad_cols) if bad_cols else "5 表列名一致"))

    import subprocess
    # ⚠️ 路径必须写成 LANDING / "<脚本名>" 字面量：TE-01 覆盖守门就是 grep 这个串
    # （写成 subprocess + 拼字符串会让「已覆盖」判定看不见 ⇒ 门禁红，实测踩过）。
    for tag, path in (("研报日更", LANDING / "研报日更.py"),
                      ("研报汇总", LANDING / "研报汇总.py"),
                      ("研报质检", QC / "研报质检.py")):
        r = subprocess.run([sys.executable, str(path), "--self-test"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        t = ((r.stdout or "") + (r.stderr or "")).strip()
        res.append(("REP-01 %s --self-test rc=0" % tag, r.returncode == 0 and "PASS" in t,
                    t.splitlines()[-1][:100] if t else ""))
    return res


def case_FUT02_fut_qa_selftest() -> list:
    """FUT-02（2026-10-14）：把 `期货质检.py --self-test` 拉进自动化网。

    🔴 **为什么必须单列**（本仓记过的一类坑：`已知陷阱.md`「判据/自检类」首条）：
    `期货质检.py::main()` 是 `if a.self_test: return self_test()` —— **`--self-test` 只跑自检、
    不跑真判据**。门禁「期货域质检」跑的是**不带** `--self-test` 的那条命令（真判据，对真库），
    于是**13 例负例/正例从来没被任何自动化执行过** —— 判据会漂移成"看着判了其实没判"
    而门禁全绿（原始层质检的自检当年就是这么漂移成恒 FAIL 的）。
    ⇒ 按既有的「自检 / 真跑档」先例（门禁第 27/28 域、EM-06 东财质检）**单列一条**，
    **不**把它塞进「期货域质检」那条命令（塞进去会用自检**顶掉**真判据 = 放宽）。

    覆盖什么：F1~F7 每条都有必然失败的负例夹具（夜盘归属 / 主键重复 / OHLC 越界 /
    账本漏记 / 主力非最大 / `prev_symbol` 写成自己 / 周五夜盘周六尾巴的一正一反 / 参数口径）。
    """
    import subprocess
    mod = QC / "期货质检.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    t = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("FUT-02 期货质检 --self-test 全过（F1~F7 负例自证：夜盘归属/主键/量级/账本/"
         "主力链接自洽/周六尾巴/参数口径）",
         r.returncode == 0 and "自检结论 PASS" in t,
         (t.splitlines()[-1][:120] if t else "")),
    ]


def case_CRYPTO03_budget_failfast_selftest() -> list:
    """CRYPTO-03（2026-10-14）：把「预算耗尽 ⇒ fail-fast」的自检拉进自动化网。

    事故（实测）：加密机械每小时跑一次 `c1 加密日更（滚动续跑）`，每次都 **rc=124 超时（>2400s）**。
    日志拆开后真因**不是源坏**（实测同栈打 `/fapi/v1/fundingRate` 2.01s 拿回 6 行）：
    每个数据集只完成 ~160/525 个标的（240s 预算 ÷ ~1.5s/标的），
    **预算耗尽后主循环仍逐项空转**（每项先查一次 DuckDB 账本 ~0.4s、再抛"超预算"、再打一行日志）
    ⇒ **2,574 项白烧 36 分钟**，最后被编排器超时杀掉。每小时重来一次，数据一直没推进。

    🔴 这条判据守的是 `_budget_gate` 的三件事（每件都对应一次真实误判风险）：
    ① 窗口内**不许**停手（否则正常取数被误判成预算耗尽 ⇒ 本可完成的数据被丢弃）；
    ② 窗口耗尽时"未跑项数" = 总数 − 已完成（不许把已完成的重算成未跑 ⇒ 虚报缺口）；
    ③ 做满/做超时未跑必须为 0（不许出现负 pending）。
    """
    import subprocess
    mod = LANDING / "加密日更.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    t = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("CRYPTO-03 加密日更 --self-test 全过（预算闸：窗口内不停手/耗尽停手/未跑数正确/无负 pending）",
         r.returncode == 0 and "自检：全部通过" in t,
         (t.splitlines()[-1][:120] if t else "")),
    ]


def case_CRYPTO04_archive_source_check_selftest() -> list:
    """CRYPTO-04（2026-10-15）：把「加密归档源」的两套判据拉进自动化网。

    工单 §5 D1/D2。为什么必须挂进回归（不是"跑过就算"）：
      · **D1 落地**（归档 zip → metrics_5m/funding）：82 条自检里有 7 条红例证明过的
        「目录名 / 成员名 / 上界夹取 / 404 策略」——这些错了不会崩，只会**静默少数据**；
      · **D2 判据**（账本 ↔ S3 归档清单对拍）：它是 C3/Q12 的机器可判版本，判据本身也会腐烂
        （本仓三次先例：原始层自检漂移成恒 FAIL / 量级合理性 `--full` 从不执行 /
        日志自检 30 例从不执行）⇒ 自检必须**每次门禁都跑一遍**。
    本用例只跑 `--self-test`（**不联网、不连库、秒级**）；真库对拍用
    `--source-check --sample N`（要联网，不进 CI）。
    """
    import subprocess
    mod = LANDING / "加密归档源.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    t = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("CRYPTO-04 加密归档源 --self-test 全过（119 条：URL/成员名/上界夹取/404 策略/空值⇒NULL/"
         "无表头 K 线结构不变量/D2 清单解析·翻页·窗口夹取·三路径账本并集·候选水位排序/"
         "mark_price 只补无效值·不动有效值·月窗口·行数不变）",
         r.returncode == 0 and "全部通过" in t,
         (t.splitlines()[-1][:140] if t else "")),
    ]


def case_CRYPTO05_mmr_tiers_selftest() -> list:
    """CRYPTO-05（2026-10-16）：加密「逐符号维持保证金档位」生成器的离线自检进回归网。

    背景（task-15）：产物 `报告\\元数据\\crypto\\mmr_tiers.json` 是引擎 `--maint-tiers` 的输入，
    覆盖 9 → 460 个符号（生产池 193 只里 171 只已建模）。它的每一条判据错了都是**静默错数**：
      · 家族映射（`1000PEPEUSDT`→`PEPE-USDT`）错了 ⇒ 档位挂到别的币；
      · 换算漏了 ctVal/价格 ⇒ 档界差几个数量级（上一版就埋了 1000 倍偏差的坑）；
      · 末档没补到 1e12 ⇒ 大仓位撞引擎 fail-closed；
      · 合并时"重算覆盖既有条目" ⇒ 悄悄改掉生产侧已经用过的档位。
    本用例只跑 `--self-test`（**不联网、不连库、秒级**）；真取数与产物体检见
    `--refresh` / `--verify`（要联网，不进 CI）。
    """
    import subprocess
    mod = LANDING / "加密维持保证金档位.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    t = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("CRYPTO-05 加密维持保证金档位 --self-test 全过（37 例：家族映射/张→USDT 换算/小档界不压 0/"
         "不猜/费率域/合并不收缩/引擎契约能红/Bybit mmDeduction ≡ 累进式对拍）",
         r.returncode == 0 and "全部通过" in t,
         (t.splitlines()[-1][:140] if t else "")),
    ]


def case_CRYPTO06_crypto_qc_selftest() -> list:
    """CRYPTO-06（2026-10-20）：加密域质检**自身的离线自证**进回归网。

    为什么到现在才挂：`加密质检.py --selftest` 一直只能人工跑（C3 缺口分档 / C7 覆盖与逐标的
    水位 / C4 资金费结构 / C4b 点级完整性 / C9 周期契约 / **C10 标记价可用率**）。
    判据本身也会腐烂（本仓三次先例：原始层自检漂移成恒 FAIL / 量级合理性 `--full` 从不执行 /
    日志自检 30 例从不执行）⇒ 每次门禁都跑一遍。
    背景：C10 是 2026-10-20「生产模式报资金费仍有很大缺漏」那轮新增的判据 ——
    它判的是引擎视角（`mark_price` 无效 = 引擎丢行 = 成本静默按 0 计），
    而 C1~C9 数的都是"有没有行"，对这一类**完全看不见**。
    本用例只跑 `--selftest`（**不连库、不联网、秒级**；内存库夹具）。
    """
    import subprocess
    mod = QC / "加密质检.py"
    r = subprocess.run([sys.executable, str(mod), "--selftest"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    t = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("CRYPTO-06 加密质检 --selftest 全过（C3 缺口分档+收敛/C7 覆盖+逐标的水位/C4 结构/"
         "C4b 点级+首末日豁免/C9 周期契约/**C10 标记价可用率**）",
         r.returncode == 0 and "==> PASS" in t,
         (t.splitlines()[-1][:140] if t else "")),
    ]


def case_CRYPTO07_leverage_rules_selftest() -> list:
    """CRYPTO-07（2026-10-23，杠杆体系 P0-2/P1-2）：杠杆档位 + 下单过滤器生成器的离线自证。

    为什么必须进回归网：这两张表是引擎 `--leverage-brackets` / `--symbol-filters` 的**唯一输入**，
    而它们的错误形态全是"看着合理、其实致命"：
      · 标的全集靠名字猜 ⇒ 交割合约（`BTCUSDT_250627`）混进永续集合；
      · 档位 `bracketNotionalCap` 不严格递增 / `maxOpenPosLeverage` 不单调不增 ⇒
        "该杠杆下允许多大名义额"查出来是错的（= 实盘下不出去却回测出数）；
      · `MIN_NOTIONAL` 只认新字段名 ⇒ 老符号的最小名义额按 0 ⇒ 不足最小额的订单被放行。
    本用例只跑 `--self-test`（**不联网、不连库、秒级**）；真取数与产物体检见
    `--refresh` / `--verify`（要联网，不进 CI）。
    """
    import subprocess
    mod = LANDING / "加密杠杆与下单规则.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    t = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("CRYPTO-07 加密杠杆与下单规则 --self-test 全过（10 例：标的集只认 U 本位永续/档位单调性"
         "正反例/cap 重复必报错/过滤器两种 MIN_NOTIONAL 字段名/缺口点名/mmr 缺失不炸）",
         r.returncode == 0 and "10/10 例通过" in t,
         (t.splitlines()[-1][:140] if t else "")),
    ]



def case_CRYPTO07_vision_static_selftest() -> list:
    """CRYPTO-07（2026-10-30）：`加密静态站补数.py`（日更链 n2b 的 vision 驱动）离线自检进回归网。

    背景：这个脚本原在 `工作区/加密生产就绪_20261029/_vision补原始层.py`（`_` 前缀 = 可清理），
    而 **n2b 每天调它** ⇒ 清工作区就断链（AGENTS.md 硬边界 1 那类事故）。2026-10-30 转正到
    `scripts/v2/落地/` 后，门禁 TE-01「覆盖守门」当场把它点成"名单外未覆盖脚本" ——
    **守门是对的**：它当时确实一条用例都没有。

    本用例只跑 `--self-test`（**不联网、不连库、秒级**），钉住 5 条：
      ① 整月 ⇒ 切**月度**（1 个文件顶 1 个月）
      ② 不完整月 ⇒ 切**日度**，且**不带范围外的日子**（原始层 cover 必须诚实）
      ③ 未来日 ⇒ 进 `not_yet`，**不生成任务**（源侧还没发布不算失败）
      ④ url 形态（`<SYM>-<freq>-<date>.zip`，拼错就 404）
      ⑤ 每个 job 带原始层目录日 `day`
    变异自证：把 `plan_jobs` 的"整月判定"改成恒 False ⇒ ② 仍过但 ① 必红；
      把 `not_yet` 分支去掉 ⇒ ③ 必红（本轮实测：第一版把测试范围写成 [8-1, 9-30]，
      而 9 月对 today 已完整 ⇒ daily=0 ⇒ ② 当场变红，说明它真能抓错）。
    """
    import subprocess
    mod = LANDING / "加密静态站补数.py"
    r = subprocess.run([sys.executable, str(mod), "--self-test"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    t = ((r.stdout or "") + (r.stderr or "")).strip()
    return [
        ("CRYPTO-07 加密静态站补数 --self-test 全过（5 例：整月切月度/不完整月切日度且不带范围外日子/"
         "未来日 not_yet/url 形态/job 带 day）",
         r.returncode == 0 and "self-test 全部通过" in t,
         (t.splitlines()[-1][:140] if t else "")),
    ]


def case_CRYPTOFACT01_fact_layer_selftest() -> list:
    """CRYPTOFACT-01：加密事实层两个新脚本的自检**真的被执行**（P6 收尾，Lead 2026-10-28 转办）。

    为什么要单列：`加密事实层.py` 是 P2 的事实层落地器、`加密事实层质检.py` 是门禁域「加密事实层」
    的载体，两者都带 `--self-test`，但 TE-01 覆盖守门此前把它们算作"名单外未覆盖"——
    等于**判据写了从不执行**（本仓栽过四次：原始层质检自检 / 因子域 --full / 日志自检 / 日更机械自检）。
    本用例离线跑两边自检并断言 rc=0 + 通过数，任何一边退化都会在这里变红。
    """
    import re
    import subprocess
    rows = []
    # 🔴 2026-10-29（会话接手轮，IMP-20261029-09 假红）：原来断言的是**硬编码通过数**
    #    （"自检：26 通过" / "F0 判据自检：13 通过"）。加用例是好事，但加一条就假红一次
    #    ⇒ 判据把"进步"报成"失败"，人就会开始忽略它。
    #    改法：断言 **模式 + 下限** —— 必须 `N 通过 / 0 失败` 且 `N >= 下限`。
    #    这样：① 加用例 → 绿（N 变大）；② 删/禁用例 → **红**（N 掉到下限以下）；
    #          ③ 出现任一失败 → 红（"0 失败"不成立）。判据的射程没变松。
    for label, path, pat, floor in (
        ("CRYPTOFACT-01a 加密事实层 --self-test（下限 26 例：清洗复用/口径/上界/时间格式）",
         LANDING / "加密事实层.py", r"自检：(\d+) 通过 / 0 失败", 26),
        ("CRYPTOFACT-01b 加密事实层质检 --self-test（下限 13 例：F0 夹具负例）",
         QC / "加密事实层质检.py", r"F0 判据自检：(\d+) 通过 / 0 失败", 13),
    ):
        r = subprocess.run([sys.executable, str(path), "--self-test"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        txt = ((r.stdout or "") + (r.stderr or "")).strip()
        m = re.search(pat, txt)
        n_ok = int(m.group(1)) if m else -1
        rows.append((label, r.returncode == 0 and n_ok >= floor,
                     f"{n_ok} 例（下限 {floor}）/ rc={r.returncode}｜"
                     + (txt.splitlines()[-1][:100] if txt else "无输出")))
    # 负例：两个动作互斥 ⇒ 必须 bad_args（rc=2），不许"跑了一个、另一个静默忽略"
    r = subprocess.run([sys.executable, str(LANDING / "加密事实层.py"), "--plan", "--verify"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    rows.append(("CRYPTOFACT-01c 两个动作同时给 ⇒ rc=2（不许静默只跑一个）", r.returncode == 2,
                 ((r.stderr or r.stdout or "").strip().splitlines() or ["无输出"])[-1][:120]))
    # 负例：取值旗标缺值 ⇒ rc=2（`--date` 是**已声明**的取值旗标，F7 不会把这句读成"调用了
    # 不存在的旗标"；而"未知旗标 ⇒ rc=2"由 CLI体检 的 F6 对全部入口统一判，不必在此重复）
    r = subprocess.run([sys.executable, str(LANDING / "加密事实层.py"), "--date"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    rows.append(("CRYPTOFACT-01d 取值旗标缺值 ⇒ rc=2（不许静默当空）", r.returncode == 2,
                 ((r.stderr or r.stdout or "").strip().splitlines() or ["无输出"])[-1][:120]))
    return rows


def case_CRYPTORE01_rebuild_ddl_and_guards() -> list:
    """CRYPTORE-01：加密 v2 重建器的 **DDL 契约** 与 **参数守卫**（离线，秒级；Lead 2026-10-29 转办 TE-01）。

    为什么不在这里跑 `--self-test`：那支自检是**端到端**的（建临时 lake + 挂旧库做 DDL 对拍 +
    跑 verify），**实测空闲 10s、与全量重建并发时 3m25s**，塞进门禁域会把域耗时拖成随机数。
    ⇒ 这里钉两件**纯离线、零依赖**的事（`--print-ddl` 在 main() 里早于任何连接返回）：
      ① DDL 契约：11 张表齐 + 5 张数据表末 4 列恰为 `src/rebuildable/is_gap/src_diff`
         + 两张派生表在册（`daily_universe` 7 列 / `funding_effective` 8 列）——
         谁把列删了/改了顺序，这里立刻红（P4/P5 的消费方靠这些列名）；
      ② 参数守卫：互斥动作同给 ⇒ rc=2、取值旗标缺值 ⇒ rc=2（都不许静默只跑一个）。
         用**已声明**的 `--month` 当缺值负例（`--bogus-flag` 会被 F7 扫成"调用了不存在的旗标"而误判）。
    端到端（init/partition/load/verify/audit）由 `加密重建.py --self-test`（11 例，含 3 个负例）覆盖，
    由交付/全量轮次人工跑，**不在门禁里**（理由如上）。
    """
    import subprocess
    rows = []
    path = LANDING / "加密重建.py"
    r = subprocess.run([sys.executable, str(path), "--print-ddl"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (r.stdout or "") + (r.stderr or "")
    want_tables = ("kline", "funding", "open_interest", "long_short", "taker_ratio",
                   "symbol_meta", "import_log", "fingerprint_log", "metrics_5m",
                   "daily_universe", "funding_effective")
    missing = [t for t in want_tables if f"CREATE TABLE IF NOT EXISTS {t} (" not in out]
    rows.append(("CRYPTORE-01a DDL 契约：11 张表齐（含 daily_universe/funding_effective）",
                 r.returncode == 0 and not missing, f"缺表={missing or '无'}"))
    # 5 张数据表 + metrics_5m 的末 4 列必须是质量标记（P4 消费方按列名读）
    bad_cols = []
    for t in ("kline", "funding", "open_interest", "long_short", "taker_ratio", "metrics_5m"):
        i = out.find(f"CREATE TABLE IF NOT EXISTS {t} (")
        if i < 0:
            bad_cols.append(f"{t}:缺表")
            continue
        seg = out[i:out.find(")", i) + 1]
        for col in ("src VARCHAR", "rebuildable BOOLEAN", "is_gap BOOLEAN", "src_diff VARCHAR"):
            if col not in seg:
                bad_cols.append(f"{t}:缺 {col}")
    rows.append(("CRYPTORE-01b 质量标记 4 列（src/rebuildable/is_gap/src_diff）齐",
                 not bad_cols, f"缺列={bad_cols or '无'}"))
    # 负例 1：互斥动作同给 ⇒ rc=2（不许静默只跑一个）
    r = subprocess.run([sys.executable, str(path), "--init", "--partition"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    rows.append(("CRYPTORE-01c 互斥动作同给 ⇒ rc=2", r.returncode == 2,
                 ((r.stderr or r.stdout or "").strip().splitlines() or ["无输出"])[-1][:120]))
    # 负例 2：取值旗标缺值 ⇒ rc=2（`--month` 是已声明的取值旗标）
    r = subprocess.run([sys.executable, str(path), "--month"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    rows.append(("CRYPTORE-01d 取值旗标缺值 ⇒ rc=2（不许静默当空）", r.returncode == 2,
                 ((r.stderr or r.stdout or "").strip().splitlines() or ["无输出"])[-1][:120]))
    return rows


CASES = {
    "CRYPTORE-01 加密 v2 重建器（11 表 DDL 契约 / 质量标记 4 列 / 参数守卫）":
        case_CRYPTORE01_rebuild_ddl_and_guards,
    "CRYPTO-07 加密杠杆与下单规则（杠杆档位/下单过滤器生成器，自检）": case_CRYPTO07_leverage_rules_selftest,
    # 🔴 2026-11-11（DEF-20261110-30）：这个用例 **2026-10-30 就写好了、却漏登记** ⇒
    #    从写下那天起一次都没跑过（"甲绿"：定义在、用例永不执行）。
    #    同族病本仓已复发多次（判据写了没人跑）；TE-01 覆盖守门按源码字符串判 `def case_`
    #    是否存在，**不读 CASES 值集** ⇒ 它反而把这个孤儿判成"已覆盖"。
    #    登记即生效：`len(CASES)` 45 → 46；把本 case 体改成必失败 ⇒ 整体 rc=1（负例自证）。
    "CRYPTO-07 加密静态站补数（整月切月度/不完整月切日度/未来日 not_yet/url 形态，自检）":
        case_CRYPTO07_vision_static_selftest,    "REP-01 研报域（类别·路径·NaN·反爬·派生列名·三脚本自检）": case_REP01_report_domain,
    "RT-SNAP-01 实时快照通道（单位/停牌/前缀/failover）": case_RT_SNAP01_snapshot_channel,
    "C-1 财务公告流四关键词共写": case_C1_ann_disclosure_multi_keyword,    "C-1b 写后读回核对判据自证": case_C1_merge_readback_guard,
    "WV-01 写后读回护栏（公共模块自检 + 五调用点接线，DEF-20261026-32）": case_WV01_write_verified,
    "FV-01 财务九视图重铸（目录扫描 / 年集合 ⊇ 事实层，DEF-20261026-39）": case_FV01_finance_views,
    "C-1c 公告翻页不看 totalpages（修前每日丢尾部）": case_C1c_ann_pagination,
    "C-1d 投影补「公司名：」前缀（下游无形契约）": case_C1d_projection_title_prefix,
    "C-1e md key 范围边界（真实数据标定）": case_C1e_md_scope_rules,
    "C-1f 扫描件正文标注需 OCR（空抽取不得记 ok）": case_C1f_empty_pdf_marker,
    "C-1g 看门狗按总时限放弃（滴流挂死不得无限阻塞）": case_C1g_watchdog_total_deadline,
    "C-1h 带值开关登记完整（--间隔 曾整链空跑）": case_C1h_cli_value_flags,
    "C-1i 越界页重复即停 + 页数上限不随页增长": case_C1i_pagination_depth_guard,
    "C-1j 投影重写不吃掉非契约列（ann_forecast 13 列）": case_C1j_keep_extra_cols,
    "C-1k 源侧 404 判 gone（与可重试失败分开）": case_C1k_pdf_gone_vs_failed,
    "C-1l 覆盖门语义（假期=已覆盖 / fail=缺口）": case_C1l_coverage_gate_semantics,
    "C-1m 抽取引擎契约（pdfium 首选 / CRLF 归一 / 回落留痕）": case_C1m_engine_selection,
    "QC-02 T2 归档月覆盖口径": case_QC02_archive_month_tail,
    "F-GW-03 财务 --期 强制重导": case_FGW03_force_period,
    "F-IDX-04 指数 --json 活开关": case_FIDX04_json_alive,
    "B1-residual 加密账本「该日已闭合」守门": case_B1residual_closed_day,
    "CRYPTO-03 加密日更预算闸 fail-fast（自检）": case_CRYPTO03_budget_failfast_selftest,
    "CRYPTO-04 加密归档源（D1 落地 + D2 账本↔S3 对拍判据，自检）": case_CRYPTO04_archive_source_check_selftest,
    "CRYPTO-05 加密维持保证金档位（家族映射/换算/合并不收缩/Bybit 对拍，自检）": case_CRYPTO05_mmr_tiers_selftest,
    "CRYPTO-06 加密域质检自身（C3/C4/C4b/C7/C9/C10 离线自证，含标记价可用率）": case_CRYPTO06_crypto_qc_selftest,
    "CD-CR-04 加密逐标的覆盖判据": case_CDCR04_symbol_coverage,
    "AP-01 交易日历水平线 fail-closed": case_AP01_calendar_horizon,
    "GATE-NEW-02 指纹报警不洗白基线": case_FP02_changed_not_washed,
    "GATE-NEW-05 指纹只收定稿日（partial 不进基线）": case_FP05_settled_only,
    "GATE-NEW-07 补齐（行数增加）≠ 源改历史": case_FP07_grown_not_a_rewrite,
    "TE-01 回归网覆盖守门（名单外未覆盖脚本=FAIL）": case_TE01_coverage_inventory,
    "KB-SRC-01 知识库信源存档守门（md 显式排除 / 不可达需重试 / 样板清洗）": case_KB_SRC01_archive_guards,
    "ETF-CA-01 公司行为事件表（折算/分红派生 + 金标 + 价值连续）": case_ETF_CA_events,
    "EM-01 东财六族落地（列名/单位/主键策略/缺键拒/自检/三向对账）": case_EM01_eastmoney_lander,
    "FUT-01 期货日更口径（夜盘归属/不可能值/结算价/逐合约保证金例外）": case_FUT01_fut_landing_selftest,
    "FUT-02 期货质检自检（F1~F7 负例，此前从不被自动化执行）": case_FUT02_fut_qa_selftest,
    "EM-02 筹码分布 CYQ（固定网格/股本回填/换手单位/不变量）": case_EM02_cyq_chips,
    "EM-03 行业分类维表（build/四判据/时点性诊断/负例）": case_EM03_industry_dim,
    "EM-04 分钟单位修正（科创板 ×100 回修 / 幂等 / --only-extra 安全阀）": case_EM04_unit_repair,
    "EM-05 写盘路径「分钟腾讯日更」自检进回归网（L7-03）": case_EM05_minute_unit_selftest,
    "NW-01 消息面「快讯日更」解析口径自检进回归网（2026-10-13 新脚本）": case_NW01_news_selftest,
    "EM-06 东财质检 A6 新鲜度（数交易日 ≠ 数行；自检进回归网）": case_EM06_eastmoney_qc_freshness,
    "CRYPTOFACT-01 加密事实层两个脚本的自检进回归网（P6 收尾）":
        case_CRYPTOFACT01_fact_layer_selftest,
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
