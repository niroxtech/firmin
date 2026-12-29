"""Conteneur de services : instancie et relie tous les composants (injection de dépendances simple)."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from ..config import Settings, load_settings
from ..llm.models import ModelManager
from ..llm.ollama_client import OllamaClient
from ..memory.db import Database
from ..memory.extractor import MemoryExtractor
from ..memory.indexer import MemoryIndexer
from ..memory.store import MemoryStore
from ..security.audit import AuditLog
from ..security.guard import PathGuard
from ..security.killswitch import KillSwitch
from ..security.permissions import PermissionManager
from ..tools import ToolRegistry, register_all
from ..tools.system_tools import default_launcher
from ..tools.web import WebClient
from .events import EventBus

log = logging.getLogger(__name__)


class Services:
    def __init__(self, settings: Settings, ollama: OllamaClient | None = None, hardware: dict | None = None,
                 launcher: Callable[[str], None] | None = None, web: WebClient | None = None):
        self.settings = settings
        self.events = EventBus()
        self.db = Database(settings.db_path)
        self.store = MemoryStore(self.db)
        self.audit = AuditLog(self.db)
        self.killswitch = KillSwitch()
        self.permissions = PermissionManager(self.db, self.audit, self.killswitch,
                                             settings.get("security.confirmation_timeout_s", 600))
        roots = settings.allowed_roots()
        ws = settings.workspace.resolve()
        if ws not in roots:
            roots.append(ws)
        self.guard = PathGuard(roots)
        self.tools = register_all(ToolRegistry(self.permissions, self.audit), self.settings)
        self.ollama = ollama or OllamaClient(settings.get("llm.ollama_url"), settings.get("llm.request_timeout_s", 180))
        self.models = ModelManager(self.ollama, settings, hardware)
        self.memory_indexer = MemoryIndexer(self.store, self.ollama, self.models)
        self.extractor = MemoryExtractor(self)
        self.web = web or WebClient(settings)
        self.launcher = launcher or default_launcher
        from .assistant import Assistant
        from ..missions.manager import MissionManager
        self.assistant = Assistant(self)
        self.missions = MissionManager(self)
        from .notify import Notifier
        self.notifier = Notifier(self)   # annonces vocales + écran (minuteurs, rappels, applis locales…)
        self.voice = None  # VoiceService local (micro du PC), attaché si la voix est activée
        from ..satellite.hub import SatelliteHub
        self.satellites = SatelliteHub(self)  # micros/enceintes déportés (pièces) via le réseau
        self.killswitch.on_change(self._on_killswitch)
        self.permissions.on_approval_event(lambda ev, ap: self.events.emit("approval", action=ev, approval=ap))
        expired = self.store.expire_memories()
        if expired:
            log.info("%d information(s) temporaire(s) devenue(s) obsolète(s)", expired)

    def project_folder(self, project: dict) -> Path:
        if project.get("folder"):
            p = Path(project["folder"])
        else:
            safe = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in project["name"]).strip()
            p = self.settings.workspace / "projets" / safe
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _on_killswitch(self, engaged: bool) -> None:
        if engaged:
            self.assistant.interrupt()
            n = self.missions.pause_all("Arrêt d'urgence")
            d = self.permissions.deny_all_pending("emergency_stop")
            if getattr(self, "claude_code", None) is not None:
                self.claude_code.cancel_all()
            if self.voice:
                self.voice.stop_speaking()
            for sess in list(self.satellites.sessions.values()):
                sess["voice"].stop_speaking()
            self.audit.record("system", "emergency_stop", detail=f"{n} mission(s) en pause, {d} approbation(s) refusée(s)")
            self.events.set_state("stopped", self.killswitch.reason)
        else:
            self.audit.record("system", "emergency_release", detail="arrêt d'urgence levé")
            self.events.set_state("idle")

    def health(self) -> dict:
        version = self.ollama.version()
        return {
            "ollama": {"ok": version is not None, "version": version, "url": self.settings.get("llm.ollama_url")},
            "models": {r: self.models.resolve(r) for r in ("chat", "fast", "mission", "embed")},
            "database": {"ok": True, "path": str(self.settings.db_path)},
            "voice": self.voice.status() if self.voice else {"enabled": False},
            "satellites": {"enabled": self.settings.get("satellites.enabled", False),
                           "connected": self.satellites.status()},
            "missions_worker": bool(self.missions._thread and self.missions._thread.is_alive()),
            "emergency_stop": self.killswitch.engaged,
            "state": self.events.state,
        }

    def close(self) -> None:
        self.missions.stop_worker()
        if self.voice:
            self.voice.stop()
        self.db.close()


def build_services(home: Path | None = None, **kw) -> Services:
    return Services(load_settings(home), **kw)
