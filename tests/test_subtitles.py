import re

import pytest

from polyvox import format_srt, format_vtt
from polyvox.output import CUE_LINE_CHARS, CUE_LINES, format_transcript, write_output

CLOCK = r"(\d\d+):(\d\d):(\d\d)[.,](\d{3})"


def segment(words, **extra):
    words = [{"text": t, "start": s, "end": e} for t, s, e in words]
    return {
        "start": words[0]["start"],
        "end": words[-1]["end"],
        "len": words[-1]["end"] - words[0]["start"],
        "text": " ".join(w["text"] for w in words),
        "speaker": "UNKNOWN",
        "words": words,
        **extra,
    }


def document(*segments, diarization=False):
    return {
        "segments": list(segments),
        "language": "en",
        "metadata": {"diarization": diarization, "include_words": True},
    }


def cues(text):
    """Independent strict reader: index, timing line, then nonblank text lines."""
    result = []
    for number, block in enumerate(text.removeprefix("WEBVTT\n\n").split("\n\n")[:-1], 1):
        index, timing, *lines = block.split("\n")
        assert index == str(number)
        match = re.fullmatch(f"{CLOCK} --> {CLOCK}", timing)
        assert match and lines and all(lines)
        h, m, s, ms, h2, m2, s2, ms2 = map(int, match.groups())
        start, end = h * 3600 + m * 60 + s + ms / 1000, h2 * 3600 + m2 * 60 + s2 + ms2 / 1000
        result.append((start, end, lines))
    return result


def test_exact_documents():
    result = document(segment([("Hello", 3661.2345, 3662), ("there.", 3662, 3663.5)]))
    assert format_srt(result) == "1\n01:01:01,234 --> 01:01:03,500\nHello there.\n\n"
    assert format_vtt(result) == "WEBVTT\n\n1\n01:01:01.234 --> 01:01:03.500\nHello there.\n\n"


def test_empty_transcript():
    assert format_srt(document()) == ""
    assert format_vtt(document()) == "WEBVTT\n\n"


@pytest.mark.parametrize("render", [format_srt, format_vtt])
def test_long_segments_split_on_word_times(render):
    words = [(f"word{i:03d}", i * 0.4, i * 0.4 + 0.3) for i in range(60)]
    result = cues(render(document(segment(words, speaker="SPEAKER_00"), diarization=True)))
    assert len(result) > 1
    starts, position = {round(w[1], 3): w[0] for w in words}, []
    for start, end, lines in result:
        assert 0 < end - start <= 7
        assert len(lines) <= CUE_LINES and all(len(line) <= CUE_LINE_CHARS for line in lines)
        text = " ".join(lines)
        assert text.startswith("SPEAKER_00: " + starts[start])
        position += text.removeprefix("SPEAKER_00: ").split()
    assert position == [w[0] for w in words]


def test_slow_speech_splits_by_duration():
    words = [("a", 0, 1), ("b", 3, 4), ("c", 6.5, 7.5)]
    assert [(s, e) for s, e, _ in cues(format_srt(document(segment(words))))] == [
        (0, 4),
        (6.5, 7.5),
    ]


def test_short_cues_are_held_but_never_cover_the_next():
    first, second = segment([("Yes.", 1, 1.08)]), segment([("No.", 1.5, 1.5)])
    assert [(s, e) for s, e, _ in cues(format_vtt(document(first, second)))] == [
        (1, 1.5),
        (1.5, 2.5),
    ]


def test_overlapping_channels_are_labelled_and_ordered():
    long = [(f"left{i:02d}", i * 0.5, i * 0.5 + 0.4) for i in range(20)]
    result = document(
        segment(long, channel=0, speaker="SPEAKER_00"),
        segment([("right", 2, 2.1)], channel=1, speaker="SPEAKER_00"),
        diarization=True,
    )
    parsed = cues(format_srt(result))
    assert [c[0] for c in parsed] == sorted(c[0] for c in parsed)
    # Held for readability although the other channel keeps talking.
    assert (2, 3, ["CH1 SPEAKER_00: right"]) in parsed
    assert parsed[0][2][0].startswith("CH0 SPEAKER_00: left00")
    result["metadata"]["diarization"] = False
    assert "CH1: right" in format_vtt(result) and "SPEAKER" not in format_vtt(result)


def test_markup_and_framing_are_escaped():
    words = [("<b>R&D</b>", 0, 1), ("a-->b", 1, 2), ("x\n\n9\r\n\x00y", 2, 3), ("{\\an8}", 3, 4)]
    result = document(segment(words))
    vtt, srt = format_vtt(result), format_srt(result)
    assert "&lt;b&gt;R&amp;D&lt;/b&gt; a--&gt;b x 9 y" in vtt
    assert "<b>" not in srt and "{\\" not in srt
    assert srt.count("-->") == vtt.count("-->") == len(cues(srt)) == len(cues(vtt)) == 1
    visible = " ".join(cues(srt)[0][2]).replace("\u200b", "")
    assert visible == "<b>R&D</b> a-->b x 9 y {\\an8}"


def test_words_are_required():
    plain = document(segment([("Hello", 0, 1)]))
    del plain["segments"][0]["words"]
    with pytest.raises(ValueError, match="include_words"):
        format_srt(plain)


def test_transcript_lines_name_channels():
    line = format_transcript([segment([("Hi", 0, 1)], channel=1)])
    assert line == "[0-1 CH1 UNKNOWN] Hi"


def test_files_are_staged_together(tmp_path):
    import json

    result = document(segment([("Hello", 0, 1)]))
    paths = [tmp_path / name for name in ("a.json", "a.txt", "a.srt", "a.vtt")]
    write_output(result, *map(str, paths), json_words=False)
    written = json.loads(paths[0].read_text())
    assert "words" not in written["segments"][0] and "include_words" not in written["metadata"]
    assert paths[2].read_text() == format_srt(result)
    assert paths[3].read_text() == format_vtt(result)
    # An unrenderable transcript must leave every existing file alone.
    broken = document(segment([("New", 0, 1)]))
    del broken["segments"][0]["words"]
    with pytest.raises(ValueError):
        write_output(broken, *map(str, paths))
    assert "Hello" in paths[0].read_text()
    assert len(list(tmp_path.iterdir())) == 4
