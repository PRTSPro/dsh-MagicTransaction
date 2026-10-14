//! lake.rs —— DuckLake 生命周期维护（2026-09-29 新增，计划遗漏项补齐）
//!
//! 背景：DuckLake 的每次写入都会新增快照与数据文件；DELETE/UPDATE 另产生
//! `-delete.parquet`。快照**不会自动过期** → 长期不维护则 catalog 与 data/ 无界增长
//! （ind 日更每天留一份当日 parquet + 1 个 delete file；--full 一次多留整表 ~10 GB）。
//!
//! 本子命令做三件事（幂等，可反复跑）：
//!   1. `ducklake_expire_snapshots(versions => N)` —— 只保留最近 N 个快照；
//!   2. `ducklake_cleanup_old_files(cleanup_all => true)` —— 删掉已无快照引用的数据文件；
//!   3. 报告前后快照数与清理文件数。
//!
//! 与备份的关系（安全）：cleanup 只删"源侧无引用"的文件；G 盘快照里的硬链接是
//! 独立 inode，不受影响——即"清理不破坏任何已完成的快照备份"。
//!
//! 挂日更序列：⑨ 快照备份之后（或与 ⑨b 镜像刷新退役同批）。
use crate::{LAKES, LakeSpec, emit, out, take_val};
use duckdb::Connection;
use serde_json::json;

/// 该 lake 的「待删文件数」：DuckLake catalog（SQLite）里
/// `ducklake_files_scheduled_for_deletion` 表的行数 —— 已被判无引用、等
/// `ducklake_cleanup_old_files` 清掉的数据文件。
///
/// 🔴 2026-10-03 全项目 review **MDT-02**：原实现是
/// `SELECT count(*) FROM ducklake_files_scheduled_for_deletion`（**裸名**），
/// 而这个表在 DuckDB 侧**根本不存在** —— `duckdb_tables()` / `duckdb_views()` /
/// `duckdb_functions()` 三个目录里都没有它（DuckDB 侧只有 `ducklake_snapshots('lk')`
/// 这类**带 lake 别名参数**的表函数）；它只存在于 **catalog 的 SQLite 库**里。
/// 于是每次都是 CatalogException，再被 `.unwrap_or(0)` 吞掉 ⇒ 人读视图与 CLI 规范里的
/// 「待删 N」**恒 0**（实测 ind 湖该元数据表实有 **8** 行）—— 同 `import_log.dropped`
/// 恒 0 的反面教材：**报错被吞 = 指标永远「正常」**。
///
/// 修法：经 `sqlite_scan` 直读 catalog（catalog 本身就是 SQLite；`lake_attach` 已
/// `LOAD sqlite`）。**失败不再返回 0**：返回 Err，调用侧显式标注「不可用」并按
/// fail-closed 退出。实测 ind = 8 行 / 6ms。
pub(crate) fn pending_deletions(conn: &Connection, catalog: &str) -> Result<i64, String> {
    let q = format!(
        "SELECT count(*) FROM sqlite_scan('{}', 'ducklake_files_scheduled_for_deletion')",
        catalog.replace('\'', "''")
    );
    conn.query_row(&q, [], |r| r.get::<_, i64>(0))
        .map_err(|e| e.to_string().replace('\n', " "))
}

pub fn cmd_lake_maintain(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut key = String::from("all");
    let mut keep: i64 = 30;
    let mut dry = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--key" => {
                i += 1;
                key = take_val(args, i, "--key")?;
            }
            "--keep-snapshots" => {
                i += 1;
                keep = take_val(args, i, "--keep-snapshots")?
                    .parse()
                    .map_err(|_| "bad_args: --keep-snapshots 须为正整数".to_string())?;
                if keep < 1 {
                    return Err("bad_args: --keep-snapshots 须 ≥1".into());
                }
            }
            "--dry-run" => dry = true,
            "--json" => as_json = true,
            other => return Err(format!("bad_args: lake-maintain 未知参数 {other}").into()),
        }
        i += 1;
    }
    let targets: Vec<&LakeSpec> = if key == "all" {
        LAKES.iter().collect()
    } else {
        vec![crate::lake_spec(&key)?]
    };
    let mut rows = Vec::new();
    let mut tot_files = 0i64;
    // 读不到待删数的库（fail-closed：函数末尾非 0 退出，见 MDT-02）
    let mut pending_errs: Vec<String> = Vec::new();
    for spec in targets {
        let cat = spec.catalog.trim_start_matches("ducklake:sqlite:");
        if !std::path::Path::new(cat).exists() {
            out(&format!("[skip] {} 未迁移（catalog 不存在）", spec.key));
            continue;
        }
        let conn = Connection::open_in_memory()?;
        crate::harden(&conn)?;
        crate::lake_attach(&conn, spec.key, "lk", false)?;
        let snaps: i64 = conn
            .query_row("SELECT count(*) FROM ducklake_snapshots('lk')", [], |r| {
                r.get(0)
            })
            .unwrap_or(0);
        // 待删文件数（MDT-02，2026-10-03 review）：只能经 catalog 的 SQLite 元数据表读，
        // DuckDB 侧没有同名表/表函数 —— 详见 pending_deletions()。
        let mut pend_err: Option<String> = None;
        let pending: Option<i64> = match pending_deletions(&conn, cat) {
            Ok(n) => Some(n),
            Err(e) => {
                out(&format!(
                    "[warn] {} 待删数不可用（{e}）—— 输出标注「不可用」而不是 0\
                     （0 会把「读不到」伪装成「没有」）",
                    spec.key
                ));
                pend_err = Some(e);
                None
            }
        };
        if let Some(e) = &pend_err {
            pending_errs.push(format!("{}: {e}", spec.key));
        }
        // versions 参数是"要过期的快照号数组"（不是保留个数）→ 自己按 snapshot_id 取最旧的若干个
        let mut ids: Vec<i64> = Vec::new();
        {
            let mut stmt = conn
                .prepare("SELECT snapshot_id FROM ducklake_snapshots('lk') ORDER BY snapshot_id")?;
            let ids_it = stmt.query_map([], |r| r.get::<_, i64>(0))?;
            for x in ids_it {
                ids.push(x?);
            }
        }
        let expire: Vec<i64> = if (ids.len() as i64) > keep {
            ids[..ids.len() - keep as usize].to_vec()
        } else {
            Vec::new()
        };
        let mut deleted: Vec<String> = Vec::new();
        let mut snaps_after = snaps;
        if !dry && !expire.is_empty() {
            let list = expire
                .iter()
                .map(|v| v.to_string())
                .collect::<Vec<_>>()
                .join(",");
            conn.execute(
                &format!("CALL ducklake_expire_snapshots('lk', versions => LIST_VALUE({list}))"),
                [],
            )?;
            let mut stmt =
                conn.prepare("CALL ducklake_cleanup_old_files('lk', cleanup_all => true)")?;
            let rows_it = stmt.query_map([], |r| r.get::<_, String>(0))?;
            for x in rows_it {
                deleted.push(x?);
            }
            snaps_after = conn
                .query_row("SELECT count(*) FROM ducklake_snapshots('lk')", [], |r| {
                    r.get(0)
                })
                .unwrap_or(0);
        }
        out(&format!(
            "[{}] {:<5} 快照 {}→{}（过期 {}）｜待删 {}｜清理 {} 个文件",
            if dry { "dry-run" } else { "ok" },
            spec.key,
            snaps,
            snaps_after,
            expire.len(),
            match &pending {
                Some(n) => n.to_string(),
                None => "不可用".to_string(),
            },
            deleted.len()
        ));
        tot_files += deleted.len() as i64;
        rows.push(json!({
            "key": spec.key,
            "snapshots_before": snaps,
            "snapshots_after": snaps_after,
            "expired": expire.len(),
            // pending_before 保持文档化字段名（CLI接口规范）；读不到时是 **null + available=false**
            // 而不是 0 —— 0 与「没有待删」不可区分（MDT-02）。
            "pending_before": pending,
            "pending_available": pending.is_some(),
            "pending_error": pend_err,
            "deleted_files": deleted.len(),
            "deleted_sample": deleted.iter().take(3).collect::<Vec<_>>(),
        }));
    }
    if as_json {
        println!(
            "{}",
            emit::ok(
                "lake-maintain",
                &json!({
                    "keep_snapshots": keep, "dry_run": dry,
                    "lakes": rows, "total_deleted_files": tot_files,
                    "pending_unavailable": &pending_errs,
                })
            )
        );
    }
    // fail-closed（MDT-02）：维护动作已照常执行，但「待删数」读不到就不给绿灯 ——
    // 否则又是一次「指标缺失被静默」（恒 0 的教训）。
    if !pending_errs.is_empty() {
        out(&format!(
            "[error] {} 个库的待删文件数不可用：{}（fail-closed：维护已执行，指标缺失按失败退出）",
            pending_errs.len(),
            pending_errs.join("; ")
        ));
        adata_log::finish(1);
        std::process::exit(1);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 造一个「catalog」：SQLite 文件，可含/不含 ducklake_files_scheduled_for_deletion 表。
    /// 用 DuckDB 自己的 sqlite 扩展写（不引新依赖 —— 引依赖会触发冷编）。
    fn make_catalog(path: &str, rows: usize, with_table: bool) {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute("LOAD sqlite", []).unwrap();
        conn.execute(&format!("ATTACH '{path}' AS c (TYPE sqlite)"), [])
            .unwrap();
        // 必须建点东西：**空 ATTACH 不会在磁盘上留下文件**（实测 DETACH 后路径不存在，
        // sqlite_scan 会报 unable to open database file）
        conn.execute("CREATE TABLE c.other(x INTEGER)", []).unwrap();
        if with_table {
            conn.execute(
                "CREATE TABLE c.ducklake_files_scheduled_for_deletion(\
                 path VARCHAR, scheduled_for_deletion_at TIMESTAMP)",
                [],
            )
            .unwrap();
            for i in 0..rows {
                conn.execute(
                    &format!(
                        "INSERT INTO c.ducklake_files_scheduled_for_deletion \
                         VALUES ('data/f{i}.parquet', TIMESTAMP '2026-10-03 00:00:00')"
                    ),
                    [],
                )
                .unwrap();
            }
        }
        conn.execute("DETACH c", []).unwrap();
    }

    fn tmp_db(tag: &str) -> (std::path::PathBuf, String) {
        let p =
            std::env::temp_dir().join(format!("md_tools_mdt02_{tag}_{}.db", std::process::id()));
        let _ = std::fs::remove_file(&p);
        let s = p.to_string_lossy().replace('\\', "/");
        (p, s)
    }

    /// MDT-02（2026-10-03 全项目 review）：待删数原先**恒 0** ——
    /// 裸名查询在 DuckDB 侧是 CatalogException，被 `.unwrap_or(0)` 吞掉；
    /// 而 catalog 的 SQLite 元数据表里**真有行**（实测 ind 湖 8 行）。
    #[test]
    fn pending_deletions_reads_catalog_rows_not_zero() {
        let (path, s) = tmp_db("rows");
        make_catalog(&s, 8, true);
        let conn = Connection::open_in_memory().unwrap();
        conn.execute("LOAD sqlite", []).unwrap();
        assert_eq!(pending_deletions(&conn, &s).unwrap(), 8, "修前恒 0");
        let _ = std::fs::remove_file(&path);
    }

    /// 失败必须**报错**（调用侧渲染成「不可用」），不许伪装成 0。
    #[test]
    fn pending_deletions_errors_instead_of_zero() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute("LOAD sqlite", []).unwrap();
        // ① 文件不存在
        let e = pending_deletions(&conn, "E:/A-data/__no_such_catalog__.db").unwrap_err();
        assert!(!e.is_empty());
        // ② 「该表不存在」的合法场景（非 DuckLake catalog）→ 同样必须 Err，而不是 0
        let (path, s) = tmp_db("notable");
        make_catalog(&s, 0, false);
        let e2 = pending_deletions(&conn, &s).unwrap_err();
        assert!(
            e2.contains("ducklake_files_scheduled_for_deletion"),
            "报错要指名表: {e2}"
        );
        let _ = std::fs::remove_file(&path);
    }
}
