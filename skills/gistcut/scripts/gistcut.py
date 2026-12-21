#!/usr/bin/env python3
"""Condense subtitles, transcribe with whisper.cpp, and cut highlights into one MP4.

Subcommands, used by the gistcut skill for Claude Code and usable on their own:

    inspect MEDIA      picture, audio streams and subtitle files of a recording
    transcript SUBS    one line per block of seconds, to read a long recording whole;
                       or one line per sentence with exact times
    transcribe MEDIA   word-level WebVTT from whisper.cpp, for recordings without subtitles
    cut VIDEO          clips snapped to sentence boundaries, joined with crossfades,
                       one chapter and one caption per clip, and the subtitles of
                       the cut; or one file per clip with --split
    frame VIDEO        one picture of the recording, and where its content lies
    short MEDIA        clips cut at the exact times, in portrait format, with
                       burned-in subtitles; an audio file over a still picture

Only the standard library is used. ffmpeg and ffprobe are needed for `cut`,
`frame`, `short` and `transcribe`, whisper-cli (whisper.cpp) only for
`transcribe`. `short` needs an ffmpeg built with libass.

Exit codes: 0 success, 1 the run failed, 2 invalid input or a missing program,
130 interrupted.
"""

from __future__ import annotations

import argparse
import bisect
import html
import itertools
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
import textwrap
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from types import FrameType

__version__ = "0.7.0"

logger = logging.getLogger("gistcut")

# ===== Constants =====
CROSSFADE = 0.5  # seconds of crossfade between two clips
PAD = 1.0  # seconds before the start of a sentence and after its end; with word
# times as little as CROSSFADE, if the pause between the sentences is shorter
WORD_TAIL = 0.15  # seconds a word still sounds after its end in the subtitles
WORD_LEAD = 0.1  # seconds a word may sound before its start in the subtitles
SOUND_FADE = 0.05  # seconds in which the sound opens and closes at a neighbouring word
WINDOW = 60.0  # how far to look for a sentence boundary
MIN_LENGTH = 2.0  # shorter clips are an input error
MAX_TITLE = 120
GAP = 90  # seconds without subtitles that `transcript` reports
CAPTION = 5.0  # seconds a caption shows at the start of a clip
CAPTION_WIDTH = 42  # a longer caption puts the title on a second line; also the
# width of a subtitle line made from word cues
SUBTITLE_PAUSE = 1.0  # seconds between two word cues that end a subtitle line
SUBTITLE_MIN = 0.2  # shorter remains of a subtitle at the edge of a clip are left out
# tx3g display flags "some samples are forced" and "all samples are forced".
# QuickTime, Quick Look and VLC show a track with these flags without being
# asked; ffmpeg writes 0 here and has no option for it.
CAPTION_FLAGS = 0xC0000000
TIMEOUT_PROBE = 120
TIMEOUT_CUT = 7200
TIMEOUT_TRANSCRIBE = 6 * 3600
# Shorts: a portrait frame for phones, cut hard at the given times.
SHORT_W, SHORT_H = 1080, 1920
SHORT_TOP = 420  # top of the picture when a title stands above it
SHORT_CAPTION_Y = 1300  # lowest centre of a subtitle; platforms lay their own
# buttons and text over the bottom of the frame
SHORT_WIDTH = 26  # characters of spoken text shown at once
SHORT_FADE = 0.04  # seconds of sound fading in and out at each hard cut
SHORT_MIN = 0.5  # shorter clips are an input error
SHORT_LOUDNESS = -14  # LUFS, the level most platforms play speech at
SHORT_LABEL = 60  # characters of a title, tagline, label or footer
SHORT_FONT = "Arial"
SHORT_FOOTER = 200  # pixels from the subtitles down to the footer line
SHORT_FOOTER_MAX = 1660  # lowest centre of the footer line
SHORT_IMAGE_FPS = 25  # frame rate of a short made over a still picture
SHORT_BACKGROUND = "111111"  # colour around the picture
SENTENCE_PAUSE = 2.0  # seconds without words that end a line of `--sentences`
CORRECTION_WINDOW = 5.0  # seconds a misheard word may lie from the time given for it
UNSURE = 0.5  # `short --dry-run` lists words whisper gave a lower probability

SUBTITLES = (".vtt", ".srt", ".json")  # .json: a transcript of openai-whisper or faster-whisper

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
# These, and single letters ("a. where they"), end a sentence only if the next
# word does not start in lower case.
MAYBE_SENTENCE_END = re.compile(r"^(usw\.|usf\.|etc\.|[a-z]\.)$", re.IGNORECASE)
# A number of one or two digits with a period is an ordinal (German "am 1.
# August", "am 19. wieder") when a lower-case word, a month or one of
# ORDINAL_NOUNS follows; before any other word it ends a sentence ("um 11. Ich
# bin", "with an 8. Nobody").
ORDINAL = re.compile(r"^\d{1,2}\.$")
MONTHS = frozenset(
    "januar jänner februar märz april mai juni juli august september oktober november dezember "
    "january february march may june july october december".split()
)
# German nouns that follow an ordinal ("im 19. Jahrhundert", "1. Timotheus"). They
# start in upper case, like the first word of a sentence, so they are listed.
ORDINAL_NOUNS = frozenset(
    "jahrhundert jahrhunderts jahrtausend jahrtausends jahrestag lebensjahr geburtstag "
    "weltkrieg weltkriegs weltkrieges advent mal platz rang stelle reihe klasse liga runde "
    "halbzeit staffel folge auflage semester quartal halbjahr stock etage kapitel absatz strophe "
    "gebot generation mose samuel könige chronik korinther thessalonicher timotheus petrus "
    "johannes makkabäer".split()
)
# Quotes and brackets around a word: straight, curly (U+201C, U+201D, U+201E,
# U+2019) and guillemets (U+00BB, U+00AB)
QUOTES = "\"')](['" + "".join(map(chr, (0x201C, 0x201D, 0x201E, 0x2019, 0xBB, 0xAB)))
PUNCTUATION = QUOTES + ".,;:?!" + chr(0x2026)  # around a word that a correction names without it
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
LANGUAGE_PATTERN = re.compile(r"[a-z]{2,3}|auto")  # used with fullmatch
# MP4 names a language with three letters (ISO 639-2/T), subtitle files mostly
# with two (ISO 639-1).
LANGUAGES = dict(
    pair.split(":")
    for pair in (
        "af:afr ar:ara be:bel bg:bul bn:ben bs:bos ca:cat cs:ces cy:cym da:dan de:deu el:ell en:eng "
        "es:spa et:est eu:eus fa:fas fi:fin fr:fra ga:gle gl:glg he:heb hi:hin hr:hrv hu:hun hy:hye "
        "id:ind is:isl it:ita ja:jpn ka:kat kk:kaz ko:kor la:lat lt:lit lv:lav mk:mkd mr:mar ms:msa "
        "mt:mlt nb:nob ne:nep nl:nld nn:nno no:nor pa:pan pl:pol pt:por ro:ron ru:rus sk:slk sl:slv "
        "sq:sqi sr:srp sv:swe sw:swa ta:tam te:tel th:tha tl:tgl tr:tur uk:ukr ur:urd uz:uzb vi:vie "
        "zh:zho"
    ).split()
)
LANGUAGE_HEADER = re.compile(r"\AWEBVTT[^\n]*\n(?:[^\n]+\n)*?Language:[ \t]*([A-Za-z]{2,3})\b")
LANGUAGE_SUFFIX = re.compile(r"\.([a-z]{2,3})(?:-[A-Za-z0-9]+)*$")  # `talk.de`, `talk.en-GB`
ACCENT_PATTERN = re.compile(r"[0-9a-fA-F]{6}")  # used with fullmatch

Cue = tuple[float, float, str]  # start and end in seconds, text


class InputError(ValueError):
    """Invalid input or a missing program, exit 2."""


class RunError(RuntimeError):
    """A program failed or the result did not pass the check, exit 1."""


class Interrupted(Exception):
    """SIGTERM or SIGINT during the run."""


@dataclass
class Clip:
    """A stretch of the original recording, times in seconds.

    Before `sound_from` and after `sound_to` the clip shows its picture without
    sound, because a word of the neighbouring sentence is spoken there. None
    means the sound runs to the edge of the clip.
    """

    start: float
    end: float
    title: str
    sound_from: float | None = None
    sound_to: float | None = None


@dataclass
class Edge:
    """Where a clip begins or ends at a sentence boundary, and its `sound_from` or `sound_to`."""

    at: float
    sound: float | None = None


Edges = tuple[dict[float, Edge], dict[float, Edge]]  # by sentence start, by sentence end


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


@dataclass
class Heard:
    """A word of a whisper transcript, or a whole segment that has no word times."""

    start: float
    end: float
    text: str
    probability: float | None = None


def whisper_segments(text: str) -> tuple[list[dict], str]:
    """The segments and the language of a JSON transcript.

    openai-whisper and faster-whisper (written out as JSON) share the form
    `{"language": "de", "segments": [{"start", "end", "text", "words": [...]}]}`.
    A bare list of segments is read as well.

    Raises:
        InputError: if the text is not such a transcript.
    """
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as e:
        raise InputError("not valid JSON") from e
    segments = data.get("segments") if isinstance(data, dict) else data
    if (
        not isinstance(segments, list)
        or not segments
        or not all(isinstance(s, dict) and "start" in s and "text" in s for s in segments)
    ):
        raise InputError("no transcript segments, as openai-whisper and faster-whisper write them")
    language = data.get("language") if isinstance(data, dict) else None
    return segments, language if isinstance(language, str) else ""


def _time(value: object, fallback: float) -> float:
    if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
        return float(value)
    return fallback


def heard_words(segments: list[dict]) -> list[Heard]:
    """The words of a whisper transcript with their times and probabilities.

    Whisper writes a space before every word. A word without one that is not
    the first of its segment is the rest of the word before it and is joined to
    it, with the lower probability of the two; in a transcript that has no such
    spaces, every word stands alone. A segment without words comes back whole. A
    word without times starts and ends where the one before it ends.
    """
    spaced = any(
        str(w.get("word", "")).startswith(" ")
        for s in segments
        for w in s.get("words") or []
        if isinstance(w, dict)
    )
    result: list[Heard] = []
    for s in segments:
        at = _time(s.get("start"), result[-1].end if result else 0.0)
        words = [w for w in s.get("words") or [] if isinstance(w, dict)]
        if not words:
            text = " ".join(str(s.get("text") or "").split())
            if text:
                result.append(Heard(at, max(at, _time(s.get("end"), at)), text))
            continue
        first = True
        for w in words:
            raw = str(w.get("word") or "")
            text = " ".join(raw.split())
            if not text:
                continue
            start = _time(w.get("start"), at)
            at = max(start, _time(w.get("end"), start))
            p = w.get("probability")
            p = float(p) if isinstance(p, (int, float)) and math.isfinite(p) else None
            if spaced and not first and not raw[0].isspace():
                last = result[-1]
                last.end, last.text = max(last.end, at), last.text + text
                last.probability = min((x for x in (last.probability, p) if x is not None), default=None)
            else:
                result.append(Heard(start, at, text, p))
            first = False
    return result


def whisper_vtt(heard: list[Heard], language: str = "") -> str:
    """WebVTT with one cue per word, as `transcribe` writes it, language header included."""
    lines = ["WEBVTT"]
    if language_code(language):
        lines.append(f"Language: {language}")
    for h in heard:
        # written as an entity, neither `<` nor `{` can be read as markup
        text = html.escape(h.text, quote=False).replace("{", "&#123;")
        span = f"{_srt_time(h.start)} --> {_srt_time(h.end)}".replace(",", ".")
        lines += ["", span, text]
    return "\n".join(lines) + "\n"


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

    Abbreviations such as `e.g.` or `z.B.` do not end a sentence; `etc.` and
    single letters do not before a word in lower case. A number of
    one or two digits with a period does not either, if the following word
    starts in lower case, names a month (`am 1. August`) or is a German noun
    that is often counted (`im 19. Jahrhundert`).

    Args:
        word: the word to test.
        following: the next word, None at the end of the subtitles.
    """
    bare = word.strip(QUOTES)
    if not bare.endswith((".", "?", "!")) or NO_SENTENCE_END.match(bare):
        return False
    if not following:
        return True
    nxt = following.strip(QUOTES)
    if MAYBE_SENTENCE_END.match(bare):
        return not nxt[:1].islower()
    if ORDINAL.match(bare):
        name = nxt.rstrip(".,;:?!").lower()
        return not (nxt[:1].islower() or name in MONTHS or name in ORDINAL_NOUNS)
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


def word_edges(text: str) -> Edges:
    """Clip edges for sentence boundaries between two words with their own times.

    whisper.cpp writes one word per cue, so the pause between two sentences is
    known. A clip then keeps that pause, at most 1 s of it. A shorter pause than
    the crossfade would let the crossfade run into the clip's own words, so the
    clip is at least 0.5 s longer than the sentence, and the sound of the
    neighbouring word in that stretch is switched off.

    Other subtitles give no edges: cues with several words do not say when a
    word ends, and neither do rolling captions.

    Args:
        text: content of a WebVTT or SRT file.

    Returns:
        (edges by sentence start, edges by sentence end), with the times of
        `sentence_bounds` as keys.
    """
    begins: dict[float, Edge] = {}
    finishes: dict[float, Edge] = {}
    if is_rolling(text):
        return begins, finishes
    for (first, last, word), (following, _end, nxt) in itertools.pairwise(spoken_items(text)):
        if any(char.isspace() for char in word + nxt) or not ends_sentence(word, nxt):
            continue
        if following <= first:  # two words with one time: no telling them apart
            continue
        last = min(last, following)
        pad = min(PAD, max(CROSSFADE, following - last))
        begin = following - pad
        opens = min(last + WORD_TAIL, following - WORD_LEAD)
        begins[following] = Edge(begin, opens if opens > begin else None)
        end = last + pad
        finishes[following] = Edge(end, following if following < end else None)
    return begins, finishes


def snap(
    begin: float,
    finish: float,
    bounds: tuple[list[float], list[float]],
    duration: float,
    title: str = "",
    edges: Edges | None = None,
) -> Clip:
    """Snaps a wished stretch to sentence boundaries.

    The clip starts at the last sentence start at or before `begin` and ends
    at the first sentence end at or after `finish`, each moved outward: to the
    edge in `edges`, or by 1 s if there is none. It is kept within
    [0, duration]. A `begin` in whole seconds also means a sentence that starts
    within that second, because the transcript rounds its times down. Without
    a boundary within 60 s the value stays as given.

    Args:
        begin: wished start in seconds.
        finish: wished end in seconds.
        bounds: result of `sentence_bounds`.
        duration: length of the recording in seconds.
        title: title of the clip.
        edges: result of `word_edges`.

    Returns:
        The snapped clip.
    """
    starts, ends = bounds
    begins, finishes = edges or ({}, {})
    named = [a for a in starts if begin <= a < begin + 1] if begin == int(begin) else []
    before = [a for a in starts if begin - WINDOW <= a <= begin]
    if named or before:
        a = named[0] if named else before[-1]
        first = begins.get(a, Edge(a - PAD))
    else:
        logger.warning("No sentence boundary before %s, start left as given", clock(begin))
        first = Edge(begin)
    after = [e for e in ends if finish <= e <= finish + WINDOW]
    if after:
        last = finishes.get(after[0], Edge(after[0] + PAD))
    else:
        logger.warning("No sentence boundary after %s, end left as given", clock(finish))
        last = Edge(finish)
    return Clip(max(0.0, first.at), min(duration, last.at), title, first.sound, last.sound)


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
            if c.end > last.end:
                last.end, last.sound_to = c.end, c.sound_to
            if c.title and c.title not in last.title.split(" / "):
                last.title = f"{last.title} / {c.title}"
        else:
            result.append(replace(c))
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


def sound_filter(c: Clip) -> str:
    """Filters that switch off the sound outside `sound_from` and `sound_to`.

    `afade` is silent before a fade in and after a fade out. Empty if the
    sound runs to both edges of the clip.
    """
    parts = []
    if c.sound_from is not None and c.sound_from > c.start:
        parts.append(f"afade=t=in:st={c.sound_from - c.start:.3f}:d={SOUND_FADE}")
    if c.sound_to is not None and c.start + SOUND_FADE < c.sound_to < c.end:
        parts.append(f"afade=t=out:st={c.sound_to - c.start - SOUND_FADE:.3f}:d={SOUND_FADE}")
    return ",".join(parts)


def filtergraph(
    d: list[float],
    track: int = 0,
    crossfade: float = CROSSFADE,
    fps: Fraction | None = None,
    video: int = 0,
    sounds: Sequence[str] = (),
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
        sounds: result of `sound_filter` for each clip; empty for no filters.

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
        sound = f"{sounds[i]}," if sounds and sounds[i] else ""
        parts.append(
            f"[{i}:a:{track}]atrim=duration={di:.6f},asetpts=PTS-STARTPTS,"
            f"{sound}aresample=48000[a{i}]"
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


def srt(cues: list[Cue]) -> str:
    """SRT with one block per cue; the text is written as given."""
    return "\n".join(
        f"{i}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n"
        for i, (start, end, text) in enumerate(cues, 1)
    )


def caption_cues(clips: list[Clip], d: list[float]) -> list[Cue]:
    """One caption per clip, at the times of `caption_times`."""
    return [(s, e, caption_text(c)) for c, (s, e) in zip(clips, caption_times(d), strict=True)]


def caption_srt(clips: list[Clip], d: list[float]) -> str:
    """SRT with one caption per clip."""
    return srt(caption_cues(clips, d))


# ===== Subtitles of the cut =====


def language_code(value: str) -> str | None:
    """Three-letter code for `de` or `deu`, None for a language not in LANGUAGES."""
    value = value.lower()
    return LANGUAGES.get(value, value if value in LANGUAGES.values() else None)


def subtitle_language(text: str, stem: str) -> str | None:
    """Language of a subtitle file as a three-letter code, None if unknown.

    It comes from the line `Language: de` in the WebVTT header, or from the end
    of the file name, as in `talk.de.vtt`.

    Args:
        text: content of the file.
        stem: file name without `.vtt` or `.srt`.
    """
    text = text.replace("\r\n", "\n")
    for m in (LANGUAGE_HEADER.search(text), LANGUAGE_SUFFIX.search(stem)):
        code = language_code(m[1]) if m else None
        if code:
            return code
    return None


def subtitle_items(text: str) -> list[Cue]:
    """The cues of a subtitle file as (start, end, text), markup removed.

    Rolling captions repeat their lines, so their words are taken one by one
    instead: each word lasts until the next word starts, at most 2 s. Other
    subtitles keep their cues and line breaks.
    """
    if is_rolling(text):
        words = read_words(text)
        final = subtitles_end(text, words)
        items = []
        for i, (start, word) in enumerate(words):
            later = next((t for t, _ in words[i + 1 :] if t > start), final)
            end = min(later, start + 2.0) if later > start else start + 0.5
            items.append((start, end, word))
        return items
    items = []
    for start, end, content in cues(text):
        lines = [line for line in (clean(raw) for raw in content) if line]
        if lines and end > start:
            items.append((start, end, "\n".join(lines)))
    return items


def _line(group: list[Cue]) -> Cue:
    words = " ".join(text for _s, _e, text in group)
    return group[0][0], group[-1][1], "\n".join(textwrap.wrap(words, CAPTION_WIDTH))


def subtitle_lines(items: list[Cue]) -> list[Cue]:
    """Joins cues of one word each, as whisper.cpp writes them, into subtitles.

    A subtitle ends after the end of a sentence, before a pause of more than
    1 s, or when two lines of 42 characters are full. Cues with more than one
    word stay as they are.
    """
    result: list[Cue] = []
    group: list[Cue] = []
    for item in items:
        start, _end, text = item
        if any(char.isspace() for char in text):
            if group:
                result.append(_line(group))
                group = []
            result.append(item)
            continue
        if group:
            words = " ".join([*(t for _s, _e, t in group), text])
            if (
                start - group[-1][1] > SUBTITLE_PAUSE
                or ends_sentence(group[-1][2], text)
                or len(words) > 2 * CAPTION_WIDTH
            ):
                result.append(_line(group))
                group = []
        group.append(item)
    if group:
        result.append(_line(group))
    return result


def subtitles_in_cut(
    items: list[Cue], clips: list[Clip], d: list[float], crossfade: float = CROSSFADE
) -> list[Cue]:
    """Moves the subtitles of each clip to its place in the cut.

    A subtitle is kept to the part of its clip that the clip's chapter covers:
    from the start of the clip to the crossfade into the next one, and to the
    stretch with sound. A remainder shorter than 0.2 s is left out, and a
    subtitle ends at the latest when the next one starts. Control characters
    are removed, and the text is escaped like a caption.
    """
    result: list[Cue] = []
    for c, (first, last) in zip(clips, chapter_times(d, crossfade), strict=True):
        shift = first - c.start
        if c.sound_from is not None:
            first = max(first, c.sound_from + shift)
        if c.sound_to is not None:
            last = min(last, c.sound_to + shift)
        for start, end, text in items:
            a = round(max(start + shift, first), 3)
            b = round(min(end + shift, last), 3)
            if b - a >= SUBTITLE_MIN:
                lines = (CONTROL.sub("", line) for line in text.split("\n"))
                result.append((a, b, _escape_caption("\n".join(lines))))
    result.sort(key=lambda cue: cue[0])
    kept = []
    for i, (a, b, text) in enumerate(result):
        if i + 1 < len(result):
            b = min(b, result[i + 1][0])
        if b > a:
            kept.append((a, b, text))
    return kept


def _showing(cues: list[Cue], starts: list[float], a: float, b: float) -> str | None:
    i = bisect.bisect_right(starts, a) - 1
    return cues[i][2] if i >= 0 and cues[i][1] >= b else None


def stack(top: list[Cue], bottom: list[Cue]) -> list[Cue]:
    """Puts two lists of cues into one; where both show, `top` comes first.

    Each list has to be sorted and free of overlaps. The result is too.
    Players show only one subtitle track at a time, so the subtitle track
    carries the captions as well; switched on, it still names each clip.
    """
    top = [(round(s, 3), round(e, 3), t) for s, e, t in top]
    bottom = [(round(s, 3), round(e, 3), t) for s, e, t in bottom]
    points = sorted({t for s, e, _text in (*top, *bottom) for t in (s, e)})
    top_starts = [s for s, _e, _t in top]
    bottom_starts = [s for s, _e, _t in bottom]
    result: list[Cue] = []
    for a, b in itertools.pairwise(points):
        texts = [
            t
            for t in (_showing(top, top_starts, a, b), _showing(bottom, bottom_starts, a, b))
            if t
        ]
        if not texts:
            continue
        text = "\n".join(texts)
        if result and result[-1][1] == a and result[-1][2] == text:
            result[-1] = (result[-1][0], b, text)
        else:
            result.append((a, b, text))
    return result


# ===== Clips and corrections from a file =====


def list_lines(text: str, markdown: bool, block: str, option: str) -> list[str]:
    """The lines of a list the user wrote, without empty lines and `#` comments.

    In Markdown only the lines inside code blocks marked with `block` count, so
    the list can live in the summary.

    Raises:
        InputError: if a Markdown file has no such block.
    """
    if markdown:
        pattern = re.compile(rf"^```{re.escape(block)}[ \t]*\n(.*?)^```", re.MULTILINE | re.DOTALL)
        blocks = pattern.findall(text.replace("\r\n", "\n"))
        if not blocks:
            raise InputError(f"{option}: the Markdown file has no ```{block} block")
        text = "\n".join(blocks)
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def clip_lines(text: str, markdown: bool = False, block: str = "gistcut") -> list[list[str]]:
    """Reads clips written one per line as `FROM TO TITLE`.

    Times and title are separated by spaces or tabs; the title is the rest of
    the line. Brackets around a time, as in `[07:13]`, are dropped. For
    comments and Markdown see `list_lines` (```gistcut for a cut,
    ```gistcut-short for a short).

    Raises:
        InputError: if a Markdown file has no such block or a line has fewer
            than three fields.
    """
    result = []
    for line in list_lines(text, markdown, block, "--clips"):
        fields = line.split(maxsplit=2)
        if len(fields) < 3:
            raise InputError(f"--clips: expected FROM TO TITLE, found: {line}")
        result.append([fields[0].strip("[]"), fields[1].strip("[]"), fields[2]])
    return result


@dataclass
class Correction:
    """What the subtitles of a short show instead of a misheard word."""

    at: float  # time in the recording, in seconds
    wrong: str
    right: str


def correction_lines(text: str, markdown: bool = False) -> list[Correction]:
    """Reads corrections written one per line as `TIME WRONG -> RIGHT`.

    Both sides may hold several words. For comments and Markdown see
    `list_lines` (the block is ```gistcut-corrections).

    Raises:
        InputError: if a Markdown file has no such block, or a line has another form.
    """
    result = []
    for line in list_lines(text, markdown, "gistcut-corrections", "--corrections"):
        time, *rest = line.split(maxsplit=1)
        sides = [" ".join(s.split()) for s in re.split(r"\s->(?:\s|$)", rest[0], maxsplit=1)] if rest else []
        if len(sides) != 2 or not all(sides):
            raise InputError(f"--corrections: expected TIME WRONG -> RIGHT, found: {line}")
        result.append(Correction(parse_time(time.strip("[]")), *sides))
    return result


def _corrected(said: str, c: Correction) -> str | None:
    """`said` with the correction applied, None if it is not the misheard text.

    Punctuation around the misheard words stays, unless the correction names
    it on either side.
    """
    if said == c.wrong:
        return c.right
    if said.strip(PUNCTUATION) != c.wrong:
        return None
    lead = said[: len(said) - len(said.lstrip(PUNCTUATION))]
    trail = said[len(said.rstrip(PUNCTUATION)) :]
    return (
        ("" if c.right[0] in PUNCTUATION else lead)
        + c.right
        + ("" if c.right[-1] in PUNCTUATION else trail)
    )


def correct(
    words: list[Cue], corrections: list[Correction]
) -> tuple[list[Cue], list[tuple[float, float]]]:
    """Replaces misheard words; their place in the recording stays.

    A correction applies to the occurrence of its words closest to its time, at
    most 5 s away. Upper and lower case count. If the number of words changes,
    the new ones share the time of the old ones.

    Args:
        words: result of `timed_words`.
        corrections: result of `correction_lines`.

    Returns:
        (words, start of the first and the last word of every corrected place).

    Raises:
        InputError: naming every correction that applies nowhere.
    """
    found: dict[int, tuple[int, str]] = {}  # index of the first word: number of words, new text
    used: set[int] = set()
    problems = []
    for c in corrections:
        n = len(c.wrong.split())
        places = []
        for i in range(len(words) - n + 1):
            if used.isdisjoint(range(i, i + n)):
                new = _corrected(" ".join(w for _s, _e, w in words[i : i + n]), c)
                if new is not None:
                    places.append((abs(words[i][0] - c.at), i, new))
        away, i, new = min(places, default=(math.inf, 0, ""))
        if away <= CORRECTION_WINDOW:
            found[i] = (n, new)
            used.update(range(i, i + n))
        elif places:
            problems.append(f'"{c.wrong}" is not at {c.at:.2f}, the closest is at {words[i][0]:.2f}')
        else:
            problems.append(f'"{c.wrong}" (at {c.at:.2f}) is nowhere in the subtitles')
    if problems:
        raise InputError("--corrections: " + "; ".join(problems))
    result: list[Cue] = []
    spans = []
    i = 0
    while i < len(words):
        if i not in found:
            result.append(words[i])
            i += 1
            continue
        n, text = found[i]
        old, new_words = words[i : i + n], text.split()
        if len(new_words) == n:
            result += [(s, e, w) for (s, e, _old), w in zip(old, new_words, strict=True)]
        else:
            result += timed_words([(old[0][0], old[-1][1], text)])
        spans.append((old[0][0], old[-1][0]))
        i += n
    return result, spans


# ===== Sentences with exact times =====


def spoken_items(text: str) -> list[Cue]:
    """Like `subtitle_items`, but keeps cues without length.

    whisper.cpp gives some words a start equal to their end; a subtitle track
    can do without them, a list of what is said cannot.
    """
    if is_rolling(text):
        return subtitle_items(text)
    items = []
    for start, end, content in cues(text):
        lines = [line for line in (clean(raw) for raw in content) if line]
        if lines:
            items.append((start, max(start, end), " ".join(lines)))
    return items


def timed_words(items: list[Cue]) -> list[Cue]:
    """Splits cues into words, each with its own start and end.

    A cue of one word, as whisper.cpp writes them, keeps its times. A cue of
    several words shares its time evenly among them, which is as close as
    subtitles without word times get.
    """
    result: list[Cue] = []
    for start, end, text in items:
        words = text.split()
        if not words:
            continue
        step = (end - start) / len(words)
        for i, word in enumerate(words):
            result.append((start + i * step, start + (i + 1) * step, word))
    return result


def sentence_lines(text: str) -> list[str]:
    """One line per sentence with its exact start and end in seconds.

    Each line reads `[01:16] 76.46-104.60 Text`. Inside a sentence, the start
    of every part after a comma, semicolon or colon is marked as `@78.50`, so
    a short can begin in the middle of a sentence. A pause of more than 2 s
    also ends a line, for subtitles without punctuation.
    """
    words = timed_words(spoken_items(text))
    lines: list[str] = []
    group: list[Cue] = []

    def flush() -> None:
        if not group:
            return
        parts = [group[0][2]]
        for (_s, _e, before), (s, _e2, word) in itertools.pairwise(group):
            parts.append(f"@{s:.2f} {word}" if before.endswith((",", ";", ":")) else word)
        start, end = group[0][0], group[-1][1]
        lines.append(f"[{clock(start)}] {start:.2f}-{end:.2f} {' '.join(parts)}")
        group.clear()

    for i, item in enumerate(words):
        if group and item[0] - group[-1][1] > SENTENCE_PAUSE:
            flush()
        group.append(item)
        following = words[i + 1][2] if i + 1 < len(words) else None
        if ends_sentence(item[2], following):
            flush()
    flush()
    return lines


# ===== Shorts =====


@dataclass
class Region:
    """A rectangle of the source picture, in pixels."""

    x: int
    y: int
    w: int
    h: int


@dataclass
class Placed:
    """A region and where it lands on the portrait frame."""

    region: Region
    x: int
    y: int
    w: int
    h: int


@dataclass
class Layout:
    """The regions on the portrait frame, the centre of the subtitles and of the footer."""

    placed: list[Placed]
    caption_y: int
    footer_y: int = SHORT_FOOTER_MAX


def _even(value: float) -> int:
    return max(2, round(value / 2) * 2)


def check_region(values: Sequence[int], width: int, height: int) -> Region:
    """Checks `--region X Y W H` against the size of the picture.

    Raises:
        InputError: if the rectangle is smaller than 16 pixels a side or
            reaches outside the picture.
    """
    x, y, w, h = values
    if w < 16 or h < 16 or x < 0 or y < 0 or x + w > width or y + h > height:
        raise InputError(
            f"--region {x} {y} {w} {h} does not fit into the picture of {width}x{height}"
        )
    return Region(x, y, w, h)


def short_layout(regions: list[Region], header: bool, top: int | None = None) -> Layout:
    """Stacks the regions top to bottom on the 1080x1920 frame.

    Every region is scaled to the full width. With a title the stack starts
    at y 420 below it, without one it is centred; `top` sets the start
    instead. A stack too tall for the space below the title is centred on
    the frame instead, and the title stands on the picture; a stack taller
    than the frame is scaled down to its height. The subtitles go on the seam
    between the first two regions, where they cover no face, or with one
    region below the picture, at most at y 1300, because platforms put their
    own buttons over the bottom. The footer line stands 200 pixels below the
    subtitles, or below the stack when the subtitles are on a seam, at most
    at y 1660.

    Raises:
        InputError: if the stack starting at `top` reaches past the bottom.
    """
    sizes = [(SHORT_W, SHORT_W * r.h / r.w) for r in regions]
    stack = sum(h for _w, h in sizes)
    if stack > SHORT_H:
        sizes = [(w * SHORT_H / stack, h * SHORT_H / stack) for w, h in sizes]
        stack = SHORT_H
    if top is not None:
        if top < 0 or top + stack > SHORT_H + 1:
            raise InputError(f"--top {top}: the picture of {stack:.0f} pixels does not fit below it")
        start: float = top
    elif header and stack <= SHORT_H - SHORT_TOP:
        start = SHORT_TOP
    else:
        start = (SHORT_H - stack) / 2
    placed = []
    y = start
    for r, (w, h) in zip(regions, sizes, strict=True):
        x = round((SHORT_W - w) / 4) * 2
        placed.append(Placed(r, x, round(y / 2) * 2, _even(w), _even(h)))
        y += h
    bottom = placed[-1].y + placed[-1].h
    if len(placed) > 1:
        caption_y = placed[0].y + placed[0].h
        footer_y = min(bottom + 90, SHORT_FOOTER_MAX)
    else:
        caption_y = min(bottom + 110, SHORT_CAPTION_Y)
        footer_y = min(caption_y + SHORT_FOOTER, SHORT_FOOTER_MAX)
    return Layout(placed, caption_y, footer_y)


def short_chunks(words: list[Cue]) -> list[list[Cue]]:
    """Groups words into the pieces of spoken text shown at once.

    A piece ends after a sentence, after a comma once it holds 12
    characters, before it would pass 26 characters, and before a pause of
    more than 1 s.
    """
    chunks: list[list[Cue]] = []
    group: list[Cue] = []
    for i, word in enumerate(words):
        if group and (
            word[0] - group[-1][1] > SUBTITLE_PAUSE
            or len(" ".join([*(w[2] for w in group), word[2]])) > SHORT_WIDTH
        ):
            chunks.append(group)
            group = []
        group.append(word)
        length = len(" ".join(w[2] for w in group))
        following = words[i + 1][2] if i + 1 < len(words) else None
        if ends_sentence(word[2], following) or (word[2].endswith((",", ";", ":")) and length >= 12):
            chunks.append(group)
            group = []
    if group:
        chunks.append(group)
    return chunks


def short_cues(words: list[Cue], clips: list[Clip], d: list[float]) -> list[Cue]:
    """The burned-in subtitles of a short: pieces of spoken text at their place in the cut.

    Only words that start inside a clip count. A piece shows until the next
    one starts, or 0.25 s past its last word before a pause, and never past
    the end of its clip. The first piece of every clip starts with a capital
    letter, because a clip may begin in the middle of a sentence.
    """
    result: list[Cue] = []
    offset = 0.0
    for c, length in zip(clips, d, strict=True):
        inside = [
            (s - c.start + offset, e - c.start + offset, CONTROL.sub("", w))
            for s, e, w in words
            if c.start <= s < c.start + length - 0.05
        ]
        parts = short_chunks([w for w in inside if w[2]])
        for i, part in enumerate(parts):
            a = part[0][0]
            b = part[-1][1] + 0.25
            if i + 1 < len(parts) and parts[i + 1][0][0] - part[-1][1] <= SUBTITLE_PAUSE:
                b = parts[i + 1][0][0]
            elif i + 1 < len(parts):
                b = min(b, parts[i + 1][0][0])
            b = min(b, offset + length)
            text = " ".join(w for _s, _e, w in part)
            if i == 0:
                text = text[:1].upper() + text[1:]
            if b - a >= SUBTITLE_MIN:
                result.append((round(a, 3), round(b, 3), text))
        offset += length
    return result


def ass_text(value: str) -> str:
    """Keeps text in an ASS subtitle file from being read as markup.

    `{` and `}` would start and end an override block that libass hides, so
    they become their full-width forms; a word joiner (U+2060) after `\\`
    keeps `\\N` and the like as written. Line breaks become `\\N`, control
    characters are removed.
    """
    lines = []
    for line in value.split("\n"):
        line = CONTROL.sub("", line).replace("\\", "\\\u2060")
        lines.append(line.replace("{", "\uff5b").replace("}", "\uff5d"))
    return "\\N".join(lines)


def _ass_time(sec: float) -> str:
    cs = round(sec * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_colour(rgb: str) -> str:
    return f"&H00{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}".upper()


def ass_document(
    cues: list[Cue],
    layout: Layout,
    length: float,
    title: str = "",
    tagline: str = "",
    labels: Sequence[str] = (),
    accent: str = "CCCCCC",
    footer: str = "",
    font: str = SHORT_FONT,
) -> str:
    """The ASS file that libass draws onto the short.

    The title and the tagline stand centred above the picture, the labels in
    a dark box in a corner of their region: the first at the top, every other
    one at the bottom, away from the subtitles on the seam. The spoken text is
    white with a black outline, centred on `layout.caption_y`. The footer
    stands in the accent colour on `layout.footer_y` for the whole short.
    """
    styles = [
        f"Style: Spoken,{font},74,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        "1,0,0,0,100,100,0,0,1,6,0,5,70,70,0,1",
        f"Style: Title,{font},78,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
        "1,0,0,0,100,100,0,0,1,3,0,5,60,60,0,1",
        f"Style: Tagline,{font},44,{_ass_colour(accent)},&H00FFFFFF,&H00000000,&H00000000,"
        "1,0,0,0,100,100,2,0,1,2,0,5,60,60,0,1",
        f"Style: Label,{font},34,&H00FFFFFF,&H00FFFFFF,&H90000000,&H90000000,"
        "1,0,0,0,100,100,0,0,3,8,0,7,0,0,0,1",
        f"Style: Footer,{font},42,{_ass_colour(accent)},&H00FFFFFF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,2,0,5,60,60,0,1",
    ]
    whole = f"0:00:00.00,{_ass_time(length)}"
    events = []
    if footer:
        events.append(f"Dialogue: 1,{whole},Footer,,0,0,0,,{{\\pos(540,{layout.footer_y})}}{ass_text(footer)}")
    if title:
        events.append(f"Dialogue: 1,{whole},Title,,0,0,0,,{{\\pos(540,250)}}{ass_text(title)}")
    if tagline:
        y = 340 if title else 250
        events.append(f"Dialogue: 1,{whole},Tagline,,0,0,0,,{{\\pos(540,{y})}}{ass_text(tagline)}")
    for i, (label, p) in enumerate(zip(labels, layout.placed, strict=False)):
        corner = f"\\an7\\pos({p.x + 24},{p.y + 20})" if i == 0 else f"\\an1\\pos({p.x + 24},{p.y + p.h - 20})"
        events.append(f"Dialogue: 1,{whole},Label,,0,0,0,,{{{corner}}}{ass_text(label)}")
    for start, end, text in cues:
        events.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Spoken,,0,0,0,,"
            f"{{\\pos(540,{layout.caption_y})}}{ass_text(text)}"
        )
    return "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {SHORT_W}",
            f"PlayResY: {SHORT_H}",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            *styles,
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            *events,
            "",
        ]
    )


def layout_graph(
    source: str, layout: Layout, fps: Fraction, ass: str, background: str = SHORT_BACKGROUND
) -> str:
    """Filters that put the regions of `[source]` on the portrait frame and draw the ASS file.

    The ASS file name is relative: ffmpeg runs in the working folder, so no
    path has to be escaped for the filter syntax. Output: `[vout]`.
    """
    n = len(layout.placed)
    parts = [f"[{source}]split={n}" + "".join(f"[s{k}]" for k in range(n))]
    for k, p in enumerate(layout.placed):
        r = p.region
        parts.append(f"[s{k}]crop={r.w}:{r.h}:{r.x}:{r.y},scale={p.w}:{p.h},setsar=1[p{k}]")
    parts.append(f"color=c=0x{background}:s={SHORT_W}x{SHORT_H}:r={fps.numerator}/{fps.denominator}[bg]")
    below = "bg"
    for k, p in enumerate(layout.placed):
        parts.append(f"[{below}][p{k}]overlay={p.x}:{p.y}:shortest=1[o{k}]")
        below = f"o{k}"
    parts.append(f"[{below}]subtitles=filename={ass},format=yuv420p[vout]")
    return ";".join(parts)


def short_graph(
    d: list[float],
    layout: Layout,
    fps: Fraction,
    ass: str,
    track: int = 0,
    video: int = 0,
    image: int | None = None,
    background: str = SHORT_BACKGROUND,
) -> str:
    """The filter_complex of a short: hard cuts, the portrait layout, even loudness.

    Every clip is brought to a constant frame rate and trimmed to its length;
    its sound fades in and out over 0.04 s, so the hard cut does not click.
    With `image`, the input of that number is a still picture looped for the
    whole short, and the clips give only their sound. The joined sound is
    brought to -14 LUFS. Outputs: `[vout]` and `[aout]`.
    """
    parts = []
    rate = f"fps={fps.numerator}/{fps.denominator}"
    for i, di in enumerate(d):
        if image is None:
            parts.append(f"[{i}:v:{video}]{rate},trim=duration={di:.6f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(
            f"[{i}:a:{track}]atrim=duration={di:.6f},asetpts=PTS-STARTPTS,aresample=48000,"
            f"afade=t=in:d={SHORT_FADE},afade=t=out:st={di - SHORT_FADE:.6f}:d={SHORT_FADE}[a{i}]"
        )
    if image is None:
        joined = "".join(f"[v{i}][a{i}]" for i in range(len(d)))
        parts.append(f"{joined}concat=n={len(d)}:v=1:a=1[vc][ac]")
    else:
        joined = "".join(f"[a{i}]" for i in range(len(d)))
        parts.append(f"{joined}concat=n={len(d)}:v=0:a=1[ac]")
        parts.append(f"[{image}:v]{rate},trim=duration={sum(d):.6f},setpts=PTS-STARTPTS[vc]")
    parts.append(layout_graph("vc", layout, fps, ass, background))
    parts.append(f"[ac]loudnorm=I={SHORT_LOUDNESS}:TP=-1.5:LRA=11,aresample=48000[aout]")
    return ";".join(parts)


def bands(values: Sequence[float], threshold: float, minimum: int = 16) -> list[tuple[int, int]]:
    """Runs of at least `minimum` values above `threshold`, as (first, past the last)."""
    result = []
    start = None
    for i, v in enumerate([*values, -math.inf]):
        if v > threshold and start is None:
            start = i
        elif v <= threshold and start is not None:
            if i - start >= minimum:
                result.append((start, i))
            start = None
    return result


def content_bands(gray: bytes, width: int, height: int) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Where a picture differs from its background, as row bands and column bands.

    The background is the most frequent grey value. A row belongs to the
    content when more than 30 % of its pixels differ from it by more than 10;
    the columns are measured inside the tallest row band. A video call shows
    its tiles this way, with the toolbars outside; two tiles that touch stay
    one column band.
    """
    counts = [0] * 256
    for v in gray[:: max(1, len(gray) // 100000)]:
        counts[v] += 1
    background = counts.index(max(counts))

    def share(pixels: bytes) -> float:
        return sum(1 for v in pixels if abs(v - background) > 10) / max(1, len(pixels))

    rows = bands([share(gray[y * width : (y + 1) * width : 2]) for y in range(height)], 0.3)
    if not rows:
        return [], []
    top, bottom = max(rows, key=lambda r: r[1] - r[0])
    step = max(1, (bottom - top) // 200)
    columns = bands(
        [share(bytes(gray[y * width + x] for y in range(top, bottom, step))) for x in range(width)],
        0.3,
    )
    return rows, columns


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


def text_tracks(path: Path) -> list[Track]:
    """The subtitle tracks (handler `sbtl`) in file order.

    `cut` writes the caption track first and the subtitle track after it. The
    QuickTime chapter track has the handler `text` and is not among them.
    """
    return [t for t in read_tracks(path) if t.handler == b"sbtl"]


def _flags_at(path: Path, index: int) -> int:
    found = text_tracks(path)
    if index >= len(found) or found[index].flags_at is None:
        raise RunError(f"The cut has {len(found)} subtitle tracks, track {index + 1} is missing")
    at = found[index].flags_at
    assert at is not None
    return at


def flag_captions(path: Path) -> None:
    """Marks the first subtitle track, the captions, as forced.

    Players then show it unasked. ffmpeg's `forced` disposition only writes a
    `kind` box that QuickTime, Quick Look and VLC ignore; they read the tx3g
    display flags. The 4 bytes are written in place, the size of the file
    stays the same.

    Raises:
        RunError: if the file has no subtitle track.
    """
    at = _flags_at(path, 0)
    with path.open("r+b") as f:
        f.seek(at)
        f.write(CAPTION_FLAGS.to_bytes(4, "big"))


def caption_flags(path: Path, index: int = 0) -> int:
    """Display flags of a subtitle track, by default the first one.

    Raises:
        RunError: if the file has no such track.
    """
    at = _flags_at(path, index)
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


def read_text(path: Path) -> str:
    """Reads a file as UTF-8, or as Windows-1252 if that fails.

    Older SRT files are often Latin-1 or Windows-1252; reading them that way
    keeps umlauts intact instead of failing. A warning names the fallback.
    """
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        logger.warning("%s is not UTF-8, read as Windows-1252", path.name)
        return data.decode("cp1252", errors="replace")


def read_transcript(path: Path) -> tuple[str, list[Heard]]:
    """Reads a subtitle file or a whisper transcript in JSON.

    Returns:
        (WebVTT or SRT, the words of a JSON transcript). A transcript comes
        back as WebVTT with one word per cue; the list is empty for subtitles.

    Raises:
        InputError: if a .json file is not a transcript.
    """
    text = read_text(path)
    if path.suffix.lower() != ".json":
        return text, []
    try:
        segments, language = whisper_segments(text)
    except InputError as e:
        raise InputError(f"{path.name}: {e}") from e
    heard = heard_words(segments)
    if heard and not any(s.get("words") for s in segments):
        logger.warning(
            "%s has no word times, using the times of its segments; "
            "transcribe with word timestamps for exact cuts",
            path.name,
        )
    return whisper_vtt(heard, language), heard


def read_subtitles(path: Path) -> str:
    """The subtitles of `read_transcript` alone."""
    return read_transcript(path)[0]


def is_transcript(path: Path) -> bool:
    """True for a .vtt or .srt file, and for a .json file with whisper segments."""
    if path.suffix.lower() != ".json":
        return path.suffix.lower() in SUBTITLES
    try:
        whisper_segments(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (InputError, OSError):
        return False
    return True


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
    """Finds a program: the path in `GISTCUT_FFMPEG`, `GISTCUT_FFPROBE` or
    `GISTCUT_WHISPER_CLI` if set, otherwise on PATH.

    Raises:
        InputError: if it is missing.
    """
    variable = "GISTCUT_" + name.upper().replace("-", "_")
    chosen = os.environ.get(variable, "")
    if chosen:
        path = _absolute(chosen)
        if not (path.is_file() and os.access(path, os.X_OK)):
            raise InputError(f"{variable}: {chosen} is not a program")
        return str(path)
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


def keep_picture(result: Path, name: str) -> Path:
    """Moves a picture to `<cache>/frames/<name>` and returns its path.

    Where that folder cannot be created or written to, the picture goes to a
    new folder in the system's temporary folder instead.
    """
    folder = cache_dir() / "frames"
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = folder / name
        place(result, target)
    except OSError:
        logger.info("Cannot write to %s, saving in %s", folder, tempfile.gettempdir())
        target = Path(tempfile.mkdtemp(prefix="gistcut-")) / name
        place(result, target)
    return target


# ===== External programs =====

FFMPEG_HINT = "install ffmpeg (brew install ffmpeg, apt install ffmpeg)"
WHISPER_HINT = "install whisper.cpp (brew install whisper-cpp, or build it from source)"
LIBASS_HINT = (
    "short needs an ffmpeg with libass, which draws the subtitles into the picture. "
    "On macOS: brew install ffmpeg-full, then set "
    "GISTCUT_FFMPEG=/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg; "
    "the ffmpeg of Debian, Ubuntu and Fedora has it"
)


def execute(
    command: list[str], timeout: int, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Runs a program without stdin, in `cwd` if given.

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
            cwd=cwd,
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
    width: int = 0
    height: int = 0


def _duration(entry: dict) -> float | None:
    try:
        value = float(entry.get("duration", "nan"))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def probe(
    ffprobe: str, video: Path, track: int | None, need: str = "cut needs a video, not an audio file"
) -> Source:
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
            "stream=codec_type,r_frame_rate,avg_frame_rate,duration,width,height"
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
        raise InputError(f"{video.name}: no video picture; {need}")
    if track is not None and track >= len(audios):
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
    lengths_found = [x for x in (_duration(picture), _duration(audios[track]) if track is not None else None) if x]
    duration = min(lengths_found) if lengths_found else _duration(data.get("format", {}))
    if duration is None:
        raise InputError(f"{video.name}: ffprobe reports no duration")
    return Source(
        duration, fps, pictures[0], int(picture.get("width") or 0), int(picture.get("height") or 0)
    )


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
    subtitles: list[Cue] | None = None,
    name: str = "out.mp4",
    chapters: bool = True,
    language: str | None = None,
) -> Path:
    """Cuts the clips in one ffmpeg run into `<folder>/<name>`.

    With `chapters`, every clip becomes a chapter; without, the file is one
    clip and carries its chapter title as its title. `subtitles` are the cues
    of a second, not forced subtitle track, which follows the caption track.
    `language` is their three-letter code; the caption track gets none, because
    the titles may be in another language than the recording.

    The subtitle tracks get the time base 1/1000, because ffmpeg otherwise
    moves a cue that follows the previous one after more than about
    36 minutes. The movie time scale 1000 keeps the QuickTime chapter track,
    which ffmpeg 9.1 leaves out next to a subtitle track when a chapter is long.
    """
    stem = Path(name).stem
    target = folder / name
    command = [ffmpeg, "-nostdin", "-n", "-hide_banner", "-loglevel", "error"]
    for c, di in zip(clips, d, strict=True):
        command += ["-ss", f"{c.start:.3f}", "-t", f"{di + 0.1:.3f}", "-i", str(video)]
    inputs = len(clips)
    if chapters:
        meta = folder / f"{stem}-chapters.txt"
        meta.write_text(chapter_metadata(clips, d, label), encoding="utf-8")
        command += ["-f", "ffmetadata", "-i", str(meta)]
        marks = ["-map_chapters", str(inputs)]
        inputs += 1
    else:
        marks = ["-map_chapters", "-1", "-metadata", f"title={chapter_title(clips[0], label)}"]
    tracks: list[tuple[str, str]] = []  # (SRT content, disposition)
    if captions:
        tracks.append((caption_srt(clips, d), "default+forced"))
    if subtitles:
        tracks.append((srt(subtitles), "0"))
    for k, (content, disposition) in enumerate(tracks):
        path = folder / f"{stem}-subtitles-{k}.srt"
        path.write_text(content, encoding="utf-8")
        command += ["-f", "srt", "-i", str(path)]
        marks += ["-map", f"{inputs}:s:0", f"-disposition:s:{k}", disposition]
        inputs += 1
    if tracks:
        marks += ["-c:s", "mov_text", "-time_base:s", "1:1000"]
    if subtitles and language:
        marks += [f"-metadata:s:s:{len(tracks) - 1}", f"language={language}"]
    command += [
        "-filter_complex",
        filtergraph(
            d,
            track,
            fps=source.fps if source else None,
            video=source.video_index if source else 0,
            sounds=[sound_filter(c) for c in clips],
        ),
        "-map", "[vout]", "-map", "[aout]", *marks,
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
    subtitles: Sequence[float] = (),
) -> None:
    """Checks picture, sound, chapters, captions and subtitles of the finished cut.

    Besides the chapter list that ffprobe reads, the cut has to keep the
    QuickTime chapter track that Apple's players show. With `captions`, the
    planned start of each caption, the first subtitle track has to be marked
    as forced and hold a caption at each of these times. With `subtitles`, the
    planned start of each subtitle, the last subtitle track must not be marked
    as forced and has to hold a subtitle at each of these times. There are no
    other subtitle tracks.

    Raises:
        RunError: if a stream is missing or short, chapters are missing, or
            the captions or subtitles do not match the plan.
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
    found_text = [t for t in found_tracks if t.handler == b"sbtl"]
    planned = [(n, times) for n, times in (("Captions", captions), ("Subtitles", subtitles)) if times]
    if len(found_text) != len(planned):
        raise RunError(f"The cut has {len(found_text)} subtitle tracks instead of {len(planned)}")
    if captions and caption_flags(path, 0) != CAPTION_FLAGS:
        raise RunError("The caption track is not marked as forced")
    if subtitles and caption_flags(path, len(planned) - 1) != 0:
        raise RunError("The subtitle track is marked as forced")
    for t, (name, times) in zip(found_text, planned, strict=True):
        starts = _cue_starts(ffprobe, path, t.number)
        if len(starts) != len(times) or any(
            abs(a - b) > 0.05 for a, b in zip(starts, times, strict=True)
        ):
            shown = ", ".join(f"{s:.2f}" for s in starts[:10])
            raise RunError(f"{name} at {shown} s instead of {len(times)} as planned")


def _cue_starts(ffprobe: str, path: Path, stream: int) -> list[float]:
    """Start of every cue in a subtitle stream."""
    done = execute(
        [
            ffprobe, "-v", "error", "-select_streams", str(stream),
            "-show_entries", "packet=pts_time,size", "-of", "json", str(path),
        ],
        TIMEOUT_PROBE,
    )
    # Between two cues ffmpeg writes an empty sample of 2 bytes.
    return [
        float(p["pts_time"])
        for p in json.loads(done.stdout).get("packets", [])
        if int(p.get("size", 0)) > 2
    ]


# ===== Subcommands =====


def run_transcript(args: argparse.Namespace) -> int:
    """Prints the condensed transcript, or saves it and prints the path.

    With --save the transcript goes to `<cache>/transcripts/<subs stem>.txt`,
    so a caller such as Claude Code needs no shell redirection. Notes go to
    stderr either way.
    """
    subs = existing_file(args.subs, SUBTITLES)
    if args.block < 1:
        raise InputError("--block must be at least 1")
    if args.sentences:
        lines = sentence_lines(read_subtitles(subs))
        notes = [f"{len(lines)} sentences"]
    else:
        lines, notes = transcript_lines(read_subtitles(subs), args.block)
    if len(lines) == 0:
        raise InputError(f"{subs.name} contains no subtitles")
    if args.save:
        name = f"{subs.stem}-sentences.txt" if args.sentences else f"{subs.stem}.txt"
        print(save_text(name, "\n".join(lines) + "\n"))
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
        if args.language != "auto":
            # the header line that `cut` reads the language from
            content = read_subtitles(result)
            if content.startswith("WEBVTT\n"):
                content = content.replace("\n", f"\nLanguage: {args.language}\n", 1)
                result.write_text(content, encoding="utf-8")
        place(result, out)
    words = read_words(read_subtitles(out))
    print(out)
    print(f"{len(words)} words, last at {clock(words[-1][0])}")
    return 0


def subtitles_next_to(media: Path) -> list[Path]:
    """Subtitles and whisper transcripts in the folder of `media` whose name starts with its stem."""
    return sorted(
        p
        for p in media.parent.iterdir()
        if p.is_file()
        and p.name.startswith(media.stem)
        and is_transcript(p)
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


def report_split(clips: list[Clip], d: list[float], paths: list[Path]) -> None:
    """Prints one line per file of a split cut."""
    for c, di, p in zip(clips, d, paths, strict=True):
        print(f"file {p.name} | {clock(di)} | original from {clock(c.start)} | {c.title}")


def split_paths(out: Path, count: int) -> list[Path]:
    """Files for --split: `talk-gistcut.mp4` gives `talk-gistcut-01.mp4` and so on."""
    width = max(2, len(str(count)))
    return [out.with_name(f"{out.stem}-{i:0{width}d}{out.suffix}") for i in range(1, count + 1)]


def requested_clips(
    args: argparse.Namespace, inputs: list[Path], block: str = "gistcut"
) -> list[tuple[float, float, str]]:
    """The clips from `--clip` and `--clips`; the clips file joins `inputs`.

    Raises:
        InputError: if there are none or one is invalid.
    """
    raw = list(args.clip or [])
    if args.clips:
        listing = existing_file(args.clips)
        inputs.append(listing)
        markdown = listing.suffix.lower() in (".md", ".markdown")
        raw += clip_lines(read_text(listing), markdown, block)
    if not raw:
        raise InputError("No clips: use --clip or --clips")
    return check_clips(raw)


def requested_corrections(args: argparse.Namespace, inputs: list[Path]) -> list[Correction]:
    """The corrections from `--corrections`; the file joins `inputs`."""
    if not args.corrections:
        return []
    listing = existing_file(args.corrections)
    inputs.append(listing)
    return correction_lines(read_text(listing), listing.suffix.lower() in (".md", ".markdown"))


def run_cut(args: argparse.Namespace) -> int:
    """Cuts the clips into one MP4, or one per clip, and returns the exit code."""
    video = existing_file(args.video)
    subs = existing_file(args.subs, SUBTITLES)
    inputs = [video, subs]
    wished = requested_clips(args, inputs)
    # with --split, --out only names the files, so it may exist
    out = output_path(args.out, ".mp4", args.force or args.split, tuple(inputs))
    if args.audio_track < 0:
        raise InputError("--audio-track must be 0 or more")
    label = args.from_label.strip()
    if not label or len(label) > 20 or CONTROL.search(label):
        raise InputError("--from-label must be a short word without control characters")
    text = read_subtitles(subs)
    if args.language is None:
        language = subtitle_language(text, subs.stem)
    else:
        language = language_code(args.language)
        if language is None:
            raise InputError("--language must be a language code such as en or de")
    words = read_words(text)
    if not words:
        raise InputError(f"{subs.name} contains no words")
    subs_end = subtitles_end(text, words)
    bounds = sentence_bounds(words, subs_end)
    for begin, _finish, title in wished:
        if begin >= subs_end:
            raise InputError(f"{title}: starts after the last subtitle at {clock(subs_end)}")
    edges = word_edges(text)
    clips = merge([snap(b, f, bounds, subs_end, t, edges) for b, f, t in wished])
    if args.split:
        for p in split_paths(out, len(clips)):
            output_path(str(p), ".mp4", args.force, tuple(inputs))
    if args.dry_run:
        d = lengths(clips, Fraction(30))
        if args.split:
            report_split(clips, d, split_paths(out, len(clips)))
            print(f"{len(d)} files (dry run)")
        else:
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
    captions = not args.no_captions
    items = [] if args.no_subtitles else subtitle_lines(subtitle_items(text))
    if args.split:
        paths = split_paths(out, len(clips))
        jobs = [([c], [di], p) for c, di, p in zip(clips, d, paths, strict=True)]
    else:
        jobs = [(clips, d, out)]
    done: list[tuple[Path, Path]] = []
    with work_folder() as tmp:
        for i, (part, pd, target) in enumerate(jobs, 1):
            if args.split:
                logger.info("Cutting clip %d of %d, %s", i, len(jobs), clock(pd[0]))
            else:
                logger.info("Cutting %d clips, %s", len(pd), clock(total(pd)))
            caption_list = caption_cues(part, pd) if captions else []
            spoken = subtitles_in_cut(items, part, pd)
            subtitle_list = stack(caption_list, spoken) if spoken else []
            result = render(
                ffmpeg, video, part, pd, args.audio_track, Path(tmp), label, source,
                captions, subtitle_list, f"out-{i}.mp4", not args.split, language,
            )
            verify(
                ffprobe, result, total(pd), 0 if args.split else len(pd),
                [s for s, _e, _t in caption_list], [s for s, _e, _t in subtitle_list],
            )
            done.append((result, target))
        for result, target in done:
            place(result, target)
    size = sum(target.stat().st_size for _result, target in done) / 1024 / 1024
    if args.split:
        print(out.parent)
        print(f"{size:.0f} MB, {len(d)} files")
        report_split(clips, d, [target for _result, target in done])
    else:
        print(out)
        print(f"{size:.0f} MB, {clock(total(d))}, {len(d)} clips")
        report(clips, d)
    return 0


def run_frame(args: argparse.Namespace) -> int:
    """Saves one picture of the video and prints where its content lies.

    The picture goes to `<cache>/frames/`, for Claude to look at before it
    chooses the regions of a short. The content bands give the exact pixel
    rows and columns of tiles or a picture inside black borders.
    """
    video = existing_file(args.video)
    at = parse_time(args.at)
    ffmpeg = program("ffmpeg", FFMPEG_HINT)
    ffprobe = program("ffprobe", FFMPEG_HINT)
    source = probe_picture(ffprobe, video)
    if at >= source.duration:
        raise InputError(f"--at {args.at} is after the end of the video ({clock(source.duration)})")
    with work_folder() as tmp:
        folder = Path(tmp)
        png, raw = folder / "frame.png", folder / "frame.gray"
        for target, codec in ((png, ["-c:v", "png"]), (raw, ["-f", "rawvideo", "-pix_fmt", "gray"])):
            execute(
                [
                    ffmpeg, "-nostdin", "-n", "-hide_banner", "-loglevel", "error",
                    "-ss", f"{at:.3f}", "-i", str(video), "-map", f"0:v:{source.video_index}",
                    "-frames:v", "1", *codec, str(target),
                ],
                TIMEOUT_PROBE,
            )
        gray = raw.read_bytes()
        if len(gray) != source.width * source.height:
            raise RunError("ffmpeg wrote no picture at that time")
        rows, columns = content_bands(gray, source.width, source.height)
        kept = keep_picture(png, f"{video.stem}-{at:.0f}s.png")
    print(kept)
    print(f"picture: {source.width}x{source.height}")
    print("content rows: " + (", ".join(f"{a}-{b}" for a, b in rows) or "none"))
    if rows:
        top, bottom = max(rows, key=lambda r: r[1] - r[0])
        shown = ", ".join(f"{a}-{b}" for a, b in columns) or "none"
        print(f"content columns in rows {top}-{bottom}: {shown}")
    return 0


def probe_picture(ffprobe: str, video: Path, track: int | None = None) -> Source:
    """`probe` that also needs the size of the picture; without `track` no sound is needed.

    Raises:
        InputError: as `probe`, and if the picture has no size.
    """
    source = probe(ffprobe, video, track, "for an audio file, give a still picture with --image")
    if not (source.width and source.height):
        raise InputError(f"{video.name}: ffprobe reports no picture size")
    return source


def probe_sound(ffprobe: str, media: Path, track: int) -> float:
    """The length of an audio stream; a picture beside it does not matter.

    Raises:
        InputError: if the file has not that many audio streams or no duration.
    """
    done = execute(
        [
            ffprobe, "-v", "error",
            "-show_entries", "stream=codec_type,duration:format=duration",
            "-of", "json", str(media),
        ],
        TIMEOUT_PROBE,
    )
    data = json.loads(done.stdout)
    audios = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if track >= len(audios):
        raise InputError(f"--audio-track {track}: {media.name} has {len(audios)} audio stream(s)")
    duration = _duration(audios[track]) or _duration(data.get("format", {}))
    if duration is None:
        raise InputError(f"{media.name}: ffprobe reports no duration")
    return duration


def image_size(ffprobe: str, image: Path) -> tuple[int, int]:
    """Width and height of a still picture.

    Raises:
        InputError: if ffprobe finds no picture in the file.
    """
    done = execute(
        [
            ffprobe, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "json", str(image),
        ],
        TIMEOUT_PROBE,
    )
    streams = json.loads(done.stdout).get("streams", [])
    width = int(streams[0].get("width") or 0) if streams else 0
    height = int(streams[0].get("height") or 0) if streams else 0
    if not (width and height):
        raise InputError(f"{image.name}: ffprobe finds no picture")
    return width, height


def has_filter(ffmpeg: str, name: str) -> bool:
    """True if this ffmpeg was built with the filter `name`."""
    done = execute([ffmpeg, "-hide_banner", "-filters"], TIMEOUT_PROBE)
    return re.search(rf"(?m)^\s*\S+\s+{re.escape(name)}\s", done.stdout) is not None


def font_drawn(log: str) -> str | None:
    """The font libass chose first, from its log; None if it names none.

    libass writes `fontselect: (Arial, 700, 0) -> <file>, <index>, Arial-BoldMT`.
    Later lines of that form are for single characters the font lacks.
    """
    m = re.search(r"(?m)fontselect: \(.*, -?\d+, -?\d+\) -> (.*), -?\d+, (.*)$", log)
    return (m[2].strip() or Path(m[1]).stem) if m else None


def same_font(name: str, drawn: str) -> bool:
    """True if a PostScript name such as `Arial-BoldMT` belongs to the family `name`."""
    asked, got = ("".join(c for c in s.casefold() if c.isalnum()) for s in (name, drawn))
    return got.startswith(asked)


def check_font(ffmpeg: str, font: str, folder: Path) -> None:
    """Warns if libass draws another font than `font`, because that one is not installed.

    Neither libass nor fontconfig treats a missing font as an error; they take
    the closest one they find. The only trace is a line in the log, so one
    small picture is drawn to read it.
    """
    layout = Layout([], SHORT_H // 2, SHORT_H // 2)
    (folder / "font.ass").write_text(
        ass_document([(0.0, 1.0, "Aa")], layout, 1.0, font=font), encoding="utf-8"
    )
    done = execute(
        [
            ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info",
            "-f", "lavfi", "-i", "color=s=108x192:r=25:d=0.04",
            "-vf", "subtitles=filename=font.ass", "-frames:v", "1", "-f", "null", "-",
        ],
        TIMEOUT_PROBE,
        cwd=folder,
    )
    drawn = font_drawn(done.stderr)
    if drawn is None:
        logger.warning('Cannot tell which font is drawn for "%s", check the text with --preview', font)
    elif not same_font(font, drawn):
        logger.warning('Font "%s" not found, the text is drawn in %s; choose one with --font', font, drawn)


def check_text(option: str, value: str) -> str:
    """Checks a title, tagline or label.

    Raises:
        InputError: if it is longer than 60 characters or has control characters.
    """
    value = value.strip()
    if len(value) > SHORT_LABEL or CONTROL.search(value):
        raise InputError(f"{option}: at most 60 characters, without control characters")
    return value


def verify_short(ffprobe: str, path: Path, expected: float) -> None:
    """Checks that the short is a 1080x1920 H.264 picture with sound of the expected length.

    Raises:
        RunError: if a stream is missing, has another size or another length.
    """
    done = execute(
        [
            ffprobe, "-v", "error",
            "-show_entries", "stream=codec_type,codec_name,width,height,duration",
            "-of", "json", str(path),
        ],
        TIMEOUT_PROBE,
    )
    streams = json.loads(done.stdout).get("streams", [])
    for kind in ("video", "audio"):
        found = [s for s in streams if s.get("codec_type") == kind]
        if len(found) != 1:
            raise RunError(f"The short has {len(found)} {kind} streams instead of 1")
        length = float(found[0].get("duration", 0))
        if abs(length - expected) > 0.2:
            raise RunError(f"{kind} stream: {length:.2f} s instead of {expected:.2f} s")
    picture = next(s for s in streams if s.get("codec_type") == "video")
    if (picture.get("width"), picture.get("height"), picture.get("codec_name")) != (SHORT_W, SHORT_H, "h264"):
        raise RunError(
            f"The short is {picture.get('width')}x{picture.get('height')} "
            f"{picture.get('codec_name')} instead of {SHORT_W}x{SHORT_H} h264"
        )
    if len(streams) != 2:
        raise RunError(f"The short has {len(streams)} streams instead of 2")


def run_short(args: argparse.Namespace) -> int:
    """Cuts the clips at their exact times into a portrait MP4 with burned-in subtitles.

    The clips keep the order they are given in, because a short opens with its
    strongest line. With --image the picture is that still instead of the
    recording's, so an audio file works too. With --preview only one picture
    of the layout is written, to the cache folder, and its path printed.
    """
    video = existing_file(args.video)
    subs = existing_file(args.subs, SUBTITLES)
    image = existing_file(args.image, (".png", ".jpg", ".jpeg", ".webp")) if args.image else None
    inputs = [video, subs] + ([image] if image else [])
    wished = requested_clips(args, inputs, "gistcut-short")
    corrections = requested_corrections(args, inputs)
    out = output_path(args.out, ".mp4", args.force or args.preview, tuple(inputs))
    if args.audio_track < 0:
        raise InputError("--audio-track must be 0 or more")
    title = check_text("--title", args.title or "")
    tagline = check_text("--tagline", args.tagline or "")
    labels = [check_text("--label", label) for label in args.label or []]
    regions_raw = args.region or []
    if len(labels) > max(1, len(regions_raw)):
        raise InputError("--label: at most one label per --region")
    if not ACCENT_PATTERN.fullmatch(args.accent):
        raise InputError("--accent must be a colour as six hex digits, such as CF733C")
    if not ACCENT_PATTERN.fullmatch(args.background):
        raise InputError("--background must be a colour as six hex digits, such as 27272A")
    footer = check_text("--footer", args.footer or "")
    font = check_text("--font", args.font)
    if not font or "," in font:
        raise InputError("--font must be the name of one font family, such as Arial")
    clips = [Clip(b, f, t) for b, f, t in wished]
    for c in clips:
        if c.end - c.start < SHORT_MIN:
            raise InputError(f"The clip from {clock(c.start)} is shorter than 0.5 s")
    text, heard = read_transcript(subs)
    words = timed_words(spoken_items(text))
    if not words:
        raise InputError(f"{subs.name} contains no words")
    words, spans = correct(words, corrections)
    if corrections:
        shown = sum(any(c.start <= last and first < c.end for c in clips) for first, last in spans)
        logger.info("%d of %d corrections are in the clips", shown, len(spans))
    if args.dry_run:
        d = [c.end - c.start for c in clips]
        report_short(clips, d)
        report_unsure(clips, d, heard, spans)
        print(f"Total {sum(d):.1f} s, {len(d)} clips (dry run)")
        return 0

    ffmpeg = program("ffmpeg", FFMPEG_HINT)
    ffprobe = program("ffprobe", FFMPEG_HINT)
    if not has_filter(ffmpeg, "subtitles"):
        raise InputError(f"{ffmpeg} has no subtitles filter; {LIBASS_HINT}")
    if image is None:
        source = probe_picture(ffprobe, video, args.audio_track)
        width, height, fps, duration = source.width, source.height, source.fps, source.duration
        video_index = source.video_index
    else:
        duration = probe_sound(ffprobe, video, args.audio_track)
        width, height = image_size(ffprobe, image)
        fps, video_index = Fraction(SHORT_IMAGE_FPS), 0
    for c in clips:
        if c.end > duration:
            raise InputError(f"{c.title}: ends after the end of the recording ({clock(duration)})")
    regions = [check_region(r, width, height) for r in regions_raw] or [Region(0, 0, width, height)]
    layout = short_layout(regions, bool(title or tagline), args.top)
    d = lengths(clips, fps)
    if any(di <= 2 * SHORT_FADE for di in d):
        raise InputError("A clip is shorter than two frames")
    spoken = short_cues(words, clips, d)
    length = sum(d)
    background = args.background.upper()

    def document(cues: list[Cue], seconds: float) -> str:
        return ass_document(
            cues, layout, seconds, title, tagline, labels, args.accent.upper(), footer, font
        )

    with work_folder() as tmp:
        folder = Path(tmp)
        check_font(ffmpeg, font, folder)
        if args.preview:
            sample = [(0.0, 1.0, spoken[0][2] if spoken else "Spoken text")]
            (folder / "short.ass").write_text(document(sample, 1.0), encoding="utf-8")
            if image is None:
                at = clips[0].start + min(1.0, d[0] / 2)
                picture = ["-ss", f"{at:.3f}", "-i", str(video)]
            else:
                picture = ["-loop", "1", "-t", "1", "-i", str(image)]
            png = folder / "preview.png"
            execute(
                [
                    ffmpeg, "-nostdin", "-n", "-hide_banner", "-loglevel", "error",
                    *picture,
                    "-filter_complex",
                    f"[0:v:{video_index}]setpts=PTS-STARTPTS[src];"
                    + layout_graph("src", layout, fps, "short.ass", background),
                    "-map", "[vout]", "-frames:v", "1", "-c:v", "png", str(png),
                ],
                TIMEOUT_CUT,
                cwd=folder,
            )
            print(keep_picture(png, f"{out.stem}-preview.png"))
            return 0
        (folder / "short.ass").write_text(document(spoken, length), encoding="utf-8")
        command = [ffmpeg, "-nostdin", "-n", "-hide_banner", "-loglevel", "error"]
        for c, di in zip(clips, d, strict=True):
            command += ["-ss", f"{c.start:.3f}", "-t", f"{di + 0.1:.3f}", "-i", str(video)]
        if image is not None:
            command += [
                "-loop", "1", "-framerate", str(SHORT_IMAGE_FPS), "-t", f"{length + 0.1:.3f}", "-i", str(image)
            ]
        result = folder / "short.mp4"
        command += [
            "-filter_complex",
            short_graph(
                d, layout, fps, "short.ass", args.audio_track, video_index,
                len(clips) if image is not None else None, background,
            ),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            "-movflags", "+faststart",
            str(result),
        ]
        logger.info("Cutting a short of %d clips, %.1f s", len(clips), length)
        execute(command, TIMEOUT_CUT, cwd=folder)
        verify_short(ffprobe, result, length)
        place(result, out)
    size = out.stat().st_size / 1024 / 1024
    print(out)
    print(f"{size:.0f} MB, {length:.1f} s, {len(clips)} clips, {len(spoken)} subtitles")
    report_short(clips, d)
    return 0


def report_short(clips: list[Clip], d: list[float]) -> None:
    """Prints one line per clip of a short, times to a tenth of a second."""
    offset = 0.0
    for c, di in zip(clips, d, strict=True):
        print(f"in short from {offset:.1f} s | original {c.start:.2f}-{c.end:.2f} | {c.title}")
        offset += di


def report_unsure(
    clips: list[Clip], d: list[float], heard: list[Heard], corrected: list[tuple[float, float]]
) -> None:
    """Prints the words in the clips that whisper gave a probability below 0.5.

    Words that a correction covers are left out. Prints nothing if the
    transcript has no probabilities.
    """
    if all(h.probability is None for h in heard):
        return
    count = 0
    offset = 0.0
    for c, di in zip(clips, d, strict=True):
        for h in heard:
            if h.probability is None or h.probability >= UNSURE or not c.start <= h.start < c.end:
                continue
            if any(first - 0.001 <= h.start <= last + 0.001 for first, last in corrected):
                continue
            count += 1
            print(
                f"unsure in short at {offset + h.start - c.start:.1f} s | original {h.start:.2f} | "
                f"{h.text} | probability {h.probability:.2f}"
            )
        offset += di
    print(f"{count} unsure words (probability below {UNSURE})")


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
    t.add_argument("subs", help="subtitles, .vtt, .srt or whisper .json")
    t.add_argument("--block", type=int, default=60, metavar="SECONDS", help="seconds per line (default 60)")
    t.add_argument(
        "--save", action="store_true", help="write to the cache folder and print the path"
    )
    t.add_argument(
        "--sentences",
        action="store_true",
        help="one line per sentence with its start and end in seconds instead, for a short",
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
    c.add_argument(
        "--subs", required=True, metavar="FILE", help="subtitles of the video, .vtt, .srt or whisper .json"
    )
    c.add_argument(
        "--clip",
        nargs=3,
        action="append",
        metavar=("FROM", "TO", "TITLE"),
        help="times as seconds or h:mm:ss, and a title; repeatable",
    )
    c.add_argument(
        "--clips",
        metavar="FILE",
        help="clips from a file, one per line as FROM TO TITLE; in a .md file "
        "only the lines in gistcut code blocks",
    )
    c.add_argument("--out", required=True, metavar="FILE", help="output .mp4")
    c.add_argument(
        "--split",
        action="store_true",
        help="one MP4 per clip instead, named after --out with -01, -02 and so on",
    )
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
    c.add_argument(
        "--no-subtitles",
        action="store_true",
        help="leave out the subtitle track with what is said in the cut",
    )
    c.add_argument(
        "--language",
        metavar="LANG",
        help="language of the subtitles, such as en or de (default: as named in the "
        "subtitle file or its name)",
    )
    c.add_argument("--dry-run", action="store_true", help="snap and list the chapters only")
    c.add_argument("--force", action="store_true", help="replace an existing output file")
    c.set_defaults(func=run_cut)

    f = sub.add_parser("frame", help="one picture of a video, and where its content lies")
    f.add_argument("video", help="video file")
    f.add_argument("--at", required=True, metavar="TIME", help="time as seconds or h:mm:ss")
    f.set_defaults(func=run_frame)

    s = sub.add_parser("short", help="clips at their exact times as a portrait MP4 with burned-in subtitles")
    s.add_argument("video", metavar="media", help="video file, or an audio file with --image")
    s.add_argument(
        "--subs", required=True, metavar="FILE", help="subtitles of the recording, .vtt, .srt or whisper .json"
    )
    s.add_argument(
        "--clip",
        nargs=3,
        action="append",
        metavar=("FROM", "TO", "TITLE"),
        help="times as seconds or h:mm:ss, and a title; repeatable; the short keeps this order",
    )
    s.add_argument(
        "--clips",
        metavar="FILE",
        help="clips from a file, one per line as FROM TO TITLE; in a .md file "
        "only the lines in gistcut-short code blocks",
    )
    s.add_argument(
        "--corrections",
        metavar="FILE",
        help="misheard words to replace in the subtitles, one per line as TIME WRONG -> RIGHT; "
        "in a .md file only the lines in gistcut-corrections code blocks",
    )
    s.add_argument("--out", required=True, metavar="FILE", help="output .mp4")
    s.add_argument(
        "--region",
        nargs=4,
        type=int,
        action="append",
        metavar=("X", "Y", "W", "H"),
        help="part of the picture in pixels; repeatable, stacked top to bottom "
        "(default: the whole picture)",
    )
    s.add_argument(
        "--image",
        metavar="FILE",
        help="still picture (.png, .jpg, .webp) shown instead of the recording's; "
        "needed for an audio file",
    )
    s.add_argument(
        "--top",
        type=int,
        metavar="Y",
        help="where the picture starts, in pixels from the top of the frame "
        "(default: below the title, or centred)",
    )
    s.add_argument("--label", action="append", metavar="TEXT", help="name shown on a region, one per --region")
    s.add_argument("--title", metavar="TEXT", help="line above the picture")
    s.add_argument("--tagline", metavar="TEXT", help="smaller line below the title")
    s.add_argument(
        "--accent",
        default="CCCCCC",
        metavar="RRGGBB",
        help="colour of the tagline and the footer (default CCCCCC)",
    )
    s.add_argument(
        "--footer",
        metavar="TEXT",
        help="line below the subtitles for the whole short, such as where the full recording is",
    )
    s.add_argument(
        "--background",
        default=SHORT_BACKGROUND,
        metavar="RRGGBB",
        help=f"colour around the picture (default {SHORT_BACKGROUND})",
    )
    s.add_argument(
        "--font",
        default=SHORT_FONT,
        metavar="NAME",
        help=f"font family of all text (default {SHORT_FONT}); warns if it is not installed",
    )
    s.add_argument("--audio-track", type=int, default=0, metavar="N", help="audio stream, from 0 (default 0)")
    s.add_argument(
        "--preview",
        action="store_true",
        help="write one picture of the layout to the cache folder instead, and print its path",
    )
    s.add_argument(
        "--dry-run",
        action="store_true",
        help="list the clips only, and the words in them that whisper was unsure about "
        "if --subs is a .json with probabilities",
    )
    s.add_argument("--force", action="store_true", help="replace an existing output file")
    s.set_defaults(func=run_short)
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
