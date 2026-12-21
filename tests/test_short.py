"""End-to-end tests for `gistcut.py frame` and `gistcut.py short` with ffmpeg.

The test video imitates a video call: two tiles of 640x360 side by side in
the middle of a 1280x720 picture, black above and below, with a tone as
sound. Its subtitles have one word per cue, as whisper.cpp writes them.

`short` draws text with libass. The ffmpeg of Homebrew is built without it,
so the tests that render a short skip themselves there unless
GISTCUT_FFMPEG points at an ffmpeg that has it (ffmpeg-full); the ffmpeg of
Ubuntu has it, so CI runs them on Ubuntu. The test for the missing filter
uses a stand-in ffmpeg and runs everywhere.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "gistcut" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import gistcut as g  # noqa: E402

FFMPEG = os.environ.get("GISTCUT_FFMPEG") or shutil.which("ffmpeg")
HAS_FFMPEG = bool(FFMPEG and shutil.which("ffprobe"))


def _has_libass() -> bool:
    if not HAS_FFMPEG:
        return False
    done = subprocess.run([FFMPEG, "-hide_banner", "-filters"], capture_output=True, text=True)
    return " subtitles " in done.stdout


needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg and ffprobe")
needs_libass = pytest.mark.skipif(
    not _has_libass(), reason="needs an ffmpeg with libass (set GISTCUT_FFMPEG)"
)

WORDS = (
    "Hello there, this is the first part. Here comes a second sentence, "
    "and it goes on for a while. The end is near now. Thank you all."
).split()


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "cache_dir", lambda: tmp_path / "cache")


def _vtt(folder: Path) -> Path:
    cues = []
    for i, word in enumerate(WORDS):
        start = 0.5 + i * 0.5
        cues.append(f"00:00:{start:06.3f} --> 00:00:{start + 0.4:06.3f}\n{word}\n")
    subs = folder / "call.vtt"
    subs.write_text("WEBVTT\n\n" + "\n".join(cues), encoding="utf-8")
    return subs


@pytest.fixture(scope="module")
def call(tmp_path_factory) -> tuple[Path, Path]:
    if not HAS_FFMPEG:
        pytest.skip("needs ffmpeg and ffprobe")
    folder = tmp_path_factory.mktemp("call")
    video = folder / "call.mp4"
    subprocess.run(
        [
            FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=12",
            "-f", "lavfi", "-i", "smptebars=size=640x360:rate=25:duration=12",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
            "-filter_complex", "[0:v][1:v]hstack,pad=1280:720:0:180:black[v]",
            "-map", "[v]", "-map", "2:a",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-t", "12",
            str(video),
        ],
        check=True,
    )
    return video, _vtt(folder)


@pytest.fixture(scope="module")
def talk(tmp_path_factory) -> tuple[Path, Path, Path]:
    """An audio file with a cover image, as sermons come, and a still picture of 540x960."""
    if not HAS_FFMPEG:
        pytest.skip("needs ffmpeg and ffprobe")
    folder = tmp_path_factory.mktemp("talk")
    audio = folder / "talk.m4a"
    page = folder / "page.png"
    subprocess.run(
        [
            FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=330:duration=12",
            "-c:a", "aac", str(audio),
        ],
        check=True,
    )
    subprocess.run(
        [
            FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=white:s=540x960,drawbox=x=0:y=600:w=540:h=360:color=black:t=fill",
            "-frames:v", "1", str(page),
        ],
        check=True,
    )
    return audio, _vtt(folder), page


PAGE = ["--region", "0", "0", "540", "600", "--top", "0", "--background", "27272a"]


@needs_libass
def test_short_from_audio_over_a_still_picture(talk, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("GISTCUT_FFMPEG", FFMPEG)
    audio, subs, page = talk
    out = tmp_path / "short.mp4"
    code = g.main([
        "short", str(audio), "--subs", str(subs), "--out", str(out), "--image", str(page),
        "--clip", "6.5", "9", "Second", "--clip", "0.5", "3.5", "First",
        *PAGE, "--footer", "The whole talk", "--accent", "CF733C",
    ])
    assert code == 0
    streams = _probe(out)
    assert len(streams) == 2
    picture = next(s for s in streams if s["codec_type"] == "video")
    sound = next(s for s in streams if s["codec_type"] == "audio")
    assert (picture["width"], picture["height"], picture["codec_name"]) == (1080, 1920, "h264")
    assert abs(float(picture["duration"]) - 5.5) < 0.2
    assert abs(float(sound["duration"]) - 5.5) < 0.2
    lines = capsys.readouterr().out.splitlines()
    assert "in short from 0.0 s | original 6.50-9.00 | Second" in lines


@needs_libass
def test_preview_over_a_still_picture_draws_the_footer(talk, capsys, monkeypatch):
    monkeypatch.setenv("GISTCUT_FFMPEG", FFMPEG)
    audio, subs, page = talk
    code = g.main([
        "short", str(audio), "--subs", str(subs), "--out", str(audio.parent / "never.mp4"),
        "--image", str(page), "--clip", "0.5", "3.5", "First", *PAGE,
        "--footer", "FOOTER FOOTER FOOTER", "--preview",
    ])
    assert code == 0
    gray = _gray(Path(capsys.readouterr().out.strip()), 1080, 1920)

    def bright(y0: int, y1: int) -> int:
        return sum(1 for y in range(y0, y1) for x in range(0, 1080, 2) if gray[y * 1080 + x] > 100)

    layout = g.short_layout([g.Region(0, 0, 540, 600)], header=False, top=0)
    assert layout.placed[0].h == 1200 and layout.caption_y == 1300 and layout.footer_y == 1500
    assert bright(0, 1190) > 400 * 540  # the white page from the top
    assert bright(1210, 1250) == 0  # the black part of the page is cropped away, 27272A around
    assert bright(1270, 1330) > 300  # "Hello there,"
    assert bright(1480, 1520) > 200  # the footer, in the default accent CCCCCC
    assert gray[1900 * 1080 + 540] in range(35, 45)  # 27272A as gray


@needs_libass
def test_short_of_an_audio_file_needs_an_image(talk, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GISTCUT_FFMPEG", FFMPEG)
    audio, subs, _page = talk
    code = g.main([
        "short", str(audio), "--subs", str(subs), "--out", str(tmp_path / "s.mp4"),
        "--clip", "0.5", "3.5", "First",
    ])
    assert code == 2
    assert "--image" in caplog.text


def _probe(path: Path) -> list[dict]:
    done = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries",
            "stream=codec_type,codec_name,width,height,duration", "-of", "json", str(path),
        ],
        check=True, capture_output=True, text=True,
    )
    return json.loads(done.stdout)["streams"]


def _gray(png: Path, width: int, height: int) -> bytes:
    done = subprocess.run(
        [
            FFMPEG, "-nostdin", "-loglevel", "error", "-i", str(png),
            "-f", "rawvideo", "-pix_fmt", "gray", "-",
        ],
        check=True, capture_output=True,
    )
    assert len(done.stdout) == width * height
    return done.stdout


TILES = ["--region", "640", "180", "640", "360", "--region", "0", "180", "640", "360"]


@needs_ffmpeg
def test_frame_finds_the_tiles(call, capsys, monkeypatch):
    monkeypatch.setenv("GISTCUT_FFMPEG", FFMPEG)
    video, _subs = call
    assert g.main(["frame", str(video), "--at", "3"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert Path(out[0]).is_file() and out[0].endswith("call-3s.png")
    assert out[1] == "picture: 1280x720"
    assert out[2] == "content rows: 180-540"
    assert out[3] == "content columns in rows 180-540: 0-1280"


@needs_ffmpeg
def test_frame_after_the_end(call, capsys):
    video, _subs = call
    assert g.main(["frame", str(video), "--at", "30"]) == 2


@needs_libass
def test_short_is_portrait_in_the_given_order(call, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("GISTCUT_FFMPEG", FFMPEG)
    video, subs = call
    out = tmp_path / "short.mp4"
    code = g.main([
        "short", str(video), "--subs", str(subs), "--out", str(out),
        "--clip", "6.5", "9", "Second", "--clip", "0.5", "3.5", "First",
        *TILES, "--label", "Right", "--label", "Left",
        "--title", "A title", "--tagline", "A tagline", "--accent", "cf733c",
    ])
    assert code == 0
    streams = _probe(out)
    picture = next(s for s in streams if s["codec_type"] == "video")
    sound = next(s for s in streams if s["codec_type"] == "audio")
    assert (picture["width"], picture["height"], picture["codec_name"]) == (1080, 1920, "h264")
    assert abs(float(picture["duration"]) - 5.5) < 0.2
    assert abs(float(sound["duration"]) - 5.5) < 0.2
    lines = capsys.readouterr().out.splitlines()
    assert "in short from 0.0 s | original 6.50-9.00 | Second" in lines
    assert "in short from 2.5 s | original 0.50-3.50 | First" in lines


@needs_libass
def test_preview_draws_title_labels_and_subtitle(call, capsys, monkeypatch):
    monkeypatch.setenv("GISTCUT_FFMPEG", FFMPEG)
    video, subs = call
    out = video.parent / "never-written.mp4"
    code = g.main([
        "short", str(video), "--subs", str(subs), "--out", str(out),
        "--clip", "0.5", "3.5", "First", *TILES, "--title", "TITLE TITLE TITLE", "--preview",
    ])
    assert code == 0
    png = Path(capsys.readouterr().out.strip())
    assert png.name == "never-written-preview.png" and not out.exists()
    gray = _gray(png, 1080, 1920)

    def bright(y0: int, y1: int, x0: int = 0, x1: int = 1080) -> int:
        return sum(1 for y in range(y0, y1) for x in range(x0, x1, 2) if gray[y * 1080 + x] > 200)

    assert bright(220, 280) > 500  # the title, white on the dark background
    assert bright(0, 150) == 0  # nothing above it
    layout = g.short_layout([g.Region(640, 180, 640, 360)] * 2, True)
    seam = layout.caption_y
    assert seam == 420 + 608
    assert bright(seam - 30, seam + 30, 100, 980) > 300  # "Hello there," on the seam


@needs_libass
def test_short_rejects_a_region_outside_the_picture(call, tmp_path, monkeypatch):
    monkeypatch.setenv("GISTCUT_FFMPEG", FFMPEG)
    video, subs = call
    code = g.main([
        "short", str(video), "--subs", str(subs), "--out", str(tmp_path / "s.mp4"),
        "--clip", "0.5", "3.5", "First", "--region", "700", "180", "640", "360",
    ])
    assert code == 2
    assert not (tmp_path / "s.mp4").exists()


def test_short_needs_libass(tmp_path, monkeypatch, caplog):
    if not shutil.which("ffprobe"):
        pytest.skip("needs ffprobe")
    fake = tmp_path / "ffmpeg"
    fake.write_text("#!/bin/sh\necho ' ... scale V->V Scale the input video size.'\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("GISTCUT_FFMPEG", str(fake))
    video = tmp_path / "v.mp4"
    video.write_bytes(b"not read before the check")
    subs = _vtt(tmp_path)
    code = g.main([
        "short", str(video), "--subs", str(subs), "--out", str(tmp_path / "s.mp4"),
        "--clip", "0.5", "3.5", "First",
    ])
    assert code == 2
    assert "libass" in caplog.text and "ffmpeg-full" in caplog.text


def test_short_dry_run_lists_the_clips_from_the_summary(tmp_path, capsys):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    subs = _vtt(tmp_path)
    summary = tmp_path / "v.gist.md"
    summary.write_text(
        "```gistcut\n0 9 For the cut only\n```\n\n```gistcut-short\n4 5.5 Hook\n0.5 2 Start\n```\n",
        encoding="utf-8",
    )
    code = g.main([
        "short", str(video), "--subs", str(subs), "--out", str(tmp_path / "s.mp4"),
        "--clips", str(summary), "--dry-run",
    ])
    assert code == 0
    assert capsys.readouterr().out.splitlines() == [
        "in short from 0.0 s | original 4.00-5.50 | Hook",
        "in short from 1.5 s | original 0.50-2.00 | Start",
        "Total 3.0 s, 2 clips (dry run)",
    ]


def test_dry_run_names_unsure_words_but_not_corrected_ones(tmp_path, capsys, caplog):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    words = [("One", 0.9), (" tow", 0.2), (" three", 0.45), (" four.", 0.9), (" five", 0.1)]
    subs = tmp_path / "v.json"
    subs.write_text(json.dumps({"language": "en", "segments": [{
        "start": 1.0, "end": 6.0, "text": "One tow three four. five",
        "words": [
            {"word": w, "start": 1.0 + i, "end": 1.5 + i, "probability": p} for i, (w, p) in enumerate(words)
        ],
    }]}), encoding="utf-8")
    fixes = tmp_path / "fixes.txt"
    fixes.write_text("2 tow -> two\n5 five -> 5\n", encoding="utf-8")
    command = [
        "short", str(video), "--subs", str(subs), "--out", str(tmp_path / "s.mp4"),
        "--clip", "1", "4.8", "All", "--dry-run",
    ]
    assert g.main(command) == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        "unsure in short at 1.0 s | original 2.00 | tow | probability 0.20",
        "unsure in short at 2.0 s | original 3.00 | three | probability 0.45",
        "2 unsure words (probability below 0.5)",
        "Total 3.8 s, 1 clips (dry run)",
    ]
    caplog.set_level("INFO")
    assert g.main([*command, "--corrections", str(fixes)]) == 0
    assert "1 unsure words (probability below 0.5)" in capsys.readouterr().out
    assert "1 of 2 corrections are in the clips" in caplog.text
    fixes.write_text("2 twoo -> two\n", encoding="utf-8")
    assert g.main([*command, "--corrections", str(fixes)]) == 2
    assert '"twoo"' in caplog.text


@needs_libass
def test_corrections_reach_the_picture_and_a_missing_font_is_named(call, tmp_path, capsys, monkeypatch, caplog):
    monkeypatch.setenv("GISTCUT_FFMPEG", FFMPEG)
    video, subs = call
    fixes = tmp_path / "fixes.txt"
    fixes.write_text("0.5 Hello -> Goodbye\n", encoding="utf-8")
    written = []
    real = g.ass_document
    monkeypatch.setattr(g, "ass_document", lambda *a, **k: written.append(real(*a, **k)) or written[-1])
    code = g.main([
        "short", str(video), "--subs", str(subs), "--out", str(tmp_path / "s.mp4"),
        "--clip", "0.5", "3.5", "First", "--corrections", str(fixes), "--font", "No Such Font",
    ])
    assert code == 0
    assert "Goodbye there," in written[-1] and "Hello" not in written[-1]
    assert written[-1].count("No Such Font") == 5  # every style
    assert 'Font "No Such Font" not found' in caplog.text


@needs_libass
def test_an_installed_font_gives_no_warning(tmp_path, monkeypatch, caplog):
    g.check_font(FFMPEG, "No Such Font", tmp_path)
    drawn = caplog.text.split("drawn in ")[1].split(";")[0]
    caplog.clear()
    g.check_font(FFMPEG, drawn.split("-")[0], tmp_path)  # the font it fell back to exists
    assert caplog.text == ""


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--clip", "1", "1.2", "Short"], "shorter than 0.5 s"),
        (["--clip", "1", "3", "A", "--accent", "orange"], "--accent"),
        (["--clip", "1", "3", "A", "--title", "x" * 61], "--title"),
        (["--clip", "1", "3", "A", "--label", "a", "--label", "b"], "one label per --region"),
        (["--clip", "1", "3", "A", "--background", "grey"], "--background"),
        (["--clip", "1", "3", "A", "--footer", "x" * 61], "--footer"),
        (["--clip", "1", "3", "A", "--image", "missing.png"], "missing.png"),
        (["--clip", "1", "3", "A", "--corrections", "missing.txt"], "missing.txt"),
        (["--clip", "1", "3", "A", "--font", "Arial, Helvetica"], "--font"),
    ],
)
def test_short_input_errors(tmp_path, caplog, extra, message):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    subs = _vtt(tmp_path)
    code = g.main(["short", str(video), "--subs", str(subs), "--out", str(tmp_path / "s.mp4"), *extra, "--dry-run"])
    assert code == 2
    assert message in caplog.text
