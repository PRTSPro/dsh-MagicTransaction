//! md_tools backup —— 整仓快照备份（快照式镜像 + 硬链接去重 + 时间桶保留 + 空间守卫）
//!
//! 用户决策（2026-09-27）：G 盘 3 TB 到位后启用「整仓快照」备份，但必须有清理机制，
//! 快照不得无意义堆积。设计见 工作区/数据库审计与备份_20260927/快照备份方案_20260927.md。
//!
//! 快照布局：
//!   <dest>/<stamp>/repo/            仓库树镜像（恢复 = 回拷 repo\* 到 F:\A-data）
//!   <dest>/<stamp>/_snapshot.json   清单（统计 + 被排除大库指纹 + 预留项）
//!   <dest>/<stamp>/_COMPLETE        完成标记（缺此标记的快照不参与硬链接去重、可被 prune 清掉）
//!
//! 去重：内容未变（size + mtime 完全一致）的文件从**上一份已完成快照**硬链接而来 → 零字节成本。
//!
//! 安全边界（两层，缺一不可）：
//!   1. **链接源永远是上一份快照的文件，绝不是源文件** —— 快照之间共享 inode，源（F:）与快照（G:）
//!      是两份独立文件，故源侧任何就地改写都不会污染快照（`materialize` 的回归测试锁定此语义）。
//!   2. **就地改写型文件一律实拷**（`always_copy`）—— 对这类文件 (size, mtime) 是「未变」的弱证据
//!      （DuckDB 会在文件内部复用块、`write_text` 直写），实拷是纵深防御：
//!      - `*.duckdb` / `*.duckdb.wal`：DuckDB 主文件就地增长（DELETE+INSERT），--force 重导会在内部复用块
//!      - `*.local`：令牌等小配置，轮换是就地覆盖
//!      - `catalog.db*`（DuckLake 的 SQLite catalog，2026-09-28 起业务层=lake）：WAL 模式下 checkpoint
//!        就地回写主库文件，硬链接共享 inode 会污染旧快照；`catalog.db-wal`/`-shm` 同理
//!      - `_state/**` 的 json/log/txt/csv：`write_text`/`json.dump` 直写，非原子替换（实测 健康检查.py:163）
//!      - `.git/` 下 <1 MiB 的小文件：index/refs/reflog/config 均就地改写（大 pack 对象不可变，可硬链接）
//!
//! parquet 事实层安全：落盘走 `.tmp` + `os.replace`（新 inode），旧快照的硬链接保留旧内容；
//! lake 数据文件 `ducklake/data/*.parquet` 由 DuckLake 以「新文件 + catalog 登记」方式追加，
//! 写后不改 → 同样可安全硬链接（2026-09-28 审定）。
//!
//! 双档（大库可重建 → 不必每日全拷）：
//!   light（默认，可日跑）权威源 + 不可重建资产（含 ducklake\ 整目录——catalog 损坏即业务层表结构/文件清单全丢）
//!        + 全部代码/文档/元数据；排除两大可重建库；首份 ≈145 GB（lake 82 GB 走硬链接，此后增量 ≈2 GB/份）
//!   full  light + indicators.duckdb + backtest_kline.duckdb
//!         （minute_v2.duckdb 已随 2026-09-28 DuckLake 迁移退役删除）
//!
//! 保留（时间桶稀疏化，自动适应频率，无需用户管 class）：
//!   age < 7 天 → 全留；7~30 天 → 每天留最新 1 份；30~180 天 → 每 7 天留最新 1 份；≥180 天 → 每月留最新 1 份
//!   带 --label 的快照永不自动删；full 档额外限最近 N 份（**默认 1**，2026-09-27 用户定）；永远保留最新一份。
//! 空间守卫：预估实拷字节；G 盘余量 < 预估 + 保留水位（默认 150 GB）→ 先按桶删最老，仍不够则拒绝（rc=1）。

use crate::{emit, out, take_val};
use serde_json::{Value, json};
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

const SRC_ROOT: &str = "F:/A-data";
const DEFAULT_DEST: &str = "G:/A-data_snapshots";
const MIRROR: &str = "repo";
const MANIFEST: &str = "_snapshot.json";
const COMPLETE: &str = "_COMPLETE";
const INCOMPLETE: &str = "_INCOMPLETE";

/// 排除目录（相对库根前缀匹配）：可重建 / 工具态 / 临时
const EXCLUDE_PREFIXES: &[&str] = &[
    ".venv",                   // 自包含虚拟环境，可重建
    "_tmp",                    // 溢写与临时产物
    "scripts/md_tools/target", // Rust 构建产物 7.15 GB，可重建（build.py build --release）
    "parquet_v2_test",         // 测试事实层
];

/// light 档排除的大库（可重建；恢复配方见 .agents/docs/关键路径与数据规格.md 与备份清单）
/// 2026-09-28 起 minute_v2.duckdb 已随 DuckLake 迁移退役删除；
/// 业务层 lake（ducklake\ 82 GB）**不排除**——catalog.db 不可重建，随 light 档走
const BIG_DBS: &[&str] = &["indicators.duckdb", "backtest_kline.duckdb"];

// ---------------------------------------------------------------- Windows 系统调用
// 零依赖取「本地时间」与「磁盘余量」：std 在 stable 上既无 available_space，
// MetadataExt::number_of_links 也仍是 unstable（2026-09-27 实测 rustc 1.98.1）。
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

#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetLocalTime(t: *mut SysTime);
    fn GetDiskFreeSpaceExW(
        dir: *const u16,
        free_to_caller: *mut u64,
        total: *mut u64,
        free_total: *mut u64,
    ) -> i32;
}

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

fn stamp_now() -> String {
    let (y, mo, d, h, mi, s) = now_parts();
    format!("{y:04}{mo:02}{d:02}_{h:02}{mi:02}{s:02}")
}

fn local_iso() -> String {
    let (y, mo, d, h, mi, s) = now_parts();
    format!("{y:04}-{mo:02}-{d:02} {h:02}:{mi:02}:{s:02}")
}

/// 磁盘余量（字节）；失败返回 None
fn free_space(dir: &str) -> Option<u64> {
    let wide: Vec<u16> = dir.encode_utf16().chain(std::iter::once(0)).collect();
    let (mut f, mut tot, mut ft) = (0u64, 0u64, 0u64);
    let ok = unsafe { GetDiskFreeSpaceExW(wide.as_ptr(), &mut f, &mut tot, &mut ft) };
    (ok != 0).then_some(f)
}

/// Howard Hinnant civil→days：纯算术日期运算，不引入 chrono
fn days_from_civil(y: i32, m: i32, d: i32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as i64;
    let mp = ((m + 9) % 12) as i64;
    let doy = (153 * mp + 2) / 5 + d as i64 - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era as i64 * 146097 + doe - 719468
}

/// stamp "YYYYMMDD_HHMMSS" → (days_since_epoch, "YYYYMMDD", "YYYYMM")
fn stamp_parts(stamp: &str) -> Option<(i64, String, String)> {
    let (dpart, _) = stamp.split_once('_')?;
    if dpart.len() != 8 {
        return None;
    }
    let y: i32 = dpart[0..4].parse().ok()?;
    let m: i32 = dpart[4..6].parse().ok()?;
    let d: i32 = dpart[6..8].parse().ok()?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return None;
    }
    Some((
        days_from_civil(y, m, d),
        dpart.to_string(),
        dpart[0..6].to_string(),
    ))
}

// ---------------------------------------------------------------- 展示辅助
fn human_bytes(n: u64) -> String {
    const U: [&str; 6] = ["B", "KB", "MB", "GB", "TB", "PB"];
    let mut v = n as f64;
    let mut i = 0;
    while v >= 1024.0 && i < U.len() - 1 {
        v /= 1024.0;
        i += 1;
    }
    if i == 0 {
        format!("{n} B")
    } else {
        format!("{v:.2} {}", U[i])
    }
}

fn thousands(n: u64) -> String {
    let s = n.to_string();
    let b = s.as_bytes();
    let mut o = String::new();
    for (i, c) in b.iter().enumerate() {
        if i > 0 && (b.len() - i).is_multiple_of(3) {
            o.push(',');
        }
        o.push(*c as char);
    }
    o
}

// ---------------------------------------------------------------- 快照元信息
struct Snap {
    stamp: String,
    dir: PathBuf,
    complete: bool,
    tier: String,
    label: Option<String>,
    files: u64,
    bytes_total: u64,
    bytes_copied: u64,
    files_copied: u64,
    files_linked: u64,
    seconds: f64,
}

fn read_snap(dir: &Path) -> Option<Snap> {
    let stamp = dir.file_name()?.to_string_lossy().to_string();
    stamp_parts(&stamp)?;
    let complete = dir.join(COMPLETE).exists();
    let v: Value = fs::read_to_string(dir.join(MANIFEST))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())?;
    let g = |k: &str| v.get(k).and_then(|x| x.as_u64()).unwrap_or(0);
    Some(Snap {
        stamp,
        dir: dir.to_path_buf(),
        complete,
        tier: v
            .get("tier")
            .and_then(|x| x.as_str())
            .unwrap_or("?")
            .to_string(),
        label: v
            .get("label")
            .and_then(|x| x.as_str())
            .map(|s| s.to_string()),
        files: g("files"),
        bytes_total: g("bytes_total"),
        bytes_copied: g("bytes_copied"),
        files_copied: g("files_copied"),
        files_linked: g("files_linked"),
        seconds: v.get("seconds").and_then(|x| x.as_f64()).unwrap_or(0.0),
    })
}

fn list_snaps(dest: &Path) -> Vec<Snap> {
    let mut v: Vec<Snap> = fs::read_dir(dest)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|e| e.path().is_dir())
        .filter_map(|e| read_snap(&e.path()))
        .collect();
    v.sort_by(|a, b| b.stamp.cmp(&a.stamp)); // 新 → 旧
    v
}

/// 供硬链接去重使用的「上一份已完成快照」镜像根
fn latest_complete_mirror(dest: &Path) -> Option<PathBuf> {
    list_snaps(dest)
        .into_iter()
        .find(|s| s.complete)
        .map(|s| s.dir.join(MIRROR))
}

// ---------------------------------------------------------------- 排除 / 实拷判定
fn is_excluded(rel: &str) -> bool {
    EXCLUDE_PREFIXES
        .iter()
        .any(|p| rel == *p || rel.starts_with(&format!("{p}/")))
}

fn ext_of(rel: &str) -> &str {
    rel.rsplit_once('.').map(|(_, e)| e).unwrap_or("")
}

/// 永不硬链接的判定（就地改写风险）；理由见文件头「安全边界」
fn always_copy(rel: &str, size: u64) -> bool {
    let e = ext_of(rel);
    if matches!(e, "duckdb" | "wal" | "local") {
        return true;
    }
    // DuckLake 的 SQLite catalog（2026-09-28 起）：catalog.db / catalog.db-wal / catalog.db-shm
    // 均为 WAL 模式就地改写文件；basename 前缀匹配覆盖三兄弟
    if rel
        .rsplit(['/', '\\'])
        .next()
        .is_some_and(|b| b.starts_with("catalog.db"))
    {
        return true;
    }
    if rel.starts_with("_state/") && matches!(e, "json" | "log" | "txt" | "csv") {
        return true;
    }
    if rel.starts_with(".git/") && size < 1024 * 1024 {
        return true;
    }
    false
}

// ---------------------------------------------------------------- 计划与执行
struct Item {
    rel: String,
    src: PathBuf,
    link_from: Option<PathBuf>,
    size: u64,
    mtime: SystemTime,
}

struct Plan {
    items: Vec<Item>,
    dirs: u64,
    skipped_big: Vec<Value>,
    unreadable: Vec<String>,
    symlinks: Vec<String>,
}

impl Plan {
    fn bytes_copy(&self) -> u64 {
        self.items
            .iter()
            .filter(|i| i.link_from.is_none())
            .map(|i| i.size)
            .sum()
    }
    fn bytes_total(&self) -> u64 {
        self.items.iter().map(|i| i.size).sum()
    }
}

fn mtime_of(md: &fs::Metadata) -> SystemTime {
    md.modified().unwrap_or(UNIX_EPOCH)
}

fn walk(dir: &Path, rel: &str, tier: &str, prev: Option<&Path>, plan: &mut Plan) {
    let rd = match fs::read_dir(dir) {
        Ok(r) => r,
        Err(e) => {
            plan.unreadable.push(format!("{rel}: {e}"));
            return;
        }
    };
    let mut entries: Vec<_> = rd.filter_map(|e| e.ok()).collect();
    entries.sort_by_key(|e| e.file_name());
    for e in entries {
        let name = e.file_name().to_string_lossy().to_string();
        let child_rel = if rel.is_empty() {
            name.clone()
        } else {
            format!("{rel}/{name}")
        };
        if is_excluded(&child_rel) {
            continue;
        }
        let md = match e.metadata() {
            Ok(m) => m,
            Err(err) => {
                plan.unreadable.push(format!("{child_rel}: {err}"));
                continue;
            }
        };
        if md.file_type().is_symlink() {
            plan.symlinks.push(child_rel);
            continue;
        }
        if md.is_dir() {
            plan.dirs += 1;
            walk(&e.path(), &child_rel, tier, prev, plan);
            continue;
        }
        let size = md.len();
        // light 档跳过三大可重建库，只记指纹（恢复时据此重建）
        if tier == "light" && BIG_DBS.contains(&child_rel.as_str()) {
            plan.skipped_big.push(json!({
                "path": child_rel,
                "bytes": size,
                "mtime": mtime_of(&md).duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0),
                "note": "可重建，未纳入 light 档（--tier full 纳入）",
            }));
            continue;
        }
        let link_from = if always_copy(&child_rel, size) {
            None
        } else {
            prev.and_then(|p| {
                let pp = p.join(child_rel.replace('/', std::path::MAIN_SEPARATOR_STR));
                match fs::metadata(&pp) {
                    Ok(pm)
                        if pm.is_file() && pm.len() == size && mtime_of(&pm) == mtime_of(&md) =>
                    {
                        Some(pp)
                    }
                    _ => None,
                }
            })
        };
        plan.items.push(Item {
            rel: child_rel,
            src: e.path(),
            link_from,
            size,
            mtime: mtime_of(&md),
        });
    }
}

const BUF: usize = 8 * 1024 * 1024;

/// 落盘一个计划项。返回 (是否用了硬链接, 是否发生了「本该链接却回退实拷」)。
///
/// ⚠️ 链接分支必须自己建父目录：`copy_file` 里那句 `create_dir_all` 覆盖不到它。
/// 2026-09-27 实锤漏建后果——`parquet_v2/1min` 每个月目录只放 1 个 `data.parquet`，
/// 于是**每个目录的首文件全部回退实拷**，去重只生效 9/63 GB（连续两次快照各浪费 53 GB）。
fn materialize(
    it: &Item,
    dst: &Path,
    first_err: &mut Option<String>,
) -> Result<(bool, bool), Box<dyn std::error::Error>> {
    match &it.link_from {
        Some(p) => {
            if let Some(par) = dst.parent() {
                fs::create_dir_all(par)?;
            }
            match fs::hard_link(p, dst) {
                Ok(()) => Ok((true, false)),
                Err(e) => {
                    // 跨卷/不支持 → 退回实拷（不静默丢失），但必须留痕：回退率异常即去重失效
                    if first_err.is_none() {
                        *first_err = Some(format!("{}: {e}", it.rel));
                    }
                    copy_file(&it.src, dst, it.mtime)?;
                    Ok((false, true))
                }
            }
        }
        None => {
            copy_file(&it.src, dst, it.mtime)?;
            Ok((false, false))
        }
    }
}

/// 大文件实拷期间每 10 秒报一次进度：full 档要拷 34.6 GB 的 `backtest_kline.duckdb`，
/// light 档首份也有 82 GB 的 lake 数据（硬链接后趋近零），静默 20 分钟像挂死
/// 逐文件打点会让日志静默 25 分钟（2026-09-27 实测）→ 可读性硬约束 3 要求有反馈。
const BIG_FILE_TICK: u64 = 512 * 1024 * 1024;

fn copy_file(src: &Path, dst: &Path, mtime: SystemTime) -> Result<(), Box<dyn std::error::Error>> {
    if let Some(p) = dst.parent() {
        fs::create_dir_all(p)?;
    }
    let mut r = fs::File::open(src)?;
    let total = r.metadata().map(|m| m.len()).unwrap_or(0);
    let mut w = fs::File::create(dst)?;
    let mut buf = vec![0u8; BUF];
    let mut done = 0u64;
    let mut last = Instant::now();
    loop {
        let n = r.read(&mut buf)?;
        if n == 0 {
            break;
        }
        w.write_all(&buf[..n])?;
        done += n as u64;
        if total >= BIG_FILE_TICK && last.elapsed() >= std::time::Duration::from_secs(10) {
            out(&format!(
                "[backup]   拷贝中 {} {:.0}%（{} / {}）",
                dst.file_name().unwrap_or_default().to_string_lossy(),
                done as f64 / total as f64 * 100.0,
                human_bytes(done),
                human_bytes(total)
            ));
            last = Instant::now();
        }
    }
    w.flush()?;
    drop(w);
    // 回写 mtime：下一次快照靠 (size, mtime) 判定「未变」→ 才能硬链接去重
    if let Ok(f) = fs::OpenOptions::new().write(true).open(dst) {
        let _ = f.set_modified(mtime);
    }
    Ok(())
}

// ---------------------------------------------------------------- 保留策略
/// 时间桶稀疏化 + full 档限份数 + label 保护 + 24h 保护期 → 返回应删除的 stamp 列表
fn retention_deletes(snaps: &[Snap], keep_full: usize, include_labeled: bool) -> Vec<String> {
    let (ty, tmo, td, ..) = now_parts();
    let today = days_from_civil(ty, tmo as i32, td as i32);
    let mut keep: std::collections::HashSet<String> = std::collections::HashSet::new();
    let mut seen_day = std::collections::HashSet::new();
    let mut seen_week = std::collections::HashSet::new();
    let mut seen_month = std::collections::HashSet::new();
    let mut full_seen = 0usize;
    let mut newest_done = false;

    for s in snaps {
        // snaps 已按新→旧排序
        // 24h 保护期：正在写入的未完成快照不得被并发 prune 删掉（写盘中途目录被抽走会炸）
        let age = stamp_parts(&s.stamp).map(|(d, _, _)| today - d);
        if age.is_some_and(|a| a <= 1) {
            keep.insert(s.stamp.clone());
            if s.complete {
                newest_done = true;
            }
            continue;
        }
        if !s.complete {
            continue; // 超过保护期仍未完成 = 上次崩掉的残骸，直接清
        }
        if !newest_done {
            keep.insert(s.stamp.clone()); // 永远保留最新一份完整快照
            newest_done = true;
        }
        if s.label.is_some() && !include_labeled {
            keep.insert(s.stamp.clone());
            continue;
        }
        if s.tier == "full" {
            full_seen += 1;
            if full_seen > keep_full {
                continue; // 超份数 → 不保护
            }
            keep.insert(s.stamp.clone());
            continue;
        }
        let Some((days, dkey, mkey)) = stamp_parts(&s.stamp) else {
            keep.insert(s.stamp.clone());
            continue;
        };
        let age = today - days;
        let protected = if age < 7 {
            true
        } else if age < 30 {
            seen_day.insert(dkey)
        } else if age < 180 {
            seen_week.insert(days / 7)
        } else {
            seen_month.insert(mkey)
        };
        if protected {
            keep.insert(s.stamp.clone());
        }
    }
    snaps
        .iter()
        .filter(|s| !keep.contains(&s.stamp))
        .map(|s| s.stamp.clone())
        .collect()
}

fn delete_snapshot(dir: &Path) -> Result<u64, Box<dyn std::error::Error>> {
    let mut n = 0u64;
    if dir.exists() {
        n = fs::read_dir(dir).map(|r| r.count() as u64).unwrap_or(0);
        fs::remove_dir_all(dir)?;
    }
    Ok(n)
}

// ---------------------------------------------------------------- 子命令：snapshot
struct Argv {
    pos: Vec<String>,
    dest: PathBuf,
    tier: String,
    label: Option<String>,
    dry_run: bool,
    reserve_gb: u64,
    keep_full: usize,
    no_prune: bool,
    include_labeled: bool,
    deep: bool,
    json: bool,
}

/// 统一参数解析：位置参数进 pos；带值开关在缺值时 bad_args（不静默取默认）
fn parse_argv(rest: &[String], default_tier: &str) -> Result<Argv, Box<dyn std::error::Error>> {
    let mut a = Argv {
        pos: Vec::new(),
        dest: PathBuf::from(DEFAULT_DEST),
        tier: default_tier.to_string(),
        label: None,
        dry_run: false,
        reserve_gb: 150,
        // 2026-09-27 用户定：full 档不 scale（三大库不能硬链接 → 每份实拷 ~203 GB，
        // keep_full=4 就是 4 份完整副本）。三大库全是可重建的派生数据，不可重建的三样
        // （parquet_v2 事实层 / tsh_* 冻结基线 / 元数据·代码·池存档）light 档已全部保住
        // → 默认只保 light，full 档降到 1 份，需要时手工 `--tier full --label` 再打。
        keep_full: 1,
        no_prune: false,
        include_labeled: false,
        deep: false,
        json: false,
    };
    let mut i = 0;
    while i < rest.len() {
        match rest[i].as_str() {
            "--dest" => {
                a.dest = PathBuf::from(take_val(rest, i + 1, "--dest")?);
                i += 2;
            }
            "--tier" => {
                let t = take_val(rest, i + 1, "--tier")?;
                if t != "light" && t != "full" {
                    return Err(format!("bad_args: --tier 只接受 light|full（收到 {t}）").into());
                }
                a.tier = t;
                i += 2;
            }
            "--label" => {
                a.label = Some(take_val(rest, i + 1, "--label")?);
                i += 2;
            }
            "--reserve-gb" => {
                a.reserve_gb = take_val(rest, i + 1, "--reserve-gb")?.parse()?;
                i += 2;
            }
            "--keep-full" => {
                a.keep_full = take_val(rest, i + 1, "--keep-full")?.parse()?;
                i += 2;
            }
            "--dry-run" => {
                a.dry_run = true;
                i += 1;
            }
            "--no-prune" => {
                a.no_prune = true;
                i += 1;
            }
            "--include-labeled" => {
                a.include_labeled = true;
                i += 1;
            }
            "--deep" => {
                a.deep = true;
                i += 1;
            }
            "--json" => {
                a.json = true;
                i += 1;
            }
            other if other.starts_with("--") => {
                return Err(format!("bad_args: 未知参数 {other}").into());
            }
            other => {
                a.pos.push(other.to_string());
                i += 1;
            }
        }
    }
    Ok(a)
}

pub fn cmd_snapshot(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_argv(rest, "light")?;
    let t0 = Instant::now();
    let started_at = local_iso();
    let src = Path::new(SRC_ROOT);
    if !src.exists() {
        return Err(format!("rejected: 源根不存在 {SRC_ROOT}").into());
    }
    fs::create_dir_all(&a.dest)?;
    let dest_free_before = free_space(&a.dest.to_string_lossy()).unwrap_or(0);
    let prev = latest_complete_mirror(&a.dest);

    // 1) 扫描 → 计划
    let mut plan = Plan {
        items: Vec::new(),
        dirs: 0,
        skipped_big: Vec::new(),
        unreadable: Vec::new(),
        symlinks: Vec::new(),
    };
    walk(src, "", &a.tier, prev.as_deref(), &mut plan);
    let need = plan.bytes_copy();
    let reserve = a.reserve_gb * 1024 * 1024 * 1024;

    out(&format!(
        "[backup] tier={} 文件 {} / 目录 {} / 合计 {} / 需实拷 {}（硬链接去重省下 {}）",
        a.tier,
        thousands(plan.items.len() as u64),
        thousands(plan.dirs),
        human_bytes(plan.bytes_total()),
        human_bytes(need),
        human_bytes(plan.bytes_total() - need),
    ));
    if !plan.skipped_big.is_empty() {
        let b: u64 = plan
            .skipped_big
            .iter()
            .map(|v| v["bytes"].as_u64().unwrap_or(0))
            .sum();
        out(&format!(
            "[backup] light 档跳过 {} 个可重建大库（{}），指纹已记入清单",
            plan.skipped_big.len(),
            human_bytes(b)
        ));
    }
    for u in &plan.unreadable {
        out(&format!("[warn] 不可读: {u}"));
    }
    for s in &plan.symlinks {
        out(&format!("[warn] 符号链接已跳过（未跟随）: {s}"));
    }

    // 2) 空间守卫
    let mut pruned: Vec<String> = Vec::new();
    if dest_free_before < need + reserve {
        let snaps = list_snaps(&a.dest);
        let dels = retention_deletes(&snaps, a.keep_full, false);
        let mut free = dest_free_before;
        for stamp in &dels {
            if free >= need + reserve {
                break;
            }
            let d = a.dest.join(stamp);
            if a.dry_run {
                out(&format!("[backup] (dry-run) 空间不足 → 将删快照 {stamp}"));
            } else {
                let logical: u64 = snaps
                    .iter()
                    .find(|s| s.stamp == *stamp)
                    .map(|s| s.bytes_total)
                    .unwrap_or(0);
                delete_snapshot(&d)?;
                out(&format!(
                    "[backup] 空间不足 → 已删快照 {stamp}（逻辑 {}）",
                    human_bytes(logical)
                ));
            }
            pruned.push(stamp.clone());
            free = free_space(&a.dest.to_string_lossy()).unwrap_or(free);
        }
        if free < need + reserve {
            return Err(format!(
                "rejected: 目标盘余量不足 —— 需实拷 {} + 保留水位 {}，实际可用 {}（已按保留策略清理 {} 份仍不够）",
                human_bytes(need),
                human_bytes(reserve),
                human_bytes(free),
                pruned.len()
            )
            .into());
        }
    } else {
        out(&format!(
            "[backup] 目标盘余量 {} ≥ 需实拷 {} + 水位 {} ✓",
            human_bytes(dest_free_before),
            human_bytes(need),
            human_bytes(reserve)
        ));
    }

    if a.dry_run {
        out("[backup] dry-run：不落盘");
        if a.json {
            println!(
                "{}",
                emit::ok(
                    "backup",
                    &json!({
                        "dry_run": true, "tier": a.tier, "files": plan.items.len(),
                        "bytes_total": plan.bytes_total(), "bytes_copy": need,
                        "skipped_big": plan.skipped_big, "would_prune": pruned,
                    })
                )
            );
        }
        return Ok(());
    }

    // 3) 落盘
    let stamp = stamp_now();
    let root = a.dest.join(&stamp);
    let mirror = root.join(MIRROR);
    if root.exists() {
        return Err(format!("rejected: 快照目录已存在 {}", root.display()).into());
    }
    fs::create_dir_all(&mirror)?;
    fs::write(root.join(INCOMPLETE), b"")?;

    let mut copied = 0u64;
    let mut copied_bytes = 0u64;
    let mut linked = 0u64;
    let mut linked_bytes = 0u64;
    let mut bytes_done = 0u64;
    let mut fallbacks = 0u64;
    let mut fallback_first_err: Option<String> = None;
    let mut drift = 0u64;
    let mut bytes_total_actual = 0u64;
    let mut last_tick = Instant::now();
    for it in &plan.items {
        let dst = mirror.join(it.rel.replace('/', std::path::MAIN_SEPARATOR_STR));
        let (used_link, fell_back) = materialize(it, &dst, &mut fallback_first_err)?;
        // ⚠️ 统计一律以**落盘后的实际大小**为准，不用扫描时刻的 it.size：
        // full 档要跑 30 分钟，源文件在这期间被改（size 变化）会让清单与实际树对不上，
        // 而 verify 的自洽检查（树 vs 清单）就会报假警——2026-09-27 实测踩到（文档编辑期并发）。
        let actual = fs::metadata(&dst).map(|m| m.len()).unwrap_or(it.size);
        if actual != it.size {
            drift += 1;
        }
        if used_link {
            linked += 1;
            linked_bytes += actual;
        } else {
            copied += 1;
            copied_bytes += actual;
        }
        if fell_back {
            fallbacks += 1;
        }
        bytes_total_actual += actual;
        bytes_done += actual;
        if last_tick.elapsed() >= std::time::Duration::from_secs(5) {
            out(&format!(
                "[backup] {}/{} ({}) 实拷 {} 链接 {}",
                thousands(copied + linked),
                thousands(plan.items.len() as u64),
                human_bytes(bytes_done),
                human_bytes(copied_bytes),
                human_bytes(linked_bytes),
            ));
            last_tick = Instant::now();
        }
    }

    // 4) 清单 + 完成标记
    let git_head = std::process::Command::new("git")
        .args(["-C", SRC_ROOT, "rev-parse", "HEAD"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string());
    let secs = t0.elapsed().as_secs_f64();
    let free_after = free_space(&a.dest.to_string_lossy()).unwrap_or(0);
    // 护栏：实拷若远超计划，说明硬链接去重没生效（父目录漏建/不支持），必须吼出来
    if drift > 0 {
        out(&format!(
            "[warn] {} 个文件在快照期间被改写（落盘大小 ≠ 扫描大小）—— 快照是各文件各自时刻的混合态；             清单按实际落盘大小记账，下次快照会因 size 不同而重拷这些文件",
            thousands(drift)
        ));
    }
    if fallbacks > 0 {
        out(&format!(
            "[warn] 硬链接回退实拷 {} 个文件（{}）—— 去重未完全生效，首例: {}",
            thousands(fallbacks),
            human_bytes(
                plan.items
                    .iter()
                    .filter(|i| i.link_from.is_some())
                    .map(|i| i.size)
                    .sum::<u64>()
            ),
            fallback_first_err.clone().unwrap_or_default()
        ));
    }
    if copied_bytes > need + need / 2 + 64 * 1024 * 1024 {
        out(&format!(
            "[warn] 实拷 {} 远超计划 {} —— 去重疑似失效，请查上条回退告警",
            human_bytes(copied_bytes),
            human_bytes(need)
        ));
    }
    let manifest = json!({
        "schema": 1,
        "stamp": stamp,
        "tier": a.tier,
        "label": a.label,
        "started_at": started_at,
        "finished_at": local_iso(),
        "seconds": (secs * 10.0).round() / 10.0,
        "source": SRC_ROOT,
        "dest": a.dest.to_string_lossy(),
        "files": plan.items.len(),
        "dirs": plan.dirs,
        "bytes_total": bytes_total_actual,
        "planned_bytes_total": plan.bytes_total(),
        "drift_files": drift,
        "files_copied": copied,
        "bytes_copied": copied_bytes,
        "files_linked": linked,
        "bytes_linked": linked_bytes,
        "planned_copy_bytes": need,
        "link_fallbacks": fallbacks,
        "link_fallback_first_error": fallback_first_err,
        "free_before": dest_free_before,
        "free_after": free_after,
        "git_head": git_head,
        "excluded_dirs": EXCLUDE_PREFIXES,
        "skipped_big_dbs": plan.skipped_big,
        "unreadable": plan.unreadable,
        "symlinks_skipped": plan.symlinks,
        "restore": "把 <快照>/repo/* 回拷到 F:/A-data 即为该时刻整仓；light 档另需按 skipped_big_dbs 重建三大库",
    });
    fs::write(
        root.join(MANIFEST),
        serde_json::to_string_pretty(&manifest).unwrap_or_default(),
    )?;
    fs::remove_file(root.join(INCOMPLETE)).ok();
    fs::write(root.join(COMPLETE), b"")?;

    out(&format!(
        "[backup] 完成 {stamp}: {} 文件 / {}（实拷 {} / 硬链接省下 {}），耗时 {:.1}s，盘余 {}",
        thousands(plan.items.len() as u64),
        human_bytes(plan.bytes_total()),
        human_bytes(copied_bytes),
        human_bytes(linked_bytes),
        secs,
        human_bytes(free_after)
    ));

    // 5) 收尾清理
    let mut auto_pruned: Vec<String> = Vec::new();
    if !a.no_prune {
        let snaps = list_snaps(&a.dest);
        for stamp in retention_deletes(&snaps, a.keep_full, false) {
            delete_snapshot(&a.dest.join(&stamp))?;
            auto_pruned.push(stamp);
        }
        if !auto_pruned.is_empty() {
            out(&format!(
                "[backup] 保留策略清理 {} 份旧快照: {}",
                auto_pruned.len(),
                auto_pruned.join(", ")
            ));
        }
    }

    if a.json {
        let mut data = manifest.clone();
        if let Some(o) = data.as_object_mut() {
            o.insert("pruned_before".into(), json!(pruned));
            o.insert("pruned_after".into(), json!(auto_pruned));
        }
        println!("{}", emit::ok("backup", &data));
    }
    Ok(())
}

// ---------------------------------------------------------------- 子命令：list
pub fn cmd_list(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_argv(rest, "light")?;
    let dest = a.dest;
    let as_json = a.json;
    if !dest.exists() {
        if as_json {
            println!(
                "{}",
                emit::ok(
                    "backup",
                    &json!({"snapshots": [], "dest": dest.to_string_lossy()})
                )
            );
        } else {
            out(&format!("[backup] 目标目录不存在: {}", dest.display()));
        }
        return Ok(());
    }
    let snaps = list_snaps(&dest);
    let free = free_space(&dest.to_string_lossy()).unwrap_or(0);
    let logical: u64 = snaps.iter().map(|s| s.bytes_total).sum();
    let real: u64 = snaps.iter().map(|s| s.bytes_copied).sum();

    if !as_json {
        out(&format!(
            "快照目录 {}（{} 份 / 逻辑合计 {} / 实占 {} / 盘余 {}）",
            dest.display(),
            snaps.len(),
            human_bytes(logical),
            human_bytes(real),
            human_bytes(free)
        ));
        out(&format!(
            "  {:<16} {:<6} {:<8} {:>7} {:>11} {:>11} {:>8} {}",
            "快照", "档位", "标记", "文件", "逻辑", "实占", "耗时", "状态"
        ));
        for s in &snaps {
            out(&format!(
                "  {:<16} {:<6} {:<8} {:>7} {:>11} {:>11} {:>7.0}s {}",
                s.stamp,
                s.tier,
                s.label.clone().unwrap_or_else(|| "-".into()),
                thousands(s.files),
                human_bytes(s.bytes_total),
                human_bytes(s.bytes_copied),
                s.seconds,
                if s.complete {
                    "✓ 完成"
                } else {
                    "✗ 未完成"
                }
            ));
        }
    }
    if as_json {
        let arr: Vec<Value> = snaps
            .iter()
            .map(|s| {
                json!({
                    "stamp": s.stamp, "tier": s.tier, "label": s.label,
                    "complete": s.complete, "files": s.files,
                    "bytes_total": s.bytes_total, "bytes_copied": s.bytes_copied,
                    "files_copied": s.files_copied, "files_linked": s.files_linked,
                    "seconds": s.seconds,
                })
            })
            .collect();
        println!(
            "{}",
            emit::ok(
                "backup",
                &json!({
                    "dest": dest.to_string_lossy(), "count": snaps.len(),
                    "bytes_logical": logical, "bytes_real": real, "free": free,
                    "snapshots": arr,
                })
            )
        );
    }
    Ok(())
}

// ---------------------------------------------------------------- 子命令：prune
pub fn cmd_prune(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_argv(rest, "light")?;
    let dest = a.dest.clone();
    let as_json = a.json;
    let include_labeled = a.include_labeled;
    if !dest.exists() {
        return Err(format!("rejected: 目标目录不存在 {}", dest.display()).into());
    }
    let snaps = list_snaps(&dest);
    let dels = retention_deletes(&snaps, a.keep_full, include_labeled);
    let free_before = free_space(&dest.to_string_lossy()).unwrap_or(0);
    let mut freed_logical = 0u64;
    for stamp in &dels {
        let s = snaps.iter().find(|x| x.stamp == *stamp).unwrap();
        freed_logical += s.bytes_total;
        if a.dry_run {
            out(&format!(
                "[prune] (dry-run) 将删 {} ({}, 逻辑 {})",
                stamp,
                s.tier,
                human_bytes(s.bytes_total)
            ));
        } else {
            delete_snapshot(&dest.join(stamp))?;
            out(&format!(
                "[prune] 已删 {} ({}, 逻辑 {})",
                stamp,
                s.tier,
                human_bytes(s.bytes_total)
            ));
        }
    }
    let free_after = free_space(&dest.to_string_lossy()).unwrap_or(0);
    let keep = snaps.len() - dels.len();
    out(&format!(
        "[prune] {} 份 → 保留 {} / 删除 {}；逻辑释放 {}，盘余 {} → {}（实际释放 {}）",
        snaps.len(),
        keep,
        dels.len(),
        human_bytes(freed_logical),
        human_bytes(free_before),
        human_bytes(free_after),
        human_bytes(free_after.saturating_sub(free_before))
    ));
    if as_json {
        println!(
            "{}",
            emit::ok(
                "backup",
                &json!({
                    "dry_run": a.dry_run, "deleted": dels, "kept": keep,
                    "bytes_logical_freed": freed_logical,
                    "free_before": free_before, "free_after": free_after,
                })
            )
        );
    }
    Ok(())
}

// ---------------------------------------------------------------- 子命令：verify
pub fn cmd_verify(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_argv(rest, "light")?;
    let dest = a.dest.clone();
    let as_json = a.json;
    let deep = a.deep;
    let stamp = a
        .pos
        .first()
        .cloned()
        .ok_or("bad_args: verify 需要 <stamp>（如 20260927_153000）")?;
    let root = dest.join(&stamp);
    if !root.exists() {
        return Err(format!("rejected: 快照不存在 {}", root.display()).into());
    }
    if !root.join(MANIFEST).exists() {
        return Err(format!("rejected: 快照 {stamp} 无 {MANIFEST}（未完成或已损坏）").into());
    }
    let complete = root.join(COMPLETE).exists();
    let manifest: Value = serde_json::from_str(&fs::read_to_string(root.join(MANIFEST))?)?;
    let mirror = root.join(MIRROR);

    // 1) 树核对
    let mut files = 0u64;
    let mut bytes = 0u64;
    let mut stack = vec![mirror.clone()];
    let mut dbs: Vec<PathBuf> = Vec::new();
    let mut parquets: Vec<PathBuf> = Vec::new();
    while let Some(d) = stack.pop() {
        for e in fs::read_dir(&d)?.flatten() {
            let p = e.path();
            let md = e.metadata()?;
            if md.is_dir() {
                stack.push(p);
            } else {
                files += 1;
                bytes += md.len();
                let n = p
                    .file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_string();
                if n.ends_with(".duckdb") {
                    dbs.push(p);
                } else if n.ends_with(".parquet") {
                    parquets.push(p);
                }
            }
        }
    }
    let exp_files = manifest.get("files").and_then(|v| v.as_u64()).unwrap_or(0);
    let exp_bytes = manifest
        .get("bytes_total")
        .and_then(|v| v.as_u64())
        .unwrap_or(0);
    let mut issues: Vec<String> = Vec::new();
    if !complete {
        issues.push("缺少 _COMPLETE 标记（快照不完整）".into());
    }
    if files != exp_files {
        issues.push(format!("文件数不符：清单 {exp_files} vs 实际 {files}"));
    }
    if bytes != exp_bytes {
        issues.push(format!(
            "字节数不符：清单 {} vs 实际 {}",
            human_bytes(exp_bytes),
            human_bytes(bytes)
        ));
    }

    // 2) duckdb 可读性（只读打开 + 表计数）
    let mut db_report: Vec<Value> = Vec::new();
    dbs.sort();
    for p in &dbs {
        let name = p
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .to_string();
        match verify_db(p) {
            Ok((ntab, sz)) => {
                db_report
                    .push(json!({"file": name, "ok": true, "tables": ntab, "database_size": sz}));
            }
            Err(e) => {
                db_report.push(json!({"file": name, "ok": false, "error": e.to_string()}));
                issues.push(format!("{name} 只读打开失败: {e}"));
            }
        }
    }

    // 3) parquet 抽样可读（按月/按目录分散取 12 个）
    parquets.sort();
    let mut sample: Vec<PathBuf> = Vec::new();
    if !parquets.is_empty() {
        let step = (parquets.len() / 12).max(1);
        for i in (0..parquets.len()).step_by(step) {
            sample.push(parquets[i].clone());
            if sample.len() >= 12 {
                break;
            }
        }
        let last = parquets[parquets.len() - 1].clone();
        if !sample.contains(&last) {
            sample.push(last);
        }
    }
    let mut pq_report: Vec<Value> = Vec::new();
    for p in &sample {
        let rel = p
            .strip_prefix(&mirror)
            .unwrap_or(p)
            .to_string_lossy()
            .replace('\\', "/");
        match count_parquet(p) {
            Ok(n) => pq_report.push(json!({"file": rel, "ok": true, "rows": n})),
            Err(e) => {
                pq_report.push(json!({"file": rel, "ok": false, "error": e.to_string()}));
                issues.push(format!("{rel} 读取失败: {e}"));
            }
        }
    }

    // 4) --deep：事实层总行数 + 各库表行数与源对拍
    let mut deep_report: Vec<Value> = Vec::new();
    if deep {
        match (
            count_parquet(&mirror.join("parquet_v2/1min")),
            count_parquet(&PathBuf::from(format!("{SRC_ROOT}/parquet_v2/1min"))),
        ) {
            (Ok(a), Ok(b)) => {
                let ok = a == b;
                deep_report.push(json!({"what": "parquet_v2/1min 总行数", "snapshot": a, "source": b, "match": ok}));
                if !ok {
                    issues.push(format!("事实层总行数不符：快照 {a} vs 源 {b}"));
                }
            }
            (a, b) => issues.push(format!("事实层行数对拍失败: {a:?} / {b:?}")),
        }
        for p in &dbs {
            let name = p
                .file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .to_string();
            let src = PathBuf::from(format!("{SRC_ROOT}/{name}"));
            if !src.exists() {
                continue;
            }
            match (db_table_rows(p), db_table_rows(&src)) {
                (Ok(a), Ok(b)) => {
                    let mut diff: Vec<String> = Vec::new();
                    for (k, va) in &a {
                        match b.get(k) {
                            Some(vb) if vb == va => {}
                            Some(vb) => diff.push(format!("{k}: {va} vs {vb}")),
                            None => diff.push(format!("{k}: 源缺表")),
                        }
                    }
                    deep_report.push(json!({
                        "what": format!("{name} 逐表行数"), "tables": a.len(),
                        "match": diff.is_empty(), "diff": diff,
                    }));
                    if !diff.is_empty() {
                        issues.push(format!("{name} 逐表行数不符: {}", diff.join("; ")));
                    }
                }
                (a, b) => issues.push(format!("{name} 行数对拍失败: {a:?} / {b:?}")),
            }
        }
    }

    let ok = issues.is_empty();
    if !as_json {
        out(&format!(
            "核验 {} ({}) —— {}",
            stamp,
            manifest.get("tier").and_then(|v| v.as_str()).unwrap_or("?"),
            if ok { "✓ 通过" } else { "✗ 有问题" }
        ));
        out(&format!(
            "  树: {} 文件 / {}（清单 {} / {}）",
            thousands(files),
            human_bytes(bytes),
            thousands(exp_files),
            human_bytes(exp_bytes)
        ));
        for d in &db_report {
            out(&format!(
                "  库 {}: {}",
                d["file"].as_str().unwrap_or("?"),
                if d["ok"].as_bool().unwrap_or(false) {
                    format!(
                        "✓ {} 表 / {}",
                        d["tables"],
                        d["database_size"].as_str().unwrap_or("")
                    )
                } else {
                    format!("✗ {}", d["error"].as_str().unwrap_or(""))
                }
            ));
        }
        for p in &pq_report {
            out(&format!(
                "  parquet {}: {}",
                p["file"].as_str().unwrap_or("?"),
                if p["ok"].as_bool().unwrap_or(false) {
                    format!("✓ {} 行", thousands(p["rows"].as_u64().unwrap_or(0)))
                } else {
                    format!("✗ {}", p["error"].as_str().unwrap_or(""))
                }
            ));
        }
        for d in &deep_report {
            out(&format!(
                "  deep {}: {}",
                d["what"].as_str().unwrap_or("?"),
                if d["match"].as_bool().unwrap_or(false) {
                    "✓ 一致".to_string()
                } else {
                    format!("✗ {}", d["diff"])
                }
            ));
        }
        for i in &issues {
            out(&format!("  [issue] {i}"));
        }
    }
    if as_json {
        println!(
            "{}",
            emit::ok(
                "backup",
                &json!({
                    "stamp": stamp, "complete": complete, "ok": ok,
                    "files": files, "bytes": bytes,
                    "expected_files": exp_files, "expected_bytes": exp_bytes,
                    "duckdb": db_report, "parquet_sample": pq_report,
                    "deep": deep_report, "issues": issues,
                })
            )
        );
    }
    if !ok {
        std::process::exit(1);
    }
    Ok(())
}

fn verify_db(p: &Path) -> Result<(usize, String), Box<dyn std::error::Error>> {
    let cfg = duckdb::Config::default().access_mode(duckdb::AccessMode::ReadOnly)?;
    let conn = duckdb::Connection::open_with_flags(p, cfg)?;
    crate::harden(&conn)?;
    let ntab: i64 = conn.query_row(
        "SELECT count(*) FROM information_schema.tables WHERE table_type='BASE TABLE'",
        [],
        |r| r.get(0),
    )?;
    let sz: String = conn.query_row(
        "SELECT database_size FROM pragma_database_size()",
        [],
        |r| r.get(0),
    )?;
    Ok((ntab as usize, sz))
}

fn db_table_rows(
    p: &Path,
) -> Result<std::collections::BTreeMap<String, i64>, Box<dyn std::error::Error>> {
    let cfg = duckdb::Config::default().access_mode(duckdb::AccessMode::ReadOnly)?;
    let conn = duckdb::Connection::open_with_flags(p, cfg)?;
    crate::harden(&conn)?;
    let tabs: Vec<String> = conn
        .prepare("SELECT table_name FROM information_schema.tables WHERE table_type='BASE TABLE' ORDER BY 1")?
        .query_map([], |r| r.get::<_, String>(0))?
        .collect::<Result<_, _>>()?;
    let mut m = std::collections::BTreeMap::new();
    for t in tabs {
        let n: i64 = conn.query_row(&format!("SELECT count(*) FROM \"{t}\""), [], |r| r.get(0))?;
        m.insert(t, n);
    }
    Ok(m)
}

fn count_parquet(p: &Path) -> Result<i64, Box<dyn std::error::Error>> {
    let conn = duckdb::Connection::open_in_memory()?;
    crate::harden(&conn)?;
    conn.execute("SET memory_limit='4GB'", [])?;
    conn.execute("SET temp_directory='F:/A-data/_tmp'", [])?;
    conn.execute("PRAGMA preserve_insertion_order=false", [])?;
    let path = p.to_string_lossy().replace('\\', "/");
    let n: i64 = conn.query_row(
        &format!("SELECT count(*) FROM read_parquet('{path}')"),
        [],
        |r| r.get(0),
    )?;
    Ok(n)
}

#[cfg(test)]
mod tests_support {
    use super::*;

    /// civil_from_days（测试用）：把 days_since_epoch 还原成 YYYYMMDD
    pub fn ymd(days: i64) -> String {
        let z = days + 719468;
        let era = if z >= 0 { z } else { z - 146096 } / 146097;
        let doe = z - era * 146097;
        let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
        let y = yoe + era * 400;
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
        let mp = (5 * doy + 2) / 153;
        let d = doy - (153 * mp + 2) / 5 + 1;
        let m = if mp < 10 { mp + 3 } else { mp - 9 };
        let y = if m <= 2 { y + 1 } else { y };
        format!("{y:04}{m:02}{d:02}")
    }

    pub fn today_days() -> i64 {
        let (y, m, d, ..) = now_parts();
        days_from_civil(y, m as i32, d as i32)
    }

    pub fn snap_stamp(stamp: &str, tier: &str, label: Option<&str>, complete: bool) -> Snap {
        Snap {
            stamp: stamp.to_string(),
            dir: PathBuf::from("/nonexistent"),
            complete,
            tier: tier.to_string(),
            label: label.map(|s| s.to_string()),
            files: 1,
            bytes_total: 1,
            bytes_copied: 1,
            files_copied: 1,
            files_linked: 0,
            seconds: 0.0,
        }
    }

    pub fn snap_at(
        day: i64,
        hhmmss: &str,
        tier: &str,
        label: Option<&str>,
        complete: bool,
    ) -> Snap {
        snap_stamp(&format!("{}_{hhmmss}", ymd(day)), tier, label, complete)
    }

    /// 以「距今 N 天」构造快照（N=0 即今天）
    pub fn snap_ago(
        ago: i64,
        hhmmss: &str,
        tier: &str,
        label: Option<&str>,
        complete: bool,
    ) -> Snap {
        snap_at(today_days() - ago, hhmmss, tier, label, complete)
    }
}

#[cfg(test)]
mod tests {
    use super::tests_support::*;
    use super::*;

    fn snap(stamp: &str, tier: &str, label: Option<&str>, complete: bool) -> Snap {
        snap_stamp(stamp, tier, label, complete)
    }

    /// 2026-09-27 用户定：full 档不 scale → 默认只保 1 份；默认档位必须是 light
    #[test]
    fn defaults_are_light_and_single_full() {
        let a = parse_argv(&[], "light").unwrap();
        assert_eq!(
            a.tier, "light",
            "默认档位必须是 light（full 每份实拷 ~203 GB）"
        );
        assert_eq!(a.keep_full, 1, "full 档默认只保 1 份");
        assert_eq!(a.reserve_gb, 150, "空间守卫默认水位 150 GB");
        assert!(!a.dry_run && !a.no_prune);
    }

    #[test]
    fn civil_days_roundtrip_known_dates() {
        // 1970-01-01 = 0；2026-09-27 与 2009-01-05（事实层首日）用外部真值锚定
        assert_eq!(days_from_civil(1970, 1, 1), 0);
        assert_eq!(days_from_civil(2000, 3, 1), 11017);
        assert_eq!(ymd(days_from_civil(2026, 9, 27)), "20260927");
        assert_eq!(ymd(days_from_civil(2009, 1, 5)), "20090105");
        // 闰年边界
        assert_eq!(ymd(days_from_civil(2024, 2, 29)), "20240229");
    }

    #[test]
    fn stamp_parts_parses_and_rejects() {
        let (d, dk, mk) = stamp_parts("20260927_153000").unwrap();
        assert_eq!(d, days_from_civil(2026, 9, 27));
        assert_eq!(dk, "20260927");
        assert_eq!(mk, "202609");
        assert!(stamp_parts("not-a-stamp").is_none());
        assert!(stamp_parts("20261327_000000").is_none()); // 13 月
        assert!(stamp_parts("20260927").is_none()); // 缺时刻部分
    }

    #[test]
    fn always_copy_covers_in_place_writers() {
        // 就地改写风险 → 必实拷
        assert!(always_copy("minute_v2.duckdb", 1));
        assert!(always_copy("x/min5_qfq.duckdb", 1));
        assert!(always_copy("minute_v2.duckdb.wal", 1));
        // DuckLake SQLite catalog 三兄弟：就地改写 → 一律实拷（2026-09-28）
        assert!(always_copy("ducklake/catalog.db", 1));
        assert!(always_copy("ducklake/catalog.db-wal", 1));
        assert!(always_copy("ducklake/catalog.db-shm", 1));
        // lake 数据文件写后不改（新文件 + catalog 登记）→ 可安全硬链接
        assert!(!always_copy("ducklake/data/2026-09/data.parquet", 1 << 20));
        assert!(always_copy("tushare_token.local", 56));
        assert!(always_copy("_state/v2_health.json", 100));
        assert!(always_copy("_state/财务/质检.json", 100));
        assert!(always_copy(".git/index", 500));
        // 不可变 → 可硬链接去重
        assert!(!always_copy(
            "parquet_v2/1min/2009-01/data.parquet",
            1 << 20
        ));
        assert!(!always_copy("元数据/交易日历.csv", 1000));
        assert!(!always_copy(".git/objects/pack/pack-x.pack", 1 << 30));
        assert!(!always_copy("_state/财务/gpcw/gpcw20260630.zip", 1 << 20));
    }

    #[test]
    fn excluded_prefixes_match_only_at_boundary() {
        assert!(is_excluded(".venv"));
        assert!(is_excluded(".venv/Lib/site-packages/x.py"));
        assert!(is_excluded("scripts/md_tools/target/release/md_tools.exe"));
        assert!(is_excluded("_tmp"));
        // 不得误伤同名前缀
        assert!(!is_excluded(".venv2/x"));
        assert!(!is_excluded("scripts/md_tools/src/main.rs"));
        assert!(!is_excluded("_tmpX/y"));
    }

    #[test]
    fn retention_keeps_recent_thins_old_and_protects_label() {
        let (y, m, d, ..) = now_parts();
        let today = days_from_civil(y, m as i32, d as i32);
        // 同一「天」用不同时刻区分新旧（stamp 必须唯一，否则桶内互斥失效）
        let mk = |ago: i64, hhmmss: &str, tier: &str, label: Option<&str>| {
            snap(&format!("{}_{hhmmss}", ymd(today - ago)), tier, label, true)
        };
        let snaps = vec![
            mk(0, "120000", "light", None),           // 最新 → 必留
            mk(1, "120000", "light", None),           // <7 天 → 全留
            mk(3, "120000", "light", None),           // <7 天 → 全留
            mk(10, "120000", "light", None),          // 每天留 1
            mk(10, "110000", "light", None),          // 同日更旧 → 应删（桶已被占）
            mk(40, "120000", "light", None),          // 每 7 天留 1
            mk(41, "120000", "light", None),          // 同周更旧 → 应删
            mk(200, "120000", "light", None),         // 每月留 1
            mk(0, "130000", "full", None),            // full 限 4 份 → 留
            mk(5, "130000", "full", None),            // 第 2 份 full → 留
            mk(20, "120000", "full", Some("anchor")), // label → 永不自动删
        ];
        let dels = retention_deletes(&snaps, 4, false);
        assert!(!dels.contains(&snaps[0].stamp), "最新必须保留");
        assert!(!dels.contains(&snaps[1].stamp), "3 天内必须保留");
        assert!(!dels.contains(&snaps[2].stamp), "3 天内必须保留");
        assert!(!dels.contains(&snaps[10].stamp), "label 快照必须保留");
        assert!(dels.contains(&snaps[4].stamp), "同日更旧应删");
        assert!(dels.contains(&snaps[6].stamp), "同周更旧应删");
        assert_eq!(dels.len(), 2, "本例应只删同日/同周各 1 份: {dels:?}");
    }

    #[test]
    fn retention_caps_full_tier_and_skips_incomplete() {
        // 全部取 age ≥ 2，避开 24h 保护期，专测「full 限份数」与「过期未完成=垃圾」
        let mut snaps: Vec<Snap> = (2..8)
            .map(|i| snap_ago(i, "120000", "full", None, true))
            .collect();
        // 过期的未完成快照不得被保护（stamp 独立，避免与上面同日那份撞名）
        snaps.push(snap_ago(3, "235900", "light", None, false));
        let dels = retention_deletes(&snaps, 3, false);
        assert_eq!(dels.len(), 4, "6 份 full 留 3 + 未完成 1 全删: {dels:?}");
        assert!(dels.contains(&snaps[6].stamp), "未完成快照应删");
        assert!(!dels.contains(&snaps[0].stamp));
        assert!(!dels.contains(&snaps[2].stamp));
        assert!(dels.contains(&snaps[3].stamp), "第 4 份 full 应删");
    }

    #[test]
    fn include_labeled_releases_label_protection() {
        let (y, m, d, ..) = now_parts();
        let today = days_from_civil(y, m as i32, d as i32);
        // 同桶两份 label 快照：受保护时都留；放开保护后按桶只留最新一份
        let snaps = vec![
            snap(&format!("{}_120000", ymd(today)), "light", None, true),
            snap(
                &format!("{}_120000", ymd(today - 100)),
                "light",
                Some("anchor-a"),
                true,
            ),
            snap(
                &format!("{}_110000", ymd(today - 100)),
                "light",
                Some("anchor-b"),
                true,
            ),
        ];
        assert!(
            retention_deletes(&snaps, 4, false).is_empty(),
            "label 受保护时三份都该留"
        );
        let dels = retention_deletes(&snaps, 4, true);
        assert_eq!(dels, vec![snaps[2].stamp.clone()], "放开后同桶更旧应删");
    }

    #[test]
    fn human_bytes_and_thousands_readable() {
        assert_eq!(human_bytes(0), "0 B");
        assert_eq!(human_bytes(999), "999 B");
        assert_eq!(human_bytes(1024), "1.00 KB");
        assert_eq!(human_bytes(1536), "1.50 KB");
        assert_eq!(human_bytes(1024 * 1024 * 1024), "1.00 GB");
        assert_eq!(thousands(0), "0");
        assert_eq!(thousands(999), "999");
        assert_eq!(thousands(1234), "1,234");
        assert_eq!(thousands(3537458835), "3,537,458,835");
    }
}

#[cfg(test)]
mod materialize_tests {
    use super::*;

    fn tmpdir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("md_backup_test_{tag}_{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    fn item(rel: &str, src: PathBuf, link_from: Option<PathBuf>, size: u64) -> Item {
        Item {
            rel: rel.to_string(),
            src,
            link_from,
            size,
            mtime: SystemTime::now(),
        }
    }

    /// 回归锁定 2026-09-27 实锤：链接分支漏建父目录 → 每个目录首文件全部回退实拷。
    /// 本测试同时覆盖「首文件（父目录不存在）」与「同目录第二个文件」两种情形。
    #[test]
    fn link_creates_parent_dir_and_does_not_fall_back() {
        let base = tmpdir("linkparent");
        let prev = base.join("prev");
        let mirror = base.join("mirror");
        // 上一份快照：一个深层目录里放两个文件（模拟 parquet_v2/1min/<月>/data.parquet）
        let deep = prev.join("parquet_v2").join("1min").join("2015-05");
        fs::create_dir_all(&deep).unwrap();
        fs::write(deep.join("data.parquet"), b"AAAA").unwrap();
        fs::write(deep.join("extra.parquet"), b"BB").unwrap();
        // 源（本轮新快照的源文件，内容/大小与上份一致）
        let src_dir = base.join("src");
        fs::create_dir_all(&src_dir).unwrap();
        fs::write(src_dir.join("data.parquet"), b"AAAA").unwrap();
        fs::write(src_dir.join("extra.parquet"), b"BB").unwrap();

        let mut err: Option<String> = None;
        for (name, size) in [("data.parquet", 4u64), ("extra.parquet", 2u64)] {
            let rel = format!("parquet_v2/1min/2015-05/{name}");
            let it = item(&rel, src_dir.join(name), Some(deep.join(name)), size);
            let dst = mirror.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR));
            let (used_link, fell_back) = materialize(&it, &dst, &mut err).unwrap();
            assert!(used_link, "{name} 应当硬链接（父目录须自动建出）");
            assert!(!fell_back, "{name} 不应回退实拷: {err:?}");
            assert!(dst.exists(), "{name} 目标应存在");
        }
        // 确实成了硬链接：链接源是**上一份快照**那份文件（不是源文件），改它会同时反映到本份
        // ——这条同时锁定了「快照之间共享 inode」的去重语义
        fs::write(deep.join("data.parquet"), b"ZZZZ").unwrap();
        assert_eq!(
            fs::read(
                mirror
                    .join("parquet_v2")
                    .join("1min")
                    .join("2015-05")
                    .join("data.parquet")
            )
            .unwrap(),
            b"ZZZZ",
            "硬链接应共享 inode"
        );
        // 反向：改**源文件**不得影响快照（快照与源是两份独立文件）
        fs::write(src_dir.join("data.parquet"), b"QQQQ").unwrap();
        assert_eq!(
            fs::read(
                mirror
                    .join("parquet_v2")
                    .join("1min")
                    .join("2015-05")
                    .join("data.parquet")
            )
            .unwrap(),
            b"ZZZZ",
            "源文件就地改写不得污染快照"
        );
        let _ = fs::remove_dir_all(&base);
    }

    /// 回退必须留痕（首条错误），不得静默——否则去重失效无从察觉
    #[test]
    fn fallback_is_recorded_with_reason() {
        let base = tmpdir("fallback");
        let mirror = base.join("mirror");
        fs::create_dir_all(&mirror).unwrap();
        let src = base.join("a.bin");
        fs::write(&src, b"XY").unwrap();
        let it = item(
            "a.bin",
            src,
            Some(base.join("不存在的上一份快照").join("a.bin")),
            2,
        );
        let mut err: Option<String> = None;
        let (used_link, fell_back) = materialize(&it, &mirror.join("a.bin"), &mut err).unwrap();
        assert!(!used_link && fell_back, "链接源缺失应回退实拷");
        assert!(err.is_some(), "回退必须记录原因");
        assert_eq!(fs::read(mirror.join("a.bin")).unwrap(), b"XY");
        let _ = fs::remove_dir_all(&base);
    }
}

#[cfg(test)]
mod retention_guard_tests {
    use super::tests_support::*;
    use super::*;

    /// 24h 保护期：正在写入的未完成快照不得被并发 prune 删掉（写盘中途目录被抽走会炸）
    #[test]
    fn in_flight_snapshot_is_protected_within_24h() {
        let today = today_days();
        let snaps = vec![
            snap_at(today, "120000", "full", None, true), // 今天的已完成
            snap_at(today, "130000", "light", None, false), // 今天的未完成（=正在写入）
        ];
        let dels = retention_deletes(&snaps, 4, false);
        assert!(dels.is_empty(), "24h 内一律不删: {dels:?}");
    }

    /// 超过保护期仍未完成 = 崩掉的残骸 → 应清掉
    #[test]
    fn stale_incomplete_snapshot_is_reaped() {
        let today = today_days();
        let snaps = vec![
            snap_at(today, "120000", "light", None, true),
            snap_at(today - 3, "130000", "light", None, false),
        ];
        let dels = retention_deletes(&snaps, 4, false);
        assert_eq!(dels.len(), 1, "{dels:?}");
        assert!(dels[0].starts_with(&ymd(today - 3)));
    }
}
