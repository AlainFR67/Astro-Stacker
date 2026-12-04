"""Points d'entrée en ligne de commande.

  python -m astrostack stack DOSSIER_LIGHTS -o resultat.png [--darks D] [--flats F]
  python -m astrostack serve
"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .adjust import auto_stretch
from .core import stack_directory
from .io import save_image


def cmd_stack(args: argparse.Namespace) -> int:
    def progress(pct, message=""):
        print(f"\r[{pct:3d}%] {message}", end="", flush=True)

    print(f"Empilement de {args.lights} ...")
    linear, report = stack_directory(args.lights, args.darks, args.flats, progress=progress)
    print()
    for r in report:
        print(f"  {r['file']}: {r['matches']} étoiles appariées ({r['method']})")

    result = linear if args.no_stretch else auto_stretch(linear, strength=args.strength)
    save_image(args.output, result)
    print(f"\nRésultat : {args.output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="astrostack", description=__doc__)
    parser.add_argument("--version", action="version",
                        version=f"astrostack {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="interface web locale")
    p_serve.add_argument("--port", type=int, default=5001,
                         help="port du serveur (5001 par défaut ; Video2audio utilise 5000)")

    p_stack = sub.add_parser("stack", help="empiler un dossier de poses")
    p_stack.add_argument("lights", help="dossier contenant les poses (lights)")
    p_stack.add_argument("-o", "--output", default="stacked.png", help="fichier de sortie")
    p_stack.add_argument("--darks", default=None, help="dossier des darks (optionnel)")
    p_stack.add_argument("--flats", default=None, help="dossier des flats (optionnel)")
    p_stack.add_argument("--strength", type=float, default=1.0, help="force de l'étirement auto")
    p_stack.add_argument("--no-stretch", action="store_true", help="sortir l'image linéaire brute")
    p_stack.set_defaults(func=cmd_stack)

    args = parser.parse_args(argv)
    if args.command == "serve":
        from .server import main as serve_main
        serve_main(port=args.port)
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
