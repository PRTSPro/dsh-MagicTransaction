//! 人读视图契约互验（批次 3）：非 tty（无色）下 Python vs Rust 输出逐字节比对。
//! 时间戳归一：双方输出中的 ISO 时间 -> 与 golden 同规则抹除（结算时间等动态字段）。
use serde_json::Value;
use std::path::PathBuf;
use std::process::Command;

fn fixtures() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

/// 归一 ISO 时间戳 -> <TS>（与 gen_write_cases.TS_RE 同规则）
fn normalize_ts(s: &str) -> String {
    let s: String = s.chars().filter(|c| (*c as u32) != 13).collect();
    let b = s.as_bytes();
    let mut out = String::with_capacity(s.len());
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        // 找 dddd-dd-ddThh:mm:ss 起点：4 位数字 + '-'
        if i + 19 <= bytes.len()
            && (0..4).all(|k| bytes[i + k].is_ascii_digit())
            && bytes[i + 4] == b'-'
            && bytes[i + 7] == b'-'
            && bytes[i + 10] == b'T'
            && bytes[i + 13] == b':'
            && bytes[i + 16] == b':'
            && (5..7).all(|k| bytes[i + k].is_ascii_digit())
            && (8..10).all(|k| bytes[i + k].is_ascii_digit())
            && (11..13).all(|k| bytes[i + k].is_ascii_digit())
            && (14..16).all(|k| bytes[i + k].is_ascii_digit())
            && (17..19).all(|k| bytes[i + k].is_ascii_digit())
        {
            out.push_str("<TS>");
            i += 19;
            continue;
        }
        let ch_len = {
            let c = s[i..].chars().next().unwrap();
            c.len_utf8()
        };
        out.push_str(&s[i..i + ch_len]);
        i += ch_len;
    }
    let _ = b;
    // 2026-12-02（worktree 并行 MVP-2）：把「本仓根 / 数据根」的绝对路径统一成 `<REPO>`。
    // golden 里内嵌的是**生成机**的路径（`E:\A-data\apps\...`），在 `E:\A-data-wt\<lane>`
    // 下必红 —— 假红，不是回归。只在测试侧归一，生产输出不动（给人看的仍是真的绝对路径）。
    let mut out2 = out;
    for base in [code_root(), data_root()] {
        if base.is_empty() {
            continue;
        }
        for v in [base.clone(), base.replace('/', "\\")] {
            if !v.is_empty() {
                out2 = out2.replace(&v, "<REPO>");
            }
        }
    }
    out2
}

/// 代码根（本仓）：`<repo>/apps/sim_train_rs` 往上两级。
fn code_root() -> String {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(|p| p.parent())
        .map(|p| p.to_string_lossy().to_string())
        .unwrap_or_default()
}

/// 数据根：`ADATA_ROOT` 优先，缺省 = 本 checkout 的仓根（`apps/sim_train_rs` 上两级）。
///
/// 与 Python `scripts\v2\路径.py::ROOT` 同语义，但**不写盘符字面量** ——
/// 门禁「跨盘一致性」D1：新文件带路径字面量会判红（2026-12-02 合并后实测 1 处 L77）。
fn data_root() -> String {
    std::env::var("ADATA_ROOT")
        .ok()
        .filter(|v| !v.trim().is_empty())
        .map(|v| v.trim().trim_end_matches(['/', '\\']).to_string())
        .unwrap_or_else(|| {
            let manifest = std::path::Path::new(env!("CARGO_MANIFEST_DIR"));
            let root = manifest
                .ancestors()
                .nth(2)
                .expect("仓根不存在（apps/sim_train_rs 上两级）");
            root.to_string_lossy().replace('\\', "/")
        })
}

fn run_human(args: &[&str], work: Option<&PathBuf>) -> String {
    let bin = env!("CARGO_BIN_EXE_sim_train");
    let mut cmd = Command::new(bin);
    if let Some(w) = work {
        cmd.env("SIM_TRAIN_DATA", w);
    } else {
        cmd.env("SIM_TRAIN_DATA", fixtures().join("data"));
    }
    // 统一日志（2026-10-12）：夹具跑出来的 run **不写生产账本**（logs\）—— 与 journal 的
    // 「夹具目录一律不记账」同一原则；本套件只比对人读文本，不需要账本。
    cmd.env("ADATA_LOG", "0");
    let out = cmd.args(args).output().expect("spawn sim_train");
    assert!(
        out.status.success(),
        "exit {:?} for {args:?} stderr: {}",
        out.status.code(),
        String::from_utf8_lossy(&out.stderr)
    );
    let mut buf = String::new();
    buf.push_str(&String::from_utf8_lossy(&out.stdout));
    buf.push_str(&String::from_utf8_lossy(&out.stderr));
    normalize_ts(&buf)
}

fn assert_read_human(name: &str, args: &[&str]) {
    let got = run_human(args, None);
    let exp_raw = std::fs::read_to_string(fixtures().join("expect").join(format!("{name}.human")))
        .expect("read human golden");
    let exp = normalize_ts(&exp_raw);
    assert_eq!(
        got, exp,
        "[human:{name}] text diff
--- got ---
{got}
--- exp ---
{exp}"
    );
}

#[test]
fn human_list() {
    assert_read_human("list", &["list"]);
}

#[test]
fn human_journal() {
    assert_read_human("journal", &["journal"]);
}

#[test]
fn human_status() {
    assert_read_human("status", &["status", "--name", "smoke_sus_off"]);
}

#[test]
fn human_report() {
    assert_read_human("report", &["report", "--name", "smoke"]);
}

#[test]
fn human_curve() {
    assert_read_human(
        "curve",
        &[
            "curve",
            "-c",
            "601138.SH,601398.SH",
            "-f",
            "day",
            "-s",
            "20260101",
            "-e",
            "20260921",
            "--smooth",
            "5",
        ],
    );
}

/// 写命令人读链（隔离 work/<case>_h，args.txt 逐条去 --json）
fn run_write_human(case: &str) {
    let fx = fixtures();
    let seed = fx.join("seed");
    let work = fx.join("work").join(format!("{case}_h"));
    let _ = std::fs::remove_dir_all(&work);
    copy_dir(&seed, &work);
    let args_txt = std::fs::read_to_string(fx.join("cases").join(case).join("args.txt"))
        .expect("read args.txt");
    let bin = env!("CARGO_BIN_EXE_sim_train");
    let mut buf = String::new();
    for line in args_txt.lines().filter(|l| !l.trim().is_empty()) {
        let argv: Vec<&str> = line.split_whitespace().filter(|a| *a != "--json").collect();
        let out = Command::new(bin)
            .env("SIM_TRAIN_DATA", &work)
            .env("ADATA_LOG", "0") // 夹具 run 不进生产账本（同上）
            .args(&argv)
            .output()
            .expect("spawn");
        assert!(
            out.status.success(),
            "[{case}] exit {:?} for {line}",
            out.status.code()
        );
        buf.push_str(&String::from_utf8_lossy(&out.stdout));
        buf.push_str(&String::from_utf8_lossy(&out.stderr));
    }
    let got = normalize_ts(&buf);
    let exp_raw = std::fs::read_to_string(fx.join("cases").join(case).join("stdout.human.golden"))
        .expect("read human golden");
    let exp = normalize_ts(&exp_raw);
    assert_eq!(
        got, exp,
        "[human:{case}] text diff
--- got ---
{got}
--- exp ---
{exp}"
    );
}

fn copy_dir(src: &std::path::Path, dst: &std::path::Path) {
    std::fs::create_dir_all(dst).expect("mkdir");
    for e in std::fs::read_dir(src).expect("read seed") {
        let e = e.expect("entry");
        let to = dst.join(e.file_name());
        if e.file_type().expect("ft").is_dir() {
            copy_dir(&e.path(), &to);
        } else {
            std::fs::copy(e.path(), &to).expect("copy");
        }
    }
}

#[test]
fn human_rm() {
    run_write_human("rm");
}

#[test]
fn human_new() {
    run_write_human("new");
}

#[test]
fn human_next() {
    run_write_human("next");
}

#[test]
fn human_trade() {
    run_write_human("trade");
}

#[test]
fn human_replay() {
    run_write_human("replay");
}

/// watch 超时行为：1s 无事件 -> envelope ok:false code=timeout、退出码 2
#[test]
fn watch_timeout_exits_2() {
    let fx = fixtures();
    let work = fx.join("work").join("watch_to");
    let _ = std::fs::remove_dir_all(&work);
    copy_dir(&fx.join("seed"), &work);
    let bin = env!("CARGO_BIN_EXE_sim_train");
    let out = Command::new(bin)
        .env("SIM_TRAIN_DATA", &work)
        .env("ADATA_LOG", "0") // 夹具 run 不进生产账本（同上）
        .args([
            "watch",
            "--once",
            "--timeout",
            "1",
            "--actor",
            "nobody",
            "--json",
            "--cursor",
            "wt",
        ])
        .output()
        .expect("spawn");
    assert_eq!(out.status.code(), Some(2), "watch timeout exit code");
    let v: Value = serde_json::from_slice(&out.stdout).expect("timeout envelope json");
    assert_eq!(v["ok"], Value::Bool(false));
    assert_eq!(v["error"]["code"], Value::String("timeout".into()));
}
