"""The state directory as the last runner without versioned state files left it.

Written by the stores of commit 289158fe (dumped with ``sqlite3``): a result the
backend confirmed and one it did not, a credential sync and a recording that a hard
stop interrupted, a viewer with the input, and two streams.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

WORKSPACE = "00000000-0000-0000-0000-000000000001"
EPOCH = "00000000-0000-0000-0000-000000000009"
_FIRST = "00000000-0000-0000-0000-000000000002"
_SECOND = "00000000-0000-0000-0000-000000000003"


def _identity(operation_id: str, target: str, command: str) -> str:
    return (
        f'{{"task_id": "{operation_id}", "operation_id": "{operation_id}", '
        f'"attempt": 1, "target": "{target}", "runner_id": "runner", '
        f'"workspace_id": "{target}", "failure_event": "workspace:error", '
        f'"command": "{command}"}}'
    )


def _stopped(operation_id: str, target: str) -> str:
    return (
        f'{{"operation_id": "{operation_id}", "task_id": "{operation_id}", '
        f'"target": "{target}", "runner_id": "runner", "attempt": 1, '
        f'"workspace_id": "{target}", "execution_finished": true}}'
    )


_OPERATIONS = f"""
CREATE TABLE checkpoints (workspace_id TEXT PRIMARY KEY, incarnation TEXT, proof TEXT);
INSERT INTO checkpoints VALUES('{WORKSPACE}','{{"domain_uuid": "d"}}',
    '{{"event": "workspace:created", "operation_id": "told", "state": "running",
       "credentials_present": true}}');
CREATE TABLE operations (id TEXT PRIMARY KEY, fingerprint TEXT, identity TEXT,
    event TEXT, result TEXT, ack INTEGER DEFAULT 0);
INSERT INTO operations VALUES('told',
    'ca6fd4de0f7c06cf49e1dfcfd17433522c7f739c4e59fee8e52abe61a4ec832c',
    '{_identity("told", _FIRST, "task:stop_workspace")}',
    'workspace:stopped','{_stopped("told", _FIRST)}',1);
INSERT INTO operations VALUES('untold',
    '5e2029b57340c30b0f85f36947af51380d122e5d023303f5ca4b1184b16da9de',
    '{_identity("untold", _SECOND, "task:stop_workspace")}',
    'workspace:stopped','{_stopped("untold", _SECOND)}',0);
INSERT INTO operations VALUES('interrupted',
    '60d8f87bef23d86d5f0b0b5b3f72f0d07084734698821c7eb32731d0c8a56030',
    '{_identity("interrupted", WORKSPACE, "task:inject_credentials")}',NULL,NULL,0);
CREATE INDEX operations_pending ON operations(ack) WHERE result IS NOT NULL;
"""

_DESKTOP_LEASES = f"""
CREATE TABLE desktop_input (
    workspace_id TEXT PRIMARY KEY, lease_id TEXT,
    last_lease_id TEXT NOT NULL, fence INTEGER NOT NULL,
    user_generation INTEGER NOT NULL DEFAULT 0);
INSERT INTO desktop_input VALUES('{WORKSPACE}','viewer','viewer',1,1);
CREATE TABLE desktop_leases (
    lease_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
    instance_id TEXT NOT NULL, kind TEXT NOT NULL,
    owner_id TEXT NOT NULL, epoch TEXT NOT NULL,
    revision INTEGER NOT NULL, state TEXT NOT NULL,
    activated INTEGER NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL,
    activation_revision INTEGER NOT NULL DEFAULT 0,
    activation_target INTEGER NOT NULL DEFAULT 0,
    input_ended_revision INTEGER NOT NULL DEFAULT 0);
INSERT INTO desktop_leases VALUES('viewer','{WORKSPACE}','instance','viewer',
    'user:1','{EPOCH}',1,'held',1,11798222696.4,1,1,0);
INSERT INTO desktop_leases VALUES('agent','{WORKSPACE}','instance','computeruse',
    'run:1','{EPOCH}',1,'reserved',0,11798222696.4,0,0,0);
CREATE TABLE desktop_recordings (
    recording_id TEXT PRIMARY KEY, lease_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL, instance_id TEXT NOT NULL,
    owner_id TEXT NOT NULL, epoch TEXT NOT NULL,
    control_path TEXT NOT NULL, path TEXT NOT NULL,
    state TEXT NOT NULL, guest_token TEXT);
INSERT INTO desktop_recordings VALUES('recording','agent','{WORKSPACE}','instance',
    'run:1','{EPOCH}','/run/x','/tmp/recording.mp4','starting',
    '{{"boot_id": "b", "init_starttime": "1"}}');
CREATE INDEX lease_workspace_state ON desktop_leases(workspace_id,state);
CREATE INDEX lease_state_expiry ON desktop_leases(state,expires_at);
CREATE INDEX recording_owner_state ON desktop_recordings(lease_id,state);
CREATE INDEX recording_workspace_state ON desktop_recordings(workspace_id,state);
"""

_STREAM_INTENTS = f"""
CREATE TABLE ended_owners (lease_id TEXT PRIMARY KEY);
CREATE TABLE intents (
    connection_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    lease_id TEXT NOT NULL, epoch TEXT NOT NULL,
    control_path TEXT NOT NULL, state TEXT NOT NULL,
    guest_token TEXT);
INSERT INTO intents VALUES('active','{WORKSPACE}','instance','run:1','{EPOCH}',
    '/run/s1','active','{{"boot_id": "b", "init_starttime": "1"}}');
INSERT INTO intents VALUES('starting','{WORKSPACE}','instance','run:0','{EPOCH}',
    '/run/s2','starting',NULL);
CREATE INDEX intents_owner ON intents(lease_id);
CREATE INDEX intents_workspace ON intents(workspace_id, instance_id, state);
"""


def write_earlier_state(state_dir: Path) -> None:
    """Create the files of that state directory."""
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    (state_dir / "operations.lock").touch(mode=0o600)
    for name, script in (
        ("operations", _OPERATIONS),
        ("desktop_leases", _DESKTOP_LEASES),
        ("stream_intents", _STREAM_INTENTS),
    ):
        with closing(sqlite3.connect(state_dir / f"{name}.sqlite3")) as db, db:
            db.executescript(f"PRAGMA journal_mode=WAL; {script}")
