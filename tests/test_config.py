import tomllib

from firmin.config import deep_merge, dump_toml, load_settings


def test_defaults_and_user_override(home):
    s = load_settings(home)
    assert s.get("server.host") == "127.0.0.1"           # jamais exposé par défaut
    assert s.get("missions.max_retries") == 1             # surcharge utilisateur
    assert s.get("voice.tts.piper_voice") == "fr_FR-tom-medium"
    assert s.db_path.parent == home
    assert s.workspace.exists() and s.logs_dir.exists()


def test_env_override(home, monkeypatch):
    monkeypatch.setenv("FIRMIN__LLM__CHAT_MODEL", "qwen3:14b")
    monkeypatch.setenv("FIRMIN__LLM__TEMPERATURE", "0.1")
    monkeypatch.setenv("FIRMIN__VOICE__BARGE_IN", "false")
    s = load_settings(home)
    assert s.get("llm.chat_model") == "qwen3:14b"
    assert s.get("llm.temperature") == 0.1
    assert s.get("voice.barge_in") is False


def test_update_user_config_roundtrip(home):
    s = load_settings(home)
    s.update_user_config({"llm": {"chat_model": "qwen3:8b"}, "voice": {"tts": {"length_scale": 1.1}}})
    data = tomllib.loads(s.user_config_path.read_text(encoding="utf-8"))
    assert data["llm"]["chat_model"] == "qwen3:8b"
    assert data["missions"]["max_retries"] == 1           # réglages existants conservés
    assert load_settings(home).get("voice.tts.length_scale") == 1.1


def test_dump_toml_escapes():
    text = dump_toml({"a": {"s": 'C:\\Users\\x "y"', "l": [1, "b"], "t": True}})
    assert tomllib.loads(text) == {"a": {"s": 'C:\\Users\\x "y"', "l": [1, "b"], "t": True}}


def test_deep_merge():
    assert deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"c": 3}}) == {"a": {"b": 1, "c": 3}}


def test_logging_survives_library_reconfiguration(tmp_path):
    """Bug réel : après l'import de speechbrain, firmin.log n'était plus écrit."""
    import logging
    import logging.config
    from firmin import logs
    logs._configured = False
    logs.setup_logging(tmp_path)
    logging.config.dictConfig({"version": 1, "disable_existing_loggers": True,
                               "root": {"level": "WARNING", "handlers": []}})
    logging.getLogger("firmin.test").info("toujours là")
    for h in logs._handlers:
        h.flush()
    assert "toujours là" in (tmp_path / "firmin.log").read_text(encoding="utf-8")


def test_dump_toml_quotes_special_keys():
    import tomllib
    from firmin.config import dump_toml
    d = {"satellites": {"chambre parents": {"token": "x\ny"}, "séjour": {"a.b": 1}}, "ok-1": True}
    assert tomllib.loads(dump_toml(d)) == d
