"""Ce que les renouvellements partagent quand la ligne du coffre a changé pendant l'appel.

Le résultat d'un renouvellement ne s'écrit que sur la ligne lue (`credentials_store.
remplacer_secret`), un refus ne marque qu'elle (`connectors.health.
mark_rejected_if_unchanged`). Remplacée entre-temps, l'appel reprend UNE fois sur la nouvelle
ligne si elle est du même compte ; sinon il est refusé.

Un seul appel à la fois et par ligne attend la base (`un_a_la_fois`) : le verrou de base tient
entre processus, mais qui l'attend garde sa connexion.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator, Optional

from mcp.types import INVALID_PARAMS, ErrorData

from ..mcp_errors import McpError

#: Ce qu'un appel attend au plus qu'un autre ait fini avec la même ligne.
ATTENTE_MAX_S = 20.0

_GARDE = threading.Lock()
_EN_COURS: dict[tuple, threading.Lock] = {}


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


@contextmanager
def un_a_la_fois(service: str, ligne: tuple) -> Iterator[None]:
    """Le verrou en mémoire d'UNE ligne du coffre, à prendre AVANT la connexion à la base.
    Au-delà de `ATTENTE_MAX_S`, l'appel est refusé sans avoir rien tenu ni envoyé."""
    with _GARDE:
        verrou = _EN_COURS.setdefault((service, *map(str, ligne)), threading.Lock())
    if not verrou.acquire(timeout=ATTENTE_MAX_S):
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=(f"This {service} connection is busy being renewed by other calls: "
                     "nothing was done. Retry in a moment."),
            data={"code": "connection_renewal_busy", "retryable": True}))
    try:
        yield
    finally:
        verrou.release()
