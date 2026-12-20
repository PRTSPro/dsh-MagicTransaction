//! md_tools backup —— 整仓快照备份（快照式镜像 + 硬链接去重 + 时间桶保留 + 空间守卫）
//!
//! 用户决策（2026-09-27）：G 盘 3 TB 到位后启用「整仓快照」备份，但必须有清理机制，
//! 快照不得无意义堆积。设计见 工作区/数据库审计与备份_20260927/快照备份方案_20260927.md。
//!
//! 快照布局：
//!   <dest>/<stamp>/repo/            仓库树镜像（恢复 = 回拷 repo\* 到 E:\A-data）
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
//!      - `logs/**`：统一日志的 jsonl 在**进程存活期间持续 append**（2026-10-12 新增日志系统；
//!        用户定"日志进快照"）—— 与 `_state/**` 同属就地改写型，实拷是纵深防御
//!      - `.git/` 下 <1 MiB 的小文件：index/refs/reflog/config 均就地改写（大 pack 对象不可变，可硬链接）
//!
//! parquet 事实层安全：落盘走 `.tmp` + `os.replace`（新 inode），旧快照的硬链接保留旧内容；
//! lake 数据文件 `ducklake/data/*.parquet` 由 DuckLake 以「新文件 + catalog 登记」方式追加，
//! 写后不改 → 同样可安全硬链接（2026-09-28 审定）。
//!
//! 双档（大库可重建 → 不必每日全拷）：
//!   🔴 **2026-10-17 老板令（三层架构）**：**D 盘两层（`data/raw` + `data/fact`）→ G 盘快照**；
//!      **E 盘资产 → git（本地 + GitHub 远端）**；**业务层（9 个 `ducklake*`）不参与备份**
//!      （理由：**它能从原始层+事实层重建** —— 判据载体 `scripts\v2\质检\业务层重建.py`）。
//!   light（默认）**D 盘两层** + 仓库树（代码/文档/元数据；9 个 `ducklake*` 已在
//!        `EXCLUDE_PREFIXES` 里 ⇒ 任何档都不进）；`.git` 负责 E 盘资产的版本化。
//!   full  当前与 light 等同（两个旧单体 `.duckdb` 已于 2026-09-29 删除；`BIG_DBS` 现为空）。
//!   ⚠️ 本段注释曾在 2026-10-17 之前写「含 ducklake\ 整目录」—— **已过期**：业务层自本轮起
//!      不进任何档（`EXCLUDE_PREFIXES` 是权威，注释跟着它对）。
//!
//! 保留（时间桶稀疏化，自动适应频率，无需用户管 class）：
//!   age < 7 天 → 全留；7~30 天 → 每天留最新 1 份；30~180 天 → 每 7 天留最新 1 份；≥180 天 → 每月留最新 1 份
//!   带 --label 的快照永不自动删；full 档额外限最近 N 份（**默认 1**，2026-09-27 用户定）；永远保留最新一份。
//! 空间守卫：预估实拷字节；G 盘余量 < 预估 + 保留水位（默认 150 GB）→ 先按桶删最老，仍不够则拒绝（rc=1）。
//!
//! Q5(c)（2026-10-15，老板 2026-10-14 22:45 已批）：`prune` 增「**孤儿不完整档**」规则 ——
//!   `_INCOMPLETE` 标记在、`_snapshot.json` **缺**、标记 mtime **> 30 天** ⇒ 待删。
//!   为什么需要：`read_snap` 要求 `_snapshot.json` 可解析，否则整条**不进 `list_snaps`**
//!   ⇒ 崩溃留下的孤儿（有 `_INCOMPLETE`、无清单）在保留策略里根本不存在，会永远堆着
//!   （2026-10-14 实测 **46 个 / 最早静默 295 小时**，且它们互相硬链接、占的是 MFT 而非数据块）。
//!   ⚠️ `prune` 自 2026-10-15 起**缺省 dry-run**（只列待删清单），**`--yes` 才真删**
//!   （与 `alpha runs prune` / `alpha note rm` 同一约定）；`--dry-run` 仍接受（等价，向后兼容）。
//!   `--self-test` 跑 4 例夹具自检（1 正 3 负，见 `prune_self_test`）。

use crate::{emit, out, out_stdout, take_val};
use serde_json::{Value, json};
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// 编译期缺省仓根（**只在 `ADATA_ROOT` 未设时**等于运行时值；`paths.rs::ROOT` 的别名）。
/// 🔴 2026-10-27（DEF-20261026-38 判据③ / DEF-20261026-31 §3.3）：**不要直接用这个常量**，
/// 用 [`src_root()`] —— 容器化/换盘时 `ADATA_ROOT` 一变，写死的路径就全错。
const SRC_ROOT: &str = "E:/A-data";

/// **运行时**仓根：`ADATA_ROOT` 优先，缺省 = [`SRC_ROOT`]。未设时与改前**逐位相同**。
fn src_root() -> String {
    crate::paths::repo_root()
}
const DEFAULT_DEST: &str = "G:/A-data_snapshots";
/// 🔴 **三层架构（2026-10-17）**：快照的**数据源**表 —— `快照内前缀 → 源路径`。
///
/// 为什么必须**显式列出**，而不是靠 E 侧 `parquet_v2` junction 跟随：
///   · 迁移过渡期用过 junction（`E:\A-data\parquet_v2\*` → `D:\A-data\{raw,fact}`），
///     靠"跟随 junction"确实能让 D 盘数据进快照 —— 那是 **B 计划**，且它有个致命缺口：
///     **`restore` 会把数据原样写回 `E:\A-data\parquet_v2`（真目录）**，D 盘反而是空的
///     —— 快照丢了"这些其实是 D 盘数据"这个信息，恢复出来就不是三层架构了。
///   · 终态要**删 junction**（判据 `scripts\v2\路径.py::check()` 会把 E 侧遗留 junction 判红）。
///     删掉后 junction 那条路直接断 ⇒ 备份会"成功"、清单也"完整"，
///     而 **D 盘 52 GB（原始层+事实层）一个字节都没进去** —— 最危险的那种假绿。
/// 命名空间：`repo/` = 仓库（E 盘）；`data/raw`、`data/fact` = D 盘两层。
const DATA_SOURCES: &[(&str, &str)] = &[
    ("data/raw", "D:/A-data/raw"), // 原始层（源原样字节）—— 窗口外不可再生（腾讯 m1 ~3.3 日）
    ("data/fact", "D:/A-data/fact"), // 事实层（清洗后的 parquet）—— 历史大部分不可从源重拉
];
/// D 盘数据的恢复目标父目录（`restore --to-data`）：`data/raw/X` → `<to_data>/raw/X`。
const DEFAULT_DATA_DEST: &str = "D:/A-data";
/// `data/` 命名空间的前缀（restore 据此把文件分派到 D 盘而不是 `--to`）
const DATA_PREFIX: &str = "data/";
const MIRROR: &str = "repo";
const MANIFEST: &str = "_snapshot.json";
const COMPLETE: &str = "_COMPLETE";
const INCOMPLETE: &str = "_INCOMPLETE";
/// Q5(c)：孤儿不完整档的年龄阈值（天）—— 超此天数仍只有 `_INCOMPLETE`、没有清单 ⇒ 判死。
const STALE_INCOMPLETE_DAYS: i64 = 30;
/// `.aborted-<epoch>`（看门狗中止标记）的保留天数 —— 超期由 `prune` 回收。
/// 为什么要回收：它**没有别的回收者**（不是快照目录，`stale_incomplete_orphans` 只认目录），
/// 不加这条就是"每次中止留一个文件、永远累积"。判据只关心最近的若干条（见 `质检\备份体检.py`）。
const STALE_ABORTED_DAYS: i64 = 30;
/// 删除中的快照目录后缀（`<stamp>.deleting`）：`delete_snapshot` 先改名再递归删，
/// 使"半删除"状态永远不是一份"看起来完整的快照"（见 `delete_snapshot` 的注释）。
const DELETING_SUFFIX: &str = ".deleting";
/// `.deleting` 残留的回收阈值（天）：删除是长活，但**它每删一批都会刷新目录 mtime**
/// ⇒ 真的超过 1 天没动静 = 被打断了，可以续删。用 30 天会白等一个月（且那些目录会一直占盘）。
const DELETING_STALE_DAYS: i64 = 1;
/// 1~7 天窗口内**每天**保留的份数（2026-10-16 老板拍板：24h 全留 + 1~7 天每天 ≤4 份）。
/// 起因：触发频率曾是 ~12 份/天，而旧策略"7 天内全留" ⇒ 光最近 7 天就 ≥84 份，
/// 每份都要在 G:（3TB 机械盘）上给全树建硬链接 ⇒ 文件数与耗时互相推高（详见 备份体系.md §3.3）。
const RETENTION_PER_DAY_SHORT: usize = 4;
/// light 档、非 label、完整快照的**总量硬上限**（2026-10-16 老板拍板）。
/// 只在桶选择**之后**生效（最旧优先砍）；`raw`/`full`/label 各有自己的规则，不占这个额度。
/// ⚠️ 只砍**完整**档：不完整档可能是并发在写的（24h 保护期那条规则的存在理由，
/// 见 `retention_deletes` 里 age ≤ 1 的分支），砍它会让写方中途炸掉。
const RETENTION_MAX_LIGHT: usize = 80;

/// 排除目录（相对库根前缀匹配）：可重建 / 工具态 / 临时
const EXCLUDE_PREFIXES: &[&str] = &[
    ".venv",                                 // 自包含虚拟环境，可重建
    "_tmp",                                  // 溢写与临时产物
    "scripts/md_tools/target", // Rust 构建产物 7.15 GB，可重建（build.py build --release）
    "parquet_v2_test",         // 测试事实层
    "mirror",                  // 指标只读镜像（2026-09-29 已退役删除；条目保留以防再被建出）
    "apps/sim_train_rs/tests/fixtures/work", // Rust 端测试现场（journal/lock/seed 运行产物，可重建）
    // 🔴 2026-10-17（分段不可变日志落地，老板令「小文件太多，要优雅解决」）：`logs/**` **重新进档**。
    //    历史：2026-10-15 老板批 b 把 `logs/**` 放进本表（任何档都不进）—— 当时单份快照
    //    **207,866 文件**跑不完（78 分钟才 8.8%），其中 `logs/` 占 **26,411** 个「一次进程运行一个」的小文件；
    //    代价写死为「恢复时 logs 为空」。
    //    现口径：写侧改**分段不可变**（`seg-<key>-<NNNN>.jsonl` 一经封口就不再改 ⇒ 天然可硬链接），
    //    单日文件数 3.9k~15.6k → ≤20 ⇒ 每份快照为 logs 新增的硬链接 <100，代价可忽略。
    //    安全性来自**不可变性**（判据 = 门禁 L10：已封口段被改写即判红），不是靠「反正是日志」。
    //    ⚠️ 边界（见 always_copy 与 skip_in_backup）：只有**已封口段**可硬链接；在写 `.tmp` **跳过**
    //    （半截段不进快照）；`_seal/**`、`.ops_*` 等就地改写文件实拷。在写段不在快照里 ⇒
    //    恢复后当天的日志可能缺最后一截（已写进文档）。
    // ⚠ 2026-09-29 修正：ducklake_ind / ducklake_bt 曾误列于此 —— 本列表是"任何档都不进"，
    //   导致 full 档名不副实（dry-run 与 light 同值）。现两个 lake 一律**随 light 档走**：
    //   bt 静态冻结（文件不再改写 → 首拷后全走硬链接，零增量）；
    //   ind 为日更产物（每次 build 新增 data 文件，日常增量百 MB 级）。
    //   七个在役 lake（biz/fin/idx/pools/ind/crypto/ann；bt 退役后由 crypto 补位）自此全部纳入 light 档。
    // 🔴 **2026-10-17 老板令：业务层数据不参与备份** ⇒ **9 个 lake 全部改回本表（任何档都不进）**。
    //    ⚠️ 这条**不是**把 2026-09-29 的修正又改回去 —— 理由完全不同，别把两者混为一谈：
    //      · 2026-09-29 那次是"**误列**"（当时口径 = 所有 lake 随 light 档走），修正才对；
    //      · 2026-10-17 这次是**老板改了口径**：三层架构落地后，业务层 96.9 GB **必须能从
    //        原始层(D:\A-data\raw)+事实层(D:\A-data\fact)重建** ⇒ **它是产物，不是资产**。
    //    ⇒ **判据在 J3**（工作区\三层架构迁移_20261017\方案_三层架构迁移.md §4）：
    //      抽域从零重建、与现有 lake 对拍行数/水位。**J3 没验过之前，这条排除就是"拿可重建性换空间"**。
    //    ⇒ 备份口径变成：**D 盘(raw+fact) + 正文存档(ann_md/rep_md) → G 盘**；
    //      **E 盘资产**（代码/文档/技能/池定义）→ git + GitHub；**业务层不进快照**。
    "ducklake",       // biz（A 股业务层，82.66 GB）—— 从 fact 重建
    "ducklake_fin",   // 财务 PIT（1.92 GB）—— 从 fact + ann 重建
    "ducklake_idx",   // 指数（可从 fact/index_day 重建）
    "ducklake_pools", // 池成员区间 —— **池定义(SQL/CSV)在 git 里**，物化结果可重建（老板 2026-10-17 批）
    "ducklake_ind",   // 指标（从 biz 重建）
    // 🔴 2026-10-28（P4 切换，加密业务层重建）：`crypto` 域数据已换到 v2 库。
    //    ⚠️ 这里**只列权威目录**（v2）—— 门禁「注册表同构判据」对 `EXCLUDE_PREFIXES` 做
    //    **subset 校验**：任何"不是某个 lake 键的在役目录"的字面量都会被判"抄错/未登记"。
    //    旧库改名后若要排除，按 `_old_parquet_v2_` 的先例用 **`_old_` 前缀**（该形态不进判据的
    //    裸目录词表），别写成 `ducklake_crypto_old_*`（会被当 lake 目录 ⇒ 判红）。
    //    判据 = 注册表同构判据 `SRC[backup.rs::EXCLUDE_PREFIXES].subset/complete`。
    "ducklake_crypto_v2", // 加密 v2（按月分区 + 按天批量事务）—— 从 raw/fact 重建
    "ducklake_ann",       // 公告（从 raw/ann + ann_md 重建）
    "ducklake_rep",       // 研报（从 raw/rep + rep_md 重建）
    "ducklake_fut",       // 期货（从 raw/fut 重建）
    "ducklake_tradfi",    // TradFi 永续（2026-12-05 新增；从 raw/tradfi + fact/tradfi 重建）
    "ducklake_bt",        // 已退役（目录不存在；条目保留防再被建出）
    // 🔴 2026-10-17 迁移过渡期的旧数据副本（三层架构迁移：E→D 复制完成后 E 侧改名保留，
    //    验收后才删）。**必须排除**：它是 52 GB 的**重复数据**，进快照等于把备份量翻倍。
    //    验收通过后删除该目录，此条可一并摘掉。
    "_old_parquet_v2_", // 前缀匹配 ⇒ 覆盖 _old_parquet_v2_20261017 等
    // 🔴 2026-10-28（P4.2，lead 拍板）：加密**旧库改名后的只读副本** → `_old_ducklake_crypto_20261028`。
    //    必须排除（38 GB 重复数据；验收后 1 个月才删）。⚠️ 用 `_old_` **前缀**形态，不要写成
    //    `ducklake_crypto_old_*`：注册表同构判据对 `EXCLUDE_PREFIXES` 做 subset 校验，
    //    形如 `ducklake_*` 的非在役 lake 字面量会被判"抄错/未登记"；`_old_` 前缀不进它的裸目录词表。
    //    判据 = `backup.rs` 单测 `exclude_prefixes_cover_relocated_old_lakes`（改名后仍被排除）。
    "_old_ducklake_crypto_",
    // 🔴 2026-10-18 老板拍板：**过程文件不进快照**（97 GB，按约定本就可整体清理）。
    //    ⚠️ 例外见 `EXCLUDE_EXCEPTIONS`：`工作区/缺陷单` 照进（判据凭据）。
    //    ⚠️ 与 `报告\`、`logs\` 的区别：那两类承担事实/审计，`工作区\` 只承担"当时的草稿"。
    "工作区",
];

/// 🔴 **原始层大域单列 `raw` 档**（2026-10-15 老板批 a）。
///
/// 口径：`--profile raw` ⇒ **只进**本表下的路径；`light`/`full` ⇒ **跳过**本表下的路径。
/// 起因：`parquet_v2/raw/` 共 **68,781 文件**（`ashare_minute` 52,155 + `crypto` 16,626），
/// 每天还在新增 5 万+（A 股分钟按日一文件/标的）⇒ 进主档必然让它跑不完。
/// ⚠️ **原始层不可再生**（腾讯 m1 只留 ~3.3 日 / 东财 5 日 / TDX 0 根）⇒ **不能丢弃**，
/// 只能"低频但保留"：由独立计划任务**每周**跑一次 `backup snapshot --profile raw`。
/// 小域（ann/rep/eastmoney/gpcw/pool/fut/news，合计 ~1,300 文件）**仍随主档**（体量小、天天变）。
/// 路径口径 **2026-10-17 随三层架构迁移改到 `data/raw/*`**（原来是 `parquet_v2/raw/*`）：
/// 原始层现在在 D 盘、快照内前缀是 `data/raw`，旧口径在终态会**一条都匹配不到**
/// ⇒ `--profile raw` 会退化成"整档跳过一切"（实测过的假绿形态：0 文件 / 0 B 而 rc=0）。
const RAW_TIER: &[&str] = &["data/raw/ashare_minute", "data/raw/crypto"];

/// 路径与 `RAW_TIER` 的关系 —— 0 = 无关；1 = **祖先**（在通往它的路上）；2 = **在 RAW_TIER 内**。
///
/// 🔴 为什么必须区分「祖先」与「在内」（2026-10-15 实测 bug）：首版写的是
/// `in_raw_tier(rel) != (tier == "raw")`，而 `in_raw_tier` 只认"等于或在其下" ⇒
/// **祖先目录（如 `parquet_v2`）被判为"无关"** ⇒ raw 档在根就把整棵树剪光，
/// 实测跑出 **0 文件 / 0 B**（快照"成功"了但什么都没拷 —— 最危险的那种假绿）。
/// 修正：raw 档要**放进祖先**（否则走不到目标），只跳"无关"；主档反之要**跳过"在内"**、
/// 但**放进祖先**（否则连兄弟目录 `raw/ann` 都到不了）。
fn raw_tier_rel(rel: &str) -> u8 {
    let mut best = 0u8;
    for p in RAW_TIER {
        if rel == *p || rel.starts_with(&format!("{p}/")) {
            return 2; // 在 RAW_TIER 内
        }
        if p.starts_with(&format!("{rel}/")) {
            best = 1; // 是某个 RAW_TIER 的祖先
        }
    }
    best
}

/// 本档是否要**跳过**该路径（walk 的唯一判定入口）
fn tier_skip(rel: &str, tier: &str) -> bool {
    let rt = raw_tier_rel(rel);
    if tier == "raw" {
        rt == 0 // raw 档：只留"祖先 + 目标"，无关的一律跳
    } else {
        rt == 2 // 主档：跳"在 RAW_TIER 内"的，祖先照进（否则到不了兄弟目录）
    }
}

/// light 档排除的大库（可重建；恢复配方见 `.agents/docs/投资系统总纲.md` 的「§附：关键路径与数据规格」与备份清单）
/// 2026-09-28 起 minute_v2.duckdb 已随 DuckLake 迁移退役删除；
/// 🔴 **2026-10-17 老板令（三层架构）**：业务层 **9 个 `ducklake*` 已进 `EXCLUDE_PREFIXES`**
/// （**任何档都不进**）—— 口径 = 「**业务层能从原始层+事实层重建，所以不参与备份**」，
/// 可重建性的判据载体 = `scripts\v2\质检\业务层重建.py`（门禁第 45 域，逐值 EXCEPT 对拍）。
/// ⚠️ 本行此前写「业务层 **不排除** —— catalog.db 不可重建」——**已作废**（那是旧口径：
/// 当时没有"可重建"的机械判据，所以按"不可重建资产"处理；现在有了判据，就按 D 盘两层 + git 走）。
///
/// 2026-09-29 五库 DuckLake 化后：indicators/index/financial/pools 的数据已进各自 lake
/// （fin/idx/pools/ind/crypto **全部随 light 档** —— ind 曾误列 EXCLUDE_PREFIXES，2026-09-29 已修正）；这两个单体 .duckdb 只剩
/// "迁移前回滚副本"身份，删旧库前仍需跳过（避免把 ~42 GB 回滚副本当权威资产备份）。
/// 2026-09-29：五个旧单体库已按"仓库只留最前沿、冗余交给快照"删除 → 本列表暂无跳过对象。
/// 机制保留：将来若再出现"可重建的大文件/目录"，仍可用它做 light 档豁免（记指纹不拷内容）。
/// 注意与 EXCLUDE_PREFIXES 的区别：本列表**只豁免 light 档**（full 档会纳入），
/// 后者是任何档都不进 —— 需要"能重建但 full 想留一份"的东西放这里。
const BIG_DBS: &[&str] = &[];

// ---------------------------------------------------------------- Windows 系统调用
// 零依赖取「本地时间」与「磁盘余量」：std 在 stable 上既无 available_space，
// MetadataExt::number_of_links 也仍是 unstable（2026-09-27 实测 rustc 1.98.1）。
/// Windows SYSTEMTIME（项目零依赖取本地时间的既有做法）。
///
/// 2026-10-23 实盘容器化：整块加 `#[cfg(windows)]` —— 原实现**无条件** `#[link(name = "kernel32")]`，
/// Linux 上「编译能过、链接必炸」（`rust-lld: error: unable to find library -lkernel32`）。
/// 非 Windows 侧的等价实现见下方 `pid_alive` / `now_parts` / `free_space` 各自的 cfg 分支。
#[cfg(windows)]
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

#[cfg(windows)]
#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetLocalTime(t: *mut SysTime);
    fn GetDiskFreeSpaceExW(
        dir: *const u16,
        free_to_caller: *mut u64,
        total: *mut u64,
        free_total: *mut u64,
    ) -> i32;
    // 🔴 2026-10-23（缺陷单 DEF-20261020-01）：`AutoLock` / `_INCOMPLETE` 的**写者存活探测**。
    //    为什么非要有这一步：旧实现的"锁陈旧"只看**锁文件 mtime**（>30 分钟即回收），
    //    而实测一份快照要 **40 分钟 ~ 4.9 小时**（`backup list` 实测 2414s/3793s/17580s）
    //    ⇒ 持有者明明还在拷，锁却被判"陈旧"并被后一个 auto 抢走 ⇒ **并发快照**（事故机理）。
    //    判活口径 = 句柄能打开 + 退出码仍 `STILL_ACTIVE(259)`（只看句柄不够：已退出的进程对象
    //    在句柄未全关前仍能被 OpenProcess 打开）。
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
    fn GetExitCodeProcess(h: isize, code: *mut u32) -> i32;
    fn CloseHandle(h: isize) -> i32;
    fn GetLastError() -> u32;
}

/// 写者进程是否仍存活（`.auto.lock` / `_INCOMPLETE` 的 pid 用）。
///
/// 三个非显然的口径（都踩过或能踩）：
/// 1. **不能只看 `OpenProcess` 成功** —— 已退出但句柄未全关的进程对象仍能被打开
///    ⇒ 必须再问 `GetExitCodeProcess == STILL_ACTIVE(259)`。
/// 2. **打不开 ≠ 已退出**：`ERROR_ACCESS_DENIED(5)`（别的账户/更高完整性级别跑的进程）
///    必须当成**还活着**（保守 ⇒ 不抢锁），否则会把活着的写者判死、抢过锁 ⇒ 并发。
/// 3. `pid = 0` / 自己的 pid 直接短路（前者非法，后者必然活着）。
#[cfg(windows)]
fn pid_alive(pid: u32) -> bool {
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
    const SYNCHRONIZE: u32 = 0x0010_0000;
    const STILL_ACTIVE: u32 = 259;
    const ERROR_ACCESS_DENIED: u32 = 5;
    if pid == 0 {
        return false;
    }
    if pid == std::process::id() {
        return true;
    }
    let h = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, 0, pid) };
    if h == 0 {
        return unsafe { GetLastError() } == ERROR_ACCESS_DENIED;
    }
    let mut code = 0u32;
    let ok = unsafe { GetExitCodeProcess(h, &mut code) };
    unsafe { CloseHandle(h) };
    ok != 0 && code == STILL_ACTIVE
}

/// 进程存活 —— **非 Windows 版（2026-10-23）**：`/proc/<pid>` 存在即活。
///
/// 为什么不追求与 Windows 逐位等价：本判据只用于「快照写者是否还在跑」的**保守**判定
/// （宁可当它活着、多等一轮，也不要抢锁并发写）。Linux 的 `/proc` 在进程退出后立刻消失，
/// 比 Windows「句柄未全关仍能打开进程对象」更严格 ⇒ 不会误判为活。
/// ⚠️ 容器里若 `/proc` 未挂载（罕见），`exists()` 恒 false ⇒ 会**提前回收锁**。这是已知降级：
/// 备份功能在容器里本就不启用（见 `free_space`）。
#[cfg(not(windows))]
fn pid_alive(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }
    if pid == std::process::id() {
        return true;
    }
    std::path::Path::new(&format!("/proc/{pid}")).exists()
}

#[cfg(windows)]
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

/// 本地墙钟 —— **非 Windows 版（2026-10-23）**：UTC 秒 + 时区偏移 + 公历换算。
///
/// 时区来源与 `crates/adata_log` 完全一致：`ADATA_TZ_OFFSET_HOURS`（显式整数小时）→
/// `TZ` 含 `Shanghai`/`Asia/` ⇒ +8 → 否则 0（UTC）。**备份在容器里不启用**，
/// 这里做到「同口径不炸」即可，不追求与 GetLocalTime 逐位等价。
#[cfg(not(windows))]
fn now_parts() -> (i32, u32, u32, u32, u32, u32) {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let local = secs + tz_offset_hours() * 3600;
    let days = local.div_euclid(86_400);
    let sod = local.rem_euclid(86_400);
    let (y, mo, d) = civil_from_days(days);
    (
        y,
        mo,
        d,
        (sod / 3600) as u32,
        ((sod % 3600) / 60) as u32,
        (sod % 60) as u32,
    )
}

#[cfg(not(windows))]
fn tz_offset_hours() -> i64 {
    if let Ok(v) = std::env::var("ADATA_TZ_OFFSET_HOURS") {
        if let Ok(h) = v.trim().parse::<i64>() {
            return h.clamp(-12, 14);
        }
    }
    match std::env::var("TZ") {
        Ok(t) if t.contains("Shanghai") || t.contains("Chongqing") || t.contains("Asia/") => 8,
        _ => 0,
    }
}

#[cfg(not(windows))]
fn civil_from_days(z: i64) -> (i32, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    ((y + i64::from(m <= 2)) as i32, m as u32, d as u32)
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
///
/// **非 Windows 版（2026-10-23）**：返回 `None` —— 明确的**能力降级**，不是静默失败：
/// 备份子系统（快照/硬链接/prune）只在本机 Windows 上运行（目标是 G: 机械盘），
/// 实盘容器不需要它。`None` 会让调用侧走「余量未知」分支（该分支已存在，见调用点）。
#[cfg(windows)]
fn free_space(dir: &str) -> Option<u64> {
    let wide: Vec<u16> = dir.encode_utf16().chain(std::iter::once(0)).collect();
    let (mut f, mut tot, mut ft) = (0u64, 0u64, 0u64);
    let ok = unsafe { GetDiskFreeSpaceExW(wide.as_ptr(), &mut f, &mut tot, &mut ft) };
    (ok != 0).then_some(f)
}

#[cfg(not(windows))]
fn free_space(_dir: &str) -> Option<u64> {
    None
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

/// civil_from_days（`days_from_civil` 的逆）：把 days_since_epoch 还原成 `YYYYMMDD`。
/// Q5(c) 自检要造「距今 N 天」的夹具 stamp（相对日期 ⇒ 自检不会随日历过期而失效）。
fn ymd(days: i64) -> String {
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

/// 距今 `ago` 天的 stamp（`YYYYMMDD_HHMMSS`，时刻固定 03:03:03）—— 夹具用。
fn stamp_days_ago(ago: i64) -> String {
    let (y, m, d, ..) = now_parts();
    format!(
        "{}_030303",
        ymd(days_from_civil(y, m as i32, d as i32) - ago)
    )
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
        // 🔴 2026-10-16：**`<stamp>.deleting` 不是快照** —— 它是"删到一半"的中间态
        //    （`delete_snapshot` 先改名再递归删）。`stamp_parts` 对尾部多出来的 `.deleting`
        //    是宽容的（它只解析前 15 个字符）⇒ 不加这条过滤，半删除目录会被 `list`/`verify`/
        //    保留策略**当成一份快照**（单测 `interrupted_delete_leaves_reapable_deleting_dir`
        //    钉住：这条过滤去掉就红）。同理，任何名字不是"恰好 `YYYYMMDD_HHMMSS`"的目录都不认。
        .filter(|e| {
            let n = e.file_name().to_string_lossy().to_string();
            n.len() == 15 && !n.ends_with(DELETING_SUFFIX)
        })
        .filter(|e| e.path().is_dir())
        .filter_map(|e| read_snap(&e.path()))
        .collect();
    v.sort_by(|a, b| b.stamp.cmp(&a.stamp)); // 新 → 旧
    v
}

/// 供硬链接去重使用的「上一份已完成快照」镜像根。
///
/// 🔴 **2026-10-16 实测事故：一份"空镜像"污染了 prev 链 ⇒ 连丢两份全量实拷（~490 GB）**
///
/// 时间线（`_snapshot.json` 实测）：
/// ```text
/// 21:03 → 链接 178,499 / 实拷 31,702 / 0.3G /  211s   ✓ 正常
/// 23:54 → tier=raw, files=0                            ✗ 首版 raw 档 bug 的空档
/// 00:17 → prev=23:54(空)  ⇒ 实拷 113,384 / 245.7G / 4508s   ✗
/// 00:55 → prev=23:54(空，因 00:17 那时还没完成) ⇒ 245.7G / 3851s  ✗
/// 02:55 → prev=00:55(有文件) ⇒ 链接 112,598 / 0.2G /  414s   ✓ 自愈
/// ```
/// ⇒ **机制本身没坏**（03:00 那份证明它仍能链接 112,598 个）；坏的是**选 prev 的判据**：
/// 旧实现只要「最新 + 完整」，于是**0 文件的镜像**照样当选 ⇒ 它的目录索引全空
/// ⇒ 逐文件都判"上一份没有这个文件" ⇒ **全量实拷**（而 `_COMPLETE` 标记为真 ⇒
/// 从外部看是一份"成功的慢快照"，没有任何红灯）。
///
/// 修法两条，缺一不可：
/// ① **镜像必须非空**（`files > 0`）—— 空镜像当 prev 不是"省不了"，而是**负收益**：
///    它让本该链接的全部实拷，代价 = 一次全量。
/// ② **档位必须与本次相同** —— 跨档位镜像的内容集**本就不同**
///    （`raw` 档只有原始层大域；`light` 档没有它们），拿 raw 档当 light 的 prev
///    在语义上就是错的：`light` 里那些"raw 档里没有"的文件会被判成"新增"⇒ 实拷。
///    这条与 ① 独立：即使 raw 档非空，它也不该当 light 的 prev。
fn latest_complete_mirror(dest: &Path, tier: &str) -> Option<PathBuf> {
    list_snaps(dest)
        .into_iter()
        .find(|s| s.complete && s.files > 0 && s.tier == tier)
        .map(|s| s.dir.join(MIRROR))
}

// ---------------------------------------------------------------- 排除 / 实拷判定
/// 🔴 **2026-10-18 老板拍板**：`工作区\`（97 GB 过程文件）排除出快照 ——
/// 它按 `.agents\docs\投资系统总纲.md` 的「§附：文件与工作区约定」本来就是「过程文件，可整体清理」，
/// 不是资产；把它们逐份硬链接进 G 盘既拖慢快照又不增加任何可恢复价值。
/// ⚠️ **但** `工作区\缺陷单\` 必须保留：它是**判据凭据**（六段正文 + 证据 sha256 指纹，
/// 门禁「缺陷单域」D5/D6 靠它证明"结论没被改过"）—— 丢了就再也无法验证历史结论。
/// 例外表语义 = 前缀命中 EXCLUDE 但这些子路径**照进快照**（见 `is_excluded`）。
const EXCLUDE_EXCEPTIONS: &[&str] = &["工作区/缺陷单"];

fn is_excluded(rel: &str) -> bool {
    if EXCLUDE_EXCEPTIONS
        .iter()
        .any(|p| rel == *p || rel.starts_with(&format!("{p}/")))
    {
        return false; // 例外：即使祖先被排除，这条也要进
    }
    EXCLUDE_PREFIXES.iter().any(|p| {
        // 🔴 `_old_` 结尾的条目 = **真前缀**语义（2026-10-28 修：`_old_parquet_v2_` 那条注释一直
        //    声称"前缀匹配 ⇒ 覆盖 _old_parquet_v2_20261017 等"，但按边界匹配（`p` 或 `p/`）**永远匹配不到**
        //    （实际名字是 `_old_parquet_v2_20261017`，不是 `_old_parquet_v2_/…`）⇒ 那条一直是**哑条目**。
        //    加密旧库改名 `_old_ducklake_crypto_20261028` 也走同一形态，故把语义补齐而不是再写死全名。
        //    判据 = `exclude_prefixes_cover_relocated_old_lakes`。
        if p.ends_with('_') {
            return rel.starts_with(p);
        }
        rel == *p || rel.starts_with(&format!("{p}/"))
    })
}

/// 已封口段：`logs/<day>/seg-<key>-<NNNN>.jsonl`（**不含** `.tmp`；与 `scripts/v2/日志.py` 的
/// `SEG_NAME_RE` 同口径）。这是 logs 下**唯一**可硬链接的形态 —— 判据是「封口后不再改」，
/// 不是「它是个 .jsonl」。
fn is_sealed_segment(rel: &str) -> bool {
    if !rel.starts_with("logs/") {
        return false;
    }
    let name = rel.rsplit(['/', '\\']).next().unwrap_or("");
    let Some(rest) = name.strip_prefix("seg-") else {
        return false;
    };
    let Some(body) = rest.strip_suffix(".jsonl") else {
        return false;
    };
    let Some(i) = body.rfind('-') else {
        return false;
    };
    let seq = &body[i + 1..];
    seq.len() == 4 && seq.chars().all(|c| c.is_ascii_digit())
}

/// 快照**跳过**的文件（不进快照、连字节都不拷）：日志的**在写段** `*.jsonl.tmp`。
///
/// 为什么跳过而不是实拷：`.tmp` 正在被写入 ⇒ 快照里会出现**半截段**（读者/判据没法用）；
/// 它迟早被封口成 `.jsonl`、由下一份快照正常纳入 ⇒ 代价只是「当天最后一截日志不在快照里」，
/// 比拷半截干净。**跳过必须被计数**（`skipped_inflight`），不许静默。
///
/// 口径（2026-10-17 定）：logs 下**只**纳入 ① 已封口段（可硬链接）② `_seal/*.json` 指纹 ③ `.ops_*` 状态 ④ README；
/// 其余（旧的 `<run_id>.jsonl` 与 `.N` 后备、在写 `.tmp`）**一律跳过**。
///
/// 🔴 为什么连旧布局也跳过（而不是"既然进档了就都进"）：迁移前的 `logs/` 有 **4.5 万+ 个小文件**，
/// 把它们塞进快照正是 2026-10-15 那次「78 分钟才 8.8%、备份停摆」的成因；而它们在 2026-10-15~10-17 的
/// 口径下**本来就不进档**（老板批 b）⇒ 跳过**不比之前差**，历史仍可在在役目录里原样读。
/// 代价明示：恢复后 logs 里是**封口段 + 指纹**，没有迁移前的旧文件（要那些只能靠旧快照/在役目录）。
fn skip_in_backup(rel: &str) -> bool {
    if !rel.starts_with("logs/") {
        return false;
    }
    let name = rel.rsplit(['/', '\\']).next().unwrap_or("");
    if name == "README.md" || rel.starts_with("logs/_seal/") || name.starts_with(".ops_") {
        return false; // 指纹台账 / 台账状态 / 资产说明：小文件，实拷
    }
    !is_sealed_segment(rel)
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
    // logs/**（2026-10-17 分段不可变日志定稿）：**只有已封口段**（`seg-<key>-<NNNN>.jsonl`）可硬链接 ——
    // 它由 `.tmp` + fsync + rename 产生（新 inode），封口后一个字节都不改（门禁 L10 的机械保证）。
    // 其余一律实拷：`.jsonl.tmp`（在写，且被 skip_in_backup 直接跳过）、旧的 `<run_id>.jsonl`
    // （进程存活期持续 append + 轮转 .1/.2 = 就地改写）、`_seal/*.json`（封口指纹，读改写）、
    // `logs/.ops_*.json`（回看台账状态，读改写）。
    if rel.starts_with("logs/") {
        return !is_sealed_segment(rel);
    }
    // dsh_sessions/**（2026-10-12 回看模块的会话归档资产）：对话/轨迹是**就地重写**型
    // （open(w) 截断重写同一 inode；索引/状态每次采集都重写）—— 硬链接会让旧快照跟着变，
    // 故与 logs 同口径一律实拷。体量见 dsh_sessions/README.md（当前 ~60 MB）。
    if rel.starts_with("dsh_sessions/") {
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
    /// 日志在写段（`logs/**/*.jsonl.tmp`）：跳过但**必须计数上报**（2026-10-17）
    skipped_inflight: Vec<Value>,
    skipped_inflight_n: u64,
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

/// 诊断开关：`ADATA_BACKUP_TRACE=1` ⇒ `walk` 每进一个目录向 **stderr** 打一行（无缓冲 ⇒ 立即可见）。
///
/// 🔴 **为什么留成常驻开关而不是临时 patch**（BACKUP-HANG-20261014，2026-10-14）：
/// `backup auto/snapshot` 的挂死是**「0 CPU + 0 I/O 增长 + 输出为空」**型 ——
/// 没有任何输出，所以"卡在哪"只能靠**加探针再复现**；而临时 patch 一旦撤掉，
/// 下次复发又要重做一遍。留成 env 开关：**一次复现就能定位到具体目录**，代价是默认零开销
/// （`OnceLock` 只读一次环境变量，关闭时不产生任何输出）。
fn backup_trace() -> bool {
    static F: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *F.get_or_init(|| {
        std::env::var("ADATA_BACKUP_TRACE")
            .map(|v| v == "1" || v == "true")
            .unwrap_or(false)
    })
}

// ── 进度管道（BACKUP-HANG-20261014）：让"慢"与"停"从**外部**可区分 ──────────────────
use std::sync::atomic::{AtomicI64, AtomicU64, Ordering};

/// 已推进的项数（目录粒度 + 文件粒度不细分；只看**动不动**）。
static BACKUP_PROGRESS: AtomicU64 = AtomicU64::new(0);
/// 上一次心跳的 epoch 秒（`walk` 单线程写，看门狗只读 ⇒ 用原子即可，无需锁）。
static LAST_BEAT: AtomicI64 = AtomicI64::new(0);

fn unix_secs() -> i64 {
    std::time::SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// 推进一次进展并返回累计值（`walk` 与拷贝循环共用同一条管道）。
fn progress_bump(n: u64) -> u64 {
    BACKUP_PROGRESS.fetch_add(n, Ordering::Relaxed) + n
}

/// 🔴 看门狗：**`backup` 最贵的失效模式不是"崩"，是"不动了还什么都不说"**。
///
/// 缺省 `ADATA_BACKUP_STALL_SECS=900`（15 分钟**完全零进展**才判停；正常整仓快照只需 2~3 分钟，
/// 见 2026-10-14 实测 10:19/10:56/11:16 三次）。判停时：
/// ① 打红字（含已推进项数、已用时长、目标目录）；② 落 `dest\.aborted-<epoch>` 标记；
/// ③ `adata_log::finish(1)` + `std::process::exit(1)` —— 让"停"变成**外部判据能发现的终态**，
///    （**rc=1 而不是 3**：本仓契约里 3 = `db_locked`，看门狗若也用 3 会与真实 db_locked 撞码 ——
///     见下方 `exit(1)` 处的长注释）
/// 而不是一个永远转圈、还占着 `md_tools.exe` 的进程。
/// `ADATA_BACKUP_STALL_SECS=0` 显式关闭（诊断用）。
fn spawn_watchdog(dest: PathBuf) {
    let stall = std::env::var("ADATA_BACKUP_STALL_SECS")
        .ok()
        .and_then(|v| v.parse::<u64>().ok())
        .unwrap_or(900);
    if stall == 0 {
        return;
    }
    let dest_for_msg = dest.clone();
    std::thread::spawn(move || {
        let t0 = Instant::now();
        let mut last = BACKUP_PROGRESS.load(Ordering::Relaxed);
        let mut quiet_since = Instant::now();
        loop {
            std::thread::sleep(std::time::Duration::from_secs(30));
            let cur = BACKUP_PROGRESS.load(Ordering::Relaxed);
            if cur != last {
                last = cur;
                quiet_since = Instant::now();
                continue;
            }
            let quiet = quiet_since.elapsed().as_secs();
            if quiet >= stall {
                let msg = format!(
                    "[backup] 🔴 **无进展 {quiet}s**（阈值 {stall}s，ADATA_BACKUP_STALL_SECS 可调）\
                     ⇒ 判定为停住并主动中止：已推进 {cur} 项 / 已用 {:.0}s / 目标 {}。\
                     排查见 .agents\\docs\\已知陷阱.md「BACKUP-HANG」条。",
                    t0.elapsed().as_secs_f64(),
                    dest_for_msg.display()
                );
                out(&msg);
                let _ = fs::write(
                    dest_for_msg.join(format!(".aborted-{}", unix_secs())),
                    msg.as_bytes(),
                );
                // ⚠️ **必须用 rc=1，不能用 3**（2026-10-14 自查发现）：本仓退出码契约里
                // **3 = `db_locked`**（见 .agents\docs\CLI接口规范.md），而 rc=3 在
                // 04:37/09:20/10:28/16:23 都真实出现过（那是旧的 db_locked）。
                // 看门狗若也用 3，就会被读成"被数据库锁挡住"——**这正是本仓最忌讳的
                // "两种不同性质的东西共用一个信号"**。改用 1（failed），并用
                // `dest\.aborted-<epoch>` 标记 + 上面那行红字承担"是看门狗判的停"这个信息。
                // `process::exit` **跳过 Drop** ⇒ `AutoLock` 的清理不会跑。
                // 不清则 `.auto.lock` 残留 **30 分钟**（`AutoLock::acquire` 的陈旧阈值），
                // 期间每一个 `backup auto` 都判 `locked` 秒退 ⇒ 备份出现 30 分钟真空期。
                // 只删"内容 PID == 自己"的那份（别的进程持锁时绝不能碰）。
                // 2026-10-23：改用 `marker_pid` 解析（锁内容首行 = 裸 pid，其后有 `pid=`/`started=`
                // 行 ⇒ 旧的 `s.trim() == pid` 精确比对会失配、留下陈旧锁把后续 auto 全堵住）。
                let lock = dest_for_msg.join(".auto.lock");
                if let Ok(s) = fs::read_to_string(&lock)
                    && marker_pid(&s) == Some(std::process::id())
                {
                    let _ = fs::remove_file(&lock);
                }
                adata_log::finish(1);
                std::process::exit(1);
            }
        }
    });
}

fn walk(dir: &Path, rel: &str, tier: &str, prev: Option<&Path>, plan: &mut Plan) {
    // ── 进展计数 + 心跳（BACKUP-HANG-20261014 的正面修法）────────────────────────────
    // 实测（2026-10-14）：`backup snapshot` 以 **~1% CPU / 0 读字节 / ~15 秒每目录** 的速率在推进，
    // 而扫描阶段**完全没有任何输出** ⇒ 从外部看"慢"与"死"**一模一样**，于是它被连续强杀 5 次
    // （见 工作区\期货链路修复_20261014\缺陷单_BACKUP-HANG-20261014.md），
    // 留下 `_INCOMPLETE` + 陈旧 `.auto.lock` + **被占住的 `md_tools.exe`（连带堵住制品重建）**。
    // 这里每 ≥5 秒打一行**心跳**（走 `out()` ⇒ stderr + flush，不污染 --json 的 stdout）。
    let seen = progress_bump(1);
    let now = unix_secs();
    if now.saturating_sub(LAST_BEAT.swap(now, Ordering::Relaxed)) >= 5 {
        out(&format!(
            "[backup] 扫描中：已过 {seen} 个目录/文件（{rel}）"
        ));
    }
    if backup_trace() {
        use std::io::Write as _;
        // stderr 在 Rust 里是**无缓冲**的 ⇒ 挂死时这一行一定已经落盘，能当"最后进入的目录"
        let _ = writeln!(std::io::stderr(), "[trace] walk -> {rel}");
    }
    let rd = match fs::read_dir(dir) {
        Ok(r) => r,
        Err(e) => {
            plan.unreadable.push(format!("{rel}: {e}"));
            return;
        }
    };
    // ── 🔴 上一份镜像的**目录级索引**（BACKUP-HANG-20261014 的真正修法）───────────────────
    // 旧写法：对**每一个源文件**做 `fs::metadata(prev.join(rel))` —— 在真树上就是 **11 万次
    // "按完整路径查一个冷文件"**。2026-10-14 实测：G: 卷上**冷路径查找 46~824 ms/次**（热 0.01 ms，
    // 而对照卷 C: 冷查找 0.12 ms）⇒ 扫描阶段从"秒级"退化到"十几分钟到几小时"，
    // 从外部看与**挂死**完全一样（0 CPU 增长、无输出）。
    // 改法：**每个目录只枚举一次**镜像里的同名目录（`read_dir` 走批量索引读取，
    // 实测 132 项 0.08 ms），把 size+mtime 读进内存表，后续逐文件只查表。
    // ⇒ 冷路径查找从 **11 万次** 降到 **1.1 万次目录枚举**（数量级下降，语义**逐字不变**：
    //    仍是"镜像存在同名文件 且 size 与 mtime 都相等 ⇒ 可硬链接"，否则实拷）。
    let prev_dir: Option<PathBuf> =
        prev.map(|p| p.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR)));
    let prev_index: Option<std::collections::HashMap<std::ffi::OsString, (u64, SystemTime)>> =
        prev_dir.as_ref().and_then(|pd| {
            let rd = fs::read_dir(pd).ok()?;
            Some(
                rd.filter_map(|e| e.ok())
                    .filter_map(|e| {
                        let md = e.metadata().ok()?;
                        if md.is_file() {
                            Some((e.file_name(), (md.len(), mtime_of(&md))))
                        } else {
                            None
                        }
                    })
                    .collect(),
            )
        });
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
        // 🔴 档位过滤（2026-10-15 老板批 a）：原始层大域**单列 `raw` 档**。
        //    判定见 `tier_skip()` —— 关键是**祖先目录必须放行**（首版把祖先也剪了 ⇒ 实测 0 文件）。
        if tier_skip(&child_rel, tier) {
            continue;
        }
        let md = match e.metadata() {
            Ok(m) => m,
            Err(err) => {
                plan.unreadable.push(format!("{child_rel}: {err}"));
                continue;
            }
        };
        // 🔴 2026-10-17 三层架构迁移：**Windows junction 必须跟随，不能跳过**（实测高危）。
        //    起因：E:\A-data\parquet_v2\{raw,1min,etf,...} 已改成指向
        //    D:\A-data\{raw,fact\} 的 **junction**，而 `is_symlink()` 对 junction 返回 **true**
        //    ⇒ 旧代码把 **16 个子目录全部跳过** ⇒ dry-run 实测输出只有
        //    `[warn] 符号链接已跳过（未跟随）: parquet_v2/raw` 等 16 行，
        //    而 **D 盘那 52 GB（原始层 + 事实层）一个字节都不进快照** ✗✗
        //    —— 这是**最危险的那种假绿**：快照会"成功"、清单也"完整"，
        //    但备份的核心数据全不在里面（且 warn 只出现在尾部，容易滑过）。
        //    判据：**目录链接**（junction / 目录 symlink）⇒ **跟随**（`metadata()` 本就跟随 ⇒ `is_dir()` 为真）；
        //         **文件链接** ⇒ 仍跳过（可能是工具态/重复数据的指针）。
        //    ⚠️ 跨卷（D→G）**不能硬链接** ⇒ D 盘数据每份快照按 (size, mtime) 增量**实拷**：
        //       首次 ~52 GB，之后只拷新增/变更（原始层天天新增小文件，但旧文件不变 ⇒ 增量可控）。
        //    ⚠️ 已知边界：**不防 junction 自环**（本项目不建循环 junction；若将来建了，
        //       这里会无限递归 —— 真需要时加"已访问 canonical 集合"）。
        if md.file_type().is_symlink() && !md.is_dir() {
            plan.symlinks.push(child_rel);
            continue;
        }
        if md.is_dir() {
            plan.dirs += 1;
            walk(&e.path(), &child_rel, tier, prev, plan);
            continue;
        }
        let size = md.len();
        // 在写段（logs/**/*.jsonl.tmp）**跳过**：半截段不进快照；跳过计数进 skipped_inflight（可见）
        if skip_in_backup(&child_rel) {
            // ⚠️ 计数**必须**给（跳过不许静默），但清单**只留前 50 条**：迁移前的旧日志有 4.5 万+ 个文件，
            // 全塞进清单会让 manifest 涨到几 MB（清单是快照的一部分，读它的工具都会变慢）。
            plan.skipped_inflight_n += 1;
            if plan.skipped_inflight.len() < 50 {
                plan.skipped_inflight.push(json!({
                    "path": child_rel,
                    "bytes": size,
                    "note": "日志非已封口段（在写 .tmp / 迁移前旧布局）⇒ 跳过；封口段由下一份快照纳入",
                }));
            }
            continue;
        }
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
            // 查**目录级索引**（见上方 prev_index 的说明）—— 不再做逐文件冷路径查找
            match (&prev_dir, &prev_index) {
                (Some(pd), Some(idx)) => match idx.get(&e.file_name()) {
                    Some((plen, pmt)) if *plen == size && *pmt == mtime_of(&md) => {
                        Some(pd.join(&name))
                    }
                    _ => None,
                },
                _ => None,
            }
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
/// 瞬态错误：文件在**遍历之后、拷贝之前**消失（或短暂不可读）—— 并发写方造成的
/// （`parquet_v2` 的 `.tmp` → `os.replace`、`lake-maintain` 清无引用文件、日志 prune）。
///
/// 🔴 **2026-10-16 修复（实测事故，这是"快照停摆"的直接根因）**：21:07 之后**所有**快照
/// 都是 `_COMPLETE=False`，而报错是 `ERROR: 系统找不到指定的文件。 (os error 2)`
/// （实测跑到 `18,289/112,887` 就停）。根因 = `copy_file` 里的 `File::open(src)?`
/// **直接冒泡** ⇒ 只要有一个瞬态文件就崩掉整个快照。而 17:00 的 main 期间 `.tmp` 文件
/// 大量出现/消失 ⇒ **⑨ 快照必崩** ⇒ 备份实质停摆。
///
/// 口径：瞬态文件**跳过不拷**（它本来就不该进快照 —— 是写入中间态），但**留痕**
/// （`link_fallback_first_error` 会记下第一个），**不让整个快照陪葬**。
///
/// 实现：`copy_file` 的错误类型是 `Box<dyn Error>` ⇒ 用 downcast 取回 `io::Error` 再判 kind；
/// 非 IO 错误一律视为**真错误**（必须冒泡）。
fn is_transient(e: &(dyn std::error::Error + 'static)) -> bool {
    e.downcast_ref::<std::io::Error>().is_some_and(|io| {
        matches!(
            io.kind(),
            std::io::ErrorKind::NotFound | std::io::ErrorKind::PermissionDenied
        )
    })
}

/// 一次 `materialize` 的结果（🔴 2026-10-16：**必须把"跳过"与"实拷"分开**）。
///
/// 起因（实测）：瞬态文件跳过是**对**的（别为 `.tmp` 陪葬整个快照），但它被当成"实拷"记账后
/// 会造出**自相矛盾的清单** —— 实测 `20261016_082709`：清单写 `files=122,099`、
/// 树里实际 **120,063**（差 2,036 个在扫描后被删的瞬态文件，被计成"已拷"并按计划大小记了字节）
/// ⇒ 这一份**永远过不了 `verify`**（"文件数不符/字节数不符"），而它看起来只是一次"成功"的快照。
/// 口径：`files` 只记**真落盘**的份数（copied + linked），跳过数**单列**进清单
/// （`files_skipped_transient`），判据侧照样看得见（`质检\备份体检.py` B10）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Mat {
    Linked,
    Copied,
    Skipped,
}

fn materialize(
    it: &Item,
    dst: &Path,
    first_err: &mut Option<String>,
) -> Result<(Mat, bool), Box<dyn std::error::Error>> {
    match &it.link_from {
        Some(p) => {
            if let Some(par) = dst.parent() {
                fs::create_dir_all(par)?;
            }
            match fs::hard_link(p, dst) {
                Ok(()) => Ok((Mat::Linked, false)),
                Err(e) => {
                    // 跨卷/不支持 → 退回实拷（不静默丢失），但必须留痕：回退率异常即去重失效
                    if first_err.is_none() {
                        *first_err = Some(format!("{}: {e}", it.rel));
                    }
                    match copy_file(&it.src, dst, it.mtime) {
                        Ok(()) => Ok((Mat::Copied, true)),
                        Err(e2) if is_transient(e2.as_ref()) => Ok((Mat::Skipped, true)),
                        Err(e2) => Err(e2),
                    }
                }
            }
        }
        None => match copy_file(&it.src, dst, it.mtime) {
            Ok(()) => Ok((Mat::Copied, false)),
            Err(e) if is_transient(e.as_ref()) => Ok((Mat::Skipped, false)),
            Err(e) => Err(e),
        },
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
/// 时间桶稀疏化 + full 档限份数 + label 保护 + 24h 保护期 + **总量硬上限** → 返回应删除的 stamp 列表
///
/// 现行策略（**2026-10-16 老板拍板**，起因：212 份快照 / 1410 万文件压在 G: 机械盘上，
/// 每份快照的成本 ∝ 全树文件数 ⇒ 份数必须有界）：
///
/// | 年龄 | 规则 |
/// |:--|:--|
/// | ≤ 1 天（24h 保护期，含未完成） | **全留**（并发写入中的快照不得被抽走） |
/// | 1~7 天 | **每天最多 `RETENTION_PER_DAY_SHORT` 份**（同日取最新） |
/// | 7~30 天 | 每天 1 份 |
/// | 30~180 天 | 每周 1 份 |
/// | > 180 天 | 每月 1 份 |
/// | 总数 | light 档非 label 完整档 **≤ `RETENTION_MAX_LIGHT` 份**（超出按最旧优先砍，桶选择之后） |
///
/// `raw` 档只保最新 2 份；`full` 档按 `keep_full` 限份；label 档永不自动删。
fn retention_deletes(snaps: &[Snap], keep_full: usize, include_labeled: bool) -> Vec<String> {
    let (ty, tmo, td, ..) = now_parts();
    let today = days_from_civil(ty, tmo as i32, td as i32);
    let mut keep: std::collections::HashSet<String> = std::collections::HashSet::new();
    // 1~7 天窗口：按「天」计数，每天最多 RETENTION_PER_DAY_SHORT 份（snaps 新→旧 ⇒ 先到先得 = 取最新）
    let mut short_day: std::collections::HashMap<i64, usize> = std::collections::HashMap::new();
    let mut seen_day = std::collections::HashSet::new();
    let mut seen_week = std::collections::HashSet::new();
    let mut seen_month = std::collections::HashSet::new();
    let mut full_seen = 0usize;
    // raw 档（原始层大域；2026-10-15 老板批 a）的份数游标 —— 只保最新 2 份，见下
    let mut raw_seen = 0usize;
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
        if s.tier == "raw" {
            // raw 档 = 原始层大域专用（每周跑一次；2026-10-15 老板批 a）⇒ **只保最新 2 份**。
            // 为什么不走下面的桶逻辑：那是给"每天跑"的档设计的（<7 天全留）⇒ 每周跑会按周
            // 积累（4 份/月），而原始层体量大、又是低频资产 ⇒ 2 份（约 2 周）足够。
            // 硬编码不加入口：避免参数面膨胀（将来要调再开 `--keep-raw`）。
            raw_seen += 1;
            if raw_seen > 2 {
                continue; // 超份数 → 不保护
            }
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
            // 2026-10-16 起：1~7 天不再"全留"，而是每天 ≤ RETENTION_PER_DAY_SHORT 份
            let c = short_day.entry(days).or_insert(0);
            *c += 1;
            *c <= RETENTION_PER_DAY_SHORT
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

    // 总量硬上限（桶选择之后）：只算 light 档、非 label、**完整**的"已入选"档，最旧优先砍。
    // ⚠️ 顺序敏感：`snaps` 是新→旧，`split_off(N)` 留下前 N（最新 N 份）、返回更旧的尾巴。
    let mut survivors: Vec<String> = snaps
        .iter()
        .filter(|s| s.complete && s.tier == "light" && s.label.is_none() && keep.contains(&s.stamp))
        .map(|s| s.stamp.clone())
        .collect();
    if survivors.len() > RETENTION_MAX_LIGHT {
        for stamp in survivors.split_off(RETENTION_MAX_LIGHT) {
            keep.remove(&stamp);
        }
    }

    snaps
        .iter()
        .filter(|s| !keep.contains(&s.stamp))
        .map(|s| s.stamp.clone())
        .collect()
}

/// 递归删除一份快照（**逐条目报进展**）—— 返回删除的条目总数。
///
/// 🔴 **为什么不能用 `fs::remove_dir_all`**（2026-10-16 事故，实测）：
/// 它是一次性阻塞调用，删一份 3 万文件的快照在 G:（3TB 机械盘）上要 **900 s 以上**，
/// 而这期间 `BACKUP_PROGRESS` 一动不动 ⇒ 看门狗（`ADATA_BACKUP_STALL_SECS=900`）判"停住"
/// ⇒ `exit(1)`。后果三连：① 快照**本体早已落盘完成**（清单/`_COMPLETE` 齐全、`verify` rc=0），
/// 计划任务却天天报 rc=1；② `.auto.lock` 因 `process::exit` 跳过 `Drop` 而残留 30 分钟；
/// ③ **prune 六天没成功过一次**（10-09 的三份该收成一份，卡着没删）。
/// 本实现每删一个条目 `progress_bump(1)` ⇒ "慢但在动"与"真卡住"重新可分。
///
/// 🔴 **先改名成 `<stamp>.deleting` 再删**（同日第二处修复）：删除是**多小时级**的长活
/// （实测 3 万文件 ≈ 40 分钟），中途被中断（看门狗/关机/手工杀）会留下
/// **有 `_snapshot.json` + `_COMPLETE` 但内容删了一半**的目录 —— 它**看起来是完整快照**
/// （`list` 会列它、`verify` 会核它并报"文件数不符"），而**任何回收判据都够不着**
/// （`stale_incomplete_orphans` 只认带 `_INCOMPLETE` 的目录）。实测 `20261009_083909` 就是这样，
/// 只能手工 `rmdir` 清掉。改名是一次瞬时元数据操作 ⇒ 半删除状态天然"不是快照"（名字解析不出 stamp），
/// 崩溃残留由 `stale_deleting_dirs` 兜。
fn delete_snapshot(dir: &Path) -> Result<u64, Box<dyn std::error::Error>> {
    let mut n = 0u64;
    let target = if dir.exists() {
        let name = dir
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        if name.ends_with(DELETING_SUFFIX) {
            dir.to_path_buf()
        } else {
            let tagged = dir.with_file_name(format!("{name}{DELETING_SUFFIX}"));
            match fs::rename(dir, &tagged) {
                Ok(()) => {
                    // 落一个"从这一刻起在删"的标记：① 刷新目录 mtime（判据据此区分"正在删"与"被打断"，
                    // 否则刚改名的目录会带着**几天前的旧 mtime** 被误判成崩溃残留）；
                    // ② 人读时一眼看出这是删除中间态。删除过程会把它一起删掉（无害）。
                    let _ = fs::write(tagged.join(".deleting-since"), unix_secs().to_string());
                    tagged
                }
                // 改名失败（被占用等）⇒ 退回原路径删（不假装成功，行为与旧版一致）
                Err(_) => dir.to_path_buf(),
            }
        }
    } else {
        dir.to_path_buf()
    };
    delete_tree(&target, &mut n)?;
    Ok(n)
}

/// 崩溃残留的 `.deleting` 目录扫描（超阈值仍未删完 ⇒ 重新排进 prune 待删清单）。
fn stale_deleting_dirs(dest: &Path, now: SystemTime, max_age_days: i64) -> Vec<(String, i64)> {
    let mut out_v: Vec<(String, i64)> = Vec::new();
    let Ok(rd) = fs::read_dir(dest) else {
        return out_v;
    };
    for e in rd.flatten() {
        let p = e.path();
        if !p.is_dir() {
            continue;
        }
        let name = e.file_name().to_string_lossy().to_string();
        if !name.ends_with(DELETING_SUFFIX) {
            continue;
        }
        // 年龄取目录 mtime：删除过程每删一批就刷新它 ⇒ **正在删的不会被误判**
        let Ok(mt) = e.metadata().and_then(|m| m.modified()) else {
            continue;
        };
        let age_days = match now.duration_since(mt) {
            Ok(d) => (d.as_secs() / 86_400) as i64,
            Err(_) => 0,
        };
        if age_days > max_age_days {
            out_v.push((name, age_days));
        }
    }
    out_v.sort_by(|a, b| b.0.cmp(&a.0));
    out_v
}

/// `delete_snapshot` 的递归体：**后序**删除（先内容、后目录），每删一项记一次进展 + 心跳。
fn delete_tree(dir: &Path, n: &mut u64) -> Result<(), Box<dyn std::error::Error>> {
    let rd = match fs::read_dir(dir) {
        Ok(r) => r,
        // 并发 prune / 已被删 ⇒ 当成删干净（幂等，不报错）
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(e.into()),
    };
    for ent in rd {
        let ent = match ent {
            Ok(e) => e,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e.into()),
        };
        let p = ent.path();
        let is_dir = ent.file_type().map(|t| t.is_dir()).unwrap_or(false);
        if is_dir {
            delete_tree(&p, n)?;
        } else {
            remove_file_force(&p)?;
        }
        *n += 1;
        progress_bump(1);
        if n.is_multiple_of(5000) {
            out(&format!("[backup] 删除中：已删 {} 项", thousands(*n)));
        }
    }
    match fs::remove_dir(dir) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(e) => return Err(e.into()),
    }
    Ok(())
}

/// 删单个文件：遇只读属性先清（Windows）。
/// 为什么需要：`fs::copy` 在 Windows 上会连**属性**一起拷（CopyFileEx 语义）⇒ 源侧只读文件
/// 在快照里也是只读 ⇒ 裸 `fs::remove_file` 报 `Access is denied`。
/// 旧的 `fs::remove_dir_all` 内部会处理这件事，我们换成自研递归后必须自己补上，
/// 否则 prune 会从"慢"变成"直接失败"。
fn remove_file_force(p: &Path) -> std::io::Result<()> {
    match fs::remove_file(p) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => {
            if let Ok(md) = fs::metadata(p) {
                let mut perm = md.permissions();
                if perm.readonly() {
                    #[allow(clippy::permissions_set_readonly_false)]
                    perm.set_readonly(false);
                    let _ = fs::set_permissions(p, perm);
                    return fs::remove_file(p);
                }
            }
            Err(e)
        }
        Err(e) => Err(e),
    }
}

// ---------------------------------------------------------------- Q5(c)：孤儿不完整档回收
/// 一个「孤儿不完整档」：有 `_INCOMPLETE`、**无** `_snapshot.json`、且标记已老于阈值。
#[derive(Debug, Clone, PartialEq, Eq)]
struct Orphan {
    stamp: String,
    /// `_INCOMPLETE` 标记的年龄（天，向下取整）
    age_days: i64,
}

/// 孤儿档扫描结果：`candidates` = 待删（标记超阈值）；`scanned` = 命中外形（有 `_INCOMPLETE`、无清单）
/// 的**全部**份数 —— 打印/JSON 一律带上它，避免「没报 ≠ 没有」（本仓栽过这类静默）。
struct OrphanScan {
    candidates: Vec<Orphan>,
    scanned: usize,
}

/// Q5(c)（2026-10-15，老板已批）：扫出**孤儿不完整档** ——
/// `_INCOMPLETE` 标记存在 且 无 `_snapshot.json` 且 标记 mtime 早于 `max_age_days` ⇒ 待删。
///
/// 四条边界（每条都有自检/理由）：
/// ① **缺 `_INCOMPLETE` 的目录一律不碰** —— 可能是人工放进来的别的东西（快照根目录下不该有，
///    但"凭 mtime 就删"是错误的默认），也不接受空目录被顺带清掉；
/// ② **有 `_snapshot.json` 的一律不碰** —— 完整/半完整档走保留策略（`retention_deletes`），不归本规则；
/// ③ 目录名必须能按 `stamp_parts` 解析（不是快照目录名 ⇒ 不碰）；
/// ④ 年龄取 **`_INCOMPLETE` 标记自身的 mtime**：写方开打时创建它、完成时删掉它 ⇒
///    「有标记 + 标记很老」= 这份快照早已死掉（快照实测 68~69 分钟，孤儿按天计不会误伤在跑的）。
///    不用**目录** mtime 的理由：Windows 上目录 mtime 只在直属条目增删时刷新（写 `repo/**` 刷不到它）、
///    且 std 没有设置目录 mtime 的接口 ⇒ 判据将**无法自检**（本仓纪律：不能变红的自检不算交付）。
///    解析不出 mtime（权限/竞态）⇒ **跳过**（保守，宁可不删）。
fn stale_incomplete_orphans(dest: &Path, now: SystemTime, max_age_days: i64) -> OrphanScan {
    let mut candidates: Vec<Orphan> = Vec::new();
    let mut scanned = 0usize;
    let Ok(rd) = fs::read_dir(dest) else {
        return OrphanScan {
            candidates,
            scanned,
        };
    };
    for e in rd.flatten() {
        let p = e.path();
        if !p.is_dir() {
            continue;
        }
        let stamp = e.file_name().to_string_lossy().to_string();
        if stamp_parts(&stamp).is_none() {
            continue; // ③ 不是快照目录名
        }
        if !p.join(INCOMPLETE).exists() || p.join(MANIFEST).exists() {
            continue; // ①②
        }
        scanned += 1;
        let Ok(mt) = fs::metadata(p.join(INCOMPLETE)).and_then(|m| m.modified()) else {
            continue; // ④ 取不到 mtime ⇒ 不删
        };
        // 未来时间（时钟回拨）⇒ duration_since 报错 ⇒ 记 0 天（同样是不删）
        let age_days = match now.duration_since(mt) {
            Ok(d) => (d.as_secs() / 86_400) as i64,
            Err(_) => 0,
        };
        if age_days > max_age_days {
            candidates.push(Orphan { stamp, age_days });
        }
    }
    candidates.sort_by(|a, b| b.stamp.cmp(&a.stamp)); // 新 → 旧（与 list_snaps 同序）
    OrphanScan {
        candidates,
        scanned,
    }
}

/// prune 的计划：**保留策略**待删 + **孤儿不完整档**待删 + **过期中止标记**待删（只算不删）。
struct PrunePlan {
    /// 计划时点的快照份数（`list_snaps` 可见的那些；孤儿档不在其中）
    n_snaps: usize,
    /// `(stamp, tier, 逻辑字节)`
    retention: Vec<(String, String, u64)>,
    orphans: Vec<Orphan>,
    /// 命中外形（有 `_INCOMPLETE`、无清单）的**全部**份数 —— 用于"没报 ≠ 没有"
    orphans_scanned: usize,
    /// 过期的 `.aborted-<epoch>` 中止标记：`(文件名, 年龄天)`
    stale_aborted: Vec<(String, i64)>,
    /// 崩溃残留的 `<stamp>.deleting` 目录：`(目录名, 年龄天)`
    stale_deleting: Vec<(String, i64)>,
}

/// `.aborted-<epoch>`（看门狗中止标记）的扫描 —— 只挑**老**标记回收。
///
/// 与 `stale_incomplete_orphans` 的分工：那个认**目录**（快照残骸），这个认**文件**（中止标记）。
/// 边界：① 名字必须恰好是 `.aborted-` + 纯数字（别的东西一概不碰）；
/// ② 年龄取文件自身 mtime，取不到就跳过（保守，宁可不删）。
/// 为什么要回收：中止标记**没有别的回收者** ⇒ 看门狗每判停一次就留一个、永久累积。
fn stale_aborted_markers(dest: &Path, now: SystemTime, max_age_days: i64) -> Vec<(String, i64)> {
    let mut marks: Vec<(String, i64)> = Vec::new();
    let Ok(rd) = fs::read_dir(dest) else {
        return marks;
    };
    for e in rd.flatten() {
        let p = e.path();
        if !p.is_file() {
            continue;
        }
        let name = e.file_name().to_string_lossy().to_string();
        let Some(rest) = name.strip_prefix(".aborted-") else {
            continue;
        };
        if rest.is_empty() || !rest.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let Ok(mt) = e.metadata().and_then(|m| m.modified()) else {
            continue;
        };
        let age_days = match now.duration_since(mt) {
            Ok(d) => (d.as_secs() / 86_400) as i64,
            Err(_) => 0, // 时钟回拨 ⇒ 当新，不删
        };
        if age_days > max_age_days {
            marks.push((name, age_days));
        }
    }
    marks.sort_by(|a, b| b.0.cmp(&a.0)); // 新 → 旧
    marks
}

fn prune_plan(
    dest: &Path,
    keep_full: usize,
    include_labeled: bool,
) -> Result<PrunePlan, Box<dyn std::error::Error>> {
    let snaps = list_snaps(dest);
    let mut retention = Vec::new();
    for stamp in retention_deletes(&snaps, keep_full, include_labeled) {
        let s = snaps
            .iter()
            .find(|x| x.stamp == stamp)
            .ok_or_else(|| format!("internal: {stamp} 不在快照列表"))?;
        retention.push((s.stamp.clone(), s.tier.clone(), s.bytes_total));
    }
    let scan = stale_incomplete_orphans(dest, SystemTime::now(), STALE_INCOMPLETE_DAYS);
    Ok(PrunePlan {
        n_snaps: snaps.len(),
        retention,
        orphans: scan.candidates,
        orphans_scanned: scan.scanned,
        stale_aborted: stale_aborted_markers(dest, SystemTime::now(), STALE_ABORTED_DAYS),
        stale_deleting: stale_deleting_dirs(dest, SystemTime::now(), DELETING_STALE_DAYS),
    })
}

/// 一次 `prune` 执行的结果（2026-10-16 加**时间闸**后不再是单个 u64：要能回答
/// "这一窗口删了几份 / 还剩几份 / 是预算停的还是删完了"）。
struct PruneRun {
    /// 逻辑释放字节（保留策略 + 孤儿档）
    freed: u64,
    /// 真删掉的份（dry-run 下 = 将删的份）
    deleted: Vec<String>,
    /// 因预算用尽**没轮到**的份（按待删顺序，新的在后）
    remaining: Vec<String>,
    /// 是否因预算停下（false = 全部处理完）
    stopped: bool,
    elapsed_secs: f64,
}

/// prune 的执行体（**`cmd_prune` 与 `--self-test` 共用** ⇒ 自检验的是真路径，不是复刻）。
/// `dry=true` 只打印"将删"，一个字都不删。
///
/// **顺序**（2026-10-16 定）：先清"小的卫生项"（孤儿档 / 陈旧中止标记 / `.deleting` 残留），
/// 再按保留策略删大份 —— 这样即使窗口很短，卫生项也一定做得完。
/// **时间闸**：每开始一份之前查 `budget`；用尽就不再起新的一份（已开始的删完为止）。
fn prune_execute(
    dest: &Path,
    plan: &PrunePlan,
    dry: bool,
    budget: Option<Duration>,
    sink: &mut dyn FnMut(String),
) -> Result<PruneRun, Box<dyn std::error::Error>> {
    let started = Instant::now();
    let mut freed = 0u64;
    let mut deleted: Vec<String> = Vec::new();
    let mut remaining: Vec<String> = Vec::new();
    let mut stopped = false;

    for (name, age) in &plan.stale_deleting {
        if dry {
            sink(format!(
                "[prune] (dry-run) 将续删崩溃残留的删除目录 {name}（已 {age} 天）"
            ));
        } else {
            match delete_snapshot(&dest.join(name)) {
                Ok(n) => sink(format!(
                    "[prune] 已续删 {name}（残留 {} 项，已 {age} 天）",
                    thousands(n)
                )),
                Err(e) if e.to_string().contains("NotFound") => {}
                Err(e) => return Err(e),
            }
        }
    }
    for o in &plan.orphans {
        if dry {
            sink(format!(
                "[prune] (dry-run) 将删孤儿不完整档 {}（有 {INCOMPLETE}、无 {MANIFEST}、标记已 {} 天）",
                o.stamp, o.age_days
            ));
        } else {
            delete_snapshot(&dest.join(&o.stamp))?;
            sink(format!(
                "[prune] 已删孤儿不完整档 {}（标记已 {} 天）",
                o.stamp, o.age_days
            ));
        }
    }
    for (name, age) in &plan.stale_aborted {
        if dry {
            sink(format!(
                "[prune] (dry-run) 将删中止标记 {name}（已 {age} 天）"
            ));
        } else {
            match fs::remove_file(dest.join(name)) {
                Ok(()) => sink(format!("[prune] 已删中止标记 {name}（已 {age} 天）")),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(e) => return Err(e.into()),
            }
        }
    }
    for (i, (stamp, tier, bytes)) in plan.retention.iter().enumerate() {
        if !dry
            && let Some(b) = budget
            && started.elapsed() >= b
        {
            stopped = true;
            remaining = plan.retention[i..]
                .iter()
                .map(|(s, _, _)| s.clone())
                .collect();
            sink(format!(
                "[prune] ⏱ 删除窗口用尽（预算 {} 分钟，已跑 {:.1} 分钟）⇒ 这次删到这里，剩下 {} 份留给下一个窗口（顺序不乱：新的在后）",
                b.as_secs() / 60,
                started.elapsed().as_secs_f64() / 60.0,
                remaining.len()
            ));
            break;
        }
        freed += *bytes;
        if dry {
            sink(format!(
                "[prune] (dry-run) 将删 {stamp} ({tier}, 逻辑 {})",
                human_bytes(*bytes)
            ));
        } else {
            delete_snapshot(&dest.join(stamp))?;
            deleted.push(stamp.clone());
            sink(format!(
                "[prune] 已删 {stamp} ({tier}, 逻辑 {}) —— 本窗口第 {} 份，已跑 {:.1} 分钟",
                human_bytes(*bytes),
                deleted.len(),
                started.elapsed().as_secs_f64() / 60.0
            ));
        }
    }
    Ok(PruneRun {
        freed,
        deleted,
        remaining,
        stopped,
        elapsed_secs: started.elapsed().as_secs_f64(),
    })
}

/// Q5(c)：`prune` 是否**只列不删** —— 缺省 dry-run，`--yes` 才真删（`--dry-run` 仍兼容）。
/// 单测锁定"缺省必须不删"这条 fail-safe（`prune_defaults_to_dry_run_until_yes`）。
fn prune_dry(a: &Argv) -> bool {
    a.dry_run || !a.yes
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
    /// Q5(c)：`prune` 的真删开关（缺省 false ⇒ dry-run；见 `prune_dry`）
    yes: bool,
    /// Q5(c)：跑 `prune` 的 4 例夹具自检（1 正 3 负），不碰真 dest
    self_test: bool,
    /// **删除窗口**（2026-10-16 老板定："删除放到周末夜间的一次性任务里"）：本次最多删多久。
    /// `None` = 不限（旧行为）。粒度是**一"份"快照**：预算用完就不再起新的一份，
    /// 已开始的那份删完为止 ⇒ 实际最多超一份的时长（实测一份 ~20~33 分钟）。
    /// 为什么需要它：删除在 G:（机械盘，随机 IOPS ~95）上是慢活，一份 ≈ 110k 个条目；
    /// 没有时间闸的删除会**跨过早上**、和 03:30 补拉 / 05:30 raw 快照抢盘。
    max_seconds: Option<u64>,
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
        yes: false,
        self_test: false,
        max_seconds: None,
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
                // `raw` 档 = 原始层大域专用（2026-10-15 老板批 a；语义见 RAW_TIER 的注释）
                if t != "light" && t != "full" && t != "raw" {
                    return Err(
                        format!("bad_args: --tier 只接受 light|full|raw（收到 {t}）").into(),
                    );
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
            // Q5(c)（2026-10-15）：`prune` 真删开关（缺省 dry-run）+ 自检入口
            "--yes" => {
                a.yes = true;
                i += 1;
            }
            "--self-test" => {
                a.self_test = true;
                i += 1;
            }
            "--max-seconds" => {
                let v: u64 = take_val(rest, i + 1, "--max-seconds")?.parse()?;
                if v == 0 {
                    return Err(
                        "bad_args: --max-seconds 必须 > 0（不限时请直接不给这个参数）".into(),
                    );
                }
                a.max_seconds = Some(v);
                i += 2;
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
    let _src_root = src_root();
    let src = Path::new(&_src_root);
    if !src.exists() {
        return Err(format!("rejected: 源根不存在 {_src_root}").into());
    }
    fs::create_dir_all(&a.dest)?;
    // 看门狗在这里起（覆盖**扫描 + 拷贝**两段）—— BACKUP-HANG-20261014 的正面修法，见其 docstring
    spawn_watchdog(a.dest.clone());
    let dest_free_before = free_space(&a.dest.to_string_lossy()).unwrap_or(0);
    let prev = latest_complete_mirror(&a.dest, a.tier.as_str());

    // 1) 扫描 → 计划
    let mut plan = Plan {
        items: Vec::new(),
        dirs: 0,
        skipped_big: Vec::new(),
        skipped_inflight: Vec::new(),
        skipped_inflight_n: 0,
        unreadable: Vec::new(),
        symlinks: Vec::new(),
    };
    walk(src, "", &a.tier, prev.as_deref(), &mut plan);
    // 🔴 三层架构（2026-10-17）：D 盘两层**显式成源**（不靠 junction）——
    //    快照里落在 `data/raw`、`data/fact` 命名空间下，`restore` 据此写回 D 盘。
    //    ⚠️ 缺失即**硬报错**（不是"少备一点"）：D 盘是备份的核心对象，
    //    静默跳过就等于"备份成功但主要数据不在里面"（本项目最忌讳的假绿）。
    let mut data_src_missing: Vec<String> = Vec::new();
    for (ns, path) in DATA_SOURCES {
        let p = Path::new(path);
        if !p.is_dir() {
            data_src_missing.push(format!("{ns} <- {path}"));
            continue;
        }
        walk(p, ns, &a.tier, prev.as_deref(), &mut plan);
    }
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
    if !data_src_missing.is_empty() {
        // fail-closed：D 盘两层是这份备份的**主要对象**，缺了就不是"少备一点"而是"没备"。
        return Err(format!(
            "rejected: 数据源不可用（{}）—— 拒绝打快照；\
             宁可没有快照，也不要一份\"看起来成功\"、里面没有主要数据的备份",
            data_src_missing.join(" | ")
        )
        .into());
    }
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
            out_stdout(&format!(
                "{}",
                emit::ok(
                    "backup",
                    &json!({
                                    "dry_run": true, "tier": a.tier, "files": plan.items.len(),
                                    "bytes_total": plan.bytes_total(), "bytes_copy": need,
                                    "skipped_big": plan.skipped_big, "skipped_inflight": plan.skipped_inflight,
                    "skipped_inflight_n": plan.skipped_inflight_n, "would_prune": pruned,
                                })
                )
            ));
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
    // `_INCOMPLETE` 的内容 = 写者 pid（2026-10-23，DEF-20261020-01）：
    // 旧实现写空文件 ⇒ 后一轮只能靠"标记年龄"猜它是不是还在写，猜错就是并发快照。
    // 落 pid 后 `cmd_auto` 的背压能直接判活（`inflight_snapshots` → `pid_alive`）。
    // 兼容：老二进制只判 `.exists()`，多余内容无影响。
    fs::write(root.join(INCOMPLETE), owner_marker_body(std::process::id()))?;

    let mut copied = 0u64;
    let mut copied_bytes = 0u64;
    let mut linked = 0u64;
    let mut linked_bytes = 0u64;
    let mut bytes_done = 0u64;
    let mut fallbacks = 0u64;
    let mut fallback_first_err: Option<String> = None;
    let mut drift = 0u64;
    let mut bytes_total_actual = 0u64;
    // 🔴 2026-10-16：扫描后消失/不可读的**瞬态文件**（跳过不拷）—— 单列记账，别混进"已拷"
    let mut skipped_transient = 0u64;
    let mut skipped_bytes = 0u64;
    let mut first_skipped: Option<String> = None;
    // 易失侧车（-shm/-wal/-journal）：照拷（`-wal` 里可能有已提交未 checkpoint 的事务），
    // 但**单独记数**供 verify 对账（见 `volatile_sidecars`）。
    let mut volatile_files = 0u64;
    let mut volatile_bytes = 0u64;
    let mut last_tick = Instant::now();
    // 🔴 **拷贝顺序：`catalog.db*` 先拷**（2026-10-16，B4 判红的根因）。
    //    快照不是原子快照：catalog 与 data 是在不同时刻分别拷进去的。若 catalog **后**于 data 拷，
    //    它就会引用"扫描时还不存在、因此没进计划"的新数据文件 ⇒ **快照内的 lake 引用缺失**
    //    （实测：crypto 每小时都在写，10:04 那份快照被 verify 判红）。
    //    反过来把 catalog 先拷：catalog 停留在 T0，而它引用的文件在 T0 就已存在（都在计划里）
    //    ⇒ **结构上不可能出现"引用缺失"**；代价只是快照里的 lake 少了 T0 之后新写的那部分数据
    //    （可接受：快照本来就是某一时刻的状态，且下一份会收录）。
    //    `sort_by_key` 是**稳定排序** ⇒ 非 catalog 项保持原顺序（进度/心跳文案不变）。
    let mut order: Vec<&Item> = plan.items.iter().collect();
    order.sort_by_key(|it| u8::from(!is_catalog_sidecar_rel(&it.rel)));
    for it in order {
        progress_bump(1); // 拷贝阶段也算进展（看门狗据此区分"在拷"与"停住"）
        let dst = mirror.join(it.rel.replace('/', std::path::MAIN_SEPARATOR_STR));
        let (how, fell_back) = materialize(it, &dst, &mut fallback_first_err)?;
        if how == Mat::Skipped {
            skipped_transient += 1;
            skipped_bytes += it.size;
            if first_skipped.is_none() {
                first_skipped = Some(it.rel.clone());
            }
            continue; // 没落盘 ⇒ 不进 files/bytes（清单必须与树一致，否则 verify 永远红）
        }
        // ⚠️ 统计一律以**落盘后的实际大小**为准，不用扫描时刻的 it.size：
        // full 档要跑 30 分钟，源文件在这期间被改（size 变化）会让清单与实际树对不上，
        // 而 verify 的自洽检查（树 vs 清单）就会报假警——2026-09-27 实测踩到（文档编辑期并发）。
        let actual = fs::metadata(&dst).map(|m| m.len()).unwrap_or(it.size);
        if actual != it.size {
            drift += 1;
        }
        if how == Mat::Linked {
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
        if is_volatile_sidecar_name(
            &dst.file_name()
                .map(|s| s.to_string_lossy().to_string())
                .unwrap_or_default(),
        ) {
            volatile_files += 1;
            volatile_bytes += actual;
        }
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
    // 4a) **收尾自愈：补齐「catalog 引用但快照里没有」的文件**（2026-10-16，判据 B4 的根因）
    //
    // 快照**不是原子快照**：catalog 与 data 是不同时刻分别拷进去的，而湖在快照期间仍在写
    // ⇒ 一份"看起来成功"的快照可能**引用缺失**（实测 `20261016_101145`：crypto 缺 2 个文件，
    // `verify` 判红 = 该快照的 lake 不能完整查询 —— 而它只是"快照撞上了写入"）。
    // 口径：**只在源侧确实存在同名文件时补拷**（那是一份完整提交过的 parquet）；
    // 补不上 ⇒ 什么都不做，留给 `verify` 判红（真缺文件不许被这层悄悄抹平）。
    // 位置：必须在 `walk` 之后（此时才有 catalog 的 rel 列表）、在写清单之前（清单按实际落盘记账）。
    let mut healed_files = 0u64;
    let mut healed_bytes = 0u64;
    let mut heal_notes: Vec<String> = Vec::new();
    {
        let cats: Vec<String> = plan
            .items
            .iter()
            .map(|i| i.rel.clone())
            .filter(|r| {
                r.rsplit(['/', '\\'])
                    .next()
                    .is_some_and(|n| n == "catalog.db")
            })
            .collect();
        for rel in &cats {
            let dst_cat = mirror.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR));
            if !dst_cat.exists() {
                continue;
            }
            // 🔴 打开 catalog 会**在快照里**建出 SQLite 的 `-shm` ⇒ 核完把本次新建的清掉
            //    （同 verify 的口径；否则自愈这一步本身就是"往快照里留运行时垃圾"的写方）。
            let pre_side = volatile_sidecars(&dst_cat);
            let opened = verify_lake_catalog(&dst_cat);
            let _ = remove_new_volatile_sidecars(&dst_cat, &pre_side);
            let Ok((_nref, missing, _b)) = opened else {
                continue;
            };
            let names: Vec<String> = missing
                .iter()
                .filter_map(|m| m.strip_suffix(" 缺失").map(|s| s.to_string()))
                .collect();
            if names.is_empty() {
                continue;
            }
            let lake_rel = rel
                .rsplit_once('/')
                .map(|(d, _)| d.to_string())
                .unwrap_or_default();
            let src_lake = src.join(lake_rel.replace('/', std::path::MAIN_SEPARATOR_STR));
            let mut index: std::collections::HashMap<String, PathBuf> =
                std::collections::HashMap::new();
            index_lake_files(&src_lake.join("data"), &mut index);
            for name in names {
                let Some(sp) = index.get(&name) else {
                    continue; // 源侧也没有 ⇒ 不掩盖，交给 verify
                };
                let rel_to_lake = sp.strip_prefix(&src_lake).unwrap_or(sp).to_path_buf();
                let dst = dst_cat
                    .parent()
                    .unwrap_or(mirror.as_path())
                    .join(&rel_to_lake);
                if let Some(par) = dst.parent() {
                    let _ = fs::create_dir_all(par);
                }
                if fs::copy(sp, &dst).is_ok() {
                    healed_files += 1;
                    healed_bytes += fs::metadata(&dst).map(|m| m.len()).unwrap_or(0);
                    if heal_notes.len() < 3 {
                        heal_notes.push(name);
                    }
                }
            }
        }
    }
    if healed_files > 0 {
        out(&format!(
            "[backup] 收尾自愈：补拷 {} 个「catalog 引用但快照缺」的文件（{}）—— \
             快照非原子，湖在快照期间仍在写；首例 {}",
            thousands(healed_files),
            human_bytes(healed_bytes),
            heal_notes.first().cloned().unwrap_or_default()
        ));
    }
    let copied = copied + healed_files;
    let copied_bytes = copied_bytes + healed_bytes;
    let bytes_total_actual = bytes_total_actual + healed_bytes;

    let git_head = std::process::Command::new("git")
        .args(["-C", &src_root(), "rev-parse", "HEAD"])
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
    if skipped_transient > 0 {
        out(&format!(
            "[warn] {} 个文件在扫描后被删/不可读（瞬态）⇒ **跳过未拷**（{}）；\
             清单按实际落盘记账：files={} / planned_files={}，首例 {}。\
             判据见 质检\\备份体检.py B10（快照期间源在变 = 快照是混合态）",
            thousands(skipped_transient),
            human_bytes(skipped_bytes),
            thousands(copied + linked),
            thousands(plan.items.len() as u64),
            first_skipped.clone().unwrap_or_default()
        ));
    }
    let data_anchor_value = data_anchor().unwrap_or(json!(null));
    let manifest = json!({
        "schema": 1,
        "stamp": stamp,
        "data_anchor": data_anchor_value,
        "tier": a.tier,
        "label": a.label,
        "started_at": started_at,
        "finished_at": local_iso(),
        "seconds": (secs * 10.0).round() / 10.0,
        "source": src_root(),
        // 🔴 三层架构（2026-10-17）：D 盘两层的**实际来源**（快照内前缀 → 源路径）。
        //    记进清单的作用：`verify`/`restore`/体检能回答"这份快照到底备了哪两层"，
        //    而不是靠猜（快照生成本身也会因源缺失而 fail-closed，见 cmd_snapshot）。
        "data_sources": DATA_SOURCES.iter().map(|(ns, p)| json!({"ns": ns, "src": p})).collect::<Vec<_>>(),
        "dest": a.dest.to_string_lossy(),
        // 🔴 `files`/`bytes_total` = **实际落盘**（copied + linked）—— `verify` 拿它对树，
        //    必须逐位对得上；扫描计划数单列 `planned_files`/`planned_bytes_total`，
        //    跳过的瞬态文件单列 `files_skipped_transient`（2026-10-16 修，见 `Mat` 的 docstring）。
        "files": copied + linked,
        "planned_files": plan.items.len(),
        "dirs": plan.dirs,
        "bytes_total": bytes_total_actual,
        "planned_bytes_total": plan.bytes_total(),
        "files_skipped_transient": skipped_transient,
        "bytes_skipped_transient": skipped_bytes,
        "first_skipped_transient": first_skipped,
        // 易失侧车（-shm/-wal/-journal）单独记数：`verify` 要用它把"SQLite 每次打开都会动的那些"
        // 从对账里剔出去（否则每份快照第一次 verify 就自判"文件数不符"，见 `volatile_sidecars`）。
        "files_volatile": volatile_files,
        "bytes_volatile": volatile_bytes,
        // 收尾自愈（快照非原子 ⇒ catalog 可能引用"拷 catalog 之后才写出来"的文件；见 cmd_snapshot 4a）
        "healed_missing_refs": healed_files,
        "healed_missing_refs_bytes": healed_bytes,
        "healed_missing_refs_sample": heal_notes,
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
        "skipped_inflight": plan.skipped_inflight,
        "skipped_inflight_n": plan.skipped_inflight_n,
        "unreadable": plan.unreadable,
        "symlinks_skipped": plan.symlinks,
        // 🔴 2026-11-01（DEF-20261030-05）：本字段是**写给恢复者看的指令**，旧文案
        //    「七个 lake 全在 light 档内，无需重建」从 2026-10-17 起就**反了** ——
        //    业务层 9 个 `ducklake*` 全在 `EXCLUDE_PREFIXES`（任何档都不进），
        //    信它就会"恢复完以为齐了、其实业务层一行都没有"。现在按 `EXCLUDE_PREFIXES` 的口径写。
        "restore": format!(
            "把 <快照>/repo/* 与快照内 data/* 回拷到原路径即为该时刻的**资产层**\
             （代码/文档/技能 + D 盘原始层与事实层）；业务层 {} 个 ducklake* 全在 EXCLUDE_PREFIXES \
             ⇒ **任何档都不进**（老板 2026-10-17 令：可从原始层+事实层重建）⇒ 恢复后**必须重建业务层**；\
             skipped_big_dbs 现为空",
            LAKE_DIRS.len()
        ),
    });
    fs::write(
        root.join(MANIFEST),
        serde_json::to_string_pretty(&manifest).unwrap_or_default(),
    )?;
    fs::remove_file(root.join(INCOMPLETE)).ok();
    fs::write(root.join(COMPLETE), b"")?;

    out(&format!(
        "[backup] 完成 {stamp}: {} 文件（计划 {}，跳过瞬态 {}） / {}（实拷 {} / 硬链接省下 {}），耗时 {:.1}s，盘余 {}",
        thousands(copied + linked),
        thousands(plan.items.len() as u64),
        thousands(skipped_transient),
        human_bytes(bytes_total_actual),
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
        out_stdout(&format!("{}", emit::ok("backup", &data)));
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
            out_stdout(&format!(
                "{}",
                emit::ok(
                    "backup",
                    &json!({"snapshots": [], "dest": dest.to_string_lossy()})
                )
            ));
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
        out_stdout(&format!(
            "{}",
            emit::ok(
                "backup",
                &json!({
                    "dest": dest.to_string_lossy(), "count": snaps.len(),
                    "bytes_logical": logical, "bytes_real": real, "free": free,
                    "snapshots": arr,
                })
            )
        ));
    }
    Ok(())
}

// ---------------------------------------------------------------- 子命令：prune
pub fn cmd_prune(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_argv(rest, "light")?;
    if a.self_test {
        return prune_self_test();
    }
    let dest = a.dest.clone();
    let as_json = a.json;
    let include_labeled = a.include_labeled;
    // 🔴 Q5(c)（2026-10-15，老板已批）：**缺省 dry-run** —— 删除动作必须显式 `--yes`。
    // 与 `alpha runs prune` / `alpha note rm` 同一约定（破坏性操作默认只列不删）；
    // `--dry-run` 仍接受（等价，向后兼容旧脚本/文档）。
    let dry = prune_dry(&a);
    if !dest.exists() {
        return Err(format!("rejected: 目标目录不存在 {}", dest.display()).into());
    }
    let plan = prune_plan(&dest, a.keep_full, include_labeled)?;
    let free_before = free_space(&dest.to_string_lossy()).unwrap_or(0);
    let budget = a.max_seconds.map(Duration::from_secs);
    let run = prune_execute(&dest, &plan, dry, budget, &mut |s| out(&s))?;
    let freed_logical = run.freed;
    let free_after = free_space(&dest.to_string_lossy()).unwrap_or(0);
    let kept = plan.n_snaps - plan.retention.len();
    // dry-run 下 `run.deleted` 恒空（没删东西）⇒ 待删清单取计划本身；
    // 真跑才用"本窗口实际删掉的"。⚠️ 两者都叫 deleted 但语义不同，JSON 里分字段写清楚。
    let dels: Vec<String> = if dry {
        plan.retention.iter().map(|(s, _, _)| s.clone()).collect()
    } else {
        run.deleted.clone()
    };
    let deleted_n = dels.len();
    // 孤儿档一律报读数（哪怕待删 0 份）——「没报 ≠ 没有」：不打印会让人以为没扫
    out(&format!(
        "[prune] 孤儿不完整档扫描（有 {INCOMPLETE}、无 {MANIFEST}）：{} 份，其中标记 > {} 天 ⇒ 待删 {} 份{}",
        plan.orphans_scanned,
        STALE_INCOMPLETE_DAYS,
        plan.orphans.len(),
        if plan.orphans.is_empty() {
            String::new()
        } else {
            format!(
                " —— {}",
                plan.orphans
                    .iter()
                    .map(|o| format!("{}({}天)", o.stamp, o.age_days))
                    .collect::<Vec<_>>()
                    .join(", ")
            )
        }
    ));
    // 中止标记一律报读数（哪怕待删 0 份）—— 同"没报 ≠ 没有"的理由
    out(&format!(
        "[prune] 看门狗中止标记（.aborted-<epoch>）：本次待回收 {} 个（阈值 > {} 天）{}",
        plan.stale_aborted.len(),
        STALE_ABORTED_DAYS,
        if plan.stale_aborted.is_empty() {
            String::new()
        } else {
            format!(
                " —— {}",
                plan.stale_aborted
                    .iter()
                    .map(|(n, a)| format!("{n}({a}天)"))
                    .collect::<Vec<_>>()
                    .join(", ")
            )
        }
    ));
    if dry {
        out("[prune] 缺省 dry-run ⇒ 只列不删；确认无误后加 --yes 真删");
    }
    // 崩溃残留的删除目录（`.deleting`）也要报读数：不报就会被当成"没有"
    if !plan.stale_deleting.is_empty() {
        out(&format!(
            "[prune] 崩溃残留的删除目录 {} 个：{}",
            plan.stale_deleting.len(),
            plan.stale_deleting
                .iter()
                .map(|(n, a)| format!("{n}({a}天)"))
                .collect::<Vec<_>>()
                .join(", ")
        ));
    }
    out(&format!(
        "[prune] {} 份 → 保留 {} / 待删 {} / {} {}；逻辑释放 {}，盘余 {} → {}（实际释放 {}）",
        kept + plan.retention.len(),
        kept,
        plan.retention.len(),
        if dry { "将删" } else { "本窗口实删" },
        deleted_n,
        human_bytes(freed_logical),
        human_bytes(free_before),
        human_bytes(free_after),
        human_bytes(free_after.saturating_sub(free_before))
    ));
    if run.stopped {
        out(&format!(
            "[prune] ⏱ 预算停：本窗口删 {} 份、剩 {} 份（下一窗口续；顺序=newest-last，不会饿死旧的）",
            run.deleted.len(),
            run.remaining.len()
        ));
    }
    if as_json {
        out_stdout(&format!(
            "{}",
            emit::ok(
                "backup",
                &json!({
                    "dry_run": dry,
                    "deleted": dels,
                    "deleted_n": deleted_n,
                    "actually_deleted_n": run.deleted.len(),
                    "remaining": run.remaining,
                    "remaining_n": run.remaining.len(),
                    "stopped_reason": if run.stopped { "budget" } else { "done" },
                    "max_seconds": a.max_seconds,
                    "elapsed_secs": (run.elapsed_secs * 10.0).round() / 10.0,
                    "stale_incomplete": plan.orphans.iter().map(|o| o.stamp.clone()).collect::<Vec<_>>(),
                    "stale_incomplete_scanned": plan.orphans_scanned,
                    "stale_incomplete_days": plan.orphans.iter().map(|o| o.age_days).collect::<Vec<_>>(),
                    "stale_incomplete_threshold_days": STALE_INCOMPLETE_DAYS,
                    "stale_aborted": plan.stale_aborted.iter().map(|(n, _)| n.clone()).collect::<Vec<_>>(),
                    "stale_aborted_days": plan.stale_aborted.iter().map(|(_, a)| *a).collect::<Vec<_>>(),
                    "stale_aborted_threshold_days": STALE_ABORTED_DAYS,
                    "stale_deleting": plan.stale_deleting.iter().map(|(n, _)| n.clone()).collect::<Vec<_>>(),
                    "stale_deleting_days": plan.stale_deleting.iter().map(|(_, a)| *a).collect::<Vec<_>>(),
                    "kept": kept,
                    "bytes_logical_freed": freed_logical,
                    "free_before": free_before, "free_after": free_after,
                    "note": "缺省 dry-run；--yes 才真删（deleted = 保留策略待删/已删，stale_incomplete = 孤儿不完整档）",
                })
            )
        ));
    }
    Ok(())
}

// ---------------------------------------------------------------- Q5(c) 自检夹具与自检
/// 夹具：造一个「不完整档」——`_INCOMPLETE` 标记 + 可选 `repo/`（真文件，让 hardlink/删除路径有东西可删）。
/// `marker_age_days = None` ⇒ 标记 mtime = 现在（模拟"操作中"）。
fn fixture_incomplete(
    root: &Path,
    stamp: &str,
    marker_age_days: Option<i64>,
) -> std::io::Result<()> {
    let d = root.join(stamp);
    fs::create_dir_all(d.join(MIRROR))?;
    fs::write(d.join(MIRROR).join("dummy.bin"), b"q5c")?;
    let marker = d.join(INCOMPLETE);
    fs::write(&marker, b"")?;
    if let Some(age) = marker_age_days {
        backdate(&marker, age)?;
    }
    Ok(())
}

/// 夹具：造一个「完整档」——`_snapshot.json`（可被 `read_snap` 解析）+ `_COMPLETE`。
fn fixture_complete(root: &Path, stamp: &str, age_days: i64) -> std::io::Result<()> {
    let d = root.join(stamp);
    fs::create_dir_all(d.join(MIRROR))?;
    fs::write(d.join(MIRROR).join("dummy.bin"), b"complete")?;
    fs::write(
        d.join(MANIFEST),
        "{\"tier\":\"light\",\"files\":1,\"bytes_total\":1024,\"bytes_copied\":0,\
         \"files_copied\":0,\"files_linked\":1,\"seconds\":0.1}",
    )?;
    fs::write(d.join(COMPLETE), b"")?;
    backdate(&d.join(MANIFEST), age_days)?;
    Ok(())
}

/// 夹具：造一份「完整档」并可指定 `tier` / `files`（供选 prev 的判据测试）。
/// `#[cfg(test)]`：调用方是 `#[test]` 函数（非 test 构建里它算死代码，而 clippy 是 `-D warnings`）。
#[cfg(test)]
fn fixture_snap(root: &Path, stamp: &str, tier: &str, files: u64) -> std::io::Result<()> {
    let d = root.join(stamp);
    fs::create_dir_all(d.join(MIRROR))?;
    if files > 0 {
        fs::write(d.join(MIRROR).join("dummy.bin"), b"complete")?;
    }
    fs::write(
        d.join(MANIFEST),
        format!(
            "{{\"tier\":\"{tier}\",\"files\":{files},\"bytes_total\":1024,\
             \"bytes_copied\":0,\"files_copied\":0,\"files_linked\":1,\"seconds\":0.1}}"
        ),
    )?;
    fs::write(d.join(COMPLETE), b"")?;
    Ok(())
}

/// 🔴 **2026-10-16 事故的回归**（见 `latest_complete_mirror` 的 docstring）：
/// 一份「0 文件的 raw 档」被选成 light 档的 prev ⇒ 索引全空 ⇒ **连丢两份全量实拷
/// （245.7 GB × 2 / 4508s + 3851s，而正常是 414s）**。
///
/// 断言两条判据**各自独立**都生效：
/// - ① 最新的是 `tier=raw, files=0`（事故复刻）⇒ **不选**（跨档位 + 空，两条都踩）
/// - ② 次新的是 `tier=light, files=0` ⇒ **不选**（只有"空"这一条 ⇒ 单独钉住 files>0）
/// - ③ 最旧的 `tier=light, files=7` ⇒ **才是** prev
/// - ④ `raw` 档来选 ⇒ 无（表里没有非空 raw 档 ⇒ **不许拿 light 顶替**，跨档位判据单独钉住）
///
/// 自证能红：去掉 `s.files > 0` ⇒ ②当选（①也当选）⇒ 红；去掉 `s.tier == tier` ⇒ ④ 红；
/// 两条都去掉 ⇒ ① 当选（回到事故现场）⇒ 红。
#[test]
fn prev_mirror_skips_empty_and_other_tier() {
    let base = std::env::temp_dir().join(format!("adata_prevpick_{}", unix_secs()));
    let _ = fs::remove_dir_all(&base);
    fs::create_dir_all(&base).unwrap();
    // ① 最新：空 + 跨档位（2026-10-15 23:54 那份的复刻）
    fixture_snap(&base, "20260103_000000", "raw", 0).unwrap();
    // ② 次新：同档位但空（单独钉住 files>0 这条）
    fixture_snap(&base, "20260102_000000", "light", 0).unwrap();
    // ③ 最旧：同档位且非空 ⇒ 唯一合格的 prev
    fixture_snap(&base, "20260101_000000", "light", 7).unwrap();

    let got = latest_complete_mirror(&base, "light");
    assert!(got.is_some(), "应选出最旧的 light 非空档（①②都不合格）");
    assert_eq!(
        got.unwrap(),
        base.join("20260101_000000").join(MIRROR),
        "①（空+跨档位）与 ②（空）都必须被跳过 —— 否则就是 2026-10-16 全量实拷事故复发"
    );
    assert!(
        latest_complete_mirror(&base, "raw").is_none(),
        "raw 档不许拿 light 档当 prev（跨档位 ⇒ 语义错，该链接的会全实拷）"
    );
    let _ = fs::remove_dir_all(&base);
}

/// 把文件 mtime 回拨 `age_days` 天（夹具用）。⚠️ 只对**文件**有效：Windows 上目录 mtime
/// 没有 std 接口可设 —— 这也是判据取 `_INCOMPLETE` 标记 mtime 的原因之一。
fn backdate(p: &Path, age_days: i64) -> std::io::Result<()> {
    let t = SystemTime::now() - std::time::Duration::from_secs(age_days as u64 * 86_400 + 3_600);
    fs::File::options().write(true).open(p)?.set_modified(t)
}

/// Q5(c) 自检（**4 例：1 正 + 3 负**）—— 在临时目录里造**真夹具**（真文件、真 mtime），
/// 走 `prune_plan` + `prune_execute`（与 `prune --yes` **同一条路径**）后断言：
/// - ① 20 天前的不完整档（阈值内）⇒ **不删**
/// - ② 完整档（有 `_snapshot.json`）⇒ **永不删**（不进待删清单；真删后仍在）
/// - ③ 有 `_INCOMPLETE` 但**刚写**（操作中）⇒ **不删**
/// - ④ 40 天前的不完整档 ⇒ **列进待删**，且 dry-run 真的一个字都不删、`--yes` 路径真的删掉它
///
/// 自证能红：把 `stale_incomplete_orphans` 的 `age_days > max_age_days` 改成 `<` ⇒ ①③④ 全红；
/// 去掉 `!p.join(MANIFEST).exists()` 那半个条件 ⇒ ② 红；把 `prune_dry` 改成恒 false ⇒ ③ 的
/// "dry-run 不删"断言红。跑法：`md_tools backup prune --self-test`（`cargo test` 也会跑它）。
fn prune_self_test() -> Result<(), Box<dyn std::error::Error>> {
    let base =
        std::env::temp_dir().join(format!("md_backup_prune_selftest_{}", std::process::id()));
    let _ = fs::remove_dir_all(&base);
    fs::create_dir_all(&base)?;
    let stale = stamp_days_ago(STALE_INCOMPLETE_DAYS + 10); // ④ 40 天前的不完整档
    let young = stamp_days_ago(20); // ① 阈值内的不完整档
    let inprogress = stamp_now(); // ③ 刚写（操作中）
    let complete_old = stamp_days_ago(STALE_INCOMPLETE_DAYS + 14); // ② 老完整档
    let complete_new = stamp_days_ago(3); // ② 新完整档
    fixture_incomplete(&base, &stale, Some(STALE_INCOMPLETE_DAYS + 10))?;
    fixture_incomplete(&base, &young, Some(20))?;
    fixture_incomplete(&base, &inprogress, None)?;
    fixture_complete(&base, &complete_old, STALE_INCOMPLETE_DAYS + 14)?;
    fixture_complete(&base, &complete_new, 3)?;

    let (mut ok, mut bad) = (0usize, 0usize);
    let mut check = |cond: bool, msg: String| {
        if cond {
            ok += 1;
            out(&format!("[prune --self-test] ✓ {msg}"));
        } else {
            bad += 1;
            out(&format!("[prune --self-test] ✗ {msg}"));
        }
    };
    // 待删清单（**只列不删**的语义 = 本规则的判据）
    let scan = stale_incomplete_orphans(&base, SystemTime::now(), STALE_INCOMPLETE_DAYS);
    let cand = &scan.candidates;
    let stamps: Vec<String> = cand.iter().map(|o| o.stamp.clone()).collect();
    check(
        stamps == vec![stale.clone()],
        format!(
            "④ 待删清单应恰为 [{stale}]（超 {STALE_INCOMPLETE_DAYS} 天的孤儿），实得 {stamps:?}"
        ),
    );
    check(
        scan.scanned == 3,
        format!(
            "「命中外形」读数应 = 3（3 个不完整档；2 个完整档不算），实得 {}",
            scan.scanned
        ),
    );
    check(
        cand.first()
            .is_some_and(|o| o.age_days >= STALE_INCOMPLETE_DAYS),
        format!(
            "④ 年龄读数应 ≥ {STALE_INCOMPLETE_DAYS} 天，实得 {:?}",
            cand.first()
        ),
    );
    check(
        !stamps.contains(&complete_old) && !stamps.contains(&complete_new),
        "② 完整档（有 _snapshot.json）**永不**进待删清单".to_string(),
    );
    // dry-run：一个字都不删（这是"缺省必须只列不删"的落地判据）
    let plan0 = prune_plan(&base, 1, false)?;
    let _ = prune_execute(&base, &plan0, true, None, &mut |_s| {})?;
    check(
        plan0.orphans.iter().any(|o| o.stamp == stale) && base.join(&stale).exists(),
        format!("④ dry-run 必须列出 {stale} 且**不删**它"),
    );
    // 真删路径（= `prune --yes`）
    let plan1 = prune_plan(&base, 1, false)?;
    let _ = prune_execute(&base, &plan1, false, None, &mut |_s| {})?;
    check(
        !base.join(&stale).exists(),
        "④ --yes 路径必须真删孤儿档".to_string(),
    );
    check(
        base.join(&young).exists(),
        "① 阈值内的不完整档必须保留".to_string(),
    );
    check(
        base.join(&inprogress).exists(),
        "③ 操作中（刚写）的目录必须保留".to_string(),
    );
    check(
        base.join(&complete_old).exists(),
        "② 老完整档必须保留".to_string(),
    );
    check(
        base.join(&complete_new).exists(),
        "② 新完整档必须保留".to_string(),
    );
    let _ = fs::remove_dir_all(&base);
    out(&format!(
        "[prune --self-test] {} 例：{} 通过 / {} 失败",
        ok + bad,
        ok,
        bad
    ));
    if bad > 0 {
        return Err(format!("rejected: prune 自检 {bad} 例失败").into());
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
    // 易失侧车（-shm/-wal/-journal）单列：SQLite 每次打开都会**改/删/重建**它们
    // ⇒ 拿"含易失文件的总数"去对清单，等于让判据随 SQLite 的心情变化（见 volatile_sidecars）。
    let mut vol_files = 0u64;
    let mut vol_bytes = 0u64;
    let mut stack = vec![mirror.clone()];
    let mut dbs: Vec<PathBuf> = Vec::new();
    let mut lakes: Vec<PathBuf> = Vec::new();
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
                if is_volatile_sidecar_name(&n) {
                    vol_files += 1;
                    vol_bytes += md.len();
                }
                if n.ends_with(".duckdb") {
                    dbs.push(p);
                } else if n == "catalog.db" {
                    // DuckLake catalog（2026-09-29 五库 lake 化）：其同目录下应有 data/
                    lakes.push(p);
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
    // 清单里的易失计数（2026-10-16 起写入）。**老清单没有这个字段 ⇒ 退回原口径**（含易失总数对账），
    // 免得"修新快照"的同时把老快照从"过"改成"不过"（那才是假红）。
    let exp_vol_files = manifest.get("files_volatile").and_then(|v| v.as_u64());
    let exp_vol_bytes = manifest.get("bytes_volatile").and_then(|v| v.as_u64());
    let mut issues: Vec<String> = Vec::new();
    if !complete {
        issues.push("缺少 _COMPLETE 标记（快照不完整）".into());
    }
    match (exp_vol_files, exp_vol_bytes) {
        (Some(ef), Some(eb)) => {
            let stable_files = files - vol_files;
            let stable_bytes = bytes - vol_bytes;
            let want_files = exp_files.saturating_sub(ef);
            let want_bytes = exp_bytes.saturating_sub(eb);
            if stable_files != want_files {
                issues.push(format!(
                    "文件数不符（已排除易失侧车）：清单 {want_files}（含易失 {ef}）vs 实际 {stable_files}（含易失 {vol_files}）"
                ));
            }
            if stable_bytes != want_bytes {
                issues.push(format!(
                    "字节数不符（已排除易失侧车）：清单 {} vs 实际 {}",
                    human_bytes(want_bytes),
                    human_bytes(stable_bytes)
                ));
            }
        }
        _ => {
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
        }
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

    // 2b) DuckLake catalog 引用完整性（2026-09-29 五库 lake 化）
    // catalog 记录的是**源侧绝对路径**，因此无法把快照副本挂起来做逐表行数核验；
    // 改为核验「catalog 引用的每个 data/delete 文件在快照内存在且大小一致」——
    // 这能抓住"恢复时缺文件"这类致命损坏。
    let mut lake_report: Vec<Value> = Vec::new();
    let mut sidecars_cleaned = 0u64;
    lakes.sort();
    for cat in &lakes {
        let rel = cat
            .strip_prefix(&mirror)
            .unwrap_or(cat)
            .to_string_lossy()
            .replace('\\', "/");
        // 🔴 打开前记下已有的 SQLite 易失侧车（-shm/-wal/-journal），核完删掉**新出现的那些** ——
        //    见 `volatile_sidecars` 的注释：只读打开 WAL 库也会在其旁边建 `-shm`，
        //    于是 verify 一边核"树 vs 清单"一边把树改了 ⇒ 第一份快照跑完第一次 verify 就自判"文件数不符"。
        let pre = volatile_sidecars(cat);
        match verify_lake_catalog(cat) {
            Ok((nref, missing, bytes)) => {
                let ok = missing.is_empty();
                sidecars_cleaned += remove_new_volatile_sidecars(cat, &pre);
                if !ok {
                    issues.push(format!(
                        "DuckLake catalog {rel} 引用缺失 {} 个文件（示例：{}）",
                        missing.len(),
                        missing
                            .iter()
                            .take(2)
                            .cloned()
                            .collect::<Vec<_>>()
                            .join("; ")
                    ));
                }
                lake_report.push(json!({
                    "catalog": rel, "ok": ok, "refs": nref,
                    "bytes": bytes, "missing": missing.iter().take(3).collect::<Vec<_>>(),
                }));
            }
            Err(e) => {
                sidecars_cleaned += remove_new_volatile_sidecars(cat, &pre);
                lake_report.push(json!({"catalog": rel, "ok": false, "error": e.to_string()}));
                issues.push(format!("DuckLake catalog {rel} 打开失败: {e}"));
            }
        }
    }
    if sidecars_cleaned > 0 {
        out(&format!(
            "[verify] 清掉 {} 个 SQLite 易失侧车（-shm/-wal，本次核验自己创建的）—— \
             verify 不改变被核对象的状态",
            sidecars_cleaned
        ));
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
        // 🔴 2026-10-17 三层架构：源侧 1min 现在在 **D 盘**（`data/fact/1min`）。
        //    原先拼 `SRC_ROOT/parquet_v2/1min` —— 终态删 junction 后那是个**不存在的路径**
        //    ⇒ `count_parquet` 报错 ⇒ 表面"对拍失败"，真因却是"路径口径没跟着迁移走"。
        //    快照侧两布局都认：新布局 `data/fact/1min`，迁移前的老快照 `parquet_v2/1min`。
        let snap_1min = if mirror.join("data/fact/1min").exists() {
            mirror.join("data/fact/1min")
        } else {
            mirror.join("parquet_v2/1min")
        };
        let src_1min = Path::new("D:/A-data/fact").join("1min");
        match (count_parquet(&snap_1min), count_parquet(&src_1min)) {
            (Ok(a), Ok(b)) => {
                let ok = a == b;
                deep_report.push(
                    json!({"what": "事实层 1min 总行数", "snapshot": a, "source": b, "match": ok}),
                );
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
            let src = PathBuf::from(format!("{}/{name}", src_root()));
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
        for l in &lake_report {
            out(&format!(
                "  lake {}: {}",
                l["catalog"].as_str().unwrap_or("?"),
                if l["ok"].as_bool().unwrap_or(false) {
                    format!(
                        "✓ 引用 {} 个文件 / {}",
                        thousands(l["refs"].as_u64().unwrap_or(0)),
                        human_bytes(l["bytes"].as_u64().unwrap_or(0))
                    )
                } else {
                    format!("✗ {}", l["error"].as_str().unwrap_or(""))
                }
            ));
        }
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
        out_stdout(&format!(
            "{}",
            emit::ok(
                "backup",
                &json!({
                    "stamp": stamp, "complete": complete, "ok": ok,
                    "files": files, "bytes": bytes,
                    "expected_files": exp_files, "expected_bytes": exp_bytes,
                    "duckdb": db_report, "parquet_sample": pq_report,
                    "lakes": lake_report, "deep": deep_report, "issues": issues,
                    "sidecars_cleaned": sidecars_cleaned,
                })
            )
        ));
    }
    if !ok {
        adata_log::finish(1);
        std::process::exit(1);
    }
    Ok(())
}

// ---------------------------------------------------------------- 子命令：restore
// 2026-09-30 CLI 审计 P1-5 新增：此前「恢复」只有手工 robocopy + 工作区一次性脚本，
// 灾备链路最关键的写动作不可编程、不进 --json/退出码体系。
//
// 设计要点（照 备份体系.md 的恢复铁律 + 2026-09-27 首演结论）：
//  1. **默认目标 = 原路径 E:/A-data**：DuckLake catalog 硬绑定原始绝对路径，
//     回拷到原路径才「回拷即用」；异路径要配 --rewrite-catalog。
//  2. **覆盖在役仓库必须显式 --yes**（先 --dry-run 看计划）—— 恢复是覆盖写，防误触优先。
//  3. **只增不删**：目标里多出来的文件只统计（extra_in_target）、绝不删除。
//  4. **跨路径改写只动恢复副本**：--rewrite-catalog 改的是 --to 下副本的 catalog
//     ducklake_metadata.data_path，源快照一个字节都不动。
//  5. **--verify 逐文件核对**：快照清单里每个文件在目标存在且大小一致，不过则退出码 1。
//  6. 只接受带 _COMPLETE 的完整快照（缺标记的快照可能拷到一半）。
struct RestoreArgs {
    stamp: String,
    dest: PathBuf,
    to: PathBuf,
    /// `data/**`（D 盘两层）的恢复目标父目录（缺省 `D:/A-data`）
    to_data: PathBuf,
    yes: bool,
    verify: bool,
    rewrite: bool,
    dry_run: bool,
    json: bool,
}

fn parse_restore(rest: &[String]) -> Result<RestoreArgs, Box<dyn std::error::Error>> {
    let mut a = RestoreArgs {
        stamp: String::new(),
        dest: PathBuf::from(DEFAULT_DEST),
        to: PathBuf::from(src_root()),
        to_data: PathBuf::from(DEFAULT_DATA_DEST),
        yes: false,
        verify: false,
        rewrite: false,
        dry_run: false,
        json: false,
    };
    let mut i = 0;
    while i < rest.len() {
        match rest[i].as_str() {
            "--dest" => {
                a.dest = PathBuf::from(take_val(rest, i + 1, "--dest")?);
                i += 2;
            }
            "--to" => {
                a.to = PathBuf::from(take_val(rest, i + 1, "--to")?);
                i += 2;
            }
            // 三层架构（2026-10-17）：`data/**`（D 盘原始层+事实层）的恢复目标父目录。
            // 缺省 D:/A-data；`--to-data` 与 `--to` 正交（一个管仓库、一个管数据盘）。
            "--to-data" => {
                a.to_data = PathBuf::from(take_val(rest, i + 1, "--to-data")?);
                i += 2;
            }
            "--yes" => {
                a.yes = true;
                i += 1;
            }
            "--verify" => {
                a.verify = true;
                i += 1;
            }
            "--rewrite-catalog" => {
                a.rewrite = true;
                i += 1;
            }
            "--dry-run" => {
                a.dry_run = true;
                i += 1;
            }
            "--json" => {
                a.json = true;
                i += 1;
            }
            other if other.starts_with("--") => {
                return Err(format!("bad_args: restore 未知参数 {other}").into());
            }
            other => {
                if !a.stamp.is_empty() {
                    return Err(format!("bad_args: restore 多余的位置参数 {other}").into());
                }
                a.stamp = other.to_string();
                i += 1;
            }
        }
    }
    if a.stamp.is_empty() {
        return Err("bad_args: restore 需要 <stamp>（backup list 看可用快照）".into());
    }
    Ok(a)
}

/// 目录树条目：(相对路径, 字节数, mtime) —— `collect_tree` 的返回元素
type TreeEntry = (String, u64, SystemTime);

/// 递归收集目录下所有文件的 (相对路径, 字节数, mtime)，路径统一正斜杠 + 排序
fn collect_tree(root: &Path) -> Result<Vec<TreeEntry>, Box<dyn std::error::Error>> {
    let mut v: Vec<TreeEntry> = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(d) = stack.pop() {
        for e in fs::read_dir(&d)?.flatten() {
            let p = e.path();
            let md = e.metadata()?;
            if md.is_dir() {
                stack.push(p);
            } else {
                let rel = p
                    .strip_prefix(root)
                    .unwrap_or(&p)
                    .to_string_lossy()
                    .replace('\\', "/");
                v.push((rel, md.len(), md.modified().unwrap_or(UNIX_EPOCH)));
            }
        }
    }
    v.sort();
    Ok(v)
}

/// 路径同一性判定：能 canonicalize 就比真身，否则退化为字符串比较（目标目录可能还不存在）
fn same_path(a: &Path, b: &Path) -> bool {
    let ca = a.canonicalize();
    let cb = b.canonicalize();
    match (ca, cb) {
        (Ok(x), Ok(y)) => x == y,
        _ => {
            a.to_string_lossy().replace('\\', "/").trim_end_matches('/')
                == b.to_string_lossy().replace('\\', "/").trim_end_matches('/')
        }
    }
}

/// 改写恢复副本内某个 DuckLake catalog 的 data_path（只动副本；已是目标值则跳过）
fn rewrite_catalog_data_path(
    cat: &Path,
    want: &str,
) -> Result<Option<String>, Box<dyn std::error::Error>> {
    let conn = duckdb::Connection::open_in_memory()?;
    crate::harden(&conn)?;
    conn.execute("LOAD sqlite", [])?;
    let c = cat.to_string_lossy().replace('\\', "/");
    conn.execute(&format!("ATTACH '{c}' AS cat (TYPE SQLITE)"), [])?;
    let old: Option<String> = conn
        .query_row(
            "SELECT value FROM cat.ducklake_metadata WHERE key = 'data_path'",
            [],
            |r| r.get(0),
        )
        .ok();
    match old {
        Some(o) if o == want => {
            conn.execute("DETACH cat", [])?;
            Ok(None)
        }
        Some(o) => {
            conn.execute(
                "UPDATE cat.ducklake_metadata SET value = ? WHERE key = 'data_path'",
                [want],
            )?;
            conn.execute("DETACH cat", [])?;
            Ok(Some(o))
        }
        None => Err("catalog 无 ducklake_metadata.data_path（不是 DuckLake catalog？）".into()),
    }
}

/// `rel`（快照内相对路径）→ **恢复目标绝对路径**。
///
/// 三层架构（2026-10-17）：快照里 `data/**` 是 **D 盘**的两层（原始层/事实层），
/// 其余（`repo/**` 及旧快照的裸路径）属于仓库。恢复必须**分派回各自的盘** ——
/// 全写到 `--to` 会把 D 盘数据铺回 E 盘，恢复出来就不是三层架构了。
fn restore_dest(to: &Path, to_data: &Path, rel: &str) -> PathBuf {
    if let Some(rest) = rel.strip_prefix(DATA_PREFIX) {
        return to_data.join(rest);
    }
    to.join(rel)
}

pub fn cmd_restore(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_restore(rest)?;
    let as_json = a.json;
    let dest = a.dest.clone();
    let root = dest.join(&a.stamp);
    if !root.exists() {
        return Err(format!("rejected: 快照不存在 {}", root.display()).into());
    }
    if !root.join(MANIFEST).exists() {
        return Err(format!("rejected: 快照 {} 无 {MANIFEST}（未完成或已损坏）", a.stamp).into());
    }
    if !root.join(COMPLETE).exists() {
        return Err(format!(
            "rejected: 快照 {} 缺 {COMPLETE} 标记（不完整，拒绝恢复）",
            a.stamp
        )
        .into());
    }
    let mirror = root.join(MIRROR);
    if !mirror.exists() {
        return Err(format!("rejected: 快照 {} 无 {MIRROR} 树", a.stamp).into());
    }
    let snap = read_snap(&root).ok_or("rejected: 快照清单解析失败")?;

    let to = a.to.clone();
    if to.starts_with(&dest) {
        return Err(format!(
            "rejected: --to {} 落在快照目录 {} 内（会破坏快照）",
            to.display(),
            dest.display()
        )
        .into());
    }
    let _src_root2 = src_root();
    let in_place = same_path(&to, Path::new(&_src_root2));
    if in_place && !a.yes && !a.dry_run {
        return Err(
            "bad_args: 目标是**在役仓库**（原路径 E:/A-data）；覆盖写必须显式 --yes（建议先 --dry-run 看计划）"
                .into(),
        );
    }

    // ---- 计划 ----
    let files = collect_tree(&mirror)?;
    let total_files = files.len() as u64;
    let total_bytes: u64 = files.iter().map(|(_, n, _)| *n).sum();
    let mut to_copy: Vec<&(String, u64, SystemTime)> = Vec::new();
    let mut identical = 0u64;
    for f in &files {
        match fs::metadata(restore_dest(&to, &a.to_data, &f.0)) {
            Ok(md) if md.len() == f.1 => identical += 1,
            _ => to_copy.push(f),
        }
    }
    let bytes_to_copy: u64 = to_copy.iter().map(|f| f.1).sum();
    // 目标里多出来的（快照不含）—— 只统计，绝不删
    let mut extra_count = 0u64;
    let mut extra_sample: Vec<String> = Vec::new();
    if to.exists() {
        let snap_set: std::collections::HashSet<&str> =
            files.iter().map(|(r, _, _)| r.as_str()).collect();
        for (rel, _, _) in collect_tree(&to)? {
            if !snap_set.contains(rel.as_str()) {
                extra_count += 1;
                if extra_sample.len() < 10 {
                    extra_sample.push(rel);
                }
            }
        }
    }

    out(&format!(
        "[restore] 快照 {}（{} 档，{}）→ {}",
        a.stamp,
        snap.tier,
        if snap.complete { "完整" } else { "不完整" },
        to.display()
    ));
    out(&format!(
        "[restore] 目标{}：清单 {} 文件 / {}",
        if in_place {
            " = **在役仓库**（覆盖写）"
        } else {
            " = 异路径（DuckLake catalog 需 --rewrite-catalog 才可直接挂载）"
        },
        thousands(total_files),
        human_bytes(total_bytes)
    ));
    out(&format!(
        "[restore] 计划：需拷贝 {}（{}）/ 已一致 {} / 目标多出 {}（不删）",
        thousands(to_copy.len() as u64),
        human_bytes(bytes_to_copy),
        thousands(identical),
        thousands(extra_count)
    ));

    if a.dry_run {
        out("[restore] dry-run 结束：未写入任何文件");
        if as_json {
            out_stdout(&format!(
                "{}",
                emit::ok(
                    "backup",
                    &json!({
                        "stamp": a.stamp, "tier": snap.tier, "to": to.display().to_string(),
                        "in_place": in_place, "dry_run": true,
                        "files": total_files, "bytes_total": total_bytes,
                        "to_copy": to_copy.len(), "bytes_to_copy": bytes_to_copy,
                        "identical": identical, "extra_in_target": extra_count,
                        "extra_sample": extra_sample, "copied": 0, "bytes_copied": 0,
                    })
                )
            ));
        }
        return Ok(());
    }

    // ---- 执行 ----
    let t0 = Instant::now();
    let mut copied = 0u64;
    let mut copied_bytes = 0u64;
    for f in &to_copy {
        copy_file(
            &mirror.join(&f.0),
            &restore_dest(&to, &a.to_data, &f.0),
            f.2,
        )?;
        copied += 1;
        copied_bytes += f.1;
        if copied.is_multiple_of(5000) {
            out(&format!(
                "[restore]   已拷贝 {} 文件 / {}",
                thousands(copied),
                human_bytes(copied_bytes)
            ));
        }
    }

    // ---- 跨路径：改写恢复副本内的 catalog data_path ----
    let mut rewritten: Vec<Value> = Vec::new();
    if a.rewrite {
        for (rel, _, _) in &files {
            if !rel.ends_with("/catalog.db") {
                continue;
            }
            let p = to.join(rel);
            let want = format!(
                "{}/data/",
                p.parent()
                    .unwrap_or(Path::new("."))
                    .to_string_lossy()
                    .replace('\\', "/")
            );
            match rewrite_catalog_data_path(&p, &want) {
                Ok(Some(old)) => {
                    out(&format!(
                        "[restore]   catalog 改写：{rel}
              {old} → {want}"
                    ));
                    rewritten.push(json!({"catalog": rel, "from": old, "to": want}));
                }
                Ok(None) => {}
                Err(e) => {
                    return Err(format!("error: 改写 catalog 失败 {rel}: {e}").into());
                }
            }
        }
    }

    // ---- 可选核验：快照清单里的文件在目标存在且大小一致 ----
    let mut verify = Value::Null;
    if a.verify {
        let mut missing: Vec<String> = Vec::new();
        let mut mismatched: Vec<String> = Vec::new();
        let mut present = 0u64;
        for (rel, size, _) in &files {
            match fs::metadata(restore_dest(&to, &a.to_data, rel)) {
                Ok(md) if md.len() == *size => present += 1,
                Ok(md) => mismatched.push(format!("{rel}（清单 {size} vs 实际 {}）", md.len())),
                Err(_) => missing.push(rel.clone()),
            }
        }
        let ok = missing.is_empty() && mismatched.is_empty();
        out(&format!(
            "[restore] 核验：{}/{} 文件在目标存在且大小一致（缺 {} / 不符 {}）",
            thousands(present),
            thousands(total_files),
            missing.len(),
            mismatched.len()
        ));
        verify = json!({
            "ok": ok, "expected_files": total_files, "present": present,
            "missing": missing.len(), "mismatched": mismatched.len(),
            "missing_sample": missing.iter().take(10).collect::<Vec<_>>(),
            "mismatched_sample": mismatched.iter().take(10).collect::<Vec<_>>(),
        });
        if !ok {
            if as_json {
                out_stdout(&format!(
                    "{}",
                    emit::fail("backup", "rejected", "恢复核验不过：目标与快照清单不一致")
                ));
            }
            return Err(
                "rejected: 恢复核验不过（目标与快照清单不一致，见 missing/mismatched）".into(),
            );
        }
    }

    let seconds = t0.elapsed().as_secs_f64();
    out(&format!(
        "[restore] 完成：拷贝 {} 文件 / {}，耗时 {:.1}s",
        thousands(copied),
        human_bytes(copied_bytes),
        seconds
    ));
    if as_json {
        out_stdout(&format!(
            "{}",
            emit::ok(
                "backup",
                &json!({
                    "stamp": a.stamp, "tier": snap.tier, "to": to.display().to_string(),
                    "in_place": in_place, "dry_run": false,
                    "files": total_files, "bytes_total": total_bytes,
                    "to_copy": to_copy.len(), "bytes_to_copy": bytes_to_copy,
                    "identical": identical, "extra_in_target": extra_count,
                    "extra_sample": extra_sample,
                    "copied": copied, "bytes_copied": copied_bytes,
                    "seconds": (seconds * 10.0).round() / 10.0,
                    "rewritten_catalogs": rewritten, "verify": verify,
                })
            )
        ));
    }
    Ok(())
}

// 注（2026-10-01）：以下三行原为 `///` 文档注释，但其描述的 item 已不存在（孤儿 doc
// comment，clippy::empty_line_after_doc_comments 报警）—— 降级为普通注释保留信息。
// 递归收集目录下所有 .parquet 的 (文件名, 字节数)。
// DuckLake 的 data_file.path 只存**文件名**（`path_is_relative`），真实位置是
// `<lake>/data/<schema>/<table>[/<分区>]/<文件名>`，故按文件名匹配最稳。
// ---------------------------------------------------------------- 数据层锚点 / 自动备份

/// lake 注册表（key → 目录名），与 lakedb.py 的 LAKES 同构
/// （2026-10-02 加 `crypto`；2026-10-05 加 `ann`；2026-10-12 加 `rep`；2026-10-13 加 `fut`；
///  `bt` 目录已退役但仍列出， lake_snapshot_stat 对不存在目录返回 (-1,-1)）
const LAKE_DIRS: &[(&str, &str)] = &[
    ("biz", "ducklake"),
    ("fin", "ducklake_fin"),
    ("idx", "ducklake_idx"),
    ("pools", "ducklake_pools"),
    ("ind", "ducklake_ind"),
    // 2026-10-28 P4：crypto 换库到 v2（目录名不再等于 `ducklake_<key>` —— 约定单一来源是
    // `scripts/v2/路径.py::lake_dir()`；门禁「注册表同构判据」逐值核对本表）
    ("crypto", "ducklake_crypto_v2"),
    ("ann", "ducklake_ann"),
    ("rep", "ducklake_rep"),
    ("fut", "ducklake_fut"),
    // tradfi：2026-12-05 新增（币安 TradFi 永续，阶段 A）。业务层 ⇒ 必须进 EXCLUDE_PREFIXES。
    ("tradfi", "ducklake_tradfi"),
    ("bt", "ducklake_bt"),
];

/// 锚点的**顶层维度**（`data_anchor()` 返回 JSON 的顶层键，顺序即人读输出顺序）。
///
/// 🔴 为什么要单列成常量（DEF-20261030-05）：`--help` 里曾写死「六 lake 快照水位」，
/// 而锚点早已是 lake 水位 + 事实层 + 原始层细目 + 元数据。现在 `--help` 的「N 维 / 维度清单」
/// 由本常量派生 ⇒ 增删维度只改这里 + `data_anchor()`，两处由单测 `anchor_dims_match_data_anchor`
/// 对着 `data_anchor()` 的源码钉住（漏改当场红）。
pub(crate) const ANCHOR_DIMS: &[&str] = &["lakes", "parquet_v2", "data", "fact_1min", "meta"];

/// `--help` 用的锚点维度清单（派生自 [`ANCHOR_DIMS`]）。
pub(crate) fn anchor_dims() -> Vec<&'static str> {
    ANCHOR_DIMS.to_vec()
}

/// 锚点覆盖的 lake 键数 = [`LAKE_DIRS`] 的条目数（**含已退役但仍列出的 `bt`**：
/// `lake_snapshot_stat` 对它返回 -1/-1，键仍在 JSON 里 ⇒ 数错会让"漏检 4 个键"复发）。
pub(crate) fn anchor_lake_keys() -> usize {
    LAKE_DIRS.len()
}

/// 读一个 lake catalog 的 (快照数, 最大 snapshot_id)；库不存在返回 (-1,-1)。
/// DuckLake 的一切数据变更都会在 catalog 里留下新 snapshot → 这就是"数据层锚点"的原子。
fn lake_snapshot_stat(cat: &Path) -> Result<(i64, i64), Box<dyn std::error::Error>> {
    if !cat.exists() {
        return Ok((-1, -1));
    }
    let conn = duckdb::Connection::open_in_memory()?;
    conn.execute("SET autoinstall_known_extensions = false", [])?;
    conn.execute("SET autoload_known_extensions = false", [])?;
    conn.execute("LOAD sqlite", [])?;
    let cat_s = cat.to_string_lossy().replace('\\', "/").replace('\'', "''");
    conn.execute(
        &format!("ATTACH '{cat_s}' AS c (TYPE SQLITE, READ_ONLY)"),
        [],
    )?;
    let row = conn.query_row(
        "SELECT count(*), coalesce(max(snapshot_id), -1) FROM c.ducklake_snapshot",
        [],
        |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)),
    )?;
    Ok(row)
}

/// 目录递归统计 → (文件数, 字节数, 最新 mtime 秒)
fn dir_stat(dir: &Path) -> (usize, u64, u64) {
    fn go(d: &Path, n: &mut usize, b: &mut u64, m: &mut u64) {
        if let Ok(rd) = fs::read_dir(d) {
            for e in rd.flatten() {
                if let Ok(md) = e.metadata() {
                    if md.is_dir() {
                        go(&e.path(), n, b, m);
                    } else {
                        *n += 1;
                        *b += md.len();
                        let t = mtime_of(&md)
                            .duration_since(UNIX_EPOCH)
                            .map(|x| x.as_secs())
                            .unwrap_or(0);
                        if t > *m {
                            *m = t;
                        }
                    }
                }
            }
        }
    }
    let (mut n, mut b, mut m) = (0usize, 0u64, 0u64);
    go(dir, &mut n, &mut b, &mut m);
    (n, b, m)
}

/// **数据层锚点**：只反映"数据内容是否变化"，不含代码/文档。
/// 组成 = 七个 lake 的 catalog 快照水位 + 事实层最新月（文件数/字节/最新 mtime）
///        + 元数据目录（交易日历等）指纹。
/// 用途：`backup auto` 据此判断"要不要打新快照"；快照清单里记一份，供下次比对。
fn data_anchor() -> Result<serde_json::Value, Box<dyn std::error::Error>> {
    let root = Path::new(SRC_ROOT);
    let mut lakes = serde_json::Map::new();
    for (key, dir) in LAKE_DIRS {
        let cat = root.join(dir).join("catalog.db");
        let (n, mx) = lake_snapshot_stat(&cat).unwrap_or((-1, -1));
        lakes.insert((*key).to_string(), json!({ "snapshots": n, "max_id": mx }));
    }
    // 事实层（一）：**整个事实层 + 原始层**（现在都在 **D 盘**，见 `DATA_SOURCES`）都要进锚点。
    // 只盯 `1min\<最新月>` 会漏掉 adj_factor / 财务九表 / 补写的历史月份
    // （2026-09-29 由写方插桩 agent 反查发现：那三类写入锚点不变 → 钩子空转不备份）。
    // 递归统计数百个文件 = 毫秒级，成本可忽略。
    // 🔴 **2026-10-17 三层架构**：这里原写 `root.join("parquet_v2")`（经 E 侧 junction 读 D 盘）。
    //    终态删 junction 后它会量到"空"⇒ **锚点恒定 ⇒ `backup auto` 永远认为"数据没变"
    //    ⇒ 自动备份静默空转**（比报错更难发现 —— 它不报错）。故改为直接量 D 盘两层。
    let (mut pv2_files, mut pv2_bytes, mut pv2_mtime) = (0usize, 0u64, 0u64);
    let mut data_dirs = serde_json::Map::new();
    for (ns, path) in DATA_SOURCES {
        let (f, b, m) = dir_stat(Path::new(path));
        pv2_files += f;
        pv2_bytes += b;
        pv2_mtime = pv2_mtime.max(m);
        data_dirs.insert(
            (*ns).to_string(),
            json!({"files": f, "bytes": b, "mtime": m}),
        );
    }
    // 事实层（二）：1min 最新月另记一份，供人读与排障（月目录名形如 2026-09）
    let fact_root = Path::new("D:/A-data/fact").join("1min");
    let mut latest: Option<(String, PathBuf)> = None;
    if let Ok(rd) = fs::read_dir(&fact_root) {
        for e in rd.flatten() {
            let name = e.file_name().to_string_lossy().to_string();
            // 只认 YYYY-MM 月份目录：`_fails` 之类辅助目录的字典序反而更大
            // （`_` > `2`），不排除会把锚点永远钉在辅助目录上、事实层维度失效。
            let b = name.as_bytes();
            let is_month = b.len() == 7 && b[0].is_ascii_digit() && b[4] == b'-';
            if e.path().is_dir()
                && is_month
                && (latest.is_none() || name > latest.as_ref().unwrap().0)
            {
                latest = Some((name, e.path()));
            }
        }
    }
    let (month, ff, fb, fm) = match &latest {
        Some((n, p)) => {
            let (a, b, c) = dir_stat(p);
            (n.clone(), a, b, c)
        }
        None => (String::new(), 0, 0, 0),
    };
    let (mf, mb, mm) = dir_stat(&root.join("元数据"));
    Ok(json!({
        "lakes": lakes,
        // `parquet_v2` 是**历史字段名**（旧快照的口径 = E 侧 parquet_v2 一棵树）；
        // 2026-10-17 起它的值 = D 盘原始层 + 事实层两层的合计，细目见 `data`。
        "parquet_v2": { "files": pv2_files, "bytes": pv2_bytes, "mtime": pv2_mtime },
        "data": data_dirs,
        "fact_1min": { "month": month, "files": ff, "bytes": fb, "mtime": fm },
        "meta": { "files": mf, "bytes": mb, "mtime": mm },
    }))
}

/// 从快照目录读回它记录的 data_anchor（旧快照没有此字段 → None）
fn snap_anchor(dir: &Path) -> Option<serde_json::Value> {
    let txt = fs::read_to_string(dir.join(MANIFEST)).ok()?;
    let v: serde_json::Value = serde_json::from_str(&txt).ok()?;
    v.get("data_anchor").cloned()
}

/// `backup anchor` —— 打印当前数据层锚点（排障/编排用）
pub fn cmd_anchor(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut as_json = false;
    for x in rest {
        match x.as_str() {
            "--json" => as_json = true,
            other => return Err(format!("bad_args: anchor 未知参数 {other}").into()),
        }
    }
    let a = data_anchor()?;
    if as_json {
        out_stdout(&format!(
            "{}",
            json!({"schema": 1, "ok": true, "command": "anchor", "data": a})
        ));
    } else {
        let lakes = a.get("lakes").and_then(|v| v.as_object());
        if let Some(m) = lakes {
            let mut parts = Vec::new();
            for (k, v) in m {
                let n = v.get("snapshots").and_then(|x| x.as_i64()).unwrap_or(-1);
                let mx = v.get("max_id").and_then(|x| x.as_i64()).unwrap_or(-1);
                parts.push(format!("{k}={n}/{mx}"));
            }
            out(&format!("[anchor] lake 快照水位: {}", parts.join("  ")));
        }
        let f = a.get("fact_1min").cloned().unwrap_or(json!({}));
        out(&format!(
            "[anchor] 事实层最新月 {}: {} 文件 / {} / mtime {}",
            f.get("month").and_then(|v| v.as_str()).unwrap_or("-"),
            f.get("files").and_then(|v| v.as_u64()).unwrap_or(0),
            human_bytes(f.get("bytes").and_then(|v| v.as_u64()).unwrap_or(0)),
            f.get("mtime").and_then(|v| v.as_u64()).unwrap_or(0),
        ));
        let p2 = a.get("parquet_v2").cloned().unwrap_or(json!({}));
        out(&format!(
            "[anchor] 事实层 parquet_v2 全量: {} 文件 / {}",
            p2.get("files").and_then(|v| v.as_u64()).unwrap_or(0),
            human_bytes(p2.get("bytes").and_then(|v| v.as_u64()).unwrap_or(0)),
        ));
        let m = a.get("meta").cloned().unwrap_or(json!({}));
        out(&format!(
            "[anchor] 元数据目录: {} 文件 / {}",
            m.get("files").and_then(|v| v.as_u64()).unwrap_or(0),
            human_bytes(m.get("bytes").and_then(|v| v.as_u64()).unwrap_or(0)),
        ));
    }
    Ok(())
}

/// `backup auto` —— **数据层锚点变化才打快照**（幂等，可挂计划任务/日更收尾）。
/// 无变化 → 立即返回（秒级），不产生任何快照；`--min-interval` 另加最小间隔节流。
/// 节流判定（**纯函数**，2026-10-18 抽出以便测试）：距上次快照 < `min_interval` 分钟 ⇒ true。
///
/// 抽出来的理由：原逻辑内联在 `cmd_auto` 里（依赖文件系统），**没法测**——
/// 而 2026-10-18 那次雪崩恰恰就藏在这里（用"最新**完整**快照"算间隔 ⇒ 在写的那份被滤掉 ⇒ 永不节流）。
/// `last_secs` = **任意最新快照目录**的 mtime（含在写的）；`None` = 一份都没有 ⇒ 不节流。
/// 备份节奏的**策略下限**（分钟）：老板 2026-10-20 令「G 盘备份一天一份」⇒ 1440。
/// 为什么要有这一层见 `cmd_auto` 里那段长注释（计划任务那条命令需要管理员权限才能改）。
fn backup_daily_floor() -> u64 {
    1440
}

/// `--min-interval` 与策略下限的合成口径：**只能更保守，不能更频繁**。
/// 纯函数（自检可断言，不必碰真盘）。
fn effective_min_interval(arg: u64, floor: u64) -> u64 {
    arg.max(floor)
}

fn is_throttled(now_secs: u64, last_secs: Option<u64>, min_interval: u64) -> bool {
    if min_interval == 0 {
        return false;
    }
    match last_secs {
        Some(t) => now_secs.saturating_sub(t) < min_interval * 60,
        None => false,
    }
}

pub fn cmd_auto(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut dest = PathBuf::from(DEFAULT_DEST);
    let mut tier = "light".to_string();
    let mut label: Option<String> = None;
    let mut dry_run = false;
    let mut as_json = false;
    let mut min_interval: u64 = 0;
    let mut passthru: Vec<String> = Vec::new();
    let mut i = 0;
    while i < rest.len() {
        match rest[i].as_str() {
            "--dest" => {
                dest = PathBuf::from(take_val(rest, i + 1, "--dest")?);
                i += 2;
            }
            "--tier" => {
                tier = take_val(rest, i + 1, "--tier")?.to_string();
                i += 2;
            }
            "--label" => {
                label = Some(take_val(rest, i + 1, "--label")?.to_string());
                i += 2;
            }
            "--min-interval" => {
                min_interval = take_val(rest, i + 1, "--min-interval")?
                    .parse()
                    .map_err(|_| "bad_args: --min-interval 需为分钟数")?;
                i += 2;
            }
            "--dry-run" => {
                dry_run = true;
                i += 1;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            other => return Err(format!("bad_args: auto 未知参数 {other}").into()),
        }
    }
    // 🔴 **2026-10-23（DEF-20261020-01 同根的第二层）：抢锁挪到"算锚点之前"。**
    //
    // 为什么（**现场实测，不是推测**）：写方 hook（`spawn_auto_backup`）是"一写就 spawn 一个"，
    // 2026-10-23 09:31 实测同一时刻有 **13 个 `md_tools.exe backup auto`** 在跑 ——
    // 它们一个都不会打快照（都被节流 skip），但**每一个都要先把锚点算一遍**
    // （递归扫 `D:\A-data\raw` 的 182,349 个文件 + 10 个 lake catalog）⇒ 十三份全树扫描互相拖慢，
    // 正是"重活叠加把一切判据拖成假超时"的那种形态。
    // 旧顺序是「读锚点 → 判定 → 抢锁」，锁只覆盖最后一步 ⇒ 风暴里每个进程都付了扫描代价。
    // 新顺序：「抢锁 → 读锚点 → 判定 → 打快照」—— 扫锚点也是**读后写**的一部分（判据必须可信），
    // 抢不到的进程 **一句 rc=0 秒退**（`reason=locked`），不再扫全树。
    //
    // `--dry-run` 不抢锁（只读、且要能预先判读"真跑会不会被拦"），改为**只读偷看**锁的状态。
    let lock_path = dest.join(".auto.lock");
    let peek = read_lock_state(&lock_path);
    // 🔴 DEF-20261214-01 ③：陈旧锁（pid 已死 / 超 24h）在 **acquire 之前**先只读探一眼 ——
    //    `AutoLock::acquire` 会静默回收它，回收之后就没法再判断"这一轮是不是接管了别人的陈旧锁"。
    let stale_seen = peek.filter(|(pid, age, alive)| lock_is_stale(*pid, *age, *alive));
    let _guard: Option<AutoLock> = if dry_run {
        None
    } else {
        match AutoLock::acquire(&lock_path) {
            LockTry::Acquired(g) => {
                if let Some((hp, ha, ha_alive)) = stale_seen {
                    out(&stale_lock_warn(hp, ha, ha_alive));
                }
                Some(g)
            }
            LockTry::Busy {
                holder,
                age_secs,
                alive,
            } => {
                let held_min = age_secs / 60;
                let holder_txt = match (holder, alive) {
                    (Some(p), true) => format!("pid={p}（仍在运行，已持有 {held_min} 分钟）"),
                    (Some(p), false) => format!("pid={p}（进程已退出，宽限期内）"),
                    (None, _) => "pid 不可知（老格式锁文件）".to_string(),
                };
                let msg = format!(
                    "另一个 backup 正在打快照：{holder_txt} ⇒ 背压 skip（不抢锁）。\
                     ⚠ 对方若走 throttled/unchanged 分支跳过**不会**记录锚点 ⇒ 若 24h 内仍无新快照，\
                     人工 `md_tools backup snapshot`（DEF-20261209-03）。\
                     ⚠ 它期间占着 md_tools.exe ⇒ `build.py build --release` 会 LNK1104（已知陷阱 #15）\
                     —— 要编译就等它跑完或先结束它"
                );
                if as_json {
                    out_stdout(&format!(
                        "{}",
                        json!({"schema": 1, "ok": true, "command": "auto",
                               "data": {"action": "skip", "reason": "locked",
                                        "holder_pid": holder,
                                        "holder_alive": alive,
                                        "held_min": held_min}})
                    ));
                } else {
                    out(&format!("[backup auto] {msg}"));
                }
                return Ok(());
            }
        }
    };
    let cur = data_anchor()?;
    // 最近一份完整快照
    // list_snaps 是「新 → 旧」降序，故取 first() 才是最近一份完整快照
    let snaps: Vec<Snap> = list_snaps(&dest)
        .into_iter()
        .filter(|s| s.complete)
        .collect();
    let last = snaps.first();
    let last_anchor = last.and_then(|s| snap_anchor(&dest.join(&s.stamp)));
    let unchanged = last_anchor.as_ref() == Some(&cur);
    // 🔴 2026-10-18 修（**实测雪崩**）：节流的"上次时刻"不能只认**完整**快照。
    //    实测：11:07:53 → 11:09:13 → … → 11:28:46 连出 **16 份**、间隔 ~90s，
    //    而单份快照本身要写 1~2 分钟 ⇒ 真相是 **正在写的那份没有 `_COMPLETE`，被
    //    `filter(|s| s.complete)` 滤掉** ⇒ `last` 仍指向**更早的完整快照** ⇒
    //    `now - then` 早已超过 480 分钟 ⇒ **永不节流** ⇒ 雪崩。
    //    后果实测：近 24h **55 份**（保留策略 ≤3 份/天）、每份 54,425 个硬链接、门禁 B6 判"绕过节流"。
    //    修法：节流时刻取**任意最新快照目录**（含在写的）的 mtime —— 在写目录的 mtime 是
    //    "最近写入时刻"，天然把"同一份还没写完"的这段时间也节流掉。
    //    `unchanged` 仍只用**完整**快照（锚点必须可信，不能用半成品判断"数据没变"）。
    let newest_any = list_snaps(&dest).into_iter().next();
    // 🔴 2026-10-20 老板令「G 盘备份一天一份」的**硬下限**（`--min-interval` 只能更保守、不能更频繁）。
    //
    // 为什么需要这一层（而不是直接改计划任务的参数）：`A-data backup auto` 计划任务里写的是
    // `--min-interval 480`（2026-10-16 口径），而**改那条计划任务需要管理员权限**
    // （S4U 任务；本机 `IsAdmin=False`，`Set-ScheduledTask` 实测"拒绝访问"）。
    // 若只改 Rust/Python 的缺省值，那条任务仍每小时传 480 ⇒ 一天 3 份 ⇒ 老板的要求落空。
    // ⇒ 加一层**策略下限**：缺省 1440（一天），可被 `ADATA_BACKUP_MIN_INTERVAL_FLOOR` 覆盖（0 = 关闭下限）。
    //   手动"立刻打一份"的正确姿势是 `backup snapshot`（不走本函数、不受节流），已在文档写明。
    //
    // 实测依据（2026-10-20）：单份快照 **4.9 小时**（100,796 文件 / 61.5GB），而任务每 120 分钟触发
    // ⇒ 一晚叠出 4 份 `_INCOMPLETE` 残骸（01:33 / 15:27 / 16:01 / 17:13，全卡在 G: 机械盘 IO）。
    let floor: u64 = std::env::var("ADATA_BACKUP_MIN_INTERVAL_FLOOR")
        .ok()
        .and_then(|v| v.trim().parse::<u64>().ok())
        .unwrap_or(backup_daily_floor());
    let eff_min = effective_min_interval(min_interval, floor);
    // 节流：距上次快照不足 min_interval 分钟（判定见 `is_throttled` 的注释：用**任意最新**快照）
    let last_secs = newest_any.and_then(|s| {
        // 快照目录 mtime 作为"上次快照时刻"（在写的目录 = 最近写入时刻）
        fs::metadata(&s.dir)
            .ok()
            .and_then(|md| mtime_of(&md).duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_secs())
    });
    let now_secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let throttled = is_throttled(now_secs, last_secs, eff_min);
    if unchanged || throttled {
        let reason = if unchanged { "unchanged" } else { "throttled" };
        let msg = if unchanged {
            "数据层锚点与最近快照一致 → 跳过（无需备份）"
        } else {
            "距上次快照未满最小间隔 → 跳过"
        };
        if as_json {
            out_stdout(&format!(
                "{}",
                json!({"schema": 1, "ok": true, "command": "auto",
                       "data": {"action": "skip", "reason": reason,
                                "last": last.map(|s| s.stamp.clone()),
                                "min_interval": eff_min,
                                "min_interval_arg": min_interval,
                                "min_interval_floor": floor}})
            ));
        } else {
            out(&format!("[backup auto] {msg}"));
        }
        return Ok(());
    }
    // 背压门（**纯读**）：`--dry-run` 也照算，好让"现在起会不会被拦"可预先判读
    // （dry-run 不抢锁、不落盘，所以它看到的是"此刻"的未完成档 + 锁状态）。
    let gate = inflight_snapshots(&dest);
    let (gate_blocked, gate_detail) = verdict_inflight(&gate, INFLIGHT_ABANDON_SECS);
    // 真跑时锁已经在手（见函数开头）；dry-run 用只读偷看的结果回答"会不会被锁挡住"
    let blocked_by = gate_blocked.or(if dry_run && peek.is_some() {
        Some("locked")
    } else {
        None
    });
    if dry_run {
        let inflight_json: Vec<serde_json::Value> = gate.iter().map(|i| i.to_json()).collect();
        if as_json {
            out_stdout(&format!(
                "{}",
                json!({"schema": 1, "ok": true, "command": "auto",
                       "data": {"action": "snapshot", "dry_run": true,
                                "last": last.map(|s| s.stamp.clone()),
                                "blocked_by": blocked_by,
                                "lock": peek.as_ref().map(|(pid, age, alive)| json!({
                                    "holder_pid": pid, "held_min": age / 60, "holder_alive": alive,
                                })),
                                "inflight": inflight_json,
                                "gate_detail": gate_detail}})
            ));
        } else {
            out("[backup auto] 数据层已变化 → 将打快照（--dry-run，未执行）");
            if let Some((pid, age, alive)) = peek {
                let holder = match pid {
                    Some(p) => format!("pid={p}"),
                    None => "pid 不可知（老格式）".to_string(),
                };
                out(&format!(
                    "[backup auto] 但真跑会被**锁**拦下（reason=locked）：持有者 {holder}，\
                     已持有 {} 分钟，{}",
                    age / 60,
                    if alive {
                        "仍在运行"
                    } else {
                        "进程已退出（宽限期内）"
                    }
                ));
            }
            if let Some(r) = gate_blocked {
                out(&format!(
                    "[backup auto] 但真跑会被**背压**拦下（reason={r}）：{gate_detail}"
                ));
            }
        }
        return Ok(());
    }
    // 持锁（已在函数开头抢到）后再判一次背压：**已有写者活着 ⇒ 绝不起新一轮**。
    // 这条覆盖 `backup snapshot`（手工/「A-data backup raw」计划任务）那条**不持 auto 锁**的路径。
    if let Some(reason) = gate_blocked {
        if as_json {
            out_stdout(&format!(
                "{}",
                json!({"schema": 1, "ok": true, "command": "auto",
                       "data": {"action": "skip", "reason": reason,
                                "inflight": gate.iter().map(|i| i.to_json())
                                    .collect::<Vec<_>>(),
                                "gate_detail": gate_detail}})
            ));
        } else {
            out(&format!(
                "[backup auto] 背压 skip（reason={reason}）：{gate_detail}"
            ));
        }
        return Ok(()); // guard 在此 drop ⇒ 释放锁
    }
    if !gate_detail.is_empty() {
        out(&gate_detail); // 放弃的残留：照常起，但大声报出来
    }
    passthru.push("--tier".into());
    passthru.push(tier);
    passthru.push("--dest".into());
    passthru.push(dest.to_string_lossy().to_string());
    // 🔴 **2026-10-16：`auto` 一律 `--no-prune`**（自动快照不再顺手删旧档）。
    //    实测：删一份 3 万文件的快照在 G: 上要 **40 分钟级**（实测 ~12 条/秒；而"新建 500 个文件
    //    再删掉"是 1,400~2,100 条/秒 —— 老快照的删除受 MFT 碎片/冷元数据支配），
    //    而 `.auto.lock` 在整段 prune 期间一直被持有 ⇒ **快照会被一段几小时的删除堵住**（RPO 被拖长）。
    //    口径：快照 = 快而勤（写方 hook / 计划任务），**删除 = 独立的慢活**
    //    （计划任务「A-data backup prune」每天 `backup prune --yes`，不占快照锁）。
    //    ⚠️ **空间守卫不受影响**：盘余不够时仍在第 2 步按保留策略清（那是安全闸，不经 `--no-prune`）。
    //    判据 = `质检\备份体检.py` B7（该删的有没有删掉）+ B1（prune 任务 Last Result）。
    passthru.push("--no-prune".into());
    if let Some(l) = &label {
        passthru.push("--label".into());
        passthru.push(l.clone());
    }
    if as_json {
        passthru.push("--json".into());
    }
    cmd_snapshot(&passthru)
}

// ── 互斥与背压（DEF-20261020-01，2026-10-23）───────────────────────────────────────
//
// 🔴 事故机理（实测，不是推测）：2026-10-20 出现 **4 个并发 `md_tools backup auto`**
// （启动 14:52 / 15:26 / 15:59 / 17:10），4 份 `_COMPLETE=False` 残骸、`md_tools.exe` 被占到
// 无法 relink。根因是**互斥锁的"陈旧"口径与快照时长不匹配**：
//   旧 `AutoLock` 只看锁文件 mtime，> 1800 s（30 分钟）就判陈旧并删掉抢锁；
//   而 `backup list` 实测单份快照耗时 **2414 s / 3793 s / 17,580 s**（40 分钟 / 63 分钟 / 4.9 小时）
//   ⇒ 只要一轮快照超过 30 分钟，**活着的持有者就会被判"陈旧"**、锁被下一个 auto 抢走
//   ⇒ 30~70 分钟起一份、四份并行写同一棵树（与事故时间线逐个对上）。
// 修法（三层，缺一层都能复现）：
//   ① **判活不判时间**：持有者进程还活着 ⇒ 永不抢锁（`pid_alive`）；
//      只有"写者已退出"才回收，且给 `LOCK_ORPHAN_GRACE_SECS` 宽限（防"刚 create 还没写 pid"）。
//   ② **背压**：真起新一轮前，`dest` 下若已有**写者还活着**的 `_COMPLETE=False` 目录 ⇒ 直接 skip
//      （覆盖 `backup snapshot` 手工/计划任务这条不持锁的路径）。
//   ③ **失败要可判读**：跳过一律 `rc=0` + 打印原因（人读 stderr / `--json` 带 `reason`+持有者 pid），
//      判据侧另有 `质检\备份体检.py` B12 兜底（并发进程数 / 未完成份数）。

/// 锁文件 / `_INCOMPLETE` 标记的内容（**首行永远是裸 pid**：老二进制只读 `trim()` 比对，
/// 新二进制用 `marker_pid` 解析；后面几行给人看与排障）。
fn owner_marker_body(pid: u32) -> String {
    format!("{pid}\npid={pid}\nstarted={}\n", unix_secs())
}

/// 从锁文件 / `_INCOMPLETE` 内容里取 pid。**兼容两种格式**：
/// 老格式 = 裸 pid 一行；新格式 = `pid=<n>` 行（外加 `started=<epoch>`）。
fn marker_pid(body: &str) -> Option<u32> {
    for line in body.lines() {
        let l = line.trim();
        if l.is_empty() {
            continue;
        }
        if let Some(rest) = l.strip_prefix("pid=")
            && let Ok(p) = rest.trim().parse::<u32>()
        {
            return Some(p);
        }
        if l.chars().all(|c| c.is_ascii_digit())
            && let Ok(p) = l.parse::<u32>()
        {
            return Some(p);
        }
    }
    None
}

/// 老格式（读不出 pid）锁的兜底陈旧阈值：**历史口径，保留**（v0.1 二进制只写 pid 也读得出，
/// 所以这条实际上只接"文件被截断/手写"这种边角）。
const LOCK_STALE_SECS: u64 = 1800;
/// 写者**已退出**时的回收宽限：防两台机器/两个进程在"刚 create、还没写 pid"的瞬间互相踩。
const LOCK_ORPHAN_GRACE_SECS: u64 = 120;
/// 活着的持有者也不会被抢锁 —— 除非它已持有超过这个时长。
/// 为什么还要上限：极端情况下进程 pid 被复用（真的是别的进程了）会让锁永远不释放；
/// 24 h 远超任何真实快照（看门狗 15 分钟零进展就掐），所以这个上限不会制造并发。
const LOCK_MAX_HOLD_SECS: u64 = 86_400;

/// 锁该不该被回收（**纯函数**，单测直接喂数字）。
/// `holder` = 读写出的 pid；`alive` = `pid_alive(holder)` 的结果；`age_secs` = 锁文件 mtime 年龄。
fn lock_is_stale(holder: Option<u32>, age_secs: u64, alive: bool) -> bool {
    match holder {
        // 活着 ⇒ 只有"活过 24h"才当作 pid 复用（正常快照绝不可能跑满一天）
        Some(_) if alive => age_secs > LOCK_MAX_HOLD_SECS,
        // 已退出 ⇒ 宽限后回收（这是**主路径**：上一轮崩了/被看门狗掐了，锁要能自愈）
        Some(_) => age_secs > LOCK_ORPHAN_GRACE_SECS,
        // 读不出 pid（老文件/被截断）⇒ 退回历史 30 分钟口径
        None => age_secs > LOCK_STALE_SECS,
    }
}

/// 陈旧锁接管的人读 WARN（**pure** —— 自检直接喂数字）。
/// 🔴 DEF-20261214-01 ③：陈旧 `.auto.lock` 必须被**自动接管并大声报出**（以前静默回收 ⇒
/// 上一轮是不是死在半路、锁是旧的还是有人正拿着，从输出上看不出来）。
fn stale_lock_warn(pid: Option<u32>, age_secs: u64, alive: bool) -> String {
    let who = match pid {
        Some(p) => format!("pid={p}"),
        None => "pid 不可知（老格式/被截断）".to_string(),
    };
    format!(
        "[backup auto] ⚠ 接管陈旧 .auto.lock：{who}，已存在 {} 分钟，{} ⇒ 上一轮快照没清锁就退了\
         （崩溃/被杀）；本轮继续（不是并发写者）",
        age_secs / 60,
        if alive {
            "持有者超 24h 上限（按 pid 复用判陈旧）"
        } else {
            "持有者进程已退出"
        }
    )
}

/// 抢锁结果：`Busy` 带上持有者信息，好让调用方打出**可判读**的跳过原因（而不是默默放行）。
enum LockTry {
    Acquired(AutoLock),
    Busy {
        holder: Option<u32>,
        age_secs: u64,
        alive: bool,
    },
}

/// **只读**偷看锁状态：`(持有者 pid, 已持有秒数, 是否仍存活)`；锁文件不存在 ⇒ `None`。
/// 给 `--dry-run`（不抢锁，但要能回答"真跑会不会被拦"）与 `spawn_auto_backup`（风暴抑制）用。
fn read_lock_state(path: &Path) -> Option<(Option<u32>, u64, bool)> {
    let md = fs::metadata(path).ok()?;
    let age = mtime_of(&md).elapsed().map(|d| d.as_secs()).unwrap_or(0);
    let pid = fs::read_to_string(path).ok().and_then(|s| marker_pid(&s));
    let alive = pid.map(pid_alive).unwrap_or(false);
    Some((pid, age, alive))
}

/// `backup auto` 的进程间互斥锁（`.auto.lock`）。
/// 为什么需要：数据写方（build-biz/build-ind/落地脚本…）收尾时各自 spawn 一个 auto，
/// 而"读锚点 → 判定 → 打快照"是读后写；不加锁会两个进程同时判定"数据变了"、
/// 各打一份快照（既浪费又互相干扰硬链接基线）。
struct AutoLock(PathBuf);
impl AutoLock {
    fn acquire(path: &Path) -> LockTry {
        if let Ok(md) = fs::metadata(path) {
            let mt = mtime_of(&md);
            let age = mt.elapsed().map(|d| d.as_secs()).unwrap_or(u64::MAX);
            let holder = fs::read_to_string(path).ok().and_then(|s| marker_pid(&s));
            let alive = holder.map(pid_alive).unwrap_or(false);
            if lock_is_stale(holder, age, alive) {
                // ⚠️ 回收前**复核 mtime 没变**：否则可能把"别人刚刚抢到的新锁"删掉
                //    （两个进程同时判旧锁陈旧 ⇒ A 删了建新锁 ⇒ B 再删 A 的锁 = 双持有）。
                //    这是省事版 CAS；残余竞态窗口 = 微秒级，且第二层背压（`_INCOMPLETE` 判活）
                //    会把漏网的并发拦住（见 `inflight_snapshots`）。
                if let Ok(md2) = fs::metadata(path)
                    && mtime_of(&md2) == mt
                {
                    let _ = fs::remove_file(path);
                }
            }
        }
        match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(path)
        {
            Ok(mut f) => {
                use std::io::Write as _;
                let _ = write!(f, "{}", owner_marker_body(std::process::id()));
                LockTry::Acquired(AutoLock(path.to_path_buf()))
            }
            Err(_) => {
                // 抢不到 ⇒ 报告当前持有者（可能刚被别人建出来）
                let md = fs::metadata(path).ok();
                let age_secs = md
                    .as_ref()
                    .and_then(|m| mtime_of(m).elapsed().ok())
                    .map(|d| d.as_secs())
                    .unwrap_or(0);
                let holder = fs::read_to_string(path).ok().and_then(|s| marker_pid(&s));
                let alive = holder.map(pid_alive).unwrap_or(false);
                LockTry::Busy {
                    holder,
                    age_secs,
                    alive,
                }
            }
        }
    }
}
impl Drop for AutoLock {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

/// `dest` 下一份**未完成快照**（有 `_INCOMPLETE`、无 `_COMPLETE`）及其写者状态。
/// `alive`：`Some(true)` 写者还活着 / `Some(false)` 已退出 / `None` 读不出 pid（老格式空标记）。
#[derive(Debug, Clone)]
struct Inflight {
    stamp: String,
    /// `_INCOMPLETE` 标记自身 mtime 的年龄（秒）—— 写者**开打时**落这个标记、完成时删掉，
    /// 所以它是"这一轮什么时候开的"，不是"最后进展"（进展看 `.aborted-*` 与看门狗）。
    age_secs: u64,
    pid: Option<u32>,
    alive: Option<bool>,
}

impl Inflight {
    fn to_json(&self) -> serde_json::Value {
        json!({
            "stamp": self.stamp,
            "age_min": self.age_secs / 60,
            "pid": self.pid,
            "writer_alive": self.alive,
        })
    }
}

/// 扫 `dest` 里正在写/写残了的快照（**纯读**，不抢锁、不动文件）。
/// 只认"名字恰好 `YYYYMMDD_HHMMSS`"的目录 —— `.deleting` 残留、`.aborted-*` 标记一概不碰
/// （口径与 `list_snaps` 一致：`.deleting` 不是快照）。
fn inflight_snapshots(dest: &Path) -> Vec<Inflight> {
    let mut out_v: Vec<Inflight> = Vec::new();
    let Ok(rd) = fs::read_dir(dest) else {
        return out_v;
    };
    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().to_string();
        if !(name.len() == 15 && stamp_parts(&name).is_some()) {
            continue;
        }
        let p = e.path();
        if !p.is_dir() {
            continue;
        }
        let marker = p.join(INCOMPLETE);
        if !marker.exists() || p.join(COMPLETE).exists() {
            continue;
        }
        let age_secs = fs::metadata(&marker)
            .ok()
            .and_then(|m| mtime_of(&m).elapsed().ok())
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let pid = fs::read_to_string(&marker)
            .ok()
            .and_then(|s| marker_pid(&s));
        let alive = pid.map(pid_alive);
        out_v.push(Inflight {
            stamp: name,
            age_secs,
            pid,
            alive,
        });
    }
    out_v.sort_by(|a, b| b.stamp.cmp(&a.stamp)); // 新 → 旧（与 list_snaps 同序）
    out_v
}

/// 写者已退出/读不出 pid 的未完成档，要等多久才允许起**新一轮**（秒）。
/// 取 6 h = `质检\备份体检.py::INCOMPLETE_STALE_H`（同一口径）：超过它 B3 已经判红
/// ⇒ 此时"再等"只会让备份一直停摆（RPO 无限拉长），宁可起新一轮并**大声报出残留**。
const INFLIGHT_ABANDON_SECS: u64 = 6 * 3600;

/// 背压判据（**纯函数**）：给定未完成档，回答"能不能起新一轮"。
/// 返回 `(Some(reason), 人读说明)` = 不许起；`(None, 说明)` = 可以起（说明可能非空，如放弃残留）。
///
/// 为什么"活着就绝不并行"是硬规则：并发写同一棵树正是 2026-10-20 事故本体
/// （四份快照互抢 G: 机械盘 IO ⇒ 谁都不前进、`md_tools.exe` 被占死 ⇒ 无法编译）。
///
/// 🔴 **2026-12-13 收窄（老板批）**：`incomplete_recent` 只对 **pid 不可知** 的未完成档生效。
/// 写者**已确认退出**的（新格式 marker 里有 pid、`pid_alive=false`）一律放行 + 告警——
/// 它们是残骸（无 `_snapshot.json`），不进基线、不参与恢复，挡着只会让 RPO 无限拉长。
/// 现场：2026-12-12 23:30 的 `backup auto` 被 18:33 的残骸按 `incomplete_recent` 挡住，
/// 导致 daily `light` 档缺 12-11/12-12 两晚（`工作区\备份残骸清理_20261213\rollback.md`）。
fn verdict_inflight(items: &[Inflight], abandon_secs: u64) -> (Option<&'static str>, String) {
    if items.is_empty() {
        return (None, String::new());
    }
    let brief = |v: &[Inflight]| {
        v.iter()
            .take(3)
            .map(|i| {
                format!(
                    "{}（{} 分钟前开，写者 {}）",
                    i.stamp,
                    i.age_secs / 60,
                    match i.alive {
                        Some(true) => match i.pid {
                            Some(p) => format!("pid={p} 仍在跑"),
                            None => "存活".to_string(),
                        },
                        Some(false) => match i.pid {
                            Some(p) => format!("pid={p} 已退出"),
                            None => "已退出".to_string(),
                        },
                        None => "pid 不可知（老格式标记）".to_string(),
                    }
                )
            })
            .collect::<Vec<_>>()
            .join(" / ")
    };
    let live: Vec<&Inflight> = items
        .iter()
        .filter(|i| i.alive == Some(true) && i.age_secs <= LOCK_MAX_HOLD_SECS)
        .collect();
    if !live.is_empty() {
        return (
            Some("in_progress"),
            format!(
                "另有快照正在写（{}）⇒ 背压：不起新一轮（并发写同一棵树会把 G: IO 拖死、\
                 并占住 md_tools.exe 导致无法编译）",
                brief(&live.into_iter().cloned().collect::<Vec<_>>())
            ),
        );
    }
    // 写者已退出或读不出 pid：宽限期内等它自己好（可能是刚崩、也可能是老二进制正在写）
    // 🔴 **2026-12-13 改（老板批「开始吧」；现场 12-12 23:30 被残骸挡 6h）**：
    //    **写者已确认退出**（新格式 marker 带 pid、pid_alive=false）⇒ 它是**残骸**，不是"正在写的这一份"。
    //    残骸不进硬链接基线、不参与恢复（`read_snap` 要 `_snapshot.json`，残骸没有），
    //    留着只会让备份停摆（RPO 无限拉长）⇒ **不再挡新一轮**（下面走"放行 + 大声报出"分支）。
    //    并发保护没有削弱：真正会撞车的是**活写者**（上面 `in_progress` 分支硬挡）；
    //    新一轮用**新 stamp 目录**、基线只认 complete ⇒ 与残骸无交集；`AutoLock` 仍保证同一时刻只有一个 auto。
    // ⚠️ **边界（原口径不变）**：`pid` **不可知**（老格式空 marker / 内容坏）时**无法证明死** ⇒ 仍按 6h 宽限挡。
    let recent: Vec<Inflight> = items
        .iter()
        .filter(|i| i.alive.is_none() && i.age_secs <= abandon_secs)
        .cloned()
        .collect();
    if !recent.is_empty() {
        return (
            Some("incomplete_recent"),
            format!(
                "有未完成快照且写者已不在（{}）⇒ 背压：宽限 {} 分钟内不起新一轮\
                 （确认是残骸可清理后由 `backup prune`/人工处理；判据见 备份体检 B3[残骸]）",
                brief(&recent),
                abandon_secs / 3600
            ),
        );
    }
    // 全是"已退出 + 超过宽限"的残骸 ⇒ 允许起（否则备份永久停摆），但必须大声报出来
    (
        None,
        format!(
            "[backup auto] ⚠ 检测到 {} 份**放弃的未完成快照**（{}）：它们无清单 ⇒ 不会进硬链接基线、\
             也不会被当成快照参与恢复；本次照常起新一轮，但残留目录仍在吃 G: 空间 ⇒ \
             判据 备份体检 B12（未完成份数 >1 即判红）会持续报到清理为止",
            items.len(),
            brief(items)
        ),
    )
}

/// 数据写方收尾时的**异步触发**：spawn 一个后台 `backup auto` 就返回，不阻塞写方、
/// 失败也不影响写方（备份是兜底，不是数据链路的强依赖）。
///
/// 幂等性由**数据层锚点**保证：日更十步各自触发一次也没关系 —— 第一次真打快照，
/// 后面的发现锚点已一致就秒退；并发由 `AutoLock` 兜住。
///
/// 🔴 **2026-10-16 修复：必须与 Python 侧同口径节流**。原实现是裸 `backup auto`
/// （`--min-interval` 缺省 0 ⇒ **不节流**）—— 2026-10-15 的节流修复只打到了
/// `lakedb.notify_backup()` 上，**Rust 侧这条路径整个漏掉了**（实测 2026-10-16 08:26:54
/// 一次 `cwd=apps\strategy_rs` 的裸 `backup auto` 直接起了一份快照）。
/// 口径（老板 2026-10-16 拍板 480 分钟；🔴 **2026-10-20 老板令改 1440 分钟 = 一天一份**）=
/// 与 `ADATA_BACKUP_MIN_INTERVAL` / `lakedb.notify_backup()` / 计划任务三处同源同缺省。
/// 改 1440 的起因：实测一份快照跑 **4.9 小时**（100,796 文件 / 61.5GB），而 120 分钟一触发 ⇒
/// 一晚叠出 **4 份 `_INCOMPLETE` 残骸**（都卡在 G: 机械盘 IO）。一天一份 ⇒ 窗口与间隔不再重叠。
/// 代价：RPO 8h → 24h（老板已知并拍板）。判据 = `质检\备份体检.py` B6（份数）+ B2（锚点滞后）。
pub fn spawn_auto_backup() {
    // 与 lakedb.notify_backup() / pool.rs::notify_backup() 同一开关：跑大批量重建时
    // 可整体禁用自动触发（`ADATA_NO_AUTO_BACKUP=1`），免得每步都去判一次锚点。
    if std::env::var("ADATA_NO_AUTO_BACKUP")
        .map(|v| v == "1" || v == "true")
        .unwrap_or(false)
    {
        return;
    }
    // 🔴 **2026-10-23（DEF-20261020-01）：已有**活着的** auto 在跑就不要再 spawn 一个。**
    // 现场实测（09:31）：同一时刻 **13 个 `md_tools.exe backup auto`** —— 每个都要先把锚点算一遍
    // （递归扫 182,349 个原始层文件），而它们**一个都不会打快照**（全被节流 skip）。
    // 这一层在"进程还没起来"时就掐掉风暴，比让子进程自己抢锁再秒退更省（省掉进程启动 + 调度）。
    // 口径与 `backup auto` 的 locked 分支一致：锚点由持有者记录，跳过不影响 RPO。
    if let Some((pid, _age, true)) = read_lock_state(&Path::new(DEFAULT_DEST).join(".auto.lock"))
        && pid != Some(std::process::id())
    {
        return;
    }
    let Ok(exe) = std::env::current_exe() else {
        return;
    };
    let mi = std::env::var("ADATA_BACKUP_MIN_INTERVAL")
        .ok()
        .map(|v| v.trim().to_string())
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| "1440".to_string());
    // 🔴 DEF-20261214-01 ②：hook 拉起的 `backup auto` 要**脱离 DSH 任务的 Windows Job**
    //    （Job 关闭会整树终止 ⇒ 快照被连带杀死）。`CREATE_BREAKAWAY_FROM_JOB` 只在 Job 允许
    //    breakaway 时成功；不许超脱 ⇒ CreateProcess 失败 ⇒ 回退旧 flags（不能因此不拉备份）。
    let _ = spawn_backup_auto_detached(&exe, &mi);
}

/// 拉起后台 `backup auto`（hook 用）。Windows：先试 `CREATE_BREAKAWAY_FROM_JOB`，失败回退。
fn spawn_backup_auto_detached(exe: &std::path::Path, mi: &str) -> std::io::Result<std::process::Child> {
    let mk = |flags: u32| -> std::io::Result<std::process::Child> {
        let mut c = std::process::Command::new(exe);
        c.args(["backup", "auto", "--min-interval", mi])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            if flags != 0 {
                c.creation_flags(flags);
            }
        }
        #[cfg(not(windows))]
        let _ = flags;
        c.spawn()
    };
    #[cfg(windows)]
    {
        const DETACHED_PROCESS: u32 = 0x0000_0008;
        const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        const CREATE_BREAKAWAY_FROM_JOB: u32 = 0x0100_0000;
        let base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW;
        match mk(base | CREATE_BREAKAWAY_FROM_JOB) {
            Ok(ch) => Ok(ch),
            Err(_) => mk(base),
        }
    }
    #[cfg(not(windows))]
    {
        mk(0)
    }
}

/// `backup hook` —— 把 `backup auto` 注册为 Windows 计划任务（数据层变化的自动兜底）。
/// hook 只做"注册/查询/注销"，判定与执行都在 `backup auto` 里（单一实现，避免两份逻辑）。
pub fn cmd_hook(rest: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    const TASK: &str = "A-data backup auto";
    let action = rest.first().map(|s| s.as_str()).unwrap_or("");
    // 🔴 2026-10-20 老板令：一天一份 ⇒ 任务触发间隔与节流**同时**改 1440 分钟。
    //    `--every` 管"多久醒一次"，`--min-interval` 管"醒了以后要不要真打"；
    //    两个都 1440 才不会出现"每小时醒、每 8 小时真打"的旧形态。
    let mut every: u64 = 1440;
    let mut min_interval: u64 = 1440;
    let mut as_json = false;
    let mut i = 1;
    while i < rest.len() {
        match rest[i].as_str() {
            "--every" => {
                every = take_val(rest, i + 1, "--every")?
                    .parse()
                    .map_err(|_| "bad_args: --every 需为分钟数")?;
                i += 2;
            }
            "--min-interval" => {
                min_interval = take_val(rest, i + 1, "--min-interval")?
                    .parse()
                    .map_err(|_| "bad_args: --min-interval 需为分钟数")?;
                i += 2;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            other => return Err(format!("bad_args: hook 未知参数 {other}").into()),
        }
    }
    let exe = std::env::current_exe()?
        .to_string_lossy()
        .replace('/', "\\");
    match action {
        "install" => {
            let tr = format!("\"{exe}\" backup auto --min-interval {min_interval}");
            let st = std::process::Command::new("schtasks")
                .args([
                    "/Create",
                    "/TN",
                    TASK,
                    "/TR",
                    &tr,
                    "/SC",
                    "MINUTE",
                    "/MO",
                    &every.to_string(),
                    "/F",
                ])
                .output()?;
            let ok = st.status.success();
            let text = String::from_utf8_lossy(&st.stdout).trim().to_string();
            let err = String::from_utf8_lossy(&st.stderr).trim().to_string();
            if as_json {
                out_stdout(&format!(
                    "{}",
                    json!({"schema": 1, "ok": ok, "command": "hook",
                           "data": {"action": "install", "task": TASK, "every_min": every,
                                    "min_interval": min_interval, "cmd": tr,
                                    "stdout": text, "stderr": err}})
                ));
            } else if ok {
                out(&format!(
                    "[hook] 已注册计划任务「{TASK}」：每 {every} 分钟跑一次 backup auto（最小间隔 {min_interval} 分钟）"
                ));
                out(&format!("[hook] 命令: {tr}"));
            } else {
                return Err(format!("rejected: schtasks 注册失败: {err}").into());
            }
            if !ok {
                return Err("rejected: schtasks 注册失败".into());
            }
        }
        "uninstall" | "remove" => {
            let st = std::process::Command::new("schtasks")
                .args(["/Delete", "/TN", TASK, "/F"])
                .output()?;
            let ok = st.status.success();
            let text = if ok {
                String::from_utf8_lossy(&st.stdout).trim().to_string()
            } else {
                String::from_utf8_lossy(&st.stderr).trim().to_string()
            };
            if as_json {
                out_stdout(&format!(
                    "{}",
                    json!({"schema": 1, "ok": ok, "command": "hook",
                           "data": {"action": "uninstall", "task": TASK, "detail": text}})
                ));
            } else {
                out(&format!(
                    "[hook] 注销「{TASK}」: {}",
                    if ok { "完成" } else { &text }
                ));
            }
        }
        "status" => {
            let st = std::process::Command::new("schtasks")
                .args(["/Query", "/TN", TASK, "/FO", "LIST", "/V"])
                .output()?;
            let ok = st.status.success();
            let text = if ok {
                String::from_utf8_lossy(&st.stdout).to_string()
            } else {
                String::from_utf8_lossy(&st.stderr).trim().to_string()
            };
            let installed = ok;
            if as_json {
                out_stdout(&format!(
                    "{}",
                    json!({"schema": 1, "ok": true, "command": "hook",
                           "data": {"action": "status", "task": TASK,
                                    "installed": installed, "detail": text.trim()}})
                ));
            } else if ok {
                out(&format!("[hook] 「{TASK}」已注册："));
                for line in text.lines() {
                    let l = line.trim();
                    if l.starts_with("任务名")
                        || l.starts_with("TaskName")
                        || l.starts_with("下次运行")
                        || l.starts_with("Next Run")
                        || l.starts_with("状态")
                        || l.starts_with("Status")
                        || l.starts_with("要运行的任务")
                        || l.starts_with("Task To Run")
                    {
                        out(&format!("  {l}"));
                    }
                }
            } else {
                out(&format!(
                    "[hook] 「{TASK}」未注册（{text}）—— 用 `backup hook install` 注册"
                ));
            }
        }
        "" | "--help" | "-h" => {
            out("backup hook install [--every MIN=60] [--min-interval MIN=30] [--json]");
            out("backup hook status|uninstall [--json]");
            out("  把 `backup auto`（数据层锚点变化才打快照）注册为 Windows 计划任务");
        }
        other => return Err(format!("bad_args: hook 未知动作 {other}").into()),
    }
    Ok(())
}

fn collect_lake_files(dir: &Path, out: &mut Vec<(String, u64)>) {
    if let Ok(rd) = fs::read_dir(dir) {
        for e in rd.flatten() {
            let p = e.path();
            if let Ok(md) = e.metadata() {
                if md.is_dir() {
                    collect_lake_files(&p, out);
                } else if p.extension().map(|x| x == "parquet").unwrap_or(false) {
                    out.push((
                        p.file_name()
                            .unwrap_or_default()
                            .to_string_lossy()
                            .to_string(),
                        md.len(),
                    ));
                }
            }
        }
    }
}

/// 核验快照内 DuckLake catalog 的引用完整性：
/// 用 sqlite 扩展只读挂 catalog → 取 ducklake_data_file/ducklake_delete_file 的文件名，
/// 与快照副本 `<lake>/data/**` 下的实际文件按**文件名 + 大小**核对。
/// （catalog 记录的是源侧路径，无法把快照副本挂起来做逐表行数核验；本核验能抓住
///  "恢复时缺文件/文件被截断"这类致命损坏。）
fn verify_lake_catalog(
    cat: &Path,
) -> Result<(usize, Vec<String>, u64), Box<dyn std::error::Error>> {
    let conn = duckdb::Connection::open_in_memory()?;
    conn.execute("SET autoinstall_known_extensions = false", [])?;
    conn.execute("SET autoload_known_extensions = false", [])?;
    conn.execute("LOAD sqlite", [])?;
    let cat_s = cat.to_string_lossy().replace('\\', "/").replace('\'', "''");
    conn.execute(
        &format!("ATTACH '{cat_s}' AS c (TYPE SQLITE, READ_ONLY)"),
        [],
    )?;
    let mut refs: Vec<(String, u64)> = Vec::new();
    for q in [
        "SELECT path, file_size_bytes FROM c.ducklake_data_file",
        "SELECT path, NULL FROM c.ducklake_delete_file",
    ] {
        let mut stmt = conn.prepare(q)?;
        let it = stmt.query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, Option<i64>>(1)?.unwrap_or(0).max(0) as u64,
            ))
        })?;
        for x in it {
            refs.push(x?);
        }
    }
    // 快照副本里的实际文件（(文件名, 大小)）
    let mut avail: Vec<(String, u64)> = Vec::new();
    if let Some(root) = cat.parent() {
        collect_lake_files(&root.join("data"), &mut avail);
    }
    let mut missing: Vec<String> = Vec::new();
    let mut bytes = 0u64;
    for (p, sz) in &refs {
        let norm = p.replace('\\', "/");
        let base = norm.rsplit('/').next().unwrap_or(norm.as_str()).to_string();
        match avail.iter().find(|(n, _)| *n == base) {
            Some((_, got)) => {
                bytes += *got;
                if *sz > 0 && *got != *sz {
                    missing.push(format!("{base} 大小不符({got} vs {sz})"));
                }
            }
            None => missing.push(format!("{base} 缺失")),
        }
    }
    Ok((refs.len(), missing, bytes))
}

/// 判断一个文件名是不是 SQLite 的易失侧车（`-shm` / `-wal` / `-journal`）。
/// 与 `volatile_sidecars` 配对：那里按路径找，这里按名字判（verify 遍历树时用）。
fn is_volatile_sidecar_name(name: &str) -> bool {
    name.ends_with("-shm") || name.ends_with("-wal") || name.ends_with("-journal")
}

/// 把 `root` 下的所有文件按**文件名 → 路径**建索引（只用于"补齐快照缺的 lake 引用文件"）。
/// 为什么按文件名：DuckLake catalog 的 `path` 列只存文件名（见 `verify_lake_catalog`）。
fn index_lake_files(root: &Path, out: &mut std::collections::HashMap<String, PathBuf>) {
    let Ok(rd) = fs::read_dir(root) else {
        return;
    };
    for e in rd.flatten() {
        let p = e.path();
        if e.file_type().map(|t| t.is_dir()).unwrap_or(false) {
            index_lake_files(&p, out);
        } else if let Some(n) = p.file_name() {
            out.entry(n.to_string_lossy().to_string()).or_insert(p);
        }
    }
}

/// 是不是 DuckLake 的 SQLite catalog（含其易失侧车）—— 快照拷贝时**排在最前**（见 `cmd_snapshot`）。
fn is_catalog_sidecar_rel(rel: &str) -> bool {
    rel.rsplit(['/', '\\'])
        .next()
        .is_some_and(|n| n.starts_with("catalog.db"))
}

/// SQLite 的**易失侧车**（shared-memory / write-ahead log / rollback journal）：
/// 打开一个 WAL 模式的库时，SQLite **会在库旁边建出 `-shm`**（哪怕只读打开）。
///
/// 🔴 **这是 `verify` 的自指副作用**（2026-10-16 实测定性；2026-09-30 已登记为"可选修法"）：
/// 对一份快照跑一次 `verify`，就在 **6 个 catalog 旁各多出一个 `catalog.db-shm`**（09:09:30）——
/// 于是「树 vs 清单」的文件数/字节数**必然对不上**，快照被自判"不自洽"，
/// 而它其实只是**被核验者改过了**。⇒ 口径：核完把**本次新出现的**侧车删掉（见
/// `remove_new_volatile_sidecars`），即 **`verify` 不改变被核对象的状态**。
///
/// ⚠️ **不许把它们排除出备份**：`-wal` 里可能有已提交但未 checkpoint 的事务（那是数据），
/// 所以快照照旧实拷侧车，只保证"核验不改状态"。
fn volatile_sidecars(db: &Path) -> Vec<PathBuf> {
    let mut v = Vec::new();
    let Some(name) = db.file_name().map(|s| s.to_string_lossy().to_string()) else {
        return v;
    };
    let Some(dir) = db.parent() else {
        return v;
    };
    for suf in ["-shm", "-wal", "-journal"] {
        let p = dir.join(format!("{name}{suf}"));
        if p.exists() {
            v.push(p);
        }
    }
    v
}

/// 删掉 `volatile_sidecars(db)` 里**不在 `pre` 中**的那些（= 本次核验自己建出来的），返回清掉的个数。
/// `pre` 里已有的**一个都不动**：它们是被快照收录的内容（清单按它们计过数）。
fn remove_new_volatile_sidecars(db: &Path, pre: &[PathBuf]) -> u64 {
    let mut n = 0u64;
    for p in volatile_sidecars(db) {
        if pre.contains(&p) {
            continue;
        }
        if fs::remove_file(&p).is_ok() {
            n += 1;
        }
    }
    n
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
    conn.execute("SET temp_directory='E:/A-data/_tmp'", [])?;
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

    /// 临时目录夹具（与 `materialize_tests::tmpdir` 同款；本模块自备一份，别跨模块引用）。
    fn tmpdir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("md_backup_test_{tag}_{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    /// 2026-10-15（老板批 a+b）：原始层大域单列 `raw` 档 + `logs` 任何档都不进。
    ///
    /// 判据能红（**已实测**）：首版把过滤写成 `in_raw_tier(rel) != (tier=="raw")`，
    /// 而 `in_raw_tier` 不认祖先 ⇒ **raw 档在根就剪光整棵树**（真实跑出 0 文件/0 B）。
    /// 下面的 `("data", "raw", false)` 这一条正是那个 bug 的回归锚点。
    ///
    /// 🔴 **2026-10-17 三层架构**：路径口径从 `parquet_v2/raw/*` 改到 `data/raw/*`
    /// （原始层迁 D 盘、快照内前缀变成 `data/raw`）。断言**同步改**，并**保留旧口径的负例**
    /// ——"旧路径现在被判成无关"本身就是"口径真的换了"的证据（口径改了而断言不改 =
    /// 判据与实际脱钩，那正是本条测试存在的意义）。
    #[test]
    fn raw_tier_and_logs_exclusion() {
        // 原始层**大域**（ashare_minute 52,155 + crypto 16,626 文件）⇒ 在 RAW_TIER 内
        assert_eq!(raw_tier_rel("data/raw/ashare_minute"), 2);
        assert_eq!(
            raw_tier_rel("data/raw/ashare_minute/2026-10/2026-10-15.parquet"),
            2
        );
        assert_eq!(
            raw_tier_rel("data/raw/crypto/2026-10-15/BTCUSDT.klines.gz"),
            2
        );
        // 原始层**小域**（ann/rep/eastmoney/gpcw/pool/fut/news，合计 ~1,300 文件）⇒ 无关
        assert_eq!(raw_tier_rel("data/raw/ann/2026-10-15/x.gz"), 0);
        assert_eq!(raw_tier_rel("data/raw/fut"), 0);
        assert_eq!(raw_tier_rel("data/raw/eastmoney"), 0);
        // **祖先**必须被认出来（否则走不到目标）
        assert_eq!(raw_tier_rel("data"), 1);
        assert_eq!(raw_tier_rel("data/raw"), 1);
        assert_eq!(raw_tier_rel("ducklake"), 0);
        // 🔴 事实层（`data/fact`）**不是** raw 档对象：它与 RAW_TIER 完全无关 ⇒ 主档照进
        assert_eq!(raw_tier_rel("data/fact"), 0);
        assert_eq!(raw_tier_rel("data/fact/1min/2026-10/2026-10-15.parquet"), 0);
        // 旧口径的负例（2026-10-17 迁移前）：现在必须是"无关"，否则说明口径没真换
        assert_eq!(raw_tier_rel("parquet_v2/raw/ashare_minute"), 0);
        assert_eq!(
            raw_tier_rel("parquet_v2/raw/crypto/2026-10-15/BTCUSDT.klines.gz"),
            0
        );

        // walk 的唯一判定入口 `tier_skip(rel, tier)` ⇒ true = 跳过
        for (rel, tier, skip) in [
            // raw 档：祖先放行（关键！）、目标放行、无关跳过
            ("data", "raw", false),
            ("data/raw", "raw", false),
            ("data/raw/crypto", "raw", false),
            ("data/raw/ann", "raw", true),
            ("data/fact", "raw", true), // raw 档只要原始层大域
            ("ducklake", "raw", true),
            // ⚠️ raw 档是「**只进** RAW_TIER 及其祖先」⇒ logs 在 raw 档里**本来就被跳过**
            //（与 EXCLUDE 无关；2026-10-17 logs 重新进档只影响 light/full）
            ("logs", "raw", true),
            ("logs", "light", false),
            ("logs", "full", false),
            // 主档：跳"在 RAW_TIER 内"的，但祖先照进（否则到不了兄弟目录 raw/ann）
            ("data", "light", false),
            ("data/raw", "light", false),
            ("data/raw/crypto", "light", true),
            ("data/raw/ashare_minute", "full", true),
            ("data/raw/ann", "light", false),
            // 🔴 事实层在主档**必须进**（它是备份的核心对象之一；跳了就是"备份成功但没备数据"）
            ("data/fact", "light", false),
            ("data/fact/1min", "light", false),
            ("data/fact/adj_factor", "full", false),
            ("ducklake", "light", false),
        ] {
            assert_eq!(
                tier_skip(rel, tier),
                skip,
                "档位过滤不符：rel={rel} tier={tier}"
            );
        }

        // 🔴 2026-10-17：logs **重新进档**（分段不可变之后）—— 断言反过来：不再被排除
        assert!(!is_excluded("logs"));
        assert!(!is_excluded(
            "logs/2026-10-15/20261015-230004-1-日更机械.jsonl"
        ));
        // 但**只有已封口段**可硬链接；在写段跳过；旧布局/指纹/台账状态一律实拷（就地改写）
        assert!(is_sealed_segment("logs/2026-10-17/seg-misc-0001.jsonl"));
        assert!(is_sealed_segment(
            "logs/2026-10-17/seg-chain-日更机械-0012.jsonl"
        ));
        assert!(!is_sealed_segment(
            "logs/2026-10-17/seg-misc-0001.jsonl.tmp"
        ));
        assert!(!is_sealed_segment(
            "logs/2026-10-17/20261017-101010-1-x.jsonl"
        ));
        assert!(!is_sealed_segment("logs/_seal/2026-10-17.json"));
        assert!(!is_sealed_segment("ducklake/seg-misc-0001.jsonl"));
        assert!(!always_copy("logs/2026-10-17/seg-misc-0001.jsonl", 12345));
        assert!(always_copy("logs/2026-10-17/seg-misc-0001.jsonl.tmp", 10));
        assert!(always_copy("logs/2026-10-17/20261017-101010-1-x.jsonl", 10));
        assert!(always_copy("logs/_seal/2026-10-17.json", 900));
        assert!(always_copy("logs/.ops_state.json", 900));
        assert!(skip_in_backup("logs/2026-10-17/seg-misc-0001.jsonl.tmp"));
        assert!(!skip_in_backup("logs/2026-10-17/seg-misc-0001.jsonl"));
        assert!(!skip_in_backup("logs/.ops_seen.json"));
        // 迁移前的旧布局**不进快照**（4.5 万个小文件 = 2026-10-15 备份停摆的成因；原口径本就不进档）
        assert!(skip_in_backup("logs/2026-10-16/20261016-101010-1-x.jsonl"));
        assert!(skip_in_backup(
            "logs/2026-10-16/20261016-101010-1-x.jsonl.1"
        ));
        assert!(!skip_in_backup("logs/README.md"));
        assert!(!skip_in_backup("logs/_seal/2026-10-17.json"));
        // 反向：别把 `logs_old` 这类前缀误伤（EXCLUDE_PREFIXES 是"等于或带 /"）
        assert!(!is_excluded("logs_old"));
    }

    /// 瞬态 IO 错误必须被识别 —— 它是 2026-10-16「快照停摆」的直接根因
    /// （`copy_file` 的 `File::open(src)?` 冒泡 ⇒ 一个 `.tmp` 消失就崩整个快照）。
    ///
    /// 判据能红：把 `is_transient` 改成恒 `true` ⇒ 后两条断言红（真错误被静默跳过）；
    /// 改成恒 `false` ⇒ 前两条红（瞬态仍会崩快照）。
    #[test]
    fn transient_io_errors_are_recognized() {
        use std::io::{Error, ErrorKind};
        let e = Error::from(ErrorKind::NotFound);
        assert!(is_transient(&e as &dyn std::error::Error));
        let e = Error::from(ErrorKind::PermissionDenied);
        assert!(is_transient(&e as &dyn std::error::Error));
        // 真错误仍要冒泡（磁盘满/IO 错/写入失败 ⇒ 必须暴露，不许静默跳过）
        for k in [
            ErrorKind::WriteZero,
            ErrorKind::Other,
            ErrorKind::UnexpectedEof,
        ] {
            let e = Error::from(k);
            assert!(
                !is_transient(&e as &dyn std::error::Error),
                "{k:?} 不该被判为瞬态"
            );
        }
        // 非 IO 错误（如业务错）一律真错误
        let e: Box<dyn std::error::Error> = "业务错".into();
        assert!(!is_transient(e.as_ref()));
    }

    /// raw 档只保最新 2 份（桶逻辑是给每天跑的档设计的；每周跑会按周积累）。
    ///
    /// ⚠️ age 必须 ≥ 2：`retention_deletes` 的 **24h 保护期**（`age <= 1`）在 raw 判定
    /// **之前** `continue` ⇒ 今天/昨天的快照根本不进 raw 计数（首版测试用 ago=0 因此假失败，
    /// 实删 1 而非 2 —— 那是保护期在起作用，不是 raw 逻辑错）。
    #[test]
    fn raw_tier_keeps_two() {
        let (y, m, d, ..) = now_parts();
        let today = days_from_civil(y, m as i32, d as i32);
        let mk = |ago: i64, hhmmss: &str, tier: &str| {
            snap(&format!("{}_{hhmmss}", ymd(today - ago)), tier, None, true)
        };
        let snaps = vec![
            mk(2, "130000", "light"), // 主档最新（age>1 ⇒ 不受保护期，走"最新一份完整"必留）
            mk(2, "120000", "raw"),   // raw 第 1 新 → 留
            mk(9, "120000", "raw"),   // raw 第 2 新 → 留
            mk(16, "120000", "raw"),  // raw 第 3 新 → 删
            mk(23, "120000", "raw"),  // raw 第 4 新 → 删
        ];
        let dels = retention_deletes(&snaps, 1, false);
        let raw_dels = snaps
            .iter()
            .filter(|s| s.tier == "raw" && dels.contains(&s.stamp))
            .count();
        assert_eq!(
            raw_dels, 2,
            "raw 档应只删后 2 份（保最新 2 份），实删 {raw_dels}"
        );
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

    /// Q5(c)（2026-10-15）：`prune` **缺省必须只列不删**，`--yes` 才真删。
    /// ⚠️ 与 `defaults_are_light_and_single_full` 不冲突：那条锁的是 **snapshot**（必须真写），
    /// 本条的 fail-safe 只在 `cmd_prune` 里生效（`prune_dry`）。
    /// 自证能红：把 `prune_dry` 改成 `a.dry_run`（丢掉 `!a.yes`）⇒ 第 2 条断言红。
    #[test]
    fn prune_defaults_to_dry_run_until_yes() {
        assert!(
            prune_dry(&parse_argv(&[], "light").unwrap()),
            "缺省必须 dry-run（只列待删清单）"
        );
        assert!(
            !prune_dry(&parse_argv(&["--yes".to_string()], "light").unwrap()),
            "--yes 才真删"
        );
        assert!(
            prune_dry(&parse_argv(&["--yes".into(), "--dry-run".into()], "light").unwrap()),
            "--yes --dry-run 并存时以 dry-run 为准（保守）"
        );
        // 自检入口必须能被解析（否则 `backup prune --self-test` 直接 bad_args）
        assert!(
            parse_argv(&["--self-test".to_string()], "light")
                .unwrap()
                .self_test
        );
    }

    /// Q5(c) 自检本体（4 例：1 正 3 负）必须在 `cargo test` 里也跑 —— 免人工记得跑 CLI。
    #[test]
    fn prune_self_test_passes_all_four_cases() {
        prune_self_test().expect("Q5(c) 自检必须全绿");
    }

    /// 🔴 **BACKUP-HANG-20261014 的回归**：`walk` 判定"能否硬链接"必须
    /// **按目录一次性枚举镜像**得出 size+mtime（而不是对每个源文件做一次冷路径查找），
    /// 且判定语义与旧实现**逐字等价**：
    /// 「镜像里存在同名文件 且 size 与 mtime 都相等 ⇒ 可链接；否则实拷」。
    ///
    /// 自证能红：把 `link_from` 直接改回 `None`（或让 `prev_index` 恒为 None）⇒ 第 1 条断言失败；
    /// 把索引的比较去掉 size 或 mtime 任一项 ⇒ 第 2 条失败。
    #[test]
    fn walk_links_via_dir_index_with_same_semantics() {
        let base = std::env::temp_dir().join(format!("md_backup_walkidx_{}", std::process::id()));
        let src = base.join("src");
        let prev = base.join("prev");
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(src.join("sub")).unwrap();
        fs::create_dir_all(prev.join("sub")).unwrap();
        fs::write(src.join("sub/a.txt"), b"hello").unwrap(); // 同名同 size ⇒ 可链接
        fs::write(prev.join("sub/a.txt"), b"hello").unwrap();
        fs::write(src.join("sub/b.txt"), b"hello world").unwrap(); // size 不同 ⇒ 实拷
        fs::write(prev.join("sub/b.txt"), b"hi").unwrap();
        fs::write(src.join("sub/c.txt"), b"cc").unwrap(); // 镜像没有 ⇒ 实拷
        // 把镜像侧的 mtime **显式对齐**到源侧：新建文件的 mtime 可能差几微秒，会导致判定不稳
        for n in ["a.txt", "b.txt"] {
            let mt = fs::metadata(src.join("sub").join(n))
                .unwrap()
                .modified()
                .unwrap();
            fs::File::options()
                .write(true)
                .open(prev.join("sub").join(n))
                .unwrap()
                .set_modified(mt)
                .unwrap();
        }
        let mut plan = Plan {
            items: Vec::new(),
            dirs: 0,
            skipped_big: Vec::new(),
            skipped_inflight: Vec::new(),
            skipped_inflight_n: 0,
            unreadable: Vec::new(),
            symlinks: Vec::new(),
        };
        walk(&src, "", "light", Some(&prev), &mut plan);
        let get = |n: &str| {
            plan.items
                .iter()
                .find(|i| i.rel.ends_with(n))
                .unwrap_or_else(|| panic!("plan 里没有 {n}：{:?}", plan.items.len()))
        };
        assert!(
            get("sub/a.txt").link_from.is_some(),
            "同名 + 同 size + 同 mtime ⇒ **必须**可硬链接（否则每次快照全量实拷）"
        );
        assert!(
            get("sub/b.txt").link_from.is_none(),
            "size 不同 ⇒ 必须实拷（不许链接到内容不同的文件）"
        );
        assert!(
            get("sub/c.txt").link_from.is_none(),
            "镜像里没有同名文件 ⇒ 必须实拷"
        );
        // 反向对照：没有 prev（首份快照）⇒ 一项都不许链接
        let mut plan2 = Plan {
            items: Vec::new(),
            dirs: 0,
            skipped_big: Vec::new(),
            skipped_inflight: Vec::new(),
            skipped_inflight_n: 0,
            unreadable: Vec::new(),
            symlinks: Vec::new(),
        };
        walk(&src, "", "light", None, &mut plan2);
        assert!(
            plan2.items.iter().all(|i| i.link_from.is_none()),
            "无上一份镜像 ⇒ 全部实拷"
        );
        let _ = fs::remove_dir_all(&base);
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
        // logs/**（2026-10-12 日志系统）：运行期持续 append → 实拷（不与旧快照共享 inode）
        assert!(always_copy(
            "logs/2026-10-12/20261012-163615-1234-公告日更.jsonl",
            4096
        ));
        // dsh_sessions/**（2026-10-12 回看模块）：就地重写型（对话/轨迹/索引/状态）→ 实拷
        assert!(always_copy(
            "dsh_sessions/对话/b3754252-e767-4338-90d7-a3ca40f0ee0b.md",
            526_000
        ));
        assert!(always_copy("dsh_sessions/索引.json", 300_000));
        assert!(always_copy("dsh_sessions/状态.json", 120_000));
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

    /// 🔴 2026-10-18：节流判定必须是「**任意最新**快照」（含在写的）——
    /// 这是那次**雪崩**的判据：实测 11:07:53→11:28:46 连出 16 份、间隔 ~90s，
    /// 因为"在写的快照没有 `_COMPLETE`、被 filter 掉 ⇒ 计算间隔时看到的是更早的完整快照
    /// ⇒ now-then 早已 > 480 分钟 ⇒ 永不节流"。
    /// 改坏任一侧（把 latest_any 换回 latest_complete，或把 `<` 写成 `>`）即红。
    #[test]
    fn auto_throttle_uses_newest_any_snapshot() {
        let now = 1_000_000u64;
        // ① 90 秒前刚打过（哪怕那份还在写）⇒ 必须节流
        assert!(is_throttled(now, Some(now - 90), 480));
        // ② 481 分钟前 ⇒ 不节流（该打新的了）
        assert!(!is_throttled(now, Some(now - 481 * 60), 480));
        // ③ 恰好 480 分钟 ⇒ 不节流（边界是 `<`，不是 `<=`）
        assert!(!is_throttled(now, Some(now - 480 * 60), 480));
        // ④ 一份快照都没有 ⇒ 首次，不节流
        assert!(!is_throttled(now, None, 480));
        // ⑤ min_interval=0 ⇒ 关闭节流（`ADATA_BACKUP_MIN_INTERVAL=0` 的语义）
        assert!(!is_throttled(now, Some(now), 0));
        // ⑥ 时钟回拨/未来时间：`saturating_sub` 不得 panic
        assert!(is_throttled(now, Some(now + 999), 480));
    }

    /// 🔴 **DEF-20261020-01（2026-10-23）**：`.auto.lock` 的"陈旧"**不许再只看时间**。
    ///
    /// 事故机理（实测数字）：锁陈旧阈值 **1800 s**，而 `backup list` 实测单份快照
    /// **2414 s / 3793 s / 17,580 s**（40 分钟 / 63 分钟 / 4.9 小时）⇒ 只要一轮跑过 30 分钟，
    /// **活着的持有者**就会被判"陈旧"、锁被下一个 auto 抢走 ⇒ 2026-10-20 那次
    /// 4 个并发 `backup auto`（14:52 / 15:26 / 15:59 / 17:10）+ 4 份 `_COMPLETE=False` 残骸。
    ///
    /// 自证能红：把 `Some(_) if alive => age > LOCK_MAX_HOLD_SECS` 改回"只看 `age > 1800`"
    /// ⇒ ①②④ 三条红（活着的持有者被抢锁）。
    #[test]
    fn lock_is_stale_never_steals_a_live_holder() {
        let p = Some(20264u32);
        // ① 活着的持有者跑了 5 小时（实测最长一份 4.9h）⇒ **绝不抢锁**（旧逻辑在此抢锁 = 事故）
        assert!(!lock_is_stale(p, 5 * 3600, true));
        // ② 活着的持有者刚起 30 分钟（正常一份快照的中位时长）⇒ 不抢
        assert!(!lock_is_stale(p, 1800, true));
        // ③ 活着但已持有 25 小时 ⇒ 判"pid 可能被复用"，允许回收（24h 远超任何真实快照）
        assert!(lock_is_stale(p, 25 * 3600, true));
        // ④ 持有者已退出 ⇒ 宽限期内不回收（防"刚 create、还没写 pid"时互相踩）
        assert!(!lock_is_stale(p, 60, false));
        // ⑤ 持有者已退出且过了宽限 ⇒ 必须回收（这是自愈主路径：上一轮崩了/被看门狗掐了）
        assert!(lock_is_stale(p, LOCK_ORPHAN_GRACE_SECS + 60, false));
        // ⑥ 上一轮跑满 4.9h 后被看门狗掐掉 ⇒ 锁必须能立刻回收，**不许**等满 24 小时
        assert!(lock_is_stale(p, 8 * 3600, false));
        // ⑦ 读不出 pid（老格式/被截断）⇒ 退回历史 30 分钟口径
        assert!(!lock_is_stale(None, 29 * 60, false));
        assert!(lock_is_stale(None, 31 * 60, false));
    }

    /// 锁内容格式：**首行裸 pid**（老二进制只 `trim()` 比对）+ `pid=`/`started=` 行（给人/排障）。
    /// 两种格式都必须解析得出来 —— 老锁文件不能被当成"读不出 pid"而按 30 分钟口径误回收。
    #[test]
    fn marker_pid_parses_legacy_and_new_format() {
        assert_eq!(marker_pid("12345"), Some(12345), "老格式：裸 pid");
        assert_eq!(marker_pid("12345\n"), Some(12345));
        assert_eq!(
            marker_pid(&owner_marker_body(4321)),
            Some(4321),
            "新格式首行仍是裸 pid"
        );
        assert_eq!(
            marker_pid("pid=777\nstarted=1792088084\n"),
            Some(777),
            "没有首行裸 pid 时靠 pid= 行"
        );
        assert_eq!(marker_pid(""), None);
        assert_eq!(marker_pid("garbage"), None);
        // ⚠️ 只有 `started=` 行时**不许**把时间当 pid（会误判成"某个活着的进程持有锁"）
        assert_eq!(marker_pid("started=1792088084\n"), None);
    }

    /// 抢锁的进程间行为：第二个人拿不到 ⇒ `Busy` 且**带上持有者 pid**（可判读的跳过原因）；
    /// 持有者退出后 ⇒ 必须能自愈拿回。
    /// 自证能红：把 `create_new(true)` 改成 `create(true)`（覆盖写）⇒ 第二次也"抢到"、断言红。
    #[test]
    fn auto_lock_is_exclusive_and_reports_holder() {
        let base = tmpdir("autolock");
        let lock = base.join(".auto.lock");
        let first = match AutoLock::acquire(&lock) {
            LockTry::Acquired(g) => g,
            LockTry::Busy { .. } => panic!("首次抢锁必须成功"),
        };
        // 锁文件里记的是自己的 pid（老二进制也读得懂：首行裸 pid）
        let body = fs::read_to_string(&lock).unwrap();
        assert_eq!(marker_pid(&body), Some(std::process::id()));
        match AutoLock::acquire(&lock) {
            LockTry::Acquired(_) => panic!("第二个持锁者必须拿不到（否则就是并发快照）"),
            LockTry::Busy {
                holder,
                alive,
                age_secs,
            } => {
                assert_eq!(holder, Some(std::process::id()));
                assert!(alive, "持有者（本进程）必须被判活");
                assert!(age_secs < 60, "刚建的锁，年龄应≈0，实得 {age_secs}");
            }
        }
        drop(first);
        assert!(!lock.exists(), "Drop 必须释放锁文件");
        assert!(
            matches!(AutoLock::acquire(&lock), LockTry::Acquired(_)),
            "释放后必须能重新抢到"
        );
        let _ = fs::remove_dir_all(&base);
    }

    /// 崩溃留下的**陈旧锁**（写者已死 + 早已过宽限）必须能被回收，否则备份永久停摆。
    /// ⚠️ 用"肯定不存在的 pid"造死锁（`OpenProcess` 失败但**不是** ACCESS_DENIED ⇒ 判死）；
    /// 自证能红：把 `lock_is_stale` 改成恒 false（永不回收）⇒ 这条红。
    #[test]
    fn auto_lock_reaps_stale_lock_from_dead_writer() {
        let base = tmpdir("autolock_stale");
        let lock = base.join(".auto.lock");
        let dead_pid = 0xFFFF_FFFEu32; // 不存在的 pid（OpenProcess 非法参数）
        assert!(!pid_alive(dead_pid), "夹具前提：这个 pid 必须被判死");
        assert!(!pid_alive(0), "pid 0 非法 ⇒ 判死");
        assert!(pid_alive(std::process::id()), "自己的 pid 必须判活");
        fs::write(&lock, owner_marker_body(dead_pid)).unwrap();
        {
            let f = fs::File::options().write(true).open(&lock).unwrap();
            f.set_modified(SystemTime::now() - std::time::Duration::from_secs(3600))
                .unwrap();
        }
        match AutoLock::acquire(&lock) {
            // ⚠️ 必须绑到变量上（`Acquired(_)` 会立刻 drop ⇒ 顺手把锁文件删掉，断言就看不见内容了）
            LockTry::Acquired(g) => {
                assert_eq!(
                    marker_pid(&fs::read_to_string(&lock).unwrap()),
                    Some(std::process::id()),
                    "回收后锁属于本进程"
                );
                drop(g);
            }
            LockTry::Busy { holder, .. } => panic!("死锁必须被回收，实得 Busy(holder={holder:?})"),
        }
        assert!(!lock.exists(), "guard drop 后锁文件必须消失");
        let _ = fs::remove_dir_all(&base);
    }

    /// 🔴 DEF-20261214-01 ③：陈旧锁接管要**大声报出** —— `stale_lock_warn` 必须带 pid / 分钟数 /
    /// 「已退出」字样；活的持有者（宽限期内）不许报成"陈旧接管"（`lock_is_stale` 为假 ⇒ 不会触发）。
    #[test]
    fn stale_lock_takeover_is_announced() {
        let w = stale_lock_warn(Some(4321), 3600, false);
        assert!(w.contains("接管陈旧 .auto.lock"), "缺接管提示：{w}");
        assert!(w.contains("pid=4321"), "缺 pid：{w}");
        assert!(w.contains("60 分钟"), "缺已存在分钟数：{w}");
        assert!(w.contains("已退出"), "缺『持有者进程已退出』：{w}");
        let w2 = stale_lock_warn(None, 3600, false);
        assert!(w2.contains("pid 不可知"), "老格式锁要说 pid 不可知：{w2}");
        // 负例：宽限期内的死 pid / 活着的持有者**都不算陈旧**（不会打印这条 WARN）
        let dead = 0xFFFF_FFFEu32;
        assert!(!lock_is_stale(Some(dead), 60, false));
        assert!(!lock_is_stale(Some(std::process::id()), 3600, true));
        assert!(lock_is_stale(Some(dead), LOCK_ORPHAN_GRACE_SECS + 60, false));
    }

    /// 🔴 **背压判据**（DEF-20261020-01 的核心）：**有写者还活着就绝不起新一轮**。
    /// 这条覆盖 `backup snapshot`（手工/「A-data backup raw」计划任务）这条不持 auto 锁的路径 ——
    /// 2026-10-20 那 4 份里有就是被这种"没锁的写者"叠上去的。
    /// 自证能红：把 `alive == Some(true)` 那一支删掉（只按时长判）⇒ ① 红（活写者被当成可并行的残留）。
    #[test]
    fn backpressure_blocks_live_writer_and_bounds_stall() {
        let mk = |stamp: &str, age_secs: u64, pid: Option<u32>, alive: Option<bool>| Inflight {
            stamp: stamp.to_string(),
            age_secs,
            pid,
            alive,
        };
        // ① 无未完成档 ⇒ 放行，且无告警
        assert_eq!(verdict_inflight(&[], INFLIGHT_ABANDON_SECS).0, None);
        // ② 写者活着（10 分钟前开的那份正在写）⇒ **拦**，且说明里要带 stamp 与 pid（可判读）
        let (r, msg) = verdict_inflight(
            &[mk("20261020_145357", 600, Some(35684), Some(true))],
            INFLIGHT_ABANDON_SECS,
        );
        assert_eq!(r, Some("in_progress"), "活写者必须挡住新一轮");
        assert!(
            msg.contains("20261020_145357") && msg.contains("35684"),
            "{msg}"
        );
        // ③ 🔴 2026-12-13 改口径：**写者已确认退出**（pid 读出来 + 判死）⇒ 是残骸 ⇒ **放行**（不再按 6h 挡）
        //    现场依据：12-12 23:30 的 auto 被 18:33 残骸按 incomplete_recent 挡住 ⇒ light 档缺两晚。
        let (r, msg) = verdict_inflight(
            &[mk("20261020_160158", 600, Some(28392), Some(false))],
            INFLIGHT_ABANDON_SECS,
        );
        assert_eq!(r, None, "写者已死的残骸不许再挡住新一轮：{msg}");
        assert!(
            msg.contains("放弃的未完成快照") && msg.contains(" 已退出"),
            "放行时必须大声报出残骸（含 pid 与'已退出'）：{msg}"
        );
        // ③b 负例（防这次改动把活写者放过去）：同一份年龄但**活着** ⇒ 必须拦
        let (r, _) = verdict_inflight(
            &[mk("20261020_160158", 600, Some(28392), Some(true))],
            INFLIGHT_ABANDON_SECS,
        );
        assert_eq!(r, Some("in_progress"), "活写者永远硬挡（并发事故本体）");
        // ④ 读不出 pid（老格式空 `_INCOMPLETE`）⇒ 保守起见同样拦（没法证明没人在写）
        let (r, _) = verdict_inflight(
            &[mk("20261020_152735", 60, None, None)],
            INFLIGHT_ABANDON_SECS,
        );
        assert_eq!(r, Some("incomplete_recent"));
        // ⑤ 混合（一份刚退出 + 一份活）⇒ 只要有一个活的就拦
        let (r, _) = verdict_inflight(
            &[
                mk("20261020_160158", 600, Some(1), Some(false)),
                mk("20261020_171327", 60, Some(2), Some(true)),
            ],
            INFLIGHT_ABANDON_SECS,
        );
        assert_eq!(r, Some("in_progress"));
        // ⑥ 全是"死 + 超宽限"的残骸 ⇒ **放行**（否则备份永久停摆 = RPO 无限拉长），但必须告警
        let (r, msg) = verdict_inflight(
            &[mk(
                "20261020_085408",
                INFLIGHT_ABANDON_SECS + 3600,
                Some(1),
                Some(false),
            )],
            INFLIGHT_ABANDON_SECS,
        );
        assert_eq!(r, None, "放弃的残骸不许永久挡住备份");
        assert!(msg.contains("放弃的未完成快照"), "{msg}");
        // ⑦ 活着的写者超 24h ⇒ 当作 pid 复用（放行 + 告警），与 `lock_is_stale` 同口径
        let (r, _) = verdict_inflight(
            &[mk("20261019_235138", 25 * 3600, Some(4), Some(true))],
            INFLIGHT_ABANDON_SECS,
        );
        assert_eq!(r, None);
    }

    /// `inflight_snapshots` 的扫描口径：只认"恰好 stamp 格式 + 有 `_INCOMPLETE` + 无 `_COMPLETE`"，
    /// 并把写者 pid/存活读出来（这是背压的输入，读错了就是误拦或误放）。
    /// 自证能红：把 `if !marker.exists() || p.join(COMPLETE).exists()` 的 `||` 改成 `&&` ⇒ ② 红。
    #[test]
    fn inflight_scan_ignores_complete_and_junk_and_reads_writer() {
        let base = tmpdir("inflight");
        // ① 完整档 ⇒ 不算未完成
        fixture_complete(&base, "20261022_234501", 0).unwrap();
        // ② 正在写（新格式 marker 带本进程 pid）⇒ 必须认出来且判活
        let live = base.join("20261023_091500");
        fs::create_dir_all(live.join("mirror")).unwrap();
        fs::write(live.join(INCOMPLETE), owner_marker_body(std::process::id())).unwrap();
        // ③ 老格式空 marker（老二进制留下的残骸）⇒ 认得出，但 pid/alive 未知
        fixture_incomplete(&base, "20261020_145357", Some(0)).unwrap();
        // ④ 非 stamp 名 / `.deleting` 残留 ⇒ 一概不碰（它们不是快照）
        fs::create_dir_all(base.join("notastamp")).unwrap();
        fs::write(base.join("notastamp").join(INCOMPLETE), b"x").unwrap();
        fs::create_dir_all(base.join("20261020_141702.deleting")).unwrap();
        fs::write(base.join("20261020_141702.deleting").join(INCOMPLETE), b"x").unwrap();
        let got = inflight_snapshots(&base);
        let stamps: Vec<String> = got.iter().map(|i| i.stamp.clone()).collect();
        assert_eq!(
            stamps,
            vec!["20261023_091500".to_string(), "20261020_145357".to_string()],
            "只认未完成的真 stamp 目录（新 → 旧）"
        );
        assert_eq!(got[0].pid, Some(std::process::id()));
        assert_eq!(got[0].alive, Some(true), "本进程写的标记必须判活");
        assert_eq!(got[1].pid, None, "老格式空 marker ⇒ pid 不可知");
        assert_eq!(got[1].alive, None);
        assert!(
            got[0].age_secs < 120,
            "标记刚写，年龄应≈0，实得 {}",
            got[0].age_secs
        );
        // 整棵树一起喂给判据：有活写者 ⇒ 拦
        assert_eq!(
            verdict_inflight(&got, INFLIGHT_ABANDON_SECS).0,
            Some("in_progress")
        );
        let _ = fs::remove_dir_all(&base);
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

    /// 🔴 **DEF-20261030-05（2026-11-01）：9 个在役 `ducklake*` 必须逐条落在 `EXCLUDE_PREFIXES` 里**
    /// —— 口径 = 老板 2026-10-17 令「业务层可从原始层+事实层重建 ⇒ 任何档都不进」。
    ///
    /// `--help` 曾写「七个 lake 全部随 light 档；full 现与 light 等同」，照它判恢复 = 恢复不出业务层。
    /// 本测试把"声明"钉在"实现"上：`LAKE_DIRS`（锚点/帮助文案的 lake 清单）里**每一个非退役目录**
    /// 都必须在 `EXCLUDE_PREFIXES` 里 —— 删掉任意一条（或加了新 lake 忘了排除）⇒ 当场红。
    ///
    /// 为什么按 `LAKE_DIRS` 而不按 `LAKES`：`EXCLUDE_PREFIXES` 的条目是**目录名**，
    /// `LAKE_DIRS` 就是"lake 键 → 目录名"的注册表（crypto 换库到 v2 也在这张表上体现）。
    #[test]
    fn every_in_service_lake_dir_is_excluded_from_all_tiers() {
        let mut checked = 0;
        for (key, dir) in LAKE_DIRS {
            if crate::RETIRED_LAKE_KEYS.contains(key) {
                // 退役目录：允许它不在 EXCLUDE_PREFIXES 里（目录已删），但真列了也必须匹配自身
                continue;
            }
            assert!(
                is_excluded(dir),
                "lake `{key}` 的目录 `{dir}` 不在 EXCLUDE_PREFIXES 里 —— \
                 业务层不参与备份（老板 2026-10-17 令），漏登记 = 每份快照多拷几十 GB 且\
                 与'恢复 = 回拷 + 重建业务层'的口径相反"
            );
            assert!(
                is_excluded(&format!("{dir}/data/main/kline/x.parquet")),
                "lake `{key}` 的**内部文件**没被排除：排除是前缀匹配，必须覆盖 {dir}/… "
            );
            checked += 1;
        }
        assert_eq!(
            checked,
            LAKE_DIRS.len() - crate::RETIRED_LAKE_KEYS.len(),
            "在役 lake 数算错（LAKE_DIRS 里退役键集合与 RETIRED_BACKUP_LAKE_KEYS 不同步）"
        );
        // 反向：`--help` 里的"N 个 lake"必须等于这里数的在役数（两处同源）
        assert_eq!(
            anchor_lake_keys(),
            LAKE_DIRS.len(),
            "锚点覆盖的键数 = LAKE_DIRS 条目数（含退役键的 -1/-1 占位）"
        );
    }

    /// 🔴 **DEF-20261030-05：锚点维度清单不许和 `data_anchor()` 的实际 JSON 顶层键漂开**。
    ///
    /// 为什么用源码文本断言而不是真跑 `data_anchor()`：它会递归扫 `D:\A-data\raw`（18 万文件）
    /// + 10 个 lake catalog，秒级~十秒级 —— 放进单测会把 484 例的验证环拖慢，且依赖真实盘。
    /// 文本断言足够抓住"加了维度没改常量 / 改了常量没加维度"这一族漂移（本单要修的就是这类）。
    /// 变红方式：从 `ANCHOR_DIMS` 删一项（`--help` 少报一维）/ 在 `data_anchor()` 里加一项却没登记。
    #[test]
    fn anchor_dims_match_data_anchor() {
        let src = include_str!("backup.rs");
        let after = src
            .split("fn data_anchor()")
            .nth(1)
            .expect("data_anchor() 不见了：锚点是 auto 备份的判据基础，不许删");
        // 只取函数体：到下一个顶层 `\n}\n` 为止
        let body = after.split("\n}\n").next().unwrap_or(after);
        for dim in ANCHOR_DIMS {
            assert!(
                body.contains(&format!("\"{dim}\":")),
                "ANCHOR_DIMS 里的维度 `{dim}` 不在 data_anchor() 的 JSON 里 —— \
                 两处必须同源（--help 的『N 维』就是它们的条数）"
            );
        }
        // 反向：`data_anchor()` 的**顶层键集合**必须与 `ANCHOR_DIMS` 逐值相等
        //（防"加了维度忘登记"与"删了常量还在文档里"两个方向）。顶层键 = 8 空格缩进的 `"k":`。
        let top: Vec<&str> = body
            .lines()
            .filter_map(|l| l.strip_prefix("        \""))
            .filter_map(|l| l.split_once("\":"))
            .map(|(k, _)| k)
            .collect();
        assert!(
            !top.is_empty(),
            "没从 data_anchor() 里解析出任何顶层键（json! 的缩进变了？判据已失效，不许静默通过）"
        );
        let mut a = top.clone();
        let mut b = ANCHOR_DIMS.to_vec();
        a.sort_unstable();
        b.sort_unstable();
        assert_eq!(
            a, b,
            "data_anchor() 的顶层键与 ANCHOR_DIMS 不一致（--help 的『N 维』就是它们）"
        );
    }

    ///
    /// 同时钉死**在役 v2 目录也被排除** —— 换库时最容易漏的就是这条：`EXCLUDE_PREFIXES` 的匹配是
    /// `rel == p || rel.starts_with("{p}/")`，写 `ducklake_crypto` **匹配不到** `ducklake_crypto_v2/…`。
    /// 判据能红：把 `ducklake_crypto_v2` 或 `_old_ducklake_crypto_` 从表里删掉 ⇒ 本测试红。
    #[test]
    fn exclude_prefixes_cover_relocated_old_lakes() {
        // 在役 v2（业务层 ⇒ 不进任何档）
        assert!(is_excluded("ducklake_crypto_v2"));
        assert!(is_excluded("ducklake_crypto_v2/catalog.db"));
        assert!(is_excluded("ducklake_crypto_v2/data/main/kline/x.parquet"));
        // 改名后的旧库只读副本（`_old_` 前缀形态，与 `_old_parquet_v2_` 同族）
        assert!(is_excluded("_old_ducklake_crypto_20261028"));
        assert!(is_excluded(
            "_old_ducklake_crypto_20261028/data/main/kline/x.parquet"
        ));
        // 边界：不得因为前缀而误伤普通源码/目录
        assert!(!is_excluded("_old_ducklake_crypto"));
        assert!(!is_excluded("ducklake_crypto_notes.md"));
    }

    /// 🔴 2026-10-18 老板拍板：`工作区/` 过程文件不进快照，**但缺陷单例外必须进**。
    /// 这条测试是那次口径变更的**判据**（改坏任一侧即红）：
    ///  · 排除工作区 ⇒ 97 GB 过程文件不再拖快照；
    ///  · 保留 `工作区/缺陷单` ⇒ 判据凭据（六段正文 + 证据 sha256）不丢 —— 丢了门禁 D5/D6
    ///    就再也无法证明"历史结论没被改过"。
    #[test]
    fn workspace_excluded_but_defect_sheets_kept() {
        // 过程文件：排除
        assert!(is_excluded("工作区"));
        assert!(is_excluded(
            "工作区/三层架构迁移_20261017/_探路径_20261017.py"
        ));
        assert!(is_excluded("工作区/日更自动化_20261009/报告.md"));
        // 缺陷单：**例外保留**（含其证据文件）
        assert!(!is_excluded("工作区/缺陷单"));
        assert!(!is_excluded("工作区/缺陷单/README.md"));
        assert!(!is_excluded("工作区/缺陷单/20261017-01/缺陷单.md"));
        assert!(!is_excluded("工作区/缺陷单/20261017-01/证据_池排名分母.md"));
        // 报告/日志本来就进档（不属于本次口径变更，作为反向控制）
        assert!(!is_excluded("报告/复盘/2026-10-17/复盘.md"));
        assert!(!is_excluded("logs/2026-10-18/seg-misc-0043.jsonl"));
        // 相似名不得误伤例外；也不得把"同名前缀"误判成排除（边界 = 等于或带 /）
        assert!(!is_excluded("工作区_old/x")); // 同名前缀：**不进**排除（is_excluded 是边界匹配）
        assert!(is_excluded("工作区/缺陷单X/x")); // 例外是精确前缀 `工作区/缺陷单`，`缺陷单X` 不享例外
    }

    #[test]
    fn retention_keeps_recent_thins_old_and_protects_label() {
        let (y, m, d, ..) = now_parts();
        let today = days_from_civil(y, m as i32, d as i32);
        // 同一「天」用不同时刻区分新旧（stamp 必须唯一，否则桶内互斥失效）
        let mk = |ago: i64, hhmmss: &str, tier: &str, label: Option<&str>| {
            snap(&format!("{}_{hhmmss}", ymd(today - ago)), tier, label, true)
        };
        // 7 天桶按 days/7 分：若 (today-40) 恰为 7 的倍数，则 40/41 天前跨桶，
        // "同周更旧应删"会假失败（2026-09-29 实测踩中，约 1/7 的日子）→ 整体前移一天。
        let (a_new, a_old) = if (today - 40).rem_euclid(7) == 0 {
            (41, 42)
        } else {
            (40, 41)
        };
        let snaps = vec![
            mk(0, "120000", "light", None),           // 最新 → 必留
            mk(1, "120000", "light", None),           // 24h 保护期 → 必留
            mk(3, "120000", "light", None),           // 1~7 天每天 ≤4 份 → 本例 1 份 ⇒ 留
            mk(10, "120000", "light", None),          // 每天留 1
            mk(10, "110000", "light", None),          // 同日更旧 → 应删（桶已被占）
            mk(a_new, "120000", "light", None),       // 每 7 天留 1
            mk(a_old, "120000", "light", None),       // 同周更旧 → 应删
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

    /// **2026-10-16 老板拍板**：1~7 天窗口不再"全留"，而是**每天最多 `RETENTION_PER_DAY_SHORT` 份**。
    /// 起因：触发频率曾达 ~12 份/天，而"7 天内全留" ⇒ 光最近 7 天就 ≥84 份，
    /// 每份都要在 G:（3TB 机械盘）上给全树建硬链接 ⇒ 文件数与耗时互相推高。
    #[test]
    fn retention_thins_within_seven_days_per_day() {
        let snaps: Vec<Snap> = ["060000", "050000", "040000", "030000", "020000", "010000"]
            .iter()
            .map(|hh| snap_ago(3, hh, "light", None, true))
            .collect();
        let dels = retention_deletes(&snaps, 4, false);
        assert_eq!(
            dels.len(),
            snaps.len() - RETENTION_PER_DAY_SHORT,
            "同日 6 份应只留 {RETENTION_PER_DAY_SHORT} 份: {dels:?}"
        );
        for s in snaps.iter().take(RETENTION_PER_DAY_SHORT) {
            assert!(!dels.contains(&s.stamp), "同日较新的 {} 不该删", s.stamp);
        }
        for s in snaps.iter().skip(RETENTION_PER_DAY_SHORT) {
            assert!(dels.contains(&s.stamp), "同日更旧的 {} 该删", s.stamp);
        }
    }

    /// **2026-10-16 老板拍板**：light 档非 label 完整档总量硬上限（`RETENTION_MAX_LIGHT`）。
    ///
    /// 构造 90 份全部落在 24h 保护期内（一天 45 份，正是 2026-10-13 的真实形态）
    /// ⇒ 桶逻辑全留，必须由**硬上限**砍到 80 份、且砍**最旧**的 10 份。
    /// 同时钉住：**未完成档不占额度、也不得被砍**（它可能正被并发写入）。
    #[test]
    fn retention_hard_cap_trims_oldest_light_complete() {
        let mut snaps: Vec<Snap> = Vec::new();
        for day in [0i64, 1] {
            for i in 0..45 {
                let hhmmss = format!("{:02}0000", 44 - i); // 新 → 旧
                snaps.push(snap_ago(day, &hhmmss, "light", None, true));
            }
        }
        let total = snaps.len();
        assert!(total > RETENTION_MAX_LIGHT, "构造前提：份数要超上限");
        // 最新一份是**未完成**的（并发在写）⇒ 必须原样保留
        snaps.insert(0, snap_ago(0, "235959", "light", None, false));
        let dels = retention_deletes(&snaps, 4, false);
        assert_eq!(
            dels.len(),
            total - RETENTION_MAX_LIGHT,
            "应砍到 {RETENTION_MAX_LIGHT} 份: {} 份待删",
            dels.len()
        );
        assert!(
            !dels.contains(&snaps[0].stamp),
            "未完成档不得被砍（可能正在写）"
        );
        for s in snaps.iter().take(RETENTION_MAX_LIGHT + 1) {
            assert!(!dels.contains(&s.stamp), "较新的 {} 不该删", s.stamp);
        }
        for s in snaps.iter().skip(RETENTION_MAX_LIGHT + 1) {
            assert!(dels.contains(&s.stamp), "最旧的 {} 该删", s.stamp);
        }
    }

    /// 硬上限**只**给 light 档非 label 完整档计数：`raw`/`full`/label 各有各的规则，
    /// 既不占额度、也不被它砍（否则"上限 80"会变成"把每周唯一那份 raw 挤掉"）。
    #[test]
    fn retention_cap_excludes_raw_full_and_labeled() {
        let mut snaps: Vec<Snap> = Vec::new();
        // [0..80] 顶满 80 份 light（全部落在 24h 保护期 ⇒ 桶逻辑全留，正好压在上限上）
        for day in [0i64, 1] {
            for i in 0..40 {
                let hhmmss = format!("{:02}0000", 39 - i);
                snaps.push(snap_ago(day, &hhmmss, "light", None, true));
            }
        }
        // [80..85] raw 5 份（只保 2）· [85..90] full 5 份（keep_full=2 ⇒ 保 2）· [90..93] label 3 份
        for i in 2..7 {
            snaps.push(snap_ago(i, "120000", "raw", None, true));
        }
        for i in 2..7 {
            snaps.push(snap_ago(i, "130000", "full", None, true));
        }
        for i in 2..5 {
            snaps.push(snap_ago(i, "140000", "light", Some("里程碑"), true));
        }

        let dels = retention_deletes(&snaps, 2, false);
        for s in snaps.iter().skip(90) {
            assert!(!dels.contains(&s.stamp), "label 档不得被砍: {}", s.stamp);
        }
        assert!(!dels.contains(&snaps[80].stamp), "raw 最新一份必须留");
        assert!(!dels.contains(&snaps[81].stamp), "raw 第 2 份必须留");
        assert!(
            dels.contains(&snaps[82].stamp),
            "raw 第 3 份应删（raw 自有规则）"
        );
        assert!(!dels.contains(&snaps[85].stamp), "full 最新一份必须留");
        assert!(
            dels.contains(&snaps[87].stamp),
            "full 第 3 份应删（full 自有规则）"
        );
        // 80 份 light 恰好压在上限 ⇒ 不许因 raw/full 的存在而被误砍
        assert!(
            snaps.iter().take(80).all(|s| !dels.contains(&s.stamp)),
            "满 80 份 light 时不应被砍（raw/full 不占额度）: {dels:?}"
        );
    }

    /// **2026-10-16 事故回归**：`delete_snapshot` 必须**逐条目报进展**。
    /// 旧实现是 `fs::remove_dir_all` 一次性调用 —— 删一份 3 万文件的快照在 G: 上要 900 s+，
    /// 期间 `BACKUP_PROGRESS` 一动不动 ⇒ 看门狗判"停住"杀进程 ⇒ 计划任务天天 rc=1、
    /// **prune 六天没成功过一次**。这里钉三件事：① 删干净；② 只读文件也删得掉
    /// （`fs::copy` 会把 Windows READONLY 属性一起带进快照）；③ 进展计数 = 条目数。
    #[test]
    fn delete_snapshot_reports_progress_per_entry() {
        use std::sync::atomic::Ordering;
        let base = std::env::temp_dir().join(format!("adata_delsnap_{}", unix_secs()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(base.join("repo/a/b")).unwrap();
        fs::write(base.join("repo/x.txt"), b"1").unwrap();
        fs::write(base.join("repo/a/y.txt"), b"2").unwrap();
        fs::write(base.join("repo/a/b/z.txt"), b"3").unwrap();
        fs::write(base.join(MANIFEST), b"{}").unwrap();
        let ro = base.join("repo/ro.txt");
        fs::write(&ro, b"4").unwrap();
        let mut perm = fs::metadata(&ro).unwrap().permissions();
        perm.set_readonly(true);
        fs::set_permissions(&ro, perm).unwrap();

        let before = BACKUP_PROGRESS.load(Ordering::Relaxed);
        let n = delete_snapshot(&base).unwrap();
        let after = BACKUP_PROGRESS.load(Ordering::Relaxed);
        assert!(!base.exists(), "目录应被删干净");
        assert_eq!(
            n, 9,
            "条目数 = repo + 3 层文件 + a + b + 只读文件 + 清单 + 1 个删除中标记（.deleting-since）"
        );
        // ⚠️ `BACKUP_PROGRESS` 是**进程级静态**，而 `cargo test` 的用例是并行线程跑的
        // ⇒ 别断言 `==`（邻居用例也会 bump），要断言的是"我们这 n 个条目至少各记了一次"。
        assert!(
            after - before >= n,
            "进展计数必须逐条目 bump（看门狗据此区分『慢但在动』与『真卡住』）：实得 {} < {}",
            after - before,
            n
        );
        let _ = fs::remove_dir_all(&base);
    }

    /// **2026-10-16 老板定：删除移进"周末夜间一次性窗口"** ⇒ prune 必须能被时间闸截停：
    /// 截停时**不开始新的一份**（已开始的删完）、剩下的**如实报出来**（不许假装删完）。
    /// 判据能红：把 `if started.elapsed() >= b` 改成恒 false（等于没闸）⇒ `stopped` 断言红。
    #[test]
    fn prune_budget_stops_before_next_snapshot_and_reports_remaining() {
        let base = std::env::temp_dir().join(format!("adata_budget_{}", unix_secs()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        // 同一个"月桶"里两份（更老的那份必然进待删清单）
        fixture_complete(&base, "20260301_010000", 229).unwrap();
        fixture_complete(&base, "20260301_020000", 229).unwrap();
        let plan = prune_plan(&base, 1, false).unwrap();
        assert!(
            !plan.retention.is_empty(),
            "夹具前提：必须有待删份，否则测不到闸"
        );
        // 预算 0 秒 ⇒ 一份都不该开始
        let run = prune_execute(
            &base,
            &plan,
            false,
            Some(Duration::from_secs(0)),
            &mut |_| {},
        )
        .unwrap();
        assert!(run.stopped, "预算 0 必须报 stopped");
        assert!(
            run.deleted.is_empty(),
            "预算 0 不得删任何一份: {:?}",
            run.deleted
        );
        assert_eq!(
            run.remaining.len(),
            plan.retention.len(),
            "剩下的必须如实报出"
        );
        for (s, _, _) in &plan.retention {
            assert!(base.join(s).exists(), "预算 0 时 {s} 不该被动");
        }
        // 不给预算 ⇒ 全删（旧行为不变）
        let plan2 = prune_plan(&base, 1, false).unwrap();
        let run2 = prune_execute(&base, &plan2, false, None, &mut |_| {}).unwrap();
        assert!(!run2.stopped && run2.remaining.is_empty());
        assert_eq!(run2.deleted.len(), plan2.retention.len());
        let _ = fs::remove_dir_all(&base);
    }

    /// 中止标记的回收判据：只认 `.aborted-<纯数字>`，且超阈值才删（陈旧标记会无限累积 —— 没有别的回收者）。
    #[test]
    fn stale_aborted_markers_only_reaps_old_and_numeric() {
        let base = std::env::temp_dir().join(format!("adata_aborted_{}", unix_secs()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        let mk = |name: &str, age_days: i64| {
            let p = base.join(name);
            fs::write(&p, b"x").unwrap();
            backdate(&p, age_days).unwrap();
        };
        mk(".aborted-1792088084", 40); // 老 ⇒ 待删
        mk(".aborted-1792105832", 1); // 新 ⇒ 留（判据要能看见它，不该被悄悄删）
        mk(".aborted-notanumber", 40); // 名字不合规 ⇒ 不碰
        mk(".auto.lock", 40); // 别的文件 ⇒ 不碰
        let got = stale_aborted_markers(&base, SystemTime::now(), STALE_ABORTED_DAYS);
        assert_eq!(got.len(), 1, "只该命中 1 个老标记: {got:?}");
        assert_eq!(got[0].0, ".aborted-1792088084");
        assert!(got[0].1 >= 40, "年龄读数应 ≥ 40 天，实得 {}", got[0].1);
        let _ = fs::remove_dir_all(&base);
    }

    /// **2026-10-16 事故回归**：删除一份快照必须**先改名成 `<stamp>.deleting`**。
    /// 旧实现直接递归删 ⇒ 中途被中断就留下"有清单 + `_COMPLETE`、内容删一半"的目录：
    /// 它**看起来是完整快照**（`list` 会列、`verify` 会核），而**没有任何回收判据够得着**
    /// （孤儿规则只认带 `_INCOMPLETE` 的目录）—— 实测 `20261009_083909` 只能手工 rmdir 清掉。
    #[test]
    fn interrupted_delete_leaves_reapable_deleting_dir() {
        let base = std::env::temp_dir().join(format!("adata_deleting_{}", unix_secs()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        // 模拟"删到一半被打断"：目录已改名、内容还剩一半、清单还在
        let half = base.join(format!("20260101_120000{DELETING_SUFFIX}"));
        fixture_complete(&base, "20260101_120000", 40).unwrap();
        fs::rename(base.join("20260101_120000"), &half).unwrap();
        fs::create_dir_all(half.join("repo/x")).unwrap();
        fs::write(half.join("repo/x/a.bin"), b"half-deleted").unwrap();

        // ① 它不是快照：`list_snaps` 不认识它（名字解析不出 stamp）⇒ list/verify 都不会把
        //    "删了一半"当成"一份完整快照"
        let snaps = list_snaps(&base);
        let names: Vec<String> = snaps.iter().map(|s| s.stamp.clone()).collect();
        assert!(
            snaps.iter().all(|s| !s.stamp.contains("deleting")),
            "删除中的目录不得被当成快照列出: {names:?}"
        );
        // ② 年龄闸：拿真阈值（30 天）**捞不到刚产生的残留**（正在删的目录就是"刚产生"）
        let fresh = stale_deleting_dirs(&base, SystemTime::now(), STALE_ABORTED_DAYS);
        assert!(
            fresh.is_empty(),
            "正在删除的目录（mtime 很新）不得被判成崩溃残留: {fresh:?}"
        );
        // ③ 阈值放宽后能被捞回来续删（证明"名字判定"这一半生效）
        let got = stale_deleting_dirs(&base, SystemTime::now(), -1);
        assert_eq!(got.len(), 1, "应捞到 1 个残留: {got:?}");
        assert!(got[0].0.ends_with(DELETING_SUFFIX));
        // ③ 续删走的就是 delete_snapshot（幂等：目标已带后缀则直接删内容）
        let n = delete_snapshot(&half).unwrap();
        assert!(n >= 2, "应删掉内容条目，实得 {n}");
        assert!(!half.exists(), "续删后目录应消失");
        let _ = fs::remove_dir_all(&base);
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
            let (how, fell_back) = materialize(&it, &dst, &mut err).unwrap();
            assert_eq!(how, Mat::Linked, "{name} 应当硬链接（父目录须自动建出）");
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
        let (how, fell_back) = materialize(&it, &mirror.join("a.bin"), &mut err).unwrap();
        assert!(
            how == Mat::Copied && fell_back,
            "链接源缺失应回退实拷（实得 {how:?}）"
        );
        assert!(err.is_some(), "回退必须记录原因");
        assert_eq!(fs::read(mirror.join("a.bin")).unwrap(), b"XY");
        let _ = fs::remove_dir_all(&base);
    }

    /// **2026-10-16 事故回归**：扫描后消失的瞬态文件 ⇒ `Mat::Skipped`（**不是 `Copied`**）。
    ///
    /// 旧的三态缺失（返回二态 `(used_link, fell_back)`）把"跳过"记成"实拷" ⇒
    /// 实测快照 `20261016_082709`：清单 `files=122,099` 而树里只有 **120,063**
    /// （2,036 个文件在扫描后被删，被计成已拷、还按计划大小记了字节）⇒
    /// 这一份**永远过不了 `verify`**（"文件数不符/字节数不符"），却看起来只是一次"成功"的快照。
    /// 拷贝顺序：`catalog.db*` 必须先于数据文件。
    /// 判据能红：把 `sort_by_key` 的 `u8::from(!...)` 去掉（顺序还原）⇒ 本测试红。
    #[test]
    fn catalog_files_are_copied_first() {
        assert!(is_catalog_sidecar_rel("ducklake_crypto/catalog.db"));
        assert!(is_catalog_sidecar_rel("ducklake/data/main/catalog.db-wal"));
        assert!(is_catalog_sidecar_rel("catalog.db-shm"));
        assert!(!is_catalog_sidecar_rel(
            "ducklake_crypto/data/main/kline/x.parquet"
        ));
        // 稳定排序：catalog 提到前面，其余保持原相对顺序
        let rels = [
            "ducklake/a/data/x.parquet",
            "ducklake/a/catalog.db",
            "ducklake/a/data/y.parquet",
            "ducklake/b/catalog.db-wal",
        ];
        let mut order: Vec<&str> = rels.to_vec();
        order.sort_by_key(|r| u8::from(!is_catalog_sidecar_rel(r)));
        assert_eq!(
            order,
            vec![
                "ducklake/a/catalog.db",
                "ducklake/b/catalog.db-wal",
                "ducklake/a/data/x.parquet",
                "ducklake/a/data/y.parquet",
            ]
        );
    }

    /// **2026-10-16 事故回归**：`verify` 必须**不改变被核对象的状态**。
    /// 只读打开 WAL 库会让 SQLite 在库旁建 `-shm`（实测：对快照跑一次 verify ⇒ 6 个 catalog 各多一个
    /// `catalog.db-shm`）⇒ 「树 vs 清单」必然对不上、快照被自判"不自洽"。
    /// 判据：核验**自己新建的**侧车要删掉；**快照本来就有的**侧车一个都不许动（清单按它们计过数）。
    #[test]
    fn verify_removes_only_self_created_sidecars() {
        let base = tmpdir("sidecar");
        let db = base.join("catalog.db");
        fs::write(&db, b"x").unwrap();
        let pre_existing = base.join("catalog.db-wal");
        fs::write(&pre_existing, b"committed-but-not-checkpointed").unwrap();

        let pre = volatile_sidecars(&db);
        assert_eq!(pre, vec![pre_existing.clone()], "只该认出已存在的那些");
        // 模拟"这次核验自己建出来的" -shm
        let created = base.join("catalog.db-shm");
        fs::write(&created, b"shared-memory").unwrap();

        let n = remove_new_volatile_sidecars(&db, &pre);
        assert_eq!(n, 1, "只该清掉当次新建的 1 个");
        assert!(!created.exists(), "新建的 -shm 必须被清掉（不留副作用）");
        assert!(
            pre_existing.exists(),
            "**快照本来就有的** -wal 不许删（里面可能有已提交未 checkpoint 的事务/清单已按它计过数）"
        );
        let _ = fs::remove_dir_all(&base);
    }

    /// 2026-10-20 老板令「G 盘备份一天一份」：`--min-interval` 只能更保守，不能更频繁。
    /// 这条守住"计划任务传 480 也翻不成 3 份/天"（任务参数需管理员权限才能改，见 `cmd_auto` 注释），
    /// 同时保证"更保守的要求照做"与"下限设 0 = 关掉下限"两条逃生路径都在。
    #[test]
    fn backup_min_interval_floor_is_daily() {
        assert_eq!(backup_daily_floor(), 1440, "老板令：一天一份");
        assert_eq!(
            effective_min_interval(480, 1440),
            1440,
            "任务传 480 ⇒ 抬到 1440"
        );
        assert_eq!(
            effective_min_interval(0, 1440),
            1440,
            "缺省 0（不节流）也必须抬到 1440"
        );
        assert_eq!(
            effective_min_interval(2880, 1440),
            2880,
            "更保守的要求照做（不许被压低）"
        );
        assert_eq!(
            effective_min_interval(480, 0),
            480,
            "下限设 0 ⇒ 关闭下限（运维逃生门）"
        );
    }

    #[test]
    fn transient_skip_is_distinct_from_copy() {
        let base = tmpdir("transient");
        let mirror = base.join("mirror");
        fs::create_dir_all(&mirror).unwrap();
        let it = item("gone.bin", base.join("不存在的源文件.bin"), None, 123);
        let mut err: Option<String> = None;
        let (how, fell_back) = materialize(&it, &mirror.join("gone.bin"), &mut err).unwrap();
        assert_eq!(how, Mat::Skipped, "源文件缺失 ⇒ 跳过，不得记成实拷");
        assert!(!fell_back, "跳过不是回退（回退是『链不上但源在』）");
        assert!(!mirror.join("gone.bin").exists(), "跳过 ⇒ 目标不该存在");
        let _ = fs::remove_dir_all(&base);
    }

    /// restore 参数解析与安全闸（2026-09-30 CLI 审计 P1-5）：位置参数唯一、未知旗标拒绝、
    /// 缺 stamp / 取值旗标缺值一律拒绝 —— 恢复是覆盖写，参数面必须严。
    #[test]
    fn restore_parse_strict() {
        let a = parse_restore(&[
            "20260930_000000".into(),
            "--to".into(),
            "D:/drill".into(),
            "--yes".into(),
            "--verify".into(),
            "--rewrite-catalog".into(),
        ])
        .unwrap();
        assert_eq!(a.stamp, "20260930_000000");
        assert_eq!(a.to, PathBuf::from("D:/drill"));
        assert!(a.yes && a.verify && a.rewrite && !a.dry_run && !a.json);
        assert_eq!(a.dest, PathBuf::from(DEFAULT_DEST));
        assert!(parse_restore(&[]).is_err(), "缺 stamp 必须拒绝");
        assert!(
            parse_restore(&["s".into(), "--bogus".into()]).is_err(),
            "未知旗标必须拒绝"
        );
        assert!(
            parse_restore(&["s".into(), "extra".into()]).is_err(),
            "多余位置参数必须拒绝"
        );
        assert!(
            parse_restore(&["s".into(), "--to".into()]).is_err(),
            "--to 缺值必须拒绝"
        );
    }

    /// 路径同一性：分隔符差异不得绕过「在役仓库需 --yes」的安全闸
    #[test]
    fn restore_same_path_normalizes() {
        assert!(same_path(Path::new("E:/A-data"), Path::new("E:\\A-data")));
        assert!(same_path(Path::new("E:/A-data"), Path::new("E:/A-data/")));
        assert!(!same_path(Path::new("E:/A-data"), Path::new("G:/A-data")));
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

#[cfg(test)]
mod src_root_tests {
    /// 🔴 DEF-20261026-38 判据③ / DEF-20261026-31 §3.3：`src_root()` 未设 `ADATA_ROOT` 时
    /// **必须逐位等于**编译期常量 —— 否则 `_snapshot.json` 的 `source` 会漂，
    /// 而恢复侧按它校验"快照是不是同一个仓的"（source 一变，全部旧快照都会被判成异源）。
    ///
    /// 变红方式：把 `src_root()` 改成返回别的（如 `"E:/A-data/"` 带尾斜杠）⇒ 本条立刻红。
    #[test]
    fn backup_src_root_defaults_to_const() {
        if std::env::var("ADATA_ROOT").is_err() {
            assert_eq!(super::src_root(), super::SRC_ROOT);
        }
        // 设了 `ADATA_ROOT` ⇒ 必须跟它走（去尾分隔符后）
        assert_eq!(crate::paths::repo_root(), super::src_root());
    }
}
