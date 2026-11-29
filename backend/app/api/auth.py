from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status

from app.api.deps import client_ip, current_user, limiter_of, transaction
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models import User
from app.schemas import (
    LoginIn,
    MfaDisableIn,
    MfaEnableIn,
    MfaEnableOut,
    MfaSetupIn,
    MfaSetupOut,
    RefreshIn,
    RegisterIn,
    TokenOut,
    UserOut,
)
from app.services import auth as svc
from app.services import mfa

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _tokens(p: svc.TokenPair) -> TokenOut:
    return TokenOut(access_token=p.access_token, expires_in=p.expires_in, refresh_token=p.refresh_token,
                    refresh_expires_in=p.refresh_expires_in)


def _too_many(retry: int) -> ApiError:
    return ApiError(429, "RATE_LIMITED", "too many attempts; try again later",
                    headers={"Retry-After": str(retry)})


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterIn, request: Request) -> User:
    st = get_settings()
    ip, lim = client_ip(request), limiter_of(request)
    if lim is not None and ip is not None:
        retry = await lim.consume("register-ip", ip, st.register_max_per_ip, st.login_window_s)
        if retry is not None:
            raise _too_many(retry)
    async with transaction(request) as s:
        user = await svc.register(s, email=body.email, password=body.password, full_name=body.full_name,
                                  country=body.country, phone=body.phone, ip=ip)
    return user


@router.post("/login", response_model=TokenOut)
async def login(body: LoginIn, request: Request) -> TokenOut:
    st = get_settings()
    ip, email, lim = client_ip(request), svc.normalize_email(body.email), limiter_of(request)
    w = st.login_window_s
    # Reserve the attempt BEFORE the password check (atomic INCR): per email against
    # targeted guessing, per IP against spraying many emails. Successful logins give
    # their attempt back, so in effect only failures count.
    reserved: list[tuple[str, str]] = []
    if lim is not None:
        for name, key, limit in (("login-email", email, st.login_max_failures_per_email),
                                 ("login-ip", ip, st.login_max_failures_per_ip)):
            if key is None:
                continue
            retry = await lim.consume(name, key, limit, w)
            if retry is not None:
                for n, k in reserved:  # don't burn the victim's email budget when the IP is the blocked one
                    await lim.release(n, k, w)
                raise _too_many(retry)
            reserved.append((name, key))
    try:
        async with transaction(request) as s:
            pair = await svc.login(s, email=email, password=body.password,
                                   user_agent=request.headers.get("user-agent"), ip=ip, code=body.code)
    except ApiError as exc:
        guess = exc.code in ("INVALID_CREDENTIALS", "MFA_INVALID")
        if lim is not None and not guess:  # not a guess: don't count it
            for n, k in reserved:
                await lim.release(n, k, w)
        raise
    except BaseException:
        if lim is not None:
            for n, k in reserved:
                await lim.release(n, k, w)
        raise
    if lim is not None:
        await lim.reset("login-email", email, w)  # a correct password clears earlier failures
        if ip is not None:
            await lim.release("login-ip", ip, w)
    return _tokens(pair)


@router.post("/refresh", response_model=TokenOut)
async def refresh(body: RefreshIn, request: Request) -> TokenOut:
    async with transaction(request) as s:
        pair = await svc.refresh(s, token=body.refresh_token, user_agent=request.headers.get("user-agent"),
                                 ip=client_ip(request))
    return _tokens(pair)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshIn, request: Request) -> None:
    async with transaction(request) as s:
        await svc.logout(s, token=body.refresh_token)


async def _limit_password_checks(request: Request, user: User) -> None:
    """A stolen access token must not allow unlimited password guesses."""
    st, lim = get_settings(), limiter_of(request)
    if lim is not None:
        retry = await lim.consume("mfa-password", str(user.id), st.login_max_failures_per_email, st.login_window_s)
        if retry is not None:
            raise _too_many(retry)


@router.post("/mfa/setup", response_model=MfaSetupOut)
async def mfa_setup(body: MfaSetupIn, request: Request, user: User = Depends(current_user)) -> MfaSetupOut:
    await _limit_password_checks(request, user)
    async with transaction(request) as s:
        secret, uri = await mfa.setup(s, user_id=user.id, password=body.password)
    return MfaSetupOut(secret=secret, uri=uri)


@router.post("/mfa/enable", response_model=MfaEnableOut)
async def mfa_enable(body: MfaEnableIn, request: Request, user: User = Depends(current_user)) -> MfaEnableOut:
    async with transaction(request) as s:
        codes = await mfa.enable(s, user_id=user.id, code=body.code, keep_token=body.refresh_token,
                                 ip=client_ip(request))
    return MfaEnableOut(recovery_codes=codes)


@router.post("/mfa/disable", status_code=status.HTTP_204_NO_CONTENT)
async def mfa_disable(body: MfaDisableIn, request: Request, user: User = Depends(current_user)) -> None:
    await _limit_password_checks(request, user)
    async with transaction(request) as s:
        await mfa.disable(s, user_id=user.id, password=body.password, code=body.code, ip=client_ip(request))


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)) -> User:
    return user
