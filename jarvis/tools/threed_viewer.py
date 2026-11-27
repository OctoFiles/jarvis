"""3D-Modellbetrachter auf WebGL-/Three.js-Basis (laeuft im Browser).

Warum kein Ursina/Panda3D mehr? Panda3D ist als Hintergrund-Thread instabil
(SIGINT-Probleme, DLL-Konflikte, schwarze Shader auf manchen GPUs). Der Browser
dagegen rendert WebGL hardwarebeschleunigt und absolut stabil.

Architektur:
- Ein winziger lokaler HTTP-Server (ThreadingHTTPServer) serviert
  viewer.html + three.min.js aus Jarvis/data/threeviewer.
- Befehle landen in state.json (Atomic-Replace); das HTML pollt sie alle
  220 ms und baut/explodiert/isoliert die Modelle.
- Beim ersten Start oeffnet sich der Standard-Browser mit der Viewer-URL.

Ursina wird nicht mehr benoetigt.
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import socket
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import quote

from jarvis.config.settings import data_dir, workspace_dir
from jarvis.tools.safety import is_credential_path, is_dangerous_path
from jarvis.utils.logger import log

_KIND_KEYWORDS = {
    "station": ("station", "basis", "raumstation"),
    "satellite": ("satellit", "satellite", "sonde", "orbiter"),
    "drone": ("drohne", "drone", "copter", "quadro"),
}

_server = None
_server_thread: Optional[threading.Thread] = None
_port: Optional[int] = None
_borrowed = False
_browser_opened = False
_cmds: list = []
_lock = threading.Lock()


def _viewer_dir() -> Path:
    from jarvis.config.settings import data_dir

    return Path(data_dir()) / "threeviewer"


def _detect_kind(model_name: str) -> str:
    name = model_name.lower()
    for kind, words in _KIND_KEYWORDS.items():
        if any(w in words for w in (name,)) or any(w in name for w in words):
            return kind
    return "reactor"


def _write_state() -> None:
    payload = json.dumps({"cmds": list(_cmds)}, ensure_ascii=False)
    path = _serve_dir() / "state.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def _serve_dir() -> Path:
    """Quell-Ordner der Assets (data-Ordner hat Vorrang, sonst Projekt-Fallback)."""
    d = _viewer_dir()
    if (d / "viewer.html").exists():
        return d
    project_assets = Path(__file__).resolve().parent.parent / "data" / "threeviewer"
    if (project_assets / "viewer.html").exists():
        return project_assets
    d.mkdir(parents=True, exist_ok=True)
    return d


_BASE_PORT = 8765
_PORT_RANGE = 12


def _probe_viewer(port: int) -> bool:
    """Laeuft auf diesem Port bereits ein Jarvis-Viewer?"""
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/viewer.html", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False


def _probe_all_ports() -> dict:
    ports = list(range(_BASE_PORT, _BASE_PORT + _PORT_RANGE))
    results = {p: False for p in ports}
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(ports)) as pool:
            flags = list(pool.map(_probe_viewer, ports))
        for p, flag in zip(ports, flags):
            results[p] = bool(flag)
    except Exception:
        log.exception("3D-Viewer: Port-Pruefung fehlgeschlagen")
    return results


def _mesh_roots() -> list:
    roots = []
    for raw in (workspace_dir(), data_dir(), _models_lib(), _serve_dir()):
        try:
            roots.append(Path(raw).resolve())
        except (OSError, RuntimeError, TypeError):
            continue
    return roots


def _mesh_allowed(src: Path) -> Tuple[bool, str]:
    if is_dangerous_path(str(src)) or is_credential_path(str(src)):
        return False, "Zugriff verweigert: dieser Pfad darf nicht genutzt werden."
    if src.suffix.lower() not in (".glb", ".gltf"):
        return False, f"Dateityp '{src.suffix or '?'}' wird nicht unterstuetzt (.glb/.gltf)."
    for root in _mesh_roots():
        if src == root or root in src.parents:
            return True, ""
    return False, (
        f"Zugriff verweigert: '{src}' liegt ausserhalb des Arbeitsverzeichnisses "
        "oder des Modell-Ordners."
    )


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        log.exception("3D-Viewer: Browser konnte nicht geoeffnet werden")


class _ViewerHandler(http.server.SimpleHTTPRequestHandler):
    """Ohne Logging: unter pythonw ist sys.stderr None, das Default-Log
    wuerde sonst JEDEN Request abschiessen (leere Antwort im Browser)."""

    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def _ensure_server() -> Optional[int]:
    global _server, _server_thread, _port, _borrowed
    if _server is not None or _borrowed:
        return _port
    serve_dir = _serve_dir()
    if not (serve_dir / "viewer.html").exists():
        log.warning("3D-Viewer: viewer.html fehlt in %s", serve_dir)
        return None

    # Fester Port bevorzugen, damit alte Tabs/Bookmarks weiter funktionieren.
    probed = _probe_all_ports()
    for port in range(_BASE_PORT, _BASE_PORT + _PORT_RANGE):
        if probed.get(port):
            _borrowed = True
            _port = port
            log.info("3D-Viewer laeuft bereits auf Port %d (wird wiederverwendet)", port)
            return port
        handler = functools.partial(
            _ViewerHandler, directory=str(serve_dir))
        try:
            _server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
            break
        except OSError:
            _server = None
            continue
    if _server is None:
        log.warning("3D-Viewer: kein freier Port im Bereich %d-%d",
                    _BASE_PORT, _BASE_PORT + _PORT_RANGE - 1)
        return None
    _port = _server.server_address[1]
    _server_thread = threading.Thread(target=_server.serve_forever, daemon=True)
    _server_thread.start()
    log.info("3D-Viewer Server laeuft auf http://127.0.0.1:%d/viewer.html", _port)
    return _port


def _models_lib() -> Path:
    from jarvis.config.settings import data_dir

    p = Path(data_dir()) / "models"
    p.mkdir(parents=True, exist_ok=True)
    return p


def show_model(model_name: str, mesh_path: str = "") -> Tuple[bool, str]:
    global _browser_opened
    serve_dir = _serve_dir()
    if not (serve_dir / "viewer.html").exists():
        return (False, "3D-Viewer Dateien fehlen (viewer.html).")
    if not (serve_dir / "three.min.js").exists():
        return (False, "3D-Viewer Dateien fehlen (three.min.js).")

    # Auto-Discovery: liegt zur Modellbezeichnung eine .glb/.gltf im
    # models-Ordner, wird sie automatisch genutzt.
    if not mesh_path:
        lib = _models_lib()
        for ext in (".glb", ".gltf"):
            cand = lib / (model_name.lower() + ext)
            if cand.exists():
                mesh_path = str(cand)
                break

    kind = _detect_kind(model_name)
    mesh_url = None
    if mesh_path and mesh_path.lower().endswith((".glb", ".gltf")):
        try:
            src = Path(mesh_path).resolve()
        except (OSError, RuntimeError):
            return (False, f"3D-Modelldatei nicht gefunden: {mesh_path}")
        allowed, why = _mesh_allowed(src)
        if not allowed:
            return (False, why)
        if not src.is_file():
            return (False, f"3D-Modelldatei nicht gefunden: {mesh_path}")
        models_dir = serve_dir / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        try:
            from jarvis.tools.glb_parser import extract_meshes
            parsed = extract_meshes(str(src), out_dir=str(models_dir))
            json_name = src.stem + "_model.json"
            (models_dir / json_name).write_text(
                json.dumps(parsed), encoding="utf-8")
        except Exception as exc:
            log.warning("GLB-Parsing fehlgeschlagen: %s", exc)
            return (False, f"Konnte 3D-Modell nicht lesen: {exc}")
        kind = "glb"
        mesh_url = f"/models/{quote(json_name, safe='')}"

    port = _ensure_server()
    if port is None:
        return (False, "3D-Viewer Server konnte nicht gestartet werden.")
    with _lock:
        cmd = {"op": "build", "kind": kind}
        if mesh_url:
            cmd["mesh"] = mesh_url
        _cmds.append(cmd)
        try:
            _write_state()
        except Exception as exc:
            log.warning("3D-Viewer Status konnte nicht geschrieben werden: %s", exc)
            return (False, "3D-Viewer Befehl fehlgeschlagen.")
    url = f"http://127.0.0.1:{port}/viewer.html?v={int(time.time())}"
    threading.Thread(target=_open_browser, args=(url,), daemon=True).start()
    if kind == "glb":
        return (True, f"3D-Modell '{model_name}' geladen. Kamera wird automatisch "
                      f"angepasst. Sag 'zerlege das Modell' zum Auseinandernehmen "
                      f"oder 'isoliere <Teilname>'. Viewer: {url}")
    return (True, f"Modell '{model_name}' geladen. Verfuegbar: Reaktor, "
                  f"Raumstation, Satellit, Drohne. Sag 'zerlege das Modell' "
                  f"zum Explodieren. Viewer: {url}")


def explode_model(factor: float = 1.0) -> Tuple[bool, str]:
    if _server is None and not _borrowed:
        return (False, "Kein Modell geladen.")
    with _lock:
        _cmds.append({"op": "explode", "factor": float(factor)})
        _write_state()
    return (True, f"Explosion Faktor {factor:.1f} angewendet.")


def hide_part(part_name: str) -> Tuple[bool, str]:
    if _server is None and not _borrowed:
        return (False, "Kein Modell geladen.")
    with _lock:
        _cmds.append({"op": "hide", "part": part_name})
        _write_state()
    return (True, f"Teil '{part_name}' ausgeblendet.")


def isolate_part(part_name: str) -> Tuple[bool, str]:
    if _server is None and not _borrowed:
        return (False, "Kein Modell geladen.")
    with _lock:
        _cmds.append({"op": "isolate", "part": part_name})
        _write_state()
    return (True, f"Nur '{part_name}' sichtbar.")


def close_viewer() -> Tuple[bool, str]:
    global _server, _server_thread, _browser_opened, _borrowed
    if _server is not None or _borrowed:
        with _lock:
            _cmds.append({"op": "close"})
            try:
                _write_state()
            except Exception:
                pass
        if _server is not None:
            try:
                _server.shutdown()
            except Exception:
                pass
            try:
                _server.server_close()
            except Exception:
                pass
        if _server_thread is not None:
            try:
                _server_thread.join(timeout=2)
            except RuntimeError:
                pass
    _server = None
    _server_thread = None
    _borrowed = False
    _browser_opened = False
    _cmds.clear()
    return (True, "3D-Viewer geschlossen.")
