# AGENTS.md

Read this file first. CLAUDE.md imports it.

## What this repo is

A bare FastAPI service with server-rendered HTML (Jinja2, htmx, Alpine.js), PostgreSQL, Alembic migrations, and a Docker Compose deploy to the VPS. A human adds features one module at a time, and agents work inside that structure.

Non-goals for the bare template: no auth, admin, analytics, payments, or OAuth. Do not add a reverse proxy, Caddy, Traefik, or TLS config. The VPS provides them.

Project name: the `project_name` answer in `.copier-answers.yml`.

## Commands

- `make check`: lint and tests. Run it before you finish any change.
- `make lint`: ruff check, ruff format --check, and mypy (strict, `app/`).
- `make test`: pytest. Needs no database.
- `make dev`: dev database, CSS build, and uvicorn with reload at http://localhost:8000. Needs `.env` and Docker.
- `make db-up`, `make db-down`: start or stop the dev database on 127.0.0.1:5432. `db-down` keeps the data.
- `make migrate`: `alembic upgrade head` using `DATABASE_URL`.
- `make css`: download the Tailwind CLI into `bin/` (once), then build `app/static/app.css`. Run it again after you add Tailwind classes.

First time: `cp .env.example .env`. Set `POSTGRES_PASSWORD` and use the same password in `DATABASE_URL`.

## Layout

- `app/main.py`: creates the app, mounts `/static`, and includes the routers.
- `app/core/config.py`: `Settings` (pydantic-settings). New settings are fields here.
- `app/core/db.py`: `engine`, `SessionLocal`, `Base` (DeclarativeBase), and `get_db`.
- `app/core/templates.py`: the shared `templates` object. It adds `_()`, `ngettext()`, `languages`, and `current_language()` as Jinja globals, and the `month` filter.
- `app/core/i18n.py`: languages, the message catalogs, and the per-request language (a ContextVar set by the middleware in `app/main.py`).
- `app/locales/<lang>.json`: core translations. Each module adds `app/modules/<name>/locales/<lang>.json`.
- `app/routes/`: core routes, one module each: `health.py`, `partials.py`, `locale.py` (`/lang/<code>` sets the language cookie).
- `app/modules/registry.py`: `ROUTERS`, the list of module routers.
- `app/templates/`: `base.html`, pages, and `partials/` (htmx fragments).
- `app/styles/input.css`: Tailwind entry point, with the daisyUI plugin and its themes. `app/static/app.css` is generated and gitignored.
- `app/styles/vendor/daisyui.mjs`: pinned daisyUI plugin (see Versions).
- `app/static/vendor/`: pinned htmx, Alpine.js, and Chart.js (see Versions).
- `app/static/page-cache.js`: in-memory cache of boosted pages and hover prefetch for `data-prefetch` links (see Decisions 26).
- `migrations/`: Alembic. New revisions go in `migrations/versions/`.
- `tests/`: pytest with FastAPI `TestClient`.
- `scripts/entrypoint.sh`: container start (migrate, then serve).

Where code goes:

- A page: a route in a module's `router.py` (or in `app/routes/`) and a template beside it.
- An htmx fragment: a route in `app/routes/partials.py` and `app/templates/partials/<name>.html`.
- A table: a model that inherits `Base`, in the module's `models.py`. Import that module in `migrations/env.py` so autogenerate sees it. Then run `uv run alembic revision --autogenerate -m "..."` and `make migrate`.
- A setting: a field on `Settings`, with its value in `.env` (local) or `env/<name>.env` (VPS).

## Patterns

Route, from `app/routes/partials.py`:

```python
@router.get("/partials/time", response_class=HTMLResponse)
def time_partial(request: Request) -> HTMLResponse:
    now = datetime.now(UTC).strftime("%H:%M:%S UTC")
    return templates.TemplateResponse(request, "partials/time.html", {"now": now})
```

Trigger, from any page template: a button with `hx-get="/partials/time" hx-target="#time"`, and a `<div id="time">` that receives the swap.

Test, from `tests/test_pages.py`:

```python
def test_time_partial_is_a_fragment() -> None:
    response = client.get("/partials/time")
    assert response.status_code == 200
    assert "<html" not in response.text
```

## Modules

A module is an optional feature that a project keeps or removes. It lives in `app/modules/<name>/` with `router.py`, `models.py`, `templates/<name>/`, `tests/`, and a `MODULE.md` of 5 to 10 lines. `MODULE.md` has a `Requires:` line that names other modules, or `none`.

Module code stays in its folder. Outside it, a module touches shared files only through lines tagged `module:<name>`, so `grep -rn "module:<name>"` finds the whole footprint:

- Python and TOML: a trailing `# module:<name>` comment.
- YAML, HTML, and Jinja: a trailing comment in the file's syntax (`<!-- module:<name> -->`, `{# module:<name> #}`).
- `.env.example`: a `# module:<name>` line directly above the variable.
- Migrations: a `# module:<name>` line at the top of the revision file.

To wire a module in, add its router import and entry to `app/modules/registry.py`, both tagged. Name its templates with the module as a prefix (`blog/list.html`). Its tests run with `make test`.

To remove modules a project does not need, run the `remove-modules` skill (`.claude/skills/remove-modules/SKILL.md`). Do not create module folders until the human asks for a module.

## Deployment contract

The separate entrypoint repo (https://github.com/SaraFarron/entrypoint) runs Caddy on the VPS. For each project, the VPS clones this repo and runs this from the repo root, with `APP_HOST=<name>.<DOMAIN>` and `env/<name>.env` linked as `.env`:

    docker compose -p <name> up -d --build --remove-orphans

Here `<name>` is the project name (see above).

- `docker-compose.yml` is the deploy file. Do not add `compose.override.yml`: Compose loads it on the VPS automatically. Dev-only config goes in `compose.dev.yml`, which is used only with `-f`.
- `web` listens on port 8000, has the `caddy` and `caddy.reverse_proxy` labels, and joins the external `proxy` network.
- `db` (PostgreSQL 17) has no `ports:`. It is on the `internal` network only, with a named volume and a healthcheck. `web` waits for it.
- Secrets come only from `.env`. Required variables use `${VAR:?message}`, so a missing one fails the deploy.
- Migrations run at container start: `scripts/entrypoint.sh` runs `alembic upgrade head`, then uvicorn. A failed migration stops the container.
- Each service has a `mem_limit`.

## Versions

- Python 3.13 (`.python-version`), uv 0.11.30 (Dockerfile `UV_VERSION`), PostgreSQL 17 (`postgres:17-alpine`).
- htmx 2.0.11: `htmx.org` on npm, file `dist/htmx.min.js`.
- Alpine.js 3.17.6: `alpinejs` on npm, file `dist/cdn.min.js`, saved as `alpine.min.js`.
- Chart.js 4.5.1 (finance module): `chart.js` on npm, file `dist/chart.umd.min.js`, saved as `chart.umd.min.js`.
- Tailwind CSS v4.3.5, standalone CLI. Pinned in both `Makefile` (`TAILWIND_VERSION`) and `Dockerfile` (`TAILWIND_VERSION`). Change both together.
- daisyUI 5.8.3, standalone `daisyui.mjs` in `app/styles/vendor/`, loaded by `@plugin` in `input.css`.

To update htmx or Alpine.js, replace the file in `app/static/vendor/` and update this list. To update daisyUI, replace `app/styles/vendor/daisyui.mjs` from the GitHub release and update this list.

## Decisions

Choices made where the template spec was silent:

1. `project_name` is not rendered into any file. Copier records it in `.copier-answers.yml` and the post-copy message uses it. Rendering it into `pyproject.toml` would break `uv sync` in the template repo, because copier only renders files ending in `.jinja`, and a `{{ project_name }}` placeholder is not a valid package name.
2. Dev database: `compose.dev.yml` takes `POSTGRES_PASSWORD` from `.env`. The Makefile does not set `DATABASE_URL`, so `.env` is the single source. Settings reads `.env` through pydantic-settings.
3. `database_url` has no default. `tests/conftest.py` sets a local default so `make test` runs without `.env`.
4. Python is pinned to 3.13 with `.python-version` and `requires-python = "==3.13.*"`.
5. Ruff rules E, F, I, B, UP, default line length. Migration revisions ignore F401, because Alembic's template imports `op` and `sa` even when unused.
6. mypy strict on `app/`, with the pydantic plugin (needed for `Settings()`). Tests are not type-checked.
7. Tests use starlette `TestClient`, which needs `httpx2` (starlette 1.x no longer accepts `httpx`).
8. The Tailwind input is `app/styles/input.css`, which is not in the layout. The output is minified in every mode. `make css` picks the binary for the local OS and architecture. The Dockerfile uses linux-x64 only, which is the VPS architecture.
9. `make dev` depends on `.env`, `css`, and `db-up`. `make css` downloads the binary only when `bin/tailwindcss` is missing.
10. `db-down` does not pass `-v`, so dev data survives.
11. `mem_limit: 512m` on both `web` and `db`. The `internal` network is a plain bridge, as in the reference shape.
12. Dockerfile: four stages. `css` builds the CSS, `uv` is the pinned uv image, `deps` runs `uv sync --frozen --no-dev`, and the final stage is the runtime. The runtime user is `app` (uid 10001). Versions are build args. The entrypoint path is relative, as specified.
13. `.dockerignore` excludes `.env*`, tests, `bin/`, caches, and the generated CSS, which the css stage rebuilds.
14. The entrypoint runs uvicorn without `--proxy-headers` or `--forwarded-allow-ips`, as specified. Uvicorn trusts forwarded headers only from 127.0.0.1 by default. Add the flags if redirects or generated URLs need the public scheme.
15. Alembic: generated by `alembic init`, with `alembic.ini` trimmed to the working settings. `env.py` takes the URL from settings and uses `Base.metadata`. The revision template uses `Sequence` and `X | None` hints. Baseline revision `a9d277ef59b0` is empty.
16. Core routes are included directly in `main.py`. Only module routers go through the registry.
17. The home page `/` is the finance dashboard, owned by the finance module. The template's htmx demo page went with it. Alpine.js drives the finance add form's category hints.
18. `hx-boost` is on `<body>`. Alpine initializes components in swapped content through its MutationObserver.
19. `app/core/` and `app/routes/` have no `__init__.py`, as in the layout. They are namespace packages under `app`.
20. `copier.yml` replaces copier's default `_exclude`, so the defaults are repeated there. Local artifacts (`.venv`, `bin`, caches, `.env`, generated CSS) are excluded from generated projects.
21. `README.md` is shared by the template and generated projects. It is plain Markdown, so GitHub renders it in the template repo.
22. `.copier-answers.yml.jinja` is a file outside the layout. Copier writes the answers file only when the template ships it, and `copier update` needs that file.
23. Localization: English is the message key, so `_("Save")` shows English when no translation exists. Russian is the only extra language (`LANGUAGES` in `app/core/i18n.py`). The language is the `lang` cookie if set, else the first supported language in `Accept-Language`, and the header toggle sets the cookie. `/api/` responses stay English. A new message needs a `ru.json` entry; `tests/test_i18n.py` fails when one is missing. Plural entries are lists of forms (one, few, many) under the singular key.
24. Theme: a button in the header switches light and dark, saved in `localStorage` under `theme`. The inline script in `base.html` sets `data-theme` before first paint, so the OS setting applies until the user chooses.
23. daisyUI is the component and theme layer. The themes are generic built-ins, `light` (default) and `dark` (`prefers-color-scheme`), so no brand's look is copied. Switch themes in the `@plugin` block of `app/styles/input.css`. Use daisyUI classes (`btn`, `card`) and theme colors (`bg-base-100`, `text-base-content`), not hard-coded palette colors, so a theme change restyles the whole app.
24. The finance module charts use Chart.js 4.5.1 (about 200 KB minified), vendored so the app runs offline. Plotly.js is several MB. The finance tests replace the rate APIs with a fake, so `make test` makes no network calls.
25. Finance rates: the ECB via Frankfurter (`settings.finance_fx_url`) for all pairs without RUB. RUB pairs use the Bank of Russia daily XML (`fx.CBR_URL`), with the same CBR table on both legs. The ECB has no RUB. CBR lacks ILS, ISK, MXN, MYR, and PHP, so RUB pairs with those bridge through EUR. Rates are not cached across restarts.
26. Page cache (`app/static/page-cache.js`): boosted GET responses are kept as HTML text in the tab's memory for 60 seconds, at most 20 pages. Any non-GET htmx request empties the cache, and so does a reload, so sign-out and sign-in start clean. Transaction pages more than 3 away from the current page are dropped. `data-prefetch` links are fetched after 100 ms of hover. Nothing is stored in `localStorage` or the HTTP cache, so finance pages never sit on disk. Only htmx's public API is used (`htmx.swap`, `htmx.config`, and the `htmx:*` events). Pages are not cached on the first full load, only after an htmx navigation.
