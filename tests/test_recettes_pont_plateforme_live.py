"""Les lectures de PLATEFORME d'une recette-code (`pont.PLATEFORME_EN_LECTURE`,
19/12/2026) : une liste fermée de lentilles, op par op, jouées comme tout appel du pont
(`meta.executer_cible`) sous l'identité de l'exécutant — la garde de l'outil décide, le
pont n'élève rien. Un membre qui n'est pas opérateur ne lit pas `oto_admin_monitoring`
par une recette plus qu'en direct."""
from __future__ import annotations

import asyncio

import pytest

SUB = "sub-recettes-plateforme"


@pytest.fixture
def serveur(live, monkeypatch):
    from fastmcp import FastMCP

    from oto_mcp import access, db
    from oto_mcp.auth import hooks
    db.upsert_user(SUB, email=f"{SUB}@acme.test", name=SUB)
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: SUB)
    monkeypatch.setattr(hooks, "current_user_sub_from_token", lambda: SUB)
    appels: list[str] = []
    m = FastMCP("t-recettes-plateforme")

    @m.tool()
    def oto_trigger(op: str, trigger_id: int | None = None) -> dict:
        appels.append(f"oto_trigger:{op}")
        return {"triggers": []}

    @m.tool()
    def oto_project(op: str) -> dict:
        appels.append(f"oto_project:{op}")
        return {}
    return m, appels


def _appeler(m, outil, arguments):
    from oto_mcp.recipes import pont
    return asyncio.run(pont.appeleur_de_recette(m, SUB, datastore=None, ecrire=True)(
        outil, arguments))


def test_une_op_qui_lit_passe_par_l_appel_ordinaire(serveur):
    m, appels = serveur
    r = _appeler(m, "oto_trigger", {"op": "list"})
    assert r["ok"], r
    assert appels == ["oto_trigger:list"]


@pytest.mark.parametrize("op", ["update", "run_now", "delete", None])
def test_une_op_de_plateforme_qui_ecrit_n_appelle_rien(serveur, op):
    m, appels = serveur
    r = _appeler(m, "oto_trigger", {"op": op} if op else {})
    assert r["ok"] is False and r["code"] == "write_op_not_allowed"
    assert appels == []


def test_un_outil_de_plateforme_hors_liste_reste_refuse(serveur):
    m, appels = serveur
    r = _appeler(m, "oto_project", {"op": "list"})
    assert r["ok"] is False and appels == []


def test_un_membre_ne_lit_pas_l_admin_par_une_recette(serveur, monkeypatch):
    """Le VRAI outil, sa vraie garde : un compte qui n'est pas opérateur plateforme est
    refusé par le pont comme il le serait en direct."""
    from _mcp_app import static_mcp

    from oto_mcp.capabilities import _mcp_adapter
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: SUB)
    r = _appeler(static_mcp(), "oto_admin_monitoring", {"op": "summary"})
    assert r["ok"] is False
