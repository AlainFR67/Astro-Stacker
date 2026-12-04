# 🔭 AstroStacker

Application d'astrophotographie : **alignement, empilement et correction** de poses
du ciel profond, avec interface web locale. Aucune IA générative : chaque pixel du
résultat est calculé de façon déterministe à partir des poses originales.

## Fonctionnement

1. **Calibration** (optionnelle) — soustraction des darks, division par les flats.
2. **Alignement** — détection des étoiles, appariement par invariants de triangles
   (comme DeepSkyStacker / Siril), transformation affine robuste (RANSAC).
   Repli sur corrélation de phase si moins de 3 étoiles.
3. **Empilement** — moyenne avec rejet sigma (élimine satellites et pixels chauds).
   Le signal utile s'additionne, le bruit ne croît qu'en √N : c'est ce qui fait
   ressortir la nébulosité et les galaxies.
4. **Correction automatique** — estimation du ciel de fond (médiane + MAD) et
   étirement asinh calibré pour amener le fond à la luminosité cible.
5. **Réglages manuels** — curseurs en direct : exposition, gamma, contraste,
   ombres, hautes lumières, point noir, saturation, vibrance, température,
   teinte, réduction du bruit (non-local means), bruit coloré, netteté.
6. **Identification de l'objet** (optionnel) — le service [nova.astrometry.net](https://nova.astrometry.net)
   compare les positions des étoiles de ta photo au **catalogue d'étoiles réel**
   (mesures Gaia/Tycho) et en déduit la portion de ciel photographiée : coordonnées
   AD/Dec, échelle et noms des objets visibles (M31, M42…). Il faut un compte
   gratuit sur le site pour obtenir une **clé API**, à coller dans la section
   « 3 · Identifier ». Nécessite internet ; l'image n'est envoyée qu'à ce service.
7. **Export** — bouton « Exporter… » : un explorateur de dossiers permet de
   choisir la destination, avec nom de fichier et format au choix
   (PNG 16 bits, TIFF 16 bits ou JPEG 8 bits), pleine résolution.

## Installation

### Sur Android, sans Termux (APK)

Une application Android autonome (Python embarqué, aucun terminal requis) est
téléchargeable ici :
[`apk/AstroStacker-v1.3.6-arm64.apk`](apk/AstroStacker-v1.3.6-arm64.apk) — ou
[lien de téléchargement direct](https://github.com/AlainFR67/Astro-Stacker/raw/main/apk/AstroStacker-v1.3.6-arm64.apk).
À partager telle quelle : installer (autoriser « Installer des apps
inconnues » pour le navigateur/fichier), puis au premier lancement accorder la
permission « Tous les fichiers » quand Android la demande. L'application
démarre son serveur localement et ouvre l'interface toute seule, sur le port
5001. L'export des images écrit dans le dossier choisi via l'explorateur.

### Sur ordinateur (Python)

```bash
pip install -r requirements.txt
pip install rawpy        # optionnel : lecture des RAW (CR2, NEF, ARW, DNG…)
```

Sur Termux, le décodage RAW passe par LibRaw au lieu de rawpy :
`pkg install libraw` (fournit `dcraw_emu`, utilisé automatiquement).
L'identification des objets nécessite internet et une clé API gratuite
de nova.astrometry.net (section « 3 · Identifier » de l'interface).

### Sur Android avec Termux (alternative)

```bash
pkg update
pkg install python git python-numpy python-scipy
pkg install x11-repo        # OpenCV vit dans le dépôt x11 de Termux
pkg update
pkg install opencv opencv-python
pip install flask
termux-setup-storage        # autorise l'accès à la galerie
termux-wake-lock            # évite la mise en veille pendant l'empilement
git clone https://github.com/AlainFR67/Astro-Stacker.git
cd Astro-Stacker
python -m astrostack serve
```

Ouvre ensuite **http://127.0.0.1:5001** dans le navigateur du téléphone. Les photos
du téléphone sont accessibles sous `/storage/emulated/0/DCIM/…`. Les photos
téléphone sont en JPEG 8 bits : ça fonctionne, mais un import en TIFF/PNG 16 bits
donne de meilleurs résultats.

## Utilisation

### Interface web (recommandée)

```bash
python -m astrostack serve
```

Ouvre **http://127.0.0.1:5001** — indique le dossier de tes poses (lights), les
dossiers darks/flats si tu en as, clique **Empiler**, puis ajuste les curseurs
et exporte le résultat.

Le port par défaut est **5001** pour ne pas entrer en conflit avec Video2audio
(qui utilise le 5000) : les deux applications peuvent tourner en même temps.
Pour changer : `python -m astrostack serve --port 5002`.

### Ligne de commande

```bash
python -m astrostack stack ./lights -o resultat.png
python -m astrostack stack ./lights -o resultat.png --darks ./darks --flats ./flats
python -m astrostack stack ./lights -o lineaire.png --no-stretch   # image linéaire brute
```

## Conseils pratiques

- Utilise des poses en **PNG ou TIFF** (16 bits si possible) ; le JPEG (8 bits,
  compressé avec pertes) limite ce que l'empilement peut révéler.
- Formats d'entrée : **PNG, TIFF (16 bits), JPEG**, et les **RAW d'appareils photo**
  (CR2/CR3 Canon, NEF Nikon, ARW Sony, DNG, RAF, ORF…) décodés en 16 bits
  **linéaire** sans retouche automatique — idéal pour l'empilement.
- 10 à 50 poses donnent déjà un gain de bruit visible (~√N).
- L'application révèle ce qui est dans tes images : qualité du suivi, durée des
  poses et ISO restent déterminants.
- Formats FITS non pris en charge pour l'instant : convertis-les en TIFF
  (par ex. avec Siril) avant empilement.

## Dépannage

- **« Site inaccessible » sur 127.0.0.1:5001** → le serveur n'est pas lancé, ou la
  session Termux a été fermée. Relance `python -m astrostack serve` dans le
  dossier du dépôt et regarde ce qui s'affiche.
- **« ERREUR : le port 5001 est déjà occupé »** → une autre application tourne
  déjà sur ce port. Essayez `python -m astrostack serve --port 5002`.
- **`ModuleNotFoundError: No module named 'cv2'`** (ou numpy/scipy) → sur Termux,
  OpenCV est dans le dépôt **x11** : `pkg install x11-repo && pkg update && pkg install opencv opencv-python`.
  numpy/scipy viennent du dépôt principal : `pkg install python-numpy python-scipy`
  (pas avec pip, qui n'a pas de paquets Android) et `pip install flask requests`.
- **`No module named 'requests'`** lors de l'identification → `pip install requests`.
- **Vérification rapide des dépendances** : `python -c "import cv2, numpy, scipy, flask; print('OK')"`.
- **Page blanche ou sans style** → lance bien la commande depuis la racine du
  dépôt (le dossier qui contient `web/`).

## Tests

```bash
pip install pytest
python -m pytest tests/ -v
```

Les tests vérifient sur des images synthétiques : récupération de la rotation/translation
injectée, gain de SNR de l'empilement, rejet des satellites simulés, calibration de
l'auto-étirement et déterminisme des réglages.

## Structure

```
astrostack/
  core.py     calibration, détection d'étoiles, alignement, empilement
  adjust.py   étirement asinh auto + réglages manuels
  io.py       lecture/écriture 8 et 16 bits
  server.py   serveur web local (Flask)
  __main__.py CLI
web/          interface (HTML/CSS/JS)
tests/        pipeline validé sur images synthétiques
```
