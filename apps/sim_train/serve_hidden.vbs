' sim_train: 以隐藏窗口方式启动控制台守护进程（无控制台窗口弹出）
' 用法: wscript.exe //B serve_hidden.vbs
Set sh = CreateObject("WScript.Shell")
sh.Run """F:\A-data\apps\sim_train\serve.cmd""", 0, False
