param(
  [switch]$Topmost,
  [string]$Url = 'http://127.0.0.1:8770/',
  [int]$Width = 560,
  [int]$Height = 920,
  [int]$MarginTop = 60
)
# sim_train 控制台浮窗：用 Edge 应用窗口模式（--app）打开，无地址栏/标签页；
# -Topmost 时用 Win32 SetWindowPos 把窗口置顶。ASCII-only，PS 5.1 可直接跑。
$ErrorActionPreference = 'Stop'
$dataDir = 'F:\A-data\apps\sim_train\data'
$tokenFile = Join-Path $dataDir 'web_token.txt'
if (Test-Path $tokenFile) {
  $token = (Get-Content -Raw $tokenFile).Trim()
  if ($token) { $Url = $Url + '?token=' + $token }
}
$edge = @(
  'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
  'C:\Program Files\Microsoft\Edge\Application\msedge.exe'
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { Write-Output 'EDGE_NOT_FOUND'; exit 2 }

$screenW = 1920
try {
  Add-Type -AssemblyName System.Windows.Forms
  $screenW = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Width
} catch { }
$x = [Math]::Max(0, $screenW - $Width - 30)

Start-Process -FilePath $edge -ArgumentList @(
  "--app=$Url",
  "--window-size=$Width,$Height",
  "--window-position=$x,$MarginTop"
) | Out-Null
Start-Sleep -Seconds 4

$win = Get-Process msedge -ErrorAction SilentlyContinue |
  Where-Object { $_.MainWindowTitle -like '*sim_train*' } |
  Select-Object -First 1
if (-not $win) {
  Write-Output "OPENED_NO_WINDOW_HANDLE（窗口可能已开，但没抓到标题含 sim_train 的句柄）"
  exit 0
}
Write-Output "WINDOW ok pid=$($win.Id) title=$($win.MainWindowTitle)"
if ($Topmost) {
  Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinTop {
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
}
"@
  $HWND_TOPMOST = [IntPtr](-1)
  $flags = 0x0001 -bor 0x0002   # SWP_NOSIZE | SWP_NOMOVE
  $ok = [WinTop]::SetWindowPos($win.MainWindowHandle, $HWND_TOPMOST, 0, 0, 0, 0, $flags)
  Write-Output "TOPMOST=$ok"
}
