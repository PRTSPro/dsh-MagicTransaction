# logs/ —— 统一日志落盘层（2026-10-12 起）

**这里是数据资产，不是临时目录**：契约与字段定义见 `.agents\docs\日志系统.md`（正本）。

- 布局：`logs\<YYYY-MM-DD>\<YYYYMMDD-HHMMSS>-<pid>-<命令名>.jsonl`，**一次进程运行 = 一个文件**；
- 写入方：Python `scripts\v2\日志.py`（`setup(命令名)`）、Rust `crates\adata_log`（`init(命令名)`）；
- 查询：`python scripts\v2\日志.py list|tail|stats|grep|prune`（人读表 + `--json` envelope）；
- **操作台账**（2026-10-12 起，属 `回看.py` 模块）：人对本项目的**操作与结果**也写这里（事件 `op.*`）——
  来源 = DSH 会话轨迹 / PSReadLine 历史 / `run --` 包装，计划任务每 30 分钟被动采集；
  查：`python scripts\v2\回看.py list|stats`（**会话正文**在 `dsh_sessions\`，不在本目录）；
- 水位/去重文件（`.ops_state.json` / `.ops_seen.json` / `.ops_ps_state.json`）也在本目录，**不要手删**
  （删了会重采一遍；台账靠它们做增量与去重）；
- 保留：30 天 / 总量 2 GB（`ADATA_LOG_KEEP_DAYS`、`ADATA_LOG_TOTAL_GB`），剪枝走 `日志.py prune --yes`；
- 备份：**随 G 盘整仓快照**（`md_tools backup snapshot`）—— `backup.rs::always_copy` 已把 `logs/**`
  钉成实拷（追加写文件与旧快照共享 inode 会污染快照）；
- 本目录**不入 git**（除本 README）：日志是运行产物，历史由快照承担。
