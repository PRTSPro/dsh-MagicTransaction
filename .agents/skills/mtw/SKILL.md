---
name: mtw
description: "打开交易模拟器 Web 控制台并挂上实时监听 / Open the sim_train web console and arm live listening. 用户输入 /mtw 触发；一次回复内完成：确保监督器后台任务在跑 → 把带令牌的地址推到侧边栏 → 回放你不在时的操作 → 挂上实时监听。"
whenToUse: "当用户输入 /mtw，或说「打开控制台 / 打开交易模拟器网页 / 开监听 / 我要开始练了」时使用。"
---

# /mtw — 打开交易模拟器控制台 + 开启监听

**给用户的承诺**：一条回复内完成 ① 监督器在跑 ② 侧边栏出现控制台 ③ 先补课（你不在时发生了什么）
④ 挂上实时监听（你动一下我就知道）。**照做，不要反问；只在出故障时报告。**

> 本技能位于**工作区内**：`<项目根>/.agents/skills/mtw/SKILL.md`（DSH 项目级 skill 根之一，热加载）；仓库副本 `apps/sim_train/mtw.skill.md`，改了两边同步。
> （2026-09-22 从 `~/.dsh/skills/` 迁入 `.agents/` —— 项目根的 `.dsh/` 对本环境返回 WinError 5，禁止写入。）
> 生效不需要重启 DSH（skill 目录带 watcher，改完即热加载）。

## 固定事实（不要现查）

- 解释器 `F:\A-data\.venv\Scripts\python.exe`；工作目录 `F:\A-data\apps`（`-m sim_train` 依赖它）
- 端口 **8770**；页面地址 `http://127.0.0.1:8770/?token=<令牌>`
- 令牌文件 `F:\A-data\apps\sim_train\data\web_token.txt`（`sim_train serve --token` 可打印）
- **监督器** `F:\A-data\apps\sim_train\supervise.py`：拉起服务子进程 + 记录崩溃
- **崩溃台账** `data\crash.log`（`start …` / `exit rc=… (0x…) crash uptime=…s`）；服务日志看后台任务输出（`job_output`）
- ⚠️ `Get-NetTCPConnection` 在 workspace-write 沙箱下**静默失败**（返回空、不报错）→ 端口一律用 `netstat -ano`
- ❌ keeper 自愈（Windows 计划任务 `sim_train_console_keeper`）已按用户要求退役，不再有离线兜底

## 步骤 1：确保监督器在跑（DSH 后台任务形态）

```powershell
netstat -ano | Select-String ':8770\s.*LISTENING'
```

有输出 → 进步骤 2。**没有** → 用 `pwsh` 工具挂**后台任务**（`run_in_background: true`）：

```powershell
cd F:\A-data\apps; $env:PYTHONIOENCODING="utf-8"; & "F:\A-data\.venv\Scripts\python.exe" -X utf8 -u F:\A-data\apps\sim_train\supervise.py --port 8770
```

等 2~3 秒再用 `netstat` 确认，然后进步骤 2。

- 监督器**故意不自动重启**：服务一死它就退出 → 后台任务结束 → **Agent 收到完成通知**（设计意图就是「别把崩溃瞒着我」），退出码落进 `data\crash.log`。
- 端口被占时监督器**拒绝启动**（退出码 3）并打印占用者 PID。别硬起第二个实例 —— `SO_REUSEADDR` 会让两个实例同时 LISTENING 同一端口、连接落到谁手里不确定（2026-09-22 踩过）。

## 步骤 2：取令牌 + 打开页面

```powershell
cd F:\A-data\apps; F:\A-data\.venv\Scripts\python.exe -m sim_train serve --token
```

拿到带令牌地址后调 `sidebar_open`（标题写 `sim_train 控制台`）。**每次都要现取令牌**
（可能被 `--rotate-token` 换过），不要把旧地址硬编码。

注意三条实测经验：
1) 必须用 127.0.0.1，不要用 localhost —— 侧边栏浏览器的白名单按 host:port 精确匹配，只配了 127.0.0.1:8770；
2) 只推一次 —— 该标签类型不去重，重复推会开出一排重复标签；
3) 若标签页打开是空白：请用户按一次 F5 重载 DSH 页面（客户端白名单在页面加载时读入），再推一次；
   侧边栏仍不可用时兜底开浮窗：powershell -File F:\A-data\apps\sim_train\float_console.ps1 -Topmost

**双保险（2026-09-22 起默认执行）**：侧边栏推送在本机插件 v0.19.1 下**不可靠** —— 标签页能建出来，但 URL 会被丢掉（空白，需手动粘贴才显示）。因此步骤 2 之后**同时**执行：
    powershell -File F:\A-data\apps\sim_train\float_console.ps1 -Topmost
并在回报里说明：侧边栏那份可能空白，浮窗这份一定能用。
（根因与两次尝试见 AGENTS.md「侧边栏 URL 推送丢失」条。）

## 步骤 3：补课（你不在时使用者做了什么）

```powershell
F:\A-data\.venv\Scripts\python.exe -X utf8 -m sim_train watch --once --json --timeout 2 --actor user --cursor agent
```

- 输出里 `data.event` 有内容 → 用中文一句话汇报「你不在时做了 N 件事：…」（挑关键几条，别贴 JSON）
- 输出里 `error.code` 是 `timeout` → 没有漏掉的操作，回一句「没有漏掉的操作」即可
- `data.backlog` 是积压条数；`waited_s ≈ 0` 表示这次是**回放**而不是刚发生
- ⚠️ 经 pwsh 工具跑时，非 0 退出码可能被归一成 1 —— 以输出里的 `ok` / `error.code` 为准

## 步骤 4：挂实时监听（关键）

用 `pwsh` 工具的**后台任务**（`run_in_background: true`）：

```powershell
cd F:\A-data\apps; F:\A-data\.venv\Scripts\python.exe -X utf8 -m sim_train watch --once --json --timeout 7200 --since-seq now --actor user --cursor agent
```

- `--since-seq now`：只看接下来的操作（回放已在步骤 3 做过）
- `--actor user`：只被使用者唤醒，不会被自己的 CLI 操作吵醒
- 任务结束时 DSH 会给一条完成通知 —— 这就是「使用者一动，Agent 立刻知道」的实现方式
- 收到通知后：先 `job_output` 读事件，用一句话告诉用户「你刚做了 X」，然后**重新挂一次**

## 步骤 5：回报格式（照抄这个骨架）

```
控制台已就绪
- 服务：127.0.0.1:8770（DSH 后台任务 + 监督器，崩了我立刻收到通知）
- 页面：已推到侧边栏（带令牌，直接可用）+ 浮窗兜底
- 补课：你不在时 N 件事 / 没有漏掉的操作
- 监听：已挂 2 小时（你在页面上点任何按钮我立刻知道）
```

## 故障处置

| 现象 | 处置 |
|:--|:--|
| 端口没起来 | `job_output` 读监督器任务输出；再看 `data\crash.log` 末 5 行 |
| 后台任务已结束（收到通知） | 服务死过一次：读 `data\crash.log` + 任务输出定位（`0x…` 退出码 = 原生崩溃），再按用户意愿重挂 |
| 页面「需要访问令牌」 | 用步骤 2 的带令牌地址重新 `sidebar_open` |
| 页面「服务未响应」 | 服务不在跑 → 回步骤 1 重挂监督器 |
| `watch` 立刻返回且 `backlog>0` | 正常（回放积压）；汇报后按步骤 4 重新挂 |
| 要停服务 | `job_kill` 掉监督器任务；找不到任务时 `netstat -ano` 取 PID 再 `Stop-Process -Id <PID>` |

## 边界（要主动告诉用户）

- 监听是**会话级**的：关掉 DSH 或重启电脑就没了；但台账 + 游标在磁盘上，
  下次接手时步骤 3 会把漏掉的操作全部回放出来。
- 服务现在**跟着 DSH 会话走**（后台任务形态）：DSH 关掉/重启后控制台就没了，重新输入 `/mtw` 即可。
  按用户 2026-09-22 决定，keeper 计划任务（离线自愈）已退役，不再有开机自启。
- 崩溃不再被掩盖：监督器一退出 Agent 就收到通知，`data\crash.log` 留了退出码现场。
