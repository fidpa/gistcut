"""Unit tests for gistcut.py: reading subtitles, sentence bounds, snapping,
merging, the filter graph, chapters, the condensed transcript and input checks.

The rolling-caption sample below is written for these tests. It keeps the
shapes that broke a naive reader before: a cue that starts with a line made of
one space, repeat cues of 10 ms, a one-word cue without word stamps, ordinals
and abbreviations that end in a period.

Run:
    python3 -m pytest tests -q
"""

import math
import sys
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
    ],
)
def test_numbers_with_period(word, following, ends):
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
