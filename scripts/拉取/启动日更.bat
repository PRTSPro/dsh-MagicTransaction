@echo off
chcp 65001 >nul
title A-data 分钟库 - 日更（尾部增量补拉）
echo ============================================================
echo   A-data 分钟库 - 日更（尾部增量补拉）
echo   每个交易日盘后（建议 15:40 之后）运行一次
echo   幂等可重入：按每只自身数据上限决定补什么，重复运行无害
echo ============================================================
cd /d "F:\A-data\scripts\拉取"
"D:\CHESHI\.venv\Scripts\python.exe" 尾部增量补拉.py --workers 8 --stocks-in-flight 4 %*
echo.
echo 结束，日志见 F:\A-data\_state\run_tailfill.log
pause
