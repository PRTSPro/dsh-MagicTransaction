# -*- coding: utf-8 -*-
"""
T3b · 落地_复权因子xdxr(免费源自算)
====================================
代理到期后的复权因子链路:通达信 xdxr 除权除息事件(实测协议完好,bars 失效不影响)
→ 标准公式自算日因子 → parquet_v2/adj_factor/<年>.parquet 追加。

公式:除权参考价 = (前收 − 每股分红 + 配股价×配股率) / (1 + 送转率 + 配股率)
     当日因子 = 前日因子 × 前收 / 除权参考价(仅在除权日跳变,其余日不变)
字段口径:fenhong/songzhuangu/peigu/peigujia 均为每 10 股;xdxr float32 精度 1e-4 量级。

用法:
    python 复权因子xdxr.py --校准              # 公式验证:基线历史跳变 vs 公式预测(抽样)
    python 复权因子xdxr.py                     # 延续:基线末日之后的新交易日因子(幂等)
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

import os, sys, time, argparse, socket
from datetime import datetime
from pathlib import Path
import pandas as pd

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import notify_backup                         # noqa: E402
from 交易日历 import load_calendar_or_exit               # noqa: E402

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
try:                                                     # 原始层（P0-2，2026-10-18）
    from 原始层 import write as _RAW_WRITE, DOMAINS as _RAW_DOMAINS
    _RAW_OK = "xdxr" in _RAW_DOMAINS
except Exception:                                        # noqa: BLE001
    _RAW_WRITE, _RAW_OK = None, False
AF_DIR = FACT_ROOT / "adj_factor"
FACT_DIR = FACT_ROOT / "1min"        # v2 事实层（v1 退役后的前收来源）
META_DIR = ROOT / "元数据"
SERVERS = [("119.97.185.59", 7709), ("124.70.133.119", 7709), ("123.60.73.44", 7709)]


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("复权因子xdxr")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


# ── 原始层 sink（P0-2，2026-10-18）───────────────────────────────────────────
#: **当前正在取数的 ts_code** —— 给 tdxpy 的 parseResponse 补丁关联"这份 body 是哪只票的"。
#: 为什么需要：parseResponse 只拿到响应体，不知道调用方（本文件三个模式各自循环取数）。
_EV_CUR = {"v": None}


def _raw_land_xdxr(ts_code: str, body: bytes) -> None:
    """把通达信 `get_xdxr_info` 的**源响应体**落进原始层（域 `xdxr`）。

    🔴 为什么必须（2026-10-18，P0-2）：`fact/xdxr` + `fact/adj_factor` 是**全链路的价格基准**
       （回测的信号/撮合双视图、会计层都吃它），此前它不落原始层 ⇒ 事实层自身不可重建
       （J3 验收缺口，见 `工作区\三层架构迁移_20261017\实施报告_20261017.md` §5.17）。
    口径 = **请求日制**：一次 `get_xdxr_info` 返回该标的**全历史**事件，源侧不提供"历史某天的快照"
       ⇒ 目录日 = 取数当天，ident = `<ts_code>`（同一天重复取即覆盖，幂等）。
    fail-open：写失败只告警、不拖垮取数；字节完整性由门禁「原始层质检」RW-2 逐字节 sha256 兜。
    """
    if not _RAW_OK or not body:
        return
    try:
        _RAW_WRITE("xdxr", datetime.now().strftime("%Y-%m-%d"), ts_code, body,
                   url="tdx:get_xdxr_info",
                   note="通达信 get_xdxr_info 源响应体（请求日制；解压后、反序列化前）")
    except Exception as e:                               # noqa: BLE001
        log(f"  ⚠️ 原始层写失败 {ts_code}：{type(e).__name__}: {e}（已继续解析）")


def _install_raw_sink() -> bool:
    """给 tdxpy 打一层**薄补丁**：在它反序列化之前把源响应体交给原始层。

    🔴 为什么拿得到"源原样字节"（读源码实证，不是猜）：`.venv\\Lib\\site-packages\\tdxpy\\parser\\base.py`
       的 `BaseParser._call_api()` 里，`body_buf` = 收完 header+body（必要时 `zlib.decompress`）后的
       **源响应体**，紧接着 `return self.parseResponse(body_buf)`。在 `parseResponse` 之前取走即可
       —— **不需要改 tdxpy 本体**。
    🔴 **补丁必须打在 `GetXdXrInfo` 上，不能打 `BaseParser`**（2026-10-18 实测踩到）：
       `tdxpy/parser/std/get_xdxr_info.py:42` **自己定义了 `parseResponse`**（覆盖基类）
       ⇒ 补基类 = **永不执行**，而安装函数照样返回 True、日志照样说"已安装"
       ⇒ 表现是"一切看起来正常，但真跑 `--限 3` 时事实层写成功、原始层 0 文件"。
       这是"接线看着对、实际没跑"的典型，故把原因写死在这。
    ⚠️ 用"当前 code"关联而不是从 body 反推：parseResponse 只拿到字节、不知道调用方；
       本文件三个模式都在自己循环里取数，所以在调用前后 set/clear `_EV_CUR`。
    幂等：重复安装不会叠加（`_adata_hooked` 标记）。
    """
    try:
        from tdxpy.parser.std.get_xdxr_info import GetXdXrInfo
    except Exception as e:                               # noqa: BLE001
        log(f"  ⚠️ 原始层 sink 不可用（tdxpy 结构变了？）：{type(e).__name__}: {e}")
        return False
    if getattr(GetXdXrInfo, "_adata_hooked", False):
        return True
    _orig = GetXdXrInfo.parseResponse

    def _patched(self, body_buf):
        code = _EV_CUR["v"]
        # ⚠️ 必须先复制：原实现会**原地**推进 bytearray 的指针，解析完再取就是空/半截。
        snapshot = bytes(body_buf) if code is not None else None
        evs = _orig(self, body_buf)
        # 🔴 **只落"有事件"的响应**（2026-10-18 定的量控口径，不是遗漏）：
        #    日更 ③ 步走 `mode_extend` = **全市场 5000+ 只逐个取**（`日更机械.py` 的 step "3"），
        #    若每份响应都落 ⇒ 5000 文件/天 × 250 天 = **125 万文件/年**
        #    —— 正是 2026-10-17 老板刚为日志修掉的"小文件爆炸"，而且会把快照文件数再推高一档。
        #    而**无事件的响应信息量为零**（源对同一票返回空列表）；"有事件"才是有效内容。
        #    代价（已认）：某天某票"确实没有事件"这件事没有成为显式记录 —— 空集是默认假设。
        if code is not None and evs:
            try:
                _raw_land_xdxr(code, snapshot)
            except Exception as e:                       # noqa: BLE001
                log(f"  ⚠️ 原始层 sink 异常（不影响解析）：{type(e).__name__}: {e}")
        return evs

    GetXdXrInfo.parseResponse = _patched
    GetXdXrInfo._adata_hooked = True
    log("原始层 sink 已安装（域 xdxr，请求日制；补丁点 = GetXdXrInfo.parseResponse；只落有事件的）")
    return True


def _take_xdxr(api, ts_code: str):
    """在 `_EV_CUR` 作用域内取一只票的 xdxr（**三个模式共用的唯一取数出口**）。"""
    try:
        _EV_CUR["v"] = ts_code
        return api.get_xdxr_info(market_of(ts_code), ts_code.split(".")[0]) or []
    finally:
        _EV_CUR["v"] = None


def xdxr_api():
    from tdxpy.hq import TdxHq_API
    api = TdxHq_API()
    for ip, port in SERVERS:
        try:
            with socket.create_connection((ip, port), timeout=2):
                if api.connect(ip, port):
                    _install_raw_sink()      # 原始层 sink（P0-2）：解析前截源响应体
                    return api
        except Exception:
            continue
    raise RuntimeError("无可用通达信服务器")


def suffix(code: str) -> str:
    """6 位码 → 交易所后缀（**92 段必须先判**，否则被 (6,9) 抢先判成 SH）"""
    if code.startswith("92"):
        return "BJ"                     # 北交所新段（先于 9 开头判断）
    return "SH" if code.startswith("6") else \
           ("BJ" if code.startswith(("4", "8")) else "SZ")


def market_of(code: str) -> int:
    """通达信市场号：0=深 1=沪 **2=北交所**（tdxpy `MARKET_BJ`）。

    🔴 2026-10-03 全项目 review F-XD-02：原实现 `1 if code.startswith(("6","9")) else 0`
    把 **92xxxx.BJ 当成沪市**查询 ⇒ 北交所除权除息事件**恒取不到**。
    实测（tdxpy）：`get_xdxr_info(2, "920178")` 有事件（末条 20260922 cat=1），
    mkt0/mkt1 **全 0**；后果是（**修前**）`parquet_v2/xdxr/` 5,126 只里 **BJ 0 行**，
    而因子表有 351 只 BJ、业务层在市 343 只（6,589 万行 BJ 分钟）
    ⇒ 北交所后复权价在除权日**假跳变**、会计层无 BJ 公司行为。
    上一轮补的 ⚠️ 日志因 `ev_new` 永不含 BJ 而**恒不可达**（"修复"是死的）。
    """
    if code.startswith("92") or code.startswith(("4", "8")):
        return 2                        # 北交所（92 段先判，见 suffix 注释）
    return 1 if code.startswith("6") else 0


def universe_all():
    """全部标的(含北交所——因子需要全市场;腾讯分钟不覆盖 BSE 但因子仍需)"""
    import duckdb
    # 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
    con = duckdb.connect()
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' "
                "AS bizck (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
    rows = con.execute(
        "SELECT ts_code FROM bizck.stock_universe WHERE is_delisted = FALSE").fetchall()
    con.close()
    return sorted(r[0] for r in rows)


def baseline_factors(codes):
    """基线因子: {ts_code: DataFrame(trade_date, adj_factor) 按日升序}"""
    out = {c: [] for c in codes}
    for f in sorted(AF_DIR.glob("????.parquet")):
        d = pd.read_parquet(f)
        d = d[d["ts_code"].isin(out)]
        for c, g in d.groupby("ts_code"):
            out[c].append(g)
    return {c: (pd.concat(v, ignore_index=True).sort_values("trade_date")
                if v else pd.DataFrame(columns=["trade_date", "adj_factor"]))
            for c, v in out.items()}


_CONN = None


def _con():
    """复用的 DuckDB 连接（只读 parquet 文件，不碰业务库）"""
    global _CONN
    if _CONN is None:
        import duckdb
        _CONN = duckdb.connect()
        _CONN.execute("SET threads=4")
    return _CONN


def prev_close_from_1min(code: str, date: str):
    """取该股 date 当日最后一根 1min 的收盘(=当日未复权收盘)

    v1 冻结层退役(2026-09-22)后改读 v2 事实层：同为不复权口径，且活水至最新交易日。
    当月文件形态：归档月为 data.parquet，当月为 <yyyy-mm-dd>.parquet。
    """
    ym = f"{date[:4]}-{date[4:6]}"
    day = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    f = None
    for cand in (FACT_DIR / ym / "data.parquet", FACT_DIR / ym / f"{day}.parquet"):
        if cand.exists():
            f = cand
            break
    if f is None:
        return None
    r = _con().execute(f"""
        SELECT close FROM read_parquet('{f.as_posix()}')
        WHERE ts_code = '{code}' AND CAST(trade_time AS DATE) = DATE '{day}'
        ORDER BY trade_time DESC LIMIT 1""").fetchone()
    return float(r[0]) if r else None


def event_ratio(ev, prev_close: float):
    """事件 → 当日因子跳变比 = 前收 / 除权参考价;非除权类事件返回 None"""
    cat = ev.get("category")
    if cat not in (1, 2, 3):
        return None
    div = (ev.get("fenhong") or 0) / 10.0
    send = (ev.get("songzhuangu") or 0) / 10.0
    prate = (ev.get("peigu") or 0) / 10.0
    pprice = (ev.get("peigujia") or 0)
    denom = 1 + send + prate
    if denom <= 0:
        return None
    ex_ref = (prev_close - div + pprice * prate) / denom
    ex_ref = round(ex_ref, 2)          # 交易所公布的除权参考价保留 2 位小数
    if ex_ref <= 0:
        return None
    return prev_close / ex_ref


def event_date(ev):
    """事件 dict 中的除权日:year/month/day 三个整数字段 → 8 位 YYYYMMDD"""
    y, m, d = ev.get("year"), ev.get("month"), ev.get("day")
    if y and m and d:
        return f"{int(y):04d}{int(m):02d}{int(d):02d}"
    return None


def mode_calibrate(args):
    """公式验证:基线历史跳变 vs xdxr 事件+前收 的公式预测"""
    import random
    codes = universe_all()
    random.seed(42)
    sample = random.sample(codes, min(args.样本数, len(codes)))
    bl = baseline_factors(sample)
    api = xdxr_api()
    n_imp = n_ok = 0
    bad_samples = []
    for c in sample:
        b = bl[c]
        if len(b) < 2:
            continue
        f = b["adj_factor"].to_numpy(dtype="float64")
        d = b["trade_date"].to_numpy()
        jumps = [(i, f[i] / f[i - 1]) for i in range(1, len(f))
                 if f[i - 1] > 0 and abs(f[i] / f[i - 1] - 1) > 1e-4]
        if not jumps:
            continue
        try:
            evs = _take_xdxr(api, c)
        except Exception:
            continue
        ev_by_date = {}
        for ev in evs:
            ed = event_date(ev)
            if ed and ev.get("category") in (1, 2, 3):
                ev_by_date[ed] = ev
        for i, implied in jumps[-args.每标的:]:
            ex_date = d[i]
            ev = ev_by_date.get(ex_date)
            if ev is None:
                continue
            pc = prev_close_from_1min(c, d[i - 1])
            if not pc:
                continue
            pred = event_ratio(ev, pc)
            if pred is None:
                continue
            n_imp += 1
            if abs(implied - pred) / abs(pred) <= 1e-3:
                n_ok += 1
            elif len(bad_samples) < 5:
                bad_samples.append((c, ex_date, implied, pred))
    api.disconnect()
    rate = n_ok / n_imp if n_imp else 0
    log(f"校准:可比跳变 {n_imp} 个,公式命中 {n_ok}({rate:.1%},阈值 1e-3)")
    for x in bad_samples:
        log(f"  样差 {x[0]} {x[1]}: 基线隐含 {x[2]:.6f} vs 公式预测 {x[3]:.6f}")
    if rate < 0.95:
        log(f"！命中率 {rate:.1%} <95%,超出已知分红源差范围(约3.4%),公式或字段口径需人工排查,禁止用于延续模式")
        sys.exit(1)
    if rate < 0.99:
        log(f"命中率 {rate:.1%} 处于已知分红源差范围(基线 96.6%,2026-09-29 用户接受为运行基线),校准通过(带源差标注)")
    log("校准通过 ✓")


def mode_extend(重算自: str | None = None):
    """延续:基线末日之后的新交易日因子(常量携带 + 除权日跳变)"""
    import requests
    codes = universe_all()
    bl = baseline_factors(codes)
    d0 = max(b["trade_date"].max() for b in bl.values() if len(b))
    cal = load_calendar_or_exit(cmd="复权因子xdxr", log=log)   # fail-closed：日历过期即 rejected
    all_days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str).tolist())
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        all_days = [d for d in all_days if d < today]
    else:
        all_days = [d for d in all_days if d <= today]
    # 🔴 2026-10-05 review ASHARE-PIPE-02：原判据 d > d0 ⇒ 上一次因「前收取不到」而常量携带的日
    # （<= d0）**重跑够不到**，配 drop_duplicates 缺省 keep=first 更是「重跑修不回」。现口径：
    # 缺省仍只算新日，另支持 --重算自 YYYYMMDD 从该日（含）重算，因子基数取该日**前一交易日**
    # 的值（累计链不能从中间断点续）。
    if 重算自:
        work_days = [d for d in all_days if d >= 重算自]
        prev_ref = max([d for d in all_days if d < 重算自], default=None)
    else:
        work_days = [d for d in all_days if d > d0]
        prev_ref = d0
    if not work_days:
        log(f"基线已到 {d0},无新交易日 ✓")
        return 0
    log(f"{'重算 ' + 重算自 if 重算自 else '延续 '}{prev_ref} → {work_days[-1]}（{len(work_days)} 日）")
    # 🔴 2026-10-09 删除残留行 `log(f"延续 {d0} → {new_days[-1]}…")`：
    # 它是 ASHARE-PIPE-02（11abd50, 2026-10-05）改口径时留下的**旧变量名** ——
    # `new_days` 在该函数里从未定义 ⇒ **NameError 直接崩**，而这条路径要等"有新的待处理交易日"
    # 才会走到，日更自 09-30 后一直没跑 ⇒ 潜伏到 2026-10-09 补数据时才炸，
    # 且会把 ④ build-biz 连带打挂（丢行 100% 被拒 ⇒ T5 红）。同类"改口径留旧名"一律
    # 由 `scripts\v2\质检\未定义名检查.py` 静态拦（见该脚本说明）。

    # xdxr 事件(全标的,每标的一次调用)
    api = xdxr_api()
    ev_new = {}                        # ts_code → {ex_date: ratio 还需前收,先存事件}
    t0 = time.time()
    for k, c in enumerate(codes, 1):
        try:
            evs = _take_xdxr(api, c)
        except Exception:
            evs = []
        for ev in evs:
            ed = event_date(ev)
            if ed and (prev_ref is None or ed > prev_ref) and ed <= work_days[-1] and ev.get("category") in (1, 2, 3):
                ev_new.setdefault(c, {})[ed] = ev
        if k % 1000 == 0:
            log(f"  xdxr {k}/{len(codes)}  已用 {time.time()-t0:.0f}s")
    api.disconnect()
    log(f"基线后有除权事件的标的 {len(ev_new)} 只")

    # 受影响标的的前收:腾讯日线
    prev_close = {}
    # 🔴 2026-10-05 review ASHARE-PIPE-02：已知有除权事件却拿不到前收 ⇒ 该日 factor 常量携带、
    # 后复权价假跳变。原先只打日志、rc 仍 0；现计数并在收尾 fail-loud（北交所仍只警告 ——
    # BJ 分钟自 2026-09-21 断更属已登记限制）。
    missing_pc = []
    if ev_new:
        s = requests.Session(); s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0"})
        for c, evs in ev_new.items():
            if c.endswith(".BJ"):
                # 🔴 2026-10-03 review F-XD-02：腾讯不覆盖 BSE ⇒ 前收改走**事实层 1min**
                # （同为不复权口径，`prev_close_from_1min` 本就是因子链的前收来源）。
                # 原先这里直接 `continue`（常量携带 + 一句恒不可达的警告）：market_of 修好
                # 之后 BJ 事件能取到了，若还跳过前收，等于把"取不到事件"换成"取到事件不
                # 跳变"，因子照样是错的 —— 两个 bug 一起才算修完。
                for ed in evs:
                    before = [d2 for d2 in all_days if d2 < ed]
                    pc = prev_close_from_1min(c, before[-1]) if before else None
                    if pc:
                        prev_close[(c, ed)] = float(pc)
                    else:
                        log(f"  ⚠️ {c} {ed} 北交所：事实层取不到前收"
                            f"（BJ 分钟自 2026-09-21 断更，见已知陷阱），"
                            f"该日 factor 常量携带 —— 后复权价有假跳变，收益率不可信")
                continue
            pfx = "sh" if c.startswith(("6", "9")) else "sz"
            # 🔴 2026-10-05 review ASHARE-PIPE-02：**加重试**（原先一次失败即常量携带、rc 仍 0）。
            day, err = [], None
            for _try in range(3):
                try:
                    r = s.get("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/kline",
                              params={"param": f"{pfx}{c.split('.')[0]},day,,,320"}, timeout=20)
                    day = r.json().get("data", {}).get(f"{pfx}{c.split('.')[0]}", {}).get("day") or []
                    if day:
                        break
                except Exception as e:  # noqa: BLE001
                    err = e
                time.sleep(1.5 * (_try + 1))
            try:
                closes = {x[0].replace("-", ""): float(x[2]) for x in day}
                for ed in evs:
                    # 除权日前一交易日 = day 序列中 < ed 的最近一天
                    before = [d2 for d2 in sorted(closes) if d2 < ed]
                    if before:
                        prev_close[(c, ed)] = closes[before[-1]]
                    else:
                        # 有除权事件却拿不到前收 ⇒ factor 会常量携带（后复权价假跳变）
                        missing_pc.append((c, ed, ('日线空' if not day else '无更早收盘')
                                          + (f" ({str(err)[:40]})" if err else "")))
            except Exception as e:
                log(f"  {c} 日线获取失败 {str(e)[:60]}")

    # 逐标的生成新交易日行
    frames = []
    n_jump = 0
    for c in codes:
        b = bl[c]
        _bb = b[b["trade_date"] <= prev_ref] if prev_ref else b.iloc[0:0]
        f_last = float(_bb["adj_factor"].iloc[-1]) if len(_bb) else 1.0
        factor = f_last
        for d in work_days:
            if c in ev_new and d in ev_new[c]:
                pc = prev_close.get((c, d))
                if pc:
                    ratio = event_ratio(ev_new[c][d], pc)
                    if ratio:
                        factor = factor * ratio
                        n_jump += 1
            frames.append((c, d, factor))
    df = pd.DataFrame(frames, columns=["ts_code", "trade_date", "adj_factor"])
    ym = work_days[-1][:4]
    out = AF_DIR / f"{ym}.parquet"
    tmp = str(out) + ".tmp"
    old = pd.read_parquet(out) if out.exists() else pd.DataFrame(
        columns=["ts_code", "trade_date", "adj_factor"])
    # 🔴 2026-10-05 review ASHARE-PIPE-02：缺省 keep=first + old 在前 ⇒ 重算的新值永远输给旧值
    # （重跑修不回）。改 keep=last（本次生成的行在 concat 之后 ⇒ 新值胜出）。
    df = pd.concat([old, df], ignore_index=True).drop_duplicates(
        subset=["ts_code", "trade_date"], keep="last")
    df.sort_values(["ts_code", "trade_date"]).to_parquet(tmp, index=False)
    os.replace(tmp, out)
    log(f"落地 {len(work_days)} 日 × {len(codes)} 只(除权跳变 {n_jump} 次)→ {out.name}")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    if missing_pc:
        log(f"rejected: {len(missing_pc)} 个除权事件拿不到前一交易日收盘价（factor 会常量携带、"
            f"后复权价假跳变）——前 5: {missing_pc[:5]}；修完用 --重算自 <最早受影响交易日> 重算")
        return 1
    return 0


# ---------------------------------------------------------------- 事件明细落地

XDXR_DIR = FACT_ROOT / "xdxr"


def mode_dump_events(args):
    """把 xdxr 除权除息**明细**落地为事件表（除权除息会计层的数据前提）。

    为什么需要（2026-09-29）：会计层要区分「送转 / 现金分红 / 配股」——
    送转要调股数与成本价、分红要记现金流入、配股要现金流+股数，三者处理方式完全不同，
    而**从因子变化反推不出来**（同一个跳变可能是送转也可能是分红）。
    此前明细每次现从通达信拉、用完即弃，只落了算好的因子；本模式把明细落成**不可变事实**。

    行业对照：zipline 的 bundle = "pricing data, **adjustment data**, and an asset database"，
    本表即其中的 adjustment data；qlib 只靠 `$factor` 一个数够用，是因为它不做会计层。

    口径：`div_per_share / send_per_share / pei_per_share` 均为**每股**（源为每 10 股，已 ÷10）；
    `ex_date` 为除权日 YYYYMMDD；`category` 保留源分类（1/2/3）。
    落盘：`parquet_v2/xdxr/<年>.parquet`（按除权日年份分片，与 adj_factor 同风格，原子落盘）。
    """
    codes = universe_all()
    if args.限:
        codes = codes[: args.限]
    api = xdxr_api()
    rows = []
    t0 = time.time()
    try:
        for k, c in enumerate(codes, 1):
            try:
                evs = _take_xdxr(api, c)
            except Exception:
                evs = []
            for ev in evs:
                ed = event_date(ev)
                cat = ev.get("category")
                if not ed or cat not in (1, 2, 3):
                    continue
                rows.append((
                    c, ed, int(cat),
                    float(ev.get("fenhong") or 0) / 10.0,       # 每股现金分红
                    float(ev.get("songzhuangu") or 0) / 10.0,   # 每股送转
                    float(ev.get("peigu") or 0) / 10.0,         # 每股配股
                    float(ev.get("peigujia") or 0),             # 配股价
                ))
            if k % 500 == 0:
                log(f"  xdxr {k}/{len(codes)}  事件 {len(rows)} 条  已用 {time.time()-t0:.0f}s")
    finally:
        api.disconnect()

    if not rows:
        log("！未取到任何除权除息事件（检查通达信协议/网络）")
        return
    df = pd.DataFrame(rows, columns=[
        "ts_code", "ex_date", "category",
        "div_per_share", "send_per_share", "pei_per_share", "pei_price"])
    df = df.drop_duplicates(subset=["ts_code", "ex_date", "category"])
    XDXR_DIR.mkdir(parents=True, exist_ok=True)
    n_year = 0
    for ym, g in df.groupby(df["ex_date"].str[:4]):
        out = XDXR_DIR / f"{ym}.parquet"
        tmp = str(out) + ".tmp"
        old = pd.read_parquet(out) if out.exists() else None
        if old is not None:
            g = pd.concat([old, g], ignore_index=True).drop_duplicates(
                subset=["ts_code", "ex_date", "category"])
        g.sort_values(["ex_date", "ts_code"]).to_parquet(tmp, index=False)
        os.replace(tmp, out)
        n_year += 1
        log(f"  {out.name}: {len(g):,} 条")
    n_div = int((df["div_per_share"] > 0).sum())
    n_send = int((df["send_per_share"] > 0).sum())
    n_pei = int((df["pei_per_share"] > 0).sum())
    log(f"落地事件 {len(df):,} 条 / {df['ts_code'].nunique()} 只 / {n_year} 个年份分片 → {XDXR_DIR}")
    log(f"  含现金分红 {n_div:,} 条 / 送转 {n_send:,} 条 / 配股 {n_pei:,} 条")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--校准", action="store_true")
    ap.add_argument("--落地事件", action="store_true",
                    help="把 xdxr 除权除息明细落成事件表（parquet_v2/xdxr/），供会计层消费")
    ap.add_argument("--重算自",
                    help="从该交易日(YYYYMMDD,含)重算因子 —— 修「前收缺失导致的常量携带」；缺省只算基线之后的新日")
    ap.add_argument("--限", type=int, default=0, help="只处理前 N 只（测试用，0=全部）")
    ap.add_argument("--样本数", type=int, default=120)
    ap.add_argument("--每标的", type=int, default=6)
    args = ap.parse_args()
    if args.校准:
        mode_calibrate(args)
    elif args.落地事件:
        mode_dump_events(args)
    else:
        sys.exit(mode_extend(args.重算自))


if __name__ == "__main__":
    _LOG.run(main)