TAILWIND_VERSION := v4.3.5
TAILWIND_OS := $(shell uname -s | sed 's/Linux/linux/; s/Darwin/macos/')
TAILWIND_ARCH := $(shell uname -m | sed 's/x86_64/x64/; s/aarch64/arm64/')

.PHONY: dev db-up db-down migrate css lint test check

dev: .env css db-up
	uv run uvicorn app.main:app --reload

db-up: .env
	docker compose -f compose.dev.yml up -d db

db-down:
	docker compose -f compose.dev.yml down

migrate: .env
	uv run alembic upgrade head

bin/tailwindcss:
	mkdir -p bin
	curl -sSLf -o $@ https://github.com/tailwindlabs/tailwindcss/releases/download/$(TAILWIND_VERSION)/tailwindcss-$(TAILWIND_OS)-$(TAILWIND_ARCH)
	chmod +x $@

css: bin/tailwindcss
	bin/tailwindcss -i app/styles/input.css -o app/static/app.css --minify

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

test:
	uv run pytest

check: lint test

.env:
	@echo ".env is missing. Run: cp .env.example .env" && exit 1
