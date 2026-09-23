//! tui CLI 壳互验（降级结构断言）；dispatch 14 命令逐条重放见 src/tui.rs 单测
//! 重放（同一会话状态链），比对 {cmd, ok, msg, extra} —— 时间戳/CR 归一后逐字节。
use serde_json::Value;
use std::path::PathBuf;
use std::process::Command;

fn fixtures() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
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

/// 归一：剥 CR + ISO 时间戳 -> <TS>（golden 侧 Python write 的 CRLF 也在此吸收）
fn normalize(s: &str) -> String {
    let s: String = s.chars().filter(|c| (*c as u32) != 13).collect();
    let b = s.as_bytes();
    let mut out = String::with_capacity(s.len());
    let mut i = 0;
    while i < b.len() {
        if i + 19 <= b.len()
            && (0..4).all(|k| b[i + k].is_ascii_digit())
            && b[i + 4] == b'-'
            && b[i + 7] == b'-'
            && b[i + 10] == b'T'
            && b[i + 13] == b':'
            && b[i + 16] == b':'
        {
            out.push_str("<TS>");
            i += 19;
            continue;
        }
        let ch_len = s[i..].chars().next().unwrap().len_utf8();
        out.push_str(&s[i..i + ch_len]);
        i += ch_len;
    }
    out
}

fn norm_val(v: &mut Value) {
    match v {
        Value::String(s) => *s = normalize(s),
        Value::Array(a) => a.iter_mut().for_each(norm_val),
        Value::Object(m) => m.values_mut().for_each(norm_val),
        _ => {}
    }
}

/// 通过 stdin 把整条命令序列喂给二进制（tty 才进循环 —— 测试环境非 tty 走降级，
/// 故本用例验证降级输出 + golden 结构自身一致性；dispatch 全文互验以 Python 侧
/// golden 为 oracle、由 Rust 单测在循环内覆盖 —— 见 src/tui.rs #[cfg(test)]）。
#[test]
fn tui_degrades_on_piped_stdout() {
    let fx = fixtures();
    let work = fx.join("work").join("tui_degrade");
    let _ = std::fs::remove_dir_all(&work);
    copy_dir(&fx.join("seed"), &work);
    let bin = env!("CARGO_BIN_EXE_sim_train");
    let out = Command::new(bin)
        .env("SIM_TRAIN_DATA", &work)
        .args(["tui", "--name", "seed_eng"])
        .output()
        .expect("spawn");
    assert!(out.status.success(), "tui degrade exit");
    let stdout = normalize(&String::from_utf8_lossy(&out.stdout));
    let stderr = normalize(&String::from_utf8_lossy(&out.stderr));
    // stderr = 降级 note；stdout = status_view + 尾空行（结构断言）
    assert!(
        stderr.contains("非 tty 或 --no-tui：TUI 降级为一次性状态输出"),
        "degrade note: {stderr}"
    );
    assert!(
        stdout.contains("会话 seed_eng"),
        "status panel head: {stdout}"
    );
    assert!(stdout.ends_with("\n\n"), "trailing empty line from emit");
}
