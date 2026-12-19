from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.modules.auth import service
from app.modules.auth.models import OAuthAccount, RefreshToken, User, utcnow


def make_user(
    db: Session, email: str = "ada@example.com", password: str | None = "hunter22"
) -> User:
    if password is None:
        user = User(email=email, password_hash=None, email_verified_at=utcnow())
        db.add(user)
        db.commit()
        return user
    user = service.sign_up(db, email, password, name="Ada")
    user.email_verified_at = utcnow()
    db.commit()
    return user


def profile(
    email: str | None = "ada@example.com",
    verified: bool = True,
    provider: str = "github",
    provider_user_id: str = "42",
) -> service.ProviderProfile:
    return service.ProviderProfile(
        provider=provider,
        provider_user_id=provider_user_id,
        email=email,
        email_verified=verified,
        name="Ada",
    )


def test_sign_up_stores_lowercased_email(db: Session) -> None:
    user = service.sign_up(db, "  Ada@Example.COM ", "hunter22", None)

    assert user.email == "ada@example.com"
    assert user.password_hash is not None
    assert user.password_hash != "hunter22"


def test_sign_up_rejects_a_duplicate_email(db: Session) -> None:
    make_user(db, "ada@example.com")

    with pytest.raises(service.EmailTakenError):
        service.sign_up(db, "ADA@example.com", "another-pass", None)


def test_sign_up_rejects_a_bad_email_and_a_short_password(db: Session) -> None:
    with pytest.raises(service.AuthError, match="valid email"):
        service.sign_up(db, "not-an-email", "hunter22", None)
    with pytest.raises(service.AuthError, match="Password must be 8"):
        service.sign_up(db, "ada@example.com", "short", None)


def test_authenticate_accepts_the_right_password(db: Session) -> None:
    user = make_user(db)

    assert service.authenticate(db, "ADA@example.com", "hunter22") == user


def test_authenticate_rejects_a_wrong_password(db: Session) -> None:
    make_user(db)

    assert service.authenticate(db, "ada@example.com", "wrong-pass") is None


def test_authenticate_rejects_a_user_with_no_password(db: Session) -> None:
    make_user(db, password=None)

    assert service.authenticate(db, "ada@example.com", "hunter22") is None


def test_authenticate_rejects_an_inactive_user(db: Session) -> None:
    user = make_user(db)
    user.is_active = False
    db.commit()

    assert service.authenticate(db, "ada@example.com", "hunter22") is None


def test_access_token_is_not_accepted_as_a_session(db: Session) -> None:
    user = make_user(db)

    assert (
        service.user_from_session_token(db, service.create_access_token(user)) is None
    )
    assert (
        service.user_from_access_token(db, service.create_session_token(user)) is None
    )


def test_expired_access_token_is_rejected(db: Session) -> None:
    user = make_user(db)
    past = datetime.now(UTC) - timedelta(minutes=5)
    expired = jwt.encode(
        {
            "sub": str(user.id),
            "typ": "access",
            "iat": past,
            "exp": past + timedelta(minutes=1),
        },
        settings.auth_jwt_secret,
        algorithm="HS256",
    )

    assert service.user_from_access_token(db, expired) is None


def test_refresh_rotation_stores_only_a_hash_and_retires_the_old_token(
    db: Session,
) -> None:
    user = make_user(db)
    _, refresh = service.issue_token_pair(db, user)

    stored = db.query(RefreshToken).one()
    assert stored.token_hash != refresh
    assert len(stored.token_hash) == 64

    assert service.rotate_refresh_token(db, refresh) is not None
    assert service.rotate_refresh_token(db, refresh) is None


def test_replaying_a_rotated_token_revokes_every_refresh_token(db: Session) -> None:
    user = make_user(db)
    _, first = service.issue_token_pair(db, user)
    _, second = service.issue_token_pair(db, user)
    rotated = service.rotate_refresh_token(db, first)
    assert rotated is not None

    # A replayed, already-used token revokes the newest token as well.
    assert service.rotate_refresh_token(db, first) is None
    assert service.rotate_refresh_token(db, second) is None
    assert service.rotate_refresh_token(db, rotated[1]) is None


def test_revoke_refresh_token_blocks_rotation(db: Session) -> None:
    user = make_user(db)
    _, refresh = service.issue_token_pair(db, user)

    service.revoke_refresh_token(db, refresh)

    assert service.rotate_refresh_token(db, refresh) is None


def test_oauth_state_must_match_the_provider_and_the_state(db: Session) -> None:
    state, cookie = service.new_oauth_state("github")

    assert service.oauth_state_matches(cookie, "github", state)
    assert not service.oauth_state_matches(cookie, "google", state)
    assert not service.oauth_state_matches(cookie, "github", "other")
    assert not service.oauth_state_matches(cookie, "github", "não-ascii")
    assert not service.oauth_state_matches(None, "github", state)
    assert not service.oauth_state_matches("garbage", "github", state)


def test_verified_email_links_to_an_existing_user(db: Session) -> None:
    existing = make_user(db)

    user = service.link_oauth_identity(db, profile(verified=True))

    assert user.id == existing.id
    assert db.query(OAuthAccount).one().user_id == existing.id


def test_unverified_email_is_refused_when_a_user_has_it(db: Session) -> None:
    make_user(db)

    with pytest.raises(service.AuthError, match="not verified"):
        service.link_oauth_identity(db, profile(verified=False))
    assert db.query(OAuthAccount).count() == 0


def test_new_user_is_created_when_no_email_matches(db: Session) -> None:
    user = service.link_oauth_identity(db, profile(email="new@example.com"))

    assert user.email == "new@example.com"
    assert user.password_hash is None
    assert db.query(OAuthAccount).one().provider_user_id == "42"


def test_unverified_email_never_creates_a_user(db: Session) -> None:
    with pytest.raises(service.AuthError, match="not verified"):
        service.link_oauth_identity(
            db, profile(email="new@example.com", verified=False)
        )
    assert db.query(User).count() == 0
    assert db.query(OAuthAccount).count() == 0


def test_same_provider_identity_returns_the_same_user(db: Session) -> None:
    first = service.link_oauth_identity(db, profile(email="new@example.com"))
    second = service.link_oauth_identity(db, profile(email="new@example.com"))

    assert first.id == second.id
    assert db.query(User).count() == 1
    assert db.query(OAuthAccount).count() == 1


def test_provider_without_an_email_is_refused(db: Session) -> None:
    with pytest.raises(service.AuthError, match="did not share an email"):
        service.link_oauth_identity(db, profile(email=None, verified=False))


def test_unverified_account_is_not_linked_by_a_provider(db: Session) -> None:
    # It may hold a password its owner never set, so a provider cannot claim it.
    service.sign_up(db, "ada@example.com", "hunter22", None)

    with pytest.raises(service.AuthError, match="Reset its password"):
        service.link_oauth_identity(db, profile(verified=True))
    assert db.query(OAuthAccount).count() == 0


def test_provider_link_marks_the_email_verified(db: Session) -> None:
    user = service.link_oauth_identity(db, profile(email="new@example.com"))

    assert user.email_verified_at is not None
