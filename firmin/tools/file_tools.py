"""Outils fichiers, limités aux dossiers autorisés (security.allowed_roots)."""
from __future__ import annotations

import fnmatch
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

from ..security.permissions import Level
from .base import Tool, ToolContext, ToolRegistry, ToolResult, b, i, params, s

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".py", ".js", ".ts", ".html", ".css", ".xml", ".yaml", ".yml",
            ".toml", ".ini", ".log", ".ps1", ".bat", ".sql", ".tsv", ".rst"}
MAX_READ = 200_000


def _guard(ctx: ToolContext):
    return ctx.services.guard


def read_text(path: Path, max_chars: int = MAX_READ) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader  # type: ignore
        except ImportError:
            raise RuntimeError("Lecture PDF : installez l'extra « docs » (pip install pypdf).")
        reader = PdfReader(str(path))
        text = "\n".join((p.extract_text() or "") for p in reader.pages)
    elif ext == ".docx":
        try:
            import docx  # type: ignore
        except ImportError:
            raise RuntimeError("Lecture DOCX : installez l'extra « docs » (pip install python-docx).")
        text = "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
    else:
        if ext not in TEXT_EXT and path.stat().st_size > 0:
            with open(path, "rb") as f:
                head = f.read(2048)
            if b"\x00" in head:
                raise RuntimeError("Fichier binaire : lecture non prise en charge.")
        text = path.read_text(encoding="utf-8", errors="replace")
    return text[:max_chars]


def list_dir(ctx: ToolContext, path: str = "", pattern: str = "*") -> ToolResult:
    default = next((r for r in _guard(ctx).roots if r.exists()), _guard(ctx).roots[0])
    p = _guard(ctx).resolve(path or default, must_exist=True)
    if not p.is_dir():
        return ToolResult(False, error="Ce n'est pas un dossier", status="error")
    items = []
    for e in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:300]:
        if not fnmatch.fnmatch(e.name.lower(), pattern.lower()):
            continue
        st = e.stat()
        items.append({"name": e.name, "type": "dir" if e.is_dir() else "file", "size": st.st_size,
                      "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="minutes")})
    return ToolResult(True, {"path": str(p), "items": items})


def read_file(ctx: ToolContext, path: str, max_chars: int = 20000) -> ToolResult:
    p = _guard(ctx).resolve(path, must_exist=True)
    if p.is_dir():
        return ToolResult(False, error="C'est un dossier", status="error")
    return ToolResult(True, {"path": str(p), "content": read_text(p, min(max_chars, MAX_READ))})


def search_files(ctx: ToolContext, query: str, path: str = "", content: bool = False, limit: int = 50) -> ToolResult:
    roots = [_guard(ctx).resolve(path, must_exist=True)] if path else _guard(ctx).roots
    q = query.lower()
    found, deadline = [], time.monotonic() + 20
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in {"node_modules", "__pycache__"}]
            for fn in filenames:
                fp = Path(dirpath) / fn
                hit = q in fn.lower() or fnmatch.fnmatch(fn.lower(), q)
                if not hit and content and fp.suffix.lower() in TEXT_EXT and fp.stat().st_size < 2_000_000:
                    try:
                        hit = q in fp.read_text(encoding="utf-8", errors="ignore").lower()
                    except OSError:
                        hit = False
                if hit:
                    found.append(str(fp))
                    if len(found) >= limit:
                        return ToolResult(True, {"results": found, "truncated": True})
            if time.monotonic() > deadline:
                return ToolResult(True, {"results": found, "truncated": True, "note": "délai dépassé"})
    return ToolResult(True, {"results": found, "truncated": False})


def create_folder(ctx: ToolContext, path: str) -> ToolResult:
    p = _guard(ctx).resolve(path)
    p.mkdir(parents=True, exist_ok=True)
    return ToolResult(True, {"created": str(p)})


def write_file(ctx: ToolContext, path: str, content: str, overwrite: bool = False) -> ToolResult:
    p = _guard(ctx).resolve(path)
    if p.exists() and not overwrite:
        return ToolResult(False, error=f"Le fichier existe déjà : {p} (overwrite=true pour remplacer)", status="error")
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        backup = p.with_name(p.name + f".bak-{int(time.time())}")
        shutil.copy2(p, backup)
    p.write_text(content, encoding="utf-8")
    return ToolResult(True, {"written": str(p), "chars": len(content)})


def move_path(ctx: ToolContext, source: str, destination: str) -> ToolResult:
    src = _guard(ctx).resolve(source, must_exist=True)
    dst = _guard(ctx).resolve(destination)
    if dst.exists() and dst.is_dir():
        dst = dst / src.name
    if dst.exists():
        return ToolResult(False, error=f"La destination existe déjà : {dst}", status="error")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return ToolResult(True, {"moved": str(src), "to": str(dst)})


def delete_path(ctx: ToolContext, path: str) -> ToolResult:
    """Suppression réversible : déplacement vers la corbeille de Firmin (<FIRMIN_HOME>/trash)."""
    p = _guard(ctx).resolve(path, must_exist=True)
    if p in _guard(ctx).roots:
        return ToolResult(False, error="Refus : impossible de supprimer un dossier racine autorisé.", status="denied")
    trash = ctx.services.settings.home / "trash" / datetime.now().strftime("%Y%m%d-%H%M%S")
    trash.mkdir(parents=True, exist_ok=True)
    shutil.move(str(p), str(trash / p.name))
    return ToolResult(True, {"trashed": str(p), "restorable_from": str(trash / p.name)})


CATEGORIES = {
    "Documents": {".pdf", ".doc", ".docx", ".odt", ".txt", ".md", ".rtf"},
    "Tableurs": {".xls", ".xlsx", ".ods", ".csv"},
    "Présentations": {".ppt", ".pptx", ".odp", ".key"},
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".heic"},
    "Vidéos": {".mp4", ".mov", ".avi", ".mkv", ".webm"},
    "Audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Installateurs": {".exe", ".msi"},
    "Code": {".py", ".js", ".ts", ".html", ".css", ".json", ".ps1", ".sh"},
}


def _organize_plan(folder: Path) -> list[tuple[Path, Path]]:
    moves = []
    for e in folder.iterdir():
        if not e.is_file():
            continue
        cat = next((c for c, exts in CATEGORIES.items() if e.suffix.lower() in exts), "Autres")
        moves.append((e, folder / cat / e.name))
    return moves


def organize_folder(ctx: ToolContext, path: str, dry_run: bool = True) -> ToolResult:
    folder = _guard(ctx).resolve(path, must_exist=True)
    plan = _organize_plan(folder)
    if dry_run:
        return ToolResult(True, {"dry_run": True, "moves": [{"from": a.name, "to": str(b.relative_to(folder))}
                                                             for a, b in plan]})
    done = []
    for src, dst in plan:
        if dst.exists():
            continue
        dst.parent.mkdir(exist_ok=True)
        shutil.move(str(src), str(dst))
        done.append(str(dst.relative_to(folder)))
    return ToolResult(True, {"moved": done, "count": len(done)})


def save_report(ctx: ToolContext, title: str, content: str, project: str | None = None) -> ToolResult:
    """Enregistre un compte rendu Markdown dans le dossier du projet (dans l'espace de travail Firmin)."""
    store = ctx.services.store
    proj = store.get_project_by_name(project) if project else (store.get_project(ctx.project_id)
                                                               if ctx.project_id else None)
    folder = ctx.services.project_folder(proj) if proj else ctx.services.settings.workspace / "rapports"
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in title).strip()[:80] or "rapport"
    p = folder / f"{datetime.now():%Y-%m-%d_%H%M} {safe}.md"
    p.write_text(f"# {title}\n\n{content}\n", encoding="utf-8")
    return ToolResult(True, {"saved": str(p)})


# ------------------------------------------------------------------ niveaux dynamiques
def _in_workspace(ctx: ToolContext, raw: str) -> bool:
    try:
        p = _guard(ctx).resolve(raw)
    except Exception:
        raise
    ws = ctx.services.settings.workspace.resolve()
    return p == ws or ws in p.parents


def _level_write(ctx: ToolContext, a: dict) -> int:
    in_ws = _in_workspace(ctx, a.get("path", ""))
    exists = _guard(ctx).resolve(a.get("path", "")).exists()
    if a.get("overwrite") and exists:
        return Level.CONFIRM
    return Level.SAFE if in_ws else Level.CONFIRM


def _level_mkdir(ctx: ToolContext, a: dict) -> int:
    return Level.SAFE if _in_workspace(ctx, a.get("path", "")) else Level.CONFIRM


def _level_guard_read(ctx: ToolContext, a: dict) -> int:
    for key in ("path", "source", "destination"):
        if a.get(key):
            _guard(ctx).resolve(a[key])  # lève PathDenied si hors bac à sable
    return Level.SAFE


def _level_move(ctx: ToolContext, a: dict) -> int:
    _level_guard_read(ctx, a)
    return Level.CONFIRM


def _level_organize(ctx: ToolContext, a: dict) -> int:
    _level_guard_read(ctx, a)
    return Level.SAFE if a.get("dry_run", True) else Level.CONFIRM


def _level_delete(ctx: ToolContext, a: dict) -> int:
    _level_guard_read(ctx, a)
    return Level.SENSITIVE


def register(reg: ToolRegistry) -> None:
    reg.register(Tool("list_dir", "Liste le contenu d'un dossier autorisé.",
                      params([], path=s("Chemin (vide = premier dossier autorisé)"), pattern=s("Filtre ex. *.pdf")),
                      list_dir, _level_guard_read, category="files"))
    reg.register(Tool("read_file", "Lit un fichier texte, Markdown, CSV, PDF ou DOCX autorisé.",
                      params(["path"], path=s("Chemin"), max_chars=i("Limite de caractères")),
                      read_file, _level_guard_read, category="files"))
    reg.register(Tool("search_files", "Recherche des fichiers par nom (et contenu si content=true).",
                      params(["query"], query=s("Texte ou motif"), path=s("Dossier de départ"),
                             content=b("Chercher aussi dans le contenu"), limit=i("Max résultats")),
                      search_files, _level_guard_read, category="files"))
    reg.register(Tool("create_folder", "Crée un dossier.", params(["path"], path=s("Chemin")),
                      create_folder, _level_mkdir, lambda a: f"Créer le dossier {a.get('path')}", "files"))
    reg.register(Tool("write_file", "Écrit un fichier texte (sauvegarde .bak si remplacement).",
                      params(["path", "content"], path=s("Chemin"), content=s("Contenu"),
                             overwrite=b("Remplacer si existe")),
                      write_file, _level_write, lambda a: f"Écrire {a.get('path')} ({len(a.get('content', ''))} car.)",
                      "files"))
    reg.register(Tool("move_path", "Déplace ou renomme un fichier/dossier.",
                      params(["source", "destination"], source=s("Source"), destination=s("Destination")),
                      move_path, _level_move, lambda a: f"Déplacer {a.get('source')} → {a.get('destination')}", "files"))
    reg.register(Tool("delete_path", "Met un fichier/dossier à la corbeille Firmin (restaurable). Action sensible.",
                      params(["path"], path=s("Chemin")), delete_path, _level_delete,
                      lambda a: f"SUPPRIMER (corbeille Firmin) {a.get('path')}", "files", mission_allowed=False))
    reg.register(Tool("organize_folder", "Range les fichiers d'un dossier par catégorie. Utiliser d'abord dry_run=true.",
                      params(["path"], path=s("Dossier"), dry_run=b("Simulation (défaut true)")),
                      organize_folder, _level_organize, lambda a: f"Ranger le dossier {a.get('path')}", "files"))
    reg.register(Tool("save_report", "Enregistre un rapport Markdown dans le dossier du projet.",
                      params(["title", "content"], title=s("Titre"), content=s("Contenu Markdown"),
                             project=s("Projet")), save_report, Level.SAFE, category="files"))
