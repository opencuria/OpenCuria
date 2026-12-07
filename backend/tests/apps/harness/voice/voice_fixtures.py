"""A speech provider double for the voice service tests."""

from __future__ import annotations

from typing import Any

from typing_extensions import override

from apps.harness.voice.provider import VoiceAccount, VoiceProvider

#: A recording request body as the clients send it.
Recording = dict[str, Any]


class ScriptedVoiceProvider(VoiceProvider):
    """Answer every transcription with one result and record the calls."""

    def __init__(self, result: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.result: dict[str, Any] = result or {"text": ""}
        self.calls: list[tuple[VoiceAccount, str, bytes, str]] = []

    @override
    async def transcribe(
        self, account: VoiceAccount, model: str, audio: bytes, mime_type: str
    ) -> dict[str, Any]:
        self.calls.append((account, model, audio, mime_type))
        return self.result
