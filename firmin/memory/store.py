"""Mémoire structurée : projets, conversations, souvenirs, tâches, objectifs, missions."""
from __future__ import annotations

import json
import re
import struct
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .db import Database

MEMORY_KINDS = {"profile", "preference", "fact", "decision", "goal", "hypothesis", "note"}
MEMORY_STATUSES = {"temporary", "important", "confirmed", "hypothesis", "obsolete"}
TASK_STATUSES = {"todo", "doing", "done", "cancelled"}
GOAL_STATUSES = {"active", "achieved", "abandoned"}
PROJECT_STATUSES = {"active", "paused", "archived"}


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _fts_query(text: str) -> str:
    words = [w for w in re.findall(r"\w+", text.lower()) if len(w) > 2]
    if not words:
        return ""
    return " OR ".join(f'"{w}"*' if len(w) > 3 else f'"{w}"' for w in words[:16])


def pack_vector(vec: Iterable[float]) -> bytes:
    vec = list(vec)
    return struct.pack(f"{len(vec)}f", *vec)


def unpack_vector(blob: bytes) -> list[float]:
    return list(struct.unpack(f"{len(blob) // 4}f", blob))


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


class MemoryStore:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ projets
    def create_project(self, name: str, description: str = "", folder: str = "") -> dict:
        name = name.strip()
        if not name:
            raise ValueError("Nom de projet vide")
        existing = self.get_project_by_name(name)
        if existing:
            return existing
        cur = self.db.execute(
            "INSERT INTO projects(name, description, folder) VALUES (?,?,?)", (name, description, folder)
        )
        return self.get_project(cur.lastrowid)

    def get_project(self, project_id: int) -> dict | None:
        return self.db.one("SELECT * FROM projects WHERE id=?", (project_id,))

    def get_project_by_name(self, name: str) -> dict | None:
        return self.db.one("SELECT * FROM projects WHERE name=? COLLATE NOCASE", (name.strip(),))

    def list_projects(self, include_archived: bool = False) -> list[dict]:
        sql = "SELECT * FROM projects"
        if not include_archived:
            sql += " WHERE status != 'archived'"
        return self.db.query(sql + " ORDER BY updated_at DESC, id DESC")

    def update_project(self, project_id: int, **fields: Any) -> dict | None:
        allowed = {"name", "description", "status", "folder"}
        if "status" in fields and fields["status"] not in PROJECT_STATUSES:
            raise ValueError(f"Statut de projet invalide : {fields['status']}")
        return self._update("projects", project_id, allowed, fields, self.get_project)

    def delete_project(self, project_id: int) -> bool:
        return self.db.execute("DELETE FROM projects WHERE id=?", (project_id,)).rowcount > 0

    # ------------------------------------------------------------ conversations
    def create_conversation(self, title: str = "Nouvelle conversation", project_id: int | None = None) -> dict:
        cur = self.db.execute("INSERT INTO conversations(title, project_id) VALUES (?,?)", (title, project_id))
        return self.get_conversation(cur.lastrowid)

    def get_conversation(self, conv_id: int) -> dict | None:
        return self.db.one("SELECT * FROM conversations WHERE id=?", (conv_id,))

    def list_conversations(self, limit: int = 50, project_id: int | None = None) -> list[dict]:
        if project_id is None:
            return self.db.query(
                "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS message_count "
                "FROM conversations c ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,))
        return self.db.query(
            "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS message_count "
            "FROM conversations c WHERE project_id=? ORDER BY updated_at DESC, id DESC LIMIT ?", (project_id, limit))

    def update_conversation(self, conv_id: int, **fields: Any) -> dict | None:
        return self._update("conversations", conv_id, {"title", "project_id"}, fields, self.get_conversation)

    def delete_conversation(self, conv_id: int) -> bool:
        return self.db.execute("DELETE FROM conversations WHERE id=?", (conv_id,)).rowcount > 0

    def add_message(self, conv_id: int, role: str, content: str, meta: dict | None = None) -> dict:
        cur = self.db.execute(
            "INSERT INTO messages(conversation_id, role, content, meta) VALUES (?,?,?,?)",
            (conv_id, role, content, json.dumps(meta or {}, ensure_ascii=False)),
        )
        self.db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (utcnow(), conv_id))
        return self.db.one("SELECT * FROM messages WHERE id=?", (cur.lastrowid,))

    def get_messages(self, conv_id: int, limit: int | None = None) -> list[dict]:
        if limit:
            rows = self.db.query(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?", (conv_id, limit))
            rows.reverse()
        else:
            rows = self.db.query("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (conv_id,))
        for r in rows:
            r["meta"] = json.loads(r.get("meta") or "{}")
        return rows

    def search_messages(self, text: str, limit: int = 20) -> list[dict]:
        return self.db.query(
            "SELECT m.*, c.title AS conversation_title FROM messages m JOIN conversations c ON c.id=m.conversation_id "
            "WHERE m.content LIKE ? ORDER BY m.id DESC LIMIT ?", (f"%{text}%", limit))

    # ----------------------------------------------------------------- souvenirs
    def add_memory(
        self,
        content: str,
        kind: str = "fact",
        status: str = "important",
        importance: int = 3,
        project_id: int | None = None,
        source: str = "user",
        ttl_hours: float | None = None,
        embedding: list[float] | None = None,
    ) -> dict:
        content = content.strip()
        if not content:
            raise ValueError("Souvenir vide")
        if kind not in MEMORY_KINDS:
            raise ValueError(f"Type de souvenir invalide : {kind}")
        if status not in MEMORY_STATUSES:
            raise ValueError(f"Statut de souvenir invalide : {status}")
        importance = max(1, min(5, int(importance)))
        dup = self.db.one(
            "SELECT * FROM memories WHERE content=? COLLATE NOCASE AND IFNULL(project_id,0)=IFNULL(?,0) "
            "AND status!='obsolete'", (content, project_id))
        if dup:
            return dup
        expires = None
        if status == "temporary":
            expires = (datetime.now(timezone.utc) + timedelta(hours=ttl_hours or 48)).strftime("%Y-%m-%d %H:%M:%S")
        cur = self.db.execute(
            "INSERT INTO memories(project_id, kind, status, content, importance, source, expires_at, embedding) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (project_id, kind, status, content, importance, source, expires,
             pack_vector(embedding) if embedding else None),
        )
        return self.get_memory(cur.lastrowid)

    def get_memory(self, memory_id: int) -> dict | None:
        row = self.db.one("SELECT * FROM memories WHERE id=?", (memory_id,))
        if row:
            row.pop("embedding", None)
        return row

    def update_memory(self, memory_id: int, **fields: Any) -> dict | None:
        if "kind" in fields and fields["kind"] not in MEMORY_KINDS:
            raise ValueError("Type de souvenir invalide")
        if "status" in fields and fields["status"] not in MEMORY_STATUSES:
            raise ValueError("Statut de souvenir invalide")
        if fields.get("status") and fields["status"] != "temporary":
            fields["expires_at"] = None
        if "content" in fields:
            fields["embedding"] = None  # à recalculer
        return self._update("memories", memory_id,
                            {"content", "kind", "status", "importance", "project_id", "expires_at", "embedding"},
                            fields, self.get_memory)

    def set_embedding(self, memory_id: int, embedding: list[float]) -> None:
        self.db.execute("UPDATE memories SET embedding=? WHERE id=?", (pack_vector(embedding), memory_id))

    def delete_memory(self, memory_id: int) -> bool:
        return self.db.execute("DELETE FROM memories WHERE id=?", (memory_id,)).rowcount > 0

    def list_memories(self, project_id: int | None = None, kind: str | None = None, status: str | None = None,
                      include_obsolete: bool = False, scope: str = "all", limit: int = 200) -> list[dict]:
        clauses, params = [], []
        if scope == "global":
            clauses.append("project_id IS NULL")
        elif scope == "project":
            clauses.append("project_id = ?")
            params.append(project_id)
        elif project_id is not None:
            clauses.append("(project_id = ? OR project_id IS NULL)")
            params.append(project_id)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if status:
            clauses.append("status = ?")
            params.append(status)
        elif not include_obsolete:
            clauses.append("status != 'obsolete'")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.db.query(
            f"SELECT id, project_id, kind, status, content, importance, source, expires_at, created_at, updated_at "
            f"FROM memories {where} ORDER BY importance DESC, updated_at DESC LIMIT ?", (*params, limit))
        return rows

    def search_memories(self, text: str, project_id: int | None = None, limit: int = 8,
                        query_embedding: list[float] | None = None) -> list[dict]:
        """Recherche hybride : plein texte (FTS5/BM25) + similarité vectorielle si disponible.

        Isolation des projets : on ne renvoie que la mémoire globale + celle du projet actif.
        """
        scope_sql = "(m.project_id IS NULL" + (" OR m.project_id = ?)" if project_id is not None else ")")
        scope_params: tuple = (project_id,) if project_id is not None else ()
        scores: dict[int, float] = {}
        q = _fts_query(text)
        if q:
            rows = self.db.query(
                f"SELECT m.id, bm25(memories_fts) AS rank FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid "
                f"WHERE memories_fts MATCH ? AND m.status != 'obsolete' AND {scope_sql} ORDER BY rank LIMIT 40",
                (q, *scope_params))
            for i, r in enumerate(rows):
                scores[r["id"]] = scores.get(r["id"], 0) + 1.0 / (1 + i)
        if query_embedding:
            rows = self.db.query(
                f"SELECT m.id, m.embedding FROM memories m WHERE m.embedding IS NOT NULL AND m.status != 'obsolete' "
                f"AND {scope_sql}", scope_params)
            sims = sorted(((cosine(query_embedding, unpack_vector(r["embedding"])), r["id"]) for r in rows),
                          reverse=True)[:40]
            for i, (sim, mid) in enumerate(sims):
                if sim > 0.35:
                    scores[mid] = scores.get(mid, 0) + 1.0 / (1 + i) + sim
        # Toujours inclure profil / préférences / décisions confirmées les plus importants
        pinned = self.db.query(
            f"SELECT m.id FROM memories m WHERE m.status IN ('confirmed','important') AND m.importance >= 4 "
            f"AND m.kind IN ('profile','preference','decision') AND {scope_sql} ORDER BY importance DESC LIMIT 4",
            scope_params)
        for r in pinned:
            scores[r["id"]] = scores.get(r["id"], 0) + 0.5
        ids = [mid for mid, _ in sorted(scores.items(), key=lambda kv: -kv[1])][:limit]
        out = [self.get_memory(i) for i in ids]
        return [m for m in out if m]

    def expire_memories(self) -> int:
        """Rend obsolètes les informations temporaires échues. Renvoie le nombre affecté."""
        cur = self.db.execute(
            "UPDATE memories SET status='obsolete', updated_at=? WHERE status='temporary' AND expires_at IS NOT NULL "
            "AND expires_at < ?", (utcnow(), utcnow()))
        return cur.rowcount

    # --------------------------------------------------------------------- tâches
    def add_task(self, title: str, project_id: int | None = None, description: str = "",
                 priority: int = 2, due_at: str | None = None) -> dict:
        if not title.strip():
            raise ValueError("Titre de tâche vide")
        cur = self.db.execute(
            "INSERT INTO tasks(project_id, title, description, priority, due_at) VALUES (?,?,?,?,?)",
            (project_id, title.strip(), description, max(1, min(3, int(priority))), due_at))
        return self.get_task(cur.lastrowid)

    def get_task(self, task_id: int) -> dict | None:
        return self.db.one("SELECT * FROM tasks WHERE id=?", (task_id,))

    def list_tasks(self, project_id: int | None = None, status: str | None = None, open_only: bool = False) -> list[dict]:
        clauses, params = [], []
        if project_id is not None:
            clauses.append("project_id=?")
            params.append(project_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        if open_only:
            clauses.append("status IN ('todo','doing')")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return self.db.query(
            f"SELECT * FROM tasks {where} ORDER BY CASE status WHEN 'doing' THEN 0 WHEN 'todo' THEN 1 ELSE 2 END, "
            f"priority, IFNULL(due_at,'9999'), id", tuple(params))

    def update_task(self, task_id: int, **fields: Any) -> dict | None:
        if "status" in fields and fields["status"] not in TASK_STATUSES:
            raise ValueError("Statut de tâche invalide")
        return self._update("tasks", task_id, {"title", "description", "status", "priority", "due_at", "project_id"},
                            fields, self.get_task)

    def delete_task(self, task_id: int) -> bool:
        return self.db.execute("DELETE FROM tasks WHERE id=?", (task_id,)).rowcount > 0

    # ------------------------------------------------------------------ objectifs
    def add_goal(self, title: str, project_id: int | None = None, description: str = "",
                 target_date: str | None = None) -> dict:
        cur = self.db.execute("INSERT INTO goals(project_id, title, description, target_date) VALUES (?,?,?,?)",
                              (project_id, title.strip(), description, target_date))
        return self.get_goal(cur.lastrowid)

    def get_goal(self, goal_id: int) -> dict | None:
        return self.db.one("SELECT * FROM goals WHERE id=?", (goal_id,))

    def list_goals(self, project_id: int | None = None, status: str | None = None) -> list[dict]:
        clauses, params = [], []
        if project_id is not None:
            clauses.append("project_id=?")
            params.append(project_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return self.db.query(f"SELECT * FROM goals {where} ORDER BY status, IFNULL(target_date,'9999')", tuple(params))

    def update_goal(self, goal_id: int, **fields: Any) -> dict | None:
        if "status" in fields and fields["status"] not in GOAL_STATUSES:
            raise ValueError("Statut d'objectif invalide")
        if "progress" in fields:
            fields["progress"] = max(0, min(100, int(fields["progress"])))
        return self._update("goals", goal_id, {"title", "description", "status", "progress", "target_date"},
                            fields, self.get_goal)

    def delete_goal(self, goal_id: int) -> bool:
        return self.db.execute("DELETE FROM goals WHERE id=?", (goal_id,)).rowcount > 0

    # ----------------------------------------------------------------- kv / divers
    def kv_get(self, key: str, default: str | None = None) -> str | None:
        row = self.db.one("SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else default

    def kv_set(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO kv(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value))

    def project_summary(self, project_id: int) -> dict:
        p = self.get_project(project_id)
        if not p:
            raise KeyError(project_id)
        return {
            "project": p,
            "tasks": self.list_tasks(project_id=project_id, open_only=True),
            "goals": self.list_goals(project_id=project_id, status="active"),
            "decisions": self.list_memories(project_id=project_id, kind="decision", scope="project"),
            "memories": self.list_memories(project_id=project_id, scope="project", limit=30),
        }

    def stats(self) -> dict:
        def count(sql: str) -> int:
            return self.db.one(sql)["n"]
        return {
            "projects": count("SELECT COUNT(*) n FROM projects WHERE status!='archived'"),
            "memories": count("SELECT COUNT(*) n FROM memories WHERE status!='obsolete'"),
            "conversations": count("SELECT COUNT(*) n FROM conversations"),
            "open_tasks": count("SELECT COUNT(*) n FROM tasks WHERE status IN ('todo','doing')"),
            "active_missions": count("SELECT COUNT(*) n FROM missions WHERE status IN ('pending','planning','running','waiting_approval')"),
        }

    # ------------------------------------------------------------------- interne
    def _update(self, table: str, row_id: int, allowed: set[str], fields: dict, getter) -> dict | None:
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return getter(row_id)
        sets = ", ".join(f"{k}=?" for k in fields)
        has_updated = table not in {"mission_steps"}
        if has_updated:
            sets += ", updated_at=?"
        params = list(fields.values()) + ([utcnow()] if has_updated else []) + [row_id]
        self.db.execute(f"UPDATE {table} SET {sets} WHERE id=?", tuple(params))
        return getter(row_id)
