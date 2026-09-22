# sim_train — 交易模拟训练

> **v0.4.0（2026-09-22）**：新增 **本地 Web 控制台**（`serve`，零依赖单页）+ **操作台账**
> （`journal.jsonl`，使用者与 Agent 双向可见）。人读视图现有三形态：CLI 表格 / 终端控制台 / Web。
> 本版是**框架初版**——形态已定，细节待迭代（见路线图）。
> **v0.3.0（2026-09-22）**：双接口落地 —— 人读表格化输出、`--json` 机器接口（schema=1）、
> `tui` 交互面板（textual），非 tty 自动降级。
> **v0.2.0**：交易约束（停牌/涨跌停封板不可成交）、`finish` 终态锁、`rm`、`report`。

基于 A-data v2 业务层（后复权 1/5/15/30/60min + 日K）与指标库（MACD/KDJ/RSI/ATR）的
**交易模拟训练器**：CLI + TUI + Python 库，三者共用同一 `Session` 核心与同一份会话状态。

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

# ① TUI 面板（推荐：K线 / 账户 / 成交 三面板 + 命令输入）
& $PY -m sim_train tui

# ② CLI（单步操作 / 脚本化）
& $PY -m sim_train new -c 600519.SH -f day -s 20240603 -e 20240628 -k 3000000 --name mx1
& $PY -m sim_train next -n 5          # 推进 5 根（停牌/涨跌停带标记）
& $PY -m sim_train buy --amount 1300000 --note "试仓"   # 或 buy 100（整手）
& $PY -m sim_train next -n 1          # 次日才可卖（T+1）
& $PY -m sim_train sell 100
& $PY -m sim_train status
& $PY -m sim_train finish             # 结算并锁定本尝试
& $PY -m sim_train replay             # 同一行情第 2 次尝试
& $PY -m sim_train report             # 尝试对比报表
& $PY -m sim_train report --out r.md  # 导出 .csv / .md
& $PY -m sim_train list               # 会话列表
& $PY -m sim_train rm mx1 -y          # 删除会话

# ④ 本地 Web 控制台（使用者界面：与 Agent 对话同屏）
& $PY -m sim_train serve --port 8770  # 浏览器打开 http://127.0.0.1:8770/
& $PY -m sim_train journal --limit 20 # 操作台账：谁在哪个通道做了什么

# ③ 机器接口（Agent / 脚本：JSON 契约）
& $PY -m sim_train status --json
& $PY -m sim_train next -n 5 --json
& $PY -m sim_train buy 100 --json

# 指标形态训练（交互答题）
& $PY -m sim_train ind -c 000001.SZ -f day -e 20240614 --window 10 --ahead 3 --limit 50
```

## 双接口契约（v0.3，AGENTS.md「产品方向」约定一 / 二）

**人读视图（默认）**：带边框表格 + 千分位/百分号 + 红绿着色；中文按**显示宽度**对齐
（`render.disp_width`，ANSI 序列不参与测宽）。颜色在非 tty、`NO_COLOR`、`--no-color`
下自动关闭。

**机器接口（`--json`，可置于子命令前或后）**：

```json
{"schema": 1, "ok": true, "command": "status", "data": {"status": {}, "config": {}, "trades": []}}
{"schema": 1, "ok": false, "command": "buy", "error": {"code": "rejected", "message": "2024-01-03 收盘涨停封板，买不到"}}
```

- 错误码（`errors.py`）：`no_session` / `not_found` / `finished` / `not_started` /
  `rejected` / `bad_args` / `internal`
- 退出码：`0` 成功 · `1` 业务拒绝 · `2` 用法错误 · `3` 内部错误
- `--json` 下 stdout 只有一行 JSON（附注走 stderr），可直接 `json.loads`

**交互面板（`tui` 命令）**：默认是**只追加、不重绘**的控制台 —— 每条命令打印一个完整面板块
（状态 + 最近 K 线 + 成交），上下滚动看到的永远是完整历史，也天然适配 Agent 阅读转录。
命令：`n [k]` 推进 · `b <股数>` / `ba <金额>` 买入 · `s <股数>` 卖出 · `f` 结算 ·
`r` 重练 · `rep` 对比报表 · `st` 状态 · `bars [k]` 看最近 K 线 · `?` 帮助 · `q` 退出。

> ⚠️ **`--full`（textual 全屏）在本机终端不可用**（2026-09-22 实测）：textual 不启用备用屏，
> 靠**绝对光标定位原地重绘**；而 DSH 侧边栏终端是 xterm.js + 转录回放，会把每一帧都写进滚动区
> → 用户上下滚动即「花屏」。textual 的 inline 模式在 Windows 被硬禁用
> （`app.py: elif inline and not WINDOWS`）。需要全屏时请换支持全屏重绘的终端。
> `--clear` 可在控制台模式每条命令清屏（单面板观感，牺牲转录可读性）。
依赖：`textual>=8.2`（见 `requirements.txt`）；只用 CLI / 库时不装也能跑。

## 人读视图三形态（v0.4）

| 形态 | 命令 | 适用 | 在哪 |
|:--|:--|:--|:--|
| CLI 表格 | 任意子命令 | 单步操作、脚本化、管道 | 终端（一次性输出） |
| 终端控制台 | `tui` | 快速交互、没有浏览器时 | 终端（**只追加**，滚动安全） |
| **Web 控制台** | `serve` | **常驻操作台：与 Agent 对话同屏** | 浏览器窗口 / DSH 侧边栏内嵌浏览器 |

三者与 `--json` 机器接口**共用同一份 `Session` 状态与同一套命令语义**（`console.dispatch`），
界面层零业务逻辑；任何一端操作，其余端立刻可见。

### Web 控制台（`serve`）

- 只监听 `127.0.0.1`（`--host`/`--port` 可改，但不建议暴露到局域网）；所有 API 带 CORS 头
- **每个请求从磁盘重载会话**（无内存缓存）→ 与 CLI 行为一致，网页与 Agent **不会互相覆盖**
- 页面每 1.5 秒自动刷新 → **Agent 在 CLI 的操作会实时出现在页面上**
- 面板：账户状态 / 最近 20 根 K 线（含停牌·涨停标记）/ 成交 / 操作台（按钮 + 命令框）/ 尝试对比 / 操作台账
- **开进 DSH 侧边栏需要白名单**：设置 → 侧边卡片 → 浏览器卡片 → 「允许访问的本机地址」填
  `127.0.0.1:8770`（插件默认封禁本机地址，是防护设计；沙箱仍生效，故页面必须带 CORS 头）
- **服务要脱离终端启动**（踩过）：跑在 DSH 侧边栏终端里的服务会**随该标签关闭而终止**。
  建议起成独立进程，例如：

  ```powershell
  Start-Process F:\A-data\.venv\Scripts\python.exe `
    -ArgumentList '-m','sim_train','serve','--port','8770' `
    -WorkingDirectory F:\A-data\apps -WindowStyle Hidden `
    -RedirectStandardOutput F:\A-data\apps\sim_train\data\web.log
  # 停止：按端口找 PID 再结束
  Get-NetTCPConnection -LocalPort 8770 -State Listen |
    ForEach-Object { Stop-Process -Id $_.OwningProcess }
  ```

### 操作台账（`journal`）

`data/journal.jsonl`，只追加，**不入 git**。每次操作一行，带操作者与通道：

```json
{"ts":"2026-09-22T10:43:25","session":"demo","actor":"user","source":"web","cmd":"r","ok":true,"summary":"第 2 次结算 +0.02% → 已重置为第 3 次尝试"}
```

- `actor`：`user`（Web / 控制台）或 `agent`（CLI）；环境变量 `SIM_TRAIN_ACTOR` 可覆盖
- **Agent 用 `sim_train journal --json --since <ts>` 即可知道「使用者刚做了什么」**——
  这是「使用者 ↔ Agent 双向感知」的载体，也是「人机双接口」缺的那一环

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
  - 关闭开关：`new --ignore-suspension`、`new --ignore-price-limit`、`--limit-tol`
- **费用模型**：佣金万 2.5（最低 5 元，双边）+ 印花税卖出千 0.5 + 滑点 1bp
- **T+1**：当日买入次日才可卖；买入须整手（100 股）
- **基准**：同期"买入持有"同一标的（库内无指数数据，暂用此法）
- **结算终态**：`finish` 后本尝试锁定（`next`/`buy`/`sell` 拒绝），`replay` 重练解锁；
  `finish` 幂等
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

渲染层可单独复用：`sim_train.render`（显示宽度/表格/颜色/数值格式）、
`sim_train.views`（状态/结算/报表/K线/成交视图）、`sim_train.errors`（带错误码异常）。

## 路线图（下一阶段）

- [x] 尝试对比报表（`report`，含 csv/md 导出）—— v0.2
- [x] 结算终态锁 / 会话删除 —— v0.2
- [x] **TUI 化 + `--json` 机器接口**（textual 打样）—— v0.3
- [x] **本地 Web 控制台（框架初版）+ 操作台账** —— v0.4（后续：K 线图/指标面板/快捷键/鉴权/revision 并发保护）
- [ ] 按同一 JSON 契约迁 Rust（`ratatui`）并两侧互验（AGENTS.md「产品方向」）
- [ ] 多标的组合（当前单标的）
- [ ] 逐日模式的"次日开盘成交"选项（更贴近真实下单流程）
- [ ] 指标训练题库式随机抽题（`shuffle` 已有，待扩到多标的/多时段随机）
- [ ] 60min 以上长周期与自定义指标窗口展示
- [ ] 手动备注导出（复盘用）
- [ ] ST 历史状态接入（需要名称变更历史，当前按板块限幅近似）

## 变更记录

| 版本 | 日期 | 内容 |
|:--|:--|:--|
| v0.4.0 | 2026-09-22 | **本地 Web 控制台**（`serve`，stdlib 单页：状态/K线/成交/操作台/报表/台账）+ **操作台账**（`journal`）+ `finish` 未推进守卫 + 前端输入框修复；冒烟 75 → 83 项 |
| v0.3.1 | 2026-09-22 | 交互面板默认改为**只追加控制台**（滚动安全：只追加、不做屏幕级重绘）；全屏版降级为 `tui --full`；三端命令语义统一走 `console.dispatch`；冒烟 68 → 75 项 |
| v0.3.0 | 2026-09-22 | 双接口：`render`/`views` 渲染层（显示宽度对齐、表格、着色）、`--json` schema=1 契约、`tui` 面板（textual）、`errors.py` 错误码、非 tty 降级 |
| v0.2.0 | 2026-09-22 | 交易约束（停牌/涨跌停）、`finish` 终态锁、`rm`、`report`（csv/md 导出）、`list` 增强、`new` 资金与日期校验 |
| v0.1.0 | 2026-09-21 | 首个版本：逐日/分钟回放、T+1、费用模型、同行情重练、指标形态训练、会话持久化 |

## 测试

```powershell
F:\A-data\.venv\Scripts\python.exe F:\A-data\apps\sim_train\tests\smoke_test.py
```

覆盖（**83 项**）：交易约束纯函数（10）→ 渲染原语（7）→ 核心链路（18：防前视、买入定价、
T+1、结算、重练、持久化）→ 终态锁（7）→ 对比报表（3）→ 删除与参数校验（6）→
真实样本集成（6：涨停封板拒买、停牌拒买、关闭约束后可成交）→
**`--json` 契约（5：list 契约、错误码与退出码、无会话、缺参、无表格噪声）** →
**TUI 无头驱动（5：推进/买入/结算/重练/错误命令不崩）**。 
**结算守卫（3：未推进拒结算 / 重练不留空记录 / 推进后可结算）** → **Web 接口（5：首页 / 状态 / 命令 / 台账记使用者 / 非法命令）**。
