"""Chargement et enregistrement d'images (PNG / JPEG / TIFF 8 et 16 bits).

OpenCV est utilisé car il gère nativement le RGB 16 bits, contrairement à PIL
qui écrête silencieusement les valeurs > 255 lors des conversions.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

RAW_EXTENSIONS = {
    ".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".orf",
    ".rw2", ".pef", ".srw", ".kdc", ".dcr",
}
SUPPORTED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp",
} | RAW_EXTENSIONS


def list_images(directory: str | Path) -> list[Path]:
    directory = Path(directory)
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )


def load_image(path: str | Path) -> np.ndarray:
    """Charge une image en float32 HxWx3 RGB, valeurs dans [0, 1].

    Les formats RAW (CR2, NEF, ARW, DNG…) sont décodés en 16 bits linéaire
    via rawpy (LibRaw) ou dcraw, sans retouche automatique.
    """
    path = Path(path)
    if path.suffix.lower() in RAW_EXTENSIONS:
        return _load_raw(path)
    data = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if data is None:
        raise IOError(f"Impossible de lire {path}")
    if data.ndim == 2:
        data = np.stack([data] * 3, axis=-1)
    elif data.shape[2] == 4:
        data = cv2.cvtColor(data, cv2.COLOR_BGRA2BGR)
    if data.dtype == np.uint8:
        arr = data.astype(np.float32) / 255.0
    else:
        arr = data.astype(np.float32) / 65535.0
    return arr[:, :, ::-1].copy()


def _read_ppm(path: Path) -> np.ndarray | None:
    """Lit un PPM (P6) 16 bits gros-boutisten en BGR float32, sans OpenCV."""
    try:
        with path.open("rb") as f:
            if f.readline().strip() != b"P6":
                return None
            line = f.readline()
            while line.startswith(b"#"):
                line = f.readline()
            width, height = map(int, line.split())
            if int(f.readline()) != 65535:
                return None
            raw = f.read(width * height * 6)
        if len(raw) < width * height * 6:
            return None
        data = np.frombuffer(raw, dtype=">u2").reshape(height, width, 3).astype(np.float32)
        return data / 65535.0  # le PPM est déjà en RGB, convention de retour de _load_raw
    except Exception:
        return None


def _decode_with_dcraw(exe: str, path: Path) -> tuple[np.ndarray | None, str]:
    """Décode via dcraw : TIFF (lu par OpenCV) puis repli PPM brut. Retourne (image, diagnostic)."""
    Path(tempfile.gettempdir()).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        work = tmp / path.name
        shutil.copy(path, work)
        for args, ext in ((["-T", "-4", "-o", "0"], ".tiff"), (["-4", "-o", "0"], ".ppm")):
            result = subprocess.run(
                [exe, *args, str(work)],
                capture_output=True, text=True, cwd=str(tmp),
            )
            # dcraw ajoute l'extension à la fin du nom au lieu de remplacer celle du fichier
            candidates = [Path(str(work) + ext), work.with_suffix(ext)]
            candidates += sorted(tmp.glob("*" + ext))
            out = next((c for c in candidates if c.exists() and c.stat().st_size > 0), None)
            if out is None:
                continue
            if ext == ".tiff":
                data = cv2.imread(str(out), cv2.IMREAD_UNCHANGED)
                if data is not None:
                    if data.ndim == 2:
                        data = np.stack([data] * 3, axis=-1)
                    arr = data.astype(np.float32)
                    arr /= 65535.0 if data.dtype == np.uint16 else 255.0
                    return arr[:, :, ::-1].copy(), ""
            else:
                ppm = _read_ppm(out)
                if ppm is not None:
                    return ppm, ""
        files = sorted(p.name for p in tmp.iterdir())
        detail = result.stderr.strip() or result.stdout.strip() or f"code {result.returncode}"
        return None, f"{detail} ; fichiers produits : {files or 'aucun'}"


def _load_raw(path: Path) -> np.ndarray:
    """Décode un RAW en linéaire 16 bits : rawpy d'abord, dcraw ensuite."""
    try:
        import rawpy
    except ImportError:
        rawpy = None

    if rawpy is not None:
        with rawpy.imread(str(path)) as raw:
            rgb = raw.postprocess(
                gamma=(1, 1),
                no_auto_bright=True,
                use_camera_wb=False,
                use_auto_wb=False,
                output_color=rawpy.ColorSpace.raw,
                output_bps=16,
            )
        return rgb.astype(np.float32) / 65535.0

    exe = os.environ.get("ASTROSTACK_DCRAW") or shutil.which("dcraw_emu") or shutil.which("dcraw")
    if exe:
        arr, diag = _decode_with_dcraw(exe, path)
        if arr is not None:
            return arr
        raise IOError(f"Décodage RAW impossible pour {path.name} : {diag[:200]}")

    raise IOError(
        f"Format RAW non pris en charge ({path.suffix}). Installe un décodeur : "
        "'pip install rawpy' (ordinateur) ou 'pkg install libraw' (Termux)."
    )


def save_image(path: str | Path, img: np.ndarray) -> None:
    """Enregistre une image float32 [0, 1] en 16 bits (PNG/TIFF) ou 8 bits (JPEG)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img = np.clip(img, 0.0, 1.0)
    bgr = img[:, :, ::-1]
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg", ".bmp", ".webp"):
        out = (bgr * 255.0).round().astype(np.uint8)
        cv2.imwrite(str(path), out, [cv2.IMWRITE_JPEG_QUALITY, 95])
    else:
        out = (bgr * 65535.0).round().astype(np.uint16)
        cv2.imwrite(str(path), out)
