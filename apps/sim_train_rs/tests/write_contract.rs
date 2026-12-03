//! 批次 2 写命令状态迁移互验 v2：seed -> 按 args.txt 顺序执行命令链 ->
//! 归一比对 stdout 数组 + 终态文件集（对齐 gen_write_cases.py 同名流程）。
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::process::Command;

const TIME_KEYS: [&str; 4] = ["updated_at", "created_at", "finished_at", "ts"];

fn fixtures() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

fn norm(v: &mut Value) {
    match v {
        Value::Object(map) => {
            for (k, val) in map.iter_mut() {
                if TIME_KEYS.contains(&k.as_str()) {
                    *val = Value::String(String::new());
                } else if k == "waited_s" {
                    *val = json!(0.0);
                } else {
                    norm(val);
                }
            }
        }
        Value::Array(arr) => {
            for x in arr.iter_mut() {
                norm(x);
            }
        }
        _ => {}
    }
}

/// 把 fixture 目录之前的绝对前缀统一成 `<FIXTURE>`（2026-12-02，worktree 并行 MVP-2）。
///
/// 值级归一 = **与仓根、与分隔符（`\\` `/`）都无关**：golden 内嵌生成机路径
/// `E:\\A-data\\apps\\...`，在 `E:\\A-data-wt\\<lane>` 下必红 —— 假红，不是回归。
/// 只在测试侧归一，生产输出不动。
fn scrub_str(s: &str) -> Option<String> {
    let fwd = s.replace('\\', "/");
    let i = fwd.find("tests/fixtures/")?;
    Some(format!("<FIXTURE>/{}", &fwd[i..]))
}

fn scrub(v: &mut Value) {
    match v {
        Value::String(s) => {
            if let Some(n) = scrub_str(s) {
                *s = n;
            }
        }
        Value::Array(a) => a.iter_mut().for_each(scrub),
        Value::Object(m) => m.values_mut().for_each(scrub),
        _ => {}
    }
}

fn canon(v: Value) -> String {
    let mut v = v;
    norm(&mut v);
    v.to_string()
}

fn copy_dir(src: &Path, dst: &Path) {
    std::fs::create_dir_all(dst).expect("mkdir");
    for e in std::fs::read_dir(src).expect("read seed") {
        let e = e.expect("seed entry");
        let to = dst.join(e.file_name());
        if e.file_type().expect("ft").is_dir() {
            copy_dir(&e.path(), &to);
        } else {
            std::fs::copy(e.path(), &to).expect("copy seed file");
        }
    }
}

fn build_state(work: &Path) -> Value {
    let mut sess = serde_json::Map::new();
    let sd = work.join("sessions");
    if let Ok(rd) = std::fs::read_dir(&sd) {
        let mut names: Vec<_> = rd
            .flatten()
            .filter(|e| e.file_name().to_string_lossy().ends_with(".json"))
            .collect();
        names.sort_by_key(|e| e.file_name());
        for e in names {
            let text = std::fs::read_to_string(e.path()).expect("read session");
            let v: Value = serde_json::from_str(&text).expect("session json");
            sess.insert(e.file_name().to_string_lossy().into_owned(), v);
        }
    }
    let current = std::fs::read_to_string(work.join("current.txt")).ok();
    let mut entries: Vec<Value> = Vec::new();
    if let Ok(text) = std::fs::read_to_string(work.join("journal.jsonl")) {
        for line in text.lines().filter(|l| !l.trim().is_empty()) {
            entries.push(serde_json::from_str::<Value>(line).expect("journal line json"));
        }
    }
    let seq = std::fs::read_to_string(work.join("journal.jsonl.seq"))
        .ok()
        .map(|s| s.trim().to_string());
    json!({"sessions": sess, "current": current, "journal": entries, "seq": seq})
}

/// 执行 case 的命令链（args.txt 每行一条），比对 stdout 数组与终态文件集
fn run_case(case: &str) {
    let fx = fixtures();
    let seed = fx.join("seed");
    let work = fx.join("work").join(case);
    let _ = std::fs::remove_dir_all(&work);
    copy_dir(&seed, &work);

    let args_txt = std::fs::read_to_string(fx.join("cases").join(case).join("args.txt"))
        .expect("read args.txt");
    let bin = env!("CARGO_BIN_EXE_sim_train");
    let mut gots: Vec<Value> = Vec::new();
    for line in args_txt.lines().filter(|l| !l.trim().is_empty()) {
        let argv: Vec<&str> = line.split_whitespace().collect();
        let out = Command::new(bin)
            .env("SIM_TRAIN_DATA", &work)
            .args(&argv)
            .output()
            .expect("spawn sim_train");
        assert!(
            !out.stdout.is_empty(),
            "[{case}] empty stdout for {line:?} stderr: {}",
            String::from_utf8_lossy(&out.stderr)
        );
        // 逐行解析（watch = NDJSON 多行；裸文本行记 __raw，与 gen 同规则）
        let text = String::from_utf8_lossy(&out.stdout);
        let mut any = false;
        for ln in text.lines().filter(|l| !l.trim().is_empty()) {
            match serde_json::from_str::<Value>(ln) {
                Ok(v) => gots.push(v),
                Err(_) => gots.push(json!({"__raw": ln})),
            }
            any = true;
        }
        assert!(any, "[{case}] empty stdout for {line:?}");
    }

    let exp_stdout: Value = serde_json::from_str(
        &std::fs::read_to_string(fx.join("cases").join(case).join("stdout.golden"))
            .expect("read stdout.golden"),
    )
    .expect("stdout.golden json");
    let mut gv = Value::Array(gots);
    scrub(&mut gv);
    let mut ev = exp_stdout;
    scrub(&mut ev);
    assert_eq!(canon(gv), canon(ev), "[{case}] stdout diff");

    let got_f = canon(build_state(&work));
    let exp_f: Value = serde_json::from_str(
        &std::fs::read_to_string(fx.join("cases").join(case).join("files.golden"))
            .expect("read files.golden"),
    )
    .expect("files.golden json");
    let mut gf = serde_json::from_str::<Value>(&got_f).expect("state json");
    scrub(&mut gf);
    let mut ef = exp_f;
    scrub(&mut ef);
    assert_eq!(gf.to_string(), ef.to_string(), "[{case}] state files diff");
}

#[test]
fn rm_transitions_state() {
    run_case("rm");
}

#[test]
fn new_transitions_state() {
    run_case("new");
}

#[test]
fn next_transitions_state() {
    run_case("next");
}

#[test]
fn trade_chain_transitions_state() {
    run_case("trade");
}

#[test]
fn replay_transitions_state() {
    run_case("replay");
}

#[test]
fn conflict_rejects_without_write() {
    run_case("conflict");
}
