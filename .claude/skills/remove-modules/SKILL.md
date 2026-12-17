---
name: remove-modules
description: Remove the modules a project does not need. Use after copier copy, or when the user asks to drop a module. Finds each module's footprint by its module:<name> tags, deletes it, and checks the project still passes make check.
---

# Remove modules

A project generated from this template contains every module in `app/modules/`. This skill removes the ones the project does not use. A module's footprint is its folder plus every line tagged `module:<name>` (see the Modules section of AGENTS.md).

## 1. Find the modules

List `app/modules/`, leaving out `registry.py`, `__init__.py`, and `__pycache__`. If nothing is left, say so and stop.

## 2. Decide what to keep

If the user has not said which modules to keep, ask. Do not guess.

For each kept module, read the `Requires:` line in its `MODULE.md`. If a kept module requires a module you would remove, stop and ask.

## 3. Check each module to remove

For module `<name>`, run:

```sh
grep -rn "module:<name>" . --exclude-dir=.venv --exclude-dir=.git
grep -rn "app.modules.<name>" . --exclude-dir=.venv --exclude-dir=.git
```

- Every hit from the first command is part of the footprint. Note the file and the line.
- A hit from the second command that has no `module:<name>` tag is an untagged dependency. Do not delete it. Report it to the user.
- Migrations: look for revision files whose first line is `# module:<name>`. If any exist, check the database. If `.env` exists and `uv run alembic current` reaches the database and shows one of those revisions, stop and ask the user. Applied tables need a downgrade migration, which is their decision. If the database is unreachable, ask before going on, because the tables may exist on the VPS.

## 4. Remove

For each module to remove:

1. **Shared files.** Delete every tagged line. In `.env.example`, a tag sits on the line above the variable, so delete both lines. If a tagged block spans several lines, delete all of its lines together.
2. **Migrations.** Delete the tagged revision file. If another revision's `down_revision` points at it, set that to the deleted revision's own `down_revision`.
3. **Dependencies.** Tagged lines in `pyproject.toml` are removed in step 1. Then run `uv lock`.
4. **Folder.** Run `ls -la app/modules/<name>` first and confirm it is the module. Then delete it with `rm -r`.

Only after all modules are removed, open each edited file once and check it reads correctly. Check that `pyproject.toml` and `docker-compose.yml` still parse.

## 5. Verify

Run these and fix anything that fails:

```sh
grep -rn "module:<name>" . --exclude-dir=.venv --exclude-dir=.git   # for each removed module: no output
uv sync
uv run alembic heads                                               # one head
make check
```

If `make check` fails only on formatting, run `uv run ruff format .` and check again. Fix any other failure by hand.

If Docker is available, also run `POSTGRES_PASSWORD=x APP_HOST=x docker compose config --quiet`.

## 6. Report

Tell the user:

- which modules were removed and which were kept;
- which files changed;
- the result of `make check`, with the output if it failed;
- any env variables the module used on the VPS (`env/<name>.env`, which is not in the repo) that they should delete there.

Do not commit. Leave the changes for the user to review.
