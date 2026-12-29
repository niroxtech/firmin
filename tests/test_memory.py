import pytest

from firmin.memory import Database, MemoryStore


@pytest.fixture
def store(tmp_path):
    return MemoryStore(Database(tmp_path / "m.db"))


def test_schema_and_reopen(tmp_path):
    db = Database(tmp_path / "x.db")
    MemoryStore(db).create_project("Alpha")
    db.close()
    db2 = Database(tmp_path / "x.db")  # migrations idempotentes
    assert MemoryStore(db2).get_project_by_name("alpha")["name"] == "Alpha"


def test_memory_crud_and_statuses(store):
    m = store.add_memory("L'utilisateur préfère les réponses courtes", kind="preference", importance=5)
    assert m["status"] == "important"
    assert store.add_memory("L'utilisateur préfère les réponses courtes")["id"] == m["id"]  # dédoublonnage
    store.update_memory(m["id"], status="confirmed")
    assert store.get_memory(m["id"])["status"] == "confirmed"
    with pytest.raises(ValueError):
        store.add_memory("x", kind="inconnu")
    with pytest.raises(ValueError):
        store.update_memory(m["id"], status="peut-être")
    assert store.delete_memory(m["id"])
    assert store.get_memory(m["id"]) is None


def test_fulltext_search_accents(store):
    store.add_memory("Le budget marketing est fixé à 2000 euros", kind="decision", status="confirmed")
    store.add_memory("Le chat s'appelle Félix", kind="fact")
    res = store.search_memories("quel est le budget ?")
    assert res and "budget" in res[0]["content"]
    assert store.search_memories("felix")[0]["content"].endswith("Félix")  # insensible aux accents


def test_project_isolation(store):
    a = store.create_project("Alpha")
    b = store.create_project("Beta")
    store.add_memory("Prix Alpha : 29 euros", project_id=a["id"])
    store.add_memory("Prix Beta : 99 euros", project_id=b["id"])
    store.add_memory("Prix global de référence", project_id=None)
    in_a = [m["content"] for m in store.search_memories("prix", project_id=a["id"])]
    assert "Prix Alpha : 29 euros" in in_a and "Prix Beta : 99 euros" not in in_a
    assert "Prix global de référence" in in_a
    in_global = [m["content"] for m in store.search_memories("prix")]
    assert in_global == ["Prix global de référence"]


def test_temporary_memories_expire(store):
    m = store.add_memory("Réunion demain à 10 h", status="temporary", ttl_hours=-1)
    assert store.expire_memories() == 1
    assert store.get_memory(m["id"])["status"] == "obsolete"
    assert store.search_memories("réunion") == []
    assert store.list_memories(include_obsolete=True)[0]["id"] == m["id"]


def test_obsolete_excluded(store):
    m = store.add_memory("Le logo est bleu")
    store.update_memory(m["id"], status="obsolete")
    assert store.search_memories("logo") == []


def test_vector_search(store):
    m = store.add_memory("abc", embedding=[1.0, 0.0, 0.0])
    store.add_memory("xyz", embedding=[0.0, 1.0, 0.0])
    res = store.search_memories("zzz", query_embedding=[0.9, 0.1, 0.0])
    assert res[0]["id"] == m["id"]


def test_tasks_goals_and_cascade(store):
    p = store.create_project("Gamma")
    t = store.add_task("Écrire le business plan", p["id"], priority=1)
    store.add_task("Tâche globale")
    store.update_task(t["id"], status="doing")
    assert store.list_tasks(project_id=p["id"], open_only=True)[0]["status"] == "doing"
    g = store.add_goal("10 clients", p["id"])
    assert store.update_goal(g["id"], progress=150)["progress"] == 100
    with pytest.raises(ValueError):
        store.update_task(t["id"], status="bof")
    store.add_memory("Décision Gamma", kind="decision", status="confirmed", project_id=p["id"])
    summary = store.project_summary(p["id"])
    assert len(summary["tasks"]) == 1 and len(summary["decisions"]) == 1
    store.delete_project(p["id"])
    assert store.list_tasks(project_id=p["id"]) == []
    assert store.list_memories(project_id=p["id"], scope="project") == []
    assert len(store.list_tasks()) == 1


def test_conversations(store):
    c = store.create_conversation("Test")
    for i in range(5):
        store.add_message(c["id"], "user", f"message {i}")
    assert [m["content"] for m in store.get_messages(c["id"], limit=2)] == ["message 3", "message 4"]
    assert store.search_messages("message 2")[0]["conversation_title"] == "Test"
    assert store.list_conversations()[0]["message_count"] == 5
    store.delete_conversation(c["id"])
    assert store.get_messages(c["id"]) == []
