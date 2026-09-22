@echo off
rem sim_train console keeper (ASCII only): relaunch the daemon when 8770 is not listening.
rem Registered as Scheduled Task "sim_train_console_keeper" (every 5 minutes) -- see AGENTS.md.
powershell -NoProfile -ExecutionPolicy Bypass -File "F:\A-data\apps\sim_train\keeper.ps1"
