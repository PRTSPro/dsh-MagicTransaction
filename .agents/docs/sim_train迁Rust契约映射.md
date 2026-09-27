# sim_train 迁 Rust · 契约盘点与迁移映射（2026-09-23）

> 阶段 1（CLI + JSON 契约互验）设计文档。依据：apps/sim_train 源码实读
> （cli.py / console.py / session.py / errors.py）+ Rust 工作流定稿
> （工作区/Rust工作流_20260923）。原则：**契约先行冻结、只读先行、写入后置、TUI 最后，
> 两侧逐字节互验**。

## 0. 迁移三阶段速览

| 批次 | 范围 | 命令 | 完成标志 |
|:--|:--|:--|:--|
| 批次 1（只读，零写盘） | 读会话 + 读库 | list / status / report / curve / journal + console 的 st·bars·k·cv·rep | 冻结 fixture 字节级互验 + 四环全绿 |
| 批次 2（写入） | rev+CAS+文件锁 | new / next / buy / sell / finish / replay / rm | 追加冲突用例（--if-rev → conflict）互验 |
| 批次 3（长驻/交互） | 阻塞等待/交互 | watch / tui / serve | ✅ watch --once JSON 时序互验；tui 已落地；**serve 已迁并转正（2026-09-23）** |

## 1. 契约总闸（两侧必须逐字节一致）

### 1.1 JSON envelope（cli.py Output，SCHEMA = 1）

    成功：{"schema":1,"ok":true,"command":"<cmd>","data":{...}}
    失败：{"schema":1,"ok":false,"command":"<cmd>","error":{"code":"...","message":"..."}}

- 序列化规则（Python 侧 _jsonable）：dict/list 递归；**带 isoformat 的对象 → ISO 字符串**；
  其余原样；ensure_ascii=false（中文原样 UTF-8）
- note 附注：JSON 模式走 **stderr**（不污染 stdout）；人读走 stdout
- **退出码语义**：0 成功 / 1 业务拒绝 / 2 用法错误或 watch 超时 / 3 内部错误

### 1.2 错误码（errors.py 共 8 个，Rust 侧一 code 一变体）

| code | 触发 | 退出码 |
|:--|:--|--:|
| no_session | 没有当前会话（也没 --name） | 1 |
| finished | 本尝试已结算（finish 终态锁） | 1 |
| not_started | 尚未 next 揭示第一根 K 线 | 1 |
| rejected | 下单被拒（资金不足 / T+1 / 停牌 / 涨跌停封板） | 1 |
| conflict | CAS：盘上 rev ≠ 加载基线 / --if-rev 过期 / 会话已删 | 1 |
| bad_args | 参数或用法错误 | 2 |
| unauthorized | Web 令牌缺失或错误 | 1 |
| error | 基类兜底 | 3 |

### 1.3 公共参数（common parent，每个子命令都有）

--json（机器接口）/ --no-color / --if-rev（乐观锁，过期 → conflict 且**不写盘**）

### 1.4 明确拒绝 --json 的命令（bad_args）

tui（人读界面）/ serve（常驻服务）/ ind（交互答题）—— 机器接口请用其他子命令。

## 2. CLI 命令全清单（16 个 cmd_*，emit data 顶层字段为实读；Rust 侧已实现 15 个，`ind` 未迁）

| 命令 | data 顶层 | 读写 | 批次 | 备注 |
|:--|:--|:--|--:|:--|
| new | session, config, status | 写 | 2 | 参数最全：费用/滑点/停牌涨跌停开关/limit-tol |
| next | bars, status | 写 | 2 | -n 推进根数 |
| buy | trade, status | 写 | 2 | qty 或 --amount（自动整手）+ --note |
| sell | trade, status | 写 | 2 | T+1 约束 |
| status | status, config, trades | 读 | 1 | |
| finish | result, status | 写 | 2 | 终态锁 |
| replay | previous, status | 写 | 2 | 尝试 +1 解锁 |
| list | sessions, current | 读 | 1 | 首个互验目标 |
| rm | name, removed | 写 | 2 | 已删会话拒绝复活 |
| report | session, rows, exported | 读 | 1 | 含 csv/md 导出（写文件，互验时只比 data） |
| journal | data（seq 单调递增） | 读 | 1 | --since-seq 增量拉取 |
| curve | 多行 emit（迁移时精读 cli.py:412-450） | 读 | 1 | schema 含 series/meta/last_price/smooth |
| watch | watch.py 内部 --json（--once/--follow） | 读 | 3 | --timeout/--actor/--cursor，退出码 2=超时 |
| tui | 仅非 tty fallback（270/285） | - | 3 | --json 在用法层已拒 |
| serve | token 查询路径局部（300） | - | 暂不迁 | --json 主路径已拒 |
| ind | 仅人读（505） | - | 3 | --json 在用法层已拒 |

## 3. console dispatch（三端共用命令语义，14 条）

| 短命令 | 语义 | 调用 | 视图 |
|:--|:--|:--|:--|
| n [k] | 推进 | session.next | 提示 |
| b / ba | 买入 / 按金额买 | buy / buy_amount | 提示 |
| s | 卖出（T+1） | sell | 提示 |
| f | 结算锁定 | finish | result_view |
| r | 同行情重练 | replay | 提示 |
| rep | 尝试对比 | report_rows | report_view |
| st | 状态 | status | （面板重印） |
| bars [k] | K 线表格 | recent_bars | bars_view |
| k [k] | 蜡烛图 | recent_bars | candles_view |
| cv … | 净值曲线对比 | curve.build_series（数据层 curve.py） | curve_view+summary 表 |
| ? / q | 帮助 / 退出 | 控制台层（run_console） | HELP |

要点：**dispatch 只做 tokenize + 调 Session + 选视图，业务零泄漏** —— Rust 等价物照此建
console.rs；三端（CLI/控制台/TUI）共用同一 Session 方法面。

## 4. Session 方法面（session.py，48 个 def）

- **生命周期（批次 2 主战场）**：create / load / delete / save（**CAS** + .tmp+os.replace 原子落盘）/
  check_rev / set_current / list_sessions / close
- **交易**：next / buy / buy_amount / sell / finish / replay（终态锁、尝试计数）
- **读**：status / trades / recent_bars / report_rows / bar_flags / clock_dt / finished / code_name
- **基建**：md（MarketData 只读 duckdb）、持仓权益 mark、涨跌停/停牌可成交判定 _check_tradable
- Rust 语义必须逐条对齐的重点：CAS 冲突判定、.tmp+os.replace 原子性、跨进程文件锁窗口、
  已删会话拒绝复活 —— 各配一条冲突用例 fixture。

## 5. golden fixture 方案（互验的验收标准）

1. **冻结副本**：会话是活的（rev/clock 变）→ 把 data/sessions/<name> + journal.jsonl 快照进
   tests/fixtures/sessions/，**两侧只对冻结副本跑**
2. **生成**：Python 侧对冻结副本执行只读命令 --json → fixtures/expect/<cmd>_<n>.json
3. **比对**：Rust test --release 同副本同参数 → **字节级 diff**；唯一白名单 = data 内浮点
   （≤1e-9 相对差，逐值列出）；schema / ok / command / error.code 必须逐字节
4. **覆盖**：批次 1 每命令 2~3 组参数；批次 2 追加 --if-rev 冲突用例 + bad_args 用例

## 6. crate 结构提案（apps/sim_train_rs/，workspace 成员）

    src/
      main.rs      分发（照抄 build-biz 手写 while 模式，零新依赖）
      emit.rs      契约总闸：envelope / 退出码 / _jsonable 等价序列化（datetime → ISO）
      errors.rs    SimError 枚举（8 code 一一对应）
      market.rs    MarketData 只读 duckdb
      session.rs   状态机（批次 2）
      console.rs   短命令 dispatch
      views/       表格 / 蜡烛 / 曲线（中文显示宽度对齐，从 views.py 移植）
      cmd/         每命令一个模块

- 依赖：**duckdb + serde_json（均已在共享缓存）；不引 clap**（手写解析）；阶段 1 预计零新依赖
- ⚠️ duckdb features 必须与 md_tools 完全一致（bundled, parquet）—— 否则 C++ 再冷编 30 分钟；
  一致则复用共享 target 缓存，**零冷编**
- 启用方式：根 Cargo.toml members 加一行 "apps/sim_train_rs"

## 7. 每命令迁移 SOP（五步）

1) Python 侧生成 fixture（冻结副本）  2) Rust cmd 模块实现 + emit 同构
3) cargo test --release 字节互验      4) 四环全绿 + 人读视图肉眼过一遍（可读性约定 3）
5) 下一个命令

## 8. 开放问题（本节 2026-09-27 核：四项均已闭环/落地）

| 问题 | 现状 |
|:--|:--|
| serve（Web 控制台）迁不迁？ | ✅ 已迁并转正（2026-09-23 波3 三项验收，见文末 serve 节；27 例 HTTP golden 全绿） |
| journal.jsonl 双语言并发追加的锁与 seq 单调性 | ✅ 已落地：跨进程文件锁按 Python `msvcrt.locking` 同源实现（`locking.rs`，`data/locks/<name>.lock` 1 字节区间锁），seq 单点分配；写侧契约测试 `write_contract.rs` |
| fixture 冻结副本放 git 吗？ | ✅ 是：`apps/sim_train_rs/tests/fixtures/` 随仓 track（仅该子目录豁免"会话数据不入 git"） |
| watch --follow NDJSON 流式时序互验方式 | ◐ 实现已落地（`--follow` 一行一条，只追加）；**流式时序无 golden 回归**（`--once` 有契约测试与 HTTP golden 覆盖）——留作后续按需补 |

> 迁移总状态（2026-09-23 起）：Rust 侧接管 **15 个命令**（list/journal/status/report/curve/rm/new/
> next/buy/sell/finish/replay/watch/tui/serve），Python 版保留为回退实现；**唯一未迁命令 = `ind`**
> （交互答题，仍在 Python 侧，`--json` 在用法层已拒）。
## serve（HTTP 层）—— 波1 / 波2 / 波3 全部完成，2026-09-23 转正

契约源：`apps/sim_train/web.py`（Python 实现，oracle）+ `auth.py`（令牌/掩码/失败延迟）。

| 波次 | 内容 | 验收 |
|:--|:--|:--|
| 波1 | HTTP/1.1 基座（手写零依赖、单线程顺序 accept ≡ `_serialized`）、令牌鉴权三候选（X-Sim-Token / Bearer / `?token=`，常量时间比较 + 失败递增延迟）、CORS 三头、静态页、`serve` CLI | socket 层 CRLF 计数 11/0 + .NET HttpWebRequest 200 + IRM 链 |
| 波2 | `/api/state`、`/api/journal`、`/api/whoami`、`POST /api/cmd`（CAS rev → 409+快照）、`POST /api/select` | 27 例请求集链条全绿 |
| 波3 | `supervise.py --cmd` + S2 双实现 HTTP 互验 golden + 真浏览器联调 + 动线切换 | `tests/web_contract.rs` 27 例全绿；headless Chrome 153 真渲染 + CDP 真点击 |

S2 黄金：`tests/gen_web_cases.py`（Python serve 采集）→ `tests/fixtures/expect/web_http.json`（56 KB，两阶段 27 例）→ `tests/web_contract.rs` 回放（Rust serve 独立端口/独立 work 目录，同一归一规则：ISO 整值→""、waited_s→0.0、JSON 按值比较）。

首轮暴露并修掉的 6 处真差异（全部进回归）：

1. 静态页缺首行 `<!doctype html>`（13,002 → 13,018 B，`src/web_page.html` 按 Python 侧字节重写）；
2. `/api/state` 的 bars 多出 `amount`/`ts_code` 两个字段（Python 是七键白名单）；
3. `/api/state?session=不存在` 的错误消息多了 `not_found: ` 前缀；
4. 409 冲突快照里缺那条失败记录 —— Python `_run_cmd` 是**先记账再取快照**，Rust 原实现顺序相反；
5. no-auth 阶段 `whoami` 掩码不可比（两侧都得预写同一 `web_token.txt`）；
6. Rust `serve` 未兼容 `--host`/`--name`（Python 有这两个参数）。

已知 Python 侧缺陷（不跟进）：`POST /api/select {}` → `session._safe(None)` AttributeError → 连接被直接关闭、无响应体；Rust 侧返回 `200 {"ok":false,"error":{"code":"bad_args","message":"select 缺少 name"}}`，由 `tests/web_contract.rs` 单列断言。
