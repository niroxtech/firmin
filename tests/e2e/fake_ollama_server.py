"""Faux serveur Ollama (HTTP, NDJSON) pour les tests de bout en bout sans modèle réel.

Usage : python tests/e2e/fake_ollama_server.py [port]
Il répond à /api/version, /api/tags, /api/show, /api/ps, /api/embed et /api/chat (diffusé ou non).
Si le dernier message utilisateur contient « heure », il demande l'outil current_time (test de la boucle d'outils).
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/version":
            return self._json({"version": "0.0.0-e2e"})
        if self.path == "/api/tags":
            return self._json({"models": [{"name": n} for n in ("qwen3:4b", "qwen3:8b", "nomic-embed-text:latest")]})
        if self.path == "/api/ps":
            return self._json({"models": []})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/api/show":
            return self._json({"capabilities": ["completion", "tools"]})
        if self.path == "/api/embed":
            return self._json({"embeddings": [[float(len(t) % 7), 1.0, 0.5] for t in body.get("input", [])]})
        if self.path != "/api/chat":
            return self._json({"error": "not found"}, 404)
        msgs = body.get("messages", [])
        last = msgs[-1] if msgs else {}
        if body.get("format"):
            content = json.dumps({"memories": [], "obsolete_ids": []}) if "memories" in json.dumps(body["format"]) \
                else json.dumps({"title": "Mission e2e", "steps": [{"description": "Étape unique"}]})
            return self._json({"message": {"role": "assistant", "content": content}, "done": True})
        if last.get("role") == "user" and "heure" in last.get("content", "") and body.get("tools"):
            msg = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "current_time", "arguments": {}}}]}
        elif last.get("role") == "tool":
            msg = {"role": "assistant", "content": f"D'après mon horloge : {last['content'][:40]}"}
        else:
            msg = {"role": "assistant", "content": "Bonsoir Monsieur. Tous les systèmes sont opérationnels."}
        if not body.get("stream", True):
            return self._json({"message": msg, "done": True})
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        if msg.get("tool_calls"):
            self.wfile.write((json.dumps({"message": msg, "done": False}) + "\n").encode())
        else:
            for word in msg["content"].split(" "):
                self.wfile.write((json.dumps({"message": {"role": "assistant", "content": word + " "}, "done": False}) + "\n").encode())
        self.wfile.write((json.dumps({"message": {"role": "assistant", "content": ""}, "done": True}) + "\n").encode())


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 11999
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
