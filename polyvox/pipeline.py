"""Decode files once, then feed the same PCM engine used by library sessions."""

import json
import math
import time
import wave
from pathlib import Path

from .config import Settings
from .engine import CHUNK_FRAMES, ChannelEngine, Engine
from .errors import BackendFailure, InvalidMedia, JobTimeout
from .process import run_command

# Exclude playlists, even when their contents are uploaded as audio.
FORMATS = "wav,mp3,flac,ogg,mov,matroska,webm,aac,asf,aiff"


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise JobTimeout("Processing deadline exceeded")
    return seconds


def decode_audio(source: Path, target: Path, settings: Settings, deadline: float):
    """Normalize to 16 kHz PCM16: mono, or every source channel with per_channel."""
    restrictions = ["-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS]
    try:
        raw = run_command(
            [
                settings.ffprobe_bin,
                "-v",
                "error",
                *restrictions,
                *(["-select_streams", "a:0"] if settings.per_channel else []),
                "-show_entries",
                "format=duration" + (":stream=channels" if settings.per_channel else ""),
                "-of",
                "json",
                str(source),
            ],
            min(30, remaining(deadline)),
        )
        probe = json.loads(raw)
        duration = float(probe.get("format", {}).get("duration", 0))
        channels = 1
        if settings.per_channel:
            channels = int((probe.get("streams") or [{}])[0].get("channels", 0))
            if channels < 1:
                raise InvalidMedia("Cannot decode a supported audio stream")
            if channels > settings.max_channels:
                raise InvalidMedia(
                    f"Audio has {channels} channels; "
                    f"MAX_CHANNELS allows at most {settings.max_channels}"
                )
        # Each channel is transcribed, so the limit covers their combined duration.
        limit = settings.max_duration / channels
        subject = "Combined channel audio" if channels > 1 else "Audio"
        if not math.isfinite(duration) or duration > limit:
            raise InvalidMedia(f"{subject} exceeds MAX_DURATION")
        run_command(
            [
                settings.ffmpeg_bin,
                "-nostdin",
                "-v",
                "error",
                "-y",
                *restrictions,
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-vn",
                "-t",
                str(limit + 1),
                "-ar",
                "16000",
                "-ac",
                str(channels),
                "-c:a",
                "pcm_s16le",
                str(target),
            ],
            remaining(deadline),
        )
        with wave.open(str(target), "rb") as audio:
            seconds = audio.getnframes() / audio.getframerate()
        if seconds <= 0 or seconds > limit:
            raise InvalidMedia(f"{subject} is empty or exceeds MAX_DURATION")
    except (BackendFailure, ValueError, wave.Error, KeyError) as exc:
        raise InvalidMedia("Cannot decode a supported audio stream") from exc


def transcribe(source: Path, directory: Path, settings: Settings, emit=None) -> dict:
    deadline = time.monotonic() + settings.job_timeout
    audio = directory / "audio.wav"
    decode_audio(source, audio, settings, deadline)
    segments = []
    count = 0
    # Full JSON collects results; event streams retain only bounded pending words/audio.
    with (
        wave.open(str(audio), "rb") as decoded,
        ChannelEngine(settings, channels=decoded.getnchannels())
        if settings.per_channel
        else Engine(settings) as engine,
    ):

        def publish(batch):
            nonlocal count
            for segment in batch:
                if emit is None:
                    segments.append(segment)
                else:
                    emit({"type": "segment", "id": count, "final": True, "segment": segment})
                count += 1

        while pcm := decoded.readframes(CHUNK_FRAMES):
            remaining(deadline)
            publish(engine.push_pcm16(pcm))
        publish(engine.finish())
        remaining(deadline)
        return {
            "segments": segments,
            "segment_count": count,
            "language": engine.language,
            "metadata": engine.metadata,
        }
