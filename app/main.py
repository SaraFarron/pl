from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.core.config import APP_DIR
from app.modules.registry import ROUTERS
from app.routes import health, partials

app = FastAPI()
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
app.include_router(health.router)
app.include_router(partials.router)
for router in ROUTERS:
    app.include_router(router)
