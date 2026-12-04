"""Chargement et enregistrement d'images (PNG / JPEG / TIFF 8 et 16 bits).

OpenCV est utilisé car il gère nativement le RGB 16 bits, contrairement à PIL
qui écrête silencieusement les valeurs > 255 lors des conversions.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


def list_images(directory: str | Path) -> list[Path]:
    directory = Path(directory)
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )


def load_image(path: str | Path) -> np.ndarray:
    """Charge une image en float32 HxWx3 RGB, valeurs dans [0, 1]."""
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
