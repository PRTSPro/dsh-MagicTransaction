//! 交易引擎写侧 —— 对齐 session.py 的 next/buy/buy_amount/sell/finish/replay
//! （含 _require_active / _require_clock / _check_tradable / _mark / _flush_pf / _result）。
//!
//! 错误前缀约定（统一经 Fail: From<String> 分派）：
//! finished:/not_started:/rejected:/bad_args:/conflict:/error: -> SimError 族(1)；
//! ValueError:/TypeError: -> 兜底 internal(3) 且保留类型名前缀（对齐 cli.main 的 f"{type}: {e}"）。
use serde_json::{Value, json};

use crate::market::{self, Bar, Market};
use crate::session::{self, round_n};
use crate::timefmt::now_iso_seconds;
use sim_core::rules;

pub struct Engine {
    pub name: String,
    pub config: Value,
    pub state: Value,
    pub base_rev: i64,
}

impl Engine {
    /// 对齐 pick(): name 缺省取当前会话 -> load -> check_rev（写命令的 --if-rev 生效）
    pub fn load(name: &str, expect_rev: Option<&str>) -> Result<Engine, String> {
        let file = session::open_file(name)?;
        let config = file
            .get("config")
            .cloned()
            .ok_or_else(|| "KeyError: config".to_string())?;
        let mut state = file
            .get("state")
            .cloned()
            .ok_or_else(|| "KeyError: state".to_string())?;
        if let Some(want) = expect_rev.filter(|w| !w.is_empty())
            && let Err((code, msg)) = session::check_rev(&file, Some(want), name)
        {
            return Err(format!("{code}: {msg}"));
        }
        let base_rev = state.get("rev").and_then(Value::as_i64).unwrap_or(0);
        // check_rev 吃整个 file；state 已克隆 —— 后续操作只碰 self.state
        let _ = &mut state;
        Ok(Engine {
            name: name.to_string(),
            config,
            state,
            base_rev,
        })
    }

    /// status_of 需要整个会话文件视图（只读 config/state/name）
    fn file_view(&self) -> Value {
        json!({
            "name": self.name,
            "config": self.config,
            "state": self.state,
        })
    }

    pub fn status(&self, mkt: &Market) -> Result<Value, String> {
        session::status_of(&self.name, &self.file_view(), mkt)
    }

    fn attempt(&self) -> i64 {
        self.state
            .get("attempt")
            .and_then(Value::as_i64)
            .unwrap_or(0)
    }

    pub fn code(&self) -> Result<&str, String> {
        self.config
            .get("code")
            .and_then(Value::as_str)
            .ok_or_else(|| "KeyError: code".to_string())
    }

    pub fn freq(&self) -> Result<&str, String> {
        self.config
            .get("freq")
            .and_then(Value::as_str)
            .ok_or_else(|| "KeyError: freq".to_string())
    }

    fn capital(&self) -> Result<f64, String> {
        self.config
            .get("capital")
            .and_then(Value::as_f64)
            .ok_or_else(|| "KeyError: capital".to_string())
    }

    fn clock(&self) -> Option<String> {
        self.state
            .get("clock")
            .and_then(Value::as_str)
            .map(str::to_string)
    }

    fn finished(&self) -> bool {
        session::finished_of(&self.state, self.attempt())
    }

    /// 对齐 _require_active：本尝试已结算即拒（finish 终态锁）
    fn require_active(&self) -> Result<(), String> {
        if self.finished() {
            return Err(format!(
                "finished: 第 {} 次尝试已结算（replay 可同行情重练，report 可看对比）",
                self.attempt()
            ));
        }
        Ok(())
    }

    /// 对齐 _require_clock + bar_at：未揭示时钟拒；否则取当根
    fn require_clock(&self, mkt: &Market) -> Result<Bar, String> {
        let Some(c) = self.clock() else {
            return Err("not_started: 尚未开始：先 next 揭示第一根 K 线".into());
        };
        let code = self.code()?;
        let freq = self.freq()?;
        mkt.bar_at(code, freq, &c)?
            .ok_or_else(|| "error: 当根 K 线缺失（时钟指向的行情不存在）".to_string())
    }

    /// 对齐 _check_tradable + block_reason：停牌/涨跌停封板按方向拒单
    fn check_tradable(&self, bar: &Bar, side: &str, mkt: &Market) -> Result<(), String> {
        let code = self.code()?;
        let (_name, market) = mkt.info(code);
        let prev = mkt.prev_close(code, &bar.time);
        let rules_obj = self
            .config
            .get("rules")
            .ok_or_else(|| "KeyError: rules".to_string())?;
        let tol = rules_obj
            .get("limit_tol")
            .and_then(Value::as_f64)
            .unwrap_or(rules::LIMIT_TOL);
        let zero_vol = rules_obj
            .get("zero_vol")
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let limit_on = rules_obj
            .get("limit")
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let limit = rules::limit_pct(code, market.as_deref());
        let mut flags = rules::bar_flags(bar.vol, bar.close, prev, limit, tol);
        if !zero_vol {
            flags.retain(|f| *f != "停牌");
        }
        if !limit_on {
            flags.retain(|f| *f != "涨停" && *f != "跌停");
        }
        if let Some(reason) = rules::block_reason(side, &flags) {
            return Err(format!(
                "rejected: {} {reason}",
                market::py_iso_time(&bar.time)
            ));
        }
        Ok(())
    }

    /// 对齐 _flush_pf：state.portfolio = pf.snapshot()
    fn flush_pf(&mut self) -> Result<(), String> {
        let capital = self.capital()?;
        let fees = self.config.get("fees");
        let pf = session::pf_of(&self.state, capital, fees)?;
        self.state["portfolio"] = pf.snapshot();
        Ok(())
    }

    /// 对齐 _mark：权益曲线按日覆盖/追加、last_close 落 state
    fn mark(&mut self, close: f64, at: &str) -> Result<(), String> {
        let capital = self.capital()?;
        let code = self.code()?.to_string();
        let fees = self.config.get("fees");
        let pf = session::pf_of(&self.state, capital, fees)?;
        let eq = pf.equity(&code, close);
        let iso = market::py_iso_time(at);
        let mut curve = self
            .state
            .get("equity_curve")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let same_day = curve
            .last()
            .and_then(|p| p.get(0))
            .and_then(Value::as_str)
            .map(|t| t == iso)
            .unwrap_or(false);
        if same_day {
            if let Some(last) = curve.last_mut()
                && let Some(arr) = last.as_array_mut()
            {
                arr[1] = json!(round_n(eq, 2));
            }
        } else {
            curve.push(json!([iso, round_n(eq, 2)]));
        }
        self.state["equity_curve"] = Value::Array(curve);
        self.state["last_close"] = json!(close);
        Ok(())
    }

    /// 已揭示窗口内最近 limit 根（asof=时钟防前视；对齐 Session.recent_bars）
    pub fn recent_bars(&self, limit: usize, mkt: &Market) -> Result<Vec<Value>, String> {
        let Some(clock) = self.state.get("clock").and_then(Value::as_str) else {
            return Ok(vec![]);
        };
        let code = self.code()?;
        let freq = self.freq()?;
        let start = self
            .config
            .get("start")
            .and_then(Value::as_str)
            .unwrap_or("");
        mkt.bars_full(code, freq, clock, start, limit)
    }
    /// 对齐 Session.bar_flags：单根 K 线的约束标签（停牌/涨跌停）—— 人读视图用
    pub fn flags_for(&self, b: &Value, mkt: &Market) -> Vec<String> {
        let Ok(code) = self.code() else { return vec![] };
        let (_name, market) = mkt.info(code);
        let time = b.get("time").and_then(Value::as_str).unwrap_or("");
        let prev = mkt.prev_close(code, time);
        let tol = self
            .config
            .get("rules")
            .and_then(|r| r.get("limit_tol"))
            .and_then(Value::as_f64)
            .unwrap_or(rules::LIMIT_TOL);
        let limit = rules::limit_pct(code, market.as_deref());
        rules::bar_flags(
            b.get("vol").and_then(Value::as_i64),
            b.get("close").and_then(Value::as_f64),
            prev,
            limit,
            tol,
        )
        .into_iter()
        .map(str::to_string)
        .collect()
    }

    /// 落盘（CAS：基线 = load 时 rev；save 后基线跟进 —— 对齐 Python _base_rev）
    pub fn commit(&mut self) -> Result<i64, String> {
        let rev = session::save_session(
            &self.name,
            &self.config,
            &mut self.state,
            Some(self.base_rev),
        )?;
        self.base_rev = rev;
        Ok(rev)
    }

    // ---------- 引擎命令 ----------

    /// 对齐 Session.next：逐根揭示 next_bar，推进时钟/首收盘/权益曲线，最后落盘
    pub fn next(&mut self, n: i64, mkt: &Market) -> Result<Vec<Value>, String> {
        self.require_active()?;
        let code = self.code()?.to_string();
        let freq = self.freq()?.to_string();
        let start = self
            .config
            .get("start")
            .and_then(Value::as_str)
            .ok_or("KeyError: start")?
            .to_string();
        let end = self
            .config
            .get("end")
            .and_then(Value::as_str)
            .ok_or("KeyError: end")?
            .to_string();
        let mut out: Vec<Value> = Vec::new();
        for _ in 0..n {
            let after = self.clock();
            let bar = mkt.next_bar(&code, &freq, after.as_deref(), &start, &end)?;
            let Some(bar) = bar else { break };
            let close = bar.close.ok_or_else(|| {
                "TypeError: K 线 close 为 NULL（占位日）——对齐 Python 侧同场景异常".to_string()
            })?;
            self.state["clock"] = json!(market::py_iso_time(&bar.time));
            let revealed = self
                .state
                .get("revealed")
                .and_then(Value::as_i64)
                .unwrap_or(0);
            self.state["revealed"] = json!(revealed + 1);
            if self.state.get("first_close").is_none_or(Value::is_null) {
                self.state["first_close"] = json!(close);
            }
            self.mark(close, &bar.time)?;
            out.push(bar.to_json());
        }
        if !out.is_empty() {
            // 未推进到新 K 线：状态未变，不写盘（避 rev 空转）—— 对齐 Python
            self.flush_pf()?;
            self.commit()?;
        }
        Ok(out)
    }

    /// 对齐 Session.buy：约束校验 -> 资金模型买入 -> 标记 -> 落盘
    pub fn buy(&mut self, qty: i64, note: &str, mkt: &Market) -> Result<Value, String> {
        self.require_active()?;
        let bar = self.require_clock(mkt)?;
        self.check_tradable(&bar, "buy", mkt)?;
        let close = bar
            .close
            .ok_or_else(|| "error: 当根 close 缺失".to_string())?;
        let code = self.code()?.to_string();
        let capital = self.capital()?;
        let fees = self.config.get("fees");
        let mut pf = session::pf_of(&self.state, capital, fees)?;
        let tr = pf.buy(&code, close, qty, &bar.time, note)?;
        // 先 flush 再 mark：mark() 从 state 重建 pf，必须读到**已更新**的 cash/qty
        //（对齐 Python _pf() 缓存同一对象 —— _mark 见到改后持仓；顺序颠倒会让
        // equity_curve 末值停在交易前，final/mdd/tr/excess 全部连带偏移）
        self.state["portfolio"] = pf.snapshot();
        self.mark(close, &bar.time)?;
        self.commit()?;
        Ok(tr)
    }

    /// 对齐 Session.buy_amount：按现价折算整手数量后走 buy
    pub fn buy_amount(&mut self, amount: f64, note: &str, mkt: &Market) -> Result<Value, String> {
        self.require_active()?;
        let bar = self.require_clock(mkt)?;
        self.check_tradable(&bar, "buy", mkt)?;
        let close = bar
            .close
            .ok_or_else(|| "error: 当根 close 缺失".to_string())?;
        let fees = self.config.get("fees");
        let slip = fees
            .and_then(|f| f.get("slippage_bp"))
            .and_then(Value::as_f64)
            .unwrap_or(session::defaults::SLIPPAGE_BP);
        let lot = fees
            .and_then(|f| f.get("lot"))
            .and_then(Value::as_i64)
            .unwrap_or(session::defaults::LOT);
        let eff = close * (1.0 + slip / 10000.0);
        let qty = ((amount / eff / lot as f64) as i64) * lot;
        if qty <= 0 {
            return Err(format!(
                "rejected: 金额 {} 不足以买入 1 手（现价约 {}）",
                crate::render::group_fixed(amount, 0),
                crate::render::group_fixed(eff, 2)
            ));
        }
        self.do_buy(qty, note, mkt)
    }

    /// buy 主体（buy_amount 复用；已由调用方完成约束校验时跳过重复校验）
    fn do_buy(&mut self, qty: i64, note: &str, mkt: &Market) -> Result<Value, String> {
        let bar = self.require_clock(mkt)?;
        let close = bar
            .close
            .ok_or_else(|| "error: 当根 close 缺失".to_string())?;
        let code = self.code()?.to_string();
        let capital = self.capital()?;
        let fees = self.config.get("fees");
        let mut pf = session::pf_of(&self.state, capital, fees)?;
        let tr = pf.buy(&code, close, qty, &bar.time, note)?;
        // 先 flush 再 mark：mark() 从 state 重建 pf，必须读到**已更新**的 cash/qty
        //（对齐 Python _pf() 缓存同一对象 —— _mark 见到改后持仓；顺序颠倒会让
        // equity_curve 末值停在交易前，final/mdd/tr/excess 全部连带偏移）
        self.state["portfolio"] = pf.snapshot();
        self.mark(close, &bar.time)?;
        self.commit()?;
        Ok(tr)
    }

    /// 对齐 Session.sell：约束校验 -> T+1 卖出 -> 标记 -> 落盘
    pub fn sell(&mut self, qty: i64, note: &str, mkt: &Market) -> Result<Value, String> {
        self.require_active()?;
        let bar = self.require_clock(mkt)?;
        self.check_tradable(&bar, "sell", mkt)?;
        let close = bar
            .close
            .ok_or_else(|| "error: 当根 close 缺失".to_string())?;
        let code = self.code()?.to_string();
        let capital = self.capital()?;
        let fees = self.config.get("fees");
        let mut pf = session::pf_of(&self.state, capital, fees)?;
        let tr = pf.sell(&code, close, qty, &bar.time, note)?;
        // 同 buy：先 flush 再 mark（对齐 _pf() 缓存语义）
        self.state["portfolio"] = pf.snapshot();
        self.mark(close, &bar.time)?;
        self.commit()?;
        Ok(tr)
    }

    /// 对齐 _result（结算指标全走原始口径；finished_at 为时间字段 -> 互验归一）
    fn result(&self) -> Result<Value, String> {
        let capital = self.capital()?;
        let fees = self.config.get("fees");
        let pf = session::pf_of(&self.state, capital, fees)?;
        let curve = self
            .state
            .get("equity_curve")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let final_equity = curve
            .last()
            .and_then(|p| p.get(1))
            .and_then(Value::as_f64)
            .unwrap_or(capital);
        let first = self.state.get("first_close").and_then(Value::as_f64);
        let last = self.state.get("last_close").and_then(Value::as_f64);
        // bh = (last / first - 1) if first else 0.0 —— first 真值而 last 缺失时 Python 抛 TypeError
        let bh: f64 = match (first, last) {
            (Some(f), Some(l)) if f != 0.0 => l / f - 1.0,
            (Some(_), None) => {
                return Err("TypeError: unsupported operand (None / first_close)".into());
            }
            _ => 0.0,
        };
        let sells: Vec<&Value> = pf
            .trades
            .iter()
            .filter(|t| t.get("side").and_then(Value::as_str) == Some("sell"))
            .collect();
        let wins = sells
            .iter()
            .filter(|t| t.get("pnl").and_then(Value::as_f64).unwrap_or(0.0) > 0.0)
            .count();
        let revealed = self
            .state
            .get("revealed")
            .and_then(Value::as_i64)
            .unwrap_or(0);
        let clock = self.clock();
        let period0 = curve
            .first()
            .and_then(|p| p.get(0))
            .cloned()
            .unwrap_or(Value::Null);
        let total_return = final_equity / capital - 1.0;
        Ok(json!({
            "attempt": self.attempt(),
            "period": [period0, clock.as_deref().map_or(Value::Null, |c| json!(c))],
            "bars": revealed,
            "capital": capital,
            "final_equity": round_n(final_equity, 2),
            "total_return": round_n(total_return, 6),
            "buy_hold_return": round_n(bh, 6),
            "excess": round_n(total_return - bh, 6),
            "max_drawdown": round_n(session::mdd_of(&curve), 6),
            "trades": pf.trades.len() as i64,
            "round_trips": sells.len() as i64,
            "win_rate": if sells.is_empty() {
                Value::Null
            } else {
                json!(round_n(wins as f64 / sells.len() as f64, 4))
            },
            "realized_pnl": round_n(pf.realized_pnl, 2),
            "total_fees": round_n(pf.total_fees, 2),
            "finished_at": now_iso_seconds(),
        }))
    }

    /// 对齐 Session.finish：幂等 / 0 根拒绝 -> 计算结果入 history -> 锁定 -> 落盘
    pub fn finish(&mut self) -> Result<Value, String> {
        let hist = self
            .state
            .get("history")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if self.finished()
            && hist
                .last()
                .and_then(|h| h.get("attempt"))
                .and_then(Value::as_i64)
                == Some(self.attempt())
        {
            return Ok(hist.last().cloned().unwrap_or(Value::Null));
        }
        let revealed = self
            .state
            .get("revealed")
            .and_then(Value::as_i64)
            .unwrap_or(0);
        if revealed == 0 {
            return Err("not_started: 本次尝试尚未推进（0 根 K 线），先 next 再 finish".into());
        }
        let res = self.result()?;
        let mut hist = self
            .state
            .get("history")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if hist
            .last()
            .and_then(|h| h.get("attempt"))
            .and_then(Value::as_i64)
            == Some(self.attempt())
        {
            if let Some(last) = hist.last_mut() {
                *last = res.clone();
            }
        } else {
            hist.push(res.clone());
        }
        self.state["history"] = Value::Array(hist);
        self.state["finished"] = json!(true);
        self.commit()?;
        Ok(res)
    }

    /// 对齐 Session.replay：有进展结算入历史（或直接沿用），重置状态、尝试 +1、清持仓
    pub fn replay(&mut self) -> Result<Value, String> {
        let attempt = self.attempt();
        let prev: Value;
        if self.finished()
            && self
                .state
                .get("history")
                .and_then(Value::as_array)
                .and_then(|h| h.last().cloned())
                .and_then(|h| h.get("attempt").and_then(Value::as_i64))
                == Some(attempt)
        {
            prev = self
                .state
                .get("history")
                .and_then(Value::as_array)
                .and_then(|h| h.last().cloned())
                .unwrap_or(Value::Null);
        } else {
            let revealed = self
                .state
                .get("revealed")
                .and_then(Value::as_i64)
                .unwrap_or(0);
            if revealed > 0 {
                prev = self.finish()?;
            } else {
                prev = json!({
                    "attempt": attempt,
                    "total_return": 0.0,
                    "buy_hold_return": 0.0,
                    "trades": 0,
                    "settled": false,
                });
            }
        }
        // settled 键只用于 cmd_replay 判定（hist 记录无此键 -> 默认 true）
        self.state["attempt"] = json!(attempt + 1);
        self.state["clock"] = Value::Null;
        self.state["revealed"] = json!(0);
        self.state["first_close"] = Value::Null;
        self.state["last_close"] = Value::Null;
        self.state["equity_curve"] = json!([]);
        self.state["finished"] = json!(false);
        if let Some(obj) = self.state.as_object_mut() {
            obj.remove("portfolio");
        }
        self.commit()?;
        if prev.is_object() {
            // Python prev 可能来自 hist（无 settled 键）—— cmd 层用 get("settled", true) 判定
        }
        Ok(prev)
    }
}
