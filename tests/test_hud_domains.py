"""Chaque outil (et donc chaque réponse rapide) fait plonger le globe vers un domaine."""
import re
from pathlib import Path

HUD = Path(__file__).resolve().parents[1] / "firmin" / "ui" / "static" / "hud.js"


def _mapped() -> set[str]:
    js = HUD.read_text(encoding="utf-8")
    block = js[js.index("const NODES = ["):js.index("].map((n, i, a)")]
    names: set[str] = set()
    for arr in re.findall(r"tools: \[([^\]]*)\]", block):
        names |= set(re.findall(r'"([a-z_]+)"', arr))
    return names | {"list_apps", "open_url"}           # alias de nodeFor


def test_every_tool_has_a_hud_domain(sv):
    tools = set(sv.tools.tools)
    assert len(tools) > 30
    missing = set(tools) - _mapped()
    assert not missing, f"Sans plongée sur le globe : {sorted(missing)}"
    assert {"spotify"} <= _mapped()
