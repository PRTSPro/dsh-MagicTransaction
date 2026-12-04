# -*- coding: utf-8 -*-
"""
T1c · 落地_分钟腾讯日更(免费源)
================================
代理到期后的分钟行情增量链路:腾讯 m1(免费 HTTP)→ 事实层 `fact/1min/<YYYY-MM>/<YYYY-MM-DD>.parquet`
(旧名 `parquet_v2/1min/<日>.parquet` = 2026-10-17 三层迁移前的写法,该目录已删;现役落点由
 `scripts/v2/路径.py::FACT_ROOT` 决定,见本文件 `OUT_DIR = FACT_ROOT / "1min"`)
镜像日切片落地.py 的 schema(ts_code, trade_time, open, high, low, close, vol, amount)。

实测依据(工作区\分钟免费源探测_20260920,600519 9-16 对账 241/241 close 100%):
- 网关 https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline(⚠️ 必须 trust_env=False)
- m1 深度 800 根 ≈ 3.3 交易日(容忍漏拉 2~3 天);时间戳与 tushare 同制;北交所不覆盖
- vol 单位=手(×100=股,stk_mins 为股——AGENTS.md 股/手悬案已解);无 amount 字段
  → amount = vol_股 × close(估算口径,与逐笔聚合的 tushare amount 存在尾差)

用法:
    python 分钟腾讯日更.py --dry-run          # 预览缺失交易日
    python 分钟腾讯日更.py                    # 增量:事实层缺失日自动回补(幂等)
    python 分钟腾讯日更.py --验证 20260916    # 重拉指定日与已入库切片逐值比对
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

import os, sys, time, threading, argparse, json
from datetime import datetime, timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach, notify_backup            # noqa: E402
from 交易日历 import load_calendar_or_exit               # noqa: E402

# 备用通道（2026-10-09 接入**自动降级**）：主通道（腾讯 mkline）连续空返回/异常时，
# 自动改用 分钟备用通道.fetch_m1_any（腾讯/东财双源依次尝试）。此前该模块**只被
# 通道巡检.py 用来探活**，日更主链失败只记 fails 并 rc=1 ⇒「两通道任一可用即保底成立」
# 一直是**手动保底**（配方 §①b 2026-10-01 review #55 登记）。此处把它接进主链。
try:
    from 分钟备用通道 import fetch_m1_any                # noqa: E402
except Exception as _e_backup:                           # noqa: BLE001
    fetch_m1_any = None
    _BACKUP_IMPORT_ERR = str(_e_backup)
else:
    _BACKUP_IMPORT_ERR = ""
_ORIG_BACKUP = fetch_m1_any          # 自检里会临时替换，跑完复原

# ── 原始层（2026-10-14 接入）────────────────────────────────────────────────────
# 规则（AGENTS.md 硬约束 3b / scripts\v2\原始层.py）：**进 DuckLake 的数据必须先落原始层**
# （源返回的原样字节；gzip 只是容器）。
#
# 为什么这条对本脚本最要紧：腾讯 mkline 的 m1 只有 **800 根 ≈ 3.3 个交易日**
# （本文件 L195 已记："过了窗口就只能人工补"），而事实层 / 业务层 / 指标 / 因子 / 回测
# 全建立在 1min 之上 ⇒ 一旦**解析口径**出错，唯一的修复路径是"拿源字节重放"。
# 本项目已实锤过一次：科创板 vol 被无条件 ×100（存活 9 个交易日，污染 day_adj 与全部
# 吃 vol·amount 的下游）。没有原始层时，超窗的历史**无法重放**。
#
# 口径（与东财 / 公告 / 期货同语义）：
#   · 一次请求 = 一只票 800 根，**无分页** ⇒ 直接落，不需要"退出时合并成数组"；
#   · 只落**成功且非空**的那次响应（空返回 / 网关错误页不是"源给的数据"）；
#   · ident = ts_code；目录日 = 该响应里**实际取到 bar 的每个交易日**各落一份
#     —— 窗口制源的必然结果（800 根跨 3~4 日），也是 RW-1 判据（按 lake 日核对）能对上的前提；
#   · **fail-open**：写失败只告警不抛（原始层是新增要求，不该拖垮生产链路）；
#     缺口由门禁「原始层质检」与凌晨补拉任务兜住。`ADATA_RAW_LAYER=0` 可整体关。
try:
    import 原始层 as _RAW                                  # noqa: E402
    _RAW_OK = True
    _RAW_IMPORT_ERR = ""
except Exception as _e_raw:                                # noqa: BLE001
    _RAW = None
    _RAW_OK = False
    _RAW_IMPORT_ERR = str(_e_raw)

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
OUT_DIR = FACT_ROOT / "1min"
META_DIR = ROOT / "元数据"
GW = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline"
JOBS = 4
PAUSE = 0.3                      # 礼貌间隔(秒/请求,全局)
#: "长期无数据（停牌/退市）"判据：某码在业务层最后有数据的日子，比本次要拉的**最早**交易日
#: 还早这么多天 ⇒ 它本来就没有数据可拉，单列 suspended、**不计 fails**（2026-10-09 加，见 classify_no_data）
SUSPENDED_DAYS = 20
COLS = ["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"]
_tls = threading.local()
_pace = threading.Lock()
_next = [0.0]


def throttle():
    with _pace:
        now = time.monotonic()
        t = max(now, _next[0])
        _next[0] = t + PAUSE
    if t > now:
        time.sleep(t - now)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("分钟腾讯日更")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def emit_json(args, ok, data=None, code="", msg=""):
    """机器接口:--json 时末尾输出 envelope schema=1(与 apps 侧逐字段对齐,退出码由调用方定)"""
    if not getattr(args, "json", False):
        return
    # 2026-12-01（DEF-20261110-37）：改走共享层正本 `_cli.emit_envelope` ——
    # 成功态**逐字节一致**；失败态按契约 §1.A 补 `error{code,message}` + 扁平 `code`/`msg`。
    from _cli import emit_envelope                              # noqa: PLC0415
    emit_envelope("分钟腾讯日更", ok, data=data, code=code, msg=msg, ensure_ascii=True)


def session():
    if not hasattr(_tls, "s"):
        s = requests.Session()
        s.trust_env = False               # 绕开 Windows 系统代理(关键)
        s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        _tls.s = s
    return _tls.s


def universe():
    """沪深在市标的(排除北交所——腾讯不覆盖;排除退市)"""
    import duckdb
    # 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
    con = duckdb.connect()
    lake_attach(con, "biz", alias="bizck", ro=True)
    rows = con.execute("""
        SELECT ts_code FROM bizck.stock_universe
        WHERE is_delisted = FALSE AND NOT ts_code LIKE '%.BJ'""").fetchall()
    con.close()
    return sorted(r[0] for r in rows)


def trade_days():
    cal = load_calendar_or_exit(cmd="分钟腾讯日更", log=log)   # fail-closed：日历过期即 rejected
    days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str).tolist())
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        days = [d for d in days if d < today]
    else:
        days = [d for d in days if d <= today]
    return days


def coverage():
    """与日切片落地一致:月归档 data.parquet=整月覆盖;否则按日文件"""
    month_cover, day_have = set(), set()
    for d_dir in OUT_DIR.glob("*"):
        if not d_dir.is_dir():
            continue
        ym = d_dir.name.replace("-", "")
        if len(ym) != 6 or not ym.isdigit():
            continue
        if (d_dir / "data.parquet").exists():
            month_cover.add(ym)
        else:
            for f in d_dir.glob("*.parquet"):
                d = f.stem.replace("-", "")
                if len(d) == 8 and d.isdigit():
                    day_have.add(d)
    return month_cover, day_have


def missing_days(days):
    mc, dh = coverage()
    return [d for d in days if d[:6] not in mc and d not in dh]


def _raw_land(code, content, days):
    """把**源原样字节**落进原始层（域 `ashare_minute`）：每个被覆盖的交易日各一份。

    `days` = 该响应里实际取到 bar 的交易日集合（`YYYYMMDD`）。
    fail-open：任何异常都吞掉并告警（见文件头「原始层」段）；不落 = 缺口，由判据/补拉兜。
    """
    if not _RAW_OK or content is None or not days:
        return
    for d in sorted(days):
        try:
            _RAW.write("ashare_minute", f"{d[:4]}-{d[4:6]}-{d[6:8]}", code, content,
                       url=GW, note="腾讯 mkline m1 800 根窗口（含该日 bar）")
        except Exception as e:                             # noqa: BLE001
            log(f"  ⚠️ 原始层写失败 {code}@{d}：{type(e).__name__}: {e}（已继续取数）")


def fetch_m1(code, want_days):
    """拉单只 m1 800 根,过滤出目标交易日的条目;返回 [(HHMM, o, h, l, c, vol手)]
    网关偶发空返回(负载均衡节点差异),空结果与异常均重试并换新连接"""
    base = code.split(".")[0]              # 600519.SH → 600519
    pfx = "sh" if base.startswith(("6", "9")) else "sz"
    key = f"{pfx}{base}"
    bars = []
    raw_content = None                     # 原始层：只记**成功且非空**那次的响应字节
    for attempt in range(4):
        if attempt:                        # 重试换新连接(规避节点粘性)
            try:
                _tls.s.close()
            except Exception:
                pass
            _tls.__dict__.pop("s", None)
            s = session()
        else:
            s = session()
        try:
            throttle()
            r = s.get(GW, params={"param": f"{key},m1,,800"}, timeout=20)
            node = r.json().get("data", {}).get(key, {})
            bars = node.get("m1") or []
            if bars:
                raw_content = r.content        # 原始层：源原样字节（此处即"源给的数据"）
                break
            if attempt == 3:
                # 🔴 **空返回必须当失败**（2026-10-02 全项目审查 A1 修的真 bug）。
                #
                # 原先这里 `return []`（空列表），而调用方只在 `rows is None` 时计失败
                # （L271 `if rows is None: fails.append(code)`）⇒ 空返回**不计失败**、
                # 当日 `rc=0`、`coverage()` 又按"日文件存在"判覆盖 ⇒ 该股该日不再进 missing。
                # 腾讯网关单次返回 800 根 ≈ 3.3 日，**过了窗口就只能人工补**，
                # 且 T1 只验文件形态、T3 的 K 线离群对"整票缺失"不产生 GROUP BY 行
                # ⇒ 全链路无告警。
                #
                # 与同函数下方 `except` 分支（L168-170）保持**同一种失败语义**：返回 None。
                log(f"  {code} 空返回 x4(网关异常)")
                return None
            time.sleep(0.5 * (attempt + 1))
        except Exception as e:
            if attempt == 3:
                log(f"  {code} 拉取失败: {str(e)[:100]}")
                return None
            time.sleep(2 * (attempt + 1))
    want = set(want_days)
    out = []
    for b in bars:
        if b[0][:8] in want:
            out.append((b[0], float(b[1]), float(b[3]), float(b[4]),
                        float(b[2]), float(b[5])))
    # 原始层：按**本响应覆盖到的全部交易日**各落一份（不只 want_days 内的那几天）——
    # 窗口制的必然结果，也让 RW-1（按 lake 日核对）能对上；失败不阻断（见 _raw_land）。
    if raw_content is not None:
        _raw_land(code, raw_content, {b[0][:8] for b in bars})
    return out


def _from_backup(code, want_days):
    """备用通道取数 → 与 `fetch_m1` **同构**的 6 元组列表；不可用/无数据返回 None。

    列序对齐（两模块同源腾讯怪序 O/C/H/L）：
      `分钟备用通道` 返回 (d8, hm, o, h, l, c, vol手)
      `分钟腾讯日更` 需要 (ts=YYYYMMDDHHMM, o, h, l, c, vol手)
    """
    if fetch_m1_any is None:
        log(f"  {code} 备用通道不可用（import 失败：{_BACKUP_IMPORT_ERR[:60]}）")
        return None
    try:
        ch, rows = fetch_m1_any(code, want_days)
    except Exception as e:                                # noqa: BLE001
        log(f"  {code} 备用通道异常: {str(e)[:80]}")
        return None
    if not rows:
        return None
    log(f"  {code} 主通道失败 → **备用通道 {ch}** 命中 {len(rows)} 根")
    return [(str(r[0]) + str(r[1]), r[2], r[3], r[4], r[5], r[6]) for r in rows]


def _split_by_marks(codes, marks, cutoff):
    """纯函数：按"业务层最后有数据的日子"把码分成 (真失败, 长期无数据)。`--self-test` 覆盖。"""
    real, susp = [], []
    for c in sorted(codes):
        t = marks.get(c)
        d = None
        if t is not None:
            try:
                d = t.date() if hasattr(t, "date") else datetime.strptime(str(t)[:10], "%Y-%m-%d").date()
            except Exception:                                 # noqa: BLE001
                d = None
        (susp if (d is not None and d < cutoff) else real).append(c)
    return real, susp


def classify_no_data(codes, ref_day, suspended_days=SUSPENDED_DAYS):
    """把"取不到数据"的码分成 (真失败, 长期无数据（停牌/退市）)。

    2026-10-09 加（用户要求）：实测每天都有两只 \\*ST 停牌股（`*ST康佳A` 自 09-03、`*ST萃华` 自 08-31
    无数据）被记成 `partial_fail` ⇒ **rc=1 长期噪声**；本仓已有两次同型教训（crypto 26h 节奏、
    健康检查长假假红）——"长期误报会训练人忽略告警"。
    判据用**业务层实际水位**（`bizck.minute_1_adj` 的 `max(trade_time)`），**不用**元数据
    `stock_universe.data_last`（后者手工同步、本身滞后）：某码最后有数据的日子比本次要拉的**最早**
    交易日还早 `suspended_days` 天以上 ⇒ 它本来就没有数据可拉，不算失败。
    ⚠️ 读库失败 ⇒ **保守全判真失败**（fail-closed，不静默放过）。
    ⚠️ 只有**长期**（默认 20 天）无数据才豁免：停牌一天或网关抖动仍算真失败。
    """
    if not codes:
        return [], []
    cutoff = datetime.strptime(ref_day, "%Y%m%d").date() - timedelta(days=suspended_days)
    try:
        import duckdb
        # ⚠️ 必须走统一挂载层（review #17）：**不要**再复制 `ATTACH 'ducklake:sqlite:…catalog.db'`
        # 字面量 —— 健康检查的「硬编码 biz catalog」计数会把它算成新增（实测我第一版就这么写的，
        # 计数 15→16 ⇒ 门禁红，当场改回）。
        from lakedb import lake_attach
        con = duckdb.connect()
        lake_attach(con, "biz", ro=True, use=True)
        marks = dict(con.execute(
            "SELECT ts_code, max(trade_time) FROM minute_1_adj "
            "WHERE ts_code IN (%s) GROUP BY ts_code" % ",".join("?" * len(codes)),
            list(codes)).fetchall())
        con.close()
    except Exception as e:                                    # noqa: BLE001
        log(f"  停牌判定读库失败（保守全判失败）: {str(e)[:80]}")
        return sorted(codes), []
    return _split_by_marks(codes, marks, cutoff)


def fetch_m1_with_failover(code, want_days):
    """主通道 →（**仅当主通道判失败**时）备用通道。返回 (rows, channel)。

    ⚠️ 语义边界（刻意保持与修复前一致）：`fetch_m1` 返回**空列表**表示"拿到了数据但目标日
    不在 800 根窗口内"（如停牌股/窗口外），**不算失败**、也**不触发**降级；只有 `None`
    （空返回 ×4 或异常）才降级 —— 避免把停牌股误记成 fails 而让日更恒红。
    """
    out = fetch_m1(code, want_days)
    if out is not None:
        return out, "tencent"
    out = _from_backup(code, want_days)
    return (out, "backup") if out is not None else (None, None)


def self_test() -> int:
    """降级链自检（不联网、不落盘；`--self-test`）。

    验牙口径：把 `fetch_m1_with_failover` 里的 `_from_backup` 调用删掉 ⇒ 本自检 FAIL。
    """
    global fetch_m1
    bad = []
    d8, hm = "20260930", "0931"
    row7 = (d8, hm, 10.0, 10.5, 9.9, 10.2, 123)      # (d8, hm, o, h, l, c, vol手)
    real = fetch_m1

    # ① 主通道成功 ⇒ 不碰备用（备用故意设成会炸）
    fetch_m1 = lambda c, d: [("202609300931", 1.0, 1.0, 1.0, 1.0, 1)]
    globals()["fetch_m1_any"] = lambda c, d: (_ for _ in ()).throw(RuntimeError("不该被调用"))
    rows, ch = fetch_m1_with_failover("600519.SH", [d8])
    if ch != "tencent" or not rows:
        bad.append(f"① 主通道成功时应返回 tencent，实得 ({ch}, {rows})")

    # ② 主通道失败 + 备用命中 ⇒ 6 元组且 ts 拼接正确
    fetch_m1 = lambda c, d: None
    globals()["fetch_m1_any"] = lambda c, d: ("east", [row7])
    rows, ch = fetch_m1_with_failover("600519.SH", [d8])
    want = [("202609300931", 10.0, 10.5, 9.9, 10.2, 123)]
    if ch != "backup":
        bad.append(f"② 主失败备用命中时应返回 backup，实得 {ch}")
    if rows != want:
        bad.append(f"② 列序/时间戳拼接错：实得 {rows}，期望 {want}")

    # ③ 两路都失败 ⇒ (None, None)（保持 fails 计数语义）
    globals()["fetch_m1_any"] = lambda c, d: (None, [])
    rows, ch = fetch_m1_with_failover("600519.SH", [d8])
    if (rows, ch) != (None, None):
        bad.append(f"③ 两路皆失败应返回 (None, None)，实得 ({rows}, {ch})")

    # ④ 备用 import 不可用 ⇒ 主失败仍是 (None, None)，不抛
    globals()["fetch_m1_any"] = None
    rows, ch = fetch_m1_with_failover("600519.SH", [d8])
    if (rows, ch) != (None, None):
        bad.append(f"④ 备用模块缺失应安全降级为 (None, None)，实得 ({rows}, {ch})")

    # ⑤ 备用命中后必须能被 to_frame 吃下（列契约端到端）
    globals()["fetch_m1_any"] = lambda c, d: ("east", [row7])
    rows, _ = fetch_m1_with_failover("600519.SH", [d8])
    try:
        df = to_frame("600519.SH", rows)
        if len(df) != 1 or df.iloc[0]["ts_code"] != "600519.SH":
            bad.append(f"⑤ to_frame 吃不下备用行：{df}")
    except Exception as e:                                # noqa: BLE001
        bad.append(f"⑤ to_frame 对备用行报错：{type(e).__name__}: {e}")

    # ⑦ 成交量单位按板块折算（2026-10-12 修的真 bug：科创板被多乘 100）
    #    验牙：把 _vol_to_shares 改成恒 ×100 ⇒ 本用例必须 FAIL
    row_kcb = ("202610090931", 30.0, 30.4, 30.5, 29.9, 1000)      # 科创板：源已是「股」
    row_main = ("202610090931", 1200.0, 1201.0, 1202.0, 1199.0, 35)  # 主板：源是「手」
    try:
        v_kcb = float(to_frame("688806.SH", [row_kcb]).iloc[0]["vol"])
        v_main = float(to_frame("600519.SH", [row_main]).iloc[0]["vol"])
        if v_kcb != 1000.0:
            bad.append(f"⑦ 科创板成交量不得 ×100：实得 {v_kcb}，期望 1000")
        if v_main != 3500.0:
            bad.append(f"⑦ 主板成交量须由手折股（×100）：实得 {v_main}，期望 3500")
        if float(to_frame("689009.SH", [row_kcb]).iloc[0]["vol"]) != 1000.0:
            bad.append("⑦ 689（科创板 CDR）同样不得 ×100")
    except Exception as e:                                # noqa: BLE001
        bad.append(f"⑦ 单位折算自检异常：{type(e).__name__}: {e}")

    # ⑧ 原始层落盘口径（2026-10-14 接入）：**每个被覆盖的交易日各落一份** + day 带横线
    #    + fail-open。验牙：把 _raw_land 的循环改成只落 days 里的第一个 ⇒ 本用例必须 FAIL。
    _saved_raw, _saved_ok = globals().get("_RAW"), globals().get("_RAW_OK")

    class _FakeRAW:                                       # 不碰生产原始层：只记账
        calls = []

        @staticmethod
        def write(dom, day, ident, payload, **kw):
            _FakeRAW.calls.append((dom, day, ident, bytes(payload)))
            return {"bytes": len(payload), "new": True, "changed": False}

    try:
        globals()["_RAW"], globals()["_RAW_OK"] = _FakeRAW, True
        _raw_land("600519.SH", b'{"d":1}', {"20261013", "20261012"})
        got = {(c[0], c[1], c[2]) for c in _FakeRAW.calls}
        exp = {("ashare_minute", "2026-10-12", "600519.SH"),
               ("ashare_minute", "2026-10-13", "600519.SH")}
        if got != exp:
            bad.append(f"⑧ 原始层应按覆盖日各落一份且 day 带横线：实得 {sorted(got)}，期望 {sorted(exp)}")
        _FakeRAW.calls.clear()
        _raw_land("600519.SH", None, {"20261013"})        # 无字节 ⇒ 不落
        _raw_land("600519.SH", b"x", set())               # 无覆盖日 ⇒ 不落
        if _FakeRAW.calls:
            bad.append(f"⑧ 空字节/空日期不应落盘，实得 {_FakeRAW.calls}")
        globals()["_RAW_OK"] = False                      # 导入失败 ⇒ 安全空转，不抛
        _raw_land("600519.SH", b"x", {"20261013"})
        if _FakeRAW.calls:
            bad.append(f"⑧ _RAW_OK=False 时应空转（fail-open），实得 {_FakeRAW.calls}")
    except Exception as e:                                # noqa: BLE001
        bad.append(f"⑧ 原始层自检异常：{type(e).__name__}: {e}")
    finally:
        globals()["_RAW"], globals()["_RAW_OK"] = _saved_raw, _saved_ok

    fetch_m1 = real
    globals()["fetch_m1_any"] = _ORIG_BACKUP

    # ⑥ 停牌分类（纯函数部分）：长期无数据 / 近期有数据 / 库里查无此码
    from datetime import date as _d
    cutoff = _d(2026, 9, 18)
    marks = {"OLD.SZ": datetime(2026, 8, 1, 15, 0), "NEW.SZ": datetime(2026, 10, 7, 15, 0),
             "GONE.SZ": None}
    real_c, susp_c = _split_by_marks(["OLD.SZ", "NEW.SZ", "GONE.SZ"], marks, cutoff)
    if susp_c != ["OLD.SZ"]:
        bad.append(f"⑥ 长期无数据判定错：susp={susp_c}，期望 ['OLD.SZ']")
    if real_c != ["GONE.SZ", "NEW.SZ"]:
        bad.append(f"⑥ 近期有数据/查无此码应算真失败：real={real_c}，期望 ['GONE.SZ','NEW.SZ']")
    # 边界：正好等于 cutoff 当天 ⇒ 不算长期（保守）
    if _split_by_marks(["EQ.SZ"], {"EQ.SZ": datetime(2026, 9, 18, 15, 0)}, cutoff)[1]:
        bad.append("⑥ 边界错：data_last == cutoff 不该判长期无数据")

    print("分钟腾讯日更自检：8 例")          # ①~⑧（①~⑦ 曾因"写 8 例与实际编号不符"被 L7-03 纠正；⑧ 为 2026-10-14 原始层接入）
    if bad:
        for b in bad:
            print("  ✗ " + b)
        print("判读：FAIL")
        return 1
    print("判读：PASS（主成功不碰备用 / 主失败备用命中且列序正确 / 两路皆失败 / 备用缺失 / "
          "to_frame 端到端 / 停牌分类三态 + 边界 / **成交量单位按板块折算** / "
          "**原始层按覆盖日各落一份 + fail-open**）")
    return 0


def _vol_to_shares(code, v_raw):
    """腾讯 mkline 的成交量单位**按板块不同** → 统一折算成「股」。

    🔴 2026-10-12 实测（本修复的根据，外部锚 = 腾讯行情 + 库内东财龙虎榜对拍）：
      · **科创板 688/689（含 689 CDR）返回「股」** —— 实测 sh688806 在 2026-10-09 原始合计
        **21,470,049**，正是当日真实成交股数；而本脚本原先无条件 ×100 ⇒ 写成 2,147,004,900
        （**100 倍**），并由此污染 day_adj / 5·15·30min / 全部吃 vol·amount 的下游
        （CYQ 换手率变 4208%、容量被高估 100×）。同源证据：腾讯日线 5 只 688 量比精确 = 100.0；
        东财龙虎榜自报当日成交额 6.31 亿 vs 库内 631.23 亿。
      · **沪深主板/创业板/深主板返回「手」** —— 实测 sh600519 同日合计 35,111 手 = 3,511,100 股 ✓，
        故这些板块必须 ×100（原行为正确）。
    口径来源：科创板最小交易单位本来就是 1 股（不是 100 股），源侧按股给量。
    """
    base = str(code).split(".")[0]
    return float(v_raw) if base.startswith(("688", "689")) else float(v_raw) * 100.0


def to_frame(code, rows):
    """条目 → 标准切片行;vol 按板块折算为股(见 _vol_to_shares);amount=vol_股×close(估算)"""
    recs = []
    for dt, o, h, l, c, v_raw in rows:
        v = _vol_to_shares(code, v_raw)
        recs.append((code, pd.Timestamp(dt), o, h, l, c, v, round(v * c, 2)))
    return pd.DataFrame(recs, columns=COLS)


def write_day(d, df):
    ym, dd = d[:4] + "-" + d[4:6], f"{d[:4]}-{d[4:6]}-{d[6:]}"
    out_dir = OUT_DIR / ym
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{dd}.parquet"
    tmp = str(out) + ".tmp"
    if out.exists():
        old = pd.read_parquet(out)
            # 🔴 `keep="last"`：**新拉的值必须覆盖旧值**（2026-10-02 全项目审查 A3）。
            # 原先用缺省 `keep="first"` 且 `old` 在前 ⇒ 对**已存在的键**是静默 no-op：
            # `--强制日` / `--回溯天数` / `--日期` 这些自称"强制重拉/重跑"的修复入口
            # 实测**修不了任何错值**（pandas 3.0.6：同键 1.0 与 9.9 → 保留 1.0），
            # 而操作者以为已经修好了 —— 错值永久驻留事实层。
            # ⚠️ 与 `复权因子落地.py` 的"防止部分重拉覆盖全量"**语义不同**（那条按日整体
            #    替换，是有意设计），不要一起改。
        df = pd.concat([old, df], ignore_index=True).drop_duplicates(
            subset=["ts_code", "trade_time"], keep="last")
    df.sort_values(["ts_code", "trade_time"]).to_parquet(tmp, index=False,
                                                         compression="snappy")
    os.replace(tmp, out)
    return len(df)


def verify(day) -> bool:
    """重拉指定日与已入库切片逐值比对(close 必须 100%)。

    🔴 **返回布尔并参与退出码**（2026-10-02 全项目审查 A6）：原先只在日志打 `⚠️`，
    `main()` 里 `if args.验证: verify(...); return 0` 恒 rc=0 —— 即使本地无切片、
    腾讯拉取为空、close 对不上，命令也是成功的 ⇒ **这个验收手段形同虚设**，
    挂进门禁也抓不到任何不一致。
    """
    ym, dd = day[:4] + "-" + day[4:6], f"{day[:4]}-{day[4:6]}-{day[6:]}"
    f = OUT_DIR / ym / f"{dd}.parquet"
    if not f.exists():
        log(f"验证日 {day}: 本地无切片,先 --日期 回补")
        return False
    old = pd.read_parquet(f)
    old = old[old["ts_code"] == "600519.SH"]
    rows = fetch_m1("600519.SH", [day])
    if rows is None or not rows:
        log("验证: 腾讯拉取为空")
        return False
    new = to_frame("600519.SH", rows)
    om = old.merge(new, on="trade_time", suffixes=("_old", "_new"))
    c_ok = (om["close_old"] - om["close_new"]).abs().le(1e-6).sum()
    v_ok = ((om["vol_old"] - om["vol_new"]).abs() / om["vol_old"].clip(lower=1)).le(1e-6).sum()
    good = bool(c_ok == len(om) and len(om) == 241)
    log(f"验证 {day}(600519): 对齐 {len(om)} 根, close 一致 {c_ok}/{len(om)}, "
        f"vol 一致 {v_ok}/{len(om)}" + (" ✓" if good else " ⚠️"))
    return good


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    # 🔴 中文旗标是**冻结契约**（`CLI词表.LEGACY_CJK` 登记制），英文别名是**纯加法**：
    #    两个都收，语义完全一致（`CLI词表.ALIASES`：`--日期` ⇒ `--date`、`--验证` ⇒ `--verify`）。
    #    本脚本不走 `_cli.guard_argv`（argparse 直连）⇒ 归一能力到不了这里，别名得自己加。
    #    `dest` 显式写死 = 下游读的 `args.日期` / `args.验证` **一个都不许变**。
    ap.add_argument("--日期", "--date", dest="日期", type=str, default="",
                    help="强制回补指定交易日(逗号分隔)")
    ap.add_argument("--验证", "--verify", dest="验证", type=str, default="",
                    help="与已入库切片逐值比对")
    ap.add_argument("--json", action="store_true", help="机器接口:末尾输出 JSON envelope")
    ap.add_argument("--no-failover", action="store_true",
                    help="关闭备用通道自动降级（缺省开启：主通道空返回/异常时走 分钟备用通道）")
    ap.add_argument("--self-test", action="store_true", help="只跑降级链+停牌分类自检（不联网/不落盘）")
    ap.add_argument("--suspended-days", type=int, default=SUSPENDED_DAYS,
                    help=f"长期无数据（停牌）判据的天数阈值（缺省 {SUSPENDED_DAYS}）")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    if args.验证:
        # 判据决定退出码（2026-10-02 审查 A6 修）：原先恒 return 0，
        # 即使"本地无切片 / 腾讯空返回 / close 对不上"也是成功 ⇒ 验证形同虚设。
        _day = args.验证.replace("-", "")
        _good = verify(_day)
        if not _good:
            emit_json(args, False, {"verified": _day}, code="verify_failed",
                      msg=f"验证未通过：{_day}（对齐根数不足 241 或 close 不一致）")
            return 1
        emit_json(args, True, {"verified": _day})
        return 0

    days = trade_days()
    missing = missing_days(days)
    if args.日期:
        for d in args.日期.split(","):
            d = d.strip().replace("-", "")
            if d and d not in missing:
                missing.append(d)
        missing.sort()
    if not missing:
        log("无缺失交易日 ✓")
        emit_json(args, True, {"missing": 0})
        return 0
    log(f"缺失 {len(missing)} 个交易日: {missing}")
    if args.dry_run:
        emit_json(args, True, {"missing_days": missing, "dry_run": True})
        return 0
    if len(missing) > 8:
        log(f"！缺失 {len(missing)} 天 > 8(腾讯深度仅 3.3 日),更早缺口需 TDX 攻坚或代理,退出")
        emit_json(args, False, code="rejected",
                  msg=f"缺失 {len(missing)} 天超过腾讯深度 8 天,需 TDX 攻坚或代理")
        return 1

    codes = universe()
    log(f"沪深在市 {len(codes)} 只,并发 {JOBS} × {PAUSE}s"
        + ("" if args.no_failover else "（备用通道自动降级：开）"))
    t0 = time.time()
    by_day, fails, via_backup, no_data_day = {}, [], [], []
    fetcher = fetch_m1 if args.no_failover else fetch_m1_with_failover
    with ThreadPoolExecutor(JOBS) as ex:
        futs = {ex.submit(fetcher, c, missing): c for c in codes}
        for k, fut in enumerate(as_completed(futs), 1):
            code = futs[fut]
            got = fut.result()
            if args.no_failover:
                rows, chan = got, "tencent"
            else:
                rows, chan = got
            if rows is None:
                fails.append(code)
                continue
            if chan == "backup":
                via_backup.append(code)
            for d in missing:
                part = [r for r in rows if r[0][:8] == d]
                if part:
                    by_day.setdefault(d, []).append(to_frame(code, part))
                else:
                    no_data_day.append((code, d))
            if k % 500 == 0:
                log(f"  拉取 {k}/{len(codes)}  已用 {time.time()-t0:.0f}s")

    # 🔴 2026-10-05 review ASHARE-PIPE-03：`fails` 只认 `rows is None`，而 fetch 只取最近 800 根
    # （241 根/日 ≈ 3.3 日），守卫阈值却是 8 天 ⇒ 缺 4~8 日时**窗口外的日不落地也不计失败**
    # ⇒ 命令 ok/rc=0、coverage() 又按「日文件存在」判覆盖 ⇒ 该日永久算已覆盖。
    # 现口径：按**实际落地的日集合**判 —— ① missing 里一行都没落下的日计入 unlanded；
    # ② 落下但每只根数中位数 < 200（正常 241）的日计入 short_days；两者都让 rc≠0。
    n_rows = 0
    short_days = []
    for d, frames in sorted(by_day.items()):
        df = pd.concat(frames, ignore_index=True)
        n = write_day(d, df)
        n_rows += n
        cnts = sorted(len(f) for f in frames)
        med = cnts[len(cnts) // 2] if cnts else 0
        if med and med < 200:
            short_days.append((d, med, len(cnts)))
        log(f"  落地 {d}: {n:,} 行 / {len(frames)} 只（根数中位 {med}）")
    unlanded = [d for d in missing if not by_day.get(d)]
    # 停牌/退市分类（2026-10-09 加）：把"长期无数据"从 fails 里摘出来单列 —— 否则每天都有
    # 两只 *ST 停牌股把 rc 打成 1，**长期误报会训练人忽略告警**（本仓已有两次同型教训）。
    suspended = []
    if fails:
        fails, suspended = classify_no_data(fails, missing[0], args.suspended_days)
    log(f"完成:落地 {len(by_day)} 日 / 失败 {len(fails)} 只 / 耗时 {time.time()-t0:.0f}s")
    if via_backup:
        log(f"  其中 {len(via_backup)} 只**由备用通道救回**（主通道空返回/异常；前 10: {via_backup[:10]}）")
    if suspended:
        log(f"  长期无数据（停牌/退市，> {args.suspended_days} 天，**不计失败**）"
            f"{len(suspended)} 只: {suspended[:10]}")
    if no_data_day:
        # 2026-10-09 加：窗口里有别的交易日、但**目标日无该码** ⇒ 当天停牌/全天无成交。
        # 此前这种码**既不进 fails 也不报**（静默少码）——实测 10-08 有 4 只（000582/000668/002388/300773，
        # 源侧最后一根 bar = 202609301500 ⇒ 10-08 起停牌）。信息级，不计失败（日级判据由
        # unlanded/short_days 承担），但必须**看得见**。
        uniq = sorted({c for c, _ in no_data_day})
        log(f"  当日无数据（停牌/全天无成交，不计失败）{len(uniq)} 只"
            f"（明细 {len(no_data_day)} 条）: {uniq[:10]}")
    if fails:
        log(f"  失败(前 10): {fails[:10]}")
    if unlanded:
        log(f"  ⚠️ 未落地的缺失日 {len(unlanded)} 个（窗口外/源无数据）: {unlanded[:10]}")
    if short_days:
        log(f"  ⚠️ 根数偏少的日子 {short_days[:5]}（<200 根/只 ⇒ 多半只补到窗口内的部分日）")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    bad = bool(fails or unlanded or short_days)
    emit_json(args, not bad, {
        "landed_days": len(by_day), "rows": n_rows,
        "failed_codes": len(fails), "unlanded_days": unlanded,
        "short_days": short_days, "elapsed_s": round(time.time() - t0),
        "via_backup": len(via_backup), "failover": not args.no_failover,
        "suspended_codes": len(suspended), "suspended_sample": suspended[:10],
        "suspended_days": args.suspended_days,
        "no_data_today": len({c for c, _ in no_data_day}),
        "no_data_today_sample": sorted({c for c, _ in no_data_day})[:10],
    }, code="partial_fail",
        msg=(f"{len(fails)} 只拉取失败(前 10: {fails[:10]})"
             + (f"；长期无数据(停牌) {len(suspended)} 只不计失败" if suspended else "")
             + (f"；当日无数据 {len({c for c, _ in no_data_day})} 只不计失败"
                if no_data_day else "")
             + (f"；未落地缺失日 {len(unlanded)} 个: {unlanded[:5]}" if unlanded else "")
             + (f"；根数偏少日 {short_days[:3]}" if short_days else "")))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(_LOG.run(main))
