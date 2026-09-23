//! 跨进程文件锁 —— 对齐 locking.py：data/locks/<name>.lock 的 **1 字节区间锁**。
//!
//! 跨语言互斥依据：Python 的 msvcrt.locking(LK_NBLCK, 1) 底层即 Win32 LockFile ——
//! 与本实现同一内核锁对象，字节范围 [0,1) 直接互斥。
//! 轮询 20ms、默认超时 10s；超时异常 LockTimeout 未被 SimError 捕获 ->
//! cli.main 兜底 -> code "internal"、退出码 3（对齐）。
//! 手写 Win32 FFI，零新依赖。
//!
//! 重入：Python 同线程可重入（计数）；Rust 侧当前调用序列（save/set_current/delete/
//! record）均为顺序获取-释放、无嵌套路径 —— 若将来出现嵌套，同进程第二句柄会
//! 撞字节锁并按超时报错（fail loud，不会死锁）。
use std::os::windows::ffi::OsStrExt;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use crate::session::data_dir;

const POLL_MS: u64 = 20;
const DEFAULT_TIMEOUT_S: u64 = 10;

#[repr(C)]
struct Overlapped {
    internal: usize,
    internal_high: usize,
    offset: u32,
    offset_high: u32,
    h_event: usize,
}

#[link(name = "kernel32")]
unsafe extern "system" {
    fn CreateFileW(
        lp_file_name: *const u16,
        dw_desired_access: u32,
        dw_share_mode: u32,
        lp_security_attributes: *mut u8,
        dw_creation_disposition: u32,
        dw_flags_and_attributes: u32,
        h_template_file: usize,
    ) -> usize;
    fn LockFileEx(
        h_file: usize,
        dw_flags: u32,
        dw_reserved: u32,
        n_bytes_low: u32,
        n_bytes_high: u32,
        lp_overlapped: *mut Overlapped,
    ) -> i32;
    fn UnlockFileEx(
        h_file: usize,
        dw_reserved: u32,
        n_bytes_low: u32,
        n_bytes_high: u32,
        lp_overlapped: *mut Overlapped,
    ) -> i32;
    fn CloseHandle(hObject: usize) -> i32;
    fn GetLastError() -> u32;
}

const GENERIC_READ: u32 = 0x8000_0000;
const GENERIC_WRITE: u32 = 0x4000_0000;
const FILE_SHARE_READ: u32 = 0x1;
const FILE_SHARE_WRITE: u32 = 0x2;
const OPEN_ALWAYS: u32 = 4;
const FILE_ATTRIBUTE_NORMAL: u32 = 0x80;
const LOCKFILE_FAIL_IMMEDIATELY: u32 = 0x1;
const INVALID_HANDLE_VALUE: usize = usize::MAX;

pub struct Lock {
    handle: usize,
}

impl Lock {
    /// 对齐 _acquire：O_RDWR|O_CREAT、空文件补 1 字节、轮询抢 [0,1) 字节锁
    pub fn acquire(name: &str) -> Result<Lock, String> {
        let dir = data_dir().join("locks");
        std::fs::create_dir_all(&dir).map_err(|e| format!("LockTimeout: 锁目录创建失败：{e}"))?;
        let path: PathBuf = dir.join(format!("{name}.lock"));
        let wide: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
        let handle = unsafe {
            CreateFileW(
                wide.as_ptr(),
                GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                std::ptr::null_mut(),
                OPEN_ALWAYS,
                FILE_ATTRIBUTE_NORMAL,
                0,
            )
        };
        if handle == INVALID_HANDLE_VALUE || handle == 0 {
            let e = unsafe { GetLastError() };
            return Err(format!(
                "LockTimeout: 锁文件打开失败（{}）：错误 {e}",
                path.display()
            ));
        }
        // 锁 1 字节，文件至少要有 1 字节（对齐 os.write(fd, b"\0")）
        if let Ok(meta) = std::fs::metadata(&path)
            && meta.len() == 0
        {
            use std::io::Write;
            if let Ok(mut f) = std::fs::OpenOptions::new().write(true).open(&path) {
                let _ = f.write_all(b"\0");
            }
        }
        let deadline = Instant::now() + Duration::from_secs(DEFAULT_TIMEOUT_S);
        loop {
            let mut ov = Overlapped {
                internal: 0,
                internal_high: 0,
                offset: 0,
                offset_high: 0,
                h_event: 0,
            };
            let ok = unsafe { LockFileEx(handle, LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &mut ov) };
            if ok != 0 {
                return Ok(Lock { handle });
            }
            // 与 Python 一致：任何 OSError（锁被占等）一律轮询到超时
            let _ = unsafe { GetLastError() };
            if Instant::now() >= deadline {
                unsafe { CloseHandle(handle) };
                return Err(format!(
                    "LockTimeout: 等待锁超时（{DEFAULT_TIMEOUT_S}.0s）：{}",
                    path.display()
                ));
            }
            std::thread::sleep(Duration::from_millis(POLL_MS));
        }
    }
}

impl Drop for Lock {
    fn drop(&mut self) {
        let mut ov = Overlapped {
            internal: 0,
            internal_high: 0,
            offset: 0,
            offset_high: 0,
            h_event: 0,
        };
        unsafe {
            UnlockFileEx(self.handle, 0, 1, 0, &mut ov);
            CloseHandle(self.handle);
        }
    }
}
