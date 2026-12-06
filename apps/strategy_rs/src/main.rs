//! strategy —— 策略层 CLI（阶段 3 撮合引擎）。
//!
//! 契约（方案 v2）：
//! - `backtest`：决策序列 + bar 快照 → 撮合 → 交易明细/权益/绩效（--json 走 envelope，schema=1）
//! - 人机双接口（硬性约定一）：默认人读表格，`--json` 机器接口，二者同一数据源
//! - 退出码：0 成功 / 1 业务拒绝 / 2 用法错误 / 3 内部错误（对齐 sim_train）
//!
//! 手写参数解析（不引 clap —— 项目惯例）；依赖只有 duckdb（features 同 md_tools，零冷编）。
#![allow(linker_messages)]
// MSVC link.exe stdout noise
// `json!` 是**递归宏**：产物块每加一层嵌套就多吃一层递归预算。加密产物在 2026-10-23
// （杠杆体系 P0/P1/P2 回显块）撞到默认 128 上限 ⇒ 显式抬高到 256（只影响宏展开，无运行时开销）。
#![recursion_limit = "256"]
mod ca;
mod emit;
mod engine;
mod engine_crypto;
mod engine_fut;
mod input;
mod paths;
mod pool;
mod state;
mod state_crypto;
mod state_fut;

// DEF-20261108-02 回归：决策戳 → 成交 bar 的换算契约（正本 .agents\docs\策略层契约.md §11）。
// 独立成文件而不是塞进既有测试模块：本 crate 是 binary-only（无 [lib]），`tests/` 集成测试
// reach 不到 crate 内条目，只能挂在 crate 根上（见该文件头注）。
#[cfg(test)]
mod decision_fill_contract_tests;

use std::collections::BTreeMap;
use std::process::ExitCode;

use serde_json::json;
use sim_core::fmt::group_fixed;

use crate::engine::{Cfg, FillMode};
use crate::input::Store;

/// 市场域开关（**必须显式指定，禁止根据数据源/代码形态推断**）。
///
/// 参考实现曾因"按数据源名推断市场"把**纯 A 股篮子**路由到加密引擎
/// （不收印花税、无 T+1、无涨跌停、无整手，还每 8 小时收一次永续资金费），
/// 回测照样成功、指标自洽但**全错**。故此处默认 `AShare` 且两条路径完全独立。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Market {
    AShare,
    Crypto,
    /// 国内期货（2026-10-13 新增）：走 `engine_fut`，与 A 股/加密**三条路径零共享规则代码**
    Fut,
}

impl Market {
    fn parse(s: &str) -> Result<Market, String> {
        match s {
            "a_share" | "ashare" | "a" => Ok(Market::AShare),
            "crypto" => Ok(Market::Crypto),
            "fut" | "futures" => Ok(Market::Fut),
            other => Err(format!(
                "bad_args: --market 须为 a_share|crypto|fut，得到 {other:?}"
            )),
        }
    }
}

/// 保证金模式（**只有加密域有这个概念**；DEF-20261110-76）。
///
/// 分母 = 2 种模式：`isolated`（逐仓，**已实现**）与 `cross`（全仓，**未实现**）。
/// 全仓需要「跨标的共享保证金池 + 账户级强平」，与逐仓的**逐符号强平**是两套口径
/// ⇒ 未实现前 `--margin-mode cross` **fail-closed**（rejected），绝不静默按逐仓算
/// （那会让全仓策略的回测强平次数/亏损与实盘不可比）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum MarginMode {
    Isolated,
    Cross,
}

impl MarginMode {
    fn parse(s: &str) -> Result<MarginMode, String> {
        match s {
            "isolated" => Ok(MarginMode::Isolated),
            "cross" => Ok(MarginMode::Cross),
            other => Err(format!(
                "bad_args: --margin-mode 须为 isolated|cross，得到 {other:?}"
            )),
        }
    }

    fn as_str(self) -> &'static str {
        match self {
            MarginMode::Isolated => "isolated",
            MarginMode::Cross => "cross",
        }
    }
}

const USAGE: &str = "\
strategy —— A-data 策略层（阶段 3：撮合引擎）

用法：
  strategy backtest --bars <bars.parquet> --decisions <decisions.parquet>
                    [--capital N] [--size-fraction F] [--defer-max N] [--limit-tol T]
                    [--fill-mode next_open|next_close|close] [--sell-fill next_open|next_close|close] [--max-positions N]
                    [--xdxr <目录|parquet>] [--no-xdxr]
                    [--trial --emit-state <dir>] [--top N] [--json]
  strategy pool <子命令> [--json]    股票池独立区块（ducklake_pools）—— 详情 strategy pool --help

加密域（**独立成域，必须显式 --market crypto**；不指定则一律按 A 股规则撮合）：
  strategy backtest --market crypto --bars <bars.parquet> --decisions <decisions.parquet>
                    [--capital N] [--size-fraction F] [--leverage L]
                    [--funding <parquet|目录> | --funding-rate R | --no-funding]
                    [--fill-mode next_open|next_close|close] [--max-positions N] [--top N] [--json]
  ⚠️ **决策语义 = 目标方向协议**（与 A 股**不同**，别看错）：
       buy  = 目标「持多」： 无仓→开多   持多→加多   持空→平空（全部）
       sell = 目标「持空」： 无仓→开空   持空→加空   持多→平多（全部）
  ⚠️ 与 A 股的差异：7×24 无停牌/涨跌停/顺延 · 多空双向 · **小数仓位**（按保证金下单，
      仓位 = 保证金×杠杆/价格）· maker/taker · 资金费**按表里真实结算时刻**逐次收付
      （周期有 **4h/8h/1h 三档**，库内实测 4h 62.1%；固定费率路径才按 8h 槽位）· 逐 bar 强平 ·
      **无除权除息** · 绩效年化 **365**（A 股 244）
  --leverage      默认杠杆（默认 1；仓位 = 保证金 × 杠杆 ÷ 价格）
  --funding       真实资金费表（parquet 文件或目录）。列契约**不可改名**：
                  symbol, funding_time, funding_rate, mark_price
                  导出：md_tools crypto query --dataset funding --symbol BTCUSDT --out f.parquet
                  给了它就按**真实费率 + 真实结算时刻**逐笔结，`--funding-rate` 失效
  --funding-rate  固定资金费率（**该次结算**的费率小数，默认 0.0001）—— **仅 fixed 路径**：
                  未给 `--funding` 时才生效；**结算次数按该符号的真实周期**
                  （`--funding-periods` / `--funding-interval-h`，B4c 起 pipeline 自动读库），
                  没给周期才退回 8h 槽位（00/08/16 UTC）—— 那时对 4h 符号**少收一半**；
                  年化 = rate × (24/period_h) × 365
  --funding-periods JSON
                  逐符号资金费结算周期（小时）：`{symbol: 小时}`（可带 `_meta`）。
                  pipeline 从 `crypto.funding_effective.period_h` 取逐符号中位数后写出（B4c）。
                  🔴 **只在固定费率路径生效**：与 `--funding` 同时给 ⇒ bad_args（DEF-20261110-74）
  --funding-interval-h H
                  **全局**周期覆盖（压过逐符号表）；`8` = 一行回到旧口径（`g1`）。
                  🔴 同上：**只在固定费率路径生效**；与 `--funding` 同时给 ⇒ bad_args
                  （真实费率按表里实际结算时刻逐笔结，与周期假设无关 —— 旧版静默忽略）
  --no-funding    关掉资金费（做「只测价格」的对照实验用）
  --taker-rate R  taker 费率覆盖（缺省 0.0005）—— 传 0 做无成本对拍
  --maker-rate R  maker 费率覆盖（缺省 0.0002）
  --slippage R    滑点覆盖（缺省 0.0005）
  --cost-provenance JSON
                  **成本/资金费来源回显**（B1，2026-11-10）：告诉引擎「每个成本值是谁选的」，
                  引擎只把它**写进产物**（`crypto.costs.sources`），**不改任何计算**。
                  格式：`{\"exit_fill\":\"Config\",\"slippage\":\"EngineDefault\",…}`
                  取值：`Flag`（调用方显式）/ `Config`（策略 CONFIG 声明）/ `EngineDefault`
                  （引擎缺省）/ `Table`（交易所真值表）/ `Auto`（管线自动装配）/ `Unknown`。
                  **不传 ⇒ 全 Unknown**（引擎不猜「是不是策略选的」）；产物另出
                  `crypto.costs_incomplete`（关键项还有缺省/未标注 ⇒ true）与 `generation`。
                  **fail-closed**：未知键/未知取值/与 argv 矛盾（说 Flag 却没给旗标、
                  说 EngineDefault 却给了旗标）一律 bad_args —— 否则产物会说谎。
  --liq-fee-rate R 强平清算费率覆盖（占名义额，缺省 0）—— 显式给 ⇒ **压过**
                  `--maint-tiers` 文件里的逐符号费率，并在产物里记 `liq_fee_source=explicit`
  --maint-tiers F **逐符号**维持保证金档位 JSON（**累进式**：每档只对该档区间乘自己的率；
                  2026-10-15 D-MMR）。生成器 工作区/缺陷清算_20261015/_gen_mmr_tiers.py，
                  产物 报告/元数据/crypto/mmr_tiers.json。**该表覆盖不全**：未覆盖的符号
                  回落简化全局表，并在产物 `unmodeled` /
                  `costs.maint_tiers.symbols_uncovered` 里**点名**（不静默）；缺省不传 ⇒
                  管线自动带该文件（payload 键 maint_tiers 可覆盖，置空串关闭）。
  --no-liquidation 关闭强平检查（对拍用：无约束场景不该被强平打断）
  --margin-mode M 保证金模式（DEF-20261110-76）：`isolated`（缺省，逐仓，**唯一已实现**）/
                  `cross`（全仓，**未实现** ⇒ 引擎入口 rejected，绝不静默按逐仓算；
                  实盘容器已强制 ISOLATED 并回读校验，老板 2026-11-10 按 P-4 选项 A 拍板）
  --no-margin-check 关闭「保证金 ≥ 维持保证金」校验（**只为重跑历史口径做对照**；
                  缺省**不关** = 开仓前若 维持保证金 ≥ 初始保证金 就拒单，
                  reason 前缀「保证金不足拒单」，进独立桶 crypto.margin_short）
  --max-gross-ratio R  **账户级总敞口上限**（2026-11-02 交易口径统一 P3）：
                  `(Σ现有名义 + 本笔) ÷ 净值 ≤ R`，超限**拒单**（reason 前缀 R_GROSS）。
                  与实盘 risk.max_gross_ratio **同轴同义**（实盘生产档 1.60）。
                  **不传 = 不拦**（存量 run 行为逐位不变）；阈值由策略/环境显式声明。
  --max-margin-ratio R **账户级保证金占用上限**（同上）：
                  `(Σ现有保证金 + 本笔) ÷ 净值 ≤ R`，超限拒单（R_MARGIN）。
                  这是老板 2026-10-31「场口」口径的机器表达（场口 = 保证金占用，默认 100%）。
  --target-portfolio  **账本口径的目标组合重设**（DEF-20261023-03 主体，**缺省关**）：
                  带 `weight` 的决策按「目标名义 = 权益 × |w|」把**账本**
                  调向目标（Δ>0 补、Δ<0 减、|Δ|/权益 ≤ --rebalance-tol 不动手）；
                  同一成交时刻的一批决策**先净减、后净增**（腾出的槽位当根复用）；
                  `reduce_only` 在**空仓**上 = 无操作（不是「当前空仓」拒单）。
                  🔴 **不放宽 --max-positions**：目标只数真超过槽位仍拒单（该改配置）。
                  产物 `crypto.target_portfolio` 回显 ending_target/actual_exposure、
                  deviation 与 within_20pct（判据带 0.20 来自缺陷单原文）。
                  **不传 ⇒ 与引入前逐位相同**（既有 run 的产物只多一个全 0 块）。
  --rebalance-tol R 再平衡死区（占权益比例，缺省 0 = 严格贴合目标）：
                  `--weight-rebalance` 与 `--target-portfolio` 共用同一个死区参数。
  --liq-order MODE 同一根 bar 内「强平」与「当根开盘撮合」的先后（DEF-20261024-02）：
                  **fill_first（缺省 = 唯一正确语义，老板 2026-10-24 裁决）**= 先把当根开盘的
                  平/减仓单按开盘价成交，再对剩余仓位判强平
                  （**偏乐观**：开盘可成交性只按 --slippage 建模）；
                  legacy_liq_first（**仅供复现 2026-10-24 之前的 run**）= 先用整根 bar 极值判强平，
                  于是「上一根触发止损、本根开盘卖」的仓位会被按爆仓价了结（**偏悲观**）；
                  旧拼法 liq_first 仍可解析但**统一升级成 legacy 名**（三处打标：stderr WARN +
                  产物 crypto.liq_order.deprecated=true + 文档禁令）。
                  别名 --liq-vs-fill-order（缺陷单 §5 的原始提法）。产物 crypto.liq_order 回显。
  --emit-state    加密**同样支持**（2026-10-02 第 8 轮起）：走单开的 `state_crypto`，
                  列契约与 A 股**不同**（`size` 是 DOUBLE 且有 `direction`；A 股是
                  `qty BIGINT` 且恒多头）—— 见 `.agents/skills/crypto-cli/references/`。
                  ⚠️ 规模守卫：持仓行 > 200 万即 bad_args（1m × 多标的 × 长区间会爆量）。

期货域（**必须显式 --market fut**；与 A 股/加密**零共享规则代码**）：
  strategy backtest --market fut --bars <bars.parquet> --decisions <decisions.parquet>
                    --specs <specs.parquet|csv>
                    [--capital N] [--size-fraction F] [--slippage-ticks T]
                    [--close-pref prev|today] [--no-roll] [--roll-cost on|off]
                    [--fill-mode next_open|next_close|close] [--max-positions N] [--json]
  ⚠️ bars 必须带 `trading_day` 列（夜盘归**下一**交易日）—— 缺列即 bad_args，绝不按自然日推。
  ⚠️ 决策语义 = **目标方向协议**（与加密同）：buy = 目标持多 / sell = 目标持空。
  --specs         品种规格表（乘数/tick/保证金率/三档手续费）—— **必填**，缺它 fail-closed。
  --slippage-ticks 滑点 = N × price_tick（缺省 1 跳）；0 = 关闭
  --close-pref    平今/平昨谁先（缺省 prev = 平昨优先；各交易所默认不一致 ⇒ 本仓不猜）
  --no-roll       关闭「合约掉出主力 ⇒ 平旧仓」（缺省开）
  --roll-cost     **换月价差（展期价差）记账**，缺省 **on**（2026-10-14 F-3）：
                  `on` = 主力连续码在拼接点把「新码(t−1) − 旧码(t−1)」这笔
                  **序列凭空多出来的价差**按 `gap × lots × multiplier × sign(持仓)` 记掉
                  （多仓正向展期 ⇒ 扣）；`off` 只用于与改动前的 run 逐位对拍 / 敏感性分析。
                  bars 无 `roll_gap` 列或该列全 0 时，on/off **逐位相同**（无需此旗标）。
                  生效状态回显在产物 `fut.costs.roll_cost` 与 `fut.unmodeled`。
  --emit-state    状态三件套（trades/positions/equity，**交易日级**；列契约见 state_fut）

参数：
  --bars          bar 快照 parquet（必需列：ts_code,time,open,high,low,close,vol,amount；额外列放行。
                  可选 raw_open/raw_high/raw_low/raw_close = 原始价（双视图 bars=lake2）——
                  有则撮合价/涨跌停/市值走原始价，无则回退 open/close = 旧行为）
  --bars-intraday 分钟成交快照（可选，双快照模式）：成交 bar 查找走它（决策 time 须为
                  分钟刻度），权益/prev_close/持仓重放仍走 --bars 日线快照；快照须已按
                  决策日期窗窗口化导出
  --decisions     决策序列 parquet（策略运行器 run_to_parquet 产出：ts_code,time,signal,action,note；
                  可选 qty 列 = 显式股数，manage 契约 v2 —— 缺列/NULL 即旧语义）
  --capital       初始资金（默认 1000000）
  --size-fraction 每次买入投入现金比例（默认 0.95；卖出 = 卖该标的全部可卖）——qty 缺省时生效
  --defer-max     停牌/涨跌停顺延上限（默认 3；对齐 sim_train 时设 0 —— 它是拒单不是顺延）
  --limit-tol     涨跌停判定容差（默认 0.002，对齐 sim_train）
  --fill-mode     成交时点：next_open（默认，次根开盘）| next_close（次根收盘，择时双基准的
                  「收盘买」端）| close（当根收盘，**对齐 sim_train**）
  --max-positions 持仓槽位上限（机制：0=不限；数字由策略给 —— 加仓不占新槽）
  --commission-rate R  佣金率覆盖（缺省 0.00025 = 万 2.5；传 0 做无成本对拍）
  --min-commission R   最低佣金覆盖（缺省 5 元）
  --stamp-tax R        印花税覆盖（缺省 0.0005，现行卖出单边）—— 传 0 = 2023-08 前后对照
  --slippage-bp R      滑点覆盖（bp，缺省 1.0 = 万分之一）—— 成本压力测试用
                       ⚠️ 与加密的 --slippage（小数）是**两条独立路径**，异域传会 bad_args
                       ⚠️ 四个都不传 ⇒ 走缺省值且**逐位不变**（成本敏感性靠它们做真引擎重放）
  --xdxr          除权除息事件表（目录或单个 .parquet；默认 D:\\A-data\\fact\\xdxr）：
                  除权日开盘前调整持仓（分红入现金 / 配股（现金不足放弃）/ 送转翻股数摊薄成本），
                  当日涨跌停基准用除权参考价 —— 不开则除权日持仓会凭空跳空
  --no-xdxr       关闭除权除息会计层（等价于事件表不存在：旧行为逐位一致）
  --trial         试跑标记（须配合 --emit-state；**不改变撮合行为**，只在 --json 里回显
                  trial=true 供调用方区分试跑/终跑 —— 真正的试跑语义由调用方传
                  `--capital`/`--size-fraction`/`--max-positions` 决定，见 pipeline.py）
  --emit-state    状态三件套输出目录（trades/positions/equity parquet —— manage 契约 §2）
  --top           人读输出展示的前 N 笔交易（默认 20）
  --json          机器接口（envelope schema=1）

bars 内存阀的覆盖口（DEF-20261025-02；三域与 --bars-intraday **共用同一来源**）：
  环境变量 ADATA_BAR_ROWS_LIMIT=<十进制正整数行数>
    · **不设 = 15,000,000 行（缺省，与历史 run 逐位相同）**；设了 = 显式 opt-in 改阀；
    · 硬上限 100,000,000 行（≈20~28 GB RSS；本机 31.9 GB / 红线 85% ≈ 27 GB）；
    · 非法值（0 / 负数 / 非数字 / 空串 / 超硬上限 / 非 UTF-8）**fail-closed 报 bad_args**，
      **绝不静默回落缺省**；
    · 生效时 stderr 打一行 `WARN: ADATA_BAR_ROWS_LIMIT=… 已生效 …`，并在 `--json` 的
      `data.bars_rows` 里回显 `{limit, source=default|env, default, max, env, env_raw}`
      —— 「这一轮放宽过」事后可判，不许静默放宽；
    · 放宽的是**内存保护**、不是正确性判据：设大之前先 `python scripts\\v2\\内存守卫.py --check`，
      且不要与别的重活并发（57,024,000 行 = 40 只 × 990 天 1m 全窗，约 9~14 GB RSS）。

口径：费用/T+1/停牌涨跌停/绩效全部来自 sim_core（与 sim_train 同一实现，防口径分裂）。
时序：全部决策按成交时点排序；**同刻卖先于买**（契约 v2 —— 先释放现金与可卖量）。

示例：
  strategy backtest --bars snap/bars_30min.parquet --decisions snap/dec.parquet --json
";

/// 进程入口：**先接统一日志**（契约 .agents\docs\日志系统.md §4.2）——init（幂等、永不 panic、
/// 失败降级 console）→ 一条 info（含子命令名）→ 返回前 finish(rc)（写 run.finish，flush）。
/// 原 main 主体**一行未改**，只是挪进 dispatch()，好让所有分支的 rc 都能落账。
///
/// ⚠️ 人读/机器输出与退出码逐字节不变：dispatch 仍把原 ExitCode 原样返回给 main。
fn main() -> ExitCode {
    // ⚠️ 不打 console 行（2026-10-12 实测修正）：多一行会破坏「接入后人读输出逐字节不变」
    // （sim_train 的 human_contract.rs 把 stdout+stderr 与 golden 逐字节比，就是这么红的）。
    adata_log::init("strategy");
    let ec = dispatch();
    adata_log::finish(code_of(&ec));
    ec
}

/// ExitCode → 数值码（rc 落账用）。
///
/// 为什么不直接取值：stable（本机 1.98.1 实测）上 ExitCode **没有公开取值接口**
/// （exit_code() 不存在，编译期实测 E0599），而 pool 子命令的分派落在 pool.rs —— 本次
/// 只允许改 main.rs。值域由 CLI接口规范 §2 钉死（0 成功 / 1 业务失败 / 2 bad_args / 3 内部错误），
/// 故按值域比对即可。**退出码本身一个比特都没改**（main 原样返回 dispatch 的 ExitCode）。
fn code_of(ec: &ExitCode) -> i32 {
    if *ec == ExitCode::SUCCESS {
        0
    } else if *ec == ExitCode::from(1) {
        1
    } else if *ec == ExitCode::from(2) {
        2
    } else {
        3
    }
}

fn dispatch() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let Some(cmd) = args.first().map(String::as_str) else {
        eprintln!("{USAGE}");
        return ExitCode::from(2);
    };
    match cmd {
        "backtest" => cmd_backtest(&args[1..]),
        "pool" => pool::cmd_pool(&args[1..]),
        "help" | "--help" | "-h" => {
            println!("{USAGE}");
            ExitCode::SUCCESS
        }
        other => {
            let (code, ec) = emit::classify(&format!("bad_args: 未知子命令 {other}"));
            eprintln!(
                "{}",
                emit::fail(
                    "help",
                    code,
                    &format!("未知子命令 {other}（strategy --help）")
                )
            );
            ExitCode::from(ec)
        }
    }
}

struct BacktestArgs {
    /// **argv 里出现过的所有旗标名**（含别名，如 `--liq-vs-fill-order` / `--no-xdxr`）。
    ///
    /// DEF-20261026-07（2026-10-26）：域守卫原先靠每个旗标各自的 `*_explicit: bool` 字段
    /// —— 于是"新加旗标忘了加标记"就等于"没守"，且判据要靠人一个个记得写。
    /// 现在改成**解析循环统一登记**（唯一插入点，加旗标时不需要顺手改哪个 bool），
    /// 守卫表 [`FLAG_SPECS`] 只查 `seen` 里有没有这个字面量。
    ///
    /// ⚠️ 判据仍是「用户**显式给过**」而不是「值非缺省」—— 显式传 `--leverage 1` 在 A 股里
    /// 同样是错的用法，该报错而不是放行（这条口子 2026-10-02 就有了，别退化）。
    seen: std::collections::BTreeSet<String>,
    bars: String,
    /// 分钟成交快照（可选；双快照模式 —— 成交 bar 查找走它，其余仍用日线 bars）
    bars_intraday: String,
    decisions: String,
    capital: f64,
    size_fraction: f64,
    defer_max: u32,
    limit_tol: f64,
    fill_mode: FillMode,
    sell_fill: Option<FillMode>,
    top: usize,
    json: bool,
    max_positions: usize,
    /// 风控配置 JSON（P2，2026-10-19）。空串 = 不启用 ⇒ 旧 run 逐位不变。
    /// 键：max_symbol_exposure_pct / max_total_exposure_pct /
    ///     max_drawdown_stop_pct / max_entries_per_day（未知键 fail-closed 报错）
    risk: String,
    /// `--risk-config` 是否**显式给过**（异域见到即拒 —— 与其它域专属旗标同规矩）。
    /// 语义层面的理由：加密/期货的风控规则还没实现（`.agents\docs\策略层契约.md` P2 范围 = A股先落地），
    /// 若静默接受就是"参数被吃掉且结论变了却无信号"——本仓反复踩过的那类错。
    /// 账户续跑源（P3 地基，2026-10-19）：`account.json`（`Pf::snapshot_full` 全精度 dump）。
    /// 空串 = 从零开始（旧 run 逐位不变）。
    resume_from: String,
    /// 跑完把全精度账户写到这里，供下一段 `--resume-from`。空串 = 不写。
    emit_account: String,
    /// P6 模拟盘（2026-10-19）：只处理 `bar.date <= as_of` 的行情。空串 = 不截断（旧行为逐位不变）。
    as_of: String,
    /// P6：读入上一段的未成交挂单（JSON 数组）。空串 = 无挂单。
    pending_in: String,
    /// P6：把本次仍未成交（"决策后无可用 bar（区间末端）"）的决策写出。空串 = 不写。
    pending_out: String,
    /// 三个 P6 旗标是否显式给过（异域见到即拒，与 `--risk-config` 同规矩）
    /// 两个续跑旗标是否**显式给过**（异域见到即拒 —— 与 `--risk-config` 同规矩：
    /// 加密/期货引擎是各自独立的账本（`PfCrypto`/`PfFut`），A 股 `Pf` 的快照喂过去没有意义，
    /// 静默忽略就是"参数被吃掉且结论变了却无信号"）。
    trial: bool,
    emit_state: String,
    /// 除权除息事件表（目录或单文件；空串 = 关闭会计层）
    xdxr: String,
    /// 市场域（默认 A 股；`crypto` 走 `engine_crypto`，两条路径完全独立）
    market: Market,
    /// 期货：规格表路径（parquet/csv；列契约见 `engine_fut::FutStore::open`）。
    ///
    /// **必填**（`--market fut` 时）：期货没有保证金/手续费率就算不出任何结论，
    /// 缺席即 `bad_args` 拒跑 —— 不许按 0 费率糊过去。
    specs: String,
    /// 期货：滑点 = `slippage_ticks × price_tick`（缺省 1 跳）
    slippage_ticks: f64,
    /// 期货：平仓批次优先顺序（`prev` 平昨优先 = 缺省 / `today` 平今优先）
    close_pref: String,
    /// 期货：**换月价差（展期价差）记账**开关（`--roll-cost on|off`，缺省 **on**）。
    ///
    /// 2026-10-14 缺陷单 F-3 ②。缺省 on = 把主力连续码拼接点上的"假收益"改回真值；
    /// off 只用于与改动前的 run 做**逐位对拍**或敏感性分析。生效状态回显在
    /// `fut.costs.roll_cost` 与 `fut.unmodeled` 两处（不许沉默）。
    roll_cost: bool,
    /// 加密：默认杠杆（决策无覆盖时）
    leverage: f64,
    /// 加密：固定资金费率（**该次结算**的费率，不是 per-8h）—— **仅在未给 --funding 时生效**；
    /// 结算次数按该符号的真实周期（`--funding-periods` / `--funding-interval-h`，B4c）
    funding_rate: f64,
    /// 加密：真实资金费表（parquet 文件或目录；列 = symbol/funding_time/funding_rate/mark_price）
    funding: String,
    /// 加密：关闭资金费
    no_funding: bool,
    /// 加密：taker / maker 费率与滑点覆盖（`None` = 用 `sim_core::crypto` 的缺省值）。
    ///
    /// 为什么要有这三个开关（2026-10-02）：加密引擎此前**费率写死**，于是
    /// 「无约束场景下引擎净值应与 `returns_oracle` 一致」这条**独立验证路径走不通**
    /// —— 引擎只有单元测试（自己验自己）。加开关后可以把成本归零做对拍，
    /// 也可以做费率敏感性分析（费率 ×1.5 会吃掉多少超额）。
    taker_rate: Option<f64>,
    maker_rate: Option<f64>,
    slippage: Option<f64>,
    /// 加密：**平仓成交方式**（2026-10-04 实盘保真轮；`None` = `sim_core` 的缺省）。
    ///
    /// 🔴 B2（加密域重构 W1，2026-11-10）：缺省已从 `maker` 改为 **`taker`**
    /// （实盘 `live_crypto.executor` 只下 MARKET；maker 缺省没有现实对应物）。
    /// 三种口径的成本结构差一个量级（实测 5m 双向 1337 笔：平仓全按 taker ⇒ 总收益 −3.02pp）：
    /// `maker`（挂单费率 + 仍计滑点，**历史口径**）/ `maker_no_slip`（挂单成交，不计滑点）/
    /// `taker`（市价平仓：吃单费率 + 滑点）。
    exit_fill: Option<sim_core::crypto::ExitFill>,
    /// 加密：**逐符号资金费结算周期表**（B4c，JSON 路径；`None`/空 = 不装表）。
    ///
    /// pipeline 从库内 `crypto.funding_effective.period_h` 取逐符号中位数后写出；
    /// 只在固定费率路径（`--funding-rate`）生效。文件契约：`{symbol: 小时数}`，
    /// 顶层 `_` 开头的键忽略（允许带 `_meta`）。
    funding_periods: String,
    /// 加密：**全局结算周期覆盖**（B4c；`None` = 用逐符号表 / 取不到退 8h）。
    funding_interval_h: Option<f64>,
    /// 加密：强平清算费率（占名义额）。实盘 = Insurance/Liquidation Clearance Fee，
    /// 量级 ≥ 该标的首档维持保证金率（官方首档中位 2.00%）。缺省 0 = 参考实现。
    liq_fee_rate: Option<f64>,
    /// 加密：强平**没收全部残余保证金**（实盘逐仓语义：进强平即 Bankrupt Position）
    liq_forfeit_margin: bool,
    /// 加密：**逐符号维持保证金档位 + 强平清算费**表（JSON；2026-10-15 缺陷单 D-MMR/D-LIQFEE）。
    ///
    /// 交易所档位是逐标的的（BTC 首档 0.4% / DOGE 1.0% / PEPE 2%），而简化表是一张全局表
    /// —— 大仓位下差 2~7 倍，且方向取决于规模落在哪一段。给了本参数就按符号装**累进式**档位，
    /// 并允许文件顺带给出逐符号强平费率（仅在未显式传 `--liq-fee-rate` 时生效）。
    /// 生成器：`工作区\缺陷清算_20261015\_gen_mmr_tiers.py` → `报告\元数据\crypto\mmr_tiers.json`。
    maint_tiers: String,
    /// 加密：`--liq-fee-rate` 是否**显式**给过（显式 ⇒ 压过档位文件里的逐符号费率）
    liq_fee_explicit: bool,
    // ---- 杠杆/强平口径加固（2026-10-23，杠杆体系 P0/P1；全部缺省 = 现行为）----
    /// 加密：**未覆盖符号**的强平费兜底（`off` 缺省 / `exchange_worst` / 数值）。
    liq_fee_fallback: sim_core::crypto::LiqFeeFallback,
    /// 加密：**部分强平**开关（减到安全区而不是整笔了结）
    liq_partial: bool,
    /// 加密：部分强平的安全区缓冲（占维持保证金比例；仅 `--liq-partial` 时有意义）
    liq_partial_buffer: f64,
    /// 加密：**账户级总敞口上限**（P3，`--max-gross-ratio`）：`总名义 ÷ 权益 ≤ 该值`，超限拒单。
    /// 缺省 `None` = 不拦（存量行为不变）；实盘生产档同轴量是 `risk.max_gross_ratio`。
    max_gross_ratio: Option<f64>,
    /// 加密：**账户级保证金占用上限**（P3，`--max-margin-ratio`）：`Σ保证金 ÷ 权益 ≤ 该值`。
    /// 老板 2026-10-31「场口」口径的机器表达（场口 = 保证金占用上限，默认 100%）。
    max_margin_ratio: Option<f64>,
    /// 加密：**关掉"保证金 ≥ 维持保证金"这道校验**（`--no-margin-check`，DEF-20261109-03）。
    ///
    /// 缺省 **false = 校验开启**（这是 bug 修复，不是可选功能）：开仓前若
    /// `维持保证金(mmr×名义额) ≥ 初始保证金(名义额/杠杆)` ⇒ 拒单（reason 前缀
    /// `保证金不足拒单`，进独立桶 `crypto.margin_short`，**不并入** `leverage_caps`）。
    /// 本开关只为"重跑历史口径做对照"存在 —— **不许把它设成缺省**。
    no_margin_check: bool,
    /// 加密：**保证金模式**（`--margin-mode isolated|cross`，DEF-20261110-76）。
    ///
    /// 缺省 `Isolated` = 既有行为（逐仓，逐符号强平，读数不变）；`Cross`（全仓）**未实现**
    /// ⇒ 引擎入口 fail-closed（`rejected`），不静默按逐仓算。
    margin_mode: MarginMode,
    /// 加密：**逐标的杠杆档位表**（P0-2；JSON）
    leverage_brackets: String,
    /// 加密：**逐标的下单过滤器**（P1-2；step/tick/minNotional，JSON）
    symbol_filters: String,
    /// 加密：**成本/资金费来源回显**（`--cost-provenance`，B1 · 加密域重构 W0，2026-11-10）。
    ///
    /// 原始 JSON（`{"exit_fill":"Config",…}`），在 `run_backtest_crypto` 里解析成
    /// [`engine_crypto::CostProvenance`] 并**只写进产物**（不参与任何计算）。
    /// `None` ⇒ 全 `Unknown`（引擎不猜"这个值是不是策略选的"）。
    cost_provenance: Option<String>,
    /// 加密：**强平判定价口径**（`extreme` 缺省 = 现行为 / `close` = 用 bar 收盘价，偏乐观）
    liq_trigger: sim_core::crypto::LiqTrigger,
    /// **bar 内路径**（B5，2026-11-10）：off(缺省) / h_first / l_first（on≡h_first）。
    /// 只有它非 off 时 stop_px/tp_px 才允许出现（否则 bad_args：不许装饰列）。
    bar_path: engine_crypto::BarPath,
    /// 加密：**同一根 bar 内「强平」与「当根开盘撮合」的先后次序**（`--liq-order`，
    /// 缺陷单 DEF-20261024-02，2026-10-24；**老板同日裁决把缺省改成 `fill_first`**）。
    ///
    /// `fill_first`（**缺省 = 正确语义**）= 先把当根开盘的平/减仓单按开盘价成交，
    /// 再对**剩余**仓位判强平；`legacy_liq_first` = 先按整根 bar 的极值判强平
    /// （2026-10-24 之前的历史口径，**只用于复现旧 run**，用它会 stderr 警告 +
    /// 产物 `deprecated=true`）。
    liq_order: sim_core::crypto::LiqOrder,
    /// 加密：**剧烈 bar 阈值**（振幅 `(high−low)/open`），只用于观测项
    /// `crypto.fill_slippage_exposure`，**不影响任何成交**。缺省 `0.15`。
    violent_bar_threshold: f64,
    /// 加密：关闭强平检查（对拍用 —— 无约束场景不该被强平打断）
    no_liquidation: bool,
    /// 加密：**目标权重双向**（DEF-20261022-18，2026-10-23）。
    ///
    /// `weight` 协议缺省是"只增"（目标已满足/下移 ⇒ 拒单，契约 v7 已发布行为）。
    /// 打开后 `权益×weight < 现有市值` ⇒ 走**减仓**（部分平仓），于是日频再平衡 /
    /// 回撤闸门 / 净敞口上限这类"持久下调敞口"的机制第一次可表达。
    /// **缺省 false ⇒ 既有 run 逐位不变**（判据：`verify repro` 结构多重集全等）。
    weight_rebalance: bool,
    /// 加密：再平衡死区（占权益比例）—— `|目标−现有|/权益 ≤ 该值` ⇒ 不动手（no-op）。
    /// 只在 `--weight-rebalance` 或 `--target-portfolio` 打开时有意义；缺省 0 = 严格贴合目标。
    rebalance_tol: f64,
    /// 加密：**目标组合重设模式**（缺陷单 DEF-20261023-03 的主体，2026-10-27）。
    ///
    /// 引擎的仓位语义是"目标方向 + 一个 frac/weight，动作只在信号边沿产生"，
    /// 表达不了"每日重排的横截面组合"。打开后**账本口径**地调向目标组合：
    /// 对带 `weight` 的决策 `Δ = 权益×|w| − 当前同向市值`，
    /// `Δ>0` 补、`Δ<0` 减、`|Δ|/权益 ≤ rebalance_tol` 不动手；同一时刻的一批决策
    /// **先净减、后净增**（腾出的槽位当根复用）；`reduce_only` 在空仓上**无操作**而非拒单。
    ///
    /// 🔴 **不放宽 `max_positions`**（老板 2026-10-26 决策：红线③不自治）。
    /// **缺省 false ⇒ 与引入前逐位相同**（引擎侧所有新分支都在开关之内）。
    target_portfolio: bool,
    /// `--weight-rebalance` / `--rebalance-tol` 是否**显式给过**（异域见到即拒，
    /// 与其它域专属旗标同规矩：参数被静默吃掉 = 结论变了却无信号）
    /// A 股：成本覆盖四件套（佣金率 / 最低佣金 / 印花税 / 滑点 bp）。None = 用
    /// sim_core::portfolio::defaults（0.00025 / 5.0 / 0.0005 / 1.0）。
    ///
    /// 为什么要有（2026-10-12）：A 股路径此前 let fees = None（费率写死），于是
    /// **成本敏感性只能靠事后摊派估算**（CHESHI 的 bt/stress.py 就是那么做的、自承简化：
    /// 用笔数反推成交额、成本均摊到每天、不改成交价/股数/拒单）。
    /// 有了开关才能**用真引擎重放**做成本压力测试（费率×2/×3、滑点×2/×3），
    /// 也才能把成本归零做跨实现对拍（与加密域同款用途）。
    /// **一个都不传 ⇒ fees=None ⇒ 逐位不变**（缺省仍走 defaults）。
    commission_rate: Option<f64>,
    min_commission: Option<f64>,
    stamp_tax: Option<f64>,
    slippage_bp: Option<f64>,
    // ---- 异域旗标守卫的登记口径（2026-10-02 审查 rust-strategy-02；2026-10-26 重构）----
    //
    // 为什么需要守卫：解析层对所有旗标一视同仁，而三个引擎各读各的 ⇒ 异域旗标被**静默忽略**
    // （实测 A 股带 8 个加密旗标与不带时结果逐字节相同、rc=0）。参数被静默吃掉是最坏的一类错
    // —— 结论变了但没有任何信号。
    //
    // 🔴 **登记口径（DEF-20261026-07，2026-10-26 起）**：不再为每个旗标各开一个
    // `*_explicit: bool`（那种写法下"新加旗标忘了加标记"= 没守，且判据要靠人逐个记得写，
    // 实测就漏了 `--maint-tiers` 在 A 股/期货两格）。**唯一登记点 = `BacktestArgs.seen`**
    // （解析循环对 `--xxx` 字面量统一 insert）＋ 支持矩阵 `FLAG_SPECS`。
    // 判据是「用户**显式给过**」而不是「值非缺省」：显式传 `--leverage 1` 在 A 股里同样是
    // 错的用法，该报错而不是放行。
    /// 期货：关闭「合约掉出主力 ⇒ 平旧仓」（缺省开）
    no_roll: bool,
}

fn cmd_backtest(args: &[String]) -> ExitCode {
    let command = "backtest";
    // 子命令级 --help（2026-10-01 全项目 review 补齐）：此前 `strategy backtest --help`
    // 报「未知参数 --help」rc=2 —— AGENTS.md 的「子命令级 --help 可用（退出 0）」当时只
    // 覆盖 md_tools，而本二进制是回测的机器入口，缺 --help 会让 Agent 只能靠猜参数。
    if args.iter().any(|a| a == "-h" || a == "--help") {
        print!("{USAGE}");
        return ExitCode::SUCCESS;
    }
    match parse_backtest(args) {
        Err(e) => {
            let (code, ec) = emit::classify(&e);
            let msg = e.split_once(':').map(|(_, m)| m.trim()).unwrap_or(&e);
            // 2026-10-01 全项目 review #31：解析失败时**拿不到 a.json**（Args 没构造出来），
            // 原先一律 eprintln → `--json` 调用方在 stdout 上读不到 envelope（只剩空输出），
            // 与 CLI接口规范「--json 时 envelope 走 stdout」冲突。改为按 argv 里**是否出现
            // --json** 分流（成功路径仍按 a.json）。非 json 时保持 stderr（人读语义不变）。
            if args.iter().any(|x| x == "--json") {
                println!("{}", emit::fail(command, code, msg));
            } else {
                eprintln!("{}", emit::fail(command, code, msg));
            }
            ExitCode::from(ec)
        }
        Ok(a) => match run_backtest(&a) {
            Ok(data) => {
                if a.json {
                    println!("{}", emit::ok(command, &data));
                } else {
                    println!("{}", human_view(&data, a.top));
                }
                ExitCode::SUCCESS
            }
            Err(e) => {
                let (code, ec) = emit::classify(&e);
                let msg = e.split_once(':').map(|(_, m)| m.trim()).unwrap_or(&e);
                if a.json {
                    println!("{}", emit::fail(command, code, msg));
                } else {
                    eprintln!("[{code}] {msg}");
                }
                ExitCode::from(ec)
            }
        },
    }
}

fn parse_backtest(args: &[String]) -> Result<BacktestArgs, String> {
    let mut a = BacktestArgs {
        seen: std::collections::BTreeSet::new(),
        bars: String::new(),
        bars_intraday: String::new(),
        decisions: String::new(),
        capital: 1_000_000.0,
        size_fraction: 0.95,
        defer_max: 3,
        limit_tol: sim_core::rules::LIMIT_TOL,
        fill_mode: FillMode::NextOpen,
        sell_fill: None,
        top: 20,
        json: false,
        max_positions: 0,
        risk: String::new(),
        resume_from: String::new(),
        emit_account: String::new(),
        as_of: String::new(),
        pending_in: String::new(),
        pending_out: String::new(),
        trial: false,
        emit_state: String::new(),
        // 默认吃标准事件表；表不存在时引擎静默降级为"无事件"（旧回测行为不变）
        // 2026-10-23：改为运行时解析（ADATA_FACT_ROOT 覆盖，容器里事实层在 /data/fact）
        xdxr: crate::ca::default_dir(),
        // 默认 A 股 —— **默认值不变 = A 股路径逐位回归**（加密必须显式 --market crypto）
        market: Market::AShare,
        // 期货（`--market fut` 才用到）：规格表必填；滑点缺省 1 跳；平仓批次缺省平昨优先
        specs: String::new(),
        slippage_ticks: 1.0,
        close_pref: "prev".to_string(),
        leverage: 1.0,
        funding_rate: 0.0001,
        funding: String::new(),
        // B4c（2026-11-10）：空 = 不装周期表 ⇒ 固定费率路径按 8h（与引入前逐位相同）
        funding_periods: String::new(),
        funding_interval_h: None,
        no_funding: false,
        // None = 用 sim_core::crypto 的缺省费率（A 股路径完全不看这三个字段）
        taker_rate: None,
        maker_rate: None,
        slippage: None,
        exit_fill: None,
        liq_fee_rate: None,
        liq_forfeit_margin: false,
        no_liquidation: false,
        maint_tiers: String::new(),
        liq_fee_explicit: false,
        // 杠杆/强平口径加固（2026-10-23）：全部缺省 = 现行为（零回归）
        liq_fee_fallback: sim_core::crypto::LiqFeeFallback::Off,
        liq_partial: false,
        liq_partial_buffer: 0.05,
        max_gross_ratio: None,
        max_margin_ratio: None,
        no_margin_check: false,
        // DEF-20261110-76：缺省逐仓 = 既有行为；全仓未实现（显式给人会 rejected）
        margin_mode: MarginMode::Isolated,
        leverage_brackets: String::new(),
        symbol_filters: String::new(),
        // B1（2026-11-10）：缺省不给 ⇒ 引擎侧全 Unknown（不猜"是不是策略选的"）
        cost_provenance: None,
        // B3（2026-11-10）：缺省 = **liqprice**（成交价回到与判据自洽的理论爆仓价，
        // 触发集合与 extreme 完全相同）；`--liq-trigger extreme` 复现旧口径。
        liq_trigger: sim_core::crypto::LiqTrigger::default(),
        bar_path: engine_crypto::BarPath::Off,
        // 🔴 缺省 = **正确语义**（老板 2026-10-24 裁决：错误口径不该当缺省）。
        //    旧口径降级为 LegacyLiqFirst（`--liq-order legacy_liq_first`，仅供复现旧 run）。
        liq_order: sim_core::crypto::LiqOrder::FillFirst,
        // 观测项阈值（剧烈 bar = 振幅 > 15%）；不影响成交
        violent_bar_threshold: sim_core::crypto::VIOLENT_BAR_THRESHOLD,
        // 目标权重双向（DEF-20261022-18）：缺省关 = 既有行为
        weight_rebalance: false,
        rebalance_tol: 0.0,
        target_portfolio: false,
        // 显式标记一律从 false 起 —— 只有解析到该旗标才置位（见结构体上的说明）
        no_roll: false,
        // 换月价差缺省**开**（把连续码拼接点的假收益改回真值；见 FutCfg::roll_cost）
        roll_cost: true,
        commission_rate: None,
        min_commission: None,
        stamp_tax: None,
        slippage_bp: None,
    };
    let mut i = 0usize;
    let take = |i: &mut usize, name: &str| -> Result<String, String> {
        *i += 1;
        args.get(*i)
            .cloned()
            .ok_or_else(|| format!("bad_args: {name} 缺少值"))
    };
    while i < args.len() {
        // 先记下"这一项是不是旗标"（`take` 会把 `i` 推到值上，事后就看不出谁是旗标了）
        let seen_here = if args[i].starts_with("--") {
            Some(args[i].clone())
        } else {
            None
        };
        let k = args[i].as_str();
        match k {
            "--bars" => a.bars = take(&mut i, "--bars")?,
            "--decisions" => a.decisions = take(&mut i, "--decisions")?,
            "--capital" => {
                let v = take(&mut i, "--capital")?;
                a.capital = v
                    .parse()
                    .map_err(|_| format!("bad_args: --capital 非数字: {v}"))?;
            }
            "--size-fraction" => {
                let v = take(&mut i, "--size-fraction")?;
                a.size_fraction = v
                    .parse()
                    .map_err(|_| format!("bad_args: --size-fraction 非数字: {v}"))?;
                if !(0.0..=1.0).contains(&a.size_fraction) {
                    return Err(format!("bad_args: --size-fraction 须在 [0,1]: {v}"));
                }
            }
            "--defer-max" => {
                let v = take(&mut i, "--defer-max")?;
                a.defer_max = v
                    .parse()
                    .map_err(|_| format!("bad_args: --defer-max 非整数: {v}"))?;
            }
            "--limit-tol" => {
                let v = take(&mut i, "--limit-tol")?;
                a.limit_tol = v
                    .parse()
                    .map_err(|_| format!("bad_args: --limit-tol 非数字: {v}"))?;
            }
            "--fill-mode" => {
                let v = take(&mut i, "--fill-mode")?;
                a.fill_mode = match v.as_str() {
                    "next_open" => FillMode::NextOpen,
                    "next_close" => FillMode::NextClose,
                    "close" => FillMode::Close,
                    other => {
                        return Err(format!(
                            "bad_args: --fill-mode 须为 next_open|next_close|close: {other}"
                        ));
                    }
                };
            }
            // A 股成本覆盖四件套（2026-10-12）：量级守卫防「把 2.5% 写成 2.5」这类 1000 倍误用
            "--commission-rate" | "--min-commission" | "--stamp-tax" | "--slippage-bp" => {
                // 🔴 旗标名必须取 args[i]（此刻 i 指向旗标本身）：take 会把 i 推到**值**上，
                // 用 args[i-1] 拿到的是 argv 里的**前一项** ⇒ 四个旗标全部落进通配分支
                // 被当成 --slippage-bp（2026-10-12 自测实测：佣金×2 的费用纹丝不动、
                // 零成本的费用仍是 208.62 —— 表面上跑了，其实只有最后那个旗标生效）。
                let flag = args[i].clone();
                let v = take(&mut i, &flag)?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: {flag} 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && r >= 0.0) {
                    return Err(format!("bad_args: {flag} 须为非负的有限数，得到 {r}"));
                }
                match flag.as_str() {
                    "--commission-rate" => {
                        if r > 0.1 {
                            return Err(format!(
                                "bad_args: --commission-rate 看着像百分数（{r}）；本仓口径是**小数**（万 2.5 = 0.00025，缺省 0.00025）"
                            ));
                        }
                        a.commission_rate = Some(r);
                    }
                    "--min-commission" => {
                        if r > 100.0 {
                            return Err(format!(
                                "bad_args: --min-commission 过大（{r} 元）；缺省 5 元"
                            ));
                        }
                        a.min_commission = Some(r);
                    }
                    "--stamp-tax" => {
                        if r > 0.1 {
                            return Err(format!(
                                "bad_args: --stamp-tax 看着像百分数（{r}）；本仓口径是**小数**（现行卖出印花税 0.0005）"
                            ));
                        }
                        a.stamp_tax = Some(r);
                    }
                    _ => {
                        if r > 1000.0 {
                            return Err(format!(
                                "bad_args: --slippage-bp 过大（{r} bp）；缺省 1.0 bp"
                            ));
                        }
                        a.slippage_bp = Some(r);
                    }
                }
            }
            "--sell-fill" => {
                let v = take(&mut i, "--sell-fill")?;
                a.sell_fill = Some(match v.as_str() {
                    "next_open" => FillMode::NextOpen,
                    "next_close" => FillMode::NextClose,
                    "close" => FillMode::Close,
                    other => {
                        return Err(format!(
                            "bad_args: --sell-fill 须为 next_open|next_close|close: {other}"
                        ));
                    }
                });
            }
            "--bars-intraday" => {
                a.bars_intraday = take(&mut i, "--bars-intraday")?;
            }
            "--top" => {
                let v = take(&mut i, "--top")?;
                a.top = v
                    .parse()
                    .map_err(|_| format!("bad_args: --top 非整数: {v}"))?;
            }
            "--max-positions" => {
                let v = take(&mut i, "--max-positions")?;
                a.max_positions = v
                    .parse()
                    .map_err(|_| format!("bad_args: --max-positions 非整数: {v}"))?;
            }
            "--risk-config" => {
                a.risk = take(&mut i, "--risk-config")?;
            }
            "--resume-from" => {
                a.resume_from = take(&mut i, "--resume-from")?;
            }
            "--emit-account" => {
                a.emit_account = take(&mut i, "--emit-account")?;
            }
            "--as-of" => {
                a.as_of = take(&mut i, "--as-of")?;
            }
            "--pending-in" => {
                a.pending_in = take(&mut i, "--pending-in")?;
            }
            "--pending-out" => {
                a.pending_out = take(&mut i, "--pending-out")?;
            }
            "--trial" => a.trial = true,
            "--emit-state" => a.emit_state = take(&mut i, "--emit-state")?,
            "--xdxr" => {
                a.xdxr = take(&mut i, "--xdxr")?;
            }
            "--no-xdxr" => {
                // 🔴 `--no-xdxr` **必须同样被域守卫看见**（2026-10-02 交付评估 F8）：
                // 加密路径原先不认这个标记 ⇒ `--market crypto ... --no-xdxr` **rc=0 静默忽略**
                // —— 正是 rust-strategy-02「两域旗标互串」漏掉的第 5 个 A 股旗标。
                // 现在统一由 `seen` 登记（`--xdxr` / `--no-xdxr` 两个字面量都登记在
                // `FLAG_SPECS` 的同一条 `names` 里）⇒ 不再有"哪个臂忘了置标记"这种坑。
                a.xdxr = String::new();
            }
            "--market" => {
                let v = take(&mut i, "--market")?;
                a.market = Market::parse(&v)?;
            }
            "--specs" => {
                a.specs = take(&mut i, "--specs")?;
            }
            "--slippage-ticks" => {
                let v = take(&mut i, "--slippage-ticks")?;
                a.slippage_ticks = v
                    .parse()
                    .map_err(|_| format!("bad_args: --slippage-ticks 须为数字: {v}"))?;
                if !(a.slippage_ticks.is_finite() && a.slippage_ticks >= 0.0) {
                    return Err(format!(
                        "bad_args: --slippage-ticks 须为非负的有限数，得到 {}",
                        a.slippage_ticks
                    ));
                }
            }
            "--no-roll" => {
                a.no_roll = true;
            }
            "--roll-cost" => {
                // 2026-10-14 缺陷单 F-3 ②：换月价差（展期价差）记账开关。
                // 只认 on|off（**fail-closed**：写 true/1/yes 一律拒 —— 静默按缺省处理
                // 就是"看着生效了其实没生效"，本仓反复吃过这个亏）。
                let v = take(&mut i, "--roll-cost")?;
                a.roll_cost = match v.as_str() {
                    "on" => true,
                    "off" => false,
                    other => {
                        return Err(format!(
                            "bad_args: --roll-cost 须为 on|off，得到 {other:?}\
                             （缺省 on = 把主力连续码换月日的假收益改回真值；\
                             off 只用于逐位对拍/敏感性分析）"
                        ));
                    }
                };
            }
            "--close-pref" => {
                let v = take(&mut i, "--close-pref")?;
                if v != "prev" && v != "today" {
                    return Err(format!(
                        "bad_args: --close-pref 须为 prev|today，得到 {v:?}\
                         （各交易所对「未指定平今/平昨时先平哪个」并不一致 ⇒ 本仓不猜，必须显式给）"
                    ));
                }
                a.close_pref = v;
            }
            "--leverage" => {
                let v = take(&mut i, "--leverage")?;
                a.leverage = v
                    .parse()
                    .map_err(|_| format!("bad_args: --leverage 须为数字: {v}"))?;
                if !(a.leverage.is_finite() && a.leverage > 0.0) {
                    return Err(format!(
                        "bad_args: --leverage 须为正的有限数，得到 {}",
                        a.leverage
                    ));
                }
            }
            "--funding-rate" => {
                let v = take(&mut i, "--funding-rate")?;
                a.funding_rate = v
                    .parse()
                    .map_err(|_| format!("bad_args: --funding-rate 须为数字: {v}"))?;
            }
            "--no-funding" => a.no_funding = true,
            "--funding" => {
                a.funding = take(&mut i, "--funding")?;
            }
            // **资金费结算周期**（B4c · 加密域重构 W1，2026-11-10）：加密专属。
            //
            // `--funding-periods` = 逐符号周期表（JSON，pipeline 从库内
            // `crypto.funding_effective.period_h` 取逐符号中位数后写出）；
            // `--funding-interval-h` = **全局覆盖**（压过表；给 8 就是"回到旧口径"）。
            // 只在固定费率路径（`--funding-rate`）生效 —— 真实费率表按实际时刻结，与周期无关。
            "--funding-periods" => {
                a.funding_periods = take(&mut i, "--funding-periods")?;
            }
            "--funding-interval-h" => {
                let v = take(&mut i, "--funding-interval-h")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --funding-interval-h 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && r > 0.0) {
                    return Err(format!(
                        "bad_args: --funding-interval-h 须为正的有限数（小时），得到 {r}"
                    ));
                }
                a.funding_interval_h = Some(r);
            }
            // 加密成本覆盖（对拍/敏感性分析用；不传 = 用缺省费率）
            //
            // 🔴 **一律非负校验**（2026-10-02 交付评估 F10）：负费率会让
            // `crypto::commission` 返回负数 ⇒ 开仓 `cash -= (margin + fee)`
            // **反向加钱**（凭空增现金、rc=0、无提示）；负滑点则反向改善成交价。
            "--taker-rate" => {
                let v = take(&mut i, "--taker-rate")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --taker-rate 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && r >= 0.0) {
                    return Err(format!("bad_args: --taker-rate 须为非负的有限数，得到 {r}"));
                }
                a.taker_rate = Some(r);
            }
            "--maker-rate" => {
                let v = take(&mut i, "--maker-rate")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --maker-rate 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && r >= 0.0) {
                    return Err(format!("bad_args: --maker-rate 须为非负的有限数，得到 {r}"));
                }
                a.maker_rate = Some(r);
            }
            "--slippage" => {
                let v = take(&mut i, "--slippage")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --slippage 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && r >= 0.0) {
                    return Err(format!("bad_args: --slippage 须为非负的有限数，得到 {r}"));
                }
                a.slippage = Some(r);
            }
            "--no-liquidation" => a.no_liquidation = true,
            // **成本/资金费来源回显**（B1，2026-11-10）：只进产物，不改任何计算。
            //
            // 解析期只校验 JSON 结构/键名/取值集合（fail-closed）；"声明值与 argv 是否自洽"
            // 要等 `seen` 齐了才能查 ⇒ 在 `run_backtest_crypto` 里做（见 CostProvenance::validate_against）。
            "--cost-provenance" => {
                let v = take(&mut i, "--cost-provenance")?;
                engine_crypto::CostProvenance::from_json_str(&v)
                    .map_err(|e| format!("bad_args: --cost-provenance {e}"))?;
                a.cost_provenance = Some(v);
            }
            // 实盘保真三件套（2026-10-04）：平仓成交方式 / 强平清算费 / 是否没收残余保证金
            "--exit-fill" => {
                let v = take(&mut i, "--exit-fill")?;
                a.exit_fill = Some(sim_core::crypto::ExitFill::parse(&v)?);
            }
            "--liq-fee-rate" => {
                let v = take(&mut i, "--liq-fee-rate")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --liq-fee-rate 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && r >= 0.0) {
                    return Err(format!(
                        "bad_args: --liq-fee-rate 须为非负的有限数（占名义额），得到 {r}"
                    ));
                }
                a.liq_fee_rate = Some(r);
                a.liq_fee_explicit = true;
            }
            "--liq-forfeit-margin" => a.liq_forfeit_margin = true,
            // 目标权重双向（DEF-20261022-18，2026-10-23）：加密专属，异域见到即拒
            "--weight-rebalance" => {
                a.weight_rebalance = true;
            }
            "--rebalance-tol" => {
                let v = take(&mut i, "--rebalance-tol")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --rebalance-tol 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && (0.0..1.0).contains(&r)) {
                    return Err(format!(
                        "bad_args: --rebalance-tol 须在 [0,1)（占权益比例），得到 {r}"
                    ));
                }
                a.rebalance_tol = r;
            }
            // 目标组合重设模式（DEF-20261023-03 主体，2026-10-27）：加密专属，异域见到即拒。
            // 打开后 `weight` 决策按"账本调向目标组合"执行（超出减、不足补），
            // 且同刻一批决策**先净减后净增**（腾槽位）；死区用 `--rebalance-tol`。
            "--target-portfolio" => a.target_portfolio = true,
            // 逐符号维持保证金档位 + 强平清算费表（2026-10-15 D-MMR / D-LIQFEE）
            "--maint-tiers" => a.maint_tiers = take(&mut i, "--maint-tiers")?,
            // ---------- 杠杆/强平口径加固（2026-10-23，P0/P1） ----------
            // 全部 **加密专属**：异域见到即拒（见 run_backtest 的两处 fail-closed 白名单）。
            "--liq-fee-fallback" => {
                let v = take(&mut i, "--liq-fee-fallback")?;
                a.liq_fee_fallback = sim_core::crypto::LiqFeeFallback::parse(&v)?;
            }
            "--liq-partial" => {
                a.liq_partial = true;
            }
            // DEF-20261109-03：关掉"保证金 ≥ 维持保证金"校验（**只为对照**，缺省不关）
            "--no-margin-check" => {
                a.no_margin_check = true;
            }
            // DEF-20261110-76：保证金模式（只有加密域；isolated 已实现，cross 显式给人会 rejected）
            "--margin-mode" => {
                let v = take(&mut i, "--margin-mode")?;
                a.margin_mode = MarginMode::parse(&v)?;
            }
            "--liq-partial-buffer" => {
                let v = take(&mut i, "--liq-partial-buffer")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --liq-partial-buffer 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && (0.0..=1.0).contains(&r)) {
                    return Err(format!(
                        "bad_args: --liq-partial-buffer 须在 [0,1]（占维持保证金比例），得到 {r}"
                    ));
                }
                a.liq_partial_buffer = r;
            }
            "--notional-lev" => {
                // 🔴 2026-11-02 移除（老板裁决 A）：它名字里有 "lev" 却不是杠杆，而是 `weight` 的乘数
                //    —— 正是"杠杆"被搞混的第二来源。现在杠杆只有一个意思：交易所整数杠杆。
                //    保留这个臂**只为给出人话报错**（不认识的话会落到"未知参数"，看不出怎么办）。
                let _ = take(&mut i, "--notional-lev")?;
                return Err(
                    "bad_args: --notional-lev 已于 2026-11-02 移除（它不是杠杆，是 weight 的乘数，
                     正是「杠杆」被搞混的来源之一）。要放大名义请改用：
                     · 策略写 `frac`（保证金 = 权益 × frac）+ `leverage`（整数）⇒ 名义 = 保证金 × 杠杆；
                     · 或直接把 `weight` 抬到目标倍数（名义 = 权益 × weight）。"
                        .to_string(),
                );
            }
            "--max-gross-ratio" => {
                let v = take(&mut i, "--max-gross-ratio")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --max-gross-ratio 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && r > 0.0) {
                    return Err(format!(
                        "bad_args: --max-gross-ratio 须为正的有限数，得到 {r}"
                    ));
                }
                a.max_gross_ratio = Some(r);
            }
            "--max-margin-ratio" => {
                let v = take(&mut i, "--max-margin-ratio")?;
                let r: f64 = v
                    .parse()
                    .map_err(|_| format!("bad_args: --max-margin-ratio 须为数值，得到 {v:?}"))?;
                if !(r.is_finite() && r > 0.0) {
                    return Err(format!(
                        "bad_args: --max-margin-ratio 须为正的有限数，得到 {r}"
                    ));
                }
                a.max_margin_ratio = Some(r);
            }
            "--leverage-brackets" => {
                a.leverage_brackets = take(&mut i, "--leverage-brackets")?;
            }
            "--symbol-filters" => {
                a.symbol_filters = take(&mut i, "--symbol-filters")?;
            }
            "--liq-trigger" => {
                let v = take(&mut i, "--liq-trigger")?;
                a.liq_trigger = sim_core::crypto::LiqTrigger::parse(&v)?;
            }
            // B5（2026-11-10）：bar 内 4 腿路径 + 价格触发型出场价位（stop_px/tp_px 列）。
            // **缺省 off** ⇒ 完全走既有单点成交路径（零回归）。
            "--bar-path" => {
                let v = take(&mut i, "--bar-path")?;
                a.bar_path = engine_crypto::BarPath::parse(&v)?;
            }
            // DEF-20261024-02（2026-10-24）：本根 bar 内「强平」与「开盘撮合」的先后。
            // **缺省 `fill_first` = 正确语义**（老板 2026-10-24 裁决）；`legacy_liq_first`
            // 是 2026-10-24 之前的历史口径，**只为复现旧 run 保留**（stderr 会警告）。
            // 别名 `--liq-vs-fill-order` = 缺陷单 §5 的原始提法。
            "--liq-order" | "--liq-vs-fill-order" => {
                let v = take(&mut i, "--liq-order")?;
                a.liq_order = sim_core::crypto::LiqOrder::parse(&v)?;
            }
            // 观测项阈值（剧烈 bar = 振幅 > 它）：只影响产物 `fill_slippage_exposure`，不影响成交
            "--violent-bar-threshold" => {
                let v = take(&mut i, "--violent-bar-threshold")?;
                let r: f64 = v.parse().map_err(|_| {
                    format!("bad_args: --violent-bar-threshold 须为数值，得到 {v:?}")
                })?;
                if !(r.is_finite() && (0.0..1.0).contains(&r)) {
                    return Err(format!(
                        "bad_args: --violent-bar-threshold 须在 [0,1)（振幅占比），得到 {r}"
                    ));
                }
                a.violent_bar_threshold = r;
            }
            "--json" => a.json = true,
            other if other.starts_with('-') => {
                return Err(format!("bad_args: 未知参数 {other}"));
            }
            other => return Err(format!("bad_args: 未预期的位置参数 {other}")),
        }
        if let Some(f) = seen_here {
            a.seen.insert(f);
        }
        i += 1;
    }
    if a.bars.is_empty() {
        return Err("bad_args: 缺少 --bars".into());
    }
    if a.decisions.is_empty() {
        return Err("bad_args: 缺少 --decisions".into());
    }
    if a.capital <= 0.0 {
        return Err("bad_args: --capital 须为正".into());
    }
    if a.trial && a.emit_state.is_empty() {
        return Err("bad_args: --trial 须配合 --emit-state <dir>".into());
    }
    // 参数被静默吃掉是最坏的一类错（本项目反复踩过）：缓冲区只在开部分强平时有意义
    if a.seen.contains("--liq-partial-buffer") && !a.liq_partial {
        return Err(
            "bad_args: --liq-partial-buffer 只在 --liq-partial 打开时有意义（拒绝静默忽略）".into(),
        );
    }
    Ok(a)
}

// ══════════════════════════════════════════════════════════════════════════════
// 旗标 × 市场域 **支持矩阵**（唯一真相 —— DEF-20261026-07，2026-10-26）
// ══════════════════════════════════════════════════════════════════════════════
//
// 为什么要有这张表：原先三个域各有一条**手写**的「本域不接受哪些旗标」数组
// （52 旗标 × 3 域 = 156 格），而测试只覆盖 2 格 ⇒ 实测出 `--maint-tiers` 喂
// A 股/期货 **rc=0 静默忽略**（同族旗标里 `--liq-order` 却守住了）。这不是"又忘了一格"，
// 是**表靠手写维护、没有任何穷举判据**：每加一个旗标就有 3 格需要人记得去守。
//
// 现在：支持矩阵只在本表声明一次，三条域守卫由 [`check_flag_domains`] **生成**；
// 穷举判据 = `tests::every_flag_is_effective_or_bad_args_in_every_market`
// （52 旗标 × 3 域逐格「要么支持、要么 bad_args」，不允许第三种结果）
// ＋ `tests::every_parse_arm_flag_is_declared_in_flag_specs`（解析层新增旗标却没登记 ⇒ 变红）。
//
// ⚠️ 判据是「**用户显式给过**」而不是「值非缺省」：显式传 `--leverage 1` 在 A 股里同样是
// 错的用法，该报错而不是放行（2026-10-02 `rust-strategy-02` 定的口径，别退化）。
// ⚠️ 本表**只加不猜**：一个旗标在某域"没有对应语义"才填 false；"暂时没实现但语义成立"
// （如期货的 `weight`）也填 false —— 静默忽略比报错危险得多，缺的能力走功能单。

/// 一个 CLI 旗标在三个市场域的支持情况
struct FlagSpec {
    /// 报错文案里显示的名字（别名用 ` / ` 连接，如 `--liq-order / --liq-vs-fill-order`）
    name: &'static str,
    /// 解析层认的**全部**字面量（含别名）；`given` 的判据 = argv 里出现过任意一个
    names: &'static [&'static str],
    ashare: bool,
    crypto: bool,
    fut: bool,
    /// 穷举回归用的探测值（`None` = 开关型旗标，不取值）
    /// —— **只在 `tests::every_flag_is_effective_or_bad_args_in_every_market` 里读**，
    /// 生产路径不用（所以非 test 编译期允许它"未被读取"；删了它穷举用例就没法构造 argv）。
    #[cfg_attr(not(test), allow(dead_code))]
    probe: Option<&'static str>,
    /// 探测时**必须先给的**其它旗标（解析层的连带校验，如 `--liq-partial-buffer`
    /// 只在 `--liq-partial` 打开时有意义；`--trial` 必须配 `--emit-state`）—— 同上，只在回归里读
    #[cfg_attr(not(test), allow(dead_code))]
    pre: &'static [&'static str],
    /// 拒绝时挂在旗标名后的附加说明（`""` = 不额外解释，靠域尾文案）
    note: &'static str,
}

impl FlagSpec {
    fn supports(&self, m: Market) -> bool {
        match m {
            Market::AShare => self.ashare,
            Market::Crypto => self.crypto,
            Market::Fut => self.fut,
        }
    }

    /// 「谁支持它」的中文标签 —— 用于文案里的「**X 专属**旗标」
    fn support_label(&self) -> &'static str {
        match (self.ashare, self.crypto, self.fut) {
            (true, true, true) => "通用",
            (true, true, false) => "A 股/加密",
            (true, false, true) => "A 股/期货",
            (false, true, true) => "加密/期货",
            (true, false, false) => "A 股",
            (false, true, false) => "加密",
            (false, false, true) => "期货",
            (false, false, false) => "无",
        }
    }

    fn given(&self, seen: &std::collections::BTreeSet<String>) -> bool {
        self.names.iter().any(|n| seen.contains(*n))
    }
}

/// **旗标 × 市场域支持矩阵**（唯一真相；改这里就等于改守卫，没有第二处）
/// **已移除的旗标**（2026-11-02 起）：仍出现在 [`FLAG_SPECS`] 里（否则"旗标↔接线"对拍会断），
/// 但解析层**只报错不生效**。凡是要遍历矩阵做"能不能解析/有没有接线"的判据，都要跳过它们 ——
/// 跳过的理由写在 `REMOVED_FLAGS` 旁边，而不是散在测试里。
pub const REMOVED_FLAGS: &[&str] = &["--notional-lev"];

static FLAG_SPECS: &[FlagSpec] = &[
    // ---------- 三个域都支持 ----------
    FlagSpec {
        name: "--bars",
        names: &["--bars"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("x.parquet"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--decisions",
        names: &["--decisions"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("y.parquet"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--capital",
        names: &["--capital"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("100000"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--size-fraction",
        names: &["--size-fraction"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("0.5"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--fill-mode",
        names: &["--fill-mode"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("next_open"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--max-positions",
        names: &["--max-positions"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("10"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--emit-state",
        names: &["--emit-state"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("tmp_state"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--trial",
        names: &["--trial"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: None,
        pre: &["--emit-state", "tmp_state"],
        note: "",
    },
    FlagSpec {
        name: "--top",
        names: &["--top"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("5"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--json",
        names: &["--json"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: None,
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--market",
        names: &["--market"],
        ashare: true,
        crypto: true,
        fut: true,
        probe: Some("ashare"),
        pre: &[],
        note: "",
    },
    // ---------- A 股专属 ----------
    FlagSpec {
        name: "--defer-max",
        names: &["--defer-max"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("3"),
        pre: &[],
        note: "涨跌停顺延是 A 股规则（加密 7×24；期货有涨跌停但无「顺延」语义）",
    },
    FlagSpec {
        name: "--limit-tol",
        names: &["--limit-tol"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("0.01"),
        pre: &[],
        note: "涨跌停判定容差 · A 股专属",
    },
    FlagSpec {
        name: "--sell-fill",
        names: &["--sell-fill"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("next_open"),
        pre: &[],
        note: "A 股停牌/跌停顺延下的卖出成交方式 · 加密/期货无此规则",
    },
    FlagSpec {
        name: "--xdxr",
        names: &["--xdxr"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("tmp_xdxr"),
        pre: &[],
        note: "除权除息会计层 · 加密/期货无复权概念",
    },
    FlagSpec {
        name: "--no-xdxr",
        names: &["--no-xdxr"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: None,
        pre: &[],
        note: "同上 —— 关掉除权除息会计层 · 加密/期货本就没有",
    },
    FlagSpec {
        name: "--commission-rate",
        names: &["--commission-rate"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("0.00025"),
        pre: &[],
        note: "A 股佣金率 · 加密用 --taker-rate/--maker-rate，期货用规格表三档",
    },
    FlagSpec {
        name: "--min-commission",
        names: &["--min-commission"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("5"),
        pre: &[],
        note: "A 股最低佣金 · 加密/期货无此概念",
    },
    FlagSpec {
        name: "--stamp-tax",
        names: &["--stamp-tax"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("0.0005"),
        pre: &[],
        note: "A 股印花税 · 加密/期货无此税种",
    },
    FlagSpec {
        name: "--slippage-bp",
        names: &["--slippage-bp"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("1"),
        pre: &[],
        note: "A 股按 bp 计滑点 · 加密用 --slippage（比例），期货用 --slippage-ticks（跳）",
    },
    FlagSpec {
        name: "--risk-config",
        names: &["--risk-config"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("{}"),
        pre: &[],
        note: "风控 P2 目前只在 A 股/ETF 落地，加密/期货的规则尚未实现",
    },
    FlagSpec {
        name: "--resume-from",
        names: &["--resume-from"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("acc.json"),
        pre: &[],
        note: "P3 账户续跑只在 A 股落地（`Pf` 快照格式与加密/期货的账本不通用）",
    },
    FlagSpec {
        name: "--emit-account",
        names: &["--emit-account"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("acc.json"),
        pre: &[],
        note: "同上 —— `Pf` 全精度账户 dump · 加密/期货账本格式不通用",
    },
    FlagSpec {
        name: "--as-of",
        names: &["--as-of"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("20261001"),
        pre: &[],
        note: "P6 模拟盘（逐日推进 + 挂单跨日）只在 A 股落地，加密/期货引擎未接挂单机制",
    },
    FlagSpec {
        name: "--pending-in",
        names: &["--pending-in"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("pending_in.json"),
        pre: &[],
        note: "同上 —— 跨日挂单只在 A 股落地",
    },
    FlagSpec {
        name: "--pending-out",
        names: &["--pending-out"],
        ashare: true,
        crypto: false,
        fut: false,
        probe: Some("pending_out.json"),
        pre: &[],
        note: "同上 —— 跨日挂单只在 A 股落地",
    },
    // ---------- A 股/加密（期货没有分钟快照机制）----------
    FlagSpec {
        name: "--bars-intraday",
        names: &["--bars-intraday"],
        ashare: true,
        crypto: true,
        fut: false,
        probe: Some("z.parquet"),
        pre: &[],
        note: "期货的分钟粒度直接物化成 bars 即可",
    },
    // ---------- 加密专属 ----------
    FlagSpec {
        name: "--leverage",
        names: &["--leverage"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("3"),
        pre: &[],
        note: "",
    },
    // 账户级闸（2026-11-02 P3）：总量口径只在加密域有意义（A股/期货没有交易所杠杆与保证金占用）
    FlagSpec {
        name: "--max-gross-ratio",
        names: &["--max-gross-ratio"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("1.6"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--max-margin-ratio",
        names: &["--max-margin-ratio"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("1.0"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--funding-rate",
        names: &["--funding-rate"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("0.0001"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--funding",
        names: &["--funding"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("f.parquet"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--no-funding",
        names: &["--no-funding"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: None,
        pre: &[],
        note: "",
    },
    // B4c（加密域重构 W1，2026-11-10）：**资金费结算周期**两件 —— 加密专属。
    // 答"它凭什么是加密专属"：资金费是永续合约特有的成本项，A 股没有、期货走手续费；
    // 且"周期 4h/8h/1h 三档"这件事只有加密域的 `funding_effective.period_h` 有真值。
    FlagSpec {
        name: "--funding-periods",
        names: &["--funding-periods"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("fp.json"),
        pre: &[],
        note: "",
    },
    // B5（加密域重构 W3，2026-11-10）：bar 内 4 腿路径 —— 加密专属。
    // 凭什么加密专属：A 股/ETF 是日频/T+1、期货引擎各自有撮合假设，只有加密是
    // 分钟级永续（价位触发型出场 + 强平都需要 bar 内路径）。
    FlagSpec {
        name: "--bar-path",
        names: &["--bar-path"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("off"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--funding-interval-h",
        names: &["--funding-interval-h"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("8"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--taker-rate",
        names: &["--taker-rate"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("0.0005"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--maker-rate",
        names: &["--maker-rate"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("0.0002"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--slippage",
        names: &["--slippage"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("0.0005"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--exit-fill",
        names: &["--exit-fill"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("maker"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--liq-fee-rate",
        names: &["--liq-fee-rate"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("0.01"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--liq-forfeit-margin",
        names: &["--liq-forfeit-margin"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: None,
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--no-liquidation",
        names: &["--no-liquidation"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: None,
        pre: &[],
        note: "",
    },
    // 🔴 本格就是 2026-10-26 实测漏掉的两格（喂 A 股/期货曾 rc=0 静默忽略）——
    //    期货**有**保证金/强平概念，用户传逐符号档位表会以为在约束强平，实际完全未建模。
    FlagSpec {
        name: "--maint-tiers",
        names: &["--maint-tiers"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("tiers.json"),
        pre: &[],
        note: "逐符号维持保证金档位只有加密永续引擎消费；期货的保证金率走 `--specs`（品种级 margin_rate），别混用",
    },
    FlagSpec {
        name: "--weight-rebalance",
        names: &["--weight-rebalance"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: None,
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--rebalance-tol",
        names: &["--rebalance-tol"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("0.01"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--target-portfolio",
        names: &["--target-portfolio"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: None,
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--liq-fee-fallback",
        names: &["--liq-fee-fallback"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("off"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--liq-partial",
        names: &["--liq-partial"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: None,
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--liq-partial-buffer",
        names: &["--liq-partial-buffer"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("0.05"),
        pre: &["--liq-partial"],
        note: "",
    },
    FlagSpec {
        name: "--no-margin-check",
        names: &["--no-margin-check"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: None,
        pre: &[],
        note: "（只用于重跑历史口径做对照；缺省 = 校验开启）",
    },
    // DEF-20261110-76（保证金模式）：只有加密域有这个概念。
    // `isolated`（缺省）= 既有行为、逐符号强平；`cross`（全仓）**未实现** ⇒ 引擎入口 rejected，
    // 不是静默按逐仓算（见 run_backtest_crypto 开头那段）。
    FlagSpec {
        name: "--margin-mode",
        names: &["--margin-mode"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("isolated"),
        pre: &[],
        note: "isolated = 逐仓已实现；cross = 全仓未实现，显式给了会 rejected，不会静默按逐仓算",
    },
    // B1（加密域重构 W0，2026-11-10）：成本/资金费**来源回显**。
    // 加密专属 —— 这三个成本模型（maker/taker、逐符号档位、按结算时刻的资金费）只有加密域有；
    // A 股/期货的成本走 `--commission-rate` 那一套（`fees`），没有"来源是哪一档"这个维度。
    FlagSpec {
        name: "--cost-provenance",
        names: &["--cost-provenance"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("{\"exit_fill\":\"Config\"}"),
        pre: &[],
        note: "（只写进产物、不改任何计算；不传 ⇒ 全 Unknown）",
    },
    // ⚠️ 2026-11-02 已移除（只保留"认识它并给出人话报错"的能力）：见 `parse_backtest` 的同名臂。
    //    保留在矩阵里是为了让"旗标 → 引擎接线"的对拍仍然逐条可见（否则它会变成幽灵参数）。
    FlagSpec {
        name: "--notional-lev",
        names: &["--notional-lev"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("1"),
        pre: &[],
        note: "已移除（只报错）",
    },
    FlagSpec {
        name: "--leverage-brackets",
        names: &["--leverage-brackets"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("brackets.json"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--symbol-filters",
        names: &["--symbol-filters"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("filters.json"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--liq-trigger",
        names: &["--liq-trigger"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("extreme"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--liq-order / --liq-vs-fill-order",
        names: &["--liq-order", "--liq-vs-fill-order"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("fill_first"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--violent-bar-threshold",
        names: &["--violent-bar-threshold"],
        ashare: false,
        crypto: true,
        fut: false,
        probe: Some("0.15"),
        pre: &[],
        note: "",
    },
    // ---------- 期货专属 ----------
    FlagSpec {
        name: "--specs",
        names: &["--specs"],
        ashare: false,
        crypto: false,
        fut: true,
        probe: Some("specs.parquet"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--slippage-ticks",
        names: &["--slippage-ticks"],
        ashare: false,
        crypto: false,
        fut: true,
        probe: Some("1"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--no-roll",
        names: &["--no-roll"],
        ashare: false,
        crypto: false,
        fut: true,
        probe: None,
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--roll-cost",
        names: &["--roll-cost"],
        ashare: false,
        crypto: false,
        fut: true,
        probe: Some("on"),
        pre: &[],
        note: "",
    },
    FlagSpec {
        name: "--close-pref",
        names: &["--close-pref"],
        ashare: false,
        crypto: false,
        fut: true,
        probe: Some("prev"),
        pre: &[],
        note: "",
    },
];

/// 市场域的中文名（文案用）
fn market_label(m: Market) -> &'static str {
    match m {
        Market::AShare => "A 股",
        Market::Crypto => "加密",
        Market::Fut => "期货",
    }
}

/// 各域尾文案：说清"为什么这些参数在本域没有语义"＋"该怎么改"。
///
/// 文案错了等于没拒 —— 所以每条都要点名**该改去哪**，而不是只说"不支持"。
fn flag_guard_tail(m: Market) -> &'static str {
    match m {
        Market::AShare => {
            "A 股没有杠杆/资金费/强平/整手保证金概念，这些参数此前被**静默忽略**、\
             结果与不传时逐字节相同。要么去掉它们，要么加 `--market crypto`（或 `--market fut`）。"
        }
        Market::Crypto => {
            "加密 7×24、无涨跌停/停牌/复权/除权除息、无三档手续费/整手/换月，\
             这些参数在本域没有对应语义。要么去掉它们，要么把 `--market` 改回 `ashare`（或 `fut`）。"
        }
        Market::Fut => {
            "期货的口径是**整手 / 三档手续费 / 品种保证金率 / 按 tick 滑点**，\
             这些参数没有对应语义（此前会静默忽略 ⇒ 结论变了却无任何信号）。\
             要么去掉它们，要么改回 `--market ashare|crypto`。"
        }
    }
}

/// **账户续跑 / 模拟盘五件**（P3 `--resume-from`/`--emit-account`、P6 `--as-of`/`--pending-*`）：
/// 语义在四个域都成立，但**只在 A 股/ETF 实现**（`Pf` 全精度快照与加密/期货的账本不通用）。
///
/// DEF-20261110-93：这些旗标在 crypto/fut 上**不是"参数用法错"**，是"本域未实现" ⇒ 必须
/// fail-closed 报 `rejected`（rc=1）并点名缺什么能力，**不许**退化 `bad_args`（rc=2 会让人
/// 以为旗标名/取值写错了），更不许静默忽略。
pub const ACCOUNT_LOOP_FLAGS: &[&str] = &[
    "--resume-from",
    "--emit-account",
    "--as-of",
    "--pending-in",
    "--pending-out",
];

/// **域守卫**：本市场域不支持、但用户显式给了的旗标 ⇒ 默认 `bad_args`（rc=2）。
///
/// 例外（DEF-20261110-93）：[`ACCOUNT_LOOP_FLAGS`] 是**能力缺口**（语义成立、本域未实现）
/// ⇒ `rejected`（rc=1），文案说清"未实现"而不是"专属旗标"。
///
/// 判据（穷举测试逐格钉住）：**要么生效、要么 fail-closed**（bad_args 或 rejected），
/// 不存在第三种结果"rc=0 但没生效" —— 那正是 2026-10-26 实测到的 `--maint-tiers`。
fn check_flag_domains(a: &BacktestArgs) -> Result<(), String> {
    let bad: Vec<&FlagSpec> = FLAG_SPECS
        .iter()
        .filter(|s| !s.supports(a.market) && s.given(&a.seen))
        .collect();
    if bad.is_empty() {
        return Ok(());
    }
    // ① 纯能力缺口（全是账户续跑五件）⇒ rejected（rc=1），不是 bad_args。
    let unimplemented: Vec<&FlagSpec> = bad
        .iter()
        .copied()
        .filter(|s| ACCOUNT_LOOP_FLAGS.contains(&s.name))
        .collect();
    if unimplemented.len() == bad.len() {
        let names = unimplemented
            .iter()
            .map(|s| s.name)
            .collect::<Vec<_>>()
            .join(" / ");
        return Err(format!(
            "rejected: {names} 在 {} 域（`--market {}`）**未实现账户续跑**（不是参数错误）：\
             P3 全精度账户快照 / P6 逐日模拟盘（挂单跨日）目前只落地在 A 股/ETF —— `Pf` 快照与\
             加密/期货的账本（保证金 / 资金费 / 批次 / 强平）格式不通用。要跑这个域请去掉这些旗标；\
             补齐能力见缺陷单 DEF-20261110-93。",
            market_label(a.market),
            market_flag_value(a.market)
        ));
    }
    // ② 混合（另有真正的语义不适用）⇒ 仍按 bad_args 报全部，避免"只差能力"的误读。
    // 按「谁支持它」分组：一次报清（而不是报第一个就返回 —— 否则用户改一个跑一次）
    let mut groups: Vec<(&'static str, Vec<String>)> = Vec::new();
    for s in &bad {
        let label = s.support_label();
        let item = if s.note.is_empty() {
            s.name.to_string()
        } else {
            format!("{}（{}）", s.name, s.note)
        };
        match groups.iter_mut().find(|(l, _)| *l == label) {
            Some((_, v)) => v.push(item),
            None => groups.push((label, vec![item])),
        }
    }
    let lines: Vec<String> = groups
        .into_iter()
        .map(|(label, items)| format!("{} 是 **{label}专属**旗标", items.join(" / ")))
        .collect();
    Err(format!(
        "bad_args: {}，不能用于 {}回测（`--market {}`）：{}",
        lines.join("；"),
        market_label(a.market),
        market_flag_value(a.market),
        flag_guard_tail(a.market)
    ))
}

/// `--market` 的规范取值（文案里让调用侧能直接抄）
fn market_flag_value(m: Market) -> &'static str {
    match m {
        Market::AShare => "ashare",
        Market::Crypto => "crypto",
        Market::Fut => "fut",
    }
}

/// 从挂单文件（JSON 数组）peek 出标的名 —— 只读 `ts_code` 字段，不做完整解析
/// （完整解析与 fail-closed 在 `engine::run`；这里失败只当"没有额外标的"）。
///
/// 为什么要 peek：`Store` 建 `codes`/`day_close` 时要一次把标的全给全（2026-10-21 审查 A3），
/// 而 Store 在 `engine::run` **之前**就打开了。
fn peek_pending_codes(path: &str) -> Vec<String> {
    let Ok(txt) = std::fs::read_to_string(path) else {
        return Vec::new();
    };
    let Ok(arr) = serde_json::from_str::<Vec<serde_json::Value>>(&txt) else {
        return Vec::new();
    };
    arr.iter()
        .filter_map(|v| v.get("ts_code").and_then(|x| x.as_str()))
        .map(|s| s.to_string())
        .collect()
}

/// 从账户快照（`Pf::snapshot_full` 的 dump）peek 出持仓标的名 —— 同上，只读不用全解析。
fn peek_account_codes(path: &str) -> Vec<String> {
    let Ok(txt) = std::fs::read_to_string(path) else {
        return Vec::new();
    };
    let Ok(v) = serde_json::from_str::<serde_json::Value>(&txt) else {
        return Vec::new();
    };
    v.pointer("/portfolio/positions")
        .and_then(|p| p.as_object())
        .map(|m| m.keys().cloned().collect())
        .unwrap_or_default()
}

/// **无强平域**（A 股/期货）的 `fill_slippage_exposure` 占位块（DEF-20261024-02 判据④）。
///
/// 老板 2026-10-24 的原话是「三域都能生成，无强平域给 0 或 null，不许崩」——
/// 消费侧因此可以**同一把尺子**拿这个键：`applicable=false` 说明"本域没有强平，
/// 开盘撮合 vs 强平的次序问题不存在"，而不是"观测了但发现 0 笔"。
/// 数字一律给 0 / `null`（**不编**：A 股/期货的引擎里根本没有这条路径）。
fn fill_slip_not_applicable(domain: &str) -> serde_json::Value {
    json!({
        "applicable": false,
        "domain": domain,
        "threshold": sim_core::crypto::VIOLENT_BAR_THRESHOLD,
        "rule": "violent bar = (high - low) / open > threshold",
        "n_close_fills": 0u64,
        "violent_bar_fills_n": 0u64,
        "violent_bar_fills_share": serde_json::Value::Null,
        "note": "本域**无强平**（没有杠杆/爆仓）⇒「开盘撮合 vs 强平」的次序问题不存在，该观测项不适用；给 0/null 而不是编一个数",
    })
}

// ════════════════════════════════════════════════════════════════════════════════════
// 三域共用的产物装配（DEF-20261026-12）
//
// 缺陷原形（2026-10-26 出单）：`perf` / `stats` 在三个域里**各抄一份**（合 1,172 行），
// 于是同名不同义：
//   · 卖出笔数：A 股叫 `sells`，加密/期货叫 `closes` ⇒ `human_view` 落到 A 股版式
//     按 `stats.sells` 读，**期货的"卖出"恒 0**（静态推断，本轮实跑确证）；
//   · `stats.decisions`：A股/加密 = `trades + rejects`，期货 = `decisions_total`；
//   · `total_fees` 精度 2 位 vs 4 位（各自域的成本量级不同，**这条保留**）；
//   · `perf` 块三段逐字节相同 —— 三份拷贝的病不是"多打几行"，而是"改一处忘两处"，
//     且没有任何判据会红。
//
// 处置口径（与「契约冻结清单」同款纪律：**只加键、不改义**，3,904 个历史 run 仍可比）：
//   · `sells` **三域都给**（新键）；加密/期货的旧键 `closes` 原样保留一个周期；
//   · `decisions` 的**值**一个都不动（改义会毁掉历史可比性），改为在产物里带
//     `decisions_semantics` —— 同名不同义从引擎侧就**机器可读**，消费侧不必靠域猜；
//   · `perf` 收敛到 [`perf_json`] 一处装配（源码级判据 `perf_block_is_assembled_once`）。
// ════════════════════════════════════════════════════════════════════════════════════

/// **`perf` 块的唯一装配点**（DEF-20261026-12 判据②）：三域共用 ⇒ 产出逐字节相同。
///
/// 判据 `perf_block_is_assembled_once` 用 `include_str!("main.rs")` 数 `"total_return"`
/// 的出现次数，**必须是 1** —— 谁再把这段抄回某个域，判据当场红。
fn perf_json(m: &sim_core::perf::Metrics) -> serde_json::Value {
    json!({
        "total_return": sim_core::fmt::round_n(m.total_return, 6),
        "annualized": sim_core::fmt::round_n(m.annualized, 6),
        "max_drawdown": sim_core::fmt::round_n(m.max_drawdown, 6),
        "sharpe": sim_core::fmt::round_n(m.sharpe, 4),
        "annual_days": m.annual_days, "obs": m.obs,
        // 🔴 DEF-20261110-85（2026-11-30）：**三域共有**的"权益曾穿零"标记。
        //    此前只有加密域在 `crypto.bankrupt` 里报（A 股/ETF 拿不到任何提示，而它们与
        //    加密共用同一套 `perf::metrics` ⇒ 穿零后 annualized/MDD 同样会变成垃圾数）。
        //    本字段在**唯一装配点**加 ⇒ 三域产物逐字同名（判据 `perf_block_is_assembled_once`）。
        "equity_negative": m.equity_negative,
    })
}

/// `stats.decisions` 的**语义标记**（三域同名不同义，见本段开头的处置口径）。
///
/// A 股/加密：`trades + rejects`（加密另有 `decisions_real` —— 强平不对应决策、
/// 且一条决策成交后复查强平会产生 2 笔成交，故该口径在强平过的 run 里必然虚高）；
/// 期货：`decisions_total`（决策行数，`holds` 单独计）。
const DECISIONS_SEMANTICS_TRADES_REJECTS: &str = "trades + rejects";
const DECISIONS_SEMANTICS_DECISIONS_TOTAL: &str = "decisions_total";

/// **卖出/平仓笔数**的规范读取：`sells ← sells | closes`（DEF-20261026-12）。
///
/// 为什么要兼容 `closes`：3,904 个历史 run 的 `metrics.stats` 里加密/期货只有 `closes`，
/// 而人读视图与下游报告都可能回放旧产物。新产物两个键都有（同值），旧产物靠这条别名。
fn stats_sells(stats: &serde_json::Value) -> Option<u64> {
    stats
        .get("sells")
        .or_else(|| stats.get("closes"))
        .and_then(serde_json::Value::as_u64)
}

/// 人读视图里的卖出笔数：**缺失时写「—」而不是编 0**（"没有这个量"与"一笔都没卖"是两件事）。
fn sells_disp(stats: &serde_json::Value) -> String {
    match stats_sells(stats) {
        Some(n) => n.to_string(),
        None => "—".into(),
    }
}

fn run_backtest(a: &BacktestArgs) -> Result<serde_json::Value, String> {
    // 🔴 bars 内存阀的**覆盖口**（DEF-20261025-02，2026-10-25）：在三个域分派**之前**
    // 解析一次 ——
    //  ① 非法 `ADATA_BAR_ROWS_LIMIT`（0/负数/非数字/空串/超硬上限/非 UTF-8）立刻
    //     `bad_args`（rc=2），三域一致，且不会"跑了几分钟才发现"；
    //  ② 这里也是"这一轮放宽过"的唯一 stderr 播报点（`bar_rows_limit` 内 Once 去重，
    //     bars/intraday 两处调用只打一行）；
    //  ③ 生效值进 `--json` 的 `data.bars_rows`（**缺省也写**，`source=default`），
    //     让"缺省"与"显式放宽"事后可判（只记数值分辨不出来）。
    let lim = input::bar_rows_limit()?;
    let mut data = run_backtest_domains(a, &lim)?;
    if let Some(o) = data.as_object_mut() {
        o.insert("bars_rows".to_string(), lim.to_json());
    }
    Ok(data)
}

/// 三个域的实际分派与撮合 —— 与 `run_backtest` 拆分只为让**内存阀解析/留痕**
/// 只有一处（`run_backtest`），域逻辑一行未改。
fn run_backtest_domains(
    a: &BacktestArgs,
    lim: &input::BarRowsLimit,
) -> Result<serde_json::Value, String> {
    // 市场域分派：加密走独立引擎（`engine_crypto`），A 股走原路径。
    // **两条路径零共享代码**（除数据结构与 Store 读取）—— 见 `Market` 的注释。
    //
    // 🔴 **域守卫 = 唯一入口（`FLAG_SPECS` 驱动）** —— DEF-20261026-07（2026-10-26）：
    //    这里原先是**三条手写数组**（各自维护"本域不接受哪些旗标"，52 旗标 × 3 域 = 156 格），
    //    实测（2026-10-26 同一台机）抓出 `--maint-tiers` 喂 A 股/期货 ⇒ **rc=0 静默忽略**，
    //    而同族的 `--liq-order` 却守住了。根因不是"忘了一格"，是**没有穷举判据的表**。
    //    现在支持矩阵只在 `FLAG_SPECS` 声明一次，三个域走**同一套判断**
    //    （不存在"某个域忘了加分支"这种失败模式），穷举判据 =
    //    `tests::every_flag_is_effective_or_bad_args_in_every_market`（52 × 3 逐格）。
    check_flag_domains(a)?;
    if a.market == Market::Crypto {
        return run_backtest_crypto(a);
    }
    if a.market == Market::Fut {
        return run_backtest_fut(a);
    }
    let intraday_path = if a.bars_intraday.is_empty() {
        None
    } else {
        Some(a.bars_intraday.as_str())
    };
    // 🔴 2026-10-21 审查 A3：**挂单标的**与**段初持仓标的**不在决策文件里，而
    //    `codes`/`day_close` 原先只按决策文件重建 ⇒ 权益漏市值、涨跌停判定跳过、
    //    除权事件被 `filter_codes` 丢掉。开库前先 peek 出标的名交给 `open_ex_codes`。
    //    peek 失败**不在这里报错**（真正的解析在 engine::run 里 fail-closed）。
    let extra_codes = {
        let mut v: Vec<String> = Vec::new();
        if !a.pending_in.is_empty() {
            v.extend(peek_pending_codes(&a.pending_in));
        }
        if !a.resume_from.is_empty() {
            v.extend(peek_account_codes(&a.resume_from));
        }
        v.sort();
        v.dedup();
        v
    };
    let store = Store::open_ex_codes(&a.bars, &a.decisions, intraday_path, &extra_codes)?;
    let intraday = match intraday_path {
        None => None,
        // DEF-20261025-02：原先这里写死 `15_000_000`（与 bars 阀的常量各写一处），
        // 现在与 bars 阀**共用同一个来源**（`input::bar_rows_limit`，解析已在
        // `run_backtest` 做过、`lim` 就是那次的结果）⇒ 不设环境变量时逐位不变。
        Some(_) => Some(store.load_intraday_inmem(lim.limit, &[])?),
    };
    let cfg = Cfg {
        capital: a.capital,
        size_fraction: a.size_fraction,
        defer_max: a.defer_max,
        limit_tol: a.limit_tol,
        fill_mode: a.fill_mode,
        sell_fill: a.sell_fill,
        max_positions: a.max_positions,
        emit_state: if a.emit_state.is_empty() {
            None
        } else {
            Some(a.emit_state.clone())
        },
        // 空串 = --no-xdxr（关闭会计层）；路径不存在由 ca::load 静默降级
        xdxr: if a.xdxr.is_empty() {
            None
        } else {
            Some(a.xdxr.clone())
        },
        // A 股成本覆盖（2026-10-12）：四个开关**任一显式给过**才构造 fees 对象；
        // 一个都不给 ⇒ None ⇒ pf_of 回落 defaults ⇒ **与改造前逐位不变**。
        fees: {
            if a.commission_rate.is_none()
                && a.min_commission.is_none()
                && a.stamp_tax.is_none()
                && a.slippage_bp.is_none()
            {
                None
            } else {
                let mut m = serde_json::Map::new();
                if let Some(v) = a.commission_rate {
                    m.insert("commission_rate".to_string(), serde_json::json!(v));
                }
                if let Some(v) = a.min_commission {
                    m.insert("min_commission".to_string(), serde_json::json!(v));
                }
                if let Some(v) = a.stamp_tax {
                    m.insert("stamp_tax".to_string(), serde_json::json!(v));
                }
                if let Some(v) = a.slippage_bp {
                    m.insert("slippage_bp".to_string(), serde_json::json!(v));
                }
                Some(serde_json::Value::Object(m))
            }
        },
        // 风控（P2，2026-10-19）：空串 ⇒ None ⇒ 引擎内所有风控检查短路（旧 run 逐位不变）
        risk: engine::parse_risk_cfg(&a.risk)?,
        // 账户续跑（P3 地基，2026-10-19）：空串 ⇒ None ⇒ 从零开始（旧 run 逐位不变）
        resume_from: if a.resume_from.is_empty() {
            None
        } else {
            Some(a.resume_from.clone())
        },
        emit_account: if a.emit_account.is_empty() {
            None
        } else {
            Some(a.emit_account.clone())
        },
        // 行情截断 / 挂单跨日（P6 模拟盘，2026-10-19）：空串 ⇒ None ⇒ 旧行为逐位不变
        as_of: if a.as_of.is_empty() {
            None
        } else {
            Some(a.as_of.clone())
        },
        pending_in: if a.pending_in.is_empty() {
            None
        } else {
            Some(a.pending_in.clone())
        },
        pending_out: if a.pending_out.is_empty() {
            None
        } else {
            Some(a.pending_out.clone())
        },
    };
    // ---------- P6：分钟快照截断（`--as-of`）----------
    let intraday = match (intraday, cfg.as_of.as_deref()) {
        (None, _) => None,
        (Some(m), None) => Some(m),
        (Some(mut m), Some(as_of)) => {
            for v in m.values_mut() {
                let n = v.partition_point(|b| b.date.as_str() <= as_of);
                v.truncate(n);
            }
            Some(m)
        }
    };
    let s = engine::run(&store, intraday.as_ref(), &cfg)?;

    let eq_vals: Vec<f64> = s.equity.iter().map(|(_, _, v)| *v).collect();
    let m = sim_core::perf::metrics(&eq_vals, a.capital);

    // 交易统计（与绩效互补：胜率/盈亏比属"交易口径"，仍由本层基于明细算，不与 sim_train 报表冲突）
    let mut wins = 0.0;
    let mut losses = 0.0;
    let mut sells = 0.0;
    for t in &s.trades {
        if let Some(p) = t.pnl {
            sells += 1.0;
            if p > 0.0 {
                wins += 1.0;
            } else {
                losses += 1.0;
            }
        }
    }

    let trades_json: Vec<serde_json::Value> = s
        .trades
        .iter()
        .map(|t| {
            json!({
                "decision_time": t.decision_time, "ts_code": t.ts_code, "time": t.time,
                "date": t.date, "side": t.side, "qty": t.qty,
                "price": sim_core::fmt::round_n(t.price, 6),
                "gross": sim_core::fmt::round_n(t.gross, 2),
                "fee": sim_core::fmt::round_n(t.fee, 2),
                "pnl": t.pnl.map(|v| sim_core::fmt::round_n(v, 2)),
                "defers": t.defers, "note": t.note,
            })
        })
        .collect();
    let rejects_json: Vec<serde_json::Value> = s
        .rejects
        .iter()
        .map(|r| {
            json!({"decision_time": r.decision_time, "ts_code": r.ts_code,
                   "side": r.side, "reason": r.reason})
        })
        .collect();
    let equity_json: Vec<serde_json::Value> = s
        .equity
        .iter()
        .map(|(d, _, v)| json!([d, sim_core::fmt::round_n(*v, 4)]))
        .collect();

    // 风控可观测账（P2，2026-10-19）：未启用时 enabled=false + 全零 ⇒ 与旧产物只差一个字段
    let risk_json = json!({        "enabled": s.risk.enabled,
        "equity_basis": s.risk.equity_basis,
        "rejects": s.risk.rejects as u64,
        "halted_at": s.risk.halted_at,
        "equity_peak": sim_core::fmt::round_n(s.risk.equity_peak, 4),
        "equity_last": sim_core::fmt::round_n(s.risk.equity_last, 4),
        "events": s.risk.events.iter().map(|e| json!({
            "time": e.time, "date": e.date, "ts_code": e.ts_code,
            "rule": e.rule, "detail": e.detail,
        })).collect::<Vec<_>>(),
    });
    let state_json = s.state.as_ref().map(|st| {
        json!({"dir": st.dir, "trades": st.trades, "positions": st.positions,
               "equity_days": st.equity_days})
    });
    // 续跑账户快照（P3 地基）：未给 `--emit-account` 时为 null —— 旧产物只差这一个字段
    let account_json = match &s.account_path {
        Some(p) => json!(p),
        None => serde_json::Value::Null,
    };
    let final_eq = eq_vals.last().copied().unwrap_or(a.capital);
    // 除权除息会计层可观测账（验收看 corporate_actions_applied / pei_skipped）
    let ca = &s.ca;
    let ca_json = json!({
        "corporate_actions_applied": ca.applied,
        "events_loaded": ca.events_loaded,
        "dividends": sim_core::fmt::round_n(ca.dividends, 2),
        "send_shares": sim_core::fmt::round_n(ca.send_shares, 4),
        "pei_applied": ca.pei_applied,
        "pei_shares": sim_core::fmt::round_n(ca.pei_shares, 4),
        "pei_cash": sim_core::fmt::round_n(ca.pei_cash, 2),
        "pei_skipped": ca.pei_skipped,
        "path": ca.path,
    });
    // A 股成本四件套**实际生效值** + 覆盖清单（2026-10-12）。
    // 在 json! 之外算好：宏里塞方法链/条件数组会报 "no rules expected ."（实测踩到）。
    // 为什么要回显：成本假设会改变结论（加密域实测平仓口径差 3pp）——
    // 产物里看不见"这笔费用按什么费率算的"就无法复现与追责。
    let mut fees_overridden: Vec<&str> = Vec::new();
    if a.commission_rate.is_some() {
        fees_overridden.push("commission_rate");
    }
    if a.min_commission.is_some() {
        fees_overridden.push("min_commission");
    }
    if a.stamp_tax.is_some() {
        fees_overridden.push("stamp_tax");
    }
    if a.slippage_bp.is_some() {
        fees_overridden.push("slippage_bp");
    }
    let fees_json = json!({
        "commission_rate": a.commission_rate
            .unwrap_or(sim_core::portfolio::defaults::COMMISSION_RATE),
        "min_commission": a.min_commission
            .unwrap_or(sim_core::portfolio::defaults::MIN_COMMISSION),
        "stamp_tax": a.stamp_tax.unwrap_or(sim_core::portfolio::defaults::STAMP_TAX),
        "slippage_bp": a.slippage_bp.unwrap_or(sim_core::portfolio::defaults::SLIPPAGE_BP),
        "overridden": fees_overridden,
    });
    Ok(json!({
        "config": {"capital": a.capital, "size_fraction": a.size_fraction,
                   "defer_max": a.defer_max, "limit_tol": a.limit_tol,
                   "max_positions": a.max_positions, "trial": a.trial,
                   "xdxr": a.xdxr,
                   // A 股成本四件套**实际生效值**（2026-10-12）：缺省来自
                   // sim_core::portfolio::defaults；overridden 列出用户显式覆盖了哪几项。
                   // 为什么要回显：成本假设会改变结论（加密域实测平仓口径差 3pp），
                   // 产物里看不见"这笔费用是按什么费率算的"就无法复现与追责。
                   "fees": fees_json},
        // 观测项**占位**（DEF-20261024-02，老板 2026-10-24「三域都能生成、无强平域给 0 或 null、
        // 不许崩」）：A 股没有杠杆/爆仓 ⇒「开盘撮合 vs 强平」的次序问题不存在。字段名与加密域
        // `crypto.fill_slippage_exposure` 对齐（同一把尺子），`applicable=false` 说明为何是 0/null。
        "fill_slippage_exposure": fill_slip_not_applicable("ashare"),
        "perf": perf_json(&m),
        "stats": {
            "decisions": (s.trades.len() + s.rejects.len()) as u64,
            // `decisions` 的语义标记（DEF-20261026-12）：同名不同义的三个量必须机器可读
            "decisions_semantics": DECISIONS_SEMANTICS_TRADES_REJECTS,
            "trades": s.trades.len() as u64,
            "rejects": s.rejects.len() as u64,
            "sells": sells as u64, "wins": wins as u64, "losses": losses as u64,
            "win_rate": if sells > 0.0 { wins / sells } else { 0.0 },
            "total_fees": sim_core::fmt::round_n(s.pf_fees, 2),
            "cash_final": sim_core::fmt::round_n(s.cash_final, 2),
            "equity_final": sim_core::fmt::round_n(final_eq, 2),
            "equity_points": s.equity.len() as u64,
            "codes": store.codes().len() as u64,
            // 权益 mark 沿用往日收盘的 (标的×日) 次数（>0 = 持仓期内有标的当日无 bar，
            // 如停牌；权益按 mark-to-last 估值）。2026-10-01 新增，让该降级可见。
            "equity_carry_days": s.equity_carry_days as u64,
            // 权益横轴并入的越界成交日数（>0 = 有成交落在日线快照之外，原会静默漏账）
            "equity_days_extended": s.equity_days_extended as u64,
        },
        "corporate_actions": ca_json,
        "risk": risk_json,
        "account": account_json,
        "state": state_json,
        "trades": trades_json,
        "rejects": rejects_json,
        "equity": equity_json,
        // **未建模清单**（DEF-20261110-59，2026-11-11）：顶层数组，逐条写清"为什么"未建模。
        // 与 `fut.unmodeled` / `crypto.costs.unmodeled` 同一条纪律（口径近似必须显式回显），
        // 但三域清单**语义不同、不许互相抄**（正本说明见 `engine::unmodeled`）。
        // 只加键、不改既有键 ⇒ 旧消费者行为不变；`reports.py` 会落进 metrics.json/report.md。
        "unmodeled": engine::unmodeled(&cfg),
    }))
}

/// 资金费**结算间隔**口径告警（`null` = 无需告警）—— 2026-10-15 缺陷单 D-FUNDIDX 的产物字段。
///
/// 判据（**能红**）：
/// - `fixed` 路径下若观测到的间隔中位数**不是 8h**（多数符号偏离）⇒ 告警
///   （⚠️ B4c 之后 fixed 路径**按各符号真实周期结算**，这条只在"没拿到周期、退回 8h 槽位"时才有意义；
///   真正该报的是 `crypto.funding_period.assumed_8h_symbols`，见 `funding_period_warning`）；
/// - `real` 路径下若各符号间隔**不一致**（有的 4h 有的 8h）⇒ 提示"别拿单一 8h 口径比两次 run"。
///
/// 为什么必须报出来：真实费率路径本身就按表的**实际时刻**逐笔结（口径没错），
/// 错的是**消费侧的比较** —— 把 4h 符号的 run 与 8h 符号的 run 放同一张表里比年化。
/// **逐标的资金费分解**（DEF-20261022-20）：按 |净支出| 降序取前 10，带占比与结算笔数。
///
/// 为什么要有它（不是"多打点信息"）：`funding_paid` 只有总数时，复核者无法区分
/// ①"符号/单位写反了一个数量级" 与 ②"某一只小票在极端贴水期被长期持有"。
/// 2026-10-22 的 OOS 基线正是 ②（LABUSDT 一只 = 94%，持仓期内价格从 1.62 涨到 8.89、
/// 期间 1h 一结、单次费率 −0.1%~−2%），而当时**没有任何字段能让这件事可见**，
/// 于是被反复当成 ① 查（三版独立复算、差 6~7.5 倍）。
///
/// 口径：`paid` 与 `funding_paid` 同号（正=净支出 / 负=净收）；`share` = paid / funding_paid
/// （总数非 0 时才有）；`settlements` = 该标的实际结算笔数。
fn funding_top_json(by_symbol: &BTreeMap<String, (f64, u32)>, total: f64) -> serde_json::Value {
    if by_symbol.is_empty() {
        return serde_json::Value::Null;
    }
    let mut v: Vec<(&String, &(f64, u32))> = by_symbol.iter().collect();
    v.sort_by(|a, b| {
        b.1.0
            .abs()
            .partial_cmp(&a.1.0.abs())
            .unwrap_or(std::cmp::Ordering::Equal)
            // 同额时按符号名定序 —— 让产物可复现（不依赖 BTreeMap 之外的顺序）
            .then_with(|| a.0.cmp(b.0))
    });
    let items: Vec<serde_json::Value> = v
        .into_iter()
        .take(10)
        .map(|(k, (paid, n))| {
            json!({
                "symbol": k,
                "paid": sim_core::fmt::round_n(*paid, 4),
                "settlements": *n,
                "share": if total != 0.0 {
                    json!(sim_core::fmt::round_n(paid / total, 6))
                } else {
                    serde_json::Value::Null
                },
            })
        })
        .collect();
    json!(items)
}

/// 读 `--funding-periods` 指向的 JSON（B4c · 加密域重构 W1，2026-11-10）。
///
/// 文件契约：`{ "SYMBOL": 小时数, … }`；顶层**以 `_` 开头的键忽略**（允许带 `_meta`）；
/// 也接受 `{"symbols": {…}}` 包一层（与 `--symbol-filters` 同形，pipeline 两侧都能写）。
///
/// **fail-closed**：路径不存在 / 坏 JSON / 值不是数值 / 小时数不在 (0, 24] ⇒ `bad_args`。
/// 不静默丢弃符号 —— 丢一个符号就等于让它的资金费退回 8h 假设而没人知道。
fn load_funding_periods(path: &str) -> Result<BTreeMap<String, f64>, String> {
    let mut out: BTreeMap<String, f64> = BTreeMap::new();
    if path.trim().is_empty() {
        return Ok(out); // 旧调用形态：不装表 ⇒ 固定费率路径按 8h（与引入前逐位相同）
    }
    let p = std::path::Path::new(path);
    if !p.exists() {
        return Err(format!(
            "bad_args: --funding-periods 路径不存在：{path}（pipeline 会写 <run>/inputs/\
             funding_periods.json；手工跑请给一个 {{symbol: 小时}} 的 JSON）"
        ));
    }
    let raw = std::fs::read_to_string(p)
        .map_err(|e| format!("bad_args: 读资金费周期表失败（{path}）：{e}"))?;
    let v: serde_json::Value = serde_json::from_str(&raw)
        .map_err(|e| format!("bad_args: 资金费周期表不是合法 JSON（{path}）：{e}"))?;
    let obj = match v.get("symbols").and_then(|s| s.as_object()) {
        Some(o) => o,
        None => v
            .as_object()
            .ok_or_else(|| format!("bad_args: 资金费周期表须为 {{symbol: 小时}} 对象（{path}）"))?,
    };
    for (k, val) in obj {
        if k.starts_with('_') {
            continue; // `_meta` 等元信息，不是符号
        }
        let h = val.as_f64().ok_or_else(|| {
            format!("bad_args: 资金费周期表 {k} 的值不是数值：{val}（须为小时数）")
        })?;
        if !(h.is_finite() && h > 0.0 && h <= 24.0) {
            return Err(format!(
                "bad_args: 资金费周期表 {k} 的小时数须在 (0,24]，得到 {h}"
            ));
        }
        out.insert(k.clone(), h);
    }
    Ok(out)
}

/// **口径世代代号**（`g1` / `g2`）—— 判据 = **本轮实际生效的平仓成交方式**。
///
/// 背景（PLAN §3.2 S3 + §6.2 规则 2/4）：`报告\回测\crypto_*` 里混着几代口径的读数，
/// "哪两个 run 能比"以前没有任何判据管。B1 把代号写进产物，B2/B3/B4c 落地即换代（2026-11-10）：
///
/// | 代号 | 定义 | 生效 |
/// |:--|:--|:--|
/// | `g1` | 平仓 **maker** 2bp（参考实现缺省）· 强平成交价默认 extreme · 资金费按 8h 槽位（fixed 路径） | 2026-10-02 ~ 2026-11-09 |
/// | `g2` | 平仓 **taker** 5bp（实盘 100% MARKET）· 强平成交价 = 理论爆仓价（liqprice）· fixed 路径按逐符号真实周期 | 2026-11-10 起 |
///
/// **为什么只用 `exit_fill` 一个字段判定**：`taker` 是 g2 才可能出现的值（g1 的 1,977 个
/// 历史 run 里 **0 个** taker，只读扫描实测）⇒ 单值足够区分；而 `maker` 的 run（显式
/// `--exit-fill maker` 复现旧口径）其四签名组合已全部登记在 `g1` 名下 ⇒ 归 `g1` 才能与
/// 门禁「加密口径代数」的推导值一致（那边按四字段推导，本字段是权威值；**不一致即判红**）。
fn generation_of(exit_fill: sim_core::crypto::ExitFill) -> &'static str {
    match exit_fill {
        sim_core::crypto::ExitFill::Maker => "g1",
        sim_core::crypto::ExitFill::MakerNoSlip | sim_core::crypto::ExitFill::Taker => "g2",
    }
}

fn funding_interval_warning(intervals: &BTreeMap<String, f64>, mode: &str) -> serde_json::Value {
    if intervals.is_empty() {
        return serde_json::Value::Null;
    }
    let n = intervals.len() as f64;
    let n_off_8h = intervals
        .values()
        .filter(|v| (**v - 8.0).abs() > 0.5)
        .count();
    let uniq: std::collections::BTreeSet<i64> =
        intervals.values().map(|v| (v * 100.0) as i64).collect();
    let msg = if mode == "fixed" && n_off_8h as f64 > n / 2.0 {
        format!(
            "固定费率路径按 8h（3 次/天）结，但表里 {n_off_8h}/{n} 个符号的中位结算间隔不是 8h \
             ⇒ 这些符号的持仓成本被低估（改用 --funding 真实费率表可消除）"
        )
    } else if mode == "real" && uniq.len() > 1 {
        format!(
            "本轮涉及 {} 种结算间隔（{:?}，单位 0.01h）—— 跨 run 比较年化前先对齐口径",
            uniq.len(),
            uniq
        )
    } else {
        return serde_json::Value::Null;
    };
    json!(msg)
}

/// 加密回测：走 `engine_crypto`，产出**与 A 股同形**的 envelope
/// （`config`/`perf`/`stats`/`trades`/`rejects`/`equity`），外加一个 `crypto` 块。
///
/// 刻意保持同形的原因：下游（`pipeline.py` 的产物封装、`reports.py` 的复现三枚 sha）
/// 只需读同一批字段名；差异体现在**取值口径**（年化 365、`qty` 为小数、
/// `config.market="crypto"`）与额外的 `crypto` 块，而不是换一套 schema。
/// `--funding`（真实费率表）与**结算周期旗标**互斥的判定 → 冲突时返回 `bad_args:` 文案。
///
/// 🔴 DEF-20261110-74（2026-11-30）：`--funding-interval-h` / `--funding-periods` 只在
/// **固定费率路径**（`--funding-rate`）被读：`engine_crypto.rs::apply_funding()` 的
/// `Some(table) = funding` 分支按表里**实际结算时刻**逐笔结（`st <= t` 且 `st > last_t`），
/// 与"周期假设"无关 ⇒ 真实费率路径下这两个旗标**收下不改行为**，且旧实现连提示都没有。
/// 那与本项目"静默忽略即缺陷"的纪律相反（先例 DEF-20261026-07：`--maint-tiers` 喂 A 股曾 rc=0），
/// 而资金费在加密策略里是**可交易收益来源** ⇒ "以为改了周期其实没改"的读数代价高。
///
/// 口径（**fail-closed**，与跨域守卫同款）：真实费率 + 任一周期旗标 ⇒ `bad_args`（rc=2），
/// 文案里点名是哪个旗标、为什么无效、两条合法路径各是什么。
/// 纯函数 ⇒ 单测直接钉（`tests::funding_period_flags_conflict_with_real_rate_path`）。
/// `pipeline.py` 不会踩到：周期旗标只在 `elif _frate is not None`（固定费率）分支拼进 argv
/// （`apps/strategy/pipeline.py:2154-2184`）。
fn funding_period_flag_conflict(
    funding: &str,
    funding_interval_h: Option<f64>,
    funding_periods: &str,
) -> Option<String> {
    if funding.is_empty() {
        return None; // 固定费率/无资金费路径：周期旗标**就在这里生效**，不拦
    }
    let mut bad: Vec<&str> = Vec::new();
    if funding_interval_h.is_some() {
        bad.push("--funding-interval-h");
    }
    if !funding_periods.is_empty() {
        bad.push("--funding-periods");
    }
    if bad.is_empty() {
        return None;
    }
    let names = bad.join(" / ");
    Some(format!(
        "bad_args: {names} 与 --funding（真实费率表）同时给出 —— 真实费率路径按表里的\
         **实际结算时刻**逐笔结（`funding_time` 游标，(last_t, t] 半开区间），与结算周期假设无关\
         ⇒ {names} 在该路径下**没有任何效果**（旧版本静默忽略，DEF-20261110-74 起拒跑）。\
         二选一：① 去掉 {names}（用库内真实费率，最准）；\
         ② 去掉 --funding、改给 --funding-rate <每次结算的费率>（固定费率敏感性分析，\
         此时周期旗标才被读取；不给周期则自动用 crypto.funding_effective.period_h 的逐符号中位数）。\
         产物侧光谱：真实费率路径的 crypto.funding_interval.source 恒为 not_applicable。"
    ))
}

/// `data.risk_switches`：**风控关闭开关**的实际状态回显（DEF-20261110-96，2026-11-30）。
///
/// 病灶（缺陷单原文）：`--no-margin-check` / `--no-liquidation` 能把「初始保证金 ≥ 维持保证金」
/// 的校验和**强平本身**关掉，而旧产物只在 `crypto.margin_check.enabled` / `crypto.liquidation.*`
/// 两格里有痕迹、`strategy verdict` 也不看它们 ⇒ 一份"关掉风控"的漂亮读数与交付读数**同形**，
/// 事后无法从 run 目录区分 —— 那正是"把已知缺陷登记成豁免"的入口。
///
/// 口径（**只加回显与判据，不动任何阈值/规则**）：
///   · 两个开关各自给 `given`（调用方是否**显式**给过该旗标）与 `enabled`（该风控**是否生效**）；
///   · `caliber`：任一开关打开 ⇒ `control`（对照口径，**不得作为交付依据**）；否则 `delivery`；
///   · `deliverable`：`caliber == "delivery"` 的布尔镜像（消费侧读一个键就够）。
fn risk_switches_json(
    cfg: &engine_crypto::CryptoCfg,
    seen: &std::collections::BTreeSet<String>,
) -> serde_json::Value {
    let control = cfg.no_margin_check || !cfg.liquidation_enabled;
    json!({
        "no_margin_check": {
            "given": seen.contains("--no-margin-check"),
            // `enabled` = **该风控生效中**（旗标打开 ⇒ enabled=false）
            "enabled": !cfg.no_margin_check,
            "flag": "--no-margin-check",
            "rule": "初始保证金(名义额/杠杆) ≥ 维持保证金 ⇒ 拒单（开仓即强平）",
        },
        "no_liquidation": {
            "given": seen.contains("--no-liquidation"),
            "enabled": cfg.liquidation_enabled,
            "flag": "--no-liquidation",
            "rule": "触及强平价 ⇒ 强制平仓",
        },
        "caliber": if control { "control" } else { "delivery" },
        "deliverable": !control,
        "note": if control {
            "对照口径：本轮关掉了风控校验/强平 ⇒ 读数只用于敏感性/对照，**不得作为交付依据**\
             （交付读数须两个 enabled 均为 true）"
        } else {
            "交付口径：两个风控开关均未打开"
        },
    })
}

fn run_backtest_crypto(a: &BacktestArgs) -> Result<serde_json::Value, String> {
    // 🔴 DEF-20261110-76：全仓（cross）**未实现** ⇒ fail-closed（`rejected`，rc=1）。
    //    绝不静默按逐仓算 —— 那会让全仓策略的强平次数/亏损与实盘不可比，而产物里看不出来。
    //    为什么不做 cross：实盘容器已强制 ISOLATED 并回读校验（`apps\live_crypto\binance_um.py`），
    //    老板 2026-11-10 按 P-4 选项 A 拍板"只建模逐仓"；建模一个跑不到的模式 = 假口径。
    if a.margin_mode == MarginMode::Cross {
        return Err(
            "rejected: 全仓（cross）保证金模式未实现：本引擎只建模逐仓（isolated）—— 全仓需要\
             「跨标的共享保证金池 + 账户级强平」，与逐仓的逐符号强平是两套口径；且实盘容器已强制 \
             ISOLATED（`apps\\live_crypto\\binance_um.py` 回读校验，老板 2026-11-10 按 P-4 选项 A 拍板）。\
             未实现前**不会**静默按逐仓算（那会让全仓策略的强平次数/亏损与实盘不可比）：\
             去掉 `--margin-mode cross` 或改 `isolated`；能力/口径见缺陷单 DEF-20261110-76。"
                .into(),
        );
    }
    if !a.bars_intraday.is_empty() {
        return Err(
            "bad_args: crypto 路径不支持 --bars-intraday（加密只有一层快照；\
             分钟粒度请直接物化 bars 为该频率）"
                .into(),
        );
    }
    // 🔴 DEF-20261110-74：真实费率路径 + 结算周期旗标 ⇒ **fail-closed**（旧行为是静默忽略）。
    //    放在 Store 打开**之前**：参数错就该立刻 rc=2，不该先去读盘/建内存。
    if let Some(msg) =
        funding_period_flag_conflict(&a.funding, a.funding_interval_h, &a.funding_periods)
    {
        return Err(msg);
    }
    // 加密状态三件套**已支持**（2026-10-02）：走单开的 `state_crypto.rs`
    // —— 列契约与 A 股不同（`size` 为 f64、有 `direction`、无 T+1/整手/涨跌停/复权）。
    let store = Store::open_ex(&a.bars, &a.decisions, None)?;
    // 🔴 B1（加密域重构 W0，2026-11-10）：**成本/资金费来源回显**。
    //    `--cost-provenance` 只在解析期校验过 JSON 结构；"声明的来源与 argv 到底给没给"
    //    必须等 `seen` 齐了才能查 ⇒ 在这里做一致性校验（fail-closed：产物不许自相矛盾）。
    //    不给 ⇒ 全 `Unknown`（引擎不猜"这个值是不是策略选的"）。
    // ⚠️ 未标注的项**不补**成 `EngineDefault`：调用方没说的是"不知道"，不是"用的缺省"
    //    —— 把 Unknown 说成 EngineDefault 正是本批要消灭的那类谎言。
    let cost_prov = match a.cost_provenance.as_deref() {
        Some(s) => engine_crypto::CostProvenance::from_json_str(s)?,
        None => engine_crypto::CostProvenance::unknown(),
    };
    cost_prov.validate_against(&a.seen)?;
    let cfg = engine_crypto::CryptoCfg {
        capital: a.capital,
        size_fraction: a.size_fraction,
        fill_mode: a.fill_mode,
        max_positions: a.max_positions,
        leverage: a.leverage,
        taker_rate: a.taker_rate.unwrap_or(sim_core::crypto::TAKER_RATE),
        maker_rate: a.maker_rate.unwrap_or(sim_core::crypto::MAKER_RATE),
        slippage: a.slippage.unwrap_or(sim_core::crypto::SLIPPAGE),
        // B2（2026-11-10）：缺省 = `ExitFill::default()` = **taker**（唯一真相在 sim_core）
        exit_fill: a.exit_fill.unwrap_or_default(),
        liq_fee_rate: a
            .liq_fee_rate
            .unwrap_or(sim_core::crypto::LIQUIDATION_FEE_RATE),
        liq_forfeit_margin: a.liq_forfeit_margin,
        funding_periods: load_funding_periods(&a.funding_periods)?,
        funding_interval_h: a.funding_interval_h,
        maint_tiers: if a.maint_tiers.is_empty() {
            None
        } else {
            Some(a.maint_tiers.clone())
        },
        liq_fee_explicit: a.liq_fee_explicit,
        // 杠杆/强平口径加固（2026-10-23）：缺省 = 现行为（详见各字段注释）
        liq_fee_fallback: a.liq_fee_fallback,
        liq_partial: a.liq_partial,
        liq_partial_buffer: a.liq_partial_buffer,
        max_gross_ratio: a.max_gross_ratio,
        max_margin_ratio: a.max_margin_ratio,
        // DEF-20261109-03：缺省 false = "保证金 ≥ 维持保证金"校验**开启**
        no_margin_check: a.no_margin_check,
        leverage_brackets: if a.leverage_brackets.is_empty() {
            None
        } else {
            Some(a.leverage_brackets.clone())
        },
        symbol_filters: if a.symbol_filters.is_empty() {
            None
        } else {
            Some(a.symbol_filters.clone())
        },
        liq_trigger: a.liq_trigger,
        // DEF-20261024-02（2026-10-24）：缺省 fill_first = 正确语义；legacy 仅复现旧 run
        liq_order: a.liq_order,
        bar_path: a.bar_path,
        violent_bar_threshold: a.violent_bar_threshold,
        // 目标权重双向（DEF-20261022-18，2026-10-23）：缺省关 ⇒ 既有 run 逐位不变
        weight_rebalance: a.weight_rebalance,
        rebalance_tol: a.rebalance_tol,
        // 目标组合重设模式（DEF-20261023-03 主体）：缺省关 ⇒ 既有 run 逐位不变
        target_portfolio: a.target_portfolio,
        // B1（2026-11-10）：成本/资金费来源回显 —— **只记录，不参与计算**
        cost_provenance: cost_prov,
        funding_rate: a.funding_rate,
        funding: if a.funding.is_empty() {
            None
        } else {
            Some(a.funding.clone())
        },
        funding_enabled: !a.no_funding,
        liquidation_enabled: !a.no_liquidation,
        emit_state: if a.emit_state.is_empty() {
            None
        } else {
            Some(a.emit_state.clone())
        },
    };
    let s = engine_crypto::run(&store, &cfg)?;

    // ⚠️ 年化天数 **365**（加密 7×24）；A 股是 244 —— 用错会让夏普差 22%
    let eq_vals: Vec<f64> = s.equity.iter().map(|(_, _, v)| *v).collect();
    let m = sim_core::perf::metrics_with_days(
        &eq_vals,
        a.capital,
        f64::from(engine_crypto::bars_per_year()),
    );

    let (mut wins, mut losses, mut closes) = (0.0, 0.0, 0.0);
    for t in &s.trades {
        if let Some(p) = t.pnl {
            closes += 1.0;
            if p > 0.0 {
                wins += 1.0;
            } else {
                losses += 1.0;
            }
        }
    }

    let trades_json: Vec<serde_json::Value> = s
        .trades
        .iter()
        .map(|t| {
            json!({
                "decision_time": t.decision_time, "symbol": t.symbol, "time": t.time,
                "date": t.date, "action": t.action, "side": t.side,
                // ⚠️ size 是**小数**（A 股的 qty 是整数）—— 消费侧别按整数解析
                "size": sim_core::fmt::round_n(t.size, 6),
                "price": sim_core::fmt::round_n(t.price, 6),
                "fee": sim_core::fmt::round_n(t.fee, 6),
                "pnl": t.pnl.map(|v| sim_core::fmt::round_n(v, 4)),
                "note": t.note,
            })
        })
        .collect();
    let rejects_json: Vec<serde_json::Value> = s
        .rejects
        .iter()
        .map(|r| {
            json!({"decision_time": r.decision_time, "symbol": r.symbol,
                   "side": r.side, "reason": r.reason})
        })
        .collect();
    let equity_json: Vec<serde_json::Value> = s
        .equity
        .iter()
        .map(|(d, _, v)| json!([d, sim_core::fmt::round_n(*v, 4)]))
        .collect();

    let final_eq = eq_vals.last().copied().unwrap_or(a.capital);

    // 资金费口径（2026-10-02 接真实费率时新增）：
    // ⚠️ 原先无论哪条路径都拿**配置里的固定费率**算年化 —— 走 `--funding` 真实费率时
    //    那个数字是编的（跟实际付了多少毫无关系）。改为：
    //      real  → 按**实际实现**算：实付 / 平均权益 × (365 / 天数)
    //      fixed → 保留原口径（配置费率 × 3 × 365，那是"若全年维持该费率"的意思）
    //      off   → 0
    let (funding_mode, funding_annualized) = if a.no_funding {
        ("off", 0.0)
    } else if !a.funding.is_empty() {
        let days = s.equity.len().saturating_sub(1) as f64;
        let mean_eq = if eq_vals.is_empty() {
            0.0
        } else {
            eq_vals.iter().sum::<f64>() / eq_vals.len() as f64
        };
        let v = if days > 0.0 && mean_eq > 0.0 {
            s.funding_paid / mean_eq / days * 365.0
        } else {
            0.0
        };
        ("real", v)
    } else {
        ("fixed", {
            // B4c（2026-11-10）：年化按**本轮实际生效的结算周期**算，而不是写死 ×3×365。
            // 优先级 = 显式覆盖 > 逐符号观测中位数 > 8h 假设（与结算次数同一套来源）。
            let iv = cfg
                .funding_interval_h
                .or_else(|| s.funding_period_obs.median_h())
                .unwrap_or(sim_core::crypto::FUNDING_INTERVAL_HOURS);
            sim_core::crypto::annualize_funding_with_interval(a.funding_rate, iv)
        })
    };
    // 本轮 fixed 路径的"代表周期"（产物回显用；8h = 退回假设）
    let funding_effective_period_h = cfg
        .funding_interval_h
        .or_else(|| s.funding_period_obs.median_h())
        .unwrap_or(sim_core::crypto::FUNDING_INTERVAL_HOURS);
    // fixed 路径的**周期来源**（`observed` / `override` / `assumed_8h`）—— B4c 的核心回显：
    // "自动读库"若变成静默改数，这一格与 `assumed_8h_symbols` 会当场露馅。
    let funding_period_source = if funding_mode == "fixed" {
        s.funding_period_obs
            .source(cfg.funding_interval_h.is_some())
    } else {
        "not_applicable" // real 路径按表里真实时刻逐笔结，与"周期假设"无关
    };
    let funding_interval_mode = match funding_mode {
        "real" => "observed",
        "off" => "off",
        // fixed：周期是观测来的 / 显式覆盖的 / 还是退回 8h 假设（B4c 拆成三档）
        _ => funding_period_source,
    };
    let funding_period_warning =
        if funding_mode == "fixed" && !s.funding_period_obs.assumed_8h.is_empty() {
            let names: Vec<String> = s
                .funding_period_obs
                .assumed_8h
                .iter()
                .take(10)
                .cloned()
                .collect();
            json!(format!(
                "固定费率路径：{} 个符号**没有结算周期记录** ⇒ 按 8h 假设结（{}）—— \
             这些符号若真是 4h/1h 周期，资金费成本会被低估；用 --funding 真实费率表可消除",
                s.funding_period_obs.assumed_8h.len(),
                names.join(", ")
            ))
        } else {
            funding_interval_warning(&s.funding_intervals_h, funding_mode)
        };

    // 未建模清单（**随本轮输入动态生成**，见 `costs.unmodeled` 的注释）
    //
    // 🔴 2026-10-23（杠杆体系）：清单里"是否还在"必须由**本轮实际生效的输入**决定，
    //    否则"未建模"四个字会与实际口径相反（本项目 2026-10-15 已因同类问题判红过一次）：
    //    · 开了 `--liq-partial` ⇒ 移出 `liquidation_partial_reduce`（但把"减仓规则是
    //      本仓建模假设"写进 `liquidation_partial.rule`，不许让人误以为是交易所逐位复刻）；
    //    · 给了 `--symbol-filters` 且本轮涉及的符号**全覆盖** ⇒ 移出 `step_tick_min_notional`；
    //    · 给了 `--leverage-brackets` 且全覆盖 ⇒ 移出 `leverage_bracket_per_symbol`
    //      （本轮新增的条目，只在没给/没覆盖时出现）。
    let mut unmodeled_items: Vec<&str> = Vec::new();
    if !cfg.liq_partial {
        unmodeled_items.push("liquidation_partial_reduce");
    }
    // 🔴 **B7（2026-11-10）之后这条**仍然保留 —— 老板明确要求"不许悄悄删"：
    //    本仓现在**只建模逐仓（isolated）**（PLAN §4 B7 / 拍板 P-4 选项 A）；
    //    全仓（cross）**没有建模**，而实盘容器已经强制 ISOLATED 并回读校验
    //    （`apps\live_crypto\binance_um.py`）⇒ 这条"未建模"是**关于 cross 的事实**，不是缺口。
    //    改口在 `crypto.margin_model` 里写明（"cross 未建模且不打算建模"）。
    //    DEF-20261110-76：把「含原因」补全 —— 不只是名字，还要说清为什么不算、代价是什么、
    //    以及 `--margin-mode cross` 已被 CLI 显式 fail-closed（不再只是"没有这个旗标"）。
    unmodeled_items.push(
        "margin_mode_cross_isolated（全仓 cross 未建模、且按拍板 P-4 选项 A **不做**）：\
         本引擎只实现逐仓 isolated（逐符号保证金 + 逐符号强平）。全仓需要「跨标的共享保证金池 + \
         账户级强平」，与逐仓是两套口径；实盘容器已强制 ISOLATED 并回读校验 ⇒ 回测与实盘同口径。\
         代价：跨标的风险互抵的全仓策略无法在回测里表达（若将来要用，需先改实盘容器口径）。\
         现网行为：`--margin-mode cross` 在 CLI 入口 fail-closed（rejected），绝不静默按逐仓算。",
    );
    if !(cfg.symbol_filters.is_some() && s.order_filters_uncovered.is_empty()) {
        unmodeled_items.push("step_tick_min_notional");
    }
    unmodeled_items.push("participation_cap");
    if !(cfg.leverage_brackets.is_some() && s.leverage_caps_uncovered.is_empty()) {
        unmodeled_items.push("leverage_bracket_per_symbol");
    }
    if s.tiers_used == 0 || !s.tiers_uncovered.is_empty() {
        unmodeled_items.push("official_maintenance_tiers_per_symbol");
    }
    if cfg.liquidation_enabled
        && cfg.liq_fee_rate <= 0.0
        && (s.liq_fee_covered.is_empty() || s.liq_fee_unmodeled_n > 0)
    {
        // ⚠️ 2026-10-15 目标轮修正：本条目原来只看**全局费率**，于是"逐符号实测值已生效、
        //    全局缺省仍为 0"时它照样钉在 `unmodeled` 里 —— 产物与实际口径相反（说没建模，
        //    其实每个符号都按自己的实测费率计费了）。现在：全部符号都有实测值且无未覆盖项 ⇒
        //    **移出**本条目（部分覆盖时保留，并在 `liq_fee_unmodeled_any_symbol` 里点名）。
        unmodeled_items.push("liquidation_fee");
    }

    // 🔴 **未建模滑点的暴露度**（老板 2026-10-24）：把"fill_first 偏乐观"变成数字。
    //    开盘成交价只按 `costs.slippage`（固定 bp）计滑点，而真正改变结论的平仓
    //    常落在振幅 30%~75% 的 bar 上 ⇒ 任何杠杆结论都能自带"我有多依赖未建模滑点"。
    //    `share` 分母为 0 时给 **null**（"没有平仓"与"0%"是两件事）。
    //
    //    两处都要有：`crypto.fill_slippage_exposure`（本仓加密域的规定位置）+
    //    **顶层同名键**（A 股/期货只有顶层占位块）—— 消费侧因此在三种域里
    //    **同一把尺子**能找到它。
    let fill_slip_json = json!({
        "applicable": true,
        "domain": "crypto",
        "threshold": cfg.violent_bar_threshold,
        "rule": "violent bar = (high - low) / open > threshold; 只统计 fill_mode=next_open 的平/减仓成交（成交价取开盘价的那类）",
        "n_close_fills": s.fill_slip.n_close_fills as u64,
        "violent_bar_fills_n": s.fill_slip.violent_bar_fills_n as u64,
        "violent_bar_fills_share": s.fill_slip.share().map(|v| sim_core::fmt::round_n(v, 6)),
        "note": "这些笔的真实滑点未建模（只按 costs.slippage 的固定 bp）；结论对其敏感 —— share 越高，杠杆/回撤读数越依赖这个假设",
    });

    Ok(json!({
        "config": {"market": "crypto", "capital": a.capital,
                   "size_fraction": a.size_fraction, "leverage": a.leverage,
                   "max_positions": a.max_positions,
                   "funding_rate": a.funding_rate, "funding_enabled": !a.no_funding},
        // 顶层同名键（与 A 股/期货的占位块同位置，便于"同一把尺子"消费）
        "fill_slippage_exposure": fill_slip_json.clone(),
        "perf": perf_json(&m),
        "stats": {
            "decisions": (s.trades.len() + s.rejects.len()) as u64,
            // `decisions` 的语义标记（DEF-20261026-12）：与 A 股同为 `trades + rejects`，
            // 但加密**多一个真决策口径** `decisions_real`（见下）—— 标记写全，消费侧不必猜。
            "decisions_semantics": DECISIONS_SEMANTICS_TRADES_REJECTS,
            // 🔴 **真决策数**（2026-10-02 交付评估 F6）：强平流水不对应任何决策，
            // 且一条决策在 ③c 成交后复查强平时会产生 **2 笔成交** ⇒ 上面那个
            // `trades + rejects` 口径在强平过的 run 里**必然虚高**
            // （实测 20× run 报 2150，真决策 2095，差 55 = 强平次数）。
            // 新消费方请用这个字段；旧字段保留兼容。
            "decisions_real": s.decisions_total as u64,
            "trades": s.trades.len() as u64,
            "rejects": s.rejects.len() as u64,
            // 🔴 **定仓列冲突**（2026-11-02 交易口径统一 P2）：一条决策同时给了
            //    qty/weight/frac 中 ≥2 列 ⇒ 按统一优先级 `qty > weight > frac` 取值。
            //    非 0 表示这一轮存在"隐式取值"的决策（stderr 也会 WARN 一次）。
            "sizing_conflicts_n": s.sizing_conflicts_n as u64,
            // 🔴 **显式 `frac == 0` 被跳过的决策条数**（契约 v5 配套口径，2026-10-16）：
            //    0 = 策略显式声明"这一仓我不要" ⇒ 不成交、**不计入 rejects**（不是执行失败），
            //    但必须可见 —— 否则"策略算错给出 0"会静默变成"没信号"。
            //    非 0 时 `trades + rejects + frac_zero_n` 才等于真决策数（口径见 docs）。
            "frac_zero_n": s.frac_zero_n as u64,
            // 🔴 `sells` 与 `closes` **同值**（DEF-20261026-12）：`sells` 是三域统一的新键
            //    （A 股一直是这个名字），`closes` 保留一个周期供 333 份历史加密 run 回放。
            //    两个键都在 ⇒ 谁读哪个都拿到同一个数，不再出现"同一把尺子两个名字"。
            "sells": closes as u64,
            "closes": closes as u64, "wins": wins as u64, "losses": losses as u64,
            "win_rate": if closes > 0.0 { wins / closes } else { 0.0 },
            "total_fees": sim_core::fmt::round_n(s.fees_total, 4),
            "cash_final": sim_core::fmt::round_n(s.cash_final, 2),
            "equity_final": sim_core::fmt::round_n(final_eq, 2),
            "equity_points": s.equity.len() as u64,
            "codes": store.codes().len() as u64,
        },
        // 🔴 DEF-20261110-96（2026-11-30）：**风控关闭开关的交付判据回显** —— 键名
        //    `risk_switches`（刻意**不叫** `effective_params`：那个名字已被 pipeline 的
        //    "生效口径与缺省清单"占用，同名会被后写者覆盖 —— 2026-11-30 实测踩到）。
        //    pipeline 的 `_eff_params()` 把这两格并进产物 `effective_params`（交付读数读那一格）。
        "risk_switches": risk_switches_json(&cfg, &a.seen),
        "crypto": {
            // 🔴 **口径世代标记**（B1 · 加密域重构 W0；**B2/B3/B4c 落地即换代，2026-11-10**）：
            //    1977 个 run 混在同一个 `报告\回测\` 里、口径各不相同却可被直接比较。
            //    `g1` = 平仓 maker / 强平 extreme / fixed 资金费按 8h 槽位（2026-10-02~11-09）；
            //    `g2` = 平仓 **taker** / 强平 **liqprice** / fixed 资金费按逐符号真实周期
            //    （2026-11-10 起，W1 三批）。**代号由本轮实际生效口径推导**（见 `generation_of`），
            //    不是写死的字符串 —— 这样"显式 `--exit-fill maker` 复现旧口径"的 run 会如实归 `g1`，
            //    不会与门禁「加密口径代数」J5 的推导值打架。
            //    跨代比较必须显式声明（世代台账 = `.agents\docs\加密口径代数登记.md`）。
            //    ⚠️ 位置 = **`crypto` 块的顶层**（PLAN 原文写"顶层"）：口径世代是**域级**概念
            //    （A 股/期货没有 g1/g2），而产物**顶层键是跨域白名单**
            //    （`pipeline._build_result` 只放行固定几个键）—— 放产物顶层就得给所有域的
            //    产物加一个与它无关的键。消费侧读 `metrics.crypto.generation`。
            "generation": generation_of(cfg.exit_fill),
            // 🔴 **成本口径是否完整**（B1；PLAN §3.2 S2）：**任一关键成本项**（taker/maker/
            //    slippage/exit_fill/liq_fee_rate/liq_forfeit_margin/funding_rate）还是
            //    **引擎缺省**或**未标注** ⇒ true。true 不是"错"，是"这一轮的成本口径不是
            //    你选的"—— 断言读数前先看它（D1/D3 的根因就是没人知道自己用的是缺省）。
            "costs_incomplete": cfg.cost_provenance.is_incomplete(),
            "costs_incomplete_items": cfg.cost_provenance.incomplete_items(),
            "costs_incomplete_note": "true ⇒ 关键成本项里还有引擎缺省/未标注的（清单见 \
                                      costs_incomplete_items）。要么在策略 CONFIG/CLI 里显式声明，\
                                      要么在引用读数时注明用的是缺省口径",
            "funding_paid": sim_core::fmt::round_n(s.funding_paid, 4),
            // 🔴 **保证金模式：isolated-only**（B7 · 加密域重构 W3，2026-11-10；PLAN §4 B7 / 拍板 P-4 选项 A）。
            //
            // 本仓**只建模逐仓**：判据左边 = 该仓 `Pos.margin`（账本里记着的逐仓保证金），
            // 资金费**从该仓保证金扣** ⇒ 资金费会**推近强平价**（实盘如此）。
            // 全仓（cross）**不建模**（`unmodeled` 里 `margin_mode_cross_isolated` 保留，不许删）。
            // 为什么不做 cross：实盘容器已强制 ISOLATED 并回读校验
            // （`apps\live_crypto\binance_um.py`），建模一个跑不到的模式只会制造"看着有其实没用"的口径。
            "margin_mode": a.margin_mode.as_str(),
            "margin_model": {
                "mode": "isolated",
                "cross_supported": false,
                "liq_judge": "pos_margin + unrealized <= notional * mmr（左边 = 逐仓保证金，不是按杠杆重算）",
                "funding_hits": "pos_margin（该仓保证金），不动 cash ⇒ equity 只掉 1×payment",
                "unmodeled_kept": "margin_mode_cross_isolated（cross 未建模、按拍板 P-4 选项 A 不做；\
                                   `--margin-mode cross` 在入口 rejected，不静默按逐仓算）",
                "why_no_cross": "实盘容器已强制 ISOLATED 并回读校验（apps\\live_crypto\\binance_um.py）；\
                                 建模一个跑不到的模式 = 制造假口径（老板 2026-11-10 按 P-4 选项 A 拍板）",
                "note": "资金费推近强平价是**逐仓的正确方向**；没付过资金费的仓位与 B7 之前**逐位相同**",
            },
            "realized_pnl": sim_core::fmt::round_n(s.realized_pnl, 4),
            "liquidations": s.liquidations as u64,
            // P1-1：强平事件按"部分减仓 / 整笔了结"拆开（`liquidations == 两者之和`）
            "liquidations_partial_n": s.liq_partial_n as u64,
            "liquidations_full_n": s.liq_full_n as u64,
            // 口径标记：real（真实费率表）/ fixed（配置固定费率）/ off（--no-funding）
            "funding_mode": funding_mode,
            "funding_rate_8h": if funding_mode == "fixed" { a.funding_rate } else { 0.0 },
            // 🔴 **单位明确的别名**（B4c，2026-11-10；S4 同源问题）：费率是**该次结算**的值，
            //    周期由 `funding_period.median_h` 决定；`funding_rate_8h` 这个名字是历史包袱
            //    （它只对 8h 周期等价），新消费者请读这个键。
            "funding_rate_per_settlement": if funding_mode == "fixed" {
                json!(a.funding_rate)
            } else {
                json!(null)
            },
            "funding_annualized": sim_core::fmt::round_n(funding_annualized, 6),
            "funding_annualized_period_h": sim_core::fmt::round_n(funding_effective_period_h, 4),
            // 🔴 **资金费结算间隔口径**（2026-10-15 缺陷单 D-FUNDIDX）：
            // 引擎的 real 路径按表里**实际结算时刻**逐笔结（天然对 1h/4h/8h 都对），
            // 但产物原先只报 `funding_mode`，消费侧无从判断"固定 8h 假设对本轮准不准"。
            // 现在逐符号报出**间隔中位数（小时）**与由此得来的每日结算次数。
            // `intervals_h` = {symbol: 中位间隔}；`assumed_settlements_per_day` =
            //   real 路径：该符号的 24/中位间隔（如实代表表内事实）；
            //   fixed 路径：3.0（= 24/8，**这是假设不是事实**，见 `assumption_is`）。
            "funding_interval_mode": funding_interval_mode,
            "funding_intervals_h": s
                .funding_intervals_h
                .iter()
                .map(|(k, v)| (k.clone(), json!(v)))
                .collect::<serde_json::Map<String, serde_json::Value>>(),
            "funding_assumed_settlements_per_day":
                if funding_mode == "fixed" { json!(3.0) } else { json!(null) },
            "funding_interval_warning": funding_period_warning,
            // 🔴 **结算周期口径**（B4c · 加密域重构 W1，2026-11-10；PLAN §4 B4c）：
            //    "自动读库"必须**出声** —— 周期从 8h 换成 4h/1h 会让结算次数 ×2 / ×8，
            //    资金费成本同向变；没有这块，读数变了没人知道为什么。
            //    · `source` = observed（逐符号都取到库内周期）/ override（`--funding-interval-h`
            //      显式指定）/ assumed_8h（有符号无记录 ⇒ 退回 8h，**点名**）/
            //      not_applicable（走 `--funding` 真实表或关掉资金费）
            //    · `period_h_by_symbol` = 本轮**实际用上的**周期（只含真被结算过的符号）
            //    · `median_h` = 代表周期（年化用它）
            "funding_period": {
                "source": funding_period_source,
                "source_values": ["observed", "override", "assumed_8h", "not_applicable"],
                "period_h_by_symbol_n": s.funding_period_obs.used.len() as u64,
                "period_h_by_symbol": s
                    .funding_period_obs
                    .used
                    .iter()
                    .map(|(k, v)| (k.clone(), json!(v)))
                    .collect::<serde_json::Map<String, serde_json::Value>>(),
                "assumed_8h_symbols_n": s.funding_period_obs.assumed_8h.len() as u64,
                "assumed_8h_symbols": s
                    .funding_period_obs
                    .assumed_8h
                    .iter()
                    .take(50)
                    .cloned()
                    .collect::<Vec<String>>(),
                "interval_h_override": cfg.funding_interval_h,
                "median_h": s.funding_period_obs.median_h(),
                "annualized_period_h": sim_core::fmt::round_n(funding_effective_period_h, 4),
                "note": "fixed 路径（--funding-rate）的结算次数 = bar 跨度 / 该符号周期； 周期来源见 source。real 路径（--funding）按表里真实结算时刻逐笔结， 与周期假设无关 ⇒ source=not_applicable。旧口径一行复现： `--funding-interval-h 8`",
            },
            // 🔴 **逐标的资金费分解**（2026-10-22 DEF-20261022-20 交付）：
            // 原先只有 `funding_paid` 一个总数 ⇒ 复核者看不出"这笔钱是谁贡献的"，
            // 于是把"单一标的贡献 94%"误读成"符号/单位写反了"（实测 OOS 基线：
            // LABUSDT −112,305 / 总 −119,799，该标的在持仓期内涨到 5.5 倍）。
            // 口径：`paid` 与 `funding_paid` **同号**（正=净支出 / 负=净收），
            //      `settlements` = 该标的实际结算笔数（笔数÷持仓天数 = 实际间隔，
            //      与 `funding_intervals_h` 互为独立证据），`share` = paid / funding_paid。
            // 按 |paid| 降序取前 10；`funding_symbols_n` = 有资金费发生的标的总数。
            "funding_by_symbol_top10": funding_top_json(&s.funding_by_symbol, s.funding_paid),
            "funding_symbols_n": s.funding_by_symbol.len(),
            // 🔴 **目标权重双向**（DEF-20261022-18，2026-10-23）：能力开关与生效证据。
            // `enabled=false`（缺省）时三个计数恒 0 ⇒ 既有 run 的产物只多一个"全 0 + false"的块。
            "weight_rebalance": {
                "enabled": cfg.weight_rebalance,
                "tol": cfg.rebalance_tol,
                // "目标已满足/落在死区"的**不动手**决策数（**不进 rejects** —— 日频再平衡
                // 绝大多数决策日都是"已满足"，进拒单会把真正的失败淹掉）
                "noop_n": s.rebalance_noop_n as u64,
                // 由 weight 下移产生的**减仓**成交数（`reduce`/`close`）—— 能力真的生效的证据
                "reduce_n": s.rebalance_reduce_n as u64,
            },
            // 🔴 **目标组合重设模式**（DEF-20261023-03 主体，`--target-portfolio`）：
            // `enabled=false`（缺省）时本块**全 0 / null** ⇒ 既有 run 的产物只多一个"全 0"块。
            // 判据（缺陷单 §6）：`deviation ≤ dev_tol`（缺省 0.20）⇒ 账本跟住了目标组合；
            // `noop_n` = "不在目标里 ⇒ 平"但空仓的**无操作**条数（旧口径下是
            // 「reduce_only：当前空仓」拒单，实测单轮 1621 条）。
            "target_portfolio": {
                "enabled": s.target_portfolio.enabled,
                "tol": s.target_portfolio.tol,
                "dev_tol": s.target_portfolio.dev_tol,
                "noop_n": s.target_portfolio.noop_n as u64,
                "reduce_n": s.target_portfolio.reduce_n as u64,
                "increase_n": s.target_portfolio.increase_n as u64,
                "ending_target_exposure": sim_core::fmt::round_n(
                    s.target_portfolio.ending_target_exposure, 6),
                "ending_actual_exposure": sim_core::fmt::round_n(
                    s.target_portfolio.ending_actual_exposure, 6),
                // 目标为 0 ⇒ null（"没有目标"与"偏差 0"是两件事）
                "deviation": s.target_portfolio.deviation
                    .map(|v| sim_core::fmt::round_n(v, 6)),
                "within_20pct": s.target_portfolio.within_20pct,
                "order_rule": "同一成交时刻的一批决策：净减少敞口先跑、净增加随后（腾出的槽位当根复用）",
            },

            // 🔴 由**账本末态**直接给（2026-10-02 审查 CE-07 修）：
            // 原先从 s.marks + trades 反推 —— 判据是"曾经有过非 close 流水"，
            // 那是**曾经开过仓**，不是**现在持有**。已平掉/被强平的标的会被算进去，
            // 面板上的"持仓数"虚高，而注释还自称"只报末态仍有仓"（注释与实现相反）。
            "open_positions": s.open_positions as u64,
            // 🔴 权益是否**曾经穿零**（2026-10-02 交付评估 F-02）：穿零后
            // annualized / sharpe / max_drawdown 都**不可比**（`metrics_with_days`
            // 已跳过非正分母的收益点，不再反号），这个标记让消费侧显式识别，
            // 而不是把垃圾数当有效值读。
            "bankrupt": sim_core::perf::ever_nonpositive(&eq_vals),
            // 🔴 **本次实际生效的成本模型**（2026-10-04 实盘保真轮）：
            // 回测数字对成本假设极度敏感（5m 高频实测：平仓由 maker 改 taker ⇒ 总收益 −3.02pp；
            // 滑点 5bp 关掉 ⇒ −21.73% → −10.75%）。把"用的什么假设"钉进产物，
            // 消费侧才不必猜、也不会把不同假设的两次 run 直接比。
            "costs": {
                // 🔴 **每项成本的来源**（B1 · 加密域重构 W0，2026-11-10；PLAN §3.2 S2）。
                //    取值：`Flag`（调用方显式）/ `Config`（策略 CONFIG 声明并透传）/
                //    `EngineDefault`（引擎缺省 —— 这就是"缺省冒充显式选择"的那一类）/
                //    `Table`（交易所真值表）/ `Auto`（管线自动装配）/ `Unknown`（未标注）。
                //
                // ⚠️ **为什么不把每个值改成 `{value, source}`**：`costs.taker_rate` 这些键
                //    是**已发布契约**（`verdict.py` / `sweep` / `stress` / 333 份历史 run 都在
                //    按标量读它）。把它们变成对象 = 改既有键的类型 = 破坏"只加不改"。
                //    ⇒ 实现为**并列映射** `costs.sources.{项}`，值本身一个都不动。
                "sources": cfg.cost_provenance.items().into_iter()
                    .map(|(k, v)| (k.to_string(), json!(v)))
                    .collect::<serde_json::Map<String, serde_json::Value>>(),
                "sources_semantics": {
                    "Flag": "本次 run 由调用方（CLI/pl）显式给定",
                    "Config": "策略文件 CONFIG（顶层或 params）显式声明并透传给引擎",
                    "EngineDefault": "引擎缺省 —— 没有人在这一轮选择过它",
                    "Table": "来自交易所真值表（维持保证金档位/下单过滤器/杠杆档位/资金费表）",
                    "Auto": "管线自动装配（不需要人决定，但也不是交易所原样值）",
                    "Unknown": "未标注（没有 --cost-provenance）⇒ **不等于**完整",
                },
                "taker_rate": cfg.taker_rate,
                "maker_rate": cfg.maker_rate,
                "slippage": cfg.slippage,
                // 平仓成交方式：maker（挂单+计滑点，参考实现缺省）/ maker_no_slip（挂单成交，不计滑点）/ taker（市价）
                "exit_fill": cfg.exit_fill.as_str(),
                "liquidation_enabled": cfg.liquidation_enabled,
                // 强平清算费率（占名义额）与是否没收残余保证金（实盘逐仓语义）
                "liq_fee_rate": cfg.liq_fee_rate,
                "liq_forfeit_margin": cfg.liq_forfeit_margin,
                // 🔴 强平费口径来源（2026-10-15 缺陷单 D-LIQFEE）：产物原先只给一个数
                //    （缺省 0），消费侧看不出"这是实盘已建模，还是压根没建模"。
                //    `explicit` / `maint_tiers_max` / `default_zero` 三种来源一目了然；
                //    并且**逐符号给出是否已建模**（未建模 = 该符号的强平费仍按 0 乐观计）。
                "liq_fee_source": if !cfg.liquidation_enabled {
                    "liquidation_disabled"
                } else if a.liq_fee_explicit {
                    "explicit"
                } else if s.liq_fee_fallback_rate.is_some() {
                    // 2026-10-23（P0-1）：未覆盖符号按兜底费率计（逐符号实测值仍然优先）
                    "fallback"
                } else if cfg.maint_tiers.is_some() && cfg.liq_fee_rate > 0.0 {
                    "maint_tiers_max"
                } else {
                    "default_zero"
                },
                "liq_fee_unmodeled": cfg.liquidation_enabled && cfg.liq_fee_rate <= 0.0,
                "liq_fee_unmodeled_symbols_n": s.liq_fee_unmodeled_n,
                // 🔎 2026-10-15 日线就绪度探针抓到的**自相矛盾**（已修）：只给档位文件、
                //   没显式给 `--liq-fee-rate` 时，单看 `liq_fee_rate=0` 会把整轮读成"强平费
                //   未建模"，而 `liq_fee_unmodeled_symbols_n` 可能同时是 **0**（每符号都有实测值）
                //   —— 两个字段互相打脸。修法：把"费率值是几"与"哪些符号有实测值"拆开，
                //   并让布尔只看**符号级**事实（本轮有符号未建模才是真缺口）。
                "liq_fee_unmodeled_any_symbol": cfg.liquidation_enabled
                    && cfg.liq_fee_rate <= 0.0
                    && s.liq_fee_unmodeled_n > 0,
                "liq_fee_symbols_covered": s.liq_fee_covered.clone(),
                "liq_fee_symbols_covered_n": s.liq_fee_covered.len(),
                // 🔴 **P0-1 生效回显**（2026-10-23）：`liq_fee_rate` 只是"全局缺省"，
                //    **不是**本轮真收费率 —— 逐符号实测值/兜底都会覆盖它。消费侧要引用费率
                //    就引下面这一块：`effective_rate_by_symbol` 是账本实际用的数。
                //    `uncovered_symbols` = 本轮会按兜底/0 计的标的（**点名**，不静默）；
                //    `modeled` = 是否**每个**涉及标的都有 >0 的费率（全建模才是 true）。
                "liquidation_fee": {
                    "global_default_rate": cfg.liq_fee_rate,
                    "fallback_mode": cfg.liq_fee_fallback.as_str(),
                    "fallback_rate": s.liq_fee_fallback_rate,
                    "uncovered_symbols": s.liq_fee_uncovered.clone(),
                    "uncovered_symbols_n": s.liq_fee_uncovered.len(),
                    "effective_rate_by_symbol": s
                        .liq_fee_effective
                        .iter()
                        .map(|(k, v)| (k.clone(), json!(v)))
                        .collect::<serde_json::Map<String, serde_json::Value>>(),
                    "modeled": cfg.liquidation_enabled && s.liq_fee_uncovered.is_empty(),
                    // 官方口径（2026-10-23 查证）：Insurance Clearance Fee = Notional × Fee Rate，
                    // 逐标的费率 = 公开 exchangeInfo.symbols[].liquidationFee；破产仓不收。
                    "formula": "notional * rate",
                },
                // 🔴 逐符号维持保证金档位（D-MMR）：实际生效符号数 / 未覆盖的符号名单
                //    （未覆盖的仍走简化表 —— 如实列出，不静默）
                "maint_tiers": {
                    "path": cfg.maint_tiers.clone().unwrap_or_default(),
                    "symbols_used": s.tiers_used,
                    "symbols_uncovered": s.tiers_uncovered.clone(),
                    "mode": if s.tiers_used > 0 { "per_symbol_progressive" } else { "simplified_table" },
                },
                // ⚠️ 未建模项（消费侧必须知道，别当成"已建模"）：强平的**部分减仓**（Smart
                // Liquidation）、全仓/逐仓区分、交易所 step/tick/min_notional 取整、
                // 按当根成交额的参与率上限。
                // ⚠️ **本清单随本轮输入动态生成**（2026-10-15）：显式给了逐符号档位就**移出**
                //    `official_maintenance_tiers_per_symbol`，给了非 0 强平费就移出
                //    `liquidation_fee` —— 否则"未建模"四个字会与实际口径相反（旧版无论
                //    传什么都在清单里钉着那一项，属"产物说谎"）。
                "unmodeled": unmodeled_items,
            },
            // 🔴 **强平判定价口径**（`--liq-trigger`，2026-10-23 生产侧提出）：它决定杠杆研究的
            //    结论 —— 三档，缺省第一档：
            //      `extreme`（现行为，**悲观**）：bar 不利极值触发 + 按该极值成交；
            //      `liqprice`（**最接近交易所**）：触发同极值，成交价换成与判据自洽的**爆仓价**；
            //      `close`（**乐观**）：用该 bar 收盘价触发与成交。
            //    另给 `extreme_fill_gap_vs_liqprice_bp`：极值价与理论爆仓价的相对差（bp）——
            //    它就是 `extreme` 相对 `liqprice` 的**成交价悲观度**（实测可达数千 bp，见 docs）。
            // 🔴 **订单类型与成交价建模**（契约 v10，2026-11-25）：
            //    限价单 / 条件单（STOP_MARKET / TAKE_PROFIT_MARKET / STOP / TAKE_PROFIT）
            //    的成交价不再一律等于"开盘价或收盘价"—— 语义正本 `sim_core::order`。
            //    决策里没有订单列 ⇒ 全 0（结构稳定，历史读数不变）。
            "orders": {
                "model": "binance_usdm_aligned",
                "columns": ["order_type", "limit_px", "trigger_px", "tif"],
                "default_when_absent": "market（成交价 = fill_mode 的开盘/收盘，费率 = taker + 滑点）",
                "placed_n": s.orders.placed_n,
                "filled_n": s.orders.filled_n,
                "cancelled_n": s.orders.cancelled_n,
                "cancel_by_reason": s.orders.cancel_by_reason.clone(),
                "leftover_n": s.orders.leftover.len(),
                "leftover": s.orders.leftover.clone(),
                "not_modeled": [
                    "TRAILING_STOP_MARKET（需下单后极值状态机）",
                    "GTD（需墙钟到期日；K 线没有决策时刻的挂单到期语义）",
                    "部分成交 / 排队位置（⇒ IOC 与 FOK 同解）",
                    "workingType=MARK_PRICE（K 线无标记价；实盘保护单用标记价 ⇒ 已知差异）",
                ],
                "note": "placed = 激活根没成交而进簿的单；filled = 其中后续成交的；leftover = 跑到末仍挂着的（不是拒单）",
            },
            "liquidation_trigger": {
                // 🔴 **bar 内 4 腿路径**（B5，2026-11-10；老板拍板 A）
                //    缺省 off ⇒ 单点成交（与引入前逐字节相同）。
                //    stop_hit_n/tp_hit_n = 价格触发型出场的笔数（stop_px/tp_px 列）；
                //    armed = 本轮是否真的挂过价位（决策里出现过非空列）。
                //    h_first 与 l_first **只在该仓位 bar 两侧都有价位时才可能不同** ——
                //    这一点写进产物，防止读表的人以为"换个顺序就该有差"。
                "bar_path": {
                    "mode": cfg.bar_path.as_str(),
                    "legs": "O -> H/L -> L/H -> C",
                    "stop_hit_n": s.levels.stop_hit_n,
                    "tp_hit_n": s.levels.tp_hit_n,
                    "armed_n": s.levels.armed_n,
                    "order_matters_when": "同一仓位在 bar 两侧各有一个价位（止损在下 + 止盈在上）； 只有止损或只有强平时两序必然同值（数学事实）",
                    "note": "off = 单点成交（停损/止盈仍只能写在策略信号状态机里）； on 时 stop_px/tp_px 列在**穿过的那一腿价位**成交",
                },
                "mode": cfg.liq_trigger.as_str(),
                "default": "liqprice",
                "modes_available": ["extreme", "liqprice", "close"],
                "triggered_n_extreme": s.liq_trigger.n_extreme as u64,
                "triggered_n_close": s.liq_trigger.n_close as u64,
                "extreme_only_n": s.liq_trigger.n_extreme_only as u64,
                "note": "extreme/close 两种**触发判定**在同一轮里各判一次（只读）；close 的触发集合基本是 extreme 的子集；liqprice 与 extreme 触发相同、只改成交价",
                // 🔴 **强平价不变量**（B3 · W1，2026-11-10；03 §5 第 7 条）：
                //    档位率在**爆仓价**处重算一次再反解 vs 成交用的一次反解，差 > 1 tick 的次数。
                //    **只计数、不判红**（先观测建基线）；它回答"用单一费率反解强平价在本轮可不可信"。
                "invariant_violations": {
                    "n": s.liq_trigger.inv_n as u64,
                    "violations": s.liq_trigger.inv_violations as u64,
                    "max_gap_bp": sim_core::fmt::round_n(s.liq_trigger.inv_max_gap_bp, 2),
                    "tolerance_bp_min": s
                        .liq_trigger
                        .inv_tol_bp_min
                        .map(|v| sim_core::fmt::round_n(v, 4)),
                    "tolerance_rule": "1 tick（给了 --symbol-filters 时 = tick_size / 爆仓价 × 1e4）；未给 ⇒ 1bp",
                    "counts_only": true,
                    "meaning": "档位是分段函数：爆仓价与 bar 极值跨档位时，'一次反解'与'档位反算价'不自洽。violations 越多 ⇒ 该轮强平价的费率假设越不可信（不改变任何成交）",
                },
                "extreme_fill_gap_vs_liqprice_bp": {
                    "n": s.liq_trigger.gap_n as u64,
                    "mean": if s.liq_trigger.gap_n > 0 {
                        sim_core::fmt::round_n(
                            s.liq_trigger.gap_sum_bp / s.liq_trigger.gap_n as f64, 1)
                    } else {
                        0.0
                    },
                    "max": sim_core::fmt::round_n(s.liq_trigger.gap_max_bp, 1),
                    "meaning": "extreme 口径的成交价（bar 极值）与理论爆仓价的相对差；= liqprice 口径相对 extreme 少亏的比例",
                },
            },
            // 🔴 **目标敞口 vs 实际敞口**（DEF-20261023-03 的兜底观测，2026-10-26）：
            //    缺陷单主体（"每日把账本重设到目标组合"）是**功能**，本轮不做（老板 2026-10-26
            //    决策：不放宽 max_positions、红线③不自治）。这里只把"设计 100% 敞口、
            //    账本只兑现 0.1%"这件事变成**可判读的数 + 告警位**，不改任何成交路径。
            //    · `target_exposure` = `Σ|w|`（每个标的取**最近一次声明**的 weight）
            //    · `actual_exposure`  = 末态 `Σ|size×mark| / 权益`
            //    · `warning` = 实际/目标 落到 low(<0.5) 或 unusable(<0.2) 带
            //    ⚠️ 只对**声明过 weight** 的决策有定义；`frac`/`qty` 决策没有"组合目标"，
            //       整轮都没有 weight ⇒ `applicable=false`（不编数）。
            "exposure": {
                "applicable": s.exposure.applicable,
                // **兑现率**（告警判级用它）：Σ成交开/加仓名义 ÷ Σ声明目标名义。
                // 流量口径 ⇒ 时间出场型策略"跑完时恰好空仓"**不会**被误判成读数不可用
                // （第一版拿末态敞口判级，实测在**正常 run** 上打出 target=7.125 /
                //  actual=-0.0 / warning=true 的假警报 ⇒ 已改，理由见 engine_crypto::ExposureObs）。
                "realization": sim_core::fmt::round_n(s.exposure.realization, 4),
                "intent_notional": sim_core::fmt::round_n(s.exposure.intent_notional, 2),
                "filled_notional": sim_core::fmt::round_n(s.exposure.filled_notional, 2),
                // 末态敞口（**只作参考**，不参与判级）：目标 = Σ|w|×lev（每标的最近声明），
                // 实际 = Σ|size×mark| / 权益 —— 回答"跑完时账本离目标组合差多少"。
                "ending_target_exposure": sim_core::fmt::round_n(s.exposure.ending_target_exposure, 4),
                "ending_actual_exposure": sim_core::fmt::round_n(s.exposure.ending_actual_exposure, 4),
                "ending_ratio": sim_core::fmt::round_n(s.exposure.ending_ratio, 4),
                "status": s.exposure.status,
                "warning": s.exposure.warning,
                "thresholds": {
                    "low": sim_core::crypto::EXPOSURE_RATIO_LOW,
                    "unusable": sim_core::crypto::EXPOSURE_RATIO_UNUSABLE,
                    "meaning": "兑现率 realization < low ⇒ 偏低告警；< unusable ⇒ 读数不可用\
                                （unusable 的 0.2 = 缺陷单 §5.3 原文阈值）",
                },
                "n_weight_decisions": s.exposure.n_weight_decisions as u64,
                "n_intent_orders": s.exposure.n_intent_orders as u64,
                "n_filled_opens": s.exposure.n_filled_opens as u64,
                // 🔴 **平仓标记行**（2026-11-03）：带 `weight` 但 `reduce_only=true` 的决策 ——
                //    引擎对它开仓一律拒单 ⇒ 它的"目标增量"**不进分母**（否则兑现率被稀释成 0）。
                //    非 0 而 `applicable=false` 说明本策略的 `weight` 只作平仓标记、开仓走 `frac`。
                "n_weight_close_markers": s.exposure.n_weight_close_markers as u64,
                // 🔴 **被 `rebalance_tol` 死区吞掉的增仓意图**（2026-11-26，`DEF-20261125-01` 配套）：
                //    `Δ>0` 但 `Δ/权益 ≤ tol` ⇒ 引擎不下单（`open_by_weight` 的 no-op）⇒ 也**不进分母**。
                //    不计这一条时，横截面策略每根 bar 每个标的都记一次不可能兑现的意图 ⇒
                //    实测把 `realization` 从 0.91 灌到 0.15/unusable（假告警）。
                "n_deadband_intents": s.exposure.n_deadband_intents as u64,
                "n_positions": s.exposure.n_positions as u64,
                "note": if !s.exposure.applicable {
                    if s.exposure.n_weight_close_markers > 0 {
                        "本轮带 `weight` 的决策**全部是平仓标记**（`reduce_only=true`，引擎不会据此开仓）\
                         ⇒ 本策略不用 `weight` 当定仓协议（开仓走 `frac`/`qty`），无「目标组合」可言，\
                         本项不适用（不编数）"
                    } else {
                        "本轮没有带 `weight` 的决策（或目标名义为 0）⇒ 无「目标组合」可言，本项不适用（不编数）"
                    }
                } else if s.exposure.warning {
                    "目标敞口没兑现：引擎按**目标方向协议逐笔**补仓，表达不了\
                     「每日重设目标组合」（DEF-20261023-03）⇒ 横截面类策略的读数不可用"
                } else {
                    "目标敞口基本兑现（realization ∈ [low, +∞)）"
                },
            },
            // 🔴 **bar 内「强平 vs 开盘撮合」次序**（`--liq-order`，缺陷单 DEF-20261024-02，
            //    2026-10-24；**老板同日裁决把缺省改成 `fill_first`**）：
            //    出场 = "决策在 t 收盘 → 成交在 t+1 **开盘**" ⇒ 仓位在开盘就该已经平掉；
            //    拿同一根 bar **之后**的极值去强平一个"开盘就已卖出"的仓位是时序倒置
            //    （实证单笔差 23~26pp，见缺陷单目录证据）。
            //    `legacy_liq_first` = 2026-10-24 之前的历史口径，**只为复现旧 run 保留**：
            //    用它时 stderr 有 WARN、这里 `deprecated=true`。
            "liq_order": {
                "mode": cfg.liq_order.as_str(),
                "modes_available": ["fill_first", "legacy_liq_first"],
                "default": "fill_first",
                "deprecated": cfg.liq_order.is_deprecated(),
                "meaning": "fill_first（缺省、正确语义）= 当根开盘的平、减仓单先成交，再对剩余仓位判强平 / legacy_liq_first = 强平先于当根开盘撮合（历史口径，仅供复现 2026-10-24 之前的 run）",
                "deprecation_note": "legacy_liq_first 是**错误次序**（用 bar 内部路径抢一个开盘就该成交的卖单），不得用于新结论；'偏乐观'的顾虑见同级的 fill_slippage_exposure",
            },
            // 🔴 **未建模滑点的暴露度**（老板 2026-10-24）：把"fill_first 偏乐观"变成数字。
            //    开盘成交价只按 `costs.slippage`（固定 bp）计滑点，而真正改变结论的平仓
            //    常落在振幅 30%~75% 的 bar 上 ⇒ 任何杠杆结论都能自带"我有多依赖未建模滑点"。
            //    `share` 分母为 0 时给 **null**（"没有平仓"与"0%"是两件事）。
            //    ⚠️ 同一份内容也出现在**顶层**（与 A 股/期货的占位块同位置）。
            "fill_slippage_exposure": fill_slip_json,
            // 🔴 **P1-1 部分强平**（2026-10-23）：能力开关 + 生效证据 + **假设登记**。
            //    `rule` 是本仓的建模规则；官方未公开"减到多少"，所以 `assumption_is` 必须与
            //    数字一起读 —— 别把这里的 buffer 当交易所事实。
            "liquidation_partial": {
                "enabled": cfg.liq_partial,
                "buffer": cfg.liq_partial_buffer,
                "rule": "reduce_to_(1+buffer)*maintenance_when_curable_else_full_close",
                "assumption_is": "本仓建模假设：官方未公开部分强平的减仓倍数；buffer 由 --liq-partial-buffer 控制",
                // 口径事实（2026-10-23 推导，单测 `partial_reduce_qty_*` 固定）：单标的逐仓下
                // **多数强平无法靠减仓自愈**（单位亏损 > 单位维持保证金释放），只有跨档位仓位
                // 能。`not_curable_n` 就是这个 regime 的计数 —— 非 0 说明本轮"部分强平"
                // 实际上多数回落成了整笔了结。
                "curable_requires": "减仓释放的维持保证金 > 单位实现亏损（通常仅在跨档位大仓位上成立）",
                "partial_n": s.liq_partial_n as u64,
                "full_n": s.liq_full_n as u64,
                "not_curable_n": s.liq_not_curable_n as u64,
            },
            // 🔴 **P0-2 逐标的杠杆档位**（2026-10-23）：实际校验了哪些符号 / 哪些**未检测**。
            //    ⚠️ `symbols_uncovered` 非空 = 这些符号**没做校验**（不是"已合规"，也不是
            //    "已拒单"）—— 消费侧引用"某档真实能不能下"之前必须先看这个名单。
            "leverage_caps": {
                "enabled": cfg.leverage_brackets.is_some(),
                "path": cfg.leverage_brackets.clone().unwrap_or_default(),
                "symbols_used": s.leverage_caps_used,
                "symbols_uncovered": s.leverage_caps_uncovered.clone(),
                "rejects_n": s.leverage_cap_rejects_n as u64,
                // 🔴 **A/B 拆桶**（DEF-20261109-02）：`rejects_n` = A + B，但两类**处置不同**
                //    —— A（`rejects_first_tier_n`）= 请求杠杆 > 该标的 `leverageBracket` 首档上限
                //    ⇒ 策略杠杆配错；B（`rejects_notional_cap_n`）= 名义额 > 该杠杆档 cap
                //    ⇒ 该降杠杆或减仓。原来混一桶 = 读到 "5 笔拒单" 也判不出该改什么。
                "rejects_first_tier_n": s.leverage_cap_rejects_first_tier_n as u64,
                "rejects_notional_cap_n": s.leverage_cap_rejects_notional_cap_n as u64,
                "rejects_sample": s.rule_rejects_sample.clone(),
            },
            // 🔴 **第三道：保证金 ≥ 维持保证金**（DEF-20261109-03，2026-11-09 老板：「这明显是个
            //    逻辑bug呀。这个肯定要修，优先修」）。
            //
            //    为什么单独一桶：`leverage_caps.rejects_n` 已被缺陷单 DEF-20261109-02 指出是
            //    A（首档杠杆超限）/ B（名义额超该档 cap）混桶 —— 再塞第三类就没人能解释了。
            //
            //    口径：`n` = 因「初始保证金 < 维持保证金（开仓即强平）」被拒的开仓决策条数；
            //    `samples` 前 20 条逐条点名（符号 / 名义 / 杠杆 / 两个保证金 / mmr）。
            //    ⚠️ `enabled=false`（`--no-margin-check`）= **对照口径，不是推荐口径**。
            "margin_short": {
                "enabled": !cfg.no_margin_check,
                "rule": "初始保证金(名义额/杠杆) ≥ 维持保证金(mmr×名义额, 累进式) ⇒ 拒单（开仓即强平）",
                "n": s.margin_short_n as u64,
                "samples": s.margin_short_samples.clone(),
            },
            // 🔴 **P1-2 下单过滤器**（step / tick / minNotional）：取整与拒单证据。
            "order_filters": {
                "enabled": cfg.symbol_filters.is_some(),
                "path": cfg.symbol_filters.clone().unwrap_or_default(),
                "symbols_used": s.order_filters_used,
                "symbols_uncovered": s.order_filters_uncovered.clone(),
                "rejects_n": s.order_filter_rejects_n as u64,
                "size_step_rounded_n": s.size_step_rounded_n as u64,
                "price_tick_rounded_n": s.price_tick_rounded_n as u64,
                // 🔴 **量化误差的量化指标**（DEF-20261022-16，2026-10-26）：原先这里只有
                //    `costs.unmodeled` 里的一句常量名 `step_tick_min_notional` —— 回答不了
                //    "这一轮到底差多少"。现在把"取整离连续量有多远"变成两个 bp 数，
                //    并点名最差的币与"资金档下根本下不出单"的币。
                //    ⚠️ 只在**真做了取整/拒单**时有数：没给 `--symbol-filters` 时引擎是
                //    恒等映射，编一个数就是假读数（`note` 里说清"未建模 ≠ 误差 0"）。
                "quantization": {
                    "modeled": cfg.symbol_filters.is_some() && s.order_filters_uncovered.is_empty(),
                    "formula": "单笔量子误差(bp) = 0.5 × step_size × 成交价 / 单笔名义 × 1e4",
                    "n_orders": s.quant.n as u64,
                    "quant_err_bp_median": sim_core::fmt::round_n(s.quant.median_bp, 2),
                    "worst_quant_bp": sim_core::fmt::round_n(s.quant.max_bp, 2),
                    "worst_symbol": s.quant.worst_symbol.clone(),
                    "min_notional_blocks_n": s.order_filter_rejects_n as u64,
                    "untradable_symbols": s.quant.untradable_symbols.clone(),
                    "note": if cfg.symbol_filters.is_none() {
                        "未给 `--symbol-filters` ⇒ 数量/价格是**连续量**（引擎恒等映射）：\
                         本块全 0 不代表误差为 0，只代表**未建模**（见 costs.unmodeled）"
                    } else if !s.order_filters_uncovered.is_empty() {
                        "部分标的没有过滤器 ⇒ 它们的取整/minNotional 未建模；\
                         `symbols_uncovered` 已点名"
                    } else {
                        "全部涉及标的都有交易所过滤器 ⇒ 取整与 minNotional 均已建模；\
                         本块的 bp 数是**实际发生**的量子误差分布"
                    },
                },
            },
            // 🔴 **P0-3 名义杠杆**（2026-10-23 老板追加）：`weight` 定仓下"实际几倍"的四件套。
            //    **逐字定义见 `SizingStats` 的表格**（2026-10-23 修正：`max_position_leverage`
            //    原先算成"两个独立最大值相除"，不是任何一笔的杠杆 —— 现改为**逐笔** `N/M` 取最值）。
            //    · `max_notional_over_equity` = max(单笔名义 / 权益) → **单笔最大名义占权益**
            //      🔴 2026-11-02 口径统一：**不再叫「账户杠杆」** —— 账户级读数（持仓市值合计/
            //      净值）在下面的 `book` 块里（`gross_peak`），两者是不同的量（单笔 vs 组合）。
            //    · `max_margin_over_equity`   = max(单笔保证金 / 权益)
            //    · `max/min_position_leverage` = max/min(单笔名义 / 单笔保证金) → **逐仓杠杆**
            //      （= 该笔下单时生效的 `leverage`，交易所口径）
            "notional_leverage": {
                "notional_lev": null,
                "weight_mode": "target_notional = equity * weight; margin = notional / leverage",
                "opens_n": s.sizing.opens_n as u64,
                "mean_notional_over_equity": if s.sizing.opens_n > 0 {
                    sim_core::fmt::round_n(
                        s.sizing.sum_notional_over_equity / s.sizing.opens_n as f64, 6)
                } else {
                    0.0
                },
                "max_notional_over_equity": sim_core::fmt::round_n(
                    s.sizing.max_notional_over_equity, 6),
                "max_margin_over_equity": sim_core::fmt::round_n(
                    s.sizing.max_margin_over_equity, 6),
                "max_position_leverage": sim_core::fmt::round_n(
                    s.sizing.max_position_leverage, 4),
                "min_position_leverage": sim_core::fmt::round_n(
                    s.sizing.min_position_leverage, 4),
                // 按名义额降序前 5 笔（含逐笔的 position_leverage，便于逐条核对）
                "top_opens": s.sizing.top.iter()
                    .map(|(sym, t, notional, margin, ratio, pos_lev)| json!({
                        "symbol": sym, "time": t,
                        "notional": sim_core::fmt::round_n(*notional, 2),
                        "margin": sim_core::fmt::round_n(*margin, 2),
                        "notional_over_equity": sim_core::fmt::round_n(*ratio, 6),
                        "position_leverage": sim_core::fmt::round_n(*pos_lev, 4),
                    })).collect::<Vec<_>>(),
            },
            // 🔴 **组合级敞口 / 保证金占用**（2026-11-02 交易口径统一 P1）。
            //    这是**唯一**符合 `AGENTS.md` 硬约定 3b 的账户级读数：
            //      · 敞口倍数 = 持仓市值合计 ÷ 净值（Σ|size×mark| / equity）
            //      · 保证金占用 = 逐仓锁定量合计 ÷ 净值（Σp.margin / equity）
            //    采样密度 = 每根 bar（`n_obs` 回显）；峰值依赖采样密度，这一点在
            //    `BookSeries` 的文档里写死了两个实测陷阱，别拿单笔字段反推。
            "book": {
                "basis": "exchange_usdm",
                "notional_price": "mark(bar close)",
                "denominator": "equity = cash + Σ(margin + unrealized)",
                "margin_mode": a.margin_mode.as_str(),
                "n_obs": s.book.n_obs() as u64,
                "gross_peak": sim_core::fmt::round_n(s.book.gross_peak(), 6),
                "gross_mean": sim_core::fmt::round_n(s.book.gross_mean(), 6),
                "gross_peak_at": s.book.max_gross_at(),
                "gross_peak_positions": s.book.max_gross_positions() as u64,
                "gross_peak_equity": sim_core::fmt::round_n(s.book.max_gross_equity(), 2),
                "margin_peak": sim_core::fmt::round_n(s.book.margin_peak(), 6),
                "margin_mean": sim_core::fmt::round_n(s.book.margin_mean(), 6),
                "margin_peak_at": s.book.max_margin_at(),
                "margin_peak_positions": s.book.max_margin_positions() as u64,
                "margin_peak_equity": sim_core::fmt::round_n(s.book.max_margin_equity(), 2),
                // **账户级闸**（2026-11-02 P3）：`null` = 本轮没开闸（存量 run 都走这条）
                "max_gross_ratio": cfg.max_gross_ratio,
                "max_margin_ratio": cfg.max_margin_ratio,
                "gross_rejects_n": s.rejects.iter()
                    .filter(|r| r.reason.starts_with("R_GROSS")).count() as u64,
                "margin_rejects_n": s.rejects.iter()
                    .filter(|r| r.reason.starts_with("R_MARGIN")).count() as u64,
                "cap_note": if cfg.max_gross_ratio.is_none() && cfg.max_margin_ratio.is_none() {
                    "本轮未声明账户级上限（不拦）；要判\"实盘是否可执行\"请用 --max-gross-ratio / --max-margin-ratio，\
                     取值与实盘 risk 档一致（生产档 1.60）"
                } else {
                    "已开闸：超限单进 rejects（R_GROSS / R_MARGIN），分母 = 决策时刻净值"
                },
                "note": "gross_peak / margin_peak 是同一条时间序列上的两个**不同时刻**的峰值 ——  不许拿 gross_peak ÷ leverage 反推保证金占用（实测差 40pp）",
            },
        },
        // 状态三件套回显（与 A 股同形；未开 --emit-state 时为 null）
        "state": match &s.state {
            Some(si) => json!({
                "dir": si.dir,
                "trades": si.trades as u64,
                "positions": si.positions as u64,
                "equity_days": si.equity_days as u64,
                // DEF-20261204-05 P3：bar 级权益行数（0 = 旧 state 或未收集）
                "equity_bars": si.equity_bars as u64,
            }),
            None => serde_json::Value::Null,
        },
        "trades": trades_json,
        "rejects": rejects_json,
        "equity": equity_json,
    }))
}

/// 期货回测（`--market fut`，2026-10-13 新增）—— 与 A 股/加密**零共享规则代码**，
/// 只对齐 JSON 交付契约（否则消费侧要学第三套 schema）。
///
/// 输入：`--bars`（**必须带 `trading_day` 列**）+ `--decisions` + **`--specs`**（品种规格表）
/// 输出：同一 envelope，外加 `fut` 块（成本口径回显 + **未建模清单**）。
fn run_backtest_fut(a: &BacktestArgs) -> Result<serde_json::Value, String> {
    if a.specs.is_empty() {
        return Err(
            "bad_args: `--market fut` 必须给 `--specs <规格表>`（parquet/csv；列 = \
             symbol,multiplier,price_tick,margin_rate,fee_open,fee_close,fee_close_today,fee_mode）。\
             期货没有保证金率/合约乘数/手续费档就算不出任何结论 —— 本仓 fail-closed，\
             绝不按 0 糊过去（那会产出一个「能跑、指标自洽、但全错」的回测）。"
                .into(),
        );
    }
    if !a.bars_intraday.is_empty() {
        return Err(
            "bad_args: fut 路径不支持 --bars-intraday（期货的分钟粒度直接物化成 bars 即可）".into(),
        );
    }
    // `--trial` 的守卫**已撤**（2026-10-13 接续轮）：`state_fut` 三件套已落地，
    // `--market fut --trial --emit-state` = manage 两遍路径的首轮/终跑调用。
    // ⚠️ `--trial` 本身**不改撮合行为**（只在 `--json` 里回显），它只是语义标记：
    // 「这是一次试跑，状态表给 manage 用」。原来那条"暂不支持"的文案已过时。
    let store = engine_fut::FutStore::open(&a.bars, &a.decisions, &a.specs)?;
    let cfg = engine_fut::FutCfg {
        capital: a.capital,
        size_fraction: a.size_fraction,
        fill_mode: a.fill_mode,
        max_positions: a.max_positions,
        slippage_ticks: a.slippage_ticks,
        close_pref: if a.close_pref == "today" {
            sim_core::pf_fut::ClosePref::TodayFirst
        } else {
            sim_core::pf_fut::ClosePref::PrevFirst
        },
        liquidation_enabled: true,
        roll_close: !a.no_roll,
        roll_cost: a.roll_cost,
    };
    let s = engine_fut::run(&store, &cfg)?;

    // 状态三件套（`--emit-state`，2026-10-13 接续轮打通）：期货**日级**持仓快照 + 成交 + 权益。
    // 此前 `--market fut` 见到 `--emit-state` 会**静默忽略**（旗标被接受、什么都不写）——
    // 与「加密域当年 A 股旗标静默互串」同类，现在要么真写、要么报错，绝不假装。
    let state_info = if a.emit_state.is_empty() {
        None
    } else {
        Some(state_fut::emit(
            &s.trades,
            &s.positions,
            &s.equity,
            &s.day_last_time,
            &a.emit_state,
        )?)
    };

    // ⚠️ 年化天数 = **244**（国内期货与 A 股同口径的交易日数）—— 不是加密的 365
    let eq_vals: Vec<f64> = s.equity.iter().map(|e| e.2).collect();
    let m = sim_core::perf::metrics_with_days(&eq_vals, a.capital, 244.0);

    let (mut wins, mut losses, mut closes) = (0.0, 0.0, 0.0);
    for t in &s.trades {
        if t.action == "close"
            || t.action == "reduce"
            || t.action == "roll"
            || t.action == "liquidation"
        {
            closes += 1.0;
            if t.pnl > 0.0 {
                wins += 1.0;
            } else {
                losses += 1.0;
            }
        }
    }

    let trades_json: Vec<serde_json::Value> = s
        .trades
        .iter()
        .map(|t| {
            json!({
                "decision_time": t.decision_time, "symbol": t.symbol, "time": t.time,
                // 期货用**交易日**（夜盘归下一交易日）—— 消费侧按它聚合，别用 time 的自然日
                "trading_day": t.trading_day, "action": t.action, "side": t.side,
                // ⚠️ `lots` 是**整数手**（A 股的 qty 也是整数但含义不同：股）
                "lots": t.lots,
                "price": sim_core::fmt::round_n(t.price, 6),
                "fee": sim_core::fmt::round_n(t.fee, 6),
                // 平今档缺档 ⇒ 费用是近似值（消费侧必须知道，别当成"已精确建模"）
                "fee_approx": t.fee_approx,
                "close_today": t.close_today,
                "pnl": sim_core::fmt::round_n(t.pnl, 4),
                "note": t.note,
            })
        })
        .collect();
    let rejects_json: Vec<serde_json::Value> = s
        .rejects
        .iter()
        .map(|r| {
            json!({"decision_time": r.decision_time, "symbol": r.symbol,
                   "side": r.side, "reason": r.reason})
        })
        .collect();
    let equity_json: Vec<serde_json::Value> = s
        .equity
        .iter()
        .map(|(d, cash, eq, mg, un)| {
            json!([
                d,
                sim_core::fmt::round_n(*eq, 4),
                sim_core::fmt::round_n(*cash, 2),
                sim_core::fmt::round_n(*mg, 2),
                sim_core::fmt::round_n(*un, 2)
            ])
        })
        .collect();

    let final_eq = eq_vals.last().copied().unwrap_or(a.capital);
    let margin_final = s.equity.last().map(|e| e.3).unwrap_or(0.0);

    Ok(json!({
        "config": {"market": "fut", "capital": a.capital,
                   "size_fraction": a.size_fraction, "max_positions": a.max_positions,
                   "specs": a.specs, "fill_mode": format!("{:?}", a.fill_mode)},
        // 观测项占位（同上：期货无强平 ⇒ 不适用，给 0/null，不许崩）
        "fill_slippage_exposure": fill_slip_not_applicable("fut"),
        "perf": perf_json(&m),
        "stats": {
            "decisions": s.decisions_total as u64,
            // `decisions` 的语义标记（DEF-20261026-12）：期货这一格与 A 股/加密**不同义**
            // （期货给的是决策行数，`holds` 单独计）—— 标记是这条分叉的唯一机器可读出口。
            "decisions_semantics": DECISIONS_SEMANTICS_DECISIONS_TOTAL,
            "decisions_real": s.decisions_total as u64,
            "holds": s.holds_total as u64,
            "trades": s.trades.len() as u64,
            "rejects": s.rejects.len() as u64,
            // `sells` 与 `closes` 同值（DEF-20261026-12）：人读视图按 `sells` 读 ⇒ 期货的
            // 「卖出」不再恒 0（旧产物只有 `closes`，见 `stats_sells` 的别名读取）。
            "sells": closes as u64,
            "closes": closes as u64, "wins": wins as u64, "losses": losses as u64,
            "win_rate": if closes > 0.0 { wins / closes } else { 0.0 },
            "total_fees": sim_core::fmt::round_n(s.fees_total, 4),
            "cash_final": sim_core::fmt::round_n(s.cash_final, 2),
            "equity_final": sim_core::fmt::round_n(final_eq, 2),
            "equity_points": s.equity.len() as u64,
            "codes": store.codes().len() as u64,
        },
        "fut": {
            "realized_pnl": sim_core::fmt::round_n(s.realized_pnl, 4),
            "liquidations": s.liquidations as u64,
            // A7（2026-10-21 审查）：权益里有几个 (标的×日) 用的是**往日**标记价
            // （A 股同名计数器 `equity_carry_days` 早有；期货此前没有 ⇒ 冻结曲线不可见）
            "equity_carry_days": s.equity_carry_days as u64,
            "open_positions": s.open_positions as u64,
            "open_symbols": s.open_symbols,
            "margin_final": sim_core::fmt::round_n(margin_final, 2),
            "bankrupt": sim_core::perf::ever_nonpositive(&eq_vals),
            // 口径回显：本次实际生效的成本与批次口径（消费侧不必猜）
            "costs": {
                "slippage_ticks": cfg.slippage_ticks,
                "close_pref": if cfg.close_pref == sim_core::pf_fut::ClosePref::TodayFirst {
                    "today"
                } else {
                    "prev"
                },
                "roll_close": cfg.roll_close,
                // 🔴 **换月价差口径回显**（2026-10-14 缺陷单 F-3 ②）：开关状态 + 实际记账额。
                // 消费侧靠它区分"没建模""显式关了""建了但本次没有换月事件"三种情况。
                "roll_cost": cfg.roll_cost,
                "roll_cost_total": sim_core::fmt::round_n(s.roll_cost_total, 4),
                "roll_events": s.roll_events as u64,
                "roll_charged": s.roll_charged as u64,
                "liquidation_enabled": cfg.liquidation_enabled,
                "fee_basis": "specs（品种级；交易所口径还是公司口径由 --specs 的生成方决定）",
            },
            // 未建模清单由引擎给（口径近似必须显式回显）
            "unmodeled": s.unmodeled,
        },
        "state": match &state_info {
            Some(si) => json!({
                "dir": si.dir,
                "trades": si.trades as u64,
                "positions": si.positions as u64,
                "equity_days": si.equity_days as u64,
            }),
            None => serde_json::Value::Null,
        },
        "trades": trades_json,
        "rejects": rejects_json,
        "equity": equity_json,
    }))
}

/// 加密人读视图（硬性约定三：显示宽度对齐、数值右对齐、千分位、状态标记）
fn human_view_crypto(data: &serde_json::Value, top: usize) -> String {
    let g = |o: &serde_json::Value, k: &str| -> f64 {
        o.get(k).and_then(serde_json::Value::as_f64).unwrap_or(0.0)
    };
    let perf = data.get("perf").cloned().unwrap_or(json!({}));
    let stats = data.get("stats").cloned().unwrap_or(json!({}));
    let cr = data.get("crypto").cloned().unwrap_or(json!({}));
    let cfg = data.get("config").cloned().unwrap_or(json!({}));
    let pct = |v: f64| format!("{:+.2}%", v * 100.0);
    let mut out = String::new();
    out.push_str("═══ 加密回测 · 绩效 ═══\n");
    out.push_str(&format!(
        "  总收益 {}   年化(365) {}   最大回撤 {}   夏普 {:.3}\n",
        pct(g(&perf, "total_return")),
        pct(g(&perf, "annualized")),
        pct(-g(&perf, "max_drawdown")),
        g(&perf, "sharpe"),
    ));
    out.push_str(&format!(
        "  期末权益 {}（起始 {}）  权益点 {}  收益观测 {}\n",
        group_fixed(g(&stats, "equity_final"), 2),
        group_fixed(g(&cfg, "capital"), 2),
        stats.get("equity_points").unwrap_or(&json!(0)),
        perf.get("obs").unwrap_or(&json!(0)),
    ));
    out.push_str(&format!(
        "  决策 {} = 成交 {} + 拒单 {}   平仓 {}（胜 {} 负 {}，胜率 {:.1}%）\n",
        stats.get("decisions").unwrap_or(&json!(0)),
        stats.get("trades").unwrap_or(&json!(0)),
        stats.get("rejects").unwrap_or(&json!(0)),
        // `sells ← sells | closes`（DEF-20261026-12）：加密 333 份历史 run 只有 `closes`
        sells_disp(&stats),
        stats.get("wins").unwrap_or(&json!(0)),
        stats.get("losses").unwrap_or(&json!(0)),
        g(&stats, "win_rate") * 100.0,
    ));
    out.push_str(&format!(
        "  手续费 {}   资金费 {}（{}，年化 {}）   强平 {} 次   杠杆 {}x\n",
        group_fixed(g(&stats, "total_fees"), 4),
        group_fixed(g(&cr, "funding_paid"), 4),
        // 口径必须**看得见**：real/fixed 的年化含义不同，不标出来会被当成同一件事
        match cr.get("funding_mode").and_then(|v| v.as_str()) {
            Some("real") => "真实费率表·按实付年化",
            Some("fixed") => "固定费率·按配置年化",
            _ => "已关闭",
        },
        pct(g(&cr, "funding_annualized")),
        cr.get("liquidations").unwrap_or(&json!(0)),
        g(&cfg, "leverage"),
    ));

    let empty: Vec<serde_json::Value> = Vec::new();
    let trades = data
        .get("trades")
        .and_then(serde_json::Value::as_array)
        .unwrap_or(&empty);
    if !trades.is_empty() {
        out.push_str(&format!("  ── 成交明细（前 {top} 笔）──\n"));
        out.push_str(&format!(
            "  {}{}{}{}{}{}\n",
            fmt::pad_r("时刻", 21),
            fmt::pad_r("标的", 11),
            fmt::pad_r("动作", 10),
            fmt::pad_l("数量", 14),
            fmt::pad_l("价格", 14),
            fmt::pad_l("盈亏", 14),
        ));
        for t in trades.iter().take(top) {
            let pnl = t.get("pnl").and_then(serde_json::Value::as_f64);
            out.push_str(&format!(
                "  {}{}{}{}{}{}\n",
                fmt::pad_r(t.get("time").and_then(|v| v.as_str()).unwrap_or(""), 21),
                fmt::pad_r(t.get("symbol").and_then(|v| v.as_str()).unwrap_or(""), 11),
                fmt::pad_r(t.get("action").and_then(|v| v.as_str()).unwrap_or(""), 10),
                fmt::pad_l(&fmt::num(t.get("size"), 6), 14),
                fmt::pad_l(&fmt::num(t.get("price"), 6), 14),
                fmt::pad_l(
                    &pnl.map(|v| group_fixed(v, 2)).unwrap_or_else(|| "-".into()),
                    14
                ),
            ));
        }
    }
    let rejects = data
        .get("rejects")
        .and_then(serde_json::Value::as_array)
        .unwrap_or(&empty);
    if !rejects.is_empty() {
        out.push_str(&format!("  ── 拒单（前 {top} 条）──\n"));
        for r in rejects.iter().take(top) {
            out.push_str(&format!(
                "  {}{}{}\n",
                fmt::pad_r(
                    r.get("decision_time")
                        .and_then(|v| v.as_str())
                        .unwrap_or(""),
                    21
                ),
                fmt::pad_r(r.get("symbol").and_then(|v| v.as_str()).unwrap_or(""), 11),
                r.get("reason").and_then(|v| v.as_str()).unwrap_or(""),
            ));
        }
    }
    out
}

/// **期货人读视图**（DEF-20261026-12 判据①）。
///
/// 为什么必须单独一份而不是复用 A 股版式：期货成交的字段是
/// `symbol` / `lots`（整数手）/ `trading_day`（夜盘归下一交易日）/ `action`
/// （open/increase/reduce/close/roll/liquidation），而 A 股版式读的是
/// `ts_code` / `qty` / `side` / `defers` ⇒ 期货落到 A 股版式时
/// **标的列恒空、数量列恒 0、"买/卖"靠 `side=="buy"` 猜**（`roll`/`liquidation`
/// 这类没有买卖方向的成交会被打成"卖"）。加上 `stats.sells` 在期货产物里原本不存在
/// ⇒ **「卖出」恒 0**（本单的实测负例）。
///
/// 口径：年化 244（国内期货与 A 股同口径，**不是**加密的 365）；成本显示 4 位小数
/// （期货手续费是"元/手"量级，2 位会把小额费率抹平）；额外给保证金占用与换月成本。
fn human_view_fut(data: &serde_json::Value, top: usize) -> String {
    let g = |o: &serde_json::Value, k: &str| -> f64 {
        o.get(k).and_then(serde_json::Value::as_f64).unwrap_or(0.0)
    };
    let perf = data.get("perf").cloned().unwrap_or(json!({}));
    let stats = data.get("stats").cloned().unwrap_or(json!({}));
    let fu = data.get("fut").cloned().unwrap_or(json!({}));
    let cfg = data.get("config").cloned().unwrap_or(json!({}));
    let pct = |v: f64| format!("{:+.2}%", v * 100.0);
    let mut out = String::new();
    out.push_str("═══ 期货回测 · 绩效 ═══\n");
    out.push_str(&format!(
        "  总收益 {}   年化(244) {}   最大回撤 {}   夏普 {:.3}\n",
        pct(g(&perf, "total_return")),
        pct(g(&perf, "annualized")),
        pct(-g(&perf, "max_drawdown")),
        g(&perf, "sharpe"),
    ));
    out.push_str(&format!(
        "  期末权益 {}（起始 {}）  权益点 {}  收益观测 {}  保证金占用 {}\n",
        group_fixed(g(&stats, "equity_final"), 2),
        group_fixed(g(&cfg, "capital"), 2),
        stats.get("equity_points").unwrap_or(&json!(0)),
        perf.get("obs").unwrap_or(&json!(0)),
        group_fixed(g(&fu, "margin_final"), 2),
    ));
    out.push_str(&format!(
        "  决策 {} = 成交 {} + 拒单 {}   卖出 {}（胜 {} 负 {}，胜率 {:.1}%）\n",
        stats.get("decisions").unwrap_or(&json!(0)),
        stats.get("trades").unwrap_or(&json!(0)),
        stats.get("rejects").unwrap_or(&json!(0)),
        // 就是这一格：期货产物此前只有 `closes`，按 `sells` 读 ⇒ 恒 0（本单实测负例）
        sells_disp(&stats),
        stats.get("wins").unwrap_or(&json!(0)),
        stats.get("losses").unwrap_or(&json!(0)),
        g(&stats, "win_rate") * 100.0,
    ));
    out.push_str(&format!(
        "  手续费 {}   换月 {} 次 / 价差 {}   强平 {} 次   持仓 {} 只\n",
        group_fixed(g(&stats, "total_fees"), 4),
        fu.get("roll_events").unwrap_or(&json!(0)),
        group_fixed(g(&fu, "roll_cost_total"), 4),
        fu.get("liquidations").unwrap_or(&json!(0)),
        fu.get("open_positions").unwrap_or(&json!(0)),
    ));

    let empty: Vec<serde_json::Value> = Vec::new();
    let trades = data
        .get("trades")
        .and_then(serde_json::Value::as_array)
        .unwrap_or(&empty);
    if !trades.is_empty() {
        out.push_str(&format!("  ── 成交明细（前 {top} 笔）──\n"));
        out.push_str(&format!(
            "  {}{}{}{}{}{}\n",
            fmt::pad_r("交易日", 13),
            fmt::pad_r("标的", 11),
            fmt::pad_r("动作", 12),
            fmt::pad_l("手数", 10),
            fmt::pad_l("价格", 14),
            fmt::pad_l("盈亏", 14),
        ));
        for t in trades.iter().take(top) {
            let pnl = t.get("pnl").and_then(serde_json::Value::as_f64);
            out.push_str(&format!(
                "  {}{}{}{}{}{}\n",
                // 期货按**交易日**聚合（夜盘归下一交易日）—— 别用 time 的自然日
                fmt::pad_r(
                    t.get("trading_day").and_then(|v| v.as_str()).unwrap_or(""),
                    13
                ),
                fmt::pad_r(t.get("symbol").and_then(|v| v.as_str()).unwrap_or(""), 11),
                fmt::pad_r(t.get("action").and_then(|v| v.as_str()).unwrap_or(""), 12),
                fmt::pad_l(&fmt::num(t.get("lots"), 0), 10),
                fmt::pad_l(&fmt::num(t.get("price"), 4), 14),
                fmt::pad_l(
                    &pnl.map(|v| group_fixed(v, 2)).unwrap_or_else(|| "-".into()),
                    14
                ),
            ));
        }
    }
    let rejects = data
        .get("rejects")
        .and_then(serde_json::Value::as_array)
        .unwrap_or(&empty);
    if !rejects.is_empty() {
        out.push_str(&format!("  ── 拒单（前 {top} 条）──\n"));
        for r in rejects.iter().take(top) {
            out.push_str(&format!(
                "  {}{}{}\n",
                fmt::pad_r(
                    r.get("decision_time")
                        .and_then(|v| v.as_str())
                        .unwrap_or(""),
                    21
                ),
                fmt::pad_r(r.get("symbol").and_then(|v| v.as_str()).unwrap_or(""), 11),
                r.get("reason").and_then(|v| v.as_str()).unwrap_or(""),
            ));
        }
    }
    out
}

/// 人读表格的小工具（显示宽度对齐；与 `apps/sim_train_rs/src/render.rs` 同规则，
/// 此处只取本视图用得到的三个 —— 不引跨 binary 依赖）
mod fmt {
    // 🔴 显示宽度实现只有一份 = `crates/sim_core/src/width.rs`（DEF-20261110-67 收敛）。
    // 不 re-export `disp_width`：本模块只用 `pad`/`Align`，没有人引用 `fmt::disp_width`
    // ⇒ 留着会触发 `unused import: sim_core::width::disp_width` 告警（Lead 转来清掉）。

    pub fn pad_r(s: &str, w: usize) -> String {
        sim_core::width::pad(s, w, sim_core::width::Align::Left)
    }

    /// 左补空格 = 数值列**右对齐**（硬约束三：数值列右对齐便于比大小）
    pub fn pad_l(s: &str, w: usize) -> String {
        sim_core::width::pad(s, w, sim_core::width::Align::Right)
    }

    /// JSON 数值 → 定点串（缺列显式写 `-`，不写 0 —— 0 是"真的是 0"）
    pub fn num(v: Option<&serde_json::Value>, decimals: usize) -> String {
        match v.and_then(serde_json::Value::as_f64) {
            Some(x) => format!("{x:.decimals$}"),
            None => "-".to_string(),
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        // 🔴 2026-11-12（gate-reds-1112）：`disp_width` **不**在本模块 re-export（上面 3804-3806
        // 的理由：非测试代码不引用它 ⇒ 会 `unused import` 告警），但 `pad_uses_display_width_
        // not_char_count` 要直接量宽度 ⇒ 在**测试作用域内**自己引一次单一实现。
        // 修前：`use super::*` 里没有它 ⇒ E0425 ×3（3872/3873/3875），`cargo test --release` 整包红。
        use sim_core::width::disp_width;

        /// 🔴 **DEF-20261030-05（2026-11-01）：`--liq-order` 的 help 文案必须与源码缺省同值**。
        ///
        /// 事故形态：help 写「`liq_first`（**缺省 = 历史 run 口径**）」，
        /// 而源码 `parse_backtest` 的缺省早已是 `FillFirst`（老板 2026-10-24 裁决）。
        /// **方向正好相反** ⇒ 照 help 跑回测的人会得到与预期相反的撮合顺序，且看不出任何异常
        /// （两条路都能跑通、产物都合法，只有 `crypto.liq_order.mode` 不同）。
        ///
        /// 三条断言各自能独立变红：
        /// ① 缺省被改回 legacy（源码侧）;  ② help 又声称 legacy 是缺省;  ③ help 不再写 fill_first 缺省。
        #[test]
        fn usage_liq_order_default_matches_source() {
            // ① 源码缺省 = FillFirst（改回 LegacyLiqFirst ⇒ 红）
            let a = crate::parse_backtest(&[
                "--bars".into(),
                "x.parquet".into(),
                "--decisions".into(),
                "y.parquet".into(),
            ])
            .expect("最小参数应能解析");
            assert_eq!(
                a.liq_order,
                sim_core::crypto::LiqOrder::FillFirst,
                "缺省必须是 fill_first（老板 2026-10-24 裁决：错误次序不当缺省）"
            );

            // ② help 必须写「缺省 fill_first」，且不许再声称 liq_first 是缺省
            assert!(
                crate::USAGE.contains("fill_first（缺省"),
                "usage 的 --liq-order 段没写『fill_first（缺省』—— 读者照 help 会选反撮合顺序"
            );
            assert!(
                !crate::USAGE.contains("liq_first（**缺省"),
                "usage 又把 liq_first 写成缺省了（与源码缺省 fill_first 相反）"
            );
            // ③ 旧拼法必须仍然可解析（向后兼容），但升级成 legacy 名
            assert_eq!(
                sim_core::crypto::LiqOrder::parse("liq_first").unwrap(),
                sim_core::crypto::LiqOrder::LegacyLiqFirst
            );
        }

        #[test]
        fn pad_uses_display_width_not_char_count() {
            assert_eq!(disp_width("标的"), 4);
            assert_eq!(disp_width("时刻"), 4);
            for (s, w) in [("时刻", 21), ("标的", 11), ("动作", 10)] {
                assert_eq!(disp_width(&pad_r(s, w)), w, "pad_r({s:?},{w})");
            }
            assert_eq!(pad_l("1.5", 6), "   1.5");
        }

        /// 🔴 **两域旗标不得静默互串**（2026-10-02 全项目审查 rust-strategy-02）。
        ///
        /// 修前：解析层一视同仁，两个引擎各读各的 ⇒ 异域旗标被**静默忽略**
        /// （实测 A 股带 8 个加密旗标与不带时结果**逐字节相同**、rc=0）。
        /// 参数被静默吃掉是最坏的一类错 —— 结论变了但没有任何信号。
        ///
        /// 修后：`run_backtest` 分派时按市场 fail-closed（bad_args）。
        /// 注意判据是「用户**显式**给过」而非「值非缺省」——
        /// 显式传 `--leverage 1` 在 A 股里同样是错的用法，该报错而不是放行。
        #[test]
        fn cross_market_flags_are_rejected_not_silently_ignored() {
            // ① A 股（缺省）+ 加密专属旗标 → bad_args
            let a = crate::parse_backtest(&[
                "--bars".into(),
                "x.parquet".into(),
                "--decisions".into(),
                "y.parquet".into(),
                "--leverage".into(),
                "3".into(),
            ])
            .expect("解析应成功（校验在 run_backtest）");
            let e = crate::run_backtest(&a).expect_err("A 股 + --leverage 应被拒");
            assert!(e.contains("bad_args"), "{e}");
            assert!(e.contains("--leverage"), "{e}");

            // ② 加密 + A 股专属旗标 → bad_args
            let b = crate::parse_backtest(&[
                "--market".into(),
                "crypto".into(),
                "--bars".into(),
                "x.parquet".into(),
                "--decisions".into(),
                "y.parquet".into(),
                "--defer-max".into(),
                "0".into(),
            ])
            .expect("解析应成功");
            let e = crate::run_backtest(&b).expect_err("加密 + --defer-max 应被拒");
            assert!(e.contains("bad_args"), "{e}");
            assert!(e.contains("--defer-max"), "{e}");

            // ③ **缺省值不算"用户给了"** —— 不带异域旗标时不该被这条校验拦下
            //    （否则所有正常回测全废）。这里只断言"不是被旗标校验拒的"。
            let c = crate::parse_backtest(&[
                "--bars".into(),
                "x.parquet".into(),
                "--decisions".into(),
                "y.parquet".into(),
            ])
            .expect("解析应成功");
            let e = crate::run_backtest(&c).expect_err("文件不存在，必然失败");
            assert!(!e.contains("专属"), "不该被异域旗标校验拦下：{e}");
        }

        /// **DEF-20261026-07 判据（穷举矩阵）**：每个「旗标 × 市场」组合只能是
        /// 「支持（能解析 + 守卫放行）」或「fail-closed 拒绝」，**不允许第三种结果"rc=0 但没生效"**。
        /// 拒绝分两档：语义不适用 ⇒ `bad_args`（rc=2）；语义成立但本域未实现 ⇒ `rejected`（rc=1，
        /// 见 [`crate::ACCOUNT_LOOP_FLAGS`]，DEF-20261110-93）。
        ///
        /// 修前实测（2026-10-26，同一台机）：`--maint-tiers` 喂 A 股 / 期货两格 ⇒ **rc=0 静默忽略**
        /// （期货侧 `perf`/`stats`/`fut` 与不带该旗标逐位相同），而同族的 `--liq-order` 守住了。
        /// 本用例把 `FLAG_SPECS` 的每一格都跑一遍，上面那两格现在必须是 `bad_args`。
        ///
        /// **能变红**：把 `FLAG_SPECS` 里任意一格的 `ashare/crypto/fut` 改错（例如把
        /// `--maint-tiers` 的 `fut` 改成 `true`）⇒ 该格判据立刻红。
        #[test]
        fn every_flag_is_effective_or_bad_args_in_every_market() {
            let markets = [
                (crate::Market::AShare, "ashare"),
                (crate::Market::Crypto, "crypto"),
                (crate::Market::Fut, "fut"),
            ];
            let mut checked = 0usize;
            for spec in crate::FLAG_SPECS {
                if crate::REMOVED_FLAGS.contains(&spec.name) {
                    continue; // 已移除的旗标：解析层只报错，见 REMOVED_FLAGS
                }
                for (mkt, mname) in markets {
                    // argv = 该旗标必须先带的其它旗标 + 本旗标 + 探测值 + 基础参数
                    // （`--market` 放**最后** ⇒ 它就是生效值；同名旗标以最后出现的为准）
                    let mut argv: Vec<String> = Vec::new();
                    for p in spec.pre {
                        argv.push((*p).to_string());
                    }
                    argv.push(spec.names[0].to_string());
                    if let Some(v) = spec.probe {
                        argv.push(v.to_string());
                    }
                    for s in [
                        "--bars",
                        "x.parquet",
                        "--decisions",
                        "y.parquet",
                        "--market",
                        mname,
                    ] {
                        argv.push(s.to_string());
                    }
                    let a = crate::parse_backtest(&argv).unwrap_or_else(|e| {
                        panic!("{} 在 {mname} 下应当能解析：{e}\nargv={argv:?}", spec.name)
                    });
                    assert_eq!(a.market, mkt, "{}：--market 应以最后一个为准", spec.name);
                    // 判据的前置条件：argv 里给了，就必须进 `seen`（否则守卫根本看不见）
                    assert!(
                        spec.names.iter().any(|n| a.seen.contains(*n)),
                        "{}：argv 给了却不进 seen ⇒ 守卫会看不见它（{mname}）",
                        spec.name
                    );
                    let got = crate::check_flag_domains(&a);
                    if spec.supports(mkt) {
                        assert!(
                            got.is_ok(),
                            "{} 在 {mname} 应当生效，却被拒：{}",
                            spec.name,
                            got.expect_err("is_ok")
                        );
                    } else if crate::ACCOUNT_LOOP_FLAGS.contains(&spec.name) {
                        // DEF-20261110-93：账户续跑五件 = **能力缺口**（语义成立、本域未实现）
                        // ⇒ 必须 fail-closed 报 `rejected`（rc=1），不是 bad_args（rc=2）。
                        let e = got.expect_err("本域未实现 ⇒ 必须 rejected（fail-closed）");
                        assert!(
                            e.starts_with("rejected:"),
                            "{} 在 {mname}：能力缺口必须报 rejected（rc=1）：{e}",
                            spec.name
                        );
                        assert!(
                            e.contains(spec.names[0]) && e.contains(mname) && e.contains("未实现"),
                            "{} 在 {mname}：文案要点名旗标 + 市场 + 「未实现」：{e}",
                            spec.name
                        );
                    } else {
                        let e = got.expect_err("本域不支持 ⇒ 必须 bad_args（静默忽略 = 假读数）");
                        assert!(
                            e.starts_with("bad_args:"),
                            "{} 在 {mname}：拒单文案必须以 bad_args 开头：{e}",
                            spec.name
                        );
                        // 文案要点名是哪个旗标（否则用户不知道该删哪个）
                        assert!(
                            e.contains(spec.names[0]),
                            "{} 在 {mname}：拒单文案没点名该旗标：{e}",
                            spec.name
                        );
                        assert!(
                            !e.contains("未知参数"),
                            "{} 在 {mname}：不许退化成「未知参数」（那是解析层文案）：{e}",
                            spec.name
                        );
                        assert!(
                            e.contains(mname),
                            "{} 在 {mname}：拒单文案要点名当前市场：{e}",
                            spec.name
                        );
                    }
                    checked += 1;
                }
            }
            // 已移除的旗标不参与"能不能解析"的矩阵（它们只报错），故扣掉
            let live = crate::FLAG_SPECS
                .iter()
                .filter(|s| !crate::REMOVED_FLAGS.contains(&s.name))
                .count();
            assert_eq!(checked, live * 3);
            assert!(
                checked >= 150,
                "矩阵规模缩水到 {checked} 格 —— 表被删条目了？"
            );
        }

        /// **DEF-20261110-76 判据**：保证金模式分母 = 2（isolated / cross）。
        /// · `--margin-mode isolated` ⇒ 解析 + 域守卫都过（既有行为，读数不变）；
        /// · `--margin-mode cross` ⇒ **引擎入口 fail-closed**（rejected / rc=1），**不许静默按逐仓算**；
        /// · 别的域给 `--margin-mode` ⇒ bad_args（表驱动守卫）。
        ///
        /// **能变红**：删掉 `run_backtest_crypto` 开头那段 `MarginMode::Cross` 分支 ⇒ 本用例红；
        /// 把 `FLAG_SPECS` 里 `--margin-mode` 的 `crypto` 改成 false ⇒ isolated 被域守卫拒 ⇒ 红。
        #[test]
        fn margin_mode_cross_is_fail_closed_not_silent_isolated() {
            fn argv(m: &str, mode: &str) -> Vec<String> {
                [
                    "--bars",
                    "x.parquet",
                    "--decisions",
                    "y.parquet",
                    "--market",
                    m,
                    "--margin-mode",
                    mode,
                ]
                .iter()
                .map(|s| s.to_string())
                .collect()
            }
            // ① isolated：解析成 Isolated、守卫放行
            let a = crate::parse_backtest(&argv("crypto", "isolated")).expect("isolated 应能解析");
            assert_eq!(a.margin_mode, crate::MarginMode::Isolated);
            assert!(
                crate::check_flag_domains(&a).is_ok(),
                "isolated 是加密域已实现的模式"
            );
            // ② cross：解析成 Cross，域守卫放行（域支持该旗标），**引擎入口**必须 rejected
            let c = crate::parse_backtest(&argv("crypto", "cross")).expect("cross 应能解析");
            assert_eq!(c.margin_mode, crate::MarginMode::Cross);
            assert!(
                crate::check_flag_domains(&c).is_ok(),
                "域守卫只管域，不管模式"
            );
            let e = crate::run_backtest_crypto(&c)
                .err()
                .unwrap_or_else(|| panic!("cross 必须 fail-closed（不许静默按逐仓算）"));
            assert!(
                e.starts_with("rejected:"),
                "cross 是能力缺口 ⇒ rejected(rc=1)：{e}"
            );
            assert!(
                e.contains("全仓") && e.contains("未实现") && e.contains("cross"),
                "文案要点名 全仓/未实现/cross：{e}"
            );
            assert_eq!(crate::emit::classify(&e), ("rejected", 1));
            // ③ 非法取值 ⇒ bad_args（不是 panic、不是静默）
            let bad = crate::parse_backtest(&argv("crypto", "portfolio"))
                .err()
                .expect("非法保证金模式必须 bad_args");
            assert!(
                bad.starts_with("bad_args:") && bad.contains("isolated|cross"),
                "{bad}"
            );
            // ④ 非加密域：bad_args（表驱动守卫）
            for m in ["ashare", "fut"] {
                let x = crate::parse_backtest(&argv(m, "isolated")).expect("解析不归域守卫管");
                let e = crate::check_flag_domains(&x)
                    .err()
                    .unwrap_or_else(|| panic!("{m} 不该认识保证金模式"));
                assert!(
                    e.starts_with("bad_args:") && e.contains("--margin-mode"),
                    "{m}：{e}"
                );
            }
        }

        /// 「未实现账户续跑」，**不是** `bad_args`（rc=2）；A 股仍放行。
        ///
        /// 为什么单独一条：上一条穷举用例只断言"fail-closed"，分不出"参数写错"与"本域没这能力"。
        /// 本单要求的正是**分级**——能力缺口要让人看到「去补能力/换域」，而不是去改旗标名。
        ///
        /// **能变红**：把 `check_flag_domains` 的 `rejected` 分支删掉（退回 bad_args）⇒ 立刻红；
        /// 把 `ACCOUNT_LOOP_FLAGS` 里任一条从 `FLAG_SPECS` 删掉 ⇒ 本用例找不到矩阵条目 ⇒ 红。
        #[test]
        fn account_loop_flags_are_unimplemented_not_bad_args_in_crypto_and_fut() {
            for flag in crate::ACCOUNT_LOOP_FLAGS {
                let spec = crate::FLAG_SPECS
                    .iter()
                    .find(|s| s.name == *flag)
                    .unwrap_or_else(|| panic!("{flag} 不在 FLAG_SPECS 里（矩阵缺条目）"));
                assert!(spec.ashare, "{flag} 在 A 股必须支持（本单不动 A 股）");
                assert!(!spec.crypto && !spec.fut, "{flag} 当前只落地 A 股/ETF");
                for (mkt, mname) in [
                    (crate::Market::Crypto, "crypto"),
                    (crate::Market::Fut, "fut"),
                ] {
                    let mut argv: Vec<String> = vec![flag.to_string()];
                    if let Some(v) = spec.probe {
                        argv.push(v.to_string());
                    }
                    for s in [
                        "--bars",
                        "x.parquet",
                        "--decisions",
                        "y.parquet",
                        "--market",
                        mname,
                    ] {
                        argv.push(s.to_string());
                    }
                    let a = crate::parse_backtest(&argv).expect("argv 应能解析");
                    assert_eq!(a.market, mkt);
                    let e = crate::check_flag_domains(&a)
                        .err()
                        .unwrap_or_else(|| panic!("{flag} 在 {mname} 应被拒（不许静默忽略）"));
                    assert!(
                        e.starts_with("rejected:"),
                        "{flag} 在 {mname} 必须以 rejected 开头（rc=1，能力缺口）：{e}"
                    );
                    assert!(
                        e.contains(flag) && e.contains(mname) && e.contains("未实现账户续跑"),
                        "{flag} 在 {mname}：文案要点名旗标 + 市场 + 「未实现账户续跑」：{e}"
                    );
                    // rc 由 emit::classify 从文案前缀推出 ⇒ 这里把最终退出码也钉住
                    let (code, rc) = crate::emit::classify(&e);
                    assert_eq!(code, "rejected");
                    assert_eq!(
                        rc, 1,
                        "{flag} 在 {mname}：rc 必须是 1（业务失败，不是用法错）"
                    );
                }
                // A 股：同 argv 下必须放行（负对照 —— 别把能力守卫扩到已实现域）
                let mut argv_ok: Vec<String> = vec![flag.to_string()];
                if let Some(v) = spec.probe {
                    argv_ok.push(v.to_string());
                }
                for s in [
                    "--bars",
                    "x.parquet",
                    "--decisions",
                    "y.parquet",
                    "--market",
                    "ashare",
                ] {
                    argv_ok.push(s.to_string());
                }
                let a_ok = crate::parse_backtest(&argv_ok).expect("argv 应能解析");
                assert!(
                    crate::check_flag_domains(&a_ok).is_ok(),
                    "{flag} 在 ashare 必须放行"
                );
            }
        }

        /// **DEF-20261026-07 判据（结构性对拍）**：支持矩阵必须与**引擎接线**一致 ——
        /// 表说「某域支持某旗标」，该旗标对应的 Cfg 字段就必须出现在**那个域**的
        /// `run_backtest_*` 函数体里；反之（表说不支持）就不许出现。
        ///
        /// 为什么需要这一条（第一版穷举用例的教训，**实测**）：只对着 `FLAG_SPECS` 自己断言
        /// 「表说支持 ⇒ 守卫放行」是**自指**的 —— 把 `--maint-tiers` 的 `fut` 改成 `true`，
        /// 用例照样全绿（实测 rc=0）。所以必须要有一个**独立于表**的真相来源：
        /// `Cfg` / `CryptoCfg` / `FutCfg` 三个结构体字面量就是"哪个引擎真读哪些参数"的现场证据。
        ///
        /// **能变红**：把 `--maint-tiers` 的 `fut` 改成 `true` ⇒ `maint_tiers:` 不在
        /// `run_backtest_fut` 里 ⇒ 立刻红；把某旗标从某引擎的 Cfg 里摘掉而表没改 ⇒ 同样红。
        ///
        /// 覆盖不到的一小撮（视图/选择器/非 Cfg 接线，如 `--emit-state` 走 `state_*::emit`）
        /// 列在 `NO_WIRING` 里，由下面那条「冻结矩阵」用例兜底。
        #[test]
        fn support_matrix_matches_engine_cfg_wiring() {
            fn body(src: &str, marker: &str) -> String {
                let start = src
                    .find(marker)
                    .unwrap_or_else(|| panic!("源码里找不到 {marker}"));
                let rest = &src[start..];
                let end = rest.find("\nfn ").unwrap_or(rest.len());
                // 去注释：只留代码（注释里点名字段/旗标很常见，留着会制造假红/假绿）
                rest[..end]
                    .lines()
                    .map(|l| l.split("//").next().unwrap_or(""))
                    .collect::<Vec<_>>()
                    .join("\n")
            }
            fn wiring_field(name: &str) -> Option<String> {
                let base = name.split(" / ").next().unwrap_or(name);
                let f = base.trim_start_matches('-').replace('-', "_");
                // 旗标名 ↔ Cfg 字段名**不同名**的少数几处（只在这个方向上是显式的：
                // 新增旗标默认按「`--a-b` ⇒ `a_b:`」去核，写错就会红，不会静默漏检）
                const FIELD_OVERRIDE: &[(&str, &str)] = &[
                    ("no_funding", "funding_enabled"),
                    ("no_roll", "roll_close"),
                    ("risk_config", "risk"),
                    ("no_xdxr", "xdxr"),
                ];
                if let Some((_, to)) = FIELD_OVERRIDE.iter().find(|(from, _)| *from == f) {
                    return Some((*to).to_string());
                }
                // 这些旗标的"生不生效"不在 Cfg 字面量里（视图 / 选择器 / 走别的函数接线），
                // 支持情况由下面「冻结矩阵」用例兜底。
                const NO_WIRING: &[&str] = &[
                    "bars",
                    "decisions",
                    "market",
                    "json",
                    "top",
                    "trial",
                    "emit_state",
                    "bars_intraday",
                    "no_liquidation",
                    "specs",
                ];
                if NO_WIRING.contains(&f.as_str()) {
                    None
                } else {
                    Some(f)
                }
            }

            let src = include_str!("main.rs");
            let bodies = [
                (
                    "A 股",
                    crate::Market::AShare,
                    body(src, "fn run_backtest_domains("),
                ),
                (
                    "加密",
                    crate::Market::Crypto,
                    body(src, "fn run_backtest_crypto("),
                ),
                (
                    "期货",
                    crate::Market::Fut,
                    body(src, "fn run_backtest_fut("),
                ),
            ];
            let mut checked = 0usize;
            let mut wrong: Vec<String> = Vec::new();
            for spec in crate::FLAG_SPECS {
                if crate::REMOVED_FLAGS.contains(&spec.name) {
                    continue; // 已移除：没有 Cfg 字段可接线
                }
                let Some(field) = wiring_field(spec.name) else {
                    continue;
                };
                for (label, mkt, code) in &bodies {
                    let wired = code.contains(&format!("{field}:"))
                        || code.contains(&format!("\"{field}\""));
                    if spec.supports(*mkt) != wired {
                        wrong.push(format!(
                            "{} 在 {label}：表说 supports={}，引擎接线 wired={wired}",
                            spec.name,
                            spec.supports(*mkt)
                        ));
                    }
                }
                checked += 1;
            }
            assert!(
                checked >= 35,
                "结构化对拍只覆盖了 {checked} 个旗标 —— 覆盖率塌了（NO_WIRING 被乱加？）"
            );
            assert!(
                wrong.is_empty(),
                "支持矩阵与引擎接线不一致（表错或接线错，二者必有一错）：\n  {}",
                wrong.join("\n  ")
            );
        }

        /// **DEF-20261026-07 判据（冻结矩阵）**：把 55 个旗标 × 3 域的**支持状态**冻结成
        /// 指纹（`旗标|ACF`，出现哪个字母 = 该域支持）。改 `FLAG_SPECS` 任意一格 ⇒ 与本指纹
        /// 不符 ⇒ 红。
        ///
        /// 为什么要冻结（而不是"信任表"）：上一轮实测证明自指断言抓不到"表被改错"。
        /// 指纹的**唯一增加方式**是**显式**改这里 ⇒ 任何一格变动都会出现在 diff 里，
        /// 该被问一句"你凭什么说它在这一域生效"。（与缺陷单域 D6「验收判据指纹只增不改」同款。）
        #[test]
        fn flag_support_matrix_matches_frozen_fingerprint() {
            const FROZEN: &[&str] = &[
                "--bars|ACF",
                "--decisions|ACF",
                "--capital|ACF",
                "--size-fraction|ACF",
                "--fill-mode|ACF",
                "--max-positions|ACF",
                "--emit-state|ACF",
                "--trial|ACF",
                "--top|ACF",
                "--json|ACF",
                "--market|ACF",
                "--defer-max|A",
                "--limit-tol|A",
                "--sell-fill|A",
                "--xdxr|A",
                "--no-xdxr|A",
                "--commission-rate|A",
                "--min-commission|A",
                "--stamp-tax|A",
                "--slippage-bp|A",
                "--risk-config|A",
                "--resume-from|A",
                "--emit-account|A",
                "--as-of|A",
                "--pending-in|A",
                "--pending-out|A",
                "--bars-intraday|AC",
                "--leverage|C",
                "--funding-rate|C",
                "--funding|C",
                "--no-funding|C",
                // B4c（加密域重构 W1，2026-11-10）：资金费**结算周期**两件 —— 加密专属。
                // 加到冻结指纹**是因为要显式问一句**："它凭什么是加密专属？"
                // 答：资金费是永续特有成本项（A 股无、期货走手续费），且"4h/8h/1h 三档周期"
                // 只有 `crypto.funding_effective.period_h` 有真值；喂给别的域 = bad_args。
                "--funding-periods|C",
                "--funding-interval-h|C",
                // B5（加密域重构 W3，2026-11-10）：bar 内 4 腿路径 —— 加密专属。
                // 答"它凭什么是加密专属"：价位触发型出场（stop_px/tp_px）与强平都要求
                // "bar 内先到哪个价"这件事有意义 —— 只有加密是分钟级永续；A 股日频 T+1、
                // 期货各自有撮合假设，喂给别的域 = bad_args。
                "--bar-path|C",
                "--taker-rate|C",
                "--maker-rate|C",
                "--slippage|C",
                "--exit-fill|C",
                "--liq-fee-rate|C",
                "--liq-forfeit-margin|C",
                "--no-liquidation|C",
                "--maint-tiers|C",
                "--weight-rebalance|C",
                "--rebalance-tol|C",
                // DEF-20261023-03 主体（目标组合重设模式）：加密专属
                "--target-portfolio|C",
                "--liq-fee-fallback|C",
                "--liq-partial|C",
                "--liq-partial-buffer|C",
                "--notional-lev|C",
                "--leverage-brackets|C",
                "--symbol-filters|C",
                "--liq-trigger|C",
                "--liq-order / --liq-vs-fill-order|C",
                "--violent-bar-threshold|C",
                // 账户级闸（2026-11-02 交易口径统一 P3）：只在加密域有意义 ——
                // 总名义÷净值、Σ保证金÷净值都以"交易所杠杆/逐仓保证金"为前提，A股/期货没有这两个量。
                "--max-gross-ratio|C",
                "--max-margin-ratio|C",
                // DEF-20261109-03（2026-11-09）：加密专属对照开关 —— 「保证金 ≥ 维持保证金」校验的
                // 关闭位。加到冻结指纹**是因为要显式问一句**："它凭什么是加密专属？"
                // 答：维持保证金表（`--maint-tiers`）只有加密域有，A 股/期货没有这个概念，
                // 所以只能在加密域有意义（喂给别的域 = bad_args，由表驱动守卫保证）。
                "--no-margin-check|C",
                // DEF-20261110-76（2026-12-01）：保证金模式 —— 加密专属。
                // 加到冻结指纹**是因为要显式问一句**："它凭什么是加密专属？"
                // 答：A 股是现货（无保证金/强平/逐仓概念），期货是双向 T+0 但保证金由交易所品种
                // 规则决定（无"逐仓 vs 全仓"这个账户模式开关）；只有加密永续有 isolated/cross 两套模式。
                // 且 `cross` 未实现 ⇒ 显式给 cross 走 rejected（不是 bad_args、更不是静默按逐仓）。
                "--margin-mode|C",
                // B1（加密域重构 W0，2026-11-10）：成本/资金费**来源回显** —— 加密专属。
                // 加到冻结指纹**是因为要显式问一句**："它凭什么是加密专属？"
                // 答：maker/taker 费率模型、逐符号维持保证金档位、按结算时刻收付的资金费
                // 这三件事只有加密域有；A 股/期货的成本走 `--commission-rate` 那一套，
                // 没有"这个值是谁选的"这一维度（喂给别的域 = bad_args，由表驱动守卫保证）。
                "--cost-provenance|C",
                "--specs|F",
                "--slippage-ticks|F",
                "--no-roll|F",
                "--roll-cost|F",
                "--close-pref|F",
            ];
            let mut got: Vec<String> = crate::FLAG_SPECS
                .iter()
                .map(|s| {
                    let mut m = String::new();
                    if s.ashare {
                        m.push('A');
                    }
                    if s.crypto {
                        m.push('C');
                    }
                    if s.fut {
                        m.push('F');
                    }
                    format!("{}|{m}", s.name)
                })
                .collect();
            got.sort();
            let want: Vec<String> = {
                let mut v: Vec<String> = FROZEN.iter().map(|s| s.to_string()).collect();
                v.sort();
                v
            };
            let added: Vec<&String> = got.iter().filter(|g| !want.contains(g)).collect();
            let removed: Vec<&String> = want.iter().filter(|w| !got.contains(w)).collect();
            assert!(
                added.is_empty() && removed.is_empty(),
                "支持矩阵与冻结指纹不符 ——\n  表里新增/改动：{added:?}\n  指纹里有而表里没有：{removed:?}\n\
                 （真要改支持面 ⇒ 同时改 `FLAG_SPECS` 与 `FROZEN`，并在缺陷单/文档里说明理由）"
            );
            // 2026-11-09 DEF-20261109-03：58 → 59（新增 `--no-margin-check|C`，加密专属对照开关；
            // 理由见上面 FROZEN 里该条的注释 —— 维持保证金表只有加密域有）
            // 2026-11-10 B1（加密域重构 W0）：59 → 60（新增 `--cost-provenance|C`，理由同上）
            // 2026-11-10 B4c（加密域重构 W1）：60 → 62（新增 `--funding-periods|C` 与
            // `--funding-interval-h|C`，理由见上面 FROZEN 里那两条的注释）
            // 2026-12-01 DEF-20261110-76：63 → 64（新增 `--margin-mode|C`，保证金模式只有加密域有；
            // cross 未实现 ⇒ 显式给 cross 走 rejected）
            assert_eq!(want.len(), 64, "冻结矩阵条目数变了");
        }

        /// **反漂移判据（另一半）**：解析层 match 臂里出现的每个 `--flag` 字面量都必须
        /// 登记在 `FLAG_SPECS`，否则守卫看不见它 —— 那正是本单的根因（表靠手写、没有穷举判据）。
        ///
        /// 做法：`include_str!("main.rs")` 读源码本身，截「`fn parse_backtest` 的函数体」
        /// （到下一个顶层 `fn ` 为止），**只扫含 `=>` 的行**（= match 臂；注释里的旗标提及
        /// 不含 `=>`，不会被误当成声明）。
        ///
        /// **能变红**：在解析层加一个臂 `"--foo" => …` 而不往 `FLAG_SPECS` 加条目 ⇒ 立刻红。
        #[test]
        fn every_parse_arm_flag_is_declared_in_flag_specs() {
            let src = include_str!("main.rs");
            let start = src
                .find("fn parse_backtest(")
                .expect("找不到 parse_backtest");
            let body = &src[start..];
            let end = body.find("\nfn ").expect("parse_backtest 之后没有顶层 fn");
            let body = &body[..end];
            let mut declared: Vec<&str> = crate::FLAG_SPECS
                .iter()
                .flat_map(|s| s.names.iter().copied())
                .collect();
            declared.sort_unstable();
            let mut missing: Vec<String> = Vec::new();
            let mut scanned = 0usize;
            for line in body.lines().filter(|l| l.contains("=>")) {
                for tok in line.split('"') {
                    // 只认「以 -- 开头且不含空格」的字面量（`--liq-order / --liq-vs-fill-order`
                    // 那种带空格的是文案展示名，不是解析层认的名字）
                    if tok.starts_with("--") && !tok.contains(' ') {
                        scanned += 1;
                        if !declared.contains(&tok) {
                            missing.push(tok.to_string());
                        }
                    }
                }
            }
            assert!(
                scanned >= 40,
                "解析臂里只扫到 {scanned} 个旗标字面量 —— 扫描逻辑失效（解析结构被改写了？）"
            );
            assert!(
                missing.is_empty(),
                "这些旗标解析层认、却没登记进 FLAG_SPECS（守卫看不见 ⇒ 异域静默忽略）：{missing:?}"
            );
        }

        /// **DEF-20261110-74 判据**：真实费率路径（`--funding`）与结算周期旗标**互斥**。
        ///
        /// 病灶：`--funding-interval-h` / `--funding-periods` 只被**固定费率**路径读
        /// （`engine_crypto.rs::apply_funding()` 的 `Some(table) = funding` 分支按表里真实
        /// 结算时刻逐笔结），真实费率路径下它们**收下不改行为**且旧实现零提示。
        ///
        /// **能变红**：删掉 `run_backtest_crypto` 里那次 `funding_period_flag_conflict(...)`
        /// 调用 ⇒ ①③ 两条立刻红（返回值又变成"收下不吭声"）。
        /// 也能抓"文案漏旗标名"：若哪条分支忘了 push 旗标名，①②里的 `contains` 会红。
        #[test]
        fn funding_period_flags_conflict_with_real_rate_path() {
            // ① 真实费率 + 全局周期覆盖 ⇒ bad_args，且**点名** --funding-interval-h
            let m1 = crate::funding_period_flag_conflict("f.parquet", Some(4.0), "")
                .expect("--funding + --funding-interval-h 必须 fail-closed");
            assert!(
                m1.starts_with("bad_args: "),
                "文案必须以 bad_args 开头：{m1}"
            );
            assert!(
                m1.contains("--funding-interval-h") && m1.contains("没有任何效果"),
                "文案要点名旗标 + 说明为什么无效：{m1}"
            );
            // ② 真实费率 + 逐符号周期表 ⇒ 同样拦（同一类静默忽略）
            let m2 = crate::funding_period_flag_conflict("f.parquet", None, "p.json")
                .expect("--funding + --funding-periods 必须 fail-closed");
            assert!(m2.contains("--funding-periods"), "{m2}");
            // 两个都给 ⇒ 文案里两个都得点名（只报一个 = 用户改完还得再撞一次）
            let m3 = crate::funding_period_flag_conflict("f.parquet", Some(8.0), "p.json")
                .expect("两个周期旗标同时给也必须拦");
            assert!(
                m3.contains("--funding-interval-h") && m3.contains("--funding-periods"),
                "{m3}"
            );
            // ③ 固定费率路径（无 --funding）⇒ **不拦**：周期旗标在这里就是生效的那个
            assert!(
                crate::funding_period_flag_conflict("", Some(4.0), "p.json").is_none(),
                "固定费率路径必须放行（周期旗标在该路径生效）"
            );
            // ④ 真实费率但没给周期旗标 ⇒ 正常路径，不拦
            assert!(
                crate::funding_period_flag_conflict("f.parquet", None, "").is_none(),
                "真实费率路径不带周期旗标必须照常跑"
            );
            // ⑤ 源码接线：run_backtest_crypto 真的调用了它（防"函数写了没人用"）
            let src = include_str!("main.rs");
            let start = src
                .find("fn run_backtest_crypto(")
                .expect("找不到 run_backtest_crypto");
            let body = &src[start..];
            let end = body
                .find("\nfn ")
                .expect("run_backtest_crypto 之后没有顶层 fn");
            assert!(
                body[..end].contains("funding_period_flag_conflict("),
                "run_backtest_crypto 没有调用 funding_period_flag_conflict ⇒ 旗标又被静默收下"
            );
        }

        /// **DEF-20261110-96 判据**：两个风控关闭开关必须在 `data.risk_switches` 里回显，
        /// 且任一打开 ⇒ `caliber=control / deliverable=false`（对照口径不得当交付）。
        ///
        /// **能变红**：把 `caliber` 的判定从 `no_margin_check || !liquidation_enabled` 改成恒
        /// `"delivery"` ⇒ ②③ 两条立刻红（那正是"关掉风控也能当交付"的老状态）。
        #[test]
        fn effective_params_echoes_both_switches_and_flags_control_caliber() {
            let mut seen = std::collections::BTreeSet::new();
            let base = crate::engine_crypto::CryptoCfg::default();
            // ① 交付口径（两个开关都没给）：两个 enabled 均 true、deliverable=true
            let j = crate::risk_switches_json(&base, &seen);
            assert_eq!(j["caliber"].as_str(), Some("delivery"));
            assert_eq!(j["deliverable"].as_bool(), Some(true));
            assert_eq!(j["no_margin_check"]["enabled"].as_bool(), Some(true));
            assert_eq!(j["no_liquidation"]["enabled"].as_bool(), Some(true));
            assert_eq!(j["no_margin_check"]["given"].as_bool(), Some(false));
            // ② `--no-margin-check`：该格 enabled=false、given=true，整轮降为对照口径
            seen.insert("--no-margin-check".to_string());
            let mut c = crate::engine_crypto::CryptoCfg::default();
            c.no_margin_check = true;
            let j2 = crate::risk_switches_json(&c, &seen);
            assert_eq!(j2["no_margin_check"]["given"].as_bool(), Some(true));
            assert_eq!(j2["no_margin_check"]["enabled"].as_bool(), Some(false));
            assert_eq!(j2["no_liquidation"]["enabled"].as_bool(), Some(true));
            assert_eq!(j2["caliber"].as_str(), Some("control"));
            assert_eq!(j2["deliverable"].as_bool(), Some(false));
            assert!(
                j2["note"]
                    .as_str()
                    .unwrap_or("")
                    .contains("不得作为交付依据")
            );
            // ③ `--no-liquidation`：同样降档（关的是**另一个**开关，判据不许只认一个）
            let mut seen2 = std::collections::BTreeSet::new();
            seen2.insert("--no-liquidation".to_string());
            let mut c2 = crate::engine_crypto::CryptoCfg::default();
            c2.liquidation_enabled = false;
            let j3 = crate::risk_switches_json(&c2, &seen2);
            assert_eq!(j3["no_liquidation"]["enabled"].as_bool(), Some(false));
            assert_eq!(j3["no_margin_check"]["enabled"].as_bool(), Some(true));
            assert_eq!(j3["caliber"].as_str(), Some("control"));
            assert_eq!(j3["deliverable"].as_bool(), Some(false));
            // ④ 源码接线：crypto 产物真的带这个键（防"函数写了没人用"）
            let src = include_str!("main.rs");
            let start = src
                .find("fn run_backtest_crypto(")
                .expect("找不到 run_backtest_crypto");
            let body = &src[start..];
            let end = body
                .find("\nfn ")
                .expect("run_backtest_crypto 之后没有顶层 fn");
            assert!(
                body[..end].contains("\"risk_switches\": risk_switches_json("),
                "crypto 产物没接 `risk_switches` ⇒ 开关状态又不可判"
            );
        }
    }
}

fn human_view(data: &serde_json::Value, top: usize) -> String {
    // 加密域走独立人读视图（绩效表头/字段语义都不同：年化 365、无除权除息、
    // 有资金费与强平计数）。用同一个 value 的两个 `market` 分支而不是两套 envelope。
    //
    // 🔴 期货域**必须也分流**（DEF-20261026-12）：它的成交字段是 `symbol`/`lots`/`trading_day`，
    //    而 A 股版式读 `ts_code`/`qty` ⇒ 期货落到 A 股版式时数量列恒 0、标的名恒空。
    match data
        .get("config")
        .and_then(|c| c.get("market"))
        .and_then(serde_json::Value::as_str)
    {
        Some("crypto") => return human_view_crypto(data, top),
        Some("fut") => return human_view_fut(data, top),
        _ => {}
    }
    let g = |o: &serde_json::Value, k: &str| -> f64 {
        o.get(k).and_then(serde_json::Value::as_f64).unwrap_or(0.0)
    };
    let perf = data.get("perf").cloned().unwrap_or(json!({}));
    let stats = data.get("stats").cloned().unwrap_or(json!({}));
    let pct = |v: f64| format!("{:+.2}%", v * 100.0);
    let mut out = String::new();
    out.push_str("═══ 策略回测 · 绩效 ═══\n");
    out.push_str(&format!(
        "  总收益 {}   年化(244) {}   最大回撤 {}   夏普 {:.3}\n",
        pct(g(&perf, "total_return")),
        pct(g(&perf, "annualized")),
        pct(-g(&perf, "max_drawdown")),
        g(&perf, "sharpe"),
    ));
    out.push_str(&format!(
        "  期末权益 {}（起始 {}）  权益点 {}  收益观测 {}\n",
        group_fixed(g(&stats, "equity_final"), 2),
        group_fixed(g(&data["config"], "capital"), 2),
        stats.get("equity_points").unwrap_or(&json!(0)),
        perf.get("obs").unwrap_or(&json!(0)),
    ));
    out.push_str(&format!(
        "  决策 {} = 成交 {} + 拒单 {}   卖出 {}（胜 {} 负 {}，胜率 {:.1}%）  费用 {}\n",
        stats.get("decisions").unwrap_or(&json!(0)),
        stats.get("trades").unwrap_or(&json!(0)),
        stats.get("rejects").unwrap_or(&json!(0)),
        // `sells ← sells | closes`（DEF-20261026-12）：旧产物只有 `closes` 时也不会显示 0
        sells_disp(&stats),
        stats.get("wins").unwrap_or(&json!(0)),
        stats.get("losses").unwrap_or(&json!(0)),
        g(&stats, "win_rate") * 100.0,
        group_fixed(g(&stats, "total_fees"), 2),
    ));
    if let Some(st) = data.get("state").filter(|v| !v.is_null()) {
        out.push_str(&format!(
            "  试跑状态：trades {}  positions {}  equity {} 日 → {}\n",
            st["trades"],
            st["positions"],
            st["equity_days"],
            st["dir"].as_str().unwrap_or("")
        ));
    }
    // 除权除息会计层（有事件才打印；无事件 = 旧行为，不占版面）
    if let Some(ca) = data.get("corporate_actions")
        && ca
            .get("corporate_actions_applied")
            .and_then(serde_json::Value::as_u64)
            .unwrap_or(0)
            > 0
    {
        out.push_str(&format!(
            "  除权除息：事件 {} 次（分红 {}  送转 {} 股  配股 {} 次/{} 股/{} 元  放弃 {}）\n",
            ca["corporate_actions_applied"],
            group_fixed(g(ca, "dividends"), 2),
            group_fixed(g(ca, "send_shares"), 2),
            ca["pei_applied"],
            group_fixed(g(ca, "pei_shares"), 2),
            group_fixed(g(ca, "pei_cash"), 2),
            ca["pei_skipped"],
        ));
    }

    let trades = data
        .get("trades")
        .and_then(serde_json::Value::as_array)
        .cloned()
        .unwrap_or_default();
    out.push_str(&format!(
        "\n═══ 交易明细（前 {top} 笔 / 共 {}）═══\n",
        trades.len()
    ));
    out.push_str(&format!(
        "{:<12}{:<14}{:<6}{:>10}{:>14}{:>10}{:>12}{:>4}\n",
        "标的", "成交时刻", "方向", "数量", "价格", "费用", "盈亏", "延"
    ));
    for t in trades.iter().take(top) {
        let ts = |k: &str| {
            t.get(k)
                .and_then(serde_json::Value::as_str)
                .unwrap_or("")
                .to_string()
        };
        out.push_str(&format!(
            "{:<12}{:<14}{:<6}{:>10}{:>14}{:>10}{:>12}{:>4}\n",
            ts("ts_code"),
            ts("time"),
            if ts("side") == "buy" { "买" } else { "卖" },
            t.get("qty")
                .and_then(serde_json::Value::as_i64)
                .unwrap_or(0),
            group_fixed(
                t.get("price")
                    .and_then(serde_json::Value::as_f64)
                    .unwrap_or(0.0),
                4
            ),
            group_fixed(
                t.get("fee")
                    .and_then(serde_json::Value::as_f64)
                    .unwrap_or(0.0),
                2
            ),
            t.get("pnl")
                .and_then(serde_json::Value::as_f64)
                .map(|v| group_fixed(v, 2))
                .unwrap_or_else(|| "-".into()),
            t.get("defers")
                .and_then(serde_json::Value::as_i64)
                .unwrap_or(0),
        ));
    }

    let rejects = data
        .get("rejects")
        .and_then(serde_json::Value::as_array)
        .cloned()
        .unwrap_or_default();
    if !rejects.is_empty() {
        out.push_str(&format!("\n═══ 拒单（前 10 / 共 {}）═══\n", rejects.len()));
        for r in rejects.iter().take(10) {
            out.push_str(&format!(
                "  {} {} {}: {}\n",
                r.get("ts_code")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or(""),
                r.get("side")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or(""),
                r.get("decision_time")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or(""),
                r.get("reason")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or(""),
            ));
        }
    }
    out
}
// ════════════════════════════════════════════════════════════════════════════════════
// DEF-20261026-12 回归：三域 `stats` 接口同义 + 期货人读视图卖出数 + `perf` 单一装配
//
// 独立于 `mod fmt` 内的既有测试（那些测的是格式化小工具）；本模块测的是**产物接口**。
// 每条判据都写清"改回旧写法会怎么红"，否则它就不是判据。
//
// ⚠️ 源码级判据一律先经 [`production_source`] 截掉**本段注释起**的全部内容 ——
// 否则测试自己写的字面量会把 `include_str!` 的计数顶高（首版就踩了：`sells` 数成 4）。
// ⚠️ 指纹选 `"annual_days":` / `"sharpe":`（带冒号的**装配形式**），不选 `"total_return"`
// —— 后者在三个人读视图里各有一次 `g(&perf, "total_return")`，天然不是唯一。
// ════════════════════════════════════════════════════════════════════════════════════
#[cfg(test)]
mod stats_interface_tests {
    use super::*;

    /// 生产代码（= `main.rs` 去掉本回归段）—— 源码级判据的唯一取数口。
    fn production_source() -> &'static str {
        let src = include_str!("main.rs");
        match src.find("// DEF-20261026-12 回归：三域") {
            Some(i) => &src[..i],
            None => src,
        }
    }

    /// **判据②：`perf` 只有一处装配。**
    ///
    /// 能变红：把 `"perf": perf_json(&m)` 换回任何一段手写 `json!({ "annual_days": … })`
    /// ⇒ 计数变 2 ⇒ 断言失败（本单修之前是 **3** 次，三域各一份）。
    #[test]
    fn perf_block_is_assembled_once() {
        let src = production_source();
        for key in ["\"annual_days\":", "\"sharpe\":", "\"obs\":"] {
            let n = src.matches(key).count();
            assert_eq!(
                n, 1,
                "`perf` 块必须只有一处装配（`perf_json`）—— 装配键 {key} 出现 {n} 次；\
                 三份拷贝会让「加一个绩效字段只改一域」变成静默分叉"
            );
        }
        // 三个域都必须**调用**那个唯一装配点（少一域 = 该域自己又抄了一份）
        assert_eq!(
            src.matches("\"perf\": perf_json(&m)").count(),
            3,
            "三域都必须走 `perf_json(&m)`"
        );
    }

    /// **判据②的产物面**：`perf` 的键集被钉死，任何域想偷偷多塞一个绩效字段都红。
    #[test]
    fn perf_json_key_set_is_frozen() {
        let m = sim_core::perf::Metrics {
            total_return: 0.1234567,
            annualized: 0.2,
            max_drawdown: 0.1,
            sharpe: 1.5,
            obs: 42,
            annual_days: 244.0,
            // DEF-20261110-85：三域共有字段（穿零标记）—— 冻结键集里也有它
            equity_negative: false,
        };
        let v = perf_json(&m);
        let mut keys: Vec<&str> = v
            .as_object()
            .expect("perf 必须是对象")
            .keys()
            .map(String::as_str)
            .collect();
        keys.sort_unstable();
        assert_eq!(
            keys,
            vec![
                "annual_days",
                "annualized",
                "equity_negative",
                "max_drawdown",
                "obs",
                "sharpe",
                "total_return"
            ],
            "perf 键集变了 ⇒ 三域又分叉了（2026-11-30 DEF-20261110-85 显式加 equity_negative）"
        );
        // 同一份 Metrics 两次装配必须**逐字节**相同（无隐藏状态）
        assert_eq!(v.to_string(), perf_json(&m).to_string());
        // 精度：total_return 6 位、sharpe 4 位（与三域历史产物一致，改精度 = 改历史可比性）
        assert_eq!(v["total_return"].as_f64().unwrap(), 0.123457);
        assert_eq!(v["sharpe"].as_f64().unwrap(), 1.5);
        assert_eq!(v["obs"].as_u64().unwrap(), 42);
    }

    /// **判据①：三域都产出 `sells`。**
    ///
    /// 能变红：把加密/期货那两行 `sells` 删掉 ⇒ 计数变 1 ⇒ 断言失败
    /// （= 本单根因复活：人读视图按 `sells` 读，期货恒 0）。
    #[test]
    fn all_three_domains_emit_the_same_sells_key() {
        let src = production_source();
        assert_eq!(
            src.matches("\"sells\":").count(),
            3,
            "`sells` 必须三域各给一次（A股/加密/期货）"
        );
        assert_eq!(
            src.matches("\"closes\":").count(),
            2,
            "`closes` 只在加密/期货保留一个周期（A 股历史上没有这个键）"
        );
        assert_eq!(
            src.matches("\"decisions_semantics\":").count(),
            3,
            "`stats.decisions` 同名不同义 ⇒ 三域都必须带语义标记"
        );
    }

    /// **判据①的读侧**：`sells ← sells | closes`，且**不编 0**。
    #[test]
    fn stats_sells_aliases_closes_and_never_fabricates_zero() {
        // 新产物：两个键同值
        let new = json!({"sells": 7u64, "closes": 7u64});
        assert_eq!(stats_sells(&new), Some(7));
        assert_eq!(sells_disp(&new), "7");
        // 旧产物（333 份加密 run / 8 份期货 run）：只有 closes
        let legacy = json!({"closes": 11u64});
        assert_eq!(stats_sells(&legacy), Some(11), "旧产物必须靠别名读出来");
        assert_eq!(sells_disp(&legacy), "11");
        // 真的没有这个量 ⇒ 「—」，**不是 0**（"没卖过"与"没有这个字段"是两件事）
        let none = json!({"trades": 3u64});
        assert_eq!(stats_sells(&none), None);
        assert_eq!(sells_disp(&none), "—");
    }

    /// 期货人读视图的**最小夹具**（字段形状与 `run_backtest_fut` 的产物一致）。
    ///
    /// ⚠️ 这是**夹具**，与生产装配可能漂 —— 生产侧的守卫是
    /// [`all_three_domains_emit_the_same_sells_key`] + 真实期货 run 的端到端对拍
    /// （`工作区\缺陷清零_20261027\engine-rs\_e2e_12_fut_human.sh`）。
    fn fut_payload(stats: serde_json::Value) -> serde_json::Value {
        json!({
            "config": {"market": "fut", "capital": 100_000.0,
                       "size_fraction": 0.95, "max_positions": 5,
                       "specs": "specs.parquet", "fill_mode": "NextOpen"},
            "fill_slippage_exposure": fill_slip_not_applicable("fut"),
            "perf": perf_json(&sim_core::perf::Metrics {
                total_return: 0.05, annualized: 0.10, max_drawdown: 0.02,
                sharpe: 1.25, obs: 100, annual_days: 244.0,
                equity_negative: false,
            }),
            "stats": stats,
            "fut": {"realized_pnl": 1234.5, "liquidations": 0u64,
                    "equity_carry_days": 0u64, "open_positions": 2u64,
                    "open_symbols": ["MA0.CZCE", "SA0.CZCE"],
                    "margin_final": 8000.0, "bankrupt": false,
                    "costs": {"slippage_ticks": 1.0, "close_pref": "today",
                              "roll_close": true, "roll_cost": true,
                              "roll_cost_total": 0.0, "roll_events": 0u64,
                              "roll_charged": 0u64, "liquidation_enabled": true,
                              "fee_basis": "specs"},
                    "unmodeled": []},
            "state": serde_json::Value::Null,
            "trades": [
                {"decision_time": "2024-01-02 14:59:00", "symbol": "MA0.CZCE",
                 "time": "2024-01-02 15:00:00", "trading_day": "2024-01-02",
                 "action": "open", "side": "buy", "lots": 3, "price": 2400.0,
                 "fee": 7.2, "pnl": serde_json::Value::Null},
                {"decision_time": "2024-01-03 14:59:00", "symbol": "MA0.CZCE",
                 "time": "2024-01-03 15:00:00", "trading_day": "2024-01-03",
                 "action": "close", "side": "sell", "lots": 3, "price": 2450.0,
                 "fee": 7.2, "pnl": 150.0}
            ],
            "rejects": [],
            "equity": [["2024-01-02", 100000.0, 100000.0, 0.0, 0.0]],
        })
    }

    /// 与 `run_backtest_fut` 的 stats 块同形（DEF-20261026-12 之后：两个键同值）。
    fn fut_stats() -> serde_json::Value {
        json!({"decisions": 4u64, "decisions_semantics": DECISIONS_SEMANTICS_DECISIONS_TOTAL,
               "decisions_real": 4u64, "holds": 1u64, "trades": 2u64, "rejects": 0u64,
               "sells": 1u64, "closes": 1u64, "wins": 1u64, "losses": 0u64,
               "win_rate": 1.0, "total_fees": 14.4, "cash_final": 100150.0,
               "equity_final": 100150.0, "equity_points": 1u64, "codes": 2u64})
    }

    /// 从人读视图里取某个动作的成交行，按**空白切分**还原列（不依赖补位宽度）。
    fn trade_row(out: &str, action: &str) -> Vec<String> {
        out.lines()
            .find(|l| l.split_whitespace().nth(2) == Some(action))
            .unwrap_or_else(|| panic!("视图里找不到动作 {action} 的成交行：\n{out}"))
            .split_whitespace()
            .map(str::to_string)
            .collect()
    }

    /// **判据①（实跑负例的单元版）：期货人读视图的「卖出」= 真实卖出笔数，不是 0。**
    ///
    /// 能变红：把 `human_view` 里的 `Some("fut") => return human_view_fut(...)` 删掉
    /// ⇒ 落到 A 股版式 ⇒ 没有「期货回测」标题、没有 244 年化口径（断言失败）。
    #[test]
    fn fut_human_view_reports_real_sell_count() {
        let out = human_view(&fut_payload(fut_stats()), 5);
        assert!(
            out.contains("期货回测 · 绩效"),
            "期货必须走自己的版式（当前输出：\n{out}）"
        );
        assert!(
            out.contains("年化(244)"),
            "期货年化口径 = 244，不是 365：\n{out}"
        );
        assert!(
            out.contains("卖出 1（"),
            "期货卖出笔数必须是真的 1 笔：\n{out}"
        );
        // 成交明细必须用期货字段：交易日 + 标的 + 动作 + **手数(lots)** + 价格 + 盈亏
        // （A 股版式读 `ts_code`/`qty` ⇒ 标的名恒空、手数恒 0）
        assert_eq!(
            trade_row(&out, "close"),
            vec![
                "2024-01-03",
                "MA0.CZCE",
                "close",
                "3",
                "2450.0000",
                "150.00"
            ],
            "期货成交行的列必须来自 trading_day/symbol/action/lots/price/pnl：\n{out}"
        );
        assert_eq!(
            trade_row(&out, "open"),
            vec!["2024-01-02", "MA0.CZCE", "open", "3", "2400.0000", "-"],
            "未平仓的 pnl 必须写 `-`（不是编 0）：\n{out}"
        );
    }

    /// **旧产物兼容（= 本单实测负例的形态）**：stats 里只有 `closes` 时卖出数也要对。
    #[test]
    fn fut_human_view_reads_legacy_closes_key() {
        let legacy = json!({"decisions": 4u64, "decisions_real": 4u64, "holds": 1u64,
                            "trades": 2u64, "rejects": 0u64,
                            "closes": 1u64, "wins": 1u64, "losses": 0u64,
                            "win_rate": 1.0, "total_fees": 14.4, "cash_final": 100150.0,
                            "equity_final": 100150.0, "equity_points": 1u64, "codes": 2u64});
        let out = human_view(&fut_payload(legacy), 5);
        assert!(
            out.contains("卖出 1（"),
            "旧产物（只有 closes）也必须读出卖出数：\n{out}"
        );
        assert!(
            !out.contains("卖出 0（"),
            "旧产物的卖出数不许变成 0：\n{out}"
        );
    }

    /// A 股/加密/期货三个人读视图必须**共用**同一条别名读取（防"只修了期货"）。
    #[test]
    fn all_human_views_use_the_shared_sells_reader() {
        let src = production_source();
        assert_eq!(
            src.matches("sells_disp(&stats)").count(),
            3,
            "三个人读视图必须共用 `sells_disp`（少一个就是又一处按域手读）"
        );
    }
}
