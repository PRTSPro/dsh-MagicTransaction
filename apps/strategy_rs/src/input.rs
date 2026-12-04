//! 数据访问 —— bar 快照与决策序列的**按需读取**（方案 §4.4 快照模式 + 稀疏事件）。
//!
//! 关键取舍：**不把 bar 全量装进内存**。1min 全市场 35.3 亿行 × 8 列根本放不下，
//! 但撮合是稀疏的（只有决策事件处要 bar）→ 按 (code, time) 现查。
//! 权益曲线用一条 SQL 批量算（trades 少 → asof 到 bars 走窗口函数），同样零全量装载。
//!
//! 涨跌停的 prev_close 口径对齐 sim_train：**始终用同标的前一交易日的日线收盘**
//! （sim_train 的 market.prev_close 恒查 day_adj；此处从快照按日聚合推导，等价）。
//!
//! **信号/撮合双视图（2026-09-29）**：bars 快照若带 `raw_open/raw_high/raw_low/raw_close`
//! 四列（上游 `bars="lake2"` 双视图装配），这四列是**原始价**（撮合视图），而
//! `open/high/low/close` 是**后复权价**（信号视图：历史不变、可复现）。
//! 本文件的取价一律「**有 raw 用 raw，否则回退 close/open**」（旧 bars 无 raw 列 → 逐位回退旧行为）：
//! prev_close 基准（涨跌停判定）与日收盘（权益 mark）都必须用**真实价** —— 否则
//! 「后复权价 vs 原始价前收盘」混算会得出荒谬涨跌幅（差 adj_factor 倍）。
//! 价格类**信号**判断不在这里：由上游 Python 用后复权算好写进 decisions。
use std::collections::HashMap;

use duckdb::Connection;

#[derive(Debug, Clone, PartialEq)]
pub struct Bar {
    pub time: String, // ISO（date 或 timestamp 字符串）
    /// 信号视图价（lake2 = 后复权；lake/kline 路径 = 前复权）—— 价格类**信号**判断的原料
    ///（由上游 Python 算好写进 decisions，引擎不自算；引擎仅在其中无 raw 列时回退用它撮合）
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
    /// 撮合视图价（**原始价**，真实成交价）：bars 带 raw_* 四列时填 Some，旧 bars 无 raw 列 → 全 None。
    /// **绝对量路径**（撮合价/涨跌停/成交金额/持仓市值）一律经 `exec_*()` 取 = raw 优先、回退信号价。
    pub raw_open: Option<f64>,
    /// 原始最高价（当前无消费方：撮合只用 open/close；读入以备后续高低点撮合/滑点模型）
    pub raw_high: Option<f64>,
    /// 原始最低价（同上）
    pub raw_low: Option<f64>,
    pub raw_close: Option<f64>,
    pub vol: Option<f64>, // NULL/0 = 停牌（对齐 rules）
    pub date: String,     // time[..10]：交易日（T+1 校验用）
}

impl Bar {
    /// 撮合视图开盘价（绝对量路径：成交价/手数/资金）—— 有原始价用原始价，否则回退信号价（旧行为）
    pub fn exec_open(&self) -> f64 {
        self.raw_open.unwrap_or(self.open)
    }

    /// 撮合视图收盘价（绝对量路径：成交价/涨跌停判定/持仓市值）—— 同上
    pub fn exec_close(&self) -> f64 {
        self.raw_close.unwrap_or(self.close)
    }

    /// 撮合视图最高价（**契约 v10** 起被限价单/条件单触价判定使用）—— 同上
    pub fn exec_high(&self) -> f64 {
        self.raw_high.unwrap_or(self.high)
    }

    /// 撮合视图最低价（**契约 v10** 起被限价单/条件单触价判定使用）—— 同上
    pub fn exec_low(&self) -> f64 {
        self.raw_low.unwrap_or(self.low)
    }
}

/// bars 快照是否带**齐备**的原始价四列（双视图 `bars="lake2"`）。
/// 四列缺任一即视为「无 raw」（旧快照：lake 只有 close_raw、kline 无 raw 列）——**不做部分填充**，
/// 免得半套原始价与复权价在同一根 bar 上混算（混价失真难发现）。
fn has_raw_cols(cols: &str) -> bool {
    ["raw_open", "raw_high", "raw_low", "raw_close"]
        .iter()
        .all(|c| cols.split(',').any(|x| x == *c))
}

#[derive(Debug, Clone)]
pub struct Decision {
    pub ts_code: String,
    pub time: String,
    pub action: String, // "buy" | "sell"（hold 已被过滤）
    /// 显式**数量**（契约 v2，manage 用）；缺列或 NULL = 旧语义。
    /// 🔴 2026-11-02 口径统一：这是**全域统一的第一优先级**（`qty > weight > frac`），
    /// 且加密域是**币数量（f64 6 位小数）**、A 股/ETF 是**股数（整手）**、期货是**手数**。
    pub qty: Option<i64>,
    /// **初始保证金占账户权益的比例**（2026-11-02 老板裁决 A/B 后**单义**）。
    ///
    /// 公式（加密域，老板 2026-11-02 当面确认）：
    /// `保证金 = 权益 × frac` → `名义 = 保证金 × 交易所杠杆` → `数量 = 名义 ÷ 成交价`。
    /// 🔴 **基数是权益，不是可用现金**（旧口径是现金 ⇒ 越买越少、每笔比例漂移）。
    /// 资金不够 ⇒ 账本**拒单**（`保证金不足：需 X（保证金 Y + 手续费 Z），可用现金 W`），不缩量。
    /// · 加密：`leverage` 是币安整数 ⇒ 名义 = 权益 × frac × 杠杆；
    /// · A 股/ETF（**独立系统，未纳入本次统一**）：仍是 `可用现金 × frac`，`leverage ≡ 1`；
    /// · 期货（独立系统）：`frac × 可用资金` 作保证金，再按合约保证金率折手数。
    /// ⚠️ 它**不是**目标权重（那是 `weight`），也**不是**"部分卖出比例"（那是 `close_frac`）。
    ///
    /// 🔴 **只许给一列**：同一行同时给 `qty`/`weight`/`frac` 中的多列 ⇒ 由**策略层**报错
    /// （`pipeline.check_sizing_columns`，只对加密）；引擎的接受面不变（多种说法照收，
    /// 都归一到"标的 + 数量"，和交易所一样），本处按 `qty > weight > frac` 取值并计数。
    pub frac: Option<f64>,
    /// **原始决策时间**（P6，2026-10-19）：挂单跨日时 `time` 会被推进到 `as_of`
    /// （否则次日又从头试已试过的 bar），但**成交回报的 `decision_time` 必须仍是原始时间**
    /// —— 否则对拍/审计里"同一笔决策"认不出来（实测：31 笔"丢失" + 18 笔"多出"其实是同一批）。
    /// 非挂单决策为 `None`（= 用 `time`）。
    pub orig_time: Option<String>,
    /// **目标权重**（契约 v6，P4 2026-10-19）：`weight` 列 = 该标的**目标市值 / 当前权益**。
    /// 引擎按 `权益×weight − 已有市值` 算本次买入金额 —— 与 `frac`（现金比例）的关键差别是
    /// **分母是权益且是目标值**，因此 K 只等权组合可以用 `weight=1/K` 直接表达，
    /// 不会出现「逐笔顺序扣减 ⇒ 权重几何递减」（实测 8 只组合 top1 权重 0.80、
    /// 结果对 prio 从 −12% 摆到 +107%，见 `strategy-dev` 铁律 9）。
    /// 缺失/NULL ⇒ None（旧决策文件与既有路径**逐位不变**）。
    /// 🔴 2026-11-02 口径统一：三列同给时的优先级**全域固定** `qty > weight > frac`
    /// （加密此前是 `weight > frac > qty`，与 A 股相反；见 `stats.sizing_conflicts_n`）。
    pub weight: Option<f64>,
    /// **每笔杠杆**（契约 v7，2026-10-22 / 缺陷单 DEF-20261022-03 ②）：可选列 `leverage`。
    /// `Some(l)` ⇒ 这一笔用 `l` 倍杠杆；缺列/NULL ⇒ `None` ⇒ 引擎回落**全局** `--leverage`
    /// （`cfg.leverage`）—— 缺列时行为与引入前**逐字节不变**（旧决策文件没有该列）。
    /// 只在加密引擎消费（`engine_crypto`）；A 股/期货引擎**不读**该字段（无杠杆概念）。
    ///
    /// 🔴 为什么需要它：加密的「多空各自不同杠杆」原先只能退化成 frac 乘数
    /// （`long_scale`/`short_scale`）—— 那是"仓位"语义，不是"保证金效率"；
    /// 用全局 `--leverage` 替代会让强平次数从 5 次爆到 32 次（实测 2x，见缺陷单 §4.2）。
    pub leverage: Option<f64>,
    /// **部分平仓比例**（契约 v7，2026-10-22 / DEF-20261022-03 ③）：可选列 `close_frac`。
    /// `Some(f)`（0 < f ≤ 1）= 本笔**平仓**只平掉当前持仓的 `f`（`PfCrypto::close(…, Some(size·f), …)`）；
    /// 缺列/NULL ⇒ 全平（既有行为**逐字节不变**）。
    ///
    /// 语义边界（fail-closed，不静默忽略）：它**只对平仓路径有意义** —— 决策方向与当前持仓
    /// 相反时才是平仓。若一条决策不具备平仓语义（空仓 / 同向加仓）却带了 `close_frac`，
    /// 加密引擎**拒单**并说明原因，而不是悄悄当没看见。
    pub close_frac: Option<f64>,
    /// 排序优先级（契约 v3，2026-09-29）：可选列；同成交时点+同决策时点的 buy 按 prio
    /// 升序先执行（None=最后，其后仍按 ts_code）——深度选股协议；缺列/NULL=现行为
    pub prio: Option<f64>,
    /// **仅减仓**（契约 v4，2026-10-03 review C-2）：可选列；true = 该决策只允许
    /// 「平掉反向持仓」，空仓或已持同向**一律拒单**（进 rejects，可见）。
    ///
    /// 🔴 为什么必须有它：两遍管线的 manage 依据**冻结的参考态**（pipeline 首轮后冻结
    /// `ref_state`），而引擎从初始状态重放 ⇒ 参考态方向与终跑实时方向**可能分叉**；
    /// 加密引擎又是目标方向协议（`buy` 空仓=开多、持多=加多）⇒「参考态持空 → 发 buy 平空」
    /// 这条决策在终跑会变成**开多/加多**，且无任何告警。
    /// 实测（`工作区\加密交付评估_20261002\_run_manage`）：参考态三标的皆 short，
    /// 终跑 125 笔成交**全是 buy**（increase 122 / open 3）、close 与 sell 各 0 笔，
    /// 终态仓位比参考态放大 8~11 倍，而报告侧仍显示「收敛 ✅ / manage_rejects 0」。
    ///
    /// 缺列/NULL = false ⇒ A 股与历史决策文件**逐位不变**（A 股引擎不读该字段）。
    pub reduce_only: bool,
    /// **腿标签**（契约 v8，2026-11-08 / DEF-20261108-03）：可选列 `leg`。
    ///
    /// 「腿」= 策略给一笔仓位起的**不透明标签**（如 `panic` / `lb` / `sh`）—— 引擎**不解释**
    /// 它的含义，只把它当成「同一标的下可以分别减仓的份额桶」。缺列/NULL ⇒ `None`
    /// ⇒ 引擎不启用腿账本，行为与本字段引入前**逐字节不变**（见 `engine_crypto::LegBook`）。
    ///
    /// 只有**加密**引擎消费它（A 股现货无杠杆/单腿，期货见下）；其它域出现该列 ⇒
    /// `check_decision_columns` 按消费矩阵拒单（`bad_args`，不静默忽略）。
    ///
    /// 🔴 为什么它必须是引擎列而不是"策略自己记"：`close_frac` 现在打的是**标的净持仓**
    /// ⇒ 同一标的已有别的腿时，减 25% 会连带削掉别的腿（实测 106/605 = 17.5% 的 panic
    /// 开仓落在复合仓）；而 `trades` 又是 11 列、无 leg/frac/leverage ⇒ 事后**归不出腿**
    /// （sh 与 lb 的 `frac` 完全相同）。两条都只能靠"引擎记腿"解决，见缺陷单 DEF-20261108-03。
    pub leg: Option<String>,
    /// **保护性止损价**（契约 v9，2026-11-10 / 加密域重构 W3 的 B5；老板拍板 A）。
    ///
    /// 语义（**只对加密引擎生效**，且只在 `--bar-path != off` 时）：
    /// 开/加仓决策若带 `stop_px`，引擎给该仓位挂一个**价格触发**的保护性止损 ——
    /// 价格穿过该价位的那一腿就按**该价位**成交（不是等下一根开盘）。多单：`price ≤ stop_px`
    /// 触发；空单：`price ≥ stop_px` 触发。平/减仓决策带它 ⇒ **拒单**（对平仓没有意义）。
    ///
    /// 🔴 **缺列 / NULL 必须逐位回到旧行为**（这是"只许加列"的硬要求，与 `leg` 同一套做法）：
    /// 缺列 ⇒ SELECT 里 `NULL::DOUBLE` ⇒ `None` ⇒ 引擎不挂止损、`--bar-path` 也退化为
    /// "没有价位可判" ⇒ 读数与今天逐字节相同（判据 `bar_path_off_is_bit_identical` /
    /// `stop_px_null_keeps_behavior_identical`）。
    ///
    /// ⚠️ **与 `--bar-path off` 组合 ⇒ `bad_args`**：`off` 时引擎不做腿内判定，
    /// 带 `stop_px` 就等于"读进来却不影响成交价" = `DEF-20261026-20` 要防的**装饰列**
    /// ⇒ 宁可拒跑，也不许静默忽略。
    pub stop_px: Option<f64>,
    /// **止盈价**（契约 v9，2026-11-10，与 `stop_px` 同批）。
    ///
    /// 为什么需要它（**这是 4 腿判定能产生差异的前提**）：一根 bar 里只有**一个**保护性价位时，
    /// "先高后低 / 先低后高"**必然同值**（单调下穿一定先碰到更高的那个价位 ⇒ 止损与强平谁先
    /// 都一样）。只有**同一仓位在 bar 两侧各有一个价位**（止损在下 / 止盈在上），bar 内路径
    /// 才真的决定"先触发哪个" ⇒ 4 腿展开才有意义。语义：多单 `price ≥ tp_px` / 空单
    /// `price ≤ tp_px` 触发，按 `tp_px` 成交（与止损对称）。
    ///
    /// 缺列 / NULL ⇒ 无此行为（同 `stop_px` 的零回归承诺）。
    pub tp_px: Option<f64>,
    /// **订单类型**（契约 v10，2026-11-25）：可选列 `order_type`，取值对齐币安
    /// `MARKET / LIMIT / STOP_MARKET / TAKE_PROFIT_MARKET / STOP / TAKE_PROFIT`
    /// （`TRAILING_STOP_MARKET` 未建模 ⇒ 显式拒）。
    ///
    /// 缺列 / NULL ⇒ **市价单**（= 引擎现有行为：成交价按 `fill_mode` 取 `exec_open`/`exec_close`）
    /// ⇒ 旧决策文件**逐字节不变**。语义正本 = `sim_core::order`（模块文档有完整语义表与
    /// 币安链接），成交价规则一句话：
    ///
    /// * `LIMIT`：挂进簿；开盘已越价 ⇒ 吃单 @开盘价，否则簿内触及 ⇒ **maker** @`limit_px`；
    /// * `STOP_MARKET`/`TAKE_PROFIT_MARKET`：触发后**市价**成交（跳空感知：
    ///   开盘已穿触发价 ⇒ 成交在开盘价，可能远差于触发价）；
    /// * `STOP`/`TAKE_PROFIT`：触发后转**限价腿**（触发价≠限价，限价不利就挂着不成交）。
    ///
    /// 🔴 与 `stop_px`/`tp_px` 的分工：那两个是**仓位挂着的**保护性价位（等价
    /// `closePosition=true` 的交易所侧条件单）；本列是**决策行自带**的订单
    /// （等价 `New Order` / `New Algo Order`）。两者可同时出现（先按订单成交、再给仓位挂价位）。
    pub order_type: Option<String>,
    /// **限价**（契约 v10）：`LIMIT`/`STOP`/`TAKE_PROFIT` 必填，其余类型**给了就拒**
    /// （币安 `MARKET`/`*_MARKET` 没有 `price` 参数 ⇒ 拒绝静默忽略）。
    pub limit_px: Option<f64>,
    /// **触发价**（契约 v10）：条件单必填，非条件单**给了就拒**。
    ///
    /// 触发方向（对齐币安）：`STOP*` ⇒ 买 `≥`/卖 `≤` 触发；`TAKE_PROFIT*` ⇒ 镜像。
    /// ⚠️ 只支持 `CONTRACT_PRICE`（K 线即成交价口径）；`workingType=MARK_PRICE` 未建模。
    pub trigger_px: Option<f64>,
    /// **`timeInForce`**（契约 v10）：`GTC`（缺省）/ `IOC` / `FOK` / `GTX`（`GTD` 未建模）。
    ///
    /// 只作用于**限价腿**：`IOC`/`FOK` 未立即成交即撤（本引擎无部分成交 ⇒ 两者同效），
    /// `GTX` = 只做 maker（会成交就撤）。对市价单无效果（币安同样）。
    pub tif: Option<String>,
}

pub struct Store {
    con: Connection,
    /// 每标的 [(date, 该日最后一根**原始价**收盘)]（按日升序）→ prev_close 二分（涨跌停判定）。
    /// 有 raw_close 用它（涨跌停基准必须是真实价），否则回退 close —— 旧行为逐位一致。
    day_close: HashMap<String, Vec<(String, f64)>>,
    codes: Vec<String>,
    /// bars 视图带齐备 raw_* 四列（双视图 lake2）—— 决定取价走原始价还是回退信号价
    bars_has_raw: bool,
    /// intraday 视图带齐备 raw_* 四列（分钟快照目前由 kline 前复权物化，尚无 raw 列）
    intra_has_raw: bool,
    /// decisions 快照列存在性（旧决策文件无 qty/frac 列 → 全空，逐字节兼容）
    dec_has_qty: bool,
    dec_has_frac: bool,
    /// 契约 v6（P4，2026-10-19）：决策带 `weight` 列（目标权重，占权益比例）
    dec_has_weight: bool,
    /// 契约 v7（2026-10-22 / DEF-20261022-03）：决策带 `leverage` 列（每笔杠杆）与
    /// `close_frac` 列（部分平仓比例）。缺列 ⇒ 恒 None（旧决策文件逐字节不变）
    dec_has_leverage: bool,
    dec_has_close_frac: bool,
    dec_has_prio: bool,
    /// 契约 v4：决策带 `reduce_only` 列（仅加密 manage 平仓单会写 true）
    dec_has_reduce_only: bool,
    /// 契约 v8（2026-11-08 / DEF-20261108-03）：决策带 `leg` 列（腿标签）。
    /// 缺列 ⇒ 恒 None ⇒ 引擎不启用腿账本（行为与本列引入前**逐字节不变**）
    dec_has_leg: bool,
    /// 契约 v9（2026-11-10 / B5）：决策带 `stop_px` / `tp_px` 列（价格触发型出场价位）。
    /// 缺列 ⇒ 恒 None ⇒ 引擎不挂价位（行为与本列引入前**逐字节不变**）
    dec_has_stop_px: bool,
    dec_has_tp_px: bool,
    /// 契约 v10（2026-11-25）：决策带 `order_type` / `limit_px` / `trigger_px` / `tif`
    /// （订单类型与成交价建模）。缺列 ⇒ 恒 None ⇒ 全部按**市价单**跑
    /// （行为与本组列引入前**逐字节不变**）
    dec_has_order_type: bool,
    dec_has_limit_px: bool,
    dec_has_trigger_px: bool,
    dec_has_tif: bool,
    /// decisions 的**完整列清单**（`DESCRIBE decisions` 的原样顺序）—— 列白名单校验用
    /// （[`check_decision_contract_columns`]，DEF-20261026-20）。为什么不复用上面那组
    /// `dec_has_*`：那些是"能力列在不在"，回答不了"有没有**契约外**的列"（开放集合）。
    dec_all_cols: Vec<String>,
    /// 分钟成交快照是否挂载（--bars-intraday；挂载时成交 bar 查找走它）
    has_intraday: bool,
}

/// 日线 bars 载入的**内存阀**（行数上限）：三引擎共用唯一来源（P5，2026-10-19）。
///
/// 取值依据：A 股全市场 × 十年日线 ≈ 千万行级；15M 给足余量又能在爆量时 fail-closed
/// （超限报 `rejected`，不静默降级 —— 静默截断会让回测"成功但全错"）。
///
/// 🔴 **覆盖方式 = 环境变量 [`BAR_ROWS_LIMIT_ENV`]**（`ADATA_BAR_ROWS_LIMIT`，
/// DEF-20261025-02，2026-10-25）：**不设 = 本常量（逐位不变）**；设了 = 显式 opt-in
/// 改阀；非法值（0 / 负数 / 非数字 / 空串 / 超 [`BAR_ROWS_LIMIT_MAX`]）**fail-closed**
/// 报 `bad_args`，绝不静默回落缺省。解析与留痕只在 [`bar_rows_limit`] 一处，
/// 别在别处再读这个环境变量（"同一个阀散落两处"是本仓前科：P5 之前三个引擎各写一遍）。
pub const BAR_ROWS_LIMIT: u64 = 15_000_000;

/// 覆盖口的环境变量名 —— **全仓唯一字面量**（连文案里的报错都引用它，改名只改这里）。
pub const BAR_ROWS_LIMIT_ENV: &str = "ADATA_BAR_ROWS_LIMIT";

/// opt-in 的**硬上限**（行）：超过它一律 `bad_args`（**不静默夹到上限** —— 夹了等于
/// 让"我要 200M"变成"给了 100M 然后静默截断"）。
///
/// 换算依据（**动 `Bar` 的字段必须重算** —— 单测 `bar_layout_is_pinned` 会因此变红）：
/// `size_of::<Bar>()` = 160 B（2×String 48 + 6×f64 48 + 4×Option\<f64\> 64）＋每根 bar
/// **两个 String 的堆分配**（10 字节内容，分配器按 16~32 B 取整）＋`Vec` 倍增余量
/// ⇒ 实测口径约 **200~280 B/行**。100M 行 ⇒ 约 **20~28 GB**，已顶到本机 31.9 GB 的
/// **85% 红线（≈27 GB）** ⇒ 再大不是"调个环境变量"能解决的：那要改引擎省内存
/// （`Bar.date` 由 `time` 派生、按标的分块流水线），属另开的单（DEF-20261025-02 §5.3）。
pub const BAR_ROWS_LIMIT_MAX: u64 = 100_000_000;

/// bars 内存阀的**来源**（产物留痕的两态：`default` / `env`）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BarRowsSource {
    /// 常量缺省（未设环境变量 ⇒ 与引入覆盖口之前**逐位相同**）
    Default,
    /// 环境变量显式覆盖
    Env,
}

impl BarRowsSource {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Default => "default",
            Self::Env => "env",
        }
    }
}

/// bars 内存阀的**生效值**（值 + 来源 + 原始串）—— `--json` 的 `data.bars_rows` 就是它。
///
/// 为什么要"来源"而不只是"值"：缺省 15000000 与 `ADATA_BAR_ROWS_LIMIT=15000000`
/// 数值相同、语义不同（后者是有人显式指定过）。只记数值 ⇒ 事后无法分辨
/// "这一轮放宽过没有"（缺陷单 §5.1 的全部诉求）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BarRowsLimit {
    /// 生效上限（行）
    pub limit: u64,
    pub source: BarRowsSource,
    /// 环境变量**原始串**（`source=Default` 时 None）—— 留痕不靠"复原猜"
    pub env_raw: Option<String>,
}

impl BarRowsLimit {
    /// 机器可读留痕（引擎 `--json` 的 `data.bars_rows`）：**缺省也写**。
    pub fn to_json(&self) -> serde_json::Value {
        serde_json::json!({
            "limit": self.limit,
            "source": self.source.as_str(),
            "default": BAR_ROWS_LIMIT,
            "max": BAR_ROWS_LIMIT_MAX,
            "env": BAR_ROWS_LIMIT_ENV,
            "env_raw": self.env_raw,
        })
    }

    /// 人可读播报（stderr）—— **只在环境变量生效时**打；进程内最多一次
    /// （bars 与 intraday 两处调用不会各打一行）。
    ///
    /// `WARN:` 前缀不是花样：`apps/strategy/pipeline.py::_run_exe` 只转发以 `WARN:`
    /// 开头的引擎 stderr 行，别的会**静默丢掉** ⇒ 不带前缀的播报在 `python -m strategy
    /// backtest` 这条主路径上根本到不了人眼（实测 `--liq-order` 的废弃警告就曾这样消失）。
    fn announce(&self) {
        if self.source != BarRowsSource::Env {
            return;
        }
        static ONCE: std::sync::Once = std::sync::Once::new();
        let verb = if self.limit > BAR_ROWS_LIMIT {
            "放宽"
        } else if self.limit < BAR_ROWS_LIMIT {
            "收紧"
        } else {
            "显式指定（与缺省同值）"
        };
        let gb = self.limit as f64 * 250.0 / 1e9; // 按 ~250 B/行 估（见 BAR_ROWS_LIMIT_MAX）
        let msg = format!(
            "WARN: {}={:?} 已生效 ⇒ bars 内存阀 {verb}为 {} 行（缺省 {BAR_ROWS_LIMIT}，硬上限 \
             {BAR_ROWS_LIMIT_MAX}；按 ~250 B/行 ≈ {gb:.1} GB RSS）。放宽的是**内存保护**、不是正确性\
             判据：先跑 `python scripts\\v2\\内存守卫.py --check`，且不要与别的重活并发。\
             本值已记入 --json 的 data.bars_rows。",
            BAR_ROWS_LIMIT_ENV,
            self.env_raw.as_deref().unwrap_or(""),
            self.limit
        );
        ONCE.call_once(|| eprintln!("{msg}"));
    }
}

/// **纯函数**解析（不读环境、不打 stderr）—— 单测全压在这一层，覆盖每条非法分支。
///
/// `raw` = 环境变量的值（`None` = 未设置）。判据（全部 `bad_args`，**不静默回落缺省**）：
/// 空串 / 负数 / 非纯十进制数字 / `0` / 超过 [`BAR_ROWS_LIMIT_MAX`]。
/// 允许首尾空白（shell 里 `VAR=" 70000000 "` 是常见误写，去掉空白后语义明确）；
/// **不接受** `+`、下划线、十六进制、小数、单位（`70M`）—— "看起来像数字"的写法
/// 一旦猜，就会有人以为生效了而其实没有。
pub fn parse_bar_rows_limit(raw: Option<&str>) -> Result<BarRowsLimit, String> {
    let Some(s) = raw else {
        return Ok(BarRowsLimit {
            limit: BAR_ROWS_LIMIT,
            source: BarRowsSource::Default,
            env_raw: None,
        });
    };
    let t = s.trim();
    if t.is_empty() {
        return Err(format!(
            "bad_args: {BAR_ROWS_LIMIT_ENV} 为空（值 {s:?}）—— 空值既不是「未设置」也不是行数。\
             要么给它一个正整数（如 70000000），要么把该环境变量整个删掉（删掉 = 缺省 {BAR_ROWS_LIMIT}）。\
             按缺省静默回落会让「我明明设了」与「设了没生效」无法区分，故此处 fail-closed。"
        ));
    }
    if t.starts_with('-') {
        return Err(format!(
            "bad_args: {BAR_ROWS_LIMIT_ENV}={s:?} 是负数 —— 行数上限须为正整数（如 70000000）"
        ));
    }
    if !t.bytes().all(|b| b.is_ascii_digit()) {
        return Err(format!(
            "bad_args: {BAR_ROWS_LIMIT_ENV}={s:?} 不是十进制正整数（只接受 0-9 数字；\
             不接受正负号/下划线/十六进制/小数/单位，如 70000000）"
        ));
    }
    let v: u64 = t.parse().map_err(|_| {
        format!("bad_args: {BAR_ROWS_LIMIT_ENV}={s:?} 超出 u64 可表示范围（行数上限没那么大）")
    })?;
    if v == 0 {
        return Err(format!(
            "bad_args: {BAR_ROWS_LIMIT_ENV}=0 无意义 —— 0 会让任何一次回测都被拒（行数上限须 ≥ 1）"
        ));
    }
    if v > BAR_ROWS_LIMIT_MAX {
        return Err(format!(
            "bad_args: {BAR_ROWS_LIMIT_ENV}={v} 超过硬上限 {BAR_ROWS_LIMIT_MAX} 行 —— \
             按 ~250 B/行 约 {:.1} GB RSS（本机 31.9 GB，85% 红线 ≈ 27 GB）；\
             更大的窗口要靠省内存的引擎改造（DEF-20261025-02 §5.3），不是调大这个变量。",
            v as f64 * 250.0 / 1e9
        ));
    }
    Ok(BarRowsLimit {
        limit: v,
        source: BarRowsSource::Env,
        env_raw: Some(s.to_string()),
    })
}

// ══════════════════════════════════════════════════════════════════════════════
// 决策「能力列」× 三域消费矩阵（唯一真相 —— DEF-20261026-08，2026-10-26）
// ══════════════════════════════════════════════════════════════════════════════
//
// 病灶：`Decision` 是**三域共享**的解析结构（6 个可选能力列），但三个引擎的**消费矩阵**
// 不完整 —— 期货 `engine_fut.rs` 全文不读 `weight`（`FutDecision` 只有 5 字段）：
// 解析层把列读进来、消费层不碰 ⇒ **静默丢弃**，仓位按 `qty`/`frac`/`size_fraction` 另算，
// 而报告里一切正常（`DEF-20261022-02` 在加密域已吃过一次：实测 50 笔成交 / **1,511 拒单**）。
//
// 判据（fail-closed）：**本域不消费的列出现在决策文件里 ⇒ `bad_args`**，文案给出域、列名、
// 替代写法与"要补实现走功能单"。**不是**"实现了但不生效"，而是"没实现就明说"。
//
// ⚠️ 为什么按**列存在**判而不是"该列有非空值"：列存在 = 决策文件明确声称要按它下仓位；
// 值全 NULL 的列也不会改变行为，但让口径含糊（同一个文件在 A 域按 weight、在 B 域按 qty）。
// 实测（2026-10-26 探针，`_probe_dec_cols2.py`）：存量三域 `decisions_final.parquet`
// **都不带** `weight`/`leverage`/`close_frac`（除加密，而加密本就消费它们）⇒ 本守卫不会
// 误伤任何历史 run。

/// 决策能力列 —— **哪个引擎真的消费它**
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DecisionFieldSpec {
    pub column: &'static str,
    pub ashare: bool,
    pub crypto: bool,
    pub fut: bool,
    /// 本域不消费时的替代写法（写进 bad_args 文案，别让调用侧只能猜）
    pub hint: &'static str,
}

/// 三域引擎对决策能力列的**消费矩阵**（唯一真相；新增一列 ⇒ 只改这里 + 三个引擎补实现或补拒单）
pub const DECISION_FIELD_SPECS: &[DecisionFieldSpec] = &[
    DecisionFieldSpec {
        column: "qty",
        ashare: true,
        crypto: true,
        fut: true,
        hint: "",
    },
    DecisionFieldSpec {
        column: "frac",
        ashare: true,
        crypto: true,
        fut: true,
        hint: "",
    },
    DecisionFieldSpec {
        column: "weight",
        ashare: true,
        crypto: true,
        // 🔴 本格就是 DEF-20261026-08：期货**没实现** weight（`FutDecision` 5 字段）。
        //    语义对期货是成立的（名义额 / 权益），所以不是"不适用"而是**能力缺口**；
        //    补实现要先定保证金口径，属功能单，本格保持 false（fail-closed 而不是静默忽略）。
        fut: false,
        hint: "期货暂未实现 `weight`，且**已登记为不做**（DEF-20261110-95；理由/重新开启条件见\
               `.agents\\docs\\策略层契约.md` §8.1：口径未定 = 名义/权益 vs 保证金/权益）；\
               本域请用 `qty`（整手）或 `frac`（占可用资金的保证金比例）",
    },
    DecisionFieldSpec {
        column: "leverage",
        // A 股无杠杆概念（现货多头 + T+1），期货杆杆写在品种保证金率（`--specs`）里
        ashare: false,
        crypto: true,
        fut: false,
        hint: "杠杆只在加密永续引擎消费（`--leverage` 全局 / `leverage` 列逐笔）；\
               期货的杠杆由 `--specs` 的 `margin_rate` 决定，A 股无杠杆概念",
    },
    DecisionFieldSpec {
        column: "close_frac",
        ashare: false,
        crypto: true,
        fut: false,
        hint: "部分平仓比例只在加密引擎消费；A 股/期货请用 `qty`/`frac` 表达减仓",
    },
    DecisionFieldSpec {
        column: "reduce_only",
        ashare: true,
        crypto: true,
        fut: true,
        hint: "",
    },
    DecisionFieldSpec {
        // 契约 v8（2026-11-08 / DEF-20261108-03）：腿标签只在加密引擎消费。
        // A 股现货是单腿（无杠杆/无做空）⇒「腿」没有对应物；期货本轮未实现
        // （要先定「多空两条腿 + 逐合约保证金」的口径，属另开的单）⇒ 两者出现该列一律
        // `bad_args`，**不静默忽略**（忽略 = 策略以为按腿减，实际打净持仓 = 本缺陷的原始形态）。
        column: "leg",
        ashare: false,
        crypto: true,
        fut: false,
        hint: "腿标签只在加密引擎消费（`leg` 列 + `close_frac` 一起用 = 只减指定腿）；\
               A 股现货单腿无此概念，期货本轮未实现（见 DEF-20261108-03）",
    },
    // 契约 v9（2026-11-10 / 加密域重构 W3 的 B5，老板拍板 A）：价格触发型出场价位。
    // 只有加密引擎在 `--bar-path != off` 时按 bar 内 4 腿判定；A 股/期货不消费 ⇒ 出现即
    // `bad_args`（**不静默忽略**：读进来却不影响成交价正是 DEF-20261026-20 的病灶形态）。
    DecisionFieldSpec {
        column: "stop_px",
        ashare: false,
        crypto: true,
        fut: false,
        hint: "价格触发止损只在加密引擎消费，且必须同时给 `--bar-path h_first|l_first`；\
               A 股/期货请在信号状态机里表达止损（本域无逐价位撮合）",
    },
    DecisionFieldSpec {
        column: "tp_px",
        ashare: false,
        crypto: true,
        fut: false,
        hint: "价格触发止盈只在加密引擎消费，且必须同时给 `--bar-path h_first|l_first`；\
               A 股/期货请在信号状态机里表达止盈",
    },
    // 契约 v10（2026-11-25）：订单类型与成交价建模（限价单 / 条件单）。
    // 只有加密引擎消费（A 股无杠杆、无 T+0、无逐笔挂单模型；期货本轮未实现）⇒
    // 出现即 `bad_args`（**不静默忽略**：读进来却不影响成交价正是 DEF-20261026-20 的病灶形态）。
    DecisionFieldSpec {
        column: "order_type",
        ashare: false,
        crypto: true,
        fut: false,
        hint: "订单类型只在加密引擎消费（MARKET/LIMIT/STOP_MARKET/TAKE_PROFIT_MARKET/STOP/TAKE_PROFIT）；\
               A 股/期货的入场价口径固定为下一根开盘（`--fill-mode`）",
    },
    DecisionFieldSpec {
        column: "limit_px",
        ashare: false,
        crypto: true,
        fut: false,
        hint: "限价只在加密引擎消费，且必须配 `order_type=limit|stop|take_profit`",
    },
    DecisionFieldSpec {
        column: "trigger_px",
        ashare: false,
        crypto: true,
        fut: false,
        hint: "触发价只在加密引擎消费，且必须配条件单类型（`stop_market|take_profit_market|stop|take_profit`）",
    },
    DecisionFieldSpec {
        column: "tif",
        ashare: false,
        crypto: true,
        fut: false,
        hint: "timeInForce 只在加密引擎消费（GTC/IOC/FOK/GTX；只作用于限价腿）",
    },
];

// ⚠️ **`prio` 故意不在本矩阵里**（2026-10-26 查证后决定，别"顺手补上"）：//   ① 它是**排序提示**、不是仓位/方向能力列（不改变任何成交口径）；
//   ② `engine_fut` 对它的引用是 **0 次** —— 期货按 `step` 排序（装配层已把顺序写进 `step`），
//      而 `prio` 列在**存量期货 decisions 里都存在**（实测探针 24 份，值恒 NULL）；
//   ③ 若按"列存在即拒"把它纳入矩阵，那 24 份历史 run 会**全部 rc=2** ⇒ 违反"改动不许破既有 run"。
//   ⇒ 要收紧它属于"改判据"（需老板拍板 + 重冻基线），不是本单能自走的修复。

/// 引擎所属的**市场域**（消费矩阵校验用；与 `main.rs::Market` 一一对应）
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DecisionDomain {
    AShare,
    Crypto,
    Fut,
}

impl DecisionDomain {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::AShare => "A 股",
            Self::Crypto => "加密",
            Self::Fut => "期货",
        }
    }

    fn supports(self, s: &DecisionFieldSpec) -> bool {
        match self {
            Self::AShare => s.ashare,
            Self::Crypto => s.crypto,
            Self::Fut => s.fut,
        }
    }
}

/// **消费矩阵校验**：决策文件里出现本域**不消费**的能力列 ⇒ `bad_args`。
///
/// `present` = 决策文件里实际存在的列名（[`Store::decision_columns`]，期货侧由
/// `FutStore::open` 自己传 DESCRIBE 的结果）。未知列名一律忽略（由各引擎的必需列校验负责）。
pub fn check_decision_columns(domain: DecisionDomain, present: &[&str]) -> Result<(), String> {
    let bad: Vec<&DecisionFieldSpec> = DECISION_FIELD_SPECS
        .iter()
        .filter(|s| present.contains(&s.column) && !domain.supports(s))
        .collect();
    if bad.is_empty() {
        return Ok(());
    }
    let lines: Vec<String> = bad
        .iter()
        .map(|s| format!("`{}`（{}）", s.column, s.hint))
        .collect();
    Err(format!(
        "bad_args: 决策文件带 {} 列，但 **{}引擎不消费**它 —— 拒绝静默忽略：\
         该列会被读进来却不影响任何仓位，而报告一切正常（假读数）。\
         要么删掉该列，要么按提示换成本域支持的写法；\
         要补实现请走功能单（引擎缺能力 ≠ 参数不生效）。",
        lines.join(" / "),
        domain.as_str()
    ))
}

// ══════════════════════════════════════════════════════════════════════════════
// decisions **列白名单**（DEF-20261026-20，2026-10-26）—— 与上面的「能力列消费矩阵」**分开**
// ══════════════════════════════════════════════════════════════════════════════
//
// 病灶（`stop_loss` 事件）：策略可以在信号 SQL 里多写一列（如 `0.15 AS stop_loss`），
// **全链路无人读** ⇒ 策略作者以为"设了 15% 硬止损"，实际回测里没有这道止损，
// 且不报错、不告警、产物里还留着该列 ⇒ **风控被高估**（实测：把 15% 改 1% 再改关闭，
// 三段读数**逐位相同**）。
//
// 🔴 **为什么它是独立的一套判据、不并进 `DECISION_FIELD_SPECS`**（Lead 2026-10-26 明确要求）：
//   · 能力列是**封闭集合**（`qty/frac/weight/leverage/close_frac/reduce_only`）——
//     "引擎**读不读**它"，答案是逐域已知、可穷举的；拒单口径是"本域没实现"。
//   · 未知列是**开放集合**（谁都能起个名字）—— 只能答"它**不在契约里**"，
//     拒单口径是"这一列不存在，请改契约或改用诊断列前缀"。
//   两者失败原因不同、给调用侧的动作不同 ⇒ **两张表、两条判据**，各自能单独变红。
//
// 白名单与 Python 侧 `scripts\v2\策略契约\契约校验.py::DECISION_COLUMNS` **必须一致**
// （判据：`input::tests::decision_allowlist_matches_python_contract` 直接读那份 py 源码对拍）。

/// decisions 的**契约列**（20 列；与 Python 契约校验同一份口径）
pub const DECISION_CONTRACT_COLUMNS: &[&str] = &[
    "ts_code",
    "time",
    "action",
    "qty",
    "prio",
    "frac",
    "weight",
    "leverage",
    "close_frac",
    "reduce_only",
    "note",
    "signal",
    "step",
    // 契约 v8（2026-11-08 / DEF-20261108-03）：腿标签。
    // 「只许加列」的既有纪律：缺列时必须回落旧行为（`NULL::VARCHAR`），落盘侧缺列就不写
    // 该列（schema 逐字节不变）；判据 = `engine_crypto::tests::leg_*` +
    // `input::tests::decision_allowlist_matches_python_contract`（与 Python 白名单对拍）。
    "leg",
    // 契约 v9（2026-11-10 / 加密域重构 W3 的 B5，老板拍板 A）：**价格触发型出场价位**。
    // 只有加密引擎消费，且只在 `--bar-path != off` 时生效（`off` + 带列 ⇒ bad_args）。
    // 缺列 ⇒ `NULL::DOUBLE` ⇒ 不挂价位 ⇒ 读数逐字节不变（判据见 `Decision::stop_px` 的 doc）。
    "stop_px",
    "tp_px",
    // 契约 v10（2026-11-25）：**订单类型与成交价建模**（限价单 / 条件单）。
    // 只有加密引擎消费；缺列 ⇒ 全部按市价单跑 ⇒ 读数逐字节不变（判据
    // `engine_crypto::tests::order_*` + `input::tests::decision_allowlist_matches_python_contract`）。
    // 🔴 语义正本 = `sim_core::order`（含币安链接与"触发方向/跳空/挂单"三张规则表）。
    "order_type",
    "limit_px",
    "trigger_px",
    "tif",
];

/// **诊断列**前缀规则：`c<三位数字>_*`（如 `c000_hold_days`）。
///
/// 为什么给这一族开绿灯：参数扫描（`strategy sweep`）会按变体名生成 `c000_<参数名>` 列，
/// 存量 9 份 sweep 产物就带这种列（实测 4210 份 decisions 里 9 份）。它是**策略自用中间量**，
/// 引擎不读、也不得冒充风控字段（`stop_loss` 这名字看着像风控，所以**不许**走这条豁免）。
/// 规则与 Python 契约校验的 `DIAG_COL_RE = ^c\d{3}_` 逐字一致。
pub fn is_diagnostic_decision_column(name: &str) -> bool {
    let b = name.as_bytes();
    b.len() >= 5 && b[0] == b'c' && b[1..4].iter().all(u8::is_ascii_digit) && b[4] == b'_'
}

/// **列白名单校验**：decisions 出现契约里没有、也不是诊断列的列 ⇒ `bad_args` 点名。
///
/// 与 [`check_decision_columns`]（能力列消费矩阵）**互补且独立**：那套管"读不读"，
/// 这套管"存不存在"。两套都调用的地方 = 三个引擎的入口。
///
/// 实测覆盖面（2026-10-26 探针，全量 **4210 份** `decisions_final.parquet`）：
/// 列并集 = 13 契约列 + `c000_hold_days`/`c001_hold_days`（诊断列，放行）
/// ⇒ **本守卫不会误伤任何存量 run**。
pub fn check_decision_contract_columns(present: &[String]) -> Result<(), String> {
    let unknown: Vec<&str> = present
        .iter()
        .map(|s| s.as_str())
        .filter(|c| !DECISION_CONTRACT_COLUMNS.contains(c) && !is_diagnostic_decision_column(c))
        .collect();
    if unknown.is_empty() {
        return Ok(());
    }
    Err(format!(
        "bad_args: decisions 带 {} 列，但**它们不是契约列**（引擎不读 ⇒ 写了等于失效，\
         拒绝静默忽略）：契约列 = {DECISION_CONTRACT_COLUMNS:?}。\
         ⚠️ 引擎只认契约里的订单列（`order_type`/`limit_px`/`trigger_px`/`tif`）与\
         仓位保护价位列（`stop_px`/`tp_px`，加密域）—— 起别名（如 `stop_loss`/`price`）\
         等于没写；想留策略自用诊断列请用 `c<三位数字>_` 前缀\
         （例：`c000_myvar`，引擎不读它、也不会当成风控字段）。",
        unknown
            .iter()
            .map(|c| format!("`{c}`"))
            .collect::<Vec<_>>()
            .join(" / ")
    ))
}

/// 读环境变量 → **生效值**：三引擎的 bars 阀（[`Store::load_bars_default`]）与
/// `main.rs` 的 intraday 阀都只走这里。
///
/// 为什么要有这一个口：阀值原先写死在两处（`BAR_ROWS_LIMIT` / `main.rs:1237` 的
/// `15_000_000`），而 1m 全窗回测（40 只 × 990 天 = 57,024,000 行）根本跑不了 ——
/// 加密 1m 数据（7.07 亿行）只能分段跑，分段丢失跨段持仓、与 5m 连续基线不可比。
/// 放宽的是**资源保护**（行数上限），不是任何正确性判据 ⇒ 缺省必须逐位不变，
/// 且必须"显式 opt-in + 事后可追溯"（`to_json` + stderr），不许静默放宽。
///
/// 非 UTF-8 的值**也** fail-closed：`std::env::var` 的 `Err(NotUnicode)` 若当"未设置"
/// 处理，就是一个静默回落缺省的洞（有人用 UTF-16 存的注册表变量就会命中）。
pub fn bar_rows_limit() -> Result<BarRowsLimit, String> {
    let raw = match std::env::var(BAR_ROWS_LIMIT_ENV) {
        Ok(s) => Some(s),
        Err(std::env::VarError::NotPresent) => None,
        Err(std::env::VarError::NotUnicode(v)) => {
            return Err(format!(
                "bad_args: {BAR_ROWS_LIMIT_ENV} 的值不是合法 UTF-8（{v:?}）—— \
                 拒绝按「未设置」处理（那会静默回落缺省 {BAR_ROWS_LIMIT}）；请改成纯数字或删掉该变量"
            ));
        }
    };
    let lim = parse_bar_rows_limit(raw.as_deref())?;
    lim.announce();
    Ok(lim)
}

impl Store {
    /// 打开快照（parquet）并建内存视图。双快照模式（分钟撮合）时 bars = 日线快照
    /// （权益/prev_close/持仓重放），intraday = 分钟快照（成交 bar 查找，决策 time 须为其同频刻度）。
    /// 两快照的**价格口径必须一致**（都有 raw_* 或都无；否则涨跌停判定会混算 → 显性拒绝）。
    pub fn open_ex(
        bars_path: &str,
        decisions_path: &str,
        intraday_path: Option<&str>,
    ) -> Result<Store, String> {
        Self::open_ex_codes(bars_path, decisions_path, intraday_path, &[])
    }

    /// `open_ex` + **额外标的**（2026-10-21 审查 **A3** 修复）。
    ///
    /// 为什么要它：`codes` / `day_close` 原先只按
    /// `SELECT DISTINCT ts_code FROM decisions` 建，而
    /// ① `--pending-in` 读进来的**挂单标的**、② **段初持仓**（`--resume-from` 的账户快照）
    /// 都不在决策文件里 ⇒ 这些标的没有 `day_close` ⇒ 四连带后果：
    ///   · 权益漏该标的市值（不只是"报告难看"，会改变回撤/绩效结论）；
    ///   · 涨跌停判定被跳过（`prev_close=None`）；
    ///   · `filter_codes(store.codes())` 把它的**除权事件**丢掉（持有期送转/分红不入账）；
    ///   · `state/positions.parquet` 缺行。
    /// 调用方（`main.rs`）在开库**之前**从挂单文件 / 账户快照里 peek 出标的名；
    /// 完整解析与 fail-closed 仍由 `engine::run` 做（peek 失败只按"没有额外标的"降级，
    /// 因为下一步真解析会自己报错）。
    pub fn open_ex_codes(
        bars_path: &str,
        decisions_path: &str,
        intraday_path: Option<&str>,
        extra_codes: &[String],
    ) -> Result<Store, String> {
        let con =
            Connection::open(":memory:").map_err(|e| format!("bad_args: 打开内存库失败: {e}"))?;
        con.execute(
            &format!(
                "CREATE VIEW bars AS SELECT * FROM read_parquet('{}')",
                bars_path.replace('\'', "''")
            ),
            [],
        )
        .map_err(|e| format!("bad_args: 打开 bars 快照失败 {bars_path}: {e}"))?;
        con.execute(
            &format!(
                "CREATE VIEW decisions AS SELECT * FROM read_parquet('{}')",
                decisions_path.replace('\'', "''")
            ),
            [],
        )
        .map_err(|e| format!("bad_args: 打开 decisions 快照失败 {decisions_path}: {e}"))?;

        // 列校验（防错格式晚发现）；DESCRIBE 不接受预处理参数 → view 名是内部常量，format! 拼接
        let cols_of = |view: &str| -> Result<String, String> {
            con.query_row(
                &format!("SELECT group_concat(column_name) FROM (DESCRIBE {view})"),
                [],
                |r| r.get(0),
            )
            .map_err(|e| format!("bad_args: 读取 {view} schema 失败: {e}"))
        };
        let mut dec_has_qty = false;
        let mut dec_has_frac = false;
        let mut dec_has_weight = false;
        let mut dec_has_leverage = false;
        let mut dec_has_close_frac = false;
        let mut dec_has_prio = false;
        let mut dec_has_reduce_only = false;
        let mut dec_has_leg = false;
        let mut dec_has_stop_px = false;
        let mut dec_has_tp_px = false;
        // 契约 v10（2026-11-25）：订单类型与成交价建模（缺列 ⇒ 恒 NULL ⇒ 市价单）
        let mut dec_has_order_type = false;
        let mut dec_has_limit_px = false;
        let mut dec_has_trigger_px = false;
        let mut dec_has_tif = false;
        let mut bars_has_raw = false;
        // decisions 的**完整列清单**（列白名单校验用，DEF-20261026-20）
        let mut dec_all_cols: Vec<String> = Vec::new();
        for (view, req) in [
            ("bars", "ts_code,time,open,high,low,close,vol,amount"),
            ("decisions", "ts_code,time,action"),
        ] {
            let n = cols_of(view)?;
            if view == "decisions" {
                dec_all_cols = n
                    .split(',')
                    .map(|x| x.trim().to_string())
                    .filter(|x| !x.is_empty())
                    .collect();
            }
            // 必需列 = **必须包含**（不是"恰好这些"）：双视图 bars 另带 raw_*/adj_factor/d8，
            // lake 路径带 close_raw —— 额外列一律放行
            for c in req.split(',') {
                if !n.split(',').any(|x| x == c) {
                    return Err(format!("bad_args: {view} 缺少列 {c}（现有: {n}）"));
                }
            }
            if view == "bars" {
                bars_has_raw = has_raw_cols(&n);
                // 2026-10-01 全项目 review #36：**残缺 raw 列显性拒绝**。此前只有
                // 「四列齐备 / 全无」两种判定，缺一即四列全 None → 静默回退**后复权**信号价
                // 撮合（成交价/手数/资金/费用被 adj_factor 倍缩放，rc=0 无提示）。
                // 与同文件 sources.py「因子缺失 → BadArgs」的守门原则一致；也避免"看起来
                // 像双视图、实则单视图"的半套快照被误用。确需降级请显式重装 bars。
                let has_any_raw = n
                    .split(',')
                    .any(|x| x.starts_with("raw_") || x == "close_raw");
                if has_any_raw && !bars_has_raw {
                    return Err(format!(
                        "bad_args: bars 的 raw_* 列**残缺**（现有: {n}）—— \
                         双视图要求 raw_open/raw_high/raw_low/raw_close 四列齐备；\
                         缺列会被静默当成「无原始价」并以**后复权**信号价撮合，\
                         成交价/手数/资金全按 adj_factor 失真。\
                         请用 bars=lake 重新物化（来源：sources.py），\
                         或去掉全部 raw_* 列走纯信号价口径（旧行为，显式选择）。"
                    ));
                }
            } else {
                dec_has_qty = n.split(',').any(|x| x == "qty");
                dec_has_frac = n.split(',').any(|x| x == "frac");
                dec_has_weight = n.split(',').any(|x| x == "weight");
                // 契约 v7（2026-10-22）：每笔杠杆 / 部分平仓比例（缺列 ⇒ 恒 NULL）
                dec_has_leverage = n.split(',').any(|x| x == "leverage");
                dec_has_close_frac = n.split(',').any(|x| x == "close_frac");
                dec_has_prio = n.split(',').any(|x| x == "prio");
                dec_has_reduce_only = n.split(',').any(|x| x == "reduce_only");
                // 契约 v8（2026-11-08 / DEF-20261108-03）：腿标签列（缺列 ⇒ 恒 NULL）
                dec_has_leg = n.split(',').any(|x| x == "leg");
                // 契约 v9（2026-11-10 / B5）：价格触发型出场价位（缺列 ⇒ 恒 NULL）
                dec_has_stop_px = n.split(',').any(|x| x == "stop_px");
                dec_has_tp_px = n.split(',').any(|x| x == "tp_px");
                // 契约 v10（2026-11-25）：订单类型 / 限价 / 触发价 / timeInForce
                dec_has_order_type = n.split(',').any(|x| x == "order_type");
                dec_has_limit_px = n.split(',').any(|x| x == "limit_px");
                dec_has_trigger_px = n.split(',').any(|x| x == "trigger_px");
                dec_has_tif = n.split(',').any(|x| x == "tif");
            }
        }

        // time 类型：无 intraday 时 bars 与 decisions 必须一致；有 intraday 时决策须与
        // **intraday** 一致（成交查找的序列；bars 降级为纯数据供给，不与决策 time 比较）
        // ——否则 "决策日 00:00" CAST 会让当天 bar 被误选中，破坏 T+1「决策收盘后、
        // 下一根成交」语义。
        let ty_of = |view: &str| -> Result<String, String> {
            con.query_row(
                // DuckDB DESCRIBE 的类型列叫 column_type（不是 information_schema 的 data_type）
                &format!("SELECT column_type FROM (DESCRIBE {view}) WHERE column_name = 'time'"),
                [],
                |r| r.get::<_, String>(0),
            )
            .map_err(|e| format!("bad_args: 读取 {view}.time 类型失败: {e}"))
        };
        let time_ty = ty_of("bars")?;
        let dec_ty = ty_of("decisions")?;
        let has_intraday = intraday_path.is_some();
        let mut intra_has_raw = false;
        if let Some(ip) = intraday_path {
            con.execute(
                &format!(
                    "CREATE VIEW intraday AS SELECT * FROM read_parquet('{}')",
                    ip.replace('\'', "''")
                ),
                [],
            )
            .map_err(|e| format!("bad_args: 打开 intraday 快照失败 {ip}: {e}"))?;
            let ity = ty_of("intraday")?;
            if ity != dec_ty {
                return Err(format!(
                    "bad_args: time 类型不一致 — decisions={dec_ty}, intraday={ity}（导出快照时请统一 CAST）"
                ));
            }
            intra_has_raw = has_raw_cols(&cols_of("intraday")?);
            // 视图口径一致性（2026-09-29 双视图改造）：日线与分钟两个价格来源必须**同口径** ——
            // 一侧带 raw_* 一侧不带，涨跌停判定就会在"原始价 vs 复权价"之间混算（差 adj_factor 倍的
            // 荒谬涨跌幅）。本项目既定原则：混价失真难发现，宁可显性拒绝。旧快照两侧都无 raw → 不触发。
            if bars_has_raw != intra_has_raw {
                return Err(format!(
                    "bad_args: 日线与分钟快照价格口径不一致 — bars raw 列={}、intraday raw 列={}；\
                     涨跌停判定须两侧同口径（请为分钟快照补齐 raw_*，或两侧都不用双视图 bars）",
                    if bars_has_raw { "有" } else { "无" },
                    if intra_has_raw { "有" } else { "无" },
                ));
            }
        } else if time_ty != dec_ty {
            return Err(format!(
                "bad_args: time 类型不一致 — bars={time_ty}, decisions={dec_ty}（导出快照时请统一 CAST）"
            ));
        }

        // 决策涉及的标的 + 每日收盘（用于 prev_close）
        let mut codes: Vec<String> = {
            let mut st = con
                .prepare("SELECT DISTINCT ts_code FROM decisions ORDER BY ts_code")
                .map_err(|e| format!("bad_args: 读决策标的失败: {e}"))?;
            let it = st
                .query_map([], |r| r.get::<_, String>(0))
                .map_err(|e| format!("bad_args: 读决策标的失败: {e}"))?;
            it.filter_map(|r| r.ok()).collect()
        };
        // A3：并上**挂单标的 / 段初持仓标的**（它们不在决策文件里，见 `open_ex_codes` 的注释）
        for c in extra_codes {
            if !c.is_empty() && !codes.iter().any(|x| x == c) {
                codes.push(c.clone());
            }
        }
        codes.sort_unstable();
        codes.dedup();
        // 🔴 决策为空**不在这里报错**（P6，2026-10-19）：逐日推进时"某天没有新决策、
        //    只有昨天挂的单"是常态；空序列由 `engine::run` 在**合并挂单之后**兜底检查
        //    （那里看得见 `pending_in`，这里看不见）。

        let mut day_close: HashMap<String, Vec<(String, f64)>> = HashMap::new();
        {
            // 涨跌停基准 = **原始价**日收盘（有 raw_close 用它；无 raw 列回退 close —— 旧行为逐位一致）。
            // 行级 COALESCE 是防御：双视图上游 raw_close 恒非 NULL（业务层 JOIN 因子），真出现 NULL 时
            // 宁可用同视图 close 兜底，也不让该日从基准里整根消失。
            let close_expr = if bars_has_raw {
                "COALESCE(raw_close, close)"
            } else {
                "close"
            };
            let in_list: String = if codes.is_empty() {
                // 空集：`IN ('')` 恒不匹配（不用 `IN ()` —— 那是语法错）
                "''".to_string()
            } else {
                codes
                    .iter()
                    .map(|c| format!("'{}'", c.replace('\'', "''")))
                    .collect::<Vec<_>>()
                    .join(",")
            };
            let mut st = con
                .prepare(&format!(
                    "SELECT ts_code, CAST(time AS VARCHAR) t, {close_expr} FROM bars \
                     WHERE ts_code IN ({in_list}) \
                     ORDER BY ts_code, t"
                ))
                .map_err(|e| format!("bad_args: 聚合日收盘失败: {e}"))?;
            let rows = st
                .query_map([], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, f64>(2)?,
                    ))
                })
                .map_err(|e| format!("bad_args: 聚合日收盘失败: {e}"))?;
            for row in rows.flatten() {
                let (code, t, close) = row;
                if t.len() >= 10 {
                    // 同日取最后一根（查询按 time 升序；同键覆盖即"最后一根"）
                    let v = day_close.entry(code).or_default();
                    let d = t[..10].to_string();
                    if v.last().is_some_and(|(ld, _)| *ld == d) {
                        v.last_mut().unwrap().1 = close;
                    } else {
                        v.push((d, close));
                    }
                }
            }
            for v in day_close.values_mut() {
                v.sort_by(|a, b| a.0.cmp(&b.0)); // 防御：确保按日升序（二分前提）
            }
        }

        Ok(Store {
            con,
            day_close,
            codes,
            bars_has_raw,
            intra_has_raw,
            dec_has_qty,
            dec_has_frac,
            dec_has_weight,
            dec_has_leverage,
            dec_has_close_frac,
            dec_has_prio,
            dec_has_reduce_only,
            dec_has_leg,
            dec_has_stop_px,
            dec_has_tp_px,
            dec_has_order_type,
            dec_has_limit_px,
            dec_has_trigger_px,
            dec_has_tif,
            dec_all_cols,
            has_intraday,
        })
    }

    pub fn codes(&self) -> &[String] {
        &self.codes
    }

    /// 决策文件里**实际存在**的「能力列」（`qty`/`frac`/`weight`/`leverage`/`close_frac`/
    /// `reduce_only`/`leg`/`prio`）。
    /// 用途：三域的**消费矩阵**校验（[`check_decision_columns`]，DEF-20261026-08）——
    /// 某个引擎不消费的列出现在决策文件里 ⇒ `bad_args`，而不是"解析层读进来、消费层不碰"
    /// 的**静默丢弃**（那会让仓位按另一个口径算出来，而报告一切正常）。
    pub fn decision_columns(&self) -> Vec<&'static str> {
        let mut v: Vec<&'static str> = Vec::new();
        if self.dec_has_qty {
            v.push("qty");
        }
        if self.dec_has_frac {
            v.push("frac");
        }
        if self.dec_has_weight {
            v.push("weight");
        }
        if self.dec_has_leverage {
            v.push("leverage");
        }
        if self.dec_has_close_frac {
            v.push("close_frac");
        }
        if self.dec_has_reduce_only {
            v.push("reduce_only");
        }
        if self.dec_has_leg {
            v.push("leg");
        }
        if self.dec_has_stop_px {
            v.push("stop_px");
        }
        if self.dec_has_tp_px {
            v.push("tp_px");
        }
        // 契约 v10（2026-11-25）：订单类型与成交价建模 —— 同样进消费矩阵
        // （非加密域出现即 bad_args，避免"读进来却不影响成交价"的装饰列）
        if self.dec_has_order_type {
            v.push("order_type");
        }
        if self.dec_has_limit_px {
            v.push("limit_px");
        }
        if self.dec_has_trigger_px {
            v.push("trigger_px");
        }
        if self.dec_has_tif {
            v.push("tif");
        }
        // ⚠️ `prio` **不返回**：它是排序提示、不是仓位能力列；`engine_fut` 从不读它，
        //    而存量期货 decisions 都带该列 ⇒ 纳入校验会误伤 24 份历史 run
        //    （详见 [`DECISION_FIELD_SPECS`] 后面的说明）。
        v
    }

    /// 决策文件的**完整列清单**（`DESCRIBE decisions` 原样）—— **列白名单**校验用
    /// （[`check_decision_contract_columns`]，DEF-20261026-20）。
    ///
    /// 与 [`Self::decision_columns`] 的分工：那个只报"能力列在不在"（封闭集合），
    /// 这个报**全部**列，用来抓"契约外/装饰列"（开放集合，如 `stop_loss`）。
    pub fn decision_all_columns(&self) -> &[String] {
        &self.dec_all_cols
    }

    /// 决策（非 hold），按**全序**升序输出 —— 全局时序
    ///（原生 time 排序，与候选批量查询同键；同刻卖先买后 = 契约 v2 时序规则）
    ///
    /// ## 🔴 为什么必须有「全序」（DEF-20261108-04 根因，2026-11-08）
    ///
    /// 原写法 `ORDER BY time, ts_code, action DESC` **不是全序**：同一 `(time, ts_code, action)`
    /// 可以有两行 —— 本策略实测 **18 组"反手成对"**（`sig:close`(reduce_only=true, step=0)
    /// 与 `sig:open`(reduce_only=false, step=1) 同一根 bar 同一个 `sell`）。两行的相对次序
    /// **由 DuckDB 的物理扫描顺序决定** ⇒ **文件的行集/列集/内容一变，某些并列对的次序就翻**：
    /// 实测 8/18 组随文件变，铁证 = 2024-11-13 20:00 FETUSDT 那对并列行 ——
    /// 单遍文件里"先开后平"（先开的那条把空头平掉，随后的 close 落在空仓 + reduce_only
    ///   ⇒ **拒单**，少一笔开仓），去 hold 行文件里"先平后开"（两笔都成交）
    ///   ⇒ 此后 19 笔成交 / 1,639 笔手数 / 12 项读数偏移**全是这一笔的权益路径连锁**。
    ///
    /// 修法：在既有优先级（`time` → `ts_code` → `action DESC` 卖先于买）之后补**确定性
    /// 并列键**，全部取自**引擎自己读的能力列**（不碰 `signal`/`step`/`note` 这类"策略自述"
    /// 字段 —— 那会让"有没有这一列"改变执行结果，正是本 bug 的另一副面孔）：
    ///
    /// | 并列键 | 方向 | 依据 |
    /// |:--|:--|:--|
    /// | `reduce_only` | **true 在前** | 「先减后增」是本项目既有的时序纪律（`--target-portfolio` 的净减优先、契约 v2 的卖先买后）；对反手成对行，`true` 那一行就是 `sig:close` |
    /// | `leg` | 升序（NULL 后） | 同一 bar 同标的多腿同时开仓时，腿名固定顺序 ⇒ 归因可复现（契约 v8） |
    /// | `qty`/`frac`/`weight`/`close_frac` | 升序（NULL 后） | 仅用于"其余键全等"的最后兜底；取值本身不参与语义 |
    ///
    /// 缺列的键**不进 ORDER BY**（缺列 ⇒ 恒 NULL/常量，加进去只是噪声）；于是
    /// "删掉 `signal`/`step`/`note` 或插入 hold 行"**不可能**改变执行次序（回归用例
    /// `decision_order_is_total_and_independent_of_file_shape` 钉住这一点）。
    ///
    /// ⚠️ 边界：两条**在所有引擎读取字段上都相同**的决策仍然并列 —— 但那时它们的效果
    /// 可交换（同量同向：谁先谁后的成交/拒单计数与份额完全对称），故读数不敏感。
    pub fn decisions(&self) -> Result<Vec<Decision>, String> {
        let qty_expr = if self.dec_has_qty {
            "qty"
        } else {
            "NULL::BIGINT AS qty"
        };
        let frac_expr = if self.dec_has_frac {
            "frac"
        } else {
            "NULL::DOUBLE AS frac"
        };
        let prio_expr = if self.dec_has_prio {
            "prio"
        } else {
            "NULL::DOUBLE AS prio"
        };
        // 契约 v6（P4，2026-10-19）：目标权重列；缺列 ⇒ 恒 NULL（旧决策文件逐位不变）
        let weight_expr = if self.dec_has_weight {
            "weight"
        } else {
            "NULL::DOUBLE AS weight"
        };
        // 契约 v4（2026-10-03 review C-2）：缺列即恒 FALSE（旧决策文件与 A 股逐位不变）
        let ro_expr = if self.dec_has_reduce_only {
            "COALESCE(reduce_only, FALSE) AS reduce_only"
        } else {
            "FALSE AS reduce_only"
        };
        // 契约 v7（2026-10-22 / DEF-20261022-03）：每笔杠杆 / 部分平仓比例；
        // 缺列 ⇒ 恒 NULL（旧决策文件逐字段不变 —— 引擎回落全局杠杆 / 全平）
        let lev_expr = if self.dec_has_leverage {
            "leverage"
        } else {
            "NULL::DOUBLE AS leverage"
        };
        let cf_expr = if self.dec_has_close_frac {
            "close_frac"
        } else {
            "NULL::DOUBLE AS close_frac"
        };
        // 契约 v8（2026-11-08 / DEF-20261108-03）：腿标签；缺列 ⇒ 恒 NULL
        //（既有决策文件**逐字段不变** —— 引擎据此判定"本 run 不启用腿账本"）
        let leg_expr = if self.dec_has_leg {
            "leg"
        } else {
            "NULL::VARCHAR AS leg"
        };
        // 契约 v9（2026-11-10 / B5）：价格触发型出场价位；缺列 ⇒ 恒 NULL
        //（既有决策文件逐字节不变 —— 引擎据此判定"本 run 不挂价位"）
        let stop_expr = if self.dec_has_stop_px {
            "stop_px"
        } else {
            "NULL::DOUBLE AS stop_px"
        };
        let tp_expr = if self.dec_has_tp_px {
            "tp_px"
        } else {
            "NULL::DOUBLE AS tp_px"
        };
        // 契约 v10（2026-11-25）：订单类型 / 限价 / 触发价 / timeInForce；缺列 ⇒ 恒 NULL
        //（既有决策文件逐字节不变 —— 引擎据此判定"全部按市价单跑"）
        let ot_expr = if self.dec_has_order_type {
            "order_type"
        } else {
            "NULL::VARCHAR AS order_type"
        };
        let lp_expr = if self.dec_has_limit_px {
            "limit_px"
        } else {
            "NULL::DOUBLE AS limit_px"
        };
        let trg_expr = if self.dec_has_trigger_px {
            "trigger_px"
        } else {
            "NULL::DOUBLE AS trigger_px"
        };
        let tif_expr = if self.dec_has_tif {
            "tif"
        } else {
            "NULL::VARCHAR AS tif"
        };
        // ---------- 全序的并列键（见上面「为什么必须有全序」）----------
        // 只列**文件里真的有**的列：缺列时它恒为常量，进 ORDER BY 只会让 SQL 变噪声，
        // 而"有没有这一列"绝不允许改变执行次序（那正是本 bug 的形态）。
        let mut tie = String::new();
        if self.dec_has_reduce_only {
            // `reduce_only` 为 NULL 视同 false（与 SELECT 里的 COALESCE 同口径）
            tie.push_str(", COALESCE(reduce_only, FALSE) DESC");
        }
        if self.dec_has_leg {
            tie.push_str(", leg NULLS LAST");
        }
        for (has, key) in [
            (self.dec_has_qty, "qty"),
            (self.dec_has_frac, "frac"),
            (self.dec_has_weight, "weight"),
            (self.dec_has_close_frac, "close_frac"),
        ] {
            if has {
                tie.push_str(&format!(", {key} NULLS LAST"));
            }
        }
        let mut st = self
            .con
            .prepare(&format!(
                "SELECT ts_code, CAST(time AS VARCHAR), action, {qty_expr}, {frac_expr}, \
                 {weight_expr}, {prio_expr}, {ro_expr}, {lev_expr}, {cf_expr}, {leg_expr}, \
                 {stop_expr}, {tp_expr}, \
                 {ot_expr}, {lp_expr}, {trg_expr}, {tif_expr} \
                 FROM decisions \
                 WHERE action IN ('buy','sell') \
                 ORDER BY time, ts_code, action DESC{tie}"
            ))
            .map_err(|e| format!("bad_args: 读决策失败: {e}"))?;
        let rows = st
            .query_map([], |r| {
                Ok(Decision {
                    ts_code: r.get(0)?,
                    time: r.get(1)?,
                    action: r.get(2)?,
                    qty: r.get(3)?,
                    frac: r.get(4)?,
                    weight: r.get(5)?,
                    prio: r.get(6)?,
                    reduce_only: r.get(7)?,
                    leverage: r.get(8)?,
                    close_frac: r.get(9)?,
                    leg: r.get(10)?,
                    stop_px: r.get(11)?,
                    tp_px: r.get(12)?,
                    order_type: r.get(13)?,
                    limit_px: r.get(14)?,
                    trigger_px: r.get(15)?,
                    tif: r.get(16)?,
                    orig_time: None,
                })
            })
            .map_err(|e| format!("bad_args: 读决策失败: {e}"))?;
        Ok(rows.flatten().collect())
    }

    /// **一次载入**决策涉及标的的全部 bar 到内存（替换 range-join 批量方案：
    /// join + QUALIFY 的中间结果在 1min 上会爆炸到 GB 级 —— 实测 9.5 GB）。
    /// 内存查找（partition_point 二分）反而快且可预测。
    /// 超过 `limit_rows` 明确拒绝：分钟频配合 `load_intraday_inmem`（窗口化小快照）。
    pub fn load_bars_inmem(
        &self,
        limit_rows: u64,
        extra_codes: &[String],
    ) -> Result<HashMap<String, Vec<Bar>>, String> {
        self.load_view_inmem("bars", limit_rows, extra_codes)
    }

    /// **日线 bars 的默认载入**（P5，2026-10-19）：阀值只有这一个来源。
    ///
    /// 之前三个引擎各自写 `load_bars_inmem(15_000_000, &[])` —— 同一个内存阀散落三处，
    /// 改一处忘两处就是"某域悄悄换了阀值"。现在统一走这里（挂单标的由调用方另传）。
    ///
    /// DEF-20261025-02：**值**可由 [`bar_rows_limit`] 覆盖（`ADATA_BAR_ROWS_LIMIT`）。
    /// 不设环境变量 ⇒ 常量 [`BAR_ROWS_LIMIT`] ⇒ 与引入覆盖口之前**逐位相同**；
    /// 非法值在这里原样上抛（`bad_args:` ⇒ rc=2），不静默回落。
    pub fn load_bars_default(
        &self,
        extra_codes: &[String],
    ) -> Result<HashMap<String, Vec<Bar>>, String> {
        let lim = bar_rows_limit()?;
        self.load_bars_inmem(lim.limit, extra_codes)
    }

    /// 分钟成交快照装载（--bars-intraday 双快照模式）：快照本身已按决策日期窗
    /// 窗口化导出（行数 = 决策窗并集），同样受 `limit_rows` 内存阀保护。
    pub fn load_intraday_inmem(
        &self,
        limit_rows: u64,
        extra_codes: &[String],
    ) -> Result<HashMap<String, Vec<Bar>>, String> {
        if !self.has_intraday {
            return Err("bad_args: 未挂载 intraday 快照（--bars-intraday）".into());
        }
        self.load_view_inmem("intraday", limit_rows, extra_codes)
    }

    fn load_view_inmem(
        &self,
        view: &str,
        limit_rows: u64,
        extra_codes: &[String],
    ) -> Result<HashMap<String, Vec<Bar>>, String> {
        // extra_codes = 挂单涉及的标的（P6 逐日推进，2026-10-19）：决策文件只有
        // "今天的新决策"，昨天挂的单不在里面；不并进来 ⇒ 挂单标的没有 bar 可撮合
        // ⇒ 逐日推进 0 成交（实测踩过）。
        let extra_sel = if extra_codes.is_empty() {
            String::new()
        } else {
            format!(
                " OR ts_code IN ({})",
                extra_codes
                    .iter()
                    .map(|c| format!("'{}'", c.replace('\'', "''")))
                    .collect::<Vec<_>>()
                    .join(",")
            )
        };
        let where_codes =
            format!("(ts_code IN (SELECT DISTINCT ts_code FROM decisions){extra_sel})");
        let n: i64 = self
            .con
            .query_row(
                &format!("SELECT count(*) FROM {view} WHERE {where_codes}"),
                [],
                |r| r.get(0),
            )
            .map_err(|e| format!("bad_args: 统计 bar 行数失败: {e}"))?;
        if (n as u64) > limit_rows {
            return Err(format!(
                "rejected: 决策涉及 {n} 行 bar 超过内存上限 {limit_rows}（请缩小区间/池，或对分钟频改用窗口化快照）"
            ));
        }
        // 取价列：视图带齐备 raw_* 四列则一并读入（**原始价** = 撮合视图），否则占位 NULL
        //（Bar 四字段全 None → 下游 exec_*() 回退信号价 = 旧行为逐位一致）
        let raw_cols = if self.view_has_raw(view) {
            "raw_open, raw_high, raw_low, raw_close"
        } else {
            "NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE"
        };
        let mut st = self
            .con
            .prepare(&format!(
                "SELECT ts_code, CAST(time AS VARCHAR), open, high, low, close, {raw_cols}, vol \
                     FROM {view} WHERE {where_codes} \
                     ORDER BY ts_code, time"
            ))
            .map_err(|e| format!("bad_args: 载入 bar 失败: {e}"))?;
        let rows = st
            .query_map([], |r| {
                let time: String = r.get(1)?;
                Ok((
                    r.get::<_, String>(0)?,
                    Bar {
                        date: time[..10.min(time.len())].to_string(),
                        time,
                        open: r.get(2)?,
                        high: r.get(3)?,
                        low: r.get(4)?,
                        close: r.get(5)?,
                        raw_open: r.get(6)?,
                        raw_high: r.get(7)?,
                        raw_low: r.get(8)?,
                        raw_close: r.get(9)?,
                        vol: r.get(10)?,
                    },
                ))
            })
            .map_err(|e| format!("bad_args: 载入 bar 失败: {e}"))?;
        let mut out: HashMap<String, Vec<Bar>> = HashMap::new();
        for (code, bar) in rows.flatten() {
            out.entry(code).or_default().push(bar);
        }
        Ok(out)
    }

    /// 某视图是否带齐备 raw_* 四列（双视图 lake2）—— 决定取价走原始价还是回退信号价
    fn view_has_raw(&self, view: &str) -> bool {
        if view == "intraday" {
            self.intra_has_raw
        } else {
            self.bars_has_raw
        }
    }

    /// 成交 bar 当日的前一交易日收盘（涨跌停判定基准；口径对齐 sim_train prev_close）。
    /// **原始价**（day_close 存的就是原始价收盘；bars 无 raw 列时 = 信号价，旧行为）。
    /// 每标的分桶 + 二分 —— 决策多（如试跑 800 笔）× 全表线性扫描曾是 500s 级热点（2026-09-24 实测）。
    pub fn prev_day_close(&self, code: &str, date: &str) -> Option<f64> {
        let v = self.day_close.get(code)?;
        let i = v.partition_point(|(d, _)| d.as_str() < date);
        if i == 0 { None } else { Some(v[i - 1].1) }
    }

    /// 权益曲线横轴：bars 覆盖的全部交易日（升序；日级采样 —— 1min 全量的逐 bar 曲线不现实，方案 §7）
    pub fn trading_days(&self) -> Result<Vec<String>, String> {
        let mut st = self
            .con
            .prepare("SELECT DISTINCT substr(CAST(time AS VARCHAR),1,10) d FROM bars ORDER BY d")
            .map_err(|e| format!("bad_args: 读交易日失败: {e}"))?;
        let rows = st
            .query_map([], |r| r.get::<_, String>(0))
            .map_err(|e| format!("bad_args: 读交易日失败: {e}"))?;
        Ok(rows.flatten().collect())
    }

    /// 指定标的在 `date` **当日或之前最近一根** bar 的收盘（mark-to-last），
    /// 返回 `(收盘价, 是否为沿用往日)`；该标的在该日之前完全无 bar 时返回 None。
    /// 当日有 bar 时 `carried=false`，即旧的精确匹配语义（`day_close_of` 已由本方法取代，
    /// 2026-10-01 删除以消除 dead_code —— 权益 mark 必须能处理"当日无 bar"）。
    ///
    /// 2026-10-01（全项目 review 修复）：`day_close_of` 精确匹配当日，持仓标的当日无 bar
    /// （停牌 / 数据缺口 / 退市整理）时该只**整只不计入持仓市值** → 当天权益只剩现金 →
    /// 实测单只缺一根即造出 `max_drawdown=0.95`、`annualized=1478` 的假暴跌（真实应≈0）。
    /// 权益是 mark-to-market：停牌期间应按**最后可得收盘**估值（与券商/行业一致）。
    /// **原始价**（同 day_close；bars 无 raw 列时 = 信号价）。
    pub fn day_close_carry(&self, code: &str, date: &str) -> Option<(f64, bool)> {
        let v = self.day_close.get(code)?;
        let i = v.partition_point(|(d, _)| d.as_str() <= date);
        if i == 0 {
            None
        } else {
            Some((v[i - 1].1, v[i - 1].0 != date))
        }
    }
}

// ---------------------------------------------------------------------------
// 双视图（信号/撮合分离，2026-09-29）验收测试：raw_* 列的识别与取价回退
// ---------------------------------------------------------------------------
#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    static SEQ: AtomicU32 = AtomicU32::new(0);

    const DEC_COLS: &str = "ts_code, time, action";

    /// 双视图 bars 列（8 必需 + raw 四列 + adj_factor —— 额外列必须放行）
    const DUAL_COLS: &str = "ts_code, time, open, high, low, close, \
                             raw_open, raw_high, raw_low, raw_close, adj_factor, vol, amount";

    /// 每测试独立临时目录（并发跑时 remove_dir_all 不会删掉别人的 fixture）
    fn tmpdir(tag: &str) -> std::path::PathBuf {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir =
            std::env::temp_dir().join(format!("strategy_rs_in_{tag}_{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    /// 写 parquet fixture（列名串 + 行字面量），返回路径
    fn write_pq(dir: &std::path::Path, name: &str, cols: &str, rows: &[&str]) -> String {
        let path = dir.join(name).to_string_lossy().to_string();
        let body = rows
            .iter()
            .map(|r| format!("({r})"))
            .collect::<Vec<_>>()
            .join(",");
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {body}) AS v({cols})) TO '{}' (FORMAT PARQUET)",
                path.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        path
    }

    /// 四列齐备 → 原始价读入；exec_* 取原始价，prev_close/日收盘基准也是原始价
    #[test]
    fn full_raw_columns_loaded_and_exec_uses_raw() {
        let dir = tmpdir("dual");
        // 后复权 = 原始价 × 8（adj_factor 列一并给出，证明额外列放行）
        let bars = write_pq(
            &dir,
            "b.parquet",
            DUAL_COLS,
            &[
                "'000001.SZ','2024-01-02',80.0,84.0,79.2,84.0,10.0,10.5,9.9,10.5,8.0,1000.0,10000.0",
                "'000001.SZ','2024-01-03',88.0,90.4,87.2,89.6,11.0,11.3,10.9,11.2,8.0,1000.0,11000.0",
            ],
        );
        let dec = write_pq(
            &dir,
            "d.parquet",
            DEC_COLS,
            &["'000001.SZ','2024-01-02','buy'"],
        );
        let store = Store::open_ex(&bars, &dec, None).expect("open（额外列 adj_factor 须放行）");
        let m = store.load_bars_inmem(1000, &[]).unwrap();
        let b = &m["000001.SZ"][0];
        // 信号视图字段保持后复权值（引擎不拿它做绝对量）
        assert_eq!(b.open, 80.0);
        assert_eq!(b.close, 84.0);
        // 撮合视图：四列齐备 → 全部 Some；exec_* 取原始价
        assert_eq!(b.raw_open, Some(10.0));
        assert_eq!(b.raw_high, Some(10.5));
        assert_eq!(b.raw_low, Some(9.9));
        assert_eq!(b.raw_close, Some(10.5));
        assert_eq!(b.exec_open(), 10.0);
        assert_eq!(b.exec_close(), 10.5);
        // prev_close 基准 / 权益 mark 同为原始价
        assert_eq!(
            store
                .day_close_carry("000001.SZ", "2024-01-02")
                .map(|(c, _)| c),
            Some(10.5)
        );
        assert_eq!(store.prev_day_close("000001.SZ", "2024-01-03"), Some(10.5));
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 部分 raw 列（只有 raw_close，模拟旧 lake 路径的 close_raw 变体）
    /// → **显性拒绝**（2026-10-01 全项目 review #36 改了契约）。
    ///
    /// 原断言是「四列一律不填 + 回退信号价 = 旧行为」—— 而那条"旧行为"正是 #36 指出的缺陷：
    /// 残缺 raw 列被静默当成「无原始价」，随后以**后复权**信号价撮合，成交价/手数/资金
    /// 全按 adj_factor 失真且 rc=0 无提示。现按项目「混价宁可显性拒绝」原则改为 bad_args，
    /// 文案指向 bars="lake" 重装或显式去掉 raw_* 列。
    #[test]
    fn partial_raw_columns_are_rejected() {
        let dir = tmpdir("partial");
        let bars = write_pq(
            &dir,
            "b.parquet",
            "ts_code, time, open, high, low, close, raw_close, vol, amount",
            &["'000001.SZ','2024-01-02',80.0,84.0,79.2,84.0,10.5,1000.0,10000.0"],
        );
        let dec = write_pq(
            &dir,
            "d.parquet",
            DEC_COLS,
            &["'000001.SZ','2024-01-02','buy'"],
        );
        // Store 没实现 Debug → 不能用 expect_err，改用 match
        let err = match Store::open_ex(&bars, &dec, None) {
            Ok(_) => panic!("残缺 raw 列须拒绝，却成功打开了 Store"),
            Err(e) => e,
        };
        assert!(
            err.contains("raw_* 列**残缺**"),
            "错误文案应指出 raw 列残缺，实际: {err}"
        );
    }

    /// 四列齐备 → 正常双视图（与上一条对照，锁住"齐备才放行"的边界）。
    #[test]
    fn complete_raw_columns_are_accepted() {
        let dir = tmpdir("complete");
        let bars = write_pq(
            &dir,
            "b.parquet",
            "ts_code, time, open, high, low, close, raw_open, raw_high, raw_low, raw_close, vol, amount",
            &["'000001.SZ','2024-01-02',80.0,84.0,79.2,84.0,10.0,10.5,9.9,10.5,1000.0,10000.0"],
        );
        let dec = write_pq(
            &dir,
            "d.parquet",
            DEC_COLS,
            &["'000001.SZ','2024-01-02','buy'"],
        );
        let store = Store::open_ex(&bars, &dec, None).expect("四列齐备应放行");
        let m = store.load_bars_inmem(1000, &[]).unwrap();
        let b = &m["000001.SZ"][0];
        assert_eq!(b.exec_open(), 10.0, "exec 取原始价");
        assert_eq!(b.exec_close(), 10.5, "exec 取原始价");
        assert_eq!(
            store
                .day_close_carry("000001.SZ", "2024-01-02")
                .map(|(c, _)| c),
            Some(10.5)
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 双快照口径混用（日线有 raw_*、分钟没有）→ 显性拒绝；两侧同口径则放行
    #[test]
    fn mixed_view_dual_snapshot_rejected() {
        let rows_bars = [
            "'000001.SZ','2024-01-02',80.0,84.0,79.2,84.0,10.0,10.5,9.9,10.5,8.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',88.0,90.4,87.2,89.6,11.0,11.3,10.9,11.2,8.0,1000.0,11000.0",
        ];
        let rows_intra_plain = [
            "'000001.SZ','2024-01-02 15:00:00',80.0,84.0,79.2,84.0,100.0,8400.0",
            "'000001.SZ','2024-01-03 09:35:00',88.0,88.8,87.6,88.0,100.0,8800.0",
        ];
        let rows_intra_raw = [
            "'000001.SZ','2024-01-02 15:00:00',80.0,84.0,79.2,84.0,10.0,10.5,9.9,10.5,8.0,100.0,8400.0",
            "'000001.SZ','2024-01-03 09:35:00',88.0,88.8,87.6,88.0,11.0,11.1,10.95,11.0,8.0,100.0,8800.0",
        ];
        let rows_dec = ["'000001.SZ','2024-01-02 15:00:00','buy'"];

        let dir = tmpdir("mixed");
        let bars = write_pq(&dir, "b.parquet", DUAL_COLS, &rows_bars);
        let intra = write_pq(
            &dir,
            "i.parquet",
            "ts_code, time, open, high, low, close, vol, amount",
            &rows_intra_plain,
        );
        let dec = write_pq(&dir, "d.parquet", DEC_COLS, &rows_dec);
        let e = match Store::open_ex(&bars, &dec, Some(&intra)) {
            Ok(_) => panic!("日线有 raw / 分钟无 raw 应显性拒绝，但打开成功了"),
            Err(e) => e,
        };
        assert!(
            e.contains("口径不一致"),
            "日线有 raw / 分钟无 raw 应显性拒绝（防涨跌停混算）: {e}"
        );
        let _ = std::fs::remove_dir_all(&dir);

        // 两侧同口径（都有 raw_*）→ 正常打开
        let dir2 = tmpdir("mixed_ok");
        let bars2 = write_pq(&dir2, "b.parquet", DUAL_COLS, &rows_bars);
        let intra2 = write_pq(&dir2, "i.parquet", DUAL_COLS, &rows_intra_raw);
        let dec2 = write_pq(&dir2, "d.parquet", DEC_COLS, &rows_dec);
        assert!(
            Store::open_ex(&bars2, &dec2, Some(&intra2)).is_ok(),
            "两侧同口径应放行"
        );
        let _ = std::fs::remove_dir_all(&dir2);
    }

    // ------------------------------------------------------------------
    // bars 内存阀覆盖口（DEF-20261025-02，2026-10-25）
    //
    // ⚠️ 这一层**只测纯函数** `parse_bar_rows_limit`（不碰环境变量）：edition 2024 下
    // `std::env::set_var` 是 unsafe 且进程级共享，cargo 测试并行跑时会把环境泄漏给
    // 别的用例（本文件的 `load_bars_inmem` 用例正受此影响）。**环境→阀**那条链的
    // 证据在 `apps/strategy/tests/test_bars_rows_limit.py`（真起 strategy.exe、真设
    // 环境变量、看 `data.bars_rows` 与 `rejected` 文案）—— 两层合起来才闭环。
    // ------------------------------------------------------------------

    /// 未设置 ⇒ **常量缺省**，且 source=default（"这一轮没放宽"可判）
    #[test]
    fn bar_rows_limit_default_when_unset() {
        let lim = parse_bar_rows_limit(None).expect("未设置必须成功");
        assert_eq!(lim.limit, BAR_ROWS_LIMIT);
        assert_eq!(
            lim.limit, 15_000_000,
            "缺省值就是 15_000_000（不许顺手调大）"
        );
        assert_eq!(lim.source, BarRowsSource::Default);
        assert_eq!(lim.env_raw, None);
        // 留痕块：缺省也要有 source=default（否则事后分辨不出"没设"与"设成 15M"）
        let j = lim.to_json();
        assert_eq!(j["limit"], 15_000_000);
        assert_eq!(j["source"], "default");
        assert_eq!(j["env_raw"], serde_json::Value::Null);
        assert_eq!(j["env"], BAR_ROWS_LIMIT_ENV);
    }

    /// 合法覆盖 ⇒ source=env + 原始串留痕（含首尾空白被 trim 的写法）
    #[test]
    fn bar_rows_limit_accepts_valid_env() {
        let lim = parse_bar_rows_limit(Some("70000000")).expect("正整数字符串必须成功");
        assert_eq!(lim.limit, 70_000_000);
        assert_eq!(lim.source, BarRowsSource::Env);
        assert_eq!(lim.env_raw.as_deref(), Some("70000000"));
        assert_eq!(lim.to_json()["source"], "env");
        // 首尾空白放行（shell 里 `VAR=" 70000000 "` 的常见误写，语义明确）
        assert_eq!(
            parse_bar_rows_limit(Some(" 70000000 ")).unwrap().limit,
            70_000_000
        );
        // 1 与硬上限本身都合法（边界闭区间）；**比缺省更严**也合法（收紧不受限）
        assert_eq!(parse_bar_rows_limit(Some("1")).unwrap().limit, 1);
        assert_eq!(
            parse_bar_rows_limit(Some(&BAR_ROWS_LIMIT_MAX.to_string()))
                .unwrap()
                .limit,
            BAR_ROWS_LIMIT_MAX
        );
        // 与缺省同值：值相同但**来源不同**（"显式指定过"这件事必须留痕）
        let eq = parse_bar_rows_limit(Some("15000000")).unwrap();
        assert_eq!(eq.limit, BAR_ROWS_LIMIT);
        assert_eq!(eq.source, BarRowsSource::Env);
    }

    /// 非法值一律 fail-closed 报 bad_args（**不静默回落缺省**）—— 逐条点名的红判据
    #[test]
    fn bar_rows_limit_rejects_every_bad_value() {
        // (原始串, 错误文案里必须出现的片段) —— 片段是"为什么被拒"，不是随便的前缀
        let cases: [(&str, &str); 9] = [
            ("0", "0 无意义"),
            ("-1", "是负数"),
            ("-70000000", "是负数"),
            ("abc", "不是十进制正整数"),
            ("70M", "不是十进制正整数"),       // 单位后缀
            ("7_000_000", "不是十进制正整数"), // 下划线分隔
            ("+70000000", "不是十进制正整数"), // 带符号
            ("70000.5", "不是十进制正整数"),   // 小数
            ("", "为空"),
        ];
        for (raw, needle) in cases {
            let e = match parse_bar_rows_limit(Some(raw)) {
                Ok(v) => panic!("{raw:?} 必须被拒，却解析成 {:?}", v),
                Err(e) => e,
            };
            assert!(
                e.starts_with("bad_args:"),
                "{raw:?} 的错误须以 bad_args: 开头，实际: {e}"
            );
            assert!(
                e.contains(needle),
                "{raw:?} 的文案须含 {needle:?}（说清为什么被拒），实际: {e}"
            );
            // 必须点名环境变量：否则用户不知道是哪个变量在拦他
            assert!(
                e.contains(BAR_ROWS_LIMIT_ENV),
                "{raw:?} 的文案须点名变量名，实际: {e}"
            );
        }
        // 纯空白 = 空值同款（不是"未设置"）
        assert!(
            parse_bar_rows_limit(Some("   ")).is_err(),
            "纯空白须按空值拒"
        );
        // 超硬上限：文案必须点名"硬上限"与那个数（不静默夹到上限）
        let e = parse_bar_rows_limit(Some("100000001")).expect_err("超硬上限必须被拒");
        assert!(
            e.contains(&BAR_ROWS_LIMIT_MAX.to_string()),
            "须点名硬上限值: {e}"
        );
        assert!(e.contains("硬上限"), "须说明是硬上限: {e}");
        // u64 溢出（32 位数字）—— 不能被当成 0 或静默截断
        let e = parse_bar_rows_limit(Some("99999999999999999999999999999999999999"))
            .expect_err("溢出 u64 必须被拒");
        assert!(e.starts_with("bad_args:"), "溢出也要 bad_args，实际: {e}");
    }

    /// `Bar` 的**布局钉子**：`BAR_ROWS_LIMIT_MAX` 的换算是按 160 B/行 算出来的 ——
    /// 谁给 `Bar` 加字段/换类型，这条先红，逼他重算上限（否则"上限"就成了编的数）。
    #[test]
    fn bar_layout_is_pinned() {
        use std::mem::size_of;
        assert_eq!(size_of::<String>(), 24, "String 布局变了，换算要重做");
        assert_eq!(
            size_of::<Option<f64>>(),
            16,
            "Option<f64> 布局变了，换算要重做"
        );
        assert_eq!(
            size_of::<Bar>(),
            160,
            "Bar 布局变了 ⇒ BAR_ROWS_LIMIT_MAX 的 250 B/行 换算失效，请重算并改注释"
        );
        // 2 个 String 的堆分配（10 字节内容按 16~32 B 取整）⇒ 计入后约 200~280 B/行
        assert_eq!(BAR_ROWS_LIMIT_MAX, 100_000_000);
        assert_eq!(BAR_ROWS_LIMIT_ENV, "ADATA_BAR_ROWS_LIMIT");
    }

    /// **DEF-20261026-08 判据（穷举：列 × 三域）**：决策能力列的消费矩阵逐格断言 ——
    /// 支持 ⇒ 放行；不支持 ⇒ `bad_args`（文案点名**域 + 列 + 替代写法**），**不允许第三种结果**。
    ///
    /// 修前（2026-10-26 实测）：期货引擎全文 0 次 `weight`（`FutDecision` 5 字段），
    /// 解析层读进来、消费层不碰 ⇒ **静默丢弃**，仓位按 qty/frac 另算、报告一切正常。
    ///
    /// **能变红**：把 `DECISION_FIELD_SPECS` 里任意一格改错（例如把 `weight` 的 `fut`
    /// 改成 `true`）⇒ 该格立刻红。
    #[test]
    fn decision_field_matrix_is_enforced_per_domain() {
        let domains = [
            DecisionDomain::AShare,
            DecisionDomain::Crypto,
            DecisionDomain::Fut,
        ];
        // 前提：矩阵覆盖全部**仓位/方向能力列**（`Store::decision_columns` 可能产出的全集；
        // `prio` 故意不在其中 —— 见矩阵后的说明）
        let cols: Vec<&str> = DECISION_FIELD_SPECS.iter().map(|s| s.column).collect();
        for need in [
            "qty",
            "frac",
            "weight",
            "leverage",
            "close_frac",
            "reduce_only",
        ] {
            assert!(
                cols.contains(&need),
                "消费矩阵漏了能力列 {need}（引擎读了却不声明 ⇒ 又回到静默丢弃）"
            );
        }
        let mut cells = 0usize;
        for s in DECISION_FIELD_SPECS {
            for d in domains {
                let supported = match d {
                    DecisionDomain::AShare => s.ashare,
                    DecisionDomain::Crypto => s.crypto,
                    DecisionDomain::Fut => s.fut,
                };
                // 不给替代写法就意味着"本域支持"（否则拒单文案没法指导调用侧）
                if !supported {
                    assert!(
                        !s.hint.is_empty(),
                        "{} 在 {:?} 不支持却没写替代写法（文案错了等于没拒）",
                        s.column,
                        d
                    );
                }
                let got = check_decision_columns(d, &[s.column]);
                if supported {
                    assert!(
                        got.is_ok(),
                        "{} 在 {:?} 应当放行，却拒了：{}",
                        s.column,
                        d,
                        got.expect_err("is_ok")
                    );
                } else {
                    let e = got.expect_err("不支持 ⇒ 必须 bad_args（静默丢弃 = 假读数）");
                    assert!(e.starts_with("bad_args:"), "{e}");
                    assert!(e.contains(s.column), "文案没点名列 {}：{e}", s.column);
                    assert!(e.contains(d.as_str()), "文案没点名域（{:?}）：{e}", d);
                    assert!(e.contains(s.hint), "文案没给替代写法（{}）：{e}", s.column);
                }
                cells += 1;
            }
        }
        assert_eq!(cells, DECISION_FIELD_SPECS.len() * 3);
        // 正例：没有任何列 ⇒ 恒放行（防"一刀切拒绝所有决策文件"）
        for d in domains {
            assert!(check_decision_columns(d, &[]).is_ok(), "{d:?} 空列集应放行");
        }
        // 未知列名一律忽略（由各引擎的必需列校验负责，这里不越权）
        assert!(check_decision_columns(DecisionDomain::Fut, &["signal", "note"]).is_ok());
    }

    /// **DEF-20261026-08 判据（结构侧）**：`Store::decision_columns()` 里的每个字面量
    /// 都必须登记在 `DECISION_FIELD_SPECS` —— 否则"引擎读了、矩阵没声明"= 又一条静默丢弃。
    ///
    /// **能变红**：给 `Decision` 加一个能力列并在 `decision_columns()` 里 push 它、
    /// 却不往矩阵加条目 ⇒ 立刻红。
    #[test]
    fn decision_columns_accessor_is_fully_declared_in_matrix() {
        let src = include_str!("input.rs");
        let start = src
            .find("pub fn decision_columns(")
            .expect("找不到 decision_columns");
        let rest = &src[start..];
        let end = rest
            .find("\n    }\n")
            .expect("decision_columns 之后没有收尾");
        let body = &rest[..end];
        let mut found: Vec<String> = Vec::new();
        for line in body.lines() {
            if let Some(rest) = line.trim().strip_prefix("v.push(\"") {
                if let Some(name) = rest.split('"').next() {
                    found.push(name.to_string());
                }
            }
        }
        assert!(
            found.len() >= 6,
            "只扫到 {} 个能力列（decision_columns 结构变了？）",
            found.len()
        );
        let declared: Vec<&str> = DECISION_FIELD_SPECS.iter().map(|s| s.column).collect();
        let missing: Vec<&String> = found
            .iter()
            .filter(|c| !declared.contains(&c.as_str()))
            .collect();
        assert!(
            missing.is_empty(),
            "decision_columns() 里这些列没在 DECISION_FIELD_SPECS 声明（矩阵不完整 ⇒ 静默丢弃）：{missing:?}"
        );
    }

    /// **DEF-20261026-08 判据（结构性对拍：矩阵 vs 引擎源码）**：
    /// 矩阵说「某域消费某列」，该域的引擎源码里就必须真的对该列取值（`.列名`）；
    /// 说不消费 ⇒ 源码里不许出现。
    ///
    /// 为什么需要（第一版教训，**实测**）：只对着矩阵自己断言"表说支持 ⇒ 放行"是**自指**的
    /// —— 把 `weight` 的 `fut` 改成 `true`，`decision_field_matrix_is_enforced_per_domain`
    /// 照样全绿（实测 rc=0）。这一条把真相来源换成**引擎源码**（独立证据）。
    ///
    /// **能变红**：把 `weight` 的 `fut` 改成 `true`（`engine_fut.rs` 里 `.weight` 出现 0 次）
    /// ⇒ 立刻红；或给 `engine_fut` 加了 `.leverage` 却没改矩阵 ⇒ 同样红。
    #[test]
    fn decision_matrix_matches_engine_source_usage() {
        let srcs: [(DecisionDomain, &str); 3] = [
            (DecisionDomain::AShare, include_str!("engine.rs")),
            (DecisionDomain::Crypto, include_str!("engine_crypto.rs")),
            (DecisionDomain::Fut, include_str!("engine_fut.rs")),
        ];
        let mut cells = 0usize;
        for s in DECISION_FIELD_SPECS {
            for (d, src) in srcs {
                let claimed = match d {
                    DecisionDomain::AShare => s.ashare,
                    DecisionDomain::Crypto => s.crypto,
                    DecisionDomain::Fut => s.fut,
                };
                // 引擎读决策列的统一写法 = `.列名`（`d.weight` / `decisions[..].weight`）
                let used = src.contains(&format!(".{}", s.column));
                assert_eq!(
                    claimed, used,
                    "消费矩阵与引擎源码不一致：`{}` 在 {:?} 表说 {}，而源码里 `.{{col}}` 出现={}",
                    s.column, d, claimed, used
                );
                cells += 1;
            }
        }
        assert_eq!(cells, DECISION_FIELD_SPECS.len() * 3);
    }

    /// **DEF-20261026-20 判据（列白名单，纯函数）**：
    /// 契约 14 列 ⇒ 放行；`c<三位数字>_*` 诊断列 ⇒ 放行；其余 ⇒ `bad_args` **点名**。
    ///
    /// **能变红**：从 `DECISION_CONTRACT_COLUMNS` 里删一列 ⇒ "14 列全集应放行" 立刻红；
    /// 把 `is_diagnostic_decision_column` 写成恒 false ⇒ 诊断列用例红。
    ///
    /// ⚠️ 计数钉子（2026-11-08 由 13 → 14，随契约 v8 `leg` 同步）：
    /// 这个数**必须与 Python `契约校验.py::DECISION_COLUMNS` 同步**，改一处这里就红。
    #[test]
    fn decision_contract_allowlist_rejects_unknown_and_allows_diagnostics() {
        let all: Vec<String> = DECISION_CONTRACT_COLUMNS
            .iter()
            .map(|s| s.to_string())
            .collect();
        assert_eq!(
            all.len(),
            20,
            "契约列数变了（Python 侧 契约校验.py::DECISION_COLUMNS 也是 20），同步改两边"
        );
        assert!(
            check_decision_contract_columns(&all).is_ok(),
            "20 列全集必须放行"
        );

        // 诊断列家族放行（存量 sweep 产物就带这种列）
        for d in ["c000_hold_days", "c001_hold_days", "c999_x"] {
            assert!(
                check_decision_contract_columns(&[d.to_string()]).is_ok(),
                "{d} 是诊断列，必须放行"
            );
        }
        // 但"像风控字段"的名字一律不许走诊断豁免
        for bad in [
            "stop_loss",
            "take_profit",
            "sl",
            "tp",
            "stop",
            "c12_x",
            "c1234_x",
        ] {
            let e = check_decision_contract_columns(&[bad.to_string()])
                .expect_err(&format!("{bad} 不是契约列也不是诊断列 ⇒ 必须拒"));
            assert!(e.starts_with("bad_args:"), "{e}");
            assert!(e.contains(bad), "{bad}: 文案必须点名该列：{e}");
            assert!(
                e.contains("stop_px") && e.contains("order_type"),
                "{bad}: 文案必须说清止损该写在哪（契约价位列/订单列）：{e}"
            );
            assert!(
                e.contains("c<三位数字>_"),
                "{bad}: 文案必须给出诊断列的合法写法：{e}"
            );
        }
        // 混合：只点名非法的那一列，不误报诊断列
        let mixed: Vec<String> = ["ts_code", "time", "action", "c000_hold_days", "stop_loss"]
            .iter()
            .map(|s| s.to_string())
            .collect();
        let e = check_decision_contract_columns(&mixed).expect_err("stop_loss 必须被点名");
        assert!(e.contains("stop_loss"), "{e}");
        assert!(!e.contains("c000_hold_days"), "诊断列不该被点名：{e}");
    }

    /// **反漂移判据（跨语言）**：Rust 的 `DECISION_CONTRACT_COLUMNS` 必须与 Python 侧
    /// `scripts\v2\策略契约\契约校验.py::DECISION_COLUMNS` **逐字一致**（同集合、同 13 项）。
    ///
    /// 为什么这么判：两处各自维护一份白名单 = 迟早漂移，而**漂移的后果方向相反**——
    /// Python 放行 + Rust 拒 ⇒ 引擎跑不了；Rust 放行 + Python 拒 ⇒ 契约校验报了但引擎照跑。
    /// 这里直接读那份 py 源码解析元组，**不用手抄**。
    ///
    /// **能变红**：往 Rust 常量里加一列（或改 Python 侧那 13 列）⇒ 立刻红。
    #[test]
    fn decision_allowlist_matches_python_contract() {
        let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("scripts")
            .join("v2")
            .join("策略契约")
            .join("契约校验.py");
        let src = std::fs::read_to_string(&p).unwrap_or_else(|e| {
            panic!(
                "读不到 Python 契约校验（{}）：{e} —— 本判据靠它做跨语言对拍",
                p.display()
            )
        });
        // 截 `DECISION_COLUMNS: tuple[str, ...] = ( ... )` 这一段
        let start = src
            .find("DECISION_COLUMNS")
            .unwrap_or_else(|| panic!("{} 里找不到 DECISION_COLUMNS", p.display()));
        let rest = &src[start..];
        let open = rest.find('(').expect("DECISION_COLUMNS 后面没有 `(`");
        let close = rest[open..]
            .find(')')
            .expect("DECISION_COLUMNS 元组没有收尾 `)`");
        let inside = &rest[open + 1..open + close];
        let py: Vec<String> = inside
            .split(',')
            .map(|s| s.trim().trim_matches('"').trim_matches('\'').to_string())
            .filter(|s| !s.is_empty() && !s.starts_with('#'))
            .collect();
        let mut py_sorted = py.clone();
        py_sorted.sort();
        let mut rs_sorted: Vec<String> = DECISION_CONTRACT_COLUMNS
            .iter()
            .map(|s| s.to_string())
            .collect();
        rs_sorted.sort();
        assert_eq!(
            rs_sorted, py_sorted,
            "Rust 的 DECISION_CONTRACT_COLUMNS 与 Python 契约校验的 DECISION_COLUMNS 不一致 ——\n\
             两边必须同一份口径（改一处要同时改另一处）"
        );
    }
}
