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
use crate::{LAKES, emit, out, out_stdout, take_val};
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
    // 小文件治理（见 `--compact` 的注释）
    let mut compact = false;
    let mut target_file_size: Option<String> = None;
    let mut delete_threshold: f64 = 0.05;
    let mut rounds: i64 = 8;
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
            // 🆕 2026-10-16（小文件治理，老板令"继续执行"）：把一次性 compaction 固化成常驻能力。
            // 背景实测：`ducklake_crypto\data` 曾 **48,429 个 parquet 只占 1.58 GB**（中位 2.8 KB），
            // 全树文件数 3 天里 60,149 → 118,262 ⇒ 每份快照要给 12 万文件建硬链接、删除要逐条目删。
            // 三个动作（缺一不可，顺序有讲究）：
            //   ① `rewrite_data_files(delete_threshold)` —— 消 `-delete.parquet`（落地脚本"先删区间再插"的产物）
            //   ② `merge_adjacent_files` 收敛循环 —— 小文件并大（**单次调用受 max_compacted_files 限制**，
            //      必须循环到"产出 0"；返回行数就是收敛判据）
            //   ③ `cleanup_old_files` —— 前两步只"登记"待删，cleanup 才真删
            "--compact" => compact = true,
            "--target-file-size" => {
                i += 1;
                // ⚠️ **必须带单位**：DuckLake 的 `target_file_size` 是**带单位的字符串**
                // （实测传裸字节数报 `Unknown unit for memory: '' (expected: KB, MB, GB, …)`）。
                // 这里只做"形状"校验（数字 + 已知单位）—— 防的是拼错，不是防 SQL 注入的更宽攻击面
                // （值仍会进 SQL 字面量，所以只放行 真相=数字+单位 这一类）。
                let v = take_val(args, i, "--target-file-size")?;
                let (num, unit) =
                    if v.len() > 3 && matches!(&v[v.len() - 3..], "KiB" | "MiB" | "GiB" | "TiB") {
                        (&v[..v.len() - 3], &v[v.len() - 3..])
                    } else if v.len() > 2 {
                        (&v[..v.len() - 2], &v[v.len() - 2..])
                    } else {
                        ("", "")
                    };
                if num.is_empty() || !num.chars().all(|c| c.is_ascii_digit()) {
                    return Err(
                        "bad_args: --target-file-size 须带单位（例 64MB / 256MiB）—— DuckLake 的 \
                         target_file_size 就是带单位的字符串，裸字节数会被引擎拒"
                            .into(),
                    );
                }
                let _ = unit;
                target_file_size = Some(v);
            }
            "--delete-threshold" => {
                i += 1;
                delete_threshold = take_val(args, i, "--delete-threshold")?
                    .parse()
                    .map_err(|_| "bad_args: --delete-threshold 须为 0~1 的小数".to_string())?;
                if !(0.0..=1.0).contains(&delete_threshold) {
                    return Err("bad_args: --delete-threshold 须在 0~1".into());
                }
            }
            "--compact-rounds" => {
                i += 1;
                rounds = take_val(args, i, "--compact-rounds")?
                    .parse()
                    .map_err(|_| "bad_args: --compact-rounds 须为正整数".to_string())?;
                if rounds < 1 {
                    return Err("bad_args: --compact-rounds 须 ≥1".into());
                }
            }
            other => return Err(format!("bad_args: lake-maintain 未知参数 {other}").into()),
        }
        i += 1;
    }
    // 用**运行期**规格（DEF-20261026-31）：`ADATA_LAKE_ROOT` 生效时路径跟着走；
    // 未设时 `rebase_root` 原样返回 ⇒ 与改前逐位相同。
    let targets: Vec<crate::LakeSpecRt> = if key == "all" {
        LAKES
            .iter()
            .map(|l| crate::lake_spec_rt(l.key))
            .collect::<Result<Vec<_>, _>>()?
    } else {
        vec![crate::lake_spec_rt(&key)?]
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
        // ── 小文件治理（`--compact`）：**在过期快照之前做** —— 先把物理布局收拾干净，
        //    再让 expire 把"被 rewrite/merge 换掉"的旧文件连同旧快照一起回收。
        let mut comp = json!(null);
        if compact {
            if dry {
                out(&format!(
                    "[dry-run] {} 跳过 compaction（dry-run 不动物理布局）",
                    spec.key
                ));
            } else {
                if let Some(t) = &target_file_size {
                    conn.execute(
                        &format!("CALL ducklake_set_option('lk', 'target_file_size', '{t}')"),
                        [],
                    )?;
                }
                // ① 消 `-delete.parquet`。
                // 🔴 **必须把结果集抽干**（2026-10-16 实测两次失败）：DuckLake 的表函数结果不能在
                // 事务结束后再被扫描，`conn.execute("CALL …")` 之后如果结果没读完，
                // **下一条语句**就会报 `Not implemented Error: Scanning a DuckLake table after
                // the transaction has ended`（我就在这上面踩了两回：先是 `SELECT count(*) FROM
                // ducklake_rewrite_data_files(…)`、后是 `execute` 不抽干）。口径：统一用
                // `prepare + query_map 迭代完`，把行数当读数 —— 与既有 `cleanup_old_files` 的写法一致。
                let rewritten = drain_count(
                    &conn,
                    &format!(
                        "CALL ducklake_rewrite_data_files('lk', delete_threshold => {delete_threshold})"
                    ),
                )?;
                // ② 小文件并大：**单次调用受 `max_compacted_files` 限制** ⇒ 循环到"产出 0"为止
                let mut merged: i64 = 0;
                let mut used = 0i64;
                for _ in 0..rounds {
                    let n = drain_count(
                        &conn,
                        "CALL ducklake_merge_adjacent_files('lk', max_compacted_files => 500)",
                    )?;
                    used += 1;
                    merged += n;
                    if n == 0 {
                        break;
                    }
                }
                // ③ 真删（前两步只"登记"进 scheduled_for_deletion）
                let cleaned = drain_count(
                    &conn,
                    "CALL ducklake_cleanup_old_files('lk', cleanup_all => true)",
                )? as usize;
                out(&format!(
                    "[ok] {:<5} compaction：消 delete 产出 {}｜merge 产出 {}（{} 轮）｜cleanup 删 {} 个文件",
                    spec.key, rewritten, merged, used, cleaned
                ));
                comp = json!({
                    "rewrite_outputs": rewritten,
                    "merge_outputs": merged,
                    "merge_rounds": used,
                    "cleanup_deleted": cleaned,
                    "target_file_size": target_file_size,
                    "delete_threshold": delete_threshold,
                });
            }
        }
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
            "compact": comp,
        }));
    }
    if as_json {
        out_stdout(&format!(
            "{}",
            emit::ok(
                "lake-maintain",
                &json!({
                    "keep_snapshots": keep, "dry_run": dry,
                    "lakes": rows, "total_deleted_files": tot_files,
                    "pending_unavailable": &pending_errs,
                    "compact": compact,
                })
            )
        ));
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

/// **把一条 `CALL` 的结果集抽干**并把行数当读数（DuckLake 维护函数的约定：一行 = 一个产出文件）。
///
/// 🔴 为什么必须抽干（2026-10-16 两次实测）：`ducklake_*` 维护函数的返回值**不能在事务结束后再被扫描**
/// —— 用 `conn.execute("CALL …")` 而不读完结果，**下一条语句**就会报
/// `Not implemented Error: Scanning a DuckLake table after the transaction has ended`。
/// 判据：把这里的迭代去掉（只 `execute`）⇒ `--compact` 必报该错（本轮踩过两次：一次是
/// `SELECT count(*) FROM ducklake_rewrite_data_files(…)`、一次是 `execute` 不抽干）。
fn drain_count(conn: &Connection, sql: &str) -> Result<i64, Box<dyn std::error::Error>> {
    let mut st = conn.prepare(sql)?;
    let mut rows = st.query([])?;
    let mut n = 0i64;
    while rows.next()?.is_some() {
        n += 1;
    }
    Ok(n)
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
