"""Per-channel transcription: identity, ordering, limits, and provider compatibility."""

import base64
import io
import json
import shutil
import time
import wave
from array import array
from dataclasses import replace
from pathlib import Path

import pytest
from test_pipeline import ASR, Diarizer

from polyvox import ChannelEngine, Engine
from polyvox.errors import BackendFailure, ConfigurationError, InvalidMedia
from polyvox.pipeline import decode_audio
from polyvox.providers import Word

SECOND = 16000


def interleave(*channels):
    return array("h", [value for frame in zip(*channels, strict=True) for value in frame]).tobytes()


def scripted(*scripts):
    """Successive factory calls yield channels that commit words at given push numbers."""
    remaining = iter(scripts)

    class Scripted(ASR):
        def __init__(self, settings):
            super().__init__(settings)
            self.script = dict(next(remaining))
            self.count = 0

        def push(self, samples):
            self.count += 1
            return self.script.get(self.count, [])

        def finish(self):
            return self.script.get("finish", [])

    return Scripted


def run(engine, seconds):
    silence = interleave(*[[0] * SECOND] * engine.channels)
    pushed = [engine.push_pcm16(silence) for _ in range(seconds)]
    return pushed, engine.finish()


def test_channels_keep_simultaneous_speech_and_global_order(settings):
    factory = scripted(
        {3: [Word(0, 1, "left"), Word(2, 3, "again")]},
        {3: [Word(0.5, 2.5, "right")]},
    )
    with ChannelEngine(settings, channels=2, asr_factory=factory) as engine:
        pushed, final = run(engine, 3)
        segments = sum(pushed, []) + final
        assert [(s["channel"], s["start"], s["text"]) for s in segments] == [
            (0, 0, "left"),
            (1, 0.5, "right"),
            (0, 2, "again"),
        ]
        assert segments[1]["start"] < segments[0]["end"]
        assert engine.segment_count == 3
        assert engine.metadata["per_channel"] and engine.metadata["channels"] == 2
        assert engine.metadata["channel_languages"] == ["en", "en"]


def test_segment_waits_until_other_channels_cannot_precede_it(settings):
    factory = scripted({1: [Word(0.5, 1, "early")]}, {3: [Word(0.2, 0.4, "first")]})
    with ChannelEngine(settings, channels=2, asr_factory=factory) as engine:
        pushed, final = run(engine, 3)
        assert pushed[:2] == [[], []]
        assert [s["text"] for s in sum(pushed, []) + final] == ["first", "early"]


def test_committed_until_streams_past_a_silent_channel(settings):
    class Committing(scripted({1: [Word(0.5, 1, "now")]}, {})):
        @property
        def committed_until(self):
            return self.count * 1.0

    with ChannelEngine(settings, channels=2, asr_factory=Committing) as engine:
        pushed, final = run(engine, 2)
        assert [s["text"] for s in pushed[0]] == ["now"]
        assert final == []


def test_broken_commitment_fails_instead_of_misordering(settings):
    class Lying(
        scripted({1: [Word(0.8, 1, "late")], 2: [Word(1, 2, "x")]}, {2: [Word(0, 1, "y")]})
    ):
        @property
        def committed_until(self):
            return self.count * 1.0

    with (
        ChannelEngine(settings, channels=2, asr_factory=Lying) as engine,
        pytest.raises(BackendFailure, match="committed_until"),
    ):
        run(engine, 2)


@pytest.mark.parametrize("diarization", [False, True])
def test_channel_audio_labels_and_diarization_are_per_channel(settings, diarization):
    diarizers = []

    def diarizer(config):
        diarizers.append(Diarizer(config))
        return diarizers[-1]

    config = replace(settings, include_audio=True, include_words=True, diarization=diarization)
    with ChannelEngine(config, channels=2, asr_factory=ASR, diarizer_factory=diarizer) as engine:
        segments = engine.push_pcm16(interleave([111] * SECOND, [-222] * SECOND)) + engine.finish()
    assert len(diarizers) == (2 if diarization else 0)
    for channel, value in enumerate((111, -222)):
        own = [s for s in segments if s["channel"] == channel]
        assert [s["speaker"] for s in own] == (
            ["SPEAKER_00", "SPEAKER_01"] if diarization else ["UNKNOWN"]
        )
        for segment in own:
            with wave.open(io.BytesIO(base64.b64decode(segment["audio"]["data"]))) as clip:
                assert clip.getnchannels() == 1
                assert set(array("h", clip.readframes(clip.getnframes()))) == {value}
            assert segment["words"]


def test_mono_is_one_channel(settings):
    with ChannelEngine(settings, channels=1, asr_factory=ASR) as engine:
        segments = engine.push_pcm16(b"\0\0" * SECOND) + engine.finish()
    assert [s["channel"] for s in segments] == [0]


def test_custom_providers_load_per_channel_and_fork_shares(settings):
    created, closed = [], []

    class Plain(ASR):
        def __init__(self, config):
            super().__init__(config)
            created.append(self)

        def close(self):
            closed.append(self)

    with ChannelEngine(settings, channels=2, asr_factory=Plain):
        assert len(created) == 2
    assert closed == created[::-1]
    created.clear()
    closed.clear()
    forks = []

    class Forking(Plain):
        def fork(self):
            forks.append(self)
            return ASR(None)

    with ChannelEngine(settings, channels=2, asr_factory=Forking):
        assert len(created) == 1 and forks == created
    assert closed == created


def test_partial_initialization_closes_earlier_channels(settings):
    opened = []

    def factory(config):
        if opened:
            raise BackendFailure("second channel failed")
        opened.append(ASR(config))
        return opened[0]

    with pytest.raises(BackendFailure):
        ChannelEngine(settings, channels=2, asr_factory=factory)
    assert opened[0].closed


def test_channel_limits_cover_combined_work(settings):
    with pytest.raises(InvalidMedia, match="MAX_CHANNELS"):
        ChannelEngine(settings, channels=3, asr_factory=ASR)
    pcm = interleave([1] * SECOND, [1] * SECOND)
    with (
        ChannelEngine(replace(settings, max_duration=1.5), channels=2, asr_factory=ASR) as engine,
        pytest.raises(InvalidMedia, match="MAX_DURATION"),
    ):
        engine.push_pcm16(pcm)
    # One clip fits the budget; both channels together do not.
    budget = replace(settings, include_audio=True, max_audio_bytes=60000)
    with ChannelEngine(budget, channels=1, asr_factory=ASR) as engine:
        assert engine.push_pcm16(b"\0\0" * SECOND)
    with (
        ChannelEngine(budget, channels=2, asr_factory=ASR) as engine,
        pytest.raises(InvalidMedia, match="MAX_AUDIO_BYTES"),
    ):
        engine.push_pcm16(pcm)
    with ChannelEngine(settings, channels=2, asr_factory=ASR) as engine:
        for bad in (b"\0\0", b"\0" * (SECOND * 4 + 4)):
            with pytest.raises(ValueError, match="interleaved"):
                engine.push_pcm16(bad)


def test_mono_engine_rejects_per_channel(settings):
    with pytest.raises(ConfigurationError, match="ChannelEngine"):
        Engine(replace(settings, per_channel=True), asr_factory=ASR)


@pytest.mark.parametrize("channels", [0, 9])
def test_max_channels_is_bounded(settings, channels):
    with pytest.raises(ConfigurationError, match="max_channels"):
        replace(settings, max_channels=channels)


def write_wav(path, *channels):
    with wave.open(str(path), "wb") as target:
        target.setnchannels(len(channels))
        target.setsampwidth(2)
        target.setframerate(SECOND)
        target.writeframes(interleave(*channels))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_decode_preserves_channels_only_when_requested(settings, tmp_path):
    source, target = tmp_path / "in.wav", tmp_path / "out.wav"
    write_wav(source, [1000] * SECOND, [-3000] * SECOND)
    deadline = time.monotonic() + 30
    decode_audio(source, target, settings, deadline)
    with wave.open(str(target)) as audio:
        assert audio.getnchannels() == 1
    separate = replace(settings, per_channel=True)
    decode_audio(source, target, separate, deadline)
    with wave.open(str(target)) as audio:
        samples = array("h", audio.readframes(audio.getnframes()))
    assert set(samples[0::2]) == {1000} and set(samples[1::2]) == {-3000}
    with pytest.raises(InvalidMedia, match="Combined channel audio"):
        decode_audio(source, target, replace(separate, max_duration=1.5), deadline)
    write_wav(source, *[[1] * SECOND] * 3)
    with pytest.raises(InvalidMedia, match="3 channels"):
        decode_audio(source, target, separate, deadline)
    decode_audio(source, target, settings, deadline)  # Mixed mode still accepts any layout.


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_file_pipeline_reports_channels(settings, tmp_path, monkeypatch):
    from polyvox import engine, pipeline

    monkeypatch.setattr(engine, "create_provider", lambda kind, config: ASR(config))
    source = tmp_path / "in.wav"
    write_wav(source, [1] * 4000, [2] * 4000)
    config = replace(settings, per_channel=True)
    result = pipeline.transcribe(source, Path(tmp_path), config)
    assert {s["channel"] for s in result["segments"]} == {0, 1}
    assert result["metadata"]["channels"] == 2
    json.dumps(result)
