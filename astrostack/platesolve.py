"""Résolution astrométrique via l'API de nova.astrometry.net.

Principe déterministe : les positions des étoiles détectées sur la photo sont
comparées au catalogue d'étoiles réelles ; le service renvoie les coordonnées
du centre du champ et les objets célestes qu'il contient. Rien n'est inventé.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import requests

BASE = "https://nova.astrometry.net/api"
POLL_SECONDS = 5
TIMEOUT_SECONDS = 300


@dataclass
class SolveResult:
    ra: float | None = None
    dec: float | None = None
    radius: float | None = None
    pixscale: float | None = None
    objects: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    job_id: int | None = None


class PlateSolveError(Exception):
    pass


def _post(session: requests.Session, url: str, data: dict) -> dict:
    try:
        r = session.post(url, data=data, timeout=60)
    except requests.RequestException as exc:
        raise PlateSolveError(f"Réseau injoignable ({exc.__class__.__name__})") from exc
    try:
        return r.json()
    except ValueError as exc:
        raise PlateSolveError(f"Réponse illisible du service ({r.status_code})") from exc


def _get(session: requests.Session, url: str) -> dict:
    try:
        r = session.get(url, timeout=60)
    except requests.RequestException as exc:
        raise PlateSolveError(f"Réseau injoignable ({exc.__class__.__name__})") from exc
    try:
        return r.json()
    except ValueError as exc:
        raise PlateSolveError(f"Réponse illisible du service ({r.status_code})") from exc


def solve_image(image_path: str, api_key: str, progress=None) -> SolveResult:
    """Envoie l'image, attend la résolution, renvoie calibrage + objets."""
    s = requests.Session()

    def say(msg):
        if progress:
            progress(msg)

    if not api_key:
        raise PlateSolveError("Clé API manquante : crée un compte gratuit sur nova.astrometry.net")

    say("Connexion au service…")
    resp = _post(s, f"{BASE}/login", {"request-json": json.dumps({"apikey": api_key})})
    if resp.get("status") != "success":
        raise PlateSolveError("Connexion refusée : clé API invalide ?")
    sess = resp["session"]

    say("Envoi de l'image…")
    try:
        with open(image_path, "rb") as fh:
            r = s.post(
                f"{BASE}/upload",
                data={"request-json": json.dumps(
                    {"session": sess, "publicly_visible": "n",
                     "allow_commercial_use": "n"})},
                files={"file": fh},
                timeout=120,
            )
    except requests.RequestException as exc:
        raise PlateSolveError(f"Envoi impossible ({exc.__class__.__name__})") from exc
    try:
        up = r.json()
    except ValueError as exc:
        raise PlateSolveError("Réponse illisible après l'envoi") from exc
    if up.get("status") != "success":
        raise PlateSolveError(f"Envoi refusé : {up.get('errormessage', up.get('status'))}")
    subid = up["subid"]

    say("Résolution astrométrique en cours (1 à 3 min)…")
    jobid = None
    deadline = time.time() + TIMEOUT_SECONDS
    while time.time() < deadline:
        sub = _get(s, f"{BASE}/submissions/{subid}")
        jobs = sub.get("jobs") or []
        if jobs:
            jobid = jobs[0]
            job = _get(s, f"{BASE}/jobs/{jobid}")
            status = job.get("status")
            if status == "success":
                break
            if status == "failure":
                raise PlateSolveError(
                    "Résolution échouée : pas assez d'étoiles reconnaissables, "
                    "ou un champ trop étroit pour ce service.")
        time.sleep(POLL_SECONDS)
    else:
        raise PlateSolveError("Délai dépassé : le service n'a pas répondu à temps.")

    say("Lecture du résultat…")
    cal = _get(s, f"{BASE}/jobs/{jobid}/calibration/")
    ann = _get(s, f"{BASE}/jobs/{jobid}/annotations/")
    return SolveResult(
        ra=cal.get("ra"),
        dec=cal.get("dec"),
        radius=cal.get("radius"),
        pixscale=cal.get("pixscale"),
        objects=list(ann.get("objects") or []),
        tags=[t["name"] for t in (ann.get("tags") or []) if isinstance(t, dict) and t.get("name")],
        job_id=jobid,
    )
