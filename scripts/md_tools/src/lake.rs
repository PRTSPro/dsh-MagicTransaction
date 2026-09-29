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
        let pending: i64 = conn
            .query_row(
                "SELECT count(*) FROM ducklake_files_scheduled_for_deletion",
                [],
                |r| r.get(0),
            )
            .unwrap_or(0);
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
            pending,
            deleted.len()
        ));
        tot_files += deleted.len() as i64;
        rows.push(json!({
            "key": spec.key,
            "snapshots_before": snaps,
            "snapshots_after": snaps_after,
            "expired": expire.len(),
            "pending_before": pending,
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
                })
            )
        );
    }
    Ok(())
}
