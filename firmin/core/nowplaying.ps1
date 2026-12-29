# Lit la musique en cours dans Windows (sessions média : Spotify, navigateur, YouTube…) et écrit une ligne JSON
# toutes les 2 s sur la sortie. Lancé et lu par firmin/core/nowplaying.py. Aucune dépendance.
param([int]$Every = 2, [int]$Once = 0, [int]$Parent = 0)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
    $null = $task.Wait(5000)
    $task.Result
}
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$mgrType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]
$propType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties]
$mgr = Wait-Op ($mgrType::RequestAsync()) $mgrType
while ($true) {
    # Firmin fermé (Ctrl+C, fenêtre fermée) : on s'arrête aussi, au lieu de rester en arrière-plan
    if ($Parent -gt 0 -and -not (Get-Process -Id $Parent -ErrorAction SilentlyContinue)) { exit 0 }
    $out = @{ playing = $false; title = ''; artist = ''; album = ''; source = '' }
    try {
        $sessions = @($mgr.GetSessions())
        $cur = $mgr.GetCurrentSession()
        $pick = $sessions | Where-Object { [int]$_.GetPlaybackInfo().PlaybackStatus -eq 4 } | Select-Object -First 1
        if (-not $pick) { $pick = $cur }
        if ($pick) {
            $p = Wait-Op ($pick.TryGetMediaPropertiesAsync()) $propType
            $out.playing = ([int]$pick.GetPlaybackInfo().PlaybackStatus -eq 4)
            $out.title = [string]$p.Title; $out.artist = [string]$p.Artist; $out.album = [string]$p.AlbumTitle
            $out.source = [string]$pick.SourceAppUserModelId
        }
    } catch { $out.error = $_.Exception.Message }
    [Console]::Out.WriteLine(($out | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
    if ($Once) { break }
    Start-Sleep -Seconds $Every
}
