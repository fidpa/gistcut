"""End-to-end tests for `gistcut.py cut` with ffmpeg.

Test videos are built with ffmpeg's lavfi sources. The standard one is 20 s
long with two audio streams: stream 0 is silent, stream 1 a 880 Hz tone, so
the loudness of the cut shows which stream was used. The subtitles have one
sentence every 2 s. Further sources reproduce what broke the first version:
a variable frame rate, sound shorter than the picture, odd frame sizes, an
audio file with a cover image. The caption tests read what a player gets:
the packets of the caption track, their text and the forced flag, and the
same for the subtitle track that carries what is said. The tests
skip themselves when ffmpeg or ffprobe is missing, and use a temporary cache
folder; one locks it, as the sandbox of Claude Code does on macOS.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "gistcut" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import gistcut as g  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg and ffprobe"
)

NAMES = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "cache_dir", lambda: tmp_path / "cache")


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *args], check=True)


def _subs(folder: Path, seconds: int) -> Path:
    names = NAMES.split()
    cues = [
        f"00:00:{i:02d}.000 --> 00:00:{i + 2:02d}.000\nSentence {names[i // 2]}.\n"
        for i in range(0, seconds, 2)
    ]
    subs = folder / "test.vtt"
    subs.write_text("WEBVTT\n\n" + "\n".join(cues), encoding="utf-8")
    return subs


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> tuple[Path, Path]:
    folder = tmp_path_factory.mktemp("media")
    video = folder / "test.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=20",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=20",
        "-map", "0:v", "-map", "1:a", "-map", "2:a",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-t", "20",
        str(video),
    )
    return video, _subs(folder, 20)


def _probe(path: Path) -> dict:
    done = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries",
            "stream=codec_type,duration:format=duration",
            "-show_chapters", "-of", "json", str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)


def _mean_volume(path: Path) -> float:
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af", "volumedetect",
         "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    m = re.search(r"mean_volume: (-?[\d.]+|-inf) dB", done.stderr)
    assert m, done.stderr[-500:]
    return float(m.group(1))


def _cut(video: Path, subs: Path, out: Path, *extra: str) -> int:
    return g.main(["cut", str(video), "--subs", str(subs), "--out", str(out), *extra])


def test_cut_two_clips_with_chapters(media, tmp_path, capsys):
    video, subs = media
    out = tmp_path / "cut.mp4"
    code = _cut(
        video, subs, out,
        "--clip", "4.5", "7", "First", "--clip", "0:13", "0:15", "Second",
        "--audio-track", "1", "--from-label", "ab",
    )
    assert code == 0
    data = _probe(out)
    kinds = [s["codec_type"] for s in data["streams"]]
    assert kinds.count("video") == 1 and kinds.count("audio") == 1
    # First: sentence 4..8 s padded to 3..9 s; Second: 12..16 s padded to 11..17 s
    assert float(data["format"]["duration"]) == pytest.approx(6 + 6 - 0.5, abs=0.15)
    titles = [c["tags"]["title"] for c in data["chapters"]]
    assert titles == ["First (ab 00:03)", "Second (ab 00:11)"]
    printed = capsys.readouterr().out
    assert "in cut from 00:05 | original from 00:11 | Second" in printed
    assert _mean_volume(out) > -40  # stream 1, the tone


def test_default_audio_track_is_the_first(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    assert _cut(video, subs, out, "--clip", "4.5", "7", "First") == 0
    assert _mean_volume(out) < -80  # stream 0, silence


def test_force_replaces_existing_output(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    out.write_bytes(b"old")
    assert _cut(video, subs, out, "--clip", "4.5", "7", "First", "--force") == 0
    assert out.stat().st_size > 1000
    assert not list(tmp_path.glob(".*.part"))


def test_verify_rejects_wrong_length(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    assert _cut(video, subs, out, "--clip", "4.5", "7", "First", "--no-subtitles") == 0
    g.verify(shutil.which("ffprobe"), out, 6.0, 1, [0.0])
    with pytest.raises(g.RunError):
        g.verify(shutil.which("ffprobe"), out, 6.5, 1, [0.0])
    with pytest.raises(g.RunError):
        g.verify(shutil.which("ffprobe"), out, 6.0, 2, [0.0])


def _caption_streams(path: Path) -> list[int]:
    """Stream index of each caption track. The chapter track is not one, though
    ffprobe may call it a subtitle stream, so the handler decides."""
    return [t.number for t in g.read_tracks(path) if t.handler == b"sbtl"]


def _packets(path: Path, stream: int) -> list[tuple[float, int]]:
    """Start and size of every packet in a stream."""
    done = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", str(stream),
            "-show_entries", "packet=pts_time,size", "-of", "json", str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return [(float(p["pts_time"]), int(p["size"])) for p in json.loads(done.stdout)["packets"]]


def _caption_text(path: Path, stream: int) -> str:
    """Text of all captions as stored in the file, joined without separator."""
    done = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path),
         "-map", f"0:{stream}", "-c:s", "text", "-f", "rawvideo", "-"],
        check=True,
        capture_output=True,
    )
    return done.stdout.decode("utf-8")


def _codec(path: Path, stream: int) -> str:
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", str(stream),
         "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def test_cut_has_forced_captions(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    code = _cut(
        video, subs, out, "--clip", "4.5", "7", "First", "--clip", "13", "15", "<b>Bold</b>"
    )
    assert code == 0
    stream, _subtitles = _caption_streams(out)
    assert _codec(out, stream) == "mov_text"
    assert g.caption_flags(out) == 0xC0000000
    starts = [t for t, size in _packets(out, stream) if size > 2]
    assert starts == pytest.approx([0.0, 6.0], abs=0.05)  # second after the crossfade
    text = _caption_text(out, stream)
    assert text.startswith("00:03\u201300:09 \u00b7 First")
    assert text.replace("\u2060", "").endswith("00:11\u201300:17 \u00b7 <b>Bold</b>")
    handlers = {t.track_id: t.handler for t in g.read_tracks(out)}
    references = [i for t in g.read_tracks(out) for i in t.chapters]
    assert references and all(handlers[i] == b"text" for i in references)


def test_no_captions(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    code = _cut(video, subs, out, "--clip", "4.5", "7", "First", "--no-captions", "--no-subtitles")
    assert code == 0
    assert _caption_streams(out) == []
    assert [c["tags"]["title"] for c in _probe(out)["chapters"]] == ["First (from 00:03)"]
    with pytest.raises(g.RunError):
        g.verify(shutil.which("ffprobe"), out, 6.0, 1, [0.0])


def test_verify_rejects_captions_that_differ(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    clips = ("--clip", "4.5", "7", "A", "--clip", "13", "15", "B")
    assert _cut(video, subs, out, *clips, "--no-subtitles") == 0
    ffprobe = shutil.which("ffprobe")
    g.verify(ffprobe, out, 11.5, 2, [0.0, 6.0])
    with pytest.raises(g.RunError):
        g.verify(ffprobe, out, 11.5, 2)  # a caption track nobody asked for
    with pytest.raises(g.RunError):
        g.verify(ffprobe, out, 11.5, 2, [0.0, 6.0], [0.0])  # a subtitle track missing
    with pytest.raises(g.RunError):
        g.verify(ffprobe, out, 11.5, 2, [0.0])  # one caption too many
    with pytest.raises(g.RunError):
        g.verify(ffprobe, out, 11.5, 2, [0.0, 5.5])  # at another time
    [stream] = _caption_streams(out)
    at = g.read_tracks(out)[stream].flags_at
    assert at is not None
    with out.open("r+b") as f:
        f.seek(at)
        f.write(bytes(4))  # the flags as ffmpeg writes them
    with pytest.raises(g.RunError):
        g.verify(ffprobe, out, 11.5, 2, [0.0, 6.0])


def _disposition(path: Path, stream: int) -> dict:
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", str(stream),
         "-show_entries", "stream_disposition=default,forced", "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)["streams"][0]["disposition"]


def test_cut_has_subtitles_with_the_captions(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    assert _cut(video, subs, out, "--clip", "4.5", "7", "A", "--clip", "13", "15", "B") == 0
    _captions, subtitles = _caption_streams(out)
    assert g.caption_flags(out, 0) == 0xC0000000
    assert g.caption_flags(out, 1) == 0
    assert _disposition(out, subtitles) == {"default": 0, "forced": 0}
    # A: 3..9 s in the original, chapter 0..5.5; B: 11..17 s, chapter 5.5..11.5.
    # Each cue of 2 s moves by -3 s or -5.5 s; the captions sit on top for 5 s.
    starts = [t for t, size in _packets(out, subtitles) if size > 2]
    assert starts == pytest.approx([0, 1, 3, 5, 5.5, 6, 6.5, 8.5, 10.5, 11], abs=0.05)
    text = _caption_text(out, subtitles)
    assert text.startswith("00:03\u201300:09 \u00b7 A\nSentence two.")
    assert "Sentence five.Sentence six." in text  # no caption between the clips
    assert text.endswith("Sentence nine.")
    assert "Sentence one." not in text and "Sentence ten." not in text


def test_subtitles_without_captions(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    assert _cut(video, subs, out, "--clip", "4.5", "7", "A", "--no-captions") == 0
    [stream] = _caption_streams(out)
    assert g.caption_flags(out) == 0
    starts = [t for t, size in _packets(out, stream) if size > 2]
    assert starts == pytest.approx([0, 1, 3, 5], abs=0.05)
    assert _caption_text(out, stream) == (
        "Sentence two.Sentence three.Sentence four.Sentence five."
    )


def _language(path: Path, stream: int) -> str | None:
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", str(stream),
         "-show_entries", "stream_tags=language", "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)["streams"][0].get("tags", {}).get("language")


def test_subtitle_track_has_a_language(media, tmp_path):
    video, subs = media
    named = tmp_path / "talk.de.vtt"
    shutil.copy(subs, named)
    out = tmp_path / "cut.mp4"
    clip = ("--clip", "4.5", "7", "A", "--force")
    for source, extra, expected in (
        (named, (), "deu"),
        (named, ("--language", "fr"), "fra"),
        (subs, (), "und"),
    ):
        assert _cut(video, source, out, *clip, *extra) == 0
        captions, subtitles = _caption_streams(out)
        assert _language(out, subtitles) == expected
        assert _language(out, captions) == "und"  # the titles may be in another language
    assert _cut(video, subs, out, *clip, "--language", "german") == 2


def _volume(path: Path, start: float, seconds: float) -> float:
    part = path.with_name("part.wav")
    _ffmpeg("-y", "-i", str(path), "-ss", str(start), "-t", str(seconds), "-vn", str(part))
    return _mean_volume(part)


def test_neighbouring_words_are_silent(media, tmp_path):
    """The tone never stops, so what is silent was switched off by the cut."""
    video, _subs = media
    subs = tmp_path / "words.vtt"
    words = "One two. Three four. Five six. Seven eight. Nine ten."
    subs.write_text(
        "WEBVTT\n\n" + "\n".join(
            f"00:00:{i * 2:02d}.000 --> 00:00:{i * 2 + 2:02d}.000\n {w}\n"
            for i, w in enumerate(words.split())
        ),
        encoding="utf-8",
    )
    out = tmp_path / "cut.mp4"
    clips = ("--clip", "4.5", "7", "A", "--clip", "13", "15", "B")
    assert _cut(video, subs, out, *clips, "--audio-track", "1", "--no-captions") == 0
    # A: 4..8 s, picture 3.5..8.5 s; B: 12..16 s, picture 11.5..16.5 s
    assert float(_probe(out)["format"]["duration"]) == pytest.approx(5 + 5 - 0.5, abs=0.15)
    assert _volume(out, 0.0, 0.3) < -60  # "two."
    assert _volume(out, 0.5, 0.2) > -30  # the first word at full level
    assert _volume(out, 4.2, 0.2) > -30  # the last word of A, up to the crossfade
    assert _volume(out, 4.6, 0.2) < -60  # "Five" and "six." under the crossfade
    assert _volume(out, 5.05, 0.2) > -30  # the first word of B
    assert _volume(out, 9.1, 0.3) < -60  # "Nine"
    [stream] = _caption_streams(out)
    assert _caption_text(out, stream) == "Three four.Seven eight."


def test_transcribe_names_the_language(media, tmp_path, monkeypatch):
    """A stand-in for whisper-cli writes the file that the real one would."""
    video, _subs = media
    whisper = tmp_path / "whisper-cli"
    whisper.write_text(
        "#!/bin/sh\n"
        'while [ $# -gt 0 ]; do [ "$1" = "-of" ] && out="$2"; shift; done\n'
        "printf 'WEBVTT\\n\\n00:00:01.000 --> 00:00:02.000\\n Hello.\\n' > \"$out.vtt\"\n",
        encoding="utf-8",
    )
    whisper.chmod(0o755)
    model = tmp_path / "model.bin"
    model.write_bytes(b"")
    monkeypatch.setenv("GISTCUT_WHISPER_CLI", str(whisper))
    out = tmp_path / "talk.vtt"
    call = ["transcribe", str(video), "--model", str(model), "--out", str(out), "--force"]
    assert g.main([*call, "--language", "de"]) == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith("WEBVTT\nLanguage: de\n\n00:00:01.000")
    assert g.read_words(text) == [(1.0, "Hello.")]
    assert g.main([*call, "--language", "auto"]) == 0
    assert "Language" not in out.read_text(encoding="utf-8")


def test_split_writes_one_file_per_clip(media, tmp_path, capsys):
    video, subs = media
    out = tmp_path / "cut.mp4"
    code = _cut(
        video, subs, out, "--clip", "4.5", "7", "A", "--clip", "13", "15", "B", "--split"
    )
    assert code == 0
    assert not out.exists()
    first, second = tmp_path / "cut-01.mp4", tmp_path / "cut-02.mp4"
    for path, title in ((first, "A (from 00:03)"), (second, "B (from 00:11)")):
        data = _probe(path)
        assert float(data["format"]["duration"]) == pytest.approx(6.0, abs=0.15)
        assert data["chapters"] == []
        captions, _subtitles = _caption_streams(path)
        assert [t for t, size in _packets(path, captions) if size > 2] == pytest.approx([0.0])
        assert g.caption_flags(path) == 0xC0000000
        assert _tags(path)["title"] == title
    assert _caption_text(second, _caption_streams(second)[1]).endswith("Sentence nine.")
    printed = capsys.readouterr().out
    assert "file cut-02.mp4 | 00:06 | original from 00:11 | B" in printed


def _tags(path: Path) -> dict:
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(done.stdout)["format"].get("tags", {})


def test_split_stops_before_encoding_if_a_file_exists(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    (tmp_path / "cut-02.mp4").write_bytes(b"old")
    code = _cut(
        video, subs, out, "--clip", "4.5", "7", "A", "--clip", "13", "15", "B", "--split"
    )
    assert code == 2
    assert not (tmp_path / "cut-01.mp4").exists()
    assert (tmp_path / "cut-02.mp4").read_bytes() == b"old"


def test_clips_from_the_summary(media, tmp_path):
    video, subs = media
    summary = tmp_path / "test.gist.md"
    summary.write_text(
        "# Summary\n\n| From | To |\n|---|---|\n| [00:04] | [00:07] |\n\n"
        "```gistcut\n# picked\n[00:04] [00:07] Price: \"$5\" `now`\n13 15 Second\n```\n",
        encoding="utf-8",
    )
    out = tmp_path / "cut.mp4"
    code = g.main(["cut", str(video), "--subs", str(subs), "--clips", str(summary), "--out", str(out)])
    assert code == 0
    titles = [c["tags"]["title"] for c in _probe(out)["chapters"]]
    assert titles == ['Price: "$5" `now` (from 00:03)', "Second (from 00:11)"]


def test_clips_and_clip_together(media, tmp_path, capsys):
    video, subs = media
    listing = tmp_path / "clips.txt"
    listing.write_text("4.5\t7\tFirst\n", encoding="utf-8")
    out = tmp_path / "cut.mp4"
    code = _cut(video, subs, out, "--clips", str(listing), "--clip", "13", "15", "Second", "--dry-run")
    assert code == 0
    printed = capsys.readouterr().out
    assert "original from 00:03 | First" in printed
    assert "original from 00:11 | Second" in printed


def test_cut_needs_clips(media, tmp_path):
    video, subs = media
    assert g.main(["cut", str(video), "--subs", str(subs), "--out", str(tmp_path / "c.mp4")]) == 2


def test_audio_track_out_of_range(media, tmp_path):
    video, subs = media
    out = tmp_path / "cut.mp4"
    assert _cut(video, subs, out, "--clip", "4", "7", "First", "--audio-track", "2") == 2
    assert not out.exists()


def test_clip_after_end_of_subtitles(media, tmp_path):
    video, subs = media
    assert _cut(video, subs, tmp_path / "cut.mp4", "--clip", "30", "40", "Late") == 2


def test_clip_after_end_of_video_is_left_out(media, tmp_path, caplog):
    video, _ = media
    subs = _subs(tmp_path, 30)  # subtitles run 10 s longer than the video
    out = tmp_path / "cut.mp4"
    code = _cut(video, subs, out, "--clip", "4.5", "7", "First", "--clip", "25", "27", "Late")
    assert code == 0
    assert [c["tags"]["title"] for c in _probe(out)["chapters"]] == ["First (from 00:03)"]
    assert "Late starts after the end of the video" in caplog.text


def test_output_must_not_be_the_video(media, tmp_path):
    video, subs = media
    copy = tmp_path / "talk.mp4"
    shutil.copyfile(video, copy)
    size = copy.stat().st_size
    assert _cut(copy, subs, copy, "--clip", "4.5", "7", "First", "--force") == 2
    assert copy.stat().st_size == size


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_read_only_folder_fails_before_encoding(media, tmp_path):
    video, subs = media
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        assert _cut(video, subs, locked / "cut.mp4", "--clip", "4.5", "7", "First") == 2
    finally:
        locked.chmod(0o755)
    assert not (tmp_path / "cache").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_cut_works_when_the_cache_is_locked(media, tmp_path, monkeypatch, caplog):
    """The sandbox of Claude Code on macOS lets nothing write to ~/Library/Caches."""
    caplog.set_level(logging.INFO, logger="gistcut")
    video, subs = media
    locked = tmp_path / "locked"
    locked.mkdir()
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(g, "cache_dir", lambda: locked / "gistcut")
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    locked.chmod(0o555)
    try:
        assert _cut(video, subs, tmp_path / "cut.mp4", "--clip", "4.5", "7", "First") == 0
    finally:
        locked.chmod(0o755)
    assert (tmp_path / "cut.mp4").stat().st_size > 1000
    assert list(temp.iterdir()) == []
    assert not (locked / "gistcut").exists()
    assert "Cannot write to" in caplog.text


def test_variable_frame_rate(tmp_path):
    video = tmp_path / "vfr.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=20",
        "-f", "lavfi", "-i", "sine=duration=20",
        "-vf", "select='lt(t,4)+gt(t,14)+not(mod(n,50))'", "-fps_mode", "vfr",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(video),
    )
    out = tmp_path / "cut.mp4"
    code = _cut(video, _subs(tmp_path, 20), out, "--clip", "4.5", "7", "A", "--clip", "13", "15", "B")
    assert code == 0
    assert float(_probe(out)["format"]["duration"]) == pytest.approx(11.5, abs=0.15)


def test_sound_shorter_than_picture(tmp_path):
    video = tmp_path / "short-sound.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=20",
        "-f", "lavfi", "-i", "sine=duration=19.4",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(video),
    )
    out = tmp_path / "cut.mp4"
    assert _cut(video, _subs(tmp_path, 20), out, "--clip", "16.5", "19", "Last") == 0


def test_odd_frame_size(tmp_path):
    video = tmp_path / "odd.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=321x241:rate=25:duration=10",
        "-f", "lavfi", "-i", "sine=duration=10",
        "-c:v", "libx264", "-pix_fmt", "yuv444p", "-c:a", "aac", "-shortest", str(video),
    )
    out = tmp_path / "cut.mp4"
    assert _cut(video, _subs(tmp_path, 10), out, "--clip", "2.5", "5", "A") == 0


def test_audio_file_with_cover_image(tmp_path):
    audio = tmp_path / "podcast.m4a"
    cover = tmp_path / "cover.png"
    _ffmpeg("-f", "lavfi", "-i", "color=c=red:size=64x64", "-frames:v", "1", str(cover))
    _ffmpeg(
        "-f", "lavfi", "-i", "sine=duration=10", "-i", str(cover),
        "-map", "0:a", "-map", "1:v", "-c:a", "aac", "-c:v", "png",
        "-disposition:v", "attached_pic", str(audio),
    )
    assert _cut(audio, _subs(tmp_path, 10), tmp_path / "cut.mp4", "--clip", "2.5", "5", "A") == 2
    assert g.main(["inspect", str(audio)]) == 0


def test_inspect_lists_tracks_and_subtitles(tmp_path, capsys):
    video = tmp_path / "talk.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3",
        "-f", "lavfi", "-i", "sine=duration=3", "-f", "lavfi", "-i", "sine=duration=3",
        "-map", "0:v", "-map", "1:a", "-map", "2:a",
        "-metadata:s:a:0", "language=deu", "-metadata:s:a:1", "language=eng",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(video),
    )
    for name in ("talk.de.srt", "talk.vtt", "other.vtt"):
        (tmp_path / name).write_text("", encoding="utf-8")
    assert g.main(["inspect", str(video)]) == 0
    out = capsys.readouterr().out
    assert "picture: 320x240, h264" in out
    assert "audio track 0: deu" in out and "audio track 1: eng" in out
    assert f"subtitles: {tmp_path / 'talk.de.srt'}" in out
    assert f"subtitles: {tmp_path / 'talk.vtt'}" in out
    assert "other.vtt" not in out


def test_inspect_audio_file(tmp_path, capsys):
    audio = tmp_path / "talk.m4a"
    _ffmpeg("-f", "lavfi", "-i", "sine=duration=3", "-c:a", "aac", str(audio))
    assert g.main(["inspect", str(audio)]) == 0
    out = capsys.readouterr().out
    assert "picture: none (audio only: summary yes, cut no)" in out
    assert "subtitles: none next to the file" in out
