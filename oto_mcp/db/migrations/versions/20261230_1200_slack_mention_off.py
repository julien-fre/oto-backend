"""Une réponse dans le fil d'un agent Slack le relance sans taguer l'app — de nouveau PAR
DÉFAUT, pour toutes les orgs (`orgs.slack_mention_only`, `db/slack_reglage.py`).

Décision du 30/12/2026 (Julien), qui renverse celle du 19/11/2026
(`20261119_1200_slack_mention_dflt`) : le réglage d'org reste, son défaut repasse de TRUE
à FALSE, et les orgs existantes y passent aussi. Un admin d'org qui veut que l'app ne
réponde qu'à qui la tague le repose (`oto_org_settings domain=slack op=set
mention_only=true`). Les DM ne changent jamais.

**Ce qui change.** `ALTER COLUMN … SET DEFAULT FALSE` (catalogue seul), puis
`UPDATE orgs SET slack_mention_only = FALSE WHERE slack_mention_only` : toutes les orgs,
sans exception. ⚠️ Un choix n'est pas distinguable du défaut : une org qui a posé TRUE
elle-même — y compris entre la mise en service de la bascule à l'écran et cette
révision — est écrasée elle aussi. Les deux se livrent donc à peu d'intervalle.

**Verrous.** `AccessExclusiveLock` bref pour le défaut, puis un `UPDATE` de quelques
centaines de lignes sur `orgs`. `lock_timeout` 5 s : `orgs` est lue à chaque requête ;
un échec net, qu'on rejoue.

**Ordre avec le code : indifférent ; avec l'écran : APRÈS lui.** Le code d'avant lit déjà
la colonne : la révision change le comportement de chaque org dès qu'elle est jouée, avec
ou sans le tag. Elle se joue une fois la bascule servie à l'écran, pour qu'un admin
puisse revenir en arrière — et `migrer upgrade head` joue toute la chaîne : ne pas
fusionner ce lot avant, la révision partirait avec la suivante.

L'app Slack publiée doit être abonnée à `message.channels`, `message.groups` et
`message.mpim`, sinon une réponse non taguée n'arrive jamais.

Idempotente tant que personne n'a choisi TRUE : rejouée, l'UPDATE ne touche rien.

Retour arrière : rend le défaut TRUE et remet TOUTES les orgs à TRUE (l'état d'avant : le
choix d'une org qui avait posé FALSE avant cette révision n'est pas distinguable).

Révision : 20261230_1200_slack_mention_off
Précédente : 20261225_1300_app_row_files
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.slack_reglage import COLONNE

revision = "20261230_1200_slack_mention_off"
down_revision = "20261225_1300_app_row_files"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs ALTER COLUMN {COLONNE} SET DEFAULT FALSE")
    op.execute(f"UPDATE orgs SET {COLONNE} = FALSE WHERE {COLONNE}")


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs ALTER COLUMN {COLONNE} SET DEFAULT TRUE")
    op.execute(f"UPDATE orgs SET {COLONNE} = TRUE WHERE NOT {COLONNE}")
