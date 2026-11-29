"""Le portrait d'un agent hébergé (docs/runner-et-automatisations.md §Portrait d'un agent).

Quatre colonnes NEUVES sur `runner_triggers`, nullables, sans défaut — le DDL est
`db/runner_triggers.py`, exécuté tel quel : `avatar_url TEXT` (l'image de l'agent, une
adresse du stockage média de CETTE instance), `tagline TEXT` (sa phrase d'accroche,
140 caractères au plus, bornée par le code) et `card_color TEXT` (la couleur de sa carte,
une clé d'une liste fermée jugée par le code ; NULL = automatique) et `mascot TEXT` (sa
mascotte, une courte graine que l'écran hache en un visage ; NULL = par défaut, graine =
l'id de l'agent). Le NOM de l'agent reste `label`. NULL =
aucun portrait : l'état de toutes les lignes d'avant, rien n'est recopié.

**Verrous.** Un `AccessExclusiveLock` bref sur `runner_triggers`, quatre fois (colonnes
nullables sans défaut : catalogue seul, aucune réécriture). `lock_timeout` 5 s : le
tick lit cette table en continu ; un échec net, qu'on rejoue, plutôt qu'une attente qui
bloquerait le tick derrière elle.

**Ordre avec le code : indifférent.** Le code de ce lot lit les colonnes (`_COLS`), mais
le démarrage les pose avant de servir (`ADD COLUMN IF NOT EXISTS`, même DDL, sous garde
de catalogue) ; l'ancien code les ignore.

Retour arrière : retire les quatre colonnes (les portraits posés se perdent ; les images
restent dans le stockage, sous `agent-avatars/<id>/`, sans référence).

Révision : 20261129_1040_agent_persona
Précédente : 20261125_1700_responsables
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.runner_triggers import (COLONNE_ACCROCHE, COLONNE_AVATAR_D_AGENT,
                                        COLONNE_COULEUR_DE_CARTE, COLONNE_MASCOTTE,
                                        DDL_COLONNE_ACCROCHE, DDL_COLONNE_AVATAR_D_AGENT,
                                        DDL_COLONNE_COULEUR_DE_CARTE, DDL_COLONNE_MASCOTTE)

revision = "20261129_1040_agent_persona"
down_revision = "20261125_1700_responsables"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_COLONNE_AVATAR_D_AGENT)
    op.execute(DDL_COLONNE_ACCROCHE)
    op.execute(DDL_COLONNE_COULEUR_DE_CARTE)
    op.execute(DDL_COLONNE_MASCOTTE)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE runner_triggers DROP COLUMN IF EXISTS {COLONNE_MASCOTTE}")
    op.execute(f"ALTER TABLE runner_triggers DROP COLUMN IF EXISTS {COLONNE_COULEUR_DE_CARTE}")
    op.execute(f"ALTER TABLE runner_triggers DROP COLUMN IF EXISTS {COLONNE_ACCROCHE}")
    op.execute(f"ALTER TABLE runner_triggers DROP COLUMN IF EXISTS {COLONNE_AVATAR_D_AGENT}")
