' SiteMonitor silent launcher (double-click to run, no console window)
' If your Python path is different, edit the "py =" line below.
Option Explicit

Dim fso, sh, dir, py, cmd

Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

dir = fso.GetParentFolderName(WScript.ScriptFullName)

py = "D:\python\python310\pythonw.exe"
If Not fso.FileExists(py) Then
    py = "pythonw.exe"
End If

cmd = """" & py & """ """ & dir & "\site_monitor.py"""

sh.CurrentDirectory = dir
sh.Run cmd, 0, False
