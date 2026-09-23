//! 净值曲线序列构建 —— 对齐 curve.py：并集时间网格、缺口前值填充、
//! 起始缺口首值回填、smooth 滑动平均只改形状（统计恒走原始序列）。
//!
//! 错误前缀约定：Err 以 "bad_args: " 开头 → 退出码 2；否则 "error: " → 见 fail_exit 映射。
use serde_json::{Value, json};
use std::collections::{BTreeSet, HashMap};

use crate::market::Market;
use crate::session::round_n;
use crate::timefmt::today_ymd;

/// 对齐 views.CURVE_LINES 长度（线型种类有限，一次最多 5 只）
pub const CURVE_MAX: usize = 5;

/// 对齐 parse_codes：逗号/分号/空白分隔、strip、upper、去重保序
pub fn parse_codes(raw: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for part in raw.split(|c: char| c == ',' || c == ';' || c.is_whitespace()) {
        let c = part.trim().to_uppercase();
        if !c.is_empty() && !out.contains(&c) {
            out.push(c);
        }
    }
    out
}

struct Raw {
    code: String,
    name: String,
    base: f64,
    pts: Vec<(String, f64)>,
}

/// 对齐 build_series -> (series, meta)；JSON emit 子集在 cmd 层组装
pub fn build_series(
    codes: &[String],
    freq: &str,
    start: &str,
    end: &str,
    smooth: i64,
    mkt: &Market,
) -> Result<(Vec<Value>, Value), String> {
    if codes.is_empty() {
        return Err("bad_args: 需要至少一个标的代码（逗号分隔）".into());
    }
    if codes.len() > CURVE_MAX {
        return Err(format!(
            "bad_args: 一次最多对比 {CURVE_MAX} 只（线型种类有限）"
        ));
    }
    // freq 合法性（对齐 argparse choices=FREQS；提前失败避免 bars 里才报）
    Market::freq_src(freq)?;
    let (year, today) = today_ymd();
    let end = if end.is_empty() {
        today
    } else {
        end.to_string()
    };
    let start = if start.is_empty() {
        format!("{year:04}-01-01")
    } else {
        start.to_string()
    };

    let mut got: Vec<Raw> = Vec::new();
    for code in codes {
        let bars = mkt.bars(code, freq, &end, &start)?;
        let mut base: Option<f64> = None;
        for (_, close) in &bars {
            if let Some(v) = close
                && *v != 0.0
            {
                base = Some(*v);
                break;
            }
        }
        let Some(base) = base else {
            // 对齐 note 回调：JSON 模式打 stderr（不污染 stdout）
            eprintln!("⚠ {code}：{start} ~ {end} 区间无数据，已跳过");
            continue;
        };
        let (name, _) = mkt.info(code);
        let pts: Vec<(String, f64)> = bars
            .iter()
            .filter_map(|(t, c)| c.map(|v| (t.clone(), v / base)))
            .collect();
        got.push(Raw {
            code: code.clone(),
            name: name.unwrap_or_default(),
            base,
            pts,
        });
    }
    if got.is_empty() {
        return Err(format!("error: {start} ~ {end} 区间内没有可用数据"));
    }

    // 统一时间网格（并集、码点序 == 日期序）
    let mut set: BTreeSet<String> = BTreeSet::new();
    for d in &got {
        for (t, _) in &d.pts {
            set.insert(t.clone());
        }
    }
    let times: Vec<String> = set.into_iter().collect();

    let mut series: Vec<Value> = Vec::new();
    for (i, d) in got.iter().enumerate() {
        let m: HashMap<&str, f64> = d.pts.iter().map(|(t, v)| (t.as_str(), *v)).collect();
        // 前值填充（起始缺口 last=None 保留）
        let mut vals: Vec<Option<f64>> = Vec::with_capacity(times.len());
        let mut last: Option<f64> = None;
        for t in &times {
            last = m.get(t.as_str()).copied().or(last);
            vals.push(last);
        }
        let first = vals
            .iter()
            .find_map(|v| *v)
            .ok_or_else(|| "error: 序列为空（不应发生：base 存在）".to_string())?;
        let raw: Vec<f64> = vals.iter().map(|v| v.unwrap_or(first)).collect();

        // smooth 滑动平均（n>1；只改形状）—— acc/min(k+1, n)
        let n = smooth as usize;
        let plot: Vec<f64> = if n > 1 {
            let mut acc = 0.0;
            let mut out = Vec::with_capacity(raw.len());
            for (k, v) in raw.iter().enumerate() {
                acc += v;
                if k >= n {
                    acc -= raw[k - n];
                }
                out.push(acc / (k + 1).min(n) as f64);
            }
            out
        } else {
            raw.clone()
        };

        // 统计恒走原始序列
        let mut peak = raw[0];
        let mut mdd: f64 = 0.0;
        let mut high = raw[0];
        let mut low = raw[0];
        for v in &raw {
            if *v > peak {
                peak = *v;
            }
            mdd = mdd.min(v / peak - 1.0);
            if *v > high {
                high = *v;
            }
            if *v < low {
                low = *v;
            }
        }
        let last_raw = raw[raw.len() - 1];
        let points: Vec<Value> = times
            .iter()
            .zip(plot.iter())
            .map(|(t, v)| json!({"time": t, "nav": round_n(*v, 6)}))
            .collect();
        series.push(json!({
            "code": d.code,
            "name": d.name,
            "base_price": round_n(d.base, 4),
            "last": round_n(last_raw, 6),
            "total_return": round_n(last_raw - 1.0, 6),
            "last_price": round_n(d.base * last_raw, 4),
            "max_drawdown": round_n(mdd, 6),
            "high": round_n(high, 6),
            "low": round_n(low, 6),
            "mark": crate::views::CURVE_LINES[i % crate::views::CURVE_LINES.len()].0,
            "color": crate::views::CURVE_COLORS[i % crate::views::CURVE_COLORS.len()],
            "points": points,
        }));
    }

    let take10 = |t: &String| t.chars().take(10).collect::<String>();
    let range0 = times.first().map(take10).unwrap_or_default();
    let range1 = times.last().map(take10).unwrap_or_default();
    let meta = json!({
        "freq": freq, "start": start, "end": end, "smooth": smooth,
        "range": [range0, range1], "base": 1.0,
    });
    Ok((series, meta))
}
