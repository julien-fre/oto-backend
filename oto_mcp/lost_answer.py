"""A request whose answer never came: may it have been carried out all the same?

A provider that answers 4xx refused, and a connection never opened carried nothing: the
caller can start over. A timeout, a cut connection or a 5xx says nothing of the kind: the
email may have left, and sending it again would deliver it twice."""
from __future__ import annotations


def unknown_status(status: int) -> bool:
    """Whether an HTTP status that is no success leaves the outcome unknown: everything but
    a 4xx, and a 408 among them (the server gave up waiting)."""
    return not 400 <= status < 500 or status == 408


def never_sent(e: BaseException) -> bool:
    """Whether `e`, raised by `httpx`, came before anything was sent: name not resolved,
    connection refused, not opened in time or not secured, request that cannot be written
    (address, header). Any other error leaves the doubt."""
    import httpx

    return isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
                          httpx.ProxyError, httpx.UnsupportedProtocol,
                          httpx.LocalProtocolError, httpx.InvalidURL, UnicodeError))
