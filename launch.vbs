Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
appPath = baseDir & "\app.py"

shell.CurrentDirectory = baseDir
shell.Run "pythonw.exe """ & appPath & """", 1, False
