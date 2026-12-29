"""Orchestrateur conversationnel : contexte, mémoire, appels d'outils, confirmations."""
from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Callable

from ..llm.ollama_client import OllamaError
from . import fastpath
from ..tools.base import ToolContext, ToolResult
from .persona import build_system_prompt

log = logging.getLogger(__name__)

# Confirmer = le message ENTIER est un accord (« ok, quelle heure est-il ? » n'approuve rien).
_YES = (r"(?:oui|ouais|yes|je confirme|confirme|confirmé|vas[- ]y|allez[- ]y|go|d'accord|ok|okay|c'est bon|exécute|"
        r"fais[- ]le|faites[- ]le|valide|approuvé?|envoie|lance|supprime|efface)")
_POLITE = r"(?:merci|s'il (?:te|vous) pla[iî]t|firmin|bien sûr|parfait|très bien)"
YES = re.compile(rf"^\W*(?:{_POLITE}\W+)*{_YES}(?:\W+(?:{_YES}|{_POLITE}))*\W*$", re.I)
NO = re.compile(r"\b(non|no|annuler?|annulez|refuse|stop|attends|attendez|laisse[- ]tomber|laissez[- ]tomber|surtout pas|"
                r"n'en fais rien|ne (?:le |la |les )?(?:fais|lance|supprime|envoie|efface)|pas maintenant)\b", re.I)
DIRECT_TOOLS = {"work_on_project"}
EXPLICIT = re.compile(r"j'?\s*autorise\s+l'?\s*action\s*(?:n[°o]\s*)?#?\s*(\d+)", re.I)


# Début typique d'un raisonnement interne qui « fuit » sans balise <think> (modèles qui réfléchissent toujours,
# ex. Qwen3 « thinking-2507 » : le modèle commence directement par son raisonnement en anglais puis écrit </think>)
LEAK_START = re.compile(r"^\s*(okay|alright|hmm+|let me|let's see|first,|the user|we need|i need|i should|wait,|so the)\b",
                        re.I)


LEAKY_MODELS: set[str] = set()

# Demande mal entendue : une phrase courte pour faire répéter, jamais d'exemples ni la demande recopiée
REPEAT = "Je n'ai pas compris, Monsieur. Vous pouvez répéter ?"
_SORRY = re.compile(r"(?i)^\s*(?:(?:je suis )?d[ée]sol[ée]e?|excusez[- ]moi|pardon(?:nez[- ]moi)?|hmm*)(?:,? monsieur)?\s*[,.!:]\s*")
_QUOTED = re.compile(r"«[^»]*»|“[^”]*”|\"[^\"]*\"")
_LOST = re.compile(r"(?i)^(?:mais )?(?:je n['’]ai pas (?:bien |tout |vraiment )?(?:compris|saisi)\b|je ne (?:comprends|saisis) pas(?: bien| tr[èe]s bien| vraiment)?"
                   r"(?: (?:votre|vos|ce que|la (?:demande|question|phrase)|le (?:message|sens))|\W*$)|je ne suis pas s[ûu]r (?:de|d['’]avoir) (?:bien )?compr|"
                   r"(?:pourriez|pouvez)[- ]vous (?:s['’]il vous pla[îi]t )?(?:reformuler|r[ée]p[ée]ter)|que voulez[- ]vous dire|"
                   r"(?:il semble que |on dirait que )?(?:votre|le|la|cette|ce) (?:message|phrase|demande|question|requ[êe]te|texte)\b.{0,60}?\b(?:est|semble|para[îi]t|a [ée]t[ée])\b.{0,25}?"
                   r"(?:incompl[èe]t|mal formul|pas (?:tr[èe]s |bien |assez )?clair|ambigu|confus|incompr[ée]hensible|coupée?\b(?! d)))")
_WHICH = re.compile(r"(?i)^(?:(?:pourriez|pouvez)[- ]vous (?:me |s['’]il vous pla[îi]t )?(?:pr[ée]ciser|clarifier)|que (?:voulez|souhaitez)[- ]vous)\b")
_ON_TEXT = re.compile(r"(?i)\b(?:message|phrase|texte|mail|corrig\w*|relis|tradui\w*)\b")


def unclear(reply: str, end: bool) -> str | None:
    """Début de réponse : None = attendre la fin de la 1re phrase, "" = réponse normale, sinon la phrase courte à dire seule."""
    t = _QUOTED.sub("« »", _SORRY.sub("", reply)).lstrip()
    m = re.search(r"[.!?…](?=\s)|\n", t + (" " if end else ""))
    if not end and (not m or re.search(r"[«“\"]", t[:m.start()].replace("« »", ""))) and len(t) < 300:
        return None
    first = (t[:m.end()] if m else t).strip()
    if _LOST.search(first):
        return REPEAT
    if _WHICH.search(first) and first.endswith("?"):
        return REPEAT if "« »" in first else first
    return ""


# Outils d'action dont le résultat n'a rien à raconter : la confirmation suffit
ACTION_ONLY = {"open_app", "open_path", "open_url", "media_control", "create_folder", "move_path", "write_file",
               "organize_folder", "remember", "update_memory", "add_task", "update_task", "open_settings",
               "window_action", "power", "kill_app", "set_timer", "screenshot", "open_chat", "show_on_screen"}
# … sauf si l'utilisateur veut des explications
EXPLAIN = re.compile(r"(?i)\b(c'?est quoi|qu'?est[- ]ce que|explique|dis[- ]m'?en plus|en dire plus|d[ée]cris|"
                     r"pr[ée]sente|à quoi (ça|sert)|a quoi (ca|sert)|pourquoi|comment)\b")


class ThinkFilter:
    """Supprime les blocs <think>…</think> d'un flux de jetons, y compris un raisonnement sans balise ouvrante."""

    PROBE_CHARS = 24

    def __init__(self) -> None:
        self.buf = ""
        self.inside = False
        self.probing = True     # au début : on regarde les premiers caractères avant de laisser passer
        self.leaked = False

    def feed(self, text: str) -> str:
        self.buf += text
        if self.probing:
            if "</think>" in self.buf and "<think>" not in self.buf:
                self.leaked = True
                self.buf = self.buf[self.buf.find("</think>") + 8:].lstrip()
                self.probing = False
            elif len(self.buf.strip()) < self.PROBE_CHARS:
                return ""
            else:
                self.probing = False
                if LEAK_START.match(self.buf):
                    self.leaked = True
                    self.inside = True      # tout est du raisonnement jusqu'à </think>
        out = ""
        while self.buf:
            if self.inside:
                end = self.buf.find("</think>")
                if end < 0:
                    self.buf = self.buf[-8:]
                    return out
                self.buf = self.buf[end + 8:]
                self.inside = False
            else:
                start = self.buf.find("<think>")
                if start < 0:
                    # garder une éventuelle balise partielle en fin de tampon
                    keep = next((k for k in range(min(7, len(self.buf)), 0, -1)
                                 if "<think>".startswith(self.buf[-k:])), 0)
                    out += self.buf[:len(self.buf) - keep]
                    self.buf = self.buf[len(self.buf) - keep:]
                    return out
                out += self.buf[:start]
                self.buf = self.buf[start + 7:]
                self.inside = True
        return out

    def flush(self) -> str:
        if self.probing:
            self.probing = False
            if "</think>" in self.buf:
                self.leaked = True
                self.buf = self.buf[self.buf.find("</think>") + 8:].lstrip()
        rest = "" if self.inside else self.buf
        self.buf = ""
        return rest


@dataclass
class TurnResult:
    conversation_id: int
    reply: str
    tool_calls: list[dict] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    pending_approvals: list[dict] = field(default_factory=list)
    memories_saved: list[dict] = field(default_factory=list)
    interrupted: bool = False
    unclear: bool = False                    # demande pas comprise : une phrase courte, rien d'autre à l'écran
    model: str = ""
    error: str = ""
    direct: str = ""          # réponse prête à dire, sans passer par le modèle

    def to_dict(self) -> dict:
        return self.__dict__.copy()


class Assistant:
    def __init__(self, services):
        self.sv = services
        self._pending_by_conv: dict[int, list[int]] = {}
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    # ----------------------------------------------------------------- contrôle
    def interrupt(self) -> None:
        self._cancel.set()

    def busy(self) -> bool:
        return self._lock.locked()

    # ----------------------------------------------------------------- tour
    def respond(self, text: str, conversation_id: int | None = None, project_id: int | None = None,
                voice: bool = False, on_token: Callable[[str], None] | None = None,
                actor: str | None = None) -> TurnResult:
        actor = actor or ("voice" if voice else "chat")
        if not self._lock.acquire(blocking=False):
            # Une nouvelle demande arrive alors que la précédente attend encore le modèle : on abandonne
            # l'ancienne. Les réponses instantanées (heure, météo, musique…) n'attendent jamais derrière :
            # avant, « quelle météo ? » restait bloquée 50 s derrière une question longue.
            self._cancel.set()
            if not self._lock.acquire(timeout=1.0):
                fast = self._respond(text.strip(), conversation_id, project_id, voice, on_token, actor,
                                     fast_only=True)
                if fast is not None:
                    return fast
                self._lock.acquire()
        try:
            self._cancel.clear()
            return self._respond(text.strip(), conversation_id, project_id, voice, on_token, actor)
        finally:
            self._lock.release()

    def _respond(self, text, conversation_id, project_id, voice, on_token, actor,
                 fast_only: bool = False) -> TurnResult | None:
        sv = self.sv
        if not text:
            raise ValueError("Message vide")
        if fast_only:
            if sv.killswitch.engaged:
                return None
            fctx = ToolContext(sv, actor=actor, project_id=project_id, conversation_id=conversation_id)
            try:
                fast = fastpath.answer(text, fctx)
            except Exception as e:
                log.warning("Réponse rapide impossible : %s", e)
                return None
            if not fast:
                return None
            conv = sv.store.get_conversation(conversation_id) if conversation_id else None
            conv_id = conv["id"] if conv else sv.store.create_conversation(text[:60], project_id)["id"]
            sv.store.add_message(conv_id, "user", text, {"actor": actor})
            sv.events.emit("message", conversation_id=conv_id, role="user", content=text)
            result = TurnResult(conversation_id=conv_id, reply=fast[0], model="réponse directe")
            result.tool_calls.append(fast[1])
            if on_token:
                on_token(result.reply)
            meta = {"model": result.model, "tool_calls": result.tool_calls, "sources": [], "pending_approvals": [],
                    "interrupted": False, "error": ""}
            sv.store.add_message(conv_id, "assistant", result.reply, meta)
            sv.events.emit("message", conversation_id=conv_id, role="assistant", content=result.reply, meta=meta)
            self._show_card(text, result, fctx)
            log.info("Réponse instantanée servie pendant qu'une autre demande attendait le modèle")
            return result
        conv = sv.store.get_conversation(conversation_id) if conversation_id else None
        if not conv:
            conv = sv.store.create_conversation(text[:60], project_id)
        conv_id = conv["id"]
        if project_id is None:
            project_id = conv.get("project_id")
        elif conv.get("project_id") != project_id:
            sv.store.update_conversation(conv_id, project_id=project_id)
        project = sv.store.get_project(project_id) if project_id else None
        history = sv.store.get_messages(conv_id, limit=sv.settings.get("llm.history_messages", 16))
        sv.store.add_message(conv_id, "user", text, {"actor": actor})
        sv.events.emit("message", conversation_id=conv_id, role="user", content=text)
        sv.events.set_state("thinking")
        ctx = ToolContext(sv, actor=actor, project_id=project_id, conversation_id=conv_id)
        result = TurnResult(conversation_id=conv_id, reply="")

        try:
            confirmation_note = self._handle_confirmation(text, conv_id, ctx, result)
            fast = None
            if not sv.killswitch.engaged and not confirmation_note:
                try:
                    fast = fastpath.answer(text, ctx)
                except Exception as e:      # jamais bloquant : sinon le modèle prend le relais
                    log.warning("Réponse rapide impossible : %s", e)
            if sv.killswitch.engaged:
                result.reply = "Arrêt d'urgence actif. Je n'exécute aucune action tant qu'il n'est pas levé."
            elif fast or result.direct:
                if fast:
                    result.reply, call = fast
                    result.tool_calls.append(call)
                    if call.get("status") == "needs_approval" and call.get("approval_id"):
                        ap = sv.permissions.get(call["approval_id"])
                        if ap:
                            result.pending_approvals.append(ap)
                else:
                    result.reply = result.direct
                result.model = "réponse directe"
                if on_token:
                    on_token(result.reply)
            else:
                self._run_model(text, history, project, voice, ctx, result, on_token, confirmation_note)
        except OllamaError as e:
            log.error("Erreur LLM : %s", e)
            result.error = str(e)
            result.reply = ("Je ne parviens pas à joindre mon moteur de raisonnement local. "
                            "Vérifiez qu'Ollama est lancé et que le modèle est installé.") if voice else \
                f"⚠️ Moteur IA indisponible : {e}"
        except Exception as e:  # ne jamais laisser l'utilisateur sans réponse
            log.exception("Tour de conversation en échec")
            result.error = f"{e.__class__.__name__}: {e}"
            result.reply = f"Une erreur interne s'est produite : {result.error}"

        if result.pending_approvals:
            self._pending_by_conv[conv_id] = [a["id"] for a in result.pending_approvals]
        meta = {"model": result.model, "tool_calls": result.tool_calls, "sources": result.sources,
                "pending_approvals": [a["id"] for a in result.pending_approvals], "interrupted": result.interrupted,
                "error": result.error}
        sv.store.add_message(conv_id, "assistant", result.reply, meta)
        sv.events.emit("message", conversation_id=conv_id, role="assistant", content=result.reply, meta=meta)
        if not result.interrupted:
            self._show_card(text, result, ctx)
        sv.events.set_state("idle")
        if not result.error and not result.interrupted and result.model != "réponse directe":
            threading.Thread(target=self._extract, args=(text, result.reply, project), daemon=True).start()
        return result

    def _show_card(self, text: str, result: TurnResult, ctx: ToolContext) -> None:
        """Fenêtre adaptée à la demande sur l'écran de Firmin (météo, heure, minuteur, musique… ou résumé)."""
        if not self.sv.settings.get("ui.cards", True):
            return
        try:
            from .cards import build, enrich
            card = ({"kind": "generic", "title": "Firmin", "value": "", "detail": result.reply, "icon": "info"} if result.unclear
                    else enrich(build(text, result.reply, ctx.trace, result.tool_calls), self.sv))
        except Exception as e:      # jamais bloquant pour la réponse
            log.warning("Fenêtre de l'écran impossible : %s", e)
            return
        if card:
            # une fenêtre peut fixer sa durée (courbe : 25 s) ; avant, « seconds » en double la faisait échouer en silence
            self.sv.events.emit("display", **{"seconds": 8, **card})

    # ------------------------------------------------------------ confirmations
    def _handle_confirmation(self, text: str, conv_id: int, ctx: ToolContext, result: TurnResult) -> str:
        sv = self.sv
        text = text.replace("’", "'")
        explicit = EXPLICIT.search(text)
        pending_ids = [i for i in self._pending_by_conv.get(conv_id, [])
                       if (a := sv.permissions.get(i)) and a["status"] == "pending"]
        if explicit:
            aid = int(explicit.group(1))
            return self._approve_and_run(aid, ctx, result, channel="explicit")
        if not pending_ids:
            return ""
        if NO.match(text):
            for aid in pending_ids:
                sv.permissions.resolve(aid, False, ctx.actor, ctx.actor)
            self._pending_by_conv.pop(conv_id, None)
            return "Note système : l'utilisateur a REFUSÉ les actions en attente ; elles ne seront pas exécutées."
        if YES.match(text):
            notes = []
            for aid in pending_ids:
                notes.append(self._approve_and_run(aid, ctx, result, channel=ctx.actor))
            self._pending_by_conv.pop(conv_id, None)
            return "\n".join(notes)
        # Il passe à autre chose : un « oui » prononcé plus tard ne doit pas viser cette ancienne action
        # (elle reste validable dans l'interface, ou par « j'autorise l'action N »).
        self._pending_by_conv.pop(conv_id, None)
        return ""

    def _approve_and_run(self, aid: int, ctx: ToolContext, result: TurnResult, channel: str) -> str:
        sv = self.sv
        ap = sv.permissions.get(aid)
        if not ap or ap["status"] != "pending":
            return f"Note système : l'approbation #{aid} n'existe pas ou n'est plus en attente."
        try:
            sv.permissions.resolve(aid, True, ctx.actor, channel)
        except PermissionError as e:
            return f"Note système : {e}"
        if ap.get("mission_id"):
            sv.missions.notify_approval(ap["mission_id"])
            return f"Note système : l'action #{aid} de la mission {ap['mission_id']} est approuvée, la mission reprend."
        res = sv.tools.execute(ap["tool"], ap["args"], ctx, approval_id=aid)
        result.tool_calls.append({"name": ap["tool"], "args": ap["args"], "status": res.status, "approval_id": aid})
        result.sources.extend(res.sources)
        if ap["tool"] in DIRECT_TOOLS:
            result.direct = (res.output or {}).get("message", "C'est lancé.") if res.ok else \
                f"Impossible : {res.error}"
        return f"Note système : action confirmée #{aid} ({ap['summary']}) exécutée. Résultat : {res.for_model(3000)}"

    # ----------------------------------------------------------------- modèle
    def _run_model(self, text, history, project, voice, ctx, result: TurnResult, on_token, note: str) -> None:
        sv = self.sv
        if not sv.ollama.is_available():
            sv.ollama.ensure_running()
        model = sv.models.resolve("fast" if voice else "chat")
        result.model = model
        memories = sv.memory_indexer.search(text, project["id"] if project else None,
                                            limit=sv.settings.get("memory.context_items", 8))
        messages = [{"role": "system", "content": build_system_prompt(sv.settings, project, memories, voice)}]
        for m in history:
            if m["role"] in ("user", "assistant") and m["content"]:
                messages.append({"role": m["role"], "content": m["content"]})
        messages.append({"role": "user", "content": text})
        if note:
            messages.append({"role": "system", "content": note})
        tools = sv.tools.schemas()
        options = {"temperature": sv.settings.get("llm.temperature", 0.4), "num_ctx": sv.settings.get("llm.num_ctx", 8192)}
        max_rounds = sv.settings.get("llm.max_tool_rounds", 6)
        reply = ""
        for round_ in range(max_rounds + 1):
            use_tools = tools if round_ < max_rounds else None
            filt = ThinkFilter()
            content, calls = "", []
            # Modèle qui réfléchit malgré think=false : on active think pour qu'Ollama range le raisonnement à part
            think = model in LEAKY_MODELS
            checked = bool(result.tool_calls or _ON_TEXT.search(text))

            def say(piece: str) -> None:
                if on_token:
                    on_token(piece)
                sv.events.emit("token", conversation_id=ctx.conversation_id, text=piece)
            for evt in sv.ollama.chat_stream(model, messages, tools=use_tools, options=options,
                                             keep_alive=sv.settings.get("llm.keep_alive"), think=think,
                                             should_stop=self._cancel.is_set):
                if evt["type"] == "token":
                    chunk = filt.feed(evt["text"])
                    if chunk:
                        content += chunk
                        if checked:
                            say(chunk)
                        elif (short := unclear(content, False)) is not None:      # la voix attend déjà la fin de la phrase
                            checked = True
                            result.unclear = bool(short)
                            content = short or content
                            say(content)
                            if short:
                                break
                elif evt["type"] == "tool_calls":
                    calls.extend(evt["tool_calls"])
                elif evt["type"] == "done" and evt.get("interrupted"):
                    result.interrupted = True
            tail = "" if result.unclear else filt.flush()
            if filt.leaked and model not in LEAKY_MODELS:
                LEAKY_MODELS.add(model)
                log.warning("Le modèle %s affiche son raisonnement malgré think=false : raisonnement désormais séparé. "
                            "Pour des réponses plus rapides, utilisez un modèle sans réflexion (voir docs/DEPANNAGE.md)",
                            model)
            if not checked and (content + tail).strip():
                short = "" if calls or result.interrupted else unclear(content + tail, True)
                result.unclear = bool(short)
                content = short or content + tail
                say(content)
            elif tail:
                content += tail
                if on_token:
                    on_token(tail)
            if result.interrupted:
                reply = content.strip() + " …"
                break
            if not calls:
                reply = content.strip()
                break
            messages.append({"role": "assistant", "content": content, "tool_calls": calls})
            for call in calls:
                fn = call.get("function", {})
                name, args = fn.get("name", ""), fn.get("arguments", {})
                sv.events.set_state("working", f"Outil : {name}")
                sv.events.emit("tool", conversation_id=ctx.conversation_id, name=name, args=args, phase="start")
                res: ToolResult = sv.tools.execute(name, args, ctx)
                sv.events.emit("tool", conversation_id=ctx.conversation_id, name=name, status=res.status,
                               phase="end", approval_id=res.approval_id)
                result.tool_calls.append({"name": name, "args": args, "status": res.status,
                                          "approval_id": res.approval_id})
                result.sources.extend(res.sources)
                if res.status == "needs_approval" and res.approval_id:
                    ap = sv.permissions.get(res.approval_id)
                    if ap:
                        result.pending_approvals.append(ap)
                messages.append({"role": "tool", "tool_name": name, "content": res.for_model()})
            # Pure action réussie (ouvrir une appli, un dossier, la musique…) : simple confirmation de majordome, tout
            # de suite, sans phrase qui explique ce qu'est l'appli, sauf si on lui a demandé d'en dire plus.
            if (voice and not result.pending_approvals and not content.strip()
                    and all(c.get("status") == "ok" and c.get("name") in ACTION_ONLY
                            for c in result.tool_calls[-len(calls):])
                    and not EXPLAIN.search(text)):
                reply = fastpath.ok()
                if on_token:
                    on_token(reply)
                sv.events.emit("token", conversation_id=ctx.conversation_id, text=reply)
                break
            sv.events.set_state("thinking")
        if not reply and result.pending_approvals:
            reply = self._approval_text(result.pending_approvals, voice)
        elif result.pending_approvals and not any(str(a["id"]) in reply for a in result.pending_approvals):
            reply = reply + "\n\n" + self._approval_text(result.pending_approvals, voice)
        result.reply = reply or "Je n'ai pas de réponse à formuler."
        # dédoublonner les sources
        seen, uniq = set(), []
        for src in result.sources:
            if src.get("url") and src["url"] not in seen:
                seen.add(src["url"])
                uniq.append(src)
        result.sources = uniq

    @staticmethod
    def _approval_text(approvals: list[dict], voice: bool) -> str:
        parts = []
        for a in approvals:
            if a["level"] >= 3:
                parts.append(f"L'action n°{a['id']} est sensible ({a['summary']}). Elle exige une autorisation "
                             f"explicite : validez-la dans l'interface ou dites « j'autorise l'action {a['id']} ».")
            else:
                parts.append(f"Je dois avoir votre confirmation pour : {a['summary']} (action n°{a['id']}). "
                             "Dites « oui » pour confirmer ou « non » pour annuler.")
        return " ".join(parts) if voice else "\n".join(f"🔒 {p}" for p in parts)

    def _extract(self, user_text: str, reply: str, project: dict | None) -> None:
        try:
            saved = self.sv.extractor.extract(user_text, reply, project)
            if saved:
                self.sv.events.emit("memory", action="extracted", items=saved)
        except Exception:
            log.exception("Extraction mémoire en échec")

    def pending_for(self, conv_id: int) -> list[int]:
        return list(self._pending_by_conv.get(conv_id, []))
