"""TLS setup for literature's outbound HTTP clients.

``export.arxiv.org`` answers ``406 Not Acceptable``, with an empty body, to a
TLS handshake carrying both an ALPN extension and the session-ticket extension
— the ClientHello ``ssl.create_default_context()`` produces and httpx sends.
The rejection is keyed on the handshake alone: method, headers, User-Agent,
query, and HTTP version make no difference to it, and a response already in
arXiv's edge cache still returns 200, which is what makes the failure look
intermittent rather than total.

Disabling session tickets drops that extension and the handshake is accepted.
``urllib3`` sets the same option for every connection it makes, which is why
``requests`` reaches the API where httpx does not.
"""

from __future__ import annotations

import ssl

import httpx


def ssl_context() -> ssl.SSLContext:
    """An httpx-configured TLS context with session tickets disabled.

    Built from ``httpx.create_ssl_context()`` so the trust store stays whatever
    httpx would have used — certifi, or the ``SSL_CERT_FILE`` / ``SSL_CERT_DIR``
    override — and certificate verification is unchanged. Session resumption is
    the only thing given up, and a literature client is short-lived enough that
    it had nothing to resume.
    """
    context = httpx.create_ssl_context()
    context.options |= ssl.OP_NO_TICKET
    return context
