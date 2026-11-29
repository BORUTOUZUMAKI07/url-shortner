import base64
from email.message import EmailMessage
from email.utils import formataddr

import httpx

from src.shared import get_logger
from src.shared.core.config import settings

# Mail uses Gmail's documented HTTPS API, which works on Render. The flow is:
#   1. exchange the admin refresh token for a short-lived access token
#   2. POST a base64url-encoded RFC 2822 message to users.messages.send
# Source: https://developers.google.com/workspace/gmail/api/guides/sending
# Source: https://developers.google.com/workspace/gmail/api/auth/scopes
_USER_AGENT = "linkforge-backend/1.0"


class EmailService:
    # Reuse the existing Google sign-in OAuth client; sending needs a separate
    # refresh token granted with the gmail.send scope.
    CLIENT_ID: str = settings.GOOGLE_OAUTH_CLIENT_ID or ""
    CLIENT_SECRET: str = settings.GOOGLE_OAUTH_CLIENT_SECRET or ""
    REFRESH_TOKEN: str = settings.GMAIL_REFRESH_TOKEN
    FROM_EMAIL: str = settings.FROM_EMAIL
    FROM_NAME: str = settings.FROM_NAME
    TOKEN_URL: str = settings.GMAIL_TOKEN_URL
    API_URL: str = settings.GMAIL_API_URL
    TIMEOUT_SECONDS: float = 10.0

    @classmethod
    def is_configured(cls) -> bool:
        """True only when a Gmail send grant and a sender address are present.

        The From address must be the authenticated mailbox (or a verified Gmail
        alias). A wrong address is rejected by Gmail and reported by _send(),
        not hidden behind a false "configured" promise from this local check.
        """
        return bool(
            cls.CLIENT_ID.strip()
            and cls.CLIENT_SECRET.strip()
            and cls.REFRESH_TOKEN.strip()
            and cls.FROM_EMAIL.strip()
        )

    @classmethod
    async def send_verification_email(cls, email: str, token: str) -> bool:
        verify_url = f"{settings.FRONTEND_URL or 'http://localhost:3000'}/verify-email?token={token}"
        subject = "Verify your email — LinkForge"
        html = f"""
        <h2>Welcome to LinkForge!</h2>
        <p>Click the link below to verify your email address:</p>
        <p><a href="{verify_url}">{verify_url}</a></p>
        <p>This link expires in 24 hours.</p>
        """
        return await cls._send(email, subject, html)

    @classmethod
    async def send_password_reset(cls, email: str, token: str) -> bool:
        reset_url = f"{settings.FRONTEND_URL or 'http://localhost:3000'}/reset-password?token={token}"
        subject = "Reset your password — LinkForge"
        html = f"""
        <h2>Password Reset Request</h2>
        <p>Click the link below to reset your password:</p>
        <p><a href="{reset_url}">{reset_url}</a></p>
        <p>This link expires in 1 hour.</p>
        <p>If you didn't request this, you can safely ignore this email.</p>
        """
        return await cls._send(email, subject, html)

    @classmethod
    async def send_invite_email(cls, workspace_name: str, role: str, email: str, token: str) -> bool:
        accept_url = f"{settings.FRONTEND_URL or 'http://localhost:3000'}/workspaces?invite_token={token}"
        subject = f"You've been invited to {workspace_name} — LinkForge"
        html = f"""
        <h2>Workspace Invitation</h2>
        <p>You've been invited to <strong>{workspace_name}</strong> as <strong>{role}</strong>.</p>
        <p><a href="{accept_url}">Accept Invitation</a></p>
        <p>Or copy this link: {accept_url}</p>
        <p>This invitation expires in 7 days.</p>
        """
        return await cls._send(email, subject, html)

    @classmethod
    async def _access_token(cls, logger) -> str | None:
        """Exchange the admin refresh token for a short-lived access token.

        Never log the request body or headers: they contain the client secret
        and refresh token.
        """
        try:
            async with httpx.AsyncClient(timeout=cls.TIMEOUT_SECONDS) as client:
                response = await client.post(
                    cls.TOKEN_URL,
                    data={
                        "grant_type": "refresh_token",
                        "client_id": cls.CLIENT_ID.strip(),
                        "client_secret": cls.CLIENT_SECRET.strip(),
                        "refresh_token": cls.REFRESH_TOKEN.strip(),
                    },
                )
        except httpx.TimeoutException:
            logger.error(
                f"Timed out after {cls.TIMEOUT_SECONDS}s refreshing Gmail access token"
            )
            return None
        except Exception as exc:
            logger.error(f"Failed to refresh Gmail access token: {type(exc).__name__}: {exc}")
            return None

        if not response.is_success:
            logger.error(
                f"Failed to refresh Gmail access token: HTTP {response.status_code}: "
                f"{response.text[:500]}"
            )
            return None

        try:
            payload = response.json()
        except Exception:
            payload = None
        access_token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(access_token, str) or not access_token.strip():
            logger.error("Failed to refresh Gmail access token: no access_token in response")
            return None
        return access_token

    @classmethod
    async def _send(cls, to_email: str, subject: str, html: str) -> bool:
        """Return True only when Gmail accepts the message.

        Callers used to treat "no exception" as "delivered" because both the
        unconfigured branch and every transport error were swallowed. That made
        "reset link sent" and "invitation sent" a lie whenever mail was broken.
        """
        logger = get_logger("email")
        if not cls.is_configured():
            logger.info(f"[EMAIL] Would send email to {to_email}: {subject}")
            return False

        access_token = await cls._access_token(logger)
        if not access_token:
            return False

        from_name = cls.FROM_NAME.strip()
        from_email = cls.FROM_EMAIL.strip()
        message = EmailMessage()
        message["From"] = formataddr((from_name, from_email))
        message["To"] = to_email
        message["Subject"] = subject
        message.set_content("This email contains HTML content.")
        message.add_alternative(html, subtype="html")
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()

        try:
            async with httpx.AsyncClient(timeout=cls.TIMEOUT_SECONDS) as client:
                response = await client.post(
                    cls.API_URL,
                    json={"raw": raw},
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                        "User-Agent": _USER_AGENT,
                    },
                )
        except httpx.TimeoutException:
            logger.error(
                f"Timed out after {cls.TIMEOUT_SECONDS}s sending email to {to_email} via Gmail"
            )
            return False
        except Exception as exc:
            # Never log the request headers: Authorization holds the access token.
            logger.error(f"Failed to send email to {to_email}: {type(exc).__name__}: {exc}")
            return False

        if not response.is_success:
            logger.error(
                f"Failed to send email to {to_email}: Gmail returned "
                f"{response.status_code}: {response.text[:500]}"
            )
            return False

        logger.info(f"Email accepted by Gmail for {to_email}: {subject}")
        return True
