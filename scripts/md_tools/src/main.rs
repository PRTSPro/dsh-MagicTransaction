#![allow(linker_messages)] // MSVC link.exe stdout noise
mod emit;
mod ind;
mod status;

use duckdb::Connection;
use serde_json::json;
use std::io::Write;
use std::path::Path;

pub(crate) fn out(s: &str) {
    let mut f = std::io::stderr().lock();
    writeln!(f, "{}", s).unwrap();
    f.flush().unwrap();
}

fn ts() -> String {
    let d = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap();
    format!("[{}.{:03}s]", d.as_secs(), d.subsec_millis())
}

/// 带值参数取值：缺值即用法错误（bad_args → 退出码 2），不再静默用默认
pub(crate) fn take_val(
    args: &[String],
    i: usize,
    name: &str,
) -> Result<String, Box<dyn std::error::Error>> {
    args.get(i)
        .cloned()
        .ok_or_else(|| format!("bad_args: {name} 缺少值").into())
}

/// 错误分类：bad_args: → 用法错误(2)；rejected: → 业务失败(1)；库锁 → 业务失败(1)；其余 → 内部错误(3)
fn classify(msg: &str) -> (&'static str, u8) {
    if msg.starts_with("bad_args:") {
        ("bad_args", 2)
    } else if msg.starts_with("rejected:") {
        ("rejected", 1)
    } else {
        let low = msg.to_ascii_lowercase();
        if msg.contains("另一个程序") || low.contains("lock") {
            ("db_locked", 1)
        } else {
            ("error", 3)
        }
    }
}

fn usage_text() -> String {
    "usage: md_tools <build-biz | build-ind | query-ind | archive-month | status> [...]
  build-biz     --full | --date YYYYMMDD [--force] [--db DB] [--raw DIR] [--fac GLOB] [--json]
  build-ind     --full | --date D | --start D --end D [--freq day|30min|15min|5min|1min]
                [--codes A,B] [--warmup N] [--out DB] [--biz DB] [--force] [--dry-run] [--json]
  query-ind     --date D | --start D --end D [--freq ...] [--codes A,B] [--warmup N]
                [--out FILE.parquet|.duckdb|.csv] [--biz DB] [--json]  (--json 须配 --out)
  archive-month --ym YYYY-MM [--raw DIR] [--dry-run] [--json]
  status        [--json]  全链路数据新鲜度（只读，秒级）
退出码：0 成功 / 1 业务失败 / 2 用法错误 / 3 内部错误；--json 走 envelope schema=1（stdout）"
        .into()
}

/// T0 历史迁移:按标的 5841 个 parquet → 月分区 + 当月按日
/// 参数:--limit N(试跑,只取前 N 个标的) --out DIR --work DB
fn raw_src(paths: &[String]) -> String {
    if paths.len() == 1 {
        format!("read_parquet('{}')", paths[0])
    } else {
        let list = paths
            .iter()
            .map(|p| format!("'{p}'"))
            .collect::<Vec<_>>()
            .join(", ");
        format!("read_parquet([{list}])")
    }
}

/// 扫描事实层目录 → [(YYYY-MM, 表表达式)]
/// 历史月 = <月>/data.parquet;当前月 = <月>/<日>.parquet 列表
fn raw_months(root: &str) -> Result<Vec<(String, String)>, Box<dyn std::error::Error>> {
    let mut res: Vec<(String, String)> = Vec::new();
    let mut dirs: Vec<std::path::PathBuf> = std::fs::read_dir(root)?
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| p.is_dir())
        .collect();
    dirs.sort();
    for d in dirs {
        let name = d
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .to_string();
        if name.len() != 7 || !name.as_bytes()[4].eq(&b'-') {
            continue; // 只认 YYYY-MM
        }
        let mf = d.join("data.parquet");
        if mf.exists() {
            res.push((name, raw_src(&[mf.to_string_lossy().replace('\\', "/")])));
        } else {
            let mut days: Vec<std::path::PathBuf> = std::fs::read_dir(&d)?
                .filter_map(|e| e.ok())
                .map(|e| e.path())
                .filter(|p| p.extension().map(|x| x == "parquet").unwrap_or(false))
                .collect();
            days.sort();
            if days.is_empty() {
                continue;
            }
            let paths: Vec<String> = days
                .iter()
                .map(|p| p.to_string_lossy().replace('\\', "/"))
                .collect();
            res.push((name, raw_src(&paths)));
        }
    }
    Ok(res)
}

fn cmd_build_biz(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut db = String::from("F:/A-data/minute_v2.duckdb");
    let mut raw = String::from("F:/A-data/parquet_v2/1min"); // 事实层目录(按月/按日)
    let mut fac = String::from("F:/A-data/parquet_v2/adj_factor/*.parquet");
    let mut full = false;
    let mut date = String::new();
    let mut force = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--db" => {
                i += 1;
                db = take_val(args, i, "--db")?;
            }
            "--raw" => {
                i += 1;
                raw = take_val(args, i, "--raw")?;
            }
            "--fac" => {
                i += 1;
                fac = take_val(args, i, "--fac")?;
            }
            "--full" => full = true,
            "--date" => {
                i += 1;
                date = take_val(args, i, "--date")?;
            }
            "--force" => force = true,
            "--json" => as_json = true,
            other => return Err(format!("bad_args: build-biz 未知参数 {other}").into()),
        }
        i += 1;
    }
    if force && (full || date.is_empty()) {
        return Err("bad_args: --force 仅配合 --date 使用(重拉已入库日的重导)".into());
    }
    out(&format!(
        "[build-biz] db={db} full={full} date={date} force={force}"
    ));

    let conn = Connection::open(&db)?;
    conn.execute("SET threads=6", [])?;
    conn.execute("SET memory_limit='10GB'", [])?;
    conn.execute("SET temp_directory='D:/_duckdb_tmp'", [])?;

    conn.execute(
        "CREATE TABLE IF NOT EXISTS minute_1_adj (
            ts_code VARCHAR NOT NULL,
            trade_time TIMESTAMP NOT NULL,
            open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
            vol BIGINT, amount DOUBLE
        )",
        [],
    )?;
    conn.execute(
        "CREATE TABLE IF NOT EXISTS import_log (
            freq VARCHAR NOT NULL,
            trade_date DATE NOT NULL,
            rows BIGINT,
            imported_at TIMESTAMP,
            PRIMARY KEY (freq, trade_date)
        )",
        [],
    )?;
    conn.execute(
        &format!(
            "CREATE VIEW IF NOT EXISTS raw_1min AS SELECT * FROM read_parquet('{}')",
            raw
        ),
        [],
    )?;
    conn.execute(
        &format!(
            "CREATE VIEW IF NOT EXISTS raw_adj_factor AS SELECT * FROM read_parquet('{}')",
            fac
        ),
        [],
    )?;

    // 复权 SELECT 主体(join 键:因子 trade_date 是 'YYYYMMDD' 字符串,须 strptime)
    let select_sql = |src: &str| {
        format!(
            r#"SELECT m.ts_code, m.trade_time,
                  m.open * f.adj_factor, m.high * f.adj_factor,
                  m.low * f.adj_factor, m.close * f.adj_factor,
                  m.vol,
                  CASE WHEN m.amount IS NULL THEN 0.0
                       WHEN m.amount < 0 THEN 0.0
                       ELSE m.amount END
             FROM {src} m
             JOIN (SELECT ts_code,
                          CAST(strptime(trade_date, '%Y%m%d') AS DATE) AS d,
                          adj_factor
                     FROM read_parquet('{fac}')) f
               ON m.ts_code = f.ts_code AND CAST(m.trade_time AS DATE) = f.d
            WHERE m.open IS NOT NULL AND m.close IS NOT NULL"#,
            src = src,
            fac = fac
        )
    };

    if full {
        out(&format!(
            "{} [bootstrap] 逐月流式写入(无全局排序;每月一事务,完成即提交,可断点续传)",
            ts()
        ));
        let t0 = std::time::Instant::now();
        let months = raw_months(&raw)?;
        let mut total: i64 = 0;
        for (ym, src) in &months {
            let y = &ym[0..4];
            let m: u32 = ym[5..7].parse().unwrap_or(1);
            let (ny, nm) = if m == 12 {
                (y.parse::<u32>().unwrap_or(2026) + 1, 1)
            } else {
                (y.parse().unwrap_or(2026), m + 1)
            };
            let lo = format!("DATE '{ym}-01'");
            let hi = format!("DATE '{ny}-{nm:02}-01'");
            let done: i64 = conn.query_row(
                &format!("SELECT COUNT(*) FROM import_log WHERE freq='1min' AND trade_date >= {lo} AND trade_date < {hi}"),
                [], |r| r.get(0))?;
            if done > 0 {
                out(&format!("{} [skip] {} 已导入({} 个交易日)", ts(), ym, done));
                continue;
            }
            conn.execute("BEGIN TRANSACTION", [])?;
            conn.execute(&format!("INSERT INTO minute_1_adj {}", select_sql(src)), [])?;
            conn.execute(
                &format!(
                    "INSERT INTO import_log (freq, trade_date, rows, imported_at)
                 SELECT '1min', CAST(trade_time AS DATE), COUNT(*), now()
                   FROM minute_1_adj WHERE trade_time >= {lo} AND trade_time < {hi}
                  GROUP BY CAST(trade_time AS DATE)"
                ),
                [],
            )?;
            conn.execute("COMMIT", [])?;
            let n: i64 = conn.query_row(
                &format!("SELECT COALESCE(SUM(rows),0) FROM import_log WHERE trade_date >= {lo} AND trade_date < {hi}"),
                [], |r| r.get(0))?;
            total += n;
            out(&format!(
                "{} [{}] {} 行,累计 {} 行,耗时 {:.0}s",
                ts(),
                ym,
                n,
                total,
                t0.elapsed().as_secs_f64()
            ));
        }
        let n: i64 = conn.query_row("SELECT COUNT(*) FROM minute_1_adj", [], |r| r.get(0))?;
        let d: i64 = conn.query_row(
            "SELECT COUNT(DISTINCT CAST(trade_time AS DATE)) FROM minute_1_adj",
            [],
            |r| r.get(0),
        )?;
        let c: i64 = conn.query_row(
            "SELECT COUNT(DISTINCT ts_code) FROM minute_1_adj",
            [],
            |r| r.get(0),
        )?;
        out(&format!(
            "{} [bootstrap] 完成:{} 行 / {} 交易日 / {} 标的,耗时 {:.0}s",
            ts(),
            n,
            d,
            c,
            t0.elapsed().as_secs_f64()
        ));
        let raw_n: i64 = conn.query_row(
            &format!("SELECT COUNT(*) FROM read_parquet('{raw}/**/*.parquet')"),
            [],
            |r| r.get(0),
        )?;
        out(&format!(
            "{} [coverage] 事实层 {} → 业务层 {},差 {}(NULL占位 + 无因子标的)",
            ts(),
            raw_n,
            n,
            raw_n - n
        ));
        if as_json {
            let data = json!({
                "mode": "full", "months": months.len(), "rows": n,
                "trade_days": d, "stocks": c,
                "coverage": {"fact": raw_n, "biz": n, "delta": raw_n - n},
                "elapsed_ms": t0.elapsed().as_millis() as i64,
            });
            println!("{}", emit::ok("build-biz", &data));
        }
    } else if !date.is_empty() {
        if date.len() != 8 || !date.chars().all(|c| c.is_ascii_digit()) {
            return Err("bad_args: --date 须为 YYYYMMDD".into());
        }
        let (y, m, dd) = (&date[0..4], &date[4..6], &date[6..8]);
        let slice = format!("F:/A-data/parquet_v2/1min/{y}-{m}/{y}-{m}-{dd}.parquet");
        if !Path::new(&slice).exists() {
            return Err(format!("rejected: 日切片不存在: {}", slice).into());
        }
        let (done, log_rows): (i64, i64) = conn.query_row(
            &format!(
                "SELECT COUNT(*), COALESCE(MAX(rows),0) FROM import_log WHERE freq='1min' AND trade_date=DATE '{}-{}-{}'",
                y, m, dd
            ),
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )?;
        if done > 0 && !force {
            out(&format!(
                "{} {} 已导入过(import_log),跳过(--force 可重导)",
                ts(),
                date
            ));
            if as_json {
                let data = json!({
                    "mode": "date", "date": date, "skipped": true, "rows": log_rows,
                });
                println!("{}", emit::ok("build-biz", &data));
            }
            return Ok(());
        }
        let t0 = std::time::Instant::now();
        let src = raw_src(std::slice::from_ref(&slice));
        conn.execute("BEGIN TRANSACTION", [])?;
        if force && done > 0 {
            conn.execute(
                &format!(
                    "DELETE FROM minute_1_adj WHERE trade_time >= DATE '{}-{}-{}' \
                          AND trade_time < DATE '{}-{}-{}' + INTERVAL 1 DAY",
                    y, m, dd, y, m, dd
                ),
                [],
            )?;
            conn.execute(
                &format!(
                    "DELETE FROM import_log WHERE freq='1min' AND trade_date=DATE '{}-{}-{}'",
                    y, m, dd
                ),
                [],
            )?;
            out(&format!("{} [force] {} 已删旧数据后重导", ts(), date));
        }
        let n: i64 = conn.query_row(
            &format!("SELECT COUNT(*) FROM ({})", select_sql(&src)),
            [],
            |r| r.get(0),
        )?;
        conn.execute(
            &format!("INSERT INTO minute_1_adj {}", select_sql(&src)),
            [],
        )?;
        conn.execute(
            &format!(
                "INSERT INTO import_log VALUES ('1min', DATE '{}-{}-{}', {}, now())",
                y, m, dd, n
            ),
            [],
        )?;
        conn.execute("COMMIT", [])?;
        out(&format!(
            "{} [daily] {} 复权入库 {} 行,耗时 {:.1}s",
            ts(),
            date,
            n,
            t0.elapsed().as_secs_f64()
        ));
        if as_json {
            let data = json!({
                "mode": "date", "date": date, "forced": force && done > 0, "rows": n,
                "elapsed_ms": t0.elapsed().as_millis() as i64,
            });
            println!("{}", emit::ok("build-biz", &data));
        }
    } else {
        return Err("bad_args: 须指定 --full 或 --date YYYYMMDD".into());
    }
    Ok(())
}

/// M2 月归档:日切片 → 月文件(先写月文件、校验行数/量/区间、再删日文件)
/// 参数:--ym YYYY-MM(必填,拒绝当月) --raw DIR --dry-run
fn cmd_archive_month(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut raw = String::from("F:/A-data/parquet_v2/1min");
    let mut ym = String::new();
    let mut dry = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--raw" => {
                i += 1;
                raw = take_val(args, i, "--raw")?;
            }
            "--ym" => {
                i += 1;
                ym = take_val(args, i, "--ym")?;
            }
            "--dry-run" => dry = true,
            "--json" => as_json = true,
            other => return Err(format!("bad_args: archive-month 未知参数 {other}").into()),
        }
        i += 1;
    }
    if ym.len() != 7 || ym.as_bytes()[4] != b'-' {
        return Err("bad_args: --ym 须为 YYYY-MM".into());
    }
    let dir = Path::new(&raw).join(&ym);
    if !dir.is_dir() {
        return Err(format!("rejected: 月目录不存在: {}", dir.display()).into());
    }
    let target = dir.join("data.parquet");
    if target.exists() {
        return Err(format!("rejected: 已存在月文件,无需归档: {}", target.display()).into());
    }
    let mut days: Vec<String> = Vec::new();
    for e in std::fs::read_dir(&dir)? {
        let p = e?.path();
        if p.extension().and_then(|x| x.to_str()) != Some("parquet") {
            continue;
        }
        let stem = p
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_string();
        let b = stem.as_bytes();
        if b.len() == 10 && b[4] == b'-' && b[7] == b'-' && stem.starts_with(&ym) {
            days.push(p.to_string_lossy().replace('\\', "/"));
        }
    }
    days.sort();
    if days.is_empty() {
        return Err(format!("rejected: {ym} 无日文件").into());
    }
    let conn = Connection::open_in_memory()?;
    conn.execute("SET threads=6", [])?;
    conn.execute("SET memory_limit='10GB'", [])?;
    conn.execute("SET temp_directory='F:/A-data/_tmp'", [])?;
    let cur: String = conn.query_row("SELECT strftime(now(), '%Y-%m')", [], |r| r.get(0))?;
    if ym == cur && !dry {
        return Err(
            format!("rejected: {ym} 是当月,日更仍在写入,拒绝归档(次月首日后再执行)").into(),
        );
    }
    let list = format!(
        "[{}]",
        days.iter()
            .map(|p| format!("'{p}'"))
            .collect::<Vec<_>>()
            .join(",")
    );
    let q = "SELECT COUNT(*), COALESCE(SUM(vol),0), CAST(MIN(trade_time) AS VARCHAR), \
             CAST(MAX(trade_time) AS VARCHAR)";
    let (n_src, v_src, t0, t1): (i64, f64, String, String) =
        conn.query_row(&format!("{q} FROM read_parquet({list})"), [], |r| {
            Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))
        })?;
    out(&format!(
        "[archive] {}: {} 个日文件 / {} 行 / {} ~ {}",
        ym,
        days.len(),
        n_src,
        &t0[..10],
        &t1[..10]
    ));
    if dry {
        out(&format!(
            "[dry-run] 将写出 {} 并删除 {} 个日文件",
            target.display(),
            days.len()
        ));
        if as_json {
            let data = json!({
                "ym": ym, "dry_run": true, "files": days.len(), "rows": n_src,
            });
            println!("{}", emit::ok("archive-month", &data));
        }
        return Ok(());
    }
    let tmp = format!("{}.tmp", target.to_string_lossy()).replace('\\', "/");
    let _ = std::fs::remove_file(&tmp);
    conn.execute(
        &format!(
            "COPY (SELECT * FROM read_parquet({list}) ORDER BY ts_code, trade_time) \
             TO '{tmp}' (FORMAT PARQUET, COMPRESSION SNAPPY)"
        ),
        [],
    )?;
    let (n_dst, v_dst, t0d, t1d): (i64, f64, String, String) =
        conn.query_row(&format!("{q} FROM read_parquet('{tmp}')"), [], |r| {
            Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))
        })?;
    if n_dst != n_src || (v_dst - v_src).abs() > 1e-6 || t0d != t0 || t1d != t1 {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!(
            "rejected: 归档校验失败(行 {n_dst}/{n_src} / 量 {v_dst}/{v_src} / {t0d}~{t1d} vs {t0}~{t1}),临时文件已删"
        ).into());
    }
    std::fs::rename(&tmp, &target)?;
    let mut removed = 0usize;
    for p in &days {
        std::fs::remove_file(p)?;
        removed += 1;
    }
    out(&format!(
        "[archive] 完成: {} ({} 行) 已写入并校验, {} 个日文件已删",
        target.display(),
        n_dst,
        removed
    ));
    if as_json {
        let data = json!({
            "ym": ym, "dry_run": false, "files": days.len(), "rows": n_dst,
            "deleted": removed, "out": target.to_string_lossy(),
        });
        println!("{}", emit::ok("archive-month", &data));
    }
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let cmd = args.get(1).map(|s| s.as_str()).unwrap_or("").to_string();
    let rest: Vec<String> = args.iter().skip(2).cloned().collect();
    let as_json = rest.iter().any(|a| a == "--json");
    let r = match cmd.as_str() {
        "build-biz" => cmd_build_biz(&rest),
        "build-ind" => ind::cmd_build_ind(&rest),
        "query-ind" => ind::cmd_query_ind(&rest),
        "archive-month" => cmd_archive_month(&rest),
        "status" => status::cmd_status(&rest),
        "" | "help" | "--help" | "-h" => {
            out(&usage_text());
            Ok(())
        }
        _ => {
            out(&format!("bad_args: 未知子命令 {cmd}\n{}", usage_text()));
            if as_json {
                println!(
                    "{}",
                    emit::fail(&cmd, "bad_args", &format!("未知子命令 {cmd}"))
                );
            }
            std::process::exit(2);
        }
    };
    if let Err(e) = r {
        let msg = e.to_string();
        let (code, exit) = classify(&msg);
        out(&format!("ERROR: {msg}"));
        if as_json {
            println!("{}", emit::fail(&cmd, code, &msg));
        }
        std::process::exit(exit as i32);
    }
}
