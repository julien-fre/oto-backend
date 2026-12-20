"""Le jeton se prend une fois par lancement : un worker xdist ne prend aucune place."""
import _jeton_de_suite as jeton


def test_un_worker_xdist_ne_prend_pas_de_place(monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    avant = len(jeton._TENU)
    assert jeton.prendre(attendre_max_s=0) is None
    assert len(jeton._TENU) == avant


def test_hors_xdist_les_places_sont_bornees(monkeypatch, tmp_path):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setattr(jeton, "_REPERTOIRE", str(tmp_path))
    monkeypatch.setattr(jeton, "_TENU", [])
    monkeypatch.setattr(jeton, "PLACES", 2)
    assert jeton.prendre(attendre_max_s=0) == 0
    assert jeton.prendre(attendre_max_s=0) == 1
    try:
        jeton.prendre(attendre_max_s=0)
        raise AssertionError("une troisième place n'existe pas")
    except TimeoutError:
        pass
