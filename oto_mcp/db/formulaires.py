"""Les formulaires PUBLICS d'un tableau et leurs liens : `datastore_forms`,
`datastore_form_links` (`docs/datastore.md` §Formulaires publics).

NON aplati dans `db.*` : les appelants écrivent `db.formulaires.<fn>` — `creer`,
`lister`… sont trop communs pour la surface plate.

Ce module ne juge rien : la forme d'un formulaire et le droit de le poser se décident
dans `datastore/formulaires.py` et la capacité. Il garde trois choses que seule la base
sait tenir à plusieurs processus : le PLAFOND du jour (`prendre_une_place`, un seul
`UPDATE … RETURNING`), l'usage UNIQUE d'un lien (`consommer`), et l'unicité du lien
public vivant (index partiel `uq_datastore_form_links_public`).
"""
from __future__ import annotations

import json
from typing import Optional

from ._conn import _connect

#: Sans la `page` (jusqu'à un million de caractères) : une liste ne la porte jamais.
_FORM = ("id, org_id, ns_id, title, page_rev, fields, hidden, prefill, trigger_id, "
         "daily_cap, day_start, day_count, expires_at, closed_at, created_by, created_at, "
         "updated_at")
_LIEN = ("id, form_id, row_id, token_enc, single_use, expires_at, used_at, submissions, "
         "revoked_at, created_by, created_at")

#: Les colonnes qu'une mise à jour peut toucher — rien d'autre (jamais `org_id`, `ns_id`).
MODIFIABLES = ("title", "page", "fields", "hidden", "prefill", "trigger_id",
               "daily_cap", "expires_at")
_JSON = ("fields", "hidden")


def _val(col: str, v):
    return json.dumps(v) if col in _JSON and v is not None else v


def creer(*, org_id: int, ns_id: int, title: str, page: str, fields: list,
          hidden: dict, prefill: bool, trigger_id: Optional[int],
          daily_cap: int, expires_at, created_by: str) -> dict:
    with _connect() as conn:
        return dict(conn.execute(
            f"INSERT INTO datastore_forms (org_id, ns_id, title, page, fields, hidden, "
            f"prefill, trigger_id, daily_cap, expires_at, created_by) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_FORM}",
            (int(org_id), int(ns_id), title, page, json.dumps(fields), json.dumps(hidden),
             bool(prefill), trigger_id, int(daily_cap), expires_at,
             created_by)).fetchone())


def lire(form_id: int, *, avec_page: bool = False) -> Optional[dict]:
    cols = _FORM + (", page" if avec_page else "")
    with _connect() as conn:
        r = conn.execute(f"SELECT {cols} FROM datastore_forms WHERE id = %s",
                         (int(form_id),)).fetchone()
        return dict(r) if r else None


def lister(org_id: int, ns_id: Optional[int] = None) -> list[dict]:
    clauses, params = ["org_id = %s"], [int(org_id)]
    if ns_id is not None:
        clauses.append("ns_id = %s")
        params.append(int(ns_id))
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT {_FORM} FROM datastore_forms WHERE {' AND '.join(clauses)} "
            "ORDER BY id DESC LIMIT 200", params).fetchall()]


def modifier(form_id: int, changes: dict) -> Optional[dict]:
    cols = [c for c in changes if c in MODIFIABLES]
    if not cols:
        return lire(form_id)
    sets = ", ".join(f"{c} = %s" for c in cols)
    if "page" in cols:
        # Une version de plus : la page servie se date par son numéro.
        sets += ", page_rev = page_rev + 1"
    with _connect() as conn:
        r = conn.execute(
            f"UPDATE datastore_forms SET {sets}, updated_at = now() WHERE id = %s "
            f"RETURNING {_FORM}",
            (*[_val(c, changes[c]) for c in cols], int(form_id))).fetchone()
        return dict(r) if r else None


def fermer(form_id: int, *, rouvrir: bool = False) -> Optional[dict]:
    """Fermer pose `closed_at` (rien n'est détruit) ; rouvrir le retire."""
    with _connect() as conn:
        r = conn.execute(
            "UPDATE datastore_forms SET closed_at = "
            + ("NULL" if rouvrir else "COALESCE(closed_at, now())")
            + f", updated_at = now() WHERE id = %s RETURNING {_FORM}",
            (int(form_id),)).fetchone()
        return dict(r) if r else None


# ── Plafond du jour ────────────────────────────────────────────────────────────────

def prendre_une_place(form_id: int) -> bool:
    """Prend UNE réception du jour (UTC), ou False si le plafond est atteint. Un seul
    ordre : le compteur repart à 1 quand le jour a changé."""
    with _connect() as conn:
        return conn.execute(
            "UPDATE datastore_forms SET "
            " day_count = CASE WHEN day_start = (now() AT TIME ZONE 'UTC')::date "
            "                  THEN day_count + 1 ELSE 1 END, "
            " day_start = (now() AT TIME ZONE 'UTC')::date "
            "WHERE id = %s AND (day_start IS DISTINCT FROM (now() AT TIME ZONE 'UTC')::date "
            "                   OR day_count < daily_cap) RETURNING id",
            (int(form_id),)).fetchone() is not None


def rendre_une_place(form_id: int) -> None:
    """La réception n'a rien écrit : sa place revient au jour."""
    with _connect() as conn:
        conn.execute("UPDATE datastore_forms SET day_count = GREATEST(day_count - 1, 0) "
                     "WHERE id = %s AND day_start = (now() AT TIME ZONE 'UTC')::date",
                     (int(form_id),))


# ── Liens ──────────────────────────────────────────────────────────────────────────

def creer_lien(*, form_id: int, row_id: Optional[str], token_hash: str,
               single_use: bool, expires_at, created_by: str) -> dict:
    with _connect() as conn:
        return dict(conn.execute(
            f"INSERT INTO datastore_form_links (form_id, row_id, token_hash, single_use, "
            f"expires_at, created_by) VALUES (%s, %s, %s, %s, %s, %s) RETURNING {_LIEN}",
            (int(form_id), row_id, token_hash, bool(single_use), expires_at,
             created_by)).fetchone())


def sceller_lien(link_id: int, token_enc: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE datastore_form_links SET token_enc = %s WHERE id = %s",
                     (token_enc, int(link_id)))


def lien_public(form_id: int) -> Optional[dict]:
    with _connect() as conn:
        r = conn.execute(
            f"SELECT {_LIEN} FROM datastore_form_links WHERE form_id = %s "
            "AND row_id IS NULL AND revoked_at IS NULL", (int(form_id),)).fetchone()
        return dict(r) if r else None


def liens(form_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT {_LIEN} FROM datastore_form_links WHERE form_id = %s "
            "ORDER BY id DESC LIMIT 500", (int(form_id),)).fetchall()]


def par_empreinte(token_hash: str, *, avec_page: bool = False) -> Optional[dict]:
    """Le lien ET son formulaire, ou None. Révoqué compris : l'appelant dit pourquoi.
    La `page` seulement si on la sert."""
    with _connect() as conn:
        r = conn.execute(
            "SELECT l.id AS link_id, l.row_id, l.single_use, l.expires_at AS link_expires_at, "
            "l.used_at, l.revoked_at, f.id, f.org_id, f.ns_id, f.title, f.fields, "
            "f.hidden, f.prefill, f.trigger_id, f.daily_cap, f.expires_at, "
            "f.closed_at, f.created_by, f.page_rev, "
            + ("f.page, " if avec_page else "") +
            # Échu, jugé par la BASE : les dates sortent du pool en texte nu
            # (`_conn._str_dict_row`), une comparaison en Python se tromperait.
            "(f.expires_at IS NOT NULL AND f.expires_at <= now()) AS form_expired, "
            "(l.expires_at IS NOT NULL AND l.expires_at <= now()) AS link_expired "
            "FROM datastore_form_links l "
            "JOIN datastore_forms f ON f.id = l.form_id WHERE l.token_hash = %s",
            (token_hash,)).fetchone()
        return dict(r) if r else None


def revoquer_lien(form_id: int, link_id: int) -> bool:
    with _connect() as conn:
        return conn.execute(
            "UPDATE datastore_form_links SET revoked_at = now() WHERE id = %s "
            "AND form_id = %s AND revoked_at IS NULL RETURNING id",
            (int(link_id), int(form_id))).fetchone() is not None


def consommer(link_id: int) -> bool:
    """L'usage unique, tenu par la base : vrai pour UN seul appelant."""
    with _connect() as conn:
        return conn.execute(
            "UPDATE datastore_form_links SET used_at = now() WHERE id = %s "
            "AND used_at IS NULL AND revoked_at IS NULL RETURNING id",
            (int(link_id),)).fetchone() is not None


def rendre(link_id: int) -> None:
    """L'écriture a échoué : le lien à usage unique n'a pas servi."""
    with _connect() as conn:
        conn.execute("UPDATE datastore_form_links SET used_at = NULL WHERE id = %s",
                     (int(link_id),))


def compter_reception(link_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE datastore_form_links SET submissions = submissions + 1, "
                     "used_at = COALESCE(used_at, now()) WHERE id = %s", (int(link_id),))
