"""Cadre des outils : déclaration, schéma pour le modèle, exécution sous contrôle des permissions."""
from __future__ import annotations

import inspect
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..security.permissions import Decision, Level, PermissionManager
from ..security.audit import AuditLog

log = logging.getLogger(__name__)


@dataclass
class ToolResult:
    ok: bool
    output: Any = None
    error: str = ""
    status: str = "ok"            # ok | error | needs_approval | denied | stopped
    approval_id: int | None = None
    level: int = 1
    sources: list[dict] = field(default_factory=list)

    def for_model(self, max_chars: int = 6000) -> str:
        if self.status == "needs_approval":
            return (f"ACTION EN ATTENTE : confirmation requise (approbation #{self.approval_id}, niveau {self.level}). "
                    f"{self.error} Demande à l'utilisateur de confirmer ; n'affirme pas que l'action est faite.")
        if not self.ok:
            return f"ÉCHEC ({self.status}) : {self.error}"
        out = self.output
        text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str, indent=1)
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n…[tronqué, {len(text)} caractères au total]"
        return text

    def to_dict(self) -> dict:
        return {"ok": self.ok, "output": self.output, "error": self.error, "status": self.status,
                "approval_id": self.approval_id, "level": self.level, "sources": self.sources}


@dataclass
class ToolContext:
    services: Any                 # firmin.core.services.Services
    actor: str = "chat"           # chat | voice | mission:<id> | ui
    project_id: int | None = None
    conversation_id: int | None = None
    mission_id: int | None = None
    # outils exécutés pendant le tour : [(nom, args, ToolResult)] (sert à la fenêtre de l'écran de Firmin)
    trace: list = field(default_factory=list, repr=False, compare=False)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable[..., Any]
    level: int | Callable[[ToolContext, dict], int] = Level.SAFE
    summarize: Callable[[dict], str] | None = None
    category: str = "general"
    mission_allowed: bool = True

    def level_for(self, ctx: ToolContext, args: dict) -> int:
        return int(self.level(ctx, args) if callable(self.level) else self.level)

    def summary(self, args: dict) -> str:
        if self.summarize:
            try:
                return self.summarize(args)
            except Exception:
                pass
        return f"{self.name}({json.dumps(args, ensure_ascii=False, default=str)[:300]})"

    def schema(self) -> dict:
        return {"type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


class ToolRegistry:
    def __init__(self, permissions: PermissionManager, audit: AuditLog):
        self.tools: dict[str, Tool] = {}
        self.permissions = permissions
        self.audit = audit

    def register(self, tool: Tool) -> Tool:
        if tool.name in self.tools:
            raise ValueError(f"Outil déjà enregistré : {tool.name}")
        self.tools[tool.name] = tool
        return tool

    def get(self, name: str) -> Tool | None:
        return self.tools.get(name)

    def schemas(self, names: list[str] | None = None, for_mission: bool = False) -> list[dict]:
        tools = [t for n, t in self.tools.items() if names is None or n in names]
        if for_mission:
            tools = [t for t in tools if t.mission_allowed]
        return [t.schema() for t in tools]

    def describe(self) -> list[dict]:
        return [{"name": t.name, "description": t.description, "category": t.category,
                 "level": t.level if isinstance(t.level, int) else "dynamique",
                 "parameters": t.parameters} for t in self.tools.values()]

    def execute(self, name: str, args: dict | str | None, ctx: ToolContext,
                approval_id: int | None = None) -> ToolResult:
        res = self._execute(name, args, ctx, approval_id)
        try:
            ctx.trace.append((name, args if isinstance(args, dict) else {}, res))
            del ctx.trace[:-30]         # missions longues : seuls les derniers comptent
        except AttributeError:          # contexte maison sans trace
            pass
        return res

    def _execute(self, name: str, args: dict | str | None, ctx: ToolContext,
                 approval_id: int | None = None) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            return ToolResult(False, error=f"Outil inconnu : {name}", status="error")
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                return ToolResult(False, error="Arguments JSON invalides", status="error")
        args = _clean_args(tool, args or {})
        try:
            level = tool.level_for(ctx, args)
        except Exception as e:  # le calcul du niveau échoue (ex. chemin hors bac à sable) -> refus
            self.audit.record(ctx.actor, "tool_call", name, None, args, "denied", "blocked", str(e))
            return ToolResult(False, error=str(e), status="denied")
        decision: Decision = self.permissions.check(name, args, level, tool.summary(args), ctx.actor,
                                                    approval_id=approval_id, mission_id=ctx.mission_id)
        if not decision.allowed:
            return ToolResult(False, error=decision.reason, status=decision.status,
                              approval_id=decision.approval_id, level=level)
        started = time.monotonic()
        try:
            out = tool.func(ctx, **args)
            res = out if isinstance(out, ToolResult) else ToolResult(True, out)
            res.level = level
        except TypeError as e:
            res = ToolResult(False, error=f"Paramètres invalides pour {name} : {e}", status="error", level=level)
        except Exception as e:
            log.exception("Outil %s en échec", name)
            res = ToolResult(False, error=f"{e.__class__.__name__}: {e}", status="error", level=level)
        ms = int((time.monotonic() - started) * 1000)
        self.audit.record(ctx.actor, "tool_call", name, level, args, "allowed",
                          "ok" if res.ok else "error", (res.error or "") + f" [{ms} ms]")
        return res


def _clean_args(tool: Tool, args: dict) -> dict:
    """Ne garde que les paramètres déclarés ; convertit les types simples renvoyés en texte par le modèle."""
    props = tool.parameters.get("properties", {})
    sig = inspect.signature(tool.func)
    accepted = set(props) & set(sig.parameters)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        accepted = set(props)                    # outils décrits par une appli externe : fonction à **arguments
    clean = {}
    for k, v in args.items():
        if k not in accepted:
            continue
        typ = props[k].get("type")
        try:
            if typ == "integer" and isinstance(v, str):
                v = int(v)
            elif typ == "number" and isinstance(v, str):
                v = float(v)
            elif typ == "boolean" and isinstance(v, str):
                v = v.lower() in {"true", "1", "oui", "yes"}
        except ValueError:
            pass
        clean[k] = v
    return clean


def params(required: list[str] | None = None, **props: dict) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


def s(desc: str, enum: list[str] | None = None) -> dict:
    d = {"type": "string", "description": desc}
    if enum:
        d["enum"] = enum
    return d


def i(desc: str) -> dict:
    return {"type": "integer", "description": desc}


def b(desc: str) -> dict:
    return {"type": "boolean", "description": desc}
