from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.templates import templates

router = APIRouter()


@router.get("/partials/time", response_class=HTMLResponse)
def time_partial(request: Request) -> HTMLResponse:
    now = datetime.now(UTC).strftime("%H:%M:%S UTC")
    return templates.TemplateResponse(request, "partials/time.html", {"now": now})
