"""Guest-side fenced stream supervisor; no commands or secrets in control records."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .agent_env import (
    ISOLATED_AGENT_CONFIG_ROOT,
    ISOLATED_AGENT_PATH,
    ISOLATED_CODEX_PATH,
    WINDOWS_AGENT_PATH,
    WINDOWS_SYSTEM_ENV,
    ProcessProfile,
    isolated_agent_env,
    isolated_agent_profile,
    validate_config_root,
)
from .guest_paths import GUEST_TMP
from .json_values import is_dict

#: Guest incarnation evidence, shared by the probe and the supervisor. Linux
#: guests: kernel boot id and init's start time. Windows guests (MSYS2 Python):
#: the bootstrap's per-seed instance id and the kernel boot counter, so a reboot,
#: a reset or a clone always yields a different token.
GUEST_INCARNATION_CODE = r"""
def guest_token():
    try:
        boot = open('/proc/sys/kernel/random/boot_id').read().strip()
        start = open('/proc/1/stat').read().rsplit(')', 1)[1].split()[19]
        return {'boot_id': boot, 'init_starttime': start}
    except FileNotFoundError:
        pass
    key = ('/proc/registry/HKEY_LOCAL_MACHINE/SYSTEM/CurrentControlSet/Control/'
           'Session Manager/Memory Management/PrefetchParameters/BootId')
    count = int.from_bytes(open(key, 'rb').read()[:4], 'little')
    instance = open('/c/ProgramData/opencuria/instance-id').read().strip()
    return {'boot_id': 'windows-%s-%d' % (instance[:64], count),
            'init_starttime': str(count)}
"""


#: Isolated homes the runner generates inside the guest (never on this host).
_ISOLATED_HOME = re.compile(re.escape(GUEST_TMP) + "/opencuria-agent-home-[0-9a-f]{32}")


@dataclass(frozen=True)
class ProcessLaunch:
    """A guest process stream to start: argv, environment and supervision.

    ``control_path`` makes the stream managed: a durable guest supervisor in
    that directory fences it against ``expected_token`` (the guest incarnation
    it was started in) and outlives runner restarts. ``process_profile`` with
    ``isolated_home`` runs it as an isolated agent or credential-free helper.
    """

    command: list[str]
    workdir: str | None = None
    #: Carries the agent's authentication variables: never part of a repr.
    env: dict[str, str] | None = field(default=None, repr=False)
    control_path: str | None = None
    expected_token: dict[str, str] | None = None
    process_profile: ProcessProfile | None = None
    isolated_home: str | None = None


TOKEN_PROBE_CODE = (
    "import json\n" + GUEST_INCARNATION_CODE + "print(json.dumps(guest_token()))\n"
)


# Executed inside the guest. flock serializes publish/fork with durable close.
# An isolated agent gets a minimal HOME/PATH and its explicit environment over
# stdin. Values never appear in argv, durable control JSON, or logs.
MANAGED_CODE = (
    r"""
import fcntl, json, os, re, shutil, signal, subprocess, sys, time
"""
    + GUEST_INCARNATION_CODE
    + f"""
WINDOWS_AGENT_PATH = {WINDOWS_AGENT_PATH!r}
WINDOWS_SYSTEM_ENV = {WINDOWS_SYSTEM_ENV!r}
AGENT_PATH = {ISOLATED_AGENT_PATH!r}
CODEX_PATH = {ISOLATED_CODEX_PATH!r}
"""
    + r"""
path, action = sys.argv[1:3]
os.umask(0o077)
os.makedirs(path, mode=0o700, exist_ok=True)
def save(name, value):
    temp = path + '/' + name + '.tmp'
    with open(temp, 'w') as f:
        json.dump(value, f); f.flush(); os.fsync(f.fileno())
    os.replace(temp, path + '/' + name)
    fd = os.open(path, os.O_DIRECTORY); os.fsync(fd); os.close(fd)
def stat(pid):
    try:
        text = open('/proc/%s/stat' % pid).read().rsplit(')', 1)[1].split()
        return {'state': text[0], 'pgid': int(text[2]),
                'sid': int(text[3]), 'starttime': text[19]}
    except (FileNotFoundError, ProcessLookupError):
        return None
def members(pgid):
    result = []
    for pid in os.listdir('/proc'):
        if pid.isdigit():
            s = stat(pid)
            if s and s['pgid'] == pgid and s['state'] != 'Z':
                result.append(int(pid))
    return result
def cleanup_home(identity):
    home = identity.get('isolated_home')
    if (isinstance(home, str) and
            re.fullmatch(r'/tmp/opencuria-agent-home-[0-9a-f]{32}', home) and
            os.path.isdir(home) and not os.path.islink(home)):
        shutil.rmtree(home)
token = guest_token()
boot = token['boot_id']
lock = open(path + '/lock', 'a')
fcntl.flock(lock, fcntl.LOCK_EX)
if action == 'start':
    config = json.loads(sys.argv[3])
    if config.get('expected_token') != token:
        sys.exit(125)
    if os.path.exists(path + '/closed') or os.path.exists(path + '/identity'):
        sys.exit(125)
    if os.getsid(0) != os.getpid(): os.setsid()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    isolated = config.get('isolated_agent')
    if isolated:
        if os.environ.get('OPENCURIA_ISOLATED_AGENT') != '1': sys.exit(125)
        os.environ.pop('OPENCURIA_ISOLATED_AGENT', None)
        home = isolated.get('home')
        if (not isinstance(home, str) or
                not re.fullmatch(r'/tmp/opencuria-agent-home-[0-9a-f]{32}', home)):
            sys.exit(125)
        if config.get('env') != {}: sys.exit(125)
        config_root = isolated.get('config_root')
        if (
            not isinstance(config_root, str)
            or not config_root.startswith('/')
            or '\x00' in config_root
            or any(part in ('', '.', '..') for part in config_root.split('/')[1:])
            or not all(c.isascii() and (c.isalnum() or c in '/_.-') for c in config_root)
        ):
            sys.exit(125)
        header = bytearray()
        while len(header) < 4:
            chunk = os.read(0, 4 - len(header))
            if not chunk: sys.exit(125)
            header.extend(chunk)
        length = int.from_bytes(header, 'big')
        if length == 0 or length > 262144: sys.exit(125)
        raw = bytearray()
        while len(raw) < length:
            chunk = os.read(0, min(65536, length - len(raw)))
            if not chunk: sys.exit(125)
            raw.extend(chunk)
        explicit = json.loads(bytes(raw).decode('utf-8'))
        if not isinstance(explicit, dict): sys.exit(125)
        profile = isolated.get('profile', 'claude')
        if profile not in ('claude', 'codex', 'helper'): sys.exit(125)
        allowed = {
            'ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CONFIG_DIR',
            'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_AGENT_SDK_VERSION',
            'CLAUDE_CODE_SDK_READS_SESSION_STATE',
            'CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS', 'DISABLE_UPDATES',
            'DISABLE_TELEMETRY', 'DISABLE_ERROR_REPORTING',
            'CLAUDE_CODE_DISABLE_AUTO_MEMORY', 'CLAUDE_CODE_FORK_SUBAGENT',
            'CLAUDE_CODE_ENABLE_TASKS', 'DISABLE_AUTOUPDATER',
            'CLAUDE_CODE_DISABLE_NON_ESSENTIAL_MODEL_CALLS',
            'CLAUDE_CODE_DISABLE_NON_ESSENTIAL_TRAFFIC',
            'ENABLE_CLAUDEAI_MCP_SERVERS',
            'CLAUDE_CODE_ENABLE_FINE_GRAINED_TOOL_STREAMING',
            'CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH',
            'CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS', 'MAX_CONCURRENT_SUBAGENTS',
        }
        desktop_env = {'DISPLAY': ':1', 'XAUTHORITY': '/root/.Xauthority'}
        allowed.update(desktop_env)
        if profile == 'codex': allowed = {'CODEX_HOME', 'OPENCURIA_CODEX_API_KEY', *desktop_env}
        if profile == 'helper': allowed = set()
        if any(not isinstance(k, str) or k not in allowed or
               not isinstance(v, str) or len(v) > 8192 or '\x00' in v
               for k, v in explicit.items()): sys.exit(125)
        desktop_keys = set(explicit) & desktop_env.keys()
        if desktop_keys and (desktop_keys != desktop_env.keys() or
                any(explicit[key] != value for key, value in desktop_env.items())):
            sys.exit(125)
        if profile == 'claude':
            auth_keys = set(explicit) & {'ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN'}
            if len(auth_keys) != 1 or any(not explicit[key].strip() for key in auth_keys):
                sys.exit(125)
        if profile != 'helper':
            prefix = config_root.rstrip('/') + '/'
            config_key = 'CODEX_HOME' if profile == 'codex' else 'CLAUDE_CONFIG_DIR'
            config_dir = explicit.get(config_key)
            if not isinstance(config_dir, str) or not config_dir.startswith(prefix): sys.exit(125)
            parts = config_dir[len(prefix):].split('/')
            session_re = r'(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[A-Za-z0-9_-]{1,40}-[0-9a-f]{12})'
            if (len(parts) not in (2, 3) or not re.fullmatch(session_re, parts[0]) or
                    parts[1] != 'config' or
                    (len(parts) == 3 and not re.fullmatch(r'resume-[0-9a-f]{16}', parts[2]))):
                sys.exit(125)
            if profile == 'codex':
                if not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', parts[0]):
                    sys.exit(125)
                if 'OPENCURIA_CODEX_API_KEY' in explicit and not explicit['OPENCURIA_CODEX_API_KEY'].strip():
                    sys.exit(125)
            if profile == 'claude':
                fixed = {
                    'CLAUDE_CODE_ENTRYPOINT': 'sdk-py',
                    'CLAUDE_AGENT_SDK_VERSION': '0.2.201',
                    'CLAUDE_CODE_SDK_READS_SESSION_STATE': '1',
                    'CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS': '1',
                    'DISABLE_UPDATES': '1', 'DISABLE_TELEMETRY': '1',
                    'DISABLE_ERROR_REPORTING': '1', 'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
                    'CLAUDE_CODE_FORK_SUBAGENT': '0', 'CLAUDE_CODE_ENABLE_TASKS': '0',
                }
                if any(explicit.get(key) != value for key, value in fixed.items()): sys.exit(125)
                flags = ('DISABLE_AUTOUPDATER', 'CLAUDE_CODE_DISABLE_NON_ESSENTIAL_MODEL_CALLS',
                         'CLAUDE_CODE_DISABLE_NON_ESSENTIAL_TRAFFIC', 'ENABLE_CLAUDEAI_MCP_SERVERS',
                         'CLAUDE_CODE_ENABLE_FINE_GRAINED_TOOL_STREAMING')
                if any(explicit.get(key) not in ('0', '1') for key in flags if key in explicit):
                    sys.exit(125)
                limits = ('CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH',
                          'CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS', 'MAX_CONCURRENT_SUBAGENTS')
                if any(not explicit[key].isdigit() or len(explicit[key]) > 3 or
                       int(explicit[key]) > 128 for key in limits if key in explicit):
                    sys.exit(125)
            current = '/'
            for component in config_root.strip('/').split('/') + parts:
                current = os.path.join(current, component)
                try: os.lstat(current)
                except OSError: sys.exit(125)
                if os.path.islink(current) or not os.path.isdir(current): sys.exit(125)
        expected_path = CODEX_PATH if profile == 'codex' else AGENT_PATH
        if isolated.get('path') != expected_path: sys.exit(125)
        try: os.mkdir(home, 0o700)
        except FileExistsError: pass
        if os.path.islink(home) or not os.path.isdir(home): sys.exit(125)
        os.chmod(home, 0o700)
        child_env = {'PATH': expected_path, 'HOME': home}
        if sys.platform in ('cygwin', 'msys'):
            # Windows guests: native agents also need the system directories
            # (PowerShell, cmd) and machine variables, and Claude Code runs its
            # Bash tool in MSYS2. The isolated home is their user profile, as
            # HOME is on Linux guests.
            child_env['PATH'] += WINDOWS_AGENT_PATH
            system = {k.upper(): v for k, v in os.environ.items()}
            child_env.update({k: system[k] for k in WINDOWS_SYSTEM_ENV if k in system})
            profile_dir = subprocess.run(['/usr/bin/cygpath', '-w', home], capture_output=True,
                                         text=True, check=True).stdout.strip()
            for sub in ('AppData/Roaming', 'AppData/Local'):
                os.makedirs(home + '/' + sub, mode=0o700, exist_ok=True)
            child_env.update(USERPROFILE=profile_dir,
                             APPDATA=profile_dir + '\\AppData\\Roaming',
                             LOCALAPPDATA=profile_dir + '\\AppData\\Local')
            if profile == 'claude':
                child_env['CLAUDE_CODE_GIT_BASH_PATH'] = 'C:\\msys64\\usr\\bin\\bash.exe'
        child_env.update(explicit)
    else:
        child_env = dict(os.environ, **config['env'])
    pid = os.getpid(); identity = stat(pid)
    identity.update(pid=pid, boot_id=boot, init_starttime=token['init_starttime'])
    if isolated: identity['isolated_home'] = home
    save('identity', identity)
    # Child inherits the anchored group, but not the supervisor's TERM handler.
    try:
        child = subprocess.Popen(sys.argv[4:], cwd=config['workdir'] or None,
                                 env=child_env,
                                 preexec_fn=lambda: signal.signal(
                                     signal.SIGTERM, signal.SIG_DFL))
    except Exception:
        if isolated: cleanup_home(identity)
        sys.exit(125)
    fcntl.flock(lock, fcntl.LOCK_UN)
    if not isolated:
        # Only isolated agent SDK streams read stdin.
        os.close(0)
    code = child.wait()
    # Keep the identity anchor alive while any descendants still own the group.
    while True:
        while any(p != pid for p in members(pid)):
            time.sleep(.05)
        # Serialize natural anchor exit with close's identity-check/signals.
        # Without this gate the PGID could be reused during close's TERM grace.
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not any(p != pid for p in members(pid)):
            cleanup_home(identity)
            sys.exit(code)
        fcntl.flock(lock, fcntl.LOCK_UN)
elif action == 'close':
    save('closed', True)
    if not os.path.exists(path + '/identity'):
        # No publish is possible after this tombstone, even for a late transport.
        sys.exit(0)
    identity = json.load(open(path + '/identity'))
    if (identity['boot_id'] != boot or
            identity.get('init_starttime', token['init_starttime'])
            != token['init_starttime']):
        sys.exit(0)
    pid = identity['pid']; current = stat(pid)
    group = members(identity['pgid'])
    if not group:
        cleanup_home(identity)
        sys.exit(0)
    if not current or any(
            current[k] != identity[k] for k in ('starttime','sid','pgid')):
        sys.exit(126)  # Identity uncertain: never kill a reused PID/group.
    os.killpg(identity['pgid'], signal.SIGTERM)
    time.sleep(.2)
    # The anchor ignores TERM and still owns the group identity until KILL.
    current = stat(pid)
    if current and all(current[k] == identity[k] for k in ('starttime','sid','pgid')):
        try: os.killpg(identity['pgid'], signal.SIGKILL)
        except ProcessLookupError: pass
    elif members(identity['pgid']):
        sys.exit(126)
    for _ in range(100):
        if not members(identity['pgid']):
            cleanup_home(identity)
            sys.exit(0)
        time.sleep(.05)
    sys.exit(126)
else:
    sys.exit(127)
"""
)


def validate_guest_token(token: object) -> dict[str, str]:
    """Validate non-secret physical guest incarnation evidence."""
    if not is_dict(token) or set(token) != {"boot_id", "init_starttime"}:
        raise ValueError("Invalid managed guest token")
    boot_id, init_starttime = token["boot_id"], token["init_starttime"]
    if not (
        isinstance(boot_id, str)
        and isinstance(init_starttime, str)
        and 0 < len(boot_id) <= 128
        and 0 < len(init_starttime) <= 128
        and init_starttime.isdigit()
    ):
        raise ValueError("Invalid managed guest token")
    return {"boot_id": boot_id, "init_starttime": init_starttime}


def managed_argv(
    launch: ProcessLaunch, *, config_root: str = ISOLATED_AGENT_CONFIG_ROOT
) -> list[str]:
    """Build an opaque argv launch with the predetermined durable control path."""
    if launch.process_profile is not None:
        return managed_isolated_argv(launch, config_root=config_root)
    return [
        "setsid",
        "--wait",
        "python3",
        "-u",
        "-c",
        MANAGED_CODE,
        _control_path(launch),
        "start",
        json.dumps(
            {
                "workdir": launch.workdir,
                "env": launch.env or {},
                "isolated_agent": None,
                "expected_token": validate_guest_token(launch.expected_token),
            }
        ),
        *launch.command,
    ]


def managed_isolated_argv(
    launch: ProcessLaunch, *, config_root: str = ISOLATED_AGENT_CONFIG_ROOT
) -> list[str]:
    """Build the isolated agent supervisor without secret values in argv."""
    _validate_isolated_launch(launch)
    process_profile = launch.process_profile or "agent"
    profile = "claude"
    if launch.env is not None or process_profile != "agent":
        isolated_agent_env(
            launch.env, config_root=config_root, process_profile=process_profile
        )
        profile, config_root = isolated_agent_profile(
            launch.env or {}, config_root, process_profile=process_profile
        )
    config_root = validate_config_root(config_root)
    config = {
        "workdir": launch.workdir,
        "env": {},
        "isolated_agent": {
            "home": launch.isolated_home,
            "path": ISOLATED_CODEX_PATH if profile == "codex" else ISOLATED_AGENT_PATH,
            "profile": profile,
            "config_root": config_root,
        },
        "expected_token": validate_guest_token(launch.expected_token),
    }
    return [
        "env",
        "OPENCURIA_ISOLATED_AGENT=1",
        "setsid",
        "--wait",
        "python3",
        "-u",
        "-c",
        MANAGED_CODE,
        _control_path(launch),
        "start",
        json.dumps(config),
        *launch.command,
    ]


def _control_path(launch: ProcessLaunch) -> str:
    """Return the durable control directory a managed launch requires."""
    if not launch.control_path:
        raise ValueError("Managed streams require a control path")
    return launch.control_path


def _validate_isolated_launch(launch: ProcessLaunch) -> None:
    """Require the runner-generated home, a NUL-free argv and an absolute workdir."""
    home = launch.isolated_home
    if home is None or not _ISOLATED_HOME.fullmatch(home):
        raise ValueError("Invalid isolated agent home")
    if not launch.command or any(
        not argument or "\x00" in argument for argument in launch.command
    ):
        raise ValueError("Invalid isolated agent command")
    workdir = launch.workdir
    if workdir is None or not workdir.startswith("/") or "\x00" in workdir:
        raise ValueError("Invalid isolated agent workdir")


def managed_close_argv(control_path: str) -> list[str]:
    """Return the fenced close command; nonzero means closure is unverified."""
    return ["python3", "-u", "-c", MANAGED_CODE, control_path, "close"]
