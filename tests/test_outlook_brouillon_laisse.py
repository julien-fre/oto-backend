"""Un brouillon écrit, puis la suite de sa rédaction qui échoue : ce que l'agent lit.

Rédiger prend plusieurs requêtes (le brouillon, le texte d'une réponse, une par pièce).
Quand une requête qui suit la création échoue, le brouillon EXISTE : l'agent doit
l'apprendre, savoir où il est, et ne pas refaire la création (elle en ferait un second).
Le VRAI `MailClient` (HTTP doublé) et la VRAIE enveloppe d'erreur : la phrase vient de la
bibliothèque, un essai qui la fabriquerait ne verrait pas qu'elle a changé.
"""
import asyncio
import json

import pytest
import requests

OBJET, DESTINATAIRE, FICHIER = "Objet-prive", "claire@prive.example", "bulletin-prive.pdf"
PRIVES = (OBJET, DESTINATAIRE, FICHIER)


class _Resp:
    headers: dict = {}
    request = None

    def __init__(self, status, payload):
        self.status_code = status
        self.content = json.dumps(payload).encode()
        self.text = self.content.decode()

    def json(self):
        return json.loads(self.content)


def _refus(status):
    return _Resp(status, {"error": {"code": "ErrorDeTest", "message":
                                    f"{FICHIER} {OBJET} {DESTINATAIRE} refused"}})


COUPURE = requests.ConnectionError(f"connection aborted {FICHIER}")
DELAI = requests.ReadTimeout(f"read timed out {FICHIER}")


@pytest.fixture
def graph(monkeypatch):
    """`graph(panne, sur=…, brouillon=…)` : la requête dont l'adresse finit par `sur` (ou la
    méthode `sur`) échoue par `panne` ; rend la liste des requêtes reçues."""
    from oto_mcp import file_source

    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr("oto_mcp.auth.microsoft.access_token_for", lambda sub, service: "AT")
    monkeypatch.setattr(file_source, "resolve", lambda src, max_bytes: file_source.
                        ResolvedFile(b"%PDF", FICHIER, "application/pdf"))

    def pose(panne, *, sur="/attachments", brouillon="d1"):
        recues = []

        def request(self, method, url, **kw):
            recues.append((method, url))
            if url.endswith(sur) or method == sur:
                if isinstance(panne, Exception):
                    raise type(panne)(*panne.args)  # la lib réécrit `args`
                return panne
            return _Resp(201, {"id": brouillon, "subject": OBJET, "body": {
                "contentType": "html", "content": "<p>cité</p>"}})

        monkeypatch.setattr("requests.Session.request", request)
        return recues

    return pose


def _refusee(outil, **arguments):
    """L'erreur servie à l'agent, à travers le protocole et l'enveloppe d'erreur."""
    from fastmcp import Client, FastMCP
    from oto_mcp.mcp_errors import ErreurAmont
    from oto_mcp.middleware.error_envelope import ErrorEnvelopeMiddleware
    from oto_mcp.tools import outlook

    async def appel():
        serveur = FastMCP("t")
        serveur.add_middleware(ErrorEnvelopeMiddleware())
        outlook.register(serveur)
        async with Client(serveur) as c:
            return await c.call_tool_mcp(outil, arguments)

    try:
        rendu = asyncio.run(appel())
    except ErreurAmont as e:
        return e.error.message, ((e.error.data or {}).get("oto") or {})
    assert rendu.isError
    return " ".join(b.text for b in rendu.content), {}


NEUF = {"to": [DESTINATAIRE], "subject": OBJET, "body": "Bonjour",
        "attachments": [{"kind": "url", "url": "https://a/x.pdf"}]}


def _dit_le_brouillon(message, suite):
    assert "draft was created, not sent" in message
    assert "Drafts folder" in message and "op='drafts'" in message
    assert "Do not call again" in message
    assert "retry" not in (message + str(suite.get("hint"))).lower()
    assert not suite.get("retryable")
    assert not [p for p in PRIVES if p in message + json.dumps(suite)]


@pytest.mark.parametrize("panne, cause", [
    (_refus(413), "HTTP 413, ErrorDeTest"), (_refus(403), "HTTP 403"),
    (_refus(429), "HTTP 429"), (_refus(500), "HTTP 500"), (_refus(503), "HTTP 503"),
    (_refus(504), "HTTP 504"), (COUPURE, "connection"), (DELAI, "connection")],
    ids=["413", "403", "429", "500", "503", "504", "coupure", "delai"])
@pytest.mark.parametrize("outil, op", [("outlook", "draft"), ("outlook_act", "send")])
def test_piece_refusee_le_brouillon_est_dit(graph, outil, op, panne, cause):
    recues = graph(panne)
    message, suite = _refusee(outil, op=op, **NEUF)
    _dit_le_brouillon(message, suite)
    assert cause in message
    assert len(recues) == 2, "ni nouvelle création, ni envoi"


@pytest.mark.parametrize("panne", [_refus(400), _refus(500), COUPURE],
                         ids=["400", "500", "coupure"])
@pytest.mark.parametrize("sur, manque", [("PATCH", "without your text"),
                                         ("/attachments", "with your text")])
def test_reponse_inachevee_le_brouillon_est_dit(graph, panne, sur, manque):
    graph(panne, sur=sur)
    message, suite = _refusee("outlook", op="draft", reply_to="m1", body="Merci",
                              attachments=NEUF["attachments"])
    _dit_le_brouillon(message, suite)
    assert manque in message


def test_numero_a_barre_non_relu_le_brouillon_est_dit(graph):
    # Le numéro du brouillon porte une barre et Microsoft ne le rend pas à la relecture.
    graph(_refus(404), sur="GET", brouillon="d/1")
    _dit_le_brouillon(*_refusee("outlook", op="draft", **NEUF))


@pytest.mark.parametrize("panne", [_refus(400), _refus(500), COUPURE],
                         ids=["400", "500", "coupure"])
def test_creation_refusee_aucun_brouillon_n_est_annonce(graph, panne):
    graph(panne, sur="/me/messages")
    message, _ = _refusee("outlook", op="draft", **NEUF)
    assert "draft was created" not in message
