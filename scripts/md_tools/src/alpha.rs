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

use crate::alpha_bench;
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
    ///
    /// 🔴 2026-10-08 审查 L1-04：**链式比较必须报错，不许静默接受**。
    /// 修复前 `close<open<high` 被解析成 `((close<open)<high)` —— 左值已是 0/1 布尔，
    /// 与任何正价格比恒为真 ⇒ 因子退化成常数（≈1），而静态门 0 error/0 warn（库内暂 0 例，属潜在）。
    /// Python 的 `a<b<c` 语义是 `a<b and b<c`，本仓 DSL 无布尔 and ⇒ 只能拒绝（fail-closed）。
    fn parse_cmp(&mut self) -> Result<Expr, ParseErr> {
        let mut lhs = self.parse_addsub()?;
        let mut n_cmp = 0usize;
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
            n_cmp += 1;
            if n_cmp > 1 {
                return Err(ParseErr::with_hint(
                    "链式比较（a<b<c）不支持",
                    pos,
                    "本仓无布尔 and；Python 语义是 `a<b and b<c`，而静默解析会退化成 `(a<b)<c` \
                     （左值是 0/1，与正价格比恒真 ⇒ 因子变常数）。请写成两个比较再用 where/算术组合。",
                ));
            }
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

// ════════════════════════════════════════════════════════════════ F-4（2026-10-14）：family 构造族

/// **构造族（family）** 的声明式规则表 —— `(族名, 前缀关键词)`，**按表序**取第一个命中。
///
/// ⚠️⚠️ **命名要诚实**：这是**构造族**（因子是**怎么造出来的**），
/// **不是有效性方向**（IC 正负由数据决定，名字靠不住 ——
/// 生产模式实测 `adata_etf_mom60`（构造上是动量）在 ETF 池的 IC 是 **−0.10**）。
/// 看到 `family=trend` **不许**推断"IC 应当为正"；方向一律以 `bench` 的 IC/严格门为准。
///
/// 为什么要有它：手写的 `theme` 是**主题标签**（谁在用、属于哪个研究主题），
/// 口径未文档化且会漂移 —— 实测 `--theme momentum` 命中 97/240，里面混着
/// `adata_etf_rev5/rev10`（反转）、`adata_etf_lowvol20`（低波）、
/// `qlib158_min*/rsv*/std*`（反转/波动）⇒ **拿 theme 选"动量族"会选进方向相反的因子**。
/// `family` 从 `id` 前缀 + `formula_text` **可机检地**派生，与 `theme` **并存、互不覆盖**
/// （不手改 240 条既有 `theme` —— 那是口径重定义，需老板拍板）。
pub const FAMILY_RULES: &[(&str, &[&str])] = &[
    // 反转/极值/位置类：id 前缀或公式起始算子
    (
        "reversal",
        &[
            "rev", "imin", "imax", "imxd", "min", "max", "rsv", "rank", "resi", "ma",
        ],
    ),
    // 趋势/动量类
    ("trend", &["mom", "roc", "umd", "carhart", "accel", "trend"]),
    // 波动率类
    ("volatility", &["std", "lowvol", "vol"]),
    // 相对/相关类
    ("relative", &["beta", "corr", "sharpe"]),
];

/// 规则表全不命中时的族名（**不是"未知"** —— 就是"由上述构造族之外的算子拼出来的"）。
pub const FAMILY_DEFAULT: &str = "composite";

/// `id` → 待匹配 token：去 zoo 前缀（`qlib158_`/`alpha101_`/`gtja191_`/`academic_`/`adata_`…）
/// 再去资产类中缀（`etf_`/`ashare_`/`crypto_`/`fut_`），小写。
///
/// 例：`adata_etf_rev5` → `rev5`；`qlib158_min60` → `min60`；`academic_umd12_1` → `umd12_1`。
fn family_token(id: &str) -> String {
    let mut t = id.to_ascii_lowercase();
    if let Some(p) = t.find('_') {
        t = t[p + 1..].to_string();
    }
    for infix in ["etf_", "ashare_", "crypto_", "fut_"] {
        if let Some(rest) = t.strip_prefix(infix) {
            t = rest.to_string();
        }
    }
    t
}

/// 由 `id` 前缀 + `formula_text` 派生**构造族**（见 [`FAMILY_RULES`] 的诚实性声明）。
/// 判序：① id token 前缀命中 ⇒ 该族；② 公式起始算子在表内 ⇒ 该族；③ 否则 `composite`。
pub fn family_of(id: &str, formula_text: &str) -> &'static str {
    let token = family_token(id);
    for (fam, keys) in FAMILY_RULES {
        if keys.iter().any(|k| token.starts_with(k)) {
            return fam;
        }
    }
    let fx = formula_text.trim_start().to_ascii_lowercase();
    for (fam, keys) in FAMILY_RULES {
        if keys.iter().any(|k| fx.starts_with(k)) {
            return fam;
        }
    }
    FAMILY_DEFAULT
}

impl RawDef {
    /// 本因子的构造族（每次调用重算：纯函数、无缓存 ⇒ 改规则表立刻全库生效）。
    pub fn family(&self) -> &'static str {
        family_of(&self.id, &self.formula_text)
    }
}

/// ⚠️ **`--theme` 的唯一筛选口径**（`alpha list` 与 `bench`/`compare` **共用这一份**）。
///
/// 复制第二份 = "两个入口两个口径"的老坑（本仓已撞过：picks/runs 的 `keep=0` 文案与实现不符）。
/// `want` 为空 ⇒ 不筛（返回 true）；多个主题为**并集**（任一命中即可）。
pub fn theme_match(theme: &[String], want: &[String]) -> bool {
    if want.is_empty() {
        return true;
    }
    want.iter().any(|t| theme.iter().any(|x| x == t))
}

/// `--theme a,b --theme c` ⇒ `["a","b","c"]`（可多次、逗号分隔；空项丢弃）。
pub fn parse_list_flag(v: &str) -> Vec<String> {
    v.split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect()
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
    // ⑤b **视图守卫**（2026-10-08 新模块审查 CRITICAL-01）：`vwap` 自本次起与 `close` 同视图
    // （后复权 = amount/vol×adj_factor），与任何 `raw_*` 混用必是笔误 —— 本轮修的真缺陷正是
    // `vwap - close` 这类的同层混用（实测被 adj_factor 支配：秩相关 0.83~0.88）。
    // 要跨视图换算请**显式**乘除 `adj_factor`（静态门放行），不要靠混用两种视图"碰对"。
    {
        let raw_like = ["raw_open", "raw_high", "raw_low", "raw_close", "raw_vwap"];
        let raw_hit: Vec<&str> = raw_like
            .iter()
            .copied()
            .filter(|r| used.contains(*r))
            .collect();
        if used.contains("vwap") && !raw_hit.is_empty() {
            errors.push(format!(
                "同一公式里混用了后复权列 'vwap' 与原始价列 {raw_hit:?} —— 两者视图不同；\
                 原始价请用 'raw_vwap'，需跨视图换算请显式乘除 'adj_factor'（勿混用两种视图）"
            ));
        }
    }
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
    /// 数据源（ashare|etf，缺省 ashare）
    source: alpha_panel::DataSource,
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
    /// 显式承担前视风险：用 static（快照）语义跑 pit=true 池（R-02）
    allow_static_pit: bool,
    /// 显式承担早年样本缺失：请求窗口只被池区间部分覆盖（R-03）
    allow_partial_coverage: bool,
}

fn parse_panel_args(args: &[String], cmd: &str) -> Result<PanelArgs, Box<dyn std::error::Error>> {
    let mut a = PanelArgs {
        source: alpha_panel::DataSource::Ashare,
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
        allow_static_pit: false,
        allow_partial_coverage: false,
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
            // 两条显式"承担风险"开关（默认 fail-closed，见 alpha_panel 的 R-02/R-03）
            "--allow-static-pit" => {
                a.allow_static_pit = true;
                i += 1;
            }
            "--allow-partial-coverage" => {
                a.allow_partial_coverage = true;
                i += 1;
            }
            // v1 fail-closed：未实现的域/频率显式报错，不静默跳过（设计 R3Q3）
            // 数据源（2026-10-10 加）：ashare = biz 业务层（缺省）/ etf = ETF 事实层。
            // 这是「数据源」不是「域」——ETF 与 A 股同会计口径，故不动 --market 的 fail-closed 语义。
            "--source" => {
                let v = take_val(args, i + 1, "--source")?;
                a.source = alpha_panel::DataSource::parse(&v)?;
                i += 2;
            }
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

/// 池覆盖不足时的显式 WARN（R-03：用 `--allow-partial-coverage` 放行后仍必须让人看见）。
///
/// 🔴 2026-10-08 审查 L1-03：**必须按 `universe_coverage_basis` 分派文案** ——
/// `--codes` 路径的覆盖率语义是"实际可用宇宙日"，不是"池区间覆盖"，此前不分派导致
/// 每次 `--codes` 运行都打假 WARN「池覆盖不足…早年样本缺失」（当时 ratio 恒 0.0）。
fn warn_partial_coverage(panels: &alpha_panel::Panels) {
    let ratio = panels.meta["universe_coverage_ratio"]
        .as_f64()
        .unwrap_or(1.0);
    let basis = panels.meta["universe_coverage_basis"]
        .as_str()
        .unwrap_or("pool_intervals");
    if ratio >= 1.0 {
        return;
    }
    let rng = &panels.meta["universe_covered_range"];
    let (lo, hi) = (
        rng[0].as_str().unwrap_or("?"),
        rng[1].as_str().unwrap_or("?"),
    );
    if basis == "codes_input" {
        out(&format!(
            "WARN 清单覆盖不足：显式 `--codes` 清单里只有部分日期有可用宇宙样本 \
             （{:.1}%；有样本 {lo} ~ {hi}）—— 清单里可能有代码上市晚/退市，结论区间不可外推",
            ratio * 100.0
        ));
    } else {
        out(&format!(
            "WARN 池覆盖不足：universe 只覆盖 {:.1}% 的请求窗口（覆盖 {lo} ~ {hi}）—— \
             早年样本缺失，结论不可外推（meta.universe_coverage_ratio）",
            ratio * 100.0
        ));
    }
}

fn open_biz() -> Result<duckdb::Connection, Box<dyn std::error::Error>> {
    let conn = duckdb::Connection::open_in_memory()?;
    crate::harden(&conn)?;
    conn.execute("SET memory_limit='4GB'", [])?;
    conn.execute("SET threads=4", [])?;
    crate::lake_attach(&conn, "biz", "biz", true)?;
    // 期货 lake（2026-10-13 加，供 `--source fut` 用）：**故意忽略失败** ——
    // fut 是**可选源**，而 A 股/ETF 路径（list/compute/bench 默认）不该因为期货库异常
    // 而**新增硬依赖**（那是对无关路径的回归）。真要用 `--source fut` 时，
    // `fut.fut_kline` 查不到会**明确报错**（不是静默降级成空面板）。
    let _ = crate::lake_attach(&conn, "fut", "fut", true);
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
        source: a.source,
        universe_mode: a.universe_mode,
        start: a.start.clone(),
        end: a.end.clone(),
        min_listed_days: a.min_listed_days,
        needed: all_cols.clone(),
        limit_days: a.limit_days,
        limit_codes: a.limit_codes,
        sample_seed: a.sample_seed,
        watermark_tolerance_days: alpha_panel::DEFAULT_WATERMARK_TOLERANCE_DAYS,
        allow_static_pit: a.allow_static_pit,
        allow_partial_coverage: a.allow_partial_coverage,
    };
    let t0 = std::time::Instant::now();
    let panels = alpha_panel::assemble(&conn, &req)?;
    warn_partial_coverage(&panels);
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
        source: a.source,
        universe_mode: a.universe_mode,
        start: a.start.clone(),
        end: a.end.clone(),
        min_listed_days: a.min_listed_days,
        needed: needed.clone(),
        limit_days: a.limit_days,
        limit_codes: a.limit_codes,
        sample_seed: a.sample_seed,
        watermark_tolerance_days: alpha_panel::DEFAULT_WATERMARK_TOLERANCE_DAYS,
        allow_static_pit: a.allow_static_pit,
        allow_partial_coverage: a.allow_partial_coverage,
    };
    let t0 = std::time::Instant::now();
    let panels = alpha_panel::assemble(&conn, &req)?;
    let t_assemble = t0.elapsed().as_millis();
    warn_partial_coverage(&panels);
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

/// 因子定义需要的面板列（含间接依赖：vwap←amount+volume+adj_factor、
/// raw_vwap←amount+volume、raw_*←adj_factor）。
/// A5（2026-10-10）：按暴露列对因子做**逐日截面 OLS 残差化**（中性化）。
///
/// 口径：暴露取 `ln(1+x)`（规模/流动性口径，经典做法）；只在该日**因子与全部暴露都非 NaN** 的样本上回归；
/// 有效样本 < `min_names.max(3)` 的日期整体置 NaN；回归退化（共线/自由度不足）同样整体置 NaN。
///
/// 返回**自证诊断**：所有日期 × 所有暴露上 `|corr(残差, 暴露)|` 的**最大值**（中性化成功的判据是 ≈0）。
// 矩阵/截面下标语义比迭代器更清楚（且 `xs[i][t]` 需双下标），整函数豁免该 lint
#[allow(clippy::needless_range_loop)]
fn neutralize_grid(
    f: &mut alpha_ops::Grid,
    panels: &alpha_panel::Panels,
    names: &[String],
    min_names: usize,
) -> Result<f64, String> {
    let mut exps: Vec<alpha_ops::Grid> = Vec::new();
    for name in names {
        let g = panels
            .grids
            .get(name.as_str())
            .ok_or_else(|| format!("bad_args: --neutralize 暴露列不存在: {name}（可选 close/open/volume/amount 等面板列）"))?;
        let mut o = g.clone();
        for i in 0..o.data.len() {
            let v = g.data[i];
            o.data[i] = if v.is_finite() && v >= 0.0 {
                (1.0 + v).ln()
            } else {
                f64::NAN
            };
        }
        exps.push(o);
    }
    let nd = f.n_dates;
    let nc = f.n_codes;
    let need = min_names.max(3);
    let mut worst: f64 = 0.0;
    for d in 0..nd {
        let mut idx: Vec<usize> = Vec::new();
        let mut in_sample = vec![false; nc];
        for c in 0..nc {
            let mut ok = f.at(c, d).is_finite();
            for e in &exps {
                ok = ok && e.at(c, d).is_finite();
            }
            if ok {
                idx.push(c);
                in_sample[c] = true;
            }
        }
        let blank = |g: &mut alpha_ops::Grid| {
            for c in 0..nc {
                g.set(c, d, f64::NAN);
            }
        };
        if idx.len() < need {
            blank(f);
            continue;
        }
        let y: Vec<f64> = idx.iter().map(|c| f.at(*c, d)).collect();
        let xs: Vec<Vec<f64>> = exps
            .iter()
            .map(|e| idx.iter().map(|c| e.at(*c, d)).collect())
            .collect();
        match alpha_bench::ols_residual(&y, &xs) {
            Some(res) => {
                for (i, c) in idx.iter().enumerate() {
                    f.set(*c, d, res[i]);
                }
                for c in 0..nc {
                    if !in_sample[c] {
                        f.set(c, d, f64::NAN);
                    }
                }
                // 自证：残差与各暴露的 |corr|（样本内）
                for x in &xs {
                    let n = res.len() as f64;
                    let mx = res.iter().sum::<f64>() / n;
                    let my = x.iter().sum::<f64>() / n;
                    let (mut sxy, mut sxx, mut syy) = (0.0f64, 0.0f64, 0.0f64);
                    for i in 0..res.len() {
                        let dx = res[i] - mx;
                        let dy = x[i] - my;
                        sxy += dx * dy;
                        sxx += dx * dx;
                        syy += dy * dy;
                    }
                    if sxx > 0.0 && syy > 0.0 {
                        let rho = (sxy / (sxx.sqrt() * syy.sqrt())).abs();
                        if rho > worst {
                            worst = rho;
                        }
                    }
                }
            }
            None => blank(f),
        }
    }
    Ok(worst)
}
fn needed_cols(def: &RawDef) -> Vec<String> {
    let mut v: Vec<String> = vec!["close".to_string()];
    for c in &def.columns_required {
        match c.as_str() {
            "vwap" => {
                // 🔴 2026-10-08 CRITICAL-01：vwap 已是**后复权**派生列 ⇒ 依赖 adj_factor
                v.push("amount".into());
                v.push("volume".into());
                v.push("adj_factor".into());
                v.push("vwap".into());
            }
            "raw_vwap" => {
                v.push("amount".into());
                v.push("volume".into());
                v.push("raw_vwap".into());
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

// ════════════════════════════════════════════════════════════════ S6：bench（IC/IR + 分层 + 严格门）

/// bench 的参数面（面板参数 + 评估参数）。
struct BenchArgs {
    panel: PanelArgs,
    alphas: Option<Vec<String>>,
    zoo: Option<String>,
    /// F-4（2026-10-14）：主题筛选（可多次 / 逗号分隔）—— 与 `--alphas` **并集**；
    /// 与 `alpha list --theme` 共用 `theme_match` 一份口径。
    themes: Vec<String>,
    horizons: Vec<usize>,
    primary: usize,
    groups: usize,
    min_names: usize,
    strict: bool,
    oos_split: Option<String>,
    /// 多折 OOS（R-11）：>1 时按时间等分 K 折、扩张训练窗，分类用折中位数（与 --oos-split 互斥）
    oos_folds: usize,
    /// BH-FDR 的 α（R-10；只报不改分类）
    fdr_alpha: f64,
    /// P0：每期持仓数（None = 整组的全部成员；看板"前 N 只"视图）
    hold_n: Option<usize>,
    /// A1 组合层：尾部剔除比例（0 = 关闭；剔除该侧最极端 p 比例后再取 --hold-n）
    tail_cut: f64,
    /// A2 成本模型：单边成本（bp，含费率+冲击）；0 = 关闭（逐位不变）
    cost_bps: f64,
    /// A1 权重方案（equal/score/inv_vol/risk_parity；equal = 历史行为）
    weight_mode: crate::alpha_portfolio::WeightMode,
    /// A6 容量口径：单笔资金规模（元；缺省 50 万）—— 用于算「单仓占日成交额比」
    capital: f64,
    /// F-1（2026-10-14）：期货保证金预算比（`None` = 组合层**未启用**保证金量化）。
    /// 只在 `--source fut` 下允许（A 股/ETF 无保证金语义 ⇒ fail-closed rc=2）。
    margin_budget: Option<f64>,
    /// F-1：每期名数上限（`--margin-max-names`；`None` = 不截断）。
    /// 单独给出时用缺省预算 `MARGIN_BUDGET_DEFAULT`。
    margin_max_names: Option<usize>,
    /// A5 中性化：逐日截面 OLS 残差化的暴露列（空 = 不中性化；如 `amount` / `amount,volume`）
    neutralize: Vec<String>,
    /// P0：基准指数代码（`idx.idx_day` 的 ts_code；默认沪深300）
    benchmark: String,
    random_seeds: usize,
    seed: u64,
    strict_t: f64,
    min_ic_count: usize,
    top: usize,
    out_dir: String,
    sort: String,
}

fn parse_bench_args(
    args: &[String],
    cmd: &str,
) -> Result<(BenchArgs, Vec<String>), Box<dyn std::error::Error>> {
    let mut alphas: Option<Vec<String>> = None;
    let mut zoo: Option<String> = None;
    let mut themes: Vec<String> = Vec::new();
    let mut horizons: Vec<usize> = vec![1, 5, 20];
    let mut primary: usize = 5;
    let mut groups = alpha_bench::GROUPS_DEFAULT;
    let mut min_names = alpha_bench::MIN_NAMES_DEFAULT;
    let mut strict = false;
    let mut oos_split: Option<String> = None;
    let mut oos_folds: usize = 1;
    let mut fdr_alpha: f64 = 0.05;
    let mut hold_n: Option<usize> = None;
    let mut tail_cut: f64 = 0.0;
    let mut cost_bps: f64 = 0.0;
    let mut weight_mode = crate::alpha_portfolio::WeightMode::Equal;
    let mut capital: f64 = 500_000.0;
    let mut margin_budget: Option<f64> = None;
    let mut margin_max_names: Option<usize> = None;
    let mut neutralize: Vec<String> = Vec::new();
    let mut benchmark = String::from("000300.SH");
    let mut random_seeds = alpha_bench::RANDOM_SEEDS_DEFAULT;
    let mut seed = alpha_bench::BASE_SEED_DEFAULT;
    let mut strict_t = alpha_bench::STRICT_T_DEFAULT;
    let mut min_ic_count = alpha_bench::MIN_IC_COUNT_DEFAULT;
    let mut top = 20usize;
    let mut out_dir = String::from("E:/A-data/报告/因子");
    let mut sort = String::from("ir");
    let mut ids: Vec<String> = Vec::new();
    let mut panel_rest: Vec<String> = Vec::new();

    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        match a {
            "--alphas" => {
                let v = take_val(args, i + 1, "--alphas")?;
                alphas = Some(
                    v.split(',')
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .collect(),
                );
                i += 2;
            }
            "--zoo" => {
                zoo = Some(take_val(args, i + 1, "--zoo")?);
                i += 2;
            }
            // F-4：主题筛选（可多次 / 逗号分隔）。与 `--alphas` 并集；与 list 共用 theme_match。
            "--theme" => {
                let v = take_val(args, i + 1, "--theme")?;
                let parts = parse_list_flag(&v);
                if parts.is_empty() {
                    return Err(
                        "bad_args: --theme 不能为空（如 momentum 或 momentum,reversal）".into(),
                    );
                }
                themes.extend(parts);
                i += 2;
            }
            // F-1：期货保证金预算比（只在 --source fut 下生效）
            "--margin-budget" => {
                let v = take_val(args, i + 1, "--margin-budget")?;
                let f: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --margin-budget 非法: {v}"))?;
                if !(f > 0.0 && f.is_finite()) || f > 1.0 {
                    return Err(format!(
                        "bad_args: --margin-budget 必须落在 (0,1]（保证金预算比；缺省 {}）",
                        crate::alpha_portfolio::MARGIN_BUDGET_DEFAULT
                    )
                    .into());
                }
                margin_budget = Some(f);
                i += 2;
            }
            "--margin-max-names" => {
                let v = take_val(args, i + 1, "--margin-max-names")?;
                let n: usize = v
                    .parse()
                    .map_err(|_| format!("bad_args: --margin-max-names 非法: {v}"))?;
                if n == 0 {
                    return Err("bad_args: --margin-max-names 必须 ≥1（0 等于不许持仓）".into());
                }
                margin_max_names = Some(n);
                i += 2;
            }
            "--horizons" => {
                let v = take_val(args, i + 1, "--horizons")?;
                horizons = v
                    .split(',')
                    .map(|s| {
                        s.trim()
                            .parse::<usize>()
                            .map_err(|_| format!("bad_args: --horizons 非法: {v}"))
                    })
                    .collect::<Result<Vec<_>, _>>()?;
                if horizons.is_empty() || horizons.contains(&0) {
                    return Err("bad_args: --horizons 必须是非空的正整数列表（如 1,5,20）".into());
                }
                i += 2;
            }
            "--horizon" => {
                let v = take_val(args, i + 1, "--horizon")?;
                primary = v
                    .parse()
                    .map_err(|_| format!("bad_args: --horizon 非法: {v}"))?;
                if primary == 0 {
                    return Err("bad_args: --horizon 必须 ≥1".into());
                }
                i += 2;
            }
            "--groups" => {
                let v = take_val(args, i + 1, "--groups")?;
                groups = v
                    .parse()
                    .map_err(|_| format!("bad_args: --groups 非法: {v}"))?;
                if groups < 2 {
                    return Err("bad_args: --groups 必须 ≥2".into());
                }
                i += 2;
            }
            "--min-names" => {
                let v = take_val(args, i + 1, "--min-names")?;
                min_names = v
                    .parse()
                    .map_err(|_| format!("bad_args: --min-names 非法: {v}"))?;
                if min_names < 3 {
                    return Err("bad_args: --min-names 必须 ≥3（截面秩相关在 2 只上无意义）".into());
                }
                i += 2;
            }
            "--strict" => {
                strict = true;
                i += 1;
            }
            "--oos-split" => {
                oos_split = Some(take_val(args, i + 1, "--oos-split")?);
                i += 2;
            }
            "--oos-folds" => {
                let v = take_val(args, i + 1, "--oos-folds")?;
                oos_folds = v
                    .parse()
                    .map_err(|_| format!("bad_args: --oos-folds 非法: {v}"))?;
                if oos_folds < 2 {
                    return Err(
                        "bad_args: --oos-folds 必须 ≥2（1 折即单次切分，用默认/--oos-split）"
                            .into(),
                    );
                }
                i += 2;
            }
            "--fdr-alpha" => {
                let v = take_val(args, i + 1, "--fdr-alpha")?;
                fdr_alpha = v
                    .parse()
                    .map_err(|_| format!("bad_args: --fdr-alpha 非法: {v}"))?;
                if !(0.0 < fdr_alpha && fdr_alpha < 1.0) {
                    return Err("bad_args: --fdr-alpha 必须落在 (0,1)".into());
                }
                i += 2;
            }
            "--hold-n" => {
                let v = take_val(args, i + 1, "--hold-n")?;
                let n: usize = v
                    .parse()
                    .map_err(|_| format!("bad_args: --hold-n 非法: {v}"))?;
                if n == 0 {
                    return Err("bad_args: --hold-n 必须 ≥1".into());
                }
                hold_n = Some(n);
                i += 2;
            }
            "--tail-cut" => {
                let v = take_val(args, i + 1, "--tail-cut")?;
                let p: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --tail-cut 非法: {v}"))?;
                if !(0.0..=0.5).contains(&p) {
                    return Err("bad_args: --tail-cut 必须在 [0, 0.5]".into());
                }
                tail_cut = p;
                i += 2;
            }
            "--cost-bps" => {
                let v = take_val(args, i + 1, "--cost-bps")?;
                let c: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --cost-bps 非法: {v}"))?;
                if c < 0.0 || !c.is_finite() {
                    return Err("bad_args: --cost-bps 必须 >=0（单边 bp）".into());
                }
                cost_bps = c;
                i += 2;
            }
            "--weight-mode" => {
                let v = take_val(args, i + 1, "--weight-mode")?;
                weight_mode = crate::alpha_portfolio::WeightMode::parse(&v).ok_or_else(|| {
                    format!(
                        "bad_args: --weight-mode 非法: {v}（可选 equal|score|inv_vol|risk_parity）"
                    )
                })?;
                i += 2;
            }
            "--capital" => {
                let v = take_val(args, i + 1, "--capital")?;
                let c: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --capital 非法: {v}"))?;
                if c <= 0.0 || !c.is_finite() {
                    return Err("bad_args: --capital 必须 >0（元）".into());
                }
                capital = c;
                i += 2;
            }
            "--neutralize" => {
                let v = take_val(args, i + 1, "--neutralize")?;
                neutralize = v
                    .split(',')
                    .map(|s| s.trim().to_string())
                    .filter(|s| !s.is_empty() && s != "none")
                    .collect();
                i += 2;
            }
            "--benchmark" => {
                benchmark = take_val(args, i + 1, "--benchmark")?;
                if benchmark.trim().is_empty() {
                    return Err("bad_args: --benchmark 不能为空（如 000300.SH）".into());
                }
                i += 2;
            }
            "--random-seeds" => {
                let v = take_val(args, i + 1, "--random-seeds")?;
                random_seeds = v
                    .parse()
                    .map_err(|_| format!("bad_args: --random-seeds 非法: {v}"))?;
                if random_seeds == 0 {
                    return Err("bad_args: --random-seeds 必须 ≥1".into());
                }
                i += 2;
            }
            "--seed" => {
                let v = take_val(args, i + 1, "--seed")?;
                seed = v
                    .parse()
                    .map_err(|_| format!("bad_args: --seed 非法: {v}"))?;
                i += 2;
            }
            "--strict-t" => {
                let v = take_val(args, i + 1, "--strict-t")?;
                strict_t = v
                    .parse()
                    .map_err(|_| format!("bad_args: --strict-t 非法: {v}"))?;
                i += 2;
            }
            "--min-ic-count" => {
                let v = take_val(args, i + 1, "--min-ic-count")?;
                min_ic_count = v
                    .parse()
                    .map_err(|_| format!("bad_args: --min-ic-count 非法: {v}"))?;
                i += 2;
            }
            "--top" => {
                let v = take_val(args, i + 1, "--top")?;
                top = v
                    .parse()
                    .map_err(|_| format!("bad_args: --top 非法: {v}"))?;
                i += 2;
            }
            "--out-dir" => {
                out_dir = take_val(args, i + 1, "--out-dir")?;
                i += 2;
            }
            "--sort" => {
                sort = take_val(args, i + 1, "--sort")?;
                i += 2;
            }
            other if cmd == "compare" && !other.starts_with("--") => {
                ids.push(other.to_string());
                i += 1;
            }
            _ => {
                panel_rest.push(args[i].clone());
                // 带值旗标要把值一起带上
                if matches!(
                    a,
                    "--pool"
                        | "--codes"
                        | "--universe-mode"
                        | "--start"
                        | "--end"
                        | "--min-listed-days"
                        | "--limit-days"
                        | "--limit-codes"
                        | "--sample-seed"
                        | "--out"
                        | "--source"
                        | "--market"
                        | "--freq"
                        | "--zoo-dir"
                ) {
                    if let Some(v) = args.get(i + 1) {
                        panel_rest.push(v.clone());
                    }
                    i += 2;
                } else {
                    i += 1;
                }
            }
        }
    }
    let panel = parse_panel_args(&panel_rest, cmd)?;
    if !strict && (oos_split.is_some() || random_seeds != alpha_bench::RANDOM_SEEDS_DEFAULT) {
        return Err(
            "bad_args: --oos-split / 非默认 --random-seeds 只在 --strict 下生效（与参考仓同规）"
                .into(),
        );
    }
    if oos_folds > 1 && !strict {
        return Err("bad_args: --oos-folds 只在 --strict 下生效".into());
    }
    if oos_folds > 1 && oos_split.is_some() {
        return Err(
            "bad_args: --oos-folds 与 --oos-split 互斥（前者按时间等分 K 折 + 扩张训练窗）".into(),
        );
    }
    // F-1（2026-10-14）：保证金量化**只在 `--source fut` 下有意义** ——
    // A 股/ETF 没有保证金/整手语义，给了就 fail-closed（**不静默忽略**：
    // 静默忽略会让用户以为"已经按保证金算过了"，而产物里其实没变）。
    if (margin_budget.is_some() || margin_max_names.is_some())
        && panel.source != alpha_panel::DataSource::Fut
    {
        return Err(
            "bad_args: --margin-budget / --margin-max-names 只在 --source fut 下生效\
             （A 股/ETF 无保证金语义；见 .agents/docs/因子系统.md §9 F-1）"
                .into(),
        );
    }
    Ok((
        BenchArgs {
            panel,
            alphas,
            zoo,
            themes,
            horizons,
            primary,
            groups,
            min_names,
            strict,
            oos_split,
            oos_folds,
            fdr_alpha,
            hold_n,
            tail_cut,
            cost_bps,
            weight_mode,
            capital,
            margin_budget,
            margin_max_names,
            neutralize,
            benchmark,
            random_seeds,
            seed,
            strict_t,
            min_ic_count,
            top,
            out_dir,
            sort,
        },
        ids,
    ))
}

fn utc_stamp() -> String {
    let d = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default();
    let secs = d.as_secs();
    let days = (secs / 86400) as i64;
    let (h, mi, s) = ((secs % 86400) / 3600, (secs % 3600) / 60, secs % 60);
    let mut y = 1970i64;
    let mut rem = days;
    loop {
        let leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
        let dy = if leap { 366 } else { 365 };
        if rem < dy {
            break;
        }
        rem -= dy;
        y += 1;
    }
    let leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
    let mdays = [
        31,
        if leap { 29 } else { 28 },
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    let mut m = 0usize;
    while rem >= mdays[m] {
        rem -= mdays[m];
        m += 1;
    }
    format!(
        "{:04}{:02}{:02}T{:02}{:02}{:02}{:03}Z",
        y,
        m + 1,
        rem + 1,
        h,
        mi,
        s,
        d.subsec_millis()
    )
}

/// `fut.fut_variety` 的一行（F-1 保证金量化的输入）。
/// `margin_per_lot` 单位 = **元/手**（实测 C≈2216 / SA≈2266 / FG≈2568 / RM≈2648，公司保证金口径）。
#[derive(Debug, Clone, Default)]
struct FutSpec {
    margin_per_lot: Option<f64>,
    /// 是否在「1 万元档」筛选范围内（**只报告不强制剔除**：本金放大后它们就该可做）
    in_scope: bool,
    reject_reason: String,
}

/// F-1 逐期可行性读数（落 `margin/<id>.csv`）。
#[derive(Debug, Clone)]
struct MarginRow {
    date: usize,
    side: &'static str,
    /// 该期该侧名单人数（量化前）
    n_in: usize,
    n_affordable: usize,
    n_excluded: usize,
    margin_used: f64,
    /// 保证金占用率（分母 = 本金，不是预算）
    usage: f64,
    reasons: String,
}

/// F-1 单因子单侧的汇总读数（落 `rows.csv` 的 top 侧四列）。
#[derive(Debug, Clone, Default)]
struct MarginStats {
    n_periods: usize,
    affordable_sum: usize,
    excluded_sum: usize,
    usage_sum: f64,
    usage_max: f64,
    reasons: BTreeMap<String, usize>,
}

impl MarginStats {
    /// 把另一个统计量并入本统计量（跨因子累加：run 级读数 = 逐因子读数之和，
    /// 均值用**合计/合计期数**算，不是"均值的均值"）。
    fn absorb(&mut self, other: &MarginStats) {
        self.n_periods += other.n_periods;
        self.affordable_sum += other.affordable_sum;
        self.excluded_sum += other.excluded_sum;
        self.usage_sum += other.usage_sum;
        if other.usage_max > self.usage_max {
            self.usage_max = other.usage_max;
        }
        for (k, v) in &other.reasons {
            *self.reasons.entry(k.clone()).or_insert(0) += *v;
        }
    }
    fn mean_affordable(&self) -> f64 {
        if self.n_periods == 0 {
            f64::NAN
        } else {
            self.affordable_sum as f64 / self.n_periods as f64
        }
    }
    fn mean_excluded(&self) -> f64 {
        if self.n_periods == 0 {
            f64::NAN
        } else {
            self.excluded_sum as f64 / self.n_periods as f64
        }
    }
    fn mean_usage(&self) -> f64 {
        if self.n_periods == 0 {
            f64::NAN
        } else {
            self.usage_sum / self.n_periods as f64
        }
    }
    fn reasons_text(&self) -> String {
        if self.reasons.is_empty() {
            "-".into()
        } else {
            self.reasons
                .iter()
                .map(|(k, v)| format!("{k}:{v}"))
                .collect::<Vec<_>>()
                .join("|")
        }
    }
}

/// F-1：读 `fut.fut_variety`（**唯一**保证金来源；缺表/缺列 ⇒ 明确报错，不静默降级）。
fn load_fut_specs(
    conn: &duckdb::Connection,
) -> Result<BTreeMap<String, FutSpec>, Box<dyn std::error::Error>> {
    let mut stmt = conn
        .prepare("SELECT variety, margin_per_lot, in_scope, reject_reason FROM fut.fut_variety")
        .map_err(|e| {
            format!(
                "error: --margin-budget/--margin-max-names 需要 fut.fut_variety（元/手 保证金）：{e}\
                 —— 期货库未挂载或表缺失；不静默降级为『无保证金约束』"
            )
        })?;
    let rows = stmt.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, Option<f64>>(1)?,
            r.get::<_, Option<bool>>(2)?,
            r.get::<_, Option<String>>(3)?,
        ))
    })?;
    let mut m: BTreeMap<String, FutSpec> = BTreeMap::new();
    for row in rows {
        let (v, mpl, in_scope, reason) = row?;
        m.insert(
            v.to_ascii_uppercase(),
            FutSpec {
                margin_per_lot: mpl,
                in_scope: in_scope.unwrap_or(false),
                reject_reason: reason.unwrap_or_default(),
            },
        );
    }
    if m.is_empty() {
        return Err(
            "error: fut.fut_variety 为空 —— 无法做保证金量化（先跑期货日更/规则落地）".into(),
        );
    }
    Ok(m)
}

/// 一条 bench 结果行（同一因子多期限）。
struct BenchRow {
    id: String,
    per_h: Vec<(usize, alpha_bench::IcStats)>,
    category: String,
    fingerprint: String,
    monotonicity: f64,
    spread: f64,
    /// 分层组合完整结果（含空组、极差用的组、逐日净值）
    group: alpha_bench::GroupResult,
    /// 多折 OOS 的逐折配对 t（`--oos-folds K`；K=1 时为空）
    fold_stats: Vec<alpha_bench::FoldStat>,
    /// P0：两侧组合的换手/重合度摘要
    side_stats: Vec<Value>,
    /// P0：两侧组合的逐日成员（用于落 `holdings/*.csv` 与调仓差分）
    side_series: Vec<alpha_bench::SidePortfolio>,
    /// P0：净值级绩效（非重叠为主 + 基准超额 + 重叠参照）
    perf: Value,
    /// P0：逐期明细 `(日期下标, 是否非重叠, top 收益, bottom 收益, 基准收益)`
    perf_rows: Vec<(usize, bool, f64, f64, f64)>,
    /// F-2（2026-10-14）：`perf/<id>.csv` 的追加列（与 `perf_rows` **逐期对齐**）：
    /// `(ls_ret, ls_nav, top_nav_net, bottom_nav_net)`。
    /// `ls_nav` 只在非重叠期复利（与 `top_nav` 同一规则）；`*_nav_net` 按 `cost_bps` 各自扣成本。
    perf_extras: Vec<(f64, f64, f64, f64)>,
    /// A6（2026-10-10）：容量/集中度 —— 持仓标的成交额中位数、单仓占日成交额比、最高 5% 期数收益占比
    cap_adv_median: f64,
    cap_pos_pct_median: f64,
    ret_top5pct_share: f64,
    /// A5：中性化自证 —— 残差与暴露的 |corr| 最大值（未中性化时 NaN）
    neut_resid_corr_max: f64,
    /// A6：拥挤度 —— 与其他因子的平均持仓重合度（Jaccard，top 侧；单因子 run 为 NaN）
    crowd_jaccard_mean: f64,
    /// §9.3#9 归因：名级贡献 `(code, 贡献, 出现期数)`（top 侧；恒等式 Σ贡献 = Σ期收益）
    name_contrib: Vec<(usize, f64, usize)>,
    /// §9.3#9 归因：贡献最大的 5 只标的占总收益的份额（总收益 ≤0 ⇒ NaN）
    ret_top5name_share: f64,
    /// 严格门的全样本配对 t 与 IC 天数（R-10 用它算 p 值；非严格模式不用）
    t_full: f64,
    ic_count: usize,
    ic_primary: Vec<(usize, f64)>,
    /// F-1（2026-10-14）：期货保证金可行性逐期读数（未启用保证金量化时为空）
    margin_rows: Vec<MarginRow>,
    /// F-1：top 侧汇总读数（落 rows.csv 四列）
    margin_top: MarginStats,
}

/// 选择结果：`(实际入选项, --theme 命中项)` —— 后者只用于 **report.md 回显**
/// （命中数 + family 分布），不参与求值口径。
type BenchSelection<'a> = (Vec<&'a RawDef>, Vec<&'a RawDef>);

/// 选择因子。合并语义（F-4，2026-10-14）：
/// - 都没给 ⇒ 全库（受 `--zoo` 限制）；
/// - 只给 `--alphas` ⇒ 恰好这些 id；只给 `--theme` ⇒ 主题命中项；
/// - **两者都给 ⇒ 并集**（`∪`）—— 想"主题 + 额外指定几条"不必再手工列 id；
/// - `--zoo` 是**硬范围**（对以上所有条件取交，含 theme 命中计数）。
///
/// 主题口径与 `alpha list --theme` 共用 [`theme_match`]（**同一份**，不许复制）。
fn bench_select<'a>(reg: &'a Registry, a: &BenchArgs) -> Result<BenchSelection<'a>, String> {
    if let Some(v) = &a.alphas {
        for id in v {
            if !reg.defs.iter().any(|d| &d.id == id) {
                return Err(format!("bad_args: 未知 alpha id '{id}'"));
            }
        }
    }
    let in_zoo = |d: &RawDef| a.zoo.as_deref().map(|z| d.zoo == z).unwrap_or(true);
    let theme_hits: Vec<&RawDef> = reg
        .defs
        .iter()
        .filter(|d| in_zoo(d) && !a.themes.is_empty() && theme_match(&d.theme, &a.themes))
        .collect();
    let no_filter = a.alphas.is_none() && a.themes.is_empty();
    let mut sel: Vec<&RawDef> = reg
        .defs
        .iter()
        .filter(|d| in_zoo(d))
        .filter(|d| {
            no_filter
                || a.alphas
                    .as_ref()
                    .map(|v| v.iter().any(|x| x == &d.id))
                    .unwrap_or(false)
                || (!a.themes.is_empty() && theme_match(&d.theme, &a.themes))
        })
        .collect();
    sel.sort_by(|x, y| x.id.cmp(&y.id));
    if sel.is_empty() {
        return Err("bad_args: 选择条件没命中任何因子（检查 --zoo/--alphas/--theme）".to_string());
    }
    Ok((sel, theme_hits))
}

/// `family` 分布（有序，供 report.md 与 json 回显）：`[(族名, 个数)]`，按个数降序、同数按名升序。
pub fn family_histogram<'a, I: Iterator<Item = &'a RawDef>>(it: I) -> Vec<(String, usize)> {
    let mut m: BTreeMap<String, usize> = BTreeMap::new();
    for d in it {
        *m.entry(d.family().to_string()).or_insert(0) += 1;
    }
    let mut v: Vec<(String, usize)> = m.into_iter().collect();
    v.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    v
}

/// 分布 → 一行文本：`trend 12 / reversal 40 / composite 5`。
pub fn hist_text(h: &[(String, usize)]) -> String {
    if h.is_empty() {
        return "-".into();
    }
    h.iter()
        .map(|(k, n)| format!("{k} {n}"))
        .collect::<Vec<_>>()
        .join(" / ")
}

/// bench 的返回值：`(json 数据, 人读摘要, 逐因子结果, 面板, run 目录)`
type BenchOutput = (Value, String, Vec<BenchRow>, alpha_panel::Panels, String);

fn bench_run(
    args: &[String],
    forced_ids: Option<Vec<String>>,
    for_compare: bool,
) -> Result<BenchOutput, Box<dyn std::error::Error>> {
    let (mut a, _ids) = parse_bench_args(args, if for_compare { "compare" } else { "bench" })?;
    if let Some(f) = forced_ids {
        a.alphas = Some(f);
    }
    let zoo_dir = resolve_zoo_dir(args)?;
    let reg = load_registry(&zoo_dir)?;
    let (sel, theme_hits) = bench_select(&reg, &a)?;
    // F-4：`--theme` 命中项的 family 分布（"theme 与 family 不一致"当场可见）
    let theme_family_hist = family_histogram(theme_hits.iter().copied());

    // 严格门阈值：**全量批次（>100 个因子）强制抬到 3.5**（Harvey-Liu-Zhu 2016：
    // 全库挖因子的 |t| 门槛不是 2）—— 纵切 23 个仍可用 2.0。
    let eff_strict_t = if a.strict && sel.len() > 100 {
        a.strict_t.max(alpha_bench::STRICT_T_FULL_ZOO)
    } else {
        a.strict_t
    };

    // 需要装配的列 = 各因子依赖并集 ∪ bench 自身需要（open/adj_factor/raw_high/raw_low）
    let mut needed: Vec<String> = vec![
        "close".into(),
        "open".into(),
        "adj_factor".into(),
        "raw_high".into(),
        "raw_low".into(),
        // R-06：可交易性还要判"零成交"，故刻意装配 volume
        "volume".into(),
        // A6（2026-10-10）：容量指标（持仓标的成交额中位数 / 单仓占日成交额比）需要 amount
        "amount".into(),
    ];
    for d in &sel {
        needed.extend(needed_cols(d));
    }
    needed.sort();
    needed.dedup();

    let conn = open_biz()?;
    let req = alpha_panel::PanelRequest {
        pool: a.panel.pool.clone(),
        codes: a.panel.codes.clone(),
        source: a.panel.source,
        universe_mode: a.panel.universe_mode,
        start: a.panel.start.clone(),
        end: a.panel.end.clone(),
        min_listed_days: a.panel.min_listed_days,
        needed: needed.clone(),
        limit_days: a.panel.limit_days,
        limit_codes: a.panel.limit_codes,
        sample_seed: a.panel.sample_seed,
        watermark_tolerance_days: alpha_panel::DEFAULT_WATERMARK_TOLERANCE_DAYS,
        allow_static_pit: a.panel.allow_static_pit,
        allow_partial_coverage: a.panel.allow_partial_coverage,
    };
    let t0 = std::time::Instant::now();
    let panels = alpha_panel::assemble(&conn, &req)?;
    warn_partial_coverage(&panels);

    // ── F-1（2026-10-14）：期货保证金量化（**只在 --source fut + 给了保证金参数时启用**）──
    // 口径：`margin_per_lot` 一律读 `fut.fut_variety`（元/手，公司保证金口径）；
    // 品种由面板代码派生（`C0.DCE` → `C`，见 `alpha_portfolio::variety_of_symbol`）。
    // 预算 = `--capital × --margin-budget`（缺省 0.9）；**整手向下取整**，
    // 保证金缺失/超预算的名**剔除并上报**（不静默按 0 处理）。
    let margin_on = a.margin_budget.is_some() || a.margin_max_names.is_some();
    let margin_budget_eff = a
        .margin_budget
        .unwrap_or(crate::alpha_portfolio::MARGIN_BUDGET_DEFAULT);
    let fut_specs: BTreeMap<String, FutSpec> = if margin_on {
        load_fut_specs(&conn)?
    } else {
        BTreeMap::new()
    };
    let code_margin: Vec<Option<f64>> = panels
        .codes
        .iter()
        .map(|c| {
            crate::alpha_portfolio::variety_of_symbol(c)
                .and_then(|v| fut_specs.get(&v))
                .and_then(|s| s.margin_per_lot)
        })
        .collect();
    let margin_missing_codes: Vec<String> = panels
        .codes
        .iter()
        .zip(code_margin.iter())
        .filter(|(_, m)| m.is_none())
        .map(|(c, _)| c.clone())
        .collect();

    // ── P0-2 基准：指数库 idx 未必在（缺则**显式降级**为 NaN 并记 provenance，不让 bench 整体失败）
    let idx_attach_err = crate::lake_attach(&conn, "idx", "idx", false).err();
    let (bench_px, bench_miss, bench_err) = if idx_attach_err.is_none() {
        match alpha_panel::benchmark_opens(&conn, &a.benchmark, &panels.dates) {
            Ok((px, miss)) => (Some(px), miss, None),
            Err(e) => (None, 0usize, Some(e)),
        }
    } else {
        (
            None,
            0usize,
            Some(
                idx_attach_err
                    .map(|e| e.to_string())
                    .unwrap_or_else(|| "idx 挂载失败".into()),
            ),
        )
    };
    let bench_fwd: Option<Vec<f64>> = bench_px
        .as_ref()
        .map(|px| alpha_bench::series_forward_returns(px, a.primary));
    let tradable = alpha_panel::tradable_mask(&panels)?;
    let uni = panels
        .grids
        .get("in_universe")
        .ok_or("面板缺 in_universe")?;
    let adj_open = panels.grids.get("open").ok_or("面板缺 open")?;

    let mut rets: BTreeMap<usize, alpha_ops::Grid> = BTreeMap::new();
    for h in a.horizons.iter().chain(std::iter::once(&a.primary)) {
        rets.entry(*h)
            .or_insert_with(|| alpha_bench::forward_returns(adj_open, &tradable, *h));
    }

    let nd = panels.n_dates;
    // `--oos-folds K>1` 时走多折路径，**不再**算单次 70/30（避免报告里两套 OOS 数字打架）
    let split_idx: Option<usize> = if a.strict && a.oos_folds <= 1 {
        match &a.oos_split {
            Some(d) => panels.dates.iter().position(|x| x.as_str() > d.as_str()),
            None => Some((nd as f64 * 0.7) as usize),
        }
    } else {
        None
    };

    let mut rows: Vec<BenchRow> = Vec::new();
    let mut skipped: Vec<Value> = Vec::new();
    // F-1（2026-10-14）：run 级（跨因子）保证金读数累加器 —— [0]=top 侧、[1]=bottom 侧
    let mut margin_run: Vec<MarginStats> = vec![MarginStats::default(), MarginStats::default()];
    for def in &sel {
        let gate_out = gate(def);
        if !gate_out.errors.is_empty() {
            skipped.push(json!({"id": def.id, "reason": format!("静态门未过: {}", gate_out.errors.join("；"))}));
            continue;
        }
        let raw = match eval_def(def, &panels.grids) {
            Ok(g) => g,
            Err(e) => {
                skipped.push(json!({"id": def.id, "reason": format!("求值失败: {e}")}));
                continue;
            }
        };
        let mut f = raw;
        for i in 0..f.data.len() {
            if uni.data[i] != 1.0 {
                f.data[i] = f64::NAN;
            }
        }
        // ── A5（2026-10-10）：中性化（逐日截面 OLS 残差化；空 = 跳过 ⇒ 历史行为逐位不变）──
        let neut_resid_corr_max = if a.neutralize.is_empty() {
            f64::NAN
        } else {
            neutralize_grid(&mut f, &panels, &a.neutralize, a.min_names)?
        };
        let mut per_h: Vec<(usize, alpha_bench::IcStats)> = Vec::new();
        for h in &a.horizons {
            let r = rets.get(h).unwrap();
            let s = alpha_bench::ic_series(&f, r, a.min_names, Some(&panels.eval_keep));
            per_h.push((*h, alpha_bench::stats(&s)));
        }
        // A1 组合层：波动率网格（60 日已实现波动，供 --weight-mode inv_vol/risk_parity）
        let volg: Option<alpha_ops::Grid> = panels.grids.get("close").map(|cl| {
            let mut r = cl.clone();
            for c in 0..cl.n_codes {
                let mut prev = f64::NAN;
                for d in 0..cl.n_dates {
                    let x = cl.at(c, d);
                    let v = if prev.is_finite() && x.is_finite() && prev != 0.0 {
                        x / prev - 1.0
                    } else {
                        f64::NAN
                    };
                    r.set(c, d, v);
                    prev = x;
                }
            }
            let w = 60usize;
            let mut out = cl.clone();
            for c in 0..cl.n_codes {
                for d in 0..cl.n_dates {
                    if d + 1 < w {
                        out.set(c, d, f64::NAN);
                        continue;
                    }
                    let (mut n, mut s, mut s2) = (0usize, 0.0f64, 0.0f64);
                    for k in (d + 1 - w)..=d {
                        let x = r.at(c, k);
                        if x.is_finite() {
                            n += 1;
                            s += x;
                            s2 += x * x;
                        }
                    }
                    let val = if n >= 2 {
                        let m = s / n as f64;
                        let var = (s2 - n as f64 * m * m) / (n as f64 - 1.0);
                        if var > 0.0 { var.sqrt() } else { f64::NAN }
                    } else {
                        f64::NAN
                    };
                    out.set(c, d, val);
                }
            }
            out
        });
        let primary_ret = rets.get(&a.primary).unwrap();
        let primary_ic =
            alpha_bench::ic_series(&f, primary_ret, a.min_names, Some(&panels.eval_keep));

        let mut fold_stats: Vec<alpha_bench::FoldStat> = Vec::new();
        let (t_full, t_train, t_test, ic_count) = if a.strict {
            let rand = alpha_bench::random_ic_series(
                &f,
                primary_ret,
                a.min_names,
                a.random_seeds,
                a.seed,
                Some(&panels.eval_keep),
            );
            let diff = alpha_bench::paired_diff(&primary_ic, &rand);
            let (tf, n) = alpha_bench::paired_t(&diff);
            if a.oos_folds > 1 {
                // R-11：多折（按时间等分 + 扩张训练窗）
                fold_stats = alpha_bench::fold_stats(&diff, a.oos_folds);
            }
            let (ttr, tte) = match split_idx {
                Some(sp) => {
                    let tr: Vec<(usize, f64)> =
                        diff.iter().filter(|(d, _)| *d < sp).copied().collect();
                    let te: Vec<(usize, f64)> =
                        diff.iter().filter(|(d, _)| *d >= sp).copied().collect();
                    if tr.len() < 2 || te.len() < 2 {
                        (None, None)
                    } else {
                        (
                            Some(alpha_bench::paired_t(&tr).0),
                            Some(alpha_bench::paired_t(&te).0),
                        )
                    }
                }
                None => (None, None),
            };
            (tf, ttr, tte, n)
        } else {
            (0.0, None, None, primary_ic.len())
        };

        let category = if a.strict {
            if fold_stats.is_empty() {
                alpha_bench::categorise_strict(
                    ic_count,
                    t_full,
                    t_train,
                    t_test,
                    eff_strict_t,
                    a.min_ic_count,
                )
            } else {
                alpha_bench::categorise_strict_folds(
                    ic_count,
                    t_full,
                    &fold_stats,
                    eff_strict_t,
                    a.min_ic_count,
                )
            }
            .as_str()
            .to_string()
        } else {
            let st = alpha_bench::stats(&primary_ic);
            // F-5（2026-10-14）：`ic_count == 0` ⇒ `unavailable`（算不出值）与 `dead`（算了但无效）分列。
            alpha_bench::categorise_loose(&st, a.min_ic_count)
                .as_str()
                .to_string()
        };

        let g = alpha_bench::group_equity(
            &f,
            primary_ret,
            a.groups,
            a.min_names,
            Some(&panels.eval_keep),
        );

        // ── P0 组合视角：入选名单（落盘）+ 换手率/重合度。
        // 名单与 `group_equity` 同源（同一 `assign_groups`），一致性由单测跨路径对拍钉住。
        let sel = alpha_bench::select_quantiles(&f, a.groups, a.min_names, Some(&panels.eval_keep));
        // fail-closed 一致性守卫：不变量被破坏时宁可报错，也不要落一份"组号对不上"的名单
        if sel.groups != a.groups {
            return Err(format!(
                "error: 内部不一致：selection.groups={} 与 --groups={} 不符",
                sel.groups, a.groups
            )
            .into());
        }
        let (lo_g, hi_g) = g.spread_groups.unwrap_or((0, a.groups.saturating_sub(1)));
        // F-1（2026-10-14）：启用保证金量化时，`side_series` 里的成员**已是可建仓名单**
        // （权重改由保证金占比给出，见 `margin_w`）—— 这样换手/重合/持仓数/holdings 落盘
        // 与本行绩效仍然同源（同一批名单），不会出现"能算收益但下不了单"的组合。
        let mut margin_w: Vec<BTreeMap<usize, Vec<f64>>> = vec![BTreeMap::new(), BTreeMap::new()];
        let mut margin_sides: Vec<MarginStats> =
            vec![MarginStats::default(), MarginStats::default()];
        let mut margin_rows: Vec<MarginRow> = Vec::new();
        let mut side_series: Vec<alpha_bench::SidePortfolio> = Vec::new();
        for (si, (side, gi, top_side)) in [("top", hi_g, true), ("bottom", lo_g, false)]
            .into_iter()
            .enumerate()
        {
            let members: alpha_bench::DayMembers = sel
                .members
                .iter()
                .map(|(d, per_group)| {
                    let mem = per_group.get(gi).cloned().unwrap_or_default();
                    let mem = alpha_bench::take_extreme(&mem, a.hold_n, top_side);
                    // A1 组合层：尾部剔除（动量崩溃对策）—— 该侧最极端的 tail_cut 比例不持有
                    let (lo, hi) =
                        crate::alpha_portfolio::tail_cut_bounds(mem.len(), top_side, a.tail_cut);
                    let mem = mem[lo..hi].to_vec();
                    if !margin_on {
                        return (*d, mem);
                    }
                    let spec: Vec<Option<f64>> = mem.iter().map(|c| code_margin[*c]).collect();
                    let alloc = crate::alpha_portfolio::margin_quantize(
                        a.capital,
                        margin_budget_eff,
                        &spec,
                        a.margin_max_names,
                    );
                    let mut kept: Vec<usize> = Vec::with_capacity(alloc.n_affordable);
                    let mut w: Vec<f64> = Vec::with_capacity(alloc.n_affordable);
                    for (k, c) in mem.iter().enumerate() {
                        if alloc.lots[k] > 0 {
                            kept.push(*c);
                            w.push(alloc.weights[k]);
                        }
                    }
                    if !w.is_empty() {
                        margin_w[si].insert(*d, w);
                    }
                    let st = &mut margin_sides[si];
                    st.n_periods += 1;
                    st.affordable_sum += alloc.n_affordable;
                    st.excluded_sum += alloc.excluded.len();
                    if alloc.usage.is_finite() {
                        st.usage_sum += alloc.usage;
                        if alloc.usage > st.usage_max {
                            st.usage_max = alloc.usage;
                        }
                    }
                    for (_, r) in &alloc.excluded {
                        *st.reasons.entry(r.to_string()).or_insert(0) += 1;
                    }
                    let reasons = if alloc.excluded.is_empty() {
                        "-".to_string()
                    } else {
                        let mut m: BTreeMap<&str, usize> = BTreeMap::new();
                        for (_, r) in &alloc.excluded {
                            *m.entry(r).or_insert(0) += 1;
                        }
                        m.iter()
                            .map(|(k, v)| format!("{k}:{v}"))
                            .collect::<Vec<_>>()
                            .join("|")
                    };
                    margin_rows.push(MarginRow {
                        date: *d,
                        side,
                        n_in: mem.len(),
                        n_affordable: alloc.n_affordable,
                        n_excluded: alloc.excluded.len(),
                        margin_used: alloc.margin_used,
                        usage: alloc.usage,
                        reasons,
                    });
                    (*d, kept)
                })
                .collect();
            side_series.push(alpha_bench::SidePortfolio {
                side,
                group: gi,
                members,
            });
        }
        margin_run[0].absorb(&margin_sides[0]);
        margin_run[1].absorb(&margin_sides[1]);

        // 🔴 2026-10-08 审查 F1/F2：**换手、重合度、绩效必须落在同一批非重叠调仓期上**，
        // 且都跟着 `--hold-n` 的**实际持仓名单**走。修复前的两处不一致：
        //   F1：绩效取自整组（`group_equity`），而名单/换手取 `--hold-n` 的前 N 只
        //       ⇒ 同一行把两个组合并置且无标注（实测 --hold-n 10 的行：整组 +15.79%/年 vs
        //       该组合 +1.62%/年，超额 −6.09% vs −20.3% 符号翻转）；
        //   F2：年化换手用**相邻评估日**日频均值 × 244/H，而绩效走 H 日非重叠网格
        //       ⇒ 实测低估 1.88~2.19 倍（gtja191_001 16.55 → 36.24），且该乘子只在
        //       「均值=每期换手」时才成立 —— 报告值原本既非日频年化也非每期年化。
        let eval_dates: Vec<usize> = g.dates.clone();
        let nl_idx = alpha_bench::nonoverlap_pick(eval_dates.len(), a.primary);
        let nl_pos: std::collections::BTreeSet<usize> = nl_idx.iter().copied().collect();
        let pos_of: std::collections::BTreeMap<usize, usize> = eval_dates
            .iter()
            .enumerate()
            .map(|(i, d)| (*d, i))
            .collect();
        let nonoverlap_members = |members: &alpha_bench::DayMembers| -> alpha_bench::DayMembers {
            members
                .iter()
                .filter(|(d, _)| pos_of.get(d).map(|p| nl_pos.contains(p)).unwrap_or(false))
                .cloned()
                .collect()
        };
        let mut side_stats: Vec<Value> = Vec::new();
        for sp in &side_series {
            let mem_nl = nonoverlap_members(&sp.members);
            let tv = alpha_bench::turnover_one_way(&mem_nl);
            let ov = alpha_bench::overlap_ratio(&mem_nl);
            let n_mean = if sp.members.is_empty() {
                f64::NAN
            } else {
                sp.members.iter().map(|(_, v)| v.len() as f64).sum::<f64>()
                    / sp.members.len() as f64
            };
            side_stats.push(json!({
                "side": sp.side, "group": sp.group,
                "n_days": sp.members.len(), "n_rebalance": mem_nl.len(), "hold_n_mean": n_mean,
                "turnover_ann": alpha_bench::annualized_turnover(&tv, 244.0 / a.primary as f64),
                "turnover_mean": alpha_bench::mean_of(&tv),
                "overlap_mean": alpha_bench::mean_of(&ov),
            }));
        }

        // ── P0-2 净值级绩效：**非重叠口径为主**（每 H 个评估日取一个 ⇒ 近似"每 H 日调仓一次"），
        // 重叠口径（逐日复利）会把同一段行情重复计入 ⇒ 夏普高估，只作参考并显式标注。
        // ⚠️ 2026-10-08 F1：绩效改由**实际持仓名单**（`--hold-n` 之后的）等权合成，与换手/名单同源。
        let ppy = 244.0 / a.primary as f64;
        // A1：加权口径（--weight-mode）；equal 时与历史 members_returns 逐位等价。
        // F-1：启用保证金量化时，权重改由 `margin_w`（保证金占比）给出 ——
        // **同一个 `weights()` 分支只在未启用时走**，所以两条路径不会各算一套。
        let weights_for =
            |top_side: bool, d: usize, mem: &[usize], mw: &BTreeMap<usize, Vec<f64>>| -> Vec<f64> {
                if let Some(w) = mw.get(&d).filter(|w| w.len() == mem.len()) {
                    return w.clone();
                }
                let scores: Vec<f64> = mem
                    .iter()
                    .map(|c| {
                        let v = f.at(*c, d);
                        if top_side { v } else { -v }
                    })
                    .collect();
                let vols: Vec<f64> = mem
                    .iter()
                    .map(|c| volg.as_ref().map(|g| g.at(*c, d)).unwrap_or(f64::NAN))
                    .collect();
                crate::alpha_portfolio::weights(a.weight_mode, &scores, &vols)
            };
        let member_returns = |members: &alpha_bench::DayMembers,
                              top_side: bool,
                              mw: &BTreeMap<usize, Vec<f64>>|
         -> Vec<f64> {
            let idx = pos_of.clone();
            let mut out: Vec<f64> = vec![f64::NAN; eval_dates.len()];
            for (d, mem) in members {
                let w = weights_for(top_side, *d, mem, mw);
                let r = crate::alpha_portfolio::weighted_return(primary_ret, mem, &w, *d);
                if let Some(p) = idx.get(d) {
                    out[*p] = r;
                }
            }
            out
        };
        let mw_empty: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
        let (mw_top, mw_bot) = if margin_on {
            (margin_w[0].clone(), margin_w[1].clone())
        } else {
            (mw_empty.clone(), mw_empty.clone())
        };
        let gmap: std::collections::BTreeMap<usize, Vec<f64>> =
            g.group_returns.iter().cloned().collect();
        // ⚠️ 整组收益序列仍保留（供报告里"整组 vs 前 N 只"对照与 IC/分层使用），
        // 但**绩效主列**自 2026-10-08 F1 起走上面的 `member_returns`（与名单同源）。
        let whole_group_series = |group: usize| -> Vec<f64> {
            eval_dates
                .iter()
                .map(|d| {
                    gmap.get(d)
                        .and_then(|v| v.get(group))
                        .copied()
                        .unwrap_or(f64::NAN)
                })
                .collect()
        };
        let bench_series: Vec<f64> = match &bench_fwd {
            Some(b) => eval_dates
                .iter()
                .map(|d| *b.get(*d).unwrap_or(&f64::NAN))
                .collect(),
            None => vec![f64::NAN; eval_dates.len()],
        };
        let finite =
            |v: &[f64]| -> Vec<f64> { v.iter().copied().filter(|x| !x.is_nan()).collect() };
        // ⚠️ **公平性**：top / bottom / 基准必须落在**同一批非重叠期**上比较 ——
        // 否则"某侧少了几期"会让年化/夏普不可比（实测 alpha101_001 top 28 期 vs bottom 34 期）。
        // 🔴 2026-10-08 F1：两侧改用**实际持仓名单**合成的收益序列（`--hold-n` 之后），
        // 与 `side_stats` 的换手/重合度同源 ⇒ 同一行的「持仓数/换手」与「年化/超额」是**同一个组合**。
        let top_all = member_returns(&side_series[0].members, true, &mw_top);
        let bot_all = member_returns(&side_series[1].members, false, &mw_bot);
        let common: Vec<usize> = nl_idx
            .iter()
            .copied()
            .filter(|i| {
                !top_all[*i].is_nan() && !bot_all[*i].is_nan() && !bench_series[*i].is_nan()
            })
            .collect();
        let pick = |v: &[f64]| -> Vec<f64> { common.iter().map(|i| v[*i]).collect() };
        // ── A2 成本模型（2026-10-10）：逐期单边换手 x 单边 bp 扣在净值上；cost_bps=0 ⇒ 与主列逐位相同 ──
        // 🔴 2026-10-11 AL-01（critical）：第一版换手取**逐评估日**单日值取样
        // （turnover_one_way(&sp.members) 再按 common 下标捞），与 side_stats 的
        // 非重叠期口径不同源 —— 持有期越长低估越狠（lane 实测 H=5 ≈2.6×、
        // H=20 ≈26×，推翻「月度成本可控 0.13pct」结论）。修复 = 与 side_stats
        // 完全同源：换手按非重叠调仓期窗口计算，对齐规则见
        // alpha_portfolio::align_turnover_for_cost。
        let tv_aligned = |sp: &alpha_bench::SidePortfolio| -> Vec<f64> {
            let mem_nl = nonoverlap_members(&sp.members);
            let tv_map: std::collections::BTreeMap<usize, f64> =
                alpha_bench::turnover_one_way(&mem_nl)
                    .iter()
                    .map(|(d, x)| (*d, *x))
                    .collect();
            crate::alpha_portfolio::align_turnover_for_cost(&tv_map, &common, &eval_dates)
        };
        // 净值序列 → 绩效（`cost_bps=0` 时 `nav_net` 与 `nav_gross` 逐位相同 ⇒ 与旧口径逐位一致）
        let net_perf_from_nav = |nav_net: &[f64], g: &[f64]| -> alpha_bench::PerfStat {
            let mut rets: Vec<f64> = Vec::with_capacity(nav_net.len());
            for i in 0..nav_net.len() {
                if i == 0 {
                    rets.push(g.first().copied().unwrap_or(0.0));
                } else {
                    rets.push(nav_net[i] / nav_net[i - 1] - 1.0);
                }
            }
            alpha_bench::perf_from_returns(&rets, ppy)
        };
        let mut perf = serde_json::Map::new();
        // ⚠️ 2026-10-08 F1：主列 = **实际持仓组合**（`--hold-n` 之后）；
        // 同时把「整组」口径并列落进 bench.json（`*_whole_group`）—— 两个组合都有数，
        // 但**主列只可能是同一个组合**，不再出现"同一行两个口径且无标注"。
        // ── F-2（2026-10-14）：**多空合成层** ──
        // 缺陷（生产模式实测）：`perf/<id>.csv` 只有 top/bottom/bench 三侧数列，**无任何合成列**；
        // `rows.csv` 的 `spread` 是"首末分层**净值**之差"（group_equity 口径），**不是**可交易的
        // 多空收益；成本模型只建 top 侧换手 ⇒ 真多空不可复现。
        // 合成口径（写清，别混）：
        //   ① `ls_ret = top_ret − bottom_ret`（同一批**非重叠期**，等价于两腿等名义额的多空组合期收益）；
        //   ② `ls_nav` = 由 `ls_ret` 在非重叠期复利（**与 `top_nav` 完全同一条规则**）；
        //   ③ 绩效 `ls_ann/ls_vol/ls_sharpe/ls_mdd/ls_total/ls_n_periods` **复用同一个
        //      `perf_from_returns`**（不另造统计）；
        //   ④ 成本**两侧都进**：两腿各自按自己的单边换手 × `cost_bps` 扣成本，
        //      统计口径的净多空 = 两腿**净收益之差**的绩效（`ls_*_net`），
        //      展示口径的 `ls_nav_net`（perf csv）= **两腿净净值之差**（`top_nav_net − bottom_nav_net`）。
        //      两者构造不同（一个复利收益差、一个净值差），报告里分别标注，别当同一个数用。
        let ls_all: Vec<f64> = (0..eval_dates.len())
            .map(|i| top_all[i] - bot_all[i])
            .collect();
        let ls_perf = alpha_bench::perf_from_returns(&pick(&ls_all), ppy);
        let tv_top = tv_aligned(&side_series[0]);
        let tv_bot = tv_aligned(&side_series[1]);
        let g_top = pick(&top_all);
        let g_bot = pick(&bot_all);
        let nav_net_top = crate::alpha_portfolio::apply_cost_to_nav(
            &alpha_bench::nav_from_returns(&g_top),
            &tv_top,
            a.cost_bps,
        );
        let nav_net_bot = crate::alpha_portfolio::apply_cost_to_nav(
            &alpha_bench::nav_from_returns(&g_bot),
            &tv_bot,
            a.cost_bps,
        );
        let p_net_top = net_perf_from_nav(&nav_net_top, &g_top);
        let p_net_bot = net_perf_from_nav(&nav_net_bot, &g_bot);
        let ls_net_rets: Vec<f64> = (0..nav_net_top.len())
            .map(|i| {
                let rt = if i == 0 {
                    g_top.first().copied().unwrap_or(0.0)
                } else {
                    nav_net_top[i] / nav_net_top[i - 1] - 1.0
                };
                let rb = if i == 0 {
                    g_bot.first().copied().unwrap_or(0.0)
                } else {
                    nav_net_bot[i] / nav_net_bot[i - 1] - 1.0
                };
                rt - rb
            })
            .collect();
        let ls_net_perf = alpha_bench::perf_from_returns(&ls_net_rets, ppy);
        for (side, series, gi) in [("top", &top_all, hi_g), ("bottom", &bot_all, lo_g)] {
            let p_nl = alpha_bench::perf_from_returns(&pick(series), ppy);
            let p_net = if side == "top" { p_net_top } else { p_net_bot };
            let p_all = alpha_bench::perf_from_returns(&finite(series), ppy);
            let wg = whole_group_series(gi);
            let p_wg = alpha_bench::perf_from_returns(&pick(&wg), ppy);
            perf.insert(
                side.to_string(),
                json!({
                    "n_nonoverlap": p_nl.n, "total": p_nl.total, "ann": p_nl.ann,
                    "vol": p_nl.vol, "sharpe": p_nl.sharpe, "mdd": p_nl.mdd, "win_rate": p_nl.win_rate,
                    "dropped_nan": series.len() - finite(series).len(),
                    "overlapping_ann": p_all.ann, "overlapping_sharpe": p_all.sharpe,
                    "ann_whole_group": p_wg.ann, "sharpe_whole_group": p_wg.sharpe,
                    "n_whole_group": p_wg.n,
                    "cost_bps": a.cost_bps, "tail_cut": a.tail_cut,
                    "total_net": p_net.total, "ann_net": p_net.ann,
                    "sharpe_net": p_net.sharpe, "mdd_net": p_net.mdd,
                }),
            );
        }
        let b_nl = pick(&bench_series);
        let b_perf = alpha_bench::perf_from_returns(&b_nl, ppy);
        perf.insert(
            "benchmark".to_string(),
            json!({
                "code": a.benchmark, "n_nonoverlap": b_perf.n, "total": b_perf.total,
                "ann": b_perf.ann, "vol": b_perf.vol, "sharpe": b_perf.sharpe, "mdd": b_perf.mdd,
                "missing_days_in_panel": bench_miss,
                "error": bench_err,
            }),
        );
        for side in ["top", "bottom"] {
            let ann = perf[side]["ann"].as_f64().unwrap_or(f64::NAN);
            let ex = ann - b_perf.ann;
            if let Some(Value::Object(m)) = perf.get_mut(side) {
                m.insert("excess_ann_vs_benchmark".into(), json!(ex));
            }
        }
        // F-2：多空合成口径的绩效（与 top 侧**同一个** `perf_from_returns`）
        perf.insert(
            "long_short".to_string(),
            json!({
                "n_periods": ls_perf.n, "total": ls_perf.total, "ann": ls_perf.ann,
                "vol": ls_perf.vol, "sharpe": ls_perf.sharpe, "mdd": ls_perf.mdd,
                "win_rate": ls_perf.win_rate,
                "total_net": ls_net_perf.total, "ann_net": ls_net_perf.ann,
                "vol_net": ls_net_perf.vol, "sharpe_net": ls_net_perf.sharpe,
                "mdd_net": ls_net_perf.mdd,
                "cost_bps": a.cost_bps,
                "note": "ls_ret = top_ret − bottom_ret（同一批非重叠期）；绩效用与 top 侧同一个 perf_from_returns；\
                         净口径 = 两腿**各自**按自身单边换手扣成本后的收益差（perf/<id>.csv 的 ls_nav_net 是净值差，构造不同）",
            }),
        );
        perf.insert("periods_per_year".to_string(), json!(ppy));
        perf.insert(
            "nonoverlap_note".to_string(),
            json!(
                "非重叠口径 = 每 H 个评估日取一个（近似每 H 日调仓）；重叠口径仅作参考（夏普会被高估）；\
                 top/bottom/基准用**同一批非重叠期**（三侧均非 NaN）以保证可比"
            ),
        );
        perf.insert("common_periods".to_string(), json!(common.len()));
        let perf_json = Value::Object(perf);
        // 逐期明细（落 `perf/<id>.csv`）：日期 / 是否非重叠 / 三侧期收益
        let perf_rows: Vec<(usize, bool, f64, f64, f64)> = eval_dates
            .iter()
            .enumerate()
            .map(|(i, d)| {
                (
                    *d,
                    nl_idx.contains(&i),
                    top_all[i],
                    bot_all[i],
                    bench_series[i],
                )
            })
            .collect();

        // ── F-2（2026-10-14）：`perf/<id>.csv` 的追加列（逐期，与 `perf_rows` 对齐）──
        // `ls_ret = top_ret − bottom_ret`（NaN 传播）；`ls_nav` 只在该期**非重叠**时复利（与 top_nav 同规则）；
        // `top_nav_net / bottom_nav_net` = 各自按自身单边换手 × cost_bps 扣成本后的净值
        // （`cost_bps=0` ⇒ **逐位等于** gross 净值；乘的是 `1.0`，不是"近似"）。
        // `ls_nav_net = top_nav_net − bottom_nav_net`（两腿净值之差 —— 展示口径，与统计口径的 `ls_*_net` 构造不同）。
        let perf_extras: Vec<(f64, f64, f64, f64)> = {
            let c = a.cost_bps / 10_000.0;
            let common_pos: std::collections::BTreeMap<usize, usize> =
                common.iter().enumerate().map(|(k, i)| (*i, k)).collect();
            let (mut ls_nav, mut nt_n, mut nb_n) = (1.0f64, 1.0f64, 1.0f64);
            let mut out: Vec<(f64, f64, f64, f64)> = Vec::with_capacity(perf_rows.len());
            for (i, (_, is_nl, t, b, _)) in perf_rows.iter().enumerate() {
                if *is_nl {
                    let ft = match common_pos.get(&i) {
                        Some(k) => 1.0 - c * tv_top.get(*k).copied().unwrap_or(0.0).max(0.0),
                        None => 1.0,
                    };
                    let fb = match common_pos.get(&i) {
                        Some(k) => 1.0 - c * tv_bot.get(*k).copied().unwrap_or(0.0).max(0.0),
                        None => 1.0,
                    };
                    if !t.is_nan() {
                        nt_n *= (1.0 + t) * ft;
                    }
                    if !b.is_nan() {
                        nb_n *= (1.0 + b) * fb;
                    }
                    let lr = t - b;
                    if !lr.is_nan() {
                        ls_nav *= 1.0 + lr;
                    }
                }
                out.push((t - b, ls_nav, nt_n, nb_n));
            }
            out
        };

        // ── A6（2026-10-10）：容量 + 收益集中度（因子系统 §9.3 缺口 #8/#9）──
        // 容量 = 持仓标的的成交额中位数 + 给定资金下**单仓占日成交额比**（`--capital`，缺省 50 万）；
        // 集中度 = 非重叠期收益里**最高 5% 期数**贡献的占比（回答"收益是否靠少数几期"，本仓多次撞到）。
        let (cap_adv_median, cap_pos_pct_median) = {
            let amt = panels.grids.get("amount");
            let mut advs: Vec<f64> = Vec::new();
            for (d, mem) in &side_series[0].members {
                for c in mem {
                    if let Some(gr) = amt {
                        let v = gr.at(*c, *d);
                        if v.is_finite() && v > 0.0 {
                            advs.push(v);
                        }
                    }
                }
            }
            advs.sort_by(f64::total_cmp);
            if advs.is_empty() {
                (f64::NAN, f64::NAN)
            } else {
                let med = advs[advs.len() / 2];
                let n_periods = side_series[0].members.len().max(1) as f64;
                let n_hold = side_series[0]
                    .members
                    .iter()
                    .map(|(_, m)| m.len())
                    .sum::<usize>() as f64
                    / n_periods;
                let pos = a.capital / n_hold.max(1.0);
                (med, if med > 0.0 { pos / med } else { f64::NAN })
            }
        };
        let ret_top5pct_share = {
            let mut v: Vec<f64> = pick(&top_all)
                .into_iter()
                .filter(|x| x.is_finite())
                .collect();
            let total: f64 = v.iter().sum();
            if v.is_empty() || total <= 0.0 {
                f64::NAN
            } else {
                v.sort_by(|x, y| y.partial_cmp(x).unwrap_or(std::cmp::Ordering::Equal));
                let k = (((v.len() as f64) * 0.05).ceil() as usize).max(1);
                v.iter().take(k).sum::<f64>() / total
            }
        };
        // ── §9.3#9（2026-10-10）：**名级贡献归因** —— 每只标的对 top 侧组合收益的贡献 ──
        // 恒等式：期收益 = Σ_i w_i·r_i（Σw=1，与 weighted_return 同口径的有限收益归一）
        // ⇒ 逐期按名累加 w_i·r_i 即得该名贡献；与 `ret_top5pct_share`（期集中度）互补，回答「钱是哪几只赚的」。
        let mut nc_map: std::collections::BTreeMap<usize, (f64, usize)> =
            std::collections::BTreeMap::new();
        for i in &common {
            let d = eval_dates[*i];
            let mem = match side_series[0].members.iter().find(|(dd, _)| *dd == d) {
                Some((_, m)) => m.clone(),
                None => continue,
            };
            if mem.is_empty() {
                continue;
            }
            // F-1：权重与组合收益**同源**（启用保证金量化时走保证金占比，否则走 weight_mode）
            let w = weights_for(true, d, &mem, &mw_top);
            let mut tot = 0.0;
            let mut pairs: Vec<(usize, f64)> = Vec::new();
            for (k, c) in mem.iter().enumerate() {
                let rr = primary_ret.at(*c, d);
                if rr.is_finite() {
                    let ww = w.get(k).copied().unwrap_or(0.0);
                    tot += ww;
                    pairs.push((*c, ww * rr));
                }
            }
            if tot <= 0.0 {
                continue;
            }
            for (c, v) in pairs {
                let e = nc_map.entry(c).or_insert((0.0, 0));
                e.0 += v / tot;
                e.1 += 1;
            }
        }
        let mut name_contrib: Vec<(usize, f64, usize)> =
            nc_map.into_iter().map(|(c, (v, k))| (c, v, k)).collect();
        name_contrib.sort_by(|x, y| y.1.partial_cmp(&x.1).unwrap_or(std::cmp::Ordering::Equal));
        let ret_top5name_share = {
            let total: f64 = name_contrib.iter().map(|(_, v, _)| *v).sum();
            if name_contrib.is_empty() || total <= 0.0 {
                f64::NAN
            } else {
                name_contrib.iter().take(5).map(|(_, v, _)| *v).sum::<f64>() / total
            }
        };
        rows.push(BenchRow {
            id: def.id.clone(),
            per_h,
            category,
            fingerprint: alpha_bench::fingerprint(
                &def.id,
                &def.formula_text,
                alpha_ops::OPSET_VERSION,
            ),
            monotonicity: g.monotonicity,
            spread: g.spread,
            group: g,
            fold_stats,
            side_stats,
            side_series,
            perf: perf_json,
            perf_rows,
            perf_extras,
            cap_adv_median,
            cap_pos_pct_median,
            ret_top5pct_share,
            neut_resid_corr_max,
            crowd_jaccard_mean: f64::NAN,
            name_contrib,
            ret_top5name_share,
            ic_primary: primary_ic,
            t_full,
            ic_count,
            margin_rows,
            margin_top: margin_sides[0].clone(),
        });
    }

    // ── F-7（2026-10-14）：池宽 × 分组数 —— 每组不足 2 名 ⇒ 组合视角不可读（只警告，不改 groups）──
    // 实测（生产模式）：`--groups 5` + 4 只池 ⇒ `hold_n_top=1.00`，`perf_ann_top` 是"排名第一那个合约"
    // 的收益；同一个 `min60` 的 8 只池 top 年化 +9.5%、4 只池 −2.1% ⇒ 单票特质风险 100% 主导。
    let group_power_warn = alpha_bench::group_power(panels.n_codes, a.groups);
    // ── F-1：期货保证金量化的 run 级读数（未启用时 enabled=false 且说明未启用）──
    // `panel_allocation` = **池级**静态读数：把**全部面板代码**一次性过 `margin_quantize`
    // （顺序 = 面板代码序），回答"这个池 + 这个本金，一手一手买得起几个" ——
    // 逐期读数（`margin/<id>.csv`）只覆盖当期入选名单，池级读数才是"池宽 × 保证金"的判据。
    let panel_alloc = if margin_on {
        Some(crate::alpha_portfolio::margin_quantize(
            a.capital,
            margin_budget_eff,
            &code_margin,
            a.margin_max_names,
        ))
    } else {
        None
    };
    let margin_json = if margin_on {
        let alloc = panel_alloc.as_ref().unwrap();
        let side_json = |i: usize| -> Value {
            let st = &margin_run[i];
            json!({
                "n_periods": st.n_periods,
                "mean_affordable": st.mean_affordable(),
                "mean_excluded": st.mean_excluded(),
                "mean_usage": st.mean_usage(),
                "max_usage": st.usage_max,
                "excluded_by_reason": st.reasons.iter()
                    .map(|(k, v)| json!({"reason": k, "n": v})).collect::<Vec<_>>(),
            })
        };
        json!({
            "enabled": true,
            "capital": a.capital,
            "margin_budget": margin_budget_eff,
            "margin_budget_given": a.margin_budget.is_some(),
            "margin_max_names": a.margin_max_names,
            "budget_yuan": a.capital * margin_budget_eff,
            "source": "fut.fut_variety.margin_per_lot（元/手，公司保证金口径）；品种由 symbol 前缀派生",
            "rule": "预算 = capital × margin_budget；**顺序贪心、一位一手、整手向下取整**；\
                     保证金缺失 ⇒ margin_missing 剔除（不静默按 0）；超预算 ⇒ margin_budget 剔除；\
                     超名数上限 ⇒ max_names 剔除。权重 = lots·margin_per_lot / Σ（保证金占比）。\
                     ⚠️ 两侧各自按同一预算量化（top/bottom 视为两个独立组合）",
            "lots_per_name_max": 1,
            "usage_denominator": "capital（本金，不是预算）",
            "specs": panels.codes.iter().zip(code_margin.iter()).map(|(c, m)| {
                let v = crate::alpha_portfolio::variety_of_symbol(c).unwrap_or_default();
                let sp = fut_specs.get(&v);
                json!({
                    "ts_code": c, "variety": v,
                    "margin_per_lot": m,
                    "in_scope": sp.map(|s| s.in_scope).unwrap_or(false),
                    "reject_reason": sp.map(|s| s.reject_reason.clone()).unwrap_or_else(|| "variety_not_found".into()),
                })
            }).collect::<Vec<_>>(),
            "codes_without_margin": margin_missing_codes,
            // 池级静态读数（全面板代码一次量化；与逐期读数互补）
            "panel_allocation": {
                "n_names": code_margin.len(),
                "n_affordable": alloc.n_affordable,
                "margin_used": alloc.margin_used,
                "budget": alloc.budget,
                "usage": alloc.usage,
                "excluded": alloc.excluded.iter().map(|(i, r)| json!({
                    "ts_code": panels.codes[*i], "reason": r,
                    "margin_per_lot": code_margin[*i],
                })).collect::<Vec<_>>(),
            },
            "top": side_json(0),
            "bottom": side_json(1),
        })
    } else {
        json!({
            "enabled": false,
            "reason": if a.panel.source == alpha_panel::DataSource::Fut {
                "未传 --margin-budget/--margin-max-names ⇒ 组合层**未**按期货保证金量化（权重与手数无约束）"
            } else {
                "非期货源（--source != fut）无保证金语义"
            },
            "capital": a.capital,
            "hint": "启用：--source fut --margin-budget 0.9 [--margin-max-names N]",
        })
    };

    // ── 落盘
    let run_id = format!(
        "alpha_bench_{}_{}_{}_{}",
        a.zoo.clone().unwrap_or_else(|| "sel".into()),
        a.panel.start.clone().unwrap_or_else(|| "auto".into()),
        a.panel.end.clone().unwrap_or_else(|| "auto".into()),
        utc_stamp()
    );
    let run_dir = std::path::Path::new(&a.out_dir).join(&run_id);
    // 🔴 2026-10-08 审查 F4：**已存在的 run 目录一律 fail-closed**，不许静默复用/覆盖。
    // 修复前是裸 `create_dir_all` + 各文件 `fs::write`（截断覆盖）⇒ 同秒完成的两个 run
    // 会共用一个目录、产物互相混装（实测 6 并发：磁盘 3 个目录、台账 6 行，一个目录里
    // holdings/ 混了 3 个因子的名单，而 rows.csv 只属最后写入者）。
    // 时间戳已扩到毫秒（见 utc_stamp），故这条守卫正常不会触发；一旦触发说明真撞车。
    if run_dir.exists() {
        return Err(format!(
            "error: run 目录已存在：{}（run_id={run_id}）—— 拒绝覆盖既有产物；\
             换个 --out-dir 或稍后重跑（时间戳已精确到毫秒，撞车说明并发同刻或手工建过）",
            run_dir.display()
        )
        .into());
    }
    std::fs::create_dir_all(&run_dir)?;

    // ── R-13 数据域指纹：把"决定面板内容的一切"规范化为 k=v 串（顺序固定），
    // 否则同一因子换池/换样本会得到相同指纹 ⇒ 报告无法追责"为什么今天复现不出"。
    let domain = {
        let m = &panels.meta;
        let opt_usize = |v: Option<usize>| v.map(|x| x.to_string()).unwrap_or_else(|| "-".into());
        let pool_name = a.panel.pool.clone().unwrap_or_else(|| {
            if a.panel.codes.is_some() {
                "<codes>".to_string()
            } else {
                "<default>".to_string()
            }
        });
        [
            format!("pool={pool_name}"),
            format!(
                "n_manual_codes={}",
                a.panel.codes.as_ref().map(|c| c.len()).unwrap_or(0)
            ),
            format!("universe_mode={:?}", a.panel.universe_mode).to_lowercase(),
            format!(
                "start={}",
                a.panel.start.clone().unwrap_or_else(|| panels
                    .dates
                    .first()
                    .cloned()
                    .unwrap_or_default())
            ),
            format!(
                "end={}",
                a.panel.end.clone().unwrap_or_else(|| panels
                    .dates
                    .last()
                    .cloned()
                    .unwrap_or_default())
            ),
            format!("min_listed_days={}", a.panel.min_listed_days),
            format!("limit_days={}", opt_usize(a.panel.limit_days)),
            format!("limit_codes={}", opt_usize(a.panel.limit_codes)),
            format!("sample_seed={}", a.panel.sample_seed),
            format!("pool_pit={}", m["pool_pit"]),
            format!("panel_days={}", panels.n_dates),
            format!("panel_codes={}", panels.n_codes),
            format!("eval_days={}", m["eval_days"]),
            format!(
                "horizons={}",
                a.horizons
                    .iter()
                    .map(|h| h.to_string())
                    .collect::<Vec<_>>()
                    .join("|")
            ),
            format!("primary_h={}", a.primary),
            format!("min_names={}", a.min_names),
            format!("groups={}", a.groups),
            // P0：`--hold-n` 改变**组合定义**（换手/重合/持仓清单）⇒ 必须进数据域指纹
            format!("hold_n={}", opt_usize(a.hold_n)),
            format!("strict={}", a.strict),
            format!("oos_folds={}", a.oos_folds),
            format!("shuffle_seed={}", a.seed),
        ]
        .join(";")
    };
    let domain_fp = alpha_bench::domain_fingerprint(&domain);

    // ── R-10 多重检验（BH-FDR）：对**本次 run 的全部受检因子**做 FDR 校正。
    // ⚠️ 只报不改分类：分类列仍是"多重检验前"的口径（改分类语义需设计决策），
    //    但 p/q 与拒绝集**机器可读**，读者能自己看到"去掉一次性运气后还剩几个"。
    let (p_vals, q_vals, n_reject_fdr) = if a.strict {
        let p: Vec<f64> = rows
            .iter()
            .map(|r| {
                if r.ic_count >= 2 {
                    alpha_bench::t_two_sided_p(r.t_full, (r.ic_count - 1) as f64)
                } else {
                    f64::NAN
                }
            })
            .collect();
        let (q, n) = alpha_bench::bh_fdr(&p, a.fdr_alpha);
        (p, q, n)
    } else {
        (Vec::new(), Vec::new(), 0usize)
    };

    // ── A6（2026-10-10）：拥挤度 —— 与其他因子的**平均持仓重合度**（top 侧 Jaccard）──
    // 只有 1 个因子时给 NaN（无对手可比，不许给 0 让人误读成「不拥挤」）。
    if rows.len() >= 2 {
        let mut vals: Vec<f64> = Vec::with_capacity(rows.len());
        for i in 0..rows.len() {
            let mut acc: Vec<f64> = Vec::new();
            for j in 0..rows.len() {
                if i == j {
                    continue;
                }
                let (v, n) = alpha_bench::jaccard_mean(
                    &rows[i].side_series[0].members,
                    &rows[j].side_series[0].members,
                );
                if n > 0 && v.is_finite() {
                    acc.push(v);
                }
            }
            vals.push(if acc.is_empty() {
                f64::NAN
            } else {
                acc.iter().sum::<f64>() / acc.len() as f64
            });
        }
        for (i, v) in vals.into_iter().enumerate() {
            rows[i].crowd_jaccard_mean = v;
        }
    }

    let mut rows_csv = String::from(
        "id,category,ic_count,ic_mean,ic_std,ic_positive_ratio,t,ir,spread,monotonicity,\
         groups_used,spread_groups,empty_groups,folds,fold_t_min,fold_t_median,fold_t_max,folds_positive",
    );
    for h in &a.horizons {
        rows_csv.push_str(&format!(",ic_mean_h{h},t_h{h},n_h{h}"));
    }
    // ⚠️ 列序必须与下面的行写入**逐列一致**：
    // id..folds → 各期限 → 换手/重合(6) → 绩效(10) → p/q/reject(3) → 指纹(3) → **追加块**
    rows_csv.push_str(
        ",turnover_ann_top,overlap_top,hold_n_top,\
                       turnover_ann_bottom,overlap_bottom,hold_n_bottom,\
                       bench_code,bench_ann,perf_ann_top,perf_sharpe_top,perf_mdd_top,excess_ann_top,\
                       perf_ann_bottom,perf_sharpe_bottom,excess_ann_bottom,perf_n_nonoverlap,\
                       tail_cut,cost_bps,weight_mode,perf_total_net_top,perf_ann_net_top,\
                       perf_sharpe_net_top,perf_mdd_net_top,perf_ann_net_bottom,perf_sharpe_net_bottom,\
                       cap_adv_median,cap_pos_pct_median,ret_top5pct_share,neut_resid_corr_max,\
                       crowd_jaccard_mean,ret_top5name_share,\
                       p_value,q_bh,reject_bh,domain_fingerprint,run_fingerprint,fingerprint",
    );
    // ── 追加块（2026-10-14）：**只增不改** —— 既有列的名字与位置一个不动，
    // 新列一律追加在行尾（`cost_bps=0` 时新列不会改变任何既有列的数值，逐位可验）。
    // F-2 多空合成：ls_*（gross，复用 perf_from_returns）+ ls_*_net（两腿各自扣成本后的**收益差**统计口径）。
    rows_csv.push_str(
        ",ls_total,ls_ann,ls_vol,ls_sharpe,ls_mdd,ls_n_periods,\
         ls_total_net,ls_ann_net,ls_sharpe_net,ls_mdd_net,\
         margin_affordable_mean,margin_excluded_mean,margin_usage_mean,margin_usage_max\n",
    );
    for (ri, r) in rows.iter().enumerate() {
        let s = r
            .per_h
            .iter()
            .find(|(h, _)| *h == a.primary)
            .map(|(_, s)| s.clone())
            .unwrap_or_default();
        rows_csv.push_str(&format!(
            "{},{},{},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6}",
            r.id,
            r.category,
            s.n,
            s.ic_mean,
            s.ic_std,
            s.ic_positive_ratio,
            s.t,
            s.ir,
            r.spread,
            r.monotonicity
        ));
        // R-09：空组与"极差实际用的组"必须落盘 —— 退化截面下 spread=NaN 才不会看起来像"中性"
        let sg = match r.group.spread_groups {
            Some((lo, hi)) => format!("{lo}-{hi}"),
            None => "-".to_string(),
        };
        let eg = if r.group.empty_groups.is_empty() {
            "-".to_string()
        } else {
            r.group
                .empty_groups
                .iter()
                .map(|g| g.to_string())
                .collect::<Vec<_>>()
                .join("|")
        };
        rows_csv.push_str(&format!(",{},{},{}", r.group.n_groups_used, sg, eg));
        // R-11：多折 OOS 的逐折摘要（K=1 时留空）
        if r.fold_stats.is_empty() {
            // ⚠️ 5 列空值 = **5 个逗号**（少一个就整行左移 —— 实测踩过）
            rows_csv.push_str(",,,,,");
        } else {
            let mut ts: Vec<f64> = r.fold_stats.iter().map(|f| f.test_t).collect();
            ts.sort_by(f64::total_cmp);
            let med = if ts.len() % 2 == 1 {
                ts[ts.len() / 2]
            } else {
                (ts[ts.len() / 2 - 1] + ts[ts.len() / 2]) / 2.0
            };
            let pos = ts.iter().filter(|t| **t > 0.0).count();
            rows_csv.push_str(&format!(
                ",{},{:.4},{:.4},{:.4},{}",
                ts.len(),
                ts.first().copied().unwrap_or(f64::NAN),
                med,
                ts.last().copied().unwrap_or(f64::NAN),
                pos
            ));
        }
        for h in &a.horizons {
            let st = r
                .per_h
                .iter()
                .find(|(x, _)| x == h)
                .map(|(_, s)| s.clone())
                .unwrap_or_default();
            rows_csv.push_str(&format!(",{:.6},{:.6},{}", st.ic_mean, st.t, st.n));
        }
        // P0：换手率 / 重合度 / 持仓数（top 侧与 bottom 侧各一组）
        for side in ["top", "bottom"] {
            let st = r
                .side_stats
                .iter()
                .find(|v| v["side"].as_str() == Some(side))
                .cloned()
                .unwrap_or_else(|| json!({}));
            let f = |k: &str| st[k].as_f64().unwrap_or(f64::NAN);
            rows_csv.push_str(&format!(
                ",{:.4},{:.4},{:.2}",
                f("turnover_ann"),
                f("overlap_mean"),
                f("hold_n_mean")
            ));
        }
        // P0-2：绩效（非重叠口径；基准与超额）
        {
            let pf = &r.perf;
            let g = |path: &[&str]| -> f64 {
                let mut v = pf;
                for p in path {
                    v = &v[*p];
                }
                v.as_f64().unwrap_or(f64::NAN)
            };
            rows_csv.push_str(&format!(
                ",{},{:.6},{:.6},{:.4},{:.4},{:.6},{:.6},{:.4},{:.6},{},{:.4},{},{},{:.6},{:.6},{:.4},{:.4},{:.6},{:.4},{:.2},{:.6},{:.4},{:.2e},{:.4},{:.4}",
                a.benchmark,
                g(&["benchmark", "ann"]),
                g(&["top", "ann"]),
                g(&["top", "sharpe"]),
                g(&["top", "mdd"]),
                g(&["top", "excess_ann_vs_benchmark"]),
                g(&["bottom", "ann"]),
                g(&["bottom", "sharpe"]),
                g(&["bottom", "excess_ann_vs_benchmark"]),
                g(&["top", "n_nonoverlap"]) as i64,
                a.tail_cut,
                a.cost_bps,
                a.weight_mode.as_str(),
                g(&["top", "total_net"]),
                g(&["top", "ann_net"]),
                g(&["top", "sharpe_net"]),
                g(&["top", "mdd_net"]),
                g(&["bottom", "ann_net"]),
                g(&["bottom", "sharpe_net"]),
                r.cap_adv_median,
                r.cap_pos_pct_median,
                r.ret_top5pct_share,
                r.neut_resid_corr_max,
                r.crowd_jaccard_mean,
                r.ret_top5name_share,
            ));
        }
        // R-10：p 值 / BH 校正后 q / 是否拒绝（α 见 provenance）
        // 🔴 2026-10-14 回归：这一块**恒为 3 个字段**（早前无 p 值时写 2 个逗号 ⇒ 整行左移、
        // `domain_fingerprint` 被读成 `reject_bh`、末列 `fingerprint` 整列消失）。
        let pq = p_vals
            .get(ri)
            .filter(|p| !p.is_nan())
            .map(|p| (*p, q_vals.get(ri).copied().unwrap_or(f64::NAN)));
        rows_csv.push_str(&alpha_bench::csv_pq_block(pq, a.fdr_alpha));
        // ⚠️ 这一行**不写 `\n`**：换行由追加块的末尾写（追加块是同一逻辑行的一部分）
        rows_csv.push_str(&format!(
            ",{domain_fp},{},",
            alpha_bench::run_fingerprint(&r.fingerprint, &domain_fp),
        ));
        rows_csv.push_str(&r.fingerprint);
        // 追加块（顺序必须与 header 的追加块逐列一致）
        let lsp = &r.perf["long_short"];
        let lf = |k: &str| lsp[k].as_f64().unwrap_or(f64::NAN);
        let ms = &r.margin_top;
        rows_csv.push_str(&format!(
            ",{:.6},{:.6},{:.6},{:.6},{:.6},{},{:.6},{:.6},{:.6},{:.6},{:.4},{:.4},{:.6},{:.6}\n",
            lf("total"),
            lf("ann"),
            lf("vol"),
            lf("sharpe"),
            lf("mdd"),
            lf("n_periods") as i64,
            lf("total_net"),
            lf("ann_net"),
            lf("sharpe_net"),
            lf("mdd_net"),
            ms.mean_affordable(),
            ms.mean_excluded(),
            ms.mean_usage(),
            ms.usage_max,
        ));
    }
    std::fs::write(run_dir.join("rows.csv"), rows_csv)?;
    std::fs::write(
        run_dir.join("panel_meta.json"),
        serde_json::to_string_pretty(&panels.meta)?,
    )?;
    let prov = json!({
        "opset_version": alpha_ops::OPSET_VERSION,
        "data_domain": domain,
        "domain_fingerprint": domain_fp,
        // P0-2：基准与口径必须落盘（否则"超额多少、跟谁比、缺几天"无从复核）
        "benchmark": {
            "code": a.benchmark,
            "source": "idx.idx_day.open（与前瞻期同口径 p[t+1+H]/p[t+1]−1）",
            "missing_days_in_panel": bench_miss,
            "error": bench_err,
            "note": "指数库无中证全指；最宽为 000300.SH/000905.SH。基准是**选择**，不是默认真理",
        },
        "fingerprint_formula": {
            "definition": "sha256(id ‖ 0x1f ‖ formula_text ‖ 0x1f ‖ OPSET_VERSION)",
            "domain": "sha256(data_domain)",
            "run": "sha256(definition ‖ 0x1f ‖ domain)"
        },
        "filters": {"zoo": a.zoo, "alphas": a.alphas},
        // F-4（2026-10-14）：`--theme` 也进了 bench/compare；口径与命中/入选计数一并落盘，报告可复核
        "filters_ext": {
            "themes": a.themes,
            "merge_semantics": "theme ∪ alphas（并集）；--zoo 是硬范围（取交）",
            "n_selected": sel.len(),
            "n_theme_hits": theme_hits.len(),
            "theme_family_histogram": theme_family_hist
                .iter().map(|(k, n)| json!({"family": k, "n": n})).collect::<Vec<_>>(),
            "family_note": "family = **构造族**（因子怎么造的，由 id 前缀 + formula_text 派生）；\
                            不是有效性方向 —— IC 正负由数据决定（实测 adata_etf_mom60 的 IC 为 −0.10）",
        },
        // F-7（2026-10-14）：池宽 × 分组数的统计功效警告（`null` = 未触发）
        "group_power_warning": match group_power_warn {
            Some(gp) => json!({
                "n_names": gp.n_names, "groups": gp.groups, "per_group": gp.per_group,
                "message": "每组不足 2 名 ⇒ 多数组恒 1 只：perf_ann_top/bottom ≈ 单标的收益，组合视角不可读；\
                            本工具**不自动改 --groups**（那会悄悄改用户口径）",
            }),
            None => Value::Null,
        },
        // F-1（2026-10-14）：期货保证金量化读数（未启用时 enabled=false）
        "futures_margin": margin_json,
        "horizons": a.horizons, "primary_horizon": a.primary,
        "groups": a.groups, "min_names": a.min_names, "strict": a.strict,
        "oos_split": a.oos_split, "oos_split_index": split_idx,
        "oos_folds": a.oos_folds,
        "oos_folds_note": if a.oos_folds > 1 {
            "按时间等分 K 折 + 扩张训练窗；分类用折中位数，任一折 ≤ -thr 即判 reversed_strict"
        } else {
            "单次切分（70/30 或 --oos-split）"
        },
        "random_seeds": a.random_seeds, "base_seed": a.seed,
        "strict_t": a.strict_t, "strict_t_effective": eff_strict_t,
        "min_ic_count": a.min_ic_count,
        "fingerprint": "sha256(id ‖ 0x1f ‖ formula_text ‖ 0x1f ‖ OPSET_VERSION)",
        "multiple_testing": if a.strict {
            json!({
                "applied": true,
                "method": "Benjamini-Hochberg FDR",
                "alpha": a.fdr_alpha,
                "n_trials": rows.len(),
                "n_rejected": n_reject_fdr,
                "categories_pre_fdr": true,
                "note": "分类列是多重检验之前的口径；p/q 与拒绝集仅作报告（改分类语义需设计决策）。deflated Sharpe 未做"
            })
        } else {
            json!({"applied": false, "reason": "非 --strict 模式没有配对 t，无法算 p 值"})
        },
        "n_trials": rows.len(),
    });
    std::fs::write(
        run_dir.join("_provenance.json"),
        serde_json::to_string_pretty(&prov)?,
    )?;

    let mut ranked: Vec<&BenchRow> = rows.iter().collect();
    ranked.sort_by(|x, y| {
        sort_key(y, &a.sort, a.primary)
            .partial_cmp(&sort_key(x, &a.sort, a.primary))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    if a.top > 0 {
        let ic_dir = run_dir.join("ic_series");
        let ge_dir = run_dir.join("group_equity");
        std::fs::create_dir_all(&ic_dir)?;
        std::fs::create_dir_all(&ge_dir)?;
        for r in ranked.iter().take(a.top) {
            let mut s = String::from("date,ic\n");
            for (d, v) in &r.ic_primary {
                s.push_str(&format!("{},{:.10}\n", panels.dates[*d], v));
            }
            std::fs::write(ic_dir.join(format!("{}.csv", r.id)), s)?;
            // 分层净值：**逐日 × 逐组**宽表（旧实现把"每组期末净值"当"逐日净值"写，
            // 行数=日期数、值只有 groups 个 ⇒ 产物是错的：只有前 G 行有值、其余 NaN）
            let mut s = String::from("date");
            for g in 0..a.groups {
                s.push_str(&format!(",nav_q{g}"));
            }
            s.push('\n');
            for (d, navs) in &r.group.nav_by_date {
                s.push_str(&panels.dates[*d]);
                for v in navs {
                    s.push_str(&format!(",{v:.10}"));
                }
                s.push('\n');
            }
            std::fs::write(ge_dir.join(format!("{}.csv", r.id)), s)?;
            // P0：入选名单落盘（`holdings/<id>.csv`）—— 换手/重合度与"照单执行"的唯一真相源。
            // 长表：`date,side,group,rank,ts_code`（rank 从 1 开始，1 = 最极端）。
            {
                let ho_dir = run_dir.join("holdings");
                std::fs::create_dir_all(&ho_dir)?;
                let mut s = String::from("date,side,group,rank,ts_code\n");
                for sp in &r.side_series {
                    for (d, mem) in &sp.members {
                        let n = mem.len();
                        // 先算 rank 再按 rank 升序写出：**rank=1（最极端）在每组每日最前面**，
                        // 人读/`picks` 都按这个顺序 "照单执行"
                        let mut rows_side: Vec<(usize, &usize)> = mem
                            .iter()
                            .enumerate()
                            .map(|(k, c)| {
                                let rank = if sp.side == "top" { n - k } else { k + 1 };
                                (rank, c)
                            })
                            .collect();
                        rows_side.sort_by_key(|(rank, _)| *rank);
                        for (rank, c) in rows_side {
                            s.push_str(&format!(
                                "{},{},{},{},{}\n",
                                panels.dates[*d], sp.side, sp.group, rank, panels.codes[*c]
                            ));
                        }
                    }
                }
                std::fs::write(ho_dir.join(format!("{}.csv", r.id)), s)?;
            }
            // §9.3#9：名级贡献归因落盘（`attrib/<id>.csv`）—— 回答「钱是哪几只赚的」
            {
                let at_dir = run_dir.join("attrib");
                std::fs::create_dir_all(&at_dir)?;
                let total: f64 = r.name_contrib.iter().map(|(_, v, _)| *v).sum();
                let mut s = String::from("ts_code,periods,contrib,share\n");
                for (c, v, k) in &r.name_contrib {
                    let share = if total.abs() > 0.0 {
                        v / total
                    } else {
                        f64::NAN
                    };
                    s.push_str(&format!(
                        "{},{},{:.6},{:.6}\n",
                        panels.codes[*c], k, v, share
                    ));
                }
                std::fs::write(at_dir.join(format!("{}.csv", r.id)), s)?;
            }
            // P0-2：逐期净证明细（**净值只在非重叠期复利**，与年化/夏普口径一致；
            // 重叠行仍输出当期收益与"到目前为止的非重叠净值"，便于对账）
            // F-2（2026-10-14）：追加 `ls_ret / ls_nav / top_nav_net / bottom_nav_net / ls_nav_net`
            // —— 既有 8 列的名字、位置、数值一律不动（纯追加）。
            {
                let pf_dir = run_dir.join("perf");
                std::fs::create_dir_all(&pf_dir)?;
                let mut s = String::from(
                    "date,is_nonoverlap,top_ret,bottom_ret,bench_ret,top_nav,bottom_nav,bench_nav,\
                     ls_ret,ls_nav,top_nav_net,bottom_nav_net,ls_nav_net\n",
                );
                let (mut nt, mut nb, mut nm) = (1.0f64, 1.0f64, 1.0f64);
                for (i, (d, is_nl, t, b, bm)) in r.perf_rows.iter().enumerate() {
                    if *is_nl {
                        if !t.is_nan() {
                            nt *= 1.0 + t;
                        }
                        if !b.is_nan() {
                            nb *= 1.0 + b;
                        }
                        if !bm.is_nan() {
                            nm *= 1.0 + bm;
                        }
                    }
                    let (ls_ret, ls_nav, ntn, nbn) = r.perf_extras.get(i).copied().unwrap_or((
                        f64::NAN,
                        f64::NAN,
                        f64::NAN,
                        f64::NAN,
                    ));
                    s.push_str(&format!(
                        "{},{},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6}\n",
                        panels.dates[*d],
                        i32::from(*is_nl),
                        t,
                        b,
                        bm,
                        nt,
                        nb,
                        nm,
                        ls_ret,
                        ls_nav,
                        ntn,
                        nbn,
                        ntn - nbn
                    ));
                }
                std::fs::write(pf_dir.join(format!("{}.csv", r.id)), s)?;
            }
            // F-1（2026-10-14）：保证金可行性逐期明细（**只在启用保证金量化时**产出）
            if !r.margin_rows.is_empty() {
                let mg_dir = run_dir.join("margin");
                std::fs::create_dir_all(&mg_dir)?;
                let mut s = String::from(
                    "date,side,n_in,n_affordable,n_excluded,margin_used,usage,reasons\n",
                );
                for m in &r.margin_rows {
                    s.push_str(&format!(
                        "{},{},{},{},{},{:.2},{:.6},{}\n",
                        panels.dates[m.date],
                        m.side,
                        m.n_in,
                        m.n_affordable,
                        m.n_excluded,
                        m.margin_used,
                        m.usage,
                        m.reasons
                    ));
                }
                std::fs::write(mg_dir.join(format!("{}.csv", r.id)), s)?;
            }
            // 多折 OOS 逐折明细（K>1 才有）：折号 / 测试天数 / 测试 t / 训练 t
            if !r.fold_stats.is_empty() {
                let fo_dir = run_dir.join("folds");
                std::fs::create_dir_all(&fo_dir)?;
                let mut s = String::from("fold,test_days,test_t,train_t\n");
                for (i, fs) in r.fold_stats.iter().enumerate() {
                    s.push_str(&format!(
                        "{},{},{:.6},{:.6}\n",
                        i + 1,
                        fs.n_test,
                        fs.test_t,
                        fs.train_t
                    ));
                }
                std::fs::write(fo_dir.join(format!("{}.csv", r.id)), s)?;
            }
        }
    }

    let mut md = String::new();
    md.push_str(&format!("# 因子 bench 报告 {run_id}\n\n"));
    // ── F-7（2026-10-14）：**报告顶部**的池宽警告（每组不足 2 名 ⇒ 组合视角不可读）──
    if let Some(gp) = group_power_warn {
        md.push_str(&format!(
            "> 🔴 **池宽警告（F-7）：组合视角不可读** —— 面板 **{} 只** ÷ `--groups {}` = 每组 **{:.2} 名**（< 2）。\n\
             > 分位数分桶后**大多数组恒 1 只**：`perf_ann_top` / `perf_ann_bottom` ≈ **排名第一那个标的**的收益，\n\
             > 单标的特质风险主导（同一个因子在 8 只池与 4 只池上的 top 年化可以符号相反）。\n\
             > 本工具**不自动改 `--groups`**（那会悄悄改用户口径）：要组合视角，请**放宽池**或显式降 `--groups`。\n\
             > 结构化字段见 `bench.json` 的 `group_power_warning`。\n\n",
            gp.n_names, gp.groups, gp.per_group
        ));
    }
    md.push_str(&format!(
        "- 面板：{} 只 × {} 日（{} ~ {}）｜池 `{}`（pit={}，水位 {}）｜universe={}\n",
        panels.n_codes,
        panels.n_dates,
        panels.dates.first().cloned().unwrap_or_default(),
        panels.dates.last().cloned().unwrap_or_default(),
        panels.meta["pool"].as_str().unwrap_or("?"),
        panels.meta["pool_pit"],
        panels.meta["pool_watermark"].as_str().unwrap_or("?"),
        panels.meta["universe_mode"].as_str().unwrap_or("?"),
    ));
    md.push_str(&format!(
        "- 评估：{} 个因子｜主期限 H={}｜同报 {:?}｜分组 {}｜min-names {}｜严格门 {}｜随机对照 {} seeds（seed={}）\n",
        rows.len(),
        a.primary,
        a.horizons,
        a.groups,
        a.min_names,
        if a.strict {
            format!("开（阈值 {}）", eff_strict_t)
        } else {
            "关".into()
        },
        a.random_seeds,
        a.seed
    ));
    md.push_str(&format!(
        "- 指纹：`sha256(id ‖ 0x1f ‖ formula_text ‖ 0x1f ‖ OPSET_VERSION)`，OPSET={}\n",
        alpha_ops::OPSET_VERSION
    ));
    // ── F-5（2026-10-14）：`unavailable`（算不出值）与 `dead`（算了但无效）**分列计数** ──
    {
        let n_unavail = rows.iter().filter(|r| r.category == "unavailable").count();
        let n_dead = rows.iter().filter(|r| r.category == "dead").count();
        let unavail_ids: Vec<&str> = rows
            .iter()
            .filter(|r| r.category == "unavailable")
            .map(|r| r.id.as_str())
            .take(6)
            .collect();
        if n_unavail > 0 {
            md.push_str(&format!(
                "- 🔴 **`unavailable`（F-5）：{} 个因子算不出值**（`ic_count == 0`）—— 与 `dead`（{} 个，算了但无效）\
                 **分开计数**。`unavailable` 是**数据/依赖问题**（缺列、整列 NULL、装配空），不是『因子无效』；\
                 旧口径把两者合并 ⇒ 无效数虚增 {} 个（+{:.0}%）。\
                 样例：{}。排查看 `alpha compute --alpha ID` 的 long 输出是否全 NaN。\n",
                n_unavail,
                n_dead,
                n_unavail,
                if n_dead > 0 {
                    100.0 * n_unavail as f64 / n_dead as f64
                } else {
                    f64::INFINITY
                },
                unavail_ids.join(", ")
            ));
        }
        md.push_str(&format!(
            "- 分类计数：{}（`unavailable` = 算不出值 / `dead` = 算了但无效 / 宽松门口径）\n",
            hist_text(
                &rows
                    .iter()
                    .fold(BTreeMap::<String, usize>::new(), |mut m, r| {
                        *m.entry(r.category.clone()).or_insert(0) += 1;
                        m
                    })
                    .into_iter()
                    .collect::<Vec<_>>()
            )
        ));
    }
    // ── F-4（2026-10-14）：用了 `--theme` ⇒ 回显命中数与 **family 分布**（"theme 与 family 不一致"当场可见）──
    if !a.themes.is_empty() {
        md.push_str(&format!(
            "- **主题筛选（F-4）**：`--theme {}` 命中 **{}** 条；与 `--alphas` **并集**后实际入选 **{}** 条\
             （`--zoo` 为硬范围）。\n",
            a.themes.join(","),
            theme_hits.len(),
            sel.len()
        ));
        md.push_str(&format!(
            "- ⚠️ 命中项的**构造族分布**：{}\n  —— `theme`（手写主题标签）与 `family`（构造族）**不一致是常态**：\
             实测 `--theme momentum` 命中 97/240，里面混着 `adata_etf_rev5/rev10`（反转）、\
             `adata_etf_lowvol20`（低波）、`qlib158_min*/rsv*/std*`（反转/波动）。\
             选『动量族』请用 `id`/`family` 判，别只信 `theme`。\n",
            hist_text(&theme_family_hist)
        ));
        md.push_str(&format!(
            "- `family` 是**构造族**（因子怎么造的），**不是有效性方向**：IC 正负由数据决定\
             （实测 `adata_etf_mom60` 构造上是动量、IC 却是 −0.10）。入选项族分布：{}\n",
            hist_text(&family_histogram(
                rows.iter()
                    .filter_map(|r| sel.iter().find(|d| d.id == r.id).copied())
            ))
        ));
    }
    // R-10：多重检验结果（**报不改分类**）；按 id 建索引供报告表逐行取用
    let pq_by_id: std::collections::BTreeMap<&str, (f64, f64)> = rows
        .iter()
        .zip(p_vals.iter().zip(q_vals.iter()))
        .map(|(r, (p, q))| (r.id.as_str(), (*p, *q)))
        .collect();
    if a.strict {
        md.push_str(&format!(
            "- **多重检验（BH-FDR，α={}）**：{} 个受检因子中，校正后仍显著的 **{} 个**（`q ≤ α`）—— \
             分类列是**校正前**口径；这一行回答「去掉一次性运气后还剩几个」，明细见 `rows.csv` 的 `p_value/q_bh/reject_bh`\n",
            a.fdr_alpha,
            rows.len(),
            n_reject_fdr
        ));
    } else {
        md.push_str("- ⚠️ 非 `--strict` 模式：没有配对 t ⇒ **多重检验无法计算**（结论强度更低）\n");
    }
    md.push('\n');
    md.push_str("## 逐因子结果（按 ");
    md.push_str(&a.sort);
    md.push_str(" 降序）\n\n");
    md.push_str("| 因子 | 分类 | IC | t | IR | IC>0 | n | 分层价差 | 单调性 | p | q(BH) |\n|:--|:--|--:|--:|--:|--:|--:|--:|--:|--:|--:|\n");
    for r in ranked.iter() {
        let s = r
            .per_h
            .iter()
            .find(|(h, _)| *h == a.primary)
            .map(|(_, s)| s.clone())
            .unwrap_or_default();
        // 退化截面（空组）下 spread 是 NaN ⇒ 显式写"n/a(非空组仅 k)"，不写成 0.0000
        let spread_txt = if r.spread.is_nan() {
            format!("n/a(非空组仅{})", r.group.n_groups_used)
        } else {
            format!("{:.4}", r.spread)
        };
        let (p_txt, q_txt) = match pq_by_id.get(r.id.as_str()) {
            Some((p, q)) if !p.is_nan() => (format!("{p:.2e}"), format!("{q:.2e}")),
            _ => ("-".to_string(), "-".to_string()),
        };
        md.push_str(&format!(
            "| {} | {} | {:.4} | {:.2} | {:.3} | {:.2} | {} | {} | {:.2} | {} | {} |\n",
            r.id,
            r.category,
            s.ic_mean,
            s.t,
            s.ir,
            s.ic_positive_ratio,
            s.n,
            spread_txt,
            r.monotonicity,
            p_txt,
            q_txt
        ));
    }
    if ranked.iter().any(|r| !r.group.empty_groups.is_empty()) {
        md.push_str(
            "\n> ⚠️ 上表含**空组**因子（`n/a(非空组仅k)`）：并列过多或因子近恒值 ⇒ 分位数分不出 G 组。\n\
             > 本仓约定：极差只用**非空极端组**，非空组 < 2 时判 `NaN`（**不是 0** —— 0 会伪装成中性）。\n\
             > 明细见 `rows.csv` 的 `groups_used / spread_groups / empty_groups` 三列。\n",
        );
    }
    // ── P0-2 组合视角（换手/重合/绩效 + 基准超额）：看板级"能不能交易"的核心读数
    {
        let g = |pv: &Value, path: &[&str]| -> f64 {
            let mut v = pv;
            for p in path {
                v = &v[*p];
            }
            v.as_f64().unwrap_or(f64::NAN)
        };
        md.push_str("\n## 组合视角（P0：换手 / 绩效 / 基准超额）\n\n");
        md.push_str(&format!(
            "基准 = `{}`（`idx.idx_day.open`，与前瞻期同口径；缺 {} 个交易日）。\
             **绩效以非重叠口径为主**（每 H={} 个评估日取一个 ⇒ 近似每 H 日调仓一次）；\
             重叠口径（逐日复利）会把同一段行情重复计入 ⇒ 夏普高估，仅作参考。\n\n",
            a.benchmark, bench_miss, a.primary
        ));
        md.push_str("| 因子 | 侧 | 年化 | 超额年化 | 夏普 | 最大回撤 | 年化换手 | 持仓重合 | 非重叠期数 |\n");
        md.push_str("|:--|:--|--:|--:|--:|--:|--:|--:|--:|\n");
        for r in ranked.iter() {
            let pf = &r.perf;
            for side in ["top", "bottom"] {
                let st = r
                    .side_stats
                    .iter()
                    .find(|v| v["side"].as_str() == Some(side))
                    .cloned()
                    .unwrap_or_else(|| json!({}));
                let fmt = |v: f64| {
                    if v.is_nan() {
                        "n/a".to_string()
                    } else {
                        format!("{:.2}%", v * 100.0)
                    }
                };
                md.push_str(&format!(
                    "| {} | {} | {} | {} | {:.2} | {} | {:.1} | {:.3} | {} |\n",
                    r.id,
                    side,
                    fmt(g(pf, &[side, "ann"])),
                    fmt(g(pf, &[side, "excess_ann_vs_benchmark"])),
                    g(pf, &[side, "sharpe"]),
                    fmt(g(pf, &[side, "mdd"])),
                    st["turnover_ann"].as_f64().unwrap_or(f64::NAN),
                    st["overlap_mean"].as_f64().unwrap_or(f64::NAN),
                    g(pf, &[side, "n_nonoverlap"]) as i64
                ));
            }
        }
        md.push_str(&format!(
            "\n基准自身：年化 {} / 夏普 {:.2} / 最大回撤 {}。\n",
            {
                let v = g(
                    &ranked
                        .first()
                        .map(|r| r.perf.clone())
                        .unwrap_or_else(|| json!({})),
                    &["benchmark", "ann"],
                );
                if v.is_nan() {
                    "n/a".to_string()
                } else {
                    format!("{:.2}%", v * 100.0)
                }
            },
            ranked
                .first()
                .map(|r| g(&r.perf, &["benchmark", "sharpe"]))
                .unwrap_or(f64::NAN),
            {
                let v = ranked
                    .first()
                    .map(|r| g(&r.perf, &["benchmark", "mdd"]))
                    .unwrap_or(f64::NAN);
                if v.is_nan() {
                    "n/a".to_string()
                } else {
                    format!("{:.2}%", v * 100.0)
                }
            }
        ));
        md.push_str(
            "\n> ⚠️ **交易成本未建模**（见下方未建模清单）：年化换手几十倍时，成本会吃掉大部分价差。\n\
             > ⚠️ 超额 = 组合年化 − 基准年化（同一非重叠日期网格、同一 H 期），**不是**信息比率/回归 alpha。\n\
             > ⚠️ 指数库没有中证全指：跑 `all_listed` 池时 000300 只是**替代基准**，口径差异会影响超额。\n\
             > ✅ **本表三列同源**（2026-10-08 审查 F1/F2 修）：年化/夏普/回撤、年化换手、持仓重合\n\
             > 全部取自**实际持仓名单**（`--hold-n` 之后）且落在**同一批非重叠调仓期**上；\n\
             > 整组（未截断）口径的对照数值见下方「整组对照」行，两者不再混在同一列里。\n",
        );
        // 整组对照（仅在同一行存在时打印；`--hold-n` 缺省时两者相等，不必重复）
        let mut wg_line = String::new();
        if let Some(r0) = ranked.first() {
            for side in ["top", "bottom"] {
                let a = g(&r0.perf, &[side, "ann"]);
                let w = g(&r0.perf, &[side, "ann_whole_group"]);
                if w.is_nan() || (a - w).abs() < 1e-12 {
                    continue;
                }
                wg_line.push_str(&format!(
                    "- `{}`：整组口径年化 {:.2}% / 夏普 {:.2}（主表为实际持仓 {:.2}% / {:.2}）\n",
                    side,
                    w * 100.0,
                    g(&r0.perf, &[side, "sharpe_whole_group"]),
                    a * 100.0,
                    g(&r0.perf, &[side, "sharpe"]),
                ));
            }
        }
        if !wg_line.is_empty() {
            md.push_str("\n**整组对照**（不参与排序，仅供分辨两个组合口径）：\n");
            md.push_str(&wg_line);
        }
        // ── F-2（2026-10-14）：多空合成（ls）—— 报告里与 top/bottom 并排，口径写清 ──
        md.push_str("\n### 多空合成（F-2：`ls_ret = top_ret − bottom_ret`，同一批非重叠期）\n\n");
        md.push_str(
            "两腿**等名义额**（1 多 1 空）的多空组合期收益 = `ls_ret`；绩效由**与 top 侧同一个** \
             `perf_from_returns` 算出（不另造统计）。⚠️ 与 `rows.csv` 的 `spread`（分层**首末净值之差**，\
             `group_equity` 口径）**不是一回事** —— 后者不可交易。\n\n",
        );
        md.push_str(
            "| 因子 | 年化 | 夏普 | 波动 | 最大回撤 | 累计 | 非重叠期数 | 年化(净) | 夏普(净) |\n",
        );
        md.push_str("|:--|--:|--:|--:|--:|--:|--:|--:|--:|\n");
        for r in ranked.iter() {
            let pf = &r.perf;
            let lsv = &pf["long_short"];
            let f = |k: &str| lsv[k].as_f64().unwrap_or(f64::NAN);
            let pct = |v: f64| {
                if v.is_nan() {
                    "n/a".to_string()
                } else {
                    format!("{:.2}%", v * 100.0)
                }
            };
            md.push_str(&format!(
                "| {} | {} | {:.2} | {} | {} | {} | {} | {} | {:.2} |\n",
                r.id,
                pct(f("ann")),
                f("sharpe"),
                pct(f("vol")),
                pct(f("mdd")),
                pct(f("total")),
                f("n_periods") as i64,
                pct(f("ann_net")),
                f("sharpe_net"),
            ));
        }
        md.push_str(&format!(
            "\n> **成本口径（F-2）**：`cost_bps={}`；净口径 = 两腿**各自**按自身单边换手扣成本后的\
             **收益差**（`rows.csv` 的 `ls_ann_net/ls_sharpe_net/...`）；\
             `perf/<id>.csv` 的 `ls_nav_net` 是**两腿净值之差**（`top_nav_net − bottom_nav_net`，展示口径）\
             —— 两者构造不同（一个复利收益差、一个净值差），别当同一个数用。\n\
             > ⚠️ `ls_nav`/`ls_nav_net` 只在**非重叠期**复利（与 `top_nav` 同规则）；\
             重叠行的 `ls_ret` 仍在，但**不进净值**。\n",
            a.cost_bps
        ));
    }
    // ── F-1（2026-10-14）：期货保证金可行性读数（未启用时明写"未启用"）──
    md.push_str("\n## 期货保证金可行性（F-1）\n\n");
    if margin_on {
        let t = &margin_run[0];
        md.push_str(&format!(
            "- ✅ **组合层已按期货保证金量化**：本金 `--capital {:.0}` 元 × 预算比 \
             `--margin-budget {:.2}`（{}）= **{:.0} 元**预算；口径 = 顺序贪心、**一位一手、整手向下取整**，\
             保证金来源 `fut.fut_variety.margin_per_lot`（元/手）。\n",
            a.capital,
            margin_budget_eff,
            if a.margin_budget.is_some() {
                "显式给出"
            } else {
                "缺省"
            },
            a.capital * margin_budget_eff
        ));
        md.push_str(&format!(
            "- 名数上限：{}｜**每期可负担名数（top 侧均值）{:.2}**｜\
             每期被剔名数（整手/保证金/缺保证金）{:.2}｜\
             **保证金占用率**（分母 = 本金）：均值 **{:.2}%**、最大 **{:.2}%**\n",
            a.margin_max_names
                .map(|n| n.to_string())
                .unwrap_or_else(|| "不限".into()),
            t.mean_affordable(),
            t.mean_excluded(),
            t.mean_usage() * 100.0,
            t.usage_max * 100.0
        ));
        md.push_str(&format!(
            "- 剔除原因计数（top 侧，全期累计）：{}\n",
            t.reasons_text()
        ));
        if !margin_missing_codes.is_empty() {
            md.push_str(&format!(
                "- ⚠️ **拿不到保证金的代码**（按 `margin_missing` 剔除、**不按 0 处理**）：{}\n",
                margin_missing_codes.join(", ")
            ));
        }
        // 池级静态读数：回答"这个池 + 这个本金，一手一手买得起几个"
        if let Some(alloc) = panel_alloc.as_ref() {
            let mut detail: Vec<String> = Vec::new();
            for (i, c) in panels.codes.iter().enumerate() {
                match code_margin[i] {
                    Some(m) if alloc.lots[i] > 0 => detail.push(format!(
                        "{c} 1 手 {m:.0} 元（占权益 {:.1}%）",
                        m / a.capital * 100.0
                    )),
                    Some(m) => detail.push(format!("{c} **剔**（1 手 {m:.0} 元）")),
                    None => detail.push(format!("{c} **剔**（无保证金数据）")),
                }
            }
            md.push_str(&format!(
                "- **池级可建仓读数（全部 {} 个代码一次量化）**：可负担 **{}** 个 → 占用保证金 {:.0} 元 = \
                 **权益的 {:.1}%**（预算 {:.0} 元）｜逐名：{}\n",
                code_margin.len(),
                alloc.n_affordable,
                alloc.margin_used,
                alloc.usage * 100.0,
                alloc.budget,
                detail.join("；")
            ));
            if alloc.excluded.iter().any(|(_, r)| *r == "margin_budget") {
                let n_excluded = alloc
                    .excluded
                    .iter()
                    .filter(|(_, r)| *r == "margin_budget")
                    .count();
                md.push_str(&format!(
                    "- ⚠️ **{n_excluded} 个品种买不起 1 手**（预算 {:.0} 元 < 剩余一手保证金）⇒ 想持满全池，\
                     要么加本金（`--capital`）、要么放宽预算比（`--margin-budget`，代价是抗波动缓冲变薄）、\
                     要么用 `--margin-max-names` 显式限定名数。\n",
                    alloc.budget
                ));
            }
        }
        let out_scope: Vec<String> = panels
            .codes
            .iter()
            .filter_map(|c| {
                let v = crate::alpha_portfolio::variety_of_symbol(c)?;
                fut_specs
                    .get(&v)
                    .filter(|s| !s.in_scope)
                    .map(|s| format!("{}（{}{}）", c, v, s.reject_reason))
            })
            .collect();
        if !out_scope.is_empty() {
            md.push_str(&format!(
                "- ℹ️ 池内**不在「1 万元档」筛选范围**的品种（**只报告不强制剔除** —— 本金放大后它们就该可做）：{}\n",
                out_scope.join(", ")
            ));
        }
        md.push_str(
            "- ⚠️ **两侧各自按同一预算量化**（框架把 top/bottom 当两个独立组合）；本版**每位至多 1 手**\
             （名内加手需要先定义目标权重口径，未做）。逐期明细见 `margin/<id>.csv`。\n",
        );
    } else {
        md.push_str(&format!(
            "- ⚠️ **组合层未启用保证金量化**：{}。\n  {} \n",
            if a.panel.source == alpha_panel::DataSource::Fut {
                "本次 `--source fut` 但没传 `--margin-budget`/`--margin-max-names`"
            } else {
                "非期货源（`--source != fut`），无保证金语义"
            },
            margin_json["hint"].as_str().unwrap_or("")
        ));
    }
    md.push_str("\n## 未建模 / 未做（必须与结论一起读）\n\n");
    for u in alpha_panel::UNMODELED {
        md.push_str(&format!("- {u}\n"));
    }
    md.push_str("- **deflated Sharpe**（López de Prado 口径）—— **BH-FDR 已实现并逐行报告**（见上），deflated 未做；\n  全量 462 批次时应换用更严格的校正并计入「试了多少次」的全历史（含本次未跑的组合）\n");
    md.push_str("- 交易成本与容量\n");
    if !skipped.is_empty() {
        md.push_str("\n## 跳过\n\n");
        for s in &skipped {
            md.push_str(&format!(
                "- {}：{}\n",
                s["id"].as_str().unwrap_or("?"),
                s["reason"].as_str().unwrap_or("?")
            ));
        }
    }
    std::fs::write(run_dir.join("report.md"), md)?;

    let mut by_cat: BTreeMap<String, usize> = BTreeMap::new();
    for r in &rows {
        *by_cat.entry(r.category.clone()).or_insert(0) += 1;
    }
    // F-4：构造族分布 —— 按**入选因子**（`sel`）统计，与 `--theme` 的命中项分布分开看
    let by_family: BTreeMap<String, usize> =
        sel.iter()
            .fold(BTreeMap::new(), |mut m: BTreeMap<String, usize>, d| {
                *m.entry(d.family().to_string()).or_insert(0) += 1;
                m
            });
    let top5: Vec<Value> = ranked
        .iter()
        .take(5)
        .map(|r| {
            let s = r
                .per_h
                .iter()
                .find(|(h, _)| *h == a.primary)
                .map(|(_, s)| s.clone())
                .unwrap_or_default();
            json!({"id": r.id, "category": r.category, "ic_mean": s.ic_mean, "t": s.t, "ir": s.ir, "n": s.n})
        })
        .collect();

    let data = json!({
        "run_id": run_id,
        "out_dir": run_dir.to_string_lossy(),
        "out_root": a.out_dir,
        "panel": panels.meta,
        "horizons": a.horizons,
        "primary_horizon": a.primary,
        "n_tested": rows.len(),
        "n_rows": rows.len(),
        "n_skipped": skipped.len(),
        "domain_fingerprint": domain_fp,
        "by_category": by_cat,
        // F-4（2026-10-14）：入选因子的**构造族**分布（与手写 theme 并存；不是有效性方向）
        "by_family": by_family,
        "themes": a.themes,
        "n_theme_hits": theme_hits.len(),
        "theme_family_histogram": theme_family_hist
            .iter().map(|(k, n)| json!({"family": k, "n": n})).collect::<Vec<_>>(),
        // F-7：`null` = 未触发（池宽足够）；触发时给出 n_names/groups/per_group
        "group_power_warning": match group_power_warn {
            Some(gp) => json!({
                "n_names": gp.n_names, "groups": gp.groups, "per_group": gp.per_group,
                "message": "每组不足 2 名 ⇒ 多数组恒 1 只：perf_ann_top/bottom ≈ 单标的收益，组合视角不可读；\
                            本工具不自动改 --groups（那会悄悄改用户口径）",
            }),
            None => Value::Null,
        },
        // F-1：期货保证金量化读数（`enabled=false` = 组合层未按保证金量化）
        "futures_margin": margin_json,
        "top5": top5,
        "skipped": skipped,
        // ⚠️ 与 `_provenance.json` 必须同源：原先这里硬写 "v1 只报不做"，而 R-10 已实现 BH-FDR
        // ⇒ 同一次 run 的 JSON 与 provenance 说法相反（实测自查发现）。
        "multiple_testing": if a.strict {
            json!({"applied": true, "method": "Benjamini-Hochberg FDR", "alpha": a.fdr_alpha,
                   "n_trials": rows.len(), "n_rejected": n_reject_fdr, "categories_pre_fdr": true})
        } else {
            json!({"applied": false, "reason": "非 --strict 模式没有配对 t，无法算 p 值"})
        },
        "opset_version": alpha_ops::OPSET_VERSION,
        "needed_columns": needed,
        "elapsed_ms": t0.elapsed().as_millis() as i64,
    });
    let human = format!(
        "bench {}｜{} 只 × {} 日｜{} 个因子｜主期限 H={}｜分类 {:?}｜{} ms{}",
        run_id,
        panels.n_codes,
        panels.n_dates,
        rows.len(),
        a.primary,
        by_cat,
        t0.elapsed().as_millis(),
        // F-7 / F-1：控制台也给一眼可见的警告（报告与 json 里有结构化版本）
        {
            let mut extra = String::new();
            if let Some(gp) = group_power_warn {
                extra.push_str(&format!(
                    "\n  ⚠️ 池宽警告：{n} 只 ÷ {g} 组 = 每组 {p:.2} 名（< 2）⇒ 组合视角不可读：\
                     perf_ann_top/bottom ≈ 单标的收益（未自动改 --groups）",
                    n = gp.n_names,
                    g = gp.groups,
                    p = gp.per_group
                ));
            }
            if margin_on {
                extra.push_str(&format!(
                    "\n  期货保证金已量化：本金 {:.0} × 预算 {:.2}｜每期可负担 {:.2} 名｜\
                     保证金占用率均值 {:.2}% / 最大 {:.2}%",
                    a.capital,
                    margin_budget_eff,
                    margin_run[0].mean_affordable(),
                    margin_run[0].mean_usage() * 100.0,
                    margin_run[0].usage_max * 100.0
                ));
            }
            extra
        }
    );
    Ok((
        data,
        human,
        rows,
        panels,
        run_dir.to_string_lossy().to_string(),
    ))
}

/// 排序键取**主期限**那一列的统计量 —— 与报告表里展示的列同一口径。
/// ⚠️ 早前取"各期限最大值"，会出现 compare 的排序键与 report 表里 IR 对不上（同一份产物两个数）。
fn sort_key(r: &BenchRow, sort: &str, primary: usize) -> f64 {
    let s = r
        .per_h
        .iter()
        .find(|(h, _)| *h == primary)
        .map(|(_, s)| s.clone())
        .unwrap_or_default();
    match sort {
        "ic_mean" => s.ic_mean,
        "ic_positive_ratio" => s.ic_positive_ratio,
        "ic_count" => s.n as f64,
        "t" => s.t,
        _ => s.ir,
    }
}

fn cmd_bench(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let as_json = args.iter().any(|a| a == "--json");
    let (data, human, _rows, _panels, _dir) = bench_run(args, None, false)?;
    out(&human);
    let out_dir = data["out_dir"].as_str().unwrap_or("").to_string();
    // R-14：append 一行台账（`_台账.jsonl`）—— run 产物只增不减时，没有清单就无从保留/清理。
    // 台账是**索引**不是真相：`alpha runs list` 以磁盘目录为准，台账缺失不影响列目录。
    if !out_dir.is_empty() {
        let ledger =
            std::path::Path::new(&data["out_root"].as_str().unwrap_or("")).join("_台账.jsonl");
        let rec = json!({
            "run_id": data["run_id"], "created_unix": run_id_unix(data["run_id"].as_str().unwrap_or("")),
            "created_utc": utc_stamp(), "n_factors": data["n_rows"], "n_skipped": data["n_skipped"],
            "domain_fingerprint": data["domain_fingerprint"], "out_dir": out_dir,
        });
        let _ = std::fs::create_dir_all(ledger.parent().unwrap_or(std::path::Path::new(".")));
        // 🔴 2026-10-08 审查 F4：append 前**查重** —— 同 run_id 已有记录时显式告警
        // （修复前静默 append：实测同秒两个 run 在台账里各留一行、目录却只有一个）。
        let rid = data["run_id"].as_str().unwrap_or("");
        if std::fs::read_to_string(&ledger)
            .map(|txt| {
                txt.contains(&format!("\"run_id\":\"{rid}\""))
                    || txt.contains(&format!("\"run_id\": \"{rid}\""))
            })
            .unwrap_or(false)
        {
            eprintln!(
                "WARN: 台账里已存在 run_id={rid} 的记录 —— 本次仍追加，但请核查是否撞车（磁盘与台账可能不一致）"
            );
        }
        if let Ok(mut f) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&ledger)
        {
            use std::io::Write;
            let _ = writeln!(f, "{}", rec);
        }
    }
    out(&format!(
        "产物：{out_dir}（report.md / bench.json / rows.csv / panel_meta.json / _provenance.json / ic_series/ / group_equity/ / holdings/ / perf/{}）",
        if _rows.iter().any(|r| !r.margin_rows.is_empty()) {
            " / margin/"
        } else {
            ""
        }
    ));
    std::fs::write(
        std::path::Path::new(&out_dir).join("bench.json"),
        serde_json::to_string_pretty(&data)?,
    )?;
    if as_json {
        println!("{}", emit::ok("alpha bench", &data));
    }
    Ok(())
}

fn cmd_compare(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let as_json = args.iter().any(|a| a == "--json");
    let (mut a, ids) = parse_bench_args(args, "compare")?;
    // F-4（2026-10-14）：`--theme` 也能凑够因子集 ⇒ 它必须在"够不够 2 个"的判据里（否则给了 --theme 仍被拒）
    if ids.is_empty()
        && a.alphas.as_ref().map(|v| v.len() < 2).unwrap_or(true)
        && a.zoo.is_none()
        && a.themes.is_empty()
    {
        return Err(
            "bad_args: alpha compare 需要至少 2 个 alpha_id（或 --zoo/--alphas/--theme）".into(),
        );
    }
    if !ids.is_empty() {
        a.alphas = Some(ids.clone());
    }
    let (data, _human, rows, _panels, dir) = bench_run(args, a.alphas.clone(), true)?;
    let mut ranked: Vec<&BenchRow> = rows.iter().collect();
    ranked.sort_by(|x, y| {
        sort_key(y, &a.sort, a.primary)
            .partial_cmp(&sort_key(x, &a.sort, a.primary))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    let best = ranked
        .first()
        .map(|r| sort_key(r, &a.sort, a.primary))
        .unwrap_or(f64::NAN);
    let mut table = String::from("id,category,key,delta_vs_best\n");
    for r in &ranked {
        table.push_str(&format!(
            "{},{},{:.6},{:.6}\n",
            r.id,
            r.category,
            sort_key(r, &a.sort, a.primary),
            sort_key(r, &a.sort, a.primary) - best
        ));
    }
    let path = std::path::Path::new(&dir).join("compare.csv");
    std::fs::write(&path, table)?;
    out(&format!(
        "compare（sort={}，口径=主期限 H={}）→ {}",
        a.sort,
        a.primary,
        path.display()
    ));
    out(&format!(
        "{} {} {} {}",
        pad("ID", 24),
        pad("分类", 18),
        pad("排序键", 12),
        "vs 最优"
    ));
    for r in &ranked {
        out(&format!(
            "{} {} {} {:.2}",
            pad(&r.id, 24),
            pad(&r.category, 18),
            pad(&format!("{:.6}", sort_key(r, &a.sort, a.primary)), 12),
            sort_key(r, &a.sort, a.primary) - best
        ));
    }
    if as_json {
        let ranking: Vec<Value> = ranked
            .iter()
            .map(|r| {
                json!({"id": r.id, "category": r.category,
                       "key": sort_key(r, &a.sort, a.primary), "delta_vs_best": sort_key(r, &a.sort, a.primary) - best})
            })
            .collect();
        let d = json!({
            "sort": a.sort, "sort_scope": format!("primary_horizon={}", a.primary),
            "winner": ranked.first().map(|r| r.id.clone()),
            "ranking": ranking, "n_compared": ranked.len(),
            "out_dir": data["out_dir"], "panel": data["panel"],
        });
        println!("{}", emit::ok("alpha compare", &d));
    }
    Ok(())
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

// ════════════════════════════════════════════════════════════════ R-14：run 台账与保留

/// civil date → 距 1970-01-01 的天数（Howard Hinnant 算法；避开 chrono 依赖）。
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = if m > 2 { m - 3 } else { m + 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

/// 从 run_id 尾部的 `YYYYMMDDTHHMMSS[mmm]Z` 解析 unix 秒（失败 ⇒ 0，排序视为最旧）。
///
/// 2026-10-08 审查 F4：时间戳由秒级扩到**毫秒**（`...THHMMSSmmmZ`，19 字符）——
/// 修复前秒级粒度 + run_id 不含因子选择 ⇒ 同秒完成的两个 run 共用一个目录、
/// 产物静默混装（实测 6 并发 ⇒ 磁盘只有 3 个目录而台账 6 行）。两种长度都要认（旧 run 仍在盘上）。
fn run_id_unix(run_id: &str) -> i64 {
    let tail = run_id.rsplit('_').next().unwrap_or("");
    if !tail.ends_with('Z') || (tail.len() != 16 && tail.len() != 19) {
        return 0;
    }
    let num = |a: usize, b: usize| tail[a..b].parse::<i64>().ok();
    match (
        num(0, 4),
        num(4, 6),
        num(6, 8),
        num(9, 11),
        num(11, 13),
        num(13, 15),
    ) {
        (Some(y), Some(m), Some(d), Some(hh), Some(mm), Some(ss)) => {
            days_from_civil(y, m, d) * 86400 + hh * 3600 + mm * 60 + ss
        }
        _ => 0,
    }
}

/// 收集 run 目录（**递归**，深度 ≤4）→ `(相对路径, created_unix, 字节, 所在目录相对路径)`。
///
/// 🔴 2026-10-08 审查 B5C-1：修复前只扫 `dir` 的**直接子项**，于是
/// `因子对拍.py` 落在 `报告/因子/_对拍/bench/<mode>/` 的那 29 个 run（含 70.9 MB，其中
/// `panel_rust.csv` 单文件 42.3 MB）**恒不可见** —— `runs list` 报「5 个」而实际 34 个，
/// 清理安全阀在最主要的 run 支线上失效，`picks` 默认也找不到名单（rc=3）。
fn collect_runs(dir: &std::path::Path) -> Vec<(String, i64, u64, String)> {
    let mut out = Vec::new();
    collect_runs_at(dir, std::path::Path::new(""), 0, &mut out);
    out.sort_by(|a, b| a.1.cmp(&b.1).then_with(|| a.0.cmp(&b.0)));
    out
}

fn collect_runs_at(
    base: &std::path::Path,
    rel: &std::path::Path,
    depth: usize,
    out: &mut Vec<(String, i64, u64, String)>,
) {
    if depth > 4 {
        return;
    }
    let Ok(rd) = std::fs::read_dir(base) else {
        return;
    };
    let norm = |p: &std::path::Path| p.to_string_lossy().replace('\\', "/");
    for e in rd.flatten() {
        let p = e.path();
        if !p.is_dir() {
            continue;
        }
        let name = e.file_name().to_string_lossy().to_string();
        let child = rel.join(&name);
        if name.starts_with("alpha_bench_") {
            let nbytes = walk_size(&p);
            out.push((norm(&child), run_id_unix(&name), nbytes, norm(rel)));
        } else {
            collect_runs_at(&p, &child, depth + 1, out);
        }
    }
}

fn walk_size(p: &std::path::Path) -> u64 {
    let mut total = 0u64;
    if let Ok(rd) = std::fs::read_dir(p) {
        for e in rd.flatten() {
            if let Ok(md) = e.metadata() {
                if md.is_dir() {
                    total += walk_size(&e.path());
                } else {
                    total += md.len();
                }
            }
        }
    }
    total
}

/// `alpha runs list|prune`（R-14）：run 产物**只增不减**且没有清单 ⇒ 磁盘与复现都失控。
fn cmd_runs(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let sub = args.first().map(|s| s.as_str()).unwrap_or("list");
    let mut dir = String::from("E:/A-data/报告/因子");
    let mut json_out = false;
    let mut keep: usize = 0;
    let mut yes = false;
    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--dir" => {
                dir = take_val(args, i + 1, "--dir")?;
                i += 2;
            }
            "--json" => {
                json_out = true;
                i += 1;
            }
            "--keep" => {
                keep = take_val(args, i + 1, "--keep")?
                    .parse()
                    .map_err(|_| "bad_args: --keep 非法".to_string())?;
                i += 2;
            }
            "--yes" => {
                yes = true;
                i += 1;
            }
            other => return Err(format!("bad_args: runs 未知参数 '{other}'").into()),
        }
    }
    let root = std::path::PathBuf::from(&dir);
    let runs = collect_runs(&root);
    // 台账是**索引**：把 `_台账.jsonl` 的 n_factors / domain_fingerprint 合进 list。
    //（"只写不读"的台账等于没写 —— 那本身就是新的工程债。）
    // 🔴 2026-10-08 B5C-1：台账**就近找** —— 递归收集后 run 可能分布在
    // `<root>/_对拍/bench/<mode>/` 下，各支线有各自的 `_台账.jsonl`（修复前只读根目录那一个）。
    let mut ledger: std::collections::HashMap<String, Value> = std::collections::HashMap::new();
    let mut ledger_dirs: Vec<String> = vec![String::new()];
    for (_, _, _, parent) in &runs {
        if !ledger_dirs.contains(parent) {
            ledger_dirs.push(parent.clone());
        }
    }
    let mut ledger_files = 0usize;
    for pd in &ledger_dirs {
        let f = root.join(pd).join("_台账.jsonl");
        let Ok(txt) = std::fs::read_to_string(&f) else {
            continue;
        };
        ledger_files += 1;
        for line in txt.lines() {
            let Ok(v) = serde_json::from_str::<Value>(line) else {
                continue; // 坏行跳过：台账是索引，不该因为一行坏了就整个 list 失效
            };
            if let Some(id) = v["run_id"].as_str() {
                ledger.insert(id.to_string(), v);
            }
        }
    }
    // run_id 是**文件名末段**（收进目录后 rel 里带路径）⇒ 台账键按末段匹配
    let leaf = |rel: &str| -> String { rel.rsplit('/').next().unwrap_or(rel).to_string() };
    let lget = |rel: &str, k: &str| -> String {
        match ledger.get(&leaf(rel)).and_then(|v| v.get(k)) {
            Some(Value::Number(n)) => n.to_string(),
            Some(Value::String(s)) => s.clone(),
            _ => "-".to_string(),
        }
    };
    match sub {
        "list" => {
            if json_out {
                let d: Vec<Value> = runs
                    .iter()
                    .map(|(rel, ts, sz, parent)| {
                        json!({"run_id": leaf(rel), "rel_path": rel, "parent": parent,
                               "created_unix": ts, "bytes": sz,
                               "in_ledger": ledger.contains_key(&leaf(rel)),
                               "n_factors": ledger.get(&leaf(rel)).and_then(|v| v.get("n_factors")).cloned(),
                               "domain_fingerprint": ledger.get(&leaf(rel)).and_then(|v| v.get("domain_fingerprint")).cloned()})
                    })
                    .collect();
                // 🔴 2026-10-08 审查 L11-01：`--json` 必须走 **envelope**（CLI 规范 §1），
                // 此前这里是裸 JSON ⇒ 调用方按 schema=1 解析会失败（`ok/command/data` 全缺）。
                // ⚠️ 这一行**必须留在 stdout**（人读视图才去 stderr）。
                println!(
                    "{}",
                    emit::ok(
                        "alpha runs list",
                        &json!({"n": runs.len(), "dir": dir, "ledger_files": ledger_files, "runs": d})
                    )
                );
            } else {
                eprintln!(
                    "因子 bench run 台账（{dir}）：{} 个（其中 {} 个有台账记录；台账文件 {} 份）",
                    runs.len(),
                    runs.iter()
                        .filter(|(rel, _, _, _)| ledger.contains_key(&leaf(rel)))
                        .count(),
                    ledger_files
                );
                eprintln!(
                    "{:<64} {:>18} {:>10} {:>8}",
                    "run（相对 dir）", "created_unix", "MB", "因子数"
                );
                for (rel, ts, sz, _) in runs.iter().rev().take(30) {
                    eprintln!(
                        "{:<64} {:>18} {:>10.2} {:>8}  {}",
                        rel,
                        ts,
                        *sz as f64 / 1e6,
                        lget(rel, "n_factors"),
                        if ledger.contains_key(&leaf(rel)) {
                            ""
                        } else {
                            "（无台账）"
                        }
                    );
                }
                if runs.len() > 30 {
                    eprintln!("…（仅显示最新 30 个）");
                }
                if runs.is_empty() {
                    eprintln!("（无；跑一次 alpha bench 即会产生）");
                }
            }
            Ok(())
        }
        "prune" => {
            if keep == 0 {
                return Err(
                    "bad_args: prune 需要 --keep N（N≥1；--keep 0 显式拒绝，不静默清空）".into(),
                );
            }
            let ts: Vec<i64> = runs.iter().map(|(_, t, _, _)| *t).collect();
            let del = alpha_bench::select_prune(&ts, keep);
            let freed: u64 = del.iter().map(|i| runs[*i].2).sum();
            // 🔴 2026-10-08 审查 L11-01：`prune --json` 此前**被静默吞掉**（旗标解析了却没人用）
            // ⇒ 调用方拿不到机器可读的"删了什么/省了多少"，只能解析人读表。
            if json_out {
                let victims: Vec<Value> = del
                    .iter()
                    .map(|i| {
                        json!({"rel_path": runs[*i].0, "bytes": runs[*i].2,
                               "created_unix": runs[*i].1})
                    })
                    .collect();
                // ⚠️ 先真删再报"已删"（失败即 Err ⇒ 不会出现"报了 ok 其实没删"）
                if yes {
                    for i in &del {
                        let p = root.join(&runs[*i].0);
                        std::fs::remove_dir_all(&p)?;
                    }
                }
                let payload = json!({
                    "keep": keep, "n_runs": runs.len(), "n_deleted": del.len(),
                    "freed_bytes": freed, "executed": yes, "dry_run": !yes,
                    "deleted": victims,
                });
                println!("{}", emit::ok("alpha runs prune", &payload));
                return Ok(());
            }
            eprintln!(
                "保留最新 {keep} 个 ⇒ 待删 {} 个 / {:.2} MB{}",
                del.len(),
                freed as f64 / 1e6,
                if yes {
                    "（执行）"
                } else {
                    "（dry-run，加 --yes 才真删）"
                }
            );
            for i in &del {
                eprintln!("  - {}", runs[*i].0);
            }
            if yes {
                for i in &del {
                    let p = root.join(&runs[*i].0);
                    std::fs::remove_dir_all(&p)?;
                }
                eprintln!("已删除 {} 个 run 目录", del.len());
            }
            Ok(())
        }
        other => Err(format!("bad_args: runs 未知子命令 '{other}'（list|prune）").into()),
    }
}

/// `alpha picks`（P0-3）：读 run 产物的 `holdings/<alpha>.csv`，给**照单执行**的清单与调仓差分。
fn cmd_picks(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut alpha: Option<String> = None;
    let mut run: Option<String> = None;
    let mut side = String::from("top");
    let mut n: usize = 20;
    let mut date: Option<String> = None;
    let mut want_diff = false;
    let mut json_out = false;
    let mut out_dir = String::from("E:/A-data/报告/因子");
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--alpha" => {
                alpha = Some(take_val(args, i + 1, "--alpha")?);
                i += 2;
            }
            "--run" => {
                run = Some(take_val(args, i + 1, "--run")?);
                i += 2;
            }
            "--side" => {
                side = take_val(args, i + 1, "--side")?;
                if side != "top" && side != "bottom" {
                    return Err("bad_args: --side 只能是 top|bottom".into());
                }
                i += 2;
            }
            "--n" => {
                n = take_val(args, i + 1, "--n")?
                    .parse()
                    .map_err(|_| "bad_args: --n 非法".to_string())?;
                i += 2;
            }
            "--date" => {
                date = Some(take_val(args, i + 1, "--date")?);
                i += 2;
            }
            "--diff" => {
                want_diff = true;
                i += 1;
            }
            "--out-dir" => {
                out_dir = take_val(args, i + 1, "--out-dir")?;
                i += 2;
            }
            "--json" => {
                json_out = true;
                i += 1;
            }
            other => return Err(format!("bad_args: picks 未知参数 '{other}'").into()),
        }
    }
    let id = alpha.ok_or("bad_args: picks 需要 --alpha <id>")?;
    // 解析 run 目录：显式 --run 优先；否则取**含该 alpha 名单的最新 run**（不能取到不含名单的旧 run）
    let root = std::path::Path::new(&out_dir);
    let chosen = match run {
        Some(r) => {
            let p = root.join(&r);
            if !p.join("holdings").join(format!("{id}.csv")).exists() {
                return Err(format!(
                    "error: {r} 下没有 holdings/{id}.csv（该 run 未跑这个因子？）"
                )
                .into());
            }
            p
        }
        None => {
            // 🔴 2026-10-08 审查 F3/L8-01：修复前是 `read_dir` + `cands.sort(); cands.pop()`
            // —— 按**目录名字典序**取"最新"，而 run_id 前缀（`sel`/`qlib158`）与 start 字符串
            // 都排在时间戳之前 ⇒ 静默返回另一个窗口的 run（实测先跑 2025-01 再跑 2024-01，
            // picks 返回 **2025-01 的那个**；哪怕同前缀，`2024-01-01` 也 > `2022-01-01`）。
            // 现口径：递归收集 + 按 **run_id 尾部时间戳**（`run_id_unix`）取最新；
            // 时间戳解析不出（旧命名）时退回目录 mtime，再退回名字序（并打印候选数便于核对）。
            let mut cands: Vec<(String, i64, i64)> = collect_runs(root)
                .into_iter()
                .filter(|(rel, _, _, _)| {
                    root.join(rel)
                        .join("holdings")
                        .join(format!("{id}.csv"))
                        .exists()
                })
                .map(|(rel, ts, _, _)| {
                    let mt = std::fs::metadata(root.join(&rel))
                        .and_then(|m| m.modified())
                        .ok()
                        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                        .map(|d| d.as_secs() as i64)
                        .unwrap_or(0);
                    (rel, ts, mt)
                })
                .collect();
            if cands.is_empty() {
                return Err(format!(
                    "error: {out_dir}（含子目录）下找不到含 holdings/{id}.csv 的 run（先跑 alpha bench）"
                )
                .into());
            }
            let n_cands = cands.len();
            cands.sort_by(|a, b| {
                a.1.cmp(&b.1)
                    .then_with(|| a.2.cmp(&b.2))
                    .then_with(|| a.0.cmp(&b.0))
            });
            if n_cands > 1 && !json_out {
                eprintln!(
                    "note: {n_cands} 个 run 含该名单，取**时间最新**者（其余用 --run 指定）：{}",
                    cands.last().map(|c| c.0.as_str()).unwrap_or("")
                );
            }
            root.join(cands.pop().map(|c| c.0).unwrap())
        }
    };
    // 读名单
    let raw = std::fs::read_to_string(chosen.join("holdings").join(format!("{id}.csv")))
        .map_err(|e| format!("error: 读名单失败：{e}"))?;
    let mut by_date: std::collections::BTreeMap<String, Vec<String>> =
        std::collections::BTreeMap::new();
    let mut group_used = 0usize;
    for (ln, line) in raw.lines().enumerate() {
        if ln == 0 || line.trim().is_empty() {
            continue; // 表头
        }
        let f: Vec<&str> = line.split(',').collect();
        if f.len() < 5 || f[1] != side {
            continue;
        }
        group_used = f[2].parse().unwrap_or(0);
        by_date
            .entry(f[0].to_string())
            .or_default()
            .push(f[4].to_string());
    }
    if by_date.is_empty() {
        return Err(format!("error: {id} 的名单里没有 side={side} 的记录").into());
    }
    let target = match &date {
        Some(d) => d.clone(),
        None => by_date.keys().next_back().cloned().unwrap_or_default(),
    };
    let cur_all = by_date
        .get(&target)
        .ok_or(format!(
            "error: 名单里没有 {target} 这一天（可选区间 {} ~ {}）",
            by_date.keys().next().cloned().unwrap_or_default(),
            by_date.keys().next_back().cloned().unwrap_or_default()
        ))?
        .clone();
    let prev_date: Option<String> = by_date
        .range(..target.clone())
        .next_back()
        .map(|(k, _)| k.clone());
    let prev_all = prev_date
        .as_ref()
        .and_then(|d| by_date.get(d))
        .cloned()
        .unwrap_or_default();
    let cur: Vec<String> = cur_all.iter().take(n).cloned().collect();
    // ⚠️ 差分必须**同口径**：`--n` 一给就是"每期持前 n 只"的组合，前一期也要截到 n ——
    // 否则会拿"当前 5 只"比"前一期 12 只"得出"移出 8 只"的误导结论（实测踩到）。
    let prev: Vec<String> = prev_all.iter().take(n).cloned().collect();
    let (added, removed) = alpha_bench::picks_diff(&cur, &prev);

    if json_out {
        let d = json!({
            "alpha": id, "run": chosen.file_name().map(|f| f.to_string_lossy().to_string()),
            "run_rel_path": chosen.strip_prefix(root).map(|p| p.to_string_lossy().replace('\\', "/")).unwrap_or_default(),
            "side": side, "group": group_used, "date": target, "prev_date": prev_date,
            "n": cur.len(), "picks": cur.iter().enumerate().map(|(i,c)| json!({"rank": i+1, "ts_code": c})).collect::<Vec<_>>(),
            "added_vs_prev": added, "removed_vs_prev": removed,
            "note": "rank=1 最极端；--hold-n 未设时整组都是候选；这是**研究口径**清单，成本/涨跌停未建模",
        });
        // L11-01：envelope（CLI 规范 §1：--json 恒走 stdout，schema=1）
        println!("{}", emit::ok("alpha picks", &d));
        return Ok(());
    }
    // 🔴 2026-10-08 审查 F3：人读视图**必须打印 run 名** —— 修复前只有 --json 里有 `run` 字段，
    // 人读输出只印日期，而"另一个窗口的 run"的日期看起来同样正常（实测可差 6 个月）。
    let chosen_rel = chosen
        .strip_prefix(root)
        .map(|p| p.to_string_lossy().replace('\\', "/"))
        .unwrap_or_else(|_| chosen.to_string_lossy().to_string());
    eprintln!(
        "{}｜side={}｜组 {}｜{}（前一期 {}）｜{} 只｜run={}",
        id,
        side,
        group_used,
        target,
        prev_date.clone().unwrap_or_else(|| "-".into()),
        cur.len(),
        chosen_rel
    );
    for (k, c) in cur.iter().enumerate() {
        eprintln!("{:>3}. {}", k + 1, c);
    }
    if want_diff {
        eprintln!(
            "\n调仓（vs {}）：新增 {} 只 / 移出 {} 只",
            prev_date.clone().unwrap_or_else(|| "-".into()),
            added.len(),
            removed.len()
        );
        if !added.is_empty() {
            eprintln!("  + {}", added.join(" "));
        }
        if !removed.is_empty() {
            eprintln!("  - {}", removed.join(" "));
        }
    }
    Ok(())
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
        "bench" => cmd_bench(&rest),
        "compare" => cmd_compare(&rest),
        "runs" => cmd_runs(&rest),
        "picks" => cmd_picks(&rest),
        "note" => cmd_note(&rest),
        "corr" => cmd_corr(&rest),
        "" => {
            Err("bad_args: alpha 需要子命令（list|show|check|panel|compute|bench|compare|runs|picks|corr|note）".into())
        }
        other => Err(format!(
            "bad_args: alpha 未知子命令 '{other}'（list|show|check|panel|compute|bench|compare|runs|picks|corr|note）"
        )
        .into()),
    }
}

// ════════════════════════════════════════════════════════════════ 因子研究记录（alpha note）
//
// 2026-10-12 用户要求：「对我们研究过的因子，把针对它的研究记录下来 —— 在什么样的数据范围下
// 做了什么样的测试、得出了什么结论」。
//
// 设计要点：
//   · 正本 = zoo 目录下 notes/<alpha_id>.jsonl：**只增不改**的追加式台账，一行一条记录。
//     放 zoo 目录下（不是 报告/因子/）的理由：报告/ 已 gitignore，而研究结论必须
//     **随因子注册表入库**、并跟着 --zoo-dir 走（换 zoo 就换记录集）。
//   · 人类视图 = 同目录 <alpha_id>.md，每次 add 后**整文件重生成**（不手改，避免双写漂移）。
//   · load_registry 只认 *.jsonl **文件**、目录直接跳过 ⇒ notes/ 子目录不会污染注册表。
//   · 三条必填：--window（数据范围）/ --test（做了什么测试）/ --finding（结论）——
//     正是用户点名的三段；缺一条即 bad_args（rc=2），不许留空壳记录。
//   · fail-closed：alpha_id 不在注册表 ⇒ bad_args；verdict 不在枚举 ⇒ bad_args。

const NOTE_VERDICTS: &[&str] = &["usable", "watch", "rejected", "pending"];

fn notes_dir(zoo_dir: &Path) -> PathBuf {
    zoo_dir.join("notes")
}

fn note_path(zoo_dir: &Path, alpha_id: &str) -> PathBuf {
    notes_dir(zoo_dir).join(format!("{alpha_id}.jsonl"))
}

/// 读单个因子的研究记录（文件顺序 = 记录顺序）；文件不存在 ⇒ 空表（不是错误）。
fn load_notes(zoo_dir: &Path, alpha_id: &str) -> Result<Vec<Value>, Box<dyn std::error::Error>> {
    let p = note_path(zoo_dir, alpha_id);
    let mut v: Vec<Value> = Vec::new();
    let Ok(txt) = std::fs::read_to_string(&p) else {
        return Ok(v);
    };
    for (i, line) in txt.lines().enumerate() {
        if line.trim().is_empty() {
            continue;
        }
        let mut j: Value = serde_json::from_str(line).map_err(|e| {
            format!(
                "rejected: {} 第 {} 行不是合法 JSON：{e}",
                p.display(),
                i + 1
            )
        })?;
        if j.get("rid").is_none() {
            j["rid"] = json!(format!("{alpha_id}#{}", i + 1));
        }
        v.push(j);
    }
    Ok(v)
}

/// 扫描 notes/ 下**所有**因子的记录（按文件名排序，再按记录顺序）。
fn load_all_notes(zoo_dir: &Path) -> Result<Vec<Value>, Box<dyn std::error::Error>> {
    let d = notes_dir(zoo_dir);
    let mut all: Vec<Value> = Vec::new();
    let Ok(rd) = std::fs::read_dir(&d) else {
        return Ok(all);
    };
    let mut files: Vec<PathBuf> = rd
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.extension().map(|x| x == "jsonl").unwrap_or(false))
        .collect();
    files.sort();
    for p in files {
        let id = p
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_string();
        all.extend(load_notes(zoo_dir, &id)?);
    }
    Ok(all)
}

/// 按**显示宽度**截断（硬性约定 3：绝不能用 len()，CJK 两字宽会整体错位）。
fn trunc_dw(s: &str, max: usize) -> String {
    let s = s.trim();
    if disp_width(s) <= max {
        return s.to_string();
    }
    let mut acc = String::new();
    let mut w = 0usize;
    for ch in s.chars() {
        let cw = if is_wide(ch) { 2 } else { 1 };
        if w + cw > max.saturating_sub(1) {
            break;
        }
        acc.push(ch);
        w += cw;
    }
    format!("{acc}…")
}

/// 记录摘要里取一个可读的短标签（用于人读表格）。
fn note_headline(rec: &Value, max: usize) -> String {
    trunc_dw(
        &rec.get("finding")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .replace(['\n', '\r'], " "),
        max,
    )
}

/// 紧凑时间戳 -> 人读形式：20261012T001117515Z => 2026-10-12 00:11Z（UTC，保持与台账一致）。
/// 认不出就原样返回（不猜、不截断成误导性的东西）。
fn fmt_stamp(s: &str) -> String {
    if s.len() >= 15 && s.as_bytes()[8] == b'T' && s.ends_with('Z') {
        let (d, t) = (&s[0..8], &s[9..15]);
        if d.chars().all(|c| c.is_ascii_digit()) && t.chars().all(|c| c.is_ascii_digit()) {
            return format!(
                "{}-{}-{} {}:{}Z",
                &d[0..4],
                &d[4..6],
                &d[6..8],
                &t[0..2],
                &t[2..4]
            );
        }
    }
    s.to_string()
}

/// 人类视图：把某因子的全部记录重渲染成 markdown（整文件覆盖写）。
fn render_note_md(alpha_id: &str, recs: &[Value]) -> String {
    let mut s = String::new();
    s.push_str(&format!("# {alpha_id} —— 因子研究记录\n\n"));
    s.push_str(&format!(
        "> 本文件由 md_tools alpha note **自动生成**，勿手改（正本 = {alpha_id}.jsonl，只增不改）。\n\
         > 因子定义见 zoo 里的同名 *.jsonl。\n\n"
    ));
    if recs.is_empty() {
        s.push_str(&format!(
            "（暂无记录：md_tools alpha note add --alpha {alpha_id} --window ... --test ... --finding ...）\n"
        ));
        return s;
    }
    let latest = recs.last().unwrap();
    let lv = latest
        .get("verdict")
        .and_then(|x| x.as_str())
        .unwrap_or("-");
    let lt = fmt_stamp(
        latest
            .get("recorded_at")
            .and_then(|x| x.as_str())
            .unwrap_or("-"),
    );
    s.push_str("## 汇总\n\n");
    s.push_str(&format!(
        "- 记录数 **{}** ｜ 最新结论 **{}**（{}）\n",
        recs.len(),
        lv,
        lt
    ));
    let mut wins: Vec<String> = Vec::new();
    for r in recs {
        let w = r.get("window").and_then(|x| x.as_str()).unwrap_or("");
        if !w.is_empty() && !wins.iter().any(|x| x == w) {
            wins.push(w.to_string());
        }
    }
    if !wins.is_empty() {
        s.push_str(&format!("- 数据范围：{}\n", wins.join(" ／ ")));
    }
    s.push_str("\n## 逐条\n");
    for r in recs.iter() {
        let g = |k: &str| r.get(k).and_then(|x| x.as_str()).unwrap_or("-");
        s.push_str(&format!(
            "\n### {}　{}　·　{}\n\n",
            r.get("rid").and_then(|x| x.as_str()).unwrap_or("?"),
            fmt_stamp(g("recorded_at")),
            g("verdict")
        ));
        s.push_str(&format!("- **数据范围**　{}\n", g("window")));
        s.push_str(&format!("- **测试**　{}\n", g("test")));
        s.push_str(&format!("- **结论**　{}\n", g("finding")));
        if let Some(m) = r.get("metrics").and_then(|x| x.as_object())
            && !m.is_empty()
        {
            let kv: Vec<String> = m.iter().map(|(k, v)| format!("{k}={v}")).collect();
            s.push_str(&format!("- 指标　{}\n", kv.join(", ")));
        }
        if let Some(t) = r.get("tags").and_then(|x| x.as_array()) {
            let t: Vec<String> = t
                .iter()
                .filter_map(|x| x.as_str().map(String::from))
                .collect();
            if !t.is_empty() {
                s.push_str(&format!("- 标签　{}\n", t.join(", ")));
            }
        }
        if let Some(e) = r.get("evidence").and_then(|x| x.as_array()) {
            let e: Vec<String> = e
                .iter()
                .filter_map(|x| x.as_str().map(String::from))
                .collect();
            if !e.is_empty() {
                s.push_str(&format!("- 证据　{}\n", e.join(" ／ ")));
            }
        }
        if let Some(run) = r.get("run").and_then(|x| x.as_str())
            && !run.is_empty()
        {
            s.push_str(&format!("- run　{run}\n"));
        }
        if let Some(b) = r.get("recorded_by").and_then(|x| x.as_str()) {
            s.push_str(&format!("- 记录人　{b}\n"));
        }
    }
    s
}

fn cmd_note(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let sub = args.first().map(|s| s.as_str()).unwrap_or("");
    let rest: Vec<String> = args.iter().skip(1).cloned().collect();
    match sub {
        "add" => cmd_note_add(&rest),
        "list" => cmd_note_list(&rest),
        "show" => cmd_note_show(&rest),
        "check" => cmd_note_check(&rest),
        "rm" => cmd_note_rm(&rest),
        "" => Err("bad_args: alpha note 需要子命令（add|list|show|check|rm）".into()),
        other => Err(format!(
            "bad_args: alpha note 未知子命令 '{other}'（add|list|show|check|rm）"
        )
        .into()),
    }
}

fn cmd_note_add(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let zoo_dir = resolve_zoo_dir(args)?;
    let mut alpha: Option<String> = None;
    let mut window = String::new();
    let mut test = String::new();
    let mut finding = String::new();
    let mut verdict = String::from("watch");
    let mut tags: Vec<String> = Vec::new();
    let mut evidence: Vec<String> = Vec::new();
    let mut metrics: Option<Value> = None;
    let mut by = String::from("agent");
    let mut run_id: Option<String> = None;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--alpha" => {
                alpha = Some(take_val(args, i + 1, "--alpha")?);
                i += 2;
            }
            "--window" => {
                window = take_val(args, i + 1, "--window")?;
                i += 2;
            }
            "--test" => {
                test = take_val(args, i + 1, "--test")?;
                i += 2;
            }
            "--finding" => {
                finding = take_val(args, i + 1, "--finding")?;
                i += 2;
            }
            "--verdict" => {
                verdict = take_val(args, i + 1, "--verdict")?;
                i += 2;
            }
            "--tag" => {
                tags.push(take_val(args, i + 1, "--tag")?);
                i += 2;
            }
            "--evidence" => {
                evidence.push(take_val(args, i + 1, "--evidence")?);
                i += 2;
            }
            "--metrics" => {
                let s = take_val(args, i + 1, "--metrics")?;
                let v: Value = serde_json::from_str(&s)
                    .map_err(|e| format!("bad_args: --metrics 不是合法 JSON：{e}"))?;
                if !v.is_object() {
                    return Err(
                        "bad_args: --metrics 必须是 JSON 对象（如 '{\"payoff\":1.68}'）".into(),
                    );
                }
                metrics = Some(v);
                i += 2;
            }
            "--by" => {
                by = take_val(args, i + 1, "--by")?;
                i += 2;
            }
            "--run" => {
                run_id = Some(take_val(args, i + 1, "--run")?);
                i += 2;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            "--zoo-dir" => {
                i += 2;
            }
            other => return Err(format!("bad_args: alpha note add 未知参数 {other}").into()),
        }
    }
    let alpha = alpha.ok_or("bad_args: alpha note add 需要 --alpha <id>")?;
    if !NOTE_VERDICTS.contains(&verdict.as_str()) {
        return Err(format!(
            "bad_args: --verdict 须为 {} 之一，得到 '{verdict}'",
            NOTE_VERDICTS.join("|")
        )
        .into());
    }
    for (name, val) in [
        ("--window", &window),
        ("--test", &test),
        ("--finding", &finding),
    ] {
        if val.trim().is_empty() {
            return Err(format!(
                "bad_args: {name} 必填且不许为空（三段式：数据范围 / 做了什么测试 / 得出什么结论）"
            )
            .into());
        }
    }
    // fail-closed：未知因子不许留记录（否则台账会积累指向空气的结论）
    let reg = load_registry(&zoo_dir)?;
    if !reg.defs.iter().any(|d| d.id == alpha) {
        return Err(format!(
            "bad_args: 未知 alpha id '{alpha}'（先 alpha list 看清单；本记录拒绝落在未注册因子上）"
        )
        .into());
    }
    let existing = load_notes(&zoo_dir, &alpha)?;
    let rid = format!("{}#{}", alpha, existing.len() + 1);
    let mut rec = json!({
        "schema": 1,
        "rid": rid,
        "alpha_id": alpha,
        "recorded_at": utc_stamp(),
        "recorded_by": by,
        "window": window,
        "test": test,
        "finding": finding,
        "verdict": verdict,
        "tags": tags,
        "evidence": evidence,
    });
    if let Some(m) = metrics {
        rec["metrics"] = m;
    }
    if let Some(r) = run_id
        && !r.is_empty()
    {
        rec["run"] = json!(r);
    }
    let dir = notes_dir(&zoo_dir);
    std::fs::create_dir_all(&dir)
        .map_err(|e| format!("rejected: 建不了记录目录 {}：{e}", dir.display()))?;
    let p = note_path(&zoo_dir, &alpha);
    {
        use std::io::Write;
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&p)
            .map_err(|e| format!("rejected: 打不开记录文件 {}：{e}", p.display()))?;
        writeln!(f, "{}", serde_json::to_string(&rec)?)
            .map_err(|e| format!("rejected: 写记录失败 {}：{e}", p.display()))?;
    }
    let all = load_notes(&zoo_dir, &alpha)?;
    let md = render_note_md(&alpha, &all);
    let mp = notes_dir(&zoo_dir).join(format!("{alpha}.md"));
    std::fs::write(&mp, md).map_err(|e| format!("rejected: 写人类视图 {}：{e}", mp.display()))?;

    if as_json {
        let data = json!({
            "alpha_id": alpha,
            "record": rec,
            "n_records": all.len(),
            "file": p.display().to_string(),
            "md": mp.display().to_string(),
        });
        println!("{}", emit::ok("alpha note add", &data));
    }
    out(&format!(
        "已记录　{}　[{}]　{}",
        alpha,
        rec["verdict"].as_str().unwrap_or("-"),
        rec["recorded_at"].as_str().unwrap_or("-")
    ));
    out(&format!(
        "  数据范围  {}",
        rec["window"].as_str().unwrap_or("-")
    ));
    out(&format!(
        "  测试      {}",
        rec["test"].as_str().unwrap_or("-")
    ));
    out(&format!(
        "  结论      {}",
        rec["finding"].as_str().unwrap_or("-")
    ));
    out(&format!("  正本      {}", p.display()));
    out(&format!("  人读视图  {}", mp.display()));
    Ok(())
}

fn cmd_note_list(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let zoo_dir = resolve_zoo_dir(args)?;
    let mut alpha: Option<String> = None;
    let mut verdict: Option<String> = None;
    let mut tag: Option<String> = None;
    let mut limit: usize = 50;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--alpha" => {
                alpha = Some(take_val(args, i + 1, "--alpha")?);
                i += 2;
            }
            "--verdict" => {
                verdict = Some(take_val(args, i + 1, "--verdict")?);
                i += 2;
            }
            "--tag" => {
                tag = Some(take_val(args, i + 1, "--tag")?);
                i += 2;
            }
            "--limit" => {
                limit = take_val(args, i + 1, "--limit")?
                    .parse()
                    .map_err(|_| "bad_args: --limit 须为整数")?;
                i += 2;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            "--zoo-dir" => {
                i += 2;
            }
            other => return Err(format!("bad_args: alpha note list 未知参数 {other}").into()),
        }
    }
    let recs: Vec<Value> = match &alpha {
        Some(a) => load_notes(&zoo_dir, a)?,
        None => load_all_notes(&zoo_dir)?,
    };
    let mut rows: Vec<Value> = recs
        .into_iter()
        .filter(|r| {
            verdict
                .as_deref()
                .map(|v| r.get("verdict").and_then(|x| x.as_str()) == Some(v))
                .unwrap_or(true)
        })
        .filter(|r| {
            tag.as_deref()
                .map(|t| {
                    r.get("tags")
                        .and_then(|x| x.as_array())
                        .map(|a| a.iter().any(|x| x.as_str() == Some(t)))
                        .unwrap_or(false)
                })
                .unwrap_or(true)
        })
        .collect();
    rows.reverse(); // 新→旧
    let total = rows.len();
    rows.truncate(limit);
    if as_json {
        let data = json!({
            "dir": notes_dir(&zoo_dir).display().to_string(),
            "n_total": total,
            "n": rows.len(),
            "filter": {"alpha": alpha, "verdict": verdict, "tag": tag, "limit": limit},
            "records": rows,
        });
        println!("{}", emit::ok("alpha note list", &data));
        return Ok(());
    }
    if rows.is_empty() {
        out(
            "（暂无因子研究记录：md_tools alpha note add --alpha <id> --window ... --test ... --finding ...）",
        );
        return Ok(());
    }
    out(&format!(
        "因子研究记录　{} 条（目录 {}）",
        total,
        notes_dir(&zoo_dir).display()
    ));
    out(&format!(
        "{} {} {} {} {}",
        pad("因子", 22),
        pad("日期", 20),
        pad("结论", 10),
        pad("数据范围", 34),
        "结论摘要"
    ));
    for r in &rows {
        let g = |k: &str| r.get(k).and_then(|x| x.as_str()).unwrap_or("-");
        out(&format!(
            "{} {} {} {} {}",
            pad(g("alpha_id"), 22),
            pad(&fmt_stamp(g("recorded_at")), 20),
            pad(g("verdict"), 10),
            pad(&trunc_dw(g("window"), 32), 34),
            note_headline(r, 60)
        ));
    }
    Ok(())
}

fn cmd_note_show(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let zoo_dir = resolve_zoo_dir(args)?;
    let mut alpha: Option<String> = None;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--json" => {
                as_json = true;
                i += 1;
            }
            "--zoo-dir" => {
                i += 2;
            }
            other if !other.starts_with("--") => {
                if alpha.is_some() {
                    return Err(
                        format!("bad_args: alpha note show 只接受一个 id，多余的 {other}").into(),
                    );
                }
                alpha = Some(other.to_string());
                i += 1;
            }
            other => return Err(format!("bad_args: alpha note show 未知参数 {other}").into()),
        }
    }
    let alpha = alpha.ok_or("bad_args: alpha note show 需要一个 alpha_id")?;
    let reg = load_registry(&zoo_dir)?;
    if !reg.defs.iter().any(|d| d.id == alpha) {
        return Err(format!("bad_args: 未知 alpha id '{alpha}'").into());
    }
    let recs = load_notes(&zoo_dir, &alpha)?;
    let mut counts: BTreeMap<String, usize> = BTreeMap::new();
    for r in &recs {
        *counts
            .entry(
                r.get("verdict")
                    .and_then(|x| x.as_str())
                    .unwrap_or("-")
                    .to_string(),
            )
            .or_insert(0) += 1;
    }
    if as_json {
        let data = json!({
            "alpha_id": alpha,
            "n": recs.len(),
            "verdict_counts": counts,
            "file": note_path(&zoo_dir, &alpha).display().to_string(),
            "md": notes_dir(&zoo_dir).join(format!("{alpha}.md")).display().to_string(),
            "records": recs,
        });
        println!("{}", emit::ok("alpha note show", &data));
        return Ok(());
    }
    out(&format!("{} —— 因子研究记录　{} 条", alpha, recs.len()));
    if recs.is_empty() {
        out("（暂无记录）");
        return Ok(());
    }
    let vs: Vec<String> = counts.iter().map(|(k, v)| format!("{k}×{v}")).collect();
    out(&format!("  结论分布  {}", vs.join("　")));
    out(&format!(
        "  正本      {}",
        note_path(&zoo_dir, &alpha).display()
    ));
    for r in &recs {
        let g = |k: &str| r.get(k).and_then(|x| x.as_str()).unwrap_or("-");
        out("");
        out(&format!(
            "{}　{}　·　{}",
            g("rid"),
            fmt_stamp(g("recorded_at")),
            g("verdict")
        ));
        out(&format!("  数据范围  {}", g("window")));
        out(&format!("  测试      {}", g("test")));
        out(&format!("  结论      {}", g("finding")));
        if let Some(m) = r.get("metrics").and_then(|x| x.as_object())
            && !m.is_empty()
        {
            let kv: Vec<String> = m.iter().map(|(k, v)| format!("{k}={v}")).collect();
            out(&format!("  指标      {}", kv.join(", ")));
        }
        if let Some(e) = r.get("evidence").and_then(|x| x.as_array()) {
            let e: Vec<String> = e
                .iter()
                .filter_map(|x| x.as_str().map(String::from))
                .collect();
            if !e.is_empty() {
                out(&format!("  证据      {}", e.join(" ／ ")));
            }
        }
    }
    Ok(())
}

/// alpha note rm：删掉一条记错的记录（**纠错通道**）。
///
/// 台账默认只增不改，但"写错了"必须可纠 —— 否则错的结论会永久留在因子档案里。
/// 缺省 dry-run（只报会删哪条），要真删必须显式 --yes（与 alpha runs prune 同约定）。
/// 删完**整文件重写 + 重生成 md**；rid 不重编号（保持历史 rid 稳定，宁可留空号）。
fn cmd_note_rm(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let zoo_dir = resolve_zoo_dir(args)?;
    let mut alpha: Option<String> = None;
    let mut rid: Option<String> = None;
    let mut yes = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--alpha" => {
                alpha = Some(take_val(args, i + 1, "--alpha")?);
                i += 2;
            }
            "--rid" => {
                rid = Some(take_val(args, i + 1, "--rid")?);
                i += 2;
            }
            "--yes" => {
                yes = true;
                i += 1;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            "--zoo-dir" => {
                i += 2;
            }
            other => return Err(format!("bad_args: alpha note rm 未知参数 {other}").into()),
        }
    }
    let alpha = alpha.ok_or("bad_args: alpha note rm 需要 --alpha <id>")?;
    let rid = rid.ok_or("bad_args: alpha note rm 需要 --rid <alpha_id#n>（先 alpha note show）")?;
    let recs = load_notes(&zoo_dir, &alpha)?;
    let idx = recs
        .iter()
        .position(|r| r.get("rid").and_then(|x| x.as_str()) == Some(rid.as_str()))
        .ok_or_else(|| format!("bad_args: {alpha} 里没有 rid = {rid} 的记录"))?;
    let keep: Vec<Value> = recs
        .iter()
        .enumerate()
        .filter(|(j, _)| *j != idx)
        .map(|(_, r)| r.clone())
        .collect();
    if !yes {
        if as_json {
            let data = json!({"alpha_id": alpha, "rid": rid, "dry_run": true,
                              "would_remove": recs[idx], "n_after": keep.len()});
            println!("{}", emit::ok("alpha note rm", &data));
        }
        out(&format!(
            "[dry-run] 将删除 {rid}（{} 条 → {} 条）",
            recs.len(),
            keep.len()
        ));
        out(&format!(
            "  结论  {}",
            recs[idx]
                .get("finding")
                .and_then(|x| x.as_str())
                .unwrap_or("-")
        ));
        out("  确认删除请加 --yes");
        return Ok(());
    }
    let p = note_path(&zoo_dir, &alpha);
    let mut body = String::new();
    for r in &keep {
        body.push_str(&serde_json::to_string(r)?);
        body.push('\n');
    }
    std::fs::write(&p, body).map_err(|e| format!("rejected: 重写 {} 失败：{e}", p.display()))?;
    let md = render_note_md(&alpha, &keep);
    let mp = notes_dir(&zoo_dir).join(format!("{alpha}.md"));
    std::fs::write(&mp, md).map_err(|e| format!("rejected: 写人类视图 {}：{e}", mp.display()))?;
    if as_json {
        let data = json!({"alpha_id": alpha, "rid": rid, "removed": true,
                          "n_before": recs.len(), "n_after": keep.len(),
                          "file": p.display().to_string()});
        println!("{}", emit::ok("alpha note rm", &data));
    }
    out(&format!(
        "已删除 {rid}（{} 条 → {} 条）　{}",
        recs.len(),
        keep.len(),
        p.display()
    ));
    Ok(())
}

/// alpha note check：台账结构体检（解析 / 必填 / 因子存在 / 文件名一致 / rid 不重复）。
fn cmd_note_check(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let zoo_dir = resolve_zoo_dir(args)?;
    let mut as_json = false;
    for a in args {
        if a == "--json" {
            as_json = true;
        }
    }
    let reg = load_registry(&zoo_dir)?;
    let ids: HashSet<String> = reg.defs.iter().map(|d| d.id.clone()).collect();
    let d = notes_dir(&zoo_dir);
    let mut errors: Vec<String> = Vec::new();
    let mut warns: Vec<String> = Vec::new();
    let mut n_rec = 0usize;
    let mut n_files = 0usize;
    if let Ok(rd) = std::fs::read_dir(&d) {
        let mut files: Vec<PathBuf> = rd
            .filter_map(|e| e.ok().map(|e| e.path()))
            .filter(|p| p.extension().map(|x| x == "jsonl").unwrap_or(false))
            .collect();
        files.sort();
        for p in files {
            n_files += 1;
            let id = p
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_string();
            if !ids.contains(&id) {
                errors.push(format!("{}: 因子 '{id}' 不在注册表里", p.display()));
            }
            let recs = load_notes(&zoo_dir, &id)?;
            let mut seen: HashSet<String> = HashSet::new();
            for r in &recs {
                n_rec += 1;
                let rid = r
                    .get("rid")
                    .and_then(|x| x.as_str())
                    .unwrap_or("")
                    .to_string();
                if !seen.insert(rid.clone()) {
                    errors.push(format!("{}: rid 重复 {rid}", p.display()));
                }
                if r.get("alpha_id").and_then(|x| x.as_str()) != Some(id.as_str()) {
                    errors.push(format!("{}: {rid} 的 alpha_id 与文件名不一致", p.display()));
                }
                for k in ["window", "test", "finding", "verdict", "recorded_at"] {
                    let v = r.get(k).and_then(|x| x.as_str()).unwrap_or("");
                    if v.trim().is_empty() {
                        errors.push(format!("{}: {rid} 缺必填字段 {k}", p.display()));
                    }
                }
                let v = r.get("verdict").and_then(|x| x.as_str()).unwrap_or("");
                if !NOTE_VERDICTS.contains(&v) {
                    errors.push(format!("{}: {rid} verdict '{v}' 不在枚举里", p.display()));
                }
            }
            if !d.join(format!("{id}.md")).exists() {
                warns.push(format!("{}: 缺人读视图 {id}.md", p.display()));
            }
        }
    }
    if as_json {
        let data = json!({
            "dir": d.display().to_string(),
            "n_files": n_files, "n_records": n_rec,
            "errors": errors, "warns": warns,
        });
        println!("{}", emit::ok("alpha note check", &data));
    } else {
        out(&format!(
            "因子研究记录体检　{} 个文件 / {} 条记录（目录 {}）",
            n_files,
            n_rec,
            d.display()
        ));
        for w in &warns {
            out(&format!("  [WARN] {w}"));
        }
        for e in &errors {
            out(&format!("  [FAIL] {e}"));
        }
        out(&format!(
            "结果：{}",
            if errors.is_empty() { "PASS" } else { "FAIL" }
        ));
    }
    if !errors.is_empty() {
        return Err(format!("rejected: 因子研究记录体检不过（{} 条 FAIL）", errors.len()).into());
    }
    Ok(())
}

/// `alpha corr`（A4，2026-10-10）：读 run 的 `ic_series/*.csv` ⇒ **IC 序列相关矩阵**。
///
/// 用途：判断**因子冗余** —— |rho| >= threshold 的对登记为冗余候选（合成/换因子前先看它）。
/// 口径：按**日期键对齐**（只算两侧都有的日期）；n<3 或方差为 0 ⇒ NaN（不许给看起来中性的 0）。
// 矩阵写入用下标语义最清楚（二维矩阵 + 对齐的 items），整函数豁免 needless_range_loop
#[allow(clippy::needless_range_loop)]
fn cmd_corr(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut run: Option<String> = None;
    let mut alphas: Option<Vec<String>> = None;
    let mut threshold: f64 = 0.8;
    let mut as_json = false;
    let mut out_file: Option<String> = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--run" => {
                run = Some(take_val(args, i + 1, "--run")?);
                i += 2;
            }
            "--alphas" => {
                let v = take_val(args, i + 1, "--alphas")?;
                alphas = Some(
                    v.split(',')
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .collect(),
                );
                i += 2;
            }
            "--threshold" => {
                let v = take_val(args, i + 1, "--threshold")?;
                threshold = v
                    .parse()
                    .map_err(|_| format!("bad_args: --threshold 非法: {v}"))?;
                if !(0.0..=1.0).contains(&threshold) {
                    return Err("bad_args: --threshold 必须在 [0,1]".into());
                }
                i += 2;
            }
            "--out" => {
                out_file = Some(take_val(args, i + 1, "--out")?);
                i += 2;
            }
            "--json" => {
                as_json = true;
                i += 1;
            }
            other => return Err(format!("bad_args: alpha corr 未知参数 {other}").into()),
        }
    }
    let dir = match run {
        Some(r) => std::path::PathBuf::from(r),
        None => {
            return Err("bad_args: alpha corr 需要 --run <run 目录>（= alpha bench --json 的 data.out_dir）".into());
        }
    };
    let series_dir = dir.join("ic_series");
    if !series_dir.is_dir() {
        return Err(format!(
            "bad_args: {} 下没有 ic_series/（先跑 alpha bench）",
            dir.display()
        )
        .into());
    }
    let mut items: Vec<(String, Vec<(String, f64)>)> = Vec::new();
    for ent in std::fs::read_dir(&series_dir)? {
        let p = ent?.path();
        if p.extension().and_then(|x| x.to_str()) != Some("csv") {
            continue;
        }
        let id = p
            .file_stem()
            .and_then(|x| x.to_str())
            .unwrap_or("")
            .to_string();
        if alphas.as_ref().map(|f| !f.contains(&id)).unwrap_or(false) {
            continue;
        }
        let text = std::fs::read_to_string(&p)?;
        let mut ser: Vec<(String, f64)> = Vec::new();
        for (li, line) in text.lines().enumerate() {
            if li == 0 {
                continue;
            }
            let mut it = line.split(',');
            let d = it.next().unwrap_or("").trim().to_string();
            let v = it
                .next()
                .unwrap_or("")
                .trim()
                .parse::<f64>()
                .unwrap_or(f64::NAN);
            if !d.is_empty() {
                ser.push((d, v));
            }
        }
        if ser.len() >= 3 {
            items.push((id, ser));
        }
    }
    items.sort_by(|a, b| a.0.cmp(&b.0));
    let n = items.len();
    if n < 2 {
        return Err(format!("bad_args: ic_series 里可比的序列不足 2 条（实测 {} 条）", n).into());
    }
    let mut mat = vec![vec![f64::NAN; n]; n];
    let mut pairs: Vec<(String, String, f64, usize)> = Vec::new();
    for x in 0..n {
        mat[x][x] = 1.0;
        for y in (x + 1)..n {
            let (rho, k) = alpha_bench::pearson_by_date(&items[x].1, &items[y].1);
            mat[x][y] = rho;
            mat[y][x] = rho;
            pairs.push((items[x].0.clone(), items[y].0.clone(), rho, k));
        }
    }
    if let Some(f) = &out_file {
        let mut s = String::from("alpha_a,alpha_b,rho,n_dates");
        for (a, b, rho, k) in &pairs {
            s.push_str(&format!("\n{a},{b},{rho:.6},{k}"));
        }
        std::fs::write(f, s)?;
    }
    let short = |s: &str| -> String {
        let x = s.strip_prefix("adata_etf_").unwrap_or(s);
        x.chars().take(9).collect()
    };
    let red: Vec<&(String, String, f64, usize)> = pairs
        .iter()
        .filter(|(_, _, r, _)| r.is_finite() && r.abs() >= threshold)
        .collect();
    if as_json {
        let d = json!({
            "run": dir.file_name().map(|f| f.to_string_lossy().to_string()),
            "run_dir": dir.to_string_lossy().to_string(),
            "n_alphas": n,
            "alphas": items.iter().map(|(i, _)| i.clone()).collect::<Vec<_>>(),
            "corr": mat,
            "threshold": threshold,
            "redundant": red.iter().map(|(a, b, r, k)| json!({"a": a, "b": b, "rho": r, "n_dates": k})).collect::<Vec<_>>(),
            "pairs": pairs.iter().map(|(a, b, r, k)| json!({"a": a, "b": b, "rho": r, "n_dates": k})).collect::<Vec<_>>(),
            "note": "IC 序列相关（按日期键对齐）；|rho| 大 = 冗余候选，合成前先看这里",
        });
        println!("{}", emit::ok("alpha corr", &d));
        return Ok(());
    }
    println!(
        "IC 序列相关矩阵（run: {}；n={}）",
        dir.file_name()
            .map(|f| f.to_string_lossy().to_string())
            .unwrap_or_default(),
        n
    );
    print!("{:>11}", "");
    for (id, _) in &items {
        print!("{:>11}", short(id));
    }
    println!();
    for x in 0..n {
        print!("{:>11}", short(&items[x].0));
        for y in 0..n {
            let v = mat[x][y];
            if v.is_nan() {
                print!("{:>11}", "-");
            } else {
                print!("{:>11.3}", v);
            }
        }
        println!();
    }
    if red.is_empty() {
        println!("冗余对（|rho| >= {threshold:.2}）：无");
    } else {
        println!("冗余对（|rho| >= {threshold:.2}）：");
        for (a, b, r, k) in &red {
            println!("  {a} ~ {b}  rho={r:.3}  n={k}");
        }
    }
    Ok(())
}

fn cmd_list(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut zoo_filter: Option<String> = None;
    // F-4（2026-10-14）：`--theme` 可多次/逗号分隔（**并集**），与 `bench`/`compare` 共用 `theme_match`
    let mut theme_filter: Vec<String> = Vec::new();
    // F-4：构造族过滤（`--family reversal|trend|volatility|relative|composite`）
    let mut family_filter: Option<String> = None;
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
                let v = take_val(args, i + 1, "--theme")?;
                let parts = parse_list_flag(&v);
                if parts.is_empty() {
                    return Err("bad_args: --theme 不能为空".into());
                }
                theme_filter.extend(parts);
                i += 2;
            }
            "--family" => {
                let v = take_val(args, i + 1, "--family")?;
                let f = v.trim().to_ascii_lowercase();
                let known =
                    FAMILY_RULES.iter().any(|(n, _)| *n == f.as_str()) || f == FAMILY_DEFAULT;
                if !known {
                    let opts: Vec<&str> = FAMILY_RULES
                        .iter()
                        .map(|(n, _)| *n)
                        .chain(std::iter::once(FAMILY_DEFAULT))
                        .collect();
                    return Err(
                        format!("bad_args: --family 非法: {v}（可选 {}）", opts.join("|")).into(),
                    );
                }
                family_filter = Some(f);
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
        .filter(|d| theme_match(&d.theme, &theme_filter))
        .filter(|d| {
            family_filter
                .as_deref()
                .map(|f| d.family() == f)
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
    // F-4：过滤后的构造族分布（必须在 `shown` 取走 `selected` 之前算）
    let list_family_hist = family_histogram(selected.iter().copied());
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
                    // F-4：**构造族**（由 id 前缀 + formula_text 派生；不是有效性方向）
                    "family": d.family(),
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
            "filters": {"zoo": zoo_filter, "theme": theme_filter, "family": family_filter,
                        "universe": universe_filter,
                        "theme_semantics": "多个主题取**并集**；与 bench/compare 共用同一筛选函数"},
            "family_histogram": list_family_hist
                .iter().map(|(k, n)| json!({"family": k, "n": n})).collect::<Vec<_>>(),
            "family_note": "family = **构造族**（因子怎么造的：id 前缀 + formula_text 派生），\
                            **不是有效性方向** —— IC 正负由数据决定（实测 adata_etf_mom60 构造上是动量、IC 为 −0.10）",
        });
        println!("{}", emit::ok("alpha list", &data));
    }

    out(&format!(
        "因子（alpha）注册表  {}  共 {} 个（--limit {} 显示 {}）",
        zoo_dir.display(),
        total,
        limit,
        shown.len()
    ));
    out(
        "  ⚠️ family = **构造族**（因子怎么造的），不是有效性方向（IC 正负由数据决定，名字靠不住）",
    );
    out(&format!(
        "{} {} {} {} {} {}",
        pad("ID", 18),
        pad("ZOO", 10),
        pad("主题", 18),
        pad("构造族", 12),
        pad("列", 30),
        pad("decay/warmup", 14)
    ));
    for d in &shown {
        out(&format!(
            "{} {} {} {} {} {}",
            pad(&d.id, 18),
            pad(&d.zoo, 10),
            pad(&d.theme.join(","), 18),
            pad(d.family(), 12),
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
    // 研究记录（2026-10-12）：show 里带一眼可见的"研究过没有、结论是什么"，
    // 省得每次都要另开 alpha note show。缺记录不是错误（返回 n=0）。
    let nrecs = load_notes(&zoo_dir, &def.id)?;
    let latest = nrecs.last();
    let research = json!({
        "n": nrecs.len(),
        "latest_verdict": latest.and_then(|r| r.get("verdict")).and_then(|x| x.as_str()),
        "latest_at": latest.and_then(|r| r.get("recorded_at")).and_then(|x| x.as_str()),
        "file": note_path(&zoo_dir, &def.id).display().to_string(),
    });

    if as_json {
        let data = json!({
            "id": def.id,
            "zoo": def.zoo,
            "theme": def.theme,
            // F-4：构造族（id 前缀 + formula_text 派生；**不是有效性方向**）
            "family": def.family(),
            "family_note": "构造族 = 因子怎么造的；**不代表 IC 方向** —— 实测 adata_etf_mom60 构造上是动量、IC 为 −0.10",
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
            "research": research,
        });
        println!("{}", emit::ok("alpha show", &data));
    }

    out(&format!("{}  [{}]  {}", def.id, def.zoo, def.file));
    out(&format!("  主题      {}", def.theme.join(", ")));
    out(&format!(
        "  构造族    {}  ⚠️ 构造族 ≠ 有效性方向（因子怎么造的；IC 正负由数据决定，实测 adata_etf_mom60 的 IC 为 −0.10）",
        def.family()
    ));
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
    if nrecs.is_empty() {
        out(&format!(
            "  研究记录  0 条（md_tools alpha note add --alpha {} --window ... --test ... --finding ...）",
            def.id
        ));
    } else {
        out(&format!(
            "  研究记录  {} 条　最新 {} @ {}",
            nrecs.len(),
            research["latest_verdict"].as_str().unwrap_or("-"),
            fmt_stamp(research["latest_at"].as_str().unwrap_or("-"))
        ));
        for r in &nrecs {
            out(&format!(
                "            {}　[{}]　{}",
                fmt_stamp(r.get("recorded_at").and_then(|x| x.as_str()).unwrap_or("-")),
                r.get("verdict").and_then(|x| x.as_str()).unwrap_or("-"),
                note_headline(r, 70)
            ));
        }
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
        println!("{}", emit::ok("alpha check", &data));
    }
    if n_invalid > 0 {
        // 与 backup verify 同型：先吐完整 envelope，再用退出码表达失败
        adata_log::finish(1);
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
    fn chained_comparison_is_rejected_not_silently_folded() {
        // 2026-10-08 审查 L1-04：`close<open<high` 曾被解析成 `((close<open)<high)`（≈常数 1）
        // 且静态门 0 error/0 warn ⇒ 因子"看起来能跑"但已退化。
        let e = parse_expr("close < open < high").unwrap_err();
        assert!(e.msg.contains("链式比较"), "实得 {}", e);
        assert!(e.hint.contains("布尔"), "提示应说明原因：{}", e);
        // 单次比较与 `==` 链（同样属于链式）都要照旧可用/被拒
        assert!(parse_expr("close < open").is_ok());
        assert!(parse_expr("rank(x) <= rank(y)").is_ok());
        assert!(parse_expr("close == open == high").is_err());
        // 算术上下文里的比较不受影响（`where(close<open, a, b)` 仍合法）
        assert!(parse_expr("where(close < open, 1, 0)").is_ok());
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

    // ── 因子研究记录（alpha note，2026-10-12）────────────────────────────

    #[test]
    fn note_verdicts_are_a_closed_set() {
        // verdict 是 --verdict 过滤/体检的枚举依据，改动必须显式（不能悄悄加值）
        assert_eq!(NOTE_VERDICTS, &["usable", "watch", "rejected", "pending"]);
    }

    #[test]
    fn trunc_dw_never_exceeds_budget_and_counts_cjk_as_two() {
        // 8 个汉字 = 16 显示宽度，预算 10 ⇒ 必须截断（用 len() 会以为只有 8、不截）
        let s = trunc_dw("因子研究记录功能测试", 10);
        assert!(disp_width(&s) <= 10, "{s} 宽度 {}", disp_width(&s));
        assert!(s.ends_with('…'));
        // 预算够就原样返回、不加省略号
        assert_eq!(trunc_dw("abc", 10), "abc");
        assert_eq!(trunc_dw("  前后空白  ", 20), "前后空白");
    }

    #[test]
    fn fmt_stamp_renders_human_readable_utc() {
        assert_eq!(fmt_stamp("20261012T001117515Z"), "2026-10-12 00:11Z");
        // 认不出就原样返回（不猜）
        assert_eq!(fmt_stamp("-"), "-");
        assert_eq!(fmt_stamp("20261012"), "20261012");
    }

    #[test]
    fn render_note_md_carries_the_three_mandatory_sections() {
        let recs = vec![json!({
            "schema": 1, "rid": "x_1#1", "alpha_id": "x_1",
            "recorded_at": "20261012T001117515Z", "recorded_by": "t",
            "window": "池A 2022~2026", "test": "跑了什么", "finding": "得出什么",
            "verdict": "usable", "tags": ["payoff"],
            "evidence": ["报告/x.md"], "metrics": {"payoff": 1.68},
        })];
        let md = render_note_md("x_1", &recs);
        for k in [
            "数据范围",
            "测试",
            "结论",
            "池A 2022~2026",
            "跑了什么",
            "得出什么",
        ] {
            assert!(md.contains(k), "缺 {k}：\n{md}");
        }
        assert!(md.contains("2026-10-12 00:11Z"));
        assert!(md.contains("payoff=1.68"));
        // 空表也要给出可执行的下一步，而不是空白文件
        let empty = render_note_md("x_1", &[]);
        assert!(empty.contains("暂无记录") && empty.contains("alpha note add"));
    }

    #[test]
    fn note_headline_falls_back_when_finding_missing() {
        // 不是 Value::Object 时不许 panic、也不许伪造内容
        assert_eq!(note_headline(&json!("just a string"), 40), "");
        assert_eq!(note_headline(&json!({"finding": "短结论"}), 40), "短结论");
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

    // ── 2026-10-08 新模块审查 CRITICAL-01：面板视图守卫 ─────────────────────
    #[test]
    fn vwap_pulls_adj_factor_because_it_is_the_adjusted_view() {
        // `vwap` 自本轮起是与 close 同视图的派生列（amount/vol × adj_factor）
        // ⇒ 依赖闭包里必须有 adj_factor。修复前它是原始价、不依赖 adj_factor，
        // 漏掉这条会让 vwap 静默退回原始价 —— 正是本次修的那个静默错算。
        let d = def_from_json(
            r#"{"id":"tst_vwap1","zoo":"t","formula_text":"vwap - close","columns_required":["vwap","close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":0}"#,
        );
        let need = needed_cols(&d);
        for c in ["vwap", "amount", "volume", "adj_factor"] {
            assert!(
                need.contains(&c.to_string()),
                "vwap 的依赖闭包缺 {c}: {need:?}"
            );
        }
        // 原始价口径走 raw_vwap：不需要 adj_factor（它本来就是原始价）
        let dr = def_from_json(
            r#"{"id":"tst_vwap2","zoo":"t","formula_text":"raw_vwap - raw_close","columns_required":["raw_vwap","raw_close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":0}"#,
        );
        let needr = needed_cols(&dr);
        for c in ["raw_vwap", "amount", "volume"] {
            assert!(needr.contains(&c.to_string()), "raw_vwap 缺 {c}: {needr:?}");
        }
    }

    #[test]
    fn view_mixing_vwap_with_raw_is_rejected() {
        // 同一表达式混用两种视图 ⇒ 必须 FAIL（本轮真缺陷就是 `vwap - close` 这类同层混用）
        let bad = def_from_json(
            r#"{"id":"tst_mix1","zoo":"t","formula_text":"vwap - raw_close","columns_required":["vwap","raw_close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":1,"min_warmup_bars":0}"#,
        );
        let ob = gate(&bad);
        assert!(
            ob.errors.iter().any(|e| e.contains("视图")),
            "混用视图必须报错，实得 {:?}",
            ob.errors
        );
        // 同视图（vwap 与 close 都是后复权）必须放行
        let good = def_from_json(
            r#"{"id":"tst_mix2","zoo":"t","formula_text":"safe_div(rank(vwap - close), rank(vwap + close))","columns_required":["vwap","close"],
                "universe":["ashare"],"frequency":["day"],"decay_horizon":5,"min_warmup_bars":0}"#,
        );
        let og = gate(&good);
        assert!(og.errors.is_empty(), "同视图不该报错：{:?}", og.errors);
    }

    // ════════════════════════════════════════════════════════════ F-4（2026-10-14）：family / --theme

    #[test]
    fn family_rules_cover_every_branch_and_default_to_composite() {
        // ① id 前缀命中：规则表**每一条**都要有正例（漏一条就是静默落 composite）
        for (fam, keys) in FAMILY_RULES {
            for k in *keys {
                let id = format!("somezoo_{k}zz9");
                assert_eq!(
                    family_of(&id, ""),
                    *fam,
                    "id 前缀 `{k}` 应命中 `{fam}`（id={id}）"
                );
            }
        }
        // ② 真实形态的 id（zoo 前缀 + etf 中缀都要能被剥掉）
        assert_eq!(family_of("adata_etf_rev5", ""), "reversal");
        assert_eq!(family_of("adata_etf_lowvol20", ""), "volatility");
        assert_eq!(family_of("adata_etf_mom60", ""), "trend");
        assert_eq!(family_of("qlib158_min60", ""), "reversal");
        assert_eq!(family_of("qlib158_imin20", ""), "reversal");
        assert_eq!(family_of("qlib158_std60", ""), "volatility");
        assert_eq!(family_of("qlib158_beta60", ""), "relative");
        assert_eq!(family_of("academic_umd12_1", ""), "trend");
        assert_eq!(family_of("academic_carhart_mom", ""), "trend");
        // ③ 公式起始算子命中（id 看不出构造时）
        assert_eq!(
            family_of("alpha101_001", "rank(ts_argmax(x, 20))"),
            "reversal"
        );
        assert_eq!(family_of("alpha101_040", "std(close, 20)"), "volatility");
        assert_eq!(
            family_of("gtja191_005", "corr(close, volume, 10)"),
            "relative"
        );
        // ④ 未知 id / 未知公式 ⇒ composite（**不是空**，也不是猜一个族）
        assert_eq!(
            family_of("gtja191_042", "-1 * rank(ts_std(high, 10))"),
            "composite"
        );
        assert_eq!(
            family_of("whatever_nosuchthing", "weird_op(x)"),
            "composite"
        );
        assert_eq!(family_of("", ""), "composite");
        // ⑤ "ma" 规则是**前缀**匹配：`cma`（学术保守减激进）不得被误判成 reversal
        assert_eq!(
            family_of("academic_cma", "zscore(neg(delta(log(x), 60)))"),
            "composite"
        );
    }

    /// 全量断言（跑真注册表）：**每个 zoo 因子都能派生出 family 且不是空的**。
    /// 这条钉的是"派生函数不会漏" —— 漏了会返回空串，而空串在报告/筛选里会静默变成"没有族"。
    #[test]
    fn every_zoo_factor_has_a_nonempty_family() {
        let dir = std::path::Path::new(DEFAULT_ZOO_DIR);
        assert!(
            dir.is_dir(),
            "真注册表目录不在：{}（本测试按设计跑真 zoo）",
            dir.display()
        );
        let reg = load_registry(dir).expect("装载真 zoo 失败");
        assert!(
            reg.load_errors.is_empty(),
            "真 zoo 有解析失败行：{:?}",
            reg.load_errors
        );
        assert!(
            reg.defs.len() >= 200,
            "真 zoo 条数异常少：{}（预期 200+）",
            reg.defs.len()
        );
        let known: Vec<&str> = FAMILY_RULES
            .iter()
            .map(|(n, _)| *n)
            .chain(std::iter::once(FAMILY_DEFAULT))
            .collect();
        let mut hist: BTreeMap<&str, usize> = BTreeMap::new();
        for d in &reg.defs {
            let f = d.family();
            assert!(!f.is_empty(), "因子 {} 的 family 为空", d.id);
            assert!(
                known.contains(&f),
                "因子 {} 的 family `{f}` 不在规则表里（拼错族名？）",
                d.id
            );
            *hist.entry(f).or_insert(0) += 1;
        }
        // 至少要有一个因子**不是** composite —— 否则说明规则表整体失效（全落默认值也能过上面两条）
        let named: usize = hist
            .iter()
            .filter(|(k, _)| **k != FAMILY_DEFAULT)
            .map(|(_, v)| *v)
            .sum();
        assert!(
            named > 0,
            "所有因子都落 composite ⇒ 规则表失效（分布 {hist:?}）"
        );
    }

    #[test]
    fn theme_match_is_union_and_empty_means_no_filter() {
        let th = vec!["momentum".to_string(), "volatility".to_string()];
        assert!(theme_match(&th, &[]), "空 want = 不筛");
        assert!(theme_match(&th, &["momentum".to_string()]));
        assert!(theme_match(&th, &["volatility".to_string()]));
        // 并集：任一命中即算中
        assert!(theme_match(
            &th,
            &["nope".to_string(), "volatility".to_string()]
        ));
        assert!(!theme_match(&th, &["nope".to_string()]));
        // 逗号列表解析（`--theme a,b` 与 `--theme a --theme b` 等价）
        assert_eq!(parse_list_flag("a, b ,,c"), vec!["a", "b", "c"]);
        assert!(parse_list_flag("  ").is_empty());
    }

    /// F-4：`bench --theme` 与 `--alphas` 的**合并语义 = 并集**（跑真注册表 + 真参数解析）。
    #[test]
    fn bench_select_unions_theme_with_explicit_alphas() {
        let dir = std::path::Path::new(DEFAULT_ZOO_DIR);
        assert!(dir.is_dir(), "真注册表目录不在：{}", dir.display());
        let reg = load_registry(dir).expect("装载真 zoo 失败");
        let mk = |args: Vec<&str>| -> BenchArgs {
            let owned: Vec<String> = args.into_iter().map(|s| s.to_string()).collect();
            parse_bench_args(&owned, "bench").expect("参数解析").0
        };
        // ① 只给 --theme ⇒ 恰好命中项
        let a1 = mk(vec!["--theme", "momentum"]);
        let (sel1, hits1) = bench_select(&reg, &a1).unwrap();
        assert!(!hits1.is_empty(), "真 zoo 里 `momentum` 应当有命中项");
        assert_eq!(
            sel1.len(),
            hits1.len(),
            "只给 --theme 时入选集应恰等于命中集"
        );
        // ② --theme + --alphas ⇒ **并集**（且不重复）
        let extra = "gtja191_005";
        let a2 = mk(vec!["--theme", "momentum", "--alphas", extra]);
        let (sel2, hits2) = bench_select(&reg, &a2).unwrap();
        let ids: Vec<&str> = sel2.iter().map(|d| d.id.as_str()).collect();
        assert!(ids.contains(&extra), "--alphas 指定的 id 必须在入选集里");
        assert!(
            hits2.iter().all(|h| ids.contains(&h.id.as_str())),
            "theme 命中项必须全部在并集里"
        );
        assert_eq!(
            sel2.len(),
            hits2.len() + 1,
            "并集大小 = 命中数 + 那一条 --alphas（该 id 不在 momentum 命中集里时）"
        );
        assert!(
            ids.windows(2).all(|w| w[0] < w[1]),
            "入选集必须按 id 升序且不重复：{ids:?}"
        );
        // ③ 两个 --theme（多次传参）= 并集
        let a3 = mk(vec!["--theme", "momentum", "--theme", "volatility"]);
        let (sel3, hits3) = bench_select(&reg, &a3).unwrap();
        assert_eq!(sel3.len(), hits3.len());
        assert!(sel3.len() >= sel1.len(), "并入 volatility 后不应变少");
        // ④ 未知 id ⇒ fail-closed（不许静默忽略）
        let a4 = mk(vec!["--alphas", "no_such_alpha_id_xyz"]);
        assert!(bench_select(&reg, &a4).is_err());
    }
}
