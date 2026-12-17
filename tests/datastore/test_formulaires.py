"""Les formulaires publics — la LOGIQUE, sans base (`datastore/formulaires.py`).

1. `definir` : seules des colonnes déclarées, de premier niveau, écrivables et d'un
   type saisissable entrent ; les valeurs cachées aussi ;
2. `juger` : la ligne est CONSTRUITE depuis les champs du formulaire — une clé reçue
   hors formulaire (`_id`, une couche, une autre colonne) est refusée, jamais transmise ;
3. la page : aucun script, tout échappé ;
4. le seau par adresse refuse au-delà de sa rafale.
"""
from __future__ import annotations

import pytest

from oto_mcp.datastore import formulaires as fm

SCHEMA = {"fields": [
    {"key": "nom", "type": "text", "label": "Nom complet"},
    {"key": "email", "type": "email"},
    {"key": "ca", "type": "number"},
    {"key": "forme", "type": "enum", "options": ["SAS", "SARL"]},
    {"key": "rgpd", "type": "bool"},
    {"key": "source", "type": "text"},
    {"key": "score", "type": "number", "readonly": True},
    {"key": "brut", "type": "json"},
    {"key": "statut", "type": "text"},
]}


def _form(fields, hidden=None):
    champs, caches = fm.definir(SCHEMA, fields, hidden)
    return {"fields": champs, "hidden": caches}


# ── 1. definir ─────────────────────────────────────────────────────────────────

def test_definir_normalise_les_champs_et_reprend_le_libelle_de_la_colonne():
    champs, caches = fm.definir(SCHEMA, ["nom", {"key": "email", "required": True}],
                                {"source": "site"})
    assert champs[0] == {"key": "nom", "label": "Nom complet", "required": False,
                         "help": None, "multiline": False}
    assert champs[1]["required"] is True and champs[1]["label"] == "email"
    assert caches == {"source": "site"}


@pytest.mark.parametrize("fields, motif", [
    ([], "non-empty"),
    (["inconnue"], "not a declared column"),
    (["score"], "readonly"),
    (["brut"], "type `json`"),
    (["_id"], "reserved"),
    (["nom.comment"], "layer"),
    (["nom", "nom"], "twice"),
    ([{"key": "nom", "script": 1}], "Unknown field attribute"),
])
def test_definir_refuse_ce_qu_un_formulaire_ne_doit_pas_remplir(fields, motif):
    with pytest.raises(ValueError, match=motif):
        fm.definir(SCHEMA, fields)


def test_une_valeur_cachee_suit_les_memes_regles():
    with pytest.raises(ValueError, match="readonly"):
        fm.definir(SCHEMA, ["nom"], {"score": 3})
    with pytest.raises(ValueError, match="both shown and hidden"):
        fm.definir(SCHEMA, ["nom"], {"nom": "x"})
    with pytest.raises(ValueError, match="scalar"):
        fm.definir(SCHEMA, ["nom"], {"source": {"a": 1}})


def test_plafond_borne():
    assert fm.borne_du_plafond(None) == fm.PLAFOND_DEFAUT
    with pytest.raises(ValueError):
        fm.borne_du_plafond(fm.PLAFOND_MAX + 1)


# ── 2. juger ───────────────────────────────────────────────────────────────────

def test_la_ligne_ne_porte_que_les_champs_du_formulaire_et_ses_valeurs_cachees():
    f = _form(["nom", "email", "ca", "forme", "rgpd"], {"source": "site"})
    ligne = fm.juger(f, SCHEMA, {"nom": " Ada ", "email": "a@b.fr", "ca": "1 200,5",
                                 "forme": "SAS", "rgpd": "on", fm.HONEYPOT: ""})
    assert ligne == {"nom": "Ada", "email": "a@b.fr", "ca": 1200.5, "forme": "SAS",
                     "rgpd": True, "source": "site"}


@pytest.mark.parametrize("cle", ["_id", "statut", "nom.comment", "score"])
def test_une_cle_hors_formulaire_est_refusee_jamais_transmise(cle):
    f = _form(["nom"])
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, {"nom": "Ada", cle: "x"})
    assert e.value.code == "unknown_field" and cle in e.value.champs


def test_les_fautes_sont_nommees_par_champ():
    f = _form([{"key": "nom", "required": True}, "email", "ca", "forme"])
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, {"nom": "", "email": "pas-un-email", "ca": "abc",
                             "forme": "SNC"})
    assert e.value.statut == 400 and e.value.code == "invalid_fields"
    assert e.value.champs == {"nom": "required", "email": "not an email address",
                              "ca": "not a number", "forme": "not one of the proposed choices"}


def test_valeur_trop_longue_ou_pas_texte_refusee():
    f = _form(["nom"])
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, {"nom": "x" * (fm.MAX_VALEUR + 1)})
    assert "longer" in e.value.champs["nom"]
    with pytest.raises(fm.FormRefus):
        fm.juger(f, SCHEMA, {"nom": {"$gt": ""}})
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, ["nom"])
    assert e.value.code == "invalid_body"


def test_reponse_vide_refusee():
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(_form(["nom"]), SCHEMA, {"nom": "  "})
    assert e.value.code == "empty_answer"


def test_les_options_sont_relues_au_schema_du_moment():
    f = _form(["forme"])
    plus = {"fields": [{"key": "forme", "type": "enum", "options": ["SAS", "SCI"]}]}
    assert fm.vue_publique(f, plus)[0]["options"] == ["SAS", "SCI"]
    assert fm.juger(f, plus, {"forme": "SCI"}) == {"forme": "SCI"}
    # Une colonne retirée du schéma n'est plus servie, ni acceptée.
    assert fm.vue_publique(f, {"fields": []}) == []


# ── 3. la page ─────────────────────────────────────────────────────────────────

def test_la_page_n_a_aucun_script_et_echappe_tout():
    from oto_mcp.api import formulaire_page as page
    from oto_mcp.entetes_securite import CSP_FORMULAIRE
    apercu = {"title": "<script>x</script>", "intro": "a & b", "org_name": "<b>Org</b>",
              "org_logo_url": "javascript:alert(1)",
              "fields": [{"key": 'k"><x', "label": "<i>L</i>", "type": "text",
                          "required": True}]}
    out = page.formulaire(apercu, "fr", valeurs={'k"><x': "</textarea><script>"})
    assert "<script" not in out and "javascript:" not in out
    assert "&lt;script&gt;x&lt;/script&gt;" in out and "&lt;b&gt;Org" in out
    assert fm.HONEYPOT in out
    assert "script-src" not in CSP_FORMULAIRE and "form-action 'self'" in CSP_FORMULAIRE


# ── 4. débit ───────────────────────────────────────────────────────────────────

def test_le_seau_refuse_au_dela_de_la_rafale():
    s = fm._Seau(par_heure=1, rafale=3)
    assert [s.prendre("ip") for _ in range(4)] == [True, True, True, False]
    assert s.prendre("autre")
