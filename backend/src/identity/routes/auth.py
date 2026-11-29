import hashlib
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials

from src.identity.models.user import User
from src.identity.schemas.profile import SessionListResponse
from src.identity.schemas.user import (
    ForgotPasswordRequest,
    LoginResponse,
    OAuthExchangeRequest,
    RefreshTokenRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    Token,
    TokenWithUser,
    TwoFactorVerifyRequest,
    UserCreate,
    UserLogin,
    UserResponse,
    VerifyEmailRequest,
)
from src.identity.services.auth_service import AuthService
from src.identity.services.email_service import EmailService
from src.identity.services.sso import SSOProviderRegistry
from src.shared.core.client_ip import get_client_ip
from src.shared.core.config import settings
from src.shared.core.deps import (
    bearer_scheme_optional,
    get_auth_service,
    get_current_token_payload,
    get_current_user,
)
from src.shared.core.redis import check_rate_limit, rate_limit_headers, redis_client
from src.shared.core.security import create_access_token, decode_token
from src.shared.errors import ServiceUnavailableError

router = APIRouter(prefix="/auth", tags=["Auth"])

logger = logging.getLogger("url-shortener")


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED,
    summary="Register new user",
    response_description="The newly created user (password excluded)")
async def register(payload: UserCreate, svc: AuthService = Depends(get_auth_service)):
    return await svc.register(payload.email, payload.password)


@router.post("/login", response_model=LoginResponse,
    summary="Login",
    description="Authenticate with email and password. Returns access/refresh tokens, or a 2FA challenge when two-factor authentication is enabled.")
async def login(
    request: Request,
    response: Response,
    payload: UserLogin,
    svc: AuthService = Depends(get_auth_service),
):
    await _enforce_auth_rate_limit(request, "login")
    account_key = await _enforce_login_account_limit(request, payload.email)
    result = await svc.login(
        payload.email,
        payload.password,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    # A successful sign-in clears the account's failure budget. Failed attempts
    # are the only ones that accumulate, so a legitimate user is never left
    # throttled by someone else's guessing once they prove the password.
    await _clear_login_account_limit(account_key)
    if isinstance(result, dict):
        return result
    _set_auth_cookies(response, result.access_token, result.refresh_token)
    return LoginResponse(
        access_token=result.access_token,
        token_type=result.token_type,
        refresh_token=result.refresh_token,
        two_factor_required=False,
    )


@router.post("/2fa/verify", response_model=Token,
    summary="Verify 2FA login challenge",
    description="Complete a two-factor login challenge using a TOTP code or recovery code.")
async def verify_two_factor(
    request: Request,
    response: Response,
    payload: TwoFactorVerifyRequest,
    svc: AuthService = Depends(get_auth_service),
):
    await _enforce_auth_rate_limit(request, "login")
    token = await svc.verify_two_factor_login(
        payload.challenge_token,
        payload.code,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_auth_cookies(response, token.access_token, token.refresh_token)
    return token


@router.post("/refresh", response_model=Token,
    summary="Refresh access token")
async def refresh(
    request: Request,
    response: Response,
    payload: Optional[RefreshTokenRequest] = None,
    svc: AuthService = Depends(get_auth_service),
):
    await _enforce_auth_rate_limit(request, "refresh")
    refresh_token = payload.refresh_token if payload and payload.refresh_token else request.cookies.get("refresh_token")
    try:
        if not refresh_token:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing refresh token")
        token = await svc.refresh(
            refresh_token,
            ip_address=get_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except Exception:
        # A refresh that fails means the refresh cookie is dead: expired,
        # revoked, replayed, or the user's account deactivated. The cookie was
        # httpOnly, so nothing client-side can remove it, and JS cannot even see
        # it. Left in place it is replayed on every subsequent request for the
        # rest of its max_age (7 days by default) — each replay a wasted round
        # trip that also consumes the per-IP `refresh` rate-limit budget, so a
        # stuck client can throttle the user's own next login.
        #
        # Raising here would discard the `response` object and its headers, so
        # the delete has to be sent as the response itself.
        return _refresh_rejected_response()
    _set_auth_cookies(response, token.access_token, token.refresh_token)
    return token


@router.post("/logout",
    summary="Logout",
    description="Blacklists the current access/refresh tokens and clears auth cookies. Does not require a "
                "valid Authorization header so the client can always clear its cookies.")
async def logout(
    request: Request,
    response: Response,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme_optional),
    svc: AuthService = Depends(get_auth_service),
):
    # Best-effort blacklist — an expired/absent token must not block cookie clearing.
    if credentials:
        try:
            await svc.logout(credentials.credentials)
        except Exception:
            pass
    refresh_cookie = request.cookies.get("refresh_token")
    if refresh_cookie:
        try:
            await svc.logout(refresh_cookie)
        except Exception:
            pass
    _clear_auth_cookies(response)
    return {"detail": "Successfully logged out"}


@router.post("/forgot-password",
    summary="Request password reset")
async def forgot_password(
    request: Request,
    payload: ForgotPasswordRequest,
    svc: AuthService = Depends(get_auth_service),
):
    await _enforce_auth_rate_limit(request, "forgot_password")
    # Checked before any account lookup: an unconfigured mail server is a 503
    # for *every* address, so the status code cannot reveal whether an account
    # exists. The old code returned "link has been sent" even when no mail
    # could ever be delivered.
    if not EmailService.is_configured():
        raise ServiceUnavailableError(
            "Email delivery is not configured on this server. Contact an administrator."
        )
    await svc.forgot_password(payload.email)
    return {"detail": "If the email exists, a password reset has been requested"}


@router.post("/reset-password",
    summary="Reset password with token")
async def reset_password(
    request: Request,
    payload: ResetPasswordRequest,
    svc: AuthService = Depends(get_auth_service),
):
    await _enforce_auth_rate_limit(request, "reset_password")
    await svc.reset_password(payload.token, payload.new_password)
    return {"detail": "Password has been reset successfully"}


@router.post("/verify-email",
    summary="Verify email address")
async def verify_email(
    request: Request,
    payload: VerifyEmailRequest,
    svc: AuthService = Depends(get_auth_service),
):
    await _enforce_auth_rate_limit(request, "verify_email")
    await svc.verify_email(payload.token)
    return {"detail": "Email verified successfully"}


@router.post("/resend-verification",
    summary="Resend the email verification link")
async def resend_verification(
    request: Request,
    current_user: User = Depends(get_current_user),
    svc: AuthService = Depends(get_auth_service),
):
    # Declared as a static path, and there is no parameterised sibling under
    # /auth, so there is no ordering hazard here (contrast /oauth/exchange,
    # which must stay above /oauth/{provider}).
    await _enforce_auth_rate_limit(request, "resend_verification")
    if not await svc.resend_verification(current_user):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Email delivery is not configured on this server. Contact an administrator.",
        )
    return {"detail": "If your address is unverified, a new verification link has been sent"}


@router.post("/verify-email/resend",
    summary="Resend the verification link for a locked-out address")
async def resend_verification_for_email(
    request: Request,
    payload: ResendVerificationRequest,
    svc: AuthService = Depends(get_auth_service),
):
    # Unauthenticated by design: the login gate that refuses access to an
    # unverified user also bars them from the authenticated resend endpoint
    # above. This is their only way back in once the signup mail (24h token) is
    # gone. Declared as a static path with no parameterised sibling under
    # /verify-email, so ordering is not a hazard.
    await _enforce_auth_rate_limit(request, "verify_email_resend")
    if not await svc.resend_verification_for_email(payload.email):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Email delivery is not configured on this server. Contact an administrator.",
        )
    return {"detail": "If the email address is unverified, a new verification link has been sent"}


@router.get("/me", response_model=UserResponse,
    summary="Get current user profile")
async def get_me(current_user: User = Depends(get_current_user)):
    return current_user


@router.get("/sessions", response_model=SessionListResponse,
    summary="List active sessions",
    description="List active refresh sessions/devices for the current user.")
async def list_sessions(
    current_user: User = Depends(get_current_user),
    payload: dict = Depends(get_current_token_payload),
    svc: AuthService = Depends(get_auth_service),
):
    current_sid = payload.get("sid")
    sessions = await svc.list_sessions(current_user.id, current_sid=current_sid)
    return {"sessions": sessions}


@router.delete("/sessions/{session_id}",
    summary="Revoke a session",
    description="Revoke a specific active session/device. Revoking the current session signs you out on next refresh.")
async def revoke_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    payload: dict = Depends(get_current_token_payload),
    svc: AuthService = Depends(get_auth_service),
):
    current_sid = payload.get("sid")
    await svc.revoke_session(current_user.id, session_id, current_sid=current_sid)
    return {"detail": "Session revoked."}


@router.delete("/sessions",
    summary="Revoke all other sessions",
    description="Revoke every active session except the current one.")
async def revoke_other_sessions(
    current_user: User = Depends(get_current_user),
    payload: dict = Depends(get_current_token_payload),
    svc: AuthService = Depends(get_auth_service),
):
    current_sid = payload.get("sid")
    revoked = await svc.revoke_other_sessions(current_user.id, current_sid=current_sid)
    return {"detail": f"Revoked {revoked} other session(s)."}


@router.get("/providers",
    summary="List configured SSO providers")
async def list_providers():
    # Only providers with a full config (id + secret): advertising an
    # id-only provider would render a login button whose consent round trip
    # can only fail at token exchange.
    return {"providers": SSOProviderRegistry.configured_providers()}


@router.post("/oauth/exchange", response_model=TokenWithUser,
    summary="Exchange OAuth handoff code",
    description="One-time exchange of the OAuth callback handoff code for a token pair. Also sets the "
                "auth cookies so the client has a full session immediately — no separate refresh hop. "
                "Returns the user alongside the tokens so the login page can skip a follow-up /auth/me.")
async def oauth_exchange(
    request: Request,
    response: Response,
    payload: OAuthExchangeRequest,
    svc: AuthService = Depends(get_auth_service),
):
    await _enforce_auth_rate_limit(request, "oauth_exchange")
    # MUST be declared before /oauth/{provider}: Starlette matches routes in
    # registration order, so a parameterized route would otherwise swallow the
    # static "exchange" path and the one-time handoff could never be redeemed.
    refresh_token = await svc.exchange_oauth_handoff(payload.code)
    # Mint an access token from the refresh token so the session cookies are
    # complete without another round trip. The one-time code is already consumed
    # server-side, so establishing the session here avoids a second request whose
    # failure would strand the user mid-login.
    token_payload = decode_token(refresh_token)
    user_id = token_payload.get("sub")
    if not user_id or token_payload.get("type") != "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid OAuth handoff")
    user = await svc.user_repo.get(int(user_id))
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OAuth user not found")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is deactivated")
    access_token = create_access_token(data={"sub": str(user_id)})
    _set_auth_cookies(response, access_token, refresh_token)
    return TokenWithUser(
        access_token=access_token,
        token_type="bearer",
        refresh_token=refresh_token,
        user=UserResponse.model_validate(user),
    )


@router.post("/oauth/{provider}",
    summary="Initiate OAuth flow",
    description="Returns the authorization URL for the given SSO provider (Google, GitHub, etc.).")
async def initiate_oauth(request: Request, provider: str, svc: AuthService = Depends(get_auth_service)):
    await _enforce_auth_rate_limit(request, "oauth_callback")
    auth_url, state = await svc.oauth_init(provider)
    return {"authorization_url": auth_url, "state": state}


@router.get("/oauth/{provider}/callback",
    summary="Complete OAuth callback",
    description="Exchange the OAuth authorization code for a JWT token pair, then redirect to frontend.")
async def oauth_callback(
    request: Request,
    provider: str,
    code: str,
    state: str,
    svc: AuthService = Depends(get_auth_service),
):
    await _enforce_auth_rate_limit(request, "oauth_callback")
    tokens = await svc.oauth_callback(provider, code, state)
    # The refresh token is never put in the redirect URL (it would leak through
    # access logs and Referer headers). Instead a short-lived one-time handoff
    # code is passed; the login page exchanges it for the token pair.
    if not tokens.refresh_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OAuth login failed")
    handoff = await svc.create_oauth_handoff(tokens.refresh_token)
    redirect_url = f"{settings.FRONTEND_URL}/login?code={handoff}"
    return RedirectResponse(url=redirect_url, status_code=302)


def _set_auth_cookies(response: Response, access_token: str, refresh_token: str | None) -> None:
    is_prod = settings.ENVIRONMENT == "production"
    response.set_cookie(
        key="access_token",
        value=access_token,
        # Deliberately longer than ACCESS_TOKEN_EXPIRE_MINUTES: the browser keeps
        # presenting the expired access token, the API answers 401, and the
        # client swaps it using the refresh cookie. Tying this to the access
        # token's own TTL would log every user out every hour.
        max_age=settings.ACCESS_COOKIE_MAX_AGE,
        path="/",
        secure=is_prod,
        httponly=True,
        samesite="lax",
    )
    if refresh_token:
        response.set_cookie(
            key="refresh_token",
            value=refresh_token,
            # Validated against REFRESH_TOKEN_EXPIRE_DAYS in Settings, so the
            # cookie can never outlive the token it carries and start replaying
            # a dead credential.
            max_age=settings.REFRESH_COOKIE_MAX_AGE,
            path="/",
            secure=is_prod,
            httponly=True,
            samesite="lax",
        )


def _clear_auth_cookies(response: Response) -> None:
    """Delete both auth cookies on a response.

    The only thing that can clear them: both are httpOnly, so `document.cookie`
    can neither read nor delete them.
    """
    is_prod = settings.ENVIRONMENT == "production"
    for key in ("access_token", "refresh_token"):
        response.delete_cookie(key, path="/", secure=is_prod, httponly=True, samesite="lax")


def _refresh_rejected_response() -> JSONResponse:
    """401 for a dead refresh token, carrying the cookie deletion.

    Built by hand rather than raised, because raising an AppError/HTTPException
    discards the injected `Response` and any headers set on it — which is
    precisely the header that has to reach the browser.
    """
    resp = JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": "Refresh token is no longer valid."},
    )
    _clear_auth_cookies(resp)
    return resp


# --- Auth-path rate limits -------------------------------------------------
# The global middleware only applies a blanket per-IP-per-path bucket sized for
# normal API traffic (60 burst / 1 per sec). Credential endpoints need much
# tighter budgets: a login bucket that refills at 1/s permits thousands of
# guesses per hour, and forgot-password is an unauthenticated mail cannon.
_AUTH_LIMITS = {
    "login": (10, 1.0 / 10.0),          # 10 attempts, refilling 1 per 10s
    "forgot_password": (5, 1.0 / 600.0),  # 5 per 10 min
    "reset_password": (10, 1.0 / 300.0),  # 10 per 5 min
    "verify_email": (20, 1.0 / 60.0),     # 20 per minute
    # Authenticated, but it is still a mail cannon: a shared NAT could otherwise
    # let one caller flood a mailbox.
    "resend_verification": (5, 1.0 / 300.0),  # 5 per 5 min
    "verify_email_resend": (5, 1.0 / 300.0),  # 5 per 5 min (unauthenticated)
    "refresh": (60, 1.0 / 2.0),           # concurrent 401 storms are normal
    "oauth_exchange": (20, 1.0 / 30.0),
    "oauth_callback": (30, 1.0 / 10.0),
}


async def _enforce_auth_rate_limit(request: Request, action: str) -> None:
    capacity, refill = _AUTH_LIMITS[action]
    key = f"rl:auth:{action}:{get_client_ip(request)}"
    result = await check_rate_limit(key, capacity=capacity, refill_rate_per_sec=refill)
    if result.limited:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts. Please wait and try again.",
            headers=rate_limit_headers(result, capacity),
        )


# The per-IP login budget above is bypassed by a distributed attacker (one IP
# each). A second bucket keyed by the *account* caps guesses across all source
# IPs. It is failure-weighted in practice: a successful login deletes the key,
# so only failed attempts remain. The key is a hash, not the address, so Redis
# never stores user emails.
#
# Capacity is deliberately high enough that an attacker cannot cheaply lock a
# known account out, while still capping a distributed guessing run. The
# per-IP bucket remains the first line of defense; this is the backstop.
_LOGIN_ACCOUNT_CAPACITY = 50
_LOGIN_ACCOUNT_REFILL = 1.0 / 60.0


def _login_account_key(email: str) -> str:
    digest = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()
    return f"rl:login_account:{digest}"


async def _enforce_login_account_limit(request: Request, email: str) -> str:
    key = _login_account_key(email)
    result = await check_rate_limit(
        key,
        capacity=_LOGIN_ACCOUNT_CAPACITY,
        refill_rate_per_sec=_LOGIN_ACCOUNT_REFILL,
    )
    if result.limited:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts for this account. Please wait and try again.",
            headers=rate_limit_headers(result, _LOGIN_ACCOUNT_CAPACITY),
        )
    return key


async def _clear_login_account_limit(key: str) -> None:
    """Best-effort: a Redis blip must not turn a valid login into a 500."""
    try:
        await redis_client.delete(key)
    except Exception as e:
        logger.warning("Failed to clear login account bucket: %s", e)
