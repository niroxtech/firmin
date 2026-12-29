"""Extraction sélective des souvenirs : seules les informations durables sont mémorisées."""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

TRIVIAL = re.compile(r"^\s*(merci|ok|d'accord|oui|non|salut|bonjour|bonsoir|super|parfait|cool|top|ça marche)"
                     r"[\s!.,]*$", re.I)

SCHEMA = {
    "type": "object",
    "properties": {
        "memories": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "kind": {"type": "string",
                             "enum": ["profile", "preference", "fact", "decision", "goal", "hypothesis", "note"]},
                    "status": {"type": "string", "enum": ["temporary", "important", "confirmed", "hypothesis"]},
                    "importance": {"type": "integer"},
                    "scope": {"type": "string", "enum": ["global", "project"]},
                },
                "required": ["content", "kind", "status", "importance", "scope"],
            },
        },
        "obsolete_ids": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["memories", "obsolete_ids"],
}

PROMPT = """Tu es le module de mémoire de Firmin. Analyse le DERNIER message de l'utilisateur (et la réponse) et
décide s'il contient des informations à conserver durablement.

À retenir (exemples) : préférences personnelles, informations de profil, décisions explicitement prises par
l'utilisateur (status "confirmed"), objectifs, faits importants sur un projet, hypothèses de travail (status
"hypothesis"), informations utiles seulement quelques jours (status "temporary").
À IGNORER : politesse, questions, demandes ponctuelles, contenus déjà présents dans la mémoire existante,
informations venant uniquement de l'assistant non validées par l'utilisateur.

Chaque souvenir doit être une phrase autonome à la 3e personne (« L'utilisateur préfère… »).
scope = "project" si l'information concerne le projet actif, sinon "global".
Si un souvenir existant est contredit par le nouveau message, mets son id dans obsolete_ids.
Si rien n'est à retenir, renvoie {{"memories": [], "obsolete_ids": []}}.

Projet actif : {project}
Mémoire existante liée :
{existing}

Message utilisateur : {user}
Réponse de Firmin : {assistant}"""


class MemoryExtractor:
    def __init__(self, services):
        self.sv = services

    def should_consider(self, user_text: str) -> bool:
        if not self.sv.settings.get("memory.auto_extract", True):
            return False
        if len(user_text.strip()) < self.sv.settings.get("memory.extract_min_chars", 25):
            return False
        return not TRIVIAL.match(user_text)

    def extract(self, user_text: str, assistant_text: str, project: dict | None) -> list[dict]:
        if not self.should_consider(user_text):
            return []
        related = self.sv.memory_indexer.search(user_text, project["id"] if project else None, limit=8)
        existing = "\n".join(f"#{m['id']} [{m['kind']}/{m['status']}] {m['content']}" for m in related) or "(aucune)"
        prompt = PROMPT.format(project=project["name"] if project else "aucun", existing=existing,
                               user=user_text[:4000], assistant=assistant_text[:2000])
        model = self.sv.models.resolve("fast")
        try:
            msg = self.sv.ollama.chat(model, [{"role": "user", "content": prompt}], fmt=SCHEMA,
                                      options={"temperature": 0}, think=False,
                                      keep_alive=self.sv.settings.get("llm.keep_alive"))
            data = json.loads(_strip_think(msg.get("content", "")) or "{}")
        except Exception as e:
            log.warning("Extraction mémoire impossible : %s", e)
            return []
        return self.apply(data, project, {m["id"] for m in related})

    def apply(self, data: dict, project: dict | None, allowed_obsolete: set[int]) -> list[dict]:
        saved = []
        for oid in data.get("obsolete_ids", []) or []:
            if oid in allowed_obsolete:
                self.sv.store.update_memory(oid, status="obsolete")
        for item in (data.get("memories") or [])[:5]:
            content = (item.get("content") or "").strip()
            if len(content) < 8:
                continue
            pid = project["id"] if (project and item.get("scope") == "project") else None
            try:
                m = self.sv.store.add_memory(
                    content, kind=item.get("kind", "fact"), status=item.get("status", "important"),
                    importance=int(item.get("importance", 3)), project_id=pid, source="extraction",
                    ttl_hours=self.sv.settings.get("memory.temporary_ttl_hours", 48))
            except ValueError:
                continue
            self.sv.memory_indexer.index_async(m["id"])
            saved.append(m)
        return saved


def _strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
