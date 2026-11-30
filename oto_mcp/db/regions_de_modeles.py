"""Where an org lets its agents' models run — columns `orgs.allow_cn_models` and
`orgs.openrouter_region`.

**Models that run in China** (`oto_org_settings domain=model_regions`): a model whose
hosts include one in China (`runner_models.hebergement`, region `cn`) — the open models
served through OpenRouter. Allowed by default: the state of every org before the switch
existed, so nothing changes until an org admin turns it off. Off, those models are
marked `allowed: false` in the catalogue (the picker hides them), an agent cannot be
set on one (`_modele.exige_region_permise`), and a job already queued on one is stopped
at the claim with the reason written (`runner_jobs._avec_cle`).

The column is born in `CREATE TABLE orgs` (`db/schema/orgs.py`); an existing base gets
it from the revision `20261112_1900_allow_cn_models` or from the boot, same DDL
(`DDL_COLONNE`), in either order.

**Where OpenRouter routes the open models** (`orgs.openrouter_region`, 30/11/2026):
`global` (default, every org before the setting) = the classic OpenRouter account,
`openrouter.ai`, hosts pinned by the catalogue; `eu` / `us` = OpenRouter's IN-REGION
routing (`eu.openrouter.ai` / `us.openrouter.ai`, Business plan): the prompt and the
completion are processed only by providers in that region, and a model OpenRouter has not
onboarded there fails rather than leave it. Applied at the claim
(`runner_jobs._avec_cle`): the job carries `openrouter_region`, its pinned hosts are
dropped, and it runs on the `openrouter_business` key unless the org deposited its own
`openrouter` key. Born the same way as the column above: `CREATE TABLE orgs`, the
revision `20261130_1200_openrouter_region`, or the boot (`DDL_ROUTE`).

Not flattened into `db.*` — callers write `db.regions_de_modeles.<fn>`.
"""
from __future__ import annotations

from typing import Optional

from ._conn import _connect

COLONNE = "allow_cn_models"
DDL_COLONNE = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE} "
               "BOOLEAN NOT NULL DEFAULT TRUE")


COLONNE_ROUTE = "openrouter_region"
#: The routes, in the order a screen offers them. `global` first: the default.
ROUTES = ("global", "eu", "us")
DDL_ROUTE = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_ROUTE} "
             "TEXT NOT NULL DEFAULT 'global' "
             f"CHECK ({COLONNE_ROUTE} IN ('global', 'eu', 'us'))")


def chine_permise(org_id: int) -> Optional[bool]:
    """May the org's agents run on a model that runs in China? None when the org does
    not exist."""
    with _connect() as conn:
        row = conn.execute(f"SELECT {COLONNE} AS v FROM orgs WHERE id = %s",
                           (int(org_id),)).fetchone()
    return None if row is None else bool(row["v"])


def poser_chine_permise(org_id: int, valeur: bool) -> bool:
    """Sets it. False if the org does not exist."""
    with _connect() as conn:
        row = conn.execute(f"UPDATE orgs SET {COLONNE} = %s WHERE id = %s RETURNING id",
                           (bool(valeur), int(org_id))).fetchone()
    return row is not None


def lire(org_id: int) -> Optional[dict]:
    """Both settings in ONE read: `{allow_cn, openrouter_region}`, None when the org does
    not exist."""
    with _connect() as conn:
        row = conn.execute(f"SELECT {COLONNE} AS cn, {COLONNE_ROUTE} AS route FROM orgs "
                           "WHERE id = %s", (int(org_id),)).fetchone()
    if row is None:
        return None
    return {"allow_cn": bool(row["cn"]), "openrouter_region": row["route"] or "global"}


def route_openrouter(org_id: Optional[int]) -> str:
    """Where OpenRouter routes the org's open models: `global`, `eu` or `us`. `global`
    for no org or an unknown one — the state before the setting."""
    if not org_id:
        return "global"
    with _connect() as conn:
        row = conn.execute(f"SELECT {COLONNE_ROUTE} AS v FROM orgs WHERE id = %s",
                           (int(org_id),)).fetchone()
    return (row["v"] if row else None) or "global"


def poser_route_openrouter(org_id: int, route: str) -> bool:
    """Sets it. Raises `ValueError` on a route outside `ROUTES`; False if the org does
    not exist."""
    if route not in ROUTES:
        raise ValueError(f"unknown OpenRouter region {route!r} (one of {ROUTES})")
    with _connect() as conn:
        row = conn.execute(f"UPDATE orgs SET {COLONNE_ROUTE} = %s WHERE id = %s "
                           "RETURNING id", (route, int(org_id))).fetchone()
    return row is not None
