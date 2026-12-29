"""Client HTTP minimal pour l'API locale d'Ollama (aucune clé, aucun service externe)."""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Iterator

import httpx

log = logging.getLogger(__name__)


class OllamaError(RuntimeError):
    pass


def find_ollama() -> str | None:
    import os
    import shutil
    exe = shutil.which("ollama")
    if exe:
        return exe
    for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles", "")):
        for rel in (r"Programs\Ollama\ollama.exe", r"Ollama\ollama.exe"):
            cand = os.path.join(base, rel) if base else ""
            if cand and os.path.exists(cand):
                return cand
    return None


class OllamaClient:
    def __init__(self, base_url: str = "http://127.0.0.1:11434", timeout: float = 180.0,
                 transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client = httpx.Client(base_url=self.base_url, timeout=httpx.Timeout(timeout, connect=5.0),
                                    transport=transport, trust_env=False)
        self._caps: dict[str, list[str]] = {}

    # ---------------------------------------------------------------- état
    def version(self) -> str | None:
        try:
            r = self._client.get("/api/version", timeout=3.0)
            r.raise_for_status()
            return r.json().get("version")
        except Exception:
            return None

    def is_available(self) -> bool:
        return self.version() is not None

    def ensure_running(self, wait_s: float = 20.0) -> bool:
        """Si Ollama ne répond pas (fermé, planté), le relance en arrière-plan (local uniquement)."""
        if self.is_available():
            return True
        if not any(h in self.base_url for h in ("127.0.0.1", "localhost", "[::1]")):
            return False
        exe = find_ollama()
        if not exe:
            log.error("Ollama injoignable et introuvable sur ce PC")
            return False
        import subprocess
        import sys
        import time
        log.warning("Ollama ne répond pas : relance automatique (%s serve)", exe)
        flags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW
        try:
            subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags)
        except OSError as e:
            log.error("Relance d'Ollama impossible : %s", e)
            return False
        end = time.monotonic() + wait_s
        while time.monotonic() < end:
            if self.is_available():
                log.info("Ollama relancé")
                return True
            time.sleep(0.5)
        return False

    def list_models(self) -> list[dict]:
        r = self._request("GET", "/api/tags")
        return r.json().get("models", [])

    def running(self) -> list[dict]:
        try:
            return self._request("GET", "/api/ps").json().get("models", [])
        except OllamaError:
            return []

    def capabilities(self, model: str) -> list[str]:
        if model not in self._caps:
            try:
                data = self._request("POST", "/api/show", json={"model": model}).json()
                self._caps[model] = data.get("capabilities") or []
            except OllamaError:
                self._caps[model] = []
        return self._caps[model]

    # ---------------------------------------------------------------- chat
    def chat(self, model: str, messages: list[dict], tools: list[dict] | None = None,
             options: dict | None = None, keep_alive: str | None = None, think: bool | None = None,
             fmt: Any = None, should_stop: Callable[[], bool] | None = None) -> dict:
        """Appel non diffusé. Renvoie le message final {'role','content','tool_calls'?}.
        Avec `should_stop`, la génération peut être coupée : {'interrupted': True}."""
        if should_stop:
            text, end = "", time.monotonic() + self.timeout
            for evt in self.chat_stream(model, messages, tools, options, keep_alive, think, should_stop, fmt):
                if evt.get("interrupted"):
                    return {"interrupted": True}
                text += evt.get("text", "")
                if time.monotonic() > end:
                    raise OllamaError(f"Ollama trop lent (plus de {self.timeout:.0f} s)")
            return {"role": "assistant", "content": text}
        payload = self._chat_payload(model, messages, tools, options, keep_alive, think, fmt, stream=False)
        data = self._request("POST", "/api/chat", json=payload).json()
        if "error" in data:
            raise OllamaError(data["error"])
        return data.get("message", {})

    def chat_stream(self, model: str, messages: list[dict], tools: list[dict] | None = None,
                    options: dict | None = None, keep_alive: str | None = None, think: bool | None = None,
                    should_stop: Callable[[], bool] | None = None, fmt: Any = None) -> Iterator[dict]:
        """Diffusion : produit des événements {'type':'token'|'tool_calls'|'done', ...}."""
        payload = self._chat_payload(model, messages, tools, options, keep_alive, think, fmt, stream=True)
        try:
            with self._client.stream("POST", "/api/chat", json=payload) as r:
                if r.status_code >= 400:
                    body = r.read().decode(errors="replace")
                    raise OllamaError(self._error_text(r.status_code, body))
                for line in r.iter_lines():
                    if should_stop and should_stop():
                        yield {"type": "done", "interrupted": True}
                        return
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise OllamaError(chunk["error"])
                    msg = chunk.get("message") or {}
                    if msg.get("tool_calls"):
                        yield {"type": "tool_calls", "tool_calls": msg["tool_calls"]}
                    if msg.get("content"):
                        yield {"type": "token", "text": msg["content"]}
                    if chunk.get("done"):
                        yield {"type": "done", "stats": {k: chunk.get(k) for k in
                                                         ("eval_count", "eval_duration", "total_duration")}}
                        return
        except httpx.HTTPError as e:
            raise OllamaError(f"Ollama injoignable ({self.base_url}) : {e}") from e

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = self._request("POST", "/api/embed", json={"model": model, "input": texts}).json()
        return data.get("embeddings", [])

    def pull(self, model: str, progress: Callable[[dict], None] | None = None) -> None:
        with httpx.Client(base_url=self.base_url, timeout=None, trust_env=False) as c:
            with c.stream("POST", "/api/pull", json={"model": model, "stream": True}) as r:
                for line in r.iter_lines():
                    if not line:
                        continue
                    evt = json.loads(line)
                    if "error" in evt:
                        raise OllamaError(evt["error"])
                    if progress:
                        progress(evt)

    def delete(self, model: str) -> None:
        self._request("DELETE", "/api/delete", json={"model": model})

    # ---------------------------------------------------------------- interne
    def _chat_payload(self, model, messages, tools, options, keep_alive, think, fmt, stream) -> dict:
        payload: dict[str, Any] = {"model": model, "messages": messages, "stream": stream}
        if tools:
            payload["tools"] = tools
        if options:
            payload["options"] = options
        if keep_alive:
            payload["keep_alive"] = keep_alive
        if think is not None and "thinking" in self.capabilities(model):
            payload["think"] = think
        if fmt is not None:
            payload["format"] = fmt
        return payload

    @staticmethod
    def _error_text(status: int, body: str) -> str:
        try:
            msg = json.loads(body).get("error", body)
        except Exception:
            msg = body
        if status == 404 or "not found" in msg:
            return f"Modèle introuvable dans Ollama ({msg}). Lancez : firmin models install"
        return f"Erreur Ollama {status} : {msg}"

    def _request(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = self._client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise OllamaError(f"Ollama injoignable ({self.base_url}). Est-il lancé ? ({e})") from e
        if r.status_code >= 400:
            raise OllamaError(self._error_text(r.status_code, r.text))
        return r
