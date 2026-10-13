//! 期货组合会计 —— **批次账本**（2026-10-13 新增，期货域 阶段 2）。
//!
//! 与 `portfolio.rs`（A 股：整手 100 / T+1 冻结 / 复权批次）和 `pf_crypto.rs`
//! （加密：小数 size / 恒有方向 / 无复权）**并列且互斥**。本模块的关键差异：
//!
//! | 维度 | 期货（本模块） | A 股 portfolio | 加密 pf_crypto |
//! |:--|:--|:--|:--|
//! | 数量 | **整手 `i64`** | 整手 100 股 | `f64` 小数 |
//! | 方向 | 多/空（同标的**单向**） | 仅多 | 多/空 |
//! | T+1 | **无**（当日可平） | 有（冻结批次） | 无 |
//! | 批次 | **按开仓交易日分今/昨**（手续费分档） | 按买入日冻结 | 不区分 |
//! | 保证金 | 名义 × 率，随价重估 | 无 | 名义 / 杠杆 |
//!
//! ## 为什么必须做批次账本（不是"平均价 + 一个标记"）
//!
//! 平今与平昨的**手续费可以差几倍**（郑商所部分品种平今 0、上期所平今另档、
//! 股指平今可达开仓费的 1000%）。只记"加权平均开仓价 + 首次开仓日"会把
//! 「昨仓 1 手 + 今仓 1 手，今天平 1 手」算错档 —— 而错档**不会报错**，
//! 只会让成本结论静默偏差。故本模块按 `(开仓交易日, 价, 手数)` 分子批次。
//!
//! ## 平仓顺序（**显式参数，不隐式**）
//!
//! 各交易所对"未指定平今/平昨时先平哪个"的默认并不一致，本模块**不猜**：
//! 由调用方用 [`ClosePref`] 明示，默认 [`ClosePref::PrevFirst`]（先平昨，
//! 因平今费通常不低于平昨），并在 [`FutTrade`] 里回显每笔的实际档别。

use crate::fut::{self, FutSpec};
use std::collections::HashMap;

/// 平仓时的批次优先顺序
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ClosePref {
    /// 先平**昨仓**（老仓）—— 缺省
    PrevFirst,
    /// 先平**今仓**（当日开的新仓）
    TodayFirst,
}

/// 一个开仓批次（同价同日的若干手）
#[derive(Debug, Clone, PartialEq)]
pub struct Lot {
    pub lots: i64,
    pub price: f64,
    pub trading_day: String,
}

/// 单一标的的持仓（同标的**只允许单向**；反向需先平后开）
#[derive(Debug, Clone, PartialEq)]
pub struct FutPos {
    pub symbol: String,
    /// `+1` 多 / `-1` 空
    pub dir: i32,
    /// 批次（**按开仓先后**，平仓按 [`ClosePref`] 消费）
    pub lots: Vec<Lot>,
    /// 规格快照（开仓时复制；改参数不影响已有持仓的收费口径）
    pub spec: FutSpec,
}

impl FutPos {
    pub fn total_lots(&self) -> i64 {
        self.lots.iter().map(|l| l.lots).sum()
    }

    /// 加权平均开仓价（报告用；**成本口径不用它** —— 用批次）
    pub fn avg_entry(&self) -> f64 {
        let n = self.total_lots();
        if n == 0 {
            return 0.0;
        }
        self.lots
            .iter()
            .map(|l| l.price * l.lots as f64)
            .sum::<f64>()
            / n as f64
    }

    /// 首个批次的交易日（报告用，**不用于分档**）
    pub fn first_day(&self) -> String {
        self.lots
            .first()
            .map(|l| l.trading_day.clone())
            .unwrap_or_default()
    }

    /// 某交易日的今仓手数
    pub fn lots_on(&self, day: &str) -> i64 {
        self.lots
            .iter()
            .filter(|l| l.trading_day == day)
            .map(|l| l.lots)
            .sum()
    }
}

/// 一笔成交（**逐笔可追溯**：档别、近似标记、盈亏都在这里）
#[derive(Debug, Clone, PartialEq)]
pub struct FutTrade {
    pub symbol: String,
    /// `open` / `add` / `reduce` / `close` / `liquidation`
    pub action: String,
    /// 成交后持仓方向（`+1/-1`；全平时沿用原方向）
    pub dir: i32,
    pub lots: i64,
    pub price: f64,
    pub fee: f64,
    /// 费用是否用了**近似档**（平今缺档退回平昨 ⇒ true）
    pub fee_approx: bool,
    /// 本笔是否走平今档（仅平仓类有意义）
    pub close_today: bool,
    /// 本笔已实现盈亏（开仓为 0）
    pub pnl: f64,
    pub trading_day: String,
}

/// 期货组合账本
#[derive(Debug, Clone)]
pub struct PfFut {
    /// 现金（**不被保证金扣减**：保证金是"占用"不是"支出"，见 `equity`）
    pub cash: f64,
    pub positions: HashMap<String, FutPos>,
    pub trades: Vec<FutTrade>,
    /// 累计手续费
    pub fees_paid: f64,
    /// 累计已实现盈亏（不含手续费）
    pub realized: f64,
    /// 平今缺档 ⇒ 近似计费的**笔数**（>0 时消费方必须记进 `unmodeled`）
    pub close_today_approx: usize,
}

impl PfFut {
    pub fn new(cash: f64) -> Self {
        PfFut {
            cash,
            positions: HashMap::new(),
            trades: Vec::new(),
            fees_paid: 0.0,
            realized: 0.0,
            close_today_approx: 0,
        }
    }

    /// 开仓（`dir = +1` 多 / `-1` 空）。同向且已有持仓 ⇒ 记为 `add`（追加批次）。
    ///
    /// 反向已持仓 ⇒ **拒绝**（返回 `Err`）—— 反手必须由调用方拆成"先平后开"两步，
    /// 这样两笔的费用/档别都能各自入账（加密域曾因"一步到位"的语义混淆吃过亏）。
    pub fn open(
        &mut self,
        symbol: &str,
        dir: i32,
        lots: i64,
        price: f64,
        spec: FutSpec,
        trading_day: &str,
    ) -> Result<f64, String> {
        if lots <= 0 {
            return Err(format!("{symbol}: 手数必须为正（得 {lots}）"));
        }
        if dir != 1 && dir != -1 {
            return Err(format!("{symbol}: 方向必须是 +1/-1（得 {dir}）"));
        }
        if !spec.is_valid() {
            return Err(format!(
                "{symbol}: 合约参数非法（乘数/tick/保证金率/手续费）"
            ));
        }
        if price <= 0.0 || !price.is_finite() {
            return Err(format!("{symbol}: 成交价非法（{price}）"));
        }
        let fee = fut::open_fee(price, lots, &spec);
        let action = match self.positions.get(symbol) {
            Some(p) if p.dir != dir => {
                return Err(format!(
                    "{symbol}: 已持{:?}仓，反向开仓须先平仓（拒绝，不静默反手）",
                    if p.dir > 0 { "多" } else { "空" }
                ));
            }
            Some(_) => "add",
            None => "open",
        };
        let pos = self.positions.entry(symbol.to_string()).or_insert(FutPos {
            symbol: symbol.to_string(),
            dir,
            lots: Vec::new(),
            spec,
        });
        pos.lots.push(Lot {
            lots,
            price,
            trading_day: trading_day.to_string(),
        });
        self.cash -= fee;
        self.fees_paid += fee;
        self.trades.push(FutTrade {
            symbol: symbol.to_string(),
            action: action.to_string(),
            dir,
            lots,
            price,
            fee,
            fee_approx: false,
            close_today: false,
            pnl: 0.0,
            trading_day: trading_day.to_string(),
        });
        Ok(fee)
    }

    /// 平仓（按 [`ClosePref`] 消费批次；**逐批次**判定平今/平昨并计费）。
    ///
    /// 返回 `(手续费合计, 已实现盈亏, 其中近似计费笔数)`。
    pub fn close(
        &mut self,
        symbol: &str,
        lots: i64,
        price: f64,
        trading_day: &str,
        pref: ClosePref,
    ) -> Result<(f64, f64, usize), String> {
        if lots <= 0 {
            return Err(format!("{symbol}: 平仓手数必须为正（得 {lots}）"));
        }
        let (dir, spec, available) = match self.positions.get(symbol) {
            None => return Err(format!("{symbol}: 无持仓，拒绝平仓")),
            Some(p) => (p.dir, p.spec, p.total_lots()),
        };
        if available < lots {
            return Err(format!("{symbol}: 平仓手数 {lots} 超过持仓 {available}"));
        }
        // ① 选批次顺序（不改动原顺序，只在本地构造消费计划）
        let mut idx: Vec<usize> = (0..self.positions[symbol].lots.len()).collect();
        match pref {
            ClosePref::PrevFirst => {
                idx.sort_by_key(|&i| (self.positions[symbol].lots[i].trading_day.clone(), i))
            }
            ClosePref::TodayFirst => {
                // 今仓优先：今天的排前面（同为今仓再按先进先出）
                let today = trading_day.to_string();
                idx.sort_by_key(|&i| {
                    let l = &self.positions[symbol].lots[i];
                    (l.trading_day != today, l.trading_day.clone(), i)
                })
            }
        }
        // ② 逐批次平（每批按"开仓日 == 当前日"判平今）
        let mut remain = lots;
        let mut fee_total = 0.0;
        let mut pnl_total = 0.0;
        let mut approx_n = 0usize;
        let mut planned: Vec<(usize, i64)> = Vec::new();
        for &i in &idx {
            if remain == 0 {
                break;
            }
            let take = remain.min(self.positions[symbol].lots[i].lots);
            remain -= take;
            planned.push((i, take));
        }
        for (i, take) in &planned {
            let lot = self.positions[symbol].lots[*i].clone();
            let is_today = fut::is_close_today(&lot.trading_day, trading_day);
            let (fee, approx) = fut::close_fee_detail(price, *take, &spec, is_today);
            let pnl = fut::realized(lot.price, price, *take, dir, spec.multiplier);
            fee_total += fee;
            pnl_total += pnl;
            if approx {
                approx_n += 1;
            }
            self.trades.push(FutTrade {
                symbol: symbol.to_string(),
                action: "close".to_string(),
                dir,
                lots: *take,
                price,
                fee,
                fee_approx: approx,
                close_today: is_today,
                pnl,
                trading_day: trading_day.to_string(),
            });
        }
        // ③ 应用扣减（倒序删，避免索引漂移）
        for (i, take) in planned.iter().rev() {
            let l = &mut self.positions.get_mut(symbol).unwrap().lots[*i];
            l.lots -= *take;
        }
        self.positions
            .get_mut(symbol)
            .unwrap()
            .lots
            .retain(|l| l.lots > 0);
        if self.positions[symbol].total_lots() == 0 {
            self.positions.remove(symbol);
        }
        self.cash += pnl_total - fee_total;
        self.fees_paid += fee_total;
        self.realized += pnl_total;
        self.close_today_approx += approx_n;
        Ok((fee_total, pnl_total, approx_n))
    }

    /// 全部持仓按 `marks` 强平（`action = "liquidation"`；**无视平仓顺序偏好**，先今后昨更接近实盘）
    pub fn liquidate_all(
        &mut self,
        marks: &HashMap<String, f64>,
        trading_day: &str,
    ) -> Result<(usize, f64), String> {
        let symbols: Vec<String> = self.positions.keys().cloned().collect();
        let mut n = 0usize;
        let mut fee_all = 0.0;
        for s in symbols {
            let price = match marks.get(&s) {
                Some(p) => *p,
                None => return Err(format!("{s}: 强平需要标记价，缺失 ⇒ 拒绝（不按 0 计）")),
            };
            let lots = self.positions[&s].total_lots();
            let before = self.trades.len();
            let (fee, _, _) = self.close(&s, lots, price, trading_day, ClosePref::TodayFirst)?;
            fee_all += fee;
            for t in self.trades[before..].iter_mut() {
                t.action = "liquidation".to_string();
            }
            n += 1;
        }
        Ok((n, fee_all))
    }

    /// 浮盈合计
    pub fn unrealized(&self, marks: &HashMap<String, f64>) -> f64 {
        self.positions
            .iter()
            .map(|(s, p)| {
                marks
                    .get(s)
                    .map(|m| {
                        fut::unrealized(p.avg_entry(), *m, p.total_lots(), p.dir, p.spec.multiplier)
                    })
                    .unwrap_or(0.0)
            })
            .sum()
    }

    /// 权益 = 现金 + 浮盈（**保证金不扣现金**：它是占用）
    pub fn equity(&self, marks: &HashMap<String, f64>) -> f64 {
        self.cash + self.unrealized(marks)
    }

    /// 持仓所需保证金（按 `marks` 重估，缺价 ⇒ 返回 `Err`（fail-closed，不按开仓价糊））
    pub fn margin_required(&self, marks: &HashMap<String, f64>) -> Result<f64, String> {
        let mut sum = 0.0;
        for (s, p) in self.positions.iter() {
            match marks.get(s) {
                Some(m) => sum += fut::margin_required(*m, p.total_lots(), &p.spec),
                None => return Err(format!("{s}: 缺标记价，无法计算保证金（拒绝按 0 计）")),
            }
        }
        Ok(sum)
    }

    /// 保证金不足（强平线）判定：权益 < 持仓所需保证金
    pub fn margin_call(&self, marks: &HashMap<String, f64>) -> Result<bool, String> {
        Ok(fut::is_margin_call(
            self.equity(marks),
            self.margin_required(marks)?,
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn spec_lot() -> FutSpec {
        // 类大商所：按手收费，平今与平昨同价（2 元/手），保证金 10%
        FutSpec::new(10.0, 1.0, 0.10, 2.0, 2.0, Some(2.0), fut::FeeMode::ByLot)
    }
    fn spec_today_free() -> FutSpec {
        // 类 PTA：平今 0、平昨 3 元/手
        FutSpec::new(5.0, 2.0, 0.07, 3.0, 3.0, Some(0.0), fut::FeeMode::ByLot)
    }
    fn spec_no_today() -> FutSpec {
        // 类螺纹（上期所）：**平今缺档**，按成交额万分之 1
        FutSpec::new(10.0, 1.0, 0.07, 1.0, 1.0, None, fut::FeeMode::ByAmountWan)
    }

    #[test]
    fn open_close_charges_today_tier_when_same_trading_day() {
        let mut pf = PfFut::new(100_000.0);
        pf.open("T1.X", 1, 2, 3000.0, spec_today_free(), "20261013")
            .unwrap();
        // 当日平：平今档 = 0
        let (fee, pnl, approx) = pf
            .close("T1.X", 2, 3100.0, "20261013", ClosePref::PrevFirst)
            .unwrap();
        assert_eq!(fee, 0.0, "平今档应免费");
        assert_eq!(approx, 0);
        assert!(
            (pnl - 1000.0).abs() < 1e-9,
            "5 吨/手 × 100 元 × 2 手 = 1000"
        );
        assert!(pf.positions.is_empty());
    }

    #[test]
    fn close_next_day_uses_prev_tier() {
        let mut pf = PfFut::new(100_000.0);
        pf.open("T1.X", 1, 1, 3000.0, spec_today_free(), "20261012")
            .unwrap();
        let (fee, _, _) = pf
            .close("T1.X", 1, 3000.0, "20261013", ClosePref::PrevFirst)
            .unwrap();
        assert!((fee - 3.0).abs() < 1e-9, "隔日平 ⇒ 平昨 3 元/手，得 {fee}");
    }

    #[test]
    fn mixed_batches_split_by_trading_day_not_first_open() {
        // 昨仓 1 手 + 今仓 1 手；今日平 1 手 ⇒ **默认先平昨**（3 元），不是平今（0 元）
        let mut pf = PfFut::new(100_000.0);
        pf.open("T1.X", 1, 1, 3000.0, spec_today_free(), "20261012")
            .unwrap();
        pf.open("T1.X", 1, 1, 3050.0, spec_today_free(), "20261013")
            .unwrap();
        let (fee, pnl, _) = pf
            .close("T1.X", 1, 3100.0, "20261013", ClosePref::PrevFirst)
            .unwrap();
        assert!((fee - 3.0).abs() < 1e-9, "先平昨 ⇒ 3 元，得 {fee}");
        assert!(
            (pnl - 500.0).abs() < 1e-9,
            "平的是 3000 那批 ⇒ (3100-3000)×5 = 500"
        );
        // 换成先平今 ⇒ 0 元，且平的是 3050 那批
        let (fee2, pnl2, _) = pf
            .close("T1.X", 1, 3100.0, "20261013", ClosePref::TodayFirst)
            .unwrap();
        assert_eq!(fee2, 0.0);
        assert!((pnl2 - 250.0).abs() < 1e-9);
        assert!(pf.positions.is_empty());
    }

    #[test]
    fn missing_today_tier_is_counted_for_unmodeled() {
        let mut pf = PfFut::new(100_000.0);
        pf.open("RB.X", 1, 1, 3095.0, spec_no_today(), "20261013")
            .unwrap();
        let (_, _, approx) = pf
            .close(
                "R B.X".replace(' ', "").as_str(),
                1,
                3095.0,
                "20261013",
                ClosePref::PrevFirst,
            )
            .unwrap();
        assert_eq!(approx, 1, "缺档必须计数（消费方要写 unmodeled）");
        assert_eq!(pf.close_today_approx, 1);
    }

    #[test]
    fn reverse_direction_is_rejected_not_silently_flipped() {
        let mut pf = PfFut::new(100_000.0);
        pf.open("T1.X", 1, 1, 3000.0, spec_lot(), "20261013")
            .unwrap();
        let e = pf.open("T1.X", -1, 1, 3000.0, spec_lot(), "20261013");
        assert!(e.is_err(), "反向开仓必须拒绝（反手=先平后开两步）");
    }

    #[test]
    fn short_side_pnl_and_equity() {
        let mut pf = PfFut::new(50_000.0);
        pf.open("T1.X", -1, 2, 3000.0, spec_lot(), "20261013")
            .unwrap();
        let mut marks = HashMap::new();
        marks.insert("T1.X".to_string(), 2900.0);
        // 空头跌 ⇒ 浮盈 (3000-2900)×10×2 = +2000
        assert!((pf.unrealized(&marks) - 2000.0).abs() < 1e-9);
        // 保证金 = 2900 × 10 × 2 × 10% = 5800
        assert!((pf.margin_required(&marks).unwrap() - 5800.0).abs() < 1e-9);
        // 权益 = 现金（扣了 4 元开仓费）+ 浮盈
        assert!((pf.equity(&marks) - (50_000.0 - 4.0 + 2000.0)).abs() < 1e-9);
        assert!(!pf.margin_call(&marks).unwrap());
    }

    #[test]
    fn margin_call_triggers_when_equity_below_required() {
        let mut pf = PfFut::new(3_000.0);
        // 1 手 @3000 × 10 × 10% = 3000 保证金 ⇒ 权益 3000-2 = 2998 < 3000 ⇒ 一开仓就已不足
        pf.open("T1.X", 1, 1, 3000.0, spec_lot(), "20261013")
            .unwrap();
        let mut marks = HashMap::new();
        marks.insert("T1.X".to_string(), 3000.0);
        assert!(
            pf.margin_call(&marks).unwrap(),
            "权益 < 持仓保证金 ⇒ 强平线"
        );
        // 标价缺失 ⇒ 拒绝（不按 0 计）
        let empty = HashMap::new();
        assert!(pf.margin_required(&empty).is_err());
        assert!(pf.liquidate_all(&empty, "20261013").is_err());
    }

    #[test]
    fn liquidation_closes_everything_and_marks_action() {
        let mut pf = PfFut::new(100_000.0);
        pf.open("A.X", 1, 1, 3000.0, spec_lot(), "20261013")
            .unwrap();
        pf.open("B.X", -1, 3, 2000.0, spec_lot(), "20261013")
            .unwrap();
        let mut marks = HashMap::new();
        marks.insert("A.X".to_string(), 2950.0);
        marks.insert("B.X".to_string(), 2050.0);
        let (n, fee) = pf.liquidate_all(&marks, "20261013").unwrap();
        assert_eq!(n, 2);
        assert!(fee > 0.0);
        assert!(pf.positions.is_empty());
        assert!(pf.trades.iter().all(|t| t.action != "open" || t.lots > 0));
        assert_eq!(
            pf.trades
                .iter()
                .filter(|t| t.action == "liquidation")
                .count(),
            2
        );
    }
}
