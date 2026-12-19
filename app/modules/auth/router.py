from typing import Annotated, Any

from authlib.integrations.base_client import OAuthError  # type: ignore[import-untyped]
from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.i18n import gettext as _
from app.core.templates import templates
from app.modules.auth import service
from app.modules.auth.deps import (
    OAUTH_STATE_COOKIE,
    SESSION_COOKIE,
    CurrentUser,
    DbSession,
    RequiredUser,
)
from app.modules.auth.models import User
from app.modules.auth.ratelimit import RateLimited, throttle

router = APIRouter()

UNVERIFIED_NOTICE = "Verify your email to finish signing in."
RESEND_NOTICE = "If this email still needs verifying, we sent a new code."
RESET_NOTICE = "If an account exists for this email, we sent a reset code."
CODE_NOT_SENT = (
    "Your account was created, but we could not send the code. Request a new one."
)


class SignUpIn(BaseModel):
    email: str
    password: str
    name: str | None = None


class SignInIn(BaseModel):
    email: str
    password: str


class CodeIn(BaseModel):
    email: str
    code: str


class EmailIn(BaseModel):
    email: str


class ResetIn(BaseModel):
    email: str
    code: str
    password: str


class RefreshIn(BaseModel):
    refresh_token: str


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str | None
    name: str | None


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _page_context(
    error: str | None = None,
    values: dict[str, str] | None = None,
    notice: str | None = None,
) -> dict[str, Any]:
    return {
        "error": error,
        "notice": notice,
        "values": values or {},
        "providers": service.enabled_providers(),
        "telegram_bot": settings.telegram_bot_username
        if service.telegram_enabled()
        else None,
        "telegram_callback_url": service.telegram_callback_url(),
    }


def _form_response(
    request: Request, page: str, partial: str, context: dict[str, Any], status_code: int
) -> HTMLResponse:
    # htmx swaps only the form in place. A plain form post gets the whole page back.
    if _is_htmx(request):
        return templates.TemplateResponse(
            request, f"auth/partials/{partial}.html", context
        )
    return templates.TemplateResponse(
        request, f"auth/{page}.html", context, status_code=status_code
    )


def _verify_response(
    request: Request,
    email: str,
    error: str | None = None,
    notice: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    context = _page_context(error, {"email": email}, notice)
    return _form_response(
        request, "verify_email", "verify_email_form", context, status_code
    )


def _signed_in(request: Request, user: User) -> Response:
    if _is_htmx(request):
        response: Response = Response(headers={"HX-Redirect": "/account"})
    else:
        response = RedirectResponse("/account", status_code=303)
    _set_session(response, user)
    return response


def _set_session(response: Response, user: User) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        service.create_session_token(user),
        max_age=settings.auth_session_days * 24 * 60 * 60,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
    )


def _token_out(access_token: str, refresh_token: str) -> TokenOut:
    return TokenOut(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.auth_access_minutes * 60,
    )


@router.get("/sign-in", response_class=HTMLResponse)
def sign_in_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "auth/sign_in.html", _page_context())


@router.post("/sign-in", response_class=HTMLResponse, response_model=None)
def sign_in(
    request: Request,
    db: DbSession,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
) -> Response:
    try:
        throttle(request, "sign_in", service.normalize_email(email))
    except RateLimited as exc:
        context = _page_context(exc.detail, {"email": email})
        return _form_response(
            request, "sign_in", "sign_in_form", context, status_code=429
        )
    user = service.authenticate(db, email, password)
    if user is None:
        context = _page_context(_("Invalid email or password."), {"email": email})
        return _form_response(
            request, "sign_in", "sign_in_form", context, status_code=401
        )
    if user.email_verified_at is None:
        return _verify_response(request, email, notice=_(UNVERIFIED_NOTICE))
    return _signed_in(request, user)


@router.get("/sign-up", response_class=HTMLResponse)
def sign_up_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "auth/sign_up.html", _page_context())


@router.post("/sign-up", response_class=HTMLResponse, response_model=None)
def sign_up(
    request: Request,
    db: DbSession,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    name: Annotated[str, Form()] = "",
) -> Response:
    values = {"email": email, "name": name}
    try:
        throttle(request, "sign_up")
        service.sign_up(db, email, password, name)
    except RateLimited as exc:
        context = _page_context(exc.detail, values)
        return _form_response(
            request, "sign_up", "sign_up_form", context, status_code=429
        )
    except service.EmailDeliveryError:
        return _verify_response(request, email, error=_(CODE_NOT_SENT))
    except service.AuthError as exc:
        context = _page_context(str(exc), values)
        return _form_response(
            request, "sign_up", "sign_up_form", context, status_code=400
        )
    address = service.normalize_email(email)
    return _verify_response(
        request,
        address,
        notice=_("We sent a 6-digit code to {address}.", address=address),
    )


@router.get("/verify-email", response_class=HTMLResponse)
def verify_email_page(request: Request) -> HTMLResponse:
    return _verify_response(request, "")


@router.post("/verify-email", response_class=HTMLResponse, response_model=None)
def verify_email(
    request: Request,
    db: DbSession,
    email: Annotated[str, Form()],
    code: Annotated[str, Form()],
) -> Response:
    try:
        throttle(request, "confirm", service.normalize_email(email))
        user = service.confirm_email(db, email, code)
    except RateLimited as exc:
        return _verify_response(request, email, error=exc.detail, status_code=429)
    except service.AuthError as exc:
        return _verify_response(request, email, error=str(exc), status_code=400)
    return _signed_in(request, user)


@router.post("/verify-email/resend", response_class=HTMLResponse)
def resend_verification(
    request: Request, db: DbSession, email: Annotated[str, Form()]
) -> HTMLResponse:
    try:
        throttle(request, "code", service.normalize_email(email))
    except RateLimited as exc:
        return _verify_response(request, email, error=exc.detail, status_code=429)
    service.resend_verification(db, email)
    return _verify_response(request, email, notice=_(RESEND_NOTICE))


@router.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "auth/forgot_password.html", _page_context()
    )


@router.post("/forgot-password", response_class=HTMLResponse, response_model=None)
def forgot_password(
    request: Request, db: DbSession, email: Annotated[str, Form()]
) -> Response:
    values = {"email": email}
    try:
        throttle(request, "code", service.normalize_email(email))
    except RateLimited as exc:
        context = _page_context(exc.detail, values)
        return _form_response(
            request, "forgot_password", "forgot_password_form", context, 429
        )
    service.request_reset(db, email)
    context = _page_context(notice=_(RESET_NOTICE), values=values)
    return _form_response(
        request, "forgot_password", "forgot_password_form", context, 200
    )


@router.get("/reset-password", response_class=HTMLResponse)
def reset_password_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "auth/reset_password.html", _page_context()
    )


@router.post("/reset-password", response_class=HTMLResponse, response_model=None)
def reset_password(
    request: Request,
    db: DbSession,
    email: Annotated[str, Form()],
    code: Annotated[str, Form()],
    password: Annotated[str, Form()],
) -> Response:
    values = {"email": email}
    try:
        throttle(request, "confirm", service.normalize_email(email))
        user = service.reset_password(db, email, code, password)
    except RateLimited as exc:
        context = _page_context(exc.detail, values)
        return _form_response(
            request, "reset_password", "reset_password_form", context, 429
        )
    except service.AuthError as exc:
        context = _page_context(str(exc), values)
        return _form_response(
            request, "reset_password", "reset_password_form", context, 400
        )
    return _signed_in(request, user)


@router.post("/sign-out")
def sign_out() -> RedirectResponse:
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, secure=settings.auth_cookie_secure
    )
    return response


@router.get("/account", response_class=HTMLResponse, response_model=None)
def account_page(request: Request, user: CurrentUser) -> Response:
    if user is None:
        return RedirectResponse("/sign-in", status_code=303)
    return templates.TemplateResponse(request, "auth/account.html", {"user": user})


@router.get("/partials/auth/nav", response_class=HTMLResponse)
def nav_partial(request: Request, user: CurrentUser) -> HTMLResponse:
    # Loaded by base.html once per full page load. hx-preserve keeps it across
    # boosted navigation, so the nav is not fetched again on each page change.
    return templates.TemplateResponse(request, "auth/partials/nav.html", {"user": user})


@router.post("/api/auth/signup", status_code=201, response_model=UserOut)
def api_sign_up(request: Request, body: SignUpIn, db: DbSession) -> UserOut:
    throttle(request, "sign_up")
    try:
        user = service.sign_up(db, body.email, body.password, body.name)
    except service.EmailTakenError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except service.EmailDeliveryError as exc:
        raise HTTPException(status_code=503, detail=CODE_NOT_SENT) from exc
    except service.AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return UserOut.model_validate(user)


@router.post("/api/auth/verify-email", response_model=TokenOut)
def api_verify_email(request: Request, body: CodeIn, db: DbSession) -> TokenOut:
    throttle(request, "confirm", service.normalize_email(body.email))
    try:
        user = service.confirm_email(db, body.email, body.code)
    except service.AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _token_out(*service.issue_token_pair(db, user))


@router.post("/api/auth/verify-email/resend", status_code=202)
def api_resend_verification(request: Request, body: EmailIn, db: DbSession) -> None:
    throttle(request, "code", service.normalize_email(body.email))
    service.resend_verification(db, body.email)


@router.post("/api/auth/password/forgot", status_code=202)
def api_forgot_password(request: Request, body: EmailIn, db: DbSession) -> None:
    throttle(request, "code", service.normalize_email(body.email))
    service.request_reset(db, body.email)


@router.post("/api/auth/password/reset", response_model=TokenOut)
def api_reset_password(request: Request, body: ResetIn, db: DbSession) -> TokenOut:
    throttle(request, "confirm", service.normalize_email(body.email))
    try:
        user = service.reset_password(db, body.email, body.code, body.password)
    except service.AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _token_out(*service.issue_token_pair(db, user))


@router.post("/api/auth/token", response_model=TokenOut)
def api_token(request: Request, body: SignInIn, db: DbSession) -> TokenOut:
    throttle(request, "sign_in", service.normalize_email(body.email))
    user = service.authenticate(db, body.email, body.password)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if user.email_verified_at is None:
        raise HTTPException(status_code=403, detail=UNVERIFIED_NOTICE)
    return _token_out(*service.issue_token_pair(db, user))


@router.post("/api/auth/refresh", response_model=TokenOut)
def api_refresh(body: RefreshIn, db: DbSession) -> TokenOut:
    pair = service.rotate_refresh_token(db, body.refresh_token)
    if pair is None:
        raise HTTPException(status_code=401, detail="Invalid refresh token.")
    return _token_out(*pair)


@router.post("/api/auth/signout", status_code=204)
def api_sign_out(body: RefreshIn, db: DbSession) -> None:
    service.revoke_refresh_token(db, body.refresh_token)


@router.get("/api/auth/me", response_model=UserOut)
def api_me(user: RequiredUser) -> UserOut:
    return UserOut.model_validate(user)


@router.get("/auth/oauth/{provider}/login")
async def oauth_login(provider: str) -> RedirectResponse:
    if provider not in service.enabled_providers():
        raise HTTPException(status_code=404)
    state, cookie = service.new_oauth_state(provider)
    response = RedirectResponse(
        await service.provider_login_url(provider, state), status_code=302
    )
    response.set_cookie(
        OAUTH_STATE_COOKIE,
        cookie,
        max_age=service.OAUTH_STATE_MINUTES * 60,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path="/auth/oauth",
    )
    return response


@router.get("/auth/oauth/{provider}/callback", response_model=None)
async def oauth_callback(
    provider: str,
    request: Request,
    db: DbSession,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    if provider not in service.enabled_providers():
        raise HTTPException(status_code=404)
    cookie = request.cookies.get(OAUTH_STATE_COOKIE)
    if error is not None or code is None or state is None:
        return _oauth_failed(request, _("Sign in was cancelled. Try again."))
    if not service.oauth_state_matches(cookie, provider, state):
        return _oauth_failed(request, _("This sign in link expired. Try again."))
    try:
        profile = await service.fetch_provider_profile(provider, code)
        user = await run_in_threadpool(service.link_oauth_identity, db, profile)
    except OAuthError:
        return _oauth_failed(
            request, _("The provider rejected the sign in. Try again.")
        )
    except service.AuthError as exc:
        return _oauth_failed(request, str(exc))
    response = RedirectResponse("/account", status_code=303)
    response.delete_cookie(OAUTH_STATE_COOKIE, path="/auth/oauth")
    _set_session(response, user)
    return response


@router.get("/auth/telegram/callback", response_model=None)
def telegram_callback(request: Request, db: DbSession) -> Response:
    if not service.telegram_enabled():
        raise HTTPException(status_code=404)
    try:
        profile = service.telegram_profile(dict(request.query_params))
        user = service.link_oauth_identity(db, profile)
    except service.AuthError as exc:
        return _oauth_failed(request, str(exc))
    response = RedirectResponse("/account", status_code=303)
    _set_session(response, user)
    return response


def _oauth_failed(request: Request, error: str) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "auth/sign_in.html", _page_context(error), status_code=400
    )
