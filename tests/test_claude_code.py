"""Délégation à Claude Code : liste blanche, confirmation, exécution en arrière-plan, résumé, arrêt d'urgence."""
import json
import threading
import time

from firmin.tools import claude_code as cc
from firmin.tools.base import ToolContext


def _setup(sv, tmp_path, monkeypatch, result="J'ai corrigé le bug.\nRÉSUMÉ : Le bug de connexion est corrigé.",
           code=0, delay=0.0):
    proj = tmp_path / "boutique-web"
    proj.mkdir()
    sv.settings.data["claude_code"]["projects"] = {"boutique": str(proj)}
    sv.settings.data["assistant"]["fast_answers"] = True
    sv.settings.data["memory"]["auto_extract"] = False
    monkeypatch.setattr(cc, "find_cli", lambda settings: "claude")
    calls = []

    def run(argv, cwd, timeout, cancel):
        calls.append((argv, cwd))
        end = time.time() + delay
        while time.time() < end:
            if cancel.is_set():
                return -9, "", "arrêté"
            time.sleep(0.01)
        return code, json.dumps({"result": result, "is_error": code != 0}), ""
    sv.claude_code = cc.ClaudeCodeRunner(sv, run=run)
    return proj, calls


def _wait(job, timeout=3):
    end = time.time() + timeout
    while job.status == "en cours" and time.time() < end:
        time.sleep(0.01)


def test_voice_request_asks_confirmation_then_runs_and_summarizes(sv, fake_ollama, tmp_path, monkeypatch):
    proj, calls = _setup(sv, tmp_path, monkeypatch)
    r = sv.assistant.respond("Firmin, travaille sur boutique et corrige le bug de connexion", voice=True)
    assert r.reply == "Je demande à Claude Code de travailler sur boutique : Corrige le bug de connexion. Je lance ?"
    assert r.pending_approvals and calls == [] and fake_ollama.calls == []
    r2 = sv.assistant.respond("oui", conversation_id=r.conversation_id, voice=True)
    assert r2.reply.startswith("C'est lancé sur boutique") and fake_ollama.calls == []
    job = sv.claude_code.jobs[-1]
    _wait(job)
    assert job.status == "terminé" and job.summary == "Le bug de connexion est corrigé."
    argv, cwd = calls[0]
    assert cwd == proj and "acceptEdits" in argv and "Bash(git push*)" in argv and "--bare" not in argv
    end = time.time() + 2
    while not any(e["type"] == "claude_code" for e in sv.events.recent) and time.time() < end:
        time.sleep(0.01)
    assert any(e["type"] == "claude_code" and "Le bug de connexion est corrigé." in e["text"]
               for e in sv.events.recent)


def test_refusal_runs_nothing(sv, fake_ollama, tmp_path, monkeypatch):
    _, calls = _setup(sv, tmp_path, monkeypatch)
    r = sv.assistant.respond("bosse sur boutique : ajoute un mode sombre", voice=True)
    sv.assistant.respond("non", conversation_id=r.conversation_id, voice=True)
    time.sleep(0.1)
    assert calls == [] and sv.claude_code.jobs == []


def test_unlisted_folder_is_refused(sv, tmp_path, monkeypatch):
    _setup(sv, tmp_path, monkeypatch)
    res = cc.work_on_project(ToolContext(sv, actor="voice"), "windows", "efface tout")
    assert not res.ok and res.status == "denied" and "boutique" in res.error


def test_read_only_mode_and_emergency_stop(sv, tmp_path, monkeypatch):
    _, calls = _setup(sv, tmp_path, monkeypatch, delay=5)
    res = cc.work_on_project(ToolContext(sv, actor="voice"), "Boutique", "explique l'architecture", "lecture")
    assert res.ok
    job = sv.claude_code.jobs[-1]
    time.sleep(0.05)
    assert "dontAsk" in calls[0][0] and "Edit" not in calls[0][0]
    sv.killswitch.engage("test")
    _wait(job)
    assert job.status == "arrêté"


def test_failure_is_reported(sv, tmp_path, monkeypatch):
    _setup(sv, tmp_path, monkeypatch, result="Invalid API key · Please run /login", code=1)
    cc.work_on_project(ToolContext(sv, actor="voice"), "boutique", "corrige le test")
    job = sv.claude_code.jobs[-1]
    _wait(job)
    assert job.status == "échec" and "/login" in job.summary


def test_summary_extraction():
    assert cc.extract_summary("blabla\n**RÉSUMÉ :** Fait.") == "Fait."
    assert cc.extract_summary("Tout est bon.") == "Tout est bon."
