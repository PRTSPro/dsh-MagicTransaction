//! 加密永续**撮合引擎**（2026-10-02 新增，加密支持 阶段 3b）。
//!
//! 与 [`crate::engine`]（A 股）**并列**，不是它的分支：两者的成交约束、账本、时序
//! 都不同（见下表），塞进同一个函数只会让两边的改动互相牵制。
//! `engine.rs` 因此**一行未改** —— "不破坏 A 股" 是结构保证，不靠纪律。
//!
//! | 维度 | `engine.rs`（A 股） | 本模块（加密永续） |
//! |:--|:--|:--|
//! | 成交约束 | 停牌/涨跌停 → 拒单或顺延 ≤N | **无**（7×24，没有涨跌停也没有停牌） |
//! | 方向 | 只做多 | **多空双向**（决策语义见下） |
//! | 数量 | `i64` 整手（100 股） | `f64` 小数（6 位），按**保证金**下单 |
//! | 账本 | `sim_core::portfolio::Pf` | `sim_core::pf_crypto::PfCrypto` |
//! | 费用 | 佣金+印花税+过户费 | maker/taker |
//! | 资金费 | 无 | 每 8h 结算（00/08/16 UTC） |
//! | 强平 | 无 | 逐 bar 用**不利极值**判定，判定价=成交价 |
//! | 除权除息 | `ca.rs` 会计层 | **无此概念**（`sim_core::crypto::uses_adjustment()` 恒 false） |
//! | 年化 | 252 天（见 `sim_core::perf` 的调用方） | **365** 天 |
//!
//! ## 决策语义：**目标方向**协议（与本模块同批定稿）
//!
//! 复用既有 decisions 契约（`action ∈ {buy, sell}` + `qty`/`frac`），不新增列：
//!
//! ```text
//!   buy  = 目标「持多」：  无仓 → 开多      持多 → 加多      持空 → 平空（全部）
//!   sell = 目标「持空」：  无仓 → 开空      持空 → 加空      持多 → 平多（全部）
//! ```
//!
//! 对称、无歧义，且**反手只需一条决策**（`buy` 持空时先平空；要同时反手做多请发两条，
//! 或后续给协议加 `target` 字段 —— 那属于契约变更，须走 backtest-cli 的契约流程）。
//!
//! ⚠️ 这与 A 股的 `sell`（减多头）**语义不同**：拿到加密决策文件时别看错。
//!
//! ## 尺寸口径
//!
//! - `frac` 给了 → 投入 `可用现金 × frac` 作为**保证金**，仓位 = 保证金 × 杠杆 / 价格
//! - `qty` 给了 → 直接指定数量（整数；小数请用 `frac`）
//! - 都没给 → `cfg.size_fraction × 可用现金` 作为保证金
//!
//! ## 时序（每根 bar 的处理次序，与参考实现 `before_rebalance_bar` 同序）
//!
//! ```text
//!   ① 资金费结算（该 bar 落在 00/08/16 UTC 槽位时）
//!   ② 强平检查（用本 bar 的**不利极值**：多单 low / 空单 high）
//!   ③ 撮合成交（这一根是该决策的成交 bar 时）
//!   ④ UTC 日切换时记一条权益
//! ```

use std::collections::{BTreeMap, HashMap};

use serde_json::Value;
use sim_core::crypto as rules;
use sim_core::fmt::group_fixed;
use sim_core::pf_crypto::PfCrypto;

use crate::engine::FillMode;
use crate::input::{Bar, Decision, Store};

/// 加密回测配置（刻意与 A 股 `Cfg` 分开：字段语义不同，混用会误配）
#[derive(Debug, Clone)]
pub struct CryptoCfg {
    pub capital: f64,
    /// 缺省投入比例（占**可用现金**；作为保证金，非名义额）
    pub size_fraction: f64,
    pub fill_mode: FillMode,
    pub max_positions: usize,
    /// 默认杠杆（决策无覆盖时）
    pub leverage: f64,
    pub taker_rate: f64,
    pub maker_rate: f64,
    pub slippage: f64,
    /// 固定资金费率（per-8h 小数）—— 与参考实现的非严格模式同口径
    pub funding_rate: f64,
    /// 关掉资金费（做"只测价格"的对照实验用）
    pub funding_enabled: bool,
    /// 关掉强平（1x 无杠杆跑时强平本就不触发，此项用于诊断）
    pub liquidation_enabled: bool,
    pub emit_state: Option<String>,
}

impl Default for CryptoCfg {
    fn default() -> Self {
        CryptoCfg {
            capital: 1_000_000.0,
            size_fraction: 0.95,
            fill_mode: FillMode::NextOpen,
            max_positions: 0,
            leverage: 1.0,
            taker_rate: rules::TAKER_RATE,
            maker_rate: rules::MAKER_RATE,
            slippage: rules::SLIPPAGE,
            funding_rate: 0.0001,
            funding_enabled: true,
            liquidation_enabled: true,
            emit_state: None,
        }
    }
}

/// 一笔加密成交（`qty` 为 f64 —— 这是与 A 股 `Trade` 不可共用的根因）
#[derive(Debug, Clone)]
pub struct CryptoTrade {
    pub decision_time: String,
    pub symbol: String,
    pub time: String,
    pub date: String,
    /// open / increase / reduce / close / liquidation
    pub action: String,
    pub side: String,
    pub size: f64,
    pub price: f64,
    pub fee: f64,
    pub pnl: Option<f64>,
    pub note: String,
}

#[derive(Debug, Clone)]
pub struct CryptoReject {
    pub decision_time: String,
    pub symbol: String,
    pub side: String,
    pub reason: String,
}

#[derive(Debug)]
pub struct CryptoSummary {
    pub trades: Vec<CryptoTrade>,
    pub rejects: Vec<CryptoReject>,
    /// UTC 日级 [(date, 现金, 权益)]
    pub equity: Vec<(String, f64, f64)>,
    pub cash_final: f64,
    pub fees_total: f64,
    pub funding_paid: f64,
    pub realized_pnl: f64,
    pub liquidations: usize,
    pub marks: BTreeMap<String, f64>,
}

/// 一条决策的执行计划：决策下标 → 成交 bar 在**该标的 bars 内**的下标。
///
/// 用命名结构体而不是嵌套元组：初版写成 `(usize, Option<(usize, usize)>, Option<String>)`，
/// 里层那个 `(usize, usize)` 的第二个元素根本没用上 —— clippy 的 `type_complexity` 报得对，
/// 这种形状读代码的人根本看不出哪个是哪个。
struct Plan {
    /// `decisions` 里的下标
    di: usize,
    /// 成交 bar 在 `bars_mem[该标的]` 内的下标；`None` = 找不到（区间末端 / 无该标的行情）
    fill: Option<usize>,
    /// 放弃原因（仅在 `fill == None` 时有意义）
    giveup: Option<String>,
}

/// 一字不差的时间序比较（ISO 串；`2026-10-02 08:00:00` 与 `2026-10-02` 混排时
/// 短串排在长串之前 —— 与 A 股 `engine.rs` 的排序口径一致）
fn key_of(b: &Bar) -> &str {
    &b.time
}

fn date_of(b: &Bar) -> &str {
    &b.date
}

/// 加密回测主流程。
pub fn run(store: &Store, cfg: &CryptoCfg) -> Result<CryptoSummary, String> {
    let decisions = store.decisions()?;
    if decisions.is_empty() {
        return Err("rejected: 决策序列里没有 buy/sell 事件".into());
    }
    let bars_mem = store.load_bars_inmem(15_000_000)?;

    // ---------- 建立全局时间轴（所有决策涉及标的的 bar 合并） ----------
    // 加密的资金费与强平是**逐 bar** 的事，不能只看成交点附近 —— 必须走完整时间轴。
    let mut codes: Vec<&String> = bars_mem
        .iter()
        .filter(|(_, v)| !v.is_empty())
        .map(|(k, _)| k)
        .collect();
    codes.sort();
    let mut timeline: Vec<(String, String, usize, usize)> = Vec::new(); // (time, code, bar_idx, code_idx)
    for (ci, code) in codes.iter().enumerate() {
        for (bi, b) in bars_mem[*code].iter().enumerate() {
            timeline.push((key_of(b).to_string(), (*code).clone(), bi, ci));
        }
    }
    timeline.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    if timeline.is_empty() {
        return Err("rejected: bars 为空（决策涉及标的没有任何行情）".into());
    }

    // ---------- A 计划：决策 → 成交 bar（首个「严格晚于决策时刻」的 bar） ----------
    // 加密 7×24 无停牌/涨跌停 → 不存在约束判定，也没有"顺延"概念：找到即成交；
    // 找不到（决策晚于区间末）→ 拒单，显式说明。
    let mut plans: Vec<Plan> = Vec::new();
    for (di, d) in decisions.iter().enumerate() {
        let Some(bars) = bars_mem.get(&d.ts_code) else {
            plans.push(Plan {
                di,
                fill: None,
                giveup: Some("bars 里没有该标的".into()),
            });
            continue;
        };
        // 成交 bar = **该标的 bars 内**的下标（后面用 `bars_mem[code][idx]` 直接取；
        // 不走 timeline 反查，省一层可能对不上的映射）
        let hit = match cfg.fill_mode {
            // 决策 T → 下一根（严格晚于决策时刻；与 A 股 NextOpen 口径一致）
            FillMode::NextOpen | FillMode::NextClose => {
                bars.iter().position(|b| key_of(b) > d.time.as_str())
            }
            // 决策 T → 当根（决策时刻 ≤ bar 时刻的第一根）
            FillMode::Close => bars.iter().position(|b| key_of(b) >= d.time.as_str()),
        };
        match hit {
            Some(bi) => plans.push(Plan {
                di,
                fill: Some(bi),
                giveup: None,
            }),
            None => plans.push(Plan {
                di,
                fill: None,
                giveup: Some("决策后无可用 bar（区间末端）".into()),
            }),
        }
    }

    // 成交 bar 的具体引用（用标的内下标直接取，避免 timeline 反查）
    let fill_bar = |pi: usize| -> Option<&Bar> {
        let p = &plans[pi];
        let code = &decisions[p.di].ts_code;
        bars_mem.get(code).and_then(|v| v.get(p.fill?))
    };
    // 成交时刻（排序键）
    let fill_key = |pi: usize| -> String {
        fill_bar(pi)
            .map(|b| key_of(b).to_string())
            .unwrap_or_else(|| "\u{ffff}".to_string())
    };

    // ---------- B 排序：成交时刻升序 → 同刻 sell 先于 buy → 决策时刻 → prio → 标的 ----------
    let side_rank = |pi: usize| -> u8 {
        if decisions[plans[pi].di].action == "sell" {
            0
        } else {
            1
        }
    };
    let mut order: Vec<usize> = (0..plans.len()).collect();
    order.sort_by(|&x, &y| {
        fill_key(x)
            .cmp(&fill_key(y))
            .then_with(|| side_rank(x).cmp(&side_rank(y)))
            .then_with(|| {
                decisions[plans[x].di]
                    .time
                    .cmp(&decisions[plans[y].di].time)
            })
            .then_with(|| {
                decisions[plans[x].di]
                    .prio
                    .unwrap_or(f64::INFINITY)
                    .total_cmp(&decisions[plans[y].di].prio.unwrap_or(f64::INFINITY))
            })
            .then_with(|| {
                decisions[plans[x].di]
                    .ts_code
                    .cmp(&decisions[plans[y].di].ts_code)
            })
    });
    // 成交时刻 → 该刻要执行的计划序号（保持 B 序）
    let mut due: HashMap<String, Vec<usize>> = HashMap::new();
    for pi in order {
        if plans[pi].fill.is_some() {
            due.entry(fill_key(pi)).or_default().push(pi);
        }
    }

    // ---------- C 执行：单趟走时间轴 ----------
    let mut pf = PfCrypto::new(cfg.capital);
    pf.taker_rate = cfg.taker_rate;
    pf.maker_rate = cfg.maker_rate;
    pf.slippage = cfg.slippage;
    pf.leverage = cfg.leverage;

    let mut trades: Vec<CryptoTrade> = Vec::new();
    let mut rejects: Vec<CryptoReject> = Vec::new();
    let mut equity: Vec<(String, f64, f64)> = Vec::new();
    let mut marks: BTreeMap<String, f64> = BTreeMap::new();
    let mut funding_done: std::collections::HashSet<(String, String, u32)> =
        std::collections::HashSet::new();
    let mut liq_count = 0usize;
    let mut cur_date = String::new();
    // 被强平的标的**当根 bar 不得重开**（与参考实现 `_blocked_symbols` 同语义）
    let mut blocked: std::collections::HashSet<String> = std::collections::HashSet::new();

    // 决策缺失的（bars 里没这标的）直接记拒单
    for p in &plans {
        if p.fill.is_none() {
            let d = &decisions[p.di];
            rejects.push(CryptoReject {
                decision_time: d.time.clone(),
                symbol: d.ts_code.clone(),
                side: d.action.clone(),
                reason: p.giveup.clone().unwrap_or_else(|| "无成交".into()),
            });
        }
    }

    for (t, code, bi, _ci) in &timeline {
        let Some(bars) = bars_mem.get(code) else {
            continue;
        };
        let Some(bar) = bars.get(*bi) else { continue };
        let price_close = bar.close;
        marks.insert(code.clone(), price_close);
        blocked.clear(); // 新的一根 bar：解除上一根的强平封锁

        let hour: u32 = t.get(11..13).and_then(|h| h.parse().ok()).unwrap_or(99); // 日线 bar（无时分）→ 99，天然不落结算槽

        // ① 资金费（每个 (标的, UTC 日, 槽位) 只结算一次）
        if cfg.funding_enabled && rules::is_funding_hour(hour) {
            let day = &t[..10.min(t.len())];
            if funding_done.insert((code.clone(), day.to_string(), hour)) {
                let span = None; // 槽位路径：hour 已在结算点上 → settlements 由下方判定给出 1
                let n = rules::funding_settlements(span, hour, false);
                if n > 0 {
                    pf.apply_funding(code, price_close, cfg.funding_rate, n);
                }
            }
        }

        // ② 强平：用**不利极值**判定，且判定价 = 成交价
        if cfg.liquidation_enabled && pf.positions.contains_key(code) {
            let entry = pf.positions[code].entry_price;
            let dir = pf.positions[code].direction;
            let adverse = rules::liquidation_mark(
                Some(bar.high),
                Some(bar.low),
                Some(price_close),
                entry,
                dir,
            );
            if pf.check_liquidation(code, adverse)? {
                pf.liquidate(code, adverse, t);
                liq_count += 1;
                blocked.insert(code.clone());
                if let Some(tr) = pf.trades.last() {
                    trades.push(trade_from_value(tr, &bar.date, &bar.time));
                }
            }
        }

        // ③ 撮合（这一根是该刻的成交 bar）
        //
        // 🔴 **两个坑都在这里，改动前先读完**：
        //
        // ① **必须 `remove` 而不是 `get`**：`due` 按**时刻**索引，而同一时刻可能有多根
        //    bar（多标的）。用 `get` 会让"每个同刻 bar 都把整批决策再执行一遍"
        //    —— 首版即如此，`max_positions` 用例当场判红（期望 1 笔开仓、实得 2 笔）。
        //
        // ② **成交 bar 必须按「决策自己的标的」取，不能用循环变量 `bar`**：
        //    循环变量是"时间轴上此刻的那根 bar"，属于**别的**标的。首版直接用它，
        //    结果 ETHUSDT 的决策按 BTCUSDT 的价格成交（端到端实测：ETH 成交价
        //    83481 = BTC 的价位，ETH 当时才 2700）。单标的单测天然测不出来，
        //    是靠**真实双标的跑批**抓到的 —— 回归用例见
        //    `multi_symbol_fills_use_own_symbol_prices`。
        if let Some(list) = due.remove(t) {
            for pi in list {
                let d = &decisions[plans[pi].di];
                let Some(dbar) = plans[pi]
                    .fill
                    .and_then(|bi| bars_mem.get(&d.ts_code).and_then(|v| v.get(bi)))
                else {
                    rejects.push(CryptoReject {
                        decision_time: d.time.clone(),
                        symbol: d.ts_code.clone(),
                        side: d.action.clone(),
                        reason: "成交 bar 缺失（内部不一致）".into(),
                    });
                    continue;
                };
                if blocked.contains(&d.ts_code) {
                    rejects.push(CryptoReject {
                        decision_time: d.time.clone(),
                        symbol: d.ts_code.clone(),
                        side: d.action.clone(),
                        reason: "本根 bar 内该标的刚被强平，不得重开".into(),
                    });
                    continue;
                }
                match execute(&mut pf, d, dbar, cfg, &mut marks) {
                    Ok(tr) => {
                        trades.push(tr);
                        // ③b 成交后**立即复查强平**（对齐参考实现 `after_rebalance_bar`）：
                        // 开仓当根就出现不利插针时，只在成交前检查会漏掉 —— 那正是
                        // 高杠杆最容易被扫的形态（用例 `liquidation_fires_..._within_a_bar`）。
                        if cfg.liquidation_enabled && pf.positions.contains_key(&d.ts_code) {
                            let p = &pf.positions[&d.ts_code];
                            let (entry, dir) = (p.entry_price, p.direction);
                            let adverse = rules::liquidation_mark(
                                Some(dbar.high),
                                Some(dbar.low),
                                Some(dbar.close),
                                entry,
                                dir,
                            );
                            if pf.check_liquidation(&d.ts_code, adverse)? {
                                pf.liquidate(&d.ts_code, adverse, t);
                                liq_count += 1;
                                blocked.insert(d.ts_code.clone());
                                if let Some(ltr) = pf.trades.last() {
                                    trades.push(trade_from_value(ltr, &dbar.date, &dbar.time));
                                }
                            }
                        }
                    }
                    Err(reason) => rejects.push(CryptoReject {
                        decision_time: d.time.clone(),
                        symbol: d.ts_code.clone(),
                        side: d.action.clone(),
                        reason,
                    }),
                }
            }
        }

        // ④ UTC 日切 → 记一条权益
        let date = date_of(bar);
        if !cur_date.is_empty() && date != cur_date {
            equity.push((cur_date.clone(), pf.cash, pf.equity(&marks)));
        }
        if date != cur_date {
            cur_date = date.to_string();
        }
    }
    if !cur_date.is_empty() {
        equity.push((cur_date.clone(), pf.cash, pf.equity(&marks)));
    }

    // ⚠️ 显式拒绝而不是静默忽略：加密状态三件套（trades/positions/equity parquet）
    // 的列契约与 A 股不同（size 为 f64、有 direction），共用 `state.rs` 会产出
    // 一张"看着像 A 股、实则语义不同"的表。要做就单开一份契约，别混。
    if cfg.emit_state.is_some() {
        return Err(
            "bad_args: crypto 路径暂不支持 --emit-state（列契约不同：size 为小数且有 direction）\
             —— 加密状态导出待单开契约"
                .into(),
        );
    }

    Ok(CryptoSummary {
        trades,
        rejects,
        equity,
        cash_final: pf.cash,
        fees_total: pf.total_fees,
        funding_paid: pf.funding_paid,
        realized_pnl: pf.realized_pnl,
        liquidations: liq_count,
        marks,
    })
}

/// 把账本流水转成 CryptoTrade
///
/// ⚠️ **强平流水的 `action` 归一为 `"liquidation"`**：账本那边它走的是 `close` 路径，
/// 只带一个 `liquidation: true` 标记。若原样透传 `action="close"`，消费侧（报告、
/// 统计、"本次回测有没有被强平过"的判读）就得先去翻标记位 —— 首版即如此，
/// 单测按 `action == "liquidation"` 找流水直接找不到。归一在**这一处**做，只做一次。
fn trade_from_value(v: &Value, date: &str, time: &str) -> CryptoTrade {
    let g = |k: &str| v.get(k).and_then(Value::as_f64).unwrap_or(0.0);
    let s = |k: &str| {
        v.get(k)
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string()
    };
    let is_liq = v.get("liquidation").is_some();
    CryptoTrade {
        decision_time: String::new(),
        symbol: s("symbol"),
        time: time.to_string(),
        date: date.to_string(),
        action: if is_liq {
            "liquidation".to_string()
        } else {
            s("action")
        },
        side: s("side"),
        size: g("size"),
        price: g("price"),
        fee: g("fee"),
        pnl: v.get("pnl").and_then(Value::as_f64),
        note: if is_liq {
            "强平".into()
        } else {
            String::new()
        },
    }
}

/// 单条决策的执行（目标方向协议）
fn execute(
    pf: &mut PfCrypto,
    d: &Decision,
    bar: &Bar,
    cfg: &CryptoCfg,
    marks: &mut BTreeMap<String, f64>,
) -> Result<CryptoTrade, String> {
    let code = d.ts_code.as_str();
    // 撮合视图价（`exec_*` = 有 raw 列用 raw，否则回退信号价）—— 加密无复权，
    // 两者本应相同；走 `exec_*` 是为了让"误喂了一份带 raw 列的 A 股式快照"也不会混价。
    let price = match cfg.fill_mode {
        FillMode::NextClose => bar.exec_close(),
        _ => bar.exec_open(),
    };
    marks.insert(code.to_string(), bar.close);
    let want_long = d.action == "buy";
    let held = pf.positions.get(code).cloned();

    // --- 反向持仓 → 平掉（目标方向协议）---
    if let Some(p) = &held
        && (p.direction > 0) != want_long
    {
        let tr = pf.close(code, price, None, &bar.time)?;
        return Ok(trade_from_value(&tr, &bar.date, &bar.time));
    }

    // --- 同向或空仓 → 开/加 ---
    let direction: i32 = if want_long { 1 } else { -1 };
    let lev = cfg.leverage;
    // 尺寸：frac = 现金比例（作为保证金）；qty = 直接数量；缺省 = size_fraction
    let (margin_budget, explicit_qty) = match (d.frac, d.qty) {
        (Some(f), _) => {
            if !(0.0 < f && f <= 1.0) {
                return Err(format!("frac 非法（须在 (0,1]，实际 {f}）"));
            }
            (pf.cash * f, None)
        }
        (None, Some(n)) => {
            if n <= 0 {
                return Err(format!("qty 非法（须为正整数，实际 {n}）"));
            }
            (0.0, Some(n as f64))
        }
        (None, None) => (pf.cash * cfg.size_fraction, None),
    };
    if let Some(n) = explicit_qty {
        let tr = pf.open(code, direction, price, n, &bar.time, Some(lev))?;
        return Ok(trade_from_value(&tr, &bar.date, &bar.time));
    }
    // 仓位上限：加仓不占新槽（与 A 股同语义）
    if cfg.max_positions > 0 && held.is_none() && pf.positions.len() >= cfg.max_positions {
        return Err(format!("仓位已满（max-positions={}）", cfg.max_positions));
    }
    // 保证金 → 数量：size = margin × leverage / price
    let size = if price > 0.0 {
        margin_budget * lev / price
    } else {
        0.0
    };
    let size = rules::round_size(size);
    if !(size.is_finite() && size > 0.0) {
        return Err(format!(
            "资金不足：可用 {} × {} 不足最小下单量（价格 {}）",
            group_fixed(pf.cash, 2),
            d.frac.unwrap_or(cfg.size_fraction),
            price
        ));
    }
    let tr = pf.open(code, direction, price, size, &bar.time, Some(lev))?;
    Ok(trade_from_value(&tr, &bar.date, &bar.time))
}

/// 加密绩效年化因子（365 天；A 股是 252 —— 两者不可混用）
pub fn bars_per_year() -> u32 {
    rules::BARS_PER_YEAR
}

#[cfg(test)]
mod tests {
    use super::*;
    use duckdb::Connection;
    use sim_core::fmt::round_n;

    /// 每个元素是**一行的列值**（如 `'BTCUSDT','2026-10-01 00:00:00',100.0,…`），
    /// 这里逐行加括号拼成 SQL 的 `VALUES (…),(…)` —— 少了括号就是 `VALUES 'a','b'`
    /// 的语法错（首版即如此，被 fixture 的 panic 当场挡下）。
    fn rows(v: &[&str]) -> String {
        v.iter()
            .map(|r| format!("({r})"))
            .collect::<Vec<_>>()
            .join(",")
    }

    /// 造 bars/decisions 两个 parquet（列名与 A 股 fixture 一致；加密侧只用
    /// ts_code/time/open/high/low/close，vol/amount 给 0 占位）
    fn fixture(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String) {
        let dir = std::env::temp_dir().join(format!(
            "adata_crypto_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let bars = dir.join("bars.parquet");
        let dec = dir.join("decisions.parquet");
        let con = Connection::open_in_memory().unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.to_string_lossy().replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (
            bars.to_string_lossy().to_string(),
            dec.to_string_lossy().to_string(),
        )
    }

    fn cfg() -> CryptoCfg {
        CryptoCfg {
            capital: 100_000.0,
            size_fraction: 0.5,
            fill_mode: FillMode::NextOpen,
            max_positions: 0,
            leverage: 1.0,
            taker_rate: 0.0005,
            maker_rate: 0.0002,
            slippage: 0.0,
            funding_rate: 0.0, // 默认关掉资金费，让价格/费用口径单独可验
            funding_enabled: false,
            liquidation_enabled: true,
            emit_state: None,
        }
    }

    #[test]
    fn long_open_then_close_matches_hand_calc() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',101.0,112.0,100.0,111.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',111.0,113.0,109.0,110.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            "'BTCUSDT','2026-10-01 00:01:00','sell'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");

        assert_eq!(s.trades.len(), 2, "开+平两笔: {:?}", s.rejects);
        assert!(s.rejects.is_empty(), "{:?}", s.rejects);
        // 决策 00:00 → 成交下一根 00:01 **开盘 101**（不是 100 —— 首版按 100 算 size，
        // 断言当场判红）；保证金 = 100000×0.5 = 50000 → size = 50000×1/101
        let open = &s.trades[0];
        assert_eq!(open.action, "open");
        assert_eq!(open.time, "2026-10-01 00:01:00");
        // 断言容差必须与**账本落账精度**一致：CryptoTrade 的 size 落 6 位、
        // fee/pnl 落 4 位（`trade_from_value` 读的就是那个已舍入的值）。
        // 用 1e-9 去比一个 4 位小数的量，必然假红（首版即如此）。
        let size = round_n(50_000.0 / 101.0, 6);
        assert!(
            (open.size - size).abs() < 1e-6,
            "size={} 期望 {size}",
            open.size
        );
        assert!(
            (open.fee - round_n(size * 101.0 * 0.0005, 4)).abs() < 1e-6,
            "taker 开仓费：{}",
            open.fee
        );
        // 决策 00:01 → 成交 00:02 开盘 111
        let close = &s.trades[1];
        assert_eq!(close.action, "close");
        assert!((close.price - 111.0).abs() < 1e-9);
        assert!(
            (close.pnl.unwrap() - round_n(size * 10.0, 4)).abs() < 1e-6,
            "size×(111−101)={}",
            close.pnl.unwrap()
        );
    }

    #[test]
    fn sell_without_position_opens_a_short() {
        // 目标方向协议的关键差异：sell 在空仓时 = 开空（A 股会拒单）
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,89.0,90.0,0,0",
            "'BTCUSDT','2026-10-01 00:02:00',90.0,91.0,89.0,90.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','sell'",
            "'BTCUSDT','2026-10-01 00:01:00','buy'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        assert_eq!(s.trades[0].action, "open");
        assert_eq!(s.trades[0].side, "sell", "开空记 sell");
        // 空头在 90 平仓 → 赚 500×10 = 5000
        assert!((s.trades[1].pnl.unwrap() - 5_000.0).abs() < 1e-6);
    }

    #[test]
    fn funding_is_charged_at_three_slots_a_day() {
        // 00:00 / 08:00 / 16:00 各一次；同一天内同一槽位不重复
        let bars = [
            "'BTCUSDT','2026-10-01 07:59:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 08:01:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 09:00:00',100.0,100.0,100.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 16:00:00',100.0,100.0,100.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 07:58:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.funding_enabled = true;
        c.funding_rate = 0.0001;
        c.size_fraction = 0.5;
        c.leverage = 1.0;
        let s = run(&store, &c).expect("run");
        // 保证金 50000 @100 → size 500；两次结算（08:00、16:00）各 500×100×0.0001 = 5
        assert!(
            (s.funding_paid - 10.0).abs() < 1e-9,
            "funding_paid={}",
            s.funding_paid
        );
    }

    #[test]
    fn leverage_multiplies_size_but_not_margin() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 10.0;
        let s = run(&store, &c).expect("run");
        // 保证金 50000、10x → 名义额 500000 → size 5000
        assert!(
            (s.trades[0].size - 5_000.0).abs() < 1e-9,
            "size={}",
            s.trades[0].size
        );
    }

    #[test]
    fn liquidation_fires_on_adverse_extreme_within_a_bar() {
        // 10x 多单 100 开仓；强平线 ≈ 100×(1−1/10)/(1−0.004) ≈ 90.36
        // → 该根 low = 89 必触发（首版写 91，落在强平线之上，断言当场判红）
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,89.0,95.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 10.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.liquidations, 1, "应强平 1 次：trades={:?}", s.trades);
        let liq = s.trades.iter().find(|t| t.action == "liquidation");
        assert!(liq.is_some(), "应有一条 liquidation 流水");
        assert!(
            (liq.unwrap().price - 89.0).abs() < 1e-9,
            "判定价=成交价=不利极值"
        );
        assert!(s.cash_final < 100_000.0);
    }

    #[test]
    fn same_bar_adverse_wick_is_checked_after_the_fill_too() {
        // 成交**之前**没有持仓，故"只查一次"会漏掉开仓当根的插针 ——
        // 而这正是高杠杆最常被扫的形态。本用例钉住"成交后复查"这一步。
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            // 开仓成交在这根的**开盘**（100.0）；同一根的低点 89 越过强平线
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,89.0,95.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.leverage = 10.0;
        let s = run(&store, &c).expect("run");
        assert_eq!(
            s.trades.iter().filter(|t| t.action == "open").count(),
            1,
            "先开仓"
        );
        assert_eq!(s.liquidations, 1, "同一根 bar 内应被强平：{:?}", s.trades);
    }

    #[test]
    fn one_x_long_never_liquidates() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,100.0,10.0,10.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run"); // leverage = 1
        assert_eq!(s.liquidations, 0, "1x 多单跌 90% 不豁免强平是错的");
    }

    #[test]
    fn max_positions_blocks_new_symbols_but_not_adds() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
            "'ETHUSDT','2026-10-01 00:00:00',50.0,51.0,49.0,50.0,0,0",
            "'ETHUSDT','2026-10-01 00:01:00',50.0,51.0,49.0,50.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            "'ETHUSDT','2026-10-01 00:00:00','buy'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        c.max_positions = 1;
        let s = run(&store, &c).expect("run");
        assert_eq!(s.trades.len(), 1, "只应开 1 个槽");
        assert!(
            s.rejects.iter().any(|r| r.reason.contains("仓位已满")),
            "{:?}",
            s.rejects
        );
    }

    #[test]
    fn equity_series_is_daily_and_ends_with_final_state() {
        let bars = [
            "'BTCUSDT','2026-10-01 23:59:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-02 00:01:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-03 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 23:58:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        let dates: Vec<&str> = s.equity.iter().map(|(d, _, _)| d.as_str()).collect();
        assert!(dates.contains(&"2026-10-01"), "{dates:?}");
        assert!(dates.contains(&"2026-10-02"), "{dates:?}");
        assert_eq!(dates.last(), Some(&"2026-10-03"), "末条应为区间末日");
    }

    #[test]
    fn open_rejects_and_changes_nothing_when_margin_insufficient() {
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',100.0,101.0,99.0,100.0,0,0",
        ];
        let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let mut c = cfg();
        // 加密允许**小数仓位**，所以"钱少"本身不构成拒单 —— 真正的边界是
        // **取整到 6 位后为 0**（margin×lev/price < 0.5e-6）。这里用它来验 fail-closed。
        c.capital = 1e-6;
        let s = run(&store, &c).expect("run");
        assert!(s.trades.is_empty(), "{:?}", s.trades);
        assert!(
            s.rejects
                .iter()
                .any(|r| r.reason.contains("不足最小下单量")),
            "应显式拒单并说明原因：{:?}",
            s.rejects
        );
        assert!((s.cash_final - 1e-6).abs() < 1e-18, "失败不得动现金");
    }

    #[test]
    fn decision_beyond_last_bar_is_rejected_explicitly() {
        let bars = ["'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0"];
        let dec = ["'BTCUSDT','2026-10-01 01:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert!(s.trades.is_empty());
        assert!(
            s.rejects[0].reason.contains("区间末端"),
            "{}",
            s.rejects[0].reason
        );
    }

    #[test]
    fn decisions_for_symbols_without_bars_fail_fast_not_silently() {
        // 决策全落在没有行情的标的上 → **没有可跑的东西**，应显式报错而不是
        // 产出一份"0 成交、权益一条直线"的空报告（后者看着像"策略没信号"，会误导）。
        let bars = ["'BTCUSDT','2026-10-01 00:00:00',100.0,101.0,99.0,100.0,0,0"];
        let dec = ["'ETHUSDT','2026-10-01 00:00:00','buy'"];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let e = run(&store, &cfg()).expect_err("应报错");
        assert!(
            e.contains("没有任何行情") || e.contains("没有 buy/sell"),
            "错误文案要能解释清楚：{e}"
        );
    }

    #[test]
    fn multi_symbol_fills_use_own_symbol_prices() {
        // 🔴 回归用例（2026-10-02 真实跑批抓到）：同一时刻时间轴上有两根 bar 时，
        // 撮合必须用**决策自己标的**的那根，而不是"循环到的那根"。
        // 首版用错了，ETHUSDT 按 BTCUSDT 的价格成交（端到端实测 ETH 成交价 83481 = BTC 价位）。
        // 两个标的价位刻意差 100 倍：串价一眼可见。
        let bars = [
            "'BTCUSDT','2026-10-01 00:00:00',80000.0,80100.0,79900.0,80000.0,0,0",
            "'BTCUSDT','2026-10-01 00:01:00',80000.0,80100.0,79900.0,80000.0,0,0",
            "'ETHUSDT','2026-10-01 00:00:00',800.0,801.0,799.0,800.0,0,0",
            "'ETHUSDT','2026-10-01 00:01:00',800.0,801.0,799.0,800.0,0,0",
        ];
        let dec = [
            "'BTCUSDT','2026-10-01 00:00:00','buy'",
            "'ETHUSDT','2026-10-01 00:00:00','buy'",
        ];
        let (b, d) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, &cfg()).expect("run");
        assert_eq!(s.trades.len(), 2, "{:?}", s.rejects);
        for t in &s.trades {
            match t.symbol.as_str() {
                "BTCUSDT" => assert!(
                    (t.price - 80_000.0).abs() < 1e-6,
                    "BTC 成交价应为 80000，实得 {}",
                    t.price
                ),
                "ETHUSDT" => assert!(
                    (t.price - 800.0).abs() < 1e-6,
                    "ETH 成交价应为 800（不是 BTC 的 80000！），实得 {}",
                    t.price
                ),
                other => panic!("未知标的 {other}"),
            }
        }
        // 数量按**各自的价格**自洽：名义额 = size×price 应落在自己的保证金预算内。
        // ⚠️ `size_fraction` 是「**当时可用现金**」的比例，不是初始资金的比例 ——
        // 多标的共用同一现金池，BTC 先开仓后 ETH 的可用现金已减少（与 A 股引擎同语义）。
        // 首版这里断言"ETH/BTC 数量比 = 100"，就是漏了这一层，断言当场判红。
        for t in &s.trades {
            let notional = t.size * t.price;
            assert!(
                notional > 0.0 && notional <= 50_000.0 + 1e-6,
                "{} 名义额 {notional} 不应超过自己的保证金预算 50000",
                t.symbol
            );
        }
        let btc = s.trades.iter().find(|t| t.symbol == "BTCUSDT").unwrap();
        let eth = s.trades.iter().find(|t| t.symbol == "ETHUSDT").unwrap();
        assert!(
            (btc.size - 50_000.0 / 80_000.0).abs() < 1e-6,
            "BTC size={} 应为 50000/80000=0.625（现金池满额）",
            btc.size
        );
        // ETH 在 BTC 之后成交 → 可用现金只剩约一半 → 名义额约 25000
        assert!(
            (eth.size * eth.price - 24_987.5).abs() < 1.0,
            "ETH 名义额={} 应约 24987.5（现金池已被 BTC 用掉一半）",
            eth.size * eth.price
        );
    }

    #[test]
    fn annualization_is_365() {
        assert_eq!(bars_per_year(), 365, "加密 365 天，A 股 252 —— 不可混用");
    }
}
