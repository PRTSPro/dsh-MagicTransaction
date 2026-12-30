# -*- coding: utf-8 -*-
"""
T3b · 落地_复权因子xdxr(免费源自算)
====================================
代理到期后的复权因子链路:通达信 xdxr 除权除息事件(实测协议完好,bars 失效不影响)
→ 标准公式自算日因子 → D:/A-data/fact/adj_factor/<年>.parquet 追加。

公式:除权参考价 = (前收 − 每股分红 + 配股价×配股率) / (1 + 送转率 + 配股率)
     当日因子 = 前日因子 × 前收 / 除权参考价(仅在除权日跳变,其余日不变)
字段口径:fenhong/songzhuangu/peigu/peigujia 均为每 10 股;xdxr float32 精度 1e-4 量级。

用法:
    python 复权因子xdxr.py --校准              # 公式验证:基线历史跳变 vs 公式预测(抽样)
    python 复权因子xdxr.py                     # 延续:基线末日之后的新交易日因子(幂等)
    python 复权因子xdxr.py --落地事件          # 事件明细表专项重取(回补/审计用)
    python 复权因子xdxr.py --self-test         # 离线自检(取数失败语义/事件口径/并集写入)

## 🔴 2026-10-18 包 A：为什么「取数失败」必须与「确实无事件」分开

实测（A-01，critical）：`fact/xdxr` 缺 10-14/15/16 共 **66 起**除权除息事件
（跳变 6/14/46，事件 14/7/0），而**源侧 66/66 全部有**（探针逐只直连复核，0 异常）
—— 不是源没有，是我们没写进去。三点机制，缺一不可：

1. **原实现的合并**：`except Exception: evs = []` 把「取数失败」与「源侧确实无事件」
   合并成同一个值（空列表）⇒ 失败**无计数、无点名、无台账**，rc 照样 0；
2. **旧+新 concat 掩盖**：`drop_duplicates` 的并集语义让"少写的那天"看不出来
   （那天本来就没有行，并集不会产生空洞）；
3. **两半互相矛盾**：`adj_factor` 走另一条路（当时取数成功 ⇒ 因子照常跳变）
   ⇒ **同一脚本的两半对同一天给出不同答案**，而唯一对比两者的判据
   （`质检\落地前门禁.py::fake_jumps`）只查 >5% 阶跃，对这 66 起 **命中 0/66**（实测）。

还有一条**同族但方向相反**的缺口（本次一并查清）：`--落地事件` **不在日更管线里**
（`日更机械.py` ③ 步只跑默认的因子延续模式）⇒ 事件表只在人手工跑时才前进，
而源侧 ex_date 是**公告驱动、渐进登记**的（2026-10-18 抽样实测：下一交易日已登记 6 起、
再往后 3/1/2 起）⇒ 一次手工重取只覆盖"当时已公告"的那部分，之后不会自动补齐。
故本版把**事件明细表并入 `mode_extend` 的日常路径**：因子与事件在同一次取数里成对更新
（不再需要单独的日更步骤，两半也不会再各说各话）。

判据侧（同批交付）：`落地前门禁.py --xdxr-reconcile` 改成**因子跳变 × 事件表逐日对账**，
阈值 5% → **0.05%**（噪声底实测：0.05% 与 1e-5 同为 72 起 ⇒ 再降不再增），窗口内零容忍、rc 可红。

## 🔴 2026-12-29：源侧会改口 + 重整转增的专用参考价

`000610.SZ` 2026-12-28（法院裁定重整，资本公积转增 10转14.6，转增股票全部给重整投资人/债权人、
不向原出资人分配）：
- 12-24/25 的通达信快照里有 `category=1`（除权除息，songzhuangu=14.6）；**除权日 12-28 17:27 的
  响应里该记录消失**，只剩 `category=9`（转配股上市）与 `15`（tdxpy 未映射）⇒ 当轮 ev_new 少这一条，
  因子不跳，而事件表是**并集**仍留在册 ⇒ `--xdxr-reconcile` 反向红（`因子×1.0（有事件却不跳变）`）。
  ⇒ `mode_extend` 现在用 `union_events_for_days()` 把**事件并集表**里 work_days 内当轮没返回的事件补齐。
- 这类事件的除权参考价按**交易所专用公式**（公告 2026-97 号 / 华泰联合专项意见）：官方 = **5.20 元**，
  常规送转公式算成 6.51/2.46 = 2.65（错）⇒ 因子会跳到 7.41（错）。
  ⇒ 官方公布过参考价的事件登记 `_state\\xdxr\\特殊除权参考价.json`（带公告出处），
  因子跳变比 = 前收 / 官方参考价（`load_ex_ref_overrides()`；坏表 fail-closed，不静默退回常规公式）。
  本次 000610.SZ@20261228：3.017 × 6.51/5.20 = **3.7770519…**（后复权 12-28 = 21.604737，较前收 +10.0%，
  与 12-28 一字涨停 5.72 / 参考价 5.20 = +10% 一致）。
  ⚠️ 会计层（`ca.rs`）仍按事件表 send_per_share=1.46 当送转消费 —— 本条本次只修**因子**，
  回测会计层对这个特殊事件的送转处理未改（见交付报告"未验证"）。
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

import os, sys, time, argparse, socket, json
from datetime import datetime
from pathlib import Path
import pandas as pd

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach, notify_backup            # noqa: E402
from 交易日历 import load_calendar_or_exit               # noqa: E402

ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
sys.path.insert(0, str(Path(__file__).resolve().parent))   # 同目录（`_写后核对`）
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
from _写后核对 import WriteVerifyError, parquet_replace_verified        # noqa: E402
try:                                                     # 原始层（P0-2，2026-10-18）
    from 原始层 import write as _RAW_WRITE, DOMAINS as _RAW_DOMAINS
    _RAW_OK = "xdxr" in _RAW_DOMAINS
except Exception:                                        # noqa: BLE001
    _RAW_WRITE, _RAW_OK = None, False
AF_DIR = FACT_ROOT / "adj_factor"
FACT_DIR = FACT_ROOT / "1min"        # v2 事实层（v1 退役后的前收来源）
META_DIR = ROOT / "元数据"
SERVERS = [("119.97.185.59", 7709), ("124.70.133.119", 7709), ("123.60.73.44", 7709)]

# ── 取数台账（2026-10-18 包 A）───────────────────────────────────────────────
#: 逐轮取数的**落地证据**：取了多少只 / 成功 / 空 / 失败点名 / 事件表覆盖到哪天 / rc。
#: 为什么必须有：A-01 事后最尴尬的一点是「**上一轮 `--落地事件` 是什么时候跑的、
#: 覆盖到哪天**」零留痕 —— 只能靠 `fact/xdxr/*.parquet` 的 mtime 猜，而 mtime 会被
#: 任何一次重写（哪怕只重取 3 只）刷新，于是把 09:09 的一次 `--限 3` 验证误读成"刚全量跑过"。
#: 台账把"这轮到底做了什么"变成可查事实（判据 `--xdxr-reconcile` 也会读它）。
STATE_DIR = ROOT / "_state" / "xdxr"
LEDGER_PATH = STATE_DIR / "取数台账.json"
LEDGER_KEEP_RUNS = 30       # 只留最近 N 轮（台账不许无界膨胀）
LEDGER_KEEP_NAMES = 200     # 每轮失败点名上限（只截断点名长度，不截断计数）

# ── 特殊除权参考价（2026-12-29 加）───────────────────────────────────────────
# 常规除权公式对「重整资本公积转增」这类交易所按**专用公式**调整开盘参考价的情形算不对。
# 实例 000610.SZ 2026-12-28：重整计划 10转14.6，转增股票全部用于引入重整投资人和清偿债务
# （不向原出资人分配）⇒ 官方开盘参考价 5.20 元（公司公告 2026-97 号、华泰联合专项意见
# 2026-12-28）。常规公式得 6.51/2.46 = 2.65 ⇒ 因子会跳到 7.41（错）。正确跳变比 = 前收/官方参考价。
# 官方公布过除权（息）参考价的事件登记于此（**人工登记、须带出处**；查不到就不登记，别猜）。
EX_REF_OVERRIDE_PATH = STATE_DIR / "特殊除权参考价.json"


def load_ex_ref_overrides(path=None) -> dict:
    """{(ts_code, ex_date): ex_ref_price} = 官方公布的除权（息）参考价。

    文件缺失 ⇒ {}；文件存在但坏 ⇒ 抛 ValueError（fail-closed：坏掉的覆盖表若静默退回
    常规公式，就是**悄悄算错**——宁可不跑）。
    """
    p = Path(path) if path else EX_REF_OVERRIDE_PATH
    if not p.exists():
        return {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"特殊除权参考价登记表读不了：{p} —— {e}") from e
    out = {}
    for it in doc.get("items") or []:
        code, ed, px = it.get("ts_code"), it.get("ex_date"), it.get("ex_ref_price")
        if not code or not ed or not px or float(px) <= 0:
            raise ValueError(f"特殊除权参考价条目缺字段/非正：{it}")
        out[(str(code), str(ed))] = float(px)
    return out


def union_events_for_days(work_days, *, xdxr_dir=None) -> dict:
    """从事件表并集（fact/xdxr）取 work_days 内的事件：{ts_code: {ex_date: ev-dict}}。

    为什么必须（2026-12-29，000610.SZ@20261228）：源侧会在**除权日当天**撤回已公告的
    除权除息记录（12-24/25 快照有 cat=1 songzhuangu=14.6；12-28 17:27 的响应只剩 cat=9/15）
    ⇒ 只信当轮取数，因子会出现「事件在、却不跳」。事件表是**并集语义**（只多不错，见
    `_write_events`），故并集可作当轮事件的补漏来源。
    """
    d = Path(xdxr_dir) if xdxr_dir else XDXR_DIR
    out: dict = {}
    if not work_days:
        return out
    wd = set(work_days)
    for y in sorted({w[:4] for w in work_days}):
        f = d / f"{y}.parquet"
        if not f.exists():
            continue
        try:
            # H13 有界读：ex_date 谓词下推给 DuckDB，只取 work_days 的行（不整表进 pandas）
            df = _con().execute(
                "SELECT * FROM read_parquet(?) WHERE ex_date IN (SELECT unnest(?))",
                [f.as_posix(), sorted(wd)]).df()
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"事件并集表读不了：{f} —— {e}") from e
        for r in df.itertuples(index=False):
            out.setdefault(r.ts_code, {})[str(r.ex_date)] = {
                "category": int(r.category),
                "fenhong": float(r.div_per_share) * 10.0,
                "songzhuangu": float(r.send_per_share) * 10.0,
                "peigu": float(r.pei_per_share) * 10.0,
                "peigujia": float(r.pei_price),
            }
    return out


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


class XdxrFetchError(RuntimeError):
    """**单只标的**取数失败 —— 与「源侧确实没有事件」严格分开的一等公民。

    为什么必须类型化（2026-10-18 包 A；照 `scripts\\v2\\_cryptosrc.py::CryptoBudgetError`
    的先例）：原实现 `except Exception: evs = []` 让"失败"与"无事件"落到同一个值上，
    于是失败**无计数、无点名、无台账、rc 照样 0**（实测 66 起事件就是这么丢的）。
    类型化之后，调用侧不可能再"顺手把异常当空集"——要吞也得先写 `except XdxrFetchError`，
    那一步必须显式写计数与点名。
    """

    def __init__(self, ts_code: str, attempts: int, cause: BaseException | None):
        self.ts_code, self.attempts, self.cause = ts_code, attempts, cause
        super().__init__(f"{ts_code}: 取数 {attempts} 次均失败"
                         f"（{type(cause).__name__}: {str(cause)[:120]}）")


class XdxrSourceDownError(RuntimeError):
    """**连续多只**标的取数全部失败 ⇒ 判定源/连接已死，整轮中止（fail-closed）。

    为什么要有熔断：单只失败可以点名重取，但"源挂了"时继续跑完 5563 只
    = 5563 × 3 次无效调用（几分钟到十几分钟），而且**结果是一张常量携带的错因子表**
    （每一只都不会跳变）—— 那正是 A-01 的形态。宁可整轮不写、下轮重跑（幂等）。
    """


#: 取数重试与熔断参数（单只 3 次 + 退避；连续这么多只全失败 ⇒ 判定源已死）
FETCH_ATTEMPTS = 3
FETCH_BACKOFF = (0.3, 1.0)
MAX_CONSECUTIVE_FAIL = 25


def _take_xdxr(api, ts_code: str, *, attempts: int = FETCH_ATTEMPTS):
    """在 `_EV_CUR` 作用域内取一只票的 xdxr（**三个模式共用的唯一取数出口**）。

    失败**重试 `attempts` 次**（瞬断自愈），全部失败才抛 `XdxrFetchError`；
    连续 `MAX_CONSECUTIVE_FAIL` 只全失败 ⇒ 抛 `XdxrSourceDownError`（调用侧不得吞）。
    返回：事件 list（**可能为空 = 源侧确实没有事件**，与失败是两个不同结果）。
    """
    last: BaseException | None = None
    for i in range(attempts):
        try:
            _EV_CUR["v"] = ts_code
            evs = api.get_xdxr_info(market_of(ts_code), ts_code.split(".")[0]) or []
            _FETCH["consecutive_fail"] = 0        # 成功即清零（熔断只看**连续**失败）
            return evs
        except Exception as e:                           # noqa: BLE001 —— 一律转类型化错误
            last = e
            if i + 1 < attempts:
                time.sleep(FETCH_BACKOFF[min(i, len(FETCH_BACKOFF) - 1)])
        finally:
            _EV_CUR["v"] = None
    _FETCH["consecutive_fail"] += 1
    if _FETCH["consecutive_fail"] >= MAX_CONSECUTIVE_FAIL:
        raise XdxrSourceDownError(
            f"连续 {_FETCH['consecutive_fail']} 只标的取数全部失败（末只 {ts_code}："
            f"{type(last).__name__}: {str(last)[:120]}）⇒ 判定通达信源不可用，整轮中止")
    raise XdxrFetchError(ts_code, attempts, last)


#: 取数轮次状态（每个进程一次；`_fetch_all` 维护，`--self-test` 也会复位它）
_FETCH: dict[str, int] = {"consecutive_fail": 0}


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


# ── 事件口径（**唯一一处**：三个模式共用，别再各写一份）─────────────────────
#: 事件表列（`fact/xdxr/<年>.parquet` 的列契约；消费侧 = 回测会计层，改列名即破契约）
EV_COLUMNS = ["ts_code", "ex_date", "category",
              "div_per_share", "send_per_share", "pei_per_share", "pei_price"]


def _ev_row(ts_code: str, ev) -> tuple | None:
    """一条源事件 → 事件表行（非除权类 / 无日期 ⇒ None）。

    口径：**只留 category ∈ {1,2,3}**（除权除息 / 送配股上市 / 非流通股上市；
    实测 `category=9`「转配股上市」等不算除权，丢了才对）；四个数值源为**每 10 股**，此处 ÷10
    成**每股**（`pei_price` 是配股价，不是比率，不除）。
    """
    ed = event_date(ev)
    cat = ev.get("category")
    if not ed or cat not in (1, 2, 3):
        return None
    return (ts_code, ed, int(cat),
            float(ev.get("fenhong") or 0) / 10.0,
            float(ev.get("songzhuangu") or 0) / 10.0,
            float(ev.get("peigu") or 0) / 10.0,
            float(ev.get("peigujia") or 0))


def _ledger_write(st: dict, *, rc: int, out: Path | None = None,
                  extra: dict | None = None) -> None:
    """把一轮取数写进台账（**fail-open**：台账写不了只告警，不拖垮取数本身）。

    台账是"这轮做了什么"的唯一留痕，也是「上次 `--落地事件` 什么时候跑过」这类问题的答案。
    只留最近 `LEDGER_KEEP_RUNS` 轮；失败点名截断到 `LEDGER_KEEP_NAMES` 条（计数不截断）。
    """
    p = out or LEDGER_PATH
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
            runs = list(old.get("runs") or [])
        except Exception:                                # noqa: BLE001 —— 台账坏掉不阻断
            runs = []
        rec = dict(st)
        rec["ts"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        rec["rc"] = int(rc)
        if extra:
            rec.update(extra)
        runs.append(rec)
        doc = {"schema": 1, "updated_at": rec["ts"], "keep_runs": LEDGER_KEEP_RUNS,
               "runs": runs[-LEDGER_KEEP_RUNS:]}
        tmp = str(p) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception as e:                               # noqa: BLE001
        log(f"  ⚠️ 取数台账写失败（不影响取数）：{type(e).__name__}: {e}")


def _fetch_all(api, codes: list[str], *, mode: str, on_events, log_every: int = 500):
    """**唯一取数循环**（三个模式共用）：取数失败一律**计数 + 点名 + 二次重取**。

    与旧实现的差别（这是 A-01 的根因所在）：旧代码在每个模式里各写一遍
    `try: evs = _take_xdxr(...) except Exception: evs = []`，失败被折叠成空集。
    本函数**没有**"把异常变成空集"的分支 —— 失败进 `fails`，空列表进 `empty` 计数，
    两者在台账里是两个不同的数。

    两遍：第一遍全量；对第一遍失败的**点名重取一遍**（残余失败才落台账 + 让调用侧 rc=1）。
    返回 `(stats, fails)`；`source_down` 非空表示源已死（调用侧必须**不写**任何产物）。
    """
    t0 = time.time()
    fails: dict[str, str] = {}          # ts_code → 错误（dict 天然去重且保序）
    st = {"mode": mode, "codes": len(codes), "ok": 0, "empty": 0, "failed": 0,
          "source_down": "", "dur_s": 0.0, "retried": 0}

    def _one(c: str) -> None:
        evs = _take_xdxr(api, c)
        st["empty" if not evs else "ok"] += 1
        on_events(c, evs)

    def _pass(batch: list[str], label: str) -> bool:
        """跑一遍；返回 False 表示触发熔断（源已死）要中止。"""
        for k, c in enumerate(batch, 1):
            try:
                _one(c)
            except XdxrSourceDownError as e:
                st["source_down"] = str(e)
                return False
            except XdxrFetchError as e:
                fails[c] = str(e)
            if log_every and k % log_every == 0:
                log(f"  xdxr{label} {k}/{len(batch)}  已用 {time.time()-t0:.0f}s"
                    + (f"  取数失败 {len(fails)}" if fails else ""))
        return True

    alive = _pass(codes, "")
    if alive and fails:
        retry = list(fails)
        st["retried"] = len(retry)
        log(f"  ⚠️ 取数失败 {len(retry)} 只（已重试 {FETCH_ATTEMPTS} 次/只），点名二次重取："
            f"{retry[:8]}{' …' if len(retry) > 8 else ''}")
        fails.clear()
        alive = _pass(retry, "(重取)")
    st["failed"] = len(fails)
    st["failed_codes"] = list(fails)[:LEDGER_KEEP_NAMES]
    st["failed_detail"] = [{"ts_code": c, "error": e} for c, e in
                           list(fails.items())[:LEDGER_KEEP_NAMES]]
    st["dur_s"] = round(time.time() - t0, 1)
    return st, fails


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
    lake_attach(con, "biz", alias="bizck", ro=True)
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
    evs_of: dict[str, list] = {}
    # 取数失败**点名计数**（不再 `except: continue` 静默跳过 —— 跳过的样本会
    # 系统性地缩小分母，让"命中率"看起来比实际好）
    st, fails = _fetch_all(api, sample, mode="calibrate",
                           on_events=lambda c, e: evs_of.__setitem__(c, e), log_every=0)
    api.disconnect()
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
        evs = evs_of.get(c) or []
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
    rate = n_ok / n_imp if n_imp else 0
    log(f"校准:可比跳变 {n_imp} 个,公式命中 {n_ok}({rate:.1%},阈值 1e-3)")
    for x in bad_samples:
        log(f"  样差 {x[0]} {x[1]}: 基线隐含 {x[2]:.6f} vs 公式预测 {x[3]:.6f}")
    _ledger_write(st, rc=0 if not fails else 1,
                  extra={"note": "校准模式（只抽样，不写 parquet）"})
    if fails:
        log(f"rejected: 抽样里 {len(fails)} 只取数失败（分母被缩小，命中率不可比）——"
            f"前 5: {list(fails)[:5]}")
        return 1
    if rate < 0.95:
        log(f"！命中率 {rate:.1%} <95%,超出已知分红源差范围(约3.4%),公式或字段口径需人工排查,禁止用于延续模式")
        return 1
    if rate < 0.99:
        log(f"命中率 {rate:.1%} 处于已知分红源差范围(基线 96.6%,2026-09-29 用户接受为运行基线),校准通过(带源差标注)")
    log("校准通过 ✓")
    return 0


def _verdict_for_run(*, failed: int, missing_pc: int) -> tuple[bool, int]:
    """本轮收尾裁决（**纯函数**，可自检）：`(是否允许写因子表, rc)`。

    · **取数有残余失败 ⇒ 不写因子表**（失败标的的后复权价会常量携带 = **写错的数**，
      而事件表是纯并集、只会少不会错 ⇒ 事件表照写，让缺口自愈、下轮重跑）；
    · `missing_pc`（有事件但拿不到前收）走 2026-10-05 ASHARE-PIPE-02 的既有口径：
      **写 + rc=1**（把"重跑修不回"变成"可 --重算自 修"），不重复 fail-closed。
    """
    if failed:
        return False, 1
    return True, (1 if missing_pc else 0)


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
    # 🔴 2026-10-18 包 A：原来这里是 `try: evs = _take_xdxr(api, c) except Exception: evs = []`
    #    —— 那一行是 A-01 的根因（失败被折叠成"无事件"）。现在走 `_fetch_all`：
    #    失败计数+点名+二次重取，残余失败落台账并让本轮 rc=1（且**不写因子表**，见收尾）。
    api = xdxr_api()
    ev_new = {}                        # ts_code → {ex_date: ratio 还需前收,先存事件}
    ev_rows = []                       # **事件明细表**的行（与因子同一次取数里成对产出）

    def _on_events(c, evs):
        for ev in evs:
            r = _ev_row(c, ev)
            if r is not None:
                ev_rows.append(r)
            ed = r[1] if r is not None else None
            # 因子侧只关心"基线之后、本轮末日之前"的事件（其余进明细表全量并集）
            if ed and (prev_ref is None or ed > prev_ref) and ed <= work_days[-1] \
                    and ev.get("category") in (1, 2, 3):
                ev_new.setdefault(c, {})[ed] = ev

    st, fails = _fetch_all(api, codes, mode="extend", on_events=_on_events)
    api.disconnect()
    if st["source_down"]:
        log(f"rejected: {st['source_down']}")
        _ledger_write(st, rc=1, extra={"phase": "source_down"})
        return 1
    log(f"基线后有除权事件的标的 {len(ev_new)} 只；取数 ok={st['ok']} 空={st['empty']} "
        f"失败={st['failed']}（重取 {st['retried']}）")

    # ── 特殊除权参考价覆盖（2026-12-29）：官方公布除权参考价的事件优先（普通公式不适用）
    try:
        ex_ref_override = load_ex_ref_overrides()
    except ValueError as e:
        log(f"rejected: {e}")
        _ledger_write(st, rc=1, extra={"phase": "override_bad"})
        return 1

    # ── 事件并集补漏（2026-12-29）：源侧会在除权日当天撤回已公告的除权记录
    #    （000610.SZ@20261228 实测）⇒ 只信当轮取数会让因子不跳、而事件并集仍在 ⇒ 对账红。
    #    事件表是并集语义（只多不错），故用它补上 work_days 内当轮没返回的事件。
    try:
        union_ev = union_events_for_days(work_days)
    except ValueError as e:
        log(f"rejected: {e}")
        _ledger_write(st, rc=1, extra={"phase": "union_events_bad"})
        return 1
    n_union_added = 0
    for c, byday in union_ev.items():
        for ed, ev in byday.items():
            if ed not in ev_new.get(c, {}):
                ev_new.setdefault(c, {})[ed] = ev
                n_union_added += 1
    if n_union_added:
        log(f"  事件并集补漏：+{n_union_added} 条（源侧当轮未返回、事件表在册）")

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
                    # 有官方参考价登记 ⇒ 用它（重整转增等专用公式，常规公式算不对）
                    _ov = ex_ref_override.get((c, d))
                    ratio = (pc / _ov) if _ov else event_ratio(ev_new[c][d], pc)
                    if ratio:
                        factor = factor * ratio
                        n_jump += 1
            frames.append((c, d, factor))
    df = pd.DataFrame(frames, columns=["ts_code", "trade_date", "adj_factor"])
    # ── 收尾（2026-10-18 包 A）：**取数有残余失败 ⇒ 不写因子表**（fail-closed）──────
    # 为什么不是"照写 + rc=1"：取数失败的标的会**常量携带**（该跳变的那天不跳），
    # 那是**写错的数**，会一路污染后复权价与回测会计层；而事件表是**纯并集**（只会少、不会错），
    # 所以两者的处置不同：事件表照写（让缺口自愈），因子表**整轮不写**、rc=1、下轮重跑（幂等）。
    # 台账点名在下面统一落（失败标的 + 事件表覆盖），"少写的那天"从此有据可查。
    # 事件表也是"写盘"，同样要读回（DEF-20261110-92 E-022）：footer 行数对不上 ⇒ 当场拒绝，
    # 不往下写因子表（fail-closed；否则头注里"纯并集不会写错"这句就只是口号）。
    try:
        events_info = (_write_events(ev_rows) if ev_rows
                       else {"rows": 0, "years": 0, "max_date": None})
    except WriteVerifyError as e:
        log(f"rejected: 事件明细表写后读回不符 —— {e}")
        _ledger_write(st, rc=1, extra={"phase": "events_write_verify_failed", "error": str(e)})
        return 1
    _write_factor, _rc = _verdict_for_run(failed=len(fails), missing_pc=len(missing_pc))
    if not _write_factor:
        log(f"rejected: 取数失败 {len(fails)} 只（已二次重取）⇒ **本轮不写因子表**，"
            f"下轮重跑；点名前 8: {list(fails)[:8]}")
        log(f"  事件明细表已照写（纯并集，不会写错）：{events_info['rows']:,} 条 / "
            f"覆盖至 {events_info['max_date']}")
        notify_backup()                  # 事件表也是写盘，快照钩子照挂
        _ledger_write(st, rc=1, extra={"phase": "fetch_failed_no_factor_write",
                                       "events_written": events_info})
        return 1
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
    # 🔴 写后读回（DEF-20261110-92 E-022）：`os.replace` 成功只证明"换名成功"，**不证明 parquet
    #    里真有 len(df) 行** —— 上游 concat/去重/写盘任一步静默少一行，原写法照旧打"落地成功"、
    #    台账照绿，缺口要等下游回测会计层对不上才被发现。这里读 footer（不读全量）对账；
    #    不符即抛 ⇒ 记 rc=1 台账 + **本轮不跑 notify_backup/不写成功账**（fail-closed）。
    #    期望口径 = merge 后的 `len(df)`（旧行 ∪ 本次，按 ts_code+trade_date 去重 keep=last）。
    try:
        n_back = parquet_replace_verified(
            out, expect=len(df), columns=["ts_code", "trade_date", "adj_factor"],
            label=f"复权因子xdxr {out.name}")
    except WriteVerifyError as e:
        log(f"rejected: 因子分片写后读回不符 —— {e}")
        _ledger_write(st, rc=1, extra={"phase": "factor_write_verify_failed", "error": str(e)})
        return 1
    log(f"落地 {len(work_days)} 日 × {len(codes)} 只(除权跳变 {n_jump} 次)→ {out.name}"
        f"：写后读回 {n_back:,} 行（= 期望）")
    log(f"  事件明细表同批并集 {events_info['rows']:,} 条 / 覆盖至 {events_info['max_date']}"
        f"（{events_info['years']} 个年份分片）")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    _ledger_write(st, rc=1 if missing_pc else 0,
                  extra={"phase": "extend", "work_days": [work_days[0], work_days[-1]],
                         "jumps": n_jump, "missing_pc": len(missing_pc),
                         "union_added": n_union_added,
                         "ex_ref_override": len(ex_ref_override),
                         "events_written": events_info})
    if missing_pc:
        log(f"rejected: {len(missing_pc)} 个除权事件拿不到前一交易日收盘价（factor 会常量携带、"
            f"后复权价假跳变）——前 5: {missing_pc[:5]}；修完用 --重算自 <最早受影响交易日> 重算")
    return _rc


# ---------------------------------------------------------------- 事件明细落地

XDXR_DIR = FACT_ROOT / "xdxr"


def _write_events(rows, *, out_dir: Path | None = None) -> dict:
    """把事件明细行**并集**写入 `fact\\xdxr\\<年>.parquet`（原子落盘，按年分片，幂等）。

    🔴 并集语义 = 这个写入**只会多、不会错** —— 少写的那天不会产生空洞，所以
    「写不全」必须靠**计数与判据**暴露（A-01 的教训），不能靠写入本身。
    🔴 `keep="last"`（2026-10-18 包 A 修）：原来两处 `drop_duplicates` 都用缺省 `keep="first"`
    + old 在前 ⇒ **重取修不回**（已写下的行永远赢）—— 这与因子侧 ASHARE-PIPE-02 修过的
    是同一个 bug（那边改 keep=last）。日更现在每天重取事件表，值被源侧修订时必须能覆盖。
    `out_dir` 可覆盖（自检用临时目录，不碰生产事实层）。
    """
    if not rows:
        return {"rows": 0, "years": 0, "max_date": None, "per_year": {}}
    d = out_dir or XDXR_DIR
    df = pd.DataFrame(rows, columns=EV_COLUMNS)
    df = df.drop_duplicates(subset=["ts_code", "ex_date", "category"], keep="last")
    d.mkdir(parents=True, exist_ok=True)
    per_year, n_year = {}, 0
    for ym, g in df.groupby(df["ex_date"].str[:4]):
        out = d / f"{ym}.parquet"
        tmp = str(out) + ".tmp"
        old = pd.read_parquet(out) if out.exists() else None
        if old is not None:
            g = pd.concat([old, g], ignore_index=True).drop_duplicates(
                subset=["ts_code", "ex_date", "category"], keep="last")
        g = g.sort_values(["ex_date", "ts_code"])
        g.to_parquet(tmp, index=False)
        os.replace(tmp, out)
        # 🔴 写后读回（DEF-20261110-92 E-022）：`per_year` 记的必须是**文件里真有几条**
        #    （footer `num_rows`），不是入参 `len(g)` —— 前者才能发现"少写/写截断"。
        #    事件表是纯并集写（只多不错），少写不会产生空洞 ⇒ 只能靠这里的计数暴露。
        n_back = parquet_replace_verified(
            out, expect=len(g), columns=EV_COLUMNS,
            label=f"复权因子xdxr 事件表 {out.name}")
        per_year[str(ym)] = int(n_back)
        n_year += 1
        log(f"  {out.name}: {n_back:,} 条（写后读回）")
    return {"rows": int(len(df)), "years": n_year, "max_date": str(df["ex_date"].max()),
            "codes": int(df["ts_code"].nunique()),
            "div": int((df["div_per_share"] > 0).sum()),
            "send": int((df["send_per_share"] > 0).sum()),
            "pei": int((df["pei_per_share"] > 0).sum()),
            "per_year": per_year, "out_dir": str(d)}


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
    落盘：`fact/xdxr/<年>.parquet`（按除权日年份分片，与 adj_factor 同风格，原子落盘）。
    ⚠️ 2026-10-18 包 A：本模式**不再是事件表唯一的维护入口** —— `mode_extend`（日更 ③ 步跑的
    那个）现在也把同一次取数里拿到的事件明细并集落地。本模式保留给**专项回补/审计**用
    （例如判据红了要一次性补齐历史，或换源/换口径后全量重刷）。两者共用 `_write_events`。
    """
    codes = universe_all()
    if args.限:
        codes = codes[: args.限]
    api = xdxr_api()
    rows: list = []
    st: dict = {}
    fails: dict = {}
    try:
        st, fails = _fetch_all(api, codes, mode="dump_events",
                               on_events=lambda c, evs: rows.extend(
                                   r for r in (_ev_row(c, e) for e in evs) if r is not None))
    finally:
        api.disconnect()
    st["limited"] = bool(args.限)         # `--限` 是测试跑，不算"全量轮"（判据读台账时要区分）
    if st.get("source_down"):
        log(f"rejected: {st['source_down']}")
        _ledger_write(st, rc=1, extra={"phase": "source_down"})
        return 1
    if not rows:
        # 原实现这里是 `return`（rc=0）—— "取到 0 条事件"与"跑成功"是两件事，必须分开
        log("！未取到任何除权除息事件（检查通达信协议/网络）—— 12 万条级的表不该为空")
        _ledger_write(st, rc=1, extra={"phase": "empty_result"})
        return 1
    info = _write_events(rows)
    log(f"落地事件 {info['rows']:,} 条 / {info['codes']} 只 / {info['years']} 个年份分片 "
        f"→ {info['out_dir']}（覆盖至 {info['max_date']}）")
    log(f"  含现金分红 {info['div']:,} 条 / 送转 {info['send']:,} 条 / 配股 {info['pei']:,} 条")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    _ledger_write(st, rc=1 if fails else 0,
                  extra={"phase": "dump_events", "events_written": info})
    if fails:
        log(f"rejected: 取数失败 {len(fails)} 只（已二次重取）——事件表是**纯并集**，"
            f"写进去的不会错、只可能少，缺口靠这行点名 + `--xdxr-reconcile` 兜；"
            f"前 8: {list(fails)[:8]}")
        return 1
    return 0


def _self_test() -> int:
    """离线自检（**不连网、不连库、不碰生产目录**）：把 A-01 的失败模式钉成负例。

    为什么这些判据需要自检而不是"靠真跑"：A-01 的失败模式是**什么都不发生**
    （取数失败被折叠成空集 ⇒ 没有异常、没有日志、rc=0、数据看起来正常），
    真跑永远看不出它坏在哪；只有带**已知答案的合成夹具**（假 api 先失败后成功）
    才能把"失败必须与无事件分开"钉住。
    """
    import shutil, tempfile
    global FETCH_BACKOFF                     # 自检里把退避置零（不睡），语义不动
    ok = True

    def chk(name: str, cond: bool, extra: object = "") -> None:
        nonlocal ok
        print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else "  " + str(extra)))
        ok = ok and cond

    class FakeApi:
        """假通达信：`plan[code]` = 一个"每次调用弹出"的行为序列。"""

        def __init__(self, plan: dict):
            self.plan, self.calls = plan, {}

        def get_xdxr_info(self, market: int, code6: str):
            self.calls[code6] = self.calls.get(code6, 0) + 1
            seq = [v for k, v in self.plan.items() if k.split(".")[0] == code6][0]
            act = seq[min(self.calls[code6] - 1, len(seq) - 1)]
            if isinstance(act, BaseException):
                raise act
            return act

    EV = {"year": 2026, "month": 10, "day": 16, "category": 1, "fenhong": 3.0,
          "songzhuangu": 0, "peigu": 0, "peigujia": 0}

    print("复权因子xdxr 自检：")
    # ① 「取数失败」必须抛类型化错误，不许退化成空集 ─────────────────────────────
    _b0, _FETCH["consecutive_fail"] = FETCH_BACKOFF, 0
    FETCH_BACKOFF = (0.0, 0.0)                     # 自检不睡（只影响退避，不改语义）
    try:
        api = FakeApi({"600000.SH": [ConnectionError("boom")]})
        try:
            r = _take_xdxr(api, "600000.SH")
            chk("① 取数异常 ⇒ 抛 XdxrFetchError（不再折叠成空集）", False, f"返回了 {r!r}")
        except XdxrFetchError as e:
            chk("① 取数异常 ⇒ 抛 XdxrFetchError（不再折叠成空集）",
                e.ts_code == "600000.SH" and e.attempts == FETCH_ATTEMPTS
                and isinstance(e.cause, ConnectionError), str(e))
        chk("①b 重试次数 = FETCH_ATTEMPTS", api.calls["600000"] == FETCH_ATTEMPTS,
            api.calls.get("600000"))

        # ② 「源侧确实没有事件」= 空列表 ⇒ **不是**失败（两者必须是两个结果）
        api = FakeApi({"600001.SH": [[]], "600002.SH": [None]})
        chk("② 空返回 = 无事件（不是失败）",
            _take_xdxr(api, "600001.SH") == [] and _take_xdxr(api, "600002.SH") == [])
        chk("②b 空返回不增加连续失败计数", _FETCH["consecutive_fail"] == 0)

        # ③ `_fetch_all`：失败/空/成功三分，且失败**点名**
        api = FakeApi({"600000.SH": [ConnectionError("x")], "600001.SH": [[]],
                       "600002.SH": [[EV]]})
        got = {}
        st, fails = _fetch_all(api, ["600000.SH", "600001.SH", "600002.SH"],
                               mode="t", on_events=lambda c, e: got.__setitem__(c, e),
                               log_every=0)
        chk("③ 三分计数 ok=1 空=1 失败=1",
            (st["ok"], st["empty"], st["failed"]) == (1, 1, 1), st)
        chk("③b 失败点名到 ts_code", list(fails) == ["600000.SH"], list(fails))
        chk("③c 失败标的**没有**被当成空事件写进去", "600000.SH" not in got, list(got))

        # ④ 二次重取自愈（瞬断不落台账、不判红）
        api = FakeApi({"600000.SH": [ConnectionError("x"), ConnectionError("x"), ConnectionError("x"),
                                     [EV]]})
        st, fails = _fetch_all(api, ["600000.SH"], mode="t", on_events=lambda c, e: None,
                               log_every=0)
        chk("④ 第一遍失败、二次重取成功 ⇒ failed=0（自愈）",
            st["failed"] == 0 and st["retried"] == 1 and st["ok"] == 1, st)

        # ⑤ 连续失败达阈值 ⇒ 熔断（fail-closed，不许跑完 5563 只）
        n = MAX_CONSECUTIVE_FAIL + 3
        api = FakeApi({f"{600000+i}.SH": [ConnectionError("down")] for i in range(n)})
        st, fails = _fetch_all(api, [f"{600000+i}.SH" for i in range(n)], mode="t",
                               on_events=lambda c, e: None, log_every=0)
        chk("⑤ 连续失败 ≥ 阈值 ⇒ source_down 置位（整轮中止，不写任何产物）",
            bool(st["source_down"]) and st["failed"] < n, st["source_down"][:60])

        # ⑥ 事件口径 `_ev_row`（一处口径，三分支）
        chk("⑥ cat=1 保留且 ÷10（分红 3.0 → 0.3）",
            _ev_row("600002.SH", EV) == ("600002.SH", "20261016", 1, 0.3, 0.0, 0.0, 0.0))
        chk("⑥b cat=9（转配股上市）不算除权 ⇒ 丢弃", _ev_row("x", {**EV, "category": 9}) is None)
        chk("⑥c 无年月日 ⇒ 丢弃", _ev_row("x", {**EV, "month": None}) is None)
        chk("⑥d 配股价不 ÷10、缺字段按 0",
            _ev_row("x", {"year": 2026, "month": 1, "day": 5, "category": 2,
                          "peigujia": 8.5}) == ("x", "20260105", 2, 0.0, 0.0, 0.0, 8.5))
        chk("⑥e 日/月补零", event_date({"year": 2026, "month": 1, "day": 5}) == "20260105")

        # ⑦ 公式对拍（手算：前收 10、每股分红 1 ⇒ 参考价 9 ⇒ 比 10/9）
        chk("⑦ event_ratio 对拍手算值",
            abs(event_ratio({"category": 1, "fenhong": 10.0}, 10.0) - 10.0 / 9.0) < 1e-12)
        chk("⑦b 非除权类 ⇒ None", event_ratio({"category": 9}, 10.0) is None)

        # ⑦c~⑦e 特殊除权参考价（2026-12-29，000610.SZ@20261228：重整转增专用公式给 5.20）
        tmpf = Path(tempfile.mkdtemp(prefix="xdxr_exref_"))
        try:
            op = tmpf / "特殊除权参考价.json"
            chk("⑦c 登记表不存在 ⇒ 空表（不报错）", load_ex_ref_overrides(op) == {})
            op.write_text(json.dumps({"items": [
                {"ts_code": "000610.SZ", "ex_date": "20261228", "ex_ref_price": 5.20}]},
                ensure_ascii=False), encoding="utf-8")
            ov = load_ex_ref_overrides(op)
            chk("⑦d 覆盖价 = 6.51/5.20 = 1.2519…（≠ 常规公式 6.51/2.65 = 2.4566）",
                ov.get(("000610.SZ", "20261228")) == 5.20
                and abs(6.51 / ov[("000610.SZ", "20261228")] - 1.2519230769230768) < 1e-9)
            op.write_text("{bad json", encoding="utf-8")
            try:
                load_ex_ref_overrides(op)
                chk("⑦e 坏登记表 ⇒ 抛错（fail-closed）", False)
            except ValueError:
                chk("⑦e 坏登记表 ⇒ 抛错（fail-closed）", True)
        finally:
            shutil.rmtree(tmpf, ignore_errors=True)

        # ⑧ 事件表写入：并集 + **keep=last**（重取必须能改正已写下的行）+ 幂等
        # ⚠️ **每一处调用都必须带 out_dir**（临时目录）：自检绝不许碰生产事实层 ——
        #    2026-10-18 首版漏传一次，把 2 行假夹具写进了 `fact/xdxr/2025|2026.parquet`
        #    （已按七列精确匹配删净、总行数复原 66,867）。教训照 已知陷阱 记：**夹具必须
        #    强制指向临时目录**，不能靠"记得传参"。
        tmp = Path(tempfile.mkdtemp(prefix="xdxr_selftest_"))
        try:
            r1 = _write_events([("600002.SH", "20261016", 1, 0.3, 0.0, 0.0, 0.0),
                                ("600002.SH", "20251016", 1, 0.2, 0.0, 0.0, 0.0)], out_dir=tmp)
            r2 = _write_events([("600002.SH", "20261016", 1, 0.5, 0.0, 0.0, 0.0)],
                               out_dir=tmp)
            chk("⑧ 并集写入：行的键不重复、年份分片正确",
                r1["years"] == 2 and r1["max_date"] == "20261016", r1)
            chk("⑧b keep=last：重取后该行值被**改正**为 0.5（不是 keep=first 的 0.3）",
                r2["rows"] == 1 and abs(
                    float(pd.read_parquet(tmp / "2026.parquet")["div_per_share"].iloc[0]) - 0.5) < 1e-12,
                r2)
            r3 = _write_events([("600002.SH", "20261016", 1, 0.5, 0.0, 0.0, 0.0)], out_dir=tmp)
            chk("⑧c 幂等（同一批重写不增行）", r3["rows"] == 1, r3)
            chk("⑧d 空列表不写盘", _write_events([], out_dir=tmp)["rows"] == 0)

            # ⑦f~⑦g 事件并集补漏（源侧撤回事件时用；复用上面同一临时事件表，绝不碰生产目录）
            _write_events([("000610.SZ", "20261228", 1, 0.0, 1.46, 0.0, 0.0)], out_dir=tmp)
            u = union_events_for_days(["20261228"], xdxr_dir=tmp)
            chk("⑦f 并集补漏：send 归一回每10股=14.6 / cat=1",
                abs(u["000610.SZ"]["20261228"]["songzhuangu"] - 14.6) < 1e-9
                and u["000610.SZ"]["20261228"]["category"] == 1, u)
            chk("⑦g 窗口外的日子不取（无该日事件）",
                "000610.SZ" not in union_events_for_days(["20261229"], xdxr_dir=tmp))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # ⑩ 收尾裁决（安全关键分支，纯函数）：取数失败 ⇒ **不写因子表**
        chk("⑩ 无失败无 missing ⇒ (写, rc=0)", _verdict_for_run(failed=0, missing_pc=0) == (True, 0))
        chk("⑩b 有残余取数失败 ⇒ (**不写**因子表, rc=1)",
            _verdict_for_run(failed=3, missing_pc=0) == (False, 1))
        chk("⑩c 无失败但前收缺失 ⇒ (写, rc=1)（既有 ASHARE-PIPE-02 口径）",
            _verdict_for_run(failed=0, missing_pc=2) == (True, 1))

        # ⑨ 台账：写入 + 轮次上限（不许无界膨胀）
        tmpd = Path(tempfile.mkdtemp(prefix="xdxr_ledger_"))
        try:
            lg = tmpd / "取数台账.json"
            for i in range(LEDGER_KEEP_RUNS + 5):
                _ledger_write({"mode": "t", "codes": 1, "ok": 0, "empty": 0, "failed": 0,
                               "retried": 0, "dur_s": 0.0, "source_down": "",
                               "failed_codes": [], "failed_detail": []}, rc=0, out=lg)
            doc = json.loads(lg.read_text(encoding="utf-8"))
            chk(f"⑨ 台账只留最近 {LEDGER_KEEP_RUNS} 轮", len(doc["runs"]) == LEDGER_KEEP_RUNS,
                len(doc["runs"]))
            chk("⑨b 台账记录 rc 与时间戳", doc["runs"][-1]["rc"] == 0 and "ts" in doc["runs"][-1])
        finally:
            shutil.rmtree(tmpd, ignore_errors=True)
    finally:
        FETCH_BACKOFF, _FETCH["consecutive_fail"] = _b0, 0

    print("复权因子xdxr 自检：" + ("全部通过" if ok else "有 FAIL"))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true",
                    help="离线自检（取数失败语义/事件口径/并集写入；不连网、不连库、不碰生产目录）")
    ap.add_argument("--校准", action="store_true")
    ap.add_argument("--落地事件", action="store_true",
                    help="把 xdxr 除权除息明细落成事件表（D:/A-data/fact/xdxr/），供会计层消费")
    ap.add_argument("--重算自",
                    help="从该交易日(YYYYMMDD,含)重算因子 —— 修「前收缺失导致的常量携带」；缺省只算基线之后的新日")
    ap.add_argument("--限", type=int, default=0, help="只处理前 N 只（测试用，0=全部）")
    ap.add_argument("--样本数", type=int, default=120)
    ap.add_argument("--每标的", type=int, default=6)
    ap.add_argument("--json", action="store_true",
                    help="机器接口：stdout 只输出 JSON envelope（schema=1），运行日志放进 data.log_tail")
    args = ap.parse_args()
    if args.json:
        # 机器接口（DEF-20261110-11）：stdout 只能有 envelope —— 人读日志本就全部走 print，
        # 这里把它们重定向进缓冲区，最后以 data.log_tail 随 envelope 返回（失败时也能看到卡在哪句）。
        import contextlib, io
        from _cli import emit_envelope
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = _dispatch(args)
        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        mode = ("self-test" if args.self_test else "校准" if args.校准
                else "落地事件" if args.落地事件 else "extend")
        emit_envelope("复权因子xdxr", rc == 0,
                      data={"mode": mode, "rc": rc, "n_log_lines": len(lines),
                            "log_tail": lines[-20:]})
        return rc
    return _dispatch(args)


def _dispatch(args):
    if args.self_test:
        return _self_test()
    if args.校准:
        return mode_calibrate(args)
    if args.落地事件:
        return mode_dump_events(args)
    return mode_extend(args.重算自)


if __name__ == "__main__":
    _LOG.run(lambda: sys.exit(main()))