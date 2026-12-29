"""Outils mémoire et gestion de projets (tâches, objectifs, décisions)."""
from __future__ import annotations

from ..security.permissions import Level
from .base import Tool, ToolContext, ToolRegistry, ToolResult, i, params, s

KINDS = ["profile", "preference", "fact", "decision", "goal", "hypothesis", "note"]
STATUSES = ["temporary", "important", "confirmed", "hypothesis", "obsolete"]


def _project_id(ctx: ToolContext, project: str | None, create: bool = False) -> int | None:
    store = ctx.services.store
    if project:
        if project.strip().lower() in {"global", "aucun", "none"}:
            return None
        p = store.get_project_by_name(project)
        if not p and create:
            p = store.create_project(project)
        if not p:
            raise ValueError(f"Projet inconnu : {project}. Projets existants : "
                             + ", ".join(x["name"] for x in store.list_projects()) or "aucun")
        return p["id"]
    return ctx.project_id


def remember(ctx: ToolContext, content: str, kind: str = "fact", status: str = "important",
             importance: int = 3, project: str | None = None) -> ToolResult:
    if kind == "decision" and status == "important":
        status = "confirmed"
    if kind == "hypothesis":
        status = "hypothesis"
    pid = _project_id(ctx, project)
    m = ctx.services.store.add_memory(content, kind=kind, status=status, importance=importance, project_id=pid,
                                      source="mission" if ctx.mission_id else "user",
                                      ttl_hours=ctx.services.settings.get("memory.temporary_ttl_hours", 48))
    ctx.services.memory_indexer.index_async(m["id"])
    return ToolResult(True, {"saved": m})


def recall(ctx: ToolContext, query: str, project: str | None = None) -> ToolResult:
    pid = _project_id(ctx, project)
    items = ctx.services.memory_indexer.search(query, pid, limit=10)
    return ToolResult(True, items or "Aucun souvenir pertinent.")


def update_memory(ctx: ToolContext, memory_id: int, status: str | None = None, content: str | None = None,
                  importance: int | None = None) -> ToolResult:
    fields = {k: v for k, v in {"status": status, "content": content, "importance": importance}.items()
              if v is not None}
    m = ctx.services.store.update_memory(memory_id, **fields)
    if not m:
        return ToolResult(False, error=f"Souvenir #{memory_id} introuvable", status="error")
    if content:
        ctx.services.memory_indexer.index_async(memory_id)
    return ToolResult(True, m)


def forget(ctx: ToolContext, memory_id: int) -> ToolResult:
    ok = ctx.services.store.delete_memory(memory_id)
    return ToolResult(ok, f"Souvenir #{memory_id} supprimé" if ok else None,
                      error="" if ok else "Introuvable", status="ok" if ok else "error")


def create_project(ctx: ToolContext, name: str, description: str = "") -> ToolResult:
    p = ctx.services.store.create_project(name, description)
    folder = ctx.services.project_folder(p)
    ctx.services.store.update_project(p["id"], folder=str(folder))
    return ToolResult(True, ctx.services.store.get_project(p["id"]))


def list_projects(ctx: ToolContext) -> ToolResult:
    return ToolResult(True, ctx.services.store.list_projects())


def project_overview(ctx: ToolContext, project: str | None = None) -> ToolResult:
    pid = _project_id(ctx, project)
    if pid is None:
        return ToolResult(False, error="Aucun projet précisé ni actif.", status="error")
    return ToolResult(True, ctx.services.store.project_summary(pid))


def add_task(ctx: ToolContext, title: str, project: str | None = None, description: str = "",
             priority: int = 2, due_at: str | None = None) -> ToolResult:
    pid = _project_id(ctx, project)
    return ToolResult(True, ctx.services.store.add_task(title, pid, description, priority, due_at))


def list_tasks(ctx: ToolContext, project: str | None = None, include_done: bool = False) -> ToolResult:
    pid = _project_id(ctx, project)
    return ToolResult(True, ctx.services.store.list_tasks(project_id=pid, open_only=not include_done))


def update_task(ctx: ToolContext, task_id: int, status: str | None = None, title: str | None = None,
                priority: int | None = None, due_at: str | None = None) -> ToolResult:
    fields = {k: v for k, v in {"status": status, "title": title, "priority": priority, "due_at": due_at}.items()
              if v is not None}
    t = ctx.services.store.update_task(task_id, **fields)
    return ToolResult(bool(t), t, error="" if t else "Tâche introuvable", status="ok" if t else "error")


def add_goal(ctx: ToolContext, title: str, project: str | None = None, description: str = "",
             target_date: str | None = None) -> ToolResult:
    pid = _project_id(ctx, project)
    return ToolResult(True, ctx.services.store.add_goal(title, pid, description, target_date))


def update_goal(ctx: ToolContext, goal_id: int, progress: int | None = None, status: str | None = None) -> ToolResult:
    fields = {k: v for k, v in {"progress": progress, "status": status}.items() if v is not None}
    g = ctx.services.store.update_goal(goal_id, **fields)
    return ToolResult(bool(g), g, error="" if g else "Objectif introuvable", status="ok" if g else "error")


def record_decision(ctx: ToolContext, decision: str, project: str | None = None, rationale: str = "") -> ToolResult:
    content = decision + (f" (raison : {rationale})" if rationale else "")
    return remember(ctx, content, kind="decision", status="confirmed", importance=4, project=project)


def register(reg: ToolRegistry) -> None:
    P = "Nom du projet (facultatif, par défaut le projet actif)"
    reg.register(Tool("remember", "Enregistre une information durable dans la mémoire (préférence, fait, décision, "
                      "objectif, hypothèse). N'enregistre que ce qui sera utile plus tard.",
                      params(["content"], content=s("Information à retenir, formulée de façon autonome"),
                             kind=s("Type", KINDS), status=s("Statut", STATUSES),
                             importance=i("Importance 1 à 5"), project=s(P)),
                      remember, Level.SAFE, lambda a: f"Mémoriser : {a.get('content', '')[:80]}", "memory"))
    reg.register(Tool("recall", "Cherche dans la mémoire à long terme.",
                      params(["query"], query=s("Sujet recherché"), project=s(P)), recall, Level.SAFE,
                      category="memory"))
    reg.register(Tool("update_memory", "Modifie un souvenir (statut obsolete, confirmed…, contenu, importance).",
                      params(["memory_id"], memory_id=i("Identifiant"), status=s("Nouveau statut", STATUSES),
                             content=s("Nouveau contenu"), importance=i("1 à 5")),
                      update_memory, Level.SAFE, category="memory"))
    reg.register(Tool("forget", "Supprime définitivement un souvenir.", params(["memory_id"], memory_id=i("Identifiant")),
                      forget, Level.CONFIRM, lambda a: f"Supprimer le souvenir #{a.get('memory_id')}", "memory",
                      mission_allowed=False))
    reg.register(Tool("create_project", "Crée un projet indépendant (mémoire, tâches et dossier séparés).",
                      params(["name"], name=s("Nom"), description=s("Description")), create_project, Level.SAFE,
                      category="projects"))
    reg.register(Tool("list_projects", "Liste les projets.", params(), list_projects, Level.SAFE, category="projects"))
    reg.register(Tool("project_overview", "Synthèse d'un projet : tâches ouvertes, objectifs, décisions, mémoire.",
                      params([], project=s(P)), project_overview, Level.SAFE, category="projects"))
    reg.register(Tool("add_task", "Ajoute une tâche.",
                      params(["title"], title=s("Intitulé"), project=s(P), description=s("Détails"),
                             priority=i("1 haute, 2 normale, 3 basse"), due_at=s("Échéance AAAA-MM-JJ")),
                      add_task, Level.SAFE, category="projects"))
    reg.register(Tool("list_tasks", "Liste les tâches.",
                      params([], project=s(P), include_done={"type": "boolean", "description": "Inclure terminées"}),
                      list_tasks, Level.SAFE, category="projects"))
    reg.register(Tool("update_task", "Met à jour une tâche (statut todo|doing|done|cancelled, titre, priorité).",
                      params(["task_id"], task_id=i("Identifiant"), status=s("Statut", ["todo", "doing", "done", "cancelled"]),
                             title=s("Titre"), priority=i("Priorité"), due_at=s("Échéance")),
                      update_task, Level.SAFE, category="projects"))
    reg.register(Tool("add_goal", "Ajoute un objectif suivi.",
                      params(["title"], title=s("Objectif"), project=s(P), description=s("Détails"),
                             target_date=s("Date cible AAAA-MM-JJ")), add_goal, Level.SAFE, category="projects"))
    reg.register(Tool("update_goal", "Met à jour la progression (0-100) ou le statut d'un objectif.",
                      params(["goal_id"], goal_id=i("Identifiant"), progress=i("0 à 100"),
                             status=s("Statut", ["active", "achieved", "abandoned"])),
                      update_goal, Level.SAFE, category="projects"))
    reg.register(Tool("record_decision", "Enregistre une décision confirmée par l'utilisateur.",
                      params(["decision"], decision=s("Décision"), project=s(P), rationale=s("Justification")),
                      record_decision, Level.SAFE, category="projects"))
