import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from jwt import InvalidTokenError
from sqlalchemy.exc import IntegrityError

from src.identity.models.user import User
from src.identity.repositories.user_repository import UserRepository
from src.identity.schemas.user import Token
from src.identity.services.email_service import EmailService
from src.identity.services.session_revocation import (
    is_family_revoked,
    revoke_refresh_family,
    upgrade_legacy_revocation_marker,
)
from src.identity.services.two_factor_service import (
    decrypt_totp_secret,
    verify_recovery_code,
    verify_totp_code,
)
from src.shared.core.config import settings
from src.shared.core.redis import redis_client
from src.shared.core.security import (
    create_access_token,
    create_email_verification_token,
    create_password_reset_token,
    create_refresh_token,
    create_two_factor_challenge_token,
    decode_token,
    hash_password_async,
    reset_fingerprint,
    verify_password_async,
)
from src.shared.errors import (
    CSRFValidationFailed,
    EmailAlreadyExists,
    InvalidCredentials,
    InvalidResetToken,
    InvalidToken,
    InvalidVerifyToken,
    OAuthFailed,
    OAuthNotConfigured,
    TokenRevoked,
    UnauthorizedError,
    UserNotFound,
)
from src.workspaces.repositories.workspace_repository import WorkspaceRepository

logger = logging.getLogger("url-shortener")

# Refresh-token reuse detection (OAuth 2.0 BCP / RFC 9700). Each refresh token
# carries a stable sid (session id) and a unique jti. Redis keeps one record per
# session holding the CURRENT jti plus the immediately-previous one (for a short
# grace window). If a presented jti matches neither, the token was rotated out
# already — a replay — so the whole refresh family for the user is revoked.
_REFRESH_SESSION_PREFIX = "refresh:session:"
_REFRESH_USER_SESSIONS_PREFIX = "refresh:user:sessions:"
_REUSE_GRACE_SECONDS = 30  # tolerate legit duplicate refreshes (network retries/concurrent 401s)

_ROTATE_REFRESH_LUA = """
local rec = redis.call('GET', KEYS[1])
if not rec then
    return -1
end
-- Redis Lua exposes no os.time(); TIME is the sandbox-safe clock.
local now = tonumber(redis.call('TIME')[1])
local presented = ARGV[1]
local new_jti = ARGV[2]
local grace = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local obj = cjson.decode(rec)
if obj.jti == presented then
    obj.prev_jti = obj.jti
    obj.prev_at = now
    obj.jti = new_jti
    obj.last_seen = now
    redis.call('SET', KEYS[1], cjson.encode(obj), 'EX', ttl)
    return 1
end
if obj.prev_jti == presented and (now - (obj.prev_at or 0)) <= grace then
    obj.prev_jti = obj.jti
    obj.prev_at = now
    obj.jti = new_jti
    obj.last_seen = now
    redis.call('SET', KEYS[1], cjson.encode(obj), 'EX', ttl)
    return 1
end
return 0
"""


# Read AND delete both single-use OAuth callback keys in one atomic round trip.
#
# These used to be mget() then delete_many() — two serial Upstash REST calls, with
# a window between them in which a crash left the state replayable. Lua runs the
# read and the delete as a single indivisible step, so the value can never be
# observed by a second caller, and a crash cannot leave a live state behind.
#
# Both keys are consumed unconditionally, even when the caller goes on to reject
# the callback: a state that fails CSRF must not stay valid for a retry. That
# matches the previous behaviour deliberately.
#
# Lua cannot put nil in a table, so a missing key is reported as false.
_CONSUME_OAUTH_STATE_LUA = """
local state = redis.call('GET', KEYS[1])
local pkce = redis.call('GET', KEYS[2])
if state or pkce then
    redis.call('DEL', KEYS[1], KEYS[2])
end
return {state or false, pkce or false}
"""

# Writes the state and the PKCE verifier together, so they are either both
# present or both absent.
#
# This is the same reasoning as _CONSUME_OAUTH_STATE_LUA applied at creation
# time, and the failure it closes is a real one: two separate SETEX calls meant
# a transient Upstash error between them left a state with no verifier. The
# callback then resolved `code_verifier = None` and called
# `authenticate(code, code_verifier=None)` — a token exchange with **no PKCE
# at all**, silently, after having advertised a code_challenge to the provider.
# The code is single-use and short-lived, so nothing looks wrong; PKCE simply
# stops existing for that one sign-in.
#
# One script is also one REST round trip instead of two. On Upstash each command
# is a separate HTTPS request (~100-200ms from Render), and this pair was
# serial, so it sat directly in front of the redirect to the provider.
_INIT_OAUTH_STATE_LUA = """
redis.call('SETEX', KEYS[1], ARGV[1], ARGV[2])
redis.call('SETEX', KEYS[2], ARGV[1], ARGV[3])
return 1
"""


def _refresh_session_ttl() -> int:
    """Redis TTL for a session record. Must not outlive the refresh token it
    tracks, or a record would outlive every token that could ever be checked
    against it."""
    return settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600


class _NullAudit:
    """Stand-in used when no AuditService is wired (unit tests, scripts)."""

    async def log(self, **kwargs) -> None:  # noqa: ARG002
        return None


class AuthService:
    def __init__(
        self,
        user_repo: UserRepository,
        workspace_repo: WorkspaceRepository,
        audit=None,
    ):
        self.user_repo = user_repo
        self.workspace_repo = workspace_repo
        self._audit = audit or _NullAudit()

    async def register(self, email: str, password: str):
        if await self.user_repo.email_exists(email):
            raise EmailAlreadyExists()

        try:
            user = await self.user_repo.create(
                email=email,
                password_hash=await hash_password_async(password),
            )
        except IntegrityError:
            # Lost the unique-email race. Someone registered this address
            # between our `email_exists` check and our INSERT, so the pre-flight
            # check was not wrong — it was just racy. The transaction is now
            # invalid, so roll it back before reporting what the pre-flight
            # check would have reported.
            await self.user_repo.rollback()
            raise EmailAlreadyExists()
        await self.workspace_repo.create_default(user.id)

        verification_token = create_email_verification_token(user.email)
        await EmailService.send_verification_email(email, verification_token)
        await self._audit.log(
            actor_id=user.id,
            action="register",
            resource_type="user",
            resource_id=user.id,
        )
        return user

    async def login(
        self,
        email: str,
        password: str,
        *,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> Token | dict:
        user = await self.user_repo.get_by_email(email)
        if not user or not await verify_password_async(password, user.password_hash):
            # Audit the failure too: credential stuffing against a known
            # address is otherwise invisible.
            await self._audit.log(
                actor_id=user.id if user else None,
                action="login_failed",
                resource_type="user",
                resource_id=user.id if user else None,
                after={"email": email},
            )
            raise InvalidCredentials()
        if not user.is_active:
            await self._audit.log(
                actor_id=user.id,
                action="login_blocked_inactive",
                resource_type="user",
                resource_id=user.id,
            )
            raise UnauthorizedError("Account is deactivated")
        if settings.REQUIRE_EMAIL_VERIFICATION and not user.is_verified:
            raise UnauthorizedError("Email address is not verified")
        await upgrade_legacy_revocation_marker(user.id)

        if getattr(user, "two_factor_enabled", False) and getattr(user, "totp_secret_encrypted", None):
            challenge = create_two_factor_challenge_token(user.id)
            await self._audit.log(
                actor_id=user.id,
                action="login_2fa_challenge",
                resource_type="user",
                resource_id=user.id,
            )
            return {
                "two_factor_required": True,
                "challenge_token": challenge,
                "token_type": "bearer",
            }

        return await self._issue_tokens(user, action="login", ip_address=ip_address, user_agent=user_agent)

    async def _issue_tokens(
        self,
        user: User,
        *,
        action: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> Token:
        refresh_token = create_refresh_token(data={"sub": str(user.id)})
        refresh_payload = decode_token(refresh_token)
        sid = refresh_payload.get("sid")
        access_token = create_access_token(data={"sub": str(user.id), "sid": sid})
        await self._store_refresh_session(refresh_token, user.id, ip_address=ip_address, user_agent=user_agent)
        await self._audit.log(
            actor_id=user.id,
            action=action,
            resource_type="user",
            resource_id=user.id,
            after={"ip": ip_address} if ip_address else None,
        )
        return Token(access_token=access_token, token_type="bearer", refresh_token=refresh_token)

    async def verify_two_factor_login(
        self,
        challenge_token: str,
        code: str,
        *,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> Token:
        payload = decode_token(challenge_token)
        if payload.get("type") != "2fa":
            raise InvalidToken()
        user_id = payload.get("sub")
        if not user_id or not str(user_id).isdigit():
            raise InvalidToken()

        # Single-use challenge: blacklist the jti until exp.
        jti = payload.get("jti")
        exp = payload.get("exp")
        if jti and exp:
            ttl = int(exp) - int(time.time())
            if ttl > 0:
                seen = await redis_client.get(f"2fa:challenge:{jti}")
                if seen:
                    raise TokenRevoked()
                await redis_client.setex(f"2fa:challenge:{jti}", ttl, "1")

        user = await self.user_repo.get(int(user_id))
        if not user or not user.is_active:
            raise InvalidToken()
        if not user.two_factor_enabled or not user.totp_secret_encrypted:
            raise UnauthorizedError("Two-factor authentication is not enabled")

        secret = decrypt_totp_secret(user.totp_secret_encrypted)
        counter = verify_totp_code(secret, code, user.totp_last_counter)
        if counter is not None:
            await self.user_repo.update(user.id, totp_last_counter=counter)
            await self._audit.log(actor_id=user.id, action="login_2fa_verified", resource_type="user", resource_id=user.id)
            return await self._issue_tokens(user, action="login_2fa", ip_address=ip_address, user_agent=user_agent)

        matched, remaining = verify_recovery_code(user.two_factor_recovery_codes, code)
        if matched:
            await self.user_repo.update(user.id, two_factor_recovery_codes=remaining)
            await self._audit.log(
                actor_id=user.id,
                action="login_2fa_recovery_code_used",
                resource_type="user",
                resource_id=user.id,
            )
            return await self._issue_tokens(user, action="login_2fa_recovery", ip_address=ip_address, user_agent=user_agent)

        await self._audit.log(actor_id=user.id, action="login_2fa_failed", resource_type="user", resource_id=user.id)
        raise UnauthorizedError("Invalid two-factor authentication code")

    async def refresh(
        self,
        refresh_token: str,
        *,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> Token:
        payload = decode_token(refresh_token)
        user_id = payload.get("sub")
        token_type = payload.get("type")
        sid = payload.get("sid")
        jti = payload.get("jti")

        if not user_id or token_type != "refresh":
            raise InvalidToken()

        is_blacklisted = await redis_client.get(f"jwt:blacklist:{refresh_token}")
        if is_blacklisted:
            raise TokenRevoked()

        user = await self.user_repo.get(int(user_id))
        if not user:
            raise UserNotFound()
        if not user.is_active:
            raise UnauthorizedError("Account is deactivated")
        if settings.REQUIRE_EMAIL_VERIFICATION and not user.is_verified:
            # Same gate as login. refresh mints access tokens, so an unverified
            # user who logged in before the flag was enabled must not keep the
            # session alive indefinitely through refresh. The 401 this raises is
            # what sends the frontend to the login page and its resend path.
            raise UnauthorizedError("Email address is not verified")

        access_data = {"sub": str(user.id)}
        if sid:
            access_data["sid"] = sid
        new_access = create_access_token(data=access_data)

        # Family-wide revocation must be checked for every refresh token, not
        # only tokens that carry sid/jti. Legacy tokens predate session metadata
        # and would otherwise survive a password reset entirely.
        if await is_family_revoked(user.id, payload.get("iat")):
            raise TokenRevoked()

        if sid and jti:
            # Tokens minted with session metadata get reuse detection: if the
            # presented token's jti no longer matches the session record, it was
            # already rotated out — someone is replaying it.
            new_refresh = create_refresh_token(data={"sub": str(user.id)}, sid=sid)
            new_payload = decode_token(new_refresh)
            result = await redis_client.eval(
                _ROTATE_REFRESH_LUA,
                1,
                f"{_REFRESH_SESSION_PREFIX}{sid}",
                jti,
                new_payload.get("jti", ""),
                str(_REUSE_GRACE_SECONDS),
                str(_refresh_session_ttl()),
            )
            result = int(result)
            if result == 0:
                # Reuse detected — the presented token was already rotated out.
                # Revoke the whole refresh-token family for this user.
                await revoke_refresh_family(user.id)
                await self._audit.log(
                    actor_id=user.id,
                    action="refresh_token_reuse_detected",
                    resource_type="user",
                    resource_id=user.id,
                    after={"sid": sid},
                )
                raise TokenRevoked()
            if result == -1:
                # No session record for this sid (Redis lost it or it never
                # existed). Reject rather than rotate — a missing record isn't
                # proof of replay, so no family revocation.
                raise TokenRevoked()
        else:
            # Legacy token (pre-session-metadata): rotate as before, but mint
            # the replacement WITH session metadata so detection applies next time.
            new_refresh = create_refresh_token(data={"sub": str(user.id)})
            await self._store_refresh_session(new_refresh, user.id, ip_address=ip_address, user_agent=user_agent)

        exp = payload.get("exp")
        if exp:
            ttl = exp - int(time.time())
            if ttl > 0:
                await redis_client.setex(f"jwt:blacklist:{refresh_token}", ttl, "1")

        return Token(access_token=new_access, token_type="bearer", refresh_token=new_refresh)

    async def _store_refresh_session(
        self,
        refresh_token: str,
        user_id: int,
        *,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        """Record a freshly-issued refresh token's sid/jti so rotation and
        reuse detection have a session anchor. Best-effort: if Redis is down we
        can't detect reuse, but the token itself is still valid."""
        try:
            payload = decode_token(refresh_token)
            sid = payload.get("sid")
            jti = payload.get("jti")
            if not sid or not jti:
                return
            now = int(time.time())
            record = json.dumps({
                "jti": jti,
                "prev_jti": None,
                "prev_at": 0,
                "created": now,
                "last_seen": now,
                "user_id": int(user_id),
                "ip_address": ip_address,
                "user_agent": (user_agent or "")[:512] or None,
            })
            ttl = _refresh_session_ttl()
            await redis_client.setex(f"{_REFRESH_SESSION_PREFIX}{sid}", ttl, record)
            # Per-user session index for listing/revocation. The set is best-effort
            # and may contain stale sids; list_sessions filters them.
            user_key = f"{_REFRESH_USER_SESSIONS_PREFIX}{int(user_id)}"
            await redis_client.sadd(user_key, sid)
            await redis_client.expire(user_key, ttl)
        except Exception as e:
            logger.warning("Failed to store refresh session: %s", e)

    async def create_oauth_handoff(self, refresh_token: str) -> str:
        """Issue a short-lived one-time code exchangeable for the refresh token.

        The refresh token itself is never placed in the OAuth callback redirect
        URL (URLs leak via access logs / Referer headers).
        """
        code = secrets.token_urlsafe(32)
        await redis_client.setex(f"oauth:handoff:{code}", 120, refresh_token)
        return code

    async def exchange_oauth_handoff(self, code: str) -> str:
        """One-time exchange of an OAuth handoff code for the refresh token.

        GETDEL, not get()+delete(): the await between those two calls let two
        concurrent requests both read the token before either deleted it, so a
        code documented as single-use was redeemable twice. getdel is atomic, so
        exactly one caller can win — and it is one Upstash REST round trip
        instead of two.
        """
        if not code:
            raise InvalidToken()
        token = await redis_client.getdel(f"oauth:handoff:{code}")
        if not token:
            raise InvalidToken()
        return token  # type: ignore[no-any-return]

    async def logout(self, token: str) -> None:
        actor_id: int | None = None
        try:
            payload = decode_token(token)
            sub = payload.get("sub")
            if sub and str(sub).isdigit():
                actor_id = int(sub)
            exp = payload.get("exp")
            if exp:
                ttl = exp - int(time.time())
                if ttl > 0:
                    await redis_client.setex(f"jwt:blacklist:{token}", ttl, "1")
            sid = payload.get("sid")
            if sid:
                await redis_client.delete(f"{_REFRESH_SESSION_PREFIX}{sid}")
        except InvalidTokenError:
            pass
        if actor_id is not None:
            await self._audit.log(
                actor_id=actor_id,
                action="logout",
                resource_type="user",
                resource_id=actor_id,
            )

    async def forgot_password(self, email: str) -> None:
        user = await self.user_repo.get_by_email(email)
        if not user:
            # Do not disclose whether the address exists, but the attempt is
            # still worth an audit row.
            await self._audit.log(
                actor_id=None,
                action="password_reset_requested_unknown_email",
                resource_type="user",
                after={"email": email},
            )
            return
        reset_token = create_password_reset_token(user.email, user.password_hash)
        delivered = await EmailService.send_password_reset(email, reset_token)
        await self._audit.log(
            actor_id=user.id,
            action="password_reset_requested",
            resource_type="user",
            resource_id=user.id,
            after={"delivered": delivered},
        )
        if not delivered:
            # Still a generic 200 to the caller (no existence oracle), but the
            # failure is now auditable instead of silently looking like success.
            await self._audit.log(
                actor_id=user.id,
                action="password_reset_delivery_failed",
                resource_type="user",
                resource_id=user.id,
            )

    async def reset_password(self, token: str, new_password: str) -> None:
        token_payload = decode_token(token)
        email = token_payload.get("sub")
        token_type = token_payload.get("type")
        if not email or token_type != "reset":
            raise InvalidResetToken()
        user = await self.user_repo.get_by_email(email)
        if not user:
            raise UserNotFound()
        # The token is bound to the password it was issued against. Once that
        # password has been changed the binding no longer matches, so a reset
        # link that leaked cannot be replayed after the owner already used it -
        # which would otherwise be account takeover, not a nuisance.
        if not hmac.compare_digest(
            str(token_payload.get("pfp", "")), reset_fingerprint(user.password_hash)
        ):
            raise InvalidResetToken()
        new_hash = await hash_password_async(new_password)
        # Compare-and-swap: the pre-check above is advisory, and two concurrent
        # resets can both pass it. Only one UPDATE can match the old hash, so
        # the captured-link race cannot overwrite the owner's new password.
        if not await self.user_repo.update_password_if_current(
            user.id, user.password_hash, new_hash
        ):
            raise InvalidResetToken()
        # Changing the password must invalidate every existing session. Without
        # this, a stolen refresh token keeps working after the owner has
        # explicitly reset their credentials, which defeats the reset entirely.
        await revoke_refresh_family(user.id)
        await self._audit.log(
            actor_id=user.id,
            action="password_reset",
            resource_type="user",
            resource_id=user.id,
        )

    async def verify_email(self, token: str) -> None:
        token_payload = decode_token(token)
        email = token_payload.get("sub")
        token_type = token_payload.get("type")
        if not email or token_type != "verify":
            raise InvalidVerifyToken()
        user = await self.user_repo.get_by_email(email)
        if not user:
            raise UserNotFound()
        await self.user_repo.update(user.id, is_verified=True)
        await self._audit.log(
            actor_id=user.id,
            action="email_verified",
            resource_type="user",
            resource_id=user.id,
        )

    async def resend_verification(self, user: User) -> bool:
        """Re-issue the verification link for an authenticated, unverified user.

        Without this the only way to ever become verified is the single mail
        sent at signup: lose it, or let the 24h token lapse, and the profile page
        shows "Email not verified" permanently with no way out.

        Returns False when the server has no SMTP configured, so the caller can
        say so instead of pretending a mail is on its way. `EmailService._send`
        swallows a missing configuration (it just logs "Would send email to...")
        *and* every send failure, so without this signal the user is told to
        "check your inbox" for a message that will never arrive anywhere.
        """
        if user.is_verified:
            return True  # nothing left to confirm; stay quiet, not an error
        if not EmailService.is_configured():
            await self._audit.log(
                actor_id=user.id,
                action="verification_resend_unavailable",
                resource_type="user",
                resource_id=user.id,
                after={"reason": "smtp_not_configured"},
            )
            return False
        token = create_email_verification_token(user.email)
        await EmailService.send_verification_email(user.email, token)
        await self._audit.log(
            actor_id=user.id,
            action="verification_email_resent",
            resource_type="user",
            resource_id=user.id,
        )
        return True

    async def resend_verification_for_email(self, email: str) -> bool:
        """Unauthenticated resend for a locked-out address.

        Modeled on `forgot_password`, because the situation is the same shape:
        the user needs mail to a known address and is not (or cannot be)
        authenticated.

        The login gate that refuses an unverified user also bars them from the
        authenticated `resend_verification` endpoint — so without this the only
        recovery is the single mail sent at signup, whose token expires after
        24h. A user locked out days later has no path back in at all.

        Same anti-enumeration contract as forgot_password: an unknown address
        and a verified address answer identically, and the caller cannot learn
        whether a row exists. Only the SMTP-unconfigured case is surfaced
        (returning False), because that is a server fault the user cannot fix by
        retrying — the 503 tells them to contact the administrator.
        """
        user = await self.user_repo.get_by_email(email)
        if not user:
            await self._audit.log(
                actor_id=None,
                action="verification_resend_requested_unknown_email",
                resource_type="user",
                after={"email": email},
            )
            return True
        if user.is_verified:
            return True  # verified users need no mail; stay silent about it
        if not EmailService.is_configured():
            await self._audit.log(
                actor_id=user.id,
                action="verification_resend_unavailable",
                resource_type="user",
                resource_id=user.id,
                after={"reason": "smtp_not_configured"},
            )
            return False
        token = create_email_verification_token(user.email)
        await EmailService.send_verification_email(user.email, token)
        await self._audit.log(
            actor_id=user.id,
            action="verification_email_resent",
            resource_type="user",
            resource_id=user.id,
        )
        return True

    async def oauth_init(self, provider: str) -> tuple[str, str]:
        from src.identity.services.sso import SSOProviderRegistry
        oauth = SSOProviderRegistry.get(provider)
        if not oauth or not oauth.is_configured():
            raise OAuthNotConfigured(provider)
        state = secrets.token_urlsafe(32)
        # PKCE (RFC 7636): a per-request code verifier is stored server-side;
        # its S256 challenge rides the authorize URL and the verifier is posted
        # with the token exchange. A stolen authorization code can't be traded
        # for tokens without the verifier.
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")
        # Written together, in one round trip. See _INIT_OAUTH_STATE_LUA: two
        # separate SETEX calls could leave the state without its verifier, and
        # the callback degrades a missing verifier to `None` — which means no
        # PKCE, silently.
        await redis_client.eval(
            _INIT_OAUTH_STATE_LUA,
            2,
            f"oauth:state:{state}",
            f"oauth:pkce:{state}",
            "600",
            "1",
            code_verifier,
        )
        auth_url = oauth.get_authorization_url(state, code_challenge=code_challenge)
        return auth_url, state

    async def oauth_callback(self, provider: str, code: str, state: str) -> Token:
        from src.identity.services.sso import SSOProviderRegistry
        oauth = SSOProviderRegistry.get(provider)
        if not oauth or not oauth.is_configured():
            raise OAuthNotConfigured(provider)

        # Per-phase timings. This handler was reported as taking ~2s and the
        # cause was genuinely unknown — four candidate explanations (a provider
        # round trip, a cold Neon connection, a Render cold start, or Upstash)
        # all fit the symptom, and nothing in the logs distinguished them. The
        # breakdown is logged unconditionally, on success and on failure, so the
        # next occurrence identifies itself. Without a number the only honest
        # answer is "unknown", and a guess would be worse than no answer.
        #
        # The phases are NOT independent costs. `provider_exchange` blocks on two
        # HTTPS calls to the provider, and every database phase below can absorb
        # a cold-start wake — Neon's free tier suspends the compute after ~5 min
        # idle, so the first query of a quiet period pays for it. The split
        # exists to tell those apart, and a single `db_*` phase being large
        # while the others are small is the signature of a cold connection.
        _phases: dict[str, float] = {}
        _last = time.perf_counter()

        def _lap(name: str) -> None:
            nonlocal _last
            now = time.perf_counter()
            _phases[name] = (now - _last) * 1000
            _last = now

        try:
            return await self._run_oauth_callback(provider, oauth, code, state, _lap)
        finally:
            logger.info(
                "oauth_callback timings provider=%s total=%.0fms %s",
                provider,
                sum(_phases.values()),
                " ".join(f"{k}={v:.0f}ms" for k, v in _phases.items()),
            )

    async def _run_oauth_callback(
        self,
        provider: str,
        oauth: Any,
        code: str,
        state: str,
        _lap: Callable[[str], None],
    ) -> Token:
        # One atomic round trip: read both single-use keys and delete them. The
        # state and the PKCE verifier are consumed together, so a failure below
        # cannot leave a replayable state behind.
        state_value, code_verifier = await redis_client.eval(
            _CONSUME_OAUTH_STATE_LUA,
            2,
            f"oauth:state:{state}",
            f"oauth:pkce:{state}",
        )
        _lap("redis_state_pkce")
        if not state_value:
            raise CSRFValidationFailed()
        # Lua reports a missing key as false; normalise to None so the provider
        # sees "no verifier" rather than a boolean.
        if not code_verifier:
            code_verifier = None

        user_info = await oauth.authenticate(code, code_verifier=code_verifier)
        _lap("provider_exchange")
        if not user_info:
            raise OAuthFailed(provider)

        # An OAuth identity is only as trustworthy as the provider's proof that
        # the account controls the email. Google and GitHub both return that
        # proof; a provider (or a future integration) that omits it must not be
        # able to mint a login, so `is not True` rather than `is False` -
        # a missing claim is a missing claim.
        if user_info.get("verified_email") is not True:
            raise OAuthFailed(provider)

        subject = str(user_info.get("id") or "").strip()
        email = user_info.get("email")
        if not subject or not email:
            raise OAuthFailed(provider)

        try:
            # Identity is established by the provider subject, never by email.
            # Email is only consulted to *find a pre-existing account to link*,
            # and only once the address is known-verified.
            user = await self.user_repo.get_by_oauth_sub(provider, subject)
            _lap("db_lookup_by_sub")
            if user is None and await self.user_repo.email_exists(email):
                candidate = await self.user_repo.get_by_email(email)
                _lap("db_lookup_by_email")
                # Refuse to merge into an account already bound to a different
                # provider subject: that is either a provider account-takeover
                # or a genuine user confusion, and silently re-binding would
                # hand the account to whoever holds the second identity.
                if candidate and candidate.oauth_provider and candidate.oauth_provider != provider:
                    raise OAuthFailed(provider)
                user = candidate

            if not user:
                # Argon2 is deliberately CPU-bound (~100-300ms). It runs in a
                # thread via `hash_password_async` so it cannot block the loop,
                # but it is still real wall-clock on the request — and it only
                # happens on a user's *first* OAuth sign-in, which is exactly
                # when someone is timing how fast sign-in feels. Timed
                # separately from the INSERT so a slow first login does not get
                # misread as a slow database.
                try:
                    user = await self.user_repo.create(
                        email=email,
                        password_hash=await hash_password_async(secrets.token_urlsafe(32)),
                        **{self._sub_column(provider): subject},
                        oauth_provider=provider,
                        oauth_avatar_url=user_info.get("picture"),
                        is_verified=True,
                    )
                    created_here = True
                except IntegrityError:
                    # Two first-time sign-ins with the same provider subject
                    # raced; the other caller's INSERT won. Our transaction is
                    # invalid, so roll it back and adopt the winner's row — the
                    # user has been waiting on the provider's consent screen and
                    # failing them over an hourglass race is not a real answer.
                    # `create_default` must not run: the winner already created
                    # the default workspace on their own insert.
                    await self.user_repo.rollback()
                    winner = await self.user_repo.get_by_oauth_sub(provider, subject)
                    if winner is None:
                        raise OAuthFailed(provider)
                    user = winner
                    created_here = False
                _lap("argon2_hash_new_user")
                if created_here:
                    await self.workspace_repo.create_default(user.id)
                    _lap("db_create_default_workspace")
            else:
                if not user.is_active:
                    raise UnauthorizedError("Account is deactivated")
                update_fields: dict[str, object] = {}
                if not getattr(user, self._sub_column(provider)):
                    update_fields[self._sub_column(provider)] = subject
                if not user.oauth_provider:
                    update_fields["oauth_provider"] = provider
                if not user.oauth_avatar_url and user_info.get("picture"):
                    update_fields["oauth_avatar_url"] = user_info.get("picture")
                # The provider has verified the address it handed us, and it
                # matches the address on the account, so verification is earned.
                if not user.is_verified:
                    update_fields["is_verified"] = True
                if update_fields:
                    await self.user_repo.update(user.id, **update_fields)
                    _lap("db_update_user")

            await self._audit.log(
                actor_id=user.id,
                action=f"oauth_login.{provider}",
                resource_type="user",
                resource_id=user.id,
            )
            _lap("db_audit_log")
            await upgrade_legacy_revocation_marker(user.id)
            refresh_token = create_refresh_token(data={"sub": str(user.id)})
            refresh_payload = decode_token(refresh_token)
            refresh_sid = refresh_payload.get("sid")
            access_token = create_access_token(data={"sub": str(user.id), "sid": refresh_sid})
            _lap("mint_tokens")
            await self._store_refresh_session(refresh_token, user.id)
            _lap("redis_store_session")
            return Token(access_token=access_token, token_type="bearer", refresh_token=refresh_token)
        except OAuthFailed:
            raise
        except Exception as e:
            logger.error(f"OAuth callback error for {provider}: {e}", exc_info=True)
            raise

    async def list_sessions(self, user_id: int, current_sid: str | None = None) -> list[dict]:
        key = f"{_REFRESH_USER_SESSIONS_PREFIX}{int(user_id)}"
        try:
            sids = await redis_client.smembers(key)
        except Exception:
            sids = set()
        sessions: list[dict] = []
        stale: list[str] = []
        for raw_sid in sids or []:
            sid = raw_sid.decode() if isinstance(raw_sid, (bytes, bytearray)) else str(raw_sid)
            rec_raw = await redis_client.get(f"{_REFRESH_SESSION_PREFIX}{sid}")
            if not rec_raw:
                stale.append(sid)
                continue
            try:
                rec = json.loads(rec_raw)
            except Exception:
                stale.append(sid)
                continue
            created = rec.get("created")
            last_seen = rec.get("last_seen") or created
            sessions.append({
                "id": sid,
                "created_at": datetime.fromtimestamp(created, tz=timezone.utc) if created else None,
                "last_seen_at": datetime.fromtimestamp(last_seen, tz=timezone.utc) if last_seen else None,
                "ip_address": rec.get("ip_address"),
                "user_agent": rec.get("user_agent"),
                "is_current": bool(current_sid and sid == current_sid),
            })
        if stale:
            try:
                await redis_client.srem(key, *stale)
            except Exception:
                pass
        sessions.sort(key=lambda s: (not s["is_current"], s["last_seen_at"] or datetime.min.replace(tzinfo=timezone.utc)), reverse=False)
        # Sort: current first, then most recent last_seen desc
        sessions.sort(key=lambda s: s["last_seen_at"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        sessions.sort(key=lambda s: not s["is_current"])
        return sessions

    async def revoke_session(self, user_id: int, sid: str, current_sid: str | None = None) -> bool:
        key = f"{_REFRESH_USER_SESSIONS_PREFIX}{int(user_id)}"
        # Ensure the sid belongs to this user index; if not in index, still allow delete only if record says same user.
        rec_raw = await redis_client.get(f"{_REFRESH_SESSION_PREFIX}{sid}")
        if rec_raw:
            try:
                rec = json.loads(rec_raw)
                if int(rec.get("user_id", user_id)) != int(user_id):
                    return False
            except Exception:
                pass
        await redis_client.delete(f"{_REFRESH_SESSION_PREFIX}{sid}")
        try:
            await redis_client.srem(key, sid)
        except Exception:
            pass
        await self._audit.log(
            actor_id=user_id,
            action="session_revoked",
            resource_type="session",
            resource_id=None,
            after={"sid": sid, "current_sid": current_sid},
        )
        return True

    async def revoke_other_sessions(self, user_id: int, current_sid: str | None) -> int:
        sessions = await self.list_sessions(user_id, current_sid=current_sid)
        revoked = 0
        for s in sessions:
            if s["is_current"]:
                continue
            ok = await self.revoke_session(user_id, s["id"], current_sid=current_sid)
            if ok:
                revoked += 1
        if revoked:
            await self._audit.log(
                actor_id=user_id,
                action="sessions_revoked_other",
                resource_type="user",
                resource_id=user_id,
                after={"revoked": revoked},
            )
        return revoked

    @staticmethod
    def _sub_column(provider: str) -> str:
        return {"google": "google_id", "github": "github_id"}.get(provider, "google_id")
