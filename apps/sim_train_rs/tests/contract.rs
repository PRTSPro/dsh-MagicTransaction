//! 批次 1 命令契约互验：冻结 fixture 上 spawn 真实二进制，canonical JSON 比对
//! （两侧同经 serde_json 序列化 —— Map=BTreeMap 字母序规避 key 顺序差异，数值 ryu 往返无损）。
use std::process::Command;

fn canonical_from_stdout(args: &[&str]) -> String {
    let bin = env!("CARGO_BIN_EXE_sim_train");
    let dir = env!("CARGO_MANIFEST_DIR");
    let out = Command::new(bin)
        .env("SIM_TRAIN_DATA", format!("{dir}/tests/fixtures/data"))
        .env("ADATA_LOG", "0") // 夹具 run 不进生产账本（2026-10-12）
        .args(args)
        .output()
        .expect("spawn sim_train");
    assert!(
        out.status.success(),
        "exit {:?}, stderr: {}",
        out.status.code(),
        String::from_utf8_lossy(&out.stderr)
    );
    let got = std::str::from_utf8(&out.stdout).expect("stdout utf-8");
    let v: serde_json::Value = serde_json::from_str(got).expect("stdout JSON parse");
    v.to_string()
}

fn canonical_expect(file: &str) -> String {
    let dir = env!("CARGO_MANIFEST_DIR");
    let text = std::fs::read_to_string(format!("{dir}/tests/fixtures/expect/{file}"))
        .expect("read expect");
    let v: serde_json::Value = serde_json::from_str(&text).expect("expect JSON parse");
    v.to_string()
}

fn assert_match(args: &[&str], expect_file: &str) {
    let got = canonical_from_stdout(args);
    let exp = canonical_expect(expect_file);
    assert_eq!(
        got, exp,
        "
--- got ---
{got}
--- expect ---
{exp}
"
    );
}

#[test]
fn journal_matches_python_fixture() {
    assert_match(&["journal", "--json"], "journal.json");
}

#[test]
fn status_matches_python_fixture() {
    assert_match(
        &["status", "--json", "--name", "smoke_sus_off"],
        "status.json",
    );
}

#[test]
fn report_matches_python_fixture() {
    assert_match(&["report", "--json", "--name", "smoke"], "report.json");
}

#[test]
fn curve_matches_python_fixture() {
    assert_match(
        &[
            "curve",
            "--json",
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
        "curve.json",
    );
}
