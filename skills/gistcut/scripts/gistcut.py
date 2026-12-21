#!/usr/bin/env python3
"""Condense subtitles, transcribe with whisper.cpp, and cut highlights into one MP4.

Three subcommands, used by the gistcut skill for Claude Code and usable on their own:

    transcript SUBS    one line per block of seconds, to read a long recording whole
    transcribe MEDIA   word-level WebVTT from whisper.cpp, for recordings without subtitles
    cut VIDEO          clips snapped to sentence boundaries, joined with crossfades,
                       one chapter and one caption per clip

Only the standard library is used. ffmpeg and ffprobe are needed for `cut` and
`transcribe`, whisper-cli (whisper.cpp) only for `transcribe`.

Exit codes: 0 success, 1 the run failed, 2 invalid input or a missing program,
130 interrupted.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from types import FrameType

__version__ = "0.2.1"

logger = logging.getLogger("gistcut")

# ===== Constants =====
CROSSFADE = 0.5  # seconds of crossfade between two clips
PAD = 1.0  # seconds before the start of a sentence and after its end
WINDOW = 60.0  # how far to look for a sentence boundary
MIN_LENGTH = 2.0  # shorter clips are an input error
MAX_TITLE = 120
GAP = 90  # seconds without subtitles that `transcript` reports
CAPTION = 5.0  # seconds a caption shows at the start of a clip
CAPTION_WIDTH = 42  # a longer caption puts the title on a second line
# tx3g display flags "some samples are forced" and "all samples are forced".
# QuickTime, Quick Look and VLC show a track with these flags without being
# asked; ffmpeg writes 0 here and has no option for it.
CAPTION_FLAGS = 0xC0000000
TIMEOUT_PROBE = 120
TIMEOUT_CUT = 7200
TIMEOUT_TRANSCRIBE = 6 * 3600

CUE_PATTERN = re.compile(
    r"^(?:(\d+):)?(\d\d):(\d\d[.,]\d+)\s+-->\s+(?:(\d+):)?(\d\d):(\d\d[.,]\d+)"
)
STAMP_PATTERN = re.compile(r"<(\d+):(\d\d):(\d\d\.\d+)><c(?:\.[^>]*)?>(.*?)</c>")
TAG_PATTERN = re.compile(r"<[^>]+>|\{\\[^}]*\}")
# Abbreviations that end in a period but do not end a sentence.
NO_SENTENCE_END = re.compile(
    r"^(z\.b\.|bzw\.|ca\.|dr\.|st\.|e\.g\.|i\.e\.|mr\.|mrs\.|ms\.|vs\.|prof\.)$",
    re.IGNORECASE,
)
# A number of one or two digits with a period is an ordinal (German "am 1.
# August", "am 19. wieder") when a lower-case word or a month follows; before
# any other word it ends a sentence ("um 11. Ich bin", "with an 8. Nobody").
ORDINAL = re.compile(r"^\d{1,2}\.$")
MONTHS = frozenset(
    "januar jänner februar märz april mai juni juli august september oktober november dezember "
    "january february march may june july october december".split()
)
# Quotes and brackets around a word: straight, curly (U+201C, U+201D, U+201E,
# U+2019) and guillemets (U+00BB, U+00AB)
QUOTES = "\"')](['" + "".join(map(chr, (0x201C, 0x201D, 0x201E, 0x2019, 0xBB, 0xAB)))
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
LANGUAGE_PATTERN = re.compile(r"[a-z]{2,3}|auto")  # used with fullmatch


class InputError(ValueError):
    """Invalid input or a missing program, exit 2."""


class RunError(RuntimeError):
    """A program failed or the result did not pass the check, exit 1."""


class Interrupted(Exception):
    """SIGTERM or SIGINT during the run."""


@dataclass
class Clip:
    """A stretch of the original recording, times in seconds."""

    start: float
    end: float
    title: str


# ===== Pure functions =====


def _seconds(h: str | None, m: str, s: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + float(s.replace(",", "."))


def clock(sec: float) -> str:
    """Formats seconds as h:mm:ss or mm:ss (rounded down)."""
    s = int(sec)
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60:02d}:{s % 60:02d}"


def parse_time(value: str) -> float:
    """Reads `3768`, `3768.5`, `62:48` or `1:02:48` as seconds.

    Raises:
        InputError: if the value is not a time.
    """
    parts = value.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise InputError(f"Not a time: {value}")
    try:
        numbers = [float(p) for p in parts]
    except ValueError as e:
        raise InputError(f"Not a time: {value}") from e
    if any(not math.isfinite(n) or n < 0 for n in numbers):
        raise InputError(f"Not a time: {value}")
    if len(parts) > 1 and any(n >= 60 for n in numbers[1:]):
        raise InputError(f"Not a time: {value}")
    seconds = 0.0
    for n in numbers:
        seconds = seconds * 60 + n
    return seconds


def cues(text: str) -> list[tuple[float, float, list[str]]]:
    """Splits WebVTT or SRT into cues of (start, end, text lines).

    In rolling captions only empty lines separate cues; a line made of one
    space belongs to the cue, because those captions start that way. In other
    subtitles a line of only spaces separates cues as well. Lines before the
    timing line, such as SRT numbers and WebVTT cue names, are dropped, and so
    are empty lines at the end of a cue.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not is_rolling(text):
        text = re.sub(r"(?m)^[ \t]+$", "", text)
    result = []
    for block in re.split(r"\n\n+", text):
        lines = block.split("\n")
        idx = next((i for i, line in enumerate(lines) if CUE_PATTERN.match(line)), None)
        if idx is None:
            continue
        m = CUE_PATTERN.match(lines[idx])
        assert m is not None
        g = m.groups()
        content = lines[idx + 1 :]
        while content and content[-1] == "":
            content.pop()
        result.append((_seconds(*g[:3]), _seconds(*g[3:]), content))
    return result


def is_rolling(text: str) -> bool:
    """Rolling captions carry word stamps like `<00:00:01.240><c> word</c>`."""
    return re.search(r"><c[.>]", text) is not None


def clean(line: str) -> str:
    """Removes markup and entities from a subtitle line."""
    return html.unescape(TAG_PATTERN.sub("", line)).strip()


def read_words(text: str) -> list[tuple[float, str]]:
    """Reads the words of a subtitle file with their start time.

    Rolling captions repeat the previous line in every cue; only the last line
    is new, and cues of at most 10 ms only repeat. The first word of the new
    line has the start time of the cue, the others carry their own stamps. A
    new line without stamps (a one-word cue) gives the cue start to all its
    words. Other subtitles (written by hand, SRT, whisper.cpp with one word per
    cue) are read whole, every word with the start time of its cue.

    Args:
        text: content of a WebVTT or SRT file.

    Returns:
        List of (start in seconds, word) in file order.
    """
    rolling = is_rolling(text)
    words: list[tuple[float, str]] = []
    for start, end, content in cues(text):
        if not content:
            continue
        if rolling:
            if end - start <= 0.011:
                continue
            new = [content[-1]]
        else:
            new = content
        for line in new:
            if rolling:
                front = line.split("<", 1)[0]
                for word in front.split():
                    words.append((start, word))
                for h, mi, s, word in STAMP_PATTERN.findall(line):
                    if word.strip():
                        words.append((_seconds(h, mi, s), word.strip()))
            else:
                for word in clean(line).split():
                    words.append((start, word))
    return words


def ends_sentence(word: str, following: str | None = None) -> bool:
    """True for a word on `.`, `?` or `!`, quotes and brackets aside.

    Abbreviations such as `e.g.` or `z.B.` do not end a sentence. A number of
    one or two digits with a period does not either, if the following word
    starts in lower case or names a month (`am 1. August`).

    Args:
        word: the word to test.
        following: the next word, None at the end of the subtitles.
    """
    bare = word.strip(QUOTES)
    if not bare.endswith((".", "?", "!")) or NO_SENTENCE_END.match(bare):
        return False
    if ORDINAL.match(bare) and following:
        nxt = following.strip(QUOTES)
        return not (nxt[:1].islower() or nxt.rstrip(".,;:").lower() in MONTHS)
    return True


def sentence_bounds(
    words: list[tuple[float, str]], final: float | None = None
) -> tuple[list[float], list[float]]:
    """Finds sentence starts and sentence ends in the word list.

    A sentence ends at the next word time after its last word. With word
    stamps that is the start of the following word. In subtitles with one
    time per cue, the following word often shares the cue's time; the end is
    then the start of the next cue, so that a clip never stops inside the
    cue that holds the end of the sentence. Where no later word time exists,
    the sentence ends at `final` (the end of the last cue), or 1 s after the
    word if `final` is not later. A sentence starts at the time of its first
    word, which in such subtitles is the start of the cue.

    Args:
        words: result of `read_words`.
        final: end of the last cue in seconds, from `subtitles_end`.

    Returns:
        (sentence starts, sentence ends), each ascending, in seconds.
    """
    if not words:
        return [], []
    starts = [words[0][0]]
    ends: list[float] = []
    for i, (sec, word) in enumerate(words):
        following = words[i + 1][1] if i + 1 < len(words) else None
        if not ends_sentence(word, following):
            continue
        if i + 1 < len(words):
            starts.append(words[i + 1][0])
        later = next((t for t, _ in words[i + 1 :] if t > sec), None)
        if later is None:
            later = final if final is not None and final > sec else sec + 1.0
        ends.append(later)
    return sorted(set(starts)), sorted(set(ends))


def subtitles_end(text: str, words: list[tuple[float, str]]) -> float:
    """End of the subtitles: the end of the last cue, at least the last word plus 1 s."""
    last_cue = max((end for _start, end, _lines in cues(text)), default=0.0)
    return max(last_cue, words[-1][0] + PAD) if words else last_cue


def snap(
    begin: float,
    finish: float,
    bounds: tuple[list[float], list[float]],
    duration: float,
    title: str = "",
) -> Clip:
    """Snaps a wished stretch to sentence boundaries.

    The clip starts at the last sentence start at or before `begin`, minus
    1 s, and ends at the first sentence end at or after `finish`, plus 1 s,
    kept within [0, duration]. Without a boundary within 60 s the value stays
    as given.

    Args:
        begin: wished start in seconds.
        finish: wished end in seconds.
        bounds: result of `sentence_bounds`.
        duration: length of the recording in seconds.
        title: title of the clip.

    Returns:
        The snapped clip.
    """
    starts, ends = bounds
    before = [a for a in starts if begin - WINDOW <= a <= begin]
    if before:
        start = before[-1] - PAD
    else:
        logger.warning("No sentence boundary before %s, start left as given", clock(begin))
        start = begin
    after = [e for e in ends if finish <= e <= finish + WINDOW]
    if after:
        end = after[0] + PAD
    else:
        logger.warning("No sentence boundary after %s, end left as given", clock(finish))
        end = finish
    return Clip(max(0.0, start), min(duration, end), title)


def merge(clips: list[Clip]) -> list[Clip]:
    """Sorts by time in the recording and merges overlapping clips.

    Args:
        clips: snapped clips in any order.

    Returns:
        Clips in recording order without overlap.

    Raises:
        InputError: if a clip is shorter than 2 s.
    """
    result: list[Clip] = []
    for c in sorted(clips, key=lambda x: x.start):
        if result and c.start < result[-1].end:
            last = result[-1]
            last.end = max(last.end, c.end)
            if c.title and c.title not in last.title.split(" / "):
                last.title = f"{last.title} / {c.title}"
        else:
            result.append(Clip(c.start, c.end, c.title))
    for c in result:
        if c.end - c.start < MIN_LENGTH:
            raise InputError(f"The clip from {clock(c.start)} is shorter than 2 s")
    return result


def lengths(clips: list[Clip], fps: Fraction) -> list[float]:
    """Length of each clip, rounded to whole frames."""
    return [float(round(Fraction(c.end - c.start) * fps) / fps) for c in clips]


def total(d: list[float], crossfade: float = CROSSFADE) -> float:
    """Length of the cut: sum of the clips minus the crossfades."""
    return sum(d) - (len(d) - 1) * crossfade


def filtergraph(
    d: list[float],
    track: int = 0,
    crossfade: float = CROSSFADE,
    fps: Fraction | None = None,
    video: int = 0,
) -> str:
    """Builds the filter_complex for N inputs with xfade and acrossfade.

    Every clip is brought to a constant frame rate before it is trimmed, so a
    source with a variable frame rate (screen recordings with still phases)
    keeps its full length, and to even width and height, which H.264 in
    yuv420p requires.

    Args:
        d: length of each clip in seconds (from `lengths`).
        track: index of the audio stream among the audio streams of the input.
        crossfade: length of the crossfade in seconds.
        fps: frame rate of the cut; None keeps the source timing.
        video: index of the picture among the video streams of the input.

    Returns:
        filter_complex with the outputs `[vout]` and `[aout]`.
    """
    parts = []
    rate = f"fps={fps.numerator}/{fps.denominator}," if fps else ""
    for i, di in enumerate(d):
        parts.append(
            f"[{i}:v:{video}]{rate}trim=duration={di:.6f},setpts=PTS-STARTPTS,"
            f"scale=trunc(iw/2)*2:trunc(ih/2)*2,settb=AVTB,format=yuv420p[v{i}]"
        )
        parts.append(
            f"[{i}:a:{track}]atrim=duration={di:.6f},asetpts=PTS-STARTPTS,"
            f"aresample=48000[a{i}]"
        )
    if len(d) == 1:
        parts.append("[v0]null[vout]")
        parts.append("[a0]anull[aout]")
        return ";".join(parts)
    prev_v, prev_a = "v0", "a0"
    for i in range(1, len(d)):
        offset = sum(d[:i]) - i * crossfade
        out_v = "vout" if i == len(d) - 1 else f"vx{i}"
        out_a = "aout" if i == len(d) - 1 else f"ax{i}"
        parts.append(
            f"[{prev_v}][v{i}]xfade=transition=fade:duration={crossfade}"
            f":offset={offset:.6f}[{out_v}]"
        )
        parts.append(f"[{prev_a}][a{i}]acrossfade=d={crossfade}[{out_a}]")
        prev_v, prev_a = out_v, out_a
    return ";".join(parts)


def chapter_times(d: list[float], crossfade: float = CROSSFADE) -> list[tuple[float, float]]:
    """Start and end of every chapter in the cut, in seconds.

    A chapter starts with the crossfade before it.
    """
    starts = [sum(d[:i]) - i * crossfade for i in range(len(d))]
    ends = [*starts[1:], total(d, crossfade)]
    return list(zip(starts, ends, strict=True))


def _escape(value: str) -> str:
    for char in ("\\", "=", ";", "#", "\n"):
        value = value.replace(char, "\\" + char)
    return value


def chapter_title(c: Clip, label: str = "from") -> str:
    """Chapter title with the original time, such as `Title (from 1:02:39)`."""
    return f"{c.title} ({label} {clock(c.start)})"


def chapter_metadata(clips: list[Clip], d: list[float], label: str = "from") -> str:
    """Content of the FFMETADATA1 file with one chapter per clip."""
    lines = [";FFMETADATA1"]
    for c, (start, end) in zip(clips, chapter_times(d), strict=True):
        lines += [
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={round(start * 1000)}",
            f"END={round(end * 1000)}",
            f"title={_escape(chapter_title(c, label))}",
        ]
    return "\n".join(lines) + "\n"


def _escape_caption(value: str) -> str:
    """Keeps `<b>`, `{\\an8}` and `\\N` in a caption from being read as markup.

    A word joiner (U+2060, not drawn) after `<`, `{` and `\\` breaks the
    pattern, and the text arrives as written. One inside `-->` keeps a title
    that looks like an SRT timing line from being read as one.
    """
    for char in ("\\", "<", "{"):
        value = value.replace(char, char + "\u2060")
    return value.replace("-->", "--\u2060>")


def caption_text(c: Clip) -> str:
    """Caption for a clip: start and end in the original, a dot, the title.

    `07:13`, an en dash (U+2013), `09:40`, a space, a middle dot (U+00B7), a
    space and the title.

    A caption longer than 42 characters puts the title on a second line.
    """
    span = f"{clock(c.start)}\u2013{clock(c.end)}"
    text = f"{span} \u00b7 {c.title}"
    if len(text) > CAPTION_WIDTH:
        text = f"{span}\n{c.title}"
    return _escape_caption(text)


def caption_times(d: list[float], crossfade: float = CROSSFADE) -> list[tuple[float, float]]:
    """Start and end of every caption in the cut, in seconds.

    The first caption starts at 0, every other one when the crossfade into
    its clip is over. A caption lasts 5 s, at most to the end of its chapter.
    """
    result = []
    for i, (start, end) in enumerate(chapter_times(d, crossfade)):
        begin = start if i == 0 else start + crossfade
        result.append((begin, min(begin + CAPTION, end)))
    return result


def _srt_time(sec: float) -> str:
    ms = round(sec * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def caption_srt(clips: list[Clip], d: list[float]) -> str:
    """SRT with one caption per clip."""
    blocks = []
    for i, (c, (start, end)) in enumerate(zip(clips, caption_times(d), strict=True), 1):
        blocks.append(f"{i}\n{_srt_time(start)} --> {_srt_time(end)}\n{caption_text(c)}\n")
    return "\n".join(blocks)


# ===== MP4 boxes =====


@dataclass
class Track:
    """What the check of the cut reads from one `trak` box."""

    number: int  # position among the tracks, the stream index in ffprobe
    track_id: int
    handler: bytes  # b"vide", b"soun", b"sbtl" for captions, b"text" for chapters
    chapters: list[int]  # track IDs this track names as its chapter track
    flags_at: int | None  # file offset of the tx3g display flags


def _boxes(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """Yields (type, start of the content, end) for each box in data[start:end]."""
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos : pos + 4], "big")
        header = 8
        if size == 1:
            size = int.from_bytes(data[pos + 8 : pos + 16], "big")
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield bytes(data[pos + 4 : pos + 8]), pos + header, pos + size
        pos += size


def _child(data: bytes, span: tuple[int, int] | None, kind: bytes) -> tuple[int, int] | None:
    if span is None:
        return None
    return next(((s, e) for k, s, e in _boxes(data, *span) if k == kind), None)


def tracks(data: bytes, base: int = 0) -> list[Track]:
    """Reads the tracks of an MP4 from its top-level boxes.

    Only the box structure is followed, so bytes that happen to spell a box
    type inside the media data do not count.

    Args:
        data: top-level boxes, at least the whole `moov`.
        base: file offset of data[0], added to `flags_at`.
    """
    moov = _child(data, (0, len(data)), b"moov")
    if moov is None:
        return []
    result = []
    for kind, start, end in _boxes(data, *moov):
        if kind != b"trak":
            continue
        trak = (start, end)
        track_id = 0
        tkhd = _child(data, trak, b"tkhd")
        if tkhd:
            at = tkhd[0] + (20 if data[tkhd[0]] == 1 else 12)
            track_id = int.from_bytes(data[at : at + 4], "big")
        chap = _child(data, _child(data, trak, b"tref"), b"chap")
        chapters = []
        if chap:
            chapters = [
                int.from_bytes(data[i : i + 4], "big") for i in range(chap[0], chap[1] - 3, 4)
            ]
        mdia = _child(data, trak, b"mdia")
        hdlr = _child(data, mdia, b"hdlr")
        handler = bytes(data[hdlr[0] + 8 : hdlr[0] + 12]) if hdlr else b""
        stsd = _child(data, _child(data, _child(data, mdia, b"minf"), b"stbl"), b"stsd")
        flags_at = None
        if stsd:
            # stsd: version and flags, entry count, then the sample entries;
            # tx3g: 6 reserved bytes and a data reference index before the flags
            entry = _child(data, (stsd[0] + 8, stsd[1]), b"tx3g")
            if entry:
                flags_at = base + entry[0] + 8
        result.append(Track(len(result), track_id, handler, chapters, flags_at))
    return result


def read_tracks(path: Path) -> list[Track]:
    """Reads the tracks of an MP4 file; only its `moov` box is loaded."""
    with path.open("rb") as f:
        length = f.seek(0, os.SEEK_END)
        pos = 0
        while pos + 8 <= length:
            f.seek(pos)
            head = f.read(16)
            size, kind, header = int.from_bytes(head[:4], "big"), head[4:8], 8
            if size == 1:
                size, header = int.from_bytes(head[8:16], "big"), 16
            elif size == 0:
                size = length - pos
            if size < header:
                break
            if kind == b"moov":
                f.seek(pos)
                return tracks(f.read(size), pos)
            pos += size
    return []


def _caption_track(path: Path) -> Track:
    found = [t for t in read_tracks(path) if t.handler == b"sbtl"]
    if len(found) != 1 or found[0].flags_at is None:
        raise RunError(f"The cut has {len(found)} caption tracks instead of 1")
    return found[0]


def flag_captions(path: Path) -> None:
    """Marks the caption track as forced, so that players show it unasked.

    ffmpeg's `forced` disposition only writes a `kind` box that QuickTime,
    Quick Look and VLC ignore; they read the tx3g display flags. The 4 bytes
    are written in place, the size of the file stays the same.

    Raises:
        RunError: if the file has not exactly one caption track.
    """
    at = _caption_track(path).flags_at
    assert at is not None
    with path.open("r+b") as f:
        f.seek(at)
        f.write(CAPTION_FLAGS.to_bytes(4, "big"))


def caption_flags(path: Path) -> int:
    """Display flags of the caption track.

    Raises:
        RunError: if the file has not exactly one caption track.
    """
    at = _caption_track(path).flags_at
    assert at is not None
    with path.open("rb") as f:
        f.seek(at)
        return int.from_bytes(f.read(4), "big")


def transcript_lines(text: str, block: int = 60) -> tuple[list[str], list[str]]:
    """Condenses subtitles to one line per block of seconds.

    Each line reads `[19:32 t=1172] text`; `t` is the start in whole seconds.
    Rolling captions repeat lines, so a line equal to the one before it is
    dropped for them.

    Args:
        text: content of a WebVTT or SRT file.
        block: seconds per line.

    Returns:
        (lines, notes); notes name every stretch of more than 90 s without
        subtitles and end with the number of lines and words.
    """
    rolling = is_rolling(text)
    blocks: list[tuple[int, list[str]]] = []
    notes: list[str] = []
    previous_line: str | None = None
    previous_start: int | None = None
    for start_f, _end, content in cues(text):
        start = int(start_f)
        for raw in content:
            line = clean(raw)
            if not line or (rolling and line == previous_line):
                continue
            previous_line = line
            if previous_start is not None and start - previous_start > GAP:
                notes.append(f"Gap without subtitles: {clock(previous_start)} to {clock(start)}")
            previous_start = start
            if not blocks or start - blocks[-1][0] >= block:
                blocks.append((start, []))
            blocks[-1][1].append(line)
    lines = [f"[{clock(s)} t={s}] {' '.join(ts)}" for s, ts in blocks]
    words = sum(len(" ".join(ts).split()) for _, ts in blocks)
    notes.append(f"{len(lines)} lines, {words} words")
    return lines, notes


# ===== Input checks =====


def existing_file(arg: str, suffixes: tuple[str, ...] = ()) -> Path:
    """Checks that a path is a file, optionally with one of the suffixes.

    The path comes back absolute, so that a file name starting with `-`
    cannot be read as an option by ffmpeg, ffprobe or whisper-cli.

    Raises:
        InputError: if it is missing or has another suffix.
    """
    p = _absolute(arg)
    if not p.is_file():
        raise InputError(f"File not found: {arg}")
    if suffixes and p.suffix.lower() not in suffixes:
        raise InputError(f"{arg}: expected {' or '.join(suffixes)}")
    return p


def read_subtitles(path: Path) -> str:
    """Reads a subtitle file as UTF-8, or as Windows-1252 if that fails.

    Older SRT files are often Latin-1 or Windows-1252; reading them that way
    keeps umlauts intact instead of failing. A warning names the fallback.
    """
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        logger.warning("%s is not UTF-8, read as Windows-1252", path.name)
        return data.decode("cp1252", errors="replace")


def check_clips(clips: list[list[str]]) -> list[tuple[float, float, str]]:
    """Checks the `--clip FROM TO TITLE` arguments.

    Raises:
        InputError: on invalid times or titles.
    """
    result = []
    for begin_s, finish_s, title in clips:
        begin, finish = parse_time(begin_s), parse_time(finish_s)
        if not begin < finish:
            raise InputError(f"Invalid clip: {begin_s} to {finish_s}")
        title = title.strip()
        if not title or len(title) > MAX_TITLE or CONTROL.search(title):
            raise InputError("Title empty, longer than 120 characters or with control characters")
        result.append((begin, finish, title))
    return result


def _absolute(arg: str) -> Path:
    try:
        return Path(arg).expanduser().absolute()
    except RuntimeError as e:  # "~name" for a user that does not exist
        raise InputError(f"Cannot resolve {arg}") from e


def output_path(arg: str, suffix: str, force: bool, inputs: tuple[Path, ...] = ()) -> Path:
    """Checks the output path before any work is done.

    Raises:
        InputError: on a wrong suffix, a missing or read-only folder, an
            existing file without --force, or a path that is one of the inputs.
    """
    p = _absolute(arg)
    if p.suffix.lower() != suffix:
        raise InputError(f"--out must end in {suffix}")
    if not p.parent.is_dir():
        raise InputError(f"Folder not found: {p.parent}")
    if not os.access(p.parent, os.W_OK):
        raise InputError(f"Folder not writable: {p.parent}")
    if any(p.resolve() == source.resolve() for source in inputs):
        raise InputError(f"--out must not be an input file: {p}")
    if p.exists() and not force:
        raise InputError(f"{p} exists; use --force to replace it")
    return p


def place(result: Path, target: Path) -> None:
    """Moves a finished file to its target without a moment where neither exists.

    On the same volume this is one rename. Across volumes the file is first
    copied next to the target and then renamed, so an interrupted copy leaves
    no half-written file under the target name.
    """
    try:
        os.replace(result, target)
        return
    except OSError:
        pass
    part = target.with_name(f".{target.name}.part")
    try:
        shutil.copyfile(result, part)
        os.replace(part, target)
    finally:
        if part.exists():
            part.unlink()


def program(name: str, hint: str) -> str:
    """Finds a program on PATH.

    Raises:
        InputError: if it is missing.
    """
    found = shutil.which(name)
    if not found:
        raise InputError(f"{name} not found on PATH; {hint}")
    return found


def cache_dir() -> Path:
    """Folder for working files, per platform."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "gistcut"


def work_folder() -> tempfile.TemporaryDirectory[str]:
    """Temporary folder for one run, removed when the run ends.

    It lies in the cache folder. Where that cannot be created or written to,
    as in the sandbox of Claude Code on macOS, it lies in the system's
    temporary folder (`$TMPDIR`) instead.
    """
    cache = cache_dir()
    try:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(dir=cache)
    except OSError:
        logger.info("Cannot write to %s, working in %s", cache, tempfile.gettempdir())
        return tempfile.TemporaryDirectory(prefix="gistcut-")


def save_text(name: str, text: str) -> Path:
    """Writes a file to `<cache>/transcripts` and returns its path.

    Where that folder cannot be created or written to, the file goes to a new
    folder in the system's temporary folder instead.
    """
    folder = cache_dir() / "transcripts"
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = folder / name
        target.write_text(text, encoding="utf-8")
    except OSError:
        logger.info("Cannot write to %s, saving in %s", folder, tempfile.gettempdir())
        target = Path(tempfile.mkdtemp(prefix="gistcut-")) / name
        target.write_text(text, encoding="utf-8")
    return target


# ===== External programs =====

FFMPEG_HINT = "install ffmpeg (brew install ffmpeg, apt install ffmpeg)"
WHISPER_HINT = "install whisper.cpp (brew install whisper-cpp, or build it from source)"


def execute(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    """Runs a program without stdin.

    Raises:
        RunError: on an exit code other than 0 or a timeout.
    """
    name = Path(command[0]).name
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise RunError(f"{name}: timed out") from e
    if done.returncode != 0:
        last = [line for line in done.stderr.splitlines() if line.strip()][-3:]
        for line in last:
            logger.error("%s: %s", name, line)
        raise RunError(f"{name} ended with exit {done.returncode}")
    return done


@dataclass
class Source:
    """What `cut` needs to know about the input video."""

    duration: float  # usable length: the shorter of the chosen picture and sound
    fps: Fraction
    video_index: int  # index among the video streams, cover images skipped


def _duration(entry: dict) -> float | None:
    try:
        value = float(entry.get("duration", "nan"))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def probe(ffprobe: str, video: Path, track: int) -> Source:
    """Reads the usable duration, the frame rate and the picture stream.

    Cover images (`attached_pic`) do not count as picture. The duration is the
    shorter of the chosen picture and sound streams, so that a clip that runs
    to the end never asks for more than both have; without stream durations
    the container duration counts.

    Raises:
        InputError: if the file has no picture, not that many audio streams,
            or no duration at all.
    """
    done = execute(
        [
            ffprobe, "-v", "error",
            "-show_entries",
            "stream=codec_type,r_frame_rate,avg_frame_rate,duration"
            ":stream_disposition=attached_pic:format=duration",
            "-of", "json", str(video),
        ],
        TIMEOUT_PROBE,
    )
    data = json.loads(done.stdout)
    streams = data.get("streams", [])
    videos = [s for s in streams if s.get("codec_type") == "video"]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    pictures = [
        i for i, s in enumerate(videos) if not s.get("disposition", {}).get("attached_pic")
    ]
    if not pictures:
        raise InputError(f"{video.name}: no video picture; cut needs a video, not an audio file")
    if track >= len(audios):
        raise InputError(f"--audio-track {track}: the video has {len(audios)} audio stream(s)")
    picture = videos[pictures[0]]
    fps = Fraction(30)
    for key in ("r_frame_rate", "avg_frame_rate"):
        try:
            rate = Fraction(picture.get(key, "0/0"))
        except (ValueError, ZeroDivisionError):
            continue
        if 0 < rate <= 240:
            fps = rate
            break
    lengths_found = [x for x in (_duration(picture), _duration(audios[track])) if x]
    duration = min(lengths_found) if lengths_found else _duration(data.get("format", {}))
    if duration is None:
        raise InputError(f"{video.name}: ffprobe reports no duration")
    return Source(duration, fps, pictures[0])


def render(
    ffmpeg: str,
    video: Path,
    clips: list[Clip],
    d: list[float],
    track: int,
    folder: Path,
    label: str = "from",
    source: Source | None = None,
    captions: bool = True,
) -> Path:
    """Cuts all clips in one ffmpeg run into `out.mp4`.

    The caption track gets the time base 1/1000, because ffmpeg otherwise
    moves a caption that follows the previous one after more than about
    36 minutes. The movie time scale 1000 keeps the QuickTime chapter track,
    which ffmpeg 9.1 leaves out next to a caption track when a chapter is long.
    """
    meta = folder / "chapters.txt"
    meta.write_text(chapter_metadata(clips, d, label), encoding="utf-8")
    target = folder / "out.mp4"
    command = [ffmpeg, "-nostdin", "-n", "-hide_banner", "-loglevel", "error"]
    for c, di in zip(clips, d, strict=True):
        command += ["-ss", f"{c.start:.3f}", "-t", f"{di + 0.1:.3f}", "-i", str(video)]
    command += ["-f", "ffmetadata", "-i", str(meta)]
    subtitles: list[str] = []
    if captions:
        srt = folder / "captions.srt"
        srt.write_text(caption_srt(clips, d), encoding="utf-8")
        command += ["-f", "srt", "-i", str(srt)]
        subtitles = [
            "-map", f"{len(clips) + 1}:s:0",
            "-c:s", "mov_text", "-time_base:s", "1:1000",
            "-disposition:s:0", "default+forced",
        ]
    command += [
        "-filter_complex",
        filtergraph(
            d,
            track,
            fps=source.fps if source else None,
            video=source.video_index if source else 0,
        ),
        "-map", "[vout]", "-map", "[aout]", *subtitles,
        "-map_chapters", str(len(clips)),
        "-c:v", "libx264", "-crf", "22", "-preset", "veryfast",
        "-c:a", "aac", "-b:a", "128k",
        "-movie_timescale", "1000",
        "-movflags", "+faststart",
        str(target),
    ]
    execute(command, TIMEOUT_CUT)
    if captions:
        flag_captions(target)
    return target


def verify(
    ffprobe: str,
    path: Path,
    expected: float,
    chapters: int,
    captions: Sequence[float] = (),
) -> None:
    """Checks picture, sound, chapters and captions of the finished cut.

    Besides the chapter list that ffprobe reads, the cut has to keep the
    QuickTime chapter track that Apple's players show. With `captions`, the
    planned start of each caption, there has to be one caption track, marked
    as forced, with a caption at each of these times.

    Raises:
        RunError: if a stream is missing or short, chapters are missing, or
            the captions do not match the plan.
    """
    done = execute(
        [
            ffprobe, "-v", "error",
            "-show_entries", "stream=codec_type,duration",
            "-show_chapters", "-of", "json", str(path),
        ],
        TIMEOUT_PROBE,
    )
    data = json.loads(done.stdout)
    for kind in ("video", "audio"):
        streams = [s for s in data.get("streams", []) if s.get("codec_type") == kind]
        if len(streams) != 1:
            raise RunError(f"The cut has {len(streams)} {kind} streams instead of 1")
        length = float(streams[0].get("duration", 0))
        if abs(length - expected) > 0.2:
            raise RunError(f"{kind} stream: {length:.2f} s instead of {expected:.2f} s")
    found = len(data.get("chapters", []))
    if found != chapters:
        raise RunError(f"{found} chapters instead of {chapters} in the cut")
    found_tracks = read_tracks(path)
    handlers = {t.track_id: t.handler for t in found_tracks}
    references = [i for t in found_tracks for i in t.chapters]
    if chapters and (not references or any(handlers.get(i) != b"text" for i in references)):
        raise RunError("The cut has no QuickTime chapter track")
    caption_tracks = [t for t in found_tracks if t.handler == b"sbtl"]
    if not captions:
        if caption_tracks:
            raise RunError("The cut has a caption track that was not asked for")
        return
    if caption_flags(path) != CAPTION_FLAGS:
        raise RunError("The caption track is not marked as forced")
    done = execute(
        [
            ffprobe, "-v", "error", "-select_streams", str(caption_tracks[0].number),
            "-show_entries", "packet=pts_time,size", "-of", "json", str(path),
        ],
        TIMEOUT_PROBE,
    )
    # Between two captions ffmpeg writes an empty sample of 2 bytes.
    starts = [
        float(p["pts_time"])
        for p in json.loads(done.stdout).get("packets", [])
        if int(p.get("size", 0)) > 2
    ]
    if len(starts) != len(captions) or any(
        abs(a - b) > 0.05 for a, b in zip(starts, captions, strict=True)
    ):
        shown = ", ".join(f"{s:.2f}" for s in starts)
        raise RunError(f"Captions at {shown} s instead of {len(captions)} as planned")


# ===== Subcommands =====


def run_transcript(args: argparse.Namespace) -> int:
    """Prints the condensed transcript, or saves it and prints the path.

    With --save the transcript goes to `<cache>/transcripts/<subs stem>.txt`,
    so a caller such as Claude Code needs no shell redirection. Notes go to
    stderr either way.
    """
    subs = existing_file(args.subs, (".vtt", ".srt"))
    if args.block < 1:
        raise InputError("--block must be at least 1")
    lines, notes = transcript_lines(read_subtitles(subs), args.block)
    if len(lines) == 0:
        raise InputError(f"{subs.name} contains no subtitles")
    if args.save:
        print(save_text(f"{subs.stem}.txt", "\n".join(lines) + "\n"))
    else:
        for line in lines:
            print(line)
    for note in notes:
        print(f"gistcut: {note}", file=sys.stderr)
    return 0


def run_transcribe(args: argparse.Namespace) -> int:
    """Writes a WebVTT with one word per cue from whisper.cpp."""
    media = existing_file(args.media)
    if not LANGUAGE_PATTERN.fullmatch(args.language):
        raise InputError("--language must be a code such as en or de, or auto")
    model_arg = args.model or os.environ.get("GISTCUT_WHISPER_MODEL", "")
    if not model_arg:
        raise InputError("No model: use --model or set GISTCUT_WHISPER_MODEL")
    model = existing_file(model_arg, (".bin",))
    out = output_path(
        args.out or str(media.with_suffix(".vtt")), ".vtt", args.force, (media, model)
    )
    if args.audio_track < 0:
        raise InputError("--audio-track must be 0 or more")
    ffmpeg = program("ffmpeg", FFMPEG_HINT)
    whisper = program("whisper-cli", WHISPER_HINT)
    if args.language == "auto":
        logger.warning("Language detection only hears the first 30 s; name the language if you can")

    with work_folder() as tmp:
        folder = Path(tmp)
        audio = folder / "audio.wav"
        logger.info("Extracting audio stream %d", args.audio_track)
        execute(
            [
                ffmpeg, "-nostdin", "-n", "-hide_banner", "-loglevel", "error",
                "-i", str(media), "-map", f"0:a:{args.audio_track}",
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio),
            ],
            TIMEOUT_CUT,
        )
        logger.info("Transcribing with %s", model.name)
        execute(
            [
                whisper, "-m", str(model), "-l", args.language,
                "-ml", "1", "-sow", "-ovtt", "-of", str(folder / "audio"),
                "-f", str(audio),
            ],
            TIMEOUT_TRANSCRIBE,
        )
        result = folder / "audio.vtt"
        if not result.is_file() or not read_words(read_subtitles(result)):
            raise RunError("whisper-cli wrote no words")
        place(result, out)
    words = read_words(read_subtitles(out))
    print(out)
    print(f"{len(words)} words, last at {clock(words[-1][0])}")
    return 0


def subtitles_next_to(media: Path) -> list[Path]:
    """Subtitle files in the folder of `media` whose name starts with its stem."""
    return sorted(
        p
        for p in media.parent.iterdir()
        if p.is_file()
        and p.suffix.lower() in (".vtt", ".srt")
        and p.name.startswith(media.stem)
    )


def run_inspect(args: argparse.Namespace) -> int:
    """Lists picture, audio streams and the subtitle files next to a recording.

    This is what Claude needs before `transcribe` or `cut`: which audio stream
    carries the speaker, and whether subtitles exist.
    """
    media = existing_file(args.media)
    ffprobe = program("ffprobe", FFMPEG_HINT)
    done = execute(
        [
            ffprobe, "-v", "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate,channels,duration"
            ":stream_tags=language,title:stream_disposition=attached_pic:format=duration",
            "-of", "json", str(media),
        ],
        TIMEOUT_PROBE,
    )
    data = json.loads(done.stdout)
    streams = data.get("streams", [])
    duration = _duration(data.get("format", {}))
    print(f"file: {media}")
    print(f"duration: {clock(duration) if duration else 'unknown'}")
    pictures = [
        s for s in streams
        if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    if pictures:
        v = pictures[0]
        print(f"picture: {v.get('width')}x{v.get('height')}, {v.get('codec_name')}")
    else:
        print("picture: none (audio only: summary yes, cut no)")
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    for i, a in enumerate(audios):
        tags = a.get("tags", {})
        details = [tags.get("language", "und"), f"{a.get('channels', '?')} ch"]
        if tags.get("title"):
            details.append(tags["title"])
        print(f"audio track {i}: {', '.join(str(x) for x in details)}")
    if not audios:
        print("audio: none")
    found = subtitles_next_to(media)
    for s in found:
        print(f"subtitles: {s}")
    if not found:
        print("subtitles: none next to the file")
    return 0


def report(clips: list[Clip], d: list[float]) -> None:
    """Prints one line per chapter."""
    for c, (start, _end) in zip(clips, chapter_times(d), strict=True):
        print(f"in cut from {clock(start)} | original from {clock(c.start)} | {c.title}")


def run_cut(args: argparse.Namespace) -> int:
    """Cuts the clips into one MP4 and returns the exit code."""
    video = existing_file(args.video)
    subs = existing_file(args.subs, (".vtt", ".srt"))
    wished = check_clips(args.clip)
    out = output_path(args.out, ".mp4", args.force, (video, subs))
    if args.audio_track < 0:
        raise InputError("--audio-track must be 0 or more")
    label = args.from_label.strip()
    if not label or len(label) > 20 or CONTROL.search(label):
        raise InputError("--from-label must be a short word without control characters")
    text = read_subtitles(subs)
    words = read_words(text)
    if not words:
        raise InputError(f"{subs.name} contains no words")
    subs_end = subtitles_end(text, words)
    bounds = sentence_bounds(words, subs_end)
    for begin, _finish, title in wished:
        if begin >= subs_end:
            raise InputError(f"{title}: starts after the last subtitle at {clock(subs_end)}")
    clips = merge([snap(b, f, bounds, subs_end, t) for b, f, t in wished])
    if args.dry_run:
        d = lengths(clips, Fraction(30))
        report(clips, d)
        print(f"Total {clock(total(d))}, {len(d)} clips (dry run)")
        return 0

    ffmpeg = program("ffmpeg", FFMPEG_HINT)
    ffprobe = program("ffprobe", FFMPEG_HINT)
    source = probe(ffprobe, video, args.audio_track)
    duration = source.duration
    for c in clips:
        if c.start >= duration:
            logger.warning("%s starts after the end of the video, left out", c.title)
        c.end = min(c.end, duration)
    clips = merge([c for c in clips if c.start < duration])
    if not clips:
        raise InputError(f"Every clip starts after the end of the video ({clock(duration)})")
    d = lengths(clips, source.fps)
    expected = total(d)
    captions = not args.no_captions
    planned = [start for start, _end in caption_times(d)] if captions else []
    with work_folder() as tmp:
        logger.info("Cutting %d clips, %s", len(d), clock(expected))
        result = render(
            ffmpeg, video, clips, d, args.audio_track, Path(tmp), label, source, captions
        )
        verify(ffprobe, result, expected, len(d), planned)
        place(result, out)
    size = out.stat().st_size / 1024 / 1024
    print(out)
    print(f"{size:.0f} MB, {clock(expected)}, {len(d)} clips")
    report(clips, d)
    return 0


# ===== Command line =====


def parser() -> argparse.ArgumentParser:
    """Builds the command line."""
    p = argparse.ArgumentParser(
        prog="gistcut.py",
        description="Condense subtitles, transcribe with whisper.cpp, cut highlights into one MP4.",
    )
    p.add_argument("--version", action="version", version=f"gistcut {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    i = sub.add_parser("inspect", help="audio streams and subtitle files of a recording")
    i.add_argument("media", help="video or audio file")
    i.set_defaults(func=run_inspect)

    t = sub.add_parser("transcript", help="one line per block of seconds, for reading")
    t.add_argument("subs", help="subtitles, .vtt or .srt")
    t.add_argument("--block", type=int, default=60, metavar="SECONDS", help="seconds per line (default 60)")
    t.add_argument(
        "--save", action="store_true", help="write to the cache folder and print the path"
    )
    t.set_defaults(func=run_transcript)

    w = sub.add_parser("transcribe", help="word-level .vtt from whisper.cpp")
    w.add_argument("media", help="video or audio file")
    w.add_argument("--language", required=True, metavar="LANG", help="spoken language, such as en or de")
    w.add_argument("--model", metavar="FILE", help="ggml model file (default: $GISTCUT_WHISPER_MODEL)")
    w.add_argument("--audio-track", type=int, default=0, metavar="N", help="audio stream, from 0 (default 0)")
    w.add_argument("--out", metavar="FILE", help="output .vtt (default: next to the media file)")
    w.add_argument("--force", action="store_true", help="replace an existing output file")
    w.set_defaults(func=run_transcribe)

    c = sub.add_parser("cut", help="cut clips into one MP4 with crossfades and chapters")
    c.add_argument("video", help="video file")
    c.add_argument("--subs", required=True, metavar="FILE", help="subtitles of the video, .vtt or .srt")
    c.add_argument(
        "--clip",
        nargs=3,
        action="append",
        required=True,
        metavar=("FROM", "TO", "TITLE"),
        help="times as seconds or h:mm:ss, and a title; repeatable",
    )
    c.add_argument("--out", required=True, metavar="FILE", help="output .mp4")
    c.add_argument("--audio-track", type=int, default=0, metavar="N", help="audio stream, from 0 (default 0)")
    c.add_argument(
        "--from-label",
        default="from",
        metavar="WORD",
        help='word before the original time in chapter titles (default "from")',
    )
    c.add_argument(
        "--no-captions",
        action="store_true",
        help="leave out the caption track that names each clip",
    )
    c.add_argument("--dry-run", action="store_true", help="snap and list the chapters only")
    c.add_argument("--force", action="store_true", help="replace an existing output file")
    c.set_defaults(func=run_cut)
    return p


def _signal(signum: int, _frame: FrameType | None) -> None:
    raise Interrupted(signal.Signals(signum).name)


def main(argv: list[str] | None = None) -> int:
    """Entry point: reads the command line and turns errors into exit codes."""
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="gistcut: %(message)s")
    if sys.version_info < (3, 10):  # noqa: UP036, macOS ships 3.9 as /usr/bin/python3
        logger.error("needs Python 3.10 or newer, found %s", sys.version.split()[0])
        return 2
    signal.signal(signal.SIGTERM, _signal)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _signal)
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except InputError as e:
        logger.error("%s", e)
        return 2
    except RunError as e:
        logger.error("%s", e)
        return 1
    except OSError as e:
        logger.error("%s", e)
        return 1
    except (Interrupted, KeyboardInterrupt):
        logger.error("Interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
