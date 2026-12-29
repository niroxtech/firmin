"""Annonces (voix + écran) : doublons, heures calmes, clé des applis locales."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from firmin.server.app import create_app
from firmin.tools.base import ToolContext


def _events(sv, kind):
    out = []
    sv.events.subscribe(lambda e: e["type"] == kind and out.append(e))
    return out


def test_notifier_speaks_dedupes_and_quiet_hours(sv):
    said, shown = _events(sv, "announce"), _events(sv, "display")
    sv.settings.data.setdefault("notify", {}).update({"quiet_start": 0, "quiet_end": 0})   # jamais calme
    assert sv.notifier.notify("la sauvegarde a échoué.", source="scripts")["dite"]
    assert sv.notifier.notify("la sauvegarde a échoué.", source="scripts").get("doublon")
    assert said[0]["text"] == "Monsieur, la sauvegarde a échoué." and len(shown) == 1
    assert sv.notifier.quiet_now(datetime(2026, 1, 1, 2)) is False
    sv.settings.data["notify"].update({"quiet_start": 23, "quiet_end": 8})
    assert sv.notifier.quiet_now(datetime(2026, 1, 1, 2)) and not sv.notifier.quiet_now(datetime(2026, 1, 1, 12))


@pytest.fixture
def client(sv):
    return TestClient(create_app(sv))


def test_notify_endpoint_needs_key(client, sv):
    said = _events(sv, "announce")
    assert client.post("/api/notify", json={"message": "x"}).status_code == 403
    r = client.post("/api/notify", json={"message": "rendez-vous dans 10 minutes", "source": "agenda", "urgent": True},
                    headers={"X-Firmin-Notify-Key": sv.notifier.key()})
    assert r.status_code == 200 and said[-1]["text"] == "Monsieur, rendez-vous dans 10 minutes"


def test_timer_goes_through_notifier(sv):
    sv.tools.execute("set_timer", {"seconds": 1, "label": "thé"}, ToolContext(sv))
    import time
    time.sleep(1.4)
    assert any(x["source"] == "minuteur" for x in sv.notifier.since(60))
