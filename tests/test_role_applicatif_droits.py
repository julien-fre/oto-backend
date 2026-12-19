"""La table des droits du rôle applicatif, sur une vraie base (docs/role-applicatif.md).

L'étape des migrations (`oto-mcp base preparer`, rôle déclaré) rejoue la table dans la
transaction du schéma : retrait total, puis `db/droits_du_role.DROITS`. Le service, sous le
rôle, ne peut que du DML ; son démarrage refuse un rôle trop puissant ou incomplet, et la
sonde (`maintenance role-applicatif`) voit tout écart."""
from __future__ import annotations

import uuid

import pytest

from oto_mcp import preparer_base, role_applicatif
from oto_mcp.db import droits_du_role

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

ROLE_ENV, URL_ENV = role_applicatif.REGIME, role_applicatif.URL_DES_MIGRATIONS
MOT_DE_PASSE = "role-applicatif-de-test"


def test_la_table_ne_donne_rien_au_registre_ni_rien_au_dela_du_dml():
    assert not set(droits_du_role.NON_ACCORDES) & set(droits_du_role.DROITS)
    permis = {"SELECT", "INSERT", "UPDATE", "DELETE", "USAGE"}
    assert {p for ps in droits_du_role.DROITS.values() for p in ps} <= permis


@pytest.fixture(scope="module")
def base(pg_module_dsn, pg_dsn):
    """Une base neuve, un rôle applicatif sans aucun droit, et le schéma posé par l'étape des
    migrations sous le propriétaire. Rend (DSN du propriétaire, DSN du rôle, nom du rôle)."""
    role = "oto_test_app_" + uuid.uuid4().hex[:8]
    with psycopg.connect(pg_dsn, autocommit=True) as root:
        root.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{MOT_DE_PASSE}'")
    hote_et_base = pg_module_dsn.split("@", 1)[1]
    dsn_role = f"postgresql://{role}:{MOT_DE_PASSE}@{hote_et_base}"
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid:1/nope")
    mp.setenv(ROLE_ENV, role)
    mp.setenv(URL_ENV, pg_module_dsn)
    try:
        assert preparer_base.main(["preparer"]) == 0
        yield pg_module_dsn, dsn_role, role
    finally:
        mp.undo()
        with psycopg.connect(pg_module_dsn, autocommit=True) as proprio:
            proprio.execute(f"DROP OWNED BY {role}")
        with psycopg.connect(pg_dsn, autocommit=True) as root:
            root.execute(f"DROP ROLE IF EXISTS {role}")


def _proprio(base):
    return psycopg.connect(base[0], row_factory=dict_row)


def _sous_le_role(base):
    return psycopg.connect(base[1], row_factory=dict_row)


def test_apres_la_livraison_les_droits_sont_exactement_la_table(base):
    with _proprio(base) as conn:
        assert role_applicatif.ecarts(conn, base[2]) == (set(), set())


def test_le_role_fait_du_dml_et_rien_d_autre(base):
    with _sous_le_role(base) as conn:
        role_applicatif.verifier_le_role(conn, base[2])
        conn.execute("SELECT count(*) FROM orgs").fetchone()
        conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()
    for ordre in ("CREATE TABLE intrus (i int)", "TRUNCATE orgs",
                  "ALTER TABLE orgs ADD COLUMN intrus int",
                  "CREATE INDEX intrus ON orgs (id)", "SELECT * FROM alembic_version"):
        with _sous_le_role(base) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(ordre)


def test_le_demarrage_passe_sous_le_role(base, monkeypatch):
    from oto_mcp.db import _conn
    monkeypatch.setenv(ROLE_ENV, base[2])
    monkeypatch.setenv("DATABASE_URL", base[1])
    monkeypatch.delenv(URL_ENV, raising=False)
    monkeypatch.setattr(_conn, "_pool", None)
    try:
        role_applicatif.controler_le_demarrage()
        assert role_applicatif.sonde()["role"] == base[2]
    finally:
        if _conn._pool is not None:
            _conn._pool.close()


def test_le_demarrage_refuse_le_proprietaire(base, monkeypatch):
    from oto_mcp.db import _conn
    monkeypatch.setenv(ROLE_ENV, base[2])
    monkeypatch.setenv("DATABASE_URL", base[0])
    monkeypatch.setattr(_conn, "_pool", None)
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent, match="pas sous le rôle"):
            role_applicatif.controler_le_demarrage()
    finally:
        if _conn._pool is not None:
            _conn._pool.close()
    with _proprio(base) as conn, pytest.raises(role_applicatif.RegimeIncoherent):
        # Sous son propre nom, le propriétaire n'est pas un rôle applicatif non plus.
        role_applicatif.verifier_le_role(conn, conn.execute(
            "SELECT current_user AS u").fetchone()["u"])


def test_un_ecart_se_voit_puis_la_livraison_le_rattrape(base, monkeypatch):
    role = base[2]
    with _proprio(base) as conn:
        conn.execute(f"GRANT TRUNCATE ON orgs TO {role}")
        conn.execute(f"REVOKE DELETE ON projects FROM {role}")
        conn.execute(f"GRANT UPDATE (name) ON tenants TO {role}")
        conn.commit()
        manquants, en_trop = role_applicatif.ecarts(conn, role)
    assert manquants == {("projects", "DELETE", None)}
    assert en_trop == {("orgs", "TRUNCATE", None), ("tenants", "UPDATE", "name")}

    from oto_mcp.db import _conn
    monkeypatch.setenv(ROLE_ENV, role)
    monkeypatch.setenv("DATABASE_URL", base[1])
    monkeypatch.setattr(_conn, "_pool", None)
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent, match="projects:DELETE"):
            role_applicatif.controler_le_demarrage()
        with pytest.raises(role_applicatif.RegimeIncoherent, match="orgs:TRUNCATE"):
            role_applicatif.sonde()
    finally:
        if _conn._pool is not None:
            _conn._pool.close()
        monkeypatch.setattr(_conn, "_pool", None)

    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid:1/nope")
    monkeypatch.setenv(URL_ENV, base[0])
    try:
        assert preparer_base.main(["preparer"]) == 0
    finally:
        if _conn._pool is not None:
            _conn._pool.close()
    with _proprio(base) as conn:
        assert role_applicatif.ecarts(conn, role) == (set(), set())


@pytest.mark.parametrize("cas", ["public", "pg_monitor", "inconnu", "proprietaire"])
def test_le_role_a_accorder_doit_etre_un_role_applicatif(base, cas):
    with _proprio(base) as conn:
        nom = {"inconnu": "oto_test_role_absent",
               "proprietaire": conn.execute("SELECT current_user AS u").fetchone()["u"]
               }.get(cas, cas)
        with pytest.raises(role_applicatif.RegimeIncoherent):
            role_applicatif.appliquer(conn, nom)


def test_un_objet_sans_droits_declares_fait_echouer_la_livraison(base):
    with _proprio(base) as conn:
        conn.execute("CREATE TABLE table_sans_droits (i int)")
        with pytest.raises(role_applicatif.RegimeIncoherent, match="table_sans_droits"):
            role_applicatif.appliquer(conn, base[2])
        conn.rollback()
        # Rien n'a été appliqué : la transaction est annulée avec la table intruse.
        assert role_applicatif.ecarts(conn, base[2]) == (set(), set())


def test_migrer_rejoue_la_table_sous_le_proprietaire(base, monkeypatch):
    """Une migration lancée à la main est suivie du rejeu : un écart posé avant
    disparaît sans `base preparer`."""
    role = base[2]
    with _proprio(base) as conn:
        conn.execute(f"REVOKE DELETE ON projects FROM {role}")
        conn.execute(f"GRANT TRUNCATE ON orgs TO {role}")
        conn.commit()
    monkeypatch.setenv(ROLE_ENV, role)
    monkeypatch.setenv(URL_ENV, base[0])
    monkeypatch.setenv("DATABASE_URL", base[0])
    assert role_applicatif.rejouer_les_droits() is True
    with _proprio(base) as conn:
        assert role_applicatif.ecarts(conn, role) == (set(), set())
