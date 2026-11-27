' Startet WOL_einrichten.ps1 mit Administratorrechten (UAC-Abfrage).
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("Shell.Application")

base   = fso.GetParentFolderName(WScript.ScriptFullName)
script = base & "\WOL_einrichten.ps1"

If Not fso.FileExists(script) Then
    MsgBox "WOL_einrichten.ps1 fehlt neben dieser Datei.", 16, "Jarvis"
    WScript.Quit 1
End If

shell.ShellExecute "powershell.exe", "-NoProfile -ExecutionPolicy Bypass -NoExit -File """ & script & """", base, "runas", 1
