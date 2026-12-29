"""Audit matériel local (CPU, RAM, GPU, disque, audio) pour choisir des modèles adaptés."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None


def _run(cmd: list[str], timeout: float = 8.0) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def detect_gpus() -> list[dict]:
    gpus: list[dict] = []
    if shutil.which("nvidia-smi"):
        out = _run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free,driver_version",
                    "--format=csv,noheader,nounits"])
        for line in out.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 3:
                gpus.append({"name": parts[0], "vendor": "nvidia", "vram_gb": round(float(parts[1]) / 1024, 1),
                             "free_gb": round(float(parts[2]) / 1024, 1),
                             "driver": parts[3] if len(parts) > 3 else ""})
    if not gpus and sys.platform == "win32":
        ps = ("Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion | "
              "ConvertTo-Json -Compress")
        out = _run(["powershell", "-NoProfile", "-Command", ps])
        try:
            data = json.loads(out) if out else []
            data = data if isinstance(data, list) else [data]
            for d in data:
                name = d.get("Name") or ""
                vendor = "amd" if "AMD" in name or "Radeon" in name else "intel" if "Intel" in name else "other"
                # AdapterRAM est plafonné à 4 Go (entier 32 bits) : valeur indicative seulement.
                vram = round((d.get("AdapterRAM") or 0) / 1024 ** 3, 1)
                gpus.append({"name": name, "vendor": vendor, "vram_gb": vram, "approximate": True,
                             "driver": d.get("DriverVersion", "")})
        except (ValueError, AttributeError):
            pass
    return gpus


def detect_audio() -> dict:
    try:
        import sounddevice as sd  # type: ignore
    except Exception as e:
        return {"available": False, "error": f"sounddevice/PortAudio indisponible ({e.__class__.__name__}: {e})"}
    try:
        devs = sd.query_devices()
        out = []
        for i, d in enumerate(devs):
            out.append({"index": i, "name": d["name"], "inputs": d["max_input_channels"],
                        "outputs": d["max_output_channels"], "default_samplerate": d["default_samplerate"]})
        return {"available": True, "devices": out, "default": list(sd.default.device)}
    except Exception as e:
        return {"available": False, "error": str(e)}


def audit_hardware(home: Path | None = None, include_audio: bool = True) -> dict[str, Any]:
    info: dict[str, Any] = {
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "cpu": platform.processor() or platform.machine(),
        "cpu_cores_logical": os.cpu_count(),
    }
    if psutil:
        vm = psutil.virtual_memory()
        info["ram_gb"] = round(vm.total / 1024 ** 3, 1)
        info["ram_free_gb"] = round(vm.available / 1024 ** 3, 1)
        info["cpu_cores_physical"] = psutil.cpu_count(logical=False)
    target = home or Path.home()
    try:
        du = shutil.disk_usage(target if target.exists() else Path.home())
        info["disk_free_gb"] = round(du.free / 1024 ** 3, 1)
    except OSError:
        info["disk_free_gb"] = None
    info["gpus"] = detect_gpus()
    info["ollama_installed"] = bool(shutil.which("ollama"))
    info["ffmpeg_installed"] = bool(shutil.which("ffmpeg"))
    if include_audio:
        info["audio"] = detect_audio()
    return info
