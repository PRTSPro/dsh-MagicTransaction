@echo off
rem sim_train Web 控制台 - 手动/双击启动器（与 /mtw 的 DSH 后台任务同一形态）
rem 2026-09-22：keeper 计划任务已退役；监督器拉起 serve 子进程，崩溃记进 data\crash.log
rem 停止：Ctrl+C 或关窗口（或 netstat -ano 找 PID 后 Stop-Process）
cd /d F:\A-data\apps
"F:\A-data\.venv\Scripts\python.exe" -X utf8 -u F:\A-data\apps\sim_train\supervise.py --port 8770
echo.
echo [serve.cmd] supervise exit=%ERRORLEVEL%  (详情见 data\crash.log)
pause
