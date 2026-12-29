"""Journal d'audit : chaque action et décision de permission est tracée (SQLite + fichier)."""
from __future__ import annotations

import json
import logging
from typing import Any

from ..memory.db import Database

log = logging.getLogger("firmin.audit")


class AuditLog:
    def __init__(self, db: Database):
        self.db = db

    def record(self, actor: str, action: str, tool: str | None = None, level: int | None = None,
               args: Any = None, decision: str | None = None, outcome: str | None = None,
               detail: str | None = None) -> int:
        args_json = json.dumps(args, ensure_ascii=False, default=str)[:4000] if args is not None else None
        detail = (detail or "")[:4000]
        cur = self.db.execute(
            "INSERT INTO audit_log(actor, action, tool, level, args, decision, outcome, detail) VALUES (?,?,?,?,?,?,?,?)",
            (actor, action, tool, level, args_json, decision, outcome, detail))
        log.info("actor=%s action=%s tool=%s level=%s decision=%s outcome=%s detail=%s",
                 actor, action, tool, level, decision, outcome, detail[:200])
        return cur.lastrowid

    def recent(self, limit: int = 200, action: str | None = None) -> list[dict]:
        if action:
            return self.db.query("SELECT * FROM audit_log WHERE action=? ORDER BY id DESC LIMIT ?", (action, limit))
        return self.db.query("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
