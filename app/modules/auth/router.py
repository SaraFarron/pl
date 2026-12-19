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

router = APIRouter()


class SignUpIn(BaseModel):
    email: str
    password: str
    name: str | None = None


class SignInIn(BaseModel):
    email: str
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
    email: str
    name: str | None


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _page_context(
    error: str | None = None, values: dict[str, str] | None = None
) -> dict[str, Any]:
    return {
        "error": error,
        "values": values or {},
        "providers": service.enabled_providers(),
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
    user = service.authenticate(db, email, password)
    if user is None:
        context = _page_context(_("Invalid email or password."), {"email": email})
        return _form_response(
            request, "sign_in", "sign_in_form", context, status_code=401
        )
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
        user = service.sign_up(db, email, password, name)
    except service.AuthError as exc:
        context = _page_context(str(exc), values)
        return _form_response(
            request, "sign_up", "sign_up_form", context, status_code=400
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
    # Loaded by base.html on every page, so the nav shows the current sign-in state.
    return templates.TemplateResponse(request, "auth/partials/nav.html", {"user": user})


@router.post("/api/auth/signup", status_code=201, response_model=UserOut)
def api_sign_up(body: SignUpIn, db: DbSession) -> UserOut:
    try:
        user = service.sign_up(db, body.email, body.password, body.name)
    except service.EmailTakenError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except service.AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return UserOut.model_validate(user)


@router.post("/api/auth/token", response_model=TokenOut)
def api_token(body: SignInIn, db: DbSession) -> TokenOut:
    user = service.authenticate(db, body.email, body.password)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )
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


def _oauth_failed(request: Request, error: str) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "auth/sign_in.html", _page_context(error), status_code=400
    )
