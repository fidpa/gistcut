# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.7.0] - 2026-12-21

### Added
- **Transcripts of openai-whisper and faster-whisper are read directly.**
  `transcript`, `cut` and `short` take a `.json` file with `segments` and
  `words` wherever they take subtitles, with the time of every word and the
  language. Without word times the times of the segments are used, with a
  warning. `inspect` lists such a file next to the recording
- **`short --corrections` replaces misheard words in the burned-in subtitles**
  and leaves the transcript as it is. One line per correction, such as
  `76.5 pair ish -> parish`, in a file of its own or in a
  `gistcut-corrections` block of the summary. A correction that fits nowhere
  ends the run with exit code 2
- **`short --dry-run` lists the words whisper was unsure about** in the chosen
  clips, with their time in the recording, if the transcript is a `.json` file
  with probabilities
- **`short --font` chooses the font**, and a warning names the font that is
  drawn when the chosen one or Arial is not installed. Until now libass took
  another font without a word
- **The skill corrects misheard words of a short** and shows the corrections
  together with the passages

### Changed
- **A `--clips` file that is not UTF-8 is read as Windows-1252** with a
  warning, like subtitles, instead of ending in a traceback

## [0.6.0] - 2026-12-21

### Added
- **The subtitle track of a cut names its language**, so menus list it as
  "German" instead of "Unknown language". The language comes from the new
  option `--language`, from the header of a `.vtt` file, or from a file name
  such as `talk.de.srt`
- **`transcribe` writes the language into the header** of the `.vtt` file,
  unless it is `auto`

### Changed
- **Words of the neighbouring sentences are no longer heard in a cut** made
  from a transcript with one word per cue, as `transcribe` writes them. The
  clip keeps the pause around its sentences, at least 0.5 and at most 1
  second; what the speaker says there before or after is silent and left out
  of the subtitles. Cuts from other subtitles keep 1 second on both sides

### Fixed
- **A clip no longer starts one sentence early** when `FROM` is the rounded
  down time that `transcript` prints
- **"im 19. Jahrhundert" and "1. Timotheus" no longer end a sentence**, and
  neither do "etc.", "usw." and single letters such as "a." before a word in
  lower case

## [0.5.0] - 2026-12-21

### Added
- **`short` works on audio files.** `--image` takes a still picture instead
  of the recording's, and `--region` then crops that picture. Meant for the
  page where the whole recording is published, as it looks on a phone, so
  viewers see where the link in the post leads them
- **`--footer` puts one line below the subtitles** for the whole short, in
  the accent colour, such as where the full recording is
- **`--top` and `--background`** set where the picture starts on the
  portrait frame and the colour around it
- **The skill makes shorts of audio files.** It asks for the page of the
  recording or takes a screenshot of it with a browser tool, picks the part
  with the name, speaker and player, and warns when the licence of the
  recording forbids changes

## [0.4.0] - 2026-12-21

### Added
- **`short` cuts a portrait clip for social media.** The clips start and end
  at the given times, without snapping, and keep the given order, so the
  short can open with its strongest line. They are joined with hard cuts and
  put into a 1080x1920 frame: `--region` takes parts of the picture, such as
  the tiles of a video call, and stacks them. What is said is burned into the
  picture in pieces of up to 26 characters, on the seam between two regions
  or below a single one, out of the bottom third where the platforms put
  their own buttons. `--title`, `--tagline`, `--accent` and `--label` add a
  line above the picture and names on the regions. The sound is normalized
  to -14 LUFS. `--preview` writes one picture of the layout first. Needs an
  ffmpeg with libass; on macOS that is `ffmpeg-full`
- **`frame` saves one picture of a video** and prints where its content
  lies, as pixel rows and columns, to choose the regions of a short
- **`transcript --sentences` lists every sentence with its exact start and
  end**, and where each part after a comma begins, to pick the times of a
  short
- **`GISTCUT_FFMPEG`, `GISTCUT_FFPROBE` and `GISTCUT_WHISPER_CLI`** choose
  these programs instead of the ones on `PATH`
- **The skill makes shorts.** It picks passages within a length, opening with
  the strongest line, looks at a picture of the video to choose the regions,
  and shows a preview before it cuts. The passages go into the summary as a
  `gistcut-short` block, which `cut` does not read

## [0.3.0] - 2026-12-21

### Added
- **The cut carries what is said as subtitles.** A second subtitle track holds
  the cues of `--subs`, moved to their place in the cut and kept to their
  clip. Word-by-word cues from whisper.cpp and rolling captions are joined
  into lines of up to 42 characters. The track is off until the viewer
  switches it on; because players show one subtitle track at a time, it
  repeats the caption that names the clip. `--no-subtitles` leaves it out
- **`--clips FILE` reads the clips from a file**, one per line as start, end
  and title. In a Markdown file only the lines in code blocks marked
  `gistcut` count, so the skill keeps the picked passages in the summary and
  a cut can be changed by editing that block and running `cut` again. Titles
  no longer pass through the shell, so they may contain quotes and `$`
- **`--split` writes one MP4 per clip**, named after `--out` with `-01`,
  `-02` and so on, each with its caption and subtitles and checked like a
  cut. Every clip is encoded in its own ffmpeg run, so only one clip's
  decoder is in memory at a time
- **The skill says why each suggested passage is worth watching**, gives the
  total length, and keeps to a length for the cut if the user names one

### Changed
- `--clip` is no longer required; `cut` needs at least one clip from
  `--clip` or `--clips`

## [0.2.1] - 2026-12-21

### Fixed
- **`cut`, `transcribe` and `transcript --save` work in the sandbox of Claude
  Code on macOS.** The sandbox refuses writes to `~/Library/Caches`, so `cut`
  stopped at once with "Operation not permitted". Where the cache folder
  cannot be written to, the script now uses the system's temporary folder
  (`$TMPDIR`) and says so on stderr

## [0.2.0] - 2026-12-21

### Added
- **Each clip names itself on screen.** For its first 5 seconds, a caption
  shows the clip's start and end in the original and its title: `07:13`, an
  en dash, `09:40`, a middle dot and the title. A caption longer than 42
  characters puts the title on a second line
- **QuickTime shows the captions without being asked.** The caption track is
  a `mov_text` subtitle track marked as default and forced; the script sets
  the forced flag that QuickTime and VLC read, which ffmpeg does not write
- **`--no-captions` leaves the caption track out**, for a cut that is passed
  on without these lines
- **The check before a cut is placed covers the captions and Apple's chapter
  track:** one caption track, marked as forced, with a caption at the start of
  each clip, and the QuickTime chapter track next to the chapter list
- **Markup in a clip title stays text in the caption.** `<b>`, `{\an8}`, `\N`
  and a title that looks like an SRT timing line appear as written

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

[0.7.0]: https://github.com/fidpa/gistcut/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/fidpa/gistcut/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/fidpa/gistcut/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/fidpa/gistcut/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/fidpa/gistcut/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/fidpa/gistcut/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/fidpa/gistcut/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/fidpa/gistcut/releases/tag/v0.1.0
