//! §2.6 兜底的**子进程实测**：panic hook（真写出来了）+ process::exit 的已知限制（真没兜住）。
//!
//! 为什么必须子进程：这两条路径都以「进程终结」收场 —— 没法在同一个进程里既触发又验收
//! （真触发了就没有"之后"了）。子进程用 current_exe() 重入本测试二进制，靠环境变量
//! ADATA_FB_MODE 选模式（--exact 只跑 child_probe 那条）——不引入任何新依赖、也不需要额外的
//! bin target。
//!
//! ⚠️ 父进程**不 init**：init 是 OnceLock 幂等的（同一个进程只能定型一次 logger），
//! 父进程一旦 init 就会给自己也装上钩子，污染用例；子进程各有独立进程空间，互不影响。
//!
//! ⚠️ 这两条用例是**唯一**能证明兜底真实行为的地方：「链接通过」不是证据 ——
//! 实测里 atexit 四种写法都能链，但 std::process::exit 那条**回调永不触发**（静默失效）。

use serde_json::Value;
use std::path::{Path, PathBuf};
use std::process::Command;

const MODE: &str = "ADATA_FB_MODE";
const RUN_ID: &str = "fb_probe";

/// 子进程侧：按 ADATA_FB_MODE 决定怎么「死」。父进程跑本用例时没有该变量 ⇒ 直接返回。
#[test]
fn child_probe() {
    let Ok(mode) = std::env::var(MODE) else {
        return;
    };
    // 子进程的 console sink 关掉，父进程才能干净地把 stderr 当作「默认 panic 输出」来断言
    unsafe { std::env::set_var("ADATA_LOG_CONSOLE", "0") };
    adata_log::init("fb_probe");
    adata_log::info("子进程已 init");
    match mode.as_str() {
        "panic" => panic!("兜底探针：故意 panic 的一段文本"),
        "exit" => std::process::exit(1),
        other => panic!("未知模式: {other}"),
    }
}

/// 每个用例一个干净的临时落盘根（§2.4：测试必须换 ADATA_LOG_DIR，绝不污染真实 logs\）。
fn fresh_dir(tag: &str) -> PathBuf {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let dir =
        std::env::temp_dir().join(format!("adata_log_fb_{tag}_{}_{nanos}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// 跑一次子进程（本测试二进制自身），返回 (退出码, stderr)。
fn run_child(mode: &str, dir: &Path) -> (i32, String) {
    let exe = std::env::current_exe().unwrap();
    let out = Command::new(exe)
        .args([
            "--exact",
            "child_probe",
            "--nocapture",
            "--test-threads",
            "1",
        ])
        .env(MODE, mode)
        .env("ADATA_LOG_DIR", dir)
        .env("ADATA_RUN_ID", RUN_ID)
        .env("ADATA_LOG", "1")
        .env_remove("ADATA_LOG_LEVEL")
        .env_remove("ADATA_CHAIN_ID")
        .stdout(std::process::Stdio::null())
        .output()
        .expect("子进程没跑起来");
    (
        out.status.code().unwrap_or(-1),
        String::from_utf8_lossy(&out.stderr).to_string(),
    )
}

/// 找子进程写下的那份 jsonl。
///
/// §2.1 布局在 2026-10-17 分段后有两种形态：
///   · 段形态（缺省）：`<root>\<YYYY-MM-DD>\seg-<key>-NNNN.jsonl[.tmp]` —— 一个文件里**很多 run**；
///   · 旧形态（ADATA_LOG_SEGMENT=0）：`<root>\<YYYY-MM-DD>\<run_id>.jsonl`。
/// 所以按**内容里的 run_id** 找（文件名不再是 run_id），两种形态都能找到。
fn find_run_file(root: &Path) -> PathBuf {
    let mut found: Vec<PathBuf> = Vec::new();
    for e in std::fs::read_dir(root).expect("日志根不存在") {
        let day = e.unwrap().path();
        if !day.is_dir() {
            continue;
        }
        for f in std::fs::read_dir(&day).into_iter().flatten().flatten() {
            let p = f.path();
            if !p.is_file() {
                continue;
            }
            let name = p
                .file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .to_string();
            if !(name.ends_with(".jsonl") || name.ends_with(".jsonl.tmp")) {
                continue;
            }
            if std::fs::read_to_string(&p)
                .map(|t| t.contains(RUN_ID))
                .unwrap_or(false)
            {
                found.push(p);
            }
        }
    }
    assert_eq!(found.len(), 1, "应当恰好一份含 {RUN_ID} 的日志：{found:?}");
    found.pop().unwrap()
}

fn read_records(p: &Path) -> Vec<Value> {
    std::fs::read_to_string(p)
        .unwrap_or_else(|e| panic!("读不到日志 {p:?}: {e}"))
        .lines()
        .map(|l| serde_json::from_str::<Value>(l).unwrap_or_else(|e| panic!("坏行 {l}: {e}")))
        .collect()
}

fn events(rs: &[Value]) -> Vec<String> {
    rs.iter()
        .map(|v| v["event"].as_str().unwrap_or("?").to_string())
        .collect()
}

/// §2.6 panic 兜底：panic 时写一条 ERROR（顶层 err{type,msg,tb}）+ run.abort，
/// 且**默认人读输出不变**（hook 只加不减 —— 我们回链调用了旧钩子）。
#[test]
fn panic_hook_writes_error_with_err_tb_and_run_abort() {
    let dir = fresh_dir("panic");
    let (code, err) = run_child("panic", &dir);
    assert_ne!(code, 0, "panic 的退出码必须非 0");
    assert!(
        err.contains("panicked at"),
        "默认 panic 人读输出必须保留（hook 只加不减）：{err}"
    );

    let rs = read_records(&find_run_file(&dir));
    let e = rs
        .iter()
        .find(|v| v["event"] == Value::from("error"))
        .unwrap_or_else(|| panic!("panic 没写出 error 记录：{:?}", events(&rs)));
    assert_eq!(e["level"], Value::from("ERROR"));
    assert_eq!(e["err"]["type"], Value::from("panic"));
    assert!(
        e["err"]["msg"].as_str().unwrap_or("").contains("兜底探针"),
        "err.msg 要带 payload：{e}"
    );
    let tb = e["err"]["tb"].as_str().unwrap_or("");
    assert!(tb.contains("兜底探针"), "err.tb 要带 payload 文本：{tb}");
    assert!(tb.contains("panic at "), "err.tb 要带 panic 位置：{tb}");
    assert!(
        tb.chars().count() <= 8000,
        "tb 按 Python 口径截到 8000 字符"
    );

    let a = rs
        .iter()
        .find(|v| v["event"] == Value::from("run.abort"))
        .unwrap_or_else(|| panic!("panic 没写出 run.abort：{:?}", events(&rs)));
    assert_eq!(a["level"], Value::from("WARN"));
    assert_eq!(
        a["msg"],
        Value::from("进程退出但未调用 log.done(rc)：rc 未知")
    );
    assert!(a.get("rc").is_none(), "崩溃无 rc ⇒ run.abort（§2.6）");
    assert!(a["dur_ms"].is_i64());
    assert!(a["data"]["counts"].is_object(), "counts 必须是 dict");
    // 门禁 L2：seq 恰好是 1..N（兜底记录也不许跳号/重号）
    for (i, v) in rs.iter().enumerate() {
        assert_eq!(v["seq"], Value::from((i + 1) as i64), "seq 不是 1..N：{v}");
    }
    assert!(
        !events(&rs).contains(&"run.finish".to_string()),
        "panic 路径不该出现 run.finish（没走到正常收尾）"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

/// §2.6 的**已知限制**（如实上锁，不做假覆盖）：std::process::exit 绕过一切兜底 ⇒ 没有 run.abort。
///
/// 为什么留一条"断言坏现象"的用例：这条边界是**实测**出来的 —— main 正常返回与 panic 展开退出
/// 都会触发 C 运行库的 atexit，唯独 std::process::exit 不触发（它直接调 ExitProcess）。
/// 将来 Rust 若改了这条行为（或有人补上了兜底），本用例会红，逼人重新判断，
/// 而不是让"已知限制"这句话悄悄过期（src/lib.rs 的已知限制注释里有完整证据）。
#[test]
fn process_exit_is_a_known_gap_without_run_abort() {
    let dir = fresh_dir("exit");
    let (code, _err) = run_child("exit", &dir);
    assert_eq!(code, 1, "退出码必须原样保留（兜底不许改行为）");

    let rs = read_records(&find_run_file(&dir));
    let ev = events(&rs);
    assert!(
        ev.contains(&"run.start".to_string()),
        "run.start 必须有：{ev:?}"
    );
    assert!(
        ev.contains(&"msg".to_string()),
        "init 之后那条 info 必须在：{ev:?}"
    );
    assert_eq!(
        ev.len(),
        2,
        "已知限制：process::exit 绕过一切兜底，文件里只该有 run.start + msg\
         （多出来说明行为变了，需重新判断并更新 src/lib.rs 的已知限制）：{ev:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}
