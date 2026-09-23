//! 时间格式 —— 对齐 Python datetime（本机固定 UTC+8；isoformat(timespec="seconds")）。
/// Howard Hinnant civil_from_days：epoch 天数 -> (年, 月, 日)
pub fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

fn now_epoch_secs() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// 对齐 date.today()（A 股机器固定 UTC+8）
pub fn today_ymd() -> (i64, String) {
    let days = (now_epoch_secs() + 28800).div_euclid(86400);
    let (y, m, d) = civil_from_days(days);
    (y, format!("{y:04}-{m:02}-{d:02}"))
}

/// 对齐 datetime.now().isoformat(timespec="seconds") -> "2026-09-23T10:42:33"
pub fn now_iso_seconds() -> String {
    let local = now_epoch_secs() + 28800;
    let days = local.div_euclid(86400);
    let tod = local.rem_euclid(86400);
    let (y, m, d) = civil_from_days(days);
    format!(
        "{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}",
        tod / 3600,
        (tod % 3600) / 60,
        tod % 60
    )
}
