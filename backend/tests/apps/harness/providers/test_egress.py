"""Provider base URLs reach public hosts only, and responses stay bounded."""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from apps.harness.models.provider_accounts import ProviderConnection
from apps.harness.provider_accounts.validation import validate_credentials
from apps.harness.providers import egress
from apps.harness.providers._streaming import StreamContext
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderResponseError,
)
from apps.harness.providers.models_catalog import fetch_openrouter_models
from apps.harness.providers.openai_compatible import OpenAICompatibleAdapter
from apps.harness.providers.openrouter import OpenRouterAdapter
from apps.harness.voice.provider import (
    VoiceAccount,
    VoiceProvider,
    VoiceProviderError,
)
from common import public_egress

COMPLETION = {
    "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
}


def _discard_log(*_args: object, **_kwargs: object) -> None:
    """Keep the stub server's request log out of the test output."""


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Answer DNS from a table for both the public and the allowlist path."""
    table: dict[str, str] = {}

    def getaddrinfo(host, port, *args, **kwargs):
        if host not in table:
            raise OSError("unknown host")
        return [(2, 1, 6, "", (table[host], port))]

    monkeypatch.setattr(public_egress.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(egress.socket, "getaddrinfo", getaddrinfo)
    return table


@pytest.fixture
def model_server() -> Iterator[int]:
    """Local OpenAI-compatible server standing in for a self-hosted model."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length") or 0))
            body = json.dumps(COMPLETION).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        log_message = _discard_log

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port
    server.shutdown()
    thread.join(timeout=2)
    server.server_close()


def _messages() -> list[LLMMessage]:
    return [LLMMessage(role="user", content="hello")]


async def _complete(adapter: OpenAICompatibleAdapter) -> list[Delta]:
    return [delta async for delta in adapter.chat_stream("m", _messages(), [], None)]


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pw@api.example/v1",
        "https://api.example/v1?x=",
        "https://api.example/v1#x",
        "http://10.0.0.5:9200/_search",
        "http://169.254.169.254/latest",
        "http://[::ffff:127.0.0.1]/v1",
        "file:///etc/passwd",
    ],
)
def test_save_time_validation_rejects_ssrf_shapes(url: str) -> None:
    for provider in ("openrouter", "openai-compatible"):
        with pytest.raises(ValueError, match="base_url"):
            validate_credentials(
                provider, {"base_url": url}, None, {"base_url": url}, {"api_key": "k"}
            )


def test_operator_allowlist_admits_private_literals(settings) -> None:
    assert (
        egress.validate_provider_base_url(
            "http://10.0.0.5:11434/v1/", private_hosts=["10.0.0.5"]
        )
        == "http://10.0.0.5:11434/v1"
    )
    url = "http://10.0.0.5:11434/v1"
    with pytest.raises(ValueError, match="private or local"):
        validate_credentials(
            "openai-compatible", {"base_url": url}, None, {"base_url": url}, {}
        )
    settings.PROVIDER_PRIVATE_HOSTS = ["10.0.0.5"]
    validate_credentials(
        "openai-compatible", {"base_url": url}, None, {"base_url": url}, {}
    )


async def test_private_dns_answer_is_rejected_before_connecting(dns) -> None:
    dns["internal.example"] = "10.0.0.5"
    adapter = OpenAICompatibleAdapter("http://internal.example/v1")

    with pytest.raises(egress.ProviderEndpointError, match="private or local"):
        await _complete(adapter)


async def test_allowlisted_private_host_is_reached_pinned(
    dns, model_server: int
) -> None:
    dns["models.internal"] = "127.0.0.1"
    adapter = OpenAICompatibleAdapter(
        f"http://models.internal:{model_server}/v1", private_hosts=["Models.Internal"]
    )

    deltas = await _complete(adapter)

    assert [delta.text for delta in deltas] == ["hi"]


async def test_openrouter_requests_use_the_egress_policy(dns) -> None:
    dns["router.example"] = "127.0.0.1"
    adapter = OpenRouterAdapter("key", base_url="https://router.example/api/v1")

    stream = adapter.chat_stream("m", _messages(), [], None)
    with pytest.raises(egress.ProviderEndpointError):
        await anext(stream)


class _Chunks(httpx.AsyncByteStream, httpx.SyncByteStream):
    """Body without a content length, sent in fixed chunks."""

    def __init__(self, total: int, chunk: bytes = b" " * 65536) -> None:
        self.total = total
        self.chunk = chunk
        self.sent = 0

    def _chunks(self) -> Iterator[bytes]:
        while self.sent < self.total:
            self.sent += len(self.chunk)
            yield self.chunk

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks():
            yield chunk

    def __iter__(self) -> Iterator[bytes]:
        yield from self._chunks()


async def test_oversized_completion_body_is_rejected_while_reading() -> None:
    stream = _Chunks(egress.MAX_RESPONSE_BYTES * 4)
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=stream)
        )
    )
    adapter = OpenAICompatibleAdapter("https://api.example/v1", client=client)

    with pytest.raises(ProviderResponseError, match="exceeds"):
        await _complete(adapter)
    assert stream.sent <= egress.MAX_RESPONSE_BYTES + 65536


async def test_error_bodies_are_read_only_up_to_the_cap() -> None:
    stream = _Chunks(egress.MAX_ERROR_BYTES * 100, chunk=b"x" * 4096)
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500, stream=stream)
        )
    )
    adapter = OpenRouterAdapter("key", client=client)

    with pytest.raises(ProviderResponseError) as exc:
        async for _ in adapter.chat_stream("m", _messages(), [], None):
            pass
    assert stream.sent <= egress.MAX_ERROR_BYTES + 4096
    assert exc.value.response_body == "x" * 2000
    assert str(exc.value).endswith("x" * 500)


async def test_sse_line_without_newline_is_bounded() -> None:
    body = b"data: " + b"a" * (egress.MAX_SSE_LINE_BYTES + 10)
    adapter = OpenRouterAdapter("key")

    with pytest.raises(ProviderResponseError, match="SSE line exceeds"):
        async for _ in adapter._parse_stream(
            httpx.Response(200, stream=httpx.ByteStream(body)),
            StreamContext(
                adapter.name,
                "OpenRouter",
                ChatOptions(chunk_timeout_seconds=None),
                None,
            ),
        ):
            pass


def test_oversized_catalog_is_rejected() -> None:
    stream = _Chunks(egress.MAX_CATALOG_BYTES * 2)
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=stream)
        )
    )
    with pytest.raises(ProviderResponseError, match="exceeds"):
        fetch_openrouter_models(api_key="k", client=client)


def test_catalog_rejects_private_endpoints(dns) -> None:
    dns["catalog.example"] = "192.168.1.10"
    with pytest.raises(ProviderResponseError, match="private or local"):
        fetch_openrouter_models(api_key="k", base_url="https://catalog.example/api/v1")


async def test_voice_transcription_bounds_and_pins(dns) -> None:
    stream = _Chunks(egress.MAX_RESPONSE_BYTES * 2)
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=stream)
        )
    )
    account = VoiceAccount("openai-compatible", "k", "https://speech.example/v1")
    with pytest.raises(VoiceProviderError):
        await VoiceProvider(client).transcribe(account, "whisper", b"x", "audio/wav")

    dns["speech.internal"] = "10.1.2.3"
    private = VoiceAccount("openai-compatible", "k", "https://speech.internal/v1")
    with pytest.raises(VoiceProviderError, match="could not be reached"):
        await VoiceProvider().transcribe(private, "whisper", b"x", "audio/wav")


@pytest.mark.parametrize("provider", ["openrouter", "openai-compatible"])
def test_changing_base_url_requires_the_api_key_again(provider: str) -> None:
    existing = ProviderConnection(
        provider=provider, config={"base_url": "https://api.example/v1"}
    )
    secrets = {"api_key": "stored-key"}
    moved = {"base_url": "https://attacker.example/v1"}

    with pytest.raises(ValueError, match="api_key is required when base_url"):
        validate_credentials(
            provider, dict(moved), existing, dict(moved), dict(secrets)
        )

    validate_credentials(
        provider,
        {**moved, "api_key": "new-key"},
        existing,
        dict(moved),
        {"api_key": "new-key"},
    )
    # Other edits keep the stored key.
    same = {"base_url": "https://api.example/v1/"}
    validate_credentials(provider, {"label": "x"}, existing, dict(same), dict(secrets))


def test_the_client_type_names_exist_for_annotations_only() -> None:
    """No module can build an unpinned client through the owner's type names."""
    assert not hasattr(egress, "AsyncHttpClient")
    assert not hasattr(egress, "SyncHttpClient")
