"""The upstream of a local process the proxy tests forward to."""

from __future__ import annotations

import asyncio

from apps.harness.access.base import WorkspaceByteStream
from apps.mobile_apps.gateway_protocol import BackendAddress
from apps.mobile_apps.realtime.proxy import Upstream
from tests.apps.mobile_apps.conftest import SocketStream

APP = "/ws/app-backends/7b0c4f1e-3c39-4d4e-8f1e-111111111111"


def upstream_for(port: int, address: BackendAddress | None = None) -> Upstream:
    async def open_stream() -> WorkspaceByteStream:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        return SocketStream(reader, writer)

    return Upstream(
        open_stream=open_stream,
        port=port,
        address=address or BackendAddress("api", 80),
        app_path=APP,
    )
