"""Système de permissions à trois niveaux.

Niveau 1 (SAFE)      : exécuté directement (lecture, recherche, ouverture d'une appli autorisée).
Niveau 2 (CONFIRM)   : nécessite une confirmation (« oui » vocal, bouton, ou approbation de mission).
Niveau 3 (SENSITIVE) : autorisation explicite uniquement via l'interface ou la phrase
                       « j'autorise l'action <n> » ; jamais accordée automatiquement.

Une approbation est liée à l'outil ET aux arguments exacts (empreinte) et n'est utilisable qu'une fois.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import IntEnum
from typing import Any

from ..memory.db import Database
from .audit import AuditLog
from .killswitch import KillSwitch


class Level(IntEnum):
    SAFE = 1
    CONFIRM = 2
    SENSITIVE = 3
    FORBIDDEN = 9


@dataclass
class Decision:
    allowed: bool
    level: int
    status: str                 # allowed | needs_approval | denied | stopped
    reason: str = ""
    approval_id: int | None = None


def args_fingerprint(tool: str, args: dict) -> str:
    payload = json.dumps({"tool": tool, "args": args}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


class PermissionManager:
    def __init__(self, db: Database, audit: AuditLog, killswitch: KillSwitch, approval_timeout_s: int = 600):
        self.db = db
        self.audit = audit
        self.killswitch = killswitch
        self.timeout = approval_timeout_s
        self.extended: dict[int, int] = {}   # approbation → délai propre (ex. demandée sur le téléphone : plusieurs heures)
        self._listeners: list = []

    def on_approval_event(self, cb) -> None:
        self._listeners.append(cb)

    def _emit(self, event: str, approval: dict) -> None:
        for cb in list(self._listeners):
            try:
                cb(event, approval)
            except Exception:
                pass

    def check(self, tool: str, args: dict, level: int, summary: str, actor: str,
              approval_id: int | None = None, mission_id: int | None = None) -> Decision:
        if self.killswitch.engaged:
            self.audit.record(actor, "permission", tool, level, args, "denied", "blocked", "arrêt d'urgence actif")
            return Decision(False, level, "stopped", "Arrêt d'urgence actif : aucune action n'est exécutée.")
        if level >= Level.FORBIDDEN:
            self.audit.record(actor, "permission", tool, level, args, "denied", "blocked", summary)
            return Decision(False, level, "denied", "Action interdite par la politique de sécurité de Firmin.")
        if level <= Level.SAFE:
            self.audit.record(actor, "permission", tool, level, args, "allowed", None, summary)
            return Decision(True, level, "allowed")
        # Niveaux 2 et 3 : une approbation valide, inutilisée, pour ces arguments exacts est requise.
        fp = args_fingerprint(tool, args)
        if approval_id is not None:
            ap = self.get(approval_id)
            if ap and ap["status"] == "approved" and ap["fingerprint"] == fp:
                self.db.execute("UPDATE approvals SET status='used' WHERE id=?", (approval_id,))
                self.audit.record(actor, "permission", tool, level, args, "approved", None,
                                  f"approbation #{approval_id} utilisée")
                return Decision(True, level, "allowed", approval_id=approval_id)
            if ap and ap["status"] == "denied":
                self.audit.record(actor, "permission", tool, level, args, "denied", "blocked",
                                  f"approbation #{approval_id} refusée")
                return Decision(False, level, "denied", "Action refusée par l'utilisateur.", approval_id)
            if ap and ap["status"] == "pending":
                return Decision(False, level, "needs_approval", "En attente de confirmation.", approval_id)
        approval = self.request(tool, args, level, summary, mission_id)
        self.audit.record(actor, "permission", tool, level, args, "needs_confirmation", None,
                          f"approbation #{approval['id']} demandée : {summary}")
        return Decision(False, level, "needs_approval",
                        f"Confirmation requise (niveau {level}) : {summary}", approval["id"])

    # ------------------------------------------------------------------ approvals
    def request(self, tool: str, args: dict, level: int, summary: str, mission_id: int | None = None) -> dict:
        payload = json.dumps({"args": args, "fingerprint": args_fingerprint(tool, args)}, ensure_ascii=False,
                             default=str)
        cur = self.db.execute("INSERT INTO approvals(tool, args, level, summary, mission_id) VALUES (?,?,?,?,?)",
                              (tool, payload, int(level), summary, mission_id))
        ap = self.get(cur.lastrowid)
        self._emit("approval_requested", ap)
        return ap

    def get(self, approval_id: int) -> dict | None:
        row = self.db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
        if not row:
            return None
        payload = json.loads(row["args"])
        row["args"] = payload.get("args", {})
        row["fingerprint"] = payload.get("fingerprint")
        if row["status"] == "pending" and self._expired(row["created_at"], self.extended.get(approval_id)):
            self.db.execute("UPDATE approvals SET status='expired', resolved_at=datetime('now') WHERE id=?",
                            (approval_id,))
            row["status"] = "expired"
        return row

    def extend(self, approval_id: int, seconds: int) -> None:
        """Laisse à cette approbation plus de temps que d'habitude (demande envoyée sur le téléphone)."""
        self.extended[approval_id] = int(seconds)

    def _expired(self, created_at: str, timeout: int | None = None) -> bool:
        created = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - created > timedelta(seconds=timeout or self.timeout)

    def pending(self) -> list[dict]:
        rows = self.db.query("SELECT id FROM approvals WHERE status='pending' ORDER BY id")
        out = [self.get(r["id"]) for r in rows]
        return [r for r in out if r and r["status"] == "pending"]

    def resolve(self, approval_id: int, approve: bool, actor: str, channel: str = "ui") -> dict:
        """Approuve ou refuse. Niveau 3 : seul le canal 'ui' ou une phrase explicite ('explicit') est accepté."""
        ap = self.get(approval_id)
        if not ap:
            raise KeyError(f"Approbation #{approval_id} introuvable")
        if ap["status"] != "pending":
            raise ValueError(f"Approbation #{approval_id} déjà traitée ({ap['status']})")
        if approve and ap["level"] >= Level.SENSITIVE and channel not in {"ui", "explicit"}:
            raise PermissionError("Une action de niveau 3 exige une autorisation explicite "
                                  f"(interface ou « j'autorise l'action {approval_id} »).")
        status = "approved" if approve else "denied"
        self.db.execute("UPDATE approvals SET status=?, resolved_at=datetime('now') WHERE id=?",
                        (status, approval_id))
        self.audit.record(actor, "approval", ap["tool"], ap["level"], ap["args"], status, None,
                          f"#{approval_id} via {channel}")
        ap = self.get(approval_id)
        self._emit("approval_resolved", ap)
        return ap

    def deny_all_pending(self, actor: str = "system") -> int:
        n = 0
        for ap in self.pending():
            self.resolve(ap["id"], False, actor, "system")
            n += 1
        return n
