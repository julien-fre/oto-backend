"""La route PUBLIQUE d'un formulaire — `GET|POST /f/{token}` (`docs/datastore.md`
§Formulaires publics).

Écrite à la main, hors de la couche capacité, et c'est sa nature : SANS jeton (le
secret est dans le chemin), un corps de formulaire HTML natif, une réponse HTML. Elle
ADAPTE seulement — la décision vit dans `datastore/reception_formulaire.py`, appelée hors
de la boucle (`run_in_threadpool`).

- `GET` → la page (HTML, sans script) ; `Accept: application/json` → l'aperçu en JSON
  (titre, intro, champs, org) pour un client qui rend lui-même ;
- `POST` → une réponse : `application/json` (corps objet) ou le formulaire natif
  (`x-www-form-urlencoded`). Réponse JSON si le client a posté du JSON ou demande du
  JSON ; sinon une page (merci, ou le formulaire réaffiché avec ses fautes).

Le chemin est dans la classe `sensible` de `limite_debit` (secret dans le chemin), et la
réception tient en plus son propre débit par adresse et le plafond du jour.

⚠️ **Aucun 5xx pour une raison métier** : chaque refus prévu a son code
(`FormRefus`). Le seul 500 dit une panne de notre côté, journalisée entière.
"""
from __future__ import annotations

import json
import logging
from urllib.parse import parse_qsl

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from .. import client_trace
from ..datastore import formulaires as fm
from ..datastore import reception_formulaire as rf
from ..entetes_securite import CSP_FORMULAIRE
from . import formulaire_page as page

logger = logging.getLogger(__name__)

#: Le corps accepté, lu en flux et coupé au premier octet de trop.
CORPS_MAX = 64 * 1024

#: Le secret est dans le chemin : ni cache partagé, ni Referer, ni cadre.
ENTETES = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
           "Content-Security-Policy": CSP_FORMULAIRE, "X-Robots-Tag": "noindex"}

_MESSAGES = {
    "fr": {"form_not_found": ("gone", "Ce lien n'est pas valide."),
           "form_closed": ("closed", "Ce formulaire est fermé."),
           "link_used": ("closed", "Ce lien a déjà servi."),
           "org_suspended": ("closed", "Ce formulaire n'est pas disponible."),
           "rate_limited": ("busy", "Trop d'envois depuis cette connexion. Réessayez dans "
                            "quelques minutes."),
           "form_daily_cap": ("busy", "Ce formulaire a reçu le maximum de réponses pour "
                              "aujourd'hui. Réessayez demain."),
           "duplicate_answer": (None, "Une réponse avec ces informations existe déjà."),
           "empty_answer": (None, "Le formulaire est vide."),
           "invalid_fields": (None, "Merci de corriger les champs indiqués."),
           "unknown_field": (None, "Ce formulaire n'a pas ces champs."),
           "thanks": "Merci, vos réponses ont bien été reçues."},
    "en": {"form_not_found": ("gone", "This link is not valid."),
           "form_closed": ("closed", "This form is closed."),
           "link_used": ("closed", "This link has already been used."),
           "org_suspended": ("closed", "This form is not available."),
           "rate_limited": ("busy", "Too many answers from this connection. Try again in "
                            "a few minutes."),
           "form_daily_cap": ("busy", "This form has received its maximum number of "
                              "answers for today. Try again tomorrow."),
           "duplicate_answer": (None, "An answer with these details already exists."),
           "empty_answer": (None, "The form is empty."),
           "invalid_fields": (None, "Please correct the highlighted fields."),
           "unknown_field": (None, "This form does not have these fields."),
           "thanks": "Thank you, your answers were received."},
}


async def _lire_borne(request: Request) -> bytes | None:
    declare = request.headers.get("content-length")
    if declare and declare.isdigit() and int(declare) > CORPS_MAX:
        return None
    morceaux, total = [], 0
    async for morceau in request.stream():
        total += len(morceau)
        if total > CORPS_MAX:
            return None
        morceaux.append(morceau)
    return b"".join(morceaux)


def _veut_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "").lower()


def _json(payload: dict, statut: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=statut, headers=ENTETES)


def _html(corps: str, statut: int = 200) -> HTMLResponse:
    return HTMLResponse(corps, status_code=statut, headers=ENTETES)


def _refus_json(r: fm.FormRefus) -> JSONResponse:
    corps = {"error": r.code, "detail": r.message}
    if r.champs:
        corps["fields"] = r.champs
    return _json(corps, r.statut)


def _refus_html(r: fm.FormRefus, lang: str) -> HTMLResponse:
    titre, texte = _MESSAGES[lang].get(r.code, ("busy", r.message))
    return _html(page.message(lang, titre or "busy", texte), r.statut)


async def form_view(request: Request) -> Response:
    jeton = str(request.path_params.get("token", ""))
    lang = page.langue(request.headers.get("accept-language"))
    try:
        apercu = await run_in_threadpool(rf.apercu, jeton)
    except fm.FormRefus as r:
        return _refus_json(r) if _veut_json(request) else _refus_html(r, lang)
    if _veut_json(request):
        return _json(apercu)
    return _html(page.formulaire(apercu, lang))


async def form_submit(request: Request) -> Response:
    jeton = str(request.path_params.get("token", ""))
    lang = page.langue(request.headers.get("accept-language"))
    ct = (request.headers.get("content-type") or "").lower()
    en_json = "application/json" in ct or _veut_json(request)
    brut = await _lire_borne(request)
    if brut is None:
        r = fm.FormRefus(413, "payload_too_large", "The answers are too large.")
        return _refus_json(r) if en_json else _refus_html(r, lang)
    if "application/json" in ct:
        try:
            data = json.loads(brut or b"{}")
        except ValueError:
            return _refus_json(fm.FormRefus(400, "invalid_body",
                                            "The body is not JSON."))
    else:
        try:
            # Un champ répété (case cochée + valeur cachée) : la dernière valeur gagne.
            data = dict(parse_qsl(brut.decode("utf-8"), keep_blank_values=True))
        except UnicodeDecodeError:
            r = fm.FormRefus(400, "invalid_body", "The body is not UTF-8.")
            return _refus_json(r) if en_json else _refus_html(r, lang)
    ip = client_trace.ip_de_requete(request)
    try:
        rendu = await run_in_threadpool(rf.recevoir, jeton, data, ip)
    except fm.FormRefus as r:
        if en_json:
            return _refus_json(r)
        if r.statut == 400 or r.code == "duplicate_answer":
            # Le formulaire réaffiché, valeurs gardées, fautes en face des champs.
            try:
                apercu = await run_in_threadpool(rf.apercu, jeton)
            except fm.FormRefus as r2:
                return _refus_html(r2, lang)
            alerte = _MESSAGES[lang].get(r.code, (None, r.message))[1]
            return _html(page.formulaire(apercu, lang, valeurs=data,
                                         fautes=r.champs or {}, alerte=alerte), r.statut)
        return _refus_html(r, lang)
    except Exception:  # noqa: BLE001 — le seul 500 : une panne de notre côté
        logger.exception("formulaire public : réception impossible")
        r = fm.FormRefus(500, "form_failed", "Something failed on our side. Try again.")
        return _refus_json(r) if en_json else _refus_html(r, lang)
    message = rendu.get("message") or _MESSAGES[lang]["thanks"]
    if en_json:
        return _json({"ok": True, "message": message})
    return _html(page.message(lang, "thanks", message))
