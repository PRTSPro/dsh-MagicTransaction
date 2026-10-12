# logs/ —— 统一日志落盘层（2026-10-12 起）

**这里是数据资产，不是临时目录**：契约与字段定义见 `.agents\docs\日志系统.md`（正本）。

- 布局：`logs\<YYYY-MM-DD>\<YYYYMMDD-HHMMSS>-<pid>-<命令名>.jsonl`，**一次进程运行 = 一个文件**；
- 写入方：Python `scripts\v2\日志.py`（`setup(命令名)`）、Rust `crates\adata_log`（`init(命令名)`）；
- 查询：`python scripts\v2\日志.py list|tail|stats|grep|prune`（人读表 + `--json` envelope）；
- 保留：30 天 / 总量 2 GB（`ADATA_LOG_KEEP_DAYS`、`ADATA_LOG_TOTAL_GB`），剪枝走 `日志.py prune --yes`；
- 备份：**随 G 盘整仓快照**（`md_tools backup snapshot`）—— `backup.rs::always_copy` 已把 `logs/**`
  钉成实拷（追加写文件与旧快照共享 inode 会污染快照）；
- 本目录**不入 git**（除本 README）：日志是运行产物，历史由快照承担。
