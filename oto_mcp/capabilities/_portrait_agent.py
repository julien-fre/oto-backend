"""Le PORTRAIT d'un agent hébergé : son image (`avatar_url`), sa phrase d'accroche
(`tagline`), la couleur de sa carte (`card_color`, une clé d'une liste fermée) et sa
mascotte (`mascot`, une courte graine que l'écran hache en un visage). Son NOM reste `label` (docs/runner-et-automatisations.md §Portrait d'un
agent).

Ce module porte les règles, une fois, pour toutes les faces :

- **l'accroche** : une ligne, `ACCROCHE_MAX` caractères au plus, rognée ; vide = retirée ;
- **l'image** : une adresse du stockage média de CETTE instance, jamais une adresse libre
  (la liste des agents l'affiche hors de tout cadre isolé : une adresse libre ferait
  appeler un hôte tiers par chaque lecteur) — même règle que la vignette d'une app ;
- **le ménage** : un fichier n'est supprimé du stockage que s'il est rangé sous le
  préfixe de CET agent (`agent-avatars/<trigger_id>/`). Une adresse posée à la main peut
  désigner l'avatar d'une personne, le logo d'une org ou le portrait d'un autre agent :
  la retirer de l'agent ne doit jamais détruire le fichier d'un autre ;
- **la génération** : l'outil `gemini_image_act`, appelé comme sa cible par `oto_call`
  (`tools/meta.executer_cible`) — mêmes gardes, même ligne `tool_calls`, même règlement
  des crédits. Aucun chemin de facturation à part.

⚠️ **Effacer par `null`** : sur la face REST, une clé présente à `null` RETIRE (le corps
JSON distingue absent et `null`, `model_fields_set` le garde). Sur la face MCP, fastmcp
remplit les défauts avant le handler : `null` et absent y arrivent identiques, et `""`
est la seule façon de retirer — acceptée sur les deux faces.
"""
from __future__ import annotations

import contextlib
import logging
import re
from typing import Any, Optional
from urllib.parse import quote, unquote, urlsplit

from .. import db
from ._types import AuthzDenied, DeclaredError, ResolvedCtx

logger = logging.getLogger(__name__)

#: L'accroche : une ligne sous le nom, pas une description.
ACCROCHE_MAX = 140
#: L'adresse d'une image : la borne de la vignette d'une app.
AVATAR_URL_MAX = 2000
#: Le prompt d'une génération demandée par la personne.
PROMPT_MAX = 2000
#: Le préfixe du stockage public sous lequel se range le portrait d'un agent.
PREFIXE = "agent-avatars"
#: L'outil qui dessine, et ce qu'on lui demande : un carré, au plus petit format.
OUTIL = "gemini_image_act"
_FORMAT = {"aspect_ratio": "1:1", "image_size": "1K"}

#: La couleur de la carte : une clé de cette liste fermée, jamais une couleur libre. NULL =
#: automatique (l'écran la dérive de l'image).
COULEURS = ("indigo", "teal", "pink", "violet", "blue", "plum", "coral", "sun", "mint",
            "slate")

#: La mascotte : une courte graine que l'écran hache en un visage, jamais un texte libre.
#: NULL = par défaut (graine = l'id de l'agent).
MASCOTTE_MAX = 40
MASCOTTE_MOTIF = re.compile(r"^[a-z0-9:~_-]+$")

CHAMPS = ("tagline", "avatar_url", "card_color", "mascot")

#: Les refus d'une RETOUCHE du portrait (`oto_trigger op=update`).
REFUS_RETOUCHE = (
    DeclaredError(400, "tagline_too_long", f"`tagline` de plus de {ACCROCHE_MAX} caractères"),
    DeclaredError(400, "invalid_avatar_url",
                  "`avatar_url` hors du stockage média de l'instance"),
    DeclaredError(400, "invalid_card_color",
                  f"`card_color` hors de la liste : {', '.join(COULEURS)}"),
    DeclaredError(400, "invalid_mascot",
                  f"`mascot` hors de la forme : 1 à {MASCOTTE_MAX} caractères parmi "
                  "a-z 0-9 : ~ _ -"),
)
#: Les refus d'un DESSIN (`op=generate_avatar`, `POST …/avatar/generate`).
REFUS_DESSIN = (
    DeclaredError(400, "prompt_too_long", f"`prompt` de plus de {PROMPT_MAX} caractères"),
    DeclaredError(400, "avatar_generation_refused",
                  "l'outil d'images refuse l'appel avant tout envoi (connecteur non activé "
                  "dans l'org, hors de la liste d'outils du travail, niveau d'accès) : rien "
                  "n'est dépensé"),
    DeclaredError(413, "image_too_large",
                  "l'image dessinée dépasse la borne d'image (2 Mo par défaut)"),
    DeclaredError(422, "avatar_not_generated",
                  "le modèle n'a rendu aucune image (prompt filtré) : ses jetons d'entrée "
                  "sont facturés"),
    DeclaredError(502, "avatar_generation_failed",
                  "l'outil d'images a échoué, ou l'image n'a pas pu être relue du stockage"),
    DeclaredError(503, "server_not_ready", "le registre d'outils n'est pas encore lié"),
    DeclaredError(503, "avatar_generation_unavailable",
                  "l'outil d'images n'est pas monté sur cette instance"),
)
REFUS = REFUS_RETOUCHE + REFUS_DESSIN


def base_media() -> Optional[str]:
    from .. import media_store
    try:
        return media_store.public_base()
    except RuntimeError:  # noqa: SILENT — instance sans stockage média : aucune image permise
        return None


def prefixe_de_l_agent(trigger_id: int) -> str:
    """`<base>/agent-avatars/<id>/` — ce qui est À cet agent dans le stockage."""
    base = base_media() or ""
    return f"{base}/{PREFIXE}/{quote(str(int(trigger_id)), safe='')}/"


def est_a_l_agent(url: Optional[str], trigger_id: int) -> bool:
    return bool(url) and base_media() is not None and url.startswith(
        prefixe_de_l_agent(trigger_id))


def retirer_si_a_l_agent(url: Optional[str], trigger_id: int) -> None:
    """Supprime le fichier s'il est rangé sous le préfixe de CET agent ; sinon rien."""
    if est_a_l_agent(url, trigger_id):
        from .. import media_store
        media_store.delete_by_url(url)


def accroche(v: str) -> Optional[str]:
    """L'accroche à écrire : rognée, `None` si vide (retirée)."""
    v = " ".join(str(v).split())
    if len(v) > ACCROCHE_MAX:
        raise AuthzDenied(400, "tagline_too_long",
                          f"`tagline` de {len(v)} caractères : {ACCROCHE_MAX} au plus — "
                          "une ligne sous le nom de l'agent.")
    return v or None


def image(v: str) -> Optional[str]:
    """L'adresse à écrire : `None` si vide (retirée) ; sinon une adresse du stockage
    média de CETTE instance, ou le refus. Base non déclarée = aucune image (fail-closed)."""
    v = str(v).strip()
    if not v:
        return None
    base = base_media()
    if not (len(v) <= AVATAR_URL_MAX and base is not None and v.startswith(base + "/")):
        raise AuthzDenied(400, "invalid_avatar_url",
                          "`avatar_url` must be a file published on this instance's media "
                          "store (upload it with POST /api/me/runner/triggers/{trigger_id}/"
                          "avatar, or generate one with op=generate_avatar).")
    return v


def couleur(v: str) -> Optional[str]:
    """La couleur à écrire : `None` si vide (automatique) ; sinon une clé de `COULEURS`."""
    v = str(v).strip().lower()
    if not v:
        return None
    if v not in COULEURS:
        raise AuthzDenied(400, "invalid_card_color",
                          f"`card_color` {v!r} n'est pas une couleur de carte : l'une de "
                          f"{', '.join(COULEURS)}, ou null (automatique).")
    return v


def mascotte(v: str) -> Optional[str]:
    """La graine à écrire : `None` si vide (par défaut) ; sinon 1 à `MASCOTTE_MAX`
    caractères de `MASCOTTE_MOTIF`, en minuscules."""
    v = str(v).strip().lower()
    if not v:
        return None
    if len(v) > MASCOTTE_MAX or not MASCOTTE_MOTIF.match(v):
        raise AuthzDenied(400, "invalid_mascot",
                          f"`mascot` {v[:60]!r} n'est pas une graine de mascotte : 1 à "
                          f"{MASCOTTE_MAX} caractères parmi a-z 0-9 : ~ _ -, ou null "
                          "(par défaut).")
    return v


_JUGES = {"tagline": accroche, "avatar_url": image, "card_color": couleur,
          "mascot": mascotte}


def champs_du_portrait(ctx: ResolvedCtx, inp: Any) -> dict:
    """Les colonnes du portrait à écrire pour une retouche (`op=update`).

    Absent = inchangé. Une chaîne vide retire. `null` retire sur la face REST quand la
    clé est PRÉSENTE (`model_fields_set`) ; sur la face MCP, `null` = absent (voir l'en-tête)."""
    explicites = set(inp.model_fields_set) if ctx.channel == "rest" else set()
    out: dict = {}
    for champ in CHAMPS:
        v = getattr(inp, champ)
        if v is None:
            if champ in explicites:
                out[champ] = None
            continue
        # Les juges ne lèvent que ces quatre refus ; levés ICI, à la profondeur que le
        # banc des refus déclarés suit depuis `oto_trigger`.
        try:
            out[champ] = _JUGES[champ](v)
        except AuthzDenied as e:
            if e.code == "tagline_too_long":
                raise AuthzDenied(400, "tagline_too_long", e.message)
            if e.code == "invalid_avatar_url":
                raise AuthzDenied(400, "invalid_avatar_url", e.message)
            if e.code == "invalid_card_color":
                raise AuthzDenied(400, "invalid_card_color", e.message)
            raise AuthzDenied(400, "invalid_mascot", e.message)
    return out


def avec_avatars_des_porteurs(rep: dict) -> dict:
    """Pose `owner_avatar_url` (l'avatar du compte propriétaire, `users.avatar_url`) sur
    le ou les agents de la réponse — une lecture pour toute la réponse."""
    agents = ([rep["trigger"]] if isinstance(rep.get("trigger"), dict) else []) + [
        t for t in (rep.get("triggers") or []) if isinstance(t, dict)]
    if not agents:
        return rep
    avatars = db.avatars_des_porteurs([t.get("sub") for t in agents])
    for t in agents:
        t["owner_avatar_url"] = avatars.get(t.get("sub"))
    return rep


def prompt_par_defaut(t: dict) -> str:
    """Ce qu'on demande quand la personne ne dit rien : une mascotte simple, tirée du nom,
    de l'accroche et de la procédure de l'agent."""
    nom = (t.get("label") or t.get("procedure") or "assistant").strip()
    morceaux = [f"A friendly, simple mascot-style character icon for an AI agent named "
                f"\"{nom}\"."]
    if t.get("tagline"):
        morceaux.append(f"What it does: {t['tagline']}.")
    if t.get("procedure") and t.get("procedure") != nom:
        morceaux.append(f"Its job: {str(t['procedure']).replace('-', ' ')}.")
    morceaux.append("Flat vector illustration, one character, centered, bold simple shapes, "
                    "soft friendly colors, plain solid background, square format. No text, "
                    "no letters, no words, no logo.")
    return " ".join(morceaux)


def _cle_du_depot(url: str) -> str:
    """La clé de l'objet privé qu'une URL signée de `upload_private` désigne (style
    virtual-hosted ou chemin) : le chemin décodé d'un niveau, à partir de `tmp/`."""
    chemin = unquote(urlsplit(url).path)
    i = chemin.find("/tmp/")
    if i < 0:
        raise AuthzDenied(502, "avatar_generation_failed",
                          "the generated image could not be read back from storage.")
    return chemin[i + 1:]


async def _appeler_l_outil(ctx: ResolvedCtx, prompt: str) -> dict:
    """`gemini_image_act op=create_image`, exactement comme la cible d'`oto_call` : gardes
    (activation, liste d'outils d'un travail hébergé, niveau d'accès), journal, crédits."""
    from fastmcp.server.context import Context

    from .. import geste, redaction, tool_registry
    from ..auth import hooks as auth_hooks
    from ..mcp_errors import McpError
    from ..tools import meta

    inst = tool_registry.bound_instance()
    if inst is None:
        raise AuthzDenied(503, "server_not_ready", "The tool registry is not bound yet.")
    tool = await meta.resoudre_outil(inst, OUTIL)
    if tool is None:
        raise AuthzDenied(503, "avatar_generation_unavailable",
                          f"`{OUTIL}` is not mounted on this instance.")
    args = {"op": "create_image", "prompt": prompt, **_FORMAT}
    # Hors d'un appel MCP (face REST), l'outil n'a pas de contexte FastMCP : on en pose un
    # lié à l'instance servie, comme l'agent intégré. Dans un appel MCP, celui de l'appel.
    contexte = (Context(fastmcp=inst) if ctx.channel != "mcp"
                else contextlib.nullcontext())
    portee = (geste.portee(geste.CONSOLE, ctx.sub, outil=OUTIL)
              if geste.courant() is None else contextlib.nullcontext())
    try:
        async with contexte:
            with auth_hooks.sub_override(ctx.sub), portee:
                issue = await meta.executer_cible(tool, ctx.sub, OUTIL, OUTIL, args)
    except McpError as e:
        # Une garde (connecteur non activé, hors de la liste du travail, niveau d'accès) :
        # rien n'a été appelé, rien n'est dépensé.
        raise AuthzDenied(400, "avatar_generation_refused",
                          str(getattr(getattr(e, "error", None), "message", "") or e)[:500])
    if not issue.ok:
        raise AuthzDenied(502, "avatar_generation_failed", (issue.message or "")[:500])
    if issue.retenu:
        raise AuthzDenied(502, "avatar_generation_failed",
                          "the org's redaction policy withheld the generated image.")
    out = redaction.extract_payload(issue.result)
    return out if isinstance(out, dict) else {}


def lire_pour_modifier(ctx: ResolvedCtx, trigger_id: int) -> dict:
    """L'agent, si l'appelant peut le MODIFIER — jugé AVANT de dépenser ou de stocker."""
    from . import _acces_agent
    t = db.get_trigger(int(trigger_id), ctx.org_id)
    if not t:
        raise AuthzDenied(404, "trigger_not_found", "automatisation inconnue")
    if _acces_agent.niveau(ctx.sub, ctx.org_id, t) not in _acces_agent.ECRIRE:
        _acces_agent.exiger(ctx, t, _acces_agent.ECRIRE)   # 404 invisible, 403 lecteur
        raise AuthzDenied(403, "trigger_edit_forbidden", "lecture seule")
    return t


def _ranger(trigger_id: int, url_du_depot: str) -> str:
    """L'image déposée en transit par l'outil : relue (bornée), rangée sous le préfixe de
    l'agent ; le dépôt de transit est supprimé."""
    from .. import media_store
    cle = _cle_du_depot(url_du_depot)
    try:
        data = media_store.fetch_object(cle, max_bytes=media_store.max_image_bytes())
    except media_store.MediaError as e:
        if e.status == 413:
            raise AuthzDenied(413, "image_too_large",
                              "the generated image is above the image size limit.")
        raise AuthzDenied(502, "avatar_generation_failed",
                          f"the generated image could not be read back ({e.code}).")
    finally:
        media_store.delete_by_key(cle)   # le dépôt temporaire n'a plus d'usage
    try:
        return media_store.upload_image(PREFIXE, str(int(trigger_id)), data, "")
    except media_store.MediaError as e:
        if e.status == 413:
            raise AuthzDenied(413, "image_too_large",
                              "the generated image is above the image size limit.")
        raise AuthzDenied(502, "avatar_generation_failed",
                          f"the generated image could not be stored ({e.code}).")


async def generer(ctx: ResolvedCtx, trigger_id: int, prompt: Optional[str]) -> str:
    """Dessine le portrait de l'agent, le range sous son préfixe, et le POSE (par la même
    retouche que `op=update avatar_url=…`, l'ancien fichier retiré). Rend l'adresse."""
    from starlette.concurrency import run_in_threadpool

    if prompt is not None and len(prompt) > PROMPT_MAX:
        raise AuthzDenied(400, "prompt_too_long",
                          f"`prompt` de {len(prompt)} caractères : {PROMPT_MAX} au plus.")

    t = await run_in_threadpool(lire_pour_modifier, ctx, int(trigger_id))
    texte = (prompt or "").strip() or prompt_par_defaut(t)
    rendu = await _appeler_l_outil(ctx, texte)
    images = rendu.get("images") or []
    if not images or not images[0].get("url"):
        raise AuthzDenied(422, "avatar_not_generated",
                          "the model returned no image ("
                          f"{rendu.get('finish_reason') or 'no reason given'}"
                          + (f": {str(rendu.get('text'))[:300]}" if rendu.get("text") else "")
                          + "). Try another prompt.")

    url = await run_in_threadpool(_ranger, int(trigger_id), images[0]["url"])
    await run_in_threadpool(poser, ctx, int(trigger_id), url, t.get("avatar_url"))
    return url


def poser(ctx: ResolvedCtx, trigger_id: int, url: Optional[str],
          ancien: Optional[str] = None) -> dict:
    """Pose (ou retire, `url=None`) l'image de l'agent par la retouche ordinaire
    (`oto_trigger op=update`) : mêmes gardes, même droit. Un fichier NEUF rangé pour cette
    pose est retiré si la retouche est refusée — jamais celui qui était déjà en place."""
    from . import runner_triggers as RT
    try:
        return RT._triggers_sync(ctx, RT.TriggerInput(op="update", trigger_id=trigger_id,
                                                      avatar_url=url or ""))
    except Exception:
        if url and url != ancien:
            retirer_si_a_l_agent(url, trigger_id)
        raise
