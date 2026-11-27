' Entfernt den Autologin wieder (UAC-Abfrage erscheint).
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("Shell.Application")

base   = fso.GetParentFolderName(WScript.ScriptFullName)
script = base & "\Autologin_einrichten.ps1"

If Not fso.FileExists(script) Then
    MsgBox "Autologin_einrichten.ps1 fehlt neben dieser Datei.", 16, "Jarvis"
    WScript.Quit 1
End If

shell.ShellExecute "powershell.exe", "-NoProfile -ExecutionPolicy Bypass -NoExit -File """ & script & """ entfernen", base, "runas", 1
