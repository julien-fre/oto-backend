"""La trace des fichiers retirés des lignes (`app_row_file_deletions`, `docs/apps.md`) : ce
qu'elle garde, qui la lit, ce qu'il en reste quand une personne part."""
from __future__ import annotations

import json
import uuid

import pytest

from oto_mcp import db


@pytest.fixture
def monde(live):
    """Une org, son admin, deux membres, un tableau de l'org."""
    from oto_mcp import org_store
    u = uuid.uuid4().hex[:8]
    chef, ana, bob = (f"{x}_{u}" for x in ("chef", "ana", "bob"))
    for s in (chef, ana, bob):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=chef)
    org_store.add_org_member(org, chef, "org_admin")
    for s in (ana, bob):
        org_store.add_org_member(org, s, "org_member")
    return {"org": org, "chef": chef, "ana": ana, "bob": bob,
            "ns": db.create_datastore("org", str(org), f"t_{u}")}


def _retirer(m, *, joint_par, par) -> int:
    """Un fichier joint puis retiré ; rend son numéro."""
    with db._connect() as conn:
        fid = conn.execute(
            "INSERT INTO app_row_files (ns_id, row_id, org_id, uploaded_by, s3_key, name, "
            "media_type, size) VALUES (%s, 'l1', %s, %s, %s, 'secret.pdf', 'application/pdf', 3) "
            "RETURNING id", (m["ns"], m["org"], joint_par, f"app-files/1/{uuid.uuid4().hex}"),
        ).fetchone()["id"]
    db.apps.row_file_forget(fid, par)
    return fid


def _lire(m, sub, **kw):
    from oto_mcp.capabilities import apps_retraits as R
    from oto_mcp.capabilities._types import RawCtx
    from oto_mcp.capabilities.registry import CAPABILITIES
    cap = next(c for c in CAPABILITIES if c.key == "org.file_deletions")
    assert cap.mcp is None
    inp = R.FileDeletionsInput(org_id=m["org"], **kw)
    return R.FileDeletions(**cap.handler(cap.authz(RawCtx(sub=sub), inp), inp)).model_dump()


def _brut(m) -> list[dict]:
    with db._connect() as conn:
        return conn.execute("SELECT * FROM app_row_file_deletions WHERE org_id = %s ORDER BY id",
                            (m["org"],)).fetchall()


def test_la_trace_dit_quoi_ou_qui_quand_et_rien_d_autre(monde):
    m = monde
    fid = _retirer(m, joint_par=m["ana"], par=m["bob"])
    (l,) = _lire(m, m["chef"])["deletions"]
    assert (l["file_id"], l["table_id"], l["row_id"]) == (fid, str(m["ns"]), "l1")
    assert l["uploaded_by"]["email"] == f"{m['ana']}@example.test"
    assert l["deleted_by"]["email"] == f"{m['bob']}@example.test"
    assert l["deleted_at"] and "secret.pdf" not in json.dumps([l, _brut(m)], default=str)
    with db._connect() as conn:
        assert conn.execute("SELECT 1 FROM app_row_files WHERE id = %s", (fid,)).fetchone() is None


def test_seul_un_administrateur_de_l_org_la_lit(monde):
    from oto_mcp.capabilities._types import AuthzDenied
    m = monde
    _retirer(m, joint_par=m["ana"], par=m["bob"])
    dehors = "dehors_" + uuid.uuid4().hex[:6]
    db.upsert_user(dehors, email=f"{dehors}@example.test")
    for s in (m["ana"], m["bob"], dehors):
        with pytest.raises(AuthzDenied) as e:
            _lire(m, s)
        assert e.value.status == 403


def test_la_page_suivante_reprend_ou_la_precedente_s_arrete(monde):
    m = monde
    ids = [_retirer(m, joint_par=m["ana"], par=m["bob"]) for _ in range(3)]
    un = _lire(m, m["chef"], limit=2)
    deux = _lire(m, m["chef"], limit=2, before=un["next_before"])
    assert [l["file_id"] for l in un["deletions"] + deux["deletions"]] == ids[::-1]
    assert deux["next_before"] is None and un["kept_months"] == 12


@pytest.mark.parametrize("efface,champ", [("ana", "uploaded_by"), ("bob", "deleted_by")])
def test_un_compte_efface_n_y_est_plus_reconnaissable(monde, efface, champ):
    m = monde
    _retirer(m, joint_par=m["ana"], par=m["bob"])
    with db._connect() as conn:
        conn.execute("DELETE FROM users WHERE sub = %s", (m[efface],))
    (l,) = _lire(m, m["chef"])["deletions"]
    assert l[champ] == {"name": None, "email": None, "deleted_account": True}
    autre = "deleted_by" if champ == "uploaded_by" else "uploaded_by"
    assert l[autre]["email"] and not l[autre]["deleted_account"]
    assert m[efface] not in json.dumps(_brut(m), default=str)


def test_un_deposant_deja_efface_au_retrait_n_est_pas_nomme(monde):
    m = monde
    _retirer(m, joint_par="parti-avant", par=m["bob"])
    assert _lire(m, m["chef"])["deletions"][0]["uploaded_by"]["deleted_account"] is True
    assert "parti-avant" not in json.dumps(_brut(m), default=str)


def test_quitter_l_org_garde_le_nom(monde):
    from oto_mcp import org_store
    m = monde
    _retirer(m, joint_par=m["ana"], par=m["bob"])
    for s in (m["ana"], m["bob"]):
        org_store.remove_org_member(m["org"], s)
    (l,) = _lire(m, m["chef"])["deletions"]
    assert l["uploaded_by"]["email"] == f"{m['ana']}@example.test"
    assert l["deleted_by"]["email"] == f"{m['bob']}@example.test"


def test_une_fusion_de_comptes_suit_la_personne(monde):
    m = monde
    _retirer(m, joint_par=m["ana"], par=m["ana"])
    assert db.migrate_sub(m["ana"], m["bob"])
    (l,) = _brut(m)
    assert (l["uploaded_by"], l["deleted_by"]) == (m["bob"], m["bob"])


def test_la_trace_part_a_douze_mois_du_retrait(monde, monkeypatch):
    from oto_mcp import maintenance, media_store
    monkeypatch.setattr(media_store, "supprimer_toutes_versions", lambda cle: 1)
    m = monde
    vieux, recent = (_retirer(m, joint_par=m["ana"], par=m["bob"]) for _ in range(2))
    with db._connect() as conn:
        for fid, age in ((vieux, "12 months 1 minute"), (recent, "12 months -1 minute")):
            conn.execute("UPDATE app_row_file_deletions SET deleted_at = now() - %s::interval "
                         "WHERE file_id = %s", (age, fid))
    # Échue, elle ne se lit plus, même avant le passage.
    assert [l["file_id"] for l in _lire(m, m["chef"])["deletions"]] == [recent]
    assert maintenance.app_row_files(dry_run=True)["deletions_purgeables"] >= 1
    assert maintenance.app_row_files()["deletions_purged"] >= 1
    assert [l["file_id"] for l in _brut(m)] == [recent]


def test_le_retrait_et_sa_trace_vont_ensemble(monde, monkeypatch):
    """La trace refusée par la base : le fichier reste joint, le geste se refait."""
    m = monde
    with db._connect() as conn:
        conn.execute("ALTER TABLE app_row_file_deletions ADD CONSTRAINT bloque CHECK "
                     "(row_id <> 'l1') NOT VALID")
    try:
        with pytest.raises(Exception, match="bloque"):
            _retirer(m, joint_par=m["ana"], par=m["bob"])
    finally:
        with db._connect() as conn:
            conn.execute("ALTER TABLE app_row_file_deletions DROP CONSTRAINT bloque")
    with db._connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM app_row_files WHERE ns_id = %s",
                            (m["ns"],)).fetchone()["n"] == 1
    assert _brut(m) == []
