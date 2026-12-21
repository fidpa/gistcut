"""Unit tests for gistcut.py: reading subtitles, sentence bounds, snapping,
merging, the filter graph, chapters, captions and the MP4 box reader, the
condensed transcript and input checks.

The rolling-caption sample below is written for these tests. It keeps the
shapes that broke a naive reader before: a cue that starts with a line made of
one space, repeat cues of 10 ms, a one-word cue without word stamps, ordinals
and abbreviations that end in a period.

Run:
    python3 -m pytest tests -q
"""

import json
import logging
import math
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "gistcut" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import gistcut as g  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# <SPACE> stands for a line made of one space, because editors strip trailing
# spaces.
ROLLING = """WEBVTT
Kind: captions
Language: en

00:00:00.280 --> 00:00:01.870 align:start position:0%
<SPACE>
When<00:00:00.440><c> the</c><00:00:00.760><c> scan</c><00:00:00.920><c> is</c><00:00:01.080><c> done,</c><00:00:01.240><c> we</c><00:00:01.480><c> compare.</c><00:00:01.760><c> The</c>

00:00:01.870 --> 00:00:01.880 align:start position:0%
When the scan is done, we compare. The
<SPACE>

00:01:12.020 --> 00:01:13.890 align:start position:0%
numbers in the table
changed<00:01:12.380><c> on</c><00:01:12.660><c> every</c><00:01:13.060><c> second</c><00:01:13.740><c> page</c>

00:01:13.890 --> 00:01:13.900 align:start position:0%
changed on every second page
<SPACE>

00:01:13.900 --> 00:01:15.090 align:start position:0%
changed on every second page
again.

00:01:15.090 --> 00:01:15.100 align:start position:0%
again.
<SPACE>

00:01:15.100 --> 00:01:16.970 align:start position:0%
again.
And<00:01:15.340><c> after</c><00:01:15.500><c> that,</c><00:01:15.820><c> we</c><00:01:16.020><c> knew</c><00:01:16.220><c> why,</c><00:01:16.580><c> because</c><00:01:16.860><c> the</c>

01:17:48.249 --> 01:17:49.246 align:start position:0%
Das war es. Ja, genau. Ich
war<01:17:48.361><c> am</c><01:17:48.435><c> 1.</c><01:17:48.473><c> August</c><01:17:48.697><c> dort</c><01:17:48.846><c> und</c><01:17:48.958><c> am</c><01:17:49.032><c> 19.</c><01:17:49.107><c> wieder</c>

01:25:50.589 --> 01:25:52.779 align:start position:0%
Mhm.
weil<01:25:51.389><c> es</c><01:25:52.069><c> wenn</c><01:25:52.229><c> ich</c><01:25:52.309><c> mir</c><01:25:52.428><c> z.B.</c><01:25:52.709><c> die</c>

01:30:00.100 --> 01:30:02.000 align:start position:0%
die Seite ansehe.
like<01:30:00.500><c> a</c><01:30:00.800><c> table,</c><01:30:01.100><c> e.g.</c><01:30:01.400><c> this</c><01:30:01.700><c> one</c>
""".replace("<SPACE>", " ")

SRT = """1
00:00:01,000 --> 00:00:03,500
The scanner replaced a 6
with an 8.

2
00:00:04,000 --> 00:00:06,000
<i>Nobody noticed</i> for years.

3
00:03:00,000 --> 00:03:02,000
Then it came out.
"""


@pytest.fixture
def words() -> list[tuple[float, str]]:
    return g.read_words(ROLLING)


@pytest.fixture
def bounds(words):
    return g.sentence_bounds(words)


# ===== Reading subtitles =====


def test_first_cue_with_space_line(words):
    assert words[0] == (0.28, "When")
    assert words[1] == (0.44, "the")


def test_repeats_are_dropped(words):
    texts = [w for _, w in words]
    assert texts.count("changed") == 1
    assert texts.count("scan") == 1


def test_one_word_cue_without_stamps(words):
    assert (73.9, "again.") in words


def test_plain_webvtt_read_whole():
    text = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nFirst line.\nSecond line\n"
    assert [w for _, w in g.read_words(text)] == ["First", "line.", "Second", "line"]


def test_webvtt_without_hours():
    text = "WEBVTT\n\n01:05.000 --> 01:07.000\nShort form.\n"
    assert g.read_words(text) == [(65.0, "Short"), (65.0, "form.")]


def test_srt_numbers_dropped_and_tags_removed():
    words = g.read_words(SRT)
    assert words[0] == (1.0, "The")
    assert (4.0, "Nobody") in words
    assert "1" not in [w for _, w in words]
    assert "2" not in [w for _, w in words]
    assert all("<" not in w for _, w in words)


def test_srt_with_crlf():
    assert g.read_words(SRT.replace("\n", "\r\n"))[0] == (1.0, "The")


def test_srt_file_with_bom(tmp_path, capsys):
    srt = tmp_path / "bom.srt"
    srt.write_text("﻿" + SRT, encoding="utf-8")
    assert g.main(["transcript", str(srt)]) == 0
    assert capsys.readouterr().out.startswith("[00:01 t=1] The scanner")


def test_whisper_one_word_per_cue():
    words = g.read_words((FIXTURES / "whisper-cpp.vtt").read_text(encoding="utf-8"))
    # Made with `say` and `gistcut.py transcribe --language en` using
    # ggml-large-v3-turbo: "The scanner replaced a six with an eight. ..."
    assert [w for _, w in words][:3] == ["the", "scanner", "replaced"]
    assert [t for t, _ in words] == sorted(t for t, _ in words)
    _, ends = g.sentence_bounds(words)
    starts_of: dict[float, str] = {}
    for t, w in words:
        starts_of.setdefault(t, w)
    assert [starts_of.get(e) for e in ends[:3]] == ["Nobody", "Then", "E.g."]


# ===== Sentence bounds =====


def test_sentence_ends_at_next_word(bounds):
    starts, ends = bounds
    assert 75.1 in ends  # "And" follows "again."
    assert 75.1 in starts
    assert 1.76 in ends  # "The" follows "compare."


def test_ordinal_and_abbreviation_do_not_end(bounds):
    _, ends = bounds
    assert 4668.473 not in ends  # after "1."
    assert 4669.107 not in ends  # after "19."
    assert 5152.709 not in ends  # after "z.B."
    assert 5401.4 not in ends  # after "e.g."
    assert 5401.1 in [t for t, _ in g.read_words(ROLLING)]  # the e.g. cue was read at all


@pytest.mark.parametrize(
    ("word", "following", "ends"),
    [
        ("2014.", "Then", True),
        ("31.", "Dezember", False),
        ("1.", "August", False),
        ("19.", "wieder", False),
        ("11.", "Ich", True),
        ("8.", "Nobody", True),
        ("8.", None, True),
        ("19.", "Jahrhundert", False),
        ("1.", "Timotheus,", False),
        ("9.", "Lukas", True),
    ],
)
def test_numbers_with_period(word, following, ends):
    assert g.ends_sentence(word, following) is ends


@pytest.mark.parametrize(
    ("word", "following", "ends"),
    [
        ("usw.", "mit", False),
        ("etc.", "and", False),
        ("etc.", "Then", True),
        ("a.", "where", False),
        ("C.", "Nobody", True),
        ("etc.", None, True),
    ],
)
def test_abbreviations_that_may_end_a_sentence(word, following, ends):
    assert g.ends_sentence(word, following) is ends


def test_closing_quote_and_bracket():
    assert g.ends_sentence('done."')
    assert g.ends_sentence("done.)")
    assert g.ends_sentence("really?”")
    assert not g.ends_sentence('"e.g."')
    assert not g.ends_sentence("done,")


def test_last_word_with_sentence_end():
    assert g.sentence_bounds([(10.0, "End.")]) == ([10.0], [11.0])


def test_srt_bounds():
    starts, ends = g.sentence_bounds(g.read_words(SRT))
    assert ends[:2] == [4.0, 180.0]
    assert 4.0 in starts


# ===== Snapping =====


def test_snap_to_sentence_bounds(bounds):
    c = g.snap(2.0, 74.5, bounds, 10000.0, "Title")
    assert c.start == pytest.approx(1.76 - 1.0)
    assert c.end == pytest.approx(75.1 + 1.0)
    assert c.title == "Title"


def test_snap_kept_within_zero_and_duration():
    c = g.snap(0.5, 4.0, ([0.2], [5.0]), 5.5)
    assert c.start == 0.0
    assert c.end == 5.5


def test_snap_without_bound_in_window():
    c = g.snap(500.0, 600.0, ([0.0], [1000.0]), 2000.0)
    assert (c.start, c.end) == (500.0, 600.0)


def test_snap_start_in_whole_seconds_means_the_second():
    bounds = ([2.0, 10.4], [10.4, 20.0])
    assert g.snap(10.0, 15.0, bounds, 100.0).start == pytest.approx(9.4)  # t=10 for 10.4
    assert g.snap(10.1, 15.0, bounds, 100.0).start == pytest.approx(1.0)  # an exact time
    assert g.snap(11.0, 15.0, bounds, 100.0).start == pytest.approx(9.4)


def _word_cues(*words: tuple[float, float, str]) -> str:
    return "WEBVTT\n\n" + "\n".join(
        f"{g._srt_time(s)} --> {g._srt_time(e)}\n {w}\n" for s, e, w in words
    )


def _snapped(gap: float) -> "g.Clip":
    """The middle sentence, 10 s to 14 s, with `gap` seconds of pause on both sides."""
    text = _word_cues(
        (5.0, 10.0 - gap, "Before."), (10.0, 12.0, "My"), (12.0, 14.0, "sentence."),
        (14.0 + gap, 20.0, "After"), (20.0, 21.0, "that."),
    )
    words = g.read_words(text)
    end = g.subtitles_end(text, words)
    return g.snap(11.0, 13.0, g.sentence_bounds(words, end), end, "T", g.word_edges(text))


@pytest.mark.parametrize(
    ("gap", "start", "end", "sound_from", "sound_to"),
    [
        (0.0, 9.5, 14.5, 9.9, 14.0),  # no pause: 0.5 s of picture, neighbours silent
        (0.3, 9.5, 14.5, 9.85, 14.3),
        (0.7, 9.3, 14.7, 9.45, None),  # the pause is the padding; the last word fades out
        (2.0, 9.0, 15.0, None, None),  # a long pause: 1 s as before
    ],
)
def test_word_times_keep_neighbours_out(gap, start, end, sound_from, sound_to):
    c = _snapped(gap)
    assert (c.start, c.end) == pytest.approx((start, end))
    assert c.sound_from == (None if sound_from is None else pytest.approx(sound_from))
    assert c.sound_to == (None if sound_to is None else pytest.approx(sound_to))


def test_no_word_edges_without_word_times():
    assert g.word_edges(SRT) == ({}, {})  # several words per cue
    assert g.word_edges(ROLLING) == ({}, {})  # word starts only


def test_word_edges_use_the_times_of_the_bounds():
    text = (FIXTURES / "whisper-cpp.vtt").read_text(encoding="utf-8")
    starts, ends = g.sentence_bounds(g.read_words(text))
    begins, finishes = g.word_edges(text)
    assert begins and set(begins) <= set(starts) and set(finishes) <= set(ends)


def test_merge_keeps_the_sound_of_the_outer_edges():
    [c] = g.merge([g.Clip(10, 20, "A", 10.4, 19.6), g.Clip(19, 30, "B", 19.4, 29.6)])
    assert (c.sound_from, c.sound_to) == (10.4, 29.6)
    [c] = g.merge([g.Clip(10, 40, "A", 10.4, 39.6), g.Clip(19, 30, "B", 19.4, 29.6)])
    assert (c.sound_from, c.sound_to) == (10.4, 39.6)


def test_sound_filter():
    assert g.sound_filter(g.Clip(10, 20, "A")) == ""
    assert g.sound_filter(g.Clip(10, 20, "A", 10.4, 19.6)) == (
        "afade=t=in:st=0.400:d=0.05,afade=t=out:st=9.550:d=0.05"
    )
    assert g.sound_filter(g.Clip(10, 19.5, "A", None, 19.6)) == ""  # cut before the next word


def test_subtitles_leave_out_what_is_silent():
    clip = g.Clip(10, 20, "A", 10.4, 19.6)
    items = [(9.0, 10.3, "before"), (10.5, 19.5, "mine"), (19.6, 22.0, "after")]
    assert g.subtitles_in_cut(items, [clip], [10.0]) == [(0.5, 9.5, "mine")]


# ===== Language of the subtitles =====


@pytest.mark.parametrize(
    ("text", "stem", "code"),
    [
        ("WEBVTT\nKind: captions\nLanguage: en\n\n", "talk", "eng"),
        ("WEBVTT\nLanguage: de\n\n", "talk.en", "deu"),  # the header comes first
        ("WEBVTT\n\n", "talk.de", "deu"),
        ("1\n", "talk.en-GB", "eng"),
        ("WEBVTT\n\n", "talk", None),
        ("WEBVTT\n\n", "talk.new", None),  # not a language
        ("WEBVTT\n\n00:01.000 --> 00:02.000\nLanguage: de\n", "talk", None),  # spoken text
    ],
)
def test_subtitle_language(text, stem, code):
    assert g.subtitle_language(text, stem) == code


def test_language_code():
    assert g.language_code("DE") == g.language_code("deu") == "deu"
    assert g.language_code("german") is None


# ===== Merging =====


def test_sorted_by_recording_time():
    result = g.merge([g.Clip(100, 200, "B"), g.Clip(10, 50, "A")])
    assert [c.title for c in result] == ["A", "B"]


def test_overlap_merged_with_titles():
    result = g.merge([g.Clip(10, 60, "A"), g.Clip(50, 90, "B"), g.Clip(55, 70, "A")])
    assert len(result) == 1
    assert (result[0].start, result[0].end) == (10, 90)
    assert result[0].title == "A / B"


def test_too_short_is_input_error():
    with pytest.raises(g.InputError):
        g.merge([g.Clip(10, 11.5, "short")])


# ===== Filter graph and chapters =====


def test_lengths_on_whole_frames():
    d = g.lengths([g.Clip(0, 5.01, "A")], Fraction(30000, 1001))
    assert d[0] * 30000 / 1001 == pytest.approx(round(d[0] * 30000 / 1001))


def test_filtergraph_one_clip_without_crossfade():
    graph = g.filtergraph([10.0])
    assert "xfade" not in graph
    assert "[vout]" in graph and "[aout]" in graph


def test_filtergraph_two_clips():
    graph = g.filtergraph([10.0, 20.0])
    assert "offset=9.500000[vout]" in graph
    assert "[a0][a1]acrossfade=d=0.5[aout]" in graph


def test_filtergraph_audio_track():
    graph = g.filtergraph([10.0, 20.0], track=1)
    assert "[0:a:1]" in graph and "[1:a:1]" in graph
    assert "[0:a:0]" not in graph


def test_filtergraph_nine_clips_offsets():
    d = [float(i + 10) for i in range(9)]
    graph = g.filtergraph(d)
    for i in range(1, 9):
        assert f"offset={sum(d[:i]) - i * 0.5:.6f}" in graph
    assert graph.count("xfade") == 8
    assert graph.count("acrossfade") == 8


def test_chapter_times_and_total():
    d = [10.0, 20.0, 5.0]
    assert g.chapter_times(d) == [(0.0, 9.5), (9.5, 29.0), (29.0, 34.0)]
    assert g.total(d) == 34.0


def test_chapter_metadata_escape_and_end():
    clips = [g.Clip(3759.4, 4265.3, "Scan; a=b #1 \\ Größe")]
    text = g.chapter_metadata(clips, [505.9])
    assert text.startswith(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\n")
    assert "START=0\nEND=505900\n" in text
    assert "title=Scan\\; a\\=b \\#1 \\\\ Größe (from 1:02:39)\n" in text


def test_chapter_metadata_with_label():
    text = g.chapter_metadata([g.Clip(434.0, 640.0, "Bauplan")], [206.0], "ab")
    assert "title=Bauplan (ab 07:14)\n" in text


# ===== Condensed transcript =====


def test_transcript_rolling_without_repeats():
    lines, notes = g.transcript_lines(ROLLING)
    assert lines[0] == "[00:00 t=0] When the scan is done, we compare. The"
    assert lines[1].startswith("[01:12 t=72] numbers in the table changed on every second page again.")
    assert lines[1].count("changed on every second page") == 1
    assert any(n.startswith("Gap without subtitles: 01:15 to 1:17:48") for n in notes)
    assert notes[-1].endswith("words")


def test_transcript_srt_blocks_and_gap():
    lines, notes = g.transcript_lines(SRT, block=60)
    assert lines == [
        "[00:01 t=1] The scanner replaced a 6 with an 8. Nobody noticed for years.",
        "[03:00 t=180] Then it came out.",
    ]
    assert "Gap without subtitles: 00:04 to 03:00" in notes
    assert notes[-1] == "2 lines, 16 words"


def test_transcript_keeps_repeated_words_outside_rolling_captions():
    text = "WEBVTT\n\n00:00:01.000 --> 00:00:01.300\nthe\n\n00:00:01.300 --> 00:00:01.600\nthe\n"
    lines, _ = g.transcript_lines(text)
    assert lines == ["[00:01 t=1] the the"]


# ===== Times and input checks =====


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("3768", 3768.0), ("3768.5", 3768.5), ("62:48", 3768.0), ("1:02:48", 3768.0), ("0", 0.0)],
)
def test_parse_time(value, seconds):
    assert g.parse_time(value) == seconds


@pytest.mark.parametrize("value", ["", "abc", "nan", "inf", "-1", "1:60", "1:2:3:4", "1:-5"])
def test_parse_time_invalid(value):
    with pytest.raises(g.InputError):
        g.parse_time(value)


@pytest.mark.parametrize(
    ("begin", "finish", "title"),
    [
        ("10", "5", "T"),
        ("5", "5", "T"),
        ("1", "5", "A\r[CHAPTER]"),
        ("1", "5", "x" * 121),
        ("1", "5", "   "),
    ],
)
def test_invalid_clip(begin, finish, title):
    with pytest.raises(g.InputError):
        g.check_clips([[begin, finish, title]])


def test_valid_clip():
    assert g.check_clips([["1", "0:05.5", " Title "]]) == [(1.0, 5.5, "Title")]
    assert not math.isnan(g.check_clips([["0", "1", "T"]])[0][0])


def _files(tmp_path: Path) -> tuple[Path, Path]:
    video = tmp_path / "talk.mp4"
    video.write_bytes(b"not a video")
    subs = tmp_path / "talk.vtt"
    subs.write_text(ROLLING, encoding="utf-8")
    return video, subs


def _cut(video: Path, subs: Path, out: Path, *extra: str) -> list[str]:
    return [
        "cut", str(video), "--subs", str(subs),
        "--clip", "2", "1:14.5", "Pages",
        "--out", str(out), *extra,
    ]


def test_dry_run_needs_no_programs(tmp_path, capsys, monkeypatch):
    video, subs = _files(tmp_path)
    monkeypatch.setattr(g.shutil, "which", lambda _name: None)
    assert g.main(_cut(video, subs, tmp_path / "cut.mp4", "--dry-run")) == 0
    out = capsys.readouterr().out
    assert "in cut from 00:00 | original from 00:00 | Pages" in out
    assert "dry run" in out


def test_missing_ffmpeg_is_exit_2(tmp_path, monkeypatch):
    video, subs = _files(tmp_path)
    monkeypatch.setattr(g.shutil, "which", lambda _name: None)
    assert g.main(_cut(video, subs, tmp_path / "cut.mp4")) == 2


@pytest.mark.parametrize("out", ["cut.mkv", "missing/cut.mp4"])
def test_invalid_out_is_exit_2(tmp_path, out):
    video, subs = _files(tmp_path)
    assert g.main(_cut(video, subs, tmp_path / out, "--dry-run")) == 2


def test_existing_out_needs_force(tmp_path):
    video, subs = _files(tmp_path)
    out = tmp_path / "cut.mp4"
    out.write_bytes(b"keep")
    assert g.main(_cut(video, subs, out, "--dry-run")) == 2
    assert out.read_bytes() == b"keep"
    assert g.main(_cut(video, subs, out, "--dry-run", "--force")) == 0


def test_subtitles_with_other_suffix_is_exit_2(tmp_path):
    video, subs = _files(tmp_path)
    other = subs.rename(tmp_path / "talk.txt")
    assert g.main(_cut(video, other, tmp_path / "cut.mp4", "--dry-run")) == 2


@pytest.mark.parametrize("label", ["", "   ", "a\nb", "x" * 21])
def test_invalid_from_label_is_exit_2(tmp_path, label):
    video, subs = _files(tmp_path)
    argv = _cut(video, subs, tmp_path / "cut.mp4", "--dry-run", "--from-label", label)
    assert g.main(argv) == 2


def test_transcribe_needs_language_and_model(tmp_path, monkeypatch):
    video, _ = _files(tmp_path)
    monkeypatch.delenv("GISTCUT_WHISPER_MODEL", raising=False)
    assert g.main(["transcribe", str(video), "--language", "english"]) == 2
    assert g.main(["transcribe", str(video), "--language", "en"]) == 2


def test_transcript_command(tmp_path, capsys):
    srt = tmp_path / "talk.srt"
    srt.write_text(SRT, encoding="utf-8")
    assert g.main(["transcript", str(srt)]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines()[1] == "[03:00 t=180] Then it came out."
    assert "Gap without subtitles" in captured.err


def test_transcript_save(tmp_path, capsys, monkeypatch):
    srt = tmp_path / "talk.srt"
    srt.write_text(SRT, encoding="utf-8")
    monkeypatch.setattr(g, "cache_dir", lambda: tmp_path / "cache")
    assert g.main(["transcript", str(srt), "--save"]) == 0
    saved = Path(capsys.readouterr().out.strip())
    assert saved == tmp_path / "cache" / "transcripts" / "talk.txt"
    assert saved.read_text(encoding="utf-8").splitlines()[1] == "[03:00 t=180] Then it came out."


@pytest.fixture
def locked_cache(tmp_path, monkeypatch) -> Path:
    """A cache folder that cannot be created and a temporary folder that can.

    The cache lies below a regular file, so this works for root as well. The
    sandbox of Claude Code on macOS refuses ~/Library/Caches in the same way,
    with an OSError.
    """
    blocker = tmp_path / "blocker"
    blocker.write_text("", encoding="utf-8")
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(g, "cache_dir", lambda: blocker / "gistcut")
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    return temp


def test_work_folder_in_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "cache_dir", lambda: tmp_path / "cache")
    with g.work_folder() as tmp:
        assert Path(tmp).parent == tmp_path / "cache"
    assert list((tmp_path / "cache").iterdir()) == []


def test_work_folder_falls_back_to_temp(locked_cache, caplog):
    caplog.set_level(logging.INFO, logger="gistcut")
    with g.work_folder() as tmp:
        assert Path(tmp).parent == locked_cache
        (Path(tmp) / "audio.wav").write_bytes(b"x")
    assert list(locked_cache.iterdir()) == []
    assert "Cannot write to" in caplog.text


def test_transcript_save_falls_back_to_temp(tmp_path, capsys, locked_cache):
    srt = tmp_path / "talk.srt"
    srt.write_text(SRT, encoding="utf-8")
    assert g.main(["transcript", str(srt), "--save"]) == 0
    saved = Path(capsys.readouterr().out.strip())
    assert saved.name == "talk.txt"
    assert saved.parent.parent == locked_cache
    assert saved.read_text(encoding="utf-8").splitlines()[1] == "[03:00 t=180] Then it came out."


# ===== Found in review =====


def test_windows_1252_subtitles(tmp_path, capsys):
    srt = tmp_path / "old.srt"
    srt.write_bytes("1\n00:00:01,000 --> 00:00:03,000\nGrüße aus Köln.\n".encode("cp1252"))
    assert g.main(["transcript", str(srt)]) == 0
    assert capsys.readouterr().out == "[00:01 t=1] Grüße aus Köln.\n"


def test_paths_are_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "-x.mp4").write_bytes(b"")
    found = g.existing_file("-x.mp4")
    assert found.is_absolute() and str(found).startswith("/")
    assert g.output_path("-out.mp4", ".mp4", False).is_absolute()


CUES = """WEBVTT

00:00:01.000 --> 00:00:09.000
One sentence.

00:00:10.000 --> 00:00:15.000
We tested it. Then we left.
"""


def test_sentence_end_inside_last_cue_reaches_cue_end():
    words = g.read_words(CUES)
    end = g.subtitles_end(CUES, words)
    assert end == 15.0
    _, ends = g.sentence_bounds(words, end)
    assert ends == [10.0, 15.0]
    clip = g.snap(10.0, 10.5, g.sentence_bounds(words, end), end)
    assert (clip.start, clip.end) == (9.0, 15.0)


def test_sentence_end_inside_cue_reaches_next_cue():
    text = CUES + "\n00:00:20.000 --> 00:00:22.000\nLater.\n"
    words = g.read_words(text)
    _, ends = g.sentence_bounds(words, g.subtitles_end(text, words))
    assert 20.0 in ends  # "it." ends inside the cue at 10 s; the cut runs to the next cue
    assert 10.0 in ends  # "One sentence." ends at the start of the cue at 10 s


def test_rolling_last_cue_with_trailing_newline():
    words = g.read_words(ROLLING.rstrip("\n") + "\n")
    assert words[-1] == (5401.7, "one")
    words = g.read_words(ROLLING.rstrip("\n") + "\n\n\n")
    assert words[-1] == (5401.7, "one")


def test_srt_with_spaces_in_separator_lines():
    text = SRT.replace("\n\n", "\n \n")
    words = g.read_words(text)
    assert (4.0, "Nobody") in words
    assert not any("-->" in w for _, w in words)


def test_rolling_captions_with_color_class():
    text = (
        "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n \n"
        "First<00:00:01.500><c.colorE5E5E5> word</c><00:00:02.000><c> here.</c>\n"
    )
    assert g.read_words(text) == [(1.0, "First"), (1.5, "word"), (2.0, "here.")]


@pytest.mark.parametrize("value", ["en", "deu", "auto"])
def test_language_accepted(value):
    assert g.LANGUAGE_PATTERN.fullmatch(value)


@pytest.mark.parametrize("value", ["en\n", "EN", "english", "e", ""])
def test_language_rejected(value):
    assert not g.LANGUAGE_PATTERN.fullmatch(value)


def test_home_of_unknown_user_is_input_error():
    with pytest.raises(g.InputError):
        g.existing_file("~nobody-gistcut-test/x.vtt")


# ===== Captions =====

DASH, DOT, JOINER = "\u2013", "\u00b7", "\u2060"


def test_caption_text_short():
    assert g.caption_text(g.Clip(433.2, 580.9, "Title")) == f"07:13{DASH}09:40 {DOT} Title"


def test_caption_text_from_one_hour():
    assert g.caption_text(g.Clip(3590.0, 3730.0, "X")) == f"59:50{DASH}1:02:10 {DOT} X"


def test_caption_up_to_42_characters_on_one_line():
    title = "t" * 28  # 14 characters of times and dot before it
    assert g.caption_text(g.Clip(433.2, 580.9, title)) == f"07:13{DASH}09:40 {DOT} {title}"
    longer = "A title that is too long for one line, kept whole " * 2
    text = g.caption_text(g.Clip(433.2, 580.9, longer.strip()))
    assert text == f"07:13{DASH}09:40\n{longer.strip()}"


def test_caption_markup_kept_as_text():
    title = "<b>x</b> {\\an8} a\\Nb"
    text = g.caption_text(g.Clip(0.0, 10.0, title))
    assert f"<{JOINER}b>x<{JOINER}/b> {{{JOINER}\\{JOINER}an8}} a\\{JOINER}Nb" in text
    assert text.replace(JOINER, "") == f"00:00{DASH}00:10 {DOT} {title}"


def test_caption_timing_line_in_title_is_broken():
    text = g.caption_text(g.Clip(0.0, 10.0, "00:00:01,000 --> 00:00:09,000"))
    assert "-->" not in text
    assert text.replace(JOINER, "").endswith("00:00:01,000 --> 00:00:09,000")


def test_caption_times():
    # chapters (0, 9.5), (9.5, 29), (29, 34); the last caption is cut at 34
    assert g.caption_times([10.0, 20.0, 5.0]) == [(0.0, 5.0), (10.0, 15.0), (29.5, 34.0)]


def test_caption_times_shortest_clips():
    # chapters (0, 1.5), (1.5, 3), (3, 5): about 1 s of caption after the crossfade
    assert g.caption_times([2.0, 2.0, 2.0]) == [(0.0, 1.5), (2.0, 3.0), (3.5, 5.0)]


def test_caption_srt():
    clips = [g.Clip(3.0, 9.0, "First"), g.Clip(3723.4567, 3743.0, "Second")]
    assert g.caption_srt(clips, [6.0, 20.0]) == (
        f"1\n00:00:00,000 --> 00:00:05,000\n00:03{DASH}00:09 {DOT} First\n\n"
        f"2\n00:00:06,000 --> 00:00:11,000\n1:02:03{DASH}1:02:23 {DOT} Second\n"
    )


def test_srt_time():
    assert g._srt_time(3723.4567) == "01:02:03,457"


# ===== Subtitles of the cut =====


def test_subtitle_items_keep_cues_and_line_breaks():
    assert g.subtitle_items(SRT)[0] == (1.0, 3.5, "The scanner replaced a 6\nwith an 8.")


def test_subtitle_items_drop_markup_and_empty_cues():
    text = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n<i>Hello</i> &amp; bye\n\n00:00:03.000 --> 00:00:04.000\n<b></b>\n"
    assert g.subtitle_items(text) == [(1.0, 2.0, "Hello & bye")]


def test_subtitle_items_take_rolling_captions_word_by_word():
    items = g.subtitle_items(ROLLING)
    assert items[:2] == [(0.28, 0.44, "When"), (0.44, 0.76, "the")]
    assert all(end - start <= 2.0 for start, end, _text in items)


def test_subtitle_lines_join_whisper_words_into_sentences():
    text = (FIXTURES / "whisper-cpp.vtt").read_text(encoding="utf-8")
    lines = g.subtitle_lines(g.subtitle_items(text))
    assert [t for _s, _e, t in lines] == [
        "the scanner replaced a 6 with an 8.",
        "Nobody noticed it for years.",
        "a single page made it obvious.",
        "E.g. a table of numbers.",
    ]
    assert lines[0][:2] == (0.01, 2.24)


def test_subtitle_lines_break_at_pauses_and_width():
    words = [(i * 0.3, i * 0.3 + 0.2, f"word{i:02d}") for i in range(20)]
    words.append((8.0, 8.2, "late"))  # after a pause of more than 1 s
    lines = g.subtitle_lines(words)
    # 12 words of 6 characters fill two lines of 42 (83 characters), 8 remain
    assert [len(t.replace("\n", " ")) for _s, _e, t in lines] == [83, 55, 4]
    assert all(len(row) <= 42 for _s, _e, t in lines for row in t.split("\n"))
    assert lines[-1] == (8.0, 8.2, "late")


def test_subtitle_lines_keep_cues_with_several_words():
    items = [(0.0, 1.0, "one"), (1.0, 2.0, "two words"), (2.0, 3.0, "three")]
    assert g.subtitle_lines(items) == [(0.0, 1.0, "one"), (1.0, 2.0, "two words"), (2.0, 3.0, "three")]


def test_subtitles_in_cut():
    items = [(2.0, 4.0, "a"), (4.0, 6.0, "b"), (8.8, 10.0, "c"), (10.0, 12.0, "<d>")]
    clips = [g.Clip(3.0, 9.0, "A"), g.Clip(11.0, 17.0, "B")]
    # chapters (0, 5.5) and (5.5, 11.5): A shifts by -3 s, B by -5.5 s
    assert g.subtitles_in_cut(items, clips, [6.0, 6.0]) == [
        (0.0, 1.0, "a"),  # cut at the start of A
        (1.0, 3.0, "b"),
        # c starts at 8.8, after A's chapter ends (8.5 in the original), and ends
        # before B starts at 11, so it is left out
        (5.5, 6.5, "<\u2060d>"),  # escaped like a caption
    ]


def test_subtitles_in_cut_drop_control_characters():
    items = [(0.0, 2.0, "bell\x07\nnext\x00 line")]
    assert g.subtitles_in_cut(items, [g.Clip(0.0, 6.0, "A")], [6.0]) == [
        (0.0, 2.0, "bell\nnext line")
    ]


def test_subtitles_in_cut_never_overlap():
    items = [(0.0, 3.0, "a"), (2.0, 4.0, "b")]
    assert g.subtitles_in_cut(items, [g.Clip(0.0, 6.0, "A")], [6.0]) == [
        (0.0, 2.0, "a"),
        (2.0, 4.0, "b"),
    ]


def test_stack_puts_the_caption_on_top():
    captions = [(0.0, 5.0, "CAP")]
    spoken = [(0.0, 1.0, "a"), (1.0, 3.0, "b"), (4.0, 6.0, "c")]
    assert g.stack(captions, spoken) == [
        (0.0, 1.0, "CAP\na"),
        (1.0, 3.0, "CAP\nb"),
        (3.0, 4.0, "CAP"),
        (4.0, 5.0, "CAP\nc"),
        (5.0, 6.0, "c"),
    ]


def test_stack_joins_equal_neighbours():
    assert g.stack([(0.0, 2.0, "x")], [(1.0, 1.0000001, "")]) == [(0.0, 2.0, "x")]


# ===== Clips from a file =====


def test_clip_lines():
    text = "# picked\n\n3768 4259 Title with  spaces\n[07:13]\t[09:40]\tPrice: \"$5\"\n"
    assert g.clip_lines(text) == [
        ["3768", "4259", "Title with  spaces"],
        ["07:13", "09:40", 'Price: "$5"'],
    ]


def test_clip_lines_in_markdown_only_from_gistcut_blocks():
    text = "| [00:04] | [00:07] | x |\n\n```gistcut\n4 7 First\n```\n\n```\n1 2 Not\n```\n"
    assert g.clip_lines(text, markdown=True) == [["4", "7", "First"]]


def test_clip_lines_errors():
    with pytest.raises(g.InputError, match="no ```gistcut block"):
        g.clip_lines("| 4 | 7 | x |\n", markdown=True)
    with pytest.raises(g.InputError, match="FROM TO TITLE"):
        g.clip_lines("4 7\n")


def test_cut_and_short_read_their_own_blocks():
    text = "```gistcut\n4 7 Cut\n```\n\n```gistcut-short\n9 10 Short\n```\n"
    assert g.clip_lines(text, markdown=True) == [["4", "7", "Cut"]]
    assert g.clip_lines(text, markdown=True, block="gistcut-short") == [["9", "10", "Short"]]
    with pytest.raises(g.InputError, match="no ```gistcut-short block"):
        g.clip_lines("```gistcut\n4 7 Cut\n```\n", markdown=True, block="gistcut-short")


# ===== Whisper transcripts in JSON =====


def _heard(word: str, start: float, end: float, probability: float | None = None) -> dict:
    entry = {"word": word, "start": start, "end": end}
    return entry if probability is None else {**entry, "probability": probability}


def _transcript() -> dict:
    """The form of openai-whisper and faster-whisper: a space before every word but the first."""
    return {
        "language": "de",
        "segments": [
            {
                "start": 1.0, "end": 2.6, "text": " Ja, es sind 10.000 Leute.",
                "words": [
                    _heard("Ja,", 1.0, 1.2, 0.9), _heard(" es", 1.3, 1.4, 0.8), _heard(" sind", 1.4, 1.6, 0.3),
                    _heard(" 10", 1.6, 1.8, 0.9), _heard(".000", 1.8, 2.0, 0.4), _heard(" Leute.", 2.1, 2.6, 0.95),
                ],
            },
            {
                "start": 3.0, "end": 3.5, "text": "Gut <so> & {fertig}.",
                "words": [_heard("Gut", 3.0, 3.2, 1), _heard(" <so>", 3.2, 3.3), _heard(" &", 3.3, 3.4),
                          _heard(" {\\b1}.", 3.4, 3.5)],
            },
        ],
    }


def _json(folder: Path, data: object, name: str = "talk.json") -> Path:
    path = folder / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_whisper_json_reads_like_a_vtt_with_word_cues(tmp_path):
    text, heard = g.read_transcript(_json(tmp_path, _transcript()))
    assert [(h.text, h.start, h.end, h.probability) for h in heard][:5] == [
        ("Ja,", 1.0, 1.2, 0.9), ("es", 1.3, 1.4, 0.8), ("sind", 1.4, 1.6, 0.3),
        ("10.000", 1.6, 2.0, 0.4), ("Leute.", 2.1, 2.6, 0.95),
    ]
    assert g.spoken_items(text) == [(h.start, h.end, h.text) for h in heard]
    assert [h.text for h in heard][-3:] == ["<so>", "&", "{\\b1}."]  # nothing read as markup
    assert g.subtitle_language(text, "talk") == "deu"
    assert g.word_edges(text)[0]  # word times, so neighbouring sentences are silent
    assert not g.is_rolling(text)


def test_whisper_words_without_leading_spaces_stay_apart():
    segments = [{"start": 0, "end": 1, "text": "a b", "words": [_heard("a", 0, 0.4), {"word": "b"}]}]
    assert [(h.text, h.start, h.end) for h in g.heard_words(segments)] == [("a", 0.0, 0.4), ("b", 0.4, 0.4)]


def test_whisper_json_without_word_times_uses_the_segments(tmp_path, caplog):
    data = _transcript()
    for s in data["segments"]:
        del s["words"]
    text, heard = g.read_transcript(_json(tmp_path, data))
    assert "no word times" in caplog.text
    assert (heard[0].start, heard[0].end, heard[0].text) == (1.0, 2.6, "Ja, es sind 10.000 Leute.")
    assert g.sentence_lines(text)[0].startswith("[00:01] 1.00-2.60 Ja,")


@pytest.mark.parametrize("content", ["{", "[]", '{"title": "x"}', '{"segments": [1]}', '{"segments": []}'])
def test_other_json_is_an_input_error(tmp_path, caplog, content):
    path = tmp_path / "talk.info.json"
    path.write_text(content, encoding="utf-8")
    assert g.main(["transcript", str(path)]) == 2
    assert "talk.info.json" in caplog.text
    assert not g.is_transcript(path)


def test_subtitles_next_to_the_recording_include_transcripts_only(tmp_path):
    _json(tmp_path, _transcript())
    _json(tmp_path, {"title": "x"}, "talk.info.json")
    (tmp_path / "talk.srt").write_text("", encoding="utf-8")
    assert [p.name for p in g.subtitles_next_to(tmp_path / "talk.mp4")] == ["talk.json", "talk.srt"]


# ===== Corrections =====


def test_correction_lines():
    text = "# misheard\n[01:16] pair ish -> parish\n80.5\tso  -> so, so\n"
    assert g.correction_lines(text) == [
        g.Correction(76.0, "pair ish", "parish"), g.Correction(80.5, "so", "so, so"),
    ]
    block = "```gistcut-short\n1 2 A\n```\n```gistcut-corrections\n3 a -> b\n```\n"
    assert g.correction_lines(block, markdown=True) == [g.Correction(3.0, "a", "b")]
    for bad in ("3 a b", "3", "3 a ->", "3 -> b"):
        with pytest.raises(g.InputError, match="TIME WRONG -> RIGHT"):
            g.correction_lines(bad)
    with pytest.raises(g.InputError, match="no ```gistcut-corrections block"):
        g.correction_lines("text", markdown=True)


def _spoken(text: str, start: float = 0.0) -> list:
    return [(start + i, start + i + 0.5, w) for i, w in enumerate(text.split())]


def test_correct_keeps_times_and_punctuation():
    words = _spoken('The "pasture, spoke well.')
    done, spans = g.correct(words, [g.Correction(1.0, "pasture", "pastor")])
    assert done == [(0.0, 0.5, "The"), (1.0, 1.5, '"pastor,'), (2.0, 2.5, "spoke"), (3.0, 3.5, "well.")]
    assert spans == [(1.0, 1.0)]
    done, _ = g.correct(words, [g.Correction(3.0, "well.", "well,"), g.Correction(1.0, "pasture", "pastor.")])
    assert [w for _s, _e, w in done] == ["The", '"pastor.', "spoke", "well,"]


def test_correct_joins_and_splits_words():
    words = _spoken("our pair ish today")
    done, spans = g.correct(words, [g.Correction(1.0, "pair ish", "parish"), g.Correction(3.0, "today", "to day")])
    assert done == [(0.0, 0.5, "our"), (1.0, 2.5, "parish"), (3.0, 3.25, "to"), (3.25, 3.5, "day")]
    assert spans == [(1.0, 2.0), (3.0, 3.0)]


def test_correct_takes_the_closest_place_once():
    words = _spoken("so so so")
    done, _ = g.correct(words, [g.Correction(1.2, "so", "A"), g.Correction(1.2, "so", "B")])
    assert [w for _s, _e, w in done] == ["so", "A", "B"]


def test_correct_names_every_correction_that_fits_nowhere():
    words = _spoken("one two three", start=20.0)
    with pytest.raises(g.InputError) as e:
        g.correct(words, [
            g.Correction(21.0, "two", "2"), g.Correction(5.0, "three", "3"), g.Correction(21.0, "Two", "2"),
        ])
    assert '"three" is not at 5.00, the closest is at 22.00' in str(e.value)
    assert '"Two" (at 21.00) is nowhere' in str(e.value)
    assert '"two"' not in str(e.value)


# ===== Fonts =====


def test_font_drawn_reads_the_first_choice():
    log = (
        "[Parsed_subtitles_0 @ 0x1] Using font provider fontconfig\n"
        "[Parsed_subtitles_0 @ 0x1] fontselect: (Arial, 700, 0) -> /f/DejaVuSans-Bold.ttf, 0, DejaVuSans-Bold\n"
        "[Parsed_subtitles_0 @ 0x1] fontselect: (Arial, 700, 0) -> /f/Emoji.ttf, 0, Emoji\n"
    )
    assert g.font_drawn(log) == "DejaVuSans-Bold"
    assert g.font_drawn("fontselect: failed to find any fallback for font: (Arial, 700, 0)\n") is None


def test_same_font():
    assert g.same_font("Arial", "Arial-BoldMT")
    assert g.same_font("Helvetica Neue", "HelveticaNeue-Bold")
    assert not g.same_font("Arial", "LiberationSans-Bold")


# ===== Sentences and shorts =====

WORD_VTT = """WEBVTT

00:00:01.000 --> 00:00:01.400
 Yes,

00:00:01.500 --> 00:00:01.500
 nevertheless

00:00:01.600 --> 00:00:02.000
 we

00:00:02.100 --> 00:00:02.600
 go.

00:00:05.000 --> 00:00:05.500
 Then

00:00:05.600 --> 00:00:06.000
 more
"""


def test_spoken_items_keep_words_without_length():
    assert [t for _s, _e, t in g.spoken_items(WORD_VTT)] == [
        "Yes,", "nevertheless", "we", "go.", "Then", "more",
    ]
    assert "nevertheless" not in [t for _s, _e, t in g.subtitle_items(WORD_VTT)]


def test_timed_words_share_a_cue():
    assert g.timed_words([(0.0, 1.0, "one two"), (2.0, 2.5, "three")]) == [
        (0.0, 0.5, "one"), (0.5, 1.0, "two"), (2.0, 2.5, "three"),
    ]


def test_sentence_lines_mark_parts_and_pauses():
    assert g.sentence_lines(WORD_VTT) == [
        "[00:01] 1.00-2.60 Yes, @1.50 nevertheless we go.",
        "[00:05] 5.00-6.00 Then more",
    ]


def _words(text: str, start: float = 0.0, step: float = 0.5) -> list:
    return [(start + i * step, start + i * step + 0.4, w) for i, w in enumerate(text.split())]


def test_short_chunks_break_at_sentence_comma_width_and_pause():
    chunks = g.short_chunks(_words("Hi. A long enough clause, then words that keep going on and on"))
    texts = [" ".join(w for _s, _e, w in c) for c in chunks]
    assert texts == ["Hi.", "A long enough clause,", "then words that keep going", "on and on"]
    assert all(len(t) <= g.SHORT_WIDTH for t in texts)
    paused = [(0.0, 0.4, "one"), (2.0, 2.4, "two")]
    assert len(g.short_chunks(paused)) == 2


def test_short_cues_follow_the_clips_in_their_order():
    words = _words("first part of it. second part here.", start=10.0)
    # clip 1 covers "second part here." (12.0 to 13.5), clip 2 "first part" (10.0 to 11.0)
    clips = [g.Clip(12.0, 13.5, "B"), g.Clip(10.0, 11.0, "A")]
    found = g.short_cues(words, clips, [1.5, 1.0])
    assert found == [(0.0, 1.5, "Second part here."), (1.5, 2.5, "First part")]


def test_ass_text_cannot_become_markup():
    assert g.ass_text("a {\\b1} b\\N c\x07") == "a \uff5b\\\u2060b1\uff5d b\\\u2060N c"
    assert g.ass_text("two\nlines") == "two\\Nlines"


def test_layout_two_tiles_below_a_title():
    tile = g.Region(962, 266, 956, 546)
    layout = g.short_layout([tile, g.Region(2, 266, 956, 546)], header=True)
    assert [(p.x, p.y, p.w, p.h) for p in layout.placed] == [(0, 420, 1080, 616), (0, 1036, 1080, 616)]
    assert layout.caption_y == 1036


def test_layout_one_region():
    whole = g.short_layout([g.Region(0, 0, 1920, 1080)], header=False)
    assert [(p.x, p.y, p.w, p.h) for p in whole.placed] == [(0, 656, 1080, 608)]
    assert whole.caption_y == 1300  # below the picture would be 1374, 1300 is the lowest
    portrait = g.short_layout([g.Region(656, 0, 608, 1080)], header=True)
    p = portrait.placed[0]
    assert (p.x, p.y, p.w, p.h) == (0, 0, 1080, 1918)  # full frame, the title stands on it
    assert portrait.caption_y == g.SHORT_CAPTION_Y


def test_layout_too_tall_is_scaled_down():
    layout = g.short_layout([g.Region(0, 0, 500, 500)] * 3, header=True)
    assert sum(p.h for p in layout.placed) <= 1920
    assert all(p.w == 640 and p.x == 220 for p in layout.placed)


def test_layout_from_the_top_with_a_footer():
    page = g.short_layout([g.Region(0, 0, 1080, 1106)], header=False, top=0)
    p = page.placed[0]
    assert (p.x, p.y, p.w, p.h) == (0, 0, 1080, 1106)
    assert page.caption_y == 1216
    assert page.footer_y == 1416
    tiles = g.short_layout([g.Region(0, 0, 640, 360)] * 2, header=False)
    assert tiles.footer_y == 352 + 2 * 608 + 90  # below the stack, the subtitles are on the seam
    tall = g.short_layout([g.Region(0, 0, 640, 360)] * 2, header=True)
    assert tall.footer_y == g.SHORT_FOOTER_MAX  # 420 + 1216 + 90 would be too low
    low = g.short_layout([g.Region(0, 0, 1080, 600)], header=False, top=1200)
    assert low.caption_y == 1300 and low.footer_y == 1500
    with pytest.raises(g.InputError, match="--top 1400"):
        g.short_layout([g.Region(0, 0, 1080, 600)], header=False, top=1400)


def test_short_graph_over_a_still_picture():
    layout = g.short_layout([g.Region(0, 0, 1080, 1106)], header=False, top=0)
    graph = g.short_graph([2.0, 1.5], layout, Fraction(25), "short.ass", 0, 0, image=2, background="27272A")
    assert "concat=n=2:v=0:a=1[ac]" in graph
    assert "[2:v]fps=25/1,trim=duration=3.500000,setpts=PTS-STARTPTS[vc]" in graph
    assert "color=c=0x27272A:" in graph
    assert "[0:v" not in graph and "[1:v" not in graph  # the clips give only their sound
    video = g.short_graph([2.0], layout, Fraction(25), "short.ass")
    assert "concat=n=1:v=1:a=1[vc][ac]" in video and "color=c=0x111111:" in video


def test_check_region():
    assert g.check_region([0, 180, 640, 360], 1280, 720) == g.Region(0, 180, 640, 360)
    for bad in ([700, 180, 640, 360], [0, 0, 10, 360], [-1, 0, 100, 100]):
        with pytest.raises(g.InputError, match="does not fit"):
            g.check_region(bad, 1280, 720)


def test_ass_document_places_labels_away_from_the_seam():
    layout = g.short_layout([g.Region(0, 0, 640, 360)] * 2, header=True)
    doc = g.ass_document([(0.0, 1.0, "Hi")], layout, 2.0, "T", "", ["Top", "Bottom"], "CF733C")
    assert "{\\an7\\pos(24,440)}Top" in doc
    assert "{\\an1\\pos(24,1616)}Bottom" in doc
    assert "{\\pos(540,1028)}Hi" in doc
    assert "Tagline" in doc and "&H003C73CF" in doc  # the accent, as ASS writes it
    assert "Dialogue: 1,0:00:00.00,0:00:02.00,Title,,0,0,0,,{\\pos(540,250)}T" in doc
    assert "Footer,," not in doc


def test_ass_document_footer():
    layout = g.short_layout([g.Region(0, 0, 1080, 1106)], header=False, top=0)
    doc = g.ass_document([(0.0, 1.0, "Hi")], layout, 3.0, footer="All of it {here}", accent="CF733C")
    assert "Dialogue: 1,0:00:00.00,0:00:03.00,Footer,,0,0,0,,{\\pos(540,1416)}All of it \uff5bhere\uff5d" in doc
    assert "Style: Footer,Arial,42,&H003C73CF," in doc


def test_content_bands_find_a_tile_in_black_borders():
    width, height = 64, 48
    gray = bytearray(width * height)
    for y in range(12, 36):
        for x in range(8, 56):
            gray[y * width + x] = 150
    rows, columns = g.content_bands(bytes(gray), width, height)
    assert rows == [(12, 36)]
    assert columns == [(8, 56)]


def test_bands():
    assert g.bands([0, 1, 1, 1, 0, 1], 0.5, minimum=2) == [(1, 4)]
    assert g.bands([1, 1], 0.5, minimum=1) == [(0, 2)]


def test_program_from_the_environment(tmp_path, monkeypatch):
    tool = tmp_path / "ffmpeg"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("GISTCUT_FFMPEG", str(tool))
    with pytest.raises(g.InputError, match="GISTCUT_FFMPEG"):
        g.program("ffmpeg", "")
    tool.chmod(0o755)
    assert g.program("ffmpeg", "") == str(tool)


def test_split_paths():
    out = Path("/v/talk-gistcut.mp4")
    assert g.split_paths(out, 2) == [Path("/v/talk-gistcut-01.mp4"), Path("/v/talk-gistcut-02.mp4")]
    assert g.split_paths(out, 100)[0] == Path("/v/talk-gistcut-001.mp4")


def _box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def _trak(track_id: int, handler: bytes, entry: bytes = b"", chapter: int = 0) -> bytes:
    tkhd = _box(b"tkhd", bytes(12) + track_id.to_bytes(4, "big") + bytes(64))
    tref = _box(b"tref", _box(b"chap", chapter.to_bytes(4, "big"))) if chapter else b""
    hdlr = _box(b"hdlr", bytes(8) + handler + bytes(13))
    stsd = _box(b"stsd", bytes(4) + (1).to_bytes(4, "big") + entry)
    minf = _box(b"minf", _box(b"stbl", stsd))
    return _box(b"trak", tkhd + tref + _box(b"mdia", hdlr + minf))


def _movie() -> bytes:
    """mdat with the bytes `tx3g` in it, then moov with picture, captions and chapters."""
    tx3g = _box(b"tx3g", bytes(6) + b"\x00\x01" + b"FLAG" + bytes(30))
    moov = _box(
        b"moov",
        _box(b"mvhd", bytes(100))
        + _trak(1, b"vide", _box(b"avc1", bytes(8)), chapter=3)
        + _trak(2, b"sbtl", tx3g)
        + _trak(3, b"text", _box(b"text", bytes(8))),
    )
    return _box(b"ftyp", b"isom") + _box(b"mdat", b"....tx3g" + bytes(16) + b"FLAG") + moov


def test_tracks_follow_the_box_structure():
    data = _movie()
    found = g.tracks(data)
    assert [(t.number, t.track_id, t.handler) for t in found] == [
        (0, 1, b"vide"), (1, 2, b"sbtl"), (2, 3, b"text"),
    ]
    assert found[0].chapters == [3]
    assert [t.flags_at is not None for t in found] == [False, True, False]
    at = found[1].flags_at
    assert at is not None and at > data.index(b"moov")
    assert data[at : at + 4] == b"FLAG"


def test_flag_captions_in_place(tmp_path):
    path = tmp_path / "cut.mp4"
    data = _movie()
    path.write_bytes(data)
    g.flag_captions(path)
    changed = path.read_bytes()
    assert len(changed) == len(data)
    assert g.caption_flags(path) == 0xC0000000
    assert changed.count(b"FLAG") == 1  # the bytes in mdat stay
    assert changed.replace(b"\xc0\x00\x00\x00", b"FLAG", 1) == data


def test_flag_captions_needs_one_caption_track(tmp_path):
    path = tmp_path / "cut.mp4"
    path.write_bytes(_box(b"ftyp", b"isom") + _box(b"moov", _trak(1, b"vide")))
    with pytest.raises(g.RunError):
        g.flag_captions(path)
    assert g.read_tracks(tmp_path / "cut.mp4")[0].handler == b"vide"
