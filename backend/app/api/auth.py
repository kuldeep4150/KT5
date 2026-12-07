from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select

from app.api.deps import client_ip, current_user, limiter_of, sessionmaker_of, transaction
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models import User
from app.schemas import (
    ActivateIn,
    LoginIn,
    MfaDisableIn,
    MfaEnableIn,
    MfaEnableOut,
    MfaSetupIn,
    MfaSetupOut,
    MyReferrals,
    ReferralItem,
    RefreshIn,
    RegisterIn,
    RegisterOut,
    ResendCodeIn,
    TokenOut,
    UserOut,
    VerifyEmailIn,
)
from app.services import auth as svc
from app.services import client_ids, mailer, mfa, verification

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _tokens(p: svc.TokenPair) -> TokenOut:
    return TokenOut(access_token=p.access_token, expires_in=p.expires_in, refresh_token=p.refresh_token,
                    refresh_expires_in=p.refresh_expires_in)


def _too_many(retry: int) -> ApiError:
    return ApiError(429, "RATE_LIMITED", "too many attempts; try again later",
                    headers={"Retry-After": str(retry)})


CODES_PER_HOUR = 5  # emails to one address


async def _limit_codes(request: Request, email: str) -> None:
    lim = limiter_of(request)
    if lim is not None and (retry := await lim.consume("email-code", email, CODES_PER_HOUR, 3600)) is not None:
        raise _too_many(retry)


async def _send_code(request: Request, user_id: uuid.UUID, email: str, code: str) -> bool:
    """Send after the code is committed: a slow mail service must not hold the database."""
    async with sessionmaker_of(request)() as s:
        chosen = await mailer.sender(s)
    if await mailer.send(email, *verification.message(code), chosen):
        return True
    async with transaction(request) as s:
        await verification.unsent(s, user_id)
    return False


@router.post("/register", response_model=RegisterOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterIn, request: Request) -> RegisterOut:
    st = get_settings()
    ip, lim = client_ip(request), limiter_of(request)
    if lim is not None and ip is not None:
        retry = await lim.consume("register-ip", ip, st.register_max_per_ip, st.login_window_s)
        if retry is not None:
            raise _too_many(retry)
    async with sessionmaker_of(request)() as s:
        confirm = await mailer.codes_required(s)
    if confirm:
        await _limit_codes(request, svc.normalize_email(body.email))
    async with transaction(request) as s:
        user = await svc.register(s, email=body.email, password=body.password, full_name=body.full_name,
                                  country=body.country, phone=body.phone, ip=ip, confirm_email=confirm,
                                  referral_code=body.referral_code)
        code = await verification.issue(s, user.id) if confirm else None
        out = RegisterOut(**UserOut.model_validate(user).model_dump(), verification_required=confirm)
    if code is not None:
        out.email_sent = await _send_code(request, out.id, out.email, code)
    return out


@asynccontextmanager
async def _counted(request: Request, email: str) -> AsyncIterator[None]:
    """Limit password guesses around anything that checks a password."""
    st = get_settings()
    ip, lim = client_ip(request), limiter_of(request)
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
        yield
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


@router.post("/login", response_model=TokenOut)
async def login(body: LoginIn, request: Request) -> TokenOut:
    email = svc.normalize_email(body.email)
    async with _counted(request, email):
        async with transaction(request) as s:
            pair = await svc.login(s, email=email, password=body.password,
                                   user_agent=request.headers.get("user-agent"), ip=client_ip(request),
                                   code=body.code)
    return _tokens(pair)


@router.post("/activate", status_code=status.HTTP_204_NO_CONTENT)
async def activate_id(body: ActivateIn, request: Request) -> None:
    """A client with an ID made in the back office sets the first password, using the one-time code."""
    st = get_settings()
    ip, lim = client_ip(request), limiter_of(request)
    if lim is not None:
        for name, key, limit in (("activate-id", str(body.client_id), 10), ("activate-ip", ip, 40)):
            if key is not None and (retry := await lim.consume(name, key, limit, st.login_window_s)) is not None:
                raise _too_many(retry)
    async with transaction(request) as s:
        await client_ids.activate(s, client_id=body.client_id, code=body.code, password=body.password, ip=ip)


@router.post("/verify-email", status_code=status.HTTP_204_NO_CONTENT)
async def verify_email(body: VerifyEmailIn, request: Request) -> None:
    email = svc.normalize_email(body.email)
    async with _counted(request, email):
        async with transaction(request) as s:
            user = await svc.check_password(s, email=email, password=body.password)
            if user.email_pending:  # already confirmed: nothing to do
                await verification.confirm(s, user, body.code, ip=client_ip(request))


@router.post("/verify-email/resend", status_code=status.HTTP_204_NO_CONTENT)
async def resend_code(body: ResendCodeIn, request: Request) -> None:
    async with sessionmaker_of(request)() as s:
        confirm = await mailer.codes_required(s)
    if not confirm:
        raise ApiError(409, "VERIFICATION_OFF", "no confirmation is needed; sign in")
    email = svc.normalize_email(body.email)
    code = None
    async with _counted(request, email):
        async with transaction(request) as s:
            user = await svc.check_password(s, email=email, password=body.password)
            if user.email_pending:
                await _limit_codes(request, email)
                code, user_id = await verification.issue(s, user.id), user.id
    if code is not None and not await _send_code(request, user_id, email, code):
        raise ApiError(502, "EMAIL_SEND_FAILED", "the email could not be sent; try again in a moment")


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


@router.get("/me/referrals", response_model=MyReferrals)
async def my_referrals(request: Request, user: User = Depends(current_user)) -> MyReferrals:
    async with sessionmaker_of(request)() as s:
        rows = (await s.execute(select(User.full_name, User.created_at).where(User.referred_by_id == user.id)
                                .order_by(User.created_at.desc()).limit(200))).all()
    return MyReferrals(code=user.referral_code, count=len(rows),
                       items=[ReferralItem(name=n, joined_at=t) for n, t in rows])


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)) -> User:
    return user
