//! §7.3 fail-open 的全局路径：落盘根指向一个**已存在的文件** ——
//! init/info/finish 都不许 panic，文件 sink 起不来就降级 console（本用例刻意开 console，
//! 那一行人读输出就是降级的实测证据）。

#[test]
fn global_init_is_fail_open_when_log_dir_is_a_file() {
    let base = std::env::temp_dir().join("adata_log_it_failopen");
    let _ = std::fs::remove_dir_all(&base);
    std::fs::create_dir_all(&base).unwrap();
    let f = base.join("a_file_not_a_dir");
    std::fs::write(&f, b"x").unwrap();
    unsafe {
        std::env::set_var("ADATA_LOG", "1");
        std::env::set_var("ADATA_LOG_CONSOLE", "1");
        std::env::set_var("ADATA_LOG_DIR", &f);
    }
    let logger = adata_log::init("itest_failopen"); // 不 panic 即通过
    logger.info("降级到 console，业务照跑"); // console sink 顶上来（stderr）
    adata_log::warn("warn 也不许 panic");
    assert_eq!(adata_log::finish(0), 0);
    assert_eq!(adata_log::path(), "", "文件 sink 起不来 → path() 必为空串");
    let _ = std::fs::remove_dir_all(&base);
}
