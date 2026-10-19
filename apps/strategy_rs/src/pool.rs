//! pool —— 股票池独立区块（方案 §5.7）：池库的管理命令组。
//!
//! 存储（默认 E:/A-data/ducklake_pools；2026-09-29 由 pools.duckdb 单体库迁入 DuckLake）：
//!   pools        池元数据（kind=static/rule + provenance：source/asof/pit/描述/规则SQL）
//!   pool_members **区间制**成员（ts_code, valid_from ~ valid_to）
//!   pool_log     变更留痕（每次写操作一条）
//!   v_pool_now   视图：今日在池；pool_at(name,d) 表宏：时点查询糖
//!
//! 统一解析语义（一套机制无特例）：`d BETWEEN valid_from AND COALESCE(valid_to, d)`
//! - 静态池 = 全区间常量成员（valid_from='1900-01-01'、valid_to=NULL、pit=0；
//!   asof 只是导入来源快照日期（provenance），**无时点** —— 回测全程可用但有成分前视偏差）；
//! - 规则池 refresh / 将来带历史 import 写真实区间（pit=1，时点正确）。
//!
//! 人机双接口（硬性约定一）：缺省人读表格（中文按显示宽度对齐），--json 走 emit envelope
//! （schema=1）；退出码经 emit::classify：0 成功 / 1 业务拒绝 / 2 用法错误 / 3 内部错误。
//! 纯读子命令以 DuckLake READ_ONLY ATTACH 挂载（与硬约束 1 同精神）；写操作单事务 + pool_log 留痕。
//! DuckLake 约束上移（2026-09-29 实测：无 PK/UNIQUE/CHECK/SEQUENCE）：唯一性靠应用层
//! NOT EXISTS 守卫（原先 INSERT OR IGNORE 在无 PK 下会静默插入重复行），序号用 MAX+1。
use std::time::{SystemTime, UNIX_EPOCH};

use duckdb::{Connection, params};
use serde_json::{Value, json};

use crate::emit;

/// 池库目录（DuckLake：catalog.db + data/）。db 参数一律是"目录"，catalog = <db>/catalog.db。
pub const DEFAULT_DB: &str = "E:/A-data/ducklake_pools";
/// 业务层 = DuckLake(2026-09-28 切换):ATTACH 前须 LOAD ducklake/sqlite
const BIZ_ATTACH: &str = "ducklake:sqlite:E:/A-data/ducklake/catalog.db";
const BIZ_DATA: &str = "E:/A-data/ducklake/data";
/// 静态池全区间起点（远早于任何回测区间；asof 另存 pools 表作 provenance）
const FULL_FROM: &str = "1900-01-01";
const FULL_TO: &str = "9999-12-31";

const USAGE: &str = "\
strategy pool —— 股票池独立区块（ducklake_pools；2026-09-29 由 pools.duckdb 迁入 DuckLake）

用法（全局旗标可放任意位置）：
  strategy pool init                                    建库建表（幂等）
  strategy pool list                                    池清单
  strategy pool show <名> [--limit N]                   池详情 + 成员样本
  strategy pool import <名> <csv> [--desc D] [--asof YYYYMMDD] [--replace]
                                                       导入静态池（6位码自动补后缀；# asof 注释自动取）
  strategy pool create <名> (--sql S | --sql-file F) [--desc D]
                                                       登记规则池（单条 SELECT，首列 ts_code）
  strategy pool refresh <名> [<名>...]                  执行规则 SQL 重新物化（引用 biz. 时自动 ATTACH 业务库只读；
                                                       可一次给多个池 —— 月度池刷新的调用方式）
  strategy pool add <名> <代码...> [--from YYYYMMDD]    加票（缺省全区间起点）
  strategy pool rm  <名> <代码...> [--from YYYYMMDD] [--all]
                                                       除票（缺省今日起移除、保留历史；--all 整只抹除）
  strategy pool resolve <名> [--at YYYYMMDD | --from D [--to D]] [--count] [--limit N]
                                                       解析代码集（缺省逐行代码，可直接管道）
  strategy pool drop <名> --yes                         删池（级联删成员，须显式 --yes）
  strategy pool export <名> --out <csv>                 成员导出 CSV（原子 .tmp → 改名）
  strategy pool log <名> [--limit N]                    变更留痕
  strategy pool --help                                  本帮助
  全局：--json（机器接口 envelope schema=1）、--db <池库目录>（默认 E:\\A-data\\ducklake_pools）

区间语义：d BETWEEN valid_from AND COALESCE(valid_to, d) ——
静态池=全区间常量成员（asof 仅 provenance，无时点）；规则池 refresh 写真实区间（时点正确）。
规则 SQL 契约：单条 SELECT，首列须名 ts_code；可选 valid_from/valid_to 两列（缺省=全区间）；
引用业务库表用 biz. 前缀（自动 ATTACH minute_v2 READ_ONLY，日更写入窗口内会报 rejected）。
";

// ---------------------------------------------------------------------------
// 错误与时间工具
// ---------------------------------------------------------------------------

fn bad(msg: impl Into<String>) -> String {
    format!("bad_args: {}", msg.into())
}

fn rej(msg: impl Into<String>) -> String {
    format!("rejected: {}", msg.into())
}

/// duckdb 打开/执行错误 → 语义化分类：文件占用（日更写入窗口等）归 rejected，其余归 error
fn map_dd(e: impl std::fmt::Display, what: &str) -> String {
    let s = e.to_string();
    let low = s.to_lowercase();
    if low.contains("being used")
        || low.contains("another process")
        || low.contains("lock")
        || low.contains("conflict")
    {
        rej(format!(
            "{what}被占用（另一进程正在写入？日更写入窗口）：{s}"
        ))
    } else {
        format!("error: {what}操作失败：{s}")
    }
}

/// 民用历法（Howard Hinnant 算法）：epoch days → (y, m, d)
fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64; // [0, 146096]
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365; // [0, 399]
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = if m > 2 { m - 3 } else { m + 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

fn fmt_date(y: i64, m: u32, d: u32) -> String {
    format!("{y:04}-{m:02}-{d:02}")
}

/// 本机（UTC+8）(日期, 时刻) —— std only，不引 chrono
fn now_parts() -> (String, String) {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
        + 8 * 3600; // 东八区
    let days = secs / 86_400;
    let rem = secs - days * 86_400;
    let (y, m, d) = civil_from_days(days);
    let date = fmt_date(y, m, d);
    let time = format!("{:02}:{:02}:{:02}", rem / 3600, (rem % 3600) / 60, rem % 60);
    (date, time)
}

fn today_cn() -> String {
    now_parts().0
}

fn now_stamp() -> String {
    let (d, t) = now_parts();
    format!("{d} {t}")
}

/// 日期规范化：YYYYMMDD 或 YYYY-MM-DD → YYYY-MM-DD（带真实日历校验）
fn norm_date(s: &str, what: &str) -> Result<String, String> {
    let t = s.trim();
    let compact: String = t.chars().filter(|c| c.is_ascii_digit()).collect();
    if compact.len() != 8 {
        return Err(bad(format!("{what} 须为 YYYYMMDD 或 YYYY-MM-DD：{s:?}")));
    }
    let y: i64 = compact[0..4]
        .parse()
        .map_err(|_| bad(format!("{what} 年份非法：{s:?}")))?;
    let m: u32 = compact[4..6]
        .parse()
        .map_err(|_| bad(format!("{what} 月份非法：{s:?}")))?;
    let d: u32 = compact[6..8]
        .parse()
        .map_err(|_| bad(format!("{what} 日期非法：{s:?}")))?;
    if !(1..=12).contains(&m) {
        return Err(bad(format!("{what} 月份越界：{s:?}")));
    }
    let leap = y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
    let dim = [
        31,
        if leap { 29 } else { 28 },
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ][(m - 1) as usize];
    if d == 0 || d > dim {
        return Err(bad(format!("{what} 日期越界：{s:?}")));
    }
    Ok(fmt_date(y, m, d))
}

fn prev_day(d: &str) -> String {
    let y: i64 = d[0..4].parse().unwrap_or(1900);
    let m: i64 = d[5..7].parse().unwrap_or(1);
    let dd: i64 = d[8..10].parse().unwrap_or(1);
    let (y2, m2, d2) = civil_from_days(days_from_civil(y, m, dd) - 1);
    fmt_date(y2, m2, d2)
}

/// 池名校验：ascii 字母数字 _ -，≤64 —— 也保证 SQL 字面量插值（COPY/export）安全
fn check_name(n: &str) -> Result<(), String> {
    if n.is_empty() || n.len() > 64 {
        return Err(bad("池名须为 1~64 字符"));
    }
    if !n
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
    {
        return Err(bad(format!("池名只允许 ascii 字母数字与 _ -：{n:?}")));
    }
    Ok(())
}

/// 6 位代码 → ts_code（已有后缀则校验透传）。ETF 5/6→SH、1/0/3→SZ、4/8/92→BJ、9→SH(900)
fn to_ts_code(raw: &str) -> Result<String, String> {
    let c = raw.trim().trim_matches('"').trim();
    if c.contains('.') {
        let up = c.to_uppercase();
        let parts: Vec<&str> = up.split('.').collect();
        if parts.len() == 2
            && parts[0].len() == 6
            && parts[0].chars().all(|ch| ch.is_ascii_digit())
            && matches!(parts[1], "SH" | "SZ" | "BJ")
        {
            return Ok(up);
        }
        return Err(format!("非法代码 {raw:?}（后缀须为 SH/SZ/BJ）"));
    }
    // 1~6 位纯数字：左补零到 6 位 —— CHESHI csi800 被 Excel 剥零（"2371"=002371、"1"=000001），
    // 原串必为 6 位数字，剥零只可能发生在左端 → zfill 恢复无歧义（6xx 段首位非零、从不被剥）
    if !c.is_empty() && c.len() <= 6 && c.chars().all(|ch| ch.is_ascii_digit()) {
        let c = format!("{c:0>6}");
        let suf = match c.as_bytes()[0] {
            b'9' if c.starts_with("92") => "BJ", // 920 北交所
            b'9' => "SH",                        // 900 B 股沪
            b'5' | b'6' => "SH",                 // 5xx ETF 沪；600/601/603/605/688/689
            b'4' | b'8' => "BJ",                 // 43/83/87/88 北交所
            _ => "SZ",                           // 0/1/2/3（含 15/16/18 深 ETF、200 B 股深）
        };
        return Ok(format!("{c}.{suf}"));
    }
    Err(format!(
        "非法代码 {raw:?}（须 1~6 位数字或已带 .SH/.SZ/.BJ 后缀）"
    ))
}

// ---------------------------------------------------------------------------
// 中文显示宽度对齐（硬性约定三：不能用字符数补位）
// ---------------------------------------------------------------------------

fn disp_width(s: &str) -> usize {
    s.chars()
        .map(|c| {
            let cp = c as u32;
            let wide = matches!(cp,
                0x1100..=0x115F | 0x2E80..=0x303E | 0x3041..=0x33FF | 0x3400..=0x4DBF
                | 0x4E00..=0x9FFF | 0xA000..=0xA4CF | 0xAC00..=0xD7A3 | 0xF900..=0xFAFF
                | 0xFE10..=0xFE19 | 0xFE30..=0xFE6F | 0xFF00..=0xFF60 | 0xFFE0..=0xFFE6
                | 0x1F300..=0x1F64F | 0x20000..=0x3FFFD);
            if wide { 2 } else { 1 }
        })
        .sum()
}

fn pad_r(s: &str, w: usize) -> String {
    let d = disp_width(s);
    if d >= w {
        s.to_string()
    } else {
        format!("{s}{}", " ".repeat(w - d))
    }
}

/// 左补空格 = 数字列**右对齐**（硬约束三：数值列右对齐便于比大小）
fn pad_l(s: &str, w: usize) -> String {
    let d = disp_width(s);
    if d >= w {
        s.to_string()
    } else {
        format!("{}{s}", " ".repeat(w - d))
    }
}

/// Value → &str（非字符串统一回退 "—"，避免 Display 带出 JSON 引号）
fn sv(v: &Value) -> &str {
    v.as_str().unwrap_or("—")
}

// ---------------------------------------------------------------------------
// CSV 解析（CHESHI 29 池实测形态：BOM / `#` 注释（含 # asof:）/ 表头列名任意位置）
// ---------------------------------------------------------------------------

struct ParsedCsv {
    codes: Vec<String>,
    asof_hint: Option<String>,
}

fn parse_pool_csv(text: &str) -> Result<ParsedCsv, String> {
    let text = text.trim_start_matches('\u{feff}');
    let mut asof_hint: Option<String> = None;
    let mut col: Option<usize> = None;
    let mut codes: Vec<String> = Vec::new();
    let mut seen = std::collections::HashSet::new();

    for (i, line) in text.lines().enumerate() {
        let t = line.trim();
        if t.is_empty() {
            continue;
        }
        if let Some(rest) = t.strip_prefix('#') {
            let r = rest.trim();
            let hint = r
                .strip_prefix("asof:")
                .or_else(|| r.strip_prefix("generated_at:"))
                .map(str::trim);
            if let Some(h) = hint {
                let tok = h.split_whitespace().next().unwrap_or("");
                if !tok.is_empty() {
                    asof_hint = Some(tok.to_string());
                }
            }
            continue;
        }
        let fields: Vec<&str> = t.split(',').map(|s| s.trim().trim_matches('"')).collect();
        if col.is_none() {
            let known = fields.iter().position(|f| {
                matches!(
                    f.to_ascii_lowercase().as_str(),
                    "symbol" | "code" | "ts_code"
                )
            });
            if let Some(ix) = known {
                col = Some(ix); // 表头行：目标列 = 已知列名位置（market_all 的 symbol 在第2列）
                continue;
            }
            if to_ts_code(fields[0]).is_ok() {
                col = Some(0); // 无表头：首列即代码
            } else {
                return Err(bad(format!(
                    "CSV 第 {} 行无法识别（首字段既非表头 symbol/code/ts_code 也非代码）：{t}",
                    i + 1
                )));
            }
        }
        let ix = col.unwrap_or(0);
        let Some(raw) = fields.get(ix) else {
            continue;
        };
        if raw.is_empty() {
            continue;
        }
        let code = to_ts_code(raw).map_err(|e| bad(format!("CSV 第 {} 行：{e}", i + 1)))?;
        if seen.insert(code.clone()) {
            codes.push(code);
        }
    }
    if codes.is_empty() {
        return Err(bad("CSV 未解析出任何代码"));
    }
    Ok(ParsedCsv { codes, asof_hint })
}

// ---------------------------------------------------------------------------
// 连接与公共查询
// ---------------------------------------------------------------------------

/// db 参数 = 池库目录（DuckLake）；catalog 固定为 <db>/catalog.db
fn catalog_path(db: &str) -> String {
    format!("{}/catalog.db", db.trim_end_matches('/'))
}

fn ensure_exists(db: &str) -> Result<(), String> {
    if !std::path::Path::new(&catalog_path(db)).exists() {
        return Err(rej("池库不存在，先 strategy pool init"));
    }
    Ok(())
}

/// 挂池库 lake（LOAD ducklake/sqlite → ATTACH → USE pool）。
/// 连接用内存库：池库已是 DuckLake，"单文件写时独占"约束不再适用。
fn attach_pool(conn: &Connection, db: &str, read_only: bool) -> Result<(), String> {
    let dir = db.trim_end_matches('/');
    conn.execute("LOAD ducklake", [])
        .and_then(|_| conn.execute("LOAD sqlite", []))
        .map_err(|e| map_dd(e, "池库"))?;
    let ro = if read_only { ", READ_ONLY" } else { "" };
    conn.execute(
        &format!("ATTACH 'ducklake:sqlite:{dir}/catalog.db' AS pool (DATA_PATH '{dir}/data'{ro})"),
        [],
    )
    .map_err(|e| map_dd(e, "池库"))?;
    conn.execute("USE pool", [])
        .map_err(|e| map_dd(e, "池库"))?;
    Ok(())
}

fn open_rw(db: &str) -> Result<Connection, String> {
    ensure_exists(db)?;
    let conn = Connection::open_in_memory().map_err(|e| map_dd(e, "池库"))?;
    harden(&conn)?;
    attach_pool(&conn, db, false)?;
    Ok(conn)
}

fn open_ro(db: &str) -> Result<Connection, String> {
    ensure_exists(db)?;
    let conn = Connection::open_in_memory().map_err(|e| map_dd(e, "池库"))?;
    harden(&conn)?;
    attach_pool(&conn, db, true)?;
    Ok(conn)
}

fn log(conn: &Connection, pool: &str, action: &str, detail: &str) -> Result<(), String> {
    let at = now_stamp();
    conn.execute(
        "INSERT INTO pool_log (seq, pool, action, detail, at_time) \
         SELECT COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ? FROM pool_log",
        params![pool, action, detail, at.as_str()],
    )
    .map(|_| ())
    .map_err(|e| map_dd(e, "池库"))
}

fn pool_exists(conn: &Connection, name: &str) -> Result<bool, String> {
    let n: i64 = conn
        .query_row(
            "SELECT count(*) FROM pools WHERE name = ?",
            params![name],
            |r| r.get(0),
        )
        .map_err(|e| map_dd(e, "池库"))?;
    Ok(n > 0)
}

// ---------------------------------------------------------------------------
// 子命令实现（全部返回 envelope data；人读渲染见 human()）
// ---------------------------------------------------------------------------

const SCHEMA_SQL: &str = "\
-- DuckLake 约束上移（2026-09-29）：PK/UNIQUE/CHECK/SEQUENCE 一律不支持 →
-- name 唯一性由 do_import/do_create 的存在性预检保证；kind 仅由本文件写 'static'/'rule'
CREATE TABLE IF NOT EXISTS pools (
  name VARCHAR NOT NULL,
  kind VARCHAR NOT NULL,
  description VARCHAR NOT NULL DEFAULT '',
  source VARCHAR NOT NULL DEFAULT '',
  rule_sql VARCHAR,
  asof_date VARCHAR,
  pit BOOLEAN NOT NULL DEFAULT FALSE,
  created_at VARCHAR NOT NULL,
  updated_at VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS pool_members (
  pool VARCHAR NOT NULL,
  ts_code VARCHAR NOT NULL,
  valid_from DATE NOT NULL,
  valid_to DATE
);
CREATE TABLE IF NOT EXISTS pool_log (
  seq BIGINT NOT NULL,
  pool VARCHAR NOT NULL,
  action VARCHAR NOT NULL,
  detail VARCHAR NOT NULL DEFAULT '',
  at_time VARCHAR NOT NULL
);
-- ⚠️ 视图不用 current_date：本机 duckdb-rs 构建下 current_date 走 icu 扩展
--   联网 autoload（坏代理下无限挂死，2026-09-24 踩过）——用 CAST(now() AS DATE) 等价替代，
--   且每个连接先 harden() 关闭扩展 autoload（见 已知陷阱.md）。
CREATE VIEW IF NOT EXISTS v_pool_now AS
  SELECT pool, ts_code FROM pool_members
  WHERE CAST(now() AS DATE) BETWEEN valid_from AND COALESCE(valid_to, CAST(now() AS DATE));
CREATE MACRO IF NOT EXISTS pool_at(p, d) AS TABLE
  SELECT ts_code FROM pool_members WHERE pool = p AND d BETWEEN valid_from AND COALESCE(valid_to, d);";

/// 关闭扩展 auto-install/autoload：本机代理坏，任何触发联网的 duckdb 特性都会无限挂死
///（current_date→icu 即实例，2026-09-24）。所有连接打开后先走这里。
fn harden(conn: &Connection) -> Result<(), String> {
    conn.execute("SET autoinstall_known_extensions = false", [])
        .and_then(|_| conn.execute("SET autoload_known_extensions = false", []))
        .map(|_| ())
        .map_err(|e| map_dd(e, "池库"))
    // 注（2026-10-01 全项目 review）：**不能用 `SET TimeZone` 对齐时基** —— 该设置属于
    // icu 扩展，而本机扩展目录只有 ducklake/parquet/sqlite，且上面刚禁用了 autoinstall，
    // 设了会直接 Catalog Error（实测 rc=3）。时基补偿改在**写入处**做（见 SQL 里的
    // `local_now_sql()`），读侧不必再猜。
}

/// 数据写方钩子（2026-09-29）：写池命令成功后异步触发 `md_tools backup auto`。
/// 判定权在数据层锚点里（七个 lake 的 catalog 快照水位 + 事实层最新月 + 元数据）——
/// 写完真有变化才打快照，没变秒退；并发由 backup 自带的 `.auto.lock` 兜住。
/// 备份是兜底、不是池操作的强依赖，故一律 fire-and-forget、失败静默。
fn notify_backup() {
    if std::env::var("ADATA_NO_AUTO_BACKUP")
        .map(|v| v == "1" || v == "true")
        .unwrap_or(false)
    {
        return;
    }
    let exe = r"E:\A-data\scripts\md_tools\target\release\md_tools.exe";
    if !std::path::Path::new(exe).exists() {
        return;
    }
    let _ = std::process::Command::new(exe)
        .args(["backup", "auto"])
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn();
}

fn do_init(db: &str) -> Result<Value, String> {
    let dir = db.trim_end_matches('/');
    std::fs::create_dir_all(dir).map_err(|e| format!("error: 建池库目录失败：{e}"))?;
    let conn = Connection::open_in_memory().map_err(|e| map_dd(e, "池库"))?;
    harden(&conn)?;
    attach_pool(&conn, db, false)?;
    conn.execute_batch(SCHEMA_SQL)
        .map_err(|e| map_dd(e, "池库"))?;
    let pools: i64 = conn
        .query_row("SELECT count(*) FROM pools", [], |r| r.get(0))
        .map_err(|e| map_dd(e, "池库"))?;
    Ok(
        json!({"db": db, "tables": ["pools", "pool_members", "pool_log", "v_pool_now", "pool_at()"],
              "pools": pools}),
    )
}

fn do_list(db: &str) -> Result<Value, String> {
    let conn = open_ro(db)?;
    let mut stmt = conn
        .prepare(
            "SELECT p.name, p.kind, p.pit, p.asof_date, p.description, \
             coalesce(x.n, 0), coalesce(x.iv, 0) \
             FROM pools p \
             LEFT JOIN (SELECT pool, count(DISTINCT ts_code) n, count(*) iv \
                        FROM pool_members GROUP BY pool) x ON x.pool = p.name \
             ORDER BY p.name",
        )
        .map_err(|e| map_dd(e, "池库"))?;
    let mut rows = stmt.query([]).map_err(|e| map_dd(e, "池库"))?;
    let mut out = Vec::new();
    while let Some(r) = rows.next().map_err(|e| map_dd(e, "池库"))? {
        let kind: String = r.get(1).map_err(|e| map_dd(e, "池库"))?;
        let intervals: i64 = r.get(6).map_err(|e| map_dd(e, "池库"))?;
        // empty=true 专指"规则池一条区间都没有"（未物化/物化失败）—— 静态池空是另一回事
        let empty = kind == "rule" && intervals == 0;
        out.push(json!({
            "name": r.get::<_, String>(0).map_err(|e| map_dd(e, "池库"))?,
            "kind": kind,
            "pit": r.get::<_, bool>(2).map_err(|e| map_dd(e, "池库"))?,
            "asof": r.get::<_, Option<String>>(3).map_err(|e| map_dd(e, "池库"))?,
            "description": r.get::<_, Option<String>>(4).map_err(|e| map_dd(e, "池库"))?,
            "members": r.get::<_, i64>(5).map_err(|e| map_dd(e, "池库"))?,
            "intervals": intervals,
            "empty": empty,
        }));
    }
    Ok(json!({"pools": out}))
}

/// pools 表一行元数据：(name, kind, description, source, rule_sql, asof_date, pit, created_at, updated_at)
type PoolMeta = (
    String,
    String,
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
    bool,
    String,
    String,
);

struct ShowArgs {
    name: String,
    limit: usize,
}

fn do_show(db: &str, a: &ShowArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    let conn = open_ro(db)?;
    if !pool_exists(&conn, &a.name)? {
        return Err(rej(format!("池不存在：{}", a.name)));
    }
    let meta: PoolMeta = conn
        .query_row(
            "SELECT name, kind, description, source, rule_sql, asof_date, pit, created_at, updated_at \
             FROM pools WHERE name = ?",
            params![a.name.as_str()],
            |r| {
                Ok((
                    r.get(0)?,
                    r.get(1)?,
                    r.get(2)?,
                    r.get(3)?,
                    r.get(4)?,
                    r.get(5)?,
                    r.get(6)?,
                    r.get(7)?,
                    r.get(8)?,
                ))
            },
        )
        .map_err(|e| map_dd(e, "池库"))?;
    let (n, iv): (i64, i64) = conn
        .query_row(
            "SELECT count(DISTINCT ts_code), count(*) FROM pool_members WHERE pool = ?",
            params![a.name.as_str()],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .map_err(|e| map_dd(e, "池库"))?;
    let mut stmt = conn
        .prepare(
            "SELECT ts_code, CAST(valid_from AS VARCHAR), \
             CAST(COALESCE(valid_to, DATE '9999-12-31') AS VARCHAR) \
             FROM pool_members WHERE pool = ? ORDER BY ts_code, valid_from LIMIT ?",
        )
        .map_err(|e| map_dd(e, "池库"))?;
    let mut rows = stmt
        .query(params![a.name.as_str(), a.limit as i64])
        .map_err(|e| map_dd(e, "池库"))?;
    let mut members = Vec::new();
    while let Some(r) = rows.next().map_err(|e| map_dd(e, "池库"))? {
        let code: String = r.get(0).map_err(|e| map_dd(e, "池库"))?;
        let f: String = r.get(1).map_err(|e| map_dd(e, "池库"))?;
        let t: String = r.get(2).map_err(|e| map_dd(e, "池库"))?;
        members.push(json!({"ts_code": code, "valid_from": f, "valid_to": t}));
    }
    Ok(json!({
        "name": meta.0, "kind": meta.1, "description": meta.2, "source": meta.3,
        "rule_sql": meta.4, "asof": meta.5, "pit": meta.6,
        "created_at": meta.7, "updated_at": meta.8,
        "members": n, "intervals": iv, "sample": members, "limit": a.limit,
    }))
}

struct ImportArgs {
    name: String,
    csv: String,
    desc: String,
    asof: String,
    replace: bool,
}

fn do_import(db: &str, a: &ImportArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    let text = std::fs::read_to_string(&a.csv)
        .map_err(|e| bad(format!("读取 CSV 失败 {}：{e}", a.csv)))?;
    let parsed = parse_pool_csv(&text)?;
    let asof = if !a.asof.is_empty() {
        norm_date(&a.asof, "--asof")?
    } else if let Some(h) = &parsed.asof_hint {
        norm_date(h, "CSV # asof 注释").unwrap_or_else(|_| today_cn())
    } else {
        today_cn()
    };
    let at = now_stamp();
    let conn = open_rw(db)?;
    if pool_exists(&conn, &a.name)? && !a.replace {
        return Err(rej(format!(
            "池已存在：{}（用 --replace 覆盖，或先 strategy pool drop {} --yes）",
            a.name, a.name
        )));
    }
    conn.execute("BEGIN TRANSACTION", [])
        .map_err(|e| map_dd(e, "池库"))?;
    let step = || -> Result<(), String> {
        if a.replace {
            conn.execute(
                "DELETE FROM pool_members WHERE pool = ?",
                params![a.name.as_str()],
            )
            .map_err(|e| map_dd(e, "池库"))?;
            conn.execute("DELETE FROM pools WHERE name = ?", params![a.name.as_str()])
                .map_err(|e| map_dd(e, "池库"))?;
        }
        conn.execute(
            "INSERT INTO pools (name, kind, description, source, asof_date, pit, created_at, updated_at) \
             VALUES (?, 'static', ?, ?, ?, FALSE, ?, ?)",
            params![
                a.name.as_str(),
                a.desc.as_str(),
                a.csv.as_str(),
                asof.as_str(),
                at.as_str(),
                at.as_str()
            ],
        )
        .map_err(|e| map_dd(e, "池库"))?;
        let mut ins = conn
            .prepare(
                "INSERT INTO pool_members (pool, ts_code, valid_from, valid_to) \
                 SELECT ?, ?, CAST(? AS DATE), NULL WHERE NOT EXISTS (\
                   SELECT 1 FROM pool_members \
                   WHERE pool = ? AND ts_code = ? AND valid_from = CAST(? AS DATE))",
            )
            .map_err(|e| map_dd(e, "池库"))?;
        for c in &parsed.codes {
            ins.execute(params![
                a.name.as_str(),
                c.as_str(),
                FULL_FROM,
                a.name.as_str(),
                c.as_str(),
                FULL_FROM
            ])
            .map_err(|e| map_dd(e, "池库"))?;
        }
        log(
            &conn,
            &a.name,
            if a.replace {
                "import:replace"
            } else {
                "import"
            },
            &format!("n={} asof={} source={}", parsed.codes.len(), asof, a.csv),
        )?;
        Ok(())
    };
    if let Err(e) = step() {
        let _ = conn.execute("ROLLBACK", []);
        return Err(e);
    }
    conn.execute("COMMIT", []).map_err(|e| map_dd(e, "池库"))?;
    Ok(
        json!({"name": a.name, "n": parsed.codes.len(), "asof": asof,
              "source": a.csv, "pit": false, "replaced": a.replace}),
    )
}

/// 规则 SQL 编译/绑定校验（`create --check` 与 `refresh` 共用同一实现，防两处口径漂移）：
/// ① 规则含 `biz.` 前缀 → 先 LOAD ducklake/sqlite 并 ATTACH 业务库（只读）；
/// ② `DESCRIBE (<rule>)` 完成解析 + 绑定（未知列 / 无此函数 / 类型错在此暴露，不扫数据）。
/// 返回列名列表；列契约（首列 ts_code、1 或 3 列）由调用方校验。
fn validate_rule_sql(conn: &Connection, rule: &str) -> Result<Vec<String>, String> {
    if rule.to_lowercase().contains("biz.") {
        conn.execute("LOAD ducklake", [])
            .map_err(|e| map_dd(e, "ducklake 扩展"))?;
        conn.execute("LOAD sqlite", [])
            .map_err(|e| map_dd(e, "sqlite 扩展"))?;
        conn.execute(
            &format!(
                "ATTACH '{}' AS biz (DATA_PATH '{}', READ_ONLY)",
                BIZ_ATTACH.replace('\'', "''"),
                BIZ_DATA
            ),
            [],
        )
        .map_err(|e| map_dd(e, "业务库"))?;
    }
    // 走 DESCRIBE 取列名 —— duckdb-rs 的 stmt.column_name 只在执行后可用（未执行直接 panic，
    // input.rs 的 Store 同款做法）；DESCRIBE 同时完成绑定校验（未知列 → 此处报错）。
    let mut st = conn
        .prepare(&format!("SELECT column_name FROM (DESCRIBE ({rule}))"))
        .map_err(|e| bad(format!("规则 SQL 无法编译：{e}")))?;
    let mut rows = st
        .query([])
        .map_err(|e| bad(format!("规则 SQL 无法编译：{e}")))?;
    let mut v = Vec::new();
    while let Some(r) = rows.next().map_err(|e| map_dd(e, "池库"))? {
        v.push(r.get::<_, String>(0).map_err(|e| map_dd(e, "池库"))?);
    }
    Ok(v)
}

/// 规则 SQL 的列契约校验（1 列 ts_code / 3 列 ts_code,valid_from,valid_to）—— 同 §refresh 口径。
fn check_rule_columns(names: &[String]) -> Result<bool, String> {
    if names.first().map(String::as_str) != Some("ts_code") {
        return Err(bad(format!(
            "规则 SQL 首列须名为 ts_code（实际：{names:?}）"
        )));
    }
    let interval_cols = names.len() == 3
        && names.get(1).map(String::as_str) == Some("valid_from")
        && names.get(2).map(String::as_str) == Some("valid_to");
    if names.len() != 1 && !interval_cols {
        return Err(bad(format!(
            "规则 SQL 列契约：1 列（ts_code）或 3 列（ts_code, valid_from, valid_to），实际 {names:?}"
        )));
    }
    Ok(interval_cols)
}

struct CreateArgs {
    name: String,
    sql: String,
    desc: String,
    /// `--check`：登记前先编译/绑定校验（不过则不登记），省掉"create 成功→refresh 才报错"的往返
    check: bool,
}

fn do_create(db: &str, a: &CreateArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    let rule = a.sql.trim().trim_end_matches(';').trim().to_string();
    // 校验剥掉全行注释（规则 SQL 常以 -- 说明开头）；存储保留原文
    let code: String = rule
        .lines()
        .map(str::trim)
        .filter(|l| !l.starts_with("--"))
        .collect::<Vec<_>>()
        .join("\n");
    if !code.to_lowercase().starts_with("select") {
        return Err(bad("规则 SQL 须为单条 SELECT（首列 ts_code）"));
    }
    let at = now_stamp();
    let conn = open_rw(db)?;
    if pool_exists(&conn, &a.name)? {
        return Err(rej(format!("池已存在：{}", a.name)));
    }
    if a.check {
        // --check：登记前先编译/绑定 + 列契约校验；不过则**不登记**（不留 refresh 必炸的规则）
        let names = validate_rule_sql(&conn, &rule)?;
        check_rule_columns(&names)?;
    }
    conn.execute(
        "INSERT INTO pools (name, kind, description, source, rule_sql, pit, created_at, updated_at) \
         VALUES (?, 'rule', ?, 'rule_sql', ?, FALSE, ?, ?)",
        params![a.name.as_str(), a.desc.as_str(), rule.as_str(), at.as_str(), at.as_str()],
    )
    .map_err(|e| map_dd(e, "池库"))?;
    log(
        &conn,
        &a.name,
        "create",
        &format!("rule {} chars", rule.len()),
    )?;
    Ok(
        json!({"name": a.name, "kind": "rule", "rule_sql_chars": rule.len(),
              "checked": a.check}),
    )
}

fn do_refresh(db: &str, name: &str) -> Result<Value, String> {
    check_name(name)?;
    let t0 = std::time::Instant::now();
    let conn = open_rw(db)?;
    let (kind, rule): (String, Option<String>) = conn
        .query_row(
            "SELECT kind, rule_sql FROM pools WHERE name = ?",
            params![name],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .map_err(|_| rej(format!("池不存在：{name}")))?;
    if kind != "rule" {
        return Err(rej(format!(
            "静态池无规则可 refresh（用 add/rm 调整）：{name}"
        )));
    }
    let Some(rule) = rule else {
        return Err(rej(format!("池 {name} 未登记规则 SQL")));
    };
    let rule = rule.trim().trim_end_matches(';').trim().to_string();

    // 编译/绑定校验（含按需 ATTACH 业务库）+ 列契约校验 —— 与 create --check 共用同一实现
    let names = validate_rule_sql(&conn, &rule)?;
    let interval_cols = check_rule_columns(&names)?;

    let fetch = if interval_cols {
        format!(
            "SELECT CAST(ts_code AS VARCHAR), CAST(valid_from AS VARCHAR), \
             CAST(valid_to AS VARCHAR) FROM ({rule})"
        )
    } else {
        format!("SELECT CAST(ts_code AS VARCHAR) FROM ({rule})")
    };
    let mut rows_data: Vec<(String, Option<String>, Option<String>)> = Vec::new();
    {
        let mut stmt = conn
            .prepare(&fetch)
            .map_err(|e| bad(format!("规则 SQL 执行失败：{e}")))?;
        let mut rows = stmt
            .query([])
            .map_err(|e| bad(format!("规则 SQL 执行失败：{e}")))?;
        while let Some(r) = rows
            .next()
            .map_err(|e| bad(format!("规则 SQL 执行失败：{e}")))?
        {
            let c: String = r.get(0).map_err(|e| map_dd(e, "池库"))?;
            if interval_cols {
                let f: Option<String> = r.get(1).map_err(|e| map_dd(e, "池库"))?;
                let t: Option<String> = r.get(2).map_err(|e| map_dd(e, "池库"))?;
                rows_data.push((
                    c,
                    f.map(|v| v.chars().take(10).collect()),
                    t.map(|v| v.chars().take(10).collect()),
                ));
            } else {
                rows_data.push((c, None, None));
            }
        }
    }
    if rows_data.is_empty() {
        return Err(rej("规则 SQL 返回 0 行，拒绝空池覆盖（规则有误？）"));
    }
    if interval_cols {
        for (_, f, t) in &rows_data {
            if let Some(f) = f {
                norm_date(f, "valid_from").map_err(|e| bad(format!("规则区间非法：{e}")))?;
            }
            if let Some(t) = t {
                norm_date(t, "valid_to").map_err(|e| bad(format!("规则区间非法：{e}")))?;
            }
        }
    }

    let pit = interval_cols;
    let at = now_stamp();
    // ── 写入路径优化（2026-09-30 剖分后改）─────────────────────────────────────────
    // 旧实现：**每行**一条 `INSERT … WHERE NOT EXISTS (SELECT 1 FROM pool_members …)`
    //   —— 事务内每次都要重扫本表（含未提交行），实测 22.7ms/行、5,563 行 140~165s（O(n²)）。
    // 新实现：① Rust 侧一次 HashSet 去重（**first-wins**，与旧 NOT EXISTS 同语义）；
    //   ② 行先落**连接内 TEMP 表**；③ **一条**集合 INSERT 落 DuckLake。
    //   剖分对照（1,000 行）：逐行+NOT EXISTS 22.72s → 逐行无子查询 0.72s → 暂存表+集合 0.33s。
    let raw_n = rows_data.len();
    let mut staged: Vec<(String, String, Option<String>)> = Vec::with_capacity(raw_n);
    {
        let mut seen: std::collections::HashSet<(String, String)> =
            std::collections::HashSet::with_capacity(raw_n);
        for (c, f, t) in rows_data {
            let ff = f.unwrap_or_else(|| FULL_FROM.to_string());
            if !seen.insert((c.clone(), ff.clone())) {
                continue; // 同 (ts_code, valid_from) 只留第一条 —— 与旧 NOT EXISTS 行为一致
            }
            staged.push((c, ff, t));
        }
    }
    conn.execute("BEGIN TRANSACTION", [])
        .map_err(|e| map_dd(e, "池库"))?;
    let step = || -> Result<usize, String> {
        conn.execute("DELETE FROM pool_members WHERE pool = ?", params![name])
            .map_err(|e| map_dd(e, "池库"))?;
        conn.execute(
            "CREATE OR REPLACE TEMP TABLE _pool_stage (ts_code VARCHAR, valid_from VARCHAR, valid_to VARCHAR)",
            [],
        )
        .map_err(|e| map_dd(e, "池库"))?;
        {
            let mut ins = conn
                .prepare("INSERT INTO _pool_stage VALUES (?, ?, ?)")
                .map_err(|e| map_dd(e, "池库"))?;
            for (c, f, t) in &staged {
                ins.execute(params![c.as_str(), f.as_str(), t.as_deref()])
                    .map_err(|e| map_dd(e, "池库"))?;
            }
        }
        let n = staged.len();
        conn.execute(
            "INSERT INTO pool_members (pool, ts_code, valid_from, valid_to) \
             SELECT ?, ts_code, CAST(valid_from AS DATE), CAST(valid_to AS DATE) FROM _pool_stage
             WHERE NOT EXISTS (SELECT 1 FROM pool_members m WHERE m.pool = ? AND m.ts_code = _pool_stage.ts_code \
                               AND m.valid_from = CAST(_pool_stage.valid_from AS DATE))",
            params![name, name],
        )
        .map_err(|e| map_dd(e, "池库"))?;
        conn.execute("DROP TABLE _pool_stage", [])
            .map_err(|e| map_dd(e, "池库"))?;
        conn.execute(
            "UPDATE pools SET pit = ?, updated_at = ? WHERE name = ?",
            params![pit, at.as_str(), name],
        )
        .map_err(|e| map_dd(e, "池库"))?;
        let detail = if raw_n == n {
            format!("rows={n} pit={pit}")
        } else {
            format!("rows={n} pit={pit} raw={raw_n} deduped={}", raw_n - n)
        };
        log(&conn, name, "refresh", &detail)?;
        Ok(n)
    };
    match step() {
        Err(e) => {
            let _ = conn.execute("ROLLBACK", []);
            Err(e)
        }
        Ok(n) => {
            conn.execute("COMMIT", []).map_err(|e| map_dd(e, "池库"))?;
            Ok(json!({"name": name, "n": n, "pit": pit, "rows_raw": raw_n,
                      "seconds": t0.elapsed().as_secs_f64()}))
        }
    }
}

struct AddArgs {
    name: String,
    codes: Vec<String>,
    from: String,
}

fn do_add(db: &str, a: &AddArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    if a.codes.is_empty() {
        return Err(bad("add 缺少代码"));
    }
    let from = if a.from.is_empty() {
        FULL_FROM.to_string()
    } else {
        norm_date(&a.from, "--from")?
    };
    let mut codes = Vec::with_capacity(a.codes.len());
    for c in &a.codes {
        codes.push(to_ts_code(c).map_err(bad)?);
    }
    let conn = open_rw(db)?;
    if !pool_exists(&conn, &a.name)? {
        return Err(rej(format!("池不存在：{}", a.name)));
    }
    let mut added = Vec::new();
    let mut skipped = Vec::new();
    conn.execute("BEGIN TRANSACTION", [])
        .map_err(|e| map_dd(e, "池库"))?;
    let mut step = || -> Result<(), String> {
        for c in &codes {
            let cover: i64 = conn
                .query_row(
                    "SELECT count(*) FROM pool_members WHERE pool = ? AND ts_code = ? \
                     AND valid_from <= CAST(? AS DATE) \
                     AND COALESCE(valid_to, DATE '9999-12-31') >= CAST(? AS DATE)",
                    params![a.name.as_str(), c.as_str(), from.as_str(), from.as_str()],
                    |r| r.get(0),
                )
                .map_err(|e| map_dd(e, "池库"))?;
            if cover > 0 {
                skipped.push(c.clone());
                continue;
            }
            conn.execute(
                "INSERT INTO pool_members (pool, ts_code, valid_from, valid_to) \
                 SELECT ?, ?, CAST(? AS DATE), NULL WHERE NOT EXISTS (\
                   SELECT 1 FROM pool_members \
                   WHERE pool = ? AND ts_code = ? AND valid_from = CAST(? AS DATE))",
                params![
                    a.name.as_str(),
                    c.as_str(),
                    from.as_str(),
                    a.name.as_str(),
                    c.as_str(),
                    from.as_str()
                ],
            )
            .map_err(|e| map_dd(e, "池库"))?;
            added.push(c.clone());
        }
        log(
            &conn,
            &a.name,
            "add",
            &format!(
                "added={} skipped={} from={}",
                added.len(),
                skipped.len(),
                from
            ),
        )?;
        Ok(())
    };
    if let Err(e) = step() {
        let _ = conn.execute("ROLLBACK", []);
        return Err(e);
    }
    conn.execute("COMMIT", []).map_err(|e| map_dd(e, "池库"))?;
    Ok(json!({"name": a.name, "from": from, "added": added, "skipped": skipped}))
}

struct RmArgs {
    name: String,
    codes: Vec<String>,
    from: String,
    all: bool,
}

fn do_rm(db: &str, a: &RmArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    if a.codes.is_empty() {
        return Err(bad("rm 缺少代码"));
    }
    let from = if a.from.is_empty() {
        today_cn()
    } else {
        norm_date(&a.from, "--from")?
    };
    let mut codes = Vec::with_capacity(a.codes.len());
    for c in &a.codes {
        codes.push(to_ts_code(c).map_err(bad)?);
    }
    let conn = open_rw(db)?;
    if !pool_exists(&conn, &a.name)? {
        return Err(rej(format!("池不存在：{}", a.name)));
    }
    // codes 已过 to_ts_code 校验（ascii 数字+后缀），字面量内插安全
    let in_list: String = codes
        .iter()
        .map(|c| format!("'{c}'"))
        .collect::<Vec<_>>()
        .join(",");
    conn.execute("BEGIN TRANSACTION", [])
        .map_err(|e| map_dd(e, "池库"))?;
    let step = || -> Result<(usize, usize), String> {
        if a.all {
            let n = conn
                .execute(
                    &format!("DELETE FROM pool_members WHERE pool = ? AND ts_code IN ({in_list})"),
                    params![a.name.as_str()],
                )
                .map_err(|e| map_dd(e, "池库"))?;
            log(
                &conn,
                &a.name,
                "rm:all",
                &format!("deleted={n} codes={}", codes.len()),
            )?;
            return Ok((n, 0));
        }
        // 自 from 起移除：覆盖 from 之后的整段删除，跨 from 的区间关到前一日（历史保留）
        let del = conn
            .execute(
                &format!(
                    "DELETE FROM pool_members WHERE pool = ? AND ts_code IN ({in_list}) \
                     AND valid_from >= CAST(? AS DATE)"
                ),
                params![a.name.as_str(), from.as_str()],
            )
            .map_err(|e| map_dd(e, "池库"))?;
        let prev = prev_day(&from);
        let close = conn
            .execute(
                &format!(
                    "UPDATE pool_members SET valid_to = CAST(? AS DATE) \
                     WHERE pool = ? AND ts_code IN ({in_list}) AND valid_from < CAST(? AS DATE) \
                     AND (valid_to IS NULL OR valid_to >= CAST(? AS DATE))"
                ),
                params![prev.as_str(), a.name.as_str(), from.as_str(), from.as_str()],
            )
            .map_err(|e| map_dd(e, "池库"))?;
        log(
            &conn,
            &a.name,
            "rm",
            &format!(
                "deleted={del} closed={close} from={from} codes={}",
                codes.len()
            ),
        )?;
        Ok((del, close))
    };
    match step() {
        Err(e) => {
            let _ = conn.execute("ROLLBACK", []);
            Err(e)
        }
        Ok((del, close)) => {
            conn.execute("COMMIT", []).map_err(|e| map_dd(e, "池库"))?;
            Ok(json!({"name": a.name, "from": from, "all": a.all,
                      "deleted": del, "closed": close}))
        }
    }
}

struct ResolveArgs {
    name: String,
    at: String,
    from: String,
    to: String,
    count_only: bool,
    /// `--strict`：规则池 0 区间（未物化）视为错误（rejected），默认只给 warning
    strict: bool,
    limit: usize,
}

fn do_resolve(db: &str, a: &ResolveArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    let conn = open_ro(db)?;
    if !pool_exists(&conn, &a.name)? {
        return Err(rej(format!("池不存在：{}", a.name)));
    }
    // 静默空池防护（2026-09-30 实测登记）：规则池"一条区间都没有"= 未物化 / 物化失败 ——
    // 此时 resolve 返回 0 行**不代表当日无成分**（消费方会静默跑 0 笔）。默认给 warning，--strict 直接拒。
    let (empty_rule, total_iv) = {
        let (kind, iv): (String, i64) = conn
            .query_row(
                "SELECT p.kind, (SELECT count(*) FROM pool_members m WHERE m.pool = p.name) \
                 FROM pools p WHERE p.name = ?",
                params![a.name.as_str()],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .map_err(|e| map_dd(e, "池库"))?;
        (kind == "rule" && iv == 0, iv)
    };
    if empty_rule && a.strict {
        return Err(rej(format!(
            "规则池 {0} 尚未物化（intervals=0）：先 strategy pool refresh {0}；\
             resolve 的 0 行不代表当日无成分（--strict 视为错误，避免静默空池）",
            a.name
        )));
    }
    // 三种模式统一为 (mode, 主绑定值, 次绑定值)：SQL 占位符顺序 = pool, b1, b2
    let (mode, key, sql, b1, b2): (String, String, String, String, String) =
        if !a.from.is_empty() || !a.to.is_empty() {
            let f = if a.from.is_empty() {
                FULL_FROM.to_string()
            } else {
                norm_date(&a.from, "--from")?
            };
            let t = if a.to.is_empty() {
                today_cn()
            } else {
                norm_date(&a.to, "--to")?
            };
            (
                "range".into(),
                String::new(),
                format!(
                    "SELECT DISTINCT ts_code FROM pool_members WHERE pool = ? \
                     AND valid_from <= CAST(? AS DATE) \
                     AND COALESCE(valid_to, DATE '{FULL_TO}') >= CAST(? AS DATE) ORDER BY ts_code"
                ),
                t.clone(),
                f,
            )
        } else {
            let d = if a.at.is_empty() {
                today_cn()
            } else {
                norm_date(&a.at, "--at")?
            };
            (
                "at".into(),
                d.clone(),
                "SELECT DISTINCT ts_code FROM pool_members WHERE pool = ? \
             AND CAST(? AS DATE) BETWEEN valid_from AND COALESCE(valid_to, CAST(? AS DATE)) \
             ORDER BY ts_code"
                    .to_string(),
                d.clone(),
                d,
            )
        };
    let _ = key;
    let mut stmt = conn.prepare(&sql).map_err(|e| map_dd(e, "池库"))?;
    let mut rows = stmt
        .query(params![a.name.as_str(), b1.as_str(), b2.as_str()])
        .map_err(|e| map_dd(e, "池库"))?;
    let mut codes = Vec::new();
    while let Some(r) = rows.next().map_err(|e| map_dd(e, "池库"))? {
        codes.push(r.get::<_, String>(0).map_err(|e| map_dd(e, "池库"))?);
    }
    let n = codes.len();
    if a.limit > 0 && codes.len() > a.limit {
        codes.truncate(a.limit);
    }
    // --strict 语义扩展（2026-10-01 全项目 review 修复）：原实现只对"规则池未物化
    // （intervals=0）"判 rejected，对"区间不覆盖请求时点 → 0 行"仍 rc=0 ——
    // pool-cli 技能承诺的"--strict = 0 行即失败（兜住静默空池）"不成立。实测
    // `pool resolve b2_lowvol_800 --at 20261102 --count --strict` 输出 0 且 rc=0：
    // 该池末段止 2026-10-31，月度不 refresh 就静默归零，而自检命令恰好放行。
    // 现把"请求时点/区间 0 行"一并纳入 --strict（非 strict 仍 rc=0 + warning 字段）。
    if a.strict && n == 0 && !empty_rule {
        return Err(rej(format!(
            "池 {0} 在请求的时点/区间解析为 **0 行**（池共 {1} 条区间）：\n\
             · 若是规则池，多半是**物化区间未覆盖该时点**（如月度池未 refresh）→ 先 \
             strategy pool refresh {0}；\n\
             · 若确实该时点无成分，去掉 --strict 即按 0 行正常返回（带 warning）。",
            a.name, total_iv
        )));
    }
    let mut data = json!({"name": a.name, "mode": mode.clone(), "n": n});
    if let Some(o) = data.as_object_mut() {
        if mode == "at" {
            o.insert("at".into(), json!(b1));
        } else {
            o.insert("from".into(), json!(b2));
            o.insert("to".into(), json!(b1));
        }
        if empty_rule {
            o.insert(
                "warning".into(),
                json!(format!(
                    "规则池 {} 尚未物化（intervals=0）：先 strategy pool refresh {}；                     此时 0 行不代表当日无成分",
                    a.name, a.name
                )),
            );
            o.insert("empty".into(), json!(true));
        }
        if a.count_only {
            o.insert("count_only".into(), json!(true));
        } else {
            o.insert("codes".into(), json!(codes));
            if a.limit > 0 {
                o.insert("limit".into(), json!(a.limit));
            }
        }
    }
    Ok(data)
}

struct DropArgs {
    name: String,
    yes: bool,
}

fn do_drop(db: &str, a: &DropArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    if !a.yes {
        return Err(bad(format!(
            "drop 为危险操作（级联删成员），请显式加 --yes：strategy pool drop {} --yes",
            a.name
        )));
    }
    let conn = open_rw(db)?;
    if !pool_exists(&conn, &a.name)? {
        return Err(rej(format!("池不存在：{}", a.name)));
    }
    conn.execute("BEGIN TRANSACTION", [])
        .map_err(|e| map_dd(e, "池库"))?;
    let step = || -> Result<i64, String> {
        let n: i64 = conn
            .query_row(
                "SELECT count(*) FROM pool_members WHERE pool = ?",
                params![a.name.as_str()],
                |r| r.get(0),
            )
            .map_err(|e| map_dd(e, "池库"))?;
        conn.execute(
            "DELETE FROM pool_members WHERE pool = ?",
            params![a.name.as_str()],
        )
        .map_err(|e| map_dd(e, "池库"))?;
        conn.execute("DELETE FROM pools WHERE name = ?", params![a.name.as_str()])
            .map_err(|e| map_dd(e, "池库"))?;
        log(&conn, &a.name, "drop", &format!("intervals={n}"))?;
        Ok(n)
    };
    match step() {
        Err(e) => {
            let _ = conn.execute("ROLLBACK", []);
            Err(e)
        }
        Ok(n) => {
            conn.execute("COMMIT", []).map_err(|e| map_dd(e, "池库"))?;
            Ok(json!({"name": a.name, "deleted_intervals": n}))
        }
    }
}

struct ExportArgs {
    name: String,
    out: String,
}

fn do_export(db: &str, a: &ExportArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    if a.out.is_empty() {
        return Err(bad("export 缺少 --out <csv>"));
    }
    let conn = open_rw(db)?; // COPY TO 只写文件不改库内容，但需可写句柄
    if !pool_exists(&conn, &a.name)? {
        return Err(rej(format!("池不存在：{}", a.name)));
    }
    let n: i64 = conn
        .query_row(
            "SELECT count(*) FROM pool_members WHERE pool = ?",
            params![a.name.as_str()],
            |r| r.get(0),
        )
        .map_err(|e| map_dd(e, "池库"))?;
    let tmp = format!("{}.tmp", a.out);
    let sql = format!(
        "COPY (SELECT ts_code, CAST(valid_from AS VARCHAR) AS valid_from, \
         CAST(COALESCE(valid_to, DATE '{FULL_TO}') AS VARCHAR) AS valid_to \
         FROM pool_members WHERE pool = '{}' ORDER BY ts_code, valid_from) \
         TO '{}' (FORMAT CSV, HEADER)",
        a.name.replace('\'', "''"),
        tmp.replace('\'', "''")
    );
    conn.execute(&sql, []).map_err(|e| map_dd(e, "导出"))?;
    std::fs::rename(&tmp, &a.out)
        .map_err(|e| format!("error: 导出改名失败 {tmp} → {}：{e}", a.out))?;
    Ok(json!({"name": a.name, "out": a.out, "n": n}))
}

struct LogArgs {
    name: String,
    limit: usize,
}

fn do_log(db: &str, a: &LogArgs) -> Result<Value, String> {
    check_name(&a.name)?;
    let conn = open_ro(db)?;
    let mut stmt = conn
        .prepare(
            "SELECT seq, action, detail, at_time FROM pool_log WHERE pool = ? \
             ORDER BY seq DESC LIMIT ?",
        )
        .map_err(|e| map_dd(e, "池库"))?;
    let mut rows = stmt
        .query(params![a.name.as_str(), a.limit as i64])
        .map_err(|e| map_dd(e, "池库"))?;
    let mut entries = Vec::new();
    while let Some(r) = rows.next().map_err(|e| map_dd(e, "池库"))? {
        entries.push(json!({
            "seq": r.get::<_, i64>(0).map_err(|e| map_dd(e, "池库"))?,
            "action": r.get::<_, String>(1).map_err(|e| map_dd(e, "池库"))?,
            "detail": r.get::<_, String>(2).map_err(|e| map_dd(e, "池库"))?,
            "at": r.get::<_, String>(3).map_err(|e| map_dd(e, "池库"))?,
        }));
    }
    Ok(json!({"name": a.name, "limit": a.limit, "entries": entries}))
}

// ---------------------------------------------------------------------------
// 分发：参数解析（手写，项目惯例）→ run() → envelope / 人读渲染
// ---------------------------------------------------------------------------

/// 内部入口：子命令 → envelope data。测试直接调用（可传临时 --db）。
fn run(db: &str, sub: &str, args: &[String]) -> Result<Value, String> {
    let has = |k: &str| args.iter().any(|a| a == k);
    let get = |k: &str| -> Option<String> {
        let i = args.iter().position(|a| a == k)?;
        args.get(i + 1).cloned()
    };
    // 位置参数 = 跳过旗标（bool_flags 就地消耗 1 格，其余旗标消耗 2 格）
    let pos_exact = |bool_flags: &[&str]| -> Vec<String> {
        let mut v = Vec::new();
        let mut i = 0;
        while i < args.len() {
            let a = args[i].as_str();
            if a.starts_with('-') {
                i += if bool_flags.contains(&a) { 1 } else { 2 };
                continue;
            }
            v.push(a.to_string());
            i += 1;
        }
        v
    };
    let limit_of = |default: usize| -> Result<usize, String> {
        match get("--limit") {
            None => Ok(default),
            Some(v) => v.parse::<usize>().map_err(|_| bad("--limit 须为非负整数")),
        }
    };
    let one = |p: Vec<String>, sub: &str| -> Result<String, String> {
        if p.len() > 1 {
            return Err(bad(format!("{sub} 多余参数：{}", p[1..].join(" "))));
        }
        p.into_iter()
            .next()
            .ok_or_else(|| bad(format!("{sub} 缺少池名")))
    };

    // 未知旗标 fail fast（2026-09-30 CLI 审计 P1-1）：此前 pos_exact 会静默跳过任何
    // "-" 开头的 token —— 打错旗标 = 静默换语义（如 --from 打错 → 按缺省全区间执行）。
    // 契约见 .agents\docs\CLI接口规范.md §5「未知参数 fail fast（不静默忽略）」。
    let allowed: &[&str] = match sub {
        "init" | "list" | "refresh" => &[],
        "show" | "log" => &["--limit"],
        "import" => &["--desc", "--asof", "--replace"],
        "create" => &["--sql", "--sql-file", "--desc", "--check"],
        "add" => &["--from"],
        "rm" => &["--from", "--all"],
        "resolve" => &["--at", "--from", "--to", "--count", "--limit", "--strict"],
        "drop" => &["--yes"],
        "export" => &["--out"],
        _ => &[],
    };
    for a in args {
        if a.starts_with('-') && !allowed.contains(&a.as_str()) {
            return Err(bad(format!("{sub} 未知参数 {a}（strategy pool --help）")));
        }
    }
    // 取值旗标缺值 → bad_args（2026-10-01 全项目 review 修复）：此前 `--at` 不带值会让
    // get() 静默返回 None → 调用方 unwrap_or_default() 以空串按"缺省全区间"执行
    // （如 `resolve X --at` 静默变成全区间解析）；与 CLI接口规范 §6「取值旗标缺值 → bad_args」
    // 冲突（同文件的 `--db` 反而会报错）。空串显式传值（如 --desc ""）仍允许。
    const VALUE_FLAGS: &[&str] = &[
        "--at",
        "--from",
        "--to",
        "--limit",
        "--sql",
        "--sql-file",
        "--desc",
        "--asof",
        "--out",
        "--db",
    ];
    for (i, a) in args.iter().enumerate() {
        if VALUE_FLAGS.contains(&a.as_str()) {
            match args.get(i + 1) {
                None => return Err(bad(format!("{a} 缺少取值（strategy pool --help）"))),
                Some(v) if v.starts_with("--") => {
                    return Err(bad(format!("{a} 缺少取值（下一个 token 是旗标 {v}）")));
                }
                _ => {}
            }
        }
    }

    let __r = match sub {
        "init" => do_init(db),
        "list" => do_list(db),
        "show" => {
            let name = one(pos_exact(&[]), "show")?;
            do_show(
                db,
                &ShowArgs {
                    name,
                    limit: limit_of(10)?,
                },
            )
        }
        "import" => {
            let p = pos_exact(&["--replace"]);
            if p.len() < 2 {
                return Err(bad("import 需要 <池名> <csv 路径>"));
            }
            if p.len() > 2 {
                return Err(bad(format!("import 多余参数：{}", p[2..].join(" "))));
            }
            do_import(
                db,
                &ImportArgs {
                    name: p[0].clone(),
                    csv: p[1].clone(),
                    desc: get("--desc").unwrap_or_default(),
                    asof: get("--asof").unwrap_or_default(),
                    replace: has("--replace"),
                },
            )
        }
        "create" => {
            let name = one(pos_exact(&[]), "create")?;
            let sql = if let Some(s) = get("--sql") {
                s
            } else if let Some(f) = get("--sql-file") {
                let s = std::fs::read_to_string(&f)
                    .map_err(|e| bad(format!("读取 --sql-file 失败：{e}")))?;
                // ⚠️ Windows PowerShell 5.1 的 Set-Content -Encoding UTF8 会写 BOM ——
                // 不剥掉的话 "须为单条 SELECT" 校验会把合法规则判成非法（2026-09-30 实测踩到）。
                s.trim_start_matches('﻿').to_string()
            } else {
                return Err(bad("create 须给 --sql 或 --sql-file"));
            };
            do_create(
                db,
                &CreateArgs {
                    name,
                    sql,
                    desc: get("--desc").unwrap_or_default(),
                    check: has("--check"),
                },
            )
        }
        "refresh" => {
            // 🔴 2026-10-19：**允许多名**（此前只吃 1 个）。
            //    起因（实测）：`scripts\v2\日更机械.py` 的月度池刷新那一步传 **5 个**池名
            //    （`b2_lowvol_800 etf_asset etf_industry etf_industry_lc etf_liquid`），
            //    `元数据一致性.py:159-160` 传 3 个 —— 都被 `one()` 判成
            //    `bad_args: refresh 多余参数`（rc=2）。而这一步是**唯一**刷真时点月度池的入口
            //    ⇒ 池到期后静默归零（`池库体检` 只报"12 天后到期"，不报"没人刷"）。
            //    口径**不变**：仍逐个执行规则 SQL 重新物化、仍 fail-closed ——
            //    只是把"多名"这种调用方式接上（单个失败即整体 rc=1，并逐个点名，不静默）。
            let names = pos_exact(&[]);
            if names.is_empty() {
                return Err(bad("refresh 缺少池名"));
            }
            if names.len() == 1 {
                // 🔴 单名必须**逐位保持改前路径**（错误类 / 文案 / rc 全不变 —— 有单测钉着：
                //    `pool::tests::rule_pool_create_refresh` 断言 bad_args 会原样透出）。
                return do_refresh(db, &names[0]);
            }
            let mut out = Vec::new();
            let mut errs = Vec::new();
            let mut any_bad = false;
            for n in &names {
                match do_refresh(db, n) {
                    Ok(v) => out.push(v),
                    Err(e) => {
                        // **错误类要透传**：`bad_args`（调用方式错，rc=2）不许被包成 `rejected`（rc=1）
                        any_bad |= e.starts_with("bad_args");
                        errs.push(format!("{n}: {e}"));
                    }
                }
            }
            if !errs.is_empty() {
                let msg = format!(
                    "refresh 有 {} / {} 个池失败：{}",
                    errs.len(),
                    names.len(),
                    errs.join("；")
                );
                return Err(if any_bad { bad(msg) } else { rej(msg) });
            }
            Ok(json!(out))
        }
        "add" => {
            let p = pos_exact(&[]);
            let name = p.first().cloned().ok_or_else(|| bad("add 缺少池名"))?;
            do_add(
                db,
                &AddArgs {
                    name,
                    codes: p[1..].to_vec(),
                    from: get("--from").unwrap_or_default(),
                },
            )
        }
        "rm" => {
            let p = pos_exact(&["--all"]);
            let name = p.first().cloned().ok_or_else(|| bad("rm 缺少池名"))?;
            do_rm(
                db,
                &RmArgs {
                    name,
                    codes: p[1..].to_vec(),
                    from: get("--from").unwrap_or_default(),
                    all: has("--all"),
                },
            )
        }
        "resolve" => {
            // 2026-10-01（全项目 review 修复）：`--strict` 是 **bool 旗标**，此前漏在
            // bool_flags 里 → pos_exact 按"取值旗标"消耗 2 格，把池名一起吃掉，
            // `resolve --strict <名>` 恒报「缺少池名」（同 `--count` 已是 bool 旗标）。
            let name = one(pos_exact(&["--count", "--strict"]), "resolve")?;
            do_resolve(
                db,
                &ResolveArgs {
                    name,
                    at: get("--at").unwrap_or_default(),
                    from: get("--from").unwrap_or_default(),
                    to: get("--to").unwrap_or_default(),
                    count_only: has("--count"),
                    strict: has("--strict"),
                    limit: limit_of(0)?,
                },
            )
        }
        "drop" => {
            let name = one(pos_exact(&["--yes"]), "drop")?;
            do_drop(
                db,
                &DropArgs {
                    name,
                    yes: has("--yes"),
                },
            )
        }
        "export" => {
            let name = one(pos_exact(&[]), "export")?;
            do_export(
                db,
                &ExportArgs {
                    name,
                    out: get("--out").unwrap_or_default(),
                },
            )
        }
        "log" => {
            let name = one(pos_exact(&[]), "log")?;
            do_log(
                db,
                &LogArgs {
                    name,
                    limit: limit_of(20)?,
                },
            )
        }
        other => Err(bad(format!(
            "未知 pool 子命令 {other}（strategy pool --help）"
        ))),
    };
    // 数据写方钩子：只有写命令成功才触发（list/show/resolve/export/log 是只读，不触发）
    if __r.is_ok()
        && matches!(
            sub,
            "init" | "import" | "create" | "refresh" | "add" | "rm" | "drop"
        )
    {
        notify_backup();
    }
    __r
}

/// 人读渲染（与 --json 同一数据源）。resolve 特殊：缺省逐行代码，便于管道。
fn human(sub: &str, data: &Value) -> String {
    match sub {
        "init" => format!(
            "池库就绪：{}（{} 张表；现有池 {} 个）",
            sv(&data["db"]),
            data["tables"].as_array().map(|a| a.len()).unwrap_or(0),
            data["pools"]
        ),
        "list" => {
            let rows = data["pools"].as_array().cloned().unwrap_or_default();
            if rows.is_empty() {
                return "（空）尚无股票池 —— 先 strategy pool import <名> <csv>".into();
            }
            let w_n = 18usize;
            // 列间加显式空格：内容占满自身宽度时不会与相邻列粘连（2026-09-24 人眼验收踩到）
            let mut s = format!(
                "{} {} {} {} {} {}\n",
                pad_r("名称", w_n),
                pad_r("类型", 6),
                pad_r("时点", 10),
                pad_l("成员", 8),
                pad_r("asof", 12),
                "说明"
            );
            s.push_str(&"-".repeat(w_n + 41));
            s.push('\n');
            for r in &rows {
                let kind = if r["kind"] == json!("rule") {
                    "规则"
                } else {
                    "静态"
                };
                let pit = if r["pit"] == json!(true) {
                    "时点正确"
                } else {
                    "无时点"
                };
                let mut desc = sv(&r["description"]).to_string();
                if r["empty"] == json!(true) {
                    desc.push_str("  ⚠ 未物化（先 strategy pool refresh）");
                }
                s.push_str(&format!(
                    "{} {} {} {} {} {}\n",
                    pad_r(sv(&r["name"]), w_n),
                    pad_r(kind, 6),
                    pad_r(pit, 10),
                    pad_l(&r["members"].to_string(), 8),
                    pad_r(sv(&r["asof"]), 12),
                    desc
                ));
            }
            s
        }
        "show" => {
            let kind = if data["kind"] == json!("rule") {
                "规则"
            } else {
                "静态"
            };
            let pit = if data["pit"] == json!(true) {
                "时点正确"
            } else {
                "无时点（静态快照）"
            };
            let mut s = format!(
                "池 {}（{kind} / {pit}）\n  说明：{}\n  来源：{}\n  asof：{}   创建：{}   更新：{}\n  成员：{} 只（区间 {} 条）\n",
                sv(&data["name"]),
                sv(&data["description"]),
                sv(&data["source"]),
                sv(&data["asof"]),
                sv(&data["created_at"]),
                sv(&data["updated_at"]),
                data["members"],
                data["intervals"],
            );
            if let Some(rule) = data["rule_sql"].as_str() {
                s.push_str("  规则 SQL：\n");
                for l in rule.lines() {
                    s.push_str(&format!("    {l}\n"));
                }
            }
            let sample = data["sample"].as_array().cloned().unwrap_or_default();
            if !sample.is_empty() {
                s.push_str(&format!("  成员样本（前 {}）：\n", data["limit"]));
                for m in &sample {
                    let to = sv(&m["valid_to"]);
                    let end = if to == "9999-12-31" { "至今" } else { to };
                    s.push_str(&format!(
                        "    {}  {} ~ {}\n",
                        pad_r(sv(&m["ts_code"]), 12),
                        sv(&m["valid_from"]),
                        end
                    ));
                }
            }
            s
        }
        "import" => format!(
            "导入完成：{}  {} 只（asof {}{}）",
            sv(&data["name"]),
            data["n"],
            sv(&data["asof"]),
            if data["replaced"] == json!(true) {
                "，覆盖旧池"
            } else {
                ""
            }
        ),
        "create" => format!(
            "规则池已登记：{}（{} 字符规则；执行 strategy pool refresh {} 物化）",
            sv(&data["name"]),
            data["rule_sql_chars"],
            sv(&data["name"])
        ),
        "refresh" => format!(
            "刷新完成：{}  {} 行（pit={}，{:.2}s）",
            sv(&data["name"]),
            data["n"],
            data["pit"],
            data["seconds"].as_f64().unwrap_or(0.0)
        ),
        "add" => format!(
            "加票完成：{}  新增 {}，跳过 {}（from {}）",
            sv(&data["name"]),
            data["added"].as_array().map(|a| a.len()).unwrap_or(0),
            data["skipped"].as_array().map(|a| a.len()).unwrap_or(0),
            sv(&data["from"])
        ),
        "rm" => format!(
            "除票完成：{}  整段删除 {}，区间关闭 {}（from {}{}）",
            sv(&data["name"]),
            data["deleted"],
            data["closed"],
            sv(&data["from"]),
            if data["all"] == json!(true) {
                "，--all"
            } else {
                ""
            }
        ),
        "resolve" => {
            if data["count_only"] == json!(true) {
                data["n"].to_string()
            } else if let Some(codes) = data["codes"].as_array() {
                let mut s = String::new();
                for c in codes {
                    s.push_str(c.as_str().unwrap_or(""));
                    s.push('\n');
                }
                s
            } else {
                data["n"].to_string()
            }
        }
        "drop" => format!(
            "已删池：{}（级联删除区间 {} 条；留痕见 pool_log）",
            sv(&data["name"]),
            data["deleted_intervals"]
        ),
        "export" => format!(
            "导出完成：{} → {}（{} 条区间）",
            sv(&data["name"]),
            sv(&data["out"]),
            data["n"]
        ),
        "log" => {
            let rows = data["entries"].as_array().cloned().unwrap_or_default();
            if rows.is_empty() {
                return format!("池 {} 无变更留痕", sv(&data["name"]));
            }
            let mut s = format!(
                "池 {} 变更留痕（最新 {} 条）：\n",
                sv(&data["name"]),
                rows.len()
            );
            for r in &rows {
                s.push_str(&format!(
                    "  #{:<6} {:<14} {}   {}\n",
                    r["seq"].as_i64().unwrap_or(0),
                    sv(&r["action"]),
                    sv(&r["at"]),
                    sv(&r["detail"])
                ));
            }
            s
        }
        _ => format!("{data}\n"),
    }
}

/// CLI 入口：解析全局旗标（--json / --db）→ run → envelope 或人读。
pub fn cmd_pool(args: &[String]) -> std::process::ExitCode {
    let command = "pool";
    let mut json_mode = false;
    let mut db = DEFAULT_DB.to_string();
    let mut rest: Vec<String> = Vec::new();
    let mut i = 0usize;
    let mut parse_err: Option<String> = None;
    while i < args.len() {
        match args[i].as_str() {
            "--json" => json_mode = true,
            "--db" => {
                i += 1;
                match args.get(i) {
                    Some(v) => db = v.clone(),
                    None => {
                        parse_err = Some("bad_args: --db 缺少值".into());
                        break;
                    }
                }
            }
            other => rest.push(other.to_string()),
        }
        i += 1;
    }
    if let Some(e) = parse_err {
        let (code, ec) = emit::classify(&e);
        let msg = e.split_once(':').map(|(_, m)| m.trim()).unwrap_or(&e);
        eprintln!("{}", emit::fail(command, code, msg));
        return std::process::ExitCode::from(ec);
    }
    if rest.is_empty() || ["-h", "--help", "help"].contains(&rest[0].as_str()) {
        println!("{USAGE}");
        return if rest.is_empty() {
            std::process::ExitCode::from(2)
        } else {
            std::process::ExitCode::SUCCESS
        };
    }
    // 子命令级帮助（2026-09-30 CLI 审计 P1-1）：`strategy pool list --help` 此前会
    // 静默忽略 --help 并真的去列池（未知旗标被 pos_exact 跳过）—— 现统一打用法退出 0。
    if rest[1..].iter().any(|a| a == "-h" || a == "--help") {
        println!("{USAGE}");
        return std::process::ExitCode::SUCCESS;
    }
    let sub = rest[0].clone();
    let full = format!("pool {sub}");
    match run(&db, &sub, &rest[1..]) {
        Ok(data) => {
            if json_mode {
                println!("{}", emit::ok(&full, &data));
            } else {
                // 池警告（如"规则池未物化"）走 stderr：stdout 保持可管道（resolve 逐行代码 / --count 数字）
                if let Some(w) = data.get("warning").and_then(|v| v.as_str()) {
                    eprintln!("⚠ {w}");
                }
                let out = human(&sub, &data);
                print!("{out}");
                if !out.ends_with('\n') {
                    println!();
                }
            }
            std::process::ExitCode::SUCCESS
        }
        Err(e) => {
            let (code, ec) = emit::classify(&e);
            let msg = e.split_once(':').map(|(_, m)| m.trim()).unwrap_or(&e);
            if json_mode {
                println!("{}", emit::fail(&full, code, msg));
            } else {
                eprintln!("[{code}] {msg}");
            }
            std::process::ExitCode::from(ec)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    static SEQ: AtomicU32 = AtomicU32::new(0);

    /// 每测试独立临时目录（并发安全：见 engine.rs 同款注释）
    fn tdir() -> std::path::PathBuf {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let d = std::env::temp_dir().join(format!("strategy_pool_t{}_{}", std::process::id(), n));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    fn db_in(dir: &std::path::Path) -> String {
        dir.join("pools.duckdb")
            .to_str()
            .unwrap()
            .replace('\\', "/")
    }

    fn args(v: &[&str]) -> Vec<String> {
        v.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn view_and_macro_smoke() {
        // 回归网：视图/表宏必须在无 icu（autoload 已关）下可建可查 —— current_date 挂死事故的哨兵
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();
        let conn = open_ro(&db).unwrap();
        let n: i64 = conn
            .query_row("SELECT count(*) FROM v_pool_now", [], |r| r.get(0))
            .unwrap();
        assert_eq!(n, 0);
        let n2: i64 = conn
            .query_row(
                "SELECT count(*) FROM pool_at('none', CAST(now() AS DATE))",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(n2, 0);
        // 关掉 autoload 后 icu 类函数应立即报错而不是挂死
        let e = conn.query_row("SELECT current_date", [], |r| r.get::<_, String>(0));
        assert!(e.is_err(), "current_date 应立即报 Catalog Error（哨兵）");
    }

    #[test]
    fn ts_code_conversions() {
        assert_eq!(to_ts_code("601288").unwrap(), "601288.SH");
        assert_eq!(to_ts_code("000001").unwrap(), "000001.SZ");
        assert_eq!(to_ts_code("300750").unwrap(), "300750.SZ");
        assert_eq!(to_ts_code("510300").unwrap(), "510300.SH"); // ETF 沪
        assert_eq!(to_ts_code("159792").unwrap(), "159792.SZ"); // ETF 深
        assert_eq!(to_ts_code("920099").unwrap(), "920099.BJ"); // 北交所 92 段
        assert_eq!(to_ts_code("832000").unwrap(), "832000.BJ");
        assert_eq!(to_ts_code("900901").unwrap(), "900901.SH"); // B 股沪
        assert_eq!(to_ts_code("600000.SH").unwrap(), "600000.SH");
        assert_eq!(to_ts_code("600000.sz").unwrap(), "600000.SZ");
        assert_eq!(to_ts_code("60000").unwrap(), "060000.SZ"); // 5 位也按剥零恢复
        assert!(to_ts_code("600000.XX").is_err());
        assert!(to_ts_code("abc").is_err());
        // Excel 剥零恢复（CHESHI csi800 实测）
        assert_eq!(to_ts_code("2371").unwrap(), "002371.SZ");
        assert_eq!(to_ts_code("333").unwrap(), "000333.SZ");
        assert_eq!(to_ts_code("1").unwrap(), "000001.SZ");
        assert_eq!(to_ts_code("688").unwrap(), "000688.SZ"); // 补零后 0 段 → SZ（非科创）
        assert!(to_ts_code("1234567").is_err());
    }

    #[test]
    fn csv_parse_forms() {
        let text = "\u{feff}# asof: 2026-09-04\n# source: unit\nrank_idx,symbol,name\n1,600000,浦发银行\n2,000001.SZ,平安银行\n3,510300,沪深300ETF\n2,000001.SZ,重复应去重\n";
        let p = parse_pool_csv(text).unwrap();
        assert_eq!(p.codes, vec!["600000.SH", "000001.SZ", "510300.SH"]);
        assert_eq!(p.asof_hint.as_deref(), Some("2026-09-04"));

        let p2 = parse_pool_csv("symbol\n601288\n601398\n").unwrap();
        assert_eq!(p2.codes, vec!["601288.SH", "601398.SH"]);
        assert!(p2.asof_hint.is_none());

        assert_eq!(parse_pool_csv("000001\n000002\n").unwrap().codes.len(), 2); // 无表头
        assert!(parse_pool_csv("hello,world\nfoo\n").is_err()); // 垃圾行
        assert!(parse_pool_csv("symbol\n").is_err()); // 空池拒绝
    }

    #[test]
    fn init_idempotent_and_list() {
        let d = tdir();
        let db = db_in(&d);
        let r1 = run(&db, "init", &[]).unwrap();
        assert_eq!(r1["tables"].as_array().unwrap().len(), 5);
        let r2 = run(&db, "init", &[]).unwrap(); // 幂等
        assert_eq!(r2["pools"], json!(0));
        let l = run(&db, "list", &[]).unwrap();
        assert_eq!(l["pools"].as_array().unwrap().len(), 0);
        assert!(human("list", &l).contains("尚无股票池"));
    }

    #[test]
    fn create_check_validates_before_register() {
        // 2026-09-30：create --check = 登记前编译/绑定 + 列契约校验，不过则不登记
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();

        // ① 引擎无此函数（绑定错）→ bad_args，且池不存在
        let e = run(
            &db,
            "create",
            &args(&["c1", "--sql", "SELECT try_nope(1) AS ts_code", "--check"]),
        )
        .unwrap_err();
        assert!(e.starts_with("bad_args:"), "{e}");
        assert!(
            run(&db, "show", &args(&["c1"]))
                .unwrap_err()
                .starts_with("rejected:")
        );

        // ② 列契约错（首列不叫 ts_code）→ bad_args，且池不存在
        let e2 = run(
            &db,
            "create",
            &args(&["c2", "--sql", "SELECT 1 AS x", "--check"]),
        )
        .unwrap_err();
        assert!(e2.starts_with("bad_args:"), "{e2}");
        assert!(
            run(&db, "show", &args(&["c2"]))
                .unwrap_err()
                .starts_with("rejected:")
        );

        // ③ 合法 1 列 / 3 列 → 登记成功且 checked=true
        let r = run(
            &db,
            "create",
            &args(&["c3", "--sql", "SELECT '000001.SZ' AS ts_code", "--check"]),
        )
        .unwrap();
        assert_eq!(r["checked"], json!(true));
        let r3 = run(
            &db,
            "create",
            &args(&[
                "c4",
                "--sql",
                "SELECT '000001.SZ' AS ts_code, DATE '2020-01-01' AS valid_from, NULL AS valid_to",
                "--check",
            ]),
        )
        .unwrap();
        assert_eq!(r3["checked"], json!(true));
    }

    #[test]
    fn create_sql_file_tolerates_utf8_bom() {
        // 2026-09-30：PowerShell 5.1 的 Set-Content -Encoding UTF8 写 BOM → 曾把合法规则判成
        // "须为单条 SELECT"；--sql-file 读取必须剥 BOM
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();
        let f = d.join("rule.sql");
        std::fs::write(
            &f,
            "﻿SELECT '000001.SZ' AS ts_code
",
        )
        .unwrap();
        let r = run(
            &db,
            "create",
            &args(&["bom", "--sql-file", f.to_str().unwrap(), "--check"]),
        )
        .unwrap();
        assert_eq!(r["checked"], json!(true));
    }

    #[test]
    fn resolve_warns_unmaterialized_rule_pool() {
        // 2026-09-30：规则池 0 区间 = 未物化 → 默认 warning + empty（向后兼容 rc=0），--strict 拒
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();
        run(
            &db,
            "create",
            &args(&["r", "--sql", "SELECT '000001.SZ' AS ts_code"]),
        )
        .unwrap();

        let j = run(&db, "resolve", &args(&["r", "--count"])).unwrap();
        assert_eq!(j["n"], json!(0));
        assert_eq!(j["empty"], json!(true));
        assert!(j["warning"].as_str().unwrap().contains("尚未物化"));

        let e = run(&db, "resolve", &args(&["r", "--count", "--strict"])).unwrap_err();
        assert!(e.starts_with("rejected:"), "{e}");

        // 物化后：不再告警，且 list 的 empty 变 false
        run(&db, "refresh", &args(&["r"])).unwrap();
        let j2 = run(&db, "resolve", &args(&["r", "--count"])).unwrap();
        assert_eq!(j2["n"], json!(1));
        assert!(j2.get("warning").is_none());
        let l = run(&db, "list", &[]).unwrap();
        assert_eq!(l["pools"][0]["empty"], json!(false));
    }

    #[test]
    fn import_resolve_show_export() {
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();
        let csv = d.join("p.csv");
        std::fs::write(
            &csv,
            "\u{feff}symbol,name\n600000,浦发\n000001.SZ,平安\n510300,ETF\n",
        )
        .unwrap();
        let r = run(
            &db,
            "import",
            &args(&["demo", csv.to_str().unwrap(), "--desc", "测试池"]),
        )
        .unwrap();
        assert_eq!(r["n"], json!(3));
        assert_eq!(r["pit"], json!(false));
        assert_eq!(r["asof"], json!(today_cn())); // 无注释 → 今日

        // 静态池全区间：任意历史时点可解析（B2 语义）
        let rs = run(&db, "resolve", &args(&["demo", "--at", "20150105"])).unwrap();
        assert_eq!(rs["n"], json!(3));
        let rs2 = run(
            &db,
            "resolve",
            &args(&["demo", "--from", "20090105", "--to", "20260923"]),
        )
        .unwrap();
        assert_eq!(rs2["n"], json!(3));
        assert_eq!(rs2["mode"], json!("range"));
        let cnt = run(&db, "resolve", &args(&["demo", "--count"])).unwrap();
        assert_eq!(cnt["n"], json!(3));
        assert!(cnt.get("codes").is_none());

        // 重复导入被拒；--replace 成功
        let e = run(&db, "import", &args(&["demo", csv.to_str().unwrap()])).unwrap_err();
        assert!(e.starts_with("rejected:"), "{e}");
        let rr = run(
            &db,
            "import",
            &args(&[
                "demo",
                csv.to_str().unwrap(),
                "--replace",
                "--asof",
                "20260714",
            ]),
        )
        .unwrap();
        assert_eq!(rr["asof"], json!("2026-07-14"));

        let sh = run(&db, "show", &args(&["demo", "--limit", "2"])).unwrap();
        assert_eq!(sh["members"], json!(3));
        assert_eq!(sh["sample"].as_array().unwrap().len(), 2);

        // 导出（原子 .tmp → 改名）
        let out = d.join("out.csv");
        let ex = run(
            &db,
            "export",
            &args(&["demo", "--out", out.to_str().unwrap()]),
        )
        .unwrap();
        assert_eq!(ex["n"], json!(3));
        let body = std::fs::read_to_string(&out).unwrap();
        assert!(body.starts_with("ts_code,valid_from,valid_to"));
        assert!(body.contains("600000.SH"));
        assert!(!std::path::Path::new(&format!("{}.tmp", out.display())).exists());
    }

    #[test]
    fn add_rm_interval_edges() {
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();
        let csv = d.join("p.csv");
        std::fs::write(&csv, "symbol\n600000\n600001\n").unwrap();
        run(&db, "import", &args(&["demo", csv.to_str().unwrap()])).unwrap();

        // add：新票全区间；已被覆盖的跳过
        let a = run(&db, "add", &args(&["demo", "000001", "600000"])).unwrap();
        assert_eq!(a["added"].as_array().unwrap(), &vec![json!("000001.SZ")]);
        assert_eq!(a["skipped"].as_array().unwrap(), &vec![json!("600000.SH")]);
        assert_eq!(
            run(&db, "resolve", &args(&["demo", "--count"])).unwrap()["n"],
            json!(3)
        );

        // add 带 --from：2020 起才在池 → 2015 时点解析不含它
        let csv2 = d.join("p2.csv");
        std::fs::write(&csv2, "symbol\n600519\n").unwrap();
        run(&db, "import", &args(&["p2", csv2.to_str().unwrap()])).unwrap();
        run(&db, "add", &args(&["p2", "600030", "--from", "20200101"])).unwrap();
        assert_eq!(
            run(
                &db,
                "resolve",
                &args(&["p2", "--at", "20150105", "--count"])
            )
            .unwrap()["n"],
            json!(1)
        );
        assert_eq!(
            run(
                &db,
                "resolve",
                &args(&["p2", "--at", "20210105", "--count"])
            )
            .unwrap()["n"],
            json!(2)
        );

        // rm 默认（今日）：历史段保留 → 2015 解析仍含，今日只剩 2
        let r = run(&db, "rm", &args(&["demo", "600000"])).unwrap();
        assert_eq!(r["from"], json!(today_cn()));
        assert_eq!(
            run(
                &db,
                "resolve",
                &args(&["demo", "--at", "20150105", "--count"])
            )
            .unwrap()["n"],
            json!(3)
        );
        assert_eq!(
            run(&db, "resolve", &args(&["demo", "--count"])).unwrap()["n"],
            json!(2)
        );

        // rm --from 2020：区间切分 —— 600001 在 2015 仍在池、2021 出池
        run(&db, "rm", &args(&["demo", "600001", "--from", "20200101"])).unwrap();
        assert_eq!(
            run(
                &db,
                "resolve",
                &args(&["demo", "--at", "20150105", "--count"])
            )
            .unwrap()["n"],
            json!(3)
        );
        // 2021 时点：600000（关到今日-1）与 000001 仍在 → 2
        assert_eq!(
            run(
                &db,
                "resolve",
                &args(&["demo", "--at", "20210105", "--count"])
            )
            .unwrap()["n"],
            json!(2)
        );

        // rm --all：整只抹除（历史也不留）
        run(&db, "rm", &args(&["demo", "000001", "--all"])).unwrap();
        assert_eq!(
            run(
                &db,
                "resolve",
                &args(&["demo", "--at", "20150105", "--count"])
            )
            .unwrap()["n"],
            json!(2)
        );

        // 留痕
        let lg = run(&db, "log", &args(&["demo"])).unwrap();
        let acts: Vec<&str> = lg["entries"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|e| e["action"].as_str())
            .collect();
        assert!(acts.contains(&"import"));
        assert!(acts.contains(&"add"));
        assert!(acts.contains(&"rm"));
        assert!(acts.contains(&"rm:all"));
    }

    #[test]
    fn rule_pool_create_refresh() {
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();
        let csv = d.join("base.csv");
        std::fs::write(&csv, "symbol\n600000\n000001\n").unwrap();
        run(&db, "import", &args(&["base", csv.to_str().unwrap()])).unwrap();

        // 1 列规则 → 全区间、pit=false
        let r = run(
            &db,
            "create",
            &args(&[
                "r1",
                "--sql",
                "SELECT ts_code FROM pool_members WHERE pool = 'base'",
            ]),
        )
        .unwrap();
        assert_eq!(r["kind"], json!("rule"));
        let f = run(&db, "refresh", &args(&["r1"])).unwrap();
        assert_eq!(f["n"], json!(2));
        assert_eq!(f["pit"], json!(false));
        let sh = run(&db, "show", &args(&["r1"])).unwrap();
        assert_eq!(sh["pit"], json!(false));

        // 3 列规则 → 真实区间、pit=true
        run(
            &db,
            "create",
            &args(&[
                "r2",
                "--sql",
                "SELECT ts_code, DATE '2020-01-01' AS valid_from, DATE '2021-12-31' AS valid_to \
                 FROM pool_members WHERE pool = 'base'",
            ]),
        )
        .unwrap();
        let f2 = run(&db, "refresh", &args(&["r2"])).unwrap();
        assert_eq!(f2["pit"], json!(true));
        assert_eq!(
            run(
                &db,
                "resolve",
                &args(&["r2", "--at", "20150105", "--count"])
            )
            .unwrap()["n"],
            json!(0)
        );
        assert_eq!(
            run(
                &db,
                "resolve",
                &args(&["r2", "--at", "20200601", "--count"])
            )
            .unwrap()["n"],
            json!(2)
        );

        // 空结果拒绝覆盖（r3 规则匹配不存在的池）
        run(
            &db,
            "create",
            &args(&[
                "r3",
                "--sql",
                "SELECT ts_code FROM pool_members WHERE pool = 'none'",
            ]),
        )
        .unwrap();
        let err = run(&db, "refresh", &args(&["r3"])).unwrap_err();
        assert!(err.starts_with("rejected:"), "{err}");

        // 静态池 refresh 被拒；列契约错误被拒
        let csv2 = d.join("s.csv");
        std::fs::write(&csv2, "symbol\n600000\n").unwrap();
        run(&db, "import", &args(&["stat", csv2.to_str().unwrap()])).unwrap();
        let e2 = run(&db, "refresh", &args(&["stat"])).unwrap_err();
        assert!(e2.starts_with("rejected:"), "{e2}");
        run(
            &db,
            "create",
            &args(&["bad", "--sql", "SELECT ts_code, foo FROM pool_members"]),
        )
        .unwrap();
        let e3 = run(&db, "refresh", &args(&["bad"])).unwrap_err();
        assert!(e3.starts_with("bad_args:"), "{e3}");

        // create 非 SELECT / 重名被拒
        let e4 = run(&db, "create", &args(&["x", "--sql", "DELETE FROM pools"])).unwrap_err();
        assert!(e4.starts_with("bad_args:"), "{e4}");
        let e5 = run(
            &db,
            "create",
            &args(&["base", "--sql", "SELECT ts_code FROM pools"]),
        )
        .unwrap_err();
        assert!(e5.starts_with("rejected:"), "{e5}");
    }

    #[test]
    fn rule_pool_refresh_multi() {
        // 🔴 2026-10-19 新增（缺陷：**月度池刷新从来没跑起来过**）：`日更机械.py` 的 pools phase
        //    传 **5 个**池名、`元数据一致性.py` 传 3 个，而 CLI 原先只吃 1 个 ⇒
        //    `bad_args: refresh 多余参数`（rc=2）⇒ 那一步永远失败 ⇒ **池静默到期**。
        //    本用例钉三件事：① 多名能跑；② 逐个返回（数组，长度 = 名字数）；
        //    ③ 部分失败 ⇒ 整体 rejected **且点名**；④ 单名的错误类**不被包装改变**（见下面 e_single）。
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();
        let csv = d.join("base.csv");
        std::fs::write(&csv, "symbol\n600000\n000001\n").unwrap();
        run(&db, "import", &args(&["base", csv.to_str().unwrap()])).unwrap();
        for n in ["r1", "r2"] {
            run(
                &db,
                "create",
                &args(&[
                    n,
                    "--sql",
                    "SELECT ts_code FROM pool_members WHERE pool = 'base'",
                ]),
            )
            .unwrap();
        }
        let f = run(&db, "refresh", &args(&["r1", "r2"])).unwrap();
        assert!(f.is_array(), "多名应返回数组：{f}");
        assert_eq!(f.as_array().unwrap().len(), 2, "{f}");
        assert_eq!(f[0]["n"], json!(2), "{f}");
        assert_eq!(f[1]["n"], json!(2), "{f}");

        // 部分失败：点名到具体池，整体 rc=1（rejected）
        let e = run(&db, "refresh", &args(&["r1", "nosuch"])).unwrap_err();
        assert!(e.starts_with("rejected:") && e.contains("nosuch"), "{e}");
        // 单名：错误类逐位不变（`bad_args` 不许被包成 `rejected` —— 它代表"调用方式错"，rc=2）
        run(
            &db,
            "create",
            &args(&["bad", "--sql", "SELECT ts_code, foo FROM pool_members"]),
        )
        .unwrap();
        let e_single = run(&db, "refresh", &args(&["bad"])).unwrap_err();
        assert!(e_single.starts_with("bad_args:"), "{e_single}");
        let e_multi = run(&db, "refresh", &args(&["bad", "nosuch"])).unwrap_err();
        assert!(
            e_multi.starts_with("bad_args:"),
            "含 bad_args 的整体失败应保持 rc=2：{e_multi}"
        );
        // 缺名仍是 bad_args
        let e0 = run(&db, "refresh", &[]).unwrap_err();
        assert!(e0.starts_with("bad_args:"), "{e0}");
    }

    #[test]
    fn drop_requires_yes_and_cascades() {
        let d = tdir();
        let db = db_in(&d);
        run(&db, "init", &[]).unwrap();
        let csv = d.join("p.csv");
        std::fs::write(&csv, "symbol\n600000\n000001\n").unwrap();
        run(&db, "import", &args(&["demo", csv.to_str().unwrap()])).unwrap();

        let e = run(&db, "drop", &args(&["demo"])).unwrap_err();
        assert!(e.starts_with("bad_args:"), "{e}");
        assert_eq!(
            run(&db, "list", &[]).unwrap()["pools"]
                .as_array()
                .unwrap()
                .len(),
            1
        );

        let dr = run(&db, "drop", &args(&["demo", "--yes"])).unwrap();
        assert_eq!(dr["deleted_intervals"], json!(2));
        assert_eq!(
            run(&db, "list", &[]).unwrap()["pools"]
                .as_array()
                .unwrap()
                .len(),
            0
        );
        // 成员级联删除
        assert!(
            run(&db, "resolve", &args(&["demo", "--count"]))
                .unwrap_err()
                .starts_with("rejected:")
        );
        // 留痕保留（log 不依赖池存在）
        let lg = run(&db, "log", &args(&["demo"])).unwrap();
        assert!(
            lg["entries"]
                .as_array()
                .unwrap()
                .iter()
                .any(|e| e["action"] == "drop")
        );
    }

    #[test]
    fn bad_inputs_are_bad_args() {
        let d = tdir();
        let db = db_in(&d);
        let e = run(&db, "list", &[]).unwrap_err();
        assert!(e.starts_with("rejected:"), "{e}"); // 未 init
        run(&db, "init", &[]).unwrap();
        assert!(run(&db, "nope", &[]).unwrap_err().starts_with("bad_args:"));
        assert!(run(&db, "show", &[]).unwrap_err().starts_with("bad_args:"));
        assert!(
            run(&db, "show", &args(&["bad name!"]))
                .unwrap_err()
                .starts_with("bad_args:")
        );
        assert!(
            run(&db, "resolve", &args(&["ghost"]))
                .unwrap_err()
                .starts_with("rejected:")
        );
        assert!(
            run(&db, "add", &args(&["ghost", "600000"]))
                .unwrap_err()
                .starts_with("rejected:")
        );
        assert!(
            run(&db, "rm", &args(&["ghost", "600000"]))
                .unwrap_err()
                .starts_with("rejected:")
        );
        assert!(
            run(&db, "show", &args(&["ghost"]))
                .unwrap_err()
                .starts_with("rejected:")
        );
        assert!(
            run(&db, "refresh", &args(&["ghost"]))
                .unwrap_err()
                .starts_with("rejected:")
        );
        // 日期规范化
        assert!(norm_date("20261301", "--from").is_err()); // 月越界
        assert!(norm_date("20260230", "--from").is_err()); // 日越界
        assert_eq!(norm_date("20260924", "--from").unwrap(), "2026-09-24");
        assert_eq!(norm_date("2026-09-24", "--from").unwrap(), "2026-09-24");
        assert_eq!(prev_day("2026-03-01"), "2026-02-28");
        assert_eq!(prev_day("2024-03-01"), "2024-02-29");
    }

    #[test]
    fn human_render_alignment() {
        let list = json!({"pools": [
            {"name": "csi800_real", "kind": "static", "pit": false, "asof": "2026-07-14",
             "description": "沪深800（静态快照）", "members": 800, "intervals": 800},
            {"name": "all_listed", "kind": "rule", "pit": true, "asof": null,
             "description": "在市底池", "members": 5904, "intervals": 5904}
        ]});
        let h = human("list", &list);
        assert!(h.contains("csi800_real") && h.contains("无时点") && h.contains("时点正确"));
        assert!(h.contains("沪深800（静态快照）"));
        // 中文按显示宽度计：2 汉字*2 + 3 数字 = 7；补齐空格按宽度差
        assert_eq!(disp_width("沪深800"), 7);
        // 文本列右补（左对齐）；数字列左补（右对齐）
        assert_eq!(pad_r("沪深", 6), "沪深  ");
        assert_eq!(disp_width("csi800_real"), 11);
        assert_eq!(pad_l("800", 8), "     800");
        assert_eq!(pad_r("800", 8), "800     ");
    }
}
