# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-21

### Added
- **A summary of a long recording, and a cut of the parts you pick.** The
  Claude Code plugin with the skill `gistcut` reads a local recording's
  subtitles completely, writes a summary with timestamps to
  `<video stem>.gist.md`, suggests highlights, and cuts the ones you pick
- **Claude asks which audio track and which subtitles to use.**
  `gistcut.py inspect` lists picture, audio tracks with their language and
  the subtitle files next to a recording
- **Claude reads the whole transcript, not just its ends.**
  `gistcut.py transcript` condenses WebVTT or SRT to one line per 60 seconds
  and reports stretches of more than 90 seconds without subtitles; `--save`
  writes it to the cache folder and prints the path, so Claude Code needs no
  shell redirection
- **Recordings without subtitles get a transcript.** `gistcut.py transcribe`
  writes word-level WebVTT from whisper.cpp, one word per cue; the language is
  required because whisper.cpp guesses it from the first 30 seconds
- **Clips start and end at sentence boundaries, with a chapter each.**
  `gistcut.py cut` snaps clips to sentence boundaries (1 s before the start,
  1 s after the end), merges overlaps, joins clips with a 0.5 s crossfade in
  one ffmpeg run, adds one chapter per clip with the time in the original, and
  checks picture, sound and chapters with ffprobe before placing the file
- **Sentence boundaries come from four kinds of subtitles:** rolling
  captions with word timestamps, subtitles written by hand, SRT, and
  whisper.cpp output; abbreviations such as "e.g." and "z.B." do not end a
  sentence, and neither do one- and two-digit ordinals before a lower-case
  word or a month ("am 1. August")
- **A clip never stops inside a sentence.** With one time per cue (SRT,
  subtitles written by hand), a sentence that ends inside a cue ends with that
  cue
- **Older subtitle files keep their umlauts.** Files that are not UTF-8 are
  read as Windows-1252, with a warning
- **Screen recordings cut cleanly.** `cut` brings every clip to a constant
  frame rate and even frame size, ends clips at the shorter of picture and
  sound, skips cover images, and refuses audio files and an output path that
  is one of the inputs
- **No half-written output.** The file appears in one step when it is
  complete; an existing file is replaced only then, and a read-only folder is
  reported before encoding
- **`--audio-track`** for recordings with more than one audio stream
- **`--from-label`** for the word before the original time in chapter titles,
  so that chapters can be in the user's language
- **CI on Ubuntu (Python 3.10 and 3.13) and macOS:** unit tests, a real cut of
  a generated video, Ruff, `claude plugin validate --strict`, and one version
  in `plugin.json`, the script and this file

[0.1.0]: https://github.com/fidpa/gistcut/releases/tag/v0.1.0
