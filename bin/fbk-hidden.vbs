' Hidden launcher for the FBK scheduled tasks.
' powershell.exe -WindowStyle Hidden still flashes a console window, because the
' console is created before PowerShell hides it. wscript has no console: this runs
' the given command line with window style 0 (hidden), waits for it, and returns
' its exit code so Task Scheduler still reports failures.
' Optional --delay N (seconds) staggers tasks that Task Scheduler would otherwise
' start together, e.g. missed runs caught up after resume from sleep.
' Usage: wscript.exe //B //NoLogo fbk-hidden.vbs [--delay N] <program> [args...]
Dim args, i, first, cmd
Set args = WScript.Arguments
first = 0
If args.Count >= 2 Then
  If args(0) = "--delay" Then
    If Not IsNumeric(args(1)) Then WScript.Quit 2
    WScript.Sleep CLng(args(1)) * 1000
    first = 2
  End If
End If
If args.Count <= first Then WScript.Quit 2
For i = first To args.Count - 1
  cmd = cmd & " """ & args(i) & """"
Next
WScript.Quit CreateObject("WScript.Shell").Run(Trim(cmd), 0, True)
