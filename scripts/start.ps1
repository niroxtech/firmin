# Démarre Firmin (interface http://127.0.0.1:8765, voix, missions).
Set-Location (Split-Path $PSScriptRoot -Parent)
# Déjà lancé ? (double-clic sur le raccourci) : on ouvre juste l'interface, pas de 2e Firmin
try {
  $h = Invoke-WebRequest http://127.0.0.1:8765/api/health -UseBasicParsing -TimeoutSec 2
  if ($h.StatusCode -eq 200) { Start-Process http://127.0.0.1:8765/; exit 0 }
} catch { }
if (-not (Get-Process ollama -ErrorAction SilentlyContinue)) {
  $o = Get-Command ollama -ErrorAction SilentlyContinue
  $exe = if ($o) { $o.Source } else { Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe" }
  if (Test-Path $exe) { Start-Process -WindowStyle Hidden $exe -ArgumentList "serve"; Start-Sleep 2 }
}
# La sortie est aussi copiée dans logs\console.txt (diagnostic à distance), tout en restant affichée ici.
$logs = Join-Path $env:LOCALAPPDATA "Firmin\logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$env:PYTHONUNBUFFERED = "1"
$env:PYTHONIOENCODING = "utf-8"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }   # PowerShell ISE : pas de vraie console
# un fichier par lancement (jamais verrouillé par une ancienne fenêtre), on garde les 5 derniers
$console = Join-Path $logs ("console-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".txt")
Get-ChildItem $logs -Filter "console-*.txt" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending |
  Select-Object -Skip 4 | Remove-Item -ErrorAction SilentlyContinue
& .\.venv\Scripts\python.exe -m firmin serve @args 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $console
