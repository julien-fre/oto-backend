"""Lire un fichier chez un fournisseur sous une limite de taille.

Les clients de la bibliothèque prennent `max_bytes=` : la taille annoncée est jugée d'abord,
et la lecture s'arrête à la limite quand elle ne l'est pas (`FileTooLarge`). `sous_plafond`
est le seul endroit qui traduit cette erreur pour l'agent : la taille, la limite, et quoi
faire à la place.

`FichierTropGros` est une `ValueError`, que chaque appelant rend comme ses autres refus :
`FileSourceError` pour une `source` (`file_source.py`), une erreur d'outil ailleurs."""
from __future__ import annotations

from typing import Callable, Optional, TypeVar

T = TypeVar("T")

_MO = 1024 * 1024


class FichierTropGros(ValueError):
    """Un fichier au-delà de la limite de qui le lit. Son message est pour l'agent."""


def sous_plafond(lire: Callable[[], T], *, nom: Optional[str] = None,
                 lien: Optional[str] = None,
                 sinon: str = "Take a smaller file.") -> T:
    """`lire()`, un appel qui passe `max_bytes=` à la bibliothèque. Au-delà, lève
    `FichierTropGros`.

    `nom` et `lien` : ce que l'appelant sait du fichier, sinon ce que l'erreur en porte.
    `sinon` : quoi faire quand aucun lien n'ouvre le fichier."""
    from oto.tools.common.bounded_read import FileTooLarge
    try:
        return lire()
    except FileTooLarge as e:
        pese = f"weighs {_poids(e.size)}, over" if e.size is not None else "goes beyond"
        ouvrir = lien or e.link
        suite = f"Open it where it is: {ouvrir}" if ouvrir else sinon
        raise FichierTropGros(
            f"« {nom or e.name} » {pese} the {_poids(e.max_bytes)} read here: not read. "
            f"{suite}") from None


def _poids(octets: int) -> str:
    return f"{octets / _MO:.1f} MB ({octets} bytes)"
