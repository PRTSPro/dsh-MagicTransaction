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
    /// 含滑点的成交价（**滑点口径的唯一来源**）。
    ///
    /// 2026-10-01 全项目 review #69：`sim_train_rs/main.rs` 曾手写同一公式
    /// （`close * (1.0 + slippage_bp / 10000.0)`）用于"资金够不够 1 手"的提示，
    /// 与 `Pf::buy` 各存一份 —— 与「费用/滑点单一来源在 sim_core」的声明不符：
    /// 改一处漏一处会让**提示值与实际成交价不一致**（用户按提示加钱仍可能买不进）。
    /// 现统一走本函数（`buy`/`sell` 内部亦用它）。
    pub fn eff_price(price: f64, slippage_bp: f64) -> f64 {
        price * (1.0 + slippage_bp / 10000.0)
    }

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

// ---------- 除权除息会计层（2026-09-29，回测复权口径改造 ③-3） ----------
//
// 背景：撮合走**原始价**后，持仓市值按真实价 mark；除权日真实价按除权参考价跳变
//（10 送 10：20 元 → 10 元），若股数与现金不做对应调整，回测里持仓会**凭空跳空腰斩**。
// 本层负责在除权日开盘前把「股数 / 成本 / 现金」调到除权后口径，使
//   「持仓市值 + 现金」在除权前后**连续**（容差 = 新股数 × 0.005 元，见下）。
//
// 口径正本 = 交易所除权参考价公式的顺序（与 `工作区\回测复权口径_20260929\_poc_会计层.py`
// `apply_event` 同一语义）：
//   除权参考价 = (前收 − 每股分红 + 配股价×配股率) / (1 + 送转率 + 配股率)
//   ① 现金分红按**除权前股数**派发    ② 配股按**除权前股数**认购（现金不足则放弃）
//   ③ 送转在**配股后**按新股数计
// 成本价按「总成本不变」摊薄：new_cost = cost × s0 / s2（分红已入现金，不再冲减成本）。

/// 一次除权除息的应用结果（引擎据此记账/上报，不重复推算股数与现金）
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CaOutcome {
    /// 除权前股数（0 = 无持仓，事件对该标的无任何影响 —— 引擎不记账）
    pub qty_before: f64,
    /// 除权后股数
    pub qty_after: f64,
    /// 股数乘数 = qty_after / qty_before（纯现金分红时为 1.0）
    /// —— **批次股数与权益曲线重放共用同一乘数**（两处逐位同源，不各算一遍）
    pub qty_scale: f64,
    /// 成本乘数 = qty_before / qty_after（总成本不变）
    pub cost_scale: f64,
    /// 现金分红（≥0）
    pub dividend: f64,
    /// 实际认购的配股股数（0 = 未参与）
    pub pei_shares: f64,
    /// 配股支出（≥0）
    pub pei_cash: f64,
    /// 送转新增股数
    pub send_shares: f64,
    /// 配股放弃（现金不足）
    pub pei_skipped: bool,
    /// 现金净变动 = 分红 − 配股支出
    pub cash_delta: f64,
}

impl Pf {
    /// 对某标的持仓应用**一次**除权除息事件（顺序与语义见文件内注释块）。
    ///
    /// 现金判定用**当前** `self.cash`（统一现金池口径 → 配股是资金竞争的一部分；
    /// 引擎保证调用发生在该除权日任何成交之前）。无持仓 → 原样返回（零副作用）。
    /// 送转/配股率与配股价为**每股**口径（由事件表装载层保证）。
    pub fn apply_xdxr(
        &mut self,
        code: &str,
        div: f64,
        send: f64,
        pei: f64,
        pei_price: f64,
    ) -> CaOutcome {
        let zero = CaOutcome {
            qty_before: 0.0,
            qty_after: 0.0,
            qty_scale: 1.0,
            cost_scale: 1.0,
            dividend: 0.0,
            pei_shares: 0.0,
            pei_cash: 0.0,
            send_shares: 0.0,
            pei_skipped: false,
            cash_delta: 0.0,
        };
        let s0 = self.qty(code);
        if !(s0.is_finite() && s0 > 0.0) {
            return zero; // 无持仓（或防御性非有限值）：分红/配股/送转都无从谈起
        }

        // ① 现金分红：按**除权前**股数派发
        let dividend = s0 * div.max(0.0);
        if dividend > 0.0 {
            self.cash += dividend;
        }

        // ② 配股：按**除权前**股数认购，现金不足则整笔放弃（最小可用口径：不部分认购）
        let mut pei_shares = 0.0;
        let mut pei_cash = 0.0;
        let mut pei_skipped = false;
        if pei > 0.0 && pei_price > 0.0 {
            let need = s0 * pei * pei_price;
            if self.cash >= need {
                self.cash -= need;
                pei_shares = s0 * pei;
                pei_cash = need;
            } else {
                pei_skipped = true;
            }
        }

        // ③ 送转与配股**同分母**：股数 = s0 × (1 + 送转率 + 配股率)
        // （2026-09-29 修正：原实现 (1+pei)×(1+send) 是**乘法**，与 ca.rs::ex_ref_price
        //   的**加法**分母不自洽 —— 在「送转+配股同时存在」的 65 条事件（0.10%）上有
        //   send×pei 量级偏差。交易所公式：除权参考价 = (前收 − 分红 + 配股价×配股率)
        //   / (1 + 送转率 + 配股率)，股数按同一分母放大。配股放弃时 pei_shares=0 → 退化为 1+send）
        let pei_eff = if s0 > 0.0 { pei_shares / s0 } else { 0.0 };
        let s2 = s0 * (1.0 + send + pei_eff);

        // 成本与股数：总成本不变（逐批次同乘数 —— 与权益曲线/状态重放共用，逐位一致）
        let qty_scale = s2 / s0;
        let cost_scale = s0 / s2;
        if let Some(lots) = self.positions.get_mut(code) {
            for l in lots.iter_mut() {
                l.1 *= qty_scale;
                l.2 *= cost_scale;
            }
        }

        CaOutcome {
            qty_before: s0,
            qty_after: s2,
            qty_scale,
            cost_scale,
            dividend,
            pei_shares,
            pei_cash,
            // 送转净增股数 = 除权后股数 − 除权前股数 − 配股认购股数（与加法口径自洽）
            send_shares: s2 - s0 - pei_shares,
            pei_skipped,
            cash_delta: dividend - pei_cash,
        }
    }
}

impl Pf {
    /// 对齐 Portfolio.snapshot：现金/费用/浮盈 round2、批次 qty 输出 int、cost round6
    ///
    /// 2026-10-01 全项目 review #71：批次 qty 原为 `*q as i64` —— **静默截断**。当前
    /// 所有调用方都在"送转比例为整数"的前提下成立（qty 恒整数），但 `apply_xdxr` 的
    /// `qty_scale` 是 f64（比例可带 float32 噪声、可产生小数股），一旦有小数股走到这里，
    /// `as i64` 会**无声抹掉**零头（既不改账本、也无告警），使 JSON 快照与内部状态不一致。
    /// 现改为：整数保持整数（逐位不变，兼容既有 golden），非整数则原样输出 f64 ——
    /// 不截断、不隐藏，让"出现了小数股"这件事在快照里可见。
    pub fn snapshot(&self) -> Value {
        let mut positions = serde_json::Map::new();
        for (code, lots) in &self.positions {
            let ls: Vec<Value> = lots
                .iter()
                .map(|(d, q, c)| {
                    let qty = if q.fract() == 0.0 {
                        json!(*q as i64)
                    } else {
                        json!(*q)
                    };
                    json!([d, qty, round_n(*c, 6)])
                })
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

    /// 批次明细的**平铺视图**（`(code, 批次日, 股数, 单位成本)`，按 code 再按日期排序）。
    ///
    /// 用途：P3 续跑时把**段初持仓**交给 `state::emit`，让续跑段输出的 state 三件套
    /// 在起点就带着已有仓位（否则 `manage` 在第二段看不到上一段买的票 —— 2026-10-19 事故）。
    /// 之所以要专门的 dump 而不是复用 `snapshot_full`：后者是 JSON，这里要保留 f64 精度且零解析开销。
    pub fn lots_dump(&self) -> Vec<(String, String, f64, f64)> {
        let mut out: Vec<(String, String, f64, f64)> = Vec::new();
        for (code, lots) in &self.positions {
            for (d, q, c) in lots {
                if *q > 0.0 {
                    out.push((code.clone(), d.clone(), *q, *c));
                }
            }
        }
        out.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
        out
    }

    /// **全精度**账户快照（不做任何 round）—— 供 `--resume-from` 续跑（P3，2026-10-19）。
    ///
    /// 🔴 为什么不能拿 `snapshot()` 当续跑源：它按展示口径 round（cash 2 位 / cost 6 位 /
    /// qty 整数化），重建出来的账户与原始**有舍入差** ⇒ "分两段跑"与"一次跑完"不可能
    /// 逐位一致，而逐位一致正是续跑功能的验收判据。所以续跑源必须走本函数。
    ///
    /// 输出结构 = `{"schema": 1, "portfolio": {cash/total_fees/realized_pnl/positions/trades}}`，
    /// **与 `pf_of` 的输入同构** ⇒ 续跑侧直接 `pf_of(&dump, capital, fees)` 即可，无需另写解析。
    /// `trades` 恒为空数组 —— 续跑段只报本段成交（历史成交不该在新段报表里重复出现）。
    /// `as_of` = 该账户状态对应的**时点**（一般是本段最后一个交易日）。
    /// 🔴 必须写进快照：续跑侧要据此**跳过 `ex_date <= as_of` 的除权除息事件** ——
    /// 否则第二段会把账户持有期之前的历史送转/分红全部重放一遍（2026-10-19 实测：100 股
    /// 被 105 次历史送转放大成 8727 股、期末现金虚增到 129 万）。
    pub fn snapshot_full(&self, as_of: &str) -> Value {
        let mut positions = serde_json::Map::new();
        for (code, lots) in &self.positions {
            let ls: Vec<Value> = lots
                .iter()
                .map(|(d, q, c)| json!([d, q, c])) // 全精度：date / qty / unit_cost
                .collect();
            positions.insert(code.clone(), json!({"lots": ls}));
        }
        json!({
            "schema": 1,
            "as_of": as_of,
            "portfolio": {
                "cash": self.cash,
                "total_fees": self.total_fees,
                "realized_pnl": self.realized_pnl,
                "positions": serde_json::Value::Object(positions),
                "trades": [],
            }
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
        let eff = Self::eff_price(price, self.slippage_bp);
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

// ---------------------------------------------------------------------------
// 纯函数单测（2026-10-01 全项目 review #68：本 crate 是「策略层口径层」，供
// sim_train_rs 与 strategy_rs 共用以防口径分裂，但此前 **零单测** —— 41 条 #[test]
// 全在 apps/strategy_rs，口径改动只能靠消费方间接暴露，跨 binary 分裂缺第一道防线）。
// 从最易漂移的两处起：批次股数的**类型契约**与 snapshot 的可观测性。
// ---------------------------------------------------------------------------
#[cfg(test)]
mod tests {
    use super::*;

    /// 用公开 API 建一个单批次持仓（`positions` 为私有字段，测试不越界注入）。
    fn pf_with_one_lot(code: &str, price: f64, qty: i64) -> Pf {
        let mut pf = pf_of(
            &json!({"capital": 1_000_000.0, "positions": []}),
            1_000_000.0,
            None,
        )
        .expect("pf_of");
        pf.buy(code, price, qty, "2024-01-02", "").expect("buy");
        pf
    }

    /// 整数股必须仍是 JSON integer（逐位兼容既有 golden；不能变成 1000.0）。
    #[test]
    fn snapshot_keeps_integer_qty_as_integer() {
        let pf = pf_with_one_lot("600000.SH", 10.0, 1000);
        let v = pf.snapshot();
        let q = &v["positions"]["600000.SH"]["lots"][0][1];
        assert!(q.is_i64(), "整数股应为 JSON integer，实际 {q}");
        assert_eq!(q.as_i64(), Some(1000));
    }

    /// 现金与费用按 round2 输出（与 Python 侧 Portfolio.snapshot 对齐的口径）。
    #[test]
    fn snapshot_rounds_cash_and_fees_to_2dp() {
        let mut pf = pf_with_one_lot("600000.SH", 10.0, 1000);
        pf.cash = 99_999.994;
        pf.total_fees = 1.005;
        let v = pf.snapshot();
        assert_eq!(v["cash"].as_f64(), Some(99_999.99));
        assert_eq!(v["total_fees"].as_f64(), Some(1.0));
    }

    /// 送转后的小数股**不得被静默截断**（review #71）：原实现 `*q as i64` 会无声抹掉零头，
    /// 使快照与内部账本不一致且无任何告警。此处经真实路径造出小数股 ——
    /// `apply_xdxr(code, div, send, pei, pei_price)` 的 `send` 是**每股送转率**（f64，
    /// 比例带 float32 噪声时会出现小数股），断言快照仍是 f64 且值未变。
    #[test]
    fn snapshot_does_not_truncate_fractional_qty_after_xdxr() {
        let mut pf = pf_with_one_lot("600000.SH", 10.0, 1000);
        // 每股送 0.3456 股 → 1000 × 1.3456 = 1345.6 股（非整数）
        let out = pf.apply_xdxr("600000.SH", 0.0, 0.3456, 0.0, 0.0);
        assert!(
            (out.qty_after - 1345.6).abs() < 1e-6,
            "送转后股数应为 1345.6，实际 {}",
            out.qty_after
        );
        let v = pf.snapshot();
        let q = &v["positions"]["600000.SH"]["lots"][0][1];
        assert!(
            q.is_f64(),
            "小数股应为 JSON number(f64)，实际 {q}（被截断回整数？）"
        );
        assert!(
            (q.as_f64().unwrap() - 1345.6).abs() < 1e-6,
            "小数股被改动：{q}"
        );
    }

    /// `snapshot_full` → `pf_of` 往返必须**全精度一致**（P3 续跑的地基，2026-10-19）。
    /// 同时用反例证明展示口径的 `snapshot()` **做不到**（否则本函数就是多余的）。
    #[test]
    fn snapshot_full_roundtrips_losslessly() {
        let mut pf = pf_with_one_lot("600000.SH", 10.0, 1000);
        pf.cash = 99_999.994_321; // 2 位 round 会丢的尾巴
        pf.total_fees = 1.005_678_9;
        pf.realized_pnl = -12.345_678_9;
        pf.buy("600000.SH", 11.0, 1000, "2024-01-03", "").unwrap(); // 两个批次 → 覆盖多批次

        let dump = pf.snapshot_full("2024-01-05");
        let back = pf_of(&dump, 1_000_000.0, None).unwrap();
        assert_eq!(back.cash.to_bits(), pf.cash.to_bits(), "cash 必须逐位一致");
        assert_eq!(back.total_fees.to_bits(), pf.total_fees.to_bits());
        assert_eq!(back.realized_pnl.to_bits(), pf.realized_pnl.to_bits());
        assert_eq!(back.qty("600000.SH"), pf.qty("600000.SH"));
        assert_eq!(
            back.avg_cost("600000.SH").to_bits(),
            pf.avg_cost("600000.SH").to_bits(),
            "成本必须逐位一致"
        );
        assert!(
            back.trades.is_empty(),
            "续跑快照不带历史成交（新段只报新成交）"
        );
        assert_eq!(
            dump["schema"].as_i64(),
            Some(1),
            "续跑快照必须自描述 schema"
        );

        // 反例：展示口径的快照过一遍 pf_of 就会有舍入差 —— 所以续跑不能用它
        let rounded = pf_of(&json!({"portfolio": pf.snapshot()}), 1_000_000.0, None).unwrap();
        assert!(
            rounded.cash.to_bits() != pf.cash.to_bits(),
            "snapshot() 按展示口径 round，应当有舍入差（本断言失败说明测试数据选得不好）"
        );
    }
}
