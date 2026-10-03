// src/status.rs —— 全链路数据新鲜度只读聚合(一命令看各库最新日,全部小表/元数据查询,秒级)
//
// 判定口径(层间相对比较,基准=事实层最新日;不用"今天"——非交易日/未到日更时间会误报):
//   biz_1min 落后 fact → stale;indicators 落后 biz → stale;index 落后 fact → stale;
//   finance 是独立期节奏,只报最新值不判 stale;通道健康 primary_alive=false → stale;
//   v2_health 状态 FAIL → stale。库被锁(日更写入中)→ busy,不计入失败退出码。
// 派生 5/15/30min 大表不做 max 扫描(可能慢)——新鲜度由 派生频率落地.py 幂等对账与健康检查兜底。
use crate::{emit, out};
use duckdb::Connection;
use serde_json::{Value, json};
use std::path::Path;

#[derive(PartialEq, Clone, Copy)]
enum St {
    Ok,
    Stale,
    Missing,
    Busy,
    Unknown,
}

impl St {
    fn mark(self) -> &'static str {
        match self {
            St::Ok => "✓",
            St::Stale => "✗",
            St::Missing => "∅",
            St::Busy => "⧗",
            St::Unknown => "?",
        }
    }
    fn tag(self) -> &'static str {
        match self {
            St::Ok => "ok",
            St::Stale => "stale",
            St::Missing => "missing",
            St::Busy => "busy",
            St::Unknown => "unknown",
        }
    }
}

struct Section {
    name: &'static str,
    st: St,
    latest: String,
    note: String,
    detail: Value,
}

impl Section {
    fn to_json(&self) -> Value {
        json!({
            "name": self.name, "status": self.st.tag(),
            "latest": self.latest, "note": self.note, "detail": self.detail,
        })
    }
}

fn is_lock_msg(s: &str) -> bool {
    s.contains("另一个程序") || s.to_ascii_lowercase().contains("lock")
}

fn is_missing_msg(s: &str) -> bool {
    let s = s.to_ascii_lowercase();
    s.contains("no such file") || s.contains("不存在")
}

fn is_lock_err(e: &duckdb::Error) -> bool {
    is_lock_msg(&e.to_string())
}

fn is_missing_err(e: &duckdb::Error) -> bool {
    is_missing_msg(&e.to_string())
}

// 2026-09-29：ro_open（单体 .duckdb 只读打开）随 indicators/index/financial 三库
// DuckLake 化退役；只读查询统一走 crate::lake_ro_open(key, alias)
// （内存库 + READ_ONLY ATTACH，不持有单体文件句柄）。

/// 事实层:parquet_v2\1min 最新月目录里的最新日切片(glob 规避 *.parquet,硬约束 2)
fn sec_fact() -> Section {
    let root = Path::new("F:/A-data/parquet_v2/1min");
    let mut months: Vec<String> = Vec::new();
    if root.is_dir() {
        for e in root.read_dir().into_iter().flatten().flatten() {
            let n = e.file_name().to_string_lossy().to_string();
            let b = n.as_bytes();
            if n.len() == 7
                && b[4] == b'-'
                && n[..4].chars().all(|c| c.is_ascii_digit())
                && n[5..7].chars().all(|c| c.is_ascii_digit())
            {
                months.push(n);
            }
        }
    }
    months.sort();
    months.dedup();
    // 从最新月往前找第一个有内容的月(日文件或 data.parquet 归档)
    for ym in months.iter().rev() {
        let dir = root.join(ym);
        let mut days: Vec<String> = Vec::new();
        if let Ok(rd) = dir.read_dir() {
            for e in rd.flatten() {
                let stem = e
                    .path()
                    .file_stem()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_string();
                let b = stem.as_bytes();
                if stem.len() == 10 && b[4] == b'-' && b[7] == b'-' && stem.starts_with(ym.as_str())
                {
                    days.push(stem);
                }
            }
        }
        days.sort();
        if let Some(last) = days.last() {
            return Section {
                name: "fact_1min",
                st: St::Ok,
                latest: last.clone(),
                note: format!("事实层最新日切片(月 {ym},{} 个日文件)", days.len()),
                detail: json!({"month": ym, "day_files": days.len(), "latest_day": last}),
            };
        }
        if dir.join("data.parquet").exists() {
            // 🔴 归档月也必须给出**可用的基准日**（2026-10-02 全项目审查 A5 修的真 bug）。
            //
            // 原先 `latest` 写成 `"{ym} (归档)"` —— 长度不是 10 ⇒ 调用侧
            // `if fact.latest.len() == 10 && fact.st == St::Ok` 判否 ⇒ `basis_fact = None`
            // ⇒ `cmp_status(None, ..)` **恒 Ok** ⇒ 下游（业务层 / 指标库 / 备份锚点）
            // **全部假绿灯**：明明业务层落后整月，status 也报一切正常。
            //
            // 触发窗口 = **月末归档完成 → 次月首日切片落地**之间，正是最该盯的时段
            // （归档当月已删日文件、新月份还没数据）。2026-10-01 实测月度归档 2589 天
            // → 当时 status 的 `fact_1min` 正是 `2026-09 (归档)`。
            //
            // 归档月的**最后一天**是该月数据的下界（已全部归档），拿它当基准是安全的：
            // 只会让"落后"更容易被报出来，不会掩盖。
            let (y, m) = (
                ym[..4].parse::<i32>().unwrap_or(1970),
                ym[5..7].parse::<u32>().unwrap_or(1),
            );
            let last_day = match m {
                1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
                4 | 6 | 9 | 11 => 30,
                _ => {
                    if (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 {
                        29
                    } else {
                        28
                    }
                }
            };
            return Section {
                name: "fact_1min",
                st: St::Ok,
                latest: format!("{ym}-{last_day:02}"),
                note: format!("月 {ym} 已归档为 data.parquet（基准取该月最后一日）"),
                detail: json!({"month": ym, "archived": true, "basis_from_archive": true}),
            };
        }
    }
    Section {
        name: "fact_1min",
        st: St::Missing,
        latest: String::new(),
        note: "事实层目录缺失或无月数据".into(),
        detail: json!(null),
    }
}

/// 业务库 import_log(freq 固定):[日数, 最新日, 最新日 rows]
fn log_stat(conn: &Connection, freq: &str) -> Result<(i64, Option<String>, i64), duckdb::Error> {
    let (days, mx): (i64, Option<String>) = conn.query_row(
        "SELECT COUNT(*), CAST(MAX(trade_date) AS VARCHAR) FROM import_log WHERE freq=?",
        [freq],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    let rows = match &mx {
        Some(d) => conn.query_row(
            "SELECT COALESCE(rows,0) FROM import_log WHERE freq=? AND trade_date=CAST(? AS DATE)",
            [freq, d],
            |r| r.get(0),
        )?,
        None => 0,
    };
    Ok((days, mx, rows))
}

fn cmp_status(latest: &str, basis: Option<&str>) -> (St, String) {
    match basis {
        Some(b) if !latest.is_empty() && latest < b => (St::Stale, format!("落后基准 {b}")),
        _ => (St::Ok, String::new()),
    }
}
/// 中段缺日对账(2026-09-26 审查 P0-4):此前 status 只比 MAX(trade_date),
/// "事实层有而 import_log 缺"的历史中段缺口(重拉已入库日,2026-09-21 实锤)完全不可见。
/// 口径:最近 months_back 个月的日文件(归档月有 archive 校验兜底,不扫) vs import_log。
fn fact_missing_days(conn: &Connection, months_back: usize) -> Result<Vec<String>, duckdb::Error> {
    let root = Path::new("F:/A-data/parquet_v2/1min");
    let mut months: Vec<String> = Vec::new();
    if let Ok(rd) = root.read_dir() {
        for e in rd.flatten() {
            let n = e.file_name().to_string_lossy().to_string();
            let b = n.as_bytes();
            if n.len() == 7
                && b[4] == b'-'
                && n[..4].chars().all(|c| c.is_ascii_digit())
                && n[5..7].chars().all(|c| c.is_ascii_digit())
            {
                months.push(n);
            }
        }
    }
    months.sort();
    let recent: Vec<String> = months.iter().rev().take(months_back).cloned().collect();
    let mut fact_days: Vec<String> = Vec::new();
    for ym in &recent {
        let dir = root.join(ym);
        if dir.join("data.parquet").exists() {
            continue; // 归档月:月包行数已过 archive-month 校验,不参与文件级对账
        }
        if let Ok(rd) = dir.read_dir() {
            for e in rd.flatten() {
                let stem = e
                    .path()
                    .file_stem()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_string();
                let b = stem.as_bytes();
                if stem.len() == 10 && b[4] == b'-' && b[7] == b'-' && stem.starts_with(ym.as_str())
                {
                    fact_days.push(stem);
                }
            }
        }
    }
    if fact_days.is_empty() {
        return Ok(Vec::new());
    }
    let lo_date = format!("{}-01", recent.iter().min().cloned().unwrap_or_default());
    let mut logged: Vec<String> = Vec::new();
    {
        let mut stmt = conn.prepare(
            "SELECT CAST(trade_date AS VARCHAR) FROM import_log \
             WHERE freq='1min' AND trade_date >= CAST(? AS DATE)",
        )?;
        let rows = stmt.query_map([&lo_date], |r| r.get::<_, String>(0))?;
        for r in rows {
            logged.push(r?);
        }
    }
    fact_days.retain(|d| !logged.contains(d));
    Ok(fact_days)
}

/// 业务层:DuckLake(catalog=SQLite,数据=parquet)import_log(1min)
fn sec_biz(basis_fact: Option<&str>) -> Section {
    let name = "biz_1min";
    let conn = match (|| -> Result<Connection, duckdb::Error> {
        let c = Connection::open_in_memory()?;
        c.execute("SET autoinstall_known_extensions = false", [])?;
        c.execute("SET autoload_known_extensions = false", [])?;
        c.execute("LOAD ducklake", [])?;
        c.execute("LOAD sqlite", [])?;
        c.execute(
            "ATTACH 'ducklake:sqlite:F:/A-data/ducklake/catalog.db' AS dkl \
             (DATA_PATH 'F:/A-data/ducklake/data', READ_ONLY)",
            [],
        )?;
        c.execute("USE dkl", [])?;
        Ok(c)
    })() {
        Ok(c) => c,
        Err(e) if is_lock_err(&e) => {
            return Section {
                name,
                st: St::Busy,
                latest: String::new(),
                note: "业务库被占用(日更写入中?)".into(),
                detail: json!(null),
            };
        }
        Err(e) if is_missing_err(&e) => {
            return Section {
                name,
                st: St::Missing,
                latest: String::new(),
                note: "业务库文件不存在".into(),
                detail: json!(null),
            };
        }
        Err(e) => {
            return Section {
                name,
                st: St::Unknown,
                latest: String::new(),
                note: format!("打开失败: {e}"),
                detail: json!(null),
            };
        }
    };
    let (days, mx, rows) = match log_stat(&conn, "1min") {
        Ok(v) => v,
        Err(e) => {
            return Section {
                name,
                st: St::Unknown,
                latest: String::new(),
                note: format!("查询失败: {e}"),
                detail: json!(null),
            };
        }
    };
    let latest = mx.unwrap_or_default();
    let (mut st, mut note) = if latest.is_empty() {
        (St::Missing, "import_log 无 1min 记录".to_string())
    } else {
        let (s, n) = cmp_status(&latest, basis_fact);
        (
            s,
            if n.is_empty() {
                format!("import_log 1min:{days} 日,最新日 {rows} 行")
            } else {
                n
            },
        )
    };
    let mut missing_days: Vec<String> = Vec::new();
    if !latest.is_empty() {
        missing_days = fact_missing_days(&conn, 2).unwrap_or_default();
    }
    if !missing_days.is_empty() {
        st = St::Stale;
        note.push_str(&format!(
            ";事实层有而业务层缺 {} 日:{}(build-biz --auto 可自愈)",
            missing_days.len(),
            missing_days
                .iter()
                .take(5)
                .cloned()
                .collect::<Vec<_>>()
                .join(",")
        ));
    }
    Section {
        name,
        st,
        latest: latest.clone(),
        note,
        detail: json!({"days": days, "latest_day": latest, "latest_rows": rows,
                       "missing_days": missing_days}),
    }
}

/// 指标库:ducklake_ind（2026-09-29 由 indicators.duckdb 迁入）ind_log 逐 freq(基准=业务层 1min 最新日)
fn sec_ind(basis_biz: Option<&str>) -> Section {
    let name = "indicators";
    let conn = match crate::lake_ro_open("ind", "ind") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "指标库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("指标库(lake)不存在或未迁移: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let rows: Vec<(String, i64, Option<String>)> = match conn
        .prepare("SELECT freq, COUNT(*), CAST(MAX(trade_date) AS VARCHAR) FROM ind.ind_log GROUP BY freq ORDER BY freq")
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
                .map(|it| it.filter_map(|x| x.ok()).collect())
        }) {
        Ok(v) => v,
        Err(e) => {
            return Section {
                name,
                st: St::Unknown,
                latest: String::new(),
                note: format!("查询失败: {e}"),
                detail: json!(null),
            };
        }
    };
    if rows.is_empty() {
        return Section {
            name,
            st: St::Missing,
            latest: String::new(),
            note: "ind_log 无记录".into(),
            detail: json!(null),
        };
    }
    let mut per = serde_json::Map::new();
    let mut latest = String::new();
    let mut note = String::new();
    let mut st = St::Ok;
    for (freq, days, mx) in &rows {
        let d = mx.clone().unwrap_or_default();
        per.insert(freq.clone(), json!({"days": days, "latest_day": d}));
        if !note.is_empty() {
            note.push_str(", ");
        }
        note.push_str(&format!("{freq}={d}({days} 日)"));
        if d.as_str() > latest.as_str() {
            latest = d.clone();
        }
        if let Some(b) = basis_biz
            && !d.is_empty()
            && d.as_str() < b
        {
            st = St::Stale;
            note.push_str(&format!(" ← {freq} 落后业务层 {b}"));
        }
    }
    Section {
        name,
        st,
        latest,
        note,
        detail: Value::Object(
            per.into_iter()
                .fold(serde_json::Map::new(), |mut m, (k, v)| {
                    m.insert(k, v);
                    m
                }),
        ),
    }
}

/// 指数库:ducklake_idx(2026-09-29 由 index.duckdb 迁入)import_log(基准=事实层)
fn sec_index(basis_fact: Option<&str>) -> Section {
    let name = "index_db";
    let conn = match crate::lake_ro_open("idx", "idx") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "指数库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("指数库(lake)不存在或未迁移: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let (days, mx): (i64, Option<String>) = match conn.query_row(
        "SELECT COUNT(*), CAST(MAX(trade_date) AS VARCHAR) FROM idx.import_log",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    ) {
        Ok(v) => v,
        Err(e) => {
            return Section {
                name,
                st: St::Unknown,
                latest: String::new(),
                note: format!("查询失败: {e}"),
                detail: json!(null),
            };
        }
    };
    let n_idx: i64 = conn
        .query_row("SELECT COUNT(*) FROM idx.index_universe", [], |r| r.get(0))
        .unwrap_or(0);
    let latest = mx.unwrap_or_default();
    let (st, note) = if latest.is_empty() {
        (St::Missing, "import_log 无记录".to_string())
    } else {
        let (s, n) = cmp_status(&latest, basis_fact);
        (
            s,
            if n.is_empty() {
                format!("指数日线:{n_idx} 只,{days} 日")
            } else {
                n
            },
        )
    };
    Section {
        name,
        st,
        latest: latest.clone(),
        note,
        detail: json!({"indices": n_idx, "days": days, "latest_day": latest}),
    }
}

/// 财务库:ducklake_fin(2026-09-29 由 financial.duckdb 迁入;fin_import_log 状态计数 + src_gpcw 最新期)
fn sec_finance() -> Section {
    let name = "finance";
    let conn = match crate::lake_ro_open("fin", "fin2") {
        Ok(c) => c,
        Err(e) => {
            let msg = e.to_string();
            let (st, note) = if is_lock_msg(&msg) {
                (St::Busy, "财务库被占用(写入中?)".to_string())
            } else if is_missing_msg(&msg) {
                (St::Missing, format!("财务库(lake)不存在或未迁移: {msg}"))
            } else {
                (St::Unknown, format!("打开失败: {msg}"))
            };
            return Section {
                name,
                st,
                latest: String::new(),
                note,
                detail: json!(null),
            };
        }
    };
    let mut status_cnt = serde_json::Map::new();
    let mut status_txt = String::new();
    let mut fail_n = 0i64;
    if let Ok(rows) = conn
        .prepare("SELECT status, COUNT(*) FROM fin2.fin_import_log GROUP BY status ORDER BY status")
        .and_then(|mut s| {
            s.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))
                .map(|it| it.filter_map(|x| x.ok()).collect::<Vec<_>>())
        })
    {
        for (k, v) in rows {
            if k == "fail" {
                fail_n = v;
            }
            if !status_txt.is_empty() {
                status_txt.push(' ');
            }
            status_txt.push_str(&format!("{k}={v}"));
            status_cnt.insert(k, json!(v));
        }
    }
    let period: Option<i64> = conn
        .query_row(
            "SELECT CAST(MAX(report_date) AS BIGINT) FROM fin2.src_gpcw",
            [],
            |r| r.get(0),
        )
        .ok();
    let latest = period.map(|p| p.to_string()).unwrap_or_default();
    let (st, note) = if fail_n > 0 {
        (
            St::Stale,
            format!("src_gpcw 最新期 {latest};fin_import_log 有 {fail_n} 个 fail 待补漏"),
        )
    } else {
        (
            St::Ok,
            format!("src_gpcw 最新期 {latest};导入状态 {status_txt}"),
        )
    };
    Section {
        name,
        st,
        latest,
        note,
        detail: json!({"latest_period": period, "import_status": status_cnt}),
    }
}

/// 加密域（2026-10-02 新增，第 8 节）：`ducklake_crypto` 各表水位。
///
/// ⚠️ **本节的判定结果不计入 status 的 stale/missing**（与 `finance` 同待遇：
/// 「独立节奏，只报不判」）。理由：加密 7×24、与 A 股交易日历**正交**，
/// 且它的日更由 `scripts\v2\落地\加密日更.py` 独立驱动 ——
/// 若把它计入判据，加密数据没更新会让**整条 A 股日更链路**的 `status` 退出 1，
/// 两个域的故障域就串了。本节只把"加密那边什么样"如实摆出来，决策留给调用方。
fn sec_crypto() -> Section {
    let name = "crypto";
    let conn = match crate::lake_ro_open("crypto", "crypto") {
        Ok(c) => c,
        Err(e) => {
            return Section {
                name,
                st: St::Missing,
                latest: String::new(),
                note: format!("crypto 库不可用（{}）", short(&e.to_string())),
                detail: json!(null),
            };
        }
    };
    let _ = conn.execute("USE crypto", []);
    let tables: [(&str, &str); 4] = [
        ("funding", "funding_time"),
        ("open_interest", "ts"),
        ("long_short", "ts"),
        ("taker_ratio", "ts"),
    ];
    let mut det = serde_json::Map::new();
    let mut latest_all: Option<String> = None;
    let mut worst_lag = 0.0f64;
    let mut total = 0i64;
    // 🔴 **kline 逐 freq 报**（2026-10-02 交付评估 B3）：原先只报一行、取**全 freq** 的
    // `max(ts)` ⇒ 1h 停更（实测停在建库日、700+ 天）时 1d 的当日 bar 仍在推进，
    // 这一节照报 ok —— 而 `bars="crypto:1h"` 正是技能推荐的默认回测粒度。
    // 基准取 **1m**（日更主力，最能代表"日更跑没跑"）。
    for f in ["1m", "1h", "1d"] {
        let n: i64 = conn
            .query_row(
                &format!("SELECT count(*) FROM kline WHERE freq='{f}'"),
                [],
                |r| r.get(0),
            )
            .unwrap_or(0);
        let latest: Option<String> = conn
            .query_row(
                &format!("SELECT CAST(max(ts) AS VARCHAR) FROM kline WHERE freq='{f}'"),
                [],
                |r| r.get(0),
            )
            .ok()
            .flatten();
        total += n;
        det.insert(format!("kline:{f}"), json!({"rows": n, "latest": latest}));
        if f == "1m"
            && let Some(l) = &latest
        {
            latest_all = Some(l.clone());
        }
    }
    for (tab, tcol) in tables {
        let n: i64 = conn
            .query_row(&format!("SELECT count(*) FROM {tab}"), [], |r| r.get(0))
            .unwrap_or(0);
        let latest: Option<String> = conn
            .query_row(
                &format!("SELECT CAST(max({tcol}) AS VARCHAR) FROM {tab}"),
                [],
                |r| r.get(0),
            )
            .ok()
            .flatten();
        // 相对"库内 K 线最新时刻"而不是"现在"—— 与 status 的既有基准口径一致
        // （基准=链条起点，不用"今天"；非交易时段用 now 会误报）
        total += n;
        det.insert(tab.to_string(), json!({"rows": n, "latest": latest}));
    }
    if let Some(base) = &latest_all {
        // kline 各 freq 相对 1m 的滞后（B3）：1h/1d 停更时这一条会把它顶出来
        for f in ["1h", "1d"] {
            let lag: Option<f64> = conn
                .query_row(
                    &format!(
                        "SELECT date_diff('minute', max(ts), CAST(? AS TIMESTAMP)) / 60.0 \
                         FROM kline WHERE freq='{f}'"
                    ),
                    [base],
                    |r| r.get(0),
                )
                .ok()
                .flatten();
            if let Some(h) = lag {
                worst_lag = worst_lag.max(h);
            }
        }
        for (tab, tcol) in tables {
            let lag: Option<f64> = conn
                .query_row(
                    &format!(
                        "SELECT date_diff('minute', max({tcol}), CAST(? AS TIMESTAMP)) / 60.0 \
                         FROM {tab}"
                    ),
                    [base],
                    |r| r.get(0),
                )
                .ok()
                .flatten();
            if let Some(h) = lag {
                // ⚠️ 不要按"数据自身粒度"给各表调阈值（2026-10-02 修正）：整条加密链由
                // **同一次日更**写入，各表与 kline 的滞后本就该一致。此前对 funding 减 8h
                // （理由"它每 8h 才结算一次"）是**把"数据产生节奏"错当成"我们拉取它的节奏"**
                // —— 日更一跑，funding 和 kline 一起刷新，没有谁该落后 8 小时。
                worst_lag = worst_lag.max(h);
            }
        }
    }
    let (st, note) = match &latest_all {
        None => (
            St::Missing,
            "kline 为空 —— 尚未落地（跑 scripts/v2/落地/加密日更.py）".to_string(),
        ),
        Some(l) => {
            let n_sym: i64 = conn
                .query_row("SELECT count(DISTINCT symbol) FROM kline", [], |r| r.get(0))
                .unwrap_or(0);
            // 阈值 = **更新节奏**，不是数据粒度（2026-10-02 修正）：加密在日更序列里是
            // ⑥b 每日一步，用 3h 这种"连续行情"的尺子量，刚跑完日更就会报 stale ——
            // 长期误报会训练人忽略告警。与 `crypto status` 的 DEFAULT_CADENCE_H 同值。
            let (st, lag_txt) = if worst_lag > 26.0 {
                (St::Stale, format!("{worst_lag:.1} 小时（超 26h 节奏）"))
            } else {
                (St::Ok, format!("{worst_lag:.1} 小时（节奏 26h 内）"))
            };
            (
                st,
                format!(
                    "{n_sym} 标的 / {total} 行；K 线最新 {l}；最大滞后 {lag_txt}\
                     （UTC 口径，只报不判）"
                ),
            )
        }
    };
    Section {
        name,
        st,
        // 人读表格的 latest 列宽是 16（`{:<16}`，全项目固定格式，**不为加密单独放宽** ——
        // 改格式会动到 A 股各行的既有间距）。故这里裁到"分"精度：16 字符正好填满；
        // 秒级精度在 detail.tables 里保留，机器侧不丢信息。
        latest: latest_all
            .map(|l| l.chars().take(16).collect())
            .unwrap_or_default(),
        note,
        detail: json!({"tables": det, "worst_lag_hours": worst_lag, "rows_total": total}),
    }
}

/// 错误串截断（note 里放完整堆栈会把表格撑爆）
fn short(s: &str) -> String {
    s.chars().take(80).collect()
}

/// _state 汇读:通道健康.json + v2_health.json(只读文件,不碰网络)
fn sec_state() -> (Section, Section) {
    let ch_path = "F:/A-data/_state/分钟/通道健康.json";
    let channel = match std::fs::read_to_string(ch_path) {
        Err(_) => Section {
            name: "channel",
            st: St::Missing,
            latest: String::new(),
            note: "通道健康.json 不存在(通道巡检未跑?)".into(),
            detail: json!(null),
        },
        Ok(s) => match serde_json::from_str::<Value>(&s) {
            Err(e) => Section {
                name: "channel",
                st: St::Unknown,
                latest: String::new(),
                note: format!("解析失败: {e}"),
                detail: json!(null),
            },
            Ok(v) => {
                let meta = &v["_meta"];
                let alive = meta["primary_alive"].as_bool().unwrap_or(false);
                let checked = meta["checked_at"].as_str().unwrap_or("").to_string();
                let probes: Vec<String> = v
                    .as_object()
                    .map(|o| {
                        o.keys()
                            .filter(|k| k.as_str() != "_meta")
                            .cloned()
                            .collect()
                    })
                    .unwrap_or_default();
                let alive_n = v
                    .as_object()
                    .map(|o| {
                        o.iter()
                            .filter(|(k, x)| {
                                k.as_str() != "_meta" && x["ok"].as_bool() == Some(true)
                            })
                            .count()
                    })
                    .unwrap_or(0);
                Section {
                    name: "channel",
                    st: if alive { St::Ok } else { St::Stale },
                    latest: checked,
                    note: format!(
                        "主通道{};探活 {}/{}",
                        if alive { "存活" } else { "失活" },
                        alive_n,
                        probes.len()
                    ),
                    detail: v,
                }
            }
        },
    };
    let h_path = "F:/A-data/_state/v2_health.json";
    let health = match std::fs::read_to_string(h_path) {
        Err(_) => Section {
            name: "v2_health",
            st: St::Missing,
            latest: String::new(),
            note: "v2_health.json 不存在(健康检查未跑?)".into(),
            detail: json!(null),
        },
        Ok(s) => match serde_json::from_str::<Value>(&s) {
            Err(e) => Section {
                name: "v2_health",
                st: St::Unknown,
                latest: String::new(),
                note: format!("解析失败: {e}"),
                detail: json!(null),
            },
            Ok(v) => {
                let status = v["status"].as_str().unwrap_or("?").to_string();
                let time = v["time"].as_str().unwrap_or("").to_string();
                let warns = v["warns"].as_array().map(|a| a.len()).unwrap_or(0);
                let fails = v["fails"].as_array().map(|a| a.len()).unwrap_or(0);
                Section {
                    name: "v2_health",
                    st: if status == "FAIL" { St::Stale } else { St::Ok },
                    latest: time,
                    note: format!("健康检查 {status}(warn {warns} / fail {fails})"),
                    detail: json!({"status": status, "warns": warns, "fails": fails}),
                }
            }
        },
    };
    (channel, health)
}

pub fn cmd_status(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut as_json = false;
    for a in args {
        match a.as_str() {
            "--json" => as_json = true,
            other => return Err(format!("bad_args: status 未知参数 {other}").into()),
        }
    }
    let t0 = std::time::Instant::now();
    let fact = sec_fact();
    let basis_fact = if fact.latest.len() == 10 && fact.st == St::Ok {
        Some(fact.latest.clone())
    } else {
        None
    };
    let biz = sec_biz(basis_fact.as_deref());
    let basis_biz = if biz.latest.len() == 10 && biz.st == St::Ok {
        Some(biz.latest.clone())
    } else {
        None
    };
    let ind = sec_ind(basis_biz.as_deref());
    let index = sec_index(basis_fact.as_deref());
    let finance = sec_finance();
    let crypto = sec_crypto();
    let (channel, health) = sec_state();
    let sections = vec![fact, biz, ind, index, finance, crypto, channel, health];
    // 判据只统计 A 股链路 + 通道/健康；`crypto` 与 `finance` 一样是**独立节奏，只报不判**
    // （加密 7×24 且由独立脚本驱动，把它算进来会让两个域的故障域串在一起）
    const NOT_JUDGED: [&str; 2] = ["finance", "crypto"];
    let (mut n_stale, mut n_missing, mut n_busy) = (0, 0, 0);
    for s in &sections {
        if NOT_JUDGED.contains(&s.name) {
            continue;
        }
        match s.st {
            St::Stale => n_stale += 1,
            St::Missing => n_missing += 1,
            St::Busy => n_busy += 1,
            _ => {}
        }
    }
    out(&format!(
        "[status] 全链路数据新鲜度(基准:事实层 {}){}",
        sections[0].latest,
        if n_busy > 0 {
            format!(";{n_busy} 库被占用(busy 不计失败)")
        } else {
            String::new()
        }
    ));
    for s in &sections {
        out(&format!(
            "  {:<11} {} {:<16} {}",
            s.name,
            s.st.mark(),
            s.latest,
            s.note
        ));
    }
    let verdict = if n_stale + n_missing > 0 {
        format!("FAIL:{n_stale} stale / {n_missing} missing")
    } else {
        "OK".to_string()
    };
    out(&format!(
        "  结论 {} 耗时 {:.1}s",
        verdict,
        t0.elapsed().as_secs_f64()
    ));
    if as_json {
        let data = json!({
            "basis": sections[0].latest,
            "sections": sections.iter().map(|s| s.to_json()).collect::<Vec<_>>(),
            "summary": {"stale": n_stale, "missing": n_missing, "busy": n_busy},
        });
        println!("{}", emit::ok("status", &data));
    }
    if n_stale + n_missing > 0 {
        std::process::exit(1);
    }
    Ok(())
}
