' Starts SubLink in the background (no window). Double-click to start it by hand.
Set sh = CreateObject("WScript.Shell")
dir = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
sh.Run """" & dir & "start-sublink.cmd""", 0, False
