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
| 0.7.x   | :white_check_mark: |
| < 0.7   | :x:                |

## Security Model

gistcut has no network code and no credentials. It reads the files you name,
runs `ffmpeg`, `ffprobe` and `whisper-cli` from your `PATH`, or the programs
that `GISTCUT_FFMPEG`, `GISTCUT_FFPROBE` and `GISTCUT_WHISPER_CLI` name, and
writes the files listed below.

| What | Where | When |
|---|---|---|
| the cut | the path given with `--out`; with `--split` one file per clip next to it, `-01`, `-02` and so on before `.mp4` | `cut`, only after ffprobe checked it; with `--split` only after every file is checked |
| the short | the path given with `--out` | `short`, only after ffprobe checked it |
| pictures | `frames/<video stem>-<seconds>s.png` and `frames/<out stem>-preview.png` in the cache folder below, or in a new folder `gistcut-*` in `$TMPDIR` when the cache folder cannot be written to | `frame` and `short --preview`; kept until you or the system delete them; in the cache folder replaced without asking by the next run with the same name |
| the transcript | `--out`, or `<media stem>.vtt` next to the media | `transcribe` |
| working files (extracted audio and pictures, chapter list, caption and subtitle lists, the subtitles of a short as ASS, unchecked cut or short) | a temporary folder under `~/Library/Caches/gistcut` on macOS, `${XDG_CACHE_HOME:-~/.cache}/gistcut` elsewhere; where the cache folder cannot be written to, as in the sandbox of Claude Code on macOS, a temporary folder `gistcut-*` in `$TMPDIR` | removed when the run ends, on errors and on SIGTERM or SIGHUP; a `kill -9` leaves it behind |
| the condensed transcript | `transcripts/<subtitles stem>.txt` in the same cache folder, or `<subtitles stem>.txt` in a new folder `gistcut-*` in `$TMPDIR` when the cache folder cannot be written to | `transcript --save`; kept until you or the system delete it; in the cache folder replaced without asking by the next run on subtitles with the same name |

An existing `--out` file of a cut or a short, or with `--split` any of the clip
files, is never replaced without `--force`, and none of them may be one of the
input files (video, subtitles, the `--clips` and `--corrections` files). The new file appears in one step once it is
complete; across volumes it is copied to a hidden `.part` file next to the
target first and then renamed.

**External programs.** The script starts them with an argument list, never
through a shell, and passes file names as absolute paths, so neither a file
name nor a clip title can become a command or an option. Clip titles, from the
command line or a `--clips` file, go into an ffmpeg metadata file and subtitle
files, and so does the text of the subtitles; characters with a meaning there
are escaped. Control characters are rejected in titles and removed from
subtitles. A short draws its title, tagline, labels, footer and subtitles from
an ASS file; there `{` and `}` become their full-width forms and `\` is followed by
an invisible word joiner, so no text can become a drawing command. `--font`
takes no comma and no control character, so it stays one field there. ffmpeg
runs in the working folder for a short and names that file without a path,
so no path has to pass through the filter syntax. The still picture of
`--image` is only read, and only files ending in `.png`, `.jpg`, `.jpeg` or
`.webp` are taken; ffmpeg decodes it like any other input. Whoever can put another
`ffmpeg`, `ffprobe` or `whisper-cli` earlier on your `PATH`, or set the
`GISTCUT_*` variables above, decides what runs.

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
