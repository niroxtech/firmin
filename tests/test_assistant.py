import json
import time

import pytest

from firmin.core.assistant import REPEAT, ThinkFilter
from tests.conftest import tool_call


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_simple_reply_persisted(sv, fake_ollama):
    tokens = []
    res = sv.assistant.respond("Bonjour Firmin", on_token=tokens.append)
    assert res.reply == "Bien, Monsieur." and "".join(tokens) == "Bien, Monsieur."
    msgs = sv.store.get_messages(res.conversation_id)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    system = fake_ollama.calls[0]["messages"][0]["content"]
    assert "Firmin" in system and "Ne jamais inventer" in system


def test_tool_loop(sv, fake_ollama):
    def handler(model, messages, tools, fmt):
        if messages[-1]["role"] == "user":
            return {"content": "", "tool_calls": [tool_call("remember", content="L'utilisateur boit son café sans sucre",
                                                             kind="preference")]}
        assert messages[-1]["role"] == "tool"
        return {"content": "C'est noté."}
    fake_ollama.handler = handler
    res = sv.assistant.respond("Retiens que je bois mon café sans sucre")
    assert res.reply == "C'est noté." and res.tool_calls[0]["status"] == "ok"
    assert sv.store.search_memories("café")[0]["kind"] == "preference"


def test_confirmation_flow_yes(sv, fake_ollama, launched):
    def handler(model, messages, tools, fmt):
        last = messages[-1]
        if last["role"] == "user" and "regedit" in last["content"]:
            return {"content": "", "tool_calls": [tool_call("open_app", name="regedit")]}
        if last["role"] == "tool":
            return {"content": ""}  # le modèle ne dit rien : Firmin ajoute la demande de confirmation
        if last["role"] == "system" and "action confirmée" in last["content"]:
            return {"content": "L'éditeur du registre est ouvert."}
        return {"content": "?"}
    fake_ollama.handler = handler
    r1 = sv.assistant.respond("Ouvre regedit")
    assert r1.pending_approvals and "confirmation" in r1.reply and launched == []
    r2 = sv.assistant.respond("oui", r1.conversation_id)
    assert launched == ["regedit"] and r2.reply == "L'éditeur du registre est ouvert."
    assert sv.permissions.pending() == []


def test_confirmation_flow_no(sv, fake_ollama, launched):
    fake_ollama.handler = lambda m, msgs, t, f: ({"content": "", "tool_calls": [tool_call("open_app", name="regedit")]}
                                                 if msgs[-1]["role"] == "user" and "regedit" in msgs[-1]["content"]
                                                 else {"content": "Très bien, j'annule."})
    r1 = sv.assistant.respond("Ouvre regedit")
    sv.assistant.respond("non", r1.conversation_id)
    assert launched == []
    assert sv.permissions.get(r1.pending_approvals[0]["id"])["status"] == "denied"


def test_level3_requires_explicit_phrase(sv, fake_ollama, docs):
    f = docs / "a.txt"
    f.write_text("x")
    fake_ollama.handler = lambda m, msgs, t, fm: ({"content": "", "tool_calls": [tool_call("delete_path", path=str(f))]}
                                                  if msgs[-1]["role"] == "user" and "Supprime" in msgs[-1]["content"]
                                                  else {"content": "Fait."})
    r1 = sv.assistant.respond("Supprime a.txt")
    aid = r1.pending_approvals[0]["id"]
    assert f"j'autorise l'action {aid}" in r1.reply
    sv.assistant.respond("oui", r1.conversation_id, voice=True)
    assert f.exists()                                    # « oui » ne suffit pas au niveau 3
    assert sv.permissions.get(aid)["status"] == "pending"
    sv.assistant.respond(f"J'autorise l'action {aid}", r1.conversation_id, voice=True)
    assert not f.exists()


def test_ollama_down_graceful(sv, fake_ollama):
    fake_ollama.available = False
    res = sv.assistant.respond("Bonjour")
    assert res.error and "Ollama" in res.reply
    assert sv.events.state == "idle"


def test_memory_injected_and_project_isolation(sv, fake_ollama):
    a = sv.store.create_project("Alpha")
    b = sv.store.create_project("Beta")
    sv.store.add_memory("Le tarif Alpha est 29 euros", project_id=a["id"])
    sv.store.add_memory("Le tarif Beta est 99 euros", project_id=b["id"])
    sv.assistant.respond("Rappelle-moi le tarif", project_id=a["id"])
    system = fake_ollama.calls[-1]["messages"][0]["content"]
    assert "Alpha est 29" in system and "Beta" not in system.split("Mémoire pertinente")[1]


def test_auto_extraction(sv, fake_ollama):
    fake_ollama.extraction = {"memories": [{"content": "L'utilisateur lance son entreprise en janvier 2027",
                                            "kind": "goal", "status": "important", "importance": 4, "scope": "global"}],
                              "obsolete_ids": []}
    sv.assistant.respond("Je vais lancer mon entreprise en janvier 2027, c'est décidé")
    assert wait_for(lambda: sv.store.search_memories("entreprise"))
    assert sv.store.search_memories("entreprise")[0]["source"] == "extraction"


def test_trivial_messages_not_memorised(sv, fake_ollama):
    fake_ollama.extraction = {"memories": [{"content": "ne doit pas être stocké", "kind": "fact", "status": "important",
                                            "importance": 3, "scope": "global"}], "obsolete_ids": []}
    sv.assistant.respond("merci")
    time.sleep(0.2)
    assert sv.store.list_memories() == []


def test_voice_mode_uses_fast_model_and_style(sv, fake_ollama):
    sv.assistant.respond("Quelle heure est-il ?", voice=True)
    call = fake_ollama.calls[0]
    assert "Mode vocal" in call["messages"][0]["content"]


def test_think_filter():
    f = ThinkFilter()
    out = "".join(f.feed(t) for t in ["Bon", "<thi", "nk>raisonnement", " secret</th", "ink>jour", " !"]) + f.flush()
    assert out == "Bonjour !"


def test_interrupt_stops_stream(sv, fake_ollama):
    fake_ollama.handler = lambda *a: {"content": "x" * 500}
    got = []

    def on_token(t):
        got.append(t)
        if len(got) == 3:
            sv.assistant.interrupt()
    res = sv.assistant.respond("Parle longtemps", on_token=on_token)
    assert res.interrupted and len("".join(got)) < 500


def test_think_filter_drops_tagless_reasoning_leak():
    leak = ("Okay, the user asked \"Comment vas-tu ?\" which means how are you. I should answer in French.\n"
            "Let me draft it.\n</think>\n\nJe fonctionne correctement, Monsieur.")
    for step in (1, 5, 50):
        f = ThinkFilter()
        out = "".join(f.feed(leak[i:i + step]) for i in range(0, len(leak), step)) + f.flush()
        assert out.strip() == "Je fonctionne correctement, Monsieur." and f.leaked


def test_think_filter_keeps_normal_french_reply():
    f = ThinkFilter()
    text = "Il est vingt et une heures, Monsieur. Puis-je faire autre chose ?"
    out = "".join(f.feed(c) for c in text) + f.flush()
    assert out == text and not f.leaked
    f = ThinkFilter()
    assert f.feed("Oui.") + f.flush() == "Oui."


PHOTO = ('Le message "Éductuées sur les tekniks." semble incomplet ou mal formulé.\n\nPourriez-vous préciser ce que vous souhaitez '
         "savoir ?\n\nPar exemple :\n- Voulez-vous un résumé ?\n- Voulez-vous un script ?")


@pytest.mark.parametrize("asked,reply,want", [
    ("Blabla sur les tekniks", PHOTO, REPEAT), ("euh là", "Désolé, Monsieur. Je n'ai pas bien compris votre demande. Par exemple : a", REPEAT),
    ("euh là", "Je ne comprends pas.", REPEAT),
    ("mets le truc", "Pouvez-vous préciser l'appli ? Par exemple :\n- Spotify\n- Chrome", "Pouvez-vous préciser l'appli ?"),
    ("c'est quoi un trou noir", "Un astre très dense. Par exemple : Cygnus X-1.", "Un astre très dense. Par exemple : Cygnus X-1."),
    ("parle-moi de la coupe", "La question des billets pour la Coupe du monde est suivie.", "La question des billets pour la Coupe du monde est suivie."),
    ("corrige cette phrase", "La phrase est mal formulée. Dites : je vais.", "La phrase est mal formulée. Dites : je vais.")])
def test_not_understood_is_one_short_sentence_without_examples(sv, fake_ollama, asked, reply, want):
    fake_ollama.handler = lambda model, messages, tools, fmt: {"content": reply}
    cards, said = [], []
    sv.events.subscribe(lambda e: e["type"] == "display" and cards.append(e))
    r = sv.assistant.respond(asked, voice=True, on_token=said.append)
    assert r.reply == want and "".join(said).strip() == want
    if want != reply:
        assert cards[-1]["detail"] == want and not cards[-1].get("items") and asked not in json.dumps(cards[-1], ensure_ascii=False)


def test_only_a_full_yes_confirms():
    from firmin.core.assistant import NO, YES
    for t in ("oui", "Oui, merci.", "ok vas-y", "D'accord, Firmin !", "Firmin, oui", "oui supprime"):
        assert YES.match(t) and not NO.search(t), t
    for t in ("ok, quelle heure est-il ?", "ok lance la musique", "go sur google", "oui mais plus tard"):
        assert not YES.match(t), t
    for t in ("ok, laisse tomber", "oui non", "finalement annule", "attends"):
        assert NO.search(t), t


def test_pending_action_is_dropped_when_user_moves_on(sv, fake_ollama, launched):
    fake_ollama.handler = lambda m, msgs, t, f: ({"content": "", "tool_calls": [tool_call("open_app", name="regedit")]}
                                                 if msgs[-1]["role"] == "user" and "regedit" in msgs[-1]["content"]
                                                 else {"content": "Bien."})
    r1 = sv.assistant.respond("Ouvre regedit")
    sv.assistant.respond("ok, raconte-moi une histoire", r1.conversation_id)
    sv.assistant.respond("oui", r1.conversation_id)
    assert launched == []
