//! 因子（alpha）系统 —— **S2 骨架**：DSL 解析 + 因子注册表 + 静态门 + `list/show/check`。
//!
//! 本阶段**不含任何数值计算**（算子实现在 S3、面板装配在 S5、IC/bench 在 S6）。
//! S2 的目标只有一个：**把"因子定义"变成可批量校验的数据**，让 1 条写错的公式在 `alpha check`
//! 就红，而不是等到跑完 2500 万格才发现。
//!
//! 与参考实现（`HKUDS/Vibe-Trading`@`9a27a6e7`，`agent/src/factors/registry.py`）的差异，
//! 都是有意的收紧：
//! - 参考仓靠运行时 `SkipAlpha` 兜底缺列；我们**在编译期就判**列与算子是否自洽。
//! - 参考仓的 `columns_required` 是"至少需要"（实测 `alpha101_041` 声明了未使用的 `close`）；
//!   我们要求**精确覆盖**（多报冗余也报错）。
//! - 参考仓的 `min_warmup_bars` 是手填值（实测与推导值有出入：`gtja191_005` 13 vs 11、
//!   `academic_carhart_mom` 252 vs 253、`qlib158_vsumd20` 20 vs 21）⇒ 我们**只 WARN 不 FAIL**，
//!   且引擎**从不用声明值做正确性判断**，暖机一律由算子窗口递归推导。
//! - 因子定义走 **JSONL 数据文件**，不在 worker 里 import 任何代码。

use crate::alpha_ops::{self, ArgKind, WarmupKind};
use crate::alpha_panel;
use crate::emit;
use crate::{out, take_val};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashSet};
use std::fmt;
use std::path::{Path, PathBuf};

pub const DEFAULT_ZOO_DIR: &str = "E:/A-data/scripts/md_tools/alpha/zoo";
pub const MAX_DECAY_HORIZON: i64 = 512;
/// v1 只实现 A 股日线；其余值必须 **fail-closed**（不静默跳过），文案指向二期。
pub const V1_UNIVERSES: &[&str] = &["ashare"];
pub const V1_FREQS: &[&str] = &["day"];

// ════════════════════════════════════════════════════════════════ 显示宽度（硬性约定 3）
// 中文按显示宽度对齐，绝不能用 len()：两字宽的 CJK 用 len() 补位会整体错位。

fn is_wide(c: char) -> bool {
    matches!(c as u32,
        0x1100..=0x115F | 0x2E80..=0xA4CF | 0xAC00..=0xD7A3 | 0xF900..=0xFAFF
        | 0xFE30..=0xFE6F | 0xFF00..=0xFF60 | 0xFFE0..=0xFFE6 | 0x20000..=0x3FFFD)
}

fn disp_width(s: &str) -> usize {
    s.chars().map(|c| if is_wide(c) { 2 } else { 1 }).sum()
}

fn pad(s: &str, width: usize) -> String {
    let w = disp_width(s);
    format!("{s}{}", " ".repeat(width.saturating_sub(w)))
}

// ════════════════════════════════════════════════════════════════ DSL：词法 + 语法

#[derive(Debug, Clone, PartialEq)]
pub enum Expr {
    Num(f64),
    Ident(String, usize),
    Call(String, Vec<Expr>, usize),
}

#[derive(Debug, Clone)]
pub struct ParseErr {
    pub msg: String,
    pub pos: usize,
    /// DSL 里**没有变量**：窗口参数必须是整数字面量，因此不允许出现"自由标识当参数"。
    pub hint: String,
}

impl fmt::Display for ParseErr {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}（位置 {}）{}", self.msg, self.pos, self.hint)
    }
}

impl ParseErr {
    fn new(msg: impl Into<String>, pos: usize) -> Self {
        ParseErr {
            msg: msg.into(),
            pos,
            hint: String::new(),
        }
    }
    fn with_hint(msg: impl Into<String>, pos: usize, hint: impl Into<String>) -> Self {
        ParseErr {
            msg: msg.into(),
            pos,
            hint: hint.into(),
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
enum Tok {
    Ident(String),
    Num(f64),
    LP,
    RP,
    Comma,
    Plus,
    Minus,
    Star,
    Slash,
    Lt,
    Le,
    Gt,
    Ge,
    EqEq,
    Eof,
}

fn lex(src: &str) -> Result<Vec<(Tok, usize)>, ParseErr> {
    let b = src.as_bytes();
    let mut i = 0usize;
    let mut toks: Vec<(Tok, usize)> = Vec::new();
    while i < b.len() {
        let c = b[i] as char;
        if c.is_ascii_whitespace() {
            i += 1;
            continue;
        }
        let start = i;
        match c {
            '(' => {
                toks.push((Tok::LP, start));
                i += 1;
            }
            ')' => {
                toks.push((Tok::RP, start));
                i += 1;
            }
            ',' => {
                toks.push((Tok::Comma, start));
                i += 1;
            }
            '+' => {
                toks.push((Tok::Plus, start));
                i += 1;
            }
            '-' => {
                toks.push((Tok::Minus, start));
                i += 1;
            }
            '*' => {
                toks.push((Tok::Star, start));
                i += 1;
            }
            '/' => {
                toks.push((Tok::Slash, start));
                i += 1;
            }
            '<' => {
                if b.get(i + 1) == Some(&b'=') {
                    toks.push((Tok::Le, start));
                    i += 2;
                } else {
                    toks.push((Tok::Lt, start));
                    i += 1;
                }
            }
            '>' => {
                if b.get(i + 1) == Some(&b'=') {
                    toks.push((Tok::Ge, start));
                    i += 2;
                } else {
                    toks.push((Tok::Gt, start));
                    i += 1;
                }
            }
            '=' => {
                if b.get(i + 1) == Some(&b'=') {
                    toks.push((Tok::EqEq, start));
                    i += 2;
                } else {
                    return Err(ParseErr::with_hint(
                        "单个 '=' 不是比较运算符",
                        start,
                        "（本 DSL 的比较用 == / < / <= / > / >=）",
                    ));
                }
            }
            _ if c.is_ascii_digit() || c == '.' => {
                let mut j = i;
                while j < b.len() && (b[j] as char).is_ascii_digit() {
                    j += 1;
                }
                if j < b.len() && b[j] as char == '.' {
                    j += 1;
                    while j < b.len() && (b[j] as char).is_ascii_digit() {
                        j += 1;
                    }
                }
                if j < b.len() && (b[j] as char == 'e' || b[j] as char == 'E') {
                    let mut k = j + 1;
                    if k < b.len() && (b[k] as char == '+' || b[k] as char == '-') {
                        k += 1;
                    }
                    if k < b.len() && (b[k] as char).is_ascii_digit() {
                        j = k;
                        while j < b.len() && (b[j] as char).is_ascii_digit() {
                            j += 1;
                        }
                    }
                }
                let txt = &src[i..j];
                let v: f64 = txt
                    .parse()
                    .map_err(|_| ParseErr::new(format!("无法解析的数字字面量 '{txt}'"), start))?;
                toks.push((Tok::Num(v), start));
                i = j;
            }
            _ if c.is_ascii_alphabetic() || c == '_' => {
                let mut j = i;
                while j < b.len() {
                    let ch = b[j] as char;
                    if ch.is_ascii_alphanumeric() || ch == '_' {
                        j += 1;
                    } else {
                        break;
                    }
                }
                toks.push((Tok::Ident(src[i..j].to_string()), start));
                i = j;
            }
            other => {
                return Err(ParseErr::new(format!("无法识别的字符 '{other}'"), start));
            }
        }
    }
    toks.push((Tok::Eof, src.len()));
    Ok(toks)
}

struct Parser<'a> {
    toks: &'a [(Tok, usize)],
    i: usize,
}

impl<'a> Parser<'a> {
    fn peek(&self) -> &Tok {
        &self.toks[self.i].0
    }
    fn pos(&self) -> usize {
        self.toks[self.i].1
    }
    fn next(&mut self) -> (Tok, usize) {
        let t = self.toks[self.i].clone();
        if self.i + 1 < self.toks.len() {
            self.i += 1;
        }
        t
    }

    /// expr := cmp ; cmp := addsub (('<'|'<='|'>'|'>='|'==') addsub)*
    fn parse_cmp(&mut self) -> Result<Expr, ParseErr> {
        let mut lhs = self.parse_addsub()?;
        loop {
            let opname = match self.peek() {
                Tok::Lt => "lt",
                Tok::Le => "le",
                Tok::Gt => "gt",
                Tok::Ge => "ge",
                Tok::EqEq => "eq",
                _ => break,
            };
            let pos = self.pos();
            self.next();
            let rhs = self.parse_addsub()?;
            lhs = Expr::Call(opname.to_string(), vec![lhs, rhs], pos);
        }
        Ok(lhs)
    }

    fn parse_addsub(&mut self) -> Result<Expr, ParseErr> {
        let mut lhs = self.parse_muldiv()?;
        loop {
            let opname = match self.peek() {
                Tok::Plus => "add",
                Tok::Minus => "sub",
                _ => break,
            };
            let pos = self.pos();
            self.next();
            let rhs = self.parse_muldiv()?;
            lhs = Expr::Call(opname.to_string(), vec![lhs, rhs], pos);
        }
        Ok(lhs)
    }

    fn parse_muldiv(&mut self) -> Result<Expr, ParseErr> {
        let mut lhs = self.parse_unary()?;
        loop {
            let opname = match self.peek() {
                Tok::Star => "mul",
                Tok::Slash => "div",
                _ => break,
            };
            let pos = self.pos();
            self.next();
            let rhs = self.parse_unary()?;
            lhs = Expr::Call(opname.to_string(), vec![lhs, rhs], pos);
        }
        Ok(lhs)
    }

    fn parse_unary(&mut self) -> Result<Expr, ParseErr> {
        if matches!(self.peek(), Tok::Minus) {
            let pos = self.pos();
            self.next();
            let inner = self.parse_unary()?;
            return Ok(Expr::Call("neg".to_string(), vec![inner], pos));
        }
        if matches!(self.peek(), Tok::Plus) {
            // 一元加号无意义但不该静默吞掉
            return Err(ParseErr::new("不支持一元 '+'", self.pos()));
        }
        self.parse_primary()
    }

    fn parse_primary(&mut self) -> Result<Expr, ParseErr> {
        let (tok, pos) = self.next();
        match tok {
            Tok::Num(v) => Ok(Expr::Num(v)),
            Tok::Ident(name) => {
                if matches!(self.peek(), Tok::LP) {
                    self.next(); // (
                    let mut args: Vec<Expr> = Vec::new();
                    if !matches!(self.peek(), Tok::RP) {
                        loop {
                            args.push(self.parse_cmp()?);
                            if matches!(self.peek(), Tok::Comma) {
                                self.next();
                                continue;
                            }
                            break;
                        }
                    }
                    match self.peek() {
                        Tok::RP => {
                            self.next();
                        }
                        other => {
                            return Err(ParseErr::new(
                                format!(
                                    "函数 '{name}' 的参数列表未闭合（期望 ')'，实得 {other:?}）"
                                ),
                                self.pos(),
                            ));
                        }
                    }
                    Ok(Expr::Call(name, args, pos))
                } else {
                    Ok(Expr::Ident(name, pos))
                }
            }
            Tok::LP => {
                let inner = self.parse_cmp()?;
                match self.peek() {
                    Tok::RP => {
                        self.next();
                        Ok(inner)
                    }
                    other => Err(ParseErr::new(
                        format!("括号未闭合（期望 ')'，实得 {other:?}）"),
                        self.pos(),
                    )),
                }
            }
            Tok::Eof => Err(ParseErr::new("表达式意外结束", pos)),
            other => Err(ParseErr::new(format!("意外的记号 {other:?}"), pos)),
        }
    }
}

pub fn parse_expr(src: &str) -> Result<Expr, ParseErr> {
    if src.trim().is_empty() {
        return Err(ParseErr::new("表达式为空", 0));
    }
    let toks = lex(src)?;
    let mut p = Parser { toks: &toks, i: 0 };
    let e = p.parse_cmp()?;
    if !matches!(p.peek(), Tok::Eof) {
        return Err(ParseErr::new(
            format!("表达式尾部有多余内容（从位置 {} 起）", p.pos()),
            p.pos(),
        ));
    }
    Ok(e)
}

fn fmt_num(v: f64) -> String {
    if v.fract() == 0.0 && v.abs() < 1e15 {
        format!("{}", v as i64)
    } else {
        format!("{v}")
    }
}

/// 规范文本：**完全括号化的中缀**，保证 `parse(to_text(e))` 回到同一棵树（有单测钉死）。
pub fn to_text(e: &Expr) -> String {
    match e {
        Expr::Num(v) => fmt_num(*v),
        Expr::Ident(n, _) => n.clone(),
        Expr::Call(name, args, _) => match name.as_str() {
            "neg" => format!("(-{})", to_text(&args[0])),
            "add" => format!("({} + {})", to_text(&args[0]), to_text(&args[1])),
            "sub" => format!("({} - {})", to_text(&args[0]), to_text(&args[1])),
            "mul" => format!("({} * {})", to_text(&args[0]), to_text(&args[1])),
            "div" => format!("({} / {})", to_text(&args[0]), to_text(&args[1])),
            "lt" => format!("({} < {})", to_text(&args[0]), to_text(&args[1])),
            "le" => format!("({} <= {})", to_text(&args[0]), to_text(&args[1])),
            "gt" => format!("({} > {})", to_text(&args[0]), to_text(&args[1])),
            "ge" => format!("({} >= {})", to_text(&args[0]), to_text(&args[1])),
            "eq" => format!("({} == {})", to_text(&args[0]), to_text(&args[1])),
            _ => format!(
                "{}({})",
                name,
                args.iter().map(to_text).collect::<Vec<_>>().join(", ")
            ),
        },
    }
}

// ════════════════════════════════════════════════════════════════ 注册表（JSONL 数据文件）

#[derive(Debug, Clone)]
pub struct RawDef {
    pub id: String,
    pub zoo: String,
    pub theme: Vec<String>,
    pub formula_text: String,
    pub formula_latex: String,
    pub columns_required: Vec<String>,
    pub universe: Vec<String>,
    pub frequency: Vec<String>,
    pub decay_horizon: i64,
    pub min_warmup_bars: i64,
    pub obs_mask: Vec<(String, i64)>,
    pub defs: Vec<(String, String)>,
    pub source: String,
    pub notes: String,
    pub file: String,
    pub line: i64,
}

pub struct Registry {
    pub defs: Vec<RawDef>,
    /// JSONL 行级解析失败（**绝不静默跳过**）
    pub load_errors: Vec<String>,
}

fn get_str(v: &Value, key: &str) -> Option<String> {
    v.get(key).and_then(|x| x.as_str()).map(|s| s.to_string())
}

fn get_str_list(v: &Value, key: &str) -> Vec<String> {
    v.get(key)
        .and_then(|x| x.as_array())
        .map(|a| {
            a.iter()
                .filter_map(|x| x.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default()
}

fn get_i64(v: &Value, key: &str) -> Option<i64> {
    v.get(key).and_then(|x| x.as_i64())
}

fn parse_jsonl_line(line: &str, file: &str, lineno: i64) -> Result<RawDef, String> {
    let v: Value =
        serde_json::from_str(line).map_err(|e| format!("{file}:{lineno}: JSON 解析失败: {e}"))?;
    let id = get_str(&v, "id").ok_or_else(|| format!("{file}:{lineno}: 缺字段 id"))?;
    let zoo =
        get_str(&v, "zoo").ok_or_else(|| format!("{file}:{lineno}: 缺字段 zoo（id={id}）"))?;
    let formula_text = get_str(&v, "formula_text")
        .ok_or_else(|| format!("{file}:{lineno}: 缺字段 formula_text（id={id}）"))?;
    let columns_required = get_str_list(&v, "columns_required");
    if columns_required.is_empty() {
        return Err(format!(
            "{file}:{lineno}: columns_required 缺失或为空（id={id}）"
        ));
    }
    let universe = get_str_list(&v, "universe");
    if universe.is_empty() {
        return Err(format!("{file}:{lineno}: universe 缺失或为空（id={id}）"));
    }
    let frequency = get_str_list(&v, "frequency");
    if frequency.is_empty() {
        return Err(format!("{file}:{lineno}: frequency 缺失或为空（id={id}）"));
    }
    let decay_horizon = get_i64(&v, "decay_horizon")
        .ok_or_else(|| format!("{file}:{lineno}: 缺字段 decay_horizon（id={id}）"))?;
    let min_warmup_bars = get_i64(&v, "min_warmup_bars")
        .ok_or_else(|| format!("{file}:{lineno}: 缺字段 min_warmup_bars（id={id}）"))?;

    let mut obs_mask: Vec<(String, i64)> = Vec::new();
    if let Some(arr) = v.get("obs_mask").and_then(|x| x.as_array()) {
        for item in arr {
            let col = get_str(item, "col")
                .ok_or_else(|| format!("{file}:{lineno}: obs_mask 项缺 col（id={id}）"))?;
            let n = get_i64(item, "n")
                .ok_or_else(|| format!("{file}:{lineno}: obs_mask 项缺 n（id={id}）"))?;
            obs_mask.push((col, n));
        }
    }

    let mut defs: Vec<(String, String)> = Vec::new();
    if let Some(obj) = v.get("defs").and_then(|x| x.as_object()) {
        for (k, val) in obj {
            let s = val
                .as_str()
                .ok_or_else(|| format!("{file}:{lineno}: defs['{k}'] 必须是字符串（id={id}）"))?;
            defs.push((k.clone(), s.to_string()));
        }
    }

    Ok(RawDef {
        id,
        zoo,
        theme: get_str_list(&v, "theme"),
        formula_text,
        formula_latex: get_str(&v, "formula_latex").unwrap_or_default(),
        columns_required,
        universe,
        frequency,
        decay_horizon,
        min_warmup_bars,
        obs_mask,
        defs,
        source: get_str(&v, "source").unwrap_or_default(),
        notes: get_str(&v, "notes").unwrap_or_default(),
        file: file.to_string(),
        line: lineno,
    })
}

/// 扫描 zoo 目录下的 `*.jsonl`（文件名 = zoo 名），逐行解析。
///
/// 缺目录 / 缺文件 ⇒ `rejected`（业务失败），**不返回空注册表** ——
/// 空注册表会让 `check` 报"全绿"，那是假绿（门禁反模式第 1 条）。
pub fn load_registry(zoo_dir: &Path) -> Result<Registry, Box<dyn std::error::Error>> {
    if !zoo_dir.is_dir() {
        return Err(format!(
            "rejected: 因子目录不存在 {}（用 --zoo-dir 指定，或先落地 scripts/md_tools/alpha/zoo/*.jsonl）",
            zoo_dir.display()
        )
        .into());
    }
    let mut files: Vec<PathBuf> = Vec::new();
    for ent in std::fs::read_dir(zoo_dir)? {
        let p = ent?.path();
        if p.extension().map(|e| e == "jsonl").unwrap_or(false) {
            files.push(p);
        }
    }
    files.sort();
    if files.is_empty() {
        return Err(format!(
            "rejected: {} 下没有任何 *.jsonl 因子定义文件",
            zoo_dir.display()
        )
        .into());
    }

    let mut reg = Registry {
        defs: Vec::new(),
        load_errors: Vec::new(),
    };
    let mut seen: HashSet<String> = HashSet::new();
    for f in &files {
        let fname = f
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        let zoo_from_file = fname.trim_end_matches(".jsonl").to_string();
        let text = std::fs::read_to_string(f)?;
        for (idx, raw_line) in text.lines().enumerate() {
            let lineno = (idx + 1) as i64;
            let line = raw_line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            match parse_jsonl_line(line, &fname, lineno) {
                Ok(d) => {
                    if d.zoo != zoo_from_file {
                        reg.load_errors.push(format!(
                            "{fname}:{lineno}: zoo 字段 '{}' 与文件名 '{}' 不一致",
                            d.zoo, zoo_from_file
                        ));
                        continue;
                    }
                    if !seen.insert(d.id.clone()) {
                        reg.load_errors
                            .push(format!("{fname}:{lineno}: 因子 id 重复 '{}'", d.id));
                        continue;
                    }
                    reg.defs.push(d);
                }
                Err(e) => reg.load_errors.push(e),
            }
        }
    }
    Ok(reg)
}

// ════════════════════════════════════════════════════════════════ 静态门

#[derive(Debug, Clone)]
pub struct CheckOutcome {
    pub id: String,
    pub file: String,
    pub line: i64,
    pub errors: Vec<String>,
    pub warns: Vec<String>,
    pub declared_warmup: i64,
    pub derived_warmup: Option<i64>,
    pub columns_used: Vec<String>,
}

pub fn valid_id(id: &str) -> bool {
    // ^[a-z][a-z0-9]+_[a-z0-9_]+$（与参考仓 registry 的 id pattern 一致）
    let b = id.as_bytes();
    if b.len() < 4 || !b[0].is_ascii_lowercase() {
        return false;
    }
    let Some(us) = id.find('_') else { return false };
    if us < 2 || us == id.len() - 1 {
        return false;
    }
    if !b[1..us]
        .iter()
        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
    {
        return false;
    }
    if !id[us + 1..]
        .bytes()
        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_')
    {
        return false;
    }
    true
}

fn validate(e: &Expr, defs: &BTreeMap<String, Expr>, errs: &mut Vec<String>) {
    match e {
        Expr::Num(_) => {}
        Expr::Ident(n, pos) => {
            if alpha_ops::find_op(n).is_some() {
                errs.push(format!("位置 {pos}: '{n}' 是算子名，必须带括号调用"));
            } else if alpha_ops::PANEL_COLS.contains(&n.as_str())
                || alpha_ops::derived_ident(n).is_some()
                || defs.contains_key(n)
            {
            } else {
                errs.push(format!(
                    "位置 {pos}: 未知标识 '{n}'（既不是面板列，也不是内置派生标识或 defs）"
                ));
            }
        }
        Expr::Call(name, args, pos) => {
            match alpha_ops::find_op(name) {
                None => errs.push(format!("位置 {pos}: 未知算子 '{name}'")),
                Some(spec) => {
                    if args.len() != spec.kinds.len() {
                        errs.push(format!(
                            "位置 {pos}: 算子 '{name}' 需要 {} 个参数，实得 {}",
                            spec.kinds.len(),
                            args.len()
                        ));
                    } else {
                        for (i, (k, a)) in spec.kinds.iter().zip(args.iter()).enumerate() {
                            if *k == ArgKind::Window {
                                match a {
                                    Expr::Num(v) => {
                                        if v.fract() != 0.0 || *v < spec.window_min as f64 {
                                            errs.push(format!(
                                                "位置 {pos}: '{name}' 第 {} 个参数必须是 ≥{} 的整数字面量（禁前视 / 窗口不可参数化），实得 {}",
                                                i + 1,
                                                spec.window_min,
                                                fmt_num(*v)
                                            ));
                                        }
                                    }
                                    _ => errs.push(format!(
                                        "位置 {pos}: '{name}' 第 {} 个参数必须是整数字面量（窗口不可参数化）",
                                        i + 1
                                    )),
                                }
                            }
                        }
                    }
                }
            }
            for a in args {
                validate(a, defs, errs);
            }
        }
    }
}

fn collect_cols(e: &Expr, defs: &BTreeMap<String, Expr>, out: &mut HashSet<String>) {
    match e {
        Expr::Num(_) => {}
        Expr::Ident(n, _) => {
            if let Some(d) = defs.get(n) {
                collect_cols(d, &BTreeMap::new(), out);
            } else if let Some((dep, _)) = alpha_ops::derived_ident(n) {
                out.insert(dep.to_string());
            } else {
                out.insert(n.clone());
            }
        }
        Expr::Call(_, args, _) => {
            for a in args {
                collect_cols(a, defs, out);
            }
        }
    }
}

/// 暖机推导：**返回前导 NaN 的根数**（首个有效值所在的 0 基下标 + 1）。
fn warmup(e: &Expr, defs: &BTreeMap<String, Expr>) -> Result<i64, String> {
    match e {
        Expr::Num(_) => Ok(0),
        Expr::Ident(n, _) => {
            if let Some(d) = defs.get(n) {
                return warmup(d, &BTreeMap::new());
            }
            if let Some((_dep, cost)) = alpha_ops::derived_ident(n) {
                // 面板列本身没有时间轴暖机（停牌由数据缺失表达，不计入暖机）
                return Ok(cost);
            }
            Ok(0)
        }
        Expr::Call(name, args, _) => {
            let spec = alpha_ops::find_op(name).ok_or_else(|| format!("未知算子 {name}"))?;
            match spec.warmup {
                WarmupKind::CrossSection | WarmupKind::Elem => {
                    let mut m = 0i64;
                    for a in args {
                        m = m.max(warmup(a, defs)?);
                    }
                    Ok(m)
                }
                WarmupKind::Rolling => {
                    let wp = spec
                        .window_pos
                        .ok_or_else(|| format!("{name} 缺 window_pos"))?;
                    let n = match &args[wp] {
                        Expr::Num(v) => *v,
                        _ => return Err(format!("{name} 的窗口不是字面量")),
                    };
                    let mut base = 0i64;
                    for (i, a) in args.iter().enumerate() {
                        if i != wp {
                            base = base.max(warmup(a, defs)?);
                        }
                    }
                    Ok(base + (n as i64) - 1)
                }
                WarmupKind::Shift => {
                    let wp = spec
                        .window_pos
                        .ok_or_else(|| format!("{name} 缺 window_pos"))?;
                    let d = match &args[wp] {
                        Expr::Num(v) => *v as i64,
                        _ => return Err(format!("{name} 的位移不是字面量")),
                    };
                    Ok(warmup(&args[0], defs)? + d)
                }
            }
        }
    }
}

/// 单因子静态门。返回的 `errors` 非空即 **FAIL**（rc=1）；`warns` 只提示（不改 rc）。
pub fn gate(def: &RawDef) -> CheckOutcome {
    let mut errors: Vec<String> = Vec::new();
    let mut warns: Vec<String> = Vec::new();

    // ① id 形态
    if !valid_id(&def.id) {
        errors.push(format!(
            "id '{}' 不符合 ^[a-z][a-z0-9]+_[a-z0-9_]+$（已是本仓约定的照搬命名，如 alpha101_001）",
            def.id
        ));
    }

    // ② defs：解析 + 名字合法性（**不许引用别的 defs**，避免顺序依赖；只用面板列/内置标识）
    let mut defs: BTreeMap<String, Expr> = BTreeMap::new();
    for (name, src) in &def.defs {
        if alpha_ops::find_op(name).is_some()
            || alpha_ops::PANEL_COLS.contains(&name.as_str())
            || alpha_ops::derived_ident(name).is_some()
            || defs.contains_key(name)
        {
            errors.push(format!(
                "defs 名称 '{name}' 与算子/面板列/内置标识/其它 defs 冲突"
            ));
            continue;
        }
        match parse_expr(src) {
            Ok(e) => {
                let mut sub_errs: Vec<String> = Vec::new();
                validate(&e, &BTreeMap::new(), &mut sub_errs);
                for m in sub_errs {
                    errors.push(format!("defs['{name}']: {m}"));
                }
                defs.insert(name.clone(), e);
            }
            Err(pe) => errors.push(format!("defs['{name}'] 解析失败: {pe}")),
        }
    }

    // ③ 主公式解析
    let ast = match parse_expr(&def.formula_text) {
        Ok(a) => a,
        Err(pe) => {
            errors.push(format!("formula_text 解析失败: {pe}"));
            return CheckOutcome {
                id: def.id.clone(),
                file: def.file.clone(),
                line: def.line,
                errors,
                warns,
                declared_warmup: def.min_warmup_bars,
                derived_warmup: None,
                columns_used: Vec::new(),
            };
        }
    };

    // ④ 解析树校验
    validate(&ast, &defs, &mut errors);

    // ⑤ columns_required 必须与公式**精确**一致（双向）
    let mut used: HashSet<String> = HashSet::new();
    collect_cols(&ast, &defs, &mut used);
    let mut used_vec: Vec<String> = used.iter().cloned().collect();
    used_vec.sort();
    let declared: HashSet<String> = def.columns_required.iter().cloned().collect();
    for d in &def.columns_required {
        if !alpha_ops::PANEL_COLS.contains(&d.as_str()) {
            errors.push(format!("columns_required 里的 '{d}' 不是已知面板列"));
        }
    }
    for u in &used {
        if !declared.contains(u) {
            errors.push(format!("公式引用了 '{u}'，但 columns_required 未声明"));
        }
    }
    for d in &declared {
        if !used.contains(d) {
            errors.push(format!(
                "columns_required 声明了 '{d}'，但公式没有引用（多报冗余同样判错）"
            ));
        }
    }

    // ⑥ decay_horizon 值域
    if def.decay_horizon < 0 || def.decay_horizon > MAX_DECAY_HORIZON {
        errors.push(format!(
            "decay_horizon={} 超出 [0, {}]",
            def.decay_horizon, MAX_DECAY_HORIZON
        ));
    }

    // ⑦ universe / frequency：v1 只实现 A 股日线，其余值**显式报未实现**（fail-closed）
    for u in &def.universe {
        if !V1_UNIVERSES.contains(&u.as_str()) {
            errors.push(format!(
                "universe '{u}' 未实现（v1 仅 {:?}；crypto 走二期，需单开 UTC/年化分支，不得与 A 股混跑）",
                V1_UNIVERSES
            ));
        }
    }
    for f in &def.frequency {
        if !V1_FREQS.contains(&f.as_str()) {
            errors.push(format!("frequency '{f}' 未实现（v1 仅 {:?}）", V1_FREQS));
        }
    }

    // ⑧ obs_mask 形状
    for (col, n) in &def.obs_mask {
        if !used.contains(col) {
            errors.push(format!("obs_mask 的 '{col}' 未被公式引用"));
        }
        if *n < 1 {
            errors.push(format!("obs_mask 的 '{col}' 到达长度 {n} 必须 ≥1"));
        }
    }

    // ⑨ 暖机：推导 vs 声明 —— **只 WARN**（参考仓声明值与推导值实测有出入；
    //    引擎一律用推导值，声明值只作文档与兼容）
    let derived = warmup(&ast, &defs).ok();
    match derived {
        Some(d) if d != def.min_warmup_bars => warns.push(format!(
            "min_warmup_bars 声明 {}，推导 {}（引擎按推导值算，声明值只作文档；差 {}）",
            def.min_warmup_bars,
            d,
            def.min_warmup_bars - d
        )),
        _ => {}
    }

    CheckOutcome {
        id: def.id.clone(),
        file: def.file.clone(),
        line: def.line,
        errors,
        warns,
        declared_warmup: def.min_warmup_bars,
        derived_warmup: derived,
        columns_used: used_vec,
    }
}

// ════════════════════════════════════════════════════════════════ 求值入口（S6 的 compute 也走这里）

/// 把一条因子定义算成值：解析公式与 `defs` → 求值 → 施加 `obs_mask`。
///
/// 这是**因子定义 → 数值**的唯一入口：`alpha check --smoke` 与（S6 的）`alpha compute`
/// 共用它，避免"检查走的路径"与"算值走的路径"不是同一条。
pub fn eval_def(
    def: &RawDef,
    panels: &BTreeMap<String, alpha_ops::Grid>,
) -> Result<alpha_ops::Grid, String> {
    let mut def_asts: BTreeMap<String, Expr> = BTreeMap::new();
    for (name, src) in &def.defs {
        let e = parse_expr(src).map_err(|e| format!("defs['{name}']: {e}"))?;
        def_asts.insert(name.clone(), e);
    }
    let ast = parse_expr(&def.formula_text).map_err(|e| format!("formula: {e}"))?;
    let (n_dates, n_codes) = panels
        .values()
        .next()
        .map(|g| (g.n_dates, g.n_codes))
        .ok_or_else(|| "面板为空".to_string())?;
    let ctx = alpha_ops::Ctx {
        panels,
        n_dates,
        n_codes,
        defs: Some(&def_asts),
    };
    let g = alpha_ops::eval(&ast, &ctx)?;
    alpha_ops::apply_obs_mask(&g, panels, &def.obs_mask)
}

/// `--smoke` 的三条硬门（设计文档 §10）：形状等于 close 矩阵、**禁 ±inf**、**NaN 占比 ≤95%**。
/// 参考仓的 registry 只做后两条；形状这一条是它"输出必须与 close 同形"的显式化。
pub fn smoke_judge(g: &alpha_ops::Grid, expect: &alpha_ops::Grid) -> Vec<String> {
    let mut errs = Vec::new();
    if g.n_dates != expect.n_dates || g.n_codes != expect.n_codes {
        errs.push(format!(
            "smoke: 输出形状 {}×{} 与 close 矩阵 {}×{} 不一致",
            g.n_codes, g.n_dates, expect.n_codes, expect.n_dates
        ));
    }
    if g.data.iter().any(|v| v.is_infinite()) {
        errs.push("smoke: 输出含 ±inf（全系统禁 ±inf）".to_string());
    }
    if !g.data.is_empty() {
        let nan = g.data.iter().filter(|v| v.is_nan()).count() as f64 / g.data.len() as f64;
        if nan > 0.95 {
            errs.push(format!("smoke: NaN 占比 {:.1}% 超过 95% 硬门", nan * 100.0));
        }
    }
    errs
}

// ════════════════════════════════════════════════════════════════ S5：面板装配与单因子算值

/// 面板参数（`alpha panel` / `alpha compute` 共用）。
struct PanelArgs {
    pool: Option<String>,
    codes: Option<Vec<String>>,
    universe_mode: alpha_panel::UniverseMode,
    start: Option<String>,
    end: Option<String>,
    min_listed_days: i64,
    limit_days: Option<usize>,
    limit_codes: Option<usize>,
    sample_seed: u64,
    out: Option<String>,
    json: bool,
}

fn parse_panel_args(args: &[String], cmd: &str) -> Result<PanelArgs, Box<dyn std::error::Error>> {
    let mut a = PanelArgs {
        pool: None,
        codes: None,
        universe_mode: alpha_panel::UniverseMode::Daily,
        start: None,
        end: None,
        min_listed_days: alpha_panel::DEFAULT_MIN_LISTED_DAYS,
        limit_days: None,
        limit_codes: None,
        sample_seed: 0,
        out: None,
        json: false,
    };
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--pool" => {
                a.pool = Some(take_val(args, i + 1, "--pool")?);
                i += 2;
            }
            "--codes" => {
                let f = take_val(args, i + 1, "--codes")?;
                let text = std::fs::read_to_string(&f)
                    .map_err(|e| format!("bad_args: --codes 读不到 {f}: {e}"))?;
                let v: Vec<String> = text
                    .lines()
                    .map(|l| l.trim().to_string())
                    .filter(|l| !l.is_empty() && !l.starts_with('#'))
                    .collect();
                if v.is_empty() {
                    return Err(format!("bad_args: --codes 文件 {f} 里没有有效代码").into());
                }
                a.codes = Some(v);
                i += 2;
            }
            "--universe-mode" => {
                let v = take_val(args, i + 1, "--universe-mode")?;
                a.universe_mode = alpha_panel::UniverseMode::parse(&v)?;
                i += 2;
            }
            "--start" => {
                a.start = Some(take_val(args, i + 1, "--start")?);
                i += 2;
            }
            "--end" => {
                a.end = Some(take_val(args, i + 1, "--end")?);
                i += 2;
            }
            "--min-listed-days" => {
                let v = take_val(args, i + 1, "--min-listed-days")?;
                a.min_listed_days = v
                    .parse()
                    .map_err(|_| format!("bad_args: --min-listed-days 不是整数: {v}"))?;
                if a.min_listed_days < 0 {
                    return Err("bad_args: --min-listed-days 不能为负".into());
                }
                i += 2;
            }
            "--limit-days" => {
                let v = take_val(args, i + 1, "--limit-days")?;
                let n = v
                    .parse::<usize>()
                    .map_err(|_| format!("bad_args: --limit-days 不是整数: {v}"))?;
                if n == 0 {
                    return Err("bad_args: --limit-days 必须 ≥1".into());
                }
                a.limit_days = Some(n);
                i += 2;
            }
            "--limit-codes" => {
                let v = take_val(args, i + 1, "--limit-codes")?;
                let n = v
                    .parse::<usize>()
                    .map_err(|_| format!("bad_args: --limit-codes 不是整数: {v}"))?;
                if n == 0 {
                    return Err("bad_args: --limit-codes 必须 ≥1".into());
                }
                a.limit_codes = Some(n);
                i += 2;
            }
            "--sample-seed" => {
                let v = take_val(args, i + 1, "--sample-seed")?;
                a.sample_seed = v
                    .parse()
                    .map_err(|_| format!("bad_args: --sample-seed 不是整数: {v}"))?;
                i += 2;
            }
            "--out" => {
                a.out = Some(take_val(args, i + 1, "--out")?);
                i += 2;
            }
            "--json" => {
                a.json = true;
                i += 1;
            }
            // v1 fail-closed：未实现的域/频率显式报错，不静默跳过（设计 R3Q3）
            "--market" => {
                let v = take_val(args, i + 1, "--market")?;
                if v != "ashare" {
                    return Err(format!(
                        "bad_args: --market {v} 未实现（v1 仅 ashare；crypto 走二期，需单开 UTC/年化分支）"
                    )
                    .into());
                }
                i += 2;
            }
            "--freq" => {
                let v = take_val(args, i + 1, "--freq")?;
                if v != "day" {
                    return Err(format!("bad_args: --freq {v} 未实现（v1 仅 day）").into());
                }
                i += 2;
            }
            "--zoo-dir" => {
                i += 2;
            }
            other => return Err(format!("bad_args: alpha {cmd} 未知参数 {other}").into()),
        }
    }
    if a.pool.is_some() && a.codes.is_some() {
        return Err("bad_args: --pool 与 --codes 互斥".into());
    }
    Ok(a)
}

fn open_biz() -> Result<duckdb::Connection, Box<dyn std::error::Error>> {
    let conn = duckdb::Connection::open_in_memory()?;
    crate::harden(&conn)?;
    conn.execute("SET memory_limit='4GB'", [])?;
    conn.execute("SET threads=4", [])?;
    crate::lake_attach(&conn, "biz", "biz", true)?;
    Ok(conn)
}

/// `alpha panel`：把装配出的宽矩阵按 long 导出（对拍/排查用）。
fn cmd_panel(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_panel_args(args, "panel")?;
    let out_path = a
        .out
        .clone()
        .ok_or("bad_args: alpha panel 需要 --out FILE.csv|.parquet")?;
    let conn = open_biz()?;
    let all_cols: Vec<String> = [
        "close",
        "open",
        "high",
        "low",
        "volume",
        "amount",
        "vwap",
        "adj_factor",
        "raw_close",
        "raw_high",
        "raw_low",
        "raw_open",
        "in_universe",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let req = alpha_panel::PanelRequest {
        pool: a.pool.clone(),
        codes: a.codes.clone(),
        universe_mode: a.universe_mode,
        start: a.start.clone(),
        end: a.end.clone(),
        min_listed_days: a.min_listed_days,
        needed: all_cols.clone(),
        limit_days: a.limit_days,
        limit_codes: a.limit_codes,
        sample_seed: a.sample_seed,
        watermark_tolerance_days: alpha_panel::DEFAULT_WATERMARK_TOLERANCE_DAYS,
    };
    let t0 = std::time::Instant::now();
    let panels = alpha_panel::assemble(&conn, &req)?;
    // 可交易性遮罩（S6 的 IC 层用；这里顺带报比例，顺便把这条判据接到 CLI 上）
    let tradable = alpha_panel::tradable_mask(&panels)?;
    let tradable_ratio = tradable.data.iter().filter(|v| !v.is_nan()).count() as f64
        / tradable.data.len().max(1) as f64;
    let rows = alpha_panel::write_long(&conn, &panels, &all_cols, &out_path)?;
    out(&format!(
        "装配 {} 只 × {} 日 → {out_path}（{rows} 行，{} 列；可交易格 {:.1}%，{} ms）",
        panels.n_codes,
        panels.n_dates,
        all_cols.len(),
        tradable_ratio * 100.0,
        t0.elapsed().as_millis()
    ));
    if a.json {
        println!(
            "{}",
            emit::ok(
                "alpha",
                &json!({
                    "out": out_path, "rows": rows, "columns": all_cols,
                    "tradable_ratio": tradable_ratio,
                    "panel": panels.meta,
                    "elapsed_ms": t0.elapsed().as_millis() as i64,
                })
            )
        );
    }
    Ok(())
}

/// `alpha compute`：单因子算值（因子定义 → 面板 → 数值 → long CSV）。
fn cmd_compute(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut alpha_id: Option<String> = None;
    let mut rest: Vec<String> = Vec::new();
    let mut i = 0;
    while i < args.len() {
        if args[i] == "--alpha" {
            alpha_id = Some(take_val(args, i + 1, "--alpha")?);
            i += 2;
        } else {
            rest.push(args[i].clone());
            i += 1;
        }
    }
    let alpha_id = alpha_id.ok_or("bad_args: alpha compute 需要 --alpha ID")?;
    let a = parse_panel_args(&rest, "compute")?;
    let out_path = a.out.clone().ok_or(
        "bad_args: alpha compute 需要 --out FILE.csv|.parquet（--json 与 stdout 数据流冲突）",
    )?;

    let zoo_dir = resolve_zoo_dir(&rest)?;
    let reg = load_registry(&zoo_dir)?;
    let def =
        reg.defs.iter().find(|d| d.id == alpha_id).ok_or_else(|| {
            format!("bad_args: 未知 alpha id '{alpha_id}'（先 alpha list 看清单）")
        })?;
    let o = gate(def);
    if !o.errors.is_empty() {
        return Err(format!("rejected: {alpha_id} 未过静态门：{}", o.errors.join("；")).into());
    }

    let needed = needed_cols(def);
    let conn = open_biz()?;
    let req = alpha_panel::PanelRequest {
        pool: a.pool.clone(),
        codes: a.codes.clone(),
        universe_mode: a.universe_mode,
        start: a.start.clone(),
        end: a.end.clone(),
        min_listed_days: a.min_listed_days,
        needed: needed.clone(),
        limit_days: a.limit_days,
        limit_codes: a.limit_codes,
        sample_seed: a.sample_seed,
        watermark_tolerance_days: alpha_panel::DEFAULT_WATERMARK_TOLERANCE_DAYS,
    };
    let t0 = std::time::Instant::now();
    let panels = alpha_panel::assemble(&conn, &req)?;
    let t_assemble = t0.elapsed().as_millis();
    let raw = eval_def(def, &panels.grids)?;
    // universe 遮罩（有效样本的必要条件之一，设计 §4.3）
    let uni = panels
        .grids
        .get("in_universe")
        .ok_or("面板缺 in_universe 列")?;
    let mut g = raw.clone();
    for i in 0..g.data.len() {
        if uni.data[i] != 1.0 {
            g.data[i] = f64::NAN;
        }
    }
    let nan_before =
        raw.data.iter().filter(|v| v.is_nan()).count() as f64 / raw.data.len().max(1) as f64;
    let nan_after =
        g.data.iter().filter(|v| v.is_nan()).count() as f64 / g.data.len().max(1) as f64;
    let mut with_val = panels;
    with_val.grids.insert("value".to_string(), g);
    let rows = alpha_panel::write_long(&conn, &with_val, &["value".to_string()], &out_path)?;
    out(&format!(
        "{} → {out_path}（{} 只 × {} 日，NaN {:.1}% → 遮 universe 后 {:.1}%；装配 {} ms / 总计 {} ms）",
        def.id,
        with_val.n_codes,
        with_val.n_dates,
        nan_before * 100.0,
        nan_after * 100.0,
        t_assemble,
        t0.elapsed().as_millis()
    ));
    if a.json {
        println!(
            "{}",
            emit::ok(
                "alpha",
                &json!({
                    "alpha_id": def.id, "out": out_path, "rows": rows,
                    "columns_required": def.columns_required,
                    "needed_columns": needed,
                    "nan_ratio_raw": nan_before,
                    "nan_ratio_after_universe": nan_after,
                    "opset_version": alpha_ops::OPSET_VERSION,
                    "panel": with_val.meta,
                    "elapsed_assemble_ms": t_assemble,
                    "elapsed_ms": t0.elapsed().as_millis() as i64,
                })
            )
        );
    }
    Ok(())
}

/// 因子定义需要的面板列（含间接依赖：vwap←amount+volume、raw_*←adj_factor）。
fn needed_cols(def: &RawDef) -> Vec<String> {
    let mut v: Vec<String> = vec!["close".to_string()];
    for c in &def.columns_required {
        match c.as_str() {
            "vwap" => {
                v.push("amount".into());
                v.push("volume".into());
                v.push("vwap".into());
            }
            "raw_close" | "raw_open" | "raw_high" | "raw_low" => {
                v.push("adj_factor".into());
                v.push(c.clone());
            }
            "in_universe" => {}
            other => v.push(other.to_string()),
        }
    }
    v.sort();
    v.dedup();
    v
}

// ════════════════════════════════════════════════════════════════ 子命令

fn resolve_zoo_dir(args: &[String]) -> Result<PathBuf, Box<dyn std::error::Error>> {
    let mut d = PathBuf::from(DEFAULT_ZOO_DIR);
    let mut explicit = false;
    let mut i = 0;
    while i < args.len() {
        if args[i] == "--zoo-dir" {
            d = PathBuf::from(take_val(args, i + 1, "--zoo-dir")?);
            explicit = true;
            i += 2;
        } else {
            i += 1;
        }
    }
    // 环境变量只在没显式传 --zoo-dir 时生效（命令行优先）
    if explicit {
        return Ok(d);
    }
    if let Some(env) = std::env::var("ADATA_ALPHA_ZOO")
        .ok()
        .filter(|e| !e.trim().is_empty())
    {
        return Ok(PathBuf::from(env));
    }
    Ok(d)
}

pub fn cmd_alpha(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let sub = args.first().map(|s| s.as_str()).unwrap_or("");
    let rest: Vec<String> = args.iter().skip(1).cloned().collect();
    match sub {
        "list" => cmd_list(&rest),
        "show" => cmd_show(&rest),
        "check" => cmd_check(&rest),
        "panel" => cmd_panel(&rest),
        "compute" => cmd_compute(&rest),
        "" => Err("bad_args: alpha 需要子命令（list|show|check|panel|compute；bench/compare 见 S6）".into()),
        other => Err(format!(
            "bad_args: alpha 未知子命令 '{other}'（list|show|check|panel|compute；bench/compare 见 S6）"
        )
        .into()),
    }
}

fn cmd_list(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut zoo_filter: Option<String> = None;
    let mut theme_filter: Option<String> = None;
    let mut universe_filter: Option<String> = None;
    let mut limit: i64 = 50;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--zoo" => {
                zoo_filter = Some(take_val(args, i + 1, "--zoo")?);
                i += 2;
            }
            "--theme" => {
                theme_filter = Some(take_val(args, i + 1, "--theme")?);
                i += 2;
            }
            "--universe" => {
                universe_filter = Some(take_val(args, i + 1, "--universe")?);
                i += 2;
            }
            "--limit" => {
                let v = take_val(args, i + 1, "--limit")?;
                limit = v
                    .parse::<i64>()
                    .map_err(|_| format!("bad_args: --limit 不是整数: {v}"))?;
                if limit < 0 {
                    return Err("bad_args: --limit 不能为负（0 = 不限）".into());
                }
                i += 2;
            }
            "--zoo-dir" => {
                i += 2;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            other => return Err(format!("bad_args: alpha list 未知参数 {other}").into()),
        }
    }
    let zoo_dir = resolve_zoo_dir(args)?;
    let reg = load_registry(&zoo_dir)?;

    let selected: Vec<&RawDef> = reg
        .defs
        .iter()
        .filter(|d| zoo_filter.as_deref().map(|z| d.zoo == z).unwrap_or(true))
        .filter(|d| {
            theme_filter
                .as_deref()
                .map(|t| d.theme.iter().any(|x| x == t))
                .unwrap_or(true)
        })
        .filter(|d| {
            universe_filter
                .as_deref()
                .map(|u| d.universe.iter().any(|x| x == u))
                .unwrap_or(true)
        })
        .collect();
    let total = selected.len();
    let shown: Vec<&RawDef> = if limit == 0 {
        selected
    } else {
        selected.into_iter().take(limit as usize).collect()
    };

    if as_json {
        let arr: Vec<Value> = shown
            .iter()
            .map(|d| {
                json!({
                    "id": d.id,
                    "zoo": d.zoo,
                    "theme": d.theme,
                    "universe": d.universe,
                    "frequency": d.frequency,
                    "columns_required": d.columns_required,
                    "decay_horizon": d.decay_horizon,
                    "min_warmup_bars": d.min_warmup_bars,
                })
            })
            .collect();
        let data = json!({
            "zoo_dir": zoo_dir.to_string_lossy(),
            "n_total": total,
            "n_shown": shown.len(),
            "limit": limit,
            "alphas": arr,
            "load_errors": reg.load_errors,
        });
        println!("{}", emit::ok("alpha", &data));
    }

    out(&format!(
        "因子（alpha）注册表  {}  共 {} 个（--limit {} 显示 {}）",
        zoo_dir.display(),
        total,
        limit,
        shown.len()
    ));
    out(&format!(
        "{} {} {} {} {}",
        pad("ID", 18),
        pad("ZOO", 10),
        pad("主题", 18),
        pad("列", 30),
        pad("decay/warmup", 14)
    ));
    for d in &shown {
        out(&format!(
            "{} {} {} {} {}",
            pad(&d.id, 18),
            pad(&d.zoo, 10),
            pad(&d.theme.join(","), 18),
            pad(&d.columns_required.join(","), 30),
            pad(&format!("{}/{}", d.decay_horizon, d.min_warmup_bars), 14)
        ));
    }
    if !reg.load_errors.is_empty() {
        out(&format!("⚠ 装载失败 {} 行：", reg.load_errors.len()));
        for e in &reg.load_errors {
            out(&format!("  - {e}"));
        }
    }
    Ok(())
}

fn cmd_show(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut id: Option<String> = None;
    let mut brief = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--brief" => {
                brief = true;
                i += 1;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            "--zoo-dir" => {
                i += 2;
            }
            other if !other.starts_with("--") => {
                if id.is_some() {
                    return Err(
                        format!("bad_args: alpha show 只接受一个 id，多余的 {other}").into(),
                    );
                }
                id = Some(other.to_string());
                i += 1;
            }
            other => return Err(format!("bad_args: alpha show 未知参数 {other}").into()),
        }
    }
    let id = id.ok_or("bad_args: alpha show 需要一个 alpha_id")?;
    let zoo_dir = resolve_zoo_dir(args)?;
    let reg = load_registry(&zoo_dir)?;
    let def = reg
        .defs
        .iter()
        .find(|d| d.id == id)
        .ok_or_else(|| format!("bad_args: 未知 alpha id '{id}'（先 alpha list 看清单）"))?;

    let outcome = gate(def);
    let canonical = parse_expr(&def.formula_text).ok().map(|e| to_text(&e));

    if as_json {
        let data = json!({
            "id": def.id,
            "zoo": def.zoo,
            "theme": def.theme,
            "formula_text": def.formula_text,
            "formula_canonical": canonical,
            "formula_latex": def.formula_latex,
            "columns_required": def.columns_required,
            "columns_used": outcome.columns_used,
            "universe": def.universe,
            "frequency": def.frequency,
            "decay_horizon": def.decay_horizon,
            "min_warmup_bars": def.min_warmup_bars,
            "derived_warmup": outcome.derived_warmup,
            "obs_mask": def.obs_mask.iter().map(|(c,n)| json!({"col": c, "n": n})).collect::<Vec<_>>(),
            "defs": def.defs.iter().map(|(k,v)| json!({"name": k, "expr": v})).collect::<Vec<_>>(),
            "source": def.source,
            "notes": def.notes,
            "file": def.file,
            "line": def.line,
            "gate": {"errors": outcome.errors, "warns": outcome.warns},
        });
        println!("{}", emit::ok("alpha", &data));
    }

    out(&format!("{}  [{}]  {}", def.id, def.zoo, def.file));
    out(&format!("  主题      {}", def.theme.join(", ")));
    out(&format!("  公式      {}", def.formula_text));
    out(&format!(
        "  规范形式  {}",
        canonical.unwrap_or_else(|| "<解析失败>".into())
    ));
    if !def.formula_latex.is_empty() {
        out(&format!("  LaTeX     {}", def.formula_latex));
    }
    out(&format!("  列需求    {}", def.columns_required.join(", ")));
    out(&format!(
        "  暖机      声明 {} / 推导 {}",
        def.min_warmup_bars,
        outcome
            .derived_warmup
            .map(|v| v.to_string())
            .unwrap_or_else(|| "?".into())
    ));
    out(&format!("  decay     {}", def.decay_horizon));
    out(&format!(
        "  universe  {}    frequency {}",
        def.universe.join(","),
        def.frequency.join(",")
    ));
    if !def.obs_mask.is_empty() {
        out(&format!(
            "  obs_mask  {}",
            def.obs_mask
                .iter()
                .map(|(c, n)| format!("{c}×{n}"))
                .collect::<Vec<_>>()
                .join(", ")
        ));
    }
    if !brief && !def.notes.is_empty() {
        out(&format!("  备注      {}", def.notes));
    }
    if !brief && !def.source.is_empty() {
        out(&format!("  出处      {}", def.source));
    }
    for e in &outcome.errors {
        out(&format!("  ✗ {e}"));
    }
    for w in &outcome.warns {
        out(&format!("  ⚠ {w}"));
    }
    Ok(())
}

fn cmd_check(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut zoo_filter: Option<String> = None;
    let mut alpha_filter: Option<String> = None;
    let mut smoke = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--zoo" => {
                zoo_filter = Some(take_val(args, i + 1, "--zoo")?);
                i += 2;
            }
            "--alpha" => {
                alpha_filter = Some(take_val(args, i + 1, "--alpha")?);
                i += 2;
            }
            "--zoo-dir" => {
                i += 2;
            }
            "--smoke" => {
                smoke = true;
                i += 1;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            other => return Err(format!("bad_args: alpha check 未知参数 {other}").into()),
        }
    }
    let zoo_dir = resolve_zoo_dir(args)?;
    let reg = load_registry(&zoo_dir)?;

    match &alpha_filter {
        Some(a) if !reg.defs.iter().any(|d| &d.id == a) => {
            return Err(format!("bad_args: 未知 alpha id '{a}'（先 alpha list 看清单）").into());
        }
        _ => {}
    }

    let selected: Vec<&RawDef> = reg
        .defs
        .iter()
        .filter(|d| zoo_filter.as_deref().map(|z| d.zoo == z).unwrap_or(true))
        .filter(|d| alpha_filter.as_deref().map(|a| d.id == a).unwrap_or(true))
        .collect();

    let mut invalid: Vec<Value> = Vec::new();
    let mut warn_rows: Vec<Value> = Vec::new();
    let mut n_ok = 0usize;
    let mut n_warn = 0usize;

    // `--smoke`：在确定性合成面板上真跑一遍（形状 / 禁 ±inf / NaN 占比 ≤95% 三条硬门）
    let smoke_panels =
        smoke.then(|| alpha_ops::synthetic_panel(alpha_ops::SMOKE_DATES, alpha_ops::SMOKE_CODES));

    out(&format!(
        "静态门 alpha check  {}  抽查 {} 个因子（装载失败 {} 行）{}",
        zoo_dir.display(),
        selected.len(),
        reg.load_errors.len(),
        if smoke {
            format!(
                "｜smoke 开：合成面板 {}×{}（非真数据）",
                alpha_ops::SMOKE_CODES,
                alpha_ops::SMOKE_DATES
            )
        } else {
            String::new()
        }
    ));
    out(&format!("{} {} {}", pad("状态", 8), pad("ID", 20), "问题"));
    for d in &selected {
        let o = gate(d);
        let mut errors = o.errors.clone();
        if let Some((panels, close)) = smoke_panels
            .as_ref()
            .and_then(|p| p.get("close").map(|c| (p, c)))
        {
            match eval_def(d, panels) {
                Err(e) => errors.push(format!("smoke: {e}")),
                Ok(g) => errors.extend(smoke_judge(&g, close)),
            }
        }
        if errors.is_empty() {
            n_ok += 1;
            if !o.warns.is_empty() {
                n_warn += 1;
                warn_rows.push(json!({
                    "id": o.id, "file": o.file, "line": o.line, "warns": o.warns,
                    "declared_warmup": o.declared_warmup, "derived_warmup": o.derived_warmup,
                }));
            }
            out(&format!(
                "{} {} {}",
                pad("PASS", 8),
                pad(&o.id, 20),
                if o.warns.is_empty() {
                    "".to_string()
                } else {
                    format!("⚠ {}", o.warns.join("；"))
                }
            ));
        } else {
            invalid.push(json!({
                "id": o.id, "file": o.file, "line": o.line, "errors": errors,
            }));
            out(&format!(
                "{} {} {}",
                pad("FAIL", 8),
                pad(&o.id, 20),
                errors.join("；")
            ));
        }
    }
    for e in &reg.load_errors {
        out(&format!("{} {} {}", pad("FAIL", 8), pad("<装载>", 20), e));
    }
    let n_invalid = invalid.len() + reg.load_errors.len();
    let verdict = if n_invalid == 0 { "PASS" } else { "FAIL" };
    out(&format!(
        "\n判读 {verdict}：{} 通过 / {} 不通过 / {} 有告警（告警不算失败；暖机声明与推导不一致只提示）{}",
        n_ok,
        n_invalid,
        n_warn,
        if smoke {
            "；已跑 smoke 三条硬门"
        } else {
            "（未跑 smoke，加 --smoke 会在合成面板上真跑一遍）"
        }
    ));

    if as_json {
        let data = json!({
            "verdict": verdict,
            "opset_version": alpha_ops::OPSET_VERSION,
            "smoke": smoke,
            "zoo_dir": zoo_dir.to_string_lossy(),
            "n_checked": selected.len(),
            "n_ok": n_ok,
            "n_invalid": n_invalid,
            "n_warn": n_warn,
            "invalid": invalid,
            "warn": warn_rows,
            "load_errors": reg.load_errors,
        });
        println!("{}", emit::ok("alpha", &data));
    }
    if n_invalid > 0 {
        // 与 backup verify 同型：先吐完整 envelope，再用退出码表达失败
        std::process::exit(1);
    }
    Ok(())
}

// ════════════════════════════════════════════════════════════════ 单测

#[cfg(test)]
mod tests {
    use super::*;

    fn def_from_json(line: &str) -> RawDef {
        parse_jsonl_line(line, "test.jsonl", 1).unwrap()
    }

    #[test]
    fn parser_respects_precedence() {
        let e = parse_expr("a + b * c").unwrap();
        assert_eq!(to_text(&e), "(a + (b * c))");
        let e = parse_expr("-1 * (low - close)").unwrap();
        assert_eq!(to_text(&e), "((-1) * (low - close))");
        let e = parse_expr("rank(x) < rank(y)").unwrap();
        assert_eq!(to_text(&e), "(rank(x) < rank(y))");
    }

    #[test]
    fn canonical_text_round_trips() {
        for src in [
            "rank(ts_argmax(signed_power(where(returns < 0, ts_std(returns, 20), close), 2), 5)) - 0.5",
            "safe_div(ts_sum(ts_mean(volume, 30), 37), 1) - ts_corr(rank(high), rank(ts_mean(volume, 10)), 11)",
            "-1 * ((low - close) * pow(open, 5)) / ((low - high) * pow(close, 5))",
            "ts_mean(max2(max2(high - low, abs(delay(close, 1) - high)), abs(delay(close, 1) - low)), 6)",
        ] {
            let a = parse_expr(src).unwrap();
            let t = to_text(&a);
            let b = parse_expr(&t).unwrap();
            assert_eq!(to_text(&a), to_text(&b), "round-trip 不稳定: {src}");
        }
    }

    #[test]
    fn window_must_be_positive_integer_literal() {
        // 参数化窗口被拒（保证静态可判）
        let d = def_from_json(
            r#"{"id":"tst_aa","zoo":"t","formula_text":"ts_mean(close, n)","columns_required":["close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":5,"min_warmup_bars":5}"#,
        );
        let o = gate(&d);
        assert!(
            o.errors.iter().any(|e| e.contains("未知标识 'n'")),
            "{:?}",
            o.errors
        );
    }

    #[test]
    fn shift_zero_is_rejected_lookahead_ban() {
        let d = def_from_json(
            r#"{"id":"tst_ab","zoo":"t","formula_text":"delta(close, 0)","columns_required":["close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":1}"#,
        );
        let o = gate(&d);
        assert!(
            o.errors.iter().any(|e| e.contains("禁前视")),
            "{:?}",
            o.errors
        );
    }

    #[test]
    fn unknown_op_and_column_are_rejected() {
        let d = def_from_json(
            r#"{"id":"tst_ac","zoo":"t","formula_text":"ts_wobble(close)","columns_required":["close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":1}"#,
        );
        assert!(
            gate(&d).errors.iter().any(|e| e.contains("未知算子")),
            "{:?}",
            gate(&d).errors
        );

        let d = def_from_json(
            r#"{"id":"tst_ad","zoo":"t","formula_text":"ts_mean(market_cap, 5)","columns_required":["market_cap"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":5,"min_warmup_bars":5}"#,
        );
        let o = gate(&d);
        assert!(
            o.errors.iter().any(|e| e.contains("未知标识 'market_cap'")),
            "{:?}",
            o.errors
        );
        assert!(
            o.errors.iter().any(|e| e.contains("不是已知面板列")),
            "{:?}",
            o.errors
        );
    }

    #[test]
    fn columns_required_must_be_exact_both_ways() {
        // 少报
        let d = def_from_json(
            r#"{"id":"tst_ae","zoo":"t","formula_text":"close - volume","columns_required":["close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":1}"#,
        );
        assert!(
            gate(&d).errors.iter().any(|e| e.contains("未声明")),
            "{:?}",
            gate(&d).errors
        );
        // 多报（参考仓 alpha101_041 就多报了 close；我们判错）
        let d = def_from_json(
            r#"{"id":"tst_af","zoo":"t","formula_text":"high - low","columns_required":["high","low","close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":1}"#,
        );
        assert!(
            gate(&d).errors.iter().any(|e| e.contains("没有引用")),
            "{:?}",
            gate(&d).errors
        );
    }

    #[test]
    fn warmup_derivation_matches_known_cases() {
        // 与参考仓实测值对照：alpha101_001 声明 25、gtja191_001 声明 7、qlib158_ma5 声明 5
        for (src, cols, expected, declared) in [
            (
                "rank(ts_argmax(signed_power(where(returns < 0, ts_std(returns, 20), close), 2), 5)) - 0.5",
                vec!["close"],
                24i64,
                25i64,
            ),
            (
                "-1 * ts_corr(rank(delta(log(volume), 1)), rank(safe_div(close - open, open)), 6)",
                vec!["volume", "close", "open"],
                6,
                7,
            ),
            ("safe_div(ts_mean(close, 5), close)", vec!["close"], 4, 5),
        ] {
            let ast = parse_expr(src).unwrap();
            assert_eq!(warmup(&ast, &BTreeMap::new()).unwrap(), expected, "{src}");
            let mut d = def_from_json(&format!(
                r#"{{"id":"tst_ag","zoo":"t","formula_text":{},"columns_required":{:?},
                    "universe":["ashare"],"frequency":["day"],"decay_horizon":5,"min_warmup_bars":{declared}}}"#,
                serde_json::to_string(src).unwrap(),
                cols
            ));
            d.min_warmup_bars = expected; // 声明=推导 ⇒ 无告警
            assert!(gate(&d).warns.is_empty(), "{:?}", gate(&d).warns);
            d.min_warmup_bars = expected + 3; // 声明≠推导 ⇒ 只 WARN，不 FAIL
            let o = gate(&d);
            assert!(o.errors.is_empty(), "{:?}", o.errors);
            assert_eq!(o.warns.len(), 1);
        }
    }

    #[test]
    fn unwritten_universe_or_freq_fails_closed() {
        let d = def_from_json(
            r#"{"id":"tst_ah","zoo":"t","formula_text":"close","columns_required":["close"],
                "universe":["crypto"],"frequency":["1h"],"decay_horizon":1,"min_warmup_bars":1}"#,
        );
        let o = gate(&d);
        assert!(
            o.errors.iter().any(|e| e.contains("未实现")),
            "{:?}",
            o.errors
        );
    }

    #[test]
    fn invalid_id_rejected() {
        assert!(valid_id("alpha101_001"));
        assert!(valid_id("gtja191_001"));
        assert!(valid_id("qlib158_ma5"));
        assert!(valid_id("academic_carhart_mom"));
        assert!(!valid_id("Alpha101_001"));
        assert!(!valid_id("a_1"));
        assert!(!valid_id("nounderscore"));
        assert!(!valid_id("alpha101_"));
    }

    #[test]
    fn derived_returns_costs_one_bar_and_implies_close() {
        let ast = parse_expr("returns").unwrap();
        assert_eq!(warmup(&ast, &BTreeMap::new()).unwrap(), 1);
        let mut used = HashSet::new();
        collect_cols(&ast, &BTreeMap::new(), &mut used);
        assert!(used.contains("close"));
    }

    #[test]
    fn defs_cannot_reference_other_defs() {
        let d = def_from_json(
            r#"{"id":"tst_ai","zoo":"t","formula_text":"d1 + d2","columns_required":["close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":1,
                "defs":{"d1":"close","d2":"d1 * 2"}}"#,
        );
        let o = gate(&d);
        assert!(
            o.errors
                .iter()
                .any(|e| e.contains("defs['d2']") && e.contains("未知标识 'd1'")),
            "{:?}",
            o.errors
        );
    }

    #[test]
    fn repeated_operator_chain_is_parsed() {
        let e = parse_expr("close + open - high").unwrap();
        assert_eq!(to_text(&e), "((close + open) - high)");
    }

    #[test]
    fn display_width_handles_cjk() {
        assert_eq!(disp_width("状态"), 4);
        assert_eq!(disp_width("PASS"), 4);
        assert_eq!(pad("状态", 6).len(), 6 + 2);
    }

    // ── S3：因子定义 → 数值（smoke 三条硬门） ────────────────────────────────
    #[test]
    fn smoke_judge_accepts_real_formula_and_rejects_nan_flood() {
        let panels = alpha_ops::synthetic_panel(alpha_ops::SMOKE_DATES, alpha_ops::SMOKE_CODES);
        let close = panels.get("close").unwrap();

        let ok = def_from_json(
            r#"{"id":"tst_smoke1","zoo":"t","formula_text":"close","columns_required":["close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":0}"#,
        );
        let g = eval_def(&ok, &panels).unwrap();
        assert!(smoke_judge(&g, close).is_empty(), "常量公式不该触发硬门");

        // 窗口 299 / 面板 300 根 ⇒ NaN 占比 99.3% > 95% ⇒ 必须判红（参考仓 registry 同判据）
        let flood = def_from_json(
            r#"{"id":"tst_smoke2","zoo":"t","formula_text":"ts_mean(close, 299)","columns_required":["close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":298}"#,
        );
        let g = eval_def(&flood, &panels).unwrap();
        let errs = smoke_judge(&g, close);
        assert!(errs.iter().any(|e| e.contains("NaN 占比")), "{errs:?}");
    }

    #[test]
    fn eval_def_applies_obs_mask() {
        let panels = alpha_ops::synthetic_panel(80, 3);
        let def = def_from_json(
            r#"{"id":"tst_mask","zoo":"t","formula_text":"close","columns_required":["close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":0,
                "obs_mask":[{"col":"close","n":10}]}"#,
        );
        let g = eval_def(&def, &panels).unwrap();
        // 合成面板没有缺口，故只有暖机段被遮：前 9 根（n=10 到达长度）NaN，第 10 根起保留
        assert!(g.at(0, 8).is_nan(), "暖机段必须被遮罩");
        assert!(!g.at(0, 10).is_nan(), "观测充分处不该被误遮");
    }

    #[test]
    #[allow(clippy::approx_constant)]
    fn numbers_render_without_trailing_zero() {
        assert_eq!(fmt_num(2.0), "2");
        assert_eq!(fmt_num(0.5), "0.5");
        assert_eq!(fmt_num(-1.0), "-1");
    }
}
