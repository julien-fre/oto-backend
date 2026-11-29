"""Le portrait d'un agent, en base : les colonnes servies par `_COLS`, écrites par la
retouche, et l'avatar du propriétaire lu en une requête. Joué sur une vraie base (`live`)."""
from __future__ import annotations

ORG = 8310


def test_le_portrait_s_ecrit_se_lit_et_se_retire(live):
    from oto_mcp.db import runner_triggers as rt
    t = rt.create_trigger(ORG, "jane", procedure="veille", tz="UTC", tools=["a"],
                          cron="0 20 * * *", next_due="2000-01-01 00:00:00+00")
    assert t["avatar_url"] is None and t["tagline"] is None and t["mascot"] is None
    url = "https://media.invalid/agent-avatars/%d/a.png" % t["id"]
    t = rt.update_trigger(t["id"], ORG, {"avatar_url": url, "tagline": "Suit la veille",
                                          "card_color": "teal", "mascot": "fox:2"},
                          par="jane")
    assert (t["avatar_url"], t["tagline"], t["card_color"]) == (url, "Suit la veille", "teal")
    assert t["mascot"] == "fox:2" and rt.get_trigger(t["id"], ORG)["mascot"] == "fox:2"
    assert [x["mascot"] for x in rt.list_triggers(ORG)] == ["fox:2"]
    assert rt.get_trigger(t["id"], ORG)["tagline"] == "Suit la veille"
    assert [x["tagline"] for x in rt.list_triggers(ORG)] == ["Suit la veille"]
    t = rt.update_trigger(t["id"], ORG, {"avatar_url": None, "tagline": None,
                                          "card_color": None, "mascot": None}, par="jane")
    assert (t["avatar_url"], t["tagline"], t["card_color"], t["mascot"]) == (
        None, None, None, None)


def test_l_avatar_des_porteurs_en_une_lecture(live):
    from oto_mcp.db import runner_triggers as rt
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("INSERT INTO users (sub, email, avatar_url) VALUES "
                     "('porteur-a', 'a@portrait.invalid', 'https://media.invalid/avatars/a.png'),"
                     "('porteur-b', 'b@portrait.invalid', NULL) ON CONFLICT (sub) DO NOTHING")
    assert rt.avatars_des_porteurs(["porteur-a", "porteur-b", "inconnu", None]) == {
        "porteur-a": "https://media.invalid/avatars/a.png", "porteur-b": None}
    assert rt.avatars_des_porteurs([]) == {}
