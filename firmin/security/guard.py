"""Garde-fous : bac à sable des chemins et classification des commandes."""
from __future__ import annotations

import re
from pathlib import Path


class PathDenied(PermissionError):
    pass


class PathGuard:
    """N'autorise que les chemins situés sous les racines configurées (anti-évasion par .. et liens)."""

    def __init__(self, roots: list[Path]):
        self.roots = [Path(r).resolve() for r in roots]

    def resolve(self, raw: str | Path, must_exist: bool = False) -> Path:
        if raw is None or str(raw).strip() == "":
            raise PathDenied("Chemin vide")
        p = Path(str(raw)).expanduser()
        if not p.is_absolute():
            if not self.roots:
                raise PathDenied("Aucun dossier autorisé n'est configuré")
            p = self.roots[0] / p
        p = p.resolve()
        if not any(p == r or r in p.parents for r in self.roots):
            raise PathDenied(f"Accès refusé hors des dossiers autorisés : {p}")
        if must_exist and not p.exists():
            raise FileNotFoundError(f"Introuvable : {p}")
        return p

    def is_allowed(self, raw: str | Path) -> bool:
        try:
            self.resolve(raw)
            return True
        except PathDenied:
            return False


# Commandes interdites, même avec autorisation (destruction système / données).
FORBIDDEN_PATTERNS = [
    r"\bformat(\.com)?\s+[a-z]:", r"\bdiskpart\b", r"\bbcdedit\b", r"\bvssadmin\b.*\bdelete\b",
    r"\bcipher\s+/w", r"\bmkfs(\.\w+)?\b", r"\bdd\s+if=.*\bof=/dev/", r"rm\s+-rf\s+/(\s|$)",
    r"\bwbadmin\b.*\bdelete\b", r"\bsdelete\b", r":\(\)\s*\{\s*:\|:&\s*\};:",
    r"\breg(\.exe)?\s+delete\s+hk(lm|ey_local_machine)", r"\bclear-disk\b", r"\bformat-volume\b",
    r"\bset-mppreference\b.*-disable", r"\bnetsh\s+advfirewall\s+set\s+.*state\s+off",
]

# Commandes sensibles : niveau 3 (autorisation explicite).
SENSITIVE_PATTERNS = [
    r"\bdel\b", r"\berase\b", r"\brd\b", r"\brmdir\b", r"\bremove-item\b", r"\brm\b", r"\bshutdown\b",
    r"\brestart-computer\b", r"\bstop-computer\b", r"\breg(\.exe)?\s+(add|delete|import)\b", r"\bset-itemproperty\b.*hk",
    r"\btaskkill\b", r"\bstop-process\b", r"\bnet\s+user\b", r"\bicacls\b", r"\btakeown\b", r"\bschtasks\b",
    r"\binvoke-webrequest\b", r"\biwr\b", r"\bcurl\b", r"\bwget\b", r"\binvoke-expression\b", r"\biex\b",
    r"\bstart-bitstransfer\b", r"\bsend-mailmessage\b", r"\bcertutil\b", r"\bpowershell\b.*-enc",
    r"\bsc(\.exe)?\s+(delete|config|stop)\b", r"\bset-executionpolicy\b", r"\bmove-item\b", r"\bmove\b",
    r"\bcopy-item\b.*-recurse", r"\brobocopy\b.*/(mir|purge)", r"\bgit\s+push\b", r"\bpip\s+install\b",
    r"\bwinget\s+(install|uninstall)\b", r"\bchoco\b", r"\bformat\b", r">\s*[^\s]",
]


def classify_command(command: str) -> str:
    """Renvoie 'forbidden', 'sensitive' ou 'standard'."""
    c = command.lower()
    if any(re.search(p, c) for p in FORBIDDEN_PATTERNS):
        return "forbidden"
    if any(re.search(p, c) for p in SENSITIVE_PATTERNS):
        return "sensitive"
    return "standard"
