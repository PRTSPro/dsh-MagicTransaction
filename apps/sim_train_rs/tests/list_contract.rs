//! list 命令契约互验 —— 冻结 fixture 上 spawn 真实二进制，与 Python 生成的
//! expect/list.json 做 canonical JSON 比对（两侧同经 serde_json 序列化，
//! Map=BTreeMap 字母序，规避 key 顺序差异；数值经 ryu 往返无损）。
use std::process::Command;

#[test]
fn list_matches_python_fixture() {
    let bin = env!("CARGO_BIN_EXE_sim_train");
    let dir = env!("CARGO_MANIFEST_DIR");
    let data = format!("{dir}/tests/fixtures/data");
    let expect_path = format!("{dir}/tests/fixtures/expect/list.json");

    let out = Command::new(bin)
        .env("SIM_TRAIN_DATA", &data)
        .args(["list", "--json"])
        .output()
        .expect("spawn sim_train");
    assert!(
        out.status.success(),
        "exit != 0: {:?}
stderr: {}",
        out.status.code(),
        String::from_utf8_lossy(&out.stderr)
    );

    let got = std::str::from_utf8(&out.stdout).expect("stdout utf-8");
    let expect = std::fs::read_to_string(&expect_path).expect("read expect");
    let v_got: serde_json::Value = serde_json::from_str(got).expect("stdout JSON parse");
    let v_exp: serde_json::Value = serde_json::from_str(&expect).expect("expect JSON parse");
    assert_eq!(
        v_got.to_string(),
        v_exp.to_string(),
        "
--- got ---
{got}
--- expect ---
{expect}
"
    );
}
