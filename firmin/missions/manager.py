"""Missions autonomes : planification, exécution pas à pas, points de reprise, approbations, rapport final.

Cycle : pending → planning → running ⇄ waiting_approval → done | failed | cancelled ; paused (arrêt d'urgence / manuel).
Chaque étape est persistée (y compris l'historique de l'agent) : un redémarrage reprend là où on s'était arrêté.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone

from ..llm.ollama_client import OllamaError
from ..tools.base import ToolContext

log = logging.getLogger(__name__)

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "steps": {"type": "array", "items": {"type": "object", "properties": {
            "description": {"type": "string"}, "tools": {"type": "array", "items": {"type": "string"}}},
            "required": ["description"]}},
    },
    "required": ["title", "steps"],
}

PLAN_PROMPT = """Tu es le planificateur de missions de Firmin (assistant local). Décompose la mission en {min}-{max}
étapes concrètes, vérifiables et ordonnées. Chaque étape doit pouvoir être réalisée avec les outils disponibles.
Termine par une étape de synthèse et d'enregistrement du rapport (outil save_report).
Outils disponibles : {tools}
Projet : {project}
Mission : {objective}
Réponds en JSON : {{"title": "...", "steps": [{{"description": "...", "tools": ["..."]}}]}}"""

STEP_SYSTEM = """Tu es Firmin et tu exécutes une mission en autonomie, sans l'utilisateur.
Mission : {objective}
Projet : {project}
Étape {idx}/{total} : {step}
Résultats des étapes précédentes :
{previous}

Règles : utilise les outils nécessaires pour CETTE étape uniquement. Ne fabrique aucune donnée : si une information
manque, dis-le. Distingue faits (avec sources URL) et hypothèses. Si une action est refusée ou en attente,
adapte-toi sans contourner la sécurité. Termine par un compte rendu de l'étape (5 à 15 lignes) commençant par
« RÉSULTAT : »."""

REPORT_PROMPT = """Rédige le compte rendu final de la mission en Markdown, en français.
Mission : {objective}
Résultats des étapes :
{steps}

Structure : ## Synthèse (5 lignes max) · ## Résultats détaillés · ## Faits sourcés vs hypothèses ·
## Points d'incertitude · ## Prochaines étapes recommandées · ## Sources (liste d'URL citées).
N'invente aucune source ni aucun chiffre absent des résultats."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class MissionManager:
    def __init__(self, services):
        self.sv = services
        self.db = services.db
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.current_mission: int | None = None

    # -------------------------------------------------------------- API publique
    def create(self, objective: str, title: str = "", project_id: int | None = None) -> dict:
        if not objective.strip():
            raise ValueError("Objectif vide")
        cur = self.db.execute("INSERT INTO missions(project_id, title, objective) VALUES (?,?,?)",
                              (project_id, title or objective[:80], objective.strip()))
        m = self.get(cur.lastrowid)
        self.sv.audit.record("ui", "mission", None, None, {"objective": objective}, None, "ok", f"mission #{m['id']} créée")
        self.sv.events.emit("mission", action="created", mission=m)
        self._wake.set()
        return m

    def get(self, mission_id: int, with_steps: bool = False) -> dict | None:
        m = self.db.one("SELECT * FROM missions WHERE id=?", (mission_id,))
        if not m:
            return None
        m["plan"] = json.loads(m.get("plan") or "[]")
        if with_steps:
            m["steps"] = self.steps(mission_id)
        return m

    def steps(self, mission_id: int) -> list[dict]:
        rows = self.db.query("SELECT * FROM mission_steps WHERE mission_id=? ORDER BY idx", (mission_id,))
        for r in rows:
            state = json.loads(r.get("args") or "{}")
            r["pending_call"] = state.get("pending_call")
            r.pop("args", None)
        return rows

    def list(self, status: str | None = None, project_id: int | None = None) -> list[dict]:
        clauses, params = [], []
        if status:
            clauses.append("status=?")
            params.append(status)
        if project_id is not None:
            clauses.append("project_id=?")
            params.append(project_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.db.query(f"SELECT * FROM missions {where} ORDER BY id DESC LIMIT 200", tuple(params))
        for r in rows:
            r["plan"] = json.loads(r.get("plan") or "[]")
            r["progress"] = self._progress(r["id"])
        return rows

    def cancel(self, mission_id: int) -> dict | None:
        self._set_status(mission_id, "cancelled", finished=True)
        for s in self.db.query("SELECT approval_id FROM mission_steps WHERE mission_id=? AND approval_id IS NOT NULL "
                               "AND status='waiting_approval'", (mission_id,)):
            ap = self.sv.permissions.get(s["approval_id"])
            if ap and ap["status"] == "pending":
                self.sv.permissions.resolve(ap["id"], False, "system", "system")
        return self.get(mission_id)

    def pause(self, mission_id: int) -> dict | None:
        m = self.get(mission_id)
        if m and m["status"] in ("pending", "planning", "running", "waiting_approval"):
            self._set_status(mission_id, "paused")
        return self.get(mission_id)

    def resume(self, mission_id: int) -> dict | None:
        m = self.get(mission_id)
        if m and m["status"] in ("paused", "failed"):
            self.db.execute("UPDATE mission_steps SET status='pending', attempts=0 WHERE mission_id=? AND status IN "
                            "('failed','running','waiting_approval')", (mission_id,))
            self._set_status(mission_id, "running" if m["plan"] else "pending")
            self._wake.set()
        return self.get(mission_id)

    def delete(self, mission_id: int) -> bool:
        return self.db.execute("DELETE FROM missions WHERE id=?", (mission_id,)).rowcount > 0

    def notify_approval(self, mission_id: int) -> None:
        self._wake.set()

    def pause_all(self, reason: str) -> int:
        cur = self.db.execute("UPDATE missions SET status='paused', error=?, updated_at=? WHERE status IN "
                              "('pending','planning','running','waiting_approval')", (reason, _now()))
        self.sv.events.emit("mission", action="paused_all", reason=reason)
        return cur.rowcount

    # ------------------------------------------------------------------ worker
    def start_worker(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.recover()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="firmin-missions", daemon=True)
        self._thread.start()

    def stop_worker(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def recover(self) -> int:
        """Après un arrêt brutal : les étapes « running » repassent en « pending »."""
        n = self.db.execute("UPDATE mission_steps SET status='pending' WHERE status='running'").rowcount
        self.db.execute("UPDATE missions SET status='pending' WHERE status='planning'")
        if n:
            log.info("%d étape(s) de mission reprise(s) après interruption", n)
        return n

    def _loop(self) -> None:
        poll = self.sv.settings.get("missions.worker_poll_s", 2.0)
        while not self._stop.is_set():
            try:
                worked = self.tick()
            except Exception:
                log.exception("Boucle de missions en échec")
                worked = False
            if not worked:
                self._wake.wait(poll)
                self._wake.clear()

    def tick(self) -> bool:
        """Fait progresser une mission d'une étape. Renvoie True si du travail a été fait."""
        if self.sv.killswitch.engaged:
            return False
        self._refresh_waiting()
        m = self.db.one("SELECT id FROM missions WHERE status IN ('pending','running') ORDER BY id LIMIT 1")
        if not m:
            return False
        self.current_mission = m["id"]
        try:
            self._advance(m["id"])
        finally:
            self.current_mission = None
        return True

    def run_until_idle(self, max_ticks: int = 100) -> None:
        """Exécution synchrone (tests / CLI)."""
        for _ in range(max_ticks):
            if not self.tick():
                return

    # --------------------------------------------------------------- exécution
    def _advance(self, mission_id: int) -> None:
        m = self.get(mission_id)
        if m["status"] == "pending":
            self._plan(m)
            return
        step = self.db.one("SELECT * FROM mission_steps WHERE mission_id=? AND status='pending' ORDER BY idx LIMIT 1",
                           (mission_id,))
        if step is None:
            self._finish(m)
            return
        self._run_step(m, step)

    def _plan(self, m: dict) -> None:
        self._set_status(m["id"], "planning", started=True)
        self.sv.events.set_state("working", f"Mission #{m['id']} : planification")
        project = self.sv.store.get_project(m["project_id"]) if m["project_id"] else None
        tools = ", ".join(t["function"]["name"] for t in self.sv.tools.schemas(for_mission=True))
        max_steps = self.sv.settings.get("missions.max_steps", 12)
        prompt = PLAN_PROMPT.format(min=2, max=min(8, max_steps), tools=tools,
                                    project=project["name"] if project else "aucun", objective=m["objective"])
        try:
            msg = self.sv.ollama.chat(self.sv.models.resolve("mission"), [{"role": "user", "content": prompt}],
                                      fmt=PLAN_SCHEMA, options={"temperature": 0.2}, think=False)
            plan = json.loads(msg.get("content") or "{}")
            steps = [s for s in plan.get("steps", []) if s.get("description")][:max_steps]
            if not steps:
                raise ValueError("Plan vide")
        except (OllamaError, ValueError, json.JSONDecodeError) as e:
            if self._status(m["id"]) != "planning":
                return
            self._fail(m["id"], f"Planification impossible : {e}")
            return
        with self.db.tx() as c:
            # annulée ou mise en pause pendant la réflexion du modèle : le plan est abandonné
            if c.execute("UPDATE missions SET plan=?, title=?, status='running', updated_at=? "
                         "WHERE id=? AND status='planning'",
                         (json.dumps(steps, ensure_ascii=False), plan.get("title") or m["title"], _now(),
                          m["id"])).rowcount == 0:
                return
            c.execute("DELETE FROM mission_steps WHERE mission_id=?", (m["id"],))
            for i, s in enumerate(steps, 1):
                c.execute("INSERT INTO mission_steps(mission_id, idx, description, tool) VALUES (?,?,?,?)",
                          (m["id"], i, s["description"], ",".join(s.get("tools") or [])))
        self.sv.events.emit("mission", action="planned", mission=self.get(m["id"], with_steps=True))

    def _previous_results(self, mission_id: int, upto: int) -> str:
        rows = self.db.query("SELECT idx, description, status, output FROM mission_steps WHERE mission_id=? AND idx<? "
                             "ORDER BY idx", (mission_id, upto))
        if not rows:
            return "(aucune)"
        return "\n".join(f"Étape {r['idx']} [{r['status']}] {r['description']} → {(r['output'] or '')[:1500]}"
                         for r in rows)

    def _run_step(self, m: dict, step: dict) -> None:
        sv = self.sv
        mid = m["id"]
        total = self.db.one("SELECT COUNT(*) n FROM mission_steps WHERE mission_id=?", (mid,))["n"]
        self.db.execute("UPDATE mission_steps SET status='running', attempts=attempts+1, started_at=? WHERE id=?",
                        (_now(), step["id"]))
        sv.events.set_state("working", f"Mission #{mid} : étape {step['idx']}/{total}")
        sv.events.emit("mission", action="step_started", mission_id=mid, step=step["idx"], description=step["description"])
        state = json.loads(step.get("args") or "{}")
        project = sv.store.get_project(m["project_id"]) if m["project_id"] else None
        ctx = ToolContext(sv, actor=f"mission:{mid}", project_id=m["project_id"], mission_id=mid)
        messages = state.get("messages") or [
            {"role": "system", "content": STEP_SYSTEM.format(
                objective=m["objective"], project=project["name"] if project else "aucun", idx=step["idx"],
                total=total, step=step["description"], previous=self._previous_results(mid, step["idx"]))},
            {"role": "user", "content": f"Exécute l'étape {step['idx']} : {step['description']}"}]
        sources = state.get("sources", [])

        # Reprise d'un appel d'outil qui attendait une approbation
        pending = state.get("pending_call")
        if pending:
            ap = sv.permissions.get(pending["approval_id"])
            status = ap["status"] if ap else "expired"
            if status == "pending":
                self.db.execute("UPDATE mission_steps SET status='waiting_approval' WHERE id=?", (step["id"],))
                self._set_status(mid, "waiting_approval")
                return
            if status == "approved":
                res = sv.tools.execute(pending["name"], pending["args"], ctx, approval_id=ap["id"])
            else:
                res = None
            content = res.for_model() if res else f"ACTION REFUSÉE ou expirée (approbation #{pending['approval_id']}). " \
                                                  "Poursuis sans cette action."
            if res:
                sources.extend(res.sources)
            messages.append({"role": "tool", "tool_name": pending["name"], "content": content})
            state.pop("pending_call", None)

        tools = sv.tools.schemas(for_mission=True)
        model = sv.models.resolve("mission")
        try:
            for _round in range(sv.settings.get("llm.max_tool_rounds", 6) + 1):
                if sv.killswitch.engaged or self._status(mid) in ("cancelled", "paused"):
                    self.db.execute("UPDATE mission_steps SET status='pending', args=? WHERE id=?",
                                    (json.dumps({"messages": messages, "sources": sources}, ensure_ascii=False),
                                     step["id"]))
                    return
                msg = sv.ollama.chat(model, messages, tools=tools, options={"temperature": 0.3}, think=False)
                calls = msg.get("tool_calls") or []
                content = msg.get("content") or ""
                if not calls:
                    output = content.strip() or "RÉSULTAT : (vide)"
                    if sources:
                        output += "\nSources : " + ", ".join(s["url"] for s in sources[:12])
                    self.db.execute("UPDATE mission_steps SET status='done', output=?, finished_at=?, args=? WHERE id=?",
                                    (output, _now(), json.dumps({"sources": sources}), step["id"]))
                    sv.events.emit("mission", action="step_done", mission_id=mid, step=step["idx"])
                    return
                messages.append({"role": "assistant", "content": content, "tool_calls": calls})
                for call in calls:
                    fn = call.get("function", {})
                    name, args = fn.get("name", ""), fn.get("arguments", {}) or {}
                    if sv.tools.get(name) and not sv.tools.get(name).mission_allowed:
                        messages.append({"role": "tool", "tool_name": name,
                                         "content": "ÉCHEC : outil non autorisé en mission autonome."})
                        continue
                    res = sv.tools.execute(name, args, ctx)
                    if res.status == "needs_approval":
                        state = {"messages": messages, "sources": sources,
                                 "pending_call": {"name": name, "args": args, "approval_id": res.approval_id}}
                        self.db.execute("UPDATE mission_steps SET status='waiting_approval', approval_id=?, args=? "
                                        "WHERE id=?", (res.approval_id, json.dumps(state, ensure_ascii=False, default=str),
                                                       step["id"]))
                        if self._status(mid) == "running":      # sinon : annulée ou en pause entre-temps
                            self._set_status(mid, "waiting_approval")
                        sv.events.emit("mission", action="waiting_approval", mission_id=mid, approval_id=res.approval_id)
                        return
                    sources.extend(res.sources)
                    messages.append({"role": "tool", "tool_name": name, "content": res.for_model()})
            raise RuntimeError("Nombre maximal d'appels d'outils atteint pour l'étape")
        except Exception as e:
            log.warning("Mission %s étape %s en échec : %s", mid, step["idx"], e)
            attempts = self.db.one("SELECT attempts FROM mission_steps WHERE id=?", (step["id"],))["attempts"]
            if attempts <= sv.settings.get("missions.max_retries", 2):
                self.db.execute("UPDATE mission_steps SET status='pending', error=?, args='{}' WHERE id=?",
                                (str(e), step["id"]))
                time.sleep(min(2 ** attempts, 10) if not isinstance(e, OllamaError) or attempts > 1 else 0.5)
            else:
                self.db.execute("UPDATE mission_steps SET status='failed', error=?, output=?, finished_at=? WHERE id=?",
                                (str(e), f"ÉCHEC après {attempts} tentatives : {e}", _now(), step["id"]))
                sv.events.emit("mission", action="step_failed", mission_id=mid, step=step["idx"], error=str(e))

    def _refresh_waiting(self) -> None:
        """Repasse en « running » les missions dont l'approbation a été traitée."""
        for row in self.db.query("SELECT s.id, s.mission_id, s.approval_id FROM mission_steps s JOIN missions m "
                                 "ON m.id=s.mission_id WHERE s.status='waiting_approval' AND m.status='waiting_approval'"):
            ap = self.sv.permissions.get(row["approval_id"]) if row["approval_id"] else None
            if not ap or ap["status"] != "pending":
                self.db.execute("UPDATE mission_steps SET status='pending' WHERE id=?", (row["id"],))
                self._set_status(row["mission_id"], "running")

    def _finish(self, m: dict) -> None:
        sv = self.sv
        rows = self.db.query("SELECT idx, description, status, output FROM mission_steps WHERE mission_id=? ORDER BY idx",
                             (m["id"],))
        steps_txt = "\n\n".join(f"### Étape {r['idx']} — {r['description']} [{r['status']}]\n{r['output']}" for r in rows)
        failed = [r for r in rows if r["status"] == "failed"]
        try:
            msg = sv.ollama.chat(sv.models.resolve("mission"),
                                 [{"role": "user", "content": REPORT_PROMPT.format(objective=m["objective"],
                                                                                   steps=steps_txt[:24000])}],
                                 options={"temperature": 0.2}, think=False)
            report = (msg.get("content") or "").strip()
        except OllamaError as e:
            report = f"(Synthèse automatique indisponible : {e})\n\n{steps_txt}"
        if failed:
            report += f"\n\n> ⚠️ {len(failed)} étape(s) en échec : " + ", ".join(str(r["idx"]) for r in failed)
        ctx = ToolContext(sv, actor=f"mission:{m['id']}", project_id=m["project_id"], mission_id=m["id"])
        project = sv.store.get_project(m["project_id"]) if m["project_id"] else None
        saved = sv.tools.execute("save_report", {"title": f"Mission {m['id']} - {m['title']}", "content": report,
                                                 **({"project": project["name"]} if project else {})}, ctx)
        path = saved.output.get("saved") if saved.ok else None
        result = report + (f"\n\n_Rapport enregistré : {path}_" if path else "")
        status = "failed" if failed and len(failed) == len(rows) else "done"
        if self.db.execute("UPDATE missions SET status=?, result=?, finished_at=?, updated_at=? "
                           "WHERE id=? AND status='running'",
                           (status, result, _now(), _now(), m["id"])).rowcount == 0:
            return                                       # annulée ou en pause pendant la synthèse
        sv.store.add_memory(f"Mission « {m['title']} » terminée le {datetime.now():%d/%m/%Y}"
                            + (f", rapport : {path}" if path else ""),
                            kind="note", status="important", importance=3, project_id=m["project_id"], source="mission")
        sv.events.emit("mission", action="finished", mission=self.get(m["id"]))
        sv.events.set_state("idle")

    # ------------------------------------------------------------------ interne
    def _status(self, mission_id: int) -> str | None:
        r = self.db.one("SELECT status FROM missions WHERE id=?", (mission_id,))
        return r["status"] if r else None

    def _progress(self, mission_id: int) -> dict:
        r = self.db.one("SELECT COUNT(*) total, SUM(status='done') done, SUM(status='failed') failed FROM mission_steps "
                        "WHERE mission_id=?", (mission_id,))
        return {"total": r["total"] or 0, "done": r["done"] or 0, "failed": r["failed"] or 0}

    def _set_status(self, mission_id: int, status: str, started: bool = False, finished: bool = False) -> None:
        sets = "status=?, updated_at=?"
        params: list = [status, _now()]
        if started:
            sets += ", started_at=COALESCE(started_at, ?)"
            params.append(_now())
        if finished:
            sets += ", finished_at=?"
            params.append(_now())
        self.db.execute(f"UPDATE missions SET {sets} WHERE id=?", (*params, mission_id))
        self.sv.events.emit("mission", action="status", mission_id=mission_id, status=status)

    def _fail(self, mission_id: int, error: str) -> None:
        self.db.execute("UPDATE missions SET status='failed', error=?, finished_at=?, updated_at=? WHERE id=?",
                        (error, _now(), _now(), mission_id))
        self.sv.events.emit("mission", action="failed", mission_id=mission_id, error=error)
        self.sv.events.set_state("idle")
