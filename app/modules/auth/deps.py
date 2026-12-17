from typing import Annotated

from fastapi import Cookie, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.auth import service
from app.modules.auth.models import User

SESSION_COOKIE = "session"
OAUTH_STATE_COOKIE = "oauth_state"

bearer = HTTPBearer(auto_error=False)

DbSession = Annotated[Session, Depends(get_db)]


def get_current_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> User | None:
    # A bearer header wins. If it is present but bad, the cookie is not tried.
    if credentials is not None:
        return service.user_from_access_token(db, credentials.credentials)
    if session_token is not None:
        return service.user_from_session_token(db, session_token)
    return None


CurrentUser = Annotated[User | None, Depends(get_current_user)]


def require_user(user: CurrentUser) -> User:
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Not authenticated.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


RequiredUser = Annotated[User, Depends(require_user)]
