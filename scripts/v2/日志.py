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


def _run_files(d: Path, run_id: str, all_names):
    """一个 run 的读写次序：后备文件（.N，越旧越先）-> 当前文件。"""
    names = [n for n in all_names if n.startswith(run_id + ".jsonl")]

    def key(n: str):
        m = re.search(r"\.jsonl\.(\d+)$", n)
        return int(m.group(1)) if m else 0

    return [d / n for n in sorted(names, key=key, reverse=True)]


def _scan_run(d: Path, run_id: str, names, max_lines: int = 400000) -> RunInfo:
    info = RunInfo(run_id, d.name, d)
    info.files = _run_files(d, run_id, names)
    for i, fp in enumerate(info.files):
        try:
            info.bytes += fp.stat().st_size
        except Exception:                                        # noqa: BLE001
            pass
        last_is_current = (i == len(info.files) - 1)
        try:
            # 流式读 + 一行前瞻：这样才能判断"解析不了的那行是不是文件最后一行"
            # （在跑的 run 末行可能写一半 -> 容忍为 truncated；中间坏行 -> bad_lines，L2 判据要红）
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                pend = None
                for line in f:
                    if pend is not None:
                        _feed(info, pend, False, max_lines)
                    pend = line
                if pend is not None:
                    _feed(info, pend, bool(last_is_current), max_lines)
            continue
        except Exception:                                        # noqa: BLE001
            continue
    return info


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
                 "n_scanned", "n_files_scanned", "n_matched", "per_day", "stop_reason")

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
        head = "总数 %d    已读 %d/%d" % (self.n_runs_total, self.n_scanned, self.n_runs_total)
        if self.stop_reason == "cap":
            return (head + "    截断：是（读取上限 %d 个文件已触顶 ⇒ 读数偏少；"
                    "提高用 --max-files 或 %s，单天读全用 --day <D>）" % (self.max_files, ENV_MAX_FILES))
        if self.stop_reason == "budget":
            return (head + "（按需读 %d 个：顺序=新→旧，只取显示所需）    截断：否"
                    "（全窗口读数用 stats，读全某天用 --day <D>）" % self.n_scanned)
        return head + "    截断：否（读取上限 %d 个文件）" % self.max_files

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
    for dname, dpath in _day_dirs(days, day, root):
        try:
            names = [n for n in os.listdir(dpath) if ".jsonl" in n and os.path.isfile(dpath / n)]
        except Exception:                                        # noqa: BLE001
            continue
        groups = {}
        for n in names:
            groups.setdefault(n.split(".jsonl")[0], []).append(n)
        ids = sorted(groups, reverse=True)                       # 确定性：新 → 旧
        out.n_runs_total += len(ids)
        out.n_files_total += len(names)
        entry = {"day": dname, "n_runs": len(ids), "n_files": len(names), "scanned": 0,
                 "files_scanned": 0, "complete": False}
        out.per_day.append(entry)
        if stopped:
            continue                                             # 已停：只数不读（总数仍准）
        for rid in ids:
            ns = groups[rid]
            if out.n_files_scanned and out.n_files_scanned + len(ns) > cap:
                stopped = True
                break
            info = _scan_run(dpath, rid, names)
            out.n_scanned += 1
            out.n_files_scanned += len(ns)
            entry["scanned"] += 1
            entry["files_scanned"] += len(ns)
            if command and command not in (info.command, info.run_id):
                if out.n_files_scanned >= cap:
                    stopped = True
                    break
                continue
            out.append(info)
            if cap <= out.n_files_scanned:
                stopped = True
                break
            if scan_runs is not None and len(out) >= max(1, int(scan_runs)):
                out.scan_runs = max(1, int(scan_runs))
                out.stop_reason = "budget"
                out.n_matched = len(out)
                for e in out.per_day:
                    e["complete"] = (e["scanned"] == e["n_runs"])
                out.sort(key=lambda r: (r.day, r.run_id), reverse=True)
                return out
        entry["complete"] = (entry["scanned"] == entry["n_runs"])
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

KNOWN = {
    "list": {"--days": True, "--day": True, "--command": True, "--limit": True,
             "--max-files": True, "--json": False},
    "tail": {"-n": True, "--level": True, "--max-files": True, "--json": False},
    "stats": {"--days": True, "--day": True, "--max-files": True, "--json": False},
    "grep": {"--days": True, "--level": True, "--limit": True, "--run": True,
             "--max-files": True, "--json": False},
    "prune": {"--keep-days": True, "--total-gb": True, "--yes": False, "--dry-run": False, "--json": False},
    "path": {"--json": False},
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


def cmd_path(argv) -> int:
    opts, pos = _parse("path", argv)
    root = _log_dir()
    today = root / time.strftime("%Y-%m-%d")
    files = sorted(today.glob("*.jsonl")) if today.is_dir() else []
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
    if not argv or argv[0] in ("-h", "--help", "help"):
        print((USAGE or "").strip())
        return 0
    if argv[0] == "--self-test":
        return _self_test()
    sub = argv[0]
    if sub not in KNOWN:
        print("bad_args: 未知子命令 " + sub + "（list|tail|stats|grep|prune|path|--self-test）", file=sys.stderr)
        return 2
    try:
        return {"list": cmd_list, "tail": cmd_tail, "stats": cmd_stats,
                "grep": cmd_grep, "prune": cmd_prune, "path": cmd_path}[sub](argv[1:])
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
        txt = Path(lg.path).read_text(encoding="utf-8")
        check("③ 级别过滤：WARN 下 INFO 不落盘（负例）", "不该出现" not in txt and "该出现" in txt)
        os.environ.pop("ADATA_LOG_LEVEL", None)

        # ④ seq 单调无洞
        seqs = [json.loads(l)["seq"] for l in txt.strip().splitlines()]
        check("④ seq 从 1 起单调无洞", seqs == list(range(1, len(seqs) + 1)), str(seqs))

        # ⑤ 脱敏：键名/Bearer/字面量打码；sha256 不被打码（负例）
        _reset_for_test()
        sha = "a" * 64
        os.environ["ADATA_LOG_SECRETS"] = "supersecretvalue"
        lg = setup("自检脱敏", console=False)
        lg.info("带 Bearer abcdef123456 的消息", token="T-1234567890", password="p@ss", sha256=sha,
                note="supersecretvalue 出现在这")
        lg.done(0)
        body = json.dumps([json.loads(l) for l in Path(lg.path).read_text(encoding="utf-8").strip().splitlines()],
                          ensure_ascii=False)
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
        recs = [json.loads(l) for l in Path(lg.path).read_text(encoding="utf-8").strip().splitlines()]
        st = [r for r in recs if r.get("event") == "step.finish"]
        check("⑥ step.finish 带 dur_ms/ok", len(st) == 2 and st[0].get("ok") is True and "dur_ms" in st[0],
              str([(s.get("event"), s.get("ok")) for s in st]))
        check("⑥ 负例：抛异常时 ok=False 且 err.tb 在",
              len(st) == 2 and st[1].get("ok") is False and bool((st[1].get("err") or {}).get("tb")))
        check("⑥ step 不吞异常（照旧外抛）", raised)

        # ⑦ 轮转（max_mb 极小 -> 出现 .1 后备）
        _reset_for_test()
        lg = setup("自检轮转", console=False, max_mb=0.0005)
        for i in range(80):
            lg.info("填充行 " + "x" * 60 + " #" + str(i))
        lg.done(0)
        check("⑦ 单文件超限轮转出 .1 后备", Path(lg.path + ".1").is_file(),
              str(sorted(p.name for p in day_dir().iterdir())[-3:]))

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
        recs = [json.loads(l) for l in Path(lg.path).read_text(encoding="utf-8").strip().splitlines()]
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
        check("⑭ 且退出码已落 run.finish", _scan_run(Path(lg.path).parent,
                                                     Path(lg.path).name.split(".jsonl")[0],
                                                     [Path(lg.path).name]).rc == 6)

        # ⑬ 收尾包装 Log.run 必须可调用（防被 self.run 属性遮蔽 —— 2026-10-12 实测踩过）
        _reset_for_test()
        lg = setup("自检收尾包装", console=False)
        _rc = lg.run(lambda: 7)
        check("⑬ Log.run(fn) 返回 fn 的 rc 且落 run.finish", _rc == 7 and callable(getattr(Log, "run", None)),
              "rc=" + str(_rc))
        _rr = _scan_run(Path(lg.path).parent, Path(lg.path).name.split(".jsonl")[0], [Path(lg.path).name])
        check("⑬ run() 后 run.finish 已落（rc=7）", _rr.finished and _rr.rc == 7, "finished=%s rc=%s" % (_rr.finished, _rr.rc))

        # ⑫ 未调 done ⇒ finished=False（stats 单列"未收尾"）
        _reset_for_test()
        lg = setup("自检未收尾", console=False)
        lg.info("还没结束")
        lg._flush()
        p3 = Path(lg.path)
        ri3 = _scan_run(p3.parent, p3.name.split(".jsonl")[0], [p3.name])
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
