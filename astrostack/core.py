"""Calibration, alignement par les étoiles et empilement.

Toutes les opérations sont déterministes : détection de blobs lumineux,
appariement de triangles d'étoiles (invariants de longueurs de côtés,
comme DeepSkyStacker/Siril), estimation affine robuste (RANSAC) puis
empilement avec rejet sigma pour éliminer satellites et rayures cosmiques.
"""

from __future__ import annotations

import itertools
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .io import list_images, load_image


@dataclass
class AlignResult:
    matrix: np.ndarray | None
    n_stars_ref: int
    n_stars_mov: int
    n_matches: int
    method: str


# ---------------------------------------------------------------- calibration

def master_dark(dark_dir: str | Path) -> np.ndarray | None:
    paths = list_images(dark_dir) if dark_dir else []
    if not paths:
        return None
    frames = [load_image(p) for p in paths]
    return np.median(np.stack(frames), axis=0)


def master_flat(flat_dir: str | Path) -> np.ndarray | None:
    paths = list_images(flat_dir) if flat_dir else []
    if not paths:
        return None
    frames = [load_image(p) for p in paths]
    m = np.median(np.stack(frames), axis=0)
    m = np.median(m, axis=(0, 1), keepdims=True)
    return m / np.maximum(m, 1e-6)


def calibrate(light: np.ndarray, dark: np.ndarray | None, flat: np.ndarray | None) -> np.ndarray:
    out = light
    if dark is not None:
        out = np.maximum(out - dark, 0.0)
    if flat is not None:
        out = out / flat
    return out


# ------------------------------------------------------------- détection

def detect_stars(gray: np.ndarray, n_max: int = 30) -> np.ndarray:
    """Détecte les étoiles (blobs lumineux) et renvoie les N plus brillantes.

    gray : float32 2D dans [0, 1]. Renvoie un tableau (n, 2) de coordonnées (x, y).
    """
    med = float(np.median(gray))
    mad = float(np.median(np.abs(gray - med))) * 1.4826
    threshold = med + max(10.0 * mad, 0.02)
    mask = (gray > threshold).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    n_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    h, w = gray.shape
    stars = []
    for i in range(1, n_labels):
        x, y, bw, bh, area = stats[i]
        if area < 2 or bw > w * 0.1 or bh > h * 0.1 or area > mask.size * 5e-4:
            continue
        ys, xs = np.nonzero(labels == i)
        weights = gray[ys, xs]
        cx = float((xs * weights).sum() / weights.sum())
        cy = float((ys * weights).sum() / weights.sum())
        stars.append((cx, cy, float(weights.max())))
    stars.sort(key=lambda s: -s[2])
    return np.array([(s[0], s[1]) for s in stars[:n_max]], dtype=np.float64)


# ---------------------------------------------------------- appariement

def _triangles(points: np.ndarray):
    """Triangles invariant par rotation/échelle : (invariant, sommets ordonnés)."""
    n = len(points)
    for i, j, k in itertools.combinations(range(n), 3):
        p = points[[i, j, k]]
        d = np.array([
            np.linalg.norm(p[1] - p[2]),
            np.linalg.norm(p[0] - p[2]),
            np.linalg.norm(p[0] - p[1]),
        ])
        order = np.argsort(-d, kind="stable")
        q = p[order]
        s = d[order]
        yield (s[1] / s[0], s[2] / s[0]), q


def match_stars(ref_pts: np.ndarray, mov_pts: np.ndarray, tol: float = 0.01) -> tuple[np.ndarray, np.ndarray]:
    """Apparie les étoiles entre deux images via les invariants de triangles."""
    from scipy.spatial import cKDTree

    ref_inv = np.array([inv for inv, _ in _triangles(ref_pts)])
    ref_vtx = np.array([v for _, v in _triangles(ref_pts)])
    if len(ref_inv) == 0:
        return np.empty((0, 2)), np.empty((0, 2))
    tree = cKDTree(ref_inv)
    votes: dict[tuple[float, float], tuple] = {}
    for inv, q in _triangles(mov_pts):
        dist, idx = tree.query(inv, distance_upper_bound=tol)
        if not np.isfinite(dist):
            continue
        for a in range(3):
            key = tuple(np.round(ref_vtx[idx][a], 1))
            votes.setdefault(key, (ref_vtx[idx][a], q[a]))
    if len(votes) < 3:
        return np.empty((0, 2)), np.empty((0, 2))
    pairs = list(votes.values())
    return np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])


# ------------------------------------------------------------- alignement

def estimate_alignment(ref_gray: np.ndarray, mov_gray: np.ndarray) -> AlignResult:
    """Estime la transformation affine (mov -> ref) entre deux poses."""
    ref_pts = detect_stars(ref_gray)
    mov_pts = detect_stars(mov_gray)
    h, w = ref_gray.shape

    if len(ref_pts) >= 3 and len(mov_pts) >= 3:
        src, dst = match_stars(mov_pts, ref_pts)
        if len(src) >= 3:
            matrix, inliers = cv2.estimateAffinePartial2D(
                src, dst, method=cv2.RANSAC,
                ransacReprojThreshold=max(2.0, min(h, w) * 0.002),
                maxIters=10000,
            )
            if matrix is not None and np.all(np.isfinite(matrix)) \
                    and inliers is not None and int(inliers.sum()) >= 3:
                scale = float(np.sqrt(abs(np.linalg.det(matrix[:, :2]))))
                if 0.5 <= scale <= 2.0:
                    return AlignResult(matrix, len(ref_pts), len(mov_pts), int(inliers.sum()), "triangles")

    # Repli : corrélation de phase (translation uniquement)
    try:
        shift, _ = cv2.phaseCorrelate(ref_gray.astype(np.float64), mov_gray.astype(np.float64))
        matrix = np.array([[1.0, 0.0, shift[0]], [0.0, 1.0, shift[1]]])
        return AlignResult(matrix, len(ref_pts), len(mov_pts), 0, "phase")
    except cv2.error:
        return AlignResult(None, len(ref_pts), len(mov_pts), 0, "none")


# ------------------------------------------------------------- empilement

class Stacker:
    """Empilement mémoire-sûr : les poses alignées sont stockées sur disque
    (memmap uint16) et combinées par bandes avec rejet sigma."""

    def __init__(self, shape: tuple[int, int, int], n_frames: int, k_sigma: float = 3.0):
        self.h, self.w, self.c = shape
        self.n_frames = n_frames
        self.k_sigma = k_sigma
        Path(tempfile.gettempdir()).mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.NamedTemporaryFile(suffix=".dat", delete=False)
        self.store = np.memmap(self._tmp.name, dtype=np.uint16, mode="w+",
                               shape=(n_frames, self.h, self.w, self.c))

    def set_frame(self, index: int, frame: np.ndarray) -> None:
        self.store[index] = np.clip(frame * 65535.0, 0, 65535).astype(np.uint16)

    def flush(self) -> None:
        self.store.flush()

    def stack(self, progress=None) -> np.ndarray:
        """Deux passes par bandes : moyenne/écart-type puis rejet sigma."""
        band = max(1, (1 << 22) // (self.w * self.c))
        out = np.zeros((self.h, self.w, self.c), dtype=np.float32)
        for y0 in range(0, self.h, band):
            y1 = min(y0 + band, self.h)
            data = self.store[:, y0:y1].astype(np.float32) / 65535.0
            mean = data.mean(axis=0)
            if self.n_frames >= 5:
                std = data.std(axis=0)
                keep = np.abs(data - mean) <= self.k_sigma * np.maximum(std, 1e-5)
                total = np.where(keep, data, 0.0).sum(axis=0)
                count = keep.sum(axis=0).astype(np.float32)
                out[y0:y1] = np.where(count > 0, total / np.maximum(count, 1.0), mean)
            else:
                out[y0:y1] = np.median(data, axis=0)
            if progress:
                progress(int(100 * y1 / self.h))
        self._cleanup()
        return out

    def _cleanup(self) -> None:
        try:
            del self.store
            Path(self._tmp.name).unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def _fmt_duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    if seconds < 90:
        return f"~{seconds} s"
    minutes = seconds // 60
    if minutes < 90:
        return f"~{minutes} min"
    return f"~{minutes // 60} h {minutes % 60:02d}"


def stack_directory(
    lights_dir: str | Path,
    darks_dir: str | Path | None = None,
    flats_dir: str | Path | None = None,
    progress=None,
) -> tuple[np.ndarray, list[dict]]:
    """Pipeline complet : calibration, alignement, empilement.

    Renvoie (image empilée float32 [0, 1], rapport d'alignement par pose).
    """
    paths = list_images(lights_dir)
    if not paths:
        raise ValueError(f"Aucune image trouvée dans {lights_dir}")

    dark = master_dark(darks_dir) if darks_dir else None
    flat = master_flat(flats_dir) if flats_dir else None

    t0 = time.monotonic()

    def _eta(done_poses: int) -> str:
        if done_poses < 1:
            return ""
        avg = (time.monotonic() - t0) / done_poses
        remaining = (len(paths) - done_poses) * avg
        return f" · {_fmt_duration(remaining)} restantes"

    first = load_image(paths[0])
    if dark is not None or flat is not None:
        first = calibrate(first, dark, flat)
    ref_gray = cv2.cvtColor(np.clip(first, 0, 1), cv2.COLOR_RGB2GRAY)

    stacker = Stacker(first.shape, len(paths))
    report = []

    def _report(i, pct, res):
        report.append({"file": Path(paths[i]).name, "stars_ref": res.n_stars_ref,
                       "stars_mov": res.n_stars_mov, "matches": res.n_matches,
                       "method": res.method})
        if progress:
            progress(pct, f"Pose {i + 1}/{len(paths)} : {res.n_matches} étoiles appariées ({res.method}){_eta(i + 1)}")

    res = AlignResult(np.eye(2, 3, dtype=np.float64), 0, 0, 0, "identity")
    stacker.set_frame(0, first)
    if progress:
        progress(0, f"Pose 1/{len(paths)} : image de référence (les suivantes seront alignées dessus)")
    report.append({"file": Path(paths[0]).name, "stars_ref": 0,
                   "stars_mov": 0, "matches": 0, "method": "référence"})

    for i, p in enumerate(paths[1:], start=1):
        if progress:
            progress(int(90 * i / len(paths)),
                     f"Pose {i + 1}/{len(paths)} : décodage et analyse…{_eta(i)}")
        mov = calibrate(load_image(p), dark, flat)
        mov = np.clip(mov, 0.0, 1.0)
        mov_gray = cv2.cvtColor(mov, cv2.COLOR_RGB2GRAY)
        res = estimate_alignment(ref_gray, mov_gray)
        if res.matrix is None:
            res = AlignResult(np.eye(2, 3, dtype=np.float64), res.n_stars_ref, res.n_stars_mov, 0, "identity")
        aligned = cv2.warpAffine(mov, res.matrix, (stacker.w, stacker.h),
                                 flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT,
                                 borderValue=0)
        stacker.set_frame(i, aligned)
        _report(i, int(90 * (i + 1) / len(paths)), res)

    stacker.flush()
    stacked = stacker.stack(
        progress=lambda pct: progress(90 + int(pct * 0.10), f"Empilement final : {pct} %")
        if progress else None,
    )
    stacked = np.clip(stacked, 0.0, 1.0)
    return stacked, report
