# A-data 仪表台 · 数据健康宿主桥（host side agent）
#
# 为什么需要它：容器里是 Linux，`md_tools.exe` 是 Windows 二进制跑不了；
# 而 `md_tools status --json` 是「数据健康」页的唯一数据源。
# 这个脚本在**宿主**上跑，负责：
#   1) 每 -IntervalSeconds 秒把 `md_tools status --json` 的结果原子写到共享目录 status.json；
#   2) 轮询 status.request（容器里点「重新采集」会写它）⇒ 立刻重跑一次。
# 容器把该目录挂到 /data/hostbridge，engine.js 的 healthMode=hostbridge 会写请求并等新结果。
#
# 用法（宿主 PowerShell）：
#   # 常驻（推荐：现在跑一次 + 每 60s 刷新 + 响应重新采集）
#   pwsh -NoProfile -File E:\A-data\apps\dsh_adata_console\docker\hostbridge.ps1
#   # 只跑一次（调试）
#   pwsh -NoProfile -File E:\A-data\apps\dsh_adata_console\docker\hostbridge.ps1 -Once
#
# 可选：开机自启（管理员，一次性）：
#   schtasks /Create /TN "A-data Console HostBridge" /SC ONLOGON /RL LIMITED ^
#     /TR "pwsh -NoProfile -WindowStyle Hidden -File E:\A-data\apps\dsh_adata_console\docker\hostbridge.ps1"
param(
  [string]$Repo = 'E:\A-data',
  [string]$Bridge = 'E:\A-data\_state\console_hostbridge',
  [int]$IntervalSeconds = 60,
  [int]$PollSeconds = 2,
  [switch]$Once
)

$ErrorActionPreference = 'Stop'
$mdTools = Join-Path $Repo 'scripts\md_tools\target\release\md_tools.exe'
New-Item -ItemType Directory -Force -Path $Bridge | Out-Null
$statusFile = Join-Path $Bridge 'status.json'
$requestFile = Join-Path $Bridge 'status.request'

function Write-Status {
  if (-not (Test-Path $mdTools)) {
    $payload = @{ schema = 1; ok = $false; builtAtMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
      builtAt = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'); error = "md_tools 不存在: $mdTools"; data = $null }
    [IO.File]::WriteAllText($statusFile, ($payload | ConvertTo-Json -Depth 10), (New-Object System.Text.UTF8Encoding($false)))
    return
  }
  $sw = [Diagnostics.Stopwatch]::StartNew()
  try {
    # 用 Start-Process 重定向到文件，再按 UTF-8 读 —— 避免隐藏窗口/非交互会话下控制台编码把中文 JSON 弄坏
    $tmpOut = Join-Path $env:TEMP ('adata_mdtools_' + [guid]::NewGuid().ToString('N') + '.json')
    $tmpErr = "$tmpOut.err"
    try {
      $proc = Start-Process -FilePath $mdTools -ArgumentList @('status','--json') -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $tmpOut -RedirectStandardError $tmpErr
      $text = [IO.File]::ReadAllText($tmpOut, (New-Object System.Text.UTF8Encoding($false)))
      if ((Test-Path $tmpErr) -and (Get-Item $tmpErr).Length -gt 0) {
        $text = $text + "`n" + [IO.File]::ReadAllText($tmpErr, (New-Object System.Text.UTF8Encoding($false)))
      }
    } finally {
      Remove-Item -Force $tmpOut, $tmpErr -ErrorAction SilentlyContinue
    }
    # md_tools 先打人读行、最后一行才是 JSON envelope；从尾往前找第一个能解析的 JSON 行
    $doc = $null
    foreach ($line in ($text -split "`r?`n")) {
      if (-not $line.TrimStart().StartsWith('{')) { continue }
      try { $doc = $line | ConvertFrom-Json } catch { }
    }
    if ($null -eq $doc) { throw 'md_tools 输出里没有可解析的 JSON envelope' }
    $sw.Stop()
    $payload = @{
      schema   = 1
      ok       = ($doc.ok -eq $true)
      builtAtMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
      builtAt  = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
      ms       = [int]$sw.Elapsed.TotalMilliseconds
      data     = $doc.data
    }
  } catch {
    $sw.Stop()
    $payload = @{ schema = 1; ok = $false; builtAtMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
      builtAt = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'); ms = [int]$sw.Elapsed.TotalMilliseconds
      error = ('md_tools 执行/解析失败: ' + $_.Exception.Message); data = $null }
  }
  $tmp = "$statusFile.tmp"
  [IO.File]::WriteAllText($tmp, ($payload | ConvertTo-Json -Depth 30), (New-Object System.Text.UTF8Encoding($false)))
  Move-Item -Force $tmp $statusFile
  Remove-Item -Force $requestFile -ErrorAction SilentlyContinue
  Write-Host ("[hostbridge] status.json 已更新 ok={0} ms={1} at {2}" -f $payload.ok, $payload.ms, $payload.builtAt)
}

Write-Status
if ($Once) { return }

$lastRun = Get-Date
while ($true) {
  Start-Sleep -Seconds $PollSeconds
  $need = $false
  if (Test-Path $requestFile) { $need = $true }
  elseif (((Get-Date) - $lastRun).TotalSeconds -ge $IntervalSeconds) { $need = $true }
  if ($need) {
    try { Write-Status } catch { Write-Host ("[hostbridge] 失败: " + $_.Exception.Message) }
    $lastRun = Get-Date
  }
}
