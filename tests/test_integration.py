"""Acceptance against actual native ASR and diarization, without gated model access."""

import base64
import io
import json
import os
import wave
from array import array
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from polyvox import Engine, Settings, Transcriber
from polyvox.api import create_app
from polyvox.errors import InvalidMedia


def configured(tmp_path):
    if os.environ.get("RUN_INTEGRATION") != "1":
        pytest.skip("Set RUN_INTEGRATION=1 after installing the runtime and both models")
    settings = replace(Settings.from_env(), temp_dir=str(tmp_path), retries=0)
    settings.check()
    return settings


def validate_segments(segments, diarization, audio):
    assert segments
    text = " ".join(s["text"] for s in segments).lower()
    assert "country" in text and "ask" in text
    if diarization:
        assert any(s["speaker"].startswith("SPEAKER_") for s in segments)
    else:
        assert all(s["speaker"] == "UNKNOWN" for s in segments)
    for s in segments:
        assert s["len"] == pytest.approx(s["end"] - s["start"])
        assert ("audio" in s) is audio
        if audio:
            with wave.open(io.BytesIO(base64.b64decode(s["audio"]["data"], validate=True))) as clip:
                assert clip.getnchannels() == 1 and clip.getframerate() == 16000
                assert clip.getnframes() / 16000 == pytest.approx(s["len"], abs=0.0001)


@pytest.mark.integration
@pytest.mark.parametrize("fmt", ["json", "jsonl", "sse"])
@pytest.mark.parametrize("diarization", [False, True])
@pytest.mark.parametrize("audio", [False, True])
def test_real_primary_api_all_structured_modes(tmp_path, sample, fmt, diarization, audio):
    settings = replace(configured(tmp_path), device="cpu")
    api = create_app(settings).test_client()
    with sample.open("rb") as source:
        response = api.post(
            f"/transcribe?format={fmt}&diarization={str(diarization).lower()}&include_audio={str(audio).lower()}",
            data={"file": (source, "jfk.wav")},
        )
    assert response.status_code == 200, response.text
    spec = yaml.safe_load(Path("openapi.yaml").read_text())
    if fmt == "json":
        result = response.json
        Draft202012Validator(
            {"$ref": "#/components/schemas/Transcript", "components": spec["components"]}
        ).validate(result)
        segments = result["segments"]
    else:
        events = [
            json.loads(line[6:] if fmt == "sse" else line)
            for line in response.text.splitlines()
            if line.startswith("data: ") or (fmt == "jsonl" and line)
        ]
        assert events[-1]["type"] == "complete", events
        validator = Draft202012Validator(
            {"$ref": "#/components/schemas/StreamEvent", "components": spec["components"]}
        )
        for event in events:
            validator.validate(event)
        updates = [e for e in events if e["type"] == "segment"]
        assert [e["id"] for e in updates] == list(range(len(updates)))
        assert all(e["final"] for e in updates)
        assert events[-1]["segment_count"] == len(updates)
        segments = [e["segment"] for e in updates]
        result = events[-1]
    assert result["metadata"]["single_pass"]
    assert result["metadata"]["diarization"] is diarization
    assert result["metadata"]["include_audio"] is audio
    validate_segments(segments, diarization, audio)
    response.close()
    assert not list(tmp_path.iterdir())


@pytest.mark.integration
@pytest.mark.parametrize("diarization", [False, True])
def test_real_text_stream_and_invalid_media_recovery(tmp_path, sample, diarization):
    api = create_app(replace(configured(tmp_path), device="cpu")).test_client()
    bad = api.post("/transcribe?format=json", data={"file": (io.BytesIO(b"broken"), "bad.wav")})
    assert bad.status_code == 422
    with sample.open("rb") as source:
        response = api.post(
            "/transcribe",
            data={"file": (source, "jfk.wav"), "diarization": str(diarization).lower()},
        )
    assert response.status_code == 200
    assert "country" in response.text.lower()
    assert response.text.endswith("# complete\n")
    assert ("SPEAKER_" in response.text) if diarization else ("UNKNOWN" in response.text)
    response.close()
    assert not list(tmp_path.iterdir())


@pytest.mark.integration
def test_real_duration_limit(tmp_path, sample):
    settings = replace(configured(tmp_path), device="cpu", max_duration=1)
    with pytest.raises(InvalidMedia):
        Transcriber(settings).transcribe(sample)


@pytest.mark.integration
def test_live_library_emits_combined_segments_before_end_of_audio(tmp_path, sample):
    settings = replace(configured(tmp_path), device="cpu", diarization=True, include_audio=True)
    segments = []
    early = False
    with Engine(settings) as engine, wave.open(str(sample), "rb") as source:
        while pcm := source.readframes(2560):
            batch = engine.push_pcm16(pcm)
            if batch and source.tell() < source.getnframes():
                early = True
            segments.extend(batch)
        segments.extend(engine.finish())
    assert early, "No combined segment was available before the audio ended"
    validate_segments(segments, True, True)


@pytest.mark.integration
@pytest.mark.parametrize("fmt", ["json", "jsonl", "sse"])
def test_real_word_times(tmp_path, sample, fmt):
    api = create_app(replace(configured(tmp_path), device="cpu")).test_client()
    with sample.open("rb") as source:
        response = api.post(
            f"/transcribe?format={fmt}&include_words=true", data={"file": (source, "jfk.wav")}
        )
    if fmt == "json":
        segments = response.json["segments"]
    else:
        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith(("{", "data: "))
        ]
        assert events[-1]["type"] == "complete", events
        segments = [e["segment"] for e in events if e["type"] == "segment"]
    validate_segments(segments, False, False)
    for s in segments:
        assert " ".join(w["text"] for w in s["words"]) == s["text"]
        assert s["words"][0]["start"] == s["start"] and s["words"][-1]["end"] == s["end"]
        times = [t for w in s["words"] for t in (w["start"], w["end"])]
        assert times == sorted(times)


def stereo_call(sample, path, lag_seconds=2):
    """One speaker per channel; the second starts while the first is still talking."""
    with wave.open(str(sample)) as source:
        left = array("h", source.readframes(source.getnframes()))
    silence = array("h", bytes(2 * 16000 * lag_seconds))
    channels = [left + silence, silence + left]
    frames = array("h", bytes(4 * len(channels[0])))
    frames[0::2], frames[1::2] = channels
    for name, count, data in (
        ("call.wav", 2, frames),
        ("left.wav", 1, channels[0]),
        ("right.wav", 1, channels[1]),
    ):
        with wave.open(str(path / name), "wb") as target:
            target.setnchannels(count)
            target.setsampwidth(2)
            target.setframerate(16000)
            target.writeframes(data.tobytes())


@pytest.mark.integration
@pytest.mark.parametrize("diarization", [False, True])
def test_real_channels_match_isolated_transcripts(tmp_path, sample, diarization):
    media, work = tmp_path / "media", tmp_path / "work"
    media.mkdir()
    work.mkdir()
    stereo_call(sample, media)
    service = Transcriber(replace(configured(work), device="cpu", diarization=diarization))
    options = {"include_words": True, "include_audio": True}
    result = service.transcribe(media / "call.wav", per_channel=True, **options)
    segments = result["segments"]
    assert [s["start"] for s in segments] == sorted(s["start"] for s in segments)
    for channel, name in enumerate(("left.wav", "right.wav")):
        own = [
            {k: v for k, v in s.items() if k != "channel"}
            for s in segments
            if s["channel"] == channel
        ]
        validate_segments(own, diarization, True)
        assert own == service.transcribe(media / name, **options)["segments"]
    first = [s for s in segments if s["channel"] == 0]
    second = [s for s in segments if s["channel"] == 1]
    assert any(a["start"] < b["end"] and b["start"] < a["end"] for a in first for b in second)
    assert not list(work.iterdir())


@pytest.mark.integration
@pytest.mark.parametrize("fmt", ["srt", "vtt"])
def test_real_subtitles(tmp_path, sample, fmt):
    api = create_app(replace(configured(tmp_path), device="cpu")).test_client()
    with sample.open("rb") as source:
        response = api.post(
            f"/transcribe?format={fmt}&diarization=true", data={"file": (source, "jfk.wav")}
        )
    assert response.status_code == 200, response.text
    assert "SPEAKER_00: " in response.text and "country" in response.text
    assert response.text.startswith("WEBVTT\n\n1\n" if fmt == "vtt" else "1\n")
    bad = api.post(f"/transcribe?format={fmt}", data={"file": (io.BytesIO(b"broken"), "x.wav")})
    assert bad.status_code == 422 and bad.json["error"] == "invalid_media"


@pytest.mark.hardware
def test_requested_accelerator_is_actually_used(tmp_path, sample):
    if os.environ.get("RUN_HARDWARE") != "1":
        pytest.skip("Set RUN_HARDWARE=1 with DEVICE selecting the accelerator")
    settings = replace(
        Settings.from_env(), temp_dir=str(tmp_path), retries=0, cpu_fallback=False, diarization=True
    )
    assert settings.device != "cpu"
    with Transcriber(settings).stream(sample) as stream:
        events = list(stream)
    assert events[-1]["type"] == "complete", events
    assert events[-1]["metadata"]["device"] == settings.device
    validate_segments([e["segment"] for e in events if e["type"] == "segment"], True, False)
