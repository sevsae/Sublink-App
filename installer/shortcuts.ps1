# Creates (or, with -Remove, deletes) the SubLink icons: Start menu, desktop, and start-with-Windows.
param([string]$Exe, [switch]$Remove)
$places = @{
    ([Environment]::GetFolderPath('Programs')) = ''
    ([Environment]::GetFolderPath('Desktop'))  = ''
    ([Environment]::GetFolderPath('Startup'))  = '--background'   # at sign-in: start quietly, no browser
}
$sh = New-Object -ComObject WScript.Shell
foreach ($dir in $places.Keys) {
    $lnk = Join-Path $dir 'SubLink.lnk'
    if ($Remove) { Remove-Item -LiteralPath $lnk -ErrorAction SilentlyContinue; continue }
    $s = $sh.CreateShortcut($lnk)
    $s.TargetPath = $Exe
    $s.Arguments = $places[$dir]
    $s.WorkingDirectory = Split-Path $Exe
    $s.Save()
}
