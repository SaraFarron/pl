from fastapi.templating import Jinja2Templates

from app.core.config import APP_DIR

# Module templates are found by glob, so deleting a module folder removes them too.
# Prefix module template names with the module (blog/list.html) to avoid clashes.
templates = Jinja2Templates(
    directory=[APP_DIR / "templates", *sorted(APP_DIR.glob("modules/*/templates"))],
)
