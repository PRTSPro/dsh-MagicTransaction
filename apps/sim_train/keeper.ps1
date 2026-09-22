$ErrorActionPreference = 'SilentlyContinue'
$log = 'F:\A-data\apps\sim_train\data\keeper.log'
$flag = 'F:\A-data\apps\sim_train\data\keeper.off'
if (Test-Path $flag) { exit 0 }
if (Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue) { exit 0 }
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine = 'wscript.exe //B "F:\A-data\apps\sim_train\serve_hidden.vbs"'
  CurrentDirectory = 'F:\A-data\apps'
}
Add-Content -Path $log -Value ("{0} port 8770 down -> relaunch daemon rc={1}" -f (Get-Date -Format s), $r.ReturnValue)
