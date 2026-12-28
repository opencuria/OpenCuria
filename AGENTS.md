# AGENTS.md

Guide for AI coding agents. Read it in full before changing code. Keep it short.

## Project

OpenCuria provisions, manages and monitors AI coding agents.

- `backend/` (Django, Ninja, Socket.IO on Uvicorn): control plane and agent harness.
  Owns all agent logic: providers, tools, permissions, prompts, agentic loop.
- `runner/` (Python, asyncio): exec daemon for QEMU/KVM workspaces (lifecycle, exec,
  files, terminal, desktop, Git RPC). No agent logic.
- `webapp/` (Vue 3) and `mobile/` (Expo, React Native): clients.
- `push-proxy/` (Python, Starlette): stateless relay to APNs/FCM, the only way
  mobile pushes leave a server. It relays ciphertext only; keep it content-blind.
- `packages/chat-core/`, `packages/client/`: shared chat rules and REST/Socket.IO client.
- `install.sh`, `installer/` (Bash; `sudo opencuria` on a host): installs and updates
  OpenCuria. `scripts/release/`: what CI does to publish a release.

Flow: client → REST + Socket.IO `/frontend` → backend → `harness:*` RPC → runner → workspace.

## Extend, don't duplicate

Follow SOLID, separation of concerns and DRY. Extend existing structures:

- Secrets: `backend/apps/credentials/` (Fernet-encrypted, resolved server-side).
  Never return, log or embed plaintext secrets.
- Integrations: `backend/apps/plugins/` (skills, MCP servers, credential requirements).
- Agent capabilities: `backend/apps/harness/` (`providers/`, `tools/` registry,
  `permissions/`, `agents/`, `prompts/`, `native/`), not one-off endpoints.
- Runtimes: ABCs in `runner/src/runtime/` and `runner/src/interfaces/`.
- MCP server: `backend/apps/mcp_app/`, an adapter over the same services as REST.
  Keep about 30 task-oriented `<resource>_<verb>` tools with precise descriptions;
  extend a tool before adding one.

## Architecture

- Backend: `api` (validation, routing) → `services` (business logic) →
  `repositories` (ORM only), each a module or a package split by responsibility.
  No business logic in API/Socket.IO, no ORM in services.
- Runner and frontends never prompt, decide or own provider/tool/permission logic.
- Webapp: only shadcn-vue components from `webapp/src/components/ui/`; use the shared
  `ModelPicker` and start list detail views with `DetailHeader`.
- Mobile: reuse `@opencuria/chat-core` and `@opencuria/client`; screens in
  `mobile/src/screens/` (never `mobile/src/app/`). Chat snapshots stay immutable.
- Import chat-core modules directly; never re-export them (`clientBoundaries.test.ts`).
- UI: less is more. Few controls, concise copy, one design language; reuse existing
  components and patterns before creating new ones.
- Harness prompts: role, scope and hard constraints only; never repeat tool schemas.
- Roles: members never see settings only org admins may change (no read-only copies,
  no admin hints, no admin-only MCP tools); the backend enforces every admin rule.
  Workspaces are private to their owner unless shared with the organization
  (`common/workspace_sharing.py`; every access check names its level). Image
  usage and shared admin views (storage, deletion, activity) show counts or owner
  labels only. Runners without an organization serve every organization and only
  instance admins (active superusers) manage them, so tenancy never comes from a
  runner: workspaces own their organization, images and builds their line's
  (`apps/runners/repositories/tenancy.py`).

## Code

- English everywhere. Python 3.10+ (runner), 3.11+ (backend), type hints on all
  signatures, docstrings on public APIs, PEP 8 at 88 columns, dataclasses/Pydantic
  over raw dicts.
- Async-first: `asyncio.to_thread()` for blocking calls, never `time.sleep()`.
- `structlog` only, never `print()`; bind `workspace_id`, `task_id` early.
- No dependency without justification. Never bypass todo or permission gates.
- Never commit directly to `main`.

## Releases and compatibility

Every green push to `dev` or `main` is released, and installations update while agents
work, so two versions run side by side. Within a major version (`major` in
`compatibility.toml`) every release works with every other one at these boundaries:
backend and runner, two execution workers (database, Redis messages, handover states),
runner and guest broker, backend and mobile app, push proxy, stored data, runner state,
installer. Open webapp tabs only need to last until they reload.

- **Contracts, tables and state files only grow:** new fields are optional, nothing is
  removed, renamed, narrowed or given another meaning. A runner's registration,
  heartbeat and update and the push proxy's API stay across major versions too.
- **Change a contract:** REST in the Ninja schemas, then `manage.py export_openapi` and
  `npm run generate:openapi`; realtime in `contracts/realtime/`, then
  `backend/.venv/bin/python scripts/contracts/realtime.py`; the push proxy in its models,
  then `python -m push_proxy.contract`; broker and handover in `contracts/` by hand,
  tests hold the code to them.
- **New behavior of a runner** is a capability it reports
  (`runner/src/interfaces/websocket/updates.py`); the backend never looks at the version.
- **Migrations** run while the old version works: a new column is nullable or has a
  `db_default`. A column goes in two steps: the last release before a new major version
  no longer has it in its models, the new one drops it. Never rename or remove a released
  migration, not even with its release: a rollback keeps the schema.
- **An old path stays** only if an installation, an older release of the same major
  version, stored data or an app on a phone needs it. Give it an entry in
  `compatibility.toml` (its head explains the fields; at most 15 may be open) and put its
  id as a marker, such as `LEGACY(runner-directory)`, into a comment at every place that
  serves it and into a test in the same part of the repository. Away from these
  boundaries change code directly, without old paths.
- **It goes** with the major version of its entry: raise `major`, and the check
  lists every place to delete (`python3 -m repo_rules.compatibility --major 2` shows them
  before). What a contract loses with it has to stand in `contract` in the last release
  before that major version.

What CI refuses, and what to do:

- *Contract drift*, "… to break 1.43": keep the old field or message and add a new one
  beside it.
- *Test backend*, `test_migration_rules.py` names the column: make it nullable or give it
  a `db_default`; a removal waits for the next major version.
- *Test with the runner and worker of earlier releases*: a meaning changed. Ask for a
  capability, or keep the old path with an entry.
- *Repository rules*: a marker without entry or test, an entry nothing serves, or one
  that expired.
- *Test updates and failures under load*: `live-update-logs` holds the logs of every
  part; repeat the run with its `--seed`.

## Docs

READMEs cover only setup, operation, orientation and invariants that code cannot
show. No feature specs, changelogs, update notes or implementation narratives;
code and tests document behavior. Keep every Markdown file short and update or
delete outdated text instead of appending. Do not add plan, notes or report files
to the repository.

## Verify

Add or update tests with every behavior change (happy path, auth/permission, one
failure path). Tests mirror the source layout (`scripts/repo_rules`): TypeScript
tests lie next to their module as `<Name>[.<aspect>].test.ts(x)` (packages:
`test/` mirrors `src/`), tests of a whole workspace go to `<workspace>/test/project/`.
Python tests mirror the sources under `<project>/tests/` as
`tests/<path>/test_<module>[_<aspect>].py` (backend: `tests/apps/<app>/...`),
tests of a whole project go to `<project>/tests/project/`.
Every TypeScript test is registered and runs: a skipped, todo or expected-to-fail test fails
the run (`vitest.notRun.ts`, `mobile/test/setup.notRun.cjs`); tests are registered by
statements of the module or a suite body, never on a condition, and rows of cases go to
`.each`/`.for` (an empty table fails); code that runs while a test file is collected,
helpers of other modules included, reads no environment (`eslint.collection.ts`); a test
that needs what CI lacks skips itself with `context.skip(condition, note)` and its
workspace lists it in `runtimeSkips`. Tests run in random order, with no opt-out, and
commands start the runners as their configs say (no reporter, order or filter flags:
`runner_flags`).
CI (`.github/workflows/ci.yml`) runs every gate with these commands; run the ones
relevant to your change:

```bash
# in backend/, runner/ and push-proxy/ (<p>: the directory)
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pyright --pythonpath .venv/bin/python
.venv/bin/lint-imports
.venv/bin/vulture
.venv/bin/deptry .
.venv/bin/python manage.py makemigrations --check --dry-run   # backend
.venv/bin/python -m pytest -n 2 --junitxml=test-results.xml --cov --cov-report=json
(cd ../scripts && python3 -m repo_rules.coverage_floors <p> ../<p>/coverage.json)
(cd ../scripts && python3 -m repo_rules.test_skips <p> ../<p>/test-results.xml)  # CI's expected skips
# floors need every test to run: backend needs PostgreSQL (backend/README.md), the Codex
# test runtime (python3 scripts/fetch-codex-test-runtime.py), redis-server, ffmpeg and node;
# runner needs genisoimage and a writable /workspace
# in packages/computer-use/ (the Linux driver): Ruff, Ruff format, Pyright, vulture as above
# at the repository root
push-proxy/.venv/bin/ruff check scripts && push-proxy/.venv/bin/ruff format --check scripts
(cd scripts && ../push-proxy/.venv/bin/pyright --pythonpath ../push-proxy/.venv/bin/python)
report=$(mktemp)  # needs gh and oasdiff 1.46.0 (.github/actions/oasdiff)
push-proxy/.venv/bin/python -m pytest scripts -n 2 -q --junitxml="$report"
(cd scripts && python3 -m repo_rules.test_skips scripts "$report")
(cd scripts && python3 -m repo_rules.compatibility)   # what older versions still need, and until when
(cd scripts && python3 -m contracts)                  # contracts vs the last release; needs oasdiff
(cd scripts && python3 -m release.mixed_versions)     # runner and worker of earlier releases with this backend
(cd scripts && python3 -m repo_rules.ratchets)  # vs the merge base with main; a deliberate loosening needs "RATCHET-RELAX: <reason>" in the PR body
npm run lint                   # ESLint and Prettier
npm run type-check             # tsc/vue-tsc: every workspace and tsconfig.node.json
npm run lint:deps
npm run lint:dead
npm run lint:dupes
npm run test:coverage          # every TypeScript suite and its coverage floors
(cd backend && .venv/bin/python manage.py export_openapi --check) && npm run check:openapi
backend/.venv/bin/python scripts/contracts/realtime.py --check
(cd push-proxy && .venv/bin/python -m push_proxy.contract --check)
node mobile/scripts/sync-app-runtime.mjs --check
sudo scripts/test-install.sh   # install.sh, against stubs in a private namespace
(cd scripts && sudo python3 -m live_update --throwaway)   # updates and failures under load, see below; only on a throwaway machine
npm audit --package-lock-only --audit-level=high
PYTHONPATH=scripts python3 -m repo_rules.python_audit --reports /tmp/opencuria-audits <p>/requirements.txt <p>/requirements-dev.txt  # pip-audit==2.10.1; runner/*.lock too
scripts/lock-runner.sh         # after a change of runner/requirements*.txt: what runner hosts install (--upgrade: newer versions)
npm run test:mutation          # nightly, like each Python project's README command
# Android native modules: mobile/README.md
```

`scripts/live_update` is the only gate in which everything is real except the model: it
installs a release with `install.sh`, starts a workspace and runs of every engine in it,
updates the installation while they work, then breaks it in every way it knows and checks
that nothing was lost, done twice or left behind. It needs root, Docker, `/dev/kvm`, 15 GB
of disk and a machine nobody needs afterwards: an Ubuntu 24.04 virtual machine, never your
own computer (it refuses where OpenCuria is installed). Run it after changes to the
installer, the runner, the execution worker or what they say to each other. `--seed`
repeats a failed run with the same chances, `--only update` leaves out the failures.

Install npm dependencies with `npm ci` at the repository root only. Fresh clone:
`./scripts/setup-dev.sh`. Mobile device checks: `mobile/README.md`. After
implementing, verify for real and embed a screenshot as `![label](path)` when it
shows the result.
