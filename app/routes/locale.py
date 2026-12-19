from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import RedirectResponse

from app.core.i18n import COOKIE, LANGUAGES

router = APIRouter()

ONE_YEAR = 60 * 60 * 24 * 365


@router.get("/lang/{code}")
def set_language(
    code: str, next_path: Annotated[str, Query(alias="next")] = "/"
) -> RedirectResponse:
    # Only a path on this site: starts with one "/", and no control characters.
    safe = (
        next_path.startswith("/")
        and not next_path.startswith("//")
        and next_path.isprintable()
    )
    response = RedirectResponse(next_path if safe else "/", status_code=303)
    if code in LANGUAGES:
        response.set_cookie(COOKIE, code, max_age=ONE_YEAR, samesite="lax")
    return response
