import threading
import time

import numpy as np
import pytest

from firmin.voice.pipeline import VoiceService
from firmin.voice.text import SentenceChunker, clean_for_speech
from firmin.voice.vad import EnergyVAD, UtteranceSegmenter
from firmin.voice.wakeword import TextWakeWord

SR = 16000
FRAME = SR * 30 // 1000


def silence(ms, level=0.002):
    rng = np.random.default_rng(0)
    n = ms // 30
    return [rng.normal(0, level, FRAME).astype(np.float32) for _ in range(n)]


def speech(ms, amp=0.2):
    t = np.arange(FRAME) / SR
    return [(amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32) for _ in range(ms // 30)]


class FakeSTT:
    model_name = "fake"

    def __init__(self, texts):
        self.texts = list(texts)

    def transcribe(self, audio):
        return self.texts.pop(0) if self.texts else ""


class FakeTTS:
    sample_rate = 16000

    def __init__(self):
        self.spoken = []

    def synthesize(self, text):
        self.spoken.append(text)
        return np.zeros(1600, dtype=np.float32)

    def name(self):
        return "fake"


class FakeOutput:
    def __init__(self, duration=0.05):
        self.duration = duration
        self.interrupted = 0

    def play(self, audio, rate, stop):
        end = time.time() + self.duration
        while time.time() < end:
            if stop.is_set():
                self.interrupted += 1
                return False
            time.sleep(0.005)
        return True


class OwnerVerifier:
    """Empreinte vocale factice : `owner` décide si la voix entendue est celle du propriétaire."""
    enrolled = True

    def __init__(self, owner=True):
        self.owner = owner

    def is_owner(self, audio, min_s=0.6):
        return self.owner, (0.8 if self.owner else 0.1)


def make_voice(sv, texts, out=None):
    tts = FakeTTS()
    vs = VoiceService(sv, source=None, stt=FakeSTT(texts), tts=tts, output=out or FakeOutput())
    sv.voice = vs
    vs.calibrate(iter(silence(600)))
    return vs, tts


def feed(vs, frames):
    for f in frames:
        vs.process_frame(f)


def wait_idle(vs, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if vs.mode != vs.BUSY and vs.speaker._idle.is_set():
            return True
        time.sleep(0.02)
    return False


def test_segmenter_detects_utterance():
    vad = EnergyVAD(0.01)
    vad.calibrate(silence(300))
    seg = UtteranceSegmenter(vad, SR, 30, silence_ms=300)
    outs = [u for f in silence(300) + speech(600) + silence(400) if (u := seg.feed(f)) is not None]
    assert len(outs) == 1 and 0.6 <= outs[0].size / SR <= 1.3
    # bruit court (< 250 ms) ignoré
    outs = [u for f in speech(60) + silence(400) if (u := seg.feed(f)) is not None]
    assert outs == []


def test_vad_adapts_to_noise():
    vad = EnergyVAD(0.005)
    vad.calibrate(silence(600, level=0.02))
    assert vad.threshold > 0.02
    assert not vad.is_speech(silence(30, level=0.02)[0])
    assert vad.is_speech(speech(30, amp=0.3)[0])


@pytest.mark.parametrize("text,hit,cmd", [
    ("Firmin, quelle heure est-il ?", True, "quelle heure est-il ?"),
    ("Hey Firmain ouvre le bloc-notes", True, "ouvre le bloc-notes"),
    ("OK Firmin.", True, ""),
    ("j'ai parlé de firmin à Paul", False, ""),
    ("Bonjour tout le monde", False, ""),
])
def test_wake_word(text, hit, cmd):
    assert TextWakeWord("firmin").match(text) == (hit, cmd)


def test_custom_wake_word():
    assert TextWakeWord("Friday").match("Friday, lance la musique") == (True, "lance la musique")


def test_chunker_and_cleaning():
    c = SentenceChunker()
    out = []
    for tok in ["Voici ", "le plan. ", "Le prix est ", "de 3.5 € ", "par mois ! ", "Ensuite"]:
        out += c.feed(tok)
    assert out == ["Voici le plan.", "Le prix est de 3.5 € par mois !"] and c.flush() == ["Ensuite"]
    assert clean_for_speech("**Note** : voir https://x.fr 🚀") == "Note : voir"


def test_wake_and_command_in_one_utterance(sv, fake_ollama):
    fake_ollama.handler = lambda *a: {"content": "Il est dix-huit heures. Autre chose ?"}
    vs, tts = make_voice(sv, ["Firmin, quelle heure est-il ?"])
    feed(vs, speech(900) + silence(900))
    assert wait_idle(vs)
    assert tts.spoken == ["Il est dix-huit heures.", "Autre chose ?"]
    assert vs.mode == vs.FOLLOWUP
    msgs = sv.store.get_messages(vs.conversation_id)
    assert msgs[0]["content"] == "quelle heure est-il ?" and msgs[0]["meta"]["actor"] == "voice"


def test_wake_only_then_followup_without_wakeword(sv, fake_ollama):
    fake_ollama.handler = lambda m, msgs, t, f: {"content": f"Réponse à : {msgs[-1]['content']}."}
    vs, tts = make_voice(sv, ["Firmin.", "ouvre mes notes", "et ensuite résume-les"])
    vs.cfg["follow_up"] = "always"                                 # conversation continue (option)
    feed(vs, speech(600) + silence(900))
    assert tts.spoken[0].startswith("Oui") and vs.mode == vs.ACTIVE
    feed(vs, speech(900) + silence(900))
    assert wait_idle(vs)
    feed(vs, speech(900) + silence(900))                          # pas de mot d'activation : fenêtre de suivi
    assert wait_idle(vs)
    assert tts.spoken[-1] == "Réponse à : et ensuite résume-les."


def test_passive_ignores_speech_without_wakeword(sv, fake_ollama):
    vs, tts = make_voice(sv, ["on parle d'autre chose"])
    feed(vs, speech(900) + silence(900))
    assert tts.spoken == [] and fake_ollama.calls == [] and vs.mode == vs.PASSIVE


def test_followup_window_expires(sv):
    sv.settings.data["voice"]["follow_up_s"] = 0.05
    vs, _ = make_voice(sv, [])
    vs.trigger_listen()
    time.sleep(0.1)
    feed(vs, silence(60))
    assert vs.mode == vs.PASSIVE


def test_barge_in_interrupts_speech(sv, fake_ollama):
    sv.settings.data["voice"]["barge_mode"] = "natural"
    fake_ollama.handler = lambda *a: {"content": "Une très longue réponse qui va durer. " * 3}
    out = FakeOutput(duration=1.0)
    vs, tts = make_voice(sv, ["Firmin, raconte-moi tout"], out)
    vs.verifier = OwnerVerifier(True)
    feed(vs, speech(900) + silence(900))
    end = time.time() + 3
    while not vs.speaker.speaking and time.time() < end:
        time.sleep(0.01)
    assert vs.speaker.speaking
    feed(vs, speech(1500, amp=0.5))                              # l'utilisateur parle longuement par-dessus
    end = time.time() + 1
    while out.interrupted == 0 and time.time() < end:
        time.sleep(0.01)
    assert out.interrupted >= 1
    assert any(e["type"] == "voice" and e.get("action") == "barge_in" for e in sv.events.recent)
    feed(vs, silence(600))                                        # fin de sa phrase
    time.sleep(0.2)
    assert wait_idle(vs)
    assert vs.mode in (vs.ACTIVE, vs.FOLLOWUP)


def test_voice_emergency_stop(sv):
    vs, tts = make_voice(sv, ["Firmin, arrêt d'urgence"])
    feed(vs, speech(900) + silence(900))
    assert sv.killswitch.engaged
    assert wait_idle(vs) and "Arrêt d'urgence" in tts.spoken[0]


def test_stt_failure_is_handled(sv):
    class Broken:
        model_name = "x"

        def transcribe(self, audio):
            raise RuntimeError("GPU perdu")
    vs, _ = make_voice(sv, [])
    vs.stt = Broken()
    vs.trigger_listen()
    feed(vs, speech(900) + silence(900))
    assert "GPU perdu" in vs.error and vs.mode != vs.BUSY


def test_audio_source_failure_retries(sv):
    class FlakySource:
        def __init__(self):
            self.opens = 0

        def open(self):
            self.opens += 1
            if self.opens < 2:
                raise RuntimeError("périphérique absent")

        def frames(self):
            yield from silence(900)

        def close(self):
            pass
    src = FlakySource()
    vs = VoiceService(sv, src, FakeSTT([]), FakeTTS(), FakeOutput())
    vs._stop.wait = lambda t: time.sleep(0.01)  # accélère le délai de reprise
    th = threading.Thread(target=vs._run_forever, daemon=True)
    th.start()
    end = time.time() + 3
    while src.opens < 2 and time.time() < end:
        time.sleep(0.01)
    vs._stop.set()
    assert src.opens >= 2


def test_resample():
    from firmin.voice.audio import resample
    x = np.sin(np.linspace(0, 100, 48000)).astype(np.float32)
    y = resample(x, 48000, 16000)
    assert y.size == 16000 and y.dtype == np.float32


def test_echo_does_not_trigger_barge_in_but_user_does(sv):
    """L'Echo Dot rejoue la voix de Firmin dans le micro : seule la voix de l'utilisateur doit interrompre."""
    sv.settings.data["voice"]["barge_mode"] = "natural"
    from firmin.voice.aec import EchoCanceller
    from tests.test_aec import room, speechlike
    aec = EchoCanceller(delay_ms=200, track=False)
    vs = VoiceService(sv, source=None, stt=FakeSTT([]), tts=FakeTTS(), output=FakeOutput(), aec=aec,
                      verifier=OwnerVerifier(True))
    vs.calibrate(iter(silence(600)))
    ref = speechlike(SR * 4, amp=0.3)
    mic = room(ref, 0.2, gain=0.8)                 # écho fort : enceinte proche du micro
    t0 = 1000.0
    aec.ref.t0 = t0
    for i in range(0, ref.size, FRAME):
        aec.feed_reference(ref[i:i + FRAME], t0 + i / SR)
    vs.speaker.speaking = True
    for i in range(0, int(3.0 * SR), FRAME):
        vs.process_frame(mic[i:i + FRAME], t0 + i / SR)
    assert not any(e.get("action") in ("barge_in", "duck") for e in sv.events.recent), \
        "l'écho seul a interrompu Firmin"
    t = np.arange(SR) / SR
    user = (0.4 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
    for k, i in enumerate(range(int(3.0 * SR), int(3.9 * SR), FRAME)):
        vs.process_frame(mic[i:i + FRAME] + user[k * FRAME:(k + 1) * FRAME], t0 + i / SR)
    assert any(e.get("action") == "duck" for e in sv.events.recent)   # il baisse la voix et écoute


def test_echo_without_aec_would_trigger_barge_in(sv):
    """Contrôle : sans annulation d'écho, le même écho provoque une fausse interruption."""
    sv.settings.data["voice"]["barge_mode"] = "natural"
    from tests.test_aec import room, speechlike
    vs, _ = make_voice(sv, [])
    vs.verifier = OwnerVerifier(True)
    mic = room(speechlike(SR * 2, amp=0.3), 0.2, gain=0.8)
    vs.speaker.speaking = True
    for i in range(0, mic.size - FRAME, FRAME):
        vs.process_frame(mic[i:i + FRAME])
    assert any(e.get("action") in ("duck", "barge_in") for e in sv.events.recent)


def test_output_device_candidates(monkeypatch):
    import types
    from firmin.voice import audio
    devices = [{"name": "Haut-parleurs (Realtek)", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2},
               {"name": "Micro (FIFINE)", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0},
               {"name": "Écouteurs (Echo Dot-X1) MME", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2},
               {"name": "Écouteurs (Echo Dot-X1)", "hostapi": 1, "max_input_channels": 0, "max_output_channels": 2}]
    fake = types.SimpleNamespace(query_devices=lambda: devices,
                                 query_hostapis=lambda: [{"name": "MME"}, {"name": "Windows WASAPI"}])
    monkeypatch.setattr(audio, "_sd", lambda: fake)
    assert audio.resolve_device("Echo,Bose", "output") == 2        # MME préféré en sortie
    devices.pop(); devices.pop()                                   # Echo Dot déconnecté
    assert audio.resolve_device("Echo,Realtek", "output") == 0     # repli sur le 2e nom
    assert audio.resolve_device("Echo,Bose", "output") is None     # sortie Windows par défaut
    assert audio.resolve_device("FIFINE", "input") == 1


def test_virtual_devices_are_skipped(monkeypatch):
    """« FIFINE » matchait d'abord le périphérique virtuel fifine au lieu du micro SC3."""
    import types
    from firmin.voice import audio
    devices = [{"name": "fifine - Stream (fifine Virtual Audio Device)", "hostapi": 0,
                "max_input_channels": 2, "max_output_channels": 0},
               {"name": "Microphone (fifine SC3)", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0},
               {"name": "fifine - Gaming (fifine Virtual Audio Device)", "hostapi": 0,
                "max_input_channels": 0, "max_output_channels": 2},
               {"name": "Haut-parleurs (fifine SC3)", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2}]
    fake = types.SimpleNamespace(query_devices=lambda: devices, query_hostapis=lambda: [{"name": "MME"}])
    monkeypatch.setattr(audio, "_sd", lambda: fake)
    assert audio.resolve_device("FIFINE", "input") == 1
    assert audio.resolve_device("SC3,FIFINE", "input") == 1
    assert audio.resolve_device("Echo,Bose,SC3", "output") == 3
    assert audio.resolve_device("Virtual", "input") == 0           # ciblage explicite toujours possible


def test_playback_preparation_and_hq_resample():
    import numpy as np
    from firmin.voice import audio
    sr = 22050
    t = np.arange(sr) / sr
    x = (1.4 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)          # dépasse 0 dBFS
    y = audio.prepare_playback(x, sr)
    assert np.max(np.abs(y)) <= 0.951 and abs(y[0]) < 1e-6 and abs(y[-1]) < 1e-3
    z = audio.resample_hq(y, sr, 48000)
    assert abs(z.size - 48000) <= 1
    spec = np.abs(np.fft.rfft(z[4800:-4800]))
    freqs = np.fft.rfftfreq(z[4800:-4800].size, 1 / 48000)
    assert abs(freqs[np.argmax(spec)] - 440) < 2
    assert np.max(np.abs(z)) < 1.0


def test_whisper_falls_back_to_cpu_when_cuda_dll_missing(monkeypatch):
    import numpy as np
    from firmin.voice import stt as stt_mod
    calls = []

    class Seg:
        text, no_speech_prob = " bonjour", 0.1

    class FakeModel:
        def __init__(self, device):
            self.device = device

        def transcribe(self, audio, **kw):
            calls.append(self.device)
            if self.device == "cuda":
                raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
            return [Seg()], None

    s = stt_mod.WhisperSTT(device="cuda", compute_type="float16")
    monkeypatch.setattr(s, "load", lambda: s._model or setattr(s, "_model", FakeModel(s.device)) or s._model)
    assert s.transcribe(np.zeros(1600, np.float32)) == "bonjour"
    assert calls == ["cuda", "cpu"] and s.device == "cpu"


def test_hey_firmin_variants():
    from firmin.voice.wakeword import TextWakeWord
    w = TextWakeWord("firmin")
    for t, rest in [("Hey Firmin, quelle heure est-il ?", "quelle heure est-il ?"), ("Ey Firmin quelle heure", "quelle heure"),
                    ("Hé Firmin, allume", "allume"), ("Héfirmin quelle heure", "quelle heure"),
                    ("Et Firmin, la météo", "la météo"), ("Hey Fermin, ça va", "ça va")]:
        assert w.match(t) == (True, rest), t
    assert w.match("il parlait de firmin hier soir avec moi")[0] is False


def _fake_qwen(monkeypatch, calls):
    import sys
    import types
    import numpy as np

    class FakeModel:
        def generate_voice_design(self, text, language, instruct):
            calls.append(("design", language))
            return [np.zeros(2400, np.float32)], 24000

        def create_voice_clone_prompt(self, ref_audio, ref_text):
            calls.append(("prompt", ref_text[:7]))
            return "PROMPT"

        def generate_voice_clone(self, text, language, voice_clone_prompt):
            calls.append(("clone", language, voice_clone_prompt))
            return [np.ones(4800, np.float32) * 0.1], 24000

    monkeypatch.setitem(sys.modules, "qwen_tts", types.SimpleNamespace(Qwen3TTSModel=None))
    from firmin.voice import qwen_voice
    monkeypatch.setattr(qwen_voice, "_load", lambda model_id, device: FakeModel())
    monkeypatch.setattr(qwen_voice, "_free", lambda m: None)
    return qwen_voice


def test_qwen_design_pick_and_speak(monkeypatch, tmp_path):
    import pytest
    pytest.importorskip("soundfile")
    calls = []
    qv = _fake_qwen(monkeypatch, calls)
    paths = qv.design_candidates(tmp_path)
    assert len(paths) == 3 and all(p.exists() for p in paths)
    ref = qv.pick_candidate(tmp_path, 2)
    assert ref.exists() and "chaleureux" not in ref.name
    tts = qv.QwenTTS(tmp_path)
    assert tts.available()
    a = tts.synthesize("Bonjour Monsieur.")
    assert a.size == 4800 and tts.sample_rate == 24000
    assert ("clone", "French", "PROMPT") in calls and ("prompt", "Bonsoir") in calls


def test_qwen_falls_back_when_no_voice_chosen(monkeypatch, home):
    from firmin.config import load_settings
    from firmin.voice.tts import PiperTTS, build_tts
    _fake_qwen(monkeypatch, [])
    s = load_settings(home)
    s.update_user_config({"voice": {"tts": {"engine": "qwen", "fallback": "piper"}}})
    s = load_settings(home)
    assert isinstance(build_tts(s), PiperTTS)


def test_alexa_mode_sleeps_after_answer(sv, fake_ollama):
    sv.settings.data["voice"]["follow_up"] = "question"
    fake_ollama.handler = lambda *a: {"content": "Il est dix-huit heures."}
    vs, tts = make_voice(sv, ["Hey Firmin, quelle heure est-il ?", "et demain"])
    feed(vs, speech(900) + silence(900))
    assert wait_idle(vs) and vs.mode == vs.PASSIVE                # réponse sans question : retour en veille
    n = len(fake_ollama.calls)
    feed(vs, speech(900) + silence(900))                          # sans « Hey Firmin » : ignoré
    assert wait_idle(vs) and len(fake_ollama.calls) == n


def test_mute_ignores_everything(sv, fake_ollama):
    vs, tts = make_voice(sv, ["Hey Firmin, quelle heure est-il ?"])
    vs.set_muted(True)
    feed(vs, speech(900) + silence(900))
    assert tts.spoken == [] and fake_ollama.calls == [] and vs.status()["muted"] is True
    assert sv.store.kv_get("voice_muted") == "1"
    vs.set_muted(False)
    fake_ollama.handler = lambda *a: {"content": "Il est midi."}
    feed(vs, speech(900) + silence(900))
    assert wait_idle(vs) and tts.spoken == ["Il est midi."]


def test_pocket_engine_uses_chosen_voice_and_caches(monkeypatch, tmp_path):
    import sys
    import types
    import numpy as np
    calls = []

    class FakeModel:
        sample_rate = 24000

        @classmethod
        def load_model(cls, language=None):
            calls.append(("load", language))
            return cls()

        def get_state_for_audio_prompt(self, path):
            calls.append(("state", path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]))
            return {"voice": path}

        def generate_audio(self, state, text):
            calls.append(("gen", text))
            return np.ones(2400, np.float32) * 0.2

    def export_model_state(state, path):
        open(path, "wb").write(b"x")

    monkeypatch.setitem(sys.modules, "pocket_tts", types.SimpleNamespace(TTSModel=FakeModel,
                                                                          export_model_state=export_model_state))
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(set_num_threads=lambda n: None))
    from firmin.voice.pocket_voice import PocketTTS
    (tmp_path / "qwen").mkdir()
    (tmp_path / "qwen" / "firmin_ref.wav").write_bytes(b"RIFF")
    t = PocketTTS(tmp_path)
    assert t.available()
    a = t.synthesize("Bonsoir Monsieur.")
    assert a.size == 2400 and ("load", "french") in calls and ("state", "firmin_ref.wav") in calls
    cached = list((tmp_path / "pocket").glob("firmin_french_*.safetensors"))
    assert len(cached) == 1
    t2 = PocketTTS(tmp_path)
    t2.synthesize("Encore.")
    assert calls[-2] == ("state", cached[0].name)                  # 2e démarrage : cache, pas de recalcul
    # nouvelle voix choisie (même date possible) : nouveau calcul, pas l'ancien cache
    (tmp_path / "qwen" / "firmin_ref.wav").write_bytes(b"RIFF-nouvelle-voix")
    t3 = PocketTTS(tmp_path)
    t3.synthesize("Bonjour.")
    assert calls[-2] == ("state", "firmin_ref.wav")


def test_pocket_falls_back_without_voice(monkeypatch, home):
    import sys
    import types
    from firmin.config import load_settings
    from firmin.voice.tts import PiperTTS, build_tts
    monkeypatch.setitem(sys.modules, "pocket_tts", types.SimpleNamespace())
    s = load_settings(home)
    s.data["voice"]["tts"]["engine"] = "pocket"
    assert isinstance(build_tts(s), PiperTTS)


def test_fallback_tts_switches_once():
    import numpy as np
    from firmin.voice.tts import FallbackTTS, NullTTS, TTSEngine

    class Broken(TTSEngine):
        def synthesize(self, text):
            raise RuntimeError("gated")

    made = []
    f = FallbackTTS(Broken(), lambda: made.append(1) or NullTTS())
    assert f.synthesize("a").size == 0 and f.synthesize("b").size == 0 and made == [1]
    assert f.failed_reason == "gated" and isinstance(f.sample_rate, int)


def test_far_quiet_voice_is_heard(sv, fake_ollama):
    """Pièce calme (bruit ~0,001) et voix lointaine (~0,006 RMS) : l'ancien seuil fixe 0,012 la ratait."""
    fake_ollama.handler = lambda *a: {"content": "Je vous entends."}
    tts = FakeTTS()
    stt = FakeSTT(["Hey Firmin, tu m'entends ?"])
    vs = VoiceService(sv, source=None, stt=stt, tts=tts, output=FakeOutput())
    sv.voice = vs
    vs.calibrate(iter(silence(600, level=0.001)))
    feed(vs, speech(900, amp=0.008) + silence(900, level=0.001))
    assert wait_idle(vs) and tts.spoken == ["Je vous entends."]


def test_fuzzy_wake_word():
    from firmin.voice.wakeword import TextWakeWord
    w = TextWakeWord("firmin")
    for t, rest in [("Hey Firmint, quelle heure ?", "quelle heure ?"), ("Virmin, la météo", "la météo"),
                    ("Afirmin, ouvre", "ouvre"), ("Firmun quelle heure", "quelle heure")]:
        assert w.match(t) == (True, rest), t
    for t in ["c'est jamais", "il pleut aujourd'hui", "je vais voir ça", "Service compris", "Fermer la porte", "La firme est fermée", "L'infirmier arrive",
              "Ferme la fenêtre", "Je peux affirmer que oui"]:
        assert w.match(t)[0] is False, t


def test_backchannel_does_not_stop_firmin(sv, fake_ollama):
    """« ouais » pendant qu'il parle : il baisse la voix, écoute, puis continue sans s'arrêter."""
    sv.settings.data["voice"]["barge_mode"] = "natural"
    fake_ollama.handler = lambda *a: {"content": "Une très longue réponse qui va durer. " * 3}
    out = FakeOutput(duration=1.0)
    out.volume = 1.0
    vs, tts = make_voice(sv, ["Firmin, raconte-moi tout", "ouais"], out)
    vs.verifier = OwnerVerifier(True)
    feed(vs, speech(900) + silence(900))
    end = time.time() + 3
    while not vs.speaker.speaking and time.time() < end:
        time.sleep(0.01)
    feed(vs, speech(900, amp=0.5))
    assert out.volume < 1.0                                      # il baisse la voix
    feed(vs, silence(600))
    end = time.time() + 2
    while out.volume < 1.0 and time.time() < end:
        time.sleep(0.01)
    assert out.volume == 1.0 and out.interrupted == 0             # et reprend normalement
    assert not any(e.get("action") == "barge_in" for e in sv.events.recent)


def test_foreign_voice_is_ignored(sv, fake_ollama):
    class Verifier:
        def is_owner(self, audio):
            return False, 0.1
    sv.settings.data["voice"]["speaker"]["strict"] = True
    vs, tts = make_voice(sv, ["Hey Firmin, quelle heure est-il ?"])
    vs.verifier = Verifier()
    feed(vs, speech(900) + silence(900))
    assert tts.spoken == [] and fake_ollama.calls == []


def test_mic_can_be_reopened(monkeypatch):
    """Bug réel : après close(), un nouvel open() ne renvoyait plus aucune trame."""
    import types
    from firmin.voice import audio

    class FakeStream:
        def __init__(self, callback=None, **kw):
            self.cb, self.active = callback, True

        def start(self):
            self.cb(np.full((480, 1), 0.1, np.float32), 480, None, None)
            self.cb(np.full((480, 1), 0.1, np.float32), 480, None, None)

        def stop(self):
            pass

        def close(self):
            pass
    fake = types.SimpleNamespace(
        query_devices=lambda *a, **k: {"name": "Micro", "default_samplerate": 16000},
        check_input_settings=lambda **k: None, InputStream=FakeStream)
    monkeypatch.setattr(audio, "_sd", lambda: fake)
    monkeypatch.setattr(audio, "resolve_device", lambda spec, kind: 0)
    mic = audio.MicSource(None, 16000)
    for _ in range(2):
        mic.open()
        got = next(iter(mic.frames()))
        assert got.size == 480
        mic.close()


def test_unplugged_mic_comes_back_without_a_restart(monkeypatch):
    """La liste des périphériques est relue après un décrochage, mais jamais pendant un son."""
    import types
    from firmin.voice import audio
    calls, plugged = [], [True]

    class Stream:
        def __init__(self, **k):
            if not plugged[0]:
                raise RuntimeError("Insufficient memory [PaErrorCode -9992]")
            self.active = True

        def start(self): pass
        def stop(self): pass
        def close(self): calls.append("close")

    def initialize():
        calls.append("init")
        plugged[0] = True
    monkeypatch.setattr(audio, "_sd", lambda: types.SimpleNamespace(
        query_devices=lambda *a, **k: {"name": "Micro", "default_samplerate": 48000, "max_output_channels": 2},
        check_input_settings=lambda **k: None, InputStream=Stream, OutputStream=Stream,
        _terminate=lambda: calls.append("term"), _initialize=initialize))
    monkeypatch.setattr(audio, "resolve_device", lambda spec, kind: 0)
    monkeypatch.setattr(audio, "_keep_alives", [])
    keep, mic, out = audio.HdmiKeepAlive("tv"), audio.MicSource(None), audio.SpeakerOutput(None)
    keep.start()
    out._device()
    mic.open()
    assert calls == []                                    # première ouverture : rien à relire
    mic._stream.active = plugged[0] = False
    with pytest.raises(RuntimeError, match="arrêté"):
        next(mic.frames())
    with audio._playing(), pytest.raises(RuntimeError, match="Insufficient"):
        mic.open()                                        # il parle : on ne coupe pas sa voix
    assert "term" not in calls
    mic.open()
    assert calls == ["close", "close", "term", "init"] and mic._stream.active      # micro et HDMI fermés avant
    assert audio._keep_alives == [keep] and keep._stream is not None and out._seen != audio._generation
    mic.close()
    mic.open()
    assert calls.count("term") == 1


def _speaking_voice(sv, fake_ollama, texts, verifier):
    fake_ollama.handler = lambda *a: {"content": "Une très longue réponse qui va durer. " * 3}
    out = FakeOutput(duration=1.0)
    out.volume = 1.0
    vs, tts = make_voice(sv, texts, out)
    feed(vs, speech(900) + silence(900))
    end = time.time() + 3
    while not vs.speaker.speaking and time.time() < end:
        time.sleep(0.01)
    assert vs.speaker.speaking
    vs.verifier = verifier
    return vs, out


def test_other_voice_does_not_duck_nor_stop(sv, fake_ollama):
    """Une autre voix (télé, quelqu'un d'autre) ou un bruit : il ne baisse pas le volume et continue."""
    vs, out = _speaking_voice(sv, fake_ollama, ["Firmin, raconte-moi tout", "bonsoir à tous"], OwnerVerifier(False))
    feed(vs, speech(1500, amp=0.5))
    assert out.volume == 1.0 and out.interrupted == 0
    feed(vs, silence(600))
    time.sleep(0.2)
    assert out.interrupted == 0
    assert not any(e.get("action") in ("duck", "barge_in") for e in sv.events.recent)


def test_without_voiceprint_no_duck_but_firmin_word_interrupts(sv, fake_ollama):
    """Sans empreinte vocale : aucun bruit ne baisse le volume, mais « Firmin, stop » l'interrompt."""
    vs, out = _speaking_voice(sv, fake_ollama, ["Firmin, raconte-moi tout", "il fait beau dehors"], None)
    feed(vs, speech(1500, amp=0.5) + silence(600))
    time.sleep(0.2)
    assert out.volume == 1.0 and out.interrupted == 0
    vs.stt.texts.append("Firmin, quelle heure est-il ?")
    feed(vs, speech(800, amp=0.5) + silence(600))
    end = time.time() + 2
    while not any(e.get("action") == "barge_in" for e in sv.events.recent) and time.time() < end:
        time.sleep(0.01)
    assert any(e.get("action") == "barge_in" for e in sv.events.recent)
    assert wait_idle(vs) and len(fake_ollama.calls) == 2           # il a répondu à « quelle heure est-il ? »


def test_own_voice_is_not_taken_as_a_command(sv, fake_ollama):
    """Il s'entend lui-même dans le micro juste après avoir parlé : ce texte est ignoré."""
    vs, tts = make_voice(sv, [])
    vs.speaker.recent.append((time.monotonic(), "Il fait 4 degrés à Cluny avec un ciel couvert."))
    vs.trigger_listen()
    vs.stt.texts.append("il fait 4 degrés à Cluny avec un ciel")
    feed(vs, speech(900) + silence(900))
    assert wait_idle(vs)
    assert fake_ollama.calls == [] and tts.spoken == []
    assert not vs.is_echo("quelle est la météo à Cluny")


def test_just_firmin_wakes_up(sv, fake_ollama):
    vs, tts = make_voice(sv, ["Firmin, quelle heure est-il ?"])
    feed(vs, speech(900) + silence(900))
    assert wait_idle(vs)
    assert tts.spoken


def test_wake_mode_only_firmin_interrupts_even_the_owner(sv, fake_ollama):
    """Mode par défaut : pendant qu'il parle, même VOTRE voix ne l'arrête pas, sauf si vous dites « Firmin »."""
    vs, out = _speaking_voice(sv, fake_ollama, ["Firmin, raconte-moi tout", "c'est intéressant ce que tu dis"],
                              OwnerVerifier(True))
    feed(vs, speech(1500, amp=0.5) + silence(600))
    time.sleep(0.2)
    assert out.volume == 1.0 and out.interrupted == 0
    assert not any(e.get("action") in ("duck", "barge_in") for e in sv.events.recent)
    vs.stt.texts.append("Firmin, stop")
    feed(vs, speech(800, amp=0.5) + silence(600))
    end = time.time() + 2
    while not any(e.get("action") == "barge_in" for e in sv.events.recent) and time.time() < end:
        time.sleep(0.01)
    assert any(e.get("action") == "barge_in" for e in sv.events.recent)


def test_voiceprint_tolerant_and_learns(tmp_path):
    """Plusieurs empreintes (près, loin) : ressembler à l'une suffit ; l'empreinte s'enrichit à l'usage."""
    from firmin.voice.speaker_id import SpeakerVerifier
    rng = np.random.default_rng(1)
    near, far, other = (v / np.linalg.norm(v) for v in rng.normal(size=(3, 192)))
    mix = (near + 0.9 * far)
    mix /= np.linalg.norm(mix)
    table = {}

    class V(SpeakerVerifier):
        def embed(self, audio):
            return table[float(audio[0])]
    v = V(tmp_path, threshold=0.25)
    clips = [np.full(16000, k, np.float32) for k in (1.0, 2.0)]
    table.update({1.0: near, 2.0: far, 3.0: other, 4.0: (far + 0.6 * other) / np.linalg.norm(far + 0.6 * other)})
    v.enroll(clips)
    assert v.is_owner(np.full(16000, 2.0, np.float32))[0]          # voix de loin reconnue
    assert not v.is_owner(np.full(16000, 3.0, np.float32))[0]      # autre personne refusée
    n = len(v.samples)
    v.adapt(np.full(16000, 4.0, np.float32))                          # nouvelle variante de SA voix
    assert len(v.samples) == n + 1
    v2 = V(tmp_path, threshold=0.25)                                  # rechargée depuis le disque
    assert v2.samples.shape == v.samples.shape


def test_wake_word_split_from_command_is_recovered(sv, fake_ollama):
    """Bug réel : « Firmin » [pause] « comment tu vas ? » → « Hamsul. » puis « Comment tu vas ? » : ignoré."""
    vs, tts = make_voice(sv, ["Hamsul.", "Comment tu vas ?", "Firmin, comment tu vas ?"])
    feed(vs, speech(400) + silence(1000))
    feed(vs, speech(900) + silence(1000))
    assert wait_idle(vs)
    assert tts.spoken                                                # il a répondu
    assert "comment tu vas" in fake_ollama.calls[-1]["messages"][-1]["content"].lower()


def test_passive_waits_longer_for_end_of_sentence(sv):
    vs, _ = make_voice(sv, [])
    assert vs.segmenter.silence_frames == 900 // 30
    vs.trigger_listen()
    assert vs.segmenter.silence_frames == sv.settings.get("voice.silence_ms") // 30


def test_just_firmin_answers_oui_monsieur_instantly(sv):
    """« Firmin » seul : « Oui, Monsieur ? » pré-synthétisé, joué tout de suite, puis il écoute."""
    out = FakeOutput()
    played = []
    orig = out.play
    out.play = lambda a, r, stop: (played.append(a.size), orig(a, r, stop))[1]
    vs, tts = make_voice(sv, ["Firmin."], out)
    vs._ack_audio = (np.ones(800, np.float32) * 0.1, 16000)
    feed(vs, speech(500) + silence(1000))
    assert played == [800] and vs.mode == vs.ACTIVE and tts.spoken == []


def test_does_not_answer_its_own_oui_monsieur(sv, fake_ollama):
    """Bug réel : après « Oui, Monsieur ? », il entendait sa propre phrase et y répondait."""
    vs, tts = make_voice(sv, ["Firmin.", "Oui, Monsieur ?"])
    vs._ack_audio = (np.ones(16000, np.float32) * 0.1, 16000)       # 1 s de « Oui, Monsieur ? »
    feed(vs, speech(500) + silence(1000))
    feed(vs, speech(900) + silence(900))                             # son écho resté dans la file du micro
    assert wait_idle(vs)
    assert fake_ollama.calls == [] and vs.mode == vs.ACTIVE
    assert vs.is_echo("Oui, Monsieur ?")


def test_wake_word_after_another_sentence():
    from firmin.voice.wakeword import TextWakeWord
    w = TextWakeWord("firmin")
    assert w.match("Comme de par hasard. Firmin.") == (True, "")
    assert w.match("Elle est pas là. Firmin, ouvre la calculatrice.") == (True, "ouvre la calculatrice.")
    assert w.match("j'ai parlé de firmin à Paul")[0] is False


class FakeKWS:
    ready = True
    threshold = 0.3

    def __init__(self, hit, end_s=0.4, score=None):
        self.hit, self.end_s = hit, end_s
        self.score = score if score is not None else (0.1 if hit else 0.9)

    def search(self, audio):
        return self.hit, self.score, self.end_s


def test_personal_wake_word_alone_says_oui_monsieur_without_whisper(sv, fake_ollama):
    """« Firmin » chuchoté que Whisper transcrit « Hamsul » : le détecteur au son le reconnaît quand même."""
    out = FakeOutput()
    played = []
    orig = out.play
    out.play = lambda a, r, stop: (played.append(a.size), orig(a, r, stop))[1]
    vs, tts = make_voice(sv, ["Hamsul."], out)
    vs._ack_audio = (np.ones(800, np.float32) * 0.1, 16000)
    vs.kws = FakeKWS(True, end_s=0.45)
    feed(vs, speech(400) + silence(1000))
    assert played == [800] and vs.mode == vs.ACTIVE and vs.stt.texts == ["Hamsul."]   # Whisper pas appelé


def test_personal_wake_word_with_command(sv, fake_ollama):
    vs, tts = make_voice(sv, ["quelle heure est-il ?"])
    vs.kws = FakeKWS(True, end_s=0.3)
    feed(vs, speech(1500) + silence(1000))
    assert wait_idle(vs) and tts.spoken
    assert "quelle heure" in fake_ollama.calls[-1]["messages"][-1]["content"]


def test_kws_dtw_tolerates_volume_and_speed():
    from firmin.voice import kws
    rng = np.random.default_rng(3)
    base = rng.normal(size=(60, 24)).astype(np.float32)

    def stretch(f, r):
        idx = np.clip((np.arange(int(len(f) * r)) / r).astype(int), 0, len(f) - 1)
        return f[idx]
    noise = rng.normal(size=(120, 24)).astype(np.float32)
    x = np.concatenate([noise[:50], stretch(base, 1.4), noise[50:]])
    score, end = kws.subsequence_dtw(base, x)
    other, _ = kws.subsequence_dtw(base, noise)
    assert score < 0.05 < other and abs(end - (50 + 84 - 1)) <= 2
    a = (np.sin(np.linspace(0, 400, 16000)) * 0.5).astype(np.float32)
    assert np.allclose(kws.features(a), kws.features(a * 0.05), atol=1e-2)    # volume sans effet


def _kws_word(f0, dur=0.5, amp=0.3, sr=16000):
    t = np.arange(int(sr * dur)) / sr
    ph = 2 * np.pi * np.cumsum(f0 * (1 + 0.5 * t / dur)) / sr
    return (amp * (np.sin(ph) + 0.3 * np.sin(3 * ph)) * np.hanning(t.size)).astype(np.float32)


def test_kws_reload_from_disk_ignores_threshold_key(tmp_path):
    """Régression : la clé « threshold » était chargée comme un modèle → plantage à chaque essai en direct."""
    from firmin.voice import kws
    rng = np.random.default_rng(1)
    z = np.zeros(3000, np.float32)
    clips = [np.concatenate([z, _kws_word(180 * (1 + 0.03 * rng.standard_normal())), z]) for _ in range(6)]
    kws.PersonalWakeWord(tmp_path).enroll(clips)
    w = kws.PersonalWakeWord(tmp_path, 1.2)               # rechargé depuis le fichier, comme au démarrage
    assert w.ready and all(t.ndim == 2 for t in w.templates)
    noise = (0.002 * rng.standard_normal(16000)).astype(np.float32)
    hit, score, end_s = w.search(np.concatenate([noise, _kws_word(182), noise]))
    assert hit and 1.0 < end_s < 1.7
    hit, _, _ = w.search((0.2 * rng.standard_normal(16000 * 2)).astype(np.float32))
    assert not hit


def test_kws_drops_overlong_takes(tmp_path):
    from firmin.voice import kws
    rng = np.random.default_rng(2)
    feats = [kws.features(_kws_word(180 * (1 + 0.03 * rng.standard_normal()))) for _ in range(6)]
    long = kws.features(np.concatenate([_kws_word(180), (0.1 * rng.standard_normal(30000)).astype(np.float32)]))
    w = kws.PersonalWakeWord(tmp_path)
    kept, thr = w._clean(feats + [long], 5.0)
    assert len(kept) == 6 and thr < 5.0


def test_weak_kws_hit_on_any_sentence_needs_whisper(sv, fake_ollama):
    """Régression : il se réveillait dès qu'on parlait. Score moyen sur une phrase : Whisper doit entendre Firmin."""
    vs, tts = make_voice(sv, ["mais pourquoi il marche pas ?"])
    vs.kws = FakeKWS(True, end_s=0.3, score=0.28)
    feed(vs, speech(1500) + silence(1000))
    time.sleep(0.3)
    assert not tts.spoken and vs.mode == vs.PASSIVE and not fake_ollama.calls


def test_weak_kws_hit_confirmed_by_whisper(sv, fake_ollama):
    vs, tts = make_voice(sv, ["Firmin, quelle heure est-il ?"])
    vs.kws = FakeKWS(True, end_s=0.3, score=0.28)
    feed(vs, speech(1500) + silence(1000))
    assert wait_idle(vs) and tts.spoken


def test_numbers_and_units_spoken_in_french():
    from firmin.voice.text import clean_for_speech, number_fr
    assert clean_for_speech("À Cluny, il fait -3 degrés, ressenti 1, vent à 12 km/h, 40 % de pluie.") == \
        "À Cluny, il fait moins trois degrés, ressenti un, vent à douze kilomètres-heure, quarante pour cent de pluie."
    assert clean_for_speech("Il est 14h05, le 1er décembre 2026 (jeudi).") == \
        "Il est quatorze heures cinq, le premier décembre deux mille vingt-six, jeudi."
    assert clean_for_speech("21,5 °C") == "vingt-et-un virgule cinq degrés"
    assert [number_fr(n) for n in (71, 80, 91, 200, 1001)] == \
        ["soixante-et-onze", "quatre-vingts", "quatre-vingt-onze", "deux cents", "mille un"]


def test_spoken_sentences_emitted_for_screen_subtitles(sv):
    seen = []
    sv.events.subscribe(lambda e: seen.append(e) if e["type"] == "say" else None)
    vs, tts = make_voice(sv, [])
    vs.speaker.say("Il fait 4 °C.")
    assert any(e["text"] == "Il fait quatre degrés." for e in seen)


def test_slow_answer_gets_instant_filler(sv, fake_ollama):
    """La réponse tarde (modèle lent) : « Tout de suite, Monsieur. » part tout de suite, la réponse suit."""
    out = FakeOutput()
    played = []
    orig = out.play
    out.play = lambda a, r, stop: (played.append(a.size), orig(a, r, stop))[1]
    vs, tts = make_voice(sv, [], out)
    vs.cfg["filler_after_s"] = 0.2
    vs._fillers = [("Tout de suite, Monsieur.", np.ones(321, np.float32) * 0.1, 16000)]
    orig_respond = sv.assistant.respond

    def slow(*a, **k):
        time.sleep(0.6)
        return orig_respond(*a, **k)
    sv.assistant.respond = slow
    vs.handle_command("raconte-moi une histoire", wait=True)
    assert played and played[0] == 321 and tts.spoken


def test_fast_answer_has_no_filler(sv, fake_ollama):
    out = FakeOutput()
    played = []
    orig = out.play
    out.play = lambda a, r, stop: (played.append(a.size), orig(a, r, stop))[1]
    vs, tts = make_voice(sv, [], out)
    vs.cfg["filler_after_s"] = 0.5
    vs._fillers = [("Tout de suite, Monsieur.", np.ones(321, np.float32) * 0.1, 16000)]
    vs.handle_command("bonjour", wait=True)
    time.sleep(0.6)
    assert 321 not in played


def test_accidental_wake_dismissed_politely(sv, fake_ollama):
    vs, tts = make_voice(sv, [], FakeOutput())
    vs._set_mode(vs.ACTIVE, 8)
    vs._bare_wake = True
    vs.handle_command("non rien, c'était pas pour toi")
    vs.speaker.wait(3)
    assert tts.spoken[-1] == "Pas de souci, Monsieur. Bonne journée." and vs.mode == vs.PASSIVE
    assert fake_ollama.calls == []
    vs._set_mode(vs.ACTIVE, -0.1)                         # « Firmin » puis plus rien : il prend congé
    vs._bare_wake = True
    vs.process_frame(np.zeros(480, np.float32))
    vs.speaker.wait(3)
    assert vs.mode == vs.PASSIVE and tts.spoken.count("Pas de souci, Monsieur. Bonne journée.") == 2


def test_answer_started_while_firmin_finishes_is_not_lost(sv):
    """« Il est à 19h sur Instagram » commencé pendant sa dernière phrase : traité comme réponse, pas ignoré."""
    vs, _ = make_voice(sv, ["Il est à 19h sur Instagram avec Alex"])
    got = []
    vs.handle_command = lambda text, wait=False: got.append(text)
    vs._set_mode(vs.FOLLOWUP, 12)
    vs.speaker.speaking = True
    feed(vs, speech(600, amp=0.5))                 # il parle encore : capté comme interruption possible
    assert vs._barge is not None
    vs.speaker.speaking = False                    # il a fini, vous continuez votre phrase
    feed(vs, speech(2500, amp=0.5) + silence(300))  # petite pause : la phrase n'est pas coupée
    feed(vs, speech(1500, amp=0.5) + silence(1200))
    end = time.time() + 3
    while not got and time.time() < end:
        time.sleep(0.01)
    assert got == ["Il est à 19h sur Instagram avec Alex"]


def test_talk_over_firmin_without_wake_still_ignored(sv):
    vs, _ = make_voice(sv, ["la télé parle"])
    got = []
    vs.handle_command = lambda text, wait=False: got.append(text)
    vs._set_mode(vs.FOLLOWUP, 12)
    vs.speaker.speaking = True
    feed(vs, speech(900, amp=0.5) + silence(900))   # la phrase se termine pendant qu'il parle
    time.sleep(0.3)
    assert got == []


def test_clear_kws_score_wakes_during_music_without_whisper_confirmation(sv, fake_ollama):
    """Pendant la musique, Whisper rate « Firmin » dans 6 s de chanson : un score net (0,47/0,578) suffit."""
    vs, tts = make_voice(sv, ["quelle heure est-il ?"])
    vs.kws = FakeKWS(True, end_s=0.3, score=0.255)          # seuil 0,3 : 0,85 → 0,255 ; non « fort » (0,21)
    vs.vad.music_mode, vs.vad.music_factor = True, 0.5          # synthétique : la « musique » reste sous la voix
    vs._music_mode = lambda: None                            # garde le mode musique pendant le test
    feed(vs, speech(2500) + silence(1000))
    assert wait_idle(vs) and tts.spoken                     # réveillé et répondu
    vs2, tts2 = make_voice(sv, ["une chanson"])
    vs2.kws = FakeKWS(True, end_s=0.3, score=0.28)           # trop juste : il faut toujours la transcription
    vs2.vad.music_mode, vs2.vad.music_factor = True, 0.5
    vs2._music_mode = lambda: None
    feed(vs2, speech(2500) + silence(1000))
    wait_idle(vs2)
    assert not tts2.spoken and vs2.mode == vs2.PASSIVE       # « une chanson » sans « Firmin » : ignorée


def test_couple_la_musique_means_stop():
    from firmin.core.slang import normalize
    assert normalize("Couple la musique.") == "stop la musique."


def test_whisper_leaves_a_saturated_gpu_and_uses_beam_search_there():
    import time
    from firmin.voice.stt import WhisperSTT
    stt = WhisperSTT(device="cuda")
    stt.active_device, stt._model, stt.stall_s = "cuda", object(), 0.05
    seen = []
    stt.load = lambda: stt._model
    stt._run = lambda audio, hint: (seen.append(stt.active_device), time.sleep(0.1), "bonjour")[2]
    assert stt.transcribe(np.zeros(160, np.float32)) == "bonjour"
    assert stt.active_device == "cuda"                      # 1re fois : chargement de CUDA, pas une saturation
    stt._loaded_at = time.monotonic()                       # démarrage (voix + modèle se chargent) : on reste
    stt.transcribe(np.zeros(160, np.float32))
    stt.transcribe(np.zeros(160, np.float32))
    assert stt.active_device == "cuda"
    stt._loaded_at = 0.0
    assert stt.transcribe(np.zeros(160, np.float32)) == "bonjour"
    assert stt.active_device == "cuda"                      # une seule lenteur : passagère
    assert stt.transcribe(np.zeros(160, np.float32)) == "bonjour"
    assert stt.device == "cpu" and stt._model is None and stt.active_device == ""


def test_whisper_goes_back_to_the_gpu_when_there_is_room(monkeypatch):
    import time
    from firmin.voice import stt as mod
    stt = mod.WhisperSTT()
    stt.device, stt._cpu_since, stt.gpu_retry_s = "cpu", time.monotonic() - 1, 0.5
    loads = []
    stt.load = lambda: loads.append(stt.device)
    stt._run = lambda audio, hint: "ok"
    monkeypatch.setattr(mod, "_cuda_available", lambda: True)
    monkeypatch.setattr(mod, "_free_vram_mib", lambda: 900)
    stt.transcribe(np.zeros(160, np.float32))
    assert loads == ["auto"] and stt._cpu_since == 0.0


def test_music_caps_command_length(sv, fake_ollama):
    vs, _ = make_voice(sv, ["x"])
    vs.sv.events.persistent = {"music": {"kind": "nowplaying"}}
    vs.mode = vs.ACTIVE
    vs._music_mode()
    assert vs.segmenter.max_frames == int(10 * 1000 / 30)
    vs.sv.events.persistent = {}
    vs._music_mode()
    assert vs.segmenter.max_frames == vs._max_frames


def test_song_lyrics_ignored_during_follow_up_window(sv):
    """pendant la musique, l'écoute après une réponse prenait les paroles pour des demandes."""
    vs, _ = make_voice(sv, [])
    sv.events.persistent["music"] = {"title": "Song"}
    a = np.zeros(16000, np.float32)
    assert vs._song_not_you(a, "Oh baby I don't know what you want from me")       # anglais
    assert vs._song_not_you(a, "la la la la la la la la")                          # refrain
    vs.verifier = OwnerVerifier(False)
    vs._owner_known = lambda: True
    assert vs._song_not_you(a, "mets la météo")                                    # pas sa voix
    vs.verifier = OwnerVerifier(True)
    assert not vs._song_not_you(a, "mets la météo")                                # sa voix, en français
    sv.events.persistent.pop("music")
    assert not vs._song_not_you(a, "Oh baby I don't know what you want")           # sans musique : rien filtré


def test_answer_to_his_question_is_always_taken_even_with_music_and_unknown_voice(sv, fake_ollama):
    """après « Voulez-vous … ? », la réponse (« oui » ou une longue phrase) est toujours comprise."""
    replies = iter(["Je peux vous proposer une tenue. Voulez-vous une tenue adaptée ?", "Très bien, la voici.",
                    "Voulez-vous que je note autre chose ?", "C'est noté."])
    fake_ollama.handler = lambda *a: {"content": next(replies)}
    long_answer = "oui note que la réunion avec Camille est déplacée à jeudi quatorze heures"
    vs, tts = make_voice(sv, ["Firmin, aide-moi pour demain", "oui", "Firmin, autre chose", long_answer])
    vs.verifier = OwnerVerifier(False)                       # l'empreinte se trompe sur une réponse courte
    vs._owner_known = lambda: True
    sv.events.persistent["music"] = {"title": "Song"}        # et la musique joue
    feed(vs, speech(900) + silence(900))
    assert wait_idle(vs) and vs.mode == vs.FOLLOWUP
    assert vs.deadline - time.monotonic() > 8.5              # 10 s après la fin réelle de sa voix
    assert vs.segmenter.silence_frames * vs.segmenter.frame_ms >= 1000
    feed(vs, silence(600) + speech(300) + silence(1100))     # « oui », très court
    assert wait_idle(vs)
    assert "Très bien, la voici." in tts.spoken
    vs.verifier = OwnerVerifier(True)                        # nouvelle demande (hors question) : sa voix
    feed(vs, silence(600) + speech(900) + silence(900))
    assert wait_idle(vs) and vs.mode == vs.FOLLOWUP
    vs.verifier = OwnerVerifier(False)
    feed(vs, silence(600) + speech(3000) + silence(1100))    # réponse libre et longue
    assert wait_idle(vs)
    assert tts.spoken[-1] == "C'est noté."
    sv.events.persistent.pop("music")


def test_answer_spoken_over_the_end_of_his_question_is_kept(sv):
    """« – Voulez-vous une tenue adaptée ? – Oui. » était jeté comme écho de sa propre voix."""
    vs, _ = make_voice(sv, [])
    vs.speaker.recent.append((time.monotonic(), "À Cluny, il fait 4 degrés. Voulez-vous une tenue adaptée ?"))
    assert vs._asked()
    assert vs._strip_echo("– Voulez-vous une tenue adaptée ? – Oui.") == "Oui"
    assert vs._strip_echo("Voulez-vous une tenue adaptée ?") == ""
    got = []
    vs.handle_command = got.append
    vs.stt = FakeSTT(["– Voulez-vous une tenue adaptée ? – Oui."])
    vs._resolve_barge(np.zeros(8000, np.float32), False, "unknown", False)
    assert got == ["Oui"]


def test_his_own_weather_phrase_is_not_taken_for_an_answer(sv):
    """« 5 degrés à jussi » (sa voix mal transcrite) partait comme réponse et effaçait l'offre."""
    vs, _ = make_voice(sv, [])
    vs.speaker.recent.append((time.monotonic(), "5 degrés à Cluny, partiellement nuageux. Entre 3 et 9 aujourd'hui. "
                                                "Voulez-vous une tenue adaptée ?"))
    got = []
    vs.handle_command = got.append
    for heard in ["5 degrés à jussi.", "3 et 9 aujourd'hui.", "Partiellement nuageux."]:
        vs.stt = FakeSTT([heard])
        vs._resolve_barge(np.zeros(8000, np.float32), False, "unknown", False)
    assert got == []
    vs.stt = FakeSTT(["– Voulez-vous une tenue adaptée ? – Oui."])
    vs._resolve_barge(np.zeros(8000, np.float32), False, "unknown", False)
    assert got == ["Oui"]


def test_music_heard_by_the_mic_turns_music_mode_on(sv, fake_ollama):
    """musique lancée hors de Firmin (téléphone, Echo ; Spotify bloqué) : il ne savait pas qu'elle jouait,
    écoutait les chansons sans fin et n'entendait plus « Firmin »."""
    vs, _ = make_voice(sv, [])
    loud = vs.vad.base_threshold * 3
    for _ in range(int(20 * vs.rate / 480)):
        vs._listen_for_music(loud)
    vs._music_mode()
    assert vs.vad.music_mode and vs.segmenter.max_frames == int(6 * 1000 / 30)
    for _ in range(int(20 * vs.rate / 480)):
        vs._listen_for_music(0.0)
    vs._music_mode()
    assert not vs.vad.music_mode and vs.segmenter.max_frames == vs._max_frames


def test_wake_word_keeps_whole_command_after_hyphen():
    from firmin.voice.wakeword import TextWakeWord
    w = TextWakeWord("firmin")
    assert w.match("Dis-moi Firmin, quelle heure est-il ?") == (True, "quelle heure est-il ?")
    assert w.match("Firmin, éteins l'écran.") == (True, "éteins l'écran.")
