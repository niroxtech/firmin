"""Fixtures communes : Firmin complet sur un dossier temporaire, avec un faux Ollama scriptable."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

from firmin.config import load_settings
from firmin.core.services import Services


class FakeOllama:
    """Imite l'API d'OllamaClient. `handler(model, messages, tools, fmt)` renvoie un message
    {'content': str, 'tool_calls': [...]}. Par défaut : réponse texte simple."""

    def __init__(self, handler: Callable[..., dict] | None = None, available: bool = True):
        self.handler = handler or (lambda model, messages, tools, fmt: {"content": "Bien, Monsieur."})
        self.available = available
        self.calls: list[dict] = []
        self.models = ["qwen3:4b", "qwen3:8b", "nomic-embed-text:latest"]
        self.extraction: dict = {"memories": [], "obsolete_ids": []}
        self.embeddings_enabled = False

    def version(self):
        return "0.13.0-fake" if self.available else None

    def ensure_running(self, wait_s=20.0):
        return self.available

    def is_available(self):
        return self.available

    def list_models(self):
        return [{"name": m} for m in self.models]

    def running(self):
        return []

    def capabilities(self, model):
        return ["completion", "tools"]

    def _answer(self, model, messages, tools, fmt) -> dict:
        from firmin.llm.ollama_client import OllamaError
        if not self.available:
            raise OllamaError("Ollama injoignable (test)")
        self.calls.append({"model": model, "messages": json.loads(json.dumps(messages, default=str)),
                           "tools": [t["function"]["name"] for t in (tools or [])], "fmt": fmt})
        if isinstance(fmt, dict) and "memories" in fmt.get("properties", {}):
            return {"content": json.dumps(self.extraction)}
        return self.handler(model, messages, tools, fmt)

    def chat(self, model, messages, tools=None, options=None, keep_alive=None, think=None, fmt=None, should_stop=None):
        return {"role": "assistant", **self._answer(model, messages, tools, fmt)}

    def chat_stream(self, model, messages, tools=None, options=None, keep_alive=None, think=None, should_stop=None):
        msg = self._answer(model, messages, tools, None)
        if msg.get("tool_calls"):
            yield {"type": "tool_calls", "tool_calls": msg["tool_calls"]}
        text = msg.get("content", "")
        for i in range(0, len(text), 7):
            if should_stop and should_stop():
                yield {"type": "done", "interrupted": True}
                return
            yield {"type": "token", "text": text[i:i + 7]}
        yield {"type": "done", "stats": {}}

    def embed(self, model, texts):
        if not self.embeddings_enabled:
            raise RuntimeError("embeddings désactivés (test)")
        # vecteur « sac de lettres » déterministe
        out = []
        for t in texts:
            v = [0.0] * 26
            for ch in t.lower():
                if "a" <= ch <= "z":
                    v[ord(ch) - 97] += 1
            out.append(v)
        return out

    def pull(self, model, progress=None):
        self.models.append(model)


def tool_call(_tool_name: str, **args: Any) -> dict:
    return {"function": {"name": _tool_name, "arguments": args}}


@pytest.fixture(autouse=True)
def _fresh_weather_cache():
    from firmin.tools import weather
    weather.clear_cache()
    yield


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "firmin_home"
    h.mkdir()
    (tmp_path / "docs").mkdir()
    (h / "config.toml").write_text(
        f'[security]\nallowed_roots = ["{(tmp_path / "docs").as_posix()}"]\n'
        '[assistant]\nfast_answers = false\n[voice]\nwarmup = false\n[memory]\nauto_extract = true\n[missions]\nworker_poll_s = 0.05\nmax_retries = 1\n',
        encoding="utf-8")
    return h


@pytest.fixture
def fake_ollama() -> FakeOllama:
    return FakeOllama()


@pytest.fixture
def launched() -> list[str]:
    return []


@pytest.fixture
def sv(home: Path, fake_ollama: FakeOllama, launched: list[str]) -> Services:
    hw = {"ram_gb": 16, "gpus": [], "disk_free_gb": 200}
    services = Services(load_settings(home), ollama=fake_ollama, hardware=hw, launcher=launched.append)
    yield services
    services.close()


@pytest.fixture
def docs(home: Path) -> Path:
    return home.parent / "docs"
