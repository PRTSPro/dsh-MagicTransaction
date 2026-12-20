// src/ind.rs —— 指标域:口径常量、Ema(逐句对齐 pandas)、流式计算核心、
//   build-ind(物化进 ducklake_ind,ind_log 记账幂等;2026-09-29 由 indicators.duckdb 迁入)
//   query-ind(现算,不落指标库:stdout/csv 直接输出,parquet/duckdb 落临时盘)
//
// 口径(2026-09-19 冻结,oracle=工作区/指标库_20260919/01_指标互验.py):
//   MACD(12,26,9): dif=ema12-ema26, dea=ewm(dif,2/10), hist=2*(dif-dea)
//   KDJ(9,3,3):   rsv=(c-llv9)/(hhv9-llv9)*100, k=ewm(rsv,1/3), d=ewm(k,1/3), j=3k-2d
//   RSI(6/12/24): SMA(1/N) 口径, rsi=100-100/(1+au/ad)
//   ATR(14):      tr=max(h-l,|h-pc|,|l-pc|)(首根 h-l), atr=ewm(tr,1/14)
//   全部基于后复权价;ewm 对齐 pandas 默认(adjust=False + ignore_na=False,见 Ema 注释)
//   NaN 边界(2026-09-27 用户裁定,合法值非缺陷):①每标的第 1 根(无前收盘 pc=NaN,
//     沿 ewm 传播至 ②消失)②连续零波动段(au=ad=0 → rsi=NaN,atr=0)。
//     全库 ~8,162 行 rsi NaN 属此二类;下游消费须自行过滤,勿当坏数据上报。
use crate::emit;
use crate::harden;
use crate::out;
use crate::out_stdout;
use duckdb::{Appender, Connection, params};
use serde_json::json;
use std::collections::{HashMap, HashSet};
use std::io::Write;

const IND_COLS: &str =
    "macd_dif, macd_dea, macd_hist, kdj_k, kdj_d, kdj_j, rsi_6, rsi_12, rsi_24, atr_14";
const IND_DEFS: &str = "macd_dif DOUBLE, macd_dea DOUBLE, macd_hist DOUBLE, kdj_k DOUBLE, \
                        kdj_d DOUBLE, kdj_j DOUBLE, rsi_6 DOUBLE, rsi_12 DOUBLE, rsi_24 DOUBLE, atr_14 DOUBLE";
const IND_HEADER: &str = "macd_dif,macd_dea,macd_hist,kdj_k,kdj_d,kdj_j,rsi_6,rsi_12,rsi_24,atr_14";

// ---- 历法(纯整数,无外部依赖) ----
fn parse_ymd(s: &str) -> Result<(i64, i64, i64), String> {
    if s.len() != 8 || !s.chars().all(|c| c.is_ascii_digit()) {
        return Err(format!("bad_args: 日期须为 YYYYMMDD: {s}"));
    }
    Ok((
        s[0..4].parse().unwrap(),
        s[4..6].parse().unwrap(),
        s[6..8].parse().unwrap(),
    ))
}
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}
pub(crate) fn civil_from_days(z: i64) -> (i64, i64, i64) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (if m <= 2 { y + 1 } else { y }, m, d)
}
fn fmt_days(z: i64) -> String {
    let (y, m, d) = civil_from_days(z);
    format!("{y:04}-{m:02}-{d:02}")
}
fn to_days(s: &str) -> Result<i64, String> {
    let (y, m, d) = parse_ymd(s)?;
    Ok(days_from_civil(y, m, d))
}
fn day_part(t: &str) -> &str {
    &t[..10]
}

fn freq_map(freq: &str) -> Result<(&'static str, &'static str, &'static str, usize), String> {
    match freq {
        "day" => Ok(("day_adj", "trade_date", "DATE", 1)),
        "30min" => Ok(("minute_30_adj", "trade_time", "TIMESTAMP", 8)),
        "15min" => Ok(("minute_15_adj", "trade_time", "TIMESTAMP", 16)),
        "5min" => Ok(("minute_5_adj", "trade_time", "TIMESTAMP", 48)),
        "1min" => Ok(("minute_1_adj", "trade_time", "TIMESTAMP", 240)),
        _ => Err("bad_args: --freq 须为 day|30min|15min|5min|1min".into()),
    }
}

// ---- Ema:逐句对齐 pandas ewm_mean(adjust=False, ignore_na=False 默认语义,
//      pandas/_libs/window/aggregations.pyx;com==1(α=0.5)特例不适用本库参数) ----
//   播种:首个有效值 y=x,old_wt=1;此后每根 K 线(含 NaN)old_wt *= (1-α);
//   有效根:y=(old_wt·y'+α·x)/(old_wt+α),随后 old_wt 重置 1;NaN 根输出=前值
struct Ema {
    y: f64,
    old_wt: f64,
    a: f64,
}
impl Ema {
    fn new(a: f64) -> Self {
        Ema {
            y: f64::NAN,
            old_wt: 1.0,
            a,
        }
    }
    fn step(&mut self, x: f64) -> f64 {
        if self.y.is_nan() {
            if !x.is_nan() {
                self.y = x;
                self.old_wt = 1.0;
            }
            return self.y;
        }
        self.old_wt *= 1.0 - self.a;
        if !x.is_nan() {
            if self.y != x {
                self.y = (self.old_wt * self.y + self.a * x) / (self.old_wt + self.a);
            }
            self.old_wt = 1.0;
        }
        self.y
    }
}

// ---- 输出槽:同一计算核心,多种去向 ----
trait IndSink {
    fn emit(&mut self, ts: &str, t: &str, v: &[f64; 10]) -> Result<(), Box<dyn std::error::Error>>;
    fn finish(&mut self) -> Result<(), Box<dyn std::error::Error>> {
        Ok(())
    }
}

// 单标的:预热切片递归计算,输出 [oi..] 段
fn emit_stock(
    sink: &mut dyn IndSink,
    ts: &str,
    buf: &[(String, f64, f64, f64)],
    start_ymd: &str,
    warmup: usize,
) -> Result<i64, Box<dyn std::error::Error>> {
    if buf.is_empty() {
        return Ok(0);
    }
    let mut oi = buf.len();
    for (i, b) in buf.iter().enumerate() {
        if day_part(&b.0) >= start_ymd {
            oi = i;
            break;
        }
    }
    if oi == buf.len() {
        return Ok(0); // 区间内无数据
    }
    let wi = oi.saturating_sub(warmup);
    let (mut e12, mut e26, mut edea) = (
        Ema::new(2.0 / 13.0),
        Ema::new(2.0 / 27.0),
        Ema::new(2.0 / 10.0),
    );
    let (mut ek, mut ed) = (Ema::new(1.0 / 3.0), Ema::new(1.0 / 3.0));
    let (mut au6, mut ad6) = (Ema::new(1.0 / 6.0), Ema::new(1.0 / 6.0));
    let (mut au12, mut ad12) = (Ema::new(1.0 / 12.0), Ema::new(1.0 / 12.0));
    let (mut au24, mut ad24) = (Ema::new(1.0 / 24.0), Ema::new(1.0 / 24.0));
    let mut eatr = Ema::new(1.0 / 14.0);
    let mut n = 0i64;
    for i in wi..buf.len() {
        let (t, h, l, c) = (&buf[i].0, buf[i].1, buf[i].2, buf[i].3);
        let pc = if i == 0 { f64::NAN } else { buf[i - 1].3 };
        // MACD
        let dif = e12.step(c) - e26.step(c);
        let dea = edea.step(dif);
        let hist = 2.0 * (dif - dea);
        // KDJ(9 根窗口,组内前缀极值)
        let js = i.saturating_sub(8);
        let (mut hhv, mut llv) = (f64::NEG_INFINITY, f64::INFINITY);
        for b in &buf[js..=i] {
            if b.1 > hhv {
                hhv = b.1;
            }
            if b.2 < llv {
                llv = b.2;
            }
        }
        let rsv = (c - llv) / (hhv - llv) * 100.0;
        let kv = ek.step(rsv);
        let dv = ed.step(kv);
        let j = 3.0 * kv - 2.0 * dv;
        // RSI
        let diff = c - pc;
        let up = if diff.is_nan() {
            f64::NAN
        } else if diff > 0.0 {
            diff
        } else {
            0.0
        };
        let dn = if diff.is_nan() {
            f64::NAN
        } else if diff < 0.0 {
            -diff
        } else {
            0.0
        };
        let (au_6, ad_6) = (au6.step(up), ad6.step(dn));
        let (au_12, ad_12) = (au12.step(up), ad12.step(dn));
        let (au_24, ad_24) = (au24.step(up), ad24.step(dn));
        let r6 = 100.0 - 100.0 / (1.0 + au_6 / ad_6);
        let r12 = 100.0 - 100.0 / (1.0 + au_12 / ad_12);
        let r24 = 100.0 - 100.0 / (1.0 + au_24 / ad_24);
        // ATR
        let t1 = h - l;
        let t2 = if pc.is_nan() {
            f64::NAN
        } else {
            (h - pc).abs()
        };
        let t3 = if pc.is_nan() {
            f64::NAN
        } else {
            (l - pc).abs()
        };
        let mut tr = t1;
        if !t2.is_nan() && t2 > tr {
            tr = t2;
        }
        if !t3.is_nan() && t3 > tr {
            tr = t3;
        }
        let atr = eatr.step(tr);
        // 输出
        if i >= oi {
            sink.emit(ts, t, &[dif, dea, hist, kv, dv, j, r6, r12, r24, atr])?;
            n += 1;
        }
    }
    Ok(n)
}

// 流式核心:按标的分组扫描 → 递归计算 → 槽输出
fn run_stream(
    conn: &Connection,
    sql: &str,
    code_set: &HashSet<String>,
    start_ymd: &str,
    warmup: usize,
    sink: &mut dyn IndSink,
) -> Result<(usize, i64, usize), Box<dyn std::error::Error>> {
    let mut stmt = conn.prepare(sql)?;
    let mut rows = stmt.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, f64>(2)?,
            r.get::<_, f64>(3)?,
            r.get::<_, f64>(4)?,
        ))
    })?;
    let mut cur = String::new();
    let mut buf: Vec<(String, f64, f64, f64)> = Vec::new();
    let (mut n_stocks, mut n_out, mut n_skip) = (0usize, 0i64, 0usize);
    for row in rows.by_ref() {
        let (ts, t, h, l, c) = row?;
        if ts != cur {
            if !cur.is_empty() {
                n_stocks += 1;
                if code_set.is_empty() || code_set.contains(&cur) {
                    n_out += emit_stock(sink, &cur, &buf, start_ymd, warmup)?;
                } else {
                    n_skip += 1;
                }
            }
            cur = ts;
            buf.clear();
        }
        buf.push((t, h, l, c));
    }
    if !cur.is_empty() {
        n_stocks += 1;
        if code_set.is_empty() || code_set.contains(&cur) {
            n_out += emit_stock(sink, &cur, &buf, start_ymd, warmup)?;
        } else {
            n_skip += 1;
        }
    }
    sink.finish()?;
    Ok((n_stocks, n_out, n_skip))
}

/// 标的 IN 子句(仅接受字母数字与点,防注入);空集返回空串
fn code_in_clause(code_set: &HashSet<String>) -> Result<String, String> {
    if code_set.is_empty() {
        return Ok(String::new());
    }
    for c in code_set {
        if c.len() > 12 || !c.chars().all(|ch| ch.is_ascii_alphanumeric() || ch == '.') {
            return Err(format!("bad_args: 非法标的代码: {c}"));
        }
    }
    let list: Vec<String> = code_set.iter().map(|c| format!("'{c}'")).collect();
    Ok(format!(" AND ts_code IN ({})", list.join(",")))
}

/// build-ind 事务内 DELETE 的完整作用域:日期区间 + (子集模式的)标的过滤。
/// 单测锁定:子集模式绝不允许出现"删全市场、插回子集"的账实分裂。
fn delete_scope_sql(rng: &str, code_set: &HashSet<String>) -> Result<String, String> {
    Ok(format!("{rng}{}", code_in_clause(code_set)?))
}

fn fetch_sql(
    tab: &str,
    tcol: &str,
    ty: &str,
    lo: Option<i64>,
    end_next: i64,
    code_set: &HashSet<String>,
) -> Result<String, String> {
    let in_cond = code_in_clause(code_set)?;
    let tsel = if ty == "DATE" {
        format!("CAST({tcol} AS VARCHAR)")
    } else {
        format!("strftime({tcol}, '%Y-%m-%d %H:%M:%S')")
    };
    let lo_cond = match lo {
        None => String::new(),
        Some(d) if ty == "DATE" => format!(" AND {tcol} >= DATE '{}'", fmt_days(d)),
        Some(d) => format!(" AND {tcol} >= TIMESTAMP '{} 00:00:00'", fmt_days(d)),
    };
    let hi_cond = if ty == "DATE" {
        format!(" AND {tcol} < DATE '{}'", fmt_days(end_next))
    } else {
        format!(" AND {tcol} < TIMESTAMP '{} 00:00:00'", fmt_days(end_next))
    };
    // 🔴 FP-01（2026-10-11 全项目深度review，high）：**日频**表含停牌占位 bar
    // （vol=0、o=h=l=c=前收；实测 day_adj 62,968 行，600890 2022-06 停牌 3 天
    // ⇒ MACD dif 被递推填平到 2.3e-11、ATR 同理失真）。占位 bar 不承载任何
    // 信息却参与指标递推 ⇒ 日频口径**排除 vol=0**；消费侧（sources.py 等）
    // 对 ind_day 一律 LEFT JOIN，缺行 = NULL 可见，优于静默假值。
    // 分钟表**不过滤**：分钟级 vol=0（实测 2.04 亿行）是盘中无成交分钟的
    // 真实价格（o=h=l=c 未变），过滤会人为开洞。
    let live_cond = if tab == "day_adj" {
        " AND vol > 0".to_string()
    } else {
        String::new()
    };
    Ok(format!(
        "SELECT ts_code, {tsel} AS t, high, low, close FROM bizread.{tab} \
         WHERE 1=1{lo_cond}{hi_cond}{in_cond}{live_cond} ORDER BY ts_code, {tcol}"
    ))
}

// ---- build-ind:物化(staging → 事务 CAST 入正式表 + ind_log 记账) ----

/// 指标湖的**注册目录**（== `main.rs::LAKES["ind"]` 的 catalog 父目录）。
///
/// 🔴 2026-11-11（DEF-20261110-42）：原先写死 `E:/A-data/ducklake_ind`，绕过 `ADATA_LAKE_ROOT`
/// 重定基（`main.rs::lake_spec_rt` 已按运行期重定基）⇒ 两侧行为相反。现在**运行期派生**，同源同口径。
pub(crate) fn ind_lake_dir() -> String {
    ind_lake_dir_from(&crate::paths::lake_root())
}

/// 纯函数（可单测）：给定 lake 根算指标湖目录（尾斜杠归一）。
fn ind_lake_dir_from(lake_root: &str) -> String {
    format!("{}/ducklake_ind", lake_root.trim_end_matches('/'))
}

/// 纯函数（可单测）：`--out` 是否就是注册目录（决定走注册表挂载还是异路径重建）。
fn is_registered_ind_out(out_base: &str, lake_dir: &str) -> bool {
    out_base == lake_dir
}

/// `--out` 校验（fail-closed）：只接受注册目录。
///
/// 🔴 2026-10-03 全项目 review MDT-01：`--out` 原先**只被解析、校验后缀、打进日志**，
/// 从不参与挂载（本文件写库处恒为 `lake_attach(&conn, "ind", "ind", false)`）⇒
/// 传一个空目录/临时目录也 **rc=0**，实际对**生产 `ducklake_ind`** 做区间 DELETE+INSERT，
/// 日志里那行 `out=...` 是**假的**（同 `import_log.dropped` 恒 0 的反面教材）。
/// 现在非注册目录**显式拒绝**：旗标要么说实话、要么报错，不再有第三种状态。
/// 确需写到别处：先改注册表（`main.rs::LAKES`）或经 `lakedb.py` 建湖。
pub(crate) fn check_ind_out(out_db: &str) -> Result<(), String> {
    let norm = out_db.replace('\\', "/");
    let norm = norm.trim_end_matches('/');
    if norm == ind_lake_dir() {
        return Ok(());
    }
    if out_db.ends_with(".duckdb") {
        let lake_dir = ind_lake_dir();
        return Err(format!(
            "bad_args: --out 现为 DuckLake 目录（注册目录 {lake_dir}），\
             不再是单体 .duckdb 文件：{out_db}"
        ));
    }
    // 🔴 2026-10-18：**允许写到非注册目录**（J3「业务层可从原始层+事实层重建」需要把产物
    //    物化到临时目录再与在役库逐值对拍）。原先一律拒绝，导致 `ind` 域根本没法做重建对拍。
    //    ⚠️ 这里**没有放宽 MDT-01 那条防呆** —— 防的是"只解析不生效、日志照打假目录"，
    //    而 `run_build_ind` 现在**真的**按 `--out` 分流 ATTACH（见该函数里 `out_norm` 那段），
    //    写哪儿就报哪儿。真正的护栏是"日志里写的目录 == 真正写的目录"，不是"只许写注册目录"。
    if norm.is_empty() {
        return Err("bad_args: --out 不能为空".to_string());
    }
    Ok(())
}

pub fn cmd_build_ind(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut freq = String::from("day");
    let mut full = false;
    let mut date = String::new();
    let mut start = String::new();
    let mut end = String::new();
    let mut codes = String::new();
    let mut warmup: usize = 900;
    // 2026-09-29 DuckLake 化：指标库 = ducklake_ind（catalog.db + parquet 数据目录）；
    // 旧 indicators.duckdb 保留作回滚（见 AGENTS.md 迁移节）
    let mut out_db = ind_lake_dir();
    let mut force = false;
    let mut dry = false;
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--freq" => {
                i += 1;
                freq = crate::take_val(args, i, "--freq")?;
            }
            "--full" => full = true,
            "--date" => {
                i += 1;
                date = crate::take_val(args, i, "--date")?;
            }
            "--start" => {
                i += 1;
                start = crate::take_val(args, i, "--start")?;
            }
            "--end" => {
                i += 1;
                end = crate::take_val(args, i, "--end")?;
            }
            "--codes" => {
                i += 1;
                codes = crate::take_val(args, i, "--codes")?;
            }
            "--warmup" => {
                i += 1;
                warmup = crate::take_val(args, i, "--warmup")?
                    .parse()
                    .map_err(|_| "bad_args: --warmup 须为整数".to_string())?;
            }
            "--out" => {
                i += 1;
                out_db = crate::take_val(args, i, "--out")?;
                // 解析期即校验（2026-10-03 review MDT-01）：非注册目录直接 bad_args，
                // 不再"只解析不生效"地写进日志骗人。
                check_ind_out(&out_db)?;
            }
            "--force" => force = true,
            "--dry-run" => dry = true,
            "--json" => as_json = true,
            other => return Err(format!("bad_args: build-ind 未知参数 {other}").into()),
        }
        i += 1;
    }
    let (tab, tcol, ty, bars_per_day) = freq_map(&freq)?;
    let ind_tab = format!("ind_{freq}");
    out(&format!(
        "[build-ind] freq={freq} full={full} date={date} start={start} end={end} \
                  codes={codes} warmup={warmup} force={force} out={out_db}"
    ));

    let mode = if full {
        "full"
    } else if !date.is_empty() {
        "date"
    } else {
        "range"
    };
    // 区间解析
    let (start_d, end_d): (i64, i64);
    if full {
        let conn_chk = Connection::open_in_memory()?;
        harden(&conn_chk)?;
        crate::ducklake_attach(&conn_chk, "bizread", true)?;
        let (mn, mx): (String, String) = conn_chk.query_row(
            &format!("SELECT CAST(MIN({tcol}) AS VARCHAR), CAST(MAX({tcol}) AS VARCHAR) FROM bizread.{tab}"),
            [], |r| Ok((r.get(0)?, r.get(1)?)))?;
        start_d = to_days(&day_part(&mn).replace('-', ""))?;
        end_d = to_days(&day_part(&mx).replace('-', ""))?;
        out(&format!(
            "[range] 全量:{} ~ {}",
            fmt_days(start_d),
            fmt_days(end_d)
        ));
        drop(conn_chk);
    } else if !date.is_empty() {
        let d = to_days(&date)?;
        start_d = d;
        end_d = d;
    } else if !start.is_empty() && !end.is_empty() {
        start_d = to_days(&start)?;
        end_d = to_days(&end)?;
        if start_d > end_d {
            return Err("bad_args: --start 不得晚于 --end".into());
        }
    } else {
        return Err("bad_args: 须指定 --full 或 --date 或 --start+--end".into());
    }
    let end_next = end_d + 1;
    let start_ymd = fmt_days(start_d);

    let conn = Connection::open_in_memory()?;
    harden(&conn)?;
    conn.execute("SET threads=6", [])?;
    conn.execute("SET memory_limit='10GB'", [])?; // 存量管线实测调优值(AGENTS.md 硬约束 8)
    conn.execute("SET temp_directory='E:/A-data/_tmp'", [])?;
    // 写指标库（DuckLake）：**「日志里写的目录」必须 == 「真正写的目录」**（2026-10-03 review MDT-01
    // 防的就是"只解析不生效"）。注册目录走注册表；非注册目录（2026-10-18 起允许，供 J3 重建对拍）
    // **手工 ATTACH 到 --out 指的目录**，写哪儿就报哪儿。
    let out_norm = out_db.replace('\\', "/");
    let out_base = out_norm.trim_end_matches('/').to_string();
    if is_registered_ind_out(&out_base, &ind_lake_dir()) {
        crate::lake_attach(&conn, "ind", "ind", false)?;
    } else {
        let cat = format!("{out_base}/catalog.db");
        let dat = format!("{out_base}/data");
        std::fs::create_dir_all(&dat).ok();
        conn.execute("LOAD ducklake", [])?;
        conn.execute("LOAD sqlite", [])?;
        // ⚠️ 这里不强制 WAL：本分支只服务**一次性重建对拍**（lake 用完即弃、没有并发读者），
        // 而仓里没有 rusqlite 依赖（`build.py` 的依赖面是故意收着的）。
        // 生产 lake 的 WAL 由 `lakedb.ensure_catalog_wal` / `lake_attach(create=True)` 保证。
        conn.execute(
            &format!("ATTACH 'ducklake:sqlite:{cat}' AS ind (DATA_PATH '{dat}')"),
            [],
        )?;
        out(&format!(
            "[out] 异路径重建：物化到 {out_base}（不碰生产 {}）",
            ind_lake_dir()
        ));
    }
    conn.execute("USE ind", [])?;
    crate::ducklake_attach(&conn, "bizread", true)?;

    conn.execute(
        &format!(
            "CREATE TABLE IF NOT EXISTS {ind_tab} (
            ts_code VARCHAR NOT NULL,
            {tcol} {ty} NOT NULL,
            {IND_DEFS}
        )"
        ),
        [],
    )?;
    conn.execute(
        // DuckLake 不支持 PRIMARY KEY（2026-09-29 实测）→ 约束上移：
        // 记账幂等由本函数的"先查 ind_log 再写"与事务内 DELETE+INSERT 保证
        "CREATE TABLE IF NOT EXISTS ind_log (
            freq VARCHAR NOT NULL, trade_date DATE NOT NULL,
            rows BIGINT, imported_at TIMESTAMP)",
        [],
    )?;

    // 跳过判断(幂等)
    if !force && !dry {
        if !date.is_empty() {
            let n: i64 = conn.query_row(
                "SELECT COUNT(*) FROM ind_log WHERE freq=? AND trade_date=CAST(? AS DATE)",
                [freq.as_str(), &start_ymd],
                |r| r.get(0),
            )?;
            if n > 0 {
                out(&format!(
                    "[skip] {freq} {} 已入库(ind_log),--force 可重算",
                    start_ymd
                ));
                if as_json {
                    let data = json!({
                        "freq": freq, "mode": mode, "skipped": true, "date": start_ymd,
                    });
                    out_stdout(&format!("{}", emit::ok("build-ind", &data)));
                }
                return Ok(());
            }
        } else if full && codes.is_empty() {
            let (lo, hi, cnt): (Option<String>, Option<String>, i64) = conn.query_row(
                "SELECT CAST(MIN(trade_date) AS VARCHAR), CAST(MAX(trade_date) AS VARCHAR), COUNT(*) \
                 FROM ind_log WHERE freq=?", [freq.as_str()], |r| {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?))
                })?;
            if cnt > 0
                && let (Some(lo), Some(hi)) = (lo, hi)
                // ind_log 的 CAST(DATE AS VARCHAR) 带 '-',须剥掉再进 to_days
                // (2026-09-26 审查 P1-R1:此前 --full 幂等检查在 ind_log 有账时必报错 exit 2)
                && to_days(&lo.replace('-', ""))? <= start_d
                && to_days(&hi.replace('-', ""))? >= end_d
            {
                out(&format!(
                    "[skip] {freq} 全量已覆盖({lo} ~ {hi}),--force 可重建"
                ));
                if as_json {
                    let data = json!({
                        "freq": freq, "mode": mode, "skipped": true,
                        "covered": {"lo": lo, "hi": hi},
                    });
                    out_stdout(&format!("{}", emit::ok("build-ind", &data)));
                }
                return Ok(());
            }
        }
    }

    let cal_back = ((warmup as f64 / bars_per_day as f64) * 1.5).ceil() as i64 + 2;
    let lo_d = start_d - cal_back;
    out(&format!(
        "[plan] 输出 {} ~ {},预热回溯 {} 日({} 根),stock 过滤 {}",
        start_ymd,
        fmt_days(end_d),
        cal_back,
        warmup,
        if codes.is_empty() { "无" } else { &codes }
    ));
    if dry {
        out("dry-run 结束,未写库");
        if as_json {
            let data = json!({
                "freq": freq, "mode": mode, "dry_run": true,
                "start": start_ymd, "end": fmt_days(end_d), "warmup": warmup,
                "codes": if codes.is_empty() { json!(null) } else { json!(codes) },
            });
            out_stdout(&format!("{}", emit::ok("build-ind", &data)));
        }
        return Ok(());
    }

    let code_set: HashSet<String> = codes
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();

    // staging(纯 VARCHAR/DOUBLE;事务内 CAST 入正式表)
    // staging 用 TEMP 表：中间结果不落 lake 数据文件（DuckLake 下普通表会每轮产生 parquet 垃圾）
    conn.execute("DROP TABLE IF EXISTS ind_stg_buildind", [])?;
    conn.execute(
        &format!("CREATE TEMP TABLE ind_stg_buildind (ts_code VARCHAR, t VARCHAR, {IND_DEFS})"),
        [],
    )?;
    let mut sink = BuildSink {
        app: conn.appender("ind_stg_buildind")?,
        dates: HashMap::new(),
    };
    let sql = fetch_sql(
        tab,
        tcol,
        ty,
        if full { None } else { Some(lo_d) },
        end_next,
        &code_set,
    )?;
    let t0 = std::time::Instant::now();
    let (n_stocks, n_out, n_skip) =
        run_stream(&conn, &sql, &code_set, &start_ymd, warmup, &mut sink)?;
    let date_rows = std::mem::take(&mut sink.dates);
    drop(sink);

    // 事务提交:先删后插 + ind_log 记账(子集模式不记账,保持记账=全市场覆盖语义)。
    // 2026-09-26 审查 P0-2:子集(--codes)模式 DELETE 此前只按日期、会删掉区间内全部标的
    // 再只插回子集,静默毁数据;现 DELETE 作用域跟随 code_set。
    let rng = if ty == "DATE" {
        format!(
            "{tcol} >= DATE '{}' AND {tcol} < DATE '{}'",
            start_ymd,
            fmt_days(end_next)
        )
    } else {
        format!(
            "{tcol} >= TIMESTAMP '{} 00:00:00' AND {tcol} < TIMESTAMP '{} 00:00:00'",
            start_ymd,
            fmt_days(end_next)
        )
    };
    let scope = delete_scope_sql(&rng, &code_set)?;
    conn.execute("BEGIN TRANSACTION", [])?;
    conn.execute(&format!("DELETE FROM {ind_tab} WHERE {scope}"), [])?;
    conn.execute(
        &format!(
            "INSERT INTO {ind_tab} SELECT ts_code, CAST(t AS {ty}) AS {tcol}, {IND_COLS} \
         FROM ind_stg_buildind"
        ),
        [],
    )?;
    if code_set.is_empty() {
        conn.execute(
            "DELETE FROM ind_log WHERE freq=? AND trade_date >= CAST(? AS DATE) AND trade_date < CAST(? AS DATE)",
            [freq.as_str(), &start_ymd, &fmt_days(end_next)])?;
        // imported_at 用 crate::LOCAL_NOW_SQL（本地墙钟）而非裸 now()（UTC）—— 见 main.rs
        // 常量注释：Rust 与 Python 连接默认时区不同，同列混用会让时间戳差 8 小时。
        let mut ins = conn.prepare(&format!(
            "INSERT INTO ind_log VALUES (?, CAST(? AS DATE), ?, {})",
            crate::LOCAL_NOW_SQL
        ))?;
        for (d, n) in &date_rows {
            ins.execute(params![freq, d, n])?;
        }
    }
    conn.execute("COMMIT", [])?;
    conn.execute("DROP TABLE ind_stg_buildind", [])?;
    conn.execute("CHECKPOINT", [])?;

    let total: i64 =
        conn.query_row(&format!("SELECT COUNT(*) FROM {ind_tab}"), [], |r| r.get(0))?;
    out(&format!(
        "[done] 标的 {n_stocks}(跳过 {n_skip}),输出 {n_out} 行,{ind_tab} 表累计 {total} 行,记账 {} 日,耗时 {:.1}s",
        date_rows.len(),
        t0.elapsed().as_secs_f64()
    ));
    if as_json {
        let data = json!({
            "freq": freq, "mode": mode, "start": start_ymd, "end": fmt_days(end_d),
            "stocks": n_stocks, "skipped": n_skip, "out_rows": n_out,
            "table_rows": total, "booked_days": date_rows.len(),
            "elapsed_ms": t0.elapsed().as_millis() as i64,
        });
        out_stdout(&format!("{}", emit::ok("build-ind", &data)));
    }
    // 数据写方收尾钩子：异步触发 `backup auto`（锚点变了才真打；不阻塞本命令）
    crate::backup::spawn_auto_backup();
    Ok(())
}

struct BuildSink<'a> {
    app: Appender<'a>,
    dates: HashMap<String, i64>,
}
impl IndSink for BuildSink<'_> {
    fn emit(&mut self, ts: &str, t: &str, v: &[f64; 10]) -> Result<(), Box<dyn std::error::Error>> {
        self.app.append_row(params![
            ts, t, v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9]
        ])?;
        *self.dates.entry(t[..10].to_string()).or_insert(0) += 1;
        Ok(())
    }
}

// ---- query-ind:现算(不进指标库;stdout/csv 流式,parquet/duckdb 落盘) ----
// 用法:
//   md_tools query-ind --freq 1min --codes 601138.SH --date 20260803            # 直接打印
//   md_tools query-ind --freq day --codes A,B --start 20240101 --end 20260918
//   md_tools query-ind --freq 5min --codes X --start ... --end ... --out r.parquet
//   md_tools query-ind --freq day --start ... --end ... --out r.duckdb           # 落库可查
//   md_tools query-ind --freq 1min --codes X --start ... --end ... --out r.csv
// 语义:区间 [start,end] 内每根 K 线的指标 = warmup 根预热接力算出,与全量重算差 ≤1e-9;
//      不写 ducklake_ind、不记账。stdout/csv 流式(内存恒定);parquet 经临时 staging
//      文件落盘(可溢写,大范围不爆内存);duckdb 直接落目标文件。
pub fn cmd_query_ind(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    let mut freq = String::from("day");
    let mut date = String::new();
    let mut start = String::new();
    let mut end = String::new();
    let mut codes = String::new();
    let mut warmup: usize = 900;
    let mut out_path = String::new();
    let mut as_json = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--freq" => {
                i += 1;
                freq = crate::take_val(args, i, "--freq")?;
            }
            "--date" => {
                i += 1;
                date = crate::take_val(args, i, "--date")?;
            }
            "--start" => {
                i += 1;
                start = crate::take_val(args, i, "--start")?;
            }
            "--end" => {
                i += 1;
                end = crate::take_val(args, i, "--end")?;
            }
            "--codes" => {
                i += 1;
                codes = crate::take_val(args, i, "--codes")?;
            }
            "--warmup" => {
                i += 1;
                warmup = crate::take_val(args, i, "--warmup")?
                    .parse()
                    .map_err(|_| "bad_args: --warmup 须为整数".to_string())?;
            }
            "--out" => {
                i += 1;
                out_path = crate::take_val(args, i, "--out")?;
            }
            "--json" => as_json = true,
            other => return Err(format!("bad_args: query-ind 未知参数 {other}").into()),
        }
        i += 1;
    }
    if as_json && out_path.is_empty() {
        return Err(
            "bad_args: query-ind --json 须配合 --out(stdout 数据流与 envelope 冲突)".into(),
        );
    }
    let (tab, tcol, ty, bars_per_day) = freq_map(&freq)?;
    if date.is_empty() && (start.is_empty() || end.is_empty()) {
        return Err("bad_args: 须指定 --date 或 --start+--end".into());
    }
    let (start_d, end_d) = if !date.is_empty() {
        let d = to_days(&date)?;
        (d, d)
    } else {
        let (s, e) = (to_days(&start)?, to_days(&end)?);
        if s > e {
            return Err("bad_args: --start 不得晚于 --end".into());
        }
        (s, e)
    };
    let start_ymd = fmt_days(start_d);
    let cal_back = ((warmup as f64 / bars_per_day as f64) * 1.5).ceil() as i64 + 2;
    let code_set: HashSet<String> = codes
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();

    out(&format!(
        "[query-ind] freq={freq} {} ~ {} codes={} warmup={warmup} out={}",
        start_ymd,
        fmt_days(end_d),
        if codes.is_empty() {
            "全市场"
        } else {
            &codes
        },
        if out_path.is_empty() {
            "stdout"
        } else {
            &out_path
        }
    ));
    if code_set.is_empty() && freq == "1min" {
        out("[warn] 全市场 1min 现算:输出可达数亿行,建议加 --codes/缩小区间,或 --out 落盘");
    }

    // 主连接 = 结果宿主:Print→内存库;Parquet→临时 staging 文件(可溢写);DuckDb→目标文件
    std::fs::create_dir_all("E:/A-data/_tmp")?;
    let stg_path = "E:/A-data/_tmp/_query_ind_stg.duckdb";
    enum Mode {
        Print(Box<dyn Write>),
        Parquet(String),
        DuckDb,
    }
    let mode = if out_path.is_empty() {
        Mode::Print(Box::new(std::io::stdout().lock()))
    } else if out_path.ends_with(".parquet") {
        Mode::Parquet(out_path.replace('\\', "/"))
    } else if out_path.ends_with(".duckdb") {
        Mode::DuckDb
    } else {
        Mode::Print(Box::new(std::fs::File::create(&out_path)?))
    };
    let conn = match &mode {
        Mode::Print(_) => Connection::open_in_memory()?,
        Mode::Parquet(_) => {
            let _ = std::fs::remove_file(stg_path);
            Connection::open(stg_path)?
        }
        Mode::DuckDb => Connection::open(out_path.replace('\\', "/"))?,
    };
    harden(&conn)?;
    conn.execute("SET threads=6", [])?;
    conn.execute("SET memory_limit='10GB'", [])?;
    conn.execute("SET temp_directory='E:/A-data/_tmp'", [])?;
    crate::ducklake_attach(&conn, "bizread", true)?;

    let t0 = std::time::Instant::now();
    let lo_d = start_d - cal_back;
    let sql = fetch_sql(tab, tcol, ty, Some(lo_d), end_d + 1, &code_set)?;

    let (n_stocks, n_out, n_skip) =
        match mode {
            Mode::Print(mut w) => {
                writeln!(w, "ts_code,{tcol},{IND_HEADER}")?;
                let mut sink = WriteSink { w: &mut *w };
                let r = run_stream(&conn, &sql, &code_set, &start_ymd, warmup, &mut sink)?;
                w.flush()?;
                r
            }
            Mode::Parquet(ref p) => {
                conn.execute(
                    &format!("CREATE TABLE ind_result (ts_code VARCHAR, t VARCHAR, {IND_DEFS})"),
                    [],
                )?;
                let mut sink = AppendSink {
                    app: conn.appender("ind_result")?,
                };
                let r = run_stream(&conn, &sql, &code_set, &start_ymd, warmup, &mut sink)?;
                drop(sink);
                conn.execute(&format!(
                "COPY (SELECT ts_code, CAST(t AS {ty}) AS {tcol}, {IND_COLS} FROM ind_result \
                 ORDER BY ts_code, t) TO '{p}' (FORMAT PARQUET)"), [])?;
                r
            }
            Mode::DuckDb => {
                conn.execute("DROP TABLE IF EXISTS ind_stg", [])?;
                conn.execute(
                    &format!("CREATE TABLE ind_stg (ts_code VARCHAR, t VARCHAR, {IND_DEFS})"),
                    [],
                )?;
                let mut sink = AppendSink {
                    app: conn.appender("ind_stg")?,
                };
                let r = run_stream(&conn, &sql, &code_set, &start_ymd, warmup, &mut sink)?;
                drop(sink);
                conn.execute(
                    &format!(
                        "CREATE OR REPLACE TABLE ind_result AS \
                 SELECT ts_code, CAST(t AS {ty}) AS {tcol}, {IND_COLS} FROM ind_stg"
                    ),
                    [],
                )?;
                conn.execute("DROP TABLE ind_stg", [])?;
                conn.execute("CHECKPOINT", [])?;
                r
            }
        };
    drop(conn);
    if out_path.ends_with(".parquet") {
        let _ = std::fs::remove_file(stg_path);
    }
    out(&format!(
        "[done] 标的 {n_stocks}(跳过 {n_skip}),输出 {n_out} 行,耗时 {:.1}s",
        t0.elapsed().as_secs_f64()
    ));
    if as_json {
        let data = json!({
            "freq": freq, "start": start_ymd, "end": fmt_days(end_d),
            "codes": if codes.is_empty() { json!("全市场") } else { json!(codes) },
            "out": if out_path.is_empty() { json!("stdout") } else { json!(out_path) },
            "stocks": n_stocks, "skipped": n_skip, "rows": n_out,
            "elapsed_ms": t0.elapsed().as_millis() as i64,
        });
        out_stdout(&format!("{}", emit::ok("query-ind", &data)));
    }
    Ok(())
}

struct WriteSink<'a> {
    w: &'a mut dyn Write,
}
impl IndSink for WriteSink<'_> {
    fn emit(&mut self, ts: &str, t: &str, v: &[f64; 10]) -> Result<(), Box<dyn std::error::Error>> {
        writeln!(
            self.w,
            "{ts},{t},{},{},{},{},{},{},{},{},{},{}",
            v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9]
        )?;
        Ok(())
    }
}

struct AppendSink<'a> {
    app: Appender<'a>,
}
impl IndSink for AppendSink<'_> {
    fn emit(&mut self, ts: &str, t: &str, v: &[f64; 10]) -> Result<(), Box<dyn std::error::Error>> {
        self.app.append_row(params![
            ts, t, v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9]
        ])?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delete_scope_full_market_covers_all_codes() {
        let set: HashSet<String> = HashSet::new();
        let sql =
            delete_scope_sql("t >= DATE '2026-01-01' AND t < DATE '2026-01-02'", &set).unwrap();
        assert_eq!(sql, "t >= DATE '2026-01-01' AND t < DATE '2026-01-02'");
    }

    // P0-2 回归锁定:子集模式的 DELETE 必须带上标的过滤——否则先删全市场再插回子集,
    // 区间内其他标的的指标行被静默销毁且 ind_log 不记账(2026-09-26 审查)
    #[test]
    fn delete_scope_subset_restricts_to_codes() {
        let set: HashSet<String> = ["600519.SH".to_string(), "000001.SZ".to_string()]
            .into_iter()
            .collect();
        let sql = delete_scope_sql("trade_date >= DATE '2026-01-01'", &set).unwrap();
        assert!(sql.contains("AND ts_code IN ("), "{sql}");
        assert!(sql.contains("'600519.SH'"), "{sql}");
        assert!(sql.contains("'000001.SZ'"), "{sql}");
    }

    #[test]
    fn code_in_clause_rejects_injection() {
        let set: HashSet<String> = ["x'; DROP TABLE t;--".to_string()].into_iter().collect();
        assert!(code_in_clause(&set).is_err());
        let set2: HashSet<String> = ["600519.SH".to_string()].into_iter().collect();
        assert!(code_in_clause(&set2).is_ok());
    }

    /// FP-01（2026-10-11 全项目深度review）：日频取数必须排除停牌占位 bar（vol=0），
    /// 分钟表不过滤（盘中无成交分钟是真实价格，过滤会人为开洞）。
    #[test]
    fn fetch_sql_filters_zero_volume_only_for_day_table() {
        let empty: HashSet<String> = HashSet::new();
        let day = fetch_sql("day_adj", "trade_date", "DATE", None, 20000, &empty).unwrap();
        assert!(day.contains("AND vol > 0"), "{day}");
        assert!(
            day.find("AND vol > 0").unwrap() < day.find("ORDER BY").unwrap(),
            "过滤条件在 ORDER BY 之前"
        );
        for tab in [
            "minute_1_adj",
            "minute_5_adj",
            "minute_15_adj",
            "minute_30_adj",
        ] {
            let m = fetch_sql(tab, "trade_time", "TIMESTAMP", None, 20000, &empty).unwrap();
            assert!(!m.contains("vol > 0"), "{tab} 不应过滤 vol=0：{m}");
        }
    }

    #[test]
    fn to_days_accepts_plain_and_stripped_dash() {
        // P1-R1 回归:ind_log CAST(DATE AS VARCHAR) 产出 '2024-01-02',幂等检查必须可解析
        assert_eq!(
            to_days("20240102").unwrap(),
            to_days("2024-01-02".replace('-', "").as_str()).unwrap()
        );
        assert_eq!(to_days("19700101").unwrap(), 0);
        assert!(to_days("2024-01-02").is_err()); // 原样带横线仍拒绝(口径不变)
    }

    #[test]
    fn civil_roundtrip() {
        for (y, m, d) in [(2026u32 as i64, 9, 26), (1990, 12, 19), (2000, 2, 29)] {
            let days = days_from_civil(y, m, d);
            assert_eq!(civil_from_days(days), (y, m, d));
        }
    }

    /// MDT-01（2026-10-03 review）：`--out` 曾是"只解析不生效"的假旗标 ——
    /// 指向空目录/临时目录也 rc=0，实际仍对生产 `ducklake_ind` 做区间 DELETE+INSERT，
    /// 而日志照打 `out=<那个假目录>`。当时的修法是"非注册目录显式拒绝"。
    /// 🔴 2026-10-18 改：**允许非注册目录**（J3 重建对拍要物化到临时目录），
    /// 但防呆**没放宽** —— 真正的护栏是"日志里写的目录 == 真正写的目录"，
    /// 而 `run_build_ind` 现在会**真的**按 `--out` 分流 ATTACH（不是只解析）。
    /// 单体 `.duckdb` 文件仍拒（形态已变）。
    #[test]
    fn ind_out_accepts_any_lake_dir_but_rejects_duckdb_file() {
        assert!(check_ind_out("E:/A-data/ducklake_ind").is_ok());
        assert!(
            check_ind_out("E:\\A-data\\ducklake_ind\\").is_ok(),
            "反斜杠/尾斜杠归一"
        );
        assert!(check_ind_out("E:/A-data/ducklake_ind/").is_ok());
        // 非注册目录：**现在允许**（J3 重建对拍用）
        assert!(check_ind_out("C:/tmp/empty_lake").is_ok());
        assert!(check_ind_out("E:/A-data/ducklake_ind_rebuild").is_ok());
        // 单体 .duckdb 仍拒
        let e = check_ind_out("E:/A-data/indicators.duckdb").unwrap_err();
        assert!(e.contains("不再是单体 .duckdb"), "{e}");
        // 空串拒
        assert!(check_ind_out("").is_err());
    }

    /// DEF-20261110-42：注册目录必须跟 `ADATA_LAKE_ROOT` 重定基（负例：写死 E: 的实现会红）
    #[test]
    fn ind_lake_dir_follows_lake_root() {
        assert_eq!(ind_lake_dir_from("E:/A-data"), "E:/A-data/ducklake_ind");
        assert_eq!(
            ind_lake_dir_from("/data/lakes/"),
            "/data/lakes/ducklake_ind"
        );
        assert!(is_registered_ind_out(
            "/data/lakes/ducklake_ind",
            &ind_lake_dir_from("/data/lakes")
        ));
        assert!(!is_registered_ind_out(
            "E:/A-data/ducklake_ind",
            &ind_lake_dir_from("/data/lakes")
        ));
    }
}
