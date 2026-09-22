# sim_train — 交易模拟训练

> **v0.2.0（2026-09-22）**：新增交易约束（停牌/涨跌停封板不可成交）、`finish` 终态锁、
> 会话删除 `rm`、尝试对比报表 `report`（可导出 csv/md）。

基于 A-data v2 业务层（后复权 1/5/15/30/60min + 日K）与指标库（MACD/KDJ/RSI/ATR）的
**交易模拟训练器**：CLI 操作 + Python 库可编程。

## 四种训练模式

| 模式 | 命令 | 说明 |
|:--|:--|:--|
| 逐日回放 | `new -f day` + `next` | 每天收盘前决策（按当根收盘成交），练波段/仓位 |
| 分钟级回放 | `new -f 1min/5min/15min/30min/60min` + `next` | 逐根推进，练日内入场时机 |
| 同一行情重练 | `replay` | 结算当前尝试并入历史，重置后用同一区间反复练并对比 |
| 指标形态训练 | `ind` | 只给指标与近 5 根，判断涨/跌/观望，事后揭示评分（不下单） |

## 运行

```powershell
cd F:\A-data\apps
$PY = F:\A-data\.venv\Scripts\python.exe

# ① 新建训练（后复权价偏高，资金建议按标的量级给足；不足 1 手会即时告警）
& $PY -m sim_train new -c 600519.SH -f day -s 20240603 -e 20240628 -k 3000000 --name mx1
& $PY -m sim_train next -n 5          # 推进 5 根（每根揭示 OHLCV，停牌/涨跌停带标签）
& $PY -m sim_train buy --amount 600000 --note "试仓"   # 或 buy 100（整手）
& $PY -m sim_train next -n 1          # 次日才可卖（T+1）
& $PY -m sim_train sell 100
& $PY -m sim_train status             # 现金/持仓/可卖/总资产/收益
& $PY -m sim_train finish             # 结算并锁定本尝试
& $PY -m sim_train replay             # 同一行情第 2 次尝试
& $PY -m sim_train report             # 尝试对比报表
& $PY -m sim_train report --out r.md  # 导出 .csv / .md（复盘用）
& $PY -m sim_train list               # 会话列表（* = 当前，含进度/收益/状态）
& $PY -m sim_train rm mx1 -y          # 删除会话

# 指标形态训练（交互）
& $PY -m sim_train ind -c 000001.SZ -f day -e 20240614 --window 10 --ahead 3 --limit 50
```

## 口径与机制（务必知悉）

- **价格 = 后复权价**（业务层口径）：收益/回撤计算真实，但**绝对价格是合成价**
  （如茅台 2024-06 显示 ~12,700 元/股），故资金/手数按此调整；`buy --amount` 可按金额自动整手
- **防前视**：所有行情读取强制 `asof=时钟` 截止；引擎只能通过 `next` 揭示下一根
  （`MarketData` 无任何"取未来"接口，测试 `smoke_test.py` 有专项断言）
- **成交假设**：按当前已揭示 K 线的**收盘价 ± 滑点**成交（简化模型，非撮合级）
- **交易约束（v0.2 默认开启）**：
  - 零成交（`vol` 为空或 0）→ **停牌，买卖都不可成交**
  - 收盘涨幅 ≥ 限幅 → **涨停封板，买不到**（卖仍可）；收盘跌幅 ≤ -限幅 → **跌停封板，卖不出**
  - 限幅按板块推断：主板 10% / 创业板·科创板 20% / 北交所 30%；**ST 的 5% 未建模**
    （`stock_universe` 只有当前名称，训练区间的历史 ST 状态不可得，误判风险大于收益）
  - 关闭开关：`new --ignore-suspension`、`new --ignore-price-limit`、`--limit-tol`
  - 口径边界：以**当根收盘价**判定封板（与"按收盘成交"假设一致）；价格为后复权价，
    除权日比值含分红效应，极端情况可能误判
- **费用模型**：佣金万 2.5（最低 5 元，双边）+ 印花税卖出千 0.5 + 滑点 1bp
- **T+1**：当日买入次日才可卖；买入须整手（100 股）
- **基准**：同期"买入持有"同一标的（库内无指数数据，暂用此法）
- **结算终态**：`finish` 后本尝试锁定（`next`/`buy`/`sell` 拒绝），`replay` 重练解锁；
  `finish` 幂等（重复调用返回同一份记录）
- 指标训练评分：看涨/看跌按前瞻 N 根方向判对错；观望按 |涨跌| < 0.2% 判对

## 数据与状态

- 会话状态：`sim_train\data\sessions\<name>.json`（含尝试历史 `history` 与 `equity_curve`）
- 指标训练记录：`sim_train\data\ind_training.jsonl`
- 均不入 git；可用环境变量 `SIM_TRAIN_DATA` 重定向（测试用）

## Python 库用法

```python
import sys; sys.path.insert(0, r"F:\A-data\apps")
from sim_train import Session, SimConfig

s = Session.create("lib_demo", SimConfig("000001.SZ", "day", "2024-06-03", "2024-06-14", 1_000_000))
s.next(5); s.buy_amount(300_000); s.next(2); s.sell(200)
print(s.finish())
print(s.report_rows())      # 尝试对比数据
```

回测式脚本（不开会话、不落盘）可用 `MarketData` 直接取数（强制 asof）；
`sim_train.rules` 的 `limit_pct / bar_flags / block_reason` 可单独复用。

## 路线图（下一阶段）

- [x] 尝试对比报表（`report`，含 csv/md 导出）—— v0.2
- [x] 结算终态锁 / 会话删除 —— v0.2
- [ ] **TUI 化 + --json 机器接口**（长期主线：见 AGENTS.md「产品方向：TUI 化 + Agent 可驱动」）
- [ ] 多标的组合（当前单标的）
- [ ] 逐日模式的"次日开盘成交"选项（更贴近真实下单流程）
- [ ] 指标训练题库式随机抽题（`shuffle` 已有，待扩到多标的/多时段随机）
- [ ] 60min 以上长周期与自定义指标窗口展示
- [ ] 手动备注导出（复盘用）
- [ ] ST 历史状态接入（需要名称变更历史，当前按板块限幅近似）

## 变更记录

| 版本 | 日期 | 内容 |
|:--|:--|:--|
| v0.2.0 | 2026-09-22 | 交易约束（停牌/涨跌停）、`finish` 终态锁、`rm`、`report`（csv/md 导出）、`list` 增强、`new` 资金与日期校验、`MarketData.info/prev_close` |
| v0.1.0 | 2026-09-21 | 首个版本：逐日/分钟回放、T+1、费用模型、同行情重练、指标形态训练、会话持久化 |

## 测试

```powershell
F:\A-data\.venv\Scripts\python.exe F:\A-data\apps\sim_train\tests\smoke_test.py
```

覆盖（49 项）：规则纯函数（限幅推断/标签/拒单方向）→ 建会话 → 推进 → 防前视 →
买入定价/扣款 → T+1 拒单/解锁 → 卖出 → 结算 → 重练 → 持久化 → 终态锁 →
对比报表 → 会话删除 → 参数校验 → **真实样本集成**（涨停封板买入被拒、停牌买入被拒，
以及关闭约束后可成交）。
