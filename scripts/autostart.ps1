# Lance Firmin automatiquement à l'ouverture de session (dans VOTRE session, pour avoir accès au micro
# et à l'enceinte — un service Windows n'y a pas accès). Usage : scripts\autostart.ps1 [-Remove]
param([switch]$Remove)
$root = Split-Path $PSScriptRoot -Parent
$startup = [Environment]::GetFolderPath("Startup")
$lnk = Join-Path $startup "Firmin.lnk"
if ($Remove) { Remove-Item $lnk -ErrorAction SilentlyContinue; Write-Host "Démarrage automatique retiré."; exit 0 }
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($lnk)
$s.TargetPath = "powershell.exe"
$s.Arguments = "-WindowStyle Minimized -ExecutionPolicy Bypass -File `"$root\scripts\start.ps1`" --no-browser"
$s.WorkingDirectory = $root
$s.Save()
Write-Host "Firmin démarrera à l'ouverture de session : $lnk"
