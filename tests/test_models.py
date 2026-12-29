from firmin.llm.models import ModelManager, preflight, recommend
from tests.conftest import FakeOllama


def test_recommend_tiers():
    assert recommend({"ram_gb": 32, "gpus": [{"vendor": "nvidia", "vram_gb": 24}]}).chat == "qwen3:30b"
    assert recommend({"ram_gb": 32, "gpus": [{"vendor": "nvidia", "vram_gb": 12}]}).chat == "qwen3:14b"
    assert recommend({"ram_gb": 16, "gpus": [{"vendor": "nvidia", "vram_gb": 8}]}).chat == "qwen3:8b"
    assert recommend({"ram_gb": 15.7, "gpus": []}).tier == "cpu-16"
    assert recommend({"ram_gb": 31.8, "gpus": [{"vendor": "amd", "vram_gb": 4}]}).tier == "cpu-32"
    assert recommend({"ram_gb": 8, "gpus": []}).chat == "qwen3:1.7b"


def test_preflight_blocks_insufficient_resources():
    rec = recommend({"ram_gb": 16, "gpus": []})
    assert preflight(rec, {"ram_gb": 16, "gpus": [], "disk_free_gb": 3})
    assert preflight(rec, {"ram_gb": 16, "gpus": [], "disk_free_gb": 100}) == []
    assert preflight(rec, {"ram_gb": 8, "gpus": [], "disk_free_gb": 100}, ["qwen3:30b"])


def test_resolve_and_fallback(sv):
    mm = ModelManager(FakeOllama(), sv.settings, {"ram_gb": 16, "gpus": []})
    assert mm.resolve("chat") == "qwen3:4b"
    assert mm.resolve("mission") == "qwen3:8b"
    assert mm.resolve("embed") == "nomic-embed-text"
    fo = FakeOllama()
    fo.models = ["qwen3:1.7b"]
    mm2 = ModelManager(fo, sv.settings, {"ram_gb": 16, "gpus": []})
    assert mm2.resolve("chat") == "qwen3:1.7b"            # repli sur le meilleur installé
    sv.settings.data["llm"]["chat_model"] = "mistral-small3.2:24b"
    assert mm.resolve("chat") == "mistral-small3.2:24b"   # choix explicite respecté


def test_install_respects_preflight(sv):
    fo = FakeOllama()
    fo.models = []
    mm = ModelManager(fo, sv.settings, {"ram_gb": 16, "gpus": [], "disk_free_gb": 1})
    try:
        mm.install(["qwen3:8b"])
        raise AssertionError("aurait dû refuser")
    except RuntimeError as e:
        assert "disque" in str(e)
    mm._hw["disk_free_gb"] = 100
    assert mm.install(["qwen3:8b"]) == ["qwen3:8b"]
