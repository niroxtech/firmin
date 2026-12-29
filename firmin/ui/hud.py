"""Ouvre l'écran plein cadre de Firmin (/hud) sur un moniteur choisi (écran mural, écran portable…).

Sous Windows, chaque écran est repéré par sa position ET par l'identifiant de son moniteur (ex. « ABC1234 ») : `[ui] hud_screen` accepte un morceau de cet identifiant, un
nom « DISPLAY3 » ou un numéro (1, 2, 3…). Le navigateur (Chrome, sinon Edge) s'ouvre en mode application, plein
écran, avec un profil séparé : il n'impose rien à votre navigateur habituel.

`firmin hud --list` affiche les écrans ; `firmin hud` (re)lance l'affichage.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class Screen:
    index: int              # 1, 2, 3… de gauche à droite
    device: str             # \\.\DISPLAY3
    monitor_id: str         # MONITOR\ABC1234\{…}
    monitor_name: str       # « Moniteur PnP générique », « Dell »…
    x: int
    y: int
    width: int
    height: int
    primary: bool

    def label(self) -> str:
        short = self.monitor_id.split("\\")[1] if "\\" in self.monitor_id else self.monitor_id
        return (f"{self.index}. {self.device.replace(chr(92) * 2 + '.' + chr(92), '')} {short} « {self.monitor_name} » "
                f"{self.width}×{self.height} à ({self.x},{self.y}){' principal' if self.primary else ''}")


def list_screens() -> list[Screen]:
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDPIAware()          # vraies coordonnées en pixels, même avec une mise à l'échelle
    except Exception:
        pass

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32), ("DeviceString", wintypes.WCHAR * 128),
                    ("StateFlags", wintypes.DWORD), ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]

    found: list[tuple] = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                              wintypes.LPARAM)

    def cb(hmon, _hdc, _rect, _data):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            found.append((mi.szDevice, r.left, r.top, r.right - r.left, r.bottom - r.top, bool(mi.dwFlags & 1)))
        return 1

    user32.EnumDisplayMonitors(None, None, proc(cb), 0)
    screens = []
    for dev, x, y, w, h, primary in sorted(found, key=lambda f: (f[1], f[2])):
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        mid, mname = "", ""
        if user32.EnumDisplayDevicesW(dev, 0, ctypes.byref(dd), 0):
            mid, mname = dd.DeviceID, dd.DeviceString
        screens.append(Screen(len(screens) + 1, dev, mid, mname, x, y, w, h, primary))
    return screens


def find_screen(screens: list[Screen], spec: str | int | None) -> Screen | None:
    """L'écran demandé seulement (None s'il est débranché), sans repli."""
    spec = str(spec or "").strip()
    if not spec:
        return None
    for s in screens:
        if spec.isdigit():
            if s.index == int(spec):
                return s
            continue
        for part in [p.strip().lower() for p in spec.split(",") if p.strip()]:
            if part in s.monitor_id.lower() or part in s.device.lower() or part in s.monitor_name.lower():
                return s
    return None


def pick_screen(screens: list[Screen], spec: str | int | None) -> Screen | None:
    """Écran demandé ; à défaut, le dernier écran secondaire ; à défaut, l'écran principal."""
    if not screens:
        return None
    spec = str(spec or "").strip()
    if spec.isdigit():
        n = int(spec)
        for s in screens:
            if s.index == n:
                return s
    elif spec:
        for part in [p.strip().lower() for p in spec.split(",") if p.strip()]:
            for s in screens:
                if part in s.monitor_id.lower() or part in s.device.lower() or part in s.monitor_name.lower():
                    return s
        log.warning("Écran « %s » introuvable : écran secondaire par défaut", spec)
    secondary = [s for s in screens if not s.primary]
    return secondary[-1] if secondary else screens[0]


def find_browser(pref: str = "") -> str | None:
    if pref and Path(pref).exists():
        return pref
    pf, pf86, local = (os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"))
    for p in [Path(pf) / "Google/Chrome/Application/chrome.exe", Path(pf86) / "Google/Chrome/Application/chrome.exe",
              Path(local) / "Google/Chrome/Application/chrome.exe",
              Path(pf86) / "Microsoft/Edge/Application/msedge.exe", Path(pf) / "Microsoft/Edge/Application/msedge.exe"]:
        if str(p) and p.exists():
            return str(p)
    return None


def browser_args(browser: str, url: str, screen: Screen | None, profile: Path) -> list[str]:
    args = [browser, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disable-features=Translate,TranslateUI", "--disable-session-crashed-bubble", "--start-fullscreen",
            # sans carte graphique : la mémoire vidéo reste au modèle de langage (sinon réponses de 50 s)
            "--disable-gpu", "--disable-gpu-compositing"]
    if screen is not None:
        args += [f"--window-position={screen.x},{screen.y}", f"--window-size={screen.width},{screen.height}"]
    return args


def find_pwa(name: str = "Firmin") -> tuple[str, str] | None:
    """(profil Chrome, id) de l'appli Firmin installée (icône Firmin de la barre des tâches), d'après son raccourci
    dans le menu Démarrer « Applications Chrome ». None si elle n'est pas installée."""
    if sys.platform != "win32":
        return None
    import re
    roots = [Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs" / d
             for d in ("Chrome Apps", "Applications Chrome")]
    for root in roots:
        lnk = root / f"{name}.lnk"
        if not lnk.exists():
            continue
        raw = lnk.read_bytes()
        text = raw.decode("utf-16-le", "ignore") + raw[1:].decode("utf-16-le", "ignore")
        app = re.search(r"--app-id=([a-p]{32})", text)
        prof = re.search(r'--profile-directory="([^"]+)"', text) or re.search(r"--profile-directory=([^\s\x00\"]+)", text)
        if app:
            return (prof.group(1).strip() if prof else "Default"), app.group(1)
    return None


def pwa_args(browser: str, url: str, profile_dir: str, app_id: str) -> list[str]:
    # même appli que l'icône Firmin : la fenêtre est groupée sous cette icône dans la barre des tâches
    return [browser, f"--profile-directory={profile_dir}", f"--app-id={app_id}",
            f"--app-launch-url-for-shortcuts-menu-item={url}"]


def _window_cmdline(hwnd: int) -> str:
    """Ligne de commande du processus d'une fenêtre (repérer l'ancien écran au profil « hud-profile »)."""
    import ctypes
    from ctypes import wintypes
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid.value}').CommandLine"],
                             capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return out or ""
    except Exception:
        return ""


def _has_caption(hwnd: int) -> bool:
    import ctypes
    return bool(ctypes.windll.user32.GetWindowLongW(hwnd, -16) & 0x00C00000)


def _press_f11(hwnd: int) -> None:
    import ctypes
    import time
    user32 = ctypes.windll.user32
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.2)
    user32.keybd_event(0x7A, 0, 0, 0)
    user32.keybd_event(0x7A, 0, 2, 0)
    time.sleep(0.6)


def move_to(hwnd: int, screen: "Screen") -> None:
    """Ramène l'écran Firmin (même en plein écran) sur `screen`, en plein écran. Ne touche à aucune autre fenêtre."""
    import ctypes
    if _on_screen(hwnd, screen) and not _has_caption(hwnd) and not ctypes.windll.user32.IsIconic(hwnd):
        return
    if not _has_caption(hwnd):          # plein écran ailleurs : on en sort, on déplace, on y retourne
        _press_f11(hwnd)
    _fullscreen(hwnd, screen)


def minimize(hwnd: int) -> None:
    import ctypes
    ctypes.windll.user32.ShowWindow(hwnd, 6)                 # SW_MINIMIZE


def follow_screen(spec: str, when_missing: str = "minimize", every_s: float = 5.0, stop=None) -> None:
    """Toutes les 5 s : écran voulu branché → l'écran Firmin y retourne en plein écran ; débranché →
    réduit (« minimize ») pour ne pas occuper vos autres moniteurs, ou laissé où il est (« keep »)."""
    import time
    present = None
    while not (stop and stop.is_set()):
        try:
            screen = find_screen(list_screens(), spec)
            wins = _hud_windows()
            if wins:
                if screen is not None:
                    h = wins[0]
                    if present is not True or not _on_screen(h, screen) or _has_caption(h):
                        move_to(h, screen)
                        log.info("Écran Firmin ramené sur %s", screen.label())
                elif present is not False and when_missing == "minimize":
                    for h in wins:
                        minimize(h)
                    log.info("Écran « %s » débranché : écran Firmin réduit", spec)
            present = screen is not None
        except Exception as e:
            log.debug("Suivi de l'écran Firmin : %s", e)
        time.sleep(every_s)


def _fullscreen(hwnd: int, screen: "Screen") -> None:
    """Fenêtre d'appli Chrome : posée sur l'écran puis F11 (plein écran, sans barre de titre)."""
    import ctypes
    import time
    place_on(hwnd, screen)
    time.sleep(0.4)
    from ctypes import wintypes
    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    if (r.right - r.left, r.bottom - r.top) == (screen.width, screen.height) and r.top == screen.y \
            and not (ctypes.windll.user32.GetWindowLongW(hwnd, -16) & 0x00C00000):   # déjà sans barre de titre
        return
    user32 = ctypes.windll.user32
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.2)
    user32.keybd_event(0x7A, 0, 0, 0)          # F11
    user32.keybd_event(0x7A, 0, 2, 0)


HUD_TITLE = "Firmin — écran"
# page d'erreur de Chrome en mode appli (serveur pas encore prêt) : même fenêtre, titre = l'adresse
HUD_ERROR_TITLES = ("127.0.0.1", "127.0.0.1:8765", "localhost")


def wait_server(url: str, timeout: float = 120.0) -> bool:
    import time
    import urllib.request
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1.0)
    return False


def _hud_windows() -> list[int]:
    """Fenêtres déjà ouvertes de l'écran Firmin (titre de la page /hud)."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    out: list[int] = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value.startswith(HUD_TITLE) or buf.value in HUD_ERROR_TITLES:
                    out.append(hwnd)
        return True

    user32.EnumWindows(proc(cb), 0)
    return out


def place_on(hwnd: int, screen: "Screen") -> None:
    """Pose la fenêtre pile sur l'écran voulu, au premier plan (sans bordure : plein cadre)."""
    import ctypes
    user32 = ctypes.windll.user32
    user32.ShowWindow(hwnd, 9)                                   # SW_RESTORE
    user32.SetWindowPos(hwnd, 0, screen.x, screen.y, screen.width, screen.height, 0x0040)   # SWP_SHOWWINDOW
    user32.SetForegroundWindow(hwnd)


def _reload(hwnd: int) -> None:
    """Recharge la page (F5) : une ancienne page d'erreur redevient l'écran animé."""
    import ctypes
    user32 = ctypes.windll.user32
    user32.PostMessageW(hwnd, 0x0100, 0x74, 0)   # WM_KEYDOWN VK_F5
    user32.PostMessageW(hwnd, 0x0101, 0x74, 0)   # WM_KEYUP


def _fix_placement(screen: "Screen", tries: int = 12) -> None:
    """Chrome peut ouvrir l'appli sur l'écran de la dernière fenêtre active : on la ramène sur le petit écran."""
    import time
    for _ in range(tries):
        time.sleep(0.5)
        wins = _hud_windows()
        if wins:
            time.sleep(0.5)
            for h in _hud_windows():
                if not _on_screen(h, screen):
                    place_on(h, screen)
            return


def _on_screen(hwnd: int, screen: "Screen") -> bool:
    import ctypes
    from ctypes import wintypes
    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    return screen.x <= cx < screen.x + screen.width and screen.y <= cy < screen.y + screen.height


def launch(url: str, data_dir: Path, screen_spec: str | int | None = "", browser: str = "",
           use_app: bool = True) -> str:
    """Ouvre l'affichage sur le petit écran uniquement ; s'il est déjà ouvert, il y est simplement ramené.
    Dans l'appli Firmin installée (icône Firmin) si elle existe, sinon dans une fenêtre Chrome à part."""
    screen = pick_screen(list_screens(), screen_spec)
    existing = _hud_windows()
    pwa = find_pwa() if use_app else None
    exe = find_browser(browser)
    if pwa and exe and existing and any("hud-profile" in _window_cmdline(h) for h in existing):
        import ctypes
        for h in existing:                                       # l'ancien écran (fenêtre Chrome à part) laisse
            ctypes.windll.user32.PostMessageW(h, 0x0010, 0, 0)   # la place à l'appli Firmin
        import time
        time.sleep(1.5)
        existing = _hud_windows()
    if pwa and exe and not existing:
        subprocess.Popen(pwa_args(exe, url, *pwa), close_fds=True,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        if screen is not None and sys.platform == "win32":
            import time
            for _ in range(20):
                time.sleep(0.5)
                wins = _hud_windows()
                if wins:
                    time.sleep(0.8)
                    _fullscreen(wins[0], screen)
                    break
        where = screen.label() if screen else "écran par défaut"
        return f"Écran Firmin ouvert dans l'appli Firmin sur {where}"
    if existing and screen is not None:
        for h in existing[1:]:                                   # un seul écran Firmin
            import ctypes
            ctypes.windll.user32.PostMessageW(h, 0x0010, 0, 0)   # WM_CLOSE
        move_to(existing[0], screen)
        _reload(existing[0])
        return f"Écran Firmin déjà ouvert : ramené sur {screen.label()}"
    if not exe:
        return "Écran Firmin : ni Chrome ni Edge trouvé, ouvrez " + url + " vous-même."
    profile = Path(data_dir) / "hud-profile"
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(browser_args(exe, url, screen, profile), close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                     # priorité basse : l'animation ne prend jamais le processeur à la voix ni au modèle
                     | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    if screen is not None and sys.platform == "win32":
        import threading
        threading.Thread(target=_fix_placement, args=(screen,), daemon=True).start()
    where = screen.label() if screen else "écran par défaut"
    return f"Écran Firmin ouvert sur {where}"


# --------------------------------------------------------------------------- écran réservé à Firmin
GUESTS: set[int] = set()        # processus invités sur l'écran de Firmin le temps d'une recherche
NEVER_MOVE = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Windows.UI.Core.CoreWindow",
              "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland", "XamlExplorerHostIslandWindow"}


def window_target(rect: tuple[int, int, int, int], own: "Screen", main: "Screen") -> tuple[int, int] | None:
    """Nouvelle position (x, y) sur l'écran principal si la fenêtre est sur l'écran de Firmin, sinon None."""
    left, top, right, bottom = rect
    cx, cy = (left + right) // 2, (top + bottom) // 2
    if not (own.x <= cx < own.x + own.width and own.y <= cy < own.y + own.height):
        return None
    w, h = min(right - left, main.width), min(bottom - top, main.height)
    x = main.x + max(0, min(left - own.x, main.width - w))
    y = main.y + max(0, min(top - own.y, main.height - h))
    return x, y


def guard_screen(spec: str, every_s: float = 1.5, stop=None) -> None:
    """L'écran de Firmin est à lui seul : toute autre fenêtre qui s'y ouvre ou y est glissée repart sur
    l'écran principal (même taille, même place relative). Les fenêtres réduites, cachées ou système ne bougent pas."""
    import ctypes
    import time
    from ctypes import wintypes
    if sys.platform != "win32":
        return
    user32, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def candidates() -> list[int]:
        out: list[int] = []

        def cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd) or user32.GetWindow(hwnd, 4):  # GW_OWNER
                return True
            ex = user32.GetWindowLongW(hwnd, -20)
            if ex & 0x00000080 and not ex & 0x00040000:          # fenêtre outil (pas une appli)
                return True
            cloaked = ctypes.c_int(0)
            dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            if cloaked.value:
                return True
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            if cls.value in NEVER_MOVE:
                return True
            out.append(hwnd)
            return True
        user32.EnumWindows(proc(cb), 0)
        return out

    moved: dict[int, float] = {}
    while not (stop and stop.is_set()):
        try:
            screens = list_screens()
            own = find_screen(screens, spec)
            main = next((s for s in screens if s.primary), None)
            if own is not None and main is not None and not own.primary:
                hud = set(_hud_windows())
                for hwnd in candidates():
                    if hwnd in hud:
                        continue
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value in GUESTS:
                        continue
                    r = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(r))
                    if r.right - r.left < 120 or r.bottom - r.top < 80:      # bulles, menus
                        continue
                    target = window_target((r.left, r.top, r.right, r.bottom), own, main)
                    if target is None:
                        continue
                    if user32.IsZoomed(hwnd):
                        user32.ShowWindow(hwnd, 9)                            # SW_RESTORE avant de déplacer
                    user32.SetWindowPos(hwnd, 0, target[0], target[1], 0, 0, 0x0001 | 0x0004 | 0x0010)
                    if time.monotonic() - moved.get(hwnd, 0) > 60:
                        n = user32.GetWindowTextLengthW(hwnd)
                        buf = ctypes.create_unicode_buffer(n + 1)
                        user32.GetWindowTextW(hwnd, buf, n + 1)
                        log.info("Écran Firmin réservé : « %s » renvoyée sur l'écran principal", buf.value[:60])
                    moved[hwnd] = time.monotonic()
        except Exception as e:
            log.debug("Écran réservé : %s", e)
        time.sleep(every_s)
