"""Garantit l'absence de dépendance payante obligatoire (0 €/mois)."""
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PACKAGES = {"openai", "anthropic", "google-generativeai", "google-genai", "elevenlabs", "supabase",
                      "deepgram-sdk", "assemblyai", "cohere", "pinecone-client", "azure-cognitiveservices-speech",
                      "pvporcupine", "langchain-openai", "mistralai", "groq", "replicate"}
FORBIDDEN_HOSTS = ["api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com", "api.elevenlabs.io",
                   "supabase.co", "api.deepgram.com", "api.assemblyai.com", "api.cohere", "api.mistral.ai"]


def _deps():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = list(data["project"]["dependencies"])
    for group in data["project"].get("optional-dependencies", {}).values():
        deps += group
    return {re.split(r"[<>=\[; ]", d, maxsplit=1)[0].lower() for d in deps}


def test_no_paid_packages():
    assert not (_deps() & FORBIDDEN_PACKAGES)


def test_no_paid_endpoints_or_api_keys_in_code():
    for f in (ROOT / "firmin").rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        for host in FORBIDDEN_HOSTS:
            assert host not in text, f"{host} trouvé dans {f}"
        assert not re.search(r"(OPENAI|ANTHROPIC|ELEVENLABS|GEMINI|SUPABASE)_API_KEY", text), f


def test_core_runs_without_internet_services(sv):
    # L'assistant, la mémoire, les missions et les permissions ne dépendent que d'Ollama local + SQLite.
    assert sv.settings.get("llm.ollama_url").startswith("http://127.0.0.1")
    assert sv.settings.get("server.host") == "127.0.0.1"
