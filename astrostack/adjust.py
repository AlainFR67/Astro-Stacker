"""Correction d'image : étirement automatique et réglages manuels.

La correction automatique estime le ciel de fond (médiane + MAD) et applique
un étirement asinh calibré pour amener le fond à une luminosité cible.
Aucune invention : chaque valeur de sortie est une fonction déterministe
des valeurs d'entrée.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class Params:
    """Paramètres de rendu. `stretch_strength` contrôle l'étirement asinh."""

    stretch_strength: float = 1.0
    target_background: float = 0.25
    black_point: float = 0.0
    exposure: float = 1.0
    gamma: float = 1.0
    contrast: float = 0.0
    shadows: float = 0.0
    highlights: float = 0.0
    saturation: float = 1.0
    vibrance: float = 0.0
    temperature: float = 0.0
    tint: float = 0.0
    denoise: float = 0.0
    denoise_color: float = 0.0
    sharpen: float = 0.0

    def to_dict(self) -> dict:
        return vars(self).copy()

    @classmethod
    def from_dict(cls, d: dict) -> "Params":
        base = cls()
        for k, v in d.items():
            if hasattr(base, k):
                setattr(base, k, float(v))
        return base


# ------------------------------------------------------------ étirement

def background_stats(img: np.ndarray) -> tuple[float, float]:
    """Estime le niveau et la dispersion du ciel de fond (luma)."""
    luma = cv2.cvtColor(np.clip(img, 0, 1), cv2.COLOR_RGB2GRAY)
    med = float(np.median(luma))
    mad = float(np.median(np.abs(luma - med))) * 1.4826
    return med, max(mad, 1e-6)


def _channel_background(ch: np.ndarray) -> tuple[float, float]:
    med = float(np.median(ch))
    mad = float(np.median(np.abs(ch - med))) * 1.4826
    return med, max(mad, abs(med) * 0.01, 1e-6)


def _asinh(x: np.ndarray, alpha: float) -> np.ndarray:
    x = x.astype(np.float32, copy=False)
    denom = np.float32(np.arcsinh(alpha))
    return np.arcsinh(alpha * x) / denom


def solve_alpha(bg_norm: float, target: float) -> float:
    """Trouve alpha tel que l'étirement asinh amène bg_norm à `target`."""
    lo, hi = 1e-3, 1e5
    for _ in range(60):
        mid = (lo * hi) ** 0.5
        val = float(_asinh(np.array([bg_norm]), mid)[0])
        if val < target:
            lo = mid
        else:
            hi = mid
    return (lo * hi) ** 0.5


def auto_stretch(img: np.ndarray, strength: float = 1.0, target: float = 0.25) -> np.ndarray:
    """Étirement asinh calibré sur le fond de ciel, canal par canal. Déterministe."""
    img = img.astype(np.float32, copy=False)
    x = np.empty_like(img)
    for c in range(img.shape[2]):
        ch = img[:, :, c]
        med, sigma = _channel_background(ch)
        black = max(med - 2.5 * sigma, 0.0)
        white = med + 8.0 * sigma
        x[:, :, c] = np.clip((ch - black) / max(white - black, 1e-6), 0.0, 1.5)
    alpha = solve_alpha(float(np.median(x)), target) * strength
    return np.clip(_asinh(x, alpha), 0.0, 1.0)


# ------------------------------------------------------------ réglages

def _s_curve(x: np.ndarray, amount: float) -> np.ndarray:
    """Courbe en S : amount > 0 augmente le contraste, < 0 le diminue."""
    x = np.clip(x, 0.0, 1.0)
    if amount >= 0.0:
        t = amount * 0.9
        return np.clip(x - t * x * np.sin(2.0 * np.pi * x) / (2.0 * np.pi), 0.0, 1.0)
    t = -amount * 1.5
    return np.clip(x + t * (x - 0.5) * (1.0 - np.abs(2.0 * x - 1.0)), 0.0, 1.0)


def _denoise(out: np.ndarray, p: Params) -> np.ndarray:
    """Réduction de bruit déterministe : non-local means sur la luminance,
    lissage gaussien des différences de couleur (bruit chromatique)."""
    luma = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)
    if p.denoise > 0.0:
        h = 1.0 + 9.0 * p.denoise
        side = max(out.shape[:2])
        search = 21 if side >= 1500 else 11
        u8 = (np.clip(luma, 0.0, 1.0) * 255.0).round().astype(np.uint8)
        den = cv2.fastNlMeansDenoising(u8, None, h, 7, search).astype(np.float32) / 255.0
        out = out + (den - luma)[..., None]
        luma = den
    if p.denoise_color > 0.0:
        chroma = cv2.GaussianBlur(out - luma[..., None], (0, 0), 0.5 + 3.0 * p.denoise_color)
        out = luma[..., None] + chroma
    return out


def apply_adjustments(img: np.ndarray, p: Params) -> np.ndarray:
    """Applique les réglages manuels à une image étirée ([0, 1])."""
    out = np.clip(img.astype(np.float32), 0.0, 1.0)

    if p.denoise > 0.0 or p.denoise_color > 0.0:
        out = _denoise(out, p)

    if p.temperature != 0.0 or p.tint != 0.0:
        gains = np.array([1.0 + 0.25 * p.temperature,
                          1.0 + 0.10 * p.tint,
                          1.0 - 0.25 * p.temperature], dtype=np.float32)
        out = out * gains

    if p.exposure != 1.0:
        out = out * p.exposure

    if p.black_point > 0.0:
        out = np.clip((out - p.black_point) / max(1.0 - p.black_point, 1e-6), 0.0, 1.0)

    if p.gamma != 1.0:
        out = np.clip(out, 0.0, 1.0) ** (1.0 / p.gamma)

    if p.contrast != 0.0:
        out = _s_curve(out, p.contrast)

    if p.shadows != 0.0 or p.highlights != 0.0:
        luma = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)[..., None]
        sh = p.shadows * (1.0 - luma) ** 2 * (luma < 0.5)
        hl = p.highlights * luma ** 2 * (luma >= 0.5)
        out = out + sh + hl

    if p.saturation != 1.0:
        luma = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)[..., None]
        out = luma + (out - luma) * p.saturation

    if p.vibrance != 0.0:
        luma = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)[..., None]
        sat = np.abs(out - luma).max(axis=2, keepdims=True)
        boost = 1.0 + p.vibrance * (1.0 - sat)
        out = luma + (out - luma) * boost

    if p.sharpen > 0.0:
        blur = cv2.GaussianBlur(out, (0, 0), 1.2)
        out = out + p.sharpen * (out - blur)

    return np.clip(out, 0.0, 1.0)
