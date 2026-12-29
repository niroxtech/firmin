"""Sélection des modèles locaux selon le matériel, détection et installation guidée."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from .ollama_client import OllamaClient, OllamaError

log = logging.getLogger(__name__)

# Tailles de téléchargement approximatives (Go) — vérifiées sur ollama.com/library (déc. 2026).
CATALOG = {
    "qwen3:1.7b": 1.4,
    "qwen3:4b": 2.5,
    "qwen3:8b": 5.2,
    "qwen3:14b": 9.3,
    "qwen3:30b": 19.0,
    "nomic-embed-text": 0.3,
}


@dataclass
class Recommendation:
    tier: str
    chat: str
    fast: str
    mission: str
    embed: str
    rationale: str

    def models(self) -> list[str]:
        return list(dict.fromkeys([self.chat, self.fast, self.mission, self.embed]))

    def download_gb(self) -> float:
        return round(sum(CATALOG.get(m, 5.0) for m in self.models()), 1)


def recommend(hw: dict) -> Recommendation:
    """Choisit des modèles qui tiennent dans la VRAM (ou la RAM si pas de GPU dédié)."""
    vram = max([g.get("vram_gb", 0) for g in hw.get("gpus", []) if g.get("vendor") == "nvidia"] or [0])
    ram = hw.get("ram_gb", 8) or 8
    embed = "nomic-embed-text"
    if vram >= 20:
        return Recommendation("gpu-24", "qwen3:30b", "qwen3:8b", "qwen3:30b", embed,
                              f"GPU NVIDIA {vram} Go : Qwen3 30B (MoE) pour le raisonnement, 8B pour la voix.")
    if vram >= 10:
        return Recommendation("gpu-12", "qwen3:14b", "qwen3:8b", "qwen3:14b", embed,
                              f"GPU NVIDIA {vram} Go : Qwen3 14B tient entièrement en VRAM.")
    if vram >= 6:
        # Un seul modèle pour tout : pas de déchargement/rechargement entre la voix et le texte sur 8 Go.
        # (qwen3:4b pointe désormais vers une version qui réfléchit toujours : lente et bavarde à l'oral.)
        return Recommendation("gpu-8", "qwen3:8b", "qwen3:8b", "qwen3:8b", embed,
                              f"GPU NVIDIA {vram} Go : Qwen3 8B (5,2 Go) en VRAM pour la voix et le texte.")
    if ram >= 28:  # « 32 Go » apparaissent souvent comme ~31,8 Go
        return Recommendation("cpu-32", "qwen3:8b", "qwen3:4b", "qwen3:30b", embed,
                              f"Pas de GPU NVIDIA exploitable, {ram} Go de RAM : 8B pour le dialogue, "
                              "30B MoE (3B actifs) pour les missions en arrière-plan.")
    if ram >= 14:  # « 16 Go » apparaissent souvent comme ~15,7 Go
        return Recommendation("cpu-16", "qwen3:4b", "qwen3:4b", "qwen3:8b", embed,
                              f"Exécution CPU, {ram} Go de RAM : 4B pour rester fluide, 8B pour les missions.")
    return Recommendation("cpu-8", "qwen3:1.7b", "qwen3:1.7b", "qwen3:4b", embed,
                          f"Machine modeste ({ram} Go) : petits modèles uniquement.")


def preflight(rec: Recommendation, hw: dict, models: list[str] | None = None) -> list[str]:
    """Vérifie l'espace disque et la mémoire avant tout téléchargement. Renvoie les problèmes bloquants."""
    models = models or rec.models()
    need = sum(CATALOG.get(m, 5.0) for m in models)
    problems = []
    free = hw.get("disk_free_gb")
    if free is not None and free < need + 5:
        problems.append(f"Espace disque insuffisant : {free} Go libres, {need + 5:.1f} Go nécessaires (marge 5 Go).")
    ram = hw.get("ram_gb") or 0
    biggest = max((CATALOG.get(m, 5.0) for m in models), default=0)
    vram = max([g.get("vram_gb", 0) for g in hw.get("gpus", [])] or [0])
    if biggest > max(ram * 0.75, vram):
        problems.append(f"Le plus gros modèle ({biggest} Go) dépasse la mémoire disponible (RAM {ram} Go).")
    return problems


class ModelManager:
    def __init__(self, client: OllamaClient, settings, hardware: dict | None = None):
        self.client = client
        self.settings = settings
        self._hw = hardware
        self._installed: list[str] | None = None

    @property
    def hardware(self) -> dict:
        if self._hw is None:
            from .hardware import audit_hardware
            self._hw = audit_hardware(self.settings.home, include_audio=False)
        return self._hw

    def recommendation(self) -> Recommendation:
        return recommend(self.hardware)

    def installed(self, refresh: bool = False) -> list[str]:
        if self._installed is None or refresh:
            try:
                self._installed = [m["name"] for m in self.client.list_models()]
            except OllamaError:
                self._installed = []
        return self._installed

    def is_installed(self, name: str) -> bool:
        names = self.installed()
        return name in names or f"{name}:latest" in names or any(n.split(":")[0] == name for n in names
                                                                  if ":" not in name)

    def resolve(self, role: str) -> str:
        """Modèle effectif pour un rôle (chat | fast | mission | embed)."""
        configured = self.settings.get(f"llm.{role}_model", "auto")
        if configured and configured != "auto":
            return configured
        rec = self.recommendation()
        wanted = getattr(rec, role)
        if self.is_installed(wanted):
            return wanted
        # Repli : meilleur modèle installé du même usage
        installed = self.installed()
        if role == "embed":
            for n in installed:
                if "embed" in n:
                    return n
            return wanted
        chat_like = [n for n in installed if "embed" not in n]
        ranked = sorted(chat_like, key=lambda n: CATALOG.get(n, 0), reverse=True)
        fitting = [n for n in ranked if CATALOG.get(n, 0) <= CATALOG.get(wanted, 99)]
        if fitting:
            return fitting[0]
        if chat_like:
            return chat_like[0]
        return wanted

    def status(self) -> dict:
        rec = self.recommendation()
        roles = {r: self.resolve(r) for r in ("chat", "fast", "mission", "embed")}
        return {
            "ollama_version": self.client.version(),
            "installed": self.installed(refresh=True),
            "running": [m.get("name") for m in self.client.running()],
            "recommendation": rec.__dict__,
            "active": {r: {"model": m, "installed": self.is_installed(m)} for r, m in roles.items()},
            "missing": [m for m in rec.models() if not self.is_installed(m)],
            "download_gb": rec.download_gb(),
        }

    def install(self, models: list[str], progress: Callable[[str, dict], None] | None = None,
                force: bool = False) -> list[str]:
        problems = preflight(self.recommendation(), self.hardware, models)
        if problems and not force:
            raise RuntimeError(" ; ".join(problems))
        done = []
        for m in models:
            if self.is_installed(m):
                continue
            self.client.pull(m, (lambda evt, m=m: progress(m, evt)) if progress else None)
            done.append(m)
        self.installed(refresh=True)
        return done
