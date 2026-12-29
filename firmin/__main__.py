"""Ligne de commande Firmin.

  firmin                      démarre Firmin (interface + voix + missions)
  firmin serve [--no-voice]   idem, options
  firmin audit                audit matériel + recommandations de modèles
  firmin doctor               diagnostic complet des composants
  firmin models status|install [noms…] [--yes]
  firmin voice devices|download|say "texte"|mic-test|calibrate
  firmin chat                 conversation dans le terminal
  firmin mission "objectif"   crée une mission autonome
  firmin satellite add salon  autorise un satellite (micro + enceinte d'une autre pièce)
  firmin satellite run --server ws://IP:8765 --token JETON --name salon
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import re
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__
from .config import load_settings
from .logs import setup_logging

log = logging.getLogger("firmin")


def _services(args):
    from .core.services import Services
    settings = load_settings(Path(args.home) if args.home else None)
    setup_logging(settings.logs_dir, "DEBUG" if args.verbose else "INFO")
    return Services(settings)


def _ok(flag: bool) -> str:
    return "✓" if flag else "✗"


def _port_in_use(host: str, port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.settimeout(0.5)
        return sk.connect_ex(("127.0.0.1" if host in ("0.0.0.0", "") else host, port)) == 0


def cmd_serve(args) -> int:
    settings = load_settings(Path(args.home) if args.home else None)
    host, port = settings.get("server.host"), int(args.port or settings.get("server.port"))
    if _port_in_use(host, port):
        # Deux Firmin en même temps = deux micros ouverts, deux Whisper sur la carte graphique : tout ralentit.
        print(f"Firmin tourne déjà (http://127.0.0.1:{port}/). Fermez l'autre fenêtre avant d'en relancer un.")
        return 1
    if sys.platform == "win32":            # sa voix ne bégaie pas quand le PC est chargé (recherches, jeux)
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        if not k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x8000):      # au-dessus de la normale
            log.warning("Priorité de Firmin inchangée")
    sv = _services(args)
    if sv.settings.get("missions.autostart_worker", True):
        sv.missions.start_worker()
    if sv.settings.get("voice.enabled", True) and not args.no_voice:
        try:
            from .voice.pipeline import build_voice
            sv.voice = build_voice(sv)
            sv.voice.start()
            log.info("Voix activée (mot d'activation : « %s »)", sv.settings.get("voice.wake_word"))
        except ImportError as e:
            log.warning("Voix désactivée : dépendance manquante (%s). Installez : pip install -e .[voice]", e)
        except Exception as e:
            log.error("Voix désactivée : %s", e)
    try:                                   # clé des annonces (scripts, applis locales…) : prête dès le démarrage
        sv.notifier.key()
    except Exception as e:
        log.warning("Clé d'annonce impossible à créer : %s", e)
    if not sv.ollama.is_available() and not sv.ollama.ensure_running():
        log.warning("Ollama n'est pas joignable sur %s : lancez Ollama puis `firmin models install`.",
                    sv.settings.get("llm.ollama_url"))
    import uvicorn
    from .server.app import create_app
    app = create_app(sv)
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}/"
    if sv.settings.get("server.open_browser", True) and not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    if sv.settings.get("ui.hud", False) and sys.platform == "win32":
        def _hud():
            from .ui.hud import launch, wait_server
            # n'ouvre l'écran qu'une fois le serveur prêt (sinon page « 127.0.0.1 n'autorise pas la connexion »)
            if not wait_server(url + "api/health", 120):
                log.warning("Écran Firmin : serveur pas prêt après 2 min, écran non ouvert")
                return
            try:
                log.info(launch(url + "hud", sv.settings.home, sv.settings.get("ui.hud_screen", ""),
                                sv.settings.get("ui.hud_browser", "")))
            except Exception as e:
                log.warning("Écran Firmin impossible à ouvrir : %s", e)
            spec = str(sv.settings.get("ui.hud_screen", "") or "")
            if spec:        # écran débranché puis rebranché : l'écran Firmin y retourne tout seul
                from .ui.hud import follow_screen
                if sv.settings.get("ui.hud_exclusive", True):   # l'écran de Firmin n'accueille que Firmin
                    from .ui.hud import guard_screen
                    threading.Thread(target=guard_screen, args=(spec,), daemon=True,
                                     name="firmin-hud-exclusive").start()
                follow_screen(spec, str(sv.settings.get("ui.hud_when_missing", "minimize")))
        threading.Thread(target=_hud, daemon=True, name="firmin-hud").start()
    keep = None
    spec_hdmi = str(sv.settings.get("ui.hud_audio_keepalive", "") or "")
    if spec_hdmi and sys.platform == "win32":
        try:                               # son de l'écran de Firmin : plus de coupure d'écran à chaque aperçu vidéo
            from .voice.audio import HdmiKeepAlive
            keep = HdmiKeepAlive(spec_hdmi)
            name = keep.start()
            if name:
                log.info("Sortie son de l'écran Firmin maintenue ouverte (%s) : plus de coupure HDMI", name)
        except Exception as e:
            log.info("Maintien de la sortie HDMI impossible : %s", e)
    awake = None
    if sv.settings.get("ui.keep_screen_awake", True):
        from .ui.awake import KeepAwake
        awake = KeepAwake()
        awake.start()
    playing = None
    if sv.settings.get("ui.cards", True) and sv.settings.get("ui.now_playing", True):
        from .core.nowplaying import NowPlaying   # musique en cours : fenêtre qui reste tant qu'elle joue
        playing = NowPlaying(sv)
        playing.start()
    duck = None
    if sv.settings.get("voice.music_duck", True):
        from .core.musicduck import MusicDuck     # musique baissée dès « Firmin », remise après la réponse
        duck = MusicDuck(sv, float(sv.settings.get("voice.music_duck_level", 0.15)))
        duck.start()
    log.info("Firmin %s prêt : %s", __version__, url)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning", log_config=None)  # garde nos journaux
    finally:
        if awake is not None:
            awake.stop()
        if playing is not None:
            playing.stop()
        if duck is not None:
            duck.stop()
        sv.close()
    return 0


def cmd_hud(args) -> int:
    from .ui.hud import launch, list_screens, pick_screen
    settings = load_settings(Path(args.home) if args.home else None)
    screens = list_screens()
    spec = args.screen if args.screen is not None else settings.get("ui.hud_screen", "")
    if args.list:
        chosen = pick_screen(screens, spec)
        for s in screens:
            print(("→ " if chosen is s else "  ") + s.label())
        if not screens:
            print("Aucun écran détecté (Windows uniquement).")
        return 0
    port = settings.get("server.port", 8765)
    print(launch(f"http://127.0.0.1:{port}/hud", settings.home, spec, settings.get("ui.hud_browser", ""),
                 use_app=bool(settings.get("ui.hud_in_app", True))))
    return 0


def cmd_audit(args) -> int:
    from .llm.hardware import audit_hardware
    from .llm.models import preflight, recommend
    from .llm.ollama_client import OllamaClient
    settings = load_settings(Path(args.home) if args.home else None)
    hw = audit_hardware(settings.home)
    rec = recommend(hw)
    client = OllamaClient(settings.get("llm.ollama_url"))
    version = client.version()
    installed = [m["name"] for m in client.list_models()] if version else []
    report = {"hardware": hw, "ollama": {"version": version, "installed": installed},
              "recommendation": rec.__dict__, "download_gb": rec.download_gb(), "preflight": preflight(rec, hw)}
    out = settings.home / "audit.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(f"\n=== Audit Firmin ({time.strftime('%d/%m/%Y %H:%M')}) ===")
    print(f"Système      : {hw['os']} · Python {hw['python']}")
    print(f"CPU          : {hw['cpu']} · {hw.get('cpu_cores_physical')} cœurs / {hw['cpu_cores_logical']} threads")
    print(f"RAM          : {hw.get('ram_gb')} Go (libre {hw.get('ram_free_gb')} Go)")
    print(f"Disque libre : {hw.get('disk_free_gb')} Go")
    for g in hw["gpus"] or [{"name": "aucun GPU détecté", "vram_gb": 0}]:
        print(f"GPU          : {g['name']} · {g.get('vram_gb')} Go VRAM{' (approx.)' if g.get('approximate') else ''}")
    print(f"Ollama       : {_ok(bool(version))} {version or 'non joignable'} · installés : {', '.join(installed) or 'aucun'}")
    audio = hw.get("audio", {})
    if audio.get("available"):
        print("Audio        :")
        for d in audio["devices"]:
            kind = ("micro " if d["inputs"] else "") + ("sortie" if d["outputs"] else "")
            print(f"   [{d['index']:>2}] {d['name']} ({kind.strip()})")
    else:
        print(f"Audio        : ✗ {audio.get('error')}")
    print(f"\nRecommandation ({rec.tier}) : {rec.rationale}")
    print(f"  chat={rec.chat} · voix={rec.fast} · missions={rec.mission} · embeddings={rec.embed}")
    print(f"  Téléchargement total ≈ {rec.download_gb()} Go")
    for p in report["preflight"]:
        print(f"  ⚠ {p}")
    print(f"\nRapport complet : {out}")
    return 0


def cmd_doctor(args) -> int:
    settings = load_settings(Path(args.home) if args.home else None)
    from .llm.ollama_client import OllamaClient
    from .llm.models import ModelManager
    checks: list[tuple[str, bool, str]] = []
    checks.append(("Python ≥ 3.11", sys.version_info >= (3, 11), sys.version.split()[0]))
    for mod, label, extra in [("fastapi", "FastAPI", "core"), ("uvicorn", "Uvicorn", "core"), ("httpx", "httpx", "core"),
                              ("psutil", "psutil", "core"), ("numpy", "numpy", "voice"),
                              ("sounddevice", "sounddevice (audio)", "voice"), ("faster_whisper", "faster-whisper (STT)", "voice"),
                              ("piper_tts", "Piper (TTS)", "voice"),
                              ("pypdf", "pypdf (PDF, optionnel)", "docs"), ("docx", "python-docx (optionnel)", "docs")]:
        found = importlib.util.find_spec(mod) is not None
        checks.append((label, found, "" if found else f"pip install -e .[{extra}]"))
    client = OllamaClient(settings.get("llm.ollama_url"))
    version = client.version()
    checks.append(("Ollama joignable", bool(version), version or f"lancez Ollama ({settings.get('llm.ollama_url')})"))
    if version:
        mm = ModelManager(client, settings)
        for role in ("chat", "fast", "mission", "embed"):
            name = mm.resolve(role)
            checks.append((f"Modèle {role}", mm.is_installed(name), name + ("" if mm.is_installed(name) else " → firmin models install")))
    voice_file = settings.voices_dir / f"{settings.get('voice.tts.piper_voice')}.onnx"
    checks.append(("Voix Piper téléchargée", voice_file.exists(), str(voice_file) if voice_file.exists() else "firmin voice download"))
    try:
        from .llm.hardware import detect_audio
        audio = detect_audio()
        if audio.get("available"):
            from .voice.audio import resolve_device
            for kind, key in (("input", "voice.input_device"), ("output", "voice.output_device")):
                spec = settings.get(key)
                idx = resolve_device(spec, kind) if spec else None
                checks.append((f"Périphérique {kind} « {spec} »", idx is not None or not spec,
                               f"index {idx}" if idx is not None else "introuvable : le défaut Windows sera utilisé"))
        else:
            checks.append(("Audio", False, audio.get("error", "")))
    except Exception as e:
        checks.append(("Audio", False, str(e)))
    width = max(len(c[0]) for c in checks)
    print(f"\n=== Diagnostic Firmin {__version__} ===  (données : {settings.home})")
    for label, ok, detail in checks:
        print(f" {_ok(ok)} {label.ljust(width)}  {detail}")
    critical = [c for c in checks[:5] if not c[1]]
    return 1 if critical else 0


def cmd_models(args) -> int:
    from .llm.models import CATALOG, ModelManager, preflight
    from .llm.ollama_client import OllamaClient
    settings = load_settings(Path(args.home) if args.home else None)
    client = OllamaClient(settings.get("llm.ollama_url"))
    if not client.version():
        print("✗ Ollama n'est pas joignable. Installez-le depuis https://ollama.com puis relancez.")
        return 1
    mm = ModelManager(client, settings)
    st = mm.status()
    if args.action == "status":
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    names = args.names or st["missing"]
    if not names:
        print("✓ Tous les modèles recommandés sont déjà installés.")
        return 0
    size = sum(CATALOG.get(n, 5.0) for n in names)
    print(f"Modèles à télécharger : {', '.join(names)} (≈ {size:.1f} Go)")
    for p in preflight(mm.recommendation(), mm.hardware, names):
        print(f"⚠ {p}")
    if not args.yes and input("Continuer ? [o/N] ").strip().lower() not in {"o", "oui", "y", "yes"}:
        print("Annulé.")
        return 1
    last = {}

    def progress(model, evt):
        if evt.get("total"):
            pct = int(100 * (evt.get("completed") or 0) / evt["total"])
            if last.get(model) != pct:
                last[model] = pct
                print(f"\r{model} : {evt.get('status', '')} {pct} %   ", end="", flush=True)
        elif evt.get("status"):
            print(f"\r{model} : {evt['status']}" + " " * 20, end="", flush=True)
    try:
        done = mm.install(names, progress, force=args.force)
    except RuntimeError as e:
        print(f"\n✗ {e}\n(--force pour passer outre)")
        return 1
    print(f"\n✓ Installés : {', '.join(done) or 'rien de nouveau'}")
    return 0


def cmd_voice(args) -> int:
    settings = load_settings(Path(args.home) if args.home else None)
    setup_logging(settings.logs_dir)
    if args.action == "devices":
        from .llm.hardware import detect_audio
        print(json.dumps(detect_audio(), ensure_ascii=False, indent=2))
    elif args.action == "download":
        if settings.get("voice.tts.engine") == "kokoro":
            from .voice.tts import download_kokoro
            p = download_kokoro(settings.voices_dir / "kokoro")[0].parent
        else:
            from .voice.tts import download_piper_voice
            p = download_piper_voice(settings.get("voice.tts.piper_voice"), settings.voices_dir)
        print(f"✓ Voix installée : {p}")
    elif args.action == "say":
        import threading as th
        from .voice.audio import SpeakerOutput
        from .voice.text import clean_for_speech
        from .voice.tts import build_tts
        tts = build_tts(settings)
        if args.voice and hasattr(tts, "voice_name") and tts.name().startswith("kokoro"):
            tts.voice_name = args.voice
        audio = tts.synthesize(clean_for_speech(args.text or "Bonsoir Monsieur. Tous les systèmes sont opérationnels."))
        spec = args.output or settings.get("voice.output_device") or None
        out = SpeakerOutput(spec)
        out.play(audio, tts.sample_rate, th.Event())
        dev = out.device_index
        try:
            import sounddevice as sd
            dev_name = sd.query_devices(dev, "output")["name"] if dev is not None else \
                f"sortie Windows par défaut ({sd.query_devices(kind='output')['name']})"
        except Exception:
            dev_name = str(dev)
        print(f"✓ Lu avec {tts.name()} ({audio.size / tts.sample_rate:.1f} s) sur : {dev_name}"
              + (f" [index {dev}]" if dev is not None else ""))
        if args.voice and args.save:
            settings.update_user_config({"voice": {"tts": {"kokoro_voice": args.voice}}})
            print(f"✓ Voix enregistrée : kokoro_voice = \"{args.voice}\"")
        if args.output and args.save:
            settings.update_user_config({"voice": {"output_device": args.output}})
            print(f"✓ Sortie enregistrée : output_device = \"{args.output}\" ({settings.user_config_path})")
    elif args.action == "enroll":
        return _enroll(settings)
    elif args.action == "wake-enroll":
        return _wake_enroll(settings)
    elif args.action == "design":
        from .voice import qwen_voice
        if args.pick:
            ref = qwen_voice.pick_candidate(settings.voices_dir, args.pick)
            settings.update_user_config({"voice": {"tts": {"engine": "pocket"}}})
            print(f"✓ Voix n°{args.pick} choisie ({ref}). Firmin l'utilisera au prochain démarrage.")
            return 0
        import shutil as _sh
        free_gb = _sh.disk_usage(settings.home).free / 1e9
        if free_gb < 12:
            print(f"✗ Seulement {free_gb:.0f} Go libres : il en faut ~12 (modèles ~5 Go + marge). Rien n'a été téléchargé.")
            return 1
        print("Création de 3 voix candidates (premier lancement : téléchargement d'environ 5 Go, puis 1 à 2 min)…")
        print("Conseil : arrêtez Firmin pendant ce temps pour libérer la mémoire de la carte graphique.")
        import soundfile as sf  # type: ignore
        import threading as th
        from .voice.audio import SpeakerOutput
        out = SpeakerOutput(settings.get("voice.output_device") or None)
        for path in qwen_voice.design_candidates(settings.voices_dir, settings.get("voice.tts.qwen_device", "cuda:0"),
                                                 style=args.style):
            print(f"▶ Voix {path.stem}  ({path})")
            data, sr = sf.read(str(path), dtype="float32")
            out.play(data, sr, th.Event())
        n0 = qwen_voice.STYLES.get(args.style, qwen_voice.STYLES["majordome"])[0]
        print(f"\nChoisissez avec : firmin voice design --pick {n0}   (ou {n0 + 1}, {n0 + 2}). "
              "Relancez « voice design » pour d'autres voix.")
    elif args.action == "calibrate":
        return _calibrate_echo(settings)
    elif args.action == "mic-test":
        from .voice.audio import MicSource
        from .voice.vad import rms
        src = MicSource(settings.get("voice.input_device") or None, settings.get("voice.sample_rate", 16000))
        src.open()
        print("Parlez pendant 5 secondes… (niveau RMS)")
        t0 = time.time()
        for f in src.frames():
            lvl = rms(f)
            print("\r" + "█" * min(60, int(lvl * 600)) + " " * 60 + f" {lvl:.4f}", end="", flush=True)
            if time.time() - t0 > 5:
                break
        src.close()
        print("\n✓ Flux micro reçu (vérifiez que les barres montent quand vous parlez)")
    return 0


ENROLL_SENTENCES = [
    ("près du micro, voix normale", "Firmin, quel temps fait-il aujourd'hui ?"),
    ("près du micro, voix normale", "Firmin, rappelle-moi d'appeler le garage demain matin à neuf heures."),
    ("près du micro, plus doucement", "Peux-tu me faire un résumé des actualités et ouvrir mes notes de projet ?"),
    ("DE LOIN (2 à 3 mètres), comme d'habitude", "Bonsoir Firmin, mets de la musique calme et baisse un peu le volume."),
    ("DE LOIN, un peu plus fort", "Firmin, quelle heure est-il et qu'est-ce que j'ai de prévu demain ?"),
    ("DE LOIN, voix détendue ou fatiguée", "Firmin, éteins tout, je vais me coucher, bonne nuit."),
]


WAKE_TAKES = ["normalement", "normalement, une 2e fois", "FORT, comme pour l'appeler d'une autre pièce",
              "tout doucement, presque chuchoté", "vite, comme en passant", "lentement, en traînant « Fiiirmin »",
              "comme une question : « Firmin ? »", "DE LOIN (2-3 m), normalement", "DE LOIN, plus fort",
              "avec la voix fatiguée / du matin"]


def _wake_enroll(settings) -> int:
    """Apprend VOTRE façon de dire « Firmin » (10 prises variées) : réveil fiable quel que soit le ton."""
    import numpy as np
    from .voice.audio import MicSource
    from .voice.kws import PersonalWakeWord, trim
    rate = 16000
    print("Réveil personnel : dites juste « Firmin » à chaque prise (2 s), en variant comme indiqué.")
    print("Si Firmin tourne, cliquez d'abord sur son bouton micro (muet).")
    mic = MicSource(settings.get("voice.input_device") or None, rate)
    gain = float(settings.get("voice.mic_gain", 1.0) or 1.0)
    clips = []
    for k, how in enumerate(WAKE_TAKES, 1):
        print(f"\n[{k}/{len(WAKE_TAKES)}] Dites « Firmin » {how}", flush=True)
        for n in ((5, 4, 3, 2, 1) if k == 8 else (2, 1)):
            print(f"   {n}…", flush=True)
            time.sleep(1)
        print("   >>> MAINTENANT", flush=True)
        mic.open()
        frames, end = [], time.monotonic() + 2.0
        for f in mic.frames():
            frames.append(f.copy())
            if time.monotonic() > end:
                break
        mic.close()
        if not frames:
            print("   ✗ aucun son reçu")
            continue
        clip = trim(np.clip(np.concatenate(frames) * gain, -1, 1))
        lvl = float(np.sqrt(np.mean(clip ** 2))) if clip.size else 0.0
        if clip.size < rate * 0.2 or lvl < 0.002:
            print(f"   ✗ trop court ou trop faible (niveau {lvl:.4f}), prise ignorée")
            continue
        print(f"   ✓ {clip.size / rate:.2f} s, niveau {lvl:.3f}")
        clips.append(clip)
    w = PersonalWakeWord(settings.voices_dir)
    thr = w.enroll(clips)
    print(f"\n✓ Réveil personnel appris ({len(clips)} prises, seuil {thr:.3f}). Pris en compte immédiatement.")
    print("Trop de faux réveils : baissez [voice] wake_sensitivity (ex. 0.9) ; pas assez : montez-la (ex. 1.15).")
    return 0


def _enroll(settings) -> int:
    """Enregistre l'empreinte vocale du propriétaire (4 phrases d'environ 5 s)."""
    import numpy as np
    from .voice.audio import MicSource
    from .voice.speaker_id import SpeakerVerifier
    rate = settings.get("voice.sample_rate", 16000)
    v = SpeakerVerifier(settings.voices_dir, settings.get("voice.speaker.threshold", 0.25), rate)
    print("Empreinte vocale : 6 phrases, 3 près du micro puis 3 DE LOIN, pour qu'il vous reconnaisse partout.")
    print("Si Firmin tourne, cliquez d'abord sur son bouton micro (muet) pour qu'il ne réponde pas aux phrases.")
    print("(Premier lancement : téléchargement du modèle de reconnaissance, ~80 Mo.)")
    v._load()
    mic = MicSource(settings.get("voice.input_device") or None, rate)
    clips = []
    for k, (where, sentence) in enumerate(ENROLL_SENTENCES, 1):
        # Pas d'« Appuyez sur Entrée » (inutilisable dans PowerShell ISE) : compte à rebours automatique
        print(f"\n[{k}/{len(ENROLL_SENTENCES)}] {where.upper()} — préparez-vous à lire :\n   « {sentence} »",
              flush=True)
        for n in ((6, 5, 4, 3, 2, 1) if k == 4 else (3, 2, 1)):   # le temps de s'éloigner
            print(f"   {n}…", flush=True)
            time.sleep(1)
        print("   >>> PARLEZ MAINTENANT (5 secondes)", flush=True)
        mic.open()
        frames, end = [], time.monotonic() + 5.0
        for f in mic.frames():
            frames.append(f.copy())
            if time.monotonic() > end:
                break
        mic.close()
        if not frames:
            print("   ✗ aucun son reçu du micro, phrase ignorée")
            continue
        clip = np.concatenate(frames)
        level = float(np.sqrt(np.mean(clip ** 2)))
        print(f"   enregistré ({clip.size / rate:.1f} s, niveau {level:.3f})")
        clips.append(clip)
    v.enroll(clips)
    scores = [v.score(c) for c in clips]
    print(f"\n✓ Empreinte enregistrée ({v.profile_path}). Ressemblance de vos phrases : "
          + ", ".join(f"{x:.2f}" for x in scores) + f" (seuil {v.threshold:.2f}).")
    print("C'est pris en compte tout de suite (même si Firmin tourne). Pensez à réactiver son micro.")
    print("Il continuera d'apprendre votre voix à chaque commande où il est sûr que c'est vous.")
    return 0


def _calibrate_echo(settings) -> int:
    """Mesure le retard enceinte → micro (Bluetooth) et l'efficacité de l'annulation d'écho."""
    import numpy as np
    from .voice.aec import EchoCanceller
    from .voice.audio import MicSource, SpeakerOutput
    rate = settings.get("voice.sample_rate", 16000)
    aec = EchoCanceller(rate, delay_ms=settings.get("voice.aec.delay_ms", 200), track=False,
                        max_delay_ms=settings.get("voice.aec.max_delay_ms", 700))
    out = SpeakerOutput(settings.get("voice.output_device") or None, settings.get("voice.output_preroll_ms", 300),
                        aec.feed_reference, rate)
    mic = MicSource(settings.get("voice.input_device") or None, rate)
    # Signal de test : bruit large bande modulé (≈ 2,5 s), volume modéré
    rng = np.random.default_rng(0)
    n = int(2.5 * 22050)
    env = 0.5 + 0.5 * np.sign(np.sin(np.arange(n) / 22050 * 2 * np.pi * 2.5))
    test = (rng.normal(0, 0.12, n) * env).astype(np.float32)
    print("Calibrage : un souffle de 2,5 s va sortir de l'enceinte. Restez silencieux.")
    mic.open()
    frames, times = [], []
    stop = threading.Event()
    player = threading.Thread(target=out.play, args=(test, 22050, stop), daemon=True)
    started = False
    t_end = None
    for f in mic.frames():
        frames.append(f.copy())
        times.append(mic.frame_time)
        if not started and len(frames) > 10:
            player.start()
            started = True
        if started and not player.is_alive() and t_end is None:
            t_end = time.monotonic() + aec.max_delay + 0.3
        if t_end and time.monotonic() > t_end:
            break
    mic.close()
    rec = np.concatenate(frames)
    delay, conf = aec.estimate_delay(rec, times[0])
    print(f"Retard mesuré : {delay * 1000:.0f} ms (confiance {conf:.0f})")
    if conf < 6:
        print("✗ Écho trop faible ou bruit trop fort : montez le volume de l'enceinte, rapprochez-la, puis relancez.")
        return 1
    aec.delay = delay
    cleaned = np.concatenate([aec.process(f, t) for f, t in zip(frames, times)])
    active = slice(int(len(rec) * 0.4), int(len(rec) * 0.8))
    erle = 10 * np.log10((np.mean(rec[active] ** 2) + 1e-12) / (np.mean(cleaned[active] ** 2) + 1e-12))
    noise = float(np.mean(np.concatenate(frames[:8]) ** 2)) + 1e-12
    enr = 10 * np.log10((np.mean(rec[active] ** 2) + 1e-12) / noise)
    print(f"Niveau de l'enceinte dans le micro : {enr:.1f} dB au-dessus du bruit de fond")
    if enr < 12:
        print("→ Le micro entend à peine l'enceinte : il n'y a presque pas d'écho à retirer, une réduction proche de "
              "0 dB est donc normale et sans conséquence.")
    print(f"Réduction de l'écho : {erle:.1f} dB (au-delà de 15 dB : très bon ; moins de 6 dB avec un écho fort : "
          "voir docs/AUDIO.md)")
    settings.update_user_config({"voice": {"aec": {"delay_ms": round(delay * 1000)}}})
    print(f"✓ Enregistré dans {settings.user_config_path} : voice.aec.delay_ms = {round(delay * 1000)}")
    return 0


def cmd_chat(args) -> int:
    sv = _services(args)
    logging.getLogger().handlers[-1].setLevel(logging.WARNING)
    conv = None
    print("Firmin — conversation texte (Ctrl+C pour quitter, « oui »/« non » pour les confirmations)\n")
    try:
        while True:
            text = input("Vous › ").strip()
            if not text:
                continue
            print("Firmin › ", end="", flush=True)
            res = sv.assistant.respond(text, conv, on_token=lambda t: print(t, end="", flush=True))
            conv = res.conversation_id
            if not res.reply.startswith(("⚠", "Une erreur")) and res.pending_approvals:
                print("\n" + res.reply.split("\n")[-1])
            elif res.error:
                print(res.reply)
            print()
            for s in res.sources[:6]:
                print(f"   ↳ {s.get('title')} — {s.get('url')}")
    except (KeyboardInterrupt, EOFError):
        print("\nÀ bientôt.")
    finally:
        sv.close()
    return 0


def cmd_satellite(args) -> int:
    import secrets
    import socket
    settings = load_settings(Path(args.home) if args.home else None)
    if args.action == "add":
        if not args.name:
            print("Usage : firmin satellite add <nom_de_piece>")
            return 1
        token = secrets.token_urlsafe(24)
        settings.update_user_config({"satellites": {"enabled": True, "tokens": {args.name: token}}})
        try:
            ip = socket.gethostbyname(socket.gethostname())
        except OSError:
            ip = "<ip-du-pc>"
        port = settings.get("server.port")
        print(f"✓ Satellite « {args.name} » autorisé. Jeton : {token}")
        if settings.get("server.host") in ("127.0.0.1", "localhost"):
            print("⚠ Pour accepter des satellites du réseau local, ajoutez dans config.toml :\n"
                  "    [server]\n    host = \"0.0.0.0\"\n  puis autorisez le port dans le pare-feu Windows.")
        print(f"Sur le satellite : firmin satellite run --server ws://{ip}:{port} --token {token} --name {args.name}")
    elif args.action == "list":
        for name in (settings.get("satellites.tokens", {}) or {}):
            print(f"- {name}")
    elif args.action == "remove":
        tokens = dict(settings.get("satellites.tokens", {}) or {})
        if tokens.pop(args.name, None) is None:
            print("Satellite inconnu")
            return 1
        import tomllib
        data = tomllib.loads(settings.user_config_path.read_text(encoding="utf-8"))
        data.setdefault("satellites", {})["tokens"] = tokens
        from .config import dump_toml
        settings.user_config_path.write_text(dump_toml(data), encoding="utf-8")
        print(f"✓ Jeton de « {args.name} » révoqué (redémarrez Firmin).")
    elif args.action == "run":
        setup_logging(settings.logs_dir)
        from .satellite.client import SatelliteClient
        if not (args.server and args.token):
            print("Usage : firmin satellite run --server ws://IP:8765 --token JETON [--name salon]")
            return 1
        SatelliteClient(args.server, args.token, args.name or "satellite",
                        args.input or settings.get("voice.input_device") or None,
                        args.output or settings.get("voice.output_device") or None,
                        aec_delay_ms=settings.get("voice.aec.delay_ms", 200),
                        preroll_ms=settings.get("voice.output_preroll_ms", 300)).run()
    return 0


def cmd_claude(args) -> int:
    """Vérifie que Claude Code est installé et connecté, et liste les projets autorisés."""
    import subprocess
    from .tools.claude_code import find_cli, projects
    settings = load_settings(Path(args.home) if args.home else None)
    cli = find_cli(settings)
    if not cli:
        print("✗ Claude Code introuvable (commande « claude »). Installation : voir docs/CLAUDE_CODE.md")
        return 1
    try:
        ver = subprocess.run([cli, "--version"], capture_output=True, text=True, timeout=30,
                             encoding="utf-8", errors="replace").stdout.strip()
    except Exception as e:
        print(f"✗ {cli} ne démarre pas : {e}")
        return 1
    print(f"✓ Claude Code : {cli} ({ver})")
    for name, path in projects(settings).items():
        print(f"  {'✓' if path.is_dir() else '✗ dossier absent'} projet « {name} » → {path}")
    if args.action == "test":
        print("Test de connexion (une petite requête sur votre abonnement)…")
        r = subprocess.run([cli, "-p", "Réponds uniquement : OK", "--output-format", "json", "--max-turns", "1"],
                           capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
        try:
            data = json.loads(r.stdout)
        except json.JSONDecodeError:
            data = {"is_error": True, "result": (r.stdout + r.stderr).strip()[-300:]}
        if r.returncode == 0 and not data.get("is_error"):
            print(f"✓ Connecté : « {str(data.get('result', '')).strip()[:80]} »")
        else:
            print(f"✗ Échec : {str(data.get('result', ''))[:300]}\n  → lancez « claude » une fois dans un terminal "
                  "et connectez-vous avec votre compte Claude (/login).")
            return 1
    return 0


def cmd_mission(args) -> int:
    sv = _services(args)
    pid = None
    if args.project:
        p = sv.store.get_project_by_name(args.project) or sv.store.create_project(args.project)
        pid = p["id"]
    m = sv.missions.create(args.objective, project_id=pid)
    print(f"Mission #{m['id']} créée.")
    if args.run:
        sv.missions.run_until_idle(200)
        m = sv.missions.get(m["id"])
        print(f"Statut : {m['status']}\n\n{m['result']}")
    else:
        print("Elle sera exécutée par Firmin (firmin serve) ; suivez-la dans l'onglet Missions.")
    sv.close()
    return 0


def cmd_spotify(args) -> int:
    """`firmin spotify setup` : enregistre le Client ID puis relie le compte (navigateur), sans secret (PKCE)."""
    from .tools import spotify
    settings = load_settings(Path(args.home) if args.home else None)
    sp = spotify.get(settings)
    if args.action == "status":
        print(f"Client ID : {'✓' if sp.configured else '✗ (lancez : firmin spotify setup)'}")
        print(f"Compte relié : {_ok(sp.connected)}")
        if sp.connected:
            try:
                devs = sp.devices()
                print("Lecteurs Spotify ouverts : " + (", ".join(d.get("name", "?") for d in devs) or "aucun"))
                cur = sp.current()
                print("En cours : " + (f"{cur['title']} — {cur['artist']}" if cur else "rien"))
            except Exception as e:
                print(f"✗ Spotify ne répond pas : {e}")
                return 1
        return 0
    port = int(settings.get("server.port", 8765))
    if _port_in_use("127.0.0.1", port):
        print(f"Firmin tourne : fermez-le d'abord (Ctrl+C dans sa fenêtre), puis relancez « firmin spotify setup ».")
        return 1
    cid = (args.client_id or "").strip() or input("Client ID de votre appli Spotify (developer.spotify.com) : ").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", cid):
        print("✗ Un Client ID Spotify fait 32 caractères (chiffres et lettres a-f). Rien n'a été modifié.")
        return 1
    settings.update_user_config({"spotify": {"client_id": cid}})
    sp = spotify.Spotify(settings)
    spotify._instance = sp
    print(f"✓ Client ID enregistré. Adresse de retour à déclarer dans l'appli Spotify : {sp.redirect}")

    import http.server
    import urllib.parse
    got: dict = {}

    class _H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not self.path.startswith("/spotify/callback"):
                self.send_response(404); self.end_headers(); return
            got.update({k: v[0] for k, v in q.items()})
            ok_ = "code" in got
            self.send_response(200 if ok_ else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
            msg = "Spotify est relié à Firmin. Vous pouvez fermer cette page." if ok_ else \
                f"Connexion refusée ({got.get('error', 'inconnue')})."
            self.wfile.write(f"<h2>{msg}</h2>".encode("utf-8"))

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port), _H)
    srv.timeout = 1
    url = sp.login_url()
    print("Autorisez Firmin dans la page qui s'ouvre. Si elle ne s'ouvre pas, copiez ce lien dans le navigateur :")
    print(url)
    webbrowser.open(url)
    end = time.time() + 300
    while not got and time.time() < end:
        srv.handle_request()
    srv.server_close()
    if "code" not in got:
        print(f"✗ Pas de réponse de Spotify ({got.get('error', 'délai dépassé')}). Rien n'a été relié.")
        return 1
    try:
        sp.callback(got["code"], got.get("state", ""))
    except Exception as e:
        print(f"✗ Connexion impossible : {e}")
        return 1
    print("✓ Spotify relié. Relancez Firmin (.\\scripts\\start.ps1) puis dites « Firmin, mets Daft Punk ».")
    return 0


def main(argv: list[str] | None = None) -> int:
    import os
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")   # avertissement sans conséquence sous Windows
    # Console Windows en cp1252 : on garde l'affichage même si un symbole (✓, ✗) n'y existe pas
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="firmin", description="Firmin — assistant personnel local")
    ap.add_argument("--home", help="dossier de données (défaut %%LOCALAPPDATA%%\\Firmin)")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve")
    s.add_argument("--no-voice", action="store_true")
    s.add_argument("--no-browser", action="store_true")
    s.add_argument("--port", type=int)
    h = sub.add_parser("hud", help="ouvre l'écran plein cadre animé sur l'écran choisi")
    h.add_argument("--list", action="store_true", help="liste les écrans")
    h.add_argument("--screen", help="identifiant (DISPLAY3) ou numéro d'écran")
    a = sub.add_parser("audit")
    a.add_argument("--json", action="store_true")
    sub.add_parser("doctor")
    m = sub.add_parser("models")
    m.add_argument("action", choices=["status", "install"], nargs="?", default="status")
    m.add_argument("names", nargs="*")
    m.add_argument("--yes", action="store_true")
    m.add_argument("--force", action="store_true")
    v = sub.add_parser("voice")
    v.add_argument("action", choices=["devices", "download", "say", "mic-test", "calibrate", "design", "enroll",
                                      "wake-enroll"])
    v.add_argument("--pick", type=int, help="avec design : numéro de la voix candidate à garder")
    v.add_argument("--style", default="majordome", choices=["majordome", "ia"],
                   help="avec design : majordome (voix 1-3) ou ia (voix 4-6, grave, veloutée, flegme ironique)")
    v.add_argument("text", nargs="?")
    v.add_argument("--output", help="sortie à essayer (nom partiel ou index), ex. --output Realtek")
    v.add_argument("--voice", help="voix Kokoro à essayer : bm_george, bm_lewis, bm_daniel, bm_fable")
    v.add_argument("--save", action="store_true", help="avec say --output/--voice : garder le choix dans config.toml")
    sat = sub.add_parser("satellite")
    sat.add_argument("action", choices=["add", "list", "remove", "run"])
    sat.add_argument("name", nargs="?")
    sat.add_argument("--server")
    sat.add_argument("--token")
    sat.add_argument("--name", dest="name_opt")
    sat.add_argument("--input")
    sat.add_argument("--output")
    sub.add_parser("chat")
    cl = sub.add_parser("claude", help="vérifier Claude Code (délégation du travail de code)")
    cl.add_argument("action", choices=["check", "test"], nargs="?", default="check")
    spo = sub.add_parser("spotify", help="relier Firmin à votre compte Spotify (Premium) pour piloter la musique")
    spo.add_argument("action", choices=["setup", "status"], nargs="?", default="status")
    spo.add_argument("--client-id", help="Client ID de votre appli Spotify (sinon demandé)")
    mi = sub.add_parser("mission")
    mi.add_argument("objective")
    mi.add_argument("--project")
    mi.add_argument("--run", action="store_true", help="exécuter immédiatement dans ce terminal")
    args = ap.parse_args(argv)
    if args.cmd is None:
        args.cmd, args.no_voice, args.no_browser, args.port = "serve", False, False, None
    handler = {"serve": cmd_serve, "hud": cmd_hud, "audit": cmd_audit, "doctor": cmd_doctor, "models": cmd_models, "voice": cmd_voice,
               "chat": cmd_chat, "mission": cmd_mission, "claude": cmd_claude, "satellite": cmd_satellite,
               "spotify": cmd_spotify}[args.cmd]
    if args.cmd == "satellite" and getattr(args, "name_opt", None):
        args.name = args.name_opt
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
