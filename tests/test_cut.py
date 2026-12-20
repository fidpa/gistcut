"""End-to-end tests for `gistcut.py cut` with ffmpeg.

Test videos are built with ffmpeg's lavfi sources. The standard one is 20 s
long with two audio streams: stream 0 is silent, stream 1 a 880 Hz tone, so
the loudness of the cut shows which stream was used. The subtitles have one
sentence every 2 s. Further sources reproduce what broke the first version:
a variable frame rate, sound shorter than the picture, odd frame sizes, an
audio file with a cover image. The tests skip themselves when ffmpeg or
ffprobe is missing, and use a temporary cache folder.
"""

import json
import os
import re
import shutil
import subprocess
import sys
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
    assert _cut(video, subs, out, "--clip", "4.5", "7", "First") == 0
    g.verify(shutil.which("ffprobe"), out, 6.0, 1)
    with pytest.raises(g.RunError):
        g.verify(shutil.which("ffprobe"), out, 6.5, 1)
    with pytest.raises(g.RunError):
        g.verify(shutil.which("ffprobe"), out, 6.0, 2)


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
