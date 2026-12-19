"""Le rôle applicatif : le service joint la base sans pouvoir en changer le schéma.

Règle « Migrations » de la convention commune (socle) : le service se connecte sous un
rôle qui ne fait que du DML ; le propriétaire des tables ne sert qu'à l'étape des
migrations, jouée à la livraison, jamais au démarrage. Conception :
`docs/role-applicatif.md`.

Le régime est déclaré par `OTO_MCP_APP_ROLE` (le nom du rôle applicatif) :

- **absente** — le régime d'avant la bascule, inchangé : le service joint la base sous
  `DATABASE_URL` (le propriétaire) et son démarrage joue le schéma (`db.init_db`) ;
- **posée** — le démarrage ne joue plus aucun DDL. L'étape des migrations de la
  livraison (`oto-mcp base preparer`, `oto-mcp migrer …`) se connecte sous l'URL du
  propriétaire, `OTO_MCP_MIGRATION_DATABASE_URL`, que seul le fichier d'environnement
  de cette étape porte (`/etc/oto-mcp/migration.env`, root 600).

Dans les deux régimes, le service refuse de démarrer si l'URL du propriétaire est dans
son environnement.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

#: Le régime : le nom du rôle applicatif. Absente ou vide, régime d'avant la bascule.
REGIME = "OTO_MCP_APP_ROLE"
#: L'URL du propriétaire, lue par la seule étape des migrations.
URL_DES_MIGRATIONS = "OTO_MCP_MIGRATION_DATABASE_URL"


class RegimeIncoherent(RuntimeError):
    """Le régime déclaré et l'environnement ne vont pas ensemble : refus nommé."""


def role_declare() -> str | None:
    """Le rôle applicatif déclaré, ou None (régime d'avant la bascule)."""
    role = os.environ.get(REGIME, "").strip()
    return role or None


def refuser_l_url_des_migrations() -> None:
    """Au démarrage du service, dans les deux régimes : l'URL du propriétaire n'a rien à
    faire dans son environnement. Une faille du service lui donnerait le DDL."""
    if os.environ.get(URL_DES_MIGRATIONS, "").strip():
        raise RegimeIncoherent(
            f"{URL_DES_MIGRATIONS} est dans l'environnement du service : elle ne sert qu'à "
            "l'étape des migrations de la livraison (docs/role-applicatif.md)")


def prendre_l_url_des_migrations(geste: str = "l'étape des migrations") -> str:
    """Pour l'étape des migrations (`oto-mcp base preparer`, `oto-mcp migrer`, la garde
    des migrations d'une instance cible) et les commandes d'exploitation qui exigent le
    propriétaire (`perimetre naitre|import|journal import`, `maintenance check-boot`,
    `maintenance index-concurrents`) : rend le nom de la variable sous laquelle la base
    est jointe. `geste` nomme la commande dans le refus.

    Régime d'avant la bascule : rien ne change, `DATABASE_URL`. Rôle applicatif déclaré :
    l'URL du propriétaire est exigée, et elle REMPLACE `DATABASE_URL` dans
    l'environnement de CE processus — le pool, Alembic et les sous-processus qu'il lance
    lisent alors tous la même base sous le même rôle, sans seconde source. Le processus
    de l'étape des migrations ne sert rien : il n'a pas d'autre usage de `DATABASE_URL`."""
    if role_declare() is None:
        return "DATABASE_URL"
    url = os.environ.get(URL_DES_MIGRATIONS, "").strip()
    if not url:
        raise RegimeIncoherent(
            f"{geste} se joue sous le propriétaire de la base, jamais sous le rôle "
            f"applicatif : {REGIME} est posée mais {URL_DES_MIGRATIONS} manque. Lancer la "
            "commande avec le fichier d'environnement des migrations "
            "(docs/role-applicatif.md)")
    os.environ["DATABASE_URL"] = url
    return URL_DES_MIGRATIONS


# --- la table des droits (`db/droits_du_role.py`) ---------------------------------------

# Tout ce qui, dans le schéma courant, porte des droits : tables, tables partitionnées,
# vues, vues matérialisées, séquences.
_OBJETS = """
    SELECT c.relname, c.relkind = 'S' AS sequence
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
"""

# Les droits réels du rôle, lus dans les ACL : `information_schema` ne montre que les droits
# donnés ou reçus par le rôle courant, un droit donné par un autre y échapperait. Les droits
# par colonne comptent aussi : la table n'en accorde aucun, un droit par colonne est en trop.
_REELS = """
    SELECT c.relname AS objet, a.privilege_type AS privilege, NULL::text AS colonne
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(c.relacl) a
    WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
      AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
    UNION ALL
    SELECT c.relname, a.privilege_type, att.attname::text
    FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid
         JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(att.attacl) a
    WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
      AND NOT att.attisdropped AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
"""


def attendus() -> set[tuple[str, str, str | None]]:
    """(objet, privilège, colonne ou None) qu'accorde la table des droits."""
    from .db.droits_du_role import DROITS
    return {(objet, privilege, None)
            for objet, privileges in DROITS.items() for privilege in privileges}


def ecarts(conn, role: str) -> tuple[set, set]:
    """(manquants, en trop) : les droits réels du rôle comparés à la table des droits."""
    reels = {(r["objet"], r["privilege"], r["colonne"])
             for r in conn.execute(_REELS, {"role": role})}
    voulus = attendus()
    return voulus - reels, reels - voulus


def _verifier_le_role_a_accorder(conn, role: str) -> None:
    """Le rôle désigné doit être un rôle applicatif : ni `public`, ni `pg_*`, ni le rôle qui
    joue les migrations, ni un superutilisateur, ni un membre de ce rôle. Lève sinon."""
    if role.lower() == "public" or role.startswith("pg_"):
        raise RegimeIncoherent(f"{REGIME} : « {role} » n'est pas un rôle applicatif")
    r = conn.execute(
        "SELECT current_user AS moi, r.rolsuper AS superutilisateur, "
        "pg_has_role(r.oid, current_user, 'MEMBER') AS membre "
        "FROM pg_roles r WHERE r.rolname = %s", (role,)).fetchone()
    if r is None:
        raise RegimeIncoherent(f"{REGIME} : le rôle « {role} » n'existe pas")
    if r["moi"] == role:
        raise RegimeIncoherent(f"{REGIME} : « {role} » est le rôle qui joue les migrations")
    if r["superutilisateur"]:
        raise RegimeIncoherent(f"{REGIME} : « {role} » est superutilisateur")
    if r["membre"]:
        raise RegimeIncoherent(f"{REGIME} : « {role} » est membre du rôle des migrations")


def appliquer(conn, role: str) -> None:
    """Sous le propriétaire, DANS la transaction de l'étape des migrations (l'appelant
    l'ouvre, `init_db(apres=…)`) : tout retirer au rôle, puis accorder la table des droits.

    Le retrait couvre ce qu'un autre geste lui aurait donné (un ancien GRANT, un droit posé
    depuis la console ou l'API de l'hébergeur, qui remplace les droits au lieu de s'y
    ajouter). Aucun droit par défaut n'est jamais posé : une table née d'une migration
    reçoit ses droits ICI, dans la même transaction, ou n'en a aucun. Un objet du schéma
    sans droits déclarés, ou un objet déclaré absent du schéma, lève : rien n'est appliqué."""
    from psycopg import sql

    from .db.droits_du_role import DROITS, NON_ACCORDES
    _verifier_le_role_a_accorder(conn, role)
    objets = {r["relname"]: r["sequence"] for r in conn.execute(_OBJETS)}
    presents = set(objets) - set(NON_ACCORDES)
    if presents != set(DROITS):
        raise RegimeIncoherent(
            "db/droits_du_role.DROITS ne décrit pas le schéma : objets sans droits déclarés "
            f"{sorted(presents - set(DROITS))}, objets déclarés absents "
            f"{sorted(set(DROITS) - presents)}")
    schema = conn.execute("SELECT current_schema() AS s").fetchone()["s"]
    r, s = sql.Identifier(role), sql.Identifier(schema)
    # Le retrait au grain de la table emporte aussi les droits par colonne (REVOKE).
    conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA {s} FROM {r}").format(s=s, r=r))
    conn.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA {s} FROM {r}").format(s=s, r=r))
    for objet, privileges in sorted(DROITS.items()):
        genre = sql.SQL("SEQUENCE" if objets[objet] else "TABLE")
        conn.execute(sql.SQL("GRANT {} ON {} {} TO {}").format(
            sql.SQL(", ").join(map(sql.SQL, privileges)), genre,
            sql.Identifier(schema, objet), r))


def verifier_le_role(conn, role: str) -> None:
    """Lève si la connexion n'est pas sous `role`, ou si ce rôle peut plus que du DML :
    superutilisateur, CREATEROLE, CREATEDB, BYPASSRLS, CREATE sur le schéma ou sur la base,
    propriétaire — ou membre du propriétaire, même NOINHERIT (SET ROLE lui suffit) — d'un
    objet du schéma."""
    r = conn.execute("""
        SELECT current_user AS role, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls,
               has_schema_privilege(current_schema(), 'CREATE') AS schema_create,
               has_database_privilege(current_database(), 'CREATE') AS database_create,
               EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = current_schema() AND pg_has_role(c.relowner, 'MEMBER'))
                 AS proprietaire
        FROM pg_roles r WHERE r.rolname = current_user
    """).fetchone()
    if r["role"] != role:
        raise RegimeIncoherent(
            f"la base est jointe sous « {r['role']} », pas sous le rôle applicatif « {role} » "
            f"({REGIME}) : DATABASE_URL doit le désigner")
    exces = [libelle for libelle, drapeau in (
        ("superutilisateur", r["rolsuper"]), ("CREATEROLE", r["rolcreaterole"]),
        ("CREATEDB", r["rolcreatedb"]), ("BYPASSRLS", r["rolbypassrls"]),
        ("CREATE sur le schéma", r["schema_create"]), ("CREATE sur la base", r["database_create"]),
        ("propriétaire d'objets du schéma", r["proprietaire"]),
    ) if drapeau]
    if exces:
        raise RegimeIncoherent(
            f"la base est jointe sous « {role} », qui n'est pas un rôle applicatif : "
            f"{', '.join(exces)}. Le propriétaire ne sert qu'à l'étape des migrations.")


def _nommer(droits: set, n: int = 10) -> str:
    noms = sorted(f"{o}.{c}:{p}" if c else f"{o}:{p}" for o, p, c in droits)
    return ", ".join(noms[:n]) + (f" (+{len(noms) - n})" if len(noms) > n else "")


def rejouer_les_droits() -> bool:
    """Rejoue la table des droits dans sa propre transaction, sous l'URL déjà prise par
    `prendre_l_url_des_migrations` (`DATABASE_URL` est alors celle du propriétaire). Pour
    `oto-mcp migrer` : une migration lancée à la main est suivie du rejeu, comme la
    livraison. Rend False sans rôle déclaré (rien à rejouer)."""
    role = role_declare()
    if role is None:
        return False
    import psycopg
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        appliquer(conn, role)
    return True


def controler_le_demarrage() -> None:
    """Au démarrage du service, avant tout ordre. Régime d'avant la bascule : le dit au
    journal, rien d'autre. Rôle applicatif déclaré : refuse de servir sous un rôle trop
    puissant (`verifier_le_role`) ou auquel manque un droit de la table — la livraison
    échoue alors, l'ancienne couleur continue de servir. Un droit EN TROP est dit sans
    refuser : c'est l'état légitime d'un retour arrière, dont le code précède une table
    accordée depuis."""
    role = role_declare()
    if role is None:
        logger.warning("%s absente : régime d'avant la bascule, la base est jointe sous "
                       "le propriétaire (docs/role-applicatif.md)", REGIME)
        return
    from .db._conn import _connect
    with _connect() as conn:
        verifier_le_role(conn, role)
        manquants, en_trop = ecarts(conn, role)
    if manquants:
        raise RegimeIncoherent(
            f"le rôle applicatif « {role} » n'a pas les droits de la table : "
            f"{_nommer(manquants)} — rejouer l'étape des migrations (oto-mcp base preparer)")
    if en_trop:
        logger.warning("rôle applicatif « %s » : droits en trop, hors de la table : %s",
                       role, _nommer(en_trop))


def sonde() -> dict:
    """`oto-mcp maintenance role-applicatif` : le rôle et ses droits, relus sous la connexion du
    service. Lève sur tout écart (le timer quotidien le journalise en erreur ; `--strict`
    rend 1). Régime d'avant la bascule : rien à comparer."""
    role = role_declare()
    if role is None:
        return {"regime": "avant la bascule"}
    from .db._conn import _connect
    with _connect() as conn:
        verifier_le_role(conn, role)
        manquants, en_trop = ecarts(conn, role)
    if manquants or en_trop:
        raise RegimeIncoherent(
            f"droits du rôle applicatif « {role} » : manquants [{_nommer(manquants)}], "
            f"en trop [{_nommer(en_trop)}] — rejouer l'étape des migrations "
            "(oto-mcp base preparer)")
    return {"regime": "role applicatif", "role": role, "droits": len(attendus())}
