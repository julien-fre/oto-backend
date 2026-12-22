"""runner_triggers.exact : un agent programmé qui part à la minute pile.

Une colonne NEUVE, `BOOLEAN NOT NULL DEFAULT FALSE` — le DDL est le fragment
`db/schema/runs.py::TRIGGER_EXACT`, exécuté tel quel (`ADD COLUMN IF NOT EXISTS`) : le
démarrage pose la même, une base où elle manque la reçoit sans qu'on la réécrive.

**Elle ne change rien seule.** Le décalage d'échéance qu'elle permet de refuser vit
derrière `OTO_TRIGGER_JITTER` (fermé par défaut, `runner_tick.decalage_s`).

**Verrous.** `AccessExclusiveLock` bref sur `runner_triggers` (catalogue seul : un
défaut constant ne réécrit pas la table depuis PostgreSQL 11). `lock_timeout` 5 s : le
tick lit la table chaque minute, un échec net qu'on rejoue vaut mieux qu'une attente.

**Ordre avec le code : indifférent.** Le démarrage pose la colonne avant de servir ;
l'ancien code l'ignore.

⚠️ Même parent que d'autres lots ouverts le même jour (#2362, #2364) : celui qui fusionne
en second repose `down_revision` sur la tête du tronc (`test_migrations_registre`).

Retour arrière : retire la colonne (les agents marqués exacts redeviennent décalables).

Révision : 20261222_2000_trigger_exact
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.runs import TRIGGER_EXACT

revision = "20261222_2000_trigger_exact"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(TRIGGER_EXACT)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("ALTER TABLE runner_triggers DROP COLUMN IF EXISTS exact")
