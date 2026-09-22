@echo off
rem sim_train web console launcher (repo asset).
rem Purpose: stable entry point for the WMI-detached daemon (see AGENTS.md), and double-click use.
rem Start via WMI:  Invoke-CimMethod Win32_Process Create -Arguments @{ CommandLine = 'cmd.exe /c "<copy of this file>"'; CurrentDirectory = 'F:\A-data\apps' }
rem Start manually: double-click this file (a console window stays open; closing it stops the console).
rem Stop:           Get-NetTCPConnection -LocalPort 8770 -State Listen ^| ForEach-Object { Stop-Process -Id $_.OwningProcess }
cd /d F:\A-data\apps
"F:\A-data\.venv\Scripts\python.exe" -m sim_train serve --port 8770 --daemon 1>>"F:\A-data\apps\sim_train\data\wd.log" 2>>"F:\A-data\apps\sim_train\data\wd.err.log"
