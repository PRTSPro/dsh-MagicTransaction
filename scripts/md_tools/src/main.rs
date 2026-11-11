// 宏展开递归上限：`json!({...})` 的**每个字段**都会让展开再嵌一层，宽对象（如 backup 的
// manifest，2026-10-17 加 `data_sources` 后 ~50 字段）会撞 128 默认上限 ⇒
// `error: recursion limit reached while expanding $crate::json_internal!`。
// Rust 官方建议的修法（纯编译期、零运行时影响）；由开发模式 Lead 2026-10-17 授权加在此处。
#![recursion_limit = "256"]
#![allow(linker_messages)] // MSVC link.exe stdout noise
mod alpha;
mod alpha_bench;
#[cfg(test)]
mod alpha_golden;
mod alpha_ops;
#[cfg(test)]
mod alpha_ops_oracle;
mod alpha_panel;
mod alpha_portfolio;
mod backup;
mod crypto;
mod emit;
mod ind;
mod kb;
mod lake;
mod paths;
mod rep;
mod status;

use duckdb::Connection;
use serde_json::json;
use std::collections::HashSet;
use std::io::Write;
use std::path::Path;
use std::process::ExitCode;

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
    } else if msg.starts_with("no_data:") {
        // 2026-10-12 研报域新增：no_data 是**业务状态**（如"该日汇总还没生成"），
        // 不是内部错误 —— CLI接口规范 §2 表里它就是 rc=1（此前无人产此前缀，故缺这条）。
        ("no_data", 1)
    } else {
        let low = msg.to_ascii_lowercase();
        if msg.contains("另一个程序") || low.contains("lock") {
            ("db_locked", 1)
        } else {
            ("error", 3)
        }
    }
}

/// 关闭扩展 auto-install/autoload：本机代理坏，任何触发联网的 duckdb 特性
/// （TIMESTAMPTZ 格式化 → icu autoload 即实例，2026-09-24 实锤）都会无限挂死。
/// 所有连接打开后先走这里（2026-09-26 审查 P1-R2：此前仅 status/pool 有防线，写路径裸奔）。
pub(crate) fn harden(conn: &Connection) -> Result<(), duckdb::Error> {
    conn.execute("SET autoinstall_known_extensions = false", [])?;
    conn.execute("SET autoload_known_extensions = false", [])?;
    Ok(())
}

/// 本地墙钟时间戳的 SQL 片段（2026-10-01 全项目 review 修复「时基混用」）。
///
/// **背景**：DuckDB 的 `now()` 是 TIMESTAMPTZ，显示值取决于会话 TimeZone —— Rust 侧连接的
/// 默认时区与 Python（.venv duckdb）不同，实测同一次日更里 Rust 写的 `import_log.imported_at`
/// 是 UTC 墙钟 10:00:39、Python 写的其它 freq 是本地 18:00:46（两条命令实际只隔 7 秒）→
/// 同一列混用两种时基，任何"新鲜度/滞后/谁先谁后/是否重跑"的判读都会错 8 小时。
///
/// **为何不 `SET TimeZone`**：该设置属于 **icu 扩展**，本机扩展目录只有
/// ducklake/parquet/sqlite，且 harden 已禁 autoinstall → 设置会直接 Catalog Error
/// （2026-10-01 实测 rc=3，已回滚）。故改为写入处显式补偿。
///
/// **口径**：`CAST(now() AS TIMESTAMP)` 取会话时区下的墙钟（Rust 侧实测 = UTC），
/// `+8 小时` 得本机墙钟。本机为中国标准时间（UTC+8、**无夏令时**），故该偏移恒成立；
/// 项目其余时间戳（Python 侧、ind_log、idx/fin 元数据）同为本地墙钟，读侧不必再猜。
pub(crate) const LOCAL_NOW_SQL: &str = "CAST(now() AS TIMESTAMP) + INTERVAL 8 HOUR";

/// **子命令单一来源**（2026-10-20 CLI 建设轮）。
///
/// 为什么要有它：usage 首行此前是**手写字符串**，加了 `kb` 子命令（8 个入口）却忘了改首行
/// ⇒ 人/Agent 从 `md_tools` 无参输出里**看不到 kb**，只能靠翻源码或记性。同族事故是
/// 2026-10-16 那次「门禁域名里写死套件数」——**凡是"声明"和"实现"分两处写，就会漂**。
///
/// 现在：分派臂（`match cmd.as_str()`）与 usage 首行、`help --json` 都从这张表派生；
/// 单测 `usage_lists_every_subcommand` 逐条断言，漏登记/漏改当场红。
///
/// ⚠️ 加子命令时只需改这一处 + 分派臂，**不要**再手写 usage 首行。
const SUBCOMMANDS: &[(&str, &str)] = &[
    ("build-biz", "事实层 1min → 业务层（复权入库）"),
    ("build-ind", "业务层 → 指标库"),
    ("query-ind", "指标导出（parquet/duckdb/csv）"),
    ("archive-month", "月归档"),
    ("mirror", "（已退役）只读镜像"),
    ("status", "全链路数据新鲜度"),
    ("crypto", "加密域只读面板"),
    ("rep", "研报域只读面板"),
    ("kb", "投资知识库 + 投研台"),
    ("lake-maintain", "DuckLake 生命周期维护"),
    ("alpha", "因子系统"),
    ("backup", "快照 / 恢复 / 锚点"),
];

fn usage_first_line() -> String {
    let names: Vec<&str> = SUBCOMMANDS.iter().map(|(n, _)| *n).collect();
    format!("usage: md_tools <{}> [...]", names.join(" | "))
}

/// **帮助文案里的"声明"必须从注册表派生**（DEF-20261030-05，2026-11-01）。
///
/// 事故形态：`--help` 里写死了「六 lake」「七个 lake 全部随 light 档」「`--key …|bt|all`」——
/// 而源码早已是 9 个在役 lake + `bt` 退役 + 9 个 `ducklake*` **任何档都不进**（老板 2026-10-17 令）。
/// 于是"照 help 干活"的读者（人和 Agent 一样）会做错事：按"随 light 档"判恢复 = 恢复不出业务层。
/// 这与 2026-10-20 那次「usage 首行漏了 kb」是同一族缺陷（声明与实现分两处写就会漂）。
///
/// ⇒ 三处占位符在渲染时替换，值全部来自 `LAKES` / `backup::EXCLUDE_PREFIXES` 的同源常量：
///   `{LAKE_KEYS}` `--key` 候选值 · `{N_LAKES}` 在役 lake 数 · `{ANCHOR_KEYS}`/`{ANCHOR_DIMS}`/
///   `{ANCHOR_DIM_LIST}` 锚点口径。**不许**再把具体数字/候选值写回文案里。
fn usage_text() -> String {
    let raw = format!("{}
  子命令级帮助：md_tools <子命令> --help（打印本用法并退出 0；2026-09-30 审计 P1-5 新增）
  机器可枚举：md_tools help --json（envelope 的 data.commands = 子命令 + 一句话说明）
  build-biz     --full | --date YYYYMMDD | --auto [--force] [--lake] [--db DB] [--raw DIR] [--fac GLOB] [--json]
                (--auto: 自愈补做 P = 事实层日期 − import_log 日期,幂等;--lake: 双写 DuckLake 并行观察期)
  build-ind     --full | --date D | --start D --end D [--freq day|30min|15min|5min|1min]
                [--codes A,B] [--warmup N] [--out LAKE_DIR(仅注册目录 ducklake_ind)] \
                [--force] [--dry-run] [--json]
  query-ind     --date D | --start D --end D [--freq ...] [--codes A,B] [--warmup N]
                [--out FILE.parquet|.duckdb|.csv] [--biz DB] [--json]  (--json 须配 --out)
  archive-month --ym YYYY-MM [--raw DIR] [--dry-run] [--json]
  mirror        (已退役 2026-09-29:指标库 lake 化后消费侧直连 ducklake_ind(MVCC),调用即 rejected)
  status        [--json]  全链路数据新鲜度（只读，秒级）
  kb            stats  [--vault DIR] [--json]        投资知识库体检（卡片数/分级/来源完整性）
                search TEXT [--level L] [--tag T] [--limit N]  关键词检索（自建中文 bigram + BM25；同系列去重）
                find PATTERN [--glob G] [--context N] [--path-only]  逐行字面检索（grep 优先：绝对路径+行号+行窗）
                advise --code C --dir long/short/watch [--stop P] [--reason R] [--asof D] [--json]
                                                      投研建议：市场状态 + 底线集裁决 + 检索证据（只读 biz，不联网）
                log    [--days N] [--json]            建议台账清单（只读文件，不连库）
                review [--days N] [--json]            到期复查：D+1/D+5/D+20 真实前瞻收益（只读 biz，按卡内基准日）
                decide --date D --code C [--seq N] (--did|--not) [--why T]  回填「做没做」（归因闭环输入）
  self-check [--vault DIR] [--json]                 诚实性自检（真库真数据；缺样本判 SKIP 不假绿）", usage_first_line()) + r#"
  crypto        status   [--json]                    加密数据层水位/规模（键 crypto；目录 ducklake_crypto_v2）
                query    --symbol S [--freq 1m|1d|…] [--start D] [--end D]
                         [--out FILE.parquet|.csv] [--limit N] [--json]
                                                       导出加密 K 线（--json 须配 --out）
                overview [--symbols A,B] [--json]      加密市场总览面板（辅助功能）
                (加密独立成域：UTC 时间口径，与 A 股 Asia/Shanghai 交易日正交；
                 资金费年化 = per-8h 费率 ×3×365；纯只读不联网，落地走 scripts/v2/落地/加密日更.py)
  rep           status   [--json] [--cadence-hours N]  研报数据层水位/账本/派生覆盖（第 8 个在役库 ducklake_rep）
                query    [--date D | --start D --end D] [--category C] [--org S]
                         [--code 600176] [--rating-dir 首次|上调|下调|维持|未知]
                         [--theme T] [--limit N(30)] [--json]
                                                       查研报（按发布日 DESC；--theme 只按该主题当日）
                summary  --date D [--window N(1)] [--json]
                                                       读 rep_sum\\<日期>.json 日汇总（人读表 / 原样透传 JSON）
                find     --keyword K [--limit N(20)] [--json]
                                                       关键词检索（title/stock_name/org_sname/ts_code，未命中 rc=1）
                (研报独立成域：按**发布日** pub_date 推进，周末/假期本就没有研报 ⇒ status 只报不判；
                 纯只读不联网，落地走 scripts/v2/落地/研报日更.py、派生与汇总走 研报汇总.py)
  lake-maintain [--key {LAKE_KEYS}] [--keep-snapshots N] [--dry-run] [--json]
                [--compact] [--target-file-size 64MB|256MiB] [--delete-threshold 0.05]
                [--compact-rounds N]
                (DuckLake 生命周期维护：过期旧快照 + 清理无引用数据文件 + 小文件合并；日更收尾跑)
  alpha         list  [--zoo Z] [--theme T]... [--family F] [--universe U] [--limit N] [--zoo-dir D] [--json]
                        --theme 可多次/逗号分隔（多主题=**并集**）；--family = **构造族**过滤
                        ⚠️ **family（构造族）≠ 有效性方向**：它只说『因子怎么造的』
                        （由 id 前缀 + formula_text 派生，规则表见 src/alpha.rs::FAMILY_RULES），
                        **不代表 IC 正负** —— 实测 adata_etf_mom60 构造上是动量、IC 却是 −0.10。
                        `theme` 是手写主题标签（口径未文档化、会漂移：`--theme momentum` 实测
                        命中 97/240，混着 rev/lowvol/std 族）⇒ 选族优先用 `--family` 或 id 前缀。
                show  <alpha_id> [--brief] [--zoo-dir D] [--json]
                check [--zoo Z] [--alpha ID] [--smoke] [--zoo-dir D] [--json]
                panel   --out FILE.csv|.parquet [--pool P | --codes FILE] [--universe-mode daily|static]
                        [--start D] [--end D] [--min-listed-days N] [--limit-days N] [--limit-codes N]
                        [--sample-seed N] [--allow-static-pit] [--allow-partial-coverage] [--json]
                                                        面板装配导出（对拍/排查用）
                        ⚠️ --limit-days 只裁**评估日**（IC/净值只在这些日子复利），**不改滚动窗口**；
                           --allow-static-pit / --allow-partial-coverage 是**显式承担风险**的开关
                           （默认 fail-closed：static 池跑 pit、池区间覆盖不全 ⇒ 拒跑 rc=2）
                compute --alpha ID --out FILE.csv|.parquet [同上池/区间/采样参数] [--json]
                                                        单因子算值（long: ts_code,date,value）
                bench   [--zoo Z | --alphas a,b | --theme T]... [--pool P | --codes FILE] [--start D] [--end D]
                        [--horizons 1,5,20] [--horizon 5] [--groups 5] [--min-names 5]
                        [--strict] [--oos-split D | --oos-folds K] [--random-seeds 5] [--seed 42]
                        [--strict-t T] [--min-ic-count N] [--fdr-alpha A] [--top N] [--sort ir|ic_mean|t]
                        [--tail-cut P] [--weight-mode equal|score|inv_vol|risk_parity] [--cost-bps B]
                        [--capital YUAN] [--neutralize COLS] [--benchmark CODE] [--hold-n N]
                        [--margin-budget F] [--margin-max-names N]   (仅 --source fut)
                        [--out-dir D] [--limit-days N] [--limit-codes N] [--json]
                                                        批量评估：rank IC/IR + 分层组合 + 严格门 + 随机对照
                                                        + 多折 OOS + BH-FDR + 因子/数据域指纹 + run 产物
                        --theme 与 --alphas **并集**（`--zoo` 是硬范围）；report.md 回显命中数与
                          **构造族 family 分布**（theme 与 family 不一致当场可见）
                        --margin-budget：期货保证金预算比（缺省 0.9；预算 = --capital × 该值），
                          只在 `--source fut` 下生效（给了就按元/手 保证金整手量化，见 `fut.fut_variety`）；
                          **增产物**：`perf/<id>.csv` 的 `ls_ret/ls_nav/top_nav_net/bottom_nav_net/
                          ls_nav_net`、`rows.csv` 的 `ls_*`（多空合成）与 `margin_*`（可行性）、
                          `margin/<id>.csv`（逐期可负担名数/剔除原因/保证金占用率）
                        ⚠️ 池宽 < 2×组数时报告顶部给「组合视角不可读」警告（`group_power_warning`），
                          **不自动改 --groups**（改分组=改用户口径）
                        --hold-n N：每组只取**最极端** N 只当持仓（进数据域指纹；绩效/换手/名单
                          三者同源取自它之后的名单）。缺省不设 = 整组都是候选
                compare <id1> <id2> [...] [--theme T]... [同上参数] [--sort KEY] [--json]
                                                        多因子同判据对比（排序键 = 主期限口径）
                runs    list  [--dir D] [--json]        列 run 台账（磁盘为准，合并 报告/因子/_台账.jsonl）
                        prune --keep N [--dir D] [--yes] 保留最新 N 个；缺省 dry-run；
                              **--keep 0 显式拒绝（rc=2，不静默清空）**
                picks   --alpha ID [--run RUN] [--side top|bottom] [--n N] [--date D] [--diff]
                        [--out-dir D] [--json]  照单执行的持仓清单（读 run 的 holdings/*.csv）；
                                                 --diff 给与前一期的**同口径**新增/移出
                note    add --alpha ID --window W --test T --finding F [--verdict V]
                        [--tag T]... [--evidence P]... [--metrics JSON] [--by NAME] [--run ID]
                        [--json]        记一条**因子研究记录**（三段必填：数据范围/测试/结论）
                        list [--alpha ID] [--verdict V] [--tag T] [--limit N] [--json]
                        show <alpha_id> [--json]        某因子的全部研究记录
                        check [--json]                  台账结构体检（解析/必填/因子存在/rid 唯一）
                        rm --alpha ID --rid RID [--yes] 纠错删除（缺省 dry-run）
                                                正本 = <zoo>/notes/<alpha_id>.jsonl（只增不改，
                                                随注册表入库）；人读视图 = 同目录 .md（自动重生成）；
                                                alpha show 会带出记录数与最新结论
                (因子(alpha)研究系统：DSL + 注册表 + 静态门 + 算子核（OPSET 0.3.2-s5）+ 金标对拍
                 + 算子边界 oracle（50 例 / 38 算子）+ 面板装配 + bench/compare + run 台账 + 研究记录；
                 2026-10-14 修 5 条：F-1 期货保证金组合层（--margin-*）· F-2 多空合成列（ls_*）·
                 F-4 family 构造族 + bench/compare 的 --theme · F-5 `unavailable` 类别 ·
                 F-7 池宽/分组统计功效警告（详见 工作区/期货链路修复_20261014/alpha流_文档要点.md）；
                 --smoke 在确定性合成面板(20×300，非真数据)上真跑一遍；
                 **视图**：不带前缀的价类列（open/high/low/close/vwap）一律后复权；
                 raw_*（含 raw_vwap）= 原始价，raw_x = x/adj_factor；
                 vwap = amount/vol × adj_factor（本仓 vol=股、amount=元，R1 实测；
                 原始价口径用 raw_vwap；勿抄参考仓的 tushare 公式 amount×(1000 或 1)/(vol×100+1)）；
                 同一表达式混用 vwap 与 raw_* 会被静态门拒；
                 命名消歧：本仓「因子」旧指复权因子 adj_factor，新系统一律叫 alpha；
                 默认 zoo 目录 scripts/md_tools/alpha/zoo)
  backup        snapshot [--tier light|full] [--label S] [--dry-run] [--no-prune]
                         [--dest DIR] [--reserve-gb N] [--keep-full N] [--json]
                list [--dest DIR] [--json]
                prune [--dry-run] [--include-labeled] [--keep-full N] [--dest DIR] [--json] [--yes] [--self-test]（缺省 dry-run；--yes 才真删；另清【不完整档且无 _snapshot.json 且 >30 天】）
                verify <stamp> [--deep] [--dest DIR] [--json]
                restore <stamp> [--to DIR] [--yes] [--verify] [--rewrite-catalog]
                        [--dry-run] [--dest DIR] [--json]
                                             恢复=回拷快照 repo/* 到目标（默认原路径 E:/A-data，
                                             覆盖在役仓库须 --yes；异路径配 --rewrite-catalog）
                anchor [--json]              数据层锚点({ANCHOR_KEYS} 个 lake 键的快照水位 / {ANCHOR_DIMS} 维：
                                              {ANCHOR_DIM_LIST})
                auto [--min-interval N] [--tier T] [--dry-run] [--json]
                                             锚点变了才打快照(幂等,可挂计划任务/日更收尾)
                hook install|status|uninstall [--every N] [--min-interval N] [--json]
                                             把 auto 注册为 Windows 计划任务
                (整仓快照：硬链接去重 + 时间桶保留 + 空间守卫；默认 G:/A-data_snapshots)
                (恢复 = 回拷 <快照>/repo/* + D 盘 data/* 到目标；业务层 {N_LAKES} 个 ducklake* 全在
                 EXCLUDE_PREFIXES ⇒ **任何档都不进**（老板 2026-10-17 令：可从原始层+事实层重建）
                 ⇒ **恢复后必须重建业务层**，快照里没有它。catalog.db 实拷、data/*.parquet 可硬链接)
退出码：0 成功 / 1 业务失败 / 2 用法错误 / 3 内部错误；--json 走 envelope schema=1（stdout）"#;
    // 占位符替换（见上方 docstring）：值全部来自注册表 ⇒ 加 lake / 改锚点维度时**只改常量**。
    raw.replace("{LAKE_KEYS}", &lake_keys_help())
        .replace("{N_LAKES}", &n_lakes_in_service().to_string())
        .replace("{ANCHOR_KEYS}", &backup::anchor_lake_keys().to_string())
        .replace("{ANCHOR_DIMS}", &backup::anchor_dims().len().to_string())
        .replace("{ANCHOR_DIM_LIST}", &backup::anchor_dims().join(" + "))
}

/// 已退役的 lake 键：注册项**暂留**（`lake-maintain --key all` 仍会遍历到并打 `[skip] 未迁移`，
/// 也留着防目录被重建），但**帮助文案不再把它列成候选值** —— `bt` 目录 2026-10-13 起已删除，
/// 列它等于告诉读者"这个库还能维护"（DEF-20261030-05 第 3 条）。
pub(crate) const RETIRED_LAKE_KEYS: &[&str] = &["bt"];

/// 在役 lake 键（`LAKES` − `RETIRED_LAKE_KEYS`）；顺序沿用注册表。
pub(crate) fn lake_keys_in_service() -> Vec<&'static str> {
    LAKES
        .iter()
        .map(|l| l.key)
        .filter(|k| !RETIRED_LAKE_KEYS.contains(k))
        .collect()
}

/// `lake-maintain --key` 的候选值串（`biz|fin|…|all`）—— **从 `LAKES` 派生**。
/// `all` 放最后（它的语义是"全部注册项"，含退役键的 `[skip]` 遍历）。
pub(crate) fn lake_keys_help() -> String {
    format!("{}|all", lake_keys_in_service().join("|"))
}

/// 在役 lake 数（帮助里的"业务层 N 个"从这里来）。
pub(crate) fn n_lakes_in_service() -> usize {
    lake_keys_in_service().len()
}

/// `help --json` 的 data（机器可枚举子命令；2026-10-20 新增，**只加不改**）。
fn commands_json() -> serde_json::Value {
    let rows: Vec<serde_json::Value> = SUBCOMMANDS
        .iter()
        .map(|(name, summary)| serde_json::json!({"name": name, "summary": summary}))
        .collect();
    serde_json::json!({"commands": rows, "n": rows.len(), "usage_first": usage_first_line()})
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

/// 复权 SELECT 主体(join 键:因子 trade_date 是 'YYYYMMDD' 字符串,须 strptime)
fn adj_select_sql(src: &str, fac: &str) -> String {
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
        -- 2026-09-27 修复:NULL 之外再排「不可能值」——任一价 <=0 或 vol<0 不进业务层
        -- (事实层 101 行 low=0 + 1 行全零价 + 6 行负 vol 曾原样透传,污染 day_adj/ind_day)
        WHERE m.open IS NOT NULL AND m.close IS NOT NULL
          AND m.open > 0 AND m.high > 0 AND m.low > 0 AND m.close > 0
          AND m.vol >= 0"#,
        src = src,
        fac = fac
    )
}

/// 单日复权导入(--date 与 --auto 共用):幂等跳过 → 丢行对账 → 事务(删旧重导/插入+记账)
/// 返回 (rows, dropped):dropped = 事实层有效行 − 入库行(无因子 join 丢弃/NULL 占位)
fn import_one_day(
    conn: &Connection,
    raw: &str,
    fac: &str,
    date: &str,
    force: bool,
    as_json: bool,
) -> Result<(i64, i64), Box<dyn std::error::Error>> {
    if date.len() != 8 || !date.chars().all(|c| c.is_ascii_digit()) {
        return Err("bad_args: --date 须为 YYYYMMDD".into());
    }
    let (y, m, dd) = (&date[0..4], &date[4..6], &date[6..8]);
    // 2026-09-26 审查 P1-R3:此前硬编码 E:/A-data 前缀,--raw 指向镜像目录时被静默忽略
    let slice = format!("{}/{y}-{m}/{y}-{m}-{dd}.parquet", raw.trim_end_matches('/'));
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
        return Ok((0, 0));
    }
    let t0 = std::time::Instant::now();
    let src = raw_src(std::slice::from_ref(&slice));
    // 丢行对账(2026-09-26 审查 P0-8):INNER JOIN 把无因子行静默丢弃,因子断供时成片丢
    // 且 import_log 照常记账,一切健康检查显示"一致"。超过 5% 视为因子断供,拒绝记账。
    // 2026-09-27:有效口径与 adj_select_sql 的 WHERE 严格一致(含不可能值过滤),否则 dropped 可为负。
    let fact_valid: i64 = conn.query_row(
        &format!(
            "SELECT COUNT(*) FROM read_parquet('{slice}') \
             WHERE open IS NOT NULL AND close IS NOT NULL \
               AND open > 0 AND high > 0 AND low > 0 AND close > 0 AND vol >= 0"
        ),
        [],
        |r| r.get(0),
    )?;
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
        &format!("SELECT COUNT(*) FROM ({})", adj_select_sql(&src, fac)),
        [],
        |r| r.get(0),
    )?;
    let dropped = fact_valid - n;
    if fact_valid > 0 && dropped > 0 && (dropped as f64) / (fact_valid as f64) > 0.05 {
        conn.execute("ROLLBACK", [])?;
        return Err(format!(
            "rejected: {date} 丢行 {dropped}/{fact_valid}({:.1}%) 超阈值 5%——复权因子大面积缺失,先补因子或通道巡检",
            100.0 * dropped as f64 / fact_valid as f64
        ).into());
    }
    if dropped > 0 {
        out(&format!(
            "{} [warn] {} 无因子/占位丢行 {}(事实层有效 {fact_valid})",
            ts(),
            date,
            dropped
        ));
    }
    conn.execute(
        &format!("INSERT INTO minute_1_adj {}", adj_select_sql(&src, fac)),
        [],
    )?;
    // dropped 显式列名记账(2026-09-27 优化 P1;历史行为 0 仅 date 模式有效)
    conn.execute(
        &format!(
            "INSERT INTO import_log (freq, trade_date, rows, imported_at, dropped) \
             VALUES ('1min', DATE '{}-{}-{}', {}, {}, {dropped})",
            y, m, dd, n, LOCAL_NOW_SQL
        ),
        [],
    )?;
    // 质量事件台账(2026-09-27 优化 P1):被过滤的不可能值/占位行按 码×日×问题 记账,
    // force 重导幂等(先删当日旧事件);--full 引导路径不经过此处,历史事件由回填负责。
    //
    // 🔴 C-04（2026-10-18 数据层审查 · 修复包 D）：**重导必须保留人工处置列**。
    // 原先 DELETE + 原样重插只给 5 列 ⇒ `status`/`reviewed_at`/`review_note` 走 DEFAULT，
    // 当天所有人的处置结论（accepted/fixed + 备注）被**静默重置为 open** —— 与 747-755 行
    // 自己声明的「写入方（build-biz / t10）**只增不改**：新事件一律 status='open'」相矛盾；
    // 触发路径是常规修复动作 `build-biz --date X --force`（.agents\docs\高频任务配方.md）。
    // 修法：删之前把当日**已处置**（status <> 'open'）的行快照进 temp 表，重插时按
    // (ts_code, issue, action) 左连接带回来；新出现的 issue 仍落 status='open'
    // （不许把旧结论套到新事件上）。行集语义**不变**（当日行仍由事实层派生）⇒ 不影响
    // 性能验收/缺口归因那两处「台账条数 = 事实层 − 业务层差额」的对账。
    // 自证：工作区\数据层修复_20261018\_D_probe_c04_parity.py（修前 status 全回 open ⇒
    // 判红；修后 accepted/fixed + 备注原样保留 + 新 issue 落 open ⇒ 转绿）。
    conn.execute(
        &format!(
            "CREATE OR REPLACE TEMP TABLE _qe_keep AS \
             SELECT ts_code, issue, action, \
                    arg_max(COALESCE(status,'open'), \
                            COALESCE(reviewed_at, TIMESTAMP '1970-01-01')) AS status, \
                    max(reviewed_at) AS reviewed_at, \
                    arg_max(review_note, \
                            COALESCE(reviewed_at, TIMESTAMP '1970-01-01')) AS review_note \
               FROM quality_events \
              WHERE layer='minute_1_adj' AND trade_date=DATE '{y}-{m}-{dd}' \
                AND COALESCE(status,'open') <> 'open' \
              GROUP BY 1, 2, 3"
        ),
        [],
    )?;
    conn.execute(
        &format!(
            "DELETE FROM quality_events WHERE layer='minute_1_adj' AND trade_date=DATE '{y}-{m}-{dd}'"
        ),
        [],
    )?;
    conn.execute(
        &format!(
            "INSERT INTO quality_events (layer, ts_code, trade_date, issue, action, \
                                         status, reviewed_at, review_note) \
             SELECT 'minute_1_adj', n.ts_code, CAST(n.trade_time AS DATE), n.issue, n.action, \
                    COALESCE(k.status, 'open'), k.reviewed_at, k.review_note \
               FROM (SELECT ts_code, trade_time, \
                            CASE WHEN vol < 0 THEN 'negative_vol' \
                                 WHEN open IS NULL OR close IS NULL THEN 'null_price' \
                                 ELSE 'invalid_price' END AS issue, \
                            'dropped_at_build_biz' AS action \
                       FROM read_parquet('{slice}') \
                      WHERE open IS NULL OR close IS NULL \
                         OR open <= 0 OR high <= 0 OR low <= 0 OR close <= 0 OR vol < 0 \
                      GROUP BY 1, 2, 3, 4) n \
               LEFT JOIN _qe_keep k ON k.ts_code = n.ts_code AND k.issue = n.issue \
                                  AND k.action = n.action"
        ),
        [],
    )?;
    conn.execute("COMMIT", [])?;
    out(&format!(
        "{} [daily] {} 复权入库 {} 行(丢行 {dropped}),耗时 {:.1}s",
        ts(),
        date,
        n,
        t0.elapsed().as_secs_f64()
    ));
    if as_json {
        let data = json!({
            "mode": "date", "date": date, "forced": force && done > 0, "rows": n,
            "dropped": dropped,
            "elapsed_ms": t0.elapsed().as_millis() as i64,
        });
        println!("{}", emit::ok("build-biz", &data));
    }
    Ok((n, dropped))
}

/// 事实层日期集合(--auto 自愈用):日文件 stem + 归档月 data.parquet 的 DISTINCT 日期
fn fact_dates(root: &str) -> Result<Vec<String>, Box<dyn std::error::Error>> {
    let mut days: Vec<String> = Vec::new();
    let conn = Connection::open_in_memory()?;
    harden(&conn)?;
    for (ym, src) in raw_months(root)? {
        let dir = Path::new(root).join(&ym);
        if dir.join("data.parquet").exists() {
            // read_parquet 是表函数,裸用;包括号会报 Parser Error
            let sql =
                format!("SELECT DISTINCT CAST(CAST(trade_time AS DATE) AS VARCHAR) FROM {src}");
            let mut stmt = conn.prepare(&sql)?;
            let rows = stmt.query_map([], |r| r.get::<_, String>(0))?;
            for r in rows {
                days.push(r?);
            }
        } else {
            for e in std::fs::read_dir(&dir)? {
                let p = e?.path();
                let stem = p
                    .file_stem()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_string();
                let b = stem.as_bytes();
                if b.len() == 10 && b[4] == b'-' && b[7] == b'-' {
                    days.push(stem);
                }
            }
        }
    }
    days.sort();
    days.dedup();
    Ok(days)
}

/// DuckLake 连接(2026-09-28 Phase 2 切换):业务层主库 = `<lake 根>/ducklake/`
/// (SQLite catalog + parquet 数据,目录必须 WAL——POC 结论,见 工作区\ducklake_poc\POC报告.md)。
///
/// 🔴 DEF-20261110-68（2026-11-11）：**这里不再有带盘符的 DSN 字面量**。改前是两个常量
/// （`DUCKLAKE_ATTACH` / `DUCKLAKE_DATA`，写死 `E:/A-data`），容器里只能靠 `rebase_root`
/// 事后字符串替换，而且「再抄一处字面量」这类回归没有任何判据拦得住。现在 `LakeSpec` 只存
/// lake **目录名**，DSN 与 DATA_PATH 一律由 `LakeSpec::catalog()` / `LakeSpec::data()`
/// 从 `paths::lake_root()`（`ADATA_LAKE_ROOT` 优先）现拼 —— 与 Python 正本
/// `scripts\v2\lakedb.py::lake_attach` 同源；判据 = 门禁「挂载硬编码收敛」域（带盘符 DSN
/// 全仓 0 处）。
///
/// 分 catalog 形态的库注册表（与 scripts\v2\lakedb.py 的 LAKES 同构，2026-09-29 DuckLake 化）。
/// `legacy` = 迁移前的单体 .duckdb；ADATA_DB_MODE=legacy 时回落到它（回滚开关）。
#[derive(Debug)]
pub(crate) struct LakeSpec {
    pub key: &'static str,
    /// lake **目录名**（= `<lake 根>/<dir>/catalog.db` + `<lake 根>/<dir>/data`）—— 路径唯一真相。
    pub dir: &'static str,
    pub alias: &'static str,
    pub legacy: Option<&'static str>,
}

impl LakeSpec {
    /// SQLite catalog 的 DuckLake DSN：`ducklake:sqlite:<lake 根>/<dir>/catalog.db`。
    pub(crate) fn catalog(&self) -> String {
        format!(
            "ducklake:sqlite:{}/{}/catalog.db",
            paths::lake_root(),
            self.dir
        )
    }

    /// parquet 数据目录：`<lake 根>/<dir>/data`。
    pub(crate) fn data(&self) -> String {
        format!("{}/{}/data", paths::lake_root(), self.dir)
    }
}

pub(crate) const LAKES: &[LakeSpec] = &[
    LakeSpec {
        key: "biz",
        dir: "ducklake",
        alias: "biz",
        legacy: None,
    },
    LakeSpec {
        key: "fin",
        dir: "ducklake_fin",
        alias: "fin",
        legacy: Some("E:/A-data/financial.duckdb"),
    },
    LakeSpec {
        key: "idx",
        dir: "ducklake_idx",
        alias: "idx",
        legacy: Some("E:/A-data/index.duckdb"),
    },
    LakeSpec {
        key: "pools",
        dir: "ducklake_pools",
        alias: "pool",
        legacy: Some("E:/A-data/pools.duckdb"),
    },
    LakeSpec {
        key: "ind",
        dir: "ducklake_ind",
        alias: "ind",
        legacy: Some("E:/A-data/indicators.duckdb"),
    },
    // crypto：加密货币（2026-10-02 新增；键仍 crypto，目录 2026-10-28 起 = ducklake_crypto_v2；独立成域，不与 A 股混合）。
    // 无 legacy —— 自建立起即 lake 形态。时间口径一律 **UTC naive**（交易所原生毫秒时间戳）。
    //
    // 🔴 **2026-10-28 P4 切换：指向 v2**（`ducklake_crypto_v2`，按月分区 + 按天批量事务），
    // 与 `scripts/v2/lakedb.py::LAKES["crypto"]` / `路径.py::LAKE_DIR_OVERRIDE` **三处同改**。
    // 旧库已改名 `ducklake_crypto_old_20261028`（只读保留、不删不 compact）。
    LakeSpec {
        key: "crypto",
        dir: "ducklake_crypto_v2",
        alias: "crypto",
        legacy: None,
    },
    // bt：**已退役**（2026-09-29 目录已删；注册项暂留，挂载即失败）—— 不占在役序号。
    LakeSpec {
        key: "bt",
        dir: "ducklake_bt",
        alias: "bt",
        legacy: Some("E:/A-data/backtest_kline.duckdb"),
    },
    // ann：公告域（2026-10-05 新增，第 7 个在役库；独立成域，不与行情/财务分析库混用）。
    // 全量公告元数据（巨潮免 token）+ 正文 markdown 存档索引（文件在 E:\A-data\ann_md\）。
    // fin.ann_forecast/ann_express/ann_disclosure 是**本库投影**（见 公告事件派生.py）。
    LakeSpec {
        key: "ann",
        dir: "ducklake_ann",
        alias: "ann",
        legacy: None,
    },
    // rep：研报域（2026-10-12 新增，第 8 个在役库；独立成域）。
    // 东财研报中心按日全市场枚举 + 正文 markdown 存档索引（文件在 E:\A-data\rep_md\）。
    LakeSpec {
        key: "rep",
        dir: "ducklake_rep",
        alias: "rep",
        legacy: None,
    },
    // fut：期货域（2026-10-13 新增，第 9 个在役库；独立成域，不与 A 股/加密混合）。
    // 时间口径 = **Asia/Shanghai naive**，且 `trading_day` 显式落列（夜盘归下一交易日）。
    LakeSpec {
        key: "fut",
        dir: "ducklake_fut",
        alias: "fut",
        legacy: None,
    },
];

pub(crate) fn lake_spec(key: &str) -> Result<&'static LakeSpec, Box<dyn std::error::Error>> {
    LAKES.iter().find(|l| l.key == key).ok_or_else(|| {
        let keys: Vec<&str> = LAKES.iter().map(|l| l.key).collect();
        format!("bad_args: 未知库 {key}（可选 {}）", keys.join("/")).into()
    })
}

/// 运行期 lake 规格（**拥有所有权**）：`ADATA_LAKE_ROOT` 生效时把编译期常量里的仓根前缀换掉，
/// 未设时与 `LAKES` **逐位相同**。
///
/// 🔴 2026-10-27（DEF-20261026-31）：`LakeSpec` 全是 `&'static str` ⇒ **类型层面就不允许**
/// 运行期值 ⇒ `ADATA_LAKE_ROOT` 在 Rust 侧被完全忽略（同一变量 Python 侧认它并 fail-closed）。
/// 这里不动 `const LAKES`（它仍是缺省表与测试基准），只加一层「重定基」。
#[derive(Debug)]
pub(crate) struct LakeSpecRt {
    pub key: &'static str,
    pub catalog: String,
    pub data: String,
    pub alias: &'static str,
    pub legacy: Option<String>,
}

/// 把编译期常量里的仓根前缀换成运行时 lake 根；`root == paths::ROOT` ⇒ **原样返回**。
///
/// 用 `replacen(…, 1)` 而不是 `strip_prefix`：`catalog` 带 `ducklake:sqlite:` 前缀、
/// `data`/`legacy` 是裸路径 —— 一次替换两种形态都对，且只换第一处（不会误伤路径中段）。
pub(crate) fn rebase_root(p: &str, root: &str) -> String {
    if root == paths::ROOT {
        p.to_string()
    } else {
        p.replacen(paths::ROOT, root, 1)
    }
}

/// 按 key 取**运行期** lake 规格（错误文案与 [`lake_spec`] 逐字相同）。
pub(crate) fn lake_spec_rt(key: &str) -> Result<LakeSpecRt, Box<dyn std::error::Error>> {
    let l = lake_spec(key)?;
    let lr = paths::lake_root();
    // DEF-20261110-68：catalog/data 不再"先写字面量再重定基"，而是从 lake 根**现拼**；
    // `legacy` 仍是迁移前的单体库绝对路径，保留 `rebase_root`（容器里跟着 lake 根走）。
    Ok(LakeSpecRt {
        key: l.key,
        catalog: l.catalog(),
        data: l.data(),
        alias: l.alias,
        legacy: l.legacy.map(|p| rebase_root(p, &lr)),
    })
}

/// 数据库形态开关：ADATA_DB_MODE=legacy → 回落迁移前单体库
pub(crate) fn db_mode() -> &'static str {
    match std::env::var("ADATA_DB_MODE") {
        Ok(v) if v.eq_ignore_ascii_case("legacy") => "legacy",
        _ => "lake",
    }
}

/// 在既有连接上 LOAD ducklake 并按 key 附加对应 lake(配 USE 使用)
pub(crate) fn lake_attach(
    conn: &Connection,
    key: &str,
    alias: &str,
    read_only: bool,
) -> Result<(), Box<dyn std::error::Error>> {
    // 用**运行期**规格（DEF-20261026-31）：`ADATA_LAKE_ROOT` 生效时路径跟着走；
    // 未设时 `lake_root() == paths::ROOT` ⇒ `rebase_root` 原样返回 ⇒ 与改前逐位相同。
    let spec = lake_spec_rt(key)?;
    let alias = if alias.is_empty() { spec.alias } else { alias };
    conn.execute("LOAD ducklake", [])?;
    conn.execute("LOAD sqlite", [])?;
    if db_mode() == "legacy"
        && let Some(p) = spec.legacy.as_deref()
    {
        let ro = if read_only { " (READ_ONLY)" } else { "" };
        conn.execute(&format!("ATTACH '{p}' AS {alias}{ro}"), [])?;
        return Ok(());
    }
    let ro = if read_only { ", READ_ONLY" } else { "" };
    conn.execute(
        &format!(
            "ATTACH '{}' AS {alias} (DATA_PATH '{}'{ro})",
            spec.catalog, spec.data
        ),
        [],
    )?;
    Ok(())
}

/// 内存库 + harden + 只读挂 lake：供只读查询用（不持有单体文件句柄）
pub(crate) fn lake_ro_open(
    key: &str,
    alias: &str,
) -> Result<Connection, Box<dyn std::error::Error>> {
    let conn = Connection::open_in_memory()?;
    harden(&conn)?;
    lake_attach(&conn, key, alias, true)?;
    Ok(conn)
}

/// 业务层 lake 挂载（兼容旧签名；等价 lake_attach(conn, "biz", alias, read_only)）
pub(crate) fn ducklake_attach(
    conn: &Connection,
    alias: &str,
    read_only: bool,
) -> Result<(), Box<dyn std::error::Error>> {
    lake_attach(conn, "biz", alias, read_only)
}

fn cmd_build_biz(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    // 运行时路径（ADATA_FACT_ROOT 优先）：容器里事实层不在 D 盘，见 paths.rs 头注
    let mut raw = format!("{}/1min", paths::fact_root()); // 事实层目录(按月/按日)
    let mut fac = format!("{}/adj_factor/*.parquet", paths::fact_root());
    let mut full = false;
    let mut date = String::new();
    let mut auto = false;
    let mut force = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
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
            "--auto" => auto = true,
            "--force" => force = true,
            "--json" => as_json = true,
            other => return Err(format!("bad_args: build-biz 未知参数 {other}").into()),
        }
        i += 1;
    }
    if force && (full || date.is_empty()) {
        return Err("bad_args: --force 仅配合 --date 使用(重拉已入库日的重导)".into());
    }
    if auto && (full || !date.is_empty()) {
        return Err("bad_args: --auto 与 --full/--date 互斥".into());
    }
    out(&format!(
        "[build-biz] lake={} full={full} date={date} auto={auto} force={force}",
        lake_spec_rt("biz")?.catalog
    ));

    let conn = Connection::open_in_memory()?;
    harden(&conn)?;
    ducklake_attach(&conn, "biz", false)?;
    conn.execute("USE biz", [])?;
    conn.execute("SET threads=6", [])?;
    conn.execute("SET memory_limit='10GB'", [])?;
    conn.execute("SET temp_directory='E:/A-data/_tmp'", [])?;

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
        // 2026-10-01 全项目 review #15：**去掉 PRIMARY KEY** —— DuckLake 不支持
        // PRIMARY KEY/UNIQUE/CHECK（建表即报 constraints are not implemented；
        // 同 crate 的 ind.rs 建 ind_log 时就没有约束，两处自相矛盾）。
        // 这两张表是在旧单体库时代建的，`IF NOT EXISTS` 让存量库跳过、掩盖了矛盾；
        // 新库（或从快照恢复后重建）会直接失败。唯一性已由应用层保证
        // （import_log 用 DELETE+INSERT 幂等；quality_events 由写入方去重）。
        "CREATE TABLE IF NOT EXISTS import_log (
            freq VARCHAR NOT NULL,
            trade_date DATE NOT NULL,
            rows BIGINT,
            imported_at TIMESTAMP
        )",
        [],
    )?;
    // 2026-09-27 优化 P1:质量事件台账 + 丢行记账列(均幂等,存量库补列带 DEFAULT 0 回填)
    conn.execute(
        // 同上：去 PRIMARY KEY（原 (layer, ts_code, trade_date, issue) 唯一性上移应用层）
        "CREATE TABLE IF NOT EXISTS quality_events (
            layer VARCHAR NOT NULL,
            ts_code VARCHAR NOT NULL,
            trade_date DATE NOT NULL,
            issue VARCHAR NOT NULL,
            action VARCHAR NOT NULL,
            detail VARCHAR,
            logged_at TIMESTAMP DEFAULT now()
        )",
        [],
    )?;
    // 处置闭环列（2026-10-01 全项目 review #63）：原表只有 action(dropped_at_build_biz /
    // flagged_review) 两态，**只能表达"系统又看见一次"**，无法表达"人已判定可接受" ——
    // 长期挂账的坏值（如 2013-11-07 的 10 行 OHLC 越界）没有 SLA、也没有复审痕迹，
    // 容易被当成新问题反复排查。增三列（lake 无约束，取值由应用层/流程维护）：
    //   status      open（缺省）/ accepted（已甄别可接受）/ fixed（已修）
    //   reviewed_at 最近一次人工处置时间
    //   review_note 处置结论（谁判的、依据什么）
    // 写入方（build-biz / t10）**只增不改**：新事件一律 status='open'，
    // 关单由流程侧 UPDATE —— 幂等补列，存量行全部落 open。
    for stmt in [
        "ALTER TABLE quality_events ADD COLUMN IF NOT EXISTS status VARCHAR DEFAULT 'open'",
        "ALTER TABLE quality_events ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMP",
        "ALTER TABLE quality_events ADD COLUMN IF NOT EXISTS review_note VARCHAR",
    ] {
        conn.execute(stmt, [])?;
    }
    conn.execute(
        "ALTER TABLE import_log ADD COLUMN IF NOT EXISTS dropped BIGINT DEFAULT 0",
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
            conn.execute(
                &format!("INSERT INTO minute_1_adj {}", adj_select_sql(src, &fac)),
                [],
            )?;
            conn.execute(
                &format!(
                    "INSERT INTO import_log (freq, trade_date, rows, imported_at)
                 SELECT '1min', CAST(trade_time AS DATE), COUNT(*), {LOCAL_NOW_SQL}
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
        import_one_day(&conn, &raw, &fac, &date, force, as_json)?;
    } else if auto {
        // 自愈(2026-09-26 审查 P0-4 落地):P = 事实层日期集合 − import_log 日期集合,逐日补做。
        // 场景:重拉已入库日(事实层更新而业务层静默落后,2026-09-21 实锤事故)。
        // 幂等:import_log 已有的日自动跳过;中断重跑 --auto 即续。
        let t0 = std::time::Instant::now();
        let fact = fact_dates(&raw)?;
        let mut logged: HashSet<String> = HashSet::new();
        {
            let mut stmt = conn
                .prepare("SELECT CAST(trade_date AS VARCHAR) FROM import_log WHERE freq='1min'")?;
            let rows = stmt.query_map([], |r| r.get::<_, String>(0))?;
            for r in rows {
                logged.insert(r?);
            }
        }
        let pending: Vec<String> = fact
            .iter()
            .filter(|d| !logged.contains(d.as_str()))
            .cloned()
            .collect();
        out(&format!(
            "{} [auto] 事实层 {} 日 / import_log {} 日,待补 {} 日",
            ts(),
            fact.len(),
            logged.len(),
            pending.len()
        ));
        if pending.is_empty() {
            if as_json {
                let data = json!({
                    "mode": "auto", "fact_days": fact.len(), "logged_days": logged.len(),
                    "pending": 0, "skipped": true,
                });
                println!("{}", emit::ok("build-biz", &data));
            }
            return Ok(());
        }
        let mut done_rows = 0i64;
        for d in &pending {
            // 2026-09-28 修复:fact_dates 与 import_log 均产出带连字符日期(2026-09-28),
            // import_one_day 须 YYYYMMDD 紧凑格式——此前有真实待补日时必报
            // "bad_args: --date 须为 YYYYMMDD"(无待补日静默跳过,故未早暴露)
            let (n, _) = import_one_day(&conn, &raw, &fac, &d.replace('-', ""), false, false)?;
            done_rows += n;
        }
        out(&format!(
            "{} [auto] 补做 {} 日 / {} 行,耗时 {:.1}s",
            ts(),
            pending.len(),
            done_rows,
            t0.elapsed().as_secs_f64()
        ));
        if as_json {
            let data = json!({
                "mode": "auto", "fact_days": fact.len(), "logged_days": logged.len(),
                "pending": pending.len(), "rows": done_rows,
                "dates": pending, "elapsed_ms": t0.elapsed().as_millis() as i64,
            });
            println!("{}", emit::ok("build-biz", &data));
        }
    } else {
        return Err("bad_args: 须指定 --full 或 --date YYYYMMDD 或 --auto".into());
    }
    // 数据写方收尾钩子：异步触发 `backup auto`（锚点变了才真打；不阻塞本命令）
    backup::spawn_auto_backup();
    Ok(())
}

/// 收集月目录下的日切片文件路径(YYYY-MM-DD.parquet),排序返回
fn collect_day_files(dir: &Path, ym: &str) -> Vec<String> {
    let mut days: Vec<String> = Vec::new();
    if let Ok(rd) = std::fs::read_dir(dir) {
        for e in rd.flatten() {
            let p = e.path();
            if p.extension().and_then(|x| x.to_str()) != Some("parquet") {
                continue;
            }
            let stem = p
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_string();
            let b = stem.as_bytes();
            if b.len() == 10 && b[4] == b'-' && b[7] == b'-' && stem.starts_with(ym) {
                days.push(p.to_string_lossy().replace('\\', "/"));
            }
        }
    }
    days.sort();
    days
}

/// M2 月归档:日切片 → 月文件(先写月文件、校验行数/量/区间、再删日文件)
/// 参数:--ym YYYY-MM(必填,拒绝当月) --raw DIR --dry-run
fn cmd_archive_month(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut raw = format!("{}/1min", paths::fact_root());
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
        // 已归档:若目录仍有残留日文件(上次删除中断),对账月包后清理;否则才是真正的重复归档
        // (2026-09-26 审查 P1-D1:此前遇残留永久 rejected,混合态无法用官方命令自愈)
        let residual_days = collect_day_files(&dir, &ym);
        if residual_days.is_empty() {
            return Err(format!("rejected: 已存在月文件,无需归档: {}", target.display()).into());
        }
        if dry {
            out(&format!(
                "[dry-run] {} 已归档,发现 {} 个残留日文件,将逐日对账月包后删除",
                ym,
                residual_days.len()
            ));
            return Ok(());
        }
        let rconn = Connection::open_in_memory()?;
        harden(&rconn)?;
        rconn.execute("SET threads=6", [])?;
        rconn.execute("SET memory_limit='10GB'", [])?;
        let tgt = target.to_string_lossy().replace('\\', "/");
        let mut removed = 0usize;
        let mut diffs: Vec<String> = Vec::new();
        for p in &residual_days {
            let stem = Path::new(p)
                .file_stem()
                .unwrap_or_default()
                .to_string_lossy()
                .to_string();
            let (n_day, v_day): (i64, f64) = rconn.query_row(
                &format!("SELECT COUNT(*), COALESCE(SUM(vol),0) FROM read_parquet('{p}')"),
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )?;
            let (n_pkg, v_pkg): (i64, f64) = rconn.query_row(
                &format!(
                    "SELECT COUNT(*), COALESCE(SUM(vol),0) FROM read_parquet('{tgt}') \
                     WHERE CAST(trade_time AS DATE) = DATE '{stem}'"
                ),
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )?;
            if n_day == n_pkg && (v_day - v_pkg).abs() <= 1e-6 {
                std::fs::remove_file(p)?;
                removed += 1;
            } else {
                diffs.push(format!(
                    "{stem}: 日文件 {n_day}/{v_day} vs 月包 {n_pkg}/{v_pkg}"
                ));
            }
        }
        if !diffs.is_empty() {
            return Err(format!(
                "rejected: 残留日文件与月包对账不一致({} 个),人工核后再删:\n{}",
                diffs.len(),
                diffs.join("\n")
            )
            .into());
        }
        out(&format!(
            "[archive] {ym} 残留清理完成: {removed} 个日文件已对账删除,月包 {} 未动",
            target.display()
        ));
        if as_json {
            let data = json!({
                "ym": ym, "mode": "residual_cleanup", "removed": removed,
                "out": target.to_string_lossy(),
            });
            println!("{}", emit::ok("archive-month", &data));
        }
        return Ok(());
    }
    let days = collect_day_files(&dir, &ym);
    if days.is_empty() {
        return Err(format!("rejected: {ym} 无日文件").into());
    }
    let conn = Connection::open_in_memory()?;
    harden(&conn)?;
    conn.execute("SET threads=6", [])?;
    conn.execute("SET memory_limit='10GB'", [])?;
    conn.execute("SET temp_directory='E:/A-data/_tmp'", [])?;
    // 当月判断用纯 Rust 历法(UTC+8):strftime(now()) 是 TIMESTAMPTZ 格式化,恰是触发
    // icu autoload 联网挂死的那类函数(2026-09-26 审查 P1-R2)
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)?
        .as_secs() as i64;
    let (cy, cm, _) = crate::ind::civil_from_days((secs + 8 * 3600) / 86400);
    let cur = format!("{cy:04}-{cm:02}");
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
    // rename 前强制落盘(exFAT 无日志,断电窗口只剩这一道防线;Windows 上 sync_all 需写句柄)
    std::fs::OpenOptions::new()
        .write(true)
        .open(&tmp)?
        .sync_all()?;
    std::fs::rename(&tmp, &target)?;
    // 删除日文件失败不再中断(2026-09-26 审查 P1-D1):月包已校验成功,删除中断留混合态时
    // 重跑本命令会走残留清理模式;失败清单落 _tmp 供人工核查
    let mut removed = 0usize;
    let mut residual: Vec<String> = Vec::new();
    for p in &days {
        match std::fs::remove_file(p) {
            Ok(()) => removed += 1,
            Err(e) => residual.push(format!("{p}: {e}")),
        }
    }
    if !residual.is_empty() {
        let _ = std::fs::create_dir_all("E:/A-data/_tmp");
        let list = format!("E:/A-data/_tmp/archive_residual_{ym}.json");
        let _ = std::fs::write(
            &list,
            serde_json::to_string_pretty(&json!({"ym": ym, "residual": residual}))
                .unwrap_or_default(),
        );
        out(&format!(
            "[warn] {} 个日文件删除失败(月包完好),清单已写 {list};重跑本命令可对账清理",
            residual.len()
        ));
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
            "deleted": removed, "residual": residual.len(), "out": target.to_string_lossy(),
        });
        println!("{}", emit::ok("archive-month", &data));
    }
    Ok(())
}

/// mirror:生成业务库只读镜像,解耦"写时独占"与消费查询(2026-09-27 数据库优化 P0-1)。
/// 独占窗口内 CHECKPOINT 落盘 → 持连接拷贝 .duckdb(.wal 残留则一并) → 原子上位;
/// --verify 对拍 minute_1_adj 行数。镜像期间独占源库(连接全程持有),完成后立刻释放。
/// 2026-09-29 退役：指标库已 DuckLake 化，消费侧直连 `ducklake_ind`（MVCC 并发读），
/// 只读镜像失去存在理由。子命令名保留（旧脚本/文档仍可能调用），但一律 fail fast、
/// 不再读写任何文件；退役前的实现保留在 `cmd_mirror_legacy` 备查（不参与分发）。
fn cmd_mirror(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    if args.iter().any(|a| a == "--help" || a == "-h") {
        out(
            "mirror: 已退役(2026-09-29 指标库 DuckLake 化)。消费侧直连 ducklake_ind \
(MVCC 并发),无需只读镜像;指标库生命周期维护请用 md_tools lake-maintain。",
        );
        return Ok(());
    }
    Err(
        "rejected: mirror 子命令已退役(2026-09-29 指标库 DuckLake 化;消费侧直连 ducklake_ind)\
。指标库维护请用 md_tools lake-maintain,如需强制重建镜像请说明用途"
            .into(),
    )
}

/// 退役前的 mirror 实现（2026-09-29 起不再分发调用，保留备查）
#[allow(dead_code)]
fn cmd_mirror_legacy(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    // 2026-09-28 DuckLake 切换:minute_v2 镜像退役(lake 原生并发,无需副本);
    // mirror 保留唯一职责 = indicators.duckdb 镜像(sim_train/strategy 只读长连接解耦 build-ind 写窗口)
    let mut db = String::from("E:/A-data/indicators.duckdb");
    let mut outp = String::from("E:/A-data/mirror/indicators.duckdb");
    let mut verify = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--db" => {
                i += 1;
                db = take_val(args, i, "--db")?;
            }
            "--out" => {
                i += 1;
                outp = take_val(args, i, "--out")?;
            }
            "--verify" => verify = true,
            "--json" => as_json = true,
            other => return Err(format!("bad_args: mirror 未知参数 {other}").into()),
        }
        i += 1;
    }
    if !Path::new(&db).exists() {
        return Err(format!("rejected: 源库不存在: {db}").into());
    }
    let t0 = std::time::Instant::now();
    // 独占检测:若源库被其他进程占用,open 即报锁错(db_locked)
    let conn = Connection::open(&db)?;
    harden(&conn)?;
    conn.execute("CHECKPOINT", [])?;
    // 必须先关连接再拷贝:rw 连接持有期间 DuckDB 的 Windows 文件句柄无共享位,
    // 同进程 fs::copy 也会报 error 32(2026-09-27 实测)。拷贝窗口内若有写者闯入,
    // --verify 的行数对拍会以不一致暴露 → 重跑即可。
    drop(conn);
    let parent = Path::new(&outp)
        .parent()
        .ok_or_else(|| format!("bad_args: --out 无父目录: {outp}"))?
        .to_path_buf();
    std::fs::create_dir_all(&parent)?;
    let tmp = format!("{outp}.tmp");
    let _ = std::fs::remove_file(&tmp);
    let _ = std::fs::remove_file(format!("{tmp}.wal"));
    let bytes = std::fs::copy(&db, &tmp)?;
    let mut wal_bytes: u64 = 0;
    let src_wal = format!("{db}.wal");
    if Path::new(&src_wal).exists() {
        wal_bytes = std::fs::copy(&src_wal, format!("{tmp}.wal"))?;
    }
    // 原子上位:旧镜像先挪 .bak → tmp 上正 → 清 .bak(镜像被只读占用时 rename 报错 → db_locked)
    let bak = format!("{outp}.bak");
    let _ = std::fs::remove_file(&bak);
    let _ = std::fs::remove_file(format!("{bak}.wal"));
    if Path::new(&outp).exists() {
        std::fs::rename(&outp, &bak)?;
    }
    std::fs::rename(&tmp, &outp)?;
    if wal_bytes > 0 {
        std::fs::rename(format!("{tmp}.wal"), format!("{outp}.wal"))?;
    }
    let _ = std::fs::remove_file(&bak);
    let _ = std::fs::remove_file(format!("{bak}.wal"));
    // 指标库镜像(2026-09-27 下游升级):同目录 indicators.duckdb 一并刷新,
    // sim_train/strategy 的只读长连接从此与 build-ind 写入解耦;源不存在或源即指标库则跳过。
    let mut ind_bytes: u64 = 0;
    let ind_src = Path::new(&db)
        .parent()
        .map(|p| p.join("indicators.duckdb"))
        .unwrap_or_default();
    let ind_out = Path::new(&outp)
        .parent()
        .map(|p| p.join("indicators.duckdb"))
        .unwrap_or_default();
    if ind_src.exists() && ind_src != Path::new(&db) {
        let ind_tmp = format!("{}.tmp", ind_out.to_string_lossy());
        let ind_bak = format!("{}.bak", ind_out.to_string_lossy());
        let _ = std::fs::remove_file(&ind_tmp);
        let _ = std::fs::remove_file(&ind_bak);
        if ind_out.exists() {
            std::fs::rename(&ind_out, &ind_bak)?;
        }
        ind_bytes = std::fs::copy(&ind_src, &ind_tmp)?;
        std::fs::rename(&ind_tmp, &ind_out)?;
        let _ = std::fs::remove_file(&ind_bak);
    }
    let secs = t0.elapsed().as_secs_f64();
    out(&format!(
        "{} [mirror] {db} -> {outp} ({:.1} GB) + indicators({:.1} GB), {secs:.0}s, wal={wal_bytes}B",
        ts(),
        bytes as f64 / 2f64.powf(30.0),
        ind_bytes as f64 / 2f64.powf(30.0)
    ));
    let rows = if verify {
        // 对拍表随源库选择:indicators → ind_day,其余(如历史 minute_v2)→ minute_1_adj
        let vtab = if db.ends_with("indicators.duckdb") {
            "ind_day"
        } else {
            "minute_1_adj"
        };
        let cfg = duckdb::Config::default().access_mode(duckdb::AccessMode::ReadOnly)?;
        let m = Connection::open_with_flags(&outp, cfg)?;
        harden(&m)?;
        let n_mir: i64 = m.query_row(&format!("SELECT COUNT(*) FROM {vtab}"), [], |r| r.get(0))?;
        drop(m);
        let cfg2 = duckdb::Config::default().access_mode(duckdb::AccessMode::ReadOnly)?;
        let s = Connection::open_with_flags(&db, cfg2)?;
        harden(&s)?;
        let n_src: i64 = s.query_row(&format!("SELECT COUNT(*) FROM {vtab}"), [], |r| r.get(0))?;
        drop(s);
        if n_mir != n_src {
            return Err(format!(
                "rejected: 镜像对拍不一致 mirror={n_mir} src={n_src}(源库在镜像后有新写入?重跑 mirror)"
            )
            .into());
        }
        out(&format!("{} [mirror] verify: {vtab} {n_mir} 行一致", ts()));
        n_mir
    } else {
        0
    };
    if as_json {
        let data = json!({
            "mode": "mirror", "out": outp, "bytes": bytes as i64,
            "ind_bytes": ind_bytes as i64,
            "wal_bytes": wal_bytes as i64, "seconds": secs, "verified": verify,
            "rows_verified": rows,
            "elapsed_ms": t0.elapsed().as_millis() as i64,
        });
        println!("{}", emit::ok("mirror", &data));
    }
    Ok(())
}

/// 进程入口：**先接统一日志**（契约 .agents\docs\日志系统.md §4.2）。
///
/// 三处接入：init（幂等、永不 panic、失败降级 console）→ 一条 info（含子命令名）→
/// 返回前 finish(rc)（写 run.finish：rc/dur_ms/各级计数，flush）。
///
/// 为什么把原 main 主体挪进 real_main：原主体在 --help / 未知子命令 / 出错三条分支上直接
/// std::process::exit（跳过一切收尾），而这三条正是**最常被驱动的**（md_tools help、bad_args）；
/// 改成返回 i32 后所有分支都过 finish(rc)。机器接口（stdout envelope）与人读文本**逐字节不变**，
/// 退出码也不变。
///
/// ⚠️ 各子命令模块内仍有个别 std::process::exit（alpha/kb/lake/status/backup，不在本次改动
/// 范围）—— 那些路径不会写 run.finish，在日志里就是「未收尾的 run」（§2.6：未收尾本身是
/// 重要信号，logs stats 会单列 unfinished）。
fn main() -> ExitCode {
    // ⚠️ 只 init/finish，**不打任何 console 行**（2026-10-12 实测修正）：Rust 侧人读走 stderr，
    // 多打一行就破坏「接入后输出逐字节不变」的承诺 —— sim_train 的 tests/human_contract.rs
    // 正是把 stdout+stderr 与 golden 逐字节比对，接入时多的一行直接让它 rc=101。
    // 子命令名不丢：run.start 的 data.argv 已含它，logs list 也按 logger/command 显示。
    adata_log::init("md_tools");
    let rc = real_main();
    adata_log::finish(rc);
    ExitCode::from(rc as u8)
}

fn real_main() -> i32 {
    let args: Vec<String> = std::env::args().collect();
    let cmd = args.get(1).map(|s| s.as_str()).unwrap_or("").to_string();
    let rest: Vec<String> = args.iter().skip(2).cloned().collect();
    let as_json = rest.iter().any(|a| a == "--json");
    // 子命令级帮助（2026-09-30 CLI 审计 P1-5）：此前 `build-biz --help` 是 bad_args rc=2，
    // 参数面只能读 usage 全文或源码；现统一打 usage 并退出 0。
    if rest.iter().any(|a| a == "--help" || a == "-h") {
        out(&format!("帮助：md_tools {cmd}\n{}", usage_text()));
        return 0;
    }
    let r = match cmd.as_str() {
        "build-biz" => cmd_build_biz(&rest),
        "build-ind" => ind::cmd_build_ind(&rest),
        "query-ind" => ind::cmd_query_ind(&rest),
        "archive-month" => cmd_archive_month(&rest),
        "mirror" => cmd_mirror(&rest),
        "status" => {
            // 流路由提示（缺陷单 DEF-20261016-01 验收项，2026-10-23）：
            // 实测 `md_tools status` 的**人读表整张走 stderr**、stdout 在非 `--json` 模式下为空；
            // 不知道这件事的消费方只读 stdout ⇒ **静默读成"无输出"**（rc=0，没有任何报错）。
            // 一行成本换掉一个静默失效面；`--json` 时 stdout 的信封契约**一点不动**。
            if !as_json {
                out("(人读表走 stderr；--json 走 stdout)");
            }
            status::cmd_status(&rest)
        }
        "crypto" => crypto::cmd_crypto(&rest),
        "rep" => rep::cmd_rep(&rest),
        "kb" => kb::cmd_kb(&rest),
        "lake-maintain" => lake::cmd_lake_maintain(&rest),
        "alpha" => alpha::cmd_alpha(&rest),
        "backup" => {
            let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
            let sub_rest: Vec<String> = rest.iter().skip(1).cloned().collect();
            match sub {
                "snapshot" => backup::cmd_snapshot(&sub_rest),
                "list" => backup::cmd_list(&sub_rest),
                "prune" => backup::cmd_prune(&sub_rest),
                "verify" => backup::cmd_verify(&sub_rest),
                "anchor" => backup::cmd_anchor(&sub_rest),
                "auto" => backup::cmd_auto(&sub_rest),
                "hook" => backup::cmd_hook(&sub_rest),
                "restore" => backup::cmd_restore(&sub_rest),
                _ => Err(format!(
                    "bad_args: backup 未知子命令 '{sub}'（snapshot|list|prune|verify|restore|anchor|auto|hook）"
                )
                .into()),
            }
        }
        "" | "help" | "--help" | "-h" => {
            // 机器可枚举（2026-10-20）：`md_tools help --json` → data.commands。
            // 人读路径**逐字节不变**（仍是 usage_text 全文走 out()）。
            if as_json {
                println!("{}", emit::ok("help", &commands_json()));
            } else {
                out(&usage_text());
            }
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
            return 2;
        }
    };
    if let Err(e) = r {
        let msg = e.to_string();
        let (code, exit) = classify(&msg);
        out(&format!("ERROR: {msg}"));
        if as_json {
            // envelope 的 message 去掉分类前缀（2026-09-30 CLI 审计 P2-1）：
            // 此前 build-ind/query-ind 的 message 带 "bad_args: "，与 strategy/pool 不一致。
            let clean = msg
                .strip_prefix("bad_args: ")
                .or_else(|| msg.strip_prefix("rejected: "))
                .or_else(|| msg.strip_prefix("no_data: "))
                .unwrap_or(&msg);
            println!("{}", emit::fail(&cmd, code, clean));
        }
        return exit as i32;
    }
    0
}

#[cfg(test)]
mod tests {
    /// 🔴 DEF-20261026-31（2026-10-27）：`ADATA_LAKE_ROOT` 的重定基必须**只在设了变量时**改路径。
    ///
    /// 变红方式（三条都能独立打红）：
    /// - 把 `rebase_root` 的 `root == paths::ROOT` 早返回删掉 ⇒ 第 1 条断言红（缺省不再逐位相同）；
    /// - 把 `replacen` 改成 `replace` ⇒ 第 3 条红（路径中段被误换）；
    /// - 把 `lake_spec_rt` 里的 `lake_root()` 改成 `ROOT` ⇒ `ADATA_LAKE_ROOT` 整条失效
    ///   （端到端的判据在 `_def31_verify.sh`：设空目录 ⇒ `biz_1min` 必须是 missing）。
    #[test]
    fn lake_root_rebases_only_when_env_differs() {
        // 1) 缺省（root == paths::ROOT）⇒ **原样返回**，一个字节都不许变
        //    ⚠️ 这里**不许**写带盘符的字面量 DSN（DEF-20261110-68 的 rg 会命中）⇒ 用 ROOT 拼。
        let root0 = super::paths::ROOT;
        let cat = format!("ducklake:sqlite:{root0}/ducklake/catalog.db");
        assert_eq!(super::rebase_root(&cat, root0), cat);
        let data = format!("{root0}/ducklake/data");
        assert_eq!(super::rebase_root(&data, root0), data);

        // 2) 设了根 ⇒ 两种形态都要换（catalog 带 `ducklake:sqlite:` 前缀，data 是裸路径）
        let root = "/data/lakes";
        assert_eq!(
            super::rebase_root(&cat, root),
            "ducklake:sqlite:/data/lakes/ducklake/catalog.db"
        );
        assert_eq!(super::rebase_root(&data, root), "/data/lakes/ducklake/data");

        // 3) 只换**第一处**（路径中段若恰好含同一串，不许被误伤）
        let odd = "E:/A-data/ducklake/E:/A-data/data";
        assert_eq!(
            super::rebase_root(odd, root),
            "/data/lakes/ducklake/E:/A-data/data"
        );
    }

    /// `lake_spec_rt` 必须**保留常量表的全部字段**（别名/legacy 不许丢），
    /// 否则 `db_mode()==legacy` 的回退会静默失效。
    #[test]
    fn lake_spec_rt_keeps_alias_and_legacy() {
        let s = super::lake_spec_rt("biz").expect("biz 必须在 LAKES 里");
        let c = super::lake_spec("biz").expect("biz 必须在 LAKES 里");
        assert_eq!(s.key, c.key);
        assert_eq!(s.alias, c.alias);
        assert_eq!(s.legacy.is_some(), c.legacy.is_some());
        // 未知库的错误文案必须与 lake_spec 逐字一致（调用方/用户都按那句话排错）
        let e_rt = super::lake_spec_rt("nope").unwrap_err().to_string();
        let e_c = super::lake_spec("nope").unwrap_err().to_string();
        assert_eq!(e_rt, e_c);
    }

    /// 🔴 DEF-20261110-68（2026-11-11）：`LAKES` 的 **目录名**必须与 Python 正本
    /// `scripts/v2/lakedb.py::LAKES` 逐项一致（两侧同源，谁单向改名都会立刻打架）。
    ///
    /// 变红方式：把任一项的 `dir` 改掉/写错（例如 `ducklake_crypto_v2` → `ducklake_crypto`）
    /// ⇒ 本测试 FAIL；这类漂移以前只能靠"跑起来发现库找不到"才发现。
    #[test]
    fn lake_dirs_match_python_lakedb() {
        let want = [
            ("biz", "ducklake"),
            ("fin", "ducklake_fin"),
            ("idx", "ducklake_idx"),
            ("pools", "ducklake_pools"),
            ("ind", "ducklake_ind"),
            ("crypto", "ducklake_crypto_v2"),
            ("bt", "ducklake_bt"),
            ("ann", "ducklake_ann"),
            ("rep", "ducklake_rep"),
            ("fut", "ducklake_fut"),
        ];
        assert_eq!(
            super::LAKES.len(),
            want.len(),
            "LAKES 条目数变了（新增/删除库必须同步 Python 侧 + 本测试）"
        );
        for (key, dir) in want {
            let l = super::lake_spec(key).expect("key 必须在 LAKES 里");
            assert_eq!(l.dir, dir, "{key} 的目录名与 Python lakedb.LAKES 不一致");
        }
    }

    /// 🔴 DEF-20261110-68（2026-11-11）：catalog/data 必须**从 lake 根现拼**，不许再有字面量。
    ///
    /// 变红方式：把 `LakeSpec::catalog()` 改回写死 `E:/A-data`（或让 `lake_spec_rt` 直接返回
    /// 常量）⇒ 设 `ADATA_LAKE_ROOT` 后本测试红（这正是容器里换根的唯一通路）。
    /// ⚠️ 环境变量是进程级的 ⇒ 用 `paths::resolve_root_with` 的纯函数路径断言（测试并行安全）。
    #[test]
    fn lake_catalog_and_data_follow_lake_root() {
        let spec = super::lake_spec("biz").expect("biz 必须在 LAKES 里");
        let lr = super::paths::lake_root();
        assert_eq!(
            spec.catalog(),
            format!("ducklake:sqlite:{lr}/ducklake/catalog.db")
        );
        assert_eq!(spec.data(), format!("{lr}/ducklake/data"));
        // 关键：DSN 里 lake 根只出现**一次** —— 出现两处说明有人把根写进了别的段（疑似字面量回归）
        let cat = spec.catalog();
        assert_eq!(
            cat.matches(&lr).count(),
            1,
            "DSN 里 lake 根出现了不止一次（疑似又写回了字面量）：{cat}"
        );
    }

    /// 🔴 DEF-20261110-68（2026-11-11）：**Rust 侧 DSN 字面量回归锁**（门禁「挂载硬编码收敛」
    /// 域只扫 Python，这一条补 Rust —— 改前 Rust 侧 15 处写死盘符，没有任何判据拦得住新增）。
    ///
    /// 口径与 acceptance 的 `rg -n "ducklake:sqlite:[A-Za-z]:" scripts apps crates` 同一件事：
    /// `.rs` 里出现「`ducklake:sqlite:` 紧跟盘符」= 写死路径 ⇒ FAIL。
    /// 变红方式：在任意 .rs 里加一行
    /// `let _d = "ducklake:sqlite:" + 盘符 + "/A-data/ducklake/catalog.db";` ⇒ 本测试立刻 FAIL。
    ///
    /// ⚠️ **扫描根 = 三个源码树**（`scripts` / `apps` / `crates`），与 acceptance 的 `rg` 同一分母。
    /// 2026-11-12（批3 合并收口）修：原来从仓根全树遍历 ⇒ 把 `工作区\` 里的**历史导出快照**
    /// （`_export*`/`_bak` 下收敛前的 `main.rs` 副本）和 `.agents\worktrees\` 的旧副本也扫进来，
    /// 63 条命中全部是过程产物、真实源码 0 条 ⇒ 判据假红。收窄到三个源码树**不是放宽**：
    /// 新增写死盘符仍必红（真源码就在这三棵树里），只是不再把"仓库快照"当源码判。
    #[test]
    fn no_hardcoded_ducklake_dsn_in_rust_sources() {
        // 拆开拼 needle：本测试源码自己不许命中
        let head = concat!("ducklake", ":", "sqlite", ":");
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..");
        let mut stack: Vec<std::path::PathBuf> = ["scripts", "apps", "crates"]
            .iter()
            .map(|d| root.join(d))
            .filter(|p| p.is_dir())
            .collect();
        let mut hits: Vec<String> = Vec::new();
        let mut scanned = 0usize;
        while let Some(d) = stack.pop() {
            let Ok(rd) = std::fs::read_dir(&d) else {
                continue;
            };
            for e in rd.flatten() {
                let p = e.path();
                if p.is_dir() {
                    let name = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
                    if matches!(name, "target" | ".git" | "node_modules" | "__pycache__") {
                        continue;
                    }
                    stack.push(p);
                    continue;
                }
                if p.extension().and_then(|s| s.to_str()) != Some("rs") {
                    continue;
                }
                let Ok(txt) = std::fs::read_to_string(&p) else {
                    continue;
                };
                scanned += 1;
                for (i, line) in txt.lines().enumerate() {
                    let Some(pos) = line.find(head) else { continue };
                    let rest = &line[pos + head.len()..];
                    let b = rest.as_bytes();
                    // 「紧跟盘符 + :」= 写死的绝对路径（`<lake 根>` 现拼的形态不会这样）
                    if b.len() >= 2 && b[0].is_ascii_alphabetic() && b[1] == b':' {
                        hits.push(format!("{}:{}", p.display(), i + 1));
                    }
                }
            }
        }
        assert!(scanned > 0, "一个 .rs 都没扫到 —— 扫描根算错了（{root:?}）");
        assert!(
            hits.is_empty(),
            "发现写死盘符的 DuckLake DSN（改走 paths::lake_root() / LakeSpec::catalog()）：{hits:#?}"
        );
    }

    /// 2026-09-27 修复回归锁定:入库口径必须排除「不可能值」——
    /// 任一价 <=0 或 vol<0 不得进业务层(事实层 101 行 low=0 曾透传污染 day_adj/ind_day)。
    /// 同时锁定 fact_valid 对账口径与入库 WHERE 一致,否则 dropped 可为负。
    #[test]
    fn adj_filter_excludes_impossible_values() {
        let sql = super::adj_select_sql("SRC", "FAC");
        for cond in [
            "m.open > 0",
            "m.high > 0",
            "m.low > 0",
            "m.close > 0",
            "m.vol >= 0",
        ] {
            assert!(sql.contains(cond), "adj_select_sql 缺条件 {cond}");
        }
    }

    /// 2026-10-20 CLI 建设轮：**usage 首行的子命令清单必须齐全**。
    ///
    /// 抓的是这次的真实事故：`kb` 有 8 个入口，却在 usage 首行漏了整整一个版本 ——
    /// 因为首行是手写字符串、分派臂是另一处（"声明与实现分两处写就会漂"）。
    /// 现在首行由 `SUBCOMMANDS` 派生，本测试钉住"表里每个都在首行里、且首行没有多余名字"。
    #[test]
    fn usage_lists_every_subcommand() {
        let first = super::usage_first_line();
        for (name, _) in super::SUBCOMMANDS {
            assert!(
                first.contains(name),
                "usage 首行缺子命令 {name}（加子命令要登记 SUBCOMMANDS）"
            );
        }
        // 反向：首行里的名字必须都在表里（防止删了表项而首行还留着旧名字）
        let inner = first
            .trim_start_matches("usage: md_tools <")
            .trim_end_matches("> [...]");
        for token in inner.split('|').map(|s| s.trim()) {
            assert!(
                super::SUBCOMMANDS.iter().any(|(n, _)| *n == token),
                "usage 首行出现了未登记的子命令 {token}（登记 SUBCOMMANDS 或删掉它）"
            );
        }
    }

    /// 🔴 **DEF-20261030-05（2026-11-01）：`--help` 的"声明"必须与源码/注册表同源**。
    ///
    /// 事故形态（本单第 1/2/3 条）：help 写「六 lake」「七个 lake 全部随 light 档」
    /// 「`--key …|bt|all`」，而源码是 **9 个在役 lake + bt 退役 + 业务层任何档都不进**。
    /// 照 help 干活的人会按"随 light 档"判恢复（= 恢复不出业务层）、按"六 lake"核锚点（= 漏检 4 个键）。
    ///
    /// 四条断言各自能独立变红：
    /// ① 占位符没被替换（渲染漏了 `replace`）;  ② 候选值不是从注册表派生的（写死会漏新 lake）;
    /// ③ 退役键 `bt` 又出现在 `--key` 候选里;  ④ 旧的"随 light 档"文案复活。
    #[test]
    fn usage_backup_and_lake_maintain_match_source_of_truth() {
        let u = super::usage_text();

        // ① 占位符必须全部替换（usage 正文里没有别的花括号；漏替换 = 读者看到 `{LAKE_KEYS}`）
        assert!(
            !u.contains('{') && !u.contains('}'),
            "usage 里有未替换的占位符（渲染时漏了 replace）"
        );

        // ② `--key` 候选值 = LAKES − 退役键 + all（逐键断言，加 lake 忘改文案会红在"派生"上，
        //    但派生本身已经不会漏 —— 这里钉的是"确实用了派生值"）
        let want = format!("lake-maintain [--key {}]", super::lake_keys_help());
        assert!(
            u.contains(&want),
            "usage 的 lake-maintain 候选值不是从 LAKES 派生的（期望包含 `{want}`）"
        );
        for k in super::lake_keys_in_service() {
            assert!(
                super::lake_keys_help().contains(k),
                "在役 lake `{k}` 没进 --key 候选值"
            );
        }
        // 2026-10-19 实测的四个"可用但未登记"键必须在列
        for k in ["crypto", "ann", "rep", "fut"] {
            assert!(
                u.contains(k) && super::lake_keys_help().contains(k),
                "在役 lake `{k}` 没出现在 --key 候选里"
            );
        }

        // ③ 退役键不许再当候选值（注册项仍留、分派仍可用 ⇒ 只是不进 help）
        for k in super::RETIRED_LAKE_KEYS {
            assert!(
                !super::lake_keys_help().split('|').any(|x| x == *k),
                "已退役的 lake `{k}` 仍被列进 --key 候选值（目录已删，列它=误导）"
            );
        }

        // ④ 备份口径：业务层不许写"随 light 档"，必须写"任何档都不进 + 恢复要重建"
        for stale in ["六 lake", "七个 lake", "随 light 档"] {
            assert!(
                !u.contains(stale),
                "usage 里出现了过期文案 `{stale}`（2026-10-17 起业务层任何档都不进）"
            );
        }
        assert!(
            u.contains("任何档都不进") && u.contains("恢复后必须重建业务层"),
            "usage 的备份段没写清『业务层不进档 ⇒ 恢复要重建』（照旧文案恢复会以为数据齐了）"
        );
        // ⑤ 锚点口径从 LAKES/ANCHOR_DIMS 派生（"六 lake 快照水位"已废）
        assert!(
            u.contains(&format!(
                "{} 个 lake 键的快照水位 / {} 维",
                crate::backup::anchor_lake_keys(),
                crate::backup::anchor_dims().len()
            )),
            "usage 的 anchor 段不是从 ANCHOR_DIMS/LAKE_DIRS 派生的"
        );
    }

    /// 🔴 **DEF-20261030-05 第 5 条：alpha 的两处 help 与源码 bad_args 一致**。
    ///
    /// - `runs prune --keep 0`：源码**显式拒绝**（rc=2，不静默清空），旧 help 写"不删任何东西"
    ///   ⇒ 读者以为"安全地空跑"，实际拿到 rc=2（或反之曾被当成 bug 报修）。
    /// - `bench --hold-n`：源码解析它并**改变组合定义**（进数据域指纹），旧 help 完全没列
    ///   ⇒ Agent 以为"没有这个开关"。
    /// 变红方式：把 help 文案改回旧句 / 删掉 `--hold-n` 行。
    #[test]
    fn usage_alpha_prune_and_bench_match_bad_args() {
        let u = super::usage_text();
        assert!(
            u.contains("--keep 0 显式拒绝"),
            "alpha runs prune 的 --keep 0 文案与源码 bad_args 不一致（源码 rc=2 拒跑）"
        );
        assert!(
            !u.contains("--keep 0 不删任何东西"),
            "旧文案『--keep 0 不删任何东西』复活（与 alpha.rs 的 bad_args 相反）"
        );
        assert!(
            u.contains("[--hold-n N]"),
            "alpha bench 的 --hold-n 没进 usage（alpha.rs 解析它且进数据域指纹）"
        );
    }

    /// `md_tools help --json` 的 data.commands 必须与 `SUBCOMMANDS` 一一对应
    /// （机器侧靠它枚举子命令；少一条就等于少一个可被 Agent 发现的入口）。
    #[test]
    fn help_json_lists_all_commands() {
        let v = super::commands_json();
        let rows = v["commands"].as_array().expect("commands 不是数组");
        assert_eq!(rows.len(), super::SUBCOMMANDS.len());
        assert_eq!(v["n"].as_u64().unwrap() as usize, super::SUBCOMMANDS.len());
        for (i, (name, _)) in super::SUBCOMMANDS.iter().enumerate() {
            assert_eq!(rows[i]["name"].as_str().unwrap(), *name);
            assert!(
                !rows[i]["summary"].as_str().unwrap().is_empty(),
                "{name} 缺说明"
            );
        }
    }
}
