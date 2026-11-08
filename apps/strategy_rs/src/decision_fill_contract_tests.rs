//! DEF-20261108-02 回归：**决策戳 → 成交 bar** 的换算契约。
//!
//! 口径正本 = `.agents/docs/策略层契约.md` **§11「决策戳 → 成交」**（本单新增）。
//! 引擎实现 = `engine_crypto.rs:1670-1677` + 成交价 `engine_crypto.rs:3092-3095`：
//!
//! ```text
//!   fill_mode = next_open / next_close（缺省）⇒ 成交 bar = 首个 time **严格大于**决策戳 的 bar
//!   fill_mode = close                        ⇒ 成交 bar = 首个 time **大于等于**决策戳 的 bar（当根）
//! ```
//!
//! 为什么必须有这条回归：`>` 与 `>=` 只差一个字符，而"按第 k 根收盘判 → 下一根成交"是
//! 策略作者用自然语言写戳时**最容易错一根 bar**的地方（实测踩过：把"第 5 根收盘减仓"
//! 写成 `t_fill+90min` ⇒ 实际成交在 close(bar6)，晚一根；正确写法是 `t_fill+75min`）。
//! 缺陷单 `工作区\缺陷单\20261108-02\缺陷单.md` §1/§6。
//!
//! 三条用例，每条都写清"改什么会红"：
//! 1. [`stamp_at_bar_k_fills_next_bar_open`] —— 判据①本体（戳 = bar k 时间戳 ⇒ 成交 = bar k+1 开盘）。
//! 2. [`stamp_at_bar_k_close_time_skips_one_bar`] —— 判据①反例（戳 = bar k 收盘时刻 = +15min ⇒ 晚一根）。
//! 3. [`fill_mode_close_is_same_bar_and_separates_all_three_modes`] —— 与 `fill_mode=close`（当根成交）的对照。
//!
//! 放在 crate 内（`src/` + `main.rs` 一行 `#[cfg(test)] mod`）而不是 `tests/`：
//! `strategy_rs` 是 **binary-only crate**（`Cargo.toml` 只有 `[[bin]]`、无 `[lib]`），
//! `tests/` 下的集成测试 `use` 不到 crate 内条目 —— 见报告"未验证/边界"一节。

use crate::engine::FillMode;
use crate::engine_crypto::{self, CryptoCfg, CryptoSummary};
use crate::input::Store;

/// 每行拼成 SQL 的 `(…), (…)` —— 少了括号就是 `VALUES 'a','b'` 语法错。
fn rows(v: &[&str]) -> String {
    v.iter()
        .map(|r| format!("({r})"))
        .collect::<Vec<_>>()
        .join(",")
}

/// 造 bars / decisions 两个 parquet（列名与 `engine_crypto.rs` 内既有 fixture 一致：
/// 加密侧只用 `ts_code/time/open/high/low/close`，`vol/amount` 给 0 占位）。
fn fixture(tag: &str, bars_rows: &[&str], dec_rows: &[&str]) -> (String, String) {
    let dir = std::env::temp_dir().join(format!(
        "adata_def110802_{}_{}_{}",
        tag,
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    std::fs::create_dir_all(&dir).unwrap();
    let bars = dir.join("bars.parquet");
    let dec = dir.join("decisions.parquet");
    let sql_path = |p: &std::path::Path| p.to_string_lossy().replace('\'', "''");
    let con = duckdb::Connection::open_in_memory().unwrap();
    con.execute(
        &format!(
            "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) \
             TO '{}' (FORMAT PARQUET)",
            rows(bars_rows),
            sql_path(&bars)
        ),
        [],
    )
    .unwrap();
    con.execute(
        &format!(
            "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action)) \
             TO '{}' (FORMAT PARQUET)",
            rows(dec_rows),
            sql_path(&dec)
        ),
        [],
    )
    .unwrap();
    (
        bars.to_string_lossy().to_string(),
        dec.to_string_lossy().to_string(),
    )
}

/// 与成交价口径无关的项全部压平（费率/滑点/资金费归零 ⇒ 成交价 = 行情价，可直接断言）；
/// **不写结构体字面量**：`CryptoCfg` 以后加字段时本回归不跟着编译失败。
fn cfg(fill: FillMode) -> CryptoCfg {
    let mut c = CryptoCfg::default();
    c.fill_mode = fill;
    c.taker_rate = 0.0;
    c.maker_rate = 0.0;
    c.slippage = 0.0;
    c.funding_enabled = false;
    c.liq_fee_rate = 0.0;
    c.leverage = 1.0;
    c.size_fraction = 0.5;
    c
}

fn run_one(tag: &str, bars: &[&str], dec: &[&str], fill: FillMode) -> CryptoSummary {
    let (b, d) = fixture(tag, bars, dec);
    let store = Store::open_ex(&b, &d, None).expect("open store");
    engine_crypto::run(&store, &cfg(fill)).expect("run")
}

/// 连续 15m K 线上的两根 bar：`bar2.open == bar1.close == 110`（这样"次根开盘成交"与
/// "当根收盘"数值同，只有 `time` 能区分 —— 本用例正是钉住 `time`）。
fn bars_two_continuous() -> [&'static str; 2] {
    [
        //        ts_code      time                   open   high   low    close vol amount
        "'BTCUSDT','2026-10-01 00:00:00',100.0,112.0,99.0,110.0,0,0",
        "'BTCUSDT','2026-10-01 00:15:00',110.0,125.0,108.0,120.0,0,0",
    ]
}

/// **判据①本体**：决策戳 = bar1 的**时间戳** ⇒ 成交 = bar2 **开盘** = bar1 **收盘**。
///
/// 能变红：把引擎的 `>` 改成 `>=` ⇒ 成交落到 bar1（价 100 = bar1 开盘，`time` 变 00:00）⇒ 两条断言同时红。
#[test]
fn stamp_at_bar_k_fills_next_bar_open() {
    let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
    let s = run_one("a", &bars_two_continuous(), &dec, FillMode::NextOpen);
    assert_eq!(
        s.trades.len(),
        1,
        "应恰有 1 笔成交（rejects = {:?}）",
        s.rejects
    );
    let t = &s.trades[0];
    assert_eq!(
        t.time, "2026-10-01 00:15:00",
        "成交必须落在 **next bar**（bar2），不是决策戳那根"
    );
    assert!(
        (t.price - 110.0).abs() < 1e-9,
        "成交价应 == bar2 开盘 110 == bar1 收盘 110，实得 {} \
         （100 = bar1 开盘 / 120 = bar2 收盘，两者都说明决策戳→成交的换算错了）",
        t.price
    );
}

/// **判据①反例**：把"要成交在 bar k 收盘"写成戳 = bar k 的**收盘时刻**（= bar k+1 的时间戳，+15min）
/// ⇒ 成交**晚一根**。
///
/// 两段都测，因为"晚一根"在"只剩一根可成交"时会退化成拒单，二者是同一个原因：
/// * 2 根 bar（缺陷单判据的原始构造）：戳落到末根 ⇒ **无可用 bar ⇒ 拒单**；
/// * 3 根 bar（多补一根，让"晚一根"以**价格**形式可见）：戳 = bar2 时间戳 ⇒ 成交在 bar3 开盘
///   == bar2 收盘 **120**（不是 bar1 收盘 110）。
///
/// 能变红：把 `>` 改成 `>=` ⇒ ① 里会真的成交（断言 `trades.is_empty()` 红）；
/// ② 里成交价退回 110（`price == 120` 与 `price != 110` 两条同时红）。
#[test]
fn stamp_at_bar_k_close_time_skips_one_bar() {
    // ---- ① 只有 2 根：戳 = bar2 的时间戳（= bar1 收盘时刻）⇒ 末根之后没有 bar ⇒ 拒单 ----
    let dec_late = ["'BTCUSDT','2026-10-01 00:15:00','buy'"];
    let s2 = run_one("b2", &bars_two_continuous(), &dec_late, FillMode::NextOpen);
    assert!(
        s2.trades.is_empty(),
        "戳 = bar2 的时间戳时**不该**有成交（该根已被 `>` 跳过），实得 {:?}",
        s2.trades
    );
    assert_eq!(s2.rejects.len(), 1, "应恰有 1 条拒单：{:?}", s2.rejects);
    assert!(
        s2.rejects[0].reason.contains("决策后无可用 bar"),
        "拒单理由应点名「决策后无可用 bar」，实得：{}",
        s2.rejects[0].reason
    );

    // ---- ② 补第 3 根，让"晚一根"以价格形式可见 ----
    let bars3 = [
        //        ts_code      time                   open   high   low    close
        "'BTCUSDT','2026-10-01 00:00:00',100.0,112.0,99.0,110.0,0,0",
        "'BTCUSDT','2026-10-01 00:15:00',110.0,125.0,108.0,120.0,0,0",
        "'BTCUSDT','2026-10-01 00:30:00',120.0,133.0,118.0,130.0,0,0",
    ];
    let s3 = run_one("b3", &bars3, &dec_late, FillMode::NextOpen);
    assert_eq!(s3.trades.len(), 1, "rejects = {:?}", s3.rejects);
    let t = &s3.trades[0];
    assert_eq!(
        t.time, "2026-10-01 00:30:00",
        "戳写 +15min ⇒ 成交落到 bar3（晚一根），实得 {}",
        t.time
    );
    assert!(
        (t.price - 120.0).abs() < 1e-9,
        "戳写 +15min ⇒ 成交价变成 **bar2 收盘 120**，实得 {}",
        t.price
    );
    assert!(
        (t.price - 110.0).abs() > 1e-9,
        "成交价**绝不能**是 bar1 收盘 110 —— 是就说明「+15min 仍按当根成交」的错误口径在生效"
    );
}

/// **与 `fill_mode=close`（当根成交）的对照**：三档成交时点/价格互不相同，
/// 任一档被换掉（或 `>` 被改成 `>=`）都会红。
///
/// 为什么用**不连续**的四价（bar1 开 100 / 收 110，bar2 开 200 / 收 220）：
/// 连续行情下 `bar2.open == bar1.close`，三档里有两档的**价格**会撞成同一个数，
/// 判据就退化成"看不出来"。口径正本 §11.3 说明「连续 K 线下数值相同、成交**时刻**仍差一根」。
///
/// 能变红：`close` 若按旧实现在 `_` 兜底取当根开盘 ⇒ 110 变 100；`next_open` 取次根收盘 ⇒ 200 变 220。
#[test]
fn fill_mode_close_is_same_bar_and_separates_all_three_modes() {
    let bars = [
        "'BTCUSDT','2026-10-01 00:00:00',100.0,115.0,99.0,110.0,0,0",
        "'BTCUSDT','2026-10-01 00:15:00',200.0,230.0,199.0,220.0,0,0",
    ];
    let dec = ["'BTCUSDT','2026-10-01 00:00:00','buy'"];
    // (fill_mode, 成交 bar 的 time, 成交价, 该价是哪一项)
    let cases = [
        (
            FillMode::Close,
            "2026-10-01 00:00:00",
            110.0,
            "决策戳那一根的**收盘**（当根成交）",
        ),
        (
            FillMode::NextOpen,
            "2026-10-01 00:15:00",
            200.0,
            "次根的**开盘**（缺省口径）",
        ),
        (
            FillMode::NextClose,
            "2026-10-01 00:15:00",
            220.0,
            "次根的**收盘**",
        ),
    ];
    for (fill, want_time, want_price, what) in cases {
        let s = run_one(&format!("c{}", want_price as i64), &bars, &dec, fill);
        assert_eq!(
            s.trades.len(),
            1,
            "fill_mode={fill:?} 应恰有 1 笔成交（rejects = {:?}）",
            s.rejects
        );
        let t = &s.trades[0];
        assert_eq!(t.time, want_time, "fill_mode={fill:?} 的成交 bar 时刻不对");
        assert!(
            (t.price - want_price).abs() < 1e-9,
            "fill_mode={fill:?} 应成交在{what} = {want_price}，实得 {}",
            t.price
        );
    }
}
