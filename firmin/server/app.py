"""API locale (FastAPI) + WebSocket d'événements + interface web statique."""
from __future__ import annotations

import html
import re

import asyncio
import json
import logging
import secrets
import threading
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .. import __version__
from ..core.services import Services

log = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parent.parent / "ui" / "static"
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]", "testserver"}

# Réglages modifiables depuis l'interface (liste blanche).
EDITABLE_SETTINGS = {
    "assistant.user_name", "assistant.timezone", "assistant.city", "llm.chat_model", "llm.fast_model", "llm.mission_model",
    "llm.embed_model", "llm.temperature", "llm.num_ctx", "memory.auto_extract", "voice.enabled",
    "voice.input_device", "voice.output_device", "voice.wake_word", "voice.wake_engine", "voice.follow_up_s",
    "voice.barge_in", "voice.barge_in_factor", "voice.output_preroll_ms", "voice.aec.enabled",
    "voice.aec.delay_ms", "voice.aec.track", "voice.silence_ms", "voice.vad_threshold", "voice.mic_gain",
    "voice.vad_noise_factor", "voice.follow_up", "voice.stt.model", "voice.tts.engine",
    "voice.tts.piper_voice", "voice.tts.length_scale", "voice.tts.sapi_voice", "web.enabled", "web.searxng_url",
    "security.scripts_enabled",
}


LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def create_app(sv: Services) -> FastAPI:
    app = FastAPI(title="Firmin", version=__version__, docs_url="/api/docs", redoc_url=None)
    token = secrets.token_urlsafe(24)
    app.state.sv = sv
    app.state.token = token
    loop_holder: dict[str, Any] = {}
    clients: set[WebSocket] = set()

    # ------------------------------------------------------------- sécurité HTTP
    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").rsplit(":", 1)[0]
        path = request.url.path
        client = request.client.host if request.client else ""
        # l'en-tête Host seul ne suffit pas (il se falsifie depuis le réseau local) : l'adresse du client aussi
        if host not in ALLOWED_HOSTS or client not in LOCAL_CLIENTS:
            log.info("Accès refusé : hôte %s, client %s, chemin %s", host or "?", client or "?", path)
            return JSONResponse({"detail": "Accès réservé à ce PC"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api/") \
                and path != "/api/notify":             # annonces : clé vérifiée dans leur route
            if request.headers.get("x-firmin-token") != token:
                return JSONResponse({"detail": "Jeton de session invalide"}, status_code=403)
        return await call_next(request)

    # ------------------------------------------------------------- événements
    def broadcast(evt: dict) -> None:
        loop = loop_holder.get("loop")
        if not loop or not clients:
            return
        data = json.dumps(evt, ensure_ascii=False, default=str)
        for ws in list(clients):
            asyncio.run_coroutine_threadsafe(_send(ws, data), loop)

    async def _send(ws: WebSocket, data: str) -> None:
        try:
            await ws.send_text(data)
        except Exception:
            clients.discard(ws)

    sv.events.subscribe(broadcast)

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        if ws.query_params.get("token") != token:
            await ws.close(code=4403)
            return
        await ws.accept()
        loop_holder["loop"] = asyncio.get_running_loop()
        clients.add(ws)
        await ws.send_text(json.dumps({"type": "hello", "state": sv.events.state, "detail": sv.events.state_detail,
                                       "emergency": sv.killswitch.engaged,
                                       "persist": sv.events.persistent_cards(),
                                       # date du code de l'écran : l'écran déjà ouvert se recharge s'il a changé
                                       "build": int(max((STATIC / f).stat().st_mtime
                                                        for f in ("hud.js", "hud.html") if (STATIC / f).exists()))},
                                      ensure_ascii=False))
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            clients.discard(ws)

    @app.websocket("/ws/satellite")
    async def satellite_endpoint(ws: WebSocket):
        name = sv.satellites.authenticate(ws.query_params.get("token"))
        if not name:
            sv.audit.record("satellite", "satellite", decision="denied", outcome="blocked", detail="jeton invalide")
            await ws.close(code=4403)
            return
        await ws.accept()
        try:
            await sv.satellites.serve(ws, name)
        except WebSocketDisconnect:
            pass

    # ------------------------------------------------------------- interface
    def _page(name: str) -> HTMLResponse:
        html = (STATIC / name).read_text(encoding="utf-8")
        html = html.replace("__FIRMIN_TOKEN__", token).replace("__FIRMIN_VERSION__", __version__)
        sphere = re.sub(r"[^a-zA-Z]", "", str(sv.settings.get("ui.sphere_color", "bleu") or "bleu"))
        html = html.replace('<script>window.FIRMIN_TOKEN', f'<script>window.FIRMIN_SPHERE_COLOR = "{sphere}";</script>'
                            '<script>window.FIRMIN_TOKEN', 1)

        # après un « git pull », le navigateur ne doit JAMAIS garder l'ancien script : ?v=<date du fichier>
        def bust(m):
            f = STATIC / m.group(2)
            v = int(f.stat().st_mtime) if f.exists() else 0
            return f'{m.group(1)}/static/{m.group(2)}?v={v}"'
        html = re.sub(r'((?:src|href)=")/static/([\w./-]+)"', bust, html)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/", response_class=HTMLResponse)
    def index():
        return _page("index.html")

    @app.get("/hud", response_class=HTMLResponse)
    def hud():
        """Écran plein cadre (écran mural) : animation quand il écoute, réfléchit, parle + fenêtres d'info."""
        return _page("hud.html")

    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

    # ------------------------------------------------------------- état
    @app.get("/api/health")
    async def health():
        return await run_in_threadpool(sv.health)

    # ------------------------------------------------------------- Spotify (facultatif)
    @app.get("/spotify/login")
    def spotify_login():
        from ..tools import spotify
        sp = spotify.get(sv.settings)
        if not sp.configured:
            return HTMLResponse("<p>Ajoutez d'abord <code>[spotify] client_id</code> dans la configuration "
                                "(voir docs/SPOTIFY.md).</p>", status_code=400)
        return RedirectResponse(sp.login_url())

    @app.get("/spotify/callback", response_class=HTMLResponse)
    def spotify_callback(code: str = "", state: str = "", error: str = ""):
        from ..tools import spotify
        if error:
            return HTMLResponse(f"<p>Connexion Spotify refusée ({html.escape(error[:200])}).</p>", status_code=400)
        try:
            spotify.get(sv.settings).callback(code, state)
        except Exception as e:
            return HTMLResponse(f"<p>Connexion Spotify impossible : {html.escape(str(e))}</p>", status_code=400)
        sv.audit.record("spotify", "connect", decision="user", outcome="ok", detail="compte Spotify relié")
        return "<h2>Spotify est relié à Firmin.</h2><p>Vous pouvez fermer cette page.</p>"

    @app.get("/api/hud/subsystems")
    async def hud_subsystems(request: Request):
        """Ce qu'on découvre en zoomant sur un domaine de l'écran (titres, fichiers, favoris…)."""
        if request.headers.get("x-firmin-token") != token:
            return JSONResponse({"detail": "Jeton de session invalide"}, status_code=403)
        from ..ui.subsystems import collect
        return await run_in_threadpool(collect, sv)

    @app.get("/api/status")
    def status():
        return {"version": __version__, "state": sv.events.state, "detail": sv.events.state_detail,
                "emergency": {"engaged": sv.killswitch.engaged, "reason": sv.killswitch.reason},
                "stats": sv.store.stats(), "pending_approvals": sv.permissions.pending(),
                "active_project_id": _active_project(sv),
                "voice": ({"muted": sv.voice.muted, "mode": sv.voice.mode} if sv.voice else None)}

    @app.get("/api/events/recent")
    def recent_events(limit: int = 100):
        return list(sv.events.recent)[-limit:]

    # ------------------------------------------------------------- conversation
    @app.post("/api/notify")
    async def notify(request: Request, payload: dict = Body(...)):
        """Annonce venant d'une appli locale (scripts, agenda…) : dite à voix haute + affichée.
        Seulement depuis ce PC, avec la clé du fichier notify_key.txt (ou le jeton de session)."""
        host = request.client.host if request.client else ""
        key = request.headers.get("x-firmin-notify-key", "")
        if host not in ("127.0.0.1", "::1", "localhost", "testclient") or \
                key not in (sv.notifier.key(), token):
            raise HTTPException(403, "Clé d'annonce invalide")
        return sv.notifier.notify(str(payload.get("message", "")), title=str(payload.get("title", "")),
                                  source=str(payload.get("source", "appli"))[:40],
                                  urgent=bool(payload.get("urgent", False)))

    @app.post("/api/chat")
    async def chat(payload: dict = Body(...)):
        text = (payload.get("message") or "").strip()
        if not text:
            raise HTTPException(400, "Message vide")
        project_id = payload.get("project_id", _active_project(sv))
        res = await run_in_threadpool(sv.assistant.respond, text, payload.get("conversation_id"), project_id, False)
        if payload.get("speak") and sv.voice:
            sv.voice.say(res.reply)
        return res.to_dict()

    @app.post("/api/chat/interrupt")
    def interrupt():
        sv.assistant.interrupt()
        if sv.voice:
            sv.voice.stop_speaking()
        return {"ok": True}

    @app.get("/api/conversations")
    def conversations(limit: int = 50, project_id: int | None = None):
        return sv.store.list_conversations(limit, project_id)

    @app.get("/api/conversations/{conv_id}")
    def conversation(conv_id: int):
        c = sv.store.get_conversation(conv_id)
        if not c:
            raise HTTPException(404, "Conversation introuvable")
        return {**c, "messages": sv.store.get_messages(conv_id)}

    @app.patch("/api/conversations/{conv_id}")
    def rename_conversation(conv_id: int, payload: dict = Body(...)):
        return _or404(sv.store.update_conversation(conv_id, **payload))

    @app.delete("/api/conversations/{conv_id}")
    def delete_conversation(conv_id: int):
        sv.audit.record("ui", "delete", "conversation", None, {"id": conv_id}, "user", "ok")
        return {"deleted": sv.store.delete_conversation(conv_id)}

    @app.get("/api/search/messages")
    def search_messages(q: str):
        return sv.store.search_messages(q)

    # ------------------------------------------------------------- projets
    @app.get("/api/projects")
    def projects(include_archived: bool = False):
        return sv.store.list_projects(include_archived)

    @app.post("/api/projects")
    def create_project(payload: dict = Body(...)):
        p = sv.store.create_project(payload.get("name", ""), payload.get("description", ""))
        sv.store.update_project(p["id"], folder=str(sv.project_folder(p)))
        return sv.store.get_project(p["id"])

    @app.get("/api/projects/{pid}")
    def project(pid: int):
        try:
            return sv.store.project_summary(pid)
        except KeyError:
            raise HTTPException(404, "Projet introuvable")

    @app.patch("/api/projects/{pid}")
    def update_project(pid: int, payload: dict = Body(...)):
        return _or404(_safe(lambda: sv.store.update_project(pid, **payload)))

    @app.delete("/api/projects/{pid}")
    def delete_project(pid: int):
        sv.audit.record("ui", "delete", "project", None, {"id": pid}, "user", "ok")
        return {"deleted": sv.store.delete_project(pid)}

    @app.post("/api/projects/active")
    def set_active_project(payload: dict = Body(...)):
        pid = payload.get("project_id")
        sv.store.kv_set("active_project_id", str(pid) if pid else "")
        return {"active_project_id": pid}

    # ------------------------------------------------------------- tâches / objectifs
    @app.get("/api/tasks")
    def tasks(project_id: int | None = None, open_only: bool = False):
        return sv.store.list_tasks(project_id=project_id, open_only=open_only)

    @app.post("/api/tasks")
    def add_task(payload: dict = Body(...)):
        return _safe(lambda: sv.store.add_task(payload.get("title", ""), payload.get("project_id"),
                                               payload.get("description", ""), payload.get("priority", 2),
                                               payload.get("due_at")))

    @app.patch("/api/tasks/{tid}")
    def update_task(tid: int, payload: dict = Body(...)):
        return _or404(_safe(lambda: sv.store.update_task(tid, **payload)))

    @app.delete("/api/tasks/{tid}")
    def delete_task(tid: int):
        return {"deleted": sv.store.delete_task(tid)}

    @app.get("/api/goals")
    def goals(project_id: int | None = None):
        return sv.store.list_goals(project_id=project_id)

    @app.post("/api/goals")
    def add_goal(payload: dict = Body(...)):
        return sv.store.add_goal(payload.get("title", ""), payload.get("project_id"), payload.get("description", ""),
                                 payload.get("target_date"))

    @app.patch("/api/goals/{gid}")
    def update_goal(gid: int, payload: dict = Body(...)):
        return _or404(_safe(lambda: sv.store.update_goal(gid, **payload)))

    @app.delete("/api/goals/{gid}")
    def delete_goal(gid: int):
        return {"deleted": sv.store.delete_goal(gid)}

    # ------------------------------------------------------------- mémoire
    @app.get("/api/memories")
    def memories(project_id: int | None = None, kind: str | None = None, status: str | None = None,
                 scope: str = "all", include_obsolete: bool = False, q: str | None = None):
        if q:
            return sv.store.search_memories(q, project_id=project_id, limit=50)
        return sv.store.list_memories(project_id=project_id, kind=kind, status=status, scope=scope,
                                      include_obsolete=include_obsolete, limit=500)

    @app.post("/api/memories")
    def add_memory(payload: dict = Body(...)):
        m = _safe(lambda: sv.store.add_memory(payload.get("content", ""), payload.get("kind", "fact"),
                                              payload.get("status", "important"), payload.get("importance", 3),
                                              payload.get("project_id"), "ui"))
        sv.memory_indexer.index_async(m["id"])
        sv.audit.record("ui", "memory", None, None, {"id": m["id"]}, "user", "ok", "créé")
        return m

    @app.patch("/api/memories/{mid}")
    def update_memory(mid: int, payload: dict = Body(...)):
        m = _or404(_safe(lambda: sv.store.update_memory(mid, **payload)))
        if "content" in payload:
            sv.memory_indexer.index_async(mid)
        sv.audit.record("ui", "memory", None, None, {"id": mid, **payload}, "user", "ok", "modifié")
        return m

    @app.delete("/api/memories/{mid}")
    def delete_memory(mid: int):
        sv.audit.record("ui", "memory", None, None, {"id": mid}, "user", "ok", "supprimé")
        return {"deleted": sv.store.delete_memory(mid)}

    # ------------------------------------------------------------- missions
    @app.get("/api/missions")
    def missions(status: str | None = None, project_id: int | None = None):
        return sv.missions.list(status, project_id)

    @app.post("/api/missions")
    def create_mission(payload: dict = Body(...)):
        return _safe(lambda: sv.missions.create(payload.get("objective", ""), payload.get("title", ""),
                                                payload.get("project_id")))

    @app.get("/api/missions/{mid}")
    def mission(mid: int):
        return _or404(sv.missions.get(mid, with_steps=True))

    @app.post("/api/missions/{mid}/{action}")
    def mission_action(mid: int, action: str):
        fn = {"pause": sv.missions.pause, "resume": sv.missions.resume, "cancel": sv.missions.cancel}.get(action)
        if not fn:
            raise HTTPException(400, "Action inconnue")
        sv.audit.record("ui", "mission", None, None, {"id": mid, "action": action}, "user", "ok")
        return _or404(fn(mid))

    @app.delete("/api/missions/{mid}")
    def delete_mission(mid: int):
        return {"deleted": sv.missions.delete(mid)}

    # ------------------------------------------------------------- permissions
    @app.get("/api/approvals")
    def approvals():
        return sv.permissions.pending()

    @app.post("/api/approvals/{aid}")
    async def resolve_approval(aid: int, payload: dict = Body(...)):
        approve = bool(payload.get("approve"))
        try:
            ap = sv.permissions.resolve(aid, approve, "ui", "ui")
        except (KeyError, ValueError, PermissionError) as e:
            raise HTTPException(400, str(e))
        result = None
        if approve and ap.get("mission_id"):
            sv.missions.notify_approval(ap["mission_id"])
        elif approve:
            from ..tools.base import ToolContext
            ctx = ToolContext(sv, actor="ui", project_id=_active_project(sv))
            res = await run_in_threadpool(sv.tools.execute, ap["tool"], ap["args"], ctx, aid)
            result = res.to_dict()
            sv.events.emit("approval", action="executed", approval=ap, result=result)
        return {"approval": ap, "result": result}

    @app.post("/api/emergency/stop")
    def emergency_stop(payload: dict = Body(default={})):
        sv.killswitch.engage(payload.get("reason") or "Arrêt d'urgence (interface)")
        return {"engaged": True}

    @app.post("/api/emergency/release")
    def emergency_release():
        sv.killswitch.release()
        return {"engaged": False}

    @app.get("/api/audit")
    def audit(limit: int = 200, action: str | None = None):
        return sv.audit.recent(limit, action)

    @app.get("/api/tools")
    def tools():
        return sv.tools.describe()

    # ------------------------------------------------------------- modèles
    @app.get("/api/models")
    async def models():
        return await run_in_threadpool(sv.models.status)

    @app.post("/api/models/install")
    def install_models(payload: dict = Body(default={})):
        names = payload.get("models") or sv.models.status()["missing"]
        force = bool(payload.get("force"))

        def work():
            try:
                done = sv.models.install(names, lambda m, evt: sv.events.emit(
                    "model_pull", model=m, status=evt.get("status"), completed=evt.get("completed"),
                    total=evt.get("total")), force=force)
                sv.events.emit("model_pull", status="finished", installed=done)
            except Exception as e:
                sv.events.emit("model_pull", status="error", error=str(e))
        threading.Thread(target=work, daemon=True).start()
        sv.audit.record("ui", "models", None, None, {"models": names}, "user", "ok", "installation lancée")
        return {"started": names}

    # ------------------------------------------------------------- réglages
    @app.get("/api/settings")
    def get_settings():
        return {"settings": sv.settings.data, "editable": sorted(EDITABLE_SETTINGS), "home": str(sv.settings.home),
                "allowed_roots": [str(r) for r in sv.guard.roots]}

    @app.patch("/api/settings")
    def patch_settings(payload: dict = Body(...)):
        updates: dict = {}
        for dotted, value in payload.items():
            if dotted not in EDITABLE_SETTINGS:
                raise HTTPException(400, f"Réglage non modifiable : {dotted}")
            node = updates
            parts = dotted.split(".")
            for p in parts[:-1]:
                node = node.setdefault(p, {})
            node[parts[-1]] = value
        sv.settings.update_user_config(updates)
        sv.audit.record("ui", "config", None, None, payload, "user", "ok")
        return {"saved": payload, "restart_required": any(k.startswith("voice.") for k in payload)}

    # ------------------------------------------------------------- voix
    @app.get("/api/voice/devices")
    def voice_devices():
        from ..llm.hardware import detect_audio
        return detect_audio()

    @app.post("/api/voice/{action}")
    def voice_action(action: str, payload: dict = Body(default={})):
        if not sv.voice:
            raise HTTPException(409, "Voix désactivée ou indisponible (voir État des composants)")
        if action == "listen":
            sv.voice.trigger_listen()
        elif action == "stop":
            sv.voice.stop_speaking()
        elif action == "say":
            sv.voice.say(payload.get("text", ""))
        elif action in ("mute", "unmute"):
            sv.voice.set_muted(action == "mute")
            return {"ok": True, "muted": sv.voice.muted}
        else:
            raise HTTPException(400, "Action inconnue")
        return {"ok": True}

    return app


def _active_project(sv: Services) -> int | None:
    v = sv.store.kv_get("active_project_id")
    return int(v) if v else None


def _or404(obj):
    if obj is None:
        raise HTTPException(404, "Introuvable")
    return obj


def _safe(fn):
    try:
        return fn()
    except ValueError as e:
        raise HTTPException(400, str(e))
