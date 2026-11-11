//! adata_log —— 全项目统一日志的 **Rust 侧内核**（契约正本 = .agents\docs\日志系统.md，契约 v1 冻结）。
//!
//! 为什么自建而不用 tracing/log/env_logger：契约要的是**与 Python 侧同一套字段**（§2.2）
//! 与**同一份人读格式**（§2.3），现成门面带自己的字段模型与格式化器，接起来反而要写适配层；
//! 本 crate 只用 workspace 已有的 serde_json，零新增外部依赖。
//!
//! 契约逐条落地（引用 §号）：
//! - §2.1 一次进程运行 = 一个 JSONL 文件：<ADATA_LOG_DIR>\<YYYY-MM-DD>\<run_id>.jsonl；
//! - §2.2 每条 = **单行** JSON（中文原样、不转义）；schema/ts/level/logger/event/msg/run_id/pid/seq 必填；
//! - §2.3 人读 = **stderr**：INFO「[HH:MM:SS] msg」、WARN「[HH:MM:SS] WARN msg」、
//!   ERROR「[HH:MM:SS] ERROR msg」、DEBUG「[HH:MM:SS] DBG msg」；带 data 时尾部追加「 k=v」；
//! - §2.4 环境开关同名同义，**非法值一律回落默认、不报错**；
//! - §2.5 脱敏**只按键名与显式字面量**，不做任何启发式 —— 对 sha256/长十六进制打码会打掉
//!   公告/研报/内容指纹的**判据本身**；
//! - §4.2 公开 API：init/info/warn/error/debug/event/scope/finish/path；
//! - §7.3 自身故障必须 **fail-open**：目录/文件/锁出问题都降级 console 或静默，**绝不 panic、绝不 Err**。
//!
//! 人读落点（与 Python 侧 _emit 的 quiet 规则逐字对齐）：**run.start/run.finish/run.abort 只落盘、
//! 不上 console**；其余事件（msg/step.*/业务事件）都上 console。理由：§1 把「人读输出逐字节不变」
//! 列为改造目标，接入方（md_tools 的 out()、strategy/sim_train 的打印口径）原有文本一行不动。
//!
//! 级别门槛（§2.3/§2.4）：**对所有记录生效**（含 run.start/run.finish）—— Python 侧 _emit 就是
//! 这么写的（那边也不给 run.finish 开后门）。两侧在同一个开关下必须给出同样的文件内容，
//! 否则跨语言对拍会先在这里分叉。
//!
//! 字段口径（对齐 Python scripts\v2\日志.py::_JsonFormatter，2026-10-12 实盘对照）：
//! 记录**顺序**照 §2.2 表；ok 是**顶层**字段（不是 data.ok）；空 data 不落盘；
//! counts 写成 {LEVEL: n} 的 dict；run.start 的 msg=开始：<命令>、run.finish 的 msg=结束 rc=<rc>。

use serde_json::{Map, Value, json};
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::sync::{Mutex, MutexGuard, Once, OnceLock};
use std::time::Instant;

/// 契约版本（§2.2）：与 Python scripts\v2\日志.py::SCHEMA **必须同值**（门禁 L6 跨语言同构）。
pub const SCHEMA: i64 = 1;

/// 落盘根默认值（§2.4）。用项目既有的正斜杠写法（与 backup.rs 的 E:/A-data 一致）。
const DEFAULT_DIR: &str = "E:/A-data/logs";
/// 单文件上限默认值（MB，§2.4）。非法/0 一律回落本值。
const DEFAULT_MAX_MB: u64 = 50;

// ---------------------------------------------------------------- 分段不可变日志（2026-10-17）
// 设计与 Python 侧同构：`scripts/v2/日志.py`（SEG_PREFIX / SEG_TMP_SUFFIX / DEFAULT_SEG_MB / seg_key）
//   logs\<YYYY-MM-DD>\seg-<key>-<NNNN>.jsonl.tmp   ← 在写（读侧照读；备份跳过）
//   logs\<YYYY-MM-DD>\seg-<key>-<NNNN>.jsonl       ← 已封口（由 `日志.py seal` 做 fsync+rename）
// 为什么：单日 3.9k~15.6k 个小文件（中位 600 B）⇒ `stats --days 7` 33.9s、每份快照要为 logs 建
// 2.6 万个硬链接 ⇒ 2026-10-15 起 logs 干脆不进档。84% 的量来自本 crate 的三个二进制。
const SEG_PREFIX: &str = "seg-";
const SEG_TMP_SUFFIX: &str = ".jsonl.tmp";
const SEG_WIDTH: usize = 4;
const DEFAULT_SEG_MB: u64 = 8;
/// 单条记录上限（字节）：跨进程共享段按行追加的**原子性**前提（Windows 单次写 ≤64KB）
const MAX_LINE_BYTES: usize = 64 * 1024;
static TRUNCATED_LINE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
const ENV_SEGMENT: &str = "ADATA_LOG_SEGMENT";
const ENV_SEG_MB: &str = "ADATA_LOG_SEG_MB";
/// 令牌文件（§2.5.3）：存在则把其内容注册为字面量，出现即打码。
const TOKEN_FILE: &str = r"E:\A-data\tushare_token.local";
/// 只落盘、不上 console 的事件（§2.3 人读口径；与 Python 侧 _emit 的 quiet 默认一致）。
const QUIET_EVENTS: &[&str] = &["run.start", "run.finish", "run.abort"];
/// 兜底收尾（run.abort）的文案：与 Python 侧 atexit 的 _atexit **逐字一致** ——
/// 跨语言排障时 grep 同一条即可（§2.6）。
const ABORT_MSG: &str = "进程退出但未调用 log.done(rc)：rc 未知";
/// 键名命中即脱敏（§2.5.1 的正则展开为字面子串 —— 不引 regex crate）。
/// api[_-]?key 允许空分隔符，故 apikey/accesskey/privatekey 也要列上。
const SECRET_KEY_PARTS: &[&str] = &[
    "token",
    "secret",
    "password",
    "passwd",
    "pwd",
    "authorization",
    "cookie",
    "api_key",
    "api-key",
    "apikey",
    "access_key",
    "access-key",
    "accesskey",
    "private_key",
    "private-key",
    "privatekey",
];

/// 级别（§2.2 的 level 值域去掉 CRITICAL —— 契约里 Rust 侧只用四档）。
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Level {
    Debug,
    Info,
    Warn,
    Error,
}

impl Level {
    /// §2.4：大小写不敏感；**非法值回落 INFO**（不报错）。
    ///
    /// 与 Python _norm_level 对齐：WARNING 归 WARN；**CRITICAL/FATAL 归最严重档**。
    ///
    /// ⚠️ 为什么不能像原来那样回落 INFO（2026-10-12 修）：CRITICAL/FATAL 是**比 ERROR 更严重**的
    /// 级别，回落 INFO 等于把最严重的记录降级成"普通信息" —— 一旦有人写 ADATA_LOG_LEVEL=CRITICAL
    /// 想"只看最严重的"，门槛反而变成 INFO（全放行）；中文档（FATAL）更是直接被吞。
    /// Rust 侧 Level 只有四档（§2.2 的 CRITICAL 没有对应枚举），故按"归最严重档"= Error 处理。
    /// CRIT 一并收：Python 的 _norm_level 把 CRIT 也归一成 CRITICAL，两侧口径因此仍一致。
    pub fn parse(s: &str) -> Level {
        match s.trim().to_ascii_uppercase().as_str() {
            "DEBUG" => Level::Debug,
            "WARN" | "WARNING" => Level::Warn,
            "ERROR" => Level::Error,
            "CRITICAL" | "FATAL" | "CRIT" => Level::Error,
            _ => Level::Info,
        }
    }

    /// §2.2：写入记录的 level 值（大写）。
    pub fn as_str(&self) -> &'static str {
        match self {
            Level::Debug => "DEBUG",
            Level::Info => "INFO",
            Level::Warn => "WARN",
            Level::Error => "ERROR",
        }
    }

    /// §2.3：人读前缀（INFO 无前缀）。
    fn prefix(self) -> &'static str {
        match self {
            Level::Debug => "DBG",
            Level::Info => "",
            Level::Warn => "WARN",
            Level::Error => "ERROR",
        }
    }

    fn rank(self) -> u8 {
        match self {
            Level::Debug => 0,
            Level::Info => 1,
            Level::Warn => 2,
            Level::Error => 3,
        }
    }

    fn idx(self) -> usize {
        self.rank() as usize
    }
}

/// 进程内可变状态：全部在 Logger::inner 的一把锁下（§2.2 的 seq 靠它单调）。
struct Inner {
    /// 当前段的路径（分段模式会滚）；`path()` 报的就是它 —— 消费方要的是「现在在写哪个文件」
    path: PathBuf,
    /// 段所在日目录 + 段键（滚动时用它算下一个 seq）
    dir: PathBuf,
    key: String,
    seq: u64,
    file: Option<File>,
    bytes: u64,
    finished: bool,
    /// 各级计数（run.finish 的 data，§2.6「各级计数」）：[debug, info, warn, error]
    counts: [u64; 4],
}

/// 可选字段（§2.2 表的后半段）。**ok 是顶层字段而不是 data.ok** —— 与 Python 侧
/// _JsonFormatter 的 6 个可选键（chain_id/dur_ms/rc/ok/data/err）同位置：
/// 门禁 L6 比的是「两侧字段名集合一致」，放错位置就判红（2026-10-12 实测 Python 侧 step.finish 带顶层 ok）。
#[derive(Default)]
struct Extra {
    dur_ms: Option<i64>,
    rc: Option<i32>,
    ok: Option<bool>,
    data: Option<Value>,
    /// §2.2 的 err{type,msg,tb}：异常/panic 栈（由 panic hook 兜底填，正常路径恒 None）
    err: Option<Value>,
}

/// 是否只落盘、不上 console（§2.3 人读口径）：与 Python 侧 _emit 的 quiet 默认逐字一致。
fn is_quiet(event: &str) -> bool {
    QUIET_EVENTS.contains(&event)
}

/// 字符串的 JSON 转义：交给 serde_json，**不手写转义表** —— 漏一个控制字符就会破行（§2.2 单行）。
fn jstr(s: &str) -> String {
    serde_json::to_string(s).unwrap_or_else(|_| "\"\"".to_string())
}

/// 空 data（{} / [] / ""）不落盘：Python 侧 _JsonFormatter 的判定是 v not in (None, {}, "")。
fn has_content(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Object(m) => !m.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::String(s) => !s.is_empty(),
        _ => true,
    }
}

/// §2.6：各级计数照 Python 侧 counts 的形状：{LEVEL: n}，**只列出现过的级别**。
///
/// run.finish 与 run.abort 共用（两处的 data.counts 在 Python 侧也是同一个 dict 形状）。
fn counts_obj(counts: &[u64; 4]) -> Map<String, Value> {
    let mut m = Map::new();
    for (i, name) in ["DEBUG", "INFO", "WARN", "ERROR"].iter().enumerate() {
        if counts[i] > 0 {
            m.insert((*name).to_string(), json!(counts[i]));
        }
    }
    m
}

/// 取前 n 个**字符**：Python 的 str[:400] 是字符口径，按字节切会切碎 UTF-8（panic 兜底路径绝不能 panic）。
fn truncate_chars(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// 取末尾 n 个**字符**：与 Python 的 tb[-8000:] 同口径（回溯栈保留最近的一段才有用）。
fn truncate_tail_chars(s: &str, n: usize) -> String {
    let cnt = s.chars().count();
    if cnt <= n {
        return s.to_string();
    }
    s.chars().skip(cnt - n).collect()
}

/// 一次进程运行的日志句柄（§2.1）。
///
/// 内部状态用 Mutex 保护（多线程写同一 run 时 seq 不丢号、文件不交错）；
/// 所有写入**吞掉错误**（§7.3 fail-open），故 Logger 上没有会返回 Err 的方法。
pub struct Logger {
    /// §2.2 logger 字段：命令名（中文亦可）
    command: String,
    run_id: String,
    chain_id: Option<String>,
    pid: u32,
    /// 本次 run 的 jsonl 路径；文件 sink 未启用/打不开时为空
    file_path: PathBuf,
    min_level: Level,
    console: bool,
    max_bytes: u64,
    secrets: Vec<String>,
    started: Instant,
    inner: Mutex<Inner>,
}

impl Logger {
    /// 读环境、建目录、开文件（§2.4/§2.1）。**任何一步失败都只降级，不 panic、不 Err**（§7.3）。
    fn create(command: &str) -> Logger {
        let command = if command.is_empty() {
            "unknown"
        } else {
            command
        };
        let pid = std::process::id();
        let parts = now_parts();
        let day = format!("{:04}-{:02}-{:02}", parts.0, parts.1, parts.2);
        let stamp = run_stamp(parts, now_micros());
        // §2.1：run_id = <YYYYMMDD>-<HHMMSSµs>-<pid>-<slug>（**微秒**，2026-11-11 修 DEF-20261110-01
        // 的 Rust 残项；见 run_stamp 的 docstring）；ADATA_RUN_ID 显式指定时用它（测试/复跑对拍）。
        // 显式 run_id 同样过 slug 清洗 —— 它要当文件名用，含路径分隔符会写到别的目录去。
        let run_id = match env_str("ADATA_RUN_ID") {
            Some(v) => sanitize(&v),
            None => format!("{stamp}-{pid}-{}", sanitize(command)),
        };
        let root = env_str("ADATA_LOG_DIR").unwrap_or_else(|| DEFAULT_DIR.to_string());
        let file_enabled = env_flag("ADATA_LOG", true);
        let dir = PathBuf::from(&root).join(&day);
        // 分段（缺省）：段键 = chain-<slug> 或 misc；段阈值取 min(ADATA_LOG_SEG_MB, ADATA_LOG_MAX_MB)
        let key = writer_seg_key(); // **写者键**（含 ~writer_tag）⇒ 每进程一个段
        let max_bytes = env_u64("ADATA_LOG_MAX_MB")
            .filter(|m| *m > 0)
            .unwrap_or(DEFAULT_MAX_MB)
            .min(seg_mb())
            .saturating_mul(1024 * 1024);
        let file_path = if segment_enabled() {
            pick_segment(&dir, &key, max_bytes).unwrap_or_else(|| dir.join(seg_tmp_name(&key, 1)))
        } else {
            dir.join(format!("{run_id}.jsonl"))
        };
        let file = if file_enabled {
            if segment_enabled() {
                open_segment(&file_path)
            } else {
                open_sink(&file_path)
            }
        } else {
            None
        };
        let file_path_clone = file_path.clone();
        // 追加模式：**必须从现有大小起算**，否则阈值只在本次进程写满 8MB 才触发（段会无限涨）
        let bytes0 = file
            .as_ref()
            .and_then(|f| f.metadata().ok())
            .map(|m| m.len())
            .unwrap_or(0);
        let logger = Logger {
            command: command.to_string(),
            run_id,
            chain_id: env_str("ADATA_CHAIN_ID"),
            pid,
            file_path,
            min_level: Level::parse(&env_str("ADATA_LOG_LEVEL").unwrap_or_default()),
            console: env_flag("ADATA_LOG_CONSOLE", true),
            max_bytes,
            secrets: collect_secrets(),
            started: Instant::now(),
            inner: Mutex::new(Inner {
                path: file_path_clone,
                dir,
                key,
                seq: 0,
                file,
                bytes: bytes0,
                finished: false,
                counts: [0; 4],
            }),
        };
        // §2.6：init 的第一条就是 run.start（含 argv，脱敏由 write_record 统一做）——
        // 这也是「谁在什么时候怎么被调起来的」的唯一权威记录。
        logger.write_run_start();
        logger
    }

    /// §2.6：run.start —— msg=开始：<命令>，data 的键与 Python 侧 setup() 一致（argv/cwd/level/file）。
    ///
    /// 用 args_os + to_string_lossy：std::env::args() 在参数含非法 UTF-8 时**会 panic**，
    /// 而本 crate 的硬要求是永不 panic（§7.3）。argv 去掉 argv[0] —— Python 侧同口径用 sys.argv[1:]。
    fn write_run_start(&self) {
        let argv: Vec<String> = std::env::args_os()
            .skip(1)
            .map(|a| a.to_string_lossy().into_owned())
            .collect();
        let cwd = std::env::current_dir()
            .map(|p| p.display().to_string())
            .unwrap_or_default();
        let mut data = Map::new();
        data.insert("argv".into(), json!(argv));
        data.insert("cwd".into(), json!(cwd));
        data.insert("level".into(), json!(self.min_level.as_str()));
        if let Some(name) = self.file_path.file_name() {
            data.insert("file".into(), json!(name.to_string_lossy())); // 建 run 时所在段（会滚）
        }
        let ex = Extra {
            data: Some(Value::Object(data)),
            ..Default::default()
        };
        self.write_record(
            Level::Info,
            "run.start",
            &format!("开始：{}", self.command),
            ex,
        );
    }

    /// 中毒也必须 fail-open：持锁线程 panic 过就取回内部值继续用（§7.3），**不 unwrap、不 panic**。
    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn info(&self, msg: &str) {
        self.write_record(Level::Info, "msg", msg, Extra::default());
    }

    pub fn warn(&self, msg: &str) {
        self.write_record(Level::Warn, "msg", msg, Extra::default());
    }

    pub fn error(&self, msg: &str) {
        self.write_record(Level::Error, "msg", msg, Extra::default());
    }

    pub fn debug(&self, msg: &str) {
        self.write_record(Level::Debug, "msg", msg, Extra::default());
    }

    /// 一条业务事件记录（§2.2 的「业务事件名」）：level 恒 INFO，data 脱敏后落盘。
    pub fn event(&self, kind: &str, msg: &str, data: Value) {
        let kind = if kind.is_empty() { "msg" } else { kind };
        self.write_record(
            Level::Info,
            kind,
            msg,
            Extra {
                data: Some(data),
                ..Default::default()
            },
        );
    }

    /// §4.2：scope(name) —— **进入即写 step.start**，Drop 写 step.finish + dur_ms；
    /// Scope::ok(false) 标失败（ERROR + ok=false）。与 Python 侧 with log.step(name) 同构。
    pub fn scope(&self, name: &str) -> Scope<'_> {
        self.write_record(Level::Info, "step.start", name, Extra::default());
        Scope {
            logger: self,
            name: name.to_string(),
            started: Instant::now(),
            ok: true,
        }
    }

    /// §2.6：写 run.finish（含 rc/dur_ms/各级计数）→ flush → 返回 rc。幂等：第二次只返回 rc。
    pub fn finish(&self, rc: i32) -> i32 {
        let dur_ms = self.started.elapsed().as_millis() as i64;
        let counts = {
            let mut g = self.lock();
            if g.finished {
                return rc;
            }
            g.finished = true;
            g.counts
        };
        let ex = Extra {
            dur_ms: Some(dur_ms),
            rc: Some(rc),
            data: Some(json!({ "counts": counts_obj(&counts) })),
            ..Default::default()
        };
        self.write_record(Level::Info, "run.finish", &format!("结束 rc={rc}"), ex);
        // flush：进程可能马上退出，缓冲区里的最后一条必须落地（§2.6「收尾」）
        let mut g = self.lock();
        self.flush_locked(&mut g);
        rc
    }

    /// 持锁内的 run.abort：形状与 Python 侧 atexit 的 _atexit **逐字同构**
    /// （level=WARN、msg 见 ABORT_MSG、dur_ms + counts、**rc 缺省**）。
    ///
    /// ⚠️ 原设计里本方法还有第二个调用方：进程退出兜底（C 运行库的 atexit，覆盖
    /// std::process::exit）。实测那条路**走不通**（见本节末尾的已知限制），调用方已删 ——
    /// 保留成"持锁内的小工具"而不是整段删掉，是为了 abort 记录的形状只有一处定义。
    /// 调用方负责持锁、且已确认未收尾（见 panic_fallback）。
    fn write_abort_locked(&self, g: &mut Inner) {
        let dur_ms = self.started.elapsed().as_millis() as i64;
        // counts 取「写这条之前」的快照 —— 与 Python 侧 data={"counts": dict(run.counts)} 同口径
        let ex = Extra {
            dur_ms: Some(dur_ms),
            data: Some(json!({ "counts": counts_obj(&g.counts) })),
            ..Default::default()
        };
        if let Some((msg, ex)) = self.prepare(Level::Warn, ABORT_MSG, ex) {
            self.emit_locked(g, Level::Warn, "run.abort", &msg, ex);
        }
    }

    /// §2.6 panic 兜底：写 error 记录（顶层 err{type,msg,tb}）+ run.abort，并 flush。
    ///
    /// 与 Python 语义逐条对齐：
    /// - ① error 记录 = Python 的 **excepthook**（event=error、msg=「未捕获异常：」+文本、
    ///   顶层 err{type,msg,tb}）；type 恒 "panic"（Python 那边写的是异常类名）；
    /// - ② run.abort = Python 的 **atexit**（「未收尾」的收尾）。为什么不是 finish(101)：
    ///   Python 里「崩溃且无 rc」走的正是 run.abort（§2.6：rc 缺省 = 没走到正常收尾）；
    ///   finish(101) 会把「没收尾」记成「正常收尾 rc=101」，而 101 也不在 CLI 规范 §2 的 0..3 值域内。
    ///   （Python 的 log.run() 包装层是「error 记录 + rc=3」，那是**包装层**语义；Rust 三个程序
    ///   没有这层包装，崩溃即无 rc ⇒ 与 atexit 那条同构。）
    ///
    /// 锁纪律：本方法与 write_abort_locked 走的都是 **try_lock**（绝不 lock()）——
    /// panic 可能就发生在**持锁期间**（panic hook 在 unwinding **之前**跑，锁守卫还没析构，
    /// 同一线程再 lock() = 自锁）；锁被占就丢一条记录，绝不 hang（§7.3）。调用方另套了一层
    /// catch_unwind。
    fn panic_fallback(&self, payload: &str, tb: &str) {
        let Ok(mut g) = self.inner.try_lock() else {
            return;
        };
        let err = json!({
            "type": "panic",
            "msg": truncate_chars(payload, 400), // 与 Python str(ev)[:400] 同口径
            "tb": truncate_tail_chars(tb, 8000), // 与 Python tb[-8000:] 同口径
        });
        // ① error 记录（Python excepthook 的形状；msg 前缀照抄，便于跨语言 grep 同一条）
        let ex = Extra {
            err: Some(err),
            ..Default::default()
        };
        if let Some((msg, ex)) = self.prepare(Level::Error, &format!("未捕获异常：{payload}"), ex)
        {
            self.emit_locked(&mut g, Level::Error, "error", &msg, ex);
        }
        // ② run.abort：只在未收尾时写 —— 已正常 finish 过的 run 不该被 panic 追认成「未收尾」
        if !g.finished {
            g.finished = true; // 先钉住，避免与其它兜底路径重复写（幂等的前提）
            self.write_abort_locked(&mut g);
        }
        self.flush_locked(&mut g);
    }

    /// §4.2：本次 run 的 jsonl 路径；未启用（ADATA_LOG=0 / 目录建不了 / 打不开）= 空串。
    pub fn path(&self) -> String {
        // 分段模式：报**当前段**（句柄可能已经滚过；`file_path` 是建 run 时那一个）
        let g = self.lock();
        if g.file.is_some() && !g.path.as_os_str().is_empty() {
            return g.path.display().to_string();
        }
        String::new()
    }

    /// 记录总入口：级别门槛 → 脱敏 → seq/ts（同一把锁下）→ 文件 sink → console sink。
    fn write_record(&self, level: Level, event: &str, msg: &str, ex: Extra) {
        let Some((msg, ex)) = self.prepare(level, msg, ex) else {
            return; // 被级别门槛淘汰（§2.4）
        };
        let mut g = self.lock();
        self.emit_locked(&mut g, level, event, &msg, ex);
    }

    /// 前置（**不持锁**）：级别门槛（§2.4）+ 脱敏（§2.5）。None = 该条被门槛淘汰。
    ///
    /// 为什么从 write_record 里拆出来：兜底路径（panic hook / 进程退出回调）只能走 try_lock
    /// （理由见 panic_fallback 的 try_lock 说明），拆开后两条路径共用**同一份**门槛与脱敏口径，
    /// 不会各写一套。
    fn prepare(&self, level: Level, msg: &str, ex: Extra) -> Option<(String, Extra)> {
        // §2.4：门槛对**所有**记录生效（含 run.start/run.finish）—— 与 Python 侧 _emit 同口径
        if level.rank() < self.min_level.rank() {
            return None;
        }
        // §2.5：先脱敏再落任何 sink（console 也是 sink，漏一条就等于把令牌打进终端/滚动日志）
        let msg = redact_msg(msg, &self.secrets);
        let data = ex
            .data
            .map(|d| redact_value(&d, &self.secrets))
            .filter(has_content);
        Some((msg, Extra { data, ..ex }))
    }

    /// 持锁内的落盘：seq/ts 分配 → 文件 sink → console sink（调用方已持有 g）。
    fn emit_locked(&self, g: &mut Inner, level: Level, event: &str, msg: &str, ex: Extra) {
        g.seq += 1;
        let seq = g.seq;
        g.counts[level.idx()] += 1;
        // ts 与 seq 在同一次持锁里取 → 文件里 seq 的顺序与 ts 单调一致（门禁 L2 判据）
        let ts = now_ts();
        let hms = ts.get(11..19).unwrap_or("").to_string();
        let console_line = if self.console && !is_quiet(event) {
            Some(console_line(&hms, level, msg, ex.data.as_ref()))
        } else {
            None
        };

        let Some(line) = self.build_record(&ts, level, event, msg, seq, &ex) else {
            return; // 序列化失败（理论上不会）也只静默 —— fail-open
        };
        self.sink_file(g, &line);
        if let Some(line) = console_line {
            // §2.3：人读走 stderr；eprintln! 写失败会 panic，这里手写 write 吞错（§7.3）
            let mut err = std::io::stderr().lock();
            let _ = writeln!(err, "{line}");
            let _ = err.flush();
        }
    }

    /// flush（fail-open）：进程可能马上退出，缓冲区里的最后一条必须落地（§2.6「收尾」）。
    fn flush_locked(&self, g: &mut Inner) {
        if let Some(f) = g.file.as_mut() {
            let _ = f.flush();
        }
    }

    /// §2.2 记录 → 单行 JSON：**字段顺序照契约表**（schema/ts/level/logger/event/msg/run_id/pid/seq/
    /// chain_id/dur_ms/rc/ok/data），与 Python 侧 _JsonFormatter 的插入序一致 —— 便于人读同一段记录、
    /// 也便于逐行对拍。中文原样（serde_json 默认不转义非 ASCII）；字符串里的换行由它转义。
    fn build_record(
        &self,
        ts: &str,
        level: Level,
        event: &str,
        msg: &str,
        seq: u64,
        ex: &Extra,
    ) -> Option<String> {
        let mut s = String::with_capacity(256 + msg.len());
        s.push_str("{\"schema\":");
        s.push_str(&SCHEMA.to_string());
        s.push_str(",\"ts\":");
        s.push_str(&jstr(ts));
        s.push_str(",\"level\":");
        s.push_str(&jstr(level.as_str()));
        s.push_str(",\"logger\":");
        s.push_str(&jstr(&self.command));
        s.push_str(",\"event\":");
        s.push_str(&jstr(event));
        s.push_str(",\"msg\":");
        s.push_str(&jstr(msg));
        s.push_str(",\"run_id\":");
        s.push_str(&jstr(&self.run_id));
        s.push_str(",\"pid\":");
        s.push_str(&self.pid.to_string());
        s.push_str(",\"seq\":");
        s.push_str(&seq.to_string());
        if let Some(c) = self.chain_id.as_deref() {
            s.push_str(",\"chain_id\":");
            s.push_str(&jstr(c));
        }
        if let Some(d) = ex.dur_ms {
            s.push_str(",\"dur_ms\":");
            s.push_str(&d.to_string());
        }
        if let Some(r) = ex.rc {
            s.push_str(",\"rc\":");
            s.push_str(&r.to_string());
        }
        if let Some(ok) = ex.ok {
            s.push_str(",\"ok\":");
            s.push_str(if ok { "true" } else { "false" });
        }
        if let Some(d) = &ex.data {
            s.push_str(",\"data\":");
            s.push_str(&serde_json::to_string(d).ok()?);
        }
        // err 排在 data 之后 —— 与 Python _JsonFormatter 的可选键次序
        // （chain_id/dur_ms/rc/ok/data/err）逐位一致，便于逐行对拍
        if let Some(e) = &ex.err {
            s.push_str(",\"err\":");
            s.push_str(&serde_json::to_string(e).ok()?);
        }
        s.push('}');
        Some(s)
    }

    /// 文件 sink：超上限先轮转（§2.4 .1/.2），写失败即静默降级（§7.3）。
    fn sink_file(&self, g: &mut Inner, line: &str) {
        if g.file.is_none() {
            return;
        }
        // ① 身份自检（分段模式）：段被封口/被换名 ⇒ 立刻换段，**绝不追加进已封口段**
        if segment_enabled() && !identity_ok(g) {
            self.roll(g);
        }
        let need = line.len() as u64 + 1;
        // ② 满阈值 ⇒ 滚到下一个 seq（分段模式）或 .1/.2 轮转（旧模式）
        if self.max_bytes > 0 && g.bytes > 0 && g.bytes + need > self.max_bytes {
            if segment_enabled() {
                self.roll(g);
            } else {
                self.rotate(g);
            }
        }
        let Some(f) = g.file.as_mut() else {
            return;
        };
        // 🔴 **行 + 换行必须在同一次 write**（2026-10-17 实测缺陷）：拆成两次 write 时，
        // 段是**多进程共享**的 ⇒ P1 写完行、P2 插进来写它的行、P1 再写 `\n` ⇒ 两条记录被粘成一行
        // （门禁 L2 判「坏行」：实测 `Extra data: line 1 column 234`，两条 md_tools 记录首尾相接）。
        // Windows 上单次 `WriteFile`（追加模式）对 ≤64KB 是原子的 ⇒ 拼成一次写。
        // 单条上限：跨进程共享段的「按行原子」依赖「一次 write ≤64KB」（Windows 的追加写）
        let line: &str = if line.len() > MAX_LINE_BYTES {
            TRUNCATED_LINE.swap(true, Ordering::Relaxed);
            "{\"schema\":1,\"level\":\"WARN\",\"logger\":\"log\",\"event\":\"msg\",\"msg\":\"record too large\",\"data\":{\"_truncated\":true},\"run_id\":\"truncated\",\"pid\":0,\"seq\":0}"
        } else {
            line
        };
        let mut buf = String::with_capacity(line.len() + 1);
        buf.push_str(line);
        buf.push('\n');
        // 段是**本进程独有**的（段名带写者标识）⇒ 单写者，**不需要任何锁**：一次 write_all 即可。
        let ok = f.write_all(buf.as_bytes()).is_ok();
        if ok {
            g.bytes += need;
        } else {
            // 盘满 / 句柄失效：记录已进 console（若有），文件侧静默停写 —— 绝不 panic、绝不 Err
            g.file = None;
        }
    }

    /// 分段滚动：换到下一个 seq 的 `.tmp`（**只做这个**；封口由 `日志.py seal` 负责）。
    ///
    /// fail-open：任何一步失败 ⇒ 文件 sink 置空（记录仍进 console），绝不 panic、绝不 Err。
    fn roll(&self, g: &mut Inner) {
        g.file = None;
        let p = match pick_segment(&g.dir, &g.key, self.max_bytes) {
            Some(p) => p,
            None => return,
        };
        let f = match open_segment(&p) {
            Some(f) => f,
            None => return,
        };
        g.bytes = f.metadata().map(|m| m.len()).unwrap_or(0);
        g.path = p;
        g.file = Some(f);
    }

    /// 轮转：<run_id>.jsonl → .1 → .2（最多 2 个后备，§2.4；仅 `ADATA_LOG_SEGMENT=0` 的旧形态）。
    fn rotate(&self, g: &mut Inner) {
        g.file = None; // Windows 不能重命名打开中的文件 → 先放手
        if g.path.as_os_str().is_empty() {
            return;
        }
        let p1 = with_suffix(&g.path, ".1");
        let p2 = with_suffix(&g.path, ".2");
        let _ = std::fs::remove_file(&p2); // 超出 2 个后备的最老一份直接丢
        let _ = std::fs::rename(&p1, &p2);
        let _ = std::fs::rename(&self.file_path, &p1);
        g.file = open_sink(&g.path);
        g.bytes = std::fs::metadata(&g.path).map(|m| m.len()).unwrap_or(0);
    }
}

/// scope() 的 RAII 句柄：Drop 时写 step.finish（§4.2）。
pub struct Scope<'a> {
    logger: &'a Logger,
    name: String,
    started: Instant,
    ok: bool,
}

impl Scope<'_> {
    /// 标失败：Drop 时写 step.finish（ok=false / ERROR）。
    pub fn ok(&mut self, ok: bool) {
        self.ok = ok;
    }
}

impl Drop for Scope<'_> {
    fn drop(&mut self) {
        let dur_ms = self.started.elapsed().as_millis() as i64;
        // 与 Python _Step.__exit__ 同口径：成功 = <name> 完成 / INFO；失败 = <name> 失败 / ERROR；
        // ok 放**顶层字段**（不是 data.ok）—— 门禁 L6 比字段集合，位置错了就分叉。
        let (level, msg) = if self.ok {
            (Level::Info, format!("{} 完成", self.name))
        } else {
            (Level::Error, format!("{} 失败", self.name))
        };
        let ex = Extra {
            dur_ms: Some(dur_ms),
            ok: Some(self.ok),
            ..Default::default()
        };
        self.logger.write_record(level, "step.finish", &msg, ex);
    }
}

// ---------------------------------------------------------------- 全局实例（§4.2 自由函数）

static LOGGER: OnceLock<Logger> = OnceLock::new();

/// §4.2：初始化全局 logger（**幂等**：第一次调用定 command，之后原样返回同一实例）。
///
/// 永不 panic（§7.3）：建目录/开文件失败只降级 console。
/// ⚠️ 自由函数（info 等）会隐式 init("") —— 若在 init("md_tools") **之前**调用它们，
/// 全局实例就定型成 logger="unknown"。三个程序都在 main 第一行 init，故实际不会发生。
pub fn init(command: &str) -> &'static Logger {
    let logger = LOGGER.get_or_init(|| Logger::create(command));
    // §2.6 两条兜底（panic hook / 进程退出回调）在全局实例就位后安装：
    // 回调里必须能拿到 LOGGER（回调是全局的，拿不到实例就只能空转）。
    // Once ⇒ 幂等；两次安装各自 fail-open（见函数内注释）。
    FALLBACKS.call_once(install_fallbacks);
    logger
}

/// 兜底只装一次（init 幂等，但 info 等自由函数也会走 init）。
static FALLBACKS: Once = Once::new();

/// §2.6：装上"进程没能正常收尾"的兜底（panic hook）。**任何一步失败都静默**（§7.3）。
///
/// ⚠️ 只有这一条：std::process::exit 那条**实测做不到**，理由与证据见本节末尾的已知限制。
fn install_fallbacks() {
    install_panic_hook();
}

/// §2.6 panic 兜底：写 error 记录（顶层 err{type,msg,tb}）+ run.abort。
///
/// 为什么是 panic hook 而不是 catch_unwind 包 main：三个程序的 panic 是**进程级终点**
/// （默认 panic=unwind，代码跑不到 finish 那行）；hook 是唯一能在**栈还在**时拿到位置与回溯的
/// 地方。且 hook 对"被 catch_unwind 吃掉的 panic"同样触发 —— 本项目不吞 panic，这正是要的语义。
fn install_panic_hook() {
    static HOOKED: Once = Once::new();
    HOOKED.call_once(|| {
        // ⚠️ set_hook 在**当前线程正在 panic** 时会 panic；init 若被 panic 期间的 Drop 调到，
        // 这里就必须让路（§7.3）——先判 panicking，绝不把 init 自己变成二次 panic。
        if std::thread::panicking() {
            return;
        }
        // 先摘旧钩子：那是 std 默认钩子（测试里是 libtest 的）。我们**必须原样回链调用它**，
        // 否则 panic 的默认 stderr 文本会消失 —— 那是行为变更，违反 §2.3「人读输出不变」
        // （hook 只加不减：多落一条记录，人读一个字节都不动）。
        let prev = std::panic::take_hook();
        std::panic::set_hook(Box::new(move |info| {
            // §7.3：钩子里绝不许再 panic（panic 期间再 panic = 进程 abort，连默认 stderr 都留不下）
            // ——整段再套一层 catch_unwind，钩子自身的任何意外都不许改变进程的退出形态。
            let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                if let Some(log) = LOGGER.get() {
                    let payload = panic_payload_text(info.payload());
                    let loc = info
                        .location()
                        .map(|l| format!("{}:{}:{}", l.file(), l.line(), l.column()))
                        .unwrap_or_else(|| "?".to_string());
                    let tb = panic_trace_text(&loc, &payload);
                    log.panic_fallback(&payload, &tb);
                }
            }));
            prev(info); // 回链：默认 stderr 输出逐字节不变
        }));
    });
}

/// panic payload → 文本（对位 Python 的 str(ev)）。
///
/// panic!("字面量") 的 payload 是 &'static str、panic!("{}", x) 的是 String；
/// 其余（panic_any 自定义类型）拿不到文本，给显式占位 —— 不静默丢记录。
fn panic_payload_text(payload: &(dyn std::any::Any + Send)) -> String {
    if let Some(s) = payload.downcast_ref::<&'static str>() {
        (*s).to_string()
    } else if let Some(s) = payload.downcast_ref::<String>() {
        s.clone()
    } else {
        "<非字符串 panic payload>".to_string()
    }
}

/// err.tb 的正文：panic 位置 + payload + 回溯。
///
/// Python 那边 tb 是一整份 traceback，形状不同、作用相同：排障时能看出「哪一行、什么错、从哪来」。
/// 回溯用 Backtrace::force_capture()：**不要求先设 RUST_BACKTRACE**（崩溃现场不该依赖环境变量），
/// 拿不到时 std 也会给出一段说明，不空着；整段由 panic_fallback 按 8000 字符截尾（同 Python）。
fn panic_trace_text(loc: &str, payload: &str) -> String {
    let bt = std::backtrace::Backtrace::force_capture();
    format!("panic at {loc}\n{payload}\n{bt}")
}

// ---------------------------------------------------------------- §2.6 process::exit 已知限制
//
// **std::process::exit 路径没有 run.abort —— 实测结论，不是没试**（2026-10-12）：
//
// 试法（照 backup.rs 里 kernel32 的 #[link] 先例）：声明 C 运行库的 atexit 并在 init 时注册回调，
// 回调里 logger 未 finished 就写 run.abort。链接**通过**（四种写法：msvcrt / ucrt / kernel32 /
// 不写 #[link] 全部能编出来），但用探针程序实测三条退出路径：
//   - main 正常返回   → 回调触发 ✓
//   - panic 展开退出   → 回调触发 ✓
//   - std::process::exit(1) → 回调**不触发**（四种写法一致）✗
// 原因：Windows 上 std::process::exit 直接调 ExitProcess，**绕过 C 运行库的退出路径**
// （CRT 的 atexit 表挂在 c::exit 上），故这不是 msvcrt/ucrt 选错库的问题 —— 换库解决不了。
// 与内核对象也无关（ExitProcess 不会回调我们注册过的东西）。
//
// ⇒ 结论（契约里要写明的那条）：**已知限制：process::exit 路径无 run.abort**。
//    md_tools 子模块的 std::process::exit（alpha/kb/lake/status/backup 共 11 处；sim_train 的
//    watch.rs 另有 1 处）仍然会被记成「未收尾」。要根治只有两条路，都不在本 crate 权限内：
//    ① 把那些调用点改成 return（需要动各子模块，本轮禁改）；② 由读侧把 run.abort 视作终止符。
//    另注：Rust 侧因此也**没有**「main 正常返回但没调 finish」的兜底记录（Python 有 atexit 兜）。
//
// 附：那个链接写法会产生 LINK warning LNK4217（rustc 的 linker_messages 告警）。实测
// `linker_messages` **忽略 -D warnings**（构建策略 warning 即错也红不了），所以它本可以留；
// 留不住的是语义 —— 故按「不做假覆盖」原则删掉，不放一个永不触发的兜底装样子。

/// §4.2：全局 INFO（转发 init 返回的实例）。
pub fn info(msg: &str) {
    init("").info(msg);
}

/// §4.2：全局 WARN。
pub fn warn(msg: &str) {
    init("").warn(msg);
}

/// §4.2：全局 ERROR。
pub fn error(msg: &str) {
    init("").error(msg);
}

/// §4.2：全局 DEBUG（§2.3：仅 ADATA_LOG_LEVEL=DEBUG 时人读可见）。
pub fn debug(msg: &str) {
    init("").debug(msg);
}

/// §4.2：一条 event 记录。
pub fn event(kind: &str, msg: &str, data: serde_json::Value) {
    init("").event(kind, msg, data);
}

/// §4.2：作用域计时（Drop 写 step.finish+dur_ms）。
pub fn scope(name: &str) -> Scope<'static> {
    init("").scope(name)
}

/// §4.2：收尾（写 run.finish 含 rc/dur_ms，flush），返回 rc —— 方便 return adata_log::finish(rc);
pub fn finish(rc: i32) -> i32 {
    init("").finish(rc)
}

/// §4.2：本次 run 的 jsonl 路径；未启用 = 空串。
pub fn path() -> String {
    init("").path()
}

// ---------------------------------------------------------------- 环境（§2.4）

fn env_str(name: &str) -> Option<String> {
    match std::env::var(name) {
        Ok(v) if !v.trim().is_empty() => Some(v.trim().to_string()),
        _ => None,
    }
}

/// §2.4：只认契约写明的 0/off（关）与 1/on（开），**其余一律回落默认、不报错**。
fn env_flag(name: &str, default: bool) -> bool {
    match std::env::var(name) {
        Ok(v) => match v.trim().to_ascii_lowercase().as_str() {
            "0" | "off" => false,
            "1" | "on" => true,
            _ => default,
        },
        Err(_) => default,
    }
}

fn env_u64(name: &str) -> Option<u64> {
    std::env::var(name)
        .ok()
        .and_then(|v| v.trim().parse::<u64>().ok())
}

/// §2.5.4：ADATA_LOG_SECRETS 的字面量；§2.5.3：令牌文件内容（若存在）。
///
/// 两道门槛（2026-10-12 与 Python 日志.py::register_secret 对齐）：
/// - **≥8 字符才登记**（两条路共用，见 long_enough）—— 此前 ADATA_LOG_SECRETS **没有门槛**，
///   一个 2~3 字符的"密钥"几乎必然出现在正常正文里，会把整篇日志吃成 ***（过度打码）；
/// - 令牌文件**再加**「不含空白」：它可能是一份带注释/多行的配置，把一整段塞进字面量同理。
///   这一条是 Rust 侧比 Python 更严的地方（Python 的 register_secret 只判 ≥8），按既定口径保留。
fn collect_secrets() -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    if let Some(list) = env_str("ADATA_LOG_SECRETS") {
        for part in list.split(',') {
            let t = part.trim();
            if long_enough(t) {
                out.push(t.to_string());
            }
        }
    }
    if let Ok(s) = std::fs::read_to_string(TOKEN_FILE) {
        let t = s.trim();
        if long_enough(t) && !t.contains(char::is_whitespace) {
            out.push(t.to_string());
        }
    }
    out
}

/// §2.5 字面量登记的**共用门槛**：≥8 字符（= Python 的 if len(v) >= 8）。
///
/// 按字符数而不是字节数 —— Python 的 len(str) 是码点数；两者对 CJK 串结论不同。
fn long_enough(s: &str) -> bool {
    s.chars().count() >= 8
}

// ---------------------------------------------------------------- 脱敏（§2.5）

/// §2.5.1：键名（忽略大小写）命中即整值替换为 ***（是**子串**匹配：tushare_token 也算命中）。
fn key_is_secret(key: &str) -> bool {
    let low = key.to_ascii_lowercase();
    SECRET_KEY_PARTS.iter().any(|p| low.contains(p))
}

/// §2.5：对 data 递归脱敏（对象按键名、字符串值再过一遍消息规则）。
///
/// ⚠️ **不做启发式**：sha256/MD5/长十六进制一律原样保留 —— 公告 ann_id、研报指纹这些
/// 判据就是哈希本身，打码会把判据一起打掉（§2.5 末段）。
fn redact_value(v: &Value, secrets: &[String]) -> Value {
    match v {
        Value::Object(m) => {
            let mut out = Map::new();
            for (k, val) in m {
                let nv = if key_is_secret(k) {
                    Value::String("***".to_string())
                } else {
                    redact_value(val, secrets)
                };
                out.insert(k.clone(), nv);
            }
            Value::Object(out)
        }
        Value::Array(a) => Value::Array(a.iter().map(|x| redact_value(x, secrets)).collect()),
        Value::String(s) => Value::String(redact_msg(s, secrets)),
        other => other.clone(),
    }
}

/// §2.5.2 + §2.5.4：消息里的凭据形态与显式字面量 → ***。
///
/// 顺序与 Python 侧 _redact_text 一致：先按正则抹凭据，再过字面量表。
/// （顺序反了会与 Python 分叉 —— 字面量可能落在刚抹出来的文本里，反之不会。）
fn redact_msg(s: &str, secrets: &[String]) -> String {
    // 与 Python 的短路等价：不含这两个词就不跑正则（纯省事，语义不变）
    let mut out = if has_auth_hint(s) {
        redact_auth_tokens(s)
    } else {
        s.to_string()
    };
    for sec in secrets {
        if !sec.is_empty() && out.contains(sec.as_str()) {
            out = out.replace(sec.as_str(), "***");
        }
    }
    out
}

/// §2.5.2 正则里的两条分支：**只有这两个词**会触发打码。
const AUTH_KEYWORDS: &[&str] = &["bearer", "authorization"];

/// 大小写不敏感地找 bearer/authorization（= Python 侧 low=s.lower() 后 in 的等价物）。
fn has_auth_hint(s: &str) -> bool {
    let b = s.as_bytes();
    AUTH_KEYWORDS.iter().any(|kw| {
        let k = kw.as_bytes();
        b.windows(k.len()).any(|w| w.eq_ignore_ascii_case(k))
    })
}

/// Python 正则 \b 里「词字符」的定义：字母/数字/下划线（Unicode 口径 —— 汉字也算词字符，
/// 故「中bearer」两侧都不算边界，与 Python 的 str 模式一致）。
fn is_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// 在 s 的字节位置 i 处匹配 (?i)\b(bearer|authorization)\b，命中则返回关键字字节长度。
///
/// 关键字是纯 ASCII ⇒ 命中处必是 UTF-8 字符边界（续字节 ≥0x80 不可能等于 ASCII 字母），
/// 内部可以安全按字节比较；两侧的边界用 char 判（等价于 Python 的 Unicode \b）。
fn auth_keyword_at(s: &str, i: usize) -> Option<usize> {
    let len = auth_keyword_prefix(s, i)?;
    // clippy::question_mark：None 分支等价于 ? 提前返回（2026-10-12 门禁 clippy -D warnings）
    let prev_ok = s
        .get(..i)?
        .chars()
        .next_back()
        .map(|c| !is_word_char(c))
        .unwrap_or(true);
    let next_ok = s
        .get(i + len..)?
        .chars()
        .next()
        .map(|c| !is_word_char(c))
        .unwrap_or(true);
    if prev_ok && next_ok { Some(len) } else { None }
}

/// 不带 \b 断言的关键字前缀匹配 —— 正则里**嵌套**的那个 (?:bearer|authorization) 就是没有断言的。
fn auth_keyword_prefix(s: &str, i: usize) -> Option<usize> {
    let rest = s.as_bytes().get(i..)?;
    AUTH_KEYWORDS
        .iter()
        .find(|kw| rest.len() >= kw.len() && rest[..kw.len()].eq_ignore_ascii_case(kw.as_bytes()))
        .map(|kw| kw.len())
}

/// §2.5.2 的凭据形态（**与 Python scripts\v2\日志.py::_SECRET_PAT 逐字等价**，2026-10-12 对齐）：
///
/// ```text
/// (?i)\b(bearer|authorization)\b(\s*[:=]?\s*)(?:(?:bearer|authorization)\s+)?([A-Za-z0-9._\-]{1,})
/// 替换 \1\2***
/// ```
///
/// 三条口径：
/// - **保留关键字（\1）与分隔符（\2）** —— 人读上下文还在，看得出这里本来是个凭据；
/// - **无长度下限** —— "Bearer abc" 也抹（短令牌照样是令牌）；
/// - **嵌套关键字一并吃掉** —— "Authorization: Bearer abc123" → "Authorization: ***"。
///
/// ⚠️ 无分隔符也命中（"Authorization abc" → "Authorization ***"）：这是正本 Python 的既有行为
/// （正则里 [:=]? 是可选的），**对齐优先于「看起来更精确」** —— 两侧对同一条消息必须给出同一个
/// 结果，否则跨语言对拍先在这里分叉。
/// ⚠️ 只按这条正则判，**不做任何启发式**：sha256/MD5 一律原样保留（§2.5 末段 —— 公告 ann_id、
/// 研报指纹的判据就是哈希本身，打码等于把判据一起打掉）。
fn redact_auth_tokens(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut copied = 0usize; // 已拷贝进 out 的位置
    let mut i = 0usize; // 扫描位置
    while i < s.len() {
        if let Some(klen) = auth_keyword_at(s, i) {
            // 组2：\s*[:=]?\s*
            let mut p = skip_ws(s, i + klen);
            if s[p..].starts_with(':') || s[p..].starts_with('=') {
                p = skip_ws(s, p + 1);
            }
            // 可选嵌套关键字 + \s+（注意：嵌套处**没有** \b 断言，见正则原文）
            let mut vstart = p;
            if let Some(nlen) = auth_keyword_prefix(s, p) {
                let w = skip_ws(s, p + nlen);
                if w > p + nlen {
                    vstart = w; // \s+ 至少要一个空白才成立
                }
            }
            // 值：[A-Za-z0-9._\-]{1,}（至少一个字符，**无长度下限**）
            let vend = vstart + value_len(&s[vstart..]);
            if vend > vstart {
                out.push_str(&s[copied..i]); // 关键字之前
                out.push_str(&s[i..p]); // \1\2：关键字 + 分隔符，原样保留
                out.push_str("***");
                i = vend;
                copied = vend;
                continue;
            }
        }
        // 整体匹配失败 ⇒ 引擎从下一个字符重试（re.sub 的扫描语义）
        i += next_char_len(s, i);
    }
    out.push_str(&s[copied..]);
    out
}

/// 跳过空白并返回新位置：Python 的 \s 对 str 是 Unicode 口径（全角空格/NBSP 都算）。
fn skip_ws(s: &str, mut i: usize) -> usize {
    while let Some(c) = s[i..].chars().next() {
        if !c.is_whitespace() {
            break;
        }
        i += c.len_utf8();
    }
    i
}

/// 值类 [A-Za-z0-9._\-] 的连续长度（全 ASCII，字节数 = 字符数）。
fn value_len(s: &str) -> usize {
    s.as_bytes()
        .iter()
        .take_while(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
        .count()
}

/// 下一个字符的字节长度（调用方保证 i < s.len()；切在半个字符上时保守前进 1 字节）。
fn next_char_len(s: &str, i: usize) -> usize {
    s[i..].chars().next().map(char::len_utf8).unwrap_or(1)
}

// ---------------------------------------------------------------- 人读格式（§2.3）

/// §2.3：格式由级别决定 —— 见文件头表格；带 data 时尾部追加「 k=v」。
///
/// ⚠️ data 的键序：serde_json 的 Map 默认是 BTreeMap（**键序 = 字典序**），不是契约 §2.3 写的
/// 「插入序」。要真插入序得给 serde_json 开 preserve_order feature（= 引入 indexmap），
/// 与「零新增外部依赖」冲突 —— 故按字典序，且**只影响 console 的 k=v 顺序**，
/// 落盘字段集合不受影响（门禁 L6 比的是集合）。
fn console_line(hms: &str, level: Level, msg: &str, data: Option<&Value>) -> String {
    let mut s = format!("[{hms}] ");
    let p = level.prefix();
    if !p.is_empty() {
        s.push_str(p);
        s.push(' ');
    }
    s.push_str(msg);
    if let Some(Value::Object(m)) = data {
        for (k, v) in m {
            s.push(' ');
            s.push_str(k);
            s.push('=');
            s.push_str(&kv_text(v));
        }
    }
    s
}

/// k=v 里的值：字符串原样、其余走紧凑 JSON（数组/对象也打印）。
fn kv_text(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

// ---------------------------------------------------------------- 时间 / 路径

/// Windows SYSTEMTIME（与 backup.rs::SysTime 同构；项目零依赖取本地时间的既有做法）。
#[cfg(windows)]
#[repr(C)]
#[derive(Default)]
struct SysTime {
    y: u16,
    mo: u16,
    _dow: u16,
    d: u16,
    h: u16,
    mi: u16,
    s: u16,
    _ms: u16,
}

#[cfg(windows)]
#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetLocalTime(t: *mut SysTime);
}

/// 本地墙钟 (年,月,日,时,分,秒) —— **Windows 版**：kernel32 `GetLocalTime`。
#[cfg(windows)]
fn now_parts() -> (i32, u32, u32, u32, u32, u32) {
    let mut t = SysTime::default();
    unsafe { GetLocalTime(&mut t) };
    (
        t.y as i32,
        t.mo as u32,
        t.d as u32,
        t.h as u32,
        t.mi as u32,
        t.s as u32,
    )
}

/// 本地墙钟 —— **非 Windows 版（2026-10-23 实盘容器化新增）**。
///
/// 为什么必须另写一份：原实现无条件 `#[link(name = "kernel32")]` ⇒ **Linux 上编译能过、
/// 链接必失败**（`rust-lld: error: unable to find library -lkernel32`，实测 8 分钟编译后炸在
/// 链接）。实盘容器跑在 Linux 服务器上，`strategy` 二进制必须能在那里构建。
///
/// 口径：本 crate 零外部依赖（铁律），所以不引 libc，直接用「UTC 秒 + 时区偏移 + 公历换算」。
/// 时区来源：`ADATA_TZ_OFFSET_HOURS`（显式，整数小时）→ 否则 `TZ` 含 `Shanghai`/`Asia` ⇒ +8 →
/// 否则 0（UTC）。⚠️ 只支持整小时偏移：本系统只用 UTC 与 Asia/Shanghai（+8，无夏令时），
/// 足够；出现半小时时区时**必须**显式设 `ADATA_TZ_OFFSET_HOURS`，否则时间戳会偏 ——
/// 偏移值会随 `run.start` 记录进日志，可事后核对。
#[cfg(not(windows))]
fn now_parts() -> (i32, u32, u32, u32, u32, u32) {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let local = secs + tz_offset_hours() * 3600;
    let days = local.div_euclid(86_400);
    let sod = local.rem_euclid(86_400);
    let (y, mo, d) = civil_from_days(days);
    (
        y,
        mo,
        d,
        (sod / 3600) as u32,
        ((sod % 3600) / 60) as u32,
        (sod % 60) as u32,
    )
}

/// 时区偏移（小时）—— **Windows 版**：本机为中国标准时间（UTC+8、**无夏令时**），
/// 与 main.rs::LOCAL_NOW_SQL 的注释同源（那边也是显式 +8 小时补偿）。
#[cfg(windows)]
fn tz_offset_hours() -> i64 {
    8
}

/// 时区偏移（小时）。见 [`now_parts`] 非 Windows 版的注释。
#[cfg(not(windows))]
fn tz_offset_hours() -> i64 {
    if let Ok(v) = std::env::var("ADATA_TZ_OFFSET_HOURS") {
        if let Ok(h) = v.trim().parse::<i64>() {
            return h.clamp(-12, 14);
        }
    }
    match std::env::var("TZ") {
        Ok(t) if t.contains("Shanghai") || t.contains("Chongqing") || t.contains("Asia/") => 8,
        _ => 0,
    }
}

/// 当前时刻的微秒部分（0..999_999）—— run_id 唯一性的来源（见 [`run_stamp`]）。
fn now_micros() -> u32 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_micros())
        .unwrap_or(0)
}

/// §2.1 run_id 的时间段：`<YYYYMMDD>-<HHMMSSµs 12 位>`（与 Python 侧 `日志.py::make_run_id` 同口径）。
///
/// 🔴 为什么必须带**微秒**（2026-11-11 实测，DEF-20261110-01 的 Rust 残项）：
/// run_id 的唯一性**不能依赖「pid 不被复用」**——Windows 会复用 pid，本机实测
/// `logs\` 8 天窗口、只取**带写者标签的 run.start** 记录（严格口径）：**3904/4152** 个 pid 值
/// （**94.0%**）对应过 >1 个写者标签（写者标签 [`writer_tag`] 是**每进程一个**的 `OnceLock`
/// ⇒ 两个标签 = 两个不同进程）。秒级戳下「同一秒 + 同一个 pid 值 + 同一个命令」的两个进程会算出
/// **同一个 run_id**，各自从 seq=1 数起 ⇒ 合并后同一 run 呈 `1,1,2,2` ⇒ 门禁 L2 判红。
/// 两例现场：`20261108-103508-25408-md_tools`（`logs\2026-11-08\seg-misc-0618.jsonl`）、
/// `20261111-010517-33040-md_tools`（`logs\2026-11-11\`，两段写者 `~p330400828` / `~p330404f1d`；
/// pid 33040 当天带过 4 个不同写者标签 0828/4f1d/0d54/8289）。
///
/// 微秒为什么够（结构理由，不是"概率小"）：pid 回收必须先「旧进程退出」再「新进程创建」，
/// 两个内核动作耗时远大于 1µs；且同一时刻一个 pid 只属于一个活进程 ⇒ 两个进程的
/// `(µs 戳, pid, slug)` 完全相同在结构上不可能。进程内另有 [`init`] 的 `OnceLock` 守卫
/// （一次进程只建一个 Logger ⇒ 恰好一条 `run.start`）⇒ `(戳, pid, slug)` 唯一 ⇒ run_id 唯一。
///
/// 纯函数（parts/micros 可注入）：回归用例靠它构造「同一秒、同 pid、不同微秒」的两个进程。
/// 回退成秒级（丢掉 `micros`）⇒ `run_stamp_has_microseconds_and_distinguishes_same_second` 变红。
fn run_stamp(parts: (i32, u32, u32, u32, u32, u32), micros: u32) -> String {
    let (y, mo, d, h, mi, s) = parts;
    format!(
        "{y:04}{mo:02}{d:02}-{h:02}{mi:02}{s:02}{:06}",
        micros % 1_000_000
    )
}

/// 公历换算（Howard Hinnant 的 civil_from_days；只含四则运算，无外部依赖）。
#[cfg(not(windows))]
fn civil_from_days(z: i64) -> (i32, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as i64; // [0, 146096]
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365; // [0, 399]
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100); // [0, 365]
    let mp = (5 * doy + 2) / 153; // [0, 11]
    let d = doy - (153 * mp + 2) / 5 + 1; // [1, 31]
    let m = if mp < 10 { mp + 3 } else { mp - 9 }; // [1, 12]
    ((y + i64::from(m <= 2)) as i32, m as u32, d as u32)
}

/// §2.2：YYYY-MM-DDTHH:MM:SS.mmm+08:00。
///
/// - 年月日时分秒取 GetLocalTime（本地墙钟）；
/// - 毫秒取 SystemTime 的小数部分；
/// - 偏移恒 +08:00：本机为中国标准时间（UTC+8、**无夏令时**），与 main.rs::LOCAL_NOW_SQL
///   的注释同源（那边也是显式 +8 小时补偿）。若将来换时区机器，这里要跟着改。
fn now_ts() -> String {
    let (y, mo, d, h, mi, s) = now_parts();
    let ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_millis())
        .unwrap_or(0);
    let off = tz_offset_hours();
    let sign = if off >= 0 { '+' } else { '-' };
    let a = off.abs();
    format!("{y:04}-{mo:02}-{d:02}T{h:02}:{mi:02}:{s:02}.{ms:03}{sign}{a:02}:00")
}

/// §2.1：slug 清洗 —— 非 [0-9A-Za-z_\u4e00-\u9fff.-] 字符换 _。
fn sanitize(s: &str) -> String {
    s.chars()
        .map(|c| {
            let ok = c.is_ascii_alphanumeric()
                || c == '_'
                || c == '.'
                || c == '-'
                || ('\u{4e00}'..='\u{9fff}').contains(&c);
            if ok { c } else { '_' }
        })
        .collect()
}

/// 分段写（Rust 侧）：**缺省开**；`ADATA_LOG_SEGMENT=0` 回退「一 run 一文件」（与 Python 同一个开关）。
///
/// 演进（两版，别照中间的草稿读）：
///   · 第一版是「**多进程共享一个段** + 写方拿 `LockFileEx` 串行化」—— 已**废弃**：Windows 上共享文件
///     「追加打开 + 单次 write」本身不原子（8×500 压测丢 24% 记录 + 369 条粘连坏行），而锁那条路实测自锁
///     （同进程连写 700 条退化到 ~0.25 记录/秒）⇒ 那条路上曾把缺省**关**过一阵（历史，已不成立）。
///   · 现行（2026-10-17 老板定案 ②）：**每进程一个段**（段名带 `~<写者标识>`，见 `writer_seg_key`）⇒
///     **单写者、零锁**；合并/封口由 Python 侧 `日志.py seal` 做（按 run_id 整块搬，原子改名）。
fn segment_enabled() -> bool {
    env_flag(ENV_SEGMENT, true)
}

/// 段阈值 MB：`ADATA_LOG_SEG_MB`（缺省 8）；非法/0 回落缺省。
fn seg_mb() -> u64 {
    env_u64(ENV_SEG_MB)
        .filter(|m| *m > 0)
        .unwrap_or(DEFAULT_SEG_MB)
}

/// 段键：有 chain 用 `chain-<slug>`，否则 `misc`（与 Python `seg_key` 同口径，**零映射表**）。
fn seg_key() -> String {
    match env_str("ADATA_CHAIN_ID") {
        Some(c) if !c.trim().is_empty() => {
            let s = sanitize(&c);
            let s = s.trim_matches('_');
            format!("chain-{}", if s.is_empty() { "run" } else { s })
        }
        _ => "misc".to_string(),
    }
}

/// 本进程的**写者标识**（pid + 随机短串；防 pid 复用撞名）。段是**每进程一个** ⇒ 单写者、无锁。
fn writer_tag() -> &'static str {
    static TAG: OnceLock<String> = OnceLock::new();
    TAG.get_or_init(|| {
        let mut r = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.subsec_nanos())
            .unwrap_or(0);
        let mut s = String::new();
        for _ in 0..4 {
            s.push(char::from_digit(r % 16, 16).unwrap_or('0'));
            r = r / 7 + 13;
        }
        format!("p{}{}", std::process::id(), s)
    })
}

/// 本进程的**写者键** = `<目标键>~<写者标识>`（挑段/滚段都必须用它，否则滚不动；合并时 Python 剥 `~`）。
fn writer_seg_key() -> String {
    format!("{}~{}", seg_key(), writer_tag())
}

/// 在写段名：`seg-<key>~<写者标识>-<NNNN>.jsonl.tmp`（`~` 之后是写者，合并时剥掉）。
fn seg_tmp_name(key: &str, seq: u32) -> String {
    format!(
        "{}{}-{:0width$}{}",
        SEG_PREFIX,
        key,
        seq,
        SEG_TMP_SUFFIX,
        width = SEG_WIDTH
    )
}

/// 在写段的键 ⇒ 目标（封口后）键：剥掉 `~<写者标识>`（与 Python `target_key` 同口径；合并侧在 Python）。
#[cfg(test)]
fn target_key_of(key: &str) -> String {
    key.split('~').next().unwrap_or(key).to_string()
}

/// 解析段名 → (key, seq, is_tmp)；不是段名返回 None。
fn parse_seg(name: &str) -> Option<(String, u32, bool)> {
    let rest = name.strip_prefix(SEG_PREFIX)?;
    let (body, is_tmp) = match rest.strip_suffix(SEG_TMP_SUFFIX) {
        Some(b) => (b, true),
        None => (rest.strip_suffix(".jsonl")?, false),
    };
    let i = body.rfind('-')?;
    let (key, seq_s) = body.split_at(i);
    let seq_s = seq_s.trim_start_matches('-');
    if seq_s.len() != SEG_WIDTH || !seq_s.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    Some((key.to_string(), seq_s.parse().ok()?, is_tmp))
}

/// 挑本次要追加的段：复用最高的未封口 `.tmp`（未满）；没有就 seq = max+1 新建。
///
/// 与 Python 侧同构（含竞态口径）：两个进程同时算到同一个 seq ⇒ 都以**追加**模式打开同名文件 ⇒
/// 自然合流，不丢数据。段**从不在这里封口**（封口 = `日志.py seal` 的 fsync+rename）。
fn pick_segment(dir: &Path, key: &str, max_bytes: u64) -> Option<PathBuf> {
    let mut entries: Vec<(u32, PathBuf, bool, u64)> = Vec::new();
    for e in std::fs::read_dir(dir).ok()? {
        let e = match e {
            Ok(x) => x,
            Err(_) => continue,
        };
        let name = e.file_name().to_string_lossy().into_owned();
        let (k, seq, is_tmp) = match parse_seg(&name) {
            Some(v) => v,
            None => continue,
        };
        if k != key {
            continue;
        }
        let size = e.metadata().map(|m| m.len()).unwrap_or(0);
        entries.push((seq, e.path(), is_tmp, size));
    }
    entries.sort_by_key(|t| t.0);
    if let Some((seq, p, true, size)) = entries.iter().rev().find(|t| t.2) {
        if *size < max_bytes {
            return Some(p.clone());
        }
        return Some(dir.join(seg_tmp_name(key, seq + 1)));
    }
    let nxt = entries.last().map(|t| t.0 + 1).unwrap_or(1);
    Some(dir.join(seg_tmp_name(key, nxt)))
}

/// 打开段：**追加**（多 run 共享一个段 —— 与旧的「截断创建」不同，见 §2.1 的分段修订）。
fn open_segment(path: &Path) -> Option<File> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).ok()?;
    }
    OpenOptions::new().create(true).append(true).open(path).ok()
}

/// 句柄所指文件与路径所指文件**是不是同一个**（防写进已封口段）。
///
/// Windows 上 Rust 的 `OpenOptions` 默认带 `FILE_SHARE_DELETE` ⇒ 封口者 rename **会成功**，
/// 本进程的句柄会跟着改名；不查就会把记录追加进已封口段 ⇒ 破坏不可变性 ⇒ 污染旧快照的硬链接。
/// （Python 侧 `open(...,'a')` 不带 share-delete，OS 会直接挡住 rename —— 两道防线不同源。）
fn identity_ok(g: &Inner) -> bool {
    let file = match g.file.as_ref() {
        Some(f) => f,
        None => return false,
    };
    let a = match file.metadata() {
        Ok(m) => m,
        Err(_) => return false,
    };
    let b = match std::fs::metadata(&g.path) {
        Ok(m) => m,
        Err(_) => return false,
    };
    same_file(&a, &b)
}

#[cfg(windows)]
fn same_file(a: &std::fs::Metadata, b: &std::fs::Metadata) -> bool {
    // ⚠️ `file_index()`/`volume_serial_number()` 仍是**不稳定 API**（`windows_by_handle`，本机 rustc 编不过），
    // 所以用**稳定的** `creation_time()`（NTFS 上每个文件独立、rename 不变、新建必不同）。
    // 「路径已被换成一个新文件」这一情形会因此判 False ⇒ 换段（正是我们要的行为）；
    // 「路径不存在」已在上游 `fs::metadata` 处返回 false。残余风险：新建文件的创建时间戳与旧文件**完全相同**
    // （100ns 粒度），实际不可达；真要更强判据得上 `GetFileInformationByHandle` 的 FFI。
    use std::os::windows::fs::MetadataExt;
    a.creation_time() == b.creation_time()
}

#[cfg(not(windows))]
fn same_file(a: &std::fs::Metadata, b: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    a.ino() == b.ino() && a.dev() == b.dev()
}

// 2026-10-17 老板定案 ②：段改成「**每进程一个**」（段名带写者标识）⇒ 单写者、**不需要锁**。// 这里原先有一套 kernel32 `LockFileEx` 字节区间锁 —— **已删除**：它未收敛（同进程连写 700 条实测// 退化到 ~0.25 记录/秒、154.7s 跑不完，疑似解锁未生效而自锁）；而平台语义本身也不可靠// （Windows 上对同一文件「追加打开 + 单次 write」不原子：8 路并发实测丢 24% 记录 + 369 条粘连坏行，// 见 `.agents\docs\未知陷阱.md`）。结论：**不要用锁去对抗平台语义，改用「不共享文件」**。/// 建目录 + 开文件（**截断**）。
///
/// 为什么截断而不是追加：§2.1「一次进程运行 = 一个文件」。同一个 run_id 的文件已存在，
/// 只可能来自**另一次运行**（时间戳+pid+slug 天然唯一，或 ADATA_RUN_ID 复跑）——
/// 追加会让两个 run 的 seq 在同一文件里各从 1 起，直接踩门禁 L2「seq 1..N 无洞」。
fn open_sink(path: &Path) -> Option<File> {
    let parent = path.parent()?;
    std::fs::create_dir_all(parent).ok()?;
    OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(path)
        .ok()
}

/// p 后面拼一个字符串后缀（.1/.2），走 OsString 以免碰非 UTF-8 路径。
fn with_suffix(p: &Path, suffix: &str) -> PathBuf {
    let mut os = p.as_os_str().to_os_string();
    os.push(suffix);
    PathBuf::from(os)
}

// ---------------------------------------------------------------- 单元测试

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::MutexGuard;

    /// 环境变量是**进程全局**的（§2.4 全走 env）→ 所有改 env 的用例必须串行：
    /// 单测内加一把全局 Mutex（不引 serial_test 之类新 crate）。
    static ENV_LOCK: Mutex<()> = Mutex::new(());

    const ENV_KEYS: &[&str] = &[
        "ADATA_LOG",
        "ADATA_LOG_DIR",
        "ADATA_LOG_LEVEL",
        "ADATA_LOG_CONSOLE",
        "ADATA_LOG_MAX_MB",
        "ADATA_LOG_SECRETS",
        "ADATA_RUN_ID",
        "ADATA_CHAIN_ID",
        "ADATA_LOG_SEGMENT", // 2026-10-17：段形态开关 —— 测试间会互相污染（并行跑）
        "ADATA_LOG_SEG_MB",
    ];

    /// 一次性环境 + 临时落盘根：Drop 时清环境、删临时目录（**绝不污染真实 logs\**）。
    struct EnvCase {
        _g: MutexGuard<'static, ()>,
        dir: PathBuf,
    }

    impl EnvCase {
        fn new(tag: &str, vars: &[(&str, &str)]) -> EnvCase {
            let g = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
            for k in ENV_KEYS {
                unsafe { std::env::remove_var(*k) };
            }
            let nanos = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            let dir = std::env::temp_dir().join(format!(
                "adata_log_test_{}_{tag}_{nanos}",
                std::process::id()
            ));
            let _ = std::fs::create_dir_all(&dir);
            unsafe { std::env::set_var("ADATA_LOG_DIR", &dir) };
            unsafe { std::env::set_var("ADATA_LOG_CONSOLE", "0") }; // 测试不打终端
            for (k, v) in vars {
                unsafe { std::env::set_var(*k, *v) };
            }
            EnvCase { _g: g, dir }
        }

        fn logger(&self, command: &str) -> Logger {
            Logger::create(command)
        }
    }

    impl Drop for EnvCase {
        fn drop(&mut self) {
            for k in ENV_KEYS {
                unsafe { std::env::remove_var(*k) };
            }
            let _ = std::fs::remove_dir_all(&self.dir);
        }
    }

    fn lines(p: &Path) -> Vec<String> {
        std::fs::read_to_string(p)
            .unwrap()
            .lines()
            .map(|s| s.to_string())
            .collect()
    }

    fn parse(l: &str) -> Value {
        serde_json::from_str(l).unwrap_or_else(|e| panic!("不是合法单行 JSON: {e}: {l}"))
    }

    /// 一条记录的**排序后**顶层键集合（门禁 L6「两侧字段名集合一致」的自证工具）。
    fn keys_of(v: &Value) -> Vec<&str> {
        let mut ks: Vec<&str> = v.as_object().unwrap().keys().map(|s| s.as_str()).collect();
        ks.sort_unstable();
        ks
    }

    /// §2.2：字段齐备 + 单行 + 可被 serde_json 解析 + schema=1 + seq 从 1 单调 + 中文原样。
    #[test]
    fn record_fields_single_line_and_parseable() {
        let case = EnvCase::new("fields", &[]);
        let log = case.logger("md_tools");
        log.info("你好 world");
        log.event("build-biz", "开始", json!({"n": 1}));
        log.finish(0);
        let p = PathBuf::from(log.path());
        assert!(p.exists(), "文件 sink 没起来: {p:?}");
        let raw = std::fs::read_to_string(&p).unwrap();
        assert!(raw.contains("你好"), "§2.2：中文必须原样，不得 \\u 转义");
        let ls = raw.lines().collect::<Vec<_>>();
        assert_eq!(ls.len(), 4, "run.start + info + event + run.finish");
        let mut seqs = Vec::new();
        for l in &ls {
            let v = parse(l);
            assert_eq!(v["schema"], json!(SCHEMA));
            for k in [
                "ts", "level", "logger", "event", "msg", "run_id", "pid", "seq",
            ] {
                assert!(v.get(k).is_some(), "缺必填字段 {k}: {l}");
            }
            assert_eq!(v["logger"], json!("md_tools"));
            assert!(v["pid"].is_i64());
            assert!(v["seq"].is_i64());
            seqs.push(v["seq"].as_i64().unwrap());
        }
        assert_eq!(seqs, vec![1, 2, 3, 4], "§2.2：seq 从 1 起单调");
        // §2.2 字段顺序照契约表（与 Python 侧 _JsonFormatter 插入序一致）—— 行首必须这样开头
        assert!(
            ls[0].starts_with("{\"schema\":1,\"ts\":\""),
            "记录字段顺序不对: {}",
            ls[0]
        );
        let first = parse(ls[0]);
        assert_eq!(first["event"], json!("run.start"));
        assert_eq!(first["msg"], json!("开始：md_tools"));
        assert!(
            first["data"]["argv"].is_array(),
            "run.start 的 data 必须含 argv（§2.6）"
        );
        let last = parse(ls[ls.len() - 1]);
        assert_eq!(last["event"], json!("run.finish"));
        assert_eq!(last["msg"], json!("结束 rc=0"));
        assert_eq!(last["rc"], json!(0));
        assert!(last["dur_ms"].is_i64());
        assert!(
            last["data"]["counts"]["INFO"].is_i64(),
            "run.finish 的 counts 是 dict"
        );
        // 文件名与 run_id 的关系（门禁 L1 判据，2026-10-17 分段修订）：
        //   旧形态 `<run_id>.jsonl` ⇒ 主干必须等于 run_id；段形态 `seg-<key>-NNNN.jsonl[.tmp]` ⇒ 合段名契约
        let fname = p.file_name().unwrap().to_string_lossy().to_string();
        assert!(
            parse_seg(&fname).is_some()
                || fname == format!("{}.jsonl", last["run_id"].as_str().unwrap()),
            "文件名既不是段名也不是 run 文件名: {fname}"
        );
    }

    /// §2.2：记录是**单行** —— msg 里的换行必须被 JSON 转义，不许外泄成两条记录。
    #[test]
    fn newline_in_msg_stays_single_line() {
        let case = EnvCase::new("newline", &[]);
        let log = case.logger("md_tools");
        log.info("a\nb");
        log.finish(0);
        let ls = lines(Path::new(&log.path()));
        assert_eq!(ls.len(), 3, "run.start + 1 条消息 + run.finish");
        assert_eq!(parse(&ls[1])["msg"], json!("a\nb"));
    }

    /// §2.3：人读格式**逐字符**（级别前缀 + [HH:MM:SS] 形状）；§2.2：ts 形状。
    #[test]
    fn console_format_is_exact_per_level() {
        assert_eq!(
            console_line("16:36:15", Level::Info, "hello", None),
            "[16:36:15] hello"
        );
        assert_eq!(
            console_line("16:36:15", Level::Warn, "hello", None),
            "[16:36:15] WARN hello"
        );
        assert_eq!(
            console_line("16:36:15", Level::Error, "hello", None),
            "[16:36:15] ERROR hello"
        );
        assert_eq!(
            console_line("16:36:15", Level::Debug, "hello", None),
            "[16:36:15] DBG hello"
        );
        assert_eq!(
            console_line("16:36:15", Level::Info, "x", Some(&json!({"n": 3}))),
            "[16:36:15] x n=3"
        );
        let ts = now_ts();
        assert_eq!(ts.len(), 29, "ts 长度不对: {ts}");
        assert_eq!(ts[4..5].to_string(), "-");
        assert_eq!(ts[10..11].to_string(), "T");
        assert_eq!(ts[19..20].to_string(), ".");
        assert_eq!(ts[11..19].len(), 8, "HH:MM:SS");
        assert!(ts.ends_with("+08:00"), "ts 必须带 +08:00 偏移: {ts}");
    }

    /// §2.4：Level::parse 大小写不敏感；非法值回落 INFO（不报错）。
    #[test]
    fn level_parse_case_insensitive_and_illegal_falls_back() {
        assert_eq!(Level::parse("debug"), Level::Debug);
        assert_eq!(Level::parse("DEBUG"), Level::Debug);
        assert_eq!(Level::parse("Debug"), Level::Debug);
        assert_eq!(Level::parse(" info "), Level::Info);
        assert_eq!(Level::parse("WARN"), Level::Warn);
        assert_eq!(Level::parse("Error"), Level::Error);
        for bad in ["", "verbose", "trace", "0", "???"] {
            assert_eq!(Level::parse(bad), Level::Info, "非法值应回落 INFO: {bad}");
        }
        assert_eq!(Level::Debug.as_str(), "DEBUG");
        assert_eq!(Level::Info.as_str(), "INFO");
        assert_eq!(Level::Warn.as_str(), "WARN");
        assert_eq!(Level::Error.as_str(), "ERROR");
    }

    /// §2.4（2026-10-12 修）：CRITICAL/FATAL（以及 Python 认得的 CRIT）**归最严重档 Error**，
    /// 不许静默回落 INFO —— 那会把最严重的记录降级成"普通信息"，还会让
    /// ADATA_LOG_LEVEL=CRITICAL 的人以为"只看最严重"，实际门槛变成 INFO（全放行）。
    /// Python 侧 _norm_level：FATAL/CRIT → CRITICAL；两侧口径自此一致。
    #[test]
    fn level_parse_critical_and_fatal_are_not_downgraded_to_info() {
        for s in [
            "CRITICAL", "critical", "Critical", "FATAL", "fatal", " CRIT ", "crit",
        ] {
            assert_eq!(
                Level::parse(s),
                Level::Error,
                "{s} 必须归 Error（Rust 侧最严重档），不许回落 INFO"
            );
        }
        // WARNING→WARN 保持（原有口径不动）
        assert_eq!(Level::parse("WARNING"), Level::Warn);
        assert_eq!(Level::parse("warning"), Level::Warn);
        // 门槛也按同一口径生效：CRITICAL 门槛 = ERROR 档（error 落盘、warn 被淘汰）
        let case = EnvCase::new("lvlcrit", &[("ADATA_LOG_LEVEL", "CRITICAL")]);
        let log = case.logger("md_tools");
        log.error("e");
        log.warn("w");
        log.finish(3);
        let ls = lines(Path::new(&log.path()));
        let msgs: Vec<String> = ls
            .iter()
            .map(|l| parse(l)["msg"].as_str().unwrap().to_string())
            .collect();
        assert!(
            msgs.iter().any(|m| m == "e"),
            "CRITICAL 门槛下 error 必须落盘：{msgs:?}"
        );
        assert!(
            !msgs.iter().any(|m| m == "w"),
            "CRITICAL 门槛下 warn 不该落盘：{msgs:?}"
        );
    }

    /// §2.5：键名 + Bearer/Authorization + ADATA_LOG_SECRETS 三条都要命中；
    /// **sha256/长十六进制不许被打码**（公告 ann_id、研报指纹的判据就是哈希本身）。
    #[test]
    fn redaction_by_key_bearer_and_literals_keeps_hashes() {
        let case = EnvCase::new(
            "redact",
            &[("ADATA_LOG_SECRETS", "s3cr3t-token,another-literal")],
        );
        let log = case.logger("md_tools");
        let sha = "b1946ac92492d2347c6235b4d2611184a1b2c3d4e5f60718293a4b5c6d7e8f90";
        log.event(
            "t",
            "Authorization: Bearer abc123 done",
            json!({
                "token": "T1",
                "Tushare_Token": "T2",
                "api_key": "K1",
                "api-key": "K2",
                "apikey": "K3",
                "MySecret": "S1",
                "password": "P1",
                "pwd": "P2",
                "Cookie": "C1",
                "private_key": "PK",
                "accessKey": "AK",
                "safe": "Bearer zzz tail",
                "authz_eq": "Authorization= qqq",
                "sha256": sha,
                "hexlike": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
                "nested": {"authorization": "Bearer deep"},
                "list": [{"secret": "L1"}],
            }),
        );
        log.info(&format!("tok=s3cr3t-token 和 another-literal sha={sha}"));
        log.finish(0);
        let ls = lines(Path::new(&log.path()));
        let d = &parse(&ls[1])["data"];
        assert_eq!(d["token"], json!("***"));
        assert_eq!(d["Tushare_Token"], json!("***"));
        assert_eq!(d["api_key"], json!("***"));
        assert_eq!(d["api-key"], json!("***"));
        assert_eq!(d["apikey"], json!("***"));
        assert_eq!(d["MySecret"], json!("***"));
        assert_eq!(d["password"], json!("***"));
        assert_eq!(d["pwd"], json!("***"));
        assert_eq!(d["Cookie"], json!("***"));
        assert_eq!(d["private_key"], json!("***"));
        assert_eq!(d["accessKey"], json!("***"));
        assert_eq!(d["nested"]["authorization"], json!("***"));
        assert_eq!(d["list"][0]["secret"], json!("***"));
        // 只抹令牌本身、保留 Bearer 与后续正文（人读要能看出"这里本来有个 Bearer 令牌"）
        assert_eq!(d["safe"], json!("Bearer *** tail"));
        assert_eq!(d["authz_eq"], json!("Authorization= ***"));
        assert_eq!(
            d["sha256"],
            json!(sha),
            "§2.5：sha256 不许做启发式打码（判据就是它）"
        );
        assert_eq!(d["hexlike"], json!("0f1e2d3c4b5a69788796a5b4c3d2e1f0"));
        assert_eq!(parse(&ls[1])["msg"], json!("Authorization: *** done"));
        let info = parse(&ls[2]);
        assert_eq!(info["msg"], json!(format!("tok=*** 和 *** sha={sha}")));
        assert!(info["msg"].as_str().unwrap().contains(sha), "哈希原样保留");
    }

    /// §2.1：run_id 形状 <YYYYMMDD>-<HHMMSSµs>-<pid>-<slug>；slug 清洗只留 [0-9A-Za-z_汉字.-]。
    #[test]
    fn run_id_format_and_slug_sanitize() {
        let case = EnvCase::new("runid", &[]);
        let log = case.logger("md tools/x:y*z中");
        log.info("x");
        let p = PathBuf::from(log.path());
        // 分段（2026-10-17）后文件名是段名（seg-<key>-NNNN.jsonl[.tmp]）⇒ run_id 从**记录**里取，
        // 文件名只断言「是段名或 run_id.jsonl」（两种形态都合规）
        let name = p.file_name().unwrap().to_string_lossy().to_string();
        assert!(
            parse_seg(&name).is_some() || name.ends_with(".jsonl"),
            "文件名既不是段名也不是 run 文件名: {name}"
        );
        let stem = parse(&lines(&p)[0])["run_id"].as_str().unwrap().to_string();
        let parts: Vec<&str> = stem.splitn(4, '-').collect();
        assert_eq!(parts.len(), 4, "run_id 形状不对: {stem}");
        assert_eq!(parts[0].len(), 8);
        assert!(parts[0].chars().all(|c| c.is_ascii_digit()));
        // 2026-11-11：时间字段 6 → **12 位（HHMMSSµs）**，与 Python 侧 make_run_id 同口径。
        assert_eq!(parts[1].len(), 12, "时间字段必须 12 位: {stem}");
        assert!(parts[1].chars().all(|c| c.is_ascii_digit()));
        assert!(parts[2].parse::<u32>().is_ok(), "第 3 段必须是 pid: {stem}");
        assert_eq!(
            parts[3], "md_tools_x_y_z中",
            "空格/斜杠/冒号/星号 → _，汉字保留"
        );
        assert_eq!(parse(&lines(&p)[0])["run_id"], json!(stem));
    }

    /// 🔴 2026-11-11（DEF-20261110-01 的 Rust 残项）：run_id 时间段必须带**微秒** ——
    /// 「同一秒、同一个 pid 值」的两个进程（pid 复用的现场）不得算出同一个 run_id。
    /// 变异判据：把 `run_stamp` 回退成秒级（丢掉 `micros`）⇒ 本条立即变红。
    #[test]
    fn run_stamp_has_microseconds_and_distinguishes_same_second() {
        let parts = (2026, 11, 11, 1, 5, 17);
        let a = run_stamp(parts, 30_000);
        let b = run_stamp(parts, 30_001);
        assert_ne!(
            a, b,
            "同一秒、同 pid 的两个进程必须得到不同 run_id 时间段（秒级戳会相同 ⇒ L2 红）"
        );
        assert_eq!(a, "20261111-010517030000");
        assert_eq!(
            a.split('-').nth(1).unwrap().len(),
            12,
            "时间字段必须 12 位（HHMMSSµs，与 Python 侧同口径）"
        );
        // 微秒溢出保护（subsec_micros 恒 < 1e6，这里只钉住取模不越界成 7 位）
        assert_eq!(
            run_stamp(parts, 1_000_000).split('-').nth(1).unwrap().len(),
            12
        );
    }

    /// 端到端（**真时钟**）：同一秒内连建多个 Logger（同进程 ⇒ 同 pid、同命令）⇒ run_id 必须两两不同。
    /// 旧实现（秒级戳）在「同一秒内 ≥2 个 logger」时必红（20 次连建必落进同一秒）。
    #[test]
    fn run_ids_are_unique_within_one_second_same_pid() {
        let case = EnvCase::new("runid_unique", &[]);
        let mut logs = Vec::new();
        for _ in 0..20 {
            logs.push(case.logger("md_tools"));
        }
        let mut by_sec: std::collections::HashMap<String, Vec<String>> = Default::default();
        for l in &logs {
            let sec = l.run_id[..15].to_string(); // 去掉 "-<pid>-<slug>"，只留 <YYYYMMDD>-<HHMMSS>
            by_sec.entry(sec).or_default().push(l.run_id.clone());
        }
        let max_group = by_sec.values().map(|v| v.len()).max().unwrap_or(0);
        assert!(
            max_group >= 2,
            "20 个 logger 必须至少有两个落在同一秒，否则本条测不到病灶"
        );
        for (sec, ids) in by_sec {
            let uniq: std::collections::HashSet<&String> = ids.iter().collect();
            assert_eq!(
                uniq.len(),
                ids.len(),
                "同一秒 {sec} 内 run_id 撞号（pid 复用 ⇒ L2 的 1,1,2,2）: {ids:?}"
            );
        }
    }

    /// §2.4：ADATA_RUN_ID 显式指定 run_id（测试/复跑对拍用）；同样过 slug 清洗。
    #[test]
    fn explicit_run_id_from_env_is_sanitized() {
        let case = EnvCase::new("runid_env", &[("ADATA_RUN_ID", "it run/1")]);
        let log = case.logger("md_tools");
        log.info("x");
        // 分段后文件名是段名 ⇒ run_id 从记录里取（清洗规则不变：空格/斜杠 → _）
        let ls = lines(Path::new(&log.path()));
        assert_eq!(parse(&ls[0])["run_id"], json!("it_run_1"));
    }

    /// §2.4：级别门槛对**所有**记录生效（含 run.start/run.finish）—— 与 Python 侧 _emit 同口径；
    /// 被淘汰的记录不消费 seq，故文件仍 seq 1..N 无洞（门禁 L2）。
    #[test]
    fn level_filter_drops_below_threshold_and_seq_has_no_holes() {
        let case = EnvCase::new("level", &[("ADATA_LOG_LEVEL", "warn")]);
        let log = case.logger("md_tools");
        log.debug("d");
        log.info("i");
        log.warn("w");
        log.error("e");
        log.finish(0);
        let ls = lines(Path::new(&log.path()));
        let msgs: Vec<String> = ls
            .iter()
            .map(|l| parse(l)["msg"].as_str().unwrap().to_string())
            .collect();
        let events: Vec<String> = ls
            .iter()
            .map(|l| parse(l)["event"].as_str().unwrap().to_string())
            .collect();
        assert!(
            !msgs.iter().any(|m| m == "d" || m == "i"),
            "WARN 门槛下 debug/info 不得落盘"
        );
        assert!(msgs.iter().any(|m| m == "w"));
        assert!(msgs.iter().any(|m| m == "e"));
        assert!(
            !events.iter().any(|e| e == "run.start" || e == "run.finish"),
            "门槛对所有记录生效（与 Python _emit 一致）: {events:?}"
        );
        let seqs: Vec<i64> = ls
            .iter()
            .map(|l| parse(l)["seq"].as_i64().unwrap())
            .collect();
        let want: Vec<i64> = (1..=seqs.len() as i64).collect();
        assert_eq!(seqs, want, "seq 必须 1..N 无洞");
    }

    /// §2.3：quiet 规则（与 Python _emit 的 quiet 默认逐字一致）—— run.* 只落盘，其余上 console。
    #[test]
    fn quiet_rule_matches_python_side() {
        for e in ["run.start", "run.finish", "run.abort"] {
            assert!(is_quiet(e), "{e} 应当只落盘（quiet）");
        }
        for e in ["msg", "step.start", "step.finish", "error", "custom.event"] {
            assert!(!is_quiet(e), "{e} 应当上 console");
        }
    }

    /// §2.4：ADATA_LOG=0/off 关文件 sink；path() 返回空串、不建任何目录/文件。
    #[test]
    fn log_off_disables_file_sink() {
        let case = EnvCase::new("off", &[("ADATA_LOG", "off")]);
        let log = case.logger("md_tools");
        log.info("x");
        log.finish(0);
        assert_eq!(log.path(), "");
        assert_eq!(
            std::fs::read_dir(&case.dir).unwrap().count(),
            0,
            "关掉文件 sink 后不该建目录"
        );
    }

    /// §2.2：chain_id 只在给了 ADATA_CHAIN_ID 时出现，且**每条**记录都带。
    #[test]
    fn chain_id_written_on_every_record_when_set() {
        let case = EnvCase::new("chain", &[("ADATA_CHAIN_ID", "daily-20261012")]);
        let log = case.logger("md_tools");
        log.info("x");
        log.finish(0);
        let ls = lines(Path::new(&log.path()));
        assert!(ls.len() >= 3);
        for l in &ls {
            assert_eq!(parse(l)["chain_id"], json!("daily-20261012"));
        }
    }

    /// §7.3 fail-open：ADATA_LOG_DIR 指向一个**已存在的文件** → 建目录必失败，
    /// 此时 create 不 panic、info 仍可用、path() 空串。
    #[test]
    fn fail_open_when_log_dir_is_a_file() {
        let case = EnvCase::new("failopen", &[]);
        let f = case.dir.join("not_a_dir");
        std::fs::write(&f, b"x").unwrap();
        unsafe { std::env::set_var("ADATA_LOG_DIR", &f) };
        let log = Logger::create("md_tools"); // 不 panic 即通过
        log.info("still alive");
        assert_eq!(log.finish(0), 0);
        assert_eq!(log.path(), "", "落盘失败 → 未启用");
        assert!(!f.is_dir());
    }

    /// §2.6：finish(rc) 写 run.finish（rc/dur_ms/各级计数）并返回 rc；重复调用幂等。
    #[test]
    fn finish_writes_rc_and_is_idempotent() {
        let case = EnvCase::new("finish", &[]);
        let log = case.logger("strategy");
        log.info("x");
        assert_eq!(log.finish(3), 3);
        assert_eq!(log.finish(1), 1, "重复 finish 仍返回传入 rc");
        let ls = lines(Path::new(&log.path()));
        let n_finish = ls.iter().filter(|l| l.contains("run.finish")).count();
        assert_eq!(n_finish, 1, "run.finish 只许写一条");
        let last = parse(&ls[ls.len() - 1]);
        assert_eq!(last["event"], json!("run.finish"));
        assert_eq!(last["rc"], json!(3));
        assert_eq!(last["msg"], json!("结束 rc=3"));
        assert!(last["dur_ms"].is_i64());
        assert!(last["data"]["counts"]["INFO"].as_i64().unwrap_or(0) >= 1);
    }

    /// §4.2：scope 进入写 step.start；Drop 写 step.finish + dur_ms；ok(false) 标失败。
    /// **ok 必须是顶层字段**（与 Python _JsonFormatter 的可选键同位置，门禁 L6 比字段集合）。
    #[test]
    fn scope_writes_step_start_and_finish_with_top_level_ok() {
        let case = EnvCase::new("scope", &[]);
        let log = case.logger("md_tools");
        {
            let mut s = log.scope("build");
            s.ok(false);
        }
        log.finish(1);
        let ls = lines(Path::new(&log.path()));
        let vs: Vec<Value> = ls.iter().map(|l| parse(l)).collect();
        let start = vs
            .iter()
            .find(|v| v["event"] == json!("step.start"))
            .expect("没有 step.start");
        assert_eq!(start["msg"], json!("build"));
        assert_eq!(start["level"], json!("INFO"));
        // 字段集合逐字对齐 Python 侧（2026-10-12 实测其 step.start = 9 个必填字段）
        assert_eq!(
            keys_of(start),
            vec![
                "event", "level", "logger", "msg", "pid", "run_id", "schema", "seq", "ts"
            ]
        );
        let step = vs
            .iter()
            .find(|v| v["event"] == json!("step.finish"))
            .expect("没有 step.finish");
        assert_eq!(step["msg"], json!("build 失败"));
        assert_eq!(step["level"], json!("ERROR"));
        assert_eq!(step["ok"], json!(false), "ok 必须在顶层");
        assert!(
            step.get("data").is_none(),
            "step.finish 不带 data（ok 已在顶层）"
        );
        assert!(step["dur_ms"].is_i64());
        // 字段集合逐字对齐 Python 侧（实测其 step.finish 正是这 11 个键 —— 门禁 L6 的比对面）
        assert_eq!(
            keys_of(step),
            vec![
                "dur_ms", "event", "level", "logger", "msg", "ok", "pid", "run_id", "schema",
                "seq", "ts"
            ]
        );
        // 成功路径：<name> 完成 / INFO / ok=true
        {
            let _s = log.scope("ok-step");
        }
        let vs: Vec<Value> = lines(Path::new(&log.path()))
            .iter()
            .map(|l| parse(l))
            .collect();
        let done = vs
            .iter()
            .find(|v| v["event"] == json!("step.finish") && v["msg"] == json!("ok-step 完成"))
            .expect("没有成功路径的 step.finish");
        assert_eq!(done["level"], json!("INFO"));
        assert_eq!(done["ok"], json!(true));
    }

    /// §2.4：单文件超上限轮转 .1/.2（最多两个后备）；后备文件同样每行可解析。
    #[test]
    fn rotation_creates_numbered_backups() {
        // 旧形态（ADATA_LOG_SEGMENT=0）才有 .1/.2 后备；分段形态滚到下一个 seq（见下一条用例）
        let case = EnvCase::new(
            "rotate",
            &[("ADATA_LOG_MAX_MB", "1"), ("ADATA_LOG_SEGMENT", "0")],
        );
        let log = case.logger("md_tools");
        let chunk = "x".repeat(4096);
        for _ in 0..700 {
            log.info(&chunk); // ≈3 MB > 2×1 MB → 必然出现 .1 与 .2
        }
        log.finish(0);
        let p = PathBuf::from(log.path());
        let b1 = with_suffix(&p, ".1");
        let b2 = with_suffix(&p, ".2");
        assert!(
            p.exists() && b1.exists() && b2.exists(),
            "缺后备文件: {p:?} {b1:?} {b2:?}"
        );
        for f in [&p, &b1, &b2] {
            for l in lines(f) {
                assert_eq!(parse(&l)["schema"], json!(SCHEMA));
            }
        }
    }

    /// 分段形态（2026-10-17）：超阈值 ⇒ **滚到下一个 seq 的 .tmp**（不是 .1 后备），且段名合契约；
    /// `path()` 报的是**当前**段（消费方要看"现在在写哪个文件"）。
    ///
    /// 本条曾在「共享段 + 区间锁」那一版被 `#[ignore]` 过（锁自锁 ⇒ ~0.25 记录/秒）；
    /// 改成**每进程一个段（单写者、零锁）**后已**摘掉 ignore**并转正（2026-10-17 老板定案 ②）。
    #[test]
    fn segment_rolls_to_next_seq() {
        // 分段写缺省开（每进程一个段 ⇒ 单写者、无锁）；本条只压阈值、验滚动与命名。
        let case = EnvCase::new("segroll", &[("ADATA_LOG_MAX_MB", "1")]);
        let log = case.logger("md_tools");
        let chunk = "y".repeat(4096);
        for _ in 0..700 {
            log.info(&chunk);
        }
        log.finish(0);
        let now = PathBuf::from(log.path());
        let name = now.file_name().unwrap().to_string_lossy().to_string();
        let (key, seq, is_tmp) = parse_seg(&name).expect("段名必须合契约");
        assert_eq!(target_key_of(&key), "misc", "无 ADATA_CHAIN_ID ⇒ misc");
        assert!(
            key.contains('~'),
            "在写段名必须带写者标识（每进程一个段）: {key}"
        );
        assert!(is_tmp, "在写形态必须是 .tmp");
        assert!(seq >= 2, "超 1MB 阈值必须滚过至少一次: {name}");
        // 段落在 **<root>/<yyyy-mm-dd>/** 下（不是 root 本身）⇒ 递归数
        let mut n = 0;
        let mut dirs = vec![case.dir.clone()];
        while let Some(d) = dirs.pop() {
            for e in std::fs::read_dir(&d).into_iter().flatten().flatten() {
                let p = e.path();
                if p.is_dir() {
                    dirs.push(p);
                } else if parse_seg(&e.file_name().to_string_lossy()).is_some() {
                    n += 1;
                }
            }
        }
        assert!(n >= 2, "应当有多个段（每个 ≈1MB）: {n}");
    }

    /// 段键：`ADATA_CHAIN_ID` 给了就用 `chain-<slug>`，否则 `misc`（与 Python `seg_key` 同口径）。
    #[test]
    fn segment_key_uses_chain_or_misc() {
        let _case = EnvCase::new("segkey", &[]);
        assert_eq!(seg_key(), "misc");
        unsafe { std::env::set_var("ADATA_CHAIN_ID", "日更 2026/10") };
        assert_eq!(seg_key(), "chain-日更_2026_10");
        unsafe { std::env::remove_var("ADATA_CHAIN_ID") };
        // 在写段名 = `seg-<目标键>~<写者标识>-NNNN.jsonl.tmp`（写者标识让「每进程一个段」不撞名）
        let n = seg_tmp_name(&writer_seg_key(), 7);
        let (k, seq, is_tmp) = parse_seg(&n).expect("在写段名必须合契约");
        assert_eq!(k.split('~').next().unwrap(), "misc");
        assert_eq!(target_key_of(&k), "misc");
        assert_eq!(seq, 7);
        assert!(is_tmp);
    }

    /// §2.5.2：与 Python 正本的**金标对拍**（2026-10-12 用 scripts\v2\日志.py::_redact_text 现场生成）。
    ///
    /// 为什么用金标而不是"我觉得该抹成什么样"：口径对齐的判据是**两侧对同一条消息给同一结果**，
    /// 正本是 Python，故期望值必须是它跑出来的 —— 其中几条"看起来该抹却没抹"的也照抄：
    /// - 无分隔符也命中："Authorization abc" → "Authorization ***"（正则里 [:=]? 是可选的）；
    /// - 值类只有 ASCII 字母数字 . _ - ⇒ "密钥 authorization 字段"、"authorization: *" **不命中**；
    /// - \b 是 Unicode 词边界 ⇒ "abearer abc"、"中bearer abc" 都不命中；
    /// - 嵌套关键字连吃："Authorization: Bearer abc123" → "Authorization: ***"；
    /// - 无长度下限："Bearer abc" → "Bearer ***"（短令牌照样抹）；只写 "Bearer" 无值则不命中。
    #[test]
    fn redact_msg_matches_python_golden_table() {
        let cases: &[(&str, &str)] = &[
            ("Bearer abcdef123456", "Bearer ***"),
            ("Authorization: Bearer abc123", "Authorization: ***"),
            ("Bearer abc", "Bearer ***"),
            ("authorization=xyz", "authorization=***"),
            ("携带 Bearer abc 的请求", "携带 Bearer *** 的请求"),
            ("Bearer", "Bearer"),
            (
                "Authorization: Bearer abc123 done",
                "Authorization: *** done",
            ),
            ("Authorization abc", "Authorization ***"),
            ("Bearer Bearer abc", "Bearer ***"),
            ("abearer abc", "abearer abc"),
            ("中bearer abc", "中bearer abc"),
            ("Bearer   abc", "Bearer   ***"),
            ("bearer:bearer x", "bearer:***"),
            ("Authorization: Bearer", "Authorization: ***"),
            (
                "sha256=b1946ac92492d2347c6235b4d2611184a1b2c3d4e5f60718293a4b5c6d7e8f90",
                "sha256=b1946ac92492d2347c6235b4d2611184a1b2c3d4e5f60718293a4b5c6d7e8f90",
            ),
            ("Bearer abc.def-ghi_123 (ok)", "Bearer *** (ok)"),
            ("X-Authorization: Bearer t", "X-Authorization: ***"),
            ("密钥 authorization 字段", "密钥 authorization 字段"),
            ("Bearer abc def", "Bearer *** def"),
            ("authorization: *", "authorization: *"),
            ("Bearer a\nBearer b", "Bearer ***\nBearer ***"),
            ("TOKEN bearer abcdefgh", "TOKEN bearer ***"),
            ("bearer\tabc", "bearer\t***"),
            ("Bearer　abc", "Bearer　***"),
        ];
        for (input, want) in cases {
            assert_eq!(
                &redact_msg(input, &[]),
                want,
                "与 Python 金标不一致，输入: {input:?}"
            );
        }
    }

    /// §2.5.4：ADATA_LOG_SECRETS 的字面量**≥8 字符才登记**（此前无门槛 —— 短串几乎必然出现在
    /// 正常正文里，会把日志整片吃成 ***）。与 Python 的 register_secret 同门槛。
    #[test]
    fn short_secret_literals_are_not_registered() {
        let case = EnvCase::new(
            "literals",
            &[("ADATA_LOG_SECRETS", "abc,abcdefgh,   ,xy,z9y8x7")],
        );
        let log = case.logger("md_tools");
        log.info("abc 与 xy 是短串不该登记；abcdefgh 与 z9y8x7 也要按门槛判");
        log.finish(0);
        let msg = parse(&lines(Path::new(&log.path()))[1])["msg"]
            .as_str()
            .unwrap()
            .to_string();
        assert!(
            msg.contains("abc 与 xy 是短串"),
            "短串被误登记（过度打码）: {msg}"
        );
        assert!(
            !msg.contains("abcdefgh"),
            "≥8 字符必须登记（被抹掉）: {msg}"
        );
        assert!(
            msg.contains("z9y8x7"),
            "恰 7 字符不登记 ⇒ 原文保留（少了就是误抹）: {msg}"
        );
        assert!(msg.contains("***"), "长串要抹成 ***: {msg}");
        // 边界逐个判（避免"顺带被别的串吃掉"造成假绿）
        assert!(!long_enough("abcdefg"), "7 字符不登记");
        assert!(long_enough("abcdefgh"), "8 字符登记");
        assert!(
            !long_enough(""),
            "空串不登记（无门槛时会把空串也 push 进去）"
        );
        assert!(
            long_enough("密钥密钥密钥密钥"),
            "按码点计：8 个汉字 = 8 字符"
        );
        assert!(!long_enough("密钥密钥密钥钥"), "7 个汉字不算 8 字符");
    }

    /// §2.6 panic 兜底（直调私有方法，走真实落盘）：error 记录（顶层 err{type,msg,tb}）
    /// + run.abort（rc 缺省）；且**不许**把已崩溃的 run 再追认成 run.finish。
    #[test]
    fn panic_fallback_writes_error_and_run_abort() {
        let case = EnvCase::new("panicfb", &[]);
        let log = case.logger("md_tools");
        log.info("干活");
        log.panic_fallback(
            "boom 崩溃文本",
            "panic at a.rs:1:1\nboom 崩溃文本\n<backtrace>",
        );
        // 兜底已把 run 收尾 ⇒ 再调 finish 不该补一条 run.finish（一次崩溃只算一次）
        assert_eq!(log.finish(0), 0);
        let vs: Vec<Value> = lines(Path::new(&log.path()))
            .iter()
            .map(|l| parse(l))
            .collect();
        let e = vs
            .iter()
            .find(|v| v["event"] == json!("error"))
            .expect("panic 没写 error 记录");
        assert_eq!(e["level"], json!("ERROR"));
        assert_eq!(e["err"]["type"], json!("panic"));
        assert_eq!(e["err"]["msg"], json!("boom 崩溃文本"));
        assert!(e["err"]["tb"].as_str().unwrap().contains("<backtrace>"));
        // msg 前缀与 Python excepthook 同构（跨语言 grep 同一条）
        assert_eq!(e["msg"], json!("未捕获异常：boom 崩溃文本"));
        // error 记录的字段集合 = 必填 9 + err（与 Python 侧 error 记录同形）
        assert_eq!(
            keys_of(e),
            vec![
                "err", "event", "level", "logger", "msg", "pid", "run_id", "schema", "seq", "ts"
            ]
        );
        let a = vs
            .iter()
            .find(|v| v["event"] == json!("run.abort"))
            .expect("panic 没写 run.abort");
        assert_eq!(a["level"], json!("WARN"));
        assert_eq!(a["msg"], json!(ABORT_MSG));
        assert!(a.get("rc").is_none(), "崩溃无 rc（§2.6）");
        assert!(a["dur_ms"].is_i64());
        assert!(a["data"]["counts"].is_object());
        assert_eq!(
            vs.iter()
                .filter(|v| v["event"] == json!("run.abort"))
                .count(),
            1,
            "run.abort 只许一条"
        );
        assert!(
            !vs.iter().any(|v| v["event"] == json!("run.finish")),
            "崩溃后不该出现 run.finish"
        );
        // 再兜一次：已收尾 ⇒ run.abort 不再增（也不该把 seq 弄出洞）
        log.panic_fallback("第二次", "tb2");
        let ls = lines(Path::new(&log.path()));
        assert_eq!(
            ls.iter().filter(|l| l.contains("run.abort")).count(),
            1,
            "已收尾的 run 不该被重复写 run.abort"
        );
        let seqs: Vec<i64> = ls
            .iter()
            .map(|l| parse(l)["seq"].as_i64().unwrap())
            .collect();
        let want: Vec<i64> = (1..=seqs.len() as i64).collect();
        assert_eq!(seqs, want, "seq 必须 1..N 无洞（门禁 L2）");
    }
}
