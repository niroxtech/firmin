from .base import Tool, ToolContext, ToolRegistry, ToolResult


def register_all(reg: ToolRegistry, settings=None) -> ToolRegistry:
    from . import (browser, claude_code, file_tools, memory_tools, pc_tools, quick_info, system_tools, weather, web)
    for mod in (memory_tools, file_tools, system_tools, pc_tools, web, weather, quick_info, claude_code):
        mod.register(reg)
    browser.register(reg, settings)
    if settings is not None and str(settings.get("spotify.client_id", "") or "").strip():
        from . import spotify               # pilotage direct de Spotify, seulement une fois l'appli Spotify déclarée
        spotify.register(reg)
    return reg


__all__ = ["Tool", "ToolContext", "ToolRegistry", "ToolResult", "register_all"]
