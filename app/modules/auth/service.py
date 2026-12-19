import hashlib
import hmac
import logging
import re
import secrets
import smtplib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from authlib.integrations.starlette_client import OAuth  # type: ignore[import-untyped]
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.i18n import gettext as _
from app.modules.auth import mail
from app.modules.auth.models import EmailCode, OAuthAccount, RefreshToken, User, utcnow

logger = logging.getLogger(__name__)

ALGORITHM = "HS256"
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
OAUTH_PROVIDERS = ("github", "google")
OAUTH_STATE_MINUTES = 10
TELEGRAM = "telegram"
TELEGRAM_MAX_AGE_SECONDS = 24 * 60 * 60
CODE_VERIFY = "verify"
CODE_RESET = "reset"
CODE_MINUTES = 15
CODE_MAX_ATTEMPTS = 5
CODE_EMAILS = {
    CODE_VERIFY: (
        "Verify your email",
        "Your verification code is {code}. It expires in {minutes} minutes. "
        "If you did not sign up, ignore this email.",
    ),
    CODE_RESET: (
        "Reset your password",
        "Your password reset code is {code}. It expires in {minutes} minutes. "
        "If you did not ask for this, ignore this email.",
    ),
}
WRONG_CODE = "That code is wrong or has expired."
UNVERIFIED_EXISTS = (
    "An unverified account already uses this email. Reset its password to claim it."
)

_hasher = PasswordHash.recommended()

# A provider is registered only when both its client id and secret are set.
oauth = OAuth()
if settings.github_client_id and settings.github_client_secret:
    oauth.register(
        "github",
        client_id=settings.github_client_id,
        client_secret=settings.github_client_secret,
        access_token_url="https://github.com/login/oauth/access_token",
        authorize_url="https://github.com/login/oauth/authorize",
        api_base_url="https://api.github.com/",
        client_kwargs={"scope": "read:user user:email"},
    )
if settings.google_client_id and settings.google_client_secret:
    oauth.register(
        "google",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


class AuthError(Exception):
    """A sign up or OAuth link that cannot proceed. The message is safe to show."""


class EmailTakenError(AuthError):
    pass


class EmailDeliveryError(AuthError):
    """A code was saved but its email was not sent. The user can ask for a new one."""


@dataclass(frozen=True)
class ProviderProfile:
    provider: str
    provider_user_id: str
    email: str | None
    email_verified: bool
    name: str | None


def _aware(value: datetime) -> datetime:
    # SQLite returns naive datetimes. Postgres returns aware ones.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _clean_name(name: str | None) -> str | None:
    return (name or "").strip()[:200] or None


def normalize_email(email: str) -> str:
    return email.strip().lower()


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == normalize_email(email)))


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise EmailTakenError(_("An account with this email already exists.")) from None


def _check_password(password: str) -> None:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise AuthError(
            _(
                "Password must be {minimum} to {maximum} characters.",
                minimum=MIN_PASSWORD_LENGTH,
                maximum=MAX_PASSWORD_LENGTH,
            )
        )


def sign_up(db: Session, email: str, password: str, name: str | None) -> User:
    """Create an unverified account and email it a verification code."""
    email = normalize_email(email)
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        raise AuthError(_("Enter a valid email address."))
    _check_password(password)
    user = User(
        email=email, password_hash=_hasher.hash(password), name=_clean_name(name)
    )
    db.add(user)
    _commit(db)
    send_code(db, user, email, CODE_VERIFY)
    return user


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = get_user_by_email(db, email)
    # An OAuth-only user has no hash. It fails like a wrong password.
    if user is None or user.password_hash is None or not user.is_active:
        return None
    if not _hasher.verify(password, user.password_hash):
        return None
    return user


def _jwt(claims: dict[str, Any], typ: str, lifetime: timedelta) -> str:
    # `typ` keeps the token kinds apart: a session cookie is not an access token.
    now = utcnow()
    payload = {**claims, "typ": typ, "iat": now, "exp": now + lifetime}
    return jwt.encode(payload, settings.auth_jwt_secret, algorithm=ALGORITHM)


def _read_jwt(token: str, typ: str) -> dict[str, Any] | None:
    try:
        claims: dict[str, Any] = jwt.decode(
            token, settings.auth_jwt_secret, algorithms=[ALGORITHM]
        )
    except jwt.InvalidTokenError:
        return None
    return claims if claims.get("typ") == typ else None


def _user_from_jwt(db: Session, token: str, typ: str) -> User | None:
    claims = _read_jwt(token, typ)
    if claims is None:
        return None
    user = db.get(User, int(claims["sub"]))
    return user if user is not None and user.is_active else None


def create_access_token(user: User) -> str:
    lifetime = timedelta(minutes=settings.auth_access_minutes)
    return _jwt({"sub": str(user.id)}, "access", lifetime)


def create_session_token(user: User) -> str:
    lifetime = timedelta(days=settings.auth_session_days)
    return _jwt({"sub": str(user.id)}, "session", lifetime)


def user_from_access_token(db: Session, token: str) -> User | None:
    return _user_from_jwt(db, token, "access")


def user_from_session_token(db: Session, token: str) -> User | None:
    return _user_from_jwt(db, token, "session")


def _hash_refresh_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _find_refresh_token(db: Session, raw: str) -> RefreshToken | None:
    return db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == _hash_refresh_token(raw))
    )


def issue_token_pair(db: Session, user: User) -> tuple[str, str]:
    """Return a new (access token, refresh token) pair. Only the hash is stored."""
    raw = secrets.token_urlsafe(32)
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=_hash_refresh_token(raw),
            expires_at=utcnow() + timedelta(days=settings.auth_refresh_days),
        )
    )
    db.commit()
    return create_access_token(user), raw


def _revoke_all_refresh_tokens(db: Session, user_id: int) -> None:
    db.query(RefreshToken).filter(
        RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None)
    ).update({RefreshToken.revoked_at: utcnow()}, synchronize_session=False)
    db.commit()


def rotate_refresh_token(db: Session, raw: str) -> tuple[str, str] | None:
    """Revoke the refresh token and return a new pair.

    Only one caller can claim a token. A replay of a used or revoked token means it
    leaked, so every refresh token of that user is revoked.
    """
    stored = _find_refresh_token(db, raw)
    if stored is None or _aware(stored.expires_at) <= utcnow():
        return None
    user = db.get(User, stored.user_id)
    if user is None or not user.is_active:
        return None
    # A conditional UPDATE is atomic: a concurrent claim matches zero rows.
    claimed = (
        db.query(RefreshToken)
        .filter(RefreshToken.id == stored.id, RefreshToken.revoked_at.is_(None))
        .update({RefreshToken.revoked_at: utcnow()}, synchronize_session=False)
    )
    if claimed == 0:
        _revoke_all_refresh_tokens(db, user.id)
        return None
    return issue_token_pair(db, user)


def revoke_refresh_token(db: Session, raw: str) -> None:
    stored = _find_refresh_token(db, raw)
    if stored is not None and stored.revoked_at is None:
        stored.revoked_at = utcnow()
        db.commit()


def _hash_code(user_id: int, purpose: str, code: str) -> str:
    # Keyed, so a leaked table cannot be brute forced. Six digits is a small space.
    message = f"{purpose}:{user_id}:{code}".encode()
    return hmac.new(
        settings.auth_jwt_secret.encode(), message, hashlib.sha256
    ).hexdigest()


def send_code(db: Session, user: User, email: str, purpose: str) -> None:
    """Replace the user's code for this purpose with a new one, and email it."""
    db.query(EmailCode).filter(
        EmailCode.user_id == user.id, EmailCode.purpose == purpose
    ).delete()
    code = f"{secrets.randbelow(10**6):06d}"
    db.add(
        EmailCode(
            user_id=user.id,
            purpose=purpose,
            code_hash=_hash_code(user.id, purpose, code),
            attempts=0,
            expires_at=utcnow() + timedelta(minutes=CODE_MINUTES),
        )
    )
    db.commit()
    subject, template = CODE_EMAILS[purpose]
    try:
        mail.send_email(
            email,
            _(subject),
            _(template, code=code, minutes=CODE_MINUTES),
        )
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailDeliveryError(
            _("We could not send the email. Try again shortly.")
        ) from exc


def _send_quietly(db: Session, user: User, email: str, purpose: str) -> None:
    # Callers answer the same either way, so a failed send is only logged.
    try:
        send_code(db, user, email, purpose)
    except EmailDeliveryError:
        logger.exception("Could not send a %s code", purpose)


def _take_code(db: Session, email: str, purpose: str, code: str) -> User | None:
    """Return the user if the code is live for this purpose. A wrong guess counts."""
    user = get_user_by_email(db, email)
    if user is None or not user.is_active:
        return None
    stored = db.scalar(
        select(EmailCode).where(
            EmailCode.user_id == user.id,
            EmailCode.purpose == purpose,
            EmailCode.used_at.is_(None),
        )
    )
    if (
        stored is None
        or stored.attempts >= CODE_MAX_ATTEMPTS
        or _aware(stored.expires_at) <= utcnow()
    ):
        return None
    expected = _hash_code(user.id, purpose, code)
    if not hmac.compare_digest(stored.code_hash.encode(), expected.encode()):
        stored.attempts += 1
        db.commit()
        return None
    stored.used_at = utcnow()
    db.commit()
    return user


def confirm_email(db: Session, email: str, code: str) -> User:
    user = _take_code(db, email, CODE_VERIFY, code)
    if user is None:
        raise AuthError(_(WRONG_CODE))
    user.email_verified_at = user.email_verified_at or utcnow()
    db.commit()
    return user


def resend_verification(db: Session, email: str) -> None:
    user = get_user_by_email(db, email)
    if user is not None and user.is_active and user.email_verified_at is None:
        _send_quietly(db, user, normalize_email(email), CODE_VERIFY)


def request_reset(db: Session, email: str) -> None:
    user = get_user_by_email(db, email)
    if user is not None and user.is_active:
        _send_quietly(db, user, normalize_email(email), CODE_RESET)


def reset_password(db: Session, email: str, code: str, password: str) -> User:
    """Set a new password and end all refresh tokens. The code verifies the email."""
    _check_password(password)
    user = _take_code(db, email, CODE_RESET, code)
    if user is None:
        raise AuthError(_(WRONG_CODE))
    user.password_hash = _hasher.hash(password)
    user.email_verified_at = user.email_verified_at or utcnow()
    db.commit()
    _revoke_all_refresh_tokens(db, user.id)
    return user


def enabled_providers() -> list[str]:
    return [name for name in OAUTH_PROVIDERS if oauth.create_client(name) is not None]


def provider_callback_url(provider: str) -> str:
    return f"{settings.auth_public_url.rstrip('/')}/auth/oauth/{provider}/callback"


def new_oauth_state(provider: str) -> tuple[str, str]:
    """Return the state to send to the provider, and a signed cookie that holds it."""
    state = secrets.token_urlsafe(32)
    lifetime = timedelta(minutes=OAUTH_STATE_MINUTES)
    return state, _jwt({"state": state, "provider": provider}, "oauth_state", lifetime)


def oauth_state_matches(cookie: str | None, provider: str, state: str) -> bool:
    if cookie is None:
        return False
    claims = _read_jwt(cookie, "oauth_state")
    return (
        claims is not None
        and claims["provider"] == provider
        # compare_digest needs bytes: a query value may contain non-ASCII characters.
        and hmac.compare_digest(claims["state"].encode(), state.encode())
    )


async def provider_login_url(provider: str, state: str) -> str:
    client = oauth.create_client(provider)
    result = await client.create_authorization_url(
        provider_callback_url(provider), state=state
    )
    return str(result["url"])


async def fetch_provider_profile(provider: str, code: str) -> ProviderProfile:
    client = oauth.create_client(provider)
    token = await client.fetch_access_token(provider_callback_url(provider), code=code)
    if provider == "github":
        return await _github_profile(client, token)
    return await _google_profile(client, token)


async def _github_profile(client: Any, token: dict[str, Any]) -> ProviderProfile:
    user: dict[str, Any] = (await client.get("user", token=token)).json()
    emails: list[dict[str, Any]] = (await client.get("user/emails", token=token)).json()
    chosen = next((e for e in emails if e["verified"] and e["primary"]), None) or next(
        (e for e in emails if e["verified"]), None
    )
    return ProviderProfile(
        provider="github",
        provider_user_id=str(user["id"]),
        email=chosen["email"] if chosen else None,
        email_verified=chosen is not None,
        name=user.get("name") or user["login"],
    )


async def _google_profile(client: Any, token: dict[str, Any]) -> ProviderProfile:
    info: dict[str, Any] = await client.userinfo(token=token)
    return ProviderProfile(
        provider="google",
        provider_user_id=str(info["sub"]),
        email=info.get("email"),
        email_verified=info.get("email_verified") is True,
        name=info.get("name"),
    )


def telegram_enabled() -> bool:
    return (
        settings.telegram_bot_token is not None
        and settings.telegram_bot_username is not None
    )


def telegram_callback_url() -> str:
    return f"{settings.auth_public_url.rstrip('/')}/auth/telegram/callback"


def telegram_profile(params: dict[str, str]) -> ProviderProfile:
    """Check a Login Widget redirect and return the profile it signs.

    Telegram signs each field with a key derived from the bot token.
    No call to Telegram is needed.
    """
    if settings.telegram_bot_token is None:
        raise AuthError(_("Telegram sign in is not set up."))
    fields = {key: value for key, value in params.items() if key != "hash"}
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hashlib.sha256(settings.telegram_bot_token.encode()).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), params.get("hash", "").encode()):
        raise AuthError(_("Telegram did not verify this sign in. Try again."))
    if utcnow().timestamp() - int(fields["auth_date"]) > TELEGRAM_MAX_AGE_SECONDS:
        raise AuthError(_("This Telegram sign in has expired. Try again."))
    name = " ".join(
        part for part in (fields.get("first_name"), fields.get("last_name")) if part
    )
    return ProviderProfile(
        provider=TELEGRAM,
        provider_user_id=fields["id"],
        email=None,
        email_verified=False,
        name=name or fields.get("username"),
    )


def _user_for_profile(db: Session, profile: ProviderProfile) -> User:
    if profile.provider == TELEGRAM:
        # Telegram shares no email, so a Telegram login never joins an existing account.
        user = User(email=None, password_hash=None, name=_clean_name(profile.name))
        db.add(user)
        db.flush()
        return user
    if profile.email is None:
        raise AuthError(
            _(
                "{provider} did not share an email address.",
                provider=profile.provider.title(),
            )
        )
    # Only a verified email may create or join an account. An unverified one would let
    # someone create an account in another person's name, and that person's own
    # verified login would then be linked into it.
    if not profile.email_verified:
        raise AuthError(
            _(
                "{provider} has not verified this email.",
                provider=profile.provider.title(),
            )
        )
    existing = get_user_by_email(db, profile.email)
    if existing is not None:
        # An unverified account may hold a password its owner never set. Keep it closed.
        if existing.email_verified_at is None:
            raise AuthError(_(UNVERIFIED_EXISTS))
        return existing
    user = User(
        email=normalize_email(profile.email),
        password_hash=None,
        name=_clean_name(profile.name),
        email_verified_at=utcnow(),
    )
    db.add(user)
    db.flush()
    return user


def link_oauth_identity(db: Session, profile: ProviderProfile) -> User:
    """Return the user for a provider login, linking or creating accounts as needed."""
    user = db.scalar(
        select(User)
        .join(OAuthAccount, OAuthAccount.user_id == User.id)
        .where(
            OAuthAccount.provider == profile.provider,
            OAuthAccount.provider_user_id == profile.provider_user_id,
        )
    )
    if user is None:
        user = _user_for_profile(db, profile)
        db.add(
            OAuthAccount(
                user_id=user.id,
                provider=profile.provider,
                provider_user_id=profile.provider_user_id,
            )
        )
    if not user.is_active:
        raise AuthError(_("This account is disabled."))
    _commit(db)
    return user
