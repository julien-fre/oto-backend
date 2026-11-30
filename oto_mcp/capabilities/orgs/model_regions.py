"""Capacité : OÙ l'org laisse tourner les modèles de ses agents (`orgs.allow_cn_models`)
et OÙ OpenRouter route ses modèles ouverts (`orgs.openrouter_region`).

Un modèle tourne là où sont ses hôtes (`runner_models.hebergement`) ; `cn` dès qu'un seul
de sa liste, un secours compris, est en Chine. Permis par défaut. Écartés par un admin de
l'org : plus proposés (`allowed: false` au catalogue), plus posables
(`model_region_blocked`), et un travail déjà en file sur l'un d'eux est arrêté à la
réservation, raison écrite (`runner_jobs._avec_cle`).

La route OpenRouter (30/11/2026) : `global` (défaut, compte classique, hôtes épinglés),
`eu` ou `us` (routage dans la région, offre Business, `db/regions_de_modeles.py`). Un
modèle qu'OpenRouter ne sert pas dans la région est écarté comme un modèle chinois
(`allowed: false`, `model_region_blocked`, arrêt à la réservation).

Lecture = membre ; écriture = org_admin. Une déclaration → deux surfaces : REST
`/api/orgs/{id}/model-regions` ici, MCP par la console
`oto_org_settings domain=model_regions` (`org_console.py`).
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel

from ... import db
from .._authz import ORG_ADMIN_OF, ORG_MEMBER_OF
from .._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from ..registry import CAPABILITIES

_ID = {"id": "org_id"}
_PATH = "/api/orgs/{id}/model-regions"


class GetRegionsInput(BaseModel):
    org_id: int


Route = Literal["global", "eu", "us"]


class SetRegionsInput(BaseModel):
    org_id: int
    #: Chacun facultatif : seul ce qui est envoyé change. Aucun des deux = refusé.
    allow_cn: Optional[bool] = None
    openrouter_region: Optional[Route] = None


class RegionsDeModeles(BaseModel):
    org_id: int
    #: Les modèles qui tournent en Chine sont-ils permis aux agents de l'org.
    allow_cn: bool
    #: Où OpenRouter route les modèles ouverts : `global`, `eu`, `us`.
    openrouter_region: Route


def lire(org_id: int) -> dict:
    """Les deux réglages de l'org, 404 si elle n'existe pas."""
    reglages = db.regions_de_modeles.lire(org_id)
    if reglages is None:
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    return {"org_id": org_id, **reglages}


def poser(org_id: int, allow_cn: Optional[bool], route: Optional[str]) -> dict:
    """Pose ce qui est envoyé, rend les deux réglages. 400 `missing_setting` sans rien."""
    if allow_cn is None and route is None:
        raise AuthzDenied(400, "missing_setting",
                          "Envoie `allow_cn` (true|false) et/ou `openrouter_region` "
                          "(global|eu|us).")
    if allow_cn is not None and not db.regions_de_modeles.poser_chine_permise(
            org_id, allow_cn):
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    if route is not None and not db.regions_de_modeles.poser_route_openrouter(
            org_id, route):
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    return lire(org_id)


def _get(ctx: ResolvedCtx, inp: GetRegionsInput) -> dict:
    return lire(inp.org_id)


def _set(ctx: ResolvedCtx, inp: SetRegionsInput) -> dict:
    return poser(inp.org_id, inp.allow_cn, inp.openrouter_region)


_ERREURS = (DeclaredError(404, "unknown_org", "l'org n'existe pas"),)
_ERREURS_SET = _ERREURS + (
    DeclaredError(400, "missing_setting", "ni `allow_cn` ni `openrouter_region`"),)

CAPABILITIES += [
    Capability(
        key="org.model_regions.get", handler=_get, Input=GetRegionsInput,
        authz=ORG_MEMBER_OF("org_id"), Output=RegionsDeModeles, errors=_ERREURS,
        description=("Read where the org lets its agents' models run: `allow_cn` = whether "
                     "models with any host in China (`runner.models[].hosting.region` = cn) "
                     "may be used (default true); `openrouter_region` = where OpenRouter "
                     "routes the open models: `global` (default), `eu` or `us` (in-region "
                     "routing: processed only by providers in that region)."),
        rest=RestBinding("GET", _PATH, _ID),
    ),
    Capability(
        key="org.model_regions.set", handler=_set, Input=SetRegionsInput,
        authz=ORG_ADMIN_OF("org_id"), Output=RegionsDeModeles, errors=_ERREURS_SET,
        description=("Set where the org's agent models run; send either field or both. "
                     "`allow_cn`: allow or turn off models that run in China. "
                     "`openrouter_region`: `global` (classic routing, pinned hosts), `eu` "
                     "or `us` (OpenRouter in-region routing; applies from the next claim, "
                     "queued jobs included). A model blocked by either — in China while "
                     "turned off, or not served by OpenRouter in the chosen region — is no "
                     "longer offered (`allowed: false`), cannot be set on an agent "
                     "(`model_region_blocked`), and a job already queued on one is stopped "
                     "at the claim with the reason written. Org admin."),
        rest=RestBinding("PUT", _PATH, _ID),
    ),
]
