"""Handlers des IMAGES de compte et d'organisation — avatar user, logo d'org.

- `POST|DELETE /api/me/avatar`      → avatar de l'utilisateur courant
- `POST|DELETE /api/orgs/{id}/logo` → logo UPLOADÉ de l'org (org_admin)
- `POST /api/me/runner/triggers/{trigger_id}/avatar` → l'image d'un agent hébergé
  (son `DELETE` et `…/avatar/generate` sont des capacités : `runner_trigger_avatar`)

Upload multipart → ne passe PAS par la couche capacité (ADR 0009 = corps JSON
pydantic), d'où des routes écrites à la main. L'URL publique est persistée en clair
(ce n'est pas un secret). Le logo AFFICHÉ reste l'EFFECTIF (upload sinon dérivé
logo.dev du domaine déclaré) : `org_store.effective_logo_url`.

La table de routes (chemins, méthodes, ORDRE) reste assemblée dans
`api.routes.make_routes` ; ce module ne porte que les handlers.
"""
from __future__ import annotations

from fastmcp.server.auth.providers.jwt import JWTVerifier
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse

from .. import db, media_store, org_store
from ..capabilities._types import ContratDeRoute, DeclaredError
from .base import _authenticate, _json, _json_error
from .uploads import CorpsRefuse, lire_multipart_borne


async def _read_upload(request: Request):
    """Parse un multipart, renvoie (data: bytes, err: JSONResponse|None). Le corps est
    borné PENDANT la lecture à la borne d'image (`lire_multipart_borne`), jamais lu
    en entier avant d'être compté."""
    try:
        _form, _upload, data = await lire_multipart_borne(request,
                                                         media_store.max_image_bytes())
    except CorpsRefuse as e:
        return None, _json_error(request, e.status,
                                 "image_too_large" if e.status == 413 else e.code)
    return data, None


async def avatar_save(request: Request, *, verifier: JWTVerifier) -> JSONResponse:
    sub, err = await _authenticate(request, verifier)
    if err:
        return err
    data, err = await _read_upload(request)
    if err:
        return err
    try:
        url = media_store.upload_image("avatars", sub, data, "")
    except media_store.MediaError as e:
        return _json_error(request, e.status, e.code)
    old = (db.get_user(sub) or {}).get("avatar_url")
    db.set_avatar_url(sub, url)
    if old and old != url:
        media_store.delete_by_url(old)
    return _json(request, {"ok": True, "avatar_url": url})


def _org_logo_gate(request: Request, sub: str):
    """Renvoie (org_id, err). 400 id invalide, 404 org inconnue, 403 non-admin."""
    from .. import roles
    try:
        org_id = int(request.path_params["id"])
    except (ValueError, KeyError):
        return None, _json_error(request, 400, "invalid_id")
    if not org_store.get_org(org_id):
        return None, _json_error(request, 404, "unknown_org")
    if not roles.is_org_admin(sub, org_id):
        return None, _json_error(request, 403, "forbidden")
    return org_id, None


async def org_logo_save(request: Request, *, verifier: JWTVerifier) -> JSONResponse:
    sub, err = await _authenticate(request, verifier)
    if err:
        return err
    org_id, err = _org_logo_gate(request, sub)
    if err:
        return err
    data, err = await _read_upload(request)
    if err:
        return err
    try:
        url = media_store.upload_image("org-logos", str(org_id), data, "")
    except media_store.MediaError as e:
        return _json_error(request, e.status, e.code)
    old = (org_store.get_org(org_id) or {}).get("logo_url")
    org_store.set_org_logo(org_id, url)
    if old and old != url:
        media_store.delete_by_url(old)
    return _json(request, {"ok": True, "logo_url": url})


def _agent_a_modifier(sub: str, trigger_id: int):
    """(ctx, agent) si `sub` peut MODIFIER l'agent dans son org courante — sinon le refus
    nommé (`AuthzDenied`), avant que le corps ne soit lu."""
    from .. import access
    from ..capabilities import _acces_agent
    from ..capabilities._types import AuthzDenied, ResolvedCtx
    ctx = ResolvedCtx(sub=sub, org_id=access.current_org(sub),
                      role=access.get_user_role(sub), channel="rest")
    if ctx.org_id is None:
        raise AuthzDenied(400, "no_active_org", "Aucune org active.")
    t = db.get_trigger(trigger_id, ctx.org_id)
    if not t:
        raise AuthzDenied(404, "trigger_not_found", "automatisation inconnue")
    if _acces_agent.niveau(sub, ctx.org_id, t) not in _acces_agent.ECRIRE:
        _acces_agent.exiger(ctx, t, _acces_agent.ECRIRE)   # 404 invisible, 403 lecteur
        raise AuthzDenied(403, "trigger_edit_forbidden", "lecture seule")
    return ctx, t


async def agent_avatar_save(request: Request, *, verifier: JWTVerifier) -> JSONResponse:
    """L'image d'un agent : rangée sous `agent-avatars/<trigger_id>/`, puis posée par la
    retouche ordinaire (`_portrait_agent.poser`, le droit de `oto_trigger op=update`).
    Le droit est jugé AVANT de stocker quoi que ce soit ; une pose refusée retire le
    fichier neuf."""
    from starlette.concurrency import run_in_threadpool

    from .. import geste
    from ..capabilities import _portrait_agent
    from ..capabilities._types import AuthzDenied

    sub, err = await _authenticate(request, verifier)
    if err:
        return err
    try:
        trigger_id = int(request.path_params["trigger_id"])
    except (KeyError, ValueError):
        return _json_error(request, 404, "trigger_not_found")

    try:
        ctx, t = await run_in_threadpool(_agent_a_modifier, sub, trigger_id)
    except AuthzDenied as e:
        return _json_error(request, e.status, e.code, e.message)
    data, err = await _read_upload(request)
    if err:
        return err

    def _poser() -> str:
        url = media_store.upload_image(_portrait_agent.PREFIXE, str(trigger_id), data, "")
        with geste.portee(geste.CONSOLE, sub):
            _portrait_agent.poser(ctx, trigger_id, url, t.get("avatar_url"))
        return url

    try:
        url = await run_in_threadpool(_poser)
    except media_store.MediaError as e:
        return _json_error(request, e.status, e.code)
    except AuthzDenied as e:
        return _json_error(request, e.status, e.code, e.message)
    return _json(request, {"ok": True, "avatar_url": url})


# ── Le contrat publié (#655) ─────────────────────────────────────────────────────
# Routes de NATURE (corps multipart, hors du moule capacité) : elles portent leur
# contrat comme la réception d'un upload signé (`ContratDeRoute`, oto#106). Les refus
# déclarés sont ceux que les handlers ci-dessus rendent — la garde
# `tests/test_capability_declared_errors.py` le vérifie sur le chemin réel.

class AvatarSaved(BaseModel):
    ok: bool
    avatar_url: str


class LogoSaved(BaseModel):
    ok: bool
    logo_url: str


_IMAGE = {
    "type": "object", "required": ["file"],
    "properties": {"file": {
        "type": "string", "format": "binary",
        "description": ("png, jpeg, gif ou webp — jugé sur les OCTETS, jamais sur le "
                        "`Content-Type` déclaré ; 2 Mo au plus par défaut (borne "
                        "réglable par instance, refus `image_too_large` au-delà)")}},
}

_REFUS_IMAGE = (
    DeclaredError(400, "invalid_multipart", "le corps n'est pas un multipart lisible"),
    DeclaredError(400, "missing_file", "aucune partie `file`, ou un fichier vide"),
    DeclaredError(400, "unsupported_type",
                  "ni png, ni jpeg, ni gif, ni webp (jugé sur les octets)"),
    DeclaredError(413, "image_too_large", "au-delà de la borne d'image (2 Mo par défaut)"),
)

avatar_save.contrat = ContratDeRoute(
    description=(
        "Pose mon avatar. Corps multipart, une seule partie `file` : l'image (png, jpeg, "
        "gif ou webp, reconnue à ses octets). L'ancienne image stockée est supprimée. "
        "Rend l'adresse publique de la nouvelle. Pour l'effacer : `DELETE` sur le même "
        "chemin."),
    Output=AvatarSaved,
    errors=_REFUS_IMAGE,
    corps={"POST": {"multipart/form-data": _IMAGE}},
)

org_logo_save.contrat = ContratDeRoute(
    description=(
        "Pose le logo UPLOADÉ de l'org (org_admin). Corps multipart, une seule partie "
        "`file` : l'image (png, jpeg, gif ou webp, reconnue à ses octets). Le logo "
        "AFFICHÉ est l'upload s'il existe, sinon celui dérivé du domaine de marque "
        "déclaré. Pour retirer l'upload : `DELETE` sur le même chemin."),
    Output=LogoSaved,
    errors=(
        DeclaredError(400, "invalid_id", "l'identifiant d'org du chemin n'est pas un entier"),
        DeclaredError(404, "unknown_org", "aucune org sous cet identifiant"),
        DeclaredError(403, "forbidden", "l'appelant n'est pas org_admin de cette org"),
        *_REFUS_IMAGE,
    ),
    corps={"POST": {"multipart/form-data": _IMAGE}},
)


class AgentAvatarSaved(BaseModel):
    ok: bool
    avatar_url: str


agent_avatar_save.contrat = ContratDeRoute(
    description=(
        "Pose l'image d'un agent hébergé. Corps multipart, une seule partie `file` : "
        "l'image (png, jpeg, gif ou webp, reconnue à ses octets, 2 Mo au plus). L'ancienne "
        "image de l'agent est supprimée. Même droit que `oto_trigger op=update` "
        "(propriétaire, admin de l'org, éditeur). Rend l'adresse publique de la nouvelle. "
        "Pour l'effacer : `DELETE` sur le même chemin ; pour la dessiner : "
        "`POST …/avatar/generate`."),
    Output=AgentAvatarSaved,
    errors=(
        DeclaredError(400, "no_active_org", "aucune org active pour l'appelant"),
        DeclaredError(404, "trigger_not_found",
                      "agent inconnu dans l'org, ou invisible pour l'appelant"),
        DeclaredError(403, "trigger_edit_forbidden",
                      "l'appelant voit l'agent mais ne peut pas le modifier"),
        *_REFUS_IMAGE,
    ),
    corps={"POST": {"multipart/form-data": _IMAGE}},
)
