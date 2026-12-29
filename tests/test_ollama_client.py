"""Client Ollama testé contre une API HTTP simulée (format NDJSON réel d'Ollama)."""
import json

import httpx
import pytest

from firmin.llm.ollama_client import OllamaClient, OllamaError


def make_client(handler):
    return OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))


def test_stream_tokens_and_tool_calls():
    seen = {}

    def handler(req: httpx.Request):
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "tools", "thinking"]})
        body = json.loads(req.content)
        seen.update(body)
        lines = [
            {"message": {"role": "assistant", "content": "Bon"}, "done": False},
            {"message": {"role": "assistant", "content": "jour"}, "done": False},
            {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "current_time", "arguments": {}}}]}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 3},
        ]
        return httpx.Response(200, content="\n".join(json.dumps(l) for l in lines).encode())
    c = make_client(handler)
    events = list(c.chat_stream("qwen3:8b", [{"role": "user", "content": "x"}], tools=[{"type": "function"}],
                                think=False))
    assert [e["text"] for e in events if e["type"] == "token"] == ["Bon", "jour"]
    assert events[2]["tool_calls"][0]["function"]["name"] == "current_time"
    assert events[-1]["type"] == "done"
    assert seen["think"] is False and seen["stream"] is True and seen["tools"]


def test_think_not_sent_to_non_thinking_models():
    sent = {}

    def handler(req):
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion"]})
        sent.update(json.loads(req.content))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "ok"}, "done": True})
    assert make_client(handler).chat("gemma3:4b", [], think=False)["content"] == "ok"
    assert "think" not in sent


def test_errors_are_explicit():
    c = make_client(lambda req: httpx.Response(404, json={"error": "model 'qwen3:8b' not found"}))
    with pytest.raises(OllamaError, match="firmin models install"):
        c.chat("qwen3:8b", [])

    def down(req):
        raise httpx.ConnectError("refused")
    c2 = make_client(down)
    assert c2.version() is None and not c2.is_available()
    with pytest.raises(OllamaError, match="injoignable"):
        c2.list_models()


def test_stream_can_be_stopped():
    lines = "\n".join(json.dumps({"message": {"content": "x"}, "done": False}) for _ in range(50))
    c = make_client(lambda req: httpx.Response(200, json={"capabilities": []}) if req.url.path == "/api/show"
                    else httpx.Response(200, content=lines.encode()))
    n = {"i": 0}

    def stop():
        n["i"] += 1
        return n["i"] > 5
    events = list(c.chat_stream("m", [], should_stop=stop))
    assert events[-1] == {"type": "done", "interrupted": True} and len(events) < 10


def test_embed_and_tags():
    def handler(req):
        if req.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.1, 0.2]]})
        return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
    c = make_client(handler)
    assert c.embed("nomic-embed-text", ["a"]) == [[0.1, 0.2]]
    assert c.list_models()[0]["name"] == "qwen3:8b"


def test_ensure_running_does_not_spawn_for_remote_server(monkeypatch):
    from firmin.llm import ollama_client as oc
    c = oc.OllamaClient("http://192.168.1.50:11434")
    monkeypatch.setattr(c, "is_available", lambda: False)
    monkeypatch.setattr(oc, "find_ollama", lambda: (_ for _ in ()).throw(AssertionError("ne doit pas chercher")))
    assert c.ensure_running(0.1) is False


def test_ensure_running_starts_local_ollama(monkeypatch):
    import subprocess
    from firmin.llm import ollama_client as oc
    c = oc.OllamaClient("http://127.0.0.1:11434")
    state = {"up": False, "cmd": None}
    monkeypatch.setattr(c, "is_available", lambda: state["up"])
    monkeypatch.setattr(oc, "find_ollama", lambda: "C:/x/ollama.exe")

    def fake_popen(cmd, **kw):
        state["cmd"], state["up"] = cmd, True
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    assert c.ensure_running(2) is True and state["cmd"] == ["C:/x/ollama.exe", "serve"]
