' Hidden launcher for the FBK scheduled tasks.
' powershell.exe -WindowStyle Hidden still flashes a console window, because the
' console is created before PowerShell hides it. wscript has no console: this runs
' the given command line with window style 0 (hidden), waits for it, and returns
' its exit code so Task Scheduler still reports failures.
' Usage: wscript.exe //B //NoLogo fbk-hidden.vbs <program> [args...]
Dim args, i, cmd
Set args = WScript.Arguments
If args.Count = 0 Then WScript.Quit 2
For i = 0 To args.Count - 1
  cmd = cmd & " """ & args(i) & """"
Next
WScript.Quit CreateObject("WScript.Shell").Run(Trim(cmd), 0, True)
