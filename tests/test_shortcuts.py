from firmin.tools.shortcuts import ShortcutIndex, norm, scan


def _make(tmp_path):
    chrome = tmp_path / "Start Menu" / "Applications Chrome"
    chrome.mkdir(parents=True)
    for n in ["Photos Hub", "Photo Studio – compte – Claude artifact", "Firmin"]:
        (chrome / f"{n}.lnk").write_bytes(b"x")
    other = tmp_path / "Bureau"
    other.mkdir()
    for n in ["Google Chrome.lnk", "Notion.lnk", "Telegram.lnk", "Désinstaller Telegram.lnk", "Fall Guys.url",
              "Photos Hub.lnk"]:
        (other / n).write_bytes(b"x")
    import json
    bm = tmp_path / "Bookmarks"
    bm.write_text(json.dumps({"roots": {"bookmark_bar": {"type": "folder", "children": [
        {"type": "url", "name": "Gmail", "url": "https://mail.google.com/"},
        {"type": "folder", "name": "Business", "children": [
            {"type": "url", "name": "Tableau de bord Stripe", "url": "https://dashboard.stripe.com/"}]}]}}}),
        encoding="utf-8")
    data = tmp_path / "E"
    (data / "photos-hub" / "dossiers-claude" / "camille").mkdir(parents=True)
    (data / "boutique-web").mkdir()
    return ShortcutIndex(dirs=[tmp_path / "Start Menu", other], aliases={"cerveau": "Notion"}, bookmarks=[bm],
                         folders=[(data, 3)])


def test_scan_marks_web_apps_and_skips_uninstallers(tmp_path):
    idx = _make(tmp_path)
    names = idx.names()
    assert "Désinstaller Telegram" not in names and "Telegram" in names
    assert names.count("Photos Hub") == 1
    assert set(idx.names(web_only=True)) >= {"Photos Hub", "Firmin"}


def test_find_by_natural_description(tmp_path):
    idx = _make(tmp_path)
    assert idx.find("ma gestionnaire studio").name.startswith("Photo Studio")
    assert idx.find("mon photos hub").name == "Photos Hub"
    assert idx.find("photo hub").name == "Photos Hub"            # transcription approximative
    assert idx.find("notion").name == "Notion"
    assert idx.find("mon cerveau").name == "Notion"               # surnom personnel ([apps.aliases])
    assert idx.find("calculatrice") is None
    assert idx.find("claude") is None                             # « Claude artifact » n'est pas le nom de l'appli
    assert idx.find("chrome", strict=True) is None or idx.find("chrome", strict=True).name == "Google Chrome"


def test_norm():
    assert norm("L'appli Énergie – Test") == "energie test"


def test_bookmarks_and_folders(tmp_path):
    idx = _make(tmp_path)
    assert idx.find("mon onglet gmail").path == "https://mail.google.com/"
    assert idx.find("gmail").kind == "bookmark"
    assert idx.find("le tableau stripe").path.startswith("https://dashboard.stripe")
    f = idx.find("le dossier claude de camille")
    assert f.kind == "folder" and f.path.endswith("camille")
    assert idx.find("dossier photos hub").path.endswith("photos-hub")
    assert idx.find("photos hub").kind == "app"                   # sans « dossier » : l'appli


def test_match_playlist():
    from firmin.core.fastpath import _match_playlist
    pls = [{"name": "Chill 🌙", "uri": "a"}, {"name": "Rap FR", "uri": "b"}, {"name": "Sport", "uri": "c"}]
    assert _match_playlist("ma playlist chill", pls)["uri"] == "a"
    assert _match_playlist("rap fr", pls)["uri"] == "b"
    assert _match_playlist("de la playlist jazz", pls) is None


def test_brain_folder_opened_by_nickname(tmp_path):
    from firmin.tools.shortcuts import ShortcutIndex
    (tmp_path / "cerveau").mkdir()
    idx = ShortcutIndex(dirs=[], bookmarks=[], folders=[(tmp_path, 2)], aliases={"mes fiches": "cerveau"})
    assert idx.find("ouvre mes fiches").kind == "folder"
    assert idx.find("dossier cerveau").path.endswith("cerveau")
