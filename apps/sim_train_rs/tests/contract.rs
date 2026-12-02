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

/// 把字符串里 **fixture 段** 之前的一切前缀统一成 `<FIXTURE>`。
///
/// 为什么（2026-12-02，worktree 并行 MVP-2）：golden 里内嵌的是**生成机**的绝对路径
/// （`E:\A-data\apps\sim_train_rs\tests\fixtures\data\journal.jsonl`），
/// 在 `E:\A-data-wt\<lane>` 下必红 —— 那是**假红，不是回归**（实测两侧除仓根前缀外逐字节相同）。
///
/// 锚点 = 「`tests/fixtures/` 这段的起点」：与仓根无关、与分隔符无关（先统一成 `/` 再找）。
/// 只在**测试侧**归一 —— 生产输出不动（给人看的路径仍是真的绝对路径）。
fn scrub_str(s: &str) -> Option<String> {
    let fwd = s.replace('\\', "/");
    let i = fwd.find("tests/fixtures/")?;
    Some(format!("<FIXTURE>/{}", &fwd[i..]))
}

fn scrub(v: &mut serde_json::Value) {
    match v {
        serde_json::Value::String(s) => {
            if let Some(n) = scrub_str(s) {
                *s = n;
            }
        }
        serde_json::Value::Array(a) => a.iter_mut().for_each(scrub),
        serde_json::Value::Object(m) => m.values_mut().for_each(scrub),
        _ => {}
    }
}

fn canonical_scrubbed(s: &str) -> String {
    let mut v: serde_json::Value = serde_json::from_str(s).expect("JSON parse");
    scrub(&mut v);
    v.to_string()
}

fn assert_match(args: &[&str], expect_file: &str) {
    let got = canonical_scrubbed(&canonical_from_stdout(args));
    let exp = canonical_scrubbed(&canonical_expect(expect_file));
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
