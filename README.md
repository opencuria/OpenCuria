<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./brand/opencuria-logo-dark.svg" />
    <img src="./brand/opencuria-logo.svg" alt="OpenCuria" width="320" />
  </picture>
</p>

<p align="center">
  <strong>Run and manage AI coding agents from one place.</strong>
</p>

OpenCuria is a control plane for AI coding agents: a central backend, a web
dashboard, a mobile app and runners that execute agents in QEMU/KVM virtual machines.

- `backend/`: Django API, agent harness and runner control plane
- `webapp/`: Vue dashboard
- `mobile/`: native Expo iOS/Android client ([guide](./mobile/README.md))
- `runner/`: executes QEMU/KVM workspaces ([guide](./runner/README.md))
- `push-proxy/`: end-to-end encrypted relay for mobile push ([guide](./push-proxy/README.md))
- `packages/`: shared chat rules, API client and the Computer Use runtime

## Install

```bash
curl -fsSL https://opencuria.dev/install.sh | sudo bash
```

The installer asks what the host should run:

- **Everything**: the control plane in Docker Compose (backend, web app, PostgreSQL,
  Redis, Caddy with automatic HTTPS) plus a runner as a systemd service, registered
  with the control plane as an instance runner that serves every organization.
- **Control plane only**: add runners later under **Settings → Runners → Register
  Runner**; the dialog shows the install command for the runner host.
- **Runner only**: asks for the control plane URL and a runner token.

Runners need an x86_64 host with KVM running Debian 12+ or Ubuntu 22.04+. The control
plane needs a domain pointing at the server with ports 80 and 443 open (HTTPS with
HSTS). Plain HTTP on the server IP, or a runner connecting to an `http://` URL,
sends passwords and tokens unencrypted and needs `--insecure-http` or an explicit
confirmation.

On a host that already runs OpenCuria, the same command offers to **update** what is
installed (configuration and data are kept) or to **uninstall** OpenCuria completely,
including all workspaces, the database and its files; Docker, QEMU and libvirt stay
installed. Unattended: `… | sudo bash -s -- runner --url URL --token TOKEN`,
`… -s -- update` or `… -s -- uninstall --yes` (`--help` lists all options).
`… -s -- --dev` installs or updates to the latest build of the `dev` branch; updates
stay on it until `--version latest`. Downgrades are unsupported: the backend refuses
to start on a database a newer build has migrated. `… -s -- --proxy` adds the
[push proxy](push-proxy/README.md) for your own app build, on its own domain, next
to the control plane or alone; updates include it.

Deployments from before 1.0 cannot be updated: uninstall them and install fresh.

The control plane lives in `/opt/opencuria` (`compose.yml`, `.env`; back up the
`.env`, it holds the database password and encryption key; apply changes with
`docker compose up -d` there), the runner in `/opt/opencuria/runner` (settings in
its `.env`, see [runner/README.md](runner/README.md); Windows 11 images need a
Windows 11 ISO in `RUNNER_WINDOWS_ISO`), a push proxy in
`/opt/opencuria/push-proxy` (back up its `.env` and `secrets/`).

To use your own reverse proxy instead of the bundled Caddy, remove
`COMPOSE_PROFILES=proxy` from `.env`. The web app listens on `127.0.0.1:8080` and the
backend on `127.0.0.1:8000`; point a proxy on this host at them. For a proxy on
another host, bind a private address only (e.g. `BACKEND_PORT=10.0.0.5:8000`,
`WEBAPP_PORT=10.0.0.5:8080`), never a public one: Docker's published ports bypass
firewalls such as UFW. Route `/api`, `/ws` and `/.well-known/oauth-*` to the
backend (with WebSocket upgrades, unbuffered, responses allowed 120 seconds) and
everything else to the web app on the same origin. The
proxy must append the client address to `X-Forwarded-For` and set
`X-Forwarded-Proto`; the backend trusts exactly one proxy hop. Workspace files stream
through `/api/v1/workspace-files/`: allow request bodies of 500 MB there (nginx:
`client_max_body_size 500m;`, `proxy_request_buffering off;`).

## Web previews

Web apps that agents start with `process_start(for_user=true)` open in the
browser, next to the chat or in a tab of their own, for the workspace owner
and the members it is shared with (OpenCuria login). A preview behaves like a browser in the workspace: its
pages reach the other servers started through OpenCuria on `localhost`, with
the browser's cross-origin rules; OpenCuria's own services stay out of reach.
Every preview lives on its own origin; set one of:

- `PREVIEW_DOMAIN` (`install.sh --preview-domain`): previews on
  `<key>.<domain>`, pages of other ports on `<key>-<port>.<domain>`; point the
  DNS record `*.<domain>` at the server. Each preview host gets its
  certificate on its first visit, so its random name shows up in public
  certificate transparency logs. The control plane makes that visit itself for
  up to 25 new previews a week and leaves the rest of Let's Encrypt's allowance
  (50 per domain) to the previews people open. A domain on the web app's host
  (`opencuria.example.com` itself or `preview.opencuria.example.com`) shares
  its site; any other domain (HTTPS only) isolates previews completely.
- `PREVIEW_PORTS` (`install.sh --preview-ports`, e.g. `8100-8199`): previews on
  these ports of the web app's host, for installations without a domain. Pages
  of other ports open only as apps of their own.

Without either, previews are off. Behind your own reverse proxy, send every
preview host (or port) to the backend with its `Host` header, WebSocket
upgrades and unbuffered responses, and issue preview certificates on demand:
`GET /api/v1/previews/tls/?domain=HOST` answers 204 only for existing previews
(Caddy's `on_demand_tls ask`). The backend chooses previews by host before any
path, so preview hosts never reach OpenCuria's API.

## Website logins

Linux workspaces run one shared Chrome that users, Playwright and Computer Use
drive together, so its logins persist across chats. Website-login credentials
(user name, password, optional TOTP seed, allowed https origins) are filled into
it by the backend over DevTools, only on those exact origins; agents never see
the values and tool results are scrubbed of them. Code running in the workspace
can still read what was typed into its browser, and members a workspace is shared
with for use share its signed-in sessions.

Test accounts of your own app live in its repository as
`.opencuria/test-logins.json` (`{"version": 1, "logins": [{"name", "origin",
"username", "password", "note"}]}`), so every workspace with the repository has
them. They are test data, shown and copied in the web preview, the desktop and
the workspace overview, and filled only into local origins of the workspace
(`http(s)://localhost:<port>` or `127.0.0.1`, and the preview of that port).

## Use OpenCuria from Claude (MCP)

Claude, Claude Code, Cursor and other MCP clients use OpenCuria's tools at
`PUBLIC_URL/api/v1/mcp` (exactly this URL; **Settings → Connected Apps** shows it
and lists the apps a user connected, each revocable). A client acts for the
signing-in user in all of their organizations.

- **Claude** (web, desktop, mobile): Settings → Connectors → Add custom connector
  with the URL, then sign in to OpenCuria and allow the app. Claude connects from
  Anthropic's cloud: `PUBLIC_URL` must be `https://` and reachable from the
  internet. Instances without one need a tunnel such as Cloudflare Tunnel or
  Tailscale Funnel (or Claude's MCP tunnels on the Enterprise plan).
- **Claude Code:** `claude mcp add --transport http opencuria https://<host>/api/v1/mcp`,
  then `/mcp` to sign in. Only that computer must reach OpenCuria, so local and
  LAN instances work, over `http://` too. With an API key that has the MCP
  permission, add `--header "Authorization: Bearer kai_…"` instead of signing in
  (`X-API-Key` works as well; the same headers serve Cursor and scripts).

## First workspace

No image is built during installation. Once the runner is online, an admin builds
an image under **Settings → Image Definitions** (`Ubuntu 24.04`, `Windows 11` or a
custom definition) and connects a model provider under **Settings → Provider &
Models**; the home screen walks through both. Windows workspaces need a license
model under **Settings → Windows**.

## Develop from source

```bash
./scripts/setup-dev.sh      # system packages, Python venvs, npm ci, database, migrations
npm run dev:web             # or: npm run dev:mobile
```

Backend (each in its own terminal, from `backend/`; migrate after every update).
Without `DJANGO_ENV=development` (environment or `backend/.env`, which setup-dev
writes) the backend uses production settings and requires their secrets. PostgreSQL
and Redis must run on `localhost`; setup-dev installs both and creates the role and
database `opencuria` (password `opencuria`). To use other servers, set `DB_HOST`,
`DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` and `REDIS_URL`.

```bash
.venv/bin/python manage.py migrate --noinput
.venv/bin/uvicorn config.asgi:application --host 127.0.0.1 --port 8000 --workers 1 \
  --lifespan on --ws websockets-sansio --ws-max-size 16777216
.venv/bin/python manage.py execute_harness
.venv/bin/python manage.py recover_lifecycle
```

For a local runner, register one under **Settings → Runners**, put its token into
`runner/.env` as `RUNNER_API_TOKEN` with `RUNNER_BACKEND_URL=http://127.0.0.1:8000`,
then run `sudo .venv/bin/python -m src` in `runner/`.

## Operations

- **Processes:** one API gateway (terminal and desktop sessions hold gateway-local
  state), one `execute_harness` worker (agent runs, scheduler, notifications,
  recovery) and one `recover_lifecycle` worker. Redis connects them. API restarts
  leave runs going; without a live execution worker, agent requests fail with 503.
- **Systemd:** `sudo ./backend/systemd/install-recovery-service.sh` installs both
  workers for a source checkout next to your own `opencuria-backend.service` (the
  uvicorn API; it must exist, `--backend-service` names another unit, `--help` lists
  all options).
- **Runner tokens:** the runner menu in Settings > Runners rotates a leaked token
  (the host stays offline until it runs the command shown) and deletes runners
  that never hosted a workspace.
- **Instance runners:** a runner belongs to one organization or, as an instance
  runner, serves every organization. Only instance admins (active superusers, who
  also use Django admin) register, change and share them; each workspace, capture
  and recipe on one stays with its organization.
- **Stuck runner operations:** use **Check status** in the runner's activity list;
  reconcile, retry and acknowledge are under `/api/v1/runners/operations/{id}/`.
- **Shared storage:** API and execution worker must share `MEDIA_ROOT`. Multi-host
  PostgreSQL deployments must set `EXECUTION_PROCESS_LOCK_PATH` on shared storage.
- **Upgrades:** backend and runners must run the same version; the backend migrates
  on start. **Register Runner** pins new runners to the control plane's version.
  After a control plane update, run `… -s -- update` on every other runner host
  (with `--version <tag>` after moving to another release). `latest` and `dev` take
  the branch tip's source but the newest published images, which lag behind while
  CI runs or after it failed. Keep the runner's `RUNNER_STATE_DIR` with its disks and
  snapshots; never share or delete it.
- **Push notifications:** mobile notifications and Live Activities go only through
  the push proxy in `PUSH_PROXY_URL` (`.env`, default `https://push.opencuria.dev`,
  the proxy of the published app), end-to-end encrypted for each device. The proxy
  never sees content, but learns which servers (IP address and key) send to which
  device and when, and the device's IP and token. An empty value turns push off. Apps you build yourself need your own proxy
  ([push-proxy/README.md](push-proxy/README.md)).
- **MCP OAuth** (plugins signing in to other MCP servers) needs an `https://`
  `PUBLIC_URL`.
- **SSO (Keycloak OIDC):** set `SSO_ENABLED=true`, `SSO_KEYCLOAK_BASE_URL`,
  `SSO_KEYCLOAK_REALM`, `SSO_KEYCLOAK_CLIENT_ID` and, for a confidential client,
  `SSO_KEYCLOAK_CLIENT_SECRET` in `.env` (`SSO_KEYCLOAK_SCOPE` defaults to
  `openid email profile`); the client must allow the redirect URI
  `PUBLIC_URL/sso/callback`. `AUTH_BACKEND_CLASS` selects another `AuthBackend`.
- **Members and email:** admins invite people under **Settings → Members** and copy
  the link (valid 7 days); they can also hand a member a password reset link.
  Email is optional: set `SMTP_HOST` and `SMTP_SENDER` (`OpenCuria
  <noreply@example.com>`), as needed `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_PORT` and
  `SMTP_SECURITY` (`starttls` on 587 by default, `ssl` on 465, `none`) in `.env`;
  quote values with `$` in single quotes. Invitations are then mailed too and the
  login offers "Forgot password?". Test it with
  `docker compose exec backend python manage.py sendtestemail you@example.com`.
- **Self-hosted models:** provider base URLs must resolve to public addresses; allow
  private model hosts with `PROVIDER_PRIVATE_HOSTS=ollama.internal,10.0.0.5` in `.env`.

CI publishes multi-arch images `ghcr.io/opencuria/backend`,
`ghcr.io/opencuria/webapp` and `ghcr.io/opencuria/push-proxy`: `latest` from `main`,
`dev` from `dev`, release tags (`v1.0.0`, installed with `--version v1.0.0`) under
their name, and the short commit SHA of each.

## License

GNU Affero General Public License v3.0, see [`LICENSE`](./LICENSE). Third-party
components: [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md).
