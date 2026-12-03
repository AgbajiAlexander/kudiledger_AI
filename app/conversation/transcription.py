"""Offline transcription contract. The application does not mount an audio route."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol
from unicodedata import category, normalize


MAX_AUDIO_BYTES = 512 * 1024
MAX_AUDIO_MS = 30_000
MEDIA_TYPES = frozenset({"audio/wav", "audio/webm", "audio/ogg", "audio/mp4"})
LANGUAGES = frozenset({"en-NG", "pcm-NG"})


class TranscriptionStatus(StrEnum):
    OK = "OK"
    INVALID_INPUT = "INVALID_INPUT"
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    UNSUPPORTED_LANGUAGE = "UNSUPPORTED_LANGUAGE"
    PROVIDER_DISABLED = "PROVIDER_DISABLED"
    TRANSCRIPTION_FAILED = "TRANSCRIPTION_FAILED"


@dataclass(frozen=True)
class TranscriptionRequest:
    audio: bytes = field(repr=False)
    media_type: str
    duration_ms: int
    language: str


@dataclass(frozen=True)
class TranscriptionResult:
    status: TranscriptionStatus
    model: str
    simulated: bool
    language: str | None = None
    duration_ms: int | None = None
    audio_bytes: int | None = None
    text: str | None = field(default=None, repr=False)


class Transcriber(Protocol):
    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult: ...


def normalize_transcript(value):
    if type(value) is not str or len(value) > 500:
        raise ValueError("Invalid transcript")
    if any(category(char).startswith("C") or category(char) in {"Zl", "Zp"} for char in value):
        raise ValueError("Invalid transcript")
    text = " ".join(normalize("NFC", value).split())
    if not text or len(text) > 500:
        raise ValueError("Invalid transcript")
    return text


@dataclass(frozen=True)
class MockTranscriber:
    """Returns a synthetic fixture. The declared media type is a contract, not a decode."""

    fixture: str | None = field(default="I spent two hundred naira on transport", repr=False)

    def transcribe(self, request):
        def result(status, **metadata):
            return TranscriptionResult(status, "offline-mock-v1", simulated=True, **metadata)

        if (type(request) is not TranscriptionRequest or type(request.audio) is not bytes
                or not 1 <= len(request.audio) <= MAX_AUDIO_BYTES
                or type(request.duration_ms) is not int or not 1 <= request.duration_ms <= MAX_AUDIO_MS):
            return result(TranscriptionStatus.INVALID_INPUT)
        if type(request.media_type) is not str or request.media_type not in MEDIA_TYPES:
            return result(TranscriptionStatus.UNSUPPORTED_FORMAT)
        if type(request.language) is not str or request.language not in LANGUAGES:
            return result(TranscriptionStatus.UNSUPPORTED_LANGUAGE)
        metadata = {"language": request.language, "duration_ms": request.duration_ms,
                    "audio_bytes": len(request.audio)}
        try:
            text = normalize_transcript(self.fixture)
        except ValueError:
            return result(TranscriptionStatus.TRANSCRIPTION_FAILED, **metadata)
        return result(TranscriptionStatus.OK, text=text, **metadata)


def transcribe(request, *, provider="mock"):
    """Run only the local, fixture-backed implementation in this slice."""
    if provider != "mock":
        return TranscriptionResult(TranscriptionStatus.PROVIDER_DISABLED, "disabled", simulated=False)
    return MockTranscriber().transcribe(request)
