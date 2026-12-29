"""Contrôle de Windows : applications, URL, commandes et scripts (sous permissions strictes)."""
from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..security.guard import classify_command
from ..security.permissions import Level
from .base import Tool, ToolContext, ToolRegistry, ToolResult, i, params, s

IS_WIN = sys.platform == "win32"
SAFE_NAME = re.compile(r"^[\w .\-()]+$", re.UNICODE)

# Alias français -> exécutables Windows courants
APP_ALIASES = {
    "bloc-notes": "notepad", "bloc notes": "notepad", "calculatrice": "calc", "explorateur": "explorer",
    "navigateur": "msedge", "edge": "msedge", "vs code": "code", "visual studio code": "code",
    "terminal": "wt", "paramètres": "ms-settings:", "spotify": "spotify:", "musique": "spotify:",
    "deezer": "deezer:", "netflix": "netflix:", "discord": "discord:", "steam": "steam:",
    "whatsapp": "whatsapp:", "teams": "msteams:", "outlook": "outlook:", "mail": "outlookmail:", "word": "winword", "excel": "excel", "powerpoint": "powerpnt",
}


def _launchable(target: str) -> bool:
    """Existe-t-il quelque chose à lancer sous ce nom ? (chemin, PATH, « App Paths » du registre, lien « x: »)"""
    import shutil
    if target.lower().startswith("shell:") or Path(target).exists():
        return True
    if target.endswith(":") or re.match(r"^[a-z][\w\-.]*:", target, re.I) and not re.match(r"^[a-z]:\\", target, re.I):
        return uri_registered(target.split(":")[0] + ":")
    if shutil.which(target) or shutil.which(target + ".exe"):
        return True
    try:
        import winreg
        exe = target if target.lower().endswith(".exe") else target + ".exe"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                winreg.CloseKey(winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe))
                return True
            except OSError:
                pass
    except ImportError:
        pass
    return False


def default_launcher(target: str) -> None:
    if IS_WIN:
        if re.match(r"^https?://", target):
            import webbrowser
            webbrowser.open(target)
            return
        # « start » de cmd : lancement par l'interpréteur de Windows, dans son propre processus, au premier plan.
        # (os.startfile appelé depuis un fil secondaire de Firmin ne montrait rien : calculatrice invisible.)
        if '"' in target:
            raise ValueError("Nom invalide")
        if not _launchable(target):            # « start » n'échoue pas : il ouvrirait une fenêtre d'erreur
            raise FileNotFoundError(2, "introuvable", target)
        subprocess.Popen(f'cmd /c start "" "{target}"', creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _app(name: str) -> str:
    n = name.strip().lower()
    return APP_ALIASES.get(n, n)


WEB_FALLBACK = {"spotify:": "https://open.spotify.com/", "deezer:": "https://www.deezer.com/",
                "netflix:": "https://www.netflix.com/", "discord:": "https://discord.com/app",
                "whatsapp:": "https://web.whatsapp.com/", "msteams:": "https://teams.microsoft.com/"}


# liens gérés par des applis du Store : la clé du registre n'a pas de commande d'ouverture, mais « start » marche
STORE_SCHEMES = {"whatsapp": "WhatsAppDesktop", "outlookmail": "OutlookForWindows", "msteams": "MSTeams",
                 "xbox": "GamingApp", "tradingview": "TradingView"}


def installed_store(scheme: str) -> bool:
    pkg = STORE_SCHEMES.get(scheme, "")
    root = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
    try:
        return bool(pkg) and any(pkg.lower() in p.name.lower() for p in root.iterdir())
    except OSError:
        return False


def uri_registered(uri: str) -> bool:
    """Un lien « spotify: » n'est utilisable que si une appli l'a enregistré. Sinon Windows ouvre la fenêtre
    « Rechercher une application » et l'appel reste BLOQUÉ (bug réel : Firmin figé en « réflexion »)."""
    if not IS_WIN or uri.lower().startswith("ms-"):   # liens intégrés à Windows (ms-settings:, ms-calculator:…)
        return True
    if uri.lower().rstrip(":") in STORE_SCHEMES and installed_store(uri.lower().rstrip(":")):
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, uri.rstrip(":")) as k:
            winreg.QueryValueEx(k, "URL Protocol")
        # une installation ratée laisse parfois la clé SANS commande d'ouverture : inutilisable
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, uri.rstrip(":") + r"\shell\open\command") as k:
                return bool(winreg.QueryValueEx(k, "")[0])
        except OSError:   # applis modernes : ouverture déléguée (DelegateExecute) au lieu d'une commande
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, uri.rstrip(":") + r"\shell\open") as k:
                return bool(winreg.QueryValueEx(k, "DelegateExecute")[0])
    except OSError:
        return False


def _launch(ctx: ToolContext, target: str, timeout: float = 3.0) -> None:
    """Lance sans jamais bloquer le tour de parole : au-delà de `timeout`, on considère que c'est parti."""
    err: list[BaseException] = []

    def run():
        try:
            ctx.services.launcher(target)
        except BaseException as e:   # noqa: BLE001
            err.append(e)
    th = threading.Thread(target=run, daemon=True, name="firmin-launch")
    th.start()
    th.join(timeout)
    if err:
        raise err[0]


def installed_exe(app: str) -> str | None:
    """Exécutable d'une appli installée hors PATH (ex. Spotify : %APPDATA%\\Spotify\\Spotify.exe), ou lien
    « shell:AppsFolder » pour la version du Microsoft Store."""
    key = app.rstrip(":").lower()
    if not IS_WIN or key not in ("spotify",):
        return None
    for base in (os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")):
        exe = Path(base) / "Spotify" / "Spotify.exe"
        if base and exe.exists():
            return str(exe)
    store = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
    if store.exists() and any(store.glob("SpotifyAB.SpotifyMusic_*")):
        pkg = next(store.glob("SpotifyAB.SpotifyMusic_*")).name
        return f"shell:AppsFolder\\{pkg}!Spotify"
    return None


def _shortcuts(ctx: ToolContext):
    idx = getattr(ctx.services, "shortcuts", None)
    if idx is None and IS_WIN:
        from . import shortcuts
        idx = shortcuts.index(ctx.services.settings)
    return idx


def _open_shortcut(ctx: ToolContext, sc) -> ToolResult:
    _launch(ctx, sc.path)
    return ToolResult(True, f"Application lancée : {sc.name}")


def open_app(ctx: ToolContext, name: str) -> ToolResult:
    # 1) les raccourcis de l'utilisateur (menu Démarrer, bureau, sites installés en appli) : par leur nom
    idx = _shortcuts(ctx)
    if idx is not None and name.strip().lower() not in APP_ALIASES:
        sc = idx.find(name, strict=True)
        if sc:
            return _open_shortcut(ctx, sc)
    app = _app(name)
    if idx is not None and " " in app.strip() and not app.endswith(":") and not installed_exe(app):
        sc = idx.find(name)                      # plusieurs mots : ce n'est pas un exécutable, c'est un nom d'appli
        if sc:
            return _open_shortcut(ctx, sc)
    if not SAFE_NAME.match(app) and not app.endswith(":"):
        sc = idx.find(name) if idx is not None else None
        if sc:
            return _open_shortcut(ctx, sc)
        return ToolResult(False, error="Nom d'application invalide", status="denied")
    candidates = [app] if app.endswith(":") else [app, app + ":"]
    exe = installed_exe(app)
    if exe:
        candidates.insert(0, exe)
    for target in candidates:
        if target.endswith(":") and not uri_registered(target):
            continue
        try:
            _launch(ctx, target)
            return ToolResult(True, f"Application lancée : {target}")
        except (FileNotFoundError, OSError):
            continue
    sc = idx.find(name) if idx is not None else None      # « mon gestionnaire photo » → « Photo Studio »
    if sc:
        return _open_shortcut(ctx, sc)
    web = WEB_FALLBACK.get(app if app.endswith(":") else app + ":")
    if web:
        _launch(ctx, web)
        return ToolResult(True, {"message": f"{name} n'est pas installé : version web ouverte", "url": web})
    return ToolResult(False, error=f"Application « {name} » introuvable sur ce PC. Ne la remplace pas par "
                                   "une autre appli : dis-le simplement.")


def list_apps(ctx: ToolContext, web_only: str = "") -> ToolResult:
    idx = _shortcuts(ctx)
    if idx is None:
        return ToolResult(True, "Liste des raccourcis disponible sous Windows uniquement.")
    web = str(web_only).lower() in ("oui", "true", "1", "yes")
    out = {"applis_web": idx.names(web_only=True)}
    if not web:
        out.update(toutes=idx.names(), favoris=idx.names(kind="bookmark")[:80])
    return ToolResult(True, out)


def open_url(ctx: ToolContext, url: str) -> ToolResult:
    if not re.match(r"^https?://", url):
        return ToolResult(False, error="Seules les URL http(s) sont autorisées", status="denied")
    ctx.services.launcher(url)
    return ToolResult(True, f"Ouvert : {url}")


def open_path(ctx: ToolContext, path: str) -> ToolResult:
    try:
        p = ctx.services.guard.resolve(path, must_exist=True)
    except FileNotFoundError:
        # le modèle prend parfois une appli pour un chemin (« photo studio ») : on cherche par le nom, appli d'abord
        idx = _shortcuts(ctx)
        if idx is not None and not re.search(r"[\\/:]", path):
            sc = idx.find(path, strict=True) or idx.find(path)
            if sc:
                return _open_shortcut(ctx, sc)
        raise
    ctx.services.launcher(str(p))
    return ToolResult(True, f"Ouvert : {p}")


def _shell_cmd(command: str) -> list[str]:
    if IS_WIN:
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command]
    return ["/bin/bash", "-lc", command]


def _run(ctx: ToolContext, argv: list[str], cwd: Path) -> ToolResult:
    timeout = ctx.services.settings.get("security.script_timeout_s", 120)
    try:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return ToolResult(False, error=f"Délai dépassé ({timeout} s)", status="error")
    out = {"returncode": proc.returncode, "stdout": proc.stdout[-8000:], "stderr": proc.stderr[-4000:]}
    return ToolResult(proc.returncode == 0, out, error="" if proc.returncode == 0 else f"Code retour {proc.returncode}",
                      status="ok" if proc.returncode == 0 else "error")


def run_command(ctx: ToolContext, command: str, cwd: str = "") -> ToolResult:
    if not ctx.services.settings.get("security.scripts_enabled", True):
        return ToolResult(False, error="L'exécution de commandes est désactivée dans la configuration.", status="denied")
    workdir = ctx.services.guard.resolve(cwd, must_exist=True) if cwd else ctx.services.settings.workspace
    return _run(ctx, _shell_cmd(command), workdir)


SCRIPT_RUNNERS = {".ps1": ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"],
                  ".py": [sys.executable], ".bat": ["cmd.exe", "/c"], ".cmd": ["cmd.exe", "/c"], ".sh": ["/bin/bash"]}


def run_script(ctx: ToolContext, path: str) -> ToolResult:
    if not ctx.services.settings.get("security.scripts_enabled", True):
        return ToolResult(False, error="L'exécution de scripts est désactivée.", status="denied")
    p = ctx.services.guard.resolve(path, must_exist=True)
    runner = SCRIPT_RUNNERS.get(p.suffix.lower())
    if not runner:
        return ToolResult(False, error=f"Type de script non pris en charge : {p.suffix}", status="error")
    return _run(ctx, runner + [str(p)], p.parent)


def system_info(ctx: ToolContext) -> ToolResult:
    from ..llm.hardware import audit_hardware
    hw = audit_hardware(ctx.services.settings.home, include_audio=False)
    try:
        import psutil
        hw["cpu_percent"] = psutil.cpu_percent(interval=0.3)
        bat = psutil.sensors_battery()
        if bat:
            hw["battery"] = {"percent": bat.percent, "plugged": bat.power_plugged}
    except Exception:
        pass
    return ToolResult(True, hw)


def current_time(ctx: ToolContext) -> ToolResult:
    tz = ctx.services.settings.get("assistant.timezone", "Europe/Paris")
    try:
        now = datetime.now(ZoneInfo(tz))
    except Exception:
        now = datetime.now()
    return ToolResult(True, {"datetime": now.isoformat(timespec="minutes"), "weekday": now.strftime("%A"),
                             "timezone": tz})


# ------------------------------------------------------------------ niveaux dynamiques
# outils système puissants : toujours confirmés, même avec l'accès total
RISKY_APPS = {"regedit", "cmd", "powershell", "pwsh", "wt", "mmc", "gpedit.msc", "diskmgmt.msc", "taskschd.msc",
              "compmgmt.msc", "services.msc", "secpol.msc", "msconfig"}


def _level_app(ctx: ToolContext, a: dict) -> int:
    name = _app(a.get("name", "")).rstrip(":").lower()
    if ctx.services.settings.get("security.open_any_app", True) and name not in RISKY_APPS:
        return Level.SAFE
    allow = {x.lower() for x in ctx.services.settings.get("security.app_allowlist", [])}
    name = a.get("name", "").strip().lower()
    return Level.SAFE if {name, _app(name), _app(name).rstrip(":")} & allow else Level.CONFIRM


def _level_command(ctx: ToolContext, a: dict) -> int:
    if a.get("cwd"):
        ctx.services.guard.resolve(a["cwd"])
    cls = classify_command(a.get("command", ""))
    return {"forbidden": Level.FORBIDDEN, "sensitive": Level.SENSITIVE}.get(cls, Level.CONFIRM)


def _level_script(ctx: ToolContext, a: dict) -> int:
    p = ctx.services.guard.resolve(a.get("path", ""))
    try:
        body = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        body = ""
    cls = classify_command(body)
    return {"forbidden": Level.FORBIDDEN, "sensitive": Level.SENSITIVE}.get(cls, Level.CONFIRM)


# Seuls des documents et médias connus s'ouvrent sans confirmation : tout le reste (.hta, .lnk, .py, .scr…) peut
# exécuter du code, ou n'est pas identifiable.
OPEN_SAFE = set(""".txt .md .csv .log .json .pdf .docx .xlsx .pptx .odt .ods .odp .rtf .epub
.png .jpg .jpeg .gif .webp .bmp .tif .tiff .heic .mp3 .wav .flac .ogg .m4a .aac .mp4 .mkv .mov .avi .webm""".split())


def _level_path(ctx: ToolContext, a: dict) -> int:
    p = ctx.services.guard.resolve(a.get("path", ""))
    if not p.exists():                                  # nom d'appli pris pour un chemin : mêmes règles que open_app
        return _level_app(ctx, {"name": a.get("path", "")})
    return Level.SAFE if p.is_dir() or p.suffix.lower() in OPEN_SAFE else Level.CONFIRM


MEDIA_KEYS = {"volume_up": 0xAF, "volume_down": 0xAE, "mute": 0xAD, "play_pause": 0xB3, "next": 0xB0,
              "previous": 0xB1, "stop": 0xB2}


def default_media_key(vk: int) -> None:
    if not IS_WIN:
        raise OSError("touches multimédia disponibles seulement sous Windows")
    import ctypes
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, 2, 0)


def media_control(ctx: ToolContext, action: str, steps: int = 5) -> ToolResult:
    """Volume et lecture (Spotify, YouTube…) via les touches multimédia de Windows : instantané, aucune dépendance."""
    action = str(action or "").strip().lower()
    if action in ("pause", "play", "resume", "stop", "play_pause", "next", "previous", "now_playing"):
        # Spotify relié : on le pilote directement (pause vraie, pas une bascule)
        if "spotify" in (getattr(getattr(ctx.services, "tools", None), "tools", None) or {}):
            sp_action = {"play": "resume", "play_pause": None, "stop": "pause"}.get(action, action)
            try:
                from . import spotify
                sp = spotify.get(ctx.services.settings)
                if sp.connected:
                    if sp_action is None:
                        cur = sp.current()
                        sp_action = "pause" if cur and cur.get("playing") else "resume"
                    res = spotify.spotify_control(ctx, sp_action)
                    if res.ok or action != "now_playing":
                        return res
            except Exception:
                pass
        if action == "now_playing":
            return ToolResult(False, error="Je ne sais pas quel morceau joue (Spotify n'est pas relié).")
        action = {"pause": "play_pause", "play": "play_pause", "resume": "play_pause"}.get(action, action)
    vk = MEDIA_KEYS.get(action)
    if vk is None:
        return ToolResult(False, error=f"Action inconnue : {action}")
    press = getattr(ctx.services, "media_key", None) or default_media_key
    n = max(1, min(int(steps or 1), 25)) if action.startswith("volume") else 1
    for _ in range(n):
        press(vk)
    return ToolResult(True, f"{action} ×{n}")


def register(reg: ToolRegistry) -> None:
    reg.register(Tool("media_control", "Volume de l'ordinateur et contrôle de la lecture en cours (musique, vidéo). "
                      "Si l'outil spotify existe, l'utiliser pour TOUTE demande de musique ou de playlist. Actions : "
                      "volume_up, volume_down, mute, play_pause, next, previous, stop.",
                      params(["action"], action=s("Action", list(MEDIA_KEYS)),
                             steps=i("Crans de volume (1 cran = 2 %), défaut 5")),
                      media_control, Level.SAFE, lambda a: f"Multimédia : {a.get('action')}", "windows",
                      mission_allowed=False))
    reg.register(Tool("list_apps", "Liste les applis de l'utilisateur (raccourcis du menu Démarrer et du bureau, y "
                      "compris les sites installés comme applis). Pour savoir ce qu'est « mon appli X ».",
                      params([], web_only=s("« oui » : seulement les sites installés en appli")), list_apps,
                      Level.SAFE, lambda a: "Lister les applis", "windows"))
    reg.register(Tool("open_app", "Ouvre une application par son nom, y compris les sites installés en appli et "
                      "les raccourcis du bureau (ex. calc, chrome, Photo Studio, Notion).",
                      params(["name"], name=s("Nom de l'application")), open_app, _level_app,
                      lambda a: f"Ouvrir l'application {a.get('name')}", "windows", mission_allowed=False))
    reg.register(Tool("open_url", "Ouvre une page web dans le navigateur.", params(["url"], url=s("URL http(s)")),
                      open_url, Level.SAFE, lambda a: f"Ouvrir {a.get('url')}", "windows", mission_allowed=False))
    reg.register(Tool("open_path", "Ouvre un fichier ou dossier autorisé avec l'application par défaut.",
                      params(["path"], path=s("Chemin")), open_path, _level_path,
                      lambda a: f"Ouvrir {a.get('path')}", "windows", mission_allowed=False))
    reg.register(Tool("run_command", "Exécute une commande PowerShell. Toujours soumis à confirmation ; "
                      "les commandes sensibles exigent une autorisation explicite, les destructrices sont interdites.",
                      params(["command"], command=s("Commande PowerShell"), cwd=s("Dossier de travail")),
                      run_command, _level_command, lambda a: f"Exécuter : {a.get('command', '')[:200]}", "windows"))
    reg.register(Tool("run_script", "Lance un script (.ps1, .py, .bat) situé dans un dossier autorisé.",
                      params(["path"], path=s("Chemin du script")), run_script, _level_script,
                      lambda a: f"Lancer le script {a.get('path')}", "windows"))
    reg.register(Tool("system_info", "État du PC : CPU, RAM, GPU, disque, batterie.", params(), system_info,
                      Level.SAFE, category="windows"))
    reg.register(Tool("current_time", "Date et heure actuelles.", params(), current_time, Level.SAFE,
                      category="general"))
