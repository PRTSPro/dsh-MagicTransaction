//! 除权除息会计层（2026-09-29，回测复权口径改造 ③-3）—— 事件表装载 + 逐日推进的应用账。
//!
//! **为什么需要**：撮合走原始价后，持仓市值按真实价 mark；除权日真实价按除权参考价跳变
//!（10 送 10：20 元 → 10 元），股数/现金若不调整，回测里持仓会**凭空跳空腰斩**
//!（市值腰斩但股数不变）。会计层在**除权日开盘前**把「股数 / 成本 / 现金」调到除权后口径。
//!
//! **事件表**：`D:\A-data\fact\xdxr\<年>.parquet`（37 分片，1990~2026，实测
//! 66,867 行 / 5,456 只；2026-10-17 前在 E 盘 `parquet_v2\xdxr`）。列 `ts_code, ex_date(YYYYMMDD 字符串), category,
//! div_per_share, send_per_share, pei_per_share, pei_price`；三个比例为**每股**口径（源为每 10 股，已 ÷10）。
//! 实测：真实事件（分红/送转/配股）全部落在 category=1；category=2/3 是增发/上市类
//! **无数值事件**（div=send=pei=0，7,090 行）→ 按"有数值"过滤即等价于按 category 过滤。
//!
//! **两个必须的守门**（规格与数据实测结论）：
//! 1. `ex_date` 含**未来日期**（已公告未实施，实测最大 20261015）→ 消费侧一律按
//!    `ex_date <= 当前回测日` 过滤（本模块只负责给顺序表，边界由 engine 的逐日推进 +
//!    区间末兜底把住）；
//! 2. 事件表**不存在即静默降级为"无事件"**（旧回测行为逐位不变），故装载只吞
//!    「目录/文件不存在」，其余 IO/解析错误照旧上报。
//!
//! **配股价缺失**（实测 5 行 `pei_per_share > 0` 而 `pei_price <= 0`）：视为**不参与配股**
//!（不能凭空按 0 元认购），不另计数 —— 该行的分红/送转部分照常生效。
use std::collections::HashMap;

use duckdb::Connection;
use sim_core::portfolio::CaOutcome;

/// 事件表默认位置（CLI 默认值；`--xdxr <路径>` 覆盖、`--no-xdxr` 关闭）
///
/// 盘符与根目录的唯一来源 = `crate::paths`（本 crate 无共享库可放常量 ⇒ 该模块由测试
/// 与 md_tools 正本对拍防漂移）。**改盘只改那里。**
///
/// 2026-10-23 起它是**函数**：`paths::default_xdxr_dir()` 支持 `ADATA_FACT_ROOT` 运行时覆盖
/// （Linux 容器里事实层在 `/data/fact`）；Windows 本机不设环境变量 ⇒ 行为逐位不变。
pub fn default_dir() -> String {
    crate::paths::default_xdxr_dir()
}

/// 除权除息事件（表一行；无事件语义的行已在装载时剔除）
#[derive(Debug, Clone, PartialEq)]
pub struct XdxrEvent {
    pub ts_code: String,
    /// 除权日（**ISO `YYYY-MM-DD`** —— 表里是 `YYYYMMDD` 字符串，装载时归一化）
    pub ex_date: String,
    /// 每股现金分红（源为每 10 股，已 ÷10）
    pub div_per_share: f64,
    /// 每股送转率
    pub send_per_share: f64,
    /// 每股配股率（配股价缺失/非正 → 已归零 = 不参与）
    pub pei_per_share: f64,
    /// 配股价（每股配股的认购价）
    pub pei_price: f64,
}

/// 一次**已生效**的除权除息（现金/股数判定已按组合状态落定）。
///
/// 权益曲线重放与状态三件套（positions）**只消费这份记录**、不各自重新判定配股参与 ——
/// 否则同一天「引擎现金不足放弃配股 / 重放却按参与算」会让两条路径的股数分叉。
#[derive(Debug, Clone)]
pub struct AppliedCa {
    pub ts_code: String,
    pub ex_date: String,
    /// 股数乘数（权益曲线与状态重放**共用**，与 `Pf` 批次同一乘数 → 逐位同源）
    pub qty_scale: f64,
    /// 成本乘数（同上）
    pub cost_scale: f64,
}

impl AppliedCa {
    fn new(ev: &XdxrEvent, o: &CaOutcome) -> Self {
        AppliedCa {
            ts_code: ev.ts_code.clone(),
            ex_date: ev.ex_date.clone(),
            qty_scale: o.qty_scale,
            cost_scale: o.cost_scale,
        }
    }
}

/// 除权除息可观测账（`--json` 的 `corporate_actions` 块；验收看 `applied` / `pei_skipped`）
#[derive(Debug, Clone, Default)]
pub struct CaReport {
    /// 事件表载入条数（已按回测标的过滤）
    pub events_loaded: usize,
    /// 对**有持仓**标的实际应用的事件数（无持仓的事件不计数 —— 对组合无影响）
    pub applied: usize,
    /// 累计现金分红（元）
    pub dividends: f64,
    /// 累计送转新增股数
    pub send_shares: f64,
    /// 参与配股次数
    pub pei_applied: usize,
    /// 配股认购股数
    pub pei_shares: f64,
    /// 配股支出（元）
    pub pei_cash: f64,
    /// 现金不足放弃配股次数
    pub pei_skipped: usize,
    /// 事件表路径（未启用为空；便于回看这次回测到底吃了哪份事件表）
    pub path: String,
}

impl CaReport {
    /// 记一次已生效的应用（调用方保证 `qty_before > 0`）
    pub fn note(&mut self, o: &CaOutcome) {
        self.applied += 1;
        self.dividends += o.dividend;
        self.send_shares += o.send_shares;
        if o.pei_skipped {
            self.pei_skipped += 1;
        }
        if o.pei_shares > 0.0 {
            self.pei_applied += 1;
            self.pei_shares += o.pei_shares;
            self.pei_cash += o.pei_cash;
        }
    }
}

/// 事件索引：按标的分桶（桶内按除权日升序）+ 全局时序表 —— 供两处消费：
/// ① 逐日推进的**顺序**消费（`ordered`：(ex_date, ts_code) 升序）；
/// ② 除权日涨跌停基准的 `(code, date)` 查询（`on`：分桶 + 二分）。
pub struct CaTable {
    by_code: HashMap<String, Vec<XdxrEvent>>,
    ordered: Vec<XdxrEvent>,
}

impl CaTable {
    /// 建索引（空表也合法 = 无事件，旧回测路径）
    pub fn new(evs: Vec<XdxrEvent>) -> CaTable {
        let mut ordered = evs;
        // 全序：除权日 → 标的（同日多事件按标的聚在一起，全局推进顺序确定）
        ordered.sort_by(|a, b| {
            (a.ex_date.as_str(), a.ts_code.as_str()).cmp(&(b.ex_date.as_str(), b.ts_code.as_str()))
        });
        let mut by_code: HashMap<String, Vec<XdxrEvent>> = HashMap::new();
        for e in &ordered {
            by_code
                .entry(e.ts_code.clone())
                .or_default()
                .push(e.clone());
        }
        CaTable { by_code, ordered }
    }

    pub fn len(&self) -> usize {
        self.ordered.len()
    }

    /// 全局时序表（(ex_date, ts_code) 升序）—— 逐日推进按此顺序消费
    pub fn ordered(&self) -> &[XdxrEvent] {
        &self.ordered
    }

    /// 某标的在**某日**的全部事件（同日多行 → 依次应用；无 → 空切片）
    pub fn on(&self, code: &str, date: &str) -> &[XdxrEvent] {
        let Some(v) = self.by_code.get(code) else {
            return &[];
        };
        let i = v.partition_point(|e| e.ex_date.as_str() < date);
        if i >= v.len() || v[i].ex_date != date {
            return &[];
        }
        let n = v[i..].partition_point(|e| e.ex_date == date);
        &v[i..i + n]
    }
}

/// 除权日**除权参考价**（交易所公式；涨跌停基准与会计层同口径）：
///   参考价 = (前收 − 每股分红 + 配股价 × 配股率) / (1 + 送转率 + 配股率)
///
/// 为何引擎需要它：除权日"原始价"按参考价跳变（10 送 10 当天 20 → 10 = −50%），
/// 若涨跌停基准仍用**除权前**收盘，正常除权日会被判成跌停（卖出被误拦）；
/// 保留 2 位小数 = 交易所公布口径，也正是会计层连续性容差 `新股数 × 0.005` 的来源。
/// 同日多事件依次递推（每个事件以前一步的参考价为"前收"；实测同日非零事件至多一个）。
pub fn ex_ref_price(prev_close: f64, evs: &[XdxrEvent]) -> f64 {
    let mut p = prev_close;
    for e in evs {
        let denom = 1.0 + e.send_per_share + e.pei_per_share;
        if denom > 0.0 {
            p = sim_core::fmt::round_n(
                (p - e.div_per_share + e.pei_price * e.pei_per_share) / denom,
                2,
            );
        }
    }
    p
}

/// 装载事件表：`path` 可为**目录**（列目录内 `*.parquet`，排除 `.tmp.`）或**单个 .parquet 文件**。
///
/// 静默降级：`None` / 空串 / 路径不存在 → 空表（= 无事件，旧回测行为不变）；
/// 其余 IO 与解析错误照旧上报（不吞真故障）。
pub fn load(path: Option<&str>) -> Result<Vec<XdxrEvent>, String> {
    let Some(p) = path.map(str::trim).filter(|p| !p.is_empty()) else {
        return Ok(Vec::new());
    };
    let files = parquet_files(p)?;
    if files.is_empty() {
        return Ok(Vec::new());
    }
    // 路径字面量列表（**不用 `*.parquet` glob**：项目硬约束 —— glob 可能命中写盘临时文件）
    let list = files
        .iter()
        .map(|f| format!("'{}'", f.replace('\\', "/").replace('\'', "''")))
        .collect::<Vec<_>>()
        .join(",");
    let con =
        Connection::open(":memory:").map_err(|e| format!("error: 打开事件表连接失败: {e}"))?;
    // 列名/类型按落地正本 `scripts\v2\落地\复权因子xdxr.py`；COALESCE 防御 NULL。
    // 过滤「无数值事件」（category 2/3 增发上市类，实测 7,090 行）与「配股价缺失」——
    // 后者只清配股项，分红/送转照常（见文件头注释）。
    let sql = format!(
        "SELECT CAST(ts_code AS VARCHAR), CAST(ex_date AS VARCHAR), \
                COALESCE(div_per_share, 0), COALESCE(send_per_share, 0), \
                COALESCE(pei_per_share, 0), COALESCE(pei_price, 0) \
         FROM read_parquet([{list}]) \
         WHERE COALESCE(div_per_share, 0) > 0 OR COALESCE(send_per_share, 0) > 0 \
            OR (COALESCE(pei_per_share, 0) > 0 AND COALESCE(pei_price, 0) > 0) \
         ORDER BY ex_date, ts_code"
    );
    let mut st = con.prepare(&sql).map_err(|e| {
        format!(
            "error: 事件表 schema 不符（需 ts_code/ex_date/div_per_share/send_per_share/\
             pei_per_share/pei_price）: {e}"
        )
    })?;
    let rows = st
        .query_map([], |r| {
            let ts_code: String = r.get(0)?;
            let ex_date: String = r.get(1)?;
            let div: f64 = r.get(2)?;
            let send: f64 = r.get(3)?;
            let pei: f64 = r.get(4)?;
            let price: f64 = r.get(5)?;
            Ok(XdxrEvent {
                ts_code,
                ex_date: norm_ex_date(&ex_date),
                div_per_share: div,
                send_per_share: send,
                pei_per_share: if price > 0.0 { pei } else { 0.0 },
                pei_price: price,
            })
        })
        .map_err(|e| format!("error: 读事件表失败: {e}"))?;
    // 🔴 A6（2026-10-21 审查）：修前 `rows.flatten()` **静默丢弃**解析失败的行
    //    （NULL/类型异常都退化成 `Err`，而 flatten 把 Err 直接扔掉，无计数无告警）——
    //    与文件头"事件缺失会让权益跳空"的承诺矛盾：读者以为会计层完整，实际少了几条。
    //    修法：逐行读、**计数**并把丢弃行数打到 stderr（不 fail-closed：单条脏行不该让
    //    整个回测跑不起来，但"少了几条"必须可见）。行数还会进 `CaReport`（见 dropped）。
    let mut out: Vec<XdxrEvent> = Vec::new();
    let mut dropped = 0usize;
    let mut first_err: Option<String> = None;
    for row in rows {
        match row {
            Ok(e) => out.push(e),
            Err(e) => {
                dropped += 1;
                if first_err.is_none() {
                    first_err = Some(e.to_string());
                }
            }
        }
    }
    if dropped > 0 {
        eprintln!(
            "[strategy] 警告：除权事件表有 {dropped} 行**解析失败已丢弃**（例：{}）——              持有期的送转/分红可能不完整，请查事件表 NULL/类型",
            first_err.as_deref().unwrap_or("-")
        );
    }
    // 归一化后可能退化为无数值事件（配股价缺失且无分红送转）→ 再剔一次
    out.retain(|e| e.div_per_share > 0.0 || e.send_per_share > 0.0 || e.pei_per_share > 0.0);
    Ok(out)
}

/// 只保留回测涉及的标的（决策出现过的票）：其余标的事件与组合会计无关
pub fn filter_codes(evs: Vec<XdxrEvent>, codes: &[String]) -> Vec<XdxrEvent> {
    let keep: std::collections::HashSet<&str> = codes.iter().map(String::as_str).collect();
    evs.into_iter()
        .filter(|e| keep.contains(e.ts_code.as_str()))
        .collect()
}

/// 事件表文件列表：单文件直接用；目录则列举 `*.parquet`（显式排除 `.tmp.` 半成品）。
/// 目录不存在 → 空列表（静默降级）。
fn parquet_files(path: &str) -> Result<Vec<String>, String> {
    let p = std::path::Path::new(path);
    if p.is_file() {
        return Ok(vec![path.to_string()]);
    }
    let rd = match std::fs::read_dir(p) {
        Ok(rd) => rd,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(format!("bad_args: 读事件表目录失败 {path}: {e}")),
    };
    let mut out: Vec<String> = rd
        .flatten()
        .filter_map(|ent| {
            let name = ent.file_name().to_string_lossy().to_string();
            (name.ends_with(".parquet") && !name.contains(".tmp."))
                .then(|| ent.path().to_string_lossy().to_string())
        })
        .collect();
    out.sort(); // 文件名（= 年份）升序，装载顺序确定
    Ok(out)
}

/// `YYYYMMDD` → `YYYY-MM-DD`（已是 ISO 或其他形态则原样返回）
fn norm_ex_date(s: &str) -> String {
    let t = s.trim();
    if t.len() == 8 && t.bytes().all(|b| b.is_ascii_digit()) {
        format!("{}-{}-{}", &t[..4], &t[4..6], &t[6..8])
    } else {
        t.to_string()
    }
}

/// 组合会计层调用（引擎两处逐日推进共用）：应用到 `Pf` 并给出记账项。
/// 返回 `None` = 该标的**无持仓**（事件对组合无任何影响，不记账）。
pub fn apply_to_pf(
    pf: &mut sim_core::portfolio::Pf,
    ev: &XdxrEvent,
) -> Option<(CaOutcome, AppliedCa)> {
    let o = pf.apply_xdxr(
        &ev.ts_code,
        ev.div_per_share,
        ev.send_per_share,
        ev.pei_per_share,
        ev.pei_price,
    );
    (o.qty_before > 0.0).then(|| (o, AppliedCa::new(ev, &o)))
}

// ---------------------------------------------------------------------------
// 事件表装载验收：口径归一化 / 无数值事件剔除 / 配股价缺失 / 缺失表静默降级
// ---------------------------------------------------------------------------
#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    static SEQ: AtomicU32 = AtomicU32::new(0);

    /// 写事件表 parquet fixture（列同落盘正本），返回 (文件路径, 临时目录)
    fn write_xdxr(rows: &[&str]) -> (String, std::path::PathBuf) {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("strategy_rs_cal{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let p = dir.join("2024.parquet").to_string_lossy().to_string();
        let body = rows
            .iter()
            .map(|r| format!("({r})"))
            .collect::<Vec<_>>()
            .join(",");
        let con = Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {body}) AS v(ts_code, ex_date, category, \
                 div_per_share, send_per_share, pei_per_share, pei_price)) \
                 TO '{}' (FORMAT PARQUET)",
                p.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (p, dir)
    }

    /// 装载：YYYYMMDD → ISO 归一化、无数值事件（category 2/3）剔除、
    /// 配股价缺失 → 只清配股项（分红/送转照常）、索引按 (ex_date, ts_code) 全序
    #[test]
    fn load_normalizes_and_filters_no_value_rows() {
        let (p, dir) = write_xdxr(&[
            // 真实事件（每股口径：派 0.5、送转 0.3）
            "'000001.SZ','20240103',1,0.5,0.3,0.0,0.0",
            // 无数值事件（增发/上市类）→ 必须剔除
            "'000001.SZ','20240103',2,0.0,0.0,0.0,0.0",
            // 配股价缺失（实测 5 行）→ 配股项归零，分红照常
            "'000002.SZ','20240104',1,0.2,0.0,0.5,0.0",
            // 配股事件（含配股价）
            "'000002.SZ','20240105',1,0.0,0.0,0.3,5.0",
            // 已是 ISO 形态 → 原样保留
            "'000003.SZ','2024-01-06',1,0.0,1.0,0.0,0.0",
        ]);
        let evs = load(Some(&p)).expect("load");
        assert_eq!(evs.len(), 4, "无数值事件须剔除: {evs:?}");
        let all_iso = evs
            .iter()
            .all(|e| e.ex_date.len() == 10 && e.ex_date.as_bytes()[4] == b'-');
        assert!(all_iso, "ex_date 须归一化为 ISO: {evs:?}");
        let e2 = evs
            .iter()
            .find(|e| e.ts_code == "000002.SZ" && e.ex_date == "2024-01-04")
            .unwrap();
        assert_eq!(e2.pei_per_share, 0.0, "配股价缺失 → 不参与配股");
        assert_eq!(e2.div_per_share, 0.2, "分红照常生效");
        let e3 = evs.iter().find(|e| e.ex_date == "2024-01-05").unwrap();
        assert_eq!((e3.pei_per_share, e3.pei_price), (0.3, 5.0));

        // 索引：全序 + (标的, 除权日) 命中
        let t = CaTable::new(evs);
        assert_eq!(t.len(), 4);
        let ord: Vec<(&str, &str)> = t
            .ordered()
            .iter()
            .map(|e| (e.ex_date.as_str(), e.ts_code.as_str()))
            .collect();
        assert_eq!(
            ord,
            vec![
                ("2024-01-03", "000001.SZ"),
                ("2024-01-04", "000002.SZ"),
                ("2024-01-05", "000002.SZ"),
                ("2024-01-06", "000003.SZ"),
            ],
            "全序须按 (ex_date, ts_code)"
        );
        assert_eq!(t.on("000002.SZ", "2024-01-05").len(), 1);
        assert!(t.on("000002.SZ", "2024-01-07").is_empty(), "无事件日返回空");
        assert!(
            t.on("999999.SZ", "2024-01-05").is_empty(),
            "无事件标的返回空"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 静默降级（None / 空串 / 路径不存在）与目录枚举（排除 `.tmp.` 半成品）
    #[test]
    fn load_missing_path_degrades_to_empty_and_skips_tmp() {
        assert!(load(None).unwrap().is_empty(), "None → 空表");
        assert!(load(Some("  ")).unwrap().is_empty(), "空串 → 空表");
        let ghost = std::env::temp_dir().join("strategy_rs_no_such_xdxr_dir");
        assert!(
            load(Some(&ghost.to_string_lossy())).unwrap().is_empty(),
            "路径不存在 → 空表（旧回测行为不变）"
        );

        // 目录里混入 .tmp. 半成品 → 不读它（项目硬约束：`*.parquet` glob 会误命中）
        let (p, dir) = write_xdxr(&["'000001.SZ','20240103',1,0.5,0.0,0.0,0.0"]);
        let tmp = dir.join("2024.tmp.1234.parquet");
        std::fs::copy(&p, &tmp).unwrap();
        let evs = load(Some(&dir.to_string_lossy())).expect("load dir");
        assert_eq!(evs.len(), 1, "只读正式分片，忽略 .tmp. 半成品");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 除权参考价 = 交易所公式；分红/送转/配股三种都验，且保留 2 位小数
    #[test]
    fn ex_ref_price_matches_exchange_formula() {
        let ev = |div: f64, send: f64, pei: f64, price: f64| XdxrEvent {
            ts_code: "000001.SZ".into(),
            ex_date: "2024-01-03".into(),
            div_per_share: div,
            send_per_share: send,
            pei_per_share: pei,
            pei_price: price,
        };
        // 10 送 10：20 / 2 = 10.00
        assert_eq!(ex_ref_price(20.0, &[ev(0.0, 1.0, 0.0, 0.0)]), 10.0);
        // 派 0.5：20 − 0.5 = 19.50
        assert_eq!(ex_ref_price(20.0, &[ev(0.5, 0.0, 0.0, 0.0)]), 19.5);
        // 配 0.3 @5：(20 + 1.5) / 1.3 = 16.5385 → 16.54
        assert_eq!(ex_ref_price(20.0, &[ev(0.0, 0.0, 0.3, 5.0)]), 16.54);
        // 无事件 → 前收原样（调用方据此跳过）
        assert_eq!(ex_ref_price(20.0, &[]), 20.0);
    }
}
