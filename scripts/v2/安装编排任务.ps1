<#
A-data :: 装配「异步更新」的两族常驻计划任务（2026-10-17 老板令）。

口径（老板原文要点）：原始层保持**高新鲜度**（拉取即落）；事实层与业务层的更新
放到**夜间没有工作开展的时间段**执行 ⇒ 原「日更机械 --phase main」（一条链 19 步）
拆成两族：
  · ingest（拉取族）：⓪①②③⑥⑥c⑧a⑧c —— 从源拉数据 → 原始层 + 事实层，盘后第一时间跑
  · derive（派生族）：⓪④⑤⑦⑧b⑧d⑧e⑨⑨b —— 业务层（DuckLake）重计算，夜间跑

本脚本只做**任务注册**这件事，且**幂等**（重复跑不会产生重复任务）。
两族的步骤定义、依赖与判据在 `scripts\v2\日更机械.py`（`--phase ingest|derive`，
自检 `--self-test` 会判"两族并集必须恰好等于 main"，漏一步即红）。

⚠️ **需要提权**（S4U 任务注册要特权上下文 —— 与 `工作区\编排服务化调研_20261017\_设置任务S4U.ps1` 同理）。
   未提权时本脚本**不做任何修改**并退出 2。

用法（在管理员 PowerShell 里）：
    powershell -ExecutionPolicy Bypass -File E:\A-data\scripts\v2\安装编排任务.ps1 -DryRun
    powershell -ExecutionPolicy Bypass -File E:\A-data\scripts\v2\安装编排任务.ps1
    powershell -ExecutionPolicy Bypass -File E:\A-data\scripts\v2\安装编排任务.ps1 -Enable
    powershell -ExecutionPolicy Bypass -File E:\A-data\scripts\v2\安装编排任务.ps1 -PoolsProbe
    powershell -ExecutionPolicy Bypass -File E:\A-data\scripts\v2\安装编排任务.ps1 -Revert

参数：
    -DryRun     只打印计划，不落任何修改
    -Enable     装配后把这两条任务**启用**（缺省只装配、**保持原启用态** —— 迁移期间全库暂停中）
    -PoolsProbe 只改「A-data 月度池刷新」的**触发器**：每月日历日 1 日 → **每日 09:00 探测**
                （2026-10-18 包 B / D-02 修：1 日非交易日会让整月静默跳过 —— 见下方该段注释）
    -Revert     回滚：把日更机械改回 `--phase main` 并删除「A-data 业务层派生」

本文件 100% 保留脚本原文中的中文（UTF-8 with BOM），任务名逐字写死 —— 因为新建任务必须给名字，
而"按 ASCII 前缀枚举再猜名字"在这里行不通（要建的任务还不存在）。
#>
param([switch]$DryRun, [switch]$Enable, [switch]$EnableAll, [switch]$Revert, [switch]$PoolsProbe)

$ErrorActionPreference = 'Stop'

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "FAIL: not elevated -- S4U task registration needs a privileged context. Nothing changed." -ForegroundColor Red
    Write-Host "      Re-run from an elevated PowerShell (Run as Administrator)."
    exit 2
}

$PY   = 'E:\A-data\.venv\Scripts\python.exe'
$ORCH = 'E:\A-data\scripts\v2\日更机械.py'
$USER = '17151'
$INGEST_TASK = 'A-data 日更机械'      # 沿用旧名（它本来就是"盘后主链"），只把 phase 改成 ingest
$DERIVE_TASK = 'A-data 业务层派生'    # 新增：夜间派生族
$POOLS_TASK  = 'A-data 月度池刷新'    # 月度池刷新（-PoolsProbe 只改它的触发器）
# `-EnableAll` 用的匹配前缀：本项目所有计划任务都叫 `A-data <什么>` ⇒ 按前缀批量启用，不写死名单
$TASK_PREFIX = 'A-data '

function Show($m) { Write-Host $m }

# 两族共用的主体/设置：S4U（不管用户是否登录都运行）+ StartWhenAvailable（错过时点补跑）
# —— 与 2026-10-17 老板令的「重启也不怕」形态一致（判据：日更自动化体检 ⑦b judge_restartproof）。
$principal = New-ScheduledTaskPrincipal -UserId $USER -LogonType S4U -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
              -ExecutionTimeLimit (New-TimeSpan -Hours 72) `
              -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

function Ensure-Task {
    param([string]$Name, [string]$Arg, $Trigger, [switch]$Want)
    $exists = $null -ne (Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue)
    # 🔴 2026-10-18（包 B）：**别擅自改启用态**。本脚本头部口径是"缺省只装配、不动启用态"，
    #    但 `Set-ScheduledTask -Settings $settings` 里的 settings 对象带 `Enabled=True`
    #    （`(New-ScheduledTaskSettingsSet).Enabled` 实测 True）⇒ UPDATE 分支有**静默把已禁用任务
    #    重新启用**的风险。这里显式记录并回写原状态（若本来没被动过，这步是 no-op）。
    #    ⚠️ 未在提权环境实测（本脚本需要管理员）—— 验证方法见 `-PoolsProbe` 段尾注释。
    $wasDisabled = $false
    if ($exists) {
        $st0 = (Get-ScheduledTask -TaskName $Name).State
        $wasDisabled = ("$st0" -eq 'Disabled')
    }
    $action = New-ScheduledTaskAction -Execute $PY -Argument $Arg
    if ($DryRun) {
        Show ("[dry-run] {0} {1}  ->  {2} {3}" -f $(if ($exists) { 'UPDATE' } else { 'CREATE' }), $Name, $PY, $Arg)
        return
    }
    if ($exists) {
        # 只改动作与触发器，主体/设置一并对齐（幂等：重复跑结果相同）
        Set-ScheduledTask -TaskName $Name -Action $action -Trigger $Trigger -Principal $principal -Settings $settings | Out-Null
        Show ("[ok] UPDATE  {0}" -f $Name)
        if ($wasDisabled) {
            Disable-ScheduledTask -TaskName $Name | Out-Null
            Show ("[ok] 保持禁用态  {0}（原 State=Disabled ⇒ 不擅自启用）" -f $Name)
        }
    } else {
        Register-ScheduledTask -TaskName $Name -Action $action -Trigger $Trigger -Principal $principal -Settings $settings | Out-Null
        Show ("[ok] CREATE  {0}" -f $Name)
    }
    if ($Want) {
        Enable-ScheduledTask -TaskName $Name | Out-Null
        Show ("[ok] ENABLE  {0}" -f $Name)
    }
}

# ---- 月度池刷新：触发器修复（2026-10-18，包 B / D-02）----
# 🔴 病根（实测，不是设想）：这条任务的触发器是"每月**日历日 1 日**"
#    （`/SC MONTHLY /D 1`；XML 实核 `<ScheduleByMonth><DaysOfMonth><Day>1</Day>`），
#    而脚本守卫要求"今天**正好**是本月首个交易日" ⇒ **1 日非交易日就整月跳过**：
#      · 2026-11-01 = **周日**（11-02 才是首个交易日）⇒ 11 月整月不刷新，
#        5 个真时点月度池（含在役策略 `etf_asset_trend` 的 universe `etf_asset`）覆盖末端停在 10-31；
#      · 2026-10-01 同理（10 月首个交易日 = **10-08**，日历实读）。
# 修法（两半，缺一不可）：
#   ① 脚本侧（已随本轮改）：守卫 = 「本月首个交易日**当天或之后** 且 本月尚未成功刷新 ⇒ 放行」，
#      其余日子**留痕跳过**（`_state\日更\pools_guard_skips.json` + 统一日志）；
#   ② 触发器侧（本开关）：改成**每日 09:00 探测**，由守卫 + 成功台账收敛到"每月恰好一次成功刷新"。
# 为什么不是"月初 day 1~7 每天一次"（设计稿的举例）：
#   ① 本机 `New-ScheduledTaskTrigger` **没有** `-Monthly` / `-DaysOfMonth` 参数
#      （实测参数集只有 Once / Daily / Weekly / Startup / Logon；`-Monthly` 直接参数错）；
#   ② 即便有，2026-10 首个交易日 = **10-08**，落在 1~7 **窗口之外** ⇒ 照样漏月。
#   ⇒ 每日探测 + 守卫收敛 = 盖住任意假期长度（国庆/春节都盖得住），且不会天天刷池（守卫②闭锁）。
# 幂等：只动这一条任务的触发器（动作/主体/设置一并对齐），重复跑结果相同；不动别的任务。
# 验证（跑完怎么确认修好了，**不需要等到 11-01**）：
#   · 管理员跑一次本开关 ⇒ 看它打印的"启用态 before -> after"与任务表 State=Ready；
#   · `schtasks /query /tn "A-data 月度池刷新" /fo LIST /v` ⇒ `Next Run Time` 应为**次日** 09:00（不是 11/1）；
#   · `%PY% E:\A-data\scripts\v2\日更机械.py --plan` ⇒ 看「月度池守卫」段：今天放行/跳过 + 原因；
#   · `%PY% E:\A-data\scripts\v2\质检\日更自动化体检.py` ⇒ ⑦ 应列出该任务 启用态=Enabled。
if ($PoolsProbe) {
    $t0 = Get-ScheduledTask -TaskName $POOLS_TASK -ErrorAction SilentlyContinue
    $state0 = if ($t0) { "$($t0.State)" } else { '(任务不存在 —— 将新建)' }
    $cur = if ($t0) { (schtasks /query /tn $POOLS_TASK /fo LIST /v | Select-String 'Next Run Time:') -join '' } else { '' }
    Show ("月度池刷新触发器 -> **每日 09:00 探测**（守卫收敛到「首个交易日当天或之后 + 本月未成功刷新」）")
    Show ("  当前：State=$state0${cur}")
    $trigPools = New-ScheduledTaskTrigger -Daily -At '09:00'
    # `-Want`：这条任务的**存在意义就是触发**（守卫自己会决定跑不跑）⇒ 确保启用态为"已启用"。
    Ensure-Task -Name $POOLS_TASK -Arg "$ORCH --phase pools" -Trigger $trigPools -Want:$true
    if (-not $DryRun) {
        $t1 = Get-ScheduledTask -TaskName $POOLS_TASK -ErrorAction SilentlyContinue
        $nx = (schtasks /query /tn $POOLS_TASK /fo LIST /v | Select-String 'Next Run Time:') -join ''
        Show ("  装配后：State=$('' + $t1.State)${nx}")
        Show "  判据：$PY $ORCH --plan   （看「月度池守卫」段）"
    }
    exit 0
}

# ---- 批量恢复：把全部机械任务重新启用（2026-10-17 迁移收尾的工具）----
# 为什么需要：迁移时按令把 9 个常驻机械任务 `Disable` 了（暂停一切数据更新）；
# 恢复生产时**逐个手工 Enable 很容易漏**（漏一个 = 那条链静默停摆，而质检只读旧数据、可能全绿）。
# 本开关按**任务名前缀**批量启用 ⇒ 不写死名单（新增任务自动覆盖）。
# ⚠️ 它**不改任何参数**（只 Enable），且**幂等**；`-Revert` 不做这件事（回滚只撤本脚本装的两条）。
# 用法：powershell -ExecutionPolicy Bypass -File E:\A-data\scripts\v2\安装编排任务.ps1 -EnableAll [-DryRun]
if ($EnableAll) {
    $all = Get-ScheduledTask | Where-Object { $_.TaskName -like "$TASK_PREFIX*" }
    if (-not $all) { Show "没找到以『$TASK_PREFIX』开头的任务"; exit 2 }
    $n = 0
    foreach ($t in $all) {
        $st = $t.State
        if ($DryRun) {
            Show ("[dry-run] ENABLE  {0}（当前 {1}）" -f $t.TaskName, $st)
            continue
        }
        try {
            Enable-ScheduledTask -TaskName $t.TaskName | Out-Null
            Show ("[ok] ENABLE  {0}（原 {1}）" -f $t.TaskName, $st)
            $n++
        } catch {
            Show ("[!!] 启用失败 {0}：{1}" -f $t.TaskName, $_.Exception.Message)
        }
    }
    Show ("EnableAll done：{0} 条（共匹配 {1} 条）" -f $n, $all.Count)
    exit 0
}

# ---- 回滚 ----
if ($Revert) {
    $trig = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At '17:00'
    Ensure-Task -Name $INGEST_TASK -Arg "$ORCH --phase main" -Trigger $trig -Want:$false
    $d = Get-ScheduledTask -TaskName $DERIVE_TASK -ErrorAction SilentlyContinue
    if ($d) {
        if ($DryRun) { Show ("[dry-run] DELETE  {0}" -f $DERIVE_TASK) }
        else { Unregister-ScheduledTask -TaskName $DERIVE_TASK -Confirm:$false; Show ("[ok] DELETE  {0}" -f $DERIVE_TASK) }
    }
    Show "REVERT done."
    exit 0
}

# ---- 装配两族 ----
# ingest：盘后拉取。工作日 17:00（沿用原「日更机械」时点，少动一处；脚本内部自己判交易日，
#         节假日跑也只是空转几步）。
$trigIngest = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At '17:00'
Ensure-Task -Name $INGEST_TASK -Arg "$ORCH --phase ingest" -Trigger $trigIngest -Want:$Enable

# derive：夜间派生。**每天** 01:30（周末也可能有补拉/财务数据要入库；脚本内部按事实层水位自愈）。
$trigDerive = New-ScheduledTaskTrigger -Daily -At '01:30'
Ensure-Task -Name $DERIVE_TASK -Arg "$ORCH --phase derive" -Trigger $trigDerive -Want:$Enable

Show ""
Show "已装配（未启用则**保持原启用态**）。核对："
Get-ScheduledTask -TaskName $INGEST_TASK, $DERIVE_TASK -ErrorAction SilentlyContinue |
    Select-Object TaskName, State | Format-Table -AutoSize | Out-String -Width 200 | Write-Host
Show "判据：$PY scripts\v2\质检\日更自动化体检.py   （⑦ 核任务在挂 + phase 参数对 + **启用态**）"
