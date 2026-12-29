"""Applis connues par leur NOM : raccourcis du menu Démarrer et du bureau, y compris les sites installés comme
applis (Chrome / Edge « Installer cette page en tant qu'application » : « Claude », « Instagram »…).

« Firmin, ouvre mon cerveau Claude » → le raccourci « Claude » est trouvé et lancé tel quel (même fenêtre
d'appli que d'habitude, sans onglet de navigateur). La liste est lue au démarrage puis toutes les 10 minutes en
arrière-plan : l'ouverture est instantanée. Surnoms personnels possibles dans la config :

    [apps.aliases]
    "cerveau" = "Claude"
    "mes comptes" = "Tableur"
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

log = logging.getLogger(__name__)

EXTS = {".lnk", ".url", ".appref-ms"}
SKIP = re.compile(r"(?i)\b(uninstall|désinstaller|desinstaller|readme|lisez|help|aide|documentation|license|"
                  r"licence|release notes|website|site web)\b")
KIND_WORDS = {"dossier": "folder", "dossiers": "folder", "repertoire": "folder", "onglet": "bookmark",
              "onglets": "bookmark", "favori": "bookmark", "favoris": "bookmark", "site": "bookmark"}
FILLER = {"dossier", "dossiers", "repertoire", "onglet", "onglets", "favori", "favoris", "mon", "ma", "mes", "le", "la", "les", "l", "un", "une", "appli", "application", "app", "logiciel",
          "programme", "site", "page", "de", "du", "des", "d", "sur", "moi", "stp", "s'il", "te", "plait", "plaît"}
WEB_DIRS = ("chrome apps", "edge apps", "applications chrome", "applications edge")
REFRESH_S = 600


@dataclass
class Shortcut:
    name: str
    path: str                 # raccourci, URL (favori) ou dossier
    web_app: bool
    kind: str = "app"         # app | bookmark | folder
    group: str = ""           # sous-dossier du menu Démarrer, dossier de favoris…

    @property
    def key(self) -> str:
        """Nom principal : « Photo Studio – compte – page » → « photo studio » (les applis web
        ajoutent le titre de la page après un tiret ; ce n'est pas leur nom)."""
        return norm(re.split(r"\s+[–—|-]\s+", self.name)[0]) or norm(self.name)


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(w for w in t.split() if w not in FILLER)


def norm_keep(text: str) -> str:
    t = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in t if not unicodedata.combining(c)))


def default_dirs() -> list[Path]:
    env = os.environ.get
    dirs = [Path(env("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
            Path(env("ProgramData", "")) / "Microsoft/Windows/Start Menu/Programs"]
    home = Path(env("USERPROFILE", str(Path.home())))
    dirs += [home / "Desktop", home / "Bureau", home / "OneDrive" / "Desktop", home / "OneDrive" / "Bureau",
             Path(env("PUBLIC", "C:/Users/Public")) / "Desktop"]
    return [d for d in dirs if str(d) not in ("", ".") and d.exists()]


def scan(dirs: list[Path] | None = None) -> list[Shortcut]:
    found: dict[str, Shortcut] = {}
    for d in dirs if dirs is not None else default_dirs():
        try:
            files = [p for p in d.rglob("*") if p.suffix.lower() in EXTS]
        except OSError:
            continue
        for p in files:
            name = p.stem.strip()
            if not name or SKIP.search(name):
                continue
            web = any(part.lower() in WEB_DIRS for part in p.parts) or p.suffix.lower() == ".url"
            k = norm(name) or name.lower()
            # un même nom au bureau et dans le menu : on garde le 1er (menu Démarrer de l'utilisateur)
            parent = p.parent.name
            group = "Sites en appli" if web and p.suffix.lower() == ".lnk" else \
                "Bureau" if parent.lower() in ("desktop", "bureau") else \
                "Applis" if parent.lower() == "programs" else parent
            found.setdefault(k, Shortcut(name, str(p), web, "app", group))
    return list(found.values())


def scan_store_apps(runner=None) -> list[Shortcut]:
    """Applis du Microsoft Store (WhatsApp, TradingView, Claude, Instagram…) : elles n'ont pas de raccourci .lnk.
    On les lance par « shell:AppsFolder\\<AppID> »."""
    import json
    import subprocess
    import sys
    if runner is None:
        if sys.platform != "win32":
            return []

        def runner():
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                               creationflags=0x08000000)
            return r.stdout
    try:
        data = json.loads(runner() or "[]")
    except Exception:
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for a in data:
        name, aid = str(a.get("Name") or "").strip(), str(a.get("AppID") or "")
        if name and "!" in aid and not SKIP.search(name):        # « ! » = appli empaquetée (Store)
            out.append(Shortcut(name, "shell:AppsFolder\\" + aid, False, "app", "Microsoft Store"))
    return out


def bookmark_files() -> list[Path]:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    out = []
    for browser in ("Google/Chrome/User Data", "Microsoft/Edge/User Data", "BraveSoftware/Brave-Browser/User Data"):
        base = local / browser
        if base.exists():
            out += [p / "Bookmarks" for p in [base / "Default", *base.glob("Profile *")] if (p / "Bookmarks").exists()]
    return out


def scan_bookmarks(files: list[Path] | None = None) -> list[Shortcut]:
    """Favoris Chrome / Edge (« ouvre mon onglet Gmail ») : nom et adresse, lus localement."""
    import json
    found: dict[str, Shortcut] = {}

    def walk(node, folder="Favoris"):
        if node.get("type") == "url" and str(node.get("url", "")).startswith(("http://", "https://")):
            name = (node.get("name") or "").strip()
            if name:
                found.setdefault(norm(name) or name.lower(), Shortcut(name, node["url"], True, "bookmark", folder))
        sub = node.get("name") if node.get("type") == "folder" and node.get("name") not in (
            None, "", "Bookmarks bar", "Barre de favoris", "Other bookmarks", "Autres favoris", "Mobile bookmarks",
            "Favoris sur mobile") else folder
        for child in node.get("children", []) or []:
            walk(child, sub)
    for f in files if files is not None else bookmark_files():
        try:
            data = json.loads(Path(f).read_text(encoding="utf-8"))
            for root in (data.get("roots") or {}).values():
                if isinstance(root, dict):
                    walk(root)
        except (OSError, ValueError) as e:
            log.debug("Favoris illisibles (%s) : %s", f, e)
    return list(found.values())


def folder_roots(settings=None) -> list[tuple[Path, int]]:
    """(dossier, profondeur) : bureau, documents, téléchargements, racines des disques de données, projets."""
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    roots = [(home / n, 2) for n in ("Desktop", "Documents", "Downloads", "OneDrive/Bureau", "OneDrive/Documents",
                                     "OneDrive/Desktop")]
    roots += [(Path(f"{d}:/"), 2) for d in "DEF"]
    if settings is not None:
        roots += [(Path(p), 1) for p in (settings.get("claude_code.projects", {}) or {}).values()]
    return [(p, d) for p, d in roots if p.exists()]


def scan_folders(roots: list[tuple[Path, int]], limit: int = 4000) -> list[Shortcut]:
    found: dict[str, Shortcut] = {}
    skip = re.compile(r"^(\.|\$|node_modules$|__pycache__$|venv$|\.venv$|site-packages$|windows$|program files)", re.I)

    def walk(d: Path, depth: int):
        if len(found) >= limit:
            return
        try:
            subs = [p for p in d.iterdir() if p.is_dir() and not skip.match(p.name)]
        except OSError:
            return
        for p in subs:
            found.setdefault(norm(p.name) or p.name.lower(), Shortcut(p.name, str(p), False, "folder"))
            if depth > 1:
                walk(p, depth - 1)
    for root, depth in roots:
        found.setdefault(norm(root.name) or root.name.lower(), Shortcut(root.name or str(root), str(root), False,
                                                                         "folder"))
        walk(root, depth)
    return list(found.values())


class ShortcutIndex:
    def __init__(self, dirs: list[Path] | None = None, aliases: dict[str, str] | None = None,
                 bookmarks: list[Path] | None = None, folders: list[tuple[Path, int]] | None = None):
        self.dirs = dirs
        self.bookmarks = bookmarks
        self.folders = folders
        self.aliases = {norm(k): v for k, v in (aliases or {}).items()}
        self.items: list[Shortcut] = []
        self._at = 0.0
        self._lock = threading.Lock()
        self._busy = False

    def refresh(self) -> None:
        apps = scan(self.dirs)
        if self.dirs is None:                    # vrai PC : on ajoute les applis du Store absentes du menu
            known = {norm(a.name) for a in apps}
            apps += [a for a in scan_store_apps() if norm(a.name) not in known]
        marks = scan_bookmarks(self.bookmarks)
        folders = scan_folders(self.folders if self.folders is not None else folder_roots())
        with self._lock:
            self.items, self._at = apps + marks + folders, time.monotonic()
        log.info("Connu par leur nom : %d applis (%d sites en appli), %d favoris, %d dossiers", len(apps),
                 sum(1 for s in apps if s.web_app), len(marks), len(folders))

    def refresh_async(self) -> None:
        if self._busy:
            return
        self._busy = True

        def run():
            try:
                self.refresh()
            except Exception as e:      # noqa: BLE001
                log.debug("Lecture des raccourcis impossible : %s", e)
            finally:
                self._busy = False
        threading.Thread(target=run, daemon=True, name="firmin-shortcuts").start()

    def _current(self) -> list[Shortcut]:
        if not self._at:
            self.refresh()               # 1re fois : lecture directe (quelques dizaines de ms)
        elif time.monotonic() - self._at > REFRESH_S:
            self.refresh_async()
        with self._lock:
            return list(self.items)

    def find(self, query: str, strict: bool = False) -> Shortcut | None:
        """Meilleur raccourci pour « mon cerveau Claude », « mon gestionnaire photo »… (None si rien de sûr).

        Les mots qui ne correspondent à AUCUNE appli (« gestionnaire », « cerveau ») sont des descriptions :
        on les ignore, et on cherche l'appli dont le nom contient tous les mots restants (« photo »).
        strict=True : seulement les correspondances franches (nom exact ou nom contenu dans la demande)."""
        q = norm(query)
        if not q:
            return None
        raw = norm_keep(query)
        want = next((k for w, k in KIND_WORDS.items() if re.search(rf"\b{w}\b", raw)), None)
        items = [s for s in self._current() if s.key and (s.kind == want if want else s.kind != "folder")]
        target = self.aliases.get(q)
        if target is None:
            for alias, t in self.aliases.items():
                if alias and re.search(rf"\b{re.escape(alias)}\b", q):
                    target = t
                    break
        if target:                               # « Nom A|Nom B » : le 1er nom qui existe vraiment sur le PC
            names = {norm(s.name) for s in items} | {s.key for s in items}
            if not any(norm(t) in names for t in target.split("|")) and not want:
                # surnom d'un DOSSIER (« mes notes » = D:\notes) : on cherche aussi parmi les dossiers
                items = [s for s in self._current() if s.key]
                names = {norm(s.name) for s in items} | {s.key for s in items}
            q = next((norm(t) for t in target.split("|") if norm(t) in names), norm(target.split("|")[-1])) or q
        qw = q.split()

        def hit(w: str, kw: list[str]) -> bool:
            return any(w == x or (len(w) >= 4 and x.startswith(w)) for x in kw)
        known = [w for w in qw if any(hit(w, s.key.split()) for s in items)]
        best, best_score = None, 0.0
        for s in items:
            k = s.key
            kw = k.split()
            if k == q:
                score = 1.0
            elif set(kw) <= set(qw):                   # « ouvre photo studio stp » contient « photo studio »
                score = 0.9 + 0.01 * len(kw)
            elif strict:
                continue
            elif known and all(hit(w, kw) for w in known):
                score = 0.85                           # « gestionnaire photo » → « Photo Studio »
            else:
                score = SequenceMatcher(None, q, k).ratio()   # faute de transcription : « foto studio »
            if s.web_app:
                score += 0.005                         # à égalité, le site installé en appli
            if s.kind == "folder" and score >= 0.8:    # « dossier claude de camille » : le chemin départage
                parts = set(norm_keep(s.path).split())
                score += 0.02 * sum(1 for w in qw if w in parts)
            if score > best_score:
                best, best_score = s, score
        return best if best_score >= 0.8 else None

    def groups(self, kind: str = "app") -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for s in self._current():
            if s.kind == kind:
                out.setdefault(s.group or "Autres", []).append(s.name)
        return out

    def names(self, web_only: bool = False, kind: str = "app") -> list[str]:
        return sorted(s.name for s in self._current() if s.kind == kind and (s.web_app or not web_only))


_index: ShortcutIndex | None = None


def index(settings=None) -> ShortcutIndex:
    global _index
    if _index is None:
        aliases = settings.get("apps.aliases", {}) if settings is not None else {}
        _index = ShortcutIndex(aliases=aliases or {}, folders=folder_roots(settings))
    return _index
