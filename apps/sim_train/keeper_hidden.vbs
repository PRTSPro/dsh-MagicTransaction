' sim_train: 以隐藏窗口方式运行 keeper 自检（无控制台窗口弹出）
' 计划任务的动作指向本文件，而不是 .cmd
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell -NoProfile -ExecutionPolicy Bypass -File ""F:\A-data\apps\sim_train\keeper.ps1""", 0, False
