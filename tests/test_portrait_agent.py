"""Le portrait d'un agent hébergé : son image (`avatar_url`) et son accroche (`tagline`).

Ce que ce banc tient :

- une retouche pose l'accroche (rognée, bornée) et l'image (stockage média de CETTE
  instance seulement) ; absent = inchangé ; `""` retire ; en REST, `null` PRÉSENT retire ;
- une image remplacée, retirée, ou un agent supprimé ne détruisent que le fichier rangé
  sous le préfixe de CET agent — jamais l'avatar d'une personne posé à la main ;
- le droit est celui de `op=update` : un lecteur est refusé, avant d'écrire ou de stocker ;
- le dépôt multipart (`POST …/avatar`) range puis pose, et retire le fichier neuf si la
  pose est refusée ;
- la génération passe par `meta.executer_cible` sur `gemini_image_act` (la facturation de
  l'outil, rien d'autre), relit l'image déposée, la range et la pose.
"""
from __future__ import annotations

import asyncio
import types

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from oto_mcp import db, media_store
from oto_mcp.capabilities import _acces_agent, _portrait_agent as P
from oto_mcp.capabilities import runner_trigger_avatar as RTA
from oto_mcp.capabilities import runner_triggers as RT
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

pytestmark = pytest.mark.usefixtures("agents_sans_partages", "procedures_connues")

BASE = "https://media.invalid"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


@pytest.fixture(autouse=True)
def _stockage(monkeypatch):
    """Base publique déclarée ; le stockage objet est un carnet de bord."""
    monkeypatch.setenv("OTO_MCP_S3_PUBLIC_BASE_URL", BASE)
    carnet = {"uploads": [], "suppressions": [], "lus": [], "supprimes_cle": []}

    def _upload(prefix, owner_id, data, content_type):
        carnet["uploads"].append((prefix, owner_id, len(data)))
        return f"{BASE}/{prefix}/{owner_id}/neuf.png"

    monkeypatch.setattr(media_store, "upload_image", _upload)
    monkeypatch.setattr(media_store, "delete_by_url",
                        lambda url: carnet["suppressions"].append(url))
    return carnet


@pytest.fixture
def agent(monkeypatch):
    """Un agent 3 en base doublée, possédé par l'appelant ; les écritures sont notées."""
    etat = {"t": {"id": 3, "org_id": 2, "sub": "alice", "label": "Veille", "tagline": None,
                  "avatar_url": None, "procedure": "veille-linkedin", "enabled": True},
            "ecrits": [], "niveau": "owner"}
    monkeypatch.setattr(RT.db, "get_trigger",
                        lambda i, o: dict(etat["t"]) if i == 3 else None)

    def _update(i, o, champs, **k):
        etat["ecrits"].append(dict(champs))
        etat["t"].update(champs)
        return dict(etat["t"])

    monkeypatch.setattr(RT.db, "update_trigger", _update)
    monkeypatch.setattr(RT.db, "delete_trigger", lambda i, o: True)
    monkeypatch.setattr(_acces_agent, "niveaux",
                        lambda sub, org_id, agents: {int(t["id"]): etat["niveau"]
                                                     for t in agents})
    return etat


def _ctx(channel=None):
    return ResolvedCtx(sub="alice", org_id=2, channel=channel)


def _appel(ctx, **kw):
    return asyncio.run(RT._triggers(ctx, RT.TriggerInput(**kw)))


# ── l'accroche ────────────────────────────────────────────────────────────────

def test_l_accroche_se_pose_rognee_et_se_sert(agent):
    rep = _appel(_ctx(), op="update", trigger_id=3, tagline="  Veille   LinkedIn  ")
    assert agent["ecrits"] == [{"tagline": "Veille LinkedIn"}]
    assert rep["trigger"]["tagline"] == "Veille LinkedIn"
    assert "owner_avatar_url" in rep["trigger"]


def test_une_accroche_trop_longue_est_refusee_et_rien_n_est_ecrit(agent):
    with pytest.raises(AuthzDenied) as e:
        _appel(_ctx(), op="update", trigger_id=3, tagline="x" * (P.ACCROCHE_MAX + 1))
    assert (e.value.status, e.value.code) == (400, "tagline_too_long")
    assert agent["ecrits"] == []


@pytest.mark.parametrize("channel", ["rest", "mcp", None])
def test_une_chaine_vide_retire_sur_toutes_les_faces(agent, channel):
    agent["t"]["tagline"] = "ancienne"
    _appel(_ctx(channel), op="update", trigger_id=3, tagline="")
    assert agent["ecrits"] == [{"tagline": None}]


def test_en_rest_un_null_present_retire_et_une_cle_absente_ne_touche_rien(agent):
    """Le contrat du front : `tagline: null` / `avatar_url: null` (clé PRÉSENTE) retirent ;
    une clé absente laisse la valeur. La face REST garde `model_fields_set`."""
    agent["t"].update(tagline="ancienne", avatar_url=f"{BASE}/agent-avatars/3/vieux.png")
    _appel(_ctx("rest"), op="update", trigger_id=3, tagline=None, avatar_url=None)
    assert agent["ecrits"] == [{"tagline": None, "avatar_url": None}]
    agent["ecrits"].clear()
    agent["t"].update(tagline="garde", avatar_url=f"{BASE}/agent-avatars/3/v2.png")
    _appel(_ctx("rest"), op="update", trigger_id=3, label="Veille 2")
    assert agent["ecrits"] == [{"label": "Veille 2"}]
    assert agent["t"]["tagline"] == "garde"


def test_en_mcp_un_null_ne_retire_rien(agent):
    """fastmcp remplit les défauts : `null` et absent y sont identiques — seul `""` retire."""
    agent["t"]["tagline"] = "garde"
    inp = RT.TriggerInput(op="update", trigger_id=3, label="x", tagline=None)
    asyncio.run(RT._triggers(_ctx("mcp"), inp))
    assert agent["ecrits"] == [{"label": "x"}]


def test_l_accroche_ne_se_pose_qu_a_update(agent):
    with pytest.raises(AuthzDenied) as e:
        _appel(_ctx(), op="create", procedure="x", cron="5 6 * * *", tools=["a"],
               model="claude-sonnet-5", tagline="hello")
    assert e.value.code == "persona_update_only"


# ── la couleur de la carte ────────────────────────────────────────────────────

@pytest.mark.parametrize("sent, stored", [("teal", "teal"), (" Coral ", "coral"),
                                          ("slate", "slate")])
def test_une_couleur_de_la_liste_se_pose(agent, sent, stored):
    rep = _appel(_ctx("rest"), op="update", trigger_id=3, card_color=sent)
    assert agent["ecrits"] == [{"card_color": stored}]
    assert rep["trigger"]["card_color"] == stored


@pytest.mark.parametrize("sent", ["red", "#ff0000", "indigo; drop", "Teal!"])
def test_une_couleur_hors_liste_est_refusee_et_rien_n_est_ecrit(agent, sent):
    with pytest.raises(AuthzDenied) as e:
        _appel(_ctx(), op="update", trigger_id=3, card_color=sent)
    assert (e.value.status, e.value.code) == (400, "invalid_card_color")
    assert "indigo" in e.value.message
    assert agent["ecrits"] == []


def test_la_couleur_se_retire_par_null_present_ou_vide_et_reste_si_absente(agent):
    agent["t"]["card_color"] = "pink"
    _appel(_ctx("rest"), op="update", trigger_id=3, card_color=None)
    assert agent["ecrits"] == [{"card_color": None}]
    agent["t"]["card_color"] = "pink"
    _appel(_ctx("mcp"), op="update", trigger_id=3, card_color="")
    assert agent["ecrits"][-1] == {"card_color": None}
    agent["t"]["card_color"] = "pink"
    _appel(_ctx("rest"), op="update", trigger_id=3, label="x")
    assert agent["ecrits"][-1] == {"label": "x"} and agent["t"]["card_color"] == "pink"


# ── la mascotte ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("sent, stored", [("fox", "fox"), (" Owl:3~b_c-d ", "owl:3~b_c-d"),
                                          ("a" * 40, "a" * 40)])
def test_une_mascotte_bien_formee_se_pose(agent, sent, stored):
    rep = _appel(_ctx("rest"), op="update", trigger_id=3, mascot=sent)
    assert agent["ecrits"] == [{"mascot": stored}]
    assert rep["trigger"]["mascot"] == stored


@pytest.mark.parametrize("sent", ["a" * 41, "fox face", "fox!", "<svg>", "é"])
def test_une_mascotte_mal_formee_est_refusee_et_rien_n_est_ecrit(agent, sent):
    with pytest.raises(AuthzDenied) as e:
        _appel(_ctx(), op="update", trigger_id=3, mascot=sent)
    assert (e.value.status, e.value.code) == (400, "invalid_mascot")
    assert agent["ecrits"] == []


def test_la_mascotte_se_retire_par_null_present_ou_vide_et_reste_si_absente(agent):
    agent["t"]["mascot"] = "fox"
    _appel(_ctx("rest"), op="update", trigger_id=3, mascot=None)
    assert agent["ecrits"] == [{"mascot": None}]
    agent["t"]["mascot"] = "fox"
    _appel(_ctx("mcp"), op="update", trigger_id=3, mascot="")
    assert agent["ecrits"][-1] == {"mascot": None}
    agent["t"]["mascot"] = "fox"
    _appel(_ctx("rest"), op="update", trigger_id=3, label="x")
    assert agent["ecrits"][-1] == {"label": "x"} and agent["t"]["mascot"] == "fox"


def test_la_liste_fermee_est_celle_du_contrat():
    assert P.COULEURS == ("indigo", "teal", "pink", "violet", "blue", "plum", "coral", "sun",
                          "mint", "slate")


# ── l'image ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", ["https://evil.example/a.png", f"{BASE}.evil.example/a.png",
                                 "javascript:alert(1)"])
def test_une_adresse_hors_du_stockage_de_l_instance_est_refusee(agent, url):
    with pytest.raises(AuthzDenied) as e:
        _appel(_ctx(), op="update", trigger_id=3, avatar_url=url)
    assert (e.value.status, e.value.code) == (400, "invalid_avatar_url")
    assert agent["ecrits"] == []


def test_sans_stockage_declare_aucune_image(agent, monkeypatch):
    monkeypatch.delenv("OTO_MCP_S3_PUBLIC_BASE_URL")
    monkeypatch.delenv("OTO_MCP_S3_ENDPOINT", raising=False)
    with pytest.raises(AuthzDenied) as e:
        _appel(_ctx(), op="update", trigger_id=3, avatar_url=f"{BASE}/agent-avatars/3/a.png")
    assert e.value.code == "invalid_avatar_url"


def test_remplacer_l_image_supprime_l_ancienne_si_elle_est_a_l_agent(agent, _stockage):
    agent["t"]["avatar_url"] = f"{BASE}/agent-avatars/3/vieux.png"
    _appel(_ctx(), op="update", trigger_id=3, avatar_url=f"{BASE}/agent-avatars/3/neuf.png")
    assert agent["ecrits"] == [{"avatar_url": f"{BASE}/agent-avatars/3/neuf.png"}]
    assert _stockage["suppressions"] == [f"{BASE}/agent-avatars/3/vieux.png"]


@pytest.mark.parametrize("ancienne", [f"{BASE}/avatars/bob/photo.png",
                                      f"{BASE}/agent-avatars/31/autre.png",
                                      f"{BASE}/org-logos/2/logo.png"])
def test_retirer_une_image_qui_n_est_pas_a_l_agent_ne_detruit_pas_le_fichier(
        agent, _stockage, ancienne):
    """Une adresse posée à la main peut désigner l'avatar d'une personne, le logo d'une
    org, le portrait d'un AUTRE agent (31 ≠ 3, préfixe fermé par `/`)."""
    agent["t"]["avatar_url"] = ancienne
    _appel(_ctx(), op="update", trigger_id=3, avatar_url="")
    assert agent["ecrits"] == [{"avatar_url": None}]
    assert _stockage["suppressions"] == []


def test_un_lecteur_ne_retouche_pas_le_portrait(agent):
    agent["niveau"] = "viewer"
    with pytest.raises(AuthzDenied) as e:
        _appel(_ctx(), op="update", trigger_id=3, tagline="hello")
    assert (e.value.status, e.value.code) == (403, "trigger_edit_forbidden")
    assert agent["ecrits"] == []


def test_supprimer_l_agent_supprime_son_portrait(agent, _stockage, monkeypatch):
    agent["t"]["avatar_url"] = f"{BASE}/agent-avatars/3/a.png"
    assert _appel(_ctx(), op="delete", trigger_id=3)["ok"] is True
    assert _stockage["suppressions"] == [f"{BASE}/agent-avatars/3/a.png"]


def test_supprimer_l_agent_garde_une_image_qui_n_est_pas_a_lui(agent, _stockage):
    agent["t"]["avatar_url"] = f"{BASE}/avatars/alice/photo.png"
    _appel(_ctx(), op="delete", trigger_id=3)
    assert _stockage["suppressions"] == []


def test_le_retrait_rest_passe_par_la_retouche(agent, _stockage):
    agent["t"]["avatar_url"] = f"{BASE}/agent-avatars/3/a.png"
    rep = asyncio.run(RTA._clear(_ctx("rest"), RTA.AgentAvatarClearInput(trigger_id=3)))
    assert rep == {"ok": True, "avatar_url": None}
    assert agent["ecrits"] == [{"avatar_url": None}]
    assert _stockage["suppressions"] == [f"{BASE}/agent-avatars/3/a.png"]


def test_l_avatar_du_proprietaire_est_servi_en_une_lecture(agent, monkeypatch):
    lus = []
    monkeypatch.setattr(db, "avatars_des_porteurs",
                        lambda subs: lus.append(list(subs)) or {"alice": f"{BASE}/avatars/a.png"})
    rep = _appel(_ctx(), op="update", trigger_id=3, label="Veille")
    assert rep["trigger"]["owner_avatar_url"] == f"{BASE}/avatars/a.png"
    assert lus == [["alice"]]
    deux = P.avec_avatars_des_porteurs({"triggers": [{"sub": "alice"}, {"sub": "bob"}]})
    assert [t["owner_avatar_url"] for t in deux["triggers"]] == [f"{BASE}/avatars/a.png", None]
    assert lus[-1] == ["alice", "bob"], "une lecture pour toute la liste"


# ── le dépôt multipart ────────────────────────────────────────────────────────

class _Claims:
    def __init__(self, sub):
        self.claims = {"sub": sub, "email": f"{sub}@media.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token):
        return _Claims(token)


@pytest.fixture
def client(monkeypatch, agent):
    from oto_mcp import access
    from oto_mcp.api import base, media
    monkeypatch.setattr("oto_mcp.db.get_suspension", lambda sub: None)
    monkeypatch.setattr(base, "alias_drain_armed", lambda: False)
    monkeypatch.setattr(db, "upsert_user", lambda *a, **k: None)
    monkeypatch.setattr(access, "current_org", lambda sub: 2)
    monkeypatch.setattr(access, "get_user_role", lambda sub: "member")
    return TestClient(Starlette(routes=[Route(
        "/api/me/runner/triggers/{trigger_id:int}/avatar",
        base.bind(media.agent_avatar_save, verifier=_Verifier()), methods=["POST"])]))


def _poster(client, tid=3):
    return client.post(f"/api/me/runner/triggers/{tid}/avatar",
                       files={"file": ("a.png", PNG, "image/png")},
                       headers={"Authorization": "Bearer alice"})


def test_le_depot_range_sous_l_agent_et_pose(client, agent, _stockage):
    agent["t"]["avatar_url"] = f"{BASE}/agent-avatars/3/vieux.png"
    r = _poster(client)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "avatar_url": f"{BASE}/agent-avatars/3/neuf.png"}
    assert _stockage["uploads"] == [("agent-avatars", "3", len(PNG))]
    assert agent["ecrits"] == [{"avatar_url": f"{BASE}/agent-avatars/3/neuf.png"}]
    assert _stockage["suppressions"] == [f"{BASE}/agent-avatars/3/vieux.png"]


def test_un_lecteur_ne_depose_rien(client, agent, _stockage):
    agent["niveau"] = "viewer"
    r = _poster(client)
    assert r.status_code == 403 and r.json()["error"] == "trigger_edit_forbidden"
    assert _stockage["uploads"] == [], "le droit se juge avant de stocker un octet"


def test_un_agent_inconnu_rend_404_sans_rien_stocker(client, _stockage):
    r = _poster(client, tid=99)
    assert r.status_code == 404 and r.json()["error"] == "trigger_not_found"
    assert _stockage["uploads"] == []


def test_une_pose_refusee_retire_le_fichier_neuf(client, agent, _stockage, monkeypatch):
    """Le droit tombe entre le jugement et l'écriture : le fichier rangé ne reste pas."""
    def _refus(*a, **k):
        raise AuthzDenied(404, "trigger_not_found", "automatisation inconnue")
    monkeypatch.setattr(RT, "_triggers_sync", _refus)
    r = _poster(client)
    assert r.status_code == 404
    assert _stockage["suppressions"] == [f"{BASE}/agent-avatars/3/neuf.png"]


# ── la génération ─────────────────────────────────────────────────────────────

@pytest.fixture
def outil(monkeypatch, _stockage):
    """`gemini_image_act` résolu dans l'instance liée ; `executer_cible` doublé — c'est
    LUI qui journalise et facture : le banc prouve que la génération passe par là."""
    from oto_mcp import tool_registry
    from oto_mcp.tools import meta
    vu = {"appels": []}
    from fastmcp import FastMCP
    instance = FastMCP("banc-portrait")
    monkeypatch.setattr(tool_registry, "bound_instance", lambda: instance)

    async def _resoudre(inst, name):
        return types.SimpleNamespace(name=name)

    async def _executer(tool, sub, name, demande, args):
        vu["appels"].append({"name": name, "sub": sub, "args": dict(args)})
        return meta.IssueCible(ok=True, result=vu.get("rendu", {
            "images": [{"url": "https://bucket.s3.invalid/tmp/gemini-image/alice/abc/"
                               "img-1.png?X-Amz-Signature=x"}],
            "finish_reason": "STOP"}))

    monkeypatch.setattr(meta, "resoudre_outil", _resoudre)
    monkeypatch.setattr(meta, "executer_cible", _executer)
    monkeypatch.setattr("oto_mcp.redaction.extract_payload", lambda r: r)
    monkeypatch.setattr(media_store, "fetch_object",
                        lambda cle, max_bytes=None: _stockage["lus"].append(cle) or PNG)
    monkeypatch.setattr(media_store, "delete_by_key",
                        lambda cle: _stockage["supprimes_cle"].append(cle))
    return vu


def test_generer_passe_par_l_outil_range_et_pose(agent, outil, _stockage):
    agent["t"].update(tagline="Suit les signaux LinkedIn",
                      avatar_url=f"{BASE}/agent-avatars/3/vieux.png")
    rep = asyncio.run(RTA._generate(_ctx("rest"),
                                    RTA.AgentAvatarGenerateInput(trigger_id=3)))
    assert rep == {"ok": True, "avatar_url": f"{BASE}/agent-avatars/3/neuf.png"}
    (appel,) = outil["appels"]
    assert appel["name"] == "gemini_image_act" and appel["sub"] == "alice"
    assert appel["args"]["op"] == "create_image"
    assert appel["args"]["aspect_ratio"] == "1:1"
    prompt = appel["args"]["prompt"]
    assert "Veille" in prompt and "Suit les signaux LinkedIn" in prompt and "No text" in prompt
    assert _stockage["lus"] == ["tmp/gemini-image/alice/abc/img-1.png"]
    assert _stockage["supprimes_cle"] == ["tmp/gemini-image/alice/abc/img-1.png"]
    assert _stockage["uploads"] == [("agent-avatars", "3", len(PNG))]
    assert agent["ecrits"] == [{"avatar_url": f"{BASE}/agent-avatars/3/neuf.png"}]
    assert _stockage["suppressions"] == [f"{BASE}/agent-avatars/3/vieux.png"]


def test_generer_par_l_outil_mcp_avec_un_prompt(agent, outil):
    rep = _appel(_ctx("mcp"), op="generate_avatar", trigger_id=3, prompt="un hibou")
    assert rep["avatar_url"] == f"{BASE}/agent-avatars/3/neuf.png"
    assert outil["appels"][0]["args"]["prompt"] == "un hibou"


def test_un_lecteur_ne_depense_rien(agent, outil):
    agent["niveau"] = "viewer"
    with pytest.raises(AuthzDenied) as e:
        asyncio.run(RTA._generate(_ctx("rest"), RTA.AgentAvatarGenerateInput(trigger_id=3)))
    assert e.value.code == "trigger_edit_forbidden"
    assert outil["appels"] == [], "le droit se juge avant l'appel payant"


def test_un_modele_qui_refuse_de_dessiner_rend_422(agent, outil, _stockage):
    outil["rendu"] = {"images": [], "finish_reason": "SAFETY", "text": "non"}
    with pytest.raises(AuthzDenied) as e:
        asyncio.run(RTA._generate(_ctx("rest"), RTA.AgentAvatarGenerateInput(trigger_id=3)))
    assert (e.value.status, e.value.code) == (422, "avatar_not_generated")
    assert agent["ecrits"] == [] and _stockage["uploads"] == []


def test_une_garde_de_l_outil_rend_un_refus_nomme(agent, outil, monkeypatch):
    from mcp.types import ErrorData, INVALID_PARAMS

    from oto_mcp.mcp_errors import McpError
    from oto_mcp.tools import meta

    async def _garde(*a, **k):
        raise McpError(ErrorData(code=INVALID_PARAMS, message="connector not activated"))
    monkeypatch.setattr(meta, "executer_cible", _garde)
    with pytest.raises(AuthzDenied) as e:
        asyncio.run(RTA._generate(_ctx("rest"), RTA.AgentAvatarGenerateInput(trigger_id=3)))
    assert (e.value.status, e.value.code) == (400, "avatar_generation_refused")
    assert "not activated" in e.value.message
