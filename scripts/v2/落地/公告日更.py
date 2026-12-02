# -*- coding: utf-8 -*-
r"""
⑧c 落地_公告日更(巨潮全量公告 → ducklake_ann + 正文 markdown)
================================================================
公告域（第 7 个在役 lake `ducklake_ann`）的唯一写入口。

事实源唯一化：本脚本写 `ann_master`（全量公告元数据），
`ducklake_fin.ann_forecast/ann_express/ann_disclosure` 由 **`公告事件派生.py`**
**从本库投影**得到（下游消费端契约不变）。
⚠️ 旧的 `财务公告流.py`（关键词流）**已退役**（默认 rc=2 拒跑；其残留的旧式绕过开关
仅供历史对拍，日常勿用）——别再照旧文档去跑它；公告事件请走本脚本 + `公告事件派生.py`。

表:
    ann_master      全量公告元数据(ann_id 唯一键; 1 行 = 1 条公告)
    ann_import_log  逐日拉取记账 + 完整性门(源声明总量 totalAnnouncement vs 实存)
    ann_md_index    正文 markdown 档案索引

正文存档(不是"顺便存一份",是**持久层** —— PDF 那份是按季清理的临时中间物):
    E:\A-data\ann_md\<YYYY>\<YYYY-MM-DD>\<ann_id>.md   单条公告(front-matter + 正文)
    E:\A-data\ann_md\<YYYY>\<YYYY-MM-DD>\_index.md     当日索引(AI 读一天的入口)

原始层(2026-10-13 接入;**每个 HTTP 响应都留一份源原样字节**,见 scripts\v2\原始层.py):
    D:/A-data/raw/ann\<YYYY-MM-DD>\ann_<YYYY-MM-DD>.gz
    → 一天一份;当日**全部页合并成一个 JSON 数组** `[页1,页2,…]`(分页不合并会互相覆盖、静默丢页)
    → 落盘失败**不阻断取数**(告警 + 计数),缺口由门禁 RW-1 与凌晨补拉任务兜住
    → PDF 正文不进原始层(ann_md\ 已是正文持久层;raw 只存 JSON 响应)

源实测特征(2026-10-05,详见 工作区\公告库建设_20261005\设计方案_公告库_20261005.md):
    · pageSize **硬固定 30/页**(填别的值都只回 30,非标值直接返回非 JSON)
    · 限流敏感:1.1s 间隔连发 ~6 次即 504;**2.5s 间隔连发 5 页 5/5 成功**,静默 90s 恢复
    · 当日总量由 `totalAnnouncement` 声明 ⇒ 用作完整性门
    · 静态 PDF = http://static.cninfo.com.cn/<adjunctUrl>

🔴 源侧**单查询 100 页 / 3,000 条**硬上限(2026-10-05 实测;第 101 页起整页重复最后一页)。
   绕它的三条轴 2026-10-27 全部重测(DEF-20261024-07,证据 `工作区\缺陷清零_20261027\data-gap\`):
     ① **`plate` 子板块**:`szmb`(深主板)/`szcy`(创业板)**精确二分 sz**(五个交易日逐日
        验证 `szmb + szcy == sz`);而 `shmb` **只是**沪市主板(8-28:1,477 / sh 2,236),
        **不是** sh 的完整分解(缺科创板+B股)⇒ 半截分解**绝不进 `PLATE_PARTS`**(会静默丢板块);
     ② **`stock=<6位代码>,<orgId>`**(`;` 分隔 = **并集**):只给代码无效;**一次最多 50 只**
        —— 51 只起源侧**静默丢弃过滤、直接回整板**(实测 3 次复现)⇒ 必须按
        「Σ各批声明 == 父板块声明」对拍,否则会把整板数据当成"分好批了";
        orgId 全市场一张表:`/new/data/szse_stock.json`(6,262 只,含沪深北);
     ③ ~~`seDate` 日内外时间片~~ **无效(2026-10-27 证伪)**:当日绝大多数公告的
        `announcementTime` 是 `00:00:00`(源按日分组)⇒ 起点 00:00 的切片**原样返回整块**
        (8-28/sz:`00:00:00~00:21:59` 声明 3,843,而整日 4,063),只有"起点非 00:00"的切片
        能筛出带真实时刻的那少数条目(8-28 只有 220 条)⇒ 旧实现靠它最多捞回 220 条,
        "切 5 片 / 切 7 片入库都是 3,220"就是这么来的。
     ⇒ 分解顺序 = **子板块(便宜且精确)→ 证券分批(50 只/批,兜底)→ 时间片(只清残留)
       → 都不成立就如实记 partial**(绝不把源侧上限当全量)。

用法:
    python 公告日更.py                              # 日更:上次成功日-1 ~ 今天(元数据;幂等)
    python 公告日更.py --起 20260101 --止 20260331   # 回填窗口
    python 公告日更.py --起 20260715 --止 20260929 --md-scope none --间隔 2.0   # 大批回填(先只元数据)
    python 公告日更.py --md-limit 800               # 顺带补正文 markdown(默认 300 条/次)
    python 公告日更.py --md-scope all               # md 全量(定期报告正文也做)
    python 公告日更.py --md-scope none              # 只入库元数据,不做 md
    python 公告日更.py --只索引                      # 只重建当日 _index.md(不下载正文)
    python 公告日更.py --dry-run                    # 只出计划(不拉源/不写库/不落盘),rc=0
    python 公告日更.py --json
退出码:0 全成 / 1 有日 partial·fail 或 md 失败 / 2 bad_args

⚠️ 单日页数 = ceil(源总量 / 30)（**源 pageSize 硬固定 30**，实测填 50/100/200 都只回 30）
   ⇒ 平日 ~75 页、半年报高峰 ~218 页；按自适应节流 2.5s 计，日更 3~9 分钟/日，
   回填 2026 全年约 2.6 万页 ≈ 18 小时（**分窗口、可断点续跑**，每窗口幂等）。
   ⚠️ 单查询封顶 3,000 条 ⇒ 声明 > 2,700 的日子要分流+细化(见上面三条轴),请求数会比
   `ceil(总量/30)` 多几个"每片首页"(半年报高峰日:5 个板块/子板块各 1 次 ≈ +2 分钟)。
"""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass

_KNOWN_FLAGS = ("--起", "--止", "--md-scope", "--md-limit", "--json", "--只索引", "--间隔",
                "--补漏", "--只做md", "--dry-run",
                # 2026-10-26（DEF-20261024-07）：时间片切分的离线自证（不联网、不连库）
                "--self-test")
# ⚠️ 2026-10-06 移除死开关 `--md`：全仓无任何调用点，而它**不接受也不生效**（静默忽略）
# ⇒ 与其让人以为"传了就做 md"，不如让未知参数 fail fast（rc=2）。做 md 用 `--md-scope key|all`。
_KNOWN_SWITCHES = ()

import contextlib                                               # noqa: E402
import hashlib                                                  # noqa: E402
import json                                                     # noqa: E402
import os                                                       # noqa: E402
import re                                                       # noqa: E402
import threading                                                # noqa: E402
import zlib                                                     # noqa: E402
import time                                                     # noqa: E402
from datetime import datetime, timedelta                        # noqa: E402
from pathlib import Path                                        # noqa: E402

import requests                                                 # noqa: E402

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, str(Path(__file__).resolve().parent))   # `_原始层助手` 与落地脚本同目录
from lakedb import lake_attach, notify_backup                    # noqa: E402
from _写后核对 import WriteVerifyError, commit_verified, replace_verified   # noqa: E402
from _原始层助手 import WriterRegistry                           # noqa: E402

ROOT = Path(r"E:\A-data")
# 🔴 **状态文件沿用退役脚本 `财务公告流.py` 的那一份**（2026-10-05 平滑过渡的有意选择）：
# 它记录的 `last_success` 是"关键词流最后一次跑到哪天"，本脚本接着往后跑 ⇒ 上线首日不会
# 重新拉一段很长的窗口。两个脚本**不会同时是活的**（旧脚本已退役，默认 rc=2 拒跑），
# 故不存在两个写方争一个状态文件的问题。要让本脚本从头另算，删掉本文件或传 `--起` 覆盖。
STATE = ROOT / "_state" / "公告" / "公告流_状态.json"
MD_ROOT = ROOT / "ann_md"
BASELINE_DATE = "20260101"          # 首次运行（无状态文件）时的默认起点
URL_QUERY = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
URL_STATIC = "http://static.cninfo.com.cn/"
PAGE_SIZE = 30                      # 源硬上限，别改
#: 翻页上限的**额外余量**（页）：首页声明的 `totalpages` 会少算（索引落后），
#: 2026-12-02 实测 11-24 少 7 页、11-27 少 8 页 ⇒ 余量 2 会静默丢 164/200 条（DEF-20261130-01）。
PAGE_MARGIN = 10
THROTTLE_PAGE = 2.5                 # 实测安全间隔（1.1s 会 504）
THROTTLE_PDF = 1.5
BACKOFF = (5, 15, 45)

S = requests.Session()
S.trust_env = False
S.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "http://www.cninfo.com.cn/new/commonUrl?url=disclosure/list/notice",
    "X-Requested-With": "XMLHttpRequest",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
})
_last = [0.0]

#: 硬超时（秒）。**终形态是"工作线程 + join(时限)"**（见 `request_with_watchdog`），
#: 这里只留历史与结论，别照旧方案改回去：
#:   ① 只挂 timer 调 `Session.close()` —— **无效**：它只关连接池里的空闲连接，
#:      正在 recv 的那条不在池里、关不掉（实测挂 21 分钟，CPU 只涨 0.5s）；
#:   ② 改 `iter_content` 分块判时限 —— **无效**：底层带缓冲 `read(amt)` 会阻塞到攒满；
#:   ③ 改 `raw.read1` 分块判时限 —— 对"零字节黑洞"无效（没数据就没有下一次迭代），
#:      且源真实连接是 **chunked+gzip**（`Accept-Encoding: identity` 被无视）。
#: ⇒ 最终：整段取数+解压放**工作线程**，主线程 `join(REQ_HARD_TIMEOUT)` 到点即放弃；
#:   ⚠️ 超时路径**禁止**再调 `S.close()`（会与被卡住的 worker 抢连接池锁 ⇒ 主线程跟着死锁，
#:   现象是"超时后日志一条不打"，比原问题更糟）。
REQ_HARD_TIMEOUT = 90
DAY_BUDGET = 5400                    # 单日取数预算（秒）。🔴 2026-10-05 实测校准：原 1800s 时
                                     # 0821 拉了 **601 页**（≈1.8 万条公告，半年报峰值日）仍没拉完
                                     # ⇒ 被判 fail、30 分钟白费。峰值日体量远超平日（平日 40~80 页），
                                     # 预算得按"最坏一天"给；它只是**防限流时无限挂**的上限，不是性能目标。


def _new_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "http://www.cninfo.com.cn/new/commonUrl?url=disclosure/list/notice",
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        # 源**无视 identity、强制 gzip**（实测响应首字节 1f 8b）⇒ 响应体一律由本脚本自己
        # `zlib` 解压（见 request_with_watchdog）。带这个头只是"表明意图"，不依赖它生效。
        "Accept-Encoding": "identity",
    })
    return s


def reset_session(close_old: bool = True) -> None:
    """重建会话（丢弃可能被黑洞的 keep-alive 连接）。

    🔴 `close_old=False` 是**超时路径专用**（2026-10-05 第二次踩坑）：
    `Session.close()` 要遍历连接池并**取锁**，而"卡住的那个 worker 线程"可能正持着池锁
    ⇒ 主线程在 `close()` 里**跟着死锁** —— 现象是超时后日志一条不打、I/O 与 CPU 全冻结
    （比原来还糟：护栏本身成了新的挂点）。超时路径只**换新对象**、不关旧的：
    旧会话由卡住的线程继续持有，等它自己了结（守护线程，进程退出即回收）。
    """
    global S
    old = S
    S = _new_session()
    if close_old:
        try:
            old.close()
        except Exception:                                        # noqa: BLE001
            pass


class _Resp:
    """极简响应对象：只暴露调用方用到的字段（content / status_code / json）。"""
    __slots__ = ("content", "status_code")

    def __init__(self, content: bytes, status_code: int):
        self.content = content
        self.status_code = status_code

    def json(self):
        return json.loads(self.content.decode("utf-8", "replace"))

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def request_with_watchdog(method: str, url: str, data: dict | None = None, timeout=(10, 30)):
    """带**硬总时限**的请求：工作线程执行 + 主线程 `join(时限)` 兜底。

    🔴 **为什么最终是这个形态（2026-10-05 连踩三层，别再简化）**：
    ① 只用 `Session.close()` 当看门狗 —— **无效**：它只关连接池里的空闲连接，
       正在 recv 的那条不在池里、关不掉（实测回填挂第 107 页 **21 分钟**，CPU 只涨 0.5s）；
    ② 只用 `iter_content` 分块判时限 —— **无效**：底层是带缓冲的 `read(amt)`，
       会阻塞到攒满 amt 或 EOF，判时限那行根本轮不到执行（实测改完仍挂）；
    ③ 直接用 `raw.read1` 分块判时限 —— 对"零字节黑洞"无效：**没数据就没有下一次迭代**，
       而源那条 **chunked+gzip** 连接上 socket 读时限又不生效（本地零字节实验能 30s 超时，
       真实源挂 11 分钟读数全冻结 —— 同一份代码，差别就在连接的 chunked/流式语义）。
    ⇒ **最终设计：把整段"取数 + 解压"放进工作线程，主线程只等到点**。这样无论底层是
      缓冲、chunked、gzip 还是黑洞，调用方**一定在时限内拿回控制权**。代价是超时会**泄漏一个
      守护线程**（它自己会在 socket 出错后结束）；`reset_session()` 保证被污染的连接不再被复用。
      次生收益：`fetch_day` 的"单日预算"检查终于有机会执行（此前循环根本回不到顶部）。
    """
    box: dict = {}

    def _worker() -> None:
        r = None
        try:
            r = (S.post(url, data=data, timeout=timeout, stream=True) if method == "POST"
                 else S.get(url, data=data, timeout=timeout, stream=True))
            # 源**无视 `Accept-Encoding: identity` 强制 gzip**（实测响应首字节 1f 8b）⇒ 自己解。
            enc = (r.headers.get("Content-Encoding") or "").lower()
            dec = None
            if "gzip" in enc:
                dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
            elif "deflate" in enc:
                dec = zlib.decompressobj()
            elif enc and enc != "identity":
                raise RuntimeError(f"未支持的 Content-Encoding: {enc}（宁可显式失败，不交乱码）")
            buf = bytearray()
            while True:
                chunk = r.raw.read1(65536)          # 有数据就返回；无数据由外层 join 兜底
                if not chunk:
                    break
                buf.extend(dec.decompress(chunk) if dec else chunk)
            if dec:
                buf.extend(dec.flush())
            box["resp"] = _Resp(bytes(buf), r.status_code)
        except BaseException as e:                                   # noqa: BLE001
            box["err"] = e
        finally:
            if r is not None:
                try:
                    r.close()
                except Exception:                                    # noqa: BLE001
                    pass

    th = threading.Thread(target=_worker, daemon=True)
    th.start()
    th.join(REQ_HARD_TIMEOUT)
    if th.is_alive():
        # ⚠️ 必须 `close_old=False`：`S.close()` 可能与被卡住的 worker 抢连接池锁而死锁
        # （实测：超时后主线程跟着挂住，日志一条不打）。只换对象，旧会话交给卡住的线程。
        reset_session(close_old=False)
        raise TimeoutError(
            f"硬超时 {REQ_HARD_TIMEOUT}s（工作线程未完成；已换新会话，不看服务端脸色）")
    if "err" in box:
        raise box["err"]
    return box["resp"]
#: 自适应节流：源限流敏感（实测 1.1s 连发 ~6 次即 504、2.5s 连发稳定）。
#: 失败即放大（×1.5，上限 8s），成功后缓慢回收（×0.95，下限 base）——
#: 回填几千页时比"写死 2.5s"更稳，也比"写死 1.1s"少被限流。
RATE = {"base": 2.5, "cur": 2.5}


def throttle(sec: float) -> None:
    wait = sec - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()


def throttle_page() -> None:
    RATE["cur"] = max(RATE["base"], min(8.0, RATE["cur"]))
    throttle(RATE["cur"])


def rate_feedback(ok: bool) -> None:
    RATE["cur"] = (max(RATE["base"], RATE["cur"] * 0.95) if ok
                   else min(8.0, RATE["cur"] * 1.5))


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("公告日更")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


# ---------------------------------------------------------------- 原始层接线
# 2026-10-13 老板指示：**进 DuckLake 的数据必须先落原始层**（源原样字节，见 scripts\v2\原始层.py）。
# 为什么挂在"请求成功处"而不是业务层：原始层要求**每个请求都落**，挂在最靠近 HTTP 的地方
# 最不容易漏、业务逻辑零改动。
#
# 🔴 2026-10-18 **收敛**：本脚本原先自带一份"分页缓冲 → 合并 → 落盘"实现，与加密域
#    `_cryptosrc.py`、`_原始层助手.py`、`研报日更.py` **四份并存、已漂移出 5 处行为差**。
#    现在**落盘骨架只有一份** = `_原始层助手.py`；本脚本只留"接线"（谁在什么时机 feed、
#    用什么 ident、用什么 note 形态）。差异表见该模块 docstring；
#    逐字节对拍夹具（旧实现 vs 现实现）见 `工作区\架构审查_20261018\原始层对拍\对拍原始层.py`。
#
# ⚠️ 落盘失败**不阻断取数**（原始层是新增要求，不该拖垮生产链路）：捕获 → 告警 → 计数
#    `raw_failed`，链路照跑；缺口由门禁判据（质检\原始层质检.py 的 RW-1/RW-3）与凌晨
#    补拉任务（scripts\v2\补拉原始层.py）兜住。
#
# 文件 = `D:/A-data/raw/ann\<YYYY-MM-DD>\ann_<YYYY-MM-DD>.gz`，**一天一份**：
#   · 一天内的全部页（含按 plate 分流的三段扫描）合并成**一个 JSON 数组** `[页1,页2,…]`
#     —— 分页不合并会**互相覆盖、静默丢第一页**（2026-10-13 实测，与加密域同因）；
#   · 名字取**源分组日 `ann_date`**（不是 `pub_date`）—— 与 `ann_master` 的入库日同口径，
#     也与 `原始层规则.py` 的 `ann_{ann_date}*` 对上（见 `ts_parts()` 的口径说明）；
#   · 不带页码：同一天的所有分页本就是一个"请求作用域"的产物，一份更好读、重放时不必
#     自己拼盘（页码信息在 `.meta` 的**逐分片 params** 与 note 的分片布局里）。
RAW_DOMAIN = "ann"
_RAW_STAT = {"files": 0, "chunks": 0, "unchanged": 0, "kept": 0, "failed": 0}

#: 本日（ident=`ann_<日>`）的写入器：**懒建 / 进程内复用** —— `_raw_land` 在 `fetch_page`
#: 深处被调，拿不到写入器对象，只能按 ident 找（见 `_原始层助手.WriterRegistry`）。
#: `note_style="layout"`：本域 note 形态是 `http-bytes xNchunks [标签×数]` —— **逐字节保留**
#: （note 是 `.meta` 的一部分，改形态等于改元数据）。
def _raw_log(msg: str) -> None:
    """原始层告警的日志汇：**缩进在这里加**（`log()` 不做缩进，见 `_原始层助手._print_log` 注释）。

    这样渲染出来的行与收敛前逐字符一致（`  ⚠️ 原始层：…`）—— 与对拍夹具 C4/D3 场景对齐。
    """
    log("  " + msg)


_RAW_W = WriterRegistry(domain=RAW_DOMAIN, note_style="layout", guard=True, log=_raw_log,
                        refuse_hint="（缺页由 --补漏/凌晨补拉重取）")


def _raw_on() -> bool:
    """落盘开关（`ADATA_RAW_LAYER=0` 关闭）：关掉时**不缓冲也不落盘**，取数照常。"""
    return os.environ.get("ADATA_RAW_LAYER", "1").strip().lower() not in (
        "0", "false", "no", "off")


def _raw_ident(day: str) -> str:
    """原始层自然键（**带横线**的 `ann_YYYY-MM-DD`，与 原始层规则.py 的模板同形）。"""
    d = str(day).replace("-", "").strip()
    return f"ann_{d[:4]}-{d[4:6]}-{d[6:8]}"


def _raw_writer(day: str):
    """本日的写入器（懒建）。开关关时也会建出来，但 `feed()`/`flush()` 都是空转 —— 不落盘。"""
    return _RAW_W.get(day=day, ident=_raw_ident(day))


def _raw_land(day: str, r, *, tag: str = "", url: str = "", params: dict | None = None) -> None:
    """把**源返回的原样字节**暂存进缓冲（真正的落盘在作用域退出时）。

    ⚠️ 只在**响应成功且可解析（`r.json()` 已通过）**处调用：源限流时回的是 504 网关的 HTML
      错误页，它不是数据 —— 混进合并数组会让整份 `json.loads` 失败，也违背"原始层 = 源数据原样"。
      （失败页的选择：**不落**。缺的页本来就由 `_fetch_pages` 记进 `gaps` 判 partial，并交给
      `--补漏`/凌晨补拉重取；落一串 HTML 反而会污染唯一的那份原始层。）

    🔴 `url`/`params` **逐页**都给（本页的页码/分区都在里面）⇒ `.meta.chunks` 逐片记真话。
       旧实现只记"该 ident 的**第一个**请求"，于是多页文件的 `.meta.params_last` 撒谎
       （2026-10-18 统一时一并修，见 `_原始层助手` 差异表 #2）。
    """
    if not _raw_on():
        return
    _raw_writer(day).feed(r, tag=tag, url=url, params=params)


def _raw_mark_probe(day: str, start: int) -> None:
    """把刚进缓冲的那一片标成 `probe`（**首页探针**；落盘实现见 `RawWriter.mark_probe`）。

    为什么要标：`_fetch_day` 先用 `fetch_page(day, 1)` 读一次"源声明总量"，随后主扫描
    **会再取一次第 1 页** ⇒ 合并数组里必然出现"同一页两片"（实测 2026-10-12：21 片 = 探针 1 + 主页 20，
    逐片记录数合计 613 而源声明 583，差额就是那重复的第 1 页 30 条）。
    为什么不干脆不落探针片：原始层的口径是"源返回的原样字节"，探针是**真实请求**，缺它才是留白；
    标出来，重放侧按 `announcementId` 去重即可（生产入库 `_fetch_pages` 的 `seen_ids` 就是这么做的）。
    """
    _raw_writer(day).mark_probe(start)


def _raw_flush(day: str) -> dict:
    """把本日攒下的分片**合并成一份**落盘（同 (域,日,ident) 覆盖 = 幂等）。**绝不抛**。

    「只增不减」（fail-closed）与**逐分片元数据**都在 `_原始层助手` 里（本脚本不再自己实现）：
    重跑同一天时若本次拿到的分片比已落盘的少（限流丢页 / 中途失败），**拒绝覆盖**并告警 ——
    原始层是"当前已知的源原样"，不该被更差的一份替换（对照数怎么算见
    `_原始层助手.existing_chunks`：读 `.meta.note` 的 `xNchunks`，不是"数载荷元素"）。
    """
    st = _RAW_W.flush(_raw_ident(day))
    _RAW_STAT["failed"] += int(st.get("failed", 0))
    if st.get("kept"):
        _RAW_STAT["kept"] += 1
        return {"files": 0, "chunks": int(st.get("chunks", 0)), "kept": True}
    if st.get("files"):
        _RAW_STAT["files"] += 1
        _RAW_STAT["chunks"] += int(st.get("chunks", 0))
        if not st.get("new") and not st.get("changed"):
            _RAW_STAT["unchanged"] += 1
    return st


@contextlib.contextmanager
def _raw_scope(day: str):
    """本日的取数作用域：**退出时**才把攒下的分片合并落盘。

    分页必须在作用域退出时才落（否则后页覆盖前页）；异常路径也走 flush（尽力留痕，
    且"只增不减"保证不会把完整的那份弄丢）。flush 自身抛异常也不会影响取数结果。
    """
    try:
        yield
    finally:
        try:
            _raw_flush(day)
        except Exception as e:                                        # noqa: BLE001
            _RAW_STAT["failed"] += 1
            log(f"  ⚠️ 原始层合并落盘失败（{type(e).__name__}: {e}）")


# ---------------------------------------------------------------- 表结构
DDL = {
    "ann_master": """(ann_id VARCHAR, ts_code VARCHAR, sec_code VARCHAR, sec_name VARCHAR,
        ann_date VARCHAR, ann_time VARCHAR, pub_date VARCHAR, ann_ts_ms BIGINT, title VARCHAR,
        short_title VARCHAR,
        column_id VARCHAR, page_column VARCHAR, ann_type VARCHAR, adj_type VARCHAR,
        pdf_url VARCHAR, pdf_size BIGINT, important VARCHAR, src VARCHAR, fetched_at VARCHAR)""",
    "ann_import_log": """(ann_date VARCHAR, src_total BIGINT, n_rows BIGINT, n_pages BIGINT,
        status VARCHAR, first_ok_at VARCHAR, last_try_at VARCHAR, note VARCHAR)""",
    "ann_md_index": """(ann_id VARCHAR, ts_code VARCHAR, ann_date VARCHAR, title VARCHAR,
        md_path VARCHAR, md_bytes BIGINT, sha256 VARCHAR, engine VARCHAR, status VARCHAR,
        error VARCHAR, fetched_at VARCHAR)""",
}
MASTER_COLS = ["ann_id", "ts_code", "sec_code", "sec_name", "ann_date", "ann_time", "pub_date",
               "ann_ts_ms", "title", "short_title", "column_id", "page_column", "ann_type",
               "adj_type", "pdf_url", "pdf_size", "important", "src", "fetched_at"]


def ensure_columns(con, table: str, ddl: str) -> None:
    """幂等补列（DuckLake 支持 ALTER TABLE ADD COLUMN）。

    首次建表用 DDL；已存在的表按 `describe` 差集补列 —— 免得为加一列而重建库，
    也免得旧表缺列时报 "table has N columns but M values were supplied"。
    """
    have = {r[0] for r in con.execute(f"DESCRIBE {table}").fetchall()}
    body = ddl.strip()[1:-1]
    for part in body.split(","):
        name = part.strip().split()[0]
        if name not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {part.strip()}")
            log(f"  {table}: 补列 {name}")


# ---------------------------------------------------------------- 源：全量公告
# 口径层（suffix/clean_title）单一来源 = scripts\v2\公告规则.py，与派生器共用（防口径分裂）
from 公告规则 import clean_title, suffix                         # noqa: E402


def ts_parts(ms) -> tuple:
    """毫秒时间戳 → (时间戳所在日, HH:MM:SS, ms)。

    ⚠️ 该日期只是**上传/发布时刻**的日历日，**不等于公告日期**：实测同一 `seDate` 查询会返回
    上传时刻落在次日 00:0x 的公告（2026-09-30 查询里有 245 条 pub_date=20261001，
    而 10-01 查询不重复返回它们 ⇒ 源按"公告日期"分组、时间戳另有偏移）。
    ⇒ 入库日期一律取**请求日**（`ann_date`），时间戳日单独存 `pub_date` 备查。
    """
    dt = datetime.fromtimestamp(int(ms) / 1000 + 8 * 3600)
    return dt.strftime("%Y%m%d"), dt.strftime("%H:%M:%S"), int(ms)


def fetch_page(day: str, page: int, retries: int = 3, plate: str = ""):
    """拉一页；限流/超时按 BACKOFF 退避重试。返回 (announcements, total, pages)。

    `plate` ∈ {"", "sz", "sh", "bj"}：空=全市场；三值构成**精确分区**（实测 `sz+sh+bj == total`），
    用于绕过"单查询最多 100 页/3000 条"的深度上限（见 `fetch_day`）。

    🔴 2026-10-26（DEF-20261024-07）：请求的**日内外时间片**从模块级 `_SLICE["se"]` 读
    （空 = 整日，与改前逐字节一致）。刻意**不加第 5 个参数**：`落地回归.py` 的 C-1c/C-1i
    会用 4 参签名替换本函数，加参会把回归打红（那条约束比"参数更干净"更重要）。

    🔴 2026-10-27（DEF-20261024-07 收口）：**证券批次**同理从 `_STOCK["v"]` 读（空 = 不按
    证券过滤）。为什么要它：时间片切不动 sz（见模块 docstring 轴③），而 `stock` 多值
    `代码,orgId;…` 是**精确并集** ⇒ 这是唯一结构上"不重不漏"的切分轴（上限 50 只/次）。
    """
    data = {
        "pageNum": str(page), "pageSize": str(PAGE_SIZE), "column": "szse",
        "tabName": "fulltext", "plate": plate, "stock": _STOCK["v"], "searchkey": "", "secid": "",
        "category": "", "trade": "", "seDate": f"{day}~{day}",
        "sortName": "", "sortType": "", "isHLtitle": "true",
    }
    d0 = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    data["seDate"] = _SLICE["se"] or f"{d0}~{d0}"
    for attempt in range(retries + 1):
        throttle_page()
        try:
            r = request_with_watchdog("POST", URL_QUERY, data=data)
            j = r.json()
            # 原始层（2026-10-13）：**成功且可解析**的这一页原样字节入缓冲；
            # 落盘在 `fetch_day` 的作用域退出时（合并成一个 JSON 数组，见 _原始层助手 的说明）。
            _raw_land(day, r, tag=(plate or "all"), url=URL_QUERY, params=data)
            rate_feedback(True)
            return (j.get("announcements") or [], int(j.get("totalAnnouncement") or 0),
                    int(j.get("totalpages") or 1))
        except Exception as e:                                   # noqa: BLE001
            rate_feedback(False)
            if attempt >= retries:
                raise RuntimeError(f"{day} 第 {page} 页拉取失败: {str(e)[:120]}") from e
            wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            log(f"  {day} 第 {page} 页失败({str(e)[:60]})，{wait}s 后重试；"
                f"节流升至 {RATE['cur']:.1f}s")
            time.sleep(wait)
    return [], 0, 1


#: 当前请求的**日内外时间片**（`seDate` 串；空 = 整日）。由 `_fetch_day` 在切片时设置，
#: `fetch_page` 读它拼 `seDate` —— 见 `fetch_page` docstring 里"为什么不加参数"。
_SLICE: dict = {"se": ""}

#: 当前请求的**证券批次**（`stock` 串 = `代码,orgId;代码,orgId`；空 = 不按证券过滤）。
#: 与 `_SLICE` 同一条理由（不加参数 ⇒ 不打破 `落地回归` C-1c/C-1i 的 4 参替换）。
_STOCK: dict = {"v": ""}

#: 父板块 → **精确子板块**分解（入表判据：`Σ子板块声明 == 父板块声明`，五个交易日逐日实测成立）。
#: 🔴 只有"精确分解"才许进来：`shmb` 只覆盖沪市主板（8-28：1,477 / sh 2,236，缺科创板+B股）
#: ⇒ **不在表里**，sh 超限时走证券分批兜底（半截分解会静默丢板块，比不分更坏）。
PLATE_PARTS = {"sz": ("szmb", "szcy")}
#: `stock` 多值上限（2026-10-27 实测：50 只可用、51 只源侧**静默丢弃过滤**返回整板 4,063，
#: 换新会话同样如此 ⇒ 是条数上限，不是字符数上限；949 字符可用、944 字符 51 只却不行）。
SOURCE_MAX_SECS = 50
#: 全市场证券清单（沪深北一张表，6,262 条；`stock` 过滤**必须带 orgId**，只给代码返回 0 条）。
URL_STOCKLIST = "http://www.cninfo.com.cn/new/data/szse_stock.json"
#: 板块 → 6 位代码前缀（`bj` 取"不属于 sz/sh 的那些"：430/83x/87x/920）。
PLATE_PREFIX = {"sz": ("000", "001", "002", "003", "200", "201", "300", "301", "302"),
                "sh": ("600", "601", "603", "605", "688", "689", "900")}


def _se_str(day: str, lo: int, hi: int) -> str:
    """分钟区间 `[lo, hi)` → `seDate` 串（**右端减 1 秒**，保证相邻两片**互不重叠**）。"""
    d0 = f"{day[:4]}-{day[4:6]}-{day[6:]}"

    def hm(m: int) -> str:
        return f"{m // 60:02d}:{m % 60:02d}"

    return f"{d0} {hm(lo)}:00~{d0} {hm(hi - 1)}:59"


def plan_time_slices(probe_total, *, lo: int = 0, hi: int = 1440,
                     cap: int | None = None, first_total: int | None = None,
                     max_depth: int = 4, _depth: int = 0) -> list:
    """把 `[lo, hi)` 分钟区间**递归二分**到每片声明 ≤ `cap`；返回 `[(lo, hi, total)]`（纯逻辑）。

    🔴 2026-10-26（DEF-20261024-07）：按 `plate` 分流后，**单分区仍可能 > 3000 条**
    （实测 sz 在峰值日 3,357~4,063），撞源侧「单查询 100 页/3000 条」硬上限 ⇒ 每天固定
    缺几百~上千条公告（`ann_import_log` 连续 5 个交易日 partial）。
    日内外时间片**实测可用且精确**（2026-10-26 探针，2026-08-28 / sz：
    `00:00:00~12:00:00` 声明 3,848 + `12:00:00~23:59:59` 声明 215 = **4,063 = 整日声明**，
    两片之和逐条相等 ⇒ 切分不重不漏）⇒ 就按时间递归二分，直到每片 ≤ cap。

    `probe_total(lo, hi)` = 取该片**声明条数**（页 1 的 `totalAnnouncement`）；
    `first_total` 可把"已经探过的整段声明数"喂进来，省一次请求。

    🔴 **深度上限 `max_depth`（缺省 4 ⇒ 最多 16 片）是安全阀**：每次探测 = 1 个源请求（2.5s 节流）。
    若源侧根本不理 `seDate`（每片都报同一个大数），无上限的递归会探 1,440 次 ≈ 1 小时、
    还会把本机 IP 送进限流。到深度上限就**原样返回该片**（总量仍 > cap），由调用方对拍发现
    "和 ≠ 整日声明" ⇒ 当天记 partial，如实登记"源侧硬限制"（**不许**当全量）。
    """
    cap = SLICE_MAX_ITEMS if cap is None else cap
    t = first_total if first_total is not None else probe_total(lo, hi)
    if t <= cap or hi - lo <= 1 or _depth >= max_depth:
        return [(lo, hi, t)]
    mid = (lo + hi) // 2
    left = plan_time_slices(probe_total, lo=lo, hi=mid, cap=cap, max_depth=max_depth,
                            _depth=_depth + 1)
    right = plan_time_slices(probe_total, lo=mid, hi=hi, cap=cap, max_depth=max_depth,
                             _depth=_depth + 1)
    return left + right


def _probe_total(day: str, plate: str = "", se: str = "", stock: str = "") -> int:
    """只取"该查询的声明条数"（页 1）。**不改任何取数语义**，只为决定要不要切。"""
    _SLICE["se"] = se
    _STOCK["v"] = stock
    try:
        _, total, _ = fetch_page(day, 1, plate=plate)
        return int(total or 0)
    except Exception as e:                                       # noqa: BLE001
        log(f"  ⚠️ {day}{'/' + plate if plate else ''} 声明量探测失败（{str(e)[:60]}）⇒ 按不切片继续")
        return 0
    finally:
        _SLICE["se"] = ""
        _STOCK["v"] = ""


# ---------------------------------------------------------------- 证券分批（唯一"精确"切分轴）
_STOCKLIST: dict = {"rows": None, "err": ""}


def stock_list() -> list:
    """全市场证券清单 → `[(6位代码, orgId)]`（**进程内缓存**；取不到返回 `[]`，不抛）。

    为什么要它：时间片切不动 sz（见模块 docstring 轴③），而 `stock=代码,orgId;…` 是唯一
    结构上"不重不漏"的切分轴。清单来源 `/new/data/szse_stock.json` 是**全市场**一张表
    （沪深北 6,262 只，含 `orgId`）—— 不要为沪/北另找端点（`sse_stock.json` 实测非 JSON）。
    """
    if _STOCKLIST["rows"] is not None:
        return _STOCKLIST["rows"]
    rows: list = []
    try:
        throttle_page()
        r = request_with_watchdog("GET", URL_STOCKLIST)
        j = r.json() or {}
        for s in (j.get("stockList") or []):
            c = str(s.get("code") or "").strip()
            o = str(s.get("orgId") or "").strip()
            if len(c) == 6 and c.isdigit() and o and o.isalnum():
                rows.append((c, o))
    except Exception as e:                                        # noqa: BLE001
        _STOCKLIST["err"] = f"{type(e).__name__}: {str(e)[:60]}"
        log(f"  ⚠️ 证券清单取不到（{_STOCKLIST['err']}）⇒ 超上限分区退回时间片（残余记 partial）")
    _STOCKLIST["rows"] = rows
    return rows


def plate_codes(plate: str) -> list:
    """该板块的证券清单（按 6 位代码前缀过滤；`bj` = 不属于 sz/sh 的那些）。"""
    allrows = stock_list()
    if not allrows:
        return []
    if plate in PLATE_PREFIX:
        pre = PLATE_PREFIX[plate]
        return [(c, o) for c, o in allrows if c[:3] in pre]
    if plate == "bj":
        pre = PLATE_PREFIX["sz"] + PLATE_PREFIX["sh"]
        return [(c, o) for c, o in allrows if c[:3] not in pre]
    return list(allrows)


def plan_stock_batches(codes: list, *, max_secs: int = SOURCE_MAX_SECS) -> list:
    """证券清单 → 批次（每批 ≤ `max_secs` 只；纯逻辑，不联网）→ `[[(code, orgId), …], …]`。

    🔴 上限是**条数**不是字符数（2026-10-27 实测三次复现）：51 只起源侧**静默丢弃过滤**、
    直接返回整板 ⇒ 那批"看起来取了"其实是无过滤的整板数据。所以调用方**必须**用
    「Σ各批声明 == 父板块声明」对拍，不符就记 partial（`_fetch_plate` 的 `stock_mismatch`）。
    """
    out = []
    for i in range(0, len(codes or []), max(1, int(max_secs))):
        out.append(list(codes[i:i + max(1, int(max_secs))]))
    return out


def stock_param(batch: list) -> str:
    """批次 → 源侧 `stock` 串（`代码,orgId;代码,orgId`）。**只给代码无效**（实测回 0 条）。"""
    return ";".join(f"{c},{o}" for c, o in batch)


def fetch_day(day: str) -> tuple:
    """拉一整天（**原始层作用域在此**：本日全部页退出时合并成一份落盘）。

    取数逻辑见 `_fetch_day`（本函数只多套一层原始层作用域，业务一行未改）。
    """
    with _raw_scope(day):
        return _fetch_day(day)


def _absorb(acc: dict, tag: str, r2: list, sz2: list, dr2: list, gp2: list, sm2: list) -> None:
    """把一次 `_fetch_pages` 的结果并进当天的累加器（页号/短页都带 `tag#` 前缀，免得混）。"""
    acc["rows"] += r2
    acc["sizes"] += sz2
    acc["dropped"] += dr2
    acc["gaps"] += [f"{tag}#{g}" for g in gp2]
    acc["short_mid"] += [f"{tag}#{p}" for p in sm2]


def _fetch_plate(day: str, plate: str, t_day: float, acc: dict) -> None:
    """取一个板块；声明量超源侧单查询上限时**逐级分解**（顺序即代价顺序）。

    ① **子板块**（`PLATE_PARTS`，例如 sz ⇒ szmb+szcy）：最便宜且精确 —— 判据是
       `Σ子板块声明 == 父板块声明` 且每个子板块本身 ≤ 上限；不成立就往下走（绝不半截分解）。
    ② **证券分批**（`stock` 50 只/批）：结构上不重不漏；判据是 `Σ各批声明 == 父板块声明`，
       且每批不得返回"≈父板块总量"（那是源侧静默丢弃过滤的信号 ⇒ 该批数据不可信）。
    ③ **时间片**（历史实现，只作最后残留）：只能捞回带真实时刻的少数条目 —— 见模块 docstring 轴③。
    ④ 都取不到 ⇒ 记 `#mismatch` 标记 ⇒ 当天 partial（**绝不把源侧上限当全量**）。
    """
    p_total = _probe_total(day, plate)
    if p_total <= SLICE_MAX_ITEMS:
        r2, st2, sz2, dr2, gp2, sm2 = _fetch_pages(day, plate, t_day,
                                                  gap_base=len(acc["gaps"]))
        _absorb(acc, plate, r2, sz2, dr2, gp2, sm2)
        acc["parts"].append(f"{plate} {st2}")
        return

    # ① 子板块（精确分解）
    subs = PLATE_PARTS.get(plate)
    if subs:
        s_tot = {p: _probe_total(day, p) for p in subs}
        if sum(s_tot.values()) == p_total and all(t <= SLICE_MAX_ITEMS for t in s_tot.values()):
            for p in subs:
                r2, st2, sz2, dr2, gp2, sm2 = _fetch_pages(day, p, t_day,
                                                          gap_base=len(acc["gaps"]))
                _absorb(acc, p, r2, sz2, dr2, gp2, sm2)
            acc["parts"].append(f"{plate} {p_total}⇒"
                                + "+".join(f"{p}:{s_tot[p]}" for p in subs))
            log(f"  {day}/{plate} 声明 {p_total:,} 条 > 源侧单查询 {SLICE_MAX_ITEMS:,} ⇒ "
                f"按子板块切（{' + '.join(f'{p} {s_tot[p]:,}' for p in subs)} = {p_total:,} ✓）")
            return
        log(f"  {day}/{plate} 子板块分解不成立（Σ{sum(s_tot.values()):,} vs {p_total:,}，"
            f"或仍有子板块 > {SLICE_MAX_ITEMS:,}）⇒ 改按证券分批")

    # ② 证券分批（每批 ≤ 50 只）
    codes = plate_codes(plate)
    if codes:
        batches = plan_stock_batches(codes)
        got_sum, dropped_batches = 0, []
        for b in batches:
            sp = stock_param(b)
            t = _probe_total(day, plate, stock=sp)
            if t >= p_total:
                # 源侧把 `stock` 过滤丢了（实测 51 只即触发）⇒ 这一批拿到的会是整板，
                # 不能当"该批的结果"用；1 次请求就止损，不进 `_fetch_pages`（否则白翻 100 页）。
                dropped_batches.append(f"{b[0][0]}~{b[-1][0]}({t})")
                continue
            _STOCK["v"] = sp
            try:
                r2, st2, sz2, dr2, gp2, sm2 = _fetch_pages(day, plate, t_day,
                                                          gap_base=len(acc["gaps"]))
            finally:
                _STOCK["v"] = ""           # 一定复位：否则后面的批次会用错过滤
            _absorb(acc, plate, r2, sz2, dr2, gp2, sm2)
            got_sum += max(int(st2 or 0), int(t or 0))
        acc["parts"].append(f"{plate} {p_total}⇒证券 {len(batches)} 批")
        log(f"  {day}/{plate} 声明 {p_total:,} 条 > 源侧单查询 {SLICE_MAX_ITEMS:,} ⇒ "
            f"按证券切 {len(batches)} 批（Σ各批声明 {got_sum:,}"
            f"{' = 整板声明 ✓' if got_sum == p_total else ' ≠ 整板声明 ⚠️ 记 partial'}）")
        if got_sum != p_total or dropped_batches:
            acc["gaps"].append(f"{plate}#stock_mismatch")
            if dropped_batches:
                log(f"  ⚠️ {day}/{plate} 有 {len(dropped_batches)} 批的 `stock` 过滤被源侧丢弃"
                    f"（返回整板）：{dropped_batches[:3]} ⇒ 当天记 partial")
        return

    # ③ 时间片（最后残留）
    plan = plan_time_slices(
        lambda lo, hi: _probe_total(day, plate, _se_str(day, lo, hi)),
        first_total=p_total, cap=SLICE_TARGET_ITEMS, max_depth=SLICE_MAX_DEPTH)
    got_sum = 0
    for lo, hi, t in plan:
        _SLICE["se"] = _se_str(day, lo, hi)
        try:
            r2, st2, sz2, dr2, gp2, sm2 = _fetch_pages(day, plate, t_day,
                                                      gap_base=len(acc["gaps"]))
        finally:
            _SLICE["se"] = ""              # 一定复位：否则后面的分区会用错窗口
        _absorb(acc, plate, r2, sz2, dr2, gp2, sm2)
        got_sum += max(int(st2 or 0), int(t or 0))
    acc["parts"].append(f"{plate} {p_total}⇒{len(plan)} 片")
    log(f"  {day}/{plate} 声明 {p_total:,} 条 > 源侧单查询 {SLICE_MAX_ITEMS:,} ⇒ "
        f"按时间片切 {len(plan)} 片（各片声明和 {got_sum:,}"
        f"{' = 整日声明 ✓' if got_sum == p_total else ' ≠ 整日声明 ⚠️ 需人工核'}）")
    # 对拍（缺陷单要求）：切分后各片声明之和必须等于整日声明，否则说明端点语义
    # 不是"左闭右开" ⇒ 可能重/漏，当天按 partial 记账（不许当全量）。
    if got_sum != p_total:
        acc["gaps"].append(f"{plate}#slice_mismatch")


def _repass_needed(n_unique: int, n_dropped: int, src_total: int) -> bool:
    """**纯函数**：单流日是否值得再取一轮（用的是 `judge_status` 的同一个容差）。

    🔴 这不是放宽判据：最终仍由 `judge_status` 按原容差判 ok/partial；本函数只决定
    "要不要为了取全再花一轮请求"。取不满就照旧 partial。
    """
    tol = max(TOL_MIN, int(TOL_RATIO * max(src_total, 0)))
    return (n_unique + n_dropped) < src_total - tol


def _fetch_single_stream(day: str, t_day: float, total0: int) -> tuple:
    """单流日取数：一轮不够就再取一轮，按 ann_id 求并集（**不放宽完整性门**）。

    现场（2026-11-17 17:00，证据 = 快照里那轮的原始层）：53 页 / 1616 条记录 /
    唯一 **1513**，源声明 **1586**；重复 id 103 个 = 探针页 30 + **页边界重排 73**，
    而 73 条唯一项从未被任何一页返回。机制：源侧当天列表在傍晚仍在补录，且大量公告
    共用同一个 `announcementTime`（00:00:00）⇒ 页码翻页时条目会被新插入/同时间戳重排
    "挤过"页边界，单轮既重复又漏。次日 03:42 列表稳定后重取 57 页拿到 1702/1702。

    处理：覆盖不足时**再整轮重取并按 `ann_id` 求并集**，最多 `MAX_FETCH_PASSES` 轮；
    每轮都走 `_fetch_pages`，最终仍交 `judge_status` 的**原容差**判 ok/partial。
    取不满/预算不够/源仍在变 ⇒ 如实判 partial（fail-closed，绝不把没取到的当取到）。
    """
    rows, _st, sizes, dropped, gaps, short_mid = _fetch_pages(day, "", t_day)
    src_total = max(_st, total0)
    n_pages = len(sizes)
    drop_keys = {(d.get("reason"), d.get("code"), d.get("title")) for d in dropped}
    for _pass in range(2, MAX_FETCH_PASSES + 1):
        if not _repass_needed(len(rows), len(drop_keys), src_total):
            break
        est = max(1, n_pages) * (THROTTLE_PAGE + 2.0)
        if time.time() - t_day + est > REPASS_BUDGET:
            log(f"  {day} 覆盖不足但重取预算将尽（已用 {time.time() - t_day:.0f}s，"
                f"预计再需 {est:.0f}s）⇒ 不再重取，按实际覆盖判")
            break
        log(f"  {day} 第 {_pass} 轮重取（源声明 {src_total:,}，已唯一 {len(rows):,}；"
            f"源侧列表仍在增长/同时间戳重排 ⇒ 按 ann_id 求并集）")
        rows2, st2, sizes2, dropped2, gaps2, short2 = _fetch_pages(day, "", t_day)
        before = len(rows)
        seen = {r["ann_id"] for r in rows}
        for r in rows2:
            if r["ann_id"] not in seen:
                seen.add(r["ann_id"])
                rows.append(r)
        for d in dropped2:
            k = (d.get("reason"), d.get("code"), d.get("title"))
            if k not in drop_keys:
                drop_keys.add(k)
                dropped.append(d)
        src_total = max(src_total, st2)
        n_pages = max(n_pages, len(sizes2))
        # 最终判据用**最后一轮**的页大小/缺页/短页：前一轮的缺页可能已被本轮补齐；
        # 反过来，本轮真有缺页就照旧判 partial —— 只保守，不放松。
        sizes, gaps, short_mid = sizes2, gaps2, short2
        if len(rows) == before:
            log(f"  {day} 重取未获得新 ann_id ⇒ 提前停止（源侧可能仍在变/已到上限）")
            break
    return rows, src_total, n_pages, dropped, sizes, gaps, short_mid


def _fetch_day(day: str) -> tuple:
    """拉一整天 → (rows, src_total, n_pages, dropped, page_sizes, gaps, short_mid)。

    dropped = 源里有、但不进库的条目（**必须计数并留痕**，否则"源 722 / 入库 720"
    这类差值会被当成缺口，或反过来掩盖真实的解析丢失）。
    当前只丢两类：非 6 位 A 股代码（港股/基金等）、缺 id/标题的脏行。
    page_sizes = 每页实际条数 —— 用于识别"中间页被截断"（比只看总数更强的判据）。
    gaps = 三次重试后仍失败、被跳过的页（0 也进了 page_sizes ⇒ 整天判 partial）；
           **分流日记成 `"sz#12"` 这样的"分区#页号"字符串**（否则三个分区的页号会混）；
           **切分对拍不符记 `"sz#stock_mismatch"` / `"sz#slice_mismatch"`**（同样判 partial）。
    short_mid = **分区内部**的短页（分区末页天然不满 30，不算 —— 否则分流后天天误报 partial）。

    🔴 **按 `plate` 分流**（2026-10-05 实测加）：接口单查询**最多只服务 100 页/3000 条**
    —— 第 101 页起整页重复返回最后一页。实测 20260825（声明 5,932 条）单查只拿到 3,000 条（51%）。
    `plate ∈ {sz, sh, bj}` 是**精确分区**（实测 `sz+sh+bj == total`，多个大日子逐条相等）。
    🔴 2026-10-27（DEF-20261024-07 收口）：**单分区仍可能 > 3,000**（sz 峰值 4,063）
    ⇒ 交给 `_fetch_plate` 逐级分解（子板块 → 证券分批 → 时间片）；三条轴都失败就记 mismatch
    判 partial。**不许**把"只取到 3,000 条"当成"已取全"。
    """
    t_day = time.time()
    # 首页探针（读"源声明总量"）——只标原始层分片标签，**不改任何取数语义**：
    # ⚠️ 刻意不给 `fetch_page` 加参数（落地回归 C-1c/C-1i 会用 4 参签名替换它，加参会把回归打红）。
    _probe_at = len(_raw_writer(day).shards)
    _, total0, _ = fetch_page(day, 1)                    # 先拿"全量声明"当 src_total 的基准
    _raw_mark_probe(day, _probe_at)
    if total0 <= PLATE_SPLIT_MIN:
        rows, src_total, n_pages, dropped, sizes, gaps, short_mid = _fetch_single_stream(
            day, t_day, total0)
    else:
        acc = {"rows": [], "sizes": [], "dropped": [], "gaps": [], "short_mid": [], "parts": []}
        for plate in ("sz", "sh", "bj"):
            _fetch_plate(day, plate, t_day, acc)
        rows, sizes, dropped = acc["rows"], acc["sizes"], acc["dropped"]
        gaps, short_mid = acc["gaps"], acc["short_mid"]
        src_total = total0
        n_pages = len(sizes)
        log(f"  {day} 声明 {total0:,} 条 > {PLATE_SPLIT_MIN} ⇒ 按 plate 分流"
            f"（{' / '.join(acc['parts'])}）；单查询上限 {SLICE_MAX_ITEMS} 条，"
            f"超限分区已按 子板块→证券分批→时间片 逐级分解，残余缺口由完整性门记录")
    seen, out = set(), []
    for r in rows:
        if r["ann_id"] in seen:
            continue
        seen.add(r["ann_id"])
        out.append(r)
    return out, src_total, n_pages, dropped, sizes, gaps, short_mid


def _fetch_pages(day: str, plate: str, t_day: float, gap_base: int = 0) -> tuple:
    """抓一个 `plate` 分区（`plate=""` = 不分区）的全部页 → (rows, src_total, sizes, dropped, gaps, short_mid)。

    `gap_base` = **本日已在前面的分区里跳过的页数**：缺页上限必须**按天**累计
    （2026-10-06 修：原先按分区判 ⇒ 分流日实际可容忍 3×8 = 24 页缺页，与文档"每天 8 页"不符）。
    """
    rows, dropped, page, sizes, gaps = [], [], 1, [], []
    src_total = 0
    seen_ids: set = set()          # 逐页记 id：**源对越界页会重复返回最后一页的 30 条**（实测）
    max_pages = None               # 由"首页声明的总量"推出的页数上限（**不随 page 增长**）
    while True:
        if time.time() - t_day > DAY_BUDGET:
            raise RuntimeError(f"{day} 单日预算 {DAY_BUDGET}s 用尽（已拉 {page - 1} 页）——"
                               f"源可能正在限流，稍后重跑该窗口即可（幂等）")
        try:
            anns, total, tpages = fetch_page(day, page, plate=plate)
        except Exception as e:                                   # noqa: BLE001
            # 🔴 **页级容错**（2026-10-05 加）：单页三次重试仍失败 ⇒ 记缺页、跳过继续；
            # 旧行为是一页失败**整天丢弃**（大日子跑几十分钟全白费）。
            # 缺页过多（> MAX_GAP_PAGES）仍判整天失败 —— 否则"跳过"会把大半天空表洗成正常。
            gaps.append(page)
            log(f"  {day}{'/' + plate if plate else ''} 第 {page} 页三次重试后仍失败，"
                f"**跳过继续**（累计缺 {len(gaps)} 页）：{str(e)[:70]}")
            if len(gaps) + gap_base > MAX_GAP_PAGES:
                raise RuntimeError(
                    f"{day} 缺页过多（含前序分区共 {len(gaps) + gap_base} 页 > {MAX_GAP_PAGES}）"
                    f"——判整天失败，稍后重跑") from e
            sizes.append(0)                                      # 0 ⇒ 触发"中间页被截断"判据
            page += 1
            continue
        if total:
            # 🔴 不能用"最后一页的 total"覆盖：越界页返回 totalpages=0/total=0（实测），
            # 会把真实总量冲成 0。
            src_total = max(src_total, total)
            if max_pages is None:
                # 上限只由**首页**声明推出（+ PAGE_MARGIN 页余量照顾 totalpages 少算的已知问题），
                # 🔴 旧实现写成 `max(..., page + 1) + 1` —— **上限随页数一起涨、永远触发不了**，
                # 于是整页重复的越界页被无限翻下去（实测 0821 声明 106 页，白翻 900+ 页）。
                # 🔴 2026-12-02（DEF-20261130-01 实测）：余量 2 页不够 —— 11-24 17:41 首页只声明
                #   45 页 / 1,377 条，当日实际 52 页 / 1,544 条 ⇒ 停在 47 页，**静默少 164 条**；
                #   11-27 声明 39 页 / 1,186 条、实际 47 页 / 1,394 条 ⇒ 少 200 条。
                #   源侧声明是"探测那一刻"的索引，白天本就落后于实际条目。余量放到 10 页
                #   （=300 条）；翻页终止仍由「本页不满 30 / 整页皆重复」先兜底，不会无限翻。
                max_pages = max(int(tpages or 0), -(-int(total) // PAGE_SIZE)) + PAGE_MARGIN
        sizes.append(len(anns))
        new_in_page = 0
        for a in anns:
            code = (a.get("secCode") or "").strip()
            title = clean_title(a.get("announcementTitle"))
            aid = str(a.get("announcementId") or "").strip()
            if aid and aid in seen_ids:
                continue                       # 越界页重复返回最后一页 ⇒ 这些是重复项
            if not code or not title or not aid:
                dropped.append({"reason": "缺字段", "title": title[:60], "code": code})
                continue
            if len(code) != 6 or not code.isdigit():
                dropped.append({"reason": "非 6 位 A 股码", "title": title[:60], "code": code})
                continue
            seen_ids.add(aid)
            new_in_page += 1
            d, hm, ms = ts_parts(a.get("announcementTime") or 0)
            rows.append({
                "ann_id": aid, "ts_code": f"{code}.{suffix(code)}", "sec_code": code,
                "sec_name": (a.get("secName") or "").strip(),
                "ann_date": day,                     # 请求日 = 源的公告日期（见 ts_parts 注释）
                "ann_time": hm, "pub_date": d, "ann_ts_ms": ms, "title": title,
                "short_title": clean_title(a.get("shortTitle")), "column_id": a.get("columnId") or "",
                "page_column": a.get("pageColumn") or "", "ann_type": a.get("announcementType") or "",
                "adj_type": a.get("adjunctType") or "", "pdf_url": a.get("adjunctUrl") or "",
                "pdf_size": int(a.get("adjunctSize") or 0),
                "important": str(a.get("important") or ""),
                "src": "cninfo", "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
        # 🔴 翻页终止判据（2026-10-05 两轮实测修正）：
        # ① 源的 `totalpages` 与 `totalAnnouncement` **会不自洽**（实测 07-20：声明 505 条、
        #    totalpages 只给 16，而第 17 页真有 25 条）⇒ 不能只信 totalpages；
        # ② **越界页会重复返回最后一页的 30 条** ⇒ 只按"本页满 30 就继续"会无限翻下去
        #    （实测 0821 声明 106 页却翻了 900+ 页、白烧 39 分钟，还极可能是 504 的诱因）；
        # ⇒ 三条一起判：本页不满 30 / 整页皆重复 / 超过"首页声明推出的页数上限"。
        if not anns or len(anns) < PAGE_SIZE:
            break
        if new_in_page == 0 and page > 1:
            # ⚠️ 两种"整页重复"要分开说（2026-10-06 修）：撞**源侧 100 页上限**时
            # 打印"判定已到尾部"会让人以为拉全了，实际还差 src_total - 3000 条。
            if page > SOURCE_MAX_PAGES:
                lack = max(0, src_total - SOURCE_MAX_PAGES * PAGE_SIZE)
                log(f"  {day}{'/' + plate if plate else ''} 撞**源侧单查询 "
                    f"{SOURCE_MAX_PAGES} 页上限**（声明 {src_total:,} 条，本分区只能取到 "
                    f"{SOURCE_MAX_PAGES * PAGE_SIZE:,} 条，缺 ≈{lack:,}）——残余缺口由完整性门记 partial")
            else:
                log(f"  {day}{'/' + plate if plate else ''} 第 {page} 页整页重复，"
                    f"判定已到尾部（源声明 {src_total:,} 条）")
            break
        if max_pages is not None and page >= max_pages:
            log(f"  {day} 达到按源声明推出的页数上限 {max_pages}（声明 {src_total} 条）")
            break
        if page >= 4000:
            break
        page += 1
    # "中间页被截断"只算**分区内部**的短页：分区末页天然不满 30（分流后每个分区都有自己的尾页），
    # 把它算进去会天天误报 partial（实测 0821 分流后误报第 62/99 页）。
    short_mid = [i + 1 for i, s in enumerate(sizes[:-1]) if s < PAGE_SIZE]
    return rows, src_total, sizes, dropped, gaps, short_mid


# ---------------------------------------------------------------- 写库（窗口幂等）
MAX_GAP_PAGES = 8                   # **单日**允许跳过的页数上限（按天累计，见 _fetch_pages 的 gap_base）
SOURCE_MAX_PAGES = 100              # 🔴 源侧单查询**最多服务 100 页**（=3000 条，实测 2026-10-05）：
                                    # 第 101 页起整页重复返回最后一页 ⇒ 超出的部分拿不到（记 partial）
#: 单查询的**条数**上限（= 100 页 × 30）。超过它的分区/时间片必须继续切，
#: 否则必然固定缺 `声明 − 3000` 条（DEF-20261024-07：8-25~8-29 每天缺 357~1,063 条）。
SLICE_MAX_ITEMS = SOURCE_MAX_PAGES * PAGE_SIZE
#: 🔴 2026-10-27（DEF-20261024-07 收口）：切分的**目标密度**，故意比源侧上限更小。
#: 实测（2026-08-28 / sz）：声明 4,063 按上限 3,000 切 5 片后，入库仍只有 3,220（缺 843 ⇒ 87%）——
#: 源侧 `totalAnnouncement` 是**探测那一刻**的数字，列表接口按页翻时条目还会增（当日仍在补录）
#: ⇒ "声明 ≤ 3000" 不保证"实际取数 ≤ 3000"。留 1/3 余量把这种漂移吃掉。
SLICE_TARGET_ITEMS = 2000
#: 切分递归的深度安全阀（每层 ÷2；6 ⇒ 最多 64 片）。原 4（16 片）在峰值日不够。
SLICE_MAX_DEPTH = 6
PLATE_SPLIT_MIN = 2700              # 声明量超过它 ⇒ 按 plate 分流（单查询 100 页/3000 条上限）
#: 单流日（声明 ≤ PLATE_SPLIT_MIN）**最多取几轮**。源侧当天的列表在傍晚仍在补录，
#: 且大量公告共用同一个 `announcementTime`（00:00:00）⇒ 页码翻页会同时出现"重复 id"
#: 和"从未出现的 id"（2026-11-17 17:00：53 页 / 唯一 1513 / 声明 1586 / 重复 103 =
#: 探针 30 + 页边界重排 73）。再取一轮并按 ann_id 求并集可以补齐；**判据/容差一个字不改**。
MAX_FETCH_PASSES = 3
#: 单流日重取的总耗时上限（秒）：8c 步在日更机械里的超时是 2400s，这里留 600s 余量
#: 给落盘/质检；超过就不再重取，按实际覆盖判 partial（fail-closed）。
REPASS_BUDGET = 1800
TOL_RATIO = 0.002                   # 完整性门容差：仅容忍"取数期间源列表抖动"（撤回/更正）
MIN_BODY_CHARS = 50                 # 正文少于这么多字符 ⇒ 判"无文本层"（扫描件），不记 ok（见 do_markdown）
TOL_MIN = 2                         # 🔴 2026-10-05 修正：此前把"源声明 > 入库"当成**源侧口径差**并放宽到 1%，
                                    #    实际是**我们的翻页 bug** —— 源的 `totalpages` 会少算
                                    #    （实测 07-20：声明 505 条、totalpages 只给 16，而第 17 页真有 25 条），
                                    #    按 totalpages 停就系统性丢尾部。改按"本页是否满 30"翻页后，
                                    #    505/505 精确入库。**容差不该用来盖住真实丢行**。


def judge_status(src_total: int, n_back: int, dropped: list | None = None,
                 gaps: list | None = None, short_mid: list | None = None,
                 page_sizes: list | None = None, has_rows: bool | None = None) -> tuple:
    """完整性门 → `(status, note)`（**纯函数**：不连库、不联网 ⇒ 自检/回归可直接断言）。

    判据顺序（先到先判，前面的更严重）：
      ① 源声明 0 且无行 → ok（非交易日）/ 库内已有行 → partial（源抖动，待重拉自愈）；
      ② `gaps` 非空（含缺页与 `#stock_mismatch`/`#slice_mismatch` 切分对拍标记）→ partial；
      ③ `short_mid` 非空（分区内部短页 = 中间页被截断）→ partial；
      ④ 有声明却解析到 0 行 → fail；
      ⑤ `|源声明 − 入库 − 跳过| ≤ 容差` → ok；否则 partial。
    🔴 容差只给"源侧头计数与列表抖动"（`TOL_RATIO`），**不许用来盖住真实丢行**
    （DEF-20261024-07 的教训：撞源侧 100 页上限时差的 357~1,063 条必须判 partial）。
    """
    dropped = dropped or []
    gaps = gaps or []
    has_rows = bool(n_back) if has_rows is None else has_rows
    if short_mid is None:
        short_mid = [i + 1 for i, s in enumerate((page_sizes or [])[:-1]) if s < PAGE_SIZE]
    diff = src_total - n_back - len(dropped)
    tol = max(TOL_MIN, int(TOL_RATIO * max(src_total, 0)))
    skip_note = ""
    if dropped:
        from collections import Counter
        c = Counter(d["reason"] for d in dropped)
        skip_note = "跳过 " + "、".join(f"{k} {v}" for k, v in c.most_common())
    if src_total == 0 and not n_back:
        return "ok", "源声明 0 条（非交易日/假期）"
    if src_total == 0 and n_back:
        # 🔴 空响应但库里已有行（2026-10-06 加）：**不清旧行**是对的（见 `write_day` 的 `if rows:`），
        # 但不能记 `ok` —— 否则账本出现"源声明 0 条 / 实存 N 行 / ok"这种自相矛盾的行，
        # 而且该日**再也不会被拉取**（`ok` 不进补漏集合）。记 partial ⇒ 下一轮自动重拉自愈。
        return "partial", (f"源返回空（声明 0 条）但库内已有 {n_back} 行 —— 保留既有行、"
                           f"判 partial 待重拉（疑源侧抖动；空响应不清旧数据是刻意设计）")
    if gaps:
        pages = [g for g in gaps if "mismatch" not in str(g)]
        marks = [g for g in gaps if "mismatch" in str(g)]
        msg = []
        if pages:
            msg.append(f"**跳过 {len(pages)} 页**（缺页 {pages[:6]}{'…' if len(pages) > 6 else ''}，"
                       f"三次重试仍失败）")
        if marks:
            msg.append(f"切分对拍不符 {len(marks)} 项（{marks[:4]}）——源侧未按切分返回全部")
        return "partial", ("；".join(msg) + f"——已入库 {n_back} 条，稍后重跑该日自愈")
    if short_mid:
        return "partial", f"中间页被截断（第 {short_mid[:5]} 页不足 {PAGE_SIZE} 条）"
    if not has_rows:
        return "fail", f"源声明 {src_total} 条但解析到 0 条"
    if abs(diff) <= tol:
        return "ok", (f"源声明 {src_total}、入库 {n_back}"
                      + (f"（差 {diff}，源侧头计数与列表不一致，容差 {tol}）" if diff else "")
                      + (f"；{skip_note}" if skip_note else ""))
    return "partial", (f"源声明 {src_total} 条、入库 {n_back} 条、"
                       f"跳过 {len(dropped)} 条（差 {diff}，超容差 {tol}）"
                       + (f"；{skip_note}" if skip_note else ""))


def write_day(con, day: str, rows: list, src_total: int, n_pages: int,
              dropped: list | None = None, page_sizes: list | None = None,
              gaps: list | None = None, short_mid: list | None = None) -> dict:
    import pandas as pd
    dropped = dropped or []
    page_sizes = page_sizes or []
    gaps = gaps or []
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    # 不变量：窗口语义要求「请求日的行只能落在请求日」（ann_date 取请求日，不是时间戳日）
    off = [r["ann_id"] for r in rows if r["ann_date"] != day]
    if off:
        raise RuntimeError(f"{day} 有 {len(off)} 行 ann_date ≠ 请求日（例 {off[:3]}）——"
                           f"窗口语义被破坏，拒绝入库")
    if rows:
        df = pd.DataFrame(rows)[MASTER_COLS]
        con.register("ann_df", df)
        con.execute("BEGIN")
        try:
            # 🔴 写后读回（DEF-20261110-92 E-023）：**提交前**就核对 —— `replace_verified` 先
            #    DELETE、读回必须 0（旧行没删干净即抛），再 INSERT，再读回比对 `expect=len(rows)`；
            #    任何一步不符 ⇒ 抛 ⇒ 下面 except 回滚（半截状态绝不留在库里）。
            #    期望口径 = 本轮取数去重后的行数（窗口语义：一个 ann_date 的行整日由本轮重写）。
            replace_verified(
                con, "ann_master", where="ann_date = ?", where_params=[day],
                insert_sql=(f"INSERT INTO ann_master ({', '.join(MASTER_COLS)}) "
                            f"SELECT {', '.join(MASTER_COLS)} FROM ann_df"),
                expect=len(rows), label=f"公告日更 ann_master {day}")
            con.execute("COMMIT")
        except Exception:
            with contextlib.suppress(Exception):
                con.execute("ROLLBACK")
            raise
        finally:
            con.unregister("ann_df")
        # 提交后再读一次：这是**后到的读者**看到的行数，也是唯一允许写进台账的数；
        # 它与 `len(rows)`（入参）不符即抛 —— 不许拿入参行数冒充实存（本单的病根）。
        n_back = commit_verified(con, "ann_master", where="ann_date = ?", where_params=[day],
                                 expect=len(rows), label=f"公告日更 ann_master 提交后读回 {day}")
    else:
        # `rows=[]`（源当日无公告）：**保持原语义** —— 不 DELETE、不校验，只按现存行数记账
        n_back = con.execute("SELECT COUNT(*) FROM ann_master WHERE ann_date = ?",
                             [day]).fetchone()[0]
    # 判据一：中间页被截断（比"只看总数"更强的信号）；判据二：头计数容差
    # `short_mid` 由取数层给（它知道分区边界）；缺省时按旧的平铺口径算，兼容旧调用/测试。
    status, note = judge_status(src_total, n_back, dropped, gaps, short_mid, page_sizes,
                                has_rows=bool(rows))
    prev = con.execute("SELECT first_ok_at, status FROM ann_import_log WHERE ann_date = ?",
                       [day]).fetchone()
    first_ok = prev[0] if (prev and prev[0] and (prev[1] == "ok" or status != "ok")) else \
        (now if status == "ok" else (prev[0] if prev else None))
    con.execute("DELETE FROM ann_import_log WHERE ann_date = ?", [day])
    con.execute("INSERT INTO ann_import_log VALUES (?,?,?,?,?,?,?,?)",
                [day, src_total, n_back, n_pages, status, first_ok, now, note])
    return {"ann_date": day, "src_total": src_total, "n_rows": n_back, "dropped": len(dropped),
            "n_pages": n_pages, "status": status, "note": note}


# ---------------------------------------------------------------- markdown 层
# 范围规则（MD_KEY/MD_NOISE/md_wanted）单一来源 = scripts\v2\公告规则.py，
# 与 公告质检.py 共用（否则"积压多少"两个脚本会各算一套）。
from 公告规则 import md_wanted                                 # noqa: E402


def _pages_pdfium(pdf_bytes: bytes) -> list:
    r"""pypdfium2（PDFium，Chrome 的 PDF 引擎）逐页抽文本。

    🔴 **引擎选型是实测定的，不是偏好**（2026-10-06，见 `工作区\公告库建设_20261005\`
    的 `_实测_三引擎对比.py` / `_核查_pypdfium2正文质量.py`）：
    在我们自己的半年报（150~230 页/份）上，6 份逐份对比 ——
      · **pypdfium2：0.47s/篇、正文 770,883 字（基准 1.05×）**
      · PyMuPDF：0.20s/篇、728,424 字（0.99×）—— 更快但**抽得更少**，且 **AGPL-3.0**
      · pypdf（原用）：7.12s/篇、733,420 字（1.00×）
    ⇒ 取 pypdfium2：**快 15 倍**、正文更多、许可是 **Apache-2.0/BSD-3**（无 AGPL 传染问题）。
    质量核查：重复病与 pypdf 逐项一致（三连重复 21 vs 21）、无 U+FFFD/控制字符、
    逐页字数一致地高 4~6%（不是某页翻倍 ⇒ 是真内容不是重复）。
    ⚠️ 它输出 **`\r\n`**（pypdf 是 `\n`）⇒ 调用方统一归一化，否则 markdown 会混行尾。
    """
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        out = []
        for i in range(len(pdf)):
            try:
                out.append(pdf[i].get_textpage().get_text_range())
            except Exception:                                    # noqa: BLE001
                out.append("")
        return out
    finally:
        pdf.close()


def _pages_pypdf(pdf_bytes: bytes) -> list:
    """pypdf 逐页抽文本（**回落引擎**：pdfium 不可用或对某份文件失败时用）。"""
    import io

    from pypdf import PdfReader
    rd = PdfReader(io.BytesIO(pdf_bytes))
    out = []
    for pg in rd.pages:
        try:
            out.append(pg.extract_text() or "")
        except Exception:                                        # noqa: BLE001
            out.append("")
    return out


def pdf_to_markdown(pdf_bytes: bytes) -> tuple:
    """PDF → (轻量 markdown, 引擎名)。失败抛异常由调用方记 failed。

    引擎优先级：pypdfium2 → pypdf（回落）。**回落也留痕**（`engine` 列写 `pypdf(回落)`），
    否则"某天开始正文变少"会查不出是引擎换了。
    """
    engine = "pdfium"
    try:
        pages = _pages_pdfium(pdf_bytes)
    except Exception:                                            # noqa: BLE001
        engine = "pypdf(回落)"
        pages = _pages_pypdf(pdf_bytes)
    parts = []
    for i, txt in enumerate(pages, 1):
        txt = (txt or "").replace("\r\n", "\n").replace("\r", "\n")   # pdfium 给的是 CRLF
        txt = re.sub(r"[ \t]+", " ", txt)
        txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
        if txt:
            parts.append(f"<!-- page {i} -->\n\n{txt}")
    return "\n\n".join(parts), engine


class PdfGone(RuntimeError):
    """源侧**不存在**该 PDF（404/410）—— 与"暂时性失败"必须分开记。

    🔴 2026-10-06 实测：3 条 md 长期 `failed`，逐条下载才发现全是 **HTTP 404**
    （多为**资产评估报告**这类被更正版替换/撤回的公告）。旧判据把它们记 `failed` ⇒
    ① 每轮 md 候选都会把它们捞回来重试（永远失败）；
    ② A4 一直报"有失败项，重跑 --md 会重试"，**判据在骗人**（重跑一万次也不会成功）。
    ⇒ 单列 `gone` 状态：不重试、A4 单独计数。
    """


def fetch_pdf(url_rel: str) -> bytes:
    throttle(THROTTLE_PDF)
    r = request_with_watchdog("GET", URL_STATIC + url_rel, timeout=(10, 120))
    if r.status_code in (404, 410):
        raise PdfGone(f"HTTP {r.status_code}（源侧不存在）")
    r.raise_for_status()
    if r.content[:4] != b"%PDF":
        raise RuntimeError(f"非 PDF 响应（{len(r.content)} bytes）")
    return r.content


def md_paths(day: str, ann_id: str) -> tuple:
    d = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    base = MD_ROOT / day[:4] / d
    return base, base / f"{ann_id}.md"


def _yq(s) -> str:
    """YAML 标量：一律单引号包裹，内部单引号翻倍。

    🔴 为什么必须（2026-10-05）：公告标题里常见**半角冒号**（"…公告: 关于…"）与书名号、
    引号 —— 裸写进 front-matter 会让 YAML 解析失败（`mapping values are not allowed here`），
    而 front-matter 正是"AI 读公告"的入口，坏了等于整个 md 层不可用且**不报错**。
    单引号标量里除单引号外一切字符都是字面量，最稳。
    """
    return "'" + str("" if s is None else s).replace("'", "''").replace("\n", " ") + "'"


def write_md_file(day: str, row: dict, body: str, engine: str, empty: bool = False) -> tuple:
    """原子写 markdown（.tmp → os.replace）。返回 (path, bytes, sha256)。

    `empty=True` = PDF **无文本层**（扫描件）—— 仍落盘（front-matter 是有效元数据），
    但正文位写明原因，免得读者以为"这公告没内容"。
    """
    base, path = md_paths(day, row["ann_id"])
    base.mkdir(parents=True, exist_ok=True)
    fm = [
        "---",
        f"ann_id: {_yq(row['ann_id'])}",
        f"ts_code: {_yq(row['ts_code'])}",
        f"sec_name: {_yq(row['sec_name'])}",
        f"ann_date: {_yq(day)}",
        f"ann_time: {_yq(row['ann_time'])}",
        f"title: {_yq(row['title'])}",
        f"pdf_url: {_yq(URL_STATIC + row['pdf_url'])}",
        f"engine: {_yq(engine)}",
        f"fetched_at: {_yq(time.strftime('%Y-%m-%d %H:%M:%S'))}",
        "---",
        "",
        f"# {row['title']}",
        "",
        f"> {row['sec_name']}（{row['ts_code']}）｜{day} {row['ann_time']}｜"
        f"原始公告：{URL_STATIC}{row['pdf_url']}",
        "",
        body.strip() or ("（**扫描件/无文本层**：该 PDF 不含可抽取文本，需要 OCR 才能补全正文 —— "
                         "元数据与 front-matter 仍然有效）" if empty else "（正文抽取为空）"),
        "",
    ]
    data = "\n".join(fm).encode("utf-8")
    tmp = Path(str(path) + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return path, len(data), hashlib.sha256(data).hexdigest()


def build_index(day: str, rows: list, md_status: dict) -> str:
    """当日 _index.md —— AI 读一天公告的入口。"""
    base = MD_ROOT / day[:4] / f"{day[:4]}-{day[4:6]}-{day[6:]}"
    base.mkdir(parents=True, exist_ok=True)
    lines = [f"# {day[:4]}-{day[4:6]}-{day[6:]} 公告索引（{len(rows)} 条）", "",
             "| 时间 | 代码 | 名称 | 标题 | markdown |", "|:--|:--|:--|:--|:--|"]
    n_md = 0
    n_empty = 0
    for r in sorted(rows, key=lambda x: (x["ann_time"] or "", x["sec_code"])):
        st = md_status.get(r["ann_id"])
        if st == "ok":
            link = f"[{r['ann_id']}]({r['ann_id']}.md)"
            n_md += 1
        elif st == "empty":
            link = f"[扫描件]({r['ann_id']}.md)"      # 无文本层：文件在（含 front-matter），正文需 OCR
            n_empty += 1
        elif st == "failed":
            link = "抽取失败"
        else:
            link = "—"
        title = r["title"].replace("|", "\\|")
        name = (r["sec_name"] or "").replace("|", "\\|")     # 公司名也可能带竖线，破了表格就白搭
        lines.append(f"| {r['ann_time']} | {r['sec_code']} | {name} | {title} | {link} |")
    lines += ["", f"markdown 已生成 {n_md} / 共 {len(rows)} 条"
              + (f"；另有 **{n_empty} 条扫描件**（无文本层，需 OCR）" if n_empty else "")
              + "。",
              "原始 PDF：" + URL_STATIC + "finalpage/<YYYY-MM-DD>/<ann_id>.PDF", ""]
    path = base / "_index.md"
    tmp = Path(str(path) + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)
    return str(path)


def _md_status_map(con, days: list) -> dict:
    """窗口内 {ann_id: md 状态}。

    🔴 2026-10-06 修（实测 22/80 天索引被刷空）：`--md-scope none` / `--只索引` 曾传**空 dict**
    给 `build_index` ⇒ 每行 `link="—"`、页脚"已生成 0" —— 而它正是文档推荐的
    "先只元数据回填"路径，跑一次就把**索引里的链接整片刷掉**（md 文件明明在）。
    ⇒ 无论本次是否生成正文，索引都必须按**库里的真实状态**重建。
    """
    if not days:
        return {}
    wl = ",".join("'" + d + "'" for d in days)
    return {r[0]: r[1] for r in con.execute(
        f"SELECT ann_id, status FROM ann_md_index WHERE ann_date IN ({wl})").fetchall()}


def _rebuild_indexes(con, days: list, out: dict) -> None:
    """重建窗口内每天的 `_index.md`（中断也会被调用 —— 见 `do_markdown` 的 finally）。"""
    for d in days:
        cur = con.execute(
            "SELECT ann_id, sec_code, sec_name, ann_time, title "
            "FROM ann_master WHERE ann_date = ? ORDER BY ann_time", [d])
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        st = dict(con.execute(
            "SELECT ann_id, status FROM ann_md_index WHERE ann_date = ?", [d]).fetchall())
        out["index"].append(build_index(d, rows, st))


def do_markdown(con, days: list, scope: str, limit: int) -> dict:
    """为窗口内公告生成 markdown（跳过已 ok 的）；返回统计。"""
    import pandas as pd
    out = {"done": 0, "failed": 0, "empty": 0, "gone": 0, "skipped": 0, "backlog": 0,
           "index": []}
    if scope == "none":
        st_all = _md_status_map(con, days)          # ⚠️ 不能传 {}（会把链接整片刷空）
        for d in days:
            cur = con.execute(
                "SELECT ann_id, sec_code, sec_name, ann_time, title "
                "FROM ann_master WHERE ann_date = ? ORDER BY ann_time", [d])
            cols = [c[0] for c in cur.description]
            out["index"].append(build_index(
                d, [dict(zip(cols, r)) for r in cur.fetchall()], st_all))
        return out
    wl = ",".join(f"'{d}'" for d in days)
    # 🔴 **按新→旧取候选**（2026-10-05）：`--md-limit` 截断时必须先填**最近的公告** ——
    # 用途就是"最近发了什么"，而回填/大批量场景很常见（80 天窗口 × key 范围数千条 ⇒ 一批填不完）。
    # 若按旧→新，积压会全部落在最近的日期上，正是最该先有正文的那批。
    cand = con.execute(f"""
        SELECT m.ann_id, m.ts_code, m.sec_code, m.sec_name, m.ann_date, m.ann_time,
               m.title, m.pdf_url, m.pdf_size
        FROM ann_master m LEFT JOIN ann_md_index i ON m.ann_id = i.ann_id
        WHERE m.ann_date IN ({wl}) AND (i.ann_id IS NULL OR i.status = 'failed')
        ORDER BY m.ann_date DESC, m.ann_time DESC""").fetchdf().to_dict("records")
    # ⚠️ `status='empty'`（扫描件）**故意不重试**：重下同一份 PDF 还是没文本层，白烧配额；
    # 要补的是 OCR 通道，不是重试。
    want = [r for r in cand if md_wanted(r["title"], scope)]
    out["skipped"] = len(cand) - len(want)
    batch = want[:limit]
    out["backlog"] = max(0, len(want) - len(batch))
    log(f"md 候选 {len(want)} 条（窗口内公告 {len(cand)} 条，范围外跳过 {out['skipped']}），"
        f"本次处理 {len(batch)}，积压 {out['backlog']}")
    md_status = {}
    #: `{day: [ann_id…]}` —— 本次写过 `ann_md_index` 的键，供**写后读回**核对（DEF-20261026-32）
    written: dict = {}
    try:
        for i, r in enumerate(batch, 1):
            day, aid = r["ann_date"], r["ann_id"]
            ok, err, engine, is_empty, is_gone = False, "", "", False, False
            try:
                pdf = fetch_pdf(r["pdf_url"])
                body, engine = pdf_to_markdown(pdf)
                # 🔴 **空抽取不能记 ok**（2026-10-05 实测发现的静默洞）：巨潮有**扫描件**公告
                # （实测 66 MB / 129 页半年报，pypdf 逐页返回 0 字符且不抛错）。
                # 旧实现照记 ok ⇒ md 只有 front-matter、正文空，而 A4 只看"文件存在且非空" ⇒ 一路绿灯。
                # 现单列 `empty` 状态（文件仍落盘，正文位写明"需 OCR"），可被 A4/后续 OCR 批量捞出来。
                is_empty = len(body.strip()) < MIN_BODY_CHARS
                path, nbytes, sha = write_md_file(day, r, body, engine, empty=is_empty)
                ok = True
            except Exception as e:                               # noqa: BLE001
                err, nbytes, sha, path = str(e)[:300], 0, "", ""
                is_gone = isinstance(e, PdfGone)
            status = ("gone" if (not ok and is_gone)
                      else "empty" if (ok and is_empty) else ("ok" if ok else "failed"))
            md_status[aid] = status
            if not ok:
                out["failed"] += 1
                if is_gone:
                    out["gone"] = out.get("gone", 0) + 1
            else:
                out["done"] += 1
                if is_empty:
                    out["empty"] = out.get("empty", 0) + 1
            con.execute("DELETE FROM ann_md_index WHERE ann_id = ?", [aid])
            con.execute("INSERT INTO ann_md_index VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        [aid, r["ts_code"], day, r["title"][:200], str(path), nbytes, sha,
                         engine, status, err, time.strftime("%Y-%m-%d %H:%M:%S")])
            written.setdefault(day, []).append(aid)
            if i % 20 == 0 or i == len(batch):
                log(f"  md {i}/{len(batch)}（成功 {out['done']} 失败 {out['failed']}）")
        # 🔴 写后读回（DEF-20261026-32）：`ann_md_index` 是**逐条 DELETE+INSERT**，原先没有任何核对
        # ⇒ 某条 INSERT 静默丢掉时，索引少一行而 `_index.md` 与 A4 都照旧。逐条 count 会是
        # N 次全扫（实测单日可达 2,000 条）⇒ 按日**一次 IN 列表核对**：
        # 该日写过的 ann_id 必须**逐条存在且不重复**（`count(*) == count(DISTINCT) == 条数`）。
        for _d, _ids in written.items():
            _lit = ",".join("'" + str(a).replace("'", "''") + "'" for a in _ids)
            _n, _nd = con.execute(
                f"SELECT count(*), count(DISTINCT ann_id) FROM ann_md_index "
                f"WHERE ann_date = ? AND ann_id IN ({_lit})", [_d]).fetchone()
            if int(_n) != len(_ids) or int(_nd) != len(_ids):
                raise WriteVerifyError(
                    f"ann_md_index 写后读回不符（{_d}）：应存 {len(_ids):,} 条、"
                    f"实存 {int(_n):,} 条（去重后 {int(_nd):,}）—— 逐条 DELETE+INSERT 有丢行/重复，"
                    f"索引与 md 文件会不一致。**拒绝当作成功**")
    finally:
        # 🔴 索引重建放 finally（2026-10-06 修）：原先只在**整批跑完**之后做 ⇒
        # Ctrl-C / 批次被 kill 后，已落盘的 md 在索引里"不存在"（实测 22/80 天的
        # `_index.md` 链接为空，且 md 文件 mtime 普遍晚于索引 mtime）。
        # 放 finally 里，中断也把"AI 读一天的入口"补到当前进度。
        _rebuild_indexes(con, days, out)
    return out


# ---------------------------------------------------------------- 状态
def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {}


def save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(STATE) + ".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE)


def daterange(ws: str, we: str) -> list:
    d0 = datetime.strptime(ws, "%Y%m%d")
    d1 = datetime.strptime(we, "%Y%m%d")
    out, cur = [], d0
    while cur <= d1:
        out.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=1)
    return out


# ---------------------------------------------------------------- dry-run
def dry_run(ws: str, we: str, days: list, md_scope: str, md_limit: int, argv, as_json: bool,
            anchor: str = "") -> int:
    r"""`--dry-run`：**只读**算计划后 rc=0（不拉源、不写 lake、不写原始层、不落任何文件）。

    🔴 短路点：真跑的第一笔写是 `lake_attach(con, "ann", ro=False, create=True)`（建库 + 写挂载）
    之后的 `CREATE TABLE IF NOT EXISTS` / `ensure_columns`，再往后才是取数与
    `INSERT INTO ann_master` / `ann_import_log` / `ann_md_index`、`ann_md\` 正文与原始层 gz 落盘。
    所以本函数**只开只读挂载**（`ro=True`），把"要动哪些日 / 各表现状 / md 积压"一次算清。

    计划数与真跑同源：`--补漏` 的日清单取自同一句 `ann_import_log` 查询；md 候选/积压用
    `do_markdown` 的同一套 `LEFT JOIN ann_md_index` + `md_wanted()` 口径（只读）。
    口径 = `工作区\CLI升级_20261020\dry_run矩阵.md` §4；判据 = `质检\CLI体检.py` 的 W11。
    """
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='4GB'")
    lake_attach(con, "ann", ro=True, use=True)                     # 🔴 只读
    only_md = "--只做md" in argv
    only_index = "--只索引" in argv
    plan = {"lake": "ann", "window": [ws, we], "anchor": anchor, "days": [],
            "mode": ("只做md" if only_md else ("只索引" if only_index else "日更")),
            "md_scope": md_scope, "md_limit": md_limit, "md": {},
            "state_file": str(STATE), "raw_root": "D:/A-data/raw/ann/<YYYY-MM-DD>/ann_<YYYY-MM-DD>.gz"}
    try:
        if "--补漏" in argv:
            days = [r[0] for r in con.execute(
                "SELECT ann_date FROM ann_import_log WHERE status IN ('partial','fail') "
                "ORDER BY ann_date").fetchall() if r[0]]
            plan["days"] = [{"date": d, "reason": "ledger partial/fail"} for d in days]
            plan["window"] = [days[0], days[-1]] if days else [None, None]
        if not only_md:
            for d in days:
                r = con.execute(
                    "SELECT count(*) FROM ann_master WHERE ann_date = ?", [d]).fetchone()[0]
                lg = con.execute(
                    "SELECT status, src_total, n_pages FROM ann_import_log "
                    "WHERE ann_date = ? ORDER BY last_try_at DESC LIMIT 1", [d]).fetchone()
                plan["days"].append({
                    "date": d, "ann_master_rows": int(r),
                    "ledger": None if lg is None else
                    {"status": lg[0], "src_total": lg[1], "n_pages": lg[2]}})
        # md 层计划（--只做md / 日更 / --只索引 都要报）：候选 = 未 ok 的公告，按 md_wanted 过滤
        if md_scope != "none" and days:
            wl = ",".join("'%s'" % d for d in days)
            cand = con.execute(f"""
                SELECT m.ann_id, m.title FROM ann_master m
                LEFT JOIN ann_md_index i ON m.ann_id = i.ann_id
                WHERE m.ann_date IN ({wl}) AND (i.ann_id IS NULL OR i.status = 'failed')""").fetchall()
            want = [c for c in cand if md_wanted(c[1], md_scope)]
            plan["md"] = {"candidates": len(cand), "wanted": len(want),
                          "process": min(len(want), md_limit),
                          "backlog": max(0, len(want) - md_limit),
                          "skipped_by_scope": len(cand) - len(want)}
        elif md_scope == "none":
            plan["md"] = {"index_only": True}
    finally:
        con.close()

    if as_json:
        env = {"schema": 1, "ok": True, "command": "公告日更 --dry-run",
               "data": dict(plan, dry_run=True)}
        print(json.dumps(env, default=str, ensure_ascii=False), flush=True)
        return 0
    print("== 公告日更 --dry-run（只出计划：不拉源 / 不写库 / 不写原始层 / 不落文件）==")
    print("  目标库：ann（本次只读挂载；真跑是 ro=False 建库写挂载 + USE ann）")
    print("  模式：%s ｜ 窗口 %s~%s ｜ %d 天%s"
          % (plan["mode"], plan["window"][0], plan["window"][1], len(plan["days"]),
             f"（锚 {anchor}）" if anchor else ""))
    if "--补漏" in argv and not plan["days"]:
        print("  --补漏：账本无 partial/fail，真跑会直接 rc=0（不拉源、不写库）")
        print("  不写：ann_master / ann_import_log / ann_md_index；不落任何文件")
        return 0
    if not only_md:
        print("  取数（真跑）：GET 巨潮公告全量接口 ×每天 ceil(源总量/30) 页 → 解析入库")
        _bad = [x for x in plan["days"]
                if x.get("ledger") and x["ledger"]["status"] != "ok"]
        for x in plan["days"][:12]:
            lg = x.get("ledger")
            print("    %s：ann_master 现有 %5d 行 ｜ 账本 %s"
                  % (x["date"], x.get("ann_master_rows", 0),
                     "（无记录）" if lg is None else
                     "%s（源声明 %s / %s 页）" % (lg["status"], lg["src_total"], lg["n_pages"])))
        if len(plan["days"]) > 12:
            print("    …（共 %d 天，只列前 12）" % len(plan["days"]))
        print("  写库（真跑）：每日 ann_master「先 DELETE 当日 → INSERT」(行数=源声明总量，"
              "真跑才知道) + ann_import_log 1 行/日（完整性门）")
        if _bad:
            print("  ⚠ 账本里 %d 天当前非 ok：%s（真跑会重拉覆盖）"
                  % (len(_bad), "、".join(x["date"] for x in _bad[:8])))
    md = plan["md"]
    if md.get("index_only"):
        print("  正文层：--md-scope none ⇒ 只重建 ann_md\\<年>\\<日>\\_index.md，不下载正文")
    elif md:
        print("  正文层（真跑）：候选 %d 条（未 ok）→ 范围(%s)命中 %d 条 → 本次处理 %d 条、积压 %d 条"
              % (md["candidates"], md_scope, md["wanted"], md["process"], md["backlog"]))
        print("            每篇：GET PDF → markdown → ann_md\\<YYYY>\\<日期>\\<ann_id>.md（原子写）"
              " + ann_md_index DELETE+INSERT 1 行")
    print("  原始层（真跑）：%s（一天一份，当日全部页合并成 JSON 数组）" % plan["raw_root"])
    print("  状态文件（真跑）：%s → last_success = max(旧, %s) + append history"
          % (plan["state_file"], we))
    print("  不写：本次不拉源、不写三张表、不落 ann_md/原始层/状态文件、不触发 notify_backup")
    return 0


# ---------------------------------------------------------------- 主流程
def _self_test() -> int:
    """时间片切分的**离线自证**（2026-10-26，DEF-20261024-07；不联网、不连库、秒级）。

    钉住三件事（都能变红）：
      ① `_se_str` 相邻两片**不重叠**（右端减 1 秒）：`00:00:00~11:59:59` + `12:00:00~23:59:59`；
      ② `plan_time_slices` 在"整日超上限、但切开就够"的真实形态下**必须切成多片**，
         且各片声明之和 == 整日声明（切分不重不漏）；
      ③ **超不动就如实返回**（每分钟仍 > 上限 ⇒ 返回原子分片），不许把它当"已切好"静默通过。
    """
    checks = []

    def ck(name, cond, det=""):
        checks.append((name, bool(cond), det))

    a = _se_str("20260828", 0, 720)
    b = _se_str("20260828", 720, 1440)
    ck("① 时间片两端格式与**不重叠**（右端 −1 秒）",
       a == "2026-08-28 00:00:00~2026-08-28 11:59:59"
       and b == "2026-08-28 12:00:00~2026-08-28 23:59:59", f"{a} | {b}")

    # ② 纯逻辑形态：`plan_time_slices` 必须"能切就切、切开之和 == 整段"
    #    ⚠️ 2026-10-27 更正：**这条不是"真实形态"**。真实源侧绝大多数公告的
    #    `announcementTime` 是当日 00:00:00（源按日分组）⇒ 起点 00:00 的切片原样返回整块，
    #    时间片在真实数据上切不动（8-28/sz 切 5 片与 7 片入库都只有 3,220）。
    #    这条只证明"若探针返回的声明量能可加地降下来，递归二分是对的"。
    _edges = [0, 240, 720, 1440]          # 00:00 / 04:00 / 12:00 / 24:00
    _dens = [3.0, 0.5, 0.1]               # 条/分钟（可加的模拟源）

    def _cum(minute: int) -> float:
        tot = 0.0
        for _i, (_a, _b) in enumerate(zip(_edges, _edges[1:])):
            if minute <= _a:
                break
            tot += _dens[_i] * (min(minute, _b) - _a)
        return tot

    _scale = 4063 / _cum(1440)

    def probe_real(lo, hi):
        return int(round(_cum(hi) * _scale)) - int(round(_cum(lo) * _scale))

    plan = plan_time_slices(probe_real, first_total=4063)
    total_sum = sum(t for _lo, _hi, t in plan)
    ck("② 超上限 ⇒ 切多片，且各片声明之和 == 整日声明（不重不漏）",
       len(plan) >= 2 and total_sum == 4063 and all(t <= SLICE_MAX_ITEMS for _l, _h, t in plan),
       f"{len(plan)} 片 / 和 {total_sum}：" + " ".join(f"{l}-{h}:{t}" for l, h, t in plan))

    # 正例：本来就 ≤ 上限 ⇒ 不许切（多切 = 白白多请求 + 多写原始层分片）
    plan_ok = plan_time_slices(lambda lo, hi: 100, first_total=100)
    ck("②b 声明 ≤ 上限 ⇒ 不切（1 片，行为与改前一致）",
       len(plan_ok) == 1 and plan_ok[0] == (0, 1440, 100), str(plan_ok))

    # ③ 负例：每分钟都超上限（源侧不理 seDate / 真硬限制）⇒ **深度上限**截住，且如实返回
    #    （各片仍 > 上限 ⇒ 调用方对拍发现"和 ≠ 整日"⇒ 当天记 partial；不许静默当全量）
    _probes = []

    def probe_bad(lo, hi):
        _probes.append((lo, hi))
        return 5000

    plan_bad = plan_time_slices(probe_bad, first_total=5000)
    ck("③ 切到深度上限仍超上限 ⇒ 如实返回（≤16 片、各片仍 > 上限；探测次数有上限，不刷爆源侧）",
       len(plan_bad) <= 16 and len(_probes) <= 31
       and all(t > SLICE_MAX_ITEMS for _l, _h, t in plan_bad),
       f"{len(plan_bad)} 片 / 探测 {len(_probes)} 次（深度 4 ⇒ 最多 31 次 ≈ 78s，且到点即停）")

    # ④ 证券分批（纯逻辑）
    _codes = [(f"{900000 + i:06d}", f"o{i}") for i in range(120)]
    _bs = plan_stock_batches(_codes)
    ck("④ plan_stock_batches：每批 ≤ 50 只、并集 == 输入（不重不漏、顺序不变）",
       len(_bs) == 3 and all(len(x) <= SOURCE_MAX_SECS for x in _bs)
       and [c for x in _bs for c in x] == _codes, f"{len(_bs)} 批 / 各 {[len(x) for x in _bs]}")
    ck("④b `stock` 串形态 = `代码,orgId;代码,orgId`（只给代码源侧回 0 条，实测）",
       stock_param([("000001", "gssz0000001"), ("300322", "9900022168")])
       == "000001,gssz0000001;300322,9900022168", stock_param(_bs[0])[:44] + "…")

    # ⑤ / ⑥ / ⑦ 端到端桩源：**复刻 2026-08-28 的真实形态**（整日 6,537 = sz 4,063（= szmb 1,811 +
    #    szcy 2,252）+ sh 2,236 + bj 238；单查询最多服务 100 页 = 3,000 条，越界页整页重复最后一页）。
    #    开关用于造负例：源侧不认子板块 / 丢弃 `stock` 过滤。
    class _Stub:
        def __init__(self, parts, honor_parts=True, honor_stock=True):
            self.honor_parts, self.honor_stock = honor_parts, honor_stock
            self.recs, n = [], 0
            for grp, cnt in parts.items():
                for i in range(cnt):
                    n += 1
                    self.recs.append({
                        "announcementId": f"{n:08d}",
                        "secCode": f"{900000 + (i % 120):06d}",
                        "secName": f"桩{grp}{i}",
                        "announcementTitle": f"{grp} 桩公告 {n}",
                        "announcementTime": 1787875200000,   # 2026-08-28 00:00:00 (+08)
                        "_grp": grp,
                    })
            self.calls = 0
            self.total = len(self.recs)

        def _match(self, plate, stock):
            rows = self.recs
            if plate in ("sz", "sh", "bj"):
                rows = [r for r in rows if r["_grp"] == plate or
                        (plate == "sz" and r["_grp"] in ("szmb", "szcy"))]
            elif plate in ("szmb", "szcy"):
                if self.honor_parts:
                    rows = [r for r in rows if r["_grp"] == plate]
                else:
                    # 源侧不认该值 ⇒ 直接回整块 sz（真源对未知 plate 值就是"不过滤"）
                    rows = [r for r in rows if r["_grp"] in ("szmb", "szcy")]
            if stock:
                codes = {p.split(",")[0] for p in stock.split(";") if "," in p}
                if self.honor_stock and len(codes) <= SOURCE_MAX_SECS:
                    rows = [r for r in rows if r["secCode"] in codes]
                # 否则：**静默丢弃过滤**（实测 51 只即如此）⇒ 返回整块
            return rows

        def fetch_page(self, day, page, retries=3, plate=""):
            self.calls += 1
            rows = self._match(plate, _STOCK["v"])
            total = len(rows)
            if page <= SOURCE_MAX_PAGES:
                page_rows = rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
            else:                                   # 越界页：整页重复最后一页（真源行为）
                pages = max(1, min(SOURCE_MAX_PAGES, -(-total // PAGE_SIZE)))
                page_rows = rows[(pages - 1) * PAGE_SIZE: pages * PAGE_SIZE]
            return [dict(r) for r in page_rows], total, (-(-total // PAGE_SIZE)) if total else 0

    _orig = {k: globals()[k] for k in ("fetch_page", "plate_codes", "_raw_land",
                                       "_raw_mark_probe", "_raw_writer")}

    class _NoRaw:
        shards: list = []

    def _run_stub(stub):
        globals()["fetch_page"] = stub.fetch_page
        globals()["plate_codes"] = lambda plate: _codes if plate in ("sz", "sh", "bj") else []
        globals()["_raw_land"] = lambda *a, **k: None
        globals()["_raw_mark_probe"] = lambda *a, **k: None
        globals()["_raw_writer"] = lambda day: _NoRaw()
        try:
            return _fetch_day("20260828")
        finally:
            for k, v in _orig.items():
                globals()[k] = v

    class _GrowStub:
        """复刻 2026-11-17 17:00 的源侧形态：**翻页期间列表继续增长**，新公告插到最前，
        且所有条目共用同一个 `announcementTime`（00:00:00）⇒ 页码翻页会同时产生
        "跨页重复 id"和"从未出现的 id"。增长在 `grow_calls` 次请求后停止（列表稳定）。
        """

        def __init__(self, base=400, grow=10, grow_calls=20):
            self.calls, self.grow, self.grow_calls = 0, grow, grow_calls
            self.recs, self.n = [], 0
            self._prepend(base)
            self.total = len(self.recs)

        def _prepend(self, k):
            new = []
            for _ in range(k):
                self.n += 1
                new.append({
                    "announcementId": f"{self.n:08d}",
                    "secCode": f"{900000 + (self.n % 120):06d}",
                    "secName": f"增长桩{self.n}",
                    "announcementTitle": f"增长桩公告 {self.n}",
                    "announcementTime": 1787875200000,   # 同一时间戳：同时间戳重排的温床
                    "_grp": "szmb",
                })
            self.recs = new + self.recs

        def fetch_page(self, day, page, retries=3, plate=""):
            self.calls += 1
            if self.calls <= self.grow_calls:
                self._prepend(self.grow)
            self.total = len(self.recs)
            rows = self.recs
            total = len(rows)
            page_rows = rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
            return [dict(r) for r in page_rows], total, (-(-total // PAGE_SIZE)) if total else 0

    def _run_grow_stub(stub, full=True):
        globals()["fetch_page"] = stub.fetch_page
        globals()["_raw_land"] = lambda *a, **k: None
        globals()["_raw_mark_probe"] = lambda *a, **k: None
        globals()["_raw_writer"] = lambda day: _NoRaw()
        try:
            if full:
                return _fetch_day("20260828")
            # 改前对照：与 `_fetch_day` 一样先打首页探针，然后**只跑一轮** `_fetch_pages`
            stub.fetch_page("20260828", 1)
            return _fetch_pages("20260828", "", time.time())
        finally:
            for k, v in _orig.items():
                globals()[k] = v

    _REAL = {"szmb": 1811, "szcy": 2252, "sh": 2236, "bj": 238}

    # ⑤ 正例（子板块轴）：必须把整日 6,537 条**全部**取回，且完整性门判 ok
    st = _Stub(_REAL)
    rows, src_total, _npg, dropped, sizes, gaps, short_mid = _run_stub(st)
    stat, note = judge_status(src_total, len(rows), dropped, gaps, short_mid, sizes,
                              has_rows=bool(rows))
    ck("⑤ 桩源（整日 6,537，sz 4,063 超 3,000 上限）⇒ 按子板块切后**入库 == 源声明**、判 ok",
       st.total == 6537 and len(rows) == st.total and src_total == 6537 and stat == "ok" and not gaps,
       f"入库 {len(rows)} / 声明 {src_total} / {stat} / 请求 {st.calls} 次")

    # ⑥ 正例（证券轴兜底）：源侧**不认 szmb/szcy** ⇒ 必须退回证券分批，仍取全、判 ok
    st2 = _Stub(_REAL, honor_parts=False)
    rows2, src2, _np2, dr2, sz2_, gp2, sm2_ = _run_stub(st2)
    stat2, _n2 = judge_status(src2, len(rows2), dr2, gp2, sm2_, sz2_, has_rows=bool(rows2))
    ck("⑥ 源侧不认子板块 ⇒ 证券分批（50 只/批）兜底，仍取全 6,537、判 ok",
       len(rows2) == st2.total and stat2 == "ok" and not gp2,
       f"入库 {len(rows2)} / 声明 {src2} / {stat2} / 请求 {st2.calls} 次")

    # ⑦ 负例（判据必须变红）：源侧把子板块与 `stock` 过滤**全都丢弃**（= 真硬限制）
    #    桩声明 6,337、单查询只服务 3,000 ⇒ **必须判 partial**，绝不许把源侧上限当全量。
    st3 = _Stub({"szmb": 1650, "szcy": 2200, "sh": 2250, "bj": 237},
                honor_parts=False, honor_stock=False)
    rows3, src3, _np3, dr3, sz3, gp3, sm3 = _run_stub(st3)
    stat3, note3 = judge_status(src3, len(rows3), dr3, gp3, sm3, sz3, has_rows=bool(rows3))
    ck("⑦ 负例：源侧丢弃全部切分（声明 6,337、单查询只 3,000）⇒ **必须 partial**（不许当全量）",
       stat3 == "partial" and len(rows3) < src3,
       f"入库 {len(rows3)} / 声明 {src3} / {stat3} / {note3[:60]}")
    ck("⑦b 负例留痕：partial 的理由里必须出现 `mismatch`（切分对拍不符），不能只有'缺页'",
       any("mismatch" in str(g) for g in gp3), f"gaps = {gp3[:4]}")

    # ⑦c 头计数判据本身（**独立于 gaps**）：容差只有 0.2%（+2 条），不许把 3,000 当 6,337 的全量
    _ok_stat = judge_status(6337, 6337, [], [], [])[0]
    _bad_stat = judge_status(6337, 3000, [], [], [])[0]
    ck("⑦c 头计数判据：入库 3,000 / 声明 6,337 ⇒ partial；入库 == 声明 ⇒ ok",
       _bad_stat == "partial" and _ok_stat == "ok", f"{_bad_stat} / {_ok_stat}")

    # ⑦d~⑦f 翻页竞态（2026-11-17 现场，2026-11-18 修）：
    #   源侧列表在翻页期间继续增长（新条目插到最前）+ 大量条目共用 00:00:00
    #   ⇒ 单轮页码翻页会同时出现跨页重复和漏项（真实现场：53 页 / 唯一 1513 /
    #   声明 1586 / 重复 103 = 探针 30 + 页边界重排 73）。负例化身：把
    #   `_fetch_single_stream` 的重取循环删掉 ⇒ ⑦e 立刻 FAIL（回到单轮 1513 形态）。
    st4 = _GrowStub()
    single4 = _run_grow_stub(st4, full=False)       # 同一桩源重置后的“改前单轮”对照
    _single_rows, _single_total = single4[0], single4[1]
    ck(f"⑦d 翻页期间列表增长 ⇒ **单轮**会漏（唯一 {len(_single_rows)} / 最终 {st4.total}；"
       f"差 > 容差）", st4.total - len(_single_rows) > 3,
       f"单轮唯一 {len(_single_rows)} / 源最终 {st4.total} / 单轮声明 {_single_total}")

    st5 = _GrowStub()
    rows5, src5, np5, dr5, sz5, gp5, sm5 = _run_grow_stub(st5, full=True)
    stat5, note5 = judge_status(src5, len(rows5), dr5, gp5, sm5, sz5, has_rows=bool(rows5))
    ck(f"⑦e 同一形态下 `_fetch_day` **重取并集** ⇒ 入库 == 源声明、判 ok"
       f"（入库 {len(rows5)} / 声明 {src5} / {stat5}）",
       len(rows5) == st5.total and src5 == st5.total and stat5 == "ok",
       f"{len(rows5)}/{st5.total}，{stat5}，请求 {st5.calls} 次，页 {np5}")
    ck("⑦f 重取仍有界：请求数不超过 3 轮（不许把源侧当无限重试）",
       st5.calls <= MAX_FETCH_PASSES * (st5.total // PAGE_SIZE + 3),
       f"请求 {st5.calls} 次 / 上限 {MAX_FETCH_PASSES * (st5.total // PAGE_SIZE + 3)}")

    bad = [c for c in checks if not c[1]]
    print(f"【公告日更 切分自检】{len(checks)} 项")
    for name, okv, det in checks:
        print(("  ✓ " if okv else "  ✗ ") + f"{name}｜{det}")
    print(f"结论：{'全部通过' if not bad else 'FAIL ' + str(len(bad))}")
    return 0 if not bad else 1


def main() -> int:
    # 诊断开关：`AD_ANN_DEBUG=1` 时每 60s 把所有线程栈打进 stderr（默认不启用，零开销）。
    # 用途：挂死类问题靠"读数冻结"只能猜到"卡在网络"，猜不出**卡在哪一行/哪个线程**
    # （2026-10-05 为此连猜三轮，最后靠它定位）。
    if os.environ.get("AD_ANN_DEBUG"):
        import faulthandler
        import threading as _thr
        faulthandler.dump_traceback_later(60, repeat=True, exit=False)

        def _diag() -> None:
            while True:
                try:
                    print(f"[diag] now={time.time():.1f} _last={_last[0]:.1f} "
                          f"delta={time.time() - _last[0]:.1f}s RATE={RATE} "
                          f"threads={_thr.active_count()}", flush=True)
                except Exception:                                # noqa: BLE001
                    pass
                time.sleep(60)

        _thr.Thread(target=_diag, daemon=True).start()
    import duckdb
    argv = sys.argv
    as_json = "--json" in argv

    if "--self-test" in argv:                       # 2026-10-26：时间片切分自证（不联网、不连库）
        return _self_test()

    def emit(ok, data=None, code="", msg=""):
        if as_json:
            # 2026-12-01（DEF-20261110-37）：走共享层正本。成功路径逐字节一致
            # （`{schema,ok,command,data}`、ensure_ascii=False）；失败路径按契约 §1.A
            # 多出扁平 `code`/`msg`（旧形态只有 `error{code,message}`）。
            from _cli import emit_envelope                          # noqa: PLC0415
            emit_envelope("公告日更", ok, data=data, code=code, msg=msg)

    def val(flag, default=None):
        return argv[argv.index(flag) + 1] if flag in argv else default

    md_scope = val("--md-scope", "key")
    if md_scope not in ("key", "all", "none"):
        log(f"bad_args: --md-scope 只接受 key|all|none（收到 {md_scope}）")
        emit(False, code="bad_args", msg=f"--md-scope {md_scope}")
        return 2
    # 🔴 数值参数必须校验并 rc=2（2026-10-06 修）：裸 `int()/float()` 抛未捕获异常 ⇒ rc=1，
    # 而调用方（无人值守链/门禁）把 rc=1 当"有日 partial/fail"处理 ⇒ **参数写错会被当成
    # 数据有瑕疵继续往下走**。参数错就该 bad_args=2 立刻停。
    raw_limit = val("--md-limit", "300")
    try:
        md_limit = int(raw_limit)
    except (TypeError, ValueError):
        log(f"bad_args: --md-limit 需整数（收到 {raw_limit!r}）")
        emit(False, code="bad_args", msg=f"--md-limit {raw_limit!r}")
        return 2
    if md_limit < 0:
        log(f"bad_args: --md-limit 不能为负（收到 {md_limit}）—— 负数会静默少下最后一条")
        emit(False, code="bad_args", msg="--md-limit < 0")
        return 2
    only_index = "--只索引" in argv
    if val("--间隔"):
        raw_gap = val("--间隔")
        try:
            gap = float(raw_gap)
        except (TypeError, ValueError):
            log(f"bad_args: --间隔 需数值（收到 {raw_gap!r}）")
            emit(False, code="bad_args", msg=f"--间隔 {raw_gap!r}")
            return 2
        if not 0.5 <= gap <= 60:
            log(f"bad_args: --间隔 需在 [0.5, 60] 秒（收到 {gap}）—— "
                f"过小会把本机 IP 直接送进源侧限流")
            emit(False, code="bad_args", msg=f"--间隔 {gap} 超范围")
            return 2
        RATE["base"] = RATE["cur"] = gap

    ws_given, we_given = val("--起"), val("--止")      # `--补漏` 无视它们，但要如实告知（见下）
    # 🔴 **日期格式先规范化 + 校验**（2026-10-13 修）：原先直接拿原值去 `daterange`，
    # 传带横线的 `2026-10-12` 会在 `datetime.strptime(..., "%Y%m%d")` 抛 ValueError
    # ⇒ **rc=1（业务失败）而不是 rc=2（bad_args）**，把"参数写错"伪装成"业务出错"，
    # 使用者会去查数据而不是查参数。现在统一：横线/无横线都接受，其余显式 bad_args。
    def _norm_date(v: str | None, flag: str) -> str | None:
        if v is None:
            return None
        s = str(v).strip().replace("-", "").replace("/", "")
        if len(s) != 8 or not s.isdigit():
            raise ValueError(f"{flag} 需 YYYYMMDD 或 YYYY-MM-DD（收到 {v!r}）")
        return s

    try:
        ws_given = _norm_date(ws_given, "--起")
        we_given = _norm_date(we_given, "--止")
    except ValueError as e:
        log(f"bad_args: {e}")
        emit(False, code="bad_args", msg=str(e))
        return 2
    ws, we = ws_given, we_given
    if ws is None:
        st = load_state()
        last = st.get("last_success", BASELINE_DATE)
        ws = (datetime.strptime(last, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
    we = we or time.strftime("%Y%m%d")
    if ws > we:
        log(f"bad_args: --起 {ws} 晚于 --止 {we}")
        emit(False, code="bad_args", msg="起晚于止")
        return 2
    days = daterange(ws, we)

    # 🔴 `--dry-run` 短路（2026-10-21 批 C）：必须落在**第一次写入之前** ——
    #    真跑的写从 `lake_attach(con, "ann", ro=False, create=True)`（建库 + 写挂载）
    #    + `CREATE TABLE IF NOT EXISTS`/`ensure_columns` 开始，再往后才是取数入库、
    #    ann_md\ 正文、原始层 gz 与状态文件。这里只开只读挂载算计划。
    if "--dry-run" in argv:
        return dry_run(ws, we, days, md_scope, md_limit, argv, as_json)

    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='" + (ROOT / "_state" / "tmp").as_posix() + "'")
    lake_attach(con, "ann", ro=False, create=True)      # 写方：建库 + USE ann
    for t, ddl in DDL.items():
        con.execute(f"CREATE TABLE IF NOT EXISTS {t} {ddl}")
        ensure_columns(con, t, ddl)

    if "--补漏" in argv:
        # 🔴 **自愈入口**（2026-10-05 加）：账本里 `partial`/`fail` 的日子往往**不在日更窗口内**
        # （`last_success` 只会前进 ⇒ 回填期漏的页/失败的天，日更永远不会回头补）。
        # 本开关只重拉这些日子（幂等）。
        if ws_given or we_given:
            # ⚠️ 别让窗口参数被**静默**忽略（2026-10-06 用户复查提出）：日志里明说。
            log(f"--补漏：已忽略传入的窗口（--起 {ws_given or '未传'} / --止 {we_given or '未传'}）"
                f"——本模式只按账本挑 partial/fail")
        raw = [r[0] for r in con.execute(
            "SELECT ann_date FROM ann.ann_import_log WHERE status IN ('partial','fail') "
            "ORDER BY ann_date").fetchall() if r[0]]
        if not raw:
            log("--补漏：账本无 partial/fail，无需重拉")
            emit(True, data={"window": [None, None], "days": 0, "total_rows": 0, "abnormal": 0,
                             "results": [], "md": {"done": 0, "failed": 0, "skipped": 0,
                                                   "backlog": 0}})
            return 0
        days = raw
        ws, we = days[0], days[-1]
        log(f"--补漏：账本里有 {len(days)} 天待重拉（{ws}~{we}）")

    log(f"公告日更窗口 {ws}~{we}（{len(days)} 天，逐日全量元数据）")
    results, bad = [], []
    # 🔴 **`--只做md`（2026-10-05 加）**：只补正文、**完全不碰元数据窗口**。
    # 起因：`--md-limit` 并不跳过取数 ⇒ 想给 80 天窗口补 1500 篇 md，会先把整个窗口
    # **重新拉一遍元数据**（几小时、还抢源），实测跑 4 分钟一篇 md 都没产出。
    # 批量补正文一律用本开关。
    only_md = "--只做md" in argv
    if only_md:
        log("--只做md：跳过元数据取数（不拉源），只补正文 markdown")
        md = do_markdown(con, days, md_scope, md_limit)
        con.close()
        log(f"只做md 完成：成功 {md['done']}、失败 {md['failed']}、"
            f"范围外跳过 {md['skipped']}、积压 {md['backlog']}")
        emit(True, {"window": [ws, we], "days": len(days), "total_rows": None,
                    "abnormal": [], "md": {k: md.get(k) for k in ("done", "failed", "backlog")},
                    "results": []})
        return 1 if md.get("failed") else 0
    for d in days:
        try:
            rows, src_total, n_pages, dropped, page_sizes, gaps, short_mid = fetch_day(d)
            r = write_day(con, d, rows, src_total, n_pages, dropped, page_sizes, gaps, short_mid)
        except Exception as e:                                   # noqa: BLE001
            r = {"ann_date": d, "src_total": None, "n_rows": None, "dropped": None,
                 "n_pages": None, "status": "fail", "note": str(e)[:300]}
            con.execute("DELETE FROM ann_import_log WHERE ann_date = ?", [d])
            con.execute("INSERT INTO ann_import_log VALUES (?,?,?,?,?,?,?,?)",
                        [d, None, None, None, "fail", None,
                         time.strftime("%Y-%m-%d %H:%M:%S"), str(e)[:300]])
        results.append(r)
        flag = {"ok": "✓", "partial": "△", "fail": "✗"}[r["status"]]
        log(f"  {flag} {d}: 源 {r['src_total']} / 入库 {r['n_rows']}（{r['n_pages']} 页）"
            + (f" {r['note']}" if r["note"] else ""))
        if r["status"] != "ok":
            bad.append(d)

    # 原始层小结（2026-10-13 接入）：失败**不阻断链路**，但必须看得见（不许静默）
    log(f"原始层：落盘 {_RAW_STAT['files']} 份 / {_RAW_STAT['chunks']} 片"
        f"（内容未变 {_RAW_STAT['unchanged']}、拒绝覆盖 {_RAW_STAT['kept']}、"
        f"失败 {_RAW_STAT['failed']}）"
        + ("；开关关闭（ADATA_RAW_LAYER=0）" if not _raw_on() else ""))

    md = {"done": 0, "failed": 0, "skipped": 0, "backlog": 0, "index": []}
    if not only_index:
        try:
            md = do_markdown(con, days, md_scope, md_limit)
        except Exception as e:                                   # noqa: BLE001
            log(f"md 层失败（元数据已入库，可重跑补做）: {str(e)[:200]}")
            md["error"] = str(e)[:300]
    else:
        # 🔴 `--只索引` 必须**无论是否 `--json`** 都重建索引（2026-10-06 修）：
        # 原先写 `elif not as_json` ⇒ `--只索引 --json` 两个分支都不进 = **静默 no-op**
        # （索引没动，却照样 emit(ok)/rc=0）。
        md = do_markdown(con, days, "none", 0)

    # 唯一性自检（DuckLake 无 PK/UNIQUE）：以窗口为准
    dup = con.execute(
        f"SELECT COUNT(*) - COUNT(DISTINCT ann_id) FROM ann_master "
        f"WHERE ann_date BETWEEN '{ws}' AND '{we}'").fetchone()[0]
    n_total = con.execute("SELECT COUNT(*) FROM ann_master").fetchone()[0]
    log(f"ann_master 现状 {n_total:,} 行；窗口内重复 ann_id {dup} 条")
    if dup:
        log("  ✗ 唯一性自检失败 —— 请重跑该窗口（DELETE+INSERT 幂等）")
        bad.append(f"dup={dup}")

    st = load_state()
    if not bad:
        st["last_success"] = max(st.get("last_success", BASELINE_DATE), we)
    st.setdefault("history", []).append(
        {"run": time.strftime("%Y-%m-%d %H:%M"), "window": [ws, we],
         "summary": {s: sum(1 for r in results if r["status"] == s) for s in ("ok", "partial", "fail")},
         "md": {k: md[k] for k in ("done", "failed", "skipped", "backlog")},
         "rows": sum(r["n_rows"] or 0 for r in results)})
    st["history"] = st["history"][-60:]
    save_state(st)
    con.close()
    notify_backup()                                   # 数据写方钩子（锚点变了才打快照）
    log("公告日更完成" + (f"（{len(bad)} 项异常：{', '.join(map(str, bad))[:120]}）" if bad else ""))
    emit(not bad, {"window": [ws, we], "days": len(days), "total_rows": n_total,
                   "abnormal": bad, "md": {k: md.get(k) for k in ("done", "failed", "backlog")},
                   "raw": dict(_RAW_STAT),          # 原始层计数（2026-10-13 接入，附加上报）
                   "results": results}, code="partial_fail",
         msg=f"{len(bad)} 天异常或 md 失败")
    return 1 if bad else 0


if __name__ == "__main__":
    import os as _os_cli
    import sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS + _KNOWN_SWITCHES, __doc__,
                value_flags=("--起", "--止", "--md-scope", "--md-limit", "--间隔"),
                command="公告日更", allow_positional=False)
    sys.exit(_LOG.run(main))
