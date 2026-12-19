"""Stable output and atomic replacement of individual files."""

import json
import math
import os
import re
import tempfile
import textwrap
from pathlib import Path

STREAM_FORMATS = ("text", "sse", "jsonl")
CUE_LINE_CHARS = 42
CUE_LINES = 2
CUE_SECONDS = 7.0
CUE_MIN_SECONDS = 1.0


def validate_output(output_format: str, settings):
    """One rule for the library, CLI, and HTTP API."""
    if output_format in ("json", "jsonl", "sse"):
        return
    if output_format != "text" and output_format not in SUBTITLES:
        raise ValueError("format must be text, json, sse, jsonl, srt, or vtt")
    for name in ("include_audio", "include_words"):
        if getattr(settings, name):
            raise ValueError(f"{name} requires json, jsonl, or sse")


def _label(segment: dict, speaker: bool) -> str:
    channel = [f"CH{segment['channel']}"] if "channel" in segment else []
    return " ".join(channel + ([segment.get("speaker", "UNKNOWN")] if speaker else []))


def format_transcript(segments: list[dict]) -> str:
    return "\n".join(
        f"[{s.get('start', 0)}-{s.get('end', 0)} {_label(s, True)}] {s.get('text', '').strip()}"
        for s in segments
    )


def _wrap(text: str) -> list[str]:
    return textwrap.wrap(text, CUE_LINE_CHARS, break_long_words=False, break_on_hyphens=False)


def _groups(words: list[dict], prefix: str):
    """Yield runs of (start, end, text) words that each fit one readable cue."""
    group = []
    for word in words:
        # Newlines or control characters inside a cue would corrupt its framing.
        text = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", word["text"]).split())
        if not text:
            continue
        if group:
            current = prefix + " ".join(item for _, _, item in group)
            if (
                (len(current) > CUE_LINE_CHARS and current[-1] in ".?!。？！")
                or word["end"] - group[0][0] > CUE_SECONDS
                or len(_wrap(f"{current} {text}")) > CUE_LINES
            ):
                yield group
                group = []
        group.append((word["start"], word["end"], text))
    if group:
        yield group


def _cues(result: dict) -> list[tuple[int, int, str]]:
    """Split segments at word boundaries into (start_ms, end_ms, text), ordered by start."""
    cues = []
    diarized = result.get("metadata", {}).get("diarization", False)
    for segment in result["segments"]:
        if "words" not in segment:
            raise ValueError("Subtitles need word times; transcribe with include_words=True")
        label = _label(segment, diarized)
        prefix = f"{label}: " if label else ""
        for group in _groups(segment["words"], prefix):
            start, end = round(group[0][0] * 1000), round(group[-1][1] * 1000)
            text = prefix + " ".join(item for _, _, item in group)
            cues.append((start, max(end, start + 1), text, segment.get("channel")))
    cues.sort(key=lambda cue: cue[0])
    # Hold very short cues long enough to read, without covering the same channel's
    # next cue. Cues from different channels may overlap, as the speech does.
    readable, following = [], {}
    for start, end, text, channel in reversed(cues):
        held = min(start + round(CUE_MIN_SECONDS * 1000), following.get(channel, math.inf))
        following[channel] = start
        readable.append((start, max(end, held), text))
    return readable[::-1]


def _timestamp(milliseconds: int, separator: str) -> str:
    seconds, milliseconds = divmod(milliseconds, 1000)
    return (
        f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
        f"{separator}{milliseconds:03d}"
    )


def _subtitles(result: dict, separator: str, escape) -> str:
    return "".join(
        f"{index}\n{_timestamp(start, separator)} --> {_timestamp(end, separator)}\n"
        + "\n".join(escape(line) for line in _wrap(text))
        + "\n\n"
        for index, (start, end, text) in enumerate(_cues(result), 1)
    )


def _escape_srt(text: str) -> str:
    # SRT has no escapes. A zero-width space keeps players from reading speech as
    # markup or timing while leaving the visible text unchanged.
    text = re.sub(r"<(?=[A-Za-z/])", "<\u200b", text)
    return text.replace("{\\", "{\u200b\\").replace("-->", "--\u200b>")


def _escape_vtt(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_srt(result: dict) -> str:
    """Render a complete transcript, made with include_words, as SubRip."""
    return _subtitles(result, ",", _escape_srt)


def format_vtt(result: dict) -> str:
    """Render a complete transcript, made with include_words, as WebVTT."""
    return "WEBVTT\n\n" + _subtitles(result, ".", _escape_vtt)


SUBTITLES = {"srt": format_srt, "vtt": format_vtt}


def write_output(
    result: dict,
    json_path: str | None = None,
    txt_path: str | None = None,
    srt_path: str | None = None,
    vtt_path: str | None = None,
    *,
    json_words: bool = True,
):
    """Stage every requested file before replacing any. json_words=False omits word times."""
    document = result
    if not json_words:
        document = {
            **result,
            "segments": [
                {key: value for key, value in segment.items() if key != "words"}
                for segment in result["segments"]
            ],
            "metadata": {k: v for k, v in result["metadata"].items() if k != "include_words"},
        }
    outputs = [
        (path, render)
        for path, render in (
            (json_path, lambda: json.dumps(document, indent=2, ensure_ascii=False)),
            (txt_path, lambda: format_transcript(result["segments"])),
            (srt_path, lambda: format_srt(result)),
            (vtt_path, lambda: format_vtt(result)),
        )
        if path is not None
    ]
    paths = [Path(path).resolve() for path, _ in outputs]
    if len(set(paths)) != len(paths):
        raise ValueError("Output paths must differ")
    payloads = [render() for _, render in outputs]
    staged = []
    try:
        for path, payload in zip(paths, payloads, strict=True):
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as file:
                staged.append(Path(file.name))
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
        for temporary, path in zip(staged, paths, strict=True):
            os.replace(temporary, path)
    finally:
        for path in staged:
            path.unlink(missing_ok=True)
