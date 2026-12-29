# Installation de Firmin sur Windows 11 (PowerShell).
# Usage :  powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# Ne télécharge AUCUN modèle IA sans votre accord : l'étape modèles demande confirmation.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Step($t) { Write-Host "`n==> $t" -ForegroundColor White }

Step "Vérification de Python (3.11 à 3.13 recommandé)"
$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) { $python = "py"; $pyArgs = @("-3") } else { $python = "python"; $pyArgs = @() }
try { & $python @pyArgs --version } catch {
  Write-Host "Python introuvable. Installez-le : winget install Python.Python.3.12" -ForegroundColor Red; exit 1 }

Step "Environnement virtuel (.venv)"
if (-not (Test-Path .venv)) { & $python @pyArgs -m venv .venv }
$venvPy = ".\.venv\Scripts\python.exe"
& $venvPy -m pip install --upgrade pip | Out-Null

Step "Dépendances (noyau + voix + documents + Windows)"
& $venvPy -m pip install -e ".[voice,docs,windows,dev]"

Step "Ollama"
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
  Write-Host "Ollama n'est pas installé. Installation via winget (gratuit) :" -ForegroundColor Yellow
  Write-Host "    winget install Ollama.Ollama" -ForegroundColor Yellow
  $r = Read-Host "Lancer cette commande maintenant ? [o/N]"
  if ($r -match '^(o|oui|y)') { winget install Ollama.Ollama } else { Write-Host "Installez Ollama puis relancez ce script." }
}

Step "Audit matériel"
& $venvPy -m firmin audit

Step "Modèles IA locaux (confirmation demandée, tailles affichées)"
& $venvPy -m firmin models install

Step "Voix française masculine (Piper fr_FR-tom-medium, ~63 Mo)"
& $venvPy -m firmin voice download

Step "Diagnostic final"
& $venvPy -m firmin doctor
Write-Host "`nInstallation terminée. Démarrez Firmin avec : scripts\start.ps1" -ForegroundColor Green
