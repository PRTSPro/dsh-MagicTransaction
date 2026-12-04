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
  # 动作：run | pause | resume | reload；人工补跑过期槽位：catchup（2026-11-16 加，见下）
  curl -s -H "x-data-daily-token: $t" -X POST -d "action=run&task=poc-tick" http://127.0.0.1:3080/data-daily/api/action
  # 人工补跑：for = 被补槽位的毫秒时间戳（该任务的 cron 真命中时刻，且必须在过去）
  curl -s -H "x-data-daily-token: $t" -X POST -d "action=catchup&task=derive-1830&for=1794652200000" http://127.0.0.1:3080/data-daily/api/action
  ```

- 🔴 **人工补跑（`action=catchup`，2026-11-16 加）**：`maybeCatchUp` 只补 `maxCatchUpMinutes`
  窗口内的**最近一次**漏跑；历史槽位（引擎停机跨过窗口，现场 = 2026-11-14 18:30 的
  `derive-1830`）永远出窗，`日更自动化体检.py` ⑫ 会一直判"未触发"。缺陷单
  **DEF-20261115-01 ⑥4** 给定的唯一合规出口就是这里：**人显式指定被补的槽位**，引擎按
  `trigger=catchup` + `catchUpFor=<槽位>` 记账（`runs.jsonl` / `runs_started.jsonl` /
  `scheduler.log` 三处留痕），⑫ 出口②才能把它认成 `recovered`。
  **它是受控入口，不是第二个调度器**：只接受 cron 任务 + `catchUp=once`，
  槽位必须是该任务 cron **真实命中**的那一分钟且**在过去**，否则 400 式拒绝
  （校验见 `engine.js::validateManualCatchUp`，回归 `test/manual-catchup.test.mjs` 6 例）。
  ⚠️ 它**故意不受** `maxCatchUpMinutes` 限制（否则补不了历史槽位）——所以调用它要
  写明**为什么这个槽位该补**（丢在哪、为什么自动补跑够不到），别拿它当"改绿"按钮。

- **落盘证据**（都在 `$DSH_HOME\storages\data-daily\`，Windows 上 = `C:\Users/<user>\.dsh\storages\data-daily\`）：

  | 文件 | 内容 |
  |:--|:--|
  | `state.json` | 每任务：paused / lastScheduledAt / 最近一次 run / 计数器 / **inFlight（在飞）** / **interrupted（最近一次中断）** / **deferred（内存守卫延后的补跑，2026-11-19 加）**；顶层另有 `engine{id,pid,startedAt,codeVersion}`（原子写） |
  | `runs.jsonl` | **终态**审计流水：一次 runTask 结束（成功/失败/超时/spawn_error/`interrupted`/`skipped_memory`）一行，带 `runId/trigger/rc/耗时/当日 catchUpFor/日志路径/输出尾/reason` + **`engineId` / `enginePid`**（2026-12-01 P2：**写这条终态的**引擎实例；`interrupted` 行的起跑者另记在 `interrupted.engineIdAtStart`；旧记录没有这两个字段 ⇒ 读侧 fail-open）。**只在收尾时写** —— "起跑了但没跑完"在这里**没有**记录（见下一行）。🔴 非 success 行**必须**有 `reason{code,msg}`，code 是封闭枚举 `spawn_error/timeout/exit_nonzero/memory_guard/interrupted`（DEF-20261118-07） |
  | `runs_started.jsonl` | **启动态**账本（2026-11-11 加）：一次 attempt 起跑即一行 `kind:'start'`（`runId/task/trigger/startedAt/engineId/enginePid/catchUpFor/logPath`）。用来证明"槽位确实起跑过"；**有 start ≠ 跑完** |
  | `alerts.jsonl` | 失败告警流水（`alertOn: ["fail"]`），带 `status/reason/exitCode/timedOut/logPath/stderrTail`；`skipped_memory` **首末各一条**（中间静默，runs.jsonl 照落账） |
  | `runs\<ts>-<task>-<runId>.log` | 单次运行的完整输出（argv / cwd / **status+reason 头** / stdout / stderr / spawnError） |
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
      "memoryRetryMinutes": 15,         // 可选（缺省 15）：被内存守卫拒绝后隔多久再试
      "memoryRetryMax": 4,              // 可选（缺省 4）：最多试几次（仍受 maxCatchUpMinutes 拦）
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
                             │            ├─► interrupted（引擎重启对账：有 start 无 finish）
                             │            └─► skipped_memory（被内存守卫拒绝：不消费 catchUp=once、
                             │                                  不耗 retries、内存回落后自动重试；
                             │                                  超窗/试满 ⇒ 放弃 + 缺口人工处理）
                             │                        │
                             └──── 回落后重试（memoryRetryMinutes）◄──┘
              dependsOn 上游最近一次非 success ⇒ blocked
              插件停用/卸载 ⇒ 在跑的子进程整树 terminate
```

- **防重入**：内存 `running` 标志 + 先推进 `nextFire` 再执行 ⇒ 上一轮没跑完时，本次只记 `skipped`，不排队、不并发。
- **漏跑**：激活时用 `state.lastScheduledAt` 与当前时间算错过次数；`catchUp=once` 且**最近一个已错过的槽位**
  距现在未超 `maxCatchUpMinutes` ⇒ 立即补跑一次（trigger=`catchup`，带 `catchUpFor=<该槽位 ms>`），
  否则只记 `skipped`。窗口外的漏跑**照旧不补**（2026-11-15 修：旧写法拿"上次落账时刻"当窗口基准，
  引擎停机一旦超过窗口就**连刚错过的那次也一起丢**；现场 derive-1830 11-14 18:30 槽距重启仅 55 分钟仍被判超窗）。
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
- **被内存守卫拒绝 ≠ 业务失败（2026-11-19 加，DEF-20261118-07，核心）**：`日更机械.py` 起手会跑
  内存守卫（`scripts\v2\内存守卫.py`，红线 85%），超线就 **rc=1 且什么都不做**。旧引擎把这个 rc
  塌成 `status:'failed'`、**不带任何 reason**、且 `catchUpFor` 在起跑前就被清掉 ⇒ 2026-11-18 08:45 那轮
  3,565 ms 的 catchup 记了 failed、没人知道为什么、该槽位再没人补。现在：
  - 终态多一个 `skipped_memory`（与 `reason:{code:'memory_guard',memPct,availGb}` 一起落 `runs.jsonl`），
    计入 `counters.skipped` 而**不是** `fail` —— 机器状态问题不是业务失败；
  - **不消费 `catchUp=once`、不耗 `retries`**：`catchUpFor` 原样挂回，`memoryRetryMinutes`（缺省 15）后重试；
  - 最多试 `memoryRetryMax`（缺省 4）次，且每次仍须落在 `maxCatchUpMinutes` 窗口内 —— 超窗/试满就写
    `st.lastRun.note`"放弃自动补跑，数据缺口需人工处理"，**不再假装没事**（也不放宽窗口）；
  - `state.deferred` 落盘 ⇒ **DSH 重启后接着等**（`start()` 里 `resumeDeferred()` 重挂旗标）；手滑
    `resume` 也不会丢这条延后；
  - 判定优先认生产者机器标记 `ADATA_SKIP code=memory_guard mem=94.8 limit=85 avail_gb=1.6`，没有该行
    时退回文案匹配，最后才 `exit_nonzero`（stderr 尾行）。
    🔴 **兜底文案必须钉住 `✗`**（2026-11-19 P0，踩过）：`内存守卫.check_or_die` 的
    `内存自检：占用 X% / 红线 Y%（可用 Z GB）` **通过时也会打**（尾标 ` ✓`）。
    旧正则没钉尾标 ⇒ 任何 rc≠0 的 run 只要 stdout 路过这行就被判成 `skipped_memory`，
    真失败被洗成"良性跳过"：盘上 **14/14** 条 `reason.code=memory_guard` 全是这么来的
    （`daily-ingest` / `futures` / `derive-1830` / `crypto-archive-1400` / `crypto-retry-1515`，
    reason 里写着"52.5% > 85%"这种反逻辑文案）。现在两道闸：
    ① `MEM_GUARD_RE` 要求行尾有 `✗`；② **自洽闸** —— 解析出的数字若 `memPct <= limitPct`
    一律按 `failed + reason.contradiction=true` 记（宁可偶发假红，不许把真失败洗成良性跳过）。
    体检侧对应 **⑭b**：`reason.code=memory_guard` 但 `memPct <= limitPct` ⇒ 判红
    （**窗口 = `max(2026-11-19 00:00, now-7天)`**：当天真红，历史账靠 7 天滚动自愈 ——
    2026-11-19 那 17 条旧引擎的假绿记录会在 **2026-11-26 00:00** 起不再计入，
    所以看到"17 条历史红"是**预期存量、不是新引入的红**；要判复发就看窗口内有没有新增，
    或直接比 `memory_consistency.records` 的涨落）。
    另：`exit_nonzero` 的 `msg` 不再取"最后一条非空行"（生产者收尾常是一片 `====` 装饰，
    等于没说），而是**从下往上找最像原因的一行**（`结论/FAIL/失败/错误/超时/Traceback/Error/rc=`），
    一条都不命中才退回最后非空行 —— 不编造。
  - 回归：`node --test apps\dsh_data_daily\test\memory-skip.test.mjs`（**11 例**，**拔掉任一条性质就红** ——
    变异实测：去掉 `skipped_memory` 的 break ⇒ ⑤ 红；`resumeDeferred()` 短路 ⇒ ⑥ 红；文案兜底关掉 ⇒ ② 红；
    `record.reason` 写回删掉 ⇒ ① 红；**把 `MEM_GUARD_RE` 的 `✗` 去掉 ⇒ ⑧ 红**；
    **把自洽闸短路 ⇒ ⑫ 红**）；
  - 体检侧两条判据（`scripts\v2\质检\日更自动化体检.py`，2026-11-19 加）：
    **⑬** 跑 `node --test apps/dsh_data_daily/test/*.test.mjs`，要求**全绿且 ≥ 24 例**（用例被改名/删掉也算红）；
    **⑭** 引擎升版后（`state.engine.codeVersion` 含 `catchup-window/3`）凡非 success 终态**必须**带
    `reason{code,msg}`，缺一条即红（生效前的存量记录豁免，否则判据修完了还永远红）。
    ⚠️ **⑭ 现在是 SKIP 不代表它永远 SKIP**：引擎（本文件所在的插件代码）只在 DSH 启动时装载，
    所以 `/3` 生效前它读到的是旧版本串、按设计记 SKIP；**DSH 重启装载 `/3` 之后 ⑭ 自动开判**，
    第一次跑就可能红（历史记录已豁免，红只可能来自新引擎自己漏写 reason）。
  - ⑫ 出口① 把 `skipped_memory` 排除在"已触发"之外：被守卫拒掉的槽位**一直红到真跑成 success**；
    `state.deferred.forSlot` 指回该槽位时算"在飞"（延后重试在等），不判红。
- **重启恢复**：调度状态全在 `state.json`；DSH 重启后插件重新激活，按"加载定义 → 读状态 →
  **在飞对账 → 续补延后** → 算下次 → 补跑判定"恢复。
- **单实例（已机制化，2026-12-01）**：状态目录仍是单一真源；`stateDir/engine.lock` 把「单实例」从架构假设变成**跨进程锁** —— 活 pid 持有 ⇒ 第二个实例 **fail-closed 拒绝启动**（不写 `state.json`、不装调度）；死 pid ⇒ 接管并在 `state.engine.tookOverFrom` 留痕（详见 §7.2）。

## 6. 安全边界

- 路由不新开端口，挂在 127.0.0.1:3080 既有载体上：**页面**走 `ctx.connection.requestRejection`（Host/Origin + 浏览器 cookie）；**API** 额外接受 `x-data-daily-token`（本机同用户可读的 64 hex）。
- 命令一律**绝对路径 + 不解释 shell**（argv 语义，和 DSH 的 subprocess seam 一致），`tasks.json` 是唯一能改执行内容的地方 ⇒ 改它等于"以本用户身份跑一条命令"，本文件在仓内、可 code review、可 git 追溯。
- 子进程环境 = DSH 洗过的父环境（会自动去掉凭据形状的变量与 `DSH_*`）+ `env` 显式覆盖。真日更需要的 `ADATA_*` 必须在任务定义里显式写出来。

## 7. 已知限制（PoC 明确没做）

1. **DSH 没起就没人跑**（架构事实）。兜底链**已存在**：计划任务 `dsh-lan-proxy-watchdog`（每分钟，脚本 `C:/Users/<user>/.dsh/lan-proxy/watchdog.ps1`）负责「proxy 死了拉起 / 8090 `/__health` 连续 3 次不响应就重启 / proxy 活但 dsh 连续 10 分钟未就绪就重启整套 / 升级中跳过」。
   🔴 **已知限制（老板 2026-11-03 已接受）**：这条兜底链是 **Interactive（需用户登录）**，而原 10 条 A-data 计划任务是 **S4U（不需登录）** ⇒ **机器重启但没人登录时，插件化的日更不会自己跑**。要改这条得动系统级任务，需老板单独点头。
2. ~~单实例假设：没有跨进程文件锁（两个 DSH 实例会抢 `state.json`）。~~ → **已实现**
   **DEF-20261201-08（2026-12-01，Lead 批）**：`stateDir/engine.lock`（`{engineId,pid,startedAt,codeVersion}`，tmp+rename 原子写）。
   语义：无锁⇒建锁；**活 pid 且 engineId 不同 ⇒ 拒绝启动**（不写 `state.json`、不装调度，`start()` 返回 `refused:true`）；
   死 pid ⇒ 接管，旧锁改名 `engine.lock.stale-<ts>` 留证、`state.engine.tookOverFrom` 记旧持有者；
   stop/dispose **只删自己持有的锁**（换手不误删）。**PID 复用**按 fail-closed 拒绝 + 人工处置（日志给锁路径与持锁方 pid），
   **不自动接管**。回归 = `test/engine-lock.test.mjs`（4 例：拒绝/接管/起停不留锁/换手不误删；摘掉拒绝分支 ⇒ 必红）。
   取证口径不变：判「有没有双跑」看 `runs_started.jsonl` 的 `(task, 槽位)` 计数 + `runs.jsonl` 的 runId 唯一性，
   **不要数进程**（`C:\adata-venv\Scripts\python.exe` 是 venv 转向器，一次调用显示两个同 argv 的 pid）。
3. `dependsOn` 只看"上游最近一次结果"，不做"今日第 N 次成功"这类日历语义。
4. 告警只落 `alerts.jsonl` + 仪表盘红行，没接通知渠道（后续可接 DSH 的 webhook/schedule）。
5. ~~没有 Client 半~~ → **已补**：`ui\` 子包在 DSH GUI 左侧栏提供「数据日更」入口（整页调度台）。仍是"全局页面"形态，**没有**做"聊天窗格里的小卡片"，也没有右侧栏 tab（见 §3 的理由）。
6. **在飞对账的边界（2026-11-11）**：只能证明"有起点、没有终点"，不能证明子进程真的死了（seam 不暴露 pid）。
   若极端情况下子进程在引擎重启后仍存活，补跑会与它并发 —— 真日更有跨进程写锁兜底（后到者让路/rc=3），
   不会写坏数据。插件热重载期间正在跑的任务也可能被记成 interrupted（旧实例 dispose 会终止其进程树）
   ⇒ **换代码尽量选空闲窗口**。⚠️ 多实例共享同一 `state.json` 时（见 §7.2），第二个实例会被 `engine.lock`
   **挡住不启动**（2026-12-01 起）；若确需多开，仍应隔离 `DSH_HOME`（锁只能防"同一状态目录双跑"，防不了两个状态目录各跑一遍）。

## 8. 文件

| 文件 | 作用 |
|:--|:--|
| `index.js` | Cordis 入口：`inject=['webServer','connection','subprocess','clientModules']`，带 `?v=` 装载 engine（改代码只需停用→启用） |
| `engine.js` | 引擎：cron 匹配 / 调度 tick / spawn 与超时 / 状态机 / 路由（页面、state、log、ui 自证、action）与 HTML 渲染 |
| `tasks.json` | **任务定义唯一真源**（入仓、可版本化） |
| `test\inflight.test.mjs` | 在飞/中断记账回归（`node --test apps\dsh_data_daily\test\inflight.test.mjs`；跑临时 DSH_HOME，不碰真实状态） |
| `test\terminal-engine.test.mjs` | 终态归因字段回归（P2，2026-12-01）：正常/中断终态都必须带 `engineId/enginePid`，且中断行的起跑者仍是旧引擎 |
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

**🔴 `rc=4` 的读法（2026-11-19 Lead 拍板）**：`rc=4` = **"这轮没跑完（下轮续）"**，不是数据失败
（例：`cryptoarchive` 打出 `ok=['b5']`、`b5b/b6` 留待下一轮，台账 `verdict=PARTIAL`、`exit_code=4`）。
引擎只认 `rc===0`，所以它会记 `status=failed` + `reason.code=exit_nonzero`，**这是设计如此、不表示数据失败**；
`reason.msg` 会带上生产者原话（如"未跑完（下轮续，非失败；rc=4 与真失败 rc=1 分开）：b5b, b6"），
台账里另有 `exit_code` 可核。
**为什么不单独加 `unfinished` 状态**（本次决定的理由，避免以后重复讨论）：① 把"没跑完"从 `failed` 挪走，
等于让 ⑫ 不再把它当真失败 —— 那是**放宽判据**，而它掩盖的正是"14:00 那跳没做完 b5b/b6"这个事实；
② 信息没丢，只是状态位没细分（`reason.code` + `msg` + 台账 `exit_code` 已能区分 rc=4 与 rc=1）；
③ 真要做需同时动状态机 + ⑫/看板/台账三处口径，属改生产约束，**必须老板拍板**（已列"待老板拍板"清单，
　可选方案 = `unfinished` 状态 + ⑫ 仍判红但文案改"未跑完"）。
