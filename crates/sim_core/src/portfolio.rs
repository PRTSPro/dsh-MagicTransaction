//! 组合会计 —— 对齐 `portfolio.py`：费用模型（佣金/印花税/滑点）、
//! T+1 批次账本（lot）、FIFO 减仓、估值。
//!
//! 抽自 sim_train_rs `session.rs`（2026-09-24 阶段 1b），行为零变化；
//! 私有方法 `qty`/`avg_cost`/`sellable` 因被 session.rs（status 侧）跨 crate 调用提为 pub。
use serde_json::{Value, json};
use std::collections::BTreeMap;

use crate::fmt::{group_fixed, round_n};

/// JSON 字段取 f64：缺失 → `KeyError: <key>`（原 session.rs 私有辅助 `f`，抽为 pub 两侧共用）
pub fn f(v: &Value, key: &str) -> Result<f64, String> {
    v.get(key)
        .and_then(Value::as_f64)
        .ok_or_else(|| format!("KeyError: {key}"))
}

/// 对照值：与 Python config.DEFAULT_RULES 一一对应（实际经 new_config 参数传入）
#[allow(dead_code)]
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
    pub fn qty(&self, code: &str) -> f64 {
        self.lots_of(code).iter().map(|l| l.1).sum()
    }

    /// 加权平均成本（含买入费用）；空仓 0.0
    pub fn avg_cost(&self, code: &str) -> f64 {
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
    pub fn sellable(&self, code: &str, cur: Option<&str>) -> i64 {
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
