# Installe Firmin comme une appli : raccourcis Bureau + menu Démarrer avec son icône, lancement d'un double-clic
# (fenêtre réduite, pas de PowerShell à ouvrir). Option : démarrage automatique à l'ouverture de session.
# Usage : powershell -ExecutionPolicy Bypass -File scripts\install-app.ps1 [-Autostart] [-Remove]
param([switch]$Autostart, [switch]$Remove)
$root = Split-Path $PSScriptRoot -Parent
$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath("Desktop")
$menu = Join-Path ([Environment]::GetFolderPath("Programs")) "Firmin"
$startup = [Environment]::GetFolderPath("Startup")
$icon = Join-Path $root "assets\firmin.ico"

function Link($path, $target, $arguments, $workdir, $ico, $desc) {
  $s = $ws.CreateShortcut($path)
  $s.TargetPath = $target; $s.Arguments = $arguments; $s.WorkingDirectory = $workdir
  $s.WindowStyle = 7                                    # réduite : la console ne gêne pas
  if ($ico -and (Test-Path $ico)) { $s.IconLocation = $ico }
  $s.Description = $desc
  $s.Save()
  Write-Host "  + $path"
}

$links = @((Join-Path $desktop "Firmin.lnk"), (Join-Path $menu "Firmin.lnk"), (Join-Path $startup "Firmin.lnk"))
if ($Remove) {
  $links | ForEach-Object { Remove-Item $_ -ErrorAction SilentlyContinue }
  Remove-Item $menu -ErrorAction SilentlyContinue
  Write-Host "Raccourcis Firmin retirés (le dossier $root n'est pas touché)."; exit 0
}
New-Item -ItemType Directory -Force -Path $menu | Out-Null
$ps = "powershell.exe"
$firminArgs = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$root\scripts\start.ps1`""
Write-Host "Firmin :"
Link (Join-Path $desktop "Firmin.lnk") $ps $firminArgs $root $icon "Assistant Firmin"
Link (Join-Path $menu "Firmin.lnk") $ps $firminArgs $root $icon "Assistant Firmin"
if ($Autostart) {
  Write-Host "Démarrage automatique (ouverture de session) :"
  Link (Join-Path $startup "Firmin.lnk") $ps "$firminArgs --no-browser" $root $icon "Assistant Firmin"
}
Write-Host "`nTerminé. Double-cliquez sur Firmin (Bureau ou menu Démarrer)." -ForegroundColor Green
