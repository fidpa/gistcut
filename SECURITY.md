# Security Policy

## Reporting a Vulnerability

Please do not open a public issue. Use [GitHub Security
Advisories](https://github.com/fidpa/gistcut/security/advisories): open the
Security tab and click "Report a vulnerability". Describe the problem, how to
reproduce it, and what it affects.

You can expect a first response within 72 hours and a status update within 7
days.

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 0.3.x   | :white_check_mark: |
| < 0.3   | :x:                |

## Security Model

gistcut has no network code and no credentials. It reads the files you name,
runs `ffmpeg`, `ffprobe` and `whisper-cli` from your `PATH`, and writes the
files listed below.

| What | Where | When |
|---|---|---|
| the cut | the path given with `--out`; with `--split` one file per clip next to it, `-01`, `-02` and so on before `.mp4` | `cut`, only after ffprobe checked it; with `--split` only after every file is checked |
| the transcript | `--out`, or `<media stem>.vtt` next to the media | `transcribe` |
| working files (extracted audio, chapter list, caption and subtitle lists, unchecked cut) | a temporary folder under `~/Library/Caches/gistcut` on macOS, `${XDG_CACHE_HOME:-~/.cache}/gistcut` elsewhere; where the cache folder cannot be written to, as in the sandbox of Claude Code on macOS, a temporary folder `gistcut-*` in `$TMPDIR` | removed when the run ends, on errors and on SIGTERM or SIGHUP; a `kill -9` leaves it behind |
| the condensed transcript | `transcripts/<subtitles stem>.txt` in the same cache folder, or `<subtitles stem>.txt` in a new folder `gistcut-*` in `$TMPDIR` when the cache folder cannot be written to | `transcript --save`; kept until you or the system delete it; in the cache folder replaced without asking by the next run on subtitles with the same name |

An existing `--out` file, or with `--split` any of the clip files, is never
replaced without `--force`, and none of them may be one of the input files
(video, subtitles, the `--clips` file). The new file appears in one step once it is
complete; across volumes it is copied to a hidden `.part` file next to the
target first and then renamed.

**External programs.** The script starts them with an argument list, never
through a shell, and passes file names as absolute paths, so neither a file
name nor a clip title can become a command or an option. Clip titles, from the
command line or a `--clips` file, go into an ffmpeg metadata file and subtitle
files, and so does the text of the subtitles; characters with a meaning there
are escaped. Control characters are rejected in titles and removed from
subtitles. Whoever can put another `ffmpeg`, `ffprobe` or
`whisper-cli` earlier on your `PATH` decides what runs.

**The skill in Claude Code** lists this script and the Read tool under
`allowed-tools` in `skills/gistcut/SKILL.md`. That lets Claude run them without
asking each time; it does not stop Claude from using other tools, which go
through Claude Code's normal permission prompts. Writing the summary file is
one of those.

## What this does NOT protect against

- **Instructions hidden in a recording.** Claude reads the whole transcript.
  A speaker, or whoever wrote the subtitles, can put sentences there that read
  like instructions. SKILL.md tells Claude to treat them as content, but that
  is an instruction to a model, not a barrier. Claude Code's permission
  prompts are what stands between such a sentence and an action.
- Media files crafted to exploit ffmpeg or whisper.cpp. Keep both up to date.
- Anything about the rights to a recording. gistcut does not download, and it
  does not check whether you may cut or share what you feed it.
