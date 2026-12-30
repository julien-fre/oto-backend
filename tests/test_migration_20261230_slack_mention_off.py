"""La révision `20261230_1200_slack_mention_off` retire « mention seule » du défaut.

Sur une base d'AVANT (colonne à défaut TRUE, une org à TRUE, une à FALSE) : le défaut passe
à FALSE et les orgs existantes aussi ; une org neuve naît à FALSE ; rejouée, elle ne fait
rien ; le retour arrière rend le défaut TRUE et remet les orgs à TRUE. Joué sur une vraie
base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261225_1300_app_row_files"
_REVISION = "20261230_1200_slack_mention_off"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def test_la_revision_est_au_registre_et_suit_la_precedente():
    from alembic.script import ScriptDirectory
    rev = ScriptDirectory.from_config(_alembic()).get_revision(_REVISION)
    assert rev is not None and rev.down_revision == _PRECEDENTE
    assert len(_REVISION) <= 32 and Path(rev.path).stem == _REVISION


def _defaut(c):
    return c.execute(
        "SELECT column_default FROM information_schema.columns "
        "WHERE table_name = 'orgs' AND column_name = 'slack_mention_only'").fetchone()[0]


def _valeur(c, oid):
    return c.execute("SELECT slack_mention_only FROM orgs WHERE id = %s",
                     (oid,)).fetchone()[0]


def _valeurs(c, oids):
    return [_valeur(c, oid) for oid in oids]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : défaut TRUE, une org à TRUE (le défaut)
    et une qui a choisi FALSE, estampillée à la révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE orgs ALTER COLUMN slack_mention_only SET DEFAULT TRUE")
        oids = [c.execute("INSERT INTO orgs (name) VALUES (%s) RETURNING id",
                          (nom,)).fetchone()[0] for nom in ("au défaut", "a choisi")]
        c.execute("UPDATE orgs SET slack_mention_only = FALSE WHERE id = %s", (oids[1],))
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn, oids


def test_le_defaut_et_les_orgs_d_avant_passent_a_FALSE_et_le_retour_arriere_les_rend(
        base_d_avant):
    import psycopg
    from alembic import command

    dsn, oids = base_d_avant
    with psycopg.connect(dsn) as c:
        assert (_defaut(c), _valeurs(c, oids)) == ("true", [True, False])
    command.upgrade(_alembic(), _REVISION)
    with psycopg.connect(dsn, autocommit=True) as c:
        assert (_defaut(c), _valeurs(c, oids)) == ("false", [False, False])
        neuve = c.execute("INSERT INTO orgs (name) VALUES ('neuve') RETURNING id"
                          ).fetchone()[0]
        assert _valeur(c, neuve) is False, "une org neuve naît sans « mention seule »"
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # rejouée : rien ne bouge
    with psycopg.connect(dsn) as c:
        assert (_defaut(c), _valeurs(c, oids)) == ("false", [False, False])
    command.downgrade(_alembic(), _PRECEDENTE)
    with psycopg.connect(dsn) as c:
        assert (_defaut(c), _valeurs(c, oids)) == ("true", [True, True])
    command.upgrade(_alembic(), _REVISION)
