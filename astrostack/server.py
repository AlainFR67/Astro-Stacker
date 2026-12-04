"""Serveur web local : empilement + réglages en direct.

Usage : python -m astrostack serve
"""

from __future__ import annotations

import base64
import logging
import os
import threading
import time
import traceback
from pathlib import Path

import cv2
import numpy as np
from flask import Flask, jsonify, request, send_from_directory

from . import io as image_io
from . import __version__
from .adjust import Params, apply_adjustments, auto_stretch
from .core import stack_directory
from .io import list_images

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
PREVIEW_MAX = 1400
ADJUST_CROP_FRAC = 1.0 / 3.0
ADJUST_PREVIEW_MAX = 900

app = Flask(__name__, static_folder=None)


class _QuietPolling(logging.Filter):
    """Le front-end sonde /api/status ~1×/s : ces lignes noient le journal."""

    def filter(self, record):
        return "/api/status" not in record.getMessage()


logging.getLogger("werkzeug").addFilter(_QuietPolling())

_state = {
    "linear": None,          # image empilée, avant étirement (float32 [0,1])
    "stretched": None,       # après étirement asinh
    "crop": None,            # carré central (1/3 de la largeur) de stretched, pour l'aperçu des réglages
    "params": Params(),
    "job": {"running": False, "pct": 0, "message": "", "error": None, "report": [],
            "updated_at": None, "phase_started": None},
    "solve": {"running": False, "message": "", "error": None, "result": None},
}
_lock = threading.Lock()


def _set_job(**kw):
    with _lock:
        _state["job"].update(kw)


def _set_solve(**kw):
    with _lock:
        _state["solve"].update(kw)


def _downscale(img: np.ndarray, max_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    scale = min(1.0, max_side / max(h, w))
    if scale < 1.0:
        img = cv2.resize(img, (int(round(w * scale)), int(round(h * scale))),
                         interpolation=cv2.INTER_AREA)
    return img


def _center_crop(img: np.ndarray, frac: float = ADJUST_CROP_FRAC) -> np.ndarray:
    h, w = img.shape[:2]
    side = max(1, int(w * frac))
    x0 = (w - side) // 2
    y0 = max(0, min((h - side) // 2, h - side))
    return img[y0:y0 + side, x0:x0 + side].copy()


def _refresh_crop():
    with _lock:
        _state["crop"] = _center_crop(_state["stretched"]) if _state["stretched"] is not None else None


def _preview_jpeg(img: np.ndarray, quality: int = 88, max_side: int = PREVIEW_MAX) -> str:
    img = _downscale(img, max_side)
    ok, buf = cv2.imencode(".jpg", (np.clip(img[:, :, ::-1], 0, 1) * 255.0).astype(np.uint8),
                           [cv2.IMWRITE_JPEG_QUALITY, quality])
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()


def _run_stack(lights: str, darks: str | None, flats: str | None):
    try:
        last_message = {"text": None}

        def progress(pct, message=""):
            now = time.time()
            new_phase = message != last_message["text"]
            last_message["text"] = message
            _set_job(pct=int(pct), message=message, updated_at=now,
                     phase_started=now if new_phase else _state["job"].get("phase_started"))

        linear, report = stack_directory(lights, darks, flats, progress=progress)
        stretched = auto_stretch(linear, strength=1.0)
        with _lock:
            _state["linear"] = linear
            _state["stretched"] = stretched
            _state["crop"] = _center_crop(stretched)
            _state["params"] = Params()
            _state["job"].update(running=False, pct=100, message="Terminé",
                                 error=None, report=report)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        _set_job(running=False, pct=0, message="", error=str(exc))


@app.get("/")
def index():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    mobile = "true" if os.environ.get("ASTROSTACK_MOBILE") else "false"
    return html.replace("{{VERSION}}", __version__).replace("{{MOBILE}}", mobile)


@app.get("/<path:filename>")
def static_files(filename):
    return send_from_directory(WEB_DIR, filename)


def _browse_root() -> Path:
    for candidate in ("/storage/emulated/0", "/sdcard", str(Path.home())):
        p = Path(candidate)
        if p.is_dir():
            return p
    return Path("/")


@app.get("/api/browse")
def api_browse():
    raw = request.args.get("path", "").strip()
    if raw:
        path = Path(raw).expanduser().resolve()
    else:
        path = _browse_root()
    if not path.is_dir():
        return jsonify(error="Dossier introuvable"), 400
    entries = []
    try:
        children = sorted(path.iterdir(), key=lambda c: c.name.lower())
    except PermissionError:
        return jsonify(error="Accès refusé à ce dossier"), 403
    for child in children:
        if child.name.startswith(".") or not child.is_dir():
            continue
        try:
            n_images = len(list_images(child))
        except OSError:
            n_images = 0
        entries.append({"name": child.name, "path": str(child), "images": n_images})
    return jsonify(path=str(path),
                   parent=str(path.parent) if path.parent != path else None,
                   entries=entries)


@app.get("/api/count")
def api_count():
    raw = request.args.get("path", "").strip()
    path = Path(raw).expanduser().resolve() if raw else None
    if not path or not path.is_dir():
        return jsonify(error="Dossier introuvable"), 400
    try:
        count = len(list_images(path))
    except OSError:
        count = 0
    return jsonify(count=count)


@app.post("/api/stack")
def api_stack():
    data = request.get_json(force=True)
    lights = data.get("lights", "").strip()
    if not lights or not Path(lights).is_dir():
        return jsonify(error="Dossier des poses (lights) introuvable"), 400
    if _state["job"]["running"]:
        return jsonify(error="Un empilement est déjà en cours"), 409
    _set_job(running=True, pct=0, message="Démarrage...", error=None, report=[],
             updated_at=time.time(), phase_started=time.time())
    threading.Thread(target=_run_stack, args=(lights, data.get("darks"), data.get("flats")),
                     daemon=True).start()
    return jsonify(ok=True)


@app.get("/api/status")
def api_status():
    with _lock:
        return jsonify(_state["job"])


@app.post("/api/adjust")
def api_adjust():
    if _state["stretched"] is None:
        return jsonify(error="Aucune image empilée"), 400
    p = Params.from_dict(request.get_json(force=True))
    _state["params"] = p
    crop = _state["crop"]
    if crop is None:
        crop = _center_crop(_state["stretched"])
    return jsonify(preview=_preview_jpeg(apply_adjustments(crop, p), quality=85,
                                         max_side=ADJUST_PREVIEW_MAX))


@app.post("/api/auto")
def api_auto():
    if _state["linear"] is None:
        return jsonify(error="Aucune image empilée"), 400
    stretched = auto_stretch(_state["linear"], strength=1.0)
    _state["stretched"] = stretched
    _refresh_crop()
    _state["params"] = Params()
    return jsonify(preview=_preview_jpeg(stretched), params=_state["params"].to_dict())


@app.post("/api/reset")
def api_reset():
    if _state["linear"] is None:
        return jsonify(error="Aucune image empilée"), 400
    _state["stretched"] = auto_stretch(_state["linear"], strength=1.0)
    _refresh_crop()
    _state["params"] = Params()
    return jsonify(preview=_preview_jpeg(_state["stretched"]), params=_state["params"].to_dict())


@app.post("/api/stretch")
def api_stretch():
    if _state["linear"] is None:
        return jsonify(error="Aucune image empilée"), 400
    data = request.get_json(force=True)
    strength = float(data.get("strength", 1.0))
    _state["stretched"] = auto_stretch(_state["linear"], strength=strength)
    _refresh_crop()
    _state["params"].stretch_strength = strength
    return jsonify(preview=_preview_jpeg(_state["stretched"]))


@app.post("/api/export")
def api_export():
    if _state["stretched"] is None:
        return jsonify(error="Aucune image empilée"), 400
    data = request.get_json(force=True)
    out_path = Path(data.get("path", "")).expanduser()
    if not out_path.name:
        return jsonify(error="Chemin de sortie manquant"), 400
    fmt = out_path.suffix.lower()
    if fmt not in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        return jsonify(error="Format non pris en charge (PNG, TIFF ou JPEG)"), 400
    if not out_path.parent.is_dir():
        return jsonify(error=f"Dossier de destination introuvable : {out_path.parent}"), 400
    p = _state["params"]
    full = apply_adjustments(_state["stretched"], p)
    try:
        if fmt in (".tif", ".tiff"):
            full_16 = (np.clip(full, 0, 1) * 65535).round().astype(np.uint16)
            cv2.imwrite(str(out_path), full_16[:, :, ::-1])
        else:
            image_io.save_image(out_path, full)
    except (OSError, cv2.error) as exc:
        return jsonify(error=f"Écriture impossible : {exc}"), 500
    return jsonify(ok=True, path=str(out_path))


def _run_solve(api_key: str):
    try:
        try:
            from .platesolve import solve_image
        except ModuleNotFoundError as exc:
            missing = getattr(exc, "name", None) or "requests"
            _set_solve(running=False, message="",
                       error=f"Dépendance manquante : {missing}. Installe-la avec : pip install {missing}")
            return

        _set_solve(message="Préparation de l'image…")
        import tempfile
        Path(tempfile.gettempdir()).mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as fh:
            preview_path = fh.name
        image_io.save_image(preview_path, _state["stretched"])
        result = solve_image(
            preview_path, api_key,
            progress=lambda msg: _set_solve(message=msg),
        )
        Path(preview_path).unlink(missing_ok=True)
        _set_solve(running=False, message="Identifié", result=result.__dict__)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        _set_solve(running=False, message="", error=str(exc))


@app.post("/api/identify")
def api_identify():
    if _state["stretched"] is None:
        return jsonify(error="Aucune image empilée"), 400
    api_key = (request.get_json(force=True).get("api_key") or "").strip()
    if not api_key:
        return jsonify(error="Clé API manquante (nova.astrometry.net)"), 400
    if _state["solve"]["running"]:
        return jsonify(error="Une identification est déjà en cours"), 409
    _set_solve(running=True, message="Démarrage…", error=None, result=None)
    threading.Thread(target=_run_solve, args=(api_key,), daemon=True).start()
    return jsonify(ok=True)


@app.get("/api/identify/status")
def api_identify_status():
    with _lock:
        return jsonify(_state["solve"])


def main(port: int = 5001) -> None:
    print(f"AstroStack v{__version__} : http://127.0.0.1:{port}  (Ctrl+C pour arrêter)")
    try:
        app.run(host="127.0.0.1", port=port, debug=False)
    except OSError as exc:
        import errno

        if exc.errno == errno.EADDRINUSE:
            print(f"\nERREUR : le port {port} est déjà occupé (Video2audio ou une")
            print("autre session d'AstroStack tourne peut-être déjà). Essayez :")
            print(f"  python -m astrostack serve --port {port + 1}")
            raise SystemExit(1)
        raise


if __name__ == "__main__":
    main()
