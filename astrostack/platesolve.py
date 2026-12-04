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
    last = None
    for _ in range(3):
        try:
            r = session.post(url, data=data, timeout=(10, 60))
        except requests.RequestException as exc:
            last = PlateSolveError(f"Réseau injoignable ({exc.__class__.__name__})")
            time.sleep(2)
            continue
        try:
            return r.json()
        except ValueError:
            snippet = (r.text or "")[:120].replace("\n", " ")
            last = PlateSolveError(f"Réponse illisible du service ({r.status_code}) : {snippet!r}")
            time.sleep(2)
            continue
    raise last


def _get(session: requests.Session, url: str) -> dict:
    try:
        r = session.get(url, timeout=(10, 60))
    except requests.RequestException as exc:
        raise PlateSolveError(f"Réseau injoignable ({exc.__class__.__name__})") from exc
    try:
        return r.json()
    except ValueError as exc:
        snippet = (r.text or "")[:120].replace("\n", " ")
        raise PlateSolveError(f"Réponse illisible du service ({r.status_code}) : {snippet!r}") from exc


def _get(session: requests.Session, url: str) -> dict:
    try:
        r = session.get(url, timeout=(10, 60))
    except requests.RequestException as exc:
        raise PlateSolveError(f"Réseau injoignable ({exc.__class__.__name__})") from exc
    try:
        return r.json()
    except ValueError as exc:
        raise PlateSolveError(f"Réponse illisible du service ({r.status_code})") from exc


def _get_retry(session: requests.Session, url: str, attempts: int = 4) -> dict:
    last = None
    for i in range(attempts):
        try:
            return _get(session, url)
        except PlateSolveError as exc:
            last = exc
            time.sleep(3)
    raise last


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
    net_failures = 0
    while time.time() < deadline:
        try:
            sub = _get(s, f"{BASE}/submissions/{subid}")
            job = None
            jobs = sub.get("jobs") or []
            if jobs:
                jobid = jobs[0]
                job = _get(s, f"{BASE}/jobs/{jobid}")
        except PlateSolveError:
            net_failures += 1
            say(f"Réseau instable, nouvelle tentative ({net_failures})…")
            time.sleep(POLL_SECONDS)
            continue
        net_failures = 0
        if job is not None:
            status = job.get("status")
            if status == "success":
                break
            if status == "failure":
                raise PlateSolveError(
                    "Résolution échouée : pas assez d'étoiles reconnaissables, "
                    "ou un champ trop étroit pour ce service.")
        time.sleep(POLL_SECONDS)
    else:
        raise PlateSolveError(
            f"Délai dépassé (file d'attente longue ou réseau instable). "
            f"La résolution continue peut-être sur le site : "
            f"nova.astrometry.net, submission {subid}.")

    say("Lecture du résultat…")
    cal = _get_retry(s, f"{BASE}/jobs/{jobid}/calibration/")

    say("Recherche des objets catalogués…")
    items: list = []
    for _ in range(12):
        ann = _get_retry(s, f"{BASE}/jobs/{jobid}/annotations/") or {}
        items = ann.get("annotations") or []
        if items:
            break
        time.sleep(5)

    STELLAR_TYPES = {"hd", "tycho2"}

    def names_from(entries, skip_stellar):
        out = []
        for it in entries:
            if not isinstance(it, dict):
                continue
            if skip_stellar and it.get("type") in STELLAR_TYPES:
                continue
            for n in it.get("names") or ([it["name"]] if it.get("name") else []):
                if n not in out:
                    out.append(n)
        return out

    obj_names = names_from(items, skip_stellar=True)
    if not obj_names:
        obj_names = names_from(items, skip_stellar=False)[:10]
    if not obj_names:
        try:
            info = _get_retry(s, f"{BASE}/jobs/{jobid}/info/")
            obj_names = list(info.get("objects_in_field") or [])[:10]
        except PlateSolveError:
            pass

    tags = [n for it in items if isinstance(it, dict)
            for n in (it.get("names") or [])]
    return SolveResult(
        ra=cal.get("ra"),
        dec=cal.get("dec"),
        radius=cal.get("radius"),
        pixscale=cal.get("pixscale"),
        objects=obj_names,
        tags=tags,
        job_id=jobid,
    )
