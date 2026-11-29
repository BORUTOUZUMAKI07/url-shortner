"""Email delivery goes through Resend's HTTPS API and reports the truth.

Resend's documented request is POST /emails with `Authorization: Bearer ...`
and a JSON body containing `from`, `to`, `subject`, and `html`. Direct HTTP
callers should also send a User-Agent header.

Source: https://resend.com/docs/api-reference/emails/send-email
Source: https://resend.com/docs/dashboard/emails/custom-headers

Callers rely on a boolean result: False means "no email was accepted", so the
forgot-password audit trail can record a failure and an invite can be cancelled
instead of returning a false "Invitation sent" success.
"""

import httpx
import pytest

from src.identity.services import email_service as email_module
from src.identity.services.email_service import EmailService

# conftest's autouse fixture makes mail *look* configured for the route tests.
# Capture the real classmethod at import time (before that fixture runs) so this
# file still tests the actual configuration logic and the short-circuit.
_REAL_IS_CONFIGURED = EmailService.is_configured


class _Cfg:
    """Rebind the class-level settings the way a fresh process would."""

    def __init__(self, module, **overrides):
        for k, v in overrides.items():
            setattr(module.EmailService, k, v)

    def restore(self, module, saved):
        for k, v in saved.items():
            setattr(module.EmailService, k, v)


@pytest.fixture
def email_svc():
    module = email_module
    saved = {
        k: getattr(EmailService, k)
        for k in (
            "API_KEY", "API_URL", "FROM_EMAIL", "FROM_NAME",
            "TIMEOUT_SECONDS",
        )
    }
    _Cfg(
        module,
        API_KEY="re_test_key",
        API_URL="https://api.resend.com/emails",
        FROM_EMAIL="sender@example.com",
        FROM_NAME="LinkForge",
        TIMEOUT_SECONDS=0.25,
    )
    yield module
    _Cfg(module, **saved)


class _Response:
    def __init__(self, status_code=200, text='{"id":"email_123"}'):
        self.status_code = status_code
        self.text = text

    @property
    def is_success(self):
        return 200 <= self.status_code < 300


def _fake_client(monkeypatch, module, response=None, error=None):
    """Install an AsyncClient double and return the list of created clients."""
    clients = []

    class _Client:
        def __init__(self, *, timeout):
            self.timeout = timeout
            self.requests = []
            clients.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, *, json, headers):
            self.requests.append({"url": url, "json": json, "headers": headers})
            if error is not None:
                raise error
            return response if response is not None else _Response()

    monkeypatch.setattr(module.httpx, "AsyncClient", _Client)
    return clients


class _FakeLogger:
    def __init__(self):
        self.errors: list[str] = []
        self.infos: list[str] = []

    def error(self, msg, *a):
        self.errors.append(msg)

    def info(self, msg, *a):
        self.infos.append(msg)


class TestConfiguration:
    def test_is_configured_requires_api_key(self, email_svc, monkeypatch):
        monkeypatch.setattr(EmailService, "is_configured", _REAL_IS_CONFIGURED)
        EmailService.API_KEY = ""
        assert _REAL_IS_CONFIGURED() is False

        EmailService.API_KEY = "   "
        assert _REAL_IS_CONFIGURED() is False

        EmailService.API_KEY = "re_test_key"
        assert _REAL_IS_CONFIGURED() is True

    def test_is_configured_requires_from_address(self, email_svc, monkeypatch):
        monkeypatch.setattr(EmailService, "is_configured", _REAL_IS_CONFIGURED)
        EmailService.FROM_EMAIL = "   "
        assert _REAL_IS_CONFIGURED() is False


class TestResendRequest:
    async def test_send_posts_documented_payload(self, email_svc, monkeypatch):
        """The request must match Resend's documented /emails contract."""
        clients = _fake_client(monkeypatch, email_svc)

        accepted = await EmailService._send("x@example.com", "Subject", "<p>hi</p>")

        assert accepted is True
        assert len(clients) == 1
        assert clients[0].timeout == 0.25
        assert len(clients[0].requests) == 1
        request = clients[0].requests[0]
        assert request["url"] == "https://api.resend.com/emails"
        assert request["json"] == {
            "from": "LinkForge <sender@example.com>",
            "to": ["x@example.com"],
            "subject": "Subject",
            "html": "<p>hi</p>",
        }
        assert request["headers"]["Authorization"] == "Bearer re_test_key"
        assert request["headers"]["Content-Type"] == "application/json"
        assert request["headers"]["User-Agent"]

    async def test_rejected_response_returns_false_without_logging_the_key(
        self, email_svc, monkeypatch
    ):
        """A 401 must not be mistaken for success, and the key stays out of logs."""
        clients = _fake_client(
            monkeypatch, email_svc,
            response=_Response(401, '{"name":"validation_error","message":"bad key"}'),
        )
        logger = _FakeLogger()
        monkeypatch.setattr(email_module, "get_logger", lambda name: logger)

        assert await EmailService._send("x@example.com", "Subject", "<p>hi</p>") is False
        assert len(clients) == 1
        assert any("401" in error for error in logger.errors)
        assert not any("re_test_key" in error for error in logger.errors)


class TestNeverHangs:
    async def test_timeout_returns_false(self, email_svc, monkeypatch):
        """A stalled HTTPS call must end at the configured deadline."""
        _fake_client(
            monkeypatch, email_svc,
            error=httpx.TimeoutException("timed out"),
        )

        result = await EmailService._send("x@example.com", "Subject", "<p>hi</p>")

        assert result is False

    async def test_network_failure_returns_false(self, email_svc, monkeypatch):
        """An unreachable API is a failed send, never a silent success."""
        _fake_client(
            monkeypatch, email_svc,
            error=httpx.ConnectError("network is unreachable"),
        )

        result = await EmailService._send("x@example.com", "Subject", "<p>hi</p>")

        assert result is False

    async def test_unconfigured_key_does_not_make_a_request(
        self, email_svc, monkeypatch
    ):
        """Must short-circuit before touching the network."""
        EmailService.API_KEY = ""
        monkeypatch.setattr(EmailService, "is_configured", _REAL_IS_CONFIGURED)

        def _boom(*args, **kwargs):
            raise AssertionError("must not open a client when unconfigured")

        monkeypatch.setattr(email_module.httpx, "AsyncClient", _boom)

        assert await EmailService._send("x@example.com", "Subject", "<p>hi</p>") is False
