"""Ce que les renouvellements partagent quand la ligne du coffre a changé pendant l'appel.

Le résultat d'un renouvellement ne s'écrit que sur la ligne lue (`credentials_store.
remplacer_secret`), un refus ne marque qu'elle (`connectors.health.
mark_rejected_if_unchanged`). Remplacée entre-temps, l'appel reprend UNE fois sur la nouvelle
ligne si elle est du même compte ; sinon il est refusé.
"""
from __future__ import annotations

from typing import Optional


def changee(service: str) -> str:
    """Le refus servi quand la ligne a été retirée ou remplacée pendant l'appel."""
    return (f"This {service} connection changed during the call (removed, or connected "
            "again): nothing was done. Retry the call; if it is no longer connected, connect "
            "it again from your connectors page.")


def meme_compte(avant: Optional[dict], apres: Optional[dict], *cles: str,
                inconnu: bool) -> bool:
    """Les deux `meta` désignent-ils le même compte ? Tranché par la première de `cles` que
    les deux portent ; `inconnu` quand aucune ne permet de le dire."""
    for cle in cles:
        a, b = (avant or {}).get(cle), (apres or {}).get(cle)
        if a and b:
            return str(a) == str(b)
    return inconnu
