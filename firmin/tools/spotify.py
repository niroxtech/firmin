"""Spotify (facultatif) : vos playlists dans l'écran de Firmin et « mets ma playlist chill ».

Connexion par l'API officielle (gratuite) avec VOTRE propre appli développeur Spotify :
1. https://developer.spotify.com/dashboard → « Create app » ; Redirect URI : http://127.0.0.1:8765/spotify/callback ;
   cochez « Web API ». Copiez le « Client ID ».
   ⚠ Depuis février 2026, Spotify réserve ces applis personnelles aux comptes Premium.
2. Config : [spotify] client_id = "…" puis ouvrez http://127.0.0.1:8765/spotify/login (une seule fois).
Aucun secret n'est nécessaire (PKCE). Le jeton reste dans %LOCALAPPDATA%\\Firmin\\spotify_token.json.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import urllib.parse
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = "playlist-read-private playlist-read-collaborative user-read-currently-playing user-read-playback-state " \
         "user-modify-playback-state user-library-read user-library-modify user-read-recently-played user-top-read " \
         "user-follow-read playlist-modify-private playlist-modify-public"
LIKED = re.compile(r"(?i)\b(titres?|sons?|morceaux|chansons?|musiques?)\s+(lik[ée]s?|aim[ée]s?|favoris)\b|\bmes\s+(likes?|favoris|"
                   r"coups? de c(?:oe|œ)ur)\b|\btitres? que j'aime\b|^lik[ée]s?$")


class _Guarded:
    """Toutes les requêtes à l'API Spotify passent ici. la fenêtre « musique en cours » interrogeait Spotify
    toutes les 3 s toute la nuit → « 429 QUOTA_EXCEEDED » pour ~7 h, plus aucune musique. Sur un 429, on respecte
    Retry-After (mémorisé sur disque) : AUCUNE requête n'est envoyée avant la fin, pour ne pas prolonger le blocage."""

    def __init__(self, http, owner):
        self._http, self._owner = http, owner

    def __getattr__(self, name):
        return getattr(self._http, name)

    def _send(self, method: str, url: str, **kw):
        api = str(url).startswith(API)
        if api:
            self._owner._check_blocked()
        r = getattr(self._http, method)(url, **kw) if method != "request" else self._http.request(*kw.pop("_args"), **kw)
        if api and getattr(r, "status_code", 200) == 429:
            try:
                wait = float((getattr(r, "headers", {}) or {}).get("retry-after") or 60)
            except ValueError:
                wait = 60.0
            self._owner._block(wait)
            self._owner._check_blocked()
        return r

    def get(self, url, **kw):
        return self._send("get", url, **kw)

    def post(self, url, **kw):
        return self._send("post", url, **kw)

    def put(self, url, **kw):
        return self._send("put", url, **kw)

    def request(self, method, url, **kw):
        return self._send("request", url, _args=(method, url), **kw)


class Spotify:
    def __init__(self, settings, http: httpx.Client | None = None):
        self.settings = settings
        self.client_id = str(settings.get("spotify.client_id", "") or "").strip()
        port = settings.get("server.port", 8765)
        self.redirect = settings.get("spotify.redirect_uri", "") or f"http://127.0.0.1:{port}/spotify/callback"
        self.token_file = Path(settings.home) / "spotify_token.json"
        self.http = _Guarded(http or httpx.Client(timeout=8), self)
        self.limit_file = Path(settings.home) / "spotify_ratelimit.json"
        self.playlists_file = Path(settings.home) / "spotify_playlists.json"
        try:
            self.blocked_until = float(json.loads(self.limit_file.read_text(encoding="utf-8")).get("until", 0))
        except (OSError, ValueError, AttributeError):
            self.blocked_until = 0.0
        self._pending: dict[str, str] = {}          # state → code_verifier
        self._lock = threading.Lock()
        self._cache: tuple[float, list] = (0.0, [])
        # enceinte préférée (Spotify Connect), ex. l'Echo « Firmin bureau » : toute lecture lancée par Firmin y va
        self.preferred = str(settings.get("spotify.device", "") or "").strip()
        self.user_paused = False
        self.verify_s = 1.5                         # délai avant de vérifier que l'enceinte joue vraiment
        self.note = ""                              # « l'enceinte X est hors ligne, je joue sur Y »

    # ---------------------------------------------------------------- limite de requêtes (429)
    def _block(self, seconds: float) -> None:
        self.blocked_until = time.time() + max(5.0, seconds)
        log.warning("Spotify : trop de requêtes, plus aucune requête pendant %d min", round(seconds / 60))
        try:
            self.limit_file.write_text(json.dumps({"until": self.blocked_until}), encoding="utf-8")
        except OSError:
            pass

    @property
    def blocked_for(self) -> float:
        return max(0.0, self.blocked_until - time.time())

    def _check_blocked(self) -> None:
        if self.blocked_for > 0:
            raise RateLimited(self.blocked_until)

    # ---------------------------------------------------------------- connexion
    @property
    def configured(self) -> bool:
        return bool(self.client_id)

    @property
    def connected(self) -> bool:
        return self.configured and self.token_file.exists()

    def login_url(self) -> str:
        verifier = secrets.token_urlsafe(64)[:96]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        self._pending[state] = verifier
        q = {"client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect, "scope": SCOPES,
             "code_challenge_method": "S256", "code_challenge": challenge, "state": state}
        return AUTH_URL + "?" + urllib.parse.urlencode(q)

    def callback(self, code: str, state: str) -> None:
        verifier = self._pending.pop(state, None)
        if not verifier:
            raise ValueError("Demande de connexion inconnue ou expirée : recommencez depuis /spotify/login")
        r = self.http.post(TOKEN_URL, data={"grant_type": "authorization_code", "code": code,
                                            "redirect_uri": self.redirect, "client_id": self.client_id,
                                            "code_verifier": verifier})
        r.raise_for_status()
        self._save(r.json())

    def _save(self, tok: dict) -> None:
        old = self._load() or {}
        tok.setdefault("refresh_token", old.get("refresh_token"))
        tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps(tok), encoding="utf-8")

    def _load(self) -> dict | None:
        try:
            return json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _token(self) -> str:
        with self._lock:
            tok = self._load()
            if not tok:
                raise RuntimeError("Spotify n'est pas connecté")
            if time.time() >= tok.get("expires_at", 0):
                r = self.http.post(TOKEN_URL, data={"grant_type": "refresh_token", "client_id": self.client_id,
                                                    "refresh_token": tok.get("refresh_token", "")})
                r.raise_for_status()
                self._save(r.json())
                tok = self._load() or {}
            return tok["access_token"]

    def _get(self, path: str, **params) -> dict:
        r = self.http.get(API + path, params=params, headers={"Authorization": f"Bearer {self._token()}"})
        if r.status_code == 204:
            return {}
        r.raise_for_status()
        return r.json()

    # ---------------------------------------------------------------- données
    def playlists(self, ttl: float = 300) -> list[dict]:
        if time.monotonic() - self._cache[0] < ttl and self._cache[1]:
            return self._cache[1]
        out = []
        try:
            data = self._get("/me/playlists", limit=50)
        except RateLimited:
            saved = self.saved_playlists()               # bloqué : la dernière liste connue
            if saved:
                return saved
            raise
        for _ in range(20):                         # toutes les playlists (les vôtres, suivies, collaboratives)
            for p in data.get("items", []) or []:
                if p:
                    out.append({"name": p.get("name", ""), "id": p.get("id"), "uri": p.get("uri"),
                                "url": (p.get("external_urls") or {}).get("spotify", ""),
                                "owner": (p.get("owner") or {}).get("display_name", "")})
            nxt = data.get("next")
            if not nxt:
                break
            r = self.http.get(nxt, headers={"Authorization": f"Bearer {self._token()}"})
            r.raise_for_status()
            data = r.json()
        self._cache = (time.monotonic(), out)
        try:
            self.playlists_file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        return out

    def saved_playlists(self) -> list[dict]:
        try:
            return json.loads(self.playlists_file.read_text(encoding="utf-8")) or []
        except (OSError, ValueError):
            return []

    def playlist_tracks(self, pid: str, limit: int = 6) -> list[str]:
        """Titres d'une playlist (seulement les vôtres, règle Spotify 2026)."""
        try:
            data = self._get(f"/playlists/{pid}/items", limit=limit)
        except httpx.HTTPError:
            return []
        out = []
        for it in data.get("items", []) or []:
            tr = (it or {}).get("item") or (it or {}).get("track") or {}
            if tr.get("name"):
                artists = ", ".join(a.get("name", "") for a in tr.get("artists", [])[:1])
                out.append(f"{artists} - {tr['name']}" if artists else tr["name"])
        return out

    def now_playing(self) -> str:
        try:
            d = self._get("/me/player/currently-playing")
        except Exception:
            return ""
        tr = (d or {}).get("item") or {}
        if not tr:
            return ""
        artists = ", ".join(a.get("name", "") for a in tr.get("artists", [])[:1])
        return f"{artists} - {tr.get('name', '')}"

    def play(self, uri: str) -> bool:
        """Lance la playlist sur l'appareil Spotify actif (appli ou lecteur web ouvert)."""
        try:
            self.start(uri)
            return True
        except Exception:
            return False

    # ---------------------------------------------------------------- lecteur (Premium)
    def _req(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        if method != "GET":
            self.commanded_at = time.monotonic()        # la fenêtre « musique » relit Spotify tout de suite
        r = self.http.request(method, API + path, params=params, json=body,
                              headers={"Authorization": f"Bearer {self._token()}"})
        if r.status_code in (200, 201, 202, 204):
            try:
                return r.json() if r.content else {}
            except ValueError:
                return {}
        reason = ""
        try:
            reason = (r.json().get("error") or {}).get("reason", "") or (r.json().get("error") or {}).get("message", "")
        except (ValueError, AttributeError):
            pass
        if r.status_code == 404 or reason == "NO_ACTIVE_DEVICE":
            raise NoDevice("Aucun lecteur Spotify ouvert")
        if r.status_code == 403:
            raise SpotifyError("Spotify refuse : il faut un compte Premium pour piloter la lecture")
        if r.status_code == 401:
            raise SpotifyError("Connexion Spotify expirée : relancez « firmin spotify setup »")
        raise SpotifyError(f"Spotify a répondu {r.status_code} {reason}".strip())

    def devices(self) -> list[dict]:
        return self._req("GET", "/me/player/devices").get("devices", []) or []

    def pick_device(self) -> dict | None:
        """Appareil actif, sinon celui de ce PC, sinon le premier disponible."""
        import platform
        devs = [d for d in self.devices() if not d.get("is_restricted")]
        if not devs:
            return None
        active = [d for d in devs if d.get("is_active")]
        if active:
            return active[0]
        if self.preferred:
            pref = [d for d in devs if self.preferred.lower() in (d.get("name") or "").lower()]
            if pref:
                return pref[0]
        me = platform.node().lower()
        here = [d for d in devs if me and me in (d.get("name") or "").lower()] or \
               [d for d in devs if (d.get("type") or "").lower() == "computer"]
        return (here or devs)[0]

    def _on_device(self, method: str, path: str, body: dict | None = None) -> None:
        """Commande de lecture ; sans appareil actif, on en choisit un (transfert) et on réessaie."""
        try:
            self._req(method, path, body=body)
            return
        except NoDevice:
            dev = self.pick_device()
            if not dev:
                raise
        self._req(method, path, params={"device_id": dev["id"]}, body=body)

    def _playing_on(self, device_id: str, wait: float | None = None) -> bool:
        """La lecture a-t-elle vraiment démarré sur cet appareil ? (l'API répond 204 même quand rien ne joue)"""
        time.sleep(self.verify_s if wait is None else wait)
        try:
            d = self._req("GET", "/me/player")
        except SpotifyError:
            return False
        return bool(d.get("is_playing")) and ((d.get("device") or {}).get("id") == device_id)

    def preferred_device(self) -> dict | None:
        if not self.preferred:
            return None
        want = self.preferred.lower()
        devs = [d for d in self.devices() if not d.get("is_restricted")]
        return next((d for d in devs if (d.get("name") or "").lower() == want), None) or \
            next((d for d in devs if want in (d.get("name") or "").lower()), None)

    def start(self, uri: str = "", uris: list[str] | None = None, offset: dict | None = None) -> None:
        body = {"context_uri": uri} if uri else {"uris": uris} if uris else None
        if body is not None and offset:
            body["offset"] = offset
        self.user_paused = False
        self.note = ""
        if self.preferred:
            try:
                dev = self.preferred_device()
            except SpotifyError:
                dev = None
            if dev:
                # lecture directement sur l'enceinte préférée (transfert compris), volume remonté s'il était à 0
                log.info("Spotify : lecture sur %s (%s)", dev.get("name"), dev.get("id"))
                try:
                    self._req("PUT", "/me/player/play", params={"device_id": dev["id"]}, body=body)
                    if dev.get("supports_volume", True) and int(dev.get("volume_percent") or 0) < 10:
                        try:
                            self._req("PUT", "/me/player/volume", params={"volume_percent": 50,
                                                                          "device_id": dev["id"]})
                        except SpotifyError:
                            pass
                    if self._playing_on(dev["id"]):
                        return
                    # l'enceinte n'a pas démarré : on la réveille par un transfert, puis on vérifie encore
                    self._req("PUT", "/me/player", body={"device_ids": [dev["id"]], "play": True})
                    if self._playing_on(dev["id"]):
                        return
                    log.warning("Spotify : %s n'a pas démarré la lecture", dev.get("name"))
                except SpotifyError as e:
                    log.warning("Spotify : lecture refusée sur %s : %s", dev.get("name"), e)
                self.note = f"L'enceinte {dev.get('name')} ne répond pas : je joue sur le lecteur ouvert."
                devs = [d for d in self.devices() if d["id"] != dev["id"] and not d.get("is_restricted")]
                act = [d for d in devs if d.get("is_active")] or devs
                if not act:
                    raise NoDevice("Aucun lecteur Spotify ouvert")
                self._req("PUT", "/me/player/play", params={"device_id": act[0]["id"]}, body=body)
                return
            self.note = (f"L'enceinte {self.preferred} n'est pas disponible sur Spotify (éteinte ou pas connectée) : "
                         f"je joue sur le lecteur ouvert.")
        self._on_device("PUT", "/me/player/play", body)

    def pause(self) -> None:
        self.user_paused = True                     # « coupe la musique » : pas de lecture continue derrière
        self._on_device("PUT", "/me/player/pause")

    def resume(self) -> None:
        self._on_device("PUT", "/me/player/play")

    def next(self) -> None:
        self._on_device("POST", "/me/player/next")

    def previous(self) -> None:
        self._on_device("POST", "/me/player/previous")

    def volume(self, percent: int) -> None:
        p = max(0, min(100, int(percent)))
        try:
            self._req("PUT", "/me/player/volume", params={"volume_percent": p})
        except NoDevice:
            dev = self.pick_device()
            if not dev:
                raise
            self._req("PUT", "/me/player/volume", params={"volume_percent": p, "device_id": dev["id"]})

    def continue_after(self, last: dict) -> str:
        """Fin de la musique lancée par Firmin : on enchaîne comme l'appli (artiste du dernier titre, sinon vos
        titres likés). Rien si vous avez coupé la musique."""
        if self.user_paused:
            return ""
        if last.get("artist_uri"):
            self.start(last["artist_uri"])
            return last.get("artist", "")
        return self.play_liked()

    def nudge_volume(self, delta: int) -> int:
        """« monte / baisse le son » pendant la musique : volume de l'enceinte qui joue."""
        devs = [d for d in self.devices() if d.get("is_active")]
        if not devs:
            raise NoDevice("Aucun lecteur Spotify ouvert")
        p = max(0, min(100, int(devs[0].get("volume_percent") or 0) + delta))
        self._req("PUT", "/me/player/volume", params={"volume_percent": p, "device_id": devs[0]["id"]})
        return p

    def search(self, q: str, types: str = "track,artist,playlist,album", limit: int = 5) -> dict:
        return self._req("GET", "/search", params={"q": q, "type": types, "limit": max(1, min(limit, 10))})

    def liked_uris(self, limit: int = 50) -> list[str]:
        d = self._req("GET", "/me/tracks", params={"limit": max(1, min(limit, 50))})
        return [((it or {}).get("track") or {}).get("uri") for it in d.get("items", []) or []
                if ((it or {}).get("track") or {}).get("uri")]

    def play_liked(self) -> str:
        uris = self.liked_uris()
        if not uris:
            raise SpotifyError("Vous n'avez pas encore de titres likés sur Spotify.")
        self.start(uris=uris)
        return "vos titres likés"

    def _current_track(self) -> dict:
        d = self._req("GET", "/me/player/currently-playing")
        tr = (d or {}).get("item") or {}
        if not tr.get("uri"):
            raise SpotifyError("Rien ne joue sur Spotify en ce moment.")
        return tr

    def like_current(self) -> str:
        tr = self._current_track()
        try:
            self._req("PUT", "/me/tracks", params={"ids": tr["id"]})
        except SpotifyError:
            self._req("PUT", "/me/library", params={"uris": tr["uri"]})
        return tr.get("name", "")

    def add_current_to(self, playlist: str) -> tuple[str, str]:
        from ..core.fastpath import _match_playlist
        p = self.find_playlist(playlist)
        if not p:
            raise SpotifyError(self._no_playlist(playlist))
        tr = self._current_track()
        self._req("POST", f"/playlists/{p['id']}/items", body={"uris": [tr["uri"]]})
        return tr.get("name", ""), p["name"]

    def top(self, kind: str = "artists", limit: int = 5) -> list[str]:
        d = self._req("GET", f"/me/top/{kind}", params={"limit": limit, "time_range": "short_term"})
        if kind == "artists":
            return [a.get("name", "") for a in d.get("items", []) or [] if a]
        return [f"{t.get('name', '')} de {', '.join(a.get('name', '') for a in t.get('artists', [])[:1])}"
                for t in d.get("items", []) or [] if t]

    def recent(self, limit: int = 5) -> list[str]:
        d = self._req("GET", "/me/player/recently-played", params={"limit": limit})
        out = []
        for it in d.get("items", []) or []:
            t = (it or {}).get("track") or {}
            if t.get("name"):
                out.append(f"{t['name']} de {', '.join(a.get('name', '') for a in t.get('artists', [])[:1])}")
        return out

    def find_playlist(self, wanted: str) -> dict | None:
        """Une de VOS playlists (les vôtres et celles que vous suivez), alias compris (« travail » → « focus »).
        Pas trouvée : on relit la liste (playlist créée ou renommée depuis) avant de renoncer."""
        from ..core.fastpath import _match_playlist, _plnorm
        aliases = {_plnorm(k): v for k, v in (self.settings.get("spotify.playlist_aliases", {}) or {}).items()}
        key = " ".join(w for w in _plnorm(wanted).split() if w not in ("ma", "mon", "mes", "la", "le", "playlist"))
        for fresh in (False, True):
            pls = self.playlists(ttl=0 if fresh else 300)
            p = _match_playlist(wanted, pls)
            if not p and key in aliases:
                p = _match_playlist(str(aliases[key]), pls)
            if p:
                return p
        return None

    def _no_playlist(self, wanted: str) -> str:
        names = [p["name"].strip() for p in self.playlists()][:12]
        return (f"Je ne trouve pas de playlist « {wanted} », Monsieur. "
                + (f"Vous avez : {', '.join(names)}." if names else "Vous n'avez aucune playlist."))

    def play_query(self, query: str) -> str:
        """« mets Daft Punk », « mets Get Lucky », « mets ma playlist chill » → lance et renvoie ce qui joue."""
        q = " ".join(query.split())
        if LIKED.search(q):
            return self.play_liked()
        own = re.match(r"(?i)^(?:ma|mes|mon)\s+(?:playlists?\s+)?(.+)$", q)
        if own or re.match(r"(?i)^playlist\s+", q):
            from ..core.fastpath import _match_playlist
            wanted = own.group(1) if own else re.sub(r"(?i)^playlist\s+", "", q)
            p = self.find_playlist(wanted)
            if p:
                self.start(p["uri"])
                return f"la playlist {p['name'].strip()}"
            if re.search(r"(?i)\bplaylist", q) or own:
                raise SpotifyError(self._no_playlist(wanted))   # uniquement VOS playlists, jamais une publique
        q = re.sub(r"(?i)^(?:la playlist|la chanson|le morceau|le titre|l'album|du|de la|des|de l'|de)\s+", "", q).strip()
        res = self.search(q)
        norm = lambda s: re.sub(r"[^\w]+", " ", (s or "").lower()).strip()
        artists = [a for a in (res.get("artists") or {}).get("items", []) if a]
        tracks = [t for t in (res.get("tracks") or {}).get("items", []) if t]
        playlists = [p for p in (res.get("playlists") or {}).get("items", []) if p]
        if artists and norm(artists[0].get("name")) == norm(q):
            self.start(artists[0]["uri"])
            return artists[0]["name"]
        if tracks:
            t = tracks[0]
            album = (t.get("album") or {}).get("uri")
            if album:                                   # l'album continue après le titre, comme dans l'appli
                self.start(album, offset={"uri": t["uri"]})
            else:
                self.start(uris=[t["uri"]])
            who = ", ".join(a.get("name", "") for a in t.get("artists", [])[:1])
            return f"{t.get('name', '')} de {who}" if who else t.get("name", "")
        if artists:
            self.start(artists[0]["uri"])
            return artists[0]["name"]
        if playlists:
            self.start(playlists[0]["uri"])
            return f"la playlist {playlists[0].get('name', '')}"
        raise SpotifyError(f"Rien trouvé sur Spotify pour « {q} »")

    def current(self) -> dict | None:
        """Morceau en cours : titre, artiste, pochette, progression. None si rien ne joue."""
        try:
            d = self._req("GET", "/me/player")             # morceau + appareil (« sur Firmin bureau »)
        except SpotifyError:
            d = {}
        if not d:
            return None                                  # rien ne joue (204) : pas de 2e requête
        if not d.get("item"):
            try:
                d = self._req("GET", "/me/player/currently-playing")
            except (NoDevice, SpotifyError):
                return None
        tr = (d or {}).get("item") or {}
        if not tr:
            return None
        imgs = (tr.get("album") or {}).get("images") or []
        # titre suivant : la file d'attente n'est relue qu'au changement de morceau (pas toutes les 3 s)
        if tr.get("id") and tr.get("id") != getattr(self, "_queue_for", None):
            self._queue_for, self._next = tr.get("id"), ""
            try:
                q = (self._req("GET", "/me/player/queue") or {}).get("queue") or []
                if q:
                    self._next = f"{q[0].get('name', '')} · " + ", ".join(a.get("name", "") for a in
                                                                      (q[0].get("artists") or [])[:2])
            except Exception:
                pass
        dev = (d or {}).get("device") or {}
        return {"next": getattr(self, "_next", ""), "volume": dev.get("volume_percent"),
                "artist_uri": ((tr.get("artists") or [{}])[0] or {}).get("uri", ""),
                "title": tr.get("name", ""), "artist": ", ".join(a.get("name", "") for a in tr.get("artists", [])[:2]),
                "album": (tr.get("album") or {}).get("name", ""), "cover": imgs[-1]["url"] if imgs else "",
                "progress_ms": int(d.get("progress_ms") or 0), "duration_ms": int(tr.get("duration_ms") or 0),
                "playing": bool(d.get("is_playing")), "device": ((d or {}).get("device") or {}).get("name", "")}


class SpotifyError(RuntimeError):
    pass


class NoDevice(SpotifyError):
    pass


class RateLimited(SpotifyError):
    def __init__(self, until: float):
        self.until = until
        super().__init__(limited_message(until))


def limited_message(until: float) -> str:
    import datetime as _dt
    mins = max(1, round((until - time.time()) / 60))
    when = _dt.datetime.fromtimestamp(until).strftime("%H h %M").replace(" h 00", " h")
    wait = f"{mins} minutes" if mins < 90 else f"jusqu'à {when}"
    return (f"Spotify bloque Firmin pour trop de requêtes ({wait}). Je ne peux pas lancer la musique par Spotify "
            f"d'ici là.")


def open_in_app(uri: str) -> bool:
    """Bloqué par l'API : on ouvre quand même l'appli Spotify sur la playlist (vous appuyez sur lecture)."""
    import os
    import sys
    if sys.platform != "win32" or not uri:
        return False
    try:
        os.startfile(uri)                                # spotify:playlist:… → l'appli Spotify
        return True
    except OSError:
        return False


NO_DEVICE_MSG = ("Aucun lecteur Spotify n'est ouvert. Ouvrez l'appli Spotify ou le lecteur web (open.spotify.com), "
                 "puis redemandez-moi.")


def spotify_control(ctx, action: str, query: str = "", level: int = 50):
    """Outil « spotify » : lecture directe par l'API (compte relié)."""
    from .base import ToolResult
    sp = get(ctx.services.settings)
    if not sp.connected:
        return ToolResult(False, error="Spotify n'est pas relié : lancez « firmin spotify setup » sur le PC.")
    try:
        if action == "play":
            if not query.strip():
                sp.resume()
                return ToolResult(True, {"message": "Lecture reprise."})
            what = sp.play_query(query)
            where = f" sur {sp.preferred}" if sp.preferred and not sp.note else ""
            return ToolResult(True, {"message": (sp.note + " " if sp.note else "") + f"Je lance {what}{where}.",
                                     "lance": what})
        if action in ("pause", "resume", "next", "previous"):
            getattr(sp, action)()
            return ToolResult(True, {"message": {"pause": "Pause.", "resume": "Lecture reprise.", "next": "Suivant.",
                                                 "previous": "Précédent."}[action]})
        if action == "volume":
            sp.volume(level)
            return ToolResult(True, {"message": f"Volume Spotify à {max(0, min(100, int(level)))} %."})
        if action == "liked":
            what = sp.play_liked()
            return ToolResult(True, {"message": (sp.note + " " if sp.note else "") + f"Je lance {what}.",
                                     "lance": "Titres likés"})
        if action == "like":
            name = sp.like_current()
            return ToolResult(True, {"message": f"J'ajoute {name} à vos titres likés.", "title": name})
        if action == "add_to_playlist":
            name, pl = sp.add_current_to(query)
            return ToolResult(True, {"message": f"{name} ajouté à la playlist {pl}.", "title": name})
        if action == "playlists":
            names = [p["name"].strip() for p in sp.playlists()]
            return ToolResult(True, {"message": "Vos playlists : " + ", ".join(names) + "." if names else
                                     "Vous n'avez aucune playlist.", "items": names})
        if action in ("top_artists", "top_tracks"):
            items = sp.top("artists" if action == "top_artists" else "tracks")
            what = "artistes" if action == "top_artists" else "titres"
            return ToolResult(True, {"message": f"Vos {what} du moment : " + ", ".join(items) + ".", "items": items})
        if action == "recent":
            items = sp.recent()
            return ToolResult(True, {"message": "Vos dernières écoutes : " + ", ".join(items) + ".", "items": items})
        if action == "now_playing":
            cur = sp.current()
            if not cur:
                return ToolResult(True, {"message": "Rien ne joue sur Spotify en ce moment."})
            return ToolResult(True, {"message": f"C'est {cur['title']} de {cur['artist']}.", **cur})
        return ToolResult(False, error=f"Action Spotify inconnue : {action}")
    except NoDevice:
        return ToolResult(False, error=NO_DEVICE_MSG)
    except RateLimited as e:
        if action == "play" and query.strip():
            p = _saved_match(sp, query)
            if p and open_in_app(p.get("uri", "")):
                return ToolResult(True, {"message": f"Spotify bloque mes commandes pour le moment, alors j'ouvre la "
                                                    f"playlist {p['name'].strip()} dans l'appli Spotify : appuyez "
                                                    f"sur lecture.", "lance": p["name"]})
            # playlist encore inconnue (liste jamais lue : bloqué depuis le matin) : recherche dans l'appli
            q = re.sub(r"(?i)^(?:ma|mes|mon|la)\s+(?:playlists?\s+)?|^playlist\s+", "", " ".join(query.split()))
            if q and open_in_app("spotify:search:" + q.replace(" ", "%20")):
                return ToolResult(True, {"message": f"Spotify bloque mes commandes pour le moment, alors j'ouvre la "
                                                    f"recherche « {q} » dans l'appli Spotify : choisissez et "
                                                    f"appuyez sur lecture.", "lance": q})
        return ToolResult(False, error=str(e))
    except (SpotifyError, httpx.HTTPError, RuntimeError) as e:
        return ToolResult(False, error=str(e))


def _saved_match(sp, query: str) -> dict | None:
    from ..core.fastpath import _match_playlist
    q = re.sub(r"(?i)^(?:ma|mes|mon|la)\s+(?:playlists?\s+)?|^playlist\s+", "", " ".join(query.split()))
    return _match_playlist(q, sp.saved_playlists())


def register(reg) -> None:
    from ..security.permissions import Level
    from .base import Tool, params, s
    reg.register(Tool(
        "spotify",
        "Pilote Spotify directement (compte relié) : lancer un titre, un artiste, un album ou une playlist (query), "
        "pause, reprise, suivant, précédent, volume (level 0-100), morceau en cours, titres likés (liked), liker le "
        "morceau en cours (like), l'ajouter à une playlist (add_to_playlist, query = nom de la playlist), liste des "
        "playlists, artistes / titres préférés du moment, dernières écoutes. Préférer cet outil à media_control pour "
        "la musique quand Spotify est relié.",
        params(["action"], action=s("Action", ["play", "pause", "resume", "next", "previous", "volume", "now_playing",
                                               "liked", "like", "add_to_playlist", "playlists", "top_artists",
                                               "top_tracks", "recent"]),
               query=s("Ce qu'il faut jouer (titre, artiste, « ma playlist chill »…) pour play ; nom de la playlist "
                       "pour add_to_playlist"),
               level={"type": "integer", "description": "Volume 0-100, pour volume"}),
        spotify_control, Level.SAFE, lambda a: f"Spotify : {a.get('action')} {a.get('query', '')}".strip(), "media"))


_instance: Spotify | None = None


def get(settings) -> Spotify:
    global _instance
    if _instance is None or _instance.settings is not settings:
        _instance = Spotify(settings)
    return _instance
