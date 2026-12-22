"""Le décalage d'échéance des agents programmés (22/12/2026, `runner_tick.decalage_s`).

141 agents programmés allumés tombaient à la minute 0 ; deux travaux du même abonnement
la même minute attendent l'un derrière l'autre. Chaque agent reçoit un décalage STABLE de
0 à 4 min, tiré de son id. Ce banc tient les quatre règles :

- jamais avant l'heure du cron ;
- jamais dans la période suivante (sous 20 % de l'écart, 240 s au plus) ;
- `exact` le retire, l'interrupteur `OTO_TRIGGER_JITTER` fermé aussi ;
- chaque occurrence part UNE fois, heure d'été et d'hiver comprises (Europe/Paris).

Le rejeu simule l'horloge : un tick par minute (décalé de 7 s, comme un vrai tick qui ne
tombe pas pile), qui consomme l'échéance quand elle est passée et calcule la suivante
EXACTEMENT comme `_tick` (`next_due(cron, tz, trigger_id=…)` depuis maintenant).
"""
from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

import pytest
from croniter import croniter

from oto_mcp import runner_tick

UTC = datetime.timezone.utc
PARIS = "Europe/Paris"
IDS = (1, 2, 7, 42, 100, 255, 1000, 4096)


@pytest.fixture
def ouvert(monkeypatch):
    monkeypatch.setenv("OTO_TRIGGER_JITTER", "1")


def _nominales(expr, tz, debut, fin):
    """Toutes les occurrences du cron dans ]debut, fin], en UTC."""
    zone = ZoneInfo(tz)
    it = croniter(expr, debut.astimezone(zone))
    out = []
    while True:
        d = it.get_next(datetime.datetime).astimezone(UTC)
        if d > fin:
            return out
        out.append(d)


def _rejouer(expr, tz, tid, debut, fin, exact=False):
    """Rejoue le tick minute par minute : rend [(nominale, partie_a)] en UTC."""
    due = runner_tick.next_due(expr, tz, debut, trigger_id=tid, exact=exact).astimezone(UTC)
    parties = []
    maintenant = debut + datetime.timedelta(seconds=7)
    while maintenant <= fin:
        if due <= maintenant:
            nominale = runner_tick.echeance_nominale(expr, tz, due).astimezone(UTC)
            parties.append((nominale, due))
            due = runner_tick.next_due(expr, tz, maintenant, trigger_id=tid,
                                       exact=exact).astimezone(UTC)
        maintenant += datetime.timedelta(seconds=60)
    return parties


# Les semaines du changement d'heure 2026 en France : 29/03 (été) et 25/10 (hiver).
SEMAINES = (
    (datetime.datetime(2026, 3, 26, tzinfo=UTC), datetime.datetime(2026, 4, 2, tzinfo=UTC)),
    (datetime.datetime(2026, 10, 22, tzinfo=UTC), datetime.datetime(2026, 10, 29, tzinfo=UTC)),
)
CRONS = ("0 * * * *",          # horaire
         "*/5 * * * *",        # très fréquent : 60 s au plus
         "*/15 7-22 * * *",    # fréquent, en journée
         "*/30 * * * *",       # demi-heure
         "0 9 * * *",          # quotidien
         "30 2 * * *",         # quotidien dans l'heure qui saute / se répète
         "0,5 9 * * 1-5",      # irrégulier : 5 min puis ~24 h
         "0 8 * * 1")          # hebdomadaire


@pytest.mark.parametrize("expr", CRONS)
@pytest.mark.parametrize("semaine", SEMAINES, ids=("ete", "hiver"))
def test_chaque_occurrence_part_une_fois_a_l_heure_ou_apres(ouvert, expr, semaine):
    debut, fin = semaine
    attendues = _nominales(expr, PARIS, debut, fin - datetime.timedelta(minutes=10))
    for tid in IDS:
        parties = _rejouer(expr, PARIS, tid, debut, fin)
        nominales = [n for n, _ in parties]
        assert nominales[:len(attendues)] == attendues, (
            f"{expr} id {tid} : occurrences perdues ou doublées")
        for i, (nominale, partie) in enumerate(parties):
            suivante = runner_tick.next_due(
                expr, PARIS, nominale, trigger_id=None).astimezone(UTC)
            ecart = (suivante - nominale).total_seconds()
            decalage = (partie - nominale).total_seconds()
            assert decalage >= 0, "jamais avant l'heure du cron"
            assert decalage <= runner_tick.DECALAGE_MAX_S
            assert decalage <= 0.2 * ecart, "jamais dans la période suivante"
            assert partie < suivante


def test_le_decalage_est_stable_et_etale(ouvert):
    nominale = datetime.datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    d = {tid: runner_tick.decalage_s(tid, "0 * * * *", PARIS, nominale) for tid in range(1, 201)}
    # Stable : le même id rend le même décalage, à chaque calcul.
    assert all(runner_tick.decalage_s(tid, "0 * * * *", PARIS, nominale) == v
               for tid, v in d.items())
    # Étalé : 200 agents horaires couvrent les 4 minutes, sans s'empiler.
    assert min(d.values()) >= 0 and max(d.values()) < 240
    minutes = {v // 60 for v in d.values()}
    assert minutes == {0, 1, 2, 3}
    assert max(sum(1 for v in d.values() if v // 60 == m) for m in minutes) < 80


def test_un_cron_frequent_est_mis_a_l_echelle_pas_ecrete(ouvert):
    """*/5 : 20 % de 300 s = 60 s. Mis à l'échelle, les agents s'étalent sur [0, 60[ ;
    écrêtés à 60, ils s'empileraient tous à +60 s."""
    nominale = datetime.datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    d = [runner_tick.decalage_s(tid, "*/5 * * * *", PARIS, nominale) for tid in range(1, 101)]
    assert max(d) < 60 and len(set(d)) > 30


def test_exact_retire_le_decalage(ouvert):
    debut, fin = SEMAINES[1]
    for expr in ("0 * * * *", "0 9 * * *"):
        for nominale, partie in _rejouer(expr, PARIS, 42, debut, fin, exact=True):
            assert partie == nominale


def test_interrupteur_ferme_rien_ne_bouge(monkeypatch):
    monkeypatch.delenv("OTO_TRIGGER_JITTER", raising=False)
    apres = datetime.datetime(2026, 12, 22, 7, 30, tzinfo=UTC)
    for tid in IDS:
        assert runner_tick.next_due("0 * * * *", PARIS, apres, trigger_id=tid) == \
            croniter("0 * * * *", apres.astimezone(ZoneInfo(PARIS))).get_next(datetime.datetime)


def test_une_valeur_mal_ecrite_ferme_sans_arreter_l_horloge(monkeypatch):
    """Levée, l'erreur ferait de CHAQUE échéance un « cron inévaluable » : aucun agent ne
    partirait plus. Elle ferme le décalage et se dit au journal."""
    monkeypatch.setenv("OTO_TRIGGER_JITTER", "oui")
    apres = datetime.datetime(2026, 12, 22, 7, 30, tzinfo=UTC)
    d = runner_tick.next_due("0 * * * *", PARIS, apres, trigger_id=42)
    assert d.astimezone(UTC) == datetime.datetime(2026, 12, 22, 8, 0, tzinfo=UTC)


def test_sans_id_aucun_decalage(ouvert):
    apres = datetime.datetime(2026, 12, 22, 7, 30, tzinfo=UTC)
    assert runner_tick.next_due("0 * * * *", PARIS, apres).astimezone(UTC) == \
        datetime.datetime(2026, 12, 22, 8, 0, tzinfo=UTC)


def test_nominale_et_decalage_servi(ouvert):
    apres = datetime.datetime(2026, 12, 22, 7, 30, tzinfo=UTC)
    due = runner_tick.next_due("0 9 * * *", PARIS, apres, trigger_id=255)
    nominale = runner_tick.echeance_nominale("0 9 * * *", PARIS, due)
    assert nominale.astimezone(UTC) == datetime.datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    # Lue comme la base la rend : chaîne naïve en UTC.
    lue = due.astimezone(UTC).replace(tzinfo=None).isoformat(sep=" ")
    t = {"kind": "schedule", "cron": "0 9 * * *", "tz": PARIS, "next_due": lue}
    assert runner_tick.decalage_servi(t) == \
        runner_tick.decalage_s(255, "0 9 * * *", PARIS, nominale)
    assert runner_tick.decalage_servi({"kind": "webhook", "next_due": None}) is None


def test_le_tick_date_l_occurrence_a_son_heure_nominale(ouvert, monkeypatch):
    """L'agent apprend qu'il représente 09:00, pas 09:03 (l'instant décalé)."""
    vu = {}
    t = {"id": 5, "org_id": 2, "cron": "0 9 * * *", "tz": PARIS,
         "next_due": "2026-12-22 08:03:10", "procedure": "veille", "project_id": None,
         "tools": [], "input": "go", "label": None, "max_steps": None,
         "model": "claude-sonnet-5", "exact": False}
    monkeypatch.setattr(runner_tick.db, "due_triggers", lambda limit=50: [t])
    monkeypatch.setattr(runner_tick.db, "consume_due",
                        lambda i, v, p: vu.update(prochaine=p) or True)
    monkeypatch.setattr(runner_tick.db, "perimer_travaux_du_declencheur", lambda *a, **k: 0)
    monkeypatch.setattr(runner_tick.db, "enqueue_job", lambda *a, **k: {"id": 1})
    monkeypatch.setattr(runner_tick, "charge_du_declencheur",
                        lambda t, echeance, **k: vu.update(echeance=echeance) or {"x": 1})
    monkeypatch.setattr(runner_tick, "exigence_manquee", lambda t: None)
    monkeypatch.setattr(runner_tick, "cibles_du_relais", lambda t: [])
    monkeypatch.setattr(runner_tick.org_suspension, "etat", lambda o: None)
    monkeypatch.setattr(runner_tick.procedure_retiree, "archivee", lambda *a: False)
    monkeypatch.setattr(runner_tick._modele, "modele_eteint", lambda *a: False)
    monkeypatch.setattr(runner_tick._abonnement, "raison_de_peremption", lambda *a, **k: "x")
    monkeypatch.setattr(runner_tick.db, "runner_arme", lambda o: {})
    assert runner_tick._tick() == 1
    assert vu["echeance"].astimezone(UTC) == datetime.datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    # La suivante est décalée du même décalage que celui de l'agent 5.
    prochaine = vu["prochaine"]
    nominale = runner_tick.echeance_nominale("0 9 * * *", PARIS, prochaine)
    assert (prochaine - nominale).total_seconds() == runner_tick.decalage_s(
        5, "0 9 * * *", PARIS, nominale)
