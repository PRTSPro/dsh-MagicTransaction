# -*- coding: utf-8 -*-
r"""
统一日志系统（Python 侧内核 + 查询 CLI）—— 契约正本 .agents\docs\日志系统.md（v1 冻结）
================================================================================
为什么有这个东西：改造前全项目 19 个脚本各自写一遍
    def log(msg): print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
、Rust 三个程序裸 println! —— 人读输出只存在于终端回滚里，无人值守的日更
（17:30 / 22:00 / 22:40 三条 DSH 定时任务）跑完什么都留不下：某天"跑到哪一步、
rc 几、多久、为什么失败"只能靠人回忆。本模块把这件事一次做齐。

契约（v1，冻结）：
  · 一次进程运行 = 一个文件：logs\<YYYY-MM-DD>\<YYYYMMDD-HHMMSS>-<pid>-<slug>.jsonl
  · 每行一条 JSON（字段表见文档 §2.2：schema/ts/level/logger/event/msg/run_id/pid/seq
    + 可选 chain_id/dur_ms/rc/data/err）
  · 人读输出与旧实现逐字节一致（[HH:MM:SS] msg）—— 接入不得改变任何既有 stdout；
    落盘与 console 是两个独立 sink
  · 级别/目录/保留/脱敏全部经 ADATA_LOG* 环境开关，非法值回落默认、不报错
  · fail-open：日志系统自身故障绝不能让业务脚本失败（写不了盘就只留 console）

用法（脚本一行接入，调用点零改动）：
    import sys; sys.path.insert(0, r"E:\A-data\scripts\v2")
    from 日志 import setup as _log_setup
    log = _log_setup("公告日更")      # log("...") 照旧可用（__call__ -> info）
    ...
    with log.step("③ 复权入库"):        # step.start / step.finish(+dur_ms/ok)
        ...
    log.done(rc)                      # run.finish（rc 落账）；不调则由 atexit 写 run.abort

查询：python scripts\v2\日志.py list|tail|stats|grep|prune|path [--json]
（人读表按显示宽度对齐；--json 走 CLI 接口规范 schema=1 envelope，追加在 stdout 末行）

★ 扫描上限与"已读/总数"（缺陷单 DEF-20261017-01）：读窗口有上限（防内存，缺省 50000 个文件，
  可用 `--max-files` 或 ADATA_LOG_MAX_FILES 调），但**总数不与读取解耦** —— 人读表头一律打印
  `总数 M    已读 K/M    截断：是/否`（`--json` 里是 n_scanned/n_runs_total/truncated/max_files）。
  旧版到顶即静默停下、表头把上限 4000 印成总数（2026-10-15 真值 6838，漏 41.5%）—— 不许回退。

常用开关：`--days N`（缺省 7）= **最近 N 天**；`--day D`（list/stats）= **指定某一天**（含历史日）；
  `--max-files N`（list/tail/stats/grep）= 本次最多解析几个 run 文件（0/负数/超 20 万 ⇒ bad_args）。

自检：python scripts\v2\日志.py --self-test（含"必然失败"的负例；真实 logs\ 目录不动
      ——全程用临时目录 + 环境变量还原）
"""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import random
import io
import itertools
import json
import logging
import os
import re
import sys
import threading
import time
import traceback
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = 1                                  # 契约版本（Rust adata_log::SCHEMA 必须同值 -> 门禁 L6）
ROOT = Path(r"E:\A-data")
DEFAULT_DIR = ROOT / "logs"
CST = timezone(timedelta(hours=8))
LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40, "CRITICAL": 50}
REQUIRED_FIELDS = ("schema", "ts", "level", "logger", "event", "msg", "run_id", "pid", "seq")
HERE = Path(__file__).resolve().parent          # scripts\v2
# 🔴 TMP 钉扎（2026-10-22 老板批准的第二批；**只改临时根，不动判据/业务逻辑**）：
#    受限会话下 %TEMP% 不可写时 CPython `tempfile` 会静默回落到 **cwd**（stdlib 原话
#    "As a last resort, the current directory."）⇒ `mkdtemp()` 把临时目录建进**仓根**
#    （判据 = 门禁「仓根洁净度」R1；根因/修法/判据 → `.agents\docs\已知陷阱.md` 同名条）。
#    `also_env=True` ⇒ TMP/TEMP/TMPDIR 一起钉（子进程继承），健康时**什么都不做**。
import sys as _sys_pin                                                # noqa: E402
_sys_pin.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts\v2
from 路径 import harden_tempfile as _harden_tmp                       # noqa: E402
_TMP_ROOT = _harden_tmp(also_env=True)                                # noqa: E402

DEFAULT_MAX_MB = 50.0
DEFAULT_KEEP_DAYS = 30
DEFAULT_TOTAL_GB = 2.0
INFLIGHT_GUARD_S = 1800                          # prune 护栏：30 分钟内改过的文件（在跑的 run）不删

# ---------------------------------------------------------------- 扫描上限（缺陷单 DEF-20261017-01）
#: 单次读取最多解析多少个 run 文件。**这是防内存/防长任务的帽子，不许删**（AGENTS 红线：内存 ≤85%）；
#: 但**必须显式报数**：总数从目录列名便宜地算（0.08s / 6 天），实际读了几个、有没有到顶，
#: 一律随读数一起给出（`RunList`）—— 旧版到顶即 `return`、表头把上限当总数（10-15 真值 6838，漏 41.5%）。
#: 4000 → 50000 的依据（本机实测 2026-10-17）：解析一个 run 文件 ≈ 2.7ms、tracemalloc 峰值 ≈ 10.8MB/6838 文件
#: （logs\2026-10-15 全量 18.4s 冷 / 3.8s 热）；**现网整个 7 天窗口 = 44436 个文件 / 113.6MB**
#: ⇒ 50000 覆盖"现有全部数据一次性读全"（≈30s 热 / ~70MB），同时仍是**硬帽子**
#: （体积再涨 10 倍就会撞上并**显式报截断**，而不会静默漏）。单日读全由 `--day` 保证（现网最大单日 15559）。
DEFAULT_MAX_FILES = 50000
#: 上限的**上界**：`--max-files` 超过它一律 bad_args —— 不给"事实上的无界扫描"留口子（fail-closed）。
MAX_FILES_CEILING = 200000
#: 上限的环境开关（与 ADATA_LOG* 同族；**能解析但越界 ⇒ 抛**，解析不了才回落默认）
ENV_MAX_FILES = "ADATA_LOG_MAX_FILES"

#: **工具默认窗口（天）** —— 单一来源（2026-10-17 缺陷单 DEF-20261017-02 的 N1）：
#: 判据侧（`日志质检.py::l8_range`）要断言"**默认**读数会不会被上限截断"，就必须拿这个数，
#: 而不是拿"门禁那条命令恰好传的 `--days 3`"。此前两处各写一个字面量 7 / 3 ⇒ 判据按 3 天算，
#: 却宣称"默认上限够用"（实测 3 日累计 18,064 / 余量 1,936 的同一时刻，**7 日累计 44,806 / 余量仅 5,194**）。
DEFAULT_DAYS = 7

# ---------------------------------------------------------------- 脱敏（契约 §2.5）
# 只按键名 + 显式字面量判，不做"长十六进制一律打码"的启发式 ——
# 公告/研报/内容指纹的日志靠 sha256 核对（那是判据），打掉就等于毁判据。
_SECRET_KEY = re.compile(
    r"(token|secret|password|passwd|pwd|authorization|cookie|api[_-]?key|access[_-]?key|private[_-]?key)",
    re.I)
# 口径（与 Rust adata_log 逐字等价，2026-10-12 对齐）：**保留关键字、只抹值、无长度下限**；
# 嵌套关键字一并吃掉（Authorization: Bearer abc123 -> "Authorization: ***"）。
# 保留关键字的理由：人读上下文还在（看得出这里是个凭据），且短令牌不漏。
_SECRET_PAT = re.compile(
    r"(?i)\b(bearer|authorization)\b(\s*[:=]?\s*)(?:(?:bearer|authorization)\s+)?([A-Za-z0-9._\-]{1,})")
# 2026-10-12 追加（操作台账上线后必需）：台账会记**命令行**，而内联凭据在自由文本里没有"键名"可用
# （--token XXX / TUSHARE_TOKEN=xxx 都不是 dict key）⇒ 必须按**标志形式**再兜一层。
_SECRET_FLAG = re.compile(
    r"(?i)((?:^|\s)-{1,2}(?:token|password|passwd|pwd|secret|api[_-]?key|access[_-]?key"
    r"|private[_-]?key|auth[_-]?token)\s*[= ]\s*)([^\s'\"]+)")
_SECRET_ENV = re.compile(
    r"\b([A-Z][A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|APIKEY|API_KEY|ACCESS_KEY|PRIVATE_KEY))\s*=\s*([^\s'\"]+)")
_FLAG_HINTS = ("token", "password", "passwd", "pwd", "secret", "api_key", "apikey",
               "access_key", "private_key")
_LITERALS: set = set()
_LIT_LOCK = threading.Lock()


def register_secret(value: str) -> None:
    """登记一个字面量：出现在消息/字段里即替换为 ***（tushare_token.local 由 setup 自动登记）。"""
    v = (value or "").strip()
    if len(v) >= 8:
        with _LIT_LOCK:
            _LITERALS.add(v)


def _load_token_file() -> None:
    p = ROOT / "tushare_token.local"
    try:
        if p.is_file():
            register_secret(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:                                            # noqa: BLE001 -- fail-open
        pass


def _redact_text(s: str) -> str:
    if not s:
        return s
    try:
        low = s.lower()
        if "bearer" in low or "authorization" in low:
            s = _SECRET_PAT.sub(r"\1\2***", s)
        if any(k in low for k in _FLAG_HINTS):
            s = _SECRET_FLAG.sub(r"\1***", s)
            s = _SECRET_ENV.sub(r"\1=***", s)
        with _LIT_LOCK:
            lits = tuple(_LITERALS)
        for v in lits:
            if v and v in s:
                s = s.replace(v, "***")
    except Exception:                                            # noqa: BLE001
        pass
    return s


def _redact(obj, key: str = ""):
    """递归脱敏：键名命中即打码；字符串值再走字面量/模式替换。"""
    try:
        if isinstance(obj, dict):
            return {k: _redact(v, str(k)) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_redact(v, key) for v in obj]
        if isinstance(obj, str):
            if key and _SECRET_KEY.search(key):
                return "***"
            return _redact_text(obj)
        return obj
    except Exception:                                            # noqa: BLE001
        return "***"


# ---------------------------------------------------------------- 运行态
class _Run:
    __slots__ = ("run_id", "dir", "path", "seq", "t0", "handler", "finished", "counts", "logger")

    def __init__(self, run_id: str, directory: Path, path):
        self.run_id = run_id
        self.dir = directory
        self.path = path
        self.seq = itertools.count(1)
        self.t0 = time.time()
        self.handler = None
        self.finished = False
        self.counts = {}
        self.logger = logging.getLogger("adata." + run_id)


_RUN = None
_LOGS = {}
_LOCK = threading.RLock()
_HOOKS_INSTALLED = False
_ORIG_EXCEPTHOOK = None


def _log_dir(root=None) -> Path:
    return Path(root or os.environ.get("ADATA_LOG_DIR") or DEFAULT_DIR)


def _env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return str(v).strip().lower() not in ("0", "off", "false", "no", "none")


def _env_float(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, "") or default)
        return v if v > 0 else default
    except Exception:                                            # noqa: BLE001
        return default


def _env_int(name: str, default: int) -> int:
    try:
        v = int(str(os.environ.get(name, "") or default).strip())
        return v if v > 0 else default
    except Exception:                                            # noqa: BLE001
        return default


def resolve_max_files(value=None) -> int:
    """生效的扫描上限：显式值 > `ADATA_LOG_MAX_FILES` > `DEFAULT_MAX_FILES`。

    非法一律**抛 ValueError**（CLI 转 bad_args rc=2）—— 含 0/负数：**"0 = 不限"这种口子不开**，
    否则"提高上限"会退化成"没有上限"（正是这条缺陷单要防的静默形态）。

    ⚠️ **两条通道必须同一套域检查**（2026-10-17 缺陷单 DEF-20261017-02 的 N2）：原先把环境变量
    交给 `_env_int` 回落，越界值（如 `200001`）**在这里被放行**、却在下游 `iter_runs` 再调用
    `resolve_max_files(200001)` 时炸 ⇒ `日志.py` 抛裸 `ValueError`（rc=3 + 栈），
    而门禁那一侧完全看不见（"仪器死了、门禁还是绿的"）。现口径：
      · **显式参数（`--max-files`）恒 fail-closed**：非数/0/负数/越界 **一律抛**（不许静默换成默认值）；
      · **环境变量**：**能解析**但越界（0/负数/> `MAX_FILES_CEILING`）⇒ **抛**（操作者的意图不许被静默忽略）；
        **解析不了**（空/abc）⇒ 回落默认（沿用 `ADATA_LOG*` 家族"非法值回落"的约定，与上面那条不冲突：一个是打字错，一个是明确的越界指令）。
    """
    explicit = (value is not None and value != "")
    raw = value if explicit else os.environ.get(ENV_MAX_FILES, "")
    src = "参数" if explicit else ("环境变量 " + ENV_MAX_FILES)
    if str(raw).strip() == "":
        return DEFAULT_MAX_FILES
    try:
        n = int(str(raw).strip())
    except Exception:                                            # noqa: BLE001
        if explicit:
            raise ValueError("必须是正整数，收到 %r（参数）" % (value,))   # 显式通道恒 fail-closed
        return DEFAULT_MAX_FILES                                # 环境变量解析不了 ⇒ 回落默认（家族约定）
    if n < 1:
        raise ValueError("必须 ≥1（0/负数不是「不限」—— 无界扫描不允许），收到 %r（%s）" % (raw, src))
    if n > MAX_FILES_CEILING:
        raise ValueError("超过上界 %d（防无界扫描；要读更早的日子请分天用 --day），收到 %r（%s）"
                         % (MAX_FILES_CEILING, raw, src))
    return n


def _norm_level(value) -> str:
    if value is None:
        value = os.environ.get("ADATA_LOG_LEVEL", "INFO")
    s = str(value).strip().upper()
    if s in ("WARNING", "WARN"):
        return "WARN"
    if s in ("FATAL", "CRIT"):
        return "CRITICAL"
    return s if s in LEVELS else "INFO"


def _slug(name: str) -> str:
    s = Path(str(name)).name
    if s.lower().endswith(".py"):
        s = s[:-3]
    s = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff.\-]+", "_", s).strip("_")
    return s or "run"


# ---------------------------------------------------------------- 分段不可变日志（2026-10-17）
# 设计正本：工作区\日志体系优化_20261017\设计_分段不可变日志_20261017.md
# 开发侧复核（对抗式）：工作区\日志分段重构_20261017\设计确认_20261017.md（O1~O9）
#
# 形态：
#   logs\<YYYY-MM-DD>\seg-<key>-<NNNN>.jsonl.tmp   ← 在写（读侧**照读**；备份跳过）
#   logs\<YYYY-MM-DD>\seg-<key>-<NNNN>.jsonl       ← 已封口（fsync+rename，此后一字节不改 ⇒ 可硬链接）
#   logs\_seal\<YYYY-MM-DD>.json                   ← 封口指纹（sha256/size/mtime；判据 L10 用）
#
# 为什么：单日 3.9k~15.6k 个小文件（中位 600 B）⇒ `stats --days 7` 33.9s、每份快照要为 logs 建
# 2.6 万个硬链接 ⇒ 2026-10-15 起干脆**不进档**（恢复时 logs 为空）。分段后单日 ≤20 个文件。
SEG_PREFIX = "seg-"
SEG_TMP_SUFFIX = ".jsonl.tmp"
SEG_SEQ_WIDTH = 4
DEFAULT_SEG_MB = 8.0            # ADATA_LOG_SEG_MB
DEFAULT_SEAL_AGE = 300.0        # ADATA_LOG_SEAL_AGE：mtime 比它新 ⇒ 认为还有人在写，不封口
ORPHAN_AGE = 6 * 3600.0         # 孤儿 .tmp（判据 L9 点名）：可能崩溃留下的
ENV_SEGMENT = "ADATA_LOG_SEGMENT"     # 0 = 回退「一 run 一文件」（逃生门 + 变异自证）
ENV_SEG_MB = "ADATA_LOG_SEG_MB"
ENV_SEAL_AGE = "ADATA_LOG_SEAL_AGE"
SEAL_DIRNAME = "_seal"
MERGE_DIRNAME = "_merge"          # 合并中转站（claim 过来的小段在这下面，**不参与**日目录扫描）
SEG_NAME_RE = re.compile(r"^seg-(?P<key>.+)-(?P<seq>\d{%d})\.jsonl(\.tmp)?$" % SEG_SEQ_WIDTH)
SEG_WRITER_SEP = "~"              # 在写段名里「目标键 ~ 写者标识」的分隔符（合并时剥掉后半截）
MAX_LINE_BYTES = 64 * 1024        # 单条记录上限（守卫：超大记录换成合法 JSON 的说明记录）
KEEP_SEALED = 6                   # 同一(天,键)最多留几个已封口段；超了就把它们压成一个（否则一天几百个）
ENV_SWEEP_S = "ADATA_LOG_SWEEP_S"   # 机会式封口合并的最小间隔秒（0 = 关掉自动合并）
DEFAULT_SWEEP_S = 30.0
ENV_SWEEP_N = "ADATA_LOG_SWEEP_N"      # 在写段 ≥ 这个数 ⇒ 不等节流，立刻合并（L9 上限 20 的机制侧保险）
DEFAULT_SWEEP_N = 8
ENV_SWEEP_MIN_AGE = "ADATA_LOG_SWEEP_MIN_AGE"   # 「段数触发」那一轮的**最小年龄**（比默认封口年龄短；见 maybe_sweep）
DEFAULT_SWEEP_MIN_AGE = 20.0


def _rand_tag(n: int = 4) -> str:
    """本进程随机短标签（防 pid 复用撞名；只用 [0-9a-f]）。"""
    return "".join(random.choice("0123456789abcdef") for _ in range(n))


# 🔴 **每进程一个写者标识**（2026-10-17 老板定案）：段从「多进程共享」改成「**单写者**」——
# 于是**不需要任何锁**（Windows 上「追加打开 + 单次 write」对共享文件并不原子：8 路并发实测
# 丢 24% 记录 + 369 条粘连坏行；详见 `.agents\docs\已知陷阱.md`）。合并由 `seal`/机会式 sweep 做。
WRITER_TAG = "p%d%s" % (os.getpid(), _rand_tag())


def writer_seg_key(key: str) -> str:
    """在写段的键 = `<目标键>~<写者标识>`（同一目标键的不同进程**各写各的**，谁都不共享文件）。"""
    return "%s%s%s" % (key, SEG_WRITER_SEP, WRITER_TAG)


def target_key(key: str) -> str:
    """在写段的键 ⇒ 目标（封口后）键：剥掉 `~<写者>`。"""
    return str(key).split(SEG_WRITER_SEP, 1)[0]


# 2026-10-17 定案 ②（每进程一个段 ⇒ 单写者）：这里原有的 `_lock_fd`/`_unlock_fd`（msvcrt 字节区间锁）
# **已删除** —— 锁是在跟平台语义对抗（实测自锁：同进程连写 700 条退化到 ~0.25 记录/秒）；
# 详见 `.agents\docs\已知陷阱.md`「Windows 上追加写不原子」条。
def _shrink_line(line: bytes) -> bytes:
    """超大记录 ⇒ 换成一条**合法 JSON** 的说明记录（显式标注，绝不静默丢、也绝不写半截）。

    为什么必须有：跨进程共享段的「按行原子」依赖「一次 write ≤64KB」；超了就可能被拆开、撞进别的记录的中间。
    实测现网行长 p99 = 1.3KB / max = 2.4KB ⇒ 这条只是守卫。
    """
    try:
        rec = json.loads(line.decode("utf-8", "replace"))
        rec["data"] = {"_truncated_line_bytes": len(line), "_data_dropped": True}
        return (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
    except Exception:                                            # noqa: BLE001
        return (json.dumps({"schema": SCHEMA, "ts": _iso(time.time()), "level": "WARN",
                            "logger": "日志", "event": "msg",
                            "msg": "单条记录超过 %d 字节，已丢弃（见 _truncated_line_bytes）" % MAX_LINE_BYTES,
                            "run_id": "truncated", "pid": os.getpid(), "seq": 0,
                            "data": {"_truncated_line_bytes": len(line)}}, ensure_ascii=False) + "\n").encode("utf-8")


def segment_enabled() -> bool:
    """分段写：缺省开；`ADATA_LOG_SEGMENT=0` 回退旧形态（逃生门，也是变异自证的开关）。"""
    return _env_bool(ENV_SEGMENT, True)


def _seg_mb() -> float:
    """段大小阈值（MB）：`ADATA_LOG_SEG_MB`，缺省 `DEFAULT_SEG_MB`；非法回落默认（家族约定）。"""
    try:
        v = float(os.environ.get(ENV_SEG_MB, "") or DEFAULT_SEG_MB)
        return v if v > 0 else DEFAULT_SEG_MB
    except Exception:                                            # noqa: BLE001
        return DEFAULT_SEG_MB


def seg_key(command: str, chain_id=None) -> str:
    """段键：有 chain 用 `chain-<slug>`，否则 `misc`（单桶）。

    🔴 为什么不按命令分桶（对抗式复核 O1）：实测单日 distinct 命令 **56~58** 个 ⇒ 那样单日 56+
    文件，直接违反判据 1（≤20）；而 `chain_id` 在现网**覆盖率 0**（10-14~10-17 四天 0 条记录带它）
    ⇒ 照设计原文「按 chain 分段」**一个文件都不会减少**。单桶 + 记录内 `logger` 字段 = 零映射表、
    两语言不会漂移、可读性不靠文件名。
    """
    ch = chain_id or os.environ.get("ADATA_CHAIN_ID")
    return ("chain-" + _slug(ch)) if ch else "misc"


def list_segments(d, key=None, tmp_only=False):
    """列出某天的段：[(seq, Path, is_tmp)]，**按序号升序**（含 .tmp；可选只看某键）。"""
    out = []
    try:
        for n in os.listdir(str(d)):
            m = SEG_NAME_RE.match(n)
            if not m or (key is not None and m.group("key") != key):
                continue
            is_tmp = bool(m.group(3))
            if tmp_only and not is_tmp:
                continue
            out.append((int(m.group("seq")), Path(d) / n, is_tmp))
    except Exception:                                            # noqa: BLE001
        return []
    out.sort(key=lambda t: t[0])
    return out


def pick_segment(d, key: str, max_bytes: int):
    """挑本**进程自己**要写的段（单写者 ⇒ 不需要锁、不需要重试）。

    只复用「键 == 本进程写者键」的未封口 `.tmp`；满了、或它已被 sweep 合并走（改名/删除）⇒ 下一个 seq。
    别的进程的段**一律不碰**（这正是「结构上不可能再撞并发写」的原因）。
    """
    Path(d).mkdir(parents=True, exist_ok=True)
    mine = list_segments(d, key)                                 # 键含写者标识 ⇒ 天然只列自己的
    live = [s for s in mine if s[2]]
    if live:
        seq, p, _ = live[-1]
        try:
            if p.stat().st_size < max_bytes:
                return p
        except Exception:                                        # noqa: BLE001
            pass
        nxt = seq + 1
    else:
        nxt = (mine[-1][0] + 1) if mine else 1
    return Path(d) / ("%s%s-%0*d%s" % (SEG_PREFIX, key, SEG_SEQ_WIDTH, nxt, SEG_TMP_SUFFIX))


def _sweep_state_path(root=None) -> Path:
    return _log_dir(root) / ".ops_sweep.json"


def _sweep_at() -> int:
    """按**段数**触发的阈值：当天在写段 ≥ 这个数 ⇒ 即使还在节流窗口内也合并一次。

    为什么要有它（独立验收 ③）：L9 的上限是 **20**（不许抬），而在写段数 ≈ 并发进程数；
    一波并发（QC 循环 / 多写方批处理）就可能逼近上限。**改机制而不是放宽判据** ⇒ 段数一多就更早合并。
    """
    try:
        return max(1, int(os.environ.get(ENV_SWEEP_N, "") or DEFAULT_SWEEP_N))
    except Exception:                                            # noqa: BLE001
        return DEFAULT_SWEEP_N


def _sweep_min_age() -> float:
    """段数触发那一轮的**最小年龄**（秒）：`ADATA_LOG_SWEEP_MIN_AGE`，缺省 20。"""
    try:
        return max(0.0, float(os.environ.get(ENV_SWEEP_MIN_AGE, "") or DEFAULT_SWEEP_MIN_AGE))
    except Exception:                                            # noqa: BLE001
        return DEFAULT_SWEEP_MIN_AGE


def maybe_sweep(root=None) -> None:
    """机会式封口合并（**任何写方都可能顺手做一次**）：节流 + 尽力而为，绝不抛、绝不阻塞业务。

    为什么需要它：段改成每进程一个之后，白天的在写段数 = 一段时间里跑过的进程数；不合并就会累积。
    并发的安全性来自「**claim = 重命名**」这一个原子动作（谁先 rename 走谁负责，另一个直接跳过），
    因此这里**没有锁、没有等待、没有重试**。"""
    global _IN_SWEEP
    try:
        if _IN_SWEEP or not segment_enabled():
            return
        try:
            iv = float(os.environ.get(ENV_SWEEP_S, "") or DEFAULT_SWEEP_S)
        except Exception:                                        # noqa: BLE001
            iv = DEFAULT_SWEEP_S
        if iv <= 0:
            return
        st = _sweep_state_path(root)
        now = time.time()
        try:
            last = float(json.loads(st.read_text(encoding="utf-8")).get("ts") or 0)
        except Exception:                                        # noqa: BLE001
            last = 0.0
        # 节流窗口内也可能**段数已经攒多**（一波并发进程）⇒ 按段数再放行一次（L9 上限 20 的机制侧保险）
        by_count = False
        try:
            n_tmp = len(list_segments(_log_dir(root) / time.strftime("%Y-%m-%d"), tmp_only=True))
        except Exception:                                        # noqa: BLE001
            n_tmp = 0
        if n_tmp >= _sweep_at():
            by_count = True
        elif now - last < iv:
            return
        try:                                                     # 抢「本轮由我做」的名额（原子替换，输了也无所谓）
            st.parent.mkdir(parents=True, exist_ok=True)
            tmp = st.with_name(st.name + ".tmp")
            tmp.write_text(json.dumps({"ts": now, "by": WRITER_TAG}), encoding="utf-8")
            os.replace(str(tmp), str(st))
        except Exception:                                        # noqa: BLE001
            pass
        _IN_SWEEP = True
        try:
            # 段数触发那一轮用**更短的最小年龄**（缺省 20s）：段多 = 并发多，等不起默认的 150s。
            # 安全性：真在写的文件可能被 claim 走，但 ①半截末行 ⇒ 整文件跳过 ②写方下次写**身份自检**失败 ⇒ 自动换新段，
            # 一条记录都不会丢（只是那个 run 的记录会落在两个段里 —— 下次合并按 run_id 整块搬，仍然完整）。
            _ma = _sweep_min_age() if by_count else None
            sweep(root=root, days=1, max_age=_ma, own_key=writer_seg_key("misc"))
        finally:
            _IN_SWEEP = False
    except Exception:                                            # noqa: BLE001 -- fail-open
        pass


_IN_SWEEP = False


class _SegmentHandler(logging.Handler):
    """分段追加写：**本进程独有**的一个只追加段（`seg-<目标键>~p<pid><rand>-NNNN.jsonl.tmp`）。

    与旧 `RotatingFileHandler(mode=w)` 的三点不同（都是故意的）：
      · **单写者**（名字带 WRITER_TAG）—— 不再有「多进程往同一文件追加」这件事 ⇒ 不需要锁，
        也不会撞上 Windows「追加打开 + 单次 write 不原子」那个坑（8 路并发实测丢 24% 记录）；
      · **写前身份自检** —— 段被 sweep 合并走（改名/删除）时，本进程的句柄可能**跟着改名**（Rust 侧
        share-delete 会成功）；不查就会往已封口段里追加 ⇒ 硬链接污染旧快照（复核稿 O3）。
        自检 = 比对 `os.stat(路径)` 与 `os.fstat(句柄)` 是不是同一个文件，不是就换新段；
      · **不轮转 `.1/.2` 备份** —— 满阈值滚到下一个 seq（合并/封口由 `seal_day` 负责）。
    """

    def __init__(self, day_dir, key: str, max_bytes: int, encoding: str = "utf-8"):
        super().__init__()
        self.day_dir = Path(day_dir)
        self.key = key
        self.max_bytes = max(1, int(max_bytes))
        self.encoding = encoding
        self.path = None
        self.fh = None
        self._open()

    def _open(self) -> None:
        old, self.fh = self.fh, None
        try:
            p = pick_segment(self.day_dir, self.key, self.max_bytes)
            # 裸 fd + O_APPEND：一次 `os.write` 写整行（单写者，不存在并发穿插）。
            fd = os.open(str(p), os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o644)
            self.path, self.fh = p, fd
        except Exception:                                        # noqa: BLE001 -- fail-open
            return
        if old is not None:
            try:
                old.close()
            except Exception:                                    # noqa: BLE001
                pass

    def _identity_ok(self) -> bool:
        """句柄所指的文件与路径所指的文件**是不是同一个**（防写进已封口段）。"""
        if self.fh is None or self.path is None:
            return False
        try:
            a, b = os.stat(str(self.path)), os.fstat(self.fh)
            return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
        except Exception:                                        # noqa: BLE001
            return False

    def emit(self, record) -> None:                              # noqa: D102
        try:
            if not self._identity_ok():
                self._open()                                     # 被封口/被移走 ⇒ 换段，绝不追加
                if self.fh is None or not self._identity_ok():
                    return
            if os.fstat(self.fh).st_size >= self.max_bytes:
                self._open()                                     # 满阈值 ⇒ 换下一个 seq
                if self.fh is None:
                    return
            line = (self.format(record) + "\n").encode(self.encoding, "replace")
            if len(line) > MAX_LINE_BYTES:                       # 超大记录：显式标注（不许静默丢/截）
                line = _shrink_line(line)
            # 段是**本进程独有**的（名字含 WRITER_TAG）⇒ 单写者，**不需要锁**：
            # 直接把整行一次写下去即可（同进程内 logging 自身有 handler 锁，记录不会互相穿插）。
            os.write(self.fh, line)
        except Exception:                                        # noqa: BLE001 -- fail-open
            pass

    def close(self) -> None:
        try:
            if self.fh is not None:
                os.close(self.fh)
        except Exception:                                        # noqa: BLE001
            pass
        self.fh = None
        super().close()


def _stage_dir(d) -> Path:
    r"""合并中转站：`logs\_merge\<day>\`（**不在**日目录里 ⇒ 不参与读侧/L9 的日扫描）。"""
    d = Path(d)
    return d.parent / MERGE_DIRNAME / d.name


def _claim(d, max_age, dry: bool = False, own_key=None):
    r"""把「够老」的在写段 claim 进 `_merge\<day>\`：**一个原子 rename 决定归属**。

    并发安全靠这一个动作，而不是锁：谁先 rename 走谁负责；另一个直接跳过（`os.replace` 要么成功、
    要么抛 WinError 32 ⇒ 归入 `fresh`，**不重试、不等待**）。本进程正在写的那个段不碰。
    """
    d = Path(d)
    stage, now = _stage_dir(d), time.time()
    claimed, fresh, errors = [], [], []
    own_prefix = "%s%s" % (SEG_PREFIX, own_key) if own_key else None
    for _seq, p, _is_tmp in list_segments(d, tmp_only=True):
        if own_prefix and p.name.startswith(own_prefix):
            continue                                             # 本进程的在写段
        try:
            if max_age is not None and (now - p.stat().st_mtime) < max_age:
                fresh.append(p.name)                             # 够新 ⇒ 可能还在写
                continue
        except Exception as e:                                   # noqa: BLE001
            errors.append({"file": p.name, "err": str(e)[:120]})
            continue
        if dry:
            claimed.append(p.name)
            continue
        try:
            stage.mkdir(parents=True, exist_ok=True)
            os.replace(str(p), str(stage / p.name))
            claimed.append(p.name)
        except Exception:                                        # noqa: BLE001 -- 占用/被别人抢走
            fresh.append(p.name)
    return claimed, fresh, errors


def _read_run_lines(p, out):
    """读一个段：返回 [(run_id, seq, 原始行 bytes)]；末行半截/中间坏行 ⇒ None（**整文件跳过**）。"""
    try:
        raw = Path(p).read_bytes()
    except Exception as e:                                       # noqa: BLE001
        out["errors"].append({"file": Path(p).name, "err": str(e)[:120]})
        return None
    lines = raw.split(b"\n")
    rows = []
    for i, ln in enumerate(lines):
        if not ln.strip():
            continue
        try:
            rec = json.loads(ln.decode("utf-8", "replace"))
        except Exception:                                        # noqa: BLE001
            # 末行（或「末行 + 末尾空行」）半截 = 写方还在写 ⇒ 整文件留着，下轮再合；中间坏行同样跳过（不改写）
            out["bad_tail"].append("%s:%d" % (Path(p).name, i + 1))
            return None
        rows.append((str(rec.get("run_id") or "-"), int(rec.get("seq") or 0), ln))
    return rows


def _next_seq(d, key: str) -> int:
    segs = list_segments(d, key)                                 # 该键下已存在的最大序号 + 1
    return (max(s[0] for s in segs) + 1) if segs else 1


def _write_sealed(d, key: str, blocks, order, seq0: int, max_bytes: int, out) -> list:
    """把「按 run 分好组的原始行」写成若干封口段：**一个 run 的记录整块落在同一个段里**。"""
    d = Path(d)
    names, buf, buf_bytes, buf_runs, seq = [], [], 0, 0, seq0
    def flush():
        nonlocal buf, buf_bytes, buf_runs, seq
        if not buf:
            return
        stem = "%s%s-%0*d" % (SEG_PREFIX, key, SEG_SEQ_WIDTH, seq)
        stage = _stage_dir(d)                                    # .part 落在中转站（日目录里不出现半成品 ⇒ L1 不假红）
        stage.mkdir(parents=True, exist_ok=True)
        part = stage / (stem + ".jsonl.part")                     # 先落 .part，fsync 后原子改名 ⇒ 只出完整段
        with open(str(part), "wb") as fh:
            fh.write(b"\n".join(buf) + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        final = d / (stem + ".jsonl")
        os.replace(str(part), str(final))                        # 封口 = 这个名字一出现就再不改
        names.append(final.name)
        out["records"] += len(buf)
        seq += 1
        buf, buf_bytes, buf_runs = [], 0, 0
    for rid in order:
        block = blocks[rid]
        need = sum(len(x[1]) + 1 for x in block)
        if buf and (buf_bytes + need > max_bytes):               # 满 ⇒ 换段（**在 run 边界上切**）
            flush()
        for _seq, ln in block:
            buf.append(ln)
        buf_bytes += need
        buf_runs += 1
    flush()
    return names


def _merge_inputs(d, key: str, files, max_bytes: int, out, dry: bool = False) -> list:
    """把一批（同目标键的）小段合并成一个/多个封口段：读 → 按 run 重组 → 写新段 → 删输入。"""
    blocks, order = {}, []
    usable = []
    for p in files:
        rows = _read_run_lines(p, out)
        if rows is None:
            continue                                             # 半截/坏行 ⇒ 整文件跳过（不删）
        usable.append(p)
        for rid, seq, ln in rows:
            if rid not in blocks:
                blocks[rid] = []
                order.append(rid)
            blocks[rid].append((seq, ln))
    for rid in blocks:
        # 🔴 2026-10-18 修：**去重 + 按 seq 归位**。
        #    实测事故：`日志.py seal` 跑完后 `logs\2026-10-18\seg-misc-0330.jsonl` 里
        #    **每条记录都出现两次**（seq 1,1,2,2,3,3…，28107~28230 行），
        #    导致门禁「日志域」L2 判红（seq 不是 1..N 的排列）。
        #    原写法只 `sort(key=seq)` 不去重 ⇒ 只要同一文件被喂进来两次（或读取返回重复），
        #    就会把重复**固化进封口段**（封口后不可改 ⇒ 永久污染）。
        #    ⚠️ 根因（为什么同一条被读两次）**未查实** —— 去重是防御性修复，治标不治本；
        #    但"封口段不许有重复"是硬要求，宁可这里多一层。
        blocks[rid] = sorted(set(blocks[rid]), key=lambda t: (t[0], t[1]))
    if not usable:
        return []
    if dry:
        out["dry"] = out.get("dry", 0) + len(usable)
        return []
    names = _write_sealed(d, key, blocks, order, _next_seq(d, key), max_bytes, out)
    # 输入段：合并成功后**删掉**（删不掉不是静默：报进 undeleted，并尽力挪到 _stage/_undel/）
    for p in usable:
        try:
            p.unlink()
        except Exception:                                        # noqa: BLE001
            try:
                und = _stage_dir(d) / "_undel"
                und.mkdir(parents=True, exist_ok=True)
                os.replace(str(p), str(und / p.name))
            except Exception:                                    # noqa: BLE001
                pass
            out["undeleted"].append(p.name)
    out["merged_inputs"] += len(usable)
    return names


def _compact(d, out, keep: int = KEEP_SEALED, max_bytes: int = None, dry: bool = False) -> list:
    """同一(天,键)的已封口段多于 `keep` ⇒ 压成一个新段（新文件 + 删旧 + 指纹同步）。

    ⚠️ **不是原地改写**：老段一个字节都不动，只是被「新段 + 删除」取代（老快照硬链接的内容不受影响）。
    """
    d = Path(d)
    mb = max_bytes or int(_seg_mb() * 1024 * 1024)
    keys = set()
    for _seq, p, is_tmp in list_segments(d):
        if is_tmp:
            continue
        m = SEG_NAME_RE.match(p.name)
        if m:
            keys.add(target_key(m.group("key")))
    dropped, made = [], []
    for key in sorted(keys):
        sealed = [p for _s, p, is_tmp in list_segments(d, key) if not is_tmp]
        if len(sealed) <= keep:
            continue
        if dry:
            out["compact_dry"] = out.get("compact_dry", 0) + len(sealed)
            continue
        before = list(out["sealed"])
        names = _merge_inputs(d, key, sealed, mb, out)
        dropped += [p.name for p in sealed]
        made += names
        out["sealed"] = before + names
    out["compacted"] = len(dropped)
    out["compacted_dropped"] = dropped
    return made


def _names(d) -> list:
    try:
        return os.listdir(str(d))
    except Exception:                                            # noqa: BLE001
        return []


def seal_day(d, max_age: float = None, dry: bool = False, own_key=None) -> dict:
    """封口 = **合并**（2026-10-17 老板定案 ②）：claim 够老的小段 → 按 run 边界合并 → 原子落新段 → 删输入。

    为什么改成合并：段不再共享（每进程一个）⇒ 单写者无锁；但一天会攒下很多小段，要**收成少数几个**；
    而且「一个 run 的记录不许跨段被切开」—— 合并时按 `run_id` 整块搬，超阈值只在 run 边界上切段。
    幂等：输入段合并后即删；重复跑没有输入 ⇒ 什么都不改（不产生新段、不动 mtime）。
    写新段一律 `.part → fsync → os.replace`，**绝不原地改写已封口段** ⇒ L10（不可变性）依旧成立。
    """
    d = Path(d)
    age_limit = (DEFAULT_SEAL_AGE / 2.0) if max_age is None else float(max_age)
    mb = int(_seg_mb() * 1024 * 1024)
    out = {"day": d.name, "sealed": [], "merged_inputs": 0, "records": 0,
           "skipped_open": [], "bad_tail": [], "undeleted": [], "errors": [], "compacted": 0}
    claimed, fresh, errors = _claim(d, age_limit, dry=dry, own_key=own_key)
    out["skipped_open"] = fresh
    out["errors"] = errors
    if not claimed:
        if not dry:
            _compact(d, out, dry=dry)
            if out.get("compacted_dropped"):                     # 压缩也要同步指纹（否则留悬挂条目）
                _seal_write_manifest(d, out["sealed"], drop=out["compacted_dropped"])
        return out
    groups = {}
    stage = _stage_dir(d)
    for name in claimed:
        m = SEG_NAME_RE.match(name)
        if not m:
            continue
        groups.setdefault(target_key(m.group("key")), []).append(stage / name)
    for key in sorted(groups):
        out["sealed"] += _merge_inputs(d, key, sorted(groups[key]), mb, out, dry=dry)
    if not dry:
        _seal_write_manifest(d, out["sealed"], drop=out.get("compacted_dropped") or [])
        _compact(d, out, dry=dry)
        if out.get("compacted_dropped"):
            _seal_write_manifest(d, out["sealed"], drop=out["compacted_dropped"])
    return out


def _seal_manifest_path(day: str) -> Path:
    return _log_dir() / SEAL_DIRNAME / (day + ".json")


def _sha256_file(p, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(str(p), "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _seal_write_manifest(d, names, drop=None, only_missing: bool = False, force: bool = False) -> dict:
    """把刚封口的段记进指纹台账（读-合并-写，原子替换）；`drop` = 被合并取代的老段（摘掉其指纹）。

    🔴 **`only_missing=True`（`seal --backfill` 用它，2026-10-17 独立验收 ① 后的收严）**：
    只补**台账里没有**的条目；**条目已存在且 sha256 与磁盘不一致 ⇒ 拒绝覆盖并点名**（`refused`）。
    为什么必须这样：指纹是「段未被改写」的**唯一凭据**；旧口径下 `--backfill` 无条件覆盖 ⇒
    一条 `追加一行 → backfill` 的命令序列就能把「已改写的段」洗成绿的（实测 sha 302dbfa5→234b122c 后仍 rc=0）。
    要覆盖只能显式 `force=True`（CLI 侧 `--force`），且**打显式警告**（不许静默）。
    返回 `{"written": [...], "refused": [{"name", "was", "now"}], "filled": [...]}`。
    """
    d = Path(d)
    out = {"written": [], "refused": [], "filled": []}
    if not names and not drop:
        return out
    mf = _seal_manifest_path(d.name)
    cur = {"day": d.name, "sealed": {}}
    try:
        cur.update(json.loads(mf.read_text(encoding="utf-8")))
    except Exception:                                            # noqa: BLE001
        pass
    sealed = cur.get("sealed") or {}
    for n in (drop or []):
        sealed.pop(n, None)                                      # 老段已被合并取代 ⇒ 指纹同步摘掉
    for n in names:
        p = d / n
        try:
            st = p.stat()
            now_sha = _sha256_file(p)
        except Exception as e:                                   # noqa: BLE001
            sealed[n] = {"error": str(e)[:120]}
            out["written"].append(n)
            continue
        old = sealed.get(n) or {}
        if only_missing and not force and old.get("sha256") and old.get("sha256") != now_sha:
            out["refused"].append({"name": n, "was": old.get("sha256", "")[:12],
                                   "now": now_sha[:12]})
            continue                                             # **拒绝覆盖**：内容变了 ⇒ 保留旧指纹（判据会红）
        filled = not old.get("sha256")
        sealed[n] = {"size": st.st_size, "mtime": round(st.st_mtime, 3), "sha256": now_sha}
        out["written"].append(n)
        if filled:
            out["filled"].append(n)
    cur["sealed"] = sealed
    cur["updated"] = _iso(time.time())
    try:
        mf.parent.mkdir(parents=True, exist_ok=True)
        tmp = mf.with_name(mf.name + ".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(str(tmp), str(mf))
    except Exception:                                            # noqa: BLE001 -- fail-open
        pass
    return out


def sweep(root=None, max_age: float = None, days: int = 2, dry: bool = False, own_key=None) -> dict:
    """机会式封口合并（任何进程/CLI 可调）：只碰最近 `days` 天的在写段。**无锁、无重试。**"""
    root = _log_dir(root)
    tot = {"days": [], "sealed": 0, "merged_inputs": 0, "records": 0, "skipped_open": 0,
           "bad_tail": 0, "undeleted": 0, "compacted": 0, "errors": 0}
    for dname, dpath in _day_dirs(days, None, root):
        r = seal_day(dpath, max_age=max_age, dry=dry, own_key=own_key)
        tot["days"].append({"day": dname, "sealed": len(r["sealed"]),
                            "merged_inputs": r["merged_inputs"], "records": r["records"],
                            "skipped_open": len(r["skipped_open"]),
                            "bad_tail": len(r["bad_tail"]), "undeleted": len(r["undeleted"]),
                            "compacted": r["compacted"], "errors": len(r["errors"])})
        for k in ("sealed",):
            tot[k] += len(r[k])
        for k in ("merged_inputs", "records", "compacted"):
            tot[k] += r[k]
        tot["skipped_open"] += len(r["skipped_open"])
        tot["bad_tail"] += len(r["bad_tail"])
        tot["undeleted"] += len(r["undeleted"])
        tot["errors"] += len(r["errors"])
    return tot

def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, CST).isoformat(timespec="milliseconds")


def _fmt_val(v) -> str:
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    except Exception:                                            # noqa: BLE001
        return str(v)


class _TeeStream:
    """把脚本既有的 print 逐行同时落盘（人读字节不变：先写原流，再记一条 quiet 记录）。

    用途：存量脚本"改不动调用点"时一行接入（_LOG.tee()）。tee 在 setup **之后**替换 sys.stdout，
    而 console handler 早已抓住原流 —— 故日志写入不会回流到自己，无递归。
    """

    def __init__(self, stream, log, cap: int = 20000):
        self._s = stream
        self._log = log
        self._buf = ""
        self._n = 0
        self._cap = cap

    def write(self, text):
        rv = self._s.write(text)
        try:
            self._buf += text if isinstance(text, str) else str(text)
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                if self._n < self._cap:
                    self._n += 1
                    self._log.info(line.rstrip("\r"), quiet=True)
                elif self._n == self._cap:
                    self._n += 1
                    self._log.warn("人读行已达 %d 条上限，后续不再落盘（人读输出不受影响）" % self._cap,
                                   event="out.cap", quiet=True)
        except Exception:                                        # noqa: BLE001
            pass
        return rv

    def flush(self):
        try:
            self._s.flush()
        except Exception:                                        # noqa: BLE001
            pass

    def __getattr__(self, name):
        return getattr(self._s, name)


class _SafeStream:
    """console 兜底：Windows 管道/重定向下 Python 按 locale(cp936) 编码，遇上 ⚠️/✓ 会
    UnicodeEncodeError；而 fail-open 下 logging.raiseExceptions=False 会把**整条记录静默吞掉**
    —— 人读输出凭空消失比报错更糟（会训练人忽略告警）。故包一层：仅在编码失败时按流编码降级替换，
    正常路径字节不变。"""

    def __init__(self, stream):
        self._s = stream

    def write(self, text):
        try:
            return self._s.write(text)
        except UnicodeEncodeError:
            enc = getattr(self._s, "encoding", None) or "utf-8"
            return self._s.write(text.encode(enc, "replace").decode(enc, "replace"))

    def flush(self):
        try:
            self._s.flush()
        except Exception:                                        # noqa: BLE001
            pass

    def __getattr__(self, name):
        return getattr(self._s, name)


class _HumanFormatter(logging.Formatter):
    """人读格式（契约 §2.3）：INFO 与旧实现逐字节一致，其余级别加前缀。"""

    def format(self, record) -> str:
        a = getattr(record, "_adata", None) or {}
        stamp = time.strftime("%H:%M:%S", time.localtime(record.created))
        lvl = a.get("level", "INFO")
        prefix = "" if lvl == "INFO" else ("DBG " if lvl == "DEBUG" else lvl + " ")
        line = "[" + stamp + "] " + prefix + record.getMessage()
        data = a.get("data") or {}
        if data:
            line += "".join(" " + str(k) + "=" + _fmt_val(v) for k, v in data.items())
        err = a.get("err") or {}
        if err.get("tb"):
            line += "\n" + str(err["tb"]).rstrip("\n")
        return line


class _JsonFormatter(logging.Formatter):
    """文件格式：单行 JSON（契约 §2.2）；中文原样（文件不是 stdout 管道，无 GBK 歧义）。"""

    def __init__(self, run: _Run):
        super().__init__()
        self.run = run

    def format(self, record) -> str:
        a = getattr(record, "_adata", None) or {}
        obj = {
            "schema": SCHEMA,
            "ts": _iso(record.created),
            "level": a.get("level", "INFO"),
            "logger": a.get("logger", ""),
            "event": a.get("event", "msg"),
            "msg": record.getMessage(),
            "run_id": self.run.run_id,
            "pid": os.getpid(),
            "seq": a.get("seq") if a.get("seq") is not None else next(self.run.seq),
        }
        for k in ("chain_id", "dur_ms", "rc", "ok", "data", "err"):
            v = a.get(k)
            if v not in (None, {}, ""):
                obj[k] = v
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- Log
class Log:
    """一次运行（run）的日志句柄。log("...") 等价 log.info("...")（兼容旧 def log）。"""

    def __init__(self, command: str, run: _Run):
        self.command = command
        # ⚠️ 属性名必须是 _run：叫 self.run 会把后面的 Log.run() 方法**遮蔽**掉
        # （实测 TypeError: '_Run' object is not callable —— 收尾包装全部失效）
        self._run = run
        self.level = _norm_level(None)

    # ---- 内部 ----
    def _emit(self, level: str, msg: str = "", event: str = "msg", **fields) -> None:
        if LEVELS.get(level, 20) < LEVELS.get(self.level, 20):
            return
        try:
            run = self._run
            data = fields.pop("data", None) or {}
            dur_ms = fields.pop("dur_ms", None)
            rc = fields.pop("rc", None)
            ok = fields.pop("ok", None)
            err = fields.pop("err", None)
            # quiet：只落盘、不上 console。run.start/finish/abort 恒 quiet ——
            # 这是"接入不改既有 stdout（逐字节）"的实现要点：脚本自己的人读输出照旧，
            # 收尾信息只在文件里（要看就 log.done(rc, quiet=False) 显式打开）。
            quiet = fields.pop("quiet", None)
            if quiet is None:
                quiet = event in ("run.start", "run.finish", "run.abort")
            if not isinstance(data, dict):
                data = {"data": data}
            data = _redact(data)
            for k, v in fields.items():
                if v is not None:
                    data = {**data, k: _redact(v, k)}
            # ⚠️ seq 必须在这里（每记录一次）分配，**不能**放到 formatter 里：
            # RotatingFileHandler.shouldRollover() 会自己再调一次 self.format(record) 估字节数，
            # 于是 formatter 被调用两次 ⇒ 在 formatter 里 next() 会跳号（实测 seq=1,3,5,…803）。
            seq = next(run.seq)
            extra = {
                "level": level, "logger": self.command, "event": event, "data": data or None,
                "dur_ms": dur_ms, "rc": rc, "ok": ok, "err": _redact(err),
                "chain_id": os.environ.get("ADATA_CHAIN_ID") or None,
                "quiet": bool(quiet), "seq": seq,
            }
            run.counts[level] = run.counts.get(level, 0) + 1
            run.logger.log(LEVELS[level], _redact_text(str(msg)), extra={"_adata": extra})
        except Exception:                                        # noqa: BLE001 -- fail-open
            pass

    # ---- 基本级别 ----
    def debug(self, msg: str = "", **fields) -> None:
        self._emit("DEBUG", msg, **fields)

    def info(self, msg: str = "", **fields) -> None:
        self._emit("INFO", msg, **fields)

    def warn(self, msg: str = "", **fields) -> None:
        self._emit("WARN", msg, **fields)

    warning = warn

    def error(self, msg: str = "", **fields) -> None:
        self._emit("ERROR", msg, **fields)

    def critical(self, msg: str = "", **fields) -> None:
        self._emit("CRITICAL", msg, **fields)

    def exception(self, msg: str = "", exc=None, **fields) -> None:
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) if exc else traceback.format_exc()
        err = {"type": type(exc).__name__ if exc else "Exception", "msg": str(exc or "")[:400], "tb": tb[-8000:]}
        self._emit("ERROR", msg or err["msg"] or "异常", event="error", err=err, **fields)

    # ---- 结构事件 ----
    def event(self, kind: str, msg: str = "", **fields) -> None:
        self._emit("INFO", msg, event=kind, **fields)

    def step(self, name: str, **fields):
        return _Step(self, name, fields)

    timer = step

    def done(self, rc: int = 0, **fields) -> int:
        """收尾：写 run.finish（rc/dur_ms/各级计数）。返回 rc，便于 raise SystemExit(log.done(main()))。"""
        run = self._run
        try:
            if not run.finished:
                run.finished = True
                dur = int((time.time() - run.t0) * 1000)
                self._emit("INFO", "结束 rc=" + str(rc), event="run.finish", rc=int(rc), dur_ms=dur,
                           data={"counts": dict(run.counts), **fields})
                self._flush()
        except Exception:                                        # noqa: BLE001
            pass
        return rc

    finish = done

    def run(self, fn, *args, **kw):
        """收尾包装：rc 落账后再按原样抛 SystemExit / 原异常。接入写法 raise SystemExit(_LOG.run(main))。

        覆盖三种收尾：main 正常返回 / main 内部 sys.exit / main 抛未捕获异常。
        done() 幂等 —— 若 sys.exit 兜底补丁已经记过账，这里不会重复。
        """
        try:
            rc = fn(*args, **kw)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
            self.done(code)
            raise
        except BaseException as e:                               # noqa: BLE001
            self.exception("未捕获异常", exc=e)
            self.done(3)
            raise
        return self.done(rc if isinstance(rc, int) else 0)

    def tee(self, also_stderr: bool = False):
        """把本进程 stdout（可选 stderr）逐行同时落盘；人读输出字节不变。存量脚本一行接入用。"""
        try:
            if not isinstance(sys.stdout, _TeeStream) and sys.stdout is not None:
                sys.stdout = _TeeStream(sys.stdout, self)
            if also_stderr and not isinstance(sys.stderr, _TeeStream) and sys.stderr is not None:
                sys.stderr = _TeeStream(sys.stderr, self)
        except Exception:                                        # noqa: BLE001
            pass
        return self

    def _flush(self) -> None:
        for h in list(self._run.logger.handlers):
            try:
                h.flush()
            except Exception:                                    # noqa: BLE001
                pass

    @property
    def path(self) -> str:
        # 分段模式：句柄会随阈值/封口滚到下一个段 ⇒ 必须报**当前段**（`_run.path` 是建 run 时那一个）。
        h = self._run.handler
        p = getattr(h, "path", None)
        if p is not None:
            return str(p)
        return str(self._run.path) if self._run.path else ""

    @property
    def run_id(self) -> str:
        return self._run.run_id

    def __call__(self, msg: str = "", **fields) -> None:
        self.info(msg, **fields)


class _Step:
    """with log.step("③ 复权入库"): ... -> step.start / step.finish(ok, dur_ms)；异常照旧外抛。"""

    def __init__(self, log: Log, name: str, fields: dict):
        self.log, self.name, self.fields = log, name, fields
        self.t0 = time.time()

    def __enter__(self):
        self.log.event("step.start", self.name, **self.fields)
        return self

    def __exit__(self, et, ev, tb):
        dur = int((time.time() - self.t0) * 1000)
        if et is None:
            self.log._emit("INFO", self.name + " 完成", event="step.finish", dur_ms=dur, ok=True, **self.fields)
        else:
            self.log._emit("ERROR", self.name + " 失败：" + str(ev), event="step.finish", dur_ms=dur, ok=False,
                           err={"type": getattr(et, "__name__", str(et)), "msg": str(ev)[:400],
                                "tb": "".join(traceback.format_exception(et, ev, tb))[-8000:]})
        return False


def _make_run(command: str, directory: Path, file_on: bool, max_mb: float):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    run_id = os.environ.get("ADATA_RUN_ID") or (stamp + "-" + str(os.getpid()) + "-" + _slug(command))
    day = time.strftime("%Y-%m-%d")
    path = None
    handler = None
    if file_on:
        try:
            d = directory / day
            d.mkdir(parents=True, exist_ok=True)
            if segment_enabled():
                # 分段（2026-10-17 老板定案 ②）：**每进程一个段**（键带 WRITER_TAG）⇒ 单写者、无锁。
                # 目标键 = chain-<id> 或 misc（见 seg_key 的 O1 说明）；满阈值在 emit 里滚到下一个 seq。
                # 阈值取**两者较小**：`ADATA_LOG_SEG_MB`（段专用旋钮，缺省 8MB）与调用侧 `max_mb`
                # （`ADATA_LOG_MAX_MB`，旧语义=「单个文件不许涨过它」）—— 旧旋钮继续有效，不出现两个口径打架。
                handler = _SegmentHandler(d, writer_seg_key(seg_key(command)),
                                          int(min(_seg_mb(), max_mb) * 1024 * 1024))
                path = handler.path
                maybe_sweep(directory)                            # 机会式合并（节流 + 尽力而为，不阻塞）
            else:
                path = d / (run_id + ".jsonl")
                from logging.handlers import RotatingFileHandler
                # mode="w"：同名 run（复跑/显式 ADATA_RUN_ID）**截断新建**，不追加 ——
                # 追加会让 L2 判据看到「1..N 之后又接 1..M」；Rust 侧同为截断创建（契约 §2.1）。
                handler = RotatingFileHandler(str(path), mode="w", maxBytes=int(max_mb * 1024 * 1024),
                                              backupCount=2, encoding="utf-8", delay=True)
        except Exception:                                        # noqa: BLE001 -- fail-open
            handler, path = None, None
    return _Run(run_id, directory, path), handler


def force_utf8(stream=None) -> None:
    r"""把输出流切成 UTF-8（`errors="replace"`）—— **接入日志的脚本自动获得**（见 `setup`）。

    为什么必须是**公共设施**而不是各脚本各写一遍（2026-10-15 两次实测事故）：
      · `日更机械.py --with-lock` 排队时打印 `⏳`（`\u23f3`）⇒ Windows **计划任务的命令行不带
        `PYTHONIOENCODING`** ⇒ stdout=gbk(cp936) ⇒ `UnicodeEncodeError` ⇒ **"排队等锁"变成"崩溃"**；
      · `门禁可信度.py` 打印 `⇒`（`\u21d2`）⇒ 被管道/重定向接管时**同样崩**（实测 rc=1），
        而它正是门禁的一个域入口。
    实测范围：全仓**21 个脚本**会打印 GBK 编码不下的字符（`⇒ ✓ ✗ ⏳ 🔴` 等），且多数没有守卫
    ⇒ 这是**一类**缺陷，不是一处。放在 `setup()` 里 = 所有接日志的脚本一次性获得防护
    （`errors="replace"` 保证怪字符最多显示成 `?`，**永不再让脚本崩**）。
    """
    for s in ([stream] if stream is not None else (sys.stdout, sys.stderr)):
        if s is None:
            continue
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                            # noqa: BLE001
            pass


def setup(command: str, *, level=None, console=None, file=None,
          dir=None, max_mb=None, console_stream=None, run_start: bool = True, argv=None) -> Log:
    """建立/复用本进程的日志句柄。幂等；任何失败都降级为 console-only，绝不抛异常。

    command：命令名（写进每条的 logger 字段；质检脚本传脚本名即可）。

    🔴 本函数**顺带把 stdout/stderr 切成 UTF-8**（见 `force_utf8`）—— 这是接入日志的免费收益：
    计划任务不带 `PYTHONIOENCODING` 时 stdout=gbk，脚本里任何一个 `✓`/`⏳` 都会让它崩在打印上。
    """
    force_utf8()
    global _RUN
    name = _slug(command)
    with _LOCK:
        if name in _LOGS and _RUN is not None:
            return _LOGS[name]
        _load_token_file()
        for extra in (os.environ.get("ADATA_LOG_SECRETS") or "").split(","):
            register_secret(extra)
        file_on = _env_bool("ADATA_LOG", True) if file is None else bool(file)
        if _RUN is None:
            run, handler = _make_run(name, _log_dir(dir), file_on,
                                     max_mb or _env_float("ADATA_LOG_MAX_MB", DEFAULT_MAX_MB))
            run.handler = handler
            run.logger.setLevel(logging.DEBUG)
            run.logger.propagate = False
            if console is None:
                console = _env_bool("ADATA_LOG_CONSOLE", True)
            stream = console_stream if console_stream is not None else sys.stdout
            if console and stream is not None:
                try:
                    h = logging.StreamHandler(_SafeStream(stream))
                    h.setFormatter(_HumanFormatter())
                    h.addFilter(lambda rec: not (getattr(rec, "_adata", None) or {}).get("quiet"))
                    run.logger.addHandler(h)
                except Exception:                                # noqa: BLE001
                    pass
            if handler is not None:
                try:
                    handler.setFormatter(_JsonFormatter(run))
                    run.logger.addHandler(handler)
                except Exception:                                # noqa: BLE001
                    pass
            logging.raiseExceptions = False                       # fail-open：写盘异常不喷 stderr
            _RUN = run
            _install_hooks()
            _patch_sys_exit()
        log = Log(name, _RUN)
        log.level = _norm_level(level)
        _LOGS[name] = log
        if run_start:
            log.event("run.start", "开始：" + name, data={
                "argv": list((argv if argv is not None else sys.argv[1:]) or []),
                "cwd": os.getcwd(), "level": log.level,
                "file": _RUN.path.name if _RUN.path else None,
            })
        return log


def get(command: str = "") -> Log:
    """取已建立的句柄（未建立则用第一个；都没有则按 name 建一个）。"""
    if command and _slug(command) in _LOGS:
        return _LOGS[_slug(command)]
    if _LOGS:
        return next(iter(_LOGS.values()))
    return setup(command or "run", run_start=False)


def _install_hooks() -> None:
    global _HOOKS_INSTALLED, _ORIG_EXCEPTHOOK
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True
    _ORIG_EXCEPTHOOK = sys.excepthook

    def _hook(et, ev, tb):
        try:
            if _LOGS:
                lg = next(iter(_LOGS.values()))
                tb_s = "".join(traceback.format_exception(et, ev, tb))[-8000:]
                lg._emit("ERROR", "未捕获异常：" + str(ev), event="error",
                         err={"type": getattr(et, "__name__", str(et)), "msg": str(ev)[:400], "tb": tb_s})
        except Exception:                                        # noqa: BLE001
            pass
        if _ORIG_EXCEPTHOOK:
            _ORIG_EXCEPTHOOK(et, ev, tb)

    sys.excepthook = _hook
    try:
        def _thook(args):
            try:
                if _LOGS:
                    lg = next(iter(_LOGS.values()))
                    tb_s = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))[-8000:]
                    tname = args.thread.name if args.thread else "?"
                    lg._emit("ERROR", "线程 " + tname + " 未捕获异常：" + str(args.exc_value), event="error",
                             err={"type": getattr(args.exc_type, "__name__", ""),
                                  "msg": str(args.exc_value)[:400], "tb": tb_s})
            except Exception:                                    # noqa: BLE001
                pass
        threading.excepthook = _thook
    except Exception:                                            # noqa: BLE001
        pass

    def _atexit():
        try:
            if _RUN is not None and not _RUN.finished:
                _RUN.finished = True
                for lg in list(_LOGS.values())[:1]:
                    lg._emit("WARN", "进程退出但未调用 log.done(rc)：rc 未知", event="run.abort",
                             dur_ms=int((time.time() - _RUN.t0) * 1000), data={"counts": dict(_RUN.counts)})
                    lg._flush()
        except Exception:                                        # noqa: BLE001
            pass

    atexit.register(_atexit)


_EXIT_PATCHED = False


def _patch_sys_exit() -> None:
    """兜底：sys.exit(x) 是脚本最常见的收尾风格（且往往在 main 内部）——不包一层就拿不到 rc，
    那些脚本会永远显示"未收尾"（把真崩溃淹没在噪声里）。包装只多写一条 run.finish，行为不变。"""
    global _EXIT_PATCHED
    if _EXIT_PATCHED:
        return
    _EXIT_PATCHED = True
    orig = sys.exit

    def _exit(code=0, /):
        try:
            lg = next(iter(_LOGS.values()), None)
            if lg is not None:
                lg.done(code if isinstance(code, int) else 0)
        except Exception:                                        # noqa: BLE001
            pass
        orig(code)

    sys.exit = _exit


def _reset_for_test() -> None:
    """仅供自检/测试：拆掉本进程的句柄与缓存（真实运行不要调）。"""
    global _RUN, _HOOKS_INSTALLED, _ORIG_EXCEPTHOOK
    with _LOCK:
        if _RUN is not None:
            for h in list(_RUN.logger.handlers):
                try:
                    h.close()
                    _RUN.logger.removeHandler(h)
                except Exception:                                # noqa: BLE001
                    pass
        _RUN = None
        _LOGS.clear()
        _HOOKS_INSTALLED = False
        _ORIG_EXCEPTHOOK = None


# ---------------------------------------------------------------- 读取 / 分析 / 剪枝
class RunInfo:
    __slots__ = ("run_id", "day", "path", "files", "command", "start", "end", "rc", "finished",
                 "counts", "n", "bytes", "bad_lines", "truncated")

    def __init__(self, run_id: str, day: str, path: Path):
        self.run_id, self.day, self.path = run_id, day, path
        self.files = []
        self.command = run_id.split("-", 2)[-1] if run_id.count("-") >= 2 else run_id
        self.start = self.end = ""
        self.rc = None
        self.finished = False
        self.counts = {}
        self.n = 0
        self.bytes = 0
        self.bad_lines = 0
        self.truncated = False

    @property
    def ms(self):
        try:
            a = datetime.fromisoformat(self.start)
            b = datetime.fromisoformat(self.end)
            return int((b - a).total_seconds() * 1000)
        except Exception:                                        # noqa: BLE001
            return None

    def as_dict(self) -> dict:
        return {"run_id": self.run_id, "day": self.day, "command": self.command, "start": self.start,
                "ms": self.ms, "rc": self.rc, "finished": self.finished, "n": self.n,
                "levels": {k: v for k, v in sorted(self.counts.items()) if k in ("WARN", "ERROR", "CRITICAL")},
                "bytes": self.bytes, "file": str(self.path), "bad_lines": self.bad_lines,
                "truncated": self.truncated}



def _log_file_names(d: Path):
    """一个日目录里**要读的日志文件**：段（.jsonl / .jsonl.tmp）+ 旧「一 run 一文件」（含 .1/.2 后备）。"""
    try:
        return sorted([n for n in os.listdir(str(d)) if ".jsonl" in n and (d / n).is_file()])
    except Exception:                                            # noqa: BLE001
        return []


def _is_sealed(name: str) -> bool:
    return name.endswith(".jsonl") and not name.endswith(SEG_TMP_SUFFIX)


def _feed_rec(out: dict, d: Path, fp: Path, line: str, is_last: bool, tolerate_tail: bool,
              max_lines: int, diag: dict, nbytes: int, fsp: str = None) -> None:
    """一行记录 → 归到它的 `run_id`（**聚合**读法的核心；旧的「一 run 一文件」也走这里）。"""
    line = line.rstrip("\n")
    if not line.strip():
        return None
    try:
        rec = json.loads(line)
    except Exception:                                            # noqa: BLE001
        if is_last and tolerate_tail:
            diag["truncated_tail"] += 1        # 在写段（.tmp）的末行：可能写一半 ⇒ 容忍
        else:
            diag["bad_lines"] += 1             # 已封口段/中间坏行 ⇒ L2 要红
        return None
    rid = str(rec.get("run_id") or "")
    if not rid:
        diag["no_run_id"] += 1
        return None
    info = out.get(rid)
    if info is None:
        if len(out) >= max_lines:
            diag["runs_capped"] += 1
            return
        info = RunInfo(rid, d.name, fp)
        out[rid] = info
    if info.n >= max_lines:
        return rid
    info.n += 1
    info.bytes += nbytes
    # ⚠️ 每 record 一次 `str(fp)` + list 成员检查会让读侧慢一截（实测 0.33s/80k 行中最贵的一处）：
    # 每文件算一次路径串，并只跟**末元素**比（记录是顺序扫的，同一文件连续）
    fsp = fsp or str(fp)
    if not info.files or info.files[-1] != fsp:
        info.files.append(fsp)
    lvl = str(rec.get("level") or "?")
    info.counts[lvl] = info.counts.get(lvl, 0) + 1
    ts = str(rec.get("ts") or "")
    if ts and not info.start:
        info.start = ts
    if ts:
        info.end = ts
    if rec.get("logger"):
        info.command = str(rec["logger"])
    if rec.get("event") == "run.finish":
        info.finished = True
        info.rc = rec.get("rc")
    return rid


def _scan_dir(d: Path, names, max_lines: int = 400000):
    """扫一个日目录，**按 run_id 聚合**返回 `(runs, diag)`。

    为什么改成聚合（2026-10-17 分段）：新形态下**一个段文件里有几千个 run**（`seg-<key>-NNNN.jsonl`），
    旧的「文件名 == run_id」假设不再成立；同时**必须继续读旧布局**（历史 6 天、以及从快照恢复的旧仓）。
    两种布局共用这条路径 ⇒ 对拍（判据 2）比的是同一份记录、两种落盘形态。
    """
    out, diag = {}, {"bad_lines": 0, "truncated_tail": 0, "no_run_id": 0, "runs_capped": 0, "files": 0}
    for n in names:
        fp = d / n
        diag["files"] += 1
        # 末行可截断的只有「在写的东西」：① 段模式的 `.tmp`；② 旧布局的单 run 活文件（无 `.N` 后缀）。
        # **已封口段（.jsonl）与旧的 .1/.2 后备一律不许有坏行** —— L2 判据核心（比旧口径更严）。
        tolerate_tail = bool(n.endswith(SEG_TMP_SUFFIX) or (
            not SEG_NAME_RE.match(n) and n.endswith(".jsonl") and not re.search(r"\.jsonl\.\d+$", n)))
        is_seg = bool(SEG_NAME_RE.match(n))
        bad_here, last_rid, tail_cut = 0, None, False
        fsp = str(fp)
        try:
            with open(fsp, "r", encoding="utf-8", errors="replace") as f:
                pend = None
                for line in f:
                    if pend is not None:
                        rid = _feed_rec(out, d, fp, pend, False, tolerate_tail, max_lines, diag, len(pend), fsp)
                        last_rid = rid or last_rid
                        if rid is None and pend.strip():
                            bad_here += 1
                    pend = line
                if pend is not None:
                    rid = _feed_rec(out, d, fp, pend, True, tolerate_tail, max_lines, diag, len(pend), fsp)
                    last_rid = rid or last_rid
                    if rid is None and pend.strip() and not tolerate_tail:
                        bad_here += 1
                    elif rid is None and pend.strip() and tolerate_tail:
                        tail_cut = True
        except Exception:                                        # noqa: BLE001
            continue
        # **旧布局（一 run 一文件）**：坏行/末行截断能明确归到那个 run 头上 ⇒ 归（保住旧口径的
        # per-run bad_lines/truncated）。**段布局**归不了（一个文件是多个 run 共享的）⇒ 只记在 diag，
        # 由判据 L2/L9 按文件级口径判（已封口段一行坏行都不许有）。
        if not is_seg and last_rid and (bad_here or tail_cut):
            tgt = out.get(last_rid)
            if tgt is not None:
                tgt.bad_lines += bad_here
                if tail_cut:
                    tgt.truncated = True
    return out, diag


def _scan_run(d: Path, run_id: str, names, max_lines: int = 400000) -> RunInfo:
    """单 run 读法（**自检与历史调用点用**）：只从目录里挑这个 run 的记录聚合。"""
    fs = [n for n in names if (run_id + ".jsonl") in n or SEG_NAME_RE.match(n)]
    runs, _diag = _scan_dir(d, fs or list(names), max_lines)
    if run_id in runs:
        return runs[run_id]
    # 夹具兼容：旧口径下「文件里的记录」就是那个 run 的（记录内的 run_id 可能与文件名不同）
    # ⇒ 精确匹配不到就把这份文件里读到的所有记录并成一个 RunInfo（与旧 `_scan_run` 同语义）。
    info = RunInfo(run_id, d.name, d)
    for other in runs.values():
        info.n += other.n
        info.bytes += other.bytes
        for k, v in other.counts.items():
            info.counts[k] = info.counts.get(k, 0) + v
        info.files = list(dict.fromkeys(info.files + other.files))
        info.start = info.start or other.start
        info.end = other.end or info.end
        info.bad_lines += other.bad_lines
        info.truncated = info.truncated or other.truncated
        if other.finished:
            info.finished, info.rc = True, other.rc
    return info


def _run_files(d: Path, run_id: str, all_names):
    """一个 run 的读写次序（旧布局）：后备文件（.N，越旧越先）-> 当前文件。"""
    names = [n for n in all_names if n.startswith(run_id + ".jsonl")]

    def key(n: str):
        m = re.search(r"\.jsonl\.(\d+)$", n)
        return int(m.group(1)) if m else 0

    return [d / n for n in sorted(names, key=key, reverse=True)]


def _feed(info: RunInfo, line: str, is_last: bool, max_lines: int) -> None:
    """把一行喂进 RunInfo；解析不了的：最新文件的最末行 = 截断（容忍），其余 = bad_lines（L2 要红）。"""
    if info.n >= max_lines:
        return
    line = line.rstrip("\n")
    if not line.strip():
        return
    try:
        rec = json.loads(line)
    except Exception:                                            # noqa: BLE001
        if is_last:
            info.truncated = True
        else:
            info.bad_lines += 1
        return
    info.n += 1
    lvl = str(rec.get("level") or "?")
    info.counts[lvl] = info.counts.get(lvl, 0) + 1
    ts = str(rec.get("ts") or "")
    if ts and not info.start:
        info.start = ts
    if ts:
        info.end = ts
    if rec.get("logger"):
        info.command = str(rec["logger"])
    if rec.get("event") == "run.finish":
        info.finished = True
        info.rc = rec.get("rc")


def _day_dirs(days: int = DEFAULT_DAYS, day=None, root=None):
    root = _log_dir(root)
    if day:
        p = root / day
        return [(day, p)] if p.is_dir() else []
    out = []
    if not root.is_dir():
        return out
    for p in root.iterdir():
        if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name):
            out.append((p.name, p))
    out.sort(key=lambda t: t[0], reverse=True)
    return out[: max(1, days)]


class RunList(list):
    """`iter_runs()` 的返回：**既是 list（向后兼容）**，又把「读到多少 / 总共多少 / 有没有被截断」说清楚。

    为什么要它（缺陷单 DEF-20261017-01）：旧 `iter_runs(max_files=4000)` 到顶即 `return`，
    既不报总数也不标注截断 ⇒ `list` 表头把**读取上限 4000** 印成**总数**
    （2026-10-15 逐文件真值 6838 run / 929 失败，工具只报 4000 / 405，**方向永远是少报**）。
    修法两条：① **总数不与读取解耦** —— 只列目录名先生成真总数（便宜，0.08s/6 天）；
    ② 读数（已读 / 截断 / 停在哪）随返回值一起交出去，消费方必须打出来。

    `stop_reason` 三态（**不许把三种停法混成一个词**）：
      · `complete` —— 窗口读完（已读 == 总数）
      · `budget`   —— **按需读**：调用方只要求 K 行（如 `list --limit`），扫描顺序=新→旧 ⇒
                      行集与全量扫描逐位一致；**不是截断**（读数不是"少于真相"，是"只取了要的那几行"）
      · `cap`      —— **真截断**：撞上 `max_files` 上限 ⇒ 之后的读数（失败数/未收尾数）**只是下界**
    """

    __slots__ = ("days", "day", "max_files", "scan_runs", "n_runs_total", "n_files_total",
                 "n_scanned", "n_files_scanned", "n_matched", "per_day", "stop_reason", "diag")

    def __init__(self, days=7, day=None, max_files=0, scan_runs=None):
        super().__init__()
        self.days = days
        self.day = day
        self.max_files = int(max_files)
        self.scan_runs = scan_runs
        self.n_runs_total = 0          # 窗口内 run 组总数（列目录真值，与读没读无关）
        self.n_files_total = 0         # 窗口内 run 文件总数（含轮转备份 .1/.2）
        self.n_scanned = 0             # 实际解析的 run 组数（**已读**）
        self.n_files_scanned = 0
        self.n_matched = 0             # 通过 --command 过滤后留下的（= len(self)）
        self.per_day = []              # [{day,n_runs,n_files,scanned,files_scanned,complete}]
        self.stop_reason = "complete"
        # 扫描诊断（分段时代）：坏行 / 在写段末行截断 / 缺 run_id / 段数超 max_lines。
        # **只报不判** —— 判据在 日志质检.py 的 L2/L9（这里若把坏行吃掉，判据就瞎了）。
        self.diag = {}

    # ---- 读数（消费方直接印这些；回归会查每个消费方都印了）
    @property
    def truncated(self) -> bool:
        """撞上限而停（**真截断**）—— 与"按需读"区分开。"""
        return self.stop_reason == "cap"

    def coverage(self) -> str:
        """`总数 M（已读 K）` —— **总数在前**：缺陷单第 6 段要的正是"别再让读取量冒充总数"。"""
        return "总数 %d（已读 %d/%d）" % (self.n_runs_total, self.n_scanned, self.n_runs_total)

    def status(self) -> str:
        """一行说清：**总数先行**（目录真值，与读没读无关）+ 已读 / 截断 / 为什么 / 怎么拿到更多。

        ⚠️ 顺序是有意的：旧缺陷正是"表头只有读取量" ⇒ 读者把读取量当总数。**总数必须打头**。
        """
        # ⚠️ 分段（2026-10-17）之后：**run 数必须读出来才知道**（一个段里含几千个 run），
        # 而**文件数**是「只列目录」就能得到的真值 ⇒ 两者都印；run 段措辞保持 DEF-01/-02 原样
        # （判据认 `总数 M` / `已读 K/M` / `截断：是|否` 这三个串），文件读数作为尾注追加。
        head = "总数 %d    已读 %d/%d" % (self.n_runs_total, self.n_scanned, self.n_runs_total)
        files_txt = "（本窗口 %d 个文件，已读 %d）" % (self.n_files_total, self.n_files_scanned)
        if self.stop_reason == "cap":
            return (head + "    截断：是（读取上限 %d 个文件已触顶 ⇒ 读数偏少；"
                    "提高用 --max-files 或 %s，单天读全用 --day <D>）%s"
                    % (self.max_files, ENV_MAX_FILES, files_txt))
        if self.stop_reason == "budget":
            return (head + "（按需读 %d 个：顺序=新→旧，只取显示所需）    截断：否"
                    "（全窗口读数用 stats，读全某天用 --day <D>）%s" % (self.n_scanned, files_txt))
        return head + "    截断：否（读取上限 %d 个文件）%s" % (self.max_files, files_txt)

    def status_short(self) -> str:
        """`总数 M / 已读 K/M` 的**短式**（缺陷单 DEF-20261017-01/-02 的判据认这个串）。"""
        return "总数 %d    已读 %d/%d" % (self.n_runs_total, self.n_scanned, self.n_runs_total)

    def incomplete_days(self) -> list:
        """没读全的天：[{day, n_runs, scanned}]（天然只会出现在新→旧的后段）。"""
        return [{"day": d["day"], "n_runs": d["n_runs"], "scanned": d["scanned"]}
                for d in self.per_day if not d["complete"]]

    def warn_lines(self) -> list:
        """截断时必须打出来的告警（消费方负责印；空列表 = 无话可说）。"""
        if self.stop_reason != "cap":
            return []
        inc = self.incomplete_days()
        days_txt = "、".join("%s(%d 个未读)" % (d["day"], d["n_runs"] - d["scanned"]) for d in inc[:6])
        out = ["⚠ 截断窗口：完整读到 %d 天，未读全：%s"
               % (len(self.per_day) - len(inc), days_txt or "（无）")]
        out.append("⚠ 失败/未收尾/级别计数在截断窗口下**只是下界**（只会少报、不会多报）——"
                   "要准数：--day <D> 单天读全，或 --max-files 提高上限")
        return out

    def as_dict(self) -> dict:
        return {"days": self.days, "day": self.day, "max_files": self.max_files,
                "n_runs_total": self.n_runs_total, "n_files_total": self.n_files_total,
                "n_scanned": self.n_scanned, "n_files_scanned": self.n_files_scanned,
                "n_matched": self.n_matched, "truncated": self.truncated,
                "stop_reason": self.stop_reason, "per_day": self.per_day,
                "days_incomplete": self.incomplete_days()}


def iter_runs(days: int = DEFAULT_DAYS, day=None, command=None, root=None, max_files=None,
              scan_runs=None) -> RunList:
    """按天窗口列 run（**新 → 旧**），带显式读数（见 `RunList`）。

    `max_files`：本次**最多解析几个 run 文件**（防内存，缺省 `DEFAULT_MAX_FILES` / 环境开关）。
    `scan_runs`：**按需读**预算 —— 只解析前 K 个 run 就收工（`list --limit` 用；扫描顺序=新→旧，
                 故前 K 行与"全量扫描后取前 K 行"**逐位一致**，回归里有对拍）。
    顺序：天倒序（`_day_dirs` 已是新→旧）→ 天内 run_id 倒序（run_id 前缀是时间戳 ⇒ 等价新→旧）。
    ⚠️ 旧实现的顺序是 `os.listdir` 的**磁盘顺序**，撞上限时截到的是**随机一段**（`tail latest` 会返回中段）
    —— 顺序确定性本身就是这条缺陷的一部分修法。
    """
    cap = resolve_max_files(max_files)
    out = RunList(days=days, day=day, max_files=cap, scan_runs=scan_runs)
    stopped = False
    budget = max(1, int(scan_runs)) if scan_runs is not None else None
    for dname, dpath in _day_dirs(days, day, root):
        names = _log_file_names(dpath)
        # 旧布局（一 run 一文件）能从**文件名**直接数出 run 组数（便宜、与读没读无关 —— 缺陷单
        # DEF-20261017-01 要的正是「总数是列目录真值」）；段文件里有多少 run **必须读**才知道。
        old_names = [n for n in names if not SEG_NAME_RE.match(n)]
        n_old_runs = len(set(n.split(".jsonl")[0] for n in old_names))
        entry = {"day": dname, "n_runs": n_old_runs, "n_files": len(names), "scanned": 0,
                 "files_scanned": 0, "complete": False}
        out.per_day.append(entry)
        out.n_files_total += len(names)
        if stopped:
            out.n_runs_total += n_old_runs                          # 已停：旧布局的总数仍是真值
            continue
        todo = names
        if cap and out.n_files_scanned + len(names) > cap:
            todo = names[: max(0, cap - out.n_files_scanned)]     # 撞上限：只读能读的那几个文件
            stopped = True
        runs, diag = _scan_dir(dpath, todo)
        for k, v in diag.items():
            out.diag[k] = out.diag.get(k, 0) + (v if isinstance(v, int) else 0)
        out.n_files_scanned += len(todo)
        entry["files_scanned"] = len(todo)
        entry["complete"] = (len(todo) == len(names))
        mis = sorted(runs.values(), key=lambda r: r.run_id, reverse=True)   # 新 → 旧
        entry["n_runs"] = n_old_runs + sum(1 for r in mis if SEG_NAME_RE.match(Path(r.files[0]).name) if r.files)
        before_len = len(out)
        for info in mis:
            out.n_scanned += 1
            if command and command not in (info.command, info.run_id):
                continue
            out.append(info)
        out.n_runs_total += entry["n_runs"]
        entry["scanned"] = len(mis)
        # ⚠️ **cap 优先于 budget**：两者同时成立时读数是「文件没读全」的下界 ⇒ 必须报 cap（真截断），
        # 报 budget 会把「少读」说成「只取所需」（DEF-20261017-01 的原始症状就是这个方向）。
        if budget is not None and len(out) > budget and not stopped:
            del out[budget:]                                     # 只取所需前 K 条（顺序=新→旧 ⇒ 与全量逐位一致）
            out.n_scanned = len(out)
            entry["scanned"] = max(0, len(out) - before_len)
            out.scan_runs = budget
            out.stop_reason = "budget"
            out.n_matched = len(out)
            for e in out.per_day:
                e["complete"] = (e["scanned"] == e["n_runs"])
            out.sort(key=lambda r: (r.day, r.run_id), reverse=True)
            return out
    out.n_matched = len(out)
    # 判"截断"的唯一口径 = **有没有哪个天没读全**（而不是"有没有撞到上限"）：
    # 单日文件数恰好 == 上限时，全部读到了 —— 那种情况判截断就是假红，而假红会训练人忽略告警。
    out.stop_reason = "complete" if all(e["complete"] for e in out.per_day) else "cap"
    out.sort(key=lambda r: (r.day, r.run_id), reverse=True)
    return out


def read_events(run: RunInfo, level=None, pattern=None, limit=None, tail: bool = False):
    min_lvl = LEVELS.get(_norm_level(level), 0) if level else 0
    rx = re.compile(pattern) if pattern else None
    evs = []
    for fp in run.files:
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:                            # noqa: BLE001
                        continue
                    if LEVELS.get(str(rec.get("level")), 20) < min_lvl:
                        continue
                    if rx is not None:
                        hay = " ".join([str(rec.get("msg", "")), str(rec.get("event", "")),
                                        _fmt_val(rec.get("data", {}))])
                        if not rx.search(hay):
                            continue
                    evs.append(rec)
        except Exception:                                        # noqa: BLE001
            continue
    if limit is not None:
        evs = evs[-limit:] if tail else evs[:limit]
    return evs


def prune(keep_days: int = DEFAULT_KEEP_DAYS, total_gb: float = DEFAULT_TOTAL_GB,
          dry_run: bool = True, root=None, now=None) -> dict:
    """保留剪枝（契约 §2.7）：先按天删旧，再按总量删最旧；今日与在跑文件永不删。"""
    root = _log_dir(root)
    now = now or time.time()
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    cutoff = time.strftime("%Y-%m-%d", time.localtime(now - (max(1, int(keep_days)) - 1) * 86400))
    deleted, kept = [], 0
    bytes_before = 0
    files = []
    for dname, dpath in _day_dirs(days=3650, root=root):
        try:
            for f in dpath.iterdir():
                if not f.is_file():
                    continue
                st = f.stat()
                bytes_before += st.st_size
                if dname < cutoff:
                    deleted.append({"path": str(f), "day": dname, "bytes": st.st_size, "reason": "age"})
                    if not dry_run:
                        try:
                            f.unlink()
                            dpath.rmdir()                        # 空了就收掉日目录（非空会 OSError，忽略）
                        except Exception:                        # noqa: BLE001
                            pass
                else:
                    files.append((st.st_mtime, f))
                    kept += 1
        except Exception:                                        # noqa: BLE001
            continue
    # 总量护栏：删最旧的，但今日目录 / 30 分钟内改过的（在跑的 run）绝不删
    total = sum(f.stat().st_size for _, f in files if f.exists())
    cap = int(total_gb * 1024 ** 3)
    if total > cap:
        for mt, f in sorted(files):
            if total <= cap:
                break
            if f.parent.name == today or (now - mt) < INFLIGHT_GUARD_S:
                continue
            try:
                sz = f.stat().st_size
            except Exception:                                    # noqa: BLE001
                continue
            deleted.append({"path": str(f), "day": f.parent.name, "bytes": sz, "reason": "size"})
            if not dry_run:
                try:
                    f.unlink()
                    total -= sz
                    kept -= 1
                except Exception:                                # noqa: BLE001
                    pass
            else:
                total -= sz
    after = bytes_before - sum(d["bytes"] for d in deleted)
    return {"root": str(root), "keep_days": int(keep_days), "total_gb": total_gb, "dry_run": bool(dry_run),
            "bytes_before": bytes_before, "bytes_after": max(0, after),
            "deleted": deleted, "deleted_n": len(deleted), "kept": kept}


# ---------------------------------------------------------------- 显示宽度 / 表格
def _w(s) -> int:
    """显示宽度（中文/全角算 2）—— 硬性约定 3：不能用 len() 补位。"""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in str(s))


def _pad(s, width: int, right: bool = False) -> str:
    s = str(s)
    gap = max(0, width - _w(s))
    return (" " * gap + s) if right else (s + " " * gap)


def _table(headers, rows, sep: str = "  ") -> str:
    widths = [max([_w(h[0])] + [_w(r[i]) for r in rows]) if rows else _w(h[0]) for i, h in enumerate(headers)]
    out = [sep.join(_pad(h[0], widths[i], h[1]) for i, h in enumerate(headers))]
    out.append(sep.join("-" * w for w in widths))
    for r in rows:
        out.append(sep.join(_pad(r[i], widths[i], headers[i][1]) for i in range(len(headers))))
    return "\n".join(out)


def _fmt_bytes(n: int) -> str:
    for unit, div in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= div:
            return "%.1f%s" % (n / div, unit)
    return str(n) + "B"


# ---------------------------------------------------------------- CLI
USAGE = __doc__

#: 子命令单一来源（`help --json` 与 F13 判据都读它；与下面的 KNOWN 一一对应）
SUBCOMMANDS = (
    ("list", "列出运行记录（--days/--day/--command/--limit）"),
    ("tail", "追最新记录（-n/--level）"),
    ("stats", "按命令/rc 统计（--days/--day）"),
    ("grep", "全文检索 JSONL（--run/--level/--limit）"),
    ("prune", "清理旧日志（--keep-days/--total-gb/--yes/--dry-run）"),
    ("seal", "分段封口 + 指纹（--day/--max-age/--backfill/--dry-run）"),
    ("path", "打印日志目录/今日文件路径"),
)

KNOWN = {
    "list": {"--days": True, "--day": True, "--command": True, "--limit": True,
             "--max-files": True, "--json": False},
    "tail": {"-n": True, "--level": True, "--max-files": True, "--json": False},
    "stats": {"--days": True, "--day": True, "--max-files": True, "--json": False},
    "grep": {"--days": True, "--level": True, "--limit": True, "--run": True,
             "--max-files": True, "--json": False},
    "prune": {"--keep-days": True, "--total-gb": True, "--yes": False, "--dry-run": False, "--json": False},
    "path": {"--json": False},
    # 分段封口（2026-10-17）：--day 指定某天；--max-age 秒（0 = 不设门槛，见旧即封）；--days 只扫最近 N 天；
    # --backfill 只补指纹不封口（历史封口段没有指纹时用）；--dry-run 只报计划。
    "seal": {"--day": True, "--max-age": True, "--days": True, "--backfill": False,
             "--force": False,   # 只对 --backfill 生效：覆盖已存在且不一致的指纹（危险，见 cmd_seal）
             "--dry-run": False, "--json": False},
}


def _max_files_opt(sub: str, opts) -> int:
    """`--max-files` → 生效上限；非法值 fail-closed（bad_args rc=2），不静默回落。"""
    try:
        return resolve_max_files(opts.get("--max-files"))
    except ValueError as e:
        print("bad_args: logs " + sub + " --max-files " + str(e), file=sys.stderr)
        raise SystemExit(2)


def _emit_env(command: str, ok: bool, data: dict, code: str = "", msg: str = "") -> None:
    env = {"schema": 1, "ok": bool(ok), "command": command}
    if ok:
        env["data"] = data
    else:
        env["error"] = {"code": code or "error", "message": msg}
    print(json.dumps(env))                                       # ASCII 转义：照 CLI 规范 §1


def _parse(sub: str, argv):
    known = KNOWN[sub]
    opts, pos, i = {}, [], 0
    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help"):
            print((USAGE or "").strip())
            raise SystemExit(0)
        if a.startswith("-"):
            if a not in known:
                print("bad_args: logs " + sub + " 未知参数 " + a + "（--help 看用法）", file=sys.stderr)
                raise SystemExit(2)
            if known[a]:
                if i + 1 >= len(argv):
                    print("bad_args: logs " + sub + " " + a + " 缺少值（--help 看用法）", file=sys.stderr)
                    raise SystemExit(2)
                opts[a] = argv[i + 1]
                i += 2
                continue
            opts[a] = True
            i += 1
            continue
        pos.append(a)
        i += 1
    return opts, pos


def _run_rows(runs, limit: int):
    rows = []
    for r in runs[:limit]:
        err = r.counts.get("ERROR", 0) + r.counts.get("CRITICAL", 0)
        warn = r.counts.get("WARN", 0)
        rows.append([r.day, r.command, (r.start or "")[11:19], r.ms if r.ms is not None else "-",
                     "-" if r.rc is None else r.rc, "Y" if r.finished else "N",
                     err, warn, r.n, _fmt_bytes(r.bytes)])
    return rows


def cmd_list(argv) -> int:
    opts, pos = _parse("list", argv)
    days = int(opts.get("--days", DEFAULT_DAYS))
    limit = int(opts.get("--limit", 40))
    cap = _max_files_opt("list", opts)
    cmd = opts.get("--command")
    # 按需读：不带 --command 时只解析显示所需的 K 行（顺序=新→旧 ⇒ 行集与全量扫描逐位一致）。
    # 带 --command 时不能这么省（过滤后可能凑不满 limit 行）⇒ 按上限扫全窗口。
    runs = iter_runs(days=days, day=opts.get("--day"), command=cmd, max_files=cap,
                     scan_runs=None if cmd else max(1, limit))
    if not opts.get("--json"):
        win = ("--day " + opts["--day"]) if opts.get("--day") else (str(days) + " 天")
        line = "日志根：" + str(_log_dir()) + "    窗口：" + win + "    运行数：" + runs.status()
        if cmd:
            line += "    匹配命令「" + str(cmd) + "」：" + str(len(runs)) + " 个"
        print(line)
        for w in runs.warn_lines():
            print("  " + w)
        if runs:
            print(_table([("日期", False), ("命令", False), ("起", False), ("耗时ms", True), ("rc", True),
                          ("完成", False), ("E", True), ("W", True), ("条", True), ("体积", True)],
                         _run_rows(runs, limit)))
        else:
            print("（该窗口内没有日志 —— 脚本还没接入或 ADATA_LOG=0）")
    if opts.get("--json"):
        # truncated_by_limit：**窗口里匹配的 run 总数** − 显示条数（按需读下也要说真话 ⇒ 用真总数）
        matched_total = runs.n_matched if cmd else runs.n_runs_total
        _emit_env("logs list", True, {"n": len(runs), "days": days, "root": str(_log_dir()),
                                      "runs": [r.as_dict() for r in runs[:limit]],
                                      **runs.as_dict(),
                                      "truncated_by_limit": max(0, matched_total - limit)})
    return 0


def cmd_tail(argv) -> int:
    opts, pos = _parse("tail", argv)
    want = pos[0] if pos else "latest"
    cap = _max_files_opt("tail", opts)
    # `latest` 只要最新那一个 run（扫描顺序=新→旧 ⇒ 读 1 个就够，不必扫 14 天 ≈ 11s）；
    # 指名 run_id 则要能在窗口里找到 ⇒ 按上限扫（截断时下面的 not-found 文案要说清"可能是没读到"）。
    latest = (want == "latest")
    runs = iter_runs(days=14, max_files=cap, scan_runs=1 if latest else None)
    run = None
    if latest:
        run = runs[0] if runs else None
    else:
        for r in runs:
            if r.run_id == want or want in r.run_id:
                run = r
                break
    if run is None:
        why = "窗口被上限截断（已读 %d/总数 %d）⇒ 也可能只是**没读到**：加 --max-files 或 --day" % (
            runs.n_scanned, runs.n_runs_total) if runs.truncated else "窗口内确实没有"
        print("rejected: 找不到运行 " + want + "（日志根 " + str(_log_dir()) + "；" + why + "）", file=sys.stderr)
        if opts.get("--json"):
            _emit_env("logs tail", False, {}, "rejected", "找不到运行 " + want)
        return 1
    n = int(opts.get("-n", 30))
    evs = read_events(run, level=opts.get("--level"), limit=n, tail=True)
    if not opts.get("--json"):
        print("run_id：" + run.run_id + "    " + run.command + "    " + run.day +
              "    事件 " + str(run.n) + " 条    rc=" + str(run.rc if run.rc is not None else "-") +
              "    文件 " + str(run.path) +
              ("    （窗口 " + runs.coverage() + "）" if runs.truncated else ""))
        print(_table([("seq", True), ("时刻", False), ("级别", False), ("事件", False), ("消息", False)],
                     [[e.get("seq", "-"), str(e.get("ts", ""))[11:23], e.get("level", ""),
                       e.get("event", ""), str(e.get("msg", ""))[:100]] for e in evs]))
    if opts.get("--json"):
        _emit_env("logs tail", True, {"run_id": run.run_id, "n": len(evs), "events": evs,
                                      **runs.as_dict()})
    return 0


def cmd_stats(argv) -> int:
    opts, pos = _parse("stats", argv)
    days = int(opts.get("--days", DEFAULT_DAYS))
    cap = _max_files_opt("stats", opts)
    # stats 是**聚合**读数 ⇒ 不能按需读，一律按上限扫全窗口（截断时必须显式报警，见下）
    runs = iter_runs(days=days, day=opts.get("--day"), max_files=cap)
    by_day, by_cmd, by_lvl = {}, {}, {}
    failed, unfinished = [], []
    total_bytes = 0
    for r in runs:
        d = by_day.setdefault(r.day, {"day": r.day, "runs": 0, "error": 0, "warn": 0, "ms": 0,
                                      "failed": [], "unfinished": [], "complete": True})
        d["runs"] += 1
        d["error"] += r.counts.get("ERROR", 0) + r.counts.get("CRITICAL", 0)
        d["warn"] += r.counts.get("WARN", 0)
        d["ms"] += r.ms or 0
        c = by_cmd.setdefault(r.command, {"command": r.command, "runs": 0, "error": 0, "ms": 0, "last": ""})
        c["runs"] += 1
        c["error"] += r.counts.get("ERROR", 0) + r.counts.get("CRITICAL", 0)
        c["ms"] += r.ms or 0
        if r.end > c["last"]:
            c["last"] = r.end
        for k, v in r.counts.items():
            by_lvl[k] = by_lvl.get(k, 0) + v
        total_bytes += r.bytes
        if r.finished and r.rc not in (0, None):
            failed.append({"run_id": r.run_id, "command": r.command, "rc": r.rc, "day": r.day,
                           "errors": [e.get("msg", "")[:120] for e in read_events(r, level="ERROR", limit=3)]})
            d["failed"].append(r.run_id)
        if not r.finished:
            unfinished.append({"run_id": r.run_id, "command": r.command, "day": r.day,
                               "n": r.n, "end": r.end})
            d["unfinished"].append(r.run_id)
    # 没读全的天标出来（否则"某天 0 失败"会被读成"那天没问题"）
    for d in by_day.values():
        d["complete"] = all(p["complete"] for p in runs.per_day if p["day"] == d["day"])
    days_sorted = sorted(by_day.values(), key=lambda x: x["day"], reverse=True)
    if not opts.get("--json"):
        win = ("--day " + opts["--day"]) if opts.get("--day") else (str(days) + " 天")
        print("日志根：" + str(_log_dir()) + "    窗口：" + win + "    运行数：" + runs.status() +
              "    总量 " + _fmt_bytes(total_bytes))
        for w in runs.warn_lines():
            print("  " + w)
        if days_sorted:
            print(_table([("日期", False), ("运行", True), ("E", True), ("W", True), ("耗时ms", True),
                          ("失败", True), ("未收尾", True), ("读全", False)],
                         [[d["day"], d["runs"], d["error"], d["warn"], d["ms"], len(d["failed"]),
                           len(d["unfinished"]), "Y" if d["complete"] else "N"] for d in days_sorted]))
        if by_cmd:
            print("\n按命令（窗口 " + win + "，按运行数）：")
            print(_table([("命令", False), ("运行", True), ("E", True), ("耗时ms", True), ("最后一条", False)],
                         [[c["command"], c["runs"], c["error"], c["ms"], c["last"][:23]]
                          for c in sorted(by_cmd.values(), key=lambda x: -x["runs"])[:20]]))
        print("\n级别：" + "  ".join(k + "=" + str(v) for k, v in sorted(by_lvl.items(), key=lambda kv: -kv[1])))
        if failed:
            print("\n⚠️ 失败运行（rc≠0）：")
            for f in failed[:15]:
                print("  " + f["day"] + " " + f["command"] + " rc=" + str(f["rc"]) + "  " + f["run_id"] +
                      ("  例：" + f["errors"][0] if f.get("errors") else ""))
        if unfinished:
            print("\n⚠️ 未收尾运行（没走到 run.finish：崩溃/被 kill/未调 done）：")
            for u in unfinished[:15]:
                print("  " + u["day"] + " " + u["command"] + " " + str(u["n"]) + " 条  末条 " +
                      u["end"][:19] + "  " + u["run_id"])
    if opts.get("--json"):
        _emit_env("logs stats", True, {"days": days, "n_runs": len(runs), "bytes": total_bytes,
                                       "by_day": days_sorted,
                                       "by_command": sorted(by_cmd.values(), key=lambda x: -x["runs"]),
                                       "by_level": by_lvl, "failed": failed, "unfinished": unfinished,
                                       **runs.as_dict()})
    return 0


def cmd_grep(argv) -> int:
    opts, pos = _parse("grep", argv)
    if not pos:
        print("bad_args: logs grep 缺少 PATTERN（--help 看用法）", file=sys.stderr)
        raise SystemExit(2)
    pat = pos[0]
    try:
        re.compile(pat)
    except re.error as e:
        print("bad_args: 正则非法：" + str(e), file=sys.stderr)
        raise SystemExit(2)
    days = int(opts.get("--days", DEFAULT_DAYS))
    limit = int(opts.get("--limit", 50))
    cap = _max_files_opt("grep", opts)
    runs = iter_runs(days=days, max_files=cap)
    if opts.get("--run"):
        sel = [r for r in runs if opts["--run"] in r.run_id]
        if sel:
            runs[:] = sel                                        # 原地过滤：保住 RunList 的读数属性
    hits = []
    for r in runs:
        for e in read_events(r, level=opts.get("--level"), pattern=pat):
            hits.append({"run_id": r.run_id, "day": r.day, "ts": e.get("ts", ""), "level": e.get("level", ""),
                         "event": e.get("event", ""), "msg": e.get("msg", "")})
            if len(hits) >= limit:
                break
        if len(hits) >= limit:
            break
    if not opts.get("--json"):
        print("正则：" + pat + "    窗口：" + str(days) + " 天    命中：" + str(len(hits)) +
              "（上限 " + str(limit) + "）    " + runs.coverage())
        for w in runs.warn_lines():
            print("  " + w)
        if hits:
            print(_table([("日期", False), ("时刻", False), ("命令", False), ("级别", False), ("消息", False)],
                         [[h["day"], h["ts"][11:23], h["run_id"].split("-", 2)[-1], h["level"], h["msg"][:110]]
                          for h in hits]))
    if opts.get("--json"):
        _emit_env("logs grep", True, {"pattern": pat, "days": days, "n": len(hits), "hits": hits,
                                      **runs.as_dict()})
    return 0


def cmd_prune(argv) -> int:
    opts, pos = _parse("prune", argv)
    keep = int(opts.get("--keep-days", DEFAULT_KEEP_DAYS))
    if keep < 1:
        print("bad_args: --keep-days 必须 ≥1（0 会清空全部历史，显式拒绝）", file=sys.stderr)
        raise SystemExit(2)
    total_gb = float(opts.get("--total-gb", _env_float("ADATA_LOG_TOTAL_GB", DEFAULT_TOTAL_GB)))
    dry = not bool(opts.get("--yes"))
    res = prune(keep_days=keep, total_gb=total_gb, dry_run=dry)
    if not opts.get("--json"):
        print("日志剪枝" + ("（dry-run，加 --yes 才真删）" if dry else "") + "：根 " + res["root"])
        print("  保留天数 " + str(res["keep_days"]) + "    总量上限 " + str(res["total_gb"]) + "GB    " +
              "现有 " + _fmt_bytes(res["bytes_before"]) + "  ->  " + _fmt_bytes(res["bytes_after"]))
        print("  待删/已删 " + str(res["deleted_n"]) + " 个文件，保留 " + str(res["kept"]) + " 个")
        for d in res["deleted"][:10]:
            print("    - " + d["path"] + "  (" + _fmt_bytes(d["bytes"]) + ", " + d["reason"] + ")")
        if res["deleted_n"] > 10:
            print("    … 其余 " + str(res["deleted_n"] - 10) + " 个")
    if opts.get("--json"):
        _emit_env("logs prune", True, res)
    return 0


def cmd_seal(argv) -> int:
    """`logs seal` —— 把够老的 `.tmp` 段封口（fsync + rename）并写指纹；语义与判据见 L9/L10。"""
    opts, pos = _parse("seal", argv)
    try:
        max_age = float(opts.get("--max-age")) if opts.get("--max-age") is not None else DEFAULT_SEAL_AGE
    except Exception:                                            # noqa: BLE001
        print("bad_args: --max-age 必须是秒数", file=sys.stderr)
        raise SystemExit(2)
    day = opts.get("--day")
    days = int(opts.get("--days", 2) or 2)
    dry = bool(opts.get("--dry-run"))
    if opts.get("--backfill"):                                  # 补指纹（不封口）：**只补缺失**
        force = bool(opts.get("--force"))
        res = {"backfill": [], "refused": [], "errors": [], "force": force}
        for dname, dpath in _day_dirs(days, day):
            names = [p.name for _s, p, is_tmp in list_segments(dpath) if not is_tmp]
            filled, refused = [], []
            if names and not dry:
                w = _seal_write_manifest(dpath, names, only_missing=True, force=force)
                filled, refused = w["filled"], w["refused"]
            res["backfill"].append({"day": dname, "n": len(names), "filled": len(filled),
                                     "refused": len(refused)})
            for rf in refused:
                res["refused"].append({"day": dname, **rf})
        if not opts.get("--json"):
            print("封口指纹补录（只补缺失）：" + "、".join(
                "%s 有 %d 个，补 %d 个" % (b["day"], b["n"], b["filled"]) for b in res["backfill"]))
            if force:
                print("  ⚠️ --force：已存在的条目被**覆盖**（内容变过的段会因此变绿 —— 只在确认是误报时用）")
            for rf in res["refused"][:8]:
                print("  ✗ %s/%s 已存在指纹且**内容不一致**（%s → %s）⇒ **拒绝覆盖**：段被封口后被改写过"
                      % (rf["day"], rf["name"], rf["was"], rf["now"]))
        if opts.get("--json"):
            _emit_env("logs seal", True, res)
        return 0 if not res["refused"] else 1                          # 拒绝 ⇒ 非 0（fail-closed）
    out = []
    for dname, dpath in _day_dirs(days, day):
        out.append(seal_day(dpath, max_age=max_age, dry=dry))
    if not opts.get("--json"):
        print("日志封口（= 合并）" + ("（dry-run）" if dry else "") + "：max-age " + str(max_age) + "s")
        for r in out:
            print("  %s  合并小段 %d ⇒ 封口 %d 个（记录 %d）；未动 %d 个，半截跳过 %d 个，"
                  "删不掉 %d 个，压缩 %d 个，错误 %d 个"
                  % (r["day"], r["merged_inputs"], len(r["sealed"]), r["records"],
                     len(r["skipped_open"]), len(r["bad_tail"]), len(r["undeleted"]),
                     r["compacted"], len(r["errors"])))
            for n in (r["undeleted"] + r["bad_tail"])[:5]:
                print("    ! " + n + "（点名，绝不静默丢）")
            for n in r["sealed"][:8]:
                print("    + " + n)
            for e in r["errors"][:8]:
                print("    ! " + e["file"] + " —— " + e["err"])
    if opts.get("--json"):
        _emit_env("logs seal", True, {"max_age": max_age, "days": out,
                                       "sealed_n": sum(len(x["sealed"]) for x in out),
                                       "merged_inputs_n": sum(x["merged_inputs"] for x in out),
                                       "records_n": sum(x["records"] for x in out),
                                       "skipped_open_n": sum(len(x["skipped_open"]) for x in out),
                                       "bad_tail_n": sum(len(x["bad_tail"]) for x in out),
                                       "undeleted_n": sum(len(x["undeleted"]) for x in out),
                                       "errors_n": sum(len(x["errors"]) for x in out)})
    n_err = sum(len(x["errors"]) for x in out)
    n_left = sum(len(x["skipped_open"]) + len(x["undeleted"]) for x in out)
    return 0 if (n_err == 0 and n_left == 0) else 1


def cmd_path(argv) -> int:
    opts, pos = _parse("path", argv)
    root = _log_dir()
    today = root / time.strftime("%Y-%m-%d")
    files = [p for p in sorted(today.glob("*.jsonl*")) if p.is_file()] if today.is_dir() else []
    data = {"dir": str(root), "today": str(today), "exists": root.is_dir(), "files": len(files),
            "bytes": sum(f.stat().st_size for f in files if f.exists())}
    if not opts.get("--json"):
        print("日志根：" + data["dir"] + "\n今日目录：" + data["today"] + "\n今日文件：" +
              str(data["files"]) + " 个 / " + _fmt_bytes(data["bytes"]))
    if opts.get("--json"):
        _emit_env("logs path", True, data)
    return 0


def _cli_main(argv) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                        # noqa: BLE001
            pass
    if argv[0] == "help" and "--json" in argv[1:]:
        # ⚠️ 这里**不 import `_cli`**：`日志.py` 属共享层（`共享层边界` 域允许集为空，
        #    越界即红）。所以就地打同构 envelope（与 `_cli.emit_subcommands_json` 逐字段一致）。
        import json as _json
        _rows = [{"name": n, "summary": s} for n, s in SUBCOMMANDS]
        print(_json.dumps({"schema": 1, "ok": True, "command": "logs help",
                           "data": {"commands": _rows, "n": len(_rows)}}, ensure_ascii=False))
        return 0
    if not argv or argv[0] in ("-h", "--help", "help"):
        print((USAGE or "").strip())
        return 0
    if argv[0] == "--self-test":
        return _self_test()
    sub = argv[0]
    if sub not in KNOWN:
        print("bad_args: 未知子命令 " + sub + "（list|tail|stats|grep|prune|seal|path|--self-test）", file=sys.stderr)
        return 2
    try:
        return {"list": cmd_list, "tail": cmd_tail, "stats": cmd_stats,
                "grep": cmd_grep, "prune": cmd_prune, "seal": cmd_seal,
                "path": cmd_path}[sub](argv[1:])
    except SystemExit as e:
        return int(e.code or 0)
    except Exception as e:                                       # noqa: BLE001
        print("error: " + type(e).__name__ + ": " + str(e), file=sys.stderr)
        traceback.print_exc()
        _emit_env("logs " + sub, False, {}, "error", type(e).__name__ + ": " + str(e))
        return 3


# ---------------------------------------------------------------- 自检（含负例）
def _self_test(verbose: bool = True) -> int:
    import shutil
    import tempfile
    n_pass = n_fail = 0
    results = []

    def recs_of(lg):
        """**只取本 run 的记录** —— 分段之后一个文件里有多个 run（夹具必须按 run_id 过滤，
        否则读到的上一轮 run 的记录会混进来 —— 2026-10-17 分段改造时 10 条自检因此假红）。"""
        out = []
        try:
            for line in Path(lg.path).read_text(encoding="utf-8").strip().splitlines():
                try:
                    r = json.loads(line)
                except Exception:                                # noqa: BLE001
                    continue
                if r.get("run_id") == lg.run_id:
                    out.append(r)
        except Exception:                                        # noqa: BLE001
            pass
        return out

    def scan_one(lg) -> RunInfo:
        """按**真 run_id** 扫本 run（文件名带 run_id 的旧假设在分段下不成立）。"""
        return _scan_run(Path(lg.path).parent, lg.run_id, [Path(lg.path).name])

    def check(name: str, cond: bool, note: str = "") -> None:
        nonlocal n_pass, n_fail
        if cond:
            n_pass += 1
        else:
            n_fail += 1
        results.append((name, bool(cond), note))
        if verbose:
            print(("PASS  " if cond else "FAIL  ") + name + (("    " + note) if note and not cond else ""))

    env_backup = {k: os.environ.get(k) for k in
                  ("ADATA_LOG", "ADATA_LOG_DIR", "ADATA_LOG_LEVEL", "ADATA_LOG_CONSOLE", "ADATA_LOG_MAX_MB",
                   "ADATA_LOG_SECRETS", "ADATA_CHAIN_ID", "ADATA_RUN_ID", "ADATA_LOG_TOTAL_GB",
                   ENV_MAX_FILES)}
    # 自检必须**对环境免疫**（DEF-20261017-02 实测）：cap 环境变量越界时，下面那些走 CLI 的断言
    # 会撞 `bad_args`（`_max_files_opt` 抛 SystemExit）⇒ 自检**崩掉**而不是报红。
    # 越界的正确落点是"仪器拒跑"（CLI bad_args / L8 判红），不是让自检跟着环境抖；⑱ 会显式设/还原。
    os.environ.pop(ENV_MAX_FILES, None)
    tmp = Path(tempfile.mkdtemp(prefix="adata_log_selftest_"))
    day_dir = lambda: tmp / time.strftime("%Y-%m-%d")            # noqa: E731
    try:
        os.environ["ADATA_LOG_DIR"] = str(tmp)
        os.environ["ADATA_LOG_CONSOLE"] = "0"
        os.environ.pop("ADATA_LOG", None)
        os.environ["ADATA_CHAIN_ID"] = "selftest-chain"

        # ① 落盘 + 必填字段 + 单行 JSON + schema
        _reset_for_test()
        lg = setup("自检", console=False)
        lg.info("一条普通消息", rows=3)
        lg.done(0)
        f1 = Path(lg.path) if lg.path else None
        check("① 落盘：生成 run 文件", bool(f1 and f1.is_file()), str(f1))
        raw = f1.read_text(encoding="utf-8") if (f1 and f1.is_file()) else ""
        recs = [json.loads(l) for l in raw.strip().splitlines()] if raw.strip() else []
        check("① 单行 JSON：每行一条记录", bool(recs) and len(recs) == len(raw.strip().splitlines()), repr(raw[:100]))
        check("① 字段齐备（契约 §2.2 必填）", bool(recs) and set(REQUIRED_FIELDS) <= set(recs[0]),
              str(sorted(recs[0]) if recs else []))
        check("① schema=1", bool(recs) and recs[0].get("schema") == 1)
        check("① run.start / run.finish(rc) 均在", bool(recs) and recs[0].get("event") == "run.start"
              and recs[-1].get("event") == "run.finish" and recs[-1].get("rc") == 0,
              str([r.get("event") for r in recs]))
        check("① ts 形如 2026-10-12T16:36:15.123+08:00",
              bool(recs) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+08:00", recs[0]["ts"]) is not None,
              recs[0]["ts"] if recs else "")
        check("① 结构化 data 落盘", any((r.get("data") or {}).get("rows") == 3 for r in recs))
        check("① chain_id 透传", bool(recs) and all(r.get("chain_id") == "selftest-chain" for r in recs))

        # ② 人读逐字节 == 旧实现（[HH:MM:SS] msg），WARN/ERROR 带前缀
        _reset_for_test()
        out2 = io.StringIO()
        lg = setup("自检人读", console=True, console_stream=out2)
        lg.info("普通")
        lg.warn("警告")
        lg.error("错误")
        lg.done(0)
        lines = out2.getvalue().splitlines()
        check("② 人读与旧 log() 同形（[HH:MM:SS] msg）",
              len(lines) >= 3 and re.fullmatch(r"\[\d{2}:\d{2}:\d{2}\] 普通", lines[0]) is not None, repr(lines[:3]))
        check("② WARN/ERROR 带级别前缀",
              len(lines) >= 3 and re.fullmatch(r"\[\d{2}:\d{2}:\d{2}\] WARN 警告", lines[1]) is not None
              and re.fullmatch(r"\[\d{2}:\d{2}:\d{2}\] ERROR 错误", lines[2]) is not None, repr(lines[:3]))
        check("② run.start/run.finish 不上 console（接入零污染的关键）", len(lines) == 3, repr(lines))

        # ③ 级别过滤（负例：WARN 下 INFO 不该落盘）
        _reset_for_test()
        os.environ["ADATA_LOG_LEVEL"] = "WARN"
        lg = setup("自检级别", console=False)
        lg.info("不该出现的信息")
        lg.warn("该出现")
        lg.done(0)
        _r3 = recs_of(lg)
        check("③ 级别过滤：WARN 下 INFO 不落盘（负例）",
              all("不该出现" not in str(r.get("msg")) for r in _r3) and any("该出现" in str(r.get("msg")) for r in _r3))
        os.environ.pop("ADATA_LOG_LEVEL", None)

        # ④ seq 单调无洞（**按 run 分组**：分段后同文件里还有别的 run 的记录）
        seqs = [r["seq"] for r in _r3]
        check("④ seq 从 1 起单调无洞", seqs == list(range(1, len(seqs) + 1)), str(seqs))

        # ⑤ 脱敏：键名/Bearer/字面量打码；sha256 不被打码（负例）
        _reset_for_test()
        sha = "a" * 64
        os.environ["ADATA_LOG_SECRETS"] = "supersecretvalue"
        lg = setup("自检脱敏", console=False)
        lg.info("带 Bearer abcdef123456 的消息", token="T-1234567890", password="p@ss", sha256=sha,
                note="supersecretvalue 出现在这")
        lg.done(0)
        body = json.dumps(recs_of(lg), ensure_ascii=False)
        check("⑤ 键名脱敏（token/password）", "T-1234567890" not in body and "p@ss" not in body)
        check("⑤ Bearer 脱敏", "abcdef123456" not in body)
        check("⑤ ADATA_LOG_SECRETS 字面量脱敏", "supersecretvalue" not in body)
        check("⑤ 负例：sha256 不被打码（判据哈希必须留）", sha in body)
        check("⑤ 命令行内联凭据打码（--token / ENV_TOKEN=）",
              "PLAINTOKEN123" not in _redact_text("pwsh api --token PLAINTOKEN123")
              and "ENVSECRET999" not in _redact_text("TUSHARE_TOKEN=ENVSECRET999 python x.py"))
        check("⑤ 负例：普通命令行不被误伤",
              _redact_text("python 日志.py list --days 3") == "python 日志.py list --days 3"
              and _redact_text("--limit 30 --json") == "--limit 30 --json")
        os.environ.pop("ADATA_LOG_SECRETS", None)

        # ⑥ step 计时 + 异常路径 ok=False 且异常继续外抛
        _reset_for_test()
        lg = setup("自检步骤", console=False)
        with lg.step("正常步"):
            time.sleep(0.01)
        raised = False
        try:
            with lg.step("失败步"):
                raise ValueError("boom")
        except ValueError:
            raised = True
        lg.done(1)
        st = [r for r in recs_of(lg) if r.get("event") == "step.finish"]
        check("⑥ step.finish 带 dur_ms/ok", len(st) == 2 and st[0].get("ok") is True and "dur_ms" in st[0],
              str([(s.get("event"), s.get("ok")) for s in st]))
        check("⑥ 负例：抛异常时 ok=False 且 err.tb 在",
              len(st) == 2 and st[1].get("ok") is False and bool((st[1].get("err") or {}).get("tb")))
        check("⑥ step 不吞异常（照旧外抛）", raised)

        # ⑦ 轮转：max_mb 极小 ⇒ **段模式换 seq（新 .tmp）**、旧模式出 .1 后备 —— 两种形态都测（负例：两种都不许"不轮转"）
        _reset_for_test()
        lg = setup("自检轮转", console=False, max_mb=0.0005)
        for i in range(80):
            lg.info("填充行 " + "x" * 60 + " #" + str(i))
        lg.done(0)
        _before = set(p.name for p in day_dir().iterdir())
        _nseg = len([n for n in _before if SEG_NAME_RE.match(n)])
        check("⑦ 段模式：单段超阈值 ⇒ 滚到下一个 seq（不是无限涨一个文件）", _nseg >= 2,
              str(sorted(_before)[-4:]))
        os.environ[ENV_SEGMENT] = "0"
        _reset_for_test()
        lg2 = setup("自检轮转旧", console=False, max_mb=0.0005)
        for i in range(80):
            lg2.info("填充行 " + "x" * 60 + " #" + str(i))
        lg2.done(0)
        check("⑦ 旧模式（ADATA_LOG_SEGMENT=0）：单文件超限轮转出 .1 后备", Path(lg2.path + ".1").is_file(),
              str(sorted(p.name for p in day_dir().iterdir())[-3:]))
        os.environ.pop(ENV_SEGMENT, None)
        _reset_for_test()

        # ⑧ prune：dry-run 不真删（负例）；--yes 才删旧天、今日仍在
        old_dir = tmp / "2020-01-01"
        old_dir.mkdir(parents=True, exist_ok=True)
        (old_dir / "20200101-000000-1-古早.jsonl").write_text('{"schema":1}\n', encoding="utf-8")
        plan = prune(keep_days=30, total_gb=100, dry_run=True, root=tmp)
        check("⑧ prune dry-run：报出但不动盘（负例）",
              plan["deleted_n"] >= 1 and old_dir.exists() and any("2020-01-01" in d["path"] for d in plan["deleted"]))
        real = prune(keep_days=30, total_gb=100, dry_run=False, root=tmp)
        check("⑧ prune --yes：旧天目录被删、今日仍在",
              (not old_dir.exists()) and day_dir().is_dir() and real["deleted_n"] >= 1)

        # ⑨ fail-open：日志根指向一个已存在的文件（目录建不出来）
        _reset_for_test()
        blocker = tmp / "blocker_file"
        blocker.write_text("x", encoding="utf-8")
        os.environ["ADATA_LOG_DIR"] = str(blocker)
        ok9, note9 = True, ""
        try:
            lg = setup("自检失效", console=False)
            lg.info("写不了盘也要活着")
            lg.done(0)
        except Exception as e:                                   # noqa: BLE001
            ok9, note9 = False, str(e)
        check("⑨ fail-open：目录不可用时不抛异常且可继续（负例）", ok9, note9)
        os.environ["ADATA_LOG_DIR"] = str(tmp)

        # ⑩ 并发不丢号
        _reset_for_test()
        lg = setup("自检并发", console=False)

        def worker(tid: int):
            for i in range(50):
                lg.info("t" + str(tid) + "-" + str(i))

        ths = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        lg.done(0)
        recs = recs_of(lg)
        seqs = [r["seq"] for r in recs]
        # ⚠️ 断言口径 = **冻结契约**（doc §2.2：「seq 本 run 内 1..N 无洞无重」+「并发下**文件顺序**
        #    可能与 seq 顺序交错 —— seq 是记录标识，不是文件偏移」）⇒ 比的是**排列**，不是"文件里递增"。
        #    这里原写 `seqs == list(range(1,403))`（= 还要求文件顺序递增），与契约不符且**实测 4/8 轮假红**
        #    （2026-10-17：seq 在 handler 锁之前分配，谁先拿到锁谁先落盘；探针 `_probe_seq.py` 逐轮复现，
        #    判据侧 L2 用的就是 `sorted(...)`）。假红会训练人忽略告警 ⇒ 按契约口径断言。
        check("⑩ 并发 8x50：400 条全落 + seq 唯一且无洞（1..N 的排列；文件顺序可与 seq 交错，见 doc §2.2）",
              len(recs) == 402 and sorted(seqs) == list(range(1, 403)), "n=" + str(len(recs)))

        # ⑪ 读取器容错：末行截断=在跑的 run；非末行坏行才是 bad_lines（负例）
        trunc = tmp / "2026-01-01"
        trunc.mkdir(parents=True, exist_ok=True)
        good = ('{"schema":1,"ts":"2026-01-01T00:00:00.000+08:00","level":"INFO","logger":"x",'
                '"event":"msg","msg":"ok","run_id":"r1","pid":1,"seq":1}')
        (trunc / "20260101-000000-1-x.jsonl").write_text(good + "\n" + good[:20], encoding="utf-8")
        ri = _scan_run(trunc, "20260101-000000-1-x", ["20260101-000000-1-x.jsonl"])
        check("⑪ 末行截断容忍（在跑的 run）", ri.n == 1 and ri.truncated and ri.bad_lines == 0,
              "n=%d trunc=%s bad=%d" % (ri.n, ri.truncated, ri.bad_lines))
        (trunc / "20260101-000000-2-y.jsonl").write_text("坏行\n" + good + "\n", encoding="utf-8")
        ri2 = _scan_run(trunc, "20260101-000000-2-y", ["20260101-000000-2-y.jsonl"])
        check("⑪ 负例：非末行坏行计入 bad_lines", ri2.bad_lines == 1 and ri2.n == 1, "bad=" + str(ri2.bad_lines))

        # ⑭ sys.exit 补丁必须真的被调用（防"sys.exit(main()) 先解析后求值"这类静默失效）
        _reset_for_test()
        lg = setup("自检退出补丁", console=False)
        code14 = None
        try:
            sys.exit(6)
        except SystemExit as e:
            code14 = e.code
        check("⑭ 补丁后的 sys.exit 仍原样抛 SystemExit（码不变）", code14 == 6, str(code14))
        check("⑭ 且退出码已落 run.finish", scan_one(lg).rc == 6)

        # ⑬ 收尾包装 Log.run 必须可调用（防被 self.run 属性遮蔽 —— 2026-10-12 实测踩过）
        _reset_for_test()
        lg = setup("自检收尾包装", console=False)
        _rc = lg.run(lambda: 7)
        check("⑬ Log.run(fn) 返回 fn 的 rc 且落 run.finish", _rc == 7 and callable(getattr(Log, "run", None)),
              "rc=" + str(_rc))
        _rr = scan_one(lg)
        check("⑬ run() 后 run.finish 已落（rc=7）", _rr.finished and _rr.rc == 7, "finished=%s rc=%s" % (_rr.finished, _rr.rc))

        # ⑫ 未调 done ⇒ finished=False（stats 单列"未收尾"）
        _reset_for_test()
        lg = setup("自检未收尾", console=False)
        lg.info("还没结束")
        lg._flush()
        ri3 = scan_one(lg)
        check("⑫ 未调 done ⇒ finished=False（stats 单列未收尾）", ri3.finished is False)

        # ⑮ force_utf8：GBK 流里的 `⇒`/`⏳` 不许再让脚本崩（2026-10-15 两次实测事故的正面修法）
        #    负例形态：`io.TextIOWrapper(BytesIO(), encoding="gbk")` 打印 `⇒` ⇒ UnicodeEncodeError。
        #    实测 GI 路径：日更机械 `--with-lock` 打印 ⏳（计划任务不带 PYTHONIOENCODING）、
        #    门禁可信度打印 ⇒（被重定向接管）—— 两条都把"输出一行字"变成"整脚本崩"。
        import io as _io
        _buf = _io.BytesIO()
        _gbk = _io.TextIOWrapper(_buf, encoding="gbk", errors="strict")
        _raised = False
        try:
            _gbk.write("⇒")                       # 修前：这里必抛 UnicodeEncodeError
        except UnicodeEncodeError:
            _raised = True
        force_utf8(_gbk)                          # 切流
        _after = None
        try:
            _gbk.write("⇒")
            _gbk.flush()
            _after = _gbk.encoding
        except Exception as e:                                        # noqa: BLE001
            _after = type(e).__name__
        check("⑮ force_utf8：GBK 流打印 `⇒` 修前崩、修后不崩（且编码已切成 utf-8）",
              _raised and _after == "utf-8", "修前崩=%s｜修后 encoding=%s" % (_raised, _after))

        # ⑯~⑱ 扫描上限必须**显式报数**（缺陷单 DEF-20261017-01 的回归）。
        #    旧形态：`iter_runs(max_files=4000)` 到顶即 return ⇒ `list --day` 表头把**上限**印成**总数**。
        #    夹具：一天 7 个 run（其中 1 个 rc=1）—— 断言"真总数"必须来自目录列名，不许来自读取上限。
        _reset_for_test()
        keep_root = os.environ.get("ADATA_LOG_DIR")
        cli_root = Path(tempfile.mkdtemp(prefix="adata_log_cli_"))
        os.environ["ADATA_LOG_DIR"] = str(cli_root)
        try:
            d16 = cli_root / "2026-10-15"
            d16.mkdir(parents=True, exist_ok=True)
            for i in range(7):
                rid = "20261015-10%02d00-%d-夹具%d" % (i, 5000 + i, i)
                recs = [{"schema": 1, "ts": "2026-10-15T10%02d:00:00.000+08:00" % i, "level": "INFO",
                         "logger": "夹具%d" % i, "event": "run.start", "msg": "开始",
                         "run_id": rid, "pid": 5000 + i, "seq": 1},
                        {"schema": 1, "ts": "2026-10-15T10%02d:01:00.000+08:00" % i, "level": "INFO",
                         "logger": "夹具%d" % i, "event": "run.finish", "msg": "结束",
                         "rc": (1 if i == 0 else 0), "run_id": rid, "pid": 5000 + i, "seq": 2}]
                (d16 / (rid + ".jsonl")).write_text(
                    "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")

            def _cli(argv):
                b = io.StringIO()
                with contextlib.redirect_stdout(b):
                    {"list": cmd_list, "stats": cmd_stats}[argv[0]](argv[1:])
                return b.getvalue()

            t16 = _cli(["list", "--day", "2026-10-15", "--limit", "3", "--max-files", "3"])
            check("⑯ 截断时：真总数 + 已读 K/M + 「截断：是」（不许把上限当总数）",
                  "总数 7" in t16 and "已读 3/7" in t16 and "截断：是" in t16,
                  (t16.splitlines() or [""])[0])
            t16b = _cli(["list", "--day", "2026-10-15", "--limit", "3"])
            check("⑯ 未截断时：读数=真总数且写「截断：否」（按需读不算截断）",
                  "已读 3/7" in t16b and "截断：否" in t16b, (t16b.splitlines() or [""])[0])
            j16 = json.loads([l for l in _cli(["list", "--day", "2026-10-15", "--limit", "3",
                                               "--max-files", "3", "--json"]).splitlines() if l.strip()][-1])
            d16j = j16.get("data", {})
            check("⑯ --json 里也带读数（机器接口不许只剩人读表格说真话）",
                  d16j.get("truncated") is True and d16j.get("n_runs_total") == 7
                  and d16j.get("n_scanned") == 3 and d16j.get("max_files") == 3,
                  str({k: d16j.get(k) for k in ("truncated", "n_runs_total", "n_scanned", "max_files")}))

            # ㉕ 混合目录（旧「一 run 一文件」+ 新段）读数对拍：**同一批记录、两种落盘形态，逐项相等**
            mixed = cli_root / "2026-10-14"
            mixed.mkdir(parents=True, exist_ok=True)
            seg_file = mixed / "seg-misc-0001.jsonl"
            with open(str(seg_file), "w", encoding="utf-8") as fh:
                for i in range(7):                       # **同一批记录**（连 run_id/logger 都一样）
                    ridm = "20261015-10%02d00-%d-夹具%d" % (i, 5000 + i, i)
                    for ev, rc in (("run.start", None), ("run.finish", (1 if i == 0 else 0))):
                        rec = {"schema": 1, "ts": "2026-10-15T10%02d:00:00.000+08:00" % i, "level": "INFO",
                               "logger": "夹具%d" % i, "event": ev, "msg": "x", "run_id": ridm,
                               "pid": 5000 + i, "seq": 1 if rc is None else 2}
                        if rc is not None:
                            rec["rc"] = rc
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            m_old = list(iter_runs(days=1, day="2026-10-15"))
            m_new = list(iter_runs(days=1, day="2026-10-14"))
            key_of = lambda r: (r.run_id.split("-", 2)[-1], r.rc, r.finished, r.n)
            check("㉕ 混合目录：同一批记录在「旧一 run 一文件」与「新段」两种形态下读数逐项相等",
                  len(m_old) == 7 and len(m_new) == 7
                  and sorted(key_of(r) for r in m_old) == sorted(key_of(r) for r in m_new),
                  "old=%s" % (sorted(key_of(r) for r in m_old),))

            # ⑲~㉔ 分段机制：段键 / 文件数 / 写方身份自检（封口后不许再追加）/ 封口指纹 / 孤儿 .tmp 可见
            segroot = Path(tempfile.mkdtemp(prefix="adata_log_seg_"))
            os.environ["ADATA_LOG_DIR"] = str(segroot)
            os.environ.pop("ADATA_CHAIN_ID", None)
            check("⑲ 段键：无 chain ⇒ misc；有 chain ⇒ chain-<slug>",
                  seg_key("md_tools") == "misc" and seg_key("x", "c-1") == "chain-c-1"
                  and seg_key("") == "misc", seg_key("x", "c-1"))
            # ㉔ 文件数：一天 12 个 run × 小阈值 ⇒ 段数有界（判据 1 的单元版：不许一 run 一文件）
            for i in range(12):
                _reset_for_test()
                lgi = setup("段夹具%d" % i, console=False, max_mb=0.004)
                lgi.info("填充 " + "y" * 300)
                lgi.done(0)
            _day = segroot / time.strftime("%Y-%m-%d")
            _files = [p.name for p in _day.iterdir()]
            check("㉔ 文件数有界：12 个 run 落进 ≤20 个段（不是一 run 一文件）",
                  len(_files) <= 20 and all(SEG_NAME_RE.match(n) for n in _files),
                  "%d 个：%s" % (len(_files), sorted(_files)[:4]))
            # ㉖ Windows 实测：**句柄还开着 ⇒ rename 被 OS 挡住**（WinError 32）—— 封口的第一道防线
            _reset_for_test()
            lg = setup("自检封口在写", console=False, max_mb=64)
            lg.info("在写的段")
            lg._flush()
            p_live = Path(lg.path)
            r_busy = seal_day(p_live.parent, max_age=0)
            check("㉖ 段还开着（在写）⇒ 封口被 OS 挡住并显式报出，绝不留半封状态",
                  (p_live.name in r_busy["skipped_open"])
                  and not p_live.with_name(p_live.name[:-len(".tmp")]).exists(),
                  str(r_busy["errors"][-1:])[:110])
            lg.done(0)
            lg._run.handler.close()                                  # 写方退场（等价进程退出）
            r_seal = seal_day(p_live.parent, max_age=0)
            # 合并后封口段名 = `seg-<目标键>-NNNN.jsonl`（**不再**是在写段名去掉 .tmp —— 名字由合并产生）
            sealed_p = p_live.parent / r_seal["sealed"][0] if r_seal["sealed"] else p_live
            check("㉒ 写方退场后可封口（合并）：小段 ⇒ seg-<键>-NNNN.jsonl，并落 sha256/size 指纹",
                  bool(r_seal["sealed"]) and sealed_p.is_file()
                  and (json.loads(_seal_manifest_path(sealed_p.parent.name).read_text(encoding="utf-8"))
                       .get("sealed") or {}).get(sealed_p.name, {}).get("sha256") == _sha256_file(sealed_p),
                  str(r_seal["sealed"])[:80])
            # ㉗ 压缩：同一键的封口段多于 KEEP_SEALED ⇒ 压成一个（旧段删掉 + 指纹同步摘掉）
            _reset_for_test()
            _dc = Path(tempfile.mkdtemp(prefix="adata_log_compact_"))
            _day = _dc / datetime.now().strftime("%Y-%m-%d")
            _day.mkdir(parents=True, exist_ok=True)
            os.environ["ADATA_LOG_DIR"] = str(_dc)
            for i in range(1, KEEP_SEALED + 3):                   # 造 8 个封口段（>6）
                (_day / ("seg-misc-%04d.jsonl" % i)).write_text(
                    json.dumps({"schema": SCHEMA, "ts": _iso(time.time()), "level": "INFO",
                                "logger": "夹具", "event": "msg", "msg": "压缩夹具 %d" % i,
                                "run_id": "20261017-1200%02d-1-夹具" % i, "pid": 1, "seq": 1},
                    ensure_ascii=False) + "\n", encoding="utf-8")
                _seal_write_manifest(_day, ["seg-misc-%04d.jsonl" % i])
            _rc = seal_day(_day, max_age=0)
            _left = sorted(p.name for p in _day.glob("seg-*.jsonl"))
            _mf = json.loads(_seal_manifest_path(_day.name).read_text(encoding="utf-8"))["sealed"]
            check("㉗ 压缩：封口段 %d 个 ⇒ 压到 ≤%d 个（旧段删除）" % (KEEP_SEALED + 2, KEEP_SEALED),
                  len(_left) <= KEEP_SEALED and _rc["compacted"] >= KEEP_SEALED,
                  "剩 %s，压缩 %d" % (_left, _rc["compacted"]))
            check("㉗ 压缩后指纹台账只剩现存的段（不留悬挂指纹）",
                  set(_mf) == set(_left), "指纹 %s vs 现存 %s" % (sorted(_mf)[:4], _left[:4]))
            check("㉗ 压缩后记录一条不少（8 条都在）",
                  sum(1 for p in _day.glob("seg-*.jsonl") for _ in p.read_text(encoding="utf-8").splitlines()) == KEEP_SEALED + 2)
            shutil.rmtree(_dc, ignore_errors=True)
            os.environ.pop("ADATA_LOG_DIR", None)
            # ㉘ `--backfill` **只补缺失**（独立验收 ① 的抹红通道）：已存在且 sha 不同 ⇒ **拒绝覆盖**
            _reset_for_test()
            _db = Path(tempfile.mkdtemp(prefix="adata_log_backfill_"))
            _dayb = _db / datetime.now().strftime("%Y-%m-%d")
            _dayb.mkdir(parents=True, exist_ok=True)
            os.environ["ADATA_LOG_DIR"] = str(_db)
            _segb = _dayb / "seg-misc-0001.jsonl"
            _segb.write_text(json.dumps({"schema": SCHEMA, "ts": _iso(time.time()), "level": "INFO",
                                         "logger": "夹具", "event": "msg", "msg": "封口夹具",
                                         "run_id": "20261017-120000-1-夹具", "pid": 1, "seq": 1},
                                        ensure_ascii=False) + "\n", encoding="utf-8")
            _sha_before = _sha256_file(_segb)
            _w0 = _seal_write_manifest(_dayb, [_segb.name], only_missing=True)
            check("㉘ backfill 对**缺失**条目：正常补录", _w0["filled"] == [_segb.name], str(_w0)[:90])
            with open(str(_segb), "a", encoding="utf-8") as _fh:      # 篡改：封口后追加一行
                _fh.write(json.dumps({"schema": SCHEMA, "ts": _iso(time.time()), "level": "INFO",
                                      "logger": "篡改", "event": "msg", "msg": "事后补记",
                                      "run_id": "20261017-120000-9-篡改", "pid": 2, "seq": 1},
                                     ensure_ascii=False) + "\n")
            _w1 = _seal_write_manifest(_dayb, [_segb.name], only_missing=True)
            _sha_after = json.loads(_seal_manifest_path(_dayb.name).read_text(encoding="utf-8"))["sealed"][_segb.name]["sha256"]
            check("㉘ backfill 对**已存在且不一致**的条目：必须拒绝覆盖并点名（抹红通道）",
                  bool(_w1["refused"]) and not _w1["written"] and _sha_after == _sha_before,
                  "refused=%s written=%s sha 未变=%s" % (len(_w1["refused"]), len(_w1["written"]), _sha_after == _sha_before))
            _w2 = _seal_write_manifest(_dayb, [_segb.name], only_missing=True, force=True)
            check("㉘ `force=True` 才允许覆盖（且调用侧要打显式警告）",
                  bool(_w2["written"]) and not _w2["refused"], str(_w2)[:90])
            shutil.rmtree(_db, ignore_errors=True)
            os.environ.pop("ADATA_LOG_DIR", None)
            # ㉙ 按**段数**触发的 sweep（独立验收 ③：L9 上限 20 不许抬 ⇒ 改机制）
            _sa = Path(tempfile.mkdtemp(prefix="adata_log_sweepat_"))
            _days_a = _sa / datetime.now().strftime("%Y-%m-%d")
            _days_a.mkdir(parents=True, exist_ok=True)
            os.environ["ADATA_LOG_DIR"] = str(_sa)
            for _i in range(_sweep_at()):                                     # 造够阈值的在写段（都不是本进程的）
                (_days_a / ("seg-misc~p99%02d-0001.jsonl.tmp" % _i)).write_text(
                    json.dumps({"schema": SCHEMA, "ts": _iso(time.time()), "level": "INFO",
                                "logger": "夹具", "event": "msg", "msg": "段数触发夹具",
                                "run_id": "20261017-1300%02d-1-夹具" % _i, "pid": 1, "seq": 1},
                               ensure_ascii=False) + "\n", encoding="utf-8")
            _sweep_state_path().write_text(json.dumps({"ts": time.time()}), encoding="utf-8")   # 刚扫过 ⇒ 只有段数能放行
            os.environ["ADATA_LOG_SWEEP_MIN_AGE"] = "0"         # 夹具是刚写的 ⇒ 允许 0 秒最小年龄（真实缺省 20s）
            check("㉙ 段数 ≥ 阈值时未被节流挡住（段数触发合并）",
                  _sweep_at() <= len(list_segments(_days_a, tmp_only=True)),
                  "阈值 %d，在写段 %d" % (_sweep_at(), len(list_segments(_days_a, tmp_only=True))))
            maybe_sweep()
            check("㉙ maybe_sweep 在段数触发下真的合并了（在写段归零、只出封口段）",
                  not list_segments(_days_a, tmp_only=True) and bool(list(_days_a.glob("seg-*.jsonl"))),
                  "剩 in-flight %d" % len(list_segments(_days_a, tmp_only=True)))
            shutil.rmtree(_sa, ignore_errors=True)
            os.environ.pop("ADATA_LOG_SWEEP_MIN_AGE", None)
            os.environ.pop("ADATA_LOG_DIR", None)
            check("㉒ 合并后输入段已删（不留孤儿）",
                  not p_live.exists() and not r_seal["undeleted"], str(r_seal["undeleted"])[:80])
            check("㉒ 已封口段里是在写时写下的全部记录（一条不少）",
                  "在写的段" in sealed_p.read_text(encoding="utf-8"))
            # ㉑ 写方身份自检（复核稿 O3）：路径所指与句柄所指**不是同一个文件** ⇒ 必须换段，
            #    绝不往那个路径追加（Rust 侧 share-delete 下 rename 会成功，这条是它们的唯一防线）
            _h = _SegmentHandler(p_live.parent, "misc", 8 << 20)
            _ok_fresh = _h._identity_ok()
            _h.path = p_live.parent / "seg-misc-9998.jsonl.tmp"      # 路径被换到别处（模拟句柄跟丢）
            _ok_stale = _h._identity_ok()
            _rec = logging.LogRecord("t", logging.INFO, __file__, 1, "msg", None, None)
            _rec._adata = {"level": "INFO", "logger": "t", "event": "msg", "data": None,
                           "dur_ms": None, "rc": None, "ok": None, "err": None, "chain_id": None,
                           "quiet": True, "seq": 1}
            _h.setFormatter(_JsonFormatter(None))
            _h.emit(_rec)
            check("㉑ 写方身份自检：路径≠句柄 ⇒ 换段（绝不往那个路径追加）",
                  _ok_fresh and not _ok_stale and "seg-misc-9998" not in str(_h.path),
                  "fresh=%s stale=%s path=%s" % (_ok_fresh, _ok_stale, getattr(_h.path, "name", None)))
            _h.close()
            # ㉓ 孤儿 .tmp（无人封口）必须**被报出来**（不许静默丢）
            r_orphan = seal_day(p_live.parent, max_age=999999)
            check("㉓ 孤儿 .tmp 显式报出（skipped_open 点名；不静默丢）",
                  bool(r_orphan["skipped_open"]) and all(
                      (p_live.parent / n).is_file() for n in r_orphan["skipped_open"]),
                  "skipped=%s" % (r_orphan["skipped_open"][:3],))
            # 复原到 **cli_root**：后面的 ⑰/⑱ 用的就是 ⑯ 那套 7 文件夹具（外层 finally 再还 keep_root）
            os.environ["ADATA_LOG_DIR"] = str(cli_root)
            _reset_for_test()
            t17 = _cli(["stats", "--day", "2026-10-15"])
            check("⑰ stats --day 能取指定历史日（该日行 + 总数 + 失败计数）",
                  "2026-10-15" in t17 and "总数 7" in t17 and "失败" in t17, (t17.splitlines() or [""])[0])
            j17 = json.loads([l for l in _cli(["stats", "--day", "2026-10-15", "--json"]).splitlines() if l.strip()][-1])
            check("⑰ stats --json 带 day 与读数", j17.get("data", {}).get("day") == "2026-10-15"
                  and j17.get("data", {}).get("n_runs_total") == 7, str(j17.get("data", {}).get("day")))

            def _first3(argv):
                txt = _cli(argv)
                return [l for l in txt.splitlines() if l.strip()][2:5]

            check("⑱ 对拍：按需读（--limit 3）与全量扫描（--max-files 100）行**逐位一致**",
                  _first3(["list", "--day", "2026-10-15", "--limit", "3"]) ==
                  _first3(["list", "--day", "2026-10-15", "--limit", "3", "--max-files", "100"]),
                  str(_first3(["list", "--day", "2026-10-15", "--limit", "3"])))
            bad_cap = 0
            for v in ("0", "-1", "abc", str(MAX_FILES_CEILING + 1)):
                try:
                    resolve_max_files(v)
                except ValueError:
                    bad_cap += 1
            check("⑱ 上限 fail-closed：0/负数/非数/超上界一律拒（不静默当成「不限」）", bad_cap == 4,
                  "拒了 %d/4" % bad_cap)
            os.environ[ENV_MAX_FILES] = "5"
            check("⑱ 上限可配：ADATA_LOG_MAX_FILES=5 生效（--max-files 优先）",
                  resolve_max_files() == 5 and resolve_max_files("9") == 9)
            os.environ.pop(ENV_MAX_FILES, None)
        finally:
            if keep_root is None:
                os.environ.pop("ADATA_LOG_DIR", None)
            else:
                os.environ["ADATA_LOG_DIR"] = keep_root
            shutil.rmtree(cli_root, ignore_errors=True)
    finally:
        _reset_for_test()
        for k, v in env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)

    if verbose:
        print("\n自检：" + str(n_pass) + " PASS / " + str(n_fail) + " FAIL")
        if n_fail:
            print("失败项：")
            for name, ok, note in results:
                if not ok:
                    print("  - " + name + "  " + note)
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    sys.exit(_cli_main(sys.argv[1:]))
