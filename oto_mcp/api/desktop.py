"""`POST /api/desktop/exchange` — le client de bureau échange le code reçu sur son
écouteur local contre un one-time token de l'annuaire (`oto_mcp/desktop_handoff.py`).

Écrite à la main, de NATURE : la route est SANS AUTH (le code et le vérificateur PKCE
sont la preuve) et l'adaptateur des capacités authentifie toujours. Appelée par le
processus principal du client de bureau, pas par une page : aucun en-tête CORS, aucun
préflight.

Réponses — une seule forme d'échec de code, pour ne servir d'oracle à personne :

- `200 {one_time_token, login_hint, expires_in}` ;
- `400 {"error": "invalid_request"}` : forme du corps ;
- `400 {"error": "invalid_grant"}` : code inconnu, rejoué, échu, `state`, `redirect_uri`
  ou vérificateur faux — le journal du serveur dit lequel ;
- `409 {"error": "ott_unavailable"}` : le compte du code ne peut plus recevoir de token
  (plus d'email primaire) ;
- `429 {"error": "rate_limited"}` : par adresse ;
- `503 {"error": "ott_mint_failed"}` : l'annuaire n'a pas répondu ou n'a pas minté.

Le code est CONSOMMÉ avant le moindre jugement qui peut échouer : un échec, quel qu'il
soit après la signature, le brûle.
"""
from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from .. import client_trace, db, desktop_handoff as noyau
from ..json_body import InvalidJsonBody, read_json_body

_CHAMPS = frozenset({"code", "code_verifier", "state", "redirect_uri"})
_SANS_CACHE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _reponse(payload: dict, status: int, **entetes) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={**_SANS_CACHE, **entetes})


def _consommer(jti: str) -> bool:
    return db.consume_state_jti("desktop_handoff", jti)


def _echanger(corps: dict, ip: str | None, ua: str | None) -> JSONResponse:
    """Le corps de la route, dans le threadpool (base et annuaire sont synchrones)."""
    from ..auth import annuaire

    attente = noyau.prendre_jeton("exchange:adresse", ip or "unknown",
                                  noyau.DEBIT_ECHANGE_ADRESSE)
    if attente is not None:
        noyau.journaliser("exchange", "rate_limited", sub=None, ip=ip, user_agent=ua)
        return _reponse({"error": "rate_limited"}, 429, **{"Retry-After": str(attente)})
    if set(corps) != _CHAMPS or not noyau.echange_valide(
            corps["code"], corps["code_verifier"], corps["state"], corps["redirect_uri"]):
        noyau.journaliser("exchange", "invalid_request", sub=None, ip=ip, user_agent=ua)
        return _reponse({"error": "invalid_request"}, 400)
    verdict = noyau.juger_code(corps["code"], code_verifier=corps["code_verifier"],
                               state=corps["state"], redirect_uri=corps["redirect_uri"],
                               consommer=_consommer)
    if not verdict.accepte:
        noyau.journaliser("exchange", f"invalid_grant:{verdict.motif}", sub=verdict.sub,
                          ip=ip, user_agent=ua)
        return _reponse({"error": "invalid_grant"}, 400)
    sub = verdict.sub
    try:
        email = noyau.email_du_compte(sub)
    except noyau.OttIndisponible as e:
        noyau.journaliser("exchange", f"ott_unavailable:{e}", sub=sub, ip=ip, user_agent=ua)
        return _reponse({"error": "ott_unavailable"}, 409)
    except noyau.AnnuaireInjoignable:
        noyau.journaliser("exchange", "ott_mint_failed:directory", sub=sub, ip=ip,
                          user_agent=ua)
        return _reponse({"error": "ott_mint_failed"}, 503)
    ttl = noyau.ttl_ott()
    jeton = annuaire.mint_one_time_token(email, expires_in=ttl)
    if not jeton:
        noyau.journaliser("exchange", "ott_mint_failed:mint", sub=sub, ip=ip, user_agent=ua)
        return _reponse({"error": "ott_mint_failed"}, 503)
    noyau.journaliser("exchange", "ok", sub=sub, ip=ip, user_agent=ua)
    return _reponse({"one_time_token": jeton, "login_hint": email, "expires_in": ttl}, 200)


async def desktop_exchange(request: Request) -> JSONResponse:
    ip = client_trace.ip_de_requete(request)
    ua = request.headers.get("user-agent")
    try:
        corps = await read_json_body(request)
    except InvalidJsonBody as e:
        noyau.journaliser("exchange", f"invalid_request:{e.code}", sub=None, ip=ip,
                          user_agent=ua)
        return _reponse({"error": "invalid_request"}, 400)
    return await run_in_threadpool(_echanger, corps, ip, ua)
