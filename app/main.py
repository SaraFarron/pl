from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from app.core.config import APP_DIR
from app.core.i18n import COOKIE, DEFAULT_LANGUAGE, current_language, resolve_language
from app.modules.registry import ROUTERS
from app.routes import health, locale, partials

app = FastAPI()
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")


@app.middleware("http")
async def set_language(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    # The JSON API stays in English. Pages follow the cookie, then the browser.
    if request.url.path.startswith("/api/"):
        language = DEFAULT_LANGUAGE
    else:
        language = resolve_language(
            request.cookies.get(COOKIE), request.headers.get("accept-language", "")
        )
    token = current_language.set(language)
    try:
        return await call_next(request)
    finally:
        current_language.reset(token)


app.include_router(health.router)
app.include_router(partials.router)
app.include_router(locale.router)
for router in ROUTERS:
    app.include_router(router)
