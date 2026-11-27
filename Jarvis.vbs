Set fso = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("WScript.Shell")
' Immer im Ordner dieser Datei starten - unabhaengig vom Laufwerksbuchstaben.
WshShell.CurrentDirectory = fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.Run "cmd /c run_jarvis_local.bat", 0, False
