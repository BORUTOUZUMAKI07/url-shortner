import httpx

from src.shared import get_logger
from src.shared.core.config import settings

# Resend's documented send-email request: POST /emails, Bearer auth, and a JSON
# body with `from`, `to`, `subject`, and `html`. Direct HTTP callers should also
# send a User-Agent header to avoid a 403/1010 response.
# Source: https://resend.com/docs/api-reference/emails/send-email
# Source: https://resend.com/docs/dashboard/emails/custom-headers
_RESEND_USER_AGENT = "linkforge-backend/1.0"


class EmailService:
    API_KEY: str = settings.RESEND_API_KEY
    API_URL: str = settings.RESEND_API_URL
    FROM_EMAIL: str = settings.FROM_EMAIL
    FROM_NAME: str = settings.FROM_NAME
    TIMEOUT_SECONDS: float = 10.0

    @classmethod
    def is_configured(cls) -> bool:
        """True only when Resend has both a key and a configured sender.

        Domain verification happens in Resend, so a wrong FROM_EMAIL still
        surfaces as a failed send (and audit row), not a false "configured"
        promise from this local check.
        """
        return bool(cls.API_KEY.strip() and cls.FROM_EMAIL.strip())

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
    async def _send(cls, to_email: str, subject: str, html: str) -> bool:
        """Return True only when Resend accepts the message.

        Callers used to treat "no exception" as "delivered" because both the
        unconfigured branch and every transport error were swallowed. That made
        "reset link sent" and "invitation sent" a lie whenever mail was broken.
        """
        logger = get_logger("email")
        if not cls.is_configured():
            logger.info(f"[EMAIL] Would send email to {to_email}: {subject}")
            return False

        from_name = cls.FROM_NAME.strip()
        from_email = cls.FROM_EMAIL.strip()
        sender = f"{from_name} <{from_email}>" if from_name else from_email
        payload = {
            "from": sender,
            "to": [to_email],
            "subject": subject,
            "html": html,
        }
        headers = {
            "Authorization": f"Bearer {cls.API_KEY.strip()}",
            "Content-Type": "application/json",
            "User-Agent": _RESEND_USER_AGENT,
        }

        try:
            async with httpx.AsyncClient(timeout=cls.TIMEOUT_SECONDS) as client:
                response = await client.post(cls.API_URL, json=payload, headers=headers)
        except httpx.TimeoutException:
            # A hard ceiling keeps the request from hanging when the API stalls.
            logger.error(
                f"Timed out after {cls.TIMEOUT_SECONDS}s sending "
                f"email to {to_email} via Resend"
            )
            return False
        except Exception as exc:
            # Report the failure instead of pretending it succeeded. Never log
            # the request headers: the Authorization header holds the API key.
            logger.error(f"Failed to send email to {to_email}: {type(exc).__name__}: {exc}")
            return False

        if not response.is_success:
            logger.error(
                f"Failed to send email to {to_email}: Resend returned "
                f"{response.status_code}: {response.text[:500]}"
            )
            return False

        logger.info(f"Email accepted by Resend for {to_email}: {subject}")
        return True
