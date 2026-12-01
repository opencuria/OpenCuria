# Backend

Django control plane: REST and Socket.IO API, agent harness, plugins, credentials
and runner orchestration. Setup, processes and operation: [root README](../README.md).

## Layout

- `apps/accounts`, `apps/organizations`: users, JWT/API-key auth, memberships.
- `apps/credentials`: Fernet-encrypted secrets; `oauth/` runs MCP OAuth server-side.
- `apps/plugins`: skills, MCP servers and credential requirements per workspace.
- `apps/harness`: providers, tools, permissions, engines and the agentic loop.
- `apps/runners`: runners, workspaces, images, processes, desktop and Git RPCs.
- `apps/mcp_app`: the built-in MCP server, an adapter over the same services.
- `apps/scheduled_tasks`, `apps/notifications`, `apps/licensing`,
  `apps/mobile_apps`, `apps/workspace_files`: feature apps on top of the above.
- `common/`: app-neutral helpers (errors, egress pinning, realtime transport).

Each app keeps `api` (routing, validation) → services → repositories (ORM only);
`common/tests/test_boundaries.py` enforces the layering and security boundaries.

## Tests

```bash
.venv/bin/pytest -q -p no:cacheprovider
.venv/bin/ruff check .
.venv/bin/pyright --pythonpath .venv/bin/python
```

PostgreSQL-only concurrency tests skip on SQLite. Codex engine tests against the
pinned runtime (Linux, from the repository root) skip without its artifacts:

```bash
python3 scripts/fetch-codex-test-runtime.py
(cd backend && .venv/bin/pytest -q apps/harness/tests/engines/codex)
```
