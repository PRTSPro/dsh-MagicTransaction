---
name: mtw
description: "打开交易模拟器 Web 控制台并挂上实时监听 / Open the sim_train web console and arm live listening. 用户输入 /mtw 触发；一次回复内完成：确保服务在跑 → 把带令牌的地址推到侧边栏 → 回放你不在时的操作 → 挂上实时监听。"
whenToUse: "当用户输入 /mtw，或说「打开控制台 / 打开交易模拟器网页 / 开监听 / 我要开始练了」时使用。"
---

# /mtw — 打开交易模拟器控制台 + 开启监听

**给用户的承诺**：一条回复内完成 ① 服务在跑 ② 侧边栏出现控制台 ③ 先补课（你不在时发生了什么）
④ 挂上实时监听（你动一下我就知道）。**照做，不要反问；只在出故障时报告。**

> 本技能位于**工作区内**：`<项目根>/.dsh/skills/mtw/SKILL.md`（DSH 的项目级 skill 根，热加载）。2026-09-22 从用户级 `~/.dsh/skills/` 迁入，避免在工作区外留文件。
> 生效不需要重启 DSH（skill 目录带 watcher，改完即热加载）。

## 固定事实（不要现查）

- 解释器 `F:\A-data\.venv\Scripts\python.exe`；工作目录 `F:\A-data\apps`（`-m sim_train` 依赖它）
- 端口 **8770**；页面地址 `http://127.0.0.1:8770/?token=<令牌>`
- 令牌文件 `F:\A-data\apps\sim_train\data\web_token.txt`（`sim_train serve --token` 可打印）
- 服务日志 `apps\sim_train\data\wd.log`（看门狗）+ `wd.err.log`（崩溃栈）
- 启动器（已入库）`F:\A-data\apps\sim_train\serve.cmd`

## 步骤 1：确保服务在跑

```powershell
Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue
```

有监听 → 进步骤 2。**没有** → 用 WMI 拉起（⚠️ `Start-Process` 会被工具回收，必须用 WMI）：

```powershell
Copy-Item -LiteralPath 'F:\A-data\apps\sim_train\serve.cmd' -Destination "$env:TEMP\sim_train_serve.cmd" -Force
$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine = 'cmd.exe /c "' + $env:TEMP + '\sim_train_serve.cmd"'
  CurrentDirectory = 'F:\A-data\apps'
}
```

然后轮询端口就绪（最多 15 秒）再往下。服务自带看门狗（`serve --daemon`）：崩了 3 秒自动重启。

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
- 服务：127.0.0.1:8770（在跑 / 刚拉起，看门狗守护）
- 页面：已推到侧边栏（带令牌，直接可用）
- 补课：你不在时 N 件事 / 没有漏掉的操作
- 监听：已挂 2 小时（你在页面上点任何按钮我立刻知道）
```

## 故障处置

| 现象 | 处置 |
|:--|:--|
| 端口没起来 | 看 `wd.err.log` 末 20 行，把栈贴给用户并说明 |
| 页面「需要访问令牌」 | 用步骤 2 的带令牌地址重新 `sidebar_open` |
| 页面「服务未响应」 | 服务不在跑 → 回步骤 1；若反复崩，读 `wd.err.log` 找 `Windows fatal exception` |
| `watch` 立刻返回且 `backlog>0` | 正常（回放积压）；汇报后按步骤 4 重新挂 |
| 要停服务 | `Get-NetTCPConnection -LocalPort 8770 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess }` |

## 边界（要主动告诉用户）

- 监听是**会话级**的：关掉 DSH 或重启电脑就没了；但台账 + 游标在磁盘上，
  下次接手时步骤 3 会把漏掉的操作全部回放出来。
- 服务**没有开机自启**：重启电脑后需要本技能（或手工跑启动器）重新拉起。
