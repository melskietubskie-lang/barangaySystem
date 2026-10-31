' Start the Barangay Evacuation Monitoring System without a console window.
' The shortcut in the Startup folder points to this file through wscript.exe.
Option Explicit

Dim fso, shell, projectDir, launcher
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

projectDir = fso.GetParentFolderName(WScript.ScriptFullName)
launcher = fso.BuildPath(projectDir, "start_background.bat")

shell.CurrentDirectory = projectDir
shell.Run """" & launcher & """", 0, False

Set shell = Nothing
Set fso = Nothing
