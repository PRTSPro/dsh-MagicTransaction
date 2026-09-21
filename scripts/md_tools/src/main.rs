mod ind;

use duckdb::Connection;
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

/// T0 历史迁移:按标的 5841 个 parquet → 月分区 + 当月按日
/// 参数:--limit N(试跑,只取前 N 个标的) --out DIR --work DB
fn cmd_migrate_history(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut limit: usize = 0;
    let mut out_root = String::from("F:/A-data/parquet_v2/1min");
    let mut work_db =
        String::from("F:/A-data/工作区/架构迁移_20260917/md_tools/t0_work.duckdb");
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--limit" => {
                i += 1;
                limit = args.get(i).and_then(|s| s.parse().ok()).unwrap_or(0);
            }
            "--out" => {
                i += 1;
                out_root = args.get(i).cloned().unwrap_or_else(|| out_root.clone());
            }
            "--work" => {
                i += 1;
                work_db = args.get(i).cloned().unwrap_or_else(|| work_db.clone());
            }
            _ => {}
        }
        i += 1;
    }

    // 源文件集(试跑时取排序后的前 N 个)
    let src_glob = if limit > 0 {
        let mut files: Vec<String> = std::fs::read_dir("F:/A-data/parquet/1min")
            .expect("read dir")
            .filter_map(|e| e.ok())
            .map(|e| e.path().to_string_lossy().replace('\\', "/"))
            .filter(|p| p.ends_with(".parquet"))
            .collect();
        files.sort();
        files.truncate(limit);
        out(&format!(
            "[trial] {} files: {} … {}",
            files.len(),
            files.first().map(|s| s.as_str()).unwrap_or(""),
            files.last().map(|s| s.as_str()).unwrap_or("")
        ));
        format!(
            "[{}]",
            files.iter().map(|f| format!("'{}'", f)).collect::<Vec<_>>().join(",")
        )
    } else {
        "'F:/A-data/parquet/1min/?????????.parquet'".to_string()
    };

    std::fs::create_dir_all(&out_root)?;
    let conn = Connection::open(&work_db)?;
    conn.execute("SET threads=6", [])?;
    conn.execute("SET memory_limit='10GB'", [])?;
    conn.execute("SET temp_directory='F:/A-data/_tmp'", [])?;

    // ① 物化到临时表(幂等:表已存在则跳过,支持断点)
    let has: i64 = conn.query_row(
        "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name='src'",
        [],
        |r| r.get(0),
    )?;
    if has == 0 {
        out(&format!("{} [materialize] reading {}", ts(), src_glob));
        conn.execute(
            &format!(
                "CREATE TABLE src AS \
                 SELECT *, strftime(trade_time, '%Y-%m') AS ym \
                 FROM read_parquet({})",
                src_glob
            ),
            [],
        )?;
    }
    let total: i64 = conn.query_row("SELECT COUNT(*) FROM src", [], |r| r.get(0))?;
    out(&format!("{} [materialize] total {} rows", ts(), total));

    // ② 月份清单
    let mut stmt = conn.prepare("SELECT DISTINCT ym FROM src ORDER BY ym")?;
    let months: Vec<String> = stmt
        .query_map([], |r| r.get(0))?
        .collect::<std::result::Result<Vec<_>, _>>()?;
    drop(stmt);
    out(&format!(
        "[months] {} 个月({} ~ {})",
        months.len(),
        months.first().map(|s| s.as_str()).unwrap_or(""),
        months.last().map(|s| s.as_str()).unwrap_or("")
    ));

    // ③ 逐月导出(当月按日);导出后立即读回校验
    let current = "2026-09";
    let (mut done, mut skipped) = (0usize, 0usize);
    let mut sum_check: i64 = 0;
    for ym in &months {
        std::fs::create_dir_all(format!("{}/{}", out_root, ym))?;
        if ym.as_str() == current {
            let dsql = format!(
                "SELECT DISTINCT strftime(trade_time, '%Y-%m-%d') FROM src WHERE ym='{}' ORDER BY 1",
                ym
            );
            let mut stmt = conn.prepare(&dsql)?;
            let days: Vec<String> = stmt
                .query_map([], |r| r.get(0))?
                .collect::<std::result::Result<Vec<_>, _>>()?;
            drop(stmt);
            for d in &days {
                let f = format!("{}/{}/{}.parquet", out_root, ym, d);
                if Path::new(&f).exists() {
                    skipped += 1;
                    continue;
                }
                let n: i64 = conn.query_row(
                    &format!(
                        "SELECT COUNT(*) FROM src WHERE trade_time >= '{}' \
                         AND trade_time < '{}'::DATE + INTERVAL 1 DAY",
                        d, d
                    ),
                    [],
                    |r| r.get(0),
                )?;
                conn.execute(
                    &format!(
                        "COPY (SELECT * EXCLUDE (ym) FROM src WHERE trade_time >= '{}' \
                         AND trade_time < '{}'::DATE + INTERVAL 1 DAY) TO '{}' (FORMAT PARQUET)",
                        d, d, f
                    ),
                    [],
                )?;
                let back: i64 = conn.query_row(
                    &format!("SELECT COUNT(*) FROM read_parquet('{}')", f),
                    [],
                    |r| r.get(0),
                )?;
                if back != n {
                    return Err(format!("校验失败 {} 源 {} 读回 {}", d, n, back).into());
                }
                sum_check += back;
                out(&format!("[export-day] {} {} rows ✓", d, n));
                done += 1;
            }
        } else {
            let f = format!("{}/{}/data.parquet", out_root, ym);
            if Path::new(&f).exists() {
                skipped += 1;
                continue;
            }
            let n: i64 = conn.query_row(
                &format!("SELECT COUNT(*) FROM src WHERE ym='{}'", ym),
                [],
                |r| r.get(0),
            )?;
            conn.execute(
                &format!(
                    "COPY (SELECT * EXCLUDE (ym) FROM src WHERE ym='{}') TO '{}' (FORMAT PARQUET)",
                    ym, f
                ),
                [],
            )?;
            let back: i64 = conn.query_row(
                &format!("SELECT COUNT(*) FROM read_parquet('{}')", f),
                [],
                |r| r.get(0),
            )?;
            if back != n {
                return Err(format!("校验失败 {} 源 {} 读回 {}", ym, n, back).into());
            }
            sum_check += back;
            out(&format!("[export] {} {} rows ✓", ym, n));
            done += 1;
        }
    }

    out(&format!(
        "[done] 本轮导出 {} 个文件 / 跳过已有 {} / 逐月校验累计 {} 行 / 源总数 {} 行",
        done, skipped, sum_check, total
    ));
    if sum_check > 0 && sum_check != total {
        return Err(format!("总校验不一致:源 {} vs 导出 {}", total, sum_check).into());
    }
    out("MIGRATE DONE ✓");
    Ok(())
}

/// 并行导出(多进程):父进程取清单后立即释放锁,
/// spawn N 个子进程,各自以 READ_ONLY 打开临时库,写各自负责的月份文件
/// 前提:物化进程已退出(锁已释放);当月(2026-09)不在此处理
fn cmd_export_parallel(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut work_db =
        String::from("F:/A-data/工作区/架构迁移_20260917/md_tools/t0_work.duckdb");
    let mut out_root = String::from("F:/A-data/parquet_v2/1min");
    let mut jobs = 8usize;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--work" => {
                i += 1;
                work_db = args.get(i).cloned().unwrap_or_else(|| work_db.clone());
            }
            "--out" => {
                i += 1;
                out_root = args.get(i).cloned().unwrap_or_else(|| out_root.clone());
            }
            "--jobs" => {
                i += 1;
                jobs = args.get(i).and_then(|s| s.parse().ok()).unwrap_or(8);
            }
            _ => {}
        }
        i += 1;
    }
    out(&format!(
        "[export-parallel] jobs={} work={} out={}",
        jobs, work_db, out_root
    ));

    // 取清单后立刻 drop 连接释放文件锁
    let todo = {
        let conn = Connection::open(&work_db)?;
        let mut stmt = conn.prepare("SELECT DISTINCT ym FROM src ORDER BY ym")?;
        let months: Vec<String> = stmt
            .query_map([], |r| r.get(0))?
            .collect::<std::result::Result<Vec<_>, _>>()?;
        months
            .into_iter()
            .filter(|ym| ym.as_str() != "2026-09")
            .filter(|ym| {
                !Path::new(&format!("{}/{}/data.parquet", out_root, ym)).exists()
            })
            .collect::<Vec<_>>()
    };
    out(&format!("[todo] {} 个月待导出", todo.len()));
    if todo.is_empty() {
        out("EXPORT-PARALLEL DONE ✓ (nothing to do)");
        return Ok(());
    }

    let exe = std::env::current_exe()?;
    let logdir = Path::new(&work_db).parent().unwrap().to_path_buf();
    let per = todo.len().div_ceil(jobs);
    let mut children = Vec::new();
    for (ji, chunk) in todo.chunks(per).enumerate() {
        let yms = chunk.join(",");
        let lp = logdir.join(format!("export_w{}.txt", ji));
        let f = std::fs::File::create(&lp)?;
        let fe = f.try_clone()?;
        children.push((
            ji,
            std::process::Command::new(&exe)
                .args(["export-months", "--work", &work_db, "--out", &out_root, "--yms", &yms])
                .stdout(f)
                .stderr(fe)
                .spawn()?,
        ));
    }
    let mut fails = 0;
    for (ji, mut c) in children {
        let st = c.wait()?;
        if !st.success() {
            fails += 1;
            out(&format!("[w{}] FAILED(详见 export_w{}.txt)", ji, ji));
        }
    }
    if fails > 0 {
        return Err(format!("{} 个 worker 失败", fails).into());
    }
    out("EXPORT-PARALLEL DONE ✓");
    Ok(())
}

/// 单个 worker:READ_ONLY 打开临时库,导出分配的月份列表
fn cmd_export_months(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut work_db = String::new();
    let mut out_root = String::new();
    let mut yms: Vec<String> = Vec::new();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--work" => {
                i += 1;
                work_db = args.get(i).cloned().unwrap_or_default();
            }
            "--out" => {
                i += 1;
                out_root = args.get(i).cloned().unwrap_or_default();
            }
            "--yms" => {
                i += 1;
                yms = args
                    .get(i)
                    .cloned()
                    .unwrap_or_default()
                    .split(',')
                    .map(|s| s.to_string())
                    .collect();
            }
            _ => {}
        }
        i += 1;
    }
    let cfg = duckdb::Config::default()
        .access_mode(duckdb::AccessMode::ReadOnly)?
        .threads(1)?;
    let conn = duckdb::Connection::open_with_flags(&work_db, cfg)?;
    for ym in &yms {
        std::fs::create_dir_all(format!("{}/{}", out_root, ym))?;
        let f = format!("{}/{}/data.parquet", out_root, ym);
        if Path::new(&f).exists() {
            continue;
        }
        let n: i64 = conn.query_row(
            &format!("SELECT COUNT(*) FROM src WHERE ym='{}'", ym),
            [],
            |r| r.get(0),
        )?;
        conn.execute(
            &format!(
                "COPY (SELECT * EXCLUDE (ym) FROM src WHERE ym='{}') TO '{}' (FORMAT PARQUET)",
                ym, f
            ),
            [],
        )?;
        let back: i64 = conn.query_row(
            &format!("SELECT COUNT(*) FROM read_parquet('{}')", f),
            [],
            |r| r.get(0),
        )?;
        if back != n {
            return Err(format!("校验失败 {} 源 {} 读回 {}", ym, n, back).into());
        }
        out(&format!("[w] {} {} rows ✓", ym, n));
    }
    Ok(())
}

/// T4 复权计算:事实层原始 K 线 × 复权因子 → 后复权 → 业务层 minute_v2.duckdb
///
/// 清洗规则(2026-09-18 定稿):
///   R1 剔除 NULL 价占位行(停牌骨架,vol=0 且价 NULL)
///   R2 amount 负零/NULL 归零(源端浮点零 ≈ -1e-11)
///   R4 因子 inner join(无因子标的自然排除,差额在 coverage 中报告)
///
/// 模式:
///   --full          全量:逐月流式写入(不排序,每月一事务,可断点续传)
///   --date 20260917 按日增量:读当日日切片 → 复权 → 事务内 INSERT + import_log(幂等)
/// 拼 read_parquet 表表达式:单文件用字符串,多文件用列表
fn raw_src(paths: &[String]) -> String {
    if paths.len() == 1 {
        format!("read_parquet('{}')", paths[0])
    } else {
        let list = paths.iter().map(|p| format!("'{p}'"))
            .collect::<Vec<_>>().join(", ");
        format!("read_parquet([{list}])")
    }
}

/// 扫描事实层目录 → [(YYYY-MM, 表表达式)]
/// 历史月 = <月>/data.parquet;当前月 = <月>/<日>.parquet 列表
fn raw_months(root: &str) -> Result<Vec<(String, String)>, Box<dyn std::error::Error>> {
    let mut res: Vec<(String, String)> = Vec::new();
    let mut dirs: Vec<std::path::PathBuf> = std::fs::read_dir(root)?
        .filter_map(|e| e.ok()).map(|e| e.path())
        .filter(|p| p.is_dir()).collect();
    dirs.sort();
    for d in dirs {
        let name = d.file_name().unwrap_or_default().to_string_lossy().to_string();
        if name.len() != 7 || !name.as_bytes()[4].eq(&b'-') {
            continue;                                  // 只认 YYYY-MM
        }
        let mf = d.join("data.parquet");
        if mf.exists() {
            res.push((name, raw_src(&[mf.to_string_lossy().replace('\\', "/")])));
        } else {
            let mut days: Vec<std::path::PathBuf> = std::fs::read_dir(&d)?
                .filter_map(|e| e.ok()).map(|e| e.path())
                .filter(|p| p.extension().map(|x| x == "parquet").unwrap_or(false))
                .collect();
            days.sort();
            if days.is_empty() {
                continue;
            }
            let paths: Vec<String> = days.iter()
                .map(|p| p.to_string_lossy().replace('\\', "/")).collect();
            res.push((name, raw_src(&paths)));
        }
    }
    Ok(res)
}

fn cmd_build_biz(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut db = String::from("F:/A-data/minute_v2.duckdb");
    let mut raw = String::from("F:/A-data/parquet_v2/1min");   // 事实层目录(按月/按日)
    let mut fac = String::from("F:/A-data/parquet_v2/adj_factor/*.parquet");
    let mut full = false;
    let mut date = String::new();
    let mut force = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--db" => { i += 1; db = args.get(i).cloned().unwrap_or(db); }
            "--raw" => { i += 1; raw = args.get(i).cloned().unwrap_or(raw); }
            "--fac" => { i += 1; fac = args.get(i).cloned().unwrap_or(fac); }
            "--full" => full = true,
            "--date" => { i += 1; date = args.get(i).cloned().unwrap_or_default(); }
            "--force" => force = true,
            _ => {}
        }
        i += 1;
    }
    if force && (full || date.is_empty()) {
        return Err("--force 仅配合 --date 使用(重拉已入库日的重导)".into());
    }
    out(&format!("[build-biz] db={db} full={full} date={date} force={force}"));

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
        )", [])?;
    conn.execute(
        "CREATE TABLE IF NOT EXISTS import_log (
            freq VARCHAR NOT NULL,
            trade_date DATE NOT NULL,
            rows BIGINT,
            imported_at TIMESTAMP,
            PRIMARY KEY (freq, trade_date)
        )", [])?;
    conn.execute(
        &format!("CREATE VIEW IF NOT EXISTS raw_1min AS SELECT * FROM read_parquet('{}')", raw), [])?;
    conn.execute(
        &format!("CREATE VIEW IF NOT EXISTS raw_adj_factor AS SELECT * FROM read_parquet('{}')", fac), [])?;

    // 复权 SELECT 主体(join 键:因子 trade_date 是 'YYYYMMDD' 字符串,须 strptime)
    let select_sql = |src: &str| format!(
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
        src = src, fac = fac);

    if full {
        out(&format!("{} [bootstrap] 逐月流式写入(无全局排序;每月一事务,完成即提交,可断点续传)", ts()));
        let t0 = std::time::Instant::now();
        let months = raw_months(&raw)?;
        let mut total: i64 = 0;
        for (ym, src) in &months {
            let y = &ym[0..4];
            let m: u32 = ym[5..7].parse().unwrap_or(1);
            let (ny, nm) = if m == 12 { (y.parse::<u32>().unwrap_or(2026) + 1, 1) } else { (y.parse().unwrap_or(2026), m + 1) };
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
            conn.execute(&format!(
                "INSERT INTO import_log (freq, trade_date, rows, imported_at)
                 SELECT '1min', CAST(trade_time AS DATE), COUNT(*), now()
                   FROM minute_1_adj WHERE trade_time >= {lo} AND trade_time < {hi}
                  GROUP BY CAST(trade_time AS DATE)"), [])?;
            conn.execute("COMMIT", [])?;
            let n: i64 = conn.query_row(
                &format!("SELECT COALESCE(SUM(rows),0) FROM import_log WHERE trade_date >= {lo} AND trade_date < {hi}"),
                [], |r| r.get(0))?;
            total += n;
            out(&format!("{} [{}] {} 行,累计 {} 行,耗时 {:.0}s",
                         ts(), ym, n, total, t0.elapsed().as_secs_f64()));
        }
        let n: i64 = conn.query_row("SELECT COUNT(*) FROM minute_1_adj", [], |r| r.get(0))?;
        let d: i64 = conn.query_row("SELECT COUNT(DISTINCT CAST(trade_time AS DATE)) FROM minute_1_adj", [], |r| r.get(0))?;
        let c: i64 = conn.query_row("SELECT COUNT(DISTINCT ts_code) FROM minute_1_adj", [], |r| r.get(0))?;
        out(&format!("{} [bootstrap] 完成:{} 行 / {} 交易日 / {} 标的,耗时 {:.0}s",
                     ts(), n, d, c, t0.elapsed().as_secs_f64()));
        let raw_n: i64 = conn.query_row(
            &format!("SELECT COUNT(*) FROM read_parquet('{raw}/**/*.parquet')"), [], |r| r.get(0))?;
        out(&format!("{} [coverage] 事实层 {} → 业务层 {},差 {}(NULL占位 + 无因子标的)",
                     ts(), raw_n, n, raw_n - n));
    } else if !date.is_empty() {
        if date.len() != 8 || !date.chars().all(|c| c.is_ascii_digit()) {
            return Err("--date 须为 YYYYMMDD".into());
        }
        let (y, m, dd) = (&date[0..4], &date[4..6], &date[6..8]);
        let slice = format!("F:/A-data/parquet_v2/1min/{y}-{m}/{y}-{m}-{dd}.parquet");
        if !Path::new(&slice).exists() {
            return Err(format!("日切片不存在: {}", slice).into());
        }
        let done: i64 = conn.query_row(
            &format!("SELECT COUNT(*) FROM import_log WHERE freq='1min' AND trade_date=DATE '{}-{}-{}'", y, m, dd),
            [], |r| r.get(0))?;
        if done > 0 && !force {
            out(&format!("{} {} 已导入过(import_log),跳过(--force 可重导)", ts(), date));
            return Ok(());
        }
        let t0 = std::time::Instant::now();
        let src = raw_src(&[slice.clone()]);
        conn.execute("BEGIN TRANSACTION", [])?;
        if force && done > 0 {
            conn.execute(
                &format!("DELETE FROM minute_1_adj WHERE trade_time >= DATE '{}-{}-{}' \
                          AND trade_time < DATE '{}-{}-{}' + INTERVAL 1 DAY", y, m, dd, y, m, dd), [])?;
            conn.execute(
                &format!("DELETE FROM import_log WHERE freq='1min' AND trade_date=DATE '{}-{}-{}'", y, m, dd), [])?;
            out(&format!("{} [force] {} 已删旧数据后重导", ts(), date));
        }
        let n: i64 = conn.query_row(
            &format!("SELECT COUNT(*) FROM ({})", select_sql(&src)), [], |r| r.get(0))?;
        conn.execute(
            &format!("INSERT INTO minute_1_adj {}", select_sql(&src)), [])?;
        conn.execute(
            &format!("INSERT INTO import_log VALUES ('1min', DATE '{}-{}-{}', {}, now())", y, m, dd, n), [])?;
        conn.execute("COMMIT", [])?;
        out(&format!("{} [daily] {} 复权入库 {} 行,耗时 {:.1}s", ts(), date, n, t0.elapsed().as_secs_f64()));
    } else {
        return Err("须指定 --full 或 --date YYYYMMDD".into());
    }
    Ok(())
}

/// M2 月归档:日切片 → 月文件(先写月文件、校验行数/量/区间、再删日文件)
/// 参数:--ym YYYY-MM(必填,拒绝当月) --raw DIR --dry-run
fn cmd_archive_month(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut raw = String::from("F:/A-data/parquet_v2/1min");
    let mut ym = String::new();
    let mut dry = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--raw" => { i += 1; raw = args.get(i).cloned().unwrap_or(raw); }
            "--ym" => { i += 1; ym = args.get(i).cloned().unwrap_or_default(); }
            "--dry-run" => dry = true,
            _ => {}
        }
        i += 1;
    }
    if ym.len() != 7 || ym.as_bytes()[4] != b'-' {
        return Err("--ym 须为 YYYY-MM".into());
    }
    let dir = Path::new(&raw).join(&ym);
    if !dir.is_dir() {
        return Err(format!("月目录不存在: {}", dir.display()).into());
    }
    let target = dir.join("data.parquet");
    if target.exists() {
        return Err(format!("已存在月文件,无需归档: {}", target.display()).into());
    }
    let mut days: Vec<String> = Vec::new();
    for e in std::fs::read_dir(&dir)? {
        let p = e?.path();
        if p.extension().and_then(|x| x.to_str()) != Some("parquet") {
            continue;
        }
        let stem = p.file_stem().and_then(|s| s.to_str()).unwrap_or("").to_string();
        let b = stem.as_bytes();
        if b.len() == 10 && b[4] == b'-' && b[7] == b'-' && stem.starts_with(&ym) {
            days.push(p.to_string_lossy().replace('\\', "/"));
        }
    }
    days.sort();
    if days.is_empty() {
        return Err(format!("{} 无日文件", ym).into());
    }
    let conn = Connection::open_in_memory()?;
    conn.execute("SET threads=6", [])?;
    conn.execute("SET memory_limit='10GB'", [])?;
    conn.execute("SET temp_directory='F:/A-data/_tmp'", [])?;
    let cur: String = conn.query_row("SELECT strftime(now(), '%Y-%m')", [], |r| r.get(0))?;
    if ym == cur && !dry {
        return Err(format!("{ym} 是当月,日更仍在写入,拒绝归档(次月首日后再执行)").into());
    }
    let list = format!(
        "[{}]",
        days.iter().map(|p| format!("'{p}'")).collect::<Vec<_>>().join(",")
    );
    let q = "SELECT COUNT(*), COALESCE(SUM(vol),0), CAST(MIN(trade_time) AS VARCHAR), \
             CAST(MAX(trade_time) AS VARCHAR)";
    let (n_src, v_src, t0, t1): (i64, f64, String, String) =
        conn.query_row(&format!("{q} FROM read_parquet({list})"), [], |r| {
            Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))
        })?;
    out(&format!(
        "[archive] {}: {} 个日文件 / {} 行 / {} ~ {}",
        ym, days.len(), n_src, &t0[..10], &t1[..10]
    ));
    if dry {
        out(&format!("[dry-run] 将写出 {} 并删除 {} 个日文件", target.display(), days.len()));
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
            "归档校验失败(行 {n_dst}/{n_src} / 量 {v_dst}/{v_src} / {t0d}~{t1d} vs {t0}~{t1}),临时文件已删"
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
        target.display(), n_dst, removed
    ));
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let cmd = args.get(1).map(|s| s.as_str()).unwrap_or("");
    let rest: Vec<String> = args.iter().skip(2).cloned().collect();
    let r = match cmd {
        "migrate-history" => cmd_migrate_history(&rest),
        "export-parallel" => cmd_export_parallel(&rest),
        "export-months" => cmd_export_months(&rest),
        "build-biz" => cmd_build_biz(&rest),
        "build-ind" => ind::cmd_build_ind(&rest),
        "query-ind" => ind::cmd_query_ind(&rest),
        "archive-month" => cmd_archive_month(&rest),
        _ => {
            out("usage: md_tools <build-biz | build-ind | query-ind | archive-month> [...]");
            out("  legacy(2026-09 T0 迁移留档,内部 current=\"2026-09\" 硬编码,勿用于新月份):");
            out("    migrate-history | export-parallel | export-months");
            Ok(())
        }
    };
    if let Err(e) = r {
        out(&format!("ERROR: {}", e));
        std::process::exit(1);
    }
}
