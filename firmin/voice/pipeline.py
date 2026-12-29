"""Boucle vocale : mot d'activation → écoute → transcription → réponse diffusée → synthèse, avec interruption.

Tous les composants (source audio, STT, TTS, sortie) sont injectables : la logique est testée sans matériel.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import deque
from typing import Callable, Iterable, Protocol

import numpy as np

from .text import SentenceChunker, clean_for_speech
from .kws import trim
from .vad import EnergyVAD, UtteranceSegmenter, rms
from .wakeword import TextWakeWord

log = logging.getLogger(__name__)

STOP_WORDS = re.compile(r"^\s*(stop|arrête|arrete|tais[- ]toi|silence|ça suffit|c'est bon merci)\b", re.I)
# « Firmin » dit par erreur : « rien », « laisse tomber », « c'était pas pour toi »…
DISMISS = re.compile(r"^\s*(non,?\s*)?(rien|laisse tomber|laisse|oublie|c'?est rien|non rien|pas toi|"
                     r"c'?(é|e)tait pas pour toi|je (te )?parlais pas à toi|je parlais pas avec toi|"
                     r"fausse alerte|pas grave|t'inqui[eè]te|non merci|non c'?est bon|c'?est bon)\b", re.I)
EMERGENCY = re.compile(r"arr[êe]t d'urgence|urgence absolue", re.I)
NEW_CONV_AFTER_S = 30 * 60


class Source(Protocol):
    def open(self) -> None: ...
    def frames(self) -> Iterable[np.ndarray]: ...
    def close(self) -> None: ...


class Output(Protocol):
    def play(self, audio: np.ndarray, rate: int, stop: threading.Event) -> bool: ...


class Speaker:
    """Phrases → synthèse → lecture, en deux threads : la phrase suivante est synthétisée PENDANT que la
    précédente est jouée (sinon chaque phrase attend la fin de la précédente + sa propre synthèse).
    Interruptible à tout moment."""

    def __init__(self, tts, output: Output, on_state: Callable[[bool], None]):
        self.tts = tts
        self.output = output
        self.on_state = on_state
        self._q: queue.Queue[str | None] = queue.Queue()
        self._audio: queue.Queue = queue.Queue(maxsize=3)
        self._stop = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._pending = 0              # phrases reçues pas encore jouées
        self._lock = threading.Lock()
        self.speaking = False
        self.last_error = ""
        self.first_audio_at: float | None = None   # instant du 1er son du tour (mesure de latence)
        self.recent: "deque[tuple[float, str]]" = deque(maxlen=30)   # ce qu'il a dit (anti-écho)
        self.on_say: Callable[[str], None] | None = None             # sous-titres de l'écran
        self.on_play: Callable[[str], None] | None = None            # la phrase commence à sortir du haut-parleur
        self._texts: "deque[str]" = deque()                          # texte de chaque son en attente, dans l'ordre
        self._thread = threading.Thread(target=self._run, name="firmin-tts", daemon=True)
        self._player = threading.Thread(target=self._play_loop, name="firmin-speaker", daemon=True)
        self._thread.start()
        self._player.start()

    def say(self, text: str) -> None:
        text = clean_for_speech(text)
        if text:
            self.recent.append((time.monotonic(), text))
            if self.on_say is not None:
                try:
                    self.on_say(text)
                except Exception:
                    pass
            self._stop.clear()
            with self._lock:
                self._pending += 1
                self._idle.clear()
            self._q.put(text)

    def say_audio(self, text: str, audio: np.ndarray, rate: int) -> None:
        """Phrase déjà synthétisée (« Tout de suite, Monsieur. ») : jouée sans attendre la synthèse."""
        self.recent.append((time.monotonic(), text))
        if self.on_say is not None:
            try:
                self.on_say(text)
            except Exception:
                pass
        self._stop.clear()
        with self._lock:
            self._pending += 1
            self._idle.clear()
        self._texts.append(text)
        self._audio.put((audio, rate))

    def _done_one(self) -> None:
        with self._lock:
            self._pending = max(0, self._pending - 1)
            if self._pending == 0:
                if self.speaking:
                    self.speaking = False
                    self.on_state(False)
                self._idle.set()

    def stop(self) -> None:
        self._stop.set()
        for q in (self._q, self._audio):
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
        with self._lock:
            self._pending = 0
        self._texts.clear()
        self._idle.set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._idle.wait(timeout)

    def close(self) -> None:
        self.stop()
        self._q.put(None)

    def _run(self) -> None:
        while True:
            text = self._q.get()
            if text is None:
                self._audio.put(None)
                return
            if self._stop.is_set():
                self._done_one()
                continue
            if self._can_stream():
                # Diffusion : la lecture commence dès le 1er morceau, la synthèse continue en parallèle
                chunks: queue.Queue = queue.Queue()
                self._texts.append(text)
                self._audio.put(("stream", chunks, self.tts.sample_rate))
                try:
                    for c in self.tts.stream(text):
                        if self._stop.is_set():
                            break
                        chunks.put(c)
                except Exception as e:
                    self.last_error = f"Synthèse impossible : {e}"
                    log.error(self.last_error)
                finally:
                    chunks.put(None)
                continue
            try:
                audio = self.tts.synthesize(text)
                rate = self.tts.sample_rate
            except Exception as e:
                self.last_error = f"Synthèse impossible : {e}"
                log.error(self.last_error)
                self._done_one()
                continue
            if self._stop.is_set():
                self._done_one()
                continue
            self._texts.append(text)
            self._audio.put((audio, rate))

    def _can_stream(self) -> bool:
        if not hasattr(self.output, "play_stream") or not hasattr(self.tts, "stream"):
            return False
        return bool(getattr(self.tts, "can_stream", True))

    PREBUFFER_S = 0.35

    def _drain(self, chunks: "queue.Queue", rate: int = 24000):
        """Petite réserve (~0,35 s) avant de commencer : si le processeur est momentanément occupé (Whisper…),
        la synthèse prend du retard sans que la voix « bégaie »."""
        pending, have = [], 0
        while True:
            c = chunks.get()
            if c is None:
                break
            pending.append(c)
            have += np.asarray(c).size
            if have >= rate * self.PREBUFFER_S:
                break
        if pending and self.first_audio_at is None:
            self.first_audio_at = time.monotonic()
        yield from pending
        if c is None:
            return
        while True:
            c = chunks.get()
            if c is None:
                return
            yield c

    @staticmethod
    def _drain_all(chunks: "queue.Queue") -> None:
        while chunks.get() is not None:
            pass

    def _play_loop(self) -> None:
        while True:
            item = self._audio.get()
            if item is None:
                return
            streamed = isinstance(item[0], str) and item[0] == "stream"
            try:
                said = self._texts.popleft() if self._texts else ""
            except IndexError:
                said = ""
            try:
                if not self._stop.is_set():
                    if said and self.on_play is not None:
                        try:
                            self.on_play(said)
                        except Exception:
                            pass
                    if not self.speaking:
                        self.speaking = True
                        self.on_state(True)
                    if streamed:
                        _, chunks, rate = item
                        self.output.play_stream(self._drain(chunks, rate), rate, self._stop)
                    else:
                        audio, rate = item
                        if self.first_audio_at is None:
                            self.first_audio_at = time.monotonic()
                        self.output.play(audio, rate, self._stop)
                elif streamed:
                    self._drain_all(item[1])
            except Exception as e:
                self.last_error = f"Lecture impossible : {e}"
                log.error(self.last_error)
            finally:
                self._done_one()


FILLERS = ["Tout de suite, Monsieur.", "Je m'en occupe.", "Un instant, Monsieur.", "Bien, Monsieur."]


class VoiceService:
    PASSIVE, ACTIVE, FOLLOWUP, BUSY = "passive", "active", "followup", "busy"

    def __init__(self, services, source: Source, stt, tts, output: Output, wake_detector=None, aec=None,
                 name: str = "local", verifier=None):
        self.sv = services
        self.verifier = verifier            # SpeakerVerifier : ne réagir qu'à la voix du propriétaire
        cfg = services.settings.section("voice")
        self.cfg = cfg
        self.source = source
        self.stt = stt
        self.tts = tts
        self.rate = cfg.get("sample_rate", 16000)
        self.vad = EnergyVAD(cfg.get("vad_threshold", 0.004), cfg.get("vad_noise_factor", 3.0))
        self.vad.max_noise_floor = float(cfg.get("max_noise_floor", 0.03))   # plafond du bruit de fond
        self.mic_gain = float(cfg.get("mic_gain", 1.0) or 1.0)
        self.segmenter = UtteranceSegmenter(self.vad, self.rate, 30, cfg.get("wake_silence_ms", 900),
                                            max_utterance_s=cfg.get("max_utterance_s", 30),
                                            preroll_ms=cfg.get("preroll_ms", 500))   # ne pas couper le « Ja- »
        self.wake_text = TextWakeWord(cfg.get("wake_word", "firmin"))
        self.wake_detector = wake_detector  # openWakeWord (acoustique), facultatif
        self.kws = None                     # détecteur personnel « Firmin » (voices/wake), voir build_voice
        self.aec = aec                      # EchoCanceller, facultatif (enceinte proche du micro)
        self.name = name
        self.speaker = Speaker(tts, output, self._on_speaking)
        self.speaker.on_say = lambda t: services.events.emit("say", text=t)
        self.speaker.on_play = lambda t: services.events.emit("spoken", text=t)   # fenêtres du point business
        # annonces spontanées (minuteur, rappel, fin de tâche) : il les dit à voix haute
        services.events.subscribe(lambda ev: ev.get("type") == "announce" and ev.get("text") and self.say(ev["text"]))
        if hasattr(output, "level_sink"):
            output.level_sink = lambda lv: services.events.emit("voice_level", level=round(lv, 4))
        self.mode = self.PASSIVE
        self.deadline = 0.0
        self.conversation_id: int | None = None
        self.last_turn = 0.0
        self.error = ""
        try:
            self.muted = services.store.kv_get("voice_muted") == "1"
        except Exception:
            self.muted = False
        self.running = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._barge_frames = 0
        self._barge: dict | None = None     # interruption en cours d'analyse (voix par-dessus Firmin)
        self._preroll: list[np.ndarray] = []
        self._tail_frames = 0
        self._turn_id = 0
        self._level_ts = 0.0
        self._max_frames = self.segmenter.max_frames
        self.transcripts: list[str] = []
        self._turn_cancelled = False

    # ---------------------------------------------------------------- cycle de vie
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_forever, name="firmin-voice", daemon=True)
        self._thread.start()
        if self.cfg.get("warmup", True) and self.name == "local":
            threading.Thread(target=self._warmup, name="firmin-warmup", daemon=True).start()

    def _warmup(self) -> None:
        """Charge Whisper, la voix et le modèle vocal dès le démarrage : le 1er échange n'attend plus 10 à 60 s."""
        t0 = time.monotonic()
        self.sv.events.set_state("starting", "Démarrage…")   # l'écran montre qu'il n'est pas encore prêt
        try:   # météo de votre ville gardée à jour en arrière-plan : réponse instantanée
            from ..core.fastpath import start_prefetch
            start_prefetch(self.sv)
        except Exception as e:
            log.warning("Préchargement météo impossible : %s", e)
        for label, fn in (("Whisper", lambda: self.stt.transcribe(np.zeros(16000, np.float32))),
                          ("voix", lambda: self.tts.synthesize("Bonjour.")),
                          ("modèle vocal", lambda: self.sv.ollama.chat(
                              self.sv.models.resolve("fast"), [{"role": "user", "content": "ok"}],
                              options={"num_predict": 1}, keep_alive=self.sv.settings.get("llm.keep_alive"),
                              think=False))):
            try:
                fn()
            except Exception as e:
                log.warning("Préchauffage %s impossible : %s", label, e)
        self._prepare_ack()
        from ..logs import restore_logging
        restore_logging()
        log.info("Préchauffage terminé en %.1f s", time.monotonic() - t0)
        if self.sv.events.state == "starting":
            self.sv.events.set_state("idle")
        ready = self.cfg.get("ready_phrase", "Je suis prêt, Monsieur.")
        if ready and not self.muted:
            self.say(ready)                     # avant ça, ce qu'on lui dit est très lent à comprendre

    def stop(self) -> None:
        self._stop.set()
        self.speaker.close()
        try:
            self.source.close()
        except Exception:
            pass

    def status(self) -> dict:
        return {"enabled": True, "name": self.name, "running": self.running,
                "aec": ({"delay_ms": round(self.aec.delay * 1000), "erle_db": round(self.aec.erle_db, 1)}
                        if self.aec is not None else None), "mode": self.mode, "muted": self.muted, "error": self.error or
                self.speaker.last_error, "tts": self.tts.name() if hasattr(self.tts, "name") else str(self.tts),
                "stt": getattr(self.stt, "model_name", str(self.stt)),
                "wake_word": self.cfg.get("wake_word"), "wake_engine": self.cfg.get("wake_engine"),
                "input_device": self.cfg.get("input_device"), "output_device": self.cfg.get("output_device"),
                "noise_floor": self.vad.noise_floor, "threshold": self.vad.threshold}

    def _run_forever(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            try:
                self.source.open()
                self.error = ""
                self.running = True
                backoff = 2.0
                self.run(self.source.frames())
                if self._stop.is_set():
                    break
            except Exception as e:
                self.running = False
                self.error = f"Audio indisponible : {e}"
                log.error(self.error)
                self.sv.events.emit("voice", action="error", error=self.error)
                try:
                    self.source.close()
                except Exception:
                    pass
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 30)
        self.running = False

    # ---------------------------------------------------------------- commandes UI
    def trigger_listen(self) -> None:
        """Bouton « parler » : écoute sans mot d'activation."""
        self.stop_speaking()
        self._set_mode(self.ACTIVE, self.cfg.get("follow_up_s", 8.0))

    def stop_speaking(self) -> None:
        self._turn_cancelled = True
        self.speaker.stop()
        self.sv.assistant.interrupt()

    def say(self, text: str) -> None:
        self.speaker.say(text)

    @staticmethod
    def _stop_computer(reason: str) -> None:
        """« Firmin, stop » : arrête aussi tout pilotage du PC en cours, immédiatement."""
        try:
            from ..computer import agent
            agent.cancel(reason)
        except Exception:
            pass

    # ---------------------------------------------------------------- boucle
    def calibrate(self, frames: Iterable[np.ndarray], n: int = 20) -> None:
        sample = []
        for f in frames:
            sample.append(np.clip(f * self.mic_gain, -1.0, 1.0) if self.mic_gain != 1.0 else f)
            if len(sample) >= n:
                break
        self.vad.calibrate(sample)
        log.info("Bruit de fond : %.4f (seuil %.4f)", self.vad.noise_floor or 0, self.vad.threshold)

    def run(self, frames: Iterable[np.ndarray]) -> None:
        it = iter(frames)
        self.calibrate(it)
        self.sv.events.emit("voice", action="ready", status=self.status())
        for frame in it:
            if self._stop.is_set():
                return
            self.process_frame(frame, getattr(self.source, "frame_time", None))

    # ---------------------------------------------------------------- interruptions naturelles
    BACKCHANNEL = re.compile(r"^\W*(oui|ouais|ok|okay|d'accord|dac|hm+|mm+|hum|ah|oh|euh|voil[aà]|je vois|"
                             r"c'est [çc]a|exact|parfait|super|bien|merci|vas-y|continue)\W*$", re.I)

    def _barge_limit(self) -> float:
        factor = self.cfg.get("barge_in_factor", 3.0)
        limit = max(self.vad.base_threshold * 2, (self.vad.noise_floor or 0) * factor)
        if self.aec is not None:   # l'écho résiduel de la voix de Firmin ne doit pas suffire
            limit = max(limit, self.aec.residual_floor() * factor)
        return limit

    _heard_music = False

    def _listen_for_music(self, level: float) -> None:
        """Musique entendue au micro, même quand Firmin ne sait pas qu'elle joue (Spotify bloqué, musique
        lancée sur le téléphone ou l'Echo, rien dans Windows) : du son au-dessus du seuil plus de 60 % du temps sur
        20 s, c'est de la musique (une conversation a des silences). Arrêt sous 30 %."""
        if not hasattr(self, "_loud"):
            from collections import deque
            self._loud = deque(maxlen=int(20 * self.rate / 480))
            self._loud_n = 0
        loud = level > self.vad.base_threshold
        if len(self._loud) == self._loud.maxlen:
            self._loud_n -= self._loud[0]
        self._loud.append(loud)
        self._loud_n += loud
        if len(self._loud) < self._loud.maxlen * 0.5:
            return
        frac = self._loud_n / len(self._loud)
        if not self._heard_music and frac >= float(self.cfg.get("music_heard_on", 0.6)):
            self._heard_music = True
        elif self._heard_music and frac < float(self.cfg.get("music_heard_off", 0.3)):
            self._heard_music = False

    def _music_mode(self) -> None:
        """Musique en cours (fenêtre « en lecture ») : seuil au-dessus de la musique et énoncés courts en veille,
        pour que « Firmin » soit cherché souvent au lieu d'enregistrer la musique pendant 20 s."""
        if not self.cfg.get("music_mode", True):
            return
        on = bool((getattr(self.sv.events, "persistent", None) or {}).get("music")) or self._heard_music
        if on != self.vad.music_mode:
            log.info("Mode musique %s", "activé" if on else "désactivé")
        self.vad.music_mode = on
        self.vad.music_factor = float(self.cfg.get("music_vad_factor", 2.0))
        # pendant la musique, la VAD reste « allumée » : sans limite, une commande enregistrait 30 s de chanson
        # (mesuré : 47 s d'écoute puis 15 s de transcription). Une commande tient en 10 s.
        if on:
            sec = self.cfg.get("music_max_utterance_s", 6) if self.mode == self.PASSIVE else \
                self.cfg.get("music_max_command_s", 10)
            self.segmenter.max_frames = int(sec * 1000 / 30)
        else:
            self.segmenter.max_frames = self._max_frames

    def _duck(self, on: bool) -> None:
        out = self.speaker.output
        if hasattr(out, "volume"):
            out.volume = float(self.cfg.get("duck_volume", 0.25)) if on else 1.0

    def _owner_known(self) -> bool:
        return self.verifier is not None and getattr(self.verifier, "enrolled", True)

    def _barge_frame(self, frame: np.ndarray, level: float) -> None:
        """Quelqu'un parle pendant que Firmin parle.

        - Il ne baisse la voix QUE si c'est la vôtre (empreinte vocale vérifiée après ~0,6 s) : jamais pour la télé,
          une autre personne, un bruit ou sa propre voix renvoyée par l'enceinte.
        - Sans empreinte enregistrée, il ne baisse pas la voix ; il ne s'arrête que si vous dites « Firmin… ».
        """
        loud = level > self._barge_limit()
        frame_s = frame.size / self.rate
        if self._barge is None:
            self._preroll = (self._preroll + [frame])[-10:]
            self._barge_frames = self._barge_frames + 1 if loud else 0
            if self._barge_frames >= 5 and self.speaker.speaking:       # ~150 ms de voix : on analyse
                self._barge_frames = 0
                self._barge = {"frames": list(self._preroll), "voiced": 0.0, "silence": 0.0, "hard": False,
                               "owner": None}
                self.sv.events.emit("voice", action="listen_barge")
            return
        b = self._barge
        b["frames"].append(frame)
        # Firmin a fini de parler alors que vous parlez encore (vous répondiez à sa question) : ce n'est plus une
        # interruption mais votre réponse. On garde TOUT le début de la phrase et on attend votre vraie fin de phrase.
        if not b.get("after") and not self.speaker.speaking and self.mode in (self.ACTIVE, self.FOLLOWUP):
            b["after"] = True
            self.segmenter.reset()
        if loud:
            b["voiced"] += frame_s
            b["silence"] = 0.0
        else:
            b["silence"] += frame_s
        wake_only = self.cfg.get("barge_mode", "wake") == "wake"
        if b["owner"] is None and b["voiced"] >= self.cfg.get("barge_verify_s", 0.6):
            if self._owner_known():
                owner, score = self.verifier.is_owner(np.concatenate(b["frames"]), min_s=0.0)
                b["owner"] = bool(owner)
                if owner and not wake_only:
                    self._duck(True)                       # c'est vous : il baisse la voix et écoute
                    self.sv.events.emit("voice", action="duck")
                else:
                    log.info("Voix étrangère ou sa propre voix pendant la réponse (score %.2f) : ignorée", score)
            else:
                b["owner"] = "unknown"
        # Longue prise de parole de VOTRE voix : vraie interruption
        if not wake_only and b["owner"] is True and not b["hard"] and \
                b["voiced"] >= self.cfg.get("barge_hard_s", 1.2):
            b["hard"] = True
            log.info("Interruption vocale détectée")
            self._barged = True
            self.stop_speaking()
            self.sv.events.emit("voice", action="barge_in")
        after = bool(b.get("after"))
        max_s = self.cfg.get("barge_max_s", 6.0) if wake_only and not after else self.cfg.get("max_utterance_s", 30)
        end_s = (self.cfg.get("silence_ms", 700) if after else self.cfg.get("barge_silence_ms", 450)) / 1000
        if b["silence"] >= end_s or len(b["frames"]) * frame_s > max_s:
            audio = np.concatenate(b["frames"])
            self._barge = None
            if b["owner"] is False and not after and not self._asked():   # autre voix / bruit / écho : rien
                return
            # mode « wake » : seul « Firmin… » (dit par vous) l'interrompt, quoi que vous disiez d'autre
            threading.Thread(target=self._resolve_barge,
                             args=(audio, b["hard"], "unknown" if wake_only else b["owner"], after), daemon=True,
                             name="firmin-barge").start()

    def _end_barge(self, resume: bool) -> None:
        self._barge = None
        self._barge_frames = 0
        if resume:
            self._duck(False)

    def _resolve_barge(self, audio: np.ndarray, hard: bool, owner=True, after: bool = False) -> None:
        """Fin de la prise de parole par-dessus Firmin : simple acquiescement → il reprend ; sinon il répond."""
        try:
            text = self.stt.transcribe(audio).strip()
        except Exception as e:
            log.error("Transcription impossible : %s", e)
            text = ""
        log.info("Entendu pendant la réponse : « %s »", text)
        hit, command = self.wake_text.match(text) if text else (False, "")
        if not hit and self.kws is not None and getattr(self.kws, "ready", False):
            try:   # « Firmin » reconnu au son pendant qu'il parle (même si Whisper l'a mal écrit)
                k_hit, k_score, end_s = self.kws.search(audio)
                # pendant qu'il parle, seul un score très net compte (sa propre voix ressemble parfois un peu)
                k_hit = k_hit and k_score <= self.kws.threshold * float(self.cfg.get("wake_strong", 0.7))
            except Exception:
                k_hit = False
            if k_hit:
                hit = True
                rest = audio[int(end_s * self.rate):]
                try:
                    command = self.stt.transcribe(rest).strip() if rest.size > self.rate * 0.35 else ""
                except Exception:
                    command = ""
                text = text or "Firmin"
        if not hit and text and self._asked():
            # « – Voulez-vous une tenue adaptée ? – Oui. » : sa question (écho) + votre « oui »,
            # jeté comme écho. Après une question, on garde ce que VOUS avez dit, même « oui ».
            # Mais 23:27:43 : « 5 degrés à jussi » (sa propre phrase, mal transcrite) était pris pour une réponse :
            # seulement si on entend la fin de SA question suivie d'autre chose, ou si sa voix est finie.
            rest = self._answer_after_question(text, after)
            if rest:
                log.info("Réponse à sa question : « %s »", rest)
                self._duck(False)
                self.speaker.wait(10)
                self.transcripts.append(rest)
                self.sv.events.emit("transcript", text=rest, mode=self.FOLLOWUP)
                self.handle_command(rest)
                return
        if not hard and (not text or self.is_echo(text)):
            self._duck(False)                       # sa propre voix renvoyée par l'enceinte
            return
        if after and not hit and not hard:
            # phrase commencée pendant la fin de sa réponse et terminée après : c'est votre réponse, il la traite
            if self.BACKCHANNEL.match(text) or len(text) < 3:
                return
            self.transcripts.append(text)
            log.info("Entendu (réponse commencée pendant qu'il parlait) : « %s »", text)
            self.sv.events.emit("transcript", text=text, mode=self.FOLLOWUP)
            self.handle_command(text)
            return
        if owner is not True and not hit:
            self._duck(False)                       # pas sûr que ce soit vous : il faut dire « Firmin… »
            return
        if hit:
            text = command
        if not hard and not hit and (self.BACKCHANNEL.match(text) or len(text) < 3):
            self._duck(False)                       # « hm », « ouais » : il continue normalement
            return
        if not hard:
            self._barged = True
            self.stop_speaking()
            self.sv.events.emit("voice", action="barge_in")
        self._duck(False)
        self.speaker.wait(3)
        if text and len(text) >= 3:
            self.transcripts.append(text)
            self.sv.events.emit("transcript", text=text, mode="barge_in")
            self.handle_command(text)
        else:
            self._set_mode(self.ACTIVE, self.cfg.get("follow_up_s", 8.0))

    # ---------------------------------------------------------------- sa propre voix
    @staticmethod
    def _norm_words(text: str) -> str:
        import unicodedata
        t = unicodedata.normalize("NFD", text.lower())
        t = "".join(c for c in t if unicodedata.category(c) != "Mn")
        return " ".join(re.findall(r"[a-z0-9]+", t))

    def is_echo(self, text: str) -> bool:
        """Le texte entendu est-il ce que Firmin vient lui-même de dire (enceinte → micro) ?
        Prudent : il faut une phrase assez longue, quasi identique à UNE phrase qu'il a dite il y a < 30 s."""
        import difflib
        heard = self._norm_words(text)
        if not heard or self.wake_text.match(text)[0]:
            return False
        now = time.monotonic()
        recent = [self._norm_words(t) for ts, t in list(self.speaker.recent) if now - ts < 30]
        if heard in recent:                       # phrase courte identique (« Oui, Monsieur ? »)
            return True
        if len(heard) < 12 or len(heard.split()) < 3:
            return False
        for ts, said_raw in list(self.speaker.recent):
            if now - ts > 30:
                continue
            said = self._norm_words(said_raw)
            if len(said) < 12:
                continue
            sm = difflib.SequenceMatcher(None, heard, said, autojunk=False)
            common = sum(m.size for m in sm.get_matching_blocks() if m.size >= 5)
            if common / len(heard) >= 0.8:
                return True
        return False

    def set_muted(self, muted: bool) -> None:
        """Micro coupé : Firmin n'écoute plus rien (ni mot d'activation), mais peut encore parler."""
        self.muted = muted
        try:
            self.sv.store.kv_set("voice_muted", "1" if muted else "0")
        except Exception:
            pass
        self.segmenter.reset()
        self._set_mode(self.PASSIVE)
        self.sv.events.emit("voice", action="mute" if muted else "unmute")
        log.info("Micro %s", "coupé" if muted else "réactivé")

    def process_frame(self, frame: np.ndarray, t_capture: float | None = None) -> None:
        if self.muted:
            return
        now = time.monotonic()
        if self.aec is not None:
            frame = self.aec.process(frame, t_capture if t_capture is not None else now)
        if self.mic_gain != 1.0:
            frame = np.clip(frame * self.mic_gain, -1.0, 1.0)
        level = rms(frame)
        if now - self._level_ts > 0.1:
            self._level_ts = now
            self.sv.events.emit("audio_level", level=round(level, 4), mode=self.mode)
        # Quelqu'un parle pendant que Firmin parle : comme dans une vraie conversation, Firmin baisse la voix et
        # écoute ; il ne s'arrête que si c'est bien son propriétaire et pas un simple « hm » ou « ouais ».
        if self.speaker.speaking or self._barge is not None:
            self._tail_frames = int(self.cfg.get("echo_tail_ms", 300) / 1000 * self.rate / max(frame.size, 1))
            if self.cfg.get("barge_in", True):
                self._barge_frame(frame, level)
            return
        if self._tail_frames > 0:          # réverbération de sa propre voix juste après qu'il a parlé
            self._tail_frames -= 1
            self.segmenter.reset()
            return
        if self.mode == self.BUSY:
            return
        if self.mode == self.PASSIVE and self.wake_detector is not None:
            if self.wake_detector.detect(frame):
                # « Hey Firmin » reconnu PENDANT que vous parlez : petit son immédiat, et la suite de la phrase
                # (« …quelle heure est-il ? ») est captée dans la même respiration, comme Alexa.
                self.wake_detector.reset()
                self.chime()
                self.sv.events.emit("voice", action="wake")
                self._set_mode(self.ACTIVE, self.cfg.get("follow_up_s", 8.0))
        self._listen_for_music(level)
        self._music_mode()
        utterance = self.segmenter.feed(frame)
        if utterance is not None:
            self._on_utterance(utterance)
        elif self.mode in (self.ACTIVE, self.FOLLOWUP) and now > self.deadline and not self.segmenter.in_speech:
            if self.mode == self.ACTIVE and getattr(self, "_bare_wake", False):
                self._dismiss()                   # « Firmin » puis plus rien : « Pas de souci, Monsieur. Bonne journée. »
            else:
                self._set_mode(self.PASSIVE)

    def _on_utterance(self, audio: np.ndarray) -> None:
        if self.mode == self.PASSIVE and self.wake_detector is not None:
            return  # en mode acoustique, on ignore la parole tant que le mot n'est pas détecté
        prev_mode = self.mode
        if self.verifier is not None and self.cfg.get("speaker", {}).get("strict", False):
            owner, score = self.verifier.is_owner(audio)
            if not owner:
                log.info("Voix non reconnue (score %.2f) : ignorée", score)
                return
        # Par défaut l'empreinte vocale ne filtre QUE les interruptions pendant qu'il parle : de loin, votre voix
        # ressemble moins à l'enregistrement et il ne vous répondait plus du tout.
        if prev_mode == self.PASSIVE and self.kws is not None and self.kws.ready:
            if self._kws_wake(audio):
                return
        self.sv.events.set_state("transcribing")
        t0 = time.monotonic()
        if self.cfg.get("normalize_speech", True) and audio.size:
            peak = float(np.max(np.abs(audio)))
            if 0.0 < peak < 0.5:                       # voix lointaine : on la remonte (jusqu'à x8)
                audio = audio * min(0.7 / peak, 8.0)
        try:
            text = self.stt.transcribe(audio).strip()
            self._t_stt = (time.monotonic() - t0) * 1000
        except Exception as e:
            log.error("Transcription impossible : %s", e)
            self.error = f"STT : {e}"
            self.sv.events.set_state("error", self.error)
            self._set_mode(prev_mode if prev_mode != self.PASSIVE else self.PASSIVE)
            return
        self.sv.events.set_state("listening" if prev_mode != self.PASSIVE else "idle")
        if not text:
            return
        if self.is_echo(text):
            log.info("Sa propre voix entendue (« %s ») : ignorée", text)
            if prev_mode != self.PASSIVE:
                self._set_mode(prev_mode, max(self.deadline - time.monotonic(), 2.0))
            return
        if prev_mode != self.PASSIVE:
            # la phrase contient encore « Hey Firmin » (mot détecté acoustiquement) : on le retire
            hit, command = self.wake_text.match(text)
            if hit:
                if not command or len(command) < 3:
                    self._set_mode(self.ACTIVE, self.cfg.get("follow_up_s", 8.0))   # il attend la suite
                    self._bare_wake = True
                    return
                text = command
        if prev_mode == self.FOLLOWUP and self._song_not_you(audio, text):
            self._set_mode(self.FOLLOWUP, max(self.deadline - time.monotonic(), 1.0))   # on garde la fenêtre
            return
        self.transcripts.append(text)
        log.info("Entendu (%s, %d ms) : « %s »", prev_mode, getattr(self, "_t_stt", 0), text)
        self.sv.events.emit("transcript", text=text, mode=prev_mode)
        if prev_mode == self.PASSIVE:
            hit, command = self.wake_text.match(text)
            if not hit:
                hit, command = self._retry_with_previous(audio, text)
            if not hit:
                log.info("Mot d'activation non reconnu : ignoré")
                self._last_passive = (time.monotonic(), audio)
                return
            if not command or len(command) < 3:
                self._acknowledge()
                return
            text = command
            self.chime()                      # accusé de réception immédiat pendant qu'il réfléchit
        # n'apprendre la voix QUE sur une vraie commande qui lui est adressée (jamais sur la télé, une vidéo…)
        if prev_mode == self.PASSIVE and self.verifier is not None and hasattr(self.verifier, "adapt") and \
                self.cfg.get("speaker", {}).get("learn", True):
            threading.Thread(target=self.verifier.adapt, args=(audio,), daemon=True, name="firmin-learn").start()
        self.handle_command(text)

    ENGLISH = re.compile(r"(?i)\b(?:the|you|i'm|i|me|my|baby|love|yeah|oh|don't|can't|know|want|like|your|we|it's|"
                         r"and|is|of|to|in|on|so|just|get|got|gonna|wanna|na)\b")

    def _asked(self, within_s: float = 20.0) -> bool:
        """Firmin vient-il de poser une question (dernière phrase dite finissant par « ? ») ?"""
        if time.monotonic() - getattr(self, "_asked_at", -1e9) < within_s:
            return True
        # question en train d'être dite (la réponse arrive souvent avant la fin de sa voix)
        recent = list(self.speaker.recent)
        return bool(recent) and recent[-1][1].rstrip().endswith("?") and time.monotonic() - recent[-1][0] < 25

    def _answer_after_question(self, text: str, after: bool) -> str:
        """Ce que vous avez répondu à sa question, ou "" si ce n'est que l'écho de sa voix."""
        recent = list(self.speaker.recent)
        if not recent or not recent[-1][1].rstrip().endswith("?"):
            return ""
        question = re.split(r"(?<=[.!?])\s+", recent[-1][1].strip())[-1]
        qwords = {w.lower() for w in re.findall(r"[\w'-]+", question) if len(w) > 2}
        heard = [w.lower() for w in re.findall(r"[\w'-]+", text)]
        rest = self._strip_echo(text)
        if not rest or self.is_echo(rest):
            return ""
        # la fin de sa question est dans l'enregistrement, puis vos mots : c'est votre réponse
        if len(qwords & set(heard)) >= 2 and heard and heard[-1] not in qwords:
            return rest
        # sa voix est finie (phrase commencée à la fin de sa réponse) et rien ne ressemble à ce qu'il a dit
        if after and not self.speaker.speaking and rest == text.strip(" -–.!?"):
            return rest
        return ""

    def _strip_echo(self, text: str) -> str:
        """« – Voulez-vous une tenue adaptée ? – Oui. » → « Oui » : retire ce que Firmin vient de dire lui-même."""
        import difflib
        words = re.findall(r"[\w'-]+", text)
        if not words:
            return ""
        low = [w.lower() for w in words]
        keep = [True] * len(words)
        now = time.monotonic()
        for ts, said in list(self.speaker.recent):
            if now - ts > 30:
                continue
            sw = [w.lower() for w in re.findall(r"[\w'-]+", said)]
            sm = difflib.SequenceMatcher(None, low, sw, autojunk=False)
            for m in sm.get_matching_blocks():
                if m.size >= 2:
                    for k in range(m.a, m.a + m.size):
                        keep[k] = False
        return " ".join(w for w, k in zip(words, keep) if k).strip(" -–")

    def _song_not_you(self, audio: np.ndarray, text: str) -> bool:
        """Pendant la musique, l'écoute qui suit une réponse ne prend que VOTRE voix et une vraie phrase en
        français : les paroles d'une chanson sont ignorées en silence (il répondait à la musique)."""
        if not ((getattr(self.sv.events, "persistent", None) or {}).get("music") or self._heard_music):
            return False
        words = re.findall(r"[\w']+", text.lower())
        if words and len(self.ENGLISH.findall(text)) >= max(2, len(words) * 0.3):
            log.info("Paroles en anglais pendant la musique (« %s ») : ignorées", text[:60])
            return True
        if len(words) >= 6 and len(set(words)) * 2 <= len(words):
            log.info("Refrain pendant la musique (« %s ») : ignoré", text[:60])
            return True
        if self._asked():                 # réponse à SA question : pas d'empreinte exigée (courte = peu fiable)
            return False
        if self.verifier is not None and self._owner_known():
            try:
                owner, score = self.verifier.is_owner(audio)
            except Exception:
                return False
            if not owner:
                log.info("Pas votre voix pendant la musique (score %.2f, « %s ») : ignorée", score, text[:60])
                return True
        return False

    def _kws_wake(self, audio: np.ndarray) -> bool:
        """Réveil par le détecteur personnel (le SON de « Firmin », pas sa transcription)."""
        try:
            hit, score, end_s = self.kws.search(audio)
        except Exception as e:
            log.warning("Détecteur « Firmin » en échec : %s", e)
            return False
        if not hit:
            log.info("Détecteur « Firmin » : non (%.3f / seuil %.3f)", score, self.kws.threshold)
            return False
        rest = audio[int(end_s * self.rate):]
        alone = rest.size < self.rate * 0.35 or rms(rest) < self.vad.threshold * 0.8
        speech_s = trim(audio).size / self.rate
        strong = score <= self.kws.threshold * float(self.cfg.get("wake_strong", 0.7))
        # Musique en cours : les paroles des chansons donnent 0,59-0,71, un vrai « Firmin » 0,45-0,50 ; Whisper, lui,
        # rate souvent le mot dans 6 s de musique. Un score net suffit donc pendant la musique.
        if not strong and getattr(self.vad, "music_mode", False):
            strong = score <= self.kws.threshold * float(self.cfg.get("wake_strong_music", 0.85))
        # Le son seul ne suffit que pour un mot court isolé (« Firmin » chuchoté que Whisper rate) ou un score
        # très net. Une phrase quelconque qui « ressemble un peu » passe par Whisper, qui doit entendre Firmin :
        # sinon il se réveillait dès qu'on parlait.
        if not (strong or (alone and speech_s <= float(self.cfg.get("wake_max_word_s", 1.3)))):
            log.info("Détecteur « Firmin » : peut-être (%.3f / seuil %.3f, %.1f s de parole) : confirmation par "
                     "la transcription", score, self.kws.threshold, speech_s)
            return False
        log.info("« Firmin » reconnu au son (score %.3f, seuil %.3f)", score, self.kws.threshold)
        self.sv.events.emit("voice", action="wake")
        if alone:
            self._acknowledge()                     # « Firmin » seul : « Oui, Monsieur ? » sans attendre Whisper
            return True
        self.chime()
        self.sv.events.set_state("transcribing")
        t0 = time.monotonic()
        try:
            peak = float(np.max(np.abs(rest)))
            if 0.0 < peak < 0.5:
                rest = rest * min(0.7 / peak, 8.0)
            text = self.stt.transcribe(rest).strip()
        except Exception as e:
            log.error("Transcription impossible : %s", e)
            text = ""
        self._t_stt = (time.monotonic() - t0) * 1000
        hit_txt, command = self.wake_text.match(text)   # Whisper a parfois gardé le mot : on le retire
        if hit_txt:
            text = command
        text = text.strip(" ,.!?")
        if len(text) < 3:
            self._set_mode(self.ACTIVE, self.cfg.get("follow_up_s", 8.0))
            self._bare_wake = True
            return True
        self.transcripts.append(text)
        log.info("Entendu (réveil au son, %d ms) : « %s »", self._t_stt, text)
        self.sv.events.emit("transcript", text=text, mode=self.PASSIVE)
        self.handle_command(text)
        return True

    def _retry_with_previous(self, audio: np.ndarray, text: str) -> tuple[bool, str]:
        """« Firmin » dit seul, une courte pause, puis « quelle heure est-il ? » : deux morceaux. Le 1er, trop court,
        est souvent mal transcrit (« Hamsul »). On retranscrit les deux ensemble, avec le contexte."""
        prev = getattr(self, "_last_passive", None)
        self._last_passive = None
        if not prev or time.monotonic() - prev[0] > 4.0 or prev[1].size > self.rate * 2.5:
            return False, ""
        gap = np.zeros(int(self.rate * 0.15), np.float32)
        try:
            merged = self.stt.transcribe(np.concatenate([prev[1], gap, audio])).strip()
        except Exception:
            return False, ""
        hit, command = self.wake_text.match(merged)
        if hit:
            log.info("Mot d'activation retrouvé en recollant les deux morceaux : « %s »", merged)
        return hit, command

    def chime(self) -> None:
        """Petit « ding » discret (deux notes, 140 ms) joué tout de suite, sans bloquer l'écoute."""
        if not self.cfg.get("chime", True):
            return
        out = self.speaker.output
        rate = 16000
        t = np.arange(int(rate * 0.07)) / rate
        env = np.sin(np.pi * np.arange(t.size) / t.size).astype(np.float32)
        tone = np.concatenate([np.sin(2 * np.pi * 880 * t) * env, np.sin(2 * np.pi * 1320 * t) * env])
        tone = (tone * float(self.cfg.get("chime_volume", 0.15))).astype(np.float32)

        def play():
            try:
                if hasattr(out, "play_cue"):
                    out.play_cue(tone, rate)
                else:
                    out.play(tone, rate, threading.Event())
            except Exception as e:
                log.debug("Son d'accusé impossible : %s", e)
        threading.Thread(target=play, daemon=True, name="firmin-chime").start()

    def _ack_text(self) -> str:
        return self.cfg.get("ack_phrase") or f"Oui, {self.sv.settings.get('assistant.user_name', 'Monsieur')} ?"

    def _prepare_ack(self) -> None:
        """« Oui, Monsieur ? » synthétisé une fois pour toutes : joué instantanément quand on dit « Firmin »."""
        rate = int(getattr(self.tts, "sample_rate", 22050))
        try:
            audio = self.tts.synthesize(self._ack_text())
            if audio is not None and np.asarray(audio).size:
                self._ack_audio = (np.asarray(audio, np.float32), rate)
        except Exception as e:
            log.warning("Réponse « Oui Monsieur » non préparée : %s", e)
        # Réponses d'attente, prêtes à l'avance : dites tout de suite quand la vraie réponse tarde
        self._fillers = []
        for text in self.cfg.get("fillers", FILLERS):
            try:
                audio = self.tts.synthesize(text)
                if audio is not None and np.asarray(audio).size:
                    self._fillers.append((text, np.asarray(audio, np.float32), rate))
            except Exception as e:
                log.debug("Réponse d'attente « %s » non préparée : %s", text, e)

    def _filler(self, my_turn: int, first_sentence: list) -> None:
        """La réponse n'a pas commencé après ~1 s (question au modèle, action longue) : on répond tout de suite
        « Tout de suite, Monsieur. » et le travail continue derrière."""
        fillers = getattr(self, "_fillers", None)
        if not fillers or first_sentence or my_turn != self._turn_id or self._turn_cancelled:
            return
        if self.speaker.speaking or self.speaker.first_audio_at is not None:
            return
        self._filler_n = (getattr(self, "_filler_n", -1) + 1) % len(fillers)
        text, audio, rate = fillers[self._filler_n]
        log.info("Réponse d'attente : « %s »", text)
        self.speaker.say_audio(text, audio, rate)

    def _acknowledge(self) -> None:
        self.sv.events.emit("voice", action="wake")
        text = self._ack_text()
        cached = getattr(self, "_ack_audio", None)
        if cached is not None:
            self.speaker.recent.append((time.monotonic(), text))
            try:
                self.speaker.output.play(cached[0], cached[1], threading.Event())
            except Exception as e:
                log.debug("Lecture de « %s » impossible : %s", text, e)
                self.speaker.say(text)
            # Le micro a continué d'enregistrer pendant « Oui, Monsieur ? » : ces trames (sa propre voix) sont
            # en file d'attente. On les jette, plus la réverbération, sinon il se répond à lui-même.
            frame_s = 0.03
            self._tail_frames = int((cached[0].size / cached[1] + self.cfg.get("echo_tail_ms", 300) / 1000) / frame_s)
        else:
            self.speaker.say(text)
        self.speaker.wait(5)
        self.segmenter.reset()
        self._set_mode(self.ACTIVE, self.cfg.get("follow_up_s", 8.0))
        self._bare_wake = True                    # rien demandé encore : si rien ne vient, il prend congé

    # ---------------------------------------------------------------- traitement
    def _dismiss(self) -> None:
        """Réveillé pour rien : une phrase polie, puis il se rendort."""
        self._bare_wake = False
        phrase = self.cfg.get("dismiss_phrase", "Pas de souci, Monsieur. Bonne journée.")
        if phrase:
            self.speaker.say(phrase)
        self._set_mode(self.PASSIVE)

    def handle_command(self, text: str, wait: bool = False) -> None:
        bare, self._bare_wake = getattr(self, "_bare_wake", False), False
        self._asked_at = -1e9                     # la question a reçu sa réponse : nouveau tour
        if DISMISS.match(text) and len(text.split()) <= 8:
            if bare or self.mode != self.FOLLOWUP:
                self._bare_wake = True
                self._dismiss()
                return
        if EMERGENCY.search(text):
            self._stop_computer("arrêt d'urgence")
            self.sv.killswitch.engage("Arrêt d'urgence vocal")
            self.speaker.say("Arrêt d'urgence enclenché. Toutes les actions sont suspendues.")
            self._set_mode(self.PASSIVE)
            return
        if STOP_WORDS.match(text) and len(text.split()) <= 3:
            self._stop_computer("voix")
            self.stop_speaking()
            self._set_mode(self.PASSIVE)
            return
        self._set_mode(self.BUSY)
        t = threading.Thread(target=self._turn, args=(text,), name="firmin-voice-turn", daemon=True)
        t.start()
        if wait:
            t.join()

    def _turn(self, text: str) -> None:
        chunker = SentenceChunker()
        self._turn_cancelled = False
        self._turn_id += 1
        my_turn = self._turn_id
        t_start = time.monotonic()
        spoken_reply = ""
        first_sentence: list[float] = []
        self.speaker.first_audio_at = None
        self._barged = False

        def on_token(tok: str) -> None:
            if not self._turn_cancelled:
                for sentence in chunker.feed(tok):
                    if not first_sentence:
                        first_sentence.append(time.monotonic())
                    self.speaker.say(sentence)
        now = time.monotonic()
        if self.conversation_id is None or now - self.last_turn > NEW_CONV_AFTER_S:
            self.conversation_id = None
        project_id = self.sv.store.kv_get("active_project_id")
        delay = float(self.cfg.get("filler_after_s", 1.0) or 0)
        filler = threading.Timer(delay, self._filler, args=(my_turn, first_sentence)) if delay > 0 else None
        if filler is not None:
            filler.daemon = True
            filler.start()
        try:
            res = self.sv.assistant.respond(
                text, conversation_id=self.conversation_id,
                project_id=int(project_id) if project_id else None, voice=True,
                on_token=on_token)
            self.conversation_id = res.conversation_id
            spoken_reply = res.reply or ""
            spoken_any = bool(res.reply) and not res.error
            if res.interrupted or self._turn_cancelled:
                chunker.flush()
            else:
                for s in chunker.flush():
                    self.speaker.say(s)
            if self._turn_cancelled:
                pass
            elif res.error or (res.pending_approvals and not spoken_any):
                self.speaker.say(res.reply)
            elif res.pending_approvals:
                # le texte de confirmation a été ajouté après le flux : le prononcer
                self.speaker.say(res.reply.split("\n\n")[-1])
        except Exception as e:
            log.exception("Tour vocal en échec")
            self.speaker.say("Désolé, une erreur est survenue.")
            self.error = str(e)
        if filler is not None:
            filler.cancel()
        self.last_turn = time.monotonic()
        self.speaker.wait(120)
        fa = self.speaker.first_audio_at
        log.info("Latence : transcription %d ms | 1re phrase du modèle %s | 1er son %s",
                 getattr(self, "_t_stt", 0),
                 f"{(first_sentence[0] - t_start) * 1000:.0f} ms" if first_sentence else "-",
                 f"{(fa - t_start) * 1000:.0f} ms" if fa else "-")
        self.segmenter.reset()
        # Comme Alexa : la conversation s'arrête après la réponse et il faut redire « Firmin »,
        # sauf si Firmin vient de poser une question (on lui laisse alors quelques secondes pour répondre).
        if my_turn != self._turn_id:          # un nouveau tour a commencé (interruption) : il gère la suite
            return
        if getattr(self, "_barged", False):   # coupé par l'utilisateur : on l'écoute, pas de veille
            self._barged = False
            return
        policy = self.cfg.get("follow_up", "question")
        asked = bool(spoken_reply) and spoken_reply.rstrip().endswith("?")
        if asked:
            # il pose une question (« Voulez-vous une tenue ? ») : 10 s à partir de la fin réelle de sa voix,
            # fin de phrase plus tolérante (réponse libre) ; la réponse est toujours acceptée (voir _asked)
            self._asked_at = time.monotonic()
            self._set_mode(self.FOLLOWUP, self.cfg.get("follow_up_question_s", 10.0))
            self.segmenter.silence_frames = max(1, -(-int(self.cfg.get("answer_silence_ms", 1000))
                                                    // self.segmenter.frame_ms))
        elif policy == "always":
            self._set_mode(self.FOLLOWUP, self.cfg.get("follow_up_s", 8.0))
        else:
            self._set_mode(self.PASSIVE)

    def _on_speaking(self, speaking: bool) -> None:
        if speaking:
            self.sv.events.set_state("speaking")
        elif self.mode != self.BUSY:
            self.sv.events.set_state("listening" if self.mode in (self.ACTIVE, self.FOLLOWUP) else "idle")

    def _set_mode(self, mode: str, window_s: float = 0.0) -> None:
        self.mode = mode
        ms = self.cfg.get("wake_silence_ms", 900) if mode == self.PASSIVE else self.cfg.get("silence_ms", 700)
        self.segmenter.silence_frames = max(1, int(ms) // self.segmenter.frame_ms)
        self.deadline = time.monotonic() + window_s
        if mode in (self.ACTIVE, self.FOLLOWUP):
            self.sv.events.set_state("listening")
        elif mode == self.PASSIVE and not self.speaker.speaking:
            self.sv.events.set_state("stopped" if self.sv.killswitch.engaged else "idle")
        self.sv.events.emit("voice", action="mode", mode=mode)


def _learn_self_voice(verifier, ref) -> None:
    try:
        try:
            import soundfile as sf  # type: ignore
            a, rate = sf.read(str(ref), dtype="float32", always_2d=True)
            a = a.mean(axis=1)
        except ImportError:
            import wave
            with wave.open(str(ref), "rb") as w:
                rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
                raw = w.readframes(w.getnframes())
            if width != 2:
                raise ValueError("wav 16 bits attendu")
            a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                a = a.reshape(-1, ch).mean(axis=1)
        if rate != verifier.rate:
            from .audio import resample
            a = resample(a, rate, verifier.rate)
        verifier.set_self_voice(a[: verifier.rate * 10])
        from ..logs import restore_logging
        restore_logging()
        log.info("Empreinte de la voix de Firmin prête : il ignore sa propre voix")
    except Exception as e:
        log.warning("Empreinte de la voix de Firmin impossible : %s", e)


def build_voice(services) -> VoiceService:
    """Construit la chaîne vocale réelle (micro, Whisper, Piper/SAPI, enceinte)."""
    from .audio import MicSource, SpeakerOutput
    from .stt import WhisperSTT
    from .tts import build_tts
    cfg = services.settings.section("voice")
    stt_cfg = cfg.get("stt", {})
    stt = WhisperSTT(stt_cfg.get("model", "small"), stt_cfg.get("device", "auto"), stt_cfg.get("compute_type", "auto"),
                     services.settings.get("assistant.language", "fr"), stt_cfg.get("beam_size", 1),
                     str(services.settings.home / "whisper"))
    wake = None                       # détecteur acoustique externe facultatif (aucun fourni)
    aec = None
    aec_cfg = cfg.get("aec", {})
    if aec_cfg.get("enabled", True):
        from .aec import EchoCanceller
        aec = EchoCanceller(cfg.get("sample_rate", 16000), aec_cfg.get("taps", 512), aec_cfg.get("mu", 0.5),
                            aec_cfg.get("delay_ms", 200), aec_cfg.get("max_delay_ms", 700), aec_cfg.get("track", True))
    output = SpeakerOutput(cfg.get("output_device") or None, cfg.get("output_preroll_ms", 0),
                           aec.feed_reference if aec else None, cfg.get("sample_rate", 16000))
    verifier = None
    sp = cfg.get("speaker", {})
    if sp.get("enabled", True):
        try:
            from .speaker_id import SpeakerVerifier
            v = SpeakerVerifier(services.settings.voices_dir, sp.get("threshold", 0.25), cfg.get("sample_rate", 16000))
            ref = services.settings.voices_dir / "qwen" / "firmin_ref.wav"
            if v.enrolled or ref.exists():
                import speechbrain  # type: ignore  # noqa: F401
                verifier = v
                if v.enrolled:
                    log.info("Reconnaissance de votre voix activée (seuil %.2f)", v.threshold)
                else:
                    log.info("Pas d'empreinte de votre voix : `firmin voice enroll` pour qu'il ne réagisse qu'à vous")
                if ref.exists():   # empreinte de SA voix, calculée en arrière-plan (il ne s'écoute plus lui-même)
                    threading.Thread(target=_learn_self_voice, args=(v, ref), daemon=True,
                                     name="firmin-selfvoice").start()
        except ImportError:
            log.warning("speechbrain absent (reconnaissance de votre voix désactivée) : pip install -e .[speaker]")
        except Exception as e:
            log.warning("Reconnaissance de la voix désactivée : %s", e)
    kws = None
    try:
        from .kws import PersonalWakeWord
        kws = PersonalWakeWord(services.settings.voices_dir, float(cfg.get("wake_sensitivity", 1.0)))
        log.info("Réveil personnel « Firmin » %s", "actif" if kws.ready else
                 "non appris : lancez « python -m firmin voice wake-enroll » (10 « Firmin » variés)")
    except Exception as e:
        log.warning("Réveil personnel indisponible : %s", e)
    vs = VoiceService(services, MicSource(cfg.get("input_device") or None, cfg.get("sample_rate", 16000)), stt,
                      build_tts(services.settings), output, wake, aec, verifier=verifier)
    vs.kws = kws
    return vs
