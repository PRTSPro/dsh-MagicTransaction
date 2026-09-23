//! 会话文件只读访问 —— 对齐 session.py 的 load/status/report_rows 语义。
//! status_of 是 list/status/report 三命令共用的唯一状态实现（一处对齐、三处复用）。
//!
//! 只读不加锁的依据：写端 save() 是 .tmp + os.replace 原子替换，读端永远看到完整
//! 旧版或新版（批次 2 迁写命令时再实现同格式跨进程锁）。
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::path::PathBuf;

use crate::market::Market;
use crate::rules::{self, LIMIT_TOL};

/// 与 Python config.py 同名同义：环境变量优先，默认 = 活数据目录
pub fn data_dir() -> PathBuf {
    std::env::var("SIM_TRAIN_DATA")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from("F:/A-data/apps/sim_train/data"))
}

/// 对齐 Session.current_name：读 current.txt 并 strip；空/缺失 → None
pub fn current_name() -> Option<String> {
    let text = std::fs::read_to_string(data_dir().join("current.txt")).ok()?;
    let t = text.trim();
    if t.is_empty() {
        None
    } else {
        Some(t.to_string())
    }
}

/// 对齐 Session.list_sessions：只认 .json、按码点序（Rust sort == Python sorted）
pub fn list_names() -> Vec<String> {
    let mut v = Vec::new();
    if let Ok(rd) = std::fs::read_dir(data_dir().join("sessions")) {
        for e in rd.flatten() {
            let fname = e.file_name().to_string_lossy().to_string();
            if let Some(stripped) = fname.strip_suffix(".json") {
                v.push(stripped.to_string());
            }
        }
    }
    v.sort();
    v
}

/// 读+解析会话文件（不查库）
pub fn open_file(name: &str) -> Result<Value, String> {
    let path = data_dir().join("sessions").join(format!("{name}.json"));
    let text = std::fs::read_to_string(&path).map_err(|e| {
        if e.kind() == std::io::ErrorKind::NotFound {
            // 对齐 Session.load 的 FileNotFoundError 文案 -> not_found(1)
            format!("not_found: 会话不存在: {name}（用 list 查看）")
        } else {
            format!("OSError: {e}")
        }
    })?;
    serde_json::from_str(&text).map_err(|e| format!("JsonDecode: {e}"))
}

fn s<'a>(v: &'a Value, key: &str) -> Result<&'a str, String> {
    v.get(key)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("KeyError: {key}"))
}

fn f(v: &Value, key: &str) -> Result<f64, String> {
    v.get(key)
        .and_then(Value::as_f64)
        .ok_or_else(|| format!("KeyError: {key}"))
}

fn i(v: &Value, key: &str) -> Result<i64, String> {
    v.get(key)
        .and_then(Value::as_i64)
        .ok_or_else(|| format!("KeyError: {key}"))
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

/// 舍入 —— Python round(x, n)；half-away-from-zero（与 banker's 仅在恰好 .5 边界不同，互验是裁判）
pub fn round_n(x: f64, n: i32) -> f64 {
    let f = 10f64.powi(n);
    (x * f).round() / f
}

/// 对齐 Session.finished：state.finished 优先（bool() 真值）；老会话缺失按 history 推断
pub fn finished_of(state: &Value, attempt: i64) -> bool {
    match state.get("finished") {
        Some(v) => v
            .as_bool()
            .unwrap_or_else(|| v.as_f64().is_some_and(|x| x != 0.0)),
        None => state
            .get("history")
            .and_then(Value::as_array)
            .and_then(|h| h.last())
            .and_then(|last| last.get("attempt"))
            .and_then(Value::as_i64)
            .map(|a| a == attempt)
            .unwrap_or(false),
    }
}

// ---------- portfolio（对齐 portfolio.py from_snapshot/equity + Session._pf 回退） ----------
pub struct Pf {
    pub cash: f64,
    pub total_fees: f64,
    pub realized_pnl: f64,
    pub commission_rate: f64,
    pub min_commission: f64,
    pub stamp_tax: f64,
    pub slippage_bp: f64,
    pub lot: i64,
    pub trades: Vec<Value>,
    /// code -> [(date_iso, qty, unit_cost)]；空 lots 条目不收录（对齐 from_snapshot）
    positions: BTreeMap<String, Vec<(String, f64, f64)>>,
}

pub fn pf_of(state: &Value, capital: f64, fees: Option<&Value>) -> Result<Pf, String> {
    // 费率取自 config.fees（缺省回落 DEFAULT —— 对齐 Portfolio(capital, cfg.fees)）
    let d = |k: &str, dv: f64| {
        fees.and_then(|f| f.get(k))
            .and_then(Value::as_f64)
            .unwrap_or(dv)
    };
    let di = |k: &str, dv: i64| {
        fees.and_then(|f| f.get(k))
            .and_then(Value::as_i64)
            .unwrap_or(dv)
    };
    let Some(pf) = state.get("portfolio") else {
        // 对齐 Session._pf()：老会话无 portfolio 字段 -> 初始 Portfolio(capital)
        return Ok(Pf {
            cash: capital,
            total_fees: 0.0,
            realized_pnl: 0.0,
            commission_rate: d("commission_rate", defaults::COMMISSION_RATE),
            min_commission: d("min_commission", defaults::MIN_COMMISSION),
            stamp_tax: d("stamp_tax", defaults::STAMP_TAX),
            slippage_bp: d("slippage_bp", defaults::SLIPPAGE_BP),
            lot: di("lot", defaults::LOT),
            trades: vec![],
            positions: BTreeMap::new(),
        });
    };
    let cash = f(pf, "cash")?;
    let total_fees = pf.get("total_fees").and_then(Value::as_f64).unwrap_or(0.0);
    let trades = pf
        .get("trades")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let mut positions = BTreeMap::new();
    if let Some(obj) = pf.get("positions").and_then(Value::as_object) {
        for (code, p) in obj {
            let mut lots = Vec::new();
            if let Some(ls) = p.get("lots").and_then(Value::as_array) {
                for lot in ls {
                    let d = lot.get(0).and_then(Value::as_str).unwrap_or("").to_string();
                    let q = lot.get(1).and_then(Value::as_f64).unwrap_or(0.0);
                    let c = lot.get(2).and_then(Value::as_f64).unwrap_or(0.0);
                    lots.push((d, q, c));
                }
            }
            if !lots.is_empty() {
                positions.insert(code.clone(), lots);
            }
        }
    }
    Ok(Pf {
        cash,
        total_fees,
        realized_pnl: pf
            .get("realized_pnl")
            .and_then(Value::as_f64)
            .unwrap_or(0.0),
        commission_rate: d("commission_rate", defaults::COMMISSION_RATE),
        min_commission: d("min_commission", defaults::MIN_COMMISSION),
        stamp_tax: d("stamp_tax", defaults::STAMP_TAX),
        slippage_bp: d("slippage_bp", defaults::SLIPPAGE_BP),
        lot: di("lot", defaults::LOT),
        trades,
        positions,
    })
}

impl Pf {
    fn lots_of(&self, code: &str) -> &[(String, f64, f64)] {
        self.positions
            .get(code)
            .map(|v| v.as_slice())
            .unwrap_or(&[])
    }

    /// 单标的持仓量（Position.qty = 各批之和）
    fn qty(&self, code: &str) -> f64 {
        self.lots_of(code).iter().map(|l| l.1).sum()
    }

    /// 加权平均成本（含买入费用）；空仓 0.0
    fn avg_cost(&self, code: &str) -> f64 {
        let lots = self.lots_of(code);
        let q: f64 = lots.iter().map(|l| l.1).sum();
        if q == 0.0 {
            0.0
        } else {
            lots.iter().map(|l| l.1 * l.2).sum::<f64>() / q
        }
    }

    /// T+1 可卖：严格早于 cur_date 的批次（ISO 日期字符串比较 == date 比较）；
    /// cur 为 None（未揭示时钟）→ 0（对齐 pos.sellable(cur) if cur else 0）
    fn sellable(&self, code: &str, cur: Option<&str>) -> i64 {
        let Some(cur) = cur else { return 0 };
        let q: f64 = self
            .lots_of(code)
            .iter()
            .filter(|l| l.0.as_str() < cur)
            .map(|l| l.1)
            .sum();
        q as i64
    }

    /// 对齐 equity(marks)：只给 cfg.code 标记，其余持仓按 0 估值（marks.get(code, 0.0)）
    pub fn equity(&self, code: &str, mark: f64) -> f64 {
        let mut v = self.cash;
        for (c, lots) in &self.positions {
            let q: f64 = lots.iter().map(|l| l.1).sum();
            if q != 0.0 {
                v += q * if c == code { mark } else { 0.0 };
            }
        }
        v
    }
}

impl Pf {
    /// 对齐 Portfolio.snapshot：现金/费用/浮盈 round2、批次 qty 输出 int、cost round6
    pub fn snapshot(&self) -> Value {
        let mut positions = serde_json::Map::new();
        for (code, lots) in &self.positions {
            let ls: Vec<Value> = lots
                .iter()
                .map(|(d, q, c)| json!([d, *q as i64, round_n(*c, 6)]))
                .collect();
            positions.insert(code.clone(), json!({"lots": ls}));
        }
        json!({
            "cash": round_n(self.cash, 2),
            "total_fees": round_n(self.total_fees, 2),
            "realized_pnl": round_n(self.realized_pnl, 2),
            "positions": serde_json::Value::Object(positions),
            "trades": self.trades,
        })
    }

    /// 对齐 Portfolio.buy：滑点抬价、佣金取 max(比例, 最低)、批次入仓
    pub fn buy(
        &mut self,
        code: &str,
        price: f64,
        qty: i64,
        at: &str,
        note: &str,
    ) -> Result<Value, String> {
        if qty <= 0 {
            return Err("ValueError: 数量必须为正".into());
        }
        let lot = self.lot;
        if qty % lot != 0 {
            return Err(format!("ValueError: 买入数量须为 {lot} 的整数倍"));
        }
        let eff = price * (1.0 + self.slippage_bp / 10000.0);
        let gross = eff * qty as f64;
        let comm = (gross * self.commission_rate).max(self.min_commission);
        let cost = gross + comm;
        if cost > self.cash + 1e-9 {
            return Err(format!(
                "ValueError: 资金不足：需 {}，现金 {}",
                group_fixed(cost, 2),
                group_fixed(self.cash, 2)
            ));
        }
        self.cash -= cost;
        self.total_fees += comm;
        let unit = cost / qty as f64;
        self.positions.entry(code.to_string()).or_default().push((
            at.to_string(),
            qty as f64,
            unit,
        ));
        let tr = json!({
            "time": at,
            "side": "buy",
            "qty": qty,
            "price": round_n(eff, 4),
            "gross": round_n(gross, 2),
            "fee": round_n(comm, 2),
            "note": note,
        });
        self.trades.push(tr.clone());
        Ok(tr)
    }

    /// 对齐 Position.reduce_fifo：批次成本先出（返回成本基数）
    fn reduce_fifo(lots: &mut Vec<(String, f64, f64)>, mut qty: f64) -> f64 {
        let mut cost = 0.0;
        while qty > 0.0 && !lots.is_empty() {
            let (_, q, c) = lots[0];
            let take = q.min(qty);
            cost += take * c;
            qty -= take;
            if take == q {
                lots.remove(0);
            } else {
                lots[0].1 = q - take;
            }
        }
        cost
    }

    /// 对齐 Portfolio.sell：T+1 可卖校验（批次日期 < 当日）、滑点压价、印花税、FIFO 减仓
    pub fn sell(
        &mut self,
        code: &str,
        price: f64,
        qty: i64,
        at: &str,
        note: &str,
    ) -> Result<Value, String> {
        if qty <= 0 {
            return Err("ValueError: 数量必须为正".into());
        }
        let cur_date = &at[..at.len().min(10)];
        let avail: f64 = self
            .lots_of(code)
            .iter()
            .filter(|l| l.0.as_str() < cur_date)
            .map(|l| l.1)
            .sum();
        if (qty as f64) > avail {
            return Err(format!(
                "ValueError: 可卖不足（T+1）：可卖 {}，请求 {qty}",
                avail as i64
            ));
        }
        let eff = price * (1.0 - self.slippage_bp / 10000.0);
        let gross = eff * qty as f64;
        let comm = (gross * self.commission_rate).max(self.min_commission);
        let stamp = gross * self.stamp_tax;
        let lots = self.positions.entry(code.to_string()).or_default();
        let cost_basis = Self::reduce_fifo(lots, qty as f64);
        let net = gross - comm - stamp;
        self.cash += net;
        self.total_fees += comm + stamp;
        let pnl = net - cost_basis;
        self.realized_pnl += pnl;
        let tr = json!({
            "time": at,
            "side": "sell",
            "qty": qty,
            "price": round_n(eff, 4),
            "gross": round_n(gross, 2),
            "fee": round_n(comm + stamp, 2),
            "pnl": round_n(pnl, 2),
            "note": note,
        });
        self.trades.push(tr.clone());
        Ok(tr)
    }
}

// ---------- 共用配置/状态上下文 ----------
fn ctx(file: &Value) -> Result<(&Value, &Value), String> {
    let cfg = file
        .get("config")
        .ok_or_else(|| "KeyError: config".to_string())?;
    let state = file
        .get("state")
        .ok_or_else(|| "KeyError: state".to_string())?;
    Ok((cfg, state))
}

fn cfg_capital(cfg: &Value) -> Result<f64, String> {
    f(cfg, "capital")
}

fn state_attempt(state: &Value) -> Result<i64, String> {
    i(state, "attempt")
}

/// 对齐 SimConfig.to_dict()（asdict）—— 盘上 config 即 to_dict 写出的同构值，原样透传；
/// （畸形 config 多余键的差异见迁移映射 §8，fixture 均为程序写出的健康文件）
pub fn config_of(file: &Value) -> Result<Value, String> {
    Ok(file.get("config").cloned().unwrap_or(Value::Null))
}

/// 明细成交（对齐 Session.trades：list(pf.trades) 原样副本）
pub fn trades_of(file: &Value) -> Result<Vec<Value>, String> {
    let (cfg, state) = ctx(file)?;
    let pf = pf_of(state, cfg_capital(cfg)?, cfg.get("fees"))?;
    Ok(pf.trades)
}

/// 对齐乐观锁前置校验 check_rev（expected 为 None/"" 跳过；不匹配 → conflict）
#[allow(dead_code)] // 批次 2 写命令（next/buy/sell/finish/replay）启用
pub fn check_rev(file: &Value, expected: Option<&str>, name: &str) -> Result<(), (String, String)> {
    let Some(want) = expected else { return Ok(()) };
    if want.is_empty() {
        return Ok(());
    }
    let want_n: i64 = want
        .parse()
        .map_err(|_| ("bad_args".into(), format!("rev 必须是整数：'{want}'")))?;
    let state = file.get("state").cloned().unwrap_or(Value::Null);
    let have = state.get("rev").and_then(Value::as_i64).unwrap_or(0);
    if want_n != have {
        Err((
            "conflict".into(),
            format!(
                "会话 {name} 已被其他通道修改（你基于 rev {want_n}，当前 rev {have}）：请刷新后重试"
            ),
        ))
    } else {
        Ok(())
    }
}

/// 完整状态 —— 对齐 session.py status()（list/status/report 共用的唯一实现）
pub fn status_of(name: &str, file: &Value, mkt: &Market) -> Result<Value, String> {
    let (cfg, state) = ctx(file)?;
    let code = s(cfg, "code")?;
    let freq = s(cfg, "freq")?;
    let start = s(cfg, "start")?;
    let end = s(cfg, "end")?;
    let capital = cfg_capital(cfg)?;
    let attempt = state_attempt(state)?;
    let revealed = i(state, "revealed")?;
    let clock = state
        .get("clock")
        .and_then(Value::as_str)
        .map(str::to_string);
    let finished = finished_of(state, attempt);
    let rev = state.get("rev").and_then(Value::as_i64).unwrap_or(0);

    let pf = pf_of(state, capital, cfg.get("fees"))?;
    let qty = pf.qty(code);
    let last_close = state.get("last_close").and_then(Value::as_f64);
    // 对齐：eq = pf.equity({code: last}) if last else capital
    let eq = match last_close {
        Some(m) => pf.equity(code, m),
        None => capital,
    };

    // 库查询（失败上抛 → 调用方降级为「读取失败」项，与 Python except 同构）
    let total_bars = mkt.count(code, freq, end, start)?;
    let (info_name, market) = mkt.info(code);
    let code_name = info_name.unwrap_or_default(); // 对齐 code_name property：异常/缺 → ""

    // flags 链：bar = bar_at(code, freq, clock) if clock else None
    let bar = match &clock {
        Some(c) => mkt.bar_at(code, freq, c)?,
        None => None,
    };
    let flags: Vec<Value> = match &bar {
        Some(b) => {
            let prev = mkt.prev_close(code, &b.time);
            let tol = cfg
                .get("rules")
                .and_then(|r| r.get("limit_tol"))
                .and_then(Value::as_f64)
                .unwrap_or(LIMIT_TOL);
            let limit = rules::limit_pct(code, market.as_deref());
            rules::bar_flags(b.vol, b.close, prev, limit, tol)
                .into_iter()
                .map(|x| json!(x))
                .collect()
        }
        None => vec![],
    };
    let sellable = pf.sellable(code, clock.as_deref());

    Ok(json!({
        "name": name,
        "rev": rev,
        "code_name": code_name,
        "attempt": attempt,
        "clock": clock.as_deref().map_or(Value::Null, |c| json!(c)),
        "revealed": revealed,
        "total_bars": total_bars,
        "finished": finished,
        "cash": round_n(pf.cash, 2),
        "qty": qty as i64,
        "sellable": sellable,
        "avg_cost": if qty != 0.0 { json!(round_n(pf.avg_cost(code), 4)) } else { Value::Null },
        "last_close": last_close.map_or(Value::Null, |l| json!(l)),
        "equity": round_n(eq, 2),
        "return": round_n(eq / capital - 1.0, 6),
        "flags": flags,
        "trades": pf.trades.len() as i64,
    }))
}

// ---------- list（改挂 status_of：一处实现三命令复用） ----------
/// 单会话条目 —— 对齐 cmd_list 的 try/except：失败降级为「读取失败」项。
/// error 文案不承诺跨语言逐字一致（fixture 全为健康会话，互验不覆盖该路径）。
pub fn list_item(name: &str, cur: Option<&str>, mkt: &Market) -> Value {
    let is_cur = cur == Some(name);
    match list_item_inner(name, cur, mkt) {
        Ok(v) => v,
        Err(e) => json!({
            "name": name, "error": e, "current": is_cur, "state": "读取失败"
        }),
    }
}

fn list_item_inner(name: &str, cur: Option<&str>, mkt: &Market) -> Result<Value, String> {
    let file = open_file(name)?;
    let st = status_of(name, &file, mkt)?;
    let (cfg, _) = ctx(&file)?;
    let finished = st.get("finished").and_then(Value::as_bool).unwrap_or(false);
    let clock_null = st.get("clock").is_none_or(|c| c.is_null());
    let state_cn = if finished {
        "已结算"
    } else if clock_null {
        "未开始"
    } else {
        "进行中"
    };
    Ok(json!({
        "name": name,
        "code": s(cfg, "code")?,
        "code_name": st.get("code_name").and_then(Value::as_str).unwrap_or(""),
        "freq": s(cfg, "freq")?,
        "attempt": st.get("attempt").cloned().unwrap_or(Value::Null),
        "revealed": st.get("revealed").cloned().unwrap_or(Value::Null),
        "total_bars": st.get("total_bars").cloned().unwrap_or(Value::Null),
        "return": st.get("return").cloned().unwrap_or(Value::Null),
        "finished": finished,
        "state": state_cn,
        "current": cur == Some(name),
    }))
}

// ---------- report（对齐 session.py report_rows） ----------
pub fn mdd_of(curve: &[Value]) -> f64 {
    let mut peak = -1e18f64;
    let mut mdd = 0.0;
    for pt in curve {
        let Some(v) = pt.get(1).and_then(Value::as_f64) else {
            continue;
        };
        if v > peak {
            peak = v;
        }
        if peak > 0.0 {
            mdd = ((peak - v) / peak).max(mdd);
        }
    }
    mdd
}

/// 尝试对比行：已结算 history 逐条 + 进行中一次（若有）
pub fn report_rows_of(name: &str, file: &Value, mkt: &Market) -> Result<Vec<Value>, String> {
    let (cfg, state) = ctx(file)?;
    let capital = cfg_capital(cfg)?;
    let attempt = state_attempt(state)?;
    let finished = finished_of(state, attempt);

    let mut rows: Vec<Value> = Vec::new();
    if let Some(hist) = state.get("history").and_then(Value::as_array) {
        for h in hist {
            let get = |k: &str| h.get(k).cloned().unwrap_or(Value::Null);
            rows.push(json!({
                "attempt": get("attempt"),
                "period": get("period"),
                "bars": get("bars"),
                "return": get("total_return"),
                "buy_hold": get("buy_hold_return"),
                "excess": get("excess"),
                "mdd": get("max_drawdown"),
                "trades": get("trades"),
                "round_trips": get("round_trips"),
                "win_rate": get("win_rate"),
                "fees": get("total_fees"),
                "finished_at": get("finished_at"),
                "live": false,
            }));
        }
    }
    if !finished {
        let st = status_of(name, file, mkt)?;
        let curve: Vec<Value> = state
            .get("equity_curve")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let first = state.get("first_close").and_then(Value::as_f64);
        let last = state.get("last_close").and_then(Value::as_f64);
        // bh = (last / first - 1) if first else None —— first 真值而 last 缺失时 Python 抛 TypeError
        let bh: Option<f64> = match (first, last) {
            (Some(fr), Some(l)) if fr != 0.0 => Some(l / fr - 1.0),
            (Some(_), None) => {
                return Err("TypeError: unsupported operand (None / first_close)".into());
            }
            _ => None,
        };
        let pf = pf_of(state, capital, cfg.get("fees"))?;
        let sells: Vec<&Value> = pf
            .trades
            .iter()
            .filter(|t| t.get("side").and_then(Value::as_str) == Some("sell"))
            .collect();
        let wins = sells
            .iter()
            .filter(|t| t.get("pnl").and_then(Value::as_f64).unwrap_or(0.0) > 0.0)
            .count();
        let ret = st.get("return").and_then(Value::as_f64).unwrap_or(0.0);
        let period0 = curve
            .first()
            .and_then(|c| c.get(0))
            .cloned()
            .unwrap_or(Value::Null);
        let clock = st.get("clock").cloned().unwrap_or(Value::Null);
        rows.push(json!({
            "attempt": st.get("attempt").cloned().unwrap_or(Value::Null),
            "period": [period0, clock],
            "bars": st.get("revealed").cloned().unwrap_or(Value::Null),
            "return": ret,
            "buy_hold": bh.map_or(Value::Null, |b| json!(round_n(b, 6))),
            "excess": bh.map_or(Value::Null, |b| json!(round_n(ret - b, 6))),
            "mdd": round_n(mdd_of(&curve), 6),
            "trades": pf.trades.len() as i64,
            "round_trips": sells.len() as i64,
            "win_rate": if sells.is_empty() {
                Value::Null
            } else {
                json!(round_n(wins as f64 / sells.len() as f64, 4))
            },
            "fees": round_n(pf.total_fees, 2),
            "finished_at": Value::Null,
            "live": true,
        }));
    }
    Ok(rows)
}

// ---------- 写侧（批次 2）：CAS + 原子落盘 ----------
/// 对齐 Session.save()：锁内 CAS（基线 rev 校验 -> 盘上 rev 赋值）+ .tmp + os.replace。
/// base = None 表示新建（对齐 base_rev="new"）；冲突/删除返回 "conflict: ..."。
/// 序列化用 serde_json pretty（indent=2，与 Python indent=1 的**格式**不同；
/// 互验对终态文件做 parse 后 canonical 比对 —— 内容等价即通过，键序无语义）。
pub fn save_session(
    name: &str,
    config: &Value,
    state: &mut Value,
    base: Option<i64>,
) -> Result<i64, String> {
    let _lk = crate::locking::Lock::acquire("sessions")?;
    let dir = data_dir().join("sessions");
    std::fs::create_dir_all(&dir).map_err(|e| format!("internal: 会话目录创建失败：{e}"))?;
    let path = dir.join(format!("{name}.json"));
    let disk: Option<Value> = std::fs::read_to_string(&path)
        .ok()
        .and_then(|t| serde_json::from_str(&t).ok());
    let disk_rev = disk
        .as_ref()
        .and_then(|d| d.get("state"))
        .and_then(|s| s.get("rev"))
        .and_then(Value::as_i64)
        .unwrap_or(0);
    let st = state
        .as_object_mut()
        .ok_or_else(|| "internal: state 非对象".to_string())?;
    let self_rev = st.get("rev").and_then(Value::as_i64).unwrap_or(0);
    match base {
        None => {
            // 新建：盘上已存在则拒（不破坏 CAS 承诺）
            if disk.is_some() {
                return Err(format!(
                    "conflict: 会话 {name} 已存在：新建被拒（不会覆盖旧会话，先 rm -y 或换名）"
                ));
            }
            st.insert("rev".into(), json!(1));
        }
        Some(b) => {
            if disk.is_none() {
                return Err(format!("conflict: 会话 {name} 已被删除（本次操作未写盘）"));
            }
            if disk_rev != b {
                return Err(format!(
                    "conflict: 会话 {name} 已被其他通道修改（基线 rev {b}，盘上 rev {disk_rev}）：本次操作未写盘，请刷新后重试"
                ));
            }
            let newrev = disk_rev.max(self_rev) + 1;
            st.insert("rev".into(), json!(newrev));
        }
    }
    let rev = st.get("rev").and_then(Value::as_i64).unwrap_or(0);
    let data = json!({
        "name": name,
        "config": config,
        "state": state,
        "updated_at": crate::timefmt::now_iso_seconds(),
    });
    let text =
        serde_json::to_string_pretty(&data).map_err(|e| format!("internal: 序列化失败：{e}"))?;
    let tmp = dir.join(format!("{name}.json.{}.tmp", std::process::id()));
    std::fs::write(&tmp, text).map_err(|e| format!("internal: 临时文件写入失败：{e}"))?;
    std::fs::rename(&tmp, &path).map_err(|e| format!("internal: 原子替换失败：{e}"))?;
    Ok(rev)
}
// ---------- 写侧（批次 2）：config 构造 / create / delete / set_current ----------
/// 对齐 config.DEFAULT_FEES / DEFAULT_RULES（费用与约束默认值）
pub struct Fees {
    pub commission_rate: f64,
    pub min_commission: f64,
    pub stamp_tax: f64,
    pub slippage_bp: f64,
    pub lot: i64,
}

pub struct Rules {
    pub zero_vol: bool,
    pub limit: bool,
    pub limit_tol: f64,
}

#[allow(dead_code)] // 对照值：与 config.DEFAULT_RULES 一一对应（实际经 new_config 参数传入）
pub mod defaults {
    pub const COMMISSION_RATE: f64 = 0.00025;
    pub const MIN_COMMISSION: f64 = 5.0;
    pub const STAMP_TAX: f64 = 0.0005;
    pub const SLIPPAGE_BP: f64 = 1.0;
    pub const LOT: i64 = 100;
    pub const ZERO_VOL: bool = true;
    pub const LIMIT: bool = true;
    pub const LIMIT_TOL: f64 = 0.002;
}

impl Fees {
    pub fn build(commission_rate: f64, slippage_bp: f64) -> Self {
        Fees {
            commission_rate,
            min_commission: defaults::MIN_COMMISSION,
            stamp_tax: defaults::STAMP_TAX,
            slippage_bp,
            lot: defaults::LOT,
        }
    }
    pub fn to_value(&self) -> Value {
        json!({
            "commission_rate": self.commission_rate,
            "min_commission": self.min_commission,
            "stamp_tax": self.stamp_tax,
            "slippage_bp": self.slippage_bp,
            "lot": self.lot,
        })
    }
}

impl Rules {
    pub fn build(zero_vol: bool, limit: bool, limit_tol: f64) -> Self {
        Rules {
            zero_vol,
            limit,
            limit_tol,
        }
    }
    pub fn to_value(&self) -> Value {
        json!({
            "zero_vol": self.zero_vol,
            "limit": self.limit,
            "limit_tol": self.limit_tol,
        })
    }
}

/// SimConfig 等价（对齐 dataclass 字段序：code freq start end capital fees rules note）
pub struct Config {
    pub code: String,
    pub freq: String,
    pub start: String,
    pub end: String,
    pub capital: f64,
    pub fees: Fees,
    pub rules: Rules,
    pub note: String,
}

impl Config {
    pub fn to_value(&self) -> Value {
        json!({
            "code": self.code,
            "freq": self.freq,
            "start": self.start,
            "end": self.end,
            "capital": self.capital,
            "fees": self.fees.to_value(),
            "rules": self.rules.to_value(),
            "note": self.note,
        })
    }
}

/// 对齐 cli.norm_date：strip、8 位数字插横线、否则截 10 位
pub fn norm_date(s: &str) -> String {
    let s = s.trim();
    let bytes = s.as_bytes();
    if bytes.len() == 8 && bytes.iter().all(|b| b.is_ascii_digit()) {
        return format!("{}-{}-{}", &s[0..4], &s[4..6], &s[6..8]);
    }
    s.chars().take(10).collect()
}

#[allow(clippy::too_many_arguments)] // 对齐 dataclass 字段面，逐参显式优于结构省略
/// 对齐 cmd_new 的 SimConfig 构造 + Session.create 校验段（无 dataclass 层）
pub fn new_config(
    code: &str,
    freq: &str,
    start: &str,
    end: &str,
    capital: f64,
    commission_rate: f64,
    slippage_bp: f64,
    zero_vol: bool,
    limit: bool,
    limit_tol: f64,
    note: &str,
) -> Result<Config, crate::Fail> {
    use crate::market::Market;
    Market::freq_src(freq).map_err(|_| crate::usage(format!("未知频率 {freq}")))?;
    if start > end {
        return Err(crate::biz(
            "bad_args",
            format!("起始日 {start} 晚于结束日 {end}"),
        ));
    }
    Ok(Config {
        code: code.to_string(),
        freq: freq.to_string(),
        start: start.to_string(),
        end: end.to_string(),
        capital,
        fees: Fees::build(commission_rate, slippage_bp),
        rules: Rules::build(zero_vol, limit, limit_tol),
        note: note.to_string(),
    })
}

/// 对齐 Session.create 的落盘段：存在检查 -> state 构造 -> save(base=None)
pub fn create_session(name: &str, cfg: &Config) -> Result<i64, String> {
    let dir = data_dir().join("sessions");
    let path = dir.join(format!("{name}.json"));
    if path.exists() {
        return Err(format!(
            "bad_args: 会话 {name} 已存在：新建会覆盖旧会话，先 rm {name} -y 或换名"
        ));
    }
    let mkt = crate::market::Market::open()?;
    let n = mkt
        .count(&cfg.code, &cfg.freq, &cfg.end, &cfg.start)
        .map_err(|e| format!("error: {e}"))?;
    if n == 0 {
        return Err(format!(
            "bad_args: {} 在 {}~{} 无 {} 数据",
            cfg.code, cfg.start, cfg.end, cfg.freq
        ));
    }
    let mut state = json!({
        "attempt": 1,
        "clock": Value::Null,
        "revealed": 0,
        "first_close": Value::Null,
        "last_close": Value::Null,
        "equity_curve": [],
        "history": [],
        "finished": false,
        "rev": 1,
        "created_at": crate::timefmt::now_iso_seconds(),
    });
    save_session(name, &cfg.to_value(), &mut state, None)
}

/// 对齐 Session.delete：锁内删文件；删的是当前会话则一并清 current
pub fn delete_session(name: &str) -> Result<String, String> {
    let _lk = crate::locking::Lock::acquire("sessions")?;
    let path = data_dir().join("sessions").join(format!("{name}.json"));
    if !path.exists() {
        return Err(format!("not_found: 会话不存在: {name}（用 list 查看）"));
    }
    std::fs::remove_file(&path).map_err(|e| format!("internal: 删除失败：{e}"))?;
    if current_name().as_deref() == Some(name) {
        let _ = std::fs::remove_file(data_dir().join("current.txt"));
    }
    Ok(path.to_string_lossy().replace('/', "\\"))
}

/// 对齐 Session.set_current：锁内写 current.txt（无换行）
pub fn set_current(name: &str) -> Result<(), String> {
    let _lk = crate::locking::Lock::acquire("sessions")?;
    let p = data_dir().join("current.txt");
    if let Some(parent) = p.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    std::fs::write(&p, name).map_err(|e| format!("internal: current 写入失败：{e}"))
}
