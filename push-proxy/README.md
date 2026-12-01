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
- The proxy sees which server key sends to which device and when, and the
  message type; at registration also the device's IP and native token.
- Apps trade their native token for a handle (`POST /v1/registrations`): the
  token sealed with AES-SIV and bound to one server key. Servers sign
  `POST /v1/push` with VAPID (RFC 8292, ES256, `aud` = the proxy's origin), and
  the proxy accepts only handles bound to the signing key. A server never sees
  tokens and cannot use another server's handles.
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

It asks for the domain and the APNs key and/or the Firebase service account
(`--help` lists the flags). Next to a control plane, that one's Caddy serves the
proxy's domain too (`compose.colocated.yml`) and the server sends through it.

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
- **Limits:** per process, in memory, so run one process. Registrations: 60 per
  client IP (IPv6: per /64), then 2 per second. Pushes: 1000 per client IP, then
  100 per second; 500 per server key, then 50 per second; 30 per handle, then 1
  per second.
- **Logs:** JSON on stdout without tokens, handles or payloads. Failed deliveries
  name the platform, the provider error code and the start of the server key's
  thumbprint; successful ones appear only with `LOG_LEVEL=DEBUG`.
- **Tests:** `pip install -r requirements-dev.txt && pytest -q`.
