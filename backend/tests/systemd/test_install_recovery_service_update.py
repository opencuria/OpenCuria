"""An update without Docker: the version before serves until the new one does."""

import fcntl
import hashlib
import os
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.apps.runners.support.workflows import run_program

API = "opencuria-backend.service"
SOCKET = "opencuria-backend.socket"
RECOVERY = "opencuria-recover-lifecycle.service"
OLD = "opencuria-execution@src-old.service"
NEW = "opencuria-execution@src-new.service"

#: Records every call; ``active`` holds one file per running unit. The socket opens the
#: port of the API, which answers while its unit runs unless SILENT names its release.
SYSTEMCTL = """#!/bin/bash
echo "$*" >>"$STATE/calls"
[[ -z "$HANG_UP_AT" || "$*" != "$HANG_UP_AT"* ]] || kill -HUP "$PPID"
[[ -z "$POWER_LOSS_AT" || "$*" != "$POWER_LOSS_AT"* ]] || kill -KILL "$PPID"
[[ -z "$READER_LEAVES_AT" || "$*" != "$READER_LEAVES_AT"* ]] ||
  until [[ -e "$STATE/reader-left" ]]; do :; done
units() { local word; for word in "$@"; do [[ "$word" != *.s* ]] || echo "$word"; done; }
end_api() {
  local pid
  pid="$(cat "$STATE/$1.pid")" || return 0
  rm "$STATE/$1.pid"
  kill -KILL "$pid" # it inherits what the script ignores, unlike a unit of systemd
  while kill -0 "$pid"; do :; done
} 2>/dev/null
case "$1" in
  is-active) [[ -e "$STATE/active/${@: -1}" ]] ;;
  show)
    unit="$STATE/units/${@: -1}"
    [[ -f "$unit" ]] || exit 0
    case "$*" in
      *FragmentPath*) echo "$unit" ;;
      *StartTimestamp*) date -r "$STATE/active/${@: -1}" +@%s ;;
      *WorkingDirectory*) sed -n 's/^WorkingDirectory=//p' "$unit" ;;
    esac ;;
  start | restart)
    for unit in $(units "$@"); do
      file="$STATE/units/$unit"
      [[ "$unit" != "$BROKEN_UNIT" ]] || exit 1
      [[ "$unit" != *recover* ]] || ! grep -q "/$BROKEN_RECOVERY/" "$file" || exit 1
      if [[ "$unit" == *.socket ]]; then
        [[ -f "$file" && ! -e "$STATE/active/${unit%.socket}.service" ]] || exit 1
        port="$(sed -n 's/^ListenStream=.*://p' "$file")"
        "$STATE/bin/api" "$unit" "$port" "$STATE/active/${unit%.socket}.service"
      fi
      rm -f "$STATE/active/$unit"
      grep -qs "=$SILENT\\$" "$file" || echo answers >"$STATE/active/$unit"
      touch "$STATE/active/$unit"
    done ;;
  stop) for unit in $(units "$@"); do rm -f "$STATE/active/$unit"; end_api "$unit"; done ;;
  disable) [[ "$2" != --now ]] || { rm -f "$STATE/active/$3"; end_api "$3"; } ;;
  list-units) cd "$STATE/active" && for unit in *@*; do [[ ! -e "$unit" ]] || echo "$unit loaded"; done ;;
esac
"""

SYSTEMD_RUN = """#!/bin/bash
echo "systemd-run $*" >>"$STATE/calls"
unit="$(sed 's/.*--unit=\\([^ ]*\\).*/\\1/' <<<"$*")"
[[ -z "$BROKEN_TRIAL" ]] || exit 0
touch "$STATE/active/$unit"
exec "$STATE/bin/api" "$unit" "$(sed 's/.*--port \\([0-9]*\\).*/\\1/' <<<"$*")"
"""

#: Opens a port and answers there, with a third argument only while that file says so. What
#: needs the database fails while the test wants it to.
START_API = f"""#!/bin/bash
"{sys.executable}" -c '
import socket, sys
from pathlib import Path
server = socket.create_server(("127.0.0.1", int(sys.argv[2])))
print("ready", flush=True)
while True:
    client, _ = server.accept()
    request = client.recv(1000)
    while not request.endswith((b"\\r\\n\\r\\n", b"}}")):
        request += client.recv(1000)
    broken = request.startswith(b"POST") and Path(sys.argv[1]).exists()
    answers = Path(sys.argv[3]) if sys.argv[3:] else None
    if answers is None or answers.exists() and answers.read_text():
        status = b"500 Internal Server Error" if broken else b"200 OK"
        client.sendall(b"HTTP/1.0 " + status + b"\\r\\n\\r\\n")
    client.close()
' "$STATE/broken-requests" "${{@:2}}" >"$STATE/$1.out" 2>&1 </dev/null 9>&- &
echo $! >"$STATE/$1.pid"
until [[ -s "$STATE/$1.out" ]]; do :; done
"""

#: Runs a command whose output nobody reads any more from READER_LEAVES_AT on.
READER = """"$@" 2>&1 | {
  until grep -qsF "$READER_LEAVES_AT" "$STATE/calls"; do :; done
  exec <&-
  touch "$STATE/reader-left"
}
exit "${PIPESTATUS[0]}"
"""

#: Notes what is on disk, also after a power loss, and what gets its name before it is.
SYNC = """#!/bin/bash
sha256sum "$@" >>"$STATE/flushed"
"""
MV = """#!/bin/bash
find "${@: -2:1}" -type f -exec sha256sum {} + | cut -d" " -f1 | while read -r sum; do
  grep -q "^$sum " "$STATE/flushed" || echo "$*" >>"$STATE/named-too-early"
done
exec /bin/mv "$@"
"""

MANAGE = """import json, os, sys
from pathlib import Path
state = Path(os.environ["STATE"])
release = Path.cwd().parent.name
with (state / "calls").open("a") as calls:
    print("manage", *sys.argv[1:3], os.environ.get("PGOPTIONS", ""), file=calls)
if sys.argv[1:] == ["migrate", "--check"]:
    sys.exit(not (state / "migrated").exists())
if sys.argv[1] == "migrate":
    failures = state / "migrate"
    messages = failures.read_text().splitlines() if failures.exists() else []
    failures.write_text("\\n".join(messages[1:]))
    if messages:
        sys.exit(messages[0])
if sys.argv[1] == "shell":
    print("the dump")
# A release that had to give the work back stands by from then on.
standby = state / "standby"
if sys.argv[1] == "execution_activate":
    standby.unlink(missing_ok=True) if sys.argv[2] == release else standby.touch()
if sys.argv[1] == "execution_status":
    print(json.dumps({"workers": [
        {"release": release, "alive": True, "state": "standby" if standby.exists() else "active"},
        {"release": "src-old", "alive": True, "state": "active"},
        {"release": "src-older", "alive": True, "state": "draining"},
    ]}))
"""


@pytest.fixture
def host(tmp_path):
    """Create a fake systemctl and room for checkouts, with the old one's services."""
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for name, text in (
        ("systemctl", SYSTEMCTL),
        ("systemd-run", SYSTEMD_RUN),
        ("api", START_API),
        ("journalctl", "#!/bin/sh\n"),
        ("sleep", "#!/bin/sh\n"),
        ("sync", SYNC),
        ("mv", MV),
        ("pg_dump", "#!/bin/sh\n"),
        ("pg_restore", '#!/bin/sh\ngrep -q "the dump" "$2"\n'),
    ):
        (binaries / name).write_text(text)
        (binaries / name).chmod(0o755)
    active = tmp_path / "active"
    active.mkdir()
    for unit in (API, RECOVERY):
        (active / unit).touch()
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    (tmp_path / ".env").write_text(f"DJANGO_ENV=development\nAPI_PORT={port}\n")
    yield tmp_path
    for pid in tmp_path.glob("*.pid"):
        os.kill(int(pid.read_text()), signal.SIGKILL)


def checkout(host: Path, release: str) -> Path:
    """Create a version in a directory of its own, with a fake virtualenv."""
    backend = host / release / "backend"
    if backend.exists():
        return backend
    source = Path(__file__).resolve().parents[2] / "systemd"
    shutil.copytree(source, backend / "systemd")
    script = backend / "systemd/install-recovery-service.sh"
    # The test does not run as root, changes nothing outside its directory and
    # does not wait as long as a server may take.
    text = script.read_text().replace('"${EUID}"', "0")
    for limit, short in (
        ("API_WAIT=120", "API_WAIT=4"),
        ("API_SETTLE=10", "API_SETTLE=1"),
    ):
        assert limit in text
        text = text.replace(limit, short)
    script.write_text(text)
    (backend / "manage.py").write_text(MANAGE)
    python = backend / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    return backend


def update(
    host: Path, *options: str, release: str = "src-new", **environment: str
) -> subprocess.CompletedProcess[str]:
    """Run the update to *release*."""
    return run_program(
        [
            *(
                ("/bin/bash", "-c", READER, "_")
                if "READER_LEAVES_AT" in environment
                else ()
            ),
            "/bin/bash",
            str(checkout(host, release) / "systemd/install-recovery-service.sh"),
            "--release",
            release,
            "--env-file",
            str(host / ".env"),
            "--backup-dir",
            str(host / "backups"),
            "--output-dir",
            str(host / "units"),
            *options,
        ],
        env={
            **os.environ,
            "PATH": f"{host / 'bin'}:{os.environ['PATH']}",
            "STATE": str(host),
            "BROKEN_UNIT": "",
            "BROKEN_TRIAL": "",
            "BROKEN_RECOVERY": "none",
            "SILENT": "none",
            "HANG_UP_AT": "",
            "POWER_LOSS_AT": "",
            "READER_LEAVES_AT": "",
            **environment,
        },
        # It flushes the backup to a disk that others may keep busy.
        timeout=300,
    )


def active_units(host: Path) -> set[str]:
    """Name the units that run now."""
    return {unit.name for unit in (host / "active").iterdir()}


def calls(host: Path) -> list[str]:
    """Every systemctl and manage.py call in order."""
    return (host / "calls").read_text().splitlines()


def serves(host: Path) -> str:
    """Name the checkout that API and recovery start from; both are the same."""
    directories = {
        line.removeprefix("WorkingDirectory=")
        for unit in (API, RECOVERY)
        for line in (host / "units" / unit).read_text().splitlines()
        if line.startswith("WorkingDirectory=")
    }
    [directory] = directories
    return Path(directory).parent.name


def test_the_version_before_serves_until_the_new_one_answered(host):
    assert update(host, release="src-old").returncode == 0
    (host / "calls").unlink()
    result = update(host)
    assert result.returncode == 0, result.stderr
    assert serves(host) == "src-new"
    assert {OLD, NEW} <= active_units(host)
    assert f"disable {OLD}" in calls(host)
    assert f"stop {OLD}" not in calls(host)
    trial = next(call for call in calls(host) if call.startswith("systemd-run"))
    order = [
        calls(host).index(
            next(call for call in calls(host) if call.startswith("manage shell"))
        ),
        calls(host).index("manage migrate --noinput -c lock_timeout=5s"),
        calls(host).index(trial),
        calls(host).index("stop opencuria-backend-trial.service", 8),
        calls(host).index(f"restart {NEW}"),
        calls(host).index(f"restart {API} {RECOVERY}"),
    ]
    assert order == sorted(order)
    # The port stays open, so requests wait for the new API.
    assert not [
        call for call in calls(host) if call.startswith("stop") and SOCKET in call
    ]
    assert "opencuria-backend-trial.service" not in active_units(host)
    assert not (host / "units/.opencuria-previous").exists()


def test_backups_are_private_and_the_last_three_stay(host):
    for day in range(1, 5):
        backup = host / f"backups/2020010{day}-000000-to-src-old.dump"
        backup.parent.mkdir(exist_ok=True)
        backup.touch()
    assert update(host).returncode == 0
    names = sorted(path.name for path in (host / "backups").iterdir())
    assert names[:2] == [
        "20200103-000000-to-src-old.dump",
        "20200104-000000-to-src-old.dump",
    ]
    assert names[2].endswith("-to-src-new.dump")
    assert (host / "backups" / names[2]).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("option", ["migrated", "--no-backup"])
def test_without_migrations_or_by_request_there_is_no_backup(host, option):
    if option == "migrated":
        (host / option).touch()
        result = update(host)
    else:
        result = update(host, option)
    assert result.returncode == 0, result.stderr
    assert not (host / "backups").exists()


def test_a_failed_backup_changes_nothing(host):
    (host / "bin/pg_restore").write_text("#!/bin/sh\nexit 1\n")
    result = update(host)
    assert result.returncode == 1
    assert "The backup of the database failed. Nothing was changed." in result.stderr
    assert list((host / "backups").iterdir()) == []
    assert not [call for call in calls(host) if "--noinput" in call]


def unchanged(host: Path) -> bool:
    """Whether no service was stopped, started or given another unit."""
    touched = [call for call in calls(host) if call.startswith(("restart", "enable"))]
    return not touched and serves(host) == "src-old"


def test_a_failed_migration_changes_no_service(host):
    assert update(host, release="src-old").returncode == 0
    (host / "calls").unlink()
    (host / "migrate").write_text("relation exists")
    result = update(host)
    assert result.returncode == 1
    assert "The migration failed" in result.stderr
    assert unchanged(host)


def test_an_api_that_does_not_answer_is_never_switched_to(host):
    assert update(host, release="src-old").returncode == 0
    (host / "calls").unlink()
    result = update(host, BROKEN_TRIAL="1")
    assert result.returncode == 1
    assert "The API of this version does not answer" in result.stderr
    assert unchanged(host)


def test_an_api_whose_requests_fail_is_never_switched_to(host):
    assert update(host, release="src-old").returncode == 0
    (host / "calls").unlink()
    (host / "broken-requests").touch()
    result = update(host)
    assert result.returncode == 1
    assert "The API of this version does not answer" in result.stderr
    assert unchanged(host)


def test_a_migration_that_waits_for_a_lock_is_tried_again(host):
    (host / "migrate").write_text("canceling statement due to lock timeout\n" * 2)
    assert update(host).returncode == 0
    assert len([call for call in calls(host) if "--noinput" in call]) == 3


@pytest.mark.parametrize(
    "failure", [{"BROKEN_UNIT": NEW}, {"BROKEN_UNIT": RECOVERY}, {"SILENT": "src-new"}]
)
def test_the_version_before_comes_back(host, failure):
    assert update(host, release="src-old").returncode == 0
    result = update(host, **failure)
    assert result.returncode == 1
    assert OLD in active_units(host)
    assert NEW not in active_units(host)
    assert serves(host) == "src-old"
    assert any("execution_activate src-old" in call for call in calls(host))
    if "SILENT" in failure:
        assert "The version before runs again." in result.stderr
    # What failed once is no reason to fail again.
    assert update(host).returncode == 0
    assert serves(host) == "src-new"
    assert any("execution_activate src-new" in call for call in calls(host))


def test_a_worker_that_only_finishes_its_runs_never_gets_the_work_back(host):
    assert update(host, release="src-old").returncode == 0
    older = "opencuria-execution@src-older.service"
    (host / "active" / older).touch()
    (host / "calls").unlink()
    assert update(host, SILENT="src-new").returncode == 1
    assert {OLD, older} <= active_units(host)
    given_to = [call for call in calls(host) if "execution_activate" in call]
    assert given_to == ["manage execution_activate src-old "]


@pytest.mark.parametrize("moment", [f"restart {NEW}", f"stop {SOCKET}"])
def test_a_closed_terminal_leaves_no_half_switch(host, moment):
    assert update(host, release="src-old").returncode == 0
    use_another_port(host)
    result = update(host, HANG_UP_AT=moment)
    assert result.returncode == 0, result.stderr
    assert {API, SOCKET, RECOVERY, NEW} <= active_units(host)
    assert serves(host) == "src-new"


def test_messages_that_nobody_reads_do_not_stop_the_way_back(host):
    assert update(host, release="src-old").returncode == 0
    (host / "calls").unlink()
    result = update(host, SILENT="src-new", READER_LEAVES_AT=f"restart {NEW}")
    assert result.returncode == 1
    assert "manage execution_activate src-old " in calls(host)
    assert OLD in active_units(host)
    assert serves(host) == "src-old"
    assert not (host / "units/.opencuria-previous").exists()


def test_a_power_loss_leaves_no_empty_file(host):
    assert update(host, release="src-old").returncode == 0
    assert update(host).returncode == 0
    assert not (host / "named-too-early").exists()
    flushed = {line.split()[0] for line in (host / "flushed").read_text().splitlines()}
    units = [path for path in (host / "units").rglob("*") if path.suffix != ".lock"]
    for unit in filter(Path.is_file, units):
        assert hashlib.sha256(unit.read_bytes()).hexdigest() in flushed, unit


def test_after_a_crash_the_way_back_is_the_one_from_before_it(host):
    assert update(host, release="src-old").returncode == 0
    previous = host / "units/.opencuria-previous"
    previous.mkdir()
    for name in (API, RECOVERY):
        shutil.copy(host / "units" / name, previous / name)
        broken = (host / "units" / name).read_text().replace("src-old", "src-lost")
        (host / "units" / name).write_text(broken)
    assert update(host, SILENT="src-new").returncode == 1
    assert serves(host) == "src-old"
    assert not previous.exists()


def test_a_version_that_was_cut_off_at_its_end_is_the_one_before_the_next(host):
    assert update(host, release="src-old").returncode == 0
    lost = update(host, POWER_LOSS_AT=f"enable {RECOVERY}")
    assert lost.returncode == -signal.SIGKILL
    assert (host / "units/.opencuria-previous").exists()
    assert update(host, release="src-newer", SILENT="src-newer").returncode == 1
    assert serves(host) == "src-new"
    assert NEW in active_units(host)


def test_a_version_that_was_cut_off_before_it_ran_is_no_way_back(host):
    assert update(host, release="src-old").returncode == 0
    lost = update(host, POWER_LOSS_AT=f"restart {API}")
    assert lost.returncode == -signal.SIGKILL
    for unit in (API, RECOVERY):  # which still are the processes of the version before
        os.utime(host / "active" / unit, (0, 0))
    assert update(host, release="src-newer", SILENT="src-newer").returncode == 1
    assert serves(host) == "src-old"


def test_a_replaced_worker_that_crashes_is_not_started_again(host):
    assert update(host, release="src-old").returncode == 0
    assert "Restart=on-failure\n" in (host / "units" / OLD).read_text()
    assert update(host).returncode == 0
    assert "Restart=no\n" in (host / "units" / OLD).read_text()
    assert "Restart=on-failure\n" in (host / "units" / NEW).read_text()
    assert calls(host)[-2:-1] == ["daemon-reload"]


def test_versions_without_git_have_names_of_their_own(host):
    for directory in ("version-1", "version-2"):
        run_program(
            [
                "/bin/bash",
                str(checkout(host, directory) / "systemd/install-recovery-service.sh"),
                "--no-activate",
                "--env-file",
                str(host / ".env"),
                "--output-dir",
                str(host / "units"),
            ],
            check=True,
        )
    workers = sorted((host / "units").glob("opencuria-execution@dir-*.service"))
    assert len(workers) == 2


def test_a_first_version_that_does_not_work_does_not_start_again_and_again(host):
    result = update(host, SILENT="src-new")
    assert result.returncode == 1
    assert "does not run. Check: journalctl" in result.stderr
    assert not {API, SOCKET, RECOVERY, NEW} & active_units(host)
    assert not (host / "units" / API).exists()


def use_another_port(host: Path) -> str:
    """Let the environment file name another free port."""
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    (host / ".env").write_text(f"DJANGO_ENV=development\nAPI_PORT={port}\n")
    return f"ListenStream=127.0.0.1:{port}\n"


def test_another_port_is_opened_and_given_back_after_a_failure(host):
    assert update(host, release="src-old").returncode == 0
    before = (host / "units" / SOCKET).read_text()
    address = use_another_port(host)
    result = update(host, SILENT="src-new")
    assert result.returncode == 1
    assert "The version before runs again." in result.stderr
    assert (host / "units" / SOCKET).read_text() == before
    assert serves(host) == "src-old"
    assert update(host).returncode == 0
    assert address in (host / "units" / SOCKET).read_text()
    assert {API, SOCKET} <= active_units(host)


def test_a_port_that_an_interrupted_run_only_wrote_down_is_opened(host):
    assert update(host, release="src-old").returncode == 0
    previous = host / "units/.opencuria-previous"
    previous.mkdir()
    for name in (API, SOCKET, RECOVERY):
        shutil.copy(host / "units" / name, previous / name)
    address = use_another_port(host)
    written = (host / "units" / SOCKET).read_text().splitlines(keepends=True)
    (host / "units" / SOCKET).write_text(
        "".join(address if "ListenStream" in line else line for line in written)
    )
    (host / "calls").unlink()
    assert update(host).returncode == 0
    assert f"start {SOCKET}" in calls(host)


def test_a_second_run_at_the_same_time_changes_nothing(host):
    (host / "units").mkdir()
    with (host / "units/.opencuria-update.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = update(host)
    assert result.returncode == 1
    assert "already runs on this host" in result.stderr


def own_unit(host: Path, directory: Path) -> Path:
    """Write an API unit as an administrator would."""
    unit = host / "units" / API
    unit.parent.mkdir(exist_ok=True)
    unit.write_text(f"[Service]\nWorkingDirectory={directory}\nExecStart=/my/api\n")
    return unit


def test_an_api_unit_of_the_administrator_is_only_restarted(host):
    unit = own_unit(host, checkout(host, "src-new"))
    before = unit.read_text()
    assert update(host).returncode == 0
    assert unit.read_text() == before
    assert f"restart {API} {RECOVERY}" in calls(host)
    assert not [call for call in calls(host) if "enable" in call and API in call]


def test_the_port_is_left_to_an_api_unit_that_the_administrator_wrote_later(host):
    assert update(host, release="src-old").returncode == 0
    own_unit(host, checkout(host, "src-new"))
    assert update(host).returncode == 0
    assert SOCKET not in active_units(host)
    assert not (host / "units" / SOCKET).exists()


def test_the_administrator_hears_that_their_own_api_unit_stays_new(host):
    assert update(host, release="src-old").returncode == 0
    own_unit(host, checkout(host, "src-new"))
    result = update(host, BROKEN_RECOVERY="src-new")
    assert result.returncode == 1
    assert OLD in active_units(host)
    assert "is a unit of your own and still starts this version" in result.stderr


def test_an_api_unit_that_starts_another_version_stops_the_update(host):
    own_unit(host, checkout(host, "src-old"))
    result = update(host)
    assert result.returncode == 1
    assert "is a unit of your own and starts the API from" in result.stderr
    assert not [call for call in calls(host) if not call.startswith("show")]


def test_the_single_unit_from_before_releases_is_replaced(host):
    """LEGACY(single-execution-unit)."""
    (host / "active/opencuria-execution.service").touch()
    (host / "units").mkdir()
    (host / "units/opencuria-execution.service").touch()
    assert update(host).returncode == 0
    assert "opencuria-execution.service" not in active_units(host)
    assert not (host / "units/opencuria-execution.service").exists()
    assert NEW in active_units(host)


def test_the_single_unit_starts_again_after_a_failure(host):
    """LEGACY(single-execution-unit)."""
    (host / "active/opencuria-execution.service").touch()
    assert update(host, BROKEN_UNIT=NEW).returncode == 1
    assert "opencuria-execution.service" in active_units(host)
