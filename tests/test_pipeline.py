"""Test du pipeline sur des images synthétiques.

Vérifie que :
1. l'alignement retrouve la rotation/translation injectée ;
2. l'empilement améliore le rapport signal/bruit (~sqrt(N)) ;
3. les pixels aberrants (satellites simulés) sont rejetés ;
4. l'auto-étirement amène le fond à la luminosité cible ;
5. les réglages manuels restent déterministes.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import cv2
import numpy as np

from astrostack.adjust import Params, apply_adjustments, auto_stretch, background_stats
from astrostack.core import estimate_alignment, stack_directory
from astrostack.io import save_image

RNG = np.random.default_rng(42)
H = W = 512
N_FRAMES = 12


def make_scene() -> np.ndarray:
    """Champ stellaire synthétique : ciel + étoiles + galaxie faible."""
    img = np.full((H, W, 3), 0.004, dtype=np.float32)
    img[:, :, 2] *= 1.1

    for _ in range(120):
        x, y = RNG.uniform(0, W), RNG.uniform(0, H)
        flux = RNG.uniform(0.02, 0.6)
        sigma = RNG.uniform(0.7, 1.4)
        xx, yy = np.meshgrid(np.arange(W), np.arange(H))
        psf = np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * sigma ** 2))
        img += (psf * flux)[..., None] * np.array([1.0, 0.98, 0.95], dtype=np.float32)

    xx, yy = np.meshgrid(np.arange(W), np.arange(H))
    galaxy = 0.00035 * np.exp(-((xx - 350) ** 2 / (2 * 18 ** 2) + (yy - 160) ** 2 / (2 * 9 ** 2)))
    img += galaxy[..., None] * np.array([1.0, 0.9, 0.75], dtype=np.float32)
    return img


def make_frame(scene: np.ndarray, angle_deg: float, dx: float, dy: float) -> np.ndarray:
    """Applique translation + rotation, ajoute bruit, pixels chauds et satellite."""
    m = cv2.getRotationMatrix2D((W / 2, H / 2), angle_deg, 1.0)
    m[0, 2] += dx
    m[1, 2] += dy
    warped = cv2.warpAffine(scene, m, (W, H), flags=cv2.INTER_LINEAR, borderValue=0)
    frame = warped + RNG.normal(0, 0.004, scene.shape).astype(np.float32)

    hot = RNG.integers(0, H, 30), RNG.integers(0, W, 30)
    frame[hot] = np.clip(frame[hot] + 0.5, 0, None)

    if RNG.random() < 0.5:
        x0, y0 = RNG.integers(0, W - 80), RNG.integers(0, H - 20)
        frame[y0:y0 + 2, x0:x0 + 80] = np.clip(frame[y0:y0 + 2, x0:x0 + 80] + 0.4, 0, None)
    return np.clip(frame, 0.0, 1.0)


def star_sharpness(img: np.ndarray) -> float:
    """Largeur moyenne des 20 étoiles les plus brillantes (plus petit = plus net)."""
    from astrostack.core import detect_stars

    gray = cv2.cvtColor(np.clip(img, 0, 1), cv2.COLOR_RGB2GRAY)
    pts = detect_stars(gray, n_max=20)
    widths = []
    for x, y in pts:
        xi, yi = int(round(x)), int(round(y))
        if 6 < xi < W - 6 and 6 < yi < H - 6:
            patch = gray[yi - 6:yi + 7, xi - 6:xi + 7]
            prof = patch.max(axis=0)
            peak = prof.max()
            widths.append(float(np.sum(prof > peak / 2.0)))
    return float(np.mean(widths)) if widths else 999.0


def galaxy_snr(img: np.ndarray) -> float:
    """SNR de la galaxie faible vs le fond."""
    patch = img[160 - 14:160 + 14, 350 - 14:350 + 14, 0]
    sky = img[300:400, 60:160, 0]
    return float((patch.mean() - sky.mean()) / max(sky.std(), 1e-9))


def test_alignment_recovers_transform():
    scene = make_scene()
    frame = make_frame(scene, angle_deg=3.0, dx=7.0, dy=-4.0)
    ref_gray = cv2.cvtColor(scene, cv2.COLOR_RGB2GRAY)
    mov_gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    res = estimate_alignment(ref_gray, mov_gray)
    assert res.method == "triangles", f"méthode: {res.method}"
    assert res.n_matches >= 5, f"seulement {res.n_matches} correspondances"
    angle = float(np.degrees(np.arctan2(res.matrix[1, 0], res.matrix[0, 0])))
    assert abs(angle - 3.0) < 0.3, f"angle retrouvé {angle:.2f}° au lieu de 3°"


def test_stacking_improves_snr():
    scene = make_scene()
    with tempfile.TemporaryDirectory() as tmp:
        lights = Path(tmp) / "lights"
        lights.mkdir()
        for i in range(N_FRAMES):
            ang = RNG.uniform(-2, 2)
            frame = make_frame(scene, angle_deg=ang, dx=RNG.uniform(-10, 10), dy=RNG.uniform(-10, 10))
            save_image(lights / f"frame_{i:02d}.png", frame)

        single = make_frame(scene, angle_deg=0.0, dx=0.0, dy=0.0)
        stacked, report = stack_directory(lights)

        assert len(report) == N_FRAMES
        assert all(r["method"] in ("triangles", "phase", "identity", "référence") for r in report)

        snr_before = galaxy_snr(single)
        snr_after = galaxy_snr(stacked)
        gain = snr_after / max(snr_before, 1e-6)
        assert gain > 1.8, f"gain SNR trop faible : {gain:.2f} (attendu ~{np.sqrt(N_FRAMES):.1f})"

        sharp = star_sharpness(stacked)
        assert sharp < 5.5, f"étoiles empilées floues : largeur {sharp:.1f}px"


def test_stacking_rejects_satellites():
    scene = make_scene()
    with tempfile.TemporaryDirectory() as tmp:
        lights = Path(tmp) / "lights"
        lights.mkdir()
        for i in range(N_FRAMES):
            frame = make_frame(scene, angle_deg=0.0, dx=0.0, dy=0.0)
            if i < 2:
                frame[100:102, 50:200] = 0.9
            save_image(lights / f"frame_{i:02d}.png", frame)
        stacked, _ = stack_directory(lights)
        trace = stacked[101, 60:190, 0].max()
        assert trace < 0.2, f"trace satellite non rejetée : {trace:.2f}"


def test_auto_stretch_hits_target():
    scene = make_scene()
    stretched = auto_stretch(scene, strength=1.0, target=0.25)
    bg, _ = background_stats(stretched)
    assert abs(bg - 0.25) < 0.06, f"fond après étirement : {bg:.3f} (cible 0.25)"


def test_adjustments_deterministic():
    img = auto_stretch(make_scene())
    p = Params(exposure=1.4, gamma=1.1, contrast=0.3, saturation=1.3, temperature=0.2)
    out1 = apply_adjustments(img, p)
    out2 = apply_adjustments(img, p)
    assert out1.shape == img.shape
    assert np.allclose(out1, out2, atol=1e-6), "les réglages ne sont pas déterministes"
    assert out1.max() <= 1.0 and out1.min() >= 0.0


def test_raw_cr2_decode_and_stack():
    """Test du décodage RAW avec un vrai fichier, si fourni via ASTROSTACK_RAW_SAMPLE."""
    import os
    import shutil

    sample = os.environ.get("ASTROSTACK_RAW_SAMPLE", "")
    if not sample or not Path(sample).exists():
        import pytest

        pytest.skip("ASTROSTACK_RAW_SAMPLE non défini : pas de fichier RAW de test")

    from astrostack.io import list_images, load_image

    with tempfile.TemporaryDirectory() as tmp:
        lights = Path(tmp) / "lights"
        lights.mkdir()
        for i in range(3):
            shutil.copy(sample, lights / f"IMG_{i:02d}.CR2")
        assert len(list_images(lights)) == 3
        frame = load_image(lights / "IMG_00.CR2")
        assert frame.dtype == np.float32 and frame.ndim == 3 and frame.shape[2] == 3
        stacked, report = stack_directory(lights)
        assert len(report) == 3
        stretched = auto_stretch(stacked)
        bg, _ = background_stats(stretched)
        assert abs(bg - 0.25) < 0.06


def test_raw_without_decoder_gives_clear_error():
    """Sans rawpy ni dcraw, le message indique comment installer un décodeur."""
    import pytest

    import astrostack.io as image_io

    try:
        import rawpy  # noqa: F401

        pytest.skip("rawpy est installé : le repli dcraw n'est pas testé")
    except ImportError:
        pass

    backup = image_io.shutil.which
    image_io.shutil.which = lambda name: None
    try:
        with pytest.raises(IOError, match="pkg install libraw"):
            image_io.load_image("inexistant.cr2")
    finally:
        image_io.shutil.which = backup


def test_denoise_reduces_noise_preserves_luma():
    """Le filtre réduit le bruit haute fréquence sans changer la luminance moyenne."""
    rng = np.random.default_rng(11)
    base = np.tile(np.linspace(0.2, 0.5, 200, dtype=np.float32), (200, 1))[..., None]
    img = np.repeat(base, 3, axis=2)
    noise = rng.normal(0.0, 0.05, img.shape).astype(np.float32)
    noisy = np.clip(img + noise, 0.0, 1.0)

    p = Params()
    p.denoise = 0.7
    p.denoise_color = 0.7
    out = apply_adjustments(noisy, p)

    def hf_std(a):
        blur = cv2.GaussianBlur(a, (0, 0), 1.0)
        return float((a - blur).std())

    assert hf_std(out) < hf_std(noisy) * 0.7
    luma_in = cv2.cvtColor(noisy, cv2.COLOR_RGB2GRAY).mean()
    luma_out = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY).mean()
    assert abs(luma_out - luma_in) < 0.02
    assert np.array_equal(out, apply_adjustments(noisy, p))

    off = apply_adjustments(noisy, Params())
    assert np.array_equal(off, np.clip(noisy, 0.0, 1.0))
