@echo off
chcp 65001 >nul
title A-data 分钟库 - 全量拉取
echo ============================================================
echo   A-data 分钟库 - 全量拉取（段级全局并发）
echo   支持 --codes 指定标的补拉；断点续传，重复运行无害
echo ============================================================
cd /d "F:\A-data\scripts\拉取"
"D:\CHESHI\.venv\Scripts\python.exe" pull_1min_v2_段级并发.py --workers 8 --stocks-in-flight 4 %*
echo.
echo 结束，日志见 F:\A-data\_state\run.log
pause
