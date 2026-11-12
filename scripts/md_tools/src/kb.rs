//! 投资知识库 + 投研建议（V0，2026-10-06 新增）。
//!
//! text
//! md_tools kb stats  [--vault DIR] [--json]                     库体检：卡片数/分级/来源完整性 + 建议台账进度
//! md_tools kb search "自由文本" [--level decide|inform] [--tag T] [--limit N] [--vault DIR] [--json]
//! md_tools kb advise --code 600519.SH --dir long --reason "超跌反弹"
//!                    [--price 1650] [--stop 1580] [--hold-days 5] [--asof YYYYMMDD]
//!                    [--vault DIR] [--json]                     建议（事件基率 + 底线集裁决）
//!                    ※ 每次调用自动落盘 90-日志/建议/<建议日>-<ts_code>-<序号>.json + 同名 .md
//! md_tools kb log    [--days N] [--vault DIR] [--json]          建议台账清单（只读文件，不连库）
//! md_tools kb review [--days N] [--vault DIR] [--json]          到期复查：D+1/D+5/D+20 真实前瞻收益（只读 biz）
//!
//! 设计正本：工作区/投资知识库_20261006/设计方案_20261006.md（DEC-1~DEC-12）。
//! 本模块只实现 V0 最小集：**只读**知识卡（DEC-6：Agent 只 create/append，本模块绝不改写卡片），
//! 唯一的写方是 90-日志/建议/ 下的建议台账（**程序自动生成物**，§6 归因闭环的输入）；
//! 不联网（DEC-10：联网走技能层按需检索，结论标 [外部: URL]）。
//!
//! 建议台账三条规矩（2026-10-06 加，勿凭直觉改）：
//! 1. **落盘是旁路**：写失败只 WARN，绝不影响建议输出与退出码；JSON 里回显 ledger.log_path/error。
//! 2. **只增不改**：同日同代码重复调用递增序号，绝不覆盖已有台账（抢占用 create_new，见 reserve_advise_log）。
//! 3. **复查不读时钟**：review 判 D+N 到期只用「卡里记的基准日 as_of + 交易日历」，否则同一份数据
//!    两次跑出不同结果、单测不可复现（"今天"是最容易混进来的隐式输入）。
//!
//! 台账 .md **带 frontmatter 且 kb_index: false**（2026-10-06 lead 定案）：它显式声明
//! 「不进 kb search 检索面」，但**必须能被 parse_card 解析** —— 读取侧据此排除，并在 stats 里
//! 单列「纳入检索 / 排除 / 解析失败」三个数。**不许靠"读不出来"来排除**：
//! 磁盘上有、CLI 静默跳过 = 丢卡（2026-10-06 门禁第 16 域 K5 实测抓到过这条）。
//!
//! 三条口径（写死，勿凭直觉改）：
//! 1. 收益率一律用后复权价 biz.day_adj（历史不变、可复现）。禁止用原始价算收益率 —— 原始价含
//!    除权跳空，会把分红除权算成暴跌。
//! 2. 两组价格必须分清：day_adj.close 是**后复权**（口径恒定，可跨年比较）；close / adj_factor
//!    是**当日真实价格**（人看的、下单用的）。止损位、手数、市值走后者。
//! 3. 样本不足一律 fail-closed：基率样本 N < 30 直接判 insufficient，不许用 8 个样本的平均数
//!    冒充历史规律（设计方案 §9 伪精确风险）。
//!
//! 检索为什么自建（DEC-3）—— **2026-10-06 实测改正过理由，勿退回旧文案**：
//! 旧文案写「本机没有 fts 扩展、离线装不了」——**该理由已不成立**：实测
//! \`INSTALL fts; LOAD fts;\` **都成功**（fetch 通道可用；duckdb 1.5.5）。
//! 真正理由是「**装得上，但对中文不可用**」—— 三步实测（列表缩进会踩 rustdoc 的 doc_lazy_continuation，故写成散文）：
//! 第一步：fts 用缺省参数建索引后，查「择时」「市场情绪」「止损」**全部返回空**—— CJK 被当成分隔符吃掉了。
//! 第二步：改成 ignore=chr(39)+chr(39) 之后中文能召回，但 regex 模式把**整段 CJK 连续串当一个 token**：实测查「市场情绪」能中「市场情绪指标梳理」，却**中不了**「市场环境…周报：市场情绪仍偏强」（整串 token 不同）。扩展不提供 jieba 类**词级**中文分词。
//! 第三步：上游 duckdb-fts 的 opensearch_standard 分词器（PR #39，2026-07-16）与 Unicode 友好默认值**只在新版扩展里**，本机 duckdb 1.5.5 绑定的版本没有。
//! ⇒ 中文自建 bigram + BM25 是**被实测逼出来的**，不是偏好。k1=1.2 / b=0.75（标准缺省）。
//!
//! 但**别**由此以为「词法检索对中文够用」：MIRACL 实测中文 BM25(nDCG@10) **0.180** vs 稠密 0.512
//! —— 词形不匹配是词法检索的**已知失血点**。本项目的已知缺口正是「概念型中文提问」
//! （金题集 #27 故意不提「止损」二字就是这个反例），该缺口的处置见 开发计划 v2 §6。

use duckdb::Connection;
use serde_json::{Value, json};
use std::cell::RefCell;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};

// 注意：这里**没有**导入 crate::out —— 本模块用下面的 Sink 版 out()（人读版 .md 要与屏幕逐字一致）。
use crate::{emit, harden, lake_attach, take_val};

const DEFAULT_VAULT: &str = "E:/投资知识库";
const VAULT_ENV: &str = "ADATA_KB_VAULT";
const BM25_K1: f64 = 1.2;
const BM25_B: f64 = 0.75;
const MIN_SAMPLE: i64 = 30;

/// 建议台账目录（相对 vault 根，设计方案 §3.3）。机器版 .json 与人读版 .md 同名。
const ADVISE_LOG_SUBDIR: &str = "90-日志/建议";
/// 决定回填目录（§6）：V0 无程序写方（用户手写一句话）。
/// 判定「已回填」= 该目录下存在以建议卡 stem 开头的文件，见 decision_matches。
const DECISION_SUBDIR: &str = "90-日志/决定";
/// 运行记录根目录（月报等放这里，**不属于**建议台账目录）。
const LOG_ROOT_SUBDIR: &str = "90-日志";
/// 落盘抢占序号的重试上限（正常路径第 1 次就成功；上限只防死循环）。
const MAX_SEQ_TRIES: u32 = 1000;
/// 本机时区固定 +08:00（Asia/Shanghai，无夏令时）。项目日期口径同此。
const CN_OFFSET_SECS: i64 = 8 * 3600;
const DAY_SECS: i64 = 86_400;
/// 复查的前瞻窗口（**交易日**，不是自然日 —— 口径见文件头）。
const HORIZONS: [usize; 3] = [1, 5, 20];

/// 事件研究单次输出的行数上限：超过即均匀抽样并如实告知总量。
/// 取 30 万：基率精度足够（标准误 ~0.1%），且一次咨询不会退化成分钟级。
const MAX_EVENT_ROWS: i64 = 300_000;

/// 冷却期（bar 数）：同一标的在这个窗口内只认第一次越线。
/// 为什么需要（2026-10-06 实测）：波动率在阈值附近会来回穿越，只加 onset 窗仍有 142 万条；
/// 20 个交易日约等于一个月，与「一段行情只记一次事件」的直觉一致。
const COOLDOWN_BARS: usize = 20;

// ---------------------------------------------------------------- 显示宽度对齐
// 硬性约定三：中文按**显示宽度**对齐，不能用 len() 补位。
// 🔴 实现只有一份 = `crates/sim_core/src/width.rs`（DEF-20261110-67 收敛）。
// 历史：本文件曾是「第 4 份」，当时的注释写着「V1 若再需要，请先抽 crates/sim_core」——已抽。
use sim_core::width::{char_width, disp_width};

fn pad_r(s: &str, w: usize) -> String {
    let d = disp_width(s);
    if d >= w {
        s.to_string()
    } else {
        format!("{s}{}", " ".repeat(w - d))
    }
}

fn pad_l(s: &str, w: usize) -> String {
    let d = disp_width(s);
    if d >= w {
        s.to_string()
    } else {
        format!("{}{s}", " ".repeat(w - d))
    }
}

fn trunc(s: &str, w: usize) -> String {
    if disp_width(s) <= w {
        return s.to_string();
    }
    let mut acc = 0usize;
    let mut o = String::new();
    for c in s.chars() {
        let cw = char_width(c);
        if acc + cw > w.saturating_sub(1) {
            break;
        }
        acc += cw;
        o.push(c);
    }
    o.push('…');
    o
}

// ---------------------------------------------------------------- 卡片与 frontmatter

/// YAML frontmatter 的**窄子集**（本模块不引 YAML 依赖，靠 schema.md 约定限制写法）：
/// 只接受 key: value、key: [a, b]、一层嵌套（source: 缩进）与 key: | 块。
#[derive(Default, Debug, Clone)]
pub struct Card {
    /// 绝对路径。当前无消费方（检索按 rel 展示）；保留是为了排错时能直接定位文件，
    /// 且 V1 的写入路径需要它。**不许因为没人读就删**——2026-10-01 全项目 review 的教训：
    /// lakedb.py 的 rebuildable 那种真死字段才该删，留痕路径不是。
    #[allow(dead_code)]
    pub path: PathBuf,
    pub rel: String,
    pub id: String,
    pub title: String,
    pub level: String,
    pub tags: Vec<String>,
    pub source_kind: String,
    pub source_ref: String,
    pub fetched_at: String,
    pub owner: String,
    pub signed_at: String,
    pub review_by: String,
    pub volatile: bool,
    pub verifiable: bool,
    pub rule_expr: String,
    pub status: String,
    pub variants_tried: i64,
    /// frontmatter 的 kb_index: false = **显式排除出检索面**（台账/事件流用它），
    /// 但它仍是一张**可解析的卡** —— 排除必须有数（stats 单列），
    /// 不许靠"读不出来"静默丢（见文件头：丢卡是本项目反复踩的坑）。
    // ---- 取代链（G，2026-10-06）----
    // 外部证据（MemStrata, arXiv 2606.26511 / 2608.20685）：朴素 RAG 有 **15~40%** 的概率
    // 把**已被取代**的旧值当成现行值端出来（真实 SWE-bench 历史上 36~38%）；
    // 而**确定性取代规则**能把它压到 ≈0%；余弦相似度区分「矛盾」与「同义改写」只有
    // **AUROC 0.59 ≈ 随机** ⇒ **绝不做相似度自动取代**，只认人工登记的指针。
    //
    // 用法：新卡写 `supersedes: '旧卡id'`，旧卡写 `superseded_by: '新卡id'`（两边都写，互为见证）。
    /// 本卡取代了哪些卡（逗号分隔多个 id）。
    pub supersedes: String,
    /// 本卡被哪张卡取代（非空 ⇒ **本卡已失效，默认不参与检索**）。
    pub superseded_by: String,
    /// 本条知识的有效起始日（可空 = 不设）。
    pub valid_from: String,
    /// 本条知识的失效日（可空 = 不设；与 superseded_by 是两条独立的失效通道）。
    pub valid_to: String,
    pub kb_excluded: bool,
    pub body: String,
}

impl Card {
    /// decide 级是否**真的生效**：必须签字（DEC-4）。没签字的 decide 卡只有引用权。
    pub fn is_signed(&self) -> bool {
        // `signed_at: null` / `owner: null` 是「没签」，不许当签字证据（DEF-20261111-22）。
        self.level == "decide" && has_scalar(&self.owner) && has_scalar(&self.signed_at)
    }
    /// 本卡是否**已被取代**（有后继）。
    pub fn is_superseded(&self) -> bool {
        has_scalar(&self.superseded_by)
    }
    /// 本卡引用的后继 id（0 或 1 个）。
    pub fn successor(&self) -> Option<&str> {
        let t = self.superseded_by.trim();
        if has_scalar(t) { Some(t) } else { None }
    }
    pub fn source_display(&self) -> String {
        if self.source_ref.is_empty() {
            format!("{}:?", self.source_kind)
        } else {
            format!("{}:{}", self.source_kind, self.source_ref)
        }
    }
}

fn strip_quotes(s: &str) -> String {
    let t = s.trim();
    if t.len() >= 2 {
        let b = t.as_bytes();
        if (b[0] == b'\'' && b[b.len() - 1] == b'\'') || (b[0] == b'"' && b[b.len() - 1] == b'"') {
            return t[1..t.len() - 1].to_string();
        }
    }
    t.to_string()
}

/// YAML 的**空值字面量**：`null` / `~` / `None`（大小写不敏感，允许被引号包着）。
///
/// 🔴 2026-11-12 DEF-20261111-22：此前 `supersedes: null` 被 `strip_quotes` 留成字面
/// `"null"`，`parse_id_list` 当合法 id ⇒ `kb stats` 报悬挂 2；`superseded_by: null` 更糟，
/// 让整张卡被判「已被取代」**静默踢出检索面**。YAML 里这些词表示「无值」而不是字符串，
/// 所有「可选标量」字段都必须按空处理。
fn is_null_literal(s: &str) -> bool {
    let t = strip_quotes(s);
    t == "~" || t.eq_ignore_ascii_case("null") || t.eq_ignore_ascii_case("none")
}

/// 标量字段取值：YAML 空值 → 空串（其余仍按 `strip_quotes` 去一层引号）。
fn scalar_or_empty(s: &str) -> String {
    if is_null_literal(s) {
        String::new()
    } else {
        strip_quotes(s)
    }
}

/// 标量是否有值：空串 / 纯空白 / YAML 空值字面量都算「无值」。
fn has_scalar(s: &str) -> bool {
    let t = strip_quotes(s);
    !t.is_empty() && !is_null_literal(&t)
}

fn parse_tags(v: &str) -> Vec<String> {
    let t = v.trim();
    let inner = t
        .strip_prefix('[')
        .and_then(|x| x.strip_suffix(']'))
        .unwrap_or(t);
    inner
        .split(',')
        .map(strip_quotes)
        .filter(|s| !s.is_empty())
        .collect()
}

fn parse_card(path: &Path, rel_prefix: &str) -> Result<Card, String> {
    let raw = std::fs::read_to_string(path).map_err(|e| format!("读失败 {e}"))?;
    let raw = raw.replace("\r\n", "\n");
    let mut c = Card {
        path: path.to_path_buf(),
        rel: format!(
            "{rel_prefix}{}",
            path.file_name().unwrap_or_default().to_string_lossy()
        ),
        level: "inform".into(),
        status: "candidate".into(),
        ..Default::default()
    };
    let mut lines = raw.lines();
    if lines.next().map(str::trim) != Some("---") {
        return Err("缺 frontmatter（首行必须是 ---）".into());
    }
    let mut in_block_key: Option<String> = None;
    let mut block: Vec<String> = Vec::new();
    // 嵌套子键的父键。见下方 apply_kv 调用点注释（修 2026-10-06 单测抓到的真 bug）。
    let mut nest: Option<String> = None;
    for line in lines.by_ref() {
        let t = line.trim_end();
        if t.trim() == "---" {
            break;
        }
        if in_block_key.is_some() {
            if t.starts_with("  ") || t.starts_with('\t') {
                block.push(t.trim_start().to_string());
                continue;
            }
            let k = in_block_key.take().unwrap();
            let v = block.join("\n").trim().to_string();
            apply_kv(&mut c, &k, &v);
            block.clear();
        }
        if t.trim().is_empty() || t.trim_start().starts_with('#') {
            continue;
        }
        let Some((k, v)) = t.split_once(':') else {
            continue;
        };
        let indented = t.starts_with("  ") || t.starts_with('\t');
        let k = k.trim().to_string();
        let v = v.trim().to_string();
        if v.is_empty() {
            // 无值行 = 嵌套块的父键（source: / rule:）；块体由子行提供。
            nest = Some(k);
            continue;
        }
        if v == "|" || v == ">" {
            in_block_key = Some(k);
            continue;
        }
        // 缩进子键加父前缀（source.kind / source.ref / rule.expr）。
        // 🔴 2026-10-06：此前把子键当顶层键，导致 source_kind/source_ref/rule_expr **静默为空**
        // —— 单测 frontmatter_parser_reads_nested_source_and_lists 抓到（left="" right="self"）。
        // 静默为空在本项目是重罪：缺来源的卡片本该被防腐烂机制 (a) 拒收，却会一路绿灯。
        let key = match (&nest, indented) {
            (Some(p), true) => format!("{p}.{k}"),
            _ => k.clone(),
        };
        if !indented {
            nest = None;
        }
        apply_kv(&mut c, &key, &v);
    }
    if let Some(k) = in_block_key {
        let v = block.join("\n").trim().to_string();
        apply_kv(&mut c, &k, &v);
    }
    c.body = raw.splitn(3, "---").nth(2).unwrap_or("").trim().to_string();
    if c.id.is_empty() {
        c.id = Path::new(&c.rel)
            .file_stem()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
    }
    if c.title.is_empty() {
        c.title = c.id.clone();
    }
    Ok(c)
}

fn apply_kv(c: &mut Card, k: &str, v: &str) {
    match k {
        "id" => c.id = strip_quotes(v),
        "title" => c.title = strip_quotes(v),
        "level" => c.level = strip_quotes(v),
        "tags" => c.tags = parse_tags(v),
        "source.kind" => c.source_kind = strip_quotes(v),
        "source.ref" => c.source_ref = strip_quotes(v),
        "source.fetched_at" => c.fetched_at = strip_quotes(v),
        "owner" => c.owner = strip_quotes(v),
        "signed_at" => c.signed_at = scalar_or_empty(v),
        "review_by" => c.review_by = scalar_or_empty(v),
        "supersedes" => c.supersedes = scalar_or_empty(v),
        "superseded_by" => c.superseded_by = scalar_or_empty(v),
        "valid_from" => c.valid_from = scalar_or_empty(v),
        "valid_to" => c.valid_to = scalar_or_empty(v),
        "volatile" => c.volatile = strip_quotes(v).eq_ignore_ascii_case("true"),
        "verifiable" => c.verifiable = strip_quotes(v).eq_ignore_ascii_case("true"),
        "rule.expr" => c.rule_expr = strip_quotes(v),
        "status" => c.status = strip_quotes(v),
        "variants_tried" => c.variants_tried = strip_quotes(v).parse().unwrap_or(0),
        // 缺省（字段不存在）= 纳入检索；只有显式写 false 才排除。
        "kb_index" => c.kb_excluded = strip_quotes(v).eq_ignore_ascii_case("false"),
        _ => {}
    }
}

/// 扫描结果：**三个数必须都能报出来**（防静默丢卡）。
/// 磁盘上有、CLI 却看不见的文件，如果不计入任何数，就是本项目反复踩的坑
/// （import_log.dropped 恒 0 / 门禁跑旧 exe 那类假绿）。
struct Scan {
    /// 全部**可解析**的卡（含 kb_index:false 的排除项）
    cards: Vec<Card>,
    /// 解析失败数 —— 门禁断言 = 0；>0 说明有文件被静默丢掉
    n_failed: usize,
    /// 每条失败的原文（不许只报数不报因）
    warnings: Vec<String>,
}

impl Scan {
    /// 纳入检索面（未被 kb_index:false 排除）
    fn n_indexed(&self) -> usize {
        self.cards.iter().filter(|c| !c.kb_excluded).count()
    }
    /// 显式排除（kb_index:false）
    fn n_excluded(&self) -> usize {
        self.cards.iter().filter(|c| c.kb_excluded).count()
    }
}

fn scan_cards(root: &Path) -> Scan {
    let mut files: Vec<PathBuf> = Vec::new();
    walk(root, &mut files);
    files.sort();
    let mut s = Scan {
        cards: Vec::new(),
        n_failed: 0,
        warnings: Vec::new(),
    };
    for f in files {
        let rel_dir = f
            .parent()
            .and_then(|p| p.strip_prefix(root).ok())
            .map(|p| {
                let s = p.to_string_lossy().replace('\\', "/");
                if s.is_empty() { s } else { format!("{s}/") }
            })
            .unwrap_or_default();
        match parse_card(&f, &rel_dir) {
            Ok(c) => s.cards.push(c),
            Err(e) => {
                s.n_failed += 1;
                s.warnings
                    .push(format!("解析失败，已排除：{} —— {e}", f.display()));
            }
        }
    }
    s
}

/// 网页存档目录（`95-网页存档/`）里**缺 frontmatter** 的 `.md` 文件数。
///
/// 🔴 为什么单独数它（2026-10-15 缺陷单 D8）：存档是由**抓取脚本**写进来的
/// （`scripts\v2\落地\知识库源存档.py`，它自己会补 `kb_index: false` frontmatter），
/// 而任何"临时抓一下"的脚本都不会 —— 于是存档目录成了**解析失败的高发地**
/// （上一会话实测：一次抓取把解析失败数从 0 推到 55，破坏 K2「解析失败必须 = 0」铁律）。
///
/// 它已经是解析失败（上面的循环会数到），本函数的作用是**把成因点名**：
/// 数错时`kb stats` 报的是"解析失败 N 张"，看不出该去修哪一类文件。
pub fn archive_missing_frontmatter(root: &Path) -> Vec<PathBuf> {
    let arch = root.join("95-网页存档");
    if !arch.is_dir() {
        return Vec::new();
    }
    let mut files: Vec<PathBuf> = Vec::new();
    walk(&arch, &mut files);
    files.sort();
    files
        .into_iter()
        .filter(|f| {
            // README.md 是**索引卡**，本就有 frontmatter；漏了也算缺口（一并报出）
            match std::fs::read_to_string(f) {
                Ok(t) => !t.trim_start_matches('\u{feff}').starts_with("---"),
                Err(_) => true, // 读不出的也算缺口（宁可多报，不静默）
            }
        })
        .collect()
}

/// 兼容旧调用点：解析失败数打到 stderr（**不静默**），返回全部可解析的卡。
fn collect_cards(root: &Path) -> Result<Vec<Card>, String> {
    let s = scan_cards(root);
    for w in &s.warnings {
        out(&format!("WARN: {w}"));
    }
    Ok(s.cards)
}

fn walk(dir: &Path, acc: &mut Vec<PathBuf>) {
    let rd = match std::fs::read_dir(dir) {
        Ok(r) => r,
        Err(_) => return,
    };
    for ent in rd.flatten() {
        let p = ent.path();
        let name = ent.file_name().to_string_lossy().to_string();
        if p.is_dir() {
            if matches!(name.as_str(), ".git" | ".meta" | ".obsidian" | "_模板") {
                continue;
            }
            walk(&p, acc);
        } else if name.to_lowercase().ends_with(".md") && !name.starts_with('_') {
            acc.push(p);
        }
    }
}

// ---------------------------------------------------------------- 分词与 BM25

fn is_cjk(c: char) -> bool {
    matches!(c as u32, 0x3400..=0x4DBF | 0x4E00..=0x9FFF | 0xF900..=0xFAFF)
}

/// 中文 bigram + 英文/数字 unigram
pub fn tokenize(s: &str) -> Vec<String> {
    let mut toks: Vec<String> = Vec::new();
    let mut cjk: Vec<char> = Vec::new();
    let mut word = String::new();
    fn flush_cjk(cjk: &mut Vec<char>, toks: &mut Vec<String>) {
        if cjk.len() == 1 {
            toks.push(cjk[0].to_string());
        }
        for w in cjk.windows(2) {
            toks.push(format!("{}{}", w[0], w[1]));
        }
        cjk.clear();
    }
    fn flush_word(word: &mut String, toks: &mut Vec<String>) {
        if !word.is_empty() {
            toks.push(word.to_lowercase());
            word.clear();
        }
    }
    for c in s.chars() {
        if is_cjk(c) {
            flush_word(&mut word, &mut toks);
            cjk.push(c);
        } else if c.is_alphanumeric() {
            flush_cjk(&mut cjk, &mut toks);
            word.push(c);
        } else {
            flush_cjk(&mut cjk, &mut toks);
            flush_word(&mut word, &mut toks);
        }
    }
    flush_cjk(&mut cjk, &mut toks);
    flush_word(&mut word, &mut toks);
    toks
}

/// 卡的检索文本 = 标题/id（各 3 次，加权）+ 标签（各 2 次）+ 正文，**正文逐行剔除样板行**。
///
/// 修复前样板行只被排除出 `snippet`，却**照样参与 BM25 打分**（2026-10-08 review KB-2）：
/// 实测查「不构成买卖理由」返回 8/8 命中而 snippet 里一个都没有，
/// 141 条得分命中里 **122 条（87%）纯靠这一行**，真命中被挤出 `--limit` 与 `advise` 的 20 条窗口且无任何告警。
///
/// ⚠️ 必须在**段落拼接之前**逐行过滤 `body`，不能先拼完整文本再按行过滤 ——
/// 后者会把 title/id/tags 与 body **首行拼成同一行**，于是首行样板永远排除不掉
/// （本仓自测当场抓到：6 张卡的样板恰是首行 ⇒ 断言仍能命中）。
/// `skip` 为空 = 不做排除（语料太小时 fail-open，不误删真内容）。
fn card_text(c: &Card, skip: &HashSet<String>) -> String {
    let mut s = String::new();
    for _ in 0..3 {
        s.push_str(&c.title);
        s.push(' ');
        s.push_str(&c.id);
        s.push(' ');
    }
    for _ in 0..2 {
        for t in &c.tags {
            s.push_str(t);
            s.push(' ');
        }
    }
    if skip.is_empty() {
        s.push_str(&c.body);
        return s;
    }
    for l in c.body.lines() {
        if !skip.contains(l.trim()) {
            s.push_str(l);
            s.push('\n');
        }
    }
    s
}

/// 解析 id 列表（supersedes 可写多个，逗号或空白分隔；容忍方括号与引号）。
fn parse_id_list(v: &str) -> Vec<String> {
    v.split([',', ' ', '\t', '\n'])
        .map(|s| {
            s.trim()
                .trim_matches(|c| c == '\'' || c == '"' || c == '[' || c == ']')
        })
        // YAML 空值不是 id：`supersedes: null` 不许变成一条指向 "null" 的指针。
        .filter(|s| !s.is_empty() && !is_null_literal(s))
        .map(|s| s.to_string())
        .collect()
}

/// 取代链审计结果。**每一项都必须能被报出来** —— 静默的取代链等于没有取代链。
#[derive(Debug, Default, Clone)]
pub struct SuperAudit {
    /// 已被取代（有后继）的卡数。
    pub n_superseded: usize,
    /// supersedes 指针总数（人工登记了多少条取代关系）。
    pub n_refs: usize,
    /// **悬挂引用**：指向库里不存在的 id。门禁断言 = 0。
    pub dangling: Vec<String>,
    /// **不对称**：A 说取代了 B，但 B 没写被 A 取代（或是别人）。
    pub asymmetric: Vec<String>,
    /// 自指（自己取代自己）—— 一定是写错了。
    pub self_ref: Vec<String>,
}

impl SuperAudit {
    pub fn clean(&self) -> bool {
        self.dangling.is_empty() && self.asymmetric.is_empty() && self.self_ref.is_empty()
    }
}

/// 审计取代链。**只认人工登记的指针，不做相似度自动取代** ——
/// 外部证据：余弦相似度区分「矛盾」与「同义改写」的 AUROC 只有 0.59（≈随机，MemStrata）。
pub fn audit_supersession(cards: &[Card]) -> SuperAudit {
    let ids: HashSet<&str> = cards.iter().map(|c| c.id.as_str()).collect();
    let by_id: HashMap<&str, &Card> = cards.iter().map(|c| (c.id.as_str(), c)).collect();
    let mut a = SuperAudit::default();
    for c in cards {
        if c.is_superseded() {
            a.n_superseded += 1;
        }
        for t in parse_id_list(&c.supersedes) {
            a.n_refs += 1;
            if t == c.id {
                a.self_ref.push(format!("{} 取代了自己", c.id));
                continue;
            }
            if !ids.contains(t.as_str()) {
                a.dangling.push(format!("{} -> {}", c.id, t));
                continue;
            }
            // 反向见证：被取代方必须回指本卡。
            let back = by_id.get(t.as_str()).and_then(|x| x.successor());
            if back != Some(c.id.as_str()) {
                a.asymmetric.push(format!(
                    "{} 说取代 {}，但 {} 的 superseded_by = {:?}",
                    c.id,
                    t,
                    t,
                    back.unwrap_or("(空)")
                ));
            }
        }
        // superseded_by 指向不存在的 id 也算悬挂。
        if let Some(s) = c.successor()
            && !ids.contains(s)
        {
            a.dangling.push(format!("{} -> {}", c.id, s));
        }
    }
    a
}
/// 语料级样板行的 DF 阈值：出现在 >= 30% 卡片里的行即视为模板。
///
/// 为什么靠 DF 而不是硬编码清单：卡片模板会随脚本演进（C1 就改过一次口径），
/// 硬编码的样板清单**必然过期**；而「在绝大多数卡里都出现」这个定义是自维护的。
/// 实测（2026-10-06，162 个 md）：30% 阈值命中 15 行，全是卡模板与抽样说明，
/// **无一行是研报正文** —— 这正是要的效果。
const TEMPLATE_DF_RATIO: f64 = 0.30;
/// 样板行的最短字符数（低于它的短行太多，DF 判据会误伤）。
const TEMPLATE_MIN_LEN: usize = 8;
/// 卡数少于此值时 DF 判据不可靠 ⇒ 宁可不排除（fail-open：不误删内容）。
const TEMPLATE_MIN_CARDS: usize = 5;

/// 找出语料里的样板行（同一行在多数卡里一字不差地重复出现）。
fn template_lines(cards: &[Card]) -> HashSet<String> {
    if cards.len() < TEMPLATE_MIN_CARDS {
        return HashSet::new();
    }
    let mut cnt: HashMap<&str, usize> = HashMap::new();
    for c in cards {
        let mut seen: HashSet<&str> = HashSet::new();
        for l in c.body.lines() {
            let s = l.trim();
            if s.chars().count() < TEMPLATE_MIN_LEN {
                continue;
            }
            if seen.insert(s) {
                *cnt.entry(s).or_insert(0) += 1;
            }
        }
    }
    let thr = (cards.len() as f64 * TEMPLATE_DF_RATIO).ceil() as usize;
    cnt.into_iter()
        .filter(|(_, v)| *v >= thr)
        .map(|(k, _)| k.to_string())
        .collect()
}
fn snip_tokens(q: &str) -> Vec<String> {
    let mut v: Vec<String> = Vec::new();
    for t in tokenize(q) {
        let chars: Vec<char> = t.chars().collect();
        if chars.len() == 2 && chars.iter().all(|c| is_cjk(*c)) {
            v.push(chars[0].to_string());
            v.push(chars[1].to_string());
        } else {
            v.push(t);
        }
    }
    v.sort();
    v.dedup();
    v
}

#[derive(Debug, Clone)]
pub struct Hit {
    pub rel: String,
    pub id: String,
    pub title: String,
    pub level: String,
    pub score: f64,
    pub tags: Vec<String>,
    pub source: String,
    pub review_by: String,
    /// 人工登记的失效线（空 = 不设）。过滤用的语义见 valid_to_expired()。
    pub valid_to: String,
    pub signed: bool,
    pub snippet: String,
}

/// 同一「系列」（标题里冒号前的部分）最多保留几条。
///
/// 为什么需要：实测查「市场情绪」时 top5 **全是同一券商的同系列周报（5/5）**、
/// 查「两融余额」同样 5/5 —— 近重复结果把其他来源的证据挤出去了。
/// 对投研建议来说，**证据的多样性**比第 3 条近重复更有价值。
///
/// 为什么用"系列上限"而不是"C2 原计划的把周报降级为 kb_index:false"：
/// 那是**按计划推定**的处置，而实测显示 C1 修完片段后这些周报的正文已是有价值内容
/// （正面要闻/负面要闻/情绪追踪），删出索引等于把内容一起丢掉。
/// 真正的病是"近重复挤占召回位"，就该在**排序层**治。
const MAX_PER_TITLE_SERIES: usize = 2;

/// 取标题的「系列名」= 第一个冒号之前的部分；没有冒号就用整个标题。
fn title_series(title: &str) -> &str {
    match title.find(['：', ':']) {
        Some(i) => title[..i].trim(),
        None => title.trim(),
    }
}
pub fn search(
    cards: &[Card],
    query: &str,
    limit: usize,
    level: Option<&str>,
    tag: Option<&str>,
) -> Vec<Hit> {
    let q_tokens: HashSet<String> = tokenize(query).into_iter().collect();
    if q_tokens.is_empty() {
        return Vec::new();
    }
    let pool: Vec<&Card> = cards
        .iter()
        // 检索面 = 未被 kb_index:false 显式排除的卡（台账是事件流，不该混进"这条知识是什么"）。
        .filter(|c| !c.kb_excluded)
        // 取代链（G）：**已被取代的卡默认不进检索面** —— 外部证据：朴素 RAG 有 15~40% 的概率
        // 把已被取代的旧值当现行值端出来（MemStrata）。这里用人工登记的指针把它压到 0。
        // 注意：不删卡、不隐藏 —— kb stats 单列条数，检索侧另行上报被滤条数。
        .filter(|c| !c.is_superseded())
        .filter(|c| level.map(|l| c.level == l).unwrap_or(true))
        .filter(|c| tag.map(|t| c.tags.iter().any(|x| x == t)).unwrap_or(true))
        .collect();
    // 🔴 2026-10-08 review KB-2：样板行**不进检索面**（原先只排除出 snippet）。
    // 放在 docs 之前算 —— 它不依赖 docs，只是"同一行在多数卡里逐字重复"。
    let skip = template_lines(cards);
    let docs: Vec<Vec<String>> = pool
        .iter()
        .map(|c| tokenize(&card_text(c, &skip)))
        .collect();
    let n = docs.len() as f64;
    if n == 0.0 {
        return Vec::new();
    }
    let avgdl = docs.iter().map(|d| d.len() as f64).sum::<f64>() / n;
    let mut df: HashMap<&str, i64> = HashMap::new();
    for d in &docs {
        let uniq: HashSet<&str> = d.iter().map(|s| s.as_str()).collect();
        for t in uniq {
            if q_tokens.contains(t) {
                *df.entry(t).or_insert(0) += 1;
            }
        }
    }
    let snips = snip_tokens(query);
    let mut hits: Vec<Hit> = Vec::new();
    for (i, d) in docs.iter().enumerate() {
        let dl = d.len() as f64;
        let mut tf: HashMap<&str, f64> = HashMap::new();
        for t in d {
            if q_tokens.contains(t.as_str()) {
                *tf.entry(t.as_str()).or_insert(0.0) += 1.0;
            }
        }
        let mut score = 0.0;
        for (t, f) in &tf {
            let nq = *df.get(t).unwrap_or(&0) as f64;
            let idf = (1.0 + (n - nq + 0.5) / (nq + 0.5)).ln();
            score +=
                idf * (f * (BM25_K1 + 1.0)) / (f + BM25_K1 * (1.0 - BM25_B + BM25_B * dl / avgdl));
        }
        if score <= 0.0 {
            continue;
        }
        let c = pool[i];
        hits.push(Hit {
            rel: c.rel.clone(),
            id: c.id.clone(),
            title: c.title.clone(),
            level: c.level.clone(),
            score,
            tags: c.tags.clone(),
            source: c.source_display(),
            review_by: c.review_by.clone(),
            valid_to: c.valid_to.clone(),
            signed: c.is_signed(),
            snippet: make_snippet(&c.body, &snips, 80, &skip),
        });
    }
    hits.sort_by(|a, b| {
        b.score
            .partial_cmp(&a.score)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    // 多样性：同一「系列」最多 MAX_PER_TITLE_SERIES 条。
    // ⚠️ 必须在 **truncate 之前**做 —— 先截断再过滤等于没做（前面的全是同系列）。
    let mut per_series: HashMap<String, usize> = HashMap::new();
    let mut picked: Vec<Hit> = Vec::new();
    let mut overflow: Vec<Hit> = Vec::new();
    for h in hits {
        let key = title_series(&h.title).to_string();
        let c = per_series.entry(key).or_insert(0);
        if *c >= MAX_PER_TITLE_SERIES {
            overflow.push(h); // 被压到后面的同系列近重复
            continue;
        }
        *c += 1;
        picked.push(h);
    }
    // ⚠️ 由此返回的列表**不是全局按分数单调**的：先给多样化的前段、再给余下。
    // 回填：多样性是**排序偏好**不是硬过滤 —— 不足 limit 条时把压下去的补回来。
    // 为什么不做成"过滤掉就不再返回"：那会让「库里只有一个系列」的查询只返回 2 条，
    // 等于用"更多样"换来"更少结果"，是拿召回换观感。
    picked.extend(overflow);
    picked.truncate(limit);
    picked
}

fn make_snippet(body: &str, needles: &[String], span: usize, skip: &HashSet<String>) -> String {
    // ⚠️ 跳过样板行：卡的免责声明/抽取说明在**每张卡里一字不差**，
    // 命中它们的词会让 snippet 显示一整段模板而非正文（2026-10-06 实测：
    // 查「市场情绪」时 snippet 显示的是「…只有引用权，不构成买卖理由（设计方案 DEC-2）。」）。
    let flat: Vec<char> = body
        .lines()
        .map(|l| l.trim())
        .filter(|l| {
            !l.is_empty() && !l.starts_with('#') && !l.starts_with('|') && !skip.contains(*l)
        })
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .collect();
    if flat.is_empty() {
        return String::new();
    }
    let mut pos: Option<usize> = None;
    'outer: for nd in needles {
        let nc: Vec<char> = nd.chars().collect();
        if nc.is_empty() || flat.len() < nc.len() {
            continue;
        }
        for i in 0..=(flat.len() - nc.len()) {
            if flat[i..i + nc.len()] == nc[..] {
                pos = Some(i);
                break 'outer;
            }
        }
    }
    let p = pos.unwrap_or(0);
    let s = p.saturating_sub(span);
    let e = (p + span).min(flat.len());
    let mut o: String = flat[s..e].iter().collect();
    if s > 0 {
        o = format!("…{o}");
    }
    if e < flat.len() {
        o.push('…');
    }
    o
}

// ---------------------------------------------------------------- 数据层

fn open_biz() -> Result<Connection, Box<dyn std::error::Error>> {
    let conn = Connection::open_in_memory()?;
    harden(&conn)?;
    conn.execute("SET threads = 4", [])?;
    conn.execute("SET memory_limit = '4GB'", [])?;
    conn.execute("SET temp_directory = 'E:/A-data/_tmp/duck_spill'", [])?;
    lake_attach(&conn, "biz", "biz", true)?;
    conn.execute("USE biz", [])?;
    Ok(conn)
}

fn q_f64(conn: &Connection, sql: &str, p: &[&dyn duckdb::ToSql]) -> Option<f64> {
    conn.query_row(sql, p, |r| r.get::<_, Option<f64>>(0))
        .ok()
        .flatten()
}

fn q_i64(conn: &Connection, sql: &str, p: &[&dyn duckdb::ToSql]) -> Option<i64> {
    conn.query_row(sql, p, |r| r.get::<_, Option<i64>>(0))
        .ok()
        .flatten()
}

#[derive(Debug, Clone)]
struct Bar {
    date: String,
    close: f64,
    vol: f64,
    fac: f64,
}

fn load_bars(conn: &Connection, code: &str) -> Result<Vec<Bar>, String> {
    // 🔴 2026-10-06 实测：两张表的 trade_date **类型与格式都不同** ——
    // day_adj.trade_date 是 DATE（'2026-09-30'），raw_adj_factor.trade_date 是 VARCHAR（'20260930'）。
    // 直接写 f.trade_date = d.trade_date 会让 DuckDB 把配对的 VARCHAR 往 DATE 转，
    // 报 invalid date field format: "20090105"（已实测炸过）。
    // 修法：**只把小的那一侧（目标标的的 ~4000 行）归一成 'YYYYMMDD' 字符串**再比 ——
    // 既避开全表 CAST（亿级行不可接受），也不影响 day_adj 走 ts_code 索引 + DATE 过滤。
    let sql = "SELECT CAST(d.trade_date AS VARCHAR) AS d_date, d.close, d.vol, COALESCE(f.adj_factor, 1.0) \
               FROM day_adj d LEFT JOIN raw_adj_factor f \
                 ON f.ts_code = d.ts_code \
                AND f.trade_date = strftime(d.trade_date, '%Y%m%d') \
               WHERE d.ts_code = ? ORDER BY d.trade_date";
    let mut st = conn.prepare(sql).map_err(|e| e.to_string())?;
    let rows = st
        .query_map([code], |r| {
            Ok(Bar {
                date: r.get(0)?,
                close: r.get(1)?,
                vol: r.get(2)?,
                fac: r.get(3)?,
            })
        })
        .map_err(|e| e.to_string())?;
    let mut v = Vec::new();
    for x in rows {
        v.push(x.map_err(|e| e.to_string())?);
    }
    Ok(v)
}

fn pct_rank(sorted: &[f64], v: f64) -> f64 {
    if sorted.is_empty() {
        return f64::NAN;
    }
    sorted.iter().filter(|x| **x <= v).count() as f64 / sorted.len() as f64
}

#[derive(Debug, Default, Clone)]
struct MarketCtx {
    as_of: String,
    raw_close: f64,
    ret_5: f64,
    ret_20: f64,
    ret_60: f64,
    vol60: f64,
    vol60_rank: f64,
    dd250: f64,
    rsi6: f64,
    ma20: f64,
    ma60: f64,
    close_vs_ma20: f64,
    vol_ratio: f64,
    breadth_up: f64,
    breadth_rows: i64,
    universe_n: i64,
}

/// 60 日年化实现波动率（样本标准差 × sqrt(244)）。独立成函数而非闭包：闭包会被
/// clippy::redundant_closure_call 抓（2026-10-06 实测），且公式独立后便于将来单测对拍。
fn vol60_annual(rets: &[f64], end: usize) -> f64 {
    if end < 60 || rets.len() < end {
        return f64::NAN;
    }
    let s = &rets[end - 60..end];
    let mu = s.iter().sum::<f64>() / 60.0;
    let var = s.iter().map(|x| (x - mu).powi(2)).sum::<f64>() / 59.0;
    var.sqrt() * 244.0f64.sqrt()
}

/// 市场状态快照。asof = Some(d) 时**一切窗口都截至 d**（--asof 回看用，禁止前视）。
fn market_ctx(conn: &Connection, code: &str, bars: &[Bar], asof: Option<&str>) -> MarketCtx {
    let mut m = MarketCtx::default();
    let n = bars.len();
    if n < 70 {
        return m;
    }
    m.as_of = bars[n - 1].date.clone();
    m.raw_close = bars[n - 1].close
        / if bars[n - 1].fac > 0.0 {
            bars[n - 1].fac
        } else {
            1.0
        };
    let px: Vec<f64> = bars.iter().map(|b| b.close).collect();
    let last = px[n - 1];
    let ret = |k: usize| -> f64 {
        if n > k && px[n - 1 - k] > 0.0 {
            last / px[n - 1 - k] - 1.0
        } else {
            f64::NAN
        }
    };
    m.ret_5 = ret(5);
    m.ret_20 = ret(20);
    m.ret_60 = ret(60);
    let ma = |k: usize| -> f64 {
        if n < k {
            f64::NAN
        } else {
            px[n - k..].iter().sum::<f64>() / k as f64
        }
    };
    m.ma20 = ma(20);
    m.ma60 = ma(60);
    if m.ma20.is_finite() && m.ma20 > 0.0 {
        m.close_vs_ma20 = last / m.ma20 - 1.0;
    }
    let w = 250.min(n);
    let hi = px[n - w..].iter().cloned().fold(f64::MIN, f64::max);
    if hi > 0.0 {
        m.dd250 = last / hi - 1.0;
    }
    let rets: Vec<f64> = (1..n)
        .map(|i| {
            if px[i - 1] > 0.0 {
                px[i] / px[i - 1] - 1.0
            } else {
                0.0
            }
        })
        .collect();
    m.vol60 = vol60_annual(&rets, rets.len());
    let start = rets.len().saturating_sub(180);
    let mut hist: Vec<f64> = (start..rets.len())
        .map(|e| vol60_annual(&rets, e))
        .filter(|x| x.is_finite())
        .collect();
    hist.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    if m.vol60.is_finite() && !hist.is_empty() {
        m.vol60_rank = pct_rank(&hist, m.vol60);
    }
    // RSI_6（Wilder 平滑，与 ind 库同口径）
    if n > 20 {
        let mut up = 0.0f64;
        let mut dn = 0.0f64;
        for i in 1..=6 {
            let d = px[n - i] - px[n - i - 1];
            if d > 0.0 { up += d } else { dn -= d }
        }
        let (mut au, mut ad) = (up / 6.0, dn / 6.0);
        for i in 7..=14 {
            let d = px[n - i] - px[n - i - 1];
            au = (au * 5.0 + d.max(0.0)) / 6.0;
            ad = (ad * 5.0 + (-d).min(0.0).abs()) / 6.0;
        }
        m.rsi6 = if au + ad > 0.0 {
            100.0 * au / (au + ad)
        } else {
            50.0
        };
    }
    let v: Vec<f64> = bars.iter().map(|b| b.vol).collect();
    if n >= 60 {
        let a5 = v[n - 5..].iter().sum::<f64>() / 5.0;
        let a60 = v[n - 60..].iter().sum::<f64>() / 60.0;
        if a60 > 0.0 {
            m.vol_ratio = a5 / a60;
        }
    }
    // 交易日历（市场级）：取全市场最近 11 个**交易日**。
    // 🔴 2026-10-06 实测：原实现拿「**该标的**最后 11 根 bar 的日期」当窗口，
    // 遇到停牌/退市壳（实测 5,839 只里 **630 只**最后一根 bar 早于市场最新日，
    // 最老的停在 2009-05-05）就会：① 把几个月前的宽度当今天；② 标的自身滞后无人报。
    // 现改为市场级日历 —— 宽度回答的是市场怎么样，必须用市场日历。
    // --asof 回看：日历上界必须跟着基准日走（否则拿"今天"的 11 天窗口去切历史基准日 = 前视）
    let cal = match asof {
        Some(a) => market_calendar_upto(conn, a, 11),
        None => market_calendar(conn, 11),
    };
    let dates: Vec<String> = match cal {
        Some(v) if v.len() >= 3 => v,
        // fail-closed：拿不到市场日历就沿用标的自身日期并显式告警，绝不静默。
        _ => {
            out("WARN: 取不到市场交易日历 → 宽度回退用标的自身日期，可信度下降");
            bars[n.saturating_sub(11)..]
                .iter()
                .map(|b| b.date.clone())
                .collect()
        }
    };
    let placeholders = vec!["?"; dates.len()].join(",");
    let params: Vec<&dyn duckdb::ToSql> = dates.iter().map(|d| d as &dyn duckdb::ToSql).collect();
    // 🔴 2026-10-06 实测修正（本条是真 bug，不是风格问题）：旧实现把窗口内**所有日子**
    // 一起平均了（实测 11 日均值 0.508），而“当日市场宽度”必须只取基准日**那一天**
    // （实测 2026-09-30 = 0.450）。差 5.8pp 会被读成“市场偏暖”，直接影响仓位判断。
    // 静默错数在本项目是重罪（AGENTS.md 已知陷阱：报错被吞 = 指标永远正常）。
    // 故基准日作为最后一个参数显式传入，并在 WHERE 里切分。
    let mut params_with_asof: Vec<&dyn duckdb::ToSql> = params.clone();
    let asof_ref: &dyn duckdb::ToSql = &m.as_of;
    params_with_asof.push(asof_ref);
    m.breadth_up = q_f64(
        conn,
        &format!(
            "SELECT avg(CASE WHEN close > prev THEN 1.0 ELSE 0.0 END) FROM ( \
               SELECT trade_date, close, lag(close) OVER (PARTITION BY ts_code ORDER BY trade_date) AS prev \
               FROM day_adj WHERE CAST(trade_date AS VARCHAR) IN ({placeholders})) \
             WHERE prev IS NOT NULL AND CAST(trade_date AS VARCHAR) = ?"
        ),
        &params_with_asof,
    )
    .unwrap_or(f64::NAN);
    m.breadth_rows = q_i64(
        conn,
        &format!(
            "SELECT count(*) FROM (SELECT trade_date, close, lag(close) OVER (PARTITION BY ts_code ORDER BY trade_date) AS prev \
             FROM day_adj WHERE CAST(trade_date AS VARCHAR) IN ({placeholders})) \
             WHERE prev IS NOT NULL AND CAST(trade_date AS VARCHAR) = ?"
        ),
        &params_with_asof,
    )
    .unwrap_or(0);
    m.universe_n = q_i64(
        conn,
        "SELECT count(DISTINCT ts_code) FROM day_adj WHERE CAST(trade_date AS VARCHAR) = ?",
        &[&m.as_of],
    )
    .unwrap_or(0);
    let _ = code;
    m
}

// ---------------------------------------------------------------- 事件基率（DEC-1）

#[derive(Debug, Clone, Copy, PartialEq)]
enum Pattern {
    Oversold,
    Breakout,
    VolExtreme,
}

impl Pattern {
    fn key(&self) -> &'static str {
        match self {
            Pattern::Oversold => "A1_超跌",
            Pattern::Breakout => "A2_放量突破",
            Pattern::VolExtreme => "A3_波动率极端",
        }
    }
    fn label(&self) -> &'static str {
        match self {
            Pattern::Oversold => "距250日高点回撤<=-20% 且 RSI6<30",
            Pattern::Breakout => "收盘>=60日新高 且 量比(5/60)>1.5",
            // 🔴 2026-10-06 实测修正：原写 45%，而 A 股高波动期大量标的年化波动率都在 45% 以上
            // —— 实测命中 829 万条，"极端"二字名不副实，基率退化成全样本均值。
            // 收紧到 75%：这才是真正罕见的状态（对照：000001.SZ 当前 15.6%）。
            Pattern::VolExtreme => "60日年化波动率>=75%（极端状态，非普通高波动）",
        }
    }
}

#[derive(Debug, Clone)]
struct BrRow {
    horizon: usize,
    n: i64,
    hit: f64,
    mean: f64,
    median: f64,
    // 分位数（2026-10-06 加）：实测 D+20 的 best=+597% / worst=-96%，均值被极值主导，
    // 单看均值会把「少数暴涨」误读成「普遍上涨」。
    p10: f64,
    p25: f64,
    p75: f64,
    p90: f64,
    worst: f64,
    best: f64,
}

/// 分部稳定性（D6）：同一形态在**前半段 / 后半段**各自相对基准的胜率增量。
///
/// 为什么需要它：整段算出来的 +4pp 增量，可能只是某一段行情的产物。
/// 判据：两段增量**同号**才算「同向」；反号即标「不稳定」（但不隐藏数字，照报）。
#[derive(Debug, Clone)]
struct Stability {
    horizon: usize,
    n_a: i64,
    n_b: i64,
    edge_a_pp: f64,
    edge_b_pp: f64,
}

impl Stability {
    fn same_direction(&self) -> bool {
        self.edge_a_pp.is_finite()
            && self.edge_b_pp.is_finite()
            && self.edge_a_pp * self.edge_b_pp > 0.0
    }
}

/// event_study 的完整产出（打包成一个结构体，避免 4 元组满天飞）。
#[derive(Debug, Clone, Default)]
struct BrOut {
    rows: Vec<BrRow>,
    base: Vec<BrRow>,
    stability: Vec<Stability>,
    n_slices: i64,
}
fn decide_pattern(m: &MarketCtx) -> Option<Pattern> {
    if m.dd250 <= -0.20 && m.rsi6 < 30.0 {
        return Some(Pattern::Oversold);
    }
    // 阈值与事件研究用的是同一个数字，改动必须两处同改（见上方实测备注）。
    if m.vol60.is_finite() && m.vol60 >= 0.75 {
        return Some(Pattern::VolExtreme);
    }
    if m.close_vs_ma20 > 0.0 && m.vol_ratio > 1.5 {
        return Some(Pattern::Breakout);
    }
    None
}

/// 前瞻收益（纯函数，**可单测**）。输入 = 该标的 FULL bar 序列 + 每根是否命中。
///
/// 🔴 2026-10-06 口径重做：**收益必须按 bar 位移取，不能按事件序号取**。
///   旧实现只把命中的 bar 收进序列，于是 `events[i + h]` 是「往后第 i+h **次命中**」而不是
///   「第 h 个交易日」。实测后果：两事件最大间隔 **2003 天**，报出的 +1675% / −96% 实为
///   **跨年总涨跌**，均值完全不可信 —— 这是基率此前必须默认关闭的根因。
///   回归测试 `forward_returns_uses_bar_offset_not_event_index` 锁死本契约。
struct FwdReturns {
    per_h: BTreeMap<usize, Vec<f64>>,
    /// 逐事件明细（事件所在 bar 下标, [(horizon, 收益)]）。
    /// 供 **D6 分部稳定性**切分用：只靠 per_h 的聚合值无法知道某个样本属于前半段还是后半段。
    events: Vec<(usize, Vec<(usize, f64)>)>,
    n_events: usize,
}

fn forward_returns(seq: &[(f64, bool)], horizons: &[usize]) -> FwdReturns {
    let mut events: Vec<usize> = Vec::new();
    let mut last: Option<usize> = None;
    for (i, (_, hit)) in seq.iter().enumerate() {
        if !*hit {
            continue;
        }
        let ok = match last {
            None => true,
            Some(l) => i - l >= COOLDOWN_BARS,
        };
        if ok {
            events.push(i);
            last = Some(i);
        }
    }
    let n_events = events.len();
    // 一个标的事件少于 3 次：样本极稀，不参与统计（但 n_events 仍如实上报）。
    if n_events < 3 {
        return FwdReturns {
            per_h: BTreeMap::new(),
            events: Vec::new(),
            n_events,
        };
    }
    let n = seq.len();
    let mut per_h: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
    let mut detail: Vec<(usize, Vec<(usize, f64)>)> = Vec::new();
    for &i in &events {
        let close = seq[i].0;
        if close <= 0.0 {
            continue;
        }
        let mut one: Vec<(usize, f64)> = Vec::new();
        for &h in horizons {
            // 按 **bar 位移**取未来价；序列末尾不足 h 根就丢弃该样本（不猜、不外推）。
            if i + h < n {
                let fwd = seq[i + h].0;
                if fwd > 0.0 {
                    let r = fwd / close - 1.0;
                    per_h.entry(h).or_default().push(r);
                    one.push((h, r));
                }
            }
        }
        detail.push((i, one));
    }
    FwdReturns {
        per_h,
        events: detail,
        n_events,
    }
}
/// 一段标的序列 → 全量 + 前后半段三套前瞻收益（D6 分部稳定性探针）。
///
/// 切法：按**该标的 bar 序列中点**分，事件 bar 下标 < mid 归前半段，否则归后半段。
/// 局限（如实登记）：各标的上市时间不同 ⇒ 前半段的**日历区间在各标的间并不一致**，
/// 故这只是粗糙的稳定性探针，不能替代严格的时间序列检验。
fn apply_sequence(
    seq: &[(f64, bool)],
    horizons: &[usize],
    out_all: &mut BTreeMap<usize, Vec<f64>>,
    out_a: &mut BTreeMap<usize, Vec<f64>>,
    out_b: &mut BTreeMap<usize, Vec<f64>>,
) -> usize {
    let r = forward_returns(seq, horizons);
    for (h, v) in &r.per_h {
        out_all.entry(*h).or_default().extend(v.iter().copied());
    }
    let mid = seq.len() / 2;
    for (idx, hs) in &r.events {
        let dst: &mut BTreeMap<usize, Vec<f64>> = if *idx < mid { out_a } else { out_b };
        for (h, v) in hs {
            dst.entry(*h).or_default().push(*v);
        }
    }
    r.n_events
}

/// 全市场基准的同一套切分（**不施加冷却期** —— 每根 bar 都是独立样本）。
fn apply_baseline_sequence(
    seq: &[f64],
    horizons: &[usize],
    out_all: &mut BTreeMap<usize, Vec<f64>>,
    out_a: &mut BTreeMap<usize, Vec<f64>>,
    out_b: &mut BTreeMap<usize, Vec<f64>>,
) {
    let n = seq.len();
    let mid = n / 2;
    for i in 0..n {
        let close = seq[i];
        if close <= 0.0 {
            continue;
        }
        for h in horizons {
            if i + h < n {
                let fwd = seq[i + h];
                if fwd > 0.0 {
                    let r = fwd / close - 1.0;
                    out_all.entry(*h).or_default().push(r);
                    let dst: &mut BTreeMap<usize, Vec<f64>> = if i < mid { out_a } else { out_b };
                    dst.entry(*h).or_default().push(r);
                }
            }
        }
    }
}
/// 扫全市场近 9 年，计算形态事件的前瞻收益。
///
/// 实现取舍：谓词**下推到 SQL**，到 Rust 侧的只有事件行；前瞻收益在 Rust 里按标的切片计算。
///
/// 2026-10-06 实测修正（一次真实咨询暴露的五个缺陷，逐条留痕）：
///   ① A3 原阈值 45% 不是稀有事件 —— 全市场命中 829 万条，基率退化成全样本均值。
///   ② 形态必须是**切入事件**（onset）而非水平条件：水平条件会在高波动期天天命中。
///   ③ 只用 5 天 onset 窗仍然不够 —— 波动率在阈值附近会**来回穿越**（实测仍余 142 万条）。
///      正解是**冷却期**：同一标的 20 个交易日内只认第一次越线，一段行情只记一次。
///   ④ sd60 原先是**收盘价水平**的标准差（单位是元，量纲错），现改为对数收益标准差 × sqrt(244)。
///   ⑤ USING SAMPLE 是错的工具（且只能紧跟 FROM/WHERE）；正确做法是先 COUNT 事件总数，
///      超限就**拒绝**，不抽样、不静默截断。
fn event_study(conn: &Connection, pat: Pattern, as_of: &str) -> Result<BrOut, String> {
    // 事件级谓词：只判"这个 bar 是否越线"。Rust 侧再按冷却期去重（见下方 dedup）。
    // 理由：DuckDB 不允许把 min() 套在聚合之上（实测 Binder Error: aggregate function calls
    // cannot be nested），故冷却期不在 SQL 里做。
    let pred = match pat {
        // A1 超跌：距 60 日高点 <= -20%，且跌到 20 日线下方 2%
        Pattern::Oversold => "(close / hi60 - 1.0 <= -0.20 AND close < ma20 * 0.98)",
        // A2 放量突破：收盘创 60 日新高且量比(5/60) > 1.5
        Pattern::Breakout => "(close >= hi60 * 0.999 AND v60 > 0 AND v5 / v60 > 1.5)",
        // A3 波动率极端：年化波动率 >= 75%
        Pattern::VolExtreme => "(sd_ret * sqrt(244) >= 0.75)",
    };
    // 公共指标层要点：
    //   · 不能嵌套窗口函数（实测 Binder Error: window function calls cannot be nested），
    //     故第一层 CTE 先算 lag 对数收益，第二层才开窗算 stddev。
    //   · ORDER BY 用 trade_date（DATE），不要用 CAST 成字符串的 d —— d 是 ISO 格式，
    //     字典序虽然也对，但让窗口排序走原生类型更稳、更快。
    let base = "WITH b AS ( \
           SELECT ts_code, CAST(trade_date AS VARCHAR) AS d, close, vol, \
                  ln(close) - ln(lag(close) OVER (PARTITION BY ts_code ORDER BY trade_date)) AS lr, \
                  row_number() OVER (PARTITION BY ts_code ORDER BY trade_date) AS rn \
           FROM day_adj WHERE trade_date >= CAST(? AS DATE) - INTERVAL 9 YEAR \
                          AND trade_date <= CAST(? AS DATE) \
         ), w AS ( \
           SELECT ts_code, d, close, rn, \
                  max(close) OVER w AS hi60, \
                  avg(close) OVER w19 AS ma20, \
                  avg(vol)   OVER w   AS v60, \
                  avg(vol)   OVER w5  AS v5, \
                  stddev_samp(lr) OVER w AS sd_ret \
           FROM b \
           WINDOW w    AS (PARTITION BY ts_code ORDER BY d ROWS BETWEEN 59 PRECEDING AND CURRENT ROW), \
                  w19  AS (PARTITION BY ts_code ORDER BY d ROWS BETWEEN 19 PRECEDING AND CURRENT ROW), \
                  w5   AS (PARTITION BY ts_code ORDER BY d ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) \
         )";
    let count_sql = format!("{base} SELECT count(*) FROM w WHERE rn >= 260 AND {pred}");
    // 两个占位符都是 as_of：下界（近 9 年）与**上界**（基准日）——
    // 上界是 --asof 回看时的防前视闸门；缺省时 as_of = 数据最新日，逐位等价于旧行为。
    let n_hits: i64 = conn
        .query_row(&count_sql, [as_of, as_of], |r| r.get(0))
        .map_err(|e| format!("事件计数失败：{e}"))?;
    // 粗筛（未去重）：命中数离谱到 MAX_EVENT_ROWS 的 20 倍以上，说明这是**水平条件**
    // 而非事件（例如 A3 原阈值 45% 命中 829 万条）。20 倍约等于冷却期能压缩的上限。
    // 去重后的真实事件数在下方再判一次（post 守卫）——那才是正确尺度：
    // 实测 A3 未去重 143 万、去重后约 7 万：影响面广但仍是事件，不该被一刀拒掉。
    if n_hits > MAX_EVENT_ROWS * 20 {
        return Err(format!(
            "形态未去重命中 {n_hits} 次，远超上限 {MAX_EVENT_ROWS}。该条件不是稀有事件，\
             用它算基率等于在算全样本均值；请收紧形态定义或改变切分方式。"
        ));
    }
    let sql = format!(
        "{base} SELECT ts_code, d, close, {pred} AS hit FROM w WHERE rn >= 260 ORDER BY ts_code, d"
    );
    let mut st = conn.prepare(&sql).map_err(|e| e.to_string())?;
    let rows = st
        .query_map([as_of, as_of], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, f64>(2)?,
                r.get::<_, bool>(3)?,
            ))
        })
        .map_err(|e| e.to_string())?;

    let horizons = [1usize, 5, 20];
    let mut out_h: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
    let n_events_dedup: std::cell::Cell<i64> = std::cell::Cell::new(0);
    // 一段**全量 bar 序列** + 每根 bar 是否命中 → 前瞻收益（全量 + 前后半段）。
    //
    // 🔴 2026-10-06 口径重做（这是基率此前必须默认关闭的根因）：
    //   旧实现只把**命中的 bar** 收进 seq，于是 events[i + h] 是「往后第 i+h **次命中**」，
    //   不是「第 h 个交易日」。实测后果：两事件最大间隔达 **2003 天**（600350.SH
    //   2021-02-09 → 2026-08-05），报出的 +1675% / −96% 实为**跨年总涨跌**，均值不可信。
    //   现在 seq 是该标的连续 bar，收益一律取 seq[i + h]（i 是事件所在 bar 的下标）。
    let mut half_a: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
    let mut half_b: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
    let mut cur = String::new();
    let mut seq: Vec<(f64, bool)> = Vec::new();
    for row in rows {
        let (code, close, hit) = row.map_err(|e| e.to_string())?;
        if code != cur {
            if !cur.is_empty() {
                let n = apply_sequence(&seq, &horizons, &mut out_h, &mut half_a, &mut half_b);
                n_events_dedup.set(n_events_dedup.get() + n as i64);
                seq.clear();
            }
            cur = code;
        }
        seq.push((close, hit));
    }
    if !cur.is_empty() {
        let n = apply_sequence(&seq, &horizons, &mut out_h, &mut half_a, &mut half_b);
        n_events_dedup.set(n_events_dedup.get() + n as i64);
    }
    // 全市场基准（2026-10-06 加）：**没有它，基率数字不可解读**。
    //
    // 为什么必须要有：A1 修完口径后实测命中率 51.8%、中位 +0.16% —— 看着接近随机。
    // 但同期市场本身可能是上涨的 ⇒ 不知道「随便买」的命中率是多少，就无法判断形态有没有增量。
    // 这条基准的同口径定义：**同一时间窗、同一标的域、同样按 bar 位移取未来价**，
    // 只是不施加形态谓词（即所有 rn>=260 的 bar 都算「事件」）。
    let base_sql = format!(
        "{base} SELECT ts_code, close, true AS hit FROM w WHERE rn >= 260 ORDER BY ts_code, d"
    );
    let mut st2 = conn.prepare(&base_sql).map_err(|e| e.to_string())?;
    let rows2 = st2
        .query_map([as_of, as_of], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, f64>(1)?))
        })
        .map_err(|e| e.to_string())?;
    // 基准**不施加冷却期**（每一根 bar 都是一个独立样本）—— 这才是「随便买」的真实口径。
    let mut base_h: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
    let mut base_a: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
    let mut base_b: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
    let mut cur2 = String::new();
    let mut seq2: Vec<f64> = Vec::new();
    for row in rows2 {
        let (code, close) = row.map_err(|e| e.to_string())?;
        if code != cur2 {
            if !cur2.is_empty() {
                apply_baseline_sequence(&seq2, &horizons, &mut base_h, &mut base_a, &mut base_b);
                seq2.clear();
            }
            cur2 = code;
        }
        seq2.push(close);
    }
    if !cur2.is_empty() {
        apply_baseline_sequence(&seq2, &horizons, &mut base_h, &mut base_a, &mut base_b);
    }
    // 去重后守卫：这才是判「形态是否够稀有」的正确尺度（实测 A3 未去重 143 万、去重后约 7 万）。
    let n_dedup = n_events_dedup.get();
    if n_dedup > MAX_EVENT_ROWS {
        return Err(format!(
            "去重后事件 {n_dedup} 次仍超过上限 {MAX_EVENT_ROWS}：形态过宽，基率将与全样本均值
             无异。请收紧阈值或换切分方式。"
        ));
    }
    let res: Vec<BrRow> = horizons
        .iter()
        .map(|h| br_summarize(out_h.remove(h).unwrap_or_default(), *h))
        .collect();
    let base_rows: Vec<BrRow> = horizons
        .iter()
        .map(|h| br_summarize(base_h.remove(h).unwrap_or_default(), *h))
        .collect();
    // D6 分部稳定性：每段各自「形态胜率 − 基准胜率」，单位 pp。
    let stability: Vec<Stability> = horizons
        .iter()
        .map(|h| {
            let pa = br_summarize(half_a.remove(h).unwrap_or_default(), *h);
            let pb = br_summarize(half_b.remove(h).unwrap_or_default(), *h);
            let ba = br_summarize(base_a.remove(h).unwrap_or_default(), *h);
            let bb = br_summarize(base_b.remove(h).unwrap_or_default(), *h);
            Stability {
                horizon: *h,
                n_a: pa.n,
                n_b: pb.n,
                edge_a_pp: (pa.hit - ba.hit) * 100.0,
                edge_b_pp: (pb.hit - bb.hit) * 100.0,
            }
        })
        .collect();
    Ok(BrOut {
        rows: res,
        base: base_rows,
        stability,
        n_slices: horizons.len() as i64,
    })
}

/// 分位数（最近秩法）。空向量返回 NaN。
fn quantile_sorted(v: &[f64], q: f64) -> f64 {
    if v.is_empty() {
        return f64::NAN;
    }
    let idx = ((v.len() as f64 - 1.0) * q).round() as usize;
    v[idx.min(v.len() - 1)]
}

/// 一组前瞻收益 → 统计行（形态与全市场基准**共用**，保证两侧口径逐位一致）。
fn br_summarize(mut v: Vec<f64>, h: usize) -> BrRow {
    v.retain(|x| x.is_finite());
    if v.is_empty() {
        return BrRow {
            horizon: h,
            n: 0,
            hit: f64::NAN,
            mean: f64::NAN,
            median: f64::NAN,
            p10: f64::NAN,
            p25: f64::NAN,
            p75: f64::NAN,
            p90: f64::NAN,
            worst: f64::NAN,
            best: f64::NAN,
        };
    }
    let n = v.len();
    let mean = v.iter().sum::<f64>() / n as f64;
    let hitr = v.iter().filter(|x| **x > 0.0).count() as f64 / n as f64;
    v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    BrRow {
        horizon: h,
        n: n as i64,
        hit: hitr,
        mean,
        median: v[n / 2],
        p10: quantile_sorted(&v, 0.10),
        p25: quantile_sorted(&v, 0.25),
        p75: quantile_sorted(&v, 0.75),
        p90: quantile_sorted(&v, 0.90),
        worst: v[0],
        best: v[n - 1],
    }
}

// ---------------------------------------------------------------- 底线集（DEC-4）

struct RuleHit {
    id: String,
    title: String,
    signed: bool,
    passed: bool,
    detail: String,
}

fn check_baseline(a: &AdviseArgs, m: &MarketCtx, fresh: (bool, String)) -> Vec<RuleHit> {
    let (fresh_ok, fresh_detail) = fresh;
    vec![
        RuleHit {
            id: "BASE-01".into(),
            title: "必须给出止损位（无止损不许下单）".into(),
            signed: false,
            // 🔴 2026-10-06 实测修正：旧实现只判“有没有给 --stop”，于是 --stop 1400
            // （现价 11.57）也能通过 —— 参数填反方向不会被抓。现在按方向判位置：
            // 做多必须止损**低于**现价、做空必须**高于**现价，拿不到现价一律 fail-closed。
            // 这是本工具的第一道闸门，宁可误拒也不许放过反方向的止损。
            // 🔴 watch **不适用**本条款（2026-10-06 批量模式端到端实测发现）：
            // 本条款的名字就是「无止损不许**下单**」，而 watch 的定义是「不打算下单」——
            // 对不打算下的单要求止损位是类别错误，实测会把 watch 信号判成「触及底线集」而 rc=1。
            // ⚠️ 这不是给 watch 开后门：watch 的 verdict 本来就是 insufficient（不给方向性建议），
            // 拿不到任何放行；且 kb review 的命中率统计早已把 watch 单列排除。
            passed: match (a.stop, a.dir.as_str(), m.raw_close > 0.0) {
                (Some(s), "long", true) => s < m.raw_close,
                (Some(s), "short", true) => s > m.raw_close,
                (Some(_), _, false) => false,
                (Some(_), _, _) => true,
                (_, "watch", _) => true,
                (None, _, _) => false,
            },
            detail: if a.dir == "watch" {
                // 不能只写「通过」—— 那会被读成「止损合格」。必须写明是本条款不适用。
                "watch（不打算下单）⇒ 止损条款不适用，**不是**「止损合格」".to_string()
            } else {
                match a.stop {
                    Some(s) if m.raw_close > 0.0 => {
                        let pct = (s / m.raw_close - 1.0) * 100.0;
                        let side_ok = match a.dir.as_str() {
                            "long" => s < m.raw_close,
                            "short" => s > m.raw_close,
                            _ => true,
                        };
                        if side_ok {
                            format!("止损 {s:.2}（距现价 {pct:+.2}%）")
                        } else {
                            format!(
                                "止损 {s:.2} 在现价 {:.2} 的{}侧 —— 与 --dir {} 相反，判不通过",
                                m.raw_close,
                                if s > m.raw_close { "上" } else { "下" },
                                a.dir
                            )
                        }
                    }
                    Some(s) => format!("止损 {s:.2}（现价未知，无法判方向）"),
                    None => "未提供 --stop".to_string(),
                }
            },
        },
        // 🔴 2026-10-06 实测修正（第二处）：旧判据只问有没有基准交易日，
        // 于是**停牌/退市壳**（实测 300344.SZ 最后一根 bar 停在 2026-04-21、价 0.25）
        // 也能拿到一份看起来正常的建议。现改为**标的级新鲜度闸门**：
        // 标的最后一根 bar 必须落在市场最近 5 个交易日内，否则拒（fail-closed）。
        RuleHit {
            id: "BASE-02".into(),
            title: "数据必须新鲜（标的滞后于市场即不评估）".into(),
            signed: false,
            passed: fresh_ok,
            detail: fresh_detail.clone(),
        },
        RuleHit {
            id: "BASE-03".into(),
            title: "单笔计划亏损不得超过可承受区间（V0 无资金账户 → 只提示不裁决）".into(),
            signed: false,
            passed: true,
            detail: "V0 无持仓/资金输入 → 不裁决仓位，只提示".into(),
        },
    ]
}

// ---------------------------------------------------------------- CLI

#[derive(Default)]
struct AdviseArgs {
    code: String,
    dir: String,
    reason: String,
    price: Option<f64>,
    stop: Option<f64>,
    hold_days: Option<i64>,
    asof: Option<String>,
    vault: String,
    json: bool,
    /// 是否启用事件基率。**默认关闭**（2026-10-06 实测口径错误，见 cmd_advise 内注释）。
    with_baserate: bool,
}

fn resolve_vault(args: &[String]) -> String {
    let mut i = 0;
    while i < args.len() {
        if args[i] == "--vault"
            && let Some(v) = args.get(i + 1)
        {
            return v.clone();
        }
        i += 1;
    }
    std::env::var(VAULT_ENV).unwrap_or_else(|_| DEFAULT_VAULT.to_string())
}

fn round3(v: f64) -> Value {
    if v.is_finite() {
        json!((v * 1000.0).round() / 1000.0)
    } else {
        Value::Null
    }
}

fn round4(v: f64) -> Value {
    if v.is_finite() {
        json!((v * 10000.0).round() / 10000.0)
    } else {
        Value::Null
    }
}

fn cmd_search(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let as_json = args.iter().any(|a| a == "--json");
    let mut query = String::new();
    let mut limit = 8usize;
    let mut level: Option<String> = None;
    let mut tag: Option<String> = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--json" => i += 1,
            "--limit" => {
                limit = take_val(args, i + 1, "--limit")?
                    .parse()
                    .map_err(|_| "bad_args: --limit 非数字")?;
                i += 2;
            }
            "--level" => {
                level = Some(take_val(args, i + 1, "--level")?);
                i += 2;
            }
            "--tag" => {
                tag = Some(take_val(args, i + 1, "--tag")?);
                i += 2;
            }
            "--vault" => i += 2,
            other if other.starts_with("--") => {
                return Err(format!("bad_args: kb search 未知参数 {other}").into());
            }
            other => {
                if !query.is_empty() {
                    query.push(' ');
                }
                query.push_str(other);
                i += 1;
            }
        }
    }
    if query.trim().is_empty() {
        return Err("bad_args: kb search 需要查询词（可多段自由文本）".into());
    }
    let root = PathBuf::from(resolve_vault(args));
    let scan = scan_cards(&root);
    for w in &scan.warnings {
        out(&format!("WARN: {w}"));
    }
    let cards = &scan.cards;
    let hits = search(cards, &query, limit, level.as_deref(), tag.as_deref());
    // 保质期参照日 = 今天（kb search 没有 --asof；回测路径在 kb advise 里按基准日算）。
    let ref_date = fmt_date(now_unix());
    // 取代链（G）：已被取代的卡不进检索面 —— 但**必须报出条数**（静默少给 = 骗人）。
    let n_superseded = cards.iter().filter(|c| c.is_superseded()).count();
    if as_json {
        let arr: Vec<Value> = hits
            .iter()
            .map(|h| {
                json!({
                    "id": h.id, "title": h.title, "level": h.level,
                    "score": (h.score * 1000.0).round() / 1000.0,
                    "path": format!("{}/{}", root.to_string_lossy().replace('\\', "/"), h.rel),
                    "tags": h.tags, "source": h.source, "signed": h.signed,
                    "review_by": h.review_by, "snippet": h.snippet,
                    // 保质期余量（天）：负 = 已过期。None = 无保质期。参照日 = " + ref + "
                    "shelf_life_days": shelf_life_days(&h.review_by, &ref_date),
                    "expired": shelf_life_days(&h.review_by, &ref_date).map(|d| d < 0),
                })
            })
            .collect();
        let payload = json!({
            "ok": true,
            "vault": root.to_string_lossy(), "query": query,
            // 与 kb stats 同语义：n_cards = 纳入检索的张数（排除项另立字段）
            "n_cards": scan.n_indexed(), "n_cards_total": cards.len(),
            "n_hits": arr.len(), "hits": arr,
            "n_excluded": scan.n_excluded(), "n_parse_failed": scan.n_failed,
            // 取代链：被滤掉的条数（不是「库里没有」，是「已被取代」）。
            "n_superseded_filtered": n_superseded,
        });
        println!("{}", emit::ok("kb search", &payload));
        return Ok(());
    }
    out(&format!(
        "知识库：{}\n卡片 {} 张｜查询「{}」命中 {} 条\n",
        root.display(),
        cards.len(),
        query,
        hits.len()
    ));
    if hits.is_empty() {
        out("（无命中。若确认该知识不在库中 → 这是「证据不足」，不要在无依据时给结论。）");
        return Ok(());
    }
    out(&format!(
        "{} {} {} {} {}",
        pad_r("ID", 14),
        pad_r("级", 6),
        pad_l("分", 7),
        pad_r("标题", 36),
        "来源"
    ));
    for h in &hits {
        let mut lv = h.level.clone();
        if h.level == "decide" && !h.signed {
            lv.push('*');
        }
        out(&format!(
            "{} {} {} {} {}",
            pad_r(&trunc(&h.id, 14), 14),
            pad_r(&lv, 6),
            pad_l(&format!("{:.2}", h.score), 7),
            pad_r(&trunc(&h.title, 36), 36),
            trunc(&h.source, 60)
        ));
        // 保质期标记另起一行 —— 塞进表格会挤爆显示宽度（硬性约定 3）。
        let sl = shelf_life_label(shelf_life_days(&h.review_by, &ref_date));
        if !sl.is_empty() {
            out(&format!("      ⏳ {sl}"));
        }
        if !h.snippet.is_empty() {
            out(&format!("      └ {}", trunc(&h.snippet, 100)));
        }
    }
    out("\n注：级=decide* 表示该纪律卡**未签字**（DEC-4），只有引用权、不构成约束。");
    if n_superseded > 0 {
        out(&format!(
            "注：另有 {n_superseded} 张卡**已被取代**（superseded_by 非空），按取代链约定不进检索面；"
        ));
        out("    它们仍在库里（不删卡），要看用 `kb stats` 的取代链段。");
    }
    if scan.n_excluded() > 0 {
        out(&format!(
            "注：另有 {} 张 kb_index:false（建议台账等事件流）**已显式排除**出检索面，未参与本次检索。",
            scan.n_excluded()
        ));
    }
    Ok(())
}

/// 旗标白名单 + 取值旗标必须有值（2026-10-08 review XD-02）。
///
/// 修复前 `kb stats` / `kb self-check` 没有任何 `starts_with("--")` 分支：未知参数静默忽略
/// （`kb stats --bogus` rc=0），**`--vault` 拼错或缺值也静默回落默认 vault 照常出数**
/// （`kb stats --vualt C:\nope` rc=0）⇒ "指错库也可能报绿"，与同批 alpha 子命令的 fail-fast 相反。
/// 对照 `kb search/find/review/log` 与 alpha 全部子命令都是 rc=2。
fn check_kb_flags(
    sub: &str,
    args: &[String],
    known: &[&str],
    valued: &[&str],
) -> Result<(), Box<dyn std::error::Error>> {
    let mut i = 0usize;
    while i < args.len() {
        let a = args[i].as_str();
        if a.starts_with("--") {
            if !known.contains(&a) {
                return Err(format!("bad_args: kb {sub} 未知参数 '{a}'").into());
            }
            if valued.contains(&a) {
                let has_val = args
                    .get(i + 1)
                    .map(|v| !v.starts_with("--"))
                    .unwrap_or(false);
                if !has_val {
                    return Err(format!("bad_args: kb {sub} 的 '{a}' 缺值").into());
                }
                i += 1;
            }
        }
        i += 1;
    }
    Ok(())
}

fn cmd_stats(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    check_kb_flags("stats", args, &["--json", "--vault"], &["--vault"])?;
    let as_json = args.iter().any(|a| a == "--json");
    let root = PathBuf::from(resolve_vault(args));
    // 三个数必须都在（2026-10-06 lead 定案）：纳入检索 / 显式排除 / **解析失败**。
    // 解析失败数 = 防静默丢卡的机械落点（门禁断言它 = 0）。
    let scan = scan_cards(&root);
    let (n_indexed, n_excluded, n_failed) = (scan.n_indexed(), scan.n_excluded(), scan.n_failed);
    for w in &scan.warnings {
        out(&format!("WARN: {w}"));
    }
    // 🔴 存档目录缺 frontmatter 的**成因点名**（2026-10-15 缺陷单 D8）：这类文件已经是
    //    解析失败（上面 warnings 里逐条列了），这里额外给"去哪修"的计数 —— 见
    //    `archive_missing_frontmatter` 的注释（抓取脚本漏补 frontmatter 会一次推高几十张）。
    let arch_missing = archive_missing_frontmatter(&root);
    for f in &arch_missing {
        out(&format!(
            "WARN: 95-网页存档 缺 frontmatter（抓取脚本须用 \
             知识库源存档.py::ensure_md_frontmatter 补）：{}",
            f.display()
        ));
    }
    let cards = &scan.cards;
    let mut by_dir: BTreeMap<String, i64> = BTreeMap::new();
    let (mut n_decide, mut n_signed, mut n_inform, mut n_no_source, mut n_killed) =
        (0i64, 0i64, 0i64, 0i64, 0i64);
    // 体检指标（分级/目录/来源/证伪）**只数纳入检索的卡**：kb_index:false 的排除项另立字段。
    // 否则「卡片 N 张」与 inform+decide 对不上（2026-10-06 lead 定案：n_cards = 纳入检索）。
    for c in cards.iter().filter(|c| !c.kb_excluded) {
        let d = c.rel.split('/').next().unwrap_or("(根)").to_string();
        *by_dir.entry(d).or_insert(0) += 1;
        match c.level.as_str() {
            "decide" => {
                n_decide += 1;
                if c.is_signed() {
                    n_signed += 1;
                }
            }
            _ => n_inform += 1,
        }
        if c.source_ref.is_empty() {
            n_no_source += 1;
        }
        if c.status == "已证伪" {
            n_killed += 1;
        }
    }
    // 建议台账与复查进度（§6）。**先看文件、有卡才连库**：
    // 没卡时零成本；连不上库时只报「未知」，绝不让体检整体失败（体检要能独立跑）。
    let log_dir = root.join(ADVISE_LOG_SUBDIR);
    let (ledger, mut ledger_warns) = read_ledger(&log_dir, &root.join(DECISION_SUBDIR));
    let n_ledger = ledger.len() as i64;
    let n_dec_missing = ledger.iter().filter(|e| e.decision.is_none()).count() as i64;
    // -1 = 未知（行情库不可用或基准日全缺）
    let mut n_reviewed: i64 = -1;
    if n_ledger > 0 {
        let since = ledger
            .iter()
            .map(|e| e.as_of.clone())
            .filter(|s| !s.is_empty())
            .min()
            .unwrap_or_default();
        if !since.is_empty() {
            match open_biz() {
                Ok(conn) => match market_calendar_since(&conn, &since) {
                    Some(cal) => {
                        n_reviewed = ledger
                            .iter()
                            .filter(|e| {
                                parse_ymd(&e.as_of).is_some()
                                    && horizon_schedule(&cal, &e.as_of).iter().any(|(_, m, _)| *m)
                            })
                            .count() as i64;
                    }
                    None => {
                        ledger_warns.push("取不到市场交易日历 → 复查进度只报已落盘数".to_string())
                    }
                },
                Err(e) => ledger_warns.push(format!("挂载业务层失败（{e}）→ 复查进度只报已落盘数")),
            }
        }
    }
    let ledger_json = json!({
        "dir": log_dir.to_string_lossy().replace('\\', "/"),
        "n_cards": n_ledger,
        "n_reviewed": if n_reviewed < 0 { Value::Null } else { json!(n_reviewed) },
        "n_pending": if n_reviewed < 0 { Value::Null } else { json!(n_ledger - n_reviewed) },
        "n_decision_missing": n_dec_missing,
        "note": "已复查 = 至少一个前瞻窗口（D+1/D+5/D+20，交易日）已到期；到期判定只看卡内基准日 + 交易日历",
        "warnings": ledger_warns,
    });
    if as_json {
        let payload = json!({
            "ok": true,
            "vault": root.to_string_lossy(), "exists": root.exists(),
            // n_cards = **纳入检索**的张数（门禁 K5 与磁盘同规则计数对齐）；
            // 排除项与解析失败另立字段，磁盘可解析合计放 n_cards_total（三个数都要能看见）。
            "n_cards": n_indexed,
            "n_cards_total": cards.len(),
            "level": {"decide": n_decide, "inform": n_inform},
            "decide_signed": n_signed, "decide_unsigned": n_decide - n_signed,
            "no_source": n_no_source, "falsified": n_killed, "by_dir": by_dir,
            "n_indexed": n_indexed, "n_excluded": n_excluded, "n_parse_failed": n_failed,
            // 存档目录缺 frontmatter 的**成因计数**（D8）：>0 ⇒ 抓取脚本没走正式入口。
            // 这些文件同时已计入 n_parse_failed（两者不是两个问题，是"总数 + 点名"）。
            "n_archive_missing_frontmatter": arch_missing.len(),
            "archive_missing_frontmatter": arch_missing
                .iter()
                .map(|p| p.to_string_lossy().to_string())
                .collect::<Vec<_>>(),
            "parse_warnings": scan.warnings,
            "ledger": ledger_json,
        });
        println!("{}", emit::ok("kb stats", &payload));
        return Ok(());
    }
    out(&format!("知识库 {}", root.display()));
    if !root.exists() {
        out("  ⚠️ 目录不存在 —— 库还没建（V0 骨架待落盘）");
    }
    out(&format!(
        "  卡片 {n_indexed} 张（纳入检索）｜inform {}｜decide {}（已签字 {} / 未签字 {}）",
        n_inform,
        n_decide,
        n_signed,
        n_decide - n_signed
    ));
    out(&format!(
        "  显式排除 {n_excluded} 张（kb_index:false，如建议台账）｜解析失败 {n_failed} 张｜磁盘可解析合计 {} 张",
        cards.len()
    ));
    if n_failed > 0 {
        out(&format!(
            "  ⚠️ 解析失败 {n_failed} 张 —— 磁盘上有、CLI 看不见 = **丢卡**，必须修（门禁断言 = 0）"
        ));
    }
    out(&format!(
        "  无来源 {} 张（防腐烂机制 a：无来源不许入库）｜已证伪冻结 {} 张",
        n_no_source, n_killed
    ));
    // ---- 取代链（G）：**每一项漏洞都必须逐条列出**，只报个数等于让人自己去猜哪里错了。
    let sa = audit_supersession(cards);
    out(&format!(
        "  取代链：已被取代 {} 张｜取代指针 {} 条｜悬挂 {}｜不对称 {}｜自指 {}",
        sa.n_superseded,
        sa.n_refs,
        sa.dangling.len(),
        sa.asymmetric.len(),
        sa.self_ref.len()
    ));
    for d in &sa.dangling {
        out(&format!("    ⚠️ 悬挂引用：{d}（指向库里不存在的 id）"));
    }
    for a in &sa.asymmetric {
        out(&format!("    ⚠️ 不对称：{a}"));
    }
    for r in &sa.self_ref {
        out(&format!("    ⚠️ 自指：{r}"));
    }
    if sa.clean() {
        out("    （取代链干净：无悬挂、无不对称、无自指）");
    } else {
        out("    ⚠️ 取代链有问题 —— 门禁按**悬挂 = 0** 断言，请先修指针再谈检索。");
    }
    out("");
    if n_ledger == 0 {
        out("  建议台账：已落盘 0（跑一次 kb advise 会自动落盘，复查走 kb review）");
    } else {
        let (rev, pend) = if n_reviewed < 0 {
            ("未知".to_string(), "未知".to_string())
        } else {
            (n_reviewed.to_string(), (n_ledger - n_reviewed).to_string())
        };
        out(&format!(
            "  建议台账：已落盘 {n_ledger}｜已复查 {rev}｜待复查 {pend}｜决定未回填 {n_dec_missing}"
        ));
        if n_reviewed < 0 {
            out("    （已复查数未知：行情库不可用或台账里没有可用基准日）");
        }
    }
    for w in &ledger_warns {
        out(&format!("    WARN: {w}"));
    }
    out("");
    for (k, v) in &by_dir {
        out(&format!("  {} {}", pad_r(k, 16), pad_l(&v.to_string(), 5)));
    }
    if n_no_source > 0 {
        out(&format!(
            "\n⚠️ 有 {n_no_source} 张卡片缺 source.ref —— 违反防腐烂机制 (a)，V1 门禁会判红。"
        ));
    }
    Ok(())
}

/// 单条建议的结果（供批量模式汇总）。
struct AdviseOutcome {
    payload: Value,
    verdict: String,
    /// 台账落盘路径（未落盘 = None）。
    log_path: Option<String>,
}

/// 批量模式：读 `signals.json`（契约 A）逐条裁决，最后出一张汇总表。
///
/// 为什么要有它：一天可能有多条信号，逐条手敲 `kb advise` 既慢又容易漏；
/// 而**每条的完整建议仍逐条落台账**（留痕是归因的前提），批量只额外给一张总表。
///
/// 退出码：**任一信号被拒 ⇒ rc=1**（脚本可按 rc 判「今天有票不许做」）；
/// 全部通过 ⇒ rc=0；参数/格式错 ⇒ rc=2（bad_args）。
fn cmd_advise_batch(
    file: &str,
    vault: &str,
    as_json: bool,
) -> Result<(), Box<dyn std::error::Error>> {
    let text = std::fs::read_to_string(file)
        .map_err(|e| format!("bad_args: 读不到信号文件 {file}：{e}"))?;
    let doc: Value =
        serde_json::from_str(&text).map_err(|e| format!("bad_args: 信号文件不是合法 JSON：{e}"))?;
    // schema 必须**显式**写 1 —— 不认「没写就当 1」，否则契约漂移无从发现。
    let schema = doc.get("schema").and_then(Value::as_i64);
    if schema != Some(1) {
        return Err(format!("bad_args: 信号文件 schema 必须是 1，实际 {schema:?}").into());
    }
    let strategy = doc
        .get("strategy")
        .and_then(Value::as_str)
        .unwrap_or("(未署名)");
    let arr = doc
        .get("signals")
        .and_then(Value::as_array)
        .ok_or("bad_args: 信号文件缺 signals 数组")?;
    if arr.is_empty() {
        return Err(
            "bad_args: signals 为空 —— 没有信号就没有建议（空文件不当作「全部通过」）".into(),
        );
    }
    let mut rows: Vec<Value> = Vec::new();
    let (mut n_reject, mut n_pass) = (0usize, 0usize);
    for (idx, sig) in arr.iter().enumerate() {
        let code = sig
            .get("ts_code")
            .and_then(Value::as_str)
            .ok_or_else(|| format!("bad_args: signals[{idx}] 缺 ts_code"))?;
        let dir = sig
            .get("dir")
            .and_then(Value::as_str)
            .ok_or_else(|| format!("bad_args: signals[{idx}] 缺 dir"))?;
        if !matches!(dir, "long" | "short" | "watch") {
            return Err(format!(
                "bad_args: signals[{idx}].dir 只能是 long/short/watch，实际 {dir:?}"
            )
            .into());
        }
        let reason = sig.get("reason").and_then(Value::as_str).unwrap_or("");
        // 组装成单条模式的参数再跑同一条管线 —— **不复制业务逻辑**（口径只有一处）。
        // 内层一律带 --json：sink 会静音人读渲染，而 stdout 的 println 由 cmd_advise 独占。
        let mut a: Vec<String> = vec![
            "--vault".into(),
            vault.into(),
            "--code".into(),
            code.into(),
            "--dir".into(),
            dir.into(),
            "--reason".into(),
            reason.into(),
            "--json".into(),
        ];
        if let Some(p) = sig.get("price").and_then(Value::as_f64) {
            a.push("--price".into());
            a.push(p.to_string());
        }
        if let Some(s) = sig.get("stop").and_then(Value::as_f64) {
            a.push("--stop".into());
            a.push(s.to_string());
        }
        if let Some(d) = doc.get("as_of").and_then(Value::as_str)
            && !d.is_empty()
        {
            // as_of 形如 2026-10-06 → --asof 要 YYYYMMDD。
            a.push("--asof".into());
            a.push(d.replace('-', ""));
        }
        let o = advise_once(&a)?;
        if o.verdict == "reject" {
            n_reject += 1;
        } else {
            n_pass += 1;
        }
        // 未通过的底线集逐条带出来 —— 只说「没过」等于让人自己猜该补什么。
        let failed: Vec<String> = o.payload["rules"]
            .as_array()
            .map(|rs| {
                rs.iter()
                    .filter(|r| r["passed"] == json!(false))
                    .map(|r| {
                        format!(
                            "{} {}",
                            r["id"].as_str().unwrap_or("?"),
                            r["detail"].as_str().unwrap_or("")
                        )
                    })
                    .collect()
            })
            .unwrap_or_default();
        rows.push(json!({
            "idx": idx,
            "ts_code": code,
            "dir": dir,
            "verdict": o.verdict,
            "as_of": o.payload["as_of"],
            "failed_rules": failed,
            "log_path": o.log_path,
        }));
    }
    if as_json {
        let payload = json!({
            "ok": true,
            "strategy": strategy,
            "file": file.replace('\\', "/"),
            "n_signals": rows.len(),
            "n_pass": n_pass,
            "n_reject": n_reject,
            "rows": rows,
        });
        println!("{}", emit::ok("kb advise --batch", &payload));
    } else {
        out(&format!("批量裁决 {file}"));
        out(&format!(
            "  策略 {strategy}｜信号 {} 条｜放行 {}｜**被拒 {}**",
            rows.len(),
            n_pass,
            n_reject
        ));
        out("");
        out(&format!(
            "  {} {} {} {} {}",
            pad_r("代码", 12),
            pad_r("方向", 7),
            pad_r("结论", 12),
            pad_r("基准日", 12),
            "未通过的底线集"
        ));
        for r in &rows {
            let fails = match r["failed_rules"].as_array() {
                Some(x) if !x.is_empty() => x
                    .iter()
                    .map(|v| v.as_str().unwrap_or(""))
                    .collect::<Vec<_>>()
                    .join("；"),
                _ => "—".to_string(),
            };
            out(&format!(
                "  {} {} {} {} {}",
                pad_r(r["ts_code"].as_str().unwrap_or(""), 12),
                pad_r(r["dir"].as_str().unwrap_or(""), 7),
                pad_r(verdict_short(r["verdict"].as_str().unwrap_or("")), 12),
                pad_r(r["as_of"].as_str().unwrap_or(""), 12),
                fails
            ));
        }
        out("");
        out("  每条的完整建议**已逐条落台账**（含检索证据与反向论证）—— 复查走 `kb review`。");
        out(
            "  回填决定：`kb decide --date <建议日> --code <代码> --seq <序号> (--did|--not)`（序号见台账文件名尾号）。",
        );
        if n_reject > 0 {
            out(&format!(
                "  ⚠️ 有 {n_reject} 条**触及底线集** ⇒ 本命令 rc=1（不是出错，是**不许做**）。"
            ));
        }
    }
    if n_reject > 0 {
        adata_log::finish(1);
        std::process::exit(1);
    }
    Ok(())
}
fn cmd_advise(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    // 批量模式：`kb advise --batch signals.json`（契约 A）。
    // ⚠️ 必须在单条解析之前分流 —— 批量没有 --code/--dir，走单条解析会直接 bad_args。
    if let Some(i) = args.iter().position(|x| x == "--batch")
        && let Some(f) = args.get(i + 1)
    {
        let vault = resolve_vault(args);
        let as_json = args.iter().any(|x| x == "--json");
        return cmd_advise_batch(f, &vault, as_json);
    }
    let as_json = args.iter().any(|x| x == "--json");
    let o = advise_once(args)?;
    if as_json {
        println!("{}", emit::ok("kb advise", &o.payload));
    }
    if o.verdict == "reject" {
        // rc=1 不是「命令出错」，是「不许做」—— 与契约 §3 一致。
        adata_log::finish(1);
        std::process::exit(1);
    }
    Ok(())
}
fn advise_once(args: &[String]) -> Result<AdviseOutcome, Box<dyn std::error::Error>> {
    let mut a = AdviseArgs {
        vault: resolve_vault(args),
        json: args.iter().any(|x| x == "--json"),
        ..Default::default()
    };
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--json" => i += 1,
            "--vault" => i += 2,
            "--code" => {
                a.code = take_val(args, i + 1, "--code")?;
                i += 2;
            }
            "--dir" => {
                a.dir = take_val(args, i + 1, "--dir")?;
                i += 2;
            }
            "--reason" => {
                a.reason = take_val(args, i + 1, "--reason")?;
                i += 2;
            }
            "--price" => {
                a.price = Some(
                    take_val(args, i + 1, "--price")?
                        .parse()
                        .map_err(|_| "bad_args: --price 非数字")?,
                );
                i += 2;
            }
            "--stop" => {
                a.stop = Some(
                    take_val(args, i + 1, "--stop")?
                        .parse()
                        .map_err(|_| "bad_args: --stop 非数字")?,
                );
                i += 2;
            }
            "--hold-days" => {
                a.hold_days = Some(
                    take_val(args, i + 1, "--hold-days")?
                        .parse()
                        .map_err(|_| "bad_args: --hold-days 非整数")?,
                );
                i += 2;
            }
            "--asof" => {
                a.asof = Some(take_val(args, i + 1, "--asof")?);
                i += 2;
            }
            "--with-baserate" => {
                a.with_baserate = true;
                i += 1;
            }
            other => return Err(format!("bad_args: kb advise 未知参数 {other}").into()),
        }
    }
    if a.code.is_empty() {
        return Err("bad_args: kb advise 需要 --code（如 600519.SH）".into());
    }
    if !matches!(a.dir.as_str(), "long" | "short" | "watch") {
        return Err("bad_args: --dir 只能是 long|short|watch".into());
    }
    let conn = open_biz().map_err(|e| format!("rejected: 挂载业务层失败：{e}"))?;
    let bars_all = load_bars(&conn, &a.code).map_err(|e| format!("rejected: 读日线失败：{e}"))?;
    if bars_all.is_empty() {
        return Err(format!(
            "rejected: biz.day_adj 里没有 {} —— 代码写错或该标的未入库，不做任何推测",
            a.code
        )
        .into());
    }
    // --asof：回看基准日（YYYYMMDD / YYYY-MM-DD）。**必须落在该标的的交易日历上**，否则 reject
    // —— 不许静默退到最近一天：那会把「以 10-01 为基准」悄悄变成「以 09-30 为基准」。
    // 截断后 market_ctx / 新鲜度 / 形态 / 事件研究**全部**以该日为界（防前视）。
    let asof = match &a.asof {
        Some(s) => Some(norm_asof(s)?),
        None => None,
    };
    let bars = match &asof {
        Some(d) => bars_asof(&bars_all, d, &a.code)?,
        None => bars_all.clone(),
    };
    let m = market_ctx(&conn, &a.code, &bars, asof.as_deref());
    // 🔴 事件基率**默认关闭**（2026-10-06 实测发现口径错误，暂不上线）：
    //   原实现用「下一个同类事件」当持有期末，而两个事件之间平均隔 5.5 天、最大隔 2003 天
    //   （实测 167.6 万对样本，2.6% 间隔超过 30 天）⇒ 报出的 +1675% / -96% 其实是**跨年的
    //   总涨跌幅**，与持有收益无关，均值与中位数因此全部不可信。
    //   **修复方向已定**：固定持有期（事件后第 1/5/20 个交易日）+ 明确标的域（当天可交易、
    //   非 ST、上市满 N 日）+ 事件时刻必须早于该标的最后一根 bar 至少 N 天（否则末段事件
    //   会取到不存在的未来价）。修好并对拍通过前，默认不输出任何基率数字。
    //   要看（用于复核口径，**不要据此下单**）请显式加 --with-baserate。
    let pat = if a.with_baserate {
        decide_pattern(&m)
    } else {
        None
    };
    let bout = match pat {
        Some(p) => {
            event_study(&conn, p, &m.as_of).map_err(|e| format!("rejected: 事件研究失败：{e}"))?
        }
        None => BrOut::default(),
    };
    let br_rows = bout.rows.clone();
    let base_rows = bout.base.clone();
    let stability = bout.stability.clone();
    let n_slices = bout.n_slices;
    // 标的级新鲜度闸门（BASE-02）：停牌/退市壳一律拒（2026-10-06 实测修正）
    // 新鲜度：有 --asof 时以「截至基准日的市场日历」为准（不是"今天"的市场）
    let fresh = staleness_check(&conn, &m.as_of, asof.as_deref());
    let rules = check_baseline(&a, &m, fresh);

    let root = PathBuf::from(&a.vault);
    let cards = collect_cards(&root).unwrap_or_default();
    let q = format!("{} {} {}", a.code, a.reason, a.dir);
    // 🔴 防前视（2026-10-06 实测发现的真缺陷）：--asof 回看时，**知识库也必须截断到基准日**。
    // 旧实现只截断了行情，于是用「2019-10-15 才发布的研报」去复核「2019-01-15 的决策」——
    // 实测 `--asof 20190115` 仍把 2019-10-15 / 2018-12-11 的周报当背景端上来。
    // 这是最典型的前视：把还没发生的知识搬回过去。
    // 多取一些再筛（先取 5 再筛会把排名 6~20 的合规卡错杀）。
    // 🔴 2026-10-08 审查 KB-1（残留）：**20 条池太小** —— 实测 `--asof 2019-06-28` 时
    // 合规卡有 45 条，而 top-20 里被时点闸门/失效线滤掉大半后只剩 3 条端上来，
    // 且"另有 N 条被排除"的报告只写在"inform 一条都没有"的分支里 ⇒ 非空时**完全静默**。
    // 现口径：池放宽到 60 条，并把**池 → 过滤 → 采用**的漏斗显式报出（人读 + JSON 都有）。
    const EVIDENCE_POOL: usize = 60;
    let hits_raw = search(&cards, &q, EVIDENCE_POOL, None, None);
    let mut n_future = 0usize;
    // 人工登记的失效线（valid_to）与取代链是**两条独立的失效通道**：
    // 前者说「到这天为止我认这个结论」，后者说「被新卡取代了」。两条都要过。
    let mut n_valid_to = 0usize;
    // 参照日 = 基准日（没给就退到今天）—— 与保质期同口径，不用"今天"去判历史回看。
    let ref_valid = asof.clone().unwrap_or_else(|| fmt_date(now_unix()));
    let hits: Vec<&Hit> = hits_raw
        .iter()
        .filter(|h| {
            if valid_to_expired(&h.valid_to, &ref_valid) {
                n_valid_to += 1;
                return false;
            }
            match asof.as_deref() {
                None => true,
                Some(d) => match card_known_at(&h.id) {
                    Some(k) if k.as_str() > d => {
                        n_future += 1;
                        false
                    }
                    Some(_) => true,
                    // 无日期的（方法论/纪律卡）不随时点变化，任何基准日都可用。
                    None => true,
                },
            }
        })
        .take(5)
        .collect();
    // KB-1：漏斗读数（池 60 → 过滤 → 采用 5）—— 池被打满说明"可能还有更多"，一并报出。
    let n_pool_fetched = hits_raw.len();
    let n_pool_after = n_pool_fetched.saturating_sub(n_future + n_valid_to);
    let pool_exhausted = n_pool_fetched >= EVIDENCE_POOL;
    let (mut ev, mut inf) = (Vec::new(), Vec::new());
    for h in &hits {
        let item = json!({
            "id": h.id, "title": h.title, "level": h.level,
            "path": format!("{}/{}", root.to_string_lossy().replace('\\', "/"), h.rel),
            "source": h.source, "signed": h.signed, "snippet": h.snippet,
            // 保质期要在人读视图显示，JSON 里必须先有 review_by（此前漏了，标记一直是空的）。
            "review_by": h.review_by,
        });
        if h.level == "decide" {
            ev.push(item)
        } else {
            inf.push(item)
        }
    }

    // 🔴 偏态守卫（2026-10-06 实测发现）：A1 基率实测 均值 +6.66% / 中位 -7.62%
    // （N=6.8 万）—— 均值被极少数暴涨样本拉高（最差 -96%、最好 +1675%，含仙股与
    // 退市壳）。这种【均值与中位数反向】的基率**不能当方向依据**，必须降级为
    // insufficient，否则就是把偏态伪装成 alpha。判据：同号才算一致，异号即降级。
    let skewed = br_rows.iter().any(|r| {
        r.n >= MIN_SAMPLE && r.mean.is_finite() && r.median.is_finite() && r.mean * r.median < 0.0
    });
    let hard_fail = rules.iter().any(|r| !r.passed);
    let min_n = br_rows.iter().map(|r| r.n).min().unwrap_or(0);
    let verdict = if hard_fail {
        "reject"
    } else if pat.is_none() || min_n < MIN_SAMPLE || skewed {
        "insufficient"
    } else {
        "warn"
    };

    let br_json: Vec<Value> = br_rows
        .iter()
        .map(|r| {
            let b = base_rows.iter().find(|x| x.horizon == r.horizon);
            json!({
                "horizon_days": r.horizon, "n": r.n,
                "hit_rate": round3(r.hit), "mean": round4(r.mean), "median": round4(r.median),
                // 分位：均值受极值主导（实测 D+20 best=+597%/worst=-96%），单看均值会误读。
                "p10": round4(r.p10), "p25": round4(r.p25),
                "p75": round4(r.p75), "p90": round4(r.p90),
                "worst": round4(r.worst), "best": round4(r.best),
                // 全市场基准（同期同标的域、不施加形态谓词）：没有它，上面的数字无法解读 ——
                // 分不清「形态有效」还是「市场在涨」（2026-10-06 加）。
                "baseline_hit_rate": b.map(|x| round3(x.hit)).unwrap_or(Value::Null),
                "baseline_median": b.map(|x| round4(x.median)).unwrap_or(Value::Null),
                "edge_hit_pp": b.map(|x| round4((r.hit - x.hit) * 100.0)).unwrap_or(Value::Null),
                "edge_median_pp": b.map(|x| round4((r.median - x.median) * 100.0)).unwrap_or(Value::Null),
            })
        })
        .collect();
    let market_json = json!({
        "as_of": m.as_of, "raw_close": round4(m.raw_close),
        "ret_5": round4(m.ret_5), "ret_20": round4(m.ret_20), "ret_60": round4(m.ret_60),
        "vol60_annual": round4(m.vol60), "vol60_pct_rank_3y": round3(m.vol60_rank),
        "drawdown_250d": round4(m.dd250), "rsi6": round3(m.rsi6),
        "ma20": round4(m.ma20), "ma60": round4(m.ma60), "close_vs_ma20": round4(m.close_vs_ma20),
        "vol_ratio_5_60": round3(m.vol_ratio),
        "breadth_up_ratio": round3(m.breadth_up), "breadth_rows": m.breadth_rows,
        "universe_n": m.universe_n,
    });
    let rules_json: Vec<Value> = rules
        .iter()
        .map(|r| json!({"id": r.id, "title": r.title, "signed": r.signed, "passed": r.passed, "detail": r.detail}))
        .collect();

    // ---- 建议台账：先抢占序号（JSON 明细里要回显路径），内容在渲染之后写 ----------
    // 设计方案 §6 归因闭环：每次 advise 落一张卡（机器版 .json + 人读版 .md），复查走 kb review。
    // **落盘失败不影响建议输出**（只 WARN，并在 JSON 的 ledger.error 里说明），台账是旁路不是前置条件。
    let now = now_unix();
    let advice_date = fmt_date(now);
    let advised_at = fmt_stamp(now);
    let reserved = reserve_advise_log(&root.join(ADVISE_LOG_SUBDIR), &advice_date, &a.code);
    let ledger_json = match &reserved {
        Ok(r) => json!({
            "logged": true, "stem": r.stem, "seq": seq_of_stem(&r.stem),
            "advice_date": advice_date, "advised_at": advised_at,
            "as_of": m.as_of, "ts_code": a.code, "dir": a.dir, "verdict": verdict,
            "stop": a.stop,
            // 基率状态必须如实落盘：否则事后无法区分「这条建议没有基率」与「基率当时是关的」
            "baserate_enabled": a.with_baserate,
            "log_path": r.json_path.to_string_lossy().replace('\\', "/"),
            "md_path": r.md_path.to_string_lossy().replace('\\', "/"),
            "error": Value::Null,
        }),
        Err(e) => json!({
            "logged": false, "stem": Value::Null, "seq": Value::Null,
            "advice_date": advice_date, "advised_at": advised_at,
            "as_of": m.as_of, "ts_code": a.code, "dir": a.dir, "verdict": verdict,
            "stop": a.stop, "baserate_enabled": a.with_baserate,
            "log_path": Value::Null, "md_path": Value::Null, "error": e,
        }),
    };

    let payload = json!({
        "ok": true,
        "parsed": {
            "code": a.code, "dir": a.dir, "reason": a.reason,
            "price": a.price, "stop": a.stop, "hold_days": a.hold_days,
            // --asof 回看基准日：asof = 规范化后的 ISO 日期（实际用的），asof_requested = 原样回显。
            // 不给 --asof 时两者都是 null，基准日 = 标的最后一根 bar。
            "asof": asof, "asof_requested": a.asof,
            "note": "入口是自由自然语言，本字段是 Agent 的解析结果（DEC-11）——理解错了请当场纠正"
        },
        "verdict": verdict,
        "as_of": m.as_of,
        "pattern": pat.map(|p| json!({"key": p.key(), "definition": p.label()})),
        "market": market_json,
        "baserate": {
            "enabled": a.with_baserate,
            "note_disabled": if a.with_baserate { Value::Null } else { json!("基率默认关闭（**人为选择，非故障**：2026-10-06 本人拍定）。口径已修（固定持有期 = 事件后第 N 个交易日，废弃「下一个同类事件」）—— 原口径实测两事件最大间隔 2003 天，报出的极值实为跨年总涨跌；要看请显式加 --with-baserate，**不得据此下单**。") },
            "stability": stability
                .iter()
                .map(|t| json!({
                    "horizon_days": t.horizon, "n_first_half": t.n_a, "n_second_half": t.n_b,
                    "edge_first_half_pp": round4(t.edge_a_pp),
                    "edge_second_half_pp": round4(t.edge_b_pp),
                    "same_direction": t.same_direction(),
                }))
                .collect::<Vec<Value>>(),
            "rows": br_json, "n_slices_tried": n_slices,
            "note": "形态只做样本切分，不构成买卖建议；n_slices_tried 用于暴露多重比较"
        },
        "rules": rules_json,
        "evidence": ev,
        "informs": inf,
        // 🔴 KB-1（2026-10-08 审查残留）：证据面**漏斗**必须可见 —— 池 60 → 时点/失效线过滤 →
        // 采用 ≤5。修复前池只有 20 条，且"另有 N 条被排除"只在 inform 全空时才打印 ⇒
        // 被压空时完全静默（实测 `--asof 2019-06-28` 合规 45 条只见 3 条）。
        "evidence_pool": {
            "fetched": n_pool_fetched, "pool_size": EVIDENCE_POOL,
            "dropped_published_after_asof": n_future,
            "dropped_valid_to_expired": n_valid_to,
            "after_filters": n_pool_after, "used": ev.len() + inf.len(),
            "pool_exhausted": pool_exhausted,
            "note": if pool_exhausted {
                "命中池已打满 ⇒ 池外可能还有合规卡；要更多请用 `kb search`（本命令只端 5 条证据）"
            } else {
                "命中池未打满 ⇒ 池内已穷尽"
            },
        },
        "disconfirm": disconfirm(pat, &m, min_n, skewed),
        "provenance": {
            "market": "[本机实测: biz.day_adj（后复权）]",
            "baserate": format!("[本机实测: biz.day_adj 全市场形态扫描，基准日 {}]", m.as_of),
            "rules": "[知识库: 底线集，未签字]",
            "informs": "[知识库: 检索命中 inform 级]",
            "external": "[] 本次未联网（DEC-10：联网结论另标 [外部: URL + 抓取时间]）"
        },
        "caveats": [
            "样本区间受 day_adj 覆盖限制；N<30 一律 insufficient",
            "未做幸存者偏差校正；退市标的可能不在库内",
            "形态阈值（-20%/RSI30/波动率45%）是 V0 粗切，未做参数敏感性"
        ],
        "ledger": ledger_json.clone(),
    });
    // ---- 渲染人读文本（同一份字节流同时进屏幕与 .md）------------------------------
    // --json 时静音打屏（stdout 保持纯 JSON、stderr 干净），但仍要渲染 —— 人读版 .md 是**必产**的。
    sink_begin(a.json);
    render_advise(
        &a,
        verdict,
        &m,
        pat,
        &br_rows,
        &base_rows,
        &stability,
        &m.as_of,
        n_future,
        n_valid_to,
        n_pool_fetched,
        pool_exhausted,
        &rules,
        &ev,
        &inf,
        min_n,
        skewed,
        a.with_baserate,
    );
    let human = sink_end();

    // ---- 落盘（旁路：失败只 WARN，绝不影响上面的建议输出与退出码）------------------
    let mut ledger_out = ledger_json;
    if let Ok(res) = &reserved {
        let md_text = advise_md(&ledger_out, &human);
        let json_text = emit::ok("kb advise", &payload);
        match commit_advise_log(res, &json_text, &md_text) {
            Ok(()) => {
                if !a.json {
                    // 路径统一正斜杠（默认 vault 是 E:/...，join 出来会混反斜杠，读起来别扭）
                    out(&format!(
                        "  已落盘：{}",
                        res.json_path.to_string_lossy().replace('\\', "/")
                    ));
                    out(&format!(
                        "  人读版：{}",
                        res.md_path.to_string_lossy().replace('\\', "/")
                    ));
                }
            }
            Err(e) => {
                out(&format!("WARN: 建议落盘失败（不影响本条建议）：{e}"));
                ledger_out["logged"] = json!(false);
                ledger_out["error"] = json!(e);
            }
        }
    } else if let Err(e) = &reserved {
        out(&format!("WARN: 建议落盘失败（不影响本条建议）：{e}"));
    }
    let mut final_payload = payload;
    final_payload["ledger"] = ledger_out;
    // ⚠️ 这里**不打 stdout、不 process::exit** —— 两者都交给调用方：
    // 单条模式打 JSON 并按 reject 退出；批量模式收集 verdict 后统一汇总。
    // （原先 process::exit 写在这里，批量模式第一条被拒就会杀掉整个进程。）
    let logged_ok = final_payload["ledger"]["logged"].as_bool().unwrap_or(false);
    let log_path = if logged_ok {
        reserved
            .ok()
            .map(|r| r.json_path.to_string_lossy().replace('\\', "/"))
    } else {
        None
    };
    Ok(AdviseOutcome {
        payload: final_payload,
        verdict: verdict.to_string(),
        log_path,
    })
}

/// 标的级新鲜度：最后一根 bar 是否落在市场最近 5 个交易日内。
/// 返回 (是否通过, 说明)。拿不到日历时 fail-closed（不通过）。
/// asof = Some(d) 时，新鲜度以**截至 d 的市场日历**为准（回看历史不许用"今天"的市场）。
fn staleness_check(conn: &Connection, last_bar_date: &str, asof: Option<&str>) -> (bool, String) {
    let cal = match asof {
        Some(a) => market_calendar_upto(conn, a, 6),
        None => market_calendar(conn, 6),
    };
    match cal {
        Some(cal) if !cal.is_empty() => {
            let newest = cal[0].clone();
            let oldest_ok = cal[cal.len() - 1].clone();
            let ok = cal.iter().any(|d| d == last_bar_date);
            let lag = cal.iter().position(|d| d == last_bar_date);
            let scope = if asof.is_some() {
                "（截至基准日）"
            } else {
                ""
            };
            let detail = match lag {
                Some(i) => format!(
                    "标的最后交易日 {last_bar_date}（市场最新{scope} {newest}，滞后 {i} 个交易日）"
                ),
                None => format!(
                    "标的最后交易日 {last_bar_date} **早于**市场最近 6 个交易日（{oldest_ok}~{newest}）"
                ),
            };
            (ok, detail)
        }
        _ => (
            false,
            format!("标的最后交易日 {last_bar_date}；市场日历不可用 → fail-closed"),
        ),
    }
}

/// 市场级交易日历：全市场最近 n 个交易日（降序）。
fn market_calendar(conn: &Connection, n: i64) -> Option<Vec<String>> {
    let sql = "SELECT CAST(trade_date AS VARCHAR) FROM day_adj \
               GROUP BY trade_date ORDER BY trade_date DESC LIMIT ?";
    let mut st = conn.prepare(sql).ok()?;
    let rows = st.query_map([n], |r| r.get::<_, String>(0)).ok()?;
    let mut v = Vec::new();
    for x in rows {
        v.push(x.ok()?);
    }
    Some(v)
}

/// 市场级交易日历：**截至 asof（含）** 的最近 n 个交易日（降序）。
/// 与 market_calendar 的唯一差别是加了上界 —— 用 --asof 回看时必须走这个，
/// 否则会把「今天」的市场宽度/新鲜度安到历史基准日上（前视）。
/// n 由调用方传入（内部整数），直接拼进 SQL 字面量，不引入额外绑定参数。
fn market_calendar_upto(conn: &Connection, asof: &str, n: i64) -> Option<Vec<String>> {
    let sql = format!(
        "SELECT CAST(trade_date AS VARCHAR) FROM day_adj \
         WHERE trade_date <= CAST(? AS DATE) GROUP BY trade_date ORDER BY trade_date DESC LIMIT {n}"
    );
    let mut st = conn.prepare(&sql).ok()?;
    let rows = st.query_map([asof], |r| r.get::<_, String>(0)).ok()?;
    let mut v = Vec::new();
    for x in rows {
        v.push(x.ok()?);
    }
    Some(v)
}

// ---------------------------------------------------------------- 输出汇聚（人读版与屏幕逐字一致）

/// 输出汇聚器：kb.rs 内部所有 out(...) 都走这里（不再直接用 crate::out）。
/// 为什么要绕这一层（2026-10-06）：建议台账的人读版 .md 必须与屏幕输出**逐字一致**；
/// 另写一份"给人看"的渲染逻辑必然漂移（本仓已有 crypto/overview 那种两处口径的先例），
/// 所以直接捕获同一份字节流。
/// thread_local 而不是 static：四环测试是并行线程，捕获必须线程隔离。
#[derive(Default)]
struct Sink {
    capture: Option<String>,
    mute: bool,
}

thread_local! {
    static SINK: RefCell<Sink> = RefCell::new(Sink::default());
}

/// 与 main.rs::out 等价的直通实现（硬性约定二：非交互下也给纯文本）。
/// mute=true 时只捕获不打屏（供 --json 分支用：stdout 保持纯 JSON、stderr 保持干净）。
fn out(s: &str) {
    let mut muted = false;
    SINK.with(|c| {
        let mut st = c.borrow_mut();
        muted = st.mute;
        if let Some(buf) = st.capture.as_mut() {
            buf.push_str(s);
            buf.push('\n');
        }
    });
    if !muted {
        crate::out(s);
    }
}

/// 开始捕获（成对使用，见 sink_end）。
fn sink_begin(mute: bool) {
    SINK.with(|c| {
        let mut st = c.borrow_mut();
        st.capture = Some(String::new());
        st.mute = mute;
    });
}

fn sink_end() -> String {
    SINK.with(|c| {
        let mut st = c.borrow_mut();
        st.mute = false;
        st.capture.take().unwrap_or_default()
    })
}

// ---------------------------------------------------------------- 日期（不引 chrono）

/// UNIX 秒 → (年, 月, 日)，**本地 +8 时区**。
/// 为什么自己算：md_tools 只有 duckdb + serde_json 两个依赖，加 chrono/time 要动 Cargo.toml
/// （新增依赖 = 冷编 10~30 分钟，见 AGENTS.md）。这里用 Howard Hinnant 的 civil_from_days，
/// 纯整数运算、不读时区库、可单测。
fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097; // [0, 146096]
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365; // [0, 399]
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100); // [0, 365]
    let mp = (5 * doy + 2) / 153; // [0, 11]
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32; // [1, 31]
    let m = (if mp < 10 { mp + 3 } else { mp - 9 }) as u32; // [1, 12]
    (if m <= 2 { y + 1 } else { y }, m, d)
}

/// (年, 月, 日) → 自 1970-01-01 起的天数（civil_from_days 的逆，同出自 Hinnant）。
fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400; // [0, 399]
    let mp: i64 = if m > 2 {
        (m - 3) as i64
    } else {
        (m + 9) as i64
    }; // [0, 11]
    let doy = (153 * mp + 2) / 5 + d as i64 - 1; // [0, 365]
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy; // [0, 146096]
    era * 146_097 + doe - 719_468
}

/// 解析 'YYYY-MM-DD'。多字节字符一律返回 None（用 get() 而不是字节切片，绝不 panic）。
fn parse_ymd(s: &str) -> Option<(i64, u32, u32)> {
    if s.len() != 10 || s.as_bytes().get(4) != Some(&b'-') || s.as_bytes().get(7) != Some(&b'-') {
        return None;
    }
    let y: i64 = s.get(0..4)?.parse().ok()?;
    let m: u32 = s.get(5..7)?.parse().ok()?;
    let d: u32 = s.get(8..10)?.parse().ok()?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return None;
    }
    Some((y, m, d))
}

fn fmt_days(days: i64) -> String {
    let (y, m, d) = civil_from_days(days);
    format!("{y:04}-{m:02}-{d:02}")
}

/// UNIX 秒 → 本地日期 'YYYY-MM-DD'。
fn fmt_date(secs: i64) -> String {
    fmt_days((secs + CN_OFFSET_SECS).div_euclid(DAY_SECS))
}

/// UNIX 秒 → 本地时间戳 ISO8601（带 +08:00 偏移，人读用）。
fn fmt_stamp(secs: i64) -> String {
    let local = secs + CN_OFFSET_SECS;
    let sod = local.rem_euclid(DAY_SECS);
    format!(
        "{}T{:02}:{:02}:{:02}+08:00",
        fmt_days(local.div_euclid(DAY_SECS)),
        sod / 3600,
        (sod % 3600) / 60,
        sod % 60
    )
}

/// 人工登记的失效线（`valid_to`）是否已过。参照日口径同保质期：回测用**基准日**，不用今天。
///
/// 两条失效通道各自独立：`valid_to` = 「到这天为止我认这个结论」；`superseded_by` = 「被新卡取代」。
/// 任一日期缺失/非法 ⇒ **不判失效**（fail-open：没写就是没设线，不替用户瞎猜）。
fn valid_to_expired(valid_to: &str, ref_date: &str) -> bool {
    match (parse_ymd(valid_to), parse_ymd(ref_date)) {
        (Some((y, m, d)), Some((ry, rm, rd))) => {
            days_from_civil(y, m, d) < days_from_civil(ry, rm, rd)
        }
        _ => false,
    }
}
/// 卡片的「知识日期」：这条知识在**哪一天**才成立/可得。
///
/// 来源 = id 前缀 `RP-YYYYMMDD-xxxx` / `LIT-YYYYMMDD-xxxx`（入库规范：两种卡都由发布日生成，
/// 故与卡片内容天然一致，不会像冗余字段那样有"id 说 2019、字段说 2026"的分歧风险）。
/// 🔴 KB-01（2026-10-11）：上轮 RP-→LIT- 迁移后本函数只认 `RP-`，vault 里 37 张 LIT- 卡
/// **0 张可解析日期** ⇒ `--asof` 前视闸门对研报卡主体整体失效。修复 = 两前缀同收；
/// 新增带日期前缀时**必须**同步这里（self-check S6 会对真库逐卡校验，漏改会 FAIL）。
/// 取不到日期的（METHOD/QNT/DISC/PRAC 这类**方法论与纪律卡**，本就不随时点变化）返回 None
/// ⇒ 任何基准日都可引用。
fn card_known_at(id: &str) -> Option<String> {
    let rest = id.strip_prefix("RP-").or_else(|| id.strip_prefix("LIT-"))?;
    let d = rest.get(0..8)?;
    if !d.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let s = format!("{}-{}-{}", d.get(0..4)?, d.get(4..6)?, d.get(6..8)?);
    parse_ymd(&s)?;
    Some(s)
}
// ---------------------------------------------------------------- 保质期（review_by 的消费）

/// 保质期余量（天）：正 = 还有 N 天到期；负 = **已过期 |N| 天**；None = 无保质期或日期非法。
///
/// 🔴 2026-10-06：此前 `review_by` 只被解析、被 JSON 输出，**从未被消费** ——
/// 于是 `kb search` / `kb advise` 会把保质期过了 7 年的研报和当季研报一样端上来。
/// 实测：查「市场情绪」返回的 2018-11-27 研报卡 review_by = 2019-02-27，
/// 在 2026-10-06 已过期 7 年半，而输出里**一个字都没提**。
///
/// ⚠️ 参照日**必须是「当时」而不是「今天」**：回测到 2019 年时，2019 年的研报并没有过期。
/// 用错参照日就是把未来的信息搬回过去（前视偏差）—— 与 `staleness_check` 同一纪律。
fn shelf_life_days(review_by: &str, ref_date: &str) -> Option<i64> {
    let (y, m, d) = parse_ymd(review_by)?;
    let (ry, rm, rd) = parse_ymd(ref_date)?;
    Some(days_from_civil(y, m, d) - days_from_civil(ry, rm, rd))
}

/// 保质期的人读标记。无保质期返回空串（不占位、不瞎标）。
fn shelf_life_label(days: Option<i64>) -> String {
    match days {
        None => String::new(),
        Some(d) if d < 0 => format!("⚠ 已过保质期 {} 天", -d),
        Some(d) => format!("保质期还剩 {d} 天"),
    }
}
fn now_unix() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// 日期减 n 个自然日（--days 过滤用）。解析失败原样返回（不静默变成空串）。
fn date_minus_days(date: &str, n: i64) -> String {
    match parse_ymd(date) {
        Some((y, m, d)) => fmt_days(days_from_civil(y, m, d) - n),
        None => date.to_string(),
    }
}

/// 规范化 --asof：接受 YYYYMMDD 与 YYYY-MM-DD 两种写法（对外是 YYYYMMDD，对内统一 ISO）。
fn norm_asof(s: &str) -> Result<String, String> {
    let t = s.trim();
    if t.len() == 8 && t.bytes().all(|b| b.is_ascii_digit()) {
        let d = format!("{}-{}-{}", &t[0..4], &t[4..6], &t[6..8]);
        return match parse_ymd(&d) {
            Some(_) => Ok(d),
            None => Err(format!("bad_args: --asof {s} 不是合法日期")),
        };
    }
    if parse_ymd(t).is_some() {
        return Ok(t.to_string());
    }
    Err(format!(
        "bad_args: --asof {s} 不是合法日期（写法 YYYYMMDD 或 YYYY-MM-DD）"
    ))
}

/// 把 bars 截断到 asof（含）。**asof 必须恰好是该标的的一根 bar 日**（= 它自己的交易日历），
/// 否则返回 Err —— **不许静默退到最近一天**：那会把「以 10-01 为基准」悄悄变成「以 09-30 为基准」，
/// 事后无法分辨（前视/后视混淆，正是本仓最忌讳的静默口径漂移）。
fn bars_asof(bars: &[Bar], asof: &str, code: &str) -> Result<Vec<Bar>, String> {
    match bars.iter().rposition(|b| b.date == asof) {
        Some(i) => Ok(bars[..=i].to_vec()),
        None => {
            let first = bars.first().map(|b| b.date.clone()).unwrap_or_default();
            let last = bars.last().map(|b| b.date.clone()).unwrap_or_default();
            Err(format!(
                "rejected: --asof {asof} 不是 {code} 的交易日（该标的 bar 区间 {first} ~ {last}）—— \
                 不静默取最近一天，请改用真实交易日"
            ))
        }
    }
}

// ---------------------------------------------------------------- 建议台账（§6 归因闭环）

/// 文件名安全化：ts_code 形如 000001.SZ（点在 Windows 合法），但路径分隔符与保留字符
/// 一律替换成下划线 —— 台账文件名是程序生成物，**不许外部输入决定路径**。
fn safe_token(s: &str) -> String {
    s.chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_') {
                c
            } else {
                '_'
            }
        })
        .collect()
}

/// 台账文件名主干：<建议日>-<ts_code>-<序号>（设计方案 §3.3）。
/// 纯函数：日期由调用方传入，**不读时钟** —— 单测才能锁定"文件名确定性"。
fn log_stem(date: &str, code: &str, seq: u32) -> String {
    format!("{date}-{}-{seq}", safe_token(code))
}

/// 已存在的文件名列表 → 下一个可用序号（同日同代码从 1 起；**只认 .json**，.md 是侧车）。
/// 纯函数（输入是名字列表）→ 单测可直接锁死"只增不覆盖"的核心判据。
fn next_seq(names: &[String], prefix: &str) -> u32 {
    let mut max = 0u32;
    for n in names {
        let Some(rest) = n.strip_prefix(prefix) else {
            continue;
        };
        let Some(num) = rest.strip_suffix(".json") else {
            continue;
        };
        if num.is_empty() || !num.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        if let Ok(v) = num.parse::<u32>() {
            max = max.max(v);
        }
    }
    max + 1
}

/// 台账主干里的序号（'YYYY-MM-DD-<code>-<seq>' 的最后一段）。
fn seq_of_stem(stem: &str) -> u32 {
    stem.rsplit('-')
        .next()
        .and_then(|s| s.parse().ok())
        .unwrap_or(0)
}

/// 决定回填文件是否属于该建议卡：stem 相等，或以 stem 开头且**下一个字符不是数字**
/// —— 否则 ...-1 会误吞 ...-11 的决定文件（是真实错配，不是洁癖）。
fn decision_matches(decision_stem: &str, advice_stem: &str) -> bool {
    if advice_stem.is_empty() {
        return false;
    }
    match decision_stem.strip_prefix(advice_stem) {
        None => false,
        Some(rest) => rest
            .bytes()
            .next()
            .map(|b| !b.is_ascii_digit())
            .unwrap_or(true),
    }
}

/// 原子写：先写 <path>.tmp，sync 落盘，再 rename 覆盖（与 archive-month 同口径）。
/// 失败一律返回 Err（由调用方决定是否致命）—— 台账写失败**不许**影响建议输出。
fn atomic_write(path: &Path, content: &str) -> Result<(), String> {
    if let Some(par) = path.parent() {
        std::fs::create_dir_all(par).map_err(|e| format!("建目录 {} 失败：{e}", par.display()))?;
    }
    let tmp = PathBuf::from(format!("{}.tmp", path.display()));
    std::fs::write(&tmp, content).map_err(|e| format!("写临时文件 {} 失败：{e}", tmp.display()))?;
    // rename 前强制落盘（断电窗口只剩这一道防线；Windows 上 sync_all 需要写句柄）
    let synced = std::fs::OpenOptions::new()
        .write(true)
        .open(&tmp)
        .and_then(|f| f.sync_all());
    if let Err(e) = synced {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("sync {} 失败：{e}", tmp.display()));
    }
    if let Err(e) = std::fs::rename(&tmp, path) {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("rename 到 {} 失败：{e}", path.display()));
    }
    Ok(())
}

/// 已抢占的台账序号（占位文件已建，内容待写）。
struct LedgerReservation {
    stem: String,
    json_path: PathBuf,
    md_path: PathBuf,
}

/// 抢占一个台账序号：create_new 成功才算这个序号是我们的（**已存在即换下一个序号**，
/// 并发下也不会覆盖已有台账）。拆成 reserve/commit 两段，是因为 JSON 明细里要回显
/// stem 与路径，而内容又必须落进文件本身（循环依赖）。
fn reserve_advise_log(log_dir: &Path, date: &str, code: &str) -> Result<LedgerReservation, String> {
    std::fs::create_dir_all(log_dir)
        .map_err(|e| format!("建台账目录 {} 失败：{e}", log_dir.display()))?;
    let names: Vec<String> = std::fs::read_dir(log_dir)
        .map_err(|e| format!("读台账目录 {} 失败：{e}", log_dir.display()))?
        .flatten()
        .map(|e| e.file_name().to_string_lossy().to_string())
        .collect();
    let prefix = format!("{date}-{}-", safe_token(code));
    let mut seq = next_seq(&names, &prefix);
    for _ in 0..MAX_SEQ_TRIES {
        let stem = log_stem(date, code, seq);
        let json_path = log_dir.join(format!("{stem}.json"));
        let md_path = log_dir.join(format!("{stem}.md"));
        if json_path.exists() || md_path.exists() {
            seq += 1;
            continue;
        }
        match std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&json_path)
        {
            Ok(_) => {
                return Ok(LedgerReservation {
                    stem,
                    json_path,
                    md_path,
                });
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => seq += 1,
            Err(e) => return Err(format!("占位 {} 失败：{e}", json_path.display())),
        }
    }
    Err(format!("连续 {MAX_SEQ_TRIES} 个序号都被占用，放弃落盘"))
}

/// 写入台账：**人读版先写、机器版最后**（机器版存在即代表这条台账完整）。
/// 任一步失败都返回 Err 并清掉残件（含 reserve 留下的空 .json）。
fn commit_advise_log(
    res: &LedgerReservation,
    json_text: &str,
    md_text: &str,
) -> Result<(), String> {
    if let Err(e) = atomic_write(&res.md_path, md_text) {
        let _ = std::fs::remove_file(&res.json_path);
        return Err(format!("人读版：{e}"));
    }
    if let Err(e) = atomic_write(&res.json_path, json_text) {
        let _ = std::fs::remove_file(&res.json_path);
        let _ = std::fs::remove_file(&res.md_path);
        return Err(format!("机器版：{e}"));
    }
    Ok(())
}

/// 人读版 .md：**带 frontmatter 的卡** + 与屏幕输出逐字一致的正文（同一份捕获字节流）。
///
/// frontmatter 的三条硬要求（2026-10-06 lead 定案，勿删）：
///   ① 首行必须是 ---，且必须能被 parse_card 解析 —— 否则就是「磁盘有、CLI 静默丢」的丢卡；
///   ② kb_index: false —— 台账是事件流，**显式声明**不进 kb search 检索面（读取侧据此排除）；
///   ③ source.kind/ref 必填（§7(a)）：ref 指向同名 .json 机器版，来源可追。
fn advise_md(ledger: &Value, human: &str) -> String {
    let s = |k: &str| {
        ledger
            .get(k)
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string()
    };
    let br = ledger
        .get("baserate_enabled")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let stem = s("stem");
    let at = s("advised_at");
    let date = s("advice_date");
    let asof = s("as_of");
    let code = s("ts_code");
    let dir = s("dir");
    let verdict = s("verdict");
    let json = s("log_path");
    format!(
        "---\n\
         id: ADV-{stem}\n\
         title: 建议台账 {code} {dir} 基准日 {asof}（{verdict}）\n\
         level: inform\n\
         kb_index: false\n\
         tags: [建议台账, {code}, {dir}]\n\
         date: {date}\n\
         ts_code: {code}\n\
         dir: {dir}\n\
         as_of: {asof}\n\
         verdict: {verdict}\n\
         baserate_enabled: {br}\n\
         log_path: {json}\n\
         source:\n  kind: self\n  ref: {json}\n  fetched_at: {at}\n\
         volatile: true\n\
         ---\n\n\
         # 建议台账 {stem}\n\n\
         - 建议时间：{at}\n\
         - 基准日：{asof}（复查按**这个日期**算 D+N，不读系统时钟）\n\
         - 标的 / 方向：{code} / {dir}\n\
         - 结论：{verdict}\n\
         - 机器版：{json}\n\
         - 复查：md_tools kb review（D+1/D+5/D+20，交易日口径）\n\n---\n\n{human}"
    )
}

/// 一条已落盘的建议台账（从 .json 读回的够用字段）。
#[derive(Debug, Clone, Default)]
struct LedgerEntry {
    stem: String,
    seq: u32,
    advice_date: String,
    advised_at: String,
    as_of: String,
    code: String,
    dir: String,
    verdict: String,
    stop: Option<f64>,
    /// 决定回填内容（首个非空行）；None = 用户还没回填。
    decision: Option<String>,
    path: PathBuf,
}

fn parse_advise_log(path: &Path) -> Result<LedgerEntry, String> {
    let raw = std::fs::read_to_string(path).map_err(|e| format!("读失败：{e}"))?;
    let v: Value = serde_json::from_str(&raw).map_err(|e| format!("JSON 解析失败：{e}"))?;
    let data = v
        .get("data")
        .ok_or("缺 data 段（不是 kb advise 的 envelope）")?;
    let l = data.get("ledger").cloned().unwrap_or(Value::Null);
    let gs = |k: &str| l.get(k).and_then(Value::as_str).map(|s| s.to_string());
    let stem = path
        .file_stem()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_default();
    // 兜底：ledger 段缺失时退回 envelope 顶部字段（前向兼容手工改过的台账）
    let as_of = gs("as_of")
        .or_else(|| data.get("as_of").and_then(Value::as_str).map(String::from))
        .unwrap_or_default();
    let code = gs("ts_code")
        .or_else(|| {
            data.pointer("/parsed/code")
                .and_then(Value::as_str)
                .map(String::from)
        })
        .unwrap_or_default();
    let dir = gs("dir")
        .or_else(|| {
            data.pointer("/parsed/dir")
                .and_then(Value::as_str)
                .map(String::from)
        })
        .unwrap_or_default();
    let advice_date = gs("advice_date")
        .filter(|s| !s.is_empty())
        .or_else(|| stem.get(0..10).map(String::from))
        .unwrap_or_default();
    Ok(LedgerEntry {
        seq: seq_of_stem(&stem),
        advice_date,
        advised_at: gs("advised_at").unwrap_or_default(),
        as_of,
        code,
        dir,
        verdict: gs("verdict")
            .or_else(|| {
                data.get("verdict")
                    .and_then(Value::as_str)
                    .map(String::from)
            })
            .unwrap_or_default(),
        stop: data.pointer("/parsed/stop").and_then(Value::as_f64),
        decision: None,
        path: path.to_path_buf(),
        stem,
    })
}

/// 从决定文件全文里取人读摘要（首个有效行）。
///
/// ⚠ 必须先跳过 frontmatter：决定文件以 --- 开头，而 ---
/// 既非空也不以 '#' 开头，故原实现会把它当成决定内容。
/// 实测症状：kb review 的「决定」列全部显示 --- ，归因直接失效
/// （2026-10-06 端到端实测抓到，不是理论问题）。顺带跳过 *** 分隔行。
fn decision_note(text: &str) -> String {
    let mut in_fm = false;
    for (i, raw) in text.lines().enumerate() {
        let l = raw.trim();
        if i == 0 && l == "---" {
            in_fm = true;
            continue;
        }
        if in_fm {
            if l == "---" {
                in_fm = false;
            }
            continue;
        }
        if l.is_empty() || l.starts_with("#") || l == "---" || l == "***" {
            continue;
        }
        return l.to_string();
    }
    String::new()
}
/// 决定回填文件：文件名（去扩展名）+ 首个非空非注释行（人读摘要）。
/// V0 没有程序写方 —— 用户手写一句「我做了 / 我没做」进 90-日志/决定/。
fn read_decisions(dir: &Path) -> Vec<(String, String)> {
    let mut v = Vec::new();
    let Ok(rd) = std::fs::read_dir(dir) else {
        return v;
    };
    for e in rd.flatten() {
        let p = e.path();
        if !p.is_file() {
            continue;
        }
        let stem = p
            .file_stem()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        if stem.is_empty() {
            continue;
        }
        // ⚠️ 必须**先跳过 frontmatter**：决定文件以 `---` 开头，而 `---`
        // 既非空也不以 # 开头 ⇒ 原实现会把 `---` 当成决定内容。
        // 实测症状：kb review 的「决定」列全部显示 `---`，归因直接失效
        // （2026-10-06 端到端实测抓到，不是理论问题）。
        // 顺带跳过 `---` 与 `***` 分隔行：它们是排版，不是内容。
        let note = std::fs::read_to_string(&p)
            .map(|t| decision_note(&t))
            .unwrap_or_default();
        v.push((stem, note));
    }
    v.sort();
    v
}

/// 扫台账目录 →（按 建议日/代码/序号 升序的条目，告警列表）。
/// 只认 .json（.md 是侧车）；*.json.tmp 是中断残件 —— 跳过但**不静默**（进告警）。
fn read_ledger(log_dir: &Path, decision_dir: &Path) -> (Vec<LedgerEntry>, Vec<String>) {
    let mut warns = Vec::new();
    let mut entries: Vec<LedgerEntry> = Vec::new();
    if let Ok(rd) = std::fs::read_dir(log_dir) {
        for e in rd.flatten() {
            let p = e.path();
            if !p.is_file() {
                continue;
            }
            let name = e.file_name().to_string_lossy().to_string();
            if name.ends_with(".json.tmp") {
                warns.push(format!("残留的未完成台账（跳过）：{}", p.display()));
                continue;
            }
            if !name.ends_with(".json") {
                continue;
            }
            match parse_advise_log(&p) {
                Ok(ent) => entries.push(ent),
                Err(err) => warns.push(format!("台账 {} 不可用：{err}", p.display())),
            }
        }
    }
    // 目录不存在 = 还没有台账，不是错误（不刷 WARN）
    let decisions = read_decisions(decision_dir);
    for ent in &mut entries {
        ent.decision = decisions
            .iter()
            .find(|(stem, _)| decision_matches(stem, &ent.stem))
            .map(|(_, note)| note.clone());
    }
    entries.sort_by(|a, b| (&a.advice_date, &a.code, a.seq).cmp(&(&b.advice_date, &b.code, b.seq)));
    (entries, warns)
}

/// 市场交易日历（**升序**）自 since 起（含）。与 market_calendar 同源同口径
/// （全市场 trade_date 去重），只是窗口化：复查要的是「基准日之后的交易日序列」，
/// 而 market_calendar 只给最近 n 天。
fn market_calendar_since(conn: &Connection, since: &str) -> Option<Vec<String>> {
    let sql = "SELECT DISTINCT CAST(trade_date AS VARCHAR) AS d FROM day_adj \
               WHERE trade_date >= CAST(? AS DATE) ORDER BY d";
    let mut st = conn.prepare(sql).ok()?;
    let rows = st.query_map([since], |r| r.get::<_, String>(0)).ok()?;
    let mut v = Vec::new();
    for x in rows {
        v.push(x.ok()?);
    }
    Some(v)
}

/// 单个条目的到期表（**纯函数**：日历与基准日都由调用方给出，"今天"不参与判定）。
/// 返回每个窗口的 (h, 是否到期, 到期日)；到期 = 基准日之后至少有 h 个交易日。
fn horizon_schedule(cal_asc: &[String], as_of: &str) -> Vec<(usize, bool, Option<String>)> {
    let after: Vec<&String> = cal_asc.iter().filter(|d| d.as_str() > as_of).collect();
    HORIZONS
        .iter()
        .map(|h| {
            if after.len() >= *h {
                (*h, true, Some(after[*h - 1].clone()))
            } else {
                (*h, false, None)
            }
        })
        .collect()
}

/// 前瞻收益 = D+N 收盘 / 基准日收盘 - 1（**都用 day_adj 后复权价**，口径 1）。
fn forward_ret(px: &HashMap<String, f64>, as_of: &str, due: Option<&str>) -> Option<f64> {
    let base = *px.get(as_of)?;
    let end = *px.get(due?)?;
    if base > 0.0 {
        Some(end / base - 1.0)
    } else {
        None
    }
}

/// 方向是否命中：long 涨才算对、short 跌才算对；watch 无方向 → None（不计入命中率）。
fn direction_hit(dir: &str, ret: f64) -> Option<bool> {
    match dir {
        "long" => Some(ret > 0.0),
        "short" => Some(ret < 0.0),
        _ => None,
    }
}

/// 取某标的一组交易日的后复权收盘价（一次查回全部所需日期，避免每条卡 4 次往返）。
/// 查不到价格不是错误：停牌/退市当天没有 bar → 该窗口记「无数据」（fail-closed，不插值）。
fn load_closes(conn: &Connection, code: &str, dates: &[String]) -> HashMap<String, f64> {
    let mut m = HashMap::new();
    if dates.is_empty() {
        return m;
    }
    let code_s = code.to_string();
    let mut params: Vec<&dyn duckdb::ToSql> = Vec::with_capacity(dates.len() + 1);
    params.push(&code_s);
    for d in dates {
        params.push(d);
    }
    let ph = vec!["?"; dates.len()].join(",");
    let sql = format!(
        "SELECT CAST(trade_date AS VARCHAR) AS d, close FROM day_adj \
         WHERE ts_code = ? AND CAST(trade_date AS VARCHAR) IN ({ph})"
    );
    let Ok(mut st) = conn.prepare(&sql) else {
        return m;
    };
    let Ok(rows) = st.query_map(params.as_slice(), |r| {
        Ok((r.get::<_, String>(0)?, r.get::<_, Option<f64>>(1)?))
    }) else {
        return m;
    };
    for x in rows.flatten() {
        if let Some(c) = x.1 {
            m.insert(x.0, c);
        }
    }
    m
}

/// 一个前瞻窗口的汇总（只统计方向性条目 long/short；watch 单列，不计入命中率）。
#[derive(Debug, Clone, Default)]
struct HorizonStat {
    h: usize,
    n: i64,
    n_watch: i64,
    n_nodata: i64,
    hit: f64,
    mean: f64,
    median: f64,
    worst: f64,
    best: f64,
}

/// 上中位数（与 event_study 的 v[n/2] 同口径，**不是**偶数样本取平均）。
fn median_upper(sorted: &[f64]) -> f64 {
    sorted[sorted.len() / 2]
}

fn summarize(h: usize, vals: &[(String, f64)], n_watch: i64, n_nodata: i64) -> HorizonStat {
    let mut st = HorizonStat {
        h,
        n: vals.len() as i64,
        n_watch,
        n_nodata,
        hit: f64::NAN,
        mean: f64::NAN,
        median: f64::NAN,
        worst: f64::NAN,
        best: f64::NAN,
    };
    if vals.is_empty() {
        return st;
    }
    let n = vals.len();
    st.mean = vals.iter().map(|(_, r)| *r).sum::<f64>() / n as f64;
    st.hit = vals
        .iter()
        .filter(|(d, r)| direction_hit(d, *r) == Some(true))
        .count() as f64
        / n as f64;
    let mut v: Vec<f64> = vals.iter().map(|(_, r)| *r).collect();
    v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    st.median = median_upper(&v);
    st.worst = v[0];
    st.best = v[n - 1];
    st
}

fn disconfirm(pat: Option<Pattern>, m: &MarketCtx, min_n: i64, skewed: bool) -> Vec<String> {
    let mut v = Vec::new();
    if skewed {
        v.push(
            "最可能错在**基率被极值主导**：均值与中位数符号相反 ⇒ 收益分布严重偏态".to_string()
                + "（仙股/退市壳/重组暴涨混杂）。这种基率只能看分布形状，不能当方向依据。",
        );
    }
    if min_n > 0 && min_n < MIN_SAMPLE {
        v.push(format!(
            "最可能错在**样本太小**：形态样本 N={min_n} < {MIN_SAMPLE}，均值无统计意义。"
        ));
    }
    if m.vol60_rank.is_finite() && m.vol60_rank >= 0.90 {
        v.push("最可能错在**波动率处于高分位**：历史高分位后波动本身放大，任何方向的前瞻收益都被噪声主导。".into());
    }
    if m.dd250 <= -0.20 {
        v.push("最可能错在**把下跌当机会**：深度回撤既可能是错杀，也可能是基本面恶化；本工具不读财报，无法区分。".into());
    }
    match pat {
        Some(Pattern::Breakout) => v.push(
            "最可能错在**追高**：突破形态在拥挤交易里失败率显著上升，而本工具看不到持仓拥挤度。"
                .into(),
        ),
        Some(Pattern::VolExtreme) => v.push(
            "最可能错在**把波动当危险**：高波动率不等于负收益，长期上行趋势里高波动可以持续。"
                .into(),
        ),
        _ => {}
    }
    if v.is_empty() {
        v.push("本次未触发已知的反向模式；但**样本与切法**仍是最弱环节（见 caveats）。".into());
    }
    v
}

#[allow(clippy::too_many_arguments)]
fn render_advise(
    a: &AdviseArgs,
    verdict: &str,
    m: &MarketCtx,
    pat: Option<Pattern>,
    br: &[BrRow],
    base: &[BrRow],
    stability: &[Stability],
    ref_date: &str,
    n_future: usize,
    n_valid_to: usize,
    // KB-1：证据面漏斗（池大小 / 是否打满）—— 人读视图要显式报出
    n_pool_fetched: usize,
    pool_exhausted: bool,
    rules: &[RuleHit],
    ev: &[Value],
    inf: &[Value],
    min_n: i64,
    skewed: bool,
    baserate_on: bool,
) {
    let nf = |v: f64, d: usize| -> String {
        if v.is_finite() {
            format!("{v:.d$}")
        } else {
            "—".into()
        }
    };
    out("");
    out("══════════════════════════════════════════════════════════════");
    out(&format!(
        "  投研建议｜{}　方向 {}　基准日 {}",
        a.code,
        a.dir,
        if m.as_of.is_empty() {
            "未知"
        } else {
            &m.as_of
        }
    ));
    out("══════════════════════════════════════════════════════════════");
    out(&format!(
        "  你的理由：{}",
        if a.reason.is_empty() {
            "(未提供)"
        } else {
            &a.reason
        }
    ));
    out("");
    out(&format!("  【结论】{}", verdict_label(verdict)));
    if verdict == "reject" {
        out("         → 触及底线集（未签字，DEC-4）。补齐缺项才有资格谈方向。");
    } else if verdict == "insufficient" {
        out("         → 证据不足。**不给方向性建议**（这是设计，不是故障）。");
    }
    out("");
    out("  【当下市场状态（数据，非叙事）】");
    out(&format!(
        "    真实价 {}　20日线偏离 {:+.2}%　250日回撤 {:+.2}%　RSI6 {}",
        nf(m.raw_close, 2),
        m.close_vs_ma20 * 100.0,
        m.dd250 * 100.0,
        nf(m.rsi6, 1)
    ));
    out(&format!(
        "    近5/20/60日 {:+.2}%/{:+.2}%/{:+.2}%　60日年化波动率 {}%（近3年分位 {}）",
        m.ret_5 * 100.0,
        m.ret_20 * 100.0,
        m.ret_60 * 100.0,
        nf(m.vol60 * 100.0, 1),
        nf(m.vol60_rank, 2)
    ));
    out(&format!(
        "    量比(5/60) {}　全市场上涨家数占比 {}（{} 行 / 全市场 {} 只）",
        nf(m.vol_ratio, 2),
        nf(m.breadth_up, 3),
        m.breadth_rows,
        m.universe_n
    ));
    out("");
    match pat {
        Some(p) => {
            out(&format!("  【形态切分】{}　（{}）", p.key(), p.label()));
            out(
                "    样本区间：近 9 年；口径：固定持有期（事件后第 N 个**交易日**），标的域 = 上市满 260 个交易日的全部标的",
            );
            for r in br {
                out(&format!(
                    "    {}　N={}",
                    pad_r(&format!("{}日", r.horizon), 6),
                    r.n
                ));
                out(&format!(
                    "        形态　胜率 {}　中位 {:+.2}%　p25 {:+.2}%　p90 {:+.2}%　最差 {:+.2}%　最好 {:+.2}%",
                    nf(r.hit, 3),
                    r.median * 100.0,
                    r.p25 * 100.0,
                    r.p90 * 100.0,
                    r.worst * 100.0,
                    r.best * 100.0
                ));
                if let Some(b) = base.iter().find(|x| x.horizon == r.horizon) {
                    out(&format!(
                        "        基准　胜率 {}　中位 {:+.2}%　p25 {:+.2}%　p90 {:+.2}%",
                        nf(b.hit, 3),
                        b.median * 100.0,
                        b.p25 * 100.0,
                        b.p90 * 100.0
                    ));
                    let d_hit = (r.hit - b.hit) * 100.0;
                    let d_med = (r.median - b.median) * 100.0;
                    out(&format!(
                        "        增量　胜率 {:+.2}pp　中位 {:+.2}pp　{}",
                        d_hit,
                        d_med,
                        if d_hit.abs() < 1.0 && d_med.abs() < 0.2 {
                            "← **与「随便买」无异，本形态无增量**"
                        } else {
                            ""
                        }
                    ));
                    if let Some(st) = stability.iter().find(|t| t.horizon == r.horizon) {
                        out(&format!(
                            "        稳定性　前半段 {:+.2}pp（N={}）　后半段 {:+.2}pp（N={}）　{}",
                            st.edge_a_pp,
                            st.n_a,
                            st.edge_b_pp,
                            st.n_b,
                            if st.same_direction() {
                                "→ 同向"
                            } else {
                                "→ **不稳定：前后半段符号相反，该增量不可采信**"
                            }
                        ));
                    }
                }
            }
            out(
                "    ⚠️ 均值不单列：实测 D+20 的 best=+597% / worst=-96%，均值被极值主导，看中位与分位。",
            );
            out("    基准 = 同期同标的域**不施加形态谓词**的全部 bar（这才是「随便买」的对照）。");
            // D5 幸存者偏差：修不了，但必须**说给看数字的人**听。
            // 它原先只在 JSON 的 caveats 里 —— 而它直接决定这些数字能不能信。
            out("    ⚠ 幸存者偏差（无法修正）：biz.day_adj 只含**当前仍在库的标的**，");
            out("       退市/被吸收合并的标的不在内 ⇒ 这些分布**天然偏乐观**。");
            out(
                "    ⚠️ 统计告警：同一标的在时间上高度相关，**有效独立样本远少于 N**，几个 pp 的胜率增量在独立性不成立时可能只是噪声（**分部稳定性检验已自动化**，见上一行）。",
            );
            if min_n < MIN_SAMPLE {
                out(&format!(
                    "    ⚠️ 最小样本 N={min_n} < {MIN_SAMPLE} → 判 insufficient，均值不构成依据。"
                ));
            }
        }
        None => {
            if baserate_on {
                out(
                    "  【形态切分】未命中任何已定义形态（A1 超跌 / A2 放量突破 / A3 波动率极端）→ 无基率可算。",
                );
            } else {
                // 必须把「我关了」和「没命中」分开说 —— 否则等于用沉默骗人。
                out(
                    "  【形态切分】基率**已关闭**（不是没命中 —— 是人为选择，2026-10-06 本人拍定）。",
                );
                out("    原因：实测原口径用「下一个同类事件」当持有期末，两事件最大间隔 2003 天，");
                out("报出的极值实为跨年总涨跌 ⇒ 均值不可信。**口径已修**（固定持有期）。");
                out("    复核口径请显式加 --with-baserate；**不得据此下单**。");
            }
        }
    }
    out("");
    out("  【底线集裁决（未签字，DEC-4）】");
    for r in rules {
        out(&format!(
            "    [{}] {} {}",
            if r.passed { "✓" } else { "✗" },
            r.id,
            r.title
        ));
        out(&format!("         {}", r.detail));
    }
    if !ev.is_empty() {
        out("");
        out(&format!("  【知识库证据（decide 级 {} 条）】", ev.len()));
        for h in ev {
            out(&format!(
                "    · {} {}　已签字={}",
                h["id"], h["title"], h["signed"]
            ));
            out(&format!("      来源 {}", h["source"]));
            out(&format!(
                "      {}",
                shelf_life_label(shelf_life_days(
                    h["review_by"].as_str().unwrap_or(""),
                    ref_date
                ))
            ));
        }
    }
    out("");
    out(&format!(
        "  【背景（inform 级 {} 条，不构成买卖理由）】",
        inf.len()
    ));
    if inf.is_empty() {
        out("    （无命中——库还没建或该主题不在库中）");
    }
    // 🔴 KB-1（2026-10-08 审查残留）：漏斗读数**任何时候都要报**（原先只在 inform 全空时打印）
    // —— 静默少给等于骗人（硬性约定）：合规卡有 45 条而只端 3 条时，必须让人看见"被滤了多少"。
    if n_future > 0 || n_valid_to > 0 || pool_exhausted {
        out(&format!(
            "    ⏳ 证据面漏斗：命中池 {} 条 → 时点闸门滤掉 {} 条（防前视）、失效线滤掉 {} 条 → 采用 {} 条{}",
            n_pool_fetched,
            n_future,
            n_valid_to,
            ev.len() + inf.len(),
            if pool_exhausted {
                "（**池已打满，池外可能还有合规卡**：要更多用 `kb search`）"
            } else {
                ""
            }
        ));
    }
    for h in inf {
        out(&format!("    · {} {}", h["title"], h["source"]));
        // 保质期按**基准日**判（不是今天）—— 回测到 2019 年时，2019 年的研报并没有过期。
        let sl = shelf_life_label(shelf_life_days(
            h["review_by"].as_str().unwrap_or(""),
            ref_date,
        ));
        if !sl.is_empty() {
            out(&format!("      ⏳ {sl}"));
        }
        if let Some(s) = h["snippet"].as_str()
            && !s.is_empty()
        {
            out(&format!("      {}", trunc(s, 90)));
        }
    }
    out("");
    out("  【这条建议最可能错在哪】");
    for d in disconfirm(pat, m, min_n, skewed) {
        out(&format!("    · {d}"));
    }
    out("");
    out("  【来源标注（DEC-10/Q14：外部与本机实测必须分开）】");
    out(&format!(
        "    [本机实测] 市场状态 —— biz.day_adj，基准日 {}",
        m.as_of
    ));
    if baserate_on {
        out("    [本机实测] 基率 —— 本次已启用（口径：固定持有期 + 全市场基准对照）");
    } else {
        out("    [未启用] 基率 —— 默认关闭（人为选择）；本次输出不含任何基率数字");
    }
    out("    [知识库]   规则与背景 —— 见上方 id / 来源指针");
    out("    [外部]     本次未联网；若联网会显式标 [外部: URL + 抓取时间]");
    out("");
}

/// 结论的**短标签**（4~8 显示宽度）。
///
/// 为什么单列一个：`verdict_label` 是给单条模式讲道理用的（最长「证据不足（不给方向性建议）」=24 宽），
/// 塞进批量表格会撑爆列宽、把后面几列顶歪（硬性约定 3 要求按显示宽度对齐）。
/// 短标签只回答「过没过」，理由在「未通过的底线集」列里逐条给出。
fn verdict_short(v: &str) -> &'static str {
    match v {
        "pass" => "放行",
        "warn" => "注意",
        "reject" => "拒绝",
        "insufficient" => "证据不足",
        _ => "?",
    }
}
fn verdict_label(v: &str) -> &'static str {
    match v {
        "pass" => "通过（未触及底线）",
        "warn" => "注意（有可算基率，但存在明确反向风险）",
        "reject" => "拒绝（触及底线集）",
        _ => "证据不足（不给方向性建议）",
    }
}

/// 归因判据用的前瞻窗口（**交易日**）。
///
/// 为什么固定 D+5：换窗口会让不同行的结论不可比；要别的窗口请显式改这个常量并重跑全部历史
/// （与 DEC-9「同一规则参数修订上限 2 次」同一纪律）。
const ATTRIB_HORIZON: usize = 5;

/// 一条建议的归因分类。
///
/// 为什么必须有它：`kb review` 能算真实收益、但**没有「你做没做」就分不清四种错** ——
/// 规则错（建议本身错且你照做了）/ 执行错（建议对但你没做）/ 数据过期 / 不可预测，
/// 四种混成一种就无法改进任何一条规则。这是 DEC 里「归因闭环」的核心。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Attribution {
    /// 规则对 + 做了：规则有效且执行到位
    RightDone,
    /// 规则对 + 没做：**执行错（错失利润）**
    RightMissed,
    /// 规则错 + 做了：**规则错（真金白银的亏损）**
    WrongDone,
    /// 规则错 + 没做：规则错，但这次**回避了损失**
    WrongAvoided,
    /// 决定缺失：**无法归因** —— 这就是「做没做」必须落盘的唯一理由
    NoDecision,
    /// `watch` 方向：不给方向 ⇒ 不判对错（不能拿它充命中率）
    WatchOnly,
    /// 未到期 / 停牌取不到收益：待观察（fail-closed，不猜）
    Pending,
}

/// 判定「做没做」。容忍 `kb decide` 写侧的「已做/未做」与用户手写的「我做了/我没做」。
/// 认不出来一律 None ⇒ 归为**无法归因**，不许默认成「做了」。
fn decision_done(note: &str) -> Option<bool> {
    let t = note.trim();
    if t.is_empty() {
        return None;
    }
    for p in ["已做", "我做了", "做了", "执行了", "已执行"] {
        if t.starts_with(p) {
            return Some(true);
        }
    }
    for p in ["未做", "没做", "我没做", "未执行", "没执行"] {
        if t.starts_with(p) {
            return Some(false);
        }
    }
    None
}

/// 归因分类（**纯函数，可单测**）：方向命中 × 做没做。
fn classify_attribution(dir: &str, ret: Option<f64>, decision: Option<&str>) -> Attribution {
    let Some(r) = ret else {
        return Attribution::Pending;
    };
    let Some(hit) = direction_hit(dir, r) else {
        // watch：不给方向，不判对错。
        return Attribution::WatchOnly;
    };
    match decision.and_then(decision_done) {
        None => Attribution::NoDecision,
        Some(true) if hit => Attribution::RightDone,
        Some(true) => Attribution::WrongDone,
        Some(false) if hit => Attribution::RightMissed,
        Some(false) => Attribution::WrongAvoided,
    }
}

/// 归因汇总（2×2 + 三类不可归因）。
#[derive(Debug, Default, Clone)]
struct AttributionTally {
    right_done: usize,
    right_missed: usize,
    wrong_done: usize,
    wrong_avoided: usize,
    no_decision: usize,
    watch_only: usize,
    pending: usize,
}

impl AttributionTally {
    fn add(&mut self, a: Attribution) {
        match a {
            Attribution::RightDone => self.right_done += 1,
            Attribution::RightMissed => self.right_missed += 1,
            Attribution::WrongDone => self.wrong_done += 1,
            Attribution::WrongAvoided => self.wrong_avoided += 1,
            Attribution::NoDecision => self.no_decision += 1,
            Attribution::WatchOnly => self.watch_only += 1,
            Attribution::Pending => self.pending += 1,
        }
    }
    fn total(&self) -> usize {
        self.right_done
            + self.right_missed
            + self.wrong_done
            + self.wrong_avoided
            + self.no_decision
            + self.watch_only
            + self.pending
    }
    /// 可归因样本数（有方向、有收益、有决定）= 2×2 表的总数。
    fn attributable(&self) -> usize {
        self.right_done + self.right_missed + self.wrong_done + self.wrong_avoided
    }
}

// ---------------------------------------------------------------- CLI：台账清单 / 到期复查

/// 一条建议卡的复查行（到期表 + 取到的前瞻收益）。
struct ReviewRow {
    entry: LedgerEntry,
    /// 基准日是否可解析（不可解析 = 无法判到期，fail-closed，不猜）。
    base_ok: bool,
    horizons: Vec<HorizonOut>,
}

#[derive(Debug, Clone)]
struct HorizonOut {
    h: usize,
    matured: bool,
    due: Option<String>,
    ret: Option<f64>,
    hit: Option<bool>,
}

struct ListArgs {
    json: bool,
    days: Option<i64>,
    /// 月度报告：只留**建议日**落在该月的卡（`YYYY-MM`）。与 --days 互斥。
    month: Option<String>,
    /// 把报告落盘成 markdown（`90-日志/月报/YYYY-MM.md`）。需配合 --month。
    write: bool,
}

fn parse_list_args(args: &[String], cmd: &str) -> Result<ListArgs, Box<dyn std::error::Error>> {
    let mut a = ListArgs {
        json: args.iter().any(|x| x == "--json"),
        days: None,
        month: None,
        write: args.iter().any(|x| x == "--write"),
    };
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--json" => i += 1,
            "--write" => i += 1,
            "--month" => {
                let v = take_val(args, i + 1, "--month")?.to_string();
                // 严格 YYYY-MM —— 松校验会让 "2026-1" 静默匹配不到任何卡：
                // 用户看到的是「本月 0 条」，而不是「你参数写错了」。
                let b = v.as_bytes();
                let ok = v.len() == 7
                    && b[4] == b'-'
                    && b[..4].iter().all(u8::is_ascii_digit)
                    && b[5..].iter().all(u8::is_ascii_digit);
                if !ok {
                    return Err(format!("bad_args: --month 必须是 YYYY-MM，实际 {v:?}").into());
                }
                a.month = Some(v);
                i += 2;
            }
            "--vault" => i += 2,
            "--days" => {
                let v: i64 = take_val(args, i + 1, "--days")?
                    .parse()
                    .map_err(|_| "bad_args: --days 非整数")?;
                if v < 0 {
                    return Err("bad_args: --days 不能为负".into());
                }
                a.days = Some(v);
                i += 2;
            }
            other => return Err(format!("bad_args: kb {cmd} 未知参数 {other}").into()),
        }
    }
    Ok(a)
}

/// 月度报告正文（markdown）。**只写算得出来的事实**，算不出来的显式写「样本不足」——
/// 报告的价值在于留痕，不在于好看。
fn month_report_md(
    month: &str,
    n_rows: usize,
    n_matured: usize,
    stats: &[HorizonStat],
    t: &AttributionTally,
    n_missing: usize,
) -> String {
    let mut m = String::new();
    m.push_str(&format!("# 月度归因报告 {month}\n\n"));
    m.push_str("> 由 `md_tools kb review --month --write` 生成（运行记录，**不是知识卡**：\n");
    m.push_str("> `kb_index: false` ⇒ 不进检索面，但仍计入库）。\n\n");
    m.push_str(&format!(
        "- 本月建议 **{n_rows}** 条｜至少一个窗口到期 {n_matured} 条｜决定未回填 {n_missing} 条\n"
    ));
    m.push_str("\n## 前瞻收益（只统计 long/short；watch 无方向不计入命中率）\n\n");
    m.push_str("| 前瞻 | N | watch | 无数据 | 命中率 | 均值 | 中位 | 最差 |\n|:--|--:|--:|--:|--:|--:|--:|--:|\n");
    for s in stats {
        let hr = if s.n > 0 {
            format!("{:.1}%", s.hit * 100.0)
        } else {
            "—".to_string()
        };
        m.push_str(&format!(
            "| D+{} | {} | {} | {} | {} | {} | {} | {} |\n",
            s.h,
            s.n,
            s.n_watch,
            s.n_nodata,
            hr,
            fmt_pct(s.mean),
            fmt_pct(s.median),
            fmt_pct(s.worst)
        ));
    }
    m.push_str(&format!(
        "\n## 归因（D+{} 个交易日；方向命中 × 做没做）\n\n",
        ATTRIB_HORIZON
    ));
    m.push_str("|  | 做了 | 没做 |\n|:--|--:|--:|\n");
    m.push_str(&format!(
        "| **建议对** | {} | {} 执行错 |\n",
        t.right_done, t.right_missed
    ));
    m.push_str(&format!(
        "| **建议错** | {} 规则错 | {} 避损 |\n\n",
        t.wrong_done, t.wrong_avoided
    ));
    m.push_str(&format!(
        "- 可归因 {} 条｜watch 不给方向 {} 条｜**决定缺失（无法归因）{} 条**｜未到期 {} 条\n",
        t.attributable(),
        t.watch_only,
        t.no_decision,
        t.pending
    ));
    // 判读照实说 —— 样本不足时**不许**写成「规则没问题」。
    m.push_str("\n## 判读\n\n");
    if t.attributable() == 0 {
        m.push_str(
            "- 可归因样本为 0：**现在还得不出任何关于规则的结论**（不是「规则没问题」）。\n",
        );
    } else if t.right_missed > t.wrong_done {
        m.push_str("- **主要问题是执行**：规则说得对但没照做 —— 先修执行纪律，别急着改规则。\n");
    } else if t.wrong_done > t.right_missed {
        m.push_str("- **主要问题是规则**：照做了却亏 —— 该收紧规则，而不是怪自己没执行。\n");
    } else {
        m.push_str("- 规则错与执行错相当，**样本还小，别急着下结论**。\n");
    }
    m
}

/// 落盘月度报告。**必须带 frontmatter + `kb_index: false`** ——
/// 月报是**运行记录**不是知识卡：没有这行会被 `kb stats` 计入「纳入检索」，
/// 并因无 `source.ref` 触发门禁 K3 判红（本库最容易踩的一条，见技能 references §1）。
/// **已存在则不覆盖** —— 月报是留痕，不许被静默改写（要改先自己删）。
fn write_month_report(root: &Path, month: &str, body: &str) -> Result<String, String> {
    // ⚠️ **不能**用 ADVISE_LOG_SUBDIR —— 它是 `90-日志/建议` 整段，拼出来会落进
    // `90-日志/建议/月报/`（月报不属于建议台账目录）。2026-10-06 端到端实测抓到。
    let dir = root.join(LOG_ROOT_SUBDIR).join("月报");
    std::fs::create_dir_all(&dir).map_err(|e| format!("建目录失败：{e}"))?;
    let path = dir.join(format!("{month}.md"));
    if path.exists() {
        return Err(format!(
            "已存在，不覆盖：{}",
            path.to_string_lossy().replace('\\', "/")
        ));
    }
    let text = format!(
        "---\nid: 'RPT-{month}'\ntitle: '月度归因报告 {month}'\nlevel: 'inform'\n\
         tags: ['月报', '归因', '运行记录']\nsource:\n  kind: 'self'\n  \
         ref: 'kb review --month {month} --write'\nkb_index: false\nvolatile: false\n\
         verifiable: false\nstatus: 'active'\n---\n\n{body}"
    );
    std::fs::write(&path, text).map_err(|e| format!("写失败：{e}"))?;
    Ok(path.to_string_lossy().replace('\\', "/"))
}

/// --month 过滤：`advice_date` 形如 `YYYY-MM-DD` ⇒ 前缀匹配 `YYYY-MM`。
///
/// 为什么按**建议日**分组而不是基准日：月度报告回答的是「**这个月我被建议了什么、结果如何**」，
/// 而基准日可能落在上个月（月底信号次日执行）——按基准日分组会把这些漏掉。
fn filter_month(entries: &mut Vec<LedgerEntry>, month: Option<&str>) {
    let Some(m) = month else {
        return;
    };
    entries.retain(|e| e.advice_date.starts_with(m));
}

/// --days 过滤：只留建议日在「台账内最新建议日 − N 个自然日」之后的卡。
/// 参照点是**台账自身**而不是系统时钟 —— 同一份台账两次跑结果一致（可复现）。
fn filter_days(entries: &mut Vec<LedgerEntry>, days: Option<i64>) {
    let Some(n) = days else {
        return;
    };
    let newest = entries
        .iter()
        .map(|e| e.advice_date.clone())
        .max()
        .unwrap_or_default();
    if newest.is_empty() {
        return;
    }
    let cutoff = date_minus_days(&newest, n);
    entries.retain(|e| e.advice_date.as_str() >= cutoff.as_str());
}

fn decision_cell(d: &Option<String>) -> String {
    match d {
        None => "缺失".into(),
        Some(s) if s.is_empty() => "已回填(空)".into(),
        Some(s) => trunc(s, 24),
    }
}

fn cmd_log(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_list_args(args, "log")?;
    let root = PathBuf::from(resolve_vault(args));
    let log_dir = root.join(ADVISE_LOG_SUBDIR);
    let (mut entries, warns) = read_ledger(&log_dir, &root.join(DECISION_SUBDIR));
    for w in &warns {
        out(&format!("WARN: {w}"));
    }
    let n_all = entries.len();
    filter_days(&mut entries, a.days);
    let n_filled = entries.iter().filter(|e| e.decision.is_some()).count();
    if a.json {
        let rows: Vec<Value> = entries
            .iter()
            .rev()
            .map(|e| {
                json!({
                    "stem": e.stem, "seq": e.seq,
                    "advice_date": e.advice_date, "advised_at": e.advised_at,
                    "as_of": e.as_of, "ts_code": e.code, "dir": e.dir,
                    "verdict": e.verdict, "stop": e.stop,
                    "file": e.path.to_string_lossy().replace('\\', "/"),
                    "decision": {
                        "filled": e.decision.is_some(),
                        "note": e.decision.clone().unwrap_or_default(),
                    },
                })
            })
            .collect();
        let payload = json!({
            "ok": true,
            "vault": root.to_string_lossy(),
            "log_dir": log_dir.to_string_lossy().replace('\\', "/"),
            "n_cards_total": n_all, "n_cards": entries.len(), "days": a.days,
            "n_decision_filled": n_filled,
            "n_decision_missing": entries.len() - n_filled,
            "warnings": warns,
            "rows": rows,
        });
        println!("{}", emit::ok("kb log", &payload));
        return Ok(());
    }
    out(&format!(
        "建议台账 {}",
        log_dir.to_string_lossy().replace('\\', "/")
    ));
    if n_all == 0 {
        out("  （空）还没有建议卡 —— 跑一次 md_tools kb advise 就会自动落盘。");
        return Ok(());
    }
    out(&format!(
        "  卡片 {} 张｜决定已回填 {}｜未回填 {}｜--days 过滤后 {} 张",
        n_all,
        n_filled,
        entries.len() - n_filled,
        entries.len()
    ));
    if entries.is_empty() {
        return Ok(());
    }
    out("");
    out(&format!(
        "  {} {} {} {} {} {}",
        pad_r("建议日", 12),
        pad_r("基准日", 12),
        pad_r("代码", 12),
        pad_r("方向", 7),
        pad_r("结论", 15),
        "决定"
    ));
    for e in entries.iter().rev() {
        out(&format!(
            "  {} {} {} {} {} {}",
            pad_r(&e.advice_date, 12),
            pad_r(&e.as_of, 12),
            pad_r(&trunc(&e.code, 12), 12),
            pad_r(&e.dir, 7),
            pad_r(&e.verdict, 15),
            decision_cell(&e.decision)
        ));
    }
    out("");
    out("  注：决定回填 = 90-日志/决定/ 下以建议卡主干（YYYY-MM-DD-代码-序号）开头的文件；");
    out("      本工具不写它 —— 用户手写一句「我做了 / 我没做」即可，缺省记「缺失」。");
    Ok(())
}

fn horizon_cell(h: &HorizonOut) -> String {
    if !h.matured {
        return "—".into();
    }
    match h.ret {
        Some(r) => match h.hit {
            Some(true) => format!("{:+.2}%(✓)", r * 100.0),
            Some(false) => format!("{:+.2}%(✗)", r * 100.0),
            None => format!("{:+.2}%(·)", r * 100.0),
        },
        None => "无数据".into(),
    }
}

fn row_cell(r: &ReviewRow, h: usize) -> String {
    r.horizons
        .iter()
        .find(|x| x.h == h)
        .map(horizon_cell)
        .unwrap_or_else(|| "?".into())
}

/// 汇总一个窗口：只统计方向性条目（long/short）；watch 单列、取不到价格记「无数据」。
fn tally(h: usize, rows: &[ReviewRow]) -> HorizonStat {
    let mut vals: Vec<(String, f64)> = Vec::new();
    let (mut n_watch, mut n_nodata) = (0i64, 0i64);
    for r in rows {
        let Some(ho) = r.horizons.iter().find(|x| x.h == h) else {
            continue;
        };
        if !ho.matured {
            continue;
        }
        match ho.ret {
            Some(ret) => {
                if direction_hit(&r.entry.dir, ret).is_some() {
                    vals.push((r.entry.dir.clone(), ret));
                } else {
                    n_watch += 1;
                }
            }
            None => n_nodata += 1,
        }
    }
    summarize(h, &vals, n_watch, n_nodata)
}

fn fmt_pct(v: f64) -> String {
    if v.is_finite() {
        format!("{:+.2}%", v * 100.0)
    } else {
        "—".into()
    }
}

/// 一条自检项。
#[derive(Debug, Clone)]
struct HonestyCheck {
    id: &'static str,
    name: &'static str,
    /// PASS / FAIL / SKIP —— **SKIP 不是通过**（样本不足时不许假绿）。
    verdict: &'static str,
    detail: String,
}

/// `kb advise --self-check`：**在真实 vault + 真实库上**逐条验证「诚实性保证」还成立。
///
/// 为什么不等同于单测：单测证明「代码里那几条规则是对的」，而自检回答的是用户真正会问的
/// ——「**这工具现在会不会骗我**」。它跑的是真库真数据，所以能抓到「代码没变但数据形态变了」
/// 的情况（例如某天开始有人的卡片 YAML 写坏 → 工具静默当它不存在）。
///
/// 💡 **缺数据一律 SKIP，绝不假 PASS** —— 库里没登记过取代关系，就不能说「取代链保证已验证」。
fn cmd_self_check(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    // XD-02：未知参数 / `--vault` 缺值一律 rc=2（与同批其它子命令一致），不再静默回落默认库。
    check_kb_flags("self-check", args, &["--json", "--vault"], &["--vault"])?;
    let as_json = args.iter().any(|x| x == "--json");
    let root = PathBuf::from(resolve_vault(args));
    let log_dir = root.join(ADVISE_LOG_SUBDIR);
    let (entries, _warns) = read_ledger(&log_dir, &root.join(DECISION_SUBDIR));
    let scan = scan_cards(&root);
    let cards = &scan.cards;
    let indexed: Vec<&Card> = cards.iter().filter(|c| !c.kb_excluded).collect();
    let mut checks: Vec<HonestyCheck> = Vec::new();

    // S1 —— 丢卡是本项目反复踩的坑：磁盘上有、工具看不见，且不计入任何数。
    checks.push(HonestyCheck {
        id: "S1",
        name: "没有卡被静默丢掉",
        verdict: if scan.n_failed == 0 { "PASS" } else { "FAIL" },
        detail: if scan.n_failed == 0 {
            format!("磁盘 {} 张全部可解析（解析失败 0）", cards.len())
        } else {
            format!(
                "**{} 张解析失败** ⇒ 工具会当它们不存在：{}",
                scan.n_failed,
                scan.warnings.join("；")
            )
        },
    });

    // S2 —— 无来源卡不许进检索面（防腐烂机制 a）。
    let no_src: Vec<&str> = indexed
        .iter()
        .filter(|c| c.source_ref.trim().is_empty())
        .map(|c| c.id.as_str())
        .collect();
    checks.push(HonestyCheck {
        id: "S2",
        name: "纳入检索的卡都有来源",
        verdict: if no_src.is_empty() { "PASS" } else { "FAIL" },
        detail: if no_src.is_empty() {
            format!("{} 张纳入检索的卡 source.ref 齐备", indexed.len())
        } else {
            format!("**{} 张无来源**：{}", no_src.len(), no_src.join("、"))
        },
    });

    // S3 —— 检索面不编：查一个**真的**不存在的词，必须是 0 命中，而不是硬凑几条出来。
    // ⚠️ 必须用**纯 ASCII 乱码**。第一版自检用了「自检用的不可能命中的词」，
    // 里面含真 bigram（自检/用的/命中…）⇒ 返回 8 条是**正确的**，是检查项的前提错了 ——
    // 2026-10-06 自检当场判红自己，抓的就是这个（不是工具的缺陷）。
    let junk = "zzzqqqxxjj";
    let hits = search(cards, junk, 8, None, None);
    checks.push(HonestyCheck {
        id: "S3",
        name: "检索不到就返回空（不硬凑）",
        verdict: if hits.is_empty() { "PASS" } else { "FAIL" },
        detail: format!("查不存在的词返回 {} 条（应为 0）", hits.len()),
    });

    // S4 —— 过期知识必须被标出来。库里没有过期卡就 SKIP（不许假绿）。
    let today = fmt_date(now_unix());
    let expired: Vec<(&str, i64)> = indexed
        .iter()
        .filter_map(|c| shelf_life_days(&c.review_by, &today).map(|d| (c.id.as_str(), d)))
        .filter(|(_, d)| *d < 0)
        .collect();
    checks.push(HonestyCheck {
        id: "S4",
        name: "过期知识会被标注",
        verdict: if expired.is_empty() { "SKIP" } else { "PASS" },
        detail: if expired.is_empty() {
            "库里没有已过期的卡 ⇒ **这条保证没被真数据检验过**（不是「没问题」）".to_string()
        } else {
            format!(
                "{} 张已过期，最久的是 {}（已过期 {} 天）—— 引用时会带 ⏳ 标注",
                expired.len(),
                expired[0].0,
                -expired[0].1
            )
        },
    });

    // S5 —— 取代链：被取代的卡不许进检索面。库里没登记过就 SKIP。
    let sup: Vec<&Card> = cards.iter().filter(|c| c.is_superseded()).collect();
    let leaked: Vec<&str> = sup
        .iter()
        .filter(|c| {
            // 用卡 id 当查询词：若它出现在结果里，说明「已被取代」这条没生效。
            search(cards, &c.id, 50, None, None)
                .iter()
                .any(|h| h.id == c.id)
        })
        .map(|c| c.id.as_str())
        .collect();
    checks.push(HonestyCheck {
        id: "S5",
        name: "已被取代的卡不进检索面",
        verdict: if sup.is_empty() {
            "SKIP"
        } else if leaked.is_empty() {
            "PASS"
        } else {
            "FAIL"
        },
        detail: if sup.is_empty() {
            "库里还没登记过取代关系 ⇒ **这条保证没被真数据检验过**（不是「没问题」）".to_string()
        } else if leaked.is_empty() {
            format!("{} 张已被取代，全部被正确滤出", sup.len())
        } else {
            format!(
                "**{} 张已取代却仍被检索到**：{}",
                leaked.len(),
                leaked.join("、")
            )
        },
    });

    // S6 —— 前视闸门：知识日期早于基准日才算「当时可得」。
    // 🔴 KB-02（2026-10-11）：第一版只用合成 id 自测解析器 —— **恒真断言**，从不读真卡；
    // RP-→LIT- 迁移后真库 37 张 LIT- 卡整体漏过闸门（KB-01），这里照旧 PASS。
    // 改为两层：合成 id（RP- 与 LIT- 各一条）验解析器 + **真库逐卡**校验
    // 「带日期前缀的卡都能解析出知识日期」（解析不出 ⇒ --asof 对它不设闸）。
    let parse_ok = card_known_at("RP-20191015-abcdef12").as_deref() == Some("2019-10-15")
        && card_known_at("LIT-20170124-62e76a6a").as_deref() == Some("2017-01-24");
    let dated: Vec<&Card> = indexed
        .iter()
        .copied()
        .filter(|c| c.id.starts_with("RP-") || c.id.starts_with("LIT-"))
        .collect();
    let undated: Vec<&str> = dated
        .iter()
        .filter(|c| card_known_at(&c.id).is_none())
        .map(|c| c.id.as_str())
        .collect();
    checks.push(HonestyCheck {
        id: "S6",
        name: "研报知识日期可解析（前视闸门的前提）",
        verdict: if !parse_ok || !undated.is_empty() {
            "FAIL"
        } else if dated.is_empty() {
            "SKIP"
        } else {
            "PASS"
        },
        detail: if !parse_ok {
            "解析器自检失败（RP-/LIT- 合成 id 解析不出预期日期）⇒ --asof 前视闸门失效".to_string()
        } else if !undated.is_empty() {
            format!(
                "**{} 张带日期前缀却解析不出知识日期 ⇒ --asof 对它们不设闸（前视）**：{}",
                undated.len(),
                undated.join("、")
            )
        } else if dated.is_empty() {
            "库里没有带日期前缀（RP-/LIT-）的卡 ⇒ 本条对真库未检验（不是「没问题」）".to_string()
        } else {
            format!(
                "解析器自检 OK（RP- 与 LIT- 均可解析）；真库 {} 张带日期卡全部可解析出知识日期",
                dated.len()
            )
        },
    });

    // S7 —— 方向命中必须按方向判（做空亏在涨）：判反了会把「规则对」记成「规则错」。
    let d_ok = direction_hit("long", 0.01) == Some(true)
        && direction_hit("short", -0.01) == Some(true)
        && direction_hit("watch", 0.5).is_none();
    checks.push(HonestyCheck {
        id: "S7",
        name: "盈亏方向判断正确（short 跌才算对）",
        verdict: if d_ok { "PASS" } else { "FAIL" },
        detail: "long 涨 / short 跌才算对；watch 无方向不判对错".to_string(),
    });

    // S8 —— 无止损不许下单（第一道闸门，fail-closed）。
    let a_no_stop = AdviseArgs {
        dir: "long".into(),
        ..Default::default()
    };
    let m_ok = MarketCtx {
        raw_close: 100.0,
        ..Default::default()
    };
    let gate = check_baseline(&a_no_stop, &m_ok, (true, "ok".into()));
    let base01_ok = !gate[0].passed;
    let watch_ok = check_baseline(
        &AdviseArgs {
            dir: "watch".into(),
            ..Default::default()
        },
        &m_ok,
        (true, "ok".into()),
    )[0]
    .passed;
    checks.push(HonestyCheck {
        id: "S8",
        name: "无止损不放行（且 watch 不被误杀）",
        verdict: if base01_ok && watch_ok {
            "PASS"
        } else {
            "FAIL"
        },
        detail: format!(
            "long 无止损 ⇒ {}（应拒）；watch ⇒ {}（不适用本条款）",
            if base01_ok { "拒" } else { "**放行**" },
            if watch_ok { "不适用" } else { "**误杀**" }
        ),
    });

    // S9 —— 基率默认关闭（用户 2026-10-06 拍定）。
    checks.push(HonestyCheck {
        id: "S9",
        name: "基率默认关闭（不得自行开启）",
        verdict: if AdviseArgs::default().with_baserate {
            "FAIL"
        } else {
            "PASS"
        },
        detail: format!(
            "不传 --with-baserate 时不计算基率；台账 {} 条",
            entries.len()
        ),
    });

    let n_fail = checks.iter().filter(|c| c.verdict == "FAIL").count();
    let n_skip = checks.iter().filter(|c| c.verdict == "SKIP").count();
    let n_pass = checks.iter().filter(|c| c.verdict == "PASS").count();
    if as_json {
        let rows: Vec<Value> = checks
            .iter()
            .map(|c| json!({"id": c.id, "name": c.name, "verdict": c.verdict, "detail": c.detail}))
            .collect();
        let payload = json!({
            "ok": n_fail == 0,
            "vault": root.to_string_lossy().replace('\\', "/"),
            "n_pass": n_pass, "n_fail": n_fail, "n_skip": n_skip,
            "checks": rows,
            "note": "SKIP = 样本不足、该保证没被真数据检验过 —— **不是通过**",
        });
        println!("{}", emit::ok("kb advise --self-check", &payload));
    } else {
        out("诚实性自检（在**真实 vault + 真实库**上验证「这工具会不会骗我」）");
        out(&format!(
            "  vault {}",
            root.to_string_lossy().replace('\\', "/")
        ));
        out("");
        for c in &checks {
            let mark = match c.verdict {
                "PASS" => "✓",
                "FAIL" => "✗",
                _ => "○",
            };
            out(&format!("  {mark} {} {} —— {}", c.id, c.name, c.detail));
        }
        out("");
        out(&format!(
            "  通过 {n_pass}｜**判红 {n_fail}**｜跳过 {n_skip}"
        ));
        if n_skip > 0 {
            out("  ○ 跳过 = 样本不足、**该保证没被真数据检验过** —— 不是通过，别当成绿。");
        }
        if n_fail > 0 {
            out("  ✗ 判红 = 工具正在骗你，**先修再谈建议**。");
        }
    }
    if n_fail > 0 {
        adata_log::finish(1);
        std::process::exit(1);
    }
    Ok(())
}
fn cmd_review(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_list_args(args, "review")?;
    let root = PathBuf::from(resolve_vault(args));
    let log_dir = root.join(ADVISE_LOG_SUBDIR);
    let (mut entries, warns) = read_ledger(&log_dir, &root.join(DECISION_SUBDIR));
    for w in &warns {
        out(&format!("WARN: {w}"));
    }
    let n_all = entries.len();
    if a.month.is_some() && a.days.is_some() {
        return Err(
            "bad_args: --month 与 --days 互斥（一个是绝对月份、一个是相对天数，叠加只会让人看不懂）"
                .into(),
        );
    }
    filter_days(&mut entries, a.days);
    filter_month(&mut entries, a.month.as_deref());
    if entries.is_empty() {
        // 空台账不连库：没卡不是故障，也别为此付一次 biz 挂载成本
        if a.json {
            let payload = json!({
                "ok": true, "vault": root.to_string_lossy(),
                "log_dir": log_dir.to_string_lossy().replace('\\', "/"),
                "n_cards_total": n_all, "n_cards": 0, "days": a.days,
                "calendar": Value::Null, "metrics": [], "rows": [], "warnings": warns,
                "n_decision_missing": 0, "n_bad_base": 0, "n_matured": 0, "n_pending": 0,
            });
            println!("{}", emit::ok("kb review", &payload));
        } else {
            out(&format!(
                "复查建议台账 {}",
                log_dir.to_string_lossy().replace('\\', "/")
            ));
            // 「本域为空」与「筛选后为空」是两件事 —— 混成一句会让人以为台账丢了卡。
            match (&a.month, a.days, n_all) {
                (Some(m), _, n) if n > 0 => out(&format!(
                    "  （该月为空）{m} 没有落在**建议日**上的卡；台账共 {n} 张，去掉 --month 可看全部。"
                )),
                (_, Some(d), n) if n > 0 => out(&format!(
                    "  （窗口内为空）最近 {d} 天没有建议卡；台账共 {n} 张，去掉 --days 可看全部。"
                )),
                _ => out("  （空）还没有建议卡可复查 —— 跑一次 md_tools kb advise 会自动落盘。"),
            }
        }
        return Ok(());
    }
    let conn = open_biz().map_err(|e| format!("rejected: 挂载业务层失败：{e}"))?;
    let since = entries
        .iter()
        .map(|e| e.as_of.clone())
        .filter(|s| !s.is_empty())
        .min()
        .unwrap_or_default();
    let cal = if since.is_empty() {
        Vec::new()
    } else {
        match market_calendar_since(&conn, &since) {
            Some(c) => c,
            None => return Err("rejected: 取不到市场交易日历（biz.day_adj 不可用）".into()),
        }
    };
    let latest = cal.last().cloned().unwrap_or_default();
    let mut rows: Vec<ReviewRow> = Vec::new();
    for e in &entries {
        let base_ok = parse_ymd(&e.as_of).is_some();
        let sched = if base_ok {
            horizon_schedule(&cal, &e.as_of)
        } else {
            Vec::new()
        };
        let mut dates: Vec<String> = Vec::new();
        if base_ok {
            dates.push(e.as_of.clone());
        }
        for (_, m, due) in &sched {
            if *m && let Some(d) = due {
                dates.push(d.clone());
            }
        }
        let px = load_closes(&conn, &e.code, &dates);
        let horizons = sched
            .iter()
            .map(|(h, matured, due)| {
                let ret = if *matured {
                    forward_ret(&px, &e.as_of, due.as_deref())
                } else {
                    None
                };
                HorizonOut {
                    h: *h,
                    matured: *matured,
                    due: due.clone(),
                    ret,
                    hit: ret.and_then(|r| direction_hit(&e.dir, r)),
                }
            })
            .collect();
        rows.push(ReviewRow {
            entry: e.clone(),
            base_ok,
            horizons,
        });
    }
    let stats: Vec<HorizonStat> = HORIZONS.iter().map(|h| tally(*h, &rows)).collect();
    let n_matured = rows
        .iter()
        .filter(|r| r.horizons.iter().any(|h| h.matured))
        .count();
    let n_bad_base = rows.iter().filter(|r| !r.base_ok).count();
    let n_missing = rows.iter().filter(|r| r.entry.decision.is_none()).count();
    // ---- 归因汇总（E）：固定 D+5 窗口，按 方向命中 × 做没做 分四类。
    // 为什么单列「无法归因」：没有它，用户会以为这些建议也算进了对错统计。
    let mut tally_attr = AttributionTally::default();
    for r in &rows {
        let ret = r
            .horizons
            .iter()
            .find(|h| h.h == ATTRIB_HORIZON)
            .and_then(|h| h.ret);
        tally_attr.add(classify_attribution(
            &r.entry.dir,
            ret,
            r.entry.decision.as_deref(),
        ));
    }
    let attr_json = json!({
        "horizon_days": ATTRIB_HORIZON,
        "note": "固定 D+5 个交易日；换窗口会让不同行不可比，要改请显式改常量并重跑全部历史",
        "right_done": tally_attr.right_done,
        "right_missed": tally_attr.right_missed,
        "wrong_done": tally_attr.wrong_done,
        "wrong_avoided": tally_attr.wrong_avoided,
        "no_decision": tally_attr.no_decision,
        "watch_only": tally_attr.watch_only,
        "pending": tally_attr.pending,
        "n_attributable": tally_attr.attributable(),
        "n_total": tally_attr.total(),
    });
    if a.json {
        let mjson: Vec<Value> = stats
            .iter()
            .map(|s| {
                json!({
                    "h": s.h, "n": s.n, "n_watch": s.n_watch, "n_nodata": s.n_nodata,
                    "hit_rate": round3(s.hit), "mean": round4(s.mean),
                    "median": round4(s.median), "worst": round4(s.worst), "best": round4(s.best),
                })
            })
            .collect();
        let rjson: Vec<Value> = rows
            .iter()
            .rev()
            .map(|r| {
                json!({
                    "stem": r.entry.stem, "seq": r.entry.seq,
                    "advice_date": r.entry.advice_date, "advised_at": r.entry.advised_at,
                    "as_of": r.entry.as_of, "base_ok": r.base_ok,
                    "ts_code": r.entry.code, "dir": r.entry.dir,
                    "verdict": r.entry.verdict, "stop": r.entry.stop,
                    "file": r.entry.path.to_string_lossy().replace('\\', "/"),
                    "decision": {
                        "filled": r.entry.decision.is_some(),
                        "note": r.entry.decision.clone().unwrap_or_default(),
                    },
                    "horizons": r.horizons.iter().map(|h| json!({
                        "h": h.h, "matured": h.matured, "due_date": h.due,
                        "ret": h.ret.map(round4), "hit": h.hit,
                    })).collect::<Vec<Value>>(),
                })
            })
            .collect();
        let payload = json!({
            "ok": true,
            "vault": root.to_string_lossy(),
            "log_dir": log_dir.to_string_lossy().replace('\\', "/"),
            "days": a.days,
            "calendar": {"since": since, "latest": latest, "n_days": cal.len(),
                         "note": "全市场 trade_date 去重（升序）；到期判定只用卡内基准日 + 本日历，不读系统时钟"},
            "n_cards_total": n_all, "n_cards": rows.len(),
            "n_matured": n_matured, "n_pending": rows.len() - n_matured,
            "n_bad_base": n_bad_base, "n_decision_missing": n_missing,
            "horizons": HORIZONS,
            "metrics": mjson, "warnings": warns, "rows": rjson,
            "attribution": attr_json,
        });
        println!("{}", emit::ok("kb review", &payload));
        return Ok(());
    }
    out(&format!(
        "复查建议台账 {}",
        log_dir.to_string_lossy().replace('\\', "/")
    ));
    out(&format!(
        "  交易日历：biz.day_adj 全市场 trade_date 去重（升序 {} 天，{} ~ {}）",
        cal.len(),
        cal.first().cloned().unwrap_or_default(),
        latest
    ));
    out("  到期判定 = **卡里记的基准日** + 交易日历（不读系统时钟，可复现）");
    out(&format!(
        "  卡片 {} 张（台账共 {} 张，{}）｜至少一个窗口到期 {} 张｜全未到期 {} 张｜基准日缺失/非法 {} 张｜决定未回填 {} 条",
        rows.len(),
        n_all,
        // 筛选条件必须回显 —— 不然「这个月怎么只有 3 条」会让人以为台账丢了卡。
        match (&a.month, a.days) {
            (Some(m), _) => format!("--month={m}"),
            (None, Some(d)) => format!("--days={d}"),
            (None, None) => "未筛选（全部）".into(),
        },
        n_matured,
        rows.len() - n_matured,
        n_bad_base,
        n_missing
    ));
    out("");
    out(&format!(
        "  {} {} {} {} {} {} {} {}",
        pad_r("建议日", 12),
        pad_r("基准日", 12),
        pad_r("代码", 12),
        pad_r("方向", 7),
        pad_r("D+1", 16),
        pad_r("D+5", 16),
        pad_r("D+20", 16),
        "决定"
    ));
    for r in rows.iter().rev() {
        out(&format!(
            "  {} {} {} {} {} {} {} {}",
            pad_r(&r.entry.advice_date, 12),
            pad_r(
                if r.base_ok {
                    r.entry.as_of.as_str()
                } else {
                    "缺失/非法"
                },
                12
            ),
            pad_r(&trunc(&r.entry.code, 12), 12),
            pad_r(&r.entry.dir, 7),
            pad_r(&row_cell(r, 1), 16),
            pad_r(&row_cell(r, 5), 16),
            pad_r(&row_cell(r, 20), 16),
            decision_cell(&r.entry.decision)
        ));
    }
    out("");
    out("  【汇总（只统计 long/short；watch 无方向 → 单列不计入命中率；括号内为到期日）】");
    out(&format!(
        "    {} {} {} {} {} {} {} {}",
        pad_r("前瞻", 8),
        pad_l("N", 6),
        pad_l("watch", 7),
        pad_l("无数据", 8),
        pad_l("命中率", 9),
        pad_l("均值", 9),
        pad_l("中位", 9),
        pad_l("最差", 9)
    ));
    for s in &stats {
        out(&format!(
            "    {} {} {} {} {} {} {} {}",
            pad_r(&format!("D+{}", s.h), 8),
            pad_l(&s.n.to_string(), 6),
            pad_l(&s.n_watch.to_string(), 7),
            pad_l(&s.n_nodata.to_string(), 8),
            pad_l(
                &if s.n > 0 {
                    format!("{:.1}%", s.hit * 100.0)
                } else {
                    "—".into()
                },
                9
            ),
            pad_l(&fmt_pct(s.mean), 9),
            pad_l(&fmt_pct(s.median), 9),
            pad_l(&fmt_pct(s.worst), 9)
        ));
    }
    // ---- 归因 2×2（E）：把「规则错」与「执行错」分开，这是能改进规则的前提。
    out("");
    out(&format!(
        "  【归因（D+{} 个交易日；方向命中 × 做没做）】",
        ATTRIB_HORIZON
    ));
    let t = &tally_attr;
    out(&format!(
        "    {} {} {}",
        pad_r("", 12),
        pad_l("做了", 8),
        pad_l("没做", 8)
    ));
    out(&format!(
        "    {} {} {}",
        pad_r("建议对", 12),
        pad_l(&format!("{} ✓", t.right_done), 8),
        pad_l(&format!("{} 执行错", t.right_missed), 8)
    ));
    out(&format!(
        "    {} {} {}",
        pad_r("建议错", 12),
        pad_l(&format!("{} 规则错", t.wrong_done), 8),
        pad_l(&format!("{} 避损", t.wrong_avoided), 8)
    ));
    out(&format!(
        "    可归因 {} 条｜watch 不给方向 {} 条｜**决定缺失（无法归因）{} 条**｜未到期 {} 条",
        t.attributable(),
        t.watch_only,
        t.no_decision,
        t.pending
    ));
    // 一句话判读（照实说，不美化）。
    if t.attributable() == 0 {
        out("    → 可归因样本为 0：**现在还得不出任何关于规则的结论**（不是「规则没问题」）。");
    } else {
        let rule_err = t.wrong_done + t.wrong_avoided;
        out(&format!(
            "    → 规则错 {} 条 / 执行错（建议对但错过）{} 条 —— {}",
            rule_err,
            t.right_missed,
            if t.right_missed > t.wrong_done {
                "**主要问题是执行**：规则说得对但没照做，先修执行纪律，别急着改规则"
            } else if t.wrong_done > t.right_missed {
                "**主要问题是规则**：照做了却亏，该收紧规则而不是怪自己没执行"
            } else {
                "两类相当，样本还小，别急着下结论"
            }
        ));
    }
    if n_missing > 0 {
        out("");
        out(&format!(
            "  ⚠️ 有 {n_missing} 条建议**用户还没回填「做没做」**（90-日志/决定/）—— \
             没有它就无法区分「规则错」与「执行错」，归因闭环少一半。"
        ));
    }
    out("");
    out("  口径：前瞻收益一律用 biz.day_adj **后复权**收盘价；D+N 是**交易日**，不是自然日。");
    if a.write {
        let Some(month) = a.month.as_deref() else {
            return Err("bad_args: --write 需要配合 --month YYYY-MM".into());
        };
        let md = month_report_md(month, rows.len(), n_matured, &stats, t, n_missing);
        match write_month_report(&root, month, &md) {
            Ok(p) => out(&format!("  已落盘月报：{p}")),
            Err(e) => out(&format!("WARN: 月报落盘失败（不影响上面的输出）：{e}")),
        }
    }
    Ok(())
}

pub fn cmd_kb(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let sub = args.first().map(|s| s.as_str()).unwrap_or("");
    let rest: Vec<String> = args.iter().skip(1).cloned().collect();
    match sub {
        "stats" => cmd_stats(&rest),
        "search" => cmd_search(&rest),
        "find" => cmd_find(&rest),
        "decide" => cmd_decide(&rest),
        "advise" => cmd_advise(&rest),
        "log" => cmd_log(&rest),
        "review" => cmd_review(&rest),
        "self-check" => cmd_self_check(&rest),
        "" => {
            out(
                "usage: md_tools kb <stats|search|find|advise|log|review|self-check|decide> [...]\n  stats                                    库体检（卡片数/分级/来源完整性 + 建议台账进度）\n  search TEXT [--level L] [--tag T] [--limit N]  检索（BM25 候选）\n  find PATTERN [--glob] [--context N] [--limit N]  grep 优先：路径+行号+行窗（证据位置）\n  advise --code C --dir long|short|watch [--stop P] [--reason R]   建议（自动落盘 90-日志/建议/）\n  advise --batch FILE.json              批量裁决（契约 A：任一被拒则 rc=1）\n  log [--days N]                           建议台账清单（只读文件，不连库）\n  review [--days N]                        到期复查：D+1/D+5/D+20 前瞻收益 + 归因 2×2（--month YYYY-MM 取整月、与 --days 互斥；--write 落盘月报）\n  self-check                               诚实性自检（真库真数据；缺样本判 SKIP 不假绿）\n  decide --date D --code C [--seq N] (--did|--not) [--why T]  回填「做没做」——归因闭环的输入（决定文件不覆盖）",
            );
            Ok(())
        }
        other => Err(format!(
            "bad_args: kb 未知子命令 '{other}'（stats|search|find|advise|log|review|self-check|decide）"
        )
        .into()),
    }
}

// ---------------------------------------------------------------- kb find（grep 优先）

// `kb find` = **grep 优先**的检索通道（2026-10-06 新增）。
//
// 为什么加它（外部证据，不是我的偏好）：《Reading More, Finding Less》预注册研究实测
// —— 用**人工/模型写的摘要索引**去路由，金标文档定位率只有 **52.0%**；而 search-then-read（grep）
// 是 **80.4%**，端到端准确率 47.1% vs **72.5%**，错误率 52.9% vs **27.5%**。
// 原文机理：**44% 的问题与自己的金标摘要没有任何共同词** ⇒ 索引会把人指到错误文件。
// LocalNest 的工程结论同向：find files first, search within them second, read exact lines last。
//
// 所以本命令的口径是「**给出证据位置，让人/Agent 自己读原文**」，而不是「替你摘要」：
//   - 输出 **绝对路径 + 行号 + 上下文行窗**（grep -C 同形），不输出任何二次加工的文字；
//   - 默认**字面匹配**（中文大小写不敏感），`--glob` 把 `*` 当通配 —— **不引 regex 依赖**；
//   - frontmatter 里的行也算命中（标题/标签是**合法证据**），但会标 `<frontmatter>`；
//   - 行号一律是**文件绝对行号**（直接喂给 read 的 offset 就能用）。
//
// 与 kb search 的分工：search 按 BM25 排序给**候选卡**（recall@3 用它）；
// find 给**精确位置**（recall@1 用它）。两者都要过 30 题金题集
// （工作区\投资知识库_20261006\检索金题集_20261006.md）。

struct FindArgs {
    pattern: String,
    level: Option<String>,
    tag: Option<String>,
    context: usize,
    limit: usize,
    glob: bool,
    case_sensitive: bool,
    // --fm：连 frontmatter（标题/来源/标签）一起算命中。缺省**不算** ——
    // 元数据匹配是 kb search（BM25）的职责；find 的价值在**正文证据位置**。
    // 否则一张卡的 title/ref/tags 会刷出几十处命中，把真证据淹掉
    // （2026-10-06 实测：「北上资金」57 处里大半是元数据）。
    include_frontmatter: bool,
    // --path-only：只认路径（标题/日期/机构）命中，不搜正文。
    path_only: bool,
    // --json（2026-10-08 review KB-3）：此前**没有这个旗标**，而技能与 CLI 文档都把它写成
    // 机器接口 ⇒ Agent 按文档调用被 bad_args 硬拒（rc=2），只能退回解析会被宽度截断的人读表。
    json_out: bool,
}

fn find_usage() -> &'static str {
    "usage: md_tools kb find PATTERN [--glob] [--fm] [--path-only] [--case] [--level L] [--tag T] [--context N] [--limit N] [--vault DIR] [--json]\n  \
     PATTERN     字面包含匹配（缺省）；--glob 时 * 为通配\n  \
     --context N 命中行上下各显示 N 行（缺省 2；0 = 只显示命中行）\n  \
     --limit N   最多显示 N 处命中（缺省 20；0 = 不限）\n  \
     --case      大小写敏感（缺省不敏感）\n  \
     --fm        连 frontmatter（标题/来源/标签）也算命中（缺省只搜正文）\n  \
     --json      envelope schema=1 输出（命中行号 + 绝对路径；rc=1 = 未命中）\n  \
     输出：相对路径 + 文件绝对行号 + 上下文行窗（> 命中，: 上下文）"
}

fn parse_find_args(args: &[String]) -> Result<FindArgs, Box<dyn std::error::Error>> {
    let mut a = FindArgs {
        pattern: String::new(),
        level: None,
        tag: None,
        context: 2,
        limit: 20,
        glob: false,
        case_sensitive: false,
        include_frontmatter: false,
        path_only: false,
        json_out: false,
    };
    let mut i = 0usize;
    while i < args.len() {
        let s = args[i].as_str();
        match s {
            "--help" | "-h" => {
                out(find_usage());
                adata_log::finish(0);
                std::process::exit(0);
            }
            "--glob" => a.glob = true,
            "--case" => a.case_sensitive = true,
            "--fm" => a.include_frontmatter = true,
            "--path-only" => a.path_only = true,
            "--json" => a.json_out = true,
            "--level" => {
                i += 1;
                a.level = Some(args.get(i).ok_or("bad_args: --level 缺值")?.clone());
            }
            "--tag" => {
                i += 1;
                a.tag = Some(args.get(i).ok_or("bad_args: --tag 缺值")?.clone());
            }
            "--context" => {
                i += 1;
                a.context = take_val(args, i, "--context")?.parse()?;
            }
            "--limit" => {
                i += 1;
                a.limit = take_val(args, i, "--limit")?.parse()?;
            }
            _ if s.starts_with("--") => {
                return Err(format!("bad_args: kb find 未知参数 '{s}'\n{}", find_usage()).into());
            }
            _ => {
                if !a.pattern.is_empty() {
                    return Err(
                        format!("bad_args: kb find 只接受一个 PATTERN（多了 '{s}'）").into(),
                    );
                }
                a.pattern = s.to_string();
            }
        }
        i += 1;
    }
    if a.pattern.trim().is_empty() {
        return Err("bad_args: kb find 需要一个 PATTERN（如 kb find 波动率）".into());
    }
    Ok(a)
}

fn find_lower(s: &str, case_sensitive: bool) -> String {
    if case_sensitive {
        s.to_string()
    } else {
        s.to_lowercase()
    }
}

/// 字面匹配；glob 模式下 `*` 为通配（其余字符一律字面）。
/// **不用 regex**：本仓 md_tools 未声明 regex 依赖（Cargo.lock 里那个是 duckdb 的传递依赖），
/// 加依赖会踩冷编风险；且中文检索里 `*` 已够用，正则的贪婪/回溯对使用者只是额外心智负担。
/// 一条查询可含**多个空格分隔的词**，语义是 **AND（都在同一行出现）**。
/// 为什么改（2026-10-06 判据实测踩到）：原实现把整串当字面匹配，
/// 于是「陆股通 资金流」里的空格成了必须字面出现的字符 ⇒ **30 题里 19 题的 find 检索返回空**。
/// grep 的常规语义就是多词 AND；单串匹配对中文多词查询等于废掉。
fn find_matches(line: &str, pat: &str, glob: bool, case_sensitive: bool) -> bool {
    let l = find_lower(line, case_sensitive);
    // 注意：glob 模式下空格同样按 AND 拆（否则没法表达多词）
    for term in pat.split_whitespace() {
        if !term_matches(&l, term, glob, case_sensitive) {
            return false;
        }
    }
    true
}

/// 单个词的字面/通配匹配（限定在小写化后的行上比较）。
fn term_matches(lower_line: &str, pat: &str, glob: bool, case_sensitive: bool) -> bool {
    let l = lower_line;
    if !glob {
        return l.contains(&find_lower(pat, case_sensitive));
    }
    let parts: Vec<String> = pat
        .split('*')
        .map(|p| find_lower(p, case_sensitive))
        .collect();
    let mut rest = l;
    for (i, p) in parts.iter().enumerate() {
        if p.is_empty() {
            continue;
        }
        if i == 0 {
            if !rest.starts_with(p.as_str()) {
                return false;
            }
            rest = &rest[p.len()..];
        } else if i == parts.len() - 1 && !pat.ends_with('*') {
            return rest.ends_with(p.as_str());
        } else if let Some(pos) = rest.find(p.as_str()) {
            rest = &rest[pos + p.len()..];
        } else {
            return false;
        }
    }
    true
}

/// frontmatter 结束行（1-based，含结束的 `---`）；无 frontmatter 返回 0。
fn frontmatter_end(lines: &[&str]) -> usize {
    if lines.first().map(|l| l.trim()) != Some("---") {
        return 0;
    }
    for (i, l) in lines.iter().enumerate().skip(1) {
        if l.trim() == "---" {
            return i + 1;
        }
    }
    0
}

struct FindFile {
    rel: String,
    path: PathBuf,
    hits: Vec<usize>,
    // 路径（=卡片标题）本身命中了搜索词。展示时**排前面**：
    // 标题里有这个词，比正文里偶然出现一次强得多。
    // 2026-10-06 判据实测踩到：不做这个排序时，名为「汇率式陷阱」的卡
    // 因为落在 70-实操/（字典序靠后）被 --limit 3 挤出结果，recall@3 判红。
    path_hit: bool,
}

fn cmd_find(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let a = parse_find_args(args)?;
    // --vault 由 resolve_vault 从原始参数里取（它不消费参数，故别在解析器里吃掉）
    let root = PathBuf::from(resolve_vault(args));
    if !root.is_dir() {
        return Err(format!("rejected: vault 不存在或不是目录：{}", root.display()).into());
    }
    let mut files: Vec<PathBuf> = Vec::new();
    walk(&root, &mut files);
    files.sort();

    let mut groups: Vec<FindFile> = Vec::new();
    let mut total = 0usize;
    for p in &files {
        let raw = match std::fs::read_to_string(p) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("WARN: 读失败 {}：{e}", p.display());
                continue;
            }
        };
        let raw = raw.replace("\r\n", "\n");
        let lines: Vec<&str> = raw.split('\n').collect();
        // 过滤：从 frontmatter 里**宽松**读 level/tags/kb_index —— 读不出就不排除。
        // 为什么不用 parse_card：kb find 是 grep 等价物，**不该因为 frontmatter 坏就搜不了这个文件**
        // （那是「读不出来 = 看不见」；与 stats 的三分计数刻意不同：那边要抓丢卡，这边要保可用性。）
        let fm_end = frontmatter_end(&lines);
        if fm_end > 0 {
            let fm = lines[1..fm_end - 1].join("\n");
            if fm.contains("kb_index: false") || fm.contains("kb_index:false") {
                continue;
            }
            if let Some(lv) = &a.level {
                let ok = fm.lines().any(|l| {
                    let t = l.trim();
                    t.starts_with("level:")
                        && strip_quotes(t.trim_start_matches("level:").trim()) == *lv
                });
                if !ok {
                    continue;
                }
            }
            if let Some(tg) = &a.tag {
                let ok = fm.lines().any(|l| {
                    let t = l.trim();
                    t.starts_with("tags:")
                        && parse_tags(t.trim_start_matches("tags:"))
                            .iter()
                            .any(|x| x == tg)
                });
                if !ok {
                    continue;
                }
            }
        } else if a.level.is_some() || a.tag.is_some() {
            // 无 frontmatter 的 .md 在带 level/tag 过滤时无法判定 ⇒ 跳过（不算命中，也不算错误）
            continue;
        }
        // 相对路径（正斜杠）—— 先用它做匹配，再用于输出。
        // 为什么要匹配路径：**文件名即卡片标题**，而正文可能被截断。
        // 判据实测：「EPU」只出现在标题里、正文没有 ⇒ 只搜正文时该题 find 返回空。
        // 这是 2026-10-06 判据抓到的真缺口，不是补数据。
        let rel = p
            .strip_prefix(&root)
            .unwrap_or(p)
            .to_string_lossy()
            .replace('\\', "/");
        let path_hit = find_matches(&rel, &a.pattern, a.glob, a.case_sensitive);
        // --path-only：只要路径命中（标题/日期/机构），不搜正文
        if a.path_only && !path_hit {
            continue;
        }
        let fm_cut = if a.include_frontmatter { 0 } else { fm_end };
        let mut hits: Vec<usize> = Vec::new();
        for (i, l) in lines.iter().enumerate() {
            let ln = i + 1;
            if ln <= fm_cut {
                continue;
            }
            if find_matches(l, &a.pattern, a.glob, a.case_sensitive) {
                hits.push(ln);
            }
        }
        if path_hit {
            hits.insert(0, 1);
            hits.dedup();
        }
        if hits.is_empty() {
            continue;
        }
        if a.path_only && !path_hit {
            continue;
        }
        total += hits.len();
        groups.push(FindFile {
            rel,
            path: p.clone(),
            hits,
            path_hit,
        });
    }

    // 展示排序：**标题（路径）命中优先**，其次按路径字典序（grep 的确定性）。
    // 为什么：字典序会把「标题里就有这个词」的卡压到后面（实测把丛书名卡挤出 --limit 3）。
    groups.sort_by(|x, y| y.path_hit.cmp(&x.path_hit).then_with(|| x.rel.cmp(&y.rel)));
    let shown: Vec<&FindFile> = groups
        .iter()
        .take(if a.limit == 0 { usize::MAX } else { a.limit })
        .collect();
    // 🔴 2026-10-08 review KB-3：`--json` 分支（人读视图与机器视图**同源**：都用 shown/groups）
    if a.json_out {
        let g_json: Vec<Value> = shown
            .iter()
            .map(|g| {
                json!({"rel": g.rel, "path": g.path.to_string_lossy().replace('\\', "/"),
                       "path_hit": g.path_hit, "n_hits": g.hits.len(),
                       "lines": g.hits}) // 文件**绝对行号**，可直接喂 read 的 offset
            })
            .collect();
        let payload = json!({
            "pattern": a.pattern, "vault": root.to_string_lossy().replace('\\', "/"),
            "glob": a.glob, "case_sensitive": a.case_sensitive,
            "include_frontmatter": a.include_frontmatter, "context": a.context,
            "limit": a.limit, "total_hits": total, "n_files": groups.len(),
            "n_shown": shown.len(), "files": g_json,
        });
        println!("{}", emit::ok("kb find", &payload));
        // 与人读视图**同口径**：未命中 ⇒ rc=1（数据仍在 envelope 里，方便机器判"确实没有"）
        if total == 0 {
            adata_log::finish(1);
            std::process::exit(1);
        }
        return Ok(());
    }
    out(&format!(
        "kb find｜匹配「{}」｜命中 {} 处 / {} 个文件｜vault {}",
        a.pattern,
        total,
        groups.len(),
        root.display()
    ));
    out(&format!(
        "（字面匹配{}；范围 {}；上下文 {} 行；行号为文件绝对行号，可直接喂 read 的 offset）",
        if a.glob { " + * 通配" } else { "" },
        if a.include_frontmatter {
            "正文+frontmatter"
        } else {
            "仅正文"
        },
        a.context
    ));
    if groups.is_empty() {
        out("未命中任何行。建议：换更短的关键词 / 去掉 --glob / 确认 vault 路径。");
        adata_log::finish(1);
        std::process::exit(1);
    }
    for g in &shown {
        out("");
        out(&format!("── {}  （命中 {} 处）", g.rel, g.hits.len()));
        out(&format!(
            "   {}",
            g.path.to_string_lossy().replace('\\', "/")
        ));
        let raw = std::fs::read_to_string(&g.path).unwrap_or_default();
        let raw = raw.replace("\r\n", "\n");
        let lines: Vec<&str> = raw.split('\n').collect();
        let fm_end = frontmatter_end(&lines);
        let mut printed: Vec<usize> = Vec::new();
        let mut prev_hi = 0usize;
        for &h in &g.hits {
            let lo = h.saturating_sub(a.context).max(1);
            let hi = (h + a.context).min(lines.len());
            if lo > prev_hi + 1 && prev_hi > 0 {
                out("   ⋯");
            }
            for ln in lo..=hi {
                if printed.contains(&ln) {
                    continue;
                }
                printed.push(ln);
                let mark = if ln == h { ">" } else { ":" };
                let tag = if fm_end > 0 && ln <= fm_end {
                    " <frontmatter>"
                } else {
                    ""
                };
                let txt = lines[ln - 1].trim_end();
                out(&format!("   {mark} {ln:>6} │ {txt}{tag}"));
            }
            prev_hi = hi;
        }
    }
    if shown.len() < groups.len() {
        out(&format!(
            "\n（还有 {} 个文件未显示 —— --limit {}；用 --limit 0 看全部）",
            groups.len() - shown.len(),
            a.limit
        ));
    }
    Ok(())
}

// ---------------------------------------------------------------- kb decide（决定回填）

// kb decide = **决定回填入口**（2026-10-06 新增，契约 C）。
//
// 为什么必须先做它：kb review 能算真实前瞻收益，但**没有「你做没做」就无法归因** ——
// 四种错会混成一种：
//   (a) 规则错：规则放行了、也做了、结果亏了；
//   (b) 执行错：规则放行了、没做（或没按止损执行），结果亏了；
//   (c) 数据过期：建议基于过期数据；
//   (d) 不可预测：都做对了，市场就是不认。
// 缺了回填，(a)(b) 无法区分 ⇒ 无法改进任何一条规则（设计正本 §6 归因闭环）。
//
// 文件格式（与读取侧 read_decisions 同口径，**不是我新发明的**）：
//   路径 = 90-日志/决定/<建议台账 stem>.md
//   内容 = frontmatter + 正文；正文**第一个非空非注释行**即人读摘要（如「已做」）。
//
// 两条硬约束：
// 1. **只对已存在的建议台账回填** —— 给不存在的建议回填 = 制造孤儿记录（fail-closed）；
// 2. **不覆盖已有决定**（除非 --force）—— 决定是事实记录，静默改写会让归因失真。

struct DecideArgs {
    stem: String,
    date: Option<String>,
    code: Option<String>,
    seq: Option<u32>,
    did: bool,
    why: String,
    force: bool,
}

fn decide_usage() -> &'static str {
    "usage: md_tools kb decide --date YYYY-MM-DD --code 600519.SH [--seq N] (--did|--not) [--why TEXT] [--force] [--vault DIR]\n  \
     --date/--code  定位建议台账（必填；--seq 缺省取该日该码最新一张）\n  \
     (--did|--not)  我做了 / 我没做 —— 二选一，必填\n  \
     --why TEXT     没做的原因（建议填；不填则归因只能记「未说明」）\n  \
     --force        覆盖已有决定文件（默认拒绝覆盖）\n  \
     落盘：90-日志/决定/<建议台账 stem>.md"
}

fn parse_decide_args(args: &[String]) -> Result<DecideArgs, Box<dyn std::error::Error>> {
    let mut a = DecideArgs {
        stem: String::new(),
        date: None,
        code: None,
        seq: None,
        did: false,
        why: String::new(),
        force: false,
    };
    let mut not_flag = false;
    let mut i = 0usize;
    while i < args.len() {
        let s = args[i].as_str();
        match s {
            "--help" | "-h" => {
                out(decide_usage());
                adata_log::finish(0);
                std::process::exit(0);
            }
            "--date" => {
                a.date = Some(take_val(args, i + 1, "--date")?);
                i += 1;
            }
            "--code" => {
                a.code = Some(take_val(args, i + 1, "--code")?);
                i += 1;
            }
            "--seq" => {
                a.seq = Some(take_val(args, i + 1, "--seq")?.parse()?);
                i += 1;
            }
            "--why" => {
                a.why = take_val(args, i + 1, "--why")?;
                i += 1;
            }
            "--did" => a.did = true,
            "--not" => not_flag = true,
            "--force" => a.force = true,
            _ if s.starts_with("--") => {
                return Err(
                    format!("bad_args: kb decide 未知参数 '{s}'\n{}", decide_usage()).into(),
                );
            }
            _ => {
                if !a.stem.is_empty() {
                    return Err(
                        format!("bad_args: kb decide 只接受一个位置参数（多了 '{s}'）").into(),
                    );
                }
                a.stem = s.to_string();
            }
        }
        i += 1;
    }
    if a.did && not_flag {
        return Err("bad_args: --did 与 --not 互斥".into());
    }
    if !a.did && !not_flag {
        return Err(format!(
            "bad_args: 必须显式给 --did 或 --not（不许默认）\n{}",
            decide_usage()
        )
        .into());
    }
    Ok(a)
}

/// 决定文件正文。⚠️ 第一个非空非注释行必须是摘要 —— read_decisions 只读那一行。
fn render_decision(stem: &str, did: bool, why: &str, advised_at: &str, verdict: &str) -> String {
    let head = if did { "已做" } else { "未做" };
    let mut s = String::new();
    s.push_str("---\n");
    s.push_str(&format!("id: DEC-{stem}\n"));
    s.push_str(&format!("title: '决定回填 {stem}'\n"));
    s.push_str("level: inform\n");
    s.push_str("tags: [决定回填, 归因]\n");
    s.push_str("source:\n  kind: self\n  ref: '本人回填（kb decide）'\n");
    s.push_str("kb_index: false\n");
    s.push_str("volatile: false\n");
    s.push_str("verifiable: false\n");
    s.push_str("status: active\n---\n\n");
    // （单测实测拓到：取回来的摘要变成了「- 建议落盘时间」）
    // ⚠ 摘要行绝对不能带 #：它会被当成注释而跳过
    s.push_str(&format!("{head}\n\n"));
    if !why.trim().is_empty() {
        s.push_str(&format!("原因：{}\n\n", why.trim()));
    } else if !did {
        s.push_str("原因：（未说明）\n\n");
    }
    // ⚠ 不要在正文里再放 `---` 分隔线：它与 frontmatter 结束标记同字，
    // 而读侧只能靠位置判断；多一条会让「文件中间的 ---」被当成
    // 结束标记而丢掉后面的摘要（单测实测抓到）。
    s.push_str(&format!("- 建议落盘时间：{advised_at}\n"));
    s.push_str(&format!("- 当时建议结论：{verdict}\n"));
    s.push_str("- 用途：`kb review` 据此区分「规则错」与「执行错」（设计正本 §6）\n");
    s
}

fn cmd_decide(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut a = parse_decide_args(args)?;
    let root = PathBuf::from(resolve_vault(args));
    if !root.is_dir() {
        return Err(format!("rejected: vault 不存在或不是目录：{}", root.display()).into());
    }
    let log_dir = root.join(ADVISE_LOG_SUBDIR);
    let dec_dir = root.join(DECISION_SUBDIR);

    // 只给位置参数时：按 (date, code) 找最新序号的台账
    if a.stem.is_empty() {
        let d = a.date.clone().unwrap_or_default();
        let c = a.code.clone().unwrap_or_default();
        let prefix = format!("{d}-{c}-");
        let mut best: Option<(u32, String)> = None;
        if let Ok(rd) = std::fs::read_dir(&log_dir) {
            for e in rd.flatten() {
                let name = e.file_name().to_string_lossy().to_string();
                if !name.ends_with(".json") || !name.starts_with(&prefix) {
                    continue;
                }
                let stem = name.trim_end_matches(".json").to_string();
                let seq = seq_of_stem(&stem);
                if best.as_ref().map(|(s, _)| seq > *s).unwrap_or(true) {
                    best = Some((seq, stem));
                }
            }
        }
        match best {
            Some((_, stem)) => a.stem = stem,
            None => {
                return Err(format!(
                    "rejected: 找不到 {d} 针对 {c} 的建议台账（目录 {}）—— 回填必须对应一条真实建议，不许造孤儿记录",
                    log_dir.display()
                )
                .into());
            }
        }
    }

    let json_path = log_dir.join(format!("{}.json", a.stem));
    if !json_path.is_file() {
        return Err(format!(
            "rejected: 台账不存在 {} —— 回填必须对应一条真实建议（fail-closed）",
            json_path.display()
        )
        .into());
    }
    let raw = std::fs::read_to_string(&json_path)
        .map_err(|e| format!("读台账失败 {}：{e}", json_path.display()))?;
    let v: Value = serde_json::from_str(&raw)
        .map_err(|e| format!("台账 JSON 不可解析 {}：{e}", json_path.display()))?;
    let advised_at = v
        .pointer("/data/ledger/advised_at")
        .and_then(Value::as_str)
        .unwrap_or("(未记)")
        .to_string();
    let verdict = v
        .pointer("/data/verdict")
        .and_then(Value::as_str)
        .unwrap_or("(未记)")
        .to_string();

    let out_path = dec_dir.join(format!("{}.md", a.stem));
    if out_path.exists() && !a.force {
        return Err(format!(
            "rejected: 决定文件已存在 {} —— 决定是事实记录，默认不覆盖（要改请加 --force）",
            out_path.display()
        )
        .into());
    }
    let body = render_decision(&a.stem, a.did, &a.why, &advised_at, &verdict);
    atomic_write(&out_path, &body).map_err(|e| format!("写决定文件失败：{e}"))?;

    out(&format!(
        "kb decide｜{}｜{}",
        if a.did { "已做" } else { "未做" },
        a.stem
    ));
    out(&format!("  台账：{}", json_path.display()));
    out(&format!("  决定：{}", out_path.display()));
    if a.why.trim().is_empty() && !a.did {
        out("  ⚠️ 未填 --why：归因时只能记「未说明」，无法区分是价格没到、还是改主意了。");
    }
    out("  提示：`kb review` 现在能区分「规则错」与「执行错」了（设计正本 §6）。");
    Ok(())
}
// ---------------------------------------------------------------- 测试

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tokenize_chinese_uses_bigrams() {
        let t = tokenize("市场情绪");
        assert!(t.contains(&"市场".to_string()), "{t:?}");
        assert!(t.contains(&"情绪".to_string()), "{t:?}");
        // 整串 bigram 的**必然**产物：4 字 → 3 个相邻对（市场/场情/情绪）。
        // 这不是 bug —— 检索靠倒排命中，多出的"场情"只是多一个低 idf 词。
        assert!(
            t.contains(&"场情".to_string()),
            "4 字应产出 3 个相邻 bigram：{t:?}"
        );
        // 真正要防的是"把非相邻字当词"那种实现错误 —— 用单字+bigram 计数锁死：
        assert_eq!(
            t.len(),
            3,
            "市场情绪 应恰好 3 个 token（无单字、无跳字）：{t:?}"
        );
    }

    #[test]
    fn tokenize_mixes_english_and_numbers() {
        let t = tokenize("RSI6 超卖 MACD");
        assert!(t.contains(&"rsi6".to_string()), "{t:?}");
        assert!(t.contains(&"macd".to_string()), "{t:?}");
        assert!(t.contains(&"超卖".to_string()), "{t:?}");
    }

    #[test]
    fn tokenize_single_cjk_pair_is_kept() {
        assert_eq!(tokenize("涨停"), vec!["涨停".to_string()]);
    }

    #[test]
    fn frontmatter_parser_reads_nested_source_and_lists() {
        let md = "---\nid: DISC-001\ntitle: '单票仓位上限'\nlevel: decide\ntags: [纪律, 仓位]\nsource:\n  kind: self\n  ref: 本人签字 2026-10-06\nowner: 本人\nsigned_at: 2026-10-06\nvolatile: false\nrule:\n  expr: position_pct <= 0.15\n---\n\n正文内容。\n";
        let tmp = std::env::temp_dir().join("kb_test_card.md");
        std::fs::write(&tmp, md).unwrap();
        let c = parse_card(&tmp, "30-纪律/").unwrap();
        assert_eq!(c.id, "DISC-001");
        assert_eq!(c.title, "单票仓位上限");
        assert_eq!(c.level, "decide");
        assert_eq!(c.tags, vec!["纪律".to_string(), "仓位".to_string()]);
        assert_eq!(c.source_kind, "self");
        assert_eq!(c.source_ref, "本人签字 2026-10-06");
        assert_eq!(c.owner, "本人");
        assert!(c.is_signed(), "有 owner+signed_at 才能生效");
        assert_eq!(c.rule_expr, "position_pct <= 0.15");
        assert!(c.body.contains("正文内容"));
        let _ = std::fs::remove_file(&tmp);
    }

    /// 🔴 2026-11-12 DEF-20261111-22：YAML 的 `null` / `~` / `None` 是**无值**，不是字面 id。
    ///
    /// 不带本修复时本用例必须失败：`supersedes: null` 会变成一条指向 "null" 的悬挂指针，
    /// `superseded_by: null` 会让整张卡被判「已被取代」而**静默踢出检索面**
    /// （出单现场：stats 悬挂 2 / 已被取代 1，`kb search` 少 1 条）。
    #[test]
    fn yaml_null_supersede_keys_are_absent_and_card_stays_searchable() {
        // ① 词法层：这些写法都必须认作空值；正常 id 仍照旧去引号。
        for v in [
            "null", "NULL", "Null", "~", "None", "none", "'null'", "\"None\"",
        ] {
            assert!(is_null_literal(v), "{v} 应被当作 YAML 空值");
            assert!(!has_scalar(v), "{v} 不该算有值");
        }
        assert_eq!(scalar_or_empty("'A-1'"), "A-1", "正常 id 仍要去引号");
        assert!(!has_scalar("  "), "纯空白 = 无值");

        // ② 端到端：真解析两张卡（必须走 parse_card，构造 Card 会绕过 apply_kv）。
        let dir = std::env::temp_dir().join(format!("kb_null_keys_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let write = |name: &str, md: &str| {
            let p = dir.join(name);
            std::fs::write(&p, md).unwrap();
            parse_card(&p, "").unwrap()
        };
        let ctrl = write(
            "QNT-TEST-001.md",
            "---\nid: QNT-TEST-001\ntitle: 配对对照\nlevel: inform\n---\n\nzzdqrepro 对照。\n",
        );
        let nulled = write(
            "PRAC-TEST-001.md",
            "---\nid: PRAC-TEST-001\ntitle: 配对负证据\nlevel: inform\nsupersedes: null\nsuperseded_by: null\nsigned_at: null\nvalid_to: null\n---\n\nzzdqrepro 负证据。\n",
        );
        assert!(nulled.supersedes.is_empty(), "supersedes:null 必须归零");
        assert!(
            nulled.superseded_by.is_empty(),
            "superseded_by:null 必须归零"
        );
        assert!(
            nulled.signed_at.is_empty(),
            "signed_at:null 不许被当成已签字（DEC-4）"
        );
        assert!(nulled.valid_to.is_empty(), "valid_to:null 不许成为失效线");

        let cards = vec![ctrl, nulled.clone()];
        let audit = audit_supersession(&cards);
        assert!(audit.clean(), "null 键不许产生悬挂/不对称：{audit:?}");
        assert_eq!(audit.n_superseded, 0, "null 后继不许判「已被取代」");
        assert_eq!(audit.n_refs, 0, "null 不许计入取代指针");

        let hits = search(&cards, "zzdqrepro", 5, None, None);
        assert!(
            hits.iter().any(|h| h.id == "PRAC-TEST-001"),
            "null 键的卡必须留在检索面：{:?}",
            hits.iter().map(|h| &h.id).collect::<Vec<_>>()
        );
        assert!(hits.iter().any(|h| h.id == "QNT-TEST-001"));
        assert_eq!(hits.len(), 2, "两张卡都应命中：{:?}", hits.len());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn unsigned_decide_card_does_not_take_effect() {
        let mut c = Card {
            level: "decide".into(),
            owner: String::new(),
            signed_at: "2026-10-06".into(),
            ..Default::default()
        };
        assert!(!c.is_signed());
        c.owner = "本人".into();
        c.signed_at = String::new();
        assert!(!c.is_signed(), "缺 signed_at 不生效");
    }

    #[test]
    fn baseline_rejects_missing_stop() {
        let a = AdviseArgs {
            code: "600519.SH".into(),
            dir: "long".into(),
            stop: None,
            ..Default::default()
        };
        let m = MarketCtx {
            as_of: "2026-09-30".into(),
            ..Default::default()
        };
        let r = check_baseline(&a, &m, (true, "test".to_string()));
        assert!(!r[0].passed, "无止损必须判不通过");
        assert!(r[1].passed, "有基准日必须判通过");
    }

    /// 2026-10-06 修正后的 BASE-02：判据从「as_of 非空」升级为**标的级新鲜度**
    /// （停牌/退市壳一律拒）。本测试锁死「新鲜度不通过 → BASE-02 不通过」。
    /// BASE-01 对 `watch` **不适用**（2026-10-06 批量模式端到端实测发现）。
    ///
    /// 本条款的名字是「无止损不许**下单**」，而 watch 的定义是「不打算下单」——
    /// 旧实现 `(None, _, _) => false` 把 watch 也毙了，实测把 watch 信号判成「触及底线集」并 rc=1。
    #[test]
    fn base01_does_not_apply_to_watch_but_still_guards_trades() {
        let mk = |dir: &str, stop: Option<f64>| AdviseArgs {
            stop,
            dir: dir.into(),
            ..Default::default()
        };
        let m = MarketCtx {
            as_of: "2026-09-01".into(),
            raw_close: 11.5,
            ..Default::default()
        };
        let fresh = (true, "ok".to_string());
        // watch + 无止损 ⇒ BASE-01 通过，但 detail 必须写明是**不适用**而不是「合格」。
        let r = check_baseline(&mk("watch", None), &m, fresh.clone());
        assert!(r[0].passed, "watch 不适用 BASE-01：{:?}", r[0].detail);
        assert!(
            r[0].detail.contains("不适用"),
            "必须写明不适用，否则会被读成「止损合格」：{}",
            r[0].detail
        );
        // 🔴 不开后门：long/short 缺止损**照样拒**。
        assert!(!check_baseline(&mk("long", None), &m, fresh.clone())[0].passed);
        assert!(!check_baseline(&mk("short", None), &m, fresh.clone())[0].passed);
        // 反方向止损仍拒（long 的止损在上方 / short 的止损在下方）。
        assert!(!check_baseline(&mk("long", Some(99.0)), &m, fresh.clone())[0].passed);
        assert!(!check_baseline(&mk("short", Some(1.0)), &m, fresh.clone())[0].passed);
        // 正方向止损通过。
        assert!(check_baseline(&mk("long", Some(10.0)), &m, fresh.clone())[0].passed);
        assert!(check_baseline(&mk("short", Some(12.0)), &m, fresh)[0].passed);
    }
    #[test]
    fn baseline_rejects_stale_symbol() {
        let a = AdviseArgs {
            stop: Some(100.0),
            dir: "long".into(),
            ..Default::default()
        };
        let m = MarketCtx {
            as_of: "2026-04-21".into(),
            raw_close: 0.25,
            ..Default::default()
        };
        let stale = (false, "标的滞后 108 个交易日".to_string());
        let r = check_baseline(&a, &m, stale);
        assert!(
            !r[1].passed,
            "停牌/退市壳必须判不通过（不许拿几个月前的价格给今天的建议）"
        );

        let fresh = (true, "标的最后交易日 2026-09-30".to_string());
        let r2 = check_baseline(&a, &m, fresh);
        assert!(r2[1].passed, "新鲜度通过时 BASE-02 应放行");
    }

    /// 2026-10-06 实测抓到的真 bug：旧实现只判“有没有给 --stop”，于是 11.57 的票
    /// 填 --stop 1400 也能通过。现在必须判**方向**：做多止损在现价上方 = 参数填反 = 拒。
    #[test]
    fn baseline_rejects_stop_on_wrong_side() {
        let m = MarketCtx {
            as_of: "2026-09-30".into(),
            raw_close: 11.57,
            ..Default::default()
        };
        // 做多 + 止损在现价上方（1400）→ 必须不通过
        let a_long_bad = AdviseArgs {
            code: "000001.SZ".into(),
            dir: "long".into(),
            stop: Some(1400.0),
            ..Default::default()
        };
        let r = check_baseline(&a_long_bad, &m, (true, "test".to_string()));
        assert!(!r[0].passed, "做多却把止损放在现价上方，必须判不通过");
        // 做多 + 止损在现价下方（10.0）→ 通过
        let a_long_ok = AdviseArgs {
            stop: Some(10.0),
            ..a_long_bad
        };
        assert!(check_baseline(&a_long_ok, &m, (true, "test".to_string()))[0].passed);
        // 做空 + 止损在现价下方 → 必须不通过
        let a_short_bad = AdviseArgs {
            code: "000001.SZ".into(),
            dir: "short".into(),
            stop: Some(10.0),
            ..Default::default()
        };
        assert!(
            !check_baseline(&a_short_bad, &m, (true, "test".to_string()))[0].passed,
            "做空却把止损放在现价下方，必须判不通过"
        );
        // 做空 + 止损在现价上方 → 通过
        let a_short_ok = AdviseArgs {
            stop: Some(13.0),
            ..a_short_bad
        };
        assert!(check_baseline(&a_short_ok, &m, (true, "test".to_string()))[0].passed);
    }

    /// 拿不到现价（raw_close=0）时，止损方向无法判定 → fail-closed。
    #[test]
    fn baseline_fails_closed_when_price_unknown() {
        let m = MarketCtx {
            as_of: "2026-09-30".into(),
            raw_close: 0.0,
            ..Default::default()
        };
        let a = AdviseArgs {
            dir: "long".into(),
            stop: Some(10.0),
            ..Default::default()
        };
        assert!(
            !check_baseline(&a, &m, (true, "test".to_string()))[0].passed,
            "现价未知不许放行止损判定"
        );
    }
    /// 市场宽度/波动率口径锁定。
    /// 60 个正交替序列（+1%/-1% 各 30 个）：均值恰为 0，样本方差 = 60*(0.01^2)/59，
    /// 年化 = sqrt(方差) * sqrt(244)。**手算过再写死**（2026-10-06：首版期望值手算错，
    /// 实测 0.157523 与解析值逐位相符 —— 是测试写错，不是代码错）。
    #[test]
    fn vol60_annual_is_sample_stddev_annualized() {
        let rets: Vec<f64> = (0..120)
            .map(|i| if i % 2 == 0 { 0.01 } else { -0.01 })
            .collect();
        let expect = (60.0 * 0.01f64.powi(2) / 59.0).sqrt() * 244.0f64.sqrt();
        let v = vol60_annual(&rets, rets.len());
        assert!(
            (v - expect).abs() < 1e-12,
            "年化口径应为 sqrt(sum((x-mu)^2)/(n-1)) * sqrt(244)：expect={expect} got={v}"
        );
        assert!(
            vol60_annual(&rets, 30).is_nan(),
            "不足 60 个样本必须返回 NaN（不许用短窗口冒充）"
        );
    }

    #[test]
    fn stability_flags_opposite_directions() {
        // D6 判据的核心：前后半段增量**同号**才算同向；反号即「不稳定」。
        let same = Stability {
            horizon: 5,
            n_a: 100,
            n_b: 90,
            edge_a_pp: 3.1,
            edge_b_pp: 2.9,
        };
        assert!(same.same_direction(), "同号应判同向");
        let flip = Stability {
            horizon: 5,
            n_a: 100,
            n_b: 90,
            edge_a_pp: 4.0,
            edge_b_pp: -1.5,
        };
        assert!(!flip.same_direction(), "反号必须判不稳定");
        // NaN（某段样本为空）不许被当成「同向」—— fail-closed。
        let nan = Stability {
            horizon: 5,
            n_a: 0,
            n_b: 90,
            edge_a_pp: f64::NAN,
            edge_b_pp: 2.0,
        };
        assert!(!nan.same_direction(), "NaN 必须判不稳定（不许默认通过）");
        // 两段都恰好为 0：乘积为 0，不算同向。
        let zero = Stability {
            horizon: 5,
            n_a: 50,
            n_b: 50,
            edge_a_pp: 0.0,
            edge_b_pp: 0.0,
        };
        assert!(!zero.same_direction(), "零增量不构成同向证据");
    }
    #[test]
    fn forward_returns_uses_bar_offset_not_event_index() {
        // 🔴 本阶段最重要的回归：旧实现把「往后第 i+h 次命中」当成「第 h 个交易日」，
        // 实测后果是两事件最大间隔 2003 天、报出的极值实为跨年总涨跌，均值完全不可信。
        //
        // 构造 100 根 bar，价 = 100+i，命中第 0/25/50 根（间隔 25 > 冷却期 20，故 3 个事件）。
        //   按 bar 位移（正确）：D+1 = close[1]/close[0]-1 = 101/100-1 = **1%**
        //   按事件序号（旧错）：D+1 = close[25]/close[0]-1 = 125/100-1 = **25%**
        // 差 25 倍 —— 这个断言只要有人改回按事件序号取价，就会立刻失败。
        let mut seq: Vec<(f64, bool)> = (0..100)
            .map(|i| (100.0 + i as f64, i == 0 || i == 25 || i == 50))
            .collect();
        let r = forward_returns(&mut seq, &[1, 5, 20]);
        assert_eq!(r.n_events, 3, "命中 3 根、间隔 > 冷却期 → 3 个事件");
        let d1 = r.per_h.get(&1).expect("D+1 应有样本");
        assert_eq!(d1.len(), 3, "3 个事件各出一个 D+1 样本");
        assert!(
            (d1[0] - 0.01).abs() < 1e-12,
            "D+1 必须取**下一根 bar**（101/100-1=1%），实际 {:.6}（若是 0.25 说明又按事件序号取价了）",
            d1[0]
        );
        // 尾部：第 50 根之后还有 49 根，D+20 三个事件都够；第 0 根后不足 20 根的情况由下个测试覆盖。
        let d20 = r.per_h.get(&20).expect("D+20 应有样本");
        assert_eq!(d20.len(), 3, "三个事件后面都还有 >=20 根 bar");
    }

    #[test]
    fn forward_returns_respects_cooldown_and_tail() {
        // 冷却期：同一标的 20 个 bar 内只认第一次越线 —— 连续命中压成 1 个事件。
        let mut seq: Vec<(f64, bool)> = (0..30).map(|i| (100.0, i < 4)).collect();
        let r = forward_returns(&mut seq, &[1]);
        assert_eq!(r.n_events, 1, "连续命中应被冷却期压成 1 个事件");
        assert!(
            r.per_h.is_empty(),
            "事件 < 3 → 不给收益样本（样本极稀不参与统计）"
        );
        // 尾部不足 h 根：丢弃该样本，不 panic、不外推。
        // 3 个事件都在末尾 2 根内 → D+1/D+5 都取不到未来价。
        let mut tail: Vec<(f64, bool)> = (0..100)
            .map(|i| (100.0, i == 97 || i == 99 || i == 98))
            .collect();
        // 97/98/99 连续命中 → 冷却期只留 97 一个 → <3 事件 → 空
        let rt = forward_returns(&mut tail, &[1, 5, 20]);
        assert_eq!(rt.n_events, 1, "97/98/99 连续 → 只认 97");
        assert!(rt.per_h.is_empty());
    }

    #[test]
    fn forward_returns_drops_nonpositive_prices() {
        // 未来价 <= 0（脏数据）不许进统计 —— 否则比值会出荒谬值。
        // 构造：3 个事件（0/25/50），把第 1 根 bar 的价格设成 0 → 事件 0 的 D+1 必须被丢掉。
        let mut seq: Vec<(f64, bool)> = (0..100)
            .map(|i| (100.0 + i as f64, i == 0 || i == 25 || i == 50))
            .collect();
        seq[1].0 = 0.0;
        let r = forward_returns(&mut seq, &[1, 20]);
        assert_eq!(r.n_events, 3);
        assert_eq!(
            r.per_h.get(&1).map(|v| v.len()),
            Some(2),
            "事件 0 的未来价为 0 → 只有另外 2 个事件的 D+1 进统计"
        );
        assert!(
            r.per_h.get(&1).unwrap().iter().all(|x| x.is_finite()),
            "不许有 NaN/Inf 进统计"
        );
        assert_eq!(
            r.per_h.get(&20).map(|v| v.len()),
            Some(3),
            "D+20 不受第 1 根影响"
        );
    }
    #[test]
    fn pct_rank_is_monotone_and_bounded() {
        let s = vec![1.0, 2.0, 3.0, 4.0, 5.0];
        assert!((pct_rank(&s, 0.5) - 0.0).abs() < 1e-9);
        assert!((pct_rank(&s, 5.0) - 1.0).abs() < 1e-9);
        assert!((pct_rank(&s, 3.0) - 0.6).abs() < 1e-9);
    }

    #[test]
    fn search_ranks_title_match_above_body_match() {
        let mk = |title: &str, body: &str| Card {
            title: title.into(),
            body: body.into(),
            level: "inform".into(),
            id: title.into(),
            ..Default::default()
        };
        let cards = vec![
            mk("仓位管理", "无关内容"),
            mk(
                "无关标题",
                "这里谈到仓位管理的一点点内容，而且这句话本身相当长所以 BM25 会惩罚它",
            ),
        ];
        let h = search(&cards, "仓位管理", 5, None, None);
        assert!(!h.is_empty());
        assert_eq!(h[0].title, "仓位管理", "标题命中应排第一");
    }

    #[test]
    fn search_caps_near_duplicate_series_but_still_fills_limit() {
        // 实测症状（2026-10-06）：查「市场情绪」top5 **全是同一券商的同系列周报**（5/5），
        // 近重复把其他来源的证据挤出去了。
        //
        // ⚠️ 契约是「**多样性在前段生效，之后回填**」，不是「全程每系列 ≤2」：
        //   回填是故意的 —— 多样性是排序偏好，不是硬过滤（硬过滤会让
        //   「库里只有一个系列」的查询只返回 2 条，等于拿召回换观感）。
        //   因此返回值**不是全局按分数单调**的：先给多样化的前段，再给余下。
        let mk = |title: &str, body: &str| Card {
            title: title.into(),
            body: body.into(),
            level: "inform".into(),
            id: title.into(),
            ..Default::default()
        };
        let mut cards = Vec::new();
        for i in 0..6 {
            cards.push(mk(
                &format!("市场情绪监测周报：第{i}期"),
                "市场情绪 追踪内容",
            ));
        }
        cards.push(mk("情绪与流动性跟踪：某期", "市场情绪 相关"));
        cards.push(mk("量化择时月报：某期", "市场情绪 相关"));
        let h = search(&cards, "市场情绪", 5, None, None);
        assert_eq!(h.len(), 5, "必须给满 limit（回填生效），不许因多样性而少给");
        // 多样性前段 = 全部命中过一遍 cap 的结果：6+1+1 张里，同系列只取 2，故前 4 条。
        let n_diverse = 4;
        let head: Vec<&str> = h[..n_diverse]
            .iter()
            .map(|x| title_series(&x.title))
            .collect();
        let dup = head.iter().filter(|s| **s == "市场情绪监测周报").count();
        assert_eq!(
            dup, MAX_PER_TITLE_SERIES,
            "多样性前段内同系列应为 {MAX_PER_TITLE_SERIES} 条，实际 {dup}：{head:?}"
        );
        // 关键：**异系列必须排在回填的近重复之前** —— 这是本改动的全部意义。
        assert!(
            head.contains(&"情绪与流动性跟踪") && head.contains(&"量化择时月报"),
            "其他来源必须挤进前段，否则多样性等于没做：{head:?}"
        );
    }

    #[test]
    fn title_series_splits_on_both_colon_styles() {
        assert_eq!(
            title_series("市场情绪监测周报：市场情绪趋于谨慎"),
            "市场情绪监测周报"
        );
        assert_eq!(title_series("策略周报: 注意仓位"), "策略周报");
        assert_eq!(title_series("没有冒号的标题"), "没有冒号的标题");
    }
    #[test]
    fn snippet_centers_on_hit_with_ellipsis() {
        let body = "前面填充内容很长很长很长很长很长很长很长很长很长很长很长很长仓位管理后面的内容";
        let s = make_snippet(body, &snip_tokens("仓位管理"), 5, &HashSet::new());
        assert!(s.contains("仓位"), "{s}");
        assert!(
            s.starts_with('…') && s.ends_with('…'),
            "两侧应有省略号：{s}"
        );
    }

    #[test]
    fn decision_done_recognises_both_writers_and_fails_closed() {
        // kb decide 写侧的「已做/未做」与用户手写的「我做了/我没做」都要认。
        assert_eq!(decision_done("已做"), Some(true));
        assert_eq!(decision_done("未做"), Some(false));
        assert_eq!(decision_done("我做了，但只做了一半"), Some(true));
        assert_eq!(decision_done("我没做"), Some(false));
        assert_eq!(decision_done("没做，价格没到"), Some(false));
        // 🔴 fail-closed：认不出来一律 None ⇒ 归「无法归因」，**不许默认成「做了」**。
        assert_eq!(decision_done(""), None);
        assert_eq!(decision_done("   "), None);
        assert_eq!(decision_done("再想想"), None);
        assert_eq!(decision_done("也许吧"), None);
    }

    #[test]
    fn classify_attribution_separates_rule_error_from_execution_error() {
        use Attribution::*;
        // long：涨了才对。
        assert_eq!(
            classify_attribution("long", Some(0.03), Some("已做")),
            RightDone
        );
        assert_eq!(
            classify_attribution("long", Some(0.03), Some("未做")),
            RightMissed
        );
        assert_eq!(
            classify_attribution("long", Some(-0.03), Some("已做")),
            WrongDone
        );
        assert_eq!(
            classify_attribution("long", Some(-0.03), Some("未做")),
            WrongAvoided
        );
        // short：**跌了才对** —— 方向判反就会把「规则对」记成「规则错」。
        assert_eq!(
            classify_attribution("short", Some(-0.03), Some("已做")),
            RightDone
        );
        assert_eq!(
            classify_attribution("short", Some(0.03), Some("已做")),
            WrongDone
        );
        assert_eq!(
            classify_attribution("short", Some(-0.03), Some("未做")),
            RightMissed
        );
        // watch：不给方向 ⇒ 单列，绝不充命中率。
        assert_eq!(
            classify_attribution("watch", Some(0.5), Some("已做")),
            WatchOnly
        );
        // 决定缺失 / 认不出来 ⇒ 无法归因（不是「没做」）。
        assert_eq!(classify_attribution("long", Some(0.03), None), NoDecision);
        assert_eq!(
            classify_attribution("long", Some(0.03), Some("")),
            NoDecision
        );
        assert_eq!(
            classify_attribution("long", Some(0.03), Some("再想想")),
            NoDecision
        );
        // 未到期 / 停牌取不到价 ⇒ 待观察，不猜。
        assert_eq!(classify_attribution("long", None, Some("已做")), Pending);
    }

    #[test]
    fn attribution_tally_counts_and_separates() {
        let mut t = AttributionTally::default();
        for a in [
            Attribution::RightDone,
            Attribution::RightDone,
            Attribution::RightMissed,
            Attribution::WrongDone,
            Attribution::NoDecision,
            Attribution::WatchOnly,
            Attribution::Pending,
        ] {
            t.add(a);
        }
        assert_eq!(t.total(), 7, "七类一个都不能丢");
        assert_eq!(
            t.attributable(),
            4,
            "可归因 = 2×2 表内 = 4（不含决定缺失/watch/未到期）"
        );
        assert_eq!(t.right_done, 2);
        assert_eq!(t.no_decision, 1);
    }
    #[test]
    fn parse_id_list_handles_commas_spaces_and_brackets() {
        assert_eq!(parse_id_list("A-1"), vec!["A-1"]);
        assert_eq!(parse_id_list("A-1, B-2"), vec!["A-1", "B-2"]);
        assert_eq!(parse_id_list("A-1 B-2"), vec!["A-1", "B-2"]);
        assert_eq!(parse_id_list("[A-1,B-2]"), vec!["A-1", "B-2"]);
        assert_eq!(parse_id_list("'A-1', 'B-2'"), vec!["A-1", "B-2"]);
        assert!(parse_id_list("").is_empty());
        assert!(parse_id_list("  ,  ").is_empty(), "只有分隔符不该产出空 id");
    }

    #[test]
    fn audit_supersession_flags_dangling_asymmetric_and_selfref() {
        let mk = |id: &str, sup: &str, by: &str| Card {
            id: id.into(),
            supersedes: sup.into(),
            superseded_by: by.into(),
            ..Default::default()
        };
        // 干净的一对：A 取代 B，B 回指 A。
        let ok = vec![mk("A", "B", ""), mk("B", "", "A")];
        let a = audit_supersession(&ok);
        assert!(a.clean(), "应该干净：{:?}", a);
        assert_eq!(a.n_superseded, 1, "B 有后继");
        assert_eq!(a.n_refs, 1);
        // 悬挂：指向不存在的 id。
        let dang = vec![mk("A", "不存在", "")];
        let a = audit_supersession(&dang);
        assert_eq!(a.dangling.len(), 1, "{:?}", a);
        assert!(!a.clean());
        // superseded_by 指向不存在也算悬挂。
        let dang2 = vec![mk("A", "", "不存在")];
        assert_eq!(audit_supersession(&dang2).dangling.len(), 1);
        // 不对称：A 说取代 B，但 B 没写被 A 取代。
        let asym = vec![mk("A", "B", ""), mk("B", "", "")];
        let a = audit_supersession(&asym);
        assert_eq!(a.asymmetric.len(), 1, "{:?}", a);
        assert!(a.asymmetric[0].contains("superseded_by"), "{:?}", a);
        // 不对称之二：B 指向了别人。
        let asym2 = vec![mk("A", "B", ""), mk("B", "", "C"), mk("C", "", "")];
        assert_eq!(audit_supersession(&asym2).asymmetric.len(), 1);
        // 自指。
        let selfr = vec![mk("A", "A", "")];
        let a = audit_supersession(&selfr);
        assert_eq!(a.self_ref.len(), 1, "{:?}", a);
        assert!(a.dangling.is_empty(), "自指不该同时算悬挂（否则重复报错）");
    }

    #[test]
    fn search_excludes_superseded_cards() {
        // 取代链的核心承诺：**已被取代的卡不进检索面**。
        let mk = |id: &str, title: &str, body: &str, by: &str| Card {
            id: id.into(),
            title: title.into(),
            body: body.into(),
            level: "inform".into(),
            superseded_by: by.into(),
            ..Default::default()
        };
        let cards = vec![
            mk("OLD", "仓位上限 30%", "仓位管理 旧结论", "NEW"),
            mk("NEW", "仓位上限 20%", "仓位管理 新结论", ""),
        ];
        let h = search(&cards, "仓位管理", 5, None, None);
        assert_eq!(
            h.len(),
            1,
            "被取代的卡必须被滤掉：{:?}",
            h.iter().map(|x| &x.id).collect::<Vec<_>>()
        );
        assert_eq!(h[0].id, "NEW");
    }

    #[test]
    fn valid_to_expired_is_reference_date_based_and_fail_open() {
        assert!(
            valid_to_expired("2026-01-01", "2026-10-06"),
            "早于参照日 = 已失效"
        );
        assert!(
            !valid_to_expired("2026-12-31", "2026-10-06"),
            "晚于参照日 = 仍有效"
        );
        assert!(
            !valid_to_expired("2026-10-06", "2026-10-06"),
            "当天不算失效"
        );
        // 关键：同一条知识，换个参照日结论相反 —— 回测到 2020 年时它还没失效。
        assert!(!valid_to_expired("2026-01-01", "2020-01-01"));
        // fail-open：没写 / 写错一律不判失效（不替用户瞎猜）。
        assert!(!valid_to_expired("", "2026-10-06"));
        assert!(!valid_to_expired("不是日期", "2026-10-06"));
        assert!(!valid_to_expired("2026-01-01", ""), "参照日缺失不许猜");
        assert!(
            !valid_to_expired("二〇二六年", "2026-10-06"),
            "多字节不许 panic"
        );
    }
    #[test]
    fn template_lines_detects_corpus_boilerplate_not_content() {
        // 样板识别靠**行级 DF**（在多数卡里一字不差地重复）—— 自维护，不硬编码清单。
        // 这里构造 6 张卡：5 张共享同一段免责声明（83% > 30% 阈值），正文各不相同。
        let mut cards = Vec::new();
        for i in 0..6 {
            let boiler = i < 5;
            let body = format!(
                "{}\n## 命题 / 事实\n第 {i} 张卡独有的正文内容，说的是不同的东西。\n",
                if boiler {
                    "> 本卡是研报摘要卡，只有引用权，不构成买卖理由。"
                } else {
                    "这一行只有第 6 张卡才有，不该被判成样板。"
                }
            );
            cards.push(Card {
                body,
                ..Default::default()
            });
        }
        let tpl = template_lines(&cards);
        assert!(
            tpl.contains("> 本卡是研报摘要卡，只有引用权，不构成买卖理由。"),
            "5/6 = 83% 超过阈值，应被判为样板：{tpl:?}"
        );
        // 每张卡独有的正文**绝不能**被判成样板（否则等于删内容）。
        for i in 0..6 {
            let uniq = format!("第 {i} 张卡独有的正文内容，说的是不同的东西。");
            assert!(!tpl.contains(&uniq), "独有正文被误判为样板：{uniq}");
        }
        // 结构性标题 df=6/6 也会被判为样板 —— 这是**有意**的：
        // 「命题 / 事实」是卡模板的小节名，不是任何一张卡的知识内容。
        assert!(tpl.contains("## 命题 / 事实"), "共有的小节名应被判为样板");
    }

    #[test]
    fn template_lines_fail_open_on_tiny_corpus() {
        // 卡太少时 DF 判据不可靠 ⇒ 必须**不排除任何行**（fail-open，不误删内容）。
        let mut cards = Vec::new();
        for _ in 0..3 {
            cards.push(Card {
                body: "同一行在 3 张卡里都出现，但卡太少不该判样板。".into(),
                ..Default::default()
            });
        }
        assert!(template_lines(&cards).is_empty(), "少于 5 张卡必须返回空集");
    }

    #[test]
    fn trunc_respects_display_width() {
        let t = trunc("仓位管理上限规则", 7);
        assert_eq!(disp_width(&t), 7, "{t}");
    }

    // ------------------------------------------------ 建议台账（task-1：落盘 + 复查）

    #[test]
    fn decision_note_skips_frontmatter_regression() {
        // 回归：2026-10-06 端到端实测 —— 决定文件以 `---` 开头，而 `---` 既非空
        // 也不以 # 开头 ⇒ 原实现把它当决定内容，kb review 的「决定」列全是 `---`。
        let body =
            "---\nid: DEC-x\ntitle: '决定回填 x'\n---\n\n# 决定回填｜x\n\n未做\n\n原因：价格没到\n";
        assert_eq!(
            decision_note(body),
            "未做",
            "必须跳过 frontmatter 与 # 标题"
        );
    }

    #[test]
    fn decision_note_handles_plain_user_written_file() {
        // 用户手写的决定文件（V0 口径）：第一行就是摘要，没有 frontmatter。
        assert_eq!(decision_note("我做了\n"), "我做了");
        // 前导空行与注释要跳过
        assert_eq!(
            decision_note("\n\n# 备注\n\n没做，价格没到\n"),
            "没做，价格没到"
        );
        // 分隔行不算内容
        assert_eq!(
            decision_note("---\n\n已做\n"),
            "",
            "只有分隔线时不应取到 ---"
        );
        // 空文件
        assert_eq!(decision_note(""), "");
    }

    #[test]
    fn render_decision_first_meaningful_line_is_the_verdict() {
        // 写侧与读侧必须对齐：render 出来的文件，读回来的摘要必须是「已做/未做」。
        let did = render_decision("2026-10-06-600519.SH-1", true, "", "(未记)", "reject");
        assert_eq!(decision_note(&did), "已做");
        let not = render_decision(
            "2026-10-06-600519.SH-1",
            false,
            "价格没到",
            "(未记)",
            "reject",
        );
        assert_eq!(decision_note(&not), "未做");
        assert!(not.contains("价格没到"), "原因要落盘");
        // 未填原因也必须显式写「未说明」，不许留空让人猜
        let blank = render_decision("x-1", false, "", "(未记)", "reject");
        assert!(blank.contains("（未说明）"), "未填原因要显式标注");
    }
    #[test]
    fn log_stem_is_deterministic_and_sanitized() {
        assert_eq!(
            log_stem("2026-10-06", "000001.SZ", 1),
            "2026-10-06-000001.SZ-1"
        );
        assert_eq!(
            log_stem("2026-10-06", "000001.SZ", 12),
            "2026-10-06-000001.SZ-12"
        );
        // 外部输入不许决定路径（台账文件名是程序生成物）
        assert_eq!(safe_token("a/b\\c:d*e"), "a_b_c_d_e");
        assert_eq!(safe_token("000001.SZ"), "000001.SZ");
        assert_eq!(seq_of_stem("2026-10-06-000001.SZ-13"), 13);
        assert_eq!(seq_of_stem("没有序号"), 0);
    }

    #[test]
    fn next_seq_only_counts_same_prefix_json() {
        let names: Vec<String> = [
            "2026-10-06-000001.SZ-1.json",
            "2026-10-06-000001.SZ-2.json",
            "2026-10-06-000001.SZ-2.md",       // 侧车不算
            "2026-10-06-000001.SZ-9.json.tmp", // 中断残件不算
            "2026-10-06-600519.SH-7.json",     // 别的代码不算
            "2026-10-05-000001.SZ-8.json",     // 别的日期不算
            "2026-10-06-000001.SZ-abc.json",   // 非数字不算
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        assert_eq!(next_seq(&names, "2026-10-06-000001.SZ-"), 3);
        assert_eq!(next_seq(&[], "2026-10-06-000001.SZ-"), 1);
    }

    #[test]
    fn decision_matches_does_not_leak_seq_prefix() {
        assert!(decision_matches(
            "2026-10-06-000001.SZ-1",
            "2026-10-06-000001.SZ-1"
        ));
        assert!(decision_matches(
            "2026-10-06-000001.SZ-1-我做了",
            "2026-10-06-000001.SZ-1"
        ));
        assert!(
            !decision_matches("2026-10-06-000001.SZ-11", "2026-10-06-000001.SZ-1"),
            "seq=11 的决定文件不许被 seq=1 吞掉"
        );
        assert!(!decision_matches(
            "2026-10-06-000001.SZ-2",
            "2026-10-06-000001.SZ-1"
        ));
        assert!(!decision_matches("随便一个文件", ""), "空主干不许匹配一切");
    }

    #[test]
    fn card_known_at_reads_publish_date_from_id() {
        assert_eq!(
            card_known_at("RP-20181127-6a3b6395"),
            Some("2018-11-27".to_string()),
            "研报卡的 id 前缀就是发布日"
        );
        // 方法论 / 纪律 / 实操卡没有时点 ⇒ None（任何基准日都可用）。
        assert_eq!(card_known_at("METHOD-12"), None);
        assert_eq!(card_known_at("DISC-001"), None);
        assert_eq!(card_known_at("PRAC-001"), None);
        // 畸形 id 一律 None，不许 panic、不许猜。
        assert_eq!(card_known_at("RP-2018-6a3b6395"), None, "位数不足");
        assert_eq!(card_known_at("RP-20181345-abcd"), None, "月份非法");
        assert_eq!(card_known_at("RP-二〇一八-abcd"), None, "多字节不许 panic");
        assert_eq!(card_known_at(""), None);
        // KB-01（2026-10-11）：LIT- 精华卡与 RP- 同构（LIT-<发布日>-<8hex>），必须同样可解析。
        // 回归锚：修复前这两条断言失败（闸门只认 RP- ⇒ 37 张 LIT- 卡整体漏过 --asof）。
        assert_eq!(
            card_known_at("LIT-20170124-62e76a6a"),
            Some("2017-01-24".to_string()),
            "LIT- 精华卡的 id 前缀同样是发布日"
        );
        assert_eq!(card_known_at("LIT-20181345-abcd"), None, "LIT- 月份非法");
        assert_eq!(card_known_at("LIT-"), None);
    }

    #[test]
    fn knowledge_date_gate_blocks_lookahead() {
        // 防前视的核心断言：--asof 20190115 时，2019-10-15 发布的研报必须被挡，
        // 而 2018-11-27 的放行、同日发布的也放行、无日期的放行。
        let asof = "2019-01-15";
        let mut n_future = 0usize;
        let ok = |id: &str, nf: &mut usize| match card_known_at(id) {
            Some(k) => {
                if k.as_str() > asof {
                    *nf += 1;
                    false
                } else {
                    true
                }
            }
            None => true,
        };
        assert!(
            ok("RP-20181127-6a3b6395", &mut n_future),
            "早于基准日应放行"
        );
        assert!(ok("RP-20190115-aaaaaaaa", &mut n_future), "同日应放行");
        assert!(
            !ok("RP-20191015-3298f4e2", &mut n_future),
            "晚于基准日必须挡"
        );
        assert!(!ok("RP-20260709-46e25ffb", &mut n_future), "7 年后更必须挡");
        // KB-01 回归：LIT- 卡同样受闸门约束（修复前带未来日期的 LIT- 卡全部漏过）。
        assert!(
            !ok("LIT-20260709-46e25ffb", &mut n_future),
            "LIT- 未来卡必须挡"
        );
        assert!(
            ok("LIT-20170124-62e76a6a", &mut n_future),
            "LIT- 过去卡应放行"
        );
        assert!(ok("METHOD-12", &mut n_future), "方法论卡不随时点变化，放行");
        assert_eq!(n_future, 3, "正好 3 条被挡，且要被计数上报");
    }
    #[test]
    fn shelf_life_is_signed_and_reference_date_dependent() {
        // 负 = 已过期；正 = 还剩。
        assert_eq!(shelf_life_days("2026-10-16", "2026-10-06"), Some(10));
        assert_eq!(shelf_life_days("2026-09-26", "2026-10-06"), Some(-10));
        assert_eq!(
            shelf_life_days("2026-10-06", "2026-10-06"),
            Some(0),
            "当天到期不算过期"
        );
        // 🔴 参照日必须可变 —— 这是防前视的关键：同一张 2019 年的卡，
        //    在"今天"看已过期，在 2019 年的回测里**没过期**。
        let rb = "2019-02-27";
        assert!(
            shelf_life_days(rb, "2026-10-06").unwrap() < 0,
            "今天看已过期"
        );
        assert!(
            shelf_life_days(rb, "2019-01-15").unwrap() > 0,
            "2019 年回测里没过期"
        );
        // fail-closed：无保质期 / 日期非法一律 None（不猜、不当成"没过期"）。
        assert_eq!(shelf_life_days("", "2026-10-06"), None);
        assert_eq!(shelf_life_days("不是日期", "2026-10-06"), None);
        assert_eq!(shelf_life_days("2026-13-40", "2026-10-06"), None);
        assert_eq!(shelf_life_days("2026-10-06", ""), None, "参照日缺失不许猜");
        // 多字节不许 panic（parse_ymd 用 get() 而非字节切片）。
        assert_eq!(shelf_life_days("二〇二六年", "2026-10-06"), None);
    }

    #[test]
    fn shelf_life_label_marks_expiry_and_stays_silent_when_unknown() {
        assert_eq!(shelf_life_label(None), "", "无保质期不该瞎标");
        assert!(shelf_life_label(Some(-2778)).contains("已过保质期"));
        assert!(shelf_life_label(Some(-2778)).contains("2778"));
        assert!(shelf_life_label(Some(30)).contains("还剩"));
    }
    #[test]
    fn local_date_uses_plus8_offset() {
        assert_eq!(fmt_date(0), "1970-01-01");
        assert_eq!(fmt_date(DAY_SECS), "1970-01-02");
        assert_eq!(
            fmt_date(-60),
            "1970-01-01",
            "-60s 在本地区间仍是 1 号 07:59"
        );
        assert_eq!(fmt_date(-28_801), "1969-12-31");
        assert_eq!(fmt_stamp(0), "1970-01-01T08:00:00+08:00");
    }

    #[test]
    fn civil_days_roundtrip_and_leap_day() {
        // epoch 常量由 Python 独立算出（不与被测代码同源）：
        //   2026-09-30T00:00:00+08:00 = 1790697600
        //   2024-02-29T00:00:00+08:00 = 1709136000
        assert_eq!(fmt_date(1_790_697_600), "2026-09-30");
        assert_eq!(fmt_date(1_709_136_000), "2024-02-29", "闰日必须算对");
        assert_eq!(fmt_date(1_709_136_000 - DAY_SECS), "2024-02-28");
        for s in [0i64, 1_000_000_000, 1_709_136_000, 1_790_697_600] {
            let (y, m, d) = parse_ymd(&fmt_date(s)).unwrap();
            assert_eq!(
                days_from_civil(y, m, d),
                (s + CN_OFFSET_SECS).div_euclid(DAY_SECS),
                "civil 转换必须是双射：{s}"
            );
        }
        assert!(parse_ymd("2026-9-30").is_none());
        assert!(parse_ymd("2026-13-01").is_none());
        assert!(
            parse_ymd("中中中中中中中中中中").is_none(),
            "多字节不许 panic"
        );
    }

    #[test]
    fn date_minus_days_crosses_month_and_year() {
        assert_eq!(date_minus_days("2026-10-06", 7), "2026-09-29");
        assert_eq!(date_minus_days("2026-01-01", 1), "2025-12-31");
        assert_eq!(date_minus_days("2024-03-01", 1), "2024-02-29");
        assert_eq!(
            date_minus_days("不是日期", 3),
            "不是日期",
            "解析失败不许静默变空"
        );
    }

    /// 到期判定**只**用基准日 + 交易日历：同一份输入必须永远同一结果（不含"今天"）。
    #[test]
    fn horizon_schedule_uses_base_date_and_calendar_only() {
        let cal: Vec<String> = [
            "2026-09-25",
            "2026-09-28",
            "2026-09-29",
            "2026-09-30",
            "2026-10-08",
            "2026-10-09",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        let s = horizon_schedule(&cal, "2026-09-25");
        assert_eq!(
            s[0],
            (1, true, Some("2026-09-28".to_string())),
            "D+1 是下一个交易日（跳过周末）"
        );
        assert_eq!(s[1], (5, true, Some("2026-10-09".to_string())));
        assert_eq!(
            s[2],
            (20, false, None),
            "基准日后只有 5 个交易日 → D+20 未到期"
        );
        assert_eq!(horizon_schedule(&cal, "2026-09-25"), s, "两次结果必须一致");
        let s2 = horizon_schedule(&cal, "2026-10-09");
        assert!(
            s2.iter().all(|(_, m, _)| !m),
            "基准日=最新交易日 → 全未到期"
        );
    }

    #[test]
    fn forward_ret_uses_adj_close_and_fails_closed() {
        let mut px = HashMap::new();
        px.insert("2026-09-30".to_string(), 100.0);
        px.insert("2026-10-09".to_string(), 110.0);
        let r = forward_ret(&px, "2026-09-30", Some("2026-10-09")).unwrap();
        assert!((r - 0.10).abs() < 1e-12, "110/100-1 = 10%：{r}");
        assert!(
            forward_ret(&px, "2026-09-30", Some("2026-10-12")).is_none(),
            "缺 D+N 价格必须 None（停牌不插值）"
        );
        assert!(
            forward_ret(&px, "2026-09-29", Some("2026-10-09")).is_none(),
            "缺基准日价格 → None"
        );
    }

    #[test]
    fn direction_hit_only_for_directional() {
        assert_eq!(direction_hit("long", 0.01), Some(true));
        assert_eq!(direction_hit("long", -0.01), Some(false));
        assert_eq!(direction_hit("short", -0.01), Some(true));
        assert_eq!(direction_hit("short", 0.01), Some(false));
        assert_eq!(
            direction_hit("watch", 0.5),
            None,
            "watch 无方向，不许计入命中率"
        );
    }

    #[test]
    fn summarize_counts_only_directional_and_uses_upper_median() {
        // 两对一错：long 涨=对 / short 涨=错 / long 跌=错 / long 涨=对 → 命中 2/4
        // （**故意混入方向反例**：若把 hit 写成"收益>0"，short 那条会被误判成命中，本断言即炸）
        let vals = vec![
            ("long".to_string(), 0.10),
            ("short".to_string(), 0.20),
            ("long".to_string(), -0.30),
            ("long".to_string(), 0.05),
        ];
        let s = summarize(5, &vals, 2, 1);
        assert_eq!(s.n, 4);
        assert_eq!(s.n_watch, 2);
        assert_eq!(s.n_nodata, 1);
        assert!((s.hit - 0.5).abs() < 1e-12, "命中率应为 2/4：{}", s.hit);
        assert!((s.mean - 0.0125).abs() < 1e-12, "均值 {}", s.mean);
        assert!(
            (s.median - 0.10).abs() < 1e-12,
            "上中位数（排序后 v[n/2]=v[2]，与 event_study 同口径）：{}",
            s.median
        );
        assert!((s.worst + 0.30).abs() < 1e-12);
        assert!((s.best - 0.20).abs() < 1e-12);
        // 空样本：全 NaN（不许把"没数据"报成 0% 命中率）
        let e = summarize(1, &[], 0, 0);
        assert_eq!(e.n, 0);
        assert!(e.hit.is_nan() && e.mean.is_nan() && e.median.is_nan());
    }

    #[test]
    fn atomic_write_replaces_content_and_leaves_no_tmp() {
        let dir = std::env::temp_dir().join(format!("kb_atomic_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let p = dir.join("a.json");
        atomic_write(&p, "one").unwrap();
        atomic_write(&p, "two").unwrap(); // 覆盖写
        assert_eq!(std::fs::read_to_string(&p).unwrap(), "two");
        let leftovers: Vec<String> = std::fs::read_dir(&dir)
            .unwrap()
            .flatten()
            .map(|e| e.file_name().to_string_lossy().to_string())
            .filter(|n| n.ends_with(".tmp"))
            .collect();
        assert!(leftovers.is_empty(), "不许留 .tmp：{leftovers:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn atomic_write_fails_closed_when_parent_is_a_file() {
        let dir = std::env::temp_dir().join(format!("kb_atomic_bad_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let blocker = dir.join("not_a_dir");
        std::fs::write(&blocker, "x").unwrap();
        let err = atomic_write(&blocker.join("a.json"), "boom").unwrap_err();
        assert!(!err.is_empty(), "父路径是文件时必须返回 Err（不许 panic）");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn advise_log_seq_increments_and_never_overwrites() {
        let dir = std::env::temp_dir().join(format!("kb_ledger_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let log_dir = dir.join("建议");
        let r1 = reserve_advise_log(&log_dir, "2026-10-06", "000001.SZ").unwrap();
        assert_eq!(r1.stem, "2026-10-06-000001.SZ-1");
        commit_advise_log(&r1, "{\"a\":1}", "# 1").unwrap();
        let r2 = reserve_advise_log(&log_dir, "2026-10-06", "000001.SZ").unwrap();
        assert_eq!(r2.stem, "2026-10-06-000001.SZ-2", "同日同代码必须递增序号");
        commit_advise_log(&r2, "{\"a\":2}", "# 2").unwrap();
        assert_eq!(
            std::fs::read_to_string(&r1.json_path).unwrap(),
            "{\"a\":1}",
            "已有台账绝不许被覆盖"
        );
        assert_eq!(std::fs::read_to_string(&r2.json_path).unwrap(), "{\"a\":2}");
        assert!(
            r1.md_path.exists() && r2.md_path.exists(),
            "人读版必须与机器版同名落盘"
        );
        // 同目录下别的代码互不干扰序号
        let r3 = reserve_advise_log(&log_dir, "2026-10-06", "600519.SH").unwrap();
        assert_eq!(r3.stem, "2026-10-06-600519.SH-1");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn read_ledger_reads_fields_and_reports_residue() {
        let dir = std::env::temp_dir().join(format!("kb_parse_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let log_dir = dir.join("建议");
        let dec_dir = dir.join("决定");
        std::fs::create_dir_all(&log_dir).unwrap();
        std::fs::create_dir_all(&dec_dir).unwrap();
        let body = r#"{"schema":1,"ok":true,"command":"kb advise","data":{"as_of":"2026-09-30","verdict":"insufficient","parsed":{"code":"000001.SZ","dir":"long","stop":10.0},"ledger":{"logged":true,"stem":"2026-10-06-000001.SZ-1","advice_date":"2026-10-06","advised_at":"2026-10-06T11:40:00+08:00","as_of":"2026-09-30","ts_code":"000001.SZ","dir":"long","verdict":"insufficient","stop":10.0,"baserate_enabled":false,"log_path":"x.json","md_path":"x.md"}}}"#;
        std::fs::write(log_dir.join("2026-10-06-000001.SZ-1.json"), body).unwrap();
        std::fs::write(log_dir.join("2026-10-06-000001.SZ-1.md"), "# 人读版").unwrap();
        std::fs::write(log_dir.join("2026-10-06-000001.SZ-2.json.tmp"), "{坏").unwrap();
        std::fs::write(
            dec_dir.join("2026-10-06-000001.SZ-1-决定.md"),
            "# 备注\n我做了\n",
        )
        .unwrap();
        let (entries, warns) = read_ledger(&log_dir, &dec_dir);
        assert_eq!(entries.len(), 1, "只认 .json（.md 侧车与 .tmp 残件不算）");
        let e = &entries[0];
        assert_eq!(e.stem, "2026-10-06-000001.SZ-1");
        assert_eq!(e.seq, 1);
        assert_eq!(e.advice_date, "2026-10-06");
        assert_eq!(e.as_of, "2026-09-30");
        assert_eq!(e.code, "000001.SZ");
        assert_eq!(e.dir, "long");
        assert_eq!(e.stop, Some(10.0));
        assert_eq!(
            e.decision.as_deref(),
            Some("我做了"),
            "决定回填取首个非空非注释行"
        );
        assert_eq!(warns.len(), 1, "残件必须进告警（不许静默）：{warns:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 台账 .md 必须是**可解析的卡**，且带 kb_index: false ——
    /// 排除必须走「显式字段 + 有数」，**不许靠"读不出来"静默丢**：
    /// 2026-10-06 门禁第 16 域 K5 实测抓到过「磁盘 22 张、CLI 只认 20 张」的丢卡。
    #[test]
    fn advise_md_is_parseable_card_with_kb_index_false() {
        let ledger = json!({
            "stem": "2026-10-06-000001.SZ-1",
            "advised_at": "2026-10-06T11:44:29+08:00",
            "advice_date": "2026-10-06",
            "as_of": "2026-09-30",
            "ts_code": "000001.SZ",
            "dir": "long",
            "verdict": "insufficient",
            "stop": 10.0,
            "baserate_enabled": false,
            "log_path": "E:/投资知识库/90-日志/建议/2026-10-06-000001.SZ-1.json",
        });
        let md = advise_md(&ledger, "  【结论】证据不足\n");
        assert!(
            md.starts_with("---\n"),
            "首行必须是 frontmatter 分隔线：{}",
            md.chars().take(20).collect::<String>()
        );
        assert!(md.contains("kb_index: false"), "必须带 kb_index: false");
        let tmp = std::env::temp_dir().join(format!("kb_advmd_{}.md", std::process::id()));
        std::fs::write(&tmp, &md).unwrap();
        let c = parse_card(&tmp, "90-日志/建议/")
            .expect("台账 .md 必须能被 parse_card 解析（解析失败 = 丢卡）");
        assert_eq!(c.id, "ADV-2026-10-06-000001.SZ-1");
        assert_eq!(c.level, "inform");
        assert!(c.kb_excluded, "kb_index:false 必须被读成「排除出检索面」");
        assert_eq!(c.source_kind, "self", "§7(a) 来源强制：缺 source 会被判红");
        assert!(c.source_ref.ends_with(".json"));
        assert_eq!(
            c.tags,
            vec![
                "建议台账".to_string(),
                "000001.SZ".to_string(),
                "long".to_string()
            ]
        );
        assert!(c.volatile, "时效性内容要标 volatile");
        assert!(c.body.contains("【结论】证据不足"), "正文必须保留人读渲染");
        let _ = std::fs::remove_file(&tmp);
    }

    /// 三个数（纳入检索 / 显式排除 / 解析失败）必须都数得出来，
    /// 且 kb_index:false 的台账**不进检索面**（即便关键词命中）。
    #[test]
    fn scan_counts_and_search_excludes_kb_index_false() {
        let root = std::env::temp_dir().join(format!("kb_scan_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("50-标的")).unwrap();
        std::fs::create_dir_all(root.join("90-日志/建议")).unwrap();
        std::fs::write(
            root.join("50-标的/T-1.md"),
            "---\nid: T-1\ntitle: 仓位管理\nlevel: inform\n---\n仓位管理正文",
        )
        .unwrap();
        std::fs::write(
            root.join("90-日志/建议/2026-10-06-000001.SZ-1.md"),
            "---\nid: ADV-1\ntitle: 建议台账\nlevel: inform\nkb_index: false\ntags: [建议台账]\n---\n仓位管理 建议正文",
        )
        .unwrap();
        std::fs::write(root.join("50-标的/坏卡.md"), "没有 frontmatter").unwrap();
        let scan = scan_cards(&root);
        assert_eq!(scan.cards.len(), 2, "可解析 2 张");
        assert_eq!(scan.n_indexed(), 1, "纳入检索 1 张");
        assert_eq!(scan.n_excluded(), 1, "显式排除 1 张");
        assert_eq!(scan.n_failed, 1, "解析失败 1 张（必须可见，门禁断言 = 0）");
        assert_eq!(
            scan.warnings.len(),
            1,
            "失败必须带原文：{:?}",
            scan.warnings
        );
        let hits = search(&scan.cards, "仓位管理", 10, None, None);
        assert_eq!(
            hits.len(),
            1,
            "kb_index:false 不许进检索面：{:?}",
            hits.iter().map(|h| h.id.clone()).collect::<Vec<_>>()
        );
        assert_eq!(hits[0].id, "T-1");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn norm_asof_accepts_two_spellings_and_rejects_garbage() {
        assert_eq!(norm_asof("20260728").unwrap(), "2026-07-28");
        assert_eq!(norm_asof("2026-07-28").unwrap(), "2026-07-28");
        assert_eq!(norm_asof(" 20260728 ").unwrap(), "2026-07-28");
        assert!(norm_asof("2026-13-01").is_err(), "13 月不许过");
        assert!(norm_asof("2026071").is_err());
        assert!(norm_asof("2026/07/28").is_err());
        assert!(norm_asof("不是日期").is_err());
    }

    /// --asof 的硬语义：**必须恰好落在该标的的 bar 日**，不许静默退到最近一天
    /// （否则「以 09-26 为基准」会被悄悄算成「以 09-24 为基准」，事后无法分辨）。
    #[test]
    fn bars_asof_requires_exact_trading_day() {
        let bars: Vec<Bar> = ["2026-09-24", "2026-09-28", "2026-09-29", "2026-09-30"]
            .iter()
            .map(|d| Bar {
                date: d.to_string(),
                close: 1.0,
                vol: 1.0,
                fac: 1.0,
            })
            .collect();
        let b = bars_asof(&bars, "2026-09-29", "000001.SZ").unwrap();
        assert_eq!(b.len(), 3, "截断到该日（含）");
        assert_eq!(b.last().unwrap().date, "2026-09-29");
        let e = bars_asof(&bars, "2026-09-26", "000001.SZ").unwrap_err();
        assert!(e.starts_with("rejected:"), "{e}");
        assert!(e.contains("不静默取最近一天"), "{e}");
        assert!(
            bars_asof(&bars, "2026-10-08", "000001.SZ").is_err(),
            "晚于最后一根 bar 也不许（不许拿「未来」当基准）"
        );
        assert_eq!(
            bars_asof(&bars, "2026-09-24", "000001.SZ").unwrap().len(),
            1,
            "第一根 bar 也可以当基准"
        );
    }

    #[test]
    fn filter_month_matches_advice_date_prefix_only() {
        let mk = |ad: &str, asof: &str| LedgerEntry {
            advice_date: ad.to_string(),
            as_of: asof.to_string(),
            ..Default::default()
        };
        let mut v = vec![
            mk("2026-10-06", "2026-09-01"),
            mk("2026-10-07", "2026-10-07"),
            mk("2026-11-01", "2026-10-30"),
        ];
        // 按**建议日**分组：月底信号（建议日 11-01、基准日 10-30）算 11 月，不算 10 月。
        // 这是刻意的 —— 月度报告回答的是「这个月我被建议了什么」，不是「这个月的行情」。
        filter_month(&mut v, Some("2026-10"));
        assert_eq!(
            v.len(),
            2,
            "{:?}",
            v.iter().map(|e| &e.advice_date).collect::<Vec<_>>()
        );
        assert!(v.iter().all(|e| e.advice_date.starts_with("2026-10")));
        // 空月 ⇒ 全滤掉（不是报错）。
        filter_month(&mut v, Some("2026-12"));
        assert!(v.is_empty());
        // None ⇒ 不过滤。
        let mut v2 = vec![mk("2026-10-06", "")];
        filter_month(&mut v2, None);
        assert_eq!(v2.len(), 1);
    }

    #[test]
    fn filter_days_uses_ledger_newest_date_not_clock() {
        let mk = |d: &str| LedgerEntry {
            advice_date: d.to_string(),
            ..Default::default()
        };
        let mut v = vec![mk("2026-10-06"), mk("2026-09-30"), mk("2026-09-01")];
        filter_days(&mut v, Some(7));
        assert_eq!(
            v.len(),
            2,
            "参照点 = 台账内最新建议日 2026-10-06 − 7 天 = 2026-09-29：{:?}",
            v.iter().map(|e| e.advice_date.clone()).collect::<Vec<_>>()
        );
        let mut v2 = vec![mk("2026-10-06"), mk("2026-09-01")];
        filter_days(&mut v2, None);
        assert_eq!(v2.len(), 2, "不给 --days 不过滤");
    }

    // ── 2026-10-08 review KB-2/KB-3/XD-02：检索面去样板行 / find --json / 旗标白名单 ──
    #[test]
    fn template_lines_are_removed_from_the_retrieval_text() {
        // 6 张卡共有一句样板（≥TEMPLATE_MIN_CARDS 且 DF 达阈值）⇒ 必须从检索文本里消失，
        // 但**标题/正文其余部分仍在**（不能把整张卡删掉）。修复前样板行只出 snippet、照样参与 BM25。
        let tpl = "> 研报属他人叙事：只有引用权，不构成买卖理由";
        let mut cards: Vec<Card> = Vec::new();
        for i in 0..6 {
            let mut c = Card::default();
            c.id = format!("RP-2026010{i}-aaaaaaaa");
            c.title = format!("第{i}张卡");
            c.body = format!("{tpl}\n本卡独有内容 编号{i}\n");
            cards.push(c);
        }
        let skip = template_lines(&cards);
        assert!(skip.contains(tpl), "样板行必须被识别：{skip:?}");
        let txt = card_text(&cards[0], &skip);
        assert!(!txt.contains(tpl), "检索文本里不该再有样板行：{txt}");
        assert!(txt.contains("本卡独有内容"), "正文其余部分必须保留：{txt}");
        // 少于 TEMPLATE_MIN_CARDS 张卡时不做排除（fail-open，别误删真内容）
        assert!(template_lines(&cards[..2]).is_empty());
    }

    #[test]
    fn kb_flags_reject_unknown_and_valueless() {
        let s = |v: &[&str]| v.iter().map(|x| x.to_string()).collect::<Vec<String>>();
        let known = ["--json", "--vault"];
        let valued = ["--vault"];
        assert!(check_kb_flags("stats", &s(&["--json"]), &known, &valued).is_ok());
        assert!(check_kb_flags("stats", &s(&["--vault", "D:/kb"]), &known, &valued).is_ok());
        // 未知参数：修复前 rc=0（静默忽略）
        assert!(check_kb_flags("stats", &s(&["--bogus"]), &known, &valued).is_err());
        // 拼错的 --vault：修复前静默回落默认库并照常出数
        assert!(check_kb_flags("stats", &s(&["--vualt", "C:/nope"]), &known, &valued).is_err());
        // 取值旗标缺值
        assert!(check_kb_flags("stats", &s(&["--vault"]), &known, &valued).is_err());
        assert!(check_kb_flags("stats", &s(&["--vault", "--json"]), &known, &valued).is_err());
    }
}
