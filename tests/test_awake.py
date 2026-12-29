import time

from firmin.ui.awake import ES_CONTINUOUS, ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED, KeepAwake


def test_keep_awake_sets_then_releases():
    calls = []
    k = KeepAwake(set_state=lambda f: calls.append(f) or 1)
    assert k.start()
    for _ in range(50):
        if calls:
            break
        time.sleep(0.01)
    assert calls[0] == ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    assert k.active
    k.stop()
    assert calls[-1] == ES_CONTINUOUS      # Windows reprend ses délais de veille habituels
    assert not k.active


def test_keep_awake_not_started_twice():
    k = KeepAwake(set_state=lambda f: 1)
    assert k.start()
    assert not k.start()
    k.stop()


def test_screen_may_sleep_by_default():
    from firmin.config import load_settings
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        assert load_settings(Path(d)).get("ui.keep_screen_awake") is False
