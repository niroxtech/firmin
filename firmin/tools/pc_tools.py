"""Pilotage du PC au-delà des applis : fenêtres, paramètres Windows, capture d'écran, presse-papiers, minuteurs,
verrouillage / veille / arrêt, processus. Tout est local et gratuit ; les actions qui ferment ou arrêtent quelque
chose demandent confirmation."""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from ..security.permissions import Level
from .base import Tool, ToolContext, ToolRegistry, ToolResult, i, params, s

IS_WIN = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WIN else 0

# --------------------------------------------------------------------------- paramètres Windows
SETTINGS = {
    "wifi": "network-wifi", "wi-fi": "network-wifi", "réseau": "network-status", "internet": "network-status",
    "bluetooth": "bluetooth", "son": "sound", "audio": "sound", "affichage": "display", "écran": "display",
    "écrans": "display", "luminosité": "display", "nuit": "nightlight", "fond d'écran": "personalization-background",
    "thème": "themes", "couleurs": "colors", "mode sombre": "colors", "notifications": "notifications",
    "ne pas déranger": "quiethours", "concentration": "quiethours", "alimentation": "powersleep",
    "batterie": "batterysaver", "veille": "powersleep", "stockage": "storagesense", "applications": "appsfeatures",
    "applis": "appsfeatures", "démarrage": "startupapps", "applications par défaut": "defaultapps",
    "mises à jour": "windowsupdate", "mise à jour": "windowsupdate", "windows update": "windowsupdate",
    "souris": "mousetouchpad", "clavier": "typing", "langue": "regionlanguage", "heure": "dateandtime",
    "date": "dateandtime", "confidentialité": "privacy", "micro": "privacy-microphone", "microphone": "privacy-microphone",
    "caméra": "privacy-webcam", "imprimantes": "printers", "périphériques": "devices", "comptes": "yourinfo",
    "sécurité": "windowsdefender", "antivirus": "windowsdefender", "vpn": "network-vpn", "proxy": "network-proxy",
    "projection": "project", "multitâche": "multitasking", "jeux": "gaming-gamebar", "accessibilité": "easeofaccess",
    "à propos": "about", "système": "about",
}


def _norm(x: str) -> str:
    return " ".join(re.sub(r"[^\w' -]", " ", (x or "").lower()).split())


def _settings_uri(page: str) -> str | None:
    p = _norm(page).removeprefix("paramètres ").removeprefix("réglages ").strip()
    if not p:
        return "ms-settings:"
    if p in SETTINGS:
        return "ms-settings:" + SETTINGS[p]
    for k in sorted(SETTINGS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(k)}\b", p):
            return "ms-settings:" + SETTINGS[k]
    return None


def open_settings(ctx: ToolContext, page: str = "") -> ToolResult:
    uri = _settings_uri(page)
    if not uri:
        return ToolResult(False, error=f"Page de paramètres inconnue : {page}. Pages : " + ", ".join(sorted(SETTINGS)))
    ctx.services.launcher(uri)
    return ToolResult(True, f"Paramètres ouverts ({uri})")


# --------------------------------------------------------------------------- fenêtres
def _windows() -> list[tuple[int, str, str]]:
    """(handle, titre, processus) des fenêtres visibles avec un titre."""
    if not IS_WIN:
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    out: list[tuple[int, str, str]] = []
    try:
        import psutil
    except ImportError:
        psutil = None

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4):        # pas les fenêtres « possédées »
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                proc = ""
                if psutil:
                    try:
                        proc = psutil.Process(pid.value).name()
                    except Exception:
                        pass
                if buf.value not in ("Program Manager", "Paramètres") or proc:
                    out.append((int(hwnd), buf.value, proc))
        return True
    user32.EnumWindows(cb, 0)
    return out


def _find_window(name: str, wins) -> tuple[int, str, str] | None:
    n = _norm(name)
    if not n:
        return None
    best, score = None, 0
    for w in wins:
        title, proc = _norm(w[1]), _norm(w[2]).removesuffix(".exe")
        sc = 3 if n == proc else 2 if n in title.split(" - ")[-1] or n == title else 1 if (n in title or n in proc) else 0
        if sc > score:
            best, score = w, sc
    return best


def list_windows(ctx: ToolContext) -> ToolResult:
    wins = getattr(ctx.services, "windows", None) or _windows
    return ToolResult(True, [{"titre": t, "appli": p} for _, t, p in wins()][:40])


WIN_ACTIONS = {"focus": 9, "minimize": 6, "maximize": 3, "restore": 9, "close": None}


def window_action(ctx: ToolContext, name: str, action: str = "focus") -> ToolResult:
    if action not in WIN_ACTIONS and action != "minimize_all":
        return ToolResult(False, error=f"Action inconnue : {action}")
    if not IS_WIN:
        return ToolResult(False, error="Disponible seulement sous Windows")
    import ctypes
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    if action == "minimize_all":                       # Win+D : afficher le bureau
        for vk, up in ((0x5B, 0), (0x44, 0), (0x44, 2), (0x5B, 2)):
            user32.keybd_event(vk, 0, up, 0)
        return ToolResult(True, "Bureau affiché")
    w = _find_window(name, _windows())
    if not w:
        return ToolResult(False, error=f"Aucune fenêtre ouverte pour « {name} »")
    hwnd = w[0]
    if action == "close":
        user32.PostMessageW(hwnd, 0x0010, 0, 0)        # WM_CLOSE : l'appli peut demander d'enregistrer
    else:
        user32.ShowWindow(hwnd, WIN_ACTIONS[action])
        if action in ("focus", "restore", "maximize"):
            user32.keybd_event(0x12, 0, 0, 0)          # Alt : autorise le passage au premier plan
            user32.SetForegroundWindow(hwnd)
            user32.keybd_event(0x12, 0, 2, 0)
    return ToolResult(True, f"{action} : {w[1]}")


# --------------------------------------------------------------------------- capture, presse-papiers
def _ps(cmd: str, timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)


def screenshot(ctx: ToolContext, open_it: str = "oui") -> ToolResult:
    folder = Path.home() / "Pictures" / "Firmin"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"capture-{datetime.now():%Y%m%d-%H%M%S}.png"
    try:
        from PIL import ImageGrab
        ImageGrab.grab(all_screens=True).save(path)
    except Exception:
        if not IS_WIN:
            return ToolResult(False, error="Capture indisponible")
        r = _ps("Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
                "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
                "$g=[System.Drawing.Graphics]::FromImage($i);$g.CopyFromScreen($b.Left,$b.Top,0,0,$i.Size);"
                f"$i.Save('{path}')")
        if r.returncode or not path.exists():
            return ToolResult(False, error="Capture impossible : " + (r.stderr or "")[:200])
    if str(open_it).lower() in ("oui", "true", "1", "yes"):
        ctx.services.launcher(str(path))
    return ToolResult(True, {"fichier": str(path)})


def clipboard(ctx: ToolContext, action: str = "read", text: str = "") -> ToolResult:
    if not IS_WIN:
        return ToolResult(False, error="Disponible seulement sous Windows")
    if action == "write":
        r = subprocess.run(["clip"], input=text.encode("utf-16-le"), capture_output=True, timeout=10,
                           creationflags=NO_WINDOW)
        return ToolResult(r.returncode == 0, "Copié", error="Copie impossible" if r.returncode else "")
    r = _ps("Get-Clipboard -Raw")
    return ToolResult(True, (r.stdout or "").strip()[:4000] or "(presse-papiers vide)")


# --------------------------------------------------------------------------- minuteurs
_timers: dict[int, tuple[threading.Timer, float, str]] = {}
_tid = [0]


def set_timer(ctx: ToolContext, minutes: float = 0, seconds: int = 0, label: str = "") -> ToolResult:
    delay = float(minutes or 0) * 60 + int(seconds or 0)
    if delay <= 0 or delay > 24 * 3600:
        return ToolResult(False, error="Durée entre 1 seconde et 24 heures")
    _tid[0] += 1
    tid = _tid[0]
    msg = f"Monsieur, {label}." if label else "Monsieur, le minuteur est terminé."

    def ring():
        _timers.pop(tid, None)
        ctx.services.events.persist(f"timer:{tid}", None)
        ctx.services.notifier.notify(msg, title="Minuteur", source="minuteur", speak=True,
                                     value=label[:20] if label else "Terminé")
        ctx.services.events.emit("tool", name="set_timer", args={"label": label}, phase="ring")
    t = threading.Timer(delay, ring)
    t.daemon = True
    t.start()
    _timers[tid] = (t, time.time() + delay, label)
    # le compte à rebours reste sur l'écran de Firmin jusqu'à la fin
    ctx.services.events.persist(f"timer:{tid}", {"kind": "timer", "title": label or "Minuteur", "value": "",
                                                 "detail": "Minuteur en cours", "icon": "timer",
                                                 "until": time.time() + delay})
    return ToolResult(True, {"minuteur": tid, "dans_secondes": int(delay), "pour": label})


def list_timers(ctx: ToolContext, cancel: str = "") -> ToolResult:
    if cancel:
        n = 0
        for tid, (t, _, label) in list(_timers.items()):
            if cancel in ("tous", "all", str(tid)) or (label and _norm(cancel) in _norm(label)):
                t.cancel()
                _timers.pop(tid, None)
                ctx.services.events.persist(f"timer:{tid}", None)
                n += 1
        return ToolResult(True, f"{n} minuteur(s) annulé(s)")
    now = time.time()
    return ToolResult(True, [{"id": k, "pour": lb, "reste_s": int(end - now)} for k, (_, end, lb) in _timers.items()])


# --------------------------------------------------------------------------- alimentation
POWER = {"lock": "rundll32.exe user32.dll,LockWorkStation", "sleep": "rundll32.exe powrprof.dll,SetSuspendState 0,1,0",
         "restart": "shutdown /r /t 60", "shutdown": "shutdown /s /t 60", "cancel": "shutdown /a"}


def power(ctx: ToolContext, action: str) -> ToolResult:
    cmd = POWER.get(action)
    if not cmd:
        return ToolResult(False, error=f"Action inconnue : {action}")
    if not IS_WIN:
        return ToolResult(False, error="Disponible seulement sous Windows")
    subprocess.Popen(cmd, shell=True, creationflags=NO_WINDOW)
    extra = " dans 60 secondes (dites « annule l'arrêt » pour l'empêcher)" if action in ("restart", "shutdown") else ""
    return ToolResult(True, f"{action}{extra}")


def _level_power(ctx: ToolContext, a: dict) -> int:
    return Level.SAFE if a.get("action") in ("lock", "cancel") else Level.CONFIRM


# --------------------------------------------------------------------------- processus
def processes(ctx: ToolContext, sort: str = "memory") -> ToolResult:
    import psutil
    procs = {}
    for p in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
        try:
            n = p.info["name"] or "?"
            m = (p.info["memory_info"].rss if p.info["memory_info"] else 0) / 2**20
            cur = procs.setdefault(n, [0, 0.0, 0])
            cur[0] += 1
            cur[1] += m
            cur[2] += p.info["cpu_percent"] or 0
        except Exception:
            continue
    key = 2 if sort == "cpu" else 1
    top = sorted(procs.items(), key=lambda kv: -kv[1][key])[:15]
    return ToolResult(True, [{"nom": n, "instances": c, "ram_mo": round(m), "cpu_pct": round(cpu, 1)}
                             for n, (c, m, cpu) in top])


PROTECTED = {"system", "csrss.exe", "wininit.exe", "winlogon.exe", "lsass.exe", "services.exe", "smss.exe",
             "svchost.exe", "explorer.exe", "dwm.exe", "python.exe", "pythonw.exe", "ollama.exe", "ollama app.exe"}


def kill_app(ctx: ToolContext, name: str) -> ToolResult:
    import psutil
    n = _norm(name).removesuffix(".exe")
    if not n:
        return ToolResult(False, error="Nom manquant")
    hits = [p for p in psutil.process_iter(["name"]) if _norm(p.info["name"] or "").removesuffix(".exe") == n]
    if not hits:
        return ToolResult(False, error=f"Aucun processus « {name} »")
    if (hits[0].info["name"] or "").lower() in PROTECTED:
        return ToolResult(False, error="Processus système ou de Firmin : refusé", status="denied")
    for p in hits:
        try:
            p.terminate()
        except Exception:
            pass
    return ToolResult(True, f"{len(hits)} processus « {hits[0].info['name']} » fermés")


# --------------------------------------------------------------------------- messageries (ouvre, n'envoie JAMAIS)
def open_chat(ctx: ToolContext, app: str, contact: str = "", text: str = "") -> ToolResult:
    """Ouvre une conversation, éventuellement avec un brouillon pré-rempli : c'est l'utilisateur qui appuie sur
    Envoyer. Firmin n'envoie aucun message à sa place."""
    from urllib.parse import quote
    a, c = _norm(app), (contact or "").strip().lstrip("@")
    if "telegram" in a or a == "tg":
        if c and re.fullmatch(r"[A-Za-z0-9_]{4,32}", c):
            uri = f"tg://resolve?domain={c}" + (f"&text={quote(text)}" if text else "")
        else:
            uri = f"tg://msg?text={quote(text)}" if text else "tg://"
    elif "whatsapp" in a:
        phone = re.sub(r"\D", "", c)
        uri = "whatsapp://send?" + "&".join(x for x in (f"phone={phone}" if phone else "",
                                                          f"text={quote(text)}" if text else "") if x) \
            if (phone or text) else "whatsapp:"
    elif "discord" in a:
        uri = "discord://"
    else:
        return ToolResult(False, error="Messageries gérées : Telegram, WhatsApp, Discord")
    ctx.services.launcher(uri)
    return ToolResult(True, "Conversation ouverte" + (" avec le brouillon : à vous d'appuyer sur Envoyer" if text else ""))


# --------------------------------------------------------------------------- affichage sur l'écran mural
ICONS = ["sun", "partly", "cloud", "fog", "rain", "snow", "storm"]


def show_on_screen(ctx: ToolContext, title: str, value: str = "", detail: str = "", seconds: int = 12,
                   icon: str = "") -> ToolResult:
    """Petite fenêtre sobre sur l'écran de Firmin : un titre, une valeur en grand, une ligne de détail."""
    title, value, detail = (title or "")[:40], (value or "")[:40], (detail or "")[:90]
    if not (title or value):
        return ToolResult(False, error="Rien à afficher")
    ctx.services.events.emit("display", title=title, value=value, detail=detail, icon=icon if icon in ICONS else "",
                             seconds=max(4, min(int(seconds or 12), 60)))
    return ToolResult(True, "Affiché à l'écran")


def recent_notifications(ctx: ToolContext, hours: int = 12) -> ToolResult:
    items = ctx.services.notifier.since(max(1, int(hours or 12)) * 3600)
    return ToolResult(True, [{"heure": datetime.fromtimestamp(x["ts"]).strftime("%H:%M"), "source": x["source"],
                              "message": x["message"], "dite": x["spoken"]} for x in items][-20:]
                      or "Aucune annonce récente.")


def register(reg: ToolRegistry) -> None:
    reg.register(Tool("recent_notifications", "Annonces récentes (clients, minuteurs, rappels), y compris celles "
                      "seulement affichées la nuit : pour « quoi de neuf ? », « j'ai raté quelque chose ? ».",
                      params([], hours=i("Sur combien d'heures, défaut 12")), recent_notifications, Level.SAFE,
                      lambda a: "Annonces récentes", "general"))
    reg.register(Tool("show_on_screen", "Affiche une info sur l'écran de Firmin dans une petite fenêtre sobre "
                      "(titre court, valeur en grand, détail d'une ligne). À utiliser quand on te dit « affiche-moi… » "
                      "ou « montre-moi… ». Peu d'infos : l'essentiel seulement.",
                      params(["title"], title=s("Titre court, ex. « Bitcoin »"), value=s("Valeur en grand, ex. « 97 450 $ »"),
                             detail=s("Une ligne, facultative"), seconds=i("Durée d'affichage, défaut 12 s"),
                             icon=s("Pictogramme météo facultatif", ICONS)),
                      show_on_screen, Level.SAFE, lambda a: f"Afficher : {a.get('title')}", "general"))
    reg.register(Tool("open_chat", "Ouvre Telegram (pseudo @…), WhatsApp (numéro) ou Discord, avec un brouillon "
                      "facultatif. N'ENVOIE RIEN : l'utilisateur relit et envoie lui-même.",
                      params(["app"], app=s("telegram, whatsapp ou discord"), contact=s("Pseudo Telegram ou numéro"),
                             text=s("Brouillon")), open_chat, Level.SAFE,
                      lambda a: f"Ouvrir {a.get('app')} {a.get('contact', '')}", "windows", mission_allowed=False))
    reg.register(Tool("open_settings", "Ouvre une page des paramètres Windows (wifi, bluetooth, son, affichage, "
                      "mises à jour, notifications, batterie, stockage, applis par défaut…).",
                      params([], page=s("Page en français, ex. « bluetooth »")), open_settings, Level.SAFE,
                      lambda a: f"Paramètres : {a.get('page', '')}", "windows", mission_allowed=False))
    reg.register(Tool("list_windows", "Fenêtres ouvertes en ce moment (titre et appli).", params(), list_windows,
                      Level.SAFE, lambda a: "Lister les fenêtres", "windows"))
    reg.register(Tool("window_action", "Agit sur une fenêtre ouverte : focus (mettre devant), minimize, maximize, "
                      "restore, close (fermer), minimize_all (afficher le bureau).",
                      params(["action"], name=s("Appli ou titre de la fenêtre"), action=s("Action", list(WIN_ACTIONS) + ["minimize_all"])),
                      window_action, lambda c, a: Level.CONFIRM if a.get("action") == "close" else Level.SAFE,
                      lambda a: f"Fenêtre {a.get('name', '')} : {a.get('action')}", "windows", mission_allowed=False))
    reg.register(Tool("screenshot", "Capture d'écran de tous les écrans, enregistrée dans Images\\Firmin.",
                      params([], open_it=s("« oui » pour l'afficher ensuite")), screenshot, Level.SAFE,
                      lambda a: "Capture d'écran", "windows", mission_allowed=False))
    reg.register(Tool("clipboard", "Lit (read) ou remplit (write) le presse-papiers.",
                      params([], action=s("read ou write", ["read", "write"]), text=s("Texte à copier")),
                      clipboard, Level.SAFE, lambda a: f"Presse-papiers : {a.get('action', 'read')}", "windows",
                      mission_allowed=False))
    reg.register(Tool("set_timer", "Minuteur / rappel dans X minutes : Firmin le dira à voix haute à la fin.",
                      params([], minutes=i("Minutes"), seconds=i("Secondes"), label=s("Pour quoi (« sortir le gâteau »)")),
                      set_timer, Level.SAFE, lambda a: f"Minuteur {a.get('minutes', 0)} min {a.get('label', '')}",
                      "general"))
    reg.register(Tool("list_timers", "Minuteurs en cours ; cancel=« tous », un numéro ou un nom pour annuler.",
                      params([], cancel=s("À annuler")), list_timers, Level.SAFE, lambda a: "Minuteurs", "general"))
    reg.register(Tool("power", "Verrouiller (lock), mettre en veille (sleep), redémarrer (restart), éteindre "
                      "(shutdown, dans 60 s) ou annuler l'arrêt (cancel).",
                      params(["action"], action=s("Action", list(POWER))), power, _level_power,
                      lambda a: f"Alimentation : {a.get('action')}", "windows", mission_allowed=False))
    reg.register(Tool("processes", "Programmes qui tournent et ce qu'ils consomment (RAM ou CPU).",
                      params([], sort=s("memory ou cpu", ["memory", "cpu"])), processes, Level.SAFE,
                      lambda a: "Processus", "windows"))
    reg.register(Tool("kill_app", "Force la fermeture d'un programme bloqué (nom du processus, ex. chrome).",
                      params(["name"], name=s("Nom du programme")), kill_app, Level.CONFIRM,
                      lambda a: f"Forcer la fermeture de {a.get('name')}", "windows", mission_allowed=False))
