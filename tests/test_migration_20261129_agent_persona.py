"""La révision `20261129_1040_agent_persona` pose `runner_triggers.avatar_url` et
`runner_triggers.tagline`, `runner_triggers.card_color` et `runner_triggers.mascot`.

Le portrait d'un agent hébergé. Quatre colonnes NEUVES, nullables sans défaut, que le
démarrage pose aussi (même DDL) : la révision doit les poser sur une base d'AVANT (qui ne
les a pas), ne rien faire sur une base que le démarrage a déjà servie, et les retirer au
retour arrière. Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261125_1700_responsables"
_REVISION = "20261129_1040_agent_persona"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _colonnes(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        return sorted(c.execute(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns "
            "WHERE table_name = 'runner_triggers' AND column_name IN ('avatar_url', 'tagline', 'card_color', 'mascot')"
        ).fetchall())


_POSEES = [("avatar_url", "text", "YES", None), ("card_color", "text", "YES", None),
           ("mascot", "text", "YES", None), ("tagline", "text", "YES", None)]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : colonnes retirées, estampillée à la
    révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE runner_triggers DROP COLUMN avatar_url")
        c.execute("ALTER TABLE runner_triggers DROP COLUMN tagline")
        c.execute("ALTER TABLE runner_triggers DROP COLUMN card_color")
        c.execute("ALTER TABLE runner_triggers DROP COLUMN mascot")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_les_colonnes_et_le_retour_arriere_les_retire(base_d_avant):
    from alembic import command

    assert _colonnes(base_d_avant) == []
    command.upgrade(_alembic(), _REVISION)
    assert _colonnes(base_d_avant) == _POSEES
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _colonnes(base_d_avant) == []
    command.upgrade(_alembic(), _REVISION)
    assert _colonnes(base_d_avant) == _POSEES


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    """Ordre indifférent avec le code : le démarrage a pu poser les colonnes avant."""
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    assert _colonnes(base_d_avant), "les colonnes sont déjà là"
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # les colonnes sont là : IF NOT EXISTS
    assert _colonnes(base_d_avant) == _POSEES
