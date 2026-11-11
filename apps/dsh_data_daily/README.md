# @local/dsh-data-daily — DSH 原生日更插件（PoC）

> 目的：把"挂在 Windows 计划任务上的数据日更"换成**DSH 进程内的原生调度器**——
> 到点直接 spawn 脚本，不经过会话、不需要系统级授权，并且自带可视化仪表盘。
> 本目录是 **PoC**（假任务打点），不是真日更迁移。

## 1. 它是什么（三件事）

| 能力 | 怎么实现 |
|:--|:--|
| **自己的时间机器** | `engine.js` 里 1 秒 tick + 五字段 Vixie cron 匹配 + `every` 秒；不依赖 `cordis-plugin-timer` 的 interval（它没有 cron），也不用 DSH `schedule`（那是"到点开新会话投 prompt"，已否） |
| **到点 spawn 脚本** | `ctx.subprocess.spawn`（DSH 的 subprocess seam）：Windows Job 托管进程范围、超时整树终止、有界收 stdout/stderr + spill 全文、拿退出码 |
| **仪表盘** | 两条路都提供：① `ctx.webServer.register({ kind:'prefix', path:'/data-daily' })` 服务端渲染 HTML + JSON API（零构建）；② `ui\` 子包是**零构建客户端插件**，在 DSH GUI 左侧栏加「数据日更」入口、点开就是整页调度台（`sidebar.panellist` + `main` 两个槽） |

## 2. 怎么启动

两个包（**Host 半 = 调度器与 HTTP**，**UI 半 = GUI 入口**），各自是一个 bundle（profile: `web`），
`plugin_manager install_bundle` 之后即自动激活。全新机器上装两次：

```
plugin_manager  action=install_bundle  target=E:\A-data\apps\dsh_data_daily          # Host：调度器 + /data-daily 路由
plugin_manager  action=install_bundle  target=E:\A-data\apps\dsh_data_daily\ui       # UI：左侧栏「数据日更」入口 + 整页
```

停用 / 恢复（等价于"卸载后再装"的生效路径，热生效、不重启 DSH）：

```
plugin_manager  action=set_bundle  target=@local/dsh-data-daily     enabled=false   # 停用：调度器停、路由消失
plugin_manager  action=set_bundle  target=@local/dsh-data-daily     enabled=true    # 恢复：重读定义 + 补跑判定
plugin_manager  action=set_bundle  target=@local/dsh-data-daily-ui  enabled=false   # 停用：GUI 入口立刻消失
plugin_manager  action=set_bundle  target=@local/dsh-data-daily-ui  enabled=true    # 恢复：入口回来
```

彻底移除（连同 profile 依赖与 node_modules 里的链接）：

```
plugin_manager  action=remove_bundle  target=@local/dsh-data-daily-ui
plugin_manager  action=remove_bundle  target=@local/dsh-data-daily
```

## 3. 怎么看（GUI 入口 / 直接页 / CLI）

- **GUI 里的入口（这是老板要的"在 DSH 上管理"）**：打开 DSH 页面 → **左侧栏面板列表**（与「自动化任务」「插件」同一排）
  → 点 **「数据日更」**（一个日历对勾图标）→ 主区整页就是调度台。
  入口由**同目录的 `ui\` 子包**（`@local/dsh-data-daily-ui`，零构建客户端插件）提供：
  `sidebar.panellist`（左侧栏一行）+ `main`（整页），形态照 DSH 自己的「自动化任务」页。
  > 为什么不用右侧栏 tab：右侧栏是"按会话停靠的侧面板"（DSH 拿它放单条任务详情），
  > 而日更调度台是**全局页面、与哪个会话无关** —— 左侧栏入口 + 主区整页才是 DSH 自己放"自动化任务"的位置。
- **直接网址**（同一套路由，可收藏）：已登录的 DSH 页面里打开 <http://127.0.0.1:3080/data-daily>
  （走与其它插件路由同一道栅栏：Host/Origin 校验 + 浏览器 cookie；未登录直接 401）。
- 两种视图内容一致：每行 = 一个任务（任务名/命令、计划与下次运行、状态徽标、上次运行〔状态·rc·耗时·触发源·结束时间〕、
  成功/失败/超时/跳过计数、`立即运行` / `暂停` / `恢复` 按钮、可展开的"最近输出"）；页头有 `重载任务定义`。
- **CLI / Agent**（同用户令牌，不新开监听端口）：

  ```powershell
  $t = Get-Content "$HOME\.dsh\storages\data-daily\control.token"
  # 读状态
  curl -s -H "x-data-daily-token: $t" http://127.0.0.1:3080/data-daily/api/state
  # 动作：run | pause | resume | reload
  curl -s -H "x-data-daily-token: $t" -X POST -d "action=run&task=poc-tick" http://127.0.0.1:3080/data-daily/api/action
  ```

- **落盘证据**（都在 `$DSH_HOME\storages\data-daily\`，Windows 上 = `C:\Users/<user>\.dsh\storages\data-daily\`）：

  | 文件 | 内容 |
  |:--|:--|
  | `state.json` | 每任务：paused / lastScheduledAt / 最近一次 run / 计数器 / **inFlight（在飞）** / **interrupted（最近一次中断）**；顶层另有 `engine{id,pid,startedAt,codeVersion}`（原子写） |
  | `runs.jsonl` | **终态**审计流水：一次 runTask 结束（成功/失败/超时/spawn_error/`interrupted`）一行，带 `runId/trigger/rc/耗时/当日 catchUpFor/日志路径/输出尾`。**只在收尾时写** —— "起跑了但没跑完"在这里**没有**记录（见下一行） |
  | `runs_started.jsonl` | **启动态**账本（2026-11-11 加）：一次 attempt 起跑即一行 `kind:'start'`（`runId/task/trigger/startedAt/engineId/enginePid/catchUpFor/logPath`）。用来证明"槽位确实起跑过"；**有 start ≠ 跑完** |
  | `alerts.jsonl` | 失败告警流水（`alertOn: ["fail"]`） |
  | `runs\<ts>-<task>-<runId>.log` | 单次运行的完整输出（argv / cwd / stdout / stderr / spawnError） |
  | `scheduler.log` | 调度器自身日志（装载、补跑判定、跳跑、失败、**重启对账**、代码版本） |
  | `control.token` | 本机同用户令牌（60 秒内可轮换：删掉它 → 重启插件即重生成） |

  > 🔴 **两个账本别混读**（2026-11-11 DEF-20261111-07 的血泪）：`runs.jsonl` 是**终态**，
  > `runs_started.jsonl` 是**启动态**。2026-11-10 22:40 `research` 被 DSH 自动升级杀掉进程树
  > （22:42:25），因为旧版只有终态账本 ⇒ 它在 `runs.jsonl` 里"从未存在"，
  > 体检只能误报"未触发"。判"某槽位有没有跑成"必须**同时**看两个账本。

## 4. 任务定义 schema（`tasks.json`）

```jsonc
{
  "schema": 1,
  "tasks": [
    {
      "id": "poc-tick",                 // 必填，[a-z0-9][a-z0-9._-]{1,63}
      "title": "PoC 打点（每 30 秒）",   // 仪表盘显示名
      "enabled": true,                  // false = 永不自动跑（手动仍可跑）
      "startPaused": false,             // 仅首次（无状态时）生效：起手就暂停
      "schedule": { "kind": "every", "seconds": 30 },      // 或 {"kind":"cron","expr":"10 2 * * *"}
      "command": {                      // 全部必填且必须是绝对路径（不做 PATH/相对路径猜测）
        "exe": "C:\\adata-venv\\Scripts\\python.exe",
        "args": ["E:\\A-data\\scripts\\v2\\日更机械.py", "--phase", "ingest"],
        "cwd": "E:\\A-data"
      },
      "env": { "PYTHONIOENCODING": "utf-8" },   // 子进程环境 = 洗过的父环境 + 这里的显式覆盖
      "timeoutSec": 3600,               // 超时：整棵进程树终止，status=timeout
      "retries": 0,                     // 失败重试次数（不含首次）
      "retryDelaySec": 60,              // 重试间隔
      "catchUp": "once",                // 漏跑/中断策略：once=补一次 / skip=不补（默认）
      "maxCatchUpMinutes": 180,         // 补跑窗口：超出窗口只记 skipped/interrupted，不补
      "dependsOn": ["poc-tick"],        // 上游最近一次必须 success，否则本次记 blocked
      "alertOn": ["fail"],              // 失败写 alerts.jsonl（后续可接通知）
      "stdoutTailKiB": 64               // 输出进内存的尾部上限（全文另有 spill 文件）
    }
  ]
}
```

**cron 方言**：五字段 `分 时 日 月 周`，支持 `*` / `a` / `a-b` / `*/n` / `a-b/n` / 逗号列表；
周字段 `0` 与 `7` 都是周日；两个日字段都不是 `*` 时取"或"（Vixie 口径）。
`L`/`W`/`#`/月份英文名/`@daily` 宏一律**判错**（不猜、不静默空转）。时区 = 本机本地时区（+08:00）。

## 5. 执行与状态机

```
        ┌──────────── paused（手动/startPaused）────────────┐
        │                                                   │
  arm ──┴─► due ──► queued ──► running ──┬─► success ──► arm（推进 nextFire）
                             ▲            ├─► failed  ──► retry（retries）──► alerts.jsonl
                             │            ├─► timeout ──► alerts.jsonl
     running 中又来一次 ⇒ skipped（不排队、不并发）        ├─► spawn_error（exe 解析/spawn 抛错）
                             │            └─► interrupted（引擎重启对账：有 start 无 finish）
              dependsOn 上游最近一次非 success ⇒ blocked
              插件停用/卸载 ⇒ 在跑的子进程整树 terminate
```

- **防重入**：内存 `running` 标志 + 先推进 `nextFire` 再执行 ⇒ 上一轮没跑完时，本次只记 `skipped`，不排队、不并发。
- **漏跑**：激活时用 `state.lastScheduledAt` 与当前时间算错过次数；`catchUp=once` 且未超 `maxCatchUpMinutes` ⇒ 立即补跑一次（trigger=`catchup`），否则只记 `skipped`。
- **在飞与中断（2026-11-11 加，核心）**：每次 attempt 拿到子进程后立刻写
  `runs_started.jsonl`（`kind:start`）+ `state.inFlight`，收尾时清 `inFlight` 并写 `runs.jsonl` 终态。
  引擎重启时（`start()` 里 `reconcileInflight()`）把**上一引擎实例**留下的「有 start 无 finish」
  对账成 `status:'interrupted'` 终态：写 `runs.jsonl`、清 `inFlight`、存 `state.interrupted`，
  然后按任务自己的策略决定补跑：
  - `catchUp=once` 且 `now - startedAt ≤ maxCatchUpMinutes` ⇒ 立即补跑一次，终态记录带
    `catchUpFor=<被中断的原槽位 ms>`（体检靠它把补跑挂回原槽位；**只有补跑成功才转绿**）；
  - 超窗 / `catchUp=skip` ⇒ 只记账不补跑（`scheduler.log` 写明原因，数据缺口人工处理）。
  > ⚠️ 判据细节：`SubprocessHandle` **不暴露子进程 pid**（`@deepseek-ai/dsh-subprocess` 的
  > types.d.ts 实测），所以"进程已不在"用 **`engineId`（每次 `start()` 随机生成）不同** 来判：
  > 旧引擎实例已 dispose ⇒ 它托管的 Windows Job 整树终止。插件「停用→启用」会换 engineId
  > 但 DSH 进程 pid 不变 ⇒ 不能用 pid 判。
- **重启恢复**：调度状态全在 `state.json`；DSH 重启后插件重新激活，按"加载定义 → 读状态 →
  **在飞对账** → 算下次 → 补跑判定"恢复。
- **单实例**：状态目录是单一真源，两个 DSH 实例同时挂同一 profile 会互相覆盖 `state.json`（见"已知限制"）。

## 6. 安全边界

- 路由不新开端口，挂在 127.0.0.1:3080 既有载体上：**页面**走 `ctx.connection.requestRejection`（Host/Origin + 浏览器 cookie）；**API** 额外接受 `x-data-daily-token`（本机同用户可读的 64 hex）。
- 命令一律**绝对路径 + 不解释 shell**（argv 语义，和 DSH 的 subprocess seam 一致），`tasks.json` 是唯一能改执行内容的地方 ⇒ 改它等于"以本用户身份跑一条命令"，本文件在仓内、可 code review、可 git 追溯。
- 子进程环境 = DSH 洗过的父环境（会自动去掉凭据形状的变量与 `DSH_*`）+ `env` 显式覆盖。真日更需要的 `ADATA_*` 必须在任务定义里显式写出来。

## 7. 已知限制（PoC 明确没做）

1. **DSH 没起就没人跑**（架构事实）。兜底链**已存在**：计划任务 `dsh-lan-proxy-watchdog`（每分钟，脚本 `C:/Users/<user>/.dsh/lan-proxy/watchdog.ps1`）负责「proxy 死了拉起 / 8090 `/__health` 连续 3 次不响应就重启 / proxy 活但 dsh 连续 10 分钟未就绪就重启整套 / 升级中跳过」。
   🔴 **已知限制（老板 2026-11-03 已接受）**：这条兜底链是 **Interactive（需用户登录）**，而原 10 条 A-data 计划任务是 **S4U（不需登录）** ⇒ **机器重启但没人登录时，插件化的日更不会自己跑**。要改这条得动系统级任务，需老板单独点头。
2. 单实例假设：没有跨进程文件锁（两个 DSH 实例会抢 `state.json`）。
3. `dependsOn` 只看"上游最近一次结果"，不做"今日第 N 次成功"这类日历语义。
4. 告警只落 `alerts.jsonl` + 仪表盘红行，没接通知渠道（后续可接 DSH 的 webhook/schedule）。
5. ~~没有 Client 半~~ → **已补**：`ui\` 子包在 DSH GUI 左侧栏提供「数据日更」入口（整页调度台）。仍是"全局页面"形态，**没有**做"聊天窗格里的小卡片"，也没有右侧栏 tab（见 §3 的理由）。
6. **在飞对账的边界（2026-11-11）**：只能证明"有起点、没有终点"，不能证明子进程真的死了（seam 不暴露 pid）。
   若极端情况下子进程在引擎重启后仍存活，补跑会与它并发 —— 真日更有跨进程写锁兜底（后到者让路/rc=3），
   不会写坏数据。插件热重载期间正在跑的任务也可能被记成 interrupted（旧实例 dispose 会终止其进程树）
   ⇒ **换代码尽量选空闲窗口**。⚠️ 多实例共享同一 `state.json` 时（见 §7.2），第二个实例启动会对账出
   "对方在飞"⇒ 把别人的运行判成 interrupted；**单实例是硬前提**，多开前先隔离状态目录。

## 8. 文件

| 文件 | 作用 |
|:--|:--|
| `index.js` | Cordis 入口：`inject=['webServer','connection','subprocess','clientModules']`，带 `?v=` 装载 engine（改代码只需停用→启用） |
| `engine.js` | 引擎：cron 匹配 / 调度 tick / spawn 与超时 / 状态机 / 路由（页面、state、log、ui 自证、action）与 HTML 渲染 |
| `tasks.json` | **任务定义唯一真源**（入仓、可版本化） |
| `test\inflight.test.mjs` | 在飞/中断记账回归（`node --test apps\dsh_data_daily\test\inflight.test.mjs`；跑临时 DSH_HOME，不碰真实状态） |
| `cordis.patch.yml` | bundle 补丁：插入一行 `data-daily`，`config.tasksFile` 指向上面的文件 |
| `locale/{zh,en}.json` / `icon.svg` | 插件管理页的标题/说明/图标 |
| `ui/` | **UI 半（独立 bundle `@local/dsh-data-daily-ui`）**：`client.js` 手写零构建，注册 `sidebar.panellist`（左侧栏入口）+ `main`（整页）；数据全部走上面那套 `/data-daily/api/*` |


## 9. 手动触发注意事项（运维纪律，2026-11-03 血泪）

手动触发任何 `日更机械 --phase *`（不管是从仪表盘点「立即运行」还是走 `/api/action`）之前，**先查两处**：

1. **有没有同域写方在跑**：`Get-Process python,md_tools -ErrorAction SilentlyContinue | Select Id,StartTime,Path`
   （要看命令行就 `Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Select ProcessId,CommandLine`）；
2. **最新台账是不是 running**：`E:\A-data\_state\日更\机械_*.json` 里最新那份的 `verdict`。

**为什么**：`日更机械.py` 有跨进程写锁，**同域同时只有一个持有者**（`main/ingest/derive/pools → ashare`、`crypto → crypto`、
`futures → fut`、`research → rep`）。撞上时后到的一方按设计**等待/让路 (`--wait-writers` 默认 2400 s)**，
预算耗尽就 **rc=3、本轮一步都不写库**，并落一份带 `_busy` 后缀的台账。

**2026-11-03 实例**：16:26 手动起了 `rawbackfill`（持 ashare 锁 ~90 min），17:00 定时 `daily-ingest` 让路等到
17:40:17 预算耗尽 ⇒ `机械_ingest_20261103-174017_busy.json` + rc=3，**当天 ingest 一步没跑**。
这不是调度缺陷（宁可这轮不跑、也不并发写坏数据），是**手动起活没查在跑写方**。

**推论**：迁移期/补数据期，手动触发要**串行**——一次只起一条 `日更机械`，跑完再看下一条。
