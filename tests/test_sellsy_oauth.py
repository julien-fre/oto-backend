"""« Connecter Sellsy » — code d'autorisation + PKCE avec l'app Sellsy de l'instance.

Verrouille : l'URL de connexion (PKCE S256, vérificateur porté par le state signé, pas
de `scope`), le retour (échange avec le vérificateur, rangement `{"refresh_token"}` +
`meta.auth="oauth"` au palier demandé, droits revérifiés), le renouvellement (rotation
écrite SOUS le verrou de la ligne, grant mort ⇒ ligne marquée, faute de config ⇒ rien
de détruit), la carte (Connect offert seulement une fois l'app posée), et le branchement
des outils (jeton d'accès + rappel sur 401, l'accès personnel collé reste servi).

Le protocole vit dans oto-core (`oto.tools.sellsy.auth`) : ici un faux module, pour que
la suite ne dépende pas du tag épinglé.
"""
from __future__ import annotations

import contextlib
import json
import threading
import types
from urllib.parse import parse_qs, urlparse

import pytest

from _app_instance_simule import coffre_depuis_les_reglages

ORG = 7
SUB = "sub-1"


class _AuthError(RuntimeError):
    def __init__(self, msg, status_code=None, error=None):
        super().__init__(msg)
        self.status_code, self.error = status_code, error


class _GrantExpired(_AuthError):
    pass


def _grant(access="at-1", refresh="rt-1", expires_in=86400):
    return types.SimpleNamespace(access_token=access, refresh_token=refresh,
                                 expires_in=expires_in, scope=None)


class _Coeur:
    """Le faux `oto.tools.sellsy.auth` : enregistre les appels, rend des réponses en file."""
    SellsyAuthError = _AuthError
    SellsyGrantExpired = _GrantExpired

    def __init__(self):
        self.appels: list[tuple] = []
        self.refreshs: list = []

    def authorize_url(self, client_id, redirect_uri, state, challenge):
        from urllib.parse import urlencode
        return "https://login.sellsy.test/oauth2/authorization?" + urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})

    def exchange_code(self, client_id, client_secret, code, redirect_uri, verifier):
        self.appels.append(("exchange", client_id, client_secret, code, redirect_uri, verifier))
        return _grant()

    def refresh(self, client_id, client_secret, refresh_token):
        self.appels.append(("refresh", client_id, client_secret, refresh_token))
        r = self.refreshs.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class _Coffre:
    def __init__(self):
        self.lignes: dict[tuple, dict] = {}
        self.rejets: list[tuple] = []
        self.ecritures: list = []

    def get(self, entity_type, entity_id, connector, account=""):
        assert connector == "sellsy"
        ligne = self.lignes.get((entity_type, entity_id, account))
        return dict(ligne) if ligne else None

    def set(self, entity_type, entity_id, connector, secret, set_by=None,
            meta=None, conn=None, account="", expected_version=None):
        assert connector == "sellsy"
        self.lignes[(entity_type, entity_id, account)] = {
            "secret": secret, "meta": dict(meta or {}), "set_by": set_by}
        self.ecritures.append(conn)

    def marquer(self, entity_type, entity_id, provider, account, error, verdict=None):
        self.rejets.append((entity_type, entity_id, account, verdict))


def _reglages(monkeypatch, poses):
    from oto_mcp.db import connector_settings as store
    monkeypatch.setattr(store, "list_connector_settings",
                        lambda key=None, conn=None: [
                            {"scope_type": "platform", "scope_id": "platform",
                             "connector": "sellsy", "key": k, "value": v}
                            for k, v in poses.items()])
    coffre_depuis_les_reglages(monkeypatch)


@pytest.fixture
def env(monkeypatch):
    from oto_mcp import credentials_store
    from oto_mcp.auth import sellsy as sa
    from oto_mcp.connectors import health as connector_health

    _reglages(monkeypatch, {"client_id": "cid", "client_secret": "csec"})
    coffre = _Coffre()
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", coffre.get)
    monkeypatch.setattr(credentials_store, "set_credential", coffre.set)
    monkeypatch.setattr(connector_health, "mark_rejected", coffre.marquer)
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: ORG)
    monkeypatch.setattr("oto_mcp.access.current_group", lambda sub: None)
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: False)
    monkeypatch.setattr("oto_mcp.auth.flow.consume_state", lambda aud, data: True)
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.exemple.test")
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-signature-de-test")
    coeur = _Coeur()
    monkeypatch.setattr(sa, "_coeur", lambda: coeur)
    verrou, conn = threading.Lock(), object()

    @contextlib.contextmanager
    def faux_verrou(row):
        with verrou:
            yield conn

    monkeypatch.setattr(sa, "_verrou_ligne", faux_verrou)
    sa._TOKENS.clear()
    yield types.SimpleNamespace(sa=sa, coffre=coffre, coeur=coeur, conn=conn)
    sa._TOKENS.clear()


def _member_row():
    from oto_mcp import credentials_store
    return ("member", credentials_store.member_id(ORG, SUB), "")


def _start(env, scope="member"):
    url = env.sa.build_auth_url(SUB, scope)
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    return url, q


# ── Démarrage ───────────────────────────────────────────────────────────────

def test_auth_url_is_pkce_s256_with_the_instance_app_and_our_callback(env):
    _, q = _start(env)
    assert q["client_id"] == "cid"
    assert q["code_challenge_method"] == "S256" and q["code_challenge"]
    assert q["redirect_uri"] == "https://mcp.exemple.test/api/sellsy/oauth/callback"
    assert "scope" not in q   # Sellsy grants the scopes ticked on the app
    d = env.sa.read_state(q["state"])
    assert d["sub"] == SUB and d["org"] == ORG and d["scope"] == "member" and d["v"]


def test_org_level_needs_an_org_admin(env):
    with pytest.raises(PermissionError):
        env.sa.build_auth_url(SUB, "org")


def test_missing_app_is_named_with_the_command(env, monkeypatch):
    _reglages(monkeypatch, {"client_id": "cid"})
    with pytest.raises(env.sa.SellsyOAuthError) as e:
        env.sa.build_auth_url(SUB)
    assert "client_secret" in str(e.value) and "oto_admin_connector_setting" in str(e.value)


def test_state_of_another_flow_is_refused(env):
    from oto_mcp.auth import flow as oauth_flow
    alien = oauth_flow.sign_state("hubspot", {"sub": SUB, "org": ORG, "scope": "member",
                                              "v": "x", "jti": "j", "app": ""})
    assert env.sa.read_state(alien) is None


def test_card_offers_connect_only_once_the_app_is_set(env, monkeypatch):
    assert env.sa.app_ready_scopes(SUB) == ["member", "org", "group"]
    _reglages(monkeypatch, {})
    assert env.sa.app_ready_scopes(SUB) == []


def test_callback_route_is_mounted_and_its_query_is_never_logged():
    from oto_mcp.auth import flow as oauth_flow
    from oto_mcp.journal_secrets import requete_secrete
    assert "sellsy" in oauth_flow.load_returns()
    assert oauth_flow.return_for_card("sellsy").callback_path == "/api/sellsy/oauth/callback"
    assert requete_secrete("/api/sellsy/oauth/callback")


# ── Retour ──────────────────────────────────────────────────────────────────

def test_return_exchanges_with_the_verifier_and_stores_the_refresh_token(env):
    _, q = _start(env)
    verifier = env.sa.read_state(q["state"])["v"]
    out = env.sa.RETURN.finish(env.sa.read_state(q["state"]), "the-code")
    assert out == {"account": None, "scope": "member"}
    assert env.coeur.appels == [("exchange", "cid", "csec", "the-code",
                                 "https://mcp.exemple.test/api/sellsy/oauth/callback",
                                 verifier)]
    ligne = env.coffre.lignes[_member_row()]
    assert json.loads(ligne["secret"]) == {"refresh_token": "rt-1"}
    assert ligne["meta"]["auth"] == "oauth" and ligne["meta"]["client_id"] == "cid"
    assert env.coffre.ecritures == [env.conn]          # written under the row lock
    # the exchange's access token is cached: the first call pays no refresh
    assert env.sa.access_token_for_row(_member_row(), ligne["secret"]) == "at-1"
    assert not [a for a in env.coeur.appels if a[0] == "refresh"]


def test_return_rechecks_the_right_to_write_at_org_level(env, monkeypatch):
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: True)
    _, q = _start(env, "org")
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: False)
    from oto_mcp.auth.flow import CompletionRefused
    with pytest.raises(CompletionRefused) as e:
        env.sa.RETURN.finish(env.sa.read_state(q["state"]), "code")
    assert e.value.status == 403 and not env.coffre.lignes


def test_refused_exchange_is_an_exchange_refusal(env, monkeypatch):
    from oto_mcp.auth.flow import OAuthExchangeRefused

    def refuse(*a):
        raise _AuthError("Sellsy refused the code exchange (HTTP 400): invalid_grant", 400)
    monkeypatch.setattr(env.coeur, "exchange_code", refuse)
    _, q = _start(env)
    with pytest.raises(OAuthExchangeRefused):
        env.sa.RETURN.finish(env.sa.read_state(q["state"]), "code")


# ── Renouvellement ──────────────────────────────────────────────────────────

def _oauth_row(env, refresh="rt-1", client_id="cid"):
    row = _member_row()
    env.coffre.lignes[row] = {"secret": env.sa.pack(refresh), "set_by": SUB,
                              "meta": {"auth": "oauth", "client_id": client_id}}
    return row


def test_refresh_rotates_the_refresh_token_under_the_lock(env):
    row = _oauth_row(env)
    env.coeur.refreshs.append(_grant("at-2", "rt-2"))
    assert env.sa.access_token_for_row(row, env.sa.pack("rt-1")) == "at-2"
    assert env.coeur.appels == [("refresh", "cid", "csec", "rt-1")]
    assert json.loads(env.coffre.lignes[row]["secret"]) == {"refresh_token": "rt-2"}
    assert env.coffre.lignes[row]["meta"]["auth"] == "oauth"
    assert env.coffre.ecritures == [env.conn]
    # cached under the NEW refresh token
    assert env.sa.access_token_for_row(row, env.sa.pack("rt-2")) == "at-2"
    assert len(env.coeur.appels) == 1


def test_dead_grant_marks_the_row_and_asks_to_reconnect(env):
    row = _oauth_row(env)
    env.coeur.refreshs.append(_GrantExpired("invalid_grant", 400))
    with pytest.raises(env.sa.SellsyReauthRequired, match="Reconnect"):
        env.sa.access_token_for_row(row, env.sa.pack("rt-1"))
    assert len(env.coffre.rejets) == 1 and env.coffre.rejets[0][:3] == row
    assert row in env.coffre.lignes            # marked, never purged


def test_configuration_fault_destroys_nothing(env):
    row = _oauth_row(env)
    env.coeur.refreshs.append(_AuthError("invalid_client", 401))
    with pytest.raises(env.sa.SellsyOAuthError) as e:
        env.sa.access_token_for_row(row, env.sa.pack("rt-1"))
    assert not isinstance(e.value, env.sa.SellsyReauthRequired)
    assert env.coffre.rejets == [] and env.coffre.ecritures == []


def test_grant_of_another_app_asks_to_reconnect(env):
    row = _oauth_row(env, client_id="old-app")
    with pytest.raises(env.sa.SellsyReauthRequired):
        env.sa.access_token_for_row(row, env.sa.pack("rt-1"))
    assert env.coeur.appels == []


def test_renew_after_401_drops_the_refused_token(env):
    row = _oauth_row(env)
    env.sa._keep(row, "rt-1", "at-old", 86400)
    env.coeur.refreshs.append(_grant("at-new", "rt-2"))
    rc = types.SimpleNamespace(entity_type=row[0], entity_id=row[1], account="",
                               secret=env.sa.pack("rt-1"))
    assert env.sa.renew_after_401(rc, "at-old") == "at-new"


# ── Outils ──────────────────────────────────────────────────────────────────

def _tool(monkeypatch, rc):
    import asyncio
    from unittest.mock import MagicMock
    from fastmcp import FastMCP
    from oto_mcp.tools import sellsy

    cls = MagicMock()
    monkeypatch.setattr("oto.tools.sellsy.SellsyClient", cls)
    monkeypatch.setattr("oto_mcp.access.resolve_credential", lambda provider, **kw: rc)
    m = FastMCP("t")
    sellsy.register(m)
    return asyncio.run(m.get_tool("sellsy_ref")), cls


def test_tools_use_the_access_token_of_an_oauth_row(env, monkeypatch):
    row = _oauth_row(env)
    env.sa._keep(row, "rt-1", "at-cached", 86400)
    rc = types.SimpleNamespace(entity_type=row[0], entity_id=row[1], account="",
                               secret=env.sa.pack("rt-1"),
                               config={"auth": "oauth", "client_id": "cid"},
                               fields={"refresh_token": "rt-1"})
    tool, cls = _tool(monkeypatch, rc)
    tool.fn(kind="steps", pipeline_id=5)
    kwargs = cls.call_args.kwargs
    assert kwargs["access_token"] == "at-cached" and callable(kwargs["renew_token"])
    cls.return_value.list_records.assert_called_once_with(
        "opportunities/pipelines/5/steps", limit=None)


def test_tools_still_serve_a_pasted_personal_access(env, monkeypatch):
    rc = types.SimpleNamespace(config={}, fields={"client_id": "id", "client_secret": "sec"})
    tool, cls = _tool(monkeypatch, rc)
    tool.fn(kind="staffs")
    assert cls.call_args.kwargs == {"client_id": "id", "client_secret": "sec"}


def test_quota_refusal_names_the_exhausted_window():
    from oto_mcp.tools.sellsy import _upstream_message
    e = types.SimpleNamespace(status_code=429, body={}, window="day", retry_after=None)
    assert "daily" in _upstream_message(e) and "every integration" in _upstream_message(e)
    e = types.SimpleNamespace(status_code=429, body={}, window="minute", retry_after=41.2)
    assert "42 s" in _upstream_message(e)


def test_oauth_401_says_reconnect():
    from oto_mcp.tools.sellsy import _upstream_message
    e = types.SimpleNamespace(status_code=401, body="x")
    assert "reconnect" in _upstream_message(e, oauth=True)
    assert "client_id" in _upstream_message(e)


def test_verify_probe_of_an_oauth_row_goes_through_the_locked_path(env, monkeypatch):
    """`connectors.verify` hands the probe `rc.fields`, `rc.config` and the tested row
    (`instance`): a signed-in row is renewed under its lock, never refreshed blind."""
    from unittest.mock import MagicMock
    from oto_mcp.tools.sellsy import _verify

    row = _oauth_row(env)
    env.coeur.refreshs.append(_grant("at-v", "rt-2"))
    cls = MagicMock()
    monkeypatch.setattr("oto.tools.sellsy.SellsyClient", cls)
    _verify({"refresh_token": "rt-1"}, {"auth": "oauth", "client_id": "cid"}, instance=row)
    assert cls.call_args.kwargs == {"access_token": "at-v"}
    assert json.loads(env.coffre.lignes[row]["secret"]) == {"refresh_token": "rt-2"}
    cls.return_value.list_records.assert_called_once_with("staffs", limit=1)
    with pytest.raises(RuntimeError):
        _verify({"refresh_token": "rt-2"}, {"auth": "oauth"}, instance=None)


def test_verify_probe_of_a_pasted_access_uses_client_credentials(monkeypatch):
    from unittest.mock import MagicMock
    from oto_mcp.tools.sellsy import _verify
    cls = MagicMock()
    monkeypatch.setattr("oto.tools.sellsy.SellsyClient", cls)
    _verify({"client_id": "id", "client_secret": "sec"}, {})
    assert cls.call_args.kwargs == {"client_id": "id", "client_secret": "sec"}
