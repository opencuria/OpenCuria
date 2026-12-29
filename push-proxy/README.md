# OpenCuria push proxy

The only route for mobile push notifications and iOS Live Activities. Apple and
Google issue push credentials per app, not per server, so self-hosted OpenCuria
servers send through the proxy that holds the credentials of the app their users
run: `https://push.opencuria.dev` for the published app. The proxy is stateless
and relays ciphertext only.

## Threat model

- Servers encrypt every message for the device (RFC 8291, aes128gcm, padded to a
  fixed size); only the app decrypts. The proxy builds every APNs and FCM payload
  from a fixed template, so neither it nor a server can push plaintext through it.
- The proxy never sees content. It learns which servers (IP address and key)
  send to which device, when and which message type, which alerts belong to
  the same (opaque) chat and when a Live Activity's state expires; at
  registration the device's IP, app, environment and native token, so also
  which servers one device uses.
- Apps trade their native token for a handle (`POST /v1/registrations`): the
  token sealed with AES-SIV and bound to one server key. Servers sign
  `POST /v1/push` with VAPID (RFC 8292, ES256, `aud` = the proxy's origin), and
  the proxy accepts only handles bound to the signing key. A server never sees
  tokens and cannot use another server's handles.
- The server side of the protocol is `contracts/push/proxy.schema.json`, generated
  from `push_proxy/` by `python -m push_proxy.contract` (tests fail on drift).
- `secrets/handle_keys` turns handles back into tokens, and the provider keys
  reach every device of the app: keep `secrets/` private and backed up.

## Run it

The proxy needs its own domain with ports 80 and 443 open (Caddy obtains the
certificate) and the push credentials of the app it serves. The installer sets it
up in `/opt/opencuria/push-proxy`, next to a control plane or on its own, and
updates it with the rest of the installation:

```sh
curl -fsSL https://opencuria.dev/install.sh | sudo bash -s -- --proxy
```

On a host that already runs OpenCuria it is `sudo opencuria --proxy`. The installer asks
for the domain and the APNs key and/or the Firebase service account (`--help` lists the
flags). Next to a control plane, that one's Caddy serves the proxy's domain too
(`compose.colocated.yml`) and the server sends through it.

By hand:

```sh
cd push-proxy
cp .env.example .env       # domain and provider settings
mkdir -m 700 secrets       # apns.p8 and/or firebase.json go here
openssl rand -base64 64 | tr -d '\n' >secrets/handle_keys
sudo chown -R 10001:10001 secrets && sudo chmod 600 secrets/*   # container user
docker compose up -d       # pulls ghcr.io/opencuria/push-proxy (or: build)
curl https://push.example.com/healthz
```

- **iOS:** an APNs auth key (`.p8`) of the team that signs the app; list the
  bundle IDs in `APNS_APP_IDS`. Live Activities use the same key.
- **Android:** a service account JSON of the app's Firebase project, with the
  package names in `FCM_APP_IDS`.
- **Your own reverse proxy:** remove `COMPOSE_PROFILES=tls` and forward HTTPS to
  `127.0.0.1:8090` (`PUSH_PROXY_PORT`). It must set or append `X-Forwarded-For`;
  the proxy rate-limits by its last entry.

For your own app build, set `PUSH_PROXY_URL` in `mobile/app.config.ts` and
`PUSH_PROXY_URL=https://your-proxy` in each server's `.env`. A proxy reaches only
apps whose credentials it holds.

## Operations

- **Handle keys:** one base64 key per line in `secrets/handle_keys`. The first
  seals new handles, all open existing ones. To rotate, add a new first line,
  restart, and drop the old key once apps have registered again (they do on
  start). A lost key only means every device registers again.
- **Limits:** per process, in memory, so run one process. Per client IP (IPv6:
  per /64): registrations 60, then 2 per second; pushes 1000, then 100 per
  second; 32 requests at a time. Each IPv4 /24 and IPv6 /48 gets ten times that
  (256 at a time). A request body must arrive within 5 seconds. After
  authentication: 500 pushes per server key, then 50 per second; 30 per handle,
  then 1 per second. A handle the provider reported unregistered gets 410 without
  a provider request for 24 hours, until the app registers again.
- **Logs:** JSON on stdout without tokens, handles or payloads. Failed deliveries
  name the platform, the provider error code and the start of the server key's
  thumbprint; successful ones appear only with `LOG_LEVEL=DEBUG`.
- **Tests:** `pip install -r requirements-dev.txt && pytest -q`. Warnings
  fail, the order is random (`-p randomly --randomly-seed=<seed>` repeats one).
  Coverage floors: `pytest --cov --cov-report=json`, then in `../scripts`:
  `python3 -m repo_rules.coverage_floors push-proxy ../push-proxy/coverage.json`.
- **Mutation tests:** `PYTHONPATH=../scripts python -m repo_rules.mutmut_launcher run && (cd ../scripts && python3 -m repo_rules.mutation_floors push-proxy ../push-proxy --mutants-dir mutants/push-proxy)`.
