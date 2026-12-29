"""Contenu des « sous-systèmes » de l'écran : ce qu'on découvre en zoomant sur un domaine du globe.

MUSIQUE → morceau en cours (titre de la fenêtre Spotify) et fichiers du dossier Musique ; PROJETS → projets et
fichiers des dossiers Claude Code ; SYSTÈME → applis et sites installés ; WEB → favoris ; MÉMOIRE → derniers
souvenirs ; MÉTÉO → prévisions en cache. Tout est lu localement, rien n'est envoyé ailleurs.
"""
from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)
MAX = 9
_cache: tuple[float, dict] = (0.0, {})
AUDIO = {".mp3", ".flac", ".wav", ".m4a", ".ogg", ".aac", ".wma"}


def _short(text: str, n: int = 32) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def spotify_title() -> str:
    """Titre de la fenêtre Spotify (« Artiste - Titre ») si elle est ouverte. Windows uniquement."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        import psutil
        pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info.get("name") or "").lower() == "spotify.exe"}
        if not pids:
            return ""
        user32, titles = ctypes.windll.user32, []
        proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def cb(hwnd, _):
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids and user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    titles.append(buf.value)
            return True
        user32.EnumWindows(proc(cb), 0)
        t = next((t for t in titles if " - " in t), "")
        return t
    except Exception:
        return ""


def G(name: str, items) -> dict:
    return {"name": _short(name, 28), "items": [_short(x) for x in items if str(x).strip()][:6]}


def _music(sv) -> list[dict]:
    groups = []
    try:
        from ..tools import spotify
        sp = spotify.get(sv.settings)
        if sp.connected:
            now = sp.now_playing()
            if now:
                groups.append(G("En cours", [now]))
            for p in sp.playlists()[:7]:
                groups.append(G(p["name"], sp.playlist_tracks(p["id"]) if len(groups) < 4 else []))
    except Exception as e:      # noqa: BLE001
        log.debug("Spotify indisponible : %s", e)
    if not groups:
        now = spotify_title()
        if now:
            groups.append(G("En cours", [now]))
        home = Path(os.environ.get("USERPROFILE", str(Path.home())))
        for d in (home / "Music", home / "Musique", home / "OneDrive" / "Musique"):
            try:
                for sub in sorted([d, *[p for p in d.iterdir() if p.is_dir()]], key=lambda p: p.name)[:7]:
                    files = [p.stem for p in sub.glob("*") if p.suffix.lower() in AUDIO]
                    if files:
                        groups.append(G(sub.name, files))
            except OSError:
                continue
    return groups or [G("Spotify", ["Lecture / pause", "Morceau suivant", "Volume"])]


def _projects(sv) -> list[dict]:
    groups = []
    for name, folder in (sv.settings.get("claude_code.projects", {}) or {}).items():
        try:
            entries = sorted(Path(folder).iterdir(), key=lambda p: -p.stat().st_mtime)
            groups.append(G(name.upper(), [p.name for p in entries if not p.name.startswith((".", "__"))]))
        except OSError:
            groups.append(G(name.upper(), []))
    try:
        for p in sv.store.list_projects()[:3]:
            tasks = [t["title"] for t in sv.store.list_tasks(p["id"], open_only=True)]
            groups.append(G(p["name"], tasks))
    except Exception:
        pass
    return groups


def _index(sv):
    if sys.platform != "win32" and getattr(sv, "shortcuts", None) is None:
        return None
    from ..tools import shortcuts
    return getattr(sv, "shortcuts", None) or shortcuts.index(sv.settings)


def _apps(sv) -> list[dict]:
    idx = _index(sv)
    if idx is None:
        return []
    g = idx.groups("app")
    order = sorted(g, key=lambda k: (k != "Sites en appli", k != "Bureau", -len(g[k])))
    return [G(k, sorted(g[k])) for k in order[:7]]


def _web(sv) -> list[dict]:
    idx = _index(sv)
    if idx is None:
        return []
    g = idx.groups("bookmark")
    return [G(k, v) for k, v in sorted(g.items(), key=lambda kv: -len(kv[1]))[:7]]


KIND_FR = {"fact": "Faits", "preference": "Préférences", "decision": "Décisions", "goal": "Objectifs",
           "profile": "Profil", "note": "Notes", "hypothesis": "Hypothèses"}


def _memories(sv) -> list[dict]:
    try:
        items = sorted(sv.store.list_memories(), key=lambda m: m.get("updated_at") or m.get("created_at") or "",
                       reverse=True)
    except Exception:
        return []
    groups: dict[str, list[str]] = {}
    for m in items:
        groups.setdefault(KIND_FR.get(m.get("kind"), "Autres"), []).append(m["content"])
    return [G(k, v) for k, v in groups.items()][:7]


def _weather() -> list[dict]:
    try:
        from ..tools import weather
        best = max(weather._cache.values(), key=lambda v: v[0], default=None)
        if best and best[1].ok:
            ph = best[1].output.get("phrases", [])
            names = ["Maintenant", "Aujourd'hui", "Demain", "Après-demain"]
            return [G(names[i] if i < len(names) else f"J+{i}", [p.split(", ", 1)[-1]]) for i, p in enumerate(ph)]
    except Exception:
        pass
    return []


def collect(sv, ttl: float = 60.0) -> dict[str, list[dict]]:
    """{domaine: [{"name": sous-système, "items": [éléments]}…]} : écosystèmes de chaque galaxie."""
    global _cache
    if time.monotonic() - _cache[0] < ttl and _cache[1]:
        return _cache[1]
    data = {}
    for key, fn in (("MUSIQUE", lambda: _music(sv)), ("PROJETS", lambda: _projects(sv)), ("SYSTÈME", lambda: _apps(sv)),
                    ("WEB", lambda: _web(sv)), ("MÉMOIRE", lambda: _memories(sv)), ("MÉTÉO", _weather)):
        try:
            data[key] = [g for g in fn() if g["name"]][:7]
        except Exception as e:      # noqa: BLE001
            log.debug("Sous-système %s indisponible : %s", key, e)
            data[key] = []
    _cache = (time.monotonic(), data)
    return data
