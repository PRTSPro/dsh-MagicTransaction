//! S2：serve 双实现 HTTP 互验 —— 回放 gen_web_cases.py 用 Python serve 采集的固定请求集，
//! 同一请求顺序、同一归一规则（ISO 时间整值 -> ""、waited_s -> 0.0、JSON 按键序）逐条比对。
//! 另含 KNOWN_PY_DEFECT（POST /api/select {}）：Python 侧 AttributeError 直接断连，
//! 这里断言 Rust 侧必须给出可解析错误信封（更稳，保留差异）。
use serde_json::{Value, json};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

const TIME_KEYS: [&str; 4] = ["updated_at", "created_at", "finished_at", "ts"];
const TOKEN: &str = "0123456789abcdef0123456789abcdef";

fn fixtures() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

/// 与 Python 侧 TS_RE.fullmatch 等价：整值形如 2026-09-23T13:05:45
fn iso_like(s: &str) -> bool {
    let b = s.as_bytes();
    if b.len() != 19 {
        return false;
    }
    b.iter().enumerate().all(|(i, c)| match i {
        4 | 7 => *c == b'-',
        10 => *c == b'T',
        13 | 16 => *c == b':',
        _ => c.is_ascii_digit(),
    })
}

fn normalize(v: &mut Value) {
    match v {
        Value::Object(map) => {
            for (k, val) in map.iter_mut() {
                if k == "waited_s" {
                    *val = json!(0.0);
                } else if TIME_KEYS.contains(&k.as_str()) {
                    *val = Value::String(String::new());
                } else {
                    normalize(val);
                }
            }
        }
        Value::Array(arr) => {
            for x in arr.iter_mut() {
                normalize(x);
            }
        }
        Value::String(s) => {
            if iso_like(s) {
                *s = String::new();
            }
        }
        _ => {}
    }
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

fn free_port() -> u16 {
    let l = TcpListener::bind(("127.0.0.1", 0)).expect("bind 0");
    let p = l.local_addr().expect("addr").port();
    drop(l);
    p
}

struct Serve {
    child: Child,
}

impl Drop for Serve {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn spawn_serve(work: &Path, port: u16, use_auth: bool) -> Serve {
    let log = std::fs::File::create(work.join("serve.log")).expect("serve.log");
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_sim_train"));
    cmd.arg("serve")
        .arg("--port")
        .arg(port.to_string())
        .arg("--quiet");
    if !use_auth {
        cmd.arg("--no-auth");
    }
    cmd.env("SIM_TRAIN_DATA", work);
    cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(log);
    Serve {
        child: cmd.spawn().expect("spawn serve"),
    }
}

fn wait_port(port: u16) {
    let t0 = Instant::now();
    while t0.elapsed() < Duration::from_secs(30) {
        if TcpStream::connect(("127.0.0.1", port)).is_ok() {
            return;
        }
        std::thread::sleep(Duration::from_millis(120));
    }
    panic!("serve 未在 30 秒内监听 {port}");
}

/// 极简 HTTP/1.1 客户端：Connection: close + 读到 EOF，按 CRLFCRLF 切头体
fn request(port: u16, case: &Value) -> (u16, String) {
    let method = case["method"].as_str().unwrap_or("GET");
    let path = case["path"].as_str().unwrap_or("/");
    let body = case["body"].as_str();
    let mut s = TcpStream::connect(("127.0.0.1", port)).expect("connect");
    s.set_read_timeout(Some(Duration::from_secs(30))).ok();
    let mut req =
        format!("{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n");
    if let Some(hs) = case["headers"].as_array() {
        for h in hs {
            req.push_str(&format!(
                "{}: {}\r\n",
                h[0].as_str().unwrap_or(""),
                h[1].as_str().unwrap_or("")
            ));
        }
    }
    if let Some(b) = body {
        req.push_str(&format!(
            "Content-Type: application/json\r\nContent-Length: {}\r\n",
            b.len()
        ));
    }
    req.push_str("\r\n");
    s.write_all(req.as_bytes()).expect("write head");
    if let Some(b) = body {
        s.write_all(b.as_bytes()).expect("write body");
    }
    let mut buf = Vec::new();
    let _ = s.read_to_end(&mut buf);
    let text = String::from_utf8_lossy(&buf).into_owned();
    let (head, rest) = match text.split_once("\r\n\r\n") {
        Some((h, b)) => (h.to_string(), b.to_string()),
        None => (text.clone(), String::new()),
    };
    let status = head
        .split_whitespace()
        .nth(1)
        .and_then(|x| x.parse::<u16>().ok())
        .unwrap_or(0);
    (status, rest)
}

/// 逐行 pretty 比对：给出首个差异点前后各 2 行（调试用）
fn json_diff(a: &Value, b: &Value) -> String {
    let pa: Vec<String> = serde_json::to_string_pretty(a)
        .unwrap_or_default()
        .lines()
        .map(str::to_string)
        .collect();
    let pb: Vec<String> = serde_json::to_string_pretty(b)
        .unwrap_or_default()
        .lines()
        .map(str::to_string)
        .collect();
    let n = pa.len().max(pb.len());
    let mut out: Vec<String> = Vec::new();
    for i in 0..n {
        let x = pa.get(i).cloned().unwrap_or_default();
        let y = pb.get(i).cloned().unwrap_or_default();
        if x != y {
            for j in i.saturating_sub(2)..i {
                out.push(format!(
                    "  ctx got| {}",
                    pa.get(j).cloned().unwrap_or_default()
                ));
            }
            out.push(format!("  got| {x}"));
            out.push(format!("  exp| {y}"));
            for j in i + 1..(i + 3).min(n) {
                out.push(format!("  got| {}", pa.get(j).cloned().unwrap_or_default()));
                out.push(format!("  exp| {}", pb.get(j).cloned().unwrap_or_default()));
            }
            break;
        }
    }
    out.join("\n")
}

fn diff_case(name: &str, status: u16, want: &Value, text: &str) -> Option<String> {
    let want_status = want["status"].as_u64().unwrap_or(0) as u16;
    if status != want_status {
        return Some(format!("[{name}] status {status} != 期望 {want_status}"));
    }
    if !want["json"].is_null() {
        let mut got: Value = match serde_json::from_str(text) {
            Ok(v) => v,
            Err(e) => {
                return Some(format!(
                    "[{name}] 非 JSON（{e}）：{}",
                    text.chars().take(200).collect::<String>()
                ));
            }
        };
        normalize(&mut got);
        let mut exp = want["json"].clone();
        normalize(&mut exp);
        if got != exp {
            return Some(format!("[{name}] JSON 不一致\n{}", json_diff(&got, &exp)));
        }
    } else if let Some(exp) = want["text"].as_str() {
        if text != exp {
            return Some(format!(
                "[{name}] 文本不一致 got {} 字节 / exp {} 字节",
                text.len(),
                exp.len()
            ));
        }
    }
    None
}

#[test]
fn web_http_matches_python_golden() {
    let fx = fixtures();
    let golden_text =
        std::fs::read_to_string(fx.join("expect/web_http.json")).expect("expect/web_http.json");
    let golden: Value = serde_json::from_str(&golden_text).expect("golden json");
    assert_eq!(golden["token"].as_str().unwrap_or(""), TOKEN);
    let mut fails: Vec<String> = Vec::new();
    for phase in golden["phases"].as_array().expect("phases") {
        let tag = phase["tag"].as_str().expect("tag");
        let use_auth = phase["use_auth"].as_bool().expect("use_auth");
        let cases = phase["cases"].as_array().expect("cases");
        let work = fx.join("work").join(format!("web_rs_{tag}"));
        let _ = std::fs::remove_dir_all(&work);
        copy_dir(&fx.join("seed"), &work);
        // 两侧都预写令牌：no-auth 阶段 whoami 掩码才可比
        std::fs::write(work.join("web_token.txt"), TOKEN).expect("token file");
        let port = free_port();
        let _serve = spawn_serve(&work, port, use_auth);
        wait_port(port);
        for case in cases {
            let name = case["name"].as_str().expect("name");
            let (status, text) = request(port, case);
            if let Some(d) = diff_case(name, status, case, &text) {
                fails.push(format!("{} {d}", tag));
            }
        }
        if tag == "noauth" {
            // KNOWN_PY_DEFECT：Python 侧断连；Rust 侧必须给出可解析错误信封
            let probe = json!({"name": null});
            let (status, text) = request(
                port,
                &json!({"method": "POST", "path": "/api/select", "body": probe.to_string(), "headers": []}),
            );
            let parsed: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
            if status != 200 || parsed["error"]["code"] != "bad_args" {
                fails.push(format!(
                    "[known-python-defect] select {{}} -> status={status} body={}",
                    text.chars().take(200).collect::<String>()
                ));
            }
        }
    }
    assert!(fails.is_empty(), "serve 双实现差异：\n{}", fails.join("\n"));
}
