# sim_train — 交易模拟训练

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

# ① 新建训练（后复权价偏高，资金建议按标的量级给足）
& $PY -m sim_train new -c 600519.SH -f day -s 20240603 -e 20240628 -k 2000000 --name mx1
& $PY -m sim_train next -n 5          # 推进 5 根（每根揭示 OHLCV）
& $PY -m sim_train buy --amount 500000 --note "试仓"   # 或 buy 100（整手）
& $PY -m sim_train next -n 1          # 次日才可卖（T+1）
& $PY -m sim_train sell 100
& $PY -m sim_train status             # 现金/持仓/可卖/总资产/收益
& $PY -m sim_train finish             # 结算：收益/同期买入持有/超额/回撤/胜率/费用
& $PY -m sim_train replay             # 同一行情第 2 次尝试
& $PY -m sim_train list               # 会话列表（* = 当前）

# 指标形态训练（交互）
& $PY -m sim_train ind -c 000001.SZ -f day -e 20240614 --window 10 --ahead 3 --limit 50
```

## 口径与机制（务必知悉）

- **价格 = 后复权价**（业务层口径）：收益/回撤计算真实，但**绝对价格是合成价**
  （如茅台 2024-06 显示 ~12,700 元/股），故资金/手数按此调整；`buy --amount` 可按金额自动整手
- **防前视**：所有行情读取强制 `asof=时钟` 截止；引擎只能通过 `next` 揭示下一根
  （`MarketData` 无任何"取未来"接口，测试 `smoke_test.py` 有专项断言）
- **成交假设**：按当前已揭示 K 线的**收盘价 ± 滑点**成交（简化模型，非撮合级）
- **费用模型**：佣金万 2.5（最低 5 元，双边）+ 印花税卖出千 0.5 + 滑点 1bp
- **T+1**：当日买入次日才可卖；买入须整手（100 股）
- **基准**：同期"买入持有"同一标的（库内无指数数据，暂用此法）
- 指标训练评分：看涨/看跌按前瞻 N 根方向判对错；观望按 |涨跌| < 0.2% 判对

## 数据与状态

- 会话状态：`sim_train\data\sessions\<name>.json`（含尝试历史 `history`）
- 指标训练记录：`sim_train\data\ind_training.jsonl`
- 均不入 git；可用环境变量 `SIM_TRAIN_DATA` 重定向（测试用）

## Python 库用法

```python
import sys; sys.path.insert(0, r"F:\A-data\apps")
from sim_train import Session, SimConfig

s = Session.create("lib_demo", SimConfig("000001.SZ", "day", "2024-06-03", "2024-06-14", 1_000_000))
s.next(5); s.buy_amount(300_000); s.next(2); s.sell(200)
print(s.finish())
```

回测式脚本（不开会话、不落盘）可用 `MarketData` 直接取数（强制 asof）。

## 路线图（下一阶段）

- [ ] 多标的组合（当前单标的）
- [ ] 逐日模式的"次日开盘成交"选项（更贴近真实下单流程）
- [ ] 尝试对比报表（同区间多次尝试的收益/回撤/操作对照，`history` 已留数据）
- [ ] 指标训练题库式随机抽题（`shuffle` 已有，待扩到多标的/多时段随机）
- [ ] 60min 以上长周期与自定义指标窗口展示
- [ ] 手动备注导出（复盘用）

## 测试

```powershell
F:\A-data\.venv\Scripts\python.exe F:\A-data\apps\sim_train\tests\smoke_test.py
```
覆盖：建会话 → 推进 → 防前视 → 买入定价/扣款 → T+1 拒单/解锁 → 卖出 → 结算 → 重练 → 持久化。
