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
    powershell -ExecutionPolicy Bypass -File E:\A-data\scripts\v2\安装编排任务.ps1 -Revert

参数：
    -DryRun   只打印计划，不落任何修改
    -Enable   装配后把这两条任务**启用**（缺省只装配、不动启用态 —— 迁移期间全库暂停中）
    -Revert   回滚：把日更机械改回 `--phase main` 并删除「A-data 业务层派生」

本文件 100% 保留脚本原文中的中文（UTF-8 with BOM），任务名逐字写死 —— 因为新建任务必须给名字，
而"按 ASCII 前缀枚举再猜名字"在这里行不通（要建的任务还不存在）。
#>
param([switch]$DryRun, [switch]$Enable, [switch]$EnableAll, [switch]$Revert)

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
    $action = New-ScheduledTaskAction -Execute $PY -Argument $Arg
    if ($DryRun) {
        Show ("[dry-run] {0} {1}  ->  {2} {3}" -f $(if ($exists) { 'UPDATE' } else { 'CREATE' }), $Name, $PY, $Arg)
        return
    }
    if ($exists) {
        # 只改动作与触发器，主体/设置一并对齐（幂等：重复跑结果相同）
        Set-ScheduledTask -TaskName $Name -Action $action -Trigger $Trigger -Principal $principal -Settings $settings | Out-Null
        Show ("[ok] UPDATE  {0}" -f $Name)
    } else {
        Register-ScheduledTask -TaskName $Name -Action $action -Trigger $Trigger -Principal $principal -Settings $settings | Out-Null
        Show ("[ok] CREATE  {0}" -f $Name)
    }
    if ($Want) {
        Enable-ScheduledTask -TaskName $Name | Out-Null
        Show ("[ok] ENABLE  {0}" -f $Name)
    }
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
Show "已装配（未启用则不改变启用态）。核对："
Get-ScheduledTask -TaskName $INGEST_TASK, $DERIVE_TASK -ErrorAction SilentlyContinue |
    Select-Object TaskName, State | Format-Table -AutoSize | Out-String -Width 200 | Write-Host
Show "判据：$PY scripts\v2\质检\日更自动化体检.py   （⑦ 核任务在挂 + phase 参数对）"
