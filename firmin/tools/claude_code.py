"""Déléguer un travail de code à Claude Code (CLI `claude`) installé sur le PC.

- Utilise l'abonnement Claude déjà connecté dans Claude Code (`claude` puis /login) : AUCUNE clé API payante.
  Le mode `--bare` n'est pas utilisé car il exige une clé API.
- Seuls les dossiers listés dans `[claude_code.projects]` sont accessibles (liste blanche).
- Envoyer du code à Claude = divulgation de données : chaque demande demande une confirmation (niveau 2,
  « oui » vocal ou bouton), liée au projet et à la consigne exacts.
- Le travail tourne en arrière-plan ; à la fin, Firmin résume le résultat à voix haute.
- Garde-fous côté Claude Code : mode non interactif, outils limités (`allowed_tools`), commandes destructrices
  refusées (`denied_tools`), durée maximale ; l'arrêt d'urgence tue le processus.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..security.permissions import Level
from .base import Tool, ToolContext, ToolRegistry, ToolResult, params, s

log = logging.getLogger(__name__)

READ_TOOLS = ["Read", "Glob", "Grep"]
EDIT_TOOLS = READ_TOOLS + ["Edit", "Write", "MultiEdit", "Bash(git status*)", "Bash(git diff*)", "Bash(git log*)"]
DENIED = ["Bash(rm *)", "Bash(del *)", "Bash(rmdir *)", "Bash(Remove-Item*)", "Bash(git push*)",
          "Bash(git reset --hard*)", "Bash(git clean*)", "Bash(format*)", "WebFetch", "WebSearch"]

APPEND_PROMPT = ("Tu es appelé par Firmin, l'assistant vocal de l'utilisateur, en mode non interactif. "
                 "Fais le travail demandé dans ce dossier, sans rien supprimer en masse ni pousser sur Git. "
                 "Termine OBLIGATOIREMENT ta réponse par une ligne « RÉSUMÉ : » suivie de deux phrases maximum, "
                 "en français simple, sans markdown ni chemin de fichier, destinée à être lue à voix haute.")


def _norm(name: str) -> str:
    t = unicodedata.normalize("NFD", name.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn" and c.isalnum())


def find_cli(settings) -> str | None:
    """Chemin de la commande `claude` : réglage, PATH, puis emplacements d'installation Windows habituels."""
    configured = settings.get("claude_code.cli", "")
    if configured:
        return configured if Path(configured).exists() or shutil.which(configured) else None
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    candidates = [home / ".local" / "bin" / "claude.exe", home / ".local" / "bin" / "claude",
                  Path(os.environ.get("APPDATA", home)) / "npm" / "claude.cmd",
                  Path(os.environ.get("LOCALAPPDATA", home)) / "Programs" / "claude" / "claude.exe"]
    found = next((str(c) for c in candidates if c.exists()), None)
    if found:
        return found
    # Claude Code fourni avec l'application de bureau Claude : le chemin contient la version → le plus récent
    bundled = sorted(Path(os.environ.get("LOCALAPPDATA", home)).glob("Claude-Data/*/claude-code/*/*/claude.exe"),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    return str(bundled[0]) if bundled else None


def projects(settings) -> dict[str, Path]:
    out = {name: Path(path) for name, path in (settings.get("claude_code.projects", {}) or {}).items()}
    return out


def resolve_project(settings, name: str) -> tuple[str, Path] | None:
    target = _norm(name)
    if not target:
        return None
    for key, path in projects(settings).items():
        if _norm(key) == target or _norm(path.name) == target:
            return key, path
    for key, path in projects(settings).items():   # « site » → « site-vitrine »
        if _norm(key).startswith(target) or _norm(path.name).startswith(target):
            return key, path
    return None


def extract_summary(text: str) -> str:
    text = (text or "").strip()
    for marker in ("RÉSUMÉ :", "RÉSUMÉ:", "Résumé :", "Résumé:", "RESUME :"):
        if marker in text:
            return text.rsplit(marker, 1)[1].strip().strip("*").strip()
    tail = text[-400:]
    return tail.split("\n\n")[-1].strip() if tail else ""


def default_run(argv: list[str], cwd: Path, timeout: float, cancel: threading.Event) -> tuple[int, str, str]:
    proc = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out: dict[str, str] = {}

    def read():
        out["stdout"], out["stderr"] = proc.communicate()
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    end = time.monotonic() + timeout
    while reader.is_alive():
        if cancel.is_set() or time.monotonic() > end:
            proc.kill()
            reader.join(5)
            return -9, out.get("stdout", ""), "arrêté" if cancel.is_set() else f"délai dépassé ({int(timeout)} s)"
        reader.join(0.5)
    return proc.returncode, out.get("stdout", ""), out.get("stderr", "")


@dataclass
class Job:
    id: int
    project: str
    folder: str
    task: str
    mode: str
    status: str = "en cours"        # en cours | terminé | échec | arrêté
    started: float = field(default_factory=time.time)
    ended: float | None = None
    summary: str = ""
    result: str = ""
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    timeout_s: float | None = None

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k not in ("cancel", "timeout_s")}
        d["duree_s"] = int((self.ended or time.time()) - self.started)
        return d


class ClaudeCodeRunner:
    def __init__(self, services, run: Callable = default_run):
        self.sv = services
        self.run = run
        self.jobs: list[Job] = []
        self._lock = threading.Lock()

    def busy(self, project: str) -> Job | None:
        return next((j for j in self.jobs if j.project == project and j.status == "en cours"), None)

    def argv(self, cli: str, task: str, mode: str) -> list[str]:
        cfg = self.sv.settings
        allowed = READ_TOOLS if mode == "lecture" else EDIT_TOOLS + list(cfg.get("claude_code.extra_allowed_tools", []))
        denied, prompt, turns = DENIED, APPEND_PROMPT, cfg.get("claude_code.max_turns", 40)
        argv = [cli, "-p", task, "--output-format", "json",
                "--permission-mode", "dontAsk" if mode == "lecture" else "acceptEdits",
                "--allowedTools", *allowed, "--disallowedTools", *denied,
                "--append-system-prompt", prompt,
                "--max-turns", str(turns)]
        model = cfg.get("claude_code.model", "")
        if model:
            argv += ["--model", model]
        return argv

    def start(self, project: str, folder: Path, task: str, mode: str, cli: str, ctx: ToolContext,
              timeout_s: float | None = None) -> Job:
        with self._lock:
            job = Job(len(self.jobs) + 1, project, str(folder), task, mode, timeout_s=timeout_s)
            self.jobs.append(job)
        threading.Thread(target=self._work, args=(job, cli, ctx), name=f"firmin-claude-{job.id}",
                         daemon=True).start()
        return job

    def _work(self, job: Job, cli: str, ctx: ToolContext) -> None:
        sv = self.sv
        timeout = job.timeout_s or float(sv.settings.get("claude_code.timeout_min", 30)) * 60
        try:
            code, out, err = self.run(self.argv(cli, job.task, job.mode), Path(job.folder), timeout, job.cancel)
            data = {}
            try:
                data = json.loads(out) if out.strip() else {}
            except json.JSONDecodeError:
                data = {"result": out}
            job.result = str(data.get("result", "") or "")[-6000:]
            failed = code != 0 or data.get("is_error")
            if job.cancel.is_set():
                job.status, job.summary = "arrêté", "Le travail a été arrêté."
            elif failed:
                job.status = "échec"
                why = (job.result or err or f"code {code}").strip().splitlines()[-1][:200] if (job.result or err) \
                    else f"code {code}"
                job.summary = f"Claude Code n'a pas pu terminer : {why}"
                if "login" in (err + job.result).lower() or "auth" in (err + job.result).lower():
                    job.summary += " Lancez « claude » une fois dans un terminal pour vous connecter."
            else:
                job.status = "terminé"
                job.summary = extract_summary(job.result) or "C'est fait."
        except Exception as e:
            log.exception("Claude Code en échec")
            job.status, job.summary = "échec", f"Claude Code n'a pas pu être lancé : {e}"
        job.ended = time.time()
        sv.audit.record(ctx.actor, "claude_code_end", job.project, None,
                        {"job": job.id, "mode": job.mode, "task": job.task[:300]}, job.status, "", job.summary[:500])
        text = (f"Le travail sur {job.project} est terminé. {job.summary}" if job.status == "terminé"
                else f"Travail sur {job.project} : {job.summary}")
        log.info("Claude Code #%d (%s) %s en %d s", job.id, job.project, job.status, job.ended - job.started)
        if ctx.conversation_id:
            try:
                sv.store.add_message(ctx.conversation_id, "assistant", text + (
                    f"\n\n---\n{job.result}" if job.result and job.status == "terminé" else ""),
                    {"actor": "claude_code", "job": job.id})
            except Exception:
                pass
        sv.events.emit("claude_code", job=job.to_dict(), text=text)
        if getattr(sv, "voice", None) is not None and sv.settings.get("claude_code.speak_result", True):
            try:
                sv.voice.say(text)
            except Exception:
                pass

    def cancel_all(self) -> int:
        n = 0
        for j in self.jobs:
            if j.status == "en cours":
                j.cancel.set()
                n += 1
        return n


def runner(sv) -> ClaudeCodeRunner:
    r = getattr(sv, "claude_code", None)
    if r is None:
        r = sv.claude_code = ClaudeCodeRunner(sv)
    return r


# --------------------------------------------------------------------- outils
def _check(ctx: ToolContext, project: str) -> tuple[str, Path, str] | ToolResult:
    settings = ctx.services.settings
    if not settings.get("claude_code.enabled", True):
        return ToolResult(False, error="Délégation à Claude Code désactivée ([claude_code] enabled).", status="denied")
    found = resolve_project(settings, project)
    if not found:
        names = ", ".join(projects(settings)) or "aucun"
        return ToolResult(False, status="denied", error=f"Projet « {project} » non autorisé. Projets autorisés : {names}. "
                          "Pour en ajouter un : Paramètres → claude_code.projects (nom = dossier).")
    name, folder = found
    if not folder.is_dir():
        return ToolResult(False, error=f"Dossier introuvable : {folder}")
    cli = find_cli(settings)
    if not cli:
        return ToolResult(False, error="Claude Code n'est pas installé sur ce PC (commande « claude » introuvable). "
                                       "Voir docs/CLAUDE_CODE.md.")
    return name, folder, cli


def work_on_project(ctx: ToolContext, project: str, task: str, mode: str = "modification") -> ToolResult:
    if not task.strip():
        return ToolResult(False, error="Consigne vide : demande ce qu'il faut faire sur le projet.")
    checked = _check(ctx, project)
    if isinstance(checked, ToolResult):
        return checked
    name, folder, cli = checked
    r = runner(ctx.services)
    if r.busy(name):
        return ToolResult(False, error=f"Un travail est déjà en cours sur {name}.")
    job = r.start(name, folder, task.strip(), "lecture" if mode == "lecture" else "modification", cli, ctx)
    return ToolResult(True, {"job": job.id, "projet": name, "message":
                             f"C'est lancé sur {name}. Je vous préviens dès que c'est terminé."})


def claude_jobs(ctx: ToolContext) -> ToolResult:
    jobs = [j.to_dict() for j in runner(ctx.services).jobs[-5:]]
    for j in jobs:
        j.pop("result", None)
    return ToolResult(True, {"travaux": jobs} if jobs else "Aucun travail Claude Code lancé.")


def _level(ctx: ToolContext, args: dict) -> int:
    return Level.CONFIRM   # du code part chez Anthropic + modifications de fichiers : toujours confirmé


def register(reg: ToolRegistry) -> None:
    reg.register(Tool(
        "work_on_project",
        "Confie un travail de programmation sur un projet de l'utilisateur (dossier autorisé) à Claude Code : "
        "corriger un bug, ajouter une fonctionnalité, expliquer ou auditer le code. Tourne en arrière-plan ; "
        "le résultat est annoncé à la fin. mode « lecture » = analyse sans rien modifier.",
        params(["project", "task"], project=s("Nom du projet (ex. mon-site)"),
               task=s("Consigne précise, en français, telle que l'utilisateur l'a dite"),
               mode=s("modification (défaut) ou lecture", ["modification", "lecture"])),
        work_on_project, _level,
        lambda a: f"Claude Code sur « {a.get('project')} » ({a.get('mode') or 'modification'}) : {a.get('task', '')[:160]}",
        "dev", mission_allowed=False))
    reg.register(Tool(
        "claude_jobs", "État des travaux confiés à Claude Code (en cours, terminés, résumé).", params([]),
        claude_jobs, Level.SAFE, lambda a: "État des travaux Claude Code", "dev"))
