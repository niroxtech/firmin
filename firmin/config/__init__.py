"""Configuration centralisée de Firmin.

Ordre de priorité : valeurs par défaut (default.toml) < <FIRMIN_HOME>/config.toml < variables
d'environnement FIRMIN__SECTION__CLE (ex. FIRMIN__LLM__CHAT_MODEL=qwen3:8b).
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_FILE = Path(__file__).with_name("default.toml")


def default_home() -> Path:
    env = os.environ.get("FIRMIN_HOME")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Firmin"
    return Path.home() / ".firmin"


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _coerce(value: str, current: Any) -> Any:
    if isinstance(current, bool):
        return value.lower() in {"1", "true", "yes", "oui", "on"}
    if isinstance(current, int):
        return int(value)
    if isinstance(current, float):
        return float(value)
    if isinstance(current, list):
        return [v.strip() for v in value.split(",") if v.strip()]
    return value


def _env_overrides(data: dict) -> dict:
    out = copy.deepcopy(data)
    for key, value in os.environ.items():
        if not key.startswith("FIRMIN__"):
            continue
        parts = [p.lower() for p in key[len("FIRMIN__"):].split("__")]
        node = out
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = _coerce(value, node.get(parts[-1], ""))
    return out


@dataclass
class Settings:
    data: dict
    home: Path

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def section(self, name: str) -> dict:
        return self.get(name, {}) or {}

    # Chemins dérivés
    @property
    def db_path(self) -> Path:
        return self.home / "firmin.db"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def workspace(self) -> Path:
        return self.home / "workspace"

    @property
    def voices_dir(self) -> Path:
        return self.home / "voices"

    @property
    def user_config_path(self) -> Path:
        return self.home / "config.toml"

    def allowed_roots(self) -> list[Path]:
        roots = []
        for raw in self.get("security.allowed_roots", []):
            raw = raw.replace("{home}", str(self.home))
            roots.append(Path(raw).expanduser().resolve())
        return roots

    def update_user_config(self, updates: dict) -> None:
        """Enregistre des surcharges dans config.toml (écriture TOML minimale)."""
        current = {}
        if self.user_config_path.exists():
            current = tomllib.loads(self.user_config_path.read_text(encoding="utf-8"))
        merged = deep_merge(current, updates)
        self.user_config_path.write_text(dump_toml(merged), encoding="utf-8")
        self.data = deep_merge(self.data, updates)


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_key(k: str) -> str:
    """Clé nue si possible, sinon entre guillemets (« chambre parents », « séjour »…)."""
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else _toml_value(k)


def dump_toml(data: dict, prefix: str = "") -> str:
    lines: list[str] = []
    scalars = {k: v for k, v in data.items() if not isinstance(v, dict)}
    tables = {k: v for k, v in data.items() if isinstance(v, dict)}
    if prefix and scalars:
        lines.append(f"[{prefix}]")
    for k, v in scalars.items():
        lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
    if scalars:
        lines.append("")
    for k, v in tables.items():
        lines.append(dump_toml(v, f"{prefix}.{_toml_key(k)}" if prefix else _toml_key(k)))
    return "\n".join(lines)


USER_CONFIG_TEMPLATE = """# Vos réglages Firmin. Ajoutez ici uniquement les clés à modifier.
# Référence complète : firmin/config/default.toml
# Exemple :
# [llm]
# chat_model = "qwen3:8b"
"""


def load_settings(home: Path | None = None) -> Settings:
    home = Path(home) if home else default_home()
    home.mkdir(parents=True, exist_ok=True)
    data = tomllib.loads(DEFAULT_FILE.read_text(encoding="utf-8"))
    user_file = home / "config.toml"
    if user_file.exists():
        data = deep_merge(data, tomllib.loads(user_file.read_text(encoding="utf-8")))
    else:
        user_file.write_text(USER_CONFIG_TEMPLATE, encoding="utf-8")
    data = _env_overrides(data)
    s = Settings(data=data, home=home)
    for d in (s.logs_dir, s.workspace, s.voices_dir):
        d.mkdir(parents=True, exist_ok=True)
    return s
