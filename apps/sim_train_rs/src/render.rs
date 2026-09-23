//! 通用渲染原语 —— 对齐 render.py：显示宽度对齐、调色板、数值格式、表格。
//! 约定三：中文按显示宽度对齐（CJK=2 列），着色不影响测宽（先剥 ANSI 再算）。
#![allow(dead_code)] // truncate/rule 等原语待 console/tui 批次接线
//! 零新依赖：Unicode 宽度用手写 W/F 区间表（覆盖 CJK/全角/emoji 常用区，
//! 边缘码位差异由人读 golden 裁判）；终端能力用 std::io::IsTerminal + Win32 FFI。

/// 按显示宽度截断（超出加省略号）
pub fn strip_ansi(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            // ESC [ ... letter
            if chars.peek() == Some(&'[') {
                chars.next();
                while let Some(&n) = chars.peek() {
                    if n.is_ascii_alphanumeric() {
                        chars.next();
                        break;
                    }
                    chars.next();
                }
                continue;
            }
            continue;
        }
        out.push(c);
    }
    out
}

fn is_combining(c: char) -> bool {
    let u = c as u32;
    // 常用 combining（Mn/Me 主区间；全表以 golden 裁判）
    matches!(u,
        0x0300..=0x036F | 0x0483..=0x0489 | 0x0591..=0x05BD | 0x05BF | 0x05C1..=0x05C2 |
        0x05C4..=0x05C5 | 0x05C7 | 0x0610..=0x061A | 0x064B..=0x065F | 0x0670 |
        0x06D6..=0x06DC | 0x06DF..=0x06E4 | 0x06E7..=0x06E8 | 0x06EA..=0x06ED |
        0x0E31 | 0x0E34..=0x0E3A | 0x0E47..=0x0E4E | 0x1AB0..=0x1AFF | 0x1DC0..=0x1DFF |
        0x20D0..=0x20FF | 0xFE20..=0xFE2F)
}

fn is_wide(c: char) -> bool {
    let u = c as u32;
    // East Asian Width = W/F 主区间（Unicode EastAsianWidth.txt 摘要）
    matches!(u,
        0x1100..=0x115F | 0x2329..=0x232A | 0x2E80..=0x303E | 0x3041..=0x33FF |
        0x3400..=0x4DBF | 0x4E00..=0x9FFF | 0xA000..=0xA4CF | 0xA960..=0xA97F |
        0xAC00..=0xD7A3 | 0xF900..=0xFAFF | 0xFE10..=0xFE19 | 0xFE30..=0xFE6F |
        0xFF00..=0xFF60 | 0xFFE0..=0xFFE6 | 0x16FE0..=0x16FE4 | 0x17000..=0x18CD5 |
        0x1B000..=0x1B2FB | 0x1F004 | 0x1F0CF | 0x1F18E | 0x1F191..=0x1F19A |
        0x1F200..=0x1F320 | 0x1F32D..=0x1F335 | 0x1F337..=0x1F37C | 0x1F37E..=0x1F393 |
        0x1F3A0..=0x1F3CA | 0x1F3CF..=0x1F3D3 | 0x1F3E0..=0x1F3F0 | 0x1F3F4 |
        0x1F3F8..=0x1F43E | 0x1F440 | 0x1F442..=0x1F4FC | 0x1F4FF..=0x1F53D |
        0x1F54B..=0x1F54E | 0x1F550..=0x1F567 | 0x1F57A | 0x1F595..=0x1F596 |
        0x1F5A4 | 0x1F5FB..=0x1F64F | 0x1F680..=0x1F6C5 | 0x1F6CC | 0x1F6D0..=0x1F6D2 |
        0x1F6EB..=0x1F6EC | 0x1F6F4..=0x1F6FC | 0x1F7E0..=0x1F7EB | 0x1F90C..=0x1F93A |
        0x1F93C..=0x1F945 | 0x1F947..=0x1F978 | 0x1F97A..=0x1F9CB | 0x1F9CD..=0x1F9FF |
        0x1FA70..=0x1FA74 | 0x1FA78..=0x1FA7C | 0x1FA80..=0x1FA86 | 0x1FA90..=0x1FAA8 |
        0x1FAB0..=0x1FAB6 | 0x1FAC0..=0x1FAC2 | 0x1FAD0..=0x1FAD6 |
        0x20000..=0x2FFFD | 0x30000..=0x3FFFD)
}

/// 终端显示宽度（CJK 宽/全角=2，ANSI 序列不计，combining=0）
pub fn disp_width(s: &str) -> usize {
    let mut w = 0usize;
    for c in strip_ansi(s).chars() {
        if is_combining(c) {
            continue;
        }
        w += if is_wide(c) { 2 } else { 1 };
    }
    w
}

/// 按显示宽度截断（超出加省略号）
pub fn truncate(s: &str, width: usize) -> String {
    if disp_width(s) <= width {
        return s.to_string();
    }
    let ell = "…";
    let limit = width.saturating_sub(disp_width(ell));
    let mut out = String::new();
    let mut w = 0usize;
    for c in strip_ansi(s).chars() {
        let cw = if is_wide(c) { 2 } else { 1 };
        if w + cw > limit {
            break;
        }
        out.push(c);
        w += cw;
    }
    out.push_str(ell);
    out
}

/// 按显示宽度补位（left/right/center；含 ANSI 也安全）
pub fn pad(s: &str, width: usize, align: &str) -> String {
    let dw = disp_width(s);
    if dw >= width {
        return s.to_string();
    }
    let gap = width - dw;
    match align {
        "right" => format!("{}{}", " ".repeat(gap), s),
        "center" => {
            let left = gap / 2;
            format!("{}{}{}", " ".repeat(left), s, " ".repeat(gap - left))
        }
        _ => format!("{}{}", s, " ".repeat(gap)),
    }
}

/// ANSI 着色；enabled=false 全部退化为原文
pub struct Palette {
    pub enabled: bool,
}

impl Palette {
    pub fn new(enabled: bool) -> Self {
        Palette { enabled }
    }

    fn wrap(&self, code: &str, s: &str) -> String {
        if self.enabled {
            format!("\x1b[{}m{}\x1b[0m", code, s)
        } else {
            s.to_string()
        }
    }

    pub fn bold(&self, s: &str) -> String {
        self.wrap("1", s)
    }
    pub fn dim(&self, s: &str) -> String {
        self.wrap("2", s)
    }
    pub fn red(&self, s: &str) -> String {
        self.wrap("31", s)
    }
    pub fn green(&self, s: &str) -> String {
        self.wrap("32", s)
    }
    pub fn yellow(&self, s: &str) -> String {
        self.wrap("33", s)
    }
    pub fn blue(&self, s: &str) -> String {
        self.wrap("34", s)
    }
    pub fn cyan(&self, s: &str) -> String {
        self.wrap("36", s)
    }

    /// 按正负着色 —— A 股口径：正红 / 负绿 / 零灰（2026-09-22 拍板）
    pub fn sign(&self, v: Option<f64>, s: &str) -> String {
        match v {
            Some(x) if x > 0.0 => self.red(s),
            Some(x) if x < 0.0 => self.green(s),
            _ => self.dim(s),
        }
    }
}

/// 颜色开关：force_off / NO_COLOR / 非 tty → 关
pub fn color_enabled(force_off: bool) -> bool {
    if force_off || std::env::var_os("NO_COLOR").is_some() {
        return false;
    }
    std::io::IsTerminal::is_terminal(&std::io::stdout())
}

#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetStdHandle(nStdHandle: i32) -> isize;
    fn GetConsoleScreenBufferInfo(h: usize, lp: *mut u8) -> i32;
}

/// 按终端列数算图表宽度 —— COLUMNS env → 控制台实测 → 回退 80
/// （对齐 shutil.get_terminal_size：env → tty → fallback(80,24)）
pub fn term_cols() -> usize {
    if let Ok(v) = std::env::var("COLUMNS")
        && let Ok(n) = v.trim().parse::<usize>()
        && n > 0
    {
        return n;
    }
    unsafe {
        let h = GetStdHandle(-11); // STD_OUTPUT_HANDLE
        // CONSOLE_SCREEN_BUFFER_INFO: 4+4+SMALL_RECT(8)+dwSize(4)... 稳定布局
        let mut buf = [0u8; 40];
        if h != 0 && h != -1 && GetConsoleScreenBufferInfo(h as usize, buf.as_mut_ptr()) != 0 {
            // CONSOLE_SCREEN_BUFFER_INFO = COORD(4)+COORD(4)+WORD(2)+SMALL_RECT@10（SHORTx4，
            // sizeof=22 无填充）：Left@10 Top@12 Right@14 Bottom@16。教训（2026-09-23 三试定案，
            // 凭记忆试错两次）：结构体布局必须对照 Win32 权威定义 —— 侧边栏实测 Right=102（103 列）。
            let left = i16::from_le_bytes([buf[10], buf[11]]);
            let right = i16::from_le_bytes([buf[14], buf[15]]);
            let cols = right - left + 1;
            if cols > 0 {
                return cols as usize;
            }
        }
    }
    80
}

pub fn auto_width(_fallback: usize, reserve: usize, low: usize, high: usize) -> usize {
    // 对齐 Python：fallback 参数在 shutil.get_terminal_size 的内部 fallback(80) 下同样不生效
    let cols = term_cols();
    let v = cols.saturating_sub(reserve);
    v.min(high).max(low)
}

/// 千分位定点格式（对齐 Python f"{v:,.2f}" —— Rust 格式化无内置千分位）
pub fn group_fixed(v: f64, decimals: usize) -> String {
    let s = format!("{v:.decimals$}");
    let (sign, body) = match s.strip_prefix('-') {
        Some(r) => ("-", r),
        None => ("", s.as_str()),
    };
    let (ip, fp) = match body.split_once('.') {
        Some((a, b)) => (a, Some(b)),
        None => (body, None),
    };
    let mut grouped = String::new();
    let n = ip.len();
    for (i, c) in ip.chars().enumerate() {
        if i > 0 && (n - i) % 3 == 0 {
            grouped.push(',');
        }
        grouped.push(c);
    }
    let mut out = String::from(sign);
    out.push_str(&grouped);
    if let Some(f) = fp {
        out.push('.');
        out.push_str(f);
    }
    out
}

pub fn fmt_int(v: Option<i64>) -> String {
    match v {
        None => "-".to_string(),
        Some(x) => group_fixed(x as f64, 0),
    }
}

pub fn fmt_money(v: Option<f64>, dp: usize) -> String {
    match v {
        None => "-".to_string(),
        Some(x) => group_fixed(x, dp),
    }
}

pub fn fmt_price(v: Option<f64>, dp: usize) -> String {
    fmt_money(v, dp)
}

/// fmt_pct：对齐 f"{v:+.2%}"（×100 带 %；signed=False 不带符号）
pub fn fmt_pct(v: Option<f64>, dp: usize, signed: bool) -> String {
    match v {
        None => "-".to_string(),
        Some(x) => {
            let body = format!("{:.1$}", x * 100.0, dp);
            if signed && !body.starts_with('-') {
                format!("+{}%", body)
            } else {
                format!("{}%", body)
            }
        }
    }
}

/// 成交量：亿 / 万 分级（原始单位=股）
pub fn fmt_vol(v: Option<f64>) -> String {
    let Some(v) = v else { return "-".to_string() };
    if v >= 1e8 {
        format!("{:.2}亿", v / 1e8)
    } else if v >= 1e4 {
        format!("{:.1}万", v / 1e4)
    } else {
        group_fixed(v, 0)
    }
}

/// 带边框表格；paint(ri, ci, text) 在补位后着色（ri=-1 为表头）
/// table 的着色回调（行号 -1 = 表头）
type Paint<'a> = Option<&'a dyn Fn(isize, usize, &str) -> String>;

pub fn table(
    headers: &[&str],
    rows: &[Vec<String>],
    aligns: &[&str],
    paint: Paint<'_>,
    title: Option<&str>,
) -> String {
    let n = headers.len();
    let mut widths: Vec<usize> = headers.iter().map(|h| disp_width(h)).collect();
    for r in rows {
        for i in 0..n.min(r.len()) {
            widths[i] = widths[i].max(disp_width(&r[i]));
        }
    }
    let rule = |left: &str, mid: &str, right: &str| -> String {
        let mut s = String::from(left);
        for (i, w) in widths.iter().enumerate() {
            if i > 0 {
                s.push_str(mid);
            }
            s.push_str(&"─".repeat(w + 2));
        }
        s.push_str(right);
        s
    };
    let render_row = |cells: &[String], ri: isize| -> String {
        let mut parts = Vec::new();
        for (i, c) in cells.iter().enumerate() {
            if i >= n {
                break;
            }
            let t = pad(c, widths[i], aligns.get(i).copied().unwrap_or("left"));
            match paint {
                Some(f) => parts.push(f(ri, i, &t)),
                None => parts.push(t),
            }
        }
        format!("│ {} │", parts.join(" │ "))
    };
    let mut lines = Vec::new();
    if let Some(t) = title {
        lines.push(t.to_string());
    }
    lines.push(rule("┌", "┬", "┐"));
    lines.push(render_row(
        &headers.iter().map(|s| s.to_string()).collect::<Vec<_>>(),
        -1,
    ));
    lines.push(rule("├", "┼", "┤"));
    for (ri, r) in rows.iter().enumerate() {
        lines.push(render_row(r, ri as isize));
    }
    lines.push(rule("└", "┴", "┘"));
    lines.join("\n")
}

/// 键值网格：[(标签,值)] 排成 cols 列，标签/值列各自对齐
pub fn grid(pairs: &[(&str, String)], cols: usize) -> String {
    let n = pairs.len();
    if n == 0 {
        return String::new();
    }
    let per = n.div_ceil(cols);
    let lw = pairs.iter().map(|(k, _)| disp_width(k)).max().unwrap_or(0);
    let vw = pairs.iter().map(|(_, v)| disp_width(v)).max().unwrap_or(0);
    let indent = "  ";
    let mut lines = Vec::new();
    for row in 0..per {
        let mut cells = Vec::new();
        for col in 0..cols {
            let idx = col * per + row;
            if idx < n {
                let (k, v) = &pairs[idx];
                cells.push(format!(
                    "{}{}  {}",
                    indent,
                    pad(k, lw, "left"),
                    pad(v, vw, "right")
                ));
            } else {
                cells.push(" ".repeat(2 + lw + 2 + vw));
            }
        }
        lines.push(cells.join("  ").trim_end().to_string());
    }
    lines.join("\n")
}

/// 分隔线 rule（width=52, ch=─, 可带标题）
pub fn rule(width: usize, title: Option<&str>) -> String {
    match title {
        Some(t) => {
            let head = format!("── {} ", t);
            let w = width.saturating_sub(disp_width(&head));
            format!("{}{}", head, "─".repeat(w))
        }
        None => "─".repeat(width),
    }
}

/// Python round(x)（banker's / half-to-even）—— 图形采样索引与 y 映射必须对齐
pub fn py_round(x: f64) -> f64 {
    let f = x.floor();
    let frac = x - f;
    if frac > 0.5 {
        f + 1.0
    } else if frac < 0.5 || (f as i64) % 2 == 0 {
        f
    } else {
        f + 1.0
    }
}

/// Python str(float) 最小等价：整值补 .0（1.0 -> "1.0"，Rust Display 丢 .0）
pub fn fmt_py_float(v: f64) -> String {
    if v.is_finite() && v == v.trunc() && v.abs() < 1e16 {
        format!("{:.1}", v)
    } else {
        format!("{v}")
    }
}

/// 侧边栏密度档：宿主特征 DSH_LAUNCHER 且 stdout 为 tty —— 双条件保证
/// 管道/测试环境永不触发（golden 默认值零影响；2026-09-23 侧边栏开发 P1）
pub fn sidebar_compact() -> bool {
    std::env::var_os("DSH_LAUNCHER").is_some()
        && std::io::IsTerminal::is_terminal(&std::io::stdout())
}

/// P0 块高度硬上限（保险丝）：单块人读输出超 cap 行截断并标注。
/// 现状最大块 journal 52 行 < 60 恒不触发 —— 防未来新视图爆屏/转录膨胀。
pub fn cap_block(text: &str, cap: usize) -> String {
    let total = text.lines().count();
    if total <= cap {
        return text.to_string();
    }
    let kept: Vec<&str> = text.lines().take(cap).collect();
    let nl = String::from(char::from_u32(10).unwrap());
    let mut out = kept.join(&nl);
    out.push(char::from_u32(10).unwrap());
    out.push_str(&format!("…（共 {total} 行已截断；完整数据用 --json）"));
    out
}
