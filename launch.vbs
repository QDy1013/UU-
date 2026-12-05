Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
appPath = baseDir & "\app.py"

shell.CurrentDirectory = baseDir
On Error Resume Next
shell.Run "cmd /c start """" pythonw """ & appPath & """", 0, False
