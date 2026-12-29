# Runner

Executes QEMU/KVM workspaces and exposes lifecycle, exec, files, terminal, desktop
and Git over Socket.IO. It has no agent, plugin or capacity policy; the backend
decides and the runner executes. Installation: [install](../README.md#install).

## Requirements

- Linux with KVM, QEMU 5.1+ and libvirt 6.9+ (free page reporting returns unused
  guest RAM to the host) with its nwfilter driver and `ebtables`, plus `nft`
  (Debian/Ubuntu: `libvirt-daemon-system`, `iptables`, `nftables`).
- Image definitions use an `ubuntu:<version>` base; the cloud image is downloaded
  into `RUNNER_QEMU_IMAGE_CACHE_DIR` on first use.
- Custom workspace images need Git 2.31+.
- Windows 11 images (`windows:11[-edition]`) additionally need OVMF Secure Boot
  firmware and swtpm (`apt install ovmf swtpm-tools`) and a Windows 11 ISO set in
  `RUNNER_WINDOWS_ISO`. The runner installs each edition once, unattended, with
  pinned components (`src/runtime/qemu/windows_media.py`) and caches the base under
  `RUNNER_QEMU_IMAGE_CACHE_DIR/windows/`; this takes 30–60 minutes and needs
  internet access.

## Configuration

Settings come from `runner/.env` (see `.env.example`); all options and defaults are
in `src/config.py`.

| Setting | Purpose |
| --- | --- |
| `RUNNER_API_TOKEN`, `RUNNER_BACKEND_URL` | Backend connection: `https://`/`wss://`; plain `http://`/`ws://` only to loopback or with `RUNNER_ALLOW_INSECURE_BACKEND=true` |
| `RUNNER_WORKSPACE_ALLOWED_CIDRS` | Comma-separated IPv4 networks guests may reach besides the internet (empty by default) |
| `RUNNER_STATE_DIR` | Lifecycle journal; the systemd unit uses `/var/lib/opencuria-runner` |
| `RUNNER_QEMU_IMAGE_CACHE_DIR`, `_DISK_DIR`, `_SNAPSHOT_DIR` | Storage; built images go to `/var/lib/opencuria/base-images` |
| `RUNNER_QEMU_VCPUS`, `_MEMORY_MB`, `_DISK_SIZE_GB` | Fallback guest resources and the image build disk size; workspace sizes come from the runner's limits in Settings > Runners |
| `RUNNER_QEMU_BUILD_*` | Image build guests: resources, concurrency, queue and script timeouts |
| `RUNNER_WINDOWS_ISO`, `_ISO_SHA256` | Windows 11 installation ISO (local path or http(s) URL) and optional checksum |
| `RUNNER_QEMU_WINDOWS_INSTALL_TIMEOUT`, `RUNNER_QEMU_GENERALIZE_TIMEOUT` | Windows base installation and sysprep limits |
| `RUNNER_TERMINAL_*` | Terminal lease, idle timeout and per-workspace limit |

## Workspace network

Every guest NIC uses the libvirt nwfilter `opencuria-workspace` (defined by the
runner on start, based on `clean-traffic`): guests reach the internet, DNS and
DHCP on their gateway, and answer the runner's SSH and desktop connections. Traffic
to this host's addresses, private (10/8, 172.16/12, 192.168/16), shared
(100.64/10), link-local (169.254/16, cloud metadata), loopback, multicast and
reserved IPv4 space is dropped, as is IPv6. Add LAN services guests need (package
mirrors, Git servers, KMS hosts) to `RUNNER_WORKSPACE_ALLOWED_CIDRS`; allowed networks
never open this host's addresses or the workspace pool `10.100.0.0/16`. The bridge
rules are stateless, so the runner also owns the nftables table
`inet opencuria_guest_input`: it drops everything guest bridges (`ocws-*`) send to
this host except replies to the runner's connections, DNS and DHCP. The runner
asserts it on start, for every new guest network and every workspace start, and
starts no guest without it. Still block instance credentials (cloud metadata) for
the runner host at the provider where possible.

## Operations

- The runner may be restarted at any time (`systemctl restart opencuria-runner`), and
  after a crash systemd starts it again: agent runs, commands and terminals go on in
  the guests, and the next process takes them over without losing output. Only a
  running image build or capture ends, as failed. The start or stop of a VM is
  finished first; if that takes longer than 45 s, or after a crash, the VM ends up
  off and can be started again.
- Installed runners live in `/opt/opencuria/runners/<version>/`, each with its own
  `.venv` and `.env`; `/opt/opencuria/runner` is a link to the one that runs. An
  update (`sudo opencuria runner-update`, also started by the button in Settings > Runners
  through `src/services/self_update.py`) prepares the new version completely, waits
  for image builds, restarts the service once and brings the previous version back if
  the new one is not connected within three minutes. The two sides talk through
  `RUNNER_STATE_DIR/control/`: `drain` (start no new build), `status.json` (what the
  runner does) and `update.json` (how the update goes on).
- Keep `RUNNER_STATE_DIR` together with disks and snapshots across upgrades. Never
  share it between runners or delete it to resolve a failed operation. A database in
  it that turns out to be damaged is set aside as `<name>.damaged` for an empty one.
- Images count as ready only with a verified `.manifest.json`; every new
  workspace or clone on a published image checks its size and SHA-256 first. A
  publication's digest covers the bytes read back from storage after the flush.
- Disks, images and seed media hold tenant data. Storage directories are `0711`
  and files `0600` (enforced on start); published images and the cloud image
  cache are `0400`. libvirt hands images to the QEMU user while a VM runs (it
  can read but never write a backing image), so the runner must run as root, as
  the installed unit does (`UMask=0077`).

## Code map

- `src/operations/`: admission, recovery and replay of lifecycle commands
  (`executor.py`); `src/services/operation_journal.py` only stores records.
- `src/runtime/`: runtime contract (`base.py`), the QEMU runtime (`qemu/`) and
  pinned runtime artifacts (`artifact_manifest.json`, `artifacts/`: Codex
  app-server, Computer Use from [`packages/computer-use`](../packages/computer-use/)).
  A guest installation that fails verification is renamed aside under the guest
  lock (`.<name>-corrupt-*` next to it), replaced once per start and then
  deleted, logged as `runtime_artifact_replaced`. Failures publish a stable
  `diagnostic_code` (`diagnostics.py`), never exception text.
- `src/services/`: workspace services composed by `src/service.py`: lifecycle,
  files, Git (`git/`), terminals, streams, background processes and desktops
  (`sessions/`).
- `src/interfaces/`: Socket.IO transport (`websocket/`: connection plus one
  handler module per domain), desktop proxy and file transfers.

The layers and the acyclic import graph are import-linter contracts
(`pyproject.toml`, `lint-imports`). Tests mirror `src/` under `tests/`
(`tests/<path>/test_<module>[_<aspect>].py`); tests of the whole runner
(contracts, guest Python, generated code) live in `tests/project/`.

Every warning fails its test and pytest-randomly runs the tests in a random
order: the header shows the seed, `-p randomly --randomly-seed=<seed>` repeats
an order. Branch coverage has a floor per `src` package
(`../scripts/repo_rules/coverage/runner.json`):

```bash
.venv/bin/pytest -n 2 -p no:cacheprovider
.venv/bin/pytest -n 2 --cov --cov-report=json  # then, in ../scripts:
python3 -m repo_rules.coverage_floors runner ../runner/coverage.json
PYTHONPATH=../scripts .venv/bin/python -m repo_rules.mutmut_launcher run && (cd ../scripts && python3 -m repo_rules.mutation_floors runner ../runner)
```
