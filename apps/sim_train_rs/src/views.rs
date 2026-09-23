//! 领域视图 —— 对齐 views.py：状态/结算/报表/K线/成交的人读渲染（CLI 与 TUI 共用）。
//! 只负责「把已有数据排成人看的形状」，零业务逻辑（三条硬性约定之一）。
//! 输入统一为 JSON Value（与 --json 数据同源 —— 人机双接口共用同一数据）。
#![allow(dead_code)] // candles/trades/help/线型常量等面板件待 console/tui 批次接线

use serde_json::Value;

use crate::render::{
    Palette, fmt_int, fmt_money, fmt_pct, fmt_price, fmt_vol, grid, group_fixed, pad, py_round,
    table,
};

pub const SIDE_CN: [(&str, &str); 2] = [("buy", "买入"), ("sell", "卖出")];
pub const FREQ_CN: [(&str, &str); 6] = [
    ("day", "日线"),
    ("1min", "1分钟"),
    ("5min", "5分钟"),
    ("15min", "15分钟"),
    ("30min", "30分钟"),
    ("60min", "60分钟"),
];

pub fn freq_cn(freq: &str) -> &str {
    FREQ_CN
        .iter()
        .find(|(k, _)| *k == freq)
        .map(|(_, v)| *v)
        .unwrap_or(freq)
}

pub fn side_cn(side: &str) -> &str {
    SIDE_CN
        .iter()
        .find(|(k, _)| *k == side)
        .map(|(_, v)| *v)
        .unwrap_or(side)
}

/// 约束标签回调（bars/candles 的 flags_of）
type FlagsOf<'a> = Option<&'a dyn Fn(&Value) -> Vec<String>>;

/// 着色意图（跨绘图阶段传递，渲染末端由 Palette 落地）
#[derive(Clone, Copy, PartialEq)]
pub enum Style {
    None,
    Bold,
    Dim,
    Red,
    Green,
    Yellow,
    Cyan,
    Blue,
}

impl Palette {
    /// 按 Style 上色（None/未知 = 原文）
    pub fn apply(&self, st: Style, s: &str) -> String {
        match st {
            Style::None => s.to_string(),
            Style::Bold => self.bold(s),
            Style::Dim => self.dim(s),
            Style::Red => self.red(s),
            Style::Green => self.green(s),
            Style::Yellow => self.yellow(s),
            Style::Cyan => self.cyan(s),
            Style::Blue => self.blue(s),
        }
    }
}

fn vstr(v: &Value, key: &str) -> String {
    v.get(key).and_then(Value::as_str).unwrap_or("").to_string()
}

fn vopt_s(v: &Value, key: &str) -> Option<String> {
    v.get(key).and_then(Value::as_str).map(str::to_string)
}

fn vopt_f(v: &Value, key: &str) -> Option<f64> {
    v.get(key).and_then(Value::as_f64)
}

fn vopt_i(v: &Value, key: &str) -> Option<i64> {
    v.get(key).and_then(Value::as_i64)
}

/// 「简称(代码) 频率 区间」—— 标的带名字、频率说人话
pub fn title_of(cfg: &Value, code_name: &str) -> String {
    let code = vstr(cfg, "code");
    let head = if !code_name.is_empty() {
        format!("{code_name}({code})")
    } else {
        code
    };
    format!(
        "{}  {}  {}~{}",
        head,
        freq_cn(&vstr(cfg, "freq")),
        vstr(cfg, "start"),
        vstr(cfg, "end")
    )
}

/// 状态面板：会话头 + 进度行 + 键值网格
pub fn status_view(st: &Value, cfg: Option<&Value>, pal: &Palette) -> String {
    let mut head = format!("会话 {}", vstr(st, "name"));
    if let Some(cfg) = cfg {
        head.push_str("   ");
        head.push_str(&title_of(
            cfg,
            st.get("code_name").and_then(Value::as_str).unwrap_or(""),
        ));
    }
    let finished = st.get("finished").and_then(Value::as_bool).unwrap_or(false);
    let clock = vopt_s(st, "clock");
    let state = if finished {
        "已结算"
    } else if clock.is_some() {
        "进行中"
    } else {
        "未开始"
    };
    let flags: Vec<String> = st
        .get("flags")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default();
    let tag = if flags.is_empty() {
        String::new()
    } else {
        format!("   [{}]", flags.join("/"))
    };
    let ret = vopt_f(st, "return");
    let mut lines = vec![pal.bold(&head)];
    lines.push(format!(
        "  第 {} 次尝试 · {state} · 时钟 {} · 已揭示 {}/{} 根{tag} · rev {}",
        vopt_i(st, "attempt").unwrap_or(0),
        clock.clone().unwrap_or_else(|| "-".into()),
        vopt_i(st, "revealed").unwrap_or(0),
        vopt_i(st, "total_bars").unwrap_or(0),
        vopt_i(st, "rev").unwrap_or(0),
    ));
    let items: Vec<(&str, String)> = vec![
        ("现金", fmt_money(vopt_f(st, "cash"), 2)),
        ("持仓", format!("{} 股", fmt_int(vopt_i(st, "qty")))),
        ("可卖", format!("{} 股", fmt_int(vopt_i(st, "sellable")))),
        ("均价", fmt_price(vopt_f(st, "avg_cost"), 4)),
        ("最新价", fmt_price(vopt_f(st, "last_close"), 2)),
        ("总资产", fmt_money(vopt_f(st, "equity"), 2)),
        ("收益", pal.sign(ret, &fmt_pct(ret, 2, true))),
        ("成交", format!("{} 笔", fmt_int(vopt_i(st, "trades")))),
    ];
    lines.push(grid(&items, 2));
    lines.join("\n")
}

/// K 线表格（含涨跌幅着色与标记列）
pub fn bars_view(
    bars: &[Value],
    flags_of: FlagsOf,
    pal: &Palette,
    limit: usize,
    title: &str,
) -> String {
    let start = bars.len().saturating_sub(limit);
    let shown = &bars[start..];
    let mut rows: Vec<Vec<String>> = Vec::new();
    let mut changes: Vec<Option<f64>> = Vec::new();
    let mut prev: Option<f64> = None;
    for b in shown {
        let close = vopt_f(b, "close");
        changes.push(match (prev, close) {
            (Some(p), Some(c)) if p != 0.0 => Some(c / p - 1.0),
            _ => None,
        });
        prev = close;
        let flags = flags_of.map(|f| f(b)).unwrap_or_default();
        rows.push(vec![
            vstr(b, "time"),
            fmt_price(vopt_f(b, "open"), 2),
            fmt_price(vopt_f(b, "high"), 2),
            fmt_price(vopt_f(b, "low"), 2),
            fmt_price(close, 2),
            fmt_vol(vopt_f(b, "vol")),
            flags.join("/"),
        ]);
    }
    let paint = |ri: isize, ci: usize, text: &str| -> String {
        if ri < 0 {
            return pal.bold(text);
        }
        let ri = ri as usize;
        if ci == 4
            && let Some(chg) = changes.get(ri).copied().flatten()
        {
            return pal.sign(Some(chg), text);
        }
        if ci == 6 && !text.trim().is_empty() {
            return pal.yellow(text);
        }
        text.to_string()
    };
    table(
        &["时间", "开", "高", "低", "收", "量", "标记"],
        &rows,
        &["left", "right", "right", "right", "right", "right", "left"],
        Some(&paint),
        Some(&pal.dim(title)),
    )
}

// ---------------- 曲线常量（对齐 views.py） ----------------
pub const CURVE_MARKS: [&str; 5] = ["*", "o", "x", "+", "#"];
pub const CURVE_COLORS: [&str; 5] = ["cyan", "yellow", "blue", "red", "green"];
pub const CURVE_LINES: [(&str, &str); 5] =
    [("━", "┃"), ("─", "│"), ("═", "║"), ("┅", "┇"), ("┉", "┋")];
pub const CURVE_STYLES: [&str; 3] = ["braille", "line", "quarter"];

const BRAILLE_BITS: [((usize, usize), u8); 8] = [
    ((0, 0), 0x01),
    ((1, 0), 0x08),
    ((0, 1), 0x02),
    ((1, 1), 0x10),
    ((0, 2), 0x04),
    ((1, 2), 0x20),
    ((0, 3), 0x40),
    ((1, 3), 0x80),
];
const QUARTER_BITS: [((usize, usize), u8); 4] =
    [((0, 0), 1), ((1, 0), 2), ((0, 1), 4), ((1, 1), 8)];
const QUARTER_CH: [&str; 16] = [
    " ", "▘", "▝", "▀", "▖", "▌", "▞", "▛", "▗", "▚", "▐", "▜", "▄", "▙", "▟", "█",
];

/// 蜡烛图（人读形态）—— 形状即语义：阳 ▓ / 阴 █ / 平 ━ / 影 │ / 无价 ?；
/// 每根 2 列（实体+间隔），总宽超 max_width 自动收敛；对齐 candles_view。
pub fn candles_view(
    bars: &[Value],
    flags_of: FlagsOf,
    pal: &Palette,
    limit: usize,
    title: &str,
    height: usize,
    max_width: usize,
) -> String {
    let mut shown: Vec<Value> = bars[bars.len().saturating_sub(limit)..].to_vec();
    if shown.is_empty() {
        return pal.dim("  （无 K 线）");
    }
    let cap = 3.max(max_width.div_ceil(2));
    if shown.len() > cap {
        let start = shown.len() - cap;
        shown = shown[start..].to_vec();
    }
    let n = shown.len();
    let width = 2 * n - 1;
    let d10 = |b: &Value| -> String {
        let t = vstr(b, "time");
        t.chars().take(10).collect()
    };
    let lows: Vec<Option<f64>> = shown.iter().map(|b| vopt_f(b, "low")).collect();
    let highs: Vec<Option<f64>> = shown.iter().map(|b| vopt_f(b, "high")).collect();
    let ok: Vec<usize> = (0..n)
        .filter(|&i| lows[i].is_some() && highs[i].is_some())
        .collect();
    if ok.is_empty() {
        return pal.dim("  （K 线价格为空，无法绘图 —— 用 bars 看表格）");
    }
    let mut pmax = f64::MIN;
    let mut pmin = f64::MAX;
    for &i in &ok {
        pmax = pmax.max(highs[i].unwrap());
        pmin = pmin.min(lows[i].unwrap());
    }
    if pmax <= pmin {
        pmax = pmin + (pmin.abs() * 0.01).max(0.01);
    }
    let span = pmax - pmin;
    let h = 3.max(height);
    let y = |price: f64| -> usize {
        let r = py_round((pmax - price) / span * (h as f64 - 1.0));
        (r.max(0.0) as usize).min(h - 1)
    };
    let mut ch: Vec<Vec<char>> = vec![vec![' '; width]; h];
    let mut pk: Vec<Vec<Style>> = vec![vec![Style::None; width]; h];
    for (i, b) in shown.iter().enumerate() {
        let col = 2 * i;
        let (o, c, hi, lo) = (vopt_f(b, "open"), vopt_f(b, "close"), highs[i], lows[i]);
        let (Some(o), Some(c), Some(hi), Some(lo)) = (o, c, hi, lo) else {
            let mid = h / 2;
            ch[mid][col] = '?';
            pk[mid][col] = Style::Dim;
            continue;
        };
        let up = c >= o;
        let body = if c == o {
            '━'
        } else if up {
            '▓'
        } else {
            '█'
        };
        let st = if c == o {
            Style::Dim
        } else if up {
            Style::Red
        } else {
            Style::Green
        };
        for r in y(hi)..=y(lo) {
            ch[r][col] = '│';
            pk[r][col] = Style::Dim;
        }
        for r in y(o.max(c))..=y(o.min(c)) {
            ch[r][col] = body;
            pk[r][col] = st;
        }
    }
    let last_close = shown.iter().rev().find_map(|b| vopt_f(b, "close"));
    let has_last = last_close.is_some();
    let ylast = last_close.map(y).unwrap_or(0);
    let mut tags: Vec<Option<String>> = vec![None; h];
    tags[0] = Some(fmt_price(Some(pmax), 2));
    tags[h - 1] = Some(fmt_price(Some(pmin), 2));
    if has_last {
        tags[ylast] = Some(format!("{} *", fmt_price(last_close, 2)));
    }
    let axw = tags
        .iter()
        .flatten()
        .map(|t| t.chars().count())
        .max()
        .unwrap_or(0);
    let mut lines = vec![pal.bold(title)];
    lines.push(pal.dim(&format!(
        "  {} ~ {} · {} 根   高 {}  低 {}  最新 {}",
        d10(&shown[0]),
        d10(&shown[n - 1]),
        n,
        fmt_price(Some(pmax), 2),
        fmt_price(Some(pmin), 2),
        fmt_price(last_close, 2),
    )));
    for r in 0..h {
        let row: String = ch[r]
            .iter()
            .zip(pk[r].iter())
            .map(|(c0, p0)| pal.apply(*p0, &c0.to_string()))
            .collect();
        let tag = tags[r].clone().unwrap_or_default();
        lines.push(
            format!("  {}  {}", row, pad(&tag, axw, "right"))
                .trim_end()
                .to_string(),
        );
    }
    // 时间轴：首/中/尾，占位冲突即放弃（不重叠）
    let mut lab: Vec<char> = vec![' '; width];
    let put = |lab: &mut Vec<char>, start: i64, text: &str| -> bool {
        let tl: Vec<char> = text.chars().collect();
        if start < 0 || start as usize + tl.len() > width {
            return false;
        }
        for k in 0..tl.len() {
            if lab[start as usize + k] != ' ' {
                return false;
            }
        }
        for (k, c0) in tl.iter().enumerate() {
            lab[start as usize + k] = *c0;
        }
        true
    };
    let short = |b: &Value| -> String { d10(b).chars().skip(5).collect() };
    let t0 = short(&shown[0]);
    let t1 = short(&shown[n - 1]);
    let tm = short(&shown[n / 2]);
    put(&mut lab, 0, &t0);
    put(&mut lab, width as i64 - t1.chars().count() as i64, &t1);
    let mid = 2 * (n / 2) as i64 - (tm.chars().count() as i64 - 1) / 2;
    put(&mut lab, mid, &tm);
    lines.push(pal.dim(&format!("  {}", lab.iter().collect::<String>().trim_end())));
    if let Some(ff) = flags_of {
        let mut fmap: Vec<(usize, Vec<String>)> = Vec::new();
        for (i, b) in shown.iter().enumerate() {
            let fl = ff(b);
            if !fl.is_empty() {
                fmap.push((i, fl));
            }
        }
        if !fmap.is_empty() {
            let mut m: Vec<char> = vec![' '; width];
            for (i, _) in &fmap {
                m[2 * (*i)] = '▲';
            }
            lines.push(pal.yellow(&format!("  {}", m.iter().collect::<String>())));
            let detail: Vec<String> = fmap
                .iter()
                .map(|(i, fl)| format!("{} {}", short(&shown[*i]), fl.join("/")))
                .collect();
            lines.push(pal.yellow(&format!("  标记 {}", detail.join("；"))));
        }
    }
    lines.join("\n")
}

// ---------------- 曲线栅格化 ----------------

fn line_plot(
    series: &[Value],
    height: usize,
    width: usize,
    lo: f64,
    hi: f64,
    base: Option<f64>,
) -> (Vec<Vec<char>>, Vec<Vec<Option<i64>>>) {
    let t_len = series[0]["points"].as_array().map(|a| a.len()).unwrap_or(0);
    let mut gr: Vec<Vec<char>> = vec![vec![' '; width]; height];
    let mut own: Vec<Vec<Option<i64>>> = vec![vec![None; width]; height];
    let ypos = |v: f64| -> usize {
        let r = py_round((hi - v) / (hi - lo) * (height as f64 - 1.0));
        (r.max(0.0) as usize).min(height - 1)
    };
    if let Some(b) = base {
        let yb = ypos(b);
        for c in 0..width {
            gr[yb][c] = '┈';
            own[yb][c] = Some(-1);
        }
    }
    #[allow(clippy::too_many_arguments)]
    fn put(
        gr: &mut [Vec<char>],
        own: &mut [Vec<Option<i64>>],
        r: usize,
        c: usize,
        ch: char,
        si: i64,
        height: usize,
        width: usize,
    ) {
        if r >= height || c >= width {
            return;
        }
        let cur = own[r][c];
        if cur.is_none() || cur == Some(-1) {
            gr[r][c] = ch;
            own[r][c] = Some(si);
        }
        // 重合处保留先画的线（不打标记，避免噪声）
    }
    for (si, s) in series.iter().enumerate() {
        let pts = s["points"].as_array().cloned().unwrap_or_default();
        let si = si as i64;
        let ys: Vec<usize> = (0..width)
            .map(|c| {
                let idx = py_round(c as f64 * (t_len as f64 - 1.0) / (width as f64 - 1.0));
                let v = pts
                    .get(idx.max(0.0) as usize)
                    .and_then(|p| p.get(1))
                    .and_then(Value::as_f64)
                    .unwrap_or(1.0);
                ypos(v)
            })
            .collect();
        for c in 0..width - 1 {
            let (y0, y1) = (ys[c], ys[c + 1]);
            let dy = y1 as i64 - y0 as i64;
            if dy == 0 {
                put(&mut gr, &mut own, y0, c, '─', si, height, width);
            } else if dy.abs() == 1 {
                put(
                    &mut gr,
                    &mut own,
                    y0,
                    c,
                    if dy > 0 { '╲' } else { '╱' },
                    si,
                    height,
                    width,
                );
            } else {
                put(&mut gr, &mut own, y0, c, '│', si, height, width);
                let (a, b) = if y0 < y1 { (y0, y1) } else { (y1, y0) };
                for yy in (a + 1)..b {
                    put(&mut gr, &mut own, yy, c, '│', si, height, width);
                }
            }
        }
        put(
            &mut gr,
            &mut own,
            ys[width - 1],
            width - 1,
            '─',
            si,
            height,
            width,
        );
    }
    (gr, own)
}

#[allow(clippy::too_many_arguments)]
fn dot_plot(
    series: &[Value],
    height: usize,
    width: usize,
    lo: f64,
    hi: f64,
    base: Option<f64>,
    kind: &str,
    bold: bool,
) -> (Vec<Vec<char>>, Vec<Vec<Option<i64>>>) {
    let dw = width * 2;
    let dh = height * if kind == "braille" { 4 } else { 2 };
    let mut own: Vec<Vec<Option<i64>>> = vec![vec![None; dw]; dh];
    let dyv = |v: f64| -> usize {
        let r = py_round((hi - v) / (hi - lo) * (dh as f64 - 1.0));
        (r.max(0.0) as usize).min(dh - 1)
    };
    if let Some(b) = base {
        let yb = dyv(b);
        for cell in own[yb].iter_mut() {
            *cell = Some(-1);
        }
    }
    let t_len = series[0]["points"].as_array().map(|a| a.len()).unwrap_or(0);
    for (si, s) in series.iter().enumerate() {
        let pts = s["points"].as_array().cloned().unwrap_or_default();
        let si = si as i64;
        let mut prev: Option<(usize, usize)> = None;
        for c in 0..width {
            let idx = py_round(c as f64 * (t_len as f64 - 1.0) / (width as f64 - 1.0));
            let v = pts
                .get(idx.max(0.0) as usize)
                .and_then(|p| p.get(1))
                .and_then(Value::as_f64)
                .unwrap_or(1.0);
            let x0 = c * 2;
            let y0 = dyv(v);
            match prev {
                None => {
                    if own[y0][x0].is_none() || own[y0][x0] == Some(-1) {
                        own[y0][x0] = Some(si);
                    }
                }
                Some((px, py)) => {
                    let steps = x0.abs_diff(px).max(y0.abs_diff(py)).max(1);
                    for k in 0..=steps {
                        let t = k as f64 / steps as f64;
                        let xx = py_round(px as f64 + (x0 as f64 - px as f64) * t) as usize;
                        let yy = py_round(py as f64 + (y0 as f64 - py as f64) * t) as usize;
                        let xs: Vec<usize> = if kind == "braille" {
                            vec![xx]
                        } else {
                            vec![xx, xx + 1]
                        };
                        let ysv: Vec<usize> = if bold { vec![yy, yy + 1] } else { vec![yy] };
                        for &ddx in &xs {
                            for &ddy in &ysv {
                                if ddx < dw
                                    && ddy < dh
                                    && (own[ddy][ddx].is_none() || own[ddy][ddx] == Some(-1))
                                {
                                    own[ddy][ddx] = Some(si);
                                }
                            }
                        }
                    }
                }
            }
            prev = Some((x0, y0));
        }
    }
    let mut gr: Vec<Vec<char>> = vec![vec![' '; width]; height];
    let mut owners: Vec<Vec<Option<i64>>> = vec![vec![None; width]; height];
    let bits: &[((usize, usize), u8)] = if kind == "braille" {
        &BRAILLE_BITS
    } else {
        &QUARTER_BITS
    };
    let ystep = if kind == "braille" { 4 } else { 2 };
    for cy in 0..height {
        for cx in 0..width {
            let mut mask: u8 = 0;
            let mut owner: Option<i64> = None;
            for ((bx, by), bit) in bits {
                let x = cx * 2 + bx;
                let y = cy * ystep + by;
                if let Some(o) = own[y][x] {
                    mask |= bit;
                    if o >= 0 {
                        owner = Some(o);
                    }
                }
            }
            if mask != 0 {
                gr[cy][cx] = if kind == "braille" {
                    char::from_u32(0x2800 + mask as u32).unwrap_or(' ')
                } else {
                    QUARTER_CH[mask as usize].chars().next().unwrap_or(' ')
                };
                owners[cy][cx] = owner;
            }
        }
    }
    (gr, owners)
}

/// 时间轴：首/中/尾日期，占位冲突自动让位
fn axis_line(points: &[Value], width: usize) -> String {
    let n = points.len();
    if n == 0 {
        return String::new();
    }
    let mut lab: Vec<char> = vec![' '; width];
    let put = |lab: &mut Vec<char>, start: i64, text: &str| -> bool {
        let tl: Vec<char> = text.chars().collect();
        if start < 0 || start as usize + tl.len() > width {
            return false;
        }
        for k in 0..tl.len() {
            if lab[start as usize + k] != ' ' {
                return false;
            }
        }
        for (k, c0) in tl.iter().enumerate() {
            lab[start as usize + k] = *c0;
        }
        true
    };
    let dt = |i: usize| -> String {
        let t = points[i].get(0).and_then(Value::as_str).unwrap_or("");
        t.chars().take(10).skip(5).collect()
    };
    put(&mut lab, 0, &dt(0));
    put(
        &mut lab,
        width as i64 - dt(n - 1).chars().count() as i64,
        &dt(n - 1),
    );
    if n > 1 {
        let mid = n / 2;
        let pos = py_round(mid as f64 * (width as f64 - 1.0) / (n as f64 - 1.0)) as i64
            - (dt(mid).chars().count() as i64 - 1) / 2;
        put(&mut lab, pos, &dt(mid));
    }
    lab.iter().collect::<String>().trim_end().to_string()
}

fn style_of(name: &str) -> Style {
    match name {
        "cyan" => Style::Cyan,
        "yellow" => Style::Yellow,
        "blue" => Style::Blue,
        "red" => Style::Red,
        "green" => Style::Green,
        _ => Style::Cyan,
    }
}

/// 多标的净值曲线（终端栅格化，三风格；对齐 curve_view）
#[allow(clippy::too_many_arguments)]
pub fn curve_view(
    series: &[Value],
    pal: &Palette,
    height: usize,
    width: usize,
    title: &str,
    base: f64,
    stacked: bool,
    style: &str,
) -> String {
    if series.is_empty() {
        return pal.dim("  （无数据）");
    }
    let t_len = series[0]["points"].as_array().map(|a| a.len()).unwrap_or(0);
    if t_len < 2 {
        return pal.dim("  （区间内不足 2 个点，无法画曲线）");
    }
    let mut vals: Vec<f64> = Vec::new();
    for s in series {
        if let Some(pts) = s.get("points").and_then(Value::as_array) {
            for p in pts {
                if let Some(v) = p.get(1).and_then(Value::as_f64) {
                    vals.push(v);
                }
            }
        }
    }
    vals.push(base);
    let mut lo = f64::MAX;
    let mut hi = f64::MIN;
    for v in &vals {
        lo = lo.min(*v);
        hi = hi.max(*v);
    }
    if hi <= lo {
        hi = lo + 0.01;
    }
    let pad_v = (hi - lo) * 0.06;
    lo -= pad_v;
    hi += pad_v;
    let w = 24.max(width);
    let style = if CURVE_STYLES.contains(&style) {
        style
    } else {
        "braille"
    };

    let raster = |sub: &[Value], h: usize| -> (Vec<Vec<char>>, Vec<Vec<Option<i64>>>) {
        if style == "line" {
            line_plot(sub, h, w, lo, hi, Some(base))
        } else {
            dot_plot(sub, h, w, lo, hi, Some(base), style, true)
        }
    };
    let color_fn =
        |s: &Value| -> Style { style_of(s.get("color").and_then(Value::as_str).unwrap_or("cyan")) };
    let legend = |s: &Value| -> String {
        let st = color_fn(s);
        let mark = pal.apply(st, "●");
        let code = vstr(s, "code");
        let nm = vstr(s, "name");
        let base_price = vopt_f(s, "base_price");
        let lp = vopt_f(s, "last_price");
        let nm_disp = if nm.is_empty() {
            code.clone()
        } else {
            format!("{code} {nm}")
        };
        let px = match (base_price, lp) {
            (Some(bp), Some(l)) => format!("{} → {}", group_fixed(bp, 2), group_fixed(l, 2)),
            _ => format!("净值 {:.3}", vopt_f(s, "last").unwrap_or(1.0)),
        };
        format!(
            "  {} {}  {}（{}）   最大回撤 {}   净值高 {:.3} 低 {:.3}",
            mark,
            nm_disp,
            px,
            fmt_pct(vopt_f(s, "total_return"), 2, true),
            fmt_pct(vopt_f(s, "max_drawdown"), 2, false),
            vopt_f(s, "high").unwrap_or(0.0),
            vopt_f(s, "low").unwrap_or(0.0),
        )
    };
    let paint_grid = |grid: &[Vec<char>], owners: &[Vec<Option<i64>>]| -> Vec<String> {
        let mut rows = Vec::new();
        for cy in 0..grid.len() {
            let mut cells = String::new();
            for cx in 0..w {
                let c0 = grid[cy][cx];
                if c0 == ' ' {
                    cells.push(c0);
                    continue;
                }
                match owners[cy][cx] {
                    Some(o) if o >= 0 => {
                        let s = &series[o as usize];
                        cells.push_str(&pal.apply(color_fn(s), &c0.to_string()));
                    }
                    _ => cells.push_str(&pal.dim(&c0.to_string())),
                }
            }
            rows.push(format!("  {}", cells.trim_end()));
        }
        rows
    };
    let mut lines = vec![pal.bold(title)];
    if stacked || (!pal.enabled && series.len() > 1) {
        for s in series.iter() {
            let one = std::slice::from_ref(s);
            let (g, o) = raster(one, 5);
            lines.extend(paint_grid(&g, &o));
            lines.push(legend(s));
        }
        let why = if stacked {
            "分栏模式"
        } else {
            "无色终端：已按标的分栏"
        };
        lines.push(pal.dim(&format!("  （{why}；共用纵轴 {lo:.3}~{hi:.3}）")));
    } else {
        let h = 6.max(height);
        let (g, o) = raster(series, h);
        let mut labels: Vec<Option<String>> = vec![None; h];
        for k in 0..5 {
            let r = py_round(k as f64 * (h as f64 - 1.0) / 4.0) as usize;
            labels[r] = Some(format!("{:.3}", hi - (hi - lo) * k as f64 / 4.0));
        }
        let axw = labels
            .iter()
            .flatten()
            .map(|v| v.chars().count())
            .max()
            .unwrap_or(0);
        for cy in 0..h {
            let mut cells = String::new();
            for cx in 0..w {
                let c0 = g[cy][cx];
                if c0 == ' ' {
                    cells.push(c0);
                    continue;
                }
                match o[cy][cx] {
                    Some(v) if v >= 0 => {
                        let s = &series[v as usize];
                        cells.push_str(&pal.apply(color_fn(s), &c0.to_string()));
                    }
                    _ => cells.push_str(&pal.dim(&c0.to_string())),
                }
            }
            let lb = labels[cy].clone().unwrap_or_default();
            lines.push(format!("{} │{}", pad(&lb, axw, "right"), cells.trim_end()));
        }
        let pts0 = series[0]
            .get("points")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        lines.push(format!(
            "{} └{}",
            " ".repeat(axw),
            pal.dim(&axis_line(&pts0, w))
        ));
        for s in series.iter() {
            lines.push(legend(s));
        }
        let hint = match style {
            "line" => "线框 ─ ╱ ╲ │",
            "quarter" => "四分之一块（实心）",
            _ => "Braille 点阵 + 线宽 2 点",
        };
        lines.push(pal.dim(&format!(
            "  （{hint}；┈ = 起点基准 1.000；两线重叠处显示先列标的）"
        )));
    }
    if t_len as f64 > w as f64 * 1.5 {
        lines.push(pal.dim(&format!(
            "  （{} 个点压进 {} 列；看细节可加宽，如 --width {}）",
            t_len,
            w,
            200.min(t_len)
        )));
    }
    lines.join("\n")
}

/// 成交表（红买绿卖、盈亏按正负色）
pub fn trades_view(trades: &[Value], pal: &Palette, title: &str) -> String {
    let mut rows: Vec<Vec<String>> = Vec::new();
    for t in trades {
        let pnl = t.get("pnl").and_then(Value::as_f64);
        rows.push(vec![
            vstr(t, "time"),
            side_cn(t.get("side").and_then(Value::as_str).unwrap_or("")).to_string(),
            fmt_int(vopt_i(t, "qty")),
            fmt_price(vopt_f(t, "price"), 4),
            fmt_money(vopt_f(t, "fee"), 2),
            if pnl.is_none() {
                "-".into()
            } else {
                fmt_money(pnl, 2)
            },
            vstr(t, "note"),
        ]);
    }
    let paint = |ri: isize, ci: usize, text: &str| -> String {
        if ri < 0 {
            return pal.bold(text);
        }
        let ri = ri as usize;
        if ci == 1 {
            return if trades[ri].get("side").and_then(Value::as_str) == Some("buy") {
                pal.red(text)
            } else {
                pal.green(text)
            };
        }
        if ci == 5 && text.trim() != "-" {
            let pnl = trades[ri].get("pnl").and_then(Value::as_f64).unwrap_or(0.0);
            return pal.sign(Some(pnl), text);
        }
        text.to_string()
    };
    table(
        &["时间", "方向", "数量", "价格", "费用", "盈亏", "备注"],
        &rows,
        &["left", "left", "right", "right", "right", "right", "left"],
        Some(&paint),
        Some(&pal.dim(title)),
    )
}

/// 结算面板
pub fn result_view(r: &Value, pal: &Palette) -> String {
    let win_rate = r.get("win_rate").and_then(Value::as_f64);
    let win = if win_rate.is_some() {
        format!("，胜率 {}", fmt_pct(win_rate, 0, false))
    } else {
        String::new()
    };
    let period = r
        .get("period")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let p0 = period.first().and_then(Value::as_str).unwrap_or("-");
    let p1 = period.get(1).and_then(Value::as_str).unwrap_or("-");
    let mut lines = vec![pal.bold(&format!(
        "结算（第 {} 次尝试）",
        vopt_i(r, "attempt").unwrap_or(0)
    ))];
    lines.push(format!(
        "  区间 {p0} ~ {p1}   共 {} 根",
        vopt_i(r, "bars").unwrap_or(0)
    ));
    let items: Vec<(&str, String)> = vec![
        ("初始资金", fmt_money(vopt_f(r, "capital"), 2)),
        ("最终权益", fmt_money(vopt_f(r, "final_equity"), 2)),
        (
            "收益",
            pal.sign(
                vopt_f(r, "total_return"),
                &fmt_pct(vopt_f(r, "total_return"), 2, true),
            ),
        ),
        (
            "同期买入持有",
            pal.sign(
                vopt_f(r, "buy_hold_return"),
                &fmt_pct(vopt_f(r, "buy_hold_return"), 2, true),
            ),
        ),
        (
            "超额",
            pal.sign(vopt_f(r, "excess"), &fmt_pct(vopt_f(r, "excess"), 2, true)),
        ),
        ("最大回撤", fmt_pct(vopt_f(r, "max_drawdown"), 2, false)),
        (
            "成交",
            format!(
                "{} 笔（往返 {}{}）",
                fmt_int(vopt_i(r, "trades")),
                fmt_int(vopt_i(r, "round_trips")),
                win
            ),
        ),
        (
            "已实现盈亏",
            pal.sign(
                vopt_f(r, "realized_pnl"),
                &fmt_money(vopt_f(r, "realized_pnl"), 2),
            ),
        ),
        ("累计费用", fmt_money(vopt_f(r, "total_fees"), 2)),
        (
            "结算时间",
            vopt_s(r, "finished_at").unwrap_or_else(|| "-".into()),
        ),
    ];
    lines.push(grid(&items, 2));
    lines.join("\n")
}

pub const REPORT_HEADERS: [&str; 12] = [
    "次",
    "区间",
    "根数",
    "收益",
    "买入持有",
    "超额",
    "回撤",
    "成交",
    "往返",
    "胜率",
    "费用",
    "状态",
];
pub const REPORT_ALIGNS: [&str; 12] = [
    "right", "left", "right", "right", "right", "right", "right", "right", "right", "right",
    "right", "left",
];

/// 一次尝试 → 报表单元格（人读表格与 CSV 导出共用同一格式化）
pub fn report_cells(r: &Value) -> Vec<String> {
    let period = r
        .get("period")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let period_s = if period.is_empty() {
        "-".to_string()
    } else {
        let parts: Vec<String> = period
            .iter()
            .map(|x| match x {
                Value::String(s) => s.clone(),
                other => other.to_string(),
            })
            .collect();
        parts.join(" ~ ")
    };
    vec![
        fmt_int(vopt_i(r, "attempt")),
        period_s,
        fmt_int(vopt_i(r, "bars")),
        fmt_pct(vopt_f(r, "return"), 2, true),
        fmt_pct(vopt_f(r, "buy_hold"), 2, true),
        fmt_pct(vopt_f(r, "excess"), 2, true),
        fmt_pct(vopt_f(r, "mdd"), 2, false),
        fmt_int(vopt_i(r, "trades")),
        fmt_int(vopt_i(r, "round_trips")),
        fmt_pct(vopt_f(r, "win_rate"), 0, false),
        fmt_money(vopt_f(r, "fees"), 2),
        if r.get("live").and_then(Value::as_bool).unwrap_or(false) {
            "进行中".to_string()
        } else {
            "已结算".to_string()
        },
    ]
}

/// 尝试对比报表（含汇总行）
pub fn report_view(
    rows: &[Value],
    name: Option<&str>,
    cfg: Option<&Value>,
    pal: &Palette,
    code_name: &str,
) -> String {
    let body: Vec<Vec<String>> = rows.iter().map(report_cells).collect();
    let paint = |ri: isize, ci: usize, text: &str| -> String {
        if ri < 0 {
            return pal.bold(text);
        }
        let ri = ri as usize;
        if ci == 3 {
            return pal.sign(vopt_f(&rows[ri], "return"), text);
        }
        if ci == 5 {
            return pal.sign(vopt_f(&rows[ri], "excess"), text);
        }
        if ci == 11
            && rows[ri]
                .get("live")
                .and_then(Value::as_bool)
                .unwrap_or(false)
        {
            return pal.yellow(text);
        }
        text.to_string()
    };
    let mut head = "尝试对比".to_string();
    if let Some(n) = name
        && !n.is_empty()
    {
        head.push_str(&format!("：{n}"));
    }
    if let Some(c) = cfg {
        head.push_str("   ");
        head.push_str(&title_of(c, code_name));
    }
    let mut out = vec![
        pal.bold(&head),
        table(&REPORT_HEADERS, &body, &REPORT_ALIGNS, Some(&paint), None),
    ];
    let done: Vec<&Value> = rows
        .iter()
        .filter(|r| {
            !r.get("live").and_then(Value::as_bool).unwrap_or(false)
                && vopt_f(r, "return").is_some()
        })
        .collect();
    if !done.is_empty() {
        let rets: Vec<f64> = done.iter().filter_map(|r| vopt_f(r, "return")).collect();
        let avg = rets.iter().sum::<f64>() / rets.len() as f64;
        let best = *done
            .iter()
            .max_by(|a, b| {
                vopt_f(a, "return")
                    .partial_cmp(&vopt_f(b, "return"))
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
            .unwrap();
        let worst = *done
            .iter()
            .min_by(|a, b| {
                vopt_f(a, "return")
                    .partial_cmp(&vopt_f(b, "return"))
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
            .unwrap();
        out.push(format!(
            "  汇总：已结算 {} 次，平均 {}，最佳 {}（第 {} 次），最差 {}（第 {} 次）",
            done.len(),
            fmt_pct(Some(avg), 2, true),
            fmt_pct(vopt_f(best, "return"), 2, true),
            vopt_i(best, "attempt").unwrap_or(0),
            fmt_pct(vopt_f(worst, "return"), 2, true),
            vopt_i(worst, "attempt").unwrap_or(0),
        ));
    }
    out.join("\n")
}

/// 会话列表表
pub fn sessions_view(items: &[Value], current: Option<&str>, pal: &Palette) -> String {
    let mut rows: Vec<Vec<String>> = Vec::new();
    for it in items {
        let nm = vstr(it, "name");
        let cn = it.get("code_name").and_then(Value::as_str).unwrap_or("");
        let c = it.get("code").and_then(Value::as_str).unwrap_or("");
        rows.push(vec![
            if Some(nm.as_str()) == current {
                "*"
            } else {
                " "
            }
            .to_string(),
            nm,
            if cn.is_empty() {
                "-".to_string()
            } else {
                cn.to_string()
            },
            if c.is_empty() {
                "-".to_string()
            } else {
                c.to_string()
            },
            freq_cn(it.get("freq").and_then(Value::as_str).unwrap_or("")).to_string(),
            fmt_int(vopt_i(it, "attempt")),
            format!(
                "{}/{}",
                it.get("revealed").and_then(Value::as_i64).unwrap_or(0),
                it.get("total_bars").and_then(Value::as_i64).unwrap_or(0)
            ),
            fmt_pct(vopt_f(it, "return"), 2, true),
            it.get("state")
                .and_then(Value::as_str)
                .unwrap_or("-")
                .to_string(),
        ]);
    }
    let paint = |ri: isize, ci: usize, text: &str| -> String {
        if ri < 0 {
            return pal.bold(text);
        }
        let ri = ri as usize;
        if ci == 7 {
            return pal.sign(vopt_f(&items[ri], "return"), text);
        }
        if ci == 0 && !text.trim().is_empty() {
            return pal.cyan(text);
        }
        text.to_string()
    };
    table(
        &[
            "", "会话", "简称", "代码", "频率", "次", "进度", "收益", "状态",
        ],
        &rows,
        &[
            "left", "left", "left", "left", "left", "right", "right", "right", "left",
        ],
        Some(&paint),
        None,
    )
}

/// 帮助（控制台）
pub fn help_view() -> String {
    "命令：n [k] 推进 k 根 · b <股数> 买入 · ba <金额> 按金额买入 · s <股数> 卖出
      f 结算 · r 重练 · rep 对比报表 · st 状态 · ? 帮助 · q 退出"
        .to_string()
}
