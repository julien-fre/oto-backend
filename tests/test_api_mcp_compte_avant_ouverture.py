"""Serveur MCP d'une API personnalisée : la connexion est contrôlée avant l'ouverture."""
from __future__ import annotations

import types

import pytest

from oto_mcp.auth import api_oauth
from oto_mcp.connectors import api_mcp


def test_la_connexion_avant_l_ouverture(monkeypatch):
    pose, jeton, partis = {"api_app": 7, "connected_at": "1"}, {"v": "A"}, []

    def oublier(row):
        pose.update(connected_at="2")
        jeton["v"] = "B"
    monkeypatch.setattr(api_oauth, "access_token_for", lambda row, f: jeton["v"])
    monkeypatch.setattr(api_oauth, "oublier", oublier)
    monkeypatch.setattr(api_oauth, "_lire", lambda row: {"meta": dict(pose)})
    monkeypatch.setattr(api_mcp.egress, "check_url", lambda *a, **k: None)

    def post(self, payload):
        partis.append((self.s.headers["Authorization"], payload["method"]))
        if payload["method"] == "tools/call":
            raise api_mcp.McpRefused("mcp_unauthorized", "401")
        corps = b'{"id":%d,"result":{}}' % payload.get("id", 0)
        return types.SimpleNamespace(status_code=200, headers={},
                                     iter_content=lambda n: [corps])
    monkeypatch.setattr(api_mcp._Client, "_post", post)
    with pytest.raises(api_mcp.McpRefused):
        api_mcp._une_fois({"base_url": "https://x.example/mcp", "auth_mode": "oauth2_user",
                           "protocol": "mcp"}, ("member", "1:u", "a"),
                          lambda c: c.request("tools/call"))
    assert partis and {t for t, _ in partis} == {"Bearer A"}
