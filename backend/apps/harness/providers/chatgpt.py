"""
ChatGPT Codex provider adapter (OAuth, Responses API SSE streaming).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from typing import Any

import httpx
import structlog

from . import _streaming, _transport
from ._lowering import content_text, pdf_file_part, project_openai_tool_schema
from .base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolSchema,
)
from .chatgpt_events import ResponsesEventParser
from .chatgpt_oauth import CODEX_API_ENDPOINT

log = structlog.get_logger(__name__)

USER_AGENT = "opencuria"
RECONNECT_MESSAGE = (
    "ChatGPT authorization expired. Reconnect ChatGPT in organization settings."
)


class ChatGPTAdapter(ProviderAdapter):
    """LLM provider adapter for ChatGPT Plus/Pro via Codex OAuth."""

    name = "chatgpt"

    def __init__(
        self,
        credentials: dict[str, Any],
        *,
        fresh_credentials: Callable[..., Awaitable[dict[str, Any]]],
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """Create an adapter backed by OAuth credentials.

        Args:
            credentials: Dict with ``access``, ``refresh``, ``expires``,
                ``account_id``, and optional ``residency``.
            fresh_credentials: Central account-scoped OAuth coordinator.
            client: Optional shared httpx client (mainly for tests).
        """
        self._credentials = dict(credentials)
        self._fresh_credentials = fresh_credentials
        self._client = client

    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """Stream a chat completion via Codex Responses SSE.

        Yields:
            Incremental :class:`Delta` objects (text, reasoning, tool calls,
            usage, finish reason).

        Raises:
            ProviderAuthError: On HTTP 401 or plan usage errors.
            ProviderRateLimitError: On HTTP 429.
            ProviderHeaderTimeoutError: When headers do not arrive in time.
            ProviderStreamTimeoutError: When the SSE stream goes idle.
            ProviderTimeoutError: On network or total-request timeouts.
            ProviderResponseError: On other HTTP errors or malformed SSE.
        """
        options = opts or ChatOptions()
        self._credentials = dict(await self._fresh_credentials())
        payload = self._build_payload(model, messages, tools, options)
        headers = self._build_headers()
        timeout = _streaming.httpx_stream_timeout(options)
        logger = log.bind(provider=self.name, model=model)
        deadline = _streaming.stream_deadline(options)

        try:
            if self._client is not None:
                async for delta in self._stream_request(
                    self._client,
                    payload,
                    headers,
                    timeout,
                    options,
                    deadline,
                ):
                    yield delta
            else:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async for delta in self._stream_request(
                        client,
                        payload,
                        headers,
                        timeout,
                        options,
                        deadline,
                    ):
                        yield delta
        except ProviderAuthError:
            logger.warning("provider_auth_error")
            raise
        except ProviderRateLimitError:
            logger.warning("provider_rate_limit_error")
            raise
        except ProviderTimeoutError:
            logger.warning("provider_timeout")
            raise
        except ProviderResponseError:
            logger.warning("provider_response_error")
            raise
        except httpx.HTTPError as exc:
            mapped = _transport.map_httpx_error(
                exc, provider=self.name, label="ChatGPT"
            )
            if isinstance(mapped, ProviderTimeoutError):
                logger.warning("provider_timeout")
            else:
                logger.warning("provider_http_error")
            raise mapped from exc

    def _build_headers(self) -> dict[str, str]:
        """Build Codex request headers from stored credentials."""
        headers = {
            "Authorization": f"Bearer {self._credentials.get('access', '')}",
            "Content-Type": "application/json",
            "originator": "opencuria",
            "User-Agent": USER_AGENT,
        }
        account_id = self._credentials.get("account_id")
        if account_id:
            headers["ChatGPT-Account-Id"] = str(account_id)
        residency = self._credentials.get("residency")
        if residency:
            headers["x-openai-internal-codex-residency"] = str(residency)
        return headers

    def _build_payload(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions,
    ) -> dict[str, Any]:
        """Build the Responses API request payload.

        Note: the Codex Responses API exposes no ``temperature`` knob —
        only ``reasoning.effort``, so ``temperature`` is a no-op on
        ``chatgpt/*``.
        """
        instructions, input_items = self._convert_messages(messages)
        payload: dict[str, Any] = {
            "model": model,
            "input": input_items,
            "store": False,
            "stream": True,
            "include": ["reasoning.encrypted_content"],
            "reasoning": {
                "effort": (opts.reasoning_effort or "medium").strip() or "medium",
                "summary": "auto",
            },
        }
        if instructions:
            payload["instructions"] = instructions
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": project_openai_tool_schema(tool.parameters),
                    "strict": False,
                }
                for tool in tools
            ]
        return payload

    @staticmethod
    def _message_content_block(
        content: str | list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        """Convert harness content (text, images, PDF files) to input items.

        Text becomes ``input_text``, ``image_url`` parts ``input_image`` and
        canonical PDF ``file`` parts (see :mod:`apps.harness.media.attachments`)
        ``input_file`` items; unknown file MIMEs are dropped.
        """
        if content is None:
            return [{"type": "input_text", "text": ""}]
        if isinstance(content, str):
            return [{"type": "input_text", "text": content}]
        blocks: list[dict[str, Any]] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            file_data = pdf_file_part(part)
            if file_data is not None:
                _, file_url, filename = file_data
                blocks.append(
                    {
                        "type": "input_file",
                        "filename": filename,
                        "file_data": file_url,
                    }
                )
                continue
            part_type = part.get("type")
            if part_type in ("text", "input_text", "output_text"):
                text = part.get("text")
                if isinstance(text, str):
                    blocks.append({"type": "input_text", "text": text})
                continue
            url = ChatGPTAdapter._image_part_url(part)
            if url:
                blocks.append({"type": "input_image", "image_url": url})
                continue
        if not blocks:
            blocks.append({"type": "input_text", "text": ""})
        return blocks

    @staticmethod
    def _image_part_url(part: dict[str, Any]) -> str | None:
        """Return the data URL of an image part, or None.

        Handles canonical ``image_url`` parts as well as already-lowered
        ``input_image`` items (``image_url`` or ``url`` refs).
        """
        part_type = part.get("type")
        if part_type == "image_url":
            ref = part.get("image_url")
            url = ref.get("url") if isinstance(ref, dict) else ref
            return url if isinstance(url, str) and url else None
        if part_type == "input_image":
            ref = part.get("image_url", part.get("url"))
            url = ref.get("url") if isinstance(ref, dict) else ref
            return url if isinstance(url, str) and url else None
        return None

    @staticmethod
    def _tool_output_items(
        content: str | list[dict[str, Any]] | None,
    ) -> str | list[dict[str, Any]]:
        """Lower tool output to a Responses ``function_call_output`` value.

        Plain string output stays a string.
        List content with images/PDFs becomes
        ``[{"type": "input_text", ...}, {"type": "input_image", ...},
        {"type": "input_file", ...}]`` so tool media reaches the model;
        media-less lists collapse back to their text.
        """
        if content is None or isinstance(content, str):
            return content or ""
        text = content_text(content)
        images: list[dict[str, Any]] = []
        files: list[dict[str, Any]] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            url = ChatGPTAdapter._image_part_url(part)
            if url:
                images.append({"type": "input_image", "image_url": url})
                continue
            file_data = pdf_file_part(part)
            if file_data is not None:
                _, file_url, filename = file_data
                files.append(
                    {
                        "type": "input_file",
                        "filename": filename,
                        "file_data": file_url,
                    }
                )
        if not images and not files:
            return text
        items: list[dict[str, Any]] = []
        if text:
            items.append({"type": "input_text", "text": text})
        items.extend(images)
        items.extend(files)
        return items

    @staticmethod
    def _tool_arguments(call: dict[str, Any]) -> str:
        """Return authoritative function-call arguments as a JSON string.

        Mirrors OpenCode ``ProviderShared.encodeJson``: dict input is
        serialized, strings pass through verbatim.
        """
        function = call.get("function", call)
        if not isinstance(function, dict):
            function = {}
        arguments = function.get("arguments", call.get("arguments", ""))
        if isinstance(arguments, dict):
            return json.dumps(arguments)
        return str(arguments if isinstance(arguments, str) else "")

    def _convert_messages(
        self,
        messages: list[LLMMessage],
    ) -> tuple[str, list[dict[str, Any]]]:
        """Split system prompts into instructions and convert input items."""
        system_parts: list[str] = []
        input_items: list[dict[str, Any]] = []

        for message in messages:
            if message.role == "system":
                text = content_text(message.content)
                if text:
                    system_parts.append(text)
                continue

            if message.role == "user":
                input_items.append(
                    {
                        "type": "message",
                        "role": "user",
                        "content": self._message_content_block(message.content),
                    }
                )
                continue

            if message.role == "assistant":
                if message.tool_calls:
                    # Replay assistant text *before* the function_call
                    # items (provider order: text precedes the tool call
                    # in the streamed turn).
                    text = content_text(message.content)
                    if text:
                        input_items.append(
                            {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": text}],
                            }
                        )
                    for call in message.tool_calls:
                        function = call.get("function", call)
                        if not isinstance(function, dict):
                            function = {}
                        call_id = str(call.get("id", call.get("call_id", "")) or "")
                        if not call_id:
                            # OpenCode requires call_id; without one the
                            # replay would be rejected, so fall back to a
                            # best-effort id derived from name/index.
                            fallback = (
                                function.get("name", call.get("name", "")) or "tool"
                            )
                            call_id = f"{fallback}-{len(input_items)}"
                        input_items.append(
                            {
                                "type": "function_call",
                                "call_id": call_id,
                                "name": function.get("name", call.get("name", "")),
                                "arguments": ChatGPTAdapter._tool_arguments(call),
                            }
                        )
                    # NOTE: reasoning replay gap — LLMMessage carries no
                    # providerMetadata/item ids, so reasoning parts cannot be
                    # replayed as encrypted reasoning items under
                    # store:false (openai-responses.ts filters reasoning
                    # without encrypted_content). No fake replay is sent.
                    continue
                text = content_text(message.content)
                if text:
                    input_items.append(
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    )
                continue

            if message.role == "tool":
                # Images ride inside function_call_output (Responses API
                # accepts multimodal output parts); the text part keeps
                # the tool output so non-image providers stay text-only.
                output_items = self._tool_output_items(message.content)
                call_id = str(message.tool_call_id or "")
                if not call_id:
                    # OpenCode requires call_id; keep a best-effort id so
                    # an empty call_id is never sent on the wire.
                    call_id = f"tool-{len(input_items)}"
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": output_items,
                    }
                )

        return "\n".join(system_parts), input_items

    async def _stream_request(
        self,
        client: httpx.AsyncClient,
        payload: dict[str, Any],
        headers: dict[str, str],
        timeout: httpx.Timeout,
        options: ChatOptions,
        deadline: float | None,
        *,
        _auth_retry: bool = True,
    ) -> AsyncIterator[Delta]:
        """Open one SSE stream with header and chunk idle timeouts."""
        stream_cm = client.stream(
            "POST",
            CODEX_API_ENDPOINT,
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        closed = False
        try:
            header_timeout = _streaming.effective_timeout(
                options.header_timeout_seconds, deadline
            )
            try:
                if header_timeout is None:
                    response = await stream_cm.__aenter__()
                else:
                    response = await asyncio.wait_for(
                        stream_cm.__aenter__(), timeout=header_timeout
                    )
            except TimeoutError as exc:
                raise _streaming.header_or_total_timeout(
                    provider=self.name,
                    label="ChatGPT",
                    deadline=deadline,
                    total_timeout=options.timeout_seconds,
                    waited=header_timeout,
                ) from exc
            if response.status_code == 401 and _auth_retry:
                # Close the rejected response before awaiting the coordinator.
                await stream_cm.__aexit__(None, None, None)
                closed = True
                rejected = headers.get("Authorization", "").removeprefix("Bearer ")
                self._credentials = dict(
                    await self._fresh_credentials(
                        rejected_access_token=rejected, force=True
                    )
                )
                async for delta in self._stream_request(
                    client,
                    payload,
                    self._build_headers(),
                    timeout,
                    options,
                    deadline,
                    _auth_retry=False,
                ):
                    yield delta
                return
            async for delta in self._parse_stream(
                response,
                chunk_timeout=options.chunk_timeout_seconds,
                deadline=deadline,
                total_timeout=options.timeout_seconds,
            ):
                yield delta
        finally:
            if not closed:
                with suppress(Exception):
                    await stream_cm.__aexit__(None, None, None)

    async def _parse_stream(
        self,
        response: httpx.Response,
        *,
        chunk_timeout: float | None = None,
        deadline: float | None = None,
        total_timeout: float | None = None,
    ) -> AsyncIterator[Delta]:
        """Validate HTTP status and parse Responses SSE events."""
        if response.status_code >= 400:
            headers, body = await _transport.read_error_body(response)
            if response.status_code == 401:
                raise ProviderAuthError(
                    RECONNECT_MESSAGE,
                    provider=self.name,
                    status_code=response.status_code,
                    response_headers=headers,
                    response_body=body,
                    is_retryable=False,
                )
            raise _transport.status_error(
                response.status_code,
                headers,
                body,
                provider=self.name,
                label="ChatGPT",
                is_retryable=True if response.status_code == 429 else None,
            )

        parser = ResponsesEventParser(self.name)
        async for data in _streaming.iter_sse_data(
            response,
            provider=self.name,
            label="ChatGPT",
            chunk_timeout=chunk_timeout,
            deadline=deadline,
            total_timeout=total_timeout,
        ):
            delta = parser.parse(data)
            if delta is not None:
                yield delta
