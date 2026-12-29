"""Workspace-local TCP relay program and its target validation."""

from __future__ import annotations

import ipaddress
import re

#: Static workspace-local TCP relay: resolves DNS *inside* the workspace
#: and connects ``host:port``, optionally upgrading to TLS with default
#: certificate verification and ``server_hostname`` SNI.  Runs via the
#: same process transport (``TCP_RELAY_ARGV + [host, port, tls,
#: server_hostname]``); stdio is the raw byte stream, stderr carries the
#: relay error line on failure.  No host shell connect happens anywhere.
#: The relay sees every byte it carries, so server-side credentials never
#: travel through it (the backend reaches OAuth MCP servers itself).
TCP_RELAY_CODE = """\
import socket, ssl, sys

def _fail(msg):
    sys.stderr.write("relay-error: " + msg + "\\n")
    sys.stderr.flush()
    sys.exit(1)

if len(sys.argv) != 6:
    _fail("usage: relay host port tls server_hostname")
host = sys.argv[2]
try:
    port = int(sys.argv[3])
except ValueError:
    _fail("invalid port")
if not 1 <= port <= 65535:
    _fail("port out of range")
tls = sys.argv[4] == "1"
server_hostname = sys.argv[5] or None
try:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
except socket.gaierror as exc:
    _fail("dns failed: %s" % (exc,))
if not infos:
    _fail("dns returned no addresses")
last = None
raw = None
for family, socktype, proto, _canon, sockaddr in infos:
    try:
        raw = socket.socket(family, socktype, proto)
        raw.settimeout(15)
        raw.connect(sockaddr)
        last = None
        break
    except OSError as exc:
        last = exc
        try:
            raw.close()
        except OSError:
            pass
        raw = None
if raw is None:
    _fail("connect failed: %s" % (last,))
try:
    raw.settimeout(None)
    if tls:
        ctx = ssl.create_default_context()
        try:
            conn = ctx.wrap_socket(raw, server_hostname=server_hostname or host)
        except Exception as exc:
            raw.close()
            _fail("tls failed: %s" % (exc,))
    else:
        conn = raw
    fdin = sys.stdin.buffer
    fdout = sys.stdout.buffer
    import os as _os
    import select
    stdin_fd = fdin.fileno()
    stdin_eof = False
    conn_write_closed = False
    # Full-duplex: stdin EOF only half-closes the server direction —
    # the socket stays open for reading until the server sends EOF.
    # Conversely a server EOF ends the relay (pending stdin bytes were
    # already forwarded when select reported both sides readable).
    while True:
        wait_for_stdin = [] if stdin_eof else [stdin_fd]
        r, _w, _x = select.select(wait_for_stdin + [conn], [], [])
        if stdin_fd in r:
            try:
                chunk = _os.read(stdin_fd, 65536)
            except OSError as exc:
                _fail("stdin read failed: %s" % (exc,))
            if not chunk:
                stdin_eof = True
                if not conn_write_closed:
                    try:
                        conn.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    conn_write_closed = True
                # Fall through: still drain the server reply below and
                # keep looping on the socket alone until server EOF.
            else:
                try:
                    conn.sendall(chunk)
                except OSError as exc:
                    _fail("send failed: %s" % (exc,))
        if conn in r:
            try:
                data = conn.recv(65536)
            except OSError as exc:
                _fail("recv failed: %s" % (exc,))
            if not data:
                break
            try:
                fdout.write(data)
                fdout.flush()
            except OSError:
                break
except BrokenPipeError:
    pass
except Exception as exc:
    _fail("relay failed: %s" % (exc,))
finally:
    try:
        conn.close()
    except Exception:
        pass
"""

#: Isolated mode (``-I``): no PYTHON* environment, no user site-packages and
#: no working directory on ``sys.path``, so files in the workspace (for
#: example a repository's ``socket.py`` or ``ssl.py``) cannot replace the
#: relay's modules.
TCP_RELAY_ARGV = ("/usr/bin/python3", "-I", "-u", "-c", TCP_RELAY_CODE, "--")
_TCP_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,253}[A-Za-z0-9])?$")


def _is_ip_address(value: str) -> bool:
    """Whether *value* is an IPv4 or IPv6 address literal."""
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def needs_dns(host: str) -> bool:
    """Whether connecting to *host* asks a name server."""
    return host != "localhost" and not _is_ip_address(host)


def validate_stream_host(host: str) -> str:
    """Validate a TCP relay host (DNS name, IPv4/IPv6, or workspace-localhost)."""
    cleaned = (host or "").strip()
    if not cleaned or len(cleaned) > 255 or "\x00" in cleaned or "\n" in cleaned:
        raise ValueError(f"Invalid stream host: {host!r}")
    if cleaned in ("localhost", "127.0.0.1", "::1") or _is_ip_address(cleaned):
        return cleaned
    if not _TCP_HOST_RE.match(cleaned):
        raise ValueError(f"Invalid stream host: {host!r}")
    return cleaned


def _port_number(port: object) -> int | None:
    """Return *port* as an integer (JSON number or digit string), else None."""
    if isinstance(port, bool) or not isinstance(port, (int, float, str)):
        return None
    try:
        return int(port)
    except (OverflowError, ValueError):
        return None


def validate_stream_port(port: object) -> int:
    """Validate a TCP relay port (1..65535)."""
    number = _port_number(port)
    if number is None or not 1 <= number <= 65535:
        raise ValueError(f"Invalid stream port: {port!r}")
    return number
