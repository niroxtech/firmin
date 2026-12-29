"""Musique sur l'enceinte : Firmin doit encore entendre « Firmin » et ne pas enregistrer la musique sans fin."""
import numpy as np

from firmin.voice.vad import EnergyVAD, UtteranceSegmenter


def _frame(level, n=480, seed=0):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(n).astype(np.float32)
    return x / np.sqrt(np.mean(x ** 2)) * level


def test_music_is_not_speech_but_voice_on_top_is():
    vad = EnergyVAD(0.004, 3.0)
    vad.noise_floor = 0.002                       # calibré dans le silence, avant la musique
    music = [_frame(0.03 * (1 + 0.3 * np.sin(i / 5)), seed=i) for i in range(150)]
    assert all(vad.is_speech(f) for f in music[:20])          # sans mode musique : tout passe pour de la parole
    vad.music_mode = True
    assert sum(vad.is_speech(f) for f in music) < 40          # avec : la musique seule ne déclenche presque plus
    assert vad.is_speech(_frame(0.15))                        # votre voix par-dessus, oui


def test_short_utterances_in_music_mode():
    vad = EnergyVAD(0.004, 3.0)
    seg = UtteranceSegmenter(vad, 16000, 30, 700, max_utterance_s=30)
    seg.max_frames = int(6 * 1000 / 30)                        # ce que fait le pipeline quand la musique joue
    out = None
    for i in range(400):
        out = seg.feed(_frame(0.2, seed=i)) if out is None else out
    assert out is not None and len(out) <= 6.1 * 16000


def test_noise_floor_is_not_frozen_by_music_at_startup():
    import numpy as np
    from firmin.voice.vad import EnergyVAD
    v = EnergyVAD(0.004, 3.0)
    loud = [np.full(480, 0.05, dtype=np.float32)] * 20
    v.calibrate(loud)                                   # musique forte au lancement
    assert v.threshold <= 0.03 * 3 + 1e-9               # plafonné
    quiet = np.full(480, 0.01, dtype=np.float32)
    for _ in range(400):                                # 12 s de calme ensuite
        v.is_speech(quiet)
    assert v.threshold < 0.04                           # le seuil est redescendu
    assert v.is_speech(np.full(480, 0.06, dtype=np.float32))   # une voix normale passe


def test_vad_rebases_after_music_is_lowered():
    import numpy as np
    from firmin.voice.vad import EnergyVAD
    v = EnergyVAD(0.004, 3.0)
    v.calibrate([np.full(480, 0.01, dtype=np.float32)] * 20)
    v.music_mode = True
    for _ in range(100):
        v.is_speech(np.full(480, 0.2, dtype=np.float32))           # musique forte
    assert v.threshold >= 0.4
    v.rebase()                                                      # musique baissée à 15 %
    for _ in range(10):
        v.is_speech(np.full(480, 0.03, dtype=np.float32))
    assert v.threshold < 0.1 and not v.is_speech(np.full(480, 0.03, dtype=np.float32))
    assert v.is_speech(np.full(480, 0.15, dtype=np.float32))       # votre voix passe par-dessus
