# Backend

Django control plane: REST and Socket.IO API, agent harness, plugins, credentials
and runner orchestration. Setup, processes and operation: [root README](../README.md).

## Layout

- `apps/accounts`, `apps/organizations`: users, JWT/API-key auth, password resets,
  memberships and invitations; `common/mail.py` sends the optional email.
- `apps/credentials`: Fernet-encrypted secrets; `oauth/` runs MCP OAuth server-side.
- `apps/plugins`: skills, MCP servers and credential requirements per workspace.
- `apps/harness`: providers, tools, permissions, engines and the agentic loop.
- `apps/runners`: runners, workspaces, images, processes, desktop and Git RPCs.
- `apps/mcp_app`: the built-in MCP server, an adapter over the same services.
- `apps/scheduled_tasks`, `apps/notifications`, `apps/licensing`,
  `apps/mobile_apps`, `apps/workspace_files`: feature apps on top of the above.
- `apps/instance`: the installation itself, with the hint at a newer release.
- `common/`: app-neutral helpers (errors, egress pinning, realtime transport).

Plugins are core capabilities (on unless an organization opts out), catalog
integrations or the users' own. Catalog integrations come from the MCP Registry and
from Git repositories: `CATALOG` in `apps/plugins/services/catalog.py` pins each
server's version and adds only what the registry does not know (a vendor's hosted
server the registry does not list is described there with `in_registry=False`), and
`apps/plugins/services/catalog_skills.py` pins skill folders by repository, commit
and path (permissive licenses only). `manage.py sync_mcp_catalog` writes
`apps/plugins/bundled/catalog.lock.json`, the icons and the vendored skill folders in
`apps/plugins/bundled/skills/` (review the diff like code); `--check` verifies them
offline, as the tests do. Every `migrate` seeds them. Plugin setup scripts run in
workspaces from the execution worker (`apps/harness/plugin_setup.py`).

Each app keeps `api` (routing, validation) → services → repositories (ORM only);
the import-linter contracts (`pyproject.toml`) and `tests/project/test_boundaries.py`
enforce the layering and security boundaries.

## Tests

Tests live in `tests/`, mirroring the source tree:
`tests/<path>/test_<module>[_<aspect>].py` tests `<path>/<module>.py`
(`tests/apps/<app>/...`, `tests/common/`, `tests/config/`). Tests of the whole
backend (boundaries, contract drift and parity) live in `tests/project/`.

Every warning fails its test, tests never connect to the Redis of `REDIS_URL`,
and pytest-randomly runs them in a random order: the header shows the seed,
`-p randomly --randomly-seed=<seed>` repeats an order. Branch coverage has a
floor per app and per harness/runners package (`../scripts/repo_rules/coverage/backend.json`):

```bash
.venv/bin/pytest -p xdist -n 2 -p no:cacheprovider
.venv/bin/pytest -p xdist -n 2 --cov --cov-report=json  # then, in ../scripts:
python3 -m repo_rules.coverage_floors backend ../backend/coverage.json
PYTHONPATH=../scripts .venv/bin/python -m repo_rules.mutmut_launcher run && (cd ../scripts && python3 -m repo_rules.mutation_floors backend ../backend --mutants-dir mutants/backend)
.venv/bin/ruff check .
.venv/bin/pyright --pythonpath .venv/bin/python
```

The REST contract `../contracts/openapi.json` is generated from the Ninja API and
checked by `tests/config/test_openapi.py`; after changing an endpoint or schema run
`.venv/bin/python manage.py export_openapi`, then `npm run generate:openapi` at the
repository root for the client types.

The tests run on the PostgreSQL server of the development database, or the one `DB_*`
in the environment name; the role needs `CREATEDB`. Every test process creates a
database `test_<DB_NAME>_..._<pid>` and drops it at the end (a killed run leaves its
own behind).
Codex engine tests against the pinned runtime (Linux, from the repository root)
skip without its artifacts:

```bash
python3 scripts/fetch-codex-test-runtime.py
(cd backend && .venv/bin/pytest -q tests/apps/harness/engines/codex)
```
