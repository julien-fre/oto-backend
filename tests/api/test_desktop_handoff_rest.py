"""La connexion d'un client de bureau par le navigateur, SUR LES ROUTES SERVIES et une
vraie base (l'anti-rejeu du code est une ligne `upload_tokens_used`, partagée entre
processus).

`POST /api/desktop/handoff` (capacité, session interactive) émet le code ;
`POST /api/desktop/exchange` (sans auth) l'échange contre un one-time token minté à
l'instant pour l'email primaire du compte du code. L'annuaire est bouchonné : aucun
appel ne sort.
"""
from __future__ import annotations

import base64
import hashlib

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp import desktop_handoff as noyau

HANDOFF = "/api/desktop/handoff"
EXCHANGE = "/api/desktop/exchange"
STATE = "S" * 40
VERIFIER = "verifier-" + "x" * 40
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(
    b"=").decode()
RETOUR = "http://127.0.0.1:49152/callback"
SUB = "usr_bureau"
EMAIL = "bureau@desktop.invalid"


class _Claims:
    def __init__(self, sub: str):
        self.claims = {"sub": sub, "email": f"{sub}@desktop.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token: str):
        return _Claims(token)


def _h(sub: str = SUB) -> dict:
    return {"Authorization": f"Bearer {sub}"}


@pytest.fixture(scope="module")
def live(pg_module_dsn):
    import os
    avant = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = pg_module_dsn
    try:
        from oto_mcp.db import init_db
        init_db()
        yield pg_module_dsn
    finally:
        if avant is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = avant


@pytest.fixture(scope="module")
def client(live):
    from oto_mcp.api import routes as api_routes
    return TestClient(Starlette(routes=api_routes.make_routes(_Verifier(),
                                                              mcp_instance=None)))


@pytest.fixture
def annuaire(monkeypatch, live):
    """L'annuaire bouchonné : l'email de chaque compte, et un carnet des mints."""
    from oto_mcp.auth import annuaire as A
    monkeypatch.setenv("DATABASE_URL", live)
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-banc")
    etat = {"emails": {SUB: EMAIL}, "mints": [], "mint": "ott-de-banc", "panne": False}

    def _email(sub, *, strict=False):
        if etat["panne"]:
            raise A.AnnuaireIndisponible("ConnectError")
        return etat["emails"].get(sub)

    def _mint(email, *, expires_in=None):
        etat["mints"].append((email, expires_in))
        return etat["mint"]

    monkeypatch.setattr(A, "logto_user_primary_email", _email)
    monkeypatch.setattr(A, "mint_one_time_token", _mint)
    noyau.vider_seaux()
    yield etat
    noyau.vider_seaux()


def _demande(**kw) -> dict:
    corps = {"state": STATE, "code_challenge": CHALLENGE, "code_challenge_method": "S256",
             "redirect_uri": RETOUR}
    corps.update(kw)
    return corps


def _code(client) -> str:
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 200, r.text
    assert r.json()["expires_in"] == 60
    return r.json()["code"]


def _echange(client, code, **kw):
    corps = {"code": code, "code_verifier": VERIFIER, "state": STATE,
             "redirect_uri": RETOUR}
    corps.update(kw)
    return client.post(EXCHANGE, json=corps)


# ── chemin heureux ────────────────────────────────────────────────────────────

def test_chemin_heureux(client, annuaire):
    r = _echange(client, _code(client))
    assert r.status_code == 200, r.text
    assert r.json() == {"one_time_token": "ott-de-banc", "login_hint": EMAIL,
                        "expires_in": 120}
    assert annuaire["mints"] == [(EMAIL, 120)], "minté À L'ÉCHANGE, 120 s"
    assert r.headers["cache-control"] == "no-store"


def test_le_mint_attend_l_echange(client, annuaire):
    _code(client)
    assert annuaire["mints"] == [], "rien n'est minté à l'émission du code"


def test_la_duree_du_token_se_regle(client, annuaire, monkeypatch):
    monkeypatch.setenv("OTO_DESKTOP_OTT_TTL_S", "90")
    r = _echange(client, _code(client))
    assert r.json()["expires_in"] == 90 and annuaire["mints"] == [(EMAIL, 90)]


def test_l_email_vient_du_serveur_jamais_de_la_requete(client, annuaire):
    r = _echange(client, _code(client), login_hint="autre@desktop.invalid")
    assert r.status_code == 400 and r.json() == {"error": "invalid_request"}
    assert annuaire["mints"] == []


# ── un seul refus pour tout problème de code ──────────────────────────────────

def test_code_rejoue(client, annuaire):
    code = _code(client)
    assert _echange(client, code).status_code == 200
    r = _echange(client, code)
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}
    assert len(annuaire["mints"]) == 1


def test_code_echu(client, annuaire, monkeypatch):
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-banc")
    code, _ = noyau.emettre_code(SUB, state=STATE, code_challenge=CHALLENGE,
                                 redirect_uri=RETOUR, maintenant=1_000)
    r = _echange(client, code)
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}
    assert annuaire["mints"] == []


@pytest.mark.parametrize("champ,valeur", [
    ("state", "T" * 40),
    ("redirect_uri", "http://127.0.0.1:49153/callback"),
    ("code_verifier", "verifier-" + "y" * 40),
])
def test_liaison_fausse_puis_bon_essai(client, annuaire, champ, valeur):
    code = _code(client)
    r = _echange(client, code, **{champ: valeur})
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}
    # Le code est brûlé : le bon essai suivant échoue aussi.
    r = _echange(client, code)
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}
    assert annuaire["mints"] == []


def test_code_inconnu(client, annuaire):
    code = _code(client)
    p, s = code.split(".")
    r = _echange(client, p + "." + s[::-1])
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}


# ── formes ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("corps", [
    _demande(code_challenge_method="plain"),
    _demande(state="court"),
    _demande(code_challenge="x" * 42),
    _demande(redirect_uri="http://localhost:49152/callback"),
    _demande(redirect_uri="http://127.0.0.1:80/callback"),
    _demande(redirect_uri="http://127.0.0.1:70000/callback"),
    _demande(redirect_uri="http://127.0.0.1:49152/callback?next=x"),
    _demande(redirect_uri="https://front.test/callback"),
    {k: v for k, v in _demande().items() if k != "state"},
    _demande(state=["a" * 40]),
])
def test_handoff_refuse_une_forme(client, annuaire, corps):
    r = client.post(HANDOFF, json=corps, headers=_h())
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"


@pytest.mark.parametrize("corps", [
    {},
    {"code": "a.b", "code_verifier": VERIFIER, "state": STATE, "redirect_uri": RETOUR},
    {"code": "x" * 20 + "." + "y" * 20, "code_verifier": "court", "state": STATE,
     "redirect_uri": RETOUR},
    {"code": "x" * 20 + "." + "y" * 20, "code_verifier": VERIFIER, "state": STATE},
    {"code": 1, "code_verifier": VERIFIER, "state": STATE, "redirect_uri": RETOUR},
])
def test_exchange_refuse_une_forme(client, annuaire, corps):
    r = client.post(EXCHANGE, json=corps)
    assert r.status_code == 400 and r.json() == {"error": "invalid_request"}


def test_exchange_refuse_un_corps_illisible(client, annuaire):
    r = client.post(EXCHANGE, content=b"{pas du json",
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 400 and r.json() == {"error": "invalid_request"}


# ── qui peut émettre un code ──────────────────────────────────────────────────

def test_handoff_sans_jeton(client, annuaire):
    assert client.post(HANDOFF, json=_demande()).status_code == 401


def test_handoff_refuse_un_jeton_d_api(client, annuaire):
    r = client.post(HANDOFF, json=_demande(), headers=_h("oto_" + "a" * 40))
    assert r.status_code == 403 and r.json()["error"] == "api_token_forbidden"


def test_handoff_refuse_en_tant_que(annuaire):
    """Sous « voir en tant que », le sub servi est celui du compte CONSULTÉ : un code
    ouvrirait une session à son nom."""
    from oto_mcp import session_org
    from oto_mcp.capabilities import desktop_handoff as cap
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    jeton = session_org.set_view_user(SUB)
    try:
        with pytest.raises(AuthzDenied) as e:
            cap._handoff(ResolvedCtx(sub=SUB, org_id=None), cap.HandoffInput(**_demande()))
    finally:
        session_org.reset_view_user(jeton)
    assert (e.value.status, e.value.code) == (403, "view_as_forbidden")


# ── compte sans token possible, annuaire en panne ─────────────────────────────

def test_compte_sans_email_409_au_handoff(client, annuaire):
    annuaire["emails"].pop(SUB)
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 409 and r.json()["error"] == "ott_unavailable"


def test_compte_d_un_tenant_tiers_409(client, annuaire, monkeypatch):
    from oto_mcp import tenancy

    def _tiers(sub, action):
        raise tenancy.ForeignTenantDirectory("tenant tiers")

    monkeypatch.setattr(tenancy, "require_primary_tenant", _tiers)
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 409 and r.json()["error"] == "ott_unavailable"


def test_annuaire_en_panne_au_handoff_503(client, annuaire):
    annuaire["panne"] = True
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 503 and r.json()["error"] == "directory_unavailable"


def test_email_retire_entre_handoff_et_echange_409(client, annuaire):
    code = _code(client)
    annuaire["emails"].pop(SUB)
    r = _echange(client, code)
    assert r.status_code == 409 and r.json() == {"error": "ott_unavailable"}


def test_mint_en_echec_503(client, annuaire):
    code = _code(client)
    annuaire["mint"] = None
    r = _echange(client, code)
    assert r.status_code == 503 and r.json() == {"error": "ott_mint_failed"}


def test_annuaire_en_panne_a_l_echange_503(client, annuaire):
    code = _code(client)
    annuaire["panne"] = True
    r = _echange(client, code)
    assert r.status_code == 503 and r.json() == {"error": "ott_mint_failed"}


# ── débit ─────────────────────────────────────────────────────────────────────

def test_handoff_429_par_compte(client, annuaire):
    for _ in range(10):
        assert client.post(HANDOFF, json=_demande(), headers=_h()).status_code == 200
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    assert int(r.headers["retry-after"]) >= 1
    # Un autre compte, depuis la même adresse, passe encore.
    annuaire["emails"]["usr_voisin"] = "voisin@desktop.invalid"
    assert client.post(HANDOFF, json=_demande(), headers=_h("usr_voisin")).status_code == 200


def test_handoff_429_par_adresse(client, annuaire):
    for i in range(30):
        sub = f"usr_nat_{i // 10}"
        annuaire["emails"][sub] = f"{sub}@desktop.invalid"
        assert client.post(HANDOFF, json=_demande(), headers=_h(sub)).status_code == 200
    annuaire["emails"]["usr_nat_x"] = "x@desktop.invalid"
    r = client.post(HANDOFF, json=_demande(), headers=_h("usr_nat_x"))
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"


def test_exchange_429_par_adresse(client, annuaire):
    corps = {"code": "x" * 20 + "." + "y" * 20, "code_verifier": VERIFIER,
             "state": STATE, "redirect_uri": RETOUR}
    for _ in range(30):
        assert client.post(EXCHANGE, json=corps).status_code == 400
    r = client.post(EXCHANGE, json=corps)
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"}
    assert int(r.headers["retry-after"]) >= 1


# ── le one-time token part bien à l'annuaire avec SA durée ────────────────────

def test_le_mint_envoie_120_s_a_l_annuaire(monkeypatch):
    """Le vrai `mint_one_time_token`, le fil bouchonné (même banc que
    `tests/test_invitation_duree.py`) : c'est `expiresIn` qui fait foi."""
    import requests

    from oto_mcp.auth import annuaire as A
    vus: dict = {}

    class _Rep:
        def raise_for_status(self):
            pass

        def json(self):
            return {"token": "OTT"}

    monkeypatch.setattr(A, "_logto_base", lambda: "https://annuaire.test")
    monkeypatch.setattr(A, "_mgmt_token", lambda: "m2m")
    monkeypatch.setattr(requests, "post", lambda url, json, **kw: vus.update(json) or _Rep())
    assert A.mint_one_time_token(EMAIL, expires_in=noyau.ttl_ott()) == "OTT"
    assert vus == {"email": EMAIL, "expiresIn": 120}


def test_lecture_stricte_distingue_la_panne(monkeypatch):
    import requests

    from oto_mcp.auth import annuaire as A
    monkeypatch.setattr(A, "_logto_base", lambda: "https://annuaire.test")
    monkeypatch.setattr(A, "_mgmt_token", lambda: "m2m")

    def _panne(*a, **k):
        raise requests.ConnectionError("injoignable")

    monkeypatch.setattr(requests, "get", _panne)
    assert A.logto_user_primary_email(SUB) is None
    with pytest.raises(A.AnnuaireIndisponible):
        A.logto_user_primary_email(SUB, strict=True)
