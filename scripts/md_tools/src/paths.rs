//! 三层架构路径 **单一来源**（2026-10-17 迁移；与 Python 正本 `scripts\v2\路径.py` 同口径）。
//!
//! 分层与落盘位置（写死）
//! =====================
//! ```text
//! E:\A-data\            仓根 —— 代码 / 文档 / 技能 / 元数据 / **业务层 `ducklake*`** / 正文存档 / 日志
//! D:\A-data\raw         **原始层** —— 源返回的原样字节（`.gz`）。任何数据第一步只能落这里
//! D:\A-data\fact        **事实层** —— 从原始层初步清洗出来的 parquet（`1min`/`etf`/`xdxr`/财务…）
//! ```
//!
//! **为什么要有这个模块**：迁移前 Rust 侧各文件直接写死事实层字面量（`E:/A-data/parquet_v2/...`）
//! —— 每个消费点一个盘符耦合点，改盘必漏；**漏一处就是「读到别处的数据还一路绿灯」**
//! （本项目已经踩过两次同类：lake 视图 SQL 里残留 `F:/A-data` ⇒ 因子整日消失而门禁全绿；
//! 事实层命名 glob 写错 ⇒ 静默漏数据）。现在盘符只在**本文件**出现。
//!
//! ⚠️ 两条硬约束（各有测试把住）
//! =============================
//! 1. **与 Python 正本逐字一致** —— `scripts\v2\路径.py` 的 `_DEFAULT_RAW` / `_DEFAULT_FACT`
//!    必须与本文件的 `RAW_ROOT` / `FACT_ROOT` 相等（测试 `consts_match_python_source`），
//!    否则两个语言各读各的盘，且两边都自认为正确。
//! 2. **不许再引用 E 侧旧位置** —— 过渡期 `E:\A-data\parquet_v2\*` 是 junction（指 D 盘），
//!    **终态会被删掉**（老板令：做「断奶测试」证明代码真的指向 D）⇒ 任何运行时路径再引用它
//!    都会在删掉 junction 那一刻变成静默故障（测试 `no_e_side_fact_literal_in_sources`）。

/// 仓库根（代码 / 文档 / 业务层 `ducklake*` / 正文存档 / 日志）。
///
/// 业务层九个 lake **本次迁移不动**（DuckLake catalog 内硬绑绝对路径），Rust 侧现无仓根消费点
/// —— 保留此常量与 Python 正本 `路径.ROOT` 对齐；`allow(dead_code)` 只为不让 lint 门
/// （`build.py clippy` / `test` 带 `-D warnings`）因一个刻意保留的常量变红。
#[allow(dead_code)]
pub const ROOT: &str = "E:/A-data";

/// **原始层**：源返回的原样字节（`scripts\v2\原始层.py` 落盘的 `.gz`；`gunzip` 后严格等于源字节）。
///
/// 旧位置 `E:/A-data/parquet_v2/raw`（过渡期 junction → `D:\A-data\raw`）。
/// 现消费点 = `backup.rs` 的 raw 档（多源备份改造中）+ 本模块测试。
#[allow(dead_code)]
pub const RAW_ROOT: &str = "D:/A-data/raw";

/// **事实层**：初步清洗后的 parquet（`1min` / `etf` / `xdxr` / 财务九表 / `index_day` …）。
///
/// 旧位置 `E:/A-data/parquet_v2/*`（过渡期 junction → `D:\A-data\fact\*`）。
/// 消费点 = `main.rs`（build-biz / archive-month 缺省 `--raw`、`--fac`）、
/// `status.rs`（事实层切片 + 中段缺日对账）、`alpha_panel.rs`（ETF 日线面板）。
pub const FACT_ROOT: &str = "D:/A-data/fact";

// ─────────────────────────────────────────────────────────────────────────────
// 运行时覆盖（2026-10-23 实盘容器化）：**同一份二进制，Windows 本机与 Linux 容器都读对位置**
//
// 起因：实盘系统要跑在腾讯云 Linux 服务器上，那里没有 D:/E: 盘，事实层挂在 `/data/fact`。
// 只改常量不行 —— 本机（回测/日更）与容器（Linux）用的必须是**同一个编译产物**，否则
// 「回测在这台、实盘在那台」又变成两套口径。
//
// 语义与 Python 正本 `scripts\v2\路径.py` 的 `ADATA_ROOT` / `ADATA_RAW_ROOT` /
// `ADATA_FACT_ROOT` **完全一致**（那三个变量本来就存在，本函数只是让 Rust 侧也认它们）：
//   · 未设 / 设成空串 ⇒ 用编译期常量（**Windows 行为逐位不变**）
//   · 设了 ⇒ 用它（去掉尾部分隔符，拼接不产生双斜杠）
//
// ⚠️ 刻意**不做** Python 侧的「设了但目录不存在 ⇒ 抛错」检查：调用点分布在 `status`
//    （只读面板，缺目录要降级显示而不是崩）与 `build-biz`（`--raw` 的缺省值，用户可显式
//    覆盖）—— 抛错会把「看一眼状态」变成硬失败。目录存在性由各自 `is_dir()` 分支与门禁判据管。
// ─────────────────────────────────────────────────────────────────────────────

/// **运行时**事实层根：`ADATA_FACT_ROOT` 优先，缺省 = [`FACT_ROOT`]。
pub fn fact_root() -> String {
    resolve_root("ADATA_FACT_ROOT", FACT_ROOT)
}

/// **运行时**原始层根：`ADATA_RAW_ROOT` 优先，缺省 = [`RAW_ROOT`]。
#[allow(dead_code)]
pub fn raw_root() -> String {
    resolve_root("ADATA_RAW_ROOT", RAW_ROOT)
}

/// **运行时**仓根：`ADATA_ROOT` 优先，缺省 = [`ROOT`]。
#[allow(dead_code)]
pub fn repo_root() -> String {
    resolve_root("ADATA_ROOT", ROOT)
}

/// **运行时** lake 根：`ADATA_LAKE_ROOT` 优先，缺省 = [`ROOT`]。
///
/// 与 Python 正本 `scripts\v2\lakedb.py::LAKE_ROOT` **同变量名、同语义**
/// （容器里代码在镜像 `/opt/adata`、数据挂在卷 `/data/lakes` ⇒ 两者必须能分开）。
/// 🔴 2026-10-27（DEF-20261026-31）：此前 Rust 侧**根本没有**这个解析器 ⇒ `md_tools status`
/// 在 `ADATA_LAKE_ROOT=<空目录>` 下仍读 `E:` 真库（Python 侧却 fail-closed）——
/// 同一变量两侧行为相反，是最难查的那种不一致。调用点见 `main.rs::lake_spec_rt`。
#[allow(dead_code)]
pub fn lake_root() -> String {
    resolve_root("ADATA_LAKE_ROOT", ROOT)
}

/// 环境变量解析（**纯函数**：getter 注入 ⇒ 测试不碰进程全局环境，避免测试并行竞态）。
fn resolve_root_with(key: &str, default: &str, get: impl Fn(&str) -> Option<String>) -> String {
    match get(key) {
        Some(v) => {
            let t = v.trim();
            if t.is_empty() {
                default.to_string()
            } else {
                t.trim_end_matches(['/', '\\']).to_string()
            }
        }
        None => default.to_string(),
    }
}

fn resolve_root(key: &str, default: &str) -> String {
    resolve_root_with(key, default, |k| std::env::var(k).ok())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 运行时覆盖：未设 / 空串 ⇒ 常量；设了 ⇒ 去尾分隔符后生效。
    /// 用纯函数 + 假 getter ⇒ 不动进程环境（测试并行安全）。
    #[test]
    fn env_override_resolves_or_falls_back() {
        let d = "D:/A-data/fact";
        assert_eq!(resolve_root_with("ADATA_FACT_ROOT", d, |_| None), d);
        assert_eq!(
            resolve_root_with("ADATA_FACT_ROOT", d, |_| Some(String::new())),
            d
        );
        assert_eq!(
            resolve_root_with("ADATA_FACT_ROOT", d, |_| Some("   ".into())),
            d
        );
        assert_eq!(
            resolve_root_with("ADATA_FACT_ROOT", d, |_| Some("/data/fact/".into())),
            "/data/fact",
            "必须去掉尾斜杠（拼接会出双斜杠）"
        );
        assert_eq!(
            resolve_root_with("ADATA_FACT_ROOT", d, |_| Some(" /data/fact ".into())),
            "/data/fact",
            "必须 trim 空白"
        );
        // 真实环境未设时 = 常量（Windows 本机口径，逐位不变）
        if std::env::var("ADATA_FACT_ROOT").is_err() {
            assert_eq!(fact_root(), FACT_ROOT);
        }
    }

    /// 常量值 = 迁移口径的写死值。**改这里 = 改盘**，必须同时改 Python 正本（见下一个测试）。
    #[test]
    fn consts_are_the_migrated_d_drive_paths() {
        assert_eq!(FACT_ROOT, "D:/A-data/fact");
        assert_eq!(RAW_ROOT, "D:/A-data/raw");
        assert_eq!(ROOT, "E:/A-data");
        // 拼接口径：消费点一律 `format!("{FACT_ROOT}/1min")` ⇒ 常量不得带尾斜杠
        for (name, v) in [
            ("ROOT", ROOT),
            ("RAW_ROOT", RAW_ROOT),
            ("FACT_ROOT", FACT_ROOT),
        ] {
            assert!(!v.ends_with('/'), "{name} 不得带尾斜杠（拼接会出双斜杠）");
        }
        assert_eq!(format!("{FACT_ROOT}/1min"), "D:/A-data/fact/1min");
        assert_eq!(format!("{RAW_ROOT}/raw"), "D:/A-data/raw/raw"); // 原始层不在事实层之下
    }

    /// **跨语言对拍**：Rust 与 Python 两侧的层根常量必须逐字一致
    /// （「单一来源」在两个语言里各有一份正本 ⇒ 漂移了就是两边读不同盘）。
    #[test]
    fn consts_match_python_source() {
        let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scripts/v2/路径.py");
        let src = std::fs::read_to_string(&p)
            .unwrap_or_else(|e| panic!("读不到 Python 正本 {}：{e}", p.display()));
        assert_eq!(
            py_raw_string(&src, "_DEFAULT_RAW"),
            RAW_ROOT.replace('/', "\\"),
            "原始层根与 scripts\\v2\\路径.py 的 _DEFAULT_RAW 不一致"
        );
        assert_eq!(
            py_raw_string(&src, "_DEFAULT_FACT"),
            FACT_ROOT.replace('/', "\\"),
            "事实层根与 scripts\\v2\\路径.py 的 _DEFAULT_FACT 不一致"
        );
    }

    /// **断奶判据**：源码里不许再出现 E 侧事实层/原始层的**绝对路径字面量**。
    ///
    /// 为什么必须有：过渡期 `E:\A-data\parquet_v2` 是 junction ⇒ 漏改的代码照样跑对，
    /// 等 junction 一删就变成"读不到/读到别处"，而这类故障在本项目的既往形态是**静默的**
    /// （路径判据缺失时门禁全绿）。本测试是那次「断奶」能被机械证明的那一半。
    ///
    /// 跳过两类文件，各自理由写明（都不改变判据强度，只避免与本判据自身打架）：
    /// · `backup.rs` —— 写权归开发模式 Lead（多源备份改造中），其事实层引用走
    ///   `SRC_ROOT` + 相对名拼接，不在本判据口径内，单独复核；
    /// · `paths.rs`（本文件）—— 声明遗留形态（`LEGACY` 前缀）的那个模块，避免自指。
    #[test]
    fn no_e_side_fact_literal_in_sources() {
        // 三种写法：普通字符串 `"E:/A-data/parquet_v2` / 转义串 `"E:\\A-data\\parquet_v2`
        // / raw 串 `r"E:\A-data\parquet_v2`
        let pats = [
            format!("\"E:/A-data/{}", "parquet_v2"),
            format!("\"E:\\\\A-data\\\\{}", "parquet_v2"),
            format!("r\"E:\\A-data\\{}", "parquet_v2"),
        ];
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let mut scanned = 0usize;
        let mut hit: Vec<String> = Vec::new();
        for rel in ["scripts/md_tools/src", "apps/strategy_rs/src"] {
            let dir = root.join(rel);
            let rd = std::fs::read_dir(&dir)
                .unwrap_or_else(|e| panic!("读不到源码目录 {}：{e}", dir.display()));
            for e in rd.flatten() {
                let p = e.path();
                if p.extension().and_then(|x| x.to_str()) != Some("rs") {
                    continue;
                }
                let name = p
                    .file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_string();
                if name == "backup.rs" || name == "paths.rs" {
                    continue;
                }
                let src = std::fs::read_to_string(&p)
                    .unwrap_or_else(|e| panic!("读不到 {}：{e}", p.display()));
                scanned += 1;
                for (i, line) in src.lines().enumerate() {
                    if pats.iter().any(|pat| line.contains(pat.as_str())) {
                        hit.push(format!("{rel}/{name}:{}: {}", i + 1, line.trim()));
                    }
                }
            }
        }
        // 防「扫描口径静默失效」（目录改名/清空 ⇒ 0 文件也算过 = 假绿）
        assert!(
            scanned >= 20,
            "只扫到 {scanned} 个 .rs —— 扫描口径失效（期望 ≥20，含 md_tools/src 与 strategy_rs/src）"
        );
        assert!(
            hit.is_empty(),
            "源码里仍有 E 侧事实层/原始层绝对路径字面量（junction 一删即静默故障）:\n{}",
            hit.join("\n")
        );
    }

    /// 取 Python 正本里 `NAME = r"..."` 的值（只认这一种写法；改写法即测试报错，fail-closed）。
    fn py_raw_string(src: &str, name: &str) -> String {
        let prefix = format!("{name} = r\"");
        src.lines()
            .find_map(|l| l.trim().strip_prefix(prefix.as_str()))
            .and_then(|rest| rest.strip_suffix('"'))
            .unwrap_or_else(|| {
                panic!("scripts\\v2\\路径.py 里找不到 `{name} = r\"...\"`（正本改写法了？请同步本测试）")
            })
            .to_string()
    }
}
