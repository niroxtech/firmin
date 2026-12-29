from pathlib import Path

from firmin.ui.hud import Screen, browser_args, pick_screen

SCREENS = [Screen(1, r"\\.\DISPLAY1", r"MONITOR\XEC1730\{a}", "MF27X3AL", -1920, 0, 1920, 1080, False),
           Screen(2, r"\\.\DISPLAY2", r"MONITOR\DEL1234\{b}", "Dell", 0, 0, 1920, 1080, True),
           Screen(3, r"\\.\DISPLAY3", r"MONITOR\ABC1234\{c}", "Moniteur PnP générique", 1920, 0, 1920, 1080, False)]


def test_pick_screen_by_monitor_id_name_number_or_default():
    assert pick_screen(SCREENS, "ABC").index == 3
    assert pick_screen(SCREENS, "dell").index == 2
    assert pick_screen(SCREENS, "display1").index == 1
    assert pick_screen(SCREENS, 1).index == 1
    assert pick_screen(SCREENS, "inconnu").index == 3          # dernier écran secondaire
    assert pick_screen(SCREENS, "").index == 3
    assert pick_screen([SCREENS[1]], "ABC").primary
    assert pick_screen([], "ABC") is None
    assert "ABC1234" in SCREENS[2].label() and "DISPLAY3" in SCREENS[2].label()


def test_browser_args_place_fullscreen_window_on_screen():
    a = browser_args("chrome.exe", "http://127.0.0.1:8765/hud", SCREENS[0], Path("p"))
    assert "--app=http://127.0.0.1:8765/hud" in a and "--start-fullscreen" in a
    assert "--window-position=-1920,0" in a and "--window-size=1920,1080" in a
    assert any(x.startswith("--user-data-dir=") for x in a)


def test_speaker_output_reports_voice_level():
    import numpy as np
    from firmin.voice.audio import SpeakerOutput
    out = SpeakerOutput(None)
    seen = []
    out.level_sink = seen.append
    out._level(np.full(800, 0.5, np.float32))
    assert abs(seen[0] - 0.5) < 1e-4


def test_launch_reuses_existing_hud_window(monkeypatch, tmp_path):
    import firmin.ui.hud as hud
    moved = []
    monkeypatch.setattr(hud, "list_screens", lambda: SCREENS)
    monkeypatch.setattr(hud, "_hud_windows", lambda: [42])
    monkeypatch.setattr(hud, "move_to", lambda h, s: moved.append((h, s)))
    monkeypatch.setattr(hud, "_reload", lambda h: None)
    monkeypatch.setattr(hud.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("2e fenêtre")))
    msg = hud.launch("http://x/hud", tmp_path, "ABC")
    assert moved and moved[0][0] == 42 and "ABC" in moved[0][1].monitor_id and "ramené" in msg


def test_window_on_firmin_screen_goes_back_to_the_main_screen():
    from firmin.ui.hud import Screen, window_target
    main = Screen(1, r"\\.\DISPLAY1", "MONITOR\\MSI\\x", "MF27X3AL", 0, 0, 1920, 1080, True)
    yodo = Screen(3, r"\\.\DISPLAY3", "MONITOR\\ABC1234\\x", "Generic", 1920, 0, 1920, 1080, False)
    assert window_target((2000, 100, 2800, 700), yodo, main) == (80, 100)       # même place relative
    assert window_target((1500, 0, 2000, 400), yodo, main) is None              # centre sur l'écran principal
    assert window_target((1920, 0, 3840, 1080), yodo, main) == (0, 0)           # plein écran : rentre
