"""Annulation d'écho : retard Bluetooth simulé, réverbération, voix de l'utilisateur par-dessus."""
import numpy as np
import pytest

from firmin.voice.aec import EchoCanceller, ReferenceTimeline, gcc_phat

RATE = 16000
FRAME = 480


def speechlike(n, seed=1, amp=0.2):
    rng = np.random.default_rng(seed)
    t = np.arange(n) / RATE
    return (rng.normal(0, amp, n) * (0.5 + 0.5 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)


def room(ref, delay_s, gain=0.6):
    ir = np.zeros(200)
    ir[0], ir[40], ir[150] = gain, 0.25 * gain / 0.6, -0.1
    echo = np.convolve(ref, ir)[:ref.size]
    d = int(delay_s * RATE)
    mic = np.zeros(ref.size, np.float32)
    mic[d:] = echo[:ref.size - d]
    return mic + np.random.default_rng(9).normal(0, 0.003, ref.size).astype(np.float32)


def run(aec, ref, mic, t0=100.0):
    aec.ref.t0 = t0
    for i in range(0, ref.size, FRAME):
        aec.feed_reference(ref[i:i + FRAME], t0 + i / RATE)
    return np.concatenate([aec.process(mic[i:i + FRAME], t0 + i / RATE) for i in range(0, mic.size - FRAME + 1, FRAME)])


def erle(mic, out, a, b):
    s = slice(int(a * RATE), int(b * RATE))
    return 10 * np.log10(np.mean(mic[s] ** 2) / np.mean(out[s] ** 2))


def test_gcc_phat_finds_delay():
    ref = speechlike(RATE * 2)
    sig = np.concatenate([np.zeros(3200, np.float32), ref])[:ref.size]
    lag, conf = gcc_phat(sig, ref, 8000)
    assert lag == 3200 and conf > 10


@pytest.mark.parametrize("delay", [0.15, 0.23, 0.31])  # latences Bluetooth A2DP typiques
def test_cancels_echo_with_known_delay(delay):
    ref = speechlike(RATE * 4)
    mic = room(ref, delay)
    out = run(EchoCanceller(delay_ms=delay * 1000, track=False), ref, mic)
    assert erle(mic, out, 2.0, 3.9) > 15


def test_tracks_unknown_bluetooth_delay():
    ref = speechlike(RATE * 6)
    mic = room(ref, 0.23)
    aec = EchoCanceller(delay_ms=120)          # mauvaise estimation de départ
    out = run(aec, ref, mic)
    assert abs(aec.delay - 0.23) < 0.003
    assert erle(mic, out, 4.0, 5.9) > 15


def test_never_amplifies_when_delay_is_wrong():
    ref = speechlike(RATE * 3)
    mic = room(ref, 0.4)
    out = run(EchoCanceller(delay_ms=50, track=False), ref, mic)
    assert erle(mic, out, 0.5, 2.9) > -0.5


def test_user_voice_survives_cancellation():
    ref = speechlike(RATE * 5)
    echo = room(ref, 0.2)
    t = np.arange(ref.size) / RATE
    user = (0.15 * np.sin(2 * np.pi * 180 * t) * (t > 3.5)).astype(np.float32)
    aec = EchoCanceller(delay_ms=200, track=False)
    out = run(aec, ref, echo + user)
    before = np.sqrt(np.mean(out[int(2.5 * RATE):int(3.4 * RATE)] ** 2))   # écho seul (résiduel)
    during = np.sqrt(np.mean(out[int(3.7 * RATE):int(4.9 * RATE)] ** 2))   # écho + utilisateur
    assert during > 4 * before


def test_passthrough_when_silent():
    aec = EchoCanceller()
    frame = speechlike(FRAME)
    assert aec.process(frame, 1e6) is frame


def test_reference_timeline_gaps_are_silence():
    tl = ReferenceTimeline(RATE, seconds=2)
    tl.t0 = 0.0
    tl.write(np.ones(1600, np.float32), 0.0)
    tl.write(np.ones(1600, np.float32), 0.5)      # 0,4 s de silence entre les deux
    seg = tl.read(0.0, RATE)
    assert seg[:1600].min() == 1 and seg[1600:8000].max() == 0 and seg[8000:9600].min() == 1
    assert tl.read(10.0, 100).max() == 0           # hors fenêtre
