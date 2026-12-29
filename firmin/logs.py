"""Journalisation applicative (fichiers tournants + console)."""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_configured = False
_handlers: list[logging.Handler] = []

NIVEAUX = {"DEBUG": "DÉBOGAGE", "INFO": "INFO", "WARNING": "ATTENTION", "ERROR": "ERREUR", "CRITICAL": "CRITIQUE"}


class _FrenchFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record.niveau = NIVEAUX.get(record.levelname, record.levelname)
        return super().format(record)


def setup_logging(logs_dir: Path, level: str = "INFO") -> None:
    global _configured
    if _configured:
        return
    logs_dir.mkdir(parents=True, exist_ok=True)
    fmt = _FrenchFormatter("%(asctime)s %(niveau)-9s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(level)
    fh = RotatingFileHandler(logs_dir / "firmin.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    # stdout et non stderr : PowerShell affiche sinon chaque ligne d'info comme une erreur (NativeCommandError)
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(ch)
    _handlers[:] = [fh, ch]
    _protect()
    for noisy in ("httpx", "httpx2", "httpcore", "huggingface_hub", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True


def restore_logging() -> None:
    """Certaines bibliothèques (speechbrain, modèles de voix…) reconfigurent la journalisation à leur import
    (`dictConfig`, `basicConfig(force=True)`) : nos journaux disparaissaient alors en silence. On les remet."""
    root = logging.getLogger()
    for h in _handlers:
        if h not in root.handlers:
            root.addHandler(h)
    if _handlers and root.level > logging.INFO:
        root.setLevel(logging.INFO)
    for name, lg in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(lg, logging.Logger) and (name == "firmin" or name.startswith("firmin.")):
            lg.disabled = False


def _protect() -> None:
    import logging.config as lc
    if getattr(lc.dictConfig, "_firmin", False):
        return
    orig_dict, orig_basic = lc.dictConfig, logging.basicConfig

    def dict_config(config, *a, **k):
        try:
            return orig_dict(config, *a, **k)
        finally:
            restore_logging()

    def basic_config(*a, **k):
        try:
            return orig_basic(*a, **k)
        finally:
            restore_logging()
    dict_config._firmin = True  # type: ignore[attr-defined]
    lc.dictConfig = dict_config
    logging.basicConfig = basic_config
