"""Un refus PASSAGER du fournisseur recule plus loin qu'un échec ordinaire.

Le 20/10/2026, trois travaux d'un agent webhook sont morts en quatre minutes : leurs
trois tentatives, à +30 s puis +60 s, toutes tombées dans la même fenêtre de
refus de six minutes sur la clé de son org. Un 429 / 529 / 5xx recule désormais de
2 min, puis 10 min ; tout autre échec garde le linéaire (+30 s × tentatives).

La voie `chat/completions` recule de même, mais seulement entre deux tentatives d'un même
travail (`_recul_long`) : `refus_passager`, que lisent le médecin et par lui l'alerte, ne
la reconnaît pas.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from oto_mcp.db.runner_jobs import _recul_long, refus_passager


@pytest.mark.parametrize("motif", [
    "fin_anormale (rate_limit, HTTP 429 : Rate limit reached for requests)",
    "RateLimitError : HTTP 429 rate_limit_error — Number of request tokens has exceeded",
    "InternalServerError : HTTP 529 overloaded_error — Overloaded",
    "fin_anormale (server_error, HTTP 500 : API Error)",
    "APIStatusError : HTTP 503 — Service Unavailable",
])
def test_un_refus_passager_se_reconnait(motif):
    assert refus_passager(motif)
    assert _recul_long(motif)


@pytest.mark.parametrize("motif", [
    None,
    "",
    "boom",
    "fin_anormale (authentication_failed, HTTP 401 : invalid x-api-key)",
    "fin_anormale (billing_error, HTTP 400 : Your credit balance is too low)",
    "fin_anormale (cle_sans_workspace, HTTP 400 : clé d'organisation Anthropic : …)",
    "fin_anormale (max_tokens)",
    "/api/me/runs/thread → 401 : invalid_api_token",
    # un nombre qui ressemble à un statut, sans être un statut HTTP
    "appel_outil_mal_encode (salesforce_query) après 5290 jetons",
    # 403 : la clé n'a pas le droit — rien ne change en attendant
    "fin_anormale (permission_error, HTTP 403 : forbidden)",
    # 501 / 505 : le fournisseur ne sait pas faire, il n'est pas indisponible
    "APIStatusError : HTTP 501 — Not Implemented",
    "APIStatusError : HTTP 505 — HTTP Version Not Supported",
])
def test_une_cle_refusee_ou_un_echec_ordinaire_n_en_est_pas_un(motif):
    """Attendre plus longtemps ne répare ni une clé refusée, ni un crédit épuisé."""
    assert not refus_passager(motif)
    assert not _recul_long(motif or "")


def _recul(d, job_id, org_id):
    """Le recul posé par la conclusion : `due_at` − NOW() au moment de la lecture."""
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        row = conn.execute(
            "SELECT due_at - NOW() AS recul FROM runner_jobs WHERE id = %s AND org_id = %s",
            (job_id, org_id)).fetchone()
    return row["recul"]


def _echouer(d, org_id, worker, motif):
    """Rend le travail réservable maintenant, le réserve, le conclut en échec."""
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() WHERE org_id = %s "
                     "AND status = 'pending'", (org_id,))
    job = d.claim_next_job(org_id, worker, lease_seconds=60)
    assert job, "le travail doit être réservable"
    d.complete_job(job["id"], worker, False, error=motif)
    return job["id"]


def test_un_refus_passager_recule_de_2_puis_10_minutes(live):
    from oto_mcp import db as d

    org = 9301
    d.enqueue_job(org, "start", payload={"procedure": "p"})
    motif = "fin_anormale (rate_limit, HTTP 429 : Rate limit reached)"

    jid = _echouer(d, org, "w-passager", motif)
    assert timedelta(seconds=110) < _recul(d, jid, org) <= timedelta(seconds=120)

    _echouer(d, org, "w-passager", motif)
    assert timedelta(seconds=590) < _recul(d, jid, org) <= timedelta(seconds=600)

    _echouer(d, org, "w-passager", motif)
    assert d.get_job(jid, org)["status"] == "failed", "le plafond de tentatives reste le même"


def test_un_echec_ordinaire_garde_le_recul_lineaire(live):
    from oto_mcp import db as d

    org = 9302
    d.enqueue_job(org, "start", payload={"procedure": "p"})

    jid = _echouer(d, org, "w-ordinaire", "boom")
    assert timedelta(seconds=20) < _recul(d, jid, org) <= timedelta(seconds=30)

    _echouer(d, org, "w-ordinaire", "fin_anormale (authentication_failed, HTTP 401 : x)")
    assert timedelta(seconds=50) < _recul(d, jid, org) <= timedelta(seconds=60)


# ── Reprise : un marqueur DÉFINITIF l'emporte sur un marqueur passager ─────────
# Le motif porte le corps de la réponse du fournisseur : un statut ou un mot passager
# peut y voisiner une cause définitive. Le quota épuisé d'OpenAI arrive en HTTP 429.

@pytest.mark.parametrize("motif", [
    'HTTP 429 : {"error": {"message": "You exceeded your current quota", '
    '"type": "insufficient_quota", "code": "insufficient_quota"}}',
    "fin_anormale (rate_limit, HTTP 429 : quota mensuel épuisé)",
    "fin_anormale (billing_error, HTTP 400 : credit balance too low — rate_limit tier 1)",
    "HTTP 400 : invalid_request_error — server_error is not a valid value for `role`",
    "fin_anormale (authentication_failed, HTTP 401 : overloaded header rejected)",
    "HTTP 503 : authentication service unavailable for this key — unauthorized",
])
def test_un_marqueur_definitif_l_emporte_sur_un_marqueur_passager(motif):
    """Un refus définitif ne passe JAMAIS pour un refus passager : il garde le
    linéaire d'avant, attendre dix minutes ne réparerait rien."""
    assert not refus_passager(motif)
    assert not _recul_long(motif)


def test_le_recul_passager_est_plafonne_a_10_minutes(live):
    """`max_attempts` n'a pas de borne haute à l'enfilage : sans plafond, le ×5
    tiendrait la 4e tentative 50 min, la 6e six heures, la 10e des années."""
    from oto_mcp import db as d

    org = 9303
    d.enqueue_job(org, "start", payload={"procedure": "p"}, max_attempts=6)
    motif = "InternalServerError : HTTP 529 overloaded_error — Overloaded"

    jid = _echouer(d, org, "w-plafond", motif)
    for _ in range(4):
        _echouer(d, org, "w-plafond", motif)
        assert timedelta(seconds=590) < _recul(d, jid, org) <= timedelta(seconds=600)
    job = d.get_job(jid, org)
    assert job["status"] == "pending" and job["attempts"] == 5
    _echouer(d, org, "w-plafond", motif)
    assert d.get_job(jid, org)["status"] == "failed", "la relance reste comptée"


def test_un_quota_epuise_en_429_garde_le_recul_lineaire(live):
    from oto_mcp import db as d

    org = 9304
    d.enqueue_job(org, "start", payload={"procedure": "p"})
    jid = _echouer(d, org, "w-quota", 'HTTP 429 : {"error": {"type": "insufficient_quota"}}')
    assert timedelta(seconds=20) < _recul(d, jid, org) <= timedelta(seconds=30)


# ── La voie OpenAI-compatible : `chat/completions → <statut> : <corps>` ─────────

# Motif réel du 09/12/2026 : trois tentatives en quatre minutes, toutes dans la même
# fenêtre de saturation de l'hôte.
_CHAT_429 = (
    "RuntimeError : chat/completions → 429 : {'message': 'Provider returned error', "
    "'code': 429, 'metadata': {'raw': 'deepseek/deepseek-v4-pro is temporarily "
    "rate-limited upstream. Please retry shortly, or add your own provider key to use "
    "your own limits: https://openrouter.ai/workspaces/default/byok', 'provider_name': "
    "'Baidu', 'is_byok': False, 'provider_error_code': 'rpm_rate_limit_exceeded'")
_CHAT_PASSAGERS = [_CHAT_429] + [
    f"RuntimeError : chat/completions → {statut} : no healthy upstream"
    for statut in (429, 500, 502, 503, 504, 529)]
_CHAT_400_MOT_PASSAGER = (
    "RuntimeError : chat/completions → 400 : server_error is not a valid role")


@pytest.mark.parametrize("motif", _CHAT_PASSAGERS)
def test_un_refus_passager_de_chat_completions_recule_loin(motif):
    assert _recul_long(motif)


@pytest.mark.parametrize("motif", [
    "RuntimeError : chat/completions → 402 : Payment required",
    "RuntimeError : chat/completions → 404 : no such model",
    # un argument refusé, même s'il cite un mot passager
    _CHAT_400_MOT_PASSAGER,
    "RuntimeError : chat/completions → 429 : {'code': 'insufficient_quota'}",
    "RuntimeError : chat/completions → 501 : not implemented",
    # un 429 de NOTRE backend (limite de dépense du jour) n'est pas celui du fournisseur
    "RuntimeError : réservation du tour 4 refusé (/api/me/runner/jobs → 429 : "
    "daily_spend_limit) : le déroulé s'arrête, l'appel sortirait du budget",
])
def test_un_refus_definitif_de_chat_completions_garde_le_lineaire(motif):
    assert not _recul_long(motif)


@pytest.mark.parametrize("motif", _CHAT_PASSAGERS)
def test_le_medecin_ne_relance_pas_un_refus_de_chat_completions(motif):
    """Le classement ne suit PAS le recul : `refus_passager` ferait enfiler un travail
    neuf, qui recommence tout, et tairait l'alerte au titulaire (côté plateforme)."""
    from oto_mcp import medecin_agents as M
    from oto_mcp.db.alertes_agents import MOTIF_TETE

    assert not refus_passager(motif)
    for lu in (motif, motif[:MOTIF_TETE]):
        classe, cote = M.classer(lu)
        assert (classe, cote) == ("inconnu", "inconnu")
        assert not M._a_relancer({"classe": classe, "cote": cote})


def test_un_4xx_de_chat_completions_garde_son_classement():
    """Le recul de ce motif raccourcit, son classement d'avant ne bouge pas."""
    from oto_mcp import medecin_agents as M

    assert M.classer(_CHAT_400_MOT_PASSAGER) == ("refus_passager", "plateforme")


def test_un_429_de_chat_completions_recule_de_2_puis_10_minutes(live):
    from oto_mcp import db as d

    org = 9305
    d.enqueue_job(org, "start", payload={"procedure": "p"})

    jid = _echouer(d, org, "w-chat", _CHAT_429)
    assert timedelta(seconds=110) < _recul(d, jid, org) <= timedelta(seconds=120)

    _echouer(d, org, "w-chat", _CHAT_429)
    assert timedelta(seconds=590) < _recul(d, jid, org) <= timedelta(seconds=600)

    _echouer(d, org, "w-chat", _CHAT_429)
    assert d.get_job(jid, org)["status"] == "failed", "le plafond de tentatives reste le même"


def test_un_4xx_de_chat_completions_garde_le_recul_lineaire(live):
    from oto_mcp import db as d

    org = 9306
    d.enqueue_job(org, "start", payload={"procedure": "p"})
    jid = _echouer(d, org, "w-chat-400", _CHAT_400_MOT_PASSAGER)
    assert timedelta(seconds=20) < _recul(d, jid, org) <= timedelta(seconds=30)


def test_l_alerte_au_titulaire_part_encore_apres_trois_travaux_morts(live):
    """De la conclusion à l'alerte, sur la base : trois travaux morts d'un 429 de
    `chat/completions` ouvrent un épisode que le médecin ne prend pas à son compte."""
    from oto_mcp import db as d
    from oto_mcp import medecin_agents as M
    from oto_mcp.db import alertes_agents, episodes_agents
    from oto_mcp.db import runner_triggers as rt

    org = 9307
    agent = rt.create_trigger(org, "jane", procedure="veille", tz="UTC", tools=["a"],
                              cron="0 6 * * *", next_due="2999-01-01 00:00:00+00",
                              label="Veille")["id"]
    for _ in range(3):
        d.enqueue_job(org, "start", payload={"trigger_id": agent}, max_attempts=1)
        jid = _echouer(d, org, "w-alerte", _CHAT_429)
        assert d.get_job(jid, org)["status"] == "failed"

    panne = next(p for p in episodes_agents.pannes_en_cours() if p["trigger_id"] == agent)
    classe, cote = M.classer(panne["motif"])
    episodes_agents.ouvrir_ou_rafraichir(
        org_id=org, trigger_id=agent, classe=classe, cote=cote, motif=panne["motif"],
        job_id=panne["job_id"], travaux=panne["travaux"])

    assert agent in {a["trigger_id"] for a in alertes_agents.agents_bloques(3)}
    assert agent not in episodes_agents.agents_soignes_par_nous(
        [agent], vus_depuis=M.FRAICHEUR)


# ── L'échéance suivante du déclencheur borne l'attente longue ──────────────────

def _agent(org, minutes, *, kind="schedule", enabled=True):
    """Un déclencheur dont la prochaine échéance tombe dans `minutes` (None : aucune)."""
    from oto_mcp.db import runner_triggers as rt
    from oto_mcp.db._conn import _connect

    tid = rt.create_trigger(org, "jane", procedure="veille", tz="UTC", tools=["a"],
                            cron="*/5 * * * *", next_due="2999-01-01 00:00:00+00",
                            label="Veille")["id"]
    with _connect() as conn:
        conn.execute("UPDATE runner_triggers SET next_due = NOW() + make_interval(mins => %s),"
                     " kind = %s, enabled = %s WHERE id = %s", (minutes, kind, enabled, tid))
    return tid


def _avancer(org, minutes):
    """Le temps passe : l'échéance se rapproche d'autant."""
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("UPDATE runner_triggers SET next_due = next_due - "
                     "make_interval(mins => %s) WHERE org_id = %s", (minutes, org))


def _secondes(d, jid, org):
    return round(_recul(d, jid, org).total_seconds())


def test_un_agent_toutes_les_5_minutes_meurt_avant_l_echeance_et_l_alerte_part(live):
    """Trois occurrences de suite, l'horloge jouée : l'échéance ne périme rien, chaque
    travail finit `failed`, l'épisode reste annonçable."""
    from oto_mcp import db as d
    from oto_mcp.db import alertes_agents, episodes_agents

    org = 9310
    agent = _agent(org, 5)
    for _ in range(3):
        d.enqueue_job(org, "start", payload={"trigger_id": agent})
        ecoule = 0
        for attendu in (30, 60):
            jid = _echouer(d, org, "w-5min", _CHAT_429)
            assert attendu - 5 <= _secondes(d, jid, org) <= attendu
            ecoule += attendu
        assert ecoule < 300
        _echouer(d, org, "w-5min", _CHAT_429)
        assert d.perimer_travaux_du_declencheur(agent, org) == 0
        assert d.get_job(jid, org)["status"] == "failed"

    assert agent in {a["trigger_id"] for a in alertes_agents.agents_bloques(3)}
    assert agent in {p["trigger_id"] for p in episodes_agents.pannes_en_cours()}


@pytest.mark.parametrize("org, minutes, attendu", [
    (9311, 10, 30),    # 2 + 10 min ne tiennent pas, même si 2 min tiendraient
    (9312, 12, 30),
    (9313, 15, 120),
    (9314, 60, 120),
])
def test_la_premiere_attente_compte_tout_ce_qui_reste(live, org, minutes, attendu):
    from oto_mcp import db as d

    d.enqueue_job(org, "start", payload={"trigger_id": _agent(org, minutes)})
    jid = _echouer(d, org, "w-reste", _CHAT_429)
    assert attendu - 5 <= _secondes(d, jid, org) <= attendu


@pytest.mark.parametrize("org, ecoule, attendu", [
    (9315, 2, 600),    # 13 min restent : les 10 min tiennent
    (9316, 6, 60),     # la tentative a duré : 9 min restent, la suivante périmerait
])
def test_la_decision_se_reprend_a_la_seconde_tentative(live, org, ecoule, attendu):
    from oto_mcp import db as d

    d.enqueue_job(org, "start", payload={"trigger_id": _agent(org, 15)})
    _echouer(d, org, "w-reprise", _CHAT_429)
    _avancer(org, ecoule)
    jid = _echouer(d, org, "w-reprise", _CHAT_429)
    assert attendu - 5 <= _secondes(d, jid, org) <= attendu


@pytest.mark.parametrize("org, agent", [
    (9317, None),                                        # à la main, campagne
    (9318, {"minutes": None, "kind": "webhook"}),
    (9319, {"minutes": 5, "enabled": False}),            # éteint : rien ne périmera
])
def test_sans_echeance_l_attente_reste_longue(live, org, agent):
    from oto_mcp import db as d

    charge = {"trigger_id": _agent(org, **agent)} if agent else {"procedure": "p"}
    d.enqueue_job(org, "start", payload=charge)
    jid = _echouer(d, org, "w-libre", _CHAT_429)
    assert 115 <= _secondes(d, jid, org) <= 120


def test_un_http_429_ne_regarde_pas_l_echeance(live):
    """Le recul des motifs déjà reconnus par `refus_passager` ne change pas."""
    from oto_mcp import db as d

    org = 9320
    d.enqueue_job(org, "start", payload={"trigger_id": _agent(org, 5)})
    jid = _echouer(d, org, "w-http", "RateLimitError : HTTP 429 rate_limit_error")
    assert 115 <= _secondes(d, jid, org) <= 120


def test_l_echeance_se_lit_sans_attendre_un_verrou(live):
    """Le déclencheur tenu par une autre transaction ne retarde pas la conclusion."""
    from oto_mcp import db as d
    from oto_mcp.db._conn import _connect

    org = 9321
    agent = _agent(org, 5)
    d.enqueue_job(org, "start", payload={"trigger_id": agent})
    job = d.claim_next_job(org, "w-verrou", lease_seconds=60)
    with _connect() as tenue:
        tenue.execute("SELECT 1 FROM runner_triggers WHERE id = %s FOR UPDATE", (agent,))
        with ThreadPoolExecutor(1) as fil:
            fait = fil.submit(d.complete_job, job["id"], "w-verrou", False, error=_CHAT_429)
            assert fait.result(timeout=10)["status"] == "pending"
