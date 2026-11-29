"""Email delivery goes through Gmail's HTTPS API and reports the truth.

Mail uses Gmail's documented HTTPS endpoint:

  POST https://oauth2.googleapis.com/token   (refresh the admin token)
  POST https://gmail.googleapis.com/gmail/v1/users/me/messages/send

The message is an RFC 2822 MIME blob, base64url-encoded in `raw`, and the send
call is authenticated with a short-lived access token. Sources:
https://developers.google.com/workspace/gmail/api/guides/sending
https://developers.google.com/workspace/gmail/api/auth/scopes

Callers rely on a boolean result: False means no email was accepted, so the
forgot-password audit trail can record a failure and an invite can be cancelled
instead of returning a false "Invitation sent" success.
"""

import base64

import httpx
import pytest

from src.identity.services import email_service as email_module
from src.identity.services.email_service import EmailService

# conftest's autouse fixture makes mail *look* configured for the route tests.
# Capture the real classmethod at import time (before that fixture runs) so this
# file still tests the actual configuration logic and the short-circuit.
_REAL_IS_CONFIGURED = EmailService.is_configured

_SAVED_FIELDS = (
    "CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN", "FROM_EMAIL", "FROM_NAME",
    "TOKEN_URL", "API_URL", "TIMEOUT_SECONDS",
)


@pytest.fixture
def email_svc():
    module = email_module
    saved = {k: getattr(EmailService, k) for k in _SAVED_FIELDS}
    for k, v in {
        "CLIENT_ID": "client-id",
        "CLIENT_SECRET": "client-secret",
        "REFRESH_TOKEN": "refresh-token",
        "FROM_EMAIL": "sender@example.com",
        "FROM_NAME": "LinkForge",
        "TOKEN_URL": "https://oauth2.googleapis.com/token",
        "API_URL": "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
        "TIMEOUT_SECONDS": 0.25,
    }.items():
        setattr(EmailService, k, v)
    yield module
    for k, v in saved.items():
        setattr(EmailService, k, v)


class _Response:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else str(payload)

    @property
    def is_success(self):
        return 200 <= self.status_code < 300

    def json(self):
        return self._payload


class _Client:
    def __init__(self, *, timeout, token_response=None, send_response=None, error=None):
        self.timeout = timeout
        self.requests = []
        self._token_response = token_response or _Response(
            payload={"access_token": "access-token", "token_type": "Bearer", "expires_in": 3600}
        )
        self._send_response = send_response or _Response(payload={"id": "msg_123"})
        self._error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, *, data=None, json=None, headers=None):
        self.requests.append({"url": url, "data": data, "json": json, "headers": headers})
        if self._error is not None:
            raise self._error
        if url == EmailService.TOKEN_URL:
            return self._token_response
        return self._send_response


def _fake_client(monkeypatch, module, **kwargs):
    clients = []

    def _factory(*, timeout):
        client = _Client(timeout=timeout, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(module.httpx, "AsyncClient", _factory)
    return clients


class _FakeLogger:
    def __init__(self):
        self.errors: list[str] = []
        self.infos: list[str] = []

    def error(self, msg, *args):
        self.errors.append(msg)

    def info(self, msg, *args):
        self.infos.append(msg)


class TestConfiguration:
    def test_is_configured_requires_all_credentials(self, email_svc, monkeypatch):
        monkeypatch.setattr(EmailService, "is_configured", _REAL_IS_CONFIGURED)
        assert _REAL_IS_CONFIGURED() is True

        for field in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
            original = getattr(EmailService, field)
            setattr(EmailService, field, "   ")
            assert _REAL_IS_CONFIGURED() is False
            setattr(EmailService, field, original)

        original = EmailService.FROM_EMAIL
        EmailService.FROM_EMAIL = "   "
        assert _REAL_IS_CONFIGURED() is False
        EmailService.FROM_EMAIL = original


class TestGmailApiRequest:
    async def test_send_refreshes_token_and_posts_documented_raw_message(self, email_svc, monkeypatch):
        clients = _fake_client(monkeypatch, email_svc)

        accepted = await EmailService._send("x@example.com", "Subject", "<p>hi</p>")

        assert accepted is True
        assert len(clients) == 2
        token_req, send_req = [c.requests[0] for c in clients]

        assert token_req["url"] == "https://oauth2.googleapis.com/token"
        assert token_req["data"] == {
            "grant_type": "refresh_token",
            "client_id": "client-id",
            "client_secret": "client-secret",
            "refresh_token": "refresh-token",
        }

        assert send_req["url"] == (
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
        )
        assert send_req["headers"] == {
            "Authorization": "Bearer access-token",
            "Content-Type": "application/json",
            "User-Agent": "linkforge-backend/1.0",
        }
        raw = send_req["json"]["raw"]
        decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
        assert "From: LinkForge <sender@example.com>" in decoded
        assert "To: x@example.com" in decoded
        assert "Subject: Subject" in decoded
        assert "text/html" in decoded
        assert "<p>hi</p>" in decoded

    async def test_token_failure_never_calls_send(self, email_svc, monkeypatch):
        clients = _fake_client(
            monkeypatch, email_svc,
            token_response=_Response(400, payload={"error": "invalid_grant"}),
        )
        logger = _FakeLogger()
        monkeypatch.setattr(email_module, "get_logger", lambda name: logger)

        assert await EmailService._send("x@example.com", "Subject", "<p>hi</p>") is False
        assert len(clients) == 1
        assert len(clients[0].requests) == 1
        assert any("token" in error.lower() for error in logger.errors)
        assert not any(
            "client-secret" in error or "refresh-token" in error or "access-token" in error
            for error in logger.errors
        )

    async def test_rejected_send_returns_false_without_logging_tokens(self, email_svc, monkeypatch):
        clients = _fake_client(
            monkeypatch, email_svc,
            send_response=_Response(403, text="Gmail API rejected the message"),
        )
        logger = _FakeLogger()
        monkeypatch.setattr(email_module, "get_logger", lambda name: logger)

        assert await EmailService._send("x@example.com", "Subject", "<p>hi</p>") is False
        assert len(clients) == 2
        assert any("403" in error for error in logger.errors)
        assert not any(
            "client-secret" in error or "refresh-token" in error or "access-token" in error
            for error in logger.errors
        )


class TestNeverHangs:
    async def test_timeout_returns_false(self, email_svc, monkeypatch):
        _fake_client(monkeypatch, email_svc, error=httpx.TimeoutException("timed out"))
        assert await EmailService._send("x@example.com", "Subject", "<p>hi</p>") is False

    async def test_network_failure_returns_false(self, email_svc, monkeypatch):
        _fake_client(monkeypatch, email_svc, error=httpx.ConnectError("network unreachable"))
        assert await EmailService._send("x@example.com", "Subject", "<p>hi</p>") is False

    async def test_unconfigured_credentials_do_not_make_a_request(self, email_svc, monkeypatch):
        EmailService.REFRESH_TOKEN = ""
        monkeypatch.setattr(EmailService, "is_configured", _REAL_IS_CONFIGURED)

        def _boom(*args, **kwargs):
            raise AssertionError("must not open a client when unconfigured")

        monkeypatch.setattr(email_module.httpx, "AsyncClient", _boom)
        assert await EmailService._send("x@example.com", "Subject", "<p>hi</p>") is False
