from fastapi import APIRouter

from app.modules.auth.router import router as auth_router  # module:auth
from app.modules.finance.router import router as finance_router  # module:finance

# Routers of the modules in use. Each module adds an import and an entry here,
# both tagged `# module:<name>`. The remove-modules skill deletes tagged lines.
ROUTERS: list[APIRouter] = []
ROUTERS.append(auth_router)  # module:auth
ROUTERS.append(finance_router)  # module:finance
