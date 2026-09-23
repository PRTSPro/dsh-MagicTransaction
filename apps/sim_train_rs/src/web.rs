//! web —— 本地 Web 控制台（对齐 web.py/auth.py 契约；零依赖手写 HTTP/1.1）。
//! 波1 = HTTP 基座 + 令牌鉴权 + CORS + 静态页 + serve CLI；API 业务（state/journal/cmd/select）波2 接线。
//! 对齐要点：
//! - 只监听回环 127.0.0.1（回环 ≠ 安全：/api/* 一律令牌 —— 三候选 X-Sim-Token / Bearer / ?token=；
//!   常量时间比较 + 失败递增延迟 min(0.05*n, 1.0)s、成功归零（auth.py:80-91 逐语义）；
//!   令牌 32 位 hex 落 data/web_token.txt，tmp+rename 原子生成（auth.py:37-52）；
//!   页面 GET / 不含数据可无令牌，数据全在 /api/* 后（auth.py docstring）。
//! - 单线程顺序 accept = web.py _serialized 的天然等价（进程内命令串行，防并发双写）。
//! - 每请求按需打开资源、不持常驻只读连接 —— 根治硬约束4的反向阻塞（serve 常驻连接
//!   曾卡住 build-biz/build-ind，2026-09-22 踩过）。
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

const CRLF: &str = "\r\n";

#[link(name = "bcrypt")]
unsafe extern "system" {
    fn BCryptGenRandom(
        pbcryptalgorithm: *const core::ffi::c_void,
        pbBuffer: *mut u8,
        cbBuffer: u32,
        dwFlags: u32,
    ) -> i32;
}

/// 系统首选 CSPRNG（零 crate 的 getrandom 等价）
fn random_bytes(buf: &mut [u8]) {
    unsafe {
        let st = BCryptGenRandom(core::ptr::null(), buf.as_mut_ptr(), buf.len() as u32, 0x2);
        if st != 0 {
            panic!("BCryptGenRandom failed: {st:#x}");
        }
    }
}

fn random_hex(nbytes: usize) -> String {
    let mut buf = vec![0u8; nbytes];
    random_bytes(&mut buf);
    let mut s = String::with_capacity(nbytes * 2);
    for b in buf {
        s.push_str(&format!("{b:02x}"));
    }
    s
}

fn token_path() -> std::path::PathBuf {
    crate::session::data_dir().join("web_token.txt")
}

/// 对齐 auth.load_token：读文件 + strip；缺失 None
fn load_token() -> Option<String> {
    let t = std::fs::read_to_string(token_path()).ok()?;
    let t = t.trim().to_string();
    if t.is_empty() { None } else { Some(t) }
}

/// 对齐 auth.ensure_token：取现有；缺失或 rotate 则生成 32 位 hex 原子落盘
fn ensure_token(rotate: bool) -> String {
    if !rotate && let Some(t) = load_token() {
        return t;
    }
    let tok = random_hex(16);
    let p = token_path();
    if let Some(dir) = p.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let tmp = p.with_extension("txt.tmp");
    if std::fs::write(&tmp, &tok).is_ok() {
        let _ = std::fs::rename(&tmp, &p);
    }
    tok
}

/// 常量时间比较（hmac.compare_digest 等价；长度非秘密直接判）
fn ct_eq(a: &str, b: &str) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.bytes().zip(b.bytes()) {
        diff |= x ^ y;
    }
    diff == 0
}

/// 候选令牌三处：X-Sim-Token 头 / Authorization: Bearer / 查询参数 token=
fn candidate(headers: &[(String, String)], query: &[(String, String)]) -> String {
    for (k, v) in headers {
        if k.eq_ignore_ascii_case("x-sim-token") {
            return v.trim().to_string();
        }
        if k.eq_ignore_ascii_case("authorization") {
            let al = v.to_ascii_lowercase();
            if al.starts_with("bearer ") {
                return v[7..].trim().to_string();
            }
        }
    }
    for (k, v) in query {
        if k.as_str() == "token" {
            return v.trim().to_string();
        }
    }
    String::new()
}

static FAILS: AtomicUsize = AtomicUsize::new(0);

/// 对齐 auth.check：成功归零；失败计数并递增延迟 min(0.05*n, 1.0)s
fn auth_check(headers: &[(String, String)], query: &[(String, String)], token: &str) -> bool {
    let cand = candidate(headers, query);
    if !token.is_empty() && !cand.is_empty() && ct_eq(&cand, token) {
        FAILS.store(0, Ordering::SeqCst);
        return true;
    }
    let n = FAILS.fetch_add(1, Ordering::SeqCst) + 1;
    let delay = (0.05 * n as f64).min(1.0);
    if delay > 0.0 {
        std::thread::sleep(Duration::from_secs_f64(delay));
    }
    false
}

struct Req {
    method: String,
    path: String,
    query: Vec<(String, String)>,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

fn read_request(stream: &mut TcpStream) -> Option<Req> {
    stream
        .set_read_timeout(Some(Duration::from_secs(15)))
        .ok()?;
    let mut buf = Vec::new();
    let mut chunk = [0u8; 4096];
    // 读到头结束
    let head_end = loop {
        let n = stream.read(&mut chunk).ok()?;
        if n == 0 {
            return None;
        }
        buf.extend_from_slice(&chunk[..n]);
        if let Some(i) = find_sub(&buf, b"\r\n\r\n") {
            break i + 4;
        }
        if buf.len() > 64 * 1024 {
            return None;
        }
    };
    let head = String::from_utf8_lossy(&buf[..head_end]).to_string();
    let mut lines = head.split("\r\n");
    let request_line = lines.next()?;
    let mut parts = request_line.split_whitespace();
    let method = parts.next()?.to_string();
    let target = parts.next()?.to_string();
    let (path, qs) = match target.split_once('?') {
        Some((p, q)) => (p.to_string(), q.to_string()),
        None => (target, String::new()),
    };
    let mut headers = Vec::new();
    let mut content_len = 0usize;
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            if k.eq_ignore_ascii_case("content-length") {
                content_len = v.trim().parse().unwrap_or(0);
            }
            headers.push((k.to_string(), v.trim().to_string()));
        }
    }
    let mut body = buf[head_end..].to_vec();
    while body.len() < content_len {
        let n = stream.read(&mut chunk).ok()?;
        if n == 0 {
            break;
        }
        body.extend_from_slice(&chunk[..n]);
    }
    body.truncate(content_len);
    let query = qs
        .split('&')
        .filter(|s| !s.is_empty())
        .map(|kv| {
            let (k, v) = kv.split_once('=').unwrap_or((kv, ""));
            (k.to_string(), url_decode(v))
        })
        .collect();
    Some(Req {
        method,
        path,
        query,
        headers,
        body,
    })
}

fn find_sub(hay: &[u8], needle: &[u8]) -> Option<usize> {
    hay.windows(needle.len()).position(|w| w == needle)
}

fn url_decode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'%' if i + 2 < bytes.len() => {
                let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).unwrap_or("");
                match u8::from_str_radix(hex, 16) {
                    Ok(b) => {
                        out.push(b);
                        i += 3;
                    }
                    Err(_) => {
                        out.push(bytes[i]);
                        i += 1;
                    }
                }
            }
            b'+' => {
                out.push(b' ');
                i += 1;
            }
            b => {
                out.push(b);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).to_string()
}

fn send(stream: &mut TcpStream, status: &str, ctype: &str, body: &[u8], extra: &[(&str, String)]) {
    let mut head = format!(
        "HTTP/1.1 {status}{CRLF}Content-Type: {ctype}{CRLF}Content-Length: {}{CRLF}",
        body.len()
    );
    head.push_str(&format!("Connection: close{CRLF}"));
    for (k, v) in extra {
        head.push_str(&format!("{k}: {v}{CRLF}"));
    }
    head.push_str(&format!(
        "Cache-Control: no-store{CRLF}X-Content-Type-Options: nosniff{CRLF}"
    ));
    head.push_str(&format!("Access-Control-Allow-Origin: *{CRLF}Access-Control-Allow-Methods: GET, POST, OPTIONS{CRLF}Access-Control-Allow-Headers: Content-Type, X-Sim-Token, Authorization{CRLF}Access-Control-Max-Age: 600{CRLF}{CRLF}"));
    let _ = stream.write_all(head.as_bytes());
    let _ = stream.write_all(body);
    let _ = stream.flush();
}

fn send_json(stream: &mut TcpStream, status: &str, json: &str) {
    send(
        stream,
        status,
        "application/json; charset=utf-8",
        json.as_bytes(),
        &[],
    );
}

const PAGE: &str = include_str!("web_page.html");

/// 掩码 ab****wxyz（auth.mask）
fn mask_token(t: &str) -> String {
    if t.len() > 8 {
        format!("{}****{}", &t[..4], &t[t.len() - 4..])
    } else {
        "-".to_string()
    }
}

/// dispatch 错误消息 -> SimError code（BadArgs 文案清单受 golden 锁定；Engine 消息为 clean 后业务语义）
fn map_code(msg: &str) -> &'static str {
    // contains 而非 starts_with：dispatch 文案带命令名前缀（如 b 参数无效：…）
    for p in [
        "空命令",
        "缺少参数",
        "参数无效",
        "未知命令",
        "需要代码",
        "频率无效",
        "风格可选",
    ] {
        if msg.contains(p) {
            return "bad_args";
        }
    }
    if msg.starts_with("尚未开始") {
        return "not_started";
    }
    if msg.starts_with("本次尝试尚未") {
        return "finished";
    }
    if msg.contains("涨停")
        || msg.contains("跌停")
        || msg.contains("停牌")
        || msg.starts_with("资金")
        || msg.starts_with("买入")
        || msg.starts_with("卖出")
    {
        return "rejected";
    }
    "error"
}

fn err_json(code: &str, message: &str) -> String {
    serde_json::json!({"ok": false, "error": {"code": code, "message": message}}).to_string()
}

/// GET /api/state —— 对齐 _session_payload（每请求从磁盘重载，无内存缓存；
/// sessions = 名字数组；bars 每根带 flags；请求级 Market 不持常驻连接）
fn build_state(name_opt: Option<&str>) -> Result<serde_json::Value, String> {
    let names = crate::session::list_names();
    let mut current = name_opt
        .map(str::to_string)
        .or_else(crate::session::current_name);
    if current.is_none() {
        current = names.first().cloned();
    }
    let Some(current) = current else {
        // 空会话形态（web.py:294-296）
        return Ok(serde_json::json!({
            "current": null, "sessions": [], "session": null, "status": null,
            "bars": [], "trades": [], "report": [],
            "journal": crate::journal::read(None, 30, None, None, None, None).unwrap_or_default(),
            "journal_seq": crate::journal::last_seq(),
        }));
    };
    let eng = crate::engine::Engine::load(&current, None)
        .map_err(|e| e.strip_prefix("not_found: ").unwrap_or(&e).to_string())?;
    let mkt = crate::market::Market::open().map_err(|e| e.to_string())?;
    let st = eng.status(&mkt).map_err(|e| e.to_string())?;
    let cfg = &eng.config;
    let mut bars = Vec::new();
    for b in eng.recent_bars(20, &mkt).map_err(|e| e.to_string())? {
        let flags: Vec<String> = eng.flags_for(&b, &mkt);
        // 严格对齐 web.py:302-304 的七键形态：多一个字段都是互验失败
        let f = |k: &str| b.get(k).cloned().unwrap_or(serde_json::Value::Null);
        bars.push(serde_json::json!({
            "time": b.get("time").and_then(serde_json::Value::as_str).unwrap_or_default(),
            "open": f("open"),
            "high": f("high"),
            "low": f("low"),
            "close": f("close"),
            "vol": f("vol"),
            "flags": flags,
        }));
    }
    let file_v = crate::session::open_file(&current)
        .map_err(|e| e.strip_prefix("not_found: ").unwrap_or(&e).to_string())?;
    let trades = crate::session::trades_of(&file_v).unwrap_or_default();
    let report = crate::session::report_rows_of(&current, &file_v, &mkt)?;
    let journal =
        crate::journal::read(None, 30, Some(&current), None, None, None).unwrap_or_default();
    let session = serde_json::json!({
        "name": current,
        "code": cfg.get("code").cloned().unwrap_or_default(),
        "freq": cfg.get("freq").cloned().unwrap_or_default(),
        "start": cfg.get("start").cloned().unwrap_or_default(),
        "end": cfg.get("end").cloned().unwrap_or_default(),
        "capital": cfg.get("capital").cloned().unwrap_or_default(),
    });
    Ok(serde_json::json!({
        "current": current, "sessions": names, "session": session, "status": st,
        "bars": bars, "trades": trades, "report": report,
        "journal": journal, "journal_seq": crate::journal::last_seq(),
    }))
}

/// POST /api/cmd —— 对齐 _run_cmd：CAS rev、console.dispatch 同源、
/// 成功/失败/冲突都记台账 source=web；rev 过期 -> 409 + 最新快照
fn run_cmd(text: &str, session_opt: Option<&str>, rev_opt: Option<i64>) -> (u16, String) {
    let name = session_opt
        .map(str::to_string)
        .or_else(crate::session::current_name);
    let Some(name) = name else {
        return (200, err_json("no_session", "没有当前会话"));
    };
    let rev_str = rev_opt.map(|r| r.to_string());
    let mut eng = match crate::engine::Engine::load(&name, rev_str.as_deref()) {
        Ok(e) => e,
        Err(e_raw) => {
            let f = crate::Fail::from(e_raw);
            // 对齐 web.py:342-353：FileNotFound 族直接返回（不记账）；
            // conflict 记账（ok=false, source=web, rev=当前磁盘 rev）+ 409 + 最新快照
            if f.code == "conflict" {
                // 对齐 web.py:349-353：先记账（rev=当前磁盘 rev）再取快照 —— 快照里必须含这条失败记录
                let rev_now = crate::session::open_file(&name).ok().and_then(|v| {
                    v.get("state")
                        .and_then(|s| s.get("rev"))
                        .and_then(serde_json::Value::as_i64)
                });
                let _ = crate::journal::record(&name, text, false, &f.msg, rev_now, "web");
                let data = build_state(Some(&name)).unwrap_or(serde_json::Value::Null);
                let body = serde_json::json!({
                    "ok": false,
                    "error": {"code": f.code, "message": f.msg},
                    "data": data,
                });
                return (409, body.to_string());
            }
            return (200, err_json(f.code, &f.msg));
        }
    };
    let mkt = match crate::market::Market::open() {
        Ok(m) => m,
        Err(e) => return (200, err_json("internal", &e)),
    };
    let pal = crate::render::Palette::new(false);
    match crate::tui::dispatch(&mut eng, &mkt, text, &pal) {
        Ok((msg, _extra)) => {
            let rev = eng.state.get("rev").and_then(serde_json::Value::as_i64);
            let seq = crate::journal::record(&name, text, true, &msg, rev, "web").ok();
            let body = serde_json::json!({"ok": true, "message": msg, "rev": rev, "seq": seq});
            (200, body.to_string())
        }
        Err(e) => {
            let rev = eng.state.get("rev").and_then(serde_json::Value::as_i64);
            let _ = crate::journal::record(&name, text, false, &e, rev, "web");
            let code = map_code(&e);
            (200, err_json(code, &e))
        }
    }
}

/// GET /api/journal —— 对齐 _journal_payload（limit 默认 100）
fn journal_payload(query: &[(String, String)]) -> serde_json::Value {
    let get =
        |k: &str| -> Option<String> { query.iter().find(|(a, _)| a == k).map(|(_, v)| v.clone()) };
    let since = get("since").filter(|s| !s.is_empty());
    let limit: i64 = get("limit").and_then(|v| v.parse().ok()).unwrap_or(100);
    let sess = get("session").filter(|s| !s.is_empty());
    let since_seq: Option<i64> = get("since_seq").and_then(|v| v.parse().ok());
    let actor = get("actor").filter(|s| !s.is_empty());
    let source = get("source").filter(|s| !s.is_empty());
    let entries = crate::journal::read(
        since.as_deref(),
        limit,
        sess.as_deref(),
        since_seq,
        actor.as_deref(),
        source.as_deref(),
    )
    .unwrap_or_default();
    serde_json::json!({"entries": entries, "last_seq": crate::journal::last_seq()})
}

/// 对齐 web._Handler 路由（波2：state/journal/whoami/cmd/select 全接线；
/// 波1 的占位信封升级为精确形态 —— 401/404 均带 code+message、OPTIONS=200 空体）
fn handle(mut stream: TcpStream, token: &str, use_auth: bool) {
    let Some(req) = read_request(&mut stream) else {
        return;
    };
    // OPTIONS = _send(b"", text/plain) -> 200 空体
    if req.method == "OPTIONS" {
        send(&mut stream, "200 OK", "text/plain", b"", &[]);
        return;
    }
    if req.method == "GET" && (req.path == "/" || req.path == "/index.html") {
        send(
            &mut stream,
            "200 OK",
            "text/html; charset=utf-8",
            PAGE.as_bytes(),
            &[],
        );
        return;
    }
    if req.method == "GET" && req.path == "/favicon.ico" {
        send(&mut stream, "200 OK", "image/x-icon", b"", &[]);
        return;
    }
    // 非 /api/ -> 404 精确信封（message = path）
    if !req.path.starts_with("/api/") {
        let body = err_json("not_found", &req.path);
        send_json(&mut stream, "404 Not Found", &body);
        return;
    }
    if use_auth && !auth_check(&req.headers, &req.query, token) {
        let body = err_json(
            "unauthorized",
            "缺少或错误的访问令牌（sim_train serve --token 可打印）",
        );
        send_json(&mut stream, "401 Unauthorized", &body);
        return;
    }
    if req.method == "GET" {
        match req.path.as_str() {
            "/api/state" => match build_state(
                req.query
                    .iter()
                    .find(|(k, _)| k == "session")
                    .map(|(_, v)| v.as_str()),
            ) {
                Ok(payload) => {
                    let body = serde_json::json!({"ok": true, "data": payload}).to_string();
                    send_json(&mut stream, "200 OK", &body);
                }
                Err(e) => {
                    send_json(&mut stream, "200 OK", &err_json("internal", &e));
                }
            },
            "/api/journal" => {
                let payload = journal_payload(&req.query);
                let body = serde_json::json!({"ok": true, "data": payload}).to_string();
                send_json(&mut stream, "200 OK", &body);
            }
            "/api/whoami" => {
                let body = serde_json::json!({
                    "ok": true,
                    "data": {"auth": true, "token": mask_token(token)},
                })
                .to_string();
                send_json(&mut stream, "200 OK", &body);
            }
            other => {
                let body = err_json("not_found", other);
                send_json(&mut stream, "404 Not Found", &body);
            }
        }
        return;
    }
    if req.method == "POST" {
        // body JSON（解析失败按 {}，对齐 web.py:454-458）
        let v: serde_json::Value =
            serde_json::from_slice(&req.body).unwrap_or(serde_json::Value::Null);
        match req.path.as_str() {
            "/api/cmd" => {
                let cmd_text = v
                    .get("cmd")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("");
                let sess = v.get("session").and_then(serde_json::Value::as_str);
                // 前端 REV 是 number（PAGE js: rev: REV）；也容忍字符串
                let rev = match v.get("rev") {
                    Some(serde_json::Value::Number(n)) => n.as_i64(),
                    Some(serde_json::Value::String(s)) => s.parse().ok(),
                    _ => None,
                };
                let (status, body) = run_cmd(cmd_text, sess, rev);
                let status_str = match status {
                    409 => "409 Conflict",
                    404 => "404 Not Found",
                    _ => "200 OK",
                };
                send_json(&mut stream, status_str, &body);
            }
            "/api/select" => {
                let name = v.get("name").and_then(serde_json::Value::as_str);
                match name {
                    Some(n) => {
                        // 先验存在（对齐 Session.load 的 FileNotFound -> not_found）
                        match crate::session::open_file(n) {
                            Ok(_) => {
                                if let Err(e) = crate::session::set_current(n) {
                                    send_json(&mut stream, "200 OK", &err_json("error", &e));
                                } else {
                                    send_json(&mut stream, "200 OK", r#"{"ok":true}"#);
                                }
                            }
                            Err(e) => {
                                let m = e.strip_prefix("not_found: ").unwrap_or(&e).to_string();
                                send_json(&mut stream, "200 OK", &err_json("not_found", &m));
                            }
                        }
                    }
                    None => {
                        send_json(
                            &mut stream,
                            "200 OK",
                            &err_json("bad_args", "select 缺少 name"),
                        );
                    }
                }
            }
            other => {
                let body = err_json("not_found", other);
                send_json(&mut stream, "404 Not Found", &body);
            }
        }
        return;
    }
    // 其他方法 -> 404 精确信封
    let body = err_json("not_found", &req.path);
    send_json(&mut stream, "404 Not Found", &body);
}

/// serve CLI（对齐 cli.cmd_serve：--token/--rotate-token 只打印带令牌地址后退出、不启服务）
pub fn cmd(rest: &[String]) -> Result<(), crate::Fail> {
    let mut host = String::from("127.0.0.1");
    let mut port: u16 = 8770;
    let mut use_auth = true;
    let mut print_only = false;
    let mut rotate = false;
    let mut quiet = false;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        match a.as_str() {
            "--json" => {
                return Err(crate::Fail {
                    code: "bad_args",
                    msg: "serve 是常驻服务，不支持 --json（机器接口请用具体子命令）".into(),
                    exit: 1,
                });
            }
            "--no-color" | "--if-rev" => {
                i += 1;
            }
            "--host" => match take(&mut i) {
                Some(v) => host = v,
                None => missing = true,
            },
            // Python 侧接受 --name 但 serve 不使用：接受并忽略，保持 CLI 子集兼容
            "--name" => {
                if take(&mut i).is_none() {
                    missing = true;
                }
            }
            "--port" => match take(&mut i) {
                Some(v) => match v.parse::<u16>() {
                    Ok(p) => port = p,
                    Err(_) => {
                        return Err(crate::Fail::from(format!(
                            "ValueError: --port 须为整数：{v}"
                        )));
                    }
                },
                None => missing = true,
            },
            "--no-auth" => use_auth = false,
            "--token" | "--rotate-token" => {
                print_only = true;
                rotate = a == "--rotate-token";
            }
            "--quiet" => quiet = true,
            s if s.starts_with("--") => return Err(crate::usage(format!("未知参数：{s}"))),
            s => return Err(crate::usage(format!("serve 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(crate::usage("--port 缺少值"));
        }
        i += 1;
    }
    let token = ensure_token(rotate);
    let url = format!("http://{host}:{port}/?token={token}");
    if print_only {
        // 对齐 url_with_token：只打印后退出（不启服务）
        println!("{url}");
        return Ok(());
    }
    let listener = TcpListener::bind((host.as_str(), port)).map_err(|e| crate::Fail {
        code: "bad_args",
        msg: format!("{host}:{port} 绑定失败：{e}（可能已有实例在跑）"),
        exit: 1,
    })?;
    if !quiet {
        let masked = if token.len() > 8 {
            format!("{}****{}", &token[..4], &token[token.len() - 4..])
        } else {
            "-".into()
        };
        eprintln!(
            "[serve] http://{host}:{port}/  令牌 {masked}  auth={}",
            if use_auth { "on" } else { "off" }
        );
        eprintln!("[serve] 带令牌地址 {url}");
    }
    // 单线程顺序 accept = 进程内命令天然串行（对齐 _serialized）
    for conn in listener.incoming() {
        let Ok(stream) = conn else { continue };
        handle(stream, &token, use_auth);
    }
    Ok(())
}
