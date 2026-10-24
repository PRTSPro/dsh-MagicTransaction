---
name: mtw
description: '打开交易模拟器 Web 控制台并挂上实时监听 / Open the sim_train web console and arm live listening. 用户输入 /mtw 触发；一次回复内完成：确保监督器后台任务在跑 → 把带令牌的地址推到侧边栏 → 回放你不在时的操作 → 挂上实时监听。 当用户输入 /mtw，或说「打开控制台 / 打开交易模拟器网页 / 开监听 / 我要开始练了」时使用。'

---

# /mtw — 打开交易模拟器控制台 + 开启监听

**给用户的承诺**：一条回复内完成 ① 监督器在跑 ② 侧边栏出现控制台 ③ 先补课（你不在时发生了什么）
④ 挂上实时监听（你动一下我就知道）。**照做，不要反问；只在出故障时报告。**

> 本技能位于**工作区内**：`<项目根>/.agents/skills/mtw/SKILL.md`（DSH 项目级 skill 根之一，热加载）；
> 仓库副本 `apps/sim_train/mtw.skill.md`（独立本地仓）—— **改完两边必须同步**（一条命令见文末「改完同步」）。
> （2026-09-22 从 `~/.dsh/skills/` 迁入 `.agents/`；项目根的 `.dsh/skills/` 现为**体检 `--sync` 生成的镜像** ——
> 2026-10-01 复核：该目录**可正常读写**，早期「返回 WinError 5、禁止写入」的说法已作废；**镜像不要手改**。）
> 生效不需要重启 DSH（skill 目录带 watcher，改完即热加载）。

## 固定事实（不要现查）

- **服务/监听二进制（2026-09-23 起转正）**：`E:\A-data\scripts\md_tools\target\release\sim_train.exe`（不依赖工作目录）
- 回退路径（Python）：解释器 `E:\A-data\.venv\Scripts\python.exe` + 工作目录 `E:\A-data\apps`（`-m sim_train` 依赖它）
- 端口 **8770**；页面地址 `http://127.0.0.1:8770/?token=<令牌>`
- 令牌文件 `E:\A-data\apps\sim_train\data\web_token.txt`（`sim_train serve --token` 可打印）
- **监督器** `E:\A-data\apps\sim_train\supervise.py`：拉起服务子进程 + 记录崩溃
- **侧边栏白名单已配好**（`~/.dsh/settings.yaml` → `dsh-better-sidebar`）：`browserAllowedLoopback: "127.0.0.1:8770, localhost:8770"`、`agentOpenTools: true` —— 别删
- ⚠️ `Get-NetTCPConnection` 在 workspace-write 沙箱下**静默失败**（返回空、不报错）→ 端口一律用 `netstat -ano`
- 崩溃台账 / keeper 退役 / 日更互斥 / Rust 常驻锁 exe / 数据源与 `SIM_TRAIN_DB_IND` 回滚
  → 见 **`references\转正与回退.md`**（含"环境补充事实"节）

> 下面步骤 1~4 的命令**走 Rust 实现**（2026-09-23 波3 三项验收通过后转正）；要回退见文末「Rust 转正与回退」。

## 步骤 1：确保监督器在跑（DSH 后台任务形态）

```powershell
netstat -ano | Select-String ':8770\s.*LISTENING'
```

有输出 → 进步骤 2。**没有** → 用 `pwsh` 工具挂**后台任务**（`run_in_background: true`）：

```powershell
& "E:\A-data\.venv\Scripts\python.exe" -X utf8 -u E:\A-data\apps\sim_train\supervise.py --port 8770 --cmd "E:\A-data\scripts\md_tools\target\release\sim_train.exe serve --port 8770"
```

等 2~3 秒再用 `netstat` 确认，然后进步骤 2。

- 监督器**故意不自动重启**：服务一死它就退出 → 后台任务结束 → **Agent 收到完成通知**（设计意图就是「别把崩溃瞒着我」），退出码落进 `data\crash.log`。
- 端口被占时监督器**拒绝启动**（退出码 3）并打印占用者 PID。别硬起第二个实例 —— `SO_REUSEADDR` 会让两个实例同时 LISTENING 同一端口、连接落到谁手里不确定（2026-09-22 踩过）。

## 步骤 2：取令牌 + 打开页面

```powershell
E:\A-data\scripts\md_tools\target\release\sim_train.exe serve --token
```

拿到带令牌地址后调 `sidebar_open`（标题写 `sim_train 控制台`）。**每次都要现取令牌**
（可能被 `--rotate-token` 换过），不要把旧地址硬编码。

注意三条实测经验：
1) 必须用 127.0.0.1 —— 白名单按 host:port 精确匹配，只配了 127.0.0.1:8770 与 localhost:8770；
2) **只推一次** —— 插件对同一页面身份去重：重复推只聚焦已有标签、**新 URL 不生效**；要换地址先关掉旧标签，别靠重复推；
3) 若标签页打开是空白：请用户按一次 F5 重载 DSH 页面（客户端白名单在页面加载时读入），再推一次；
   侧边栏仍不可用时兜底开浮窗：powershell -File E:\A-data\apps\sim_train\float_console.ps1 -Topmost

**双保险（2026-09-22 起默认执行）**：侧边栏推送在本机插件 **v0.19.1** 下**不可靠**（标签页能建、URL 会被丢掉变空白）
→ 步骤 2 之后**同时**执行 `powershell -File E:\A-data\apps\sim_train\float_console.ps1 -Topmost`，并在回报里说明「侧边栏那份可能空白，浮窗一定能用」。
版本核对 `~/.dsh/profiles/web/package.json`；根因见 `.agents/docs/已知陷阱.md`「侧边栏 URL 推送会丢 URL」条（上游 issue #745）。

## 步骤 3：补课（你不在时使用者做了什么）

```powershell
E:\A-data\scripts\md_tools\target\release\sim_train.exe watch --once --json --timeout 2 --actor user --cursor agent
```

- 输出里 `data.event` 有内容 → 用中文一句话汇报「你不在时做了 N 件事：…」（挑关键几条，别贴 JSON）
- 输出里 `error.code` 是 `timeout` → 没有漏掉的操作，回一句「没有漏掉的操作」即可
- `data.backlog` 是积压条数；`waited_s ≈ 0` 表示这次是**回放**而不是刚发生
- ⚠️ 经 pwsh 工具跑时，非 0 退出码可能被归一成 1 —— 以输出里的 `ok` / `error.code` 为准

## 步骤 4：挂实时监听（关键）

用 `pwsh` 工具的**后台任务**（`run_in_background: true`）：

```powershell
E:\A-data\scripts\md_tools\target\release\sim_train.exe watch --once --json --timeout 7200 --since-seq now --actor user --cursor agent
```

- `--since-seq now`：只看接下来的操作（回放已在步骤 3 做过）
- `--actor user`：只被使用者唤醒，不会被自己的 CLI 操作吵醒
- 任务结束时 DSH 会给一条完成通知 —— 这就是「使用者一动，Agent 立刻知道」的实现方式
- 收到通知后：先 `job_output` 读事件，用一句话告诉用户「你刚做了 X」，然后**重新挂一次**

## 步骤 5：回报格式（照抄这个骨架）

```
控制台已就绪
- 服务：127.0.0.1:8770（DSH 后台任务 + 监督器，崩了我立刻收到通知）
- 页面：已推到侧边栏（带令牌）+ 浮窗兜底 —— 侧边栏那份可能空白（空白就先按 F5），浮窗一定能用
- 补课：你不在时 N 件事 / 没有漏掉的操作
- 监听：已挂 2 小时（你在页面上点任何按钮我立刻知道）
```

## 故障处置

→ 完整表见 `references\故障处置.md`（9 条）。最高频三条：

- **端口没起来** → `job_output` 读监督器任务输出；再看 `data\crash.log` 末 5 行
- **页面「需要访问令牌」** → 用步骤 2 的带令牌地址重新推；仍 401 → 令牌被 `--rotate-token` 换过，或**另一实现占了端口**（`netstat -ano` 确认只有一份服务）
- **要停服务** → `job_kill` 掉监督器任务；找不到任务时 `netstat -ano` 取 PID 再 `Stop-Process -Id <PID>`

## Rust 转正与回退 / 边界

→ 见 `references\转正与回退.md`：波3 三项验收、**一行回退**（步骤 1 去掉 `--cmd` 即回 Python）、
两实现**绝不能同时起**（抢端口 + 令牌轮换）、会话级监听与 keeper 退役的边界、常驻进程锁 `sim_train.exe`。

## 改完同步（本技能是**三副本**）

正本 `.agents\skills\mtw\` → 镜像 `.dsh\skills\mtw\`（`技能体检.py --sync` 自动）→ **第三副本**
`apps\sim_train\mtw.skill.md`（`--sync` **不复制**它，体检会校验一致性）—— 三步命令见 `references\转正与回退.md` 末节。
