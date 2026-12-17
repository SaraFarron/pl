# Service template

A copier template for small FastAPI services: server-rendered HTML (Jinja2, htmx, Alpine.js), PostgreSQL, Alembic migrations, and a Docker Compose file that deploys to the VPS described in [SaraFarron/entrypoint](https://github.com/SaraFarron/entrypoint).

The project is built to be driven by AI coding agents. Start with [AGENTS.md](AGENTS.md).

## Create a project

Install [copier](https://copier.readthedocs.io/) (`pipx install copier`), then run:

```sh
copier copy <path or URL of this repo> ../my-service
```

Copier asks one question, `project_name`: lowercase letters, digits and hyphens. It becomes the compose project name and the subdomain.

## Run locally

You need [uv](https://docs.astral.sh/uv/) and Docker.

```sh
cp .env.example .env   # set POSTGRES_PASSWORD, and the same password in DATABASE_URL
make check             # lint and tests, no database needed
make dev               # dev database, then the app at http://localhost:8000
```

## Deploy

Deployment is handled by [SaraFarron/entrypoint](https://github.com/SaraFarron/entrypoint). Add this project's repo URL to its `apps.txt`, and the VPS builds and runs it. See that repo's README for details.
