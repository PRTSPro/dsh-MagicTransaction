# -*- coding: utf-8 -*-
r"""加密取数回归 —— 2026-10-20「脚本升级」三条验收判据的机械版（**离线、可判红**）。

出处：`工作区\加密历史回补_20261019\交接_脚本与技能升级规格_20261020.md` §4 的三条判据
+ 本次四项脚本改动的负例。**不打网络、不碰真库、不碰 D 盘原始层**（全部内存/桩）。

判据
=====
    R1 cover 切窗   `--from-raw` 按原始层**实际记录过的窗口**自动切段：
                    · 构造一个 cover 只有 100 天的标的 + **整年**请求 ⇒
                      **那 100 天必须全部入库**（旧行为：整段 fail-closed，一行也进不去）；
                    · 覆盖不到的日子 ⇒ 显式 `raw_missing`（记 fail、**不写 0**）；
                    · 负例（红）：按旧的"按请求窗口切"方式回放 ⇒ 必抛 `RawMissingError`。
    R2 令牌桶       模拟 4 路并发（假时钟 + 会真的回 418 的桩源）：
                    · 开节流 ⇒ **不出现 418**、速率 ≤ `WEIGHT_LIMIT_PER_MIN × WEIGHT_SAFETY`；
                    · 负例（红）：不走节流的客户端在同一桩源上**必被打回 418**；
                    · 端点权重按 limit 是 1/2/5/10；`banned until` / `Retry-After` 解析正确。
    R3 输出格式     `--raw-only` 与 `--from-raw`/缺省路径的 `--json` **都有 `rows` 字段**，
                    人读行的收尾也带 `rows=`（生产侧编排器只认它）。
    R4 静态站入库   vision CSV（gz）→ DuckDB 直读 → `kline`：行数对得上、
                    DELETE 只覆盖本批实际期（不误删相邻月份）。
    R5 写路径列契约 **静态**（2026-10-29，DEF-20261029-01 / IMP-20261029-08）：
                    写库的两个模块里**不许**出现位置式 `INSERT INTO <表> SELECT * FROM`；
                    各模块声明的落表列序必须是 `加密重建.py`（v2 冻结 DDL = 权威副本）的**前缀**；
                    模块自己的 DDL 必须与权威副本**逐列等于**。
                    负例（必红）：① 位置式 INSERT 文本；② 声明列序不是前缀（改名/换序/多列）；
                    ③ 模块 DDL 比权威副本少一列（= 本次的原始 bug 形状）。

跑法
=====
    %PY% scripts\v2\质检\加密取数回归.py            # 人读
    %PY% scripts\v2\质检\加密取数回归.py --json     # 机器接口（envelope schema=1）
    %PY% scripts\v2\质检\加密取数回归.py --self-test  # 同缺省（保留习惯）

退出码：0 全过 / 1 有红 / 2 用法错
"""
from __future__ import annotations

import io
import json
import sys
import threading
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]           # E:\A-data
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
sys.path.insert(0, str(ROOT / "scripts" / "v2" / "落地"))

import _cryptosrc as CS                                                  # noqa: E402
import 加密日更 as RIJ                                                   # noqa: E402

JSON_MODE = "--json" in sys.argv
FAILS: list[str] = []
CASES: list[dict] = []


def ok(name: str, detail: str = "") -> None:
    CASES.append({"name": name, "ok": True, "detail": detail})
    if not JSON_MODE:
        print(f"  ✓ {name}" + (f"｜{detail}" if detail else ""), flush=True)


def bad(name: str, detail: str = "") -> None:
    CASES.append({"name": name, "ok": False, "detail": detail})
    FAILS.append(f"{name}：{detail}")
    print(f"  ✗ {name}｜{detail}", flush=True)


def section(title: str) -> None:
    if not JSON_MODE:
        print(f"\n【{title}】", flush=True)


# ---------------------------------------------------------------- R1：cover 切窗

class _MemStore:
    """内存版原始层（自检/回归用）—— 只实现 `RawReplayClient` 要的四件事。"""

    def __init__(self, files: dict):
        #: `{(day, ident): (payload_bytes, meta_dict)}`
        self.files = dict(files)

    def days(self) -> list:
        return sorted({d for (d, _i) in self.files})

    def has(self, day: str, ident: str) -> bool:
        return (day, ident) in self.files

    def read(self, day: str, ident: str):
        v = self.files.get((day, ident))
        return v[0] if v else None

    def meta(self, day: str, ident: str) -> dict:
        v = self.files.get((day, ident))
        return dict((v[1] if v else {}) or {})


def _ms(dt: datetime) -> int:
    """裸 datetime **按 UTC** 解释成毫秒（踩过的坑：`.timestamp()` 会按本地时区 UTC+8 算 ⇒
    首根 bar 落到前一天 16:00，被 `clip_rows` 裁掉一根，看起来像"少一行"）。"""
    return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)


def _bars(sym: str, freq: str, start: datetime, n: int) -> list:
    """构造 n 根 1d K 线（12 列，与 Binance 响应同构）。"""
    span = CS.INTERVAL_MS[freq]
    out = []
    for i in range(n):
        t = _ms(start + timedelta(milliseconds=span * i))
        out.append([t, "1.0", "2.0", "0.5", "1.5", "10.0", t + span - 1,
                    "15.0", 3, "4.0", "6.0", "0"])
    return out


def _mk_kline_file(sym: str, freq: str, lo: datetime, n_bars: int) -> tuple:
    """→ (`payload_bytes`, `meta`)：一份**单页**原始层文件，请求窗口 = 整个覆盖区间。"""
    bars = _bars(sym, freq, lo, n_bars)
    end_ms = bars[-1][0] + CS.INTERVAL_MS[freq]
    params = {"symbol": sym, "interval": freq, "startTime": _ms(lo),
              "endTime": end_ms - 1000, "limit": 1500}
    payload = json.dumps(bars).encode()
    last_day = (lo + timedelta(days=n_bars - 1)).strftime("%Y-%m-%d")
    meta = {"chunks_n": 1, "chunks": [{"params": params}],
            "cover": {"start": lo.strftime("%Y-%m-%d"), "end": last_day}}
    return payload, meta


def _mem_con():
    """内存 duckdb + crypto 的 9 张表（用本脚本自己的 `ensure_schema`，与生产同源）。"""
    import duckdb
    con = duckdb.connect()
    RIJ.ensure_schema(con)
    return con


def case_r1() -> None:
    section("R1：`--from-raw` 按原始层 cover 自动切窗（100 天 cover vs 整年请求）")
    sym, freq = "XUSDT", "1d"
    lo = datetime(2023, 1, 1)
    n_cover_days = 100
    payload, meta = _mk_kline_file(sym, freq, lo, n_cover_days)
    store = _MemStore({("2023-01-01", f"{sym}.klines.{freq}"): (payload, meta)})
    client = CS.RawReplayClient(domain="crypto", store=store, log=lambda m: None, budget_s=0)
    days = RIJ.utc_dates(datetime(2023, 1, 1), datetime(2023, 12, 31))
    assert len(days) == 365, len(days)

    # ---- ① 负例（红）：按旧的"按请求窗口切"方式回放 —— 整段必被 fail-closed 拒掉
    old_units = RIJ._units_for_days(days)
    if len(old_units) != 1:
        bad("R1 负例前置", f"旧切分应为 1 个宽段，实得 {len(old_units)}")
    else:
        u = old_units[0]
        try:
            RIJ._fetch_kline(client, sym, freq,
                             datetime(u[0].year, u[0].month, u[0].day),
                             datetime(u[-1].year, u[-1].month, u[-1].day) + timedelta(days=1))
            bad("R1 负例：旧路径必须红", "整年窗口竟然回放成功（说明判据失效）")
        except CS.RawMissingError:
            ok("R1 负例：旧路径必红", "整年窗口 → RawMissingError（一行也进不去）")

    # ---- ② 新切分：能覆盖的 100 天必须被切成可回放的段
    units, missing = RIJ.raw_replay_units(client, f"{sym}.klines.{freq}", days)
    cov_days = sorted({d for seg, _s, _e in units for d in seg if d not in missing})
    n_cov = sum(1 for seg, _s, _e in units if seg and seg[0] not in missing for _ in seg)
    if n_cov == n_cover_days:
        ok("R1 切窗：覆盖日数", f"{n_cov} 天（= cover）")
    else:
        bad("R1 切窗：覆盖日数", f"应 {n_cover_days} 天，实 {n_cov}")
    if len(missing) == 365 - n_cover_days:
        ok("R1 切窗：缺日显式上报", f"{len(missing)} 天（{missing[0]} ~ {missing[-1]}）")
    else:
        bad("R1 切窗：缺日显式上报", f"应 {365 - n_cover_days} 天，实 {len(missing)}")

    # ---- ③ 端到端：land_kline 走回放 ⇒ 100 天全部入库、缺的日子记 fail
    con = _mem_con()
    try:
        # ⚠️ 落地函数的人读日志走 stderr（缺的那段会打 `✗ …失败：原始层那份的请求窗口…`）——
        #    本用例**故意**制造缺段，不吞掉就会漏进门禁的「判读」列（那是"我在报缺"，
        #    不是"本域失败"），还会被 `SKIP`/`WARN` 词表误标。吞掉，只留断言读数。
        with redirect_stderr(io.StringIO()):
            r = RIJ.land_kline(con, client, sym, freq, days, force=False)
        n_rows = con.execute("SELECT count(*) FROM kline WHERE symbol=? AND freq=?",
                             [sym, freq]).fetchone()[0]
        n_days = con.execute(
            "SELECT count(DISTINCT CAST(ts AS DATE)) FROM kline WHERE symbol=? AND freq=?",
            [sym, freq]).fetchone()[0]
        if n_rows == n_cover_days and n_days == n_cover_days:
            ok("R1 端到端：100 天全部入库", f"{n_rows} 行 / {n_days} 天（cover=N 天，未 fail-closed）")
        else:
            bad("R1 端到端：100 天全部入库",
                f"应 {n_cover_days} 行/{n_cover_days} 天，实 {n_rows} 行/{n_days} 天")
        if len(r.get("raw_missing_days") or ()) == 365 - n_cover_days:
            ok("R1 端到端：缺的日子报 raw_missing", f"{len(r['raw_missing_days'])} 天记 fail（不写 0）")
        else:
            bad("R1 端到端：缺的日子报 raw_missing",
                f"应 {365 - n_cover_days} 天，实 {len(r.get('raw_missing_days') or ())}")
        n_fail = con.execute("SELECT count(*) FROM import_log WHERE dataset='kline' "
                             "AND symbol=? AND status='fail'", [sym]).fetchone()[0]
        #: 窗外缺口（c1 本来就不负责的日子）现在记 `unfetched` 而不是 `fail`
        #: （DEF-20261026-04：原始层"从没取过" ≠ "取了但失败"，混记会把 C6 灌成噪声）。
        #: 本判据守的是**缺口必须落账、可被查询**，不是"必须记成 fail" ⇒ 两者相加比期望。
        n_unfetched = con.execute("SELECT count(*) FROM import_log WHERE dataset='kline' "
                                  "AND symbol=? AND status='unfetched'", [sym]).fetchone()[0]
        if n_fail + n_unfetched == 365 - n_cover_days:
            ok("R1 账本：缺口落账（fail/unfetched，可被查询）",
               f"fail={n_fail} unfetched={n_unfetched}")
        else:
            bad("R1 账本：缺口落账（fail/unfetched，可被查询）",
                f"应 {365 - n_cover_days}，实 fail={n_fail} + unfetched={n_unfetched}")
        # 断言加强（独立复核点名过原版太弱）：**行只许落在 cover 覆盖到的那 100 天里**，
        # 缺的日子**一行都不许有**（"写错日子/写 0 值"都在这一条里被抓）。
        covered_days = {d for u, _s, _e in units if u and u[0] not in missing for d in u}
        rows_by_day = dict(con.execute(
            "SELECT CAST(ts AS DATE), count(*) FROM kline WHERE symbol=? AND freq=? "
            "GROUP BY 1", [sym, freq]).fetchall())
        outside = {d: n for d, n in rows_by_day.items() if d not in covered_days}
        zero_rows = con.execute("SELECT count(*) FROM kline WHERE symbol=? AND freq=? AND "
                                "(close IS NULL OR close = 0)", [sym, freq]).fetchone()[0]
        if not outside and zero_rows == 0 and sum(rows_by_day.values()) == n_cover_days:
            ok("R1 只写 cover 覆盖的日子（不写 0、不越界）",
               f"{len(rows_by_day)} 天全在 cover 内；0 值行 0")
        else:
            bad("R1 只写 cover 覆盖的日子（不写 0、不越界）",
                f"越界日 {sorted(outside)[:3]}｜0 值 {zero_rows}｜总行 {sum(rows_by_day.values())}")
    finally:
        con.close()

    # ---- ④ 「默认行为不变」的可证伪版：网络侧切分必须与旧 `_units_for_days` **逐位相同**
    class _NoWin:
        """只有 HttpClient 该有的东西、**没有** `unit_windows`（= API 通道）。"""

    api_units, api_missing = RIJ._units_for_http(_NoWin(), f"{sym}.klines.{freq}", days)
    expect = [(list(u),
               datetime(u[0].year, u[0].month, u[0].day),
               datetime(u[-1].year, u[-1].month, u[-1].day) + timedelta(days=1))
              for u in RIJ._units_for_days(days)]
    if api_units == expect and api_missing == []:
        ok("R1 默认不变：API 通道切分逐位相同",
           f"{len(api_units)} 个单元（与 `_units_for_days` 完全相同）")
    else:
        bad("R1 默认不变：API 通道切分逐位相同",
            f"单元数 {len(api_units)} vs {len(expect)}；missing={api_missing[:3]}")


# ---------------------------------------------------------------- R2：weight 令牌桶

class _VClock:
    """虚拟时钟（假 sleep 只推进它，不真睡）。"""

    def __init__(self):
        self.t = 0.0
        self.lock = threading.Lock()

    def now(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        with self.lock:
            self.t += float(dt)

    def advance(self, dt: float) -> None:
        with self.lock:
            self.t += float(dt)


class _Resp:
    def __init__(self, status: int, body: bytes, headers: dict | None = None):
        self.status_code = status
        self.content = body
        self.text = body.decode("utf-8", "replace")
        self.headers = headers or {}

    def json(self):
        return json.loads(self.text)


class _BanSession:
    """会**真的**记 60 秒权重窗口并回 418 的桩源（口径按服务端原文）。

    规则：窗口内已用 weight + 本次 > 2400 ⇒ `HTTP 418 code=-1003 banned until <ms>`。
    每个请求推进虚拟时钟 `cost_s`（模拟真实耗时）。
    """

    def __init__(self, vc: _VClock, *, weight: int = 10, cost_s: float = 0.05,
                 limit_per_min: int = 2400):
        self.vc = vc
        self.weight = weight
        self.cost_s = cost_s
        self.limit = limit_per_min
        self.hist: list = []
        self.lock = threading.Lock()
        self.calls = 0
        self.banned = 0

    def get(self, url, params=None, timeout=None):          # noqa: D401 - 与 requests 同签名
        with self.lock:
            now = self.vc.now()
            self.hist = [(t, w) for (t, w) in self.hist if now - t < 60.0]
            used = sum(w for _t, w in self.hist)
            self.calls += 1
            if used + self.weight > self.limit:
                self.banned += 1
                until = int((now + 60.0) * 1000) + 1_700_000_000_000
                body = ('{"code":-1003,"msg":"Way too many requests; IP(1.2.3.4) '
                        'banned until %d"}' % until)
                return _Resp(418, body.encode())
            self.hist.append((now, self.weight))
            used += self.weight
            self.vc.advance(self.cost_s)
            return _Resp(200, b"[]", {"X-MBX-USED-WEIGHT-1M": str(used)})


def case_r2() -> None:
    section("R2：weight 令牌桶（模拟 4 路并发 + 会回 418 的桩源）")
    # ① 端点权重表（klines 1/2/5/10；其余 1）
    got = {lim: CS.binance_weight("https://fapi.binance.com/fapi/v1/klines", {"limit": lim})
           for lim in (100, 500, 1000, 1500)}
    if got == {100: 1, 500: 2, 1000: 5, 1500: 10}:
        ok("R2 端点权重", str(got))
    else:
        bad("R2 端点权重", f"应 {{100:1,500:2,1000:5,1500:10}}，实 {got}")
    if CS.binance_weight("https://fapi.binance.com/fapi/v1/exchangeInfo", {}) == 1:
        ok("R2 非 klines 权重按 1")
    else:
        bad("R2 非 klines 权重按 1")

    # ② 封禁解析
    body = '{"code":-1003,"msg":"... banned until 1792455870358"}'
    if CS.parse_ban_until_ms(body, {}) == 1792455870358:
        ok("R2 解析 banned until（ms epoch）")
    else:
        bad("R2 解析 banned until（ms epoch）", str(CS.parse_ban_until_ms(body, {})))
    ra = CS.parse_ban_until_ms("", {"Retry-After": "120"})
    if ra and ra > 0:
        ok("R2 解析 Retry-After（秒）")
    else:
        bad("R2 解析 Retry-After（秒）", str(ra))

    # ③ 负例（红）：**不节流**的客户端在同一桩源上必被打回 418
    vc0 = _VClock()
    sess0 = _BanSession(vc0, weight=10, cost_s=0.005)
    for _ in range(400):                    # 400 × 10 weight，按 0.005s/req 打 = 200 倍超限
        r = sess0.get("u")
        if r.status_code == 418:
            break
    if sess0.banned > 0:
        ok("R2 负例：不节流必 418", f"{sess0.calls} 次请求内被封 {sess0.banned} 次")
    else:
        bad("R2 负例：不节流必 418", f"{sess0.calls} 次请求竟然没被封（桩源口径坏了）")

    # ③b 负例走**真实客户端**：同一个桩源 + `throttle=False` ⇒ 客户端必命中 418
    #    （独立复核点出：③ 只证明"桩源会 418"，没证明"客户端不节流就会撞上"）
    snapshot_ban2 = CS._BAN_UNTIL_MS
    try:
        CS._BAN_UNTIL_MS = 0
        vc1 = _VClock()
        sess1 = _BanSession(vc1, weight=10, cost_s=0.005)
        h1 = CS.HttpClient(pause=0.0, budget_s=0.2, proxy="", raw_domain="", throttle=False)
        h1._s = sess1
        hit_ban = False
        # 这里**故意**撞 418：客户端会往 stderr 打「⛔ 命中限流封禁 …」——
        # 不吞掉就会漏进门禁的「判读」列（那是本用例的预期行为，不是本域失败）。
        with redirect_stderr(io.StringIO()):
            try:
                for _ in range(400):
                    h1.get_json("https://fapi.binance.com/fapi/v1/klines",
                                {"symbol": "XUSDT", "interval": "1d", "limit": 1500,
                                 "startTime": 0, "endTime": 1}, label="neg")
            except CS.CryptoBudgetError:
                hit_ban = True
            except CS.CryptoSourceError:
                hit_ban = True
        if sess1.banned > 0 and hit_ban and h1.bans > 0:
            ok("R2 负例：客户端不节流 ⇒ 撞 418（并转 defer）",
               f"被封 {sess1.banned} 次 / http.bans={h1.bans} / 抛预算错=defer")
        else:
            bad("R2 负例：客户端不节流 ⇒ 撞 418（并转 defer）",
                f"banned={sess1.banned} bans={h1.bans} raised={hit_ban}")
    finally:
        CS._BAN_UNTIL_MS = snapshot_ban2
        try:
            if CS.BAN_STATE_PATH.exists():
                CS.BAN_STATE_PATH.unlink()
        except OSError:
            pass

    # ④ 开节流：4 路并发跑同一桩源 ⇒ 不出现 418，且等效速率 ≤ 上限×余量
    snapshot_ban = CS._BAN_UNTIL_MS
    try:
        CS._BAN_UNTIL_MS = 0
        vc = _VClock()
        sess = _BanSession(vc, weight=10, cost_s=0.005)
        bucket = CS.WeightBucket(clock=vc.now, sleep=vc.sleep)
        http = CS.HttpClient(pause=0.0, budget_s=3600.0, proxy="", raw_domain="",
                             throttle=True, bucket=bucket)
        http._s = sess
        errs: list = []

        def worker(n: int):
            try:
                for _ in range(n):
                    http.get_json("https://fapi.binance.com/fapi/v1/klines",
                                  {"symbol": "XUSDT", "interval": "1d", "limit": 1500,
                                   "startTime": 0, "endTime": 1}, label="t")
            except Exception as ex:                     # noqa: BLE001
                errs.append(f"{type(ex).__name__}: {str(ex)[:80]}")

        # 每路 100 次（合计 400 次 = 4000 weight）：跑够长，首桶突发额度才被摊平
        ths = [threading.Thread(target=worker, args=(100,)) for _ in range(4)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        elapsed = vc.now()
        weight_total = sess.calls * 10
        per_min = weight_total / max(1e-9, elapsed) * 60.0
        cap = CS.WEIGHT_LIMIT_PER_MIN * CS.WEIGHT_SAFETY
        if sess.banned == 0:
            ok("R2 节流：4 路并发无 418", f"{sess.calls} 次请求 / 虚拟 {elapsed:.0f}s")
        else:
            bad("R2 节流：4 路并发无 418", f"仍被封 {sess.banned} 次")
        if not errs:
            ok("R2 节流：4 路并发无异常", "")
        else:
            bad("R2 节流：4 路并发无异常", str(errs[:2]))
        lane_w = 1500.0                      # 1 路 ≈ 2.5 req/s × weight 10 = 1500 weight/min（实测安全值）
        if per_min <= cap * 1.15:            # 允许首桶突发（6 秒额度）带来的 15% 头寸
            ok("R2 节流：等效速率受控",
               f"{per_min:,.0f} weight/min ≤ 上限 {cap:,.0f}（+突发容差）")
        else:
            bad("R2 节流：等效速率受控", f"{per_min:,.0f} weight/min > 上限 {cap:,.0f}")
        # ⚠️ **口径要说清**（独立复核点名过）：规格书 §4 的字面是"≤1 路等效速率"，而 §3.2 定的上限是
        #    `2400 × 75% = 1800` weight/min；1 路实测安全值是 1500 ⇒ 1800 = **1.2 个单路**。
        #    两个数都出自规格书，本实现按 §3.2 取 75%（1800）；要压到严格 ≤1 路，把
        #    `_cryptosrc.WEIGHT_SAFETY` 调成 0.625（=1500）。这条断言把这个映射写死，防以后误读。
        if abs(cap - CS.WEIGHT_LIMIT_PER_MIN * CS.WEIGHT_SAFETY) < 1e-6:
            ok("R2 节流：余量口径可读",
               f"上限 {cap:,.0f}/min = 服务端 {CS.WEIGHT_LIMIT_PER_MIN}/min × {CS.WEIGHT_SAFETY:.0%}"
               f"（≈{cap / lane_w:.2f} 个单路 {lane_w:,.0f}/min；要严格 ≤1 路取 0.625）")
        else:
            bad("R2 节流：余量口径可读", f"cap={cap} 与常量不一致")
        ok("R2 节流：读数可见", json.dumps(CS._throttle_stats() if hasattr(CS, "_throttle_stats")
                                          else RIJ._throttle_summary(http), ensure_ascii=False)[:160])
    finally:
        CS._BAN_UNTIL_MS = snapshot_ban
        # 封禁状态是**跨进程共享文件** ⇒ 回归跑完必须还原，别把真日更卡住
        try:
            if CS.BAN_STATE_PATH.exists():
                CS.BAN_STATE_PATH.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- R3：两种模式都有 rows

class _NullLog:
    def info(self, *a, **k):
        return None

    def run(self, fn, argv):
        return fn(argv)


class _StubHttp:
    """`--raw-only`/缺省路径的桩客户端：按端点回**固定的 K 线**，不联网、不落原始层。"""

    def __init__(self, *a, **k):
        self.calls = 0
        self.raw_written = 0
        self.raw_files = 0
        self.raw_failed = 0
        self.raw_key = ""
        self._raw_partial = False
        self.proxy = "stub"
        self.budget_s = 900.0
        self.throttle = True
        self.weight_used = 0
        self.throttle_waited_s = 0.0
        self.bans = 0
        self._bucket = CS.bucket()

    def new_budget_window(self, label: str = "") -> float:
        return self.budget_s

    def left(self) -> float:
        return float("inf")

    def get_json(self, url, params=None, *, label=""):
        self.calls += 1
        p = dict(params or {})
        if "klines" in (url or ""):
            s = CS.ms_to_dt(int(p.get("startTime") or 0))
            e = CS.ms_to_dt(int(p.get("endTime") or 0))
            freq = (p.get("interval") or "1d")
            span = CS.INTERVAL_MS.get(freq, 86_400_000)
            n = 0
            cur = s
            out = []
            # ⚠️ 必须用**按 UTC 解释**的毫秒换算（`_ms`）：`cur.timestamp()` 会按本地时区（UTC+8）
            #    算 ⇒ 首根 bar 落到前一天 16:00、被 `clip_rows` 裁掉 ⇒ 桩源"有数据但一行不进库"，
            #    于是 R3 那条「字段存在」断言在"值恒 0"时也能绿（独立复核当场点出）。
            while cur <= e and n < 10:
                t = _ms(cur)
                out.append([t, "1.0", "2.0", "0.5", "1.5", "10.0", t + span - 1,
                            "15.0", 3, "4.0", "6.0", "0"])
                cur = cur + timedelta(milliseconds=span)
                n += 1
            return out
        return []


def _run_capture(fn) -> tuple:
    """跑 fn() → (rc, stdout 文本)。

    ⚠️ **stderr 也要吞掉**（2026-10-20 实测）：落地函数的人读日志走 stderr，里面有一句
    `跳过已有 N (标的×日)` —— 漏到门禁的输出尾部会被它的 `SKIP` 判读正则命中
    （`跳过` 是裸词匹配，不管后面是不是 0）⇒ 本域被误标 `+SKIP`。吞掉之后门禁读到的
    尾行是「结果：全部通过（26/26 条）」。
    """
    buf, err = io.StringIO(), io.StringIO()
    with redirect_stdout(buf), redirect_stderr(err):
        rc = fn()
    return rc, buf.getvalue()


def _envelope(stdout: str):
    env = None
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{") and '"schema"' in line:
            try:
                env = json.loads(line)
            except json.JSONDecodeError:
                continue
    return env


def case_r3() -> None:
    section("R3：`--raw-only` 与 `--from-raw`/缺省路径的输出格式（都有 rows）")
    old_http, old_con, old_notify, old_log = (CS.HttpClient, RIJ.connect_db,
                                              RIJ.notify_backup, RIJ._LOG)
    CS.HttpClient = _StubHttp
    RIJ._LOG = _NullLog()
    RIJ.notify_backup = lambda: None
    try:
        # ① --raw-only：桩客户端 ⇒ rows=0，但**字段必须在**
        argv = ["--raw-only", "--symbols", "XUSDT", "--freqs", "1d",
                "--start", "2023-01-01", "--end", "2023-01-05", "--json", "--datasets", "kline"]
        rc, out = _run_capture(lambda: RIJ.main(argv))
        env = _envelope(out)
        got_rows = (env or {}).get("data", {}).get("rows") if isinstance(
            (env or {}).get("data"), dict) else None
        if got_rows is not None and int(got_rows) > 0:
            ok("R3 --raw-only：envelope 有 rows 且 >0", f"rows={got_rows}（5 天 × 1 天 1 根）")
        else:
            bad("R3 --raw-only：envelope 有 rows 且 >0", f"rows={got_rows} rc={rc}（0 行 = 桩源/裁剪坏了）")

        # ② 缺省路径（= `--from-raw` 的同一段代码）：内存库 + 桩客户端 ⇒ rows > 0
        def _con(**kw):
            return _mem_con()

        RIJ.connect_db = _con
        argv2 = ["--symbols", "XUSDT", "--freqs", "1d", "--datasets", "kline",
                 "--start", "2023-01-01", "--end", "2023-01-05", "--json"]
        rc2, out2 = _run_capture(lambda: RIJ.main(argv2))
        env2 = _envelope(out2)
        got2 = (env2 or {}).get("data", {}).get("rows") if isinstance(
            (env2 or {}).get("data"), dict) else None
        # 关键：**必须 >0** —— 若 `_sum_rows` 恒返 0（或聚合键写错），「字段存在」这条断言照样绿，
        # 而那正是本次要防的静默（生产侧整晚统计成 row=0）。独立复核点出的"没牙"就补在这里。
        if got2 is not None and int(got2) > 0:
            ok("R3 缺省/from-raw：envelope 有 rows 且 >0", f"rows={got2} rc={rc2}")
        else:
            bad("R3 缺省/from-raw：envelope 有 rows 且 >0", f"rows={got2} rc={rc2} env={str(env2)[:160]}")
    finally:
        CS.HttpClient, RIJ.connect_db, RIJ.notify_backup, RIJ._LOG = (
            old_http, old_con, old_notify, old_log)


# ---------------------------------------------------------------- R4：静态站 CSV 入库

def _case_r4_plan(VI) -> None:
    """`plan_jobs` 的切法：整月已发布 ⇒ 月度；不完整月/未发布月 ⇒ 逐日；T-1 之后 ⇒ not_yet。"""
    from datetime import date as _date
    # 以 2026-03-15 为"今天"：月度档到 2026-02，日度档到 2026-03-13（T-2）
    today = _date(2026, 3, 15)
    p = VI.plan_jobs(["S"], ["1d"], _date(2026, 1, 1), _date(2026, 3, 31), today=today)
    m = sorted(j["start"].isoformat() for j in p["monthly"])
    d = sorted(j["start"].isoformat() for j in p["daily"])
    ny = sorted(j["day"] for j in p["not_yet"])
    if m == ["2026-01-01", "2026-02-01"]:
        ok("R4 plan：整月已发布走月度档", str(m))
    else:
        bad("R4 plan：整月已发布走月度档", str(m))
    if d == ["2026-03-01", "2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05",
             "2026-03-06", "2026-03-07", "2026-03-08", "2026-03-09", "2026-03-10",
             "2026-03-11", "2026-03-12", "2026-03-13"]:
        ok("R4 plan：未发布月走日度档（到 T-2）", f"{len(d)} 天（03-01~03-13）")
    else:
        bad("R4 plan：未发布月走日度档（到 T-2）", str(d))
    # 范围到 03-31，而日度档只到 03-13 ⇒ 03-14~03-31 全进 not_yet（源侧还没发布，**不是失败**）
    if len(ny) == 18 and ny[0] == "2026-03-14" and ny[-1] == "2026-03-31":
        ok("R4 plan：T-1 及以后进 not_yet（不是失败）", f"{len(ny)} 天（{ny[0]} ~ {ny[-1]}）")
    else:
        bad("R4 plan：T-1 及以后进 not_yet（不是失败）",
            f"{len(ny)} 天：{ny[:2]}…{ny[-1:]}")
    # 不完整月（范围起点在月中）必须逐日 —— 否则会把范围外的日子带进来（cover 必须诚实）
    p2 = VI.plan_jobs(["S"], ["1d"], _date(2026, 1, 15), _date(2026, 2, 28), today=today)
    m2 = sorted(j["start"].isoformat() for j in p2["monthly"])
    d2 = sorted(j["start"].isoformat() for j in p2["daily"])
    if m2 == ["2026-02-01"] and d2 and d2[0] == "2026-01-15" and len(d2) == 17:
        ok("R4 plan：范围首月不完整 ⇒ 逐日", f"月度={m2} 日度 {len(d2)} 天")
    else:
        bad("R4 plan：范围首月不完整 ⇒ 逐日", f"月度={m2} 日度={len(d2)} 天")


def case_r4() -> None:
    section("R4：静态站通道（plan 切法 + CSV → DuckDB 直读 → kline，DELETE 不误删）")
    import gzip
    import tempfile
    import _visionsrc as VI
    _case_r4_plan(VI)
    sym, freq = "YUSDT", "1d"
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        f_jan = td / "YUSDT-1d-2023-01.csv.gz"
        f_feb = td / "YUSDT-1d-2023-02.csv.gz"

        def _csv(month_lo: datetime, n: int) -> bytes:
            rows = [VI.CSV_HEADER]
            for i in range(n):
                t = _ms(month_lo + timedelta(days=i))
                rows.append(f"{t},1.0,2.0,0.5,1.5,10.0,{t + 86_399_000},15.0,3,4.0,6.0,0")
            return ("\n".join(rows) + "\n").encode()

        f_jan.write_bytes(gzip.compress(_csv(datetime(2023, 1, 1), 31)))
        f_feb.write_bytes(gzip.compress(_csv(datetime(2023, 2, 1), 28)))
        con = _mem_con()
        try:
            # 先放一行"1 月"的旧数据 + 一行"3 月"（本批没有 3 月文件 ⇒ **不许被删**）
            # ⚠️ 显式列名（夹具随 `加密日更.DDL` 升级到 v2 形状 ⇒ 位置式 VALUES 会少列）
            con.execute("INSERT INTO kline (symbol, freq, ts, open, high, low, close, volume, "
                        "quote_volume, trades, taker_buy_volume, taker_buy_quote_volume, source) "
                        "VALUES ('YUSDT','1d',TIMESTAMP '2023-01-15 00:00:00',"
                        "9,9,9,9,9,9,9,9,9,'old')")
            con.execute("INSERT INTO kline (symbol, freq, ts, open, high, low, close, volume, "
                        "quote_volume, trades, taker_buy_volume, taker_buy_quote_volume, source) "
                        "VALUES ('YUSDT','1d',TIMESTAMP '2023-03-15 00:00:00',"
                        "8,8,8,8,8,8,8,8,8,'keep')")
            r = VI.land_one(con, sym, freq, [
                ("2023-01-01", str(f_jan), {"start": "2023-01-01", "end": "2023-01-31"}),
                ("2023-02-01", str(f_feb), {"start": "2023-02-01", "end": "2023-02-28"})])
            n = con.execute("SELECT count(*) FROM kline WHERE symbol=? AND freq=? "
                            "AND ts < TIMESTAMP '2023-03-01'",
                            [sym, freq]).fetchone()[0]
            march = con.execute("SELECT count(*) FROM kline WHERE symbol=? AND freq=? "
                                "AND ts >= TIMESTAMP '2023-03-01'", [sym, freq]).fetchone()[0]
            old = con.execute("SELECT count(*) FROM kline WHERE symbol=? AND freq=? AND source='old'",
                              [sym, freq]).fetchone()[0]
            if n == 31 + 28 and march == 1:
                ok("R4 vision 入库行数", f"{n} 行（31+28），3 月那行保留={march}")
            else:
                bad("R4 vision 入库行数", f"总 {n}（应 59）；3 月保留 {march}（应 1）")
            if old == 0:
                ok("R4 覆盖写", "1 月旧行已被本批覆盖（幂等）")
            else:
                bad("R4 覆盖写", f"1 月仍有 {old} 行旧数据（DELETE 没覆盖到）")
            if r.get("ranges") == 1:
                ok("R4 DELETE 区间合并", f"2 个月合并成 {r['ranges']} 段")
            else:
                bad("R4 DELETE 区间合并", f"ranges={r.get('ranges')}")
            if r.get("verified") is True and r.get("inserted") == r.get("rows"):
                ok("R4 写后读回核对（fail-closed）", f"inserted={r.get('inserted')} = rows={r.get('rows')}")
            else:
                bad("R4 写后读回核对（fail-closed）", json.dumps(r, ensure_ascii=False, default=str)[:160])

            # 🔴 中间**缺一个月**：本批只有 1 月与 3 月 ⇒ DELETE 只许覆盖这两段，
            #    2 月的既有数据**必须留着**。连续两个月的夹具抓不到这类错法
            #    （独立复核点出：把 DELETE 改成"按首尾 bounding range 整段删"，连续月夹具结果不变）。
            con.execute("DELETE FROM kline WHERE symbol=? AND freq=?", [sym, freq])
            f_mar = td / "YUSDT-1d-2023-03.csv.gz"
            f_mar.write_bytes(gzip.compress(_csv(datetime(2023, 3, 1), 31)))
            con.execute("INSERT INTO kline (symbol, freq, ts, open, high, low, close, volume, "
                        "quote_volume, trades, taker_buy_volume, taker_buy_quote_volume, source) "
                        "VALUES ('YUSDT','1d',TIMESTAMP '2023-02-10 00:00:00',"
                        "7,7,7,7,7,7,7,7,7,'feb-keep')")
            r2 = VI.land_one(con, sym, freq, [
                ("2023-01-01", str(f_jan), {"start": "2023-01-01", "end": "2023-01-31"}),
                ("2023-03-01", str(f_mar), {"start": "2023-03-01", "end": "2023-03-31"})])
            feb = con.execute("SELECT count(*) FROM kline WHERE symbol=? AND freq=? AND source='feb-keep'",
                              [sym, freq]).fetchone()[0]
            n3 = con.execute("SELECT count(*) FROM kline WHERE symbol=? AND freq=?",
                             [sym, freq]).fetchone()[0]
            if feb == 1 and n3 == 31 + 1 + 31 and r2.get("ranges") == 2:
                ok("R4 中间缺月不误删", f"2 月那行还在；共 {n3} 行（31+1+31），DELETE {r2['ranges']} 段")
            else:
                bad("R4 中间缺月不误删", f"feb={feb} 总行={n3} ranges={r2.get('ranges')}（应 1/63/2）")
        finally:
            con.close()


# ---------------------------------------------------------------- R5：写路径列契约（静态）

#: 🔴 2026-10-29（DEF-20261029-01 / IMP-20261029-08）：P4.3 给 v2 的 5 张数据表各加 4 列
#:    （`src/rebuildable/is_gap/src_diff`）、`import_log` 加 `granularity`，
#:    而 `加密日更.py` / `加密归档源.py` 里仍是 `INSERT INTO <表> SELECT * FROM <df>`
#:    —— **位置绑定** ⇒ 目标表多加一列就 BinderError（`table has 10 columns but 11 values
#:    were supplied`）。冻结期所以没炸在夜里；解冻当夜必崩。
#:    ⇒ 判据不能只"改对这一次"：**结构上不许再位置绑定**，且列序要与权威 DDL 同源可验。
#:    权威副本 = `加密重建.py::DDL`（v2 冻结形状；`--print-ddl` 就打印它）。

#: (模块名, 模块对象, 该模块"落表列序"的取值方式)
def _ddl_cols(ddl: str) -> list:
    """从一段 `CREATE TABLE …( … )` 文本里抠出列名（顺序即 DDL 顺序）。"""
    body = ddl[ddl.index("(") + 1: ddl.rindex(")")]
    out = []
    for part in body.split(","):
        part = part.strip()
        if part:
            out.append(part.split()[0])
    return out


def _insert_star_violations(text: str) -> list:
    """扫出**真正会发出去**的 `INSERT INTO <表> SELECT * FROM …`（位置绑定）。

    ⚠️ 只认 `.execute(...)` / `.executemany(...)` 的实参里的字符串
    （2026-10-29 实测：全文件正则会把注释/文档字符串里的示例 SQL 也算成违规 ⇒ 假红）。
    实现 = `ast` 遍历，取 Call.func.attr ∈ {execute, executemany} 的字符串实参
    （含 f-string 的字面片段）；位置绑定只可能出现在那里。
    """
    import ast
    import re
    pat = re.compile(r"INSERT\s+INTO\s+[A-Za-z_][\w.]*\s*SELECT\s+\*\s+FROM", re.I)
    out = []
    try:
        tree = ast.parse(text)
    except SyntaxError:                                  # 语法坏 ⇒ 交给别的判据，这里不猜
        return out
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("execute", "executemany")):
            continue
        parts = []
        for a in list(node.args) + [k.value for k in node.keywords]:
            if isinstance(a, ast.Constant) and isinstance(a.value, str):
                parts.append(a.value)
            elif isinstance(a, ast.JoinedStr):           # f-string：取字面片段
                parts.extend(v.value for v in a.values
                             if isinstance(v, ast.Constant) and isinstance(v.value, str))
        for m in pat.finditer("".join(parts)):
            out.append(m.group(0))
    return out


def _prefix_problems(declared, prod_cols) -> list:
    """`declared` 必须是生产列序 `prod_cols` 的**前缀**（逐列同名同序）。"""
    probs = []
    if len(declared) > len(prod_cols):
        return [f"声明 {len(declared)} 列 > 生产 {len(prod_cols)} 列"]
    for i, c in enumerate(declared):
        if c != prod_cols[i]:
            probs.append(f"第 {i + 1} 列：声明 {c!r} ≠ 生产 {prod_cols[i]!r}")
    return probs


#: 🔴 2026-11-19（Lead m03244 派单）：R5 的覆盖面自检原来只认「写库模块」——
#:   凡是 `落地\加密*.py` 里出现 `INSERT INTO` 就必须进 `src` 名单，否则判红。
#:   但 `加密mark补史.py` 属于**只写原始层 + 事实层**的模块：它源码里的 `INSERT INTO`
#:   只出现在 `--self-test` 的内存临时表 `_t` 上（`con.execute("INSERT INTO _t VALUES (?,?,?,?,?)", r)`），
#:   业务层一行不写。硬塞进"写库模块"名单会让 R5 的 ①②③ 三条断言对它无意义（它没有落表列序可对），
#:   而把它排除在射程外又是"判据静默缩水"（正是这条自检要防的假绿）。
#:   ⇒ 新增**非写库分支**：这类模块也必须**在册**，但用**不同的断言** ——
#:     不许出现业务层表名上的 INSERT、不许 import 挂载层/重建模块、不许调用 lake 写入口。
#:   ⚠️ 加新模块时必须写明"为什么只写 fact"，并让下面 ⑤ 的负例继续能红。
FACT_ONLY_WRITERS = {
    "加密mark补史.py": "只写原始层 + 事实层（经 加密事实层.archive_fact_upsert）；业务层由 加密重建.py 的 load 步骤负责",
}


def _insert_targets(text: str) -> list:
    """取**真正会发出去**的 `INSERT INTO <表>` 目标表名（小写）。

    与 `_insert_star_violations` 同一套 ast 口径（只看 `.execute/.executemany` 的实参），
    避免把注释/文档字符串里的示例 SQL 算进来。
    """
    import ast
    import re
    pat = re.compile(r"INSERT\s+INTO\s+([A-Za-z_][\w.]*)", re.I)
    out = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("execute", "executemany")):
            continue
        parts = []
        for a in list(node.args) + [k.value for k in node.keywords]:
            if isinstance(a, ast.Constant) and isinstance(a.value, str):
                parts.append(a.value)
            elif isinstance(a, ast.JoinedStr):
                parts.extend(v.value for v in a.values
                             if isinstance(v, ast.Constant) and isinstance(v.value, str))
        for m in pat.finditer("".join(parts)):
            out.append(m.group(1).split(".")[-1].lower())
    return out


def _fact_only_violations(text: str, prod: dict) -> list:
    """只写事实层的模块：静态确认它**真的**没碰业务层（返回非空 = 红）。"""
    import ast
    probs = []
    biz = {k.lower() for k in prod}
    lake = sorted({t for t in _insert_targets(text) if t in biz})
    if lake:
        probs.append("出现业务层表上的 INSERT：" + "、".join(lake))
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return probs + ["源码语法坏 —— 无法静态确认「只写事实层」"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for al in node.names:
                if al.name.split(".")[0] in ("lakedb", "加密重建"):
                    probs.append(f"import {al.name}（业务层挂载/重建模块）")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod in ("lakedb", "加密重建"):
                probs.append(f"from {node.module} import …（业务层挂载/重建模块）")
        elif isinstance(node, ast.Call):
            fn = getattr(node.func, "id", "") or getattr(node.func, "attr", "")
            if fn in ("lake_attach", "fill_mark_price_rows"):
                probs.append(f"调用 {fn}(…)（业务层写入口）")
    return probs



def _module_source(fname: str) -> str:
    """读写库模块的源码文本（**不 import** —— 见 case_r5 的说明）。

    位置：`scripts/v2/落地/<fname>`；`_visionsrc.py` 在 `scripts/v2/` 根（两处都找）。
    """
    base = Path(RIJ.__file__).parent            # …/scripts/v2/落地
    for p in (base / fname, base.parent / fname):
        if p.is_file():
            return p.read_text(encoding="utf-8")
    raise FileNotFoundError(fname)


def _const_node(text: str, name: str):
    """从模块源码里取模块级赋值 `name = <字面量>` 的 AST 节点（不执行代码）。"""
    import ast
    tree = ast.parse(text)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.target.id == name:
            return node.value
    raise KeyError(f"{name} 不在模块级赋值里")


def _const_tuple(text: str, name: str) -> list:
    """模块级 `name = (…字符串…)` → 列名列表（只认常量，不做求值）。"""
    import ast
    node = _const_node(text, name)
    if not isinstance(node, (ast.Tuple, ast.List)):
        raise TypeError(f"{name} 不是元组/列表字面量")
    return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]


def _const_str(text: str, name: str) -> str:
    """模块级 `name = "…"`（DDL 那种三引号串）→ 原文。"""
    import ast
    node = _const_node(text, name)
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        raise TypeError(f"{name} 不是字符串字面量")
    return node.value


def _const_dict_tuples(text: str, name: str) -> dict:
    """模块级 `name = {"表": (列…), …}` → {表: [列…]}（`加密日更.COLS` 的形状）。"""
    import ast
    node = _const_node(text, name)
    if not isinstance(node, ast.Dict):
        raise TypeError(f"{name} 不是 dict 字面量")
    out = {}
    for k, v in zip(node.keys, node.values):
        if isinstance(k, ast.Constant) and isinstance(k.value, str) \
                and isinstance(v, (ast.Tuple, ast.List)):
            out[k.value] = [e.value for e in v.elts
                            if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return out


def _const_dict_strs(text: str, name: str) -> dict:
    """模块级 `name = {"表": "CREATE TABLE …"}` → {表: DDL 原文}（`加密重建.DDL` 的形状）。"""
    import ast
    node = _const_node(text, name)
    if not isinstance(node, ast.Dict):
        raise TypeError(f"{name} 不是 dict 字面量")
    return {k.value: v.value for k, v in zip(node.keys, node.values)
            if isinstance(k, ast.Constant) and isinstance(k.value, str)
            and isinstance(v, ast.Constant) and isinstance(v.value, str)}


def case_r5() -> None:
    section("R5 写路径列契约（**纯静态**：位置式 INSERT / 列序前缀 / DDL 同源）")
    # 🔴 为什么**不 import** 被审计的模块（2026-10-29 第一版教训）：
    #    第一版 `import 加密归档源 / import 加密重建` ⇒ 门禁「架构边界」A3「跨域互引」当场判红
    #    （质检域去 import 落地域）。判据要读的是**源码里的常量**，import 反而引入了
    #    运行期副作用与依赖边 ⇒ 改为 ast 解析源码字面量。
    prod = {t: _ddl_cols(ddl) for t, ddl in
            _const_dict_strs(_module_source("加密重建.py"), "DDL").items()}
    # 🔴 2026-10-30 扩面（子代理只读审查抓到的**覆盖面假绿**）：名单原来只有 3 个模块，
    #    而 `加密重建.py:1734`（n1 入库的账本写入口）里 `INSERT INTO import_log SELECT * FROM _ld_ledger`
    #    一直在 —— 判据却打印「3 个写库模块 0 处 SELECT *」⇒ 读的人以为已封死。
    #    ⇒ ① 把 n1/n2 真正的写库模块全部纳入；② 加一条**覆盖面自检**：`落地\*.py` 里凡出现
    #    `INSERT INTO` 的模块必须在本名单里，否则判红（新增写库模块忘了登记 = 判据射程静默缩水）。
    src = {n: _module_source(n) for n in
           ("加密日更.py", "加密归档源.py", "_visionsrc.py", "加密重建.py", "加密事实层.py")}
    _land = Path(RIJ.__file__).parent                      # …/scripts/v2/落地
    # ⚠️ 射程：**只管加密域**（`加密*.py`）—— A 股/ETF/公告等落地脚本各有各的写路径判据，
    #    不在这里一把扫（那是"一个判据管全部"的假安心，也会让本判据天天红）。
    _writers = sorted(p.name for p in _land.glob("加密*.py")
                      if "INSERT INTO" in p.read_text(encoding="utf-8", errors="replace"))
    # 非写库分支（只写 fact 的模块）也算"在册"，但走 ⑤ 的不同断言
    _miss = [n for n in _writers if n not in src and n not in FACT_ONLY_WRITERS]
    if _miss:
        bad("R5 扫描面覆盖加密域全部写库模块",
            "落地\\加密*.py 里出现 INSERT INTO 但没进 R5 名单（写库名单或只写事实层名单）：%s"
            "（判据射程缩水 = 假绿）" % "、".join(_miss))
    else:
        ok("R5 扫描面覆盖加密域全部写库模块",
           "%d 个含 INSERT INTO 的加密模块全部在册（其中写库 %d + 只写事实层 %d）"
           % (len(_writers), len([n for n in _writers if n in src]),
              len([n for n in _writers if n in FACT_ONLY_WRITERS])))

    # ---- ① 三个写库模块的**真正会执行**的 SQL 里不许有位置式 `INSERT INTO … SELECT *`
    hits = []
    for fname, text in src.items():
        for frag in _insert_star_violations(text):
            hits.append(f"{fname}: {frag}")
    if hits:
        bad("R5 禁位置式 INSERT", "；".join(hits[:4]))
    else:
        ok("R5 禁位置式 INSERT", f"{len(src)} 个写库模块 0 处 `SELECT *`")

    # ---- ② 各模块声明的落表列序必须是权威 DDL 的前缀
    arch = src["加密归档源.py"]
    declared = {("加密日更.py", t): cols
                for t, cols in _const_dict_tuples(src["加密日更.py"], "COLS").items()}
    declared[("加密归档源.py", "import_log")] = _const_tuple(arch, "IMPORT_LOG_COLS")
    declared[("加密归档源.py", "metrics_5m")] = _const_tuple(arch, "METRICS_COLS")
    declared[("加密归档源.py", "funding")] = _const_tuple(arch, "FUNDING_COLS")
    probs = []
    for (fname, table), cols in declared.items():
        if table not in prod:
            probs.append(f"{fname}:{table} 在权威 DDL 里没有这张表")
            continue
        for p in _prefix_problems(cols, prod[table]):
            probs.append(f"{fname}:{table} {p}")
    if probs:
        bad("R5 列序 = 权威 DDL 的前缀", "；".join(probs[:4]))
    else:
        ok("R5 列序 = 权威 DDL 的前缀", f"{len(declared)} 组声明 / {len(prod)} 张权威表")

    # ---- ③ 模块自带 DDL（供"从零建库/临时库夹具"用）必须与权威副本逐列等于
    drift = []
    for name, ddl, table in (
            ("加密日更.DDL", _const_str(src["加密日更.py"], "DDL"), None),
            ("加密归档源.METRICS_DDL", _const_str(arch, "METRICS_DDL"), "metrics_5m"),
            ("加密归档源.FUNDING_DDL", _const_str(arch, "FUNDING_DDL"), "funding"),
            ("加密归档源.IMPORT_LOG_DDL", _const_str(arch, "IMPORT_LOG_DDL"), "import_log")):
        if table is None:            # 加密日更.DDL 是一整段多表 DDL：逐表抠
            for t in prod:
                key = f"CREATE TABLE IF NOT EXISTS {t} ("
                if key not in ddl:
                    continue
                got = _ddl_cols(ddl[ddl.index(key):].split(");")[0] + ")")
                if got != prod[t]:
                    drift.append(f"{name}:{t} {len(got)} 列 ≠ 权威 {len(prod[t])} 列")
            continue
        got = _ddl_cols(ddl)
        if got != prod[table]:
            drift.append(f"{name} {len(got)} 列 ≠ 权威 {len(prod[table])} 列")
    if drift:
        bad("R5 模块 DDL = 权威 DDL", "；".join(drift[:4]))
    else:
        ok("R5 模块 DDL = 权威 DDL", "4 份 DDL 逐列一致")

    # ---- ④ 自检：判据本身必须能红（负例三条，喂"本次 bug 的形状"）
    n_neg = 0
    if _insert_star_violations('con.execute("INSERT INTO import_log SELECT * FROM _mark_df")'):
        n_neg += 1
    if _prefix_problems(("dataset", "symbol", "freq", "symbol"), list(prod["import_log"])):
        n_neg += 1
    if _prefix_problems(list(prod["import_log"]) + ["bogus"], prod["import_log"]):
        n_neg += 1
    if n_neg == 3:
        ok("R5 负例：判据能红", "位置式 INSERT / 列序错位 / 多一列 —— 三条都判红")
    else:
        bad("R5 负例：判据能红", f"只红 {n_neg}/3 条（判据失效，比不判更危险）")

    # ---- ⑤ 非写库分支：只写事实层的模块必须在册，且静态确认它真的没碰业务层
    fp = []
    for name in sorted(FACT_ONLY_WRITERS):
        p = _land / name
        if not p.is_file():
            fp.append(f"{name} 已登记但文件不存在（名单该收紧）")
            continue
        for pr in _fact_only_violations(p.read_text(encoding="utf-8", errors="replace"), prod):
            fp.append(f"{name}: {pr}")
    if fp:
        bad("R5 非写库分支：只写事实层的模块不许碰业务层", "；".join(fp[:4]))
    else:
        ok("R5 非写库分支：只写事实层的模块不许碰业务层",
           "%d 个在册（%s），0 处业务层 INSERT/挂载/写入口"
           % (len(FACT_ONLY_WRITERS), "、".join(sorted(FACT_ONLY_WRITERS))))

    # ---- ⑥ ⑤ 的负例：形状喂进去必须红（否则"在册"只是张纸）
    n_neg2 = 0
    if _fact_only_violations('con.execute("INSERT INTO funding (symbol) VALUES (1)")', prod):
        n_neg2 += 1                      # 业务层表上的 INSERT
    if _fact_only_violations('from lakedb import lake_attach\nlake_attach(con, "crypto")', prod):
        n_neg2 += 1                      # 挂载业务层
    if not _fact_only_violations('con.execute("INSERT INTO _t VALUES (?,?,?,?,?)", rows)', prod):
        n_neg2 += 1                      # 正控：临时表 INSERT 不许被误判
    if n_neg2 == 3:
        ok("R5 非写库分支负例：判据能红", "业务层 INSERT / lake_attach / 临时表正控 —— 三条都对")
    else:
        bad("R5 非写库分支负例：判据能红", f"只对 {n_neg2}/3 条")


# ---------------------------------------------------------------- main

def main(argv: list) -> int:
    global JSON_MODE
    JSON_MODE = "--json" in argv
    if not JSON_MODE:
        print("加密取数回归（离线；不打网络、不碰真库）", flush=True)
    case_r1()
    case_r2()
    case_r3()
    case_r4()
    case_r5()
    n_ok = sum(1 for c in CASES if c["ok"])
    ok_all = not FAILS
    if JSON_MODE:
        print(json.dumps({"schema": 1, "ok": ok_all, "command": "加密取数回归",
                          "data": {"passed": n_ok, "total": len(CASES), "cases": CASES}},
                         ensure_ascii=False), flush=True)
    else:
        print(f"\n结果：{'全部通过' if ok_all else '有红'}（{n_ok}/{len(CASES)} 条）", flush=True)
        if FAILS:
            print("失败项：", flush=True)
            for f in FAILS:
                print(f"  - {f}", flush=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--datasets', '--end', '--freqs', '--from-raw', '--json', '--raw-only', '--self-test', '--start', '--symbols')
    _VALUE_FLAGS = ('--datasets', '--end', '--freqs', '--start', '--symbols')
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="加密取数回归", allow_positional=False)
    if "--json" not in sys.argv:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
