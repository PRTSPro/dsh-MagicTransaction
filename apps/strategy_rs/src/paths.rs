//! 事实层路径 **单一来源**（本 crate；2026-10-17 迁移）。
//!
//! 口径与两份正本逐字一致：Python `scripts\v2\路径.py`（`_DEFAULT_FACT`）、
//! Rust `scripts\md_tools\src\paths.rs`（`FACT_ROOT`）——
//! **事实层 = `D:\A-data\fact`**（2026-10-17 前在 `E:\A-data\parquet_v2\*`，
//! 过渡期是 junction，**终态会删**）。
//!
//! ⚠️ **为什么本 crate 要自带一份**：`strategy_rs` 与 `md_tools` 是两个独立编译单元的
//! binary crate，没有共享库可放常量（真正跨 crate 的唯一来源得放进 `crates\sim_core`，
//! 那是本次迁移范围之外的改动）⇒ 这里是一份**只读副本**，并由测试
//! `fact_root_matches_md_tools` 与 md_tools 正本对拍：**漂移即判红**，不靠人记得。

/// 除权除息事件表目录（事实层）：`scripts\v2\落地\复权因子xdxr.py` 的落盘位置。
///
/// 消费点 = `ca::DEFAULT_DIR`（`strategy backtest` 的 `--xdxr` 缺省值）。A 股回测**总是**吃它
/// —— Python 管线只在 ETF 路径才显式传 `--xdxr`。
/// 🔴 事件表缺失在引擎里是**静默降级为「无事件」**（`ca.rs` 顶部守门 2）⇒ 路径写错不报错，
/// 只让除权日持仓凭空跳空（拆分/分红日市值腰斩而回测照跑）。这个值必须与事实层实际位置逐字一致。
pub const FACT_XDXR_DIR: &str = "D:/A-data/fact/xdxr";

/// **运行时**事件表目录：`ADATA_FACT_ROOT` 优先（Linux 容器/服务器上事实层不在 D 盘），
/// 缺省 = [`FACT_XDXR_DIR`]。语义与 Python 正本 `scripts\v2\路径.py` 的
/// `ADATA_FACT_ROOT` 一致（那变量本来就存在，本函数只是让 Rust 侧也认）。
///
/// 为什么要运行时可配（2026-10-23 实盘容器化）：容器里事实层挂在 `/data/fact`，
/// 而**同一份二进制**仍要在 Windows 本机跑回测（不设环境变量 ⇒ 行为逐位不变）。
pub fn default_xdxr_dir() -> String {
    match std::env::var("ADATA_FACT_ROOT") {
        Ok(v) => {
            let t = v.trim();
            if t.is_empty() {
                FACT_XDXR_DIR.to_string()
            } else {
                format!("{}/xdxr", t.trim_end_matches(['/', '\\']))
            }
        }
        Err(_) => FACT_XDXR_DIR.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 运行时覆盖：env 未设 ⇒ 常量（Windows 口径不变）；设了 ⇒ `<env>/xdxr` 且无重复斜杠。
    /// 用纯逻辑分支而非改进程环境（测试并行安全）：这里直接验证两条分支的等价实现。
    #[test]
    fn default_xdxr_dir_env_semantics() {
        fn resolve(env: Option<&str>) -> String {
            match env {
                Some(v) => {
                    let t = v.trim();
                    if t.is_empty() {
                        FACT_XDXR_DIR.to_string()
                    } else {
                        format!("{}/xdxr", t.trim_end_matches(['/', '\\']))
                    }
                }
                None => FACT_XDXR_DIR.to_string(),
            }
        }
        assert_eq!(resolve(None), "D:/A-data/fact/xdxr");
        assert_eq!(resolve(Some("")), "D:/A-data/fact/xdxr");
        assert_eq!(resolve(Some("   ")), "D:/A-data/fact/xdxr");
        assert_eq!(resolve(Some("/data/fact")), "/data/fact/xdxr");
        assert_eq!(resolve(Some("/data/fact/")), "/data/fact/xdxr");
        // 真实路径：未设环境变量时必须等于常量
        if std::env::var("ADATA_FACT_ROOT").is_err() {
            assert_eq!(default_xdxr_dir(), FACT_XDXR_DIR);
        }
    }

    /// **跨 crate 对拍**：md_tools 正本 `paths.rs` 的 `FACT_ROOT` + `/xdxr` 必须等于本常量。
    #[test]
    fn fact_root_matches_md_tools() {
        let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../scripts/md_tools/src/paths.rs");
        let src = std::fs::read_to_string(&p)
            .unwrap_or_else(|e| panic!("读不到 md_tools 正本 {}：{e}", p.display()));
        let fact_root = src
            .lines()
            .find_map(|l| l.trim().strip_prefix("pub const FACT_ROOT: &str = \""))
            .and_then(|rest| rest.strip_suffix("\";"))
            .unwrap_or_else(|| {
                panic!("md_tools/src/paths.rs 里找不到 `pub const FACT_ROOT: &str = \"...\";`（正本改写法了？）")
            });
        assert_eq!(
            FACT_XDXR_DIR,
            format!("{fact_root}/xdxr"),
            "strategy_rs 的 xdxr 目录与 md_tools::paths::FACT_ROOT 不一致（迁移漂移）"
        );
    }

    /// `strategy --help` 印的缺省路径必须与常量同源。
    ///
    /// 帮助文本是 `const USAGE`（Rust 里 const 之间不能拼字符串）⇒ 只能各写一次，
    /// 那就**用测试钉死**：改盘符只改本文件常量时，这条会红并指出帮助文本没跟上。
    #[test]
    fn usage_text_matches_default_dir() {
        let want = FACT_XDXR_DIR.replace('/', "\\");
        assert!(
            crate::USAGE.contains(&want),
            "strategy --help 里印的缺省 xdxr 路径与 paths::FACT_XDXR_DIR 不一致（应为 {want}）"
        );
    }

    /// 事实层目录**真的在盘上**（终态 = 不依赖 E 侧 junction 也能跑）。
    #[test]
    fn xdxr_dir_exists_on_d_drive() {
        assert!(FACT_XDXR_DIR.starts_with("D:/"), "事实层必须在 D 盘");
        let d = std::path::Path::new(FACT_XDXR_DIR);
        assert!(d.is_dir(), "事实层 xdxr 目录不存在：{}", d.display());
    }
}
