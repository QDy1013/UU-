Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
appPath = baseDir & "\app.py"

' 优先使用同环境 pythonw.exe 无黑框静默启动
shell.CurrentDirectory = baseDir
shell.Run "pythonw """ & appPath & """", 0, False
