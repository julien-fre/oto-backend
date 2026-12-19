"""`oto-mcp maintenance apps-standard` sur une vraie base : le compte à blanc du
standard de sécurité des apps lit les apps, leurs partages vivants et en attente, et
n'imprime que des identifiants d'app et des comptes."""
from __future__ import annotations

import json
import uuid


def test_le_compte_lit_la_base_et_rend_3_quand_une_app_exposee_est_hors_standard(live,
                                                                                capsys):
    from oto_mcp import db, maintenance, org_store
    u = uuid.uuid4().hex[:8]
    auteur, lecteur = f"auteur_{u}", f"lecteur_{u}"
    for s in (auteur, lecteur):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=auteur)
    hors = {"tables": {"t": {"table": "1", "fields": ["x"], "add": ["x"]}}}
    app = int(db.apps.create(("user", auteur), org, title=f"A {u}", manifest={}, html="",
                             thumbnail=None, by=auteur)["id"])
    with db._connect() as conn:
        conn.execute("UPDATE apps SET manifest = %s::jsonb WHERE id = %s",
                     (json.dumps(hors), app))
    db.grant_resource("app", str(app), "user", lecteur, role="contributor",
                      granted_by=auteur)
    assert maintenance.main(["apps-standard"]) == 3
    sortie = capsys.readouterr().out
    ligne = next(l for l in sortie.splitlines() if f"app #{app} " in l)
    assert "use=1" in ligne and "writes_without_roles=1" in ligne
    assert lecteur not in sortie and "@" not in sortie and "A " + u not in sortie
